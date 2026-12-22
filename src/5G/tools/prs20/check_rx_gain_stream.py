"""Two-second paced RX gain simulation. Never open a radio, a socket or a lab profile.

SSB anchors and paired timestamps are synthetic. Re-estimate PRS from saved sc16
samples, using an ideal amplitude change at each simulated write. This exercises
software bookkeeping, not USB throughput, RF settling or antenna-port power.
"""
import argparse
from bisect import bisect_left
from contextlib import redirect_stdout
import csv
import hashlib
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
from ui import capture_iq, rx_gain_audit

if __package__:
    from . import estimate as e, gain_windows
    from .test_estimate import synthetic
else:
    import estimate as e
    import gain_windows
    from test_estimate import synthetic


FS, N, BLOCK = 30_720_000, 61_440_000, 65_536
TX_ORIGIN = 13*FS
FIRST = TX_ORIGIN + 614_400
DELAY = 254
PLAN = ((600, 25), (1300, 20))
SESSION = "synthetic-rx-gain"


def check(ok, detail):
    if not ok:
        raise ValueError(detail)


def settings():
    job = dict(device_args="synthetic", serial="synthetic", rx_antenna="TX/RX",
               clock_source="external", time_source="external", pps_epoch="paired_pps",
               center_freq_hz=3_604_800_000, sample_rate_hz=FS, master_clock_rate_hz=FS,
               bandwidth_hz=20_000_000, rx_gain_db=20, duration_s=2, block_samples=BLOCK,
               queue_blocks=64, buffer_in_memory=True, ssb_scs_khz=30, ssb_period_ms=20,
               ssb_freq_offset_hz=0, target_pci=0, nr_band=78, prs20_rb=48,
               prs_power_q=184, prs_gain_tx_qdb=280, prs_gain_rx_db=20)
    parser = argparse.ArgumentParser()
    capture_iq.rx_gain_control.add_arguments(parser)
    args = parser.parse_args(["--rx-gain-step", "600:25", "--rx-gain-step", "1300:20"])
    capture_iq.rx_gain_control.configure(job, args)
    return job


def timestamp(tick):
    sec, frac = divmod(tick, FS)
    return sec, frac/FS


class SyntheticRX:
    host = "windows"

    def __init__(self):
        self.changes, self.reads, self.lifecycle = [], [], []
        self.offset = 0
        self.end_of_burst = False
        self.starts = [i*614_400 + 50_480 + DELAY for i in range(100)]
        waveform = synthetic(48, delay=.25)
        self.pulses = {20:waveform, 25:np.rint(waveform*10**(5/20)).astype("<i2")}

    def open(self, job, stop):
        self.lifecycle.append("open")
        epoch = dict(session_id=SESSION, mode="paired_pps", first_tx_tick=str(TX_ORIGIN),
                     max_pair_difference_ticks=0, tx_rate_hz=FS, prs_power_q=184,
                     prs_gain_tx_qdb=280, prs_gain_rx_db=20, synthetic=True)
        return dict(sample_rate_hz=FS, master_clock_rate_hz=FS, center_freq_hz=3_604_800_000,
                    bandwidth_hz=20_000_000, rx_gain_db=20., pps_epoch=epoch,
                    ref_locked=True, lo_locked=True, pps_detected=True, synthetic=True)

    def prepare_buffered(self, count):
        check(count == N, "wrong capture length")
        self.finite_samples = count
        self.iq = np.zeros((N, 2), dtype="<i2")

    def start(self):
        self.lifecycle.append("start")
        self.origin_ns = time.perf_counter_ns()

    def now(self):
        return (time.perf_counter_ns()-self.origin_ns)*FS//1_000_000_000

    def hardware_time(self):
        return timestamp(FIRST+self.now())

    def set_rx_gain_db(self, gain):
        time.sleep(.0004)
        self.changes.append((self.now(), gain))

    def read_rx_gain_db(self):
        time.sleep(.0002)
        gain = self.changes[-1][1]
        self.reads.append((self.now(), gain))
        return float(gain)

    def receive(self, count):
        begin = time.perf_counter_ns()
        a, b = self.offset, self.offset+count
        while (remaining := b-self.now()) > 0:
            time.sleep(remaining/FS)
        # A gain change is gated away from PRS. Fill each burst once, including
        # its tail if it crosses a block boundary. Never reuse a returned block.
        for pos in self.starts[bisect_left(self.starts, a):bisect_left(self.starts, b)]:
            gain = next((db for tick,db in reversed(self.changes) if tick <= pos), 20)
            pulse = self.pulses[gain]
            self.iq[pos:pos+len(pulse)] = pulse
        self.offset = b
        self.end_of_burst = b == N
        self.last_recv = (begin, time.perf_counter_ns(), count)
        return memoryview(self.iq[a:b]).cast("B").toreadonly(), *timestamp(FIRST+a)

    def stop_stream(self):
        self.lifecycle.append("stop")
        self.elapsed_s = (time.perf_counter_ns()-self.origin_ns)/1e9

    def check_paired_lock(self):
        self.lifecycle.append("lock")

    def close(self):
        self.lifecycle.append("close")


