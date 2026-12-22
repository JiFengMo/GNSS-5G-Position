"""Private survey catalogue, fixed-gain repeatability and holdout checks."""
from __future__ import annotations
from pathlib import Path

from artifacts import ensure,read_json,safe_out,save_new,verify
import calibration as cal
import stations
import repeat_review as review
from desk import C,W,Worker,Location,box,row,panel,button,label,choose,table,fill,number,warn
from offline_ui import Progress, destination, grid, open_local,decimal
from view_delay import SERIES, METRICS, result_path


def metric_name(v):
    return next((name for key,name,_ in METRICS if key==v),v)


class Library(W.QDialog):
    def __init__(self,root,parent):
        super().__init__(parent)
        self.setWindowTitle("标定库")
        self.resize(1000,450)
        self.entries = []
        layout = box(self,margin=14)
        self.loc = Location("含各次标定子目录的文件夹","dir",root)
        layout.addLayout(row(label("标定库","title"),self.loc,button("扫描",self.reload)))
        self.grid = table(["状态","安装编号","模板","序列","算法","试次","增益组合","来源","版本"])
        self.grid.itemDoubleClicked.connect(lambda _:self.pick())
        layout.addWidget(self.grid,1)
        self.message = label("","hint",True)
        layout.addWidget(self.message)
        self.grid.itemSelectionChanged.connect(self.detail)
        layout.addLayout(row(None,button("取消",self.reject),button("选择标定",self.pick,"primary")))
        self.reload()

    def reload(self):
        try:
            self.entries = cal.catalogue(self.loc.value())
            fill(self.grid,[["通过" if r["state"]=="verified" else "损坏",r.get("installation"),r.get("profile"),
                            SERIES.get(r.get("series")),metric_name(r.get("metric")),r.get("trials"),r.get("gain_pairs"),
                            ("实采" if r.get("physical") else "模拟") if "physical" in r else None,
                            r.get("sha256","")[:10]] for r in self.entries])
            self.message.setText("请选择版本" if self.entries else "未找到标定版本，检查上方父目录")
            if self.entries:
                self.grid.selectRow(0)
        except Exception as exc:
            self.entries = []
            fill(self.grid,[])
            self.message.setText(str(exc))

    def detail(self):
        i = self.grid.currentRow()
        if 0<=i<len(self.entries):
            r = self.entries[i]
            self.message.setText(r["folder"]+"   "+r.get("error",""))

    def pick(self):
        i = self.grid.currentRow()
        if 0<=i<len(self.entries) and self.entries[i]["state"]=="verified":
            self.selected = self.entries[i]
            self.accept()


