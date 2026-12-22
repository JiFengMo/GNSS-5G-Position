"""Index actual marker readings and joint 5G/GNSS IQ spans. No signal processing."""
from __future__ import annotations

import argparse
from fractions import Fraction
import json
import math
import os
from pathlib import Path
import re

from audit import Pair, events, integer_offset, signed
from recording import Recording, ensure, number, read_json, save_new, sha256


def marker_rows(plan, manifest, journal, recording=None):
    """A marker denotes a device query. It has no assumed RF simultaneity."""
    rows = []
    seen = set()
    for e in journal:
        if e["type"] != "marker":
            continue
        key = e["id"]
        tick = number(e["tick"])
        hz = number(e["master_clock_hz"])
        ensure(re.fullmatch(r"[a-f0-9]{32}",key) and key not in seen and
               e["run_id"] == plan["run_id"] and e["link_id"] == plan["link_id"] and
               e["kind"] in ("point","arrive","depart","pass") and
               hz == plan["template"]["master_clock_hz"], "invalid marker identity")
        seen.add(key)
        cost = number(e["after_ns"]) - number(e["before_ns"])
        ensure(cost >= 0 and e["time_basis"] == ("device_query" if plan["physical"] else "simulation_or_replay"),
               "invalid marker time basis")
        row = {k:e[k] for k in ("id","point","kind","distance_m","note","requested_utc","utc",
                                "run_id","link_id","time_basis","master_clock_hz","tick","before_ns","after_ns")}
        row.update(read_elapsed_ns=cost, role=plan["role"], direction=plan["direction"])
        if recording is None:
            row["position"] = "tx_log"
        else:
            hits = [s for s in recording.segments if s.first_tick <= tick < s.end_tick]
            row["position"] = "gap_or_outside" if not hits else "ambiguous"
            if len(hits) == 1:
                seg = hits[0]
                # The sample containing the tick, plus a sub-sample tick remainder.
                sample, residual = divmod(tick - seg.first_tick, recording.tps)
                row.update(position="mapped", segment=seg.index, sample=seg.sample+sample,
                           ticks_after_sample=residual, ticks_per_sample=recording.tps)
        rows.append(row)
    ensure(len(rows) == manifest.get("marker_count",0), "missing markers")
    return rows


def recorded_markers(r):
    return marker_rows(r.plan, r.manifest, events(r.file("events.jsonl"), {"marker"}), r)


def verify_link(link, terminal, companion, radio_events, sat_events):
    """Recompute the three independent bracketing witnesses from both device logs."""
    ensure(link["schema"] == "toa-lab-association/v1" and link["link_5g"] == terminal["link_id"]
           and link["link_gnss"] == companion["link_id"] and terminal["role"] == companion["role"] == "terminal"
           and terminal["physical"] is companion["physical"] is link["physical"]
           and companion["template"]["id"].startswith("gnss-") and
           not terminal["template"]["id"].startswith("gnss-"), "wrong devices or association")
    a, b = number(link["gnss_master_hz"]), number(link["terminal_master_hz"])
    ensure(a == companion["template"]["master_clock_hz"] and b == terminal["template"]["master_clock_hz"],
           "incorrect clock frequencies")
    if not link["physical"] or not link["time_mapping_verified"]:
        ensure(link["time_mapping_verified"] is False and link["gnss_minus_terminal_s"] is None,
               "false time mapping")
        return None
    ensure(terminal["serial"] != companion["serial"] and link["status"] == "consistent"
           and link["basis"] == "dual_terminal_pps_and_brackets" and not link["reason"]
           and len(link["rounds"]) == 3 and not link["unfinished"], "incomplete joint clock evidence")
    target = signed(link["gnss_minus_terminal_s"])
    saved = {}
    for dev, stream in (("terminal",radio_events), ("gnss",sat_events)):
        for row in stream:
            if row["type"] != "stamp":
                continue
            key = (dev,row["id"])
            ensure(key not in saved, "duplicate timestamp ID")
            saved[key] = row
    seen = set()
    for attempt in link["rounds"]:
        readings = attempt["samples"]
        ensure([x["device"] for x in readings] == ["gnss","terminal","gnss"], "bad query order")
        for r in readings:
            k = (r["device"],r["id"])
            ensure(k in saved and k not in seen and
                   all(saved[k][field] == r[field] for field in ("tick","before_ns","after_ns")) and
                   number(r["after_ns"]) >= number(r["before_ns"]), "unverified timestamp")
            seen.add(k)
        actual = integer_offset(*(x["tick"] for x in readings), a,b)
        ensure(actual == target == signed(attempt["offset_s"]) and attempt["inside"] is True,
               "ambiguous or inconsistent joint clock")
    return target


