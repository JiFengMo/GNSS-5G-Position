#include "nr_pos_types.h"
#include "nr_pos_api.h"
#include "nr_monitor.h"
#include "nr_pbch_profile.h"
#include "nr_pbch_frontend.h"
#include "nr_ssb_fft.h"

#include <math.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define NR_V0_MIN_PWR 100.0
#define NR_V0_FS_HZ_FALLBACK 30720000.0
#define NR_V0_PSS_LEN 127U
#define NR_V0_SSS_METRIC_FLOOR 30000
#define NR_V0_SSS_PHASE_HYPOTHESES 16U

enum {
  pss_step = 4,
  pss_sequences = 3,
  pss_ref_capacity = NR_SSB_MAX_NFFT + NR_SSB_MAX_NFFT / 8U,
  pss_max_fft = 4U * NR_SSB_MAX_NFFT
};

typedef struct {
  float i[pss_ref_capacity];
  float q[pss_ref_capacity];
} pss_reference_t;

typedef struct {
  uint32_t ref_len;
  uint32_t ref_cp;
  float fs_hz;
  double offset_hz;
  unsigned ref_mask;
  unsigned spectrum_mask;
  uint32_t fft_len;
  pss_reference_t ref[pss_sequences];
  nr_ssb_fft_sample_t *fft;
  double *powers;
} pss_workspace_t;

static pthread_once_t pss_workspace_once = PTHREAD_ONCE_INIT;
static pthread_key_t pss_workspace_key;
static int pss_workspace_key_status;

static void free_pss_workspace(void *data)
{
  pss_workspace_t *ws = data;
  free(ws->fft);
  free(ws->powers);
  free(ws);
}

static void create_pss_workspace_key(void)
{
  pss_workspace_key_status = pthread_key_create(&pss_workspace_key, free_pss_workspace);
}

static pss_workspace_t *get_pss_workspace(void)
{
  if (pthread_once(&pss_workspace_once, create_pss_workspace_key) != 0 || pss_workspace_key_status != 0) {
    return NULL;
  }
  pss_workspace_t *ws = pthread_getspecific(pss_workspace_key);
  if (!ws) {
    ws = calloc(1, sizeof(*ws));
    if (ws && pthread_setspecific(pss_workspace_key, ws) != 0) {
      free(ws);
      return NULL;
    }
  }
  return ws;
}

static const c16_t g_oai_phase_nr[NR_V0_SSS_PHASE_HYPOTHESES] = {
    {16384, -28377}, {20173, -25821}, {23571, -22762}, {26509, -19260},
    {28932, -15383}, {30791, -11207}, {32051, -6813},  {32687, -2286},
    {32687, 2286},   {32051, 6813},   {30791, 11207},  {28932, 15383},
    {26509, 19260},  {23571, 22762},  {20173, 25821},  {16384, 28377},
};

static void nr_v0_apply_freq_offset_ref(float *ref_i, float *ref_q,
                                        uint32_t len, double offset_hz,
                                        double fs_hz)
{
  if (!ref_i || !ref_q || len == 0U || fs_hz <= 0.0 || offset_hz == 0.0) {
    return;
  }
  const double w = 2.0 * M_PI * offset_hz / fs_hz;
  for (uint32_t n = 0U; n < len; n++) {
    const double ph = w * (double)n;
    const double c = cos(ph);
    const double s = sin(ph);
    const double ri = ref_i[n];
    const double rq = ref_q[n];
    ref_i[n] = (float)(ri * c - rq * s);
    ref_q[n] = (float)(ri * s + rq * c);
  }
}

static double nr_v0_corr_power_td(const c16_t *x,
                                  uint32_t start,
                                  const float *ref_i,
                                  const float *ref_q,
                                  uint32_t len)
{
  double cr = 0.0;
  double ci = 0.0;

  if (!x || !ref_i || !ref_q || len == 0U) {
    return 0.0;
  }

  for (uint32_t k = 0U; k < len; k++) {
    const double xr = (double)x[start + k].r;
    const double xq = (double)x[start + k].i;
    const double pr = (double)ref_i[k];
    const double pq = (double)ref_q[k];
    cr += xr * pr + xq * pq;
    ci += xq * pr - xr * pq;
  }

  return cr * cr + ci * ci;
}

static void prepare_pss_references(pss_workspace_t *ws, uint32_t ref_len, uint32_t ref_cp,
                                   float fs_hz, double offset_hz, int first_nid2, int end_nid2)
{
  if (ws->ref_len != ref_len || ws->ref_cp != ref_cp || ws->fs_hz != fs_hz || ws->offset_hz != offset_hz) {
    ws->ref_len = ref_len;
    ws->ref_cp = ref_cp;
    ws->fs_hz = fs_hz;
    ws->offset_hz = offset_hz;
    ws->ref_mask = ws->spectrum_mask = 0U;
  }
  for (int nid2 = first_nid2; nid2 < end_nid2; ++nid2) {
    const unsigned bit = 1U << nid2;
    if (!(ws->ref_mask & bit)) {
      pss_reference_t *ref = &ws->ref[nid2];
      nr_v0_pss_build_td_f_fs(nid2, fs_hz, ref->i, ref->q, ref_len + ref_cp);
      nr_v0_apply_freq_offset_ref(ref->i, ref->q, ref_len + ref_cp, offset_hz, fs_hz);
      ws->ref_mask |= bit;
    }
  }
}

static int prepare_pss_fft(pss_workspace_t *ws, int first_nid2, int end_nid2)
{
  uint32_t length = 1U;
  while (length < 4U * ws->ref_len) {
    length <<= 1U;
  }
  if (length != ws->fft_len) {
    nr_ssb_fft_sample_t *fft = malloc((pss_sequences + 2U) * length * sizeof(*fft));
    double *powers = malloc(pss_sequences * (length / pss_step) * sizeof(*powers));
    if (!fft || !powers) {
      free(fft);
      free(powers);
      return -1;
    }
    free(ws->fft);
    free(ws->powers);
    ws->fft = fft;
    ws->powers = powers;
    ws->fft_len = length;
    ws->spectrum_mask = 0U;
  }

  for (int nid2 = first_nid2; nid2 < end_nid2; ++nid2) {
    const unsigned bit = 1U << nid2;
    if (!(ws->spectrum_mask & bit)) {
      nr_ssb_fft_sample_t *spectrum = ws->fft + (uint32_t)nid2 * length;
      const pss_reference_t *ref = &ws->ref[nid2];
      for (uint32_t n = 0; n < ws->ref_len; ++n) {
        spectrum[n] = (nr_ssb_fft_sample_t){ref->i[ws->ref_cp + n], ref->q[ws->ref_cp + n]};
      }
      memset(spectrum + ws->ref_len, 0, (length - ws->ref_len) * sizeof(*spectrum));
      nr_ssb_fft_forward(spectrum, length);
      ws->spectrum_mask |= bit;
    }
  }
  return 0;
}

