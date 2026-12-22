#ifndef NR_SSB_FFT_H
#define NR_SSB_FFT_H

#include <stdint.h>

#define NR_SSB_MAX_NFFT 4096U

typedef struct {
  double r;
  double i;
} nr_ssb_fft_sample_t;

/* Unnormalised forward transform. nfft must be a power of two. */
void nr_ssb_fft_forward(nr_ssb_fft_sample_t *samples, uint32_t nfft);

#endif
