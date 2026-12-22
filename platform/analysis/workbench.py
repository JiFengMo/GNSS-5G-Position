#!/usr/bin/env python3
"""Internal ToA Lab analysis workbench. File inputs only."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

from analyze import Pipeline
from artifacts import ROOT, batch, read_json, ensure
from desk import C,G,W,STYLE,Location,Worker,Logo,button,panel,box,row,label,warn,choose
from downlink import Search
from view_delay import Delays
from broadcast_ui import BroadcastView
from offline_ui import destination
from calibration_ui import CalibrationTask
from position_ui import PositionTask,PositionView
from gnss_ui import SatelliteTask, SatelliteView
from intake_ui import IntakeTask


def filename(binary):
    return binary+(".exe" if sys.platform=="win32" else "")


def local_program(name, folder):
    # Never consider a binary path from an imported experiment or result.
    if folder is not None:
        path = Path(folder)/filename(name)
        return str(path.resolve()) if path.is_file() else ""
    return ""


class Tasks(W.QWidget):
    ready = C.Signal(object)
    labels = {"audit":"核验试次与原始 IQ","ssb":"搜索小区并解码 PBCH","reuse":"核验解码缓存","align":"核对独立启动的整秒关系","srs_grid":"独立搜索全部 SRS 时段",
              "toa":"逐窗估计时延","done":"完成校验","batch":"批次进度"}

    def __init__(self, binary, out):
        super().__init__()
        self.worker = None
        self.latest = None
        self.setMinimumWidth(940)
        layout = box(self,margin=16,gap=12)
        self.form = panel()
        self.stage = choose([("一键分析","all"),("仅核验收发记录","audit"),("仅下行解码","decode"),
                             ("复用解码计算时延","measure")])
        self.batch = W.QCheckBox("批量处理")
        self.independent = W.QCheckBox("两端独立启动")
        self.independent.setToolTip("操作员确认两份日志来自同场同轮实验。仅在时序证据唯一时计算时延。")
        self.form.layout().addLayout(row(label("5G 离线任务","title"),self.stage,self.independent,self.batch,None,
                                        label("仅使用本机文件，不连接设备","hint")))
        cols = box(across=True,gap=20)
        self.form.layout().addLayout(cols)
        fields = W.QFormLayout()
        fields.setVerticalSpacing(10)
        fields.setHorizontalSpacing(14)
        fields.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        fields.setLabelAlignment(C.Qt.AlignVCenter|C.Qt.AlignLeft)
        self.pickers = {}
        for k,title,hint in (("pair","双端记录","包含 pair.json 的目录"),
                             ("base","基站记录","本机留存的基站目录"),
                             ("terminal","终端记录","本机留存的终端目录"),
                             ("rx","下行 IQ","包含 capture.json 和 IQ 的目录"),
                             ("decoded","复用解码","已有分析目录中的 B 子目录"),
                             ("reference","外部秒标","可选，独立记录的 PPS 边沿对照文件"),
                             ("list","批量清单","选择本机 JSON 任务列表")):
            self.pickers[k] = picker = Location(hint,"file" if k in ("list","reference") else "dir")
            fields.addRow(title,picker)
        self.fields = fields
        self.out = Location("每次新建独立目录","dir",out)
        fields.addRow("结果保存至",self.out)
        cols.addLayout(fields,7)
        options = box(gap=11)
        self.flags = {}
        options.addWidget(label("下行分析选项","key"))
        for k,title,help_text in (("recover","首窗 PBCH 重新解码","独立保留首遍结果。补测必须重新通过 PBCH 校验。"),
                                  ("predict","增加首个 SSB 引导的 PRS 序列","仅在同一连续段内回溯和前推，逐帧序列始终保留。"),
                                  ("path_fit","增加 SSB 相位斜率与首径","主峰和首径共享通过校验的 PBCH。可单独指定两遍解码进行交叉复核。"),
                                  ("sib1","尝试解析 SIB1","仅在 CRC 通过时解读广播内容。"),
                                  ("keep_views","保留降采样 IQ","每秒约增加 61.44 MB，另计分窗重叠。")):
            self.flags[k] = check = W.QCheckBox(title)
            check.setToolTip(help_text)
            options.addWidget(check)
        self.limit = W.QSpinBox()
        self.limit.setRange(1,20)
        self.limit.setValue(6)
        self.limit.setSuffix(" s")
        self.workers = W.QSpinBox()
        self.workers.setRange(0,16)
        self.workers.setSpecialValueText("自动")
        self.workers.setToolTip("下行搜索线程数。自动最多 8，1 为串行。过渡和失锁按原时序处理。")
        options.addLayout(row(label("分窗","hint"),self.limit,label("线程","hint"),self.workers,None))
        self.separate = W.QCheckBox("主峰与首径分两遍复核")
        self.separate.setToolTip("保留原两次独立解码。只在启用 SSB 首径时生效。")
        options.addWidget(self.separate)
        self.flags["path_fit"].toggled.connect(self.refresh)
        options.addWidget(label("SRS 自动输出单次和五次一组。","hint"))
        options.addStretch(1)
        cols.addLayout(options,3)
        self.notes = label("按原始试次 ID 校验两端。双端日志和 IQ 可分别保存。","hint",True)
        self.form.layout().addWidget(self.notes)
        layout.addWidget(self.form)
        self.programs = panel()
        self.programs.layout().addLayout(row(label("本机程序","title"),
                                            label("仅选择可信的离线构建","hint"),None))
        self.capture = Location("toa-capture，用于核验发送日志","file",local_program("toa-capture",binary))
        self.replay = Location("replay_toa_iq，用于解码 SSB","file",local_program("replay_toa_iq",binary))
        self.programs.layout().addLayout(row(label("核验"),self.capture,label("解码"),self.replay))
        layout.addWidget(self.programs)
        status = panel()
        self.start = button("开始分析",self.run,"primary")
        self.stop = button("取消任务",self.cancel)
        self.stop.setEnabled(False)
        self.open = button("查看结果",self.inspect)
        self.open.setEnabled(False)
        self.state = label("等待任务","key")
        self.progress = W.QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0,1000)
        self.log = W.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(300)
        self.log.setMinimumHeight(73)
        status.layout().addLayout(row(self.state,None,self.open,self.stop,self.start))
        status.layout().addWidget(self.progress)
        status.layout().addWidget(self.log,1)
        layout.addWidget(status,1)
        self.stage.currentIndexChanged.connect(self.refresh)
        self.batch.toggled.connect(self.refresh)
        self.independent.toggled.connect(self.refresh)
        self.pickers["pair"].input.textChanged.connect(self.match)
        self.refresh()

    def refresh(self):
        active = self.stage.currentData()
        batch_mode = self.batch.isChecked()
        keys = ["list"] if batch_mode else (["rx"] if active=="decode" else ["pair","base","terminal"])
        if active=="measure" and not batch_mode:
            keys.append("decoded")
        self.independent.setEnabled(active in ("all","measure"))
        solo = self.independent.isChecked() and self.independent.isEnabled()
        if solo and not batch_mode:
            keys.remove("pair")
            keys.append("reference")
        self.active = keys
        for k,picker in self.pickers.items():
            self.fields.setRowVisible(picker,k in keys)
        for k,check in self.flags.items():
            check.setEnabled(active!="audit" and (active!="decode" or k!="predict"))
        self.limit.setEnabled(active!="audit")
        self.workers.setEnabled(active!="audit")
        self.separate.setEnabled(active!="audit" and self.flags["path_fit"].isChecked())
        self.capture.setEnabled(active!="decode")
        self.replay.setEnabled(active!="audit")
        explanations = {"decode":"只读取接收端 IQ，不使用发射时刻。输出 B 目录可在后续任务复用。",
          "audit":"核对原始 IQ、收发日志、设备时间和发送确认，本步骤不计算时延。",
          "measure":"下行请使用相同的分窗和解码选项。SRS 独立测量请选一键分析。",
          "all":"请提供同一轮的三个目录。发送端日志是正式计算时延的必要输入。"}
        note = explanations[active]
        if solo:
            note = "请核对同场同轮信号。下行核对 PBCH，上行比对全部 SRS 命中与发射区间。整秒差不唯一时保留候选。"
        if batch_mode:
            columns = "rx" if active=="decode" else ("" if solo else "pair、")+"base、terminal"+("、decoded" if active=="measure" else "")
            note += " 清单为 JSON 数组，每项填写 "+columns+"。"
        self.notes.setText(note)

    def match(self):
        try:
            p = self.pickers["pair"].value()
            data = read_json(p/"pair.json")
            for role in ("base","terminal"):
                identifier = data[role]["run_id"]
                if len(identifier)!=32 or any(c not in "0123456789abcdef" for c in identifier):
                    continue
                for guess in (p.parent/role, p.parent/f"{role}-{identifier}"):
                    if (guess/"capture.json").is_file() and read_json(guess/"capture.json")["run_id"]==identifier:
                        self.pickers[role].set(guess)
                        break
        except (KeyError,ValueError,TypeError,OSError):
            return

    def run(self):
        try:
            stage, multiple = self.stage.currentData(), self.batch.isChecked()
            solo = self.independent.isChecked() and stage in ("all","measure")
            paths = {k:self.pickers[k].value(required=k!="reference") for k in self.active}
            dest = destination(self.out.value(),"5g")
            selections = {k:check.isChecked() for k,check in self.flags.items()}
            predict = selections.pop("predict")
            options = Search(self.limit.value(),**selections,workers=self.workers.value(),
                             separate_paths=selections["path_fit"] and self.separate.isChecked())
            verifier = self.capture.value() if stage!="decode" else None
            replay = self.replay.value(required=stage=="decode") if stage!="audit" else None
            if stage=="measure" and not multiple:
                ensure(replay, "下行复用仍需要核对解码程序摘要")
            if stage=="all" and not multiple and not read_json(paths["terminal"]/"plan.json")["template"]["id"].startswith("srs"):
                ensure(replay,"请选择下行解码程序")
            def work(progress):
                pipeline = Pipeline(capture=verifier,replay=replay,stage=stage,options=options,
                                    predict=predict,notify=progress,independent=solo)
                if multiple:
                    keys = ["rx"] if stage=="decode" else ["pair","base","terminal"]
                    if solo:
                        keys.remove("pair")
                    if stage=="measure":
                        keys.append("decoded")
                    def process(inputs,out):
                        if C.QThread.currentThread().isInterruptionRequested():
                            raise InterruptedError("已取消批次")
                        return pipeline.execute(inputs,out)
                    batch(paths["list"],dest,process,dict.fromkeys(keys))
                    report = read_json(dest/"summary.json")
                    return dict(folder=str(dest), batch=report)
                return pipeline.execute(paths,dest)
            self.start_work(work,dest)
        except Exception as exc:
            warn(self,exc)

    def start_work(self,work,out):
        self.log.appendPlainText("本次输出  "+str(out))
        self.progress.setValue(0)
        self.state.setText("准备分析")
        self.latest = None
        self.worker = Worker(work,self)
        self.worker.update.connect(self.update_progress)
        self.worker.done.connect(self.finished)
        self.worker.error.connect(self.failed)
        self.worker.finished.connect(self.cleanup)
        for widget in (self.form,self.programs,self.start,self.open):
            widget.setEnabled(False)
        self.stop.setEnabled(True)
        self.worker.start()

    def cancel(self):
        if self.worker:
            self.worker.requestInterruption()
            self.state.setText("等待当前窗口处理结束")
            self.stop.setEnabled(False)

    def cleanup(self):
        self.stop.setEnabled(False)
        for widget in (self.form,self.programs,self.start):
            widget.setEnabled(True)
        self.worker.deleteLater()
        self.worker = None

    @C.Slot(str,int,int)
    def update_progress(self,name,value,total):
        self.state.setText(self.labels.get(name,name))
        self.progress.setValue(value)

    def finished(self,result):
        self.latest = Path(result["folder"])
        notice = "处理完成"
        if "mapping" in result:
            m = result["mapping"]
            if m["status"]=="resolved":
                self.log.appendPlainText("独立配对  ·  接收减发射  "+str(m["rx_minus_tx_s"])+" s   "+m["source"])
            else:
                messages = {"insufficient_pbch":"直接解码帧不足","periodic_srs":"周期 SRS 缺少整秒证据",
                            "conflict":"时间证据冲突","ambiguous":"有多个整秒候选",
                            "no_overlap":"没有共同观测事件","incomplete_tx":"发射记录未完成"}
                notice = messages.get(m["status"],m["status"])+"，未产生时延结果"
        if "batch" in result:
            b = result["batch"]
            notice = f"共 {b['jobs']} 项，失败 {b['failures']} 项，配对未解 {b.get('unresolved',0)} 项"
        elif "counts" in result:
            self.log.appendPlainText("  ·  ".join(f"{k}  {a}/{b}" for k,(a,b) in result["counts"].items()))
            if result["provenance"]=="diagnostic":
                notice = "原试次不完整，结果仅供诊断"
            elif result["provenance"]=="simulation":
                notice = "模拟分析完成"
        elif "decoder" in result:
            self.log.appendPlainText("直接解码  "+str(result["decoder"]["decoded"])+"   ·   首窗重解  "+str(result["decoder"]["recovered"]))
        self.progress.setValue(1000)
        self.state.setText(notice)
        self.log.appendPlainText(notice)
        self.open.setEnabled(True)

    def failed(self,text):
        self.state.setText("任务中止")
        self.log.appendPlainText(text)

    def inspect(self):
        if self.latest is None:
            return
        if (self.latest/"C/report.json").is_file() or (self.latest/"B/windows.jsonl").is_file():
            self.ready.emit(self.latest)
        else:
            G.QDesktopServices.openUrl(C.QUrl.fromLocalFile(str(self.latest)))


class Studio(W.QMainWindow):
    def __init__(self, binary=None, out=None):
        super().__init__()
        self.setWindowTitle("ToA Lab   ·   内部离线分析")
        self.resize(1240,855)
        self.setMinimumSize(930,630)
        base = W.QWidget()
        base.setObjectName("canvas")
        self.setCentralWidget(base)
        layout = box(base,gap=0)
        header = W.QFrame()
        header.setObjectName("bar")
        nav = box(header,True,margin=13)
        nav.addWidget(Logo())
        nav.addWidget(label("ToA Lab","brand"))
        nav.addSpacing(6)
        nav.setSpacing(4)
        self.stack = W.QStackedWidget()
        self.tabs = []
        self.tasks = Tasks(binary,out or ROOT/"output/internal")
        self.results = Delays()
        self.broadcast = BroadcastView()
        self.tasks.ready.connect(self.show_result)
        self.results.broadcast.clicked.connect(self.show_broadcast)
        wide = local_program("toa-l1",binary)
        self.gnss = SatelliteTask(local_program("toa-b1c-stream",binary),out or ROOT/"output/internal",wide)
        self.satellites = SatelliteView()
        self.gnss.ready.connect(self.show_gnss)
        base_path = out or ROOT/"output/internal"
        self.calibration = CalibrationTask(base_path)
        self.position = PositionTask(local_program("toa-position",binary),local_program("toa-capture",binary),base_path)
        self.positions = PositionView()
        self.position.ready.connect(self.show_position)
        self.intake = IntakeTask(local_program("toa-capture",binary),local_program("replay_toa_iq",binary),
                                 local_program("toa-b1c-stream",binary),base_path,wide,local_program("toa-position",binary))
        self.intake.ready.connect(self.show_result)
        self.intake.satellite.connect(self.show_gnss)
        self.intake.position.connect(self.show_position)
        self.intake.load_pair.connect(self.setup_joint)
        pages = [("5G 任务",self.tasks),("时延",self.results),("卫星解码",self.gnss),("卫星观测",self.satellites),
                 ("标定",self.calibration),("融合定位",self.position),("轨迹",self.positions),("交接包",self.intake),
                 ("广播",self.broadcast)]
        for i,(title,page) in enumerate(pages):
            scroll = W.QScrollArea()
            scroll.setFrameShape(W.QFrame.NoFrame)
            scroll.setWidgetResizable(True)
            page.setObjectName("sheet")
            scroll.setWidget(page)
            self.stack.addWidget(scroll)
            tab = button(title,lambda _=False,k=i:self.switch(k),"nav")
            tab.setCheckable(True)
            self.tabs.append(tab)
            if page is self.intake:
                nav.insertWidget(3,tab)
            elif page is self.broadcast:
                nav.insertWidget(5,tab)
            else:
                nav.addWidget(tab)
        nav.addStretch(1)
        nav.addWidget(label("内部  ·  离线","badge"))
        layout.addWidget(header)
        layout.addWidget(self.stack,1)
        self.switch(7)

    def switch(self,i):
        self.stack.setCurrentIndex(i)
        for j,tab in enumerate(self.tabs):
            tab.setChecked(i==j)

    def setup_joint(self,item):
        root,dest = item
        task = self.position
        if task.worker:
            warn(self,"请等待当前定位任务结束。")
            return
        task.mode.setCurrentIndex(task.mode.findData("ground"))
        info = read_json(dest/"summary.json")
        primary = info.get("primary_receiver","b1c" if "b1c" in info["analyses"] else "l1")
        task.gnss.set(dest/primary)
        other = "l1" if primary=="b1c" else "b1c"
        task.secondary.set(dest/other if other in info["analyses"] else "")
        task.dual.setChecked(other in info["analyses"])
        task.gnss_delay.setValue(2.)
        for k,field in task.files.items():
            if k in ("pair","base","terminal"):
                field.set(root/k)
            elif k=="gnss_rx":
                field.set(root/"gnss")
            elif k=="link":
                field.set(root/"joint/time-link.json")
            elif k=="result":
                field.set(dest/"5g")
            else:
                # Never carry over a model or range file from a different recording.
                field.set("")
        task.installation.clear()
        self.switch(5)

    def show_broadcast(self):
        try:
            self.broadcast.open(self.results.folder)
            self.switch(8)
        except Exception as err:
            warn(self,err)

    def show_result(self,folder):
        try:
            if not (folder/"C/report.json").is_file() and (folder/"B/windows.jsonl").is_file():
                self.broadcast.open(folder)
                self.switch(8)
                return
            self.results.open(folder)
            self.calibration.entry.set(folder)
            self.switch(1)
        except Exception as err:
            warn(self,err)

    def show_gnss(self,folder):
        try:
            self.satellites.open(folder)
            if not self.position.worker:
                self.position.gnss.set(folder)
                self.position.dual.setChecked(False)
                self.position.secondary.set("")
            self.switch(3)
        except Exception as err:
            warn(self,err)

    def show_position(self,folder):
        try:
            self.positions.open(folder)
            self.switch(6)
        except Exception as err:
            warn(self,err)

    def closeEvent(self,event):
        active = [task for task in (self.tasks,self.gnss,self.calibration,self.position,self.intake) if task.worker is not None]
        if active:
            for task in active:
                task.cancel()
            event.ignore()
            return
        event.accept()


def application():
    app = W.QApplication.instance() or W.QApplication([sys.argv[0]])
    app.setStyle("Fusion")
    colors = G.QPalette()
    for role, value in (("Window","#eff3f7"),("WindowText","#17364c"),("Text","#17364c"),
                        ("Base","#ffffff"),("Button","#f2f7fb"),("ButtonText","#17364c"),
                        ("Highlight","#00796d"),("HighlightedText","#ffffff"),
                        ("AlternateBase","#f3f8fa"),("PlaceholderText","#607789")):
        colors.setColor(getattr(G.QPalette.ColorRole,role),G.QColor(value))
    app.setPalette(colors)
    family = "Microsoft YaHei UI" if sys.platform=="win32" else "Noto Sans CJK SC"
    app.setFont(G.QFont(family,10))
    C.QDir.addSearchPath("toa",str(ROOT/"platform/acquisition"))
    app.setStyleSheet(STYLE.replace(":check-icon","toa:check.xpm"))
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin", type=Path, help="trusted private build bin directory")
    parser.add_argument("--out",type=Path)
    parser.add_argument("--result",type=Path)
    parser.add_argument("--handoff",type=Path,help="preselect an A folder without starting analysis")
    parser.add_argument("--broadcast",type=Path)
    parser.add_argument("--series")
    parser.add_argument("--gnss-result",type=Path)
    parser.add_argument("--receiver",choices=("b1c","l1"))
    parser.add_argument("--position-result",type=Path)
    parser.add_argument("--compare",nargs="+",type=Path)
    parser.add_argument("--tab",type=int)
    parser.add_argument("--snapshot",type=Path)
    parser.add_argument("--size",default="1280x850")
    args = parser.parse_args()
    app = application()
    window = Studio(args.bin,args.out)
    window.resize(*map(int,args.size.split("x")))
    if args.snapshot:
        ensure(not args.snapshot.exists(),"choose a new snapshot path")
        window.setAttribute(C.Qt.WA_DontShowOnScreen)
    if args.handoff:
        window.intake.folder.set(args.handoff.resolve())
        window.switch(7)
    if args.result:
        window.results.open(args.result)
        if args.series:
            i = window.results.selector.findData(args.series)
            ensure(i>=0,"requested series unavailable")
            window.results.selector.setCurrentIndex(i)
        window.switch(1)
    if args.broadcast:
        window.broadcast.open(args.broadcast)
        window.switch(8)
    if args.receiver:
        window.gnss.receiver.setCurrentIndex(window.gnss.receiver.findData(args.receiver))
        window.switch(2)
    if args.gnss_result:
        window.satellites.open(args.gnss_result)
        window.switch(3)
    if args.position_result:
        window.positions.open(args.position_result)
        window.switch(6)
    if args.compare:
        for path in args.compare:
            window.calibration.include(path)
        window.switch(4)
    if args.tab is not None:
        ensure(0<=args.tab<len(window.tabs),"tab index out of range")
        window.switch(args.tab)
    window.show()
    if args.snapshot:
        for _ in range(5):
            app.processEvents()
        ensure(window.grab().save(str(args.snapshot)),"failed to save snapshot")
        window.close()
        return 0
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