static void pss_fft_power(pss_workspace_t *ws, const nr_iq_block_t *blk, uint8_t ants,
                          uint32_t start, uint32_t count, int first_nid2, int end_nid2)
{
  const uint32_t length = ws->fft_len;
  const uint32_t stride = length / pss_step;
  const uint32_t input_len = pss_step * (count - 1U) + ws->ref_len;
  const double inv_length = 1.0 / length;
  nr_ssb_fft_sample_t *signal = ws->fft + pss_sequences * length;
  nr_ssb_fft_sample_t *product = signal + length;
  uint8_t active[pss_max_fft / pss_step];
  memset(ws->powers, 0, pss_sequences * stride * sizeof(*ws->powers));

  for (uint8_t ant = 0; ant < ants; ++ant) {
    if (!blk->rx[ant]) {
      continue;
    }
    const c16_t *iq = blk->rx[ant] + start;
    uint32_t last_nonzero = 0;
    for (uint32_t n = 0; n < input_len; ++n) {
      const c16_t sample = iq[n];
      signal[n] = (nr_ssb_fft_sample_t){sample.r, sample.i};
      if (sample.r || sample.i) {
        last_nonzero = n + 1U;
      }
      if (n + 1U >= ws->ref_len) {
        const uint32_t lag = n + 1U - ws->ref_len;
        if (lag % pss_step == 0U) {
          active[lag / pss_step] = last_nonzero > lag;
        }
      }
    }
    if (!last_nonzero) {
      continue;
    }
    memset(signal + input_len, 0, (length - input_len) * sizeof(*signal));
    nr_ssb_fft_forward(signal, length);

    for (int nid2 = first_nid2; nid2 < end_nid2; ++nid2) {
      const nr_ssb_fft_sample_t *ref = ws->fft + (uint32_t)nid2 * length;
      for (uint32_t k = 0; k < length; ++k) {
        /* Conjugate the cross spectrum so a forward FFT gives the inverse
         * correlation up to conjugation and scale. */
        product[k].r = signal[k].r * ref[k].r + signal[k].i * ref[k].i;
        product[k].i = signal[k].r * ref[k].i - signal[k].i * ref[k].r;
      }
      nr_ssb_fft_forward(product, length);
      double *powers = ws->powers + (uint32_t)nid2 * stride;
      for (uint32_t lag = 0; lag < count; ++lag) {
        if (active[lag]) {
          const nr_ssb_fft_sample_t value = product[pss_step * lag];
          const double real = value.r * inv_length;
          const double imag = value.i * inv_length;
          powers[lag] += real * real + imag * imag;
        }
      }
    }
  }
}

static float nr_v0_estimate_cfo_hz_cp(const c16_t *x,
                                      uint32_t pss_start,
                                      uint32_t len,
                                      float fs_hz)
{
  const uint32_t nfft = nr_v0_ssb_nfft(fs_hz);
  uint32_t cp = 0U;
  double sr = 0.0;
  double si = 0.0;
  if (!x || len <= nfft) {
    return 0.0f;
  }
  cp = len - nfft;
  if (cp == 0U) {
    cp = nr_v0_ssb_cp_len(fs_hz);
  }
  for (uint32_t n = 0U; n < cp; n++) {
    const double ar = (double)x[pss_start + n].r;
    const double ai = (double)x[pss_start + n].i;
    const double br = (double)x[pss_start + nfft + n].r;
    const double bi = (double)x[pss_start + nfft + n].i;
    sr += ar * br + ai * bi;
    si += ai * br - ar * bi;
  }
  double ph = atan2(si, sr);
  /* CP-based estimate: angle(sum CP[n]*conj(tail[n])) = -2*pi*f_cfo*N/fs,
   * so the raw ph gives -f_cfo.  Return +f_cfo so that the OFDM demod
   * correction  e^{-j*2*pi*cfo_hz*t}  actually removes the offset.        */
  return (float)(-ph * fs_hz / (2.0 * M_PI * (double)nfft));
}

static float nr_v0_estimate_cfo_hz_oai(const c16_t *x,
                                       uint32_t pss_start,
                                       const float *ref_i,
                                       const float *ref_q,
                                       uint32_t len,
                                       float fs_hz)
{
  double r1r = 0.0;
  double r1i = 0.0;
  double r2r = 0.0;
  double r2i = 0.0;
  const uint32_t half = len >> 1U;
  const double scs_hz = (len > 0U) ? ((double)fs_hz / (double)len) : 0.0;

  if (!x || !ref_i || !ref_q || half == 0U || scs_hz <= 0.0) {
    return 0.0f;
  }

  for (uint32_t k = 0U; k < half; k++) {
    const double xr = (double)x[pss_start + k].r;
    const double xq = (double)x[pss_start + k].i;
    const double pr = (double)ref_i[k];
    const double pq = (double)ref_q[k];
    r1r += xr * pr + xq * pq;
    r1i += xq * pr - xr * pq;
  }

  for (uint32_t k = 0U; k < half; k++) {
    const double xr = (double)x[pss_start + half + k].r;
    const double xq = (double)x[pss_start + half + k].i;
    const double pr = (double)ref_i[half + k];
    const double pq = (double)ref_q[half + k];
    r2r += xr * pr + xq * pq;
    r2i += xq * pr - xr * pq;
  }

  return (float)(atan2(r1r * r2i - r2r * r1i, r1r * r2r + r1i * r2i) / M_PI * scs_hz);
}

static int nr_sss_extract_fd_from_grid(const nr_ssb_grid_t *grid,
                                       uint8_t nid2,
                                       float *rx_i,
                                       float *rx_q)
{
  float pss_ref[NR_V0_PSS_LEN];
  if (!grid || !grid->valid || !rx_i || !rx_q) {
    return -1;
  }
  nr_v0_pss_build_fd((int)nid2, pss_ref, NR_V0_PSS_LEN);
  for (uint32_t m = 0U; m < NR_V0_PSS_LEN; m++) {
    const uint16_t rel = (uint16_t)(56U + m);
    const cf32_t pss = grid->re[0][rel];
    const cf32_t sss = grid->re[2][rel];
    const float ref = pss_ref[m];
    /* Match OAI's idea: derive H* from PSS then apply it to SSS before
     * searching Nid1, which removes most channel/CPE distortion. */
    const float hconj_r = pss.r * ref;
    const float hconj_i = -pss.i * ref;
    const float scale = sqrtf(hconj_r * hconj_r + hconj_i * hconj_i) + 1.0e-9f;
    rx_i[m] = (sss.r * hconj_r - sss.i * hconj_i) / scale;
    rx_q[m] = (sss.r * hconj_i + sss.i * hconj_r) / scale;
  }
  return 0;
}

static int16_t nr_sss_clip_i16(float x)
{
  if (x > 32767.0f) {
    return 32767;
  }
  if (x < -32768.0f) {
    return -32768;
  }
  return (int16_t)lrintf(x);
}

static int nr_ssb_extract_window_shifted(const nr_iq_block_t *blk,
                                         const nr_sync_state_t *sync,
                                         int32_t delta_samp,
                                         nr_ssb_window_t *win)
{
  int64_t start = 0;
  uint32_t want = 0U;
  uint32_t rem = 0U;
  if (!blk || !sync || !win) {
    return -1;
  }
  memset(win, 0, sizeof(*win));
  start = (int64_t)sync->coarse_offset_samp +
          sync->cum_tracking_shift_samp +
          (int64_t)delta_samp;
  if (start < 0) {
    return -1;
  }
  if ((uint64_t)start >= blk->nsamps) {
    return -1;
  }
  win->start_samp = (uint32_t)start;
  want = nr_v0_ssb_burst_len_fs(blk->fs_hz);
  rem = blk->nsamps - win->start_samp;
  if (rem < want) {
    return -1;
  }
  win->len_samp = (rem > want) ? want : rem;
  return 0;
}

typedef struct {
  uint16_t pci;
  uint8_t grid_idx;
  int16_t sss_delta_bias;
  int32_t timing_delta;
  float cfo_delta_hz;
  uint8_t ssb_idx;
  uint8_t n_hf;
  float metric;
} nr_pbch_hyp_t;

static void nr_pbch_sync_apply_hyp(nr_sync_state_t *sync,
                                   const nr_pbch_hyp_t *hyp,
                                   float second_metric)
{
  if (!sync || !hyp) {
    return;
  }
  sync->pci = hyp->pci;
  sync->pci_full = hyp->pci;
  sync->nid2 = (uint8_t)(hyp->pci % 3U);
  sync->nid1 = (uint16_t)(hyp->pci / 3U);
  sync->ssb_index = hyp->ssb_idx;
  sync->pbch_dmrs_n_hf = hyp->n_hf;
  sync->pbch_metric = hyp->metric;
  sync->pbch_metric_second = second_metric;
  sync->pbch_best_sss_delta_bias = hyp->sss_delta_bias;
  sync->pbch_best_timing_delta = (int16_t)hyp->timing_delta;
  sync->pbch_best_cfo_delta_hz = hyp->cfo_delta_hz;
}

static uint8_t nr_pbch_lmax_from_block(const nr_iq_block_t *blk)
{
  if (blk && (blk->pbch_lmax == 4U || blk->pbch_lmax == 8U || blk->pbch_lmax == 64U)) {
    return blk->pbch_lmax;
  }
  return (blk && blk->rx_freq_hz > 3000.0e6) ? 8U : 4U;
}

