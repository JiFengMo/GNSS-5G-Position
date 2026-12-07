#include "positioning/common/nr_dl_phy_internal.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

/* SIB1 UPER from pycrate 0.7.11, coding vectors from py3gpp 0.6.0.
 * A=480, G=1296, BG2, Zc=64 (i_LS=0), CRC16, QPSK. */
static const char expected_tb[] =
    "440008200201000001000000042a0200000000000cc0db240210000000cd06d922402b00"
    "50c48c7fc321d00940000000000000000000000000000000";
static const char codeword_rv0[] =
    "114444505150101154e0a110a2ca193154190205001055055100a4f3043cf696081c7000"
    "0dda40407301f464c1e43aeab00a0c06b25401d231514504505054411004451001440400"
    "00101411540444414005044004141044344a88a89005022223220260a2aa2c075eb2bc5e"
    "b01104381416f03a8b70a29edad0088f41dbb6522dd4f470035df52b1e97982600200c31"
    "6e6de1a146a50511e72d81a8541e404aa5c3";
static const char codeword_rv1[] =
    "023115c53773fc76550e1575bf4af60049b35c68f9280468e5401ea0d190f617a8d89799"
    "71d06000590d34ec12e522a28e08a1a0a88220189a2102dc0d4451352823bc48c8c6804b"
    "49d0592c35dd3dd54105240b1041574011845000494bf9656dac35220c25386ca56003b0"
    "5129a0a1004ec2a268a00abcaca016fbeb063d6a251d55401962dd9a8602990a0a26ca0a"
    "4200a82884940a96d1498c8b08e447188928";
static const char codeword_rv2[] =
    "a86a04a02a26a2a18000a20a389821ca11451c40060000100020200214a80e99e27a1002"
    "7885d58c049383a4e7082aaa2aaad20f4c0274d2be90730ca000c682b28ade596b500d4a"
    "20894ed10270e703505715999500d041516c4c5128a2870d2ad50b7aaa803694ee310910"
    "67554149c055840000551d3c5438a7965c5254888a2102000400556565b14a0993ab0501"
    "4dce35ab8608a1a28a8a8812388fd2a85511";
static const char codeword_rv3[] =
    "ac01510200411800aa8a8a22800222020a028a882a020800020000000020200aa000aa22"
    "0082902566de40088b91931b0b907bf5348ba773540750002a16a8a9589f47b0f165c760"
    "0ccf2267d9291cc8583089a4d01d85e3e4930a1aa43abf1c50d0ab500002d39442f6800f"
    "0a0ff069114444505150101154e0a110a2ca193154190205001055055100a4f3043cf696"
    "081c70000dda40407301f464c1e43aeab00a";

static const char *const rate_matched[] = {codeword_rv0, codeword_rv1, codeword_rv2, codeword_rv3};

enum { pci = 84, slot = 1, sfn = 1022, nfft = 512, slot_samples = 7680,
       start_rb = 3, max_sc = 18 * 12 };

static unsigned get_bit(const char *hex, unsigned index)
{
  const char digit = hex[index / 4U];
  const unsigned value = (unsigned)(digit >= 'a' ? digit - 'a' + 10 : digit - '0');
  return (value >> (3U - index % 4U)) & 1U;
}

static int check_ideal_llr(void)
{
  enum { encoded_bits = 1296, tb_bits = 480 };
  float llr[encoded_bits];
  for (uint8_t rv = 0; rv < 4U; ++rv) {
    for (unsigned i = 0; i < encoded_bits; ++i) {
      llr[i] = get_bit(rate_matched[rv], i) ? -8.0f : 8.0f;
    }
    nr_sib1_tb_t tb = {0};
    const int rc = nr_dlsch_decode_bg2_qpsk(llr, encoded_bits, rv, tb_bits, &tb);
    if (rc != NR_SIB1_TB_OK || tb.num_bytes != tb_bits / 8U) {
      fprintf(stderr, "ideal RV%u decode failed (rc=%d, iterations=%u)\n", rv, rc, tb.iterations);
      return 1;
    }
    const unsigned expected_gf2 = rv == 1U || rv == 2U;
    if (tb.gf2_attempted != expected_gf2 || tb.gf2_recovered != expected_gf2) {
      fprintf(stderr, "ideal RV%u unexpected GF(2) counts: %u/%u\n", rv,
              (unsigned)tb.gf2_recovered, (unsigned)tb.gf2_attempted);
      return 1;
    }
    for (unsigned bit = 0; bit < tb_bits; ++bit) {
      if (((tb.bytes[bit / 8U] >> (7U - bit % 8U)) & 1U) != get_bit(expected_tb, bit)) {
        fprintf(stderr, "ideal RV%u payload mismatch at bit %u\n", rv, bit);
        return 1;
      }
    }
    if (rv == 2U) {
      llr[0] = -llr[0];
      memset(&tb, 0, sizeof(tb));
      if (nr_dlsch_decode_bg2_qpsk(llr, encoded_bits, rv, tb_bits, &tb) != NR_SIB1_CRC_FAIL ||
          tb.num_bytes != 0U || !tb.gf2_attempted || tb.gf2_recovered) {
        fprintf(stderr, "RV2: accepted an inconsistent set of hard decisions\n");
        return 1;
      }
    }
  }
  return 0;
}

