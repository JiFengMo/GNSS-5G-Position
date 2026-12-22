#include "engine.hpp"
#include "catalog.hpp"
#include "tx.hpp"
#include "drivers/waveform.hpp"
#include <QCoreApplication>
#include <QDir>
#include <QFileInfo>
#include <QJsonArray>
#include <QCommandLineParser>
#include <QThread>
#include <atomic>
#include <cmath>
#include <csignal>
#include <cstdio>
#include <thread>
#include "input.hpp"

using namespace toa;
namespace {
std::mutex outputLock;
std::atomic<bool> outputLost{false};
void emitLine(const Object& item) {
    const QByteArray line=compact(item)+'\n';
    std::lock_guard<std::mutex> guard(outputLock);
    if(std::fwrite(line.data(),1,size_t(line.size()),stdout)!=size_t(line.size()) ||
        std::fflush(stdout)) outputLost.store(true);
}
void processInput(Controls& commands,QByteArray& buffer) {
    if(!controlBytes(buffer) || buffer.size()>8192) { commands.stop(true); return; }
    for(;;) {
        auto n=buffer.indexOf('\n');
        if(n<0) break;
        auto line=buffer.left(n).trimmed(); buffer.remove(0,n+1);
        if(line.isEmpty()) continue;
        try { commands.submit(json(line)); }
        catch(const std::exception& e) { emitLine({{"type","rejected"},{"error",QString::fromUtf8(e.what())}}); }
    }
}
int capture(const Options& o,bool control) {
    require(control || !(o.heartbeatMs || o.hold),"--control required for heartbeat or hold");
    Controls commands;
    commands.configure(o.heartbeatMs);
    std::atomic<bool> done{false};
    std::exception_ptr error;
    Object result;
    std::thread engine([&](){
        try { result=run(o,commands,emitLine); }
        catch(...) { error=std::current_exception(); }
        done.store(true);
    });
    QByteArray buffer;
    while(!done.load()) {
        if(interrupted) commands.stop();
        if(outputLost.load()) commands.stop(true);
        if(control && !commands.stopping()) processInput(commands,buffer);
        QThread::msleep(4);
    }
    engine.join();
    if(error) std::rethrow_exception(error);
    emitLine(result);
    return result["state"]=="failed"?2:0;
}
void options(QCommandLineParser& p) {
    p.setApplicationDescription("ToA Lab | IQ capture and event log. Default source: simulation.\n"
        "Use --control for newline-delimited JSON on stdin, e.g. {\"op\":\"stop\"}.");
    p.addHelpOption(); p.addVersionOption();
    p.addPositionalArgument("action","profiles, check, run, verify, catalog, reference, devices, driver");
    p.addPositionalArgument("record","run directory for verify or data root for catalog","[record]");
    auto opt=[&](QString k,QString help,QString defaultValue={}) {
        p.addOption(QCommandLineOption(k,help,"value",defaultValue));
    };
    opt("profile","Template ID","prs20");
    opt("role","terminal or base","terminal");
    opt("source","sim, file, uhd, oai","sim");
    opt("out","Local root","captures");
    opt("project","Project name","lab");
    opt("point","Point name","p01");
    opt("run-id","Unique 32-hex-digit ID");
    opt("link-id","Experiment group, 32 hex digits");
    opt("session","Experiment notes");
    opt("distance-m","Optional measured distance, metres","-1");
    opt("clock","common or separate reference","common");
    opt("serial","Explicit B210 serial for hardware");
    opt("duration","Seconds, zero until stop or end of file on RX","2");
    opt("max-tx-s","Authorized site limit for this TX, integer seconds (1..86400)","30");
    opt("mode","manual, tune, track","manual");
    opt("gain","Initial gain in dB","20");
    opt("volume-mib","Maximum MiB per IQ file","2048");
    opt("queue","Number of 65536-sample buffers","128");
    opt("usb-frames","Outstanding WinUSB requests for aligned RX (64, 128, 256 or 512)",
        QString::number(Options::rawFrameDefault));
    opt("input","Local sc16 input file");
    opt("oai-config","Verified OAI cycle waveform.json");
    opt("sim-oai","Verified digital downlink on simulated receiver only");
    opt("sim-delay-samples","Fixed simulated OAI path delay in ADC samples","-1");
    opt("drop-at","Synthetic discontinuity at time sample","-1");
    opt("drop-samples","Synthetic gap size in samples","0");
    opt("heartbeat-ms","Stop on controller timeout, 0 to disable","0");
    p.addOption({"fast","Accelerate offline input"});
    p.addOption({"buffered","Stage short RX in memory until the stream ends (max 512 MiB)"});
    p.addOption({"continuous","Use continuous RX even on short runs, still stop at the specified duration"});
    p.addOption({"winusb-raw","Use the optional aligned Windows B210 transport for local 5G RX"});
    p.addOption({"active-rx","Poll the writer queue for low latency (uses up to one additional logical CPU)"});
    p.addOption({"arm","Explicitly permit requested hardware operation"});
    p.addOption({"control","Read JSON commands from stdin, abort on disconnect"});
    p.addOption({"hold","Wait for a start command after configuration"});
}
Options parse(const QCommandLineParser& p) {
    Options o;
    auto integerOption=[&](QString name) {
        bool ok=false; qint64 n=p.value(name).toLongLong(&ok);
        require(ok,"invalid option "+name); return n;
    };
    auto number=[&](QString name) {
        bool ok=false; auto v=p.value(name).toDouble(&ok);
        require(ok && std::isfinite(v),"invalid option "+name); return v;
    };
    for(auto k:p.optionNames()) require(p.values(k).size()<=1,"duplicate option "+k);
    o.p=profile(p.value("profile")); o.role=p.value("role"); o.source=p.value("source");
    o.root=p.value("out"); o.project=p.value("project"); o.point=p.value("point");
    o.runId=p.isSet("run-id")?p.value("run-id"):newId();
    o.linkId=p.isSet("link-id")?p.value("link-id"):o.runId;
    o.clock=p.value("clock"); o.serial=p.value("serial"); o.session=p.value("session");
    o.mode=p.value("mode"); o.gain=number("gain"); o.seconds=number("duration");
    o.maxTxSeconds=integerOption("max-tx-s");
    o.distance=number("distance-m");
    o.input=p.value("input"); o.oaiConfig=p.value("oai-config");
    o.digitalWave=p.value("sim-oai"); o.digitalDelay=integerOption("sim-delay-samples");
    o.paced=!p.isSet("fast"); o.hold=p.isSet("hold"); o.arm=p.isSet("arm");
    o.buffered=p.isSet("buffered");
    o.activeWait=p.isSet("active-rx");
    o.usbRaw=p.isSet("winusb-raw");
    require(!p.isSet("usb-frames") || o.usbRaw,"--usb-frames requires --winusb-raw");
    if(o.usbRaw) o.usbFrames=integerOption("usb-frames");
    o.continuous=p.isSet("continuous");
    o.dropAt=integerOption("drop-at"); o.dropSamples=integerOption("drop-samples");
    const auto mib=integerOption("volume-mib"),queue=integerOption("queue"),ms=integerOption("heartbeat-ms");
    require(mib>=1 && mib<=1024*1024 && queue>=4 && queue<=1024 && ms>=0 && ms<=15000,
            "volume, queue or heartbeat out of range");
    o.volumeBytes=mib*1024*1024; o.queueBlocks=int(queue); o.heartbeatMs=int(ms);
    o.validate();
    return o;
}
} // namespace
int main(int argc,char** argv) {
    QCoreApplication app(argc,argv);
    QCoreApplication::setApplicationName("toa-capture");
    QCoreApplication::setApplicationVersion(TOA_VERSION);
    std::signal(SIGINT,onInterrupt);
    std::signal(SIGTERM,onInterrupt);
#ifndef _WIN32
    std::signal(SIGPIPE,SIG_IGN);
#endif
    QCommandLineParser parser;
    options(parser);
    try {
        require(parser.parse(app.arguments()),"invalid arguments, see --help");
        if(parser.isSet("help")) parser.showHelp();
        if(parser.isSet("version")) parser.showVersion();
        const auto args=parser.positionalArguments();
        require(!args.isEmpty() && args.size()==((args[0]=="verify" || args[0]=="catalog")?2:1),"expected action, see --help");
        const auto& action=args[0];
        if(action=="profiles") {
            QJsonArray list;
            for(const auto& p:profiles()) list.append(p.describe());
            emitLine({{"type","profiles"},{"profiles",list}});
        } else if(action=="reference") {
            const auto p=profile(parser.value("profile"));
            const auto x=p.kind==Kind::Srs?srsBurst(p):testPeriod(p);
            emitLine({{"type","reference"},{"samples",int(x.size())},{"sha256",waveHash(x)}});
        } else if(action=="devices") {
            for(const auto& key:parser.optionNames())
                require((key=="source" || key=="arm") && parser.values(key).size()<=1,
                        "devices only accepts --source and --arm");
            if(parser.value("source")=="sim" && !parser.isSet("arm")) {
                QJsonArray list;
                for(const auto& id:{"SIM5G","SIMGNSS","SIMBASE"})
                    list.append(Object{{"serial",id},{"product","Simulation"},{"b210_identified",false}});
                emitLine({{"type","devices"},{"source","sim"},{"physical",false},{"devices",list},
                          {"stream_started",false}});
            } else {
                require(parser.value("source")=="uhd" && parser.isSet("arm"),
                        "USB discovery requires --source uhd --arm");
#ifdef TOA_UHD
                emitLine(findRadios());
#else
                throw std::runtime_error("UHD disabled at build time");
#endif
            }
        } else if(action=="driver") {
#ifdef TOA_UHD
            const bool raw=parser.isSet("winusb-raw");
            emitLine({{"type","driver"},{"uhd",runtimeVersion(raw)},{"usb",usbInfo(raw)},{"device_opened",false}});
#else
            throw std::runtime_error("UHD disabled at build time");
#endif
        } else if(action=="catalog") {
            require(parser.optionNames().isEmpty(),"catalog takes a local folder only");
            listTrials(args[1],emitLine);
            if(outputLost.load()) return 2;
        } else if(action=="verify") {
            const auto dir=args[1];
            emitLine(readJson(dir+"/plan.json")["direction"]=="tx"?verifyTx(dir):verifyRecording(dir));
        } else if(action=="check" || action=="run") {
            const auto o=parse(parser);
            if(action=="run") return capture(o,parser.isSet("control"));
            auto plan=o.describe(); plan.insert("type","checked");
            if(!o.oaiConfig.isEmpty()) {
                const auto wave=checkWave(o.p,o.oaiConfig,o.physical());
                plan.insert("waveform_sha256",wave["wave_sha256"]);
            }
            if(!o.digitalWave.isEmpty())
                plan.insert("digital_waveform_sha256",checkWave(o.p,o.digitalWave,false)["wave_sha256"]);
            plan.insert("folder",o.folder());
            plan.insert("iq_bytes",QString::number(o.tx()?0:o.samples()*4));
            plan.insert("bytes_required",QString::number(o.estimatedBytes()));
            plan.insert("device_opened",false); emitLine(plan);
        } else throw std::runtime_error("unknown action, see --help");
        return 0;
    } catch(const std::exception& e) {
        emitLine({{"type","error"},{"error",QString::fromUtf8(e.what())}}); return 2;
    }
}
