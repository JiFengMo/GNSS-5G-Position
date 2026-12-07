#!/usr/bin/env python3
"""Run the synthetic n78 IQ access benchmark and save all trial evidence."""

import argparse
import json
import math
import os
import platform
from pathlib import Path
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version

import numpy as np

from test_replay_rar import rar_capture
from test_replay_sib1 import CFO, FS, TB_N78, save_capture, waveform

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from replay_rar import build_plan, interpret_scan

SAMPLE_RATE = 2 * FS
STAGES = ("continuity", "pss", "sss", "pbch_mib", "type0_plan", "si_pdcch",
          "si_pdsch", "ro", "msg1", "rar_pdcch", "rar_pdsch", "rar")
PERF = re.compile(r"^replay_perf: stage=(\w+) cpu_us=([\d.]+) iterations=(\d+) "
                  r"gf2_attempted=([01]) gf2_recovered=([01])$", re.MULTILINE)


@dataclass(frozen=True)
class Case:
    name: str
    snr_db: float | None = None
    cfo_delta_hz: float = 0
    echo_samples: int = 0
    echo_amplitude: float = 0
    missing_samples: int = 0


CASES = (
    Case("nominal"),
    Case("awgn", snr_db=20),
    Case("cfo", cfo_delta_hz=3800),
    Case("two_path", echo_samples=8, echo_amplitude=0.32),
    Case("combined", snr_db=14, cfo_delta_hz=-8200, echo_samples=10, echo_amplitude=0.32),
    Case("low_snr", snr_db=4),
    Case("sample_gap", missing_samples=3),
)


def impair(raw, case, rng):
    iq = np.frombuffer(raw, dtype="<i2").reshape(-1, 2)
    signal = iq[:, 0] + 1j * iq[:, 1]
    power = np.mean(np.abs(signal[signal != 0]) ** 2)
    if case.echo_samples:
        shift = case.echo_samples
        signal[shift:] += case.echo_amplitude * np.exp(0.8j) * signal[:-shift]
    if case.cfo_delta_hz:
        signal *= np.exp(2j * np.pi * case.cfo_delta_hz / SAMPLE_RATE * np.arange(len(signal)))
    if case.snr_db is not None:
        scale = np.sqrt(power * 10 ** (-case.snr_db / 10) / 2)
        signal += scale * (rng.standard_normal(len(signal)) + 1j * rng.standard_normal(len(signal)))
    if case.missing_samples:
        cut = (len(signal) - case.missing_samples) // 2
        signal = np.concatenate((signal[:cut], signal[cut + case.missing_samples:]))
    quantized = np.rint(np.column_stack((signal.real, signal.imag)))
    clipped = int(np.count_nonzero((quantized < -32768) | (quantized > 32767)))
    return quantized.clip(-32768, 32767).astype("<i2").tobytes(), clipped


