#include "nr_pos_api.h"

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static int check_ssb_transform(uint32_t nfft, uint32_t scs_khz, int32_t first_symbol,
                               double offset_bins, float cfo_hz)
{
  enum { start = 13 };
  c16_t iq[10000];
  for (uint32_t i = 0U; i < sizeof(iq) / sizeof(iq[0]); i++) {
    iq[i] = (c16_t){(int16_t)((int)((i * i + 523U * i) % 32003U) - 16001),
                    (int16_t)((int)((3U * i * i + 1021U * i) % 31013U) - 15506)};
  }
  nr_v0_set_ssb_scs_khz(scs_khz);
  nr_v0_set_ssb_abs_start_symbol(first_symbol);
  const double scs_hz = 1000.0 * scs_khz;
  const nr_iq_block_t blk = {.nsamps = sizeof(iq) / sizeof(iq[0]), .rx = {iq},
                             .fs_hz = nfft * scs_hz, .ssb_freq_offset_hz = offset_bins * scs_hz};
  const nr_ssb_window_t win = {.start_samp = start, .len_samp = blk.nsamps - start};
  nr_ssb_grid_t grid;
  if (nr_ssb_demod(&blk, &win, cfo_hz, &grid) != 0 || !grid.valid) {
    return 1;
  }
  uint32_t offset = 0U;
  for (int sym = 0; sym < NR_SSB_RE_ROWS; ++sym) {
    const uint32_t cp = first_symbol < 0 ? nr_v0_ssb_symbol_cp_len_fs(blk.fs_hz, (uint32_t)sym) :
        nr_ofdm_symbol_cp_len_fs(blk.fs_hz, scs_khz, (uint32_t)(first_symbol + sym));
    offset += cp;
    for (int rel = 0; rel < NR_SSB_RE_COLS; ++rel) {
      double real = 0.0, imag = 0.0;
      for (uint32_t n = 0U; n < nfft; ++n) {
        const double phase = -2.0 * M_PI * (cfo_hz * (double)(offset + n) / blk.fs_hz +
                                             (rel - 120.0 + offset_bins) * n / nfft);
        const double c = cos(phase), s = sin(phase);
        const c16_t sample = iq[start + offset + n];
        real += sample.r * c - sample.i * s;
        imag += sample.r * s + sample.i * c;
      }
      const double error = hypot(grid.re[sym][rel].r - real / nfft, grid.re[sym][rel].i - imag / nfft);
      if (error > 2e-4) {
        fprintf(stderr, "SSB transform error %.3g at NFFT=%u sym=%d subcarrier=%d\n", error, nfft, sym, rel - 120);
        return 1;
      }
    }
    offset += nfft;
  }
  return 0;
}

