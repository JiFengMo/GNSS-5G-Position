#include "link.hpp"
#include <QCoreApplication>
#include <QFileInfo>
#include <QRegularExpression>
#include <QStandardPaths>
#include <QDate>
#include <cmath>
namespace toa {
namespace {
QString quote(QString value) {
    static const QRegularExpression plain("^[a-zA-Z0-9_@%+=:,./-]+$");
    require(!value.contains('\n') && !value.contains('\r') && !value.contains(QChar::Null),
            "invalid remote argument");
    if(plain.match(value).hasMatch()) return value;
    return "'"+value.replace("'","'\"'\"'")+"'";
}
void ssh(Endpoint& ep,const Object& cfg) {
    const QString host=cfg["host"].toString(),binary=cfg["executable"].toString();
    static const QRegularExpression token("^[a-zA-Z0-9_][a-zA-Z0-9_.@-]*$");
    require(token.match(host).hasMatch() && binary.startsWith('/') && !binary.contains("/../"),
            "use SSH alias or user@host and an absolute executable path");
    QStringList remote={binary};
    const auto timeout=cfg.contains("max_process_s")?integer(cfg,"max_process_s"):
        std::max<qint64>(80,qint64(std::ceil(ep.opts.seconds))+60);
    require(timeout>=8 && timeout>ep.opts.seconds && timeout<=86520,"invalid remote timeout");
    remote.prepend(QString::number(timeout)+"s");
    remote.prepend("--kill-after=1s");
    remote.prepend("--signal=INT");
    remote.prepend("/usr/bin/timeout");
    remote.append(ep.args);
    for(auto& word:remote) word=quote(word);
#ifdef _WIN32
    ep.program=QDir(qEnvironmentVariable("SystemRoot")).filePath("System32/OpenSSH/ssh.exe");
#else
    ep.program="/usr/bin/ssh";
#endif
    require(QFileInfo(ep.program).isExecutable(),"OpenSSH client not found");
    QStringList prefix;
    if(cfg["no_config"].toBool()) prefix<<"-F"<<"none";
    prefix<<"-T";
    if(cfg.contains("bind_address")) {
        const auto bind=cfg["bind_address"].toString();
        require(token.match(bind).hasMatch(),"invalid bind address");
        prefix<<"-b"<<bind;
    }
    const auto key=cfg["identity_file"].toString();
    if(!key.isEmpty()) {
        require(QFileInfo(key).isFile() && QFileInfo(key).isAbsolute(),"missing SSH identity");
        prefix<<"-i"<<QDir::toNativeSeparators(key);
    }
    prefix<<"-oBatchMode=yes";
    if(!key.isEmpty()) prefix<<"-oIdentitiesOnly=yes"<<"-oIdentityAgent=none";
    prefix<<"-oPreferredAuthentications=publickey"<<"-oStrictHostKeyChecking=yes";
    if(cfg["ed25519_only"].toBool()) prefix<<"-oHostKeyAlgorithms=ssh-ed25519";
    prefix<<"-oUpdateHostKeys=no"<<"-oClearAllForwardings=yes"<<"-oConnectTimeout=6"
          <<"-oConnectionAttempts=1"<<"-oServerAliveInterval=3"<<"-oServerAliveCountMax=2";
    ep.args=prefix<<host<<remote.join(' ');
}
Endpoint endpoint(const Object& job,const QString& role,const Profile& p, bool physical,
                  bool remote,const QString& link,double duration) {
    const auto cfg=job[role].toObject();
    Endpoint e;
    auto& o=e.opts;
    e.role=role; o.p=p; o.role=role; o.arm=physical;
    o.source=physical?(o.tx() && p.downlink()?"oai":"uhd"):"sim";
    o.clock=job.value("clock_mode").toString("common");
    o.serial=cfg["serial"].toString(); o.root=cfg["out"].toString();
    o.gain=cfg.value("gain_db").toDouble(-1);
    o.mode=cfg.value("mode").toString("manual");
    o.project=job.value("project").toString(); o.point=job.value("point").toString();
    o.distance=job.value("distance_m").toDouble(-1); o.session=job.value("session").toString();
    o.runId=cfg.value("run_id").toString(newId()); o.linkId=link;
    o.hold=true; o.heartbeatMs=1500;
    o.seconds=duration+(o.tx()?0:.55);
    if(o.tx() && job.contains("max_tx_s")) o.maxTxSeconds=integer(job,"max_tx_s");
    const qint64 volume=job.contains("volume_mib")?integer(job,"volume_mib"):1024;
    require(volume>0 && volume<=1048576,"invalid volume size");
    o.volumeBytes=volume*1024*1024;
    o.buffered=cfg.value("buffered").toBool(false);
    o.activeWait=cfg.value("active_rx").toBool(false);
    o.usbRaw=cfg.value("winusb_raw").toBool(false);
    if(o.usbRaw) o.usbFrames=Options::rawFrameDefault;
    if(cfg.contains("usb_frames")) {
        require(o.usbRaw,"usb_frames requires winusb_raw");
        o.usbFrames=integer(cfg,"usb_frames");
    }
    o.continuous=cfg.value("continuous").toBool(false);
    if(o.tx() && p.downlink()) o.oaiConfig=cfg["oai_config"].toString();
    if(job.contains("digital_delay_samples")) {
        const auto manifest=job["base"].toObject()["oai_config"].toString();
        require(!physical && !job.contains("remote") && p.downlink() && !manifest.isEmpty(),
                "digital channel needs a local simulated DL pair with OAI input");
        if(!o.tx()) {
            o.digitalWave=manifest;
            o.digitalDelay=integer(job,"digital_delay_samples");
        }
    }
    o.validate(remote);
    if(remote) {
        require(o.root.startsWith('/') && (o.oaiConfig.isEmpty() || o.oaiConfig.startsWith('/')),
                "absolute remote paths required");
    }
    e.program=QCoreApplication::applicationDirPath()+"/toa-capture";
#ifdef _WIN32
    e.program+=".exe";
#endif
    e.args=QStringList{"run","--profile",p.id,"--role",o.role,"--source",o.source,
        "--clock",o.clock,"--out",o.root,"--project",o.project,"--point",o.point,
        "--gain",QString::number(o.gain,'f',2),"--duration",QString::number(o.seconds,'f',6),
        "--mode",o.mode,"--link-id",o.linkId,"--run-id",o.runId,"--hold","--control",
        "--heartbeat-ms",QString::number(o.heartbeatMs),"--volume-mib",QString::number(volume)};
    if(o.distance>=0) e.args<<"--distance-m"<<QString::number(o.distance,'g',16);
    if(o.tx() && o.maxTxSeconds!=30) e.args<<"--max-tx-s"<<QString::number(o.maxTxSeconds);
    if(!o.session.isEmpty()) e.args<<"--session"<<o.session;
    if(!o.oaiConfig.isEmpty()) e.args<<"--oai-config"<<o.oaiConfig;
    if(!o.digitalWave.isEmpty()) e.args<<"--sim-oai"<<o.digitalWave<<"--sim-delay-samples"<<QString::number(o.digitalDelay);
    if(o.buffered) e.args<<"--buffered";
    if(o.activeWait) e.args<<"--active-rx";
    if(o.usbRaw) e.args<<"--winusb-raw"<<"--usb-frames"<<QString::number(o.usbFrames);
    if(o.continuous) e.args<<"--continuous";
    if(physical) e.args<<"--serial"<<o.serial<<"--arm";
    if(remote) ssh(e,job["remote"].toObject());
    return e;
}
}
Object Endpoint::describe() const {
    return {{"program",program},{"args",QJsonArray::fromStringList(args)},{"role",role},{"tx",opts.tx()}};
}
PairPlan::PairPlan(const Object& job,bool armed) {
    require(job["schema"]=="toa-lab-pair/v1" && job["physical"].isBool(),"missing pair schema or source");
    physical=job["physical"].toBool();
    remote=job.contains("remote");
    require(physical==armed && (!physical || remote),"use explicit physical flag, SSH and --arm together");
    p=profile(job["profile"].toString());
    require(!p.gnss(),"pair mode is for 5G only");
    duration=job["duration_s"].toDouble(-1.);
    require(std::isfinite(duration) && duration>=.02 && duration<=86400 &&
        std::abs(std::round(duration*50)-duration*50)<1e-8,"pair duration must be a multiple of 20 ms, up to 86400 s");
    link=job.value("link_id").toString(newId());
    base=endpoint(job,"base",p,physical,remote,link,duration);
    terminal=endpoint(job,"terminal",p,physical,false,link,duration);
    require(base.opts.runId!=terminal.opts.runId,"use distinct trial IDs");
    const auto& o=terminal.opts;
    folder=QDir(o.root).absoluteFilePath(QStringList{o.project,QDate::currentDate().toString(Qt::ISODate),
                                    o.point,p.id,"pair-"+link}.join('/'));
}
Object PairPlan::describe() const {
    return {{"type","pair_plan"},{"schema","toa-lab-pair-plan/v1"},{"link_id",link},{"folder",folder},
            {"physical",physical},{"remote",remote},{"device_opened",false},
            {"base",base.describe()},{"terminal",terminal.describe()}};
}
void Peer::launch(const QString& dir) {
    process.setStandardErrorFile(dir+"/"+node.role+".stderr.log",QIODevice::NewOnly|QIODevice::WriteOnly);
    process.start(node.program,node.args,QIODevice::ReadWrite);
    require(process.waitForStarted(5000),"cannot start "+node.role+": "+process.errorString());
    pid=process.processId();
    started=true;
}
void Peer::send(const Object& command) {
    if(exited || !started || !result.isEmpty()) return;
    auto bytes=compact(command)+'\n';
    require(process.bytesToWrite()<32768 && process.write(bytes)==bytes.size(),"lost control of "+node.role);
    if(process.bytesToWrite()>0) process.waitForBytesWritten(20);
}
void Peer::accept(const Object& item) {
    const auto type=item["type"].toString();
    const auto& o=node.opts;
    if(type=="opening") {
        require(item["source"]==o.source && item["run_id"]==o.runId && item["link_id"]==o.linkId &&
            item["direction"]==(o.tx()?"tx":"rx"),"unexpected run details");
        directory=item["folder"].toString();
    }
    if(type=="pps" && item["labelled"].toBool() && std::abs(integer(item,"label_error_ticks"))<=1) ++edges;
    if(type=="ready") {
        require(!directory.isEmpty(),"missing trial evidence");
        auto actual=item["readback"].toObject();
        require(std::abs(actual["actual_rate_hz"].toDouble()-o.p.rate)<.5 &&
                std::abs(actual["master_clock_hz"].toDouble()-o.p.master)<.5 &&
                std::abs(actual.value("gain_db").toDouble(-1)-o.gain)<.02,"unexpected rate or gain");
        if(o.physical()) require(edges>=3 && actual["ref_locked"].toBool() && actual["lo_locked"].toBool() &&
                actual["clock_source"]=="external" && actual["time_source"]=="external" &&
                actual["serial"]==o.serial && actual["antenna"]==o.p.antenna &&
                std::abs(actual["center_hz"].toDouble()-(o.tx()?o.p.center:o.p.rxCenter))<1. &&
                std::abs(actual["bandwidth_hz"].toDouble()-o.p.bandwidth)<1.,"radio readback mismatch");
        ready=item;
    } else if(type=="stamp") lastStamp=item;
    else if(type=="receiving") first=item;
    else if(type=="primed") primed=item;
    else if(type=="gap") primed.insert("continuous",false);
    else if(type=="tx_drained") {
        require(o.tx() && !drained && integer(item,"accepted")==integer(item,"acknowledged"),
                "invalid final TX acknowledgement");
        drained=true;
    }
    else if(type=="released") closed=item["closed"].toBool();
    else if(type=="result") result=item;
    else if(type=="error") throw std::runtime_error(item["error"].toString().toStdString());
}
void Peer::poll(const Publish& pub) {
    if(!started || exited) return;
    process.waitForReadyRead(1);
    buffer+=process.readAllStandardOutput();
    if(process.state()==QProcess::NotRunning) {
        buffer+=process.readAllStandardOutput();
        exited=true;
    }
    while(true) {
        const auto n=buffer.indexOf('\n');
        if(n<0) break;
        auto line=buffer.left(n).trimmed(); buffer.remove(0,n+1);
        if(line.isEmpty()) continue;
        if(!line.startsWith('{')) {
            pub({{"side",node.role},{"type","driver_message"},{"text",QString::fromUtf8(line.left(512))}});
            continue;
        }
        auto item=json(line); item.insert("side",node.role);
        pub(item); accept(item);
    }
    require(buffer.size()<1024*1024,"oversized controller message");
    if(exited) {
        const bool normal=process.exitStatus()==QProcess::NormalExit;
        const auto code=process.exitCode();
        const QString hex=QString::number(quint32(code),16).rightJustified(8,'0');
        pub({{"type","peer_exit"},{"side",node.role},{"pid",QString::number(pid)},
             {"normal",normal},{"exit_code",code},{"exit_hex",hex},
             {"released",closed},{"tx_drained",drained},{"got_result",!result.isEmpty()}});
        require(normal && code==0 && closed && !result.isEmpty() && result["state"]!="failed",
            node.role+" exit not verified (0x"+hex+"): "+result["error"].toString());
    }
}
void Peer::shutdown(const Publish& pub) {
    if(!started || exited) return;
    try { send({{"op","stop"}}); } catch(...) {}
    const auto end=monoNs()+4'000'000'000LL;
    while(!exited && monoNs()<end) { try { poll(pub); } catch(...) {} }
    if(!exited) {
        process.kill();
        process.waitForFinished(2000);
        try { poll(pub); } catch(...) {}
    }
}
} // namespace toa