def check_chain(directory, original, case, rng, replay, rar_phy, read_samples):
    trial = {"stages": dict.fromkeys(STAGES, "skipped"), "cpu": {}, "wall_ms": {}, "commands": {}}

    def stage(name, ok):
        trial["stages"][name] = "pass" if ok else "fail"
        return ok

    def run(name, command, plan=None):
        start = time.perf_counter()
        completed = subprocess.run([str(arg) for arg in command], input=plan, text=True,
                                   capture_output=True, timeout=120,
                                   env={**os.environ, "NR_REPLAY_PROFILE": "1"})
        trial["wall_ms"][name] = 1000 * (time.perf_counter() - start)
        trial["commands"][name] = {"argv": list(map(str, command)), "returncode": completed.returncode}
        (directory / f"{name}.log").write_text(completed.stdout, encoding="utf-8")
        (directory / f"{name}.stderr.log").write_text(completed.stderr, encoding="utf-8")
        for label, elapsed, iterations, used, recovered in PERF.findall(completed.stdout):
            counts = trial["cpu"].setdefault(label, {"calls": 0, "us": 0.0, "min_sum_iterations": 0,
                                                    "gf2_attempted": 0, "gf2_recovered": 0})
            counts["calls"] += 1
            counts["us"] += float(elapsed)
            counts["min_sum_iterations"] += int(iterations)
            counts["gf2_attempted"] += int(used)
            counts["gf2_recovered"] += int(recovered)
        return completed

    def run_json(name, command, expected_negative=None):
        completed = run(name, command)
        if completed.returncode:
            if completed.returncode != expected_negative:
                trial["error"] = f"{name} execution failed"
            return None
        document = json.loads(completed.stdout)
        (directory / f"{name}.json").write_text(completed.stdout, encoding="utf-8")
        return document

    def tool(script):
        return [sys.executable, TOOLS / script]

    capture, trial["dl_clipped_components"] = impair(original, case, rng)
    iq = save_capture(directory, capture, case.missing_samples, n78=True)
    result = run("replay", [replay, iq, "--sib1", "--read-samples", read_samples])
    log = result.stdout
    if case.missing_samples:
        trial["gap_rejected"] = (result.returncode == 1 and "status=sample_gap" in result.stderr
                                 and "replay_iq: continuity=verified" not in log
                                 and "pss" not in trial["cpu"])
    elif result.returncode not in (0, 2, 3, 4):
        trial["error"] = "SIB1 replay execution failed"
    if not stage("continuity", "replay_iq: continuity=verified complete=yes" in log):
        return trial
    no_pss = "replay_ssb: status=no_pss" in log
    no_sss = "replay_ssb: status=sss_fail" in log
    if not stage("pss", not no_pss and ("pbch" in trial["cpu"] or no_sss)):
        return trial
    if not stage("sss", "pbch" in trial["cpu"]):
        return trial
    if not stage("pbch_mib", bool(re.search(
            r"^replay: PBCH OK pci=84 ssb=0 .* sfn=1023 mib_payload=0x7f608c$", log, re.MULTILINE))):
        return trial
    if not stage("type0_plan", "replay_type0: status=ok" in log):
        return trial
    if not stage("si_pdcch", "replay_pdcch: status=crc_ok frame=0 slot=1" in log):
        return trial
    if not stage("si_pdsch", result.returncode == 0 and f"bytes=60 hex={TB_N78}\n" in log):
        return trial

    ro = run_json("ro", [*tool("decode_sib1_rach.py"), "--log", directory / "replay.log", "--ro"])
    rows = ro["prach_ro"]["occasions"] if ro else []
    if not stage("ro", [(r["sfn"], r["slot"], r["start_symbol"], r["start_crb"],
                          r["rb_count"], r["cb_preamble_last"]) for r in rows]
                 == [(1, 19, symbol, 0, 12, 59) for symbol in (0, 4, 8)]):
        return trial

    msg1 = directory / "msg1.c16"
    common = [directory / "ro.json", msg1, "--point-a-bin=-128"]
    generated = run_json("msg1_generate", [*tool("msg1_iq.py"), "generate", *common,
                                          "--preamble", 7, "--delay-samples", 37, "--cfo-hz", 2350])
    if generated is None:
        stage("msg1", False)
        return trial
    ul, trial["ul_clipped_components"] = impair(msg1.read_bytes(), case, rng)
    msg1.write_bytes(ul)
    detected = run_json("msg1_detect", [*tool("msg1_iq.py"), "detect", *common], expected_negative=2)
    if not stage("msg1", generated["waveform_start_sample"] == 384261 and detected is not None
                 and detected["preamble_index"] == 7 and abs(detected["first_sample"] - 384261) <= 1
                 and abs(detected["estimated_cfo_hz"] - (2350 + case.cfo_delta_hz)) <= 300):
        return trial

    plan, report = build_plan(ro, generated)
    (directory / "rar.plan.txt").write_text(plan, encoding="ascii")
    rar = run("rar_phy", [rar_phy, iq], plan)
    if rar.returncode:
        trial["error"] = "RAR PHY execution failed"
        stage("rar_pdcch", False)
        return trial
    outcome = interpret_scan(rar.stdout, report)
    (directory / "rar.json").write_text(json.dumps(outcome, indent=2), encoding="utf-8")
    if not stage("rar_pdcch", "rar_dci: frame=2 slot=2" in rar.stdout and outcome["ra_rnti"] == 267):
        return trial
    if not stage("rar_pdsch", "rar_tb: frame=2 slot=2" in rar.stdout):
        return trial
    response = outcome.get("rar", {})
    stage("rar", (outcome["status"], response.get("rapid"), response.get("timing_advance"),
                  response.get("ul_grant"), response.get("temporary_c_rnti"))
          == ("matched", 7, 593, 0x04123699, 0x4601))
    return trial


