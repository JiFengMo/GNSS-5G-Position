#!/usr/bin/env python3
"""Private delay calibration catalogue. All inputs and models are immutable results.

Fit fixed gain cells or an affine correction within a supported calibration
region. The true distance never enters the detector or the correction lookup.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import json
import math
from pathlib import Path
from statistics import fmean, median, stdev
import sys

import numpy as np

from analyze import SCHEMA as INPUT
from artifacts import (HERE, atomic_line, code_versions, ensure, environment, finish, job,
                       lines, read_json, save_new, sha256, verify)

MODEL = "toa-calibration/v1"
RANGES = "toa-calibrated-ranges/v1"
COMPARE = "toa-repeatability/v1"
C = .299792458  # m per ns in vacuum
METRICS = ("raw_ns","phase_ns","first_ns")
BASIS = ("table","affine")
FIELDS = ["index","first_index","periods","tx_cp_tick","rx_tick","rx_frac","segment","file_sample",
          "status","reason","confirmed","tx_db","rx_db","gain_transition","wrong_id","odd_frame",
          "raw_ns","phase_ns","first_ns","selected_ns","uncorrected_m","calibration_status",
          "offset_ns","corrected_ns","range_m","truth_m","error_m","quality","uses_future_anchor"]


def finite(v):
    return type(v) in (float,int) and math.isfinite(v)


def stats(seq):
    sample = list(seq)
    if not sample:
        return None
    ensure(all(finite(x) for x in sample),"invalid statistic input")
    middle = median(sample)
    err = sorted(abs(v-middle) for v in sample)
    return dict(n=len(sample),mean=fmean(sample),median=middle,minimum=min(sample),maximum=max(sample),
                span=max(sample)-min(sample),stdev=stdev(sample) if len(sample)>1 else None,
                p95_abs_dev=err[math.ceil(.95*len(err))-1])


def quality(errors):
    if not errors:
        return None
    return dict(stats(errors),mae=fmean(map(abs,errors)),rmse=math.sqrt(fmean(v*v for v in errors)),
                p95_absolute_error=sorted(map(abs,errors))[math.ceil(.95*len(errors))-1])


def version():
    return code_versions([HERE/"calibration.py", HERE/"artifacts.py"])


def as_folder(path):
    p = Path(path).resolve(strict=True)
    return p.parent if p.name=="C" and not (p/"receipt.json").exists() else p


class Trial:
    def __init__(self, root, series, metric):
        self.root = as_folder(root)
        self.seal = verify(self.root,INPUT)
        self.data = doc = read_json(self.root/"C/report.json")
        ensure(doc["schema"]=="toa-internal-delays/v1" and doc["units"]=="ns" and
               doc["calibrated"] is False and "setup" in doc, "need fresh, raw delays with device settings")
        ensure(series in doc["measurements"] and metric in METRICS, "unavailable series or estimator")
        self.series,self.metric = series,metric
        self.summary = doc["measurements"][series]
        self.inputs = doc["inputs"]
        self.chain = doc["setup"]
        self.physical = self.inputs["physical"]
        self.id = self.inputs["link_id"]
        ensure(self.chain["profile"]==self.inputs["profile"] and self.chain["physical"] is self.physical
               and self.chain["tx"]["direction"]=="tx" and self.chain["rx"]["direction"]=="rx",
               "contradictory equipment setup")
        self.ids = set()
        for v in self.inputs["captures"].values():
            self.ids.update([v["run_id"],v["sha256"]])
        self.ids.add(self.id)
        self.known = {v["distance_m"] for v in doc["survey"].values() if v.get("distance_m") is not None}
        self.coverage = doc.get("coverage")
        covered = (self.coverage["complete_experiment"] if self.coverage is not None else
                   self.inputs["full_coverage"] and self.inputs["state"]=="completed" and
                   self.inputs.get("schema")=="toa-lab-pair-audit/v1")
        self.complete = bool(self.inputs["released"] and covered and not self.summary["false_detections"] and
                  (not self.physical or (self.inputs["whole_seconds_verified"] and not doc["diagnostic_only"])))
        ensure((self.physical and doc["provenance"] in ("physical","diagnostic")) or
               (not self.physical and doc["provenance"]=="simulation"), "incorrect acquisition origin")

    def info(self):
        return dict(link_id=self.id,keys=sorted(self.ids),result_sha256=self.seal,setup=self.chain,
                    captures=self.inputs["captures"],clock_mode=self.inputs["clock_mode"],
                    state=self.inputs["state"],full_coverage=self.inputs["full_coverage"],
                    whole_seconds_verified=self.inputs["whole_seconds_verified"],
                    complete=self.complete,metadata=self.data["survey"],coverage=self.coverage)

    def truth(self, supplied=None, required=False):
        ensure(len(self.known)<=1,"distance in the two station records disagrees")
        known = next(iter(self.known),None)
        if supplied is not None:
            ensure(finite(supplied) and (known is None or abs(supplied-known)<1e-6), "survey conflict")
            known = supplied
        ensure((known is None and not required) or (finite(known) and 0<=known<=1e9),
               "independently measured distance required")
        return known

    def read(self):
        rows = 0
        periods = 0
        for x in lines(self.root/"C/diagnostics.jsonl"):
            if x["signal"]+"."+x["method"]!=self.series:
                continue
            ensure(x["first_index"]==periods and x["periods"]>=1, "unexpected delay row index")
            periods += x["periods"]
            rows += 1
            status = "candidate"
            if x["status"]!="ok":
                status = "detector_"+x["status"]
            elif not finite(x.get(self.metric)):
                status = "estimator_unavailable"
            elif x.get("gain_transition") or not all(finite(x.get(k)) for k in ("tx_db","rx_db")):
                status = "gain_uncertain"
            elif x.get("wrong_id")=="ok" or x.get("odd_frame")=="ok":
                status = "control_hit"
            elif x["submitted"]!=x["periods"] or x["confirmed"]!=x["periods"]:
                status = "unconfirmed"
            row = {k:x.get(k) for k in FIELDS if k in x}
            row["selected_ns"] = x.get(self.metric)
            row["uncorrected_m"] = x[self.metric]*C if finite(x.get(self.metric)) else None
            row["calibration_status"] = status
            yield row
        ensure(rows==self.summary["rows"] and periods==self.summary["periods"], "missing delay rows")
        verify(self.root,INPUT,checksum=self.seal)


def trial_fit(trial, distance):
    groups = defaultdict(list)
    counts = Counter()
    for r in trial.read():
        status = r["calibration_status"]
        counts[status] += 1
        if status=="candidate":
            groups[r["tx_db"],r["rx_db"]].append(r["selected_ns"])
    ensure(trial.complete and groups, "calibration requires a complete trial with supported measurements")
    cells = []
    for (tx,rx),seq in sorted(groups.items()):
        cells.append(dict(tx_db=tx,rx_db=rx,raw_delay_ns=stats(seq),offset_ns=median(seq)-distance/C))
    return dict(trial.info(),distance_m=distance,counts=dict(counts),cells=cells)


def hull(points):
    """Convex support of measured gain pairs. No rectangular extrapolation."""
    def cross(a,b,c):
        return (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])
    def half(seq):
        ring = []
        for p in seq:
            while len(ring)>=2 and cross(ring[-2],ring[-1],p)<=0:
                ring.pop()
            ring.append(p)
        return ring
    pts = sorted(set(tuple(p) for p in points))
    ensure(pts,"no gain pairs")
    return [list(p) for p in (half(pts)[:-1]+half(reversed(pts))[:-1] if len(pts)>1 else pts)]


def contains(vertices,point):
    x,y = point
    pairs = list(zip(vertices,vertices[1:]+vertices[:1]))
    if len(vertices)<=2 and any(not min(v)-1e-8<=u<=max(v)+1e-8 for v,u in zip(zip(*vertices),point)):
        return False
    return all((b[0]-a[0])*(y-a[1])-(b[1]-a[1])*(x-a[0]) >= -1e-8 for a,b in pairs)


def fit_parameters(trials, kind):
    ensure(kind in BASIS and trials, "choose table or affine calibration")
    groups = defaultdict(list)
    for row in trials:
        for cell in row["cells"]:
            groups[cell["tx_db"],cell["rx_db"]].append(cell["offset_ns"])
    cells = [dict(gains=list(g),offset_ns=median(v),across_trials_ns=stats(v))
             for g,v in sorted(groups.items())]
    model = dict(kind=kind,cells=cells,domain=hull(groups))
    if kind=="affine":
        # Each independent run has total weight 1, split over its stable gain cells.
        # Only coordinates that varied in training can have fitted slopes.
        data = [([c["tx_db"],c["rx_db"]],c["offset_ns"],1./len(r["cells"])) for r in trials for c in r["cells"]]
        x = np.asarray([a for a,_,_ in data],dtype=float)
        w = np.sqrt([c for _,_,c in data])
        y = np.asarray([b for _,b,_ in data])
        changes = np.ptp(x,axis=0)>1e-7
        ref = np.average(x,axis=0,weights=w*w)
        design = np.column_stack((np.ones(len(data)),(x-ref)[:,changes]))
        coef,_,rank,s = np.linalg.lstsq(design*w[:,None],y*w,rcond=None)
        ensure(rank==design.shape[1] and rank>1 and len(data)>rank and s[0]<1e8*s[-1],
               "gain effects are not separately identifiable or have no residual degrees of freedom")
        gradients = np.zeros(2)
        gradients[changes] = coef[1:]
        residual = y-design@coef
        model.update(origin_db=ref.tolist(),intercept_ns=float(coef[0]),slope_ns_per_db=gradients.tolist(),
                     rank=int(rank),condition=float(s[0]/s[-1]),fit_residual_ns=stats(residual.tolist()))
    return model


def offset(model, tx, rx):
    point = [tx,rx]
    if not all(finite(v) for v in point):
        return None
    if model["kind"]=="table":
        return next((c["offset_ns"] for c in model["cells"] if c["gains"]==point),None)
    if not contains(model["domain"],point):
        return None
    return model["intercept_ns"]+sum((a-b)*k for a,b,k in
                    zip(point,model["origin_db"],model["slope_ns_per_db"]))


def manifest_paths(path):
    src = Path(path).resolve(strict=True)
    before = sha256(src)
    data = read_json(src)
    ensure(data["schema"]=="toa-surveys/v1" and type(data["trials"]) is list and data["trials"] and
           type(data["installation"]) is str and 0<len(data["installation"].strip())<=160,
           "name the antenna, reference and cable installation")
    rows = []
    for entry in data["trials"]:
        ensure({"result"}<=entry.keys()<={"result","link_id","distance_m","evidence"} and
               type(entry["result"]) is str and entry["result"],"invalid survey row")
        if entry.get("distance_m") is not None:
            ensure(entry.get("link_id") and isinstance(entry.get("evidence"),str) and entry["evidence"].strip(),
                   "a separate survey must give link_id and evidence")
        rows.append((as_folder(src.parent/entry["result"]),entry))
    return src,before,data["installation"].strip(),rows


def train(manifest, dest, series, metric="raw_ns", kind="table",notify=lambda *_:None):
    src,digest,tag,entries = manifest_paths(manifest)
    code = version()
    with job(dest,dict(manifest=str(src),sha256=digest,series=series,metric=metric,kind=kind),
             [src]+[x[0] for x in entries]) as out:
        records = []
        ids = set()
        for i,(path,entry) in enumerate(entries):
            notify("fit",i,len(entries))
            t = Trial(path,series,metric)
            ensure(t.id==entry.get("link_id",t.id) and not (t.ids & ids), "repeated or inconsistent survey trial")
            ids.update(t.ids)
            ensure(not records or records[0]["setup"]==t.chain,"do not pool different signal paths or equipment")
            data = trial_fit(t,t.truth(entry.get("distance_m"),True))
            data["evidence"] = entry.get("evidence","recorded_at_capture")
            records.append(data)
        params = fit_parameters(records,kind)
        model = dict(schema=MODEL,installation=tag,setup=records[0]["setup"],series=series,metric=metric,
                     parameters=params, training=records,metres_per_ns=C,
                     reference="independently_surveyed_static",validation="not_evaluated")
        ensure(sha256(src)==digest and version()==code, "model inputs changed during fit")
        save_new(out/"model.json",model)
        seal = finish(out,MODEL,dict(environment=environment(),code=code,manifest_sha256=digest))
        notify("done",1,1)
        return dict(folder=str(out),sha256=seal,physical=model["setup"]["physical"],trials=len(records),
                    gain_pairs=len(params["cells"]),kind=kind,series=series,stage="fit")


def read_model(path, checksum=None):
    folder = Path(path).resolve(strict=True)
    tag = verify(folder,MODEL,checksum=checksum)
    data = read_json(folder/"model.json")
    ensure(data["schema"]==MODEL and data["metres_per_ns"]==C and data["training"] and
           data["series"] and data["metric"] in METRICS and data["parameters"]["kind"] in BASIS and
           all(x["setup"]==data["setup"] for x in data["training"]), "unsupported calibration")
    return data,tag


def catalogue(root):
    """One append-only directory per setting. Keep corrupt entries visible."""
    rows = []
    for child in sorted(Path(root).resolve(strict=True).iterdir()):
        if not child.is_dir() or not (child/"model.json").is_file():
            continue
        try:
            data,tag = read_model(child)
            p = data["setup"]
            rows.append(dict(folder=str(child),sha256=tag,physical=p["physical"],installation=data["installation"],
                             profile=p["profile"],series=data["series"],metric=data["metric"],
                             gain_pairs=len(data["parameters"]["cells"]),trials=len(data["training"]),
                             kind=data["parameters"]["kind"],state="verified"))
        except (OSError,KeyError,TypeError,ValueError) as exc:
            rows.append(dict(folder=str(child),state="invalid",error=str(exc)))
    return rows


def compensate(row, params, truth):
    r = dict(row)
    if r["calibration_status"]=="candidate":
        bias = offset(params,r["tx_db"],r["rx_db"])
        if bias is None:
            r["calibration_status"]="unsupported_gain"
        else:
            dt = r["selected_ns"]-bias
            # Keep negative results visible. No clipping and no reference-dependent selection.
            r.update(calibration_status="applied",offset_ns=bias,corrected_ns=dt,range_m=dt*C)
    if truth is not None:
        r["truth_m"] = truth
        if r["calibration_status"]=="applied":
            r["error_m"] = r["range_m"]-truth
    return r


def apply(model_dir, result, installation, dest, *, checksum=None, distance_m=None, evidence=None,
          link_id=None, notify=lambda *_:None):
    model,digest = read_model(model_dir,checksum)
    ensure(installation.strip()==model["installation"],"installation does not match the calibration record")
    t = Trial(result,model["series"],model["metric"])
    ensure(model["setup"]==t.chain,"cannot apply model to a different RF path, profile or clock")
    train_ids = {k for row in model["training"] for k in row["keys"]}
    ensure(not train_ids & t.ids, "hold out both endpoints of the test trial")
    if distance_m is not None:
        ensure(link_id==t.id and isinstance(evidence,str) and evidence.strip(),"external truth needs link ID and evidence")
    truth = t.truth(distance_m)
    code = version()
    req = dict(model=str(Path(model_dir).resolve()),model_sha256=digest,source=str(t.root),
               result_sha256=t.seal,installation=installation,distance_m=truth,evidence=evidence)
    with job(dest,req,[model_dir,t.root]) as out:
        statuses = Counter()
        errors,ranges,before,paired_before = [],[],[],[]
        with (out/"ranges.jsonl").open("x",encoding="utf8",newline="\n") as events, \
             (out/"ranges.csv").open("x",encoding="utf8",newline="") as csvfile:
            table = csv.DictWriter(csvfile,FIELDS,extrasaction="ignore")
            table.writeheader()
            for i,row in enumerate(t.read()):
                if i%500==0:
                    notify("apply",i,t.summary["rows"])
                r = compensate(row,model["parameters"],truth)
                atomic_line(events,r)
                table.writerow(r)
                statuses[r["calibration_status"]] += 1
                if finite(r.get("uncorrected_m")):
                    before.append(r["uncorrected_m"])
                if r["calibration_status"]=="applied":
                    ranges.append(r["range_m"])
                    paired_before.append(r["uncorrected_m"])
                    if truth is not None:
                        errors.append(r["error_m"])
        ensure(version()==code and verify(model_dir,MODEL,checksum=digest)==digest,"model or code changed")
        doc = dict(schema=RANGES,trial=t.info(),model_sha256=digest,series=t.series,metric=t.metric,
                   installation=installation,physical=t.physical,diagnostic_only=not (t.complete and t.physical),
                   rate_hz=t.data["rate_hz"],rx_rate_hz=t.data["rx_rate_hz"],tx_rate_hz=t.data["tx_rate_hz"],
                   rx_minus_tx_s=t.inputs["rx_minus_tx_s"],raw_measurements=t.summary,
                   rows=sum(statuses.values()),statuses=dict(statuses),calibrated_count=len(ranges),
                   nonpositive=sum(z<=0 for z in ranges),all_uncorrected_m=stats(before),
                   paired_uncorrected_m=stats(paired_before),corrected_m=stats(ranges),
                   truth_m=truth,holdout_error_m=quality(errors),using_training_trials=False)
        save_new(out/"report.json",doc)
        seal = finish(out,RANGES,dict(code=code,environment=environment(),source_sha256=t.seal,
                                     model_sha256=digest))
        notify("done",1,1)
        return dict(folder=str(out),sha256=seal,stage="apply",physical=t.physical,rows=doc["rows"],
                    corrected=len(ranges),nonpositive=doc["nonpositive"],holdout=doc["holdout_error_m"])


def compare(results, dest, series, metric="raw_ns",notify=lambda *_:None):
    """Compute repeatability for any declared group, recording gain and setup differences."""
    ensure(results,"choose at least one result")
    code = version()
    trials = [Trial(path,series,metric) for path in results]
    with job(dest,dict(series=series,metric=metric,sources=[str(t.root) for t in trials]),
             [t.root for t in trials]) as out:
        rows = []
        seen = set()
        gains = set()
        for i,t in enumerate(trials):
            notify("compare",i,len(trials))
            ensure(not seen & t.ids, "duplicate recording in comparison")
            seen.update(t.ids)
            ensure(t.chain==trials[0].chain,"measurements must use the same setup and signal path")
            found = set()
            values = []
            for row in t.read():
                if row["status"]=="ok" and finite(row["selected_ns"]):
                    values.append(row["selected_ns"])
                if row.get("gain_transition") is False:
                    found.add((row["tx_db"],row["rx_db"]))
            gains.update(found)
            item = dict(t.info(),n=t.summary["rows"],accepted=len(values),delays_ns=stats(values),
                        counts=t.summary["counts"],gain_transition=t.summary["gain_transition"],
                        gains=sorted(found),false_detections=t.summary["false_detections"])
            rows.append(item)
        s = [r["delays_ns"] for r in rows if r["delays_ns"]]
        values = [v["median"] for v in s]
        report = dict(schema=COMPARE,series=series,metric=metric,physical=trials[0].physical,
                      rows=sum(r["n"] for r in rows),accepted=sum(r["accepted"] for r in rows),trials=rows,
                      medians_ns=stats(values),within_stdev_ns=stats([v["stdev"] for v in s if v["stdev"] is not None]),
                      same_fixed_gains=len(gains)==1 and all(r["gains"] and not r["gain_transition"] for r in rows),
                      all_complete=all(t.complete for t in trials),no_usable_trials=len(rows)-len(s),
                      absolute_calibration=False)
        with (out/"trials.csv").open("x",encoding="utf8",newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["link_id","physical","state","rows","selected","median_ns","mean_ns","stdev_ns",
                             "p95_abs_dev_ns","gains_tx_rx","gain_transition","false_detections"])
            for r in rows:
                a = r["delays_ns"] or {}
                writer.writerow([r["link_id"],trials[0].physical,r["state"],r["n"],r["accepted"],
                                 a.get("median"),a.get("mean"),a.get("stdev"),a.get("p95_abs_dev"),
                                 json.dumps(r["gains"]),r["gain_transition"],r["false_detections"]])
        save_new(out/"report.json",report)
        ensure(code==version(),"analysis changed")
        seal = finish(out,COMPARE,dict(code=code,environment=environment(),sources=[t.seal for t in trials]))
        notify("done",1,1)
        return dict(folder=str(out),sha256=seal,stage="compare",medians_ns=report["medians_ns"],
                    rows=report["rows"],accepted=report["accepted"],trials=len(rows),
                    same_fixed_gains=report["same_fixed_gains"],all_complete=report["all_complete"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="action",required=True)
    for name in ("train","apply","compare"):
        p = modes.add_parser(name)
        p.add_argument("--out",type=Path,required=True)
        if name!="apply":
            p.add_argument("--series",required=True,help="e.g. prs.guided or srs.five")
            p.add_argument("--metric",choices=METRICS,default="raw_ns")
        if name=="train":
            p.add_argument("--manifest",type=Path,required=True)
            p.add_argument("--kind",choices=BASIS,default="table")
        elif name=="apply":
            p.add_argument("--model",type=Path,required=True)
            p.add_argument("--result",type=Path,required=True)
            p.add_argument("--installation",required=True)
            p.add_argument("--sha256")
            p.add_argument("--distance-m",type=float)
            p.add_argument("--evidence")
            p.add_argument("--link-id")
        else:
            p.add_argument("--results",type=Path,nargs="+",required=True)
    p = modes.add_parser("list")
    p.add_argument("catalogue",type=Path)
    p = modes.add_parser("verify")
    p.add_argument("result",type=Path)
    p.add_argument("--sha256")
    a = parser.parse_args(argv)
    if a.action=="train":
        data = train(a.manifest,a.out,a.series,a.metric,a.kind)
    elif a.action=="apply":
        data = apply(a.model,a.result,a.installation,a.out,checksum=a.sha256,distance_m=a.distance_m,
                     evidence=a.evidence,link_id=a.link_id)
    elif a.action=="compare":
        data = compare(a.results,a.out,a.series,a.metric)
    elif a.action=="list":
        data = catalogue(a.catalogue)
    else:
        schema = read_json(a.result/"receipt.json")["schema"]
        ensure(schema in (MODEL,RANGES,COMPARE),"unknown calibration report")
        data = verify(a.result,schema,checksum=a.sha256)
    print(json.dumps(data,ensure_ascii=False,indent=2))


if __name__=="__main__":
    try:
        main()
    except (ValueError,KeyError,OSError,TypeError,RuntimeError) as exc:
        print(f"{type(exc).__name__}: {exc}",file=sys.stderr)
        sys.exit(2)
