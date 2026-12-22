/* Standalone guard checks and lossless export of all nonzero TX RE. */
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef struct { int16_t r, i; } c16_t;
#include "toa_lab_prs.h"

int main(int argc, char **argv)
{
  if (argc != 2) return 1;
  const int mhz = !strcmp(argv[1], "20") ? 20 : !strcmp(argv[1], "40") ? 40 : 0;
  const toa_wide_profile *p = toa_wide_get(mhz);
  if (!p || p->mhz != mhz) return 2;
  const int nfft = p->nfft;
  const int total = 14 * nfft;
  const size_t count = (size_t)total;
  static c16_t slot[14 * 1536], saved[14 * 1536];
  if (toa_wide_prs_grid(NULL, count, nfft, mhz, 0, 3) != -1 ||
      toa_wide_prs_grid(slot, count, nfft, 30, 0, 3) != -1 ||
      toa_wide_prs_grid(slot, count - 1, nfft, mhz, 0, 3) != -1 ||
      toa_wide_prs_grid(slot, count, nfft + 1, mhz, 0, 3) != -1 ||
      toa_wide_prs_grid(slot, count, nfft, mhz, -2, 3) != -1 ||
      toa_wide_prs_grid(slot, count, nfft, mhz, 1024, 3) != -1 ||
      toa_wide_prs_grid(slot, count, nfft, mhz, 0, 20) != -1 ||
      toa_wide_prs_grid(slot, count, nfft, mhz, 1, 3) != 0 ||
      toa_wide_prs_grid(slot, count, nfft, mhz, 0, 4) != 0 ||
      memcmp(slot, saved, sizeof(slot))) return 3;

  /* A collision in an unused bin of symbol 7 must abort before the first write. */
  slot[8*nfft - 2].i = 1;
  memcpy(saved, slot, sizeof(slot));
  if (toa_wide_prs_grid(slot, count, nfft, mhz, 0, 3) != -2 ||
      memcmp(slot, saved, sizeof(slot))) return 4;
  slot[8*nfft - 2].i = 0;

  /* Entries outside the reserved symbols must survive a successful map. */
  slot[4*nfft - 1].r = 5;
  slot[8*nfft].i = -9;
  if (toa_wide_prs_grid(slot, count, nfft, mhz, 1022, 3) != 12 * p->rb ||
      slot[4*nfft - 1].r != 5 || slot[8*nfft].i != -9) return 5;
  slot[4*nfft - 1].r = slot[8*nfft].i = 0;
  memcpy(saved, slot, sizeof(slot));
  if (toa_wide_prs_grid(slot, count, nfft, mhz, 0, 3) != -2 ||
      memcmp(slot, saved, sizeof(slot))) return 6;
  for (int k = 0; k < total; ++k)
    if (slot[k].r || slot[k].i)
      printf("%d %d %d %d\n", k / nfft, k % nfft, slot[k].r, slot[k].i);
  return 0;
}
