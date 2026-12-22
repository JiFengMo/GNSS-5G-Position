#include "engine.hpp"
#include "gain.hpp"
#include "tx.hpp"
#include "drivers/waveform.hpp"
#include <QDir>
#include <QFileInfo>
#include <QLockFile>
#include <QRegularExpression>
#include <QSet>
#include <QThread>
#include <algorithm>
#include <cmath>
#include <condition_variable>
#include <thread>
#include <vector>
#if defined(__i386__) || defined(__x86_64__) || defined(_M_X64)
#include <immintrin.h>
#endif

namespace toa {
using namespace std::chrono_literals;
void Controls::configure(int ms) {
    interval=qint64(ms)*1'000'000;
    if(interval) deadline.store(monoNs()+interval);
}
void Controls::submit(const Object& cmd) {
    const QString op=cmd["op"].toString();
    if(op=="stop") { stop(); return; }
    if(op=="ping") {
        if(interval && !lost()) deadline.store(monoNs()+interval);
        return;
    }
    require(op=="gain" || op=="mode" || op=="start" || op=="stamp" || op=="mark","unknown operation");
    std::lock_guard<std::mutex> guard(lock);
    require(pending.size()<32,"too many commands");
    pending.push_back(cmd);
}
std::optional<Object> Controls::next() {
    std::lock_guard<std::mutex> guard(lock);
    if(pending.empty()) return {};
    auto cmd=pending.front(); pending.pop_front();
    return cmd;
}
void Controls::stop(bool abnormal) { if(abnormal) failure.store(true); requested.store(true); }
bool Controls::lost() const {
    auto t=deadline.load();
    return failure.load() || (t>0 && monoNs()>=t);
}
bool Controls::stopping() const { return requested.load() || lost(); }

namespace {
Object stamp(Radio& r) {
    auto a=monoNs();
    auto tick=r.now();
    auto b=monoNs();
    return {{"type","stamp"},{"tick",QString::number(tick)},
            {"before_ns",QString::number(a)},{"after_ns",QString::number(b)}};
}
struct Window {
    Levels levels;
    qint64 samples=0,firstTick=0,endTick=0,freeBytes=0,lost=0,unknown=0;
    int parts=0;
};
struct Meter {
    std::mutex lock;
    Window latest;
    qint64 seq=0;
    void update(const Window& window) {
        std::lock_guard<std::mutex> guard(lock);
        latest=window; ++seq;
    }
    std::optional<Window> take(qint64& seen) {
        std::lock_guard<std::mutex> guard(lock);
        if(seq==seen) return {};
        seen=seq; return latest;
    }
};
class Session {
public:
    const Options& o;
    Journal& log;
    Radio& radio;
    Controls& commands;
    GainControl agc;
    double gain;
    qint64 start=0,guardUntil=0,adaptUntil=0;
    qint64 lastHealth=0;
    int gainChanges=0;
    QSet<QString> markerIds;
    Object readback;
    explicit Session(const Options& opts,Journal& journal,Radio& r,Controls& c)
        :o(opts),log(journal),radio(r),commands(c),agc(o),gain(o.gain){}
    void prepare() {
        require(!commands.stopping(),"stopped before configuration");
        const auto before=monoNs();
        const auto info=radio.prepare();
        readback=info;
        const auto after=monoNs();
        const auto actual=info["gain_db"].toDouble(-1000.);
        require(std::abs(o.gain-actual)<.02,"unexpected initial gain");
        gain=actual;
        log.gain(o.source=="file"?"replay":"initial",0,-1,o.gain,actual,before,after,-1,
                 o.source=="file"?"unapplied":"configured");
        auto ready=stamp(radio);
        ready.insert("type","ready");
        ready.insert("readback",info);
        ready.insert("gain_control",agc.describe());
        log.event(ready);
    }
    bool arm() {
        qint64 target=-1;
        if(o.hold) {
            const auto until=monoNs()+120'000'000'000LL;
            while(!commands.stopping() && target<0) {
                require(monoNs()<until,"timed out waiting for start");
                if(auto cmd=commands.next()) {
                    if(cmd->value("op")=="stamp") answerStamp(*cmd);
                    else if(cmd->value("op")=="start") {
                        target=cmd->contains("tick")?integer(*cmd,"tick"):0;
                        require(target>=0,"negative start time");
                        if(cmd->contains("signal_start") || cmd->contains("signal_end")) {
                            guardUntil=integer(*cmd,"signal_start");
                            adaptUntil=integer(*cmd,"signal_end");
                            require(!o.tx() && guardUntil>=target && adaptUntil>guardUntil &&
                                adaptUntil-target<=o.samples()*o.p.tps(),"invalid gain observation interval");
                            log.event({{"type","gain_interval"},{"first_tick",QString::number(guardUntil)},
                                {"end_tick_exclusive",QString::number(adaptUntil)}});
                        }
                    } else log.notify({{"type","rejected"},{"error","not streaming"}});
                } else std::this_thread::sleep_for(2ms);
                checkHealth();
            }
        }
        if(commands.stopping()) return false;
        const auto t=radio.now();
        const auto hz=o.p.master;
        if(o.physical()) {
            const qint64 boundary=o.tx()?hz:hz/50;
            if(target<=0) target=((t+hz/3+boundary-1)/boundary)*boundary;
            require(target>t+hz/10 && target<t+10LL*hz && target%o.p.tps()==0,
                    "start tick outside scheduling horizon");
            require(!o.tx() || target%hz==0,"SRS must start at integer device second");
            const auto setup=o.tx()?hz/2:hz/5;
            while(!commands.stopping() && radio.now()<target-setup) {
                checkHealth(); std::this_thread::sleep_for(10ms);
            }
        } else {
            if(target<0) target=0;
            require(target<=(qint64(1)<<56),"test start tick too large");
        }
        require(o.samples()<(std::numeric_limits<qint64>::max()-target)/o.p.tps(),"schedule overflow");
        if(commands.stopping()) return false;
        start=target;
        if(o.source=="sim" && !o.tx() && !o.p.gnss() && adaptUntil)
            radio.simulationWindow(guardUntil-target,adaptUntil-target);
        log.event({{"type","armed"},{"first_tick",QString::number(target)},
                   {"host_ns",QString::number(monoNs())}});
        radio.begin(target);
        return true;
    }
    void answerStamp(const Object& cmd) {
        auto response=stamp(radio);
        response.insert("id",cmd.value("id").toString().left(36));
        log.event(response);
    }
    void mark(const Object& cmd) {
        Object row;
        try {
            const auto id=cmd.value("id").toString(newId());
            const auto kind=cmd.value("kind").toString("point");
            const auto point=safeName(cmd["point"].toString());
            const auto note=cmd.value("note").toString();
            const auto distance=cmd.value("distance_m");
            const auto issued=cmd.value("requested_utc").toString();
            require((!cmd.contains("id") || cmd["id"].isString()) &&
                    QRegularExpression("^[a-f0-9]{32}$").match(id).hasMatch() && !markerIds.contains(id),
                    "invalid or duplicate marker ID");
            require((!cmd.contains("kind") || cmd["kind"].isString()) &&
                    (kind=="point" || kind=="arrive" || kind=="depart" || kind=="pass"),"invalid marker kind");
            require((!cmd.contains("note") || cmd["note"].isString()) && note.size()<=240 &&
                    issued.size()<=40,"invalid marker detail");
            require(distance.isUndefined() || distance.isNull() ||
                    (distance.isDouble() && distance.toDouble()>=0 && distance.toDouble()<=1e9),
                    "invalid marker distance");
            row={{"id",id},{"kind",kind},{"point",point},{"note",note},{"requested_utc",issued},
                 {"distance_m",distance.isUndefined()?QJsonValue(QJsonValue::Null):distance},
                 {"run_id",o.runId},{"link_id",o.linkId},{"master_clock_hz",o.p.master},
                 {"time_basis",o.physical()?"device_query":"simulation_or_replay"}};
        } catch(const std::exception& e) {
            log.event({{"type","rejected"},{"error",QString::fromUtf8(e.what())}});
            return;
        }
        const auto reading=stamp(radio);
        for(const auto& k:{"tick","before_ns","after_ns"}) row.insert(k,reading[k]);
        row.insert("type","marker");
        log.event(row);
        markerIds.insert(row["id"].toString());
    }
    void checkHealth() {
        if(!o.physical() || monoNs()-lastHealth<1'000'000'000LL) return;
        const auto begin=monoNs();
        auto object=radio.health();
        object.insert("type","health");
        object.insert("poll_start_ns",QString::number(begin));
        object.insert("poll_elapsed_ns",QString::number(monoNs()-begin));
        log.event(object);
        lastHealth=monoNs();
    }
    void request(double db,const QString& origin,qint64 count) {
        const auto begin=radio.now();
        const auto t0=monoNs();
        double value=-1;
        try { value=radio.gain(db); }
        catch(...) {
            log.gain(origin,count,begin,db,value,t0,monoNs(),-1,"failed");
            throw;
        }
        const auto t1=monoNs(),end=radio.now();
        const bool valid=std::isfinite(value) && std::abs(db-value)<.02 && end>=begin;
        log.gain(origin,count,begin,db,value,t0,t1,end,valid?"applied":"mismatch");
        require(valid,"gain readback or time mismatch");
        gain=value; ++gainChanges;
        guardUntil=std::max(guardUntil,end+qint64(agc.settleSamples())*o.p.tps());
        log.event({{"type","gain_transition"},{"origin",origin},{"before_tick",QString::number(begin)},
                   {"after_tick",QString::number(end)},{"guard_end_tick",QString::number(guardUntil)},
                   {"gain_db",value},{"sample_hint",QString::number(count)},
                   {"confidence",o.physical()?"host_call_bracket":"simulated"}});
    }
    void process(qint64 samples) {
        if(commands.stopping()) return;
        if(auto cmd=commands.next()) {
            const auto op=cmd->value("op").toString();
            if(op=="stamp") { answerStamp(*cmd); return; }
            if(op=="mark") { mark(*cmd); return; }
            double db=cmd->value("db").toDouble(-1);
            try {
                require(o.source!="file","cannot alter file replay gain");
                if(op=="mode") agc.setMode(cmd->value("mode").toString());
                else {
                    require(op=="gain","already started");
                    validateGain(o,db);
                    agc.setMode("manual");
                }
            } catch(const std::exception& e) {
                log.event({{"type","rejected"},{"error",QString::fromUtf8(e.what())}});
                return;
            }
            log.event({{"type","mode"},{"mode",agc.mode()}});
            if(op=="gain") request(db,"user",samples);
        }
    }
    void adapt(const Window& window) {
        if(window.firstTick<guardUntil || (adaptUntil && window.endTick>adaptUntil) ||
           commands.stopping()) return;
        const auto previous=agc.mode();
        auto change=agc.evaluate(window.levels,gain);
        if(agc.mode()!=previous)
            log.event({{"type","mode"},{"mode",agc.mode()},{"reason","stable"}});
        if(change) request(change->db,change->origin,window.samples);
    }
};

struct Slot {
    explicit Slot(int size):iq(size){}
    Samples iq;
    Packet info;
    qint64 call=0,beginNs=0,endNs=0;
    int requested=0,overflowsBefore=0;
};
// One producer, one writer. The USRP thread never waits on disk, Qt or
// logging. On a full queue keep draining the RX stream into a scratch
// buffer, account for the discarded samples, and split the next block.
class Receiver {
    Session& s;
    Recorder& rec;
    std::vector<Slot> queue;
    Slot scratch;
    std::mutex waitLock;
    std::condition_variable changed;
    alignas(64) std::atomic<qint64> writeIndex{0};
    alignas(64) std::atomic<qint64> readIndex{0};
    std::atomic<bool> end{false},done{false},cancel{false};
    std::atomic<int> highWater{0};
    qint64 discarded=0,overflowEvents=0;
    qint64 calls=0,maxReadNs=0,maxHostGapNs=0,lastReturnNs=0;
    QFile timing,power;
    qint64 levelWindows=0;
    bool trailing=false,complete=false,endOfBurst=false;
    Meter meter;
    std::exception_ptr rxError,storageError;
    bool stopped() const { return cancel.load() || s.commands.stopping(); }
    void produce() {
        const auto& o=s.o;
        auto goal=o.samples()?s.start+o.samples()*o.p.tps():0;
        qint64 prev=s.start;
        bool discontinuity=false;
        int overflows=0;
        try {
            while(!stopped()) {
                const auto w=writeIndex.load();
                const int used=int(w-readIndex.load());
                if(used>=o.queueBlocks && !o.physical()) {
                    std::unique_lock<std::mutex> lock(waitLock);
                    changed.wait_for(lock,2ms,[&]{return stopped() || w-readIndex.load()<o.queueBlocks;});
                    continue;
                }
                auto& slot=used>=o.queueBlocks?scratch:queue[w%o.queueBlocks];
                int n=o.p.blockSamples();
                if(goal>0 && prev<goal) n=int(std::min<qint64>(n,(goal-prev)/o.p.tps()));
                if(!n || (goal && prev>=goal)) { complete=true; break; }
                slot.beginNs=monoNs();
                Packet a=s.radio.receive(slot.iq.data(),n);
                slot.endNs=monoNs();
                slot.requested=n;
                slot.call=calls++;
                if(lastReturnNs) {
                    maxHostGapNs=std::max(maxHostGapNs,slot.beginNs-lastReturnNs);
                    maxReadNs=std::max(maxReadNs,slot.endNs-slot.beginNs);
                }
                lastReturnNs=slot.endNs;
                if(a.discontinuity) { ++overflowEvents; discontinuity=true; ++overflows; }
                if(a.eob) endOfBurst=true;
                if(a.eof) { complete=true; break; }
                require(a.count || !a.eob,"empty RX end of burst");
                if(!a.count) continue;
                require(a.count>0 && a.count<=n && a.tick>=0 &&
                    a.tick<=std::numeric_limits<qint64>::max()-qint64(a.count)*o.p.tps(),"invalid RX metadata");
                if(w==0 && !discarded && goal && o.physical()) {
                    require(a.tick<=std::numeric_limits<qint64>::max()-o.samples()*o.p.tps(),
                        "RX time range overflow");
                    goal=a.tick+o.samples()*o.p.tps();
                }
                if(goal && a.tick>=goal) { complete=true; discontinuity=true; break; }
                if(goal) a.count=int(std::min<qint64>(a.count,(goal-a.tick)/o.p.tps()));
                if(!a.count) { complete=true; break; }
                prev=a.tick+qint64(a.count)*o.p.tps();
                if(used>=o.queueBlocks) { discarded+=a.count; discontinuity=true; }
                else {
                    a.discontinuity=discontinuity;
                    discontinuity=false;
                    slot.info=a;
                    slot.overflowsBefore=overflows;
                    overflows=0;
                    if(used+1>highWater.load()) highWater.store(used+1);
                    writeIndex.store(w+1);
                    if(!o.activeWait) changed.notify_one();
                }
                if(goal && prev>=goal) { complete=true; break; }
                require(!endOfBurst,"premature RX end of burst");
            }
        } catch(...) { rxError=std::current_exception(); }
        trailing=discontinuity;
        end.store(true);
        changed.notify_all();
    }
    void write() {
        const int capacity=s.agc.windowSamples();
        const int step=s.o.p.tps();
        bool primed=false;
        Window w;
        auto publish=[&](){
            w.samples=rec.count(); w.freeBytes=rec.freeBytes(); w.parts=rec.partCount();
            w.lost=rec.dropped(); w.unknown=rec.unknownGaps();
            // This measurement predates any gain decision made from it.
            // Match to gain.csv by device ticks, never by delivery order.
            const auto& l=w.levels;
            const auto rms=l.rms();
            writeLine(power,QByteArray::number(levelWindows)+','+QByteArray::number(w.samples-l.samples)+','+
                QByteArray::number(l.samples)+','+QByteArray::number(w.firstTick)+','+
                QByteArray::number(w.endTick)+','+QByteArray::number(l.peak)+','+QByteArray::number(rms,'g',17)+','+
                (rms>0?QByteArray::number(20*std::log10(rms/32768.),'g',17):QByteArray())+','+
                QByteArray::number(l.clips)+','+QByteArray::number(double(l.clips)/(2*l.samples),'g',17));
            ++levelWindows;
            if(levelWindows%10==0) require(power.flush(),"cannot flush level trace");
            meter.update(w); w=Window{};
        };
        try {
            for(;;) {
                auto r=readIndex.load();
                if(r==writeIndex.load()) {
                    if(end.load() && r==writeIndex.load()) break;
                    if(s.o.activeWait) {
                        // Optional latency mode. Only the consumer polls. No
                        // manipulation of OS-wide priority or power settings.
#if defined(__i386__) || defined(__x86_64__) || defined(_M_X64)
                        _mm_pause();
#elif defined(__aarch64__)
                        __asm__ __volatile__("yield");
#else
                        std::this_thread::yield();
#endif
                        continue;
                    }
                    std::unique_lock<std::mutex> lock(waitLock);
                    changed.wait_for(lock,3ms,[&]{return end.load() || r<writeIndex.load();});
                    continue;
                }
                const auto& slot=queue[r%s.o.queueBlocks];
                const auto& a=slot.info;
                if(timing.isOpen()) {
                    writeLine(timing,QByteArray::number(slot.call)+','+QByteArray::number(rec.count())+','+
                        QByteArray::number(slot.requested)+','+QByteArray::number(a.count)+','+
                        QByteArray::number(a.tick)+','+QByteArray::number(a.fullSeconds)+','+
                        QByteArray::number(a.fractionalSeconds,'g',17)+','+QByteArray::number(slot.beginNs)+','+
                        QByteArray::number(slot.endNs)+','+QByteArray::number(slot.overflowsBefore)+','+
                        QByteArray::number(a.errorCode)+','+QByteArray::number(a.outOfSequence?1:0)+','+
                        QByteArray::number(a.eob?1:0));
                }
                if(w.levels.samples && (a.discontinuity || w.endTick!=a.tick)) publish();
                if(!w.levels.samples) w.firstTick=a.tick;
                auto l=rec.append(slot.iq.data(),a.count,a.tick,a.discontinuity);
                if(r==0) s.log.event({{"type","receiving"},{"first_tick",QString::number(a.tick)},
                                     {"count",a.count},{"discontinuity",a.discontinuity}});
                if(!primed && (rec.count()>=s.o.p.rate/25 || rec.dropped() || rec.unknownGaps())) {
                    s.log.event({{"type","primed"},{"samples",QString::number(rec.count())},
                        {"continuous",!rec.dropped() && !rec.unknownGaps()}});
                    primed=true;
                }
                w.levels.merge(l);
                w.endTick=a.tick+qint64(a.count)*step;
                readIndex.store(r+1);
                if(w.levels.samples>=capacity) publish();
                if(!s.o.physical()) changed.notify_one();
            }
            if(w.levels.samples) publish();
            require(power.flush(),"level trace write failed");
            if(timing.isOpen()) require(timing.flush(),"transport trace write failed");
            rec.close();
        } catch(...) { storageError=std::current_exception(); cancel.store(true); }
        done.store(true); changed.notify_all();
    }
public:
    Receiver(Session& session,Recorder& recorder,const QString& folder)
        :s(session),rec(recorder),scratch(s.o.p.blockSamples()) {
        queue.reserve(s.o.queueBlocks);
        for(int i=0;i<s.o.queueBlocks;i++) queue.emplace_back(s.o.p.blockSamples());
        power.setFileName(folder+"/levels.csv");
        require(power.open(QIODevice::WriteOnly|QIODevice::NewOnly),"cannot create level trace");
        writeLine(power,"window,sample,count,first_tick,end_tick_exclusive,peak,rms,power_dbfs,clipped_components,clip_ratio");
        require(power.flush(),"level trace flush failed");
        if(s.o.physical()) {
            timing.setFileName(folder+"/transport.csv");
            require(timing.open(QIODevice::WriteOnly|QIODevice::NewOnly),"cannot create transport trace");
            writeLine(timing,"call,sample,requested,received,tick,seconds,fraction,host_before_ns,host_after_ns,overflow_events,final_code,out_of_sequence,eob");
            require(timing.flush(),"transport trace flush failed");
        }
    }
    void execute() {
        std::thread writer([&]{write();});
        std::thread producer;
        std::exception_ptr error;
        try {
            producer=std::thread([&]{produce();});
            qint64 seen=0, count=0, last=monoNs(), previous=0;
            const auto deadline=s.o.physical() && s.o.samples() && s.o.seconds<1e8?
                last+qint64((s.o.seconds+5)*1e9):0;
            while(!done.load()) {
                require(!deadline || monoNs()<deadline,"device timeline stalled");
                if(!end.load() && !stopped()) {
                    s.process(count);
                    s.checkHealth();
                }
                if(auto window=meter.take(seen)) {
                    const auto& w=*window;
                    count=w.samples;
                    if(!end.load()) s.adapt(w);
                    const auto t=monoNs();
                    if(t-last>=200'000'000) {
                        s.log.notify({{"type","progress"},{"samples",QString::number(count)},
                            {"seconds",double(w.endTick-s.start)/s.o.p.master},
                            {"level_first_tick",QString::number(w.firstTick)},{"level_samples",w.levels.samples},
                            {"tick",QString::number(w.endTick)},{"gain_db",s.gain},{"mode",s.agc.mode()},
                            {"mb_s",double(count-previous)*4000/(t-last)},{"parts",w.parts},
                            {"queue",writeIndex.load()-readIndex.load()},{"peak_queue",highWater.load()},
                            {"free_bytes",QString::number(w.freeBytes)},{"lost_samples",QString::number(w.lost)},
                            {"unknown_gaps",w.unknown},{"levels",w.levels.describe()}});
                        previous=count; last=t;
                    }
                }
                std::this_thread::sleep_for(2ms);
            }
        } catch(...) {
            cancel.store(true);
            if(!producer.joinable()) { end.store(true); changed.notify_all(); }
            error=std::current_exception();
        }
        if(producer.joinable()) producer.join();
        writer.join();
        if(error) std::rethrow_exception(error);
        if(storageError) std::rethrow_exception(storageError);
        if(rxError) std::rethrow_exception(rxError);
        if(!stopped() && s.readback.value("finite_count").toInt()>0)
            require(endOfBurst,"missing finite RX end of burst");
        require(rec.count()>0 || s.commands.stopping(),"no samples received");
    }
    Object summary() const {
        auto o=rec.summary();
        o.insert("queue_high_water",highWater.load());
        o.insert("level_windows",levelWindows);
        o.insert("host_discarded_samples",QString::number(discarded));
        o.insert("driver_discontinuities",overflowEvents);
        o.insert("receive_calls",calls);
        o.insert("max_receive_ns_excluding_start",maxReadNs);
        o.insert("max_host_gap_ns",maxHostGapNs);
        o.insert("trailing_discontinuity",trailing);
        o.insert("end_of_burst",endOfBurst);
        o.insert("scheduled_first_tick",QString::number(s.start));
        o.insert("reached_end",complete);
        const auto delta=integer(o,"first_tick")-s.start;
        o.insert("start_offset_ticks",rec.count()?QJsonValue(QString::number(delta)):QJsonValue(QJsonValue::Null));
        o.insert("full_coverage",complete && !trailing && !discarded && !overflowEvents &&
            (s.readback.value("finite_count").toInt()==0 || endOfBurst) &&
            o["continuous"].toBool() && std::abs(delta)<=s.o.p.master/1000 &&
            (!s.o.samples() || s.o.samples()==rec.count()));
        return o;
    }
};
// A device sensor poll or a filesystem transaction can take longer than the
// available lead for a 5 ms DL burst. This control thread is the only writer
// of radio settings. The feeder retains sole ownership of send and ACK.
class TxControl {
    Session& s;
    const QString output;
    std::atomic<bool> ending{false};
    std::atomic<qint64> cursor{0};
    std::atomic<double> hint;
    std::exception_ptr fault;
    std::thread worker;
    void work() noexcept {
        try {
            auto check=monoNs()+2'000'000'000LL;
            while(!ending.load() && !s.commands.stopping()) {
                s.process(cursor.load());
                hint.store(s.gain);
                s.checkHealth();
                if(monoNs()>=check) {
                    require(spaceAvailable(output)>=reserveBytes+marginBytes,"storage reserve reached");
                    check=monoNs()+2'000'000'000LL;
                }
                std::this_thread::sleep_for(2ms);
            }
        } catch(...) {
            fault=std::current_exception();
            s.commands.stop();
        }
    }
    void join() {
        ending.store(true);
        if(worker.joinable()) worker.join();
    }
public:
    TxControl(Session& session,const QString& directory)
        :s(session),output(directory),hint(s.gain),worker([this]{ work(); }) {}
    ~TxControl() { join(); }
    void position(qint64 n) { cursor.store(n); }
    double gain() const { return hint.load(); }
    void finish() {
        join();
        if(fault) std::rethrow_exception(fault);
    }
};
void transmit(Session& s, TransmitLog& trace) {
    const auto& p=s.o.p;
    const bool srs=p.kind==Kind::Srs;
    const auto horizon=s.o.samples();
    require(srs || !s.o.physical() || trace.cycle,"downlink TX requires a verified OAI cycle");
    require(!(srs || trace.cycle) || s.start%p.master==0,"schedule alignment");
    std::deque<Burst> pending;
    qint64 seq=0,latest=monoNs();
    const auto until=latest+qint64((s.o.physical()?s.o.seconds+3:1e7)*1e9);
    auto next=[&]() {
        Burst b;
        if(trace.cycle) {
            // Each 5 ms TDD period has active DL data in slots 0..3.
            // loadWave requires all omitted slots to contain only zeros.
            const auto group=seq%(4*trace.periods);
            b.kind="dl"; b.ordinal=seq;
            b.slot=int(group%2)*10;
            b.sfn=int((trace.firstSfn+group/2)%1024);
            b.tick=s.start+seq*10*p.slot();
            b.offset=group*10*p.slot();
            b.count=5*p.slot(); // 0.5 ms zero tail before EOB
            return b;
        }
        const bool prs=p.kind==Kind::Prs && seq%2;
        const auto period=p.kind==Kind::Prs?seq/2:seq;
        b.ordinal=seq;
        b.kind=srs?"srs":(prs?"prs":"ssb");
        b.sfn=int(period*2%1024);
        b.slot=srs?8:(prs?3:0);
        b.tick=s.start+period*p.period()+b.slot*p.slot();
        b.cp=b.tick+(srs?p.slot()-p.fft()-p.cp():(prs?4*p.fft()+p.fft()*38/128:2*p.fft()+p.fft()*20/128));
        b.count=srs?int(trace.waveform.size()):p.slot();
        return b;
    };
    auto accept=[&](const Ack& ack) {
        require(!pending.empty(),"unexpected TX status");
        auto& b=pending.front();
        b.ack=ack; trace.append(b); pending.pop_front();
        require(ack.code==1 && ack.channel==0,"TX async error "+QString::number(ack.code));
    };
    TxControl control(s,QFileInfo(trace.rows).absolutePath());
    try {
        for(;;) {
            auto b=next();
            const bool finished=s.commands.stopping() ||
                (horizon && b.tick+b.count-s.start>horizon);
            if(finished && pending.empty()) break;
            require(monoNs()<until,"TX completion deadline");
            if(s.o.physical() || !pending.empty()) {
                auto ack=s.radio.pollAck(0.);
                if(ack.code) { accept(ack); continue; }
            }
            if(!finished) control.position(b.tick-s.start);
            const auto t=s.radio.now();
            if(!pending.empty()) require(t-pending.front().tick<p.master/5,"missing hardware TX acknowledgement");
            const auto lead=b.tick-t;
            const bool arm=!finished && !s.commands.stopping() &&
                (!s.o.physical() || (lead<=p.master/18 && pending.size()<3));
            if(arm) {
                if(s.o.physical() && lead<=p.master/500) {
                    s.log.event({{"type","tx_lead_missed"},{"index",seq},{"signal",b.kind},
                        {"planned_tick",QString::number(b.tick)},{"current_tick",QString::number(t)},
                        {"lead_ticks",QString::number(lead)},{"min_exclusive",p.master/500}});
                    throw std::runtime_error("insufficient lead for timed "+b.kind.toStdString()+" burst");
                }
                b.enqueue=t; b.gain=control.gain();
                pending.push_back(b);
                auto& item=pending.back();
                const auto* data=srs?trace.waveform.data():(trace.cycle?trace.cycle+b.offset:nullptr);
                item.sent=s.radio.send(data,b.count,b.tick);
                require(item.sent==b.count,"short TX send");
                ++seq;
            } else if(!pending.empty()) {
                auto ack=s.radio.pollAck(.002);
                if(ack.code) accept(ack);
            } else std::this_thread::sleep_for(1ms);
            if(monoNs()-latest>=200'000'000) {
                latest=monoNs();
                s.log.notify({{"type","progress"},{"seconds",std::max(0.,double(t-s.start)/p.master)},
                    {"tx_bursts",seq},{"tx_ack",trace.confirmed},{"gain_db",control.gain()}});
            }
        }
        control.finish();
        require(trace.confirmed==seq && trace.accepted==seq,"TX audit incomplete");
        // The host can still spend time in UHD close() after the last RF
        // acknowledgement. Expose that boundary before checking late events.
        s.log.event({{"type","tx_drained"},{"accepted",trace.accepted},
            {"acknowledged",trace.confirmed},{"host_ns",QString::number(monoNs())}});
        if(s.o.physical()) require(!s.radio.pollAck(.06).code,"late TX status");
    } catch(...) {
        for(const auto& b:pending) trace.append(b);
        control.finish();
        throw;
    }
}
} // namespace

Object run(const Options& o,Controls& commands,Publish out) {
    o.validate();
    const auto folder=createRun(o);
    Journal log(folder,out);
    Object details;
    QString state="failed",error;
    std::unique_ptr<Radio> radio;
    std::unique_ptr<Session> session;
    std::unique_ptr<Recorder> recorder;
    std::unique_ptr<Receiver> receiver;
    std::unique_ptr<TransmitLog> tx;
    std::unique_ptr<QLockFile> deviceLock;
    bool closed=false;
    log.event({{"type","opening"},{"folder",folder},{"run_id",o.runId},{"link_id",o.linkId},
               {"direction",o.tx()?"tx":"rx"},{"source",o.source},{"physical",o.physical()}});
    try {
        if(o.tx()) tx=std::make_unique<TransmitLog>(folder,o);
        else recorder=std::make_unique<Recorder>(o,folder,log);
        Stopping stop=[&]{return commands.stopping();};
        if(o.physical()) {
            deviceLock=std::make_unique<QLockFile>(QDir::temp().filePath("toa-lab-"+o.serial+".lock"));
            deviceLock->setStaleLockTime(0);
            require(deviceLock->tryLock(),"device already in use or cannot lock");
            require(o.source=="uhd" || (tx && tx->cycle && o.source=="oai"),"invalid radio source");
#ifdef TOA_UHD
            radio=makeB210(o,log,stop);
#else
            throw std::runtime_error("UHD support disabled");
#endif
        } else radio=makeGenerator(o,log,stop);
        session=std::make_unique<Session>(o,log,*radio,commands);
        if(recorder) receiver=std::make_unique<Receiver>(*session,*recorder,folder);
        session->prepare();
        if(session->arm()) {
            if(receiver) receiver->execute();
            else transmit(*session,*tx);
        }
        require(!commands.lost(),"controller disconnected or heartbeat expired");
        if(!commands.stopping()) radio->finalReadback(session->gain);
        state=commands.stopping()?"stopped":"completed";
    } catch(const std::exception& e) {
        error=QString::fromUtf8(e.what());
    }
    // Persist stream facts independently of driver shutdown. This receipt
    // is provisional. Only capture.json plus a clean exit closes a run.
    try {
        Object check{{"type","before_release"},{"run_id",o.runId},{"stream_state",state},
                     {"error",error},{"host_ns",QString::number(monoNs())}};
        if(tx) check.insert("tx",tx->summary());
        if(recorder) check.insert("samples",QString::number(recorder->count()));
        log.event(check);
    } catch(const std::exception& e) {
        state="failed"; error+=" checkpoint: "+QString::fromUtf8(e.what());
    }
    try {
        if(radio) { radio->close(); closed=true; }
        log.event({{"type","released"},{"closed",closed},{"physical",o.physical()}});
    } catch(const std::exception& e) {
        state="failed"; error+=" release: "+QString::fromUtf8(e.what());
    }
    if(recorder) {
        try { recorder->close(); }
        catch(const std::exception& e) { state="failed"; error+=" storage: "+QString::fromUtf8(e.what()); }
        details=receiver?receiver->summary():recorder->summary();
        receiver.reset();
    }
    if(tx) {
        details=tx->summary();
        tx.reset();
    }
    if(session) {
        details.insert("readback",session->readback);
        details.insert("final_gain_db",session->gain);
        details.insert("gain_changes",session->gainChanges);
        details.insert("marker_count",session->markerIds.size());
    }
    details.insert("released",closed);
    auto result=finishRun(o,folder,log,details,state,error);
    // Bind the omitted volume list to a small controller record.
    result.insert("capture_sha256",fileSha(folder+"/capture.json"));
    if(recorder) result.insert("part_count",result["parts"].toArray().size());
    result.remove("parts");
    result.insert("folder",folder); result.insert("type","result");
    return result;
}
} // namespace toa
