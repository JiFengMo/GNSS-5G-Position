"""Freeze only the public data CLI. Run inside a separate Python 3.11+ build environment."""
from pathlib import Path
import argparse
import hashlib
import importlib.metadata as md
import json
import os
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def build(out):
    if out.is_relative_to(ROOT):
        raise ValueError("choose a new build directory outside the source")
    out.mkdir(parents=True,exist_ok=False)
    entry = ROOT/"data/toa_data.py"
    env = dict(os.environ, PYINSTALLER_CONFIG_DIR=str(out/"cache"), PYTHONDONTWRITEBYTECODE="1")
    cmd = [sys.executable, "-B", "-m", "PyInstaller", "--onedir", "--noupx",
           "--log-level", "WARN", "--name", "toa-data", "--specpath", str(out),
           "--distpath", str(out/"dist"), "--workpath", str(out/"work")]
    for module in ("PySide6", "PyQt5", "PyQt6", "pycrate", "matplotlib", "pytest",
                   "IPython", "tkinter", "pandas", "notebook", "sympy"):
        cmd.extend(["--exclude-module",module])
    subprocess.run([*cmd,str(entry)], cwd=out, env=env, check=True)
    dst = out/"dist/toa-data"
    version = {"python":sys.version.split()[0]}
    notes = dst/"notices"
    notes.mkdir()
    system_license = (Path(sys.base_prefix)/"LICENSE.txt" if os.name == "nt"
                      else Path("/usr/share/doc/libpython"+str(sys.version_info.major)+"."+
                                str(sys.version_info.minor)+"-stdlib/copyright"))
    shutil.copyfile(system_license, notes/"python.txt")
    for name in ("numpy","scipy","h5py","pyinstaller","packaging"):
        dist = md.distribution(name)
        version[name] = dist.version
        for f in dist.files:
            if not f.name.lower().startswith(("license","copying","notice")) or ".." in f.parts:
                continue
            src = Path(f.locate())
            if src.is_file():
                target = notes/name/f
                target.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(src, target)
    source = {f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in (ROOT/"data").glob("*.py")}
    (dst/"versions.json").write_text(json.dumps(dict(versions=version, sources=source),indent=2),
                                     encoding="utf-8")
    binary = dst/("toa-data.exe" if os.name == "nt" else "toa-data")
    subprocess.run([str(binary),"--help"],check=True,timeout=30,env=env)
    bad = subprocess.run([str(binary),"convert","unused","中文参数","unused"],capture_output=True,
                         timeout=30,env=dict(env,PYTHONIOENCODING="ascii"))
    if bad.returncode!=2 or "中文参数" not in bad.stderr.decode("utf8"):
        raise ValueError("missing UTF-8 diagnostics")
    print(json.dumps(version),flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output",type=Path)
    build(p.parse_args().output.resolve())
