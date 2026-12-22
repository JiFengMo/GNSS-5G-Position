# Isolate the private replay extensions in the build tree. The donor project
# and the RF acquisition targets have no dependency on this scanner.
set(scan_dir "${RESEARCH_ROOT}/src/5G/positioning/ssb")
set(sync_source "${scan_dir}/nr_ssb_sync.c")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${sync_source}")
file(READ "${sync_source}" sync_body)
# Preserve the PBCH log order and avoid sharing the legacy debug counter.
string(REPLACE "static uint32_t pbch_dbg_cnt = 0U;" "" sync_body "${sync_body}")
string(REPLACE "if ((pbch_dbg_cnt % 20U) == 0U) {" "{" sync_body "${sync_body}")
string(REPLACE "pbch_dbg_cnt++;" "" sync_body "${sync_body}")
string(REPLACE "printf(\"pbch_" "toa_scan_log(\"pbch_" sync_body "${sync_body}")
if(sync_body MATCHES "pbch_dbg_cnt|printf\\(" OR NOT sync_body MATCHES "toa_scan_log\\(\"pbch_grid:")
  message(FATAL_ERROR "Recheck ordered PBCH diagnostics against nr_ssb_sync.c")
endif()
set(sync_body "#include \"scan_trace.h\"\n${sync_body}")
set(generated "${CMAKE_CURRENT_BINARY_DIR}/ordered_sync.c")
file(CONFIGURE OUTPUT "${generated}" CONTENT "${sync_body}" @ONLY)
get_target_property(sources nr_positioning SOURCES)
list(FILTER sources EXCLUDE REGEX "/nr_ssb_sync[.]c$")
list(APPEND sources "${generated}" "${CMAKE_CURRENT_SOURCE_DIR}/scan_trace.c")
set_property(TARGET nr_positioning PROPERTY SOURCES "${sources}")
target_include_directories(nr_positioning PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}" "${scan_dir}")

# A single pass can emit both timestamps. Keep the original independent
# peak and first-path runs as an explicit audit path.
string(REPLACE "if (track->first_path) {" [=[
  if (track->first_path == 2) {
    const double main_phase = meas.rx_ts_frac + input->hardware_start_frac;
    const uint64_t main_carry = main_phase >= 1.0;
    printf("toa_main: epoch=%s pci=%u sfn=%u half_frame=%u ssb_index=%u "
           "rx_tick=%" PRIu64 " rx_frac=%.17g file_sample=%" PRIu64 "\n",
           epoch, (unsigned)id.pci, (unsigned)id.sfn, (unsigned)id.half_frame, (unsigned)id.ssb_index,
           meas.rx_ts_int + main_carry, main_phase - main_carry, main_sample);
  }
  if (track->first_path) {]=] replay_phase "${replay_phase}")
string(REPLACE "static int configure_cell(" "#include \"ordered_scan.h\"\n\nstatic int configure_cell(" replay_phase "${replay_phase}")
string(REPLACE "int first_path = 0;" "int first_path = 0;\n  unsigned workers = 0;" replay_phase "${replay_phase}")
string(REPLACE "} else if (!strcmp(argv[i], \"--first-path\") && !first_path) {" [=[} else if (!strcmp(argv[i], "--both-paths") && !first_path) {
      first_path = 2;
    } else if (!strcmp(argv[i], "--scan-workers") && i+1<argc && !workers) {
      const char *value = argv[++i];
      char *end;
      errno = 0;
      const unsigned long count = strtoul(value, &end, 10);
      if (errno || !*value || *value<'1' || *value>'9' || *end || count>toa_scan_max_workers) return 1;
      workers = (unsigned)count;
    } else if (!strcmp(argv[i], "--first-path") && !first_path) {]=] replay_phase "${replay_phase}")
string(REPLACE "rc = acquire(&input, buffer, scratch, &sync, toa_epoch, first_path);" [=[
    if (workers > 1) {
      if (!toa_epoch || !ssb_lpf || input.legacy_prefix || input.ssb_period_ms!=20 ||
          getenv("NR_REPLAY_PROFILE") || getenv("NR_PBCH_PROFILE")) {
        fprintf(stderr, "replay_toa: ordered scans require standard filtered 20 ms replay, profiling off\n");
        rc = 1;
      } else rc = toa_scan_ordered(&input,toa_epoch,first_path,workers);
    } else rc = acquire(&input, buffer, scratch, &sync, toa_epoch, first_path);]=] replay_phase "${replay_phase}")
string(REPLACE "[--first-path] [--ssb-lpf]" "[--first-path|--both-paths] [--ssb-lpf] [--scan-workers 1..16]"
       replay_phase "${replay_phase}")
if(NOT replay_phase MATCHES "toa_main: epoch=" OR NOT replay_phase MATCHES "toa_scan_ordered\\(" OR
   NOT replay_phase MATCHES "ordered_scan.h" OR NOT replay_phase MATCHES "count>toa_scan_max_workers")
  message(FATAL_ERROR "Recheck the ordered scan interface against replay_toa_iq.c")
endif()
