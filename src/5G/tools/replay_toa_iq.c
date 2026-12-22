#include "replay_toa_iq_input.h"
#include "replay_profile.h"
#include "nr_pos_provider_if.h"
#include "positioning/ssb/nr_ssb_lpf.h"

#include <errno.h>
#include <inttypes.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

static uint32_t available(const replay_input_t *input, uint64_t offset, uint32_t wanted)
{
  const uint64_t remaining = input->samples - offset;
  return remaining < wanted ? (uint32_t)remaining : wanted;
}

typedef struct {
  uint16_t pci;
  uint16_t sfn;
  uint8_t half_frame;
  uint8_t ssb_index;
} replay_ssb_id_t;

/* A prediction only selects a new IQ window. Never carry SFN, MIB, soft
 * bits or a previous channel estimate into the next observation. */
typedef struct {
  uint64_t period;
  uint64_t next_cp;
  uint64_t next_rx;
  uint16_t pci;
  uint8_t ssb_index;
  float cfo_hz;
  unsigned misses;
  unsigned attempts;
  unsigned accepted;
  unsigned lost;
  int first_path;
} replay_track_t;

enum { replay_search_hits = 4, replay_max_events = replay_search_hits + 1 + 2 };

static int report_toa_rx(const replay_input_t *input, nr_sync_state_t *candidate,
                         const char *epoch, uint64_t begin, uint32_t length,
                         replay_ssb_id_t *emitted_ids, size_t *emitted,
                         replay_track_t *track, int predicted)
{
  nr_toa_meas_t meas;
  nr_chest_t ls;
  double peak;
  candidate->locked = 1; /* The caller has already confirmed PBCH and MIB. */
  if (nr_ssb_measure_peak(&input->block, candidate, &meas, &ls, &peak) != 0) {
    return 0;
  }
  /* Each overlapped scan owns one 10 ms interval on the RX sample axis. */
  const uint64_t interval_tick = input->hardware_start + begin;
  if (meas.rx_ts_int < interval_tick || meas.rx_ts_int - interval_tick >= length ||
      meas.rx_ts_int - input->hardware_start >= input->samples) {
    return 0;
  }
  const replay_ssb_id_t id = {meas.pci, (uint16_t)meas.sfn, candidate->mib.half_frame_bit, meas.ssb_index};
  for (size_t i = 0; i < *emitted; ++i) {
    const replay_ssb_id_t prior = emitted_ids[i];
    if (id.pci == prior.pci && id.sfn == prior.sfn && id.half_frame == prior.half_frame &&
        id.ssb_index == prior.ssb_index) {
      return 0;
    }
  }
  if (*emitted >= replay_max_events) {
    return 0;
  }
  emitted_ids[(*emitted)++] = id;
  /* Keep scan ownership, deduplication and all future predictions on the
   * same main-peak timeline even if the earlier arrival crosses a scan. */
  const uint64_t main_sample = meas.rx_ts_int - input->hardware_start;
  if (track->first_path) {
    nr_ssb_path_fit_t fit;
    const int rc = nr_ssb_first_path(&ls, input->block.fs_hz, peak, &fit);
    if (rc == 0 && fit.used) {
      nr_toa_meas_t first;
      if (nr_toa_build_meas(candidate, &input->block, fit.first_samp, &first) != 0 ||
          first.rx_ts_int < input->hardware_start ||
          first.rx_ts_int - input->hardware_start >= input->samples ||
          (first.rx_ts_int == UINT64_MAX && first.rx_ts_frac + input->hardware_start_frac >= 1.0)) {
        fit.used = 0;
        fit.first_samp = fit.late_samp = peak;
        fit.reason = "timestamp";
      } else {
        /* Output quality remains the measured main-peak quality. */
        meas.rx_ts_int = first.rx_ts_int;
        meas.rx_ts_frac = first.rx_ts_frac;
      }
    }
    printf("toa_path: epoch=%s pci=%u sfn=%u half_frame=%u ssb_index=%u "
           "used=%d reason=%s re_count=%u main_samp=%.12g first_samp=%.12g "
           "late_samp=%.12g separation_samp=%.12g gain_db=%.6f amplitude_ratio=%.6f coherence=%.6f\n",
           epoch, (unsigned)id.pci, (unsigned)id.sfn, (unsigned)id.half_frame, (unsigned)id.ssb_index,
           fit.used, fit.reason, fit.re_count, peak, fit.first_samp, fit.late_samp,
           fit.separation_samp, fit.gain_db, fit.amplitude_ratio, fit.coherence);
  }
  const uint64_t sample = meas.rx_ts_int - input->hardware_start;
  /* Apply the ADC start phase to the timestamp, not the file offset. */
  const double phase = meas.rx_ts_frac + input->hardware_start_frac;
  const uint64_t carry = phase >= 1.0;
  printf("toa_rx: epoch=%s pci=%u sfn=%u half_frame=%u ssb_index=%u "
         "rx_tick=%" PRIu64 " rx_frac=%.17g rx_rate_hz=%s file_sample=%" PRIu64 " quality=%.6f "
         "mib_payload=0x%06x source=%s\n",
         epoch, (unsigned)id.pci, (unsigned)id.sfn, (unsigned)id.half_frame, (unsigned)id.ssb_index,
         meas.rx_ts_int + carry, phase - carry, input->hardware_rate_hz,
         sample, meas.quality, (unsigned)candidate->mib_payload, predicted ? "track" : "search");
  if (track->period && (!track->next_cp || (id.pci == track->pci && id.ssb_index == track->ssb_index))) {
    const uint64_t offset = input->block.ts_first - input->hardware_start;
    const int64_t local = (int64_t)candidate->coarse_offset_samp + candidate->cum_tracking_shift_samp;
    /* The CP and the measured arrival may straddle a scan boundary. */
    track->next_cp = offset + (uint64_t)local + track->period;
    track->next_rx = main_sample + track->period;
    track->pci = id.pci;
    track->ssb_index = id.ssb_index;
    track->cfo_hz = candidate->cfo_hz;
    track->misses = 0;
  }
  return 1;
}

