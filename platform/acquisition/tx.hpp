#pragma once
#include "drivers/radio.hpp"
#include "drivers/waveform.hpp"
#include <array>

namespace toa {
constexpr auto txHeader="index,signal,sfn,slot,start_tick,cp_tick,planned_samples,sent_samples,enqueue_tick,ack_code,ack_tick,gain_hint_db";
struct Burst {
    qint64 tick=0,cp=0,enqueue=-1,ordinal=0,offset=-1;
    QString kind;
    int sfn=0,slot=0,count=0,sent=0;
    double gain=0.;
    Ack ack;
    QByteArray csv() const;
};
struct TransmitLog {
    QFile rows,rf,waveFile;
    const IQ* cycle=nullptr;
    int firstSfn=0,periods=0;
    qint64 signalCount=0;
    Profile p;
    Samples waveform;
    QString digest;
    qint64 accepted=0,confirmed=0,first=-1,last=-1;
    int unacknowledged=0;
    explicit TransmitLog(const QString& dir,const Options& opts);
    void appendSlot(const Burst& b);
    void append(const Burst& b);
    Object summary() const;
};
Object checkWave(const Profile& p,const QString& path,bool full);
} // namespace toa
