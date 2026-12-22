"""Private GNSS job editor and epoch inspector."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pyqtgraph as pg

from artifacts import batch, ensure, read_json, verify
from coordinates import Origin
from desk import C, W, Location, box, button, choose, fill, label, number, panel, restyle, row, table, warn
from b1c_analysis import Options, Pipeline, SCHEMA
import l1_analysis
from offline_ui import Progress, decimal, destination, grid, integer, open_local


class SatelliteTask(Progress):
    def __init__(self, exe, output, l1=""):
        super().__init__("开始处理",{"audit":"校验原始文件","b1c":"捕获、跟踪和解导航电文",
            "l1":"跟踪 GPS 与 Galileo 信号","l1-pvt":"核验星历并定位",
            "observations":"核对逐星观测与位置","reuse":"核验已有解码","done":"处理完成"})
        config = panel()
        self.form.addWidget(config)
        self.stage = choose([("一键处理","all"),("解码并保留事件","decode"),("复用事件导出观测","derive")])
        self.batch = W.QCheckBox("批量处理")
        self.receiver = choose([("北斗 B1C","b1c"),("GPS L1 / Galileo E1","l1")])
        config.layout().addLayout(row(self.receiver,self.stage,self.batch,None,
                               label("仅处理文件，不联网下载星历","hint")))
        self.inputs_form = grid()
        config.layout().addLayout(self.inputs_form)
        self.rx = Location("接收目录，含 capture.json 和所有分卷")
        self.events = Location("选择同一段 IQ 的 B 目录")
        self.manifest = Location("选择任务清单","file")
        self.exe = Location("本机 toa-b1c-stream","file",exe)
        self.l1exe = Location("本机 toa-l1","file",l1)
        self.out = Location("新建独立结果目录","dir",output)
        for text,item in (("卫星录包",self.rx),("已有事件",self.events),("批量清单",self.manifest),
                          ("结果保存至",self.out),("接收核心",self.exe),("接收核心",self.l1exe)):
            self.inputs_form.addRow(text,item)
        self.help = label("","hint",True)
        config.layout().addWidget(self.help)
        options = panel()
        self.form.addWidget(options)
        self.band = label("","hint")
        options.layout().addLayout(row(label("接收参数","title"),None,self.band))
        columns = box(across=True,gap=30)
        options.layout().addLayout(columns)
        self.left,self.right = left,right = grid(),grid()
        columns.addLayout(left,1)
        columns.addLayout(right,1)
        self.prns = W.QLineEdit("1-63")
        self.prns.setPlaceholderText("例如 1-15,23,37")
        self.step = choose([(f"{v} Hz",v) for v in (25,50,100,200,250,400,500)])
        self.step.setCurrentIndex(1)
        self.threshold = decimal(10,.01,100000,2,"",.5)
        self.frequency = decimal(0,-100000,100000,2," Hz")
        self.period = integer(200,10,10000," ms")
        self.elevation = decimal(5,-90,89,1," °")
        self.threads = integer(8,1,63)
        left.addRow("卫星 PRN",self.prns)
        left.addRow("多普勒粗步长",self.step)
        left.addRow("捕获门限",self.threshold)
        left.addRow("中频",self.frequency)
        right.addRow("定位间隔",self.period)
        right.addRow("仰角门限",self.elevation)
        right.addRow("工作线程",self.threads)
        self.channels = W.QLineEdit("GE")
        self.channels.setPlaceholderText("G、E、GE 或 G01,E12")
        self.systems = choose([("GPS 与 Galileo","GE"),("仅 GPS","G"),("仅 Galileo","E")])
        self.l1threshold = decimal(34,20,80,1," dB·Hz",.5)
        self.doppler = decimal(8000,1000,12000,0," Hz",100)
        self.phase = integer(0,0,9996," ms")
        self.phase.setSingleStep(4)
        self.retry = integer(60000,0,3600000," ms")
        self.retry.setSingleStep(1000)
        self.retry.setSpecialValueText("不重捕获")
        left.insertRow(0,"跟踪通道",self.channels)
        left.insertRow(1,"用于定位",self.systems)
        left.insertRow(2,"捕获门限",self.l1threshold)
        left.insertRow(3,"多普勒上限",self.doppler)
        right.insertRow(1,"历元相位",self.phase)
        right.addRow("重捕间隔",self.retry)
        tip = label("采样中断后独立解码。保留伪距、钟差、载波周数和多普勒。三系统自动处理可从交接包页启动。","hint",True)
        options.layout().addWidget(tip)
        self.receiver.currentIndexChanged.connect(self.refresh)
        self.stage.currentIndexChanged.connect(self.refresh)
        self.batch.toggled.connect(self.refresh)
        self.refresh()

    def refresh(self):
        many = self.batch.isChecked()
        cached = self.stage.currentData()=="derive"
        wide = self.receiver.currentData()=="l1"
        for widget,visible in ((self.rx,not many),(self.events,not many and cached),(self.manifest,many),
                               (self.exe,not wide),(self.l1exe,wide)):
            self.inputs_form.setRowVisible(widget,visible)
        for field in (self.prns,self.step,self.threshold):
            self.left.setRowVisible(field,not wide)
        for field in (self.channels,self.systems,self.l1threshold,self.doppler):
            self.left.setRowVisible(field,wide)
        self.right.setRowVisible(self.threads,not wide)
        self.right.setRowVisible(self.phase,wide)
        self.right.setRowVisible(self.retry,wide)
        self.period.setMinimum(20 if wide else 10)
        self.period.setSingleStep(4 if wide else 10)
        self.elevation.setMinimum(0 if wide else -90)
        self.band.setText("定位间隔和相位均为 4 ms 的整数倍" if wide else
                          "搜索 ±8 kHz   ·   精搜 25 Hz   ·   10 ms 码历元")
        if many:
            msg = "清单使用 JSON 数组，相对路径以清单所在目录为准。每项包含 rx"+(" 和 events。" if cached else "。")
        elif wide:
            msg = ("复用时须保持跟踪参数不变。可更改用于定位的星座和仰角门限。" if cached else
                   "通道可填 G、E、GE 或 G01,E12 等卫星编号。历元相位从每个连续段的起点计算。")
        elif cached:
            msg = "输入、程序摘要及参数必须与解码时一致。核验后重新导出观测、星历对应关系和解算结果。"
        else:
            msg = "支持 4.092 或 16.368 MS/s 的 B1C 录包。L1 同频录包在本页仅处理北斗。"
        self.help.setText(msg)

    def prepare(self):
        stage = self.stage.currentData()
        wide = self.receiver.currentData()=="l1"
        if wide:
            args = l1_analysis.Options(channels=self.channels.text().strip().upper().replace("，",","),
                systems=self.systems.currentData(),threshold=self.l1threshold.value(),if_hz=self.frequency.value(),
                max_doppler=self.doppler.value(),retry_ms=self.retry.value(),period_ms=self.period.value(),
                phase_ms=self.phase.value(),elevation=self.elevation.value())
        else:
            args = Options(self.prns.text().strip(), self.threads.value(), self.step.currentData(),
                           self.threshold.value(), self.frequency.value(), self.period.value(), self.elevation.value())
        args.validate()
        engine = self.l1exe.value() if wide else self.exe.value()
        multiple = self.batch.isChecked()
        target = destination(self.out.value(),"l1" if wide else "b1c")
        keys = ["rx"]+(["events"] if stage=="derive" else [])
        if multiple:
            manifest = self.manifest.value()
        else:
            paths = {k:getattr(self,k).value() for k in keys}
        def run(progress):
            pipeline = (l1_analysis.Pipeline if wide else Pipeline)(engine,args,stage,progress)
            if multiple:
                def process(values,folder):
                    progress("audit",0,1)
                    return pipeline.execute(values,folder)
                batch(manifest,target,process,dict.fromkeys(keys))
                return dict(folder=target,batch=read_json(target/"summary.json"))
            return pipeline.execute(paths,target)
        return run,target

    def describe(self,result):
        detail = f"{result['samples']:,} 样本   ·   {result['segments']} 个连续段"
        if result.get("observations") is not None:
            detail += f"   ·   {result['observations']} 条已用观测"
        self.log.appendPlainText(detail)
        if result.get("systems") is not None:
            self.log.appendPlainText("实际用星系统    "+"    ".join(f"{k}  {n}" for k,n in result["systems"].items()))
        note = f"有效电文 {result['frames']} 条"
        return note if result.get("fixes") is None else note+f"   ·   定位 {result['fixes']} 历元"


def make_plot(horizontal,vertical):
    p = pg.PlotWidget(background="white")
    p.setMenuEnabled(False)
    p.getPlotItem().hideButtons()
    p.showGrid(x=True,y=True,alpha=.14)
    for axis,title in (("bottom",horizontal),("left",vertical)):
        ax = p.getAxis(axis)
        ax.setTextPen("#415f75")
        ax.setPen("#a4bacc")
        p.setLabel(axis,title,color="#415f75")
        ax.enableAutoSIPrefix(False)
    return p


class SatelliteView(W.QWidget):
    """Page the epoch file by byte offsets instead of holding the recording in RAM."""
    page_size = 600

    def __init__(self):
        super().__init__()
        self.folder = None
        self.offsets = []
        self.positions = []
        self.page_data = []
        self.setMinimumWidth(925)
        root = box(self,margin=15,gap=10)
        header = panel(True,12)
        self.title = label("卫星定位","title")
        self.meta = label("选择已完成分析的本地结果","hint")
        self.provenance = label("未载入","hint")
        header.layout().addLayout(row(self.title,self.meta,None,self.provenance,
              button("打开目录",lambda:open_local(self.folder)),button("选择结果",self.pick,"primary")))
        root.addWidget(header)
        info = panel(True,12)
        self.numbers = []
        for key in ("锁定卫星","有效电文","定位 / 总历元","逐星观测","连续段","首解 / 段内秒"):
            sub = box(gap=3)
            sub.addWidget(label(key,"hint"))
            self.numbers.append(label("—","metric"))
            sub.addWidget(self.numbers[-1])
            info.layout().addLayout(sub,1)
        root.addWidget(info)
        split = panel(True,12)
        self.plot = make_plot("东向偏移 / m","北向偏移 / m")
        self.plot.setAspectLocked(True)
        self.plot.setMinimumHeight(220)
        charts = box(gap=4)
        charts.addLayout(row(label("水平轨迹","title"),None,label("原点为首个有效解","hint")))
        charts.addWidget(self.plot,1)
        split.layout().addLayout(charts,4)
        epochs = box(gap=7)
        self.page = integer(1,1,1)
        self.page.setPrefix("第 ")
        self.page.setSuffix(" 页")
        self.page.valueChanged.connect(self.turn)
        self.message = label("","hint")
        epochs.addLayout(row(label("定位历元","title"),None,self.message,self.page))
        self.grid = table(["段","段内秒","用星","纬度 / °","经度 / °","高 / m","残差 RMS / m"])
        self.grid.horizontalHeader().setMinimumSectionSize(40)
        for i,width in ((0,42),(2,57)):
            self.grid.horizontalHeader().setSectionResizeMode(i,W.QHeaderView.Fixed)
            self.grid.setColumnWidth(i,width)
        self.grid.itemSelectionChanged.connect(self.focus_epoch)
        epochs.addWidget(self.grid,1)
        split.layout().addLayout(epochs,7)
        root.addWidget(split,5)
        obs = panel(margin=12)
        self.detail = label("通过上方历元查看逐星数据","hint")
        obs.layout().addLayout(row(label("逐星观测","title"),None,self.detail))
        self.sats = table(["卫星","C/N₀ · dBHz","仰角 · °","原始伪距 · m","载波 · 周","多普勒 · Hz","残差 · m","状态 / 弧段"])
        self.sats.setMinimumHeight(162)
        obs.layout().addWidget(self.sats,1)
        obs.layout().addWidget(label("载波周数含未知整周，仅在同一跟踪弧段内连续。位置离散程度不能代替外部真值误差。","hint"))
        root.addWidget(obs,4)

    def pick(self):
        path = W.QFileDialog.getExistingDirectory(self,"选择卫星解算结果")
        if path:
            try:
                self.open(path)
            except Exception as exc:
                warn(self,exc)

    def open(self,path):
        dest = Path(path).resolve(strict=True)
        if dest.name=="C" and not (dest/"receipt.json").is_file():
            dest = dest.parent
        schema = read_json(dest/"receipt.json")["schema"]
        ensure(schema in (SCHEMA,l1_analysis.SCHEMA),"请选择北斗或 GPS / Galileo 解算结果")
        verify(dest,schema)
        doc = read_json(dest/"C/report.json")
        self.wide = schema==l1_analysis.SCHEMA
        self.sats.horizontalHeaderItem(7).setText("状态 / 弧段" if self.wide else "代次 / 弧段")
        ensure(doc["schema"]==("toa-internal-l1-observations/v1" if self.wide else
               "toa-internal-b1c-observations/v1"),"请选择完成逐星观测导出的结果")
        self.folder = dest
        self.path = dest/"C/epochs.jsonl"
        self.offsets = []
        self.origin = None
        first = None
        count = 0
        with self.path.open("rb") as f:
            while True:
                at = f.tell()
                line = f.readline()
                if not line:
                    break
                if count%self.page_size==0:
                    self.offsets.append(at)
                if first is None:
                    sol = json.loads(line)["solution"]
                    if sol["valid"]:
                        first = sol["time_s"]
                        self.origin = Origin([sol["latitude_deg"],sol["longitude_deg"],sol["height_m"]])
                count += 1
        ensure(count==doc["epochs"],"epoch count mismatch")
        names = {"GE":"GPS + Galileo","G":"GPS","E":"Galileo"}
        self.title.setText(names[doc["selected_systems"]] if self.wide else "北斗 B1C")
        labels = {"G":"仅 GPS","E":"仅 Galileo","GE":"双系统"}
        used = "   ".join(f"{labels[k]} {v}" for k,v in doc.get("fixes_by_systems",{}).items())
        self.meta.setText(f"{doc['sample_rate_hz']/1e6:g} MS/s   ·   "+(used or doc["run_id"][:12]))
        self.meta.setToolTip(doc["run_id"])
        self.provenance.setText({"file":"文件回放","sim":"模拟","uhd":"设备录制"}[doc["source"]]+
                                (" · 仅诊断" if doc["diagnostic_only"] else ""))
        restyle(self.provenance,"warn" if doc["diagnostic_only"] else "ok")
        vals = (len(doc["locked"]),doc["valid_frames"],f"{doc['valid_fixes']} / {count}",
                doc["used_observations"],len(doc["segments"]),number(first))
        for label_item,value in zip(self.numbers,vals):
            label_item.setText(str(value))
        self.numbers[0].setToolTip("   ".join(prn if self.wide else "C%02d"%prn for prn in doc["locked"]))
        self.message.setText(f"共 {len(self.offsets)} 页" if count else "未形成定位历元")
        self.page.blockSignals(True)
        self.page.setRange(1,max(1,len(self.offsets)))
        self.page.setValue(1)
        self.page.setEnabled(len(self.offsets)>1)
        self.page.blockSignals(False)
        self.turn()

    def turn(self):
        self.page_data = []
        self.positions = []
        self.plot.clear()
        self.detail.setText("暂无逐星观测")
        fill(self.sats,[])
        if self.offsets:
            with self.path.open("rb") as f:
                f.seek(self.offsets[self.page.value()-1])
                for _ in range(self.page_size):
                    line = f.readline()
                    if not line:
                        break
                    self.page_data.append(json.loads(line))
        data = []
        for x in self.page_data:
            sol = x["solution"]
            pos = self.origin.to_enu([sol[k+"_m"] for k in "xyz"]) if sol["valid"] else [np.nan]*3
            self.positions.append(pos)
            data.append([sol["segment"],number(sol["time_s"]),sol["satellites"],number(sol.get("latitude_deg"),7),
               number(sol.get("longitude_deg"),7),number(sol.get("height_m")),number(sol.get("residual_rms_m"))])
        if self.positions:
            pts = np.array(self.positions)
            valid = pts[np.isfinite(pts).all(axis=1)]
            if len(valid):
                self.plot.plot(valid[:,0],valid[:,1],pen=None,symbol="o",symbolSize=6,
                               symbolPen=None,symbolBrush=pg.mkBrush(0,125,115,150))
                self.message.setText(f"共 {len(self.offsets)} 页")
            else:
                self.message.setText("本页未定位")
        self.cursor = self.plot.plot([],[],pen=None,symbol="o",symbolSize=13,
                                     symbolBrush="#e59343",symbolPen="#804508")
        self.plot.enableAutoRange()
        self.grid.blockSignals(True)
        self.grid.clearSelection()
        fill(self.grid,data)
        self.grid.blockSignals(False)
        if data:
            first = next((i for i,v in enumerate(self.page_data) if v["solution"]["valid"]),0)
            self.grid.selectRow(first)
            self.grid.scrollToItem(self.grid.item(first,0),W.QAbstractItemView.PositionAtCenter)
            self.focus_epoch()

    def focus_epoch(self):
        i = self.grid.currentRow()
        if not 0<=i<len(self.page_data):
            return
        item = self.page_data[i]
        s = item["solution"]
        p = self.positions[i]
        if s["valid"]:
            self.cursor.setData([p[0]],[p[1]])
        else:
            self.cursor.setData([],[])
        self.detail.setText(f"段 {s['segment']}   ·   样本 {s['file_sample']:,}   ·   设备 tick {s['device_tick']}   ·   "+
                            (("有效  "+{"G":"GPS","E":"Galileo","GE":"双系统"}.get(s.get("systems"),"北斗")) if s["valid"] else s["status"]))
        if self.wide:
            state = {"used":"使用","not_used":"排除","masked_system":"未选","unconfirmed_time":"待同步",
                     "no_usable_observations":"无观测","no_epoch_anchor":"待授时","no_ephemeris":"待星历",
                     "not_enough_satellites":"卫星少","position_not_accepted":"未通过"}
            fill(self.sats,[[o["sat"],number(o.get("cn0_dbhz"),1),number(o.get("elevation_deg"),1),
                number(o.get("pseudorange_m")),number(o["carrier_cycles"]),number(o["doppler_hz"],2),
                number(o.get("residual_m")),f"{state.get(o['status'],o['status'])} / {o['arc']}"]
                for o in item["observations"]])
            return
        fill(self.sats,[["C%02d"%o["prn"],number(o.get("cn0_db_hz"),1),number(o.get("elevation_deg"),1),
               number(o["raw_pseudorange_m"]),number(o["baseband_phase_cycles"]),number(o["doppler_hz"],2),
               number(o.get("residual_m")),f"{o['generation']} / {o['arc']}"] for o in item["observations"]])
