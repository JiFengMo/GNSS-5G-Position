#include "nr_pos_api.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

/* Rate-matched DCI bits from OAI polar_encoder_fast at
 * 9b8843b4f711e4c2c1e3e6b9ad19a0b3a757593c (A=37, E=108*aggregation).
 * Each hex digit contains four consecutive bits, earliest bit first. */
static const char sib1_al4[] =
    "165b91794c5b6edcf7454c012a6734dcad45160170673b89a21019547f326189f"
    "8104354253207b525685db552e07f68703d08e02a3d";
static const char wrong_crc_mask_al8[] =
    "274e05937d4e721b5f9350c6281b0ac6d7be4e270a9c6cfa8dbe1427509c36fa"
    "82eb1b725fc939afd8eb417205c963afbed763f5e4d7eb8239f536a0b1826ca0"
    "274e05937d4e721b5f9350c6281b0ac6d7be4e270a9c6cfa8dbe1427509c36fa"
    "82eb1b725fc939afd8eb4172";
static const char other_si_al8[] =
    "ee59a0e88795bb0cc924f5bdd2c09c711ea98730afe7c9817765eefcc62ba04d4"
    "bfcd265fab29cd42230bba9937ef51877c0c68e1e0c2295af4293db4b59fa17"
    "ee59a0e88795bb0cc924f5bdd2c09c711ea98730afe7c9817765eefcc62ba04d4"
    "bfcd265fab29cd42230bba9";

static void advance_gold(uint32_t *x1, uint32_t *x2)
{
  const uint32_t next1 = (*x1 ^ (*x1 >> 3U)) & 1U;
  const uint32_t next2 = (*x2 ^ (*x2 >> 1U) ^ (*x2 >> 2U) ^ (*x2 >> 3U)) & 1U;
  *x1 = (*x1 >> 1U) | (next1 << 30U);
  *x2 = (*x2 >> 1U) | (next2 << 30U);
}

static int load_vector(uint16_t pci, const char *coded_hex, uint8_t aggregation,
                       nr_pdcch_candidate_obs_t *candidate)
{
  uint32_t x1 = 1U;
  uint32_t x2 = pci; /* TS 38.211 7.3.2.3, Type0 common search space. */
  *candidate = (nr_pdcch_candidate_obs_t){
      .valid = 1U, .frame = 100U, .slot = 0U, .aggregation_level = aggregation,
      .num_data_re = (uint16_t)(aggregation * NR_PDCCH_BITS_PER_CCE / 2U)};
  const uint32_t bit_count = 2U * candidate->num_data_re;
  if (strlen(coded_hex) * 4U != bit_count) {
    return -1;
  }
  for (uint32_t i = 0; i < 1600U; i++) {
    advance_gold(&x1, &x2);
  }
  for (uint32_t i = 0; i < bit_count; i++) {
    const char hex = coded_hex[i / 4U];
    const unsigned nibble = (unsigned)(hex >= 'a' ? hex - 'a' + 10 : hex - '0');
    const unsigned coded_bit = (nibble >> (3U - i % 4U)) & 1U;
    const float component = (coded_bit ^ ((x1 ^ x2) & 1U)) ? -1.0f : 1.0f;
    if (i % 2U == 0U) {
      candidate->eq_re[i / 2U].r = component;
    } else {
      candidate->eq_re[i / 2U].i = component;
    }
    advance_gold(&x1, &x2);
  }
  return 0;
}

static int decode_vector(const nr_cell_ctx_t *cell, const char *coded_hex,
                         uint8_t aggregation, nr_pdcch_dci10_si_obs_t *dci)
{
  nr_pdcch_candidate_obs_t candidate;
  if (load_vector(cell->pci, coded_hex, aggregation, &candidate) != 0) {
    return -1;
  }
  return nr_type0_pdcch_build_dci10_si_softbits(cell, &candidate, dci);
}

#define CHECK(condition) do { if (!(condition)) { \
  fprintf(stderr, "line %d: %s (payload=%llx crc_xor=%06x)\n", \
          __LINE__, #condition, (unsigned long long)dci.payload, (unsigned)dci.crc_xor); \
  return 1; \
} } while (0)

