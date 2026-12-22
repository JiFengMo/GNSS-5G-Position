#include "association.hpp"
#include "export_panel.hpp"
#include "delivery_panel.hpp"
#include "catalog_panel.hpp"
#include <QCommandLineParser>
#include <QStandardPaths>
#include <QTemporaryDir>
#include <cstdio>

using namespace toa;
using namespace toa::desktop;
namespace {
QString normalized(QLineEdit* e) {return QDir::fromNativeSeparators(e->text().trimmed());}
QString defaultRoot() {
    auto root=QDir::cleanPath(QCoreApplication::applicationDirPath()+"/..");
    if(!QFileInfo(root).isWritable() || !QFileInfo(root+"/bin").isDir())
        root=QStandardPaths::writableLocation(QStandardPaths::DocumentsLocation);
    return QDir::toNativeSeparators(QDir(root).filePath("ToA Lab"));
}
class Console final: public QWidget {
    QStackedWidget* pages=new QStackedWidget;
    QButtonGroup* nav=new QButtonGroup(this);
    QLabel *badge=label("模拟设备","badge"),*space=label("","muted"),*summary=label("","muted");
    QPlainTextEdit* events=new QPlainTextEdit;
    QLineEdit *experiment=line("测距实验"),*point=line("P01"),*distance=line({},"选填"),
        *notes=line({},"环境、天线或其他说明"),*root=line(defaultRoot()),*ue=line({},"5G 终端序列号"),
        *gn=line({},"GNSS 接收机序列号"),*bs=line({},"基站序列号"),
        *host=line({},"user@host 或 SSH 别名"),*key=line({},"选填，使用 SSH 配置或本机密钥"),
        *localBind=line({},"选填，控制网络本机 IP"),
        *remoteApp=line("/opt/toa/bin/toa-capture"),*remoteDir=line("/data/toa"),
        *waves=line({},"含各模板 waveform.json 的根目录"),*remoteWaves=line("/opt/toa/waves"),
        *checkPath=line({},"选择含 capture.json 的单端试次目录");
    QComboBox *source=select({{"模拟设备","sim"},{"实机 B210","radio"}}),
        *clockMode=select({{"共源 10 MHz + PPS","common"},{"两端独立授时","separate"}}),
        *volume=select({{"256 MiB","256"},{"512 MiB","512"},{"1 GiB","1024"},{"2 GiB","2048"},{"4 GiB","4096"}}),
        *policy=select({{"持续写盘","stream"},{"先存内存，最多 512 MiB","memory"}});
    QFrame *sitePanel=nullptr,*hardwarePanel=nullptr,*remotePanel=nullptr;
    QCheckBox *continuous=new QCheckBox("短录制也用连续接收");
    QCheckBox *directSSH=new QCheckBox("忽略本机 SSH 配置"),*onlyKey=new QCheckBox("仅接受 Ed25519 主机密钥");
    QCheckBox *digital=new QCheckBox("双端模拟使用本机 OAI 下行波形");
    QSpinBox *digitalDelay=new QSpinBox;
    QSpinBox *maxTx=new QSpinBox;
#ifdef _WIN32
    QCheckBox *raw=new QCheckBox("本机 5G 接收加速 · WinUSB");
    QComboBox *usbFrames=new QComboBox;
#endif
    QPushButton *discover=button("识别本机设备");
    QPushButton *marker=button("记录  F8");
    QComboBox *markerKind=select({{"测点","point"},{"到达","arrive"},{"离开","depart"},{"途经","pass"}});
    QMap<QString,QSet<QString>> markerRequests;
    QLabel *found=label("未扫描","muted");
    QProcess finder;
    QTimer discoveryLimit;
    bool scanning=false;
    QPushButton *browse=nullptr,*save=nullptr,*load=nullptr,*validate=nullptr,*verifyBtn=nullptr;
    QLabel *verifiedLabel=label("尚未选择数据","state");
    QPlainTextEdit *verification=new QPlainTextEdit;
    Lane *five=new Lane(false),*gnss=new Lane(true);
    Association association{five,gnss,[this](QString message){note(message);}};
    CatalogPanel *catalog=new CatalogPanel;
    QProcess verifier;
    ExportPanel *exporter=new ExportPanel;
    DeliveryPanel *delivery=new DeliveryPanel;
    QTimer storage;
    bool closeWhenSafe=false,smoke=false,testing=false;
    int phase=0;
    QString smokeDir,testFailure;
    Object testData;
    QByteArray verificationText;
    QString capturePath;
    QString utcShort() const {return QTime::currentTime().toString("HH:mm:ss");}
    void note(QString line) {
        events->appendPlainText(utcShort()+"    "+line.simplified());
    }
    void failure(const QString& why) {
        note(why);
        if(smoke) { testFailure=why; return; }
        QMessageBox::warning(this,"请检查实验设置",why);
    }
    void chooseFolder(QLineEdit* entry,bool record=false) {
        const auto d=QFileDialog::getExistingDirectory(this,"选择目录",
            QFileInfo(entry->text()).isDir()?entry->text():root->text());
        if(!d.isEmpty()) {
            entry->setText(QDir::toNativeSeparators(d)); if(record) resetVerify();
        }
    }
    QPushButton* pick(QLineEdit* e) {
        auto b=button("浏览");
        connect(b,&QPushButton::clicked,this,[this,e]{chooseFolder(e,e==checkPath);});
        return b;
    }
    void raisePage(int n) {
        if(n>=0 && n<pages->count()) {pages->setCurrentIndex(n);nav->button(n)->setChecked(true);}
    }
    QBoxLayout* newPage() {
        auto area=new QScrollArea;
        area->setWidgetResizable(true);area->setFrameShape(QFrame::NoFrame);
        auto page=new QWidget;page->setObjectName("page");
        area->setWidget(page);pages->addWidget(area);
        auto l=boxLayout(page,true,15,11);
        l->setContentsMargins(20,14,20,14);
        return l;
    }
    QWidget* topBar() {
        auto bg=frame("top");
        auto h=boxLayout(bg,false,0,8);h->setContentsMargins(20,11,20,11);
        h->addWidget(logo());h->addWidget(label("ToA Lab","brand"));h->addSpacing(3);
        h->addWidget(label("射频采集台","tag"));h->addSpacing(28);
        int k=0;
        for(auto txt:{"实验采集","设备与时钟","数据校验","数据交接","试次台账"}) {
            auto b=button(txt,"nav");nav->addButton(b,k++);b->setCheckable(true);h->addWidget(b);
        }
        h->addStretch(1);h->addWidget(badge);
        auto halt=button("全部停止","danger"); h->addWidget(halt);
        connect(halt,&QPushButton::clicked,this,[this]{haltAll();});
        auto escape=new QShortcut(QKeySequence(Qt::Key_Escape),this);
        connect(escape,&QShortcut::activated,this,[this]{haltAll();});
        halt->setToolTip("停止两路并等候释放回执    Esc");
        connect(nav,&QButtonGroup::idClicked,this,[this](int i){raisePage(i);});
        return bg;
    }
    void mainPage() {
        auto page=newPage();
        sitePanel=frame(); auto top=boxLayout(sitePanel,true,13,8);
        auto h=row(12);titled(h,"实验项目",experiment,3);titled(h,"测点",point,2);
        distance->setValidator(new QRegularExpressionValidator(QRegularExpression("[0-9]{1,9}(\\.[0-9]{0,6})?"),distance));
        titled(h,"实测距离 / m",distance,2);titled(h,"备注",notes,5);
        auto cfg=button("连接设置");
        connect(cfg,&QPushButton::clicked,this,[this]{raisePage(1);});
        h->addWidget(cfg,0,Qt::AlignBottom);
        top->addLayout(h);
        auto dirs=row(9);
        dirs->addWidget(label("保存至","muted"));dirs->addWidget(root,1);browse=pick(root);
        dirs->addWidget(browse);dirs->addSpacing(6);dirs->addWidget(space);dirs->addSpacing(8);
        dirs->addWidget(markerKind);dirs->addWidget(marker);top->addLayout(dirs);
        marker->setShortcut(QKeySequence(Qt::Key_F8));
        marker->setToolTip("采集中记录测点、实测距离及备注。各端分别回读设备时刻，保留原始试次信息。");
        for(auto w:{point,distance,notes})
            w->setToolTip("开录后编辑仅用于打标和下一试次。按 F8 将当前填写的信息记入运行中的链路。");
        connect(marker,&QPushButton::clicked,this,[this]{recordMarker();});
        page->addWidget(sitePanel);
        auto cards=row(12);cards->addWidget(five,11);cards->addWidget(gnss,10);
        page->addLayout(cards,1);
        auto logBox=frame();
        auto area=boxLayout(logBox,true,9,4);area->setContentsMargins(14,8,14,9);
        auto caption=row();caption->addWidget(label("操作记录","sub"));caption->addStretch();
        caption->addWidget(summary);area->addLayout(caption);
        events->setReadOnly(true);events->setMaximumBlockCount(500);
        events->setFixedHeight(66);
        area->addWidget(events);page->addWidget(logBox);
    }
    void settingsPage() {
        auto page=newPage();
        auto actions=row(8);
        actions->addWidget(label("设备与时钟","title"));actions->addStretch(1);
        load=button("加载配置");save=button("另存配置");validate=button("检查计划","primary");
        actions->addWidget(load);actions->addWidget(save);actions->addWidget(validate);
        page->addLayout(actions);
        connect(load,&QPushButton::clicked,this,[this]{importProfile();});
        connect(save,&QPushButton::clicked,this,[this]{exportProfile();});
        connect(validate,&QPushButton::clicked,this,[this]{checkPlan();});
        auto opts=row(12);titled(opts,"数据源",source,1);titled(opts,"外部参考",clockMode,2);
        titled(opts,"单卷容量",volume,1);titled(opts,"本机接收方式",policy,2);
        maxTx->setRange(1,TOA_TX_HARD_LIMIT);maxTx->setValue(30);maxTx->setSuffix(" s");
        maxTx->setToolTip("按本次现场授权填写。加载配置时恢复默认上限，发射前仍需人工确认。");
        titled(opts,"发射时长上限",maxTx,1);page->addLayout(opts);
        hardwarePanel=frame();auto local=boxLayout(hardwarePanel,true,15,10);
        auto devices=row(12);
        devices->addWidget(label("B210 角色分配","sub"));devices->addWidget(found);
        devices->addStretch();
        continuous->setToolTip("固定时长仍按计划结束。设备溢出后尝试恢复并记录采样缺口。");
        devices->addWidget(continuous);
#ifdef _WIN32
        raw->setToolTip("仅使用随程序附带的接收库。本机发射、GNSS 和 Linux 接收仍由系统 UHD 负责。");
        devices->addWidget(raw);
        for(int count:{64,128,256,512}) usbFrames->addItem(QString("%1 帧").arg(count),count);
        usbFrames->setCurrentIndex(usbFrames->findData(Options::rawFrameDefault));
        usbFrames->setToolTip("WinUSB 未完成请求数，独立于写盘队列。只用于本机 5G 加速接收。");
        usbFrames->setEnabled(false);
        connect(raw,&QCheckBox::toggled,usbFrames,&QComboBox::setEnabled);
        devices->addWidget(usbFrames);
#endif
        devices->addWidget(discover);local->addLayout(devices);
        configureDiscovery();
        auto serial=row(12);titled(serial,"终端 5G  ·  RF A / TX-RX",ue,1);
        titled(serial,"终端 GNSS  ·  RF A / RX2",gn,1);titled(serial,"基站 5G  ·  RF A / TX-RX",bs,1);
        local->addLayout(serial);
        auto wavDir=row();wavDir->addWidget(label("本机基站 OAI 波形","muted"));wavDir->addWidget(waves,1);
        wavDir->addWidget(pick(waves));local->addLayout(wavDir);
        auto fixture=row();
        fixture->addWidget(digital);
        digitalDelay->setRange(0,1536);digitalDelay->setValue(9);digitalDelay->setSuffix(" 样本");
        digitalDelay->setEnabled(false);
        connect(digital,&QCheckBox::toggled,digitalDelay,&QSpinBox::setEnabled);
        fixture->addWidget(label("数字延迟","muted"));fixture->addWidget(digitalDelay);
        fixture->addWidget(label("只影响本机下行模拟，发射增益不参与信道计算。","muted"));
        fixture->addStretch();local->addLayout(fixture);
        auto h=label("每台设备使用独立序列号。外场请选择两端独立授时，终端两台设备仍需接入同一参考。","muted");
        h->setWordWrap(true);local->addWidget(h);page->addWidget(hardwarePanel);
        remotePanel=frame();auto net=boxLayout(remotePanel,true,15,10);
        net->addWidget(label("联机双端  ·  Linux 基站","sub"));
        auto id=row(10);titled(id,"SSH 主机",host,2);titled(id,"身份文件路径",key,3);
        auto keyBtn=button("浏览");id->addWidget(keyBtn,0,Qt::AlignBottom);
        connect(keyBtn,&QPushButton::clicked,this,[this]{
            auto s=QFileDialog::getOpenFileName(this,"选择已配置的 SSH 身份文件");
            if(!s.isEmpty()) key->setText(QDir::toNativeSeparators(s));
        });
        net->addLayout(id);
        auto route=row(10);
        route->addWidget(label("本地绑定地址","muted"));
        route->addWidget(localBind,1);
        route->addWidget(directSSH);route->addWidget(onlyKey);
        net->addLayout(route);
        auto dst=row();titled(dst,"远端采集程序",remoteApp,3);titled(dst,"远端数据目录",remoteDir,2);
        titled(dst,"远端 OAI 波形根目录",remoteWaves,3);net->addLayout(dst);
        auto hint=label("基站预装 UHD 和 OAI。联机实测使用 SSH 公钥认证并检查主机密钥。配置文件只记录路径，不复制私钥。","muted");
        hint->setWordWrap(true);net->addWidget(hint);
        page->addWidget(remotePanel);
        auto info=label("模拟模式不会搜索或打开设备。检查计划只验证参数和命令。实机启动前仍须确认接线、发射条件和现场授权。","muted");
        info->setWordWrap(true);page->addWidget(info);page->addStretch(1);
    }
    void configureDiscovery() {
        discoveryLimit.setSingleShot(true);
        connect(&discoveryLimit,&QTimer::timeout,this,[this]{
            if(scanning) finder.kill();
        });
        connect(discover,&QPushButton::clicked,this,[this]{
            if(scanning || busy() || !physical() || smoke) return;
            if(QMessageBox::question(this,"识别本机设备",
                "将通过 UHD 枚举本机的 B2xx。请先确认设备空闲。不会发射、采集或连接远端基站。",
                QMessageBox::Yes|QMessageBox::Cancel,QMessageBox::Cancel)!=QMessageBox::Yes) return;
            try {
                const auto program=executable("toa-capture");
                scanning=true; refreshState();found->setText("正在识别…");
                discoveryLimit.start(20000);
                finder.start(program,{"devices","--source","uhd","--arm"},QIODevice::ReadOnly);
            } catch(const std::exception& e) {failure(QString::fromUtf8(e.what()));}
        });
        connect(&finder,&QProcess::errorOccurred,this,[this](QProcess::ProcessError e){
            if(e==QProcess::FailedToStart) finishDiscovery(false);
        });
        connect(&finder,&QProcess::finished,this,[this](int c,QProcess::ExitStatus s){
            finishDiscovery(s==QProcess::NormalExit && c==0);
        });
    }
    void finishDiscovery(bool ok) {
        discoveryLimit.stop();scanning=false;refreshState();
        const auto text=finder.readAllStandardOutput().trimmed();
        const auto data=QJsonDocument::fromJson(text.mid(text.lastIndexOf('\n')+1)).object();
        const auto trouble=QString::fromUtf8(finder.readAllStandardError()).right(800);
        if(closeWhenSafe) return;
        if(!ok || data["type"]!="devices" || data["source"]!="uhd" || data["stream_started"].toBool(true)) {
            found->setText("识别失败");
            failure("未能识别本机设备。请检查驱动、USB 连接及设备占用。\n"+data["error"].toString()+"\n"+trouble);
            return;
        }
        const auto radios=data["devices"].toArray();
        found->setText(QString("本机发现 %1 台").arg(radios.size()));
        if(radios.isEmpty()) return;
        QDialog dialog(this);
        dialog.setWindowTitle("指定本机角色");
        auto layout=boxLayout(&dialog,true,20,14);
        layout->addWidget(label("按机身序列号分配角色，未选设备保持原设置。","muted"));
        layout->addWidget(label("基站选项仅用于本机运行基站。联网时请填写远端序列号。","muted"));
        QVector<QPair<QString,QComboBox*>> picks;
        for(const auto& item:radios) {
            const auto obj=item.toObject();const auto id=obj["serial"].toString();
            auto rowLayout=row();
            rowLayout->addWidget(label(obj["product"].toString()+"   "+id,"sub"),1);
            auto role=select({{"不分配",""},{"5G 终端","terminal"},{"GNSS 终端","gnss"},{"本机基站","base"}});
            picks.append({id,role});rowLayout->addWidget(role);layout->addLayout(rowLayout);
        }
        auto buttons=row();auto back=button("取消"),apply=button("应用分配","primary");
        buttons->addStretch();buttons->addWidget(back);buttons->addWidget(apply);layout->addLayout(buttons);
        connect(back,&QPushButton::clicked,&dialog,&QDialog::reject);
        connect(apply,&QPushButton::clicked,&dialog,[&] {
            QMap<QString,QString> target;
            for(const auto& pick:picks) {
                auto k=value(pick.second);
                if(k.isEmpty()) continue;
                if(target.contains(k)) {QMessageBox::warning(&dialog,"角色重复","每个角色最多分配一台设备。");return;}
                target[k]=pick.first;
            }
            QMap<QString,QLineEdit*> boxes{{"terminal",ue},{"gnss",gn},{"base",bs}};
            for(auto it=boxes.begin();it!=boxes.end();++it) {
                if(target.contains(it.key())) it.value()->setText(target[it.key()]);
                else if(target.values().contains(it.value()->text().trimmed())) it.value()->clear();
            }
            dialog.accept();
        });
        dialog.exec();
    }
    void verifyPage() {
        auto page=newPage();
        auto box=frame();auto form=boxLayout(box,true,16,12);
        auto title=row();title->addWidget(label("试次完整性校验","title"));
        title->addStretch();title->addWidget(verifiedLabel);form->addLayout(title);
        auto text=label("重新计算每个分卷和日志的 SHA-256，核对块索引、时间连续性或发射确认记录。不会打开设备。","muted");
        text->setWordWrap(true);form->addWidget(text);
        auto path=row(8);path->addWidget(checkPath,1);path->addWidget(pick(checkPath));
        verifyBtn=button("开始校验","primary");path->addWidget(verifyBtn);
        form->addLayout(path);
        auto hot=row();
        for(int i=0;i<3;i++) {
            auto b=button(i==0?"最近终端":i==1?"最近基站":"最近 GNSS");
            connect(b,&QPushButton::clicked,this,[this,i]{
                const auto p=i==0?five->terminalOutput:i==1?five->baseOutput:gnss->terminalOutput;
                if(p.isEmpty() || !QFileInfo(p+"/capture.json").isFile()) {
                    failure("本机没有对应单端试次。远端数据须先复制到本地。");return;
                }
                checkPath->setText(QDir::toNativeSeparators(p));
            });
            hot->addWidget(b);
        }
        auto open=button("打开目录");hot->addStretch();hot->addWidget(open);form->addLayout(hot);
        connect(open,&QPushButton::clicked,this,[this]{launchFolder(checkPath->text());});
        connect(checkPath,&QLineEdit::textChanged,this,[this]{resetVerify();});
        connect(verifyBtn,&QPushButton::clicked,this,[this]{verify();});
        verification->setReadOnly(true);verification->setMinimumHeight(120);form->addWidget(verification,1);
        page->addWidget(box,1);
        page->addWidget(exporter);
        exporter->current=[this]{return normalized(checkPath);};
        exporter->failure=[this](const QString& s){failure(s);};
        exporter->refreshState=[this]{refreshState();};
        newPage()->addWidget(delivery,1);
        newPage()->addWidget(catalog,1);
        catalog->refreshState=[this]{refreshState();};
        catalog->dataRoot=[this]{return root->text();};
        catalog->verify=[this](const QString& folder){
            raisePage(2);checkPath->setText(QDir::toNativeSeparators(folder));verify();
        };
        catalog->deliver=[this](const Object& trial){
            delivery->fillTrial(trial);
            raisePage(3);
            note(trial.contains("time_link")?
                 "已找到同场卫星记录。联合交接须勾选包含 GNSS 并复核时标。上行联合交接要同时提供基站记录。":
                 "已填入试次记录。可按需补充本机文件，预览清单后再交接");
        };
        delivery->refreshState=[this]{refreshState();};
        delivery->failure=[this](const QString& s){failure(s);};
        delivery->network=[this]{auto n=network();n.insert("root",normalized(remoteDir));return n;};
        delivery->recent=[this]{
            return QStringList{five->output,five->baseOutput,five->terminalOutput,gnss->terminalOutput,
                               five->run.folder.isEmpty()?QString():five->run.folder+"/time-link.json"};
        };
        connect(&verifier,&QProcess::readyReadStandardOutput,this,[this]{verificationText+=verifier.readAllStandardOutput();});
        connect(&verifier,&QProcess::errorOccurred,this,[this](QProcess::ProcessError e){
            if(e==QProcess::FailedToStart) verificationDone(false);
        });
        connect(&verifier,&QProcess::finished,this,[this](int c,QProcess::ExitStatus s){
            verificationDone(c==0 && s==QProcess::NormalExit);
        });
    }
    void resetVerify() {
        verification->clear();tone(verifiedLabel,"待校验");
    }
    void verify() {
        try {
            if(verifier.state()!=QProcess::NotRunning) return;
            require(!busy() && !exporter->busy() && !delivery->busy() && !catalog->busy(),"请在采集或导出结束后校验，避免争用磁盘");
            capturePath=normalized(checkPath);
            require(!capturePath.isEmpty() && !capturePath.startsWith("//") &&
                    QFileInfo(capturePath+"/capture.json").isFile(),"请选择本机含 capture.json 的单端试次目录");
            auto exe=executable("toa-capture");
            verificationText.clear(); resetVerify();tone(verifiedLabel,"校验中","warn");
            verifyBtn->setEnabled(false);
            verifier.start(exe,{"verify",capturePath},QIODevice::ReadOnly);
            refreshState();
        } catch(const std::exception& e) {failure(QString::fromUtf8(e.what()));}
    }
    void verificationDone(bool ok) {
        verificationText+=verifier.readAllStandardOutput();
        refreshState();verifyBtn->setEnabled(!busy());
        if(normalized(checkPath)!=capturePath) {resetVerify();return;}
        auto r=QJsonDocument::fromJson(verificationText).object();
        ok=ok && r["type"]=="verified";
        if(ok) {
            auto m=readJsonSafe(capturePath+"/capture.json");
            const bool complete=r["state"]=="completed" && m["released"].toBool() &&
                (r["direction"]=="tx" || m["full_coverage"].toBool());
            tone(verifiedLabel,complete?"校验通过":"校验通过 · 非完整试次",complete?"ok":"warn");
        } else tone(verifiedLabel,"校验失败","bad");
        QString line=ok?"校验检查文件内容与记录的一致性。时间配对、测距和标定需在分析端另行核实。":
                     r.value("error").toString("请检查程序和数据目录");
        verification->setPlainText(line+"\n\n"+QString::fromUtf8(QJsonDocument(r).toJson()));
    }
    static Object readJsonSafe(const QString& name) {
        try {return readJson(name);}catch(...) {return {};}
    }
    bool busy() const {return five->run.busy() || gnss->run.busy();}
    bool physical() const {return value(source)=="radio";}
    QMap<QString,QLineEdit*> entries() const {
        return {{"project",experiment},{"point",point},{"distance",distance},{"notes",notes},{"root",root},
            {"serial_5g",ue},{"serial_gnss",gn},{"serial_base",bs},{"host",host},{"identity_path",key},
            {"bind_address",localBind},{"remote_program",remoteApp},{"remote_root",remoteDir},{"local_waveforms",waves},{"remote_waveforms",remoteWaves}};
    }
    Object network() const {
        Object net{{"host",host->text().trimmed()},{"executable",normalized(remoteApp)},
                   {"identity_file",normalized(key)},{"no_config",directSSH->isChecked()},
                   {"ed25519_only",onlyKey->isChecked()}};
        if(!localBind->text().trimmed().isEmpty())
            net.insert("bind_address",localBind->text().trimmed());
        return net;
    }
    Object preferences() const {
        Object o{{"schema","toa-lab-settings/v1"},{"clock",value(clockMode)},{"volume_mib",value(volume)},
            {"write",value(policy)},{"route",value(five->route)},{"signal",value(five->signal)},
            {"mhz",value(five->width)},{"band",value(gnss->band)},{"duration",five->duration->value()},
            {"gnss_duration",gnss->duration->value()}};
        auto m=entries();for(auto it=m.begin();it!=m.end();++it) o.insert(it.key(),it.value()->text());
        o.insert("no_config",directSSH->isChecked());
        o.insert("ed25519_only",onlyKey->isChecked());
        o.insert("continuous",continuous->isChecked());
        o.insert("digital_sim",digital->isChecked());
        o.insert("digital_delay_samples",digitalDelay->value());
#ifdef _WIN32
        o.insert("winusb_raw",raw->isChecked());
        o.insert("usb_frames",usbFrames->currentData().toInt());
#endif
        for(auto g:{five->base,five->terminal,gnss->terminal})
            o.insert("gain_"+g->side,Object{{"db",g->db->value()},{"mode",value(g->mode)}});
        return o;
    }
    void restore(const Object& o) {
        require(!busy() && o["schema"]=="toa-lab-settings/v1","配置文件版本或状态不匹配");
        choose(source,"sim");
        maxTx->setValue(30);
        host->clear();key->clear();localBind->clear();
        directSSH->setChecked(o["no_config"].toBool());
        onlyKey->setChecked(o["ed25519_only"].toBool());
        continuous->setChecked(o["continuous"].toBool());
        digital->setChecked(o["digital_sim"].toBool());
        digitalDelay->setValue(o["digital_delay_samples"].toInt(9));
#ifdef _WIN32
        raw->setChecked(o["winusb_raw"].toBool());
        usbFrames->setCurrentIndex(std::max(0,usbFrames->findData(o["usb_frames"].toInt(64))));
#endif
        auto m=entries();
        for(auto it=m.begin();it!=m.end();++it)
            if(o[it.key()].isString()) it.value()->setText(o[it.key()].toString());
        choose(clockMode,o["clock"].toString());choose(volume,o["volume_mib"].toString());
        choose(policy,o["write"].toString());choose(five->signal,o["signal"].toString());
        choose(five->width,o["mhz"].toString());choose(five->route,o["route"].toString());
        choose(gnss->band,o["band"].toString());
        five->duration->setValue(o["duration"].toDouble(2));
        gnss->duration->setValue(o["gnss_duration"].toDouble());
        for(auto g:{five->base,five->terminal,gnss->terminal}) {
            auto q=o["gain_"+g->side].toObject();
            if(!q.isEmpty()) {
                g->db->setValue(q["db"].toDouble());
                choose(g->mode,g->tx?QString("manual"):q["mode"].toString());
            }
        }
        refreshState();
    }
    void importProfile() {
        auto path=QFileDialog::getOpenFileName(this,"加载本地设置",{},"ToA 配置 (*.json)");
        if(path.isEmpty()) return;
        try { restore(readJson(path));note("已加载配置，数据源恢复为模拟设备"); }
        catch(const std::exception& e) {failure(QString::fromUtf8(e.what()));}
    }
    void exportProfile() {
        auto path=QFileDialog::getSaveFileName(this,"另存为新文件",{},"ToA 配置 (*.json)");
        if(path.isEmpty()) return;
        try {
            if(!path.endsWith(".json",Qt::CaseInsensitive)) path+=".json";
            saveNew(path,preferences());note("已保存本机设置");
        } catch(const std::exception& e) {failure(QString::fromUtf8(e.what()));}
    }
    void capacity() {
        auto p=normalized(root);
        if(p.isEmpty() || p.startsWith("//") || QDir::isRelativePath(p)) {space->setText("选择本地路径");return;}
        QDir d(p);
        while(!d.exists()) {
            const auto parent=QFileInfo(d.absolutePath()).absolutePath();
            if(parent==d.absolutePath()) break;
            d=QDir(parent);
        }
        try {
            auto bytes=spaceAvailable(d.absolutePath());
            space->setText("可用 "+sizeText(bytes)+"   ·   保留 50 GB");
            space->setStyleSheet(bytes<reserveBytes+marginBytes?"color:#b83636":"");
        } catch(const std::exception&) {space->setText("存储不可用");}
    }
    void refreshState() {
        association.checkClosed();
        const bool lock=busy() || scanning;
        const bool hashing=verifier.state()!=QProcess::NotRunning || exporter->busy() || delivery->busy() || catalog->busy();
        catalog->enable(!lock && !hashing && !closeWhenSafe);
        exporter->enable(!lock && !hashing && !closeWhenSafe);
        delivery->enable(!lock && !hashing && !closeWhenSafe);
        badge->setText(physical()?"实机模式  ·  B210":"模拟设备  ·  无射频");
        badge->setProperty("real",physical());refresh(badge);
        summary->setText(clockMode->currentText()+"   /   "+volume->currentText()+" 分卷   /   "+policy->currentText());
        for(auto w:{source,clockMode,volume,policy}) w->setEnabled(!lock);
        maxTx->setEnabled(!lock);
        for(auto w:{hardwarePanel,remotePanel}) w->setEnabled(!lock && !delivery->busy());
        discover->setEnabled(!lock && !hashing && physical() && !smoke);
        discover->setToolTip(physical()?"仅识别本机 USB 设备":"请先选择实机 B210 数据源");
        load->setEnabled(!lock && !delivery->busy()); validate->setEnabled(!lock);
        root->setEnabled(!lock); browse->setEnabled(!lock);
        experiment->setEnabled(!lock);
        marker->setEnabled(!closeWhenSafe && (canMark(five) || canMark(gnss)));
        for(auto lane:{five,gnss}) lane->start->setEnabled(!hashing && !scanning && !lane->run.busy() && !closeWhenSafe);
        verifyBtn->setEnabled(!lock && !hashing);
        if(closeWhenSafe && !lock && !hashing) QTimer::singleShot(0,this,[this]{close();});
    }
    QString devicePath(bool remote,const Profile& p) const {
        QString w=normalized(remote?remoteWaves:waves);
        require(!w.isEmpty(),"请先选择 OAI 波形根目录");
        if(w.endsWith('/')) w.chop(1);
        return w+"/"+p.id+"/waveform.json";
    }
    bool canMark(Lane* lane) const {
        return lane->run.busy() && !lane->run.stopping() &&
               (lane->terminal->apply->isEnabled() || lane->base->apply->isEnabled());
    }
    void recordMarker() {
        try {
            const auto id=newId();
            Object cmd{{"op","mark"},{"id",id},{"requested_utc",nowUtc()},
                       {"point",safeName(point->text())},{"kind",value(markerKind)},{"note",notes->text()}};
            require(notes->text().size()<=240,"打标备注最多 240 字");
            if(!distance->text().isEmpty()) {
                bool ok=false;
                const auto metres=distance->text().toDouble(&ok);
                require(ok && std::isfinite(metres) && metres>=0 && metres<=1e9,"实测距离填写米数或留空");
                cmd.insert("distance_m",metres);
            }
            for(auto lane:{five,gnss}) if(canMark(lane)) {
                auto send=[&](const QString& side) {
                    const auto name=lane->sat?QString("GNSS"):side=="base"?QString("基站"):QString("终端");
                    markerRequests[id].insert(name);
                    lane->run.send(cmd,side);
                };
                if(lane->run.paired) {send("terminal");send("base");}
                else send(value(lane->route));
            }
            if(!markerRequests.contains(id)) {note("暂无可记录标记的链路");return;}
            note(QString("已请求记录 %1  ·  %2  ·  %3").arg(markerKind->currentText(),point->text(),id.left(8)));
            QTimer::singleShot(1800,this,[this,id]{
                const auto pending=markerRequests.take(id);
                if(!pending.isEmpty()) note("标记 "+id.left(8)+" 未确认  ·  "+pending.values().join("、"));
            });
        } catch(const std::exception& e) {failure(QString::fromUtf8(e.what()));}
    }
    void observe(Lane* lane,const Object& row) {
        association.observe(lane,row);
        if(row["type"]=="marker") {
            const auto id=row["id"].toString();
            const auto side=row.value("side").toString(value(lane->route));
            if(markerRequests.contains(id)) {
                auto& set=markerRequests[id];
                set.remove(lane->sat?"GNSS":side=="base"?"基站":"终端");
                if(set.isEmpty()) {
                    markerRequests.remove(id);
                    note("标记已确认  ·  "+row["point"].toString()+"  ·  "+id.left(8));
                }
            }
        }
        marker->setEnabled(!closeWhenSafe && (canMark(five) || canMark(gnss)));
    }
    Action makeAction(Lane* lane) {
        Action a;
        a.physical=physical();
        require(!a.physical || !smoke,"界面测试仅允许模拟设备");
        a.link=newId();
        const auto& p=lane->selected();
        const auto which=value(lane->route);
        a.pair=which=="pair";
        const QString out=normalized(root);
        require(QDir::isAbsolutePath(out) && !out.startsWith("//"),"请使用本机绝对路径");
        const auto project=safeName(experiment->text());
        const auto pt=safeName(point->text());
        double metres=-1;
        if(!distance->text().isEmpty()) {
            bool good=false;metres=distance->text().toDouble(&good);
            require(good && std::isfinite(metres) && metres>=0,"请填写有效的实测距离或留空");
        }
        const auto secs=lane->duration->value();
        if(a.pair || p.transmitter(which)) {
            require(secs<=maxTx->value(),"超出设备与时钟页的发射时长上限，请按本次现场授权核对设置");
            require(std::abs(secs*50-std::round(secs*50))<1e-8,"发射时长须为 0.02 秒的整数倍");
        }
        const int vol=value(volume).toInt();
        auto endpoint=[&](const QString& side) {
            Options o;
            const bool remote=a.pair && side=="base" && a.physical;
            auto gain=side=="base"?lane->base:lane->terminal;
            o.p=p; o.role=side; o.root=remote?normalized(remoteDir):out;
            o.runId=newId();o.linkId=a.link;o.project=project;o.point=pt;
            o.clock=value(clockMode);o.session=notes->text();o.distance=metres;
            o.seconds=secs+(a.pair && !o.tx()?.55:0.);
            if(o.tx()) o.maxTxSeconds=maxTx->value();
            o.volumeBytes=qint64(vol)*1024*1024;
            o.buffered=!remote && !o.tx() && value(policy)=="memory";
            o.continuous=!o.tx() && continuous->isChecked();
#ifdef _WIN32
            o.usbRaw=a.physical && !remote && !o.tx() && !p.gnss() && raw->isChecked();
            if(o.usbRaw) o.usbFrames=usbFrames->currentData().toInt();
            require(!o.usbRaw || QFileInfo::exists(QCoreApplication::applicationDirPath()+"/transport/libusb-1.0.dll"),
                    "缺少 WinUSB 接收库，请检查完整部署包或取消本机接收加速");
#endif
            o.mode=o.tx()?"manual":value(gain->mode);
            o.gain=gain->db->value();o.heartbeatMs=1800;
            if(a.physical) {
                o.arm=true;
                o.serial=(side=="base"?bs:(lane->sat?gn:ue))->text().trimmed();
                require(!o.serial.isEmpty(),"请在设备与时钟页填写使用中的 B210 序列号");
                if(o.tx() && p.downlink()) {o.source="oai";o.oaiConfig=devicePath(remote,p);}
                else o.source="uhd";
                if((lane->sat && five->run.busy() && five->terminal->enabled) ||
                   (!lane->sat && lane->terminal->enabled && gnss->run.busy()))
                    require(gn->text().trimmed()!=ue->text().trimmed(),"GNSS 和 5G 终端需要不同设备");
            }
            if(!a.physical && a.pair && p.downlink() && o.tx() && digital->isChecked()) {
                o.oaiConfig=devicePath(false,p);
                require(QFileInfo::exists(o.oaiConfig),"找不到本机 OAI 波形，请核对模板或取消数字回放");
            }
            o.validate(remote);
            return o;
        };
        auto describe=[&](const Options& o) {
            const auto text=o.tx()?"TX":"RX";
            const auto device=lane->sat?"GNSS":o.role=="base"?"基站":"终端";
            return QString("%1   %2   %3 dB   %4 MHz   %5   %6\n%7")
                .arg(device,text,engineering(o.gain),engineering((o.tx()?p.center:p.rxCenter)/1e6,3),
                    p.antenna,o.physical()?o.serial:"模拟",o.root)
                +(o.usbRaw?QString("\nWinUSB RAW_IO · %1 帧").arg(o.usbFrames):QString())+(o.continuous?"\n连续接收":"")
                +(o.tx()?QString("\n本次发射上限 %1 s").arg(o.maxTxSeconds):QString());
        };
        a.detail=p.id.toUpper()+"  ·  "+clockMode->currentText()+"  ·  "+
            (secs?engineering(secs)+" s":"持续至手动停止")+"\n"+project+"  /  "+pt+"\n\n";
        if(a.pair) {
            a.program=executable("toa-pair");
            const auto b=endpoint("base"),t=endpoint("terminal");
            a.local=t;
            require(!a.physical || b.serial!=t.serial,"双端不能使用同一设备序列号");
            auto settings=[](const Options& o) {
                Object node{{"run_id",o.runId},{"gain_db",o.gain},{"mode",o.mode},{"out",o.root},
                            {"buffered",o.buffered},{"continuous",o.continuous},{"winusb_raw",o.usbRaw}};
                if(o.physical()) node["serial"]=o.serial;
                if(o.usbRaw) node["usb_frames"]=o.usbFrames;
                if(!o.oaiConfig.isEmpty()) node["oai_config"]=o.oaiConfig;
                return node;
            };
            a.job={{"schema","toa-lab-pair/v1"},{"physical",a.physical},{"project",project},{"point",pt},
                {"session",t.session},{"link_id",a.link},{"profile",p.id},{"clock_mode",t.clock},
                {"duration_s",secs},{"max_tx_s",maxTx->value()},{"volume_mib",vol},
                {"base",settings(b)},{"terminal",settings(t)}};
            if(!a.physical && p.downlink() && digital->isChecked()) {
                a.job.insert("digital_delay_samples",digitalDelay->value());
                a.detail+=QString("OAI 数字回放  ·  已知延迟 %1 样本\n").arg(digitalDelay->value());
            }
            if(metres>=0) a.job["distance_m"]=metres;
            if(a.physical) {
                a.job["remote"]=network();
                a.detail+="SSH  "+host->text().trimmed()+"\n";
            }
            PairPlan dry(a.job,a.physical);
            a.detail+=describe(b)+"\n\n"+describe(t);
        } else {
            a.program=executable("toa-capture");
            auto& o=a.local;o=endpoint(which);
            a.arguments=QStringList{"run","--role",o.role,"--source",o.source,"--profile",p.id,
               "--clock",o.clock,"--project",o.project,"--point",o.point,"--out",o.root,
               "--run-id",o.runId,"--link-id",o.linkId,"--duration",QString::number(secs,'f',2),
               "--volume-mib",QString::number(vol),"--gain",QString::number(o.gain,'f',2),
               "--mode",o.mode,"--control","--heartbeat-ms",QString::number(o.heartbeatMs)};
            if(metres>=0) a.arguments<<"--distance-m"<<QString::number(metres,'g',15);
            if(o.tx()) a.arguments<<"--max-tx-s"<<QString::number(o.maxTxSeconds);
            if(!o.session.isEmpty()) a.arguments<<"--session"<<o.session;
            if(!o.oaiConfig.isEmpty()) a.arguments<<"--oai-config"<<o.oaiConfig;
            if(o.buffered) a.arguments<<"--buffered";
            if(o.continuous) a.arguments<<"--continuous";
            if(o.usbRaw) a.arguments<<"--winusb-raw"<<"--usb-frames"<<QString::number(o.usbFrames);
            if(a.physical) a.arguments<<"--serial"<<o.serial<<"--arm";
            a.detail+=describe(o);
        }
        return a;
    }
    void checkPlan() {
        QString result;
        for(auto lane:{five,gnss}) {
            result+=lane->sat?"\n\nGNSS 录波\n":"5G 实验\n";
            try {result+=makeAction(lane).detail;}
            catch(const std::exception& e) {result+="设置待补充   "+QString::fromUtf8(e.what());}
        }
        QMessageBox::information(this,"本地计划检查 · 未连接设备",result);
    }
    void launch(Lane* lane) {
        if(lane->run.busy()) return;
        try {
            require(!scanning && verifier.state()==QProcess::NotRunning && !exporter->busy() && !delivery->busy() && !catalog->busy(),
                    "正在识别设备、校验文件或导出数据");
            auto a=makeAction(lane);
            if(a.physical) {
                const bool tx=a.pair || a.local.tx();
                const auto title=tx?"确认本次射频发射":"确认本次接收";
                auto prompt=a.detail+"\n\n请核对接线、参考时钟、增益和本次实验授权。";
                if(tx) prompt+="\n确认后将发射射频信号。";
                if(QMessageBox::warning(this,title,prompt,QMessageBox::Yes|QMessageBox::Cancel,
                    QMessageBox::Cancel)!=QMessageBox::Yes) return;
            }
            note(QString(lane->sat?"GNSS":"5G")+"  ·  "+lane->selected().id.toUpper()+
                 "  ·  "+(a.physical?"实机":"模拟")+"  ·  "+a.link.left(10));
            lane->begin(a,a.local.root);
            if(five->run.busy() && gnss->run.busy()) {
                association.begin(lane,a.physical);
                note("已关联本机两路请求。实际时间重叠须由采样时标核验");
            }
        } catch(const std::exception& e) {
            if(lane->run.busy()) lane->requestStop();
            failure(QString::fromUtf8(e.what()));refreshState();
        }
    }
    void haltAll() {five->requestStop();gnss->requestStop();}
    void closeEvent(QCloseEvent* e) override {
        if(busy() || scanning || verifier.state()!=QProcess::NotRunning || exporter->busy() || delivery->busy() || catalog->busy()) {
            e->ignore();
            if(closeWhenSafe) return;
            if(!smoke && QMessageBox::question(this,"退出采集台","停止正在进行的操作，并等待设备释放后退出？",
                QMessageBox::Yes|QMessageBox::Cancel,QMessageBox::Cancel)!=QMessageBox::Yes) return;
            closeWhenSafe=true;
            if(scanning) finder.kill();
            if(verifier.state()!=QProcess::NotRunning) verifier.terminate();
            if(exporter->busy()) exporter->stop();
            if(delivery->busy()) delivery->stop();
            if(catalog->busy()) catalog->stop();
            haltAll();refreshState();
        } else e->accept();
    }
    void finishTest() {
        if(busy()) {haltAll();QTimer::singleShot(300,this,[this]{finishTest();});return;}
        if(exporter->busy() || delivery->busy() || catalog->busy()) {
            exporter->stop();delivery->stop();catalog->stop();
            QTimer::singleShot(200,this,[this]{finishTest();});return;
        }
        testData["failure"]=testFailure;testData["steps"]=phase;
        if(!testFailure.isEmpty()) testData["log"]=events->toPlainText();
        try {saveNew(smokeDir+"/gui-result.json",testData);}
        catch(...) {QCoreApplication::exit(3);return;}
        QCoreApplication::exit(testFailure.isEmpty() && phase>=5?0:2);
    }
    void advanceTest() {
        if(!testing) return;
        try {
            require(!physical(),"simulation required");
            require(testFailure.isEmpty(),testFailure);
            if(phase==0) {
                root->setText(smokeDir);
                experiment->setText("GUI 中文项目");
                point->setText("首个测点");distance->setText("3.250");notes->setText("UI simulation");
                choose(five->signal,"srs");choose(five->width,"40");five->duration->setValue(1.4);
                choose(gnss->band,"gnss-b1c");gnss->duration->setValue(0);
                localBind->setText("127.0.0.1"); directSSH->setChecked(true); onlyKey->setChecked(true);
                auto o=preferences(); restore(o); require(o==preferences(),"settings round trip");
                const auto net=network();
                require(net["bind_address"]=="127.0.0.1" && net["no_config"].toBool() &&
                        net["ed25519_only"].toBool(),"missing link options");
                saveNew(smokeDir+"/settings.json",o);
                gnss->start->click();
                require(gnss->run.busy(),"GNSS did not start");
                phase=10;
            } else if(phase==10 && gnss->terminal->apply->isEnabled()) {
                // Exercise the normal sequence: leave the receiver running
                // across several short 5G trials, even on a cold desktop.
                five->start->click();
                require(five->run.busy(),"pair did not start");
                phase=1;
            } else if(phase==1 && five->clipped() && five->terminal->apply->isEnabled() && gnss->terminal->apply->isEnabled()) {
                five->terminal->db->setValue(7.5);five->terminal->apply->click();
                five->base->db->setValue(22);five->base->apply->click();
                choose(gnss->terminal->mode,"track");gnss->terminal->apply->click();
                point->setText("沿途测点");distance->setText("6.75");choose(markerKind,"pass");
                require(marker->isEnabled(),"marker disabled");
                marker->click();
                point->setText("首个测点");distance->setText("3.250");
                phase=2;
            } else if(phase==2 && !five->run.busy()) {
                // The simulated 50 dB start clips before the commanded step
                // to 22 dB. Ensure the dashboard preserves this warning.
                require(gnss->run.busy() && five->state->text()=="完成 · 有削顶",
                        "unexpected first trial state "+five->state->text());
                testData["warning"]=five->state->text();
                testData["pair"]=five->output;testData["base"]=five->baseOutput;testData["terminal"]=five->terminalOutput;
                require(QFileInfo(five->run.folder+"/association.json").isFile(),"missing association");
                point->setText("次测点");choose(five->signal,"prs");choose(five->width,"20");
                choose(five->route,"terminal");five->duration->setValue(1.2);
                five->start->click();require(five->run.busy(),"independent 5G RX failed");phase=3;
            } else if(phase==3 && !five->run.busy()) {
                require(gnss->run.busy() && five->state->text()=="采集完成",
                        "second capture failed "+five->state->text());
                testData["standalone"]=five->output;
                point->setText("独立上行");choose(five->signal,"srs");five->duration->setValue(1.2);
                five->start->click();require(five->run.busy(),"standalone TX did not start");phase=6;
            } else if(phase==6 && five->terminal->apply->isEnabled()) {
                five->terminal->db->setValue(8.75);five->terminal->apply->click();phase=7;
            } else if(phase==7 && !five->run.busy()) {
                require(gnss->run.busy() && five->state->text()=="采集完成",
                        "standalone TX failed "+five->state->text());
                testData["standalone_tx"]=five->output;
                // This run ends before the minimum 110 ms between the first
                // and last witness requests. Never claim a verified link.
                point->setText("短时标边界");choose(five->signal,"prs");five->duration->setValue(.02);
                five->start->click();require(five->run.busy(),"short record did not start");phase=9;
            } else if(phase==9 && !five->run.busy()) {
                require(gnss->run.busy() && five->state->text()=="采集完成","short capture failed");
                testData["short_rx"]=five->output;gnss->stop->click();phase=4;
            } else if(phase==4 && !busy()) {
                require(gnss->state->text()=="已停止","manual stop failed");
                testData["companion"]=gnss->output;
                raisePage(4);catalog->browse(smokeDir);
                require(catalog->busy() && !verifyBtn->isEnabled() && !five->start->isEnabled() &&
                        !gnss->start->isEnabled(),"catalog must run separately");
                phase=14;
            } else if(phase==14 && !catalog->busy()) {
                catalog->checkOffline(readJson(testData["pair"].toString()+"/pair.json")["link_id"].toString());
                require(pages->currentIndex()==3 && !delivery->busy(),"handoff navigation");
                testData["catalog"]=true;
                raisePage(2);checkPath->setText(testData["standalone"].toString());
                verifyBtn->click();phase=5;
            } else if(phase==5 && verifier.state()==QProcess::NotRunning) {
                require(verifiedLabel->text()=="校验通过","verification failed");
                if(exporter->hasTool() && !testData.contains("converted")) {
                    exporter->exercise(smokeDir);
                    require(exporter->busy() && !verifyBtn->isEnabled() && !five->start->isEnabled() &&
                            !gnss->start->isEnabled(),"expected exclusive data conversion");
                    phase=8;
                    QTimer::singleShot(100,this,[this]{advanceTest();});return;
                }
                if(delivery->hasTool() && !testData.contains("received")) {
                    raisePage(3);
                    delivery->exerciseReceive(testData["pair"].toString(),testData["base"].toString(),
                                              testData["terminal"].toString(),smokeDir);
                    require(delivery->busy() && !verifyBtn->isEnabled() && !five->start->isEnabled() &&
                            !gnss->start->isEnabled(),"expected exclusive local transfer");
                    phase=13;
                } else if(delivery->hasTool() && !testData.contains("handoff")) {
                    raisePage(3);
                    delivery->exercise(testData["short_rx"].toString(),smokeDir,false);
                    require(delivery->busy() && !verifyBtn->isEnabled() && !five->start->isEnabled() &&
                            !gnss->start->isEnabled(),"expected exclusive handoff preview");
                    phase=11;
                } else {testing=false;finishTest();return;}
            } else if(phase==13 && !delivery->busy()) {
                require(delivery->success,"local base collection failed");
                testData["received"]=delivery->output;
                phase=5;
            } else if(phase==11 && !delivery->busy()) {
                delivery->exercise({},smokeDir,true);
                require(delivery->busy() && !verifyBtn->isEnabled(),"handoff preview or start failed");
                phase=12;
            } else if(phase==12 && !delivery->busy()) {
                require(delivery->success,"handoff copy failed");
                testData["handoff"]=delivery->output;
                phase=5;
            } else if(phase==8 && !exporter->busy()) {
                require(exporter->success,"conversion failed");
                testData["converted"]=exporter->output;phase=5;
            } else if(phase==10 || phase==1 || phase==6) {
                require(gnss->run.busy(),"GNSS ended before controls were ready: "+gnss->state->text());
                require(phase==10 || five->run.busy(),"5G ended before controls were ready: "+five->state->text());
            }
        } catch(const std::exception& e) {
            testFailure=QString::fromUtf8(e.what());testing=false;finishTest();return;
        }
        QTimer::singleShot(70,this,[this]{advanceTest();});
    }
public:
    Console(QWidget* parent=nullptr):QWidget(parent) {
        setObjectName("canvas"); setWindowTitle("ToA Lab   ·   射频采集台");
        setAttribute(Qt::WA_StyledBackground);
        auto app=boxLayout(this,true,0,0);app->addWidget(topBar());app->addWidget(pages,1);
        mainPage();settingsPage();verifyPage();
        for(auto lane:{five,gnss}) {
            lane->requested=[this](Lane* l){ launch(l); };
            lane->observe=[this](Lane* l,const Object& r){ observe(l,r); };
            lane->log=[this](QString s){note(s);};
            lane->refreshState=[this]{refreshState();};
        }
        for(auto b:{source,clockMode,volume,policy})
            connect(b,&QComboBox::currentIndexChanged,this,[this]{refreshState();});
        connect(root,&QLineEdit::editingFinished,this,[this]{capacity();});
        connect(&storage,&QTimer::timeout,this,[this]{capacity();});
        storage.start(4000);
        choose(volume,"1024");
        raisePage(0);refreshState();capacity();resize(1280,860);
        note("已载入模拟设备。联机双端可演练完整收发流程，不产生射频信号");
    }
    void loadSettings(const QString& path) {
        require(!path.isEmpty() && !QDir::fromNativeSeparators(path).startsWith("//"),"use a local configuration");
        restore(readJson(path));
        require(!physical(),"configuration must not enable hardware");
        capacity();
        note("已加载本机设置。当前为模拟设备，未连接基站或实机");
    }
    void browseCatalog(const QString& path,const QString& image,int width,int height) {
        if(!image.isEmpty()) {
            smoke=true;
            catalog->ready=[this,image,width,height](bool ok){
                if(!ok) QTimer::singleShot(0,this,[]{QCoreApplication::exit(2);});
                else snapshot(image,4,width,height);
            };
        }
        raisePage(4);catalog->browse(path);
    }
    void test(QString dir) {
        smoke=true;testing=true;smokeDir=QDir(dir).absolutePath();
        require(QDir().mkpath(smokeDir) && !QFileInfo(smokeDir+"/gui-result.json").exists(),"use an empty directory");
        QTimer::singleShot(100,this,[this]{advanceTest();});
        // The optional frozen tools read every input again for conversion,
        // preview, copy and final audit. Budget for cold VM filesystems too.
        QTimer::singleShot(exporter->hasTool()?120000:30000,this,[this]{
            if(testing) {testing=false;testFailure="GUI timeout at stage "+QString::number(phase);finishTest();}
        });
    }
    void snapshot(QString name,int page,int width,int height) {
        smoke=true;
        raisePage(page);resize(width,height);
        QTimer::singleShot(400,this,[this,name]{
            bool ok=!QFileInfo::exists(name) && grab().save(name,"PNG");
            QCoreApplication::exit(ok?0:2);
        });
    }
};
} // namespace
int main(int argc,char** argv) {
    QApplication app(argc,argv);
    app.setApplicationName("ToA Lab");app.setApplicationVersion(TOA_VERSION);
    app.setStyle("Fusion");
    QFont font=app.font();
    font.setFamilies({"Microsoft YaHei UI","Noto Sans CJK SC","Source Han Sans SC","DejaVu Sans"});
    app.setFont(font);app.setStyleSheet(stylesheet());
    QCommandLineParser cli;
    cli.addHelpOption();cli.addVersionOption();
    cli.addOption({"snapshot","Save an offline screenshot and quit","path"});
    cli.addOption({"settings","Load local UI settings in simulation mode","path"});
    cli.addOption({"catalog","Browse local trial metadata only","directory"});
    cli.addOption({"page","Preview page 0, 1, 2, 3 or 4","index","0"});
    cli.addOption({"size","Preview dimensions","size","1280x860"});
    cli.addOption({"smoke-test","Exercise the offline GUI with synthetic data and quit","directory"});
    cli.process(app);
    try {
        Console window;
        if(cli.isSet("smoke-test") || cli.isSet("snapshot")) window.setAttribute(Qt::WA_DontShowOnScreen);
        require(!cli.isSet("smoke-test") || (!cli.isSet("snapshot") && !cli.isSet("settings") &&
                !cli.isSet("catalog")),"use --smoke-test alone");
        if(cli.isSet("settings")) window.loadSettings(cli.value("settings"));
        window.show();
        const auto size=cli.value("size").split('x');
        require(size.size()==2,"bad preview size");
        if(cli.isSet("catalog")) {
            require(!cli.value("catalog").trimmed().isEmpty(),"select a directory");
            window.browseCatalog(cli.value("catalog"),cli.value("snapshot"),size[0].toInt(),size[1].toInt());
        } else if(cli.isSet("snapshot")) {
            window.snapshot(cli.value("snapshot"),cli.value("page").toInt(),size[0].toInt(),size[1].toInt());
        } else if(cli.isSet("smoke-test")) window.test(cli.value("smoke-test"));
        return app.exec();
    } catch(const std::exception& e) {std::fprintf(stderr,"%s\n",e.what());return 2;}
}
