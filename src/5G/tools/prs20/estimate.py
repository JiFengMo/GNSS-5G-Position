"""File-only 20/40 MHz DL PRS timing on validated, SSB-anchored sc16 samples.

No RF or filesystem discovery. The caller verifies both radio profiles, the
PPS session, every TX marker, RX continuity and the SSB-to-SFN assignments.
"""
from collections import Counter
import csv
from fractions import Fraction
from functools import lru_cache
import json
import math
from pathlib import Path
import statistics
import sys
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prs_one_way import prs_symbols

FS = 30_720_000
N = 1024
CP = 72
SLOT = 15360
SSB_CP = 2208
PRS_CP = 4400
PREDICT = 3*SLOT + PRS_CP - SSB_CP
SPAN = 4*(N+CP)
PERIOD = FS//50
RADIUS = 16
OVERSAMPLE = 16
MIN_COHERENCE = 0.10
MIN_PEAK_RATIO = 2.
GUARD = 4  # same physical delay as two samples at 15.36 MS/s
START_RB = {24: 13, 48: 1}
POINT_A_BIN = -304  # (3595.68 - 3604.80) MHz / 30 kHz at RX

# Standalone 20 MHz replay kits contain estimate.py and prs_one_way.py only.
# Keep their constants and the 20 MHz-only START_RB whitelist for gain_windows.
_LEGACY = SimpleNamespace(mhz=20, fs=FS, nfft=N, cp=CP, period=PERIOD,
                          point_a_bin=POINT_A_BIN, predict=PREDICT, span=SPAN,
                          radius=RADIUS, guard=GUARD)


def _profile(rb):
    rb = _uint(rb)
    if rb in START_RB:
        return _LEGACY
    if rb == 104:
        from nr_bandwidth import get_profile
        return get_profile(40)
    raise ValueError("expected 24, 48 or 104 RB")


def _uint(x):
    if not isinstance(x, (int, np.integer)) or isinstance(x, bool) or not 0 <= int(x) < 2**64:
        raise ValueError("nonnegative integer timestamp/index required")
    return int(x)


def _rate(x, nominal=FS):
    rate = Fraction(str(x))
    if abs(rate-nominal) >= Fraction(1,2):
        raise ValueError(f"expected an actual {nominal/1e6:g} MS/s rate")
    return rate


def stats(x):
    if not x:
        return None
    median = statistics.median(x)
    deviation = sorted(abs(t-median) for t in x)
    return dict(n=len(x), median=median, mean=statistics.mean(x),
                stdev=statistics.stdev(x) if len(x)>1 else None,
                p95_abs_dev=deviation[math.ceil(.95*len(x))-1])


@lru_cache(maxsize=4)
def reference(rb, seq):
    """TS 38.211 V17.10.0 §§5.2.1, 7.4.1.7.2–3. Gold indexing starts at Point A."""
    p = _profile(rb)
    start = START_RB[rb] if rb in START_RB else p.prs_start_rb
    bins = (p.point_a_bin + 12*start + np.array([0,2,1,3])[:,None]
            + 4*np.arange(3*rb))
    chips = np.array([prs_symbols(seq,3,s,3*start,3*rb) for s in range(4,8)])
    bins.flags.writeable = chips.flags.writeable = False
    return bins, chips


