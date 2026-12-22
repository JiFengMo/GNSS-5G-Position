"""File-based positioning jobs and geometry/availability review."""
from __future__ import annotations

from pathlib import Path
import numpy as np
import pyqtgraph as pg

from artifacts import ensure,lines,read_json,verify
from desk import C,W,Location,box,row,panel,button,label,choose,table,fill,number,warn,restyle
from offline_ui import Progress,grid,destination,open_local,decimal
from gnss_ui import make_plot
import joint_position as jp
from view_delay import SERIES, METRICS

NAMES = {"gnss_wls":"卫星 WLS","gnss_ekf":"卫星 EKF","joint_wls":"联合 WLS","joint_ekf":"联合 EKF",
         "without_arm_wls":"无补偿 WLS","without_arm_ekf":"无补偿 EKF"}
COLORS = ("#8896a7","#3868c9","#b37418","#00796b","#b95748","#7856c9")
ORIGIN = {"synthetic":"模拟轨迹","iq_replay":"文件回放","physical":"实采数据"}


def vector_input(placeholder):
    item = W.QLineEdit()
    item.setPlaceholderText(placeholder)
    return item


def triple(value):
    return jp.vector([float(f.strip()) for f in value.text().replace("，",",").split(",")]).tolist()


class PositionTask(Progress):
    def __init__(self,exe,capture,out):
        super().__init__("开始定位",{"align":"关联同一时段记录","audit":"核验文件与时标","position":"解算位置和钟差",
                                    "statistics":"汇总各方案结果","done":"完成校验","batch":"批次处理"})
        self.mode = choose([("卫星结果回放","single"),("5G 与卫星联合","ground"),
                            ("静态与绕站模拟","demo"),("导入任务文件","file"),("批量定位","batch")])
        self.dimension = choose([("三维定位",3),("二维定高",2)])
        self.up = decimal(.6,-100000,100000,3," m")
        self.motion = choose([("绕站","circle"),("静止","static")])
        self.head = panel(margin=13)
        self.form.addWidget(self.head)
        self.head.layout().addLayout(row(label("定位任务","title"),self.mode,self.motion,self.dimension,self.up,None,
                                              label("并列计算 WLS 和 EKF","key")))
        self.note = label("","hint",True)
        self.head.layout().addWidget(self.note)
        self.fields = grid()
        self.gnss = Location("卫星分析结果根目录，包含 C/epochs.jsonl")
        self.job = Location("单个定位任务或批量清单","file")
        self.dual = W.QCheckBox("合并同一份 IQ 的另一套卫星解码结果")
        self.secondary = Location("另一接收机的结果根目录，北斗与 GPS / Galileo 各一份")
        self.gnss_delay = decimal(2,0,999.,3," ms",.5)
        self.fields.addRow("主时间轴",self.gnss)
        self.fields.addRow(self.dual)
        self.fields.addRow("另一套结果",self.secondary)
        self.fields.addRow("星座间容差",self.gnss_delay)
        self.fields.addRow("任务文件",self.job)
        self.head.layout().addLayout(self.fields)
        groups = box(across=True,gap=14)
        self.head.layout().addLayout(groups)
        self.left = grid()
        self.right = grid()
        groups.addLayout(self.left,1)
        groups.addLayout(self.right,1)
        self.origin = choose([("首个有效解","first_fix"),("静态卫星均值","static_mean"),
                              ("指定经纬高","manual"),("基站天线","base")])
        self.geo = vector_input("纬度 °，经度 °，椭球高 m")
        self.base = vector_input("基站天线东、北、天，单位 m")
        self.drop = vector_input("如 C23,G01,E11，空白保留全部")
        self.low = decimal(-90,-90,90,1," °")
        self.low.setSpecialValueText("不附加仰角限制")
        self.nsigma = decimal(1.,.0001,1e4,4," m",.1)
        self.sigma = decimal(5.,.0001,1e4,4," m",.5)
        self.delay = decimal(10.,0,999.,3," ms")
        self.arm = W.QCheckBox("启用杆臂补偿")
        self.flu = vector_input("从卫星指向 5G，前、左、上 / m")
        self.attitude = vector_input("固定航向、俯仰、横滚 / °")
        self.obstruct = W.QCheckBox("第 20–40 秒只保留三颗卫星")
        self.radius = decimal(15.,.1,10000.,2," m")
        self.tropo = W.QCheckBox("使用已保存的对流层改正")
        self.tropo.setChecked(True)
        self.left.addRow("坐标原点",self.origin)
        self.left.addRow("原点坐标",self.geo)
        self.left.addRow("基站 ENU",self.base)
        self.left.addRow("卫星标准差",self.sigma)
        self.left.addRow("5G 标准差",self.nsigma)
        self.left.addRow("匹配容差",self.delay)
        self.left.addRow("水平半径",self.radius)
        self.left.addRow(self.tropo)
        self.right.addRow("排除卫星",self.drop)
        self.right.addRow("最低仰角",self.low)
        self.right.addRow(self.obstruct)
        self.right.addRow(self.arm)
        self.right.addRow("杆臂",self.flu)
        self.right.addRow("姿态",self.attitude)
        self.trial = panel(margin=12)
        self.form.addWidget(self.trial)
        self.installation = vector_input("按现场填写安装编号")
        self.series = choose([(v,k) for k,v in SERIES.items()])
        self.estimator = choose([(v,k) for k,v,_ in METRICS])
        self.trial.layout().addLayout(row(label("独立验证试次","title"),self.series,self.estimator,self.installation))
        columns = box(across=True,gap=14)
        self.trial.layout().addLayout(columns)
        self.files = {}
        for fields in ((("gnss_rx","卫星录制","完整实采 IQ"),("base","基站录制","收发记录"),
                       ("terminal","终端录制","收发记录"),("pair","双端调度","独立启动时留空")),
                       (("link","时间关联","time-link.json"),("result","5G 时延","原始时延分析结果"),
                       ("model","标定版本","含 model.json"),("ranges","补偿距离","含 ranges.jsonl"))):
            group = grid()
            columns.addLayout(group,1)
            for k,title,help_text in fields:
                self.files[k] = Location(help_text,"file" if k=="link" else "dir")
                group.addRow(title,self.files[k])
        last = panel(margin=12)
        self.form.addWidget(last)
        self.programs = grid()
        last.layout().addLayout(self.programs)
        self.exe = Location("本机可信的 toa-position","file",exe)
        self.capture = Location("本机可信的 toa-capture，用于核验原始记录","file",capture)
        self.out = Location("另存新目录","dir",out)
        self.programs.addRow("定位程序",self.exe)
        self.programs.addRow("日志校验",self.capture)
        self.programs.addRow("结果目录",self.out)
        self.mode.currentIndexChanged.connect(self.toggle)
        self.origin.currentIndexChanged.connect(self.toggle)
        self.dimension.currentIndexChanged.connect(self.toggle)
        self.dual.toggled.connect(self.toggle)
        self.arm.toggled.connect(self.toggle)
        self.toggle()

    def toggle(self):
        kind = self.mode.currentData()
        demo,group,manual = kind=="demo",kind=="ground",kind in ("file","batch")
        mode = self.origin.currentData()
        self.dimension.setVisible(not manual)
        self.motion.setVisible(demo)
        self.up.setVisible(not manual and self.dimension.currentData()==2)
        self.fields.setRowVisible(self.gnss,not (manual or demo))
        self.fields.setRowVisible(self.dual,not (manual or demo))
        for control in (self.secondary,self.gnss_delay):
            self.fields.setRowVisible(control,not (manual or demo) and self.dual.isChecked())
        self.fields.setRowVisible(self.job,manual)
        self.trial.setVisible(group)
        self.left.setRowVisible(self.origin,not (manual or demo))
        self.left.setRowVisible(self.geo,not (manual or demo) and mode in ("manual","base"))
        self.left.setRowVisible(self.base,group and mode!="base")
        self.left.setRowVisible(self.sigma,not (manual or demo))
        self.left.setRowVisible(self.nsigma,group)
        self.left.setRowVisible(self.delay,group)
        self.left.setRowVisible(self.radius,demo)
        self.left.setRowVisible(self.tropo,not (manual or demo))
        self.right.setRowVisible(self.drop,not manual)
        self.right.setRowVisible(self.low,not manual)
        self.right.setRowVisible(self.obstruct,demo)
        self.right.setRowVisible(self.arm,demo or group)
        self.right.setRowVisible(self.flu,(demo or group) and self.arm.isChecked())
        self.right.setRowVisible(self.attitude,group and self.arm.isChecked())
        self.programs.setRowVisible(self.capture,manual or group)
        self.note.setText({"single":"每个星座单独估计钟差。仅将同一份 IQ 内相互最近、满足容差的观测配对。",
               "ground":"5G 和 GNSS 需要独立时间证据。界面支持单轮与固定姿态，多轮及动态姿态请导入任务。",
               "demo":"独立生成 300 个历元，时长 60 秒。卫星和基站观测噪声标准差分别为 0.8 m 和 0.25 m。模拟数据仅用于功能验证。",
               "file":"坐标、姿态、权重和遮挡条件均由本地 JSON 指定。输入路径相对于任务文件。",
               "batch":"每项提供一个定位任务 JSON。汇总表 comparison.csv 比较相同输入下的有效历元及同窗误差。"}[kind])

    def parameters(self):
        kind = self.mode.currentData()
        dim = self.dimension.currentData()
        cfg = dict(dimensions=dim,masks=[])
        if dim==2:
            cfg["up_m"] = self.up.value()
        text = self.drop.text().strip().replace("，",",")
        if text:
            cfg["masks"].append(dict(drop=[x.strip().upper() for x in text.split(",")]))
        if self.low.value()>-90:
            cfg["masks"].append(dict(below_deg=self.low.value()))
        if kind=="demo":
            cfg.update(demo=self.motion.currentData(),radius_m=self.radius.value())
            if self.obstruct.isChecked():
                cfg["masks"].append(dict(from_s=20,to_s=40,drop=["C04","C05","C06","C07","C08"]))
        else:
            mode = self.origin.currentData()
            ensure(mode!="base" or kind=="ground","以基站为原点时，请选择联合定位或指定经纬高")
            cfg.update(gnss=str(self.gnss.value()),apply_tropo=self.tropo.isChecked(),sat_sigma_m=self.sigma.value(),
                       origin=triple(self.geo) if mode=="manual" else mode)
            if self.dual.isChecked():
                cfg.update(gnss_secondary=str(self.secondary.value()),max_gnss_dt_ms=self.gnss_delay.value())
            if kind=="ground":
                inp = {k:str(v) for k,f in self.files.items() if (v:=f.value(k!="pair"))}
                cfg.update(gnss_rx=inp.pop("gnss_rx"),ground=[inp],max_dt_ms=self.delay.value(),
                           series=self.series.currentData(),metric=self.estimator.currentData(),
                           installation=self.installation.text().strip(),ground_sigma_m=self.nsigma.value())
                if mode=="base":
                    cfg["base_llh"] = triple(self.geo)
                else:
                    cfg["base_enu"] = triple(self.base)
        if kind in ("demo","ground") and self.arm.isChecked():
            cfg["lever_flu_m"] = triple(self.flu)
            if kind=="ground":
                cfg["attitude_deg"] = triple(self.attitude)
        jp.normalize(cfg)
        return cfg

    def prepare(self):
        target = destination(self.out.value(),"position")
        exe = self.exe.value()
        mode = self.mode.currentData()
        capture = self.capture.value(mode=="ground") if mode in ("ground","batch","file") else None
        if mode in ("file","batch"):
            path = self.job.value()
        else:
            cfg = self.parameters()
        def execute(progress):
            def process(record,dest):
                src = Path(record["job"])
                return jp.run(read_json(src),exe,dest,root=src.parent,capture=capture,notify=progress)
            if mode=="file":
                return process(dict(job=path),target)
            if mode=="batch":
                return jp.run_batch(path,exe,target,capture=capture,notify=progress)
            return jp.run(cfg,exe,target,capture=capture,notify=progress)
        return execute,target

    def complete(self,result):
        super().complete(result)
        if "comparison" in result:
            c = result["comparison"]
            self.log.appendPlainText(f"分成 {c['groups']} 组输入，比较表 {c['comparison_rows']} 行，详见 comparison.csv。")

    def describe(self,result):
        self.log.appendPlainText("   ·   ".join(f"{NAMES[k]}  {n}" for k,n in result["valid"].items()))
        return f"{ORIGIN[result['basis']]}   ·   {result['epochs']} 个历元   ·   关联 5G {result['with_ground']} 个"


