#include "replay_toa_iq_input.h"
#include "replay_profile.h"
#include "positioning/common/nr_dl_phy_internal.h"

#include <inttypes.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

enum { slots_per_frame = 20, symbols_per_slot = 14, max_tda = 16, max_monitors = 129 };

typedef struct {
  uint32_t frame, slot, symbol;
  uint64_t file_sample; /* Slot start, not CORESET start. */
} monitor_t;

typedef struct {
  nr_cell_ctx_t cell;
  int64_t anchor_sample;
  double fs_hz;
  double ssb_offset_hz;
  uint64_t window_start, window_end;
  uint16_t rnti, coreset_crb;
  uint8_t dl_symbols[slots_per_frame];
  uint8_t msg4;
  uint8_t counts[5], tda_count, monitor_count;
  nr_dl_time_allocation_t allocations[max_tda];
  monitor_t monitors[max_monitors];
} rar_plan_t;

/* Private numeric input from replay_rar.py. The public input is its JSON. */
static int load_plan(rar_plan_t *plan)
{
  unsigned pci, sfn, ssb, coreset, ss0, k_ssb, dmrs, rnti, crb, ntda, nmon;
  unsigned al4, al8, al16;
  if (scanf("%u %u %" SCNd64 " %lf %f %lf %u %u %u %u %u %u %u %" SCNu64 " %" SCNu64
            " %u %u %u %u %u",
            &pci, &sfn, &plan->anchor_sample, &plan->fs_hz, &plan->cell.cfo_hz,
            &plan->ssb_offset_hz, &ssb, &coreset, &ss0, &k_ssb, &dmrs, &rnti, &crb,
            &plan->window_start, &plan->window_end, &al4, &al8, &al16, &ntda, &nmon) != 20 ||
      pci >= 1008U || sfn >= 1024U || ssb >= 8U || coreset >= 16U || ss0 >= 16U ||
      k_ssb >= 24U || dmrs > 1U || !rnti || rnti > (plan->msg4 ? 0xffefU : 8959U) || crb >= 275U ||
      !isfinite(plan->fs_hz) || plan->fs_hz < 7680000.0 || plan->fs_hz > 122880000.0 ||
      !isfinite(plan->cell.cfo_hz) || !isfinite(plan->ssb_offset_hz) ||
      plan->window_start >= plan->window_end || plan->window_end > INT64_MAX / 4U ||
      plan->window_end - plan->window_start > (uint64_t)plan->fs_hz * (plan->msg4 ? 64U : 10U) / 1000U ||
      al4 > 8U || al8 > 8U || al16 > 8U || ntda > max_tda || nmon > (plan->msg4 ? max_monitors : 20U) ||
      (!plan->msg4 && !nmon)) {
    return -1;
  }
  plan->cell.valid = 1U;
  plan->cell.pci = (uint16_t)pci;
  plan->cell.sfn = sfn;
  plan->cell.ssb_index = (uint8_t)ssb;
  plan->cell.nr_band = 78;
  plan->cell.mib = (nr_mib_info_t){
      .valid = 1U, .subcarrier_spacing_common = 1U, .ssb_subcarrier_offset_full = (uint8_t)k_ssb,
      .control_resource_set_zero = (uint8_t)coreset, .search_space_zero = (uint8_t)ss0,
      .dmrs_typeA_position = (uint8_t)dmrs};
  plan->rnti = (uint16_t)rnti;
  plan->coreset_crb = (uint16_t)crb;
  plan->counts[2] = (uint8_t)al4;
  plan->counts[3] = (uint8_t)al8;
  plan->counts[4] = (uint8_t)al16;
  plan->tda_count = (uint8_t)ntda;
  plan->monitor_count = (uint8_t)nmon;
  for (size_t i = 0U; i < slots_per_frame; ++i) {
    unsigned limit;
    if (scanf("%u", &limit) != 1 || limit > symbols_per_slot) {
      return -1;
    }
    plan->dl_symbols[i] = (uint8_t)limit;
  }
  for (uint8_t i = 0U; i < plan->tda_count; ++i) {
    unsigned k0, start, count, mapping_a;
    if (scanf("%u %u %u %u", &k0, &start, &count, &mapping_a) != 4 ||
        k0 > 32U || start >= symbols_per_slot || !count || count > symbols_per_slot - start ||
        mapping_a > 1U) {
      return -1;
    }
    plan->allocations[i] = (nr_dl_time_allocation_t){(uint8_t)k0, (uint8_t)start,
                                                    (uint8_t)count, (uint8_t)mapping_a};
  }
  for (uint8_t i = 0U; i < plan->monitor_count; ++i) {
    monitor_t *m = &plan->monitors[i];
    if (scanf("%u %u %u %" SCNu64, &m->frame, &m->slot, &m->symbol, &m->file_sample) != 4 ||
        m->frame >= 1024U || m->slot >= slots_per_frame || m->symbol >= symbols_per_slot ||
        m->file_sample >= plan->window_end || (i && m->file_sample <= plan->monitors[i - 1].file_sample)) {
      return -1;
    }
  }
  return 0;
}