static void nr_pbch_insert_hyp(nr_pbch_hyp_t *hyps, uint32_t max_hyps,
                               uint32_t *count, nr_pbch_hyp_t cand)
{
  uint32_t n = 0U;
  uint32_t pos = 0U;
  if (!hyps || !count || max_hyps == 0U) {
    return;
  }
  n = (*count < max_hyps) ? *count : max_hyps;
  while (pos < n && hyps[pos].metric >= cand.metric) {
    pos++;
  }
  if (pos >= max_hyps) {
    return;
  }
  if (n < max_hyps) {
    n++;
    *count = n;
  }
  for (uint32_t i = n - 1U; i > pos; i--) {
    hyps[i] = hyps[i - 1U];
  }
  hyps[pos] = cand;
}

static void nr_pss_insert_hit(nr_pss_hit_t *hits,
                              int max_hits,
                              uint32_t merge_dist,
                              const nr_pss_hit_t *cand,
                              int *count)
{
  int n = 0;
  int pos = 0;
  if (!hits || !cand || !count || max_hits <= 0) {
    return;
  }

  n = (*count < max_hits) ? *count : max_hits;
  for (int i = 0; i < n; i++) {
    const int32_t d = hits[i].peak_samp - cand->peak_samp;
    if ((uint32_t)((d < 0) ? -d : d) <= merge_dist) {
      if (cand->metric > hits[i].metric) {
        hits[i] = *cand;
      }
      while (i > 0 && hits[i - 1].metric < hits[i].metric) {
        nr_pss_hit_t tmp = hits[i - 1];
        hits[i - 1] = hits[i];
        hits[i] = tmp;
        i--;
      }
      while (i + 1 < n && hits[i + 1].metric > hits[i].metric) {
        nr_pss_hit_t tmp = hits[i + 1];
        hits[i + 1] = hits[i];
        hits[i] = tmp;
        i++;
      }
      return;
    }
  }

  /* A full list may only evict its weakest hit for a better one. */
  if (n == max_hits && cand->metric <= hits[n - 1].metric) {
    return;
  }
  pos = (n < max_hits) ? n : (max_hits - 1);
  while (pos > 0 && hits[pos - 1].metric < cand->metric) {
    if (pos < max_hits) {
      hits[pos] = hits[pos - 1];
    }
    pos--;
  }
  if (pos < max_hits) {
    hits[pos] = *cand;
    if (n < max_hits) {
      (*count)++;
    }
  }
}

int nr_ssb_pss_search(const nr_iq_block_t *blk, nr_pss_hit_t *hits, int max_hits)
{
  if (!blk || !hits || max_hits <= 0) {
    return -1;
  }
  const float fs_hz = (blk->fs_hz > 0.0) ? (float)blk->fs_hz : NR_V0_FS_HZ_FALLBACK;
  const uint32_t ref_len = nr_v0_ssb_nfft(fs_hz);
  const uint32_t ref_cp_len = nr_v0_ssb_symbol_cp_len_fs(fs_hz, 0U);
  const int32_t abs_start_symbol = nr_v0_get_ssb_abs_start_symbol();
  const uint32_t cp_len = (abs_start_symbol >= 0)
      ? nr_ofdm_symbol_cp_len_fs(fs_hz, nr_v0_get_ssb_scs_khz(), (uint32_t)abs_start_symbol)
      : ref_cp_len;
  const uint32_t merge_dist = nr_v0_ssb_cp_len(fs_hz);
  const int target_nid2 = (blk->rx_freq_hz > 0.0 && blk->target_pci >= 0 && blk->target_pci < 1008)
      ? (blk->target_pci % 3)
      : -1;
  const int first_nid2 = target_nid2 < 0 ? 0 : target_nid2;
  const int end_nid2 = target_nid2 < 0 ? pss_sequences : target_nid2 + 1;
  memset(hits, 0, sizeof(nr_pss_hit_t) * (size_t)max_hits);
  if (!blk->rx[0] || blk->nsamps < ref_len + 1U) {
    return -1;
  }

  const c16_t *x = blk->rx[0];
  double avg_pwr = 0.0;
  for (uint32_t n = 0; n < blk->nsamps; n++) {
    const double xr = (double)x[n].r;
    const double xq = (double)x[n].i;
    avg_pwr += xr * xr + xq * xq;
  }
  avg_pwr /= (double)blk->nsamps;
  if (avg_pwr < NR_V0_MIN_PWR) {
    return -1;
  }

  pss_workspace_t *ws = get_pss_workspace();
  if (!ws || ref_len + ref_cp_len > pss_ref_capacity) {
    return -1;
  }
  prepare_pss_references(ws, ref_len, ref_cp_len, fs_hz, blk->ssb_freq_offset_hz, first_nid2, end_nid2);
  /* Preserve the original stride and strict end-of-block test. Use direct
   * correlation for short scans or if the optional FFT workspace fails. */
  const uint32_t positions = (blk->nsamps - ref_len - 1U) / pss_step + 1U;
  const int use_fft = positions >= ref_len / 2U && prepare_pss_fft(ws, first_nid2, end_nid2) == 0;
  const uint32_t chunk_positions = use_fft ? (ws->fft_len - ref_len) / pss_step + 1U : positions;
  const uint32_t stride = ws->fft_len / pss_step;
  uint8_t ants = blk->rx_ant ? blk->rx_ant : 1U;
  if (ants > NR_TOA_MAX_RX_ANT) {
    ants = NR_TOA_MAX_RX_ANT;
  }

  const int monitor_capture = nr_monitor_capturing();
  double avg_corr[pss_sequences] = {0.0};
  int found = 0;
  double peak_value = -1.0;
  int peak_nid2 = first_nid2;
  for (uint32_t first = 0; first < positions;) {
    uint32_t count = positions - first;
    if (count > chunk_positions) {
      count = chunk_positions;
    }
    if (use_fft) {
      /* Lag zero starts at the first useful sample. Keep only lags whose
       * full reference window is in this block, with overlap into the next. */
      pss_fft_power(ws, blk, ants, pss_step * first, count, first_nid2, end_nid2);
    }
    for (uint32_t lag = 0; lag < count; ++lag) {
      const uint32_t n = pss_step * (first + lag);
      for (int nid2 = first_nid2; nid2 < end_nid2; ++nid2) {
        double corr = 0.0;
        if (use_fft) {
          corr = ws->powers[(uint32_t)nid2 * stride + lag];
        } else {
          const pss_reference_t *ref = &ws->ref[nid2];
          for (uint8_t ant = 0; ant < ants; ++ant) {
            corr += nr_v0_corr_power_td(blk->rx[ant], n, ref->i + ref_cp_len, ref->q + ref_cp_len, ref_len);
          }
        }
        if (monitor_capture) nr_monitor_pss(n, nid2, corr, blk->nsamps, pss_step);
        avg_corr[nid2] += corr;
        if (corr > peak_value) {
          peak_value = corr;
          peak_nid2 = nid2;
        }
        const nr_pss_hit_t cand = {
            .peak_samp = (int32_t)((n >= cp_len) ? (n - cp_len) : 0U),
            .metric = (float)corr,
            .nid2 = (uint8_t)nid2};
        nr_pss_insert_hit(hits, max_hits, merge_dist, &cand, &found);
      }
    }
    first += count;
  }
  for (int nid2 = first_nid2; nid2 < end_nid2; ++nid2) {
    avg_corr[nid2] /= positions;
  }
  if (found <= 0 || peak_value < 5.0 * avg_corr[peak_nid2]) {
    return -1;
  }

  for (int h = 0; h < found && h < max_hits; h++) {
    const uint8_t nid2 = hits[h].nid2;
    uint32_t pss_h = (uint32_t)hits[h].peak_samp + cp_len;
    const pss_reference_t *ref = &ws->ref[nid2];
    float cfo_h = nr_v0_estimate_cfo_hz_oai(x, pss_h, ref->i + ref_cp_len, ref->q + ref_cp_len, ref_len, fs_hz);
    if (cfo_h > 15000.0f) cfo_h = 15000.0f;
    if (cfo_h < -15000.0f) cfo_h = -15000.0f;
    hits[h].metric = (avg_corr[nid2] > 0.0) ? (float)((double)hits[h].metric / avg_corr[nid2]) : 0.0f;
    hits[h].coarse_cfo_hz = cfo_h;
  }
  return 0;
}

