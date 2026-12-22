#pragma once
#include "runner.hpp"
#include <QtWidgets>
#include <cmath>

namespace toa::desktop {
inline QString stylesheet() {
    return R"(
QWidget { color: #18324a; font-size:14px; }
QWidget#canvas, QScrollArea, QScrollArea>QWidget>QWidget#page { background:#eff3f7; }
QFrame#top { background:#102b40; }
QLabel#brand { font-size:22px; font-weight:700; color:white; }
QLabel#tag { color:#adc4d4; font-size:13px; }
QLabel#title { font-size:19px; font-weight:700; color:#12314a; }
QLabel#sub { font-size:15px; font-weight:600; }
QLabel#muted { color:#597087; font-size:13px; }
QLabel#tiny { color:#587086; font-size:12px; }
QLabel#metric { font-size:19px; color:#12344d; font-weight:600; }
QLabel#badge { color:#aef2dc; background:#154859; border:1px solid #24616b; border-radius:6px; padding:6px 10px; font-size:13px; font-weight:600; }
QLabel#badge[real="true"] { background:#603b1e; color:#ffe3bf; border-color:#aa7950; }
QLabel#state { background:#e8eff5; color:#445f76; font-size:13px; font-weight:600; padding:5px 9px; border-radius:5px; }
QLabel#state[tone="ok"] { background:#dcf5ed;color:#056456; }
QLabel#state[tone="warn"] { background:#fff0da;color:#8d5010; }
QLabel#state[tone="bad"] { background:#fff0ee;color:#ae3937; }
QLabel#signal { font-size:15px; color:#057765; font-weight:600; }
QFrame#panel { background:white; border:1px solid #d6e0e9;border-radius:10px; }
QFrame#band { background:#f3f7fa; border:1px solid #e5edf2; border-radius:7px; }
QFrame#rule { background:#e3eaf1; border:none; }
QPushButton, QToolButton { border:1px solid #c6d3de;background:white;border-radius:6px; padding:6px 12px; min-height:21px; font-weight:500; }
QPushButton:hover,QToolButton:hover { background:#eef5fa; border-color:#90a9bd; }
QPushButton:pressed, QToolButton:pressed {background:#dbe9f2;}
QPushButton:disabled, QToolButton:disabled {background:#f1f4f7;color:#899cae;border-color:#dce4eb;}
QPushButton#primary { background:#00796d; border-color:#00796d; color:#fff; font-weight:600; }
QPushButton#primary:hover { background:#00645b; }
QPushButton#primary:disabled {background:#b6cdcf;color:#f8fcfc;border-color:#b6cdcf;}
QPushButton#danger { color:#b83636;background:#fff7f5;border-color:#e5b4ae; }
QPushButton#danger:hover { background:#ffeae5; }
QPushButton#danger:disabled {background:#f1f4f7;color:#899cae;border-color:#dce4eb;}
QPushButton#nav { background:transparent; color:#c2d4e0; border:0; font-size:15px;padding:7px 16px; }
QPushButton#nav:checked { background:#25485f;color:white; font-weight:600; }
QPushButton#nav:hover {background:#32566e;}
QPushButton#choice {border:1px solid #d8e2ea; font-weight:600; color:#516c82;background:white; padding:5px 10px;}
QPushButton#choice:checked { color:#006e62; background:#e2f5f0;border-color:#46a393; }
QLineEdit,QComboBox,QDoubleSpinBox,QSpinBox { background:#fff;border:1px solid #c6d3de;border-radius:5px; padding:4px 7px; min-height:25px;selection-background-color:#00796d;}
QLineEdit:focus,QComboBox:focus,QDoubleSpinBox:focus,QSpinBox:focus { border:1px solid #008c7e; }
QLineEdit:disabled,QComboBox:disabled,QDoubleSpinBox:disabled,QSpinBox:disabled {background:#f2f5f8;color:#71879a; border-color:#dce4eb;}
QComboBox::drop-down {border:0; width:24px;}
QDoubleSpinBox::up-button,QDoubleSpinBox::down-button {border:0; width:19px;}
QComboBox::down-arrow,QDoubleSpinBox::down-arrow {image:url(:/toa/arrow-down.xpm);width:9px;height:5px;}
QDoubleSpinBox::up-arrow {image:url(:/toa/arrow-up.xpm);width:9px;height:5px;}
QCheckBox {spacing:7px;}
QCheckBox::indicator {width:15px;height:15px;border:1px solid #9db0c1;border-radius:4px;background:white;}
QCheckBox::indicator:hover {border-color:#00796d;}
QCheckBox::indicator:checked {border:2px solid #077d70; width:13px; height:13px; background:#077d70; image:url(:/toa/check.xpm);}
QCheckBox::indicator:disabled {border-color:#c2ced8;}
QComboBox QAbstractItemView {background:white;color:#243f54; border:1px solid #d0dde8; selection-background-color:#d7eee9;selection-color:#075f57; outline:0px;}
QProgressBar { background:#dfe9ef; border:0; border-radius:3px; max-height:6px; min-height:6px; }
QProgressBar::chunk { background:#009383; border-radius:3px; }
QPlainTextEdit,QTextEdit,QListWidget {background:#f7fafc; border:1px solid #dce5ec; border-radius:6px; padding:6px; color:#26475e; selection-background-color:#00796d; }
QToolTip {color:white;background:#18354a;border:1px solid #32566e;padding:5px;}
QScrollBar:vertical {width:10px;background:#ecf1f5;}
QScrollBar::handle:vertical {background:#b3c4d1;border-radius:4px;min-height:35px;}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0;}
)";
}
inline void refresh(QWidget* w) { w->style()->unpolish(w);w->style()->polish(w);w->update(); }
inline QLabel* label(const QString& text,const char* name="") {
    auto l=new QLabel; l->setTextFormat(Qt::PlainText);
    l->setObjectName(name); l->setText(text); l->setAlignment(Qt::AlignVCenter|Qt::AlignLeft);
    return l;
}
inline void tone(QLabel* l,QString text,QString value={}) {
    if(l->text()!=text) l->setText(text);
    if(l->property("tone").toString()!=value) {l->setProperty("tone",value); refresh(l);}
}
inline QPushButton* button(QString text,const char* name="") {
    auto b=new QPushButton(text);b->setObjectName(name);
    b->setCursor(Qt::PointingHandCursor); return b;
}
inline QLineEdit* line(QString value={},QString hint={}) {
    auto e=new QLineEdit(value);e->setPlaceholderText(hint); e->setClearButtonEnabled(true);return e;
}
inline QComboBox* select(std::initializer_list<std::pair<QString,QString>> items) {
    auto box=new QComboBox;
    box->setSizeAdjustPolicy(QComboBox::AdjustToContents);
    for(const auto& p:items) box->addItem(p.first,p.second);
    return box;
}
inline QString value(const QComboBox* b) { return b->currentData().toString(); }
inline void choose(QComboBox* b,const QString& v) { int i=b->findData(v); if(i>=0) b->setCurrentIndex(i); }
inline QDoubleSpinBox* number(double v,double max,double step=1.,int places=0,QString units={}) {
    auto n=new QDoubleSpinBox; n->setRange(0,max); n->setDecimals(places);n->setSingleStep(step);
    n->setValue(v);n->setSuffix(units); n->setKeyboardTracking(false);return n;
}
inline QFrame* frame(const char* name="panel") {
    auto f=new QFrame;f->setObjectName(name);return f;
}
inline QBoxLayout* boxLayout(QWidget* w,bool vertical,int margin,int gap) {
    auto a=new QBoxLayout(vertical?QBoxLayout::TopToBottom:QBoxLayout::LeftToRight,w);
    a->setContentsMargins(margin,margin,margin,margin);a->setSpacing(gap);return a;
}
inline QBoxLayout* row(int gap=8) { return boxLayout(nullptr,false,0,gap); }
inline QBoxLayout* stack(int gap=6) { return boxLayout(nullptr,true,0,gap); }
inline void titled(QBoxLayout* target,QString caption,QWidget* w,int weight=0) {
    auto s=stack(4);s->addWidget(label(caption,"muted"));s->addWidget(w);target->addLayout(s,weight);
}
inline QFrame* rule() { auto r=frame("rule"); r->setFixedHeight(1);return r; }
inline QWidget* logo() {
    QPixmap pm(42,42);pm.fill(Qt::transparent);
    QPainter p(&pm);p.setRenderHint(QPainter::Antialiasing);
    p.setPen(QPen(QColor("#45d6b1"),3.3,Qt::SolidLine,Qt::RoundCap));
    int i=0;
    for(int h:{3,9,15,6,12,8,3}) { int x=3+i++*6; p.drawLine(x,21-h,x,21+h); }
    p.end();auto l=label("");l->setPixmap(pm);return l;
}
inline QString fixed(double d,int n=1) {return QString::number(d,'f',n);}
inline QString engineering(double d,int n=2) {
    auto a=fixed(d,n);
    while(a.contains('.') && a.endsWith('0')) a.chop(1);
    if(a.endsWith('.')) a.chop(1);
    return a;
}
inline QString sizeText(qint64 bytes) {
    return bytes>1'000'000'000LL?fixed(bytes/1e9,2)+" GB":fixed(bytes/1e6,1)+" MB";
}
inline QString durationText(double sec) {
    auto t=qint64(std::round(sec*10));
    return QString("%1:%2:%3.%4").arg(t/36000,2,10,QChar('0')).arg((t/600)%60,2,10,QChar('0'))
        .arg((t/10)%60,2,10,QChar('0')).arg(t%10);
}
inline qint64 num(const Object& r,const QString& key) {
    const auto n=r.value(key);
    return n.isString()?n.toString().toLongLong():n.toInteger();
}
inline void launchFolder(QString d) {
    if(QFileInfo(d).isDir()) QDesktopServices::openUrl(QUrl::fromLocalFile(d));
}
} // namespace toa::desktop
