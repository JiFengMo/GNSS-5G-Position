"""File-only n78 PRS/SRS slot generation, scheduled acquisition and relative ranging.

One 24-RB lab profile. No device calls. An exported TX plan is never a TX event.
The reported bidirectional value uses a paired downlink and uplink within one epoch.
"""
import argparse
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import sys

import numpy as np

import prs_one_way as prs
import srs_toa_sim as srs

FS = 15_360_000
FFT = 512
SLOT = 7680
SYMBOL = 548
CARRIER = 3_604_320_000
RADIUS = 192
# Receiver policy for this lab profile. Another resolved peak with at least
# half the main peak amplitude leaves the first arrival insufficiently certain.
MAX_SECOND_POWER = 0.25
NS = 10**9
PROFILES = {
    "prs": dict(slot=3, first_symbol=4, symbols=4, comb=4, sequence_id=37,
                tx_center_hz=CARRIER, rx_center_hz=3_604_800_000, tx_first_bin=-144, rx_first_bin=-160),
    "srs": dict(slot=8, first_symbol=13, symbols=1, comb=2, sequence_id=84,
                tx_center_hz=CARRIER, rx_center_hz=CARRIER, tx_first_bin=-144, rx_first_bin=-144),
}
PROFILE_ID = "n78-24rb-prs37-srs84-v1"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def cp_start(signal):
    return 8 + PROFILES[signal]["first_symbol"] * SYMBOL


def slot_iq(signal, receiver=False):
    """One normal-CP slot, unit-energy REs. RX PRS bins are shifted by -16."""
    p = PROFILES[signal]
    buf = np.zeros(SLOT, dtype=np.complex128)
    for j in range(p["symbols"]):
        grid = np.zeros(FFT, dtype=np.complex128)
        if signal == "prs":
            start = p["rx_first_bin" if receiver else "tx_first_bin"]
            bins = start + prs.COMB[j] + 4*np.arange(72)
            seq = prs.prs_symbols(p["sequence_id"], p["slot"], p["first_symbol"]+j, 0, 72)
        else:
            bins, seq = srs.reference(srs.LAB_PROFILE)
        grid[bins % FFT] = seq
        useful = np.fft.ifft(grid, norm="ortho")
        start = cp_start(signal) + j*SYMBOL
        buf[start:start+SYMBOL] = np.r_[useful[-36:], useful]
    return buf


def sc16(iq):
    packed = np.rint(np.column_stack((iq.real, iq.imag)))
    require(np.isfinite(packed).all() and packed.min() >= -32768 and packed.max() <= 32767,
            "invalid sc16 amplitude")
    return packed.astype("<i2")


def export(directory):
    directory.mkdir(parents=True, exist_ok=False)
    plan = dict(profile=PROFILE_ID, kind="offline_slot_templates", format="sc16_le",
                fs_hz=FS, nfft=FFT, period_slots=40, sfn_parity=0, resources={},
                num_rb=24, start_rb=0, comb_offset=0, sc16_scale=4096)
    for name, p in PROFILES.items():
        payload = sc16(4096 * slot_iq(name)).tobytes()
        (directory / f"{name}.c16").write_bytes(payload)
        plan["resources"][name] = dict(p, direction="DL" if name=="prs" else "UL",
                                       cp_offset=cp_start(name), samples=SLOT,
                                       sha256=hashlib.sha256(payload).hexdigest())
    (directory / "plan.json").write_text(json.dumps(plan, indent=2)+"\n", encoding="utf8")
    return plan


class NoDetection(ValueError):
    """A well-formed window contains no acceptable signal."""


