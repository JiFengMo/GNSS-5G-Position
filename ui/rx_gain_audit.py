"""Offline checks of the RX gain history in a complete capture and its JSONL log."""
from fractions import Fraction
import json
import math
from pathlib import Path
import re

if __package__:
    from . import rx_gain_control
else:
    import rx_gain_control


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _uint(x):
    _require(type(x) is int and 0 <= x < 2**64, "expected unsigned integer count or timestamp")
    return x


def _tick(text):
    _require(isinstance(text, str) and re.fullmatch(r"[0-9]{1,20}", text), "invalid device tick")
    return _uint(int(text))


def _number(x):
    _require(type(x) in (int, float) and math.isfinite(x), "expected a finite number")
    return x


def _object(items):
    obj = dict(items)
    _require(len(obj) == len(items), "duplicate key in RX gain log")
    return obj


def _canonical(value):
    # Unlike dict equality this distinguishes a JSON boolean from 0 or 1.
    return json.dumps(value, sort_keys=True, allow_nan=False)


def _check_log(path, events):
    _require(not str(path).startswith(("//", "\\\\")), "expected a local RX gain log")
    with Path(path).open(encoding="utf8") as stream:
        for i, event in enumerate(events):
            line = stream.readline()
            _require(line and _canonical(json.loads(line, object_pairs_hook=_object)) == _canonical(event),
                     f"RX gain log differs at event {i+1}")
        _require(not stream.readline(), "extra data in RX gain log")


def _timeline(meta, job):
    _require(meta["complete"] is True and meta["continuous_prefix"] is True
             and meta["status"] == "complete" and meta["kind"] == "raw_iq_capture"
             and meta["error"] is None and not {"rx_error", "rejected_block", "phase"}.intersection(meta),
             "incomplete or discontinuous RX capture")
    actual = meta["actual"]
    fs = _number(actual["sample_rate_hz"])
    duration = _number(job["duration_s"])
    _require(1e6 <= fs <= 61.44e6 + 1 and 0 < duration <= 60, "invalid RX rate or duration")
    n = math.floor(fs * duration + .5)
    _require(n > 0 and all(_uint(meta[k]) == n for k in ("target_samples", "samples_received", "samples_written"))
             and _uint(meta["file_bytes"]) == 4*n, "wrong RX sample count")
    if _uint(meta["finite_samples"]):
        _require(meta["finite_samples"] == n and meta["end_of_burst"] is True, "missing RX end of burst")

    grid, stride = _number(meta["timestamp_rate_hz"]), _uint(meta["ticks_per_sample"])
    master = _number(actual.get("master_clock_rate_hz", 0))
    _require(master >= 0, "invalid master clock")
    ratio = round(master / fs)
    if ratio > 0 and math.isclose(master, ratio * fs, rel_tol=1e-12):
        _require(grid == master and stride == ratio, "wrong master clock or ticks per sample")
    else:
        _require(grid == fs and stride == 1, "invalid sample clock")
    first = _tick(meta["first_timestamp_tick"])
    sample, remainder = divmod(first, stride)
    _require(first + n*stride <= 2**64 and sample == _tick(meta["first_hardware_sample"])
             and _number(meta["first_hardware_sample_frac"]) == remainder / stride,
             "wrong first RX sample")
    # Reconstruct the hardware tick without adding fractional seconds to a large float.
    part = _number(meta["first_time_frac_s"])
    timestamp = _tick(meta["first_time_full_s"]) + Fraction(part)
    _require(0 <= part < 1 and math.floor(timestamp * Fraction(grid) + Fraction(1, 2)) == first,
             "first RX time and tick disagree")
    origin = None
    epoch = actual.get("pps_epoch") or {}
    paired = job.get("pps_epoch") == "paired_pps"
    _require(paired == (epoch.get("mode") == "paired_pps"), "mismatched paired RX epoch")
    if paired:
        tx_rate = _number(epoch["tx_rate_hz"])
        _require(stride == 1 and grid == master
                 and all(abs(rate - 30_720_000) < .5 for rate in (grid, fs, tx_rate)),
                 "invalid paired RX/TX clock")
        origin = round(_tick(epoch["first_tx_tick"]) * Fraction(grid) / Fraction(tx_rate))
    return fs, n, first, stride, origin


