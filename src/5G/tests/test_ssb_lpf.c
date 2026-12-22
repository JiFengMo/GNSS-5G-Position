#include "positioning/ssb/nr_ssb_lpf.h"

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(c) do { if (!(c)) { fprintf(stderr, "SSB LPF check failed at %d: %s\n", __LINE__, #c); return 1; } } while (0)

enum { radius = NR_SSB_LPF_RADIUS, taps = 2 * radius + 1 };
_Static_assert(taps == 129, "SSB LPF profile changed");

/* Generate a separate scalar reference from the Kaiser design, with I0
 * evaluated by its power series. No coefficients from the receiver. */
static void reference(double h[taps])
{
  const double pi = acos(-1.0), bw = 2.0 * 4.5 / 15.36;
  double sum = 0.0;
  for (int k = 0; k < taps; ++k) {
    const int m = k - radius;
    const double x = (double)m / radius;
    const double z = 8.6 * 8.6 * (1.0 - x*x) / 4.0;
    double term = 1.0, i0 = 1.0;
    for (int j = 1; j <= 32; ++j) {
      term *= z / (j*j);
      i0 += term;
    }
    h[k] = i0 * (m ? sin(pi*bw*m) / (pi*m) : bw);
    sum += h[k];
  }
  for (int k = 0; k < taps; ++k) h[k] /= sum;
}

static int impulse(const double h[taps])
{
  c16_t x[taps + 2*radius] = {{0}}, y[taps];
  x[2*radius] = (c16_t){30000, -23000};
  CHECK(nr_ssb_lpf(x, taps, y) == 0);
  for (int k = 0; k < taps; ++k) {
    CHECK(y[k].r == nearbyint(30000*h[k]) && y[k].i == nearbyint(-23000*h[k]));
    CHECK(y[k].r == y[taps-1-k].r && y[k].i == y[taps-1-k].i);
    if (k != radius) CHECK(abs(y[k].r) < y[radius].r);
  }
  return 0;
}

static int compare_blocks(const double h[taps])
{
  enum { n = 1031 };
  c16_t x[n + 2*radius], y[n], split[n];
  uint32_t seed = 20261218;
  for (int k = 0; k < n + 2*radius; ++k) {
    seed = seed * UINT32_C(1664525) + UINT32_C(1013904223);
    x[k] = (c16_t){(int)(seed & 16383) - 8192, (int)(seed >> 18) - 8192};
  }
  CHECK(nr_ssb_lpf(x, n, y) == 0);
  for (int j = 0; j < n; ++j) {
    double re = 0.0, im = 0.0;
    for (int k = 0; k < taps; ++k) {
      re += h[k] * x[j+k].r;
      im += h[k] * x[j+k].i;
    }
    CHECK(y[j].r == nearbyint(re) && y[j].i == nearbyint(im));
  }
  /* Each new padded slice starts at its true left halo, even when the
   * block is shorter than the radius. Preserve the final partial block. */
  for (int j = 0; j < n; j += 63)
    CHECK(nr_ssb_lpf(x+j, n-j < 63 ? n-j : 63, split+j) == 0);
  CHECK(memcmp(y, split, sizeof y) == 0);
  return 0;
}

static int tone(double mhz, int pass)
{
  enum { n = 512 };
  c16_t x[n + 2*radius], y[n];
  for (int k = 0; k < n + 2*radius; ++k) {
    const double angle = 2.0 * acos(-1.0) * mhz * (k - radius) / 15.36;
    x[k] = (c16_t){lrint(24000*cos(angle)), lrint(24000*sin(angle))};
  }
  CHECK(nr_ssb_lpf(x, n, y) == 0);
  for (int k = 0; k < n; ++k) {
    CHECK(abs(y[k].r - (pass ? x[k+radius].r : 0)) <= 3);
    CHECK(abs(y[k].i - (pass ? x[k+radius].i : 0)) <= 3);
  }
  return 0;
}

static int boundaries(void)
{
  c16_t x[taps] = {{0}}, y;
  CHECK(nr_ssb_lpf(NULL, 1, &y) == -1);
  CHECK(nr_ssb_lpf(x, 1, NULL) == -1);
  CHECK(nr_ssb_lpf(x, 1, x) == -1);
  CHECK(nr_ssb_lpf(x, 0, &y) == -1);
  CHECK(nr_ssb_lpf(x, SIZE_MAX, &y) == -1);
  CHECK(nr_ssb_lpf(x, 1, &y) == 0 && y.r == 0 && y.i == 0);
  for (int j = 0; j < taps; ++j) x[j] = (c16_t){INT16_MAX, INT16_MIN};
  CHECK(nr_ssb_lpf(x, 1, &y) == 0 && y.r == INT16_MAX && y.i == INT16_MIN);
  /* A polarity reversal at a negative coefficient forces overflow in
   * just one component at a time, even though each input fits in sc16. */
  for (int j = 0; j < taps; ++j) x[j] = (c16_t){32000, 0};
  x[radius+2].r = -32000;
  CHECK(nr_ssb_lpf(x, 1, &y) == -1);
  for (int j = 0; j < taps; ++j) x[j] = (c16_t){0, -32000};
  x[radius-2].i = 32000;
  CHECK(nr_ssb_lpf(x, 1, &y) == -1);
  return 0;
}

int main(void)
{
  double h[taps];
  reference(h);
  CHECK(!boundaries());
  CHECK(!impulse(h));
  CHECK(!compare_blocks(h));
  CHECK(!tone(1.23, 1) && !tone(-3.6, 1) && !tone(3.6, 1));
  CHECK(!tone(5.4, 0) && !tone(-6.63, 0) && !tone(7.08, 0));
  return 0;
}
