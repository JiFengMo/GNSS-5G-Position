#pragma once

#include "nr_pos_types.h"
#include <stddef.h>

#define NR_SSB_LPF_RADIUS 64

/* At 15.36 MS/s, zero-offset SSB. Supply count + 2*radius input samples,
 * including context from the recording on both sides. out must be separate.
 * out[0] is aligned with padded[radius]. Reject overflow instead of clipping. */
int nr_ssb_lpf(const c16_t *padded, size_t count, c16_t *out);
