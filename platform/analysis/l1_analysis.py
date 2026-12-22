#!/usr/bin/env python3
"""Offline GPS L1 C/A and Galileo E1-B processing on a divided A recording."""
from __future__ import annotations

import argparse
from collections import Counter,defaultdict
from contextlib import ExitStack
import csv
from dataclasses import dataclass,asdict
import json
import math
from pathlib import Path
import subprocess
import sys

from artifacts import (DATA,HERE,atomic_line,batch,code_versions,ensure,environment,finish,
                       job,lines,read_json,save_new,sha256,verify)
from capture_coverage import disposition
from gnss_engine import read_input
from l1_engine import Tracking,fresh,reuse,flags,satellites

SCHEMA = "toa-internal-l1/v1"
C = 299792458.
OMEGA = 7.2921151467e-5
TIME = ["segment","file_sample","device_tick","time_s","segment_sample"]
FIX = TIME+["index","valid","status","reason","satellites","systems","x_m","y_m","z_m",
            "latitude_deg","longitude_deg","height_m","residual_rms_m","gps_clock_s","galileo_clock_s",
            "gal_minus_gps_s","gpst_week","gpst_s","ionosphere_model","broadcast_ion_ms","used_ids"]
OBS = TIME+["sat","arc","used","status","lock_ms","symbol_sync","frame_sync","tow_flag","tow_predicted",
            "week","tow_ms","cn0_dbhz","doppler_hz","carrier_cycles","phase_error_cycles","lli",
            "code_offset_s","pseudorange_m","ephemeris_ms","iode","health","satellite_clock_s","group_delay_s",
            "ionosphere_m","troposphere_m","sagnac_m","corrected_pseudorange_m","residual_m",
            "closure_m","elevation_deg","azimuth_deg","satellite_x_m","satellite_y_m","satellite_z_m"]


@dataclass(frozen=True)
class Options(Tracking):
    systems: str = "GE"
    elevation: float = 5.

    def validate(self):
        super().validate()
        ensure(self.systems in ("G","E","GE") and 0<=self.elevation<=89 and
               set(self.systems)<={s[0] for s in satellites(self.channels)},
               "select G, E or GE among the tracked systems and a cutoff of 0..89 degrees")

    def tracking(self):
        return Tracking(**{k:getattr(self,k) for k in vars(Tracking())})


def process(exe,source,target,options,notify,index,count):
    log = target.with_suffix(".log")
    cmd = [str(exe),"solve","--systems",options.systems,"--elevation",str(options.elevation)]
    with source.open("rb") as f,target.open("xb") as g,log.open("xb") as errors:
        with subprocess.Popen(cmd,stdin=f,stdout=g,stderr=errors,creationflags=flags()) as p:
            try:
                while p.poll() is None:
                    notify("l1-pvt",index,count)
                    try:
                        p.wait(timeout=.25)
                    except subprocess.TimeoutExpired:
                        pass
            except BaseException:
                p.kill()
                raise
    ensure(p.returncode==0,"L1 positioning failed: "+log.read_text(errors="replace")[:460])


def corrected(a,position,clock):
    """Rebuild the RTKLIB code residual independently using the emitted corrections."""
    sat = a["satellite_ecef_m"]
    sagnac = OMEGA/C*(sat[0]*position[1]-sat[1]*position[0])
    p = a["pseudorange_m"]+C*(a["satellite_clock_s"]-a["group_delay_s"])
    p -= a["ionosphere_m"]+a["troposphere_m"]+sagnac
    diff = p-math.dist(position,sat)-C*clock-a["residual_m"]
    # Final RTKLIB residuals precede its last (<0.1 mm) linearised state update.
    ensure(math.isfinite(diff) and abs(diff)<=.0003,"L1 residual does not close")
    return dict(corrected_pseudorange_m=p,sagnac_m=sagnac,closure_m=diff)