class PositionView(W.QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumWidth(925)
        self.folder = None
        self.data = []
        root = box(self,margin=12,gap=8)
        header = panel(True,10)
        self.meta = label("载入已封存的定位结果","hint")
        self.kind = label("未载入","hint")
        header.layout().addLayout(row(label("定位对比","title"),self.meta,None,self.kind,
                           button("打开目录",lambda:open_local(self.folder)),button("选择结果",self.pick,"primary")))
        root.addWidget(header)
        summary = panel(margin=10)
        summary.layout().setSpacing(7)
        summary.layout().addLayout(row(label("可用性与误差","title"),None,label("误差只按独立参考或模拟真值计算，缺测与纯预测不计有效解","hint")))
        self.grid = table(["解算方式","有效 / 总数","含 5G","误差历元","水平 RMSE / m","三维 RMSE / m","同窗三维 / m","仅预测"])
        self.grid.setMinimumHeight(160)
        self.grid.setMaximumHeight(220)
        summary.layout().addWidget(self.grid)
        self.origin = label("","hint")
        summary.layout().addWidget(self.origin)
        root.addWidget(summary)
        graph = panel(margin=10)
        graph.layout().setSpacing(7)
        self.flags = {}
        options = row(label("轨迹","title"))
        for k,color in zip(NAMES,COLORS):
            widget = W.QCheckBox(NAMES[k])
            widget.setChecked(not k.startswith("without"))
            widget.setStyleSheet("color:"+color+";font-weight:600")
            widget.toggled.connect(self.paint_data)
            self.flags[k] = widget
            options.addWidget(widget)
        options.addStretch(1)
        self.subset = choose([("整体对比","all"),("水平误差","error"),("天向位置","height"),("观测残差","rms"),
                              ("北斗钟差","C"),("GPS 钟差","G"),("Galileo 钟差","E")])
        self.subset.currentIndexChanged.connect(self.paint_data)
        options.addWidget(self.subset)
        graph.layout().addLayout(options)
        graphs = box(across=True,gap=12)
        self.path = make_plot("东 / m","北 / m")
        self.path.setAspectLocked(True)
        self.path.setMinimumHeight(200)
        self.series = make_plot("历元序号","残差 / m")
        graphs.addWidget(self.path,5)
        graphs.addWidget(self.series,6)
        graph.layout().addLayout(graphs,1)
        self.note = label("左侧为水平轨迹。右侧按原始历元顺序显示。","hint")
        graph.layout().addWidget(self.note)
        root.addWidget(graph,1)

    def pick(self):
        path = W.QFileDialog.getExistingDirectory(self,"选择定位分析结果")
        if path:
            try:
                self.open(path)
            except Exception as e:
                warn(self,e)

    def open(self,path):
        folder = Path(path).resolve(strict=True)
        verify(folder,jp.SCHEMA)
        doc = read_json(folder/"report.json")
        n = doc["counts"]["epochs"]
        # Keep graph memory bounded on long drives. Counts are always computed over all epochs.
        step = max(1,(n+11999)//12000)
        keys = list(doc["channels"])
        chart = []
        for j,rowdata in enumerate(lines(folder/"epochs.jsonl")):
            if j%step:
                continue
            epoch,ans = rowdata["epoch"],rowdata["estimates"]
            entry = dict(i=j,seg=epoch["segment"],reference=epoch["reference_enu"])
            for name in keys:
                status = ans[name]
                if status["valid"]:
                    e = status.get("error_enu_m")
                    clocks = status.get("clocks_m",{"C":status.get("clock_m")})
                    entry[name] = [*status["enu"],np.hypot(e[0],e[1]) if e else np.nan,status.get("rms_m",np.nan),
                                   *(clocks.get(k,np.nan) if k in ans.get("systems","C") else np.nan for k in "CGE")]
            chart.append(entry)
        self.folder,self.doc,self.data,self.step = folder,doc,chart,step
        origin = doc["origin_llh"]
        self.kind.setText(ORIGIN[doc["basis"]]+("  ·  仅诊断" if doc["diagnostic_only"] else ""))
        restyle(self.kind,"warn" if doc["diagnostic_only"] else "ok")
        self.meta.setText(f"{doc['dimensions']}D   ·   {n} 个历元   ·   关联 5G {doc['counts'].get('ground_epochs',0)} 个")
        totals = doc["counts"]
        systems = "   ".join(f"{key[7:]} {v}" for key,v in totals.items()
                             if key.startswith("epochs_") and key!="epochs_none")
        desc = ("参与历元  "+systems+"   ·   C 北斗   G GPS   E Galileo" if systems and doc.get("primary")
                else "同窗要求参考、5G、卫星和联合解全部有效")
        self.origin.setText(f"原点  {origin[0]:.7f}°  {origin[1]:.7f}°  {origin[2]:.3f} m   ·   "+desc)
        self.origin.setToolTip("同窗误差只比较参考、5G、卫星定位和联合定位全部有效的历元。")
        for j,k in enumerate("CGE",4):
            self.subset.model().item(j).setEnabled(bool(totals.get("satellites_"+k)) or (not systems and k=="C"))
        if not self.subset.model().item(self.subset.currentIndex()).isEnabled():
            self.subset.setCurrentIndex(0)
        stats = []
        for k,check in self.flags.items():
            check.setVisible(k in keys)
            if k not in keys:
                continue
            rec = doc["channels"][k]
            a,b = rec["error"] or {},rec["paired_ground_error"] or {}
            stats.append([NAMES[k],f"{rec['valid']} / {rec['total']}",rec["with_ground"],a.get("n"),
                          number(a.get("horizontal_rmse_m")),number(a.get("rmse_3d_m")),number(b.get("rmse_3d_m")),
                          rec["statuses"].get("prediction_only",0)])
        fill(self.grid,stats)
        self.grid.setMinimumHeight(min(220,40+29*len(stats)))
        self.grid.setMaximumHeight(min(220,40+29*len(stats)))
        self.paint_data()

    def paint_data(self):
        self.path.clear()
        self.series.clear()
        if not self.data:
            return
        mode = self.subset.currentData()
        truth = self.doc["truth"]!="none"
        if mode=="all":
            mode = "error" if truth else "rms"
        dim,title = {"error":(3,"水平误差 / m"),"height":(2,"天向位置 / m"),"rms":(4,"残差 RMS / m"),
                     "C":(5,"北斗钟差 / m"),"G":(6,"GPS 钟差 / m"),"E":(7,"Galileo 钟差 / m")}[mode]
        self.series.setLabel("left",title,color="#415f75")
        indices = np.array([r["i"] for r in self.data])
        spans = np.array([r["seg"] for r in self.data])
        connect = np.r_[spans[:-1]==spans[1:],False].astype(np.int32)
        if truth:
            xyz = np.array([r["reference"] or [np.nan]*3 for r in self.data])
            self.path.plot(xyz[:,0],xyz[:,1],pen=pg.mkPen("#243349",width=2,style=C.Qt.DashLine),connect=connect)
        for (k,w),color in zip(self.flags.items(),COLORS):
            if k not in self.doc["channels"] or not w.isChecked():
                continue
            values = np.array([r.get(k,[np.nan]*8) for r in self.data])
            # Use points for the ENU plot. Never draw a path through lost epochs.
            loc = values[np.isfinite(values[:,:2]).all(axis=1)]
            if len(loc):
                self.path.plot(loc[:,0],loc[:,1],pen=None,symbol="o",symbolBrush=color,
                               symbolPen=None,symbolSize=4 if "wls" in k else 5)
            signal = values[:,dim]
            links = connect.copy()
            valid = np.isfinite(signal)
            links[:-1] *= valid[:-1]&valid[1:]
            if np.any(valid):
                self.series.plot(indices,signal,pen=pg.mkPen(color,width=1.4),connect=links)
        hint = ("虚线为参考轨迹" if truth else "未提供真值，残差不代表定位精度")
        if mode in ("C","G","E"):
            hint = "显示该星座有观测的历元，钟差包含本地时标偏置"
        if self.step>1:
            hint += f"   ·   图形每 {self.step} 个历元显示一点，统计使用全量数据"
        if self.doc["ground_mode"]=="unmatched":
            hint += "   ·   没有匹配的 5G 观测"
        self.note.setText(hint+"   ·   坐标对应卫星天线")
        self.path.autoRange()
        self.series.autoRange()
