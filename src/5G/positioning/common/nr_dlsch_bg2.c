#include "nr_dl_phy_internal.h"
#include "nr_ldpc_bg2_table.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

enum { bg2_cols = 52, bg2_rows = 42, bg2_edges_count = 197, bg2_max_degree = 10,
       bg2_max_z = 384, max_erasures = 4096, word_bits = 64,
       max_words = max_erasures / word_bits + 1 };

static uint16_t lifting_size(uint16_t b, unsigned *set_index)
{
  static const uint8_t first_z[] = {2, 3, 5, 7, 9, 11, 13, 15};
  const unsigned kb = b > 640U ? 10U : b > 560U ? 9U : b > 192U ? 8U : 6U;
  unsigned best = 385U;
  for (unsigned set = 0; set < sizeof(first_z); ++set) {
    for (unsigned z = first_z[set]; z < best; z *= 2U) {
      if (kb * z >= b) {
        best = z;
        *set_index = set;
        break;
      }
    }
  }
  return (uint16_t)best;
}

static void recover_rate(const float *llr, uint32_t count, unsigned rv,
                         unsigned z, unsigned b, float *belief)
{
  static const uint8_t rv_offset[] = {0, 13, 25, 43};
  const unsigned systematic = 10U * z;
  const unsigned codeword = bg2_cols * z;
  unsigned pos = (2U + rv_offset[rv]) * z;
  const uint32_t half = count / 2U;

  /* Skip filler in the circular buffer. Columns 0 and 1 are punctured. */
  for (uint32_t i = 0; i < count; ++i) {
    if (pos >= b && pos < systematic) {
      pos = systematic;
    }
    const float soft = llr[2U * (i % half) + i / half];
    belief[pos++] += fmaxf(-32.0f, fminf(32.0f, soft));
    if (pos == codeword) {
      pos = 2U * z;
    }
  }
  for (unsigned i = b; i < systematic; ++i) {
    belief[i] = 128.0f;
  }
}

static void update_row(float *belief, float *messages, unsigned z,
                       unsigned set_index, unsigned row)
{
  const unsigned first = bg2_row_start[row];
  const unsigned degree = bg2_row_start[row + 1U] - first;
  unsigned shift[bg2_max_degree];
  for (unsigned e = 0; e < degree; ++e) {
    shift[e] = bg2_edges[first + e].shift[set_index] % z;
  }

  for (unsigned i = 0; i < z; ++i) {
    unsigned pos[bg2_max_degree];
    float extrinsic[bg2_max_degree];
    float min1 = INFINITY, min2 = INFINITY;
    unsigned min_edge = 0;
    unsigned parity = 0;
    for (unsigned e = 0; e < degree; ++e) {
      pos[e] = bg2_edges[first + e].col * z + (i + shift[e]) % z;
      const float q = belief[pos[e]] - messages[(first + e) * z + i];
      extrinsic[e] = q;
      const float mag = fabsf(q);
      parity ^= q < 0.0f;
      if (mag < min1) {
        min2 = min1;
        min1 = mag;
        min_edge = e;
      } else if (mag < min2) {
        min2 = mag;
      }
    }
    for (unsigned e = 0; e < degree; ++e) {
      const float mag = 0.75f * (e == min_edge ? min2 : min1);
      const float msg = (parity ^ (extrinsic[e] < 0.0f)) ? -mag : mag;
      messages[(first + e) * z + i] = msg;
      belief[pos[e]] = extrinsic[e] + msg;
    }
  }
}