def detect(iq, pos, rb, seq, *, methods=False):
    """Search near the predicted CP. Optional method offsets are relative to pos."""
    if type(methods) is not bool:
        raise ValueError("expected a boolean methods option")
    p = _profile(rb)
    if pos < 0 or pos + p.span > len(iq):
        return dict(status="edge")
    bins, chips = reference(rb, seq)
    x = iq[pos:pos+p.span].reshape(4, p.nfft+p.cp, 2)
    # Start early inside the CP for either sign of the predicted delay.
    y = x[:,p.cp-p.radius:p.cp-p.radius+p.nfft]
    fft = np.fft.fft(y[:,:,0] + 1j*y[:,:,1], axis=1, norm="ortho")
    comb = np.take_along_axis(fft,bins % p.nfft,axis=1)
    energy = float(np.vdot(comb,comb).real)
    if energy <= 0:
        return dict(status="rejected", reason="zero_comb_energy")
    # Comb-4 has a period of nfft/4 samples. The initial frequency of each
    # symbol only adds phase, which cancels in this noncoherent power sum.
    size = p.nfft//4 * OVERSAMPLE
    channel = comb*chips.conj()
    response = np.fft.ifft(channel, n=size, axis=1)[:,:2*p.radius*OVERSAMPLE+1]*size
    score = np.sum(abs(response)**2,axis=0)/(energy*comb.shape[1])
    k = int(score.argmax())
    second = float(score[abs(np.arange(len(score))-k) >= p.guard*OVERSAMPLE].max())
    peak = float(score[k])
    # Unitary FFT. Energy includes noise/interference on the selected RE.
    # Projection is a digital diagnostic, not an RF input power estimate.
    result = dict(quality=peak, rival_quality=second,
                  comb_energy_fs2_samples=energy/32768**2,
                  projected_energy_fs2_samples=peak*energy/32768**2)
    if k in (0,len(score)-1):
        return dict(result,status="rejected",reason="boundary_peak")
    if peak < MIN_COHERENCE:
        return dict(result,status="rejected",reason="low_coherence")
    if peak <= MIN_PEAK_RATIO*second:
        return dict(result,status="rejected",reason="ambiguous_peak")
    a,b,c = score[k-1:k+2]
    if 2*b-a-c <= 0:
        return dict(result,status="rejected",reason="flat_peak")
    delta = float((k+.5*(c-a)/(2*b-a-c))/OVERSAMPLE-p.radius)
    if methods:
        from toa_estimators import timing_estimates
        extra = timing_estimates(channel, bins, p.nfft, delta+p.radius, radius=p.radius)
        # Responses refer to the early FFT start. Undo its lead exactly once.
        for key in ("phase_samples", "first_samples"):
            if extra[key] is not None:
                extra[key] = float(extra[key])-p.radius
        result.update(extra)
    return dict(result,status="ok",file_sample=pos+round(delta),residual_samples=delta-round(delta))


def _schedule(anchors, period=PERIOD):
    if not anchors:
        raise ValueError("empty PRS schedule")
    schedule = []
    for a in anchors:
        sfn = _uint(a["sfn"])
        sample = a["ssb_sample"]
        tick = _uint(a["tx_prs_cp_tick"])
        if sfn>=1024 or sfn%2:
            raise ValueError("PRS requires even SFN")
        if schedule and (sfn != (schedule[-1][0]+2)%1024 or tick != schedule[-1][2]+period):
            raise ValueError("nonconsecutive PRS schedule")
        schedule.append((sfn,None if sample is None else _uint(sample),tick))
    return schedule


