# Private, replay-only targets. Do not install these in the acquisition kit.
set(RESEARCH_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/../..")
if(NOT EXISTS "${RESEARCH_ROOT}/src/5G/tools/replay_toa_iq.c")
  message(FATAL_ERROR "Private analysis requires the full development tree")
endif()
if(TOA_TESTS)
  find_package(Python3 3.11 QUIET COMPONENTS Interpreter)
  if(Python3_Interpreter_FOUND)
    execute_process(COMMAND "${Python3_EXECUTABLE}" -c "import numpy"
                    RESULT_VARIABLE missing_arrays ERROR_QUIET)
    if(NOT missing_arrays)
      execute_process(COMMAND "${Python3_EXECUTABLE}" -c "import pycrate_asn1dir.RRCNR"
                      RESULT_VARIABLE missing_rrc ERROR_QUIET)
      if(NOT missing_rrc)
        add_test(NAME private_sib1 COMMAND "${Python3_EXECUTABLE}" -B -X utf8
          "${CMAKE_CURRENT_SOURCE_DIR}/test_sib1.py" $<TARGET_FILE:toa-capture> $<TARGET_FILE:replay_toa_iq>)
        set_tests_properties(private_sib1 PROPERTIES TIMEOUT 240 ENVIRONMENT "OPENBLAS_NUM_THREADS=1")
      endif()
      add_test(NAME private_5g COMMAND "${Python3_EXECUTABLE}" -B -X utf8
        "${CMAKE_CURRENT_SOURCE_DIR}/test_measure.py" $<TARGET_FILE:toa-pair>
        $<TARGET_FILE:toa-capture> $<TARGET_FILE:replay_toa_iq>)
      add_test(NAME private_independent COMMAND "${Python3_EXECUTABLE}" -B -X utf8
        "${CMAKE_CURRENT_SOURCE_DIR}/test_independent.py" $<TARGET_FILE:toa-pair>
        $<TARGET_FILE:toa-capture> $<TARGET_FILE:replay_toa_iq>)
      add_test(NAME private_calibration COMMAND "${Python3_EXECUTABLE}" -B -X utf8
        "${CMAKE_CURRENT_SOURCE_DIR}/test_calibration.py" $<TARGET_FILE:toa-pair> $<TARGET_FILE:toa-capture>)
      set_tests_properties(private_5g private_independent private_calibration PROPERTIES TIMEOUT 240 ENVIRONMENT "OPENBLAS_NUM_THREADS=1")
    endif()
  endif()
endif()
set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS ON)
set(BDS5G_MAIN_CONFIG "${RESEARCH_ROOT}/config/config.f")
set(BDS5G_BUILD_TESTS OFF)
set(BDS5G_BUILD_RADIO OFF)
set(BDS5G_BUILD_GNSS_RADIO OFF)
set(BDS5G_BUILD_FUSION ON)
option(TOA_B1C "Build private B1C tools (requires pkg-config + FFTW3)" ${UNIX})
add_subdirectory("${RESEARCH_ROOT}/src/5G" nr EXCLUDE_FROM_ALL)
add_subdirectory("${RESEARCH_ROOT}/src/fusion" positioning EXCLUDE_FROM_ALL)
add_custom_target(research ALL DEPENDS replay_toa_iq bds5g-positioning nr5g-toa-receiver)
if(TOA_B1C)
  set(TOA_FFTW_ROOT "" CACHE PATH "FFTW3 development prefix, overrides pkg-config")
  set(B1_DIR "${RESEARCH_ROOT}/src/GNSS")
  if(TOA_FFTW_ROOT)
    find_package(Threads REQUIRED)
    find_path(TOA_FFTW_HEADER fftw3.h PATHS "${TOA_FFTW_ROOT}/include" NO_DEFAULT_PATH REQUIRED)
    find_library(TOA_FFTW_LIB NAMES fftw3 libfftw3-3 PATHS "${TOA_FFTW_ROOT}/lib" NO_DEFAULT_PATH REQUIRED)
    add_library(bds_b1c STATIC)
    foreach(module code acquisition tracking navigation position)
      target_sources(bds_b1c PRIVATE "${B1_DIR}/bds_b1c/b1c_${module}.c")
    endforeach()
    target_sources(bds_b1c PRIVATE "${B1_DIR}/bds_b1c/b1c_parallel.cpp")
    target_link_libraries(bds_b1c PUBLIC bds5g_observation "${TOA_FFTW_LIB}" Threads::Threads)
    target_include_directories(bds_b1c PUBLIC "${B1_DIR}/include" PRIVATE "${TOA_FFTW_HEADER}")
  else()
    add_subdirectory("${B1_DIR}" gnss EXCLUDE_FROM_ALL)
    add_dependencies(research bds-b1c-receiver bds-b1c-track bds-b1c-nav bds-b1c-position bds-b1c-replay)
  endif()
  # Surface the tracker's own phase values in the private replay event stream.
  # Generate a new translation unit, preserving the original interface and logs.
  set(engine "${B1_DIR}/live/live_engine.cpp")
  set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${engine}")
  file(READ "${engine}" original)
  string(REPLACE "FIELD(rem_code_phase)" "FIELD(rem_code_phase) FIELD(rem_carrier_phase) FIELD(carrier_cycles)"
         with_phase "${original}")
  if(with_phase STREQUAL original)
    message(FATAL_ERROR "Check tracking_json and the exported phase fields")
  endif()
  file(CONFIGURE OUTPUT "${CMAKE_CURRENT_BINARY_DIR}/phase_engine.cpp" CONTENT "${with_phase}" @ONLY)
  add_executable(toa-b1c-stream b1c_stream.cpp "${CMAKE_CURRENT_BINARY_DIR}/phase_engine.cpp")
  target_include_directories(toa-b1c-stream PRIVATE "${B1_DIR}/live")
  target_link_libraries(toa-b1c-stream PRIVATE bds_b1c)
  add_dependencies(research toa-b1c-stream)
  if(TEST private_5g)
    add_test(NAME private_b1c COMMAND "${Python3_EXECUTABLE}" -B -X utf8
      "${CMAKE_CURRENT_SOURCE_DIR}/test_gnss.py" $<TARGET_FILE:toa-capture> $<TARGET_FILE:toa-b1c-stream>)
    set_tests_properties(private_b1c PROPERTIES TIMEOUT 240 ENVIRONMENT "OPENBLAS_NUM_THREADS=1")
  endif()