def check_capture(folder, radio, meta):
    check(radio.lifecycle == ["open","start","stop","lock","close"] and meta["end_of_burst"]
          and meta["complete"] and meta["reserved_iq_bytes"] == meta["file_bytes"] == N*4,
          "incomplete buffered simulation")
    with (folder/"blocks.csv").open(encoding="utf8", newline="") as blocks, \
            (folder/"rx_timing.csv").open(encoding="utf8", newline="") as timing:
        index, calls = list(csv.DictReader(blocks)), list(csv.DictReader(timing))
    check(len(index) == len(calls) == meta["blocks_written"] == meta["timing_rows"] == 938,
          "incomplete block evidence")
    for i, (row, call) in enumerate(zip(index, calls)):
        start, count = i*BLOCK, min(BLOCK, N-i*BLOCK)
        tick = int(row["time_full_s"])*FS + round(float(row["time_frac_s"])*FS)
        check(int(row["block"]) == i and int(row["file_offset_bytes"]) == 4*start
              and int(call["offset_samples"]) == start and call["accepted"] == call["receive_ok"] == "1"
              and int(row["samples"]) == int(call["returned"]) == int(call["requested"]) == count
              and tick == int(call["timestamp_tick"]) == int(row["hardware_sample"]) == FIRST+start,
              f"incorrect index or timestamp at block {i}")
    ctrl = meta["rx_gain_control"]
    rx_gain_audit.verify(meta, settings()["rx_gain_control"], folder/"rx_gain_events.jsonl")
    trace = [json.loads(s) for s in (folder/"rx_gain_events.jsonl").read_text(encoding="utf8").splitlines()]
    check(ctrl["ok"] and ctrl["initial_db"] == ctrl["final_db"] == 20 and trace == ctrl["events"]
          and ctrl["settle_samples"] == 614_400
          and len(trace) == len(radio.changes) == len(radio.reads) == len(PLAN), "incomplete gain evidence")
    previous = 20
    for (ms,db), change, read, event in zip(PLAN, radio.changes, radio.reads, trace):
        a, b = int(event["before_tick"])-FIRST, int(event["after_tick"])-FIRST
        check(event["status"] == "applied" and event["previous_db"] == previous
              and change[1] == read[1] == event["requested_db"] == event["actual_db"] == db
              and ms*30_720 == event["planned_sample"] <= event["received_at_request"] <= a
              and a <= change[0] <= read[0] <= b and event["start_sample"] == a
              and event["end_sample"] == b+1+614_400
              and 4*30_720 <= event["tx_phase_tick"] == a % 614_400 < 14*30_720
              and event["request_ns"] <= event["set_ns"] <= event["readback_ns"],
              f"incorrect readback or time bracket at {ms} ms")
        previous = db


