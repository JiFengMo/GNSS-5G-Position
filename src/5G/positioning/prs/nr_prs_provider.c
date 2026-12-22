#include "nr_pos_provider_if.h"
#include <string.h>

static int prs_init(void *ctx)
{
  (void)ctx;
  /* No scheduled resource/slot context in this live provider yet. */
  return -1;
}

static int prs_acquire(void *ctx, const nr_iq_block_t *blk, nr_sync_state_t *sync)
{
  (void)ctx;
  (void)blk;
  if (sync) sync->locked = 0;
  return -1;
}

static int prs_track(void *ctx, const nr_iq_block_t *blk, nr_sync_state_t *sync)
{
  return prs_acquire(ctx, blk, sync);
}

static int prs_extract_meas(void *ctx, const nr_iq_block_t *blk,
                            const nr_sync_state_t *sync, nr_toa_meas_t *meas)
{
  (void)ctx;
  (void)blk;
  (void)sync;
  if (meas) memset(meas, 0, sizeof(*meas));
  return -1;
}

static int prs_dump_trace(void *ctx)
{
  (void)ctx;
  return 0;
}

const nr_pos_provider_if_t nr_prs_provider = {
    .name = "prs_provider",
    .init = prs_init,
    .acquire = prs_acquire,
    .track = prs_track,
    .extract_meas = prs_extract_meas,
    .dump_trace = prs_dump_trace,
};
