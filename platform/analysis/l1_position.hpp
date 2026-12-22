#pragma once
#include "l1_nav.hpp"

namespace wide {
constexpr Count WeekMs=604800000;
struct Position {
    Navigation nav;
    Count clock0=-1,clockAt=-1;
    int period,fs;
    double elevation;
    QString systems;
    Count epochs=0,fixes=0,observations=0;
    std::vector<ssat_t> status;
    Position(int step,int rate,double cut,QString sys):
        period(step),fs(rate),elevation(cut),systems(sys),status(MAXSAT) {}

    static bool valid(const Object& x) {
        return x["frame_sync"].toBool() && x["tow_flag"].toInt()==1 &&
            !x["tow_predicted"].toBool(true) && x["week"].toInt()>0 && x["tow_ms"].toInt()>=0;
    }
    static Count origin(const Object& x) {
        return integer(x,"week",1,8191)*WeekMs+integer(x,"tow_ms",0,WeekMs-1)-integer(x,"ms",0,INT64_C(1)<<42);
    }
    void anchor(Count ms,const Array& tracks) {
        if(clock0>=0) return;
        std::vector<Count> votes;
        for(const auto& entry:tracks) {
            const auto x=entry.toObject();
            if(valid(x) && systems.contains(x["sat"].toString().at(0))) votes.push_back(origin(x));
        }
        if(votes.size()<2) return;
        std::sort(votes.begin(),votes.end());
        // Do not interpret the unknown common epoch origin as a measured range.
        // Use a coarse initial 70 ms transit time, leaving clock bias in the SPP.
        if(votes.back()-votes.front()>100) return;
        clock0=votes[votes.size()/2]+70;
        clockAt=ms;
        writeLine({{"kind","time_anchor"},{"ms",ms},{"channels",int(votes.size())},{"week",clock0/WeekMs},
                   {"tow_ms",clock0%WeekMs},{"coarse_transit_ms",70}});
    }
    void epoch(Count ms,const Array& tracks) {
        ++epochs;
        anchor(ms,tracks);
        Object doc{{"kind","epoch"},{"ms",ms},{"sample",ms*(fs/1000)},{"supported",tracks.size()}};
        Array output;
        std::vector<obsd_t> obs;
        std::vector<int> indices;
        if(clock0>=0) {
            doc.insert("week",(clock0+ms)/WeekMs);
            doc.insert("tow_ms",(clock0+ms)%WeekMs);
        }
        const auto time=clock0<0?gtime_t{}:gpst2time(int((clock0+ms)/WeekMs),double((clock0+ms)%WeekMs)*.001);
        for(const auto& entry:tracks) {
            const Object x=entry.toObject();
            const auto name=x["sat"].toString();
            const int sat=sv(name);
            Object row=x;
            QString reason;
            if(!systems.contains(name[0])) reason="masked_system";
            else if(!valid(x)) reason="unconfirmed_time";
            else if(clock0<0) reason="no_epoch_anchor";
            else {
                const auto delta=clock0-origin(x);
                const bool gps=name[0]=='G';
                const double fd=number(x,"doppler_hz",-1e5,1e5);
                const double T=gps?.001:.004;
                // Same epoch convention as the pinned PocketSDR gen_prng:
                // time since the received code edge plus half a Doppler step.
                const double tau=delta*.001+number(x,"code_offset_s",-.01,.01)+.5*T*fd/FREQ1;
                if(!(tau>0 && tau<.167)) reason="inconsistent_transmit_time";
                else {
                    const double pseudorange=tau*CLIGHT;
                    row["pseudorange_m"]=pseudorange;
                    ++observations;
                    if(nav.available[sat-1]<0) reason="no_ephemeris";
                    else {
                        row["ephemeris_ms"]=nav.available[sat-1];
                        const auto& model=nav.eph[sat-1];
                        row["iode"]=model.iode;
                        row["health"]=model.svh;
                        row["group_delay_s"]=model.tgd[gps?0:1];
                        obsd_t datum{};
                        datum.sat=uint8_t(sat);
                        datum.time=time;
                        datum.rcv=1;
                        datum.code[0]=gps?CODE_L1C:CODE_L1B;
                        datum.P[0]=pseudorange;
                        datum.L[0]=number(x,"carrier_cycles",-1e14,1e14);
                        datum.D[0]=float(fd);
                        datum.SNR[0]=uint16_t(std::clamp<long>(std::lrint(
                            number(x,"cn0_dbhz",-1000.,1000.)/SNR_UNIT),0,65535));
                        datum.LLI[0]=uint8_t((x["lock_ms"].toInt()<=2000 ||
                            std::abs(x["phase_error_cycles"].toDouble())>.25?1:0) |
                            (x["frame_sync"].toBool() || x["secondary_sync"].toBool()?0:2));
                        row["lli"]=int(datum.LLI[0]);
                        obs.push_back(datum);
                        indices.push_back(int(output.size()));
                        reason="candidate";
                    }
                }
            }
            row["status"]=reason;
            row["used"]=false;
            output.append(row);
        }
        require(obs.size()<=MAXOBS,"too many L1 observations");
        const int n=int(obs.size());
        doc["candidates"]=n;
        if(n>0) {
            auto opt=prcopt_default;
            opt.navsys=SYS_GPS|SYS_GAL;
            opt.elmin=elevation*D2R;
            opt.ionoopt=IONOOPT_BRDC;
            opt.tropopt=TROPOPT_SAAS;
            opt.posopt[4]=0; // never run a second fit with an automatically removed satellite
            opt.err[1]=opt.err[2]=.015; // PocketSDR STD_ERR, err[0] is 100
            sol_t sol{};
            char why[1024]{};
            const bool ok=n>=4 && pntpos(obs.data(),n,nav.nav.get(),&opt,&sol,nullptr,status.data(),why);
            std::vector<double> xyz(6*n),clock(2*n),variance(n);
            std::vector<int> health(n);
            satposs(time,obs.data(),n,nav.nav.get(),EPHOPT_BRDC,xyz.data(),clock.data(),variance.data(),health.data());
            double llh[3]{};
            if(ok) ecef2pos(sol.rr,llh);
            bool gps=false,gal=false;
            Array used;
            for(int i=0;i<n;++i) {
                const int id=obs[i].sat;
                auto y=output[indices[i]].toObject();
                const auto& s=status[id-1];
                const auto name=y["sat"].toString();
                if(health[i]>=0 && norm(xyz.data()+6*i,3)>1e7) {
                    y["satellite_ecef_m"]=vec3(xyz.data()+6*i);
                    y["satellite_clock_s"]=clock[2*i];
                    y["satellite_velocity_m_s"]=vec3(xyz.data()+6*i+3);
                    y["satellite_drift_s_s"]=clock[2*i+1];
                }
                if(ok && s.vs) {
                    y["used"]=true;
                    y["status"]="used";
                    y["azimuth_deg"]=s.azel[0]*R2D;
                    y["elevation_deg"]=s.azel[1]*R2D;
                    y["residual_m"]=s.resp[0];
                    double ion=0.,trop=0.,vi=0.,vt=0.;
                    require(ionocorr(time,nav.nav.get(),id,llh,s.azel,opt.ionoopt,&ion,&vi)
                        && tropcorr(time,nav.nav.get(),llh,s.azel,opt.tropopt,&trop,&vt),
                        "cannot reproduce L1 atmospheric corrections");
                    y["ionosphere_m"]=ion;
                    y["troposphere_m"]=trop;
                    y["satellite_variance_m2"]=variance[i];
                    y["ionosphere_variance_m2"]=vi;
                    y["troposphere_variance_m2"]=vt;
                    gps|=name[0]=='G';
                    gal|=name[0]=='E';
                    used.append(name);
                } else if(!y.contains("satellite_ecef_m")) y["status"]="unusable_ephemeris";
                else if(ok) y["status"]="not_used";
                else y["status"]=n<4?"not_enough_satellites":"position_not_accepted";
                output[indices[i]]=y;
            }
            if(ok) {
                require(sol.ns>=4 && sol.ns==used.size() && std::isfinite(norm(sol.rr,3)),
                        "incorrect SPP receipt");
                ++fixes;
                doc["ecef_m"]=vec3(sol.rr);
                doc["llh"]=Array{llh[0]*R2D,llh[1]*R2D,llh[2]};
                doc["used"]=used;
                if(gps) doc["gps_clock_s"]=sol.dtr[0];
                if(gal) doc["galileo_clock_s"]=sol.dtr[0]+sol.dtr[2];
                if(gps && gal) doc["gal_minus_gps_s"]=sol.dtr[2];
                doc["gpst"]=stamp(timeadd(time,-sol.dtr[0]-(gps?0.:sol.dtr[2])));
                doc["status"]="ok";
            } else {
                doc["status"]=n<4?"not_enough_satellites":"position_not_accepted";
                if(why[0]) doc["reason"]=QString::fromLatin1(why);
            }
        } else doc["status"]=clock0<0?"no_epoch_anchor":"no_usable_observations";
        doc["ionosphere_model"]=norm(nav.nav->ion_gps,8)>0.?"gps_broadcast":"rtklib_default";
        doc["broadcast_ion_ms"]=nav.ionAt>=0?QJsonValue(nav.ionAt):QJsonValue(QJsonValue::Null);
        doc["observations"]=output;
        writeLine(doc);
    }
};
}

