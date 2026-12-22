#!/usr/bin/env python3
"""Run private, file-only 5G analysis for one verified experiment or a batch."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from artifacts import (DATA, HERE, NR, ROOT, batch, code_versions, ensure, environment,
                       finish, job, read_json, save_new, sha256, verify)
from audit import Pair
from independent import Independent
from recording import Recording
import downlink
import measurement
from ssb import Replay

SCHEMA = "toa-internal-5g/v1"
STAGES = ("audit","decode","measure","all")


def tools_versions():
    return code_versions([HERE/"artifacts.py", HERE/"analyze.py", HERE/"measurement.py", HERE/"capture_coverage.py", HERE/"phase_ssb.h", HERE/"independent.py",
                          HERE/"ssb.py", HERE/"downlink.py", DATA/"recording.py", DATA/"audit.py",
                          NR/"srs_ul20/estimate_ul.py", NR/"srs_ul20/ul_profile.py",
                          NR/"prs20/estimate.py", NR/"prs_one_way.py", NR/"nr_bandwidth.py",
                          NR/"toa_estimators.py", ROOT/"ui/pps_pair.py"])


def digest_inputs(paths):
    """Record pre-use sizes and timestamps, then refuse a change during the run."""
    result = {}
    for role, folder in paths.items():
        if role == "decoded":
            continue
        if role=="reference":
            result[role] = sha256(folder)
            continue
        for path in folder.iterdir():
            if path.suffix.lower() in {".json",".jsonl",".csv",".c16"} and path.is_file():
                stat = path.stat()
                result[(role, path.name)] = (stat.st_size, stat.st_mtime_ns, stat.st_ino)
    return result


def summary(folder, stage, report, b, seal):
    result = dict(folder=str(folder), stage=stage, sha256=seal)
    if (folder/"mapping.json").is_file():
        result["mapping"] = read_json(folder/"mapping.json")
    if b:
        result["decoder"] = read_json(b/"summary.json")
    if report:
        result.update(provenance=report["provenance"], link_id=report["inputs"]["link_id"],
                      profile=report["inputs"]["profile"], state=report["inputs"]["state"],
                      controls_flagged=report["unexpected_controls"],
                      counts={k:[v["accepted"],v["rows"]] for k,v in report["measurements"].items()})
    return result


class Pipeline:
    def __init__(self, *, capture=None, replay=None, stage="all", options=downlink.Search(),
                 predict=False, notify=lambda *_: None, distro="Ubuntu", independent=False):
        ensure(stage in STAGES, "unknown analysis stage")
        self.capture = Path(capture).resolve(strict=True) if capture else None
        self.replay = Replay(replay, distro) if replay else None
        ensure(not independent or stage in ("all","measure"), "independent link needs all or measure")
        self.independent = independent
        self.stage = stage
        self.options = options
        self.predict = predict
        self.notify = notify

    def execute(self, paths, out):
        paths = {k:Path(v).resolve(strict=True) for k,v in paths.items() if v}
        only_rx = self.stage == "decode"
        required = {"rx"} if only_rx else {"pair","base","terminal"}
        permitted = required | ({"decoded"} if self.stage == "measure" else set())
        if self.independent:
            required = required - {"pair"}
            permitted = (permitted - {"pair"}) | {"reference"}
        ensure(required <= paths.keys() <= permitted, "missing or unexpected stage inputs")
        req = dict(paths={k:str(v) for k,v in paths.items()}, stage=self.stage,
                   options=vars(self.options), predict=self.predict, independent=self.independent,
                   capture=str(self.capture) if self.capture else None,
                   replay=str(self.replay.exe) if self.replay else None)
        with job(out, req, paths.values()) as dest:
            initial = digest_inputs(paths)
            self.notify("audit", 0, 1)
            p = None
            capture_digest = None
            if only_rx:
                record = Recording(paths["rx"])
                ensure(record.template["id"] in ("ssb20","ssb40","prs20","prs40"), "need a DL receiver")
            else:
                ensure(self.capture, "verified local toa-capture program required")
                capture_digest = sha256(self.capture)
                if self.independent:
                    p = Independent(paths["base"],paths["terminal"],self.capture)
                    if "reference" in paths:
                        save_new(dest/"reference.json",read_json(paths["reference"]))
                else:
                    p = Pair(paths["pair"], paths["base"], paths["terminal"], self.capture)
                    save_new(dest/"audit.json", p.summary())
                record = p.record
            self.notify("audit", 1, 1)
            b, b_hash = None, None
            report = None
            code = tools_versions()
            if self.stage != "audit" and (only_rx or not p.srs):
                ensure(self.replay is not None, "trusted local 5G replay program required for DL")
                if self.stage == "measure":
                    ensure("decoded" in paths, "downlink measurement needs a verified B folder")
                    b = paths["decoded"]
                    b_hash = downlink.reuse(record, self.replay, self.options, b)
                    self.notify("reuse", 1, 1)
                else:
                    b = dest/"B"
                    b_hash = downlink.collect(record, self.replay, self.options, b, self.notify)
            else:
                ensure("decoded" not in paths, "unexpected SSB cache")
            resolved = True
            if self.independent:
                self.notify("align",0,1)
                resolved = p.resolve(b,dest,paths.get("reference"),self.notify)
                save_new(dest/"audit.json", p.summary())
                self.notify("align",1,1)
            if self.stage in ("measure","all") and resolved:
                directory = dest/"C"
                directory.mkdir()
                report = measurement.process(p, directory, b, self.options.recover, self.predict, self.notify)
            if b is not None:
                downlink.reuse(record, self.replay, self.options, b, b_hash)
                ensure(sha256(self.replay.exe) == self.replay.build, "replay changed")
            if p:
                p.unchanged()
                ensure(sha256(self.capture) == capture_digest, "capture verifier changed")
            ensure(digest_inputs(paths) == initial and code == tools_versions(), "input or estimator changed")
            identity = dict(code=code, receiver_sha256=record.manifest_digest,
                            pair_sha256=p.digest if p and not self.independent else None,
                            mapping_sha256=p.digest if self.independent else None, decoder_sha256=b_hash,
                            capture_sha256=capture_digest, environment=environment())
            seal = finish(dest, SCHEMA, identity)
            self.notify("done", 1, 1)
            return summary(dest, self.stage, report, b, seal)


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    sub = root.add_subparsers(dest="action", required=True)
    for action in ("run","batch"):
        p = sub.add_parser(action)
        p.add_argument("--out", type=Path, required=True, help="new private output directory")
        p.add_argument("--stage", choices=STAGES, default="all")
        if action == "run":
            for k in ("rx","pair","base","terminal","decoded","reference"):
                p.add_argument("--"+k, type=Path)
        else:
            p.add_argument("--list", type=Path, required=True)
            p.add_argument("--with-reference",action="store_true",help="each independent row includes an external edge file")
            p.add_argument("--reuse-dl", action="store_true", help="all jobs are DL measurement from B")
        p.add_argument("--independent",action="store_true",help="selected matching station logs, no pair directory")
        p.add_argument("--capture", type=Path, help="trusted toa-capture for TX log verification")
        p.add_argument("--replay", type=Path, help="trusted replay_toa_iq executable")
        p.add_argument("--distro", default="Ubuntu", help="WSL distribution for Linux replay on Windows")
        p.add_argument("--split-seconds", type=int, default=6)
        p.add_argument("--recover", action="store_true", help="try a separate prior PBCH decode")
        p.add_argument("--from-first", action="store_true", help="additional PRS schedule from first SSB per segment")
        p.add_argument("--ssb-path", action="store_true", help="independent SSB first-path fit pass")
        p.add_argument("--sib1", action="store_true", help="try Type0 and SIB1 decoder on each view")
        p.add_argument("--keep-views", action="store_true")
        p.add_argument("--scan-workers",type=int,default=0,help="SSB blind scan workers, 0=auto, 1=serial, up to 16")
        p.add_argument("--separate-paths",action="store_true",help="repeat PBCH decoding for a separate path audit")
    check = sub.add_parser("verify")
    check.add_argument("folder", type=Path)
    check.add_argument("--sha256", help="independently retained receipt digest")
    return root


def main(argv=None):
    args = parser().parse_args(argv)
    if args.action == "verify":
        print(verify(args.folder, SCHEMA, checksum=args.sha256))
        return 0
    search = downlink.Search(args.split_seconds, args.recover, args.ssb_path, args.sib1, args.keep_views,
                             args.scan_workers,args.separate_paths)
    pipeline = Pipeline(stage=args.stage, capture=args.capture, replay=args.replay, distro=args.distro,
                        options=search, predict=args.from_first, independent=args.independent)
    if args.action == "batch":
        fields = {"rx"} if args.stage == "decode" else {"pair","base","terminal"}
        if args.independent:
            fields.remove("pair")
        if args.with_reference:
            ensure(args.independent,"external reference requires independent records")
            fields.add("reference")
        if args.reuse_dl:
            ensure(args.stage == "measure", "cache input only applies to measurement")
            fields.add("decoded")
        return batch(args.list, args.out, pipeline.execute, dict.fromkeys(fields))
    result = pipeline.execute({k:getattr(args,k) for k in ("pair","base","terminal","rx","decoded","reference")},args.out)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError, TypeError, RuntimeError) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        sys.exit(2)
