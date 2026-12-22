#!/usr/bin/env python3
"""Simulate differential SRS arrival time with three receivers and a known symbol window."""

import argparse
from dataclasses import asdict, dataclass
import json
import math
from pathlib import Path
import platform

import numpy as np


@dataclass(frozen=True)
class Profile:
    scs_hz: int = 30_000
    nfft: int = 1024
    cp_samples: int = 72
    symbol: int = 13
    port: int = 1000
    c_srs: int = 14
    b_srs: int = 0
    rb_count: int = 52
    first_bin: int = -312
    comb: int = 2
    comb_offset: int = 0
    cyclic_shift: int = 0
    sequence_id: int = 84

    @property
    def sample_rate_hz(self):
        return self.scs_hz * self.nfft


PROFILE = Profile()
# Single-symbol 24-RB laboratory waveform. The three-receiver simulation
# keeps its original 52-RB profile and its associated sample-to-time scale.
LAB_PROFILE = Profile(nfft=512, cp_samples=36, c_srs=6, rb_count=24, first_bin=-144)
SAMPLE_NS = 1e9 / PROFILE.sample_rate_hz
LIGHT_M_PER_NS = 0.299792458
SEARCH_SAMPLES = (0, 64)
OVERSAMPLE = 32
EARLIEST_FRACTION = 0.30
NOISE_MULTIPLIER = 6.0
CALIBRATION_DELAY_SAMPLES = 8.5
CALIBRATION_SNR_DB = 30
PROPAGATION_SAMPLES = np.array([14.25, 22.7, 19.2])
CLOCK_SAMPLES = np.array([0.5, 2.75, -1.5])
METHODS = ("strongest", "earliest")


def validate_profile(profile):
    # TS 38.211 V17.10.0 Table 6.4.1.4.3-1, B_SRS=0. Keep the FFT/CP
    # choices coupled to the two supported sample rates.
    if (any(not isinstance(v, (int, np.integer)) or isinstance(v, bool) for v in vars(profile).values())
            or (profile.scs_hz, profile.port, profile.b_srs, profile.comb) != (30_000, 1000, 0, 2)
            or (profile.nfft, profile.cp_samples, profile.c_srs, profile.rb_count)
            not in ((1024, 72, 14, 52), (512, 36, 6, 24))
            or not 8 <= profile.symbol <= 13
            or not 0 <= profile.comb_offset < 2 or not 0 <= profile.cyclic_shift < 8
            or not 0 <= profile.sequence_id <= 1023):
        raise ValueError("unsupported single-symbol SRS profile")
    if profile.first_bin < -profile.nfft // 2 or profile.first_bin + 12 * profile.rb_count > profile.nfft // 2:
        raise ValueError("SRS allocation exceeds the IQ band")


def reference(profile=PROFILE):
    """TS 38.211 V17.10.0 §5.2.2.1 and §6.4.1.4.2–3, 24 or 52 RB and comb-2."""
    validate_profile(profile)
    count = profile.rb_count * 12 // profile.comb
    prime = {144: 139, 312: 311}[count]  # Largest prime below the sequence length.
    group = profile.sequence_id % 30
    root = math.floor(prime * (group + 1) / 31 + 0.5)  # v=0, neither hopping.
    index = np.arange(count) % prime
    tones = np.arange(count)
    rotation = 2 * np.pi * profile.cyclic_shift * tones / 8
    sequence = np.exp(1j * (rotation - np.pi * root * index * (index + 1) / prime))
    bins = profile.first_bin + profile.comb_offset + profile.comb * tones
    return bins, sequence


def _check_comb(bins, sequence, profile):
    validate_profile(profile)
    count = profile.rb_count * 12 // profile.comb
    # Keep the signed bin positions supplied by the caller for shifted allocations.
    if (bins.shape != (count,) or not np.issubdtype(bins.dtype, np.signedinteger)
            or bins[0] < -profile.nfft // 2 or bins[-1] >= profile.nfft // 2
            or not np.all(np.diff(bins.astype(np.int64, copy=False)) == profile.comb)
            or sequence.shape != (count,) or not np.all(np.isfinite(sequence))
            or np.any(sequence == 0)):
        raise ValueError("invalid SRS comb or reference sequence for this profile")


