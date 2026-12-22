"""Build a local, relocatable acquisition kit. No credentials, captures or analytics.

Trusted input only: the CMake install tree, same-architecture SDK, optional compiled
driver. The named output must be new. The target PC supplies UHD and its images.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile


SRC = Path(__file__).resolve().parents[1]
WIN = sys.platform == "win32"
QT_WIN_SRC = "qtbase-everywhere-src-6.8.3.tar.xz"
QT_WIN_HASH = "56001b905601bb9023d399f3ba780d7fa940f3e4861e496a7c490331f49e0b80"

# Review the manifest whenever changing deliverables. Never copy a checkout,
# working directory, user profile, local job or a live data directory wholesale.
SOURCE = {
    "": "CMakeLists.txt",
    "acquisition": """arrow-down.xpm arrow-up.xpm association.hpp catalog.cpp catalog.hpp catalog_panel.hpp check.xpm cli.cpp console.cpp
                     delivery_panel.hpp desk_widgets.hpp engine.cpp engine.hpp export_panel.hpp gain.cpp gain.hpp input.hpp lane.hpp
                     link.cpp link.hpp pair.cpp runner.hpp tx.cpp tx.hpp""",
    "common": "clock.hpp digest.hpp profile.cpp profile.hpp store.cpp store.hpp",
    "drivers": "b210.cpp bridge.c bridge.h generator.cpp radio.hpp waveform.cpp waveform.hpp",
    "tests": """check_capture.py check_catalog.py check_export.py check_gui.py check_pair.py check_audit.py CMakeLists.txt
                check_timeline.py check_digital.py check_receive.py signal_test.cpp store_test.cpp throughput.py continuous.py transport_test.c""",
    "transport": "b210_read.h build_windows.py",
    "oai": "file_ru.cpp generate.py prepare.py prs_grid.h",
    "data": "audit.py convert.py deliver.py receive.py recording.py timeline.py toa_data.py requirements.txt",
    "docs": "operations.md architecture.md windows-transport.md field_protocol.md",
    "distribution": "freeze.py release.py verify_kit.py README.md",
}
DEBS = {
    "libqt6core6t64": "libQt6Core.so.6",
    "libqt6gui6t64": "libQt6Gui.so.6",
    "libqt6widgets6t64": "libQt6Widgets.so.6",
    "libqt6dbus6t64": "libQt6DBus.so.6",
    "libb2-1": "libb2.so.1",
    "libdouble-conversion3": "libdouble-conversion.so.3",
    "libmd4c0": "libmd4c.so.0",
    "libopengl0": "libOpenGL.so.0",
    "libpcre2-16-0": "libpcre2-16.so.0",
    "libxcb-icccm4": "libxcb-icccm.so.4",
    "libxcb-image0": "libxcb-image.so.0",
    "libxcb-keysyms1": "libxcb-keysyms.so.1",
    "libxcb-render-util0": "libxcb-render-util.so.0",
    "libxcb-util1": "libxcb-util.so.1",
    "libxcb-xkb1": "libxcb-xkb.so.1",
    "libxkbcommon-x11-0": "libxkbcommon-x11.so.0",
}


def need(valid, reason):
    if not valid:
        raise ValueError(reason)


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def copy(src, dst):
    need(src.is_file() and not dst.exists(), f"missing file or duplicate destination {src.name}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(src, dst)


def kit_readme():
    # The same operator instructions are legible in a source checkout and
    # at the top level of an unpacked kit. Only the relative links differ.
    guide = (SRC / "distribution/README.md").read_text(encoding="utf8")
    return guide.replace("](../docs/", "](source/docs/")


def validate_guides(root):
    for guide in [root/"README.md", *(root/"source").rglob("*.md")]:
        for ref in re.findall(r"\[[^]\n]*\]\(([^)\n]+)\)",guide.read_text(encoding="utf8")):
            if ref.startswith(("https://","http://","#")):
                continue
            target = (guide.parent / ref.split("#",1)[0]).resolve()
            need(target.is_relative_to(root) and target.is_file(),
                 f"missing or external guide link in {guide.name}: {ref}")


def add_sources(path):
    for folder, names in SOURCE.items():
        for name in names.split():
            file = SRC / folder / name
            need(not file.is_symlink() and file.resolve().is_relative_to(SRC), "source symlink")
            copy(file, path / folder / name)
    with (path.parent/"README.md").open("x",encoding="utf8",newline="\n") as f:
        f.write(kit_readme())
    validate_guides(path.parent.resolve())


def windows(root, args):
    qt, gcc = args.qt, args.mingw
    need(gcc and args.qt_source and sha(args.qt_source) == QT_WIN_HASH, "need matching Qt source and MinGW")
    lib = root / "bin"
    for dll in ("Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll"):
        copy(qt / "bin" / dll, lib / dll)
    for name in ("libgcc_s_seh-1.dll", "libstdc++-6.dll", "libwinpthread-1.dll"):
        copy(gcc / "bin" / name, lib / name)
    for name in ("qwindows.dll", "qoffscreen.dll"):
        copy(qt / "plugins/platforms" / name, root / "plugins/platforms" / name)
    for name in ("gcc", "mingw-w64", "winpthreads"):
        shutil.copytree(gcc / "licenses" / name, root / "licenses/mingw" / name)
    lic = root / "licenses/qt"
    copy(qt / "sbom/qtbase-6.8.3.spdx", lic / "qtbase-6.8.3.spdx")
    copy(args.qt_source, lic / QT_WIN_SRC)
    with tarfile.open(args.qt_source, "r:xz") as tar:
        for m in tar:
            if m.isfile() and re.fullmatch(r"[^/]+/LICENSES/[^/]+\.txt", m.name):
                with tar.extractfile(m) as src, (lic / Path(m.name).name).open("xb") as dst:
                    shutil.copyfileobj(src, dst)
    need((lic / "LGPL-3.0-only.txt").is_file(), "Qt license missing")
    usb = json.loads((lib / "transport/build.json").read_bytes())
    need(usb["modified"] and sha(lib / "transport/libusb-1.0.dll") == usb["sha256"], "USB digest")
    need((root / "licenses/libusb/src/COPYING").is_file(), "missing libusb notices")
    return dict(host="Windows x64", qt="6.8.3", uhd="installed uhd.dll", toolchain="MinGW 13.1 x64")


def linux(root, args):
    qt = args.qt
    arch = qt / "lib/x86_64-linux-gnu"
    packages = {}
    for pkg, name in DEBS.items():
        copy(arch / name, root / "lib" / name)
        notice = qt / "share/doc" / pkg
        copy(notice / "copyright", root / "licenses/ubuntu" / pkg / "copyright")
        if (notice / "changelog.Debian.gz").is_file():
            import gzip
            with gzip.open(notice / "changelog.Debian.gz", "rt", errors="replace") as f:
                packages[pkg] = f.readline().strip()
    copy(arch / "libQt6XcbQpa.so.6", root / "lib/libQt6XcbQpa.so.6")
    for name in ("libqxcb.so", "libqoffscreen.so"):
        copy(arch / "qt6/plugins/platforms" / name, root / "plugins/platforms" / name)
    for name in ("LGPL-2.1", "LGPL-3", "GPL-2", "GPL-3", "Apache-2.0", "BSD"):
        copy(Path("/usr/share/common-licenses") / name, root / "licenses/ubuntu" / name)
    driver = root / "bin/toa-uhd.so"
    if args.native_driver:
        need(args.driver_sha256 and sha(args.native_driver) == args.driver_sha256, "native UHD driver digest")
        save_driver(root, driver)
        copy(args.native_driver, driver)
    info = subprocess.check_output(["readelf", "-d", driver], text=True)
    version = re.search(r"NEEDED.*\[(libuhd\.so\.[0-9.]+)\]", info)
    need(version and not re.search(r"\[/(?:home|tmp|mnt)/", info), "unknown UHD SONAME or non-portable driver")
    for exe in ("toa-lab", "toa-capture", "toa-pair"):
        path = root / "bin" / exe
        attrs = subprocess.check_output(["readelf", "-d", path], text=True)
        need("(RPATH)" in attrs and "[$ORIGIN/../lib]" in attrs, "use -DTOA_PORTABLE=ON")
        env = dict(os.environ)
        env.pop("LD_LIBRARY_PATH", None)
        libs = subprocess.check_output(["ldd", path], text=True, env=env)
        need("not found" not in libs and str(root / "bin") in libs, "incomplete Linux bundle")
    return dict(host="Ubuntu 24.04 x86_64", qt="6.4.2", uhd=version[1], packages=packages)


def save_driver(root, driver):
    (root / "drivers").mkdir()
    driver.rename(root / "drivers/toa-uhd-build.so")


def package(args):
    root = args.out.resolve()
    need(not root.is_relative_to(SRC) and re.fullmatch("[A-Za-z0-9._-]+", root.name), "use a new ASCII kit name outside source")
    archive = root.parent / (root.name + (".zip" if WIN else ".tar.gz"))
    digest = Path(str(archive) + ".sha256")
    need(not archive.exists() and not digest.exists(), "existing package")
    root.mkdir(parents=True, exist_ok=False)
    cache = (args.build / "CMakeCache.txt").read_text(encoding="utf-8")
    version = re.search(r"CMAKE_PROJECT_VERSION:STATIC=([.0-9]+)", cache)
    need(version and "TOA_ANALYSIS:BOOL=OFF" in cache and "TOA_GUI:BOOL=ON" in cache
         and "TOA_UHD:BOOL=ON" in cache and "CMAKE_BUILD_TYPE:STRING=Release" in cache,
         "need an isolated acquisition Release build with GUI and UHD")
    # Some Windows binutils cannot round-trip Unicode absolute paths. Invoke
    # strip with filenames local to the newly installed bin/ directory.
    subprocess.run(["cmake", "--install", args.build, "--prefix", root, *([] if WIN else ["--strip"])],
                   check=True, stdout=subprocess.DEVNULL)
    allowed = {"toa-capture", "toa-lab", "toa-pair", "toa-uhd"}
    need({p.stem for p in (root / "bin").iterdir() if p.is_file()} == allowed, "unexpected installed binary")
    if WIN:
        for binary in sorted((root / "bin").iterdir()):
            if binary.is_file():
                subprocess.run([args.mingw / "bin/strip.exe", "--strip-all", binary.name],
                               cwd=root / "bin", check=True)
    add_sources(root / "source")
    info = windows(root, args) if WIN else linux(root, args)
    if args.data:
        data = args.data.resolve(strict=True)
        helper = data / ("toa-data.exe" if WIN else "toa-data")
        need(helper.is_file() and (data / "notices/python.txt").is_file(), "missing portable data CLI")
        version_info = json.loads((data / "versions.json").read_bytes())
        expected = {n:sha(SRC / "data" / n) for n in SOURCE["data"].split() if n.endswith(".py")}
        need(version_info["sources"] == expected, "data CLI is out of date")
        for path in data.rglob("*"):
            if path.is_symlink():
                need(path.resolve().is_relative_to(data) and path.is_file(), "unexpected data tool link")
        shutil.copytree(data, root / "bin/data")
        info["data_cli"] = version_info["versions"]
    (root / "bin/qt.conf").write_text("[Paths]\nPrefix=..\nPlugins=plugins\n", encoding="ascii")
    ceiling = re.search(r"TOA_TX_HARD_LIMIT:STRING=(\d+)", cache)
    need(ceiling, "missing build limit")
    info.update(schema="toa-acquisition-kit/v1", version=version[1], scope="acquisition-and-conversion",
                build_tx_limit_s=int(ceiling[1]), packaging_revision=2)
    (root / "kit.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    rows = []
    for file in sorted(root.rglob("*")):
        need(not file.is_symlink(), "symbolic links are not portable")
        if file.is_file():
            path = file.relative_to(root).as_posix()
            need(file.suffix.lower() not in {".c16", ".pem", ".ppk", ".key", ".pfx", ".pyc", ".log"},
                 f"unexpected asset {path}")
            rows.append(f"{sha(file)}  {path}\n")
    (root / "SHA256SUMS").write_text("".join(rows), encoding="utf-8", newline="\n")
    if WIN:
        with zipfile.ZipFile(archive, "x", zipfile.ZIP_DEFLATED, compresslevel=6) as out:
            for f in sorted(root.rglob("*")):
                if f.is_file():
                    out.write(f, f.relative_to(root.parent).as_posix())
    else:
        with tarfile.open(archive, "x:gz", compresslevel=6) as out:
            for file in sorted(root.rglob("*")):
                if file.is_file():
                    item = out.gettarinfo(str(file), arcname=file.relative_to(root.parent).as_posix())
                    item.uid = item.gid = 0
                    item.uname = item.gname = ""
                    program = (file.parent == root / "bin" and file.suffix == "") or file == root / "bin/data/toa-data"
                    item.mode = 0o755 if program else 0o644
                    with file.open("rb") as src:
                        out.addfile(item, src)
    result = f"{sha(archive)}  {archive.name}\n"
    digest.write_text(result, encoding="ascii", newline="\n")
    print(len(rows), "files", archive.stat().st_size, "bytes", result.strip())


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for opt in ("build", "out", "qt"):
        p.add_argument("--"+opt, type=Path, required=True)
    p.add_argument("--mingw", type=Path)
    p.add_argument("--qt-source", type=Path)
    p.add_argument("--data", type=Path, help="Optional one-directory build from freeze.py")
    p.add_argument("--native-driver", type=Path)
    p.add_argument("--driver-sha256")
    package(p.parse_args())