class CalibrationTask(Progress):
    def __init__(self,out):
        super().__init__("开始比较",{"fit":"读取独立测量距离","compare":"汇总原始时延","stations":"对齐终端标记与测距窗","apply":"核验并补偿各窗","done":"写入校验记录"})
        self.mode = choose([("重复性比较","compare"),("集中标定","fit"),("应用标定","apply"),
                            ("沿途分段","stations"),("多点标定","route_fit"),("多轮诊断","review")])
        self.series = choose([(v,k) for k,v in SERIES.items()])
        self.estimator = choose([(v,k) for k,v,_ in METRICS])
        self.basis = choose([("按增益组合查表","table"),("增益线性模型","affine")])
        head = panel(margin=13)
        head.layout().addLayout(row(label("设备标定","title"),self.mode,self.series,self.estimator,self.basis,None,
                                    button("打开诊断",self.open_review),button("标定库",self.library)))
        self.text = label("","hint",True)
        head.layout().addWidget(self.text)
        self.rows = []
        self.trial_table = table(["试次","模板","来源","记录距离 / m","补录距离 / m","测量依据","分析目录"])
        self.trial_table.setMinimumHeight(125)
        self.trial_table.setMaximumHeight(200)
        self.trial_table.setEditTriggers(W.QAbstractItemView.DoubleClicked|W.QAbstractItemView.EditKeyPressed)
        head.layout().addWidget(self.trial_table)
        self.entry = Location("选择含 C/report.json 的时延分析目录")
        self.import_list = button("导入测量清单",self.load_surveys)
        head.layout().addLayout(row(self.entry,button("添加试次",self.add),self.import_list,button("移除",self.remove),
                                    button("清空列表",self.clear)))
        self.options = grid()
        self.installation = W.QLineEdit()
        self.installation.setPlaceholderText("注明天线、线缆和时钟安装编号，换装需另建版本")
        self.terminal = Location("同一试次的终端原始目录，包含 events.jsonl 和 capture.json")
        self.options.addRow("终端记录",self.terminal)
        self.trim = decimal(0.,0.,100000.,1," ms",50.)
        self.trim.setToolTip("从到达后和离开前各留出这段时间。该选择将写入报告。")
        self.use_model = W.QCheckBox("同时应用独立标定")
        self.station_options = W.QWidget()
        self.station_options.setLayout(row(self.trim,self.use_model,None))
        self.use_model.toggled.connect(self.toggle)
        self.options.addRow("边界留量",self.station_options)
        self.options.addRow("安装编号",self.installation)
        self.model = Location("选择含 model.json 的标定版本目录")
        self.options.addRow("标定版本",self.model)
        self.out = Location("每次保留新版本","dir",out)
        self.options.addRow("保存至",self.out)
        head.layout().addLayout(self.options)
        self.form.addWidget(head)
        self.mode.currentIndexChanged.connect(self.toggle)
        self.toggle()
        self.ready.connect(self.inspect_result)

    def toggle(self):
        op = self.mode.currentData()
        route = op in ("stations","route_fit")
        apply = op=="apply" or (op=="stations" and self.use_model.isChecked())
        self.options.setRowVisible(self.terminal,route)
        self.options.setRowVisible(self.station_options,route)
        self.use_model.setVisible(op=="stations")
        self.basis.setVisible(op in ("fit","route_fit"))
        self.import_list.setVisible(op=="fit")
        self.options.setRowVisible(self.installation,apply or op in ("fit","route_fit"))
        self.options.setRowVisible(self.model,apply)
        self.estimator.setEnabled(op not in ("apply","review"))
        self.series.setEnabled(op not in ("apply","review"))
        self.trial_table.setColumnHidden(4,route or op in ("compare","review"))
        self.trial_table.setColumnHidden(5,route or op in ("compare","review"))
        self.run.setText({"review":"检查全部序列","compare":"开始比较","fit":"建立版本","apply":"应用标定","stations":"分段统计","route_fit":"建立版本"}[op])
        self.text.setText({"compare":"添加相同设备和模板的多轮时延结果，比较轮内波动与各轮中位数。保留缺测、增益变化和中止状态。",
               "review":"可混合添加多种模板，逐窗保留失败、增益与算法差异。完整固定增益试次按设备、模板和记录距离分组，同时检查 SSB 与 PRS 的共同变化。",
               "fit":"使用独立测量的静态距离。原记录无距离时，双击填写补录距离与测量依据。仅使用完整、独立的试次。",
               "stations":"选一轮连续记录，以终端到达与离开标记划定停留段。跨越边界的窗口单列。原始相对变化以首个有延迟结果的停留点为基准。",
               "route_fit":"选择一轮完整的多测点标定实验。各测点必须记录独立测量距离，同一录包的其他片段不能用于验证。",
               "apply":"选择一个未参与标定的试次。序列与算法取自标定版本，补录距离只用于评估。安装编号须按现场独立填写。"}[op])

    def library(self):
        view = Library(self.out.value(False),self)
        if view.exec()==W.QDialog.Accepted:
            x = view.selected
            if self.mode.currentData()=="stations":
                self.use_model.setChecked(True)
            else:
                self.mode.setCurrentIndex(2)
            self.series.setCurrentIndex(self.series.findData(x["series"]))
            self.estimator.setCurrentIndex(self.estimator.findData(x["metric"]))
            self.model.set(x["folder"])

    def add(self):
        try:
            self.include(self.entry.value())
            self.entry.set("")
        except Exception as e:
            warn(self,e)

    def include(self,path,source=None):
        p = result_path(path)
        d = read_json(p/"C/report.json")
        ensure("setup" in d and d["schema"]=="toa-internal-delays/v1","请选择带设备参数的 5G 测量结果")
        ident = d["inputs"]["link_id"]
        ensure(not any(item[1]==ident for item in self.rows),"试次已加入")
        data = source or {}
        ensure(ident==data.get("link_id",ident),"试次与距离清单不符")
        known = {v.get("distance_m") for v in d["survey"].values() if v.get("distance_m") is not None}
        if not self.rows and self.mode.currentData()!="apply" and self.series.currentData() not in d["measurements"]:
            self.series.setCurrentIndex(self.series.findData(next(iter(d["measurements"]))))
        i = len(self.rows)
        self.rows.append((p,ident))
        self.trial_table.insertRow(i)
        for j,s in enumerate([ident,d["setup"]["profile"],"实采" if d["inputs"]["physical"] else "模拟",
                              " / ".join(map(str,sorted(known))) or "—",data.get("distance_m"),data.get("evidence"),p]):
            cell = W.QTableWidgetItem("" if s is None else str(s))
            if j not in (4,5):
                cell.setFlags(cell.flags()&~C.Qt.ItemIsEditable)
            else:
                cell.setBackground(W.QApplication.palette().alternateBase())
            cell.setToolTip(cell.text())
            self.trial_table.setItem(i,j,cell)
        self.trial_table.selectRow(i)

    def load_surveys(self):
        file = W.QFileDialog.getOpenFileName(self,"导入外部距离记录","","测量清单 (*.json)")[0]
        if file:
            try:
                _,_,install,entries = cal.manifest_paths(file)
                ensure(not self.rows,"导入前请清空当前选择")
                self.installation.setText(install)
                for p,data in entries:
                    self.include(p,data)
            except Exception as e:
                warn(self,e)

    def remove(self):
        i = self.trial_table.currentRow()
        if 0<=i<len(self.rows):
            self.rows.pop(i)
            self.trial_table.removeRow(i)

    def clear(self):
        self.trial_table.setRowCount(0)
        self.rows.clear()

    def prepare(self):
        op = self.mode.currentData()
        ensure(self.rows,"先添加时延分析结果")
        tag = self.installation.text().strip()
        apply = op=="apply" or (op=="stations" and self.use_model.isChecked())
        ensure((op in ("compare","stations","review") and not apply) or tag,"请确认并填写安装编号")
        paths = []
        trials = []
        for i,(p,ident) in enumerate(self.rows):
            entry = dict(link_id=ident,result=str(p))
            if op in ("fit","apply"):
                distance,reason = (self.trial_table.item(i,j).text().strip() for j in (4,5))
                ensure(bool(distance)==bool(reason),"补录距离与测量依据需要同时填写")
                if distance:
                    d = float(distance)
                    ensure(0<=d<=1e9,"距离必须是非负有限值")
                    entry.update(distance_m=d,evidence=reason)
            trials.append(entry)
            paths.append(p)
        target = destination(self.out.value(),op)
        series,metric,kind = self.series.currentData(),self.estimator.currentData(),self.basis.currentData()
        if op in ("stations","route_fit"):
            ensure(len(paths)==1,"沿途分段时请只添加一轮连续记录")
            terminal,trim = self.terminal.value(),self.trim.value()
        if apply:
            ensure(len(trials)==1,"应用时请只选择一个独立试次")
            model = self.model.value()
            info = trials[0]
        def execute(progress):
            if op=="stations":
                return stations.review(paths[0],terminal,target,series,metric,guard_ms=trim,
                        model=model if apply else None,installation=tag if apply else None,notify=progress)
            if op=="route_fit":
                return stations.train(paths[0],terminal,target,tag,series,metric,guard_ms=trim,kind=kind,notify=progress)
            if op=="review":
                return review.run(paths,target,progress)
            if op=="compare":
                return cal.compare(paths,target,series,metric,progress)
            if op=="fit":
                safe_out(target,paths)
                manifest = target.with_suffix(".surveys.json")
                target.parent.mkdir(parents=True,exist_ok=True)
                save_new(manifest,dict(schema="toa-surveys/v1",installation=tag,trials=trials))
                return cal.train(manifest,target,series,metric,kind,progress)
            return cal.apply(model,paths[0],tag,target,link_id=info["link_id"],distance_m=info.get("distance_m"),
                             evidence=info.get("evidence"),notify=progress)
        return execute,target

    def describe(self,result):
        op = result["stage"]
        self.log.appendPlainText("SHA256  "+result["sha256"])
        if op=="review":
            return f"{result['trials']} 次记录   ·   {result['groups']} 组固定增益序列   ·   {result['incomplete']} 次不完整"
        if op=="stations":
            return f"{result['visits']} 个停留段   ·   段内 {result['classified']} / {result['rows']} 窗   ·   标记问题 {result['issues']} 项"
        if op=="fit":
            return f"标定已保存   ·   {result['trials']} 次测量   ·   {result['gain_pairs']} 组增益"
        if op=="apply":
            return f"已补偿 {result['corrected']} / {result['rows']} 窗   ·   非正距离 {result['nonpositive']}"
        fraction = f"{result['accepted']} / {result['rows']}"
        return f"{result['trials']} 次记录   ·   {fraction} 个可用窗   ·   中位数跨度 {number((result['medians_ns'] or {}).get('span'))} ns"

    def open_review(self):
        path = W.QFileDialog.getExistingDirectory(self,"选择多轮诊断结果")
        if path:
            self.inspect_result(Path(path))

    def inspect_result(self,path):
        try:
            view = Review if read_json(path/"receipt.json")["schema"]==review.SCHEMA else Summary
            view(path,self).exec()
        except Exception as exc:
            warn(self,exc)