static uint32_t symbol_offset(double fs_hz, uint32_t slot, uint32_t symbol)
{
  uint32_t offset = 0U;
  for (uint32_t i = 0U; i < symbol; ++i) {
    offset += nr_ofdm_symbol_len_fs(fs_hz, 30U, slot * symbols_per_slot + i);
  }
  return offset;
}

static void scan_monitor(const rar_plan_t *plan, const monitor_t *m, const nr_iq_block_t *blk)
{
  const char *label = plan->msg4 ? "msg4" : "rar";
  const nr_cell_ctx_t *cell = &plan->cell;
  const nr_sib1_rx_plan_t *pdcch = &cell->sib1_rx;
  const uint32_t end_symbol = m->symbol + (uint32_t)pdcch->coreset_num_symbols;
  const nr_coreset0_monitor_window_t win = {
      .valid = 1U, .frame = m->frame, .slot = m->slot,
      .start_samp = symbol_offset(blk->fs_hz, m->slot, m->symbol),
      .first_symbol_index = m->symbol, .num_symbols = (uint32_t)pdcch->coreset_num_symbols,
      .start_sc_rel_dc = pdcch->coreset0_start_sc_rel_dc, .end_sc_rel_dc = pdcch->coreset0_end_sc_rel_dc,
      .num_rbs = pdcch->coreset_num_rbs};
  nr_coreset0_grid_t grid;
  nr_coreset0_dmrs_obs_t dmrs;
  if (end_symbol > plan->dl_symbols[m->slot] || m->file_sample + win.start_samp < plan->window_start) {
    return;
  }
  const clock_t grid_start = replay_profile_start();
  const int grid_error = nr_coreset0_extract_grid_window(cell, blk, &win, &grid) ||
      nr_type0_coreset0_extract_dmrs(cell, blk, &grid, &dmrs);
  replay_profile_end(plan->msg4 ? "msg4_pdcch" : "rar_pdcch", grid_start, NULL);
  if (grid_error) {
    return;
  }
  for (uint8_t i = 0U; i < pdcch->candidate_count; ++i) {
    nr_pdcch_candidate_obs_t candidate;
    nr_pdcch_dci10_si_obs_t dci;
    const clock_t dci_start = replay_profile_start();
    const int dci_error = nr_pdcch_extract_css_candidate(pdcch, &grid, &dmrs, i, &candidate) ||
        (plan->msg4 ? nr_pdcch_decode_tc_dci(cell, &candidate, plan->rnti, &dci) :
                      nr_pdcch_decode_rar_dci(cell, &candidate, plan->rnti, &dci)) || !dci.crc_ok;
    replay_profile_end(plan->msg4 ? "msg4_pdcch" : "rar_pdcch", dci_start, NULL);
    if (dci_error) {
      continue;
    }
    printf("%s_dci: frame=%u slot=%u al=%u fda=%u tda=%u mcs=%u tb_scaling=%u\n",
           label, m->frame, m->slot, (unsigned)dci.aggregation_level, (unsigned)dci.frequency_domain_assignment,
           (unsigned)dci.time_domain_assignment, (unsigned)dci.mcs, (unsigned)dci.tb_scaling);
    nr_sib1_pdsch_grant_t grant;
    if (nr_css_pdsch_grant_from_dci(cell, &dci, plan->coreset_crb,
                                   plan->allocations, plan->tda_count, &grant)) {
      printf("%s_pdsch: status=unsupported_grant\n", label);
      continue;
    }
    const unsigned pdsch_end = grant.start_symbol + grant.num_symbols;
    const uint64_t pdsch_slot_sample = m->file_sample +
        (uint64_t)grant.k0 * nr_slot_len_fs(blk->fs_hz, 30U, m->slot);
    const uint64_t pdsch_end_sample = pdsch_slot_sample + symbol_offset(blk->fs_hz, grant.pdsch_slot, pdsch_end);
    if (pdsch_end > plan->dl_symbols[grant.pdsch_slot] ||
        (!grant.k0 && grant.start_symbol < end_symbol) ||
        pdsch_end_sample > plan->window_end) {
      printf("%s_pdsch: status=outside_dl_or_window\n", label);
      continue;
    }
    nr_sib1_tb_t tb;
    const clock_t pdsch_start = replay_profile_start();
    const int rc = nr_dl_decode_pdsch(cell, blk, &grant, &tb);
    replay_profile_end(plan->msg4 ? "msg4_pdsch" : "rar_pdsch", pdsch_start, &tb);
    if (rc != NR_SIB1_TB_OK) {
      printf("%s_pdsch: status=%s\n", label, rc == NR_SIB1_NEED_IQ ? "need_iq" :
             rc == NR_SIB1_CRC_FAIL ? "crc_fail" : "unsupported");
      continue;
    }
    printf("%s_tb: frame=%u slot=%u ", label, grant.pdsch_frame, grant.pdsch_slot);
    if (plan->msg4) {
      printf("end_sample=%" PRIu64 " pdcch_sfn=%u pdcch_slot=%u first_cce=%u n_cce_total=%u "
             "harq_process_number=%u pucch_resource_indicator=%u harq_feedback_timing_indicator=%u ",
             pdsch_end_sample, m->frame, m->slot, (unsigned)dci.first_cce, (unsigned)candidate.n_cce_total,
             (unsigned)dci.harq_process_number, (unsigned)dci.pucch_resource_indicator,
             (unsigned)dci.harq_feedback_timing_indicator);
    }
    fputs("hex=", stdout);
    for (uint16_t byte = 0U; byte < tb.num_bytes; ++byte) {
      printf("%02x", (unsigned)tb.bytes[byte]);
    }
    putchar('\n');
  }
}

