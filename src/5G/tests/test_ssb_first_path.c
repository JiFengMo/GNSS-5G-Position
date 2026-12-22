#include "nr_pos_api.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

#define CHECK(c) do { if (!(c)) { fprintf(stderr, "First path check failed at %d: %s\n", __LINE__, #c); return 1; } } while (0)

enum { count = NR_SSB_RE_ROWS * NR_SSB_RE_COLS };

/* Generate the physical phase ramp directly in Hz and seconds, including
 * independent symbol phases. No search positions are supplied to the fit. */
static int model(unsigned scs, double rate, double t1, double t2, double ratio,
                 double phase, int pilots, int expect_pair)
{
  nr_v0_set_ssb_scs_khz(scs);
  cf32_t ls[count];
  uint8_t valid[count];
  for (int i = 0; i < count; ++i) {
    const int sym = i/240, k = i%240 - 120;
    valid[i] = ((sym == 0 || sym == 2) && k >= -64 && k <= 62) ||
               (sym && (sym != 2 || k < -72 || k >= 72) && (!pilots || k % 4 == 0));
    const double w = -2.0*M_PI*k*scs*1000.0;
    const double rotation = 0.78 + 1.1*sym*sym;
    const double a = rotation + w*t1;
    const double b = rotation + w*t2 + phase;
    ls[i] = valid[i] ? (cf32_t){(float)(cos(a)+ratio*cos(b)), (float)(sin(a)+ratio*sin(b))}
                     : (cf32_t){NAN,NAN};
  }
  nr_chest_t h = {.h_ls=ls, .valid_re=valid, .n_re=count};
  nr_cir_t profile;
  int peak;
  double frac, main_samp;
  CHECK(!nr_ssb_delay_profile(&h, &profile));
  CHECK(!nr_toa_find_integer_peak(&profile, &peak));
  CHECK(!nr_toa_refine_fractional(&profile, peak, &frac));
  CHECK(!nr_toa_cir_delay_samples(&profile, peak, frac, rate, &main_samp));
  nr_ssb_path_fit_t fit;
  CHECK(!nr_ssb_first_path(&h, rate, main_samp, &fit));
  CHECK(fit.main_samp == main_samp && fit.re_count == (pilots ? 398 : 830));
  CHECK(fit.used == expect_pair);
  if (expect_pair) {
    CHECK(fit.first_samp < fit.late_samp && !strcmp(fit.reason, "two_path"));
    CHECK(fabs(fit.first_samp/rate - t1) < 0.5e-9);
    CHECK(fabs(fit.late_samp/rate - t2) < 0.5e-9);
    CHECK(fabs(fit.amplitude_ratio - fmin(ratio,1.0/ratio)) < .01);
    CHECK(fit.coherence > .99);
  } else {
    CHECK(fit.first_samp == main_samp);
  }
  return 0;
}

int main(void)
{
  for (unsigned scs = 15; scs <= 30; scs += 15) {
    const double unit = 1.0 / (240.0 * scs * 1000);
    for (int pilots = 0; pilots < 2; ++pilots) {
      const double rate = pilots ? 30720000 : 15360000;
      CHECK(!model(scs,rate,.23*unit,2*unit,0.0,.0,pilots,0));
      CHECK(!model(scs,rate,-.06*unit,.76*unit,.35,.6,pilots,1));
      CHECK(!model(scs,rate,-2.4*unit,.12*unit,1.65,2.1,pilots,1));
      CHECK(!model(scs,rate,.34*unit,3.11*unit,.5,-1.3,pilots,1));
      CHECK(!model(scs,rate,-.13*unit,.09*unit,.4,.55,pilots,0));
      CHECK(!model(scs,rate,-2*unit,.30*unit,.05,.7,pilots,0));
    }
  }
  nr_ssb_path_fit_t fit;
  cf32_t ls[count] = {{0}};
  uint8_t valid[count] = {0};
  nr_chest_t h = {.h_ls=ls, .valid_re=valid, .n_re=count};
  CHECK(nr_ssb_first_path(&h, 15360000, 0., &fit) < 0);
  valid[0] = 1;
  ls[0].r = 1;
  CHECK(!nr_ssb_first_path(&h, 15360000, -.125, &fit));
  CHECK(!fit.used && fit.first_samp == -.125 && !strcmp(fit.reason,"sparse"));
  ls[0].r = NAN;
  CHECK(nr_ssb_first_path(&h, 15360000, 0., &fit) < 0);
  CHECK(nr_ssb_first_path(&h, 15360000, NAN, &fit) < 0);
  CHECK(nr_ssb_first_path(&h, 0, 0., &fit) < 0);
  CHECK(nr_ssb_first_path(&h, 15360000, 0., NULL) < 0);
  return 0;
}
