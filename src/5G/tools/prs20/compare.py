"""Post-process explicit analysis directories, without opening radios or looking up the latest run."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import statistics as st


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def need(condition, message):
    if not condition:
        raise ValueError(message)


def metrics(r, kind, rb, group, session, path):
    cases = r["controls"]
    values = [w["raw_ns"] for w in r["windows"] if w["status"]=="ok"]
    attempted = len(r["windows"])
    need(len(values)==r["valid"] and all(map(math.isfinite,values)), "invalid measurement count")
    need(set(cases)=={"odd_frame","wrong_id"}, "missing controls")
    for c in cases.values():
        need(sum(w["status"]=="ok" for w in c["windows"])==c["valid"],"invalid control count")
    # Include low-quality projections in the energy diagnostic, not in timing SD.
    energies = [w["projected_energy_fs2_samples"] for w in r["windows"]
                if w.get("projected_energy_fs2_samples",0)>0]
    sd = st.stdev(values) if len(values)>=2 else None
    ok = (r["controls_passed"] and all(c["attempted"] and c["valid"]==0 for c in cases.values()))
    return dict(signal=kind,rb=rb,allocation_mhz=round(.36*rb,2),periods=group,update_ms=20*group,
                scheduled=attempted,attempted=r["attempted"],valid=len(values),
                wrong_id=cases["wrong_id"]["valid"],wrong_time=cases["odd_frame"]["valid"],
                controls_ok=bool(ok),complete=bool(r["complete"]),
                gate=r["gates"]["min_coherence"],sd_ns=sd,sd_m=sd*.299792458 if sd is not None else None,
                median_projected_energy=st.median(energies) if energies else None,energy_windows=len(energies),
                session=session,report=str(path.resolve()),sha256=digest(path))


def load(folder,kind,rb):
    if kind=="PRS":
        p = folder/"prs/report.json"
        r = read(p)
        m = read(folder/"summary.json")
        need(m["rb"]==rb==r["rb"] and r["schema"]=="prs20-v1" and m["prs_report_sha256"]==digest(p)
             and m["prs"]["valid"]==r["valid"] and r["planned"]==len(r["windows"])
             and m["samples"]==61440000 and m["max_pair_difference_ticks"]<=1,"unexpected DL profile")
        return [metrics(r,kind,rb,1,m["session"],p)]
    p = folder/"report.json"
    r = read(p)
    g = read(folder/"grouped.json")
    need(g["session"]==r["session"] and g["single_sha256"]==digest(p)
         and g["sha256"]==r["sha256"] and r["pps_delta_ticks"]<=1,"incorrect UL provenance")
    for doc, group in [(r,1),(g,5)]:
        need(doc["profile"]==f"n78-ul20-rb{rb}" and doc["config"]["rb"]==rb
             and doc["config"]["fs"]==30720000 and doc["periods_per_group"]==group
             and len(doc["windows"])==100//group,"unexpected UL profile")
    return [metrics(r,kind,rb,1,r["session"],p),metrics(g,kind,rb,5,r["session"],folder/"grouped.json")]


def compare(rows):
    results = []
    for signal,n in (("PRS",1),("SRS",1),("SRS",5)):
        sub = {r["rb"]:r for r in rows if r["signal"]==signal and r["periods"]==n}
        if not sub:
            continue
        a,b = sub[24],sub[48]
        allowed = all(r["complete"] and r["controls_ok"] and r["sd_ns"] is not None for r in (a,b))
        ratio = b["sd_ns"]/a["sd_ns"] if allowed and a["sd_ns"]>0 else None
        delta = (10*math.log10(b["median_projected_energy"]/a["median_projected_energy"])
                 if all(r["median_projected_energy"] for r in (a,b)) else None)
        results.append(dict(signal=signal,periods=n,sd_ratio_48_over_24=ratio,
                            projection_change_db=delta,valid_24=a["valid"],valid_48=b["valid"]))
    return results


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--prs",type=Path,nargs=2,metavar=("DL24","DL48"))
    p.add_argument("--srs",type=Path,nargs=2,metavar=("UL24","UL48"))
    p.add_argument("--out",type=Path,required=True)
    a = p.parse_args()
    if not (a.prs or a.srs):
        p.error("Specify a pair of analysis directories for at least one direction")
    rows = []
    sessions = set()
    for kind,paths in (("PRS",a.prs),("SRS",a.srs)):
        for rb,folder in zip((24,48),paths or []):
            data = load(folder,kind,rb)
            session = data[0]["session"]
            need(session not in sessions,"sessions must be independent")
            sessions.add(session)
            rows.extend(data)
    out = dict(absolute_calibration=False,rows=rows,comparison=compare(rows),
               note="Within-session SD of accepted windows. Projection includes noise and interference. "
                    "No absolute distance or cross-direction ranking. Null if controls or counts insufficient.")
    a.out.mkdir(parents=True,exist_ok=False)
    with (a.out/"summary.csv").open("x",encoding="utf-8-sig",newline="") as f:
        w = csv.DictWriter(f,fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    (a.out/"summary.json").write_text(json.dumps(out,indent=2,allow_nan=False)+"\n",encoding="utf8")
    print(json.dumps(out["comparison"],indent=2))


if __name__=="__main__":
    main()
