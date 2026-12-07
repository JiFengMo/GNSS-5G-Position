find_package(Threads REQUIRED)
file(GLOB NR_POSITIONING_SOURCES CONFIGURE_DEPENDS
  "${CMAKE_CURRENT_SOURCE_DIR}/positioning/common/*.c"
  "${CMAKE_CURRENT_SOURCE_DIR}/positioning/ssb/*.c"
  "${CMAKE_CURRENT_SOURCE_DIR}/positioning/prs/*.c")
# Offline DSP has no UHD dependency.
list(REMOVE_ITEM NR_POSITIONING_SOURCES "${CMAKE_CURRENT_SOURCE_DIR}/positioning/common/nr_radio_if.c")
add_library(nr_positioning STATIC ${NR_POSITIONING_SOURCES})
target_include_directories(nr_positioning PUBLIC
  "${CMAKE_CURRENT_SOURCE_DIR}/include" "${CMAKE_CURRENT_SOURCE_DIR}"
  "${CMAKE_CURRENT_SOURCE_DIR}/third_party/oai")
target_compile_definitions(nr_positioning PUBLIC _GNU_SOURCE NR_DEFAULT_MAIN_CONFIG="${BDS5G_MAIN_CONFIG}"
  NR_DEFAULT_LOG_DIR="${PROJECT_SOURCE_DIR}/log")
target_link_libraries(nr_positioning PUBLIC Threads::Threads)
if(NOT MSVC)
  target_compile_options(nr_positioning PRIVATE -Wall -Wextra -Wpedantic)
  target_link_libraries(nr_positioning PUBLIC m)
endif()
if(WIN32 AND CMAKE_C_COMPILER_ID MATCHES "GNU|Clang")
  target_compile_options(nr_positioning PRIVATE -include "${CMAKE_CURRENT_SOURCE_DIR}/include/nr_windows_compat.h")
endif()
add_executable(replay_toa_iq tools/replay_toa_iq.c tools/replay_toa_iq_input.c)
target_link_libraries(replay_toa_iq PRIVATE nr_positioning)
add_executable(replay_rar_iq tools/replay_rar_iq.c tools/replay_toa_iq_input.c)
target_link_libraries(replay_rar_iq PRIVATE nr_positioning)
add_executable(decode_ulsch_llr tools/decode_ulsch_llr.c)
target_link_libraries(decode_ulsch_llr PRIVATE nr_positioning)
add_executable(nr-config-check tools/nr_config_check.c)
target_link_libraries(nr-config-check PRIVATE nr_positioning)
if(BDS5G_BUILD_TESTS)
  foreach(name ssb_sync ssb_toa ssb_timing sib1_dci sib1_pdsch prs_toa solver provider_select config_router log_paths monitor)
    add_executable(test_${name} tests/test_${name}.c)
    target_link_libraries(test_${name} PRIVATE nr_positioning)
    add_test(NAME nr_${name} COMMAND test_${name})
  endforeach()
  if(Python3_Interpreter_FOUND)
    add_test(NAME nr_replay_sib1 COMMAND "${Python3_EXECUTABLE}"
      "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_replay_sib1.py" $<TARGET_FILE:replay_toa_iq>)
    add_test(NAME nr_prach_occasion COMMAND "${Python3_EXECUTABLE}"
      "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_prach_occasion.py")
    add_test(NAME nr_msg1_iq COMMAND "${Python3_EXECUTABLE}"
      "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_msg1_iq.py")
    set_tests_properties(nr_msg1_iq PROPERTIES SKIP_RETURN_CODE 77)
    add_test(NAME nr_replay_rar COMMAND "${Python3_EXECUTABLE}"
      "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_replay_rar.py" $<TARGET_FILE:replay_toa_iq> $<TARGET_FILE:replay_rar_iq>)
    set_tests_properties(nr_replay_rar PROPERTIES SKIP_RETURN_CODE 77)
    add_test(NAME nr_replay_msg34 COMMAND "${Python3_EXECUTABLE}"
      "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_replay_msg34.py"
      $<TARGET_FILE:replay_toa_iq> $<TARGET_FILE:replay_rar_iq> $<TARGET_FILE:decode_ulsch_llr>)
    set_tests_properties(nr_replay_msg34 PROPERTIES SKIP_RETURN_CODE 77)
    add_test(NAME nr_srs_toa_sim COMMAND "${Python3_EXECUTABLE}"
      "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_srs_toa_sim.py")
    set_tests_properties(nr_srs_toa_sim PROPERTIES SKIP_RETURN_CODE 77)
  endif()
  set_tests_properties(nr_config_router PROPERTIES WORKING_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}")
endif()
if(BDS5G_BUILD_RADIO)
  enable_language(CXX)
  find_package(PkgConfig REQUIRED)
  pkg_check_modules(UHD REQUIRED IMPORTED_TARGET uhd)
  add_library(nr_radio STATIC radio/USRP/usrp_lib.cpp radio/LIME/lime_lib.cpp positioning/common/nr_radio_if.c)
  target_compile_features(nr_radio PRIVATE cxx_std_17)
  target_link_libraries(nr_radio PUBLIC nr_positioning PkgConfig::UHD)
  foreach(name nr-toa-uesoftmodem nr-ssb-anchor)
    add_executable(${name} app/${name}.c)
    target_include_directories(${name} PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/app")
    target_link_libraries(${name} PRIVATE nr_radio)
  endforeach()
endif()