def time_spans(cell, gnss, gnss_minus_cell_s):
    """Intersect half-open sample intervals on an exact common integer grid.

    cell is the RX stream (base RX for SRS). Integer-second labels only.
    No sub-tick, antenna or driver-delay corrections are applied.
    """
    ensure(cell.chronological and gnss.chronological, "overlapping or reversed sample timestamps")
    cell_hz, sat_hz = (r.rate*r.tps for r in (cell,gnss))
    unit = math.lcm(cell_hz, sat_hz)
    scale, sat_scale = unit//cell_hz, unit//sat_hz
    delta = signed(gnss_minus_cell_s)*unit
    i = j = 0
    while i < len(cell.segments) and j < len(gnss.segments):
        left, right = cell.segments[i], gnss.segments[j]
        first = left.first_tick*scale + delta
        end = left.end_tick*scale + delta
        start = right.first_tick*sat_scale
        stop = right.end_tick*sat_scale
        lo,hi = max(first,start), min(end,stop)
        if lo < hi:
            def bounds(seg, t, step):
                a = seg.sample + (lo-t+step-1)//step
                b = seg.sample + (hi-t+step-1)//step
                ensure(seg.sample <= a <= b <= seg.stop, "overlap bounds")
                return dict(segment=seg.index, sample=a, stop=b, count=b-a)
            a = bounds(left,first,cell.tps*scale)
            b = bounds(right,start,gnss.tps*sat_scale)
            if a["count"] and b["count"]:
                yield dict(gnss_axis_start=str(lo), gnss_axis_stop=str(hi), units_per_second=unit,
                           five_g_rx=a, gnss=b, seconds=float(Fraction(hi-lo,unit)))
        i += int(end <= stop)
        j += int(stop <= end)


def timeline(*, pair=None, rx=None, satellite=None, association=None):
    ensure((pair is None) != (rx is None), "choose a pair or a single RX")
    cell = pair.record if pair else rx
    marker_sets = {"rx": recorded_markers(cell)}
    report = dict(schema="toa-lab-timeline/v1", sample_origin=0, stop_exclusive=True,
                  rx_run_id=cell.plan["run_id"], rx_profile=cell.template["id"],
                  rx_manifest_sha256=cell.manifest_digest, markers=marker_sets,
                  mapping_status="not_requested", sample_overlaps=[], physical=cell.plan["physical"])
    if pair:
        report["pair"] = pair.summary()
        tx = pair.tx
        marker_sets["tx"] = marker_rows(tx.plan, tx.capture, tx.journal)
    if satellite:
        ensure(association is not None, "missing time-link.json")
        terminal = pair.sides["terminal"].plan if pair else cell.plan
        journal = pair.sides["terminal"].journal if pair else events(cell.file("events.jsonl"), {"stamp"})
        other = events(satellite.file("events.jsonl"), {"stamp"})
        link = read_json(association)
        seconds = verify_link(link,terminal,satellite.plan,journal,other)
        marker_sets["gnss"] = recorded_markers(satellite)
        report.update(gnss_manifest_sha256=satellite.manifest_digest, time_link_sha256=sha256(association),
                      gnss_run_id=satellite.plan["run_id"], gnss_minus_terminal_s=seconds,
                      mapping_status="unresolved" if link["physical"] else "simulation")
        if seconds is not None:
            ensure(pair or cell.plan["role"] == "terminal", "SRS needs both physical logs")
            for r in (cell,satellite):
                rb = r.manifest["readback"]
                ensure(r.manifest["released"] and rb["clock_source"] == rb["time_source"] == "external"
                       and rb["ref_locked"] and rb["lo_locked"], "external reference unconfirmed")
                checks = list(events(r.file("events.jsonl"), {"lock_failure","pps"}))
                ensure(not any(e["type"] == "lock_failure" for e in checks)
                       and [e["index"] for e in checks if e.get("labelled")] == [0,1,2], "missing RX PPS evidence")
            delta = seconds - (pair.offset if pair and pair.srs else 0)
            spans = list(time_spans(cell,satellite,delta))
            report.update(mapping_status="overlap" if spans else "no_overlap",
                          gnss_minus_5g_rx_s=delta,sample_overlaps=spans,
                          covered_seconds=math.fsum(s["seconds"] for s in spans))
        satellite.assert_unchanged()
    else:
        ensure(association is None, "missing GNSS capture")
    seen = {}
    for name,group in marker_sets.items():
        for m in group:
            old = seen.setdefault(m["id"],dict(details={k:m[k] for k in ("point","distance_m","kind","note")},
                                                confirmed_on=[]))
            ensure(all(m[k] == v for k,v in old["details"].items()), "inconsistent label for marker")
            old["confirmed_on"].append(name)
    report["marker_receipts"] = seen
    cell.assert_unchanged()
    if pair:
        pair.unchanged()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    g = parser.add_mutually_exclusive_group(required=True)
    g.add_argument("--rx", type=Path, help="Single receive trial")
    g.add_argument("--pair", type=Path, nargs=3, metavar=("PAIR","BASE","TERMINAL"))
    parser.add_argument("--capture", type=Path, default=Path(__file__).resolve().parents[2]/"bin"/
                        ("toa-capture.exe" if os.name == "nt" else "toa-capture"))
    parser.add_argument("--joint", nargs=2, type=Path, metavar=("GNSS","TIME_LINK"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    inputs = (args.pair or [args.rx]) + (args.joint or [])
    ensure(all(not args.output.resolve().is_relative_to(p.resolve()) for p in inputs),
           "do not write inside a recording")
    result = timeline(pair=Pair(*args.pair, args.capture) if args.pair else None,
                      rx=Recording(args.rx) if args.rx else None,
                      satellite=Recording(args.joint[0]) if args.joint else None,
                      association=args.joint[1] if args.joint else None)
    save_new(args.output,result)
    print(result["mapping_status"],len(result["marker_receipts"]), "markers")


if __name__ == "__main__":
    main()