def check_fix(row,seg,rx,index,options,eph):
    ms = options.phase_ms+options.period_ms*index
    sample = ms*(int(rx.hz)//1000)
    ensure(sample<seg.count and ms==row["ms"] and sample==row["sample"],"L1 epoch order changed")
    time = dict(segment=seg.index,file_sample=seg.sample+sample,device_tick=seg.tick_at(seg.sample+sample),
                time_s=sample/rx.hz,segment_sample=sample)
    status = row["status"]
    ok = status=="ok"
    used = [a["sat"] for a in row["observations"] if a["used"]]
    systems = "".join(s for s in "GE" if any(name.startswith(s) for name in used))
    ensure(row["supported"]==len(row["observations"]) and
           row["candidates"]==sum("ephemeris_ms" in a for a in row["observations"]) and
           ok==bool(used)==("ecef_m" in row) and used==row.get("used",[]) and
           (not ok or len(used)>=3+len(systems)),"inconsistent L1 solution")
    sol = {k:v for k,v in row.items() if k not in ("kind","observations")}
    sol.update(time,index=index,status=status,valid=ok,satellites=len(used),systems=systems,
               used_ids=" ".join(used))
    observed = []
    seen = set()
    for a in row["observations"]:
        name = a["sat"]
        ensure(name not in seen and a["ms"]==ms and a["used"]==(a["status"]=="used") and
               all(math.isfinite(a[k]) for k in ("carrier_cycles","doppler_hz","cn0_dbhz","code_offset_s")),
               "invalid tracking observation")
        seen.add(name)
        if "pseudorange_m" in a:
            ensure(name[0] in options.systems and a["frame_sync"] and a["tow_flag"]==1
                   and a["tow_predicted"] is False and 0<a["pseudorange_m"]<.167*C,
                   "unconfirmed L1 timing")
        if "ephemeris_ms" in a:
            ensure(a["ephemeris_ms"]<=ms and (a["ephemeris_ms"],a["iode"])==eph.get(name),
                   "missing or stale L1 ephemeris")
        if "satellite_ecef_m" in a:
            a["satellite_x_m"],a["satellite_y_m"],a["satellite_z_m"] = a["satellite_ecef_m"]
        if a["used"]:
            ensure("ephemeris_ms" in a and a["elevation_deg"]>=options.elevation-1e-7,
                   "missing L1 model or below elevation cutoff")
            clock = row["gps_clock_s" if name[0]=="G" else "galileo_clock_s"]
            a.update(corrected(a,row["ecef_m"],clock))
        observed.append(a)
    if ok:
        sol["x_m"],sol["y_m"],sol["z_m"] = row["ecef_m"]
        sol["latitude_deg"],sol["longitude_deg"],sol["height_m"] = row["llh"]
        sol["residual_rms_m"] = math.sqrt(sum(a["residual_m"]**2 for a in observed if a["used"])/len(used))
        sol["gpst_week"],sol["gpst_s"] = row["gpst"]["week"],row["gpst"]["tow_s"]
    return dict(solution=sol,observations=observed)


def diagnose(rx,folder,b,options,exe,notify=lambda *_:None):
    folder.mkdir()
    summary = read_json(b/"summary.json")
    ensure(len(summary["segments"])==len(rx.segments),"invalid segment list")
    systems = Counter()
    reasons = Counter()
    accepted = Counter()
    sky = defaultdict(Counter)
    segments = []
    eph_sats = set()
    total = Counter()
    maximum = 0.
    with ExitStack() as streams:
        def output(name):
            return streams.enter_context((folder/name).open("x",encoding="utf8",newline=""))
        epochs = output("epochs.jsonl")
        nav = output("navigation.jsonl")
        fixes = csv.DictWriter(output("positions.csv"),FIX,extrasaction="ignore")
        observations = csv.DictWriter(output("observations.csv"),OBS,extrasaction="ignore")
        fixes.writeheader()
        observations.writeheader()
        for seg,desc in zip(rx.segments,summary["segments"]):
            name = f"segment-{seg.index:06d}.jsonl"
            ensure(desc["events"]==name and desc["segment"]==seg.index and desc["first_tick"]==seg.first_tick
                   and desc["file_sample"]==seg.sample and desc["samples"]==seg.count,"wrong L1 segment")
            process(exe,b/name,folder/name,options,notify,seg.index,len(rx.segments))
            current = Counter(epochs=0,fixes=0,ephemerides=0,observations=0)
            first = last = None
            eph = {}
            events = lines(folder/name)
            head = next(events,None)
            ensure(head and head["schema"]=="toa-l1-pvt/v1" and head["systems"]==options.systems
                   and head["revision"]==desc["revision"] and head["rate"]==rx.hz and head["samples"]==seg.count
                   and head["phase_ms"]==options.phase_ms and head["period_ms"]==options.period_ms,
                   "invalid L1 processing header")
            done = False
            for obj in events:
                k = obj["kind"]
                ensure(not done,"extra L1 position events")
                if k=="complete":
                    expected = len(range(options.phase_ms*int(rx.hz/1000),seg.count,options.period_ms*int(rx.hz/1000)))
                    ensure(obj["samples"]==seg.count and expected==current["epochs"] and
                           all(obj[n]==v for n,v in current.items()),"L1 position totals differ")
                    done = True
                    continue
                if k in ("ephemeris","time_anchor","ionosphere"):
                    if k=="ephemeris":
                        sat = obj["sat"]
                        ensure(sat[0] in options.systems and max(obj["word_times_ms"])==obj["ms"]
                               and 0<=obj["ms"]<seg.count*1000/rx.hz,"incorrect L1 model time")
                        eph[sat] = obj["ms"],obj["iode"]
                        eph_sats.add(sat)
                        current["ephemerides"] += 1
                    atomic_line(nav,dict(segment=seg.index,**obj))
                    continue
                ensure(k=="epoch","unknown L1 output")
                out = check_fix(obj,seg,rx,current["epochs"],options,eph)
                sol = out["solution"]
                current["epochs"] += 1
                reasons[sol["status"]] += 1
                if sol["valid"]:
                    current["fixes"] += 1
                    systems[sol["systems"]] += 1
                    if first is None:
                        first = sol["file_sample"]
                    last = sol["file_sample"]
                atomic_line(epochs,out)
                fixes.writerow(sol)
                time = {k:sol[k] for k in TIME}
                for a in out["observations"]:
                    observations.writerow({**a,**time})
                    current["observations"] += int("pseudorange_m" in a)
                    sky[a["sat"]][a["status"]] += 1
                    if a["used"]:
                        maximum = max(maximum,abs(a["closure_m"]))
                        accepted[a["sat"]] += 1
                if current["epochs"]%100==0:
                    notify("observations",sol["file_sample"],rx.count)
            ensure(done,"missing L1 positioning receipt")
            total.update(current)
            segments.append(dict(segment=seg.index,valid_fixes=current["fixes"],epochs=current["epochs"],
                                 first_fix_sample=first,last_fix_sample=last))
    coverage = disposition(rx)
    report = dict(schema="toa-internal-l1-observations/v1",source=rx.plan["source"],run_id=rx.plan["run_id"],
             link_id=rx.plan["link_id"],profile=rx.template["id"],state=rx.manifest["state"],coverage=coverage,
             physical=rx.plan["physical"],full_coverage=rx.manifest["full_coverage"],segments=segments,
             diagnostic_only=not (rx.plan["physical"] and coverage["eligible_interval"]),sample_rate_hz=rx.hz,
             master_clock_hz=rx.hz*rx.tps,center_hz=rx.center,selected_systems=options.systems,
             navigation="decoded_from_iq",signals=["GPS L1 C/A","Galileo E1-B"],gps_base_week=2048,
             phase_basis="negative accumulated Doppler plus polarity, unresolved ambiguity per segment and arc",
             code_basis="unresolved common bias per constellation, 70 ms coarse initialization",
             valid_frames=summary["valid_frames"],epochs=total["epochs"],valid_fixes=total["fixes"],
             available_pseudoranges=total["observations"],used_observations=sum(accepted.values()),
             fixes_by_systems=dict(systems),status=dict(reasons),satellites=dict(sorted(sky.items())),
             locked=summary["locked"],ephemerides=total["ephemerides"],decoded=sorted(eph_sats),
             max_abs_closure_m=maximum if accepted else None,clipped_components=summary["clipped_components"])
    save_new(folder/"report.json",report)
    return report


def versions():
    return code_versions([HERE/"l1_analysis.py",HERE/"l1_engine.py",HERE/"gnss_engine.py",
                          HERE/"capture_coverage.py",HERE/"artifacts.py",DATA/"recording.py"])


class Pipeline:
    def __init__(self,exe,options=Options(),stage="all",notify=lambda *_:None):
        ensure(stage in ("all","decode","derive"),"unknown L1 stage")
        options.validate()
        self.options = options
        self.stage = stage
        self.notify = notify
        self.exe = Path(exe).resolve(strict=True)
        ensure(self.exe.is_file(),"select a native toa-l1 executable")

    def execute(self,paths,out):
        required = {"rx","events"} if self.stage=="derive" else {"rx"}
        ensure(paths.keys()==required,"incorrect L1 inputs")
        sources = {k:Path(v).resolve(strict=True) for k,v in paths.items()}
        request = dict(paths={k:str(v) for k,v in sources.items()},stage=self.stage,parameters=asdict(self.options),
                       executable=str(self.exe),sha256=sha256(self.exe))
        track = self.options.tracking()
        with job(out,request,sources.values()) as dest:
            code = versions()
            self.notify("audit",0,1)
            rx = read_input(sources["rx"])
            self.notify("audit",1,1)
            if self.stage=="derive":
                b = sources["events"]
                digest = reuse(rx,track,self.exe,b)
                self.notify("reuse",1,1)
            else:
                b = dest/"B"
                digest = fresh(rx,track,self.exe,b,self.notify)
            if self.stage=="decode":
                report = read_json(b/"summary.json")
            else:
                report = diagnose(rx,dest/"C",b,self.options,self.exe,self.notify)
            reuse(rx,track,self.exe,b,digest)
            ensure(code==versions() and sha256(self.exe)==request["sha256"] and
                   sha256(rx.path/"capture.json")==rx.manifest_digest,"record or L1 decoder changed")
            tag = finish(dest,SCHEMA,dict(executable_sha256=request["sha256"],code=code,environment=environment(),
                                         input_sha256=rx.manifest_digest,events_sha256=digest))
            self.notify("done",1,1)
            return dict(folder=str(dest),sha256=tag,stage=self.stage,physical=rx.plan["physical"],
                        source=rx.plan["source"],samples=rx.count,segments=len(rx.segments),
                        frames=report["valid_frames"],fixes=report.get("valid_fixes"),
                        observations=report.get("used_observations"),locked=report["locked"],
                        ephemerides=report.get("ephemerides"),systems=report.get("fixes_by_systems"))


def main(args=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="action",required=True)
    for key in ("run","batch"):
        p = modes.add_parser(key)
        p.add_argument("--engine",type=Path,required=True,help="trusted toa-l1 binary")
        p.add_argument("--stage",choices=("all","decode","derive"),default="all")
        p.add_argument("--out",type=Path,required=True)
        if key=="run":
            p.add_argument("--rx",type=Path,required=True)
            p.add_argument("--events",type=Path,help="reuse a B folder for derive")
        else:
            p.add_argument("--list",type=Path,required=True)
        p.add_argument("--channels",default=Options.channels,help="GE, G, E or specific IDs such as G01,E13")
        p.add_argument("--systems",choices=("GE","G","E"),default="GE",help="PVT subset of the tracked systems")
        for name,value in vars(Options()).items():
            if name not in ("channels","systems"):
                p.add_argument("--"+name.replace("_","-"),default=value,type=type(value))
    review = modes.add_parser("verify")
    review.add_argument("directory",type=Path)
    review.add_argument("--sha256")
    opt = parser.parse_args(args)
    if opt.action=="verify":
        print(verify(opt.directory,SCHEMA,checksum=opt.sha256))
        return 0
    settings = Options(**{key:getattr(opt,key) for key in vars(Options())})
    run = Pipeline(opt.engine,settings,opt.stage)
    inputs = {"rx":None}
    if opt.stage=="derive":
        inputs["events"] = None
    if opt.action=="batch":
        return batch(opt.list,opt.out,run.execute,inputs)
    ensure(bool(opt.events)==(opt.stage=="derive"),"supply --events only for derive")
    print(json.dumps(run.execute({k:getattr(opt,k) for k in inputs},opt.out),ensure_ascii=False,indent=2))
    return 0


if __name__=="__main__":
    try:
        sys.exit(main())
    except (OSError,ValueError,KeyError,TypeError,RuntimeError) as exc:
        print(f"{type(exc).__name__}: {exc}",file=sys.stderr)
        sys.exit(2)
