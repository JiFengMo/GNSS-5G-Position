"""Create or review a local raw-data handoff. No uploads, credentials or analysis output."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys

from audit import Pair, file, native_check
from recording import Recording, ensure, read_json, save_new, sha256
from timeline import timeline

SCHEMA = "toa-lab-raw-handoff/v1"
PAIR_FILES = ("pair.json","pair-events.jsonl","base.stderr.log","terminal.stderr.log")
COMMON = {"events.jsonl","gain.csv","plan.json"}
TX_FILES = COMMON | {"oai.json","rf-bursts.csv","tx.csv","srs.c16"}
RX_FILES = COMMON | {"blocks.csv","levels.csv","transport.csv"}
CHECK = re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|[\"'](?:identity_file|password|access_token)[\"']\s*:",re.I)
RESERVE = 50_000_000_000


def local(path):
    result = Path(path).resolve(strict=True)
    ensure(not result.as_posix().startswith("//"), "use local data")
    return result


def copy_exact(src, dest, expected):
    """Do not blindly copy any unindexed sidecars, attributes or symlinks."""
    dest.parent.mkdir(parents=True,exist_ok=True)
    digest = hashlib.sha256()
    total = 0
    with src.open("rb") as f, dest.open("xb") as g:
        while block := f.read(4 << 20):
            digest.update(block)
            ensure(g.write(block)==len(block), "short write")
            total += len(block)
            if total % (256 << 20) == 0:
                ensure(shutil.disk_usage(dest.parent).free >= RESERVE + (8 << 20), "storage reserve")
        g.flush()
        os.fsync(g.fileno())
    ensure(total==expected["bytes"] and digest.hexdigest()==expected["sha256"]==sha256(dest),
           "source changed or copied bytes differ from manifest")


class Contents:
    def __init__(self):
        self.files = {}
        self.sources = {}
        self.runs = {}
        self.folders = set()

    def add(self,role,folder,name,digest=None):
        path = file(folder,name)
        self.folders.add(folder)
        key = role+"/"+name
        ensure(key not in self.files, "duplicate handoff path")
        if not name.endswith(".c16"):
            # A guard against obvious private material in text logs. Original
            # paths, serials, notes and stderr still require recipient review.
            tail = b""
            with path.open("rb") as f:
                while block := f.read(1<<20):
                    combined = tail + block
                    ensure(not CHECK.search(combined), "review sensitive metadata before handoff")
                    tail = combined[-128:]
        self.files[key] = dict(bytes=path.stat().st_size,sha256=digest or sha256(path))
        self.sources[key] = path

    def endpoint(self,role,path,meta):
        folder = local(path)
        tx = meta["direction"]=="tx"
        ensure(meta["direction"] in ("rx","tx") and COMMON <= set(meta["files"]) <=
               (TX_FILES if tx else RX_FILES), "unknown sidecar")
        self.add(role,folder,"capture.json")
        for name,digest in meta["files"].items():
            ensure(re.fullmatch("[a-f0-9]{64}",digest) and sha256(file(folder,name))==digest,
                   "changed sidecar "+name)
            self.add(role,folder,name,digest)
        if not tx:
            for i,part in enumerate(meta["parts"]):
                ensure(part["file"]==f"iq-{i:06d}.c16","unexpected recording part")
                self.add(role,folder,part["file"],part["sha256"])
        plan = read_json(folder/"plan.json")
        self.runs[role] = {k:meta[k] for k in ("direction","source","run_id","link_id","state","released")}
        self.runs[role].update(profile=plan["template"]["id"],physical=plan["physical"],
                               full_coverage=meta.get("full_coverage") if not tx else None,
                               samples=meta.get("samples") if not tx else None)

    def describe(self):
        return dict(schema=SCHEMA,runs=self.runs,files=self.files,
                    bytes=sum(v["bytes"] for v in self.files.values()))


def plan(*, capture=None, pair=None, rx=None, tx=None, joint=None):
    ensure(sum(v is not None for v in (rx,tx,pair))==1, "expected one type of handoff")
    info = Contents()
    combined, record, satellite, link, timing = None,None,None,None,None
    if pair:
        combined = Pair(*map(local,pair),capture)
        for role,endpoint in combined.sides.items():
            info.endpoint(role,endpoint.path,endpoint.capture)
        for name in PAIR_FILES:
            if name.endswith(".log") and not (combined.path/name).exists():
                continue
            info.add("pair",combined.path,name)
    elif rx:
        record = Recording(local(rx))
        info.endpoint("rx",record.path,record.manifest)
    elif tx:
        ensure(not joint, "add the two sides of a joint uplink")
        path = local(tx)
        summary = native_check(capture,path)
        meta = read_json(path/"capture.json")
        ensure(meta["run_id"]==summary["run_id"] and meta["direction"]=="tx", "wrong transmitter")
        info.endpoint("tx",path,meta)
    if joint:
        satellite = Recording(local(joint[0]))
        link = local(joint[1])
        ensure(link.name=="time-link.json" and not Path(joint[1]).is_symlink(), "select time-link.json")
        info.endpoint("gnss",satellite.path,satellite.manifest)
        info.add("joint",link.parent,link.name)
        if (link.parent/"association.json").is_file():
            start = read_json(file(link.parent,"association.json"))
            end = read_json(link)
            ensure(all(start[k]==end[k] for k in ("link_5g","link_gnss","gnss_master_hz",
                       "terminal_master_hz","physical","schema")), "different joint recording")
            info.add("joint",link.parent,"association.json")
    if combined or record:
        timing = timeline(pair=combined,rx=record,satellite=satellite,association=link)
    return info,timing


def review(folder,capture,expected=None):
    folder = local(folder)
    name = file(folder,"handoff.json")
    digest = sha256(name)
    ensure(expected is None or digest == expected,"handoff receipt changed")
    data = read_json(name)
    ensure(data["schema"]==SCHEMA, "unknown handoff format")
    scopes = set(data["runs"])
    joint = None
    if "gnss" in scopes:
        joint = (folder/"gnss", folder/"joint/time-link.json")
        scopes.remove("gnss")
    if scopes == {"base","terminal"}:
        inputs = dict(pair=(folder/"pair",folder/"base",folder/"terminal"))
    else:
        ensure(scopes in ({"rx"},{"tx"}), "incorrect handoff roles")
        role = next(iter(scopes))
        inputs = {role:folder/role}
    actual = set()
    for item in folder.rglob("*"):
        ensure(not item.is_symlink() and item.resolve().is_relative_to(folder), "indirect path")
        if item.is_file():
            actual.add(item.relative_to(folder).as_posix())
    ensure(actual == set(data["files"]) | {"handoff.json"}, "unindexed or missing handoff files")
    info,timing = plan(capture=capture,joint=joint,**inputs)
    ensure(dict(info.describe(),timeline=timing)==data and sha256(name)==digest,
           "handoff integrity check failed")
    return dict(sha256=digest,bytes=data["bytes"],runs=data["runs"],files=len(actual),
                mapping_status=(timing or {}).get("mapping_status","not_requested"))


def fingerprint(info,timing):
    raw = json.dumps(dict(info.describe(),timeline=timing),sort_keys=True,allow_nan=False,
                     separators=(",",":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def create(out,info,timing):
    target = Path(out).resolve()
    ensure(not target.exists() and not target.as_posix().startswith("//")
           and not any(target.is_relative_to(source) for source in info.folders),
           "choose a new, local destination outside all trial directories")
    target.parent.mkdir(parents=True,exist_ok=True)
    data = info.describe()
    ensure(shutil.disk_usage(target.parent).free >= data["bytes"]+RESERVE+(128<<20),
           "raw copy would violate storage reserve")
    target.mkdir()
    for key,meta in data["files"].items():
        copy_exact(info.sources[key],target/key,meta)
    ensure(shutil.disk_usage(target).free >= RESERVE+(8<<20), "storage reserve")
    receipt = target/"handoff.json"
    save_new(receipt,dict(data,timeline=timing))
    return sha256(receipt)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--pair",type=Path,nargs=3,metavar=("PAIR","BASE","TERMINAL"))
    g.add_argument("--rx",type=Path)
    g.add_argument("--tx",type=Path)
    g.add_argument("--review",type=Path)
    p.add_argument("--joint",type=Path,nargs=2,metavar=("GNSS","TIME_LINK"))
    p.add_argument("--sha256",help="independently retained receipt digest to check during review")
    p.add_argument("--capture",type=Path,default=Path(__file__).resolve().parents[2]/"bin"/
                   ("toa-capture.exe" if os.name=="nt" else "toa-capture"))
    p.add_argument("--out",type=Path,help="new directory; omit to inspect without copying")
    p.add_argument("--expect",help="verify a previously inspected inventory before copying")
    p.add_argument("--brief",action="store_true",help="print only summary information")
    args = p.parse_args()
    if args.review:
        ensure(not args.out and not args.joint and not args.expect, "review is read-only")
        result = review(args.review,args.capture,args.sha256)
    else:
        ensure(args.sha256 is None,"use --sha256 with --review")
        info,timing = plan(capture=args.capture,pair=args.pair,rx=args.rx,tx=args.tx,joint=args.joint)
        inventory = fingerprint(info,timing)
        ensure(not args.expect or args.expect == inventory, "input changed since preview")
        if args.out:
            digest = create(args.out,info,timing)
            result = review(args.out,args.capture,digest)
        else:
            result = info.describe()
            result["preview"] = True
            result["inventory"] = inventory
            result["mapping_status"] = (timing or {}).get("mapping_status","not_requested")
            if args.brief:
                result["files"] = len(info.files)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=="__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(str(exc),file=sys.stderr)
        raise SystemExit(2)
