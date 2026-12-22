// Private replay worker. UTF-8 JSON lines only. No network and no radios.
#include "position_math.hpp"
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QSet>
#include <iostream>
#include <memory>

using namespace navigation;
using Object=QJsonObject;
using Array=QJsonArray;
namespace {
void require(bool ok,const char *why) {
    if(!ok) throw std::invalid_argument(why);
}
Object parse(const std::string& s) {
    require(!s.empty() && s.size()<=1024*1024,"invalid line size");
    auto d=QJsonDocument::fromJson(QByteArray::fromStdString(s));
    require(d.isObject(),"invalid JSON object");
    return d.object();
}
double number(QJsonValue value,double lo,double hi) {
    const double v=value.toDouble(std::numeric_limits<double>::quiet_NaN());
    require(v>=lo && v<=hi,"number missing or out of range");
    return v;
}
Point point(QJsonValue value) {
    auto a=value.toArray();
    require(a.size()==3,"expected ENU triple");
    return {number(a[0],-1e8,1e8),number(a[1],-1e8,1e8),number(a[2],-1e8,1e8)};
}
Array triple(const Point& p) {return {p[0],p[1],p[2]};}
Configuration settings(const Object& d) {
    Configuration c;
    require(d["schema"]=="toa-position-input/v1","configuration required on first line");
    c.dims=d["dimensions"].toInt();
    require(c.dims==2 || c.dims==3,"need two or three dimensions");
    c.up=number(d["up_m"],-1e6,1e6);
    c.acceleration=number(d["accel_sd"],0,1e5);
    c.clockAcceleration=number(d["clock_accel_sd"],0,1e6);
    c.velocitySd=number(d["velocity_sd"],1.e-6,1e6);
    c.driftSd=number(d["drift_sd"],1.e-6,1e7);
    c.resetSeconds=number(d["reset_s"],.001,3600.);
    return c;
}
Observation observation(const Object& obj,bool satellite) {
    auto id=obj["id"].toString();
    require(!id.isEmpty() && id.size()<=64,"invalid source ID");
    Observation z;
    z.id=id.toStdString();
    z.satellite=satellite;
    if(satellite) {
        const QString known="CGE";
        const QString system=obj.contains("system")?obj["system"].toString():
            (known.contains(id.at(0))?id.left(1):QString("C"));
        require(system.size()==1 && known.contains(system) &&
                (!known.contains(id.at(0)) || id.startsWith(system)),"invalid constellation");
        z.system=system.at(0).toLatin1();
    }
    z.source=point(obj["enu"]);
    // Calibrated ground ranges can be negative due to error. Never censor by sign.
    z.value=number(obj["range_m"],satellite?1.e-9:-1.e9,1.e9);
    z.sd=number(obj["sigma_m"],1.e-6,1e6);
    return z;
}
Object report(const Configuration& c,const Estimate& result,const Observations& rows,bool dynamic) {
    Object out{{"status",QString::fromStdString(result.status)},{"valid",result.valid()},
               {"rows",int(rows.size())},{"iterations",result.iterations}};
    if(!result.valid() && result.status!="prediction_only") return out;
    const auto& x=result.state;
    const int n=c.size();
    Array sd;
    for(int j=0;j<(dynamic?2:1)*n;j++) sd.append(std::sqrt(result.covariance[j][j]));
    out.insert("enu",triple(location(c,x)));
    Object biases,drifts;
    for(int j=c.dims;j<n;j++) {
        const auto key=QString(QChar::fromLatin1(c.clocks.at(j-c.dims)));
        biases.insert(key,x[j]);
        if(dynamic) drifts.insert(key,x[n+j]);
    }
    out.insert("clock_order",QString::fromStdString(c.clocks));
    out.insert("clocks_m",biases);
    if(c.clocks.size()==1) out.insert("clock_m",x[c.dims]);
    out.insert("state_sd",sd);
    if(dynamic) {
        out.insert("velocity_mps",Array{x[n],x[n+1],c.dims==3?x[n+2]:0.});
        out.insert("clock_drifts_mps",drifts);
        if(c.clocks.size()==1) out.insert("clock_drift_mps",x[n+c.dims]);
    }
    Array residuals;
    double sq=0;
    for(const auto& row:rows) {
        Equation e;
        require(equation(c,x,row,e),"undefined final geometry");
        sq+=e.residual*e.residual;
        residuals.append(Object{{"id",QString::fromStdString(row.id)},{"residual_m",e.residual},
                                {"normalized",e.residual/row.sd}});
    }
    out.insert("residuals",residuals);
    if(!rows.empty()) out.insert("rms_m",std::sqrt(sq/rows.size()));
    return out;
}
struct Channel {
    Filter filter;
    Point seed;
    explicit Channel(Configuration c):filter(c),seed{} {}
    Estimate step(const Configuration& c,const Observations& rows,const Point& initial,
                  double dt,bool reset,Object& dest,const QString& label) {
        if(reset || dt>c.resetSeconds) seed=initial;
        auto solution=fit(c,rows,seed);
        if(solution.valid()) seed=location(c,solution.state);
        auto dynamic=filter.step(c,rows,solution,dt,reset);
        dest[label+"_wls"]=report(c,solution,rows,false);
        dest[label+"_ekf"]=report(filter.config(),dynamic,rows,true);
        return solution;
    }
};
}

