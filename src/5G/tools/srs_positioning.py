#!/usr/bin/env python3
"""Generate and replay continuous, synchronized-file SRS IQ for 2D UL-TDOA."""

import argparse
from dataclasses import asdict, dataclass
from itertools import product
import json
import math
from pathlib import Path
import platform
import sys
import tempfile

import numpy as np

from srs_toa_sim import (CALIBRATION_DELAY_SAMPLES, CALIBRATION_SNR_DB, LIGHT_M_PER_NS, METHODS,
                         PROFILE, SAMPLE_NS, SEARCH_SAMPLES, Profile, estimate, metrics, reference)


FS = PROFILE.sample_rate_hz
SLOT_SAMPLES = FS // 2000
IQ_SCALE = 8192
IQ_FORMAT = "c16_le"
ALLOWED_PERIODS = (1, 2, 4, 5, 8, 10, 16, 20, 32, 40, 64, 80, 160, 320, 640, 1280, 2560)
ANCHORS_M = ((0.0, 0.0), (120.0, 0.0), (120.0, 90.0), (0.0, 90.0))
UE_M = (47.0, 31.0)
BIAS_SAMPLES = (0.5, 2.75, -1.5, 1.25)
ECHO_DELAY_FACTORS = (0.8, 1.1, 1.35, 0.9)
ECHO_PHASES_RAD = (0.7, -0.9, 1.3, 2.0)
RX_DRIFT_NS_S = {"ideal": (0, 0, 0, 0), "single_path": (0, 0, 0, 0),
                 "drift_slow": (0, 20, -10, 30), "drift_fast": (0, 80, -45, 115),
                 "drift_fast_alt": (0, 85, 115, 45),
                 "two_path": (0, 0, 0, 0)}


@dataclass(frozen=True)
class Schedule:
    period_slots: int = 10
    offset_slots: int = 3
    epochs: int = 33
    calibration_slot: int = 0

    def slots(self):
        if (self.period_slots not in ALLOWED_PERIODS or not 0 <= self.offset_slots < self.period_slots
                or self.calibration_slot < 0 or self.epochs < 1):
            raise ValueError("invalid SRS periodicity, offset, calibration slot or epoch count")
        first = self.calibration_slot + 1
        first += (self.offset_slots - first) % self.period_slots
        return range(first, first + self.epochs * self.period_slots, self.period_slots)


def save_json(path, data):
    with path.open("x", encoding="utf-8") as output:
        json.dump(data, output, indent=2, allow_nan=False)
        output.write("\n")


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def fft_offset(profile):
    # In the supported 30 kHz profile, only symbol zero has the longer CP.
    return (profile.symbol + 1) * profile.cp_samples + profile.symbol * profile.nfft + profile.nfft // 64


def _multitrp_reference(profile):
    # The recording grid, slot stride and clock calibration all use 30.72 MS/s.
    if profile.nfft != PROFILE.nfft:
        raise ValueError("multi-TRP SRS requires the 1024-point FFT profile")
    return reference(profile)


def synthesize_burst(bins, sequence, paths):
    """Render a delayed, CP-extended symbol and its tail on the recording grid."""
    burst = np.zeros(PROFILE.cp_samples + PROFILE.nfft + PROFILE.cp_samples, dtype=complex)
    for delay, gain in paths:
        if not 0 <= delay <= min(SEARCH_SAMPLES[1], PROFILE.cp_samples - 1):
            raise ValueError("simulated path delay exceeds the CP or replay search window")
        whole = math.floor(delay)
        spectrum = np.zeros(PROFILE.nfft, dtype=complex)
        spectrum[bins % PROFILE.nfft] = gain * sequence * np.exp(
            -2j * np.pi * bins * (delay - whole) / PROFILE.nfft)
        wave = np.fft.ifft(spectrum, norm="ortho")
        block = np.r_[wave[-PROFILE.cp_samples:], wave]
        burst[whole:whole + len(block)] += block
    return burst


