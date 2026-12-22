#pragma once
#include "desk_widgets.hpp"
#include <QProcess>
#include <QMessageBox>
#include <QProcessEnvironment>
#include <QJsonDocument>
#include <QRegularExpression>

namespace toa::desktop {
// Preview, verification and delivery always stay local. The separate retrieve
// button requires a confirmed SSH source. Never load a user-selected program.
class DeliveryPanel final: public QWidget {
    QFrame *settings=frame();
    QComboBox *mode=select({{"双端试次","pair"},{"单端接收","rx"},{"单端发射","tx"},{"复核已有副本","review"}});
    QCheckBox *joint=new QCheckBox("包含联合 GNSS 录波");
    QLineEdit *mainPath=line(),*base=line({},"已复制到本机的基站记录"),
              *terminal=line({},"含 capture.json 的终端目录"),
              *gnss=line({},"含 GNSS capture.json 的目录"),
              *link=line({},"选择控制记录中的 time-link.json"),
              *destination=line({},"选择已有的本机保存位置，将新建独立目录"),
              *receipt=line({},"选填，由数据提供者另行保存的 64 位 SHA-256");
    QLabel *caption=label("双端记录","muted"),*status=label("","state");
    QPushButton *preview=button("预览清单"),*write=button("生成本地副本","primary"),
                *cancel=button("取消"),*reveal=button("打开副本");
    QPlainTextEdit *notes=new QPlainTextEdit;
    QMap<QLineEdit*,QWidget*> rows;
    QPushButton *last=button("填入最近试次"),*retrieve=button("取回基站记录");
    QByteArray pending;
    Object lastReceive;
    QString collection;
    QProcess child;
    QString executable,inventory,requested;
    bool active=false,aborted=false,canUse=false;
    void reset() {
        if(active) return;
        inventory.clear();output.clear();success=false;notes->clear();
        tone(status,hasTool()?"待核验":"未安装数据组件");
        enable(canUse);
    }
    void field(QBoxLayout *layout,QString title,QLineEdit *path,bool browse=true) {
        auto w=new QWidget;
        rows[path]=w;
        auto h=boxLayout(w,false,0,10);
        auto c=path==mainPath?caption:label(title,"muted");
        c->setMinimumWidth(95);
        h->addWidget(c);h->addWidget(path,1);
        if(browse) {
            auto b=button("浏览");
            h->addWidget(b);
            connect(b,&QPushButton::clicked,this,[this,path]{
                const auto selectPath=path==link?
                    QFileDialog::getOpenFileName(this,"选择时间关联记录",path->text(),"时间关联 (time-link.json)"):
                    QFileDialog::getExistingDirectory(this,"选择本机目录",path->text());
                if(!selectPath.isEmpty()) path->setText(QDir::toNativeSeparators(selectPath));
            });
        }
        connect(path,&QLineEdit::textChanged,this,[this,path]{
            if(path!=destination) reset();
        });
        layout->addWidget(w);
    }
    void refreshMode() {
        const auto m=value(mode);
        const bool both=m=="pair",review=m=="review",allow=both || m=="rx";
        caption->setText(review?"副本目录":both?"双端记录":"单端记录");
        mainPath->setPlaceholderText(review?"含 handoff.json 的目录":both?"含 pair.json 的目录":"含 capture.json 的目录");
        for(auto e:{base,terminal}) rows[e]->setVisible(both);
        for(auto e:{gnss,link}) rows[e]->setVisible(allow && joint->isChecked());
        joint->setVisible(allow);
        rows[receipt]->setVisible(review);
        rows[destination]->setVisible(!review);
        last->setVisible(!review);
        retrieve->setVisible(both);
        write->setVisible(!review);
        preview->setText(review?"复核副本":"预览清单");
        reset();
    }
    QString path(QLineEdit* editor,bool isFile=false) const {
        const auto v=QDir::fromNativeSeparators(editor->text().trimmed());
        require(QDir::isAbsolutePath(v) && !v.startsWith("//") &&
                (isFile?QFileInfo(v).isFile():QFileInfo(v).isDir()),"请检查本机文件路径及目录");
        return v;
    }
    void launch(const QStringList& args) {
        active=true;aborted=false;success=false;
        if(refreshState) refreshState();
        auto env=QProcessEnvironment::systemEnvironment();
        for(const auto& key:{"PYTHONHOME","PYTHONPATH","PYTHONSTARTUP"}) env.remove(key);
        env.insert("PYTHONUTF8","1");
        child.setProcessEnvironment(env);
        child.start(executable,args,QIODevice::ReadOnly);
    }
    void receive(const QString& mirror={}) {
        if(active || !canUse || !hasTool() || value(mode)!="pair") return;
        try {
            const auto pair=path(mainPath),term=path(terminal),into=path(destination);
            auto doc=readJson(pair+"/pair.json");
            const auto id=doc["link_id"].toString();
            require(doc["released"].toBool() && QRegularExpression("^[0-9a-f]{32}$").match(id).hasMatch(),
                    "只可取回有双端释放回执的试次");
            QStringList args={"receive","--receive","--progress","--pair",pair,"--terminal",term,"--into",into};
            if(mirror.isEmpty()) {
                require(doc["physical"].toBool(),"模拟试次的基站记录已在本机，请选择对应目录");
                require(bool(network),"缺少连接配置");
                const auto net=network();
                const auto site=net["host"].toString(),root=net["root"].toString();
                require(!site.isEmpty() && root.startsWith('/') && root!="/",
                        "请先在设备与时钟页填写 SSH 主机和远端数据目录");
                args<<"--host"<<site<<"--remote-root"<<root;
                if(!net["identity_file"].toString().isEmpty())
                    args<<"--identity-file"<<net["identity_file"].toString();
                if(!net["bind_address"].toString().isEmpty())
                    args<<"--bind-address"<<net["bind_address"].toString();
                if(net["no_config"].toBool()) args<<"--no-config";
                if(net["ed25519_only"].toBool()) args<<"--ed25519-only";
                QMessageBox dialog(QMessageBox::Question,"取回基站试次","",
                                   QMessageBox::Yes|QMessageBox::Cancel,this);
                dialog.setDefaultButton(QMessageBox::Cancel);
                dialog.setTextFormat(Qt::PlainText);
                dialog.setText(QString("将用 SSH 只读连接 %1，核对并取回这一轮的基站记录。\n"
                     "数据根目录  %2\n试次  %3\n保存至  %4\n\n已接收的部分将先核验再续传。此操作不会启动采集。")
                     .arg(site,root,id,QDir::toNativeSeparators(into)));
                if(dialog.exec()!=QMessageBox::Yes) return;
            } else {
                require(!doc["physical"].toBool(),"仅可在本机演练");
                args<<"--local"<<mirror;
            }
            requested="receive";
            inventory.clear();lastReceive={};pending.clear();output.clear();
            collection=QDir(into).filePath("collected-"+id);
            notes->setPlainText("正在核对双端试次与已收文件。\n"+QDir::toNativeSeparators(collection));
            tone(status,"接收基站记录","warn");
            launch(args);
        } catch(const std::exception& e) {
            if(failure) failure(QString::fromUtf8(e.what()));
        }
    }
    void progress() {
        if(requested!="receive") return;
        pending+=child.readAllStandardOutput();
        qsizetype i;
        while((i=pending.indexOf('\n'))>=0) {
            auto obj=QJsonDocument::fromJson(pending.left(i).trimmed()).object();
            pending.remove(0,i+1);
            const auto stage=obj["stage"].toString();
            if(stage=="verified") lastReceive=obj;
            else if(stage=="verify") tone(status,"复核两端日志与 IQ","warn");
            else if(stage=="file" || stage=="copy") {
                tone(status,"取回中   "+sizeText(num(obj,"done"))+" / "+sizeText(num(obj,"total")),"warn");
                notes->setPlainText("正在接收  "+obj["name"].toString()+"\n"+QDir::toNativeSeparators(collection));
            }
        }
    }
    void received(bool normal) {
        progress();
        const auto folder=lastReceive["folder"].toString();
        const auto err=QString::fromUtf8(child.readAllStandardError().right(530)).trimmed();
        const auto hash=lastReceive["capture_sha256"].toString();
        bool ok=normal && !aborted && !folder.isEmpty() && QFileInfo(folder+"/capture.json").isFile() &&
                QFileInfo(folder)==QFileInfo(collection+"/base") &&
                QRegularExpression("^[0-9a-f]{64}$").match(hash).hasMatch();
        if(ok) {
            base->setText(QDir::toNativeSeparators(folder));
            const bool full=lastReceive["complete"].toBool() && lastReceive["coverage"].toBool();
            tone(status,full?"已取回并校验":"已取回 · 原记录不完整",full?"ok":"warn");
            notes->setPlainText(QString("基站  %1 个文件    共 %2    已复用 %3\n"
                        "capture.json    SHA-256    %4\n%5\n"
                        "已填入基站目录。可继续预览清单或添加同场 GNSS 后交接。")
                        .arg(num(lastReceive,"files")).arg(sizeText(num(lastReceive,"total")),
                         sizeText(num(lastReceive,"reused")),hash,QDir::toNativeSeparators(folder)));
            output=folder;
        } else {
            tone(status,aborted?"已取消":"取回失败","bad");
            notes->setPlainText((aborted?QString("本次操作已取消。"):
                (err.isEmpty()?QString("未收到可核验的完成回执"):err))+
                "\n若有已收文件，将保留在 "+QDir::toNativeSeparators(collection));
        }
        success=ok;
        active=false;
        if(refreshState) refreshState();
    }
    void start(bool copy) {
        if(active || !canUse || !hasTool()) return;
        try {
            const auto m=value(mode);
            QStringList args={"deliver","--brief","--"+m,path(mainPath)};
            if(m=="pair") args<<path(base)<<path(terminal);
            if((m=="pair" || m=="rx") && joint->isChecked()) args<<"--joint"<<path(gnss)<<path(link,true);
            if(m=="review" && !receipt->text().trimmed().isEmpty())
                args<<"--sha256"<<receipt->text().trimmed().toLower();
            if(copy) {
                require(!inventory.isEmpty() && m!="review","请先预览清单");
                output=QDir(path(destination)).absoluteFilePath("A-"+newId().left(16));
                require(!QFileInfo::exists(output),"请使用新的输出目录");
                args<<"--out"<<output<<"--expect"<<inventory;
                requested="copy";
            } else {
                output=m=="review"?path(mainPath):QString();
                requested=m=="review"?"review":"preview";
            }
            notes->setPlainText(copy?"将逐项校验、复制并核对副本。\n"+QDir::toNativeSeparators(output):
                                      "正在核对原始 IQ、事件日志和分卷索引。");
            tone(status,copy?"复制与回读中":"核验中","warn");
            launch(args);
        } catch(const std::exception& e) {
            if(failure) failure(QString::fromUtf8(e.what()));
        }
    }
    void finish(bool normal) {
        if(!active) return;
        if(requested=="receive") {received(normal);return;}
        active=false;
        inventory.clear();
        auto result=QJsonDocument::fromJson(child.readAllStandardOutput().trimmed()).object();
        const auto err=QString::fromUtf8(child.readAllStandardError().right(530)).trimmed();
        const bool previewed=requested=="preview";
        auto hex=result[previewed?"inventory":"sha256"].toString();
        const bool valid=normal && !aborted && result["preview"].toBool()==previewed &&
            !result["runs"].toObject().isEmpty() && num(result,"files")>0 &&
            QRegularExpression("^[0-9a-f]{64}$").match(hex).hasMatch() &&
            (previewed || QFileInfo(output+"/handoff.json").isFile());
        success=valid && !previewed;
        if(valid) {
            QStringList report;
            bool complete=true;
            auto list=result.value("runs").toObject();
            for(auto it=list.begin();it!=list.end();++it) {
                auto run=it.value().toObject();
                const bool ok=run["state"]=="completed" && run["released"].toBool() &&
                              (run["direction"]=="tx" || run["full_coverage"].toBool());
                complete &= ok;
                report<<QString("%1   %2   %3   %4   %5").arg(it.key(),run["profile"].toString().toUpper(),
                    run["direction"].toString().toUpper(),run["run_id"].toString(),ok?"完整":"非完整，检查原始状态");
            }
            if(result["mapping_status"]!="not_requested")
                report<<"两路时间关系   "+result["mapping_status"].toString();
            report<<QString("%1 个文件   ·   %2").arg(num(result,"files")).arg(sizeText(num(result,"bytes")));
            if(previewed) {
                inventory=hex;
                report<<"已核验的清单 SHA-256   "+hex;
            } else {
                report<<"handoff.json   SHA-256   "+hex<<QDir::toNativeSeparators(output);
            }
            tone(status,(previewed?QString("清单已核验"):QString("副本校验通过"))+
                 (complete?"":" · 非完整记录"),complete?"ok":"warn");
            notes->setPlainText(report.join('\n'));
        } else {
            tone(status,aborted?"已取消":"未通过","bad");
            notes->setPlainText((aborted?QString("本次操作已取消。"):err.isEmpty()?child.errorString():err)+
                (requested=="copy"?"\n已写出的文件保留在 "+QDir::toNativeSeparators(output):""));
        }
        if(refreshState) refreshState();
    }
public:
    std::function<void()> refreshState;
    std::function<void(const QString&)> failure;
    std::function<QStringList()> recent;
    std::function<Object()> network;
    QString output;
    bool success=false;
    explicit DeliveryPanel(QWidget* parent=nullptr):QWidget(parent) {
        auto body=boxLayout(this,true,0,12);
        executable=QCoreApplication::applicationDirPath()+"/data/toa-data";
#ifdef _WIN32
        executable+=".exe";
#endif
        auto config=boxLayout(settings,true,16,10);
        auto h=row(12);
        h->addWidget(label("原始数据交接","title"));h->addWidget(mode);h->addWidget(joint);
        h->addStretch();h->addWidget(last);h->addWidget(retrieve);config->addLayout(h);
        auto explanation=label("双端记录和终端目录填好后，可从已配置的 SSH 基站取回本轮记录。交接副本仅保存在本机，交付前请核对标识与备注。","muted");
        explanation->setWordWrap(true);config->addWidget(explanation);
        field(config,"",mainPath);field(config,"基站",base);field(config,"终端",terminal);
        field(config,"GNSS",gnss);field(config,"时间关联",link);field(config,"保存至",destination);
        field(config,"外部摘要",receipt,false);body->addWidget(settings);
        auto report=frame();
        auto l=boxLayout(report,true,16,12);
        auto top=row(9);
        top->addWidget(label("清单与校验结果","sub"));top->addStretch();top->addWidget(status);
        l->addLayout(top);
        notes->setReadOnly(true);notes->setMinimumHeight(128);
        notes->setPlaceholderText("预览会核对所有文件。确认需要的原始记录后，再生成副本并单独保存摘要。");
        l->addWidget(notes,1);
        auto actions=row(9);actions->addWidget(reveal);actions->addStretch();actions->addWidget(cancel);
        actions->addWidget(preview);actions->addWidget(write);l->addLayout(actions);
        body->addWidget(report,1);
        connect(mode,&QComboBox::currentIndexChanged,this,[this]{refreshMode();});
        connect(joint,&QCheckBox::toggled,this,[this]{refreshMode();});
        connect(preview,&QPushButton::clicked,this,[this]{start(false);});
        connect(retrieve,&QPushButton::clicked,this,[this]{receive();});
        connect(&child,&QProcess::readyReadStandardOutput,this,[this]{progress();});
        connect(write,&QPushButton::clicked,this,[this]{start(true);});
        connect(reveal,&QPushButton::clicked,this,[this]{if(success) launchFolder(output);});
        connect(last,&QPushButton::clicked,this,[this]{
            if(!recent) return;
            const auto info=recent();
            if(info.size()!=5) return;
            auto set=[](QLineEdit* e,QString s){e->setText(QDir::toNativeSeparators(s));};
            if(value(mode)=="pair") {
                set(mainPath,info[0]);set(base,info[1]);set(terminal,info[2]);
            } else {
                for(auto candidate:{info[2],info[1],info[3]}) {
                    if(!QFileInfo(candidate+"/capture.json").isFile()) continue;
                    try {
                        if(readJson(candidate+"/capture.json")["direction"]==value(mode)) {set(mainPath,candidate);break;}
                    } catch(...) {}
                }
            }
            set(gnss,info[3]);set(link,info[4]);
        });
        connect(cancel,&QPushButton::clicked,this,[this]{stop();});
        connect(&child,&QProcess::errorOccurred,this,[this](QProcess::ProcessError e){
            if(e==QProcess::FailedToStart) finish(false);
        });
        connect(&child,&QProcess::finished,this,[this](int code,QProcess::ExitStatus s){
            finish(code==0 && s==QProcess::NormalExit);
        });
        refreshMode();
    }
    bool busy() const {return active;}
    bool hasTool() const {return QFileInfo(executable).isExecutable();}
    void stop() {if(active) {aborted=true;child.kill();}}
    void enable(bool idle) {
        canUse=idle && !active && hasTool();
        settings->setEnabled(idle && !active);
        retrieve->setEnabled(canUse);
        preview->setEnabled(canUse);write->setEnabled(canUse && !inventory.isEmpty());
        reveal->setEnabled(success && !active);cancel->setEnabled(active && !aborted);
    }
    void fillTrial(const Object& trial) {
        if(active) return;
        const bool both=trial.value("kind")=="pair";
        choose(mode,both?"pair":trial.value("direction").toString());
        joint->setChecked(false);
        auto local=[](const Object& record){return QDir::toNativeSeparators(record.value("folder").toString());};
        mainPath->setText(local(trial));
        base->setText(both?local(trial.value("base").toObject()):QString{});
        terminal->setText(both?local(trial.value("terminal").toObject()):QString{});
        gnss->setText(QDir::toNativeSeparators(trial.value("gnss_folder").toString()));
        link->setText(QDir::toNativeSeparators(trial.value("time_link").toString()));
        receipt->clear();
        refreshMode();reset();
    }
    void exerciseReceive(const QString& pair,const QString& b,const QString& t,const QString& out) {
        choose(mode,"pair");mainPath->setText(pair);terminal->setText(t);destination->setText(out);
        receive(b);
    }
    void exercise(const QString& sample,const QString& out,bool copy) {
        if(!copy) {
            choose(mode,"rx");mainPath->setText(sample);destination->setText(out);
            preview->click();
        } else write->click();
    }
};
} // namespace toa::desktop
