#pragma once
#include "common/store.hpp"
#include <vector>
namespace toa {
constexpr int fixture_delay=9;
using Samples=std::vector<IQ>;
Object openVerifiedWave(const Profile&,const QString& path,bool full,QFile& file);
Samples srsBurst(const Profile& p);
QString waveHash(const Samples& samples);
Samples testPeriod(const Profile& p,bool withSignal=true);
} // namespace toa