/* CRC can pass with a displaced FFT window. Center the tracked window on
 * this burst's pilots before demapping, so small changes in arrival time
 * do not rely on the fractional CIR interpolator alone. */
static int32_t refine_prediction(const nr_iq_block_t *block, nr_sync_state_t seed)
{
  const int32_t center = seed.coarse_offset_samp;
  int32_t best = center;
  float peak = 0.0f;
  const int half_frames = block->pbch_lmax == 4U ||
      (!block->pbch_lmax && block->rx_freq_hz <= 3.0e9) ? 2 : 1;
  /* One coarse PSS stride on either side, center first for ties. */
  static const int shifts[] = {0, -1, 1, -2, 2, -3, 3, -4, 4};
  for (size_t i = 0; i < sizeof(shifts) / sizeof(*shifts); ++i) {
    nr_ssb_window_t win;
    nr_ssb_grid_t grid;
    seed.coarse_offset_samp = center + shifts[i];
    if (nr_ssb_extract_window(block, &seed, &win) ||
        nr_ssb_demod(block, &win, seed.cfo_hz, &grid)) continue;
    for (int hf = 0; hf < half_frames; ++hf) {
      const float score = nr_ssb_pbch_dmrs_corr_metric(&grid, seed.pci, seed.ssb_index, (uint8_t)hf);
      if (score > peak) {
        peak = score;
        best = seed.coarse_offset_samp;
      }
    }
  }
  return best;
}