class Summary(W.QDialog):
    def __init__(self,folder,parent):
        super().__init__(parent)
        self.setWindowTitle("标定与复测")
        self.resize(950,425)
        schema = read_json(folder/"receipt.json")["schema"]
        verify(folder,schema)
        root = box(self,margin=15)
        d = read_json(folder/("model.json" if schema==cal.MODEL else "report.json"))
        real = d["setup"]["physical"] if schema==cal.MODEL else d["physical"]
        root.addLayout(row(label(SERIES[d["series"]],"title"),label(metric_name(d["metric"]),"key"),
                           label("实采" if real else "模拟","hint"),None,button("打开目录",lambda:open_local(folder))))
        if schema==stations.SCHEMA:
            v = table(["测点","实测 / m","有效窗","中位 / ns","标准差 / ns","相对 / m","补偿 / m","误差 RMS / m"])
            rows = []
            for q in d["visits"]:
                a = q["delays_ns"] or {}
                rows.append([q["point"],number(q["distance_m"]),f"{q['delays']} / {q['rows']}",
                       number(a.get("median")),number(a.get("stdev")),number(q.get("delta_delay_m")),
                       number((q["ranges_m"] or {}).get("median")),number((q["error_m"] or {}).get("rmse"))])
            skip = sum(z["rows"] for z in d["unassigned"].values())
            note = f"相对变化以首个有结果的测点为基准。段外或跨界 {skip} 个窗口，标记问题 {len(d['issues'])} 项。"
            if any(not a.get("same_fixed_gains",False) for a in d["visits"]):
                note += "各点增益可能不同，详见原始记录。"
        elif schema==cal.COMPARE:
            v = table(["试次","有效窗","中位数 / ns","标准差 / ns","最小 / ns","最大 / ns","增益变化窗","状态"])
            rows = []
            for q in d["trials"]:
                a = q["delays_ns"] or {}
                rows.append([q["link_id"],f"{q['accepted']} / {q['n']}",
                        *(number(a.get(k)) for k in ("median","stdev","minimum","maximum")),q["gain_transition"],
                        "完整" if q["complete"] else "诊断"])
            note = ("同一固定增益" if d["same_fixed_gains"] else "存在增益差异或未知增益")+"，未扣除设备时延"
        elif schema==cal.MODEL:
            v = table(["发射 / dB","接收 / dB","试次","偏移 / ns","最小 / ns","最大 / ns"])
            rows = []
            for q in d["parameters"]["cells"]:
                s = q["across_trials_ns"]
                rows.append([*q["gains"],s["n"],number(q["offset_ns"]),number(s["minimum"]),number(s["maximum"])])
            note = f"{d['installation']}  ·  {d['parameters']['kind']}  ·  待独立验证"
        else:
            v = table(["距离 / m","样本","均值","中位数","最小","最大","标准差"])
            rows = []
            for k,title in (("all_uncorrected_m","补偿前全部"),("paired_uncorrected_m","补偿前同窗"),("corrected_m","补偿后")):
                x = d[k] or {}
                rows.append([title,x.get("n"),*(number(x.get(c)) for c in ("mean","median","minimum","maximum","stdev"))])
            note = f"独立距离 {number(d['truth_m'])} m   ·   非正 {d['nonpositive']} 窗   ·   "+"   ".join(f"{k} {v}" for k,v in d["statuses"].items())
        fill(v,rows)
        root.addWidget(v,1)
        root.addWidget(label(note,"hint",True))
        root.addLayout(row(None,button("关闭",self.accept,"primary")))


