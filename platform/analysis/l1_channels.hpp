#pragma once
#include "l1_io.hpp"

// Only a single processing thread calls the channel library. Ignore diagnostic
// logging, retain its verified LNAV and I/NAV payloads, including unmapped words.
namespace wide { inline char lastNav[1024]{}; }
extern "C" void sdr_log(int,const char *format,...) {
    if(std::strncmp(format,"$NAV,",5)) return;
    va_list ap;
    va_start(ap,format);
    std::vsnprintf(wide::lastNav,sizeof(wide::lastNav),format,ap);
    va_end(ap);
}
extern "C" {
extern double sdr_max_dop;
extern double sdr_thres_cn0_l;
}

namespace wide {
struct Channel {
    std::unique_ptr<sdr_ch_t,decltype(&sdr_ch_free)> owner;
    QString sat;
    int step, arc=0, successes=0, failures=0, frames=0, losses=0;
    Count next=0;
    Channel(const QString& name,int fs,double center)
        :owner(sdr_ch_new(name[0]=='G'?"L1CA":"E1B",satellite(name),fs,center),sdr_ch_free),
         sat(name),step(name[0]=='G'?1:4) {
        require(owner && owner->sat==name && owner->N==step*(fs/1000),"invalid L1 channel");
    }
    Object state(Count ms) const {
        const auto& c=*owner;
        require(std::isfinite(c.fd) && std::isfinite(c.adr) && std::isfinite(c.cn0)
                && std::isfinite(c.coff) && std::isfinite(c.pli),"nonfinite channel state");
        return {{"sat",sat},{"arc",arc},{"ms",ms},{"lock_ms",c.lock*step},{"doppler_hz",c.fd},
                {"carrier_cycles",-c.adr+(c.nav->rev ? .5 : 0.)+(c.trk->sec_pol==1 ? .5 : 0.)},
                {"phase_error_cycles",c.trk->err_phas},{"secondary_sync",c.trk->sec_sync>0},
                {"code_offset_s",c.coff},{"cn0_dbhz",c.cn0},{"phase_lock",c.pli},
                {"week",c.week},{"tow_ms",c.tow},{"tow_flag",c.tow_v},{"tow_predicted",bool(c.tow_pred)},
                {"symbol_sync",c.nav->ssync>0},{"frame_sync",c.nav->fsync>0},
                {"reverse",bool(c.nav->rev)},{"bad_frames",c.nav->count[1]}};
    }
    void advance(Count first,int per,int available,int duration,int retry,
                 const sdr_buff_t *block,Array& events,Array& tracks,int interval,int phase) {
        auto& c=*owner;
        // Channel updates require a full, genuine two-code-period aperture.
        // Wait for another scheduled search rather than padding a short tail.
        if(c.state==SDR_STATE_IDLE && first>=next && available>=20+step)
            c.state=SDR_STATE_SRCH;
        for(int dt=0;dt<duration && dt+2*step<=available && c.state!=SDR_STATE_IDLE;dt+=step) {
            const Count ms=first+dt;
            const int from=c.state, errors=c.nav->count[1];
            lastNav[0]=0;
            sdr_ch_update(&c,ms*.001,block,dt*per);
            if(from==SDR_STATE_SRCH && c.state!=from) {
                if(c.state==SDR_STATE_LOCK) {++arc;++successes;} else ++failures;
                Object e{{"kind","acquisition"},{"sat",sat},{"ms",ms},{"locked",c.state==SDR_STATE_LOCK}};
                if(c.state==SDR_STATE_LOCK) e.insert("state",state(ms));
                events.append(e);
            }
            if(c.nav->stat) {
                const auto v=QString::fromLatin1(lastNav).split(',');
                const int size=sat[0]=='G'?240:128;
                require(v.size()==8 && v[2]==sat && v[6].toInt()==size && v[7].size()*4==size,
                        "missing frame payload");
                ++frames;
                events.append(Object{{"kind","frame"},{"sat",sat},{"ms",ms},{"arc",arc},
                   {"state",state(ms)},{"type",c.nav->type},{"bits",size},{"data",v[7]}});
                c.nav->stat=0;
            }
            if(c.nav->count[1]>errors)
                events.append(Object{{"kind","decode_error"},{"ms",ms},{"sat",sat},{"arc",arc}});
            if(c.state==SDR_STATE_IDLE) {
                if(from==SDR_STATE_LOCK) {
                    ++losses;
                    events.append(Object{{"kind","lost"},{"ms",ms},{"sat",sat},{"arc",arc}});
                }
                next=retry?ms+retry:INT64_MAX;
            }
            if(c.state==SDR_STATE_LOCK && ms%interval==phase) tracks.append(state(ms));
        }
    }
};

struct Samples {
    Count left,total=0,clipped=0;
    const int per;
    std::unique_ptr<sdr_buff_t,decltype(&sdr_buff_free)> data;
    std::vector<int16_t> raw;
    explicit Samples(Count count,int rate):left(count),per(rate/1000),
        data(sdr_buff_new(108*per,2),sdr_buff_free),raw(2*100*per) {
        require(data && data->data,"cannot allocate L1 receiver buffer");
    }
    // Quantize only the decoder's copy. All raw samples remain accessible in A.
    // A common, positive scale for I and Q maintains phase. Do not rotate Q.
    int load(int offset,int wanted,Array& levels) {
        int n=int(std::min<Count>(left,wanted));
        if(!n) return 0;
        require(offset+n<=data->N && 2*n<=int(raw.size()),"bad L1 block size");
        require(std::fread(raw.data(),4,n,stdin)==size_t(n),"truncated sc16 stream");
        uint64_t power=0;
        for(int i=0;i<2*n;++i) power+=uint64_t(int(raw[i])*raw[i]);
        const double rms=std::sqrt(double(power)/(2.*n)), gain=power?1.85/rms:1.;
        int limits=0;
        auto code=[&](int16_t v) {
            const int q=int(std::lrint(v*gain));
            limits+=int(q < -7 || q > 7);
            return std::clamp(q,-7,7)&15;
        };
        for(int i=0;i<n;++i) {
            const int a=code(raw[2*i]);
            const int b=code(raw[2*i+1]);
            data->data[offset+i]=sdr_cpx8_t(a|(b<<4));
        }
        levels.append(Object{{"sample",total},{"n",n},{"component_rms",rms},{"gain",gain},
                             {"clipped_components",limits}});
        clipped+=limits;
        total+=n;
        left-=n;
        return n;
    }
};

inline void channels(Arguments& args) {
    const Count count=args.integer("--samples",0,1,INT64_C(1)<<49);
    const int fs=int(args.integer("--rate",0,4092000,16368000));
    require(fs==4092000 || fs==16368000,"expected 4.092 or 16.368 MS/s");
    const int retry=int(args.integer("--retry-ms",60000,0,3600000));
    const int epoch=int(args.integer("--period-ms",200,20,10000));
    const int phase=int(args.integer("--phase-ms",0,0,epoch-1));
    require(phase%4==0,"phase must be divisible by 4 ms");
    require(epoch%4==0 && (!retry || retry>=1000),"period must be divisible by 4 ms, retry at least 1s or 0");
    const double center=args.decimal("--if-hz",0,-100000.,100000.);
    const QStringList names=args.get("--satellites").split(',');
    require(!names.isEmpty() && names.size()<=68,"select 1-68 satellite channels");
    sdr_thres_cn0_l=args.decimal("--threshold",34.,20.,80.);
    sdr_max_dop=args.decimal("--max-doppler",5000.,1000.,12000.);
    args.done();
    QSet<QString> seen;
    for(const auto& name:names) {
        satellite(name);
        require(!seen.contains(name),"duplicate satellite");
        seen.insert(name);
    }
    sdr_func_init("");
    std::vector<Channel> list;
    for(const auto& name:names) list.emplace_back(name,fs,center);
    writeLine({{"kind","header"},{"schema","toa-l1-track/v1"},{"rate",fs},{"samples",count},
               {"period_ms",epoch},{"phase_ms",phase},{"retry_ms",retry},
               {"threshold",sdr_thres_cn0_l},{"max_doppler",sdr_max_dop},{"revision",TOA_POCKET_REVISION},{"if_hz",center},
               {"satellites",Array::fromStringList(names)}});
    Samples input(count,fs);
    int have=0;
    const int unit=fs/1000, step=unit*100;
    for(Count first=0;first*unit<count;first+=100) {
        Array levels,events,tracks;
        if(!have) have=input.load(0,step,levels);
        have+=input.load(have,input.data->N-have,levels);
        const int ms=std::min(100,have/unit);
        for(auto& ch:list)
            ch.advance(first,unit,have/unit,ms,retry,input.data.get(),events,tracks,epoch,phase);
        writeLine({{"kind","block"},{"ms",first},{"samples",std::min(step,have)},{"levels",levels},
                   {"events",events},{"tracks",tracks}});
        if(have<=step) break;
        have-=step;
        std::memmove(input.data->data,input.data->data+step,size_t(have)*sizeof(sdr_cpx8_t));
    }
    require(input.total==count && std::fgetc(stdin)==EOF && !std::ferror(stdin),"sc16 length mismatch");
    Array totals;
    for(const auto& ch:list) totals.append(Object{{"sat",ch.sat},{"acquired",ch.successes},
        {"failed",ch.failures},{"lost",ch.losses},{"frames",ch.frames}});
    writeLine({{"kind","complete"},{"samples",input.total},{"clipped_components",input.clipped},
               {"channels",totals}});
    drain();
}
}