def _write(path,rows):
    fields = list(dict.fromkeys(["sfn","status","reason"]+[k for r in rows for k in r]))
    with path.open("x",encoding="utf-8",newline="") as f:
        writer = csv.DictWriter(f,fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def analyze(iq, anchors, rb, fs, first_tick, out, *, tx_fs=None, first_anchor_backfill=False,
            methods=False):
    """One master tick per complex sample. Neither rate is rounded to nominal.

    Anchors are time-ordered dicts with sfn, ssb_sample (or None if missed)
    and tx_prs_cp_tick, including all scheduled occasions in the recording.
    With first_anchor_backfill, pass measured SSBs only. Predict in both
    directions from the first match, including windows before it was known.
    With methods, retain phase and first-path diagnostics on accepted main
    windows. Controls and primary acceptance always use the same peak gates.
    """
    out = Path(out)
    rb = _uint(rb)
    p = _profile(rb)
    if type(methods) is not bool:
        raise ValueError("expected a boolean methods option")
    if not (isinstance(iq,np.ndarray) and iq.dtype == np.dtype("<i2") and
            iq.ndim==2 and iq.shape[1]==2 and len(iq)>0):
        raise ValueError("expected little-endian sc16 [I,Q] samples")
    first = _uint(first_tick)
    rx_rate = _rate(fs,p.fs)
    tx_rate = rx_rate if tx_fs is None else _rate(tx_fs,p.fs)
    schedule = _schedule(anchors,p.period)
    if type(first_anchor_backfill) is not bool:
        raise ValueError("expected a boolean backfill option")
    anchor = None
    if first_anchor_backfill:
        if any(ssb is not None and ssb >= len(iq) for _, ssb, _ in schedule):
            raise ValueError("measured SSB outside the recording")
        anchor = next((a for a in schedule if a[1] is not None), None)
    batches = {}
    for case,seq,shift in (("scheduled",37,0), ("wrong_id",38,0), ("odd_frame",37,p.period//2)):
        rows = []
        for sfn,ssb,tick in schedule:
            row = dict(sfn=(sfn+bool(shift)) % 1024, ssb_sample=ssb)
            rows.append(row)
            if case=="scheduled":
                row["tx_prs_cp_tick"] = tick
            if anchor is not None:
                # One tick per sample. A virtual SSB may precede sample zero
                # while the entire PRS still fits. Only detect() slices IQ.
                dt = tick - anchor[2]
                origin = anchor[1] + dt
                row.update(predicted_ssb_sample=origin,
                           prediction="backfill" if dt < 0 else "forward" if dt > 0 else "anchor")
            elif ssb is None:
                row["status"] = "no_ssb"
                continue
            else:
                origin = ssb
            pos = origin + p.predict + shift
            row.update(predicted_file_sample=pos,
                       **detect(iq,pos,rb,seq,methods=methods and case=="scheduled"))
            if case!="scheduled" or row["status"]!="ok":
                continue
            rx_tick = first + row["file_sample"] + Fraction(str(row["residual_samples"]))
            delay = rx_tick/rx_rate - tick/tx_rate
            # Keep the same physical short-path tolerance for both rates.
            if abs(delay)*FS > 512:
                row.update(status="rejected",reason="outside_short_path_window")
                continue
            row.update(rx_tick=int(rx_tick),rx_frac=float(rx_tick-int(rx_tick)),raw_ns=float(delay*10**9))
            if methods:
                for name in ("phase","first"):
                    offset = row[name+"_samples"]
                    row[name+"_ns"] = None
                    if offset is not None:
                        extra_delay = (first+pos+Fraction(str(offset)))/rx_rate - tick/tx_rate
                        if abs(extra_delay)*FS > 512:
                            row[name+"_status"] = "outside_delay_window"
                            row[name+"_samples"] = None
                            row[name+"_identifiable"] = False
                        else:
                            row[name+"_ns"] = float(extra_delay*10**9)
        counts = Counter(r["status"] for r in rows)
        batches[case] = dict(sequence_id=seq,shift_samples=shift,windows=rows,
            attempted=counts["ok"]+counts["rejected"],valid=counts["ok"],counts=dict(counts),
            reasons=dict(Counter(r["reason"] for r in rows if "reason" in r)))

    main = batches.pop("scheduled")
    accepted = [r for r in main["windows"] if r["status"]=="ok"]
    zero = accepted[0]["raw_ns"] if accepted else None
    for r in accepted:
        r["relative_ns"] = r["raw_ns"]-zero
        r["relative_m"] = r["relative_ns"]*.299792458
    controls_ok = (batches["wrong_id"]["attempted"]==main["attempted"]
                   and all(v["valid"]==0 and v["attempted"]>0 for v in batches.values()))
    start = START_RB[rb] if rb in START_RB else p.prs_start_rb
    report = dict(**main,schema=f"prs{p.mhz}-v1",method="ssb-guided",rb=rb,start_rb=start,
        point_a_bin=p.point_a_bin,comb=4,num_re=12*rb,slot=3,first_symbol=4,
        ssb_matched=sum(pos is not None for _,pos,_ in schedule),planned=len(schedule),
        first_master_tick=first,rx_hz=str(rx_rate),tx_hz=str(tx_rate),
        gates=dict(radius_samples=p.radius,min_coherence=MIN_COHERENCE,
                   min_peak_ratio=MIN_PEAK_RATIO,guard_samples=p.guard),
        controls=batches,controls_passed=controls_ok,complete=bool(accepted) and controls_ok,
        calibrated=False,zero_policy="first_valid_window",zero_ns=zero,
        note="One-way relative change. Raw delay includes uncalibrated hardware and clock offsets.",
        **{k:stats([r[k] for r in accepted]) for k in
           ("raw_ns","relative_ns","relative_m","quality","projected_energy_fs2_samples")})
    if first_anchor_backfill:
        early = [r for r in main["windows"] if r.get("prediction") == "backfill"]
        report.update(schema=f"prs{p.mhz}-v2", method="first-anchor-backfill",
                      backfill=dict(anchor_sfn=anchor[0] if anchor else None,
                                    anchor_ssb_sample=anchor[1] if anchor else None,
                                    anchor_tx_prs_cp_tick=anchor[2] if anchor else None,
                                    before_anchor=len(early),
                                    attempted=sum(r["status"] in ("ok","rejected") for r in early),
                                    valid=sum(r["status"] == "ok" for r in early),
                                    requires_future_ssb=bool(early)))
    if methods:
        for name in ("phase","first"):
            ns, status = name+"_ns", name+"_status"
            report[ns] = stats([r[ns] for r in accepted if r[ns] is not None])
            report[status] = dict(Counter(r[status] for r in accepted))
    out.mkdir(parents=True,exist_ok=False)
    _write(out/"windows.csv",main["windows"])
    for name,batch in batches.items():
        _write(out/(name+".csv"),batch["windows"])
    (out/"report.json").write_text(json.dumps(report,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    return report
