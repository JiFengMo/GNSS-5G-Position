#include "nr_pos_api.h"
#include "positioning/ssb/nr_pbch_frontend.h"

#include <limits.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

#define CHECK(c) do { if (!(c)) { fprintf(stderr, "SSB TOA check failed at line %d: %s\n", __LINE__, #c); return 1; } } while (0)

/* Independent physical single-path model, not the project's TX generator.
 * A shifted FFT window changes residual delay but not arrival time. */
static int check_single_path(uint32_t scs, double fs, double delay_bins, int window_shift)
{
  cf32_t frequency[NR_SSB_RE_ROWS * NR_SSB_RE_COLS];
  nr_chest_full_t hf = {.h_full = frequency, .n_re = NR_SSB_RE_ROWS * NR_SSB_RE_COLS};
  nr_cir_t cir;
  nr_sync_state_t sync;
  nr_iq_block_t block;
  nr_toa_meas_t meas;
  int peak;
  double frac, samples;
  const double step_s = 1.0 / (240.0 * scs * 1000.0);
  const double true_delay_s = delay_bins * step_s;
  const double residual_s = true_delay_s - window_shift / fs;
  nr_v0_set_ssb_scs_khz(scs);
  for (unsigned sym = 0; sym < NR_SSB_RE_ROWS; ++sym) {
    for (unsigned rel = 0; rel < NR_SSB_RE_COLS; ++rel) {
      const double phase = -2 * M_PI * ((int)rel - 120) * scs * 1000.0 * residual_s;
      frequency[sym * NR_SSB_RE_COLS + rel] = (cf32_t){(float)cos(phase), (float)sin(phase)};
    }
  }
  CHECK(nr_ssb_build_cir(&hf, &cir) == 0);
  CHECK(fabs(cir.bin_width_s - step_s) < 1e-20);
  CHECK(nr_toa_find_integer_peak(&cir, &peak) == 0);
  CHECK(nr_toa_refine_fractional(&cir, peak, &frac) == 0);
  CHECK(nr_toa_cir_delay_samples(&cir, peak, frac, fs, &samples) == 0);
  /* A three-point amplitude parabola is approximate for a sampled sinc.
   * Bound its error to a quarter CIR bin; do not claim exact sub-bin timing. */
  CHECK(fabs(samples / fs - residual_s) < 0.25 * step_s + 1e-14);
  if (window_shift == 0 && delay_bins == floor(delay_bins))
    CHECK(fabs(samples / fs - true_delay_s) < 1e-12 * step_s);
  memset(&sync, 0, sizeof(sync));
  memset(&block, 0, sizeof(block));
  block.ts_first = UINT64_C(10000000000000001);
  block.fs_hz = fs;
  sync.coarse_offset_samp = 100;
  sync.cum_tracking_shift_samp = window_shift;
  sync.frac_offset_samp = 0.49f; /* Must not double-count a window diagnostic. */
  CHECK(nr_toa_build_meas(&sync, &block, samples, &meas) == 0);
  const double arrival = (double)((int64_t)meas.rx_ts_int - (int64_t)block.ts_first) + meas.rx_ts_frac;
  CHECK(fabs(arrival / fs - (100.0 / fs + true_delay_s)) < 0.25 * step_s + 1e-14);
  CHECK(meas.rx_ts_frac >= 0 && meas.rx_ts_frac < 1);
  CHECK(!meas.valid); /* No TX event: relative timing must not imply absolute range. */
  return 0;
}

