"""Independent endpoint synthesis. No channel truth is supplied to the decoder."""
from __future__ import annotations

import hashlib
import numpy as np

from common import (CP, MAX_CYCLES, PERIOD, PRE, PREFIX, RATE, RX, TX, WINDOW,
                    check, compact, integer, number, trial_name)
from marker import identity, make_burst, marker
from pilots import waveform
from records import plan, record

FAULTS = {"gap", "no_ack", "mute", "bad_tag"}
C = 299_792_458.


def validate(s):
    check(isinstance(s, dict) and set(s)-{"hold_s"} == {
        "trial", "seed", "distance_m", "speed_mps", "noise_rms", "dl_hw_ns", "ul_hw_ns",
        "base", "terminal"}, "unexpected or missing scenario settings")
    trial_name(s["trial"])
    integer(s["seed"], 0, 2**32-1, "seed")
    number(s["distance_m"], 0, 3000, "distance")
    number(s["speed_mps"], -70, 70, "radial speed")
    hold = number(s.get("hold_s", 0), 0, 30, "initial stationary time")
    number(s["noise_rms"], 0, 30000, "noise")
    for key in ("dl_hw_ns", "ul_hw_ns"):
        number(s[key], 0, 5000, key)
    for role in TX:
        e = s[role]
        required = {"cycles", "start_s", "offset_ns", "ppm"}
        check(isinstance(e, dict) and required <= e.keys() <= (required | FAULTS),
              "unexpected or missing " + role + " settings")
        n = integer(e["cycles"], 1, MAX_CYCLES, role+" cycles")
        integer(e["start_s"], 0, 3600, "local start PPS")
        number(e["offset_ns"], -10000, 10000, "clock offset")
        number(e["ppm"], -.5, .5, "residual ppm")
        for field in FAULTS:
            ids = e.get(field, [])
            check(type(ids) is list, "invalid " + field)
            for i in ids:
                integer(i, 0, n-1, field)
            check(len(set(ids)) == len(ids), "duplicate " + field)
    overlap = min(s[r]["start_s"] + s[r]["cycles"]/50 for r in TX) - max(s[r]["start_s"] for r in TX)
    check(s["distance_m"] + s["speed_mps"] * max(0, overlap-hold) >= 0, "negative distance")


# Zero guards exceed all simulated time shifts. Each burst sees a constant delay
# and phase. The physical clocks continue to drift between successive bursts.
_GRID = np.fft.fftfreq(2 * WINDOW)


def channel(burst, samples, rng, noise):
    iq = rng.normal(0, noise, (WINDOW, 2))
    if burst is not None:
        check(abs(samples) < PRE-PREFIX-16, "delay exceeds simulated time aperture")
        x = np.zeros(len(_GRID), dtype=complex)
        k = PRE - PREFIX + WINDOW//2
        x[k:k+len(burst)] = burst[:, 0] + 1j*burst[:, 1]
        y = np.fft.ifft(np.fft.fft(x) * np.exp(-2j*np.pi*_GRID*samples))
        z = y[WINDOW//2:WINDOW//2+WINDOW] * (.5*np.exp(1j*rng.uniform(-np.pi, np.pi)))
        iq[:, 0] += z.real
        iq[:, 1] += z.imag
    return np.rint(iq).clip(-32768, 32767).astype("<i2")


def simulate(s, role, out, oai=None):
    validate(s)
    check(role in TX, "invalid role")
    peer = "terminal" if role == "base" else "base"
    a, b = s[role], s[peer]
    if oai:
        from oai import load_prs
        prs, source = load_prs(oai)
    else:
        prs, source = waveform("prs"), {"kind": "synthetic-prs40"}
    pilots = {"prs": prs, "srs": waveform("srs")}
    scenario = hashlib.sha256(compact(s).encode()+prs.tobytes()).hexdigest()

    def run_id(r):
        return hashlib.sha256(("sim-v1/"+scenario+"/"+r).encode()).hexdigest()[:32]

    p = plan(s["trial"], role, run_id(role), a["cycles"], simulation_id=scenario,
             simulated_downlink=source)
    key = identity(s["trial"], peer, run_id(peer))
    signal = RX[role]
    pilot = pilots[signal]
    rng = np.random.default_rng([s["seed"], int(role == "terminal")])
    origin = (13 if role == "base" else 29)*RATE
    local_rate = RATE*(1+a["ppm"]*1e-6)
    remote_rate = RATE*(1+b["ppm"]*1e-6)
    hw = s["dl_hw_ns" if signal == "prs" else "ul_hw_ns"] * 1.e-9
    start = max(a["start_s"], b["start_s"])

    def produce(ready, burst, emit):
        ready(dict(origin_tick=origin, rate_hz=RATE, tx_db=0, rx_db=0,
                   serial="simulation-"+role, time_basis="simulated-local-pps",
                   pps_ticks=[origin-2*RATE, origin-RATE, origin]))
        for i in range(a["cycles"]):
            j = (a["start_s"] - b["start_s"])*50 + i
            incoming, samples = None, 0.
            gap = i in a.get("gap", [])
            if 0 <= j < b["cycles"] and j not in b.get("mute", []) and not gap:
                tag = marker(key, j)
                if j in b.get("bad_tag", []):
                    tag[:] = 0
                incoming = make_burst(signal, pilot, tag)
                # Local clock at t = start_s - offset_ns/1e9 reads the chosen origin.
                tx_time = (b["start_s"] - start - b["offset_ns"]*1.e-9
                           + (j*PERIOD + CP[signal])/remote_rate)
                travel = (s["distance_m"]+s["speed_mps"]*max(0, tx_time-s.get("hold_s", 0)))/C
                arrive = tx_time + travel + hw - (a["start_s"]-start) + a["offset_ns"]*1.e-9
                samples = arrive*local_rate - (i*PERIOD+CP[signal])
            iq = channel(incoming, samples, rng, s["noise_rms"])
            tick = origin + i*PERIOD
            ack = i not in a.get("no_ack", []) and i not in a.get("mute", [])
            emit(i, tick+CP[TX[role]], tick+CP[signal]-PRE, iq, ack, gap)

    return record(out, p, pilots[TX[role]], produce)
