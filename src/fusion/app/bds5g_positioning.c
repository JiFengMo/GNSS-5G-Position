#include "bds5g/fusion.h"
#include "bds5g/io.h"

#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void usage(const char *program)
{
  fprintf(stderr,
          "Usage: %s --observations FILE --initial-x M --initial-y M "
          "--initial-z M [--synchronized-nr | --nr-bias-prior-m M --nr-bias-sigma-m M] "
          "[--huber-sigma K] [--output FILE]\n",
          program);
}

static int parse_number(const char *argument, double *result)
{
  char *end = NULL;
  errno = 0;
  const double value = strtod(argument, &end);
  if (end == argument || *end || errno == ERANGE || !isfinite(value)) return 0;
  *result = value;
  return 1;
}

int main(int argc, char **argv)
{
  const char *observation_path = NULL;
  const char *output_path = NULL;
  bds5g_vec3_t initial = {0.0, 0.0, 0.0};
  bds5g_nr_bias_prior_t prior = {0.0, 0.0};
  bds5g_wls_options_t options = bds5g_wls_default_options();
  bds5g_observation_t observations[BDS5G_MAX_OBSERVATIONS];
  bds5g_solution_t solution;
  size_t observation_count = 0U;
  int have_x = 0;
  int have_y = 0;
  int have_z = 0;
  int have_mean = 0;
  int have_sigma = 0;
  int synchronized_nr = 0;

  for (int i = 1; i < argc; ++i) {
    if (strcmp(argv[i], "--observations") == 0 && i + 1 < argc) {
      observation_path = argv[++i];
    } else if (strcmp(argv[i], "--initial-x") == 0 && i + 1 < argc) {
      if (!parse_number(argv[++i], &initial.x)) goto invalid_args;
      have_x = 1;
    } else if (strcmp(argv[i], "--initial-y") == 0 && i + 1 < argc) {
      if (!parse_number(argv[++i], &initial.y)) goto invalid_args;
      have_y = 1;
    } else if (strcmp(argv[i], "--initial-z") == 0 && i + 1 < argc) {
      if (!parse_number(argv[++i], &initial.z)) goto invalid_args;
      have_z = 1;
    } else if (strcmp(argv[i], "--synchronized-nr") == 0) {
      synchronized_nr = 1;
    } else if (strcmp(argv[i], "--nr-bias-prior-m") == 0 && i + 1 < argc) {
      if (!parse_number(argv[++i], &prior.mean_m)) goto invalid_args;
      have_mean = 1;
    } else if (strcmp(argv[i], "--nr-bias-sigma-m") == 0 && i + 1 < argc) {
      if (!parse_number(argv[++i], &prior.sigma_m) || prior.sigma_m <= 0.0) goto invalid_args;
      have_sigma = 1;
    } else if (strcmp(argv[i], "--huber-sigma") == 0 && i + 1 < argc) {
      if (!parse_number(argv[++i], &options.huber_threshold_sigma) ||
          options.huber_threshold_sigma < 0.0) goto invalid_args;
    } else if (strcmp(argv[i], "--output") == 0 && i + 1 < argc) {
      output_path = argv[++i];
    } else {
      goto invalid_args;
    }
  }

  if (!observation_path || !have_x || !have_y || !have_z || have_mean != have_sigma ||
      (synchronized_nr && have_mean)) {
    goto invalid_args;
  }
  if (bds5g_load_observations_csv(observation_path,
                                   observations,
                                   BDS5G_MAX_OBSERVATIONS,
                                   &observation_count) != 0) {
    fprintf(stderr, "failed to load observations: %s\n", observation_path);
    return 3;
  }
  int status = synchronized_nr
      ? bds5g_fusion_solve_synchronized(observations, observation_count, initial, &options, &solution)
      : bds5g_fusion_solve_wls_with_prior(observations, observation_count, initial,
                                           &options, have_mean ? &prior : NULL, &solution);
  if (status != 0) {
    if (status == -4) {
      fprintf(stderr, "mixed timestamp_ns values, expected one pre-aligned epoch\n");
    } else if (status == -5) {
      fprintf(stderr, "expected distinct BDS satellites and one synchronized NR range\n");
    } else {
      fprintf(stderr, "position solve failed (%d), check inputs, geometry and convergence\n", status);
    }
    return 4;
  }

  {
    FILE *stream = output_path ? fopen(output_path, "w") : stdout;
    if (!stream) {
      fprintf(stderr, "failed to open output file: %s\n", output_path);
      return 5;
    }
    fprintf(stream,
            "{\n%s"
            "  \"ecef_m\": [%.6f, %.6f, %.6f],\n"
            "  \"bds_clock_bias_m\": %.6f,\n"
            "  \"nr_clock_bias_m\": %.6f,\n"
            "  \"residual_rms_m\": %.6f,\n"
            "  \"used_observations\": %zu,\n"
            "  \"converged\": true\n"
            "}\n",
            synchronized_nr ? "  \"model\": \"synchronized_nr\",\n" : "",
            solution.receiver_ecef_m.x,
            solution.receiver_ecef_m.y,
            solution.receiver_ecef_m.z,
            solution.bds_clock_bias_m,
            solution.nr_clock_bias_m,
            solution.residual_rms_m,
            solution.used_observations);
    if (stream != stdout) {
      fclose(stream);
    }
  }
  return 0;

invalid_args:
  usage(argv[0]);
  return 2;
}

