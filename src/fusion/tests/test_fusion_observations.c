#include "bds5g/fusion.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

#define CHECK(condition) do { \
  if (!(condition)) { \
    fprintf(stderr, "%s:%d failed: %s\n", __FILE__, __LINE__, #condition); \
    return 1; \
  } \
} while (0)

/* Work in ECEF metres. The relative offsets are deterministic test geometry. */
static const bds5g_vec3_t truth = {1115000.0, -4843000.0, 3987000.0};
static const bds5g_vec3_t initial = {1115002.0, -4843003.0, 3987001.0};

static double distance(bds5g_vec3_t a, bds5g_vec3_t b)
{
  return hypot(hypot(a.x - b.x, a.y - b.y), a.z - b.z);
}

static void make_epoch(bds5g_observation_t *obs)
{
  static const bds5g_vec3_t shifts[] = {
      {20000000.0, 0.0, 0.0}, {0.0, 21000000.0, 0.0}, {0.0, 0.0, 22000000.0},
      {-11000000.0, -13000000.0, -15000000.0}, {9000000.0, -16000000.0, 18000000.0},
      {300.0, 150.0, 20.0}};
  memset(obs, 0, 6U * sizeof(*obs));
  for (size_t i = 0; i < 6; ++i) {
    obs[i].timestamp_ns = 123456789;
    obs[i].source = i == 5 ? BDS5G_SOURCE_NR_SSB : BDS5G_SOURCE_BDS_B1C;
    obs[i].source_id = (int)i;
    obs[i].source_ecef_m = (bds5g_vec3_t){
        truth.x + shifts[i].x, truth.y + shifts[i].y, truth.z + shifts[i].z};
    obs[i].pseudorange_m = distance(obs[i].source_ecef_m, truth) + (i == 5 ? 4.0 : 10.0);
    obs[i].sigma_m = 1.0;
    obs[i].valid = 1;
  }
}

static int check_rejected_rows(void)
{
  bds5g_observation_t obs[6];
  bds5g_solution_t fit;
  const char *cases[] = {"zero sigma", "negative range", "NaN sigma",
                         "infinite range", "NaN coordinate", "unknown source",
                         "invalid flag", "nonfinite source"};
  for (size_t c = 0; c < sizeof(cases) / sizeof(*cases); ++c) {
    make_epoch(obs);
    obs[5].pseudorange_m += 1000.0;
    switch (c) {
      case 0: obs[5].sigma_m = 0.0; break;
      case 1: obs[5].pseudorange_m = -1.0; break;
      case 2: obs[5].sigma_m = NAN; break;
      case 3: obs[5].pseudorange_m = INFINITY; break;
      case 4: obs[5].source_ecef_m.x = NAN; break;
      case 5: obs[5].source = (bds5g_source_t)999; break;
      case 6: obs[5].valid = 0; break;
      case 7: obs[5].source_ecef_m.z = -INFINITY; break;
    }
    int status = bds5g_fusion_solve_wls(obs, 6, initial, NULL, &fit);
    if (status || fit.used_observations != 5 || !(fit.residual_rms_m < 1e-5)) {
      fprintf(stderr, "%s: status=%d observations=%zu rms=%.9g m\n", cases[c], status,
              fit.used_observations, fit.residual_rms_m);
      return 1;
    }
    CHECK(fit.converged && distance(fit.receiver_ecef_m, truth) < 1e-5);
  }
  /* Keep the rows from the last linearization, even if a position step
   * crosses the one-metre exclusion boundary. */
  make_epoch(obs);
  obs[5].source = BDS5G_SOURCE_BDS_B1C;
  obs[5].source_ecef_m = initial;
  bds5g_wls_options_t one = bds5g_wls_default_options();
  one.max_iterations = 1;
  CHECK(bds5g_fusion_solve_wls(obs, 6, initial, &one, &fit) == 1);
  CHECK(fit.used_observations == 5 && !fit.converged && fit.residual_rms_m < 1e-5);
  return 0;
}