/* CORESET0 index 0 (15/15 or 30/30 kHz), SearchSpace0 index 0, PCI 84, AL4 starting
 * at CCE0. TS 38.211 7.3.2.2 gives REG bundles 4,0,5,1, corresponding
 * to RBs 0-5 and 12-17 over both symbols. The transmit grid and IDFT
 * here do not use any software receiver mapping or timing helpers. */
enum { fixture_nfft = 512, short_cp = 36, max_long_cp = 44 };

static void make_iq(const nr_pdcch_candidate_obs_t *tx, const nr_iq_block_t *block,
                    uint32_t long_cp, double cfo_hz)
{
  enum { num_sc = 288, pci = 84 };
  const double tau = 6.2831853071795864769;
  const uint32_t cp_lengths[] = {long_cp, short_cp};
  uint32_t sym_start = 0U;
  uint32_t data_index = 0U;

  for (uint32_t sym = 0; sym < 2U; sym++) {
    cf32_t grid[num_sc] = {0};
    uint32_t x1 = 1U;
    uint32_t x2 = ((1U << 17U) * (sym + 1U) * (2U * pci + 1U) + 2U * pci) & 0x7fffffffU;
    for (uint32_t i = 0; i < 1600U; i++) {
      advance_gold(&x1, &x2);
    }
    for (uint32_t sc = 0; sc < num_sc; sc++) {
      const uint32_t rb = sc / 12U;
      const int selected = rb < 6U || (rb >= 12U && rb < 18U);
      if (sc % 4U == 1U) {
        const float i = ((x1 ^ x2) & 1U) ? -1.0f : 1.0f;
        advance_gold(&x1, &x2);
        const float q = ((x1 ^ x2) & 1U) ? -1.0f : 1.0f;
        advance_gold(&x1, &x2);
        if (selected) {
          grid[sc] = (cf32_t){.r = i, .i = q};
        }
      } else if (selected) {
        grid[sc] = tx->eq_re[data_index++];
      }
    }

    const uint32_t cp = cp_lengths[sym];
    for (uint32_t n = 0; n < fixture_nfft + cp; n++) {
      const double sample_in_symbol = (double)n - cp;
      const uint32_t sample_in_block = sym_start + n;
      double re = 0.0;
      double im = 0.0;
      for (int sc = 0; sc < num_sc; sc++) {
        const double phase = tau * ((sc - 120) * sample_in_symbol / fixture_nfft +
                                    cfo_hz * sample_in_block / block->fs_hz);
        re += grid[sc].r * cos(phase) - grid[sc].i * sin(phase);
        im += grid[sc].r * sin(phase) + grid[sc].i * cos(phase);
      }
      block->rx[0][sample_in_block] = (c16_t){.r = (int16_t)lrint(60.0 * re),
                                             .i = (int16_t)lrint(60.0 * im)};
    }
    sym_start += fixture_nfft + cp;
  }
}

