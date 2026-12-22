"""Stratify a 20 MHz PRS report by estimated RX gain intervals, offline.

Inputs are capture.json and an estimate.analyze per-frame or backfill report.
The caller must retain the original IQ, TX schedule and measured SSB evidence.
The report alone cannot prove their provenance or identify a substituted anchor.
"""
import argparse
from collections import Counter
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import sys

if __package__:
    from . import estimate as e
else:
    import estimate as e


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _tick(x):
    if isinstance(x, str) and x.isascii() and x.isdecimal():
        x = int(x)
    return e._uint(x)


def _capture(meta, report):
    n = e._uint(meta["samples_written"])
    _require(meta["kind"] == "raw_iq_capture" and meta["format"] == "sc16_le"
             and meta["complete"] is True and meta["status"] == "complete"
             and meta["continuous_prefix"] is True and meta["error"] is None
             and "rejected_block" not in meta and "rx_error" not in meta
             and n > 0 and n == meta["samples_received"] == meta["target_samples"]
             and (not meta.get("finite_samples") or
                  (meta["finite_samples"] == n and meta["end_of_burst"] is True))
             and meta["file_bytes"] == 4*n, "incomplete or discontinuous recording")
    first = _tick(meta["first_timestamp_tick"])
    actual = meta["actual"]
    rx, tx = e._rate(report["rx_hz"]), e._rate(report["tx_hz"])
    _require(first == e._uint(report["first_master_tick"]) == _tick(meta["first_hardware_sample"])
             and meta["first_hardware_sample_frac"] == 0 and first+n <= 2**64
             and meta["ticks_per_sample"] == 1 and rx == e._rate(actual["sample_rate_hz"])
             and meta["timestamp_rate_hz"] == actual["master_clock_rate_hz"]
             and math.isclose(meta["timestamp_rate_hz"], float(rx), rel_tol=1e-12),
             "wrong first sample or timestamp grid")
    epoch = actual.get("pps_epoch") or {}
    session = epoch.get("session_id")
    _require(report.get("session", session) == session and
             (not epoch or (session and tx == e._rate(epoch["tx_rate_hz"]))),
             "wrong session or TX rate")
    requested = meta["requested"]
    _require(report["rb"] in e.START_RB and requested.get("prs20_rb", report["rb"]) == report["rb"]
             and abs(actual["center_freq_hz"]-3_604_800_000) < .5
             and abs(actual["bandwidth_hz"]-20_000_000) < .5
             and math.floor(float(rx)*requested["duration_s"]+.5) == n, "wrong profile or length")
    return n, first, rx, tx, session


def _gain(x):
    _require(type(x) in (float, int) and 0 <= x <= 76, "invalid RX gain")
    return x


def _segments(meta, n):
    control = meta["rx_gain_control"]
    gain = _gain(control["initial_db"])
    _require(control["ok"] is True and gain == meta["actual"]["rx_gain_db"]
             and isinstance(control["events"], list), "unverified gain history")
    segments, transitions = [], []
    start = 0
    for event in control["events"]:
        a, b = e._uint(event["start_sample"]), e._uint(event["end_sample"])
        _require(event["status"] == "applied" and start <= a < b <= n, "invalid gain transition")
        segments.append(dict(segment=len(segments)+1, gain_db=gain, start_sample=start, end_sample=a))
        gain, start = _gain(event["actual_db"]), b
        transitions.append(dict(start_sample=a, end_sample=b, actual_db=gain))
    segments.append(dict(segment=len(segments)+1, gain_db=gain, start_sample=start, end_sample=n))
    return [s for s in segments if s["start_sample"] < s["end_sample"]], transitions


