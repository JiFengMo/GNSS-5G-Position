#pragma once
#include "common/store.hpp"
#include "drivers/radio.hpp"
#include <QDir>
#include <QProcess>
#include <QElapsedTimer>

namespace toa {
struct Endpoint {
    QString role,program;
    QStringList args;
    Options opts;
    Object describe() const;
};
struct PairPlan {
    Endpoint base,terminal;
    bool physical=false,remote=false;
    QString link,folder;
    Profile p;
    double duration=0;
    explicit PairPlan(const Object& job,bool armed);
    Object describe() const;
};
class Peer {
public:
    explicit Peer(const Endpoint& target):node(target){}
    const Endpoint& node;
    QProcess process;
    Object ready,first,primed,result,lastStamp;
    bool started=false,closed=false,exited=false,drained=false;
    qint64 pid=0;
    QString directory;
    quint64 edges=0;
    void launch(const QString& dir);
    void send(const Object& command);
    void poll(const Publish& pub);
    void shutdown(const Publish& pub);
private:
    QByteArray buffer;
    void accept(const Object& item);
};
} // namespace toa
