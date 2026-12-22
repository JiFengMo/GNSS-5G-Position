#include "profile.hpp"
#include <QCryptographicHash>
#include <QDateTime>
#include <QDir>
#include <QJsonDocument>
#include <QRegularExpression>
#include <QUuid>
#include <cmath>

namespace toa {
QString nowUtc() { return QDateTime::currentDateTimeUtc().toString(Qt::ISODateWithMs); }
QString newId() { return QUuid::createUuid().toString(QUuid::Id128); }
QString safeName(const QString& s) {
    static const QRegularExpression forbidden(R"([\\/:*?"<>|\x00-\x1f])");
    static const QRegularExpression reserved("^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\\.|$)",QRegularExpression::CaseInsensitiveOption);
    require(!s.isEmpty() && s.size()<=60 && !forbidden.match(s).hasMatch() &&
            !reserved.match(s).hasMatch() && !s.endsWith('.') && s.trimmed()==s,
            "invalid folder name: "+s);
    return s;
}
QByteArray compact(const Object& obj) { return QJsonDocument(obj).toJson(QJsonDocument::Compact); }
Object json(const QByteArray& data) {
    QJsonParseError e;
    const auto doc=QJsonDocument::fromJson(data,&e);
    require(e.error==QJsonParseError::NoError && doc.isObject(),"expected JSON object");
    return doc.object();
}
QString sha256(const QByteArray& bytes) {
    return QString::fromLatin1(QCryptographicHash::hash(bytes,QCryptographicHash::Sha256).toHex());
}
const QVector<Profile>& profiles() {
    static const QVector<Profile> all {
        {"ssb20", Kind::Ssb,20,20,30720000,30720000,20000000,3604860000LL,3604800000LL,"TX/RX"},
        {"prs20", Kind::Prs,20,48,30720000,30720000,20000000,3604860000LL,3604800000LL,"TX/RX"},
        {"prs40", Kind::Prs,40,104,46080000,46080000,40000000,3604800000LL,3604800000LL,"TX/RX"},
        {"srs20", Kind::Srs,20,48,30720000,30720000,20000000,3604860000LL,3604860000LL,"TX/RX"},
        {"srs40", Kind::Srs,40,104,46080000,46080000,40000000,3604800000LL,3604800000LL,"TX/RX"},
        {"ssb40", Kind::Ssb,40,20,46080000,46080000,40000000,3604800000LL,3604800000LL,"TX/RX"},
        {"gnss-l1", Kind::Gnss,0,0,16368000,32736000,15000000,1575420000LL,1575420000LL,"RX2"},
        {"gnss-b1c", Kind::Gnss,0,0,4092000,32736000,4000000,1575420000LL,1575420000LL,"RX2"}
    };
    return all;
}
const Profile& profile(const QString& id) {
    for (const auto& p:profiles()) if (p.id==id) return p;
    throw std::invalid_argument("unknown template");
}
bool Profile::transmitter(const QString& role) const {
    require(role=="terminal" || role=="base","role must be terminal or base");
    require(!gnss() || role=="terminal","GNSS is terminal RX only");
    return downlink()?role=="base":(kind==Kind::Srs && role=="terminal");
}
Object Profile::describe() const {
    Object r{{"id",id},{"version",1},{"carrier_mhz",mhz},{"rb",rb},
             {"sample_rate_hz",rate},{"master_clock_hz",master},{"bandwidth_hz",bandwidth},
             {"tx_center_hz",gnss()?0:center},{"rx_center_hz",rxCenter},{"antenna",antenna},
             {"ticks_per_sample",tps()},{"format","sc16_le"}};
    if(!gnss()) {
        const int grid=mhz==40?106:51;
        r.insert("nr",Object{{"fft",fft()},{"scs_hz",30000},{"cp",cp()},{"long_cp",fft()*11/128},
            {"period_samples",period()},{"carrier_rb",grid},{"point_a_hz",center-6*grid*30000LL},
            {"slot_samples",slot()},{"ssb_cp",fft()*2+fft()*20/128},{"pci",0}});
        if(kind==Kind::Prs) r.insert("pilot",Object{{"id",37},{"comb",4},{"slot",3},{"symbol",4},
            {"symbols",4},{"first_rb",1},{"q",mhz==40?153:184},{"cp_offset",fft()*4+fft()*38/128}});
        if(kind==Kind::Srs) r.insert("pilot",Object{{"id",84},{"comb",2},{"slot",8},{"symbol",13},
            {"symbols",1},{"first_rb",1},{"c_srs",mhz==40?25:12},{"b_srs",0},
            {"cp_offset",slot()-fft()-cp()},{"root",mhz==40?499:228}});
    } else r.insert("band",id=="gnss-l1"?"BDS B1C / GPS L1 C/A / Galileo E1":"BDS B1C");
    return r;
}
double Options::maxGain() const { return tx()?(role=="base"?70.:50.):76.; }
qint64 Options::samples() const { return seconds>0?std::llround(seconds*p.rate):0; }
qint64 Options::estimatedBytes() const {
    // Include per-call transport logs, burst tables and controller receipts.
    // Zero duration RX is budgeted incrementally by the writer.
    return (tx()?0:samples()*4)+qint64(std::ceil(seconds))*(tx()?64:256)*1024;
}
QString Options::folder() const {
    const auto day=QDate::currentDate().toString(Qt::ISODate);
    return QDir(root).absoluteFilePath(QStringList{safeName(project),day,safeName(point),p.id,
        role+"-"+safeName(runId)}.join('/'));
}
Object Options::describe() const {
    const auto templateInfo=p.describe();
    return {{"schema","toa-lab-plan/v1"},{"version",TOA_VERSION},{"run_id",runId},{"link_id",linkId},
            {"role",role},{"direction",tx()?"tx":"rx"},{"source",source},{"serial",serial},
            {"physical",physical()},{"project",project},{"point",point},{"template",templateInfo},
            {"template_sha256",sha256(compact(templateInfo))},{"gain_db",gain},{"gain_mode",mode},
            {"clock_mode",clock},{"duration_s",seconds},{"target_samples",QString::number(samples())},
            {"max_tx_s",tx()?QJsonValue(maxTxSeconds):QJsonValue(QJsonValue::Null)},
            {"build_tx_limit_s",TOA_TX_HARD_LIMIT},
            {"estimated_bytes",QString::number(estimatedBytes())},
            {"volume_bytes",QString::number(volumeBytes)},{"queue_blocks",queueBlocks},
            {"write_policy",tx()?"no_iq":(buffered?"memory":"stream")},
            {"writer_wait",tx()?"none":(activeWait?"active":"sleep")},
            {"usb_transport",usbRaw?"winusb-raw":"system"},
            {"requested_recv_frames",!tx() && physical()?QJsonValue(usbFrames):QJsonValue(QJsonValue::Null)},
            {"rx_policy",tx()?"none":(continuous?"continuous":"auto")},
            {"block_samples",p.blockSamples()},{"reserve_bytes",QString::number(reserveBytes)},
            {"distance_m",distance<0?QJsonValue(QJsonValue::Null):QJsonValue(distance)},
            {"session",session},{"hold",hold},{"heartbeat_ms",heartbeatMs},{"oai_cycle",!oaiConfig.isEmpty()},
            {"digital_downlink",!digitalWave.isEmpty()},
            {"digital_delay_samples",digitalDelay<0?QJsonValue(QJsonValue::Null):QJsonValue(digitalDelay)},
            {"input",input},{"paced",paced},{"sim_gap_at",dropAt},{"sim_gap_samples",dropSamples}};
}
void Options::validate(bool remoteLinux) const {
    const auto& known=profile(p.id);
    require(known.describe()==p.describe() && p.kind==known.kind,"template mismatch");
    const bool sending=tx();
    require(!root.isEmpty() && !QDir::fromNativeSeparators(root).startsWith("//"),"choose a local data directory");
    safeName(project); safeName(point);
    const QRegularExpression id("^[a-f0-9]{32}$");
    require(id.match(runId).hasMatch() && id.match(linkId).hasMatch(),"invalid experiment ID");
    require(source=="sim" || source=="file" || physical(),"unknown source");
    require((source=="file")==!input.isEmpty() && !(source=="file" && sending),"file mode is receive-only and requires input");
    require(source!="file" || mode=="manual","replay has immutable digital samples");
    require((source!="oai" || !oaiConfig.isEmpty()) &&
            (oaiConfig.isEmpty() || ((source=="oai" || source=="sim") && sending && p.downlink())),
            "specify the OAI cycle only for downlink TX");
    require(!QDir::fromNativeSeparators(oaiConfig).startsWith("//"),"local waveforms only");
    require((digitalWave.isEmpty() && digitalDelay==-1) ||
            (!digitalWave.isEmpty() && !QDir::fromNativeSeparators(digitalWave).startsWith("//") &&
             source=="sim" && p.downlink() && !sending && hold && digitalDelay>=0 &&
             digitalDelay<=p.rate/20000),"digital downlink requires a paired local simulation and 0 to 50 us delay");
#ifdef _WIN32
    require(source!="oai" || remoteLinux,"use a Linux base station for the OAI transmitter");
#else
    (void)remoteLinux;
#endif
    require(heartbeatMs==0 || (heartbeatMs>=500 && heartbeatMs<=15000),"invalid heartbeat interval");
    require(session.size()<=240 && std::isfinite(distance) &&
            (distance==-1 || (distance>=0 && distance<=1e9)),"invalid notes or distance");
    require(!QDir::fromNativeSeparators(input).startsWith("//"),"local input only");
    require(!physical() || (arm && QRegularExpression("^[A-Za-z0-9]{3,32}$").match(serial).hasMatch()),
            "real hardware requires explicit confirmation and serial");
    require(physical() || !arm,"cannot arm software fixtures");
    require(!physical() || (source=="oai")== (p.downlink() && sending),"downlink TX requires OAI");
    require(!physical() || paced,"hardware capture cannot be accelerated");
    require(clock=="common" || clock=="separate","choose common or separate external reference");
    require(mode=="manual" || (!sending && (mode=="tune" || mode=="track")),"invalid gain mode");
    const double steps=gain*(sending?4.:1.);
    require(std::isfinite(gain) && gain>=0 && gain<=maxGain() && steps==std::floor(steps),"gain range or step invalid");
    require(std::isfinite(seconds) && seconds>=0 && seconds<1e8 &&
            (seconds==0 || samples()>0),"invalid duration");
    require(!buffered || (!sending && samples()>0 && samples()<=134217728),
            "memory staging is RX only, up to 512 MiB, bounded duration required");
    require(!activeWait || !sending,"active queue polling is for RX only");
    require(!continuous || !sending,"continuous receive policy is RX only");
    require(usbFrames==64 || (usbRaw && (usbFrames==128 || usbFrames==256 || usbFrames==512)),
            "select 64, 128, 256 or 512 WinUSB receive frames");
#ifdef _WIN32
    require(!usbRaw || (!sending && !remoteLinux && source=="uhd" && !p.gnss()),
            "RAW_IO is limited to local Windows 5G B210 RX");
#else
    require(!usbRaw,"RAW_IO needs a Windows 5G B210 receiver");
#endif
    require(queueBlocks>=4 && queueBlocks<=1024 && volumeBytes>=4096 && volumeBytes%(4)==0 &&
            volumeBytes<=qint64(1024)*1024*1024*1024,"invalid buffer or volume size");
    require((dropAt==-1 && dropSamples==0) || (source=="sim" && !sending && dropAt>0 &&
            dropSamples>0 && dropSamples<=p.rate && dropAt<((qint64(1)<<60)/p.tps())),"invalid simulated gap");
    require(maxTxSeconds>=1 && maxTxSeconds<=86400,"invalid site TX limit (1..86400 s)");
    if(sending) {
        require(!physical() || seconds<=TOA_TX_HARD_LIMIT,"TX duration exceeds site build limit");
        require(seconds>=.02 && seconds<=maxTxSeconds,"TX duration outside configured limit");
        require(samples()%p.period()==0 && std::abs(std::round(seconds*50)-seconds*50)<1e-8,
                "TX duration must be a multiple of 20 ms");
    }
}
} // namespace toa
