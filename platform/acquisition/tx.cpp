#include "tx.hpp"
#include "engine.hpp"
#include <QFileInfo>
#include <QDir>
#include <cmath>

namespace toa {
QByteArray Burst::csv() const {
    return QStringList{QString::number(ordinal),kind,QString::number(sfn),QString::number(slot),
        QString::number(tick),QString::number(cp),QString::number(count),QString::number(sent),
        QString::number(enqueue),QString::number(ack.code),QString::number(ack.tick),
        QString::number(gain,'f',2)}.join(',').toUtf8();
}
namespace {
constexpr auto rfHeader="index,sfn,slot,start_tick,wave_sample,planned_samples,sent_samples,enqueue_tick,ack_code,ack_tick,gain_hint_db";
Object loadWave(const Profile& p, const QString& path,bool full,QFile& file) {
    require(p.downlink() && !path.isEmpty(),"expected an OAI cycle manifest");
    const auto info=readJson(path);
    const auto dir=QFileInfo(path).absoluteDir();
    const auto periods=integer(info,"periods"),sfn=integer(info,"first_sfn");
    const auto gen=info["generator"].toObject();
    require(info["schema"]=="toa-lab-oai-wave/v1" && info["format"]=="sc16_le" &&
            gen["schema"]=="toa-lab-oai-build/v1" && gen["commit"]==info["commit"] &&
            info["commit"]=="3440c9a1c19ddf50df57e1eb3e6d418a20f1bef8" &&
            info["profile"]==p.id && integer(info,"sample_rate_hz")==p.rate &&
            integer(info,"tx_center_hz")==p.center && periods>0 && periods<=512 &&
            sfn>=0 && sfn<1024 && sfn%2==0 && (!full || (periods==512 && info["is_full_cycle"].toBool())),
            "unexpected or incomplete OAI waveform");
    const auto index=dir.filePath("slots.csv");
    auto pathIq=dir.filePath("wave.c16");
    require(!QFileInfo(pathIq).isSymLink() && !QFileInfo(index).isSymLink() &&
            integer(info,"bytes")==periods*p.period()*4 && QFileInfo(pathIq).size()==integer(info,"bytes") &&
            fileSha(index)==info["slots_sha256"].toString(),"bad OAI waveform size or slot digest");
    QFile slots(index);
    require(slots.open(QIODevice::ReadOnly) &&
        slots.readLine().trimmed()=="index,sfn,slot,virtual_tick,samples,peak","bad slot table");
    qint64 t=0,maxPeak=0;
    for(qint64 i=0;i<periods*40;++i) {
        auto row=slots.readLine(256).trimmed().split(',');
        require(row.size()==6,"missing OAI slot");
        qint64 v[6];
        for(int k=0;k<6;++k) {
            bool ok=false; v[k]=row[k].toLongLong(&ok);
            require(ok && v[k]>=0,"malformed OAI slot");
        }
        if(!i) t=v[3];
        require(v[0]==i && v[1]==(sfn+i/20)%1024 && v[2]==i%20 && v[3]-t==i*p.slot() &&
               v[4]==p.slot() && v[5]<=32768 && (i%10<4 || !v[5]) &&
               (i%40!=0 || v[5]>0) && (i%40!=3 || (v[5]>0)==(p.kind==Kind::Prs)),
               "unexpected SFN, slot, occupancy or timestamp");
        maxPeak=std::max(maxPeak,v[5]);
    }
    require(slots.atEnd() && maxPeak==integer(info,"peak"),"incorrect OAI cycle summary");
    file.setFileName(pathIq);
    require(file.open(QIODevice::ReadOnly) && file.size()==integer(info,"bytes") &&
        fileSha(pathIq)==info["wave_sha256"].toString(),"waveform digest mismatch");
    return info;
}
}
Object openVerifiedWave(const Profile& p,const QString& path,bool full,QFile& file) {
    return loadWave(p,path,full,file);
}
Object checkWave(const Profile& p,const QString& path,bool full) {
    QFile file;
    return loadWave(p,path,full,file);
}
TransmitLog::TransmitLog(const QString& dir,const Options& opts)
    :rows(dir+"/tx.csv"),rf(dir+"/rf-bursts.csv"),p(opts.p) {
    require(rows.open(QIODevice::WriteOnly|QIODevice::NewOnly),"cannot create TX index");
    writeLine(rows,txHeader);
    require(rows.flush(),"cannot flush TX index");
    if(p.kind==Kind::Srs) {
        waveform=srsBurst(p);
        digest=waveHash(waveform);
        QFile f(dir+"/srs.c16");
        require(f.open(QIODevice::WriteOnly|QIODevice::NewOnly),"cannot save SRS waveform");
        writeAll(f,reinterpret_cast<const char*>(waveform.data()),4*qint64(waveform.size()));
        require(f.flush(),"waveform flush failed");
        f.close();
        require(fileSha(f.fileName())==digest,"waveform hash mismatch");
    } else if(!opts.oaiConfig.isEmpty()) {
        const auto info=loadWave(p,opts.oaiConfig,opts.physical(),waveFile);
        require(rf.open(QIODevice::WriteOnly|QIODevice::NewOnly),"cannot open RF log");
        writeLine(rf,rfHeader);
        require(rf.flush(),"RF log header write failed");
        saveNew(dir+"/oai.json",info);
        firstSfn=int(integer(info,"first_sfn")); periods=int(integer(info,"periods"));
        digest=info["wave_sha256"].toString();
        cycle=reinterpret_cast<const IQ*>(waveFile.map(0,waveFile.size()));
        require(cycle,"cannot map OAI cycle");
    }
}
void TransmitLog::appendSlot(const Burst& b) {
    writeLine(rows,b.csv());
    require(rows.flush(),"TX log write failed");
    if(first<0) first=b.cp;
    last=b.cp;
    ++signalCount;
}
void TransmitLog::append(const Burst& b) {
    if(!cycle) appendSlot(b);
    else {
        writeLine(rf,QStringList{QString::number(b.ordinal),QString::number(b.sfn),QString::number(b.slot),
            QString::number(b.tick),QString::number(b.offset),QString::number(b.count),QString::number(b.sent),
            QString::number(b.enqueue),QString::number(b.ack.code),QString::number(b.ack.tick),
            QString::number(b.gain,'f',2)}.join(',').toUtf8());
        require(rf.flush(),"RF burst log write failed");
        if(b.ordinal%4==0) {
            const int n=p.kind==Kind::Prs?2:1;
            for(int j=0;j<n;++j) {
                auto row=b;
                row.ordinal=signalCount; row.kind=j?"prs":"ssb"; row.slot=j?3:0;
                row.tick=b.tick+row.slot*p.slot();
                row.cp=row.tick+(j?4*p.fft()+p.fft()*38/128:2*p.fft()+p.fft()*20/128);
                row.count=p.slot();
                row.sent=std::clamp(b.sent-row.slot*p.slot(),0,p.slot());
                appendSlot(row);
            }
        }
    }
    if(b.sent==b.count) ++accepted;
    if(b.ack.code==1) ++confirmed;
    else ++unacknowledged;
}
Object TransmitLog::summary() const {
    return {{"waveform_sha256",digest},{"signal_events",signalCount},
            {"accepted_bursts",accepted},{"acknowledged_bursts",confirmed},
            {"unacknowledged",unacknowledged},{"first_cp_tick",QString::number(first)},
            {"last_cp_tick",QString::number(last)}};
}
Object verifyTx(const QString& dir) {
    const auto m=readJson(dir+"/capture.json"),plan=readJson(dir+"/plan.json");
    require(m["schema"]=="toa-lab-capture/v1" && m["run_id"]==plan["run_id"] &&
            m["link_id"]==plan["link_id"] && m["source"]==plan["source"] &&
            m["direction"]=="tx" && plan["direction"]=="tx","TX identity mismatch");
    auto hashes=m["files"].toObject();
    for(const auto& name:{"plan.json","gain.csv","events.jsonl","tx.csv"})
        require(fileSha(dir+"/"+name)==hashes[name].toString(),"changed TX sidecar");
    const auto p=profile(plan["template"].toObject()["id"].toString());
    require(p.transmitter(plan["role"].toString()) && plan["template"].toObject()==p.describe() &&
        sha256(compact(p.describe()))==plan["template_sha256"].toString(),"unknown TX template");
    if(p.kind==Kind::Srs)
        require(fileSha(dir+"/srs.c16")==m["waveform_sha256"].toString() &&
            m["waveform_sha256"].toString()==waveHash(srsBurst(p)),"TX reference mismatch");
    QFile f(dir+"/tx.csv");
    require(f.open(QIODevice::ReadOnly) && f.readLine().trimmed()==txHeader,"invalid TX header");
    qint64 count=0,ok=0,ack=0,first=-1,previous=-1;
    const bool cycle=plan["oai_cycle"].toBool();
    const bool sim=plan["source"]=="sim";
    const bool srs=p.kind==Kind::Srs;
    require(sim || (cycle && p.downlink() && plan["source"]=="oai") ||
            (srs && !cycle && plan["source"]=="uhd"),"invalid backend");
    qint64 cycleFirst=-1,rfCount=0,rfAccepted=0,rfAck=0;
    int firstSfn=0,periods=0;
    if(cycle) {
        for(const auto& name:{"oai.json","rf-bursts.csv"})
            require(fileSha(dir+"/"+name)==hashes[name].toString(),"changed RF burst evidence");
        auto info=readJson(dir+"/oai.json");
        periods=int(integer(info,"periods")); firstSfn=int(integer(info,"first_sfn"));
        require(periods>=1 && periods<=512 && (sim || periods==512) && firstSfn>=0 &&
                firstSfn<1024 && firstSfn%2==0 && info["profile"]==p.id &&
                info["wave_sha256"]==m["waveform_sha256"],"incorrect OAI waveform provenance");
        QFile rf(dir+"/rf-bursts.csv");
        require(rf.open(QIODevice::ReadOnly) && rf.readLine().trimmed()==rfHeader,"bad RF burst table");
        while(!rf.atEnd()) {
            auto row=rf.readLine(512).trimmed().split(',');
            require(row.size()==11,"missing RF burst column");
            qint64 v[10]={};
            for(int k=0;k<10;++k) {
                bool good=false; v[k]=row[k].toLongLong(&good);
                require(good,"non-integer RF field");
            }
            if(!rfCount) cycleFirst=v[3];
            const auto group=rfCount%(4*periods);
            bool numeric=false;
            const double db=row[10].toDouble(&numeric);
            require(v[0]==rfCount && v[1]==(firstSfn+group/2)%1024 && v[2]==group%2*10 &&
                cycleFirst>=0 && cycleFirst%p.master==0 && v[3]-cycleFirst==rfCount*10*p.slot() &&
                v[4]==group*10*p.slot() && v[5]==5*p.slot() && v[6]>=0 && v[6]<=v[5] &&
                (sim || (v[7]>=0 && v[7]<v[3])) &&
                numeric && db>=0 && db<=70 && (v[8]!=1 || v[6]==v[5]),"incorrect RF burst");
            rfAccepted+=v[5]==v[6]; rfAck+=v[8]==1; ++rfCount;
        }
    }
    while(!f.atEnd()) {
        auto fields=f.readLine(1024).trimmed().split(',');
        require(fields.size()==12,"bad TX fields");
        qint64 v[11]={};
        for(int i=0;i<11;++i) if(i!=1) {
            bool good=false;
            v[i]=fields[i].toLongLong(&good);
            require(good,"non-integer TX field");
        }
        bool good=false;
        const double gain=fields[11].toDouble(&good);
        require(v[0]==count && v[2]>=0 && v[2]<1024 && v[4]>=0 && v[5]>previous &&
            v[6]>0 && v[7]>=0 && v[7]<=v[6] && good && gain>=0 && gain<=(srs?50:70),"invalid TX row");
        const bool prs=fields[1]=="prs";
        require((srs && fields[1]=="srs" && v[3]==8) ||
            (!srs && ((prs && p.kind==Kind::Prs && v[3]==3) || (fields[1]=="ssb" && v[3]==0))),
            "unexpected signal or slot");
        const auto delta=srs?p.slot()-p.fft()-p.cp():(prs?4*p.fft()+p.fft()*38/128:2*p.fft()+p.fft()*20/128);
        require(v[5]-v[4]==delta && v[6]==(srs?p.slot()+4*p.fft():p.slot()),"TX schedule mismatch");
        if(cycle) {
            const bool both=p.kind==Kind::Prs;
            const qint64 seq=both?count/2:count;
            require(prs==(both && count%2) && v[2]==(firstSfn+2*(seq%periods))%1024 &&
                    v[4]-cycleFirst==seq*p.period()+v[3]*p.slot(),"incorrect TX event association");
        }
        if(srs) require(v[4]%p.period()==8*p.slot() && (count==0 || v[5]-previous==p.period()) &&
            (sim || v[8]>=0) && (v[9]!=1 || v[7]==v[6]),"invalid SRS timing");
        if(!count) first=v[5];
        ++count; previous=v[5]; ok+=v[6]==v[7]; ack+=v[9]==1;
    }
    const auto bursts=cycle?rfCount:count;
    require((count>0 || m["state"]=="stopped" || m["state"]=="failed") &&
            (!cycle || count==((rfCount+3)/4)*(p.kind==Kind::Prs?2:1)) &&
            (!m.contains("signal_events") || integer(m,"signal_events")==count) &&
            integer(m,"accepted_bursts")== (cycle?rfAccepted:ok) &&
            integer(m,"acknowledged_bursts")== (cycle?rfAck:ack) &&
            integer(m,"first_cp_tick")==first && integer(m,"last_cp_tick")==previous,"TX summary mismatch");
    if(m["state"]=="completed") {
        require(ok==count && ack==count && (cycle?rfAck:ack)==bursts,"incomplete TX evidence");
        if(!sim) require(integer(plan,"target_samples")==bursts*(cycle?p.rate/200:p.period()),
            "scheduled TX duration mismatch");
    }
    return {{"type","verified"},{"run_id",m["run_id"]},{"source",plan["source"]},
            {"direction","tx"},{"events",count},{"bursts",bursts},
            {"acknowledged",cycle?rfAck:ack},{"state",m["state"]}};
}
} // namespace toa
