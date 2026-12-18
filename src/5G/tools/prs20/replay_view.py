"""Build a portable, read-only view of local PRS replay outputs."""
import argparse
import json
from pathlib import Path

if __package__:
    from . import compare, estimate
else:
    import compare
    import estimate


def dataset(folder):
    summary = compare.read(folder/"summary.json")
    compare.need(summary["schema"] == "prs20-replay-v1" and summary["offline"], "expected offline replay")
    compare.need({"per-frame","first-anchor"} <= summary["methods"].keys(), "missing reference methods")
    data = {k:summary[k] for k in ("tx_gain_db","rx_gain_db","session","alignment","pps_ticks")}
    data["synthetic"] = summary.get("synthetic", False)
    data["methods"] = {}
    for name in ("per-frame","first-anchor","first-anchor-backfill"):
        if name not in summary["methods"]:
            continue
        m = summary["methods"][name]
        directory = folder/"metrics"/name
        path = directory/"report.json"
        compare.need(m["session"] == summary["session"] and m["controls_ok"]
                     and compare.digest(path) == m["sha256"], "unverified PRS method")
        r = compare.read(path)
        paired = compare.read(directory/"paired-delay.json")
        windows = paired.pop("windows")
        compare.need(paired == m["paired_delay"] and paired["paired"] == len(windows),
                     "inconsistent paired delay summary")
        by_tick = {w["tx_prs_cp_tick"]:w for w in windows}
        compare.need(len(by_tick) == len(windows) and paired["session"] == summary["session"]
                     and all(paired[k] == estimate.stats([w[k] for w in windows])
                             for k in ("prs_ns","ssb_ns","delta_ns")), "paired delay values changed")
        rows = []
        for i,w in enumerate(r["windows"]):
            row = {k:w.get(k) for k in ("sfn","status","reason","prediction","predicted_file_sample",
                                         "predicted_ssb_sample","quality","raw_ns")}
            pair = by_tick.pop(w["tx_prs_cp_tick"], None)
            if pair:
                compare.need(pair["sfn"] == w["sfn"] and pair["prs_ns"] == row["raw_ns"]
                             and pair["delta_ns"] == pair["prs_ns"]-pair["ssb_ns"], "wrong paired window")
            row["delta_ns"] = pair["delta_ns"] if pair else None
            row["controls"] = [r["controls"][case]["windows"][i].get("quality")
                               for case in ("wrong_id","odd_frame")]
            rows.append(row)
        compare.need(not by_tick, "paired window outside PRS schedule")
        data["methods"][name] = dict(rows=rows, valid=r["valid"], searched=r["attempted"],
                                    timing=r["raw_ns"], delta=paired["delta_ns"],
                                    gate=r["gates"]["min_coherence"])
    return data


def write_view(folders, out):
    data = [dataset(folder) for folder in folders]
    template = Path(__file__).with_suffix(".html.in").read_text(encoding="utf8")
    encoded = json.dumps(data, separators=(",",":"), allow_nan=False).replace("<", "\\u003c")
    with out.open("x", encoding="utf8") as f:
        f.write(template.replace("/*REPLAYS*/", encoded))


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("folders", type=Path, nargs="+", help="one or more PRS replay directories")
    p.add_argument("--out", type=Path, required=True, help="new HTML file")
    args = p.parse_args()
    write_view(args.folders, args.out)


if __name__ == "__main__":
    main()
