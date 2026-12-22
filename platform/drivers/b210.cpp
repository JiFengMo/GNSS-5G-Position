#include "radio.hpp"
#include "bridge.h"
#include <QCoreApplication>
#include <QDir>
#include <QLibrary>
#include <QFileInfo>
#include <QFile>
#include <QCryptographicHash>
#include <QJsonArray>
#include <QRegularExpression>
#include <QSet>
#include <QThread>
#include <cmath>
#include <cstring>
#ifdef _WIN32
#include <windows.h>
#include <timeapi.h>
#endif

namespace toa {
namespace {
struct Module {
    QLibrary module;
    const toa_api* api=nullptr;
    const bool raw;
#ifdef _WIN32
    using RawControl=int(*)(int);
    RawControl rawControl=nullptr;
    QString usbHash;
    static QString hashOf(HMODULE usb) {
        std::wstring path(32768,L'\0');
        auto length=GetModuleFileNameW(usb,path.data(),DWORD(path.size()));
        require(length>0 && length<path.size(),"cannot resolve loaded USB module");
        path.resize(length);
        QFile input(QString::fromStdWString(path));
        QCryptographicHash digest(QCryptographicHash::Sha256);
        require(input.open(QIODevice::ReadOnly) && digest.addData(&input),"USB module hash failed");
        return QString::fromLatin1(digest.result().toHex());
    }
#endif
    explicit Module(bool useRaw):raw(useRaw) {
        auto bin=QCoreApplication::applicationDirPath();
#ifdef _WIN32
        HMODULE localUsb=nullptr;
        if(raw) {
            // Load a user-supplied libusb first, in this RX worker only.
            // Keep uhd.dll and all UHD images at their installed paths.
            require(!GetModuleHandleW(L"libusb-1.0.dll") && !GetModuleHandleW(L"uhd.dll"),
                    "a different USB runtime is already loaded");
            const auto dll=QDir::toNativeSeparators(bin+"/transport/libusb-1.0.dll").toStdWString();
            localUsb=LoadLibraryExW(dll.c_str(),nullptr,LOAD_LIBRARY_SEARCH_SYSTEM32);
            require(localUsb!=nullptr,"missing application-local transport/libusb-1.0.dll");
            const auto f=GetProcAddress(localUsb,"toa_b210_raw_v1");
            static_assert(sizeof(f)==sizeof(rawControl));
            std::memcpy(&rawControl,&f,sizeof(f));
            require(rawControl && rawControl(0)==0 && rawControl(1)==1,"incompatible B210 transport");
        }
        const auto root=qEnvironmentVariable("UHD_PKG_PATH",
            qEnvironmentVariable("ProgramFiles","C:/Program Files")+"/UHD");
        const QString path=QDir(root).filePath("bin/uhd.dll");
        require(QDir::isAbsolutePath(root) && QFileInfo(path).isFile(),"install Win64 UHD or set UHD_PKG_PATH");
        const std::wstring name=QDir::toNativeSeparators(path).toStdWString();
        HMODULE lib=LoadLibraryExW(name.c_str(),nullptr,
            LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR|LOAD_LIBRARY_SEARCH_SYSTEM32);
        require(lib!=nullptr,"cannot load installed UHD DLL, error "+QString::number(GetLastError()));
        const auto usb=GetModuleHandleW(L"libusb-1.0.dll");
        require(!raw || usb==localUsb,"UHD did not retain the selected libusb");
        if(usb) usbHash=hashOf(usb);
        module.setFileName(bin+"/toa-uhd.dll");
#else
        require(!raw,"WinUSB RX is only available on Windows");
        module.setFileName(bin+"/toa-uhd.so");
#endif
        module.setLoadHints(QLibrary::PreventUnloadHint|QLibrary::ResolveAllSymbolsHint);
        if(!module.load()) throw std::runtime_error(module.errorString().toStdString());
        auto load=reinterpret_cast<toa_loader>(module.resolve("toa_radio_api"));
        require(load!=nullptr,"missing radio module entry point");
        api=load();
        require(api && api->abi==TOA_DRIVER_ABI,"radio module ABI mismatch");
    }
};
Module& runtime(bool raw) {
    static Module m(raw);
    require(m.raw==raw,"cannot switch the USB runtime inside a radio process");
    return m;
}

class B210 final : public Radio {
    const toa_api* api;
    toa_board* b=nullptr;
    bool first=true;
    Object lastOverflow;
    qint64 overflowCount=0;
    qint64 lastPps=0;
    int consecutive=0;
    double tickRate=0;
    uint32_t finite=0;
#ifdef _WIN32
    // Short-lived and scoped to the radio process. Restore on every exit.
    bool highResolution=false;
    bool highQos=false;
#endif
    qint64 tick(const toa_time& t) const {
        const auto hz=tickRate;
        require(t.full>=0 && t.full<(std::numeric_limits<qint64>::max()/hz-2) &&
            std::isfinite(t.fraction) && t.fraction>=0 && t.fraction<1.0000001,"invalid device time");
        // UHD expresses hardware ticks in seconds using the read-back
        // master rate. Applying the rounded template rate to long recordings
        // introduces a periodic false one-tick discontinuity.
        return std::llround((static_cast<long double>(t.full)+t.fraction)*hz);
    }
    toa_time stamp(qint64 t) const {
        require(t>=0,"negative device time");
        const auto seconds=static_cast<int64_t>(t/tickRate);
        return {seconds,double((static_cast<long double>(t)-seconds*tickRate)/tickRate)};
    }
    template<class Function,class... Args>
    void invoke(Function fn,Args... args) {
        char err[TOA_DIAG_SIZE];
        if(fn(args...,err)!=0) throw std::runtime_error(err);
    }
    qint64 pps() {
        toa_time t{};
        invoke(api->time,b,1,&t);
        return tick(t);
    }
    qint64 edge(qint64 previous,int index,bool labelled) {
        const auto limit=monoNs()+1'650'000'000;
        qint64 before=monoNs();
        while(!stopping() && monoNs()<limit) {
            const auto t0=monoNs();
            const auto t=pps();
            const auto t1=monoNs();
            if(t!=previous) {
                const auto seen=now();
                const auto error=t-std::llround(10*tickRate)-qint64(index)*opt.p.master;
                log.event({{"type","pps"},{"labelled",labelled},{"index",index},
                    {"edge_tick",QString::number(t)},{"now_tick",QString::number(seen)},
                    {"previous_query_ns",QString::number(before)},{"observed_ns",QString::number(t1)},
                    {"label_error_ticks",labelled?QJsonValue(error):QJsonValue(QJsonValue::Null)}});
                require(seen>=t && seen-t<opt.p.master/4,"PPS observation was late");
                if(labelled) require(std::abs(error)<=1,"PPS epoch mismatch");
                if(index>0) require(std::abs(t-previous-opt.p.master)<=1,"unexpected PPS interval");
                return t;
            }
            before=t0;
            QThread::msleep(4);
        }
        throw std::runtime_error(stopping()?"stopped during PPS verification":"missing external PPS");
    }
    void setClock() {
        auto t=pps();
        for(int k=0;k<2;k++) t=edge(t,k,false);
        // Label a future edge, never the current edge. The label is local to
        // this run. Cross-device correspondence needs a separate witness.
        require(!stopping() && now()-t<opt.p.master/3,"cannot arm PPS safely");
        invoke(api->epoch,b,10);
        require(now()-t<opt.p.master/2,"PPS command too late");
        for(int k=0;k<3;k++) t=edge(t,k,true);
        lastPps=t;
    }
public:
    B210(const Options& o,Journal& j,Stopping stop)
        :Radio(o,j,std::move(stop)),api(runtime(o.usbRaw).api) {}
    ~B210() override {
        if(b) { char err[TOA_DIAG_SIZE]; api->close(&b,err); }
#ifdef _WIN32
        if(highResolution) timeEndPeriod(1);
#endif
    }
    qint64 now() override {
        toa_time t{};
        invoke(api->time,b,0,&t); return tick(t);
    }
    Object prepare() override {
        require(opt.arm && ((opt.source=="uhd" && (!opt.tx() || opt.p.kind==Kind::Srs)) ||
            (opt.source=="oai" && opt.tx() && opt.p.downlink() && !opt.oaiConfig.isEmpty())),
            "invalid B210 source or role");
        const auto& p=opt.p;
        toa_config c{};
        c.tx=opt.source=="oai"?2:int(opt.tx()); c.gain=opt.gain; c.frequency=opt.tx()?p.center:p.rxCenter;
        c.rate=p.rate; c.master=p.master; c.bandwidth=p.bandwidth;
        c.recv_frames=opt.tx()?0u:unsigned(opt.usbFrames);
        qstrncpy(c.serial,opt.serial.toLatin1().constData(),sizeof(c.serial));
        qstrncpy(c.antenna,p.antenna.toLatin1().constData(),sizeof(c.antenna));
#ifdef _WIN32
        // A command-line worker has no foreground window. Ask Windows
        // for the same execution QoS as a latency-sensitive application,
        // leaving the system power profile and priority class untouched.
#if defined(PROCESS_POWER_THROTTLING_EXECUTION_SPEED)
        PROCESS_POWER_THROTTLING_STATE state{};
        state.Version=PROCESS_POWER_THROTTLING_CURRENT_VERSION;
        state.ControlMask=PROCESS_POWER_THROTTLING_EXECUTION_SPEED;
        state.StateMask=0;
        highQos=SetProcessInformation(GetCurrentProcess(),ProcessPowerThrottling,
                                      &state,sizeof(state))!=FALSE;
#endif
        highResolution=timeBeginPeriod(1)==TIMERR_NOERROR;
#endif
        invoke(api->open,&b,&c);
        for(int i=0;i<30 && !stopping();++i) {
            int ref=0,lo=0;
            invoke(api->locks,b,&ref,&lo);
            if(ref && lo) break;
            QThread::msleep(100);
        }
        toa_readback r{};
        invoke(api->readback,b,&r);
        const auto& a=r.actual;
        tickRate=a.master;
        Object info{{"backend","uhd"},{"physical",true},{"board",QString::fromLatin1(r.board)},
            {"uhd_version",runtimeVersion(opt.usbRaw)},{"serial",QString::fromLatin1(a.serial)},
            {"actual_rate_hz",a.rate},{"master_clock_hz",a.master},{"bandwidth_hz",a.bandwidth},
            {"center_hz",a.frequency},{"gain_db",a.gain},{"antenna",QString::fromLatin1(a.antenna)},
            {"channel",0},{"packet_samples",int(r.packet_samples)},{"clock_source",r.clock_source},
            {"time_source",r.time_source},{"ref_locked",r.reference!=0},{"lo_locked",r.lo!=0},
            {"time_basis","device-pps-local"},{"pps_epoch",10}};
        if(!opt.tx()) {
            // B2xx accepts a 28-bit count. Finite and manual recordings
            // use the identical disk queue and per-block timestamps.
            if(!opt.continuous && opt.samples()>0 && opt.samples()<0x10000000LL)
                finite=uint32_t(opt.samples());
            info.insert("rx_stream_mode",finite?"num_samps_and_done":"continuous");
            info.insert("finite_count",int(finite));
            // UHD's C API reports packet_samples, not host transfer count.
            info.insert("num_recv_frames",opt.usbFrames);
            info.insert("frame_count_source","device_args");
            info.insert("recv_frame_size",16360);
        }
#ifdef _WIN32
        info.insert("usb",usbInfo(opt.usbRaw));
        info.insert("timer_1ms_requested",highResolution);
        info.insert("high_qos_accepted",highQos);
#endif
        log.event({{"type","readback"},{"settings",info}});
        require(!opt.usbRaw || info["usb"].toObject()["confirmed"].toBool(),
                "WinUSB RAW_IO not confirmed on the B210 receive endpoint");
        require(r.reference && r.lo && r.packet_samples>0 && opt.serial==a.serial && p.antenna==a.antenna &&
            std::abs(c.rate-a.rate)<.5 && std::abs(c.master-a.master)<.5 &&
            std::abs(c.frequency-a.frequency)<1. && std::abs(c.bandwidth-a.bandwidth)<1. &&
            std::abs(c.gain-a.gain)<.02 && QString(r.board).contains("B210") &&
            !std::strcmp(r.clock_source,"external") && !std::strcmp(r.time_source,"external"),
            "B210 lock or readback mismatch");
        setClock();
        return info;
    }
    Object health() override {
        int ref=0,lo=0;
        invoke(api->locks,b,&ref,&lo);
        auto t=pps(),current=now();
        if(current-t>=opt.p.master) { t=pps(); current=now(); }
        const qint64 step=t-lastPps;
        const qint64 cycles=std::llround(double(step)/opt.p.master);
        Object report{{"ref_locked",ref!=0},{"lo_locked",lo!=0},{"pps_tick",QString::number(t)},
            {"tick",QString::number(current)},{"host_ns",QString::number(monoNs())}};
        if(!ref || !lo || step<0 || std::abs(step-cycles*opt.p.master)>1 ||
            current<t || current-t>=opt.p.master+opt.p.master/50) {
            report.insert("type","lock_failure");
            log.event(report);
            throw std::runtime_error("lost reference, LO lock or PPS");
        }
        lastPps=t;
        return report;
    }
    void begin(qint64 t) override {
        health();
        require(!stopping() && t-now()>opt.p.master/20,"start window missed");
        if(!opt.tx()) invoke(api->begin,b,stamp(t),finite);
    }
    Packet receive(IQ* x,int n) override {
        toa_packet p{};
        invoke(api->receive,b,x,n,first?1.0:.25,&p);
        if(p.code || p.sequence) {
            Object detail{{"code",p.code},{"out_of_sequence",p.sequence!=0},
                {"count",p.count},{"timed",p.has_time!=0},{"host_ns",QString::number(monoNs())}};
            if(p.has_time) {
                detail.insert("seconds",QString::number(p.time.full));
                detail.insert("fraction",p.time.fraction);
            }
            if(p.code==8 || p.sequence) {
                ++overflowCount;
                lastOverflow=detail;
            }
            if(p.code && p.code!=8) {
                // Terminal error only. Never block normal receive calls on
                // event output, including recoverable driver overflows.
                detail.insert("type","rx_error"); log.event(detail);
            }
        }
        if(p.code!=0 && p.code!=8) throw std::runtime_error("RX metadata error "+std::to_string(p.code));
        if(p.count) {
            require(p.has_time,"RX missing timestamp");
            if(first && opt.usbRaw)
                require(usbInfo(true)["received"].toBool(),"no aligned WinUSB transfer observed");
            first=false; consecutive=0;
        } else require(++consecutive<=64,"repeated empty RX blocks");
        return {p.count,p.has_time?tick(p.time):0,p.code==8 || p.sequence!=0,false,
                p.code,p.sequence!=0,p.time.full,p.time.fraction,p.eob!=0};
    }
    double gain(double db) override {
        double actual=-1;
        invoke(api->gain,b,db,&actual);
        return actual;
    }
    int send(const IQ* data,int n,qint64 t) override {
        require(opt.tx() && opt.arm && !stopping(),"TX halted");
        int sent=0;
        invoke(api->send,b,data,n,stamp(t),&sent);
        return sent;
    }
    Ack pollAck(double wait) override {
        toa_event e{};
        invoke(api->status,b,wait,&e);
        return {e.code,e.channel,e.has_time?tick(e.time):-1};
    }
    void finalReadback(double gain) override {
        // Read controls after all timed transmissions have been acknowledged
        // or after a finite RX EOB. Streaming RX is stopped in close().
        if(!opt.tx() && !finite) return;
        toa_readback r{};
        invoke(api->readback,b,&r);
        const auto& a=r.actual;
        auto entry=health();
        entry.insert("type","final_readback");
        entry.insert("actual_rate_hz",a.rate); entry.insert("master_clock_hz",a.master);
        entry.insert("center_hz",a.frequency); entry.insert("bandwidth_hz",a.bandwidth);
        entry.insert("gain_db",a.gain); entry.insert("antenna",a.antenna);
        log.event(entry);
        require(r.reference && r.lo && std::abs(a.gain-gain)<.02 &&
            std::abs(a.rate-opt.p.rate)<.5 && std::abs(a.master-tickRate)<.01 &&
            std::abs(a.frequency-(opt.tx()?opt.p.center:opt.p.rxCenter))<1. &&
            std::abs(a.bandwidth-opt.p.bandwidth)<1. && opt.p.antenna==a.antenna &&
            !std::strcmp(r.clock_source,"external") && !std::strcmp(r.time_source,"external"),
            "final radio readback mismatch");
    }
    void close() override {
        if(b) invoke(api->close,&b);
        if(opt.usbRaw) log.event({{"type","transport_closed"},{"usb",usbInfo(true)}});
        if(overflowCount) log.event({{"type","rx_discontinuities"},{"count",overflowCount},
                                    {"last_metadata",lastOverflow}});
    }
};
} // namespace
QString runtimeVersion(bool raw) {
    char version[TOA_DIAG_SIZE]={};
    require(runtime(raw).api->version(version)==0,"cannot read UHD version");
    return QString::fromLatin1(version);
}
Object usbInfo(bool raw) {
    Object info{{"requested",raw}};
#ifdef _WIN32
    auto& m=runtime(raw);
    info.insert("libusb_sha256",m.usbHash);
    if(m.rawControl) {
        const auto flags=m.rawControl(0);
        info.insert("confirmed",(flags&2)!=0);
        info.insert("received",(flags&4)!=0);
        info.insert("endpoint","0x86");
        info.insert("method","WinUSB RAW_IO");
    }
#endif
    return info;
}
Object findRadios() {
    toa_probe list{};
    char err[TOA_DIAG_SIZE]={};
    if(runtime(false).api->find(&list,err)) throw std::runtime_error(err);
    QJsonArray boards;
    QSet<QString> used;
    for(unsigned i=0;i<list.count;++i) {
        QString serial,product;
        for(const auto& arg:QString::fromUtf8(list.address[i]).split(',')) {
            const auto k=arg.section('=',0,0).trimmed();
            if(k=="serial") serial=arg.section('=',1).trimmed();
            if(k=="product") product=arg.section('=',1).trimmed().toUpper();
        }
        if(!product.isEmpty() && product!="B210") continue;
        require(QRegularExpression("^[A-Za-z0-9]{3,32}$").match(serial).hasMatch(),
                "UHD reported a B2xx with no usable serial number");
        require(!used.contains(serial),"ambiguous serial number");
        used.insert(serial);
        boards.append(Object{{"serial",serial},{"product",product.isEmpty()?"B2xx":product},
                             {"b210_identified",product=="B210"}});
    }
    return {{"type","devices"},{"source","uhd"},{"physical",true},{"devices",boards},
            {"uhd",runtimeVersion()},{"stream_started",false}};
}
std::unique_ptr<Radio> makeB210(const Options& o,Journal& j,Stopping stop) {
    return std::make_unique<B210>(o,j,std::move(stop));
}
} // namespace toa
