#ifndef NR_PBCH_PROFILE_H
#define NR_PBCH_PROFILE_H

#include <stdio.h>
#include <stdlib.h>
#include <time.h>

static inline int nr_pbch_profile_enabled(void)
{
  return getenv("NR_PBCH_PROFILE") != NULL;
}

static inline clock_t nr_pbch_profile_start(int enabled)
{
  return enabled ? clock() : (clock_t)-1;
}

static inline void nr_pbch_profile_accumulate(clock_t start, clock_t *total)
{
  if (start != (clock_t)-1) {
    const clock_t end = clock();
    if (end != (clock_t)-1) {
      *total += end - start;
    }
  }
}

static inline void nr_pbch_profile_report(const char *stage, clock_t total, unsigned calls)
{
  printf("pbch_perf: stage=%s cpu_us=%.3f calls=%u\n", stage,
         1.0e6 * (double)total / CLOCKS_PER_SEC, calls);
}

static inline void nr_pbch_profile_end(const char *stage, clock_t start)
{
  if (start != (clock_t)-1) {
    clock_t total = 0;
    nr_pbch_profile_accumulate(start, &total);
    nr_pbch_profile_report(stage, total, 1U);
  }
}

#endif
