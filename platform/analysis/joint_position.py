"""Internal positioning replay. Run the same data through WLS and a kinematic EKF."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import ExitStack
from pathlib import Path
import argparse
import hashlib
import csv
import importlib.util
import json
import math
import subprocess
import sys
import time

import numpy as np

from artifacts import (DATA, HERE, ROOT, atomic_line, bind, code_versions, ensure, environment, finish,
                       job, lines, read_json, save_new, sha256, verify)
import constellations as const
from calibration import finite, stats
from coordinates import Origin, geodetic, vector, lever_arm
import match_ranges

SCHEMA = "toa-internal-position/v1"
LEGACY = ROOT/"src/fusion/tools/fuse_epochs.py"
CHANNELS = ("gnss_wls","gnss_ekf","joint_wls","joint_ekf")
COMPARISONS = ("without_arm_wls","without_arm_ekf")
ORBIT = [(22,64),(83,32),(148,47),(191,19),(235,72),(285,36),(312,15),(344,39)]
DEFAULTS = dict(dimensions=3,initial_enu=[0.,0.,0.],accel_sd=1.,clock_accel_sd=20.,
                velocity_sd=10.,drift_sd=100.,reset_s=2.,sat_sigma_m=5.,sigma_by_id={},
                masks=[],apply_tropo=True,origin="first_fix")
RADIO = {"ground","gnss_rx","max_dt_ms","installation","series","metric"}
COMMON = {"base_enu","base_llh","ground_sigma_m","lever_flu_m","attitude_deg","attitude_file"}
SIM = {"demo","seed","epochs","interval_s","sat_noise_m","ground_noise_m","radius_m","period_s",
       "drop_ground","reset_epochs"}


def versions():
    return code_versions([HERE/p for p in ("joint_position.py","match_ranges.py","coordinates.py",
                          "calibration.py","artifacts.py","independent.py","constellations.py",
                          "b1c_analysis.py","l1_analysis.py")] +
                         [DATA/p for p in ("timeline.py","recording.py","audit.py")]+[LEGACY])


def baseline():
    source = importlib.util.spec_from_file_location("nr_original_fusion",LEGACY)
    mod = importlib.util.module_from_spec(source)
    source.loader.exec_module(mod)
    return mod


def scalar(x,lo=-1e8,hi=1e8):
    ensure(finite(x) and lo<=x<=hi,"numeric value out of bounds: "+str(x))
    return x


def valid_id(name):
    return (isinstance(name,str) and len(name)==3 and name[0] in "CGE" and
            name[1:].isascii() and name[1:].isdigit() and
            1<=int(name[1:])<={"C":63,"G":32,"E":36}[name[0]])


def check_masks(masks):
    ensure(isinstance(masks,list), "masks must be a list")
    for m in masks:
        ensure(isinstance(m,dict) and m.keys()<={"from_s","to_s","drop","azimuth_deg","below_deg","segment"},
               "unknown blockage setting")
        ensure(scalar(m.get("from_s",0),0)<scalar(m.get("to_s",1e8),0), "empty blockage interval")
        if "segment" in m:
            ensure(type(m["segment"]) is int and m["segment"]>=0, "invalid segment")
        if "drop" in m:
            ensure(isinstance(m["drop"],list) and m["drop"] and all(valid_id(z) for z in m["drop"]),
                   "drop requires C01..C63, G01..G32 or E01..E36 IDs")
        if "azimuth_deg" in m:
            a,b = m["azimuth_deg"]
            ensure(scalar(a,0,360)!=scalar(b,0,360),"empty azimuth mask")
        if "below_deg" in m:
            scalar(m["below_deg"],-90,90)
        ensure({"drop","azimuth_deg","below_deg"}&m.keys(),"mask requires a selection")


def blockage(row, time_s, segment, masks):
    az = row["azimuth_deg"]
    for n,m in enumerate(masks):
        if (m.get("segment",segment)!=segment or not m.get("from_s",0)<=time_s<m.get("to_s",1e8)
            or ("drop" in m and row["id"] not in m["drop"])
            or ("below_deg" in m and row["elevation_deg"]>=m["below_deg"])):
            continue
        if "azimuth_deg" in m:
            a,b = m["azimuth_deg"]
            if not (a<=az<b if a<b else az>=a or az<b):
                continue
        return n
    return None


def normalize(config):
    ensure(isinstance(config,dict), "expected JSON configuration")
    demo = "demo" in config
    participating = demo or "ground" in config
    permitted = set(DEFAULTS)|{"up_m"}|(SIM if demo else {"gnss","reference_file","gnss_secondary","max_gnss_dt_ms"})
    if participating:
        permitted |= COMMON
        if not demo:
            permitted |= RADIO
    ensure(config.keys()<=permitted, "unexpected settings: "+", ".join(sorted(config.keys()-permitted)))
    spec = {**DEFAULTS,**config}
    if not demo:
        ensure("gnss" in config and ("gnss_secondary" in spec)==("max_gnss_dt_ms" in spec),
               "specify gnss and provide max_gnss_dt_ms only with gnss_secondary")
        if "gnss_secondary" in spec:
            scalar(spec["max_gnss_dt_ms"],0,999.999999)
    if demo:
        defaults = dict(origin=[40.,116.,50.],seed=1234,epochs=300,interval_s=.2,radius_m=15.,
                        period_s=60.,sat_noise_m=.8,ground_noise_m=.25,
                        sat_sigma_m=.8,ground_sigma_m=.25,base_enu=[0.,0.,3.5],
                        reset_epochs=[],drop_ground=[])
        if "base_llh" in spec:
            defaults.pop("base_enu")
        spec = {**DEFAULTS,**defaults,**config}
        ensure(spec["demo"] in ("circle","static"),"unknown simulation type")
        ensure(type(spec["epochs"]) is int and 1<=spec["epochs"]<=1000000 and
               type(spec["seed"]) is int and spec["seed"]>=0,"invalid simulation size/seed")
        for k in ("drop_ground","reset_epochs"):
            ensure(isinstance(spec[k],list) and all(type(i) is int and 0<=i<spec["epochs"] for i in spec[k]),
                   "invalid epoch index")
        for k in ("sat_noise_m","ground_noise_m"):
            scalar(spec[k],0,1e4)
        for k in ("interval_s","radius_m","period_s"):
            scalar(spec[k],1e-4,1e5)
        ensure(isinstance(spec["origin"],list) and not ({"attitude_file","attitude_deg"}&config.keys()),
               "demo uses explicit LLH origin and generated headings")
    elif participating:
        ensure(RADIO<=spec.keys() and isinstance(spec["ground"],list) and spec["ground"] and
               isinstance(spec["installation"],str) and spec["installation"].strip(),
               "provide calibrated ground input, GNSS recording, installation and matching tolerances")
        scalar(spec["max_dt_ms"],0,999.999999)
    if participating:
        ensure(len({"base_llh","base_enu"}&spec.keys())==1, "choose one surveyed base station location")
        scalar(spec["ground_sigma_m"],1e-6,1e6)
        if "lever_flu_m" in spec:
            vector(spec["lever_flu_m"])
            ensure(demo or len({"attitude_file","attitude_deg"}&spec.keys())==1,"need attitude to apply lever arm")
            if "attitude_deg" in spec:
                lever_arm(spec["lever_flu_m"],spec["attitude_deg"])
        else:
            ensure(not ({"attitude_file","attitude_deg"}&spec.keys()),"attitude requires lever arm")
    ensure(type(spec["apply_tropo"]) is bool and type(spec["dimensions"]) is int and
           spec["dimensions"] in (2,3),"invalid dimensions or troposphere setting")
    if spec["dimensions"]==2:
        scalar(spec["up_m"],-1e6,1e6)
    else:
        ensure("up_m" not in spec, "fixed height only applies in 2D")
    check_masks(spec["masks"])
    vector(spec["initial_enu"])
    scalar(spec["sat_sigma_m"],1e-6,1e6)
    ensure(isinstance(spec["sigma_by_id"],dict),"expect sigma_by_id object")
    for name,value in spec["sigma_by_id"].items():
        ensure(valid_id(name),"invalid satellite ID")
        scalar(value,1e-6,1e6)
    for k,low,high in (("accel_sd",0,1e5),("clock_accel_sd",0,1e6),("velocity_sd",1e-6,1e6),
                       ("drift_sd",1e-6,1e7),("reset_s",.001,3600)):
        scalar(spec[k],low,high)
    return spec


def origin(spec, epochs):
    mode = spec["origin"]
    if isinstance(mode,list):
        return Origin(mode)
    if mode=="base":
        return Origin(spec["base_llh"])
    ensure(mode in ("first_fix","static_mean"),"invalid origin")
    n = 0
    s = np.zeros(3)
    for body in lines(epochs):
        sol = body["solution"]
        if sol["valid"]:
            s += vector([sol[k+"_m"] for k in "xyz"])
            n += 1
            if mode=="first_fix":
                break
    ensure(n,"no valid GNSS origin in recording, provide an explicit geographic origin")
    return Origin(geodetic(s/n))


def base_position(spec, ref):
    return vector(spec["base_enu"]) if "base_enu" in spec else ref.to_enu(Origin(spec["base_llh"]).xyz)


def simulation(spec,ref):
    """Known geometry, independent pseudorange noise. Truth is never exported to the solver."""
    rng = np.random.default_rng(spec["seed"])
    base = base_position(spec,ref)
    arm = spec.get("lever_flu_m",[0.,0.,0.])
    r = spec["radius_m"]
    active = spec["demo"]=="circle"
    gap = set(spec["reset_epochs"])
    missing = set(spec["drop_ground"])
    seg = start = 0
    for i in range(spec["epochs"]):
        if i and i in gap:
            seg += 1
            start = i
        t = i*spec["interval_s"]
        angle = 2*math.pi*t/spec["period_s"] if active else 0.
        pos = np.array([r*math.cos(angle),r*math.sin(angle),spec.get("up_m",.6)])
        att = [float((-math.degrees(angle))%360),0.,0.]
        clock = 12345.+.7*t
        observations = []
        for j,(a,e) in enumerate(ORBIT,1):
            az,el = math.radians(a),math.radians(e)
            p = (2.1e7+200000*j)*np.array([math.sin(az)*math.cos(el),math.cos(az)*math.cos(el),math.sin(el)])
            observations.append(dict(id=f"C{j:02}",enu=p.tolist(),azimuth_deg=a,elevation_deg=e,
                                  range_m=float(np.linalg.norm(p-pos)+clock+rng.normal(0,spec["sat_noise_m"]))))
        length = float(np.linalg.norm(pos+lever_arm(arm,att)-base)+rng.normal(0,spec["ground_noise_m"]))
        found = None if i in missing else dict(range_m=length,index=i,delta_ms=0.,trial=None,periods=1)
        yield dict(index=i,segment=seg,time_s=(i-start)*spec["interval_s"],file_sample=None,device_tick=None,
                   clock_restore_m=0.,spp_enu=None,receiver_exclusions=[],omitted=[],observations=observations,
                   ground=found,attitude_deg=att,reference_enu=pos.tolist(),reference_clock_m=clock)


def keyed(path, field):
    data = {}
    for row in lines(path):
        ensure(row.keys()=={"segment","device_tick",field}, "incorrect reference or attitude keys")
        k = (row["segment"],row["device_tick"])
        ensure(all(type(v) is int and v>=0 for v in k) and k not in data, "duplicate or invalid epoch key")
        data[k] = vector(row[field]).tolist()
    return data


def observed(spec,ref,primary,secondary,mapping,matches,attitudes,truth):
    module = baseline()
    offsets = const.clocks(primary if primary.family=="b1c" else secondary)
    samples = -1
    for i,selected,assoc in const.aligned(primary,secondary,mapping):
        s = selected[0][1]["solution"]
        seg = s["segment"]
        ensure(s["file_sample"]>samples,"non-monotone GNSS samples")
        samples = s["file_sample"]
        correction = next((offsets[row["solution"]["file_sample"]] for kind,row in selected if kind=="b1c"),0.)
        obs,omitted,exclusions = const.measurements(selected,ref,spec,correction,module)
        key = (seg,s["device_tick"])
        spp = ref.to_enu(vector([s[k+"_m"] for k in "xyz"])).tolist() if s["valid"] else None
        yield dict(index=i,segment=seg,time_s=s["time_s"],file_sample=samples,device_tick=s["device_tick"],
                   clock_restore_m=correction,spp_enu=spp,receiver_exclusions=exclusions,omitted=omitted,
                   gnss_match=assoc,observations=obs,ground=matches.get(i),
                   attitude_deg=attitudes.pop(key,spec.get("attitude_deg")),reference_enu=truth.pop(key,None))
    ensure(not truth and not attitudes,"reference or attitude has unknown epoch keys")


def prepare(spec, ref, source, folder, n, hz, notify):
    cfg = {k:spec[k] for k in ("initial_enu","dimensions","accel_sd","clock_accel_sd",
                               "velocity_sd","drift_sd","reset_s")}
    cfg.update(schema="toa-position-input/v1",lever="lever_flu_m" in spec,up_m=spec.get("up_m",0.))
    base = base_position(spec,ref) if "base_llh" in spec or "base_enu" in spec else None
    counts = Counter()
    unmasked = hashlib.sha256()
    def record(value):
        # This digest stays in the research report and never enters the solver.
        line = json.dumps(value,allow_nan=False,sort_keys=True,separators=(",",":"),
                          default=lambda x:x.item() if isinstance(x,np.generic) else x.tolist())
        unmasked.update((line+"\n").encode())
    record(dict(origin=ref.llh,base=base,master_clock_hz=hz))
    previous = None
    with (folder/"input.jsonl").open("x",encoding="utf-8",newline="\n") as solver, \
         (folder/"association.jsonl").open("x",encoding="utf-8",newline="\n") as audit:
        atomic_line(solver,cfg)
        for i,row in enumerate(source):
            ensure(row["index"]==i,"unexpected index")
            if i%200==0:
                notify("align",i,n)
            reset = previous is None or previous["segment"]!=row["segment"]
            elapsed = 0. if reset else (row["device_tick"]-previous["device_tick"])/hz if hz else spec["interval_s"]
            msg = dict(index=i,reset=reset,dt_s=elapsed,satellites=[])
            counts["epochs"] += 1
            counts["segments"] += int(reset)
            counts["without_observation"] += len(row["omitted"])
            record(row)
            row["masked"] = []
            for z in row.pop("observations"):
                label = blockage(z,row["time_s"],row["segment"],spec["masks"])
                if label is not None:
                    row["masked"].append(dict(**z,mask=label))
                    counts["excluded_by_mask"] += 1
                    continue
                sd = spec["sigma_by_id"].get(z["id"],spec["sat_sigma_m"])
                msg["satellites"].append(dict(id=z["id"],system=z["id"][0],enu=z["enu"],
                                                 range_m=z["range_m"],sigma_m=sd))
                counts["included_satellites"] += 1
                counts["satellites_"+z["id"][0]] += 1
            systems = "".join(s for s in "CGE" if any(x["system"]==s for x in msg["satellites"]))
            counts["epochs_"+(systems or "none")] += 1
            link = row["ground"]
            if link is not None:
                active_base = base
                if cfg["lever"]:
                    ensure(row["attitude_deg"] is not None,"missing attitude for associated range")
                    change = lever_arm(spec["lever_flu_m"],row["attitude_deg"])
                    row["arm_enu_m"] = change.tolist()
                    active_base = base-change
                msg["nr"] = dict(id=spec.get("series","generated"),range_m=link["range_m"],
                                  sigma_m=spec["ground_sigma_m"],enu=active_base.tolist(),
                                  uncorrected_enu=base.tolist())
                counts["ground_epochs"] += 1
                counts["ground_nonpositive"] += int(link["range_m"]<=0.)
            counts["reference_epochs"] += int(row["reference_enu"] is not None)
            atomic_line(solver,msg)
            atomic_line(audit,row)
            previous = row
    ensure(counts["epochs"]==n, "inconsistent number of input epochs")
    return dict(counts),unmasked.hexdigest()


def compute(exe,folder,notify,n):
    notify("position",0,n)
    with (folder/"input.jsonl").open("rb") as src, (folder/"states.jsonl").open("xb") as output, \
         (folder/"solver.log").open("xb") as err:
        with subprocess.Popen([str(exe),"--stream"],stdin=src,stdout=output,stderr=err,
                              creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)) as worker:
            try:
                start = time.monotonic()
                while worker.poll() is None:
                    ensure(time.monotonic()-start<max(120,n*.1),"position worker timed out")
                    notify("position",0,n)
                    time.sleep(.1)
            except BaseException:
                worker.kill()
                worker.wait()
                raise
    if worker.returncode:
        raise ValueError((folder/"solver.log").read_text(encoding="utf8",errors="replace")[:500] or
                         "position worker stopped")
    notify("position",n,n)


def error_summary(errors):
    if not errors:
        return None
    x = np.asarray(errors)
    return dict(n=len(x),horizontal_rmse_m=float(np.sqrt(np.mean(np.sum(x[:,:2]**2,axis=1)))),
                vertical_rmse_m=float(np.sqrt(np.mean(x[:,2]**2))),
                rmse_3d_m=float(np.sqrt(np.mean(np.sum(x**2,axis=1)))),
                mean_enu_m=np.mean(x,axis=0).tolist(),p95_3d_m=float(np.percentile(np.linalg.norm(x,axis=1),95)))


FIELDS = ["index","segment","time_s","file_sample","device_tick","channel","status","valid","satellites",
          "ground_used","nr_index","delta_ms","range_m","east_m","north_m","up_m","latitude_deg","longitude_deg",
          "height_m","systems","clock_m","clock_C_m","clock_G_m","clock_E_m","gnss_delta_ms","rms_m","error_e_m","error_n_m","error_u_m","delta_spp_m","v_e","v_n","v_u"]


def summarize(folder,ref,channels,n,notify):
    status = {k:Counter() for k in channels}
    errors = defaultdict(list)
    spp = defaultdict(list)
    common = defaultdict(list)
    paired = defaultdict(list)
    accepted = Counter()
    ground = Counter()
    with (folder/"positions.csv").open("x",encoding="utf8",newline="") as stream, \
         (folder/"epochs.jsonl").open("x",encoding="utf8",newline="\n") as detail:
        writer = csv.DictWriter(stream,FIELDS)
        writer.writeheader()
        answers = iter(lines(folder/"states.jsonl"))
        for i,a in enumerate(lines(folder/"association.jsonl")):
            if i%200==0:
                notify("statistics",i,n)
            b = next(answers,None)
            ensure(b and b["index"]==a["index"]==i and b["nr"]==(a["ground"] is not None),"position index mismatch")
            scored = {}
            for label in channels:
                state = b[label]
                status[label][state["status"]] += 1
                use = b["nr"] and not label.startswith("gnss")
                valid = state["valid"]
                ensure(state["rows"]==b["satellites"]+int(use),"position input count mismatch")
                line = dict(channel=label,valid=int(valid),status=state["status"],satellites=b["satellites"],
                            ground_used=int(use and valid),index=i,segment=a["segment"],file_sample=a["file_sample"],
                            device_tick=a["device_tick"],time_s=a["time_s"],systems=b["systems"],
                            gnss_delta_ms=(a.get("gnss_match") or {}).get("delta_ms"))
                if use:
                    z = a["ground"]
                    line.update(nr_index=z["index"],delta_ms=z["delta_ms"],range_m=z["range_m"])
                if "enu" in state:
                    pos = vector(state["enu"])
                    state["llh"] = geodetic(ref.to_ecef(pos)).tolist()
                    for k,v in zip(("east_m","north_m","up_m","latitude_deg","longitude_deg","height_m"),
                                   state["enu"]+state["llh"]):
                        line[k] = v
                    line.update(clock_m=state.get("clock_m"),rms_m=state.get("rms_m"))
                    line.update({f"clock_{key}_m":value for key,value in state["clocks_m"].items()})
                    line.update(zip(("v_e","v_n","v_u"),state.get("velocity_mps",[])))
                if valid:
                    ensure("enu" in state, "missing position")
                    accepted[label] += 1
                    ground[label] += int(use)
                    if a["spp_enu"] is not None:
                        d = math.dist(pos,a["spp_enu"])
                        spp[label].append(d)
                        state["delta_spp_m"] = line["delta_spp_m"] = d
                    if a["reference_enu"] is not None:
                        diff = pos-vector(a["reference_enu"])
                        state["error_enu_m"] = diff.tolist()
                        line.update(zip(("error_e_m","error_n_m","error_u_m"),diff))
                        errors[label].append(diff)
                        scored[label] = diff
                writer.writerow(line)
            for method in ("ekf","wls"):
                x,y = "gnss_"+method,"joint_"+method
                if b["nr"] and x in scored and y in scored:
                    common[x].append(scored[x])
                    common[y].append(scored[y])
                x = "without_arm_"+method
                if b["nr"] and x in scored and y in scored:
                    paired[x].append(scored[x])
                    paired[y].append(scored[y])
            atomic_line(detail,dict(epoch=a,estimates=b))
        ensure(next(answers,None)=={"complete":n} and next(answers,None) is None,"truncated position result")
    return {k:dict(statuses=dict(status[k]),valid=accepted[k],total=n,with_ground=ground[k],
                   error=error_summary(errors[k]),paired_ground_error=error_summary(common[k]),
                   paired_arm_error=error_summary(paired[k]),displacement_from_original_spp_m=stats(spp[k]))
            for k in channels}


def run(config,exe,destination,*,root=Path("."),capture=None,notify=lambda *_:None):
    spec = normalize(config)
    root = Path(root).resolve(strict=True)
    pre = {k:(root/spec[k]).resolve(strict=True)
           for k in ("gnss","gnss_secondary","gnss_rx","attitude_file","reference_file") if k in spec}
    assets = {k:bind(v) for k,v in pre.items() if k.endswith("_file")}
    sources = list(pre.values())
    for entry in spec.get("ground",[]):
        sources.extend((root/p).resolve(strict=True) for p in entry.values())
    exe = Path(exe).resolve(strict=True)
    capture = Path(capture).resolve(strict=True) if capture else None
    if "ground" in spec:
        ensure(capture,"provide a trusted toa-capture for the paired logs")
        assets["capture"] = bind(capture)
    assets["solver"] = bind(exe)
    code = versions()
    request = dict(spec=spec,root=str(root),assets=assets)
    with job(destination,request,sources) as out:
        audit = []
        physical = False
        primary = secondary = association = None
        provisional = True
        if "demo" in spec:
            ref = Origin(spec["origin"])
            basis = "synthetic"
            n,hz = spec["epochs"],None
            frames = simulation(spec,ref)
        else:
            notify("audit",0,1)
            primary = const.source(pre["gnss"])
            meta,report = primary.meta,primary.info
            physical,provisional = report["physical"],report["diagnostic_only"]
            mapping = {}
            if "gnss_secondary" in pre:
                secondary = const.source(pre["gnss_secondary"])
                mapping,association = const.associate(primary,secondary,spec["max_gnss_dt_ms"],
                                                      out/"gnss-association.jsonl")
                provisional |= secondary.info["diagnostic_only"]
                if "ground" in spec:
                    ensure(not provisional,"combined inputs must have eligible physical coverage")
            basis = "physical" if physical else "iq_replay"
            n,hz = report["epochs"],report["master_clock_hz"]
            epochs = primary.epochs
            ref = origin(spec,epochs)
            matches = {}
            if "ground" in spec:
                times = [{k:b["solution"][k] for k in ("file_sample","segment","device_tick")} for b in lines(epochs)]
                matches,audit = match_ranges.associate(spec,root,pre,out/"ground",capture,meta,report,times,notify)
                del times
            attitude = keyed(pre["attitude_file"],"attitude_deg") if "attitude_file" in pre else {}
            reference = keyed(pre["reference_file"],"enu") if "reference_file" in pre else {}
            frames = observed(spec,ref,primary,secondary,mapping,matches,attitude,reference)
        channels = list(CHANNELS if ("demo" in spec or "ground" in spec) else CHANNELS[:2])
        if "lever_flu_m" in spec:
            channels += list(COMPARISONS)
        counts,unmasked = prepare(spec,ref,frames,out,n,hz,notify)
        compute(exe,out,notify,n)
        statistics = summarize(out,ref,channels,n,notify)
        if primary:
            primary.check()
        if secondary:
            secondary.check()
        ensure(versions()==code and all(sha256(Path(q["file"]))==q["sha256"] for q in assets.values()),
               "solver, code or supporting inputs changed")
        associated = counts.get("ground_epochs",0)
        doc = dict(schema=SCHEMA,basis=basis,physical=physical,diagnostic_only=provisional,
                   origin_llh=ref.llh.tolist(),dimensions=spec["dimensions"],channels=statistics,counts=counts,
                   unmasked_sha256=unmasked,
                   primary=primary.family if primary else None,gnss_association=association,
                   gnss_policy="receiver_corrected_observations_before_user_masks" if primary else "synthetic",
                   ground_trials=audit,ground_mode="simulation" if "demo" in spec else
                   ("matched" if associated else "unmatched") if "ground" in spec else "none",
                   truth="simulated" if basis=="synthetic" else "external" if "reference_file" in spec else "none",
                   evaluation="all_valid_and_common_epochs",timing="nearest_no_reuse" if audit else None)
        save_new(out/"report.json",doc)
        digest = finish(out,SCHEMA,dict(code=code,environment=environment(),gnss_sha256=primary.digest if primary else None,
                                         secondary_sha256=secondary.digest if secondary else None,assets=assets))
        notify("done",1,1)
        return dict(folder=str(out),sha256=digest,basis=basis,epochs=n,with_ground=associated,
                    valid={k:v["valid"] for k,v in statistics.items()})


BATCH_SCHEMA = "toa-internal-position-batch/v1"


def input_group(doc):
    """Group by original observations and truth, never by estimated position or error."""
    return doc["basis"],doc["truth"],doc["unmasked_sha256"]


def candidates(folder,n,channels):
    with (folder/"positions.csv").open(encoding="utf-8",newline="") as f:
        reader = csv.DictReader(f)
        for i in range(n):
            seen = set()
            for _ in channels:
                r = next(reader,None)
                ensure(r and r["channel"] in channels and r["channel"] not in seen and int(r["index"])==i,
                       "unexpected time or duplicate channel")
                seen.add(r["channel"])
                yield i,r
        ensure(next(reader,None) is None,"extra result rows")


def compare_group(group,records,emit):
    """A separate intersection for each method. No weighting by the number of jobs."""
    n = records[0][2]["counts"]["epochs"]
    common,counts = {},Counter()
    for _,folder,meta in records:
        ensure(meta["counts"]["epochs"]==n,"mismatched cohort lengths")
        channels = meta["channels"]
        for key in channels:
            if key not in common:
                common[key] = np.ones(n,dtype=bool)
            counts[key] += 1
        for i,r in candidates(folder,n,channels):
            if not int(r["valid"]):
                common[r["channel"]][i] = False
    for index,folder,meta in records:
        channels = meta["channels"]
        matched = defaultdict(list)
        for i,r in candidates(folder,n,channels):
            key = r["channel"]
            if counts[key]>=2 and common[key][i] and r["error_e_m"]:
                matched[key].append([float(r["error_"+axis+"_m"]) for axis in "enu"])
        for key,values in channels.items():
            errors = values["error"] or {}
            paired = error_summary(matched[key]) or {}
            controls = meta["counts"]
            emit(dict(job=index,ok=1,group=group,comparable_jobs=counts[key],channel=key,basis=meta["basis"],
                      truth=meta["truth"],dimensions=meta["dimensions"],total=n,valid=values["valid"],
                      with_ground=values["with_ground"],excluded_by_mask=controls.get("excluded_by_mask",0),
                      error_epochs=errors.get("n",0),horizontal_rmse_m=errors.get("horizontal_rmse_m"),
                      rmse_3d_m=errors.get("rmse_3d_m"),p95_3d_m=errors.get("p95_3d_m"),
                      common_valid=int(np.count_nonzero(common[key])) if counts[key]>=2 else None,
                      common_error_epochs=paired.get("n",0) if counts[key]>=2 else None,
                      common_horizontal_rmse_m=paired.get("horizontal_rmse_m"),
                      common_rmse_3d_m=paired.get("rmse_3d_m"),common_p95_3d_m=paired.get("p95_3d_m"),
                      unmasked_sha256=meta["unmasked_sha256"]))


def run_batch(source,exe,dest,*,capture=None,notify=lambda *_:None):
    from artifacts import batch
    path = Path(source).resolve(strict=True)
    root = Path(dest).resolve()
    before = sha256(path)
    code = versions()
    def process(inputs,folder):
        task = inputs["job"]
        digest = sha256(task)
        spec = read_json(task)
        ans = run(spec,exe,folder,root=task.parent,capture=capture,notify=notify)
        ensure(digest==sha256(task),"position task changed during the run")
        return dict(ans,job_sha256=digest)
    batch(path,root,process,{"job":None})
    report = read_json(root/"summary.json")
    groups = defaultdict(list)
    failed = []
    checks = {}
    ensure(sha256(root/"index.jsonl")==report["index_sha256"],"changed batch index")
    for i,row in enumerate(lines(root/"index.jsonl"),1):
        ensure(row["folder"]==f"item-{i:05d}","unexpected batch sequence")
        if not row["ok"]:
            failed.append(i)
            continue
        folder = root/row["folder"]
        checks[folder] = verify(folder,SCHEMA,checksum=row["result"]["sha256"])
        doc = read_json(folder/"report.json")
        groups[input_group(doc)].append((i,folder,doc))
    ensure(len(failed)==report["failures"] and len(checks)+len(failed)==report["jobs"],"batch count mismatch")
    names = ("job ok group comparable_jobs channel basis truth dimensions total valid with_ground excluded_by_mask "
             "error_epochs horizontal_rmse_m rmse_3d_m p95_3d_m common_valid common_error_epochs "
             "common_horizontal_rmse_m common_rmse_3d_m common_p95_3d_m unmasked_sha256").split()
    rows = []
    for k,records in enumerate(groups.values(),1):
        notify("compare",k-1,len(groups))
        compare_group(k,records,rows.append)
    rows.extend(dict(job=i,ok=0) for i in failed)
    with (root/"comparison.csv").open("x",encoding="utf-8",newline="") as f:
        writer = csv.DictWriter(f,names)
        writer.writeheader()
        writer.writerows(sorted(rows,key=lambda r:r["job"]))
    for folder,check in checks.items():
        verify(folder,SCHEMA,checksum=check)
    ensure(sha256(path)==before and versions()==code,"position list or program changed")
    stats = dict(groups=len(groups),comparison_rows=len(rows),failed_jobs=failed,
                 intersection="valid_for_every_successful_job_in_group_with_this_channel",
                 includes_reference_in_identity=True)
    save_new(root/"comparison.json",stats)
    checksum = finish(root,BATCH_SCHEMA,dict(list_sha256=before,code=code))
    return dict(folder=str(root),batch=report,comparison=stats,sha256=checksum)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd",required=True)
    for cmd in ("run","demo","batch"):
        q = sub.add_parser(cmd)
        q.add_argument("--out",required=True,type=Path)
        q.add_argument("--solver",required=True,type=Path)
        if cmd!="demo":
            q.add_argument("--job" if cmd=="run" else "--list",required=True,type=Path)
            q.add_argument("--capture",type=Path)
        else:
            q.add_argument("--motion",choices=("circle","static"),default="circle")
            q.add_argument("--dimensions",type=int,choices=(2,3),default=3)
            q.add_argument("--arm",action="store_true")
            q.add_argument("--blockage",action="store_true")
    q = sub.add_parser("verify")
    q.add_argument("folder",type=Path)
    q.add_argument("--sha256")
    args = p.parse_args(argv)
    if args.cmd=="verify":
        schema = read_json(args.folder/"receipt.json")["schema"]
        ensure(schema in (SCHEMA,BATCH_SCHEMA),"expected a position receipt")
        return dict(sha256=verify(args.folder,schema,checksum=args.sha256))
    if args.cmd=="batch":
        return run_batch(args.list,args.solver,args.out,capture=args.capture)
    if args.cmd=="run":
        return run(read_json(args.job),args.solver,args.out,root=args.job.parent,capture=args.capture)
    cfg = dict(demo=args.motion,dimensions=args.dimensions)
    if args.arm:
        cfg["lever_flu_m"] = [1.,.7,.3]
    if args.blockage:
        cfg["masks"] = [dict(from_s=20,to_s=40,drop=["C04","C05","C06","C07","C08"])]
    if args.dimensions==2:
        cfg["up_m"] = .6
    return run(cfg,args.solver,args.out)


if __name__=="__main__":
    try:
        result = main()
        print(json.dumps(result,ensure_ascii=False,allow_nan=False))
        if result.get("batch",{}).get("failures"):
            sys.exit(2)
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,ArithmeticError) as exc:
        print("Position replay failed:",exc,file=sys.stderr)
        sys.exit(2)
