#!/usr/bin/env python3
"""Process B1C IQ in a private workspace. Never opens a radio or fetches ephemerides."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict, deque
from contextlib import ExitStack
import csv
import json
import math
from pathlib import Path
import sys

from artifacts import (DATA, HERE, atomic_line, batch, code_versions, ensure, environment,
                       finish, job, lines, read_json, save_new, sha256, verify)
from gnss_engine import Options, fresh, read_input, reuse
from recording import number

from capture_coverage import disposition

SCHEMA = "toa-internal-b1c/v1"
TIME_FIELDS = ["segment","file_sample","device_tick","time_s","segment_sample"]
FIX_FIELDS = TIME_FIELDS+["index","valid","status","satellites","x_m","y_m","z_m","latitude_deg",
              "longitude_deg","height_m","clock_correction_m","residual_rms_m","gdop","pdop","hdop","vdop","tdop"]
OBS_FIELDS = TIME_FIELDS+["prn","generation","epoch","arc","used","anchor_end_sample","cn0_db_hz","doppler_hz",
              "carrier_cycles","baseband_phase_cycles","raw_pseudorange_m","satellite_clock_s",
              "clock_corrected_pseudorange_m","receiver_corrected_pseudorange_m","troposphere_m","residual_m",
              "elevation_deg","azimuth_deg","satellite_x_m","satellite_y_m","satellite_z_m",
              "transmit_week","transmit_time_s"]


def phase_at(row, target, fs, if_hz, initial):
    """Interpolate the local NCO only inside the exact tracking interval used for positioning."""
    start = number(row["absolute_sample"])
    ensure(row["valid"] and row["state"]=="locked" and initial<=start<=target<start+number(row["sample_count"]),
           "invalid or non-coincident tracking epoch")
    nco = row["carrier_cycles"]+(target-start)*row["carrier_hz"]/fs
    return dict(carrier_cycles=nco, baseband_phase_cycles=nco-(target-initial)*if_hz/fs,
                arc=number(row["segment"]), doppler_hz=row["doppler_hz"], cn0_db_hz=row["cn0_db_hz"])


def add_epoch(row, seg, rx, tracks, frames, starts, options):
    sol = row["solution"]
    sample = number(sol["absolute_sample"])
    ensure(sample<seg.count and len(row["observations"])==sol["satellites"] and
           abs(sol["time_s"]-sample/rx.hz)<1e-9 and bool(sol["valid"])==(sol["status"]=="ok"),
           "invalid positioning epoch")
    index = seg.sample+sample
    time = dict(segment=seg.index, file_sample=index, device_tick=seg.tick_at(index),
                time_s=sample/rx.hz, segment_sample=sample)
    seen = set()
    signals = []
    for obs in row["observations"]:
        n, gen, epoch = obs["prn"],number(obs["generation"]),number(obs["epoch"])
        anchor = number(obs["anchor_end_sample"])
        ensure(n not in seen and number(obs["absolute_sample"])==sample and bool(obs["used"])==bool(sol["valid"])
               and anchor<=sample and (gen,anchor) in frames[n], "observation without matching prior ephemeris")
        seen.add(n)
        candidates = [x for x in tracks[n] if number(x["generation"])==gen and number(x["epoch"])==epoch]
        ensure(len(candidates)==1,"missing uniquely attributable tracked phase")
        values = phase_at(candidates[0],sample,rx.hz,options.if_hz,starts[n,gen])
        signals.append({**obs,**values})
    return dict(solution={**sol,**time}, observations=signals, exclusions=row["exclusions"])


def diagnose(rx, folder, b, options, notify=lambda *_:None):
    folder.mkdir()
    events = Counter()
    status = Counter()
    totals = defaultdict(Counter)
    frames_ok = successful = used = positions = 0
    summary = read_json(b/"summary.json")
    ensure(len(summary["segments"])==len(rx.segments),"segment list changed")
    spans = []
    with ExitStack() as files:
        def writer(name):
            return files.enter_context((folder/name).open("x",encoding="utf-8",newline=""))
        results = writer("epochs.jsonl")
        fixes = csv.DictWriter(writer("positions.csv"), FIX_FIELDS, extrasaction="ignore")
        observations = csv.DictWriter(writer("observations.csv"), OBS_FIELDS, extrasaction="ignore")
        fixes.writeheader()
        observations.writeheader()
        for seg, desc in zip(rx.segments,summary["segments"]):
            name = f"segment-{seg.index:06d}.jsonl"
            ensure(desc["events"]==name and desc["segment"]==seg.index and desc["file_sample"]==seg.sample
                   and desc["first_tick"]==seg.first_tick and desc["samples"]==seg.count,
                   "incompatible segment coordinates")
            tracks = defaultdict(lambda:deque(maxlen=260))
            frames = defaultdict(lambda:deque(maxlen=4))
            starts = {}
            solved = valid_frames = npos = 0
            first = last = None
            previous = -1
            ended = False
            for obj in lines(b/name):
                kind,d = obj["kind"],obj["data"]
                ensure(not ended and kind in ("frame","event","acquisition","tracking","position","complete"),
                       "unknown or discontinuous event stream")
                events[kind] += 1
                if kind=="complete":
                    ensure(number(d["samples"])==seg.count and number(d["fixes"])==desc["fixes"]==solved
                           and number(d["frames"])==desc["frames"]==valid_frames,"inconsistent segment totals")
                    ended = True
                    continue
                if kind=="position":
                    result = add_epoch(d,seg,rx,tracks,frames,starts,options)
                    x = result["solution"]
                    ensure(number(x["index"])==npos and x["segment_sample"]>previous,"position order changed")
                    npos += 1
                    positions += 1
                    previous = x["segment_sample"]
                    status[x["status"]] += 1
                    if x["valid"]:
                        solved += 1
                        successful += 1
                        if first is None:
                            first = x["file_sample"]
                        last = x["file_sample"]
                    atomic_line(results,result)
                    fixes.writerow(x)
                    timing = {k:x[k] for k in TIME_FIELDS}
                    for obs in result["observations"]:
                        observations.writerow({**obs,**timing})
                        used += int(obs["used"])
                        totals[obs["prn"]]["used_observations"] += int(obs["used"])
                    continue
                prn = number(d["prn"])
                at = number(d["absolute_sample"])
                ensure(1<=prn<=63 and at<seg.count, "invalid B1C event")
                stats = totals[prn]
                if kind=="acquisition":
                    stats["searches"] += 1
                    stats["acquired"] += int(d["acquired"])
                elif kind=="frame":
                    if d["valid"]:
                        ensure(d["crc2_ok"] and d["crc3_ok"] and at<number(d["end_sample"])<=seg.count,
                               "invalid complete navigation frame")
                        frames[prn].append((number(d["generation"]),number(d["end_sample"])))
                        stats["frames"] += 1
                        frames_ok += 1
                        valid_frames += 1
                elif kind=="tracking":
                    gen = number(d["generation"])
                    ensure(number(d["sample_count"])>0 and at+number(d["sample_count"])<=seg.count
                           and math.isfinite(d["carrier_cycles"]) and math.isfinite(d["rem_carrier_phase"]),
                           "invalid tracking epoch")
                    starts.setdefault((prn,gen),at)
                    if tracks[prn]:
                        prev = tracks[prn][-1]
                        if gen==number(prev["generation"]):
                            inc = number(prev["sample_count"])
                            predicted = prev["carrier_cycles"]+prev["carrier_hz"]*inc/rx.hz
                            ensure(at==number(prev["absolute_sample"])+inc and
                                   math.isclose(predicted,d["carrier_cycles"],abs_tol=1e-8,rel_tol=1e-13),
                                   "carrier discontinuity inside a tracking generation")
                    tracks[prn].append(d)
                    stats["tracking_epochs"] += 1
                    stats["valid_epochs"] += int(d["valid"])
                    if events[kind]%500==0:
                        notify("observations",seg.sample+at,rx.count)
                else:
                    stats["event_"+d["event"]] += 1
            ensure(ended,"truncated B1C event file")
            spans.append(dict(segment=seg.index,valid_fixes=solved,epochs=npos,
                              first_fix_sample=first,last_fix_sample=last))
    ensure(summary["valid_frames"]==frames_ok and summary["valid_fixes"]==successful,"incorrect total")
    coverage = disposition(rx)
    verified = rx.plan["physical"] and coverage["eligible_interval"]
    report = dict(schema="toa-internal-b1c-observations/v1", run_id=rx.plan["run_id"],link_id=rx.plan["link_id"],
                  source=rx.plan["source"], physical=rx.plan["physical"], diagnostic_only=not verified,coverage=coverage,
                  state=rx.manifest["state"], full_coverage=rx.manifest["full_coverage"],
                  constellation="BDS",signal="B1C",navigation="decoded_from_iq",
                  phase_basis="local_nco_cycles_since_tracking_generation_start",
                  baseband_phase="carrier_cycles minus IF cycles since generation start, unresolved ambiguity",
                  sample_rate_hz=rx.hz,master_clock_hz=rx.hz*rx.tps,center_hz=rx.center,
                  profile=rx.template["id"],segments=spans,valid_fixes=successful,epochs=positions,
                  used_observations=used,valid_frames=frames_ok,counts=dict(events),status=dict(status),
                  locked=sorted(n for n,v in totals.items() if v["valid_epochs"]>0),
                  satellites={str(k):dict(v) for k,v in sorted(totals.items())})
    save_new(folder/"report.json",report)
    return report


def versions():
    return code_versions([HERE/"b1c_analysis.py",HERE/"capture_coverage.py",HERE/"gnss_engine.py",HERE/"artifacts.py",DATA/"recording.py"])


class Pipeline:
    def __init__(self, exe, options=Options(), stage="all", notify=lambda *_:None):
        ensure(stage in ("all","decode","derive"),"unknown GNSS stage")
        self.options = options
        options.validate()
        self.stage = stage
        self.notify = notify
        self.exe = Path(exe).resolve(strict=True)
        ensure(self.exe.is_file(),"select a native toa-b1c-stream executable")

    def execute(self, paths, out):
        required = {"rx","events"} if self.stage=="derive" else {"rx"}
        ensure(paths.keys()==required, "missing or unexpected GNSS inputs")
        sources = {k:Path(v).resolve(strict=True) for k,v in paths.items()}
        request = dict(paths={k:str(p) for k,p in sources.items()},stage=self.stage,parameters=vars(self.options),
                       executable=str(self.exe),sha256=sha256(self.exe))
        with job(out,request,sources.values()) as dest:
            code = versions()
            self.notify("audit",0,1)
            rx = read_input(sources["rx"])
            self.notify("audit",1,1)
            if self.stage=="derive":
                b = sources["events"]
                digest = reuse(rx,self.options,self.exe,b)
                self.notify("reuse",1,1)
            else:
                b = dest/"B"
                digest = fresh(rx,self.options,self.exe,b,self.notify)
            report = read_json(b/"summary.json")
            if self.stage!="decode":
                report = diagnose(rx,dest/"C",b,self.options,self.notify)
            reuse(rx,self.options,self.exe,b,digest)
            ensure(versions()==code and sha256(self.exe)==request["sha256"] and
                   sha256(rx.path/"capture.json")==rx.manifest_digest, "recording, software or binary changed")
            tag = finish(dest,SCHEMA,dict(executable_sha256=request["sha256"],code=code,environment=environment(),
                                    input_sha256=rx.manifest_digest,events_sha256=digest))
            self.notify("done",1,1)
            return dict(folder=str(dest),sha256=tag,stage=self.stage,physical=rx.plan["physical"],
                        source=rx.plan["source"],samples=rx.count,segments=len(rx.segments),
                        frames=report["valid_frames"],fixes=report["valid_fixes"],
                        observations=report.get("used_observations"),locked=report.get("locked"))


def main(args=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="action",required=True)
    for key in ("run","batch"):
        p = modes.add_parser(key)
        p.add_argument("--engine",type=Path,required=True,help="trusted toa-b1c-stream binary")
        p.add_argument("--stage",choices=("all","decode","derive"),default="all")
        p.add_argument("--out",type=Path,required=True)
        if key=="run":
            p.add_argument("--rx",type=Path,required=True)
            p.add_argument("--events",type=Path,help="re-use a B folder for derive")
        else:
            p.add_argument("--list",type=Path,required=True)
        for name,value in vars(Options()).items():
            p.add_argument("--"+name.replace("_","-"),default=value,type=type(value))
    review = modes.add_parser("verify")
    review.add_argument("directory",type=Path)
    review.add_argument("--sha256")
    opt = parser.parse_args(args)
    if opt.action=="verify":
        print(verify(opt.directory,SCHEMA,checksum=opt.sha256))
        return 0
    settings = Options(**{key:getattr(opt,key) for key in vars(Options())})
    process = Pipeline(opt.engine, settings, opt.stage)
    inputs = {"rx":None}
    if opt.stage=="derive":
        inputs["events"] = None
    if opt.action=="batch":
        return batch(opt.list,opt.out,process.execute,inputs)
    ensure(opt.stage=="derive" or not opt.events, "events are for the derive stage")
    result = process.execute({k:getattr(opt,k) for k in inputs},opt.out)
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0


if __name__=="__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(2)
