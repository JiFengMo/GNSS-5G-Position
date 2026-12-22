#!/usr/bin/env python3
"""Associate one continuous B1C segment with calibrated one-way NR reports.

Inputs are immutable. A common PPS anchor and its validity interval are
explicit inputs. No clock offset is fitted from the position under test.
"""
import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
import csv
from fractions import Fraction
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import numpy as np

C = 299792458.0
NS = 10**9
SIGNALS = {"SSB": 1, "PRS": 2}


def number(value):
    if isinstance(value, bool):
        raise ValueError("boolean in numeric input")
    x = float(value)
    if not math.isfinite(x):
        raise ValueError("non-finite input")
    return x


def positive(value):
    x = number(value)
    if x <= 0:
        raise ValueError("expected positive input")
    return x


def counter(value):
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or not 0 <= value < 2**64:
        raise ValueError("invalid integer counter")
    return value


def vector(values):
    if not isinstance(values, list) or len(values) != 3:
        raise ValueError("expected three ECEF components")
    return [number(v) for v in values]


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def bds_epochs(path, cfg):
    """Yield common absolute sample and per-satellite rows; never use an SPP fix as a row."""
    groups = defaultdict(list)
    rate = Fraction(str(cfg["bds_rate_hz"]))
    if rate <= 0:
        raise ValueError("bad BDS rate")
    if path.is_dir():
        meta = load(path/"run.json")
        if meta["complete"] is not True or Fraction(str(meta["sample_rate_hz"])) != rate:
            raise ValueError("incomplete BDS run or rate mismatch")
        with (path/"observations.csv").open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                groups[counter(row["absolute_sample"])].append(row)
        # Include failed epochs with no rows in the denominator.
        planned = set()
        with (path/"solutions.csv").open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                sample = counter(row["absolute_sample"])
                if sample in planned:
                    raise ValueError("duplicate BDS solution epoch")
                planned.add(sample)
                groups.setdefault(sample, [])
        if set(groups) != planned or len(planned) != counter(meta["epochs"]):
            raise ValueError("inconsistent BDS epoch inventory")
    else:
        previous = None
        previous_seq = None
        live = None
        have_origin = False
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                event = json.loads(line)
                data = event["data"]
                if live is None:
                    live = "run_id" in event
                if live != ("run_id" in event):
                    raise ValueError("mixed replay and live records")
                if live:
                    if event["run_id"] != cfg["bds_run_id"]:
                        raise ValueError("BDS run ID mismatch")
                    seq = counter(event["seq"])
                    if previous_seq is not None and seq != previous_seq + 1:
                        raise ValueError("BDS log sequence gap or restart")
                    previous_seq = seq
                if event["kind"] == "hardware_origin":
                    if have_origin or previous is not None:
                        raise ValueError("BDS hardware origin changed")
                    have_origin = True
                if event["kind"] == "config" and "device" in data:
                    device = data["device"]
                    if (device["clock_source"] != "external" or device["time_source"] != "external"
                            or device["pps_detected"] is not True or device["reference_locked"] is False):
                        raise ValueError("BDS external timing unavailable")
                if event["kind"] == "gap" or (event["kind"] == "event" and data.get("event")=="sample_gap"):
                    raise ValueError("BDS gap: split and independently anchor continuous segments")
                if event["kind"] == "runtime" and (data.get("reference_locked") is False or
                        data.get("pps_detected") is False or data.get("stage") == "error"):
                    raise ValueError("BDS clock lost: independently anchor continuous segments")
                if event["kind"] in ("config","hardware_origin") and "sample_rate_hz" in data:
                    if Fraction(str(data["sample_rate_hz"])) != rate:
                        raise ValueError("BDS metadata rate mismatch")
                if event["kind"] != "position":
                    continue
                sample = counter(data["solution"]["absolute_sample"])
                if previous is not None and sample <= previous:
                    raise ValueError("repeated/backward BDS epoch")
                previous = sample
                groups[sample] = data["observations"]
    if not groups:
        raise ValueError("no scheduled BDS epochs")
    return sorted(groups.items())