static int decode_prediction(const replay_input_t *input, const replay_track_t *track,
                             nr_sync_state_t *candidate)
{
  nr_iq_block_t block = input->block;
  const uint64_t offset = block.ts_first - input->hardware_start;
  if (track->next_cp < offset || track->next_cp - offset >= block.nsamps) {
    return -1;
  }
  block.target_pci = track->pci;
  block.target_ssb_index = track->ssb_index;
  const nr_sync_state_t seed = {.pci = track->pci, .pci_full = track->pci,
                                .nid1 = track->pci / 3, .nid2 = track->pci % 3,
                                .ssb_index = track->ssb_index, .cfo_hz = track->cfo_hz,
                                .coarse_offset_samp = (int32_t)(track->next_cp - offset)};
  const int32_t refined = refine_prediction(&block, seed);
  /* A noisy PSS can bias the coarse CFO even with a shared frequency
   * reference. Retain a zero-residual retry outside the decoder's ±500 Hz. */
  for (int i = 0; i < 3; ++i) {
    if (i == 1 && refined == seed.coarse_offset_samp) continue;
    if (i == 2 && fabsf(track->cfo_hz) <= 500.0f) continue;
    *candidate = seed;
    if (i == 0) candidate->coarse_offset_samp = refined;
    if (i == 2) candidate->cfo_hz = 0.0f;
    if (nr_ssb_pbch_decode(&block, candidate) == 0 && candidate->pbch_ok && candidate->mib_ok &&
        candidate->pci == track->pci && candidate->ssb_index == track->ssb_index &&
        candidate->coarse_offset_samp >= 0) {
      return 0;
    }
  }
  return -1;
}

/* Overlapping acquisition windows must see identical output for any given
 * file index. Pad at the two ends of the file only, never at an I/O split. */
static int read_ssb(replay_input_t *input, uint64_t offset, uint32_t count,
                    c16_t *buffer, c16_t *scratch)
{
  if (!scratch) return replay_read(input, offset, count, buffer);
  const uint32_t radius = NR_SSB_LPF_RADIUS;
  const uint32_t left = offset < radius ? (uint32_t)offset : radius;
  const uint32_t right = available(input, offset + count, radius);
  memset(scratch, 0, (radius - left) * sizeof(*scratch));
  memset(scratch + radius + count + right, 0, (radius - right) * sizeof(*scratch));
  replay_input_t raw = *input;
  if (replay_read(&raw, offset - left, count + left + right, scratch + radius - left))
    return -1;
  if (nr_ssb_lpf(scratch, count, buffer)) {
    fprintf(stderr, "replay_toa: ssb_lpf overflow near file_sample=%" PRIu64 "\n", offset);
    return -1;
  }
  input->block.abs_samp0 = raw.block.abs_samp0 + left;
  input->block.ts_first = input->hardware_time_valid ? raw.block.ts_first + left : 0;
  input->block.rx[0] = buffer;
  input->block.nsamps = count;
  return 0;
}

