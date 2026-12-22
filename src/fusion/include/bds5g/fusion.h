#pragma once

#include "bds5g/types.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
  unsigned max_iterations;
  double position_tolerance_m;
  double huber_threshold_sigma;
} bds5g_wls_options_t;

/* Independent information on the remaining common NR range bias in this
 * epoch. Both fields are in metres, and sigma_m must be strictly positive. */
typedef struct {
  double mean_m;
  double sigma_m;
} bds5g_nr_bias_prior_t;

bds5g_wls_options_t bds5g_wls_default_options(void);

/* All solve functions take one pre-aligned epoch. Returns 0 on success,
 * 1 on iteration limit, -1 for invalid arguments, -2 for too few inputs,
 * -3 for bad geometry/numerics, -4 for conflicting epoch timestamps or
 * -5 for duplicate measurements in synchronized mode. */
int bds5g_fusion_solve_wls(const bds5g_observation_t *observations,
                           size_t observation_count,
                           bds5g_vec3_t initial_ecef_m,
                           const bds5g_wls_options_t *options,
                           bds5g_solution_t *solution);

/* One independently calibrated, time-aligned NR range and distinct BDS
 * satellites. NR has no clock column. The caller supplies total uncertainty,
 * including calibration, and is responsible for checking the time reference.
 * No automatic fallback to a BDS-only fix. */
int bds5g_fusion_solve_synchronized(const bds5g_observation_t *observations,
                                    size_t observation_count,
                                    bds5g_vec3_t initial_ecef_m,
                                    const bds5g_wls_options_t *options,
                                    bds5g_solution_t *solution);

/* A non-NULL prior requires mixed BDS/NR observations. NULL gives the
 * unconstrained model used by bds5g_fusion_solve_wls. */
int bds5g_fusion_solve_wls_with_prior(const bds5g_observation_t *observations,
                                      size_t observation_count,
                                      bds5g_vec3_t initial_ecef_m,
                                      const bds5g_wls_options_t *options,
                                      const bds5g_nr_bias_prior_t *nr_prior,
                                      bds5g_solution_t *solution);

#ifdef __cplusplus
}
#endif

