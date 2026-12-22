#pragma once
#include "desk_widgets.hpp"

namespace toa::desktop {
class GainBox final: public QFrame {
    double rxDefault=20,txDefault=0;
    QString rxMode="manual";
public:
    QString side;
    bool tx=false,enabled=true;
    QLabel *role=label("","sub"),*locks=label("未连接","tiny"),*actual=label("回读 —","signal");
    QComboBox* mode=select({{"手动","manual"},{"寻优后固定","tune"},{"持续自适应","track"}});
    QDoubleSpinBox* db=number(20,76,1.,0," dB");
    QPushButton* apply=button("应用");
    bool initial=true;
    explicit GainBox(const QString& tag):side(tag) {
        rxDefault=side=="base"?50:(side=="gnss"?35:20);
        setObjectName("band");
        auto l=boxLayout(this,false,9,8);
        auto left=stack(1); left->addWidget(role);left->addWidget(locks);
        l->addLayout(left,1); l->addWidget(actual);l->addSpacing(2);
        l->addWidget(mode);l->addWidget(db);l->addWidget(apply);
        db->setMinimumWidth(92);
        apply->setEnabled(false);apply->setToolTip("运行时提交增益或切换接收模式");
        connect(mode,&QComboBox::currentIndexChanged,this,[this]{ db->setEnabled(!mayApply || value(mode)=="manual"); });
    }
    void configure(bool sending,bool available) {
        enabled=available;
        setVisible(available);
        if(initial || tx!=sending) {
            if(!initial) {
                if(tx) txDefault=db->value();
                else { rxDefault=db->value();rxMode=value(mode); }
            }
            initial=false;tx=sending;
            db->setDecimals(tx?2:0); db->setMaximum(tx?(side=="base"?70.:50.):76.);
            db->setSingleStep(tx?.25:1.);
            db->setValue(tx?txDefault:rxDefault);
            choose(mode,tx?"manual":rxMode);
        }
        mode->setEnabled(!tx);
        role->setText((side=="base"?QString("基站"):side=="gnss"?QString("GNSS"):QString("终端"))+
                      (tx?"  TX":"  RX"));
        idle();
    }
    void idle() { locks->setText("未连接");actual->setText("回读 —"); allow(false); }
    void allow(bool v) {
        mayApply=v; apply->setEnabled(v && enabled);
        db->setEnabled(!v || value(mode)=="manual");
    }
    void readback(double v) {
        if(v>=0) actual->setText(engineering(v)+" dB");
    }
    void command(Runner& r) const {
        if(!enabled || !mayApply || !r.busy()) return;
        Object msg;
        if(tx || value(mode)=="manual") msg={{"op","gain"},{"db",db->value()}};
        else msg={{"op","mode"},{"mode",value(mode)}};
        r.send(msg,side=="gnss"?"terminal":side);
    }
private:
    bool mayApply=false;
};
class Lane final: public QFrame {
    QGridLayout* metrics=new QGridLayout;
    QList<QLabel*> fields,captions;
    bool incomplete=false,hasRx=true,dropped=false,anyClip=false;
    QString adc="—",flow="—",lastIndex;
    double lastElapsed=0;
    void metric(QString name) {
        const int i=fields.size();
        auto l=stack(0);
        auto cap=label(name,"tiny"),m=label("—","metric");
        m->setMinimumWidth(94);
        captions<<cap; fields<<m;
        l->addWidget(cap); l->addWidget(m);
        metrics->addLayout(l,i/3,i%3);
        metrics->setColumnStretch(i%3,1);
    }
    void display(int i,QString text,bool warning=false) {
        fields[i]->setText(text);
        fields[i]->setStyleSheet(warning?"color:#b24327;":"");
    }
    void monitor(const Object& o,bool final) {
        const auto lev=o["levels"].toObject();
        if(!lev.isEmpty()) {
            const auto rms=lev.value("rms").toDouble();
            const auto power=lev["power_dbfs"];
            display(0,power.isDouble()?fixed(power.toDouble())+" dBFS":"—");
            display(1,QString::number(num(lev,"peak"))+" / "+fixed(rms,0));
            anyClip|=num(lev,"clipped_components")>0;
            display(2,engineering(lev["clip_ratio"].toDouble()*100,5)+" %",anyClip);
        }
        if(o.contains("mb_s")) flow=fixed(o["mb_s"].toDouble())+" MB/s";
        display(3,flow);
        const auto samples=num(o,"samples");
        if(samples>0) display(4,sizeText(samples*4));
        const auto lost=num(o,final?"known_lost_samples":"lost_samples");
        const auto unknown=num(o,final?"unknown_gap_count":"unknown_gaps");
        dropped|=lost || unknown || num(o,"driver_discontinuities") || num(o,"host_discarded_samples");
        display(5,QString::number(lost)+(unknown?" + ?":""),dropped);
        if(final) {
            incomplete|=!o["full_coverage"].toBool();
            lastIndex=QString("已保存 %1 卷 · %2 段").arg(num(o,"part_count")).arg(num(o,"segments"));
            if(o.contains("scheduled_first_tick") && samples>0)
                elapsed(double(num(o,"end_tick_exclusive")-num(o,"scheduled_first_tick"))/selected().master);
        } else {
            lastIndex=QString("%1 卷 · 队列 %2").arg(num(o,"parts")).arg(num(o,"queue"));
            elapsed(o["seconds"].toDouble());
        }
        statusLine();
    }
    void statusLine() {
        QString s=lastIndex;
        if(!adc.isEmpty() && adc!="—") s+=(s.isEmpty()?"":"   ·   ")+adc;
        trace->setText(s.isEmpty()?"等待采样":s);
    }
    void elapsed(double seconds) {
        lastElapsed=std::max(0.,seconds);
        time->setText(durationText(lastElapsed));
        const double total=duration->value()+((value(route)=="pair" && !sat)?.55:0.);
        if(total>0) bar->setValue(std::clamp(int(lastElapsed/total*1000),0,1000));
    }
public:
    bool clipped() const { return anyClip; }
    const bool sat;
    Runner run;
    QComboBox *signal=select({{"SSB","ssb"},{"PRS","prs"},{"SRS","srs"}}),
        *width=select({{"20 MHz","20"},{"40 MHz","40"}}),
        *band=select({{"B1C  /  L1 C/A  /  E1","gnss-l1"},{"B1C · 窄带","gnss-b1c"}}),
        *route=select({{"联机双端","pair"},{"仅终端","terminal"},{"仅基站","base"}});
    QDoubleSpinBox* duration=number(2,86400,.2,2," s");
    QLabel *state=label("就绪","state"),*details=label("","muted"),*time=label("00:00:00.0","sub"),
        *trace=label("等待采样","tiny"),*amount=label("","tiny");
    QPushButton *start=button("开始采集","primary"),*stop=button("停止","danger"),*reveal=button("目录");
    QProgressBar *bar=new QProgressBar;
    GainBox *terminal,*base;
    QString output,terminalOutput,baseOutput;
    std::function<void(QString)> log;
    std::function<void()> refreshState;
    std::function<void(Lane*)> requested;
    std::function<void(Lane*,const Object&)> observe;
    bool real=false;
    explicit Lane(bool gnss):sat(gnss),run(this),terminal(new GainBox(sat?"gnss":"terminal")),base(new GainBox("base")) {
        setObjectName("panel");
        auto body=boxLayout(this,true,15,10);
        auto title=row();title->addWidget(label(sat?"GNSS 录波":"5G 实验","title"));
        title->addStretch();title->addWidget(state);body->addLayout(title);
        auto cfg=row();
        choose(signal,"prs");
        if(sat) {
            signal->setParent(this);signal->hide();width->setParent(this);width->hide();route->setParent(this);route->hide();
            choose(route,"terminal"); duration->setValue(0);
            cfg->addWidget(band,1);
        } else {
            band->setParent(this);band->hide();cfg->addWidget(signal,1);cfg->addWidget(width,1);cfg->addWidget(route,1);
        }
        duration->setMinimumWidth(103);
        duration->setSpecialValueText("手动停止");duration->setToolTip("录制秒数。接收时可设为 0，持续到手动停止");
        cfg->addWidget(duration,1);body->addLayout(cfg);body->addWidget(details);
        if(!sat) body->addWidget(base);
        else {base->setParent(this);base->hide();}
        body->addWidget(terminal);
        if(sat) {
            auto note=label("可连续覆盖多轮 5G 采集。两路使用不同的 B210，接入同一外部参考。","muted");
            note->setWordWrap(true);note->setMinimumHeight(48);body->addWidget(note);
        }
        body->addStretch(1);
        metrics->setHorizontalSpacing(9);metrics->setVerticalSpacing(9);metrics->setContentsMargins(0,2,0,0);
        for(const auto& s:{"数字功率","峰值 / RMS","削顶占比","接收速率","IQ 数据","已知丢样"}) metric(s);
        body->addLayout(metrics); body->addWidget(rule());
        auto progress=row();progress->addWidget(time);progress->addStretch(1);progress->addWidget(trace);
        body->addLayout(progress);
        bar->setRange(0,1000);bar->setTextVisible(false);bar->setValue(0);
        body->addWidget(bar);
        auto controls=row();controls->addWidget(amount); controls->addStretch();controls->addWidget(reveal);
        controls->addWidget(stop);controls->addWidget(start);body->addLayout(controls);
        stop->setEnabled(false);reveal->setEnabled(false);
        for(auto box:{signal,width,route,band})
            connect(box,&QComboBox::currentIndexChanged,this,[this]{config();});
        connect(duration,&QDoubleSpinBox::valueChanged,this,[this]{budget();});
        for(auto g:{base,terminal}) connect(g->apply,&QPushButton::clicked,this,[this,g]{g->command(run);});
        connect(start,&QPushButton::clicked,this,[this]{if(requested) requested(this);});
        connect(stop,&QPushButton::clicked,this,[this]{requestStop();});
        connect(reveal,&QPushButton::clicked,this,[this]{launchFolder(output);});
        run.onRecord=[this](const Object& r){consume(r); if(observe) observe(this,r);};
        run.onEnd=[this](const Object& r,const QString& e){finish(r,e);};
        config();
    }
    const Profile& selected() const { return profile(sat?value(band):value(signal)+value(width)); }
    void config() {
        if(run.busy()) return;
        const auto& p=selected();
        const auto r=value(route);
        const bool pair=r=="pair";
        bool txTerminal=p.transmitter("terminal");
        terminal->configure(txTerminal,r!="base");
        base->configure(!txTerminal,!sat && r!="terminal");
        hasRx=pair || !p.transmitter(r);
        QString channel=sat?"RX2":(txTerminal?"上行":"下行");
        if(!sat) channel+="  ·  "+QString::number(p.rb)+" RB";
        auto center=hasRx?p.rxCenter:p.center;
        details->setText(channel+"  ·  "+engineering(center/1e6,3)+" MHz  ·  "+
                         engineering(p.rate/1e6,3)+" MS/s  ·  "+engineering(p.bandwidth/1e6)+" MHz");
        const bool finite=pair || !hasRx;
        duration->setMinimum(finite?.02:0.);
        duration->setSpecialValueText(finite?"":"手动停止");
        for(int i=0;i<6;i++) display(i,"—");
        auto keys=hasRx?QStringList{"数字功率","峰值 / RMS","削顶占比","接收速率","IQ 数据","已知丢样"}:
                        QStringList{"提交突发","已确认","发射增益","采样率","中心频率","信号事件"};
        for(int i=0;i<6;i++) captions[i]->setText(keys[i]);
        resetDisplays(); budget();
        start->setText(sat?"开始 GNSS":pair?"开始双端":hasRx?"开始接收":"开始发射");
    }
    void budget() {
        const auto& p=selected();
        const auto count=duration->value()+(value(route)=="pair"?.55:0.);
        amount->setText(!hasRx?"仅发射日志":(count?QString("预计 ")+sizeText(std::llround(count*p.rate)*4):
            fixed(p.rate*4/1e6)+" MB/s"));
        amount->setToolTip("IQ 体积按 sc16 估算。双端时包含 0.4 s 接收提前量和 0.15 s 尾段");
        if(refreshState) refreshState();
    }
    void resetDisplays() {
        for(int i=0;i<6;i++) display(i,"—");
        tone(state,"就绪"); trace->setText(hasRx?"等待采样":"等待发射");
        bar->setRange(0,1000);bar->setValue(0);
        time->setText("00:00:00.0");
        dropped=false; incomplete=false; anyClip=false; lastElapsed=0;
        flow="—";adc="—";lastIndex.clear();
        terminal->idle(); base->idle();
    }
    void setLocked(bool busy) {
        for(auto box:{signal,width,route,band}) box->setEnabled(!busy);
        duration->setEnabled(!busy); start->setEnabled(!busy); stop->setEnabled(busy);
        base->allow(false);terminal->allow(false);
    }
    void begin(Action spec,const QString& root) {
        resetDisplays(); setLocked(true);tone(state,"准备中","warn");
        real=spec.physical;
        terminalOutput.clear();baseOutput.clear();output.clear();reveal->setEnabled(false);
        if(duration->value()==0) bar->setRange(0,0);
        try {run.start(spec,root);}
        catch(...) {setLocked(false);tone(state,"启动失败","bad");bar->setRange(0,1000);throw;}
        if(refreshState) refreshState();
    }
    void requestStop() {
        if(!run.busy() || run.stopping()) return;
        tone(state,"停止中","warn");stop->setEnabled(false);terminal->allow(false);base->allow(false);
        run.stop();
    }
    void consume(const Object& r) {
        const auto type=r["type"].toString();
        const auto side=r.value("side").toString(value(route));
        auto g=side=="base"?base:terminal;
        const QString from=sat?"GNSS":side=="base"?"基站":side=="terminal"?"终端":"双端";
        auto emitLog=[&](const QString& s){if(log) log(from+"  ·  "+s);};
        if(type=="opening" || type=="pair_opening") {
            const auto path=r["folder"].toString();
            if(type=="pair_opening" || !run.paired) output=path;
            if(side=="base") baseOutput=path;
            if(side=="terminal") terminalOutput=path;
        }
        if(type=="ready") {
            auto q=r["readback"].toObject();
            g->locks->setText(real?"参考 + LO 锁定":"模拟时钟"); g->readback(q["gain_db"].toDouble(-1));
            emitLog(real?"锁定外部时钟，PPS 已核对":"模拟设备已连接");
        } else if(type=="health") {
            g->locks->setText("参考 / LO / PPS 正常");
        } else if(type=="pps") {
            if(r["labelled"].toBool()) g->locks->setText(QString("PPS %1 / 3").arg(num(r,"index")+1));
        } else if(type=="armed") {
            emitLog(g->tx?"已设定发射时间":"已设定接收时间");
        }
        if(type=="pair_started" || (!run.paired && (type=="receiving" || (type=="armed" && g->tx)))) {
            if(!run.stopping()) {
                tone(state,real?"实机运行":"模拟中","ok"); terminal->allow(true);base->allow(true);
            }
        } else if(type=="gap") {
            dropped=true; tone(state,"采样有缺口","warn");
            emitLog("采样间断，丢失 "+(r["lost_samples"].isNull()?QString("未知数量"):QString::number(num(r,"lost_samples"))+" 点"));
        } else if(type=="gain" || type=="gain_transition") {
            g->readback(r["gain_db"].toDouble(-1));
            if(type=="gain_transition") emitLog("增益回读 "+engineering(r["gain_db"].toDouble())+" dB");
        } else if(type=="mode") {
            choose(g->mode,r["mode"].toString());
            emitLog("当前增益模式为"+g->mode->currentText());
        } else if(type=="progress" || type=="result") {
            if(type=="progress") g->readback(r["gain_db"].toDouble(-1));
            if(!g->tx) monitor(r,type=="result");
            else {
                const auto sent=num(r,type=="result"?"accepted_bursts":"tx_bursts");
                const auto ack=num(r,type=="result"?"acknowledged_bursts":"tx_ack");
                adc=QString("TX 确认 %1/%2").arg(ack).arg(sent);
                statusLine();
                if(!hasRx) {
                    display(0,QString::number(sent));display(1,QString::number(ack));
                    display(2,g->actual->text());
                    display(3,engineering(selected().rate/1e6,3)+" MS/s");
                    display(4,engineering(selected().center/1e6));
                    if(type=="result") display(5,QString::number(num(r,"signal_events")));
                    else elapsed(r["seconds"].toDouble());
                }
            }
        } else if(type=="saving" && !run.stopping()) tone(state,"正在写盘","warn");
        else if(type=="released") {
            g->locks->setText(r["closed"].toBool()?"已释放":"释放未确认");g->allow(false);
        } else if(type=="error" || type=="rejected" || type=="lock_failure")
            emitLog(r.value("error").toString("外部参考锁定异常"));
    }
    void finish(const Object& r,const QString& problem) {
        setLocked(false);bar->setRange(0,1000);
        if(!problem.isEmpty()) {
            tone(state,"失败","bad"); if(log) log("失败  ·  "+problem);
        } else if(r["state"]=="stopped") {
            tone(state,dropped?"已停止 · 有缺口":"已停止",dropped?"warn":"");
        } else if(incomplete || dropped) tone(state,"完成 · 有缺口","warn");
        else {
            tone(state,anyClip?"完成 · 有削顶":"采集完成",anyClip?"warn":"ok");
            if(duration->value()>0) {
                elapsed(duration->value()+(run.paired?.55:0.));bar->setValue(1000);
            }
        }
        if(output.isEmpty()) output=run.folder;
        reveal->setEnabled(QFileInfo(output).isDir());
        if(log) log((sat?QString("GNSS"):QString("5G"))+"  ·  "+state->text()+"  ·  "+run.linkId.left(10));
        if(refreshState) refreshState();
    }
};
} // namespace toa::desktop
