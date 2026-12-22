"""20/40 MHz SRS templates and file-only ToA. No USRP access.

One timestamp tick equals one complex sample. No absolute calibration or RTT.
Both analysis modes use all scheduled windows, including single-shot rejects.
The 104 RB profile is offline only. The paired hardware protocol stays at 20 MHz.
"""
from collections import Counter
from fractions import Fraction
from functools import lru_cache
import math
import statistics
import sys

import numpy as np

if __package__:
    from . import ul_profile as u
else:
    import ul_profile as u

if str(u.HERE.parent) not in sys.path:
    sys.path.insert(0, str(u.HERE.parent))


SEARCH = 512
EARLY = 16
FINE = 32
RESIDUAL = 4
MIN_RATIO = 1.40
MAX_CP_RIVAL = 0.25
GROUP = 5
GATES = {(24, 1): .150, (48, 1): .078, (104, 1): .038,
         (24, GROUP): .052, (48, GROUP): .026, (104, GROUP): .013}
LIGHT_M_PER_NS = 0.299792458
METHODS = ("phase", "first")


def profile(rb):
    """File-only schedule. The cp field is the CP start within slot 8."""
    u.need(type(rb) is int and rb in (24, 48, 104), "Expected 24, 48 or 104 SRS RB")
    if rb != 104:
        return dict(u.profile(rb), normal_cp=u.NORMAL_CP, slot_samples=u.SLOT, ticks=u.TICKS,
                    search=SEARCH, early=EARLY, residual=RESIDUAL, rival_gap=192//rb)

    from nr_bandwidth import get_profile
    p = get_profile(40)
    start = 13*p.fs
    first = (p.grid_rb-rb)//2
    ticks = tuple(start + 8*p.slot + i*p.period for i in range(u.COUNT))
    # Preserve the useful-symbol RMS (3072 complex sc16 counts) and all search
    # intervals in seconds when increasing the sample rate by 3/2.
    return dict(protocol="SRS-UL40-OFFLINE", center=p.center_hz, fs=p.fs, master=p.fs,
                bandwidth=p.mhz*10**6, fft=p.nfft, scs=30_000, carrier_rb=p.grid_rb,
                point_a=p.point_a_hz, slot=8, symbol=13, sequence_id=84, comb=2, comb_offset=0,
                rb=rb, start_rb=first, first_bin=12*first-6*p.grid_rb, c_srs=25, b_srs=0,
                cyclic_shift=0, hopping=False, port=1000, normal_cp=p.cp, slot_samples=p.slot,
                cp=p.slot-p.nfft-p.cp, length=p.slot+4*p.nfft, period=p.period, bursts=u.COUNT,
                rx_samples=2*p.fs, start_tick=start, ticks=ticks, scale=3072*math.sqrt(p.nfft/(6*rb)),
                wave_sha256="1bc5d7f5d744b3596c0060303fb7fa56c87978a8747c2035260efe89861bd69a",
                search=p.nfft//2, early=p.nfft//64, residual=p.nfft//256, rival_gap=3*p.nfft//(16*rb))


def false_alarm_bound(rb, count):
    """Union bound for iid circular white Gaussian noise, *not* a real RF guarantee.

    A unit-vector squared projection on L tones has tail (1-x)^(L-1).
    A sum of independent fractions is dominated by Gamma(count, rate=L-1).
    Include all codes/times, timing offsets and admissible fine cells.
    """
    p = profile(rb)
    cells = (3*u.COUNT//count)*(2*p["search"]+1)*(2*p["residual"]*FINE+1)
    q, rate = GATES[rb, count], 6*rb-1
    if count == 1:
        return cells*(1-q)**rate
    x = rate*count*q
    return cells*math.exp(-x)*sum(x**i/math.factorial(i) for i in range(count))


@lru_cache(maxsize=6, typed=True)
def template(rb, seq_id=84):
    """TS 38.211 V17.10.0 §§5.2.2.1, 6.4.1.4.2–3. One port, no hopping."""
    p = profile(rb)
    u.need(type(seq_id) is int and 0 <= seq_id <= 1023, "Invalid SRS sequence ID")
    length = rb*12//p["comb"]
    prime = {144: 139, 288: 283, 624: 619}[length]
    root = math.floor(prime*((seq_id % 30)+1)/31+.5)
    i = np.arange(length)
    m = i % prime
    code = np.exp(-1j*np.pi*root*m*(m+1)/prime)
    bins = p["first_bin"] + p["comb"]*i
    spectrum = np.zeros(p["fft"], complex)
    spectrum[bins] = code
    useful = np.fft.ifft(spectrum, norm="ortho")
    for a in (useful, bins, code):
        a.setflags(write=False)
    return useful, bins, code


def symbol(rb, delay=0., seq_id=84):
    """One sc16 symbol with CP. Delay is a cyclic, fractional shift in samples.

    Put the integer propagation delay in the placement of this symbol in IQ.
    """
    p = profile(rb)
    useful, bins, code = template(rb, seq_id)
    if not math.isfinite(delay):
        raise ValueError("Non-finite SRS delay")
    if delay:
        spectrum = np.zeros(p["fft"], complex)
        spectrum[bins] = code * np.exp(-2j*np.pi*bins*delay/p["fft"])
        useful = np.fft.ifft(spectrum, norm="ortho")
    samples = p["scale"]*np.r_[useful[-p["normal_cp"]:], useful]
    iq = np.rint(np.column_stack((samples.real, samples.imag)))
    u.need(np.isfinite(iq).all() and np.max(np.abs(iq)) < 32767, "Invalid SRS amplitude")
    return iq.astype("<i2")


def waveform(rb, delay=0.):
    p = profile(rb)
    burst = np.zeros((p["length"], 2), dtype="<i2")
    burst[p["cp"]:p["slot_samples"]] = symbol(rb, delay)
    return burst


def detect(iq, centers, rb, seq_id=84, *, methods=False):
    """Refine the coarse peak on the comb. Optional offsets refer to centers."""
    if type(methods) is not bool:
        raise ValueError("expected a boolean methods option")
    n = len(centers)
    p = profile(rb)
    fft, cp, search, early = p["fft"], p["normal_cp"], p["search"], p["early"]
    u.need(n in (1, GROUP), "SRS needs one or five centers")
    signal, bins, code = template(rb, seq_id)
    start = np.asarray(centers) + cp - search - early
    span = 2*search + early + fft
    if start.min() < 0 or start.max()+span > len(iq):
        return dict(status="edge", reason="incomplete_search")
    x = iq[start[:, None]+np.arange(span)]
    data = x[:, :, 0]+1j*x[:, :, 1]
    power = np.sum(abs(data)**2, axis=1)
    if np.any(power == 0):
        return dict(status="rejected", reason="empty_window")
    corr = np.array([abs(np.correlate(row[early:], signal, "valid"))**2 for row in data])
    score = np.mean(corr/power[:, None], axis=0)
    k = int(np.argmax(score))
    width = p["rival_gap"]
    votes = int(np.sum(abs(corr.argmax(axis=1)-k) <= width//2))
    result = dict(coarse_offset=k-search, votes=votes)
    if k in (0, 2*search) or score[k] <= 0:
        return dict(result, status="rejected", reason="boundary_or_empty")
    gap = abs(np.arange(2*search+1)-k)
    rival = float(score[gap > width].max()/score[k])
    near = float(score[(gap > width) & (gap < cp)].max()/score[k])
    grid = np.fft.fft(data[:, k:k+fft], axis=1)
    tones = grid[:, bins]
    energy = np.sum(abs(tones)**2, axis=1)
    if np.any(energy == 0):
        return dict(result, status="rejected", reason="zero_comb")
    size = fft//2*FINE
    channel = tones * code.conj()
    response = np.fft.ifft(channel, n=size, axis=1)[:, :2*early*FINE+1]*size
    fine = np.mean(abs(response)**2/(len(code)*energy[:, None]), axis=0)
    peak = int(np.argmax(fine))
    result.update(quality=float(fine[peak]), rival_fraction=rival, cp_rival_fraction=near,
                  # Unitary FFT energy in full-scale squared sample units, per burst.
                  # No conversion to dBm. Projection includes noise and multipath.
                  comb_energy_fs2_samples=float(np.mean(energy)/(fft*32768**2)),
                  projected_energy_fs2_samples=float(np.mean(abs(response[:,peak])**2)/
                                                      (len(code)*fft*32768**2)),
                  comb_fraction=float(np.mean(energy/np.sum(abs(grid)**2, axis=1))))
    for reject, why in ((fine[peak] < GATES[rb, n], "low_comb_coherence"),
                        (votes <= n//2, "inconsistent_peaks"),
                        (abs(peak-early*FINE) > p["residual"]*FINE, "coarse_fine_disagreement"),
                        (rival*MIN_RATIO >= 1, "ambiguous_burst"),
                        (near >= MAX_CP_RIVAL, "competing_path_in_cp")):
        if reject:
            return dict(result, status="rejected", reason=why)
    a, b, c = fine[peak-1:peak+2]
    if 2*b-a-c <= 0:
        return dict(result, status="rejected", reason="flat_peak")
    delta = float((peak+.5*(c-a)/(2*b-a-c))/FINE - early)
    if abs(delta) > p["residual"]:
        return dict(result, status="rejected", reason="residual")
    if methods:
        from toa_estimators import timing_estimates
        # The FFT starts early inside the CP. Convert each estimate from that
        # origin back to a signed offset relative to the scheduled CP center.
        estimates = timing_estimates(channel, np.broadcast_to(bins, channel.shape), fft,
                                     early+delta, radius=early)
        result.update(estimates)
        for name in METHODS:
            status = estimates[name+"_status"]
            offset = None
            if status == "ok":
                offset = float(estimates[name+"_samples"] + result["coarse_offset"]-early)
                if not abs(offset) <= search:
                    status, offset = "outside_delay_window", None
            result[name+"_status"] = status
            result[name+"_samples"] = offset
    return dict(result, status="ok", residual_samples=delta)


def stats(values):
    if not values:
        return None
    median = statistics.median(values)
    deviation = sorted(abs(x-median) for x in values)
    return dict(n=len(values), median=median, mean=statistics.mean(values),
                stdev=statistics.stdev(values) if len(values)>1 else None,
                p95_abs_dev=deviation[math.ceil(.95*len(values))-1])


def _method_times(row, predicted_tick, rx, cp_tick, tx, p):
    for name in METHODS:
        ns = None
        if row["status"] != "ok":
            row[name+"_status"] = "not_detected"
            row[name+"_samples"] = None
        elif row[name+"_status"] == "ok":
            arrival = predicted_tick + Fraction(str(row[name+"_samples"]))
            delay = arrival/rx - cp_tick/tx
            if abs(delay)*p["fs"] <= p["search"]:
                ns = float(delay*10**9)
            else:
                row[name+"_status"] = "outside_delay_window"
                row[name+"_samples"] = None
        row[name+"_ns"] = ns


def analyze(iq, first_tick, rx_hz, tx_ticks, tx_hz, rb, group=1, *, methods=False):
    """Require the full 2 s capture, actual first tick and observed TX times."""
    if type(methods) is not bool:
        raise ValueError("expected a boolean methods option")
    p = profile(rb)
    fs, slot, cp, period = p["fs"], p["slot_samples"], p["cp"], p["period"]
    u.need(type(group) is int and group in (1, GROUP) and false_alarm_bound(rb, group) < .01,
           "Invalid grouping or gate")
    u.need(isinstance(iq, np.ndarray) and iq.dtype == np.dtype("<i2")
           and iq.shape == (p["rx_samples"], 2), "Need full signed little-endian sc16 IQ")
    u.need(all(type(t) is int for t in tx_ticks) and tuple(tx_ticks) == p["ticks"],
           "Missing, duplicate or off-schedule TX timestamps")
    u.need(type(first_tick) is int and first_tick <= tx_ticks[0]+cp-slot
           and first_tick+p["rx_samples"] >= tx_ticks[-1]+period//2+2*slot, "Insufficient RX margin")
    rx, tx = Fraction(str(rx_hz)), Fraction(str(tx_hz))
    u.need(abs(rx-fs) < .5 and abs(tx-fs) < .5, f"Need actual {fs/1e6:g} MS/s rates")
    batches = {}
    for name, seq, shift in (("scheduled", 84, 0), ("wrong_id", 85, 0), ("odd_frame", 84, period//2)):
        rows = []
        for i in range(0, u.COUNT, group):
            ticks = tx_ticks[i:i+group]
            centers = [round((t+cp+shift)/tx*rx-first_tick) for t in ticks]
            j = group//2
            cp_tick = ticks[j]+cp+shift
            extra = methods and name == "scheduled"
            row = dict(index=i+j, first_index=i, last_index=i+group-1,
                       predicted_file_sample=centers[j], **detect(iq, centers, rb, seq, methods=extra))
            rows.append(row)
            if name == "scheduled":
                row.update(tx_slot_tick=ticks[j], tx_cp_tick=cp_tick)
            if row["status"] == "ok":
                sample = centers[j]+row["coarse_offset"]
                tick = first_tick + sample + Fraction(str(row["residual_samples"]))
                ns = (tick/rx-cp_tick/tx)*10**9
                if abs(ns)*fs > p["search"]*10**9:
                    row.update(status="rejected", reason="outside_delay_window")
                elif name == "scheduled":
                    row.update(file_sample=sample, rx_tick=int(tick), rx_frac=float(tick-int(tick)), raw_ns=float(ns))
            if extra:
                _method_times(row, first_tick+centers[j], rx, cp_tick, tx, p)
        counts = Counter(r["status"] for r in rows)
        reasons = Counter(r["reason"] for r in rows if "reason" in r)
        batches[name] = dict(sequence_id=seq, shift_samples=shift, windows=rows, valid=counts["ok"],
                             attempted=len(rows)-counts["edge"], counts=dict(counts), reasons=dict(reasons))

    primary = batches.pop("scheduled")
    accepted = [r for r in primary["windows"] if r["status"] == "ok"]
    zero = accepted[0]["raw_ns"] if accepted else None
    for row in accepted:
        row["relative_ns"] = row["raw_ns"]-zero
        row["relative_m"] = row["relative_ns"]*LIGHT_M_PER_NS
    passed = all(v["attempted"] == u.COUNT//group and not v["valid"] for v in batches.values())
    complete = bool(accepted) and primary["attempted"] == u.COUNT//group and passed
    if methods:
        for name in METHODS:
            key = name+"_ns"
            primary[key] = stats([w[key] for w in accepted if w[key] is not None])
            status = name+"_status"
            primary[status] = dict(Counter(w[status] for w in accepted))
    # Radio identity and gain readbacks belong to the capture manifest.
    config = u.profile(rb) if rb in u.WAVE else {k:v for k,v in p.items() if k != "ticks"}
    return dict(**primary, controls=batches, controls_passed=passed, complete=complete,
                calibrated=False, zero_policy="first_valid_group" if group > 1 else "first_valid_window",
                zero_ns=zero, note="Strongest path, raw UL delay includes hardware and clock offsets.",
                first_master_tick=first_tick, rx_hz=str(rx), tx_hz=str(tx),
                slot=8, symbol=13, center_hz=p["center"], cp_offset=cp, config=config,
                profile=f"n78-ul{p['bandwidth']//10**6}-rb{rb}", quality_metric="comb_coherence",
                periods_per_group=group, update_ms=group*20, minimum_votes=group//2+1,
                white_noise_only_false_alarm_upper_bound=false_alarm_bound(rb, group),
                gates=dict(search_samples=p["search"], min_coherence=GATES[rb, group],
                           min_peak_ratio=MIN_RATIO, max_cp_rival=MAX_CP_RIVAL,
                           min_rival_gap_exclusive=p["rival_gap"], max_residual=p["residual"]),
                **{k: stats([r[k] for r in accepted]) for k in ("raw_ns", "relative_ns", "relative_m")})