typedef struct {
  uint16_t nid1;
  int16_t delta;
  float metric;
} nr_sss_hyp_t;

static uint32_t nr_sss_pack_pci(uint16_t nid1, uint8_t nid2)
{
  return (uint32_t)(3U * nid1 + nid2);
}

static void nr_sss_insert_hyp(nr_sss_hyp_t *hyps, uint32_t max_hyps, nr_sss_hyp_t cand)
{
  uint32_t pos = 0U;
  uint32_t n = 0U;
  if (!hyps || max_hyps == 0U) {
    return;
  }
  while (n < max_hyps && hyps[n].metric > 0.0f) {
    if (hyps[n].nid1 == cand.nid1) {
      if (cand.metric > hyps[n].metric) {
        hyps[n] = cand;
      }
      return;
    }
    n++;
  }
  while (pos < n && hyps[pos].metric >= cand.metric) {
    pos++;
  }
  if (pos >= max_hyps) {
    return;
  }
  if (n < max_hyps) {
    n++;
  }
  for (uint32_t i = n - 1U; i > pos; i--) {
    hyps[i] = hyps[i - 1U];
  }
  hyps[pos] = cand;
}

/* PSS scans use a four-sample stride. Refine the peak on the sample grid
 * before SSS/PBCH: a CRC can pass one or two samples off the true peak. */
static int32_t refine_pss_peak(const nr_iq_block_t *blk, const nr_pss_hit_t *hit, float fs_hz)
{
  const uint32_t nfft = nr_v0_ssb_nfft(fs_hz);
  const uint32_t ref_cp = nr_v0_ssb_symbol_cp_len_fs(fs_hz, 0U);
  const int32_t sym = nr_v0_get_ssb_abs_start_symbol();
  const uint32_t cp = sym < 0 ? ref_cp : nr_ofdm_symbol_cp_len_fs(fs_hz, nr_v0_get_ssb_scs_khz(), (uint32_t)sym);
  pss_workspace_t *ws = get_pss_workspace();
  if (!ws || !nfft || nfft + ref_cp > pss_ref_capacity) {
    return hit->peak_samp;
  }
  prepare_pss_references(ws, nfft, ref_cp, fs_hz, blk->ssb_freq_offset_hz, hit->nid2, hit->nid2 + 1);
  const pss_reference_t *ref = &ws->ref[hit->nid2];
  int32_t best = hit->peak_samp;
  double peak = 0.0;
  const unsigned ants = blk->rx_ant ? blk->rx_ant : 1U;
  for (int d = -pss_step / 2; d <= pss_step / 2; ++d) {
    const int64_t pos = (int64_t)hit->peak_samp + d;
    if (pos < 0 || pos > INT32_MAX || pos + cp + nfft > blk->nsamps) continue;
    double power = 0.0;
    for (unsigned a = 0; a < ants && a < NR_TOA_MAX_RX_ANT; ++a) {
      power += nr_v0_corr_power_td(blk->rx[a], (uint32_t)pos + cp, ref->i + ref_cp, ref->q + ref_cp, nfft);
    }
    if (power > peak) {
      peak = power;
      best = (int32_t)pos;
    }
  }
  return best;
}

/* Extra SSS check in a locally flat channel. A common complex
 * gain cancels in this projection. Do not quantize the received SSS or
 * divide by 127 independent, possibly noisy PSS estimates. */
static float sss_coherence(const nr_ssb_grid_t *grid, const float *ref)
{
  double re = 0.0, im = 0.0, power = 0.0;
  for (unsigned m = 0; m < NR_V0_PSS_LEN; ++m) {
    const cf32_t y = grid->re[2][56U + m];
    re += (double)y.r * ref[m];
    im += (double)y.i * ref[m];
    power += (double)y.r * y.r + (double)y.i * y.i;
  }
  return power > 0.0 ? (float)((re * re + im * im) / (power * NR_V0_PSS_LEN)) : 0.0f;
}

