"""Offline PRS and SRS receiver. Simulate or replay sc16 without a radio or a peer."""
import argparse
from collections import Counter
import csv
from dataclasses import asdict
import hashlib
import json
import math
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nr_bandwidth import get_profile
from prs20 import estimate, prs_waveform
from srs_ul20 import estimate_ul

FIELDS = {"peak": "raw_ns", "phase": "phase_ns", "first": "first_ns"}
SCHEMA = "nr-toa-offline-v1"


def need(condition, message):
    if not condition:
        raise ValueError(message)


def local(path):
    p = Path(path)
    need(not p.as_posix().startswith("//"), "use a local path")
    return p.resolve()


def save(path, obj):
    with path.open("x", encoding="utf8") as f:
        json.dump(obj, f, indent=2, allow_nan=False)
        f.write("\n")


def read(path):
    return json.loads(path.read_bytes())


def digest(iq):
    return hashlib.sha256(memoryview(iq).cast("B")).hexdigest()


def simulate(p, signal, *, delay_ns, noise, echo_ns, echo_gain, echo_phase, seed):
    """2 s, 100 real detector windows. Outside these and odd-frame controls IQ is zero."""
    need(all(math.isfinite(v) for v in (delay_ns, noise, echo_ns, echo_gain, echo_phase)),
         "non-finite simulation parameter")
    need(0 <= delay_ns <= 15_000 and noise >= 0 and 0 <= echo_ns <= 450 and echo_gain >= 0,
         "require 0..15000 ns delay, 0..450 ns excess delay, nonnegative noise and gain")
    rng = np.random.default_rng(seed)
    first = 13*p.fs
    iq = np.zeros((2*p.fs, 2), dtype="<i2")
    delay = delay_ns*p.fs/1e9
    info = dict(schema=SCHEMA, source="synthetic", signal=signal, profile=asdict(p),
                format="sc16_le", samples=len(iq), first_tick=first, tx_hz=p.fs, rx_hz=p.fs,
                simulation=dict(delay_ns=delay_ns, noise_std_per_component=noise, seed=seed,
                                echo_ns=echo_ns, echo_gain=echo_gain if echo_ns else 0.,
                                echo_phase_deg=echo_phase, noise_coverage="searched windows only"))
    if signal == "prs":
        # Downsampled SSB file positions are integer multiples of decimation in raw IQ.
        # This fixture supplies anchor indices only. No PBCH samples are synthesized.
        origins = [p.ssb_cp+i*p.period for i in range(100)]
        offset = p.decimation*round(delay/p.decimation)
        info["anchors"] = [dict(sfn=(1022+2*i)%1024, ssb_sample=pos+offset,
                                tx_prs_cp_tick=first+pos+p.predict) for i,pos in enumerate(origins)]
        centers = [pos+p.predict for pos in origins]
        def make(frac):
            return prs_waveform.generate(p.rb, frac, amplitude=3072*math.sqrt(p.nfft/(3*p.rb)))
    else:
        ul = estimate_ul.profile(p.rb)
        info["tx_ticks"] = list(ul["ticks"])
        centers = [t-first+ul["cp"] for t in info["tx_ticks"]]
        def make(frac):
            return estimate_ul.symbol(p.rb, frac)

    # Place the integer part in file time, never roll a complete slot cyclically.
    paths = [(delay, 1.)]
    if echo_ns:
        paths.append((delay + echo_ns*p.fs/1e9, echo_gain*np.exp(1j*math.radians(echo_phase))))
    length = (4 if signal == "prs" else 1)*(p.nfft+p.cp)
    base = np.zeros(length+2*p.nfft, complex)
    for t, gain in paths:
        integer = round(t)
        y = make(t-integer)
        start = p.nfft+integer
        base[start:start+len(y)] += gain*(y[:,0]+1j*y[:,1])
    burst = np.column_stack([base.real, base.imag])
    for center in centers:
        for shift in (0, p.period//2):
            start = center+shift-p.nfft
            x = rng.normal(0., noise, burst.shape)
            if not shift:
                x += burst
            x = np.rint(x)
            need(x.min() > -32768 and x.max() < 32767, "sc16 would clip, lower gain or noise")
            iq[start:start+len(x)] = x
    return iq, info


def validate_recording(info, p, signal):
    """Validate a local paired file bundle. This cannot certify the RF setup."""
    need("simulation" not in info and "gain_meta" not in info, "unexpected synthetic or external data")
    need(isinstance(info["session"], str) and info["session"]
         and info["session"] == info["rx_session"] == info["tx_session"],
         "TX and RX sessions must agree")
    rx = estimate._rate(info["rx_hz"], p.fs)
    tx = estimate._rate(info["tx_hz"], p.fs)
    first = estimate._uint(info["first_tick"])
    n = estimate._uint(info["samples"])
    need(n > 0 and first+n <= 2**64, "invalid capture length")
    expected = 0
    for b in info["blocks"]:
        count = estimate._uint(b["count"])
        need(count > 0 and estimate._uint(b["start"]) == expected
             and estimate._uint(b["tick"]) == first+expected, "discontinuous IQ timestamps")
        expected += count
    need(expected == n, "incomplete IQ blocks")
    if signal == "prs":
        schedule = estimate._schedule(info["anchors"], p.period)
        need(all(pos is None or pos < n for _,pos,_ in schedule), "SSB outside capture")
        t0, t1 = schedule[0][2], schedule[-1][2]
        need(t0-p.period < first*tx/rx <= t0 and t1 < (first+n)*tx/rx <= t1+p.period,
             "PRS schedule does not cover capture")
    else:
        ul = estimate_ul.profile(p.rb)
        need(n == ul["rx_samples"] and tuple(info["tx_ticks"]) == ul["ticks"],
             "expected full 2 s SRS schedule")


def load_export(folder, p, signal):
    """Read a simulator export or a paired sc16 recording with explicit hardware timestamps."""
    info = read(folder/"input.json")
    need(info["schema"] == SCHEMA and info["signal"] == signal and info["profile"] == asdict(p)
         and info["format"] == "sc16_le" and "gain_meta" not in info, "incompatible metadata")
    if info["source"] == "recorded":
        validate_recording(info, p, signal)
    else:
        need(info["source"] == "synthetic" and info["samples"] == 2*p.fs
             and info["first_tick"] == 13*p.fs and info["rx_hz"] == info["tx_hz"] == p.fs
             and "simulation" in info, "incompatible simulation metadata")
        if signal == "prs":
            anchors = estimate._schedule(info["anchors"], p.period)
            need(len(anchors) == 100 and anchors[0][2] == 13*p.fs+p.ssb_cp+p.predict,
                 "wrong synthetic PRS schedule")
    path = folder/"capture.c16"
    need(path.stat().st_size == 4*info["samples"], "wrong sc16 byte count")
    iq = np.memmap(path, dtype="<i2", mode="r").reshape(-1,2)
    need(digest(iq) == info["sha256"], "sc16 hash mismatch")
    if info["source"] == "recorded":
        need(int(iq.min()) > -32768 and int(iq.max()) < 32767, "full-scale IQ samples, check clipping")
    return iq, info


def load_archive(folder, out, p):
    """Re-verify a 48 RB gain archive, including its session, PPS, TX, RX, and old reports."""
    from prs20 import replay_gain
    check = replay_gain.replay(folder, out/"verification")
    receipt = read(replay_gain.receipt_path(folder))
    meta = local(receipt["capture"])
    ref = read(local(receipt["analysis"])/"prs"/"report.json")
    iq = np.memmap(meta.with_suffix(".c16"), dtype="<i2", mode="r").reshape(-1,2)
    need(digest(iq) == check["iq_sha256"] and len(iq) == 2*p.fs, "archive IQ mismatch")
    info = dict(schema=SCHEMA, source="archived_prs", signal="prs", profile=asdict(p),
                    format="sc16_le", samples=len(iq), session=check["session"],
                    sha256=check["iq_sha256"], first_tick=ref["first_master_tick"],
                    tx_hz=ref["tx_hz"], rx_hz=ref["rx_hz"],
                    anchors=[{k:r[k] for k in ("sfn","ssb_sample","tx_prs_cp_tick")}
                             for r in ref["windows"]])
    if "rx_gain_control" in receipt:
        info["gain_meta"] = str(meta)
    return iq, info


def analyze(iq, info, out, *, method="all", group=1, backfill=False):
    p = get_profile(info["profile"]["mhz"])
    need(info["profile"] == asdict(p) and info["signal"] in ("prs","srs"), "profile mismatch")
    need(method in (*FIELDS, "all"), "unknown method")
    need(group == 1 if info["signal"] == "prs" else group in (1,5) and not backfill,
         "grouping applies to SRS, backfill applies to PRS")
    if info["signal"] == "prs":
        report = estimate.analyze(iq, info["anchors"], p.rb, info["rx_hz"], info["first_tick"],
                                  out/"detection", tx_fs=info["tx_hz"],
                                  first_anchor_backfill=backfill, methods=method != "peak")
    else:
        report = estimate_ul.analyze(iq, info["first_tick"], info["rx_hz"], info["tx_ticks"],
                                     info["tx_hz"], p.rb, group=group, methods=method != "peak")
        (out/"detection").mkdir()
        save(out/"detection"/"report.json", report)
    rows = report["windows"]
    methods = tuple(FIELDS) if method == "all" else (method,)
    summary = dict(schema=SCHEMA, offline=True, calibrated=False, source=info["source"],
                   signal=info["signal"], profile=asdict(p), iq_sha256=info["sha256"],
                   rx_hz=report["rx_hz"], tx_hz=report["tx_hz"], method=method,
                   group=group, backfill=report.get("backfill"), planned=len(rows),
                   searched=report["attempted"], detected=report["valid"], counts=report["counts"],
                   reasons=report["reasons"], controls_passed=report["controls_passed"],
                   controls={n:{k:b[k] for k in ("attempted","valid")} for n,b in report["controls"].items()},
                   methods={}, python=sys.version.split()[0], numpy=np.__version__)
    if "simulation" in info:
        summary["simulation"] = info["simulation"]
    # An unresolved path is missing data, even if the correlation peak was accepted.
    # Separate zeros prevent a rejected first window from changing another method.
    results = [{k:r.get(k) for k in ("sfn","index","status","reason","quality","path_model",
                "phase_quality","first_quality","phase_confidence","first_confidence",
                "first_identifiable","separation_samples","resolution_samples")} for r in rows]
    if "gain_meta" in info:
        from prs20 import gain_windows
        gains = gain_windows.summarize(read(local(info["gain_meta"])), report)
        for dest, window in zip(results, gains["windows"]):
            dest.update({key:window[key] for key in ("segment","gain_db","classification")})
        summary["gain_counts"] = gains["counts"]
    for name in methods:
        times, statuses = [], Counter()
        for dest, r in zip(results, rows):
            status = r["status"]
            if status == "ok" and name != "peak":
                status = r[name+"_status"]
            statuses[status] += 1
            value = r[FIELDS[name]] if status == "ok" else None
            dest[name+"_status"] = status
            dest[name+"_ns"] = value
            if value is not None:
                times.append(value)
            dest[name+"_relative_ns"] = value-times[0] if value is not None else None
        stat = dict(valid=len(times), counts=dict(statuses), raw_ns=estimate.stats(times),
                    zero_ns=times[0] if times else None)
        if times and "simulation" in info:
            err = np.array(times)-info["simulation"]["delay_ns"]
            stat.update(bias_ns=float(err.mean()), rmse_ns=float(np.mean(err**2)**.5),
                        max_abs_ns=float(abs(err).max()))
        summary["methods"][name] = stat
    if "session" in info:
        summary["session"] = info["session"]
    summary["complete"] = report["complete"] and all(s["valid"] > 0 for s in summary["methods"].values())
    summary["all_windows_valid"] = summary["complete"] and all(
        s["valid"] == len(rows) for s in summary["methods"].values())
    need(digest(iq) == info["sha256"], "IQ changed during analysis")
    with (out/"estimates.csv").open("x", newline="", encoding="utf8") as f:
        w = csv.DictWriter(f, fieldnames=list(results[0]))
        w.writeheader()
        w.writerows(results)
    save(out/"summary.json", summary)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--signal", choices=("prs","srs"), required=True)
    parser.add_argument("--bandwidth-mhz", type=int, choices=(20,40), default=20)
    parser.add_argument("--method", choices=(*FIELDS, "all"), default="all")
    parser.add_argument("--group", type=int, choices=(1,5), default=1, help="SRS periods per estimate")
    parser.add_argument("--backfill", action="store_true", help="PRS only, use first measured SSB both ways")
    parser.add_argument("--out", type=local, required=True, help="new local folder")
    source = parser.add_mutually_exclusive_group()
    archive_support = Path(__file__).with_name("prs20").joinpath("replay_gain.py").is_file()
    source.add_argument("--archive", type=local,
                        help="verified 20 MHz gain archive" if archive_support else argparse.SUPPRESS)
    source.add_argument("--input", type=local, help="local input.json and capture.c16 bundle")
    sim = parser.add_argument_group("simulation only (default source)")
    sim.add_argument("--save-iq", action="store_true", help="also write 2 s of raw sc16")
    sim.add_argument("--delay-ns", type=float)
    sim.add_argument("--noise", type=float, help="noise standard deviation per I/Q component")
    sim.add_argument("--seed", type=int)
    sim.add_argument("--echo-ns", type=float, help="excess delay of second path")
    sim.add_argument("--echo-gain", type=float, help="amplitude relative to the first path")
    sim.add_argument("--echo-phase", type=float, help="phase in degrees")
    a = parser.parse_args(argv)
    p = get_profile(a.bandwidth_mhz)
    if a.archive and (p.mhz != 20 or a.signal != "prs"):
        parser.error("archive requires 20 MHz PRS")
    if a.archive and not archive_support:
        parser.error("legacy archive support is not installed, use --input with a verified IQ bundle")
    if (a.signal == "prs" and a.group != 1) or (a.signal == "srs" and a.backfill):
        parser.error("grouping applies to SRS, backfill applies to PRS")
    src = a.input or a.archive
    params = dict(delay_ns=5683., noise=128., seed=20261219, echo_ns=0., echo_gain=.4, echo_phase=0.)
    if src and (a.out.is_relative_to(src) or a.save_iq or any(getattr(a,k) is not None for k in params)):
        parser.error("replay needs a separate output directory and no simulation options")
    if not a.echo_ns and (a.echo_gain is not None or a.echo_phase is not None):
        parser.error("echo gain or phase requires a positive --echo-ns")
    a.out.mkdir(parents=True, exist_ok=False)
    if a.archive:
        iq, info = load_archive(src, a.out, p)
    elif a.input:
        iq, info = load_export(src, p, a.signal)
    else:
        iq, info = simulate(p, a.signal, **{k:v if getattr(a,k) is None else getattr(a,k)
                                          for k,v in params.items()})
        info["sha256"] = digest(iq)
        if a.save_iq:
            with (a.out/"capture.c16").open("xb") as f:
                iq.tofile(f)
    save(a.out/"input.json", info)
    result = analyze(iq, info, a.out, method=a.method, group=a.group, backfill=a.backfill)
    print(a.signal, p.mhz, "MHz", p.rb, "RB", "controls", result["controls_passed"])
    for name, m in result["methods"].items():
        print(name, m["valid"], "/", result["planned"], "raw_ns", m["raw_ns"],
              "RMSE_ns", m.get("rmse_ns"))
    return 0 if result["complete"] else 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError, RuntimeError, TypeError, ArithmeticError) as e:
        sys.exit(f"Offline analysis failed: {e}")