static int codeword_parity_ok(const float *belief, unsigned z, unsigned set_index)
{
  for (unsigned row = 0; row < bg2_rows; ++row) {
    const unsigned first = bg2_row_start[row];
    const unsigned end = bg2_row_start[row + 1U];
    unsigned shift[bg2_max_degree];
    for (unsigned e = first; e < end; ++e) {
      shift[e - first] = bg2_edges[e].shift[set_index] % z;
    }
    for (unsigned i = 0; i < z; ++i) {
      unsigned parity = 0U;
      for (unsigned e = first; e < end; ++e) {
        const unsigned bit = bg2_edges[e].col * z + (i + shift[e - first]) % z;
        parity ^= belief[bit] < 0.0f;
      }
      if (parity) {
        return 0;
      }
    }
  }
  return 1;
}

static int crc16_ok(const float *belief, unsigned b)
{
  uint16_t crc = 0;
  unsigned has_data = 0;
  for (unsigned i = 0; i < b; ++i) {
    const unsigned bit = belief[i] < 0.0f;
    has_data |= bit;
    const unsigned feedback = (crc >> 15U) ^ bit;
    crc = (uint16_t)(crc << 1U);
    if (feedback) {
      crc ^= 0x1021U;
    }
  }
  /* BCCH-DL-SCH SIB1 cannot have an all-zero transport block. */
  return has_data && crc == 0U;
}

/* Insert one augmented GF(2) equation. Rows are indexed by their first
 * coefficient. The final column stores the right-hand side. */
static int insert_check(uint64_t *basis, uint64_t *row, unsigned cols, unsigned words)
{
  for (unsigned w = 0; w < words; ++w) {
    while (row[w]) {
      unsigned bit = 0U;
      uint64_t low = row[w];
      while ((low & 1U) == 0U) {
        low >>= 1U;
        ++bit;
      }
      const unsigned col = w * word_bits + bit;
      if (col == cols) {
        return -1; /* 0 = 1: received hard decisions are inconsistent. */
      }
      uint64_t *pivot = basis + (size_t)col * words;
      if (pivot[w] == 0U) {
        memcpy(pivot + w, row + w, (words - w) * sizeof(*row));
        return 1;
      }
      for (unsigned k = w; k < words; ++k) {
        row[k] ^= pivot[k];
      }
    }
  }
  return 0;
}

static void solve_full_rank(const uint64_t *basis, unsigned cols, unsigned words,
                            uint64_t *solution)
{
  solution[cols / word_bits] = UINT64_C(1) << (cols % word_bits);
  for (unsigned remaining = cols; remaining > 0U; --remaining) {
    const unsigned col = remaining - 1U;
    const unsigned w = col / word_bits;
    const uint64_t *row = basis + (size_t)col * words;
    uint64_t dot = 0U;
    for (unsigned k = w; k < words; ++k) {
      dot ^= row[k] & solution[k];
    }
    dot ^= dot >> 32U;
    dot ^= dot >> 16U;
    dot ^= dot >> 8U;
    dot ^= dot >> 4U;
    const uint64_t parity = (UINT64_C(0x6996) >> (dot & 15U)) & 1U;
    solution[w] |= parity << (col % word_bits);
  }
}

/* Min-sum can stall when every adjacent check has multiple erased bits.
 * Solve that erasure pattern with the channel hard decisions held fixed.
 * Limit the dense solve and require consistency and a unique codeword. */
