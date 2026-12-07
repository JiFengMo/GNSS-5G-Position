#include "nr_dl_phy_internal.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

enum { max_symbols = 14, sc_per_rb = 12, max_dmrs = 3 };

/* TS 38.214 Tables 5.1.3.1-1 (QPSK rows) and 5.1.3.2-1. */
static const uint16_t r1024[] = {120, 157, 193, 251, 308, 379, 449, 526, 602, 679};
static const uint16_t small_tb_sizes[] = {
    24, 32, 40, 48, 56, 64, 72, 80, 88, 96, 104, 112, 120, 128, 136, 144, 152, 160,
    168, 176, 184, 192, 208, 224, 240, 256, 272, 288, 304, 320, 336, 352, 368, 384,
    408, 432, 456, 480, 504, 528, 552, 576, 608, 640, 672, 704, 736, 768, 808, 848,
    888, 928, 984, 1032, 1064, 1128, 1160, 1192, 1224, 1256, 1288, 1320, 1352, 1416,
    1480, 1544, 1608, 1672, 1736, 1800, 1864, 1928, 2024, 2088, 2152, 2216, 2280,
    2408, 2472, 2536, 2600, 2664, 2728, 2792, 2856, 2976, 3104, 3240, 3368, 3496,
    3624, 3752, 3824};

static uint16_t transport_size(unsigned mcs, unsigned rb_count, unsigned re_per_rb, unsigned scaling)
{
  const unsigned re = (re_per_rb < 156U ? re_per_rb : 156U) * rb_count;
  const unsigned info_scaled = (2U * re * r1024[mcs]) >> scaling;
  if (info_scaled > 3824U * 1024U) {
    return 0U;
  }
  const unsigned info = info_scaled / 1024U;
  unsigned step = 8U;
  while (info >= 128U * step) {
    step *= 2U;
  }
  const unsigned quantized = (info / step) * step;
  for (unsigned i = 0; i < sizeof(small_tb_sizes) / sizeof(small_tb_sizes[0]); ++i) {
    if (small_tb_sizes[i] >= quantized) {
      return small_tb_sizes[i];
    }
  }
  return 0U;
}

static unsigned dmrs_symbols(const nr_sib1_pdsch_grant_t *grant, uint8_t symbols[max_dmrs])
{
  /* TS 38.211 Table 7.4.1.1.2-3, additionalPosition pos2. */
  if (!grant->mapping_type_a) {
    static const uint8_t additional[14][2] = {
        [5] = {4, 0}, [6] = {4, 0}, [7] = {4, 0}, [8] = {3, 6}, [9] = {4, 7},
        [10] = {4, 7}, [11] = {4, 8}, [12] = {5, 9}, [13] = {5, 9}};
    const unsigned len = grant->num_symbols;
    if (len < 3U || len > 13U) {
      return 0; /* Two-symbol mapping B multiplexes data and DM-RS. */
    }
    unsigned count = 1U;
    symbols[0] = grant->start_symbol;
    for (unsigned i = 0; i < 2U && additional[len][i] != 0U; ++i) {
      symbols[count++] = (uint8_t)(grant->start_symbol + additional[len][i]);
    }
    return count;
  }

  const unsigned end = grant->start_symbol + grant->num_symbols;
  symbols[0] = grant->dmrs_typeA_position ? 3U : 2U;
  if (symbols[0] < grant->start_symbol || symbols[0] >= end ||
      (symbols[0] == 3U && end < 5U)) {
    return 0;
  }
  if (end < 8U) {
    return 1;
  }
  if (end < 10U) {
    symbols[1] = 7U;
    return 2;
  }
  symbols[1] = end < 13U ? 6U : 7U;
  symbols[2] = end < 13U ? 9U : 11U;
  return 3;
}

