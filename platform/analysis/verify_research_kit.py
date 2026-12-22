"""Read-only manifest check for an unpacked private research bundle. Python 3.11+."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath


def sha(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def require(test, why):
    if not test:
        raise ValueError(why)


def regular_tree(folder):
    base = Path(folder).resolve(strict=True)
    files = {}
    seen = set()
    for p in sorted(base.rglob("*")):
        name = p.relative_to(base).as_posix()
        require(not p.is_symlink() and p.resolve(strict=True)==p and not
                getattr(p, "is_junction", lambda:False)(), "unexpected link: "+name)
        require(not any(ch in name for ch in "\0\r\n\\:") and name.casefold() not in seen,
                "ambiguous filename: "+name)
        seen.add(name.casefold())
        if not p.is_dir():
            require(p.is_file(), "unsupported entry: "+name)
            files[name] = p
    return files


def verify(folder, checksum=None):
    files = regular_tree(folder)
    index = files.pop("SHA256SUMS")
    before = sha(index)
    require(checksum is None or before==checksum.lower(),"SHA256SUMS digest mismatch")
    inventory = {}
    for row in index.read_text("utf-8").splitlines():
        digest, name = row.split("  ", 1)
        require(name not in inventory and PurePosixPath(name).as_posix()==name, "ambiguous path: "+name)
        inventory[name] = digest
    require(files.keys()==inventory.keys(), "missing or extra files: "+str(files.keys()^inventory.keys()))
    for name, path in files.items():
        require(sha(path)==inventory[name],"changed file: "+name)
    meta = json.loads(files["PACKAGE.json"].read_bytes())
    require(meta["format"]=="toa-research-private/v1" and meta["offline_only"] is True and
            meta["entry"] in files and meta["files"]==len(files), "unexpected product")
    require(sha(index)==before,"manifest changed during verification")
    return {"files":len(files),"manifest_sha256":before,"target":meta["target"],"entry":meta["entry"]}


if __name__=="__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sha256",help="independently retained SHA-256 of SHA256SUMS")
    args = p.parse_args()
    print(json.dumps(verify(Path(__file__).resolve().parent,args.sha256)))
