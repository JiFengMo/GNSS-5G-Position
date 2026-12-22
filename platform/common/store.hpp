#pragma once
#include "profile.hpp"
#include <QCryptographicHash>
#include <QFile>
#include <QJsonArray>
#include <QStorageInfo>
#include <memory>
#include <mutex>
#include <vector>

namespace toa {
struct IQ { qint16 i, q; };
static_assert(sizeof(IQ)==4 && Q_BYTE_ORDER==Q_LITTLE_ENDIAN,"little endian sc16 required");

struct Levels {
    int peak=0;
    qint64 clips=0, samples=0;
    long double energy=0;
    void add(const IQ* x, int n);
    void merge(const Levels& b);
    double rms() const;
    Object describe() const;
};
QString fileSha(const QString& name);
Object readJson(const QString& name);
void saveNew(const QString& name,const Object& obj);
void writeAll(QFileDevice& file,const char* data,qint64 bytes);
void writeLine(QFileDevice& file,const QByteArray& line);
qint64 spaceAvailable(const QString& path);
QString createRun(const Options& opts);
struct Journal {
    explicit Journal(const QString& folder,Publish pub);
    void event(Object o);
    void gain(const QString& origin, qint64 sample, qint64 tick, double requested, double actual,
              qint64 beforeNs,qint64 afterNs, qint64 endTick, const QString& status);
    void notify(Object o);
    void flush();
private:
    std::mutex mutex;
    QFile events,gains;
    Publish publish;
};

class StreamDigest;
class Recorder {
public:
    Recorder(const Options& options, const QString& dir, Journal& journal);
    ~Recorder();
    Levels append(const IQ* data, int n, qint64 tick, bool discontinuity);
    void close();
    qint64 count() const { return total; }
    qint64 dropped() const { return lost; }
    qint64 unknownGaps() const { return unknown; }
    int partCount() const { return int(parts.size())+(volume.isOpen()?1:0); }
    qint64 freeBytes() const { return available; }
    Object summary() const;
    Levels levels;
private:
    void rotate();
    void seal();
    void persist(const IQ* data,int n,qint64 tick,int partSegment);
    struct Pending { qint64 tick; int count,segment; };
    std::vector<IQ> memory;
    std::vector<Pending> pending;
    qint64 committed=0;
    const Options& o;
    QString folder;
    Journal& journal;
    QFile volume, blocks;
    QJsonArray parts;
    std::unique_ptr<StreamDigest> hash;
    qint64 total=0, first=0, next=0, lost=0, row=0, partSize=0;
    qint64 available=0, checkAt=0, partFirst=0, unknown=0;
    int segment=0;
    bool closed=false;
};
Object verifyRecording(const QString& path);
Object finishRun(const Options& o, const QString& folder, Journal& journal,
                 Object details, const QString& state, const QString& error={});
} // namespace toa