int nr_ssb_refine_sync(const nr_iq_block_t *blk, const nr_pss_hit_t *hit,
                       nr_sync_state_t *sync)
{
  enum { MAX_SSS_HYPS = NR_MAX_PCI_HYPS };
  nr_sss_hyp_t sss_hyps[MAX_SSS_HYPS];
  int delta_list[5];
  uint32_t delta_count = 0U;
  if (!blk || !hit || !sync) {
    return -1;
  }
  const float fs_hz = (blk->fs_hz > 0.0) ? (float)blk->fs_hz : NR_V0_FS_HZ_FALLBACK;
  memset(sync, 0, sizeof(*sync));
  memset(sss_hyps, 0, sizeof(sss_hyps));

  if (hit->metric < 5.0f || hit->nid2 >= pss_sequences || hit->peak_samp < 0) {
    sync->locked = 0;
    return -1;
  }

  const float cfo_hz = hit->coarse_cfo_hz;
  const uint8_t nid2 = hit->nid2;
  const int target_nid1 = (blk->rx_freq_hz > 0.0 && blk->target_pci >= 0 && blk->target_pci < 1008 &&
                           (uint8_t)(blk->target_pci % 3) == nid2)
      ? (blk->target_pci / 3)
      : -1;

  enum { NID1_MAX = 336 };
  int best_nid1 = 0;
  int coherent_nid1 = -1;
  float coherence = 0.0f, runner_up = 0.0f;
  int32_t best_abs_metric = INT32_MIN;
  float best_metric = -1.0f;
  float second_metric = -1.0f;
  int best_sss_delta = 0;
  float rx_i[NR_V0_PSS_LEN];
  float rx_q[NR_V0_PSS_LEN];
  float sss_ref[NR_V0_PSS_LEN];
  int16_t sss_i16[NR_V0_PSS_LEN];
  int16_t sss_q16[NR_V0_PSS_LEN];
  const uint32_t cp = nr_v0_ssb_cp_len(fs_hz);

  const int delta_step = (int)((cp / 4U) ? (cp / 4U) : 1U);
  delta_list[delta_count++] = 0;
  delta_list[delta_count++] = -delta_step;
  delta_list[delta_count++] = delta_step;
  delta_list[delta_count++] = -2 * delta_step;
  delta_list[delta_count++] = 2 * delta_step;
  sync->coarse_offset_samp = refine_pss_peak(blk, hit, fs_hz);
  sync->cum_tracking_shift_samp = 0;
  for (uint32_t di = 0U; di < delta_count; di++) {
    const int delta = delta_list[di];
    nr_ssb_window_t fd_win;
    nr_ssb_grid_t fd_grid;
    if (nr_ssb_extract_window_shifted(blk, sync, delta, &fd_win) == 0 &&
        nr_ssb_demod(blk, &fd_win, cfo_hz, &fd_grid) == 0 &&
        fd_grid.valid &&
        nr_sss_extract_fd_from_grid(&fd_grid, nid2, rx_i, rx_q) == 0) {
      for (uint32_t m = 0U; m < NR_V0_PSS_LEN; m++) {
        sss_i16[m] = nr_sss_clip_i16(rx_i[m] * 32767.0f);
        sss_q16[m] = nr_sss_clip_i16(rx_q[m] * 32767.0f);
      }
      const int nid1_begin = (target_nid1 >= 0) ? target_nid1 : 0;
      const int nid1_end = (target_nid1 >= 0) ? (target_nid1 + 1) : NID1_MAX;
      for (int nid1 = nid1_begin; nid1 < nid1_end; nid1++) {
        float metric_norm = -1.0f;
        int32_t best_phase_metric = INT32_MIN;
        double px = 0.0;
        double pp = 0.0;
        nr_v0_sss_build_fd(nid1, nid2, sss_ref, NR_V0_PSS_LEN);
        if (delta == 0) {
          const float value = sss_coherence(&fd_grid, sss_ref);
          if (value > coherence) {
            runner_up = coherence;
            coherence = value;
            coherent_nid1 = nid1;
          } else if (value > runner_up) {
            runner_up = value;
          }
        }
        for (uint32_t m = 0U; m < NR_V0_PSS_LEN; m++) {
          const double xr = (double)sss_i16[m];
          const double xq = (double)sss_q16[m];
          const double sr = (double)sss_ref[m];
          px += xr * xr + xq * xq;
          pp += sr * sr;
        }
        for (uint32_t phase = 0U; phase < NR_V0_SSS_PHASE_HYPOTHESES; phase++) {
          int32_t metric_re = 0;
          for (uint32_t m = 0U; m < NR_V0_PSS_LEN; m++) {
            const int32_t rotated_re =
                ((int32_t)g_oai_phase_nr[phase].r * (int32_t)sss_i16[m] -
                 (int32_t)g_oai_phase_nr[phase].i * (int32_t)sss_q16[m]) >> 15;
            const int32_t d = (sss_ref[m] >= 0.0f) ? 1 : -1;
            metric_re += d * rotated_re;
          }
          if (metric_re > best_phase_metric) {
            best_phase_metric = metric_re;
          }
        }
        metric_norm = (float)((double)best_phase_metric / (sqrt(px * pp) + 1.0e-9));
        if (best_phase_metric > best_abs_metric) {
          best_abs_metric = best_phase_metric;
          second_metric = best_metric;
          best_metric = metric_norm;
          best_nid1 = nid1;
          best_sss_delta = delta;
        } else if (metric_norm > second_metric) {
          second_metric = metric_norm;
        }
        nr_sss_insert_hyp(sss_hyps, MAX_SSS_HYPS,
                          (nr_sss_hyp_t){.nid1 = (uint16_t)nid1, .delta = (int16_t)delta, .metric = metric_norm});
      }
    }
  }
  if (best_abs_metric == INT32_MIN) {
    sync->locked = 0;
    return -1;
  }

  /* The limited phase search can miss an inverted SSS. At the refined PSS
   * timing require 8x the mean noise projection for a configured PCI. For
   * blind search require 16x plus a clear lead over the other sequences.
   * As before, only a valid PBCH/MIB may establish lock. */
  const int strong_blind = target_nid1 < 0 && coherence >= 16.0f / NR_V0_PSS_LEN &&
                           coherence >= 2.0f * runner_up;
  const int known_retry = target_nid1 >= 0 && best_abs_metric < NR_V0_SSS_METRIC_FLOOR &&
                          coherence >= 8.0f / NR_V0_PSS_LEN;
  if (strong_blind || known_retry) {
    best_nid1 = coherent_nid1;
    best_sss_delta = 0;
    best_metric = sqrtf(coherence);
  } else if (best_abs_metric < NR_V0_SSS_METRIC_FLOOR) {
    return -1;
  }

  /* Candidate-only output: final lock is decided in provider after
   * multi-stage consistency/PBCH confirmation gates. */
  sync->locked = 0;
  /* Keep the coarse timing anchored at the PSS hit.  The SSS-selected delta
   * is carried as a candidate bias into PBCH ranking/confirmation and only
   * folded back once PBCH has validated the hypothesis. */
  sync->frac_offset_samp = 0.0f;
  sync->cfo_hz = hit->coarse_cfo_hz;
  sync->nid2 = nid2;
  sync->nid1 = (uint16_t)best_nid1;
  sync->pci = (uint16_t)(3U * (uint16_t)best_nid1 + (uint16_t)nid2);
  sync->pci_full = sync->pci;
  sync->ssb_index = 0;
  sync->sfn = 0;
  sync->slot = 0;
  sync->snr_db = 10.0f * log10f(best_metric + 1.0f);
  sync->pss_metric = hit->metric;
  sync->pbch_ok = 0;
  sync->pbch_confirmed = 0;
  sync->mib_ok = 0;
  sync->mib_payload = 0U;
  memset(&sync->mib, 0, sizeof(sync->mib));
  sync->pbch_metric = 0.0f;
  sync->pbch_metric_second = 0.0f;
  sync->pbch_fail_stage = NR_PBCH_FAIL_NONE;
  sync->lock_confidence = best_metric;
  sync->last_gscn = -1;
  sync->overflow_seen = 0;
  sync->pci_hyp_count = 0U;
  sync->pci_hyp[sync->pci_hyp_count] = sync->pci;
  sync->pci_hyp_delta[sync->pci_hyp_count] = (int16_t)best_sss_delta;
  sync->pci_hyp_metric[sync->pci_hyp_count] = best_metric;
  sync->pci_hyp_count = 1U;
  for (uint32_t i = 0U; i < MAX_SSS_HYPS && sync->pci_hyp_count < MAX_SSS_HYPS; i++) {
    if (sss_hyps[i].metric <= 0.0f) {
      continue;
    }
    if (nr_sss_pack_pci(sss_hyps[i].nid1, nid2) == sync->pci) {
      continue;
    }
    sync->pci_hyp[sync->pci_hyp_count] = (uint16_t)(3U * sss_hyps[i].nid1 + (uint16_t)nid2);
    sync->pci_hyp_delta[sync->pci_hyp_count] = sss_hyps[i].delta;
    sync->pci_hyp_metric[sync->pci_hyp_count] = sss_hyps[i].metric;
    sync->pci_hyp_count++;
  }
  return 0;
}

static void mark_pbch_window(const nr_iq_block_t *blk, nr_sync_state_t *sync)
{
  nr_ssb_window_t win;
  if (nr_ssb_extract_window(blk, sync, &win) || blk->ts_first > UINT64_MAX - win.start_samp) return;
  sync->pbch_ref_tick = blk->ts_first + win.start_samp;
  sync->pbch_ref_valid = 1U;
}

