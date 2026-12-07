#ifndef NR_REPLAY_PROFILE_H
#define NR_REPLAY_PROFILE_H

#include "nr_pos_types.h"

#include <stdio.h>
#include <stdlib.h>
#include <time.h>

static inline clock_t replay_profile_start(void)
{
  return getenv("NR_REPLAY_PROFILE") ? clock() : (clock_t)-1;
}

static inline void replay_profile_end(const char *stage, clock_t start, const nr_sib1_tb_t *tb)
{
  if (start == (clock_t)-1) {
    return;
  }
  const clock_t end = clock();
  if (end == (clock_t)-1) {
    return;
  }
  printf("replay_perf: stage=%s cpu_us=%.3f iterations=%u gf2_attempted=%u gf2_recovered=%u\n",
         stage, 1.0e6 * ((double)end - (double)start) / CLOCKS_PER_SEC,
         tb ? (unsigned)tb->iterations : 0U, tb ? (unsigned)tb->gf2_attempted : 0U,
         tb ? (unsigned)tb->gf2_recovered : 0U);
}

#endif