int main(int argc,char **argv) {
    if(argc==2 && std::string(argv[1])=="--help") {
        std::cout<<"toa-position --stream < request.jsonl > states.jsonl\n";
        return 0;
    }
    try {
        require(argc==2 && std::string(argv[1])=="--stream","use --stream");
        std::string line;
        require(bool(std::getline(std::cin,line)),"missing configuration");
        const auto cfg=parse(line);
        auto c=settings(cfg);
        const auto initial=point(cfg["initial_enu"]);
        Channel gnss(c),combined(c),withoutArm(c);
        int count=0;
        while(std::getline(std::cin,line)) {
            const auto q=parse(line);
            require(q["index"].toInt(-1)==count && q["reset"].isBool() && q["satellites"].isArray(),
                    "invalid epoch index, reset flag or satellite list");
            const bool reset=q["reset"].toBool();
            const double dt=number(q["dt_s"],0,1.e9);
            require((dt==0)==reset && (count || reset),"nonmonotone epoch time");
            Observations rows;
            QSet<QString> ids;
            const auto sources=q["satellites"].toArray();
            require(sources.size()<=131,"too many satellites");
            for(const auto& r:sources) {
                const auto z=r.toObject();
                const auto id=z["id"].toString();
                require(!ids.contains(id),"duplicate satellite");
                ids.insert(id);
                rows.push_back(observation(z,true));
            }
            c.clocks.clear();
            for(char system:std::string("CGE"))
                if(std::any_of(rows.begin(),rows.end(),[&](const auto& z){return z.system==system;}))
                    c.clocks.push_back(system);
            Object answer{{"index",count},{"reset",reset || dt>c.resetSeconds},
                          {"systems",QString::fromStdString(c.clocks)},
                          {"satellites",int(rows.size())},{"nr",q["nr"].isObject()}};
            auto sat=gnss.step(c,rows,initial,dt,reset,answer,"gnss");
            if(sat.valid()) combined.seed=withoutArm.seed=location(c,sat.state);
            const Point init=sat.valid()?location(c,sat.state):initial;
            if(q.contains("nr")) {
                const auto row=q["nr"].toObject();
                require(!ids.contains(row["id"].toString()),"ambiguous ground ID");
                rows.push_back(observation(row,false));
            }
            combined.step(c,rows,init,dt,reset,answer,"joint");
            if(cfg["lever"].toBool()) {
                if(q.contains("nr")) rows.back().source=point(q["nr"].toObject()["uncorrected_enu"]);
                withoutArm.step(c,rows,init,dt,reset,answer,"without_arm");
            }
            std::cout<<QJsonDocument(answer).toJson(QJsonDocument::Compact).constData()<<'\n';
            require(bool(std::cout),"write failed");
            ++count;
        }
        require(std::cin.eof(),"input stopped early");
        std::cout<<"{\"complete\":"<<count<<"}\n"<<std::flush;
        require(bool(std::cout),"write failed");
        return 0;
    } catch(const std::exception& e) {
        std::cerr<<"Position solver: "<<e.what()<<'\n';
        return 2;
    }
}
