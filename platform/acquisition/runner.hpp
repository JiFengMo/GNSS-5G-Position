#pragma once
#include "link.hpp"
#include <QCoreApplication>
#include <QFileInfo>
#include <QJsonDocument>
#include <QTimer>

namespace toa::desktop {
// One worker per recording. A slow GUI can neither block the USB thread
// nor silently keep a remote transmitter alive. These children implement
// their own watchdogs and write the authoritative trial logs.
inline QString executable(const QString& name) {
    auto path=QCoreApplication::applicationDirPath()+"/"+name;
#ifdef _WIN32
    path+=".exe";
#endif
    require(QFileInfo(path).isExecutable(),"未找到程序 "+path);
    return path;
}
struct Action {
    QString program;
    QStringList arguments;
    QString link;
    Object job;
    Options local;
    bool pair=false;
    bool physical=false;
    QString detail;
};
class Runner final: public QObject {
    QProcess child;
    QTimer timer;
    QFile mirror;
    QByteArray buffered,errors;
    Object summary;
    QString problem;
    bool active=false,aborting=false,finishing=false;
    void consume() {
        buffered+=child.readAllStandardOutput();
        errors+=child.readAllStandardError();
        if(errors.size()>8192) errors=errors.right(8192);
        for(;;) {
            const auto pos=buffered.indexOf('\n');
            if(pos<0) break;
            auto data=buffered.left(pos).trimmed(); buffered.remove(0,pos+1);
            if(data.isEmpty()) continue;
            if(mirror.isOpen()) {
                data.append('\n');
                if(mirror.write(data)!=data.size() || !mirror.flush()) {
                    problem="控制日志写入失败"; mirror.close(); stop();
                }
            }
            if(!data.startsWith('{')) continue;
            const auto doc=QJsonDocument::fromJson(data);
            if(!doc.isObject()) { problem="控制消息格式异常"; stop(); continue; }
            auto row=doc.object();
            const auto type=row["type"].toString();
            if(type=="error") problem=row["error"].toString();
            if(type==(paired?"pair_result":"result")) summary=row;
            if(onRecord) onRecord(row);
        }
        if(buffered.size()>4*1024*1024) {
            buffered.clear(); problem="控制消息超过长度限制"; stop();
        }
    }
    void complete(int code,bool normal) {
        if(!active || finishing) return;
        finishing=true;
        timer.stop();
        consume();
        mirror.close();
        const auto error=summary["error"].toString();
        if(!error.isEmpty()) problem=error;
        if(!normal && problem.isEmpty()) problem="进程异常退出 0x"+QString::number(quint32(code),16);
        if(summary.isEmpty() && problem.isEmpty()) problem="未收到采集结束记录";
        if(!summary.isEmpty() && !summary["released"].toBool()) {
            problem=QString("未确认设备释放，请核查两端。%1").arg(problem);
        }
        if(summary["link_id"].toString()!=linkId && problem.isEmpty()) problem="试次编号不匹配";
        if((code || summary["state"]=="failed") && problem.isEmpty()) problem="采集失败，请检查运行日志";
        const auto diagnostic=QString::fromUtf8(errors.right(400)).simplified();
        if(!problem.isEmpty() && !diagnostic.isEmpty()) problem+="  "+diagnostic;
        active=false; aborting=false; finishing=false;
        if(onEnd) onEnd(summary,problem);
    }
public:
    Publish onRecord;
    std::function<void(const Object&,const QString&)> onEnd;
    QString linkId,folder;
    bool paired=false;
    explicit Runner(QObject* parent):QObject(parent) {
        timer.setTimerType(Qt::PreciseTimer);
        timer.setInterval(180);
        connect(&timer,&QTimer::timeout,this,[this]{ if(!aborting) send({{"op","ping"}}); });
        connect(&child,&QProcess::readyReadStandardOutput,this,[this]{consume();});
        connect(&child,&QProcess::readyReadStandardError,this,[this]{consume();});
        connect(&child,&QProcess::started,this,[this]{
            if(aborting) send({{"op","stop"}});
            else { send({{"op","ping"}}); timer.start(); }
        });
        connect(&child,&QProcess::finished,this,[this](int code,QProcess::ExitStatus status){
            complete(code,status==QProcess::NormalExit);
        });
        connect(&child,&QProcess::errorOccurred,this,[this](QProcess::ProcessError err){
            if(err==QProcess::FailedToStart) {
                problem="启动失败  "+child.errorString(); complete(-1,false);
            } else if(err==QProcess::WriteError && active && !aborting && summary.isEmpty()) {
                timer.stop(); child.closeWriteChannel();
            }
        });
    }
    bool busy() const { return active; }
    bool stopping() const { return aborting; }
    void start(Action action,const QString& parent) {
        require(!active && child.state()==QProcess::NotRunning,"此路正在工作");
        paired=action.pair; linkId=action.link;
        folder=QDir(parent).absoluteFilePath(".control/"+linkId);
        require(!QFileInfo::exists(folder) && QDir().mkpath(folder),"无法创建本机操作目录");
        if(paired) {
            const auto path=folder+"/job.json";
            saveNew(path,action.job);
            action.arguments=QStringList{"--job",path,"--control"};
            if(action.physical) action.arguments<<"--arm";
        }
        saveNew(folder+"/request.json",{{"schema","toa-lab-request/v1"},
            {"started_utc",nowUtc()},{"link_id",linkId},{"paired",paired},
            {"program",QFileInfo(action.program).fileName()},
            {"physical",action.physical},{"arguments",QJsonArray::fromStringList(action.arguments)}});
        mirror.setFileName(folder+"/console.jsonl");
        require(mirror.open(QIODevice::WriteOnly|QIODevice::NewOnly),"无法写入控制日志");
        buffered.clear(); errors.clear(); summary={}; problem.clear();
        child.setStandardErrorFile(folder+"/native.log",QIODevice::WriteOnly|QIODevice::NewOnly);
        active=true; aborting=false;
        child.start(action.program,action.arguments,QIODevice::ReadWrite);
    }
    void send(Object cmd,const QString& side={}) {
        if(!active || child.state()!=QProcess::Running || !summary.isEmpty()) return;
        if(paired && !side.isEmpty()) cmd.insert("side",side);
        if(child.bytesToWrite()>8192) {
            problem="控制通道阻塞，已关闭心跳"; timer.stop(); child.closeWriteChannel(); return;
        }
        child.write(compact(cmd)+'\n');
    }
    void stop() {
        if(!active || aborting) return;
        aborting=true;
        timer.stop();
        send({{"op","stop"}});
    }
};
} // namespace toa::desktop
