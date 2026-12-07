#include "nr_dl_phy_internal.h"

#include <math.h>
#include <string.h>

int nr_dl_extract_symbol(const nr_iq_block_t *blk, uint32_t nfft,
                         uint32_t fft_start, float cfo_hz,
                         int32_t first_sc, uint32_t count, cf32_t *re)
{
  const double shifted_first_sc = first_sc + blk->ssb_freq_offset_hz * nfft / blk->fs_hz;
  if (nfft == 0U || fft_start > blk->nsamps || nfft > blk->nsamps - fft_start ||
      !isfinite(shifted_first_sc) || shifted_first_sc < -(double)nfft / 2.0 ||
      shifted_first_sc + count - 1.0 >= (double)nfft / 2.0) {
    return -1;
  }
  /* Keep the SSB center correction phase continuous across OFDM symbols. */
  const double correction_step = -2.0 * M_PI * (cfo_hz + blk->ssb_freq_offset_hz) / blk->fs_hz;
  const double phase_start = correction_step * fft_start;
  const c16_t *iq = blk->rx[0] + fft_start;
  for (uint32_t sc = 0; sc < count; ++sc) {
    const double step = correction_step - 2.0 * M_PI * (first_sc + (int32_t)sc) / nfft;
    const double rot_r = cos(step), rot_i = sin(step);
    double c = cos(phase_start), s = sin(phase_start);
    double sr = 0.0, si = 0.0;
    for (uint32_t n = 0; n < nfft; ++n) {
      sr += iq[n].r * c - iq[n].i * s;
      si += iq[n].r * s + iq[n].i * c;
      const double next = c * rot_r - s * rot_i;
      s = s * rot_r + c * rot_i;
      c = next;
    }
    re[sc] = (cf32_t){.r = (float)(sr / nfft), .i = (float)(si / nfft)};
  }
  return 0;
}

int nr_coreset0_extract_grid_window(const nr_cell_ctx_t *cell, const nr_iq_block_t *blk,
                                    const nr_coreset0_monitor_window_t *window,
                                    nr_coreset0_grid_t *grid)
{
  const uint32_t scs_khz =
      (cell && cell->type0_css.valid && cell->type0_css.scs_pdcch_khz > 0U)
          ? cell->type0_css.scs_pdcch_khz
          : nr_scs_khz_from_mib(cell ? &cell->mib : NULL);
  const int32_t num_subcarriers =
      cell && cell->type0_css.valid ? (cell->type0_css.num_rbs * 12) : 0;

  if (!grid) {
    return -1;
  }
  memset(grid, 0, sizeof(*grid));

  if (!window || !window->valid || !window->num_symbols || window->num_symbols > NR_CORESET0_MAX_SYMBOLS ||
      !cell || !blk || !blk->rx[0] || !cell->valid || !cell->mib.valid || !cell->type0_css.valid ||
      !isfinite(blk->fs_hz) || blk->fs_hz <= 0.0 || !isfinite(cell->cfo_hz)) {
    return -1;
  }
  const uint32_t nfft = nr_v0_ssb_nfft(blk->fs_hz);

  if (num_subcarriers <= 0 || num_subcarriers > NR_CORESET0_MAX_SC) {
    return -1;
  }

  const nr_coreset0_monitor_window_t win = *window;
  grid->valid = 1U;
  grid->frame = win.frame;
  grid->slot = win.slot;
  grid->first_symbol_index = win.first_symbol_index;
  grid->num_symbols = win.num_symbols;
  grid->num_rbs = (uint32_t)win.num_rbs;
  grid->num_subcarriers = (uint32_t)num_subcarriers;
  grid->start_sc_rel_dc = win.start_sc_rel_dc;
  grid->end_sc_rel_dc = win.end_sc_rel_dc;

  for (uint32_t sym = 0U; sym < win.num_symbols && sym < NR_CORESET0_MAX_SYMBOLS; sym++) {
    uint64_t sym_start = win.start_samp;

    for (uint32_t prev = 0U; prev < sym; prev++) {
      sym_start += nr_ofdm_symbol_len_fs(blk->fs_hz,
                                         scs_khz,
                                         win.slot * 14U + win.first_symbol_index + prev);
    }

    {
      const uint32_t abs_sym = win.slot * 14U + win.first_symbol_index + sym;
      const uint32_t cp = nr_ofdm_symbol_cp_len_fs(blk->fs_hz, scs_khz, abs_sym);
      const uint64_t fft_start = sym_start + cp;

      if (fft_start > UINT32_MAX ||
          nr_dl_extract_symbol(blk, nfft, (uint32_t)fft_start, cell->cfo_hz,
                               win.start_sc_rel_dc, (uint32_t)num_subcarriers, grid->re[sym]) != 0) {
        grid->valid = 0U;
        return -1;
      }
    }
  }

  {
    double sum_pow = 0.0;
    double peak_pow = 0.0;
    uint32_t count = 0U;

    for (uint32_t sym = 0U; sym < grid->num_symbols && sym < NR_CORESET0_MAX_SYMBOLS; sym++) {
      for (uint32_t sc = 0U; sc < grid->num_subcarriers; sc++) {
        const double r = grid->re[sym][sc].r;
        const double i = grid->re[sym][sc].i;
        const double p = r * r + i * i;
        sum_pow += p;
        if (p > peak_pow) {
          peak_pow = p;
        }
        count++;
      }
    }

    if (count > 0U) {
      grid->avg_re_power = (float)(sum_pow / (double)count);
      grid->peak_re_power = (float)peak_pow;
    }
  }

  return 0;
}

int nr_type0_coreset0_extract_grid(const nr_cell_ctx_t *cell, const nr_iq_block_t *blk,
                                   nr_coreset0_grid_t *grid)
{
  nr_coreset0_monitor_window_t win = {0};
  (void)nr_type0_coreset0_monitor_window(cell, blk, &win);
  return nr_coreset0_extract_grid_window(cell, blk, &win, grid);
}