def write_iq(path, sample_count, bursts, snr_db, rng):
    clipped = 0
    sigma = 0 if snr_db is None else 10 ** (-snr_db / 20) / np.sqrt(2)
    with path.open("xb") as output:
        for start in range(0, sample_count, 262144):
            length = min(262144, sample_count - start)
            noise = rng.standard_normal((length, 2))
            iq = sigma * noise
            for begin, burst, calibration in bursts:
                lo, hi = max(begin, start), min(begin + len(burst), start + length)
                if lo >= hi:
                    continue
                segment = iq[lo - start:hi - start]
                if calibration and snr_db is not None:
                    segment[:] = 10 ** (-CALIBRATION_SNR_DB / 20) / np.sqrt(2) * noise[lo - start:hi - start]
                signal = burst[lo - begin:hi - begin]
                segment[:, 0] += signal.real
                segment[:, 1] += signal.imag
            iq = np.rint(iq * IQ_SCALE)
            clipped += int(np.count_nonzero((iq < -32768) | (iq > 32767)))
            output.write(iq.clip(-32768, 32767).astype("<i2").tobytes())
    return clipped


def generate(directory, mode, schedule, seed, gap_samples=1.0, echo_amplitude=1.5, *, profile=PROFILE):
    slots = schedule.slots()
    if seed < 0 or not math.isfinite(gap_samples) or gap_samples <= 0 or not 0 <= echo_amplitude <= 2:
        raise ValueError("invalid seed, echo spacing or echo/direct amplitude ratio")
    bins, seq = _multitrp_reference(profile)
    directory.mkdir(parents=True, exist_ok=False)
    burst_offset = fft_offset(profile) - profile.cp_samples
    ranges = np.linalg.norm(np.asarray(ANCHORS_M) - UE_M, axis=1)
    propagation = ranges / (LIGHT_M_PER_NS * SAMPLE_NS)
    drift = RX_DRIFT_NS_S[mode]
    snr = None if mode == "ideal" else 18
    biases = (0, 0, 0, 0) if mode == "ideal" else BIAS_SAMPLES
    sample_count = (slots[-1] + 2) * SLOT_SAMPLES
    trps = []
    clipped = {}
    for index, (position, bias, rate, direct) in enumerate(zip(ANCHORS_M, biases, drift, propagation)):
        ident = f"trp{index}"
        filename = ident + ".c16"
        trps.append({"id": ident, "xy_m": position, "iq": filename})
        cal = synthesize_burst(bins, seq, [(CALIBRATION_DELAY_SAMPLES + bias, 1)])
        bursts = [(schedule.calibration_slot * SLOT_SAMPLES + burst_offset, cal, True)]
        for slot in slots:
            age_s = (slot - schedule.calibration_slot) * SLOT_SAMPLES / FS
            delay = 8.0 + direct + bias + rate * age_s / SAMPLE_NS
            paths = [(delay, 1)]
            if mode == "two_path":
                paths.append((delay + gap_samples * ECHO_DELAY_FACTORS[index],
                              echo_amplitude * np.exp(1j * ECHO_PHASES_RAD[index])))
            start = slot * SLOT_SAMPLES + burst_offset
            bursts.append((start, synthesize_burst(bins, seq, paths), False))
        rng = np.random.default_rng(np.random.SeedSequence([seed, index]))
        clipped[ident] = write_iq(directory / filename, sample_count, bursts, snr, rng)
    metadata = {"format": IQ_FORMAT, "sample_rate_hz": FS, "sample_count": sample_count, "profile": asdict(profile),
                "schedule": asdict(schedule), "trps": trps}
    truth = {"scenario": mode, "seed": seed, "ue_xy_m": UE_M, "snr_per_re_db": snr,
             "initial_bias_samples": biases, "clock_drift_ns_s": drift, "calibration_snr_db": CALIBRATION_SNR_DB,
             "calibration_common_delay_samples": CALIBRATION_DELAY_SAMPLES, "common_delay_samples": 8.0,
             "echo_nominal_gap_samples": gap_samples if mode == "two_path" else None,
             "echo_gap_factors": ECHO_DELAY_FACTORS if mode == "two_path" else None,
             "echo_amplitude_ratio": echo_amplitude if mode == "two_path" else None,
             "echo_phases_rad": ECHO_PHASES_RAD if mode == "two_path" else None,
             "tdoa_ns": ((ranges[1:] - ranges[0]) / LIGHT_M_PER_NS).tolist(),
             "clipped_iq_components": clipped, "python": platform.python_version(), "numpy": np.__version__}
    save_json(directory / "truth.json", truth)
    save_json(directory / "recording.json", metadata)
    return truth