static int acquire(replay_input_t *input, c16_t *buffer, c16_t *scratch, nr_sync_state_t *sync,
                   const char *toa_epoch, int first_path)
{
  const uint32_t step = (uint32_t)input->origin;
  const uint32_t burst = nr_v0_ssb_burst_len_fs(input->block.fs_hz);
  const uint32_t overlap = burst + 16U;
  float best_failed_metric = -1.0f;
  int saw_pss = 0;
  unsigned observations = 0U;
  replay_track_t track = {.first_path = first_path};
  const uint32_t periods = input->ssb_period_ms / 5U;
  /* Valid periods are 5, 10, 20, 40, 80 and 160 ms. Otherwise scan only. */
  if (toa_epoch && periods && periods <= 32U && !(periods & (periods - 1U)) &&
      input->ssb_period_ms % 5U == 0U) {
    track.period = (uint64_t)llround(input->block.fs_hz * input->ssb_period_ms / 1000.0);
  }
  for (uint64_t begin = 0U; begin < input->samples; begin += step) {
    const uint32_t prefix = (toa_epoch && begin >= overlap) ? overlap : 0U;
    const uint64_t offset = begin - prefix;
    if (read_ssb(input, offset, available(input, offset, prefix + step + overlap), buffer, scratch)) {
      return 1;
    }
    nr_pss_hit_t hits[replay_search_hits + 1] = {0};
    replay_ssb_id_t emitted_ids[replay_max_events];
    size_t emitted = 0U;
    /* Try at most two occasions per 10 ms (the shortest period is 5 ms).
     * Keep the full search for immediate recovery and other cells/beams. */
    for (unsigned n = 0; n < 2U && track.next_cp && track.next_rx < begin + step &&
                         track.next_cp + burst <= input->samples; ++n) {
      nr_sync_state_t candidate;
      ++track.attempts;
      const clock_t track_start = replay_profile_start();
      const int rc = decode_prediction(input, &track, &candidate);
      replay_profile_end("pbch_track", track_start, NULL);
      if (rc == 0 &&
          report_toa_rx(input, &candidate, toa_epoch, begin, step, emitted_ids, &emitted, &track, 1)) {
        ++observations;
        ++track.accepted;
      } else if (++track.misses >= 4U) {
        track.next_cp = 0;
        ++track.lost;
      } else {
        track.next_cp += track.period;
        track.next_rx += track.period;
      }
    }
    const clock_t pss_start = replay_profile_start();
    const int pss_rc = nr_ssb_pss_search(&input->block, hits, replay_search_hits);
    replay_profile_end("pss", pss_start, NULL);
    if (pss_rc == 0) {
      saw_pss = 1;
    } else {
      memset(hits, 0, sizeof(hits));
    }
    if (offset == 0U && input->legacy_prefix && input->seed_pci < 1008 &&
        (uint32_t)input->seed_offset < input->block.nsamps) {
      hits[replay_search_hits] = (nr_pss_hit_t){
          .nid2 = (uint8_t)(input->seed_pci % 3), .peak_samp = input->seed_offset,
          .coarse_cfo_hz = input->seed_cfo, .metric = input->seed_metric};
    }
    for (size_t i = 0U; i < sizeof(hits) / sizeof(hits[0]); ++i) {
      nr_sync_state_t candidate;
      if (hits[i].metric <= 0.0f) {
        continue;
      }
      const clock_t sss_start = replay_profile_start();
      const int sss_rc = nr_ssb_refine_sync(&input->block, &hits[i], &candidate);
      replay_profile_end("sss", sss_start, NULL);
      if (sss_rc != 0) {
        continue;
      }
      if (i == replay_search_hits) {
        candidate.pci = (uint16_t)input->seed_pci;
        candidate.pci_hyp_count = 1U;
        candidate.pci_hyp[0] = (uint16_t)input->seed_pci;
        candidate.pci_hyp_delta[0] = 0;
      }
      const clock_t pbch_start = replay_profile_start();
      const int rc = nr_ssb_pbch_decode(&input->block, &candidate);
      replay_profile_end("pbch", pbch_start, NULL);
      const int64_t local_start = (int64_t)candidate.coarse_offset_samp +
                                  candidate.cum_tracking_shift_samp;
      if (rc == 0 && candidate.pbch_ok && candidate.mib_ok && local_start >= 0) {
        if (toa_epoch) {
          observations += report_toa_rx(input, &candidate, toa_epoch, begin, step, emitted_ids, &emitted,
                                        &track, 0);
          continue;
        }
        *sync = candidate;
        printf("replay: PBCH OK pci=%u ssb=%u dmrs=%.3f second=%.3f mib=%u sfn=%u mib_payload=0x%06x\n",
               (unsigned)sync->pci, (unsigned)sync->ssb_index, sync->pbch_metric,
               sync->pbch_metric_second, (unsigned)sync->mib_ok,
               (unsigned)sync->sfn, (unsigned)sync->mib_payload);
        printf("replay_ssb: status=ok file_sample=%" PRIu64 " cfo_hz=%.2f half_frame=%u\n",
               offset + (uint64_t)local_start, sync->cfo_hz, (unsigned)sync->mib.half_frame_bit);
        return 0;
      }
      if (candidate.pss_metric > best_failed_metric) {
        *sync = candidate;
        best_failed_metric = candidate.pss_metric;
      }
    }
  }
  if (toa_epoch) {
    printf("replay_tracking: attempts=%u accepted=%u lost=%u\n",
           track.attempts, track.accepted, track.lost);
    printf("replay_toa: observations=%u\n", observations);
    return observations ? 0 : 2;
  }
  if (best_failed_metric >= 0.0f) {
    printf("replay: PBCH FAIL pci=%u stage=%u dmrs=%.3f second=%.3f pss=%.3f snr=%.2f\n",
           (unsigned)sync->pci, (unsigned)sync->pbch_fail_stage, sync->pbch_metric,
           sync->pbch_metric_second, sync->pss_metric, sync->snr_db);
    return 4;
  }
  printf("replay_ssb: status=%s\n", saw_pss ? "sss_fail" : "no_pss");
  return saw_pss ? 3 : 2;
}

