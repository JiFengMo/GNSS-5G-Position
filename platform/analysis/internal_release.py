"""Seal an already built, local-only offline workbench. Never mix it with A."""
from pathlib import Path
import argparse
import gzip
import json
import os
import shutil
import tarfile
import zipfile

from internal_build import BASE, HERE, FILES, PROGRAMS, PRODUCT, LIBS
from verify_research_kit import regular_tree, require, sha, verify

EXAMPLES = ("batch", "static-3d", "circle-3d", "circle-2d", "circle-weight", "circle-mask")
UNIX_LIBS = ("libQt6Core.so.6","libb2.so.1","libdouble-conversion.so.3","libpcre2-16.so.0","libfftw3.so.3")
EXCLUDE = {".bin",".sc16",".wav",".pem",".key",".log",".ini",".iq",".jsonl",".h5",".mat",".npy",
           ".npz",".pcap",".pfx",".sqlite",".sqlite3",".sigmf-data",".sigmf-meta",".kml",".gpx",".dat"}


def validate(folder, target):
    tree = regular_tree(folder)
    win = target=="win64"
    ext = ".exe" if win else ""
    entry = PRODUCT+ext
    require({name.split("/")[0] for name in tree}==
            {"notices","kernels","research","_internal","kernels.json","versions.json",entry},
            "unexpected build tree")
    require(entry in tree and "kernels.json" in tree and "versions.json" in tree, "incomplete program")
    parts = json.loads(tree["kernels.json"].read_bytes())
    expected = {"research/"+f for f in FILES}
    expected.update("kernels/"+k+ext for k in PROGRAMS)
    expected.update("kernels/"+lib for lib in (LIBS if win else UNIX_LIBS))
    require(set(parts)==expected=={n for n in tree if n.split("/")[0] in ("research","kernels")},
            "unexpected program modules")
    for name,value in parts.items():
        require(sha(tree[name])==value,"stale kernel: "+name)
        if name.startswith("research/"):
            require(sha(BASE/name.removeprefix("research/"))==value,"rebuild changed Python: "+name)
    lock = json.loads((HERE/"pocket.lock.json").read_bytes())
    versions = json.loads(tree["versions.json"].read_bytes())
    require(versions["pocketsdr"]==lock["commit"] and versions["fftw"]=="3.3.10",
            "check external sources")
    for name,p in tree.items():
        require(p.suffix.lower() not in EXCLUDE and p.name.lower() not in
                ("id_rsa","id_ed25519","authorized_keys","known_hosts","capture.json","pair.json","handoff.json",
                 "plan.json","receipt.json","settings.json","config.json","toa-uhd.dll","toa-uhd.so"),
                "unexpected content: "+name)
        if p.suffix.lower()==".csv":
            require(name.startswith("_internal/pyqtgraph/colors/maps/"), "unexpected CSV")
    return tree,entry


def copy_file(p,q):
    q.parent.mkdir(parents=True,exist_ok=True)
    with p.open("rb") as src, q.open("xb") as dst:
        shutil.copyfileobj(src,dst,length=1024*1024)
    require(sha(p)==sha(q),"copy mismatch")


def mode(name):
    return 0o755 if name in {PRODUCT,*("kernels/"+x for x in PROGRAMS)} else 0o644


def pack(folder,archive,win):
    tree = regular_tree(folder)
    if win:
        with zipfile.ZipFile(archive,"x",zipfile.ZIP_DEFLATED,compresslevel=6) as out:
            for name,p in tree.items():
                info = zipfile.ZipInfo(folder.name+"/"+name)
                info.create_system = 3
                info.external_attr = 0o100644<<16
                info.compress_type = zipfile.ZIP_DEFLATED
                with p.open("rb") as src, out.open(info,"w") as dst:
                    shutil.copyfileobj(src,dst,1024*1024)
    else:
        with archive.open("xb") as dest, gzip.GzipFile(filename="",fileobj=dest,mode="wb",
             mtime=0,compresslevel=6) as gz, tarfile.open(mode="w",fileobj=gz) as out:
            for name,p in tree.items():
                info = tarfile.TarInfo(folder.name+"/"+name)
                info.size = p.stat().st_size
                info.mode = mode(name)
                with p.open("rb") as src:
                    out.addfile(info,src)


def release(src,out,target):
    win = target=="win64"
    tree,entry = validate(src,target)
    folder = out/(PRODUCT+"-"+target)
    archive = out/(folder.name+(".zip" if win else ".tar.gz"))
    digest_path = out/(archive.name+".sha256")
    require(not out.is_relative_to(src) and not out.is_relative_to(BASE/"platform") and
            out.name.lower()!="a" and not any(p.exists() for p in (folder,archive,digest_path)),
            "use a new private location")
    folder.mkdir(parents=True)
    for name,p in tree.items():
        dest = folder/name
        copy_file(p,dest)
        if not win and os.name!="nt":
            dest.chmod(mode(name))
    for name in ("README.md","verify_research_kit.py",*("examples/"+x+".json" for x in EXAMPLES)):
        copy_file(HERE/name,folder/name)
    files = regular_tree(folder)
    meta = dict(format="toa-research-private/v1",target=target,entry=entry,
                files=len(files)+1,offline_only=True,scope="internal_only",kernels_sha256=sha(folder/"kernels.json"))
    with (folder/"PACKAGE.json").open("x",encoding="utf-8",newline="\n") as f:
        json.dump(meta,f,indent=2)
        f.write("\n")
    files = regular_tree(folder)
    with (folder/"SHA256SUMS").open("x",encoding="utf-8",newline="\n") as f:
        for name,p in files.items():
            f.write(sha(p)+"  "+name+"\n")
    manifest = verify(folder)
    pack(folder,archive,win)
    verify(folder,manifest["manifest_sha256"])
    digest = sha(archive)
    with digest_path.open("x",encoding="utf-8",newline="\n") as f:
        f.write(digest+"  "+archive.name+"\n")
    return dict(**manifest,archive=archive.name,bytes=archive.stat().st_size,sha256=digest)


if __name__=="__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("src", type=Path, help="trusted local PyInstaller dist/ToA-Research")
    p.add_argument("out", type=Path, help="private distribution root")
    p.add_argument("--target",required=True,choices=("win64","ubuntu24"))
    a = p.parse_args()
    print(json.dumps(release(a.src.resolve(strict=True),a.out.resolve(),a.target)))
