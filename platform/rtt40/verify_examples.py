"""Independent check of the three example reports. Never imported by solve."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
from statistics import median


def require(ok, why):
    if not ok:
        raise ValueError(why)


def check_example(root, name, shift, expected, invalid):
    folder = root/name/"solution"
    result = json.loads((folder/"rtt-result.json").read_text("utf8"))
    for file in ("report.json", "windows.csv", "observations.csv"):
        actual = hashlib.sha256((folder/file).read_bytes()).hexdigest()
        require(actual == result["files"][file], "result hash mismatch: "+file)
    report = json.loads((folder/"report.json").read_text("utf8"))
    require(report["physical"] is False and report["trial"] == "rtt40-"+name, "expected simulation")
    require((report["offset_cycles"], report["overlap"], report["valid"]) ==
            (shift, expected, expected-len(invalid)), "unexpected pair count")
    with (folder/"windows.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    require(len(rows) == shift+expected, "missing planned rows")
    errors, motion, stationary = [], [], []
    for i, row in enumerate(rows):
        j = i-shift
        require(int(row["base_index"]) == i, "unexpected order")
        if j < 0 or j in invalid:
            why = invalid.get(j, "outside_overlap")
            require(why in row["status"] and not any(row[k] for k in ("rtt_ns","raw_m","calibrated_m")),
                    f"unexpected distance or rejection at base cycle {i}")
            continue
        require(row["status"] == "ok" and int(row["terminal_index"]) == j, f"mispaired {i}")
        # Rebuild the two local intervals using integer arithmetic, with no cross-clock subtraction.
        ticks = (int(row["t4_tick"])-int(row["t1_tick"])) - (int(row["t3_tick"])-int(row["t2_tick"]))
        ns = (ticks + float(row["t4_frac"])+float(row["t2_frac"]))*1e9/46_080_000
        distance = ns * .299792458/2
        require(abs(float(row["rtt_ns"])-ns) < 1e-6 and abs(float(row["raw_m"])-distance) < 1e-6,
                "timestamp closure failed")
        if name == "clean":
            require(float(row["dl_grid_ns"]) > 190 and float(row["ul_grid_ns"]) < -110,
                    "wrong signed one-way delays")
            errors.append(distance-12)
            continue
        # Geometric range at the midpoint of this DL/UL pair, not at the frame start.
        when = j*.02 + (75720+205716)/2/46_080_000
        truth = 1 + 4*max(0, when - (2 if name == "reference" else 0))
        errors.append(distance-truth)
        if name == "reference":
            (stationary if j < 100 else motion).append(float(row["calibrated_m"])-truth)
    bias = median(errors)
    summary = dict(valid=len(errors), median_raw_error_m=bias, max_abs_raw_error_m=max(map(abs,errors)))
    if name == "clean":
        require(summary["max_abs_raw_error_m"] < .002, "incorrect clean delay")
    else:
        # 74 ns asymmetric hardware sum plus 0.025 ppm relative drift over the turn.
        prediction = .299792458/2*(74 + (205716-75720)/46_080_000*25)
        require(max(abs(x-prediction) for x in errors) < .15, "missing or incorrect raw bias")
        summary.update(expected_raw_bias_m=prediction)
    if motion:
        require(len(stationary) == len(motion) == 100 and abs(median(stationary)) < 1e-7,
                "wrong calibration interval")
        require(max(map(abs,motion)) < .15, "incorrect motion estimate")
        summary.update(motion_count=len(motion), motion_rmse_m=math.sqrt(sum(x*x for x in motion)/len(motion)),
                       motion_max_abs_m=max(map(abs,motion)), motion_median_error_m=median(motion),
                       reference_raw_m=median(float(r["raw_m"]) for r in rows[50:150]),
                       final_calibrated_m=float(rows[-1]["calibrated_m"]))
    return summary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path, help="parent of clean/, yard/ and reference/")
    p.add_argument("--out", type=Path, help="new JSON file, optional")
    a = p.parse_args()
    report = {"clean": check_example(a.root, "clean", 0, 24, {}),
              "yard": check_example(a.root, "yard", 50, 80,
                                    {15: "dl_rx_gap", 22: "dl_tag_corrupt", 37: "terminal_no_ack",
                                     47: "ul_low_correlation+terminal_no_ack"}),
              "reference": check_example(a.root, "reference", 50, 200, {})}
    data = json.dumps(report, indent=2, allow_nan=False)
    print(data)
    if a.out:
        with a.out.open("x", encoding="utf8") as f:
            f.write(data+"\n")


if __name__ == "__main__":
    main()