def receive(bins, sequence, paths, clock_samples, snr_db, rng, profile=PROFILE):
    """Sample the useful OFDM window after a linear channel whose support fits the CP."""
    _check_comb(bins, sequence, profile)
    spectrum = np.zeros(profile.nfft, dtype=complex)
    response = np.zeros(len(bins), dtype=complex)
    for delay, gain in paths:
        total = delay + clock_samples
        if not 0 <= total < profile.cp_samples:
            raise ValueError("effective path delay must fit the known CP window")
        response += gain * np.exp(-2j * np.pi * bins * total / profile.nfft)
    spectrum[bins % profile.nfft] = sequence * response
    useful = np.fft.ifft(spectrum, norm="ortho")
    if snr_db is not None:
        # per occupied RE, with unit channel gain and a unitary FFT
        sigma = 10 ** (-snr_db / 20) / np.sqrt(2)
        useful += sigma * (rng.standard_normal(profile.nfft) + 1j * rng.standard_normal(profile.nfft))
    return useful


def estimate(useful, bins, sequence, search=SEARCH_SAMPLES, profile=PROFILE):
    """Estimate delay from the de-spread comb. Its delay response repeats every NFFT/K_TC."""
    _check_comb(bins, sequence, profile)
    if np.shape(useful) != (profile.nfft,) or not np.all(np.isfinite(useful)):
        raise ValueError("need one finite SRS useful symbol matching the selected FFT")
    period = profile.nfft // profile.comb
    start, end = search
    if not 0 <= start < end < period:
        raise ValueError("search must stay inside one comb delay period")
    spectrum = np.fft.fft(useful, norm="ortho")
    indices = bins % profile.nfft
    channel = spectrum[indices] / sequence
    unused = np.ones(profile.nfft, dtype=bool)
    unused[indices] = False
    delay_noise = np.sqrt(np.mean(abs(spectrum[unused]) ** 2) / len(indices))
    grid_size = period * OVERSAMPLE
    cir = abs(np.fft.ifft(channel, n=grid_size)) * grid_size / len(indices)
    grid = np.arange(math.ceil(start * OVERSAMPLE), math.floor(end * OVERSAMPLE) + 1)
    if not len(grid):
        raise ValueError("search must contain a delay grid point")
    peaks = grid[(cir[grid] > cir[(grid - 1) % grid_size]) & (cir[grid] >= cir[(grid + 1) % grid_size])]
    peaks = peaks[cir[peaks] > NOISE_MULTIPLIER * delay_noise]
    if not len(peaks):
        return dict.fromkeys(METHODS)
    strong = peaks[np.argmax(cir[peaks])]
    early = peaks[cir[peaks] >= EARLIEST_FRACTION * cir[strong]][0]

    def refine(peak):
        left, center, right = cir[np.array([peak - 1, peak, peak + 1]) % grid_size]
        fraction = 0.5 * (left - right) / (left - 2 * center + right)
        return float(np.clip((peak + fraction) / OVERSAMPLE, start, end))

    return {"strongest": refine(strong), "earliest": refine(early)}


@dataclass(frozen=True)
class Scenario:
    name: str
    snr_db: float | None = None
    clock_bias: bool = False
    echoes: tuple = ()


# Echoes are (relative delay, direct amplitude, echo amplitude, echo phase in radians) per receiver.
SCENARIOS = (
    Scenario("ideal"),
    Scenario("awgn_and_clocks", 18, True),
    Scenario("separated_echo", 18, True, ((10.75, 0.66, 1.0, 0.7), (14.25, 0.48, 1.15, -0.9),
                                          (9.75, 0.58, 1.02, 1.3))),
    Scenario("close_echo", 18, True, ((0.8, 0.66, 1.0, 0.7), (1.1, 0.48, 1.15, -0.9),
                                     (1.35, 0.58, 1.02, 1.3))),
)


def metrics(errors, total):
    error = np.asarray(errors)
    result = {"valid": len(error), "expected": total}
    if len(error):
        result.update(bias_ns=float(np.mean(error)), rmse_ns=float(np.sqrt(np.mean(error ** 2))),
                      p95_abs_ns=float(np.percentile(abs(error), 95)))
    return result