def satellite(row, sample, initial, use_saved_tropo, sigma):
    """Input coordinates are transmit-time ECEF. Rotate once at the initial position."""
    if counter(row["absolute_sample"]) != sample:
        raise ValueError("BDS epoch mismatch")
    prn = counter(row["prn"])
    if not 1 <= prn <= 63:
        raise ValueError("invalid PRN")
    raw = positive(row["raw_pseudorange_m"])
    clk = C * number(row["satellite_clock_s"])
    if abs(raw + clk - number(row["clock_corrected_pseudorange_m"])) > 1e-5:
        raise ValueError("BDS clock columns disagree")
    tropo = number(row["troposphere_m"]) if use_saved_tropo else 0.0
    if tropo < 0 or raw + clk <= tropo:
        raise ValueError("invalid corrected BDS range")
    x,y,z = (number(row[f"satellite_{k}_m"]) for k in "xyz")
    if math.hypot(x,y,z) < 1e7:
        raise ValueError("satellite coordinates invalid")
    angle = 7.292115147e-5 * math.dist(initial,(x,y,z)) / C
    cs,sn = math.cos(angle),math.sin(angle)
    return (0,prn,cs*x+sn*y,cs*y-sn*x,z,raw+clk-tropo,sigma,0,1)


def clock_map(cfg):
    """The anchor counters refer to one physical edge, in the two input counter domains."""
    m = cfg["clock"]
    if not m["epoch"] or m["verified"] is not True or m["continuous"] is not True:
        raise ValueError("unverified_clock")
    rate = Fraction(str(cfg["bds_rate_hz"]))
    rx_rate = Fraction(str(m["rx_rate_hz"]))
    b0,r0 = counter(m["bds_sample"]), counter(m["rx_tick"])
    b1,r1 = counter(m["end_bds_sample"]), counter(m["end_rx_tick"])
    if b1 <= b0 or r1 <= r0 or rate <= 0 or rx_rate <= 0:
        raise ValueError("invalid_anchor_interval")
    # A second common edge bounds the interval. Allow tick quantization in the check.
    elapsed = Fraction(b1-b0,1)/rate
    rx_elapsed = Fraction(r1-r0,1)/rx_rate
    if (round(elapsed) < 1 or abs(elapsed-round(elapsed))*rate > 1 or
            round(rx_elapsed) != round(elapsed) or abs(rx_elapsed-round(elapsed))*rx_rate > 1):
        raise ValueError("inconsistent_anchor_interval")
    bound = counter(m["alignment_uncertainty_ns"])
    return m,rate,rx_rate,b0,r0,b1,r1,bound


def observation(report, row, cfg, mapping):
    """Recompute the delay independently of the reported float distance; accept ONE correction."""
    m,_,rx_rate,_,r0,_,r1,_ = mapping
    signal = report["signal"]
    if signal not in SIGNALS:
        raise ValueError("unknown_signal")
    spec = cfg["signals"][signal]
    cal = report["applied_calibration"]
    if not spec["setup_id"] or cal["setup_id"] != spec["setup_id"] or spec["valid"] is not True:
        raise ValueError("invalid_calibration")
    if Fraction(str(cal["fixed_delay_ns"])) != Fraction(str(spec["expected_bias_ns"])):
        raise ValueError("wrong_calibration_version")
    if row["status"] != "ok" or row["tx_status"] != "ok" or row["epoch"] != m["epoch"]:
        raise ValueError("invalid_or_wrong_segment")
    if signal == "SSB":
        names = ("pci","ssb_index","rx_rate_hz","tx_rate_hz")
        if not (0 <= counter(row["sfn"]) <= 1023 and counter(row["half_frame"]) <= 1):
            raise ValueError("invalid_ssb_identity")
    else:
        names = ("sequence_id","resource_id","resource_set","trp","frequency_layer","first_symbol",
                 "start_rb","num_rb","comb_offset","point_a_bin","rx_rate_hz","tx_rate_hz")
        if counter(row["slot"]) > 19 or counter(row["trp"]) != counter(cfg["anchor_id"]):
            raise ValueError("invalid_prs_identity")
        counter(row["occasion"])
        counter(row["repetition"])
    identity = {name:row[name] for name in names}
    if identity != cal["profile"] or identity != spec["profile"]:
        raise ValueError("profile_mismatch")
    tx_rate = Fraction(str(row["tx_rate_hz"]))
    if tx_rate <= 0 or Fraction(str(row["rx_rate_hz"])) != rx_rate:
        raise ValueError("rate_mismatch")
    frac = Fraction(str(row["rx_frac"]))
    tick = counter(row["rx_tick"])
    if not 0 <= frac < 1 or not r0 <= tick < r1:
        raise ValueError("outside_segment")
    rx_time = (tick+frac)/rx_rate
    tx_time = Fraction(counter(row["tx_tick"]),1)/tx_rate
    if not r0/rx_rate <= tx_time < r1/rx_rate:
        raise ValueError("tx_outside_segment")
    raw = (rx_time-tx_time)*NS
    corrected = raw-Fraction(str(cal["fixed_delay_ns"]))
    distance = float(corrected)*C/NS
    if (abs(float(raw)-number(row["raw_delay_ns"])) > 1e-4 or
        abs(float(corrected)-number(row["propagation_delay_ns"])) > 1e-4 or
        abs(distance-number(row["distance_m"])) > 1e-4):
        raise ValueError("inconsistent_or_repeated_correction")
    if abs(raw) > 1_000_000 or not 0 < distance <= positive(cfg["max_range_m"]):
        raise ValueError("outside_range")
    if "calibrated_delay_ns" in spec or "fixed_delay_ns" in spec:
        raise ValueError("second_correction_not_allowed")
    # A separate receive-only reference offset affects epoch association, never range.
    return dict(signal=signal,tx=tx_time,rx=rx_time,delay_ns=float(raw),
                elapsed_ns=(rx_time-r0/rx_rate)*NS-Fraction(str(m["rx_minus_bds_path_ns"])),
                sigma=positive(spec["sigma_m"]),distance_m=distance,setup_id=cal["setup_id"],
                rx_tick=str(tick),tx_tick=str(row["tx_tick"]),rx_frac=float(frac))