class TdoaSolver:
    """Bounded 2D range-difference fit with equal, independent TOA noise per TRP."""

    def __init__(self, anchors):
        self.anchors = np.asarray(anchors, dtype=float)
        if (self.anchors.ndim != 2 or self.anchors.shape[1] != 2 or len(self.anchors) < 4
                or not np.all(np.isfinite(self.anchors)) or len(np.unique(self.anchors, axis=0)) != len(self.anchors)
                or np.linalg.matrix_rank(self.anchors - self.anchors.mean(axis=0)) < 2):
            raise ValueError("need at least four distinct, non-collinear 2D TRPs")
        self.low = self.anchors.min(axis=0)
        self.high = self.anchors.max(axis=0)
        count = len(self.anchors) - 1
        # Every difference subtracts the same reference TOA, so errors are correlated.
        self.whiten = np.linalg.solve(np.linalg.cholesky(np.eye(count) + np.ones((count, count))), np.eye(count))
        self.starts = self.low + np.asarray(list(product(np.linspace(0.1, 0.9, 5), repeat=2))) * (self.high - self.low)

    def residual(self, xy, target):
        ranges = np.linalg.norm(xy - self.anchors, axis=1)
        return ranges[1:] - ranges[0] - target

    def objective(self, xy, target):
        residual = self.whiten @ self.residual(xy, target)
        return float(residual @ residual)

    def solve(self, tdoa_ns):
        target = np.asarray(tdoa_ns) * LIGHT_M_PER_NS
        xy = min(self.starts, key=lambda p: self.objective(p, target)).copy()
        for _ in range(40):
            offsets = xy - self.anchors
            ranges = np.linalg.norm(offsets, axis=1)
            unit = offsets / np.maximum(ranges, 1e-9)[:, None]
            jacobian = self.whiten @ (unit[1:] - unit[0])
            error = self.whiten @ (ranges[1:] - ranges[0] - target)
            step, _, rank, _ = np.linalg.lstsq(jacobian, -error, rcond=None)
            if rank != 2:
                return None
            loss = float(error @ error)
            for shrink in range(12):
                candidate = np.clip(xy + step * 0.5 ** shrink, self.low, self.high)
                if self.objective(candidate, target) < loss:
                    break
            else:
                break
            change = np.linalg.norm(candidate - xy)
            xy = candidate
            if change < 1e-7:
                break
        residual = self.residual(xy, target)
        return {"xy_m": xy.tolist(), "residual_rms_m": float(np.sqrt(np.mean(residual ** 2)))}


