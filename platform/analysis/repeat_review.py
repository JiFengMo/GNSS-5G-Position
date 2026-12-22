"""Audit every delay series on a declared group of trials without fitting a range model."""
from __future__ import annotations

import argparse
from collections import Counter,defaultdict
import csv
import json
from pathlib import Path
import sys

from artifacts import HERE,code_versions,ensure,environment,finish,job,lines,read_json,save_new,verify
from calibration import INPUT,Trial,as_folder,finite,stats

SCHEMA = "toa-delay-review/v1"
MEASURES = ("raw_ns","phase_ns","first_ns","readback_seconds_ns","pps_sensitivity_ns")
RESIDUALS = ("phase_minus_peak_ns","first_minus_peak_ns","prs_minus_ssb_ns","five_minus_single_median_ns")
CONDITIONS = ("phase_status","first_status","reason","path_model")
FIELDS = ["trial","link_id","profile","series","index","first_index","periods","status","reason",
          "submitted","confirmed","tx_db","rx_db","gain_transition","wrong_id","odd_frame",
          "tx_pps_error_ticks","rx_pps_error_ticks","phase_status","first_status","path_model","votes",
          "quality","uses_future_anchor","srs_singles_ok",*MEASURES,*RESIDUALS]


def versions():
    return code_versions([HERE/i for i in ("repeat_review.py","calibration.py","artifacts.py")])


def examine(path):
    root = as_folder(path)
    report = read_json(root/"C/report.json")
    first = "srs.single" if "srs.single" in report["measurements"] else "ssb.peak"
    return Trial(root,first,"raw_ns")


def paired_delta(name,r,others):
    """Match on actual scheduled periods. Never use the nearest measured delay."""
    ans = {}
    if r["status"]=="ok":
        ensure(finite(r["raw_ns"]),"accepted row without peak")
        for metric in ("phase","first"):
            value = r.get(metric+"_ns")
            if finite(value):
                ans[metric+"_minus_peak_ns"] = value-r["raw_ns"]
    if name=="prs.guided":
        peer = others["ssb.peak"].get(r["first_index"])
        ensure(peer and peer["periods"]==r["periods"]==1,"missing associated SSB period")
        if r["status"]==peer["status"]=="ok":
            ensure(peer["segment"]==r["segment"] and peer["sfn"]==r["sfn"],"SSB and PRS period mismatch")
            ans["prs_minus_ssb_ns"] = r["raw_ns"]-peer["raw_ns"]
    if name=="srs.five":
        start,count = r["first_index"],r["periods"]
        group = [others["srs.single"][z] for z in range(start,start+count)]
        ensure(1<=count<=5 and all(x["periods"]==1 for x in group),"invalid SRS grouping")
        values = [x["raw_ns"] for x in group if x["status"]=="ok"]
        ans["srs_singles_ok"] = len(values)
        if r["status"]=="ok" and values and count==5:
            ans["five_minus_single_median_ns"] = r["raw_ns"]-stats(values)["median"]
    return ans


def read_trial(trial):
    buckets = {name:{} for name in trial.data["measurements"]}
    periods = Counter()
    for row in lines(trial.root/"C/diagnostics.jsonl"):
        key = row["signal"]+"."+row["method"]
        ensure(key in buckets and row["first_index"]==periods[key] and row["periods"]>0,
               "non-contiguous or unknown measurement series")
        buckets[key][row["first_index"]] = row
        periods[key] += row["periods"]
    for name,items in buckets.items():
        info = trial.data["measurements"][name]
        ensure(info["rows"]==len(items) and info["periods"]==periods[name],"incomplete delay journal")
    return buckets


def intervals(rows):
    state = None
    points = []
    def finish_group():
        a,b = points[0],points[-1]
        values = [r["raw_ns"] for r in points if r["status"]=="ok"]
        return dict(first=a["first_index"],stop=b["first_index"]+b["periods"],
                    assigned=state[0],tx_db=state[1],rx_db=state[2],rows=len(points),
                    accepted=len(values),peak_ns=stats(values))
    for row in rows:
        assigned = row.get("gain_transition") is False and all(finite(row.get(k)) for k in ("tx_db","rx_db"))
        pair = (True,row["tx_db"],row["rx_db"]) if assigned else (False,None,None)
        if points and state!=pair:
            yield finish_group()
            points = []
        state = pair
        points.append(row)
    if points:
        yield finish_group()


