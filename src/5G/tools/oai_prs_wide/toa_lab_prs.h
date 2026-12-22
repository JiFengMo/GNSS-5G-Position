/* Offline DL PRS mapper. The caller supplies c16_t with signed int16_t r,i.
 * TX FFT coordinates include the TX/RX tuning difference at 20 MHz.
 * This header has no OAI, environment, transport or radio dependencies.
 */
#ifndef TOA_LAB_PRS_WIDE_H
#define TOA_LAB_PRS_WIDE_H

#include <stddef.h>
#include <stdint.h>

typedef struct {
  int mhz;
  int nfft;
  int point_a_bin;
  int rb;
  int q;
} toa_wide_profile;

static inline const toa_wide_profile *toa_wide_get(int mhz)
{
  static const toa_wide_profile p20 = {20, 1024, -306, 48, 184};
  static const toa_wide_profile p40 = {40, 1536, -636, 104, 153};
  return mhz == 20 ? &p20 : mhz == 40 ? &p40 : NULL;
}

/* TS 38.211 V17.10.0 5.2.1 and 7.4.1.7.2-3. */
static inline unsigned toa_wide_bit(uint32_t *x, uint32_t *y)
{
  unsigned bit = (*x ^ *y) & 1U;
  *x = (*x >> 1) | (((*x ^ (*x >> 3)) & 1U) << 30);
  *y = (*y >> 1) | (((*y ^ (*y >> 1) ^ (*y >> 2) ^ (*y >> 3)) & 1U) << 30);
  return bit;
}

/* slot_re counts c16_t values in one 14-symbol slot. Return -1 for
 * mismatched inputs, -2 for collision, 0 for an unscheduled slot, or
 * the number of mapped RE. All nonpositive returns leave the slot intact.
 */
static inline int toa_wide_prs_grid(c16_t *slot, size_t slot_re, int nfft,
                                    int mhz, int sfn, int slot_index)
{
  const toa_wide_profile *p = toa_wide_get(mhz);
  if (!p || !slot || nfft != p->nfft || slot_re != (size_t)14 * (size_t)nfft
      || sfn < 0 || sfn >= 1024 || slot_index < 0 || slot_index >= 20)
    return -1;
  if (slot_index != 3 || (sfn & 1))
    return 0;
  /* Preserve the lab's whole-symbol collision guard, including unused bins. */
  for (int k = 4 * nfft; k < 8 * nfft; ++k)
    if (slot[k].r || slot[k].i)
      return -2;
  const int comb[] = {0, 2, 1, 3};
  const int start_rb = 1;
  int written = 0;
  for (int j = 0; j < 4; ++j) {
    const int symbol = j + 4;
    uint32_t x = 1U;
    uint32_t y = 1024U * (14U * 3U + (unsigned)symbol + 1U) * (2U * 37U + 1U) + 37U;
    /* Gold indexing starts at Point A, including the skipped first RB. */
    for (int n = 0; n < 1600 + 6 * start_rb; ++n)
      (void)toa_wide_bit(&x, &y);
    for (int m = 0; m < 3 * p->rb; ++m) {
      const int bin = (nfft + p->point_a_bin + 12 * start_rb + comb[j] + 4 * m) % nfft;
      c16_t *re = slot + symbol * nfft + bin;
      re->r = (int16_t)(toa_wide_bit(&x, &y) ? -p->q : p->q);
      re->i = (int16_t)(toa_wide_bit(&x, &y) ? -p->q : p->q);
      ++written;
    }
  }
  return written;
}
#endif