def replay(directory, rrc_config=None):
    metadata = load_json(directory / "recording.json")
    if metadata["format"] != IQ_FORMAT or metadata["sample_rate_hz"] != FS:
        raise ValueError("recording does not use the supported SRS sample rate and C16 format")
    recorded = metadata["schedule"]
    if rrc_config is None:
        schedule = Schedule(**recorded)
        profile = Profile(**metadata["profile"])
    else:
        config = rrc_config["srs"]
        schedule = Schedule(config["period_slots"], config["offset_slots"], recorded["epochs"],
                            recorded["calibration_slot"])
        if metadata["profile"] != config["profile"] or asdict(schedule) != recorded:
            raise ValueError("RRC SRS resource disagrees with the recording configuration")
        profile = Profile(**config["profile"])
    bins, seq = _multitrp_reference(profile)
    useful_offset = fft_offset(profile)
    slots = schedule.slots()
    count = metadata["sample_count"]
    if count < slots[-1] * SLOT_SAMPLES + useful_offset + profile.nfft:
        raise ValueError("the declared recording ends before the last SRS symbol")
    trps = metadata["trps"]
    ids = [trp["id"] for trp in trps]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate TRP IDs")
    solver = TdoaSolver([trp["xy_m"] for trp in trps])
    files = []
    for trp in trps:
        path = directory / trp["iq"]
        if path.stat().st_size != 4 * count:
            raise ValueError(f"{trp['id']} IQ length disagrees with the common sample count")
        files.append(np.memmap(path, mode="r", dtype="<i2", shape=(count, 2)))
    def read(slot):
        start = slot * SLOT_SAMPLES + useful_offset
        found = []
        for file in files:
            useful = file[start:start + profile.nfft]
            found.append(estimate(useful[:, 0] + 1j * useful[:, 1], bins, seq, profile=profile))
        return found

    cal = [trp["strongest"] for trp in read(schedule.calibration_slot)]
    if any(value is None for value in cal):
        raise ValueError("initial common-reference calibration failed")
    bias = (np.asarray(cal)[1:] - cal[0]) * SAMPLE_NS
    records = []
    for slot in slots:
        observation = read(slot)
        methods = {}
        for method in METHODS:
            arrivals = [trp[method] for trp in observation]
            missing = [ident for ident, value in zip(ids, arrivals) if value is None]
            if missing:
                methods[method] = {"status": "missing_srs", "missing_trps": missing, "arrival_samples": arrivals}
                continue
            tdoa = (np.asarray(arrivals)[1:] - arrivals[0]) * SAMPLE_NS - bias
            fit = solver.solve(tdoa)
            methods[method] = {"status": "positioned" if fit else "geometry_failure", "arrival_samples": arrivals,
                               "tdoa_ns": tdoa.tolist(), "position": fit}
        records.append({"slot": slot, "fft_start_sample": slot * SLOT_SAMPLES + useful_offset,
                        "calibration_age_ms": (slot - schedule.calibration_slot) * 0.5, "methods": methods})
    result = {"trp_ids": ids, "pairs": [f"{ident}-{ids[0]}" for ident in ids[1:]], "schedule": asdict(schedule),
              "calibration": {"slot": schedule.calibration_slot, "arrival_samples": cal, "tdoa_ns": bias.tolist()},
              "epochs": records}
    if rrc_config is not None:
        result["rrc_srs"] = config
    return result


def score(report, truth):
    pairs = report["pairs"]
    total = len(report["epochs"])
    path_budget_ns = 1 / LIGHT_M_PER_NS
    result = {}
    for method in METHODS:
        by_pair = [[] for _ in pairs]
        positions = []
        residuals = []
        first_tdoa_over = first_position_over = None
        epochs = []
        for epoch in report["epochs"]:
            measurement = epoch["methods"][method]
            age = epoch["calibration_age_ms"]
            values = {"calibration_age_ms": age, "status": measurement["status"]}
            if "tdoa_ns" in measurement:
                error = np.asarray(measurement["tdoa_ns"]) - truth["tdoa_ns"]
                for bucket, value in zip(by_pair, error):
                    bucket.append(float(value))
                worst = float(np.max(np.abs(error)))
                values.update(tdoa_error_ns=error.tolist(), max_abs_tdoa_error_ns=worst)
                if first_tdoa_over is None and worst > path_budget_ns:
                    first_tdoa_over = age
            if measurement.get("position"):
                position_error = float(np.linalg.norm(np.asarray(measurement["position"]["xy_m"]) - truth["ue_xy_m"]))
                positions.append(position_error)
                residuals.append(measurement["position"]["residual_rms_m"])
                values["position_error_m"] = position_error
                if first_position_over is None and position_error > 1:
                    first_position_over = age
            epochs.append(values)
        position = {"valid": len(positions), "expected": total}
        if positions:
            position.update(rmse_m=float(np.sqrt(np.mean(np.square(positions)))),
                            p95_m=float(np.percentile(positions, 95)), max_m=max(positions),
                            p95_fit_residual_m=float(np.percentile(residuals, 95)))
        result[method] = {"tdoa": {"pooled": metrics([x for bucket in by_pair for x in bucket], total * len(pairs)),
                                   "pairs": {pair: metrics(bucket, total) for pair, bucket in zip(pairs, by_pair)}},
                          "position": position, "first_path_budget_exceed_ms": first_tdoa_over,
                          "first_position_budget_exceed_ms": first_position_over, "epochs": epochs}
    return result