static int configure_cell(const replay_input_t *input, const nr_sync_state_t *sync,
                          nr_cell_ctx_t *cell)
{
  const uint32_t scs_khz = nr_v0_get_ssb_scs_khz();
  const uint32_t common_scs = nr_scs_khz_from_mib(&sync->mib);
  const int symbol = nr_get_ssb_start_symbol_abs(scs_khz, input->nr_band, sync->ssb_index);
  if (sync->mib.ssb_subcarrier_offset_full >= 24U) {
    printf("replay_type0: status=no_coreset0 k_ssb=%u\n",
           (unsigned)sync->mib.ssb_subcarrier_offset_full);
    return -1;
  }
  if (scs_khz != common_scs || symbol < 0 ||
      fabs(input->block.fs_hz - nr_v0_ssb_nfft(input->block.fs_hz) * scs_khz * 1000.0) >= 0.5) {
    printf("replay_type0: status=unsupported ssb_scs_khz=%u common_scs_khz=%u band=%d fs_hz=%.3f\n",
           (unsigned)scs_khz, (unsigned)common_scs, input->nr_band, input->block.fs_hz);
    return -1;
  }
  *cell = (nr_cell_ctx_t){.valid = 1U, .pci = sync->pci, .sfn = sync->sfn,
                         .ssb_index = sync->ssb_index, .mib = sync->mib,
                         .cfo_hz = sync->cfo_hz, .nr_band = input->nr_band,
                         .ssb_start_symbol_abs = (uint16_t)symbol,
                         .ssb_start_slot = (uint16_t)(symbol / 14)};
  if (nr_type0_css_from_mib(&cell->mib, cell->ssb_index, cell->sfn,
                            input->ssb_period_ms, &cell->type0_css) != 0 ||
      nr_sib1_rx_plan_from_cell(cell, sync->slot, &cell->sib1_rx) != 0) {
    printf("replay_type0: status=unsupported coreset0=%u search_space0=%u\n",
           (unsigned)sync->mib.control_resource_set_zero, (unsigned)sync->mib.search_space_zero);
    return -1;
  }
  if (nr_cell_build_timing_ref(&input->block, sync, cell) != 0) {
    printf("replay_type0: status=timing_error\n");
    return -1;
  }
  const uint32_t nfft = nr_v0_ssb_nfft(input->block.fs_hz);
  const double shift = input->block.ssb_freq_offset_hz * nfft / input->block.fs_hz;
  if (cell->sib1_rx.coreset0_start_sc_rel_dc + shift < -(double)nfft / 2.0 ||
      cell->sib1_rx.coreset0_end_sc_rel_dc + shift >= (double)nfft / 2.0) {
    printf("replay_type0: status=unsupported reason=coreset0_outside_capture\n");
    return -1;
  }
  printf("replay_type0: status=ok coreset0=%u search_space0=%u n0=%u scs_khz=%u k_ssb=%u "
         "frame_start_file_sample=%" PRId64 " fs_hz=%.17g ssb_freq_offset_hz=%.17g "
         "coreset_rb_offset=%d coreset_symbols=%d\n",
         (unsigned)cell->mib.control_resource_set_zero, (unsigned)cell->mib.search_space_zero,
         (unsigned)cell->type0_css.n_0, (unsigned)scs_khz, (unsigned)cell->mib.ssb_subcarrier_offset_full,
         (int64_t)cell->frame_start_abs_samp - (int64_t)input->origin, input->block.fs_hz,
         input->block.ssb_freq_offset_hz, cell->sib1_rx.coreset_rb_offset, cell->sib1_rx.coreset_num_symbols);
  return 0;
}

