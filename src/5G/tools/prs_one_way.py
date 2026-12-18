#!/usr/bin/env python3
"""Offline, scheduled FR1 DL PRS. No RF control. One confirmed resource at a time.

30 kHz normal CP, 15.36 Msps, comb 4, four consecutive symbols. The upstream
schedule must identify Point A, the actual TX CP boundary and the approximate
RX CP boundary after coarse synchronization. The 20 MHz offline estimator
in prs20/estimate.py reuses only the PRS sequence generator below.
"""
import argparse
from fractions import Fraction
import json
import math
from pathlib import Path
from statistics import median
import sys
import numpy as np

FS = 15_360_000
N = 512
COMB = (0, 2, 1, 3)
OVERSAMPLE = 16


def prs_symbols(sequence_id, slot, symbol, m_start, count):
    """TS 38.211 V17.10.0 5.2.1, 7.4.1.7.2. m starts at Point A."""
    q, r = divmod(sequence_id, 1024)
    seed = ((q << 22) + 1024 * (14 * slot + symbol + 1) * (2*r+1) + r) % (1 << 31)
    x1, x2 = 1, seed
    bits = []
    for i in range(1600 + 2*(m_start + count)):
        if i >= 1600 + 2*m_start:
            bits.append((x1 ^ x2) & 1)
        x1 = (x1 >> 1) | (((x1 ^ (x1 >> 3)) & 1) << 30)
        x2 = (x2 >> 1) | (((x2 ^ (x2 >> 1) ^ (x2 >> 2) ^ (x2 >> 3)) & 1) << 30)
    signs = 1 - 2*np.asarray(bits)
    return (signs[::2] + 1j*signs[1::2])/math.sqrt(2)


def integer(obj, name, low=0, high=2**64-1):
    n = obj[name]
    if type(n) is not int or not low <= n <= high:
        raise ValueError(f"invalid {name}")
    return n


def estimate(iq, profile, event):
    """Noncoherent sum across symbols. Delay in RX samples relative to first CP."""
    if event["tx_status"] != "ok" or event["muted"] is not False or event["continuous"] is not True:
        raise ValueError("inactive PRS or discontinuous recording")
    if event["epoch"] != profile["epoch"] or event["resource_id"] != profile["resource_id"]:
        raise ValueError("PRS resource/segment mismatch")
    slot = integer(event, "slot", 0, 19)
    start = integer(profile, "first_symbol", 0, 10)
    seq = integer(profile, "sequence_id", 0, 4095)
    rb = integer(profile, "start_rb", 0, 2176)
    width = integer(profile, "num_rb", 24, 40)
    offset = integer(profile, "comb_offset", 0, 3)
    first_bin = integer(profile, "point_a_bin", -32768, 255) + 12*rb
    if width % 4 or first_bin < -256 or first_bin + 12*width > 256:
        raise ValueError("PRS allocation outside captured band or invalid RB count")
    # Search strictly within a CP and a single comb ambiguity interval (128 samples).
    radius = integer(profile, "radius_samples", 4, 32)
    pos = integer(event, "rx_cp_index")
    offsets = np.arange(-radius*OVERSAMPLE, radius*OVERSAMPLE + 1)
    score = np.zeros(len(offsets))
    energy = 0.0
    count = 3*width
    for j, shift in enumerate(COMB):
        pos += 44 if start+j == 0 else 36
        if pos+N > len(iq):
            raise ValueError("truncated PRS window")
        bins = first_bin+(offset+shift)%4+np.arange(count)*4
        data = np.fft.fft(iq[pos:pos+N])[bins % N]
        pos += N
        ref = prs_symbols(seq, slot, start+j, 3*rb, count)
        grid = np.zeros(N*OVERSAMPLE, dtype=complex)
        grid[bins % len(grid)] = data * np.conj(ref)
        energy += float(np.vdot(data, data).real) * count
        score += abs(np.fft.ifft(grid)[offsets] * len(grid))**2
    if not math.isfinite(energy) or energy <= 0 or not np.all(np.isfinite(score)):
        raise ValueError("invalid PRS energy")
    peak = int(score.argmax())
    if peak == 0 or peak == len(score)-1:
        raise ValueError("peak at window boundary")
    outside = np.abs(offsets-offsets[peak]) >= OVERSAMPLE*2
    second = float(score[outside].max())
    ratio = float(profile["min_peak_ratio"])
    coherence = float(profile["min_coherence"])
    if not (1 < ratio < math.inf and 0 < coherence <= 1):
        raise ValueError("invalid quality gates")
    if score[peak] <= second*ratio or score[peak] < energy*coherence:
        raise ValueError("ambiguous or incoherent PRS peak")
    a,b,d = score[peak-1:peak+2]
    if 2*b-a-d <= 0:
        raise ValueError("flat PRS peak")
    delta = (offsets[peak]+0.5*(d-a)/(2*b-a-d))/OVERSAMPLE
    return float(delta),float(b/energy)