static int recover_erasures(float *channel, unsigned z, unsigned set_index)
{
  uint16_t columns[bg2_cols * bg2_max_z];
  unsigned cols = 0U;
  for (unsigned bit = 0; bit < bg2_cols * z; ++bit) {
    columns[bit] = channel[bit] == 0.0f ? (uint16_t)cols++ : UINT16_MAX;
  }
  if (cols == 0U || cols > max_erasures || cols > bg2_rows * z) {
    return 0;
  }
  const unsigned words = cols / word_bits + 1U;
  uint64_t *basis = calloc((size_t)cols * words, sizeof(*basis));
  if (!basis) {
    return 0;
  }

  unsigned rank = 0U;
  for (unsigned row = 0; row < bg2_rows; ++row) {
    const unsigned first = bg2_row_start[row];
    const unsigned degree = bg2_row_start[row + 1U] - first;
    unsigned shift[bg2_max_degree];
    for (unsigned e = 0; e < degree; ++e) {
      shift[e] = bg2_edges[first + e].shift[set_index] % z;
    }
    for (unsigned j = 0; j < z; ++j) {
      uint64_t check[max_words] = {0};
      unsigned rhs = 0U;
      for (unsigned e = 0; e < degree; ++e) {
        const unsigned bit = bg2_edges[first + e].col * z + (j + shift[e]) % z;
        const unsigned col = columns[bit];
        if (col != UINT16_MAX) {
          check[col / word_bits] ^= UINT64_C(1) << (col % word_bits);
        } else {
          rhs ^= channel[bit] < 0.0f;
        }
      }
      check[cols / word_bits] |= (uint64_t)rhs << (cols % word_bits);
      const int inserted = insert_check(basis, check, cols, words);
      if (inserted < 0) {
        free(basis);
        return 0;
      }
      rank += (unsigned)inserted;
    }
  }

  if (rank == cols) {
    uint64_t solution[max_words] = {0};
    solve_full_rank(basis, cols, words, solution);
    for (unsigned bit = 0; bit < bg2_cols * z; ++bit) {
      const unsigned col = columns[bit];
      if (col != UINT16_MAX) {
        channel[bit] = (solution[col / word_bits] >> (col % word_bits)) & 1U ? -1.0f : 1.0f;
      }
    }
  }
  free(basis);
  return rank == cols;
}

int nr_dlsch_decode_bg2_qpsk(const float *llr, uint32_t count, uint8_t rv,
                            uint16_t tb_bits, nr_sib1_tb_t *tb)
{
  unsigned set_index = 0;
  const unsigned b = tb_bits + 16U;
  const unsigned z = lifting_size((uint16_t)b, &set_index);
  if (!llr || !tb || count == 0U || count % 2U || rv > 3U ||
      tb_bits < 24U || tb_bits > NR_SIB1_MAX_TB_BYTES * 8U || tb_bits % 8U || z > bg2_max_z) {
    return NR_SIB1_UNSUPPORTED;
  }

  tb->gf2_attempted = tb->gf2_recovered = 0U;
  float *belief = calloc((bg2_cols + bg2_edges_count) * z, sizeof(*belief));
  if (!belief) {
    return NR_SIB1_RX_ERROR;
  }
  float *messages = belief + bg2_cols * z;
  int result = NR_SIB1_CRC_FAIL;

  recover_rate(llr, count, rv, z, b, belief);
  for (unsigned i = 0; i < 24U; ++i) {
    for (unsigned row = 0; row < bg2_rows; ++row) {
      update_row(belief, messages, z, set_index, row);
    }
    tb->iterations = (uint8_t)(i + 1U);
    if (codeword_parity_ok(belief, z, set_index) && crc16_ok(belief, b)) {
      result = NR_SIB1_TB_OK;
      break;
    }
  }
  if (result != NR_SIB1_TB_OK) {
    /* Rebuild channel evidence so the fallback never pins a min-sum guess. */
    tb->gf2_attempted = 1U;
    memset(belief, 0, bg2_cols * z * sizeof(*belief));
    recover_rate(llr, count, rv, z, b, belief);
    if (recover_erasures(belief, z, set_index) && codeword_parity_ok(belief, z, set_index) &&
        crc16_ok(belief, b)) {
      tb->gf2_recovered = 1U;
      result = NR_SIB1_TB_OK;
    }
  }
  if (result == NR_SIB1_TB_OK) {
    tb->num_bytes = tb_bits / 8U;
    memset(tb->bytes, 0, tb->num_bytes);
    for (unsigned bit = 0; bit < tb_bits; ++bit) {
      tb->bytes[bit / 8U] |= (uint8_t)((belief[bit] < 0.0f) << (7U - bit % 8U));
    }
  }
  free(belief);
  return result;
}
