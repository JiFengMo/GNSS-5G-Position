#include "input.hpp"
#include "link.hpp"
#include <QCommandLineParser>
#include <QCoreApplication>
#include <QFileInfo>
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <functional>
#include <optional>
#include "common/clock.hpp"

using namespace toa;
namespace {
void output(const Object& o) {
    const auto s=compact(o)+'\n';
    if(std::fwrite(s.data(),1,size_t(s.size()),stdout)!=size_t(s.size()) || std::fflush(stdout))
        interrupted=1;
}
struct Stopped {};
class Pair {
    const PairPlan& plan;
    Peer base,terminal;
    Peer &tx,&rx;
    bool control,starting=true;
    QFile events;
    QByteArray input;
    Publish publish;
    qint64 lastPing=0,controllerAt=0,txTick=0,rxTick=0;
    int fs;
    std::optional<qint64> offset;
    QJsonArray witnesses;
    void report(Object o) {
        o.insert("host_ns",QString::number(monoNs()));
        o.insert("utc",nowUtc());
        writeLine(events,compact(o)); require(events.flush(),"pair event log write failed");
        output(o);
    }
    void readControl() {
        if(!control) return;
        require(controlBytes(input) && input.size()<8192,"controller disconnected");
        while(true) {
            auto n=input.indexOf('\n');
            if(n<0) break;
            const auto line=input.left(n).trimmed(); input.remove(0,n+1);
            if(line.isEmpty()) continue;
            auto cmd=json(line);
            auto op=cmd["op"].toString();
            if(op=="stop") throw Stopped{};
            if(op=="ping") { controllerAt=monoNs(); continue; }
            const auto side=cmd.take("side").toString();
            const auto request=cmd["id"].toString();
            const bool stamp=op=="stamp" && side=="terminal" && request.size()==32;
            if(starting || (side!="terminal" && side!="base") ||
               (!stamp && op!="gain" && op!="mode" && op!="mark")) {
                report({{"type","rejected"},{"error","invalid target or command at this stage"}});
                continue;
            }
            (side=="base"?base:terminal).send(cmd);
        }
        require(monoNs()-controllerAt<2'500'000'000LL,"parent heartbeat expired");
    }
    void update() {
        if(interrupted) throw Stopped{};
        readControl();
        rx.poll(publish); tx.poll(publish);
        if(monoNs()-lastPing>=125'000'000) {
            lastPing=monoNs();
            const Object ping{{"op","ping"}};
            rx.send(ping); tx.send(ping);
        }
        if(starting) require(!rx.exited && !tx.exited,"peer exited before start");
        else if(rx.exited && !tx.exited)
            require(tx.drained,"RX closed before final TX acknowledgement");
    }
    template<class F> void waitFor(F condition,int ms,const QString& error) {
        auto limit=monoNs()+qint64(ms)*1'000'000;
        while(!condition()) {
            require(monoNs()<limit,error);
            update();
        }
    }
    qint64 sample(Peer& who) {
        const auto id=newId();
        who.send({{"op","stamp"},{"id",id}});
        waitFor([&]{ return who.lastStamp["id"]==id; },600,"device timestamp response timeout");
        return integer(who.lastStamp,"tick");
    }
    qint64 witness() {
        if(!plan.physical) { offset=0; return 0; }
        // Three sequential request/response calls bracket the peer's
        // instantaneous read. No comparison of the two computer clocks.
        qint64 last=0;
        const auto origin=monoNs();
        for(int k=0;k<7;k++) {
            const qint64 before=sample(rx), middle=sample(tx), after=sample(rx);
            const auto association=bracketSeconds(before,middle,after,fs,fs);
            const auto seconds=association.value_or(0);
            const bool inside=association.has_value();
            Object row{{"type","bracket"},{"index",k},{"rx_before",QString::number(before)},
                {"tx",QString::number(middle)},{"rx_after",QString::number(after)},
                {"rx_minus_tx_s",QString::number(seconds)},{"valid",inside}};
            report(row); witnesses.append(row);
            require(inside && (!offset || *offset==seconds),"inconsistent integer-second association");
            offset=seconds;
            last=middle;
            if(k<6) waitFor([&]{return monoNs()>origin+(k+1)*365'000'000LL;},1000,"witness deadline");
        }
        return last;
    }
    void begin() {
        report({{"type","pair_opening"},{"folder",plan.folder},{"link_id",plan.link},
            {"profile",plan.p.id},{"physical",plan.physical},{"remote",plan.remote}});
        rx.launch(plan.folder); tx.launch(plan.folder);
        controllerAt=monoNs();
        waitFor([&]{return !rx.ready.isEmpty() && !tx.ready.isEmpty();},45000,"device preparation deadline");
        const auto t=witness();
        txTick=(t/fs+2)*fs;
        rxTick=txTick+*offset*fs-fs*2/5;
        require(rxTick>=0,"negative RX start");
        report({{"type","schedule"},{"tx_role",tx.node.role},{"tx_tick",QString::number(txTick)},
                {"rx_tick",QString::number(rxTick)},{"offset_s",QString::number(*offset)},
                {"clock_evidence",plan.physical?"pps_and_roundtrip":"simulated"}});
        const auto signalStart=txTick+*offset*fs;
        rx.send({{"op","start"},{"tick",QString::number(rxTick)},
                 {"signal_start",QString::number(signalStart)},
                 {"signal_end",QString::number(signalStart+tx.node.opts.samples())}});
        waitFor([&]{ return !rx.first.isEmpty(); },3500,"first RX block deadline");
        const qint64 actual=integer(rx.first,"first_tick");
        report({{"type","start_offset"},{"scheduled_tick",QString::number(rxTick)},
                {"actual_tick",QString::number(actual)},{"offset_ticks",QString::number(actual-rxTick)}});
        // A timed start requests a stream command, not a guarantee that the
        // first ADC sample arrives on that tick. Require coverage in the
        // 400 ms guard, never replace the measured first timestamp.
        require(!rx.first["discontinuity"].toBool() && std::abs(actual-rxTick)<=fs/1000 &&
                integer(rx.first,"count")>0,"first RX time outside the 1 ms guard");
        waitFor([&]{return !rx.primed.isEmpty();},800,"RX priming deadline");
        require(rx.primed["continuous"].toBool(),"RX discontinuity during priming");
        if(!plan.physical) {
            const auto start=monoNs();
            waitFor([&]{return monoNs()-start>=355'000'000;},600,"simulate RX lead");
        }
        update();
        require(!rx.exited && rx.result.isEmpty() && !tx.exited && rx.primed["continuous"].toBool(),
                "premature exit or lost RX continuity");
        tx.send({{"op","start"},{"tick",QString::number(txTick)}});
        starting=false;
        report({{"type","pair_started"},{"tx_role",tx.node.role},{"first_rx_tick",QString::number(actual)}});
        waitFor([&]{return tx.exited && rx.exited;},int(plan.duration*1000)+10000,"capture completion deadline");
        if(!rx.node.opts.digitalWave.isEmpty()) {
            const auto hash=rx.result["readback"].toObject()["digital_waveform_sha256"].toString();
            require(!plan.physical && !hash.isEmpty() && hash==tx.result["waveform_sha256"].toString(),
                    "digital test endpoints read different OAI cycles");
        }
        require(tx.drained && tx.result["state"]=="completed" && rx.result["state"]=="completed",
                "unexpected peer stop or missing final TX acknowledgement");
    }
    Object describe(const Peer& peer) const {
        return {{"run_id",peer.node.opts.runId},{"direction",peer.node.opts.tx()?"tx":"rx"},
                {"source",peer.node.opts.source},{"role",peer.node.role},{"folder",peer.directory},
                {"exited",peer.exited},{"released",peer.closed},{"state",peer.result["state"]},
                {"capture_sha256",peer.result["capture_sha256"]},
                {"files",peer.result["files"]},{"full_coverage",peer.result["full_coverage"]}};
    }
public:
    Pair(const PairPlan& p,bool user):plan(p),base(p.base),terminal(p.terminal),
        tx(p.base.opts.tx()?base:terminal),rx(p.base.opts.tx()?terminal:base),control(user),
        events(p.folder+"/pair-events.jsonl"),publish([&](const Object& e){report(e);}),fs(p.p.rate){}
    int execute() {
        const auto parent=QFileInfo(plan.folder).absolutePath();
        require(QDir().mkpath(parent) && QDir().mkdir(plan.folder),"pair exists or not writable");
        require(events.open(QIODevice::WriteOnly|QIODevice::NewOnly),"cannot create pair evidence");
        QString state="completed",error;
        try { begin(); }
        catch(const Stopped&) { state="stopped"; }
        catch(const std::exception& e) { state="failed"; error=QString::fromUtf8(e.what()); }
        // Request both stops before doing any blocking waits or finalization.
        for(auto side:{&tx,&rx}) { try {side->send({{"op","stop"}});} catch(...) {} }
        tx.shutdown(publish); rx.shutdown(publish);
        const bool released=tx.closed && tx.exited && rx.closed && rx.exited;
        if(!released) {
            state="failed";
            if(error.isEmpty()) error="check both device release receipts";
        }
        report({{"type","pair_ending"},{"state",state},{"released",released},{"error",error}});
        events.close();
        Object summary{{"schema","toa-lab-pair-result/v1"},{"link_id",plan.link},
            {"physical",plan.physical},{"profile",plan.p.id},{"sample_rate_hz",fs},
            {"duration_s",plan.duration},{"clock_mode",plan.terminal.opts.clock},
            {"template_sha256",sha256(compact(plan.p.describe()))},
            {"state",state},{"error",error},{"released",released},{"utc",nowUtc()},
            {"tx_role",tx.node.role},{"rx_role",rx.node.role},
            {"tx_tick",QString::number(txTick)},{"rx_tick",QString::number(rxTick)},
            {"first_rx_tick",rx.first["first_tick"]},
            {"rx_minus_tx_s",offset?QJsonValue(QString::number(*offset)):QJsonValue(QJsonValue::Null)},
            {"witnesses",witnesses},{"events_sha256",fileSha(events.fileName())},
            {"base",describe(base)},{"terminal",describe(terminal)}};
        saveNew(plan.folder+"/pair.json",summary);
        summary.insert("type","pair_result"); summary.insert("folder",plan.folder);
        output(summary);
        return state=="failed"?2:0;
    }
};
}
int main(int argc,char** argv) {
    QCoreApplication app(argc,argv);
    QCoreApplication::setApplicationName("toa-pair");
    QCoreApplication::setApplicationVersion(TOA_VERSION);
    std::signal(SIGINT,onInterrupt);
    std::signal(SIGTERM,onInterrupt);
#ifndef _WIN32
    std::signal(SIGPIPE,SIG_IGN);
#endif
    QCommandLineParser args;
    args.addHelpOption(); args.addVersionOption();
    args.addOption({"job","Pair plan JSON","path"});
    args.addOption({"arm","Explicit permission for physical operation"});
    args.addOption({"plan","Print the planned commands only"});
    args.addOption({"control","Interactive: parent sends a ping at least once per second"});
    try {
        require(args.parse(app.arguments()),"invalid arguments");
        if(args.isSet("help")) args.showHelp();
        if(args.isSet("version")) args.showVersion();
        require(args.positionalArguments().isEmpty() && args.values("job").size()==1,"--job required");
        PairPlan plan(readJson(args.value("job")),args.isSet("arm"));
        if(args.isSet("plan")) { output(plan.describe()); return 0; }
        Pair pair(plan,args.isSet("control"));
        return pair.execute();
    } catch(const std::exception& e) {
        output({{"type","error"},{"error",QString::fromUtf8(e.what())}});
        return 2;
    }
}
