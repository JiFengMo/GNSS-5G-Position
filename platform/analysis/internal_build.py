"""Build the separate private Windows or Ubuntu workbench from a trusted local tree. Not for redistribution."""
from pathlib import Path
import argparse
import ast
import hashlib
import importlib.metadata as md
import json
import os
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
BASE = HERE.parents[1]
PRODUCT = "ToA-Research"
PY = """analyze artifacts b1c_analysis broadcast_ui calibration calibration_ui campaign_report capture_coverage
constellations coordinates desk downlink gnss_engine gnss_ui independent intake intake_ui joint_position
l1_analysis l1_engine repeat_review
match_ranges measurement offline_ui position_ui ssb stations view_delay workbench""".split()
FILES = (["platform/analysis/"+name+".py" for name in PY]+
         ["platform/analysis/phase_ssb.h","platform/acquisition/check.xpm",
          "platform/analysis/campaign.html","platform/analysis/campaign.js",
          "platform/data/recording.py","platform/data/audit.py","platform/data/timeline.py","platform/data/deliver.py",
          "ui/pps_pair.py","ui/uhd_iq.py","src/fusion/tools/fuse_epochs.py"]+
         ["src/5G/tools/"+name+".py" for name in
          ("nr_bandwidth","prs20/ssb_view","prs20/estimate","prs_one_way","srs_ul20/ul_profile",
           "srs_ul20/estimate_ul","toa_estimators","decode_sib1_rach","prach_occasion")])
PROGRAMS = ("toa-position","toa-capture","toa-b1c-stream","toa-l1","replay_toa_iq")
LIBS = ("Qt6Core.dll","libgcc_s_seh-1.dll","libstdc++-6.dll","libwinpthread-1.dll")
PACKAGES = ("numpy","pyqtgraph","PySide6_Essentials","shiboken6","pycrate","pyinstaller",
            "packaging","colorama")


def imports():
    # Keep Python files on disk for version binding in every result.
    names = {"numpy","pyqtgraph","PySide6.QtCore","PySide6.QtGui",
             "PySide6.QtWidgets","pycrate_asn1dir.RRCNR","pycrate_asn1rt.err",
             "pycrate_core.charpy"}
    for name in FILES:
        if not name.endswith(".py"):
            continue
        for node in ast.walk(ast.parse((BASE/name).read_text("utf-8-sig"))):
            if isinstance(node,ast.Import):
                modules = [a.name for a in node.names]
            elif isinstance(node,ast.ImportFrom) and node.module:
                modules = [node.module]
            else:
                continue
            names.update(m for m in modules if m.split(".")[0] in sys.stdlib_module_names)
    return sorted(names)


def install(src, dest):
    dest.parent.mkdir(exist_ok=True,parents=True)
    if dest.exists():
        raise FileExistsError(dest)
    shutil.copyfile(src,dest)


def notices(target):
    versions = dict(python=sys.version.split()[0])
    license_file = (Path(sys.base_prefix)/"LICENSE.txt" if os.name=="nt" else
                    Path(f"/usr/share/doc/libpython{sys.version_info.major}.{sys.version_info.minor}-stdlib/copyright"))
    install(license_file,target/"python.txt")
    for name in PACKAGES:
        package = md.distribution(name)
        versions[name] = package.version
        for f in package.files:
            if (f.name.lower().startswith(("license","notice","copying")) and ".." not in f.parts
                    and Path(f.locate()).is_file()):
                install(f.locate(),target/name/f)
    return versions


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def native_notices(dst,qt,pocket,fftw):
    lock = json.loads((HERE/"pocket.lock.json").read_bytes())
    target = dst/"notices"
    for name in ("LICENSE.txt","lib/RTKLIB/readme.txt","lib/pocketfft/LICENSE.md"):
        src = pocket/name
        if digest(src)!=lock["files"][name]:
            raise ValueError("different external license file: "+name)
        install(src,target/"PocketSDR"/name)
    install(HERE/"pocket.lock.json",target/"PocketSDR"/"pocket.lock.json")
    for name in ("COPYING","COPYRIGHT","AUTHORS","README"):
        install(fftw/name,target/"fftw"/name)
    bundles = ("mingw","qt") if os.name=="nt" else ("ubuntu",)
    for lib in bundles:
        src = qt.parent/"licenses"/lib
        if not src.is_dir():
            raise FileNotFoundError(src)
        for f in src.rglob("*"):
            if f.is_file():
                install(f,target/lib/f.relative_to(src))
    return {"pocketsdr":lock["commit"],"fftw":"3.3.10","rtklib":"PocketSDR vendored"}


def xcb_deps(dst,qt,sysroot,env):
    """Complete the Qt/X11 dependencies for an offline Ubuntu Desktop install."""
    rt = dst/"_internal"
    for name in ("libxcb-icccm.so.4","libxcb-image.so.0","libxcb-keysyms.so.1",
                 "libxcb-render-util.so.0","libxcb-util.so.1","libxcb-xkb.so.1",
                 "libxkbcommon-x11.so.0","libOpenGL.so.0","libxcb-cursor.so.0"):
        if not (rt/name).exists():
            src = qt/name if name!="libxcb-cursor.so.0" else sysroot/"usr/lib/x86_64-linux-gnu"/name
            install(src,rt/name)
    copyright = sysroot/"usr/share/doc/libxcb-cursor0/copyright"
    if not copyright.is_file():
        copyright = Path("/usr/share/doc/libxcb-cursor0/copyright")
    install(copyright,dst/"notices/ubuntu/libxcb-cursor0.txt")
    for plugin in ("libqxcb.so","libqoffscreen.so"):
        details = subprocess.check_output(
            ["ldd",rt/"PySide6/Qt/plugins/platforms"/plugin],
            env=dict(env,LD_LIBRARY_PATH=str(rt)),text=True)
        if "not found" in details:
            raise ValueError(details)


