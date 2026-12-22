"""Verify the unpacked acquisition kit. Explicit --simulate runs a no-radio GUI test."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def require(value, name):
    if not value:
        raise ValueError(name)


def verify(root):
    root = root.resolve(strict=True)
    expected = {}
    for row in (root/"SHA256SUMS").read_text(encoding="utf-8").splitlines():
        digest, name = row.split("  ", 1)
        file = root/name
        require(file.resolve(strict=True).is_relative_to(root) and name not in expected, "bad path")
        require(not file.is_symlink() and file.is_file(), name)
        with file.open("rb") as f:
            require(hashlib.file_digest(f, "sha256").hexdigest() == digest, "modified " + name)
        expected[name] = digest
    for folder in ("bin", "drivers", "lib", "plugins", "source", "licenses"):
        for p in (root/folder).rglob("*"):
            require(not p.is_symlink(), str(p))
            if p.is_file():
                require(p.relative_to(root).as_posix() in expected, "unlisted file " + str(p))
    for key in ("source/distribution/release.py","kit.json","bin/qt.conf","README.md"):
        require(key in expected, "missing " + key)
    info = json.loads((root/"kit.json").read_bytes())
    require(info["schema"] == "toa-acquisition-kit/v1", "unknown package")
    print("Verified", len(expected), "files", info["host"], info["version"], info["uhd"], flush=True)


def exercise_exports(root, env, tmp, ext):
    tool = root/"bin/data"/("toa-data"+ext)
    if not json.loads((root/"kit.json").read_bytes()).get("data_cli"):
        return
    require(tool.is_file(), "missing packaged conversion command")
    capture = root/"bin"/("toa-capture"+ext)
    target = Path(tmp).resolve()/"采集验证"
    result = json.loads(subprocess.check_output([capture,"run","--source","sim","--profile","gnss-l1",
        "--role","terminal","--duration",".13","--volume-mib","1","--drop-at","650000",
        "--drop-samples","321","--out",target,"--fast"],env=env,cwd=tmp,timeout=45).splitlines()[-1])
    folder = Path(result["folder"]).resolve(strict=True)
    require(folder.is_relative_to(target) and result["source"]=="sim", "unexpected capture")
    manifest = json.loads((folder/"capture.json").read_bytes())
    require(len(manifest["parts"])==9 and int(manifest["samples"])==2127519, "unexpected IQ fixture")
    for name in ("matlab","hdf5","sigmf"):
        dest = Path(tmp).resolve()/("格式验证 "+name)
        data = json.loads(subprocess.check_output([tool,"convert",folder,name,dest],
                                                env=env,cwd=tmp,timeout=60))
        index = json.loads((dest/"index.json").read_bytes())
        require(data["checked_against_all_volume_hashes"] and data["run_id"]==manifest["run_id"]
                and index["format"]==name and index["samples"]==2127519 and not index["full_coverage"]
                and index["known_lost_samples"]==321 and len(index["segments"])==2
                and index["segments"][1]["lost_before"]==321, "incorrect segmented export: "+name)
        print("Verified",name,"9 IQ volumes, 2 segments, 321 missing samples",flush=True)


def exercise(root, work):
    # Restrict PATH and remove inherited build-environment paths, so missing
    # Qt plugins or compiler runtimes cannot hide on developer machines.
    ext = ".exe" if os.name == "nt" else ""
    env = {k:v for k,v in os.environ.items() if not k.startswith(("QT_", "QML", "LD_", "PYTHON"))}
    env["PATH"] = (os.pathsep.join(str(Path(env["SYSTEMROOT"]) / s) for s in ("System32", ""))
                   if ext else "/usr/bin:/bin")
    with tempfile.TemporaryDirectory(dir=work, prefix="toa-kit-") as tmp:
        env.update(TEMP=tmp, TMP=tmp, TMPDIR=tmp)
        for app in ("toa-capture","toa-pair","toa-lab"):
            exe = root / "bin" / (app + ext)
            require(exe.is_file(), "missing " + str(exe))
        capture = root/"bin"/("toa-capture"+ext)
        doc = json.loads(subprocess.check_output([capture, "devices"], cwd=tmp, env=env, timeout=15))
        require(not doc["physical"] and doc["source"] == "sim", "devices")
        subprocess.run([sys.executable, "-I", "-B", root/"source/tests/check_gui.py",
                        root/"bin"/("toa-lab"+ext)], check=True, timeout=180, cwd=tmp, env=env)
        print("Offline desktop, paired and standalone simulations passed", flush=True)
        exercise_exports(root,env,tmp,ext)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path, nargs="?", default=Path(__file__).resolve().parents[2])
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument("--work", type=Path, help="Existing local directory with space above the reserve")
    opts = parser.parse_args()
    kit = opts.kit.resolve(strict=True)
    verify(kit)
    if opts.simulate:
        exercise(kit, opts.work)
