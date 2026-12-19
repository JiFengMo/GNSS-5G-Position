#!/usr/bin/env python3
"""Read-only regression for two continuous B1C reference replays.

Run: python3 check_b1c_cadence.py OLD_REPLAY NEW_REPLAY
Prints JSON to stdout. Requires newly recovered fixes on the original sample
grid. This is specific to a recording with uninterrupted positioning coverage.
"""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
import json
import math
from pathlib import Path


def channel(row):
    return int(row["prn"]), int(row["generation"])


def read_run(directory, check_anchors):
    summary = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
    rate = summary["sample_rate_hz"]
    total = int(summary["received_samples"])
    frames = defaultdict(list)
    fixes = {}
    used_counts = Counter()
    used_spans = []
    observations = []
    gaps = channel_gaps = 0
    with (directory / "events.jsonl").open(encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            event = json.loads(line)
            kind, d = event["kind"], event["data"]
            if kind == "gap":
                gaps += 1
            elif kind == "event" and d["event"] == "sample_gap":
                channel_gaps += 1
            elif kind == "frame" and d["valid"]:
                frames[channel(d)].append((int(d["end_sample"]), line_no))
            elif kind == "position" and d["solution"]["valid"]:
                s = d["solution"]
                sample = int(s["absolute_sample"])
                if not 0 <= sample < total or (fixes and sample <= next(reversed(fixes))):
                    raise ValueError(f"{directory}: duplicate, reversed or out-of-range fix at {sample}")
                used = [o for o in d["observations"] if o["used"]]
                if len({o["prn"] for o in used}) != len(used) or len(used) != s["satellites"] or len(used) < 4:
                    raise ValueError(f"{directory}: inconsistent satellite count at {sample}")
                if any(int(o["absolute_sample"]) != sample for o in used):
                    raise ValueError(f"{directory}: observation time differs from fix at {sample}")
                used_counts[len(used)] += 1
                if not used_spans or used_spans[-1]["satellites"] != len(used):
                    used_spans.append(dict(first_sample=sample, satellites=len(used), fixes=0))
                used_spans[-1]["fixes"] += 1
                used_spans[-1]["last_sample"] = sample
                fixes[sample] = tuple(s[k] for k in ("x_m", "y_m", "z_m"))
                if not all(math.isfinite(x) for x in fixes[sample]):
                    raise ValueError(f"{directory}: nonfinite ECEF at {sample}")
                if check_anchors:
                    for o in used:
                        observations.append((sample, line_no, channel(o), int(o["anchor_end_sample"])))

    # Look up frames by the sample at which they became usable, independent of
    # which other channels were already processed in the same block.
    ends = {key: [end for end, _ in rows] for key, rows in frames.items()}
    for key, times in ends.items():
        if times != sorted(set(times)) or times[0] <= 0 or times[-1] > total:
            raise ValueError(f"{directory}: inconsistent frame times for PRN/generation {key}")
    for sample, line_no, key, anchor in observations:
        index = bisect_right(ends.get(key, []), sample) - 1
        expected = ends[key][index] if index >= 0 else None
        if anchor != expected or frames[key][index][1] >= line_no:
            raise ValueError(f"{directory}: fix {sample}, PRN/generation {key}, "
                             f"anchor_end_sample {anchor}, latest complete frame {expected}")

    n_frames = sum(map(len, ends.values()))
    if not fixes or len(fixes) != int(summary["valid_fixes"]) or n_frames != int(summary["valid_frames"]):
        raise ValueError(f"{directory}: no fixes or event counts disagree with summary")
    samples = list(fixes)
    intervals = Counter(b - a for a, b in zip(samples, samples[1:]))
    dropped, overruns = int(summary["queue_dropped_samples"]), int(summary["queue_overruns"])
    continuous = (summary["complete"] is True and not (gaps or channel_gaps or dropped or overruns)
                  and int(summary["processed_sample"]) == total == round(rate * summary["signal_s"]))
    stats = dict(valid_fixes=len(fixes), first_sample=samples[0], last_sample=samples[-1],
                 valid_frames=n_frames, interval_samples_histogram=dict(intervals),
                 used_satellites_histogram=dict(used_counts), used_satellite_spans=used_spans,
                 anchors_checked=len(observations),
                 gaps=gaps, channel_gaps=channel_gaps, queue_dropped_samples=dropped,
                 queue_overruns=overruns, continuous=continuous)
    return summary, fixes, ends, stats


def compare(old_dir, new_dir):
    old, a, frames_a, stats_a = read_run(old_dir, False)
    new, b, frames_b, stats_b = read_run(new_dir, True)
    for key in ("input_format", "sample_rate_hz", "if_hz", "received_samples", "period_ms"):
        if old[key] != new[key]:
            raise ValueError(f"Different replay parameters: {key}")
    if Path(old["input"]).name != Path(new["input"]).name or frames_a != frames_b:
        raise ValueError("Input names or valid frame identities differ")
    rate = new["sample_rate_hz"]
    step = math.floor(rate * new["period_ms"] / 1000 + 0.5)
    if step <= 0:
        raise ValueError("Invalid positioning period")
    added = sorted(b.keys() - a.keys())
    missing = sorted(a.keys() - b.keys())
    common = sorted(a.keys() & b.keys())
    errors = [math.dist(a[t], b[t]) for t in common]
    checks = dict(continuous=stats_a["continuous"] and stats_b["continuous"],
                  same_bounds=all(stats_a[k] == stats_b[k] for k in ("first_sample", "last_sample")),
                  preserved_all=not missing, added_fixes=bool(added),
                  uniform_grid=stats_b["interval_samples_histogram"] == {step: len(b) - 1})
    return dict(passed=all(checks.values()), checks=checks, old=stats_a, new=stats_b,
                step_samples=step, sample_rate_hz=rate, added_samples=added,
                added_times_s=[t / rate for t in added], missing_samples=missing,
                common_fixes=len(common), max_ecef_delta_m=max(errors, default=None),
                rms_ecef_delta_m=math.sqrt(math.fsum(x*x for x in errors) / len(errors)) if errors else None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", type=Path)
    parser.add_argument("new", type=Path)
    args = parser.parse_args()
    try:
        result = compare(args.old, args.new)
        print(json.dumps(result, indent=2, allow_nan=False))
    except (OSError, KeyError, TypeError, ValueError, OverflowError) as exc:
        parser.error(str(exc))
    raise SystemExit(0 if result["passed"] else 1)