static int symbol_fft_offsets(const nr_cell_ctx_t *cell, const nr_iq_block_t *blk,
                              const nr_sib1_pdsch_grant_t *grant,
                              uint32_t nfft, uint32_t offsets[max_symbols])
{
  const uint32_t scs = grant->dlsch_scs_khz;
  uint32_t frame, slot;
  uint64_t slot_abs;
  if (nr_cell_estimate_frame_slot_from_samp(cell, blk->abs_samp0, &frame, &slot, &slot_abs) != 0 ||
      slot_abs > blk->abs_samp0 || blk->abs_samp0 - slot_abs > UINT32_MAX) {
    return NR_SIB1_RX_ERROR;
  }
  const uint32_t frame_delta = (grant->pdsch_frame + 1024U - frame) % 1024U;
  const uint64_t frame_len = nr_frame_len_fs(blk->fs_hz, scs);
  if (frame_delta > 512U || frame_len == 0U) {
    return NR_SIB1_NEED_IQ;
  }
  int64_t cursor = (int64_t)(frame_delta * frame_len) +
      (int64_t)nr_slot_start_samp_in_frame_fs(blk->fs_hz, scs, grant->pdsch_slot) -
      (int64_t)nr_slot_start_samp_in_frame_fs(blk->fs_hz, scs, slot) -
      (int64_t)(blk->abs_samp0 - slot_abs);

  for (unsigned sym = 0; sym < grant->start_symbol + grant->num_symbols; ++sym) {
    const uint32_t absolute_sym = grant->pdsch_slot * max_symbols + sym;
    const uint32_t cp = nr_ofdm_symbol_cp_len_fs(blk->fs_hz, scs, absolute_sym);
    const int64_t fft_start = cursor + cp;
    if (sym >= grant->start_symbol) {
      if (fft_start < 0 || fft_start + nfft > blk->nsamps) {
        return NR_SIB1_NEED_IQ;
      }
      offsets[sym] = (uint32_t)fft_start;
    }
    cursor = fft_start + nfft;
  }
  return NR_SIB1_TB_OK;
}

static float estimate_dmrs(const cf32_t *re, unsigned rb_start, unsigned rb_count,
                           uint16_t pci, uint32_t slot, uint32_t symbol, cf32_t *h)
{
  /* DM-RS type 1, port 1000, n_SCID=0. rb_start is relative to the DM-RS reference. */
  const uint32_t seed = (1U << 17U) * (14U * slot + symbol + 1U) * (2U * pci + 1U) + 2U * pci;
  nr_dl_gold_t gold = nr_dl_gold_init(seed);
  for (unsigned i = 0; i < rb_start * 12U; ++i) {
    (void)nr_dl_gold_next(&gold);
  }
  float power = 0.0f;
  for (unsigned rb = 0; rb < rb_count; ++rb) {
    float hr = 0.0f, hi = 0.0f;
    for (unsigned k = 0; k < sc_per_rb; k += 2U) {
      const cf32_t y = re[rb * sc_per_rb + k];
      const float x = nr_dl_gold_next(&gold) ? -1.0f : 1.0f;
      const float q = nr_dl_gold_next(&gold) ? -1.0f : 1.0f;
      hr += y.r * x + y.i * q;
      hi += y.i * x - y.r * q;
    }
    h[rb] = (cf32_t){.r = hr / 12.0f, .i = hi / 12.0f};
    power += h[rb].r * h[rb].r + h[rb].i * h[rb].i;
  }
  return power;
}