static int try_occasion(replay_input_t *input, c16_t *buffer, const nr_cell_ctx_t *cell,
                         uint64_t offset, const nr_coreset0_monitor_window_t *window)
{
  const uint32_t scs = cell->type0_css.scs_pdcch_khz;
  /* Keep a contiguous window through the monitoring slot and the following slot. */
  const uint32_t slots_per_frame = cell->type0_css.slots_per_frame;
  const uint32_t needed = nr_slot_len_fs(input->block.fs_hz, scs, window->slot) +
      nr_slot_len_fs(input->block.fs_hz, scs, (window->slot + 1U) % slots_per_frame);
  if (replay_read(input, offset, available(input, offset, needed), buffer)) {
    return -1;
  }

  nr_coreset0_grid_t grid;
  nr_coreset0_dmrs_obs_t dmrs;
  nr_sib1_rx_plan_t plan;
  const clock_t grid_start = replay_profile_start();
  const int grid_error = nr_type0_coreset0_extract_grid(cell, &input->block, &grid) != 0 ||
      nr_type0_coreset0_extract_dmrs(cell, &input->block, &grid, &dmrs) != 0 ||
      nr_sib1_rx_plan_for_frame_slot(cell, window->frame, window->slot, &plan) != 0;
  replay_profile_end("si_pdcch", grid_start, NULL);
  if (grid_error) {
    printf("replay_pdcch: status=rx_error frame=%u slot=%u\n", window->frame, window->slot);
    return 0;
  }
  unsigned attempts = 0U, crc_passes = 0U;
  for (uint8_t i = 0U; i < plan.candidate_count; ++i) {
    nr_pdcch_candidate_obs_t candidate;
    nr_pdcch_dci10_si_obs_t dci;
    const clock_t dci_start = replay_profile_start();
    const int dci_error = nr_type0_pdcch_extract_candidate(cell, &input->block, &grid, &dmrs, i, &candidate) != 0 ||
        nr_type0_pdcch_build_dci10_si_softbits(cell, &candidate, &dci) != 0 || !dci.decoder_ready;
    replay_profile_end("si_pdcch", dci_start, NULL);
    if (dci_error) {
      continue;
    }
    ++attempts;
    if (!dci.crc_ok) {
      continue;
    }
    ++crc_passes;
    printf("replay_pdcch: status=%s frame=%u slot=%u candidate=%u al=%u dci=0x%llx\n",
           dci.system_info_indicator ? "other_si" : "crc_ok", dci.frame, dci.slot,
           (unsigned)i, (unsigned)candidate.aggregation_level, (unsigned long long)dci.payload);
    if (dci.system_info_indicator) {
      continue;
    }
    nr_sib1_pdsch_grant_t grant;
    if (nr_sib1_pdsch_grant_from_dci(cell, &dci, &grant) != 0) {
      printf("replay_grant: status=unsupported frame=%u slot=%u fda=%u tda=%u\n",
             dci.frame, dci.slot, (unsigned)dci.frequency_domain_assignment,
             (unsigned)dci.time_domain_assignment);
      continue;
    }
    printf("replay_grant: status=ok frame=%u slot=%u pdsch_frame=%u pdsch_slot=%u "
           "rb_start=%u rb_count=%u first_symbol=%u symbols=%u mcs=%u rv=%u\n",
           dci.frame, dci.slot, grant.pdsch_frame, grant.pdsch_slot,
           (unsigned)grant.rb_start, (unsigned)grant.rb_size, (unsigned)grant.start_symbol,
           (unsigned)grant.num_symbols, (unsigned)grant.mcs, (unsigned)grant.redundancy_version);
    nr_sib1_tb_t tb;
    const clock_t pdsch_start = replay_profile_start();
    const int rc = nr_sib1_decode_pdsch(cell, &input->block, &grant, &tb);
    replay_profile_end("si_pdsch", pdsch_start, &tb);
    if (rc == NR_SIB1_TB_OK) {
      printf("sib1_tb: crc=ok pci=%u frame=%u slot=%u iterations=%u bytes=%u hex=",
             (unsigned)cell->pci, grant.pdsch_frame, grant.pdsch_slot,
             (unsigned)tb.iterations, (unsigned)tb.num_bytes);
      for (uint16_t byte = 0U; byte < tb.num_bytes; ++byte) {
        printf("%02x", (unsigned)tb.bytes[byte]);
      }
      putchar('\n');
      return 1;
    }
    printf("sib1_tb: status=%s pci=%u frame=%u slot=%u iterations=%u\n",
           rc == NR_SIB1_NEED_IQ ? "need_iq" : rc == NR_SIB1_UNSUPPORTED ? "unsupported" :
           rc == NR_SIB1_CRC_FAIL ? "crc_fail" : "rx_error",
           (unsigned)cell->pci, grant.pdsch_frame, grant.pdsch_slot, (unsigned)tb.iterations);
  }
  if (!crc_passes) {
    printf("replay_pdcch: status=%s frame=%u slot=%u candidates=%u\n",
           attempts ? "crc_fail" : "rx_error", window->frame, window->slot, attempts);
  }
  return 0;
}

