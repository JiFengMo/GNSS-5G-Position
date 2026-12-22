"""Private 5G time-of-arrival measurements. Never sort or filter on known distance."""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from fractions import Fraction
from itertools import islice
import csv
import json
import math
from pathlib import Path
import sqlite3
from contextlib import closing

import numpy as np

from artifacts import ensure, lines, atomic_line, read_json, save_new
from audit import signal_rows
from downlink import tick
from prs20 import estimate as prs
from srs_ul20 import estimate_ul as srs

CASES = ("scheduled", "wrong_id", "odd_frame")
OBS = ("raw_ns", "phase_ns", "first_ns", "readback_seconds_ns", "pps_sensitivity_ns")
COLUMNS = ("signal", "method", "index", "first_index", "periods", "status", "reason", "submitted",
           "confirmed", "sfn", "tx_cp_tick", "rx_tick", "rx_frac", "segment", "file_sample", *OBS,
           "phase_status", "first_status", "path_model", "quality", "votes", "anchor", "prediction",
           "uses_future_anchor", "rx_db", "tx_db", "gain_transition", "tx_pps_error_ticks",
           "rx_pps_error_ticks", "wrong_id", "odd_frame")


def fraction(v):
    return Fraction(str(v))


def ok(event):
    return bool(event and event["ack_code"] == "1" and event["sent_samples"] == event["planned_samples"])


def groups(p):
    """Iterate over all *planned* periods including an unsubmitted suffix."""
    rows = signal_rows(p.tx)
    kinds = ("srs",) if p.srs else ("ssb", "prs") if p.prs else ("ssb",)
    for i in range(p.expected):
        cycle = {}
        for k in kinds:
            row = next(rows, None)
            if row:
                ensure(row["signal"] == k, "TX order changed during analysis")
            cycle[k] = row
        yield i, cycle
    ensure(next(rows, None) is None, "unexpected extra TX event")


