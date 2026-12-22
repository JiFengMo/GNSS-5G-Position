"""Open an A handoff offline. Its contents can never select an executable or a destination."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import sys

from artifacts import DATA, HERE, atomic_line, lines, code_versions, ensure, finish, job, read_json, save_new, sha256, verify
import analyze
import b1c_analysis
import l1_analysis
import joint_position
import deliver
from downlink import Search
from gnss_engine import Options

SCHEMA = "toa-internal-intake/v1"
RADIOS = ("prs20","prs40","ssb20","ssb40","srs20","srs40")
GNSS = ("gnss-l1","gnss-b1c")


BATCH = "toa-internal-intake-batch/v1"


def local_path(v):
    ensure(isinstance(v,(str,Path)) and str(v).strip() and "\0" not in str(v)
           and not str(v).replace("\\","/").startswith("//"),"expected a local path")
    return Path(v)


def pinned(value):
    ensure(isinstance(value,str),"invalid SHA-256")
    value = value.lower().strip()
    ensure(len(value)==64 and set(value)<=set("0123456789abcdef"),"invalid SHA-256")
    return value


def manifest(path):
    """Read the local A handoff index or a list. Never follow program paths from an index."""
    if path.suffix.lower()==".csv":
        with path.open(encoding="utf-8-sig",newline="") as f:
            records = csv.DictReader(f,strict=True)
            fields = records.fieldnames
            ensure(fields and len(set(fields))==len(fields) and
                   {"handoff","handoff_sha256"}<=set(fields)<=
                   {"handoff","handoff_sha256","index","link_id","bytes","files"},
                   "CSV requires handoff and handoff_sha256")
            items = []
            for row in records:
                ensure(None not in row and None not in row.values(),"different number of CSV fields")
                r = dict(handoff=row["handoff"],sha256=row["handoff_sha256"])
                for k in ("index","link_id","bytes","files"):
                    if k in row:
                        r[k] = row[k]
                items.append(r)
    else:
        items = read_json(path)
        ensure(isinstance(items,list) and all(isinstance(r,dict) and
               {"handoff"}<=r.keys()<={"handoff","sha256"} for r in items),
               "use a JSON array of handoff folders with optional sha256")
    ensure(items,"empty handoff list")
    for row in items:
        if "sha256" in row:
            row["sha256"] = pinned(row["sha256"])
        folder = (path.parent/local_path(row["handoff"])).resolve()
        row["handoff"] = str(local_path(folder))
    return items


def check_index_item(row):
    """Extra labels in a CSV must agree with the independently verified receipt."""
    if not row.keys() & {"bytes","files","link_id"}:
        return
    name = Path(row["handoff"])/"handoff.json"
    ensure(sha256(name)==row["sha256"],"different handoff checksum")
    data = read_json(name)
    if "link_id" in row:
        ensure({r["link_id"] for k,r in data["runs"].items() if k!="gnss"}=={row["link_id"]},
               "link ID differs from index")
    if "bytes" in row:
        ensure(str(data["bytes"])==row["bytes"],"size differs from index")
    if "files" in row:
        ensure(str(len(data["files"])+1)==row["files"],"file count differs from index")


def handoff_batch(source,dest,pipe,checksum=None):
    """Keep every failed row and bind the full list, including its individual pins."""
    src = deliver.local(local_path(source))
    original = sha256(src)
    ensure(checksum is None or pinned(checksum)==original,"different batch checksum")
    items = manifest(src)
    ensure(sha256(src)==original,"batch index changed while reading")
    inputs = [Path(r["handoff"]) for r in items]
    info = dict(source=str(src),source_sha256=original,pinned=checksum is not None,jobs=len(items),
                pinned_items=sum("sha256" in r for r in items))
    failed = missing = 0
    with job(local_path(dest),info,[src]+[x for x in inputs if x.exists()]) as out:
        with (out/"index.jsonl").open("x",encoding="utf-8",newline="\n") as log:
            for i,r in enumerate(items,1):
                item = f"item-{i:05d}"
                row = dict(inputs=r,folder=item,ok=False)
                try:
                    pipe.notify("list",i-1,len(items))
                    check_index_item(r)
                    result = pipe.execute(dict(handoff=r["handoff"]),out/item,r.get("sha256"))
                    row.update(ok=True,result=result)
                    missing += int(result["status"]=="missing_counterpart")
                except InterruptedError as exc:
                    atomic_line(log,dict(row,cancelled=True,error=str(exc)))
                    raise
                except Exception as exc:
                    failed += 1
                    row.update(error=str(exc),type=type(exc).__name__)
                atomic_line(log,row)
                log.flush()
        ensure(sha256(src)==original,"batch index changed during processing")
        report = dict(info,failures=failed,missing_counterpart=missing,index_sha256=sha256(out/"index.jsonl"))
        save_new(out/"summary.json",report)
        digest = finish(out,BATCH,dict(code=versions(),source_sha256=original,pinned=checksum is not None))
        return dict(folder=str(out),batch=report,sha256=digest)


def verify_handoff(folder,checksum=None):
    folder = deliver.local(local_path(folder))
    schema = read_json(folder/"receipt.json")["schema"]
    ensure(schema in (SCHEMA,BATCH),"unexpected analysis receipt")
    return verify(folder,schema,checksum=pinned(checksum) if checksum is not None else None)


def versions():
    return code_versions([HERE/"intake.py",HERE/"artifacts.py"]+
                         [DATA/i for i in ("deliver.py","audit.py","recording.py","timeline.py")])


def snapshot(root):
    stats = {}
    for path in root.rglob("*"):
        ensure(not path.is_symlink() and path.resolve(strict=True).is_relative_to(root),
               "unexpected link in handoff")
        if path.is_file():
            s = path.stat()
            stats[path.relative_to(root).as_posix()] = (s.st_size,s.st_mtime_ns,s.st_ino)
    return stats


def route(info):
    runs = info["runs"]
    roles = set(runs)-{"gnss"}
    receiver = "rx" if "rx" in runs else ("tx" if "tx" in runs else "terminal")
    profile = runs[receiver]["profile"]
    uplink = profile.startswith("srs")
    ensure(profile in RADIOS+GNSS,"unknown template")
    if roles=={"base","terminal"}:
        ensure(profile in RADIOS,"unexpected pair")
        cell = "all"
    elif roles=={"rx"}:
        cell = "decode" if profile in RADIOS and not uplink else None
    else:
        ensure(roles=={"tx"},"invalid handoff")
        cell = None
    satellite = "gnss" if "gnss" in runs else ("rx" if profile in GNSS else None)
    if satellite:
        ensure(runs[satellite]["profile"] in GNSS and runs[satellite]["direction"]=="rx","unexpected satellite recording")
    return profile,cell,satellite


class Intake:
    def __init__(self, *, capture=None, replay=None, engine=None, audit_only=False, options=Search(),
                 satellite=Options(), predict=False, notify=lambda *_:None, receivers="b1c",
                 l1=None,solver=None,signals=l1_analysis.Options()):
        self.tools = {k:Path(v).resolve(strict=True) if v else None for k,v in
                      (("capture",capture),("replay",replay),("engine",engine),("l1",l1),("solver",solver))}
        ensure(receivers in ("b1c","l1","both"),"select supported receiver(s)")
        self.receivers,self.signals = receivers,signals
        self.audit_only = audit_only
        self.options,self.satellite = options,satellite
        self.predict = predict
        self.notify = notify

    def satellite_pipeline(self,rx,dest,info):
        from dataclasses import replace
        branches = info["analyses"]
        if self.receivers!="l1":
            ensure(self.tools["engine"],"select a trusted B1C executable")
            pipe = b1c_analysis.Pipeline(self.tools["engine"],self.satellite,notify=self.notify)
            branches["b1c"] = pipe.execute({"rx":rx},dest/"b1c")
        if self.receivers!="b1c":
            ensure(self.tools["l1"],"select a trusted GPS/Galileo executable")
            options = self.signals
            if self.receivers=="both":
                ensure(options.period_ms==self.satellite.period_ms,"choose the same observation interval")
                # Match cadence to the very first B1C epoch regardless of fix
                # quality. Later segments still need their own measured match.
                row = next(lines(dest/"b1c/C/epochs.jsonl"),None)
                if row:
                    first_ms = row["solution"]["time_s"]*1000
                    options = replace(options,phase_ms=4*round(first_ms/4)%options.period_ms)
            pipe = l1_analysis.Pipeline(self.tools["l1"],options,notify=self.notify)
            branches["l1"] = pipe.execute({"rx":rx},dest/"l1")
            info["l1_phase_ms"] = options.phase_ms
        primary = next((k for k in ("l1","b1c") if branches.get(k,{}).get("fixes")),None)
        if not primary:
            info["position_status"] = "no_valid_receiver_fix"
        elif not self.tools["solver"]:
            info["position_status"] = "no_solver_requested"
        else:
            spec = dict(gnss=primary)
            if self.receivers=="both":
                spec.update(gnss_secondary="l1" if primary=="b1c" else "b1c",max_gnss_dt_ms=2.)
            # This branch never consumes a ground observation, assumed origin,
            # automatic calibration, or a position used as a reference.
            branches["position"] = joint_position.run(spec,self.tools["solver"],dest/"position",
                                                       root=dest,notify=self.notify)
            info["position_status"] = "satellite_only"
            info["primary_receiver"] = primary

    def execute(self, paths, out, expected=None):
        ensure(paths.keys()=={"handoff"},"select one A handoff folder")
        root = deliver.local(local_path(paths["handoff"]))
        ensure(root.is_dir() and (root/"handoff.json").is_file(),"expected handoff.json")
        local_path(local_path(out).resolve())
        if expected is not None:
            expected = pinned(expected)
        programs = {k:sha256(v) for k,v in self.tools.items() if v}
        request = dict(source=str(root),expected=expected,programs=programs,options=vars(self.options),
                       predict=self.predict,b1c=vars(self.satellite),l1=vars(self.signals),
                       receivers=self.receivers,audit_only=self.audit_only)
        with job(out,request,[root]) as dest:
            code = versions()
            self.notify("handoff",0,1)
            before = snapshot(root)
            source = deliver.review(root,self.tools["capture"],expected)
            profile,cell,sat = route(source)
            save_new(dest/"inventory.json",source)
            self.notify("handoff",1,1)
            info = dict(folder=str(dest),profile=profile,source_sha256=source["sha256"],
                        pinned=expected is not None,bytes=source["bytes"],mapping_status=source["mapping_status"],
                        physical=all(v["physical"] for v in source["runs"].values()),
                        stage="audit" if self.audit_only else "all",analyses={})
            if not self.audit_only and cell:
                keys = ("pair","base","terminal") if cell=="all" else ("rx",)
                pipe = analyze.Pipeline(capture=self.tools["capture"],replay=self.tools["replay"],
                                        stage=cell,options=self.options,predict=self.predict,notify=self.notify)
                info["analyses"]["5g"] = pipe.execute({k:root/k for k in keys},dest/"5g")
            if not self.audit_only and sat:
                self.satellite_pipeline(root/sat,dest,info)
            self.notify("seal",0,1)
            ensure(snapshot(root)==before and sha256(root/"handoff.json")==source["sha256"],
                   "handoff changed during analysis")
            ensure(code==versions() and programs=={k:sha256(v) for k,v in self.tools.items() if v},
                   "analysis programs changed")
            info["status"] = ("verified" if self.audit_only else
                              ("processed" if info["analyses"] else "missing_counterpart"))
            save_new(dest/"summary.json",info)
            info["sha256"] = finish(dest,SCHEMA,dict(code=code,programs=programs,
                                        trusted_digest=expected,source_sha256=source["sha256"]))
            self.notify("seal",1,1)
            return info


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    modes = p.add_subparsers(dest="action",required=True)
    for name in ("run","batch"):
        q = modes.add_parser(name)
        if name=="run":
            q.add_argument("--handoff",type=Path,required=True)
        else:
            q.add_argument("--list",type=Path,required=True,help="CSV handoff index or JSON array of handoff and optional sha256")
        q.add_argument("--sha256",help="external SHA-256 for handoff.json or the entire batch list")
        q.add_argument("--out",type=Path,required=True)
        q.add_argument("--receivers",choices=("b1c","l1","both"),default="b1c")
        for exe in ("capture","replay","engine","l1","solver"):
            q.add_argument("--"+exe,type=Path)
        q.add_argument("--audit-only",action="store_true")
        q.add_argument("--recover",action="store_true")
        q.add_argument("--from-first",action="store_true")
        q.add_argument("--ssb-path",action="store_true")
        q.add_argument("--scan-workers",type=int,default=0,help="SSB blind scan workers, 0=auto, 1=serial, up to 16")
        q.add_argument("--separate-paths",action="store_true",help="decode PBCH separately for first-path auditing")
        q.add_argument("--sib1",action="store_true")
        q.add_argument("--split-seconds",type=int,default=6)
    q = modes.add_parser("verify")
    q.add_argument("folder",type=Path)
    q.add_argument("--sha256")
    a = p.parse_args(argv)
    if a.action=="verify":
        print(verify_handoff(a.folder,a.sha256))
        return 0
    flow = Intake(capture=a.capture,replay=a.replay,engine=a.engine,audit_only=a.audit_only,
                  receivers=a.receivers,l1=a.l1,solver=a.solver,
                  options=Search(a.split_seconds,a.recover,a.ssb_path,a.sib1,workers=a.scan_workers,
                                 separate_paths=a.separate_paths),predict=a.from_first)
    if a.action=="batch":
        result = handoff_batch(a.list,a.out,flow,a.sha256)
        print(json.dumps(result,ensure_ascii=False))
        return 2 if result["batch"]["failures"] else 0
    print(json.dumps(flow.execute(dict(handoff=a.handoff),a.out,a.sha256),ensure_ascii=False,allow_nan=False))
    return 0


if __name__=="__main__":
    try:
        sys.exit(main())
    except (ValueError,TypeError,OSError,KeyError,RuntimeError) as exc:
        print(f"{type(exc).__name__}: {exc}",file=sys.stderr)
        sys.exit(2)
