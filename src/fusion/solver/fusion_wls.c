#include "bds5g/fusion.h"

#include <math.h>
#include <string.h>

#define WLS_MAX_STATE 5U

static int solve_linear(double matrix[WLS_MAX_STATE][WLS_MAX_STATE],
                        double vector[WLS_MAX_STATE],
                        size_t n,
                        double result[WLS_MAX_STATE])
{
  size_t col;
  for (col = 0U; col < n; ++col) {
    size_t pivot = col;
    size_t row;
    for (row = col + 1U; row < n; ++row) {
      if (fabs(matrix[row][col]) > fabs(matrix[pivot][col])) {
        pivot = row;
      }
    }
    if (fabs(matrix[pivot][col]) < 1.0e-12) {
      return -1;
    }
    if (pivot != col) {
      double temporary;
      size_t k;
      for (k = col; k < n; ++k) {
        temporary = matrix[col][k];
        matrix[col][k] = matrix[pivot][k];
        matrix[pivot][k] = temporary;
      }
      temporary = vector[col];
      vector[col] = vector[pivot];
      vector[pivot] = temporary;
    }
    for (row = col + 1U; row < n; ++row) {
      const double factor = matrix[row][col] / matrix[col][col];
      size_t k;
      for (k = col; k < n; ++k) {
        matrix[row][k] -= factor * matrix[col][k];
      }
      vector[row] -= factor * vector[col];
    }
  }

  for (col = n; col-- > 0U;) {
    double value = vector[col];
    size_t k;
    for (k = col + 1U; k < n; ++k) {
      value -= matrix[col][k] * result[k];
    }
    result[col] = value / matrix[col][col];
  }
  return 0;
}

static int is_nr_source(bds5g_source_t source)
{
  return source == BDS5G_SOURCE_NR_SSB || source == BDS5G_SOURCE_NR_PRS;
}

static int finite_position(bds5g_vec3_t p)
{
  return isfinite(p.x) && isfinite(p.y) && isfinite(p.z);
}

static int usable_observation(const bds5g_observation_t *obs)
{
  return obs->valid &&
         (obs->source == BDS5G_SOURCE_BDS_B1C || is_nr_source(obs->source)) &&
         finite_position(obs->source_ecef_m) &&
         isfinite(obs->sigma_m) && obs->sigma_m > 0.0 &&
         isfinite(obs->pseudorange_m) && obs->pseudorange_m > 0.0;
}

static double geometric_distance(const double position[3], bds5g_vec3_t source)
{
  return hypot(hypot(position[0] - source.x, position[1] - source.y),
               position[2] - source.z);
}

/* A line of sight too close to the linearization point was excluded from the
 * normal equations. Keep that exact selection for the post-fit diagnostics. */
static int in_fit(const bds5g_observation_t *obs, const double position[3], double *range)
{
  if (!usable_observation(obs)) return 0;
  *range = geometric_distance(position, obs->source_ecef_m);
  return isfinite(*range) && *range >= 1.0;
}

bds5g_wls_options_t bds5g_wls_default_options(void)
{
  bds5g_wls_options_t options;
  options.max_iterations = 15U;
  options.position_tolerance_m = 1.0e-3;
  options.huber_threshold_sigma = 3.0;
  return options;
}

int bds5g_fusion_solve_wls(const bds5g_observation_t *observations,
                           size_t observation_count,
                           bds5g_vec3_t initial_ecef_m,
                           const bds5g_wls_options_t *options,
                           bds5g_solution_t *solution)
{
  return bds5g_fusion_solve_wls_with_prior(observations, observation_count,
                                           initial_ecef_m, options, NULL, solution);
}

