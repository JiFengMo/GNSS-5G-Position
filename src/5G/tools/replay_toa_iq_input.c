#define _FILE_OFFSET_BITS 64
#include "replay_toa_iq_input.h"

#include <errno.h>
#include <inttypes.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

#if defined(_WIN32)
#define seek_iq _fseeki64
#define tell_iq _ftelli64
#else
#define seek_iq fseeko
#define tell_iq ftello
#endif

static int read_uint(const char **cursor, uint64_t *value, char delimiter)
{
  const char *start = *cursor;
  if (*start < '0' || *start > '9') {
    return -1;
  }
  char *end;
  errno = 0;
  *value = (uint64_t)strtoull(start, &end, 10);
  if (errno || *end != delimiter) {
    return -1;
  }
  *cursor = delimiter ? end + 1 : end;
  return 0;
}

static int check_index(FILE *index, uint64_t samples, uint64_t hardware_start,
                       int have_hardware_start, uint64_t *first_tick)
{
  char line[512];
  uint64_t written = 0U, next_tick = hardware_start, row = 0U;
  if (!fgets(line, sizeof(line), index)) {
    return -1;
  }
  line[strcspn(line, "\r\n")] = '\0';
  if (strcmp(line, "block,file_offset_bytes,samples,hardware_sample,time_full_s,time_frac_s")) {
    return -1;
  }
  while (fgets(line, sizeof(line), index)) {
    const char *cursor = line;
    uint64_t block, byte_offset, count, tick;
    if (read_uint(&cursor, &block, ',') || read_uint(&cursor, &byte_offset, ',') ||
        read_uint(&cursor, &count, ',') || read_uint(&cursor, &tick, ',') ||
        block != row || byte_offset != written * 4U || count == 0U ||
        count > samples - written || count > UINT64_MAX - tick) {
      return -1;
    }
    if ((row || have_hardware_start) && tick != next_tick) {
      fprintf(stderr, "replay_iq: status=sample_gap file_sample=%" PRIu64
                      " expected_tick=%" PRIu64 " actual_tick=%" PRIu64 "\n",
              written, next_tick, tick);
      return -1;
    }
    if (row == 0U) {
      *first_tick = tick;
    }
    next_tick = tick + count;
    written += count;
    ++row;
  }
  return (!ferror(index) && written == samples) ? 0 : -1;
}

static int load_sidecars(replay_input_t *input, const char *path, uint32_t *ssb_scs)
{
  char sidecar[1024];
  const size_t n = strlen(path);
  const int c16_suffix = n >= 4U && !strcmp(path + n - 4U, ".c16");
  const int stem = (int)(c16_suffix ? n - 4U : n);
  if (n >= sizeof(sidecar) - sizeof(".meta.txt")) {
    return -1;
  }
  snprintf(sidecar, sizeof(sidecar), "%.*s.meta.txt", stem, path);
  FILE *meta = fopen(sidecar, "r");
  if (!meta) {
    return errno == ENOENT ? 0 : -1;
  }

  char line[512];
  int raw = 0, have_tick = 0, have_fraction = 0, complete = -1, invalid = 0;
  uint64_t tick = 0U;
  while (fgets(line, sizeof(line), meta)) {
    line[strcspn(line, "\r\n")] = '\0';
    char *value = strchr(line, '=');
    if (!value) {
      continue;
    }
    *value++ = '\0';
    if (!strcmp(line, "tag")) {
      raw = !strcmp(value, "raw_iq_capture");
    } else if (!strcmp(line, "format")) {
      invalid |= strcmp(value, "sc16_le") != 0;
    } else if (!strcmp(line, "fs_hz")) {
      char *end;
      input->block.fs_hz = strtod(value, &end);
      input->hardware_rate_hz[0] = '\0';
      if (end != value && *end == '\0' && strlen(value) < sizeof(input->hardware_rate_hz) &&
          strspn(value, "0123456789.eE+-") == strlen(value)) {
        /* Preserve the exact decimal rate used to generate hardware_sample. */
        strcpy(input->hardware_rate_hz, value);
      }
    } else if (!strcmp(line, "center_freq_hz")) {
      input->block.rx_freq_hz = strtod(value, NULL);
    } else if (!strcmp(line, "ssb_freq_offset_hz")) {
      input->block.ssb_freq_offset_hz = strtod(value, NULL);
    } else if (!strcmp(line, "target_pci")) {
      input->block.target_pci = (int32_t)strtol(value, NULL, 10);
    } else if (!strcmp(line, "nr_band")) {
      input->nr_band = (int)strtol(value, NULL, 10);
    } else if (!strcmp(line, "ssb_scs_khz")) {
      *ssb_scs = (uint32_t)strtoul(value, NULL, 10);
    } else if (!strcmp(line, "ssb_period_ms")) {
      input->ssb_period_ms = (uint32_t)strtoul(value, NULL, 10);
    } else if (!strcmp(line, "nsamps")) {
      const char *cursor = value;
      uint64_t samples;
      invalid |= read_uint(&cursor, &samples, '\0') != 0 || samples != input->samples;
    } else if (!strcmp(line, "ts_first")) {
      const char *cursor = value;
      have_tick = read_uint(&cursor, &tick, '\0') == 0;
    } else if (!strcmp(line, "ts_first_frac")) {
      char *end;
      const double fraction = strtod(value, &end);
      invalid |= have_fraction || end == value || *end || !isfinite(fraction) || fraction < 0.0 || fraction >= 1.0;
      input->hardware_start_frac = fraction;
      have_fraction = 1;
    } else if (!strcmp(line, "complete")) {
      complete = !strcmp(value, "1");
    } else if (!strcmp(line, "pci")) {
      input->seed_pci = (int)strtol(value, NULL, 10);
    } else if (!strcmp(line, "coarse_offset_samp")) {
      input->seed_offset = (int)strtol(value, NULL, 10);
    } else if (!strcmp(line, "cfo_hz")) {
      input->seed_cfo = strtof(value, NULL);
    } else if (!strcmp(line, "pss_metric")) {
      input->seed_metric = strtof(value, NULL);
    }
  }
  invalid |= ferror(meta);
  fclose(meta);
  if (invalid || (have_fraction && (!have_tick || !raw))) {
    return -1;
  }
  input->legacy_prefix = !raw && input->seed_pci >= 0 && input->seed_offset >= 0;
  if (!raw) {
    return 0;
  }

  const char *basename = path + n;
  while (basename > path && basename[-1] != '/' && basename[-1] != '\\') {
    --basename;
  }
  snprintf(sidecar, sizeof(sidecar), "%.*sblocks.csv", (int)(basename - path), path);
  FILE *index = fopen(sidecar, "r");
  if (!index) {
    perror("replay_iq: blocks.csv");
    return -1;
  }
  const int rc = check_index(index, input->samples, tick, have_tick, &input->hardware_start);
  fclose(index);
  if (!rc) {
    input->hardware_time_valid = input->hardware_rate_hz[0] != '\0';
    printf("replay_iq: continuity=verified complete=%s\n",
           complete == 1 ? "yes" : complete == 0 ? "no" : "unknown");
  }
  return rc;
}