def check_prs(folder, radio, meta):
    digest = hashlib.sha256(radio.iq).hexdigest()
    del radio.iq
    iq = np.fromfile(folder/"capture.c16", dtype="<i2").reshape(-1, 2)
    check(hashlib.sha256(iq).hexdigest() == digest, "saved IQ differs from buffered data")
    guard = meta["prs_guard"]
    check(guard["samples_checked"] == N and not guard["tripped"]
          and guard["peak"] == max(-int(iq.min()), int(iq.max())) < guard["limit"], "guard mismatch")
    anchors = [dict(sfn=(1022+2*i)%1024, ssb_sample=i*614_400+2_208+DELAY,
                    tx_prs_cp_tick=FIRST+i*614_400+50_480) for i in range(100)]
    report = e.analyze(iq, anchors, 48, FS, FIRST, folder/"prs", tx_fs=FS)
    check(report["valid"] == report["attempted"] == report["planned"] == 100
          and all(c["attempted"] == 100 and not c["valid"] for c in report["controls"].values()),
          "failed PRS replay or negative control")
    windows = gain_windows.summarize(meta, report)
    check([s["gain_db"] for s in windows["segments"]] == [20,25,20]
          and all(s["valid"] > 0 for s in windows["segments"]), "missing gain segment")
    for w in windows["windows"]:
        pos = w["predicted_file_sample"]
        overlap = any(w["ssb_sample"] < ev["end_sample"] and ev["start_sample"] < pos+4_384
                      for ev in meta["rx_gain_control"]["events"])
        check(w["classification"] == ("transition" if overlap else "stable")
              and abs(w["raw_ns"]-(DELAY+.25)*1e9/FS) < .1, "wrong transition or synthetic delay")
        if not overlap:
            check(np.array_equal(iq[pos:pos+4_384], radio.pulses[w["gain_db"]]), "wrong PRS amplitude")
    check(windows["counts"]["transition"] >= 2, "expected exclusions at both steps")
    return digest, windows, report


def run(out=None):
    if out is not None:
        check(not out.as_posix().startswith("//"), "local output only")
        out.mkdir(parents=True, exist_ok=False)
    radio = SyntheticRX()
    with tempfile.TemporaryDirectory(prefix="synthetic-prs20-") as tmp:
        folder = Path(tmp)/"capture"
        job = settings()
        with redirect_stdout(io.StringIO()):
            rc, meta = capture_iq.capture(job, folder, "# Synthetic RX only\n", threading.Event(),
                                          radio_factory=lambda: radio)
        check(rc == 0, meta["error"])
        check(meta == json.loads((folder/"capture.json").read_bytes()), "saved metadata mismatch")
        check_capture(folder, radio, meta)
        digest, windows, report = check_prs(folder, radio, meta)
        summary = dict(synthetic=True, offline=True, session=SESSION, python=sys.version.split()[0],
                       numpy=np.__version__, elapsed_s=radio.elapsed_s, blocks=meta["blocks_written"],
                       samples=N, iq_sha256=digest, guard=meta["prs_guard"], gain=meta["rx_gain_control"],
                       counts=windows["counts"], segments=windows["segments"],
                       prs_valid=report["valid"], wrong_id=report["controls"]["wrong_id"]["valid"],
                       wrong_time=report["controls"]["odd_frame"]["valid"],
                       note="Synthetic SSB anchors and PPS. PRS re-estimated from temporary IQ. "
                            "Software timing only. No RF, USB, network or physical settling measurements.")
        if out is not None:
            for name in ("capture.json", "rx_gain_events.jsonl", "blocks.csv", "rx_timing.csv", "prs/report.json"):
                shutil.copyfile(folder/name, out/Path(name).name)
            for name, data in (("summary.json", summary), ("gain-windows.json", windows)):
                with (out/name).open("x", encoding="utf8") as f:
                    json.dump(data, f, indent=2, allow_nan=False)
                    f.write("\n")
        return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, help="new directory for synthetic diagnostics, excluding IQ")
    print(json.dumps(run(parser.parse_args().out), indent=2, allow_nan=False))
