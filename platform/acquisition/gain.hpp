#pragma once
#include "common/store.hpp"
#include <optional>

namespace toa {
struct Adjustment {
    double db;
    QString origin;
};
// Evaluated on complete, post-transition time windows only. A user override
// latches manual mode. TX requests never pass through automatic control.
class GainControl {
public:
    explicit GainControl(const Options& options);
    void setMode(const QString& name);
    QString mode() const { return current; }
    int windowSamples() const;
    int settleSamples() const;
    std::optional<Adjustment> evaluate(const Levels& window, double actual);
    Object describe() const;
private:
    Profile p;
    QString current;
    int quiet=0, stable=0;
    bool sending;
};
void validateGain(const Options& o,double value);
} // namespace toa
