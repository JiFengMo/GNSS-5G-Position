"""Per-stop review of one moving terminal recording. Keep transitions and failures explicit."""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter,defaultdict
from fractions import Fraction
import argparse
import csv
import json
import math
from pathlib import Path
import sys

from artifacts import (HERE,DATA,atomic_line,code_versions,ensure,finish,job,lines,read_json,save_new,sha256,verify)
from audit import Endpoint,file
from timeline import marker_rows
from calibration import Trial,C,METRICS,MODEL,finite,fit_parameters,quality,stats,compensate,read_model

SCHEMA = "toa-terminal-stops/v1"


def version():
    return code_versions([HERE/x for x in ("stations.py","calibration.py","artifacts.py")]+
                         [DATA/x for x in ("audit.py","timeline.py","recording.py")])


def marker_intervals(marks,rate,guard_ms=0.):
    """No fallback to the host clock, a missing marker, or a later visit to a point."""
    ensure(finite(guard_ms) and 0<=guard_ms<86400000, "invalid settling interval")
    trim = math.ceil(Fraction(str(guard_ms))*rate/1000)
    last = -1
    current = None
    bad = []
    visits = []
    for m in marks:
        tick = int(m["tick"])
        ensure(tick>=last and int(m["master_clock_hz"])==rate,"inconsistent terminal clock")
        last = tick
        if m["distance_m"] is not None:
            ensure(finite(m["distance_m"]) and m["distance_m"]>=0,"invalid marker distance")
        if m["kind"]=="arrive":
            if current:
                bad.append(dict(id=current["id"],other=m["id"],reason="missing_departure"))
            current = m
        elif m["kind"]=="depart":
            if not current or current["point"]!=m["point"]:
                bad.append(dict(id=m["id"],other=current and current["id"],reason="unmatched_departure"))
                current = None
                continue
            first,current = current,None
            a,b = int(first["tick"])+trim,tick-trim
            points = {r["distance_m"] for r in (first,m) if r["distance_m"] is not None}
            if a>=b or len(points)>1:
                bad.append(dict(id=first["id"],other=m["id"],reason="too_short" if a>=b else "distance_conflict"))
                continue
            visits.append(dict(visit=len(visits),point=m["point"],distance_m=next(iter(points),None),
                        start_tick=a,stop_tick=b,arrival=first["id"],departure=m["id"],duration_s=(b-a)/rate))
        elif current and (m["kind"]=="pass" or m["point"]!=current["point"] or
            (m["distance_m"] is not None and current["distance_m"] not in (None,m["distance_m"]))):
            bad.append(dict(id=current["id"],other=m["id"],reason="conflicting_route_marker"))
            current = None
    if current:
        bad.append(dict(id=current["id"],reason="open_ended"))
    return visits,bad


def anchor(row,rate,seconds):
    """Bounds of the nominal scheduled CP instants in terminal device ticks."""
    t = row.get("tx_cp_tick")
    if t is None:
        return None
    period = rate//50
    n = row["index"]-row["first_index"]
    ensure(rate%50==0 and 0<=n<row["periods"],"period offset mismatch")
    start = t+rate*seconds-period*n
    return start,start+period*(row["periods"]-1)


def visit_of(span,visits,starts):
    if span is None:
        return None,"unlogged_tx"
    a,b = span
    i = bisect_right(starts,a)-1
    if i>=0 and b<visits[i]["stop_tick"]:
        return i,"in_station"
    if (i>=0 and a<visits[i]["stop_tick"]) or bisect_right(starts,b)>i+1:
        return None,"straddles_boundary"
    return None,"outside_station"


