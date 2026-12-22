"""Shared PySide6 widgets for the private offline application."""
from __future__ import annotations

from pathlib import Path
import os
import traceback

_native_path = os.environ.get("PATH", "")
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
# PySide adds its own Qt to PATH. Keep the original environment for
# MinGW command-line tools built against a different Qt distribution.
if os.name == "nt":
    os.environ["PATH"] = _native_path

STYLE = """
QWidget {color:#16354c; font-size:14px;}
QWidget#canvas,QScrollArea,QWidget#sheet {background:#eff3f7;}
QFrame#bar {background:#102b40;}
QFrame#panel {background:white; border:1px solid #d6e0e9; border-radius:10px;}
QLabel#brand {color:white; font-weight:700; font-size:22px;}
QLabel#tag {color:#b1c8d9; font-size:13px;}
QLabel#badge {color:#abefdc; background:#154859; border:1px solid #24616b; padding:6px 10px; border-radius:6px;}
QLabel#title {font-size:19px; font-weight:700; color:#12314a;}
QLabel#metric {font-weight:600; font-size:21px; color:#12314a;}
QLabel#hint {color:#546e83; font-size:13px;}
QLabel#key {color:#00796d; font-size:14px; font-weight:600;}
QLabel#warn {color:#98481c; font-size:13px; background:#fff2db; padding:6px; border-radius:5px;}
QLabel#ok {color:#065e52; background:#def5ed; border-radius:5px; padding:6px;}
QPushButton {background:white;border:1px solid #c6d3de; border-radius:6px; padding:6px 13px; min-height:21px;}
QPushButton:hover {background:#edf6fb; border-color:#76a2b6;}
QPushButton#nav {color:#c2d4e0; background:transparent; border:0; font-size:15px; padding:7px 12px;}
QPushButton#nav:hover {background:#32566e;}
QPushButton#nav:checked {background:#25485f; color:white; font-weight:600;}
QPushButton#primary {color:white; background:#00796d; border-color:#00796d; font-weight:600;}
QPushButton#primary:hover {background:#006459;}
QPushButton:disabled, QPushButton#primary:disabled {color:#8799aa; background:#edf2f6; border-color:#dce4ec;}
QLineEdit,QComboBox,QSpinBox,QDoubleSpinBox {background:white; border:1px solid #c6d3de; border-radius:5px;
 padding:4px 7px; min-height:24px; selection-background-color:#00796d;}
QLineEdit:focus,QComboBox:focus {border-color:#008c7e;}
QLineEdit:disabled,QComboBox:disabled {color:#8295a4; background:#f2f5f8;}
QCheckBox {spacing:7px;}
QCheckBox::indicator {width:16px; height:16px; border:1px solid #97afc1; border-radius:4px; background:white;}
QCheckBox::indicator:checked {border-color:#08786d; background:#08786d; image:url(:check-icon);}
QCheckBox::indicator:disabled {background:#e1e9ee;border-color:#b5cad7;}
QCheckBox::indicator:checked:disabled {background:#8daea8;}
QTableView,QPlainTextEdit,QListWidget {border:1px solid #dbe5ed; border-radius:5px; background:#fff;
 gridline-color:#ecf0f4; alternate-background-color:#f4f8fa; selection-background-color:#cdebe6; selection-color:#07433f;}
QTableView::item {padding:3px; font-size:13px;}
QHeaderView::section {border:none; border-bottom:1px solid #d8e4eb; padding:6px;
 color:#49637a; background:#f2f6fa; font-size:13px;}
QProgressBar {background:#dfe9ef; border:0; border-radius:3px; max-height:7px; min-height:7px;}
QProgressBar::chunk {background:#008579; border-radius:3px;}
QToolTip {color:white; background:#143249; border:1px solid #32566e; padding:4px;}
"""


def label(text, style="", wrap=False):
    item = W.QLabel()
    item.setObjectName(style)
    item.setTextFormat(C.Qt.PlainText)
    item.setWordWrap(wrap)
    item.setText(text)
    return item


def restyle(item, name):
    item.setObjectName(name)
    item.style().unpolish(item)
    item.style().polish(item)
    item.update()


def button(title, action=None, name=""):
    b = W.QPushButton(title)
    b.setObjectName(name)
    b.setCursor(C.Qt.PointingHandCursor)
    if action:
        b.clicked.connect(action)
    return b


def box(parent=None, across=False, margin=0, gap=10):
    layout = (W.QHBoxLayout if across else W.QVBoxLayout)(parent)
    layout.setContentsMargins(margin,margin,margin,margin)
    layout.setSpacing(gap)
    return layout