static void make_gold(unsigned seed, unsigned count, uint8_t *out)
{
  uint8_t a[1600 + 1296 + 31] = {1};
  uint8_t b[1600 + 1296 + 31] = {0};
  for (unsigned i = 0; i < 31; ++i) {
    b[i] = (seed >> i) & 1U;
  }
  for (unsigned i = 0; i < 1600U + count; ++i) {
    a[i + 31U] = a[i] ^ a[i + 3U];
    b[i + 31U] = b[i] ^ b[i + 1U] ^ b[i + 2U] ^ b[i + 3U];
  }
  for (unsigned i = 0; i < count; ++i) {
    out[i] = a[1600U + i] ^ b[1600U + i];
  }
}

static void make_pdsch(c16_t *samples, const char *coded, unsigned scs_khz,
                       double cfo, int invert_codeword, int mapping_a)
{
  const double tau = 6.283185307179586;
  const double fs = (double)scs_khz * 1000.0 * nfft;
  const double inv_sqrt2 = 0.7071067811865475;
  const unsigned first_symbol = mapping_a ? 2U : 4U;
  const unsigned end_symbol = mapping_a ? 14U : 8U;
  const unsigned n_sc = mapping_a ? 72U : 216U;
  uint8_t scrambling[1296];
  unsigned cursor = 0U;
  unsigned bit = 0U;
  make_gold((0xffffU << 15U) + pci, sizeof(scrambling), scrambling);
  for (unsigned sym = 0; sym < 14U; ++sym) {
    cf32_t grid[max_sc] = {0};
    unsigned cp = 36U;
    if (scs_khz == 15U && (sym == 0U || sym == 7U)) {
      cp = 40U;
    } else if (scs_khz == 30U && sym == 0U) {
      cp = 44U;
    }
    if (sym == first_symbol || (mapping_a && (sym == 7U || sym == 11U))) {
      uint8_t pilot[start_rb * 12U + max_sc];
      make_gold((1U << 17U) * (14U * slot + sym + 1U) * (2U * pci + 1U) + 2U * pci,
                sizeof(pilot), pilot);
      for (unsigned sc = 0; sc < n_sc; sc += 2U) {
        const unsigned p = start_rb * 12U + sc;
        grid[sc] = (cf32_t){(float)(pilot[p] ? -inv_sqrt2 : inv_sqrt2),
                            (float)(pilot[p + 1U] ? -inv_sqrt2 : inv_sqrt2)};
      }
    } else if (sym >= first_symbol && sym < end_symbol) {
      for (unsigned sc = 0; sc < n_sc; ++sc) {
        const unsigned i = get_bit(coded, bit) ^ scrambling[bit] ^ (unsigned)invert_codeword;
        ++bit;
        const unsigned q = get_bit(coded, bit) ^ scrambling[bit] ^ (unsigned)invert_codeword;
        ++bit;
        grid[sc] = (cf32_t){(float)(i ? -inv_sqrt2 : inv_sqrt2),
                            (float)(q ? -inv_sqrt2 : inv_sqrt2)};
      }
    }

    for (unsigned n = 0; n < cp + nfft; ++n) {
      double re = 0.0, im = 0.0;
      for (unsigned sc = 0; sc < n_sc; ++sc) {
        const int k = -120 + 12 * start_rb + (int)sc;
        const double phase = tau * (k * ((double)n - cp) / nfft + cfo * (cursor + n) / fs);
        const double cosine = cos(phase), sine = sin(phase);
        re += grid[sc].r * cosine - grid[sc].i * sine;
        im += grid[sc].r * sine + grid[sc].i * cosine;
      }
      /* Flat complex channel to exercise DM-RS compensation. */
      samples[cursor + n] = (c16_t){(int16_t)lrint(100.0 * re - 30.0 * im),
                                    (int16_t)lrint(100.0 * im + 30.0 * re)};
    }
    cursor += cp + nfft;
  }
}