def simulate(trials, seed):
    bins, sequence = reference()
    truth = (PROPAGATION_SAMPLES[1:] - PROPAGATION_SAMPLES[0]) * SAMPLE_NS
    pairs = ("TRP1-TRP0", "TRP2-TRP0")
    output = {"profile": {**asdict(PROFILE), "sample_rate_hz": PROFILE.sample_rate_hz,
                          "tones": len(bins), "srs_rb_span_hz": PROFILE.rb_count * 12 * PROFILE.scs_hz,
                          "hopping": "none"},
              "model": {"seed": seed, "trials": trials, "search_samples": SEARCH_SAMPLES,
                        "interpolation": OVERSAMPLE, "earliest_peak_fraction": EARLIEST_FRACTION,
                        "noise_multiplier": NOISE_MULTIPLIER, "calibration_snr_db": CALIBRATION_SNR_DB,
                        "calibration_delay_samples": CALIBRATION_DELAY_SAMPLES,
                        "sample_ns": SAMPLE_NS, "comb_period_samples": PROFILE.nfft // PROFILE.comb,
                        "propagation_samples": PROPAGATION_SAMPLES.tolist(),
                        "truth_tdoa_ns": dict(zip(pairs, truth.tolist())),
                        "differential_ns_per_meter": 1 / LIGHT_M_PER_NS,
                        "python": platform.python_version(), "numpy": np.__version__},
              "scenarios": {}}
    for case_index, scenario in enumerate(SCENARIOS):
        clocks = CLOCK_SAMPLES if scenario.clock_bias else np.zeros_like(CLOCK_SAMPLES)
        errors = {method: {kind: [[], []] for kind in ("raw", "calibrated")} for method in METHODS}
        calibration_errors = [[], []]
        records = []
        for trial in range(trials):
            rng = np.random.default_rng(np.random.SeedSequence([seed, case_index, trial]))
            calibration = []
            readings = []
            for receiver, (delay, clock) in enumerate(zip(PROPAGATION_SAMPLES, clocks)):
                if scenario.clock_bias:
                    cal = receive(bins, sequence, [(CALIBRATION_DELAY_SAMPLES, 1)], clock, CALIBRATION_SNR_DB, rng)
                    calibration.append(estimate(cal, bins, sequence)["strongest"])
                else:
                    calibration.append(CALIBRATION_DELAY_SAMPLES)
                paths = [(delay, 1)]
                if scenario.echoes:
                    relative, direct, amplitude, phase = scenario.echoes[receiver]
                    paths = [(delay, direct), (delay + relative, amplitude * np.exp(1j * phase))]
                signal = receive(bins, sequence, paths, clock, scenario.snr_db, rng)
                readings.append(estimate(signal, bins, sequence))
            record = {"trial": trial, "arrival_samples": readings, "calibration_samples": calibration,
                      "tdoa_ns": {}}
            for j, pair in enumerate(pairs):
                receiver = j + 1
                cal_delta = None
                if calibration[receiver] is not None and calibration[0] is not None:
                    cal_delta = (calibration[receiver] - calibration[0]) * SAMPLE_NS
                    calibration_errors[j].append(cal_delta - (clocks[receiver] - clocks[0]) * SAMPLE_NS)
                record["tdoa_ns"][pair] = {}
                for method in METHODS:
                    measured, anchor = readings[receiver][method], readings[0][method]
                    raw = (measured - anchor) * SAMPLE_NS if measured is not None and anchor is not None else None
                    corrected = raw - cal_delta if raw is not None and cal_delta is not None else None
                    record["tdoa_ns"][pair][method] = {"raw": raw, "calibrated": corrected}
                    for kind, value in (("raw", raw), ("calibrated", corrected)):
                        if value is not None:
                            errors[method][kind][j].append(value - truth[j])
            records.append(record)
        estimates = {
            method: {
                kind: {"pooled": metrics(values[0] + values[1], trials * len(pairs)),
                       **{pair: metrics(values[j], trials) for j, pair in enumerate(pairs)}}
                for kind, values in by_kind.items()
            }
            for method, by_kind in errors.items()
        }
        output["scenarios"][scenario.name] = {
            "parameters": {**asdict(scenario), "clock_samples": clocks.tolist()},
            "tdoa_error": estimates,
            "calibration_error": {pair: metrics(calibration_errors[j], trials) for j, pair in enumerate(pairs)},
            "trials": records,
        }
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trials", type=int, default=128)
    parser.add_argument("--seed", type=int, default=20261204)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.trials <= 0 or args.seed < 0:
        parser.error("trials must be positive and seed nonnegative")
    report = simulate(args.trials, args.seed)
    with args.out.open("x", encoding="utf-8") as file:
        json.dump(report, file, indent=2, allow_nan=False)
        file.write("\n")
    for name, result in report["scenarios"].items():
        for method, runs in result["tdoa_error"].items():
            print(name, method, {kind: stats["pooled"] for kind, stats in runs.items()})


if __name__ == "__main__":
    main()
