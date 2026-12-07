#pragma once

#include "nr_pos_api.h"

#include <stdio.h>

typedef struct {
  FILE *file;
  uint64_t samples;
  uint64_t origin; /* Replay timing origin, independent of the hardware clock. */
  uint32_t read_samples;
  uint32_t ssb_period_ms;
  int nr_band;
  int legacy_prefix;
  int seed_pci;
  int seed_offset;
  float seed_cfo;
  float seed_metric;
  nr_iq_block_t block;
} replay_input_t;

int replay_open(replay_input_t *input, const char *path, double fs_override,
                uint32_t read_samples);
int replay_read(replay_input_t *input, uint64_t offset, uint32_t samples, c16_t *buffer);