static int check_boundaries(void)
{
  cf32_t bins[8] = {{0}};
  nr_cir_t cir = {.cir = bins, .cir_len = 8, .bin_width_s = 0.125};
  double frac, samples;
  int peak;
  /* Samples of 10 - (x + 0.25)^2 around circular index zero. */
  bins[7].r = 9.4375f; bins[0].r = 9.9375f; bins[1].r = 8.4375f;
  CHECK(nr_toa_find_integer_peak(&cir, &peak) == 0 && peak == 0);
  CHECK(nr_toa_refine_fractional(&cir, peak, &frac) == 0 && fabs(frac + 0.25) < 1e-12);
  CHECK(nr_toa_cir_delay_samples(&cir, peak, frac, 8, &samples) == 0 && fabs(samples + 0.25) < 1e-12);
  memset(bins, 0, sizeof(bins));
  bins[6].r = 8.4375f; bins[7].r = 9.9375f; bins[0].r = 9.4375f;
  CHECK(nr_toa_find_integer_peak(&cir, &peak) == 0 && peak == 7);
  CHECK(nr_toa_refine_fractional(&cir, peak, &frac) == 0 && fabs(frac - 0.25) < 1e-12);
  CHECK(nr_toa_cir_delay_samples(&cir, peak, frac, 8, &samples) == 0 && fabs(samples + 0.75) < 1e-12);
  CHECK(nr_toa_cir_delay_samples(&cir, 4, 0, 8, &samples) == 0 && samples == -4);
  cir.cir_len = 7;
  CHECK(nr_toa_cir_delay_samples(&cir, 3, 0, 8, &samples) == 0 && samples == 3);
  CHECK(nr_toa_cir_delay_samples(&cir, 4, 0, 8, &samples) == 0 && samples == -3);
  cir.bin_width_s = 0;
  CHECK(nr_toa_cir_delay_samples(&cir, 0, 0, 8, &samples) != 0);
  cir.bin_width_s = NAN;
  CHECK(nr_toa_cir_delay_samples(&cir, 0, 0, 8, &samples) != 0);
  cir.bin_width_s = 0.125;
  CHECK(nr_toa_cir_delay_samples(&cir, -1, 0, 8, &samples) != 0);
  CHECK(nr_toa_cir_delay_samples(&cir, 7, 0, 8, &samples) != 0);
  CHECK(nr_toa_cir_delay_samples(&cir, 0, NAN, 8, &samples) != 0);
  CHECK(nr_toa_cir_delay_samples(&cir, 0, .6, 8, &samples) != 0);
  CHECK(nr_toa_cir_delay_samples(&cir, 0, 0, INFINITY, &samples) != 0);
  CHECK(nr_toa_refine_fractional(&cir, -1, &frac) != 0);
  CHECK(nr_toa_refine_fractional(&cir, 7, &frac) != 0);
  memset(bins, 0, sizeof(bins));
  CHECK(nr_toa_find_integer_peak(&cir, &peak) != 0);
  bins[0].r = NAN;
  CHECK(nr_toa_find_integer_peak(&cir, &peak) != 0);
  cir.cir = NULL;
  CHECK(nr_toa_find_integer_peak(&cir, &peak) != 0);
  CHECK(nr_toa_refine_fractional(&cir, 0, &frac) != 0);
  return 0;
}

/* Sparse pilots, arbitrary phase per symbol, and deliberately invalid
 * unobserved REs. A shift of the analysis window must cancel in the sum. */
static int check_profile(void)
{
  enum { n = NR_SSB_RE_ROWS * NR_SSB_RE_COLS };
  cf32_t ls[n];
  uint8_t valid[n];
  nr_chest_t h = {.h_ls = ls, .valid_re = valid, .n_re = n};
  nr_cir_t profile;
  const double offsets[] = {-1.51, -.51, -.49, -.01, 0, .01, .49, .51, 1.51};
  for (unsigned scs = 15; scs <= 30; scs += 15) {
    nr_v0_set_ssb_scs_khz(scs);
    const double fs = 15360000;
    for (unsigned d = 0; d < sizeof(offsets)/sizeof(*offsets); ++d) {
      for (int window = -2; window <= 2; ++window) {
        for (int i = 0; i < n; ++i) {
          const int s = i / 240, k = i % 240 - 120;
          valid[i] = (!(s % 2) && k >= -64 && k <= 62) ||
                     (s && (s != 2 || k < -72 || k >= 72) && k % 4 == 0);
          const double phase = s * 1.57 + s*s * .3 -
                               2*M_PI*k*scs*1000.0*(offsets[d] - window) / fs;
          ls[i] = valid[i] ? (cf32_t){(float)cos(phase), (float)sin(phase)} :
                             (cf32_t){NAN, NAN};
        }
        int peak;
        double frac, delay;
        CHECK(nr_ssb_delay_profile(&h, &profile) == 0);
        CHECK(nr_toa_find_integer_peak(&profile, &peak) == 0);
        CHECK(nr_toa_refine_fractional(&profile, peak, &frac) == 0);
        CHECK(nr_toa_cir_delay_samples(&profile, peak, frac, fs, &delay) == 0);
        CHECK(fabs(delay + window - offsets[d]) < 0.0002);
      }
    }
  }
  ls[56].r = NAN;
  CHECK(nr_ssb_delay_profile(&h, &profile) != 0);
  memset(ls, 0, sizeof(ls));
  CHECK(nr_ssb_delay_profile(&h, &profile) != 0);
  ls[56].r = 1;
  CHECK(nr_ssb_delay_profile(&h, &profile) != 0);
  h.n_re--;
  CHECK(nr_ssb_delay_profile(&h, &profile) != 0);
  return 0;
}