endif()

add_executable(toa-position position_kernel.cpp)
target_link_libraries(toa-position PRIVATE Qt6::Core)
add_dependencies(research toa-position)
if(TEST private_5g)
  add_test(NAME private_position COMMAND "${Python3_EXECUTABLE}" -B -X utf8
    "${CMAKE_CURRENT_SOURCE_DIR}/test_position.py" $<TARGET_FILE:toa-position>)
  set_tests_properties(private_position PROPERTIES TIMEOUT 240 ENVIRONMENT "OPENBLAS_NUM_THREADS=1")
endif()
if(TEST private_5g)
  add_test(NAME private_stations COMMAND "${Python3_EXECUTABLE}" -B -X utf8
    "${CMAKE_CURRENT_SOURCE_DIR}/test_stations.py" $<TARGET_FILE:toa-pair> $<TARGET_FILE:toa-capture>)
  set_tests_properties(private_stations PROPERTIES TIMEOUT 240 ENVIRONMENT "OPENBLAS_NUM_THREADS=1")
endif()

# Keep the original replay source and CLI intact. Add the phase fit only
# where the first-path pass has the same verified channel used for the peak.
set(replay_dir "${RESEARCH_ROOT}/src/5G/tools")
set(replay_source "${replay_dir}/replay_toa_iq.c")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${replay_source}")
file(READ "${replay_source}" replay_base)
string(REPLACE "#include <errno.h>" "#include <errno.h>\n#include \"phase_ssb.h\"" replay_phase "${replay_base}")
string(REPLACE "nr_ssb_path_fit_t fit;"
       "const ssb_slope_t slope=ssb_grouped_phase(&ls,input->block.fs_hz,1000.*nr_v0_get_ssb_scs_khz(),peak);\n    nr_ssb_path_fit_t fit;"
       replay_phase "${replay_phase}")
string(REPLACE "coherence=%.6f\\n" "coherence=%.6f phase_status=%s phase_delta_samp=%.14g phase_coherence=%.9g phase_gate=%.9g phase_groups=%d\\n"
       replay_phase "${replay_phase}")
string(REPLACE "fit.amplitude_ratio, fit.coherence);"
       "fit.amplitude_ratio, fit.coherence, slope.status, slope.correction, slope.coherence, slope.gate, slope.groups);"
       replay_phase "${replay_phase}")
if(NOT replay_phase MATCHES "phase_delta_samp=" OR NOT replay_phase MATCHES "slope.status")
  message(FATAL_ERROR "Recheck the private SSB diagnostic interface")
endif()
include(ordered_scan.cmake)
file(CONFIGURE OUTPUT "${CMAKE_CURRENT_BINARY_DIR}/replay_extended.c" CONTENT "${replay_phase}" @ONLY)
set_property(TARGET replay_toa_iq PROPERTY SOURCES "${CMAKE_CURRENT_BINARY_DIR}/replay_extended.c"
             "${replay_dir}/replay_toa_iq_input.c")
target_include_directories(replay_toa_iq PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}" "${replay_dir}")
if(TOA_TESTS)
  add_executable(test_ssb_slope test_phase.c)
  target_link_libraries(test_ssb_slope PRIVATE nr_positioning)
  add_test(NAME private_ssb_slope COMMAND test_ssb_slope)
endif()

include(pocket.cmake)
if(TEST private_b1c)
  set(extra_receivers "")
  if(TARGET toa-l1)
    list(APPEND extra_receivers $<TARGET_FILE:toa-l1>)
  endif()
  add_test(NAME private_intake COMMAND "${Python3_EXECUTABLE}" -B -X utf8
    "${CMAKE_CURRENT_SOURCE_DIR}/test_intake.py" $<TARGET_FILE:toa-pair> $<TARGET_FILE:toa-capture>
    $<TARGET_FILE:toa-b1c-stream> ${extra_receivers})
  set_tests_properties(private_intake PROPERTIES TIMEOUT 240 ENVIRONMENT "OPENBLAS_NUM_THREADS=1")
endif()
