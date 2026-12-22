"""Inspect a sealed B directory. PBCH search and the optional Type-0 pass are distinct."""
from __future__ import annotations

from collections import Counter
from fractions import Fraction
from pathlib import Path
import json

from artifacts import ensure, lines, read_json, verify, no_duplicates
from desk import W, C, button, panel, box, row, label, restyle, table, fill, warn
from downlink import SCHEMA
from ssb import fields

NAMES = {"decoded":"已解码","uper_failed":"RRC 解析失败","skipped":"未请求 SIB1",
         "short":"本窗过短","no_coreset0":"无 CORESET0","crc_fail":"传输块 CRC 失败",
         "need_iq":"可用 IQ 不足","no_ssb":"未解出广播锚点","pending":"未取得有效传输块",
         "no_dci":"未取得有效下行调度"}


def directory(path):
    src = Path(path).resolve(strict=True)
    for b in (src/"B",src/"5g/B",src):
        if (b/"windows.jsonl").is_file() and (b/"observations.jsonl").is_file():
            return b.resolve(strict=True)
    raise ValueError("请选择含 B 子目录的下行结果，或选择原始解码 B 目录")


class Broadcast:
    def __init__(self,src):
        b = self.folder = directory(src)
        self.digest = verify(b,SCHEMA)
        self.provenance = read_json(b/"receipt.json")["provenance"]
        self.summary = read_json(b/"summary.json")
        self.windows = list(lines(b/"windows.jsonl"))
        ensure(len(self.windows)==self.summary["views"]>0,"解码窗数不符")
        self.offsets = []
        self.stats = Counter()
        with (b/"observations.jsonl").open("rb") as f:
            for i,w in enumerate(self.windows):
                ensure(w["window"]==i and w["factor"] in (2,3),"无效解码窗")
                self.offsets.append(f.tell())
                n = w["retained"]+w["recovered"]
                for _ in range(n):
                    event = json.loads(f.readline(),object_pairs_hook=no_duplicates)
                    obs = event["observation"]
                    ensure(event["window"]==i and event["segment"]==w["segment"] and
                           obs["epoch"]==self.provenance["link_id"],"广播记录与分窗不符")
                    self.stats["recovered" if obs.get("uses_future_anchor") else "decoded"] += 1
                self.stats["rrc"] += int((w.get("sib1",{}).get("rrc") or {}).get("status")=="decoded")
            ensure(not f.read(1) and all(self.stats[k]==self.summary[k] for k in ("decoded","recovered")),
                   "广播记录总数不符")
        self.signature = self.stamp()

    def stamp(self):
        def stat(name):
            s = (self.folder/name).stat()
            return s.st_size,s.st_mtime_ns,s.st_ino
        return tuple(stat(n) for n in ("receipt.json","windows.jsonl","observations.jsonl"))

    def page(self,index):
        ensure(self.signature==self.stamp(),"解码文件已改变，请重新打开")
        w = self.windows[index]
        rows = []
        with (self.folder/"observations.jsonl").open("rb") as f:
            f.seek(self.offsets[index])
            for _ in range(w["retained"]+w["recovered"]):
                obs = json.loads(f.readline(),object_pairs_hook=no_duplicates)["observation"]
                tick = (Fraction(int(obs["rx_tick"]))+Fraction(obs["rx_frac"]))*w["factor"]
                offset = tick-w["first_tick"]
                sample = w["from_sample"]+offset.numerator//offset.denominator
                frac = float(offset%1)
                source = "首窗重解" if obs.get("uses_future_anchor") else {
                    "search":"搜索","track":"跟踪","tracking":"跟踪"}.get(obs["source"],obs["source"])
                rows.append((sample,f"{frac:.6f}",obs["pci"],obs["sfn"],obs["half_frame"],
                             obs["ssb_index"],obs["mib_payload"],source))
        return rows,self.broadcast(index)

    def broadcast(self,index):
        w = self.windows[index]
        if w["status"]=="short":
            return "short",["连续段不足 1 ms，未跨缺口拼接。"],None
        if "sib1" not in w:
            return "skipped",["解码时选择“尝试解析 SIB1”可查看 Type0 调度和 RRC 字段。"],None
        sib = w["sib1"]
        log = self.folder/f"v{index:06d}/sib1/rx.log"
        ensure(log.resolve(strict=True).is_relative_to(self.folder) and not log.is_symlink(),"无效日志位置")
        records = []
        with log.open("r",encoding="utf-8",errors="replace") as f:
            for line in f:
                if line.startswith(("replay_ssb: ","replay_pdcch: ","replay_grant: ","sib1_tb: ")):
                    records.append((line.split(":")[0],fields(line)))
        def event(name):
            return next((data for k,data in records if k==name),{})
        sync = event("replay_ssb")
        grants = [d for k,d in records if k=="replay_grant" and d.get("status")=="ok"]
        control = [d for k,d in records if k=="replay_pdcch"]
        messages = []
        if "cfo_hz" in sync:
            messages.append(f"频偏估计  {sync['cfo_hz']} Hz    视图样本  {sync.get('file_sample','—')}")
        first = next(iter(sib["scheduling"]),{})
        if "k_ssb" in first:
            messages.append(f"k_SSB  {first['k_ssb']}    CORESET0  {first.get('coreset0','—')}    "
                            f"SearchSpace0  {first.get('search_space0','—')}")
        if control:
            valid = sum(d.get("status")=="crc_ok" for d in control)
            messages.append(f"PDCCH 校验通过  {valid} / {len(control)} 个检测时隙")
        if grants:
            d = grants[-1]
            messages.append(f"PDSCH  帧 {d['pdsch_frame']}   时隙 {d['pdsch_slot']}   "
                            f"{d['rb_count']} RB   MCS {d['mcs']}   RV {d['rv']}")
        rrc = sib["rrc"]
        if rrc:
            block, = sib["blocks"]
            ensure(block["crc"]=="ok","缺少传输块 CRC")
            messages.append(f"传输块  {block['bytes']} 字节    CRC 通过")
            if rrc["status"]=="decoded":
                data = rrc["fields"]
                rach = data.get("rach-ConfigCommon",{}).get("rach-ConfigGeneric",{})
                messages.append("PRACH 配置索引  "+str(rach.get("prach-ConfigurationIndex","—")))
            return rrc["status"],messages,rrc
        if first.get("status")=="no_coreset0":
            messages.append("本次 MIB 没有指向可用的 CORESET0。")
            state = "no_coreset0"
        elif any(d.get("status")=="crc_fail" for k,d in records if k=="sib1_tb"):
            state = "crc_fail"
        elif any(d.get("status")=="need_iq" for _,d in records):
            state = "need_iq"
        elif not sync or sync.get("status")!="ok":
            state = "no_ssb"
        elif control and not grants:
            state = "no_dci"
        else:
            state = "pending"
        return state,messages,dict(synchronization=sync,scheduling=sib["scheduling"],
                                  pdcch=control,grants=grants,exit_code=sib["exit_code"])