static int check_reconstruction(void)
{
  /* Independent py3gpp nrBCH vector: PCI/SSB/HRF 0, SFN 1018, MIB
   * 0x7f608c. Flip G[11]=5 before CRC to set k_SSB MSB, then apply
   * nrPBCHPRBS(0,0,864). The 24-bit MIB alone cannot reproduce this. */
  const uint8_t packed[] = {
    0xa0, 0x0a, 0xa7, 0x41, 0xeb, 0xbc, 0xda, 0xc2, 0x34, 0x87, 0xfd, 0x72,
    0xb6, 0xfa, 0x06, 0x33, 0x9e, 0xc4, 0x93, 0x14, 0x1f, 0xcd, 0xa1, 0x13,
    0xd5, 0x48, 0xc2, 0x9d, 0xb8, 0x32, 0x92, 0xb6, 0xe9, 0x1c, 0x93, 0xd4,
    0xb9, 0x36, 0x98, 0x53, 0xc3, 0xc6, 0x10, 0xd7, 0xc9, 0x09, 0x26, 0x4e,
    0x1f, 0x28, 0x66, 0xb9, 0xe0, 0x5c, 0xc1, 0x3b, 0xe5, 0x3e, 0x0d, 0x6a,
    0x89, 0x91, 0x9f, 0xf6, 0xa2, 0x10, 0xa3, 0x63, 0xce, 0x28, 0x90, 0xa4,
    0x26, 0xeb, 0xcf, 0xdf, 0xb4, 0xe1, 0x49, 0xb9, 0xbb, 0x46, 0xf4, 0xa2,
    0x0c, 0xef, 0x15, 0x1e, 0xc1, 0x26, 0xea, 0x56, 0xd6, 0x0c, 0x4f, 0x96,
    0xd6, 0x8c, 0xfb, 0x97, 0x3f, 0x10, 0xcc, 0xec, 0xad, 0xef, 0xf2, 0x5f
  };
  float llr[864];
  uint8_t encoded[864];
  nr_sync_state_t sync = {.pbch_lmax = 8};
  CHECK(sizeof(packed) * 8 == 864);
  for (unsigned i = 0; i < 864; ++i)
    llr[i] = (packed[i/8] & (128U >> (i%8))) ? -8.0f : 8.0f;
  CHECK(nr_pbch_bch_decode(llr, 864, &sync) == 0);
  CHECK(sync.sfn == 1018 && sync.mib_payload == 0x7f608c && sync.mib.ssb_subcarrier_offset_msb);
  CHECK(!sync.pbch_ref_valid);
  sync.pbch_ok = sync.pbch_ref_valid = 1;
  sync.pbch_ref_tick = UINT64_C(10000000000000001);
  CHECK(nr_pbch_reencode(&sync, encoded) == 864);
  for (unsigned i = 0; i < 864; ++i) CHECK(encoded[i] == (llr[i] < 0));
  nr_chest_t h;
  nr_ssb_grid_t grid = {.valid = 1};
  for (int step = -1; step <= 1; ++step) {
    CHECK(nr_ssb_timing_ls(&grid, &sync, sync.pbch_ref_tick + step, &h) == 0);
    unsigned count = 0;
    for (unsigned i = 0; i < h.n_re; ++i) count += h.valid_re[i];
    CHECK(count == (step == 0 ? 830U : 398U));
  }
  memset(llr, 0, sizeof(llr));
  CHECK(nr_pbch_bch_decode(llr, 864, &sync) != 0);
  CHECK(!sync.pbch_ref_valid && nr_pbch_reencode(&sync, encoded) < 0);
  return 0;
}

static int check_provider(void)
{
  c16_t iq[8192] = {{0}};
  nr_iq_block_t block = {0};
  const int insertion = 256;
  nr_v0_set_ssb_scs_khz(30);
  nr_v0_set_ssb_abs_start_symbol(-1);
  CHECK(nr_v0_ssb_build_burst_iq(0, 1, iq + insertion, nr_v0_ssb_burst_len(), 3500) > 0);
  block.rx[0] = iq; block.nsamps = 8192; block.fs_hz = 30720000;
  block.ts_first = UINT64_C(10000000000000001);
  for (int window = -3; window <= 3; window += 3) {
    nr_sync_state_t sync = {0};
    nr_toa_meas_t meas;
    sync.pci = 1; sync.ssb_index = NR_V0_SYNTH_PBCH_SSB_IDX;
    sync.locked = sync.mib_ok = 1;
    sync.coarse_offset_samp = insertion;
    sync.cum_tracking_shift_samp = window;
    CHECK(nr_ssb_provider.extract_meas(NULL, &block, &sync, &meas) == 0);
    const double measured = (double)((int64_t)meas.rx_ts_int - (int64_t)block.ts_first) + meas.rx_ts_frac;
    CHECK(fabs(measured - insertion) < 0.1);
    CHECK(!meas.valid);
  }
  memset(iq, 0, sizeof(iq));
  nr_sync_state_t sync = {0}; sync.pci = 1; sync.locked = sync.mib_ok = 1;
  nr_toa_meas_t meas = {0};
  CHECK(nr_ssb_provider.extract_meas(NULL, &block, &sync, &meas) != 0);
  return 0;
}

