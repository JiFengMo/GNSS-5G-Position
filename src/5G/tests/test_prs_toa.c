#include "nr_pos_provider_if.h"
#include <stdio.h>

int main(void)
{
  nr_iq_block_t empty = {.fs_hz = 15360000.0};
  nr_sync_state_t state = {.locked = 1};
  nr_toa_meas_t stale = {.valid = 1};
  int acquire = nr_prs_provider.acquire(NULL, &empty, &state);
  int track = nr_prs_provider.track(NULL, &empty, &state);
  int extract = nr_prs_provider.extract_meas(NULL, &empty, &state, &stale);
  if (!acquire || !track || !extract || state.locked || stale.valid) {
    fprintf(stderr, "empty PRS: acquire=%d track=%d extract=%d locked=%u valid=%u\n",
            acquire, track, extract, (unsigned)state.locked, (unsigned)stale.valid);
    return 1;
  }
  return 0;
}