int nr_ssb_pbch_decode(const nr_iq_block_t *blk, nr_sync_state_t *sync)
{
  static const int32_t timing_deltas[] = {0, -1, 1, -2, 2, -3, 3};
  static const float cfo_deltas_hz[] = {0.0f, -500.0f, 500.0f};
  static const uint8_t k_pbch_ssb_candidates = 8U;
  enum { MAX_PBCH_HYPS = 16 };
  static uint32_t pbch_dbg_cnt = 0U;
  nr_ssb_grid_t grids[(sizeof(timing_deltas) / sizeof(timing_deltas[0])) *
                      (sizeof(cfo_deltas_hz) / sizeof(cfo_deltas_hz[0]))];
  nr_pbch_hyp_t hyps[MAX_PBCH_HYPS];
  nr_pbch_hyp_t best_hyp;
  nr_pbch_hyp_t best_llr_hyp;
  uint8_t pci_hyp_count = 1U;
  uint32_t timing_count = sizeof(timing_deltas) / sizeof(timing_deltas[0]);
  uint32_t cfo_count = sizeof(cfo_deltas_hz) / sizeof(cfo_deltas_hz[0]);
  uint8_t ssb_candidate_count = k_pbch_ssb_candidates;
  uint8_t ssb_candidate_start = 0U;
  uint8_t n_hf_count = 1U;
  uint8_t pbch_lmax = 8U;
  uint32_t decode_hyp_count = 0U;
  uint32_t hyp_count = 0U;
  int32_t best_timing_delta = 0;
  int16_t best_sss_delta_bias = 0;
  float best_cfo_delta_hz = 0.0f;
  if (!blk || !sync) {
    return -1;
  }
  uint16_t best_pci = sync->pci;
  sync->pbch_ref_valid = 0U;
  pbch_lmax = nr_pbch_lmax_from_block(blk);
  sync->pbch_lmax = pbch_lmax;
  ssb_candidate_count = (pbch_lmax == 4U) ? 4U : k_pbch_ssb_candidates;
  if (blk->target_ssb_index >= 0 && blk->target_ssb_index < (int32_t)ssb_candidate_count) {
    ssb_candidate_start = (uint8_t)blk->target_ssb_index;
    ssb_candidate_count = 1U;
    sync->ssb_index = ssb_candidate_start;
  }
  n_hf_count = (pbch_lmax == 4U) ? 2U : 1U;
  float best_metric = -1.0f;
  float second_metric = -1.0f;
  float best_llr_metric = -1.0f;
  float hyp_llr_mean_abs[4] = {0};
  float hyp_llr_max_abs[4] = {0};
  float hyp_llr_pos_frac[4] = {0};
  uint8_t best_ssb_idx = 0U;
  uint8_t best_n_hf = 0U;
  float best_noise_var = 1.0f;
  float best_cpe_rad = 0.0f;
  int best_llr_valid = 0;
  memset(grids, 0, sizeof(grids));
  memset(hyps, 0, sizeof(hyps));
  memset(&best_hyp, 0, sizeof(best_hyp));
  memset(&best_llr_hyp, 0, sizeof(best_llr_hyp));

  if (sync->pci_hyp_count > 0U) {
    pci_hyp_count = (sync->pci_hyp_count < NR_MAX_PCI_HYPS) ? sync->pci_hyp_count : NR_MAX_PCI_HYPS;
  }
  if (blk && blk->target_pci >= 0 && blk->target_pci < 1008) {
    pci_hyp_count = 1U;
  }

  sync->pbch_ok = 0;
  sync->pbch_confirmed = 0;
  sync->mib_ok = 0;
  sync->mib_payload = 0U;
  memset(&sync->mib, 0, sizeof(sync->mib));
  sync->pbch_metric = 0.0f;
  sync->pbch_metric_second = 0.0f;
  sync->pbch_fail_stage = NR_PBCH_FAIL_NONE;
  sync->pbch_llr_valid = 0U;
  sync->pbch_best_sss_delta_bias = 0;
  sync->pbch_best_timing_delta = 0;
  sync->pbch_best_cfo_delta_hz = 0.0f;
  sync->pbch_best_phase_deg = 0.0f;
  sync->pbch_dmrs_n_hf = 0U;
  sync->pbch_noise_var = 1.0f;
  sync->pbch_cpe_rad = 0.0f;
  memset(sync->pbch_llr, 0, sizeof(sync->pbch_llr));

  /* OAI-like first try: trust the SSS-selected PCI and the current coarse
   * timing/CFO state before exploring ranked PBCH alternatives. */
  {
    nr_ssb_window_t win0;
    nr_ssb_grid_t grid0;
    float llr0[864];
    float dmrs0 = -1.0f;
    float noise0 = 1.0f;
    float cpe0 = 0.0f;
    if (nr_ssb_extract_window(blk, sync, &win0) == 0 &&
        nr_ssb_demod(blk, &win0, sync->cfo_hz, &grid0) == 0 &&
        grid0.valid) {
      for (uint8_t n_hf = 0U; n_hf < n_hf_count; n_hf++) {
        if (nr_pbch_prepare_flat(&grid0, sync->pci, sync->ssb_index, n_hf,
                                 &dmrs0, &noise0, &cpe0, llr0) != 0) {
          continue;
        }
        nr_sync_state_t trial0 = *sync;
        trial0.pbch_dmrs_n_hf = n_hf;
        trial0.pbch_lmax = pbch_lmax;
        if (nr_pbch_decode_candidate(&grid0, &trial0, llr0, &noise0, &cpe0) == 0) {
          *sync = trial0;
          sync->pbch_ok = 1;
          sync->pbch_fail_stage = NR_PBCH_FAIL_NONE;
          sync->pbch_metric = dmrs0;
          sync->pbch_llr_valid = 1U;
          sync->pbch_noise_var = noise0;
          sync->pbch_cpe_rad = cpe0;
          memcpy(sync->pbch_llr, llr0, sizeof(llr0));
          mark_pbch_window(blk, sync);
          printf("pbch_bch: ok pci=%u ssb=%u nhf=%u dmrs=%.3f dt=0 dcfo=0.0 pss=%.3f snr=%.2f sfn=%u mib=0x%06x\n",
                 (unsigned)sync->pci, (unsigned)sync->ssb_index, (unsigned)n_hf,
                 dmrs0, sync->pss_metric, sync->snr_db,
                 (unsigned)sync->sfn, (unsigned)sync->mib_payload);
          return 0;
        }
      }
    }
  }

  if ((pbch_dbg_cnt % 20U) == 0U) {
    printf("pbch_grid: pci=%u target=%d target_ssb=%d pci_hyp=%u timing=%u cfo=%u lmax=%u ssb_candidates=%u n_hf=%u ssb_off=%.1f coarse_offset=%d cfo=%.2f pss=%.3f snr=%.2f\n",
           (unsigned)sync->pci,
           blk ? blk->target_pci : -1,
           blk ? blk->target_ssb_index : -1,
           (unsigned)pci_hyp_count,
           timing_count,
           cfo_count,
           (unsigned)pbch_lmax,
           (unsigned)ssb_candidate_count,
           (unsigned)n_hf_count,
           blk ? blk->ssb_freq_offset_hz : 0.0,
           sync->coarse_offset_samp,
           sync->cfo_hz,
           sync->pss_metric,
           sync->snr_db);
  }

  const int profile = nr_pbch_profile_enabled();
  clock_t grid_ticks = 0, dmrs_ticks = 0;
  unsigned grid_calls = 0, dmrs_calls = 0;
  for (uint32_t p = 0U; p < pci_hyp_count; p++) {
    const uint16_t pci = (sync->pci_hyp_count > 0U) ? sync->pci_hyp[p] : sync->pci;
    const int16_t sss_delta_bias =
        (sync->pci_hyp_count > 0U) ? (int16_t)(sync->pci_hyp_delta[p] - sync->pci_hyp_delta[0]) : 0;
    for (uint32_t g = 0U; g < timing_count; g++) {
      for (uint32_t c = 0U; c < cfo_count; c++) {
        nr_ssb_window_t win;
        const int32_t total_delta = timing_deltas[g] + (int32_t)sss_delta_bias;
        const uint32_t grid_idx = g * (uint32_t)(sizeof(cfo_deltas_hz) / sizeof(cfo_deltas_hz[0])) + c;
        const clock_t grid_start = nr_pbch_profile_start(profile);
        const int grid_failed = nr_ssb_extract_window_shifted(blk, sync, total_delta, &win) != 0 ||
            nr_ssb_demod(blk, &win, sync->cfo_hz + cfo_deltas_hz[c], &grids[grid_idx]) != 0 ||
            !grids[grid_idx].valid;
        nr_pbch_profile_accumulate(grid_start, &grid_ticks);
        ++grid_calls;
        if (grid_failed) {
          continue;
        }
        float best_ssb_metric_for_pci = -1.0f;
        uint8_t best_ssb_for_pci = 0;
        uint8_t best_n_hf_for_pci = 0;
        float second_ssb_metric_for_pci = -1.0f;
        const clock_t dmrs_start = nr_pbch_profile_start(profile);
        dmrs_calls += (unsigned)ssb_candidate_count * n_hf_count;
        for (uint8_t s = 0U; s < ssb_candidate_count; s++) {
          const uint8_t ssb_idx = (uint8_t)(ssb_candidate_start + s);
          for (uint8_t n_hf = 0U; n_hf < n_hf_count; n_hf++) {
            const float metric = nr_ssb_pbch_dmrs_corr_metric(&grids[grid_idx], pci, ssb_idx, n_hf);
            if (metric < 0.0f) {
              continue;
            }
            if (metric > best_ssb_metric_for_pci) {
              second_ssb_metric_for_pci = best_ssb_metric_for_pci;
              best_ssb_metric_for_pci = metric;
              best_ssb_for_pci = ssb_idx;
              best_n_hf_for_pci = n_hf;
            } else if (metric > second_ssb_metric_for_pci) {
              second_ssb_metric_for_pci = metric;
            }
            {
              nr_pbch_hyp_t hyp;
              hyp.pci = pci;
              hyp.grid_idx = (uint8_t)grid_idx;
              hyp.sss_delta_bias = sss_delta_bias;
              hyp.timing_delta = timing_deltas[g];
              hyp.cfo_delta_hz = cfo_deltas_hz[c];
              hyp.ssb_idx = ssb_idx;
              hyp.n_hf = n_hf;
              hyp.metric = metric;
              nr_pbch_insert_hyp(hyps, MAX_PBCH_HYPS, &hyp_count, hyp);
            }
          }
        }
        if (best_ssb_metric_for_pci >= 0.0f) {
          if (best_ssb_metric_for_pci > best_metric) {
            second_metric = best_metric;
            best_metric = best_ssb_metric_for_pci;
            best_pci = pci;
            best_ssb_idx = best_ssb_for_pci;
            best_n_hf = best_n_hf_for_pci;
            best_sss_delta_bias = sss_delta_bias;
            best_timing_delta = timing_deltas[g];
            best_cfo_delta_hz = cfo_deltas_hz[c];
            best_hyp = (nr_pbch_hyp_t){
                .pci = pci,
                .grid_idx = (uint8_t)grid_idx,
                .sss_delta_bias = sss_delta_bias,
                .timing_delta = timing_deltas[g],
                .cfo_delta_hz = cfo_deltas_hz[c],
                .ssb_idx = best_ssb_for_pci,
                .n_hf = best_n_hf_for_pci,
                .metric = best_ssb_metric_for_pci};
          } else if (best_ssb_metric_for_pci > second_metric) {
            second_metric = best_ssb_metric_for_pci;
          }
        }
        if (second_ssb_metric_for_pci >= 0.0f && second_ssb_metric_for_pci > second_metric) {
          second_metric = second_ssb_metric_for_pci;
        }
        nr_pbch_profile_accumulate(dmrs_start, &dmrs_ticks);
      }
    }
  }

  if (profile) {
    nr_pbch_profile_report("candidate_grid", grid_ticks, grid_calls);
    nr_pbch_profile_report("dmrs_rank", dmrs_ticks, dmrs_calls);
  }
  if (best_metric >= 0.0f) {
    nr_pbch_sync_apply_hyp(sync, &best_hyp, second_metric);
  } else {
    sync->pbch_metric = best_metric;
    sync->pbch_metric_second = second_metric;
    sync->pci = best_pci;
    sync->pci_full = best_pci;
    sync->nid2 = (uint8_t)(best_pci % 3U);
    sync->nid1 = (uint16_t)(best_pci / 3U);
    sync->ssb_index = best_ssb_idx;
    sync->pbch_dmrs_n_hf = best_n_hf;
  }
  decode_hyp_count = hyp_count;
  if (blk && blk->target_pci >= 0 && blk->target_pci < 1008 && decode_hyp_count > 8U) {
    decode_hyp_count = 8U;
  }

  for (uint32_t h = 0U; h < decode_hyp_count; h++) {
    float llr_base[864];
    float noise_var = 1.0f;
    float cpe_rad = 0.0f;
    float dmrs_metric = -1.0f;
    const nr_pbch_hyp_t hyp = hyps[h];
    float hyp_metric = hyp.metric;
    nr_ssb_grid_t decode_grid;
    {
      nr_ssb_window_t dwin;
      const int32_t dtotal = hyp.timing_delta + (int32_t)hyp.sss_delta_bias;
      if (nr_ssb_extract_window_shifted(blk, sync, dtotal, &dwin) != 0 ||
          nr_ssb_demod(blk, &dwin, sync->cfo_hz + hyp.cfo_delta_hz, &decode_grid) != 0 ||
          !decode_grid.valid) {
        continue;
      }
    }
    if (nr_pbch_prepare_flat(&decode_grid, hyp.pci, hyp.ssb_idx, hyp.n_hf,
                             &dmrs_metric, &noise_var, &cpe_rad, llr_base) != 0) {
      continue;
    }
    if (h < 4U) {
      double sum_abs = 0.0;
      float max_abs = 0.0f;
      uint32_t pos = 0U;
      for (uint32_t e = 0U; e < 864U; e++) {
        const float a = fabsf(llr_base[e]);
        sum_abs += a;
        if (a > max_abs) {
          max_abs = a;
        }
        if (llr_base[e] > 0.0f) {
          pos++;
        }
      }
      hyp_llr_mean_abs[h] = (float)(sum_abs / 864.0);
      hyp_llr_max_abs[h] = max_abs;
      hyp_llr_pos_frac[h] = (float)pos / 864.0f;
    }
    if (dmrs_metric > hyp_metric) {
      hyp_metric = dmrs_metric;
    }
    if (!best_llr_valid || hyp_metric > best_llr_metric) {
      best_llr_metric = hyp_metric;
      best_llr_hyp = hyp;
      best_llr_hyp.metric = hyp_metric;
      best_noise_var = noise_var;
      best_cpe_rad = cpe_rad;
      best_llr_valid = 1;
      memcpy(sync->pbch_llr, llr_base, sizeof(llr_base));
      sync->pbch_llr_valid = 1U;
      sync->pbch_noise_var = noise_var;
      sync->pbch_cpe_rad = cpe_rad;
    }
    {
      nr_sync_state_t trial = *sync;
      nr_pbch_sync_apply_hyp(&trial, &hyp, second_metric);
      if (nr_pbch_decode_candidate(&decode_grid, &trial, llr_base, &noise_var, &cpe_rad) == 0) {
        *sync = trial;
        sync->pbch_ok = 1;
        sync->pbch_fail_stage = NR_PBCH_FAIL_NONE;
        sync->coarse_offset_samp += hyp.sss_delta_bias;
        sync->coarse_offset_samp += hyp.timing_delta;
        sync->cfo_hz += hyp.cfo_delta_hz;
        mark_pbch_window(blk, sync);
        sync->pbch_llr_valid = 1U;
        sync->pbch_noise_var = noise_var;
        sync->pbch_cpe_rad = cpe_rad;
        memcpy(sync->pbch_llr, llr_base, sizeof(llr_base));
        if (hyp.metric > sync->lock_confidence) {
          sync->lock_confidence = hyp.metric;
        }
        printf("pbch_bch: ok pci=%u ssb=%u nhf=%u dmrs=%.3f dt=%d dcfo=%.1f pss=%.3f snr=%.2f sfn=%u mib=0x%06x\n",
               (unsigned)sync->pci, (unsigned)sync->ssb_index, (unsigned)hyp.n_hf,
               hyp.metric, hyp.timing_delta, hyp.cfo_delta_hz,
               sync->pss_metric, sync->snr_db,
               (unsigned)sync->sfn, (unsigned)sync->mib_payload);
        return 0;
      }
    }
  }

  if (best_llr_valid) {
    nr_pbch_sync_apply_hyp(sync, &best_llr_hyp, second_metric);
    sync->coarse_offset_samp += best_llr_hyp.sss_delta_bias;
    sync->coarse_offset_samp += best_llr_hyp.timing_delta;
    sync->cfo_hz += best_llr_hyp.cfo_delta_hz;
    sync->pbch_llr_valid = 1U;
    sync->pbch_noise_var = best_noise_var;
    sync->pbch_cpe_rad = best_cpe_rad;
  } else if (best_metric >= 0.0f) {
    nr_pbch_sync_apply_hyp(sync, &best_hyp, second_metric);
    sync->coarse_offset_samp += best_hyp.sss_delta_bias;
    sync->coarse_offset_samp += best_hyp.timing_delta;
    sync->cfo_hz += best_hyp.cfo_delta_hz;
  }

  if (decode_hyp_count == 0U) {
    sync->pbch_fail_stage = NR_PBCH_FAIL_DEMOD;
  } else if (best_metric < 0.25f) {
    sync->pbch_fail_stage = NR_PBCH_FAIL_DMRS_WEAK;
  } else if (second_metric > 0.0f && best_metric < (second_metric * 1.03f)) {
    sync->pbch_fail_stage = NR_PBCH_FAIL_DMRS_AMBIG;
  } else {
    sync->pbch_fail_stage = NR_PBCH_FAIL_BCH;
  }
  pbch_dbg_cnt++;
  printf("pbch_bch: crc-fail pci=%u ssb=%u nhf=%u dmrs=%.3f second=%.3f ds=%d dt=%d dcfo=%.1f pss=%.3f snr=%.2f grid=%ux%u hyps=%u\n",
         (unsigned)sync->pci, (unsigned)best_ssb_idx, (unsigned)best_n_hf,
         best_metric, second_metric, best_sss_delta_bias, best_timing_delta, best_cfo_delta_hz,
         sync->pss_metric, sync->snr_db,
         timing_count,
         cfo_count,
         decode_hyp_count);
  if (decode_hyp_count > 0U) {
    printf("pbch_hyp_top: h0=%u/%u/dt%d/cfo%.0f/%.3f h1=%u/%u/dt%d/cfo%.0f/%.3f h2=%u/%u/dt%d/cfo%.0f/%.3f h3=%u/%u/dt%d/cfo%.0f/%.3f\n",
           (unsigned)hyps[0].ssb_idx, (unsigned)hyps[0].n_hf, hyps[0].timing_delta, hyps[0].cfo_delta_hz, hyps[0].metric,
           (decode_hyp_count > 1U) ? (unsigned)hyps[1].ssb_idx : 255U,
           (decode_hyp_count > 1U) ? (unsigned)hyps[1].n_hf : 255U,
           (decode_hyp_count > 1U) ? hyps[1].timing_delta : 0,
           (decode_hyp_count > 1U) ? hyps[1].cfo_delta_hz : 0.0f,
           (decode_hyp_count > 1U) ? hyps[1].metric : 0.0f,
           (decode_hyp_count > 2U) ? (unsigned)hyps[2].ssb_idx : 255U,
           (decode_hyp_count > 2U) ? (unsigned)hyps[2].n_hf : 255U,
           (decode_hyp_count > 2U) ? hyps[2].timing_delta : 0,
           (decode_hyp_count > 2U) ? hyps[2].cfo_delta_hz : 0.0f,
           (decode_hyp_count > 2U) ? hyps[2].metric : 0.0f,
           (decode_hyp_count > 3U) ? (unsigned)hyps[3].ssb_idx : 255U,
           (decode_hyp_count > 3U) ? (unsigned)hyps[3].n_hf : 255U,
           (decode_hyp_count > 3U) ? hyps[3].timing_delta : 0,
           (decode_hyp_count > 3U) ? hyps[3].cfo_delta_hz : 0.0f,
           (decode_hyp_count > 3U) ? hyps[3].metric : 0.0f);
    printf("pbch_llr_top: h0=ma%.3f/mx%.3f/p%.3f h1=ma%.3f/mx%.3f/p%.3f h2=ma%.3f/mx%.3f/p%.3f h3=ma%.3f/mx%.3f/p%.3f\n",
           hyp_llr_mean_abs[0], hyp_llr_max_abs[0], hyp_llr_pos_frac[0],
           hyp_llr_mean_abs[1], hyp_llr_max_abs[1], hyp_llr_pos_frac[1],
           hyp_llr_mean_abs[2], hyp_llr_max_abs[2], hyp_llr_pos_frac[2],
           hyp_llr_mean_abs[3], hyp_llr_max_abs[3], hyp_llr_pos_frac[3]);
  }
  return -1;
}

