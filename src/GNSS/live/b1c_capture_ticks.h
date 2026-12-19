#pragma once
#include <math.h>
#include <stdint.h>

/* Start zero-initialized for each finite recording. Keep the UHD seconds
 * split so that even a large time origin cannot erase subsecond offsets. */
typedef struct {
  int initialized;
  int64_t full;
  double frac;
  uint64_t tick;
} b1_capture_origin_t;

static inline int b1_capture_tick(b1_capture_origin_t* origin,double fs,
                                  int64_t full,double frac,uint64_t* tick)
{
  if(!isfinite(fs)||fs<=0||full<0||!isfinite(frac)||frac<0||frac>=1)return -1;
  if(!origin->initialized){
    const long double first=roundl((long double)full*fs+(long double)frac*fs);
    if(!isfinite(first)||first>=ldexpl(1.L,64))return -1;
    origin->full=full;origin->frac=frac;origin->tick=(uint64_t)first;
    origin->initialized=1;
  }
  /* At 8:1 decimation the first timestamp can lie half a sample from the
   * device-time origin. Rounding each absolute timestamp independently would
   * then turn floating-point error into false one-sample gaps. Round only
   * the elapsed samples. The caller still compares integer ticks exactly. */
  const long double elapsed=((long double)full-origin->full)+((long double)frac-origin->frac);
  const long double offset=roundl(elapsed*fs);
  if(!isfinite(offset)||offset<0||offset>=ldexpl(1.L,64))return -1;
  const uint64_t delta=(uint64_t)offset;
  if(delta>UINT64_MAX-origin->tick)return -1;
  *tick=origin->tick+delta;
  return 0;
}