def row(*items, gap=9):
    group = box(across=True,gap=gap)
    for item in items:
        if item is None:
            group.addStretch(1)
        elif isinstance(item, W.QLayout):
            group.addLayout(item)
        else:
            group.addWidget(item)
    return group


def panel(across=False, margin=15):
    frame = W.QFrame()
    frame.setObjectName("panel")
    frame.setLayout(box(across=across,margin=margin))
    return frame


def choose(pairs):
    combo = W.QComboBox()
    for name,value in pairs:
        combo.addItem(name,value)
    return combo


def warn(window, exc):
    msg = W.QMessageBox(window)
    msg.setWindowTitle("ToA Lab")
    msg.setIcon(W.QMessageBox.Warning)
    msg.setTextFormat(C.Qt.PlainText)
    msg.setText(str(exc)[:1200])
    msg.exec()


class Location(W.QWidget):
    def __init__(self, hint, mode="dir", default="", title="浏览"):
        super().__init__()
        self.mode = mode
        self.input = W.QLineEdit(str(default) if default else "")
        self.input.setPlaceholderText(hint)
        self.input.setClearButtonEnabled(True)
        self.input.setSizePolicy(W.QSizePolicy.Expanding,W.QSizePolicy.Fixed)
        self.input.setMinimumWidth(160)
        self.input.textChanged.connect(self.input.setToolTip)
        self.input.setToolTip(self.input.text())
        self.open = button(title,self.browse)
        self.setLayout(row(self.input,self.open))

    def browse(self):
        start = self.input.text().strip()
        if self.mode == "file":
            path = W.QFileDialog.getOpenFileName(self,"选择文件",start)[0]
        elif self.mode == "save":
            path = W.QFileDialog.getSaveFileName(self,"新文件",start)[0]
        else:
            path = W.QFileDialog.getExistingDirectory(self,"选择目录",start)
        if path:
            self.set(path)

    def set(self,path):
        self.input.setText(str(path))
        self.input.setCursorPosition(0)

    def value(self,required=True):
        v = self.input.text().strip()
        if required and not v:
            raise ValueError(self.input.placeholderText())
        return Path(v).expanduser().resolve() if v else None


class Worker(C.QThread):
    update = C.Signal(str,int,int)
    done = C.Signal(object)
    error = C.Signal(str)

    def __init__(self, task, parent):
        super().__init__(parent)
        self.task = task

    def progress(self, key, done, total):
        if self.isInterruptionRequested():
            raise InterruptedError("任务已取消，已写出的中间文件保留在原目录")
        self.update.emit(key, int(done*1000/max(1,total)),1000)

    def run(self):
        try:
            self.done.emit(self.task(self.progress))
        except Exception as exc:
            traceback.print_exc()
            self.error.emit(f"{type(exc).__name__}  {exc}")


def table(headers):
    view = W.QTableWidget(0,len(headers))
    view.setHorizontalHeaderLabels(headers)
    view.setSelectionBehavior(W.QAbstractItemView.SelectRows)
    view.setSelectionMode(W.QAbstractItemView.SingleSelection)
    view.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
    view.setAlternatingRowColors(True)
    view.setShowGrid(False)
    view.verticalHeader().hide()
    view.verticalHeader().setDefaultSectionSize(29)
    view.horizontalHeader().setSectionResizeMode(W.QHeaderView.Stretch)
    view.horizontalHeader().setMinimumSectionSize(70)
    return view


def fill(view, rows):
    view.setUpdatesEnabled(False)
    try:
        view.setRowCount(len(rows))
        for i, data in enumerate(rows):
            for j, cell in enumerate(data):
                text = str(cell) if cell is not None and cell != "" else "—"
                item = W.QTableWidgetItem(text)
                item.setToolTip(text)
                item.setTextAlignment(C.Qt.AlignCenter)
                view.setItem(i,j,item)
    finally:
        view.setUpdatesEnabled(True)


def number(value, digits=3):
    return "—" if value is None or value=="" else f"{float(value):.{digits}f}"


class Logo(W.QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(39,35)

    def paintEvent(self,event):
        p = G.QPainter(self)
        p.setRenderHint(G.QPainter.Antialiasing)
        p.setPen(G.QPen(G.QColor("#41d8b6"),3.25,C.Qt.SolidLine,C.Qt.RoundCap))
        for k,h in enumerate([4,10,6,15,9,13,5]):
            p.drawLine(3+k*5,17-h,3+k*5,17+h)
        p.end()
