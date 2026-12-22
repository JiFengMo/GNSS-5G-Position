add_executable(test_transport transport_test.c)
target_include_directories(test_transport PRIVATE "${PROJECT_SOURCE_DIR}")
set_target_properties(test_transport PROPERTIES C_STANDARD 11 C_STANDARD_REQUIRED ON)
add_test(NAME transport COMMAND test_transport)
foreach(s IN ITEMS store signal)
  add_executable(test_${s} ${s}_test.cpp)
  target_link_libraries(test_${s} PRIVATE toa_core)
  add_test(NAME ${s} COMMAND test_${s})
endforeach()
find_package(Python3 QUIET COMPONENTS Interpreter)
if(Python3_Interpreter_FOUND)
  execute_process(COMMAND "${Python3_EXECUTABLE}" -c "import numpy, h5py, scipy, sigmf"
                  RESULT_VARIABLE export_deps ERROR_QUIET)
  if(export_deps EQUAL 0)
    add_test(NAME export_contract COMMAND "${Python3_EXECUTABLE}" -B
      "${CMAKE_CURRENT_SOURCE_DIR}/check_export.py" "$<TARGET_FILE:toa-capture>")
    set_tests_properties(export_contract PROPERTIES TIMEOUT 120)
    add_test(NAME audit_contract COMMAND "${Python3_EXECUTABLE}" -B
      "${CMAKE_CURRENT_SOURCE_DIR}/check_audit.py" "$<TARGET_FILE:toa-pair>" "$<TARGET_FILE:toa-capture>")
    set_tests_properties(audit_contract PROPERTIES TIMEOUT 120)
    add_test(NAME receive_contract COMMAND "${Python3_EXECUTABLE}" -B -X utf8
      "${CMAKE_CURRENT_SOURCE_DIR}/check_receive.py" "$<TARGET_FILE:toa-pair>" "$<TARGET_FILE:toa-capture>")
    set_tests_properties(receive_contract PROPERTIES TIMEOUT 240)
    add_test(NAME timeline_contract COMMAND "${Python3_EXECUTABLE}" -B
      "${CMAKE_CURRENT_SOURCE_DIR}/check_timeline.py")
  else()
    message(STATUS "Export tests require data/requirements.txt in the selected interpreter")
  endif()
  add_test(NAME capture_contract COMMAND "${Python3_EXECUTABLE}"
    "${CMAKE_CURRENT_SOURCE_DIR}/check_capture.py" "$<TARGET_FILE:toa-capture>")
  set_tests_properties(capture_contract PROPERTIES TIMEOUT 120)
  add_test(NAME pair_contract COMMAND "${Python3_EXECUTABLE}"
    "${CMAKE_CURRENT_SOURCE_DIR}/check_pair.py" "$<TARGET_FILE:toa-pair>" "$<TARGET_FILE:toa-capture>")
  set_tests_properties(pair_contract PROPERTIES TIMEOUT 120)
  add_test(NAME catalog_contract COMMAND "${Python3_EXECUTABLE}" -B -X utf8
    "${CMAKE_CURRENT_SOURCE_DIR}/check_catalog.py" "$<TARGET_FILE:toa-capture>" "$<TARGET_FILE:toa-pair>")
  set_tests_properties(catalog_contract PROPERTIES TIMEOUT 120)
  add_test(NAME digital_channel COMMAND "${Python3_EXECUTABLE}" -B -X utf8
    "${CMAKE_CURRENT_SOURCE_DIR}/check_digital.py" "$<TARGET_FILE:toa-pair>")
  set_tests_properties(digital_channel PROPERTIES TIMEOUT 120)
  if(TOA_GUI)
    add_test(NAME desktop_contract COMMAND "${Python3_EXECUTABLE}"
      "${CMAKE_CURRENT_SOURCE_DIR}/check_gui.py" "$<TARGET_FILE:toa-lab>")
    set_tests_properties(desktop_contract PROPERTIES TIMEOUT 120)
  endif()
endif()