int replay_open(replay_input_t *input, const char *path, double fs_override,
                uint32_t read_samples)
{
  input->file = fopen(path, "rb");
  if (!input->file) {
    perror("replay_iq: fopen");
    return -1;
  }
  if (seek_iq(input->file, 0, SEEK_END)) {
    perror("replay_iq: seek");
    return -1;
  }
  const int64_t bytes = tell_iq(input->file);
  if (bytes <= 0 || bytes % 4 != 0) {
    fprintf(stderr, "replay_iq: status=invalid_size bytes=%" PRId64 "\n", bytes);
    return -1;
  }
  input->samples = (uint64_t)bytes / 4U;
  input->hardware_start_frac = 0.0;
  input->read_samples = read_samples;
  input->nr_band = -1;
  input->seed_pci = input->seed_offset = -1;
  input->ssb_period_ms = 20U;
  input->block.target_pci = input->block.target_ssb_index = -1;
  input->block.rx_ant = 1U;
  uint32_t ssb_scs = 0U;
  if (load_sidecars(input, path, &ssb_scs) != 0) {
    fprintf(stderr, "replay_iq: status=invalid_metadata_or_index\n");
    return -1;
  }
  if (fs_override > 0.0) {
    if (fs_override != input->block.fs_hz) {
      input->hardware_time_valid = 0;
    }
    input->block.fs_hz = fs_override;
  }
  if (!isfinite(input->block.fs_hz) || input->block.fs_hz < 256.0 * 15000.0 ||
      input->block.fs_hz > 4096.0 * 30000.0 ||
      !isfinite(input->block.rx_freq_hz) || !isfinite(input->block.ssb_freq_offset_hz) ||
      (ssb_scs && ssb_scs != 15U && ssb_scs != 30U)) {
    fprintf(stderr, "replay_iq: status=unsupported_sampling pass fs_hz or supply valid .meta.txt\n");
    return -1;
  }
  if (!ssb_scs) {
    if (input->block.rx_freq_hz > 0.0 && !input->legacy_prefix) {
      ssb_scs = nr_v0_default_ssb_scs_khz(input->block.rx_freq_hz);
    } else {
      ssb_scs = nr_v0_get_ssb_scs_khz();
    }
  }
  nr_v0_set_ssb_scs_khz(ssb_scs);
  /* Leave room for the frame start when the capture begins partway into a frame. */
  input->origin = nr_frame_len_fs(input->block.fs_hz, ssb_scs);
  return 0;
}

int replay_read(replay_input_t *input, uint64_t offset, uint32_t count, c16_t *buffer)
{
  _Static_assert(sizeof(c16_t) == 4U, "C16 requires two packed int16 components");
  if (offset > input->samples || count > input->samples - offset ||
      seek_iq(input->file, (int64_t)(offset * 4U), SEEK_SET)) {
    fprintf(stderr, "replay_iq: status=read_error file_sample=%" PRIu64 "\n", offset);
    return -1;
  }
  for (uint32_t done = 0U; done < count;) {
    /* The I/O chunk grid is relative to sample zero of the file. */
    const uint32_t boundary = input->read_samples -
        (uint32_t)((offset + done) % input->read_samples);
    const uint32_t take = (count - done < boundary) ? count - done : boundary;
    if (fread(buffer + done, 4U, take, input->file) != take) {
      fprintf(stderr, "replay_iq: status=short_read file_sample=%" PRIu64 "\n", offset + done);
      return -1;
    }
    done += take;
  }
  const unsigned char *bytes = (const unsigned char *)buffer;
  for (uint32_t i = 0U; i < count; ++i, bytes += 4) {
    const int re = bytes[0] + 256 * bytes[1];
    const int im = bytes[2] + 256 * bytes[3];
    buffer[i] = (c16_t){re >= 32768 ? re - 65536 : re, im >= 32768 ? im - 65536 : im};
  }
  input->block.abs_samp0 = input->origin + offset;
  input->block.ts_first = input->hardware_time_valid ? input->hardware_start + offset : 0U;
  input->block.nsamps = count;
  input->block.rx[0] = buffer;
  return 0;
}