static int check_iq(uint32_t scs_khz, uint32_t long_cp, double cfo_hz)
{
  c16_t iq[2 * fixture_nfft + max_long_cp + short_cp];
  nr_iq_block_t block = {.rx = {iq}, .abs_samp0 = 1000U,
                         .nsamps = 2U * fixture_nfft + long_cp + short_cp,
                         .fs_hz = 1000.0 * scs_khz * fixture_nfft};
  nr_cell_ctx_t cell = {.valid = 1U, .pci = 84U, .sfn = 100U,
                        .mib = {.valid = 1U, .subcarrier_spacing_common = (scs_khz == 30U)},
                        .cfo_hz = (float)cfo_hz, .frame_start_abs_samp = block.abs_samp0,
                        .timing_ref_fs_hz = block.fs_hz, .timing_ref_valid = 1U};
  nr_coreset0_grid_t grid;
  nr_coreset0_dmrs_obs_t dmrs;
  nr_pdcch_candidate_obs_t candidate;
  nr_pdcch_dci10_si_obs_t dci = {0};
  nr_sib1_pdsch_grant_t grant;

  nr_v0_set_ssb_scs_khz(scs_khz);
  CHECK(nr_type0_css_from_mib(&cell.mib, 0U, cell.sfn, 20U, &cell.type0_css) == 0);
  CHECK(nr_sib1_rx_plan_for_frame_slot(&cell, 100U, 0U, &cell.sib1_rx) == 0);
  CHECK(load_vector(cell.pci, sib1_al4, 4U, &candidate) == 0);
  make_iq(&candidate, &block, long_cp, cfo_hz);
  CHECK(nr_type0_coreset0_extract_grid(&cell, &block, &grid) == 0 && grid.valid);
  CHECK(nr_type0_coreset0_extract_dmrs(&cell, &block, &grid, &dmrs) == 0 && dmrs.valid);
  CHECK(nr_type0_pdcch_extract_candidate(&cell, &block, &grid, &dmrs, 1U, &candidate) == 0);
  CHECK(candidate.valid && candidate.aggregation_level == 4U && candidate.first_cce == 0U);
  CHECK(nr_type0_pdcch_build_dci10_si_softbits(&cell, &candidate, &dci) == 0);
  CHECK(dci.crc_ok && dci.payload == UINT64_C(0x7b6260000));
  CHECK(nr_sib1_pdsch_grant_from_dci(&cell, &dci, &grant) == 0 && grant.valid);
  return 0;
}

int main(void)
{
  nr_cell_ctx_t cell = {.valid = 1U, .pci = 84U, .sfn = 100U, .mib = {.valid = 1U}};
  nr_pdcch_dci10_si_obs_t dci = {0};
  nr_sib1_pdsch_grant_t grant;

  CHECK(nr_type0_css_from_mib(&cell.mib, 0U, cell.sfn, 20U, &cell.type0_css) == 0);
  CHECK(nr_sib1_rx_plan_for_frame_slot(&cell, 100U, 0U, &cell.sib1_rx) == 0);
  CHECK(decode_vector(&cell, sib1_al4, 4U, &dci) == 0);
  CHECK(dci.valid && dci.decoder_ready && dci.crc_ok && dci.crc_xor == 0xffffU);
  CHECK(dci.payload == UINT64_C(0x7b6260000) && dci.freq_assignment_bits == 9U);
  CHECK(dci.frequency_domain_assignment == 123U && dci.time_domain_assignment == 6U);
  CHECK(dci.mcs == 9U && dci.redundancy_version == 2U && dci.system_info_indicator == 0U);
  CHECK(nr_sib1_pdsch_grant_from_dci(&cell, &dci, &grant) == 0 && grant.valid);
  CHECK(grant.pdsch_frame == 100U && grant.pdsch_slot == 0U);
  CHECK(grant.rb_start == 3U && grant.rb_size == 6U);
  CHECK(grant.start_symbol == 4U && grant.num_symbols == 4U);

  dci.frequency_domain_assignment = 300U;
  CHECK(nr_sib1_pdsch_grant_from_dci(&cell, &dci, &grant) != 0 && !grant.valid);

  CHECK(decode_vector(&cell, wrong_crc_mask_al8, 8U, &dci) == 0);
  CHECK(dci.decoder_ready && !dci.crc_ok && dci.crc_xor == 0x1234U);
  CHECK(nr_sib1_pdsch_grant_from_dci(&cell, &dci, &grant) != 0 && !grant.valid);

  CHECK(decode_vector(&cell, other_si_al8, 8U, &dci) == 0);
  CHECK(dci.decoder_ready && dci.crc_ok && dci.system_info_indicator == 1U);
  CHECK(nr_sib1_pdsch_grant_from_dci(&cell, &dci, &grant) != 0 && !grant.valid);
  return check_iq(15U, 40U, 0.0) || check_iq(15U, 40U, 9000.0) ||
         check_iq(15U, 40U, -9000.0) || check_iq(30U, 44U, 18000.0);
}
