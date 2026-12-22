"""Offline Windows finite RX diagnostics. Reads only the manifest, timing CSV and log.

The first call includes the scheduled start. Steady statistics cover subsequent
consecutive full-sized reads until the first short, final partial or failed read.
Drift is elapsed host time between UHD returns minus the sample duration, anchored
at the first return. It does not identify where a delay or an overflow originated.
"""
import argparse
import csv
import json
import math
from pathlib import Path
import re
import statistics


def _stats(values):
    if not values:
        return None
    values = sorted(values)
    # Linear interpolation between adjacent order statistics.
    p = .99 * (len(values)-1)
    lo = int(p)
    return dict(p50=statistics.median(values),
                p99=values[lo] + (p-lo)*(values[math.ceil(p)]-values[lo]),
                max=values[-1])


def _call(i, r):
    gap = r["between_uhd_ns"]
    return dict(call=i+1, requested=r["requested"], returned=r["returned"],
                gap_us=None if gap is None else gap/1e3, uhd_ms=r["uhd_ns"]/1e6,
                receive_ok=r["receive_ok"], accepted=r["accepted"])


def summarize(folder):
    """Summarize one run. timing_ok checks log evidence, not the process exit code or IQ."""
    folder = Path(folder)
    paths = [folder/name for name in ("timing.json", "capture.json") if (folder/name).is_file()]
    if len(paths) != 1:
        raise ValueError("expected exactly one of timing.json and capture.json")
    m = json.loads(paths[0].read_text(encoding="utf8"))
    log = (folder/"capture.log").read_text(encoding="utf8", errors="replace")
    frees = re.findall(r"^UHD_RELEASE (\w+) (\w+) t_ns=(\d+)$", log, re.M)
    release = [(name, state) for name in ("rx_metadata_free", "rx_streamer_free", "usrp_free")
               for state in ("begin", "ok")]
    release_ok = [(n, s) for n, s, _ in frees] == release
    free_ms = (int(frees[-1][2])-int(frees[-2][2]))/1e6 if release_ok else None
    rows = []
    trace = folder/"rx_timing.csv"
    if trace.is_file():
        with trace.open(encoding="utf8", newline="") as f:
            rows = [{k:int(v) if v else None for k,v in r.items()} for r in csv.DictReader(f)]

    target, received = m["target_samples"], m["samples_received"]
    block = m["requested"]["block_samples"]
    fs = (m.get("actual") or {}).get("sample_rate_hz")
    step = m.get("ticks_per_sample")
    first = int(m["first_timestamp_tick"]) if m.get("first_timestamp_tick") is not None else -1
    contiguous = (first >= 0 and step in (1, 2) and fs is not None and fs > 0 and
                  math.isclose(m["timestamp_rate_hz"], fs*step, rel_tol=1e-12))
    n = accepted = 0
    full = 0
    for i,r in enumerate(rows):
        if r["accepted"] != 1:
            continue
        count = r["returned"]
        contiguous = (contiguous and accepted == i and r["receive_ok"] == 1
                      and r["offset_samples"] == n and r["timestamp_tick"] == first + step*n
                      and 0 < count <= r["requested"] == min(block, target-n))
        if i == full and contiguous and count == block:
            full += 1
        accepted += 1
        n += count
    contiguous &= n == received and n > 0
    steady = rows[1:full]
    drift = []
    elapsed = 0
    for i,r in enumerate(steady, 1):
        elapsed += r["between_uhd_ns"] + r["uhd_ns"]
        drift.append(elapsed/1e6 - i*block*1e3/fs)
    timing = paths[0].name == "timing.json"
    status = "measured" if timing else "complete"
    ok = (m["status"] == status and m["benchmark_passed" if timing else "complete"] is True
          and m.get("error") is None and contiguous and release_ok and m.get("end_of_burst") is True
          and received == target == m.get("finite_samples")
          and accepted == len(rows) == m.get("timing_rows"))
    # Cap extra details if there are repeated short reads. A final target-sized
    # partial block belongs in the tail even on an otherwise successful run.
    tail_start = max(1, full)
    return dict(folder=str(folder), status=m["status"], phase=m.get("phase"), error=m.get("error"),
                samples_received=received, target_samples=target, sample_rate_hz=fs,
                accepted_calls=accepted, calls=len(rows), ticks_contiguous=contiguous,
                end_of_burst=m.get("end_of_burst"), release_ok=release_ok, usrp_free_ms=free_ms,
                timing_ok=ok, first_call=_call(0, rows[0]) if rows else None,
                steady_calls=len(steady), gap_us=_stats([r["between_uhd_ns"]/1e3 for r in steady]),
                uhd_ms=_stats([r["uhd_ns"]/1e6 for r in steady]),
                drift_ms=dict(min=min(drift), max=max(drift), last=drift[-1]) if drift else None,
                tail_calls=max(0, len(rows)-tail_start),
                tail=[_call(i, rows[i]) for i in range(max(tail_start, len(rows)-4), len(rows))])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    print(json.dumps(summarize(parser.parse_args().folder), indent=2, allow_nan=False))