static int check_pss_search(uint32_t nfft, uint32_t count, uint32_t useful_start,
                            uint8_t nid2, double offset_hz, int target_only)
{
  c16_t iq0[9200], iq1[9200] = {{0}};
  float i[840], q[840];
  nr_v0_set_ssb_scs_khz(30U);
  nr_v0_set_ssb_abs_start_symbol(-1);
  const double fs = nfft * 30000.0;
  const uint32_t cp = nr_v0_ssb_symbol_cp_len_fs(fs, 0U);
  nr_v0_pss_build_td_f_fs(nid2, fs, i, q, nfft + cp);
  for (uint32_t n = 0; n < count; ++n) {
    iq0[n] = (c16_t){(int16_t)((int)(n % 71U) - 35), (int16_t)((int)(n % 77U) - 38)};
  }
  for (uint32_t n = 0; n < nfft; ++n) {
    const double phase = 2.0 * M_PI * offset_hz * (n + cp) / fs;
    const double c = cos(phase), s = sin(phase);
    const double real = i[n + cp] * c - q[n + cp] * s;
    const double imag = i[n + cp] * s + q[n + cp] * c;
    i[n] = (float)real;
    q[n] = (float)imag;
    /* Most of the correlation energy is on the second populated antenna. */
    iq1[useful_start + n] = (c16_t){(int16_t)lrint(-18000 * imag), (int16_t)lrint(18000 * real)};
  }
  nr_iq_block_t block = {.rx = {iq0, NULL, iq1}, .rx_ant = 3, .fs_hz = fs, .nsamps = count,
                         .rx_freq_hz = 3.6e9, .ssb_freq_offset_hz = offset_hz,
                         .target_pci = target_only ? 48 + nid2 : -1};
  nr_pss_hit_t hits[4];
  if (nr_ssb_pss_search(&block, hits, 4) != 0 ||
      hits[0].nid2 != nid2 || hits[0].peak_samp != (int32_t)(useful_start - cp)) {
    fprintf(stderr, "Unexpected PSS hit NFFT=%u expected useful start %u nid2=%u\n", nfft, useful_start, nid2);
    return 1;
  }
  const c16_t *iq[] = {iq0, iq1};
  double sum = 0.0, peak = 0.0;
  uint32_t positions = 0;
  for (uint32_t start = 0; start + nfft < count; start += 4) {
    double power = 0.0;
    for (unsigned ant = 0; ant < 2; ++ant) {
      double real = 0.0, imag = 0.0;
      for (uint32_t n = 0; n < nfft; ++n) {
        const c16_t sample = iq[ant][start + n];
        real += sample.r * (double)i[n] + sample.i * (double)q[n];
        imag += sample.i * (double)i[n] - sample.r * (double)q[n];
      }
      power += real * real + imag * imag;
    }
    sum += power;
    if (start == useful_start) {
      peak = power;
    }
    ++positions;
  }
  const double metric = peak * positions / sum;
  if (fabs(hits[0].metric - metric) > 1e-6 * metric) {
    fprintf(stderr, "PSS metric differs from direct correlation at useful start %u\n", useful_start);
    return 1;
  }
  return 0;
}

static int check_full_pss_list(void)
{
  enum { nfft = 512, count = 8192 };
  c16_t samples[count] = {0};
  float i[600], q[600];
  nr_v0_set_ssb_scs_khz(30U);
  nr_v0_set_ssb_abs_start_symbol(-1);
  const double fs = nfft * 30000.0;
  const uint32_t cp = nr_v0_ssb_symbol_cp_len_fs(fs, 0);
  nr_v0_pss_build_td_f_fs(0, fs, i, q, nfft + cp);
  /* Four distinct peaks followed by a long quiet tail. No late, weaker
   * hit may evict the fourth peak once the list is full. */
  for (unsigned j = 0; j < 4; ++j) {
    const uint32_t start = 256 + j * 1536;
    for (unsigned k = 0; k < nfft; ++k) {
      const double a = 18000.0 - j * 1000.0;
      samples[start + k] = (c16_t){(int16_t)lrint(a * i[cp + k]), (int16_t)lrint(a * q[cp + k])};
    }
  }
  const nr_iq_block_t blk = {.rx = {samples}, .nsamps = count, .fs_hz = fs,
                             .rx_freq_hz = 3.6e9, .target_pci = 0};
  nr_pss_hit_t hits[4];
  if (nr_ssb_pss_search(&blk, hits, 4)) return 1;
  for (unsigned j = 0; j < 4; ++j) {
    if (hits[j].peak_samp != (int32_t)(256 + j * 1536 - cp)) return 1;
  }
  return 0;
}