def acquire(signal, samples, predicted_cp):
    """Noncoherently combine symbol matches, then refine on the proper comb.

    predicted_cp is the receiver's slot prediction, not a propagation delay.
    Correlate the full useful symbols to resolve the ambiguity of a comb alone.
    """
    p = PROFILES[signal]
    lo = predicted_cp - RADIUS
    hi = predicted_cp + RADIUS
    require(lo >= 0 and hi + SYMBOL*p["symbols"] <= len(samples), "truncated search window")
    reference = slot_iq(signal, receiver=True)
    score = np.zeros(2*RADIUS+1)
    power = np.zeros_like(score)
    for j in range(p["symbols"]):
        offset = j*SYMBOL+36
        pos = cp_start(signal)+offset
        ref = reference[pos:pos+FFT]
        x = samples[lo+offset:hi+offset+FFT]
        require(np.isfinite(x).all(), "non-finite IQ")
        score += abs(np.correlate(x, ref, mode="valid"))**2 / np.vdot(ref, ref).real
        total = np.r_[0., np.cumsum(abs(x)**2)]
        power += total[FFT:]-total[:-FFT]
    k = int(score.argmax())
    if not 0 < k < len(score)-1 or power[k] <= 0 or score[k] < .08*power[k]:
        raise NoDetection("weak or boundary peak")
    # Comb 4 has a strong replica at ±128 even for a clean single path.
    # Apply the stricter multipath check within the 36-sample CP only.
    gap = np.abs(np.arange(len(score))-k)
    if (score[(gap > 4) & (gap < 36)].max() >= MAX_SECOND_POWER * score[k]
            or score[gap > 4].max() * 1.40 >= score[k]):
        raise NoDetection("multiple comparable peaks")
    coarse = lo+k
    if signal == "prs":
        profile = dict(epoch="window", resource_id=0, first_symbol=p["first_symbol"],
                       sequence_id=p["sequence_id"], start_rb=0, num_rb=24, comb_offset=0,
                       point_a_bin=p["rx_first_bin"], radius_samples=8,
                       min_coherence=.10, min_peak_ratio=2.0)
        event = dict(epoch="window", tx_status="ok", muted=False, continuous=True,
                     resource_id=0, slot=p["slot"], rx_cp_index=coarse)
        try:
            delta, quality = prs.estimate(samples, profile, event)
        except ValueError as exc:
            raise NoDetection(str(exc)) from exc
    else:
        # Start the FFT 8 samples early so a slightly negative residual stays in the CP.
        bins, seq = srs.reference(srs.LAB_PROFILE)
        useful = samples[coarse+28:coarse+28+FFT]
        est = srs.estimate(useful, bins, seq, search=(0, 16), profile=srs.LAB_PROFILE)
        if est["strongest"] is None:
            raise NoDetection("no SRS peak")
        delta = est["strongest"]-8
        quality = float(score[k]/power[k])
    if abs(delta) > 2:
        raise NoDetection("coarse and fine peaks disagree")
    return coarse, delta, quality


def number(x):
    require(type(x) in (int, str, float), "expected a numeric value")
    return Fraction(str(x))


def uint(x):
    n = number(x)
    require(n.denominator == 1 and 0 <= n < 2**64 and not isinstance(x, float), "invalid integer tick")
    return int(n)


def rx_block(path, meta):
    require(meta["continuous"] is True and meta["format"] == "sc16_le", "need continuous sc16")
    require(path.stat().st_size == 4*uint(meta["samples"]) > 0, "wrong IQ size")
    with path.open("rb") as f:
        require(hashlib.file_digest(f, "sha256").hexdigest() == meta["sha256"], "IQ hash mismatch")
    return np.memmap(path, dtype="<i2", mode="r").reshape(-1, 2)


def measure(signal, data, m, epoch):
    p = PROFILES[signal]
    tx, rx = m["tx"], m["rx"]
    require(tx["epoch"] == rx["epoch"] == epoch and tx["signal"] == rx["signal"] == signal,
            "signal or epoch mismatch")
    require(uint(tx["cp_tick"]) == uint(tx["slot_start_tick"]) + cp_start(signal),
            "TX marker does not match first scheduled CP")
    require(tx["status"] == "ok" and tx["sent_samples"] == SLOT and tx["muted"] is False
            and tx["slot"] == rx["slot"] == p["slot"]
            and tx["symbol"] == p["first_symbol"] and tx["sfn"] == rx["sfn"]
            and uint(tx["sfn"]) < 1024 and int(tx["sfn"]) % 2 == 0, "invalid TX marker or occasion")
    require(tx["center_hz"] == p["tx_center_hz"] and rx["center_hz"] == p["rx_center_hz"],
            "frequency mismatch")
    tx_rate, rx_rate = number(tx["rate_hz"]), number(rx["rate_hz"])
    require(abs(tx_rate-FS) < Fraction(1,2) and abs(rx_rate-FS) < Fraction(1,2), "wrong rate")
    first = uint(rx["first_sample"])
    frac = number(rx["first_frac"])
    require(0 <= frac < 1, "bad sample fraction")
    start = uint(rx["predicted_cp"]) - RADIUS
    end = start + 2*RADIUS + p["symbols"]*SYMBOL
    require(0 <= start and end <= len(data), "incomplete RX window")
    span = data[start:end].astype(float)
    coarse, residual, quality = acquire(signal, span[:,0]+1j*span[:,1], RADIUS)
    index = start + coarse
    rx_time = (first + frac + index + number(residual))/rx_rate
    tx_time = uint(tx["cp_tick"])/tx_rate
    raw_ns = (rx_time-tx_time)*NS
    require(abs(raw_ns)*FS <= 256*NS, "TX/RX mismatch exceeds short-path profile")
    return dict(signal=signal, sfn=tx["sfn"], slot=tx["slot"], file_sample=index,
                quality_metric="comb_coherence" if signal=="prs" else "template_power_fraction",
                residual_samples=residual, quality=quality, raw_ns=float(raw_ns))