static int scan(rar_plan_t *plan, replay_input_t *input)
{
  nr_cell_ctx_t *cell = &plan->cell;
  nr_v0_set_ssb_scs_khz(30U);
  input->origin = nr_frame_len_fs(plan->fs_hz, 30U);
  input->block.ssb_freq_offset_hz = plan->ssb_offset_hz;
  if (plan->anchor_sample < -(int64_t)input->origin ||
      plan->anchor_sample > INT64_MAX / 4 ||
      fabs(plan->fs_hz - nr_v0_ssb_nfft(plan->fs_hz) * 30000.0) > 0.0 ||
      nr_type0_css_from_mib(&cell->mib, cell->ssb_index, cell->sfn, 20U, &cell->type0_css) ||
      nr_sib1_rx_plan_for_frame_slot(cell, cell->sfn, 0U, &cell->sib1_rx) ||
      nr_pdcch_fill_css_candidates(&cell->sib1_rx, plan->counts) || !cell->sib1_rx.candidate_count) {
    fprintf(stderr, "RAR IQ: unsupported CORESET0, candidates or timing\n");
    return 1;
  }
  cell->timing_ref_valid = 1U;
  cell->timing_ref_fs_hz = plan->fs_hz;
  cell->frame_start_abs_samp = (uint64_t)((int64_t)input->origin + plan->anchor_sample);
  const double half_fft = nr_v0_ssb_nfft(plan->fs_hz) / 2.0;
  const double ssb_bins = plan->ssb_offset_hz / 30000.0;
  if (cell->sib1_rx.coreset0_start_sc_rel_dc + ssb_bins < -half_fft ||
      cell->sib1_rx.coreset0_end_sc_rel_dc + ssb_bins >= half_fft) {
    fprintf(stderr, "RAR IQ: CORESET0 is outside the sampled band\n");
    return 1;
  }
  unsigned max_k0 = 1U; /* The default PDSCH tables reach at most the next slot. */
  for (uint8_t i = 0U; i < plan->tda_count; ++i) {
    if (plan->allocations[i].k0 > max_k0) {
      max_k0 = plan->allocations[i].k0;
    }
  }
  const uint32_t capacity = (max_k0 + 1U) * nr_slot_len_fs(plan->fs_hz, 30U, 0U);
  c16_t *buffer = malloc((size_t)capacity * sizeof(*buffer));
  if (!buffer) {
    return 1;
  }
  int rc = 0;
  for (uint8_t i = 0U; i < plan->monitor_count; ++i) {
    const monitor_t *monitor = &plan->monitors[i];
    const uint64_t start = monitor->file_sample;
    if (start >= input->samples) {
      break;
    }
    uint64_t end = input->samples < plan->window_end ? input->samples : plan->window_end;
    if (end - start > capacity) {
      end = start + capacity;
    }
    if (replay_read(input, start, (uint32_t)(end - start), buffer)) {
      rc = 1;
      break;
    }
    scan_monitor(plan, monitor, &input->block);
  }
  if (!rc) {
    printf("%s_scan: complete=%u\n", plan->msg4 ? "msg4" : "rar",
           input->samples >= plan->window_end ? 1U : 0U);
  }
  free(buffer);
  return rc;
}

int main(int argc, char **argv)
{
  rar_plan_t plan = {0};
  if (argc == 3 && !strcmp(argv[2], "--msg4")) {
    plan.msg4 = 1U;
    --argc;
  }
  if (argc != 2 || load_plan(&plan) != 0) {
    fprintf(stderr, "RAR IQ: expected an IQ path and a valid replay_rar.py plan on stdin\n");
    return 1;
  }
  replay_input_t input = {0};
  int rc = replay_open(&input, argv[1], plan.fs_hz, 65536U);
  if (!rc) {
    rc = scan(&plan, &input);
  }
  if (input.file) {
    fclose(input.file);
  }
  return rc ? 1 : 0;
}