def report(iq, config):
    p = config["profile"]
    if p["rx_rate_hz"] != FS or not p["epoch"] or not p["setup_id"]:
        raise ValueError("unsupported PRS time reference")
    tx_rate = integer(p,"tx_rate_hz",1)
    origin = integer(p,"rx_first_tick")
    # The calibration profile is explicitly tied to the scheduled signal.
    identity = {key:p[key] for key in ("sequence_id","resource_id","resource_set","trp",
                "frequency_layer","first_symbol","start_rb","num_rb","comb_offset",
                "point_a_bin","rx_rate_hz","tx_rate_hz")}
    if ("reference_delay_ns" in config) == ("calibration" in config):
        raise ValueError("choose a known reference delay OR a calibration")
    if "calibration" in config:
        cal = config["calibration"]
        if cal["profile"] != identity or cal["setup_id"] != p["setup_id"]:
            raise ValueError("calibration mismatch")
        fixed = Fraction(str(cal["fixed_delay_ns"]))
    else:
        reference = Fraction(str(config["reference_delay_ns"]))
        if reference < 0:
            raise ValueError("negative reference delay")
    delays = []
    sent = set()
    windows = set()
    rows = []
    for e in config["events"]:
        delta, quality = estimate(iq,p,e)
        tx = integer(e,"tx_tick")
        if tx in sent or e["rx_cp_index"] in windows:
            raise ValueError("duplicate PRS observation")
        sent.add(tx)
        windows.add(e["rx_cp_index"])
        tick = origin+e["rx_cp_index"]+math.floor(delta)
        if not 0 <= tick < 2**64:
            raise ValueError("invalid PRS receive tick")
        frac = delta-math.floor(delta)
        delay = ((tick+Fraction(str(frac)))/FS-Fraction(tx,tx_rate))*10**9
        if abs(delay) > 1000000:
            raise ValueError("PRS event outside raw +/-1 ms pairing window")
        delays.append(delay)
        if "reference_delay_ns" in config:
            continue
        prop = delay-fixed
        rows.append(dict(identity, epoch=e["epoch"],slot=e["slot"],
                    occasion=integer(e,"occasion"),repetition=integer(e,"repetition"),
                    tx_tick=str(tx),rx_tick=str(tick),rx_frac=frac,quality=quality,
                    raw_delay_ns=float(delay),propagation_delay_ns=float(prop),
                    distance_m=float(prop)*0.299792458,tx_status="ok",
                    status="ok" if prop>0 else "negative_delay"))
    if not delays:
        raise ValueError("empty PRS schedule")
    if "reference_delay_ns" in config:
        return {"calibration":dict(profile=identity,setup_id=p["setup_id"],pairs=len(delays),
                                   reference_delay_ns=str(reference),
                                   fixed_delay_ns=str(median(delays)-reference))}
    return {"signal":"PRS","applied_calibration":cal,"observations":rows}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iq",required=True,type=Path,help="continuous little-endian complex64")
    parser.add_argument("--schedule",required=True,type=Path)
    args=parser.parse_args()
    try:
        if args.iq.stat().st_size % 8:
            raise ValueError("partial complex sample")
        result=report(np.memmap(args.iq,dtype="<c8",mode="r"),
                      json.loads(args.schedule.read_text(encoding="utf-8")))
        print(json.dumps(result,allow_nan=False,indent=2))
        return 0 if "calibration" in result or any(r["status"]=="ok" for r in result["observations"]) else 2
    except (ValueError,KeyError,TypeError,OSError,ArithmeticError) as exc:
        print("PRS:",exc,file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