class BroadcastView(W.QWidget):
    def __init__(self):
        super().__init__()
        self.source = None
        self.setMinimumSize(900,620)
        root = box(self,margin=15,gap=10)
        head = panel(True,12)
        self.meta = label("选择已封存的下行解码结果","hint")
        self.page = W.QSpinBox()
        self.page.setRange(1,1)
        self.page.setPrefix("解码窗  ")
        self.page.setEnabled(False)
        self.page.valueChanged.connect(self.change)
        head.layout().addLayout(row(label("下行广播","title"),self.meta,None,self.page,
                                    button("打开解码",self.pick,"primary")))
        root.addWidget(head)
        stats = panel(True,12)
        self.numbers = []
        for name in ("连续段","解码窗","直接 PBCH","重解 PBCH","含 SIB1 的窗","不足 1 ms"):
            group = box(gap=3)
            value = label("—","metric")
            group.addWidget(label(name,"hint"))
            group.addWidget(value)
            self.numbers.append(value)
            stats.layout().addLayout(group,1)
        root.addWidget(stats)
        above = panel(margin=12)
        self.frame = label("时间位置按原始接收文件计算","hint")
        above.layout().addLayout(row(label("PBCH 与 MIB","title"),self.frame,None))
        self.grid = table(("原始样本","小数样本","PCI","SFN","半帧","SSB 索引","MIB","来源"))
        self.grid.setMinimumHeight(138)
        for i,width in ((0,150),(1,108),(6,115)):
            self.grid.horizontalHeader().setSectionResizeMode(i,W.QHeaderView.Interactive)
            self.grid.setColumnWidth(i,width)
        above.layout().addWidget(self.grid,1)
        above.layout().addWidget(label("此表保留全部解码事件，含未与发射记录配对的行。","hint"))
        root.addWidget(above,5)
        below = panel(margin=12)
        self.state = label("未加载","hint")
        below.layout().addLayout(row(label("SIB1 独立解码","title"),self.state,None,
                                     label("每窗单独搜索，相邻窗可重叠","hint")))
        columns = row()
        self.details = label("","key",True)
        self.details.setAlignment(C.Qt.AlignTop|C.Qt.AlignLeft)
        self.details.setTextInteractionFlags(C.Qt.TextSelectableByMouse)
        columns.addWidget(self.details,4)
        self.data = W.QPlainTextEdit()
        self.data.setReadOnly(True)
        self.data.setPlaceholderText("通过校验的 RRC 字段或诊断记录")
        self.data.setMinimumHeight(133)
        columns.addWidget(self.data,5)
        below.layout().addLayout(columns,1)
        root.addWidget(below,4)

    def pick(self):
        folder = W.QFileDialog.getExistingDirectory(self,"选择下行解码 B 目录或上级结果目录")
        if folder:
            try:
                self.open(folder)
            except Exception as err:
                warn(self,err)

    def open(self,folder):
        self.source = data = Broadcast(folder)
        meta = data.summary
        self.meta.setText(f"试次  {data.provenance['link_id'][:8]}   ·   {meta['original_samples']:,} 个原始样本")
        self.meta.setToolTip(f"{data.folder}\nSHA-256   {data.digest}")
        for value,k in zip(self.numbers,("segments","views","decoded","recovered","rrc","short")):
            value.setText(str(meta.get(k,data.stats[k])))
        self.page.blockSignals(True)
        self.page.setRange(1,len(data.windows))
        self.page.setValue(1)
        self.page.blockSignals(False)
        self.page.setEnabled(len(data.windows)>1)
        self.change()

    def change(self):
        if not self.source:
            return
        index = self.page.value()-1
        try:
            rows,(state,messages,data) = self.source.page(index)
            w = self.source.windows[index]
            fill(self.grid,rows)
            self.frame.setText(f"段 {w['segment']}    /    {w['factor']*15.36:g} MS/s    /    本窗保留 {len(rows)} 条")
            self.state.setText(NAMES[state])
            restyle(self.state,"ok" if state=="decoded" else "hint" if state=="skipped" else "warn")
            self.details.setText("\n".join(messages))
            self.data.setPlainText(json.dumps(data,indent=2,ensure_ascii=False) if data else "")
        except Exception as err:
            self.state.setText("读取失败")
            restyle(self.state,"warn")
            self.frame.clear()
            self.data.clear()
            self.grid.setRowCount(0)
            self.details.setText(str(err))