def describe(trial,index,series,buckets,writer):
    controls = Counter()
    failure = Counter()
    details = defaultdict(Counter)
    values = defaultdict(list)
    gains = defaultdict(list)
    singles = Counter()
    anchors = flags = received = 0
    for r in buckets[series].values():
        item = {k:r.get(k) for k in FIELDS}
        item.update(trial=index,link_id=trial.id,profile=trial.chain["profile"],series=series)
        extras = paired_delta(series,r,buckets)
        item.update(extras)
        for key in CONDITIONS:
            if item.get(key) is not None:
                details[key][str(item[key])] += 1
        for ctrl in ("wrong_id","odd_frame"):
            if item[ctrl]:
                controls[ctrl+"."+item[ctrl]] += 1
        ok = r["status"]=="ok"
        if ok:
            received += 1
            for k in (*MEASURES,*RESIDUALS):
                if finite(item[k]):
                    values[k].append(item[k])
        else:
            failure[item["reason"] or r["status"]] += 1
        if "srs_singles_ok" in extras:
            singles[str(extras["srs_singles_ok"])] += 1
        anchors += int(bool(r.get("uses_future_anchor")))
        good = r.get("gain_transition") is False and all(finite(r.get(k)) for k in ("tx_db","rx_db"))
        flags += int(not good)
        if good:
            gains[r["tx_db"],r["rx_db"]].append(r["raw_ns"] if ok else None)
        writer.writerow(item)
    n = len(buckets[series])
    original = trial.data["measurements"][series]
    ensure(n==received+sum(failure.values()) and received==original["accepted"],"different acceptance totals")
    gains_report = [dict(tx_db=pair[0],rx_db=pair[1],rows=len(v),accepted=sum(finite(x) for x in v),
                         peak_ns=stats(x for x in v if finite(x))) for pair,v in sorted(gains.items())]
    fixed = len(gains)==1 and not flags
    readings = {k:stats(values[k]) for k in (*MEASURES,*RESIDUALS)}
    return dict(series=series,rows=n,accepted=received,missing=n-received,failures=dict(failure),
                usable=readings,transition_or_unknown=flags,gains=gains_report,constant_gain=fixed,
                intervals=list(intervals(buckets[series].values())),
                false_detections=original["false_detections"],controls=dict(controls),
                uses_future_anchor=anchors,singles_per_window=dict(singles),conditions=dict(details))


def trial_stats(entries):
    """A trial has one vote in the between-trial summaries, irrespective of its length."""
    metrics = {}
    for k in (*MEASURES,*RESIDUALS):
        s = [r["usable"][k] for r in entries if r["usable"][k]]
        metrics[k] = dict(trials=len(s),observations=sum(d["n"] for d in s),
                          medians_ns=stats(d["median"] for d in s),
                          within_stdev_ns=stats(d["stdev"] for d in s if d["stdev"] is not None))
    return metrics


def group_trials(trials):
    groups = {}
    for t in trials:
        for name,r in t["measurements"].items():
            if not t["complete"] or not r["constant_gain"] or r["false_detections"]:
                continue
            g = r["gains"][0]
            key = (t["setup"],name,g["tx_db"],g["rx_db"],t["distance_m"])
            groups.setdefault(key,[]).append((t,r))
    out = []
    for (setup,name,tx,rx,distance),members in groups.items():
        records = [r for _,r in members]
        missing = Counter()
        for r in records:
            missing.update(r["failures"])
        out.append(dict(profile=members[0][0]["profile"],setup=setup,series=name,tx_db=tx,rx_db=rx,
                        physical=members[0][0]["physical"],distance_m=distance,trials=[t["index"] for t,_ in members],
                        rows=sum(r["rows"] for r in records),accepted=sum(r["accepted"] for r in records),
                        failures=dict(missing),metrics=trial_stats(records)))
    return out