static int build_llr(const nr_cell_ctx_t *cell, const nr_iq_block_t *blk,
                     const nr_sib1_pdsch_grant_t *grant, uint32_t nfft, int32_t first_sc,
                     const uint8_t *dmrs, unsigned dmrs_count, const uint32_t *offsets,
                     float *llr)
{
  const unsigned rb_count = grant->rb_size;
  const unsigned sc_count = sc_per_rb * rb_count;
  cf32_t grid[NR_CORESET0_MAX_SC];
  cf32_t h[max_dmrs][NR_CORESET0_MAX_RB];
  float power = 0.0f;

  for (unsigned i = 0; i < dmrs_count; ++i) {
    if (nr_dl_extract_symbol(blk, nfft, offsets[dmrs[i]], cell->cfo_hz, first_sc, sc_count, grid) != 0) {
      return NR_SIB1_NEED_IQ;
    }
    power += estimate_dmrs(grid, grant->dmrs_rb_offset + grant->rb_start, rb_count,
                           cell->pci, grant->pdsch_slot, dmrs[i], h[i]);
  }
  if (power <= 1e-8f) {
    return NR_SIB1_CRC_FAIL;
  }
  const float scale = 8.0f * (float)(rb_count * dmrs_count) / power;
  nr_dl_gold_t gold = nr_dl_gold_init(((uint32_t)grant->rnti << 15U) + cell->pci);
  unsigned bit = 0U;
  unsigned right = 0U;
  for (unsigned sym = grant->start_symbol; sym < grant->start_symbol + grant->num_symbols; ++sym) {
    while (right < dmrs_count && dmrs[right] < sym) {
      ++right;
    }
    if (right < dmrs_count && dmrs[right] == sym) {
      continue; /* Two CDM groups without data for the supported allocations. */
    }
    const unsigned lo = right ? right - 1U : 0U;
    const unsigned hi = right < dmrs_count ? right : dmrs_count - 1U;
    const float t = lo == hi ? 0.0f : (float)(sym - dmrs[lo]) / (dmrs[hi] - dmrs[lo]);
    if (nr_dl_extract_symbol(blk, nfft, offsets[sym], cell->cfo_hz, first_sc, sc_count, grid) != 0) {
      return NR_SIB1_NEED_IQ;
    }
    for (unsigned rb = 0; rb < rb_count; ++rb) {
      const float hr = h[lo][rb].r + t * (h[hi][rb].r - h[lo][rb].r);
      const float hq = h[lo][rb].i + t * (h[hi][rb].i - h[lo][rb].i);
      for (unsigned k = 0; k < sc_per_rb; ++k) {
        const cf32_t y = grid[rb * sc_per_rb + k];
        const float i = scale * (y.r * hr + y.i * hq);
        const float q = scale * (y.i * hr - y.r * hq);
        llr[bit++] = nr_dl_gold_next(&gold) ? -i : i;
        llr[bit++] = nr_dl_gold_next(&gold) ? -q : q;
      }
    }
  }
  return NR_SIB1_TB_OK;
}