def associate(samples, reports, cfg):
    """One continuous segment. Each TX/RX event can be assigned at most once."""
    errors = Counter()
    events = []
    try:
        mapping = clock_map(cfg)
        _,rate,_,b0,_,b1,_,uncertainty = mapping
        window = counter(cfg["max_epoch_gap_ns"])
        speed = number(cfg["speed_bound_mps"])
        budget = positive(cfg["motion_budget_m"])
        if speed < 0:
            raise ValueError("invalid_speed")
    except (ValueError,TypeError,KeyError,ArithmeticError) as exc:
        errors[str(exc)] += 1
        return {}, errors
    for report in reports:
        if "observations" not in report:
            errors["missing_observations"] += 1
            continue
        for row in report["observations"]:
            try:
                events.append(observation(report,row,cfg,mapping))
            except (KeyError,ValueError,TypeError,ArithmeticError) as exc:
                errors[str(exc)] += 1
    # Duplicated observations are ambiguous, not two independent ranges.
    tx_count = Counter((e["signal"],e["tx"]) for e in events)
    rx_count = Counter((e["signal"],e["rx"]) for e in events)
    selected = {}
    for e in events:
        signal = e["signal"]
        if tx_count[signal,e["tx"]] != 1 or rx_count[signal,e["rx"]] != 1:
            errors["ambiguous_event"] += 1
            continue
        target = b0 + e["elapsed_ns"]*rate/NS
        i = bisect_left(samples,target)
        nearby = [s for s in samples[max(0,i-1):i+1] if b0 <= s < b1]
        if not nearby:
            errors["outside_segment"] += 1
            continue
        sample = min(nearby,key=lambda s:(abs(s-target),s))
        gap = (target-sample)*NS/rate
        if abs(gap)>window or speed*(abs(float(gap))+uncertainty)/NS>budget:
            errors["epoch_gap"] += 1
            continue
        e["gap_ns"] = float(gap)
        # First choose the closest event per signal. Across signals prefer
        # smaller independently measured sigma, then closest time and SSB.
        key=(sample,signal)
        if key in selected:
            errors["another_event_closer"] += 1
            if (abs(e["gap_ns"]),e["tx"]) >= (abs(selected[key]["gap_ns"]),selected[key]["tx"]):
                continue
        selected[key] = e
    picks = {}
    for (sample,signal),e in selected.items():
        key=(e["sigma"],abs(e["gap_ns"]),SIGNALS[signal])
        if sample in picks:
            errors["same_anchor_alternative"] += 1
            if key >= picks[sample][0]:
                continue
        picks[sample] = (key,e)
    return {s:e for s,(_,e) in picks.items()},errors


def geometry(rows, guess, sync):
    h = []
    for source,_,x,y,z,_,sigma,_,_ in rows:
        delta = np.subtract(guess,(x,y,z))
        length = np.linalg.norm(delta)
        if not math.isfinite(length) or length < 1:
            raise ValueError("invalid_line_of_sight")
        h.append([*list(delta/length),(0 if sync and source else 1)])
    design = np.asarray(h)/np.array([r[6] for r in rows])[:,None]
    sv = np.linalg.svd(design,compute_uv=False)
    if len(sv)<4 or sv[-1] <= np.finfo(float).eps*max(design.shape)*sv[0]:
        raise ValueError("singular_geometry")
    return float(sv[0]/sv[-1])