class Clock:
    """Raw tick-domain result and two independent sensitivity checks.

    The measured rate converts a residual in ticks to ns. An alternative
    conversion using the elapsed device seconds and another using only
    *observed* matching PPS edges are diagnostics. Neither replaces raw_ns.
    """
    def __init__(self, p):
        self.rate = p.rate
        self.delta = p.delta
        self.offset = p.offset
        self.rr = fraction(p.record.hz)
        self.tr = fraction(p.tx.capture["readback"]["actual_rate_hz"])
        self.edges = {}
        self.gains = {}
        for role, side in (("rx", p.rx), ("tx", p.tx)):
            pps = defaultdict(set)
            values = [side.capture["readback"]["gain_db"]]
            before, guard = [], []
            for e in side.journal:
                if e["type"] == "gain_transition":
                    a, b, z = (int(e[k]) for k in ("before_tick","after_tick","guard_end_tick"))
                    ensure(a <= b <= z and (not before or a >= before[-1]), "unordered gain call bracket")
                    before.append(a)
                    guard.append(max(z, guard[-1] if guard else 0))
                    values.append(e["gain_db"])
                if e["type"] == "pps" and e["labelled"]:
                    edge = int(e["edge_tick"])
                elif e["type"] == "health" and "pps_tick" in e:
                    edge = int(e["pps_tick"])
                else:
                    continue
                second = (edge + p.rate//2)//p.rate
                pps[second].add(edge-second*p.rate)
            self.edges[role] = {i:next(iter(v)) for i,v in pps.items() if len(v) == 1}
            self.gains[role] = before, guard, values

    def gain(self, role, first, end):
        # Only report a stable readback if the aperture is clear of every
        # call bracket and settling guard. An unavailable readback is blank.
        a, z, v = self.gains[role]
        n = bisect_right(a, end-1)
        return None if n and z[n-1] > first else v[n]

    def annotate(self, item, cp, start, end):
        second = cp//self.rate
        item.update(tx_pps_error_ticks=self.edges["tx"].get(second),
                    rx_pps_error_ticks=self.edges["rx"].get(second+self.offset))
        tx = self.gain("tx", start, end)
        rx = self.gain("rx", start+self.delta, end+self.delta)
        item.update(tx_db=tx, rx_db=rx, gain_transition=tx is None or rx is None)

    def raw(self, rx, cp):
        return float((rx-(cp+self.delta))*1_000_000_000/self.rr)

    def time(self, row, rx):
        cp = row["tx_cp_tick"]
        sec = rx/self.rr - cp/self.tr - self.offset
        row.update(rx_tick=math.floor(rx), rx_frac=float(rx-math.floor(rx)), raw_ns=self.raw(rx, cp),
                   readback_seconds_ns=float(sec*1_000_000_000))
        a, b = row["tx_pps_error_ticks"], row["rx_pps_error_ticks"]
        if a is not None and b is not None:
            row["pps_sensitivity_ns"] = self.raw(rx+a-b, cp)


def entry(ctx, kind, method, index, sequence, rate, center=0):
    middle = sequence[center]
    row = dict(signal=kind, method=method, first_index=index, index=index+center,
               periods=len(sequence), submitted=sum(bool(e) for e in sequence),
               confirmed=sum(map(ok, sequence)), status="pending")
    if middle:
        cp = int(middle["cp_tick"])
        row.update(sfn=int(middle["sfn"]), tx_cp_tick=cp)
        first = next(r for r in sequence if r)
        last = next(r for r in reversed(sequence) if r)
        start = int(first["start_tick"])
        end = int(last["start_tick"])+rate//2000
        # Include a margin for unknown group delay within the acquisition aperture.
        ctx.annotate(row, cp, start-rate//20000, end+rate//20000)
    if row["submitted"] != len(sequence):
        row.update(status="not_sent", reason="no_tx_log")
    elif row["confirmed"] != len(sequence):
        row.update(status="unconfirmed", reason="tx_ack_or_length")
    return row


def fail(row, status, reason):
    row.update(status=status, reason=reason)
    return row


def controls(row):
    for name in CASES[1:]:
        candidate = row.get("tests", {}).get(name)
        row[name] = candidate["status"] if candidate else "not_attempted"
    return row


def estimate(row, ctx, base, target, origin, ref, *, dl):
    """Use exact integer CP ticks. Record all detector outputs even on rejection."""
    s = target["scheduled"]
    row["tests"] = target
    row.update(status=s["status"])
    for k in ("reason", "quality", "votes", "phase_status", "first_status", "path_model"):
        if k in s:
            row[k] = s[k]
    if s["status"] != "ok":
        return controls(row)
    offset = s["file_sample" if dl else "coarse_offset"] + fraction(s["residual_samples"])
    rx = origin + offset
    row["file_sample"] = base + math.floor(offset)
    raw_ns = ctx.raw(rx, ref)
    if dl and abs(raw_ns)*prs.FS > 512e9:
        row["candidate_ns"] = raw_ns
        return controls(fail(row, "rejected", "outside_short_path_window"))
    ctx.time(row, rx)
    for method in ("phase", "first"):
        v = s.get(method+"_samples")
        if v is not None:
            ns = ctx.raw(origin + fraction(v), ref)
            if dl and abs(ns)*prs.FS > 512e9:
                row[method+"_status"] = "outside_delay_window"
            else:
                row[method+"_ns"] = ns
    return controls(row)


def detect_ul(p, events, shift, seq, methods):
    """Run the unchanged kernel on one or five complete, distinct apertures."""
    rb, rec = p.template["rb"], p.record
    a = srs.profile(rb)
    left = a["search"]+a["early"]-a["normal_cp"]
    width = 2*a["search"]+a["early"]+a["fft"]
    windows, positions = [], []
    for e in events:
        cp = int(e["cp_tick"])+p.delta+shift
        at = rec.locate(cp-left, width)
        if not at:
            return dict(status="edge", reason="incomplete_or_ambiguous_aperture")
        seg, sample = at
        if positions and seg.index != positions[0][0]:
            return dict(status="edge", reason="group_crosses_gap")
        positions.append((seg.index, sample+left))
        windows.append(rec.read(sample, width))
    iq = np.concatenate(windows, axis=0)
    centers = left + np.arange(len(events))*width
    det = srs.detect(iq, centers, rb, seq, methods=methods)
    segment, ref_sample = positions[len(events)//2]
    return dict(det, segment=segment, center_sample=ref_sample, centers=[s for _,s in positions])


def measure_ul(ctx, p, seq, index, grouped):
    n = len(seq)
    row = entry(ctx, "srs", "five" if grouped else "single", index, seq, p.rate, n//2)
    if grouped and n != srs.GROUP:
        return controls(fail(row, "partial", "incomplete_group"))
    if row["status"] != "pending":
        return controls(row)
    target = {name:detect_ul(p, seq, p.rate//100 if name == "odd_frame" else 0,
                             85 if name == "wrong_id" else 84, name == "scheduled") for name in CASES}
    primary = target["scheduled"]
    row["segment"] = primary.get("segment")
    cp = row["tx_cp_tick"]
    return estimate(row, ctx, primary.get("center_sample"), target, cp+p.delta, cp, dl=False)


def uplink(ctx, p):
    ensure(p.template["pilot"]["id"] == 84 and srs.profile(p.template["rb"])["fs"] == p.rate,
           "unexpected SRS profile")
    events = groups(p)
    while group := list(islice(events, srs.GROUP)):
        for i, tx in group:
            yield measure_ul(ctx, p, [tx["srs"]], i, False)
        yield measure_ul(ctx, p, [tx["srs"] for _,tx in group], group[0][0], True)


class Match:
    """Index receiver-only results by unique scheduled occasion, including SFN wrap.

    Rows are stored in a private temporary SQLite file so memory does not
    scale with the number of complete PBCH payloads. Ambiguous alternatives
    and all unmatched observations stay in the result.
    """
    def __init__(self, db, p, decoded, out):
        self.db = db
        self.factor = p.rate//15_360_000
        self.anchors = {}
        self.unmatched = Counter()
        db.execute("create table hits (i integer, origin integer, row_json text)")
        first = next(signal_rows(p.tx), None)
        count = (p.event_count+int(p.prs))//(2 if p.prs else 1)
        cp0 = p.start+p.delta+p.template["nr"]["ssb_cp"]
        dt = p.rate//50
        with (out/"associations.jsonl").open("x", encoding="utf8", newline="\n") as results:
            for obj in lines(Path(decoded)/"observations.jsonl"):
                row = obj["observation"]
                rx = tick(row, self.factor)
                n = round((rx-cp0)/dt)
                loc = p.record.locate(math.floor(rx))
                reason = ""
                if first is None or not 0 <= n < count:
                    reason = "outside_tx_log"
                elif row["epoch"] != p.link or not row["pci"] == row["half_frame"] == row["ssb_index"] == "0":
                    reason = "different_identity"
                elif int(row["sfn"]) != (int(first["sfn"])+2*n)%1024:
                    reason = "sfn_mismatch"
                elif abs(rx-cp0-n*dt) >= p.rate//1000:
                    reason = "outside_association_window"
                elif not loc or loc[0].index != obj["segment"]:
                    reason = "ambiguous_rx_time"
                if reason:
                    self.unmatched[reason] += 1
                else:
                    origin = int(row["source"] == "redecode")
                    db.execute("insert into hits values (?,?,?)",(n,origin,json.dumps(obj)))
                atomic_line(results, dict(obj, candidate=n if not reason else None, rejection=reason))
        db.execute("create index schedule on hits(i, origin)")
        db.commit()

    def candidates(self, index, include_prior):
        return [json.loads(x) for (x,) in self.db.execute("select row_json from hits where i=? and origin<=?",
                                                          (index, int(include_prior)))]

    def predictions(self, p):
        """Find the first confirmed, directly decoded SSB in each continuous segment."""
        for i, cycle in groups(p):
            if not ok(cycle["ssb"]):
                continue
            hits = self.candidates(i, False)
            if len(hits) == 1:
                h = hits[0]
                self.anchors.setdefault(h["segment"], (i, tick(h["observation"], self.factor)))
        return self

    def projected(self, p, i, span, separation):
        matches = []
        for segment, (k, rx) in self.anchors.items():
            predicted = round(rx)+(i-k)*(p.rate//50)+separation
            position = p.record.locate(predicted, span)
            if position is not None and position[0].index == segment:
                matches.append((k, predicted, segment))
        return matches


def measure_ssb(ctx, p, matched, i, event, extend):
    row = entry(ctx, "ssb", "with_prior" if extend else "peak", i, [event], p.rate)
    if row["status"] != "pending":
        return row
    candidates = matched.candidates(i, extend)
    row["candidate_count"] = len(candidates)
    if len(candidates) != 1:
        return fail(row, "ambiguous" if candidates else "no_ssb",
                    "multiple_pbch" if candidates else "no_matching_pbch")
    obj = candidates[0]
    x = obj["observation"]
    ensure(int(x["sfn"]) == int(event["sfn"]), "SSB schedule changed")
    rx = tick(x, matched.factor)
    seg, sample = p.record.locate(math.floor(rx))
    row.update(status="ok", segment=seg.index, quality=float(x["quality"]), receiver=x, file_sample=sample,
               uses_future_anchor=x.get("uses_future_anchor", False), prediction=x["source"])
    ctx.time(row, rx)
    if fit := x.get("path_fit"):
        row["phase_status"] = fit.get("phase_status","not_exported")
        if row["phase_status"]=="ok":
            change = fraction(fit["phase_delta_samp"])
            ensure(abs(change)<Fraction(512,240)+Fraction(1,10000) and
                   0<=float(fit["phase_gate"])<=float(fit["phase_coherence"])<=1,
                   "invalid SSB phase diagnostic")
            row["phase_ns"] = ctx.raw(rx+change*matched.factor,row["tx_cp_tick"])
            row["phase_quality"] = float(fit["phase_coherence"])
        row["first_status"] = fit["reason"]
        if fit["used"] == "1":
            value = (int(x["first_tick"])+fraction(x["first_frac"]))*matched.factor
            row["first_ns"] = ctx.raw(value, row["tx_cp_tick"])
            row["first_status"] = "ok"
    return row


def detect_dl(p, origin, segment, span, shift, seq, methods):
    pos = p.record.locate(origin+shift, span)
    if pos is None or pos[0].index != segment:
        return dict(status="edge", reason="incomplete_or_ambiguous_aperture")
    part = p.record.read(pos[1], span)
    result = prs.detect(part, 0, p.template["rb"], seq, methods=methods)
    return dict(result, aperture_sample=pos[1], aperture_tick=origin+shift)


def measure_prs(ctx, p, matched, i, tx, ssb, projected):
    row = entry(ctx, "prs", "from_first" if projected else "guided", i, [tx], p.rate)
    if row["status"] != "pending":
        return controls(row)
    profile = prs._profile(p.template["rb"])
    ensure(profile.fs == p.rate and p.template["pilot"]["id"] == 37 and
           profile.predict == 3*(p.rate//2000)+p.template["pilot"]["cp_offset"]-p.template["nr"]["ssb_cp"],
           "unexpected PRS profile")
    if projected:
        options = matched.projected(p, i, profile.span, profile.predict)
        if len(options) != 1:
            if not matched.anchors:
                return controls(fail(row, "no_ssb", "no_valid_anchor"))
            return controls(fail(row, "ambiguous" if options else "edge", "no_unique_segment_prediction"))
        anchor, origin, segment = options[0]
        kind = "backfill" if i < anchor else "forward" if i > anchor else "anchor"
    else:
        if ssb["status"] != "ok":
            return controls(fail(row, "no_ssb", ssb.get("reason", "no_anchor")))
        anchor, segment, kind = i, ssb["segment"], "direct"
        origin = round(tick(ssb["receiver"], matched.factor)) + profile.predict
    row.update(anchor=anchor, prediction=kind, uses_future_anchor=i < anchor, segment=segment)
    target = {name:detect_dl(p, origin, segment, profile.span, p.rate//100 if name == "odd_frame" else 0,
                             38 if name == "wrong_id" else 37, name == "scheduled") for name in CASES}
    return estimate(row, ctx, target["scheduled"].get("aperture_sample"), target, origin,
                    row["tx_cp_tick"], dl=True)


def downlink(ctx, p, decoded, out, recover, predict):
    with closing(sqlite3.connect("")) as db:
        matched = Match(db, p, decoded, out)
        if predict and p.prs:
            matched.predictions(p)
        save_new(out/"association-summary.json", dict(unmatched=dict(matched.unmatched),
                 first_anchors={str(k):dict(index=i,rx_tick_fraction=str(rx))
                                for k,(i,rx) in matched.anchors.items()}))
        for i, cycle in groups(p):
            ssb = measure_ssb(ctx, p, matched, i, cycle["ssb"], False)
            yield ssb
            if recover:
                yield measure_ssb(ctx, p, matched, i, cycle["ssb"], True)
            if p.prs:
                yield measure_prs(ctx, p, matched, i, cycle["prs"], ssb, False)
                if predict:
                    yield measure_prs(ctx, p, matched, i, cycle["prs"], ssb, True)


class Summary:
    def __init__(self):
        self.totals = Counter()
        self.counters = defaultdict(Counter)
        self.data = defaultdict(list)

    def add(self, row):
        self.totals.update(rows=1, periods=row["periods"], submitted=row["submitted"],
                           confirmed=row["confirmed"], accepted=int(row["status"] == "ok"),
                           gain_transition=int(row.get("gain_transition", False)),
                           uses_future_anchor=int(row.get("uses_future_anchor", False)))
        for k in ("status","reason","prediction","phase_status","first_status","wrong_id","odd_frame"):
            if k in row:
                self.counters[k][row[k]] += 1
        if row["status"] == "ok":
            for k in OBS:
                if k in row:
                    ensure(math.isfinite(row[k]), "nonfinite measurement")
                    self.data[k].append(row[k])

    def result(self, expected):
        ensure(self.totals["periods"] == expected and len(self.data["raw_ns"]) == self.totals["accepted"],
               "incomplete result series")
        controls = {}
        for name in CASES[1:]:
            cases = self.counters.get(name)
            if cases:
                attempted = cases["ok"]+cases["rejected"]
                controls[name] = dict(attempted=attempted, accepted=cases["ok"],
                                      unavailable=self.totals["rows"]-attempted)
        return dict(**self.totals, counts=dict(self.counters), controls=controls,
                    false_detections=sum(c["accepted"] for c in controls.values()),
                    complete_controls=bool(controls) and all(c["unavailable"] == 0 for c in controls.values()),
                    **{k:prs.stats(self.data[k]) for k in OBS})


def setup(p):
    """Bind calibration to the actual equipment and RF path, not a project nickname."""
    def instrument(s):
        t = s.plan["template"]
        d = s.capture["readback"]
        return dict(role=s.plan["role"],direction=s.plan["direction"],serial=s.plan.get("serial") or None,
                    model=d.get("board"),channel=d.get("channel"),port=d.get("antenna",t.get("antenna")),
                    driver=d.get("uhd_version"),bandwidth_hz=d.get("bandwidth_hz",t["bandwidth_hz"]),
                    center_hz=round(d.get("center_hz",t[s.plan["direction"]+"_center_hz"])),
                    clock=d.get("clock_source"),time=d.get("time_source"),nominal_hz=t["sample_rate_hz"])
    return dict(profile=p.profile,clock_mode=p.tx.plan["clock_mode"],template_sha256=p.tx.plan["template_sha256"],
                physical=p.physical,tx=instrument(p.tx),rx=instrument(p.rx))


def process(p, out, decoded=None, recover=False, predict=False, notify=lambda *_: None):
    ctx = Clock(p)
    summaries = defaultdict(Summary)
    events = uplink(ctx,p) if p.srs else downlink(ctx,p,decoded,out,recover,predict)
    with (out/"diagnostics.jsonl").open("x", encoding="utf-8", newline="\n") as detail, \
         (out/"measurements.csv").open("x", encoding="utf-8", newline="") as sheet:
        writer = csv.DictWriter(sheet, COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in events:
            if row["method"] in ("peak","single") and not row["index"]%25:
                notify("toa", row["index"], p.expected)
            key = row["signal"]+"."+row["method"]
            summaries[key].add(row)
            writer.writerow(row)
            atomic_line(detail, row)
    data = {name:obj.result(p.expected) for name,obj in summaries.items()}
    p.unchanged()
    checks = p.summary()
    from capture_coverage import assessed
    coverage = assessed(p)
    incomplete = not coverage["complete_experiment"]
    report = dict(schema="toa-internal-delays/v1", inputs=checks,setup=setup(p),coverage=coverage,
                  survey={k:{field:side.plan.get(field) for field in ("point","project","distance_m","utc")}
                          for k,side in p.sides.items()},
                  provenance="simulation" if not p.physical else "diagnostic" if incomplete else "physical",
                  diagnostic_only=not p.physical or incomplete,
                  rx_rate_hz=p.record.hz, tx_rate_hz=float(ctx.tr), rate_hz=p.rate,
                  units="ns", calibrated=False, measurements=data,
                  time_basis="(rx_tick - (tx_cp_tick + rx_minus_tx_s * nominal_rate)) / actual_rx_rate",
                  sensitivity_only=["readback_seconds_ns","pps_sensitivity_ns"],
                  unexpected_controls=[k for k,v in data.items() if v["false_detections"]])
    save_new(out/"report.json", report)
    return report
