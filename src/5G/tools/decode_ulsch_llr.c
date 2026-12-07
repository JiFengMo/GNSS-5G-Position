#include "positioning/common/nr_dl_phy_internal.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>

/* Numeric input from the offline Msg3 receiver: TBS, E, then E descrambled LLRs. */
int main(void)
{
  unsigned tbs, count;
  if (scanf("%u %u", &tbs, &count) != 2 || tbs < 24U || tbs > 3824U || tbs % 8U ||
      !count || count % 2U || count > 2U * 14U * 12U * 275U) {
    fputs("UL-SCH: invalid TBS or LLR count\n", stderr);
    return 1;
  }
  float *llr = malloc(count * sizeof(*llr));
  if (!llr) {
    return 1;
  }
  for (unsigned i = 0; i < count; ++i) {
    if (scanf("%f", &llr[i]) != 1 || !isfinite(llr[i])) {
      free(llr);
      fputs("UL-SCH: missing or invalid LLR\n", stderr);
      return 1;
    }
  }
  nr_sib1_tb_t tb = {0};
  const int rc = nr_dlsch_decode_bg2_qpsk(llr, count, 0U, (uint16_t)tbs, &tb);
  free(llr);
  if (rc != NR_SIB1_TB_OK) {
    return rc == NR_SIB1_CRC_FAIL ? 2 : 1;
  }
  for (uint16_t i = 0; i < tb.num_bytes; ++i) {
    printf("%02x", (unsigned)tb.bytes[i]);
  }
  putchar('\n');
  return 0;
}