namespace wide {
inline Object readLine() {
    std::string s;
    require(bool(std::getline(std::cin,s)) && s.size()<=8*1024*1024,"missing or oversized L1 event");
    const auto doc=QJsonDocument::fromJson(QByteArray(s.data(),qsizetype(s.size())));
    require(doc.isObject(),"malformed L1 JSON event");
    return doc.object();
}

inline void solve(Arguments& args) {
    const auto systems=args.get("--systems","GE");
    const auto elevation=args.decimal("--elevation",5.,0.,89.);
    args.done();
    require(systems=="GE" || systems=="G" || systems=="E","choose G, E or GE");
    auto header=readLine();
    require(header["kind"]=="header" && header["schema"]=="toa-l1-track/v1" &&
            header["revision"]==TOA_POCKET_REVISION,"wrong L1 revision or input");
    const int rate=int(integer(header,"rate",4092000,16368000));
    require(rate==4092000 || rate==16368000,"unknown sample rate");
    const int period=int(integer(header,"period_ms",20,10000));
    const int phase=header.contains("phase_ms")?int(integer(header,"phase_ms",0,period-1)):0;
    require(period%4==0 && phase%4==0,"epoch interval");
    const auto n=integer(header,"samples",1,INT64_C(1)<<49);
    QSet<QString> seen;
    for(const auto& name:header["satellites"].toArray()) {
        satellite(name.toString());
        require(!seen.contains(name.toString()),"duplicate satellite");
        seen.insert(name.toString());
    }
    require(!seen.isEmpty(),"empty channels");
    header["schema"]="toa-l1-pvt/v1";
    header["systems"]=systems;
    header["elevation"]=elevation;
    header["gps_base_week"]=2048;
    writeLine(header);
    Position p(period,rate,elevation,systems);
    const int per=rate/1000;
    Count samples=0,next=phase;
    while(samples<n) {
        const auto block=readLine();
        const Count start=samples/per,chunk=std::min<Count>(n-samples,100*per);
        require(block["kind"]=="block" && integer(block,"ms",0,n)==start &&
                integer(block,"samples",1,100*per)==chunk && block["events"].isArray() &&
                block["tracks"].isArray(),"L1 block order");
        QMap<Count,Array> frames,tracks;
        auto validRow=[&](const Object& row) {
            const Count ms=integer(row,"ms",start,start+99);
            const auto name=row["sat"].toString();
            require(seen.contains(name) && ms*per<n,"unknown satellite or time");
            const int step=name[0]=='G'?1:4;
            require(ms%step==0 && (ms+2*step)*per<=n,"invalid track aperture");
            return ms;
        };
        for(const auto& v:block["events"].toArray()) {
            const auto e=v.toObject();
            const auto ms=validRow(e);
            if(e["kind"]=="frame") frames[ms].append(e);
        }
        for(const auto& v:block["tracks"].toArray()) {
            const auto row=v.toObject();
            const auto ms=validRow(row);
            require(ms%period==phase,"invalid epoch cadence");
            auto& group=tracks[ms];
            for(auto x:group)
                require(x.toObject()["sat"]!=row["sat"],"repeated track in epoch");
            group.append(row);
        }
        auto it=frames.begin();
        auto advance=[&](Count until) {
            for(;it!=frames.end() && it.key()<=until;++it) {
                for(const auto& e:it.value()) {
                    const auto obj=e.toObject();
                    if(systems.contains(obj["sat"].toString()[0])) p.nav.save(obj);
                }
            }
        };
        while(next<start+100 && next*per<n) {
            advance(next);
            p.epoch(next,tracks.value(next));
            next+=period;
        }
        advance(start+99);
        samples+=chunk;
    }
    const auto tail=readLine();
    require(tail["kind"]=="complete" && integer(tail,"samples",1,n)==n &&
            std::cin.peek()==EOF && !std::cin.bad(),"invalid L1 processing receipt");
    writeLine({{"kind","complete"},{"samples",n},{"epochs",p.epochs},{"fixes",p.fixes},
               {"observations",p.observations},{"ephemerides",p.nav.updates}});
    drain();
}
}
