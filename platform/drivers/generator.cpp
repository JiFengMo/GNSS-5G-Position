#include "radio.hpp"
#include "waveform.hpp"
#include <algorithm>
#include <cmath>
#include <cstring>
#include <thread>
namespace toa {
namespace {
class Generator final : public Radio {
    Samples reference, background;
    qint64 firstSignal=0,stopSignal=0;
    QFile file,digitalFile;
    const IQ* digital=nullptr;
    qint64 cycleSamples=0;
    struct Rotation {double c,s;};
    std::vector<Rotation> rotation;
    void generateDigital(IQ* out,qint64 at,int n,int scaleQ) const {
        // A deterministic file loopback. Neither transmitter gain nor RF impairments
        // are modelled. The PRS20 base carrier is 60 kHz above the RX centre.
        const int period=opt.p.period();
        qint64 srcIndex=at-firstSignal-opt.digitalDelay;
        const auto nSignal=stopSignal-firstSignal;
        int rot=int(at%qint64(rotation.size()));
        int offset=int(at%period);
        for(int j=0;j<n;++j,++srcIndex) {
            int i=background[offset].i,q=background[offset].q;
            if(srcIndex>=0 && srcIndex<nSignal) {
                const auto& z=digital[srcIndex%cycleSamples];
                const auto& r=rotation[size_t(rot)];
                i+=int(std::lround(r.c*z.i-r.s*z.q));
                q+=int(std::lround(r.s*z.i+r.c*z.q));
            }
            out[j]={scale(i,scaleQ),scale(q,scaleQ)};
            if(++rot==int(rotation.size())) rot=0;
            if(++offset==period) offset=0;
        }
    }
    qint64 beginNs=0, startTick=0;
    std::atomic<qint64> elapsed{0};
    std::atomic<int> factor{4096};
    bool injected=false;
    static qint16 scale(int x,int q) {
        // 16-bit background, fixed point gain, saturation at the ADC limits.
        return qint16(std::clamp(qint64(x)*q/4096,qint64(-32768),qint64(32767)));
    }
public:
    using Radio::Radio;
    Object prepare() override {
        Object info{{"backend",opt.source},{"actual_rate_hz",opt.p.rate},
                    {"master_clock_hz",opt.p.master},{"physical",false},
                    {"time_basis","synthetic"},{"gain_db",opt.gain}};
        if(opt.source=="file") {
            file.setFileName(opt.input);
            require(file.open(QIODevice::ReadOnly) && file.size()>0 && file.size()%4==0,
                    "invalid sc16 file");
            require(!opt.samples() || opt.samples()<=file.size()/4,"input file shorter than request");
            info.insert("input_bytes",QString::number(file.size()));
            info.insert("gain_emulated",false);
        } else if(!opt.digitalWave.isEmpty()) {
            require(opt.source=="sim" && !opt.tx(),"digital downlink is simulation only");
            const auto manifest=openVerifiedWave(opt.p,opt.digitalWave,false,digitalFile);
            digital=reinterpret_cast<const IQ*>(digitalFile.map(0,digitalFile.size()));
            require(digital,"cannot map digital downlink");
            cycleSamples=digitalFile.size()/4;
            const auto shift=opt.p.center-opt.p.rxCenter;
            require(!shift || opt.p.rate%std::abs(shift)==0,"nonintegral digital mixer period");
            const int n=shift?int(opt.p.rate/std::abs(shift)):1;
            for(int k=0;k<n;k++) {
                const auto theta=2*std::acos(-1.)*shift*k/opt.p.rate;
                rotation.push_back({std::cos(theta),std::sin(theta)});
            }
            gain(opt.gain);
            info.insert("test_pattern","OAI file + deterministic noise, RX gain only");
            info.insert("digital_waveform_sha256",manifest["wave_sha256"]);
            info.insert("delay_samples",opt.digitalDelay);
            info.insert("digital_shift_hz",shift);
            info.insert("first_sfn",manifest["first_sfn"]);
        } else if(!opt.tx()) {
            reference=testPeriod(opt.p);
            gain(opt.gain);
            info.insert("test_pattern",opt.p.gnss()?"noise-only":(opt.p.downlink()?
                (opt.p.kind==Kind::Prs?"PSS/SSS/PRS without PBCH":"PSS/SSS without PBCH"):"SRS"));
            info.insert("pattern_sha256",waveHash(reference));
            if(!opt.p.gnss()) info.insert("delay_samples",fixture_delay);
        }
        return info;
    }
    Object health() override { return {{"physical",false},{"time_basis","synthetic"}}; }
    qint64 now() override { return startTick+elapsed.load()*opt.p.tps(); }
    void simulationWindow(qint64 first,qint64 end) override {
        require(opt.source=="sim" && !opt.tx() && !opt.p.gnss() && opt.p.tps()==1 &&
                first>=0 && end>first && first%opt.p.period()==0 && end%opt.p.period()==0,
                "invalid simulated signal interval");
        if(digital) require((end-first<=cycleSamples || cycleSamples==qint64(512)*opt.p.period()) &&
                             end+opt.digitalDelay<=opt.samples(),"short OAI file cannot wrap through an incomplete SFN cycle");
        background=testPeriod(opt.p,false);
        firstSignal=first;stopSignal=end;
        log.event({{"type","simulation_window"},{"first_sample",QString::number(first)},
                   {"end_sample_exclusive",QString::number(end)},{"background_sha256",waveHash(background)}});
    }
    void begin(qint64 tick) override { startTick=tick; beginNs=monoNs(); }
    Packet receive(IQ* x,int n) override {
        const auto& p=opt.p;
        qint64 t=elapsed.load();
        const bool gap=opt.dropAt==t && !injected;
        if(gap) { t+=opt.dropSamples; injected=true; }
        if(opt.dropAt>t && opt.dropAt<t+n) n=int(opt.dropAt-t);
        if(opt.samples()) n=int(std::min<qint64>(n,std::max<qint64>(0,opt.samples()-t)));
        if(!n) return {0,0,gap,true};
        if(file.isOpen()) {
            qint64 bytes=file.read(reinterpret_cast<char*>(x),n*4);
            require(bytes>=0 && bytes%4==0,"replay read failure");
            if(!bytes) return {0,0,false,true};
            n=int(bytes/4);
        } else if(digital) {
            require(stopSignal>0 && !background.empty(),"digital loopback needs a paired signal interval");
            generateDigital(x,t,n,factor.load());
        } else {
            const int q=factor.load();
            int k=0;
            while(k<n) {
                int offset=int((t+k)%p.period());
                const int m=std::min(n-k,p.period()-offset);
                // The paired interval starts/ends on whole 20 ms boundaries.
                // Emit deterministic noise in the RX lead and tail.
                const bool active=!stopSignal || (t+k>=firstSignal && t+k<stopSignal);
                const IQ* src=(active?reference:background).data()+offset;
                if(q==4096) std::memcpy(x+k,src,4*m);
                else for(int a=0;a<m;a++) x[k+a]={scale(src[a].i,q),scale(src[a].q,q)};
                k+=m;
            }
        }
        elapsed.store(t+n);
        if(opt.paced) {
            const auto ns=beginNs+qint64((t+n)*1e9/p.rate);
            while(!stopping() && monoNs()<ns) {
                auto diff=std::min<qint64>(ns-monoNs(),10'000'000);
                if(diff>0) std::this_thread::sleep_for(std::chrono::nanoseconds(diff));
            }
        }
        return {n,startTick+t*p.tps(),gap,false};
    }
    double gain(double db) override {
        require(opt.source!="file","replay is immutable");
        factor.store(int(std::round(4096*std::pow(10.,(db-20.)/20.))));
        return db;
    }
    int send(const IQ*,int n,qint64 tick) override {
        elapsed.store((tick-startTick)/opt.p.tps()+n);
        if(opt.paced) {
            const auto ns=beginNs+qint64(elapsed.load()*1e9/opt.p.rate);
            while(!stopping() && monoNs()<ns)
                std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        return n;
    }
    Ack pollAck(double) override { return {1,0,now()}; }
    void close() override {
        if(file.isOpen()) file.close();
        if(digitalFile.isOpen()) digitalFile.close();
    }
};
} // namespace
std::unique_ptr<Radio> makeGenerator(const Options& o,Journal& j,Stopping stop) {
    require(o.source=="sim" || o.source=="file","wrong backend");
    return std::make_unique<Generator>(o,j,std::move(stop));
}
} // namespace toa