int nr_ssb_track_cfo(const nr_iq_block_t *blk, nr_sync_state_t *sync)
{
  nr_ssb_window_t win;
  nr_ssb_grid_t grid;
  const float fs_hz = (blk && blk->fs_hz > 0.0) ? (float)blk->fs_hz : NR_V0_FS_HZ_FALLBACK;
  const uint32_t ref_len = nr_v0_ssb_sym_len_fs(fs_hz);
  float cp_cfo = 0.0f;
  if (!blk || !sync) {
    return -1;
  }
  if (!blk->rx[0]) {
    return -1;
  }
  if (sync->coarse_offset_samp >= 0 &&
      (uint32_t)sync->coarse_offset_samp + ref_len < blk->nsamps) {
    cp_cfo = nr_v0_estimate_cfo_hz_cp(blk->rx[0],
                                      (uint32_t)sync->coarse_offset_samp,
                                      ref_len,
                                      fs_hz);
    if (cp_cfo > 15000.0f) cp_cfo = 15000.0f;
    if (cp_cfo < -15000.0f) cp_cfo = -15000.0f;
  }
  sync->cfo_hz = 0.82f * sync->cfo_hz + 0.18f * cp_cfo;

  if (sync->pci >= 1008U || nr_ssb_extract_window(blk, sync, &win) != 0 ||
      nr_ssb_demod(blk, &win, sync->cfo_hz, &grid) != 0 || !grid.valid) {
    return 0;
  }
  {
    float metric = -1.0f;
    float noise_var = 1.0f;
    float cpe_rad = 0.0f;
    if (nr_ssb_pbch_prepare_frontend(&grid, sync->pci, sync->ssb_index, sync->pbch_dmrs_n_hf,
                                     &metric, &noise_var, &cpe_rad, NULL) != 0) {
      return 0;
    }
    if (metric > 0.0f) {
      const float t_ref = (float)nr_v0_ssb_burst_len_fs(fs_hz) / fs_hz;
      const float resid_cfo =
          (fabsf(t_ref) > 1.0e-6f) ? (cpe_rad / (2.0f * (float)M_PI * t_ref)) : 0.0f;
      const float gain = 0.20f;
      sync->cfo_hz += gain * resid_cfo;
      sync->pbch_cpe_rad = cpe_rad;
      sync->pbch_noise_var = noise_var;
    }
  }
  return 0;
}