static int check_failure_state(void)
{
  bds5g_observation_t obs[6];
  bds5g_solution_t fit;
  bds5g_wls_options_t opts = bds5g_wls_default_options();
  make_epoch(obs);
  CHECK(bds5g_fusion_solve_wls(obs, 6, initial, NULL, &fit) == 0);
  CHECK(fit.converged);
  CHECK(bds5g_fusion_solve_wls(obs, 3, initial, NULL, &fit) != 0);
  CHECK(!fit.converged && fit.used_observations == 0);
  CHECK(bds5g_fusion_solve_wls(obs, 6, (bds5g_vec3_t){NAN,0,0}, NULL, &fit) < 0);
  opts.huber_threshold_sigma = NAN;
  CHECK(bds5g_fusion_solve_wls(obs, 6, initial, &opts, &fit) < 0);
  opts = bds5g_wls_default_options();
  opts.position_tolerance_m = INFINITY;
  CHECK(bds5g_fusion_solve_wls(obs, 6, initial, &opts, &fit) < 0);
  CHECK(!fit.converged);
  return 0;
}

static int check_single_anchor(void)
{
  bds5g_observation_t obs[6];
  bds5g_solution_t solo, mixed;
  bds5g_wls_options_t opts = bds5g_wls_default_options();
  opts.huber_threshold_sigma = 0.0;
  make_epoch(obs);
  obs[1].pseudorange_m += 1.75;
  obs[4].pseudorange_m -= 0.25;
  CHECK(bds5g_fusion_solve_wls(obs, 5, initial, &opts, &solo) == 0);
  for (int i = 0; i < 2; ++i) {
    obs[5].source = i ? BDS5G_SOURCE_NR_PRS : BDS5G_SOURCE_NR_SSB;
    obs[5].pseudorange_m += 42.0;
    CHECK(bds5g_fusion_solve_wls(obs, 6, initial, &opts, &mixed) == 0);
    CHECK(mixed.used_observations == 6 && mixed.converged);
    CHECK(distance(solo.receiver_ecef_m, mixed.receiver_ecef_m) < 1e-5);
    CHECK(fabs(solo.bds_clock_bias_m - mixed.bds_clock_bias_m) < 1e-5);
    CHECK(fabs(obs[5].pseudorange_m - distance(mixed.receiver_ecef_m, obs[5].source_ecef_m)
               - mixed.nr_clock_bias_m) < 1e-5);
  }
  return 0;
}

static int check_epoch_and_clocks(void)
{
  bds5g_observation_t obs[6];
  bds5g_solution_t fit;
  bds5g_wls_options_t opts = bds5g_wls_default_options();
  bds5g_nr_bias_prior_t prior = {4.0, 0.5};
  make_epoch(obs);
  /* With the correct position the first step only changes clock states.
   * Huber weights still have to be recomputed after that step. */
  opts.max_iterations = 1U;
  CHECK(bds5g_fusion_solve_wls(obs, 6, truth, &opts, &fit) == 1);
  CHECK(!fit.converged && fit.used_observations == 6);
  CHECK(bds5g_fusion_solve_wls_with_prior(obs, 6, initial, NULL, &prior, &fit) == 0);
  CHECK(distance(fit.receiver_ecef_m, truth) < 1e-5);
  CHECK(fit.used_observations == 6);
  prior.sigma_m = NAN;
  CHECK(bds5g_fusion_solve_wls_with_prior(obs, 6, truth, NULL, &prior, &fit) < 0);
  CHECK(!fit.converged && fit.used_observations == 0);
  prior.sigma_m = 0.5;
  /* Timestamps are aligned epoch keys, not the original RF event times. */
  ++obs[5].timestamp_ns;
  CHECK(bds5g_fusion_solve_wls(obs, 6, truth, NULL, &fit) == -4);
  CHECK(bds5g_fusion_solve_wls_with_prior(obs, 6, initial, NULL, &prior, &fit) == -4);
  CHECK(!fit.converged && fit.used_observations == 0);
  obs[5].valid = 0;
  CHECK(bds5g_fusion_solve_wls(obs, 6, truth, NULL, &fit) == 0);
  CHECK(fit.used_observations == 5);
  obs[0].timestamp_ns = 0;
  CHECK(bds5g_fusion_solve_wls(obs, 6, truth, NULL, &fit) == -4);
  return 0;
}

int main(void)
{
  int failed = check_rejected_rows();
  failed |= check_failure_state();
  failed |= check_single_anchor();
  failed |= check_epoch_and_clocks();
  if (!failed) puts("fusion observation filtering and single-anchor checks passed");
  return failed;
}
