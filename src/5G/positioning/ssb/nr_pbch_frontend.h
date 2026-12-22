#ifndef NR_PBCH_FRONTEND_H
#define NR_PBCH_FRONTEND_H

#include "nr_pos_types.h"

/* These two steps bracket the candidate diagnostics in nr_ssb_pbch_decode.
 * A failed retry leaves the original soft bits and quality estimates intact. */
int nr_pbch_prepare_flat(const nr_ssb_grid_t *grid, uint16_t pci, uint8_t ssb_idx,
                         uint8_t n_hf, float *metric, float *noise, float *cpe, float *llr);
int nr_pbch_decode_candidate(const nr_ssb_grid_t *grid, nr_sync_state_t *trial,
                             float *llr, float *noise, float *cpe);
int nr_pbch_reencode(const nr_sync_state_t *sync, uint8_t bits[NR_PBCH_LLR_LEN]);
int nr_ssb_timing_ls(const nr_ssb_grid_t *grid, const nr_sync_state_t *sync,
                     uint64_t cp_tick, nr_chest_t *h);

#endif
