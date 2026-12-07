#include "replay_toa_iq_input.h"
#include "replay_profile.h"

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

static int acquire(replay_input_t *input, c16_t *buffer, nr_sync_state_t *sync)
{
  const uint32_t step = (uint32_t)input->origin;
  const uint32_t overlap = nr_v0_ssb_burst_len_fs(input->block.fs_hz) + 16U;
  float best_failed_metric = -1.0f;
  int saw_pss = 0;
  for (uint64_t offset = 0U; offset < input->samples; offset += step) {
    if (replay_read(input, offset, available(input, offset, step + overlap), buffer)) {
      return 1;
    }
    nr_pss_hit_t hits[5] = {0};
    const clock_t pss_start = replay_profile_start();
    const int pss_rc = nr_ssb_pss_search(&input->block, hits, 4);
    replay_profile_end("pss", pss_start, NULL);
    if (pss_rc == 0) {
      saw_pss = 1;
    } else {
      memset(hits, 0, sizeof(hits));
    }
    if (offset == 0U && input->legacy_prefix && input->seed_pci < 1008 &&
        (uint32_t)input->seed_offset < input->block.nsamps) {
      hits[4] = (nr_pss_hit_t){.nid2 = (uint8_t)(input->seed_pci % 3),
                               .peak_samp = input->seed_offset,
                               .coarse_cfo_hz = input->seed_cfo,
                               .metric = input->seed_metric};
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
      if (i == 4U) {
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
  const char *path = NULL;
  for (int i = 1; i < argc; ++i) {
    if (!strcmp(argv[i], "--sib1")) {
      require_sib1 = 1;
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
  if (!path) {
    fprintf(stderr, "usage: %s <capture.c16> [fs_hz] [--sib1] [--read-samples N]\n", argv[0]);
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
  /* All FR1 SSB candidates in Cases A/B/C start with four short normal CPs. */
  nr_v0_set_ssb_abs_start_symbol(input.legacy_prefix ? -1 : 2);
  const size_t capacity = input.origin + nr_v0_ssb_burst_len_fs(input.block.fs_hz) + 16U;
  c16_t *buffer = malloc(capacity * sizeof(*buffer));
  int rc = 1;
  if (buffer) {
    nr_sync_state_t sync;
    rc = acquire(&input, buffer, &sync);
    if (!rc) {
      rc = replay_sib1(&input, buffer, &sync);
    }
    free(buffer);
  }
  fclose(input.file);
  return rc == 4 && !require_sib1 ? 0 : rc;
}