def build(out, native, qt, pocket, fftw, sysroot=Path("/")):
    win = os.name=="nt"
    if not (win or sys.platform=="linux") or out.is_relative_to(BASE/"platform"):
        raise ValueError("build on Windows or Linux to a fresh directory outside platform")
    flags = (native.parent/"CMakeCache.txt").read_text("utf-8").splitlines()
    for require in ("TOA_UHD:BOOL=OFF","TOA_ANALYSIS:BOOL=ON","TOA_B1C:BOOL=ON"):
        if require not in flags:
            raise ValueError(f"offline native build must include {require}")
    out.mkdir(parents=True,exist_ok=False)
    cmd = [sys.executable,"-B","-m","PyInstaller","--onedir","--noupx","--clean",
           "--console","--log-level","WARN","--name",PRODUCT,
           "--specpath",str(out),"--distpath",str(out/"dist"),"--workpath",str(out/"work")]
    if win:
        cmd.extend(["--hide-console","hide-early"])
    for name in ("PyQt5","PyQt6","PySide2","matplotlib","tkinter","IPython","sympy",
                 "PIL","notebook","scipy","pandas","h5py","pytest","OpenGL","numba","PySide6.QtWebEngineCore"):
        cmd += ["--exclude-module",name]
    for name in imports():
        cmd += ["--hidden-import",name]
    cmd.append(str(HERE/"internal_entry.py"))
    env = dict(os.environ,PYTHONDONTWRITEBYTECODE="1",PYINSTALLER_CONFIG_DIR=str(out/"cache"))
    # PySide ships its own Qt. Keep the native Qt and the MinGW runtime separate.
    if win:
        env.update(PATH=os.pathsep.join((str(Path(sys.executable).parent),
                           str(Path(sys.base_prefix)),os.environ["SystemRoot"]+r"\System32",os.environ["SystemRoot"])))
        env.pop("PYTHONPATH",None)
    for key in ("PYTHONHOME","QT_PLUGIN_PATH","QML2_IMPORT_PATH","QT_QPA_PLATFORM_PLUGIN_PATH","LD_LIBRARY_PATH"):
        env.pop(key,None)
    subprocess.run(cmd,cwd=out,env=env,check=True)
    dst = out/"dist"/PRODUCT
    research, kernels = dst/"research",dst/"kernels"
    for name in FILES:
        install(BASE/name,research/name)
    suffix = ".exe" if win else ""
    for app in PROGRAMS:
        dest = kernels/(app+suffix)
        install(native/(app+suffix),dest)
        if not win:
            dest.chmod(0o755)
            info = subprocess.check_output(["readelf","-d",dest],text=True)
            if not any("(RPATH)" in line and "[$ORIGIN]" in line for line in info.splitlines()):
                raise ValueError("use -Wl,--disable-new-dtags and CMAKE_INSTALL_RPATH=$ORIGIN")
    if win:
        for name in LIBS:
            install(qt/name,kernels/name)
    else:
        for name in ("libQt6Core.so.6","libb2.so.1","libpcre2-16.so.0","libdouble-conversion.so.3"):
            install(qt/name,kernels/name)
        fftw_so = Path("/usr/lib/x86_64-linux-gnu/libfftw3.so.3")
        install(fftw_so,kernels/fftw_so.name)
        install(Path("/usr/share/doc/libfftw3-double3/copyright"),dst/"notices/fftw/ubuntu.txt")
        env.update(PATH="/usr/bin:/bin",QT_QPA_PLATFORM="offscreen",OPENBLAS_NUM_THREADS="1")
        env.pop("PYTHONPATH",None)
        xcb_deps(dst,qt,sysroot,env)
    index = {f.relative_to(dst).as_posix():digest(f) for d in (kernels,research)
             for f in sorted(d.rglob("*")) if f.is_file()}
    (dst/"kernels.json").write_text(json.dumps(index,indent=2),"utf-8")
    versions = notices(dst/"notices")
    versions.update(native_notices(dst,qt,pocket,fftw))
    (dst/"versions.json").write_text(json.dumps(versions,indent=2),"utf-8")
    subprocess.run([str(kernels/("toa-l1"+suffix)),"--self-test"],cwd=out,env=env,check=True,timeout=20)
    exe = str(dst/(PRODUCT+suffix))
    for args in (["--self-test"],["--snapshot",str(out/"overview.png")]):
        subprocess.run([exe,*args],cwd=out,env=env,check=True,timeout=150)
    demo = out/"demo 中文"
    cmd = [exe,"--tool","position","demo","--out",str(demo),"--arm","--blockage"]
    receipt = subprocess.check_output(cmd,cwd=out,env=dict(env,PYTHONIOENCODING="ascii"),timeout=150)
    doc = json.loads(receipt.decode("utf8"))
    if Path(doc["folder"]).resolve()!=demo.resolve() or doc["basis"]!="synthetic":
        raise ValueError("incorrect UTF-8 demo response")
    print(json.dumps(doc))
    print("private, offline only:",dst)


if __name__=="__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out",type=Path)
    p.add_argument("--native",type=Path,required=True)
    p.add_argument("--qt",type=Path,required=True,help="matching trusted native Qt + MinGW DLL directory")
    p.add_argument("--pocket",type=Path,required=True)
    p.add_argument("--fftw",type=Path,required=True)
    p.add_argument("--sysroot",type=Path,default=Path("/"),help="Ubuntu root with libxcb-cursor0")
    a = p.parse_args()
    build(a.out.resolve(),a.native.resolve(strict=True),a.qt.resolve(strict=True),
          a.pocket.resolve(strict=True),a.fftw.resolve(strict=True),a.sysroot.resolve())