def _check_windows(report, n, first, rx, tx):
    """Check the schedule, estimator timing and both controls against file bounds."""
    backfill = report["method"] == "first-anchor-backfill"
    _require((report["schema"], report["method"]) in
             (("prs20-v1", "ssb-guided"), ("prs20-v2", "first-anchor-backfill"))
             and report["complete"] is True and report["controls_passed"] is True
             and report["calibrated"] is False and report["valid"] > 0, "unverified PRS report")
    schedule = e._schedule(report["windows"])
    t0, t1 = schedule[0][2], schedule[-1][2]
    _require(t0-e.PERIOD < first*tx/rx <= t0 and t1 < (first+n)*tx/rx <= t1+e.PERIOD
             and len(schedule) == report["planned"], "schedule does not cover recording")
    anchor = next((s for s in schedule if s[1] is not None), None)
    _require(anchor and report["ssb_matched"] == sum(s is not None for _,s,_ in schedule),
             "missing SSB anchor")
    if backfill:
        b = report["backfill"]
        _require((b["anchor_sfn"], b["anchor_ssb_sample"], b["anchor_tx_prs_cp_tick"]) == anchor,
                 "incorrect backfill anchor")
    for name, seq, shift in (("", 37, 0), ("wrong_id", 38, 0), ("odd_frame", 37, e.PERIOD//2)):
        group = report["controls"][name] if name else report
        counts = Counter(w["status"] for w in group["windows"])
        _require(group["sequence_id"] == seq and group["shift_samples"] == shift
                 and len(group["windows"]) == len(schedule) and counts == group["counts"]
                 and counts["ok"] == group["valid"] and not (name and group["valid"])
                 and counts["ok"]+counts["rejected"] == group["attempted"] > 0,
                 "inconsistent detection or negative control")
        for row, (sfn, ssb, tick) in zip(group["windows"], schedule):
            origin = ssb
            if backfill:
                origin = anchor[1] + tick-anchor[2]
                prediction = "backfill" if tick < anchor[2] else "forward" if tick > anchor[2] else "anchor"
                _require(row["predicted_ssb_sample"] == origin and row["prediction"] == prediction,
                         "wrong predicted SSB")
            pos = None if origin is None else origin+e.PREDICT+shift
            status = row["status"]
            _require(row["sfn"] == (sfn+bool(shift)) % 1024 and row["ssb_sample"] == ssb
                     and (ssb is None or ssb < n) and row.get("predicted_file_sample") == pos,
                     "misaligned PRS or control window")
            if pos is None:
                _require(status == "no_ssb", "search without SSB")
            elif pos < 0 or pos+e.SPAN > n:
                _require(status == "edge", "truncated PRS search")
            else:
                _require(status in ("ok", "rejected"), "missing search")
            if status == "ok":
                sample = row["file_sample"] + Fraction(str(row["residual_samples"]))
                delay = (first+sample)/rx - tick/tx
                _require(abs(sample-pos) <= e.RADIUS and abs(delay)*e.FS <= 512
                         and row["rx_tick"] == int(first+sample)
                         and row["rx_frac"] == float(first+sample-row["rx_tick"])
                         and row["raw_ns"] == float(delay*10**9), "misaligned PRS delay")


def summarize(meta, report):
    """Return a fresh report. Segment numbers start at 1, sample intervals are [a,b)."""
    n, first, rx, tx, session = _capture(meta, report)
    segments, transitions = _segments(meta, n)
    _check_windows(report, n, first, rx, tx)
    windows = []
    for w in report["windows"]:
        row = {key:w.get(key) for key in ("sfn", "tx_prs_cp_tick", "ssb_sample", "prediction",
                                         "predicted_file_sample", "status", "reason", "raw_ns")}
        row.update(classification="no_ssb", segment=None, gain_db=None)
        windows.append(row)
        pos = row["predicted_file_sample"]
        if pos is None:
            continue
        start, end = pos-e.PREDICT, pos+e.SPAN
        if row["ssb_sample"] is not None:
            start = min(start, row["ssb_sample"])
            end = max(end, row["ssb_sample"]+1)
        row.update(start_sample=start, end_sample=end)
        if start < 0 or end > n:
            row["classification"] = "edge"
            continue
        row["classification"] = "transition"
        for seg in segments:
            if seg["start_sample"] <= start and end <= seg["end_sample"]:
                row.update(classification="stable", segment=seg["segment"], gain_db=seg["gain_db"])
                break
    for seg in segments:
        rows = [w for w in windows if w["segment"] == seg["segment"]]
        valid = [w for w in rows if w["status"] == "ok"]
        seg.update(planned=len(rows), attempted=sum(w["status"] in ("ok", "rejected") for w in rows),
                   valid=len(valid), backfilled=sum(w["prediction"] == "backfill" for w in valid),
                   raw_ns=e.stats([w["raw_ns"] for w in valid]))
    return dict(schema="prs20-gain-windows-v1", offline=True, calibrated=False, session=session,
                method=report["method"], first_master_tick=first, samples_written=n,
                transition_timing="estimated_with_guard", transitions=transitions, segments=segments,
                counts=dict(Counter(w["classification"] for w in windows)), windows=windows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for arg in ("--meta", "--report", "--out"):
        parser.add_argument(arg, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        for path in (args.meta, args.report, args.out):
            _require(not path.as_posix().startswith("//"), "local files only")
        meta, report = args.meta.read_bytes(), args.report.read_bytes()
        capture = json.loads(meta)
        if "rx_gain_control" in capture["requested"]:
            sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
            from ui import rx_gain_audit
            rx_gain_audit.verify(capture, capture["requested"]["rx_gain_control"],
                                 args.meta.with_name("rx_gain_events.jsonl"))
        result = summarize(capture, json.loads(report))
        result.update(meta_sha256=hashlib.sha256(meta).hexdigest(),
                      report_sha256=hashlib.sha256(report).hexdigest())
        text = json.dumps(result, indent=2, allow_nan=False)
        with args.out.open("x", encoding="utf8") as out:
            out.write(text+"\n")
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