int nr_ssb_track_timing(const nr_iq_block_t *blk, nr_sync_state_t *sync,
                        int *sample_shift)
{
  /* Ordered, equally spaced coordinates are required by the parabola fit. */
  static const int deltas[] = {-2, -1, 0, 1, 2};
  float metrics[sizeof(deltas) / sizeof(deltas[0])];
  uint8_t valid[sizeof(deltas) / sizeof(deltas[0])] = {0};
  int best_idx = 2; /* Keep the current window on a tie or missing data. */
  nr_ssb_grid_t grid;
  if (!blk || !sync || !sample_shift) {
    return -1;
  }
  memset(metrics, 0, sizeof(metrics));
  *sample_shift = 0;
  if (sync->pci < 1008U) {
    for (uint32_t i = 0U; i < (sizeof(deltas) / sizeof(deltas[0])); i++) {
      nr_ssb_window_t win;
      if (nr_ssb_extract_window_shifted(blk, sync, deltas[i], &win) != 0) {
        continue;
      }
      if (nr_ssb_demod(blk, &win, sync->cfo_hz, &grid) != 0 || !grid.valid) {
        continue;
      }
      if (nr_ssb_pbch_prepare_frontend(&grid, sync->pci, sync->ssb_index, sync->pbch_dmrs_n_hf,
                                       &metrics[i], NULL, NULL, NULL) != 0) {
        continue;
      }
      valid[i] = isfinite(metrics[i]) && metrics[i] > 0.0f;
    }
    for (uint32_t i = 0U; i < (sizeof(deltas) / sizeof(deltas[0])); i++) {
      if (valid[i] && (!valid[best_idx] || metrics[i] > metrics[best_idx] ||
          (metrics[i] == metrics[best_idx] && abs(deltas[i]) < abs(deltas[best_idx])))) {
        best_idx = (int)i;
      }
    }
    *sample_shift = valid[best_idx] ? deltas[best_idx] : 0;
    if (best_idx > 0 &&
        best_idx + 1 < (int)(sizeof(deltas) / sizeof(deltas[0])) &&
        valid[best_idx] && valid[best_idx - 1] && valid[best_idx + 1]) {
      const float lm = metrics[best_idx - 1];
      const float cm = metrics[best_idx];
      const float rm = metrics[best_idx + 1];
      const float den = lm - 2.0f * cm + rm;
      if (den < -1.0e-6f) {
        const float frac = fmaxf(-0.5f, fminf(0.5f, 0.5f * (lm - rm) / den));
        sync->frac_offset_samp = 0.70f * sync->frac_offset_samp + 0.30f * frac;
      } else {
        sync->frac_offset_samp *= 0.85f;
      }
    } else {
      sync->frac_offset_samp *= 0.85f;
    }
  }
  sync->cum_tracking_shift_samp += *sample_shift;
  return 0;
}

int nr_ssb_check_lost_lock(const nr_sync_state_t *sync)
{
  if (!sync) {
    return 1;
  }
  if (!sync->locked) {
    return 1;
  }
  /* Lock keeper: keep only reasonably consistent SSB timing/CFO/quality.
   * PBCH/MIB validity is tracked separately and must not masquerade as lock. */
  if (sync->snr_db < 0.60f) {
    return 1;
  }
  if (fabsf(sync->cfo_hz) > 2.0e5f) {
    return 1;
  }
  return 0;
}
