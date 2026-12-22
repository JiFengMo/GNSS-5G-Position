#pragma once
#include "common/store.hpp"
#include <chrono>
#include <functional>
#include <memory>

namespace toa {
inline qint64 monoNs() {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(
        std::chrono::steady_clock::now().time_since_epoch()).count();
}
using Stopping=std::function<bool()>;
struct Packet {
    int count=0;
    qint64 tick=0;
    bool discontinuity=false;
    bool eof=false;
    int errorCode=0;
    bool outOfSequence=false;
    qint64 fullSeconds=0;
    double fractionalSeconds=0;
    bool eob=false;
};
struct Ack {
    int code=0;
    int channel=-1;
    qint64 tick=-1;
};
class Radio {
public:
    Radio(const Options& o,Journal& j,Stopping stop)
        :opt(o),log(j),stopping(std::move(stop)) {}
    virtual ~Radio()=default;
    virtual Object prepare()=0;
    virtual Object health()=0;
    virtual void finalReadback(double) {}
    virtual qint64 now()=0;
    virtual void simulationWindow(qint64,qint64) {
        throw std::runtime_error("simulation window on physical device");
    }
    virtual void begin(qint64 firstTick)=0;
    virtual Packet receive(IQ* data,int capacity)=0;
    virtual double gain(double db)=0;
    virtual int send(const IQ*,int,qint64) { throw std::runtime_error("not a transmitter"); }
    virtual Ack pollAck(double) { throw std::runtime_error("no TX status"); }
    virtual void close()=0;
protected:
    const Options& opt;
    Journal& log;
    Stopping stopping;
};
std::unique_ptr<Radio> makeGenerator(const Options& o,Journal& j,Stopping stop);
#ifdef TOA_UHD
std::unique_ptr<Radio> makeB210(const Options& o,Journal& j,Stopping stop);
QString runtimeVersion(bool raw=false);
Object usbInfo(bool raw);
Object findRadios();
#endif
} // namespace toa