int main(void)
{
  if (check_full_pss_list()) return 35;
  if (check_ssb_transform(512U, 30U, 2, 0.75, 3341.59f) ||
      check_ssb_transform(2048U, 15U, 6, -24.25, -8170.0f) ||
      check_ssb_transform(768U, 30U, -1, 11.0, 0.0f)) {
    return 32;
  }
  /* Short scan, both sides of a correlation block boundary, and the last
   * valid lag of a partial block with a non-power-of-two reference length. */
  if (check_pss_search(512U, 700U, 128U, 1U, 22500.0, 1) ||
      check_pss_search(512U, 8767U, 1540U, 0U, 22500.0, 0) ||
      check_pss_search(512U, 8767U, 1536U, 2U, -9250.5, 1) ||
      check_pss_search(768U, 9077U, 8308U, 1U, -9250.5, 0)) {
    return 34;
  }
  nr_v0_set_ssb_scs_khz(30U);
  nr_v0_set_ssb_abs_start_symbol(-1);

  {
    const double fs_hz = 30720000.0;
    if (nr_v0_ssb_symbol_cp_len_fs(fs_hz, 0U) != 88U) {
      return 24;
    }
    if (nr_v0_ssb_symbol_cp_len_fs(fs_hz, 1U) != 72U) {
      return 25;
    }
    if (nr_v0_ssb_burst_len_fs(fs_hz) != 4400U) {
      return 26;
    }
  }

  {
    uint16_t rel[432];
    uint8_t sym[432];
    if (nr_pbch_data_re_positions(1U, rel, sym, 432U) != 432U) {
      return 20;
    }
    for (uint32_t i = 0U; i < 180U; i++) {
      if (sym[i] != 1U) {
        return 21;
      }
    }
    for (uint32_t i = 180U; i < 252U; i++) {
      if (sym[i] != 2U) {
        return 22;
      }
    }
    for (uint32_t i = 252U; i < 432U; i++) {
      if (sym[i] != 3U) {
        return 23;
      }
    }
  }

  uint8_t coded[864];
  float llr[864];
  nr_pss_hit_t hits[4];
  nr_iq_block_t blk;
  nr_sync_state_t sync;
  nr_sync_state_t pbch_only;
  memset(&blk, 0, sizeof(blk));
  memset(&pbch_only, 0, sizeof(pbch_only));
  blk.target_pci = -1;

  /* An erased block can look like a CRC-valid all-zero codeword. */
  memset(llr, 0, sizeof(llr));
  if (nr_pbch_bch_decode(llr, 864U, &pbch_only) == 0) return 36;
  llr[0] = NAN;
  if (nr_pbch_bch_decode(llr, 864U, &pbch_only) == 0) return 37;
  pbch_only.pci = 1U;
  pbch_only.ssb_index = NR_V0_SYNTH_PBCH_SSB_IDX;
  if (nr_pbch_bch_encode(pbch_only.pci, NR_V0_SYNTH_PBCH_SSB_IDX,
                         NR_V0_SYNTH_PBCH_SFN, NR_V0_SYNTH_PBCH_HRF,
                         NR_V0_SYNTH_PBCH_MIB_PAYLOAD, coded, 864U) != 864) {
    return 17;
  }
  for (uint32_t i = 0; i < 864U; i++) {
    llr[i] = coded[i] ? -20.0f : 20.0f;
  }
  if (nr_pbch_bch_decode(llr, 864U, &pbch_only) != 0) {
    return 18;
  }
  if (!pbch_only.mib_ok || pbch_only.sfn != NR_V0_SYNTH_PBCH_SFN ||
      pbch_only.mib_payload != NR_V0_SYNTH_PBCH_MIB_PAYLOAD) {
    return 19;
  }

  /* Both seeds fail the fast int16 pass. The CRC-aided list finds the
   * known MIB for seed 4 and rejects all paths for seed 0. */
  for (uint32_t seed = 0U; seed <= 4U; seed += 4U) {
    uint32_t state = seed;
    const float strength = 8.0f + (float)seed;
    for (uint32_t i = 0; i < 864U; ++i) {
      state = 1664525U * state + 1013904223U;
      const int noise = (int)((state >> 16U) % 129U) - 64;
      llr[i] = 4096.0f * ((coded[i] ? -strength : strength) + noise);
    }
    nr_sync_state_t weak = {.pci = pbch_only.pci, .ssb_index = pbch_only.ssb_index};
    const int rc = nr_pbch_bch_decode(llr, 864U, &weak);
    if (seed == 0U ? (rc == 0 || weak.mib_ok) :
        (rc != 0 || !weak.mib_ok || weak.sfn != NR_V0_SYNTH_PBCH_SFN ||
         weak.mib_payload != NR_V0_SYNTH_PBCH_MIB_PAYLOAD)) {
      fprintf(stderr, "Unexpected result for weak PBCH LLR seed %u\n", seed);
      return 33;
    }
  }

  const uint32_t burst_len = nr_v0_ssb_burst_len();
  blk.nsamps = 8192;
  blk.fs_hz = 30720000.0;
  c16_t buf[8192];
  memset(buf, 0, sizeof(buf));
  const int ins = 100;
  (void)nr_v0_ssb_build_burst_iq(0, 1, &buf[ins], burst_len, 3500.0f);
  blk.rx[0] = buf;

  /* Positive case */
  if (nr_ssb_pss_search(&blk, hits, 4) != 0) {
    return 1;
  }
  if (hits[0].nid2 != 1U) {
    return 2;
  }
  if (hits[0].metric < 0.12f) {
    return 3;
  }
  if (hits[0].peak_samp < (ins - 2) || hits[0].peak_samp > (ins + 2)) {
    return 4;
  }
  if (nr_ssb_refine_sync(&blk, &hits[0], &sync) != 0) {
    return 14;
  }
  {
    nr_ssb_window_t win;
    nr_ssb_grid_t grid;
    float dmrs_metric = -1.0f;
    if (nr_ssb_extract_window(&blk, &sync, &win) != 0) {
      return 27;
    }
    if (nr_ssb_demod(&blk, &win, sync.cfo_hz, &grid) != 0) {
      return 28;
    }
    dmrs_metric = nr_ssb_pbch_dmrs_corr_metric(&grid, sync.pci,
                                               NR_V0_SYNTH_PBCH_SSB_IDX, 0U);
    if (dmrs_metric < 0.90f || dmrs_metric > 1.01f) {
      return 29;
    }
    for (unsigned s = 1; s <= 3; ++s) {
      const double a = 0.5 * M_PI * s;
      for (unsigned k = 0; k < NR_SSB_RE_COLS; ++k) {
        const cf32_t z = grid.re[s][k];
        grid.re[s][k] = (cf32_t){(float)(z.r * cos(a) - z.i * sin(a)),
                                 (float)(z.r * sin(a) + z.i * cos(a))};
      }
    }
    if (fabsf(nr_ssb_pbch_dmrs_corr_metric(&grid, sync.pci, NR_V0_SYNTH_PBCH_SSB_IDX, 0U) -
              dmrs_metric) > 1e-5f) return 38;
  }
  {
    nr_sync_state_t target_sync = sync;
    blk.target_pci = 1;
    target_sync.coarse_offset_samp -= 3;
    target_sync.cfo_hz -= 500.0f;
    if (nr_ssb_pbch_decode(&blk, &target_sync) != 0) {
      return 30;
    }
    if (!target_sync.pbch_ok || !target_sync.mib_ok ||
        target_sync.sfn != NR_V0_SYNTH_PBCH_SFN ||
        target_sync.mib_payload != NR_V0_SYNTH_PBCH_MIB_PAYLOAD) {
      return 31;
    }
    blk.target_pci = -1;
  }
  if (sync.locked) {
    return 5;
  }
  if (sync.pci > 1007U) {
    return 9;
  }
  if (sync.pbch_ok || sync.pbch_confirmed || sync.mib_ok) {
    return 10;
  }
  if (nr_ssb_pbch_decode(&blk, &sync) != 0) {
    return 11;
  }
  if (!sync.pbch_ok || sync.pbch_confirmed || !sync.mib_ok) {
    return 12;
  }
  if (sync.ssb_index != NR_V0_SYNTH_PBCH_SSB_IDX) {
    return 13;
  }
  if (sync.sfn != NR_V0_SYNTH_PBCH_SFN) {
    return 15;
  }
  if (sync.mib_payload != NR_V0_SYNTH_PBCH_MIB_PAYLOAD) {
    return 16;
  }

  /* Negative case: pure zero/noise must fail */
  memset(buf, 0, sizeof(buf));
  if (nr_ssb_pss_search(&blk, hits, 4) == 0) {
    return 6;
  }

  /* Negative case: wrong nid2 waveform should not claim nid2=1 as best */
  memset(buf, 0, sizeof(buf));
  (void)nr_v0_ssb_build_burst_iq(0, 2, &buf[ins], burst_len, 3500.0f);
  if (nr_ssb_pss_search(&blk, hits, 4) != 0) {
    return 7;
  }
  if (hits[0].nid2 == 1U) {
    return 8;
  }
  return 0;
}
