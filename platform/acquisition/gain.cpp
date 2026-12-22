#include "gain.hpp"
#include <algorithm>
#include <cmath>
namespace toa {
void validateGain(const Options& o,double v) {
    const auto scale=o.tx()?4.:1.;
    require(std::isfinite(v) && v>=0 && v<=o.maxGain() && v*scale==std::floor(v*scale),
            "gain outside permitted range or step");
}
GainControl::GainControl(const Options& o):p(o.p),sending(o.tx()) { setMode(o.mode); }
void GainControl::setMode(const QString& name) {
    require(name=="manual" || (!sending && (name=="track" || name=="tune")),"invalid gain mode");
    current=name; quiet=stable=0;
}
int GainControl::windowSamples() const { return p.rate/(p.gnss()?5:10); }
int GainControl::settleSamples() const { return p.rate/50; }
Object GainControl::describe() const {
    return {{"mode",current},{"version",1},{"window_samples",windowSamples()},
            {"settling_guard_samples",settleSamples()},{"target_dbfs",p.gnss()?-18:-9},
            {"metric",p.gnss()?"complex_rms":"max_abs_component"},
            {"stable_windows",3},{"increase_confirmations",2},
            {"max_increase_db",p.gnss()?2:4},{"max_decrease_db",p.gnss()?4:8}};
}
std::optional<Adjustment> GainControl::evaluate(const Levels& w,double actual) {
    if(current=="manual" || sending || w.samples<windowSamples()) return std::nullopt;
    // A disconnected or zero-filled stream is not evidence for raising gain.
    if(!w.peak || !std::isfinite(actual)) { stable=quiet=0; return std::nullopt; }
    const bool gnss=p.gnss();
    const double level=20.*std::log10((gnss?w.rms():w.peak)/32768.);
    const double target=gnss?-18.:-9.;
    const double tolerance=gnss?2.:3.;
    const bool overload=w.clips>0 || w.peak>=32000;
    int step=0;
    if(overload) step=gnss?-4:-8;
    else if(level>target+tolerance) step=std::max(gnss?-4:-8,int(std::round(target-level)));
    else if(level<target-tolerance) {
        if(++quiet<2) { stable=0; return std::nullopt; }
        step=std::min(gnss?2:4,int(std::round(target-level)));
    }
    quiet=0;
    if(!step) {
        if(++stable>=3 && current=="tune") current="manual";
        return std::nullopt;
    }
    stable=0;
    const double next=std::clamp(std::round(actual)+step,0.,76.);
    if(next==actual) return std::nullopt;
    return Adjustment{next,overload?"clip":current};
}
} // namespace toa