static int solve_epoch(const bds5g_observation_t *observations,
                       size_t observation_count, bds5g_vec3_t initial_ecef_m,
                       const bds5g_wls_options_t *options,
                       const bds5g_nr_bias_prior_t *nr_prior,
                       int synchronized_nr, bds5g_solution_t *solution)
{
  bds5g_wls_options_t local_options;
  double state[WLS_MAX_STATE] = {0.0, 0.0, 0.0, 0.0, 0.0};
  double linearization[3];
  double prior_weight = 0.0;
  uint64_t epoch_ns = 0U;
  size_t valid_count = 0U;
  int has_bds = 0;
  int has_nr = 0;
  size_t state_count;
  size_t minimum_rows;
  unsigned iteration;

  if (!solution) {
    return -1;
  }
  memset(solution, 0, sizeof(*solution));
  if (!observations || !finite_position(initial_ecef_m)) {
    return -1;
  }
  local_options = options ? *options : bds5g_wls_default_options();
  if (local_options.max_iterations == 0U ||
      !isfinite(local_options.position_tolerance_m) || local_options.position_tolerance_m <= 0.0 ||
      !isfinite(local_options.huber_threshold_sigma)) {
    return -1;
  }

  for (size_t i = 0U; i < observation_count; ++i) {
    if (!usable_observation(&observations[i])) {
      continue;
    }
    if (valid_count == 0U) epoch_ns = observations[i].timestamp_ns;
    if (observations[i].timestamp_ns != epoch_ns) return -4;
    ++valid_count;
    if (is_nr_source(observations[i].source)) {
      if (synchronized_nr && has_nr) return -5;
      has_nr = 1;
    } else {
      if (synchronized_nr) {
        for (size_t j = 0; j < i; ++j) {
          if (observations[j].source == BDS5G_SOURCE_BDS_B1C &&
              observations[j].source_id == observations[i].source_id &&
              usable_observation(&observations[j])) return -5;
        }
      }
      has_bds = 1;
    }
  }
  if (synchronized_nr && (!has_bds || !has_nr || nr_prior)) return -1;
  state_count = (has_bds && has_nr && !synchronized_nr) ? 5U : 4U;
  if (nr_prior) {
    if (!has_bds || !has_nr || !isfinite(nr_prior->mean_m) ||
        !isfinite(nr_prior->sigma_m) || nr_prior->sigma_m <= 0.0) {
      return -1;
    }
    const double inverse_sigma = 1.0 / nr_prior->sigma_m;
    prior_weight = inverse_sigma * inverse_sigma;
    if (!isfinite(prior_weight) || prior_weight <= 0.0) return -1;
    state[4] = nr_prior->mean_m;
  }
  minimum_rows = state_count - (nr_prior ? 1U : 0U);
  if (valid_count < minimum_rows) {
    return -2;
  }

  state[0] = initial_ecef_m.x;
  state[1] = initial_ecef_m.y;
  state[2] = initial_ecef_m.z;

  for (iteration = 0U; iteration < local_options.max_iterations; ++iteration) {
    double normal[WLS_MAX_STATE][WLS_MAX_STATE] = {{0.0}};
    double rhs[WLS_MAX_STATE] = {0.0};
    double delta[WLS_MAX_STATE] = {0.0};
    size_t used = 0U;
    int used_nr = 0;
    memcpy(linearization, state, sizeof(linearization));

    for (size_t i = 0U; i < observation_count; ++i) {
      double design[WLS_MAX_STATE] = {0.0};
      double geometric_range;
      double predicted;
      double residual;
      double normalized;
      double robust = 1.0;
      double weight;
      size_t bias_index = 3U;

      if (!in_fit(&observations[i], linearization, &geometric_range)) {
        continue;
      }
      if (is_nr_source(observations[i].source)) {
        used_nr = 1;
        /* In synchronized mode state[4] stays zero outside the 4x4 solve. */
        if (state_count == 5U || synchronized_nr) bias_index = 4U;
      }
      predicted = geometric_range + state[bias_index];
      residual = observations[i].pseudorange_m - predicted;
      normalized = fabs(residual) / observations[i].sigma_m;
      if (local_options.huber_threshold_sigma > 0.0 &&
          normalized > local_options.huber_threshold_sigma) {
        robust = local_options.huber_threshold_sigma / normalized;
      }
      weight = (robust / observations[i].sigma_m) / observations[i].sigma_m;
      if (!isfinite(weight) || weight <= 0.0 || !isfinite(residual)) return -3;
      design[0] = (state[0] - observations[i].source_ecef_m.x) / geometric_range;
      design[1] = (state[1] - observations[i].source_ecef_m.y) / geometric_range;
      design[2] = (state[2] - observations[i].source_ecef_m.z) / geometric_range;
      if (bias_index < state_count) design[bias_index] = 1.0;

      for (size_t row = 0U; row < state_count; ++row) {
        rhs[row] += weight * design[row] * residual;
        for (size_t col = 0U; col < state_count; ++col) {
          normal[row][col] += weight * design[row] * design[col];
        }
      }
      ++used;
    }

    if (used < minimum_rows || (synchronized_nr && !used_nr)) return -3;
    if (nr_prior) {
      /* The prior constrains one common state, exactly once per epoch. A
       * measurement skipped at this iterate cannot supply the NR geometry. */
      if (normal[4][4] <= 0.0 || normal[3][3] <= 0.0) return -3;
      normal[4][4] += prior_weight;
      rhs[4] += prior_weight * (nr_prior->mean_m - state[4]);
    }
    if (solve_linear(normal, rhs, state_count, delta) != 0) {
      return -3;
    }
    for (size_t i = 0U; i < state_count; ++i) {
      state[i] += delta[i];
      if (!isfinite(state[i])) return -3;
    }
    /* A clock-only step also changes the next iteration's robust weights. */
    const double tolerance = local_options.position_tolerance_m;
    if (hypot(hypot(delta[0], delta[1]), delta[2]) < tolerance &&
        fabs(delta[3]) < tolerance &&
        (state_count < 5U || fabs(delta[4]) < tolerance)) {
      solution->converged = 1U;
      break;
    }
  }

  {
    double residual_norm = 0.0;
    size_t residual_count = 0U;
    for (size_t i = 0U; i < observation_count; ++i) {
      size_t bias_index = 3U;
      double range;
      double residual;
      if (!in_fit(&observations[i], linearization, &range)) {
        continue;
      }
      if ((state_count == 5U || synchronized_nr) && is_nr_source(observations[i].source)) {
        bias_index = 4U;
      }
      range = geometric_distance(state, observations[i].source_ecef_m);
      residual = observations[i].pseudorange_m - (range + state[bias_index]);
      residual_norm = hypot(residual_norm, residual);
      if (!isfinite(residual_norm)) {
        solution->converged = 0U;
        return -3;
      }
      ++residual_count;
    }
    solution->receiver_ecef_m.x = state[0];
    solution->receiver_ecef_m.y = state[1];
    solution->receiver_ecef_m.z = state[2];
    solution->bds_clock_bias_m = state[3];
    solution->nr_clock_bias_m = (state_count == 5U || synchronized_nr) ? state[4] : state[3];
    solution->residual_rms_m = residual_norm / sqrt((double)residual_count);
    solution->used_observations = residual_count;
  }
  return solution->converged ? 0 : 1;
}

int bds5g_fusion_solve_wls_with_prior(const bds5g_observation_t *observations,
                                      size_t observation_count,
                                      bds5g_vec3_t initial_ecef_m,
                                      const bds5g_wls_options_t *options,
                                      const bds5g_nr_bias_prior_t *nr_prior,
                                      bds5g_solution_t *solution)
{
  return solve_epoch(observations, observation_count, initial_ecef_m, options, nr_prior, 0, solution);
}

int bds5g_fusion_solve_synchronized(const bds5g_observation_t *observations,
                                    size_t observation_count,
                                    bds5g_vec3_t initial_ecef_m,
                                    const bds5g_wls_options_t *options,
                                    bds5g_solution_t *solution)
{
  return solve_epoch(observations, observation_count, initial_ecef_m, options, NULL, 1, solution);
}

