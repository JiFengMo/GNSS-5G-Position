"""Inspect measured delays without losing unsuccessful windows or gain evidence."""
from __future__ import annotations

import csv
from pathlib import Path
import math

import numpy as np
import pyqtgraph as pg

from analyze import SCHEMA
from artifacts import ensure, read_json, verify
from desk import W,C,G,button,panel,box,row,label,restyle,table,fill,number,warn

SERIES = {"ssb.peak":"SSB  主峰", "ssb.with_prior":"SSB  含首窗重解",
          "prs.guided":"PRS  逐帧引导", "prs.from_first":"PRS  首帧预测",
          "srs.single":"SRS  单次", "srs.five":"SRS  五次一组"}
STATES = {"ok":"通过", "ambiguous":"歧义", "no_ssb":"无锚点", "unconfirmed":"未确认",
          "not_sent":"无发送记录", "partial":"组不完整", "edge":"窗口不全", "rejected":"未通过"}
METRICS = (("raw_ns","主峰","#087968"),("phase_ns","相位斜率","#366ad1"),
           ("first_ns","首径","#c77719"))
PAGE = 1000


def result_path(folder):
    folder = Path(folder).resolve(strict=True)
    if folder.is_file():
        ensure(folder.name == "report.json","请选择时延报告")
        folder = folder.parent
    if folder.name == "C" and (folder/"report.json").is_file():
        folder = folder.parent
    return folder


def load(folder):
    folder = result_path(folder)
    checksum = verify(folder, SCHEMA)
    doc = read_json(folder/"C/report.json")
    ensure(doc["schema"]=="toa-internal-delays/v1" and doc["calibrated"] is False, "无法识别时延报告")
    ensure(bool(doc["measurements"]) and set(doc["measurements"]) <= SERIES.keys(), "无可用序列")
    return folder, checksum, doc


def points(folder, key, page):
    lo = (page-1)*PAGE
    count = 0
    data = []
    with (folder/"C/measurements.csv").open(encoding="utf-8",newline="") as f:
        for item in csv.DictReader(f):
            if item["signal"]+"."+item["method"] != key:
                continue
            if count >= lo:
                data.append(item)
            count += 1
            if len(data) >= PAGE:
                break
    ensure(data, "此页没有测量记录")
    return data