def benchmark(out, epochs, sweep_epochs, seed):
    out.mkdir(parents=True, exist_ok=False)
    report = {"seed": seed, "sample_rate_hz": FS, "trp_xy_m": ANCHORS_M, "ue_xy_m": UE_M,
              "path_difference_budget_m": 1, "position_budget_m": 1, "baseline": {}, "two_path_sweep": []}

    def run(directory, mode, count, gap, amplitude):
        truth = generate(directory, mode, Schedule(epochs=count), seed, gap, amplitude)
        measured = replay(directory)
        if directory.parent == out:
            save_json(directory / "replay.json", measured)
        return {"truth": truth, "result": score(measured, truth)}

    def trial(name, mode, count, gap=1.0, amplitude=1.5):
        if name in ("drift_fast", "echo_1_1.5"):
            return run(out / name, mode, count, gap, amplitude)
        with tempfile.TemporaryDirectory(prefix="srs-position-") as temp:
            return run(Path(temp) / name, mode, count, gap, amplitude)

    # Retain the complete fast-drift and near-echo captures for independent replay.
    for mode in ("ideal", "single_path", "drift_slow", "drift_fast", "drift_fast_alt"):
        report["baseline"][mode] = trial(mode, mode, epochs)
    for gap, amplitude in product((0.5, 1.0, 2.0, 4.0, 8.0), (0.5, 1.0, 1.5)):
        name = f"echo_{gap:g}_{amplitude:g}"
        report["two_path_sweep"].append(trial(name, "two_path", sweep_epochs, gap, amplitude))
    save_json(out / "summary.json", report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    gen = commands.add_parser("generate")
    gen.add_argument("out", type=Path)
    gen.add_argument("--mode", choices=RX_DRIFT_NS_S, default="single_path")
    gen.add_argument("--period-slots", type=int, choices=ALLOWED_PERIODS)
    gen.add_argument("--offset-slots", type=int)
    gen.add_argument("--rrc-config", type=Path, help="use SRS configuration decoded by rrc_srs.py")
    gen.add_argument("--epochs", type=int, default=33)
    gen.add_argument("--seed", type=int, default=20261209)
    gen.add_argument("--echo-gap-samples", type=float, default=1.0)
    gen.add_argument("--echo-amplitude", type=float, default=1.5)
    rx = commands.add_parser("replay")
    rx.add_argument("recording", type=Path)
    rx.add_argument("--out", type=Path, required=True)
    rx.add_argument("--rrc-config", type=Path, help="use SRS configuration decoded by rrc_srs.py")
    bench = commands.add_parser("benchmark")
    bench.add_argument("out", type=Path)
    bench.add_argument("--epochs", type=int, default=33)
    bench.add_argument("--sweep-epochs", type=int, default=12)
    bench.add_argument("--seed", type=int, default=20261209)
    args = parser.parse_args()
    try:
        if args.command == "generate":
            if args.rrc_config is not None:
                if args.period_slots is not None or args.offset_slots is not None:
                    raise ValueError("RRC supplies the SRS period and offset")
                config = load_json(args.rrc_config)["srs"]
                schedule = Schedule(config["period_slots"], config["offset_slots"], args.epochs)
                profile = Profile(**config["profile"])
            else:
                schedule = Schedule(10 if args.period_slots is None else args.period_slots,
                                    3 if args.offset_slots is None else args.offset_slots, args.epochs)
                profile = PROFILE
            generate(args.out, args.mode, schedule, args.seed, args.echo_gap_samples, args.echo_amplitude,
                     profile=profile)
        elif args.command == "replay":
            save_json(args.out, replay(args.recording, load_json(args.rrc_config) if args.rrc_config else None))
        else:
            if min(args.epochs, args.sweep_epochs) < 1 or args.seed < 0:
                raise ValueError("epochs must be positive and seed nonnegative")
            benchmark(args.out, args.epochs, args.sweep_epochs, args.seed)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(f"SRS positioning: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
