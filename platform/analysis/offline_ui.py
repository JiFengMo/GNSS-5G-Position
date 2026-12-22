"""Shared file-only job controls for internal analysis."""
from __future__ import annotations
import datetime as dt
from pathlib import Path
import uuid

from desk import C, G, W, Worker, box, button, label, panel, row, warn


def destination(base, name):
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    return base/(name+"-"+stamp+"-"+uuid.uuid4().hex[:6])


def integer(value,lo,hi,suffix=""):
    item = W.QSpinBox()
    item.setRange(lo,hi)
    item.setValue(value)
    item.setSuffix(suffix)
    return item


def decimal(value,lo,hi,digits=2,suffix="",step=1.):
    item = W.QDoubleSpinBox()
    item.setRange(lo,hi)
    item.setDecimals(digits)
    item.setSingleStep(step)
    item.setValue(value)
    item.setSuffix(suffix)
    return item


def grid():
    form = W.QFormLayout()
    form.setVerticalSpacing(10)
    form.setHorizontalSpacing(14)
    form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
    form.setLabelAlignment(C.Qt.AlignVCenter|C.Qt.AlignLeft)
    return form


def open_local(path):
    if path and Path(path).is_dir():
        G.QDesktopServices.openUrl(C.QUrl.fromLocalFile(str(path)))


class Progress(W.QWidget):
    ready = C.Signal(object)

    def __init__(self, label_text, labels):
        super().__init__()
        self.worker = None
        self.latest = None
        self.labels = labels
        self.setMinimumWidth(900)
        self.root = box(self,margin=16,gap=12)
        self.inputs = W.QWidget()
        self.form = box(self.inputs,gap=12)
        self.root.addWidget(self.inputs)
        footer = panel()
        self.state = label("等待读取本地文件","key",True)
        self.run = button(label_text,self.invoke,"primary")
        self.stop = button("取消",self.cancel)
        self.stop.setEnabled(False)
        self.view = button("查看结果",self.inspect)
        self.view.setEnabled(False)
        self.here = button("打开目录",lambda:open_local(self.latest))
        self.here.setEnabled(False)
        self.progress = W.QProgressBar()
        self.progress.setRange(0,1000)
        self.progress.setTextVisible(False)
        self.log = W.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMinimumHeight(82)
        self.log.setMaximumBlockCount(300)
        footer.layout().addLayout(row(self.state,None,self.here,self.view,self.stop,self.run))
        footer.layout().addWidget(self.progress)
        footer.layout().addWidget(self.log,1)
        self.root.addWidget(footer,1)

    def invoke(self):
        try:
            if self.worker:
                return
            operation, target = self.prepare()
            self.latest = None
            self.worker = Worker(operation,self)
            self.worker.update.connect(self.update_status)
            self.worker.done.connect(self.complete)
            self.worker.error.connect(self.failed)
            self.worker.finished.connect(self.clean)
            self.progress.setValue(0)
            self.state.setText("准备分析")
            self.log.appendPlainText("结果目录  "+str(target))
            for w in (self.here,self.view,self.inputs,self.run):
                w.setEnabled(False)
            self.stop.setEnabled(True)
            self.worker.start()
        except Exception as e:
            warn(self,e)

    @C.Slot(str,int,int)
    def update_status(self,name,val,total):
        self.state.setText(self.labels.get(name,name))
        self.progress.setValue(val)

    @C.Slot(object)
    def complete(self, result):
        self.latest = Path(result["folder"])
        self.here.setEnabled(True)
        self.progress.setValue(1000)
        if "batch" in result:
            b = result["batch"]
            note = f"完成 {b['jobs']} 项，其中 {b['failures']} 项失败"
        else:
            note = self.describe(result)
            self.view.setEnabled(result.get("stage")!="decode")
        self.state.setText(note)
        self.log.appendPlainText(note)

    def failed(self,text):
        self.log.appendPlainText(text)
        self.state.setText("处理已中止，请查看日志")

    def cancel(self):
        if self.worker is not None:
            self.worker.requestInterruption()
            self.stop.setEnabled(False)
            self.state.setText("等待安全退出")

    def clean(self):
        self.stop.setEnabled(False)
        self.inputs.setEnabled(True)
        self.run.setEnabled(True)
        self.worker.deleteLater()
        self.worker = None

    def inspect(self):
        if self.latest:
            self.ready.emit(self.latest)