class Windows:
    def __init__(self,trial,terminal,guard_ms):
        self.t = trial
        self.side = side = Endpoint.load(terminal,"terminal")
        rec = trial.inputs["captures"]["terminal"]
        self.rate = trial.data["rate_hz"]
        tx = trial.series.startswith("srs.")
        ensure(side.digest==rec["sha256"] and side.plan["run_id"]==rec["run_id"] and
               side.plan["direction"]==("tx" if tx else "rx") and side.plan["physical"] is trial.physical
               and side.plan["template"]["master_clock_hz"]==self.rate and
               (not trial.physical or trial.inputs["whole_seconds_verified"]), "wrong terminal or unverified schedule")
        self.delta_s = 0 if tx else trial.inputs["rx_minus_tx_s"]
        ensure(type(self.delta_s) is int, "unresolved integer shift")
        self.verify_terminal()
        self.marks = marker_rows(side.plan,side.capture,side.journal)
        self.visits,self.issues = marker_intervals(self.marks,self.rate,guard_ms)
        self.starts = [z["start_tick"] for z in self.visits]
        self.guard_ms = guard_ms

    def verify_terminal(self):
        self.side.unchanged()
        for relative in ("events.jsonl","plan.json"):
            ensure(sha256(file(self.side.path,relative))==self.side.capture["files"][relative],
                   "altered terminal metadata")

    def read(self):
        for row in self.t.read():
            rng = anchor(row,self.rate,self.delta_s)
            i,status = visit_of(rng,self.visits,self.starts)
            yield row,i,status,rng
        self.verify_terminal()

    def info(self):
        return dict(basis="scheduled_signal_cp_on_terminal",rate_hz=self.rate,tx_to_terminal_s=self.delta_s,
                    marker_source="device_query" if self.t.physical else "simulation",
                    guard_ms=self.guard_ms,terminal_manifest_sha256=self.side.digest,
                    events_sha256=self.side.capture["files"]["events.jsonl"],markers=self.marks,
                    intervals=self.visits,issues=self.issues)


class Summary:
    def __init__(self):
        self.status,self.calibration = Counter(),Counter()
        self.val,self.ranges,self.errors = [],[],[]
        self.transitions = self.total = self.periods = 0
        self.gains = set()

    def add(self,r):
        self.status[r["status"]] += 1
        self.total += 1
        self.periods += r["periods"]
        self.transitions += int(bool(r.get("gain_transition")))
        self.calibration[r["calibration_status"]] += 1
        if r["status"]=="ok" and finite(r.get("selected_ns")):
            self.val.append(r["selected_ns"])
        if r["calibration_status"]=="applied":
            self.ranges.append(r["range_m"])
            if finite(r.get("error_m")):
                self.errors.append(r["error_m"])
        if r.get("gain_transition") is False:
            self.gains.add((r["tx_db"],r["rx_db"]))

    def result(self):
        return dict(rows=self.total,periods=self.periods,delays=len(self.val),status=dict(self.status),
                    transitions=self.transitions,gains=sorted(self.gains),delays_ns=stats(self.val),
                    usable_ranges=len(self.ranges),ranges_m=stats(self.ranges),calibration=dict(self.calibration),
                    nonpositive=sum(x<=0 for x in self.ranges),error_m=quality(self.errors))


def validated_model(path,tag,t,reference=None):
    model,digest = read_model(path,reference)
    ensure(model["installation"]==tag and model["series"]==t.series and model["metric"]==t.metric and
           model["setup"]==t.chain,"model must match this installation, series, algorithm and equipment")
    ensure(not any(t.ids&set(row["keys"]) for row in model["training"]),"cannot score a calibration trial")
    return model["parameters"],digest


