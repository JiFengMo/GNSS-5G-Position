"""A verified A-layer handoff is the only input to this page."""
from desk import C, W, Location, button, choose, label, panel, row
from downlink import Search
from intake import Intake, handoff_batch
from offline_ui import Progress, destination, grid


class IntakeTask(Progress):
    satellite = C.Signal(object)
    position = C.Signal(object)
    load_pair = C.Signal(object)

    def __init__(self,capture,replay,engine,out,l1="",solver=""):
        super().__init__("开始处理",{"list":"读取下一项","handoff":"复核交接清单、收发记录和全部分卷",
            "audit":"核验原始输入","ssb":"同步与广播解码","toa":"计算逐次时延",
            "b1c":"北斗捕获、跟踪和解码","observations":"提取卫星观测","seal":"封存分析结果",
            "l1":"捕获并跟踪 GPS / Galileo","l1-pvt":"提取广播星历并定位",
            "align":"对齐卫星观测","position":"解算位置和钟差","statistics":"生成轨迹统计",
            "done":"核对本阶段输出","reuse":"核验已有记录"})
        self.programs = dict(capture=capture,replay=replay,engine=engine,l1=l1,solver=solver)
        top = panel()
        self.form.addWidget(top)
        self.mode = choose([("核验并分析","all"),("只核验","audit")])
        self.many = W.QCheckBox("批量处理")
        top.layout().addLayout(row(label("导入交接包","title"),self.mode,self.many,None,
                        label("从原始数据开始，结果单独保存","hint")))
        self.fields = f = grid()
        top.layout().addLayout(f)
        self.folder = Location("请选择包含 handoff.json 的目录")
        self.expected = W.QLineEdit()
        self.expected.setPlaceholderText("可选，填写交接时独立保存的 64 位 SHA-256 摘要")
        self.manifest = Location("index.csv 或 JSON 数组，逐包核验","file")
        self.out = Location("选择内部结果的保存位置","dir",out)
        for k,v in (("交接目录",self.folder),("批量清单",self.manifest),("清单摘要",self.expected),
                    ("结果保存至",self.out)):
            f.addRow(k,v)
        self.help = label("","hint",True)
        top.layout().addWidget(self.help)
        detail = panel()
        self.form.addWidget(detail)
        detail.layout().addLayout(row(label("分析范围","title"),None,label("下行选项","hint")))
        self.recover = W.QCheckBox("补查首窗 PBCH")
        self.predict = W.QCheckBox("首个 SSB 引导 PRS")
        self.path = W.QCheckBox("增加 SSB 相位斜率与首径")
        self.rrc = W.QCheckBox("尝试解析 SIB1")
        detail.layout().addLayout(row(self.recover,self.predict,self.path,self.rrc,None))
        self.workers = W.QSpinBox()
        self.workers.setRange(0,16)
        self.workers.setSpecialValueText("自动")
        self.workers.setToolTip("0 为自动，最多使用 8 线程。1 为串行，最大可设 16。")
        self.separate = W.QCheckBox("主峰与首径分两遍复核")
        self.separate.setEnabled(False)
        self.path.toggled.connect(self.separate.setEnabled)
        detail.layout().addLayout(row(label("下行搜索线程","key"),self.workers,self.separate,None))
        self.detail = detail
        self.receivers = choose([("北斗 + GPS + Galileo","both"),("北斗 B1C","b1c"),("GPS / Galileo","l1")])
        if not l1:
            self.receivers.setCurrentIndex(1)
            self.receivers.setEnabled(False)
        detail.layout().addLayout(row(label("卫星信号","key"),self.receivers,None,
                                  label("仅当交接包中含卫星 IQ 时处理","hint")))
        detail.layout().addWidget(label("双端日志齐全时计算时延。只有下行接收文件时仅解码。"
            "卫星解可单独查看，联合定位还需核实设备时间、安装信息和标定记录。","hint",True))
        self.details = label("结果生成后可分别查看时延和卫星观测。","hint",True)
        links = panel()
        self.form.addWidget(links)
        self.satellite_view = button("北斗观测",lambda:self.open_satellite("b1c"))
        self.l1_view = button("GPS / Galileo",lambda:self.open_satellite("l1"))
        self.trajectory = button("定位轨迹",self.open_trajectory)
        self.transfer = button("填入融合页",self.prefill)
        self.view.setText("查看时延")
        self.satellite_view.setEnabled(False)
        self.l1_view.setEnabled(False)
        self.trajectory.setEnabled(False)
        self.transfer.setEnabled(False)
        actions = row(self.details,self.satellite_view,self.l1_view,self.trajectory,self.transfer)
        actions.setStretch(0,1)
        links.layout().addLayout(actions)
        self.mode.currentIndexChanged.connect(self.refresh)
        self.many.toggled.connect(self.switch_list)
        self.refresh()

    def switch_list(self):
        self.expected.clear()
        self.refresh()

    def refresh(self):
        many = self.many.isChecked()
        for widget,visible in ((self.folder,not many),(self.manifest,many)):
            self.fields.setRowVisible(widget,visible)
        self.detail.setEnabled(self.mode.currentData()=="all")
        self.help.setText("清单摘要针对整个批量文件。CSV 逐行核对 handoff 与 handoff_sha256，JSON 可为每项填写 sha256。"
                          if many else "留空清单摘要时仅核验内部一致性。清单以外的附加文件将使校验失败。")

    def prepare(self):
        target = destination(self.out.value(),"intake")
        many = self.many.isChecked()
        path = self.manifest.value() if many else self.folder.value()
        checksum = self.expected.text().strip() or None
        options = Search(6,self.recover.isChecked(),self.path.isChecked(),self.rrc.isChecked(),
                         workers=self.workers.value(),separate_paths=self.path.isChecked() and self.separate.isChecked())
        predict = self.predict.isChecked()
        audit = self.mode.currentData()=="audit"
        self.satellite_view.setEnabled(False)
        self.l1_view.setEnabled(False)
        self.trajectory.setEnabled(False)
        self.transfer.setEnabled(False)
        self.details.setText("请等待处理结束。")
        self.source = path
        receivers = self.receivers.currentData()
        def operation(progress):
            pipe = Intake(**self.programs,receivers=receivers,options=options,predict=predict,audit_only=audit,notify=progress)
            if many:
                return handoff_batch(path,target,pipe,checksum)
            return pipe.execute(dict(handoff=path),target,checksum)
        return operation,target

    def failed(self,text):
        self.details.setText("操作中止，已写文件保留。")
        super().failed(text)

    @C.Slot(object)
    def complete(self,result):
        super().complete(result)
        if "batch" in result:
            b = result["batch"]
            self.details.setText(f"{b['pinned_items']} 项有独立摘要，{b['missing_counterpart']} 项缺少对端，详情见 index.jsonl。")
            self.log.appendPlainText("批量清单摘要  "+b["source_sha256"])
            self.log.appendPlainText("批量结果摘要  "+result["sha256"])
            return
        branches = result["analyses"]
        cell = branches.get("5g",{})
        self.view.setEnabled("counts" in cell or "decoder" in cell)
        self.view.setText("查看广播" if "decoder" in cell and "counts" not in cell else "查看时延")
        self.satellite_view.setEnabled("b1c" in branches)
        self.l1_view.setEnabled("l1" in branches)
        self.trajectory.setEnabled("position" in branches)
        self.transfer.setEnabled(bool({"b1c","l1"} & branches.keys()) and "counts" in cell and
                                 result["mapping_status"]=="overlap" and result["physical"])
        self.log.appendPlainText("清单摘要  "+result["source_sha256"])
        for k,v in cell.get("counts",{}).items():
            self.log.appendPlainText(f"{k}   {v[0]} / {v[1]}")
        if "b1c" in branches:
            b = branches["b1c"]
            self.log.appendPlainText(f"北斗 B1C    {b['frames']} 帧电文   ·   {b['fixes']} 个定位历元")

        if "l1" in branches:
            x = branches["l1"]
            detail = "   ".join(f"{k} {n}" for k,n in x["systems"].items()) or "未定位"
            self.log.appendPlainText(f"GPS / Galileo    {x['frames']} 条电文   ·   {x['ephemerides']} 份星历   ·   {detail}")
        if "position" in branches:
            p = branches["position"]
            self.log.appendPlainText(f"卫星定位    WLS {p['valid']['gnss_wls']}    EKF {p['valid']['gnss_ekf']}   ·   未使用 5G 观测")
        elif result.get("position_status")=="no_valid_receiver_fix":
            self.log.appendPlainText("未形成有效卫星解，已保留捕获、跟踪与电文记录。")

    def describe(self,result):
        tag = "实采" if result["physical"] else "模拟或离线导入"
        mapping = {"no_overlap":"无共同区间","simulation":"模拟关联","unresolved":"时间关联未确认",
                   "overlap":"有共同时间区间","not_requested":"未申请关联"}
        self.details.setText(f"{tag}   ·   {result['profile']}   ·   {result['bytes']/1e6:.2f} MB   ·   "
                             +mapping.get(result["mapping_status"],result["mapping_status"]))
        self.log.appendPlainText("外部摘要一致" if result["pinned"] else "内部一致，未提供外部摘要")
        if result["status"]=="missing_counterpart":
            return "校验通过，缺少对端记录，未计算时延"
        if result["status"]=="verified":
            return "交接包核验通过"
        cell = result["analyses"].get("5g",{})
        if cell.get("provenance")=="diagnostic":
            return "原记录不完整，时延仅供诊断"
        if cell.get("stage")=="decode":
            return "已解码下行，缺少发射日志，未计算时延"
        return "交接包处理完成"

    def inspect(self):
        if self.latest:
            self.ready.emit(self.latest/"5g")

    def open_satellite(self,name):
        if self.latest:
            self.satellite.emit(self.latest/name)

    def open_trajectory(self):
        if self.latest:
            self.position.emit(self.latest/"position")

    def prefill(self):
        if self.latest:
            self.load_pair.emit((self.source,self.latest))
