#pragma once
#include "common/profile.hpp"

namespace toa {
// Local metadata inventory. Never follows saved host paths or verifies IQ.
void listTrials(const QString& root,const Publish& publish);
}