def _verify(meta, config, event_path):
    job = meta["requested"]
    _require(isinstance(config, dict) and _canonical(job["rx_gain_control"]) == _canonical(config),
             "RX gain configuration mismatch")
    rx_gain_control.validate(job)
    fs, n, first, stride, origin = _timeline(meta, job)
    history = meta["rx_gain_control"]
    guard = math.ceil(fs * config["settle_ms"] / 1000)
    _require(history["ok"] is True and history["error"] is None and history["mode"] == config["mode"]
             and history["bounds"] == "device_time_bracket_plus_guard"
             and history["host_clock"] == "perf_counter_ns"
             and _uint(history["settle_ms"]) == config["settle_ms"]
             and _uint(history["settle_samples"]) == guard, "invalid RX gain history or settling interval")
    current = _number(history["initial_db"])
    _require(current == job["rx_gain_db"] == _number(meta["actual"]["rx_gain_db"]), "wrong initial RX gain")
    events = history["events"]
    plan = [(math.ceil(fs * s["at_ms"] / 1000), s["rx_gain_db"]) for s in config["steps"]]
    _require(isinstance(events, list) and (not plan or len(events) == len(plan)), "missing RX gain steps")
    _check_log(event_path, events)

    seen = set()
    last_ns = last_end = 0
    last_count = 1
    for i, event in enumerate(events):
        db = _uint(event["requested_db"])
        _require(event["status"] == "applied" and not event.get("error")
                 and _number(event["previous_db"]) == current and current != db
                 and db == _number(event["actual_db"]) <= 76, "invalid RX gain change or readback")
        count = _uint(event["received_at_request"])
        limit = n
        if plan:
            offset, planned_db = plan[i]
            _require("request_id" not in event and _uint(event["planned_sample"]) == offset <= count
                     and db == planned_db, "wrong RX gain step or trigger")
            if i + 1 < len(plan):
                limit = plan[i+1][0]
        else:
            ident = event["request_id"]
            _require("planned_sample" not in event and re.fullmatch("[0-9a-f]{32}", ident)
                     and ident not in seen, "invalid or repeated manual RX request")
            seen.add(ident)
        read_ns = _uint(event["readback_ns"])
        _require(last_ns <= _uint(event["request_ns"]) <= _uint(event["set_ns"]) <= read_ns,
                 "out-of-order RX gain host timestamps")
        before, after = _tick(event["before_tick"]), _tick(event["after_tick"])
        start, end = (before - first) // stride, (after - first) // stride + 1 + guard
        _require(before <= after and last_end <= start < end < limit
                 and last_count <= count <= start + 1 and _uint(event["start_sample"]) == start
                 and _uint(event["end_sample"]) == end, "invalid RX gain sample interval")
        if origin is not None:
            phase = (before - origin) % 614400
            _require(4*30720 <= phase < 14*30720 and _uint(event["tx_phase_tick"]) == phase,
                     "RX gain change outside the paired TX gap or incorrect phase")
            if "tx_phase_after_tick" in event:
                _require(_uint(event["tx_phase_after_tick"]) == (after-origin) % 614400,
                         "wrong TX phase after RX gain change")
            if "ended_in_gap" in event:
                _require(event["ended_in_gap"] is (after < before - phase + 14*30720),
                         "wrong RX gain gap boundary")
        last_ns, last_count, last_end, current = read_ns, count, end, db
    _require(_number(history["final_db"]) == current, "wrong final RX gain")


def verify(meta, config, event_path):
    """Raise ValueError for missing or inconsistent evidence. Never access UHD."""
    try:
        _verify(meta, config, event_path)
    except (OSError, KeyError, TypeError, AttributeError, ArithmeticError, RuntimeError) as exc:
        raise ValueError(f"invalid RX gain evidence: {exc}") from exc