def review(result,terminal,out,series,metric="raw_ns",*,guard_ms=0.,model=None,installation=None,
           checksum=None,notify=lambda *_:None):
    ensure(bool(model)==bool(installation) and (model or not checksum),"provide installation with model")
    t = Trial(result,series,metric)
    code = version()
    w = Windows(t,terminal,guard_ms)
    params,digest = validated_model(model,installation,t,checksum) if model else (None,None)
    src = [t.root,w.side.path]+([Path(model).resolve()] if model else [])
    with job(out,dict(sources=[str(p) for p in src],source_sha256=t.seal,series=series,metric=metric,
                  guard_ms=guard_ms,model_sha256=digest,installation=installation),src) as dest:
        save_new(dest/"timeline.json",w.info())
        groups = [Summary() for _ in w.visits]
        unassigned = defaultdict(Summary)
        total = 0
        cols = ["index","first_index","periods","status","classification","visit","point","arrival",
                "first_terminal_tick","last_terminal_tick","distance_m","tx_db","rx_db","gain_transition",
                "raw_ns","phase_ns","first_ns","selected_ns","calibration_status","offset_ns","range_m","error_m"]
        with (dest/"windows.csv").open("x",encoding="utf8",newline="") as csvfile,\
             (dest/"windows.jsonl").open("x",encoding="utf8",newline="\n") as ledger:
            writer = csv.DictWriter(csvfile,fieldnames=cols,extrasaction="ignore")
            writer.writeheader()
            for r,i,status,sp in w.read():
                if total%500==0:
                    notify("stations",total,t.summary["rows"])
                v = {} if i is None else w.visits[i]
                if params:
                    r = compensate(r,params,v.get("distance_m"))
                summary = unassigned[status] if i is None else groups[i]
                summary.add(r)
                r.update(visit=i,classification=status,point=v.get("point"),arrival=v.get("arrival"),
                         distance_m=v.get("distance_m"),first_terminal_tick=sp[0] if sp else None,
                         last_terminal_tick=sp[1] if sp else None)
                atomic_line(ledger,r)
                writer.writerow(r)
                total += 1
        visits = [dict(**v,**g.result()) for v,g in zip(w.visits,groups)]
        remaining = {k:g.result() for k,g in unassigned.items()}
        ensure(total==t.summary["rows"]==sum(r["rows"] for r in visits+list(remaining.values())),
               "lost measurement rows")
        origin = next((v for v in visits if v["delays_ns"]),None)
        fields = ["visit","point","distance_m","duration_s","rows","delays","median_ns","stdev_ns",
                  "relative_to_visit","delta_delay_m","delta_survey_m","delta_error_m","same_fixed_gains",
                  "transitions","usable_ranges","nonpositive","median_m","mean_error_m","rmse_m"]
        with (dest/"stops.csv").open("x",encoding="utf8",newline="") as f:
            csvout = csv.DictWriter(f,fields,extrasaction="ignore")
            csvout.writeheader()
            for v in visits:
                d = v["delays_ns"]
                if d:
                    v.update(relative_to_visit=origin["visit"],delta_delay_m=C*(d["median"]-origin["delays_ns"]["median"]),
                             same_fixed_gains=(v["gains"]==origin["gains"] and len(v["gains"])==1 and
                                               v["transitions"]==origin["transitions"]==0))
                    if v["distance_m"] is not None and origin["distance_m"] is not None:
                        v.update(delta_survey_m=v["distance_m"]-origin["distance_m"])
                        v.update(delta_error_m=v["delta_delay_m"]-v["delta_survey_m"])
                csvout.writerow(dict(**v,median_ns=(d or {}).get("median"),stdev_ns=(d or {}).get("stdev"),
                                   median_m=(v["ranges_m"] or {}).get("median"),mean_error_m=(v["error_m"] or {}).get("mean"),
                                   rmse_m=(v["error_m"] or {}).get("rmse")))
        if model:
            verify(model,MODEL,checksum=digest)
        ensure(version()==code,"review code changed")
        save_new(dest/"report.json",dict(schema=SCHEMA,physical=t.physical,diagnostic_only=not (t.complete and t.physical),
                 series=series,metric=metric,model_sha256=digest,installation=installation,trial=t.info(),
                 guard_ms=guard_ms,rows=total,visits=visits,issues=w.issues,unassigned=remaining,
                 interpretation="relative_to_first_visit_with_delay; absolute_only_with_independent_calibration"))
        tag = finish(dest,SCHEMA,dict(code=code,trial_sha256=t.seal,model_sha256=digest))
        notify("done",1,1)
        return dict(stage="stations",folder=str(dest),sha256=tag,rows=total,visits=len(visits),issues=len(w.issues),
                    classified=sum(v["rows"] for v in visits),calibrated=bool(model))


