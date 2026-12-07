#ifndef NR_DL_PHY_INTERNAL_H
#define NR_DL_PHY_INTERNAL_H

#include "nr_pos_api.h"

typedef struct {
  uint32_t x1;
  uint32_t x2;
} nr_dl_gold_t;

static inline uint8_t nr_dl_gold_next(nr_dl_gold_t *gold)
{
  const uint8_t bit = (uint8_t)((gold->x1 ^ gold->x2) & 1U);
  const uint32_t tap1 = (gold->x1 ^ (gold->x1 >> 3U)) & 1U;
  const uint32_t tap2 = (gold->x2 ^ (gold->x2 >> 1U) ^
                         (gold->x2 >> 2U) ^ (gold->x2 >> 3U)) & 1U;
  gold->x1 = (gold->x1 >> 1U) | (tap1 << 30U);
  gold->x2 = (gold->x2 >> 1U) | (tap2 << 30U);
  return bit;
}

static inline nr_dl_gold_t nr_dl_gold_init(uint32_t seed)
{
  nr_dl_gold_t gold = {1U, seed & 0x7fffffffU};
  for (unsigned n = 0; n < 1600U; ++n) {
    (void)nr_dl_gold_next(&gold);
  }
  return gold;
}

int nr_dl_extract_symbol(const nr_iq_block_t *blk, uint32_t nfft,
                         uint32_t fft_start, float cfo_hz,
                         int32_t first_sc, uint32_t count, cf32_t *re);
int nr_dlsch_decode_bg2_qpsk(const float *llr, uint32_t count, uint8_t rv,
                            uint16_t tb_bits, nr_sib1_tb_t *tb);
int nr_coreset0_extract_grid_window(const nr_cell_ctx_t *cell, const nr_iq_block_t *blk,
                                    const nr_coreset0_monitor_window_t *window,
                                    nr_coreset0_grid_t *grid);
int nr_pdcch_fill_css_candidates(nr_sib1_rx_plan_t *plan, const uint8_t counts[5]);
int nr_pdcch_extract_css_candidate(const nr_sib1_rx_plan_t *plan,
                                  const nr_coreset0_grid_t *grid,
                                  const nr_coreset0_dmrs_obs_t *dmrs,
                                  uint8_t candidate_index, nr_pdcch_candidate_obs_t *candidate);
int nr_pdcch_decode_rar_dci(const nr_cell_ctx_t *cell, const nr_pdcch_candidate_obs_t *candidate,
                           uint16_t rnti, nr_pdcch_dci10_si_obs_t *dci);
int nr_pdcch_decode_tc_dci(const nr_cell_ctx_t *cell, const nr_pdcch_candidate_obs_t *candidate,
                          uint16_t rnti, nr_pdcch_dci10_si_obs_t *dci);
int nr_css_pdsch_grant_from_dci(const nr_cell_ctx_t *cell,
                               const nr_pdcch_dci10_si_obs_t *dci, uint16_t coreset_start_crb,
                               const nr_dl_time_allocation_t *allocations, uint8_t allocation_count,
                               nr_sib1_pdsch_grant_t *grant);
int nr_dl_decode_pdsch(const nr_cell_ctx_t *cell, const nr_iq_block_t *blk,
                       const nr_sib1_pdsch_grant_t *grant, nr_sib1_tb_t *tb);

#endif
