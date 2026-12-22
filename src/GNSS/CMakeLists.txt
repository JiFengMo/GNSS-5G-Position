include(b1c_receiver.cmake)

add_executable(bds-b1c-receiver app/bds_b1c_receiver.c)
target_link_libraries(bds-b1c-receiver PRIVATE bds_b1c)
target_compile_definitions(bds-b1c-receiver PRIVATE _FILE_OFFSET_BITS=64)
add_executable(bds-b1c-track app/bds_b1c_track.c)
target_link_libraries(bds-b1c-track PRIVATE bds_b1c)
add_executable(bds-b1c-nav app/bds_b1c_nav.c)
target_link_libraries(bds-b1c-nav PRIVATE bds_b1c)
add_executable(bds-b1c-position app/bds_b1c_position.c)
target_link_libraries(bds-b1c-position PRIVATE bds_b1c)
target_compile_definitions(bds-b1c-track PRIVATE _FILE_OFFSET_BITS=64)
if(BDS5G_BUILD_GNSS_RADIO)
  add_executable(bds-b1c-live live/bds_b1c_live.cpp live/uhd_b210.c)
  target_include_directories(bds-b1c-live PRIVATE ${BDS_UHD_INCLUDE_DIRS})
  # Only the C API is referenced. Shared libuhd supplies its own Boost runtime
  # dependencies; consumers need neither Boost headers nor unversioned .so's.
  target_link_libraries(bds-b1c-live PRIVATE bds_b1c_live_core ${BDS_UHD_LIBRARY})
  target_compile_options(bds-b1c-live PRIVATE -Wall -Wextra)
endif()
if(CMAKE_C_COMPILER_ID MATCHES "GNU|Clang")
  target_compile_options(bds-b1c-track PRIVATE -Wall -Wextra -Wformat=2)
  target_compile_options(bds-b1c-nav PRIVATE -Wall -Wextra -Wformat=2)
  target_compile_options(bds-b1c-position PRIVATE -Wall -Wextra -Wformat=2)
endif()
if(BDS5G_BUILD_TESTS)
  add_executable(test_b1c_parallel tests/test_b1c_parallel.cpp tests/reference/b1c_acquisition_serial.c)
  target_link_libraries(test_b1c_parallel PRIVATE bds_b1c_live_core)
  add_test(NAME b1c_parallel COMMAND test_b1c_parallel)
  set_tests_properties(b1c_parallel PROPERTIES TIMEOUT 180)
  add_executable(test_b1c_live_core tests/test_b1c_live_core.cpp)
  target_link_libraries(test_b1c_live_core PRIVATE bds_b1c_live_core)
  add_test(NAME b1c_live_core COMMAND test_b1c_live_core)
  if(UNIX)
    add_executable(test_b1c_live_transport live/bds_b1c_live.cpp tests/mock_b210.c)
    target_link_libraries(test_b1c_live_transport PRIVATE bds_b1c_live_core)
  endif()
  foreach(name code acquisition tracking navigation position)
    add_executable(test_b1c_${name} tests/test_b1c_${name}.c)
    target_link_libraries(test_b1c_${name} PRIVATE bds_b1c)
    if(MSVC)
      target_compile_options(test_b1c_${name} PRIVATE /UNDEBUG)
    else()
      target_compile_options(test_b1c_${name} PRIVATE -UNDEBUG)
    endif()
  endforeach()
  add_test(NAME b1c_code COMMAND test_b1c_code
    "${CMAKE_CURRENT_SOURCE_DIR}/tests/data/b1c_code_hashes.csv"
    "${CMAKE_CURRENT_SOURCE_DIR}/tests/data/b1c_sampled_hashes.csv")
  add_test(NAME b1c_acquisition COMMAND test_b1c_acquisition)
  add_test(NAME b1c_tracking COMMAND test_b1c_tracking)
  add_test(NAME b1c_navigation COMMAND test_b1c_navigation)
  add_test(NAME b1c_position COMMAND test_b1c_position "${CMAKE_CURRENT_SOURCE_DIR}/tests/data/b1c_satellite_matlab.csv")
  if(Python3_Interpreter_FOUND)
    if(UNIX)
      add_test(NAME b1c_frame_rollover COMMAND "${Python3_EXECUTABLE}" -B
        "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_b1c_frame_rollover.py"
        "$<TARGET_FILE:test_b1c_live_core>" "${CMAKE_CURRENT_SOURCE_DIR}/tests/data/b1c_position_matlab.json.gz")
      add_test(NAME b1c_live_vectors COMMAND "${Python3_EXECUTABLE}"
        "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_b1c_live.py" "$<TARGET_FILE:test_b1c_live_core>"
        "$<TARGET_FILE:test_b1c_live_transport>" "${CMAKE_CURRENT_SOURCE_DIR}/tests/data/b1c_position_matlab.json.gz")
    endif()
    add_test(NAME b1c_cli COMMAND "${Python3_EXECUTABLE}"
      "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_b1c_cli.py" "$<TARGET_FILE:bds-b1c-receiver>")
    add_test(NAME b1c_tracking_cli COMMAND "${Python3_EXECUTABLE}"
      "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_b1c_tracking_cli.py"
      "$<TARGET_FILE:bds-b1c-track>" "$<TARGET_FILE:test_b1c_tracking>")
    add_test(NAME b1c_navigation_cli COMMAND "${Python3_EXECUTABLE}"
      "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_b1c_navigation_cli.py"
      "$<TARGET_FILE:bds-b1c-nav>" "${CMAKE_CURRENT_SOURCE_DIR}/tests/data/b1c_navigation_matlab.json")
    add_test(NAME b1c_position_cli COMMAND "${Python3_EXECUTABLE}"
      "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_b1c_position_cli.py"
      "$<TARGET_FILE:bds-b1c-position>" "${CMAKE_CURRENT_SOURCE_DIR}/tests/data/b1c_position_matlab.json.gz")
    if(BDS5G_BUILD_5G AND BDS5G_BUILD_FUSION)
      add_test(NAME fusion_epoch_pipeline COMMAND "${Python3_EXECUTABLE}" -B
        "${PROJECT_SOURCE_DIR}/src/fusion/tests/test_epoch_pipeline.py"
        "$<TARGET_FILE:bds5g-positioning>" "$<TARGET_FILE:bds-b1c-position>" "$<TARGET_FILE:replay_toa_iq>")
        set_tests_properties(fusion_epoch_pipeline PROPERTIES SKIP_RETURN_CODE 77)
    endif()
  endif()
endif()