def solve(program, directory, timestamp, rows, guess, sync, cfg):
    if len(rows)<4:
        raise ValueError("insufficient_rows")
    max_condition = positive(cfg["max_condition"])
    if geometry(rows,guess,sync) > max_condition:
        raise ValueError("ill_conditioned")
    path = directory/"epoch.csv"
    with path.open("w",encoding="ascii",newline="") as stream:
        writer = csv.writer(stream)
        for row in rows:
            writer.writerow([timestamp,*row])
    args = [str(program),"--observations",str(path)]
    for axis,coord in zip("xyz",guess):
        args += ["--initial-"+axis,str(coord)]
    if sync:
        args.append("--synchronized-nr")
    huber = number(cfg.get("huber_sigma",3))
    if huber < 0:
        raise ValueError("invalid_huber")
    result = subprocess.run([*args,"--huber-sigma",str(huber)],text=True,
                            stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=False)
    if result.returncode:
        if result.returncode != 4:
            raise RuntimeError(result.stderr.strip())
        raise ValueError("solver_rejected")
    solution = json.loads(result.stdout)
    if solution["used_observations"] != len(rows) or not solution["converged"]:
        raise ValueError("unconfirmed_solution")
    if sync and solution.get("model") != "synchronized_nr":
        raise ValueError("unconfirmed_model")
    cond = geometry(rows,solution["ecef_m"],sync)
    if cond>max_condition:
        raise ValueError("ill_conditioned")
    solution["nominal_condition"] = cond
    # No free NR clock was estimated in either mode.
    solution.pop("nr_clock_bias_m",None)
    return solution


def process(program, bds, reports, cfg):
    initial = vector(cfg["initial_ecef_m"])
    anchor = vector(cfg["anchor_ecef_m"])
    lever = vector(cfg["lever_ecef_m"])
    # |p + lever - anchor| = |p - (anchor - lever)| for fixed ECEF lever.
    effective = [a-b for a,b in zip(anchor,lever)]
    sigma = positive(cfg["bds_sigma_m"])
    if counter(cfg["anchor_id"]) > 2147483647:
        raise ValueError("anchor_id outside int32")
    if cfg["troposphere"] not in ("saved","off"):
        raise ValueError("troposphere must be 'saved' or 'off'")
    epochs = bds_epochs(bds,cfg)
    matches,errors = associate([s for s,_ in epochs],reports,cfg)
    out = []
    with tempfile.TemporaryDirectory(prefix="bds5g-") as temp:
        for sample,group in epochs:
            # Local epoch key. It never serves as an unverified absolute second.
            stamp = counter(round(sample*NS/Fraction(str(cfg["bds_rate_hz"]))))
            epoch = dict(absolute_sample=str(sample),local_timestamp_ns=str(stamp),
                         mode="unavailable",solution=None,reason=None,station=None)
            out.append(epoch)
            try:
                rows = [satellite(row,sample,initial,cfg["troposphere"]=="saved",sigma) for row in group]
                if len({r[1] for r in rows}) != len(rows):
                    raise ValueError("duplicate_satellite")
            except (ValueError,KeyError,TypeError,ArithmeticError) as exc:
                epoch["reason"]="BDS: "+str(exc)
                continue
            e = matches.get(sample)
            if e:
                ground = (SIGNALS[e["signal"]],counter(cfg["anchor_id"]),*effective,
                          e["distance_m"],e["sigma"],0,1)
                epoch["station"] = {k:v for k,v in e.items() if k not in ("tx","rx","elapsed_ns")}
            else:
                epoch["reason"] = "no_eligible_nr"
            for sync in ([True,False] if e else [False]):
                inputs = rows+[ground] if sync else rows
                try:
                    fit = solve(program,Path(temp),stamp,inputs,initial,sync,cfg)
                except (ValueError,np.linalg.LinAlgError) as exc:
                    if sync:
                        epoch["reason"] = str(exc)
                    else:
                        epoch["bds_failure"] = str(exc)
                    continue
                epoch.update(mode="M1" if sync else "M0",solution=fit,
                             inputs=inputs,redundancy=len(inputs)-4)
                break
    return dict(epochs=out,modes=dict(Counter(e["mode"] for e in out)),
                rejected_nr=dict(errors),troposphere=cfg["troposphere"],ionosphere=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bds",required=True,type=Path,help="position output directory or continuous events.jsonl")
    parser.add_argument("--nr",type=Path,action="append",default=[],help="calibrated SSB/PRS report, repeatable")
    parser.add_argument("--config",required=True,type=Path)
    parser.add_argument("--solver",required=True,type=Path)
    args = parser.parse_args()
    try:
        result=process(args.solver.resolve(),args.bds,[load(p) for p in args.nr],load(args.config))
        print(json.dumps(result,allow_nan=False,indent=2))
        return 0 if any(e["solution"] for e in result["epochs"]) else 4
    except (ValueError,TypeError,OSError,KeyError,ArithmeticError,RuntimeError) as exc:
        print("Epoch input:",exc,file=sys.stderr)
        return 2


if __name__=="__main__":
    sys.exit(main())