static int replay_sib1(replay_input_t *input, c16_t *buffer, const nr_sync_state_t *sync)
{
  nr_cell_ctx_t cell;
  if (configure_cell(input, sync, &cell) != 0) {
    return 4;
  }

  const uint32_t margin = nr_slot_len_fs(input->block.fs_hz, cell.type0_css.scs_pdcch_khz, 0U);
  /* The scheduling view carries indices only. Read actual IQ for each occasion it finds. */
  nr_iq_block_t schedule = {.fs_hz = input->block.fs_hz};
  unsigned occasions = 0U;
  for (uint64_t cursor = 0U; cursor < input->samples;) {
    const uint64_t search = input->samples - cursor + margin;
    schedule.abs_samp0 = input->origin + cursor;
    schedule.nsamps = search > UINT32_MAX ? UINT32_MAX : (uint32_t)search;
    nr_coreset0_monitor_window_t window;
    if (nr_type0_coreset0_monitor_window(&cell, &schedule, &window) != 0) {
      break;
    }
    const uint64_t start = cursor + window.start_samp;
    if (start >= input->samples || window.len_samp > input->samples - start) {
      printf("replay_pdcch: status=need_iq frame=%u slot=%u file_sample=%" PRIu64 "\n",
             window.frame, window.slot, start);
      break;
    }
    ++occasions;
    const int rc = try_occasion(input, buffer, &cell, start, &window);
    if (rc) {
      return rc > 0 ? 0 : 1;
    }
    cursor = start + window.len_samp;
  }
  printf("replay_sib1: status=%s occasions=%u\n",
         occasions ? "no_crc_passing_tb" : "no_complete_occasion", occasions);
  return 4;
}