static int accept_write(openair0_device_t *dev, openair0_timestamp_t *ts, void **buffer,
                        uint32_t n, int antenna, int flags)
{
  (void)dev; (void)ts; (void)buffer; (void)antenna; (void)flags;
  return (int)n;
}

static int check_timestamps(void)
{
  nr_sync_state_t sync = {0};
  nr_iq_block_t block = {0};
  nr_toa_meas_t meas;
  block.fs_hz = 30720000;
  block.ts_first = UINT64_C(10000000000000001);
  CHECK(nr_toa_build_meas(&sync, &block, -1.25, &meas) == 0);
  CHECK(meas.rx_ts_int == block.ts_first - 2 && meas.rx_ts_frac == .75);
  CHECK(nr_toa_build_meas(&sync, &block, 1.25, &meas) == 0);
  CHECK(meas.rx_ts_int == block.ts_first + 1 && meas.rx_ts_frac == .25);
  block.ts_first = 0;
  CHECK(nr_toa_build_meas(&sync, &block, -.25, &meas) != 0 && meas.fs_hz == 0);
  block.ts_first = UINT64_MAX;
  CHECK(nr_toa_build_meas(&sync, &block, 1, &meas) != 0);
  sync.cum_tracking_shift_samp = INT64_MAX; sync.coarse_offset_samp = 1;
  CHECK(nr_toa_build_meas(&sync, &block, 0, &meas) != 0);
  sync.cum_tracking_shift_samp = 0; sync.coarse_offset_samp = 0;
  CHECK(nr_toa_build_meas(&sync, &block, NAN, &meas) != 0);
  CHECK(nr_toa_build_meas(&sync, &block, 0x1p63, &meas) != 0);
  block.fs_hz = 0;
  CHECK(nr_toa_build_meas(&sync, &block, 0, &meas) != 0);
  block.fs_hz = 30720000;
  /* A test-only TX callback checks the valid branch without an SDR. */
  openair0_device_t device = {0}; device.trx_write_func = accept_write;
  nr_ssb_tx_plan_t plan = {0}; plan.tx_hw_timestamp = UINT64_C(10000000000000001);
  nr_tx_burst_t burst = {0}; burst.nsamps = 1;
  CHECK(nr_anchor_write_burst(&device, &plan, &burst) == 1);
  block.ts_first = plan.tx_hw_timestamp;
  CHECK(nr_toa_build_meas(&sync, &block, 10.25, &meas) == 0 && meas.valid);
  CHECK(meas.toa_samp_int == 10 && meas.toa_samp_frac == .25);
  CHECK(fabs(meas.toa_ns - 10.25e9 / block.fs_hz) < 1e-9);
  CHECK(nr_toa_build_meas(&sync, &block, -.25, &meas) == 0 && !meas.valid);
  return 0;
}

int main(void)
{
  const double rates[] = {7680000, 15360000, 30720000, 61440000};
  const double bins[] = {-7, -3, -1, 0, 1, 3, 7, -.25, .25, 2.5, -2.5};
  for (unsigned scs = 15; scs <= 30; scs += 15)
    for (unsigned r = 0; r < sizeof(rates) / sizeof(rates[0]); ++r)
      for (unsigned d = 0; d < sizeof(bins) / sizeof(bins[0]); ++d)
        for (int shift = -1; shift <= 1; ++shift)
          CHECK(check_single_path(scs, rates[r], bins[d], shift) == 0);
  CHECK(check_boundaries() == 0);
  CHECK(check_profile() == 0);
  CHECK(check_reconstruction() == 0);
  CHECK(check_provider() == 0);
  CHECK(check_timestamps() == 0);
  nr_v0_set_ssb_scs_khz(30);
  puts("SSB TOA: signed CIR timing, units, window invariance and split timestamps passed");
  return 0;
}
