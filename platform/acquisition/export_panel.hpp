#pragma once
#include "desk_widgets.hpp"
#include <QProcess>
#include <QJsonDocument>
#include <QRegularExpression>
#include <QProcessEnvironment>

namespace toa::desktop {
// The converter is an independent, relative-path-only helper. Never run a
// program referenced by metadata or by a path inside a data directory.
class ExportPanel final: public QFrame {
    QProcess process;
    QComboBox *format=select({{"HDF5","hdf5"},{"MATLAB","matlab"},{"SigMF","sigmf"}});
    QLineEdit *destination=line({},"选择保存位置，自动新建导出目录");
    QLabel *status=label("","state"), *detail=label("","muted");
    QPushButton *browse=button("浏览"),*convert=button("导出 IQ","primary"),
                *cancel=button("取消"),*open=button("打开结果");
    QString binary,requestedFormat,runId,reason;
    QByteArray buffer;
    Object result;
    bool active=false,abort=false;
    void read() {
        buffer+=process.readAllStandardOutput();
        for(;;) {
            const auto at=buffer.indexOf('\n');
            if(at<0) break;
            const auto doc=QJsonDocument::fromJson(buffer.left(at).trimmed()).object();
            buffer.remove(0,at+1);
            if(doc["type"]=="progress") {
                const auto stage=doc["stage"].toString();
                tone(status,stage=="checking_input"?"校验原始记录":stage=="writing"?"正在写出":"回读校验中","warn");
            } else if(doc["type"]=="converted") result=doc;
            else if(doc["type"]=="error") reason=doc["error"].toString();
            else reason="转换消息格式错误";
        }
    }
    void finish(bool normal) {
        if(!active) return;
        read();
        const auto diagnostic=QString::fromUtf8(process.readAllStandardError().right(320)).simplified();
        const bool valid=normal && !abort && reason.isEmpty() && result["type"]=="converted" &&
            result["format"]==requestedFormat && result["run_id"]==runId &&
            result["checked_against_all_volume_hashes"].toBool() &&
            QFileInfo(output+"/index.json").isFile();
        active=false; success=valid;
        if(valid) {
            const bool complete=result["full_coverage"].toBool() && result["state"]=="completed";
            tone(status,complete?"回读校验通过":"回读通过 · 非完整试次",complete?"ok":"warn");
            detail->setText(engineering(result["samples"].toDouble(),0)+" 个样本   ·   "+QDir::toNativeSeparators(output));
        } else {
            tone(status,abort?"已取消":"导出失败",abort?"warn":"bad");
            if(abort) reason="如有未完成文件，已保留。再次导出会新建目录。";
            else if(reason.isEmpty()) reason=diagnostic.isEmpty()?process.errorString():diagnostic;
            detail->setText(reason.left(360));
        }
        detail->setToolTip(detail->text());
        if(refreshState) refreshState();
    }
public:
    std::function<void()> refreshState;
    std::function<void(const QString&)> failure;
    std::function<QString()> current;
    QString output;
    bool success=false;
    explicit ExportPanel(QWidget *parent=nullptr):QFrame(parent) {
        setObjectName("panel");
        auto layout=boxLayout(this,true,14,9);
        auto top=row(9);top->addWidget(label("接收数据导出","sub"));top->addStretch();top->addWidget(status);
        layout->addLayout(top);
        auto config=row(8);
        config->addWidget(format);config->addWidget(destination,1);config->addWidget(browse);
        config->addWidget(open);config->addWidget(cancel);config->addWidget(convert);
        layout->addLayout(config);detail->setWordWrap(true);detail->setTextFormat(Qt::PlainText);
        layout->addWidget(detail);
        binary=QCoreApplication::applicationDirPath()+"/data/toa-data";
#ifdef _WIN32
        binary+=".exe";
#endif
        tone(status,hasTool()?"就绪":"未安装转换组件");
        detail->setText(hasTool()?"使用上方选择的接收试次，保留缺口。完成后按原始分卷摘要逐一核对。":
                        "完整套件含 bin/data 组件。源码版也可运行 data/convert.py。");
        connect(browse,&QPushButton::clicked,this,[this]{
            const auto path=QFileDialog::getExistingDirectory(this,"选择导出位置",destination->text());
            if(!path.isEmpty()) destination->setText(QDir::toNativeSeparators(path));
        });
        connect(open,&QPushButton::clicked,this,[this]{if(success) launchFolder(output);});
        connect(convert,&QPushButton::clicked,this,[this]{start();});
        connect(cancel,&QPushButton::clicked,this,[this]{
            if(active && QMessageBox::question(this,"取消导出","停止当前导出并保留未完成文件？",
               QMessageBox::Yes|QMessageBox::Cancel,QMessageBox::Cancel)==QMessageBox::Yes) stop();
        });
        connect(&process,&QProcess::readyReadStandardOutput,this,[this]{read();});
        connect(&process,&QProcess::errorOccurred,this,[this](QProcess::ProcessError e){
            if(e==QProcess::FailedToStart) finish(false);
        });
        connect(&process,&QProcess::finished,this,[this](int code,QProcess::ExitStatus state){
            finish(!code && state==QProcess::NormalExit);
        });
    }
    bool hasTool() const {return QFileInfo(binary).isExecutable();}
    bool busy() const {return active;}
    void enable(bool idle) {
        const bool available=idle && !active && hasTool();
        for(auto w:{convert,browse}) w->setEnabled(available);
        destination->setEnabled(available);format->setEnabled(available);
        cancel->setEnabled(active && !abort);open->setEnabled(!active && success);
    }
    void stop() {
        if(!active) return;
        abort=true;
        process.kill(); // converter only. All writes are confined to a new directory.
    }
    void exercise(const QString& parent) {
        destination->setText(parent);choose(format,"hdf5");convert->click();
    }
    void start() {
        if(active || !convert->isEnabled() || !current) return;
        try {
            const auto input=current();
            const auto dest=QDir::fromNativeSeparators(destination->text().trimmed());
            require(hasTool() && QFileInfo(input+"/capture.json").isFile() && QDir::isAbsolutePath(input) &&
                    !input.startsWith("//"),"请选择本机接收试次目录");
            require(QDir::isAbsolutePath(dest) && !dest.startsWith("//") &&
                    QFileInfo(dest).isDir(),"请选择已有的本机导出位置");
            const auto meta=readJson(input+"/capture.json");
            require(meta["direction"]=="rx","仅接收试次含有原始 IQ");
            runId=meta["run_id"].toString();
            require(QRegularExpression("^[a-f0-9]{32}$").match(runId).hasMatch(),"试次号格式错误");
            requestedFormat=value(format);
            output=QDir(dest).absoluteFilePath(runId.left(12)+"-"+requestedFormat+"-"+newId().left(8));
            require(!QFileInfo::exists(output),"导出目录已存在");
            buffer.clear();reason.clear();result={};abort=false;active=true;success=false;
            detail->setText(QDir::toNativeSeparators(output));tone(status,"准备导出","warn");
            if(refreshState) refreshState();
            QProcessEnvironment env=QProcessEnvironment::systemEnvironment();
            for(const auto& key:{"PYTHONHOME","PYTHONPATH","PYTHONSTARTUP"}) env.remove(key);
            process.setProcessEnvironment(env);
            process.start(binary,{"convert",input,requestedFormat,output,"--events"},QIODevice::ReadOnly);
        } catch (const std::exception& e) {
            if(failure) failure(QString::fromUtf8(e.what()));
        }
    }
};
} // namespace toa::desktop