#define REQUIRE(expr) do { if (!(expr)) { \
  fprintf(stderr, "line %d: %s (scs=%u rv=%u rc=%d)\n", \
          __LINE__, #expr, scs_khz, rv, rc); return 1; \
} } while (0)

static int run_case(unsigned scs_khz, uint8_t rv, double cfo, int corrupt, int mapping_a)
{
  int rc = -99;
  c16_t samples[slot_samples];
  const double fs = (double)scs_khz * 1000.0 * nfft;
  const unsigned rb_count = mapping_a ? 6U : 18U;
  const uint64_t frame_start = 100000000U;
  nr_cell_ctx_t cell = {.valid = 1U, .pci = pci, .sfn = sfn, .timing_ref_valid = 1U,
    .mib = {.valid = 1U, .subcarrier_spacing_common = (scs_khz == 30U)},
    .frame_start_abs_samp = frame_start, .timing_ref_fs_hz = fs, .cfo_hz = (float)cfo};
  nr_iq_block_t block = {.rx = {samples}, .abs_samp0 = frame_start + slot_samples,
                         .nsamps = slot_samples, .fs_hz = fs};
  const nr_pdcch_dci10_si_obs_t dci = {
      .valid = 1U, .crc_ok = 1U, .decoder_ready = 1U, .frame = sfn, .slot = slot,
      .rnti = 0xffffU, .mcs = 5U, .redundancy_version = rv,
      .time_domain_assignment = mapping_a ? 0U : 6U,
      .frequency_domain_assignment = (uint16_t)(mapping_a ? 24U * (rb_count - 1U) + start_rb :
                                                           24U * (25U - rb_count) + (23U - start_rb))};
  nr_sib1_pdsch_grant_t grant;
  nr_sib1_tb_t tb;
  nr_v0_set_ssb_scs_khz(scs_khz);
  REQUIRE(nr_type0_css_from_mib(&cell.mib, 0U, sfn, 20U, &cell.type0_css) == 0);
  REQUIRE(nr_sib1_rx_plan_for_frame_slot(&cell, sfn, slot, &cell.sib1_rx) == 0);
  REQUIRE(nr_sib1_pdsch_grant_from_dci(&cell, &dci, &grant) == 0);
  REQUIRE(grant.rb_size == rb_count && grant.rb_start == start_rb);
  REQUIRE(grant.start_symbol == (mapping_a ? 2U : 4U) && grant.num_symbols == (mapping_a ? 12U : 4U));
  make_pdsch(samples, rate_matched[rv], scs_khz, cfo, corrupt, mapping_a);
  rc = nr_sib1_decode_pdsch(&cell, &block, &grant, &tb);
  if (corrupt) {
    REQUIRE(rc == NR_SIB1_CRC_FAIL && tb.num_bytes == 0U);
    return 0;
  }

  REQUIRE(rc == NR_SIB1_TB_OK && tb.num_bytes == sizeof(expected_tb) / 2U);
  char actual[2U * NR_SIB1_MAX_TB_BYTES + 1U];
  for (uint16_t i = 0; i < tb.num_bytes; ++i) {
    snprintf(actual + 2U * i, 3U, "%02x", (unsigned)tb.bytes[i]);
  }
  REQUIRE(strcmp(actual, expected_tb) == 0);
  printf("sib1_tb: crc=ok pci=%u frame=%u slot=%u iterations=%u bytes=%u hex=%s\n",
         pci, sfn, slot, (unsigned)tb.iterations, (unsigned)tb.num_bytes, actual);

  block.nsamps = mapping_a ? slot_samples - 1U : slot_samples / 2U;
  rc = nr_sib1_decode_pdsch(&cell, &block, &grant, &tb);
  REQUIRE(rc == NR_SIB1_NEED_IQ && tb.num_bytes == 0U);
  grant.vrb_to_prb_mapping = 1U;
  rc = nr_sib1_decode_pdsch(&cell, &block, &grant, &tb);
  REQUIRE(rc == NR_SIB1_UNSUPPORTED && tb.num_bytes == 0U);
  return 0;
}

int main(void)
{
  return check_ideal_llr() || run_case(15U, 1U, 2400.0, 0, 1) || run_case(30U, 2U, -8500.0, 0, 1) ||
         run_case(15U, 0U, 2400.0, 0, 1) || run_case(30U, 3U, -8500.0, 0, 1) ||
         run_case(15U, 0U, 3000.0, 0, 0) || run_case(15U, 0U, 0.0, 1, 1);
}