static int decode_pdsch(const nr_cell_ctx_t *cell, const nr_iq_block_t *blk,
                        const nr_sib1_pdsch_grant_t *grant, int is_sib1, nr_sib1_tb_t *tb)
{
  if (!tb) {
    return NR_SIB1_RX_ERROR;
  }
  memset(tb, 0, sizeof(*tb));
  if (!cell || !blk || !grant || !cell->valid || !cell->mib.valid ||
      !cell->sib1_rx.valid || !cell->sib1_rx.coreset0_present || !cell->timing_ref_valid ||
      !grant->valid || !grant->dci_crc_ok || !blk->rx[0] ||
      !isfinite(blk->fs_hz) || blk->fs_hz <= 0.0 || blk->fs_hz != cell->timing_ref_fs_hz ||
      !isfinite(cell->cfo_hz)) {
    return NR_SIB1_RX_ERROR;
  }
  const uint32_t scs = grant->dlsch_scs_khz;
  if ((scs != 15U && scs != 30U) || scs != cell->sib1_rx.pdcch_scs_khz ||
      scs != nr_v0_get_ssb_scs_khz() || !grant->rnti || grant->tb_scaling > 2U ||
      grant->vrb_to_prb_mapping || grant->mux_pattern != 1U ||
      grant->mcs >= sizeof(r1024) / sizeof(r1024[0]) || grant->redundancy_version > 3U ||
      grant->pdsch_frame >= 1024U || grant->pdsch_slot >= (uint32_t)nr_slots_per_frame_from_scs_khz(scs) ||
      grant->start_symbol + grant->num_symbols > max_symbols || grant->rb_size == 0U ||
      grant->rb_size > NR_CORESET0_MAX_RB || grant->rb_start + grant->rb_size > grant->bwp_size_rb ||
      grant->bwp_size_rb != cell->sib1_rx.coreset_num_rbs) {
    return NR_SIB1_UNSUPPORTED;
  }
  if (is_sib1) {
    const unsigned coreset_start = cell->sib1_rx.first_symbol_index;
    const unsigned coreset_end = coreset_start + (unsigned)cell->sib1_rx.coreset_num_symbols;
    if (grant->rnti != 0xffffU || grant->system_info_indicator ||
        (nr_type0_css_is_monitoring_occasion(&cell->type0_css, grant->pdsch_frame, grant->pdsch_slot) &&
         grant->start_symbol < coreset_end && grant->start_symbol + grant->num_symbols > coreset_start)) {
      return NR_SIB1_UNSUPPORTED;
    }
  }
  const uint32_t nfft = nr_v0_ssb_nfft(blk->fs_hz);
  const int32_t first_sc = cell->sib1_rx.coreset0_start_sc_rel_dc + sc_per_rb * grant->rb_start;
  const double shifted_first_sc = first_sc + blk->ssb_freq_offset_hz * nfft / blk->fs_hz;
  const double last_sc = shifted_first_sc + sc_per_rb * grant->rb_size - 1.0;
  if (fabs(blk->fs_hz - (double)nfft * scs * 1000.0) >= 0.5 ||
      !isfinite(shifted_first_sc) || shifted_first_sc < -(double)nfft / 2.0 ||
      last_sc >= (double)nfft / 2.0) {
    return NR_SIB1_UNSUPPORTED;
  }
  uint8_t dmrs[max_dmrs];
  const unsigned dmrs_count = dmrs_symbols(grant, dmrs);
  if (dmrs_count == 0U || dmrs_count >= grant->num_symbols) {
    return NR_SIB1_UNSUPPORTED;
  }
  const unsigned re_per_rb = sc_per_rb * (grant->num_symbols - dmrs_count);
  const uint16_t tb_bits = transport_size(grant->mcs, grant->rb_size, re_per_rb, grant->tb_scaling);
  if (tb_bits == 0U) {
    return NR_SIB1_UNSUPPORTED;
  }

  uint32_t offsets[max_symbols];
  int rc = symbol_fft_offsets(cell, blk, grant, nfft, offsets);
  if (rc != NR_SIB1_TB_OK) {
    return rc;
  }
  const unsigned count = 2U * re_per_rb * grant->rb_size;
  float *llr = malloc(count * sizeof(*llr));
  if (!llr) {
    return NR_SIB1_RX_ERROR;
  }
  rc = build_llr(cell, blk, grant, nfft, first_sc, dmrs, dmrs_count, offsets, llr);
  if (rc == NR_SIB1_TB_OK) {
    rc = nr_dlsch_decode_bg2_qpsk(llr, count, grant->redundancy_version, tb_bits, tb);
  }
  free(llr);
  return rc;
}

int nr_sib1_decode_pdsch(const nr_cell_ctx_t *cell, const nr_iq_block_t *blk,
                        const nr_sib1_pdsch_grant_t *grant, nr_sib1_tb_t *tb)
{
  return decode_pdsch(cell, blk, grant, 1, tb);
}

int nr_dl_decode_pdsch(const nr_cell_ctx_t *cell, const nr_iq_block_t *blk,
                       const nr_sib1_pdsch_grant_t *grant, nr_sib1_tb_t *tb)
{
  return decode_pdsch(cell, blk, grant, 0, tb);
}
