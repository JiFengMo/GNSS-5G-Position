#pragma once
#include "l1_io.hpp"
#include <array>

namespace wide {
inline double number(const Object& o,const char *key,double lo,double hi) {
    const auto x=o.value(key);
    require(x.isDouble() && std::isfinite(x.toDouble()) && x.toDouble()>=lo && x.toDouble()<=hi,
            "invalid numeric L1 event");
    return x.toDouble();
}
inline Count integer(const Object& o,const char *key,Count lo,Count hi) {
    const auto x=o.value(key);
    require(x.isDouble() && x.toInteger(INT64_MIN)>=lo && x.toInteger(INT64_MIN)<=hi,
            "invalid integer L1 event");
    return x.toInteger();
}
inline int sv(const QString& name) {
    const int prn=satellite(name);
    const int id=satno(name[0]=='G'?SYS_GPS:SYS_GAL,prn);
    require(id>=1 && id<=MAXSAT,"satellite mapping");
    return id;
}
inline Array vec3(const double *x) {
    return {x[0],x[1],x[2]};
}
inline Object stamp(gtime_t time) {
    int week=0;
    const double tow=time2gpst(time,&week);
    return {{"week",week},{"tow_s",tow}};
}

struct Pages {
    std::array<uint8_t,SDR_MAX_DATA> data{};
    std::array<Count,6> seen{};
    Count arc=0,previous=-1;
};
struct Navigation {
    // All ephemerides originate in the current continuous span. No cached file
    // or host time is used to choose the GPS weekly rollover era.
    std::vector<eph_t> eph;
    std::vector<Pages> pages;
    std::vector<Count> available;
    std::unique_ptr<nav_t> nav;
    int updates=0;
    Count ionAt=-1;
    Navigation():eph(MAXSAT),pages(MAXSAT),available(MAXSAT,-1),nav(std::make_unique<nav_t>()) {
        nav->eph=eph.data();
        nav->n=nav->nmax=int(eph.size());
    }
    void save(const Object& e) {
        const QString name=e["sat"].toString();
        const int sat=sv(name),index=sat-1;
        const bool gps=name[0]=='G';
        const int type=int(integer(e,"type",0,63));
        const auto ms=integer(e,"ms",0,INT64_C(1)<<42),arc=integer(e,"arc",1,INT_MAX);
        Pages& p=pages[index];
        require(ms>p.previous && arc>=p.arc,"unordered navigation messages");
        if(arc!=p.arc) p=Pages{};
        p.arc=arc;
        p.previous=ms;
        const auto txt=e["data"].toString().toLatin1();
        const auto payload=QByteArray::fromHex(txt);
        require(payload.size()==(gps?30:16) && payload.toHex().toUpper()==txt,"malformed navigation payload");
        const auto *packed=reinterpret_cast<const uint8_t*>(payload.constData());
        require(type==int(gps?getbitu(packed,43,3):getbitu(packed,0,6)),"navigation type mismatch");
        if(type<1 || type>5) return;
        const int offset=gps?(type-1)*30:type*16;
        std::memcpy(p.data.data()+offset,packed,size_t(payload.size()));
        p.seen[type]=ms;
        if(gps && type==4) {
            double values[8]{};
            if(decode_frame(p.data.data(),nullptr,nullptr,values,nullptr)) {
                std::copy(values,values+8,nav->ion_gps);
                ionAt=ms;
                Array v;
                for(auto x:values) v.append(x);
                writeLine({{"kind","ionosphere"},{"sat",name},{"ms",ms},{"coefficients",v}});
            }
        }
        if(gps && type>3) return;
        for(int i=1;i<=(gps?3:5);++i)
            if(!p.seen[i] || ms-p.seen[i]>36000) return;
        eph_t model{};
        if(gps) {
            if(!decode_frame(p.data.data(),&model,nullptr,nullptr,nullptr)) return;
            // The PocketSDR decoder is configured for the April 2019 GPS era.
            // Restore times from the transmitted week independent of wall time.
            const int txWeek=2048+int(getbitu(p.data.data(),48,10));
            int decoded=0;
            (void)time2gpst(model.ttr,&decoded);
            const int multiple=txWeek-decoded;
            require(multiple%1024==0,"GPS week mismatch");
            model.week+=multiple;
            for(auto *t:{&model.toc,&model.toe,&model.ttr}) *t=timeadd(*t,multiple*604800.);
            model.sat=sat;
        } else {
            if(!decode_gal_inav(p.data.data(),&model,nullptr,nullptr,nullptr) || model.sat!=sat) return;
        }
        if(!(std::isfinite(model.A) && model.A>1e7 && model.A<5e7 && model.e>=0. && model.e<1.)) return;
        const auto& old=eph[index];
        if(old.sat && old.iode==model.iode && old.iodc==model.iodc &&
           timediff(old.toe,model.toe)==0. && timediff(old.toc,model.toc)==0. &&
           old.svh==model.svh && old.f0==model.f0 && old.f1==model.f1 && old.f2==model.f2) return;
        eph[index]=model;
        available[index]=ms;
        ++updates;
        Array pageTimes;
        for(int i=1;i<=(gps?3:5);++i) pageTimes.append(p.seen[i]);
        writeLine({{"kind","ephemeris"},{"sat",name},{"ms",ms},{"arc",arc},{"word_times_ms",pageTimes},
            {"iode",model.iode},{"iodc",model.iodc},{"health",model.svh},{"sva",model.sva},
            {"source",gps?"LNAV":"I/NAV"},{"toe",stamp(model.toe)},{"toc",stamp(model.toc)},
            {"ttr",stamp(model.ttr)},{"A",model.A},{"e",model.e},{"i0",model.i0},{"omega0",model.OMG0},
            {"omega",model.omg},{"m0",model.M0},{"delta_n",model.deln},{"omega_dot",model.OMGd},
            {"i_dot",model.idot},{"crc",model.crc},{"crs",model.crs},{"cuc",model.cuc},
            {"cus",model.cus},{"cic",model.cic},{"cis",model.cis},{"af0",model.f0},
            {"af1",model.f1},{"af2",model.f2},{"tgd_s",Array{model.tgd[0],model.tgd[1]}}});
    }
};
}