def train(result,terminal,out,installation,series,metric="raw_ns",*,guard_ms=0.,kind="table",
          notify=lambda *_:None):
    """Pool stops within a single training run. No validation from another stop of the same run."""
    ensure(isinstance(installation,str) and 0<len(installation.strip())<=160,"installation name required")
    t = Trial(result,series,metric)
    code = version()
    w = Windows(t,terminal,guard_ms)
    ensure(t.complete and w.visits and not w.issues and all(v["distance_m"] is not None for v in w.visits),
           "complete stop records and independently measured distances required")
    ensure(not t.known or all(v["distance_m"] in t.known and len(t.known)==1 for v in w.visits),
           "trial-level distance disagrees with point records")
    with job(out,dict(source=str(t.root),terminal=str(w.side.path),source_sha256=t.seal,series=series,
             metric=metric,installation=installation,guard_ms=guard_ms,kind=kind),[t.root,w.side.path]) as dest:
        save_new(dest/"timeline.json",w.info())
        values = defaultdict(list)
        counts = Counter()
        active = set()
        for index,(r,i,status,_) in enumerate(w.read()):
            if not index%500:
                notify("fit",index,t.summary["rows"])
            counts[r["calibration_status"] if i is not None else status] += 1
            if i is not None and r["calibration_status"]=="candidate":
                values[(r["tx_db"],r["rx_db"],i)].append(r["selected_ns"])
                active.add(i)
        ensure(len(active)==len(w.visits), "no usable observations at one or more declared calibration stops")
        cells = defaultdict(list)
        for (tx,rx,i),q in sorted(values.items()):
            d = w.visits[i]["distance_m"]
            s = stats(q)
            cells[tx,rx].append(dict(visit=i,raw_delay_ns=s,offset_ns=s["median"]-d/C))
        pooled = [dict(tx_db=a,rx_db=b,stops=rows,offset_ns=stats([c["offset_ns"] for c in rows])["median"])
                  for (a,b),rows in sorted(cells.items())]
        training = dict(t.info(),evidence="terminal_arrival_departure",counts=dict(counts),cells=pooled,
                        guard_ms=guard_ms,visits=w.visits)
        params = fit_parameters([training],kind)
        model = dict(schema=MODEL,installation=installation.strip(),setup=t.chain,series=series,metric=metric,
                     parameters=params,training=[training],metres_per_ns=C,reference="marked_surveyed_stops",
                     validation="not_evaluated")
        ensure(version()==code,"training code changed")
        save_new(dest/"model.json",model)
        tag = finish(dest,MODEL,dict(code=code,trial_sha256=t.seal))
        notify("done",1,1)
        return dict(stage="fit",folder=str(dest),sha256=tag,physical=t.physical,trials=1,visits=len(w.visits),
                    kind=kind,series=series,gain_pairs=len(params["cells"]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="op",required=True)
    for mode in ("review","train"):
        q = sub.add_parser(mode)
        for k in ("result","terminal","out"):
            q.add_argument("--"+k,type=Path,required=True)
        q.add_argument("--series",required=True)
        q.add_argument("--metric",choices=METRICS,default="raw_ns")
        q.add_argument("--guard-ms",type=float,default=0.)
        q.add_argument("--installation",required=mode=="train")
        if mode=="train":
            q.add_argument("--kind",choices=("table","affine"),default="table")
        else:
            q.add_argument("--model",type=Path)
            q.add_argument("--checksum")
    args = vars(parser.parse_args(argv))
    action = args.pop("op")
    return (review if action=="review" else train)(**args)


if __name__=="__main__":
    try:
        print(json.dumps(main(),ensure_ascii=False,allow_nan=False))
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,ArithmeticError) as exc:
        print("Stop review failed:",exc,file=sys.stderr)
        sys.exit(2)