def summaries(out,report):
    with (out/"groups.csv").open("x",encoding="utf8",newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["profile","physical","setup","series","tx_db","rx_db","distance_m","trials","rows",
                         "accepted","metric","available_trials","available_rows","within_sd_min_ns",
                         "within_sd_max_ns","median_min_ns","median_max_ns","median_span_ns"])
        for g in report["groups"]:
            for k,v in g["metrics"].items():
                s = v["within_stdev_ns"] or {}
                m = v["medians_ns"] or {}
                writer.writerow([g["profile"],g["physical"],g["setup"],g["series"],g["tx_db"],g["rx_db"],
                                 g["distance_m"],len(g["trials"]),g["rows"],g["accepted"],k,v["trials"],
                                 v["observations"],s.get("minimum"),s.get("maximum"),m.get("minimum"),
                                 m.get("maximum"),m.get("span") if v["trials"]>=2 else None])
    with (out/"intervals.csv").open("x",encoding="utf8",newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["trial","link_id","profile","series","first_period","stop_exclusive","assigned",
                         "tx_db","rx_db","rows","accepted","median_ns","stdev_ns"])
        for t in report["trials"]:
            for name,r in t["measurements"].items():
                for g in r["intervals"]:
                    s = g["peak_ns"] or {}
                    writer.writerow([t["index"],t["link_id"],t["profile"],name,g["first"],g["stop"],
                                     g["assigned"],g["tx_db"],g["rx_db"],g["rows"],g["accepted"],
                                     s.get("median"),s.get("stdev")])
    with (out/"gains.csv").open("x",encoding="utf8",newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["trial","profile","series","complete","link_id","gain_basis","tx_db","rx_db",
                         "rows","accepted","median_ns","stdev_ns","total_unassigned"])
        for t in report["trials"]:
            for name,r in t["measurements"].items():
                for g in r["gains"] or [{}]:
                    s = g.get("peak_ns") or {}
                    writer.writerow([t["index"],t["profile"],name,t["complete"],t["link_id"],
                                     "fixed" if r["constant_gain"] else "window",
                                     g.get("tx_db"),g.get("rx_db"),g.get("rows"),g.get("accepted"),
                                     s.get("median"),s.get("stdev"),r["transition_or_unknown"]])


def run(results,dest,notify=lambda *_:None):
    ensure(results,"provide at least one delay result")
    roots = [as_folder(p) for p in results]
    code = versions()
    with job(dest,dict(sources=list(map(str,roots))),roots) as out:
        seen = set()
        setups = []
        entries = []
        with (out/"windows.csv").open("x",encoding="utf8",newline="") as f:
            writer = csv.DictWriter(f,FIELDS)
            writer.writeheader()
            for i,root in enumerate(roots,1):
                notify("compare",i-1,len(roots))
                trial = examine(root)
                ensure(not seen & trial.ids,"same original recording included twice")
                seen.update(trial.ids)
                if trial.chain not in setups:
                    setups.append(trial.chain)
                buckets = read_trial(trial)
                data = {k:describe(trial,i,k,buckets,writer) for k in buckets}
                verify(root,INPUT,checksum=trial.seal)
                entries.append(dict(index=i,setup=setups.index(trial.chain)+1,profile=trial.chain["profile"],
                                    link_id=trial.id,sha256=trial.seal,physical=trial.physical,complete=trial.complete,
                                    state=trial.inputs["state"],measurements=data,distance_m=trial.truth()))
        report = dict(schema=SCHEMA,calibrated=False,units="ns",setups=setups,trials=entries,
                      groups=group_trials(entries),group_basis="complete_same_setup_fixed_gains_same_declared_distance",
                      unknown_distance_is_not_verified=True,clock_adjustment_applied=False)
        summaries(out,report)
        save_new(out/"report.json",report)
        ensure(versions()==code,"review code changed")
        tag = finish(out,SCHEMA,dict(code=code,environment=environment(),sources=[e["sha256"] for e in entries]))
        notify("done",1,1)
        return dict(folder=str(out),sha256=tag,stage="review",trials=len(entries),groups=len(report["groups"]),
                    incomplete=sum(not e["complete"] for e in entries))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    actions = p.add_subparsers(dest="action",required=True)
    q = actions.add_parser("run")
    q.add_argument("--out",type=Path,required=True)
    source = q.add_mutually_exclusive_group(required=True)
    source.add_argument("--results",type=Path,nargs="+")
    source.add_argument("--list",type=Path,help="JSON array of delay result paths relative to the list")
    e = actions.add_parser("export",help="self-contained local HTML report")
    e.add_argument("folder",type=Path)
    e.add_argument("--out",type=Path,required=True)
    e.add_argument("--ledger",type=Path,help="optional matching, private attempt ledger CSV")
    e.add_argument("--sha256")
    v = actions.add_parser("verify")
    v.add_argument("folder",type=Path)
    v.add_argument("--sha256")
    a = p.parse_args(argv)
    if a.action=="export":
        from campaign_report import render
        return render(a.folder,a.out,a.ledger,a.sha256)
    if a.action=="verify":
        return dict(sha256=verify(a.folder,SCHEMA,checksum=a.sha256))
    if a.list:
        items = read_json(a.list)
        ensure(isinstance(items,list) and all(type(x) is str and x for x in items),"expect result path array")
        return run([a.list.parent/x for x in items],a.out)
    return run(a.results,a.out)


if __name__=="__main__":
    try:
        print(json.dumps(main(),ensure_ascii=False,allow_nan=False))
    except (ValueError,KeyError,TypeError,OSError,RuntimeError) as exc:
        print(f"{type(exc).__name__}: {exc}",file=sys.stderr)
        sys.exit(2)
