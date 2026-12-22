#pragma once
#include "profile.hpp"
#include <optional>
#include <cmath>

namespace toa {
// Local labels on the most recent PPS can differ by any integer number of
// seconds. A query to clock B was issued after A1 returned, and completed
// before the request to A2. Only a unique whole-second assignment within
// that interval is admissible. This never estimates a fractional delay.
inline std::optional<qint64> bracketSeconds(qint64 a1,qint64 b,qint64 a2,
                                           qint64 rateA,qint64 rateB) {
    if(rateA<1'000'000 || rateB<1'000'000 || rateA>100'000'000 || rateB>100'000'000 ||
       a1<0 || b<0 || a2<=a1 || (a2-a1)*1.L>=rateA/5.L) return {};
    // Remove the absolute seconds before multiplying. This stays exact even
    // for lengthy recordings on clocks with different tick frequencies.
    const qint64 start=(a1%rateA)*rateB;
    const qint64 stop=start+(a2-a1)*rateB;
    const qint64 other=(b%rateB)*rateA;
    const qint64 sec=rateA*rateB;
    const qint64 margin=rateA+rateB;
    for(int k=-1;k<=1;++k) {
        const qint64 stamp=other+k*sec;
        if(stamp>=start-margin && stamp<=stop+margin)
            return a1/rateA-b/rateB+k;
    }
    return {};
}
} // namespace toa
