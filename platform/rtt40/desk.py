"""Standalone, offline-only 40 MHz RTT workbench. No device imports or controls."""
from __future__ import annotations

import csv
from datetime import datetime
import json
import math
from pathlib import Path
import sys
from uuid import uuid4

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

HERE = Path(__file__).resolve().parent
CLI = HERE / "rtt40.py"
STYLE = """
QWidget {color:#16354c; font-size:14px}
QWidget#canvas {background:#eff3f7}
QFrame#bar {background:#102b40}
QFrame#panel {background:white; border:1px solid #d6e0e9; border-radius:10px}
QLabel#brand {color:white; font-size:21px; font-weight:700}
QLabel#mode {color:#a2efdb; font-weight:600}
QLabel#title {font-size:17px; font-weight:600}
QLabel#hint {font-size:13px; color:#536c80}
QLabel#status {color:#006e67; font-weight:600}
QLabel#error {color:#a64710; font-weight:600}
QPushButton {background:white; border:1px solid #c6d3de; border-radius:5px; padding:6px 11px}
QPushButton:hover {background:#eef6ff}
QPushButton#primary {color:white; background:#00796d; border-color:#00796d; font-weight:600}
QPushButton#primary:hover {background:#006459}
QPushButton:disabled, QPushButton#primary:disabled {color:#8195a8; background:#edf2f6; border-color:#dce4ec}
QLineEdit,QComboBox,QPlainTextEdit,QAbstractSpinBox {background:white; border:1px solid #c6d3de; border-radius:5px; padding:5px}
QAbstractSpinBox:disabled {color:#8195a8; background:#edf2f6}
QLineEdit:focus,QAbstractSpinBox:focus {border-color:#00796d}
QPlainTextEdit {font-size:13px}
"""


def label(text, name=""):
    w = W.QLabel()
    w.setObjectName(name)
    w.setTextFormat(C.Qt.PlainText)
    w.setText(text)
    return w


def button(text, callback, primary=False):
    b = W.QPushButton(text)
    if primary:
        b.setObjectName("primary")
    b.clicked.connect(callback)
    return b


def row(*widgets):
    layout = W.QHBoxLayout()
    for w in widgets:
        if w is None:
            layout.addStretch()
        else:
            layout.addWidget(w)
    return layout


def local_path(text):
    if not text.strip() or text.strip().replace("\\", "/").startswith("//"):
        raise ValueError("请指定本机路径")
    return Path(text.strip()).expanduser().resolve()


class Picker(W.QWidget):
    def __init__(self, caption, initial="", file=False):
        super().__init__()
        self.edit = W.QLineEdit(str(initial))
        self.edit.setAccessibleName(caption)
        self.edit.setMinimumWidth(120)
        self.edit.setPlaceholderText("选择场景 JSON" if file else "选择本机目录")
        self.file = file
        layout = row(label(caption), self.edit, button("浏览", self.choose))
        layout.setContentsMargins(0, 0, 0, 0)
        self.setLayout(layout)

    def choose(self):
        if self.file:
            picked, _ = W.QFileDialog.getOpenFileName(self, "模拟场景", str(HERE/"scenes"), "*.json")
        else:
            picked = W.QFileDialog.getExistingDirectory(self, self.edit.accessibleName())
        if picked:
            self.edit.setText(picked)

    def path(self):
        try:
            return local_path(self.edit.text())
        except ValueError as exc:
            raise ValueError(f"{self.edit.accessibleName()}需指定本机路径") from exc


def results(folder):
    report = json.loads((folder/"report.json").read_text(encoding="utf-8-sig"))
    if not isinstance(report, dict) or type(report.get("physical")) is not bool:
        raise ValueError("缺少数据来源")
    calibration = report.get("calibration")
    calibrated = calibration is not None
    if calibrated != (report.get("median_calibrated_m") is not None):
        raise ValueError("标定信息与报告中位数不一致")
    points = []
    with (folder/"windows.csv").open(encoding="utf-8-sig", newline="") as stream:
        for r in csv.DictReader(stream):
            if r["status"] == "ok":
                p = int(r["base_index"]), float(r["rtt_ns"]), float(r["raw_m"])
                if bool(r.get("calibrated_m")) != calibrated:
                    raise ValueError("逐窗标定值与报告不一致")
                if calibrated:
                    p += (float(r["calibrated_m"]),)
                if not all(map(math.isfinite, p)):
                    raise ValueError("观测值非有限")
                points.append(p)
    points.sort()
    indices = {p[0] for p in points}
    if len(points) != report["valid"] or len(indices) != len(points):
        raise ValueError("逐窗记录与报告不符或周期重复")
    medians = ["median_rtt_ns", "median_raw_m"]
    if calibrated:
        first, count = calibration["first"], calibration["count"]
        if (first < 0 or not 1 <= count <= len(points)
                or not indices.issuperset(range(first, first + count))):
            raise ValueError("参考段缺少有效观测，拒绝标定")
        medians.append("median_calibrated_m")
    if points and not all(math.isfinite(report[k]) for k in medians):
        raise ValueError("报告的中位数非有限")
    return report, points


