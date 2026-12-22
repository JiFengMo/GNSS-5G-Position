#pragma once
#include <QByteArray>
#include <QJsonObject>
#include <QString>
#include <QVector>
#include <atomic>
#include <functional>
#include <limits>
#include <stdexcept>

namespace toa {
using Object = QJsonObject;
using Publish = std::function<void(const Object&)>;
inline void require(bool ok, const QString& why) {
    if (!ok) throw std::runtime_error(why.toUtf8().constData());
}
inline qint64 integer(const Object& obj, const QString& name) {
    auto v = obj.value(name);
    if (v.isString()) {
        bool ok = false;
        const auto s = v.toString();
        const auto n = s.toLongLong(&ok);
        require(ok && QString::number(n)==s, "invalid integer " + name);
        return n;
    }
    constexpr qint64 bad = std::numeric_limits<qint64>::min();
    const auto n = v.toInteger(bad);
    require(n!=bad, "missing integer " + name);
    return n;
}
QString nowUtc();
QString newId();
QString safeName(const QString& input);
QByteArray compact(const Object& obj);
Object json(const QByteArray& data);
QString sha256(const QByteArray& data);
enum class Kind { Ssb, Prs, Srs, Gnss };
struct Profile {
    QString id;
    Kind kind;
    int mhz, rb, rate, master, bandwidth;
    qint64 center, rxCenter;
    QString antenna;
    int tps() const { return master/rate; }
    bool gnss() const { return kind==Kind::Gnss; }
    bool downlink() const { return kind==Kind::Prs || kind==Kind::Ssb; }
    bool transmitter(const QString& role) const;
    int blockSamples() const { return 65536; }
    int period() const { return rate/50; }
    int fft() const { return gnss()? 0 : rate/30000; }
    int cp() const { return fft()*9/128; }
    int slot() const { return rate/2000; }
    Object describe() const;
};
const QVector<Profile>& profiles();
const Profile& profile(const QString& id);

struct Options {
    static constexpr int rawFrameDefault=256;
    Profile p=profile("prs20");
    QString role="terminal", source="sim", serial, root, project, point, runId, linkId;
    QString mode="manual", clock="common", input, session, oaiConfig;
    QString digitalWave;
    qint64 digitalDelay=-1;
    double distance=-1;
    double gain=20, seconds=2;
    qint64 maxTxSeconds=30;
    qint64 volumeBytes=1024LL*1024*1024*2;
    int queueBlocks=128;
    qint64 usbFrames=64;
    bool paced=true, arm=false, hold=false, buffered=false, activeWait=false;
    bool usbRaw=false, continuous=false;
    int heartbeatMs=0;
    qint64 dropAt=-1, dropSamples=0;
    bool tx() const { return p.transmitter(role); }
    bool physical() const { return source=="uhd" || source=="oai"; }
    double maxGain() const;
    qint64 samples() const;
    qint64 estimatedBytes() const;
    QString folder() const;
    Object describe() const;
    void validate(bool remoteLinux=false) const;
};
constexpr qint64 reserveBytes = 50'000'000'000LL;
constexpr qint64 marginBytes = 128LL*1024*1024;
} // namespace toa
