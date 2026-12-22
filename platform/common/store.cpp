#include "store.hpp"
#include "digest.hpp"
#include <QDir>
#include <QDateTime>
#include <QFileInfo>
#include <QJsonDocument>
#include <QScopeGuard>
#include <algorithm>
#include <cmath>

namespace toa {
namespace {
constexpr auto blockHeader="row,part,offset_bytes,sample,count,first_tick,segment";
void openNew(QFile& f,const QString& path,bool stream=false) {
    f.setFileName(path);
    auto flags=QIODevice::WriteOnly|QIODevice::NewOnly;
    if(stream) flags|=QIODevice::Unbuffered;
    if(!f.open(flags)) throw std::runtime_error((path+": "+f.errorString()).toStdString());
}
void flushFile(QFile& f) {
    if(!f.flush()) throw std::runtime_error(f.errorString().toStdString());
}
QString partName(int i) { return QString("iq-%1.c16").arg(i,6,10,QChar('0')); }
}
void Levels::add(const IQ* x,int n) {
    int top=0;
    qint64 saturated=0;
    quint64 sum=0;
    for(int k=0;k<n;k++) {
        const int a=x[k].i, b=x[k].q;
        top=std::max(top,std::max(std::abs(a),std::abs(b)));
        saturated+=((a==-32768)|(a==32767))+((b==-32768)|(b==32767));
        sum+=quint64(quint32(a*a)+quint32(b*b));
    }
    samples+=n; energy+=sum; clips+=saturated; peak=std::max(peak,top);
}
void Levels::merge(const Levels& other) {
    samples+=other.samples; energy+=other.energy; clips+=other.clips;
    peak=std::max(peak,other.peak);
}
double Levels::rms() const { return samples>0?std::sqrt(double(energy)/double(samples)):0.; }
Object Levels::describe() const {
    const double v=rms();
    return {{"peak",peak},{"rms",v},{"clipped_components",clips},
            {"clip_ratio",samples?clips/(2.*samples):0.},
            {"power_dbfs",v>0?QJsonValue(20*std::log10(v/32768.)):QJsonValue(QJsonValue::Null)}};
}
QString fileSha(const QString& name) {
    QFile f(name);
    require(f.open(QIODevice::ReadOnly),"cannot read "+name);
    QByteArray buf(1024*1024,Qt::Uninitialized);
    StreamDigest hash;
    while(true) {
        auto n=f.read(buf.data(),buf.size());
        require(n>=0,"hash read failed");
        if(!n) break;
        hash.add(buf.constData(),int(n));
    }
    return hash.finish();
}
Object readJson(const QString& name) {
    QFile f(name);
    require(f.open(QIODevice::ReadOnly),"cannot read "+name);
    return json(f.readAll());
}
void writeAll(QFileDevice& f,const char* p,qint64 size) {
    while(size>0) {
        const qint64 n=f.write(p,size);
        if(n<=0) throw std::runtime_error((f.fileName()+": "+f.errorString()).toStdString());
        size-=n; p+=n;
    }
}
void writeLine(QFileDevice& f,const QByteArray& line) {
    writeAll(f,line.constData(),line.size());
    writeAll(f,"\n",1);
}
void saveNew(const QString& name,const Object& o) {
    QFile f;
    openNew(f,name);
    writeLine(f,QJsonDocument(o).toJson(QJsonDocument::Indented));
    flushFile(f);
}
qint64 spaceAvailable(const QString& path) {
#ifdef _WIN32
    // QStorageInfo can reject a local SUBST drive. Query the actual directory
    // so the volume check also respects mount points and the user's quota.
    const auto folder=QDir::toNativeSeparators(QFileInfo(path).absoluteFilePath()).toStdWString();
    const auto directory=CreateFileW(folder.c_str(),FILE_READ_ATTRIBUTES,
        FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE,nullptr,OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS,nullptr);
    require(directory!=INVALID_HANDLE_VALUE,"cannot open output directory");
    auto release=qScopeGuard([&]{CloseHandle(directory);});
    std::wstring finalPath(32768,L'\0');
    const auto length=GetFinalPathNameByHandleW(directory,finalPath.data(),DWORD(finalPath.size()),0);
    require(length>0 && length<finalPath.size(),"cannot resolve output directory");
    std::wstring volume(32768,L'\0');
    require(GetVolumePathNameW(finalPath.c_str(),volume.data(),DWORD(volume.size())),
            "cannot resolve output volume");
    const auto drive=GetDriveTypeW(volume.c_str());
    require(drive==DRIVE_FIXED || drive==DRIVE_REMOVABLE || drive==DRIVE_RAMDISK,
            "choose a local writable volume");
    DWORD flags=0;
    require(GetVolumeInformationByHandleW(directory,nullptr,0,nullptr,nullptr,&flags,nullptr,0) &&
            !(flags&FILE_READ_ONLY_VOLUME),"output volume unavailable or read-only");
    ULARGE_INTEGER available{};
    require(GetDiskFreeSpaceExW(finalPath.c_str(),&available,nullptr,nullptr) &&
            available.QuadPart<=quint64(std::numeric_limits<qint64>::max()),
            "cannot query available disk space");
    return qint64(available.QuadPart);
#else
    QStorageInfo s(path);
    require(s.isValid() && s.isReady() && !s.isReadOnly() && s.bytesAvailable()>=0,
            "output storage unavailable");
    return s.bytesAvailable();
#endif
}
QString createRun(const Options& o) {
    o.validate();
    const auto folder=o.folder();
    const auto parent=QFileInfo(folder).absolutePath();
    require(QDir().mkpath(parent),"cannot create output directory");
    const qint64 required=o.estimatedBytes();
    const qint64 free=spaceAvailable(parent);
    require(free>=reserveBytes+marginBytes && required<=free-reserveBytes-marginBytes,
            "insufficient space with 50 GB reserve");
    require(QDir().mkdir(folder),"run directory already exists or not writable: "+folder);
    auto plan=o.describe();
    plan.insert("utc",nowUtc());
    saveNew(folder+"/plan.json",plan);
    return folder;
}
Journal::Journal(const QString& path,Publish pub):publish(std::move(pub)) {
    openNew(events,path+"/events.jsonl");
    openNew(gains,path+"/gain.csv");
    writeLine(gains,"utc,origin,sample,device_tick,requested_db,actual_db,host_before_ns,host_after_ns,end_tick,status");
    flushFile(gains);
}
void Journal::notify(Object o) {
    if(publish) publish(o);
}
void Journal::event(Object o) {
    o.insert("utc",nowUtc());
    {
        std::lock_guard<std::mutex> guard(mutex);
        writeLine(events,compact(o));
        flushFile(events);
    }
    notify(o);
}
void Journal::gain(const QString& origin,qint64 sample,qint64 tick,double requested,double actual,
                   qint64 beforeNs,qint64 afterNs,qint64 endTick,const QString& status) {
    auto line=QStringList{nowUtc(),origin,QString::number(sample),QString::number(tick),
        QString::number(requested,'f',2),QString::number(actual,'f',2),QString::number(beforeNs),
        QString::number(afterNs),QString::number(endTick),status}.join(',');
    {
        std::lock_guard<std::mutex> guard(mutex);
        writeLine(gains,line.toUtf8());
        flushFile(gains);
    }
    notify({{"type","gain"},{"request",requested},{"gain_db",actual},{"status",status},
            {"origin",origin},{"sample",QString::number(sample)}});
}
void Journal::flush() {
    std::lock_guard<std::mutex> guard(mutex);
    flushFile(events); flushFile(gains);
}
Recorder::Recorder(const Options& options,const QString& dir,Journal& j)
    : o(options),folder(dir),journal(j) {
    openNew(blocks,folder+"/blocks.csv");
    writeLine(blocks,blockHeader);
    flushFile(blocks);
    available=spaceAvailable(folder);
    if(o.buffered) {
        require(o.samples()>0 && o.samples()<=134217728,"invalid staging bound");
        memory.resize(size_t(o.samples()));
        pending.reserve(size_t(o.samples()/o.p.blockSamples()+32));
    }
}
Recorder::~Recorder() = default;
void Recorder::rotate() {
    seal();
    hash=std::make_unique<StreamDigest>();
    openNew(volume,folder+"/"+partName(parts.size()),true);
    partFirst=committed;
    partSize=0;
}
void Recorder::seal() {
    if(!volume.isOpen()) return;
    flushFile(volume); flushFile(blocks);
    require(volume.size()==partSize,"volume length mismatch");
    volume.close();
    const Object info{{"file",partName(parts.size())},{"bytes",QString::number(partSize)},
                      {"first_sample",QString::number(partFirst)},{"sha256",hash->finish()}};
    parts.append(info);
    journal.event({{"type","part"},{"entry",info}});
    hash.reset();
}
Levels Recorder::append(const IQ* data,int n,qint64 tick,bool discontinuity) {
    Levels block;
    require(!closed && n>0 && n<=o.p.blockSamples() && tick>=0 &&
            tick<=std::numeric_limits<qint64>::max()-qint64(n)*o.p.tps(),"invalid sample block");
    if(total==0) first=tick;
    if(total && (discontinuity || tick!=next)) {
        const auto gap=tick-next;
        const bool known=gap>0 && gap%o.p.tps()==0;
        if(known) lost+=gap/o.p.tps();
        else unknown++;
        ++segment;
        journal.event({{"type","gap"},{"sample",QString::number(total)},{"segment",segment},
            {"expected_tick",QString::number(next)},{"actual_tick",QString::number(tick)},
            {"lost_samples",known?QJsonValue(QString::number(gap/o.p.tps())):QJsonValue(QJsonValue::Null)},
            {"driver_event",discontinuity}});
    }
    block.add(data,n);
    if(o.buffered) {
        require(total+n<=o.samples() && pending.size()<1048576,"staging capacity exceeded");
        std::copy_n(data,n,memory.data()+total);
        pending.push_back({tick,n,segment});
    } else persist(data,n,tick,segment);
    total+=n;
    next=tick+qint64(n)*o.p.tps();
    levels.merge(block);
    return block;
}
void Recorder::persist(const IQ* data,int n,qint64 tick,int partSegment) {
    while(n>0) {
        if(committed>=checkAt) {
            available=spaceAvailable(folder);
            require(available>=reserveBytes+marginBytes,"storage reserve reached");
            checkAt=committed+8*1024*1024; // 32 MiB between free-space checks
            flushFile(blocks);
        }
        if(!volume.isOpen() || partSize==o.volumeBytes) rotate();
        const int chunk=int(std::min<qint64>(n,(o.volumeBytes-partSize)/4));
        const int bytes=chunk*4;
        auto raw=reinterpret_cast<const char*>(data);
        writeAll(volume,raw,bytes);
        hash->add(raw,bytes);
        writeLine(blocks,QByteArray::number(row)+','+QByteArray::number(parts.size())+','+
            QByteArray::number(partSize)+','+QByteArray::number(committed)+','+QByteArray::number(chunk)+','+
            QByteArray::number(tick)+','+QByteArray::number(partSegment));
        ++row;
        committed+=chunk; partSize+=bytes; tick+=qint64(chunk)*o.p.tps();
        n-=chunk; data+=chunk;
    }
}
void Recorder::close() {
    if(closed) return;
    closed=true;
    if(o.buffered && !pending.empty()) {
        journal.event({{"type","saving"},{"buffered_samples",QString::number(total)}});
        for(const auto& item:pending)
            persist(memory.data()+committed,item.count,item.tick,item.segment);
        pending.clear();
    }
    seal();
    flushFile(blocks); blocks.close();
    require(total==committed,"uncommitted IQ");
}
Object Recorder::summary() const {
    return {{"parts",parts},{"samples",QString::number(total)},{"first_tick",QString::number(first)},
            {"persisted_samples",QString::number(committed)},
            {"end_tick_exclusive",QString::number(next)},{"rows",row},{"segments",total?segment+1:0},
            {"known_lost_samples",QString::number(lost)},{"unknown_gap_count",unknown},
            {"continuous",total>0 && segment==0},{"levels",levels.describe()}};
}
Object finishRun(const Options& o, const QString& folder, Journal& journal,
                 Object details, const QString& state, const QString& error) {
    journal.event({{"type","ending"},{"state",state},{"error",error}});
    journal.flush();
    Object hashes;
    for(const auto& name:QStringList{"plan.json","events.jsonl","gain.csv",o.tx()?"tx.csv":"blocks.csv"}) {
        const auto path=folder+"/"+name;
        if(QFileInfo(path).isFile()) hashes.insert(name,fileSha(path));
        else require(state=="failed","missing sidecar "+name);
    }
    for(const auto& name:{"srs.c16","oai.json","rf-bursts.csv","transport.csv","levels.csv"}) {
        const auto path=folder+"/"+name;
        if(QFileInfo(path).isFile()) hashes.insert(name,fileSha(path));
    }
    details.insert("files",hashes);
    details.insert("schema","toa-lab-capture/v1");
    details.insert("source",o.source);
    details.insert("direction",o.tx()?"tx":"rx");
    details.insert("run_id",o.runId);
    details.insert("link_id",o.linkId);
    details.insert("state",state);
    details.insert("closed_utc",nowUtc());
    if(!error.isEmpty()) details.insert("error",error);
    saveNew(folder+"/capture.json",details);
    return details;
}
Object verifyRecording(const QString& folder) {
    auto m=readJson(folder+"/capture.json");
    const auto plan=readJson(folder+"/plan.json");
    require(m["schema"]=="toa-lab-capture/v1" && m["run_id"]==plan["run_id"] &&
            m["link_id"]==plan["link_id"] && m["source"]==plan["source"],"wrong run identity");
    const auto hashes=m["files"].toObject();
    if(m.contains("level_windows") || hashes.contains("levels.csv"))
        require(fileSha(folder+"/levels.csv")==hashes["levels.csv"].toString(),"changed level trace");
    if(hashes.contains("transport.csv"))
        require(fileSha(folder+"/transport.csv")==hashes["transport.csv"].toString(),"changed RX transport trace");
    for(const auto& name:{"plan.json","gain.csv","events.jsonl","blocks.csv"})
        require(fileSha(folder+"/"+name)==hashes[name].toString(),"changed capture sidecar");
    const auto p=profile(plan["template"].toObject()["id"].toString());
    require(plan["template"].toObject()==p.describe() && sha256(compact(p.describe()))==plan["template_sha256"].toString(),
            "unrecognized template");
    require(!p.transmitter(plan["role"].toString()),"expected RX capture");
    auto parts=m["parts"].toArray();
    require(!parts.isEmpty(),"no data");
    qint64 size=0;
    for(int i=0;i<parts.size();++i) {
        const auto part=parts[i].toObject();
        const auto path=folder+"/"+partName(i);
        const auto bytes=integer(part,"bytes");
        require(part["file"]==partName(i) && !QFileInfo(path).isSymLink() && bytes>0 && bytes%4==0 &&
                bytes==QFileInfo(path).size() && integer(part,"first_sample")==size &&
                fileSha(path)==part["sha256"].toString(),"volume verification failed");
        size+=bytes/4;
    }
    QFile blocks(folder+"/blocks.csv");
    require(blocks.open(QIODevice::ReadOnly) && blocks.readLine().trimmed()==blockHeader,"bad index header");
    qint64 num=0, sample=0, next=integer(m,"first_tick"), offset=0, lost=0, unknown=0;
    int segment=0,part=0;
    while(!blocks.atEnd()) {
        const auto values=blocks.readLine(512).trimmed().split(',');
        require(values.size()==7 && part<parts.size(),"malformed block row");
        qint64 r[7];
        for(int i=0;i<7;i++) {
            bool ok=false;
            r[i]=values[i].toLongLong(&ok);
            require(ok && r[i]>=0,"invalid block integer");
        }
        require(r[0]==num && r[1]==part && r[2]==offset && r[3]==sample && r[4]>0 &&
                r[4]<=p.blockSamples() && r[5]<=std::numeric_limits<qint64>::max()-r[4]*p.tps(),
                "incorrect block range");
        if(r[6]==segment+1 && sample>0) {
            const auto gap=r[5]-next;
            if(gap>0 && gap%p.tps()==0) lost+=gap/p.tps();
            else unknown++;
            ++segment;
        } else require(r[6]==segment && r[5]==next,"unreported time discontinuity");
        ++num; sample+=r[4]; next=r[5]+r[4]*p.tps(); offset+=4*r[4];
        const auto length=integer(parts[part].toObject(),"bytes");
        require(offset<=length,"block outside volume");
        if(offset==length) { ++part; offset=0; }
    }
    require(num==integer(m,"rows") && sample==size && size==integer(m,"samples") &&
            part==parts.size() && !offset && next==integer(m,"end_tick_exclusive") &&
            integer(m,"segments")==segment+1 && integer(m,"known_lost_samples")==lost &&
            integer(m,"unknown_gap_count")==unknown && m["continuous"].toBool()==(segment==0),
            "recording summary mismatch");
    return {{"type","verified"},{"run_id",m["run_id"]},{"source",plan["source"]},
            {"samples",QString::number(size)},{"parts",part},{"segments",segment+1},
            {"state",m["state"]},{"continuous",segment==0}};
}
} // namespace toa
