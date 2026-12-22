"""One late B1C frame must not erase a position scheduled just before it."""
import csv
import gzip
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile

core, fixture = sys.argv[1:]
fs = 18000000
data = json.loads(gzip.decompress(Path(fixture).read_bytes()))
columns = data["tracking_columns"]
records = []
for prn, values in data["tracking"].items():
    rows = [dict(zip(columns, r), prn=int(prn)) for r in values]
    # Continue the same carrier/code model. Only C46 repeats its hard symbols.
    # Its second frame finishes just *after* the target. End the test before
    # that synthetic frame would be used as an actual transmit-time reference.
    for i in range(1810):
        old = rows[-1]
        count = int(old["sample_count"])
        rate = float(old["code_rate_hz"])
        phase = float(old["rem_code_phase"]) + count * rate / fs - 10230
        n = math.ceil((10230 - phase) * fs / rate)
        r = dict(old, epoch=int(old["epoch"]) + 1, absolute_sample=int(old["absolute_sample"]) + count,
                 rem_code_phase=phase, sample_count=n, integration_s=n / fs, pilot_q_p=1, data_i_p=1)
        if int(prn) == 46 and i < 1800:
            r.update(pilot_q_p=rows[i]["pilot_q_p"], data_i_p=rows[i]["data_i_p"])
        rows.append(r)
    records.extend(rows)
records.sort(key=lambda r: int(r["absolute_sample"]) + int(r["sample_count"]))


def check_rollover(path, *options):
    mode = "fusion" if options else "SPP"
    events = subprocess.run([core, str(path), str(fs), *options], capture_output=True, text=True, check=True)
    frames, positions = [], []
    for line in events.stdout.splitlines():
        obj = json.loads(line)
        d = obj["data"]
        if obj["kind"] == "frame" and d["valid"] and d["prn"] == 46:
            frames.append(int(d["end_sample"]))
        if obj["kind"] == "position":
            positions.append(d)
    assert len(frames) == 2 and len(positions) > 80, (mode, frames, len(positions))
    last = positions[-1]
    target = int(last["solution"]["absolute_sample"])
    assert last["solution"]["valid"] and 0 < frames[1] - target < .01 * fs, (mode, frames, target)
    late, = (o for o in last["observations"] if o["prn"] == 46)
    assert late["used"] and int(late["anchor_end_sample"]) == frames[0] <= target, mode
    samples = [int(p["solution"]["absolute_sample"]) for p in positions]
    assert all(b - a == fs // 5 for a, b in zip(samples, samples[1:])), mode
    for sample, position in zip(samples, positions):
        assert all(int(o["anchor_end_sample"]) <= sample for o in position["observations"]), (mode, sample)
    print(f"PASS: {mode} retains 200 ms cadence with a late frame and no future anchor")


with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / "rollover.csv"
    with path.open("w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=[*columns, "prn"], lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)
    check_rollover(path)
    check_rollover(path, "--fusion-observations")
