#!/usr/bin/env python3
"""Build a self-contained Linux B1C source archive from an explicit allowlist."""
import argparse
import hashlib
from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[3]
SOURCES = """
b1c_receiver.cmake
app/b1c_file_io.h
bds_b1c/b1c_acquisition.c bds_b1c/b1c_acquisition_internal.h bds_b1c/b1c_code.c
bds_b1c/b1c_parallel.cpp bds_b1c/b1c_tracking.c bds_b1c/b1c_navigation.c bds_b1c/b1c_position.c
include/bds5g/b1c.h include/bds5g/b1c_parallel.h include/bds5g/b1c_navigation.h
include/bds5g/b1c_position.h include/bds5g/b1c_tracking.h
live/b1c_capture_ticks.h live/uhd_b210.c live/uhd_b210.h live/live_engine.hpp live/live_engine.cpp
live/live_json.hpp live/bds_b1c_capture.cpp live/bds_b1c_replay.cpp
tests/mock_b210.c tests/test_b1c_capture.py tests/test_b1c_ticks.c tests/test_b1c_lossless.py tests/test_b1c_report.py
tools/b1c_single.py tools/b1c_report.py
""".split()
CMAKE = """cmake_minimum_required(VERSION 3.21)
project(B1CSingle LANGUAGES C CXX)
set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
option(BDS5G_BUILD_GNSS "Build the B1C receiver" ON)
if(BDS5G_BUILD_5G OR BDS5G_BUILD_FUSION OR BDS5G_BUILD_RADIO OR NOT BDS5G_BUILD_GNSS)
  message(FATAL_ERROR "This standalone package only supports the B1C receiver")
endif()
option(BDS5G_BUILD_GNSS_RADIO "Build the RX-only recorder" ON)
option(BDS5G_BUILD_TESTS "Run file and mock tests" ON)
if(BDS5G_BUILD_TESTS)
  enable_testing()
  find_package(Python3 3.9 COMPONENTS Interpreter REQUIRED)
endif()
add_library(bds5g_observation INTERFACE)
target_include_directories(bds5g_observation INTERFACE "${PROJECT_SOURCE_DIR}/include")
add_subdirectory(src/GNSS)
"""
LAUNCH = """#!/bin/sh
set -eu
cd -- "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
if [ "${1:-}" != "--single" ]; then
    echo '仅支持北斗单机。离线检查请运行 sh run_BDS_only.sh --single check' >&2
    exit 2
fi
shift
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else "需要 Python 3.9+")'
exec python3 -u src/GNSS/tools/b1c_single.py "$@"
"""


def package(output):
    def read(name):
        return (ROOT / name).read_text(encoding="utf-8-sig")
    files = {"src/GNSS/" + name: read("src/GNSS/" + name) for name in SOURCES}
    profile = "config/GNSS/bds_b1c_single.f"
    files[profile] = read(profile)
    if any(line.split("=", 1)[0].strip() == "serial" and line.partition("=")[2].strip()
           for line in files[profile].splitlines()):
        raise ValueError("打包只使用留空序列号的通用配置")
    files["ui/bds_settings.py"] = read("ui/bds_settings.py")
    # The existing shared header defines the interleaved complex sample type.
    files["include/bds5g/types.h"] = read("src/fusion/include/bds5g/types.h")
    files["README.md"] = read("src/GNSS/docs/single_b210.md")
    files.update({"CMakeLists.txt": CMAKE, "src/GNSS/CMakeLists.txt": "include(b1c_receiver.cmake)\n",
                  "run_BDS_only.sh": LAUNCH})
    files["SHA256SUMS"] = "".join(hashlib.sha256(data.encode()).hexdigest() + "  " + name + "\n"
                                    for name, data in sorted(files.items()))
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "x") as archive:
        for name, data in sorted(files.items()):
            item = ZipInfo("b1c-single/" + name)
            item.create_system = 3
            item.external_attr = 0o100644 << 16
            archive.writestr(item, data.encode(), compress_type=ZIP_DEFLATED)
    print(output, hashlib.sha256(output.read_bytes()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    package(parser.parse_args().output)