class Plot(W.QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(158)
        self.points = []
        self.series_index = 0
        self.empty = "选择基站和终端记录，或一键模拟两端并解算"
        self.setAccessibleName("按基站周期绘制有效观测，缺口不连线")

    def paintEvent(self, _event):
        painter = G.QPainter(self)
        painter.setRenderHint(G.QPainter.Antialiasing)
        ink = G.QColor("#4c687e")
        painter.setPen(ink)
        if not self.points:
            painter.drawText(self.rect(), C.Qt.AlignCenter, self.empty)
            return
        series = [(p[0], p[1+self.series_index]) for p in self.points]
        lo, hi = min(y for _, y in series), max(y for _, y in series)
        pad = max(0.01, .1*(hi-lo))
        lo, hi = lo-pad, hi+pad
        left = max(painter.fontMetrics().horizontalAdvance(f"{v:.3f}") for v in (lo, hi)) + 14
        right, top, bottom = self.width()-26, 15, self.height()-29
        start, end = series[0][0], series[-1][0]
        for i in range(4):
            y = top + i*(bottom-top)/3
            painter.setPen(G.QColor("#e2ebef"))
            painter.drawLine(C.QLineF(left, y, right, y))
            painter.setPen(ink)
            painter.drawText(C.QRectF(0, y-10, left-9, 20), C.Qt.AlignRight | C.Qt.AlignVCenter,
                             f"{hi-(hi-lo)*i/3:.3f}")
        n = min(6, end-start)
        for j in range(n+1):
            index = start + round((end-start)*j/max(1,n))
            x = left + (right-left)*((index-start)/(end-start) if n else .5)
            painter.drawText(C.QRectF(x-26, bottom+6, 52, 22), C.Qt.AlignCenter, str(index))
        color = G.QColor(("#00796d", "#2163a0", "#7542a5")[self.series_index])
        painter.setPen(G.QPen(color, 1.4))
        painter.setBrush(color)
        prev = None
        for i, v in series:
            x = left + (right-left)*((i-start)/(end-start) if n else .5)
            p = C.QPointF(x, top + (bottom-top)*(hi-v)/(hi-lo))
            if prev and i == prev[0]+1:
                painter.drawLine(prev[1], p)
            painter.drawEllipse(p, 1.9, 1.9)
            prev = i, p

    def select(self, idx):
        self.series_index = idx
        self.update()


class Desk(W.QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("ToA Lab  ·  40 MHz 双向 RTT 离线工作台")
        self.setObjectName("canvas")
        self.resize(1080, 768)
        self.setStyleSheet(STYLE)
        layout = W.QVBoxLayout(self)
        bar = W.QFrame()
        bar.setObjectName("bar")
        bar.setLayout(row(label("ToA Lab   /   PRS + SRS 双向测距", "brand"), None,
                          label("40 MHz    104 RB    ·    仅离线", "mode")))
        layout.addWidget(bar)
        self.setup = W.QFrame()
        self.setup.setObjectName("panel")
        inputs = W.QVBoxLayout(self.setup)
        self.root = Picker("输出位置", Path.cwd()/"RTT40-results")
        inputs.addWidget(self.root)
        self.scene = Picker("场景文件", HERE/"scenes"/"yard.json", file=True)
        inputs.addLayout(row(label("模拟录制", "title"), label("两端各自生成记录与 IQ", "hint"),
                             None, button("仅基站", lambda: self.run("base")),
                             button("仅终端", lambda: self.run("terminal")),
                             button("模拟两端并解算", lambda: self.run("both"), True)))
        inputs.addWidget(self.scene)
        self.base, self.terminal = Picker("基站记录"), Picker("终端记录")
        inputs.addLayout(row(label("已有记录", "title"), label("选择同一轮 RTT 的两个完整目录", "hint"),
                             None, button("离线解算", lambda: self.run("solve"), True)))
        inputs.addWidget(self.base)
        inputs.addWidget(self.terminal)
        self.calibrate = W.QCheckBox("同轮参考标定")
        self.reference_start = W.QSpinBox()
        self.reference_start.setRange(0, 1499)
        self.reference_start.setValue(50)
        self.reference_count = W.QSpinBox()
        self.reference_count.setRange(1, 1500)
        self.reference_count.setValue(100)
        self.reference_m = W.QDoubleSpinBox()
        self.reference_m.setDecimals(4)
        self.reference_m.setRange(0, 1e6)
        self.reference_m.setValue(1.0)
        refs = row(self.calibrate, None)
        for title, field in (("基站首周期（从 0 起）", self.reference_start),
                             ("连续周期数", self.reference_count),
                             ("实测参考距离 / m", self.reference_m)):
            field.setAccessibleName(title)
            field.setEnabled(False)
            self.calibrate.toggled.connect(field.setEnabled)
            refs.addWidget(label(title))
            refs.addWidget(field)
        refs.addWidget(label("参考段需静止，缺窗拒绝", "hint"))
        inputs.addLayout(refs)
        layout.addWidget(self.setup)
        pane = W.QFrame()
        pane.setObjectName("panel")
        panel = W.QVBoxLayout(pane)
        self.counts = label("逐窗结果", "title")
        self.selector = W.QComboBox()
        self.selector.addItems(["原始 RTT / ns", "未标定等效距离 / m"])
        self.plot = Plot()
        self.selector.currentIndexChanged.connect(self.plot.select)
        self.summary = label("横轴为基站周期编号，缺测位置不连线", "hint")
        panel.addLayout(row(self.counts, None, self.selector))
        panel.addWidget(self.summary)
        panel.addWidget(self.plot, 1)
        layout.addWidget(pane, 1)
        self.state = label("就绪", "status")
        self.log = W.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(250)
        self.log.setFixedHeight(84)
        self.log.setPlaceholderText("每次写入新目录，保留已有结果。原始 RTT 包含收发链路延迟。")
        self.location = W.QLineEdit()
        self.location.setReadOnly(True)
        self.location.setPlaceholderText("本次输出路径")
        layout.addLayout(row(self.state, self.location))
        layout.addWidget(self.log)
        self.process = C.QProcess(self)
        self.process.setProcessChannelMode(C.QProcess.MergedChannels)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.failed)
        self.queue = []
        self.folder = self.current = None

    def status(self, message, error=False):
        self.state.setText(message)
        self.state.setObjectName("error" if error else "status")
        self.state.style().polish(self.state)

    def run(self, mode):
        if self.current is not None:
            return
        self.log.clear()
        self.location.clear()
        self.folder = None
        self.counts.setText("逐窗结果")
        self.summary.setText("横轴为基站周期编号，缺测位置不连线")
        self.plot.points = []
        if self.selector.count() > 2:
            self.selector.setCurrentIndex(0)
            self.selector.removeItem(2)
        self.plot.empty = "等待解算"
        self.plot.update()
        try:
            root = self.root.path()
            if mode == "solve":
                a, b = self.base.path(), self.terminal.path()
                if a == b or not a.is_dir() or not b.is_dir():
                    raise ValueError("请选择两个不同的基站和终端记录目录")
                if any(root.is_relative_to(p) for p in (a, b)):
                    raise ValueError("请将输出位置移到输入记录目录之外")
            elif not self.scene.path().is_file():
                raise ValueError("请选择存在的场景 JSON")
            self.reference = None
            if mode in ("solve", "both") and self.calibrate.isChecked():
                self.reference = (self.reference_start.value(), self.reference_count.value(),
                                  self.reference_m.value())
                if self.reference[0] + self.reference[1] > 1500:
                    raise ValueError("参考段超过基站 1500 周期上限")
            markers = ("capture.json", "handoff.json", "pair.json", "rtt-plan.json", "rtt-result.json",
                       "report.json")
            if any((p / f).exists() for p in (root, *root.parents) for f in markers):
                raise ValueError("请将输出位置移到已有记录或结果之外")
            self.folder = root / (datetime.now().strftime("%Y%m%d-%H%M%S-")+uuid4().hex[:8])
            self.folder.mkdir(parents=True, exist_ok=False)
            self.location.setText(str(self.folder))
            self.setup.setEnabled(False)
            self.queue = ["base", "terminal", "solve"] if mode == "both" else [mode]
            self.next_job()
        except (ValueError, OSError, RuntimeError) as exc:
            self.fail(str(exc))

    def next_job(self):
        self.current = role = self.queue.pop(0)
        target = self.folder / ("solution" if role == "solve" else role)
        if role == "solve":
            self.status("正在解算")
            args = ["solve", "--base", str(self.base.path()), "--terminal", str(self.terminal.path())]
            if self.reference is not None:
                first, count, metres = self.reference
                args.extend(["--reference-start", str(first), "--reference-count", str(count),
                             "--reference-m", str(metres)])
        else:
            self.status("模拟基站" if role == "base" else "模拟终端")
            args = ["simulate", "--role", role, "--scenario", str(self.scene.path())]
        self.process.start(sys.executable, ["-B", "-X", "utf8", str(CLI), *args, "--out", str(target)])

    def read_log(self):
        text = bytes(self.process.readAllStandardOutput()).decode("utf-8", errors="replace")
        for line in text.splitlines():
            try:
                result = json.loads(line)
            except ValueError:
                result = None
            if isinstance(result, dict) and "cycles" in result:
                site = "基站" if result["role"] == "base" else "终端"
                self.log.appendPlainText(f"{site}已保存 {result['cycles']} 个周期的收发记录。")
            elif isinstance(result, dict) and "reasons" in result:
                delta = result.get("offset_cycles")
                if delta is not None:
                    self.log.appendPlainText(f"基站编号减终端编号为 {delta} 周期。逐窗数据见 windows.csv。")
                skipped = [f"{k} × {n}" for k,n in result["reasons"].items()
                           if k not in ("ok", "outside_overlap")]
                if skipped:
                    self.log.appendPlainText("未解算的周期    " + "    ".join(skipped))
            elif line:
                self.log.appendPlainText(line)

    def failed(self, error):
        if error == C.QProcess.FailedToStart:
            self.fail(self.process.errorString())

    def fail(self, message):
        self.log.appendPlainText(message)
        self.status("任务失败", True)
        self.current = None
        self.queue.clear()
        self.setup.setEnabled(True)
        self.plot.empty = "请查看下方日志"
        self.plot.update()

    def finished(self, code, kind):
        self.read_log()
        role = self.current
        if role == "solve" and self.reference and code and not (self.folder / "solution" / "report.json").is_file():
            self.fail(f"标定解算失败（退出码 {code}），请核对参考段是否越界、缺窗或含无效观测。")
            return
        if kind != C.QProcess.NormalExit or (code != 0 and not (role == "solve" and code == 2)):
            self.fail(f"子进程退出码 {code}")
            return
        try:
            if role == "solve":
                root = self.folder / "solution"
                report, points = results(root)
                cal = report.get("calibration")
                applied = None if cal is None else (cal["first"], cal["count"], cal["metres"])
                if applied != self.reference:
                    raise ValueError("报告与本次参考标定设置不一致")
                source = "实机记录" if report["physical"] else "模拟记录"
                self.counts.setText(f"{source}    计划 {report['planned']}    重叠 {report['overlap']}    "
                                    f"已搜索 {report['searched']}    有效 {report['valid']}")
                self.status(f"解算状态  {report['status']}", error=bool(code))
                self.location.setText(str(root))
                if points:
                    stats = (f"横轴为基站周期   ·   原始 RTT 中位数 {report['median_rtt_ns']:.3f} ns"
                             f"   ·   未标定等效距离中位数 {report['median_raw_m']:.3f} m")
                    if cal is not None:
                        stats += f"   ·   标定后距离中位数 {report['median_calibrated_m']:.3f} m"
                        self.selector.addItem("标定后距离 / m")
                        self.selector.setCurrentIndex(2)
                        first, count, metres = applied
                        self.log.appendPlainText(f"同轮参考段为基站周期 {first} 至 {first + count - 1}，"
                                                 f"参考距离 {metres:g} m。")
                    else:
                        stats += "   ·   含收发链路延迟"
                    self.summary.setText(stats)
                self.plot.points = points
                self.plot.empty = "没有有效往返观测，请核对时间重叠与逐窗状态"
                self.plot.update()
            else:
                dest = self.folder / role
                if not dest.is_dir():
                    raise ValueError("模拟记录目录缺失")
                picker = self.base if role == "base" else self.terminal
                picker.edit.setText(str(dest))
                self.location.setText(str(dest))
                self.status("模拟记录已保存")
            if self.queue:
                self.next_job()
                return
            self.current = None
            self.setup.setEnabled(True)
        except (ValueError, KeyError, TypeError, OverflowError, OSError, csv.Error) as exc:
            self.fail(f"无法读取输出   {exc}")

    def closeEvent(self, event):
        if self.current is not None:
            self.log.appendPlainText("正在保存记录或处理结果，请等待任务结束后再关闭。")
            event.ignore()
        else:
            super().closeEvent(event)


if __name__ == "__main__":
    app = W.QApplication(sys.argv)
    app.setStyle("Fusion")
    desk = Desk()
    desk.show()
    sys.exit(app.exec())
