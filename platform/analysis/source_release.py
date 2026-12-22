"""Create an INTERNAL source-only archive with the offline, tested build inputs.
No git commands, IQ, private lab settings, keys, logs or network access.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

BASE = Path(__file__).resolve().parents[2]
HERE = BASE/"platform/analysis"
FFTW = "fftw-3.3.10.tar.gz"
FFTW_HASH = "56c932549852cddcfafdab3820b0200c7742675be92179e59e6215b340e26467"
LIST = "source-release-files.txt"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fetch(base: Path, name: str) -> bytes:
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or p.as_posix()!=name or any(
            c in name for c in "\\:\r\n\0") or not name:
        raise ValueError("invalid source path")
    base = base.resolve(strict=True)
    path = base/p
    if path.resolve(strict=True)!=path or not path.is_file() or path.stat().st_size>32*1024*1024:
        raise ValueError("only regular local source files are accepted")
    return path.read_bytes()


def sources(pocket: Path, fftw: Path):
    index = fetch(HERE,LIST)
    names = index.decode("utf8").splitlines()
    if names!=sorted(set(names)) or len(names)!=len(set(n.casefold() for n in names)):
        raise ValueError("source file list must be unambiguous")
    files = {}
    for name in names:
        if not name.startswith(("src/","platform/","ui/")):
            raise ValueError(f"unexpected source file {name}")
        files[name] = fetch(BASE,name)
    if files["platform/analysis/"+LIST]!=index:
        raise ValueError("source list changed during collection")
    known = json.loads(files["platform/analysis/pocket.lock.json"])
    for name,digest in known["files"].items():
        raw = fetch(pocket,name)
        if sha(raw)!=digest:
            raw = raw.replace(b"\r\n", b"\n")
        if sha(raw)!=digest:
            raise ValueError("PocketSDR source mismatch: "+name)
        files["vendor/pocketsdr/"+name] = raw
    raw = fetch(fftw.parent,fftw.name)
    if sha(raw)!=FFTW_HASH:
        raise ValueError("unexpected FFTW archive")
    files["vendor/"+FFTW] = raw
    guide = files["platform/analysis/BUILD.md"].decode("utf8")
    for old,new in (("README.md","platform/analysis/README.md"),
                    ("../docs/operations.md","platform/docs/operations.md"),
                    (LIST,"platform/analysis/"+LIST)):
        guide = guide.replace("]("+old+")","]("+new+")")
    files["BUILD.md"] = guide.encode("utf8")
    for name in names:
        if sha(files[name])!=sha(fetch(BASE,name)):
            raise ValueError("source changed: "+name)
    return files


def pack(files, archive: Path):
    companion = archive.with_name(archive.name+".sha256")
    if archive.suffix!=".zip" or not archive.stem or companion.exists() or archive.exists():
        raise ValueError("supply a new private .zip path")
    archive.parent.mkdir(parents=True,exist_ok=True)
    if archive.parent.resolve().is_relative_to(BASE/"platform"):
        raise ValueError("keep products outside the source directory")
    body = dict(files)
    body["SHA256SUMS"] = "".join(f"{sha(data)}  {name}\n" for name,data in sorted(files.items())).encode()
    prefix = archive.stem+"/"
    with ZipFile(archive,"x") as z:
        for name,data in sorted(body.items()):
            entry = ZipInfo(prefix+name,date_time=(1980,1,1,0,0,0))
            entry.create_system = 3
            entry.external_attr = 0o100644<<16
            z.writestr(entry,data,compress_type=ZIP_DEFLATED,compresslevel=6)
    with ZipFile(archive) as z:
        if len(z.infolist())!=len(body) or any(z.read(prefix+name)!=data for name,data in body.items()):
            raise ValueError("archive verification failed")
    final = sha(archive.read_bytes())
    with companion.open("x",encoding="utf8",newline="\n") as f:
        f.write(f"{final}  {archive.name}\n")
    return dict(archive=archive.name,files=len(files),sha256=final,
                manifest=sha(body["SHA256SUMS"]),bytes=archive.stat().st_size)


if __name__=="__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pocket",required=True,type=Path)
    p.add_argument("--fftw",required=True,type=Path)
    p.add_argument("--out",required=True,type=Path)
    a = p.parse_args()
    print(json.dumps(pack(sources(a.pocket,a.fftw),a.out)))
