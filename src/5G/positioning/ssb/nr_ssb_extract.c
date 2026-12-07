#include "nr_pos_types.h"
#include "nr_pos_api.h"

#include <math.h>
#include <string.h>

typedef struct {
  double r;
  double i;
} ssb_fft_sample_t;

static void ssb_fft(ssb_fft_sample_t *samples, uint32_t nfft)
{
  for (uint32_t n = 1U, rev = 0U; n < nfft; ++n) {
    uint32_t bit = nfft >> 1U;
    while (rev & bit) {
      rev ^= bit;
      bit >>= 1U;
    }
    rev ^= bit;
    if (n < rev) {
      const ssb_fft_sample_t tmp = samples[n];
      samples[n] = samples[rev];
      samples[rev] = tmp;
    }
  }
  for (uint32_t width = 2U; width <= nfft; width <<= 1U) {
    const uint32_t half = width / 2U;
    const double step = -2.0 * M_PI / width;
    const double rot_r = cos(step), rot_i = sin(step);
    double c = 1.0, s = 0.0;
    for (uint32_t j = 0U; j < half; ++j) {
      for (uint32_t left = j; left < nfft; left += width) {
        const uint32_t right = left + half;
        const double r = samples[right].r * c - samples[right].i * s;
        const double i = samples[right].r * s + samples[right].i * c;
        samples[right] = (ssb_fft_sample_t){samples[left].r - r, samples[left].i - i};
        samples[left].r += r;
        samples[left].i += i;
      }
      const double next = c * rot_r - s * rot_i;
      s = s * rot_r + c * rot_i;
      c = next;
    }
  }
}

static void ssb_symbol_fft(const c16_t *iq, uint32_t nfft, double offset_bins,
                           double cfo_step, uint32_t fft_offset, cf32_t *re)
{
  ssb_fft_sample_t samples[4096]; /* Upper bound in nr_v0_ssb_nfft(). */
  /* CFO uses the SSB-window time origin. Fractional bin translation
   * resets at the first useful sample of each OFDM symbol. */
  const double phase_start = cfo_step * fft_offset;
  const double phase_step = cfo_step - 2.0 * M_PI * offset_bins / nfft;
  for (uint32_t n = 0U; n < nfft; ++n) {
    const double phase = phase_start + phase_step * n;
    const double c = cos(phase), s = sin(phase);
    samples[n] = (ssb_fft_sample_t){iq[n].r * c - iq[n].i * s, iq[n].r * s + iq[n].i * c};
  }
  ssb_fft(samples, nfft);
  for (int rel = 0; rel < NR_SSB_RE_COLS; ++rel) {
    const int sc = rel - 120;
    const uint32_t bin = (uint32_t)(sc < 0 ? (int)nfft + sc : sc);
    re[rel] = (cf32_t){(float)(samples[bin].r / nfft), (float)(samples[bin].i / nfft)};
  }
}

int nr_ssb_extract_window(const nr_iq_block_t *blk, const nr_sync_state_t *sync,
                          nr_ssb_window_t *win)
{
  if (!blk || !sync || !win) {
    return -1;
  }
  memset(win, 0, sizeof(*win));
  int64_t start = (int64_t)sync->coarse_offset_samp + sync->cum_tracking_shift_samp;
  if (start < 0) {
    return -1;
  }
  if ((uint64_t)start >= blk->nsamps) {
    return -1;
  }
  win->start_samp = (uint32_t)start;
  const uint32_t want = nr_v0_ssb_burst_len_fs(blk->fs_hz);
  const uint32_t rem = blk->nsamps - win->start_samp;
  if (rem < want) {
    return -1;
  }
  win->len_samp = (rem > want) ? want : rem;
  return 0;
}

int nr_ssb_demod(const nr_iq_block_t *blk, const nr_ssb_window_t *win,
                 float cfo_hz, nr_ssb_grid_t *grid)
{
  if (!blk || !blk->rx[0] || !win || !grid) {
    return -1;
  }
  memset(grid, 0, sizeof(*grid));
  const uint32_t nfft = nr_v0_ssb_nfft(blk->fs_hz);
  const int32_t abs_start_symbol = nr_v0_get_ssb_abs_start_symbol();
  const double fs_hz = (blk->fs_hz > 0.0) ? blk->fs_hz : 30720000.0;
  const double scs_hz = 1000.0 * (double)nr_v0_get_ssb_scs_khz();
  const double ssb_offset_bins = (scs_hz > 0.0) ? blk->ssb_freq_offset_hz / scs_hz : 0.0;
  const double w = -2.0 * M_PI * (double)cfo_hz / fs_hz;
  if (win->len_samp < nr_v0_ssb_burst_len_fs(blk->fs_hz)) {
    return -1;
  }

  uint32_t sym_off = 0U;
  for (int sym = 0; sym < NR_SSB_RE_ROWS; sym++) {
    const uint32_t cp = (abs_start_symbol >= 0)
        ? nr_ofdm_symbol_cp_len_fs(blk->fs_hz, nr_v0_get_ssb_scs_khz(), (uint32_t)(abs_start_symbol + sym))
        : nr_v0_ssb_symbol_cp_len_fs(blk->fs_hz, (uint32_t)sym);
    const uint32_t sym_len = nfft + cp;
    const uint32_t fft_offset = sym_off + cp;
    const uint64_t fft_start = (uint64_t)win->start_samp + fft_offset;
    if (fft_start + nfft > blk->nsamps) {
      return -1;
    }
    if ((nfft & (nfft - 1U)) == 0U) {
      ssb_symbol_fft(blk->rx[0] + fft_start, nfft, ssb_offset_bins, w, fft_offset, grid->re[sym]);
      sym_off += sym_len;
      continue;
    }
    /* The original direct transform also accepts non-power-of-two rates. */
    for (int rel = 0; rel < NR_SSB_RE_COLS; rel++) {
      const double k = (double)(rel - 120) + ssb_offset_bins;
      double sr = 0.0;
      double si = 0.0;
      for (uint32_t n = 0; n < nfft; n++) {
        const c16_t s = blk->rx[0][fft_start + n];
        double xr = (double)s.r;
        double xq = (double)s.i;
        if (cfo_hz != 0.0f) {
          const double ph_cfo = w * (double)(sym_off + cp + n);
          const double cc = cos(ph_cfo);
          const double ss = sin(ph_cfo);
          const double tr = xr * cc - xq * ss;
          const double tq = xr * ss + xq * cc;
          xr = tr;
          xq = tq;
        }
        const double ph = -2.0 * M_PI * k * (double)n / (double)nfft;
        const double c = cos(ph);
        const double sgn = sin(ph);
        sr += xr * c - xq * sgn;
        si += xr * sgn + xq * c;
      }
      grid->re[sym][rel].r = (float)(sr / (double)nfft);
      grid->re[sym][rel].i = (float)(si / (double)nfft);
    }
    sym_off += sym_len;
  }
  grid->valid = 1;
  return 0;
}