REVIEW_METRICS = [(name,key) for key,name,_ in METRICS]+[
    ("相位斜率 − 主峰","phase_minus_peak_ns"),("首径 − 主峰","first_minus_peak_ns"),
    ("同周期 PRS − SSB","prs_minus_ssb_ns"),("五次组合 − 单次中位","five_minus_single_median_ns"),
    ("按速率回读换算","readback_seconds_ns"),("PPS 敏感性","pps_sensitivity_ns")]


class Review(W.QDialog):
    def __init__(self,folder,parent=None):
        super().__init__(parent)
        self.setWindowTitle("多轮测距诊断")
        self.folder = Path(folder).resolve()
        self.digest = verify(self.folder,review.SCHEMA)
        self.doc = read_json(self.folder/"report.json")
        self.exporting = None
        self.export_button = button("导出报告",self.save_report)
        self.export_button.setToolTip("生成一份内部使用的离线 HTML，保留全部试次和窗口。")
        self.resize(1150,720)
        root = box(self,margin=16,gap=12)
        self.mode = choose(REVIEW_METRICS)
        self.filt = choose([("全部序列","all")]+[(v,k) for k,v in SERIES.items()])
        n = len(self.doc["trials"])
        root.addLayout(row(label("多轮诊断","title"),label(f"{n} 次记录","key"),self.filt,self.mode,None,
                           self.export_button,button("查看数据文件",lambda:open_local(folder)),button("关闭",self.close)))
        self.description = label("","hint",True)
        root.addWidget(self.description)
        self.tabs = W.QTabWidget()
        root.addWidget(self.tabs,1)
        self.groups = table(["模板","设备组","序列","TX / RX","距离 / m","有效轮","有效窗","轮内标准差 / ns","跨轮跨度 / ns"])
        self.records = table(["试次","模板","序列","状态","主峰窗","选中指标","中位数 / ns","标准差 / ns","未通过原因"])
        self.intervals = table(["试次","模板","序列","起始周期","结束（不含）","TX / dB","RX / dB","主峰窗","中位数 / ns","标准差 / ns"])
        for w,title in ((self.groups,"固定增益组"),(self.records,"全部试次"),(self.intervals,"按增益时段")):
            self.tabs.addTab(w,title)
        self.tabs.currentChanged.connect(self.refresh)
        self.mode.currentIndexChanged.connect(self.refresh)
        self.filt.currentIndexChanged.connect(self.refresh)
        root.addWidget(label("用同一设备组和记录距离分组。距离空白时无法验证几何条件相同。"
                             "统计描述所选试次，不进行偏移补偿。所有窗口保存在 windows.csv。","hint",True))
        self.refresh()

    def save_report(self):
        if self.exporting is not None:
            return
        target,_ = W.QFileDialog.getSaveFileName(self,"内部诊断另存为",str(self.folder)+".html",
                                                 "HTML 报告 (*.html)")
        if target:
            self.export_to(Path(target))

    def export_to(self,target):
        from campaign_report import render
        if self.exporting is not None:
            return
        self.export_button.setEnabled(False)
        self.export_button.setText("正在导出")
        self.exporting = worker = Worker(lambda _p:render(self.folder,target,checksum=self.digest),self)
        worker.done.connect(self.exported)
        worker.error.connect(self.export_error)
        worker.finished.connect(self.export_finished)
        worker.start()

    def exported(self,result):
        self.description.setText(f"已保存内部报告 {result['file']}  ·  {result['trials']} 次记录  ·  {result['windows']} 行")

    def export_error(self,text):
        warn(self,text)

    def export_finished(self):
        self.export_button.setText("导出报告")
        self.export_button.setEnabled(True)
        self.exporting.deleteLater()
        self.exporting = None

    def done(self,code):
        if self.exporting is None:
            super().done(code)

    def closeEvent(self,event):
        if self.exporting is not None:
            event.ignore()
        else:
            super().closeEvent(event)

    def refresh(self):
        active = self.tabs.currentIndex()
        name = self.filt.currentData()
        metric = self.mode.currentData()
        self.mode.setEnabled(active!=2)
        groups,records,intervals = [],[],[]
        for g in self.doc["groups"]:
            if name not in ("all",g["series"]):
                continue
            r = g["metrics"][metric]
            s,m = r["within_stdev_ns"],r["medians_ns"]
            span = number(m["span"]) if m and m["n"]>=2 else "—"
            within = number(s["minimum"])+" – "+number(s["maximum"]) if s else "—"
            groups.append([g["profile"],str(g["setup"])+(" · 实采" if g["physical"] else " · 模拟"),
                           SERIES.get(g["series"],g["series"]),f"{g['tx_db']:g} / {g['rx_db']:g}",
                           number(g["distance_m"]),f"{r['trials']} / {len(g['trials'])}",
                           f"{r['observations']} / {g['rows']}",within,span])
        for t in self.doc["trials"]:
            for k,r in t["measurements"].items():
                if name not in ("all",k):
                    continue
                fields = [t["index"],t["profile"],SERIES.get(k,k)]
                status = "完整" if t["complete"] else "仅诊断"
                if not t["physical"]:
                    status += " · 模拟"
                vals = r["usable"][metric] or {}
                reasons = "  ".join(f"{why} × {count}" for why,count in r["failures"].items())
                records.append([*fields,status,f"{r['accepted']} / {r['rows']}",vals.get("n",0),
                                number(vals.get("median")),number(vals.get("stdev")),reasons or "—"])
                for x in r["intervals"]:
                    p = x["peak_ns"] or {}
                    intervals.append([*fields,x["first"],x["stop"],x["tx_db"],x["rx_db"],
                                      f"{x['accepted']} / {x['rows']}",number(p.get("median")),number(p.get("stdev"))])
        fill(self.groups,groups)
        fill(self.records,records)
        fill(self.intervals,intervals)
        self.description.setText([
            "每轮取中位数，跨轮跨度为最大值与最小值之差。只比较完整且增益固定的记录。单轮不计算跨轮跨度。",
            "按添加顺序列出全部记录。所选指标只在有效窗内统计，未提供的估计不补零。悬停单元格可看完整内容。",
            "各连续时段分别统计主峰。周期从 0 开始，结束值不包含在内。增益空白表示切换中或无法确认。"][active])
