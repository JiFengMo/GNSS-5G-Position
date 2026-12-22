"""Write one self-contained private HTML review from a verified delay review and optional attempt ledger."""
from __future__ import annotations

import argparse
import base64
from collections import Counter
import csv
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import statistics as st

from artifacts import sha256, ensure, read_json, verify, safe_out

SCHEMA = "toa-delay-review/v1"
HERE = Path(__file__).resolve().parent
MEASURES = ("raw_ns","phase_ns","first_ns","prs_minus_ssb_ns","five_minus_single_median_ns",
            "readback_seconds_ns","pps_sensitivity_ns","phase_minus_peak_ns","first_minus_peak_ns")
NUMBERS = ("index","first_index","periods","submitted","confirmed","tx_db","rx_db",
           "tx_pps_error_ticks","rx_pps_error_ticks",*MEASURES)
FLAGS = ("gain_transition","uses_future_anchor")
TEXT = ("status","reason","phase_status","first_status","wrong_id","odd_frame","path_model")
COLUMNS = NUMBERS+FLAGS+TEXT
ATTEMPT = ("purpose","profile","planned_s","tx_role","tx_requests_db","rx_mode","rx_start_db",
           "rx_end_db","tx_bursts","tx_acks","rx_lost","rx_segments","injected_stall_ms","usb_frames",
           "base_released","terminal_released","inactive","rx_full","code","error")


def parse(path):
    with path.open("r",encoding="utf-8-sig",newline="") as f:
        rows = csv.DictReader(f,strict=True)
        ensure(rows.fieldnames and len(set(rows.fieldnames))==len(rows.fieldnames),"duplicate or missing header")
        for r in rows:
            ensure(None not in r and None not in r.values(),"different number of fields")
            yield r


def convert(r):
    values = []
    for k in COLUMNS:
        v = r[k]
        if k in NUMBERS:
            v = float(v) if v else None
            ensure(v is None or math.isfinite(v),"invalid diagnostic value")
        if k in FLAGS:
            ensure(v in ("","False","True"),"invalid diagnostic flag")
            v = None if not v else v=="True"
        values.append(v)
    return values


def audit_windows(folder,doc):
    source = parse(folder/"windows.csv")
    for t in doc["trials"]:
        for name,s in t["measurements"].items():
            rows = []
            for _ in range(s["rows"]):
                r = next(source,None)
                ensure(r and (int(r["trial"]),r["series"],r["link_id"],r["profile"])==
                       (t["index"],name,t["link_id"],t["profile"]),"unknown or reordered observation")
                rows.append(r)
            ensure(len(rows)==s["rows"] and sum(r["status"]=="ok" for r in rows)==s["accepted"],"counts disagree")
            period = 0
            for r in rows:
                ensure(int(r["first_index"])==period and 1<=int(r["periods"])<=5
                       and period<=int(r["index"])<period+int(r["periods"]),"window gap or overlap")
                period += int(r["periods"])
            for k in MEASURES:
                values = [float(r[k]) for r in rows if r["status"]=="ok" and r[k]]
                ref = s["usable"][k] or {}
                ensure(len(values)==ref.get("n",0),"availability disagrees")
                if values:
                    ensure(abs(st.median(values)-ref["median"])<=1e-9,"median disagrees")
                    if len(values)>1:
                        ensure(abs(st.stdev(values)-ref["stdev"])<=1e-8,"sample deviation disagrees")
            s["values"] = list(map(convert,rows))
            for field in ("gains","conditions","controls","singles_per_window"):
                s.pop(field,None)
    ensure(next(source,None) is None,"unlisted trials in window log")


def assemble(folder,ledger=None,checksum=None):
    seal = verify(folder,SCHEMA,checksum=checksum)
    doc = read_json(folder/"report.json")
    ensure(doc["schema"]==SCHEMA and doc["units"]=="ns" and not doc["clock_adjustment_applied"]
           and not doc["calibrated"],"raw delay review required")
    trials = doc["trials"]
    ensure([t["index"] for t in trials]==list(range(1,len(trials)+1)) and trials,"invalid trial sequence")
    audit_windows(folder,doc)
    events = []
    expected = None
    if ledger is not None:
        expected = sha256(ledger)
        by_id = {t["link_id"]:t for t in trials}
        ensure(len(by_id)==len(trials),"repeated trial")
        for a in parse(ledger):
            n = int(a["index"])
            ensure(n==len(events)+1,"expected a complete attempt ledger")
            event = {k:a[k] for k in ATTEMPT}
            dt = datetime.fromisoformat(a["local_time"])
            event.update(index=n,time=dt.strftime("%m-%d %H:%M:%S"),trial=None)
            t = by_id.pop(a["trial"],None)
            if t:
                ensure(t["physical"] and t["complete"]==(a["purpose"]=="paired_ok") and t["profile"]==a["profile"],
                       "inconsistent attempt and analysis status")
                t["number"] = n
                event["trial"] = t["index"]
            events.append(event)
        ensure(not by_id and expected==sha256(ledger),"missing trial or changed ledger")
    else:
        for t in trials:
            t["number"] = t["index"]
    totals = {}
    for t in trials:
        if not t["complete"]:
            continue
        for name,s in t["measurements"].items():
            key = "physical" if t["physical"] else "replay"
            rec = totals.setdefault(key,{}).setdefault(name,Counter())
            rec.update(rows=s["rows"],ok=s["accepted"],trials=1,controls=s["false_detections"])
            for k in MEASURES:
                rec[k] += (s["usable"][k] or {}).get("n",0)
    for t in trials:
        for key in ("sha256","link_id"):
            t.pop(key)
    # Omit serial numbers, complete local paths and equipment descriptions.
    verify(folder,SCHEMA,checksum=seal)
    return dict(seal=seal,ledger_sha256=expected,fields=COLUMNS,metrics=MEASURES,
                trials=trials,groups=doc["groups"],totals=totals,events=events)


def render(folder,out,ledger=None,checksum=None):
    ensure(Path(out).suffix.lower()==".html","choose a new .html file")
    out = safe_out(out,[folder]+([ledger] if ledger else []))
    doc = assemble(folder,ledger,checksum)
    content = json.dumps(doc,ensure_ascii=False,allow_nan=False,separators=(",",":"))
    for k in ("<",">","&","\u2028","\u2029"):
        content = content.replace(k,"\\u%04x"%ord(k))
    html = (HERE/"campaign.html").read_text("utf8")
    script = (HERE/"campaign.js").read_text("utf8")
    signature = base64.b64encode(hashlib.sha256(script.encode("utf8")).digest()).decode("ascii")
    ensure(all(html.count(k)==1 for k in ("__PAYLOAD__","__DIGEST__","__SCRIPT__")),"invalid template")
    body = html.replace("__DIGEST__",signature).replace("__SCRIPT__",script).replace("__PAYLOAD__",content)
    out.parent.mkdir(parents=True,exist_ok=True)
    with out.open("x",encoding="utf8",newline="\n") as f:
        f.write(body)
    return dict(file=out.name,sha256=sha256(out),trials=len(doc["trials"]),attempts=len(doc["events"]),
                windows=sum(s["rows"] for t in doc["trials"] for s in t["measurements"].values()))


if __name__=="__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("review",type=Path)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--ledger",type=Path)
    p.add_argument("--sha256")
    a = p.parse_args()
    print(json.dumps(render(a.review,a.out,a.ledger,a.sha256),ensure_ascii=False))