def analyze(directory, *, zero=None, reference_ns=None):
    """Pair adjacent DL and UL by epoch and frame. No absolute range without a reference."""
    plan = json.loads((directory/"events.json").read_text(encoding="utf8"))
    epoch = plan["epoch"]
    require(plan["profile"] == PROFILE_ID and isinstance(epoch,str) and epoch
            and isinstance(plan["setup"],str) and plan["setup"], "missing setup or wrong profile")
    require(plan["kind"] in ("simulation", "recording"), "expected an event log, not a TX template")
    identity = {k:plan[k] for k in ("kind","profile","setup","gnb","ue")}
    require(all(isinstance(plan[k], str) and plan[k] for k in ("gnb","ue"))
            and plan["gnb"]!=plan["ue"], "two distinct radios required")
    if plan["kind"]=="recording":
        pair = plan["pps"]
        require(pair["epoch"]==epoch and pair["clock_source"]==pair["time_source"]=="external"
                and pair["ref_locked"] is True and uint(pair["labels_checked"])>=12
                and uint(pair["max_pair_difference_ticks"])<=1, "missing or invalid PPS evidence")
    results = {}
    for name in PROFILES:
        e = plan[name]
        nodes = (plan["gnb"], plan["ue"]) if name=="prs" else (plan["ue"], plan["gnb"])
        require((e["tx"]["node"],e["rx"]["node"])==nodes, "direction or radio mismatch")
        raw = rx_block(directory/f"{name}.c16", e["rx"])
        results[name] = measure(name, raw, e, epoch)
    require(results["prs"]["sfn"] == results["srs"]["sfn"], "different DL/UL frames")
    dl, ul = plan["prs"]["tx"], plan["srs"]["tx"]
    gap = uint(ul["cp_tick"])/number(ul["rate_hz"]) - uint(dl["cp_tick"])/number(dl["rate_hz"])
    nominal = Fraction((ul["slot"]-dl["slot"])*SLOT + cp_start("srs")-cp_start("prs"), FS)
    require(abs(gap-nominal)*FS <= 8, "TX event spacing inconsistent with slot plan")
    values = {k:v["raw_ns"] for k,v in results.items()}
    values["paired"] = (values["prs"]+values["srs"])/2
    report = dict(**identity, epoch=epoch, observations=results, raw_ns=values)
    if zero is None:
        require(reference_ns is None, "a reference delay requires a separate baseline")
        return report
    require(all(zero[k]==v for k,v in identity.items()) and zero["epoch"]!=epoch,
            "reference must be a different event pair from the same setup")
    change = {k:val-float(number(zero["raw_ns"][k])) for k,val in values.items()}
    report.update(zero_epoch=zero["epoch"],relative_ns=change,
                  distance_change_m=change["paired"]*.299792458)
    if reference_ns is not None:
        ref = float(number(reference_ns))
        require(0 <= ref <= 1e6, "invalid reference delay")
        prop = ref+change["paired"]
        report.update(reference_ns=ref, propagation_ns=prop,
                      status="ok" if prop>=0 else "negative_delay",
                      distance_m=prop*.299792458 if prop>=0 else None)
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    cmd=parser.add_subparsers(dest="action",required=True)
    cmd.add_parser("export").add_argument("directory",type=Path)
    rx=cmd.add_parser("measure")
    rx.add_argument("directory",type=Path)
    rx.add_argument("--zero",type=Path,help="another event directory with a fixed reference path")
    rx.add_argument("--reference-ns",help="known one-way propagation delay at that path")
    a=parser.parse_args()
    try:
        if a.action=="export":
            result=export(a.directory)
        else:
            result=analyze(a.directory,zero=analyze(a.zero) if a.zero else None,
                           reference_ns=a.reference_ns)
        print(json.dumps(result,ensure_ascii=False,allow_nan=False,indent=2))
    except NoDetection as exc:
        print(f"no detection: {exc}",file=sys.stderr)
        return 2
    except (OSError, KeyError, ArithmeticError, TypeError, ValueError) as exc:
        print(f"invalid sounding input: {exc}",file=sys.stderr)
        return 1
    return 0


if __name__=="__main__":
    sys.exit(main())