int main(int argc, char **argv)
{
  uint32_t read_samples = 65536U;
  double fs_override = 0.0;
  int require_sib1 = 0;
  int first_path = 0;
  int ssb_lpf = 0;
  const char *path = NULL;
  const char *toa_epoch = NULL;
  for (int i = 1; i < argc; ++i) {
    if (!strcmp(argv[i], "--sib1")) {
      require_sib1 = 1;
    } else if (!strcmp(argv[i], "--first-path") && !first_path) {
      first_path = 1;
    } else if (!strcmp(argv[i], "--ssb-lpf") && !ssb_lpf) {
      ssb_lpf = 1;
    } else if (!strcmp(argv[i], "--toa-rx") && i + 1 < argc && !toa_epoch) {
      toa_epoch = argv[++i];
      const char *allowed = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-";
      const size_t len = strlen(toa_epoch);
      if (len == 0U || len > 64U || !strncmp(toa_epoch, "--", 2) || strspn(toa_epoch, allowed) != len) {
        fprintf(stderr, "replay_toa: invalid epoch identifier\n");
        return 1;
      }
    } else if (!strcmp(argv[i], "--read-samples") && i + 1 < argc) {
      char *end;
      errno = 0;
      const char *arg = argv[++i];
      const unsigned long value = strtoul(arg, &end, 10);
      if (*arg < '0' || *arg > '9' || *end || errno || value == 0U || value > UINT32_MAX) {
        return 1;
      }
      read_samples = (uint32_t)value;
    } else if (!path && argv[i][0] != '-') {
      path = argv[i];
    } else if (path && fs_override == 0.0) {
      char *end;
      fs_override = strtod(argv[i], &end);
      if (*end || !isfinite(fs_override) || fs_override <= 0.0) {
        return 1;
      }
    } else {
      path = NULL;
      break;
    }
  }
  if (!path || (require_sib1 && toa_epoch) || ((first_path || ssb_lpf) && !toa_epoch)) {
    fprintf(stderr, "usage: %s <capture.c16> [fs_hz] [--sib1 | --toa-rx EPOCH [--first-path] [--ssb-lpf]] [--read-samples N]\n", argv[0]);
    return 1;
  }

  replay_input_t input = {0};
  const clock_t input_start = replay_profile_start();
  const int input_rc = replay_open(&input, path, fs_override, read_samples);
  replay_profile_end("iq_index", input_start, NULL);
  if (input_rc != 0) {
    if (input.file) {
      fclose(input.file);
    }
    return 1;
  }
  if (toa_epoch && !input.hardware_time_valid) {
    fprintf(stderr, "replay_toa: verified hardware sample index and its recording sample rate required\n");
    fclose(input.file);
    return 1;
  }
  if (ssb_lpf) {
    if (fabs(input.block.fs_hz - 15360000.) >= 0.5 || nr_v0_get_ssb_scs_khz() != 30U ||
        input.block.ssb_freq_offset_hz != 0.) {
      fprintf(stderr, "replay_toa: --ssb-lpf requires 15.36 MS/s, SCS 30 kHz, SSB offset 0 Hz\n");
      fclose(input.file);
      return 1;
    }
    puts("replay_ssb_lpf: taps=129 cutoff_hz=4500000 centered=yes");
  }
  /* All FR1 SSB candidates in Cases A/B/C start with four short normal CPs. */
  nr_v0_set_ssb_abs_start_symbol(input.legacy_prefix ? -1 : 2);
  const size_t overlap = nr_v0_ssb_burst_len_fs(input.block.fs_hz) + 16U;
  const size_t capacity = input.origin + overlap + (toa_epoch ? overlap : 0U);
  c16_t *buffer = malloc(capacity * sizeof(*buffer));
  c16_t *scratch = ssb_lpf ? malloc((capacity + 2 * NR_SSB_LPF_RADIUS) * sizeof(*scratch)) : NULL;
  int rc = 1;
  if (buffer && (!ssb_lpf || scratch)) {
    nr_sync_state_t sync;
    rc = acquire(&input, buffer, scratch, &sync, toa_epoch, first_path);
    if (!rc && !toa_epoch) {
      rc = replay_sib1(&input, buffer, &sync);
    }
  }
  free(scratch);
  free(buffer);
  fclose(input.file);
  return rc == 4 && !require_sib1 ? 0 : rc;
}
