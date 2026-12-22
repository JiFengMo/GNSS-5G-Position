#pragma once
#include "lane.hpp"
#include "common/clock.hpp"

namespace toa::desktop {
// Relate two terminal radios while GNSS keeps recording across several 5G
// trials. Never use computer wall time as proof of a shared PPS. The files
// inside each recording remain authoritative for overlap and missing samples.
class Association final: public QObject {
    Lane *cell,*sat;
    QTimer deadline;
    QString ready5,readySat,expected,dest;
    Object header;
    QJsonArray rounds,stamps;
    std::optional<qint64> offset;
    qint64 satHz=0,cellHz=0;
    bool active=false,physical=false,conflict=false;
    std::function<void(QString)> note;
    void finish(QString reason) {
        if(!active) return;
        active=false;deadline.stop();expected.clear();
        bool ok=physical && offset && !conflict && rounds.size()==3 && reason.isEmpty();
        auto record=header;
        record["rounds"]=rounds;
        record["unfinished"]=stamps;
        record["time_mapping_verified"]=ok;
        record["basis"]=physical?"dual_terminal_pps_and_brackets":"simulation";
        record["status"]=!physical?"simulation":ok?"consistent":conflict?"inconsistent":"unresolved";
        record["reason"]=reason;
        record["gnss_minus_terminal_s"]=ok?QJsonValue(QString::number(*offset)):QJsonValue::Null;
        record["maps_sample_overlap"]=false;
        record["finished_utc"]=nowUtc();
        try {
            saveNew(dest+"/time-link.json",record);
            if(ok) note(QString("两路终端 PPS 秒号已对应，GNSS − 5G 为 %1 s").arg(*offset));
            else if(physical) note("两路终端时标待核实，保留两路原始数据");
        } catch(const std::exception& e) {
            note("未能保存联合时标记录  "+QString::fromUtf8(e.what()));
        }
    }
    void query() {
        if(!active || !expected.isEmpty()) return;
        if(cell->run.stopping() || sat->run.stopping() || !cell->run.busy() || !sat->run.busy() ||
           cell->run.linkId!=header["link_5g"].toString() || sat->run.linkId!=header["link_gnss"].toString()) {
            finish("end_before_witness");return;
        }
        if(ready5!=cell->run.linkId || readySat!=sat->run.linkId) return;
        expected=newId();
        auto lane=stamps.size()==1?cell:sat;
        lane->run.send({{"op","stamp"},{"id",expected}},"terminal");
        deadline.start(600);
    }
    void accept(const Object& event) {
        deadline.stop();expected.clear();
        Object copy;
        for(const auto& k:{"id","tick","before_ns","after_ns","utc"}) copy[k]=event[k];
        copy["device"]=stamps.size()==1?"terminal":"gnss";
        stamps.append(copy);
        if(stamps.size()<3) {query();return;}
        qint64 a=integer(stamps.at(0).toObject(),"tick"),b=integer(stamps.at(1).toObject(),"tick");
        qint64 c=integer(stamps.at(2).toObject(),"tick");
        const auto value=bracketSeconds(a,b,c,satHz,cellHz);
        if(!value || (offset && offset!=value)) conflict=true;
        if(value && !offset) offset=value;
        rounds.append(Object{{"samples",stamps},{"inside",value.has_value()},
            {"offset_s",value?QJsonValue(QString::number(*value)):QJsonValue::Null}});
        stamps={};
        if(rounds.size()==3) {finish({});return;}
        const auto link=dest;
        QTimer::singleShot(55,this,[this,link]{if(link==dest) query();});
    }
public:
    Association(Lane* radio,Lane* gnss,std::function<void(QString)> logger)
        :cell(radio),sat(gnss),note(std::move(logger)) {
        deadline.setSingleShot(true);
        connect(&deadline,&QTimer::timeout,this,[this]{finish("timestamp_timeout");});
    }
    void begin(Lane* latest,bool real) {
        if(active) finish("superseded");
        dest=latest->run.folder;
        physical=real;offset.reset();rounds={};stamps={};conflict=false;expected.clear();
        satHz=sat->selected().master;
        cellHz=cell->selected().master;
        header={{"schema","toa-lab-association/v1"},{"link_5g",cell->run.linkId},
            {"link_gnss",sat->run.linkId},{"host_utc",nowUtc()},{"physical",physical},
            {"basis","overlapping_requests_only"},{"time_mapping_verified",false},
            {"gnss_master_hz",satHz},{"terminal_master_hz",cellHz}};
        saveNew(dest+"/association.json",header);
        active=true;
        if(!cell->terminal->enabled) { finish("no_local_terminal"); return; }
        query();
    }
    void observe(Lane* lane,const Object& row) {
        const auto type=row["type"].toString();
        const bool ready=lane->run.paired ? type=="pair_started" :
            type=="receiving" || (type=="armed" && lane->terminal->tx);
        if(ready) {
            (lane==sat?readySat:ready5)=lane->run.linkId;
            if(active) query();
        }
        if(!active) return;
        if(type=="result" || type=="pair_result" || type=="released") {
            finish("stream_ended");return;
        }
        if(type!="stamp" || expected.isEmpty() || row["id"]!=expected ||
           lane!=(stamps.size()==1?cell:sat) || (lane->run.paired && row["side"]!="terminal")) return;
        try { accept(row); }
        catch(const std::exception&) {finish("invalid_timestamp");}
    }
    void checkClosed() {
        if(active && (!cell->run.busy() || !sat->run.busy())) finish("worker_closed");
    }
};
} // namespace toa::desktop