def timings(values):
    ordered = sorted(values)
    return {"n": len(ordered), "median_ms": float(np.median(ordered)),
            "p95_ms": ordered[math.ceil(0.95 * len(ordered)) - 1]}


def summarize(trials):
    stages = {}
    for name in STAGES:
        values = [trial["stages"][name] for trial in trials]
        stages[name] = {"passed": values.count("pass"), "reached": len(values) - values.count("skipped"),
                        "trials": len(values)}
    cpu = {}
    for name in sorted(set().union(*(trial["cpu"] for trial in trials))):
        entries = [trial["cpu"][name] for trial in trials if name in trial["cpu"]]
        cpu[name] = {**timings([entry["us"] / 1000 for entry in entries]),
                     **{key: sum(entry[key] for entry in entries) for key in entries[0] if key != "us"}}
    wall = {name: timings([trial["wall_ms"][name] for trial in trials if name in trial["wall_ms"]])
            for name in sorted(set().union(*(trial["wall_ms"] for trial in trials)))}
    return {"stages": stages, "cpu": cpu, "wall": wall}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", type=Path, required=True)
    parser.add_argument("--rar-phy", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="new directory for JSON, logs and representative IQ")
    parser.add_argument("--trials", type=int, default=8)
    parser.add_argument("--seed", type=int, default=20261204)
    parser.add_argument("--read-samples", type=int, default=4096)
    args = parser.parse_args()
    if min(args.trials, args.read_samples) <= 0 or args.seed < 0:
        parser.error("trials/read-samples must be positive and seed nonnegative")
    try:
        pycrate = version("pycrate")
    except PackageNotFoundError:
        parser.error("the access baseline requires pycrate for decoding SIB1")
    replay, rar_phy = args.replay.resolve(), args.rar_phy.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    original = rar_capture(waveform(n78=True), 2)
    summary = {"seed": args.seed, "read_samples": args.read_samples, "sample_rate_hz": SAMPLE_RATE,
               "environment": {"python": platform.python_version(), "numpy": np.__version__,
                               "pycrate": pycrate, "platform": platform.platform(), "command": sys.argv,
                               "replay_sha256": sha256(replay.read_bytes()).hexdigest(),
                               "rar_phy_sha256": sha256(rar_phy.read_bytes()).hexdigest()},
               "source_fixture_sha256": sha256(original).hexdigest(),
               "nominal_dl_cfo_hz": CFO, "nominal_msg1_cfo_hz": 2350, "cases": {}}
    gates_ok = True
    for case_index, case in enumerate(CASES):
        trials = []
        for index in range(args.trials):
            directory = args.out / case.name / f"{index:02d}"
            directory.mkdir(parents=True)
            rng = np.random.default_rng(np.random.SeedSequence([args.seed, case_index, index]))
            trial = check_chain(directory, original, case, rng, replay, rar_phy, args.read_samples)
            trial["index"] = index
            if index > 0:
                (directory / "capture.c16").unlink()
                (directory / "msg1.c16").unlink(missing_ok=True)
            trials.append(trial)
        result = summarize(trials)
        summary["cases"][case.name] = {"parameters": asdict(case), "summary": result, "trials": trials}
        print(case.name, " ".join(f"{name}={r['passed']}/{r['reached']}" for name, r in result["stages"].items()),
              flush=True)
        if case.name == "nominal":
            gates_ok &= result["stages"]["rar"]["passed"] == args.trials
        if case.missing_samples:
            gates_ok &= all(trial["gap_rejected"] for trial in trials)
        gates_ok &= all("error" not in trial for trial in trials)
        (args.out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return 0 if gates_ok else 1


if __name__ == "__main__":
    sys.exit(main())