class Delays(W.QWidget):
    def __init__(self):
        super().__init__()
        self.folder = None
        self.doc = None
        self.data = []
        self.setMinimumSize(900,655)
        root = box(self,margin=15,gap=10)
        head = panel(True,12)
        self.headline = label("时延结果","title")
        self.meta = label("选择完整的分析输出目录","hint")
        self.status = label("未加载","hint")
        self.selector = W.QComboBox()
        self.selector.setMinimumWidth(185)
        self.selector.currentIndexChanged.connect(self.change)
        self.broadcast = button("广播")
        self.broadcast.setEnabled(False)
        head.layout().addLayout(row(self.headline,self.meta,None,self.status,self.selector,self.broadcast,
                                    button("打开结果",self.pick,"primary")))
        root.addWidget(head)
        self.numbers = []
        stats = panel(True,12)
        for name in ("有效 / 计划","时延中位数 · ns","标准差 · ns","绝对偏差 P95 · ns","增益变化窗","对照误检 / 已测"):
            v = box(gap=4)
            value = label("—","metric")
            v.addWidget(label(name,"hint"))
            v.addWidget(value)
            stats.layout().addLayout(v,1)
            self.numbers.append(value)
        root.addWidget(stats)
        chart = panel(margin=13)
        self.flags = []
        line = row(label("原始时延","title"),label("含设备时延，未标定","hint"),None)
        for _,title,color in METRICS:
            flag = W.QCheckBox(title)
            flag.setChecked(True)
            flag.setStyleSheet(f"color:{color};font-weight:600")
            flag.toggled.connect(self.draw)
            line.addWidget(flag)
            self.flags.append(flag)
        line.addWidget(label("灰带为增益变化窗","hint"))
        line.addWidget(button("复位",self.reset))
        chart.layout().addLayout(line)
        self.plot = pg.PlotWidget(background="white")
        self.plot.setMinimumHeight(182)
        self.plot.showGrid(x=True, y=True, alpha=.16)
        self.plot.setLabel("bottom","自首个计划周期起", units="s", color="#425f78")
        self.plot.setLabel("left","时延 / ns", color="#425f78")
        self.plot.setMenuEnabled(False)
        self.plot.getPlotItem().hideButtons()
        for axis in ("left","bottom"):
            ax = self.plot.getAxis(axis)
            ax.setTextPen("#425f78")
            ax.setPen("#b9c9d7")
            ax.enableAutoSIPrefix(False)
        chart.layout().addWidget(self.plot,1)
        self.cursor = label("点选下方记录定位，图中空白位置保留缺测。","hint")
        chart.layout().addWidget(self.cursor)
        root.addWidget(chart,4)
        bottom = panel(margin=12)
        self.page = W.QSpinBox()
        self.page.setRange(1,1)
        self.page.setPrefix("页  ")
        self.page.valueChanged.connect(self.change_page)
        self.overview = label("每 20 ms 一个周期","hint")
        bottom.layout().addLayout(row(label("逐窗记录","title"),self.overview,None,self.page))
        self.grid = table(("序号","SFN","状态","主峰 ns","斜率 ns","首径 ns","TX dB","RX dB","原因 / 标记"))
        self.grid.horizontalHeader().setSectionResizeMode(8,W.QHeaderView.Interactive)
        self.grid.setColumnWidth(8,215)
        self.grid.itemSelectionChanged.connect(self.focus_row)
        self.grid.setMinimumHeight(125)
        bottom.layout().addWidget(self.grid,1)
        root.addWidget(bottom,3)
        self.selector.setEnabled(False)
        self.page.setEnabled(False)

    def pick(self):
        path = W.QFileDialog.getExistingDirectory(self,"选择分析结果目录")
        if path:
            try:
                self.open(path)
            except Exception as err:
                warn(self,err)

    def open(self, path):
        folder, checksum, doc = load(path)
        self.folder, self.doc = folder, doc
        self.broadcast.setEnabled((folder/"B/windows.jsonl").is_file())
        info = doc["inputs"]
        self.headline.setText(info["profile"].upper()+"  ·  时延结果")
        src = {"simulation":"模拟数据","physical":"实测","diagnostic":"实测 · 仅诊断"}[doc["provenance"]]
        self.meta.setText(f"{src}   /   {info['planned_periods']/50:g} s   /   {info['segments']} 段   /   试次 {info['link_id'][:8]}")
        self.meta.setToolTip(f"{folder}\nSHA-256  {checksum}")
        self.status.setText("对照有检出" if doc["unexpected_controls"] else
                            "仅诊断" if doc["diagnostic_only"] else "文件校验通过")
        restyle(self.status,"warn" if doc["diagnostic_only"] or doc["unexpected_controls"] else "ok")
        self.selector.blockSignals(True)
        self.selector.clear()
        for key in doc["measurements"]:
            self.selector.addItem(SERIES[key],key)
        if self.selector.findData("prs.guided") >= 0:
            self.selector.setCurrentIndex(self.selector.findData("prs.guided"))
        self.selector.blockSignals(False)
        self.selector.setEnabled(True)
        self.change()

    def change(self):
        key = self.selector.currentData()
        if not key or not self.doc:
            return
        m = self.doc["measurements"][key]
        v = m["raw_ns"] or {}
        n = sum(x["attempted"] for x in m["controls"].values())
        counts = (f"{m['accepted']:,} / {m['rows']:,}", number(v.get("median")), number(v.get("stdev")),
                  number(v.get("p95_abs_dev")), m["gain_transition"],
                  f"{m['false_detections']:,} / {n:,}" if n else "—")
        for value,l in zip(counts,self.numbers):
            l.setText(str(value))
        note = f"原始周期 {m['periods']:,}   已确认发送 {m['confirmed']:,}   使用后续锚点 {m['uses_future_anchor']:,}"
        if m["controls"] and not m["complete_controls"]:
            note += "   部分对照不可用"
        self.overview.setText(note)
        self.page.blockSignals(True)
        maximum = math.ceil(m["rows"]/PAGE)
        self.page.setMaximum(maximum)
        self.page.setValue(1)
        self.page.setSuffix(" / "+str(maximum))
        self.page.setEnabled(maximum>1)
        self.page.blockSignals(False)
        self.change_page()

    def change_page(self):
        self.data = points(self.folder,self.selector.currentData(),self.page.value())
        self.cursor.setText("点选下方记录定位，图中空白位置保留缺测。")
        self.grid.clearSelection()
        def note(r):
            markers = []
            if r["reason"]:
                markers.append(r["reason"])
            if r["gain_transition"] == "True":
                markers.append("增益变化")
            if r["uses_future_anchor"] == "True":
                markers.append("回溯")
            if r["wrong_id"]=="ok" or r["odd_frame"]=="ok":
                markers.append("对照误检")
            return " · ".join(markers)
        fill(self.grid,[(r["index"],r["sfn"],STATES.get(r["status"],r["status"]),
                         number(r["raw_ns"]),number(r["phase_ns"]),number(r["first_ns"]),
                         number(r["tx_db"],2),number(r["rx_db"],2),note(r)) for r in self.data])
        self.grid.scrollToTop()
        self.draw()

    def draw(self):
        self.plot.clear()
        if not self.data:
            return
        self.x = np.array([int(r["index"])*.02 for r in self.data])
        for t, r in zip(self.x,self.data):
            if r["gain_transition"]=="True":
                delta = .01*int(r["periods"])
                self.plot.addItem(pg.LinearRegionItem((t-delta,t+delta), movable=False,pen=pg.mkPen("#c9d5de"),
                                  brush=pg.mkBrush(80,105,125,30)))
        for (key,_,color),check in zip(METRICS,self.flags):
            if check.isChecked():
                y = np.array([float(r[key]) if r[key] else np.nan for r in self.data])
                if np.isfinite(y).any():
                    self.plot.plot(self.x,y,connect="finite",pen=pg.mkPen(color,width=1.6),
                                   symbol="o" if len(y)<=200 or not np.isfinite(y).all() else None,
                                   symbolBrush=color,symbolPen=None,symbolSize=4.2,antialias=True)
        self.line = pg.InfiniteLine(angle=90,movable=False,pen=pg.mkPen("#648399",width=1.2,
                                    style=C.Qt.DashLine))
        self.line.hide()
        self.plot.addItem(self.line,ignoreBounds=True)
        self.reset()
        self.focus_row()

    def reset(self):
        self.plot.enableAutoRange()
        self.plot.autoRange(padding=.04)

    def focus_row(self):
        i = self.grid.currentRow()
        if not 0<=i<len(self.data) or not self.grid.selectedItems():
            return
        r = self.data[i]
        self.line.setValue(self.x[i])
        self.line.show()
        self.cursor.setText(f"周期 {r['index']}    TX CP {r['tx_cp_tick'] or '—'}    RX {r['rx_tick'] or '—'}"
                            f"    小数 tick {number(r['rx_frac'],6)}    相位 {r['phase_status'] or '—'}"
                            f"    首径 {r['first_status'] or '—'}    质量 {number(r['quality'])}")
