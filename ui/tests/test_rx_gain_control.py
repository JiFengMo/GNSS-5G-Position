"""Deterministic streaming doubles. No discovery, UHD calls, sockets, or real IQ."""
import argparse
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capture_iq as capture
import rx_gain_audit
import rx_gain_control as gain


def until(predicate):
    deadline = time.monotonic() + 3
    while not predicate():
        if time.monotonic() > deadline:
            raise TimeoutError("synthetic receiver timed out waiting for test control")
        time.sleep(.001)


class Radio:
    """An odd first master tick and a large epoch expose sample rounding errors."""
    initial = 20.
    mismatch = False
    fail_set = False
    fail_close = False
    gap = 0
    latency_ticks = 5
    hook = None
    full = 10_000_000_000

    def __init__(self):
        self.count = self.reads = self.clock_reads = 0
        self.calls = []
        self.gain = self.initial

    def open(self, job, stop):
        self.calls.append("open")
        self.stop = stop
        self.rx_thread = threading.current_thread()
        return dict(sample_rate_hz=1_000_000., center_freq_hz=job["center_freq_hz"],
                    master_clock_rate_hz=2_000_000., rx_gain_db=self.initial)

    def start(self):
        self.calls.append("start")

    def receive(self, want):
        if self.hook:
            self.hook(self)
        n = min(want, 5000)
        t = (1 + 2*self.count + self.gap) / 2_000_000
        self.count += n
        return bytes([int(self.gain), 0, 0, 0])*n, self.full, t

    def hardware_time(self):
        self.clock_reads += 1
        offset = self.latency_ticks if self.clock_reads % 2 == 0 else 0
        return self.full, (1 + 2*self.count + offset) / 2_000_000

    def set_rx_gain_db(self, db):
        if self.rx_thread is threading.current_thread() or "stop" in self.calls:
            raise RuntimeError("gain command on wrong thread or after STOP")
        self.calls.append(db)
        if self.fail_set:
            raise RuntimeError("synthetic UHD set failure")
        self.gain = db

    def read_rx_gain_db(self):
        self.reads += 1
        return self.gain + int(self.mismatch)

    def stop_stream(self):
        if any(t.name == "rx-gain" for t in threading.enumerate()):
            raise RuntimeError("STOP raced with gain worker")
        self.calls.append("stop")

    def close(self):
        self.calls.append("close")
        if self.fail_close:
            raise RuntimeError("synthetic close failure")


class CaptureControl(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="rx gain control ")
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test"
        self.job, _, self.source = capture.settings_from_file(capture.ROOT / "config/5G/iq_capture.f")
        self.job.update(sample_rate_hz=1_000_000, master_clock_rate_hz=2_000_000,
                        rx_gain_db=20, duration_s=.1, block_samples=5000, queue_blocks=32)
        self.parser = argparse.ArgumentParser()
        gain.add_arguments(self.parser)
        self.radio = Radio()
        self.plan = "--rx-gain-step 20:25 --rx-gain-step 60:20 --rx-gain-settle-ms 5"

    def run_job(self, options="", buffered=True):
        gain.configure(self.job, self.parser.parse_args(options.split()))
        self.job["buffer_in_memory"] = buffered
        with contextlib.redirect_stdout(io.StringIO()):
            code, m = capture.capture(self.job, self.path, self.source, threading.Event(), lambda: self.radio)
        self.assertEqual(self.radio.calls[-1], "close")
        self.assertEqual(m, self.load("capture.json"))
        if not code and options:
            rx_gain_audit.verify(m, self.job["rx_gain_control"], self.path/"rx_gain_events.jsonl")
        return code, m

    def load(self, name):
        return json.loads((self.path / name).read_text(encoding="utf8"))

    def events(self):
        return [json.loads(s) for s in (self.path / "rx_gain_events.jsonl").read_text(encoding="utf8").splitlines()]

    def test_a_b_a_continuous_stream_and_master_clock(self):
        def hook(r):
            if r.count in (20000, 60000):
                until(lambda: r.clock_reads == (2 if r.count == 20000 else 4))
        self.radio.hook = hook
        code, m = self.run_job(self.plan)
        self.assertEqual(code, 0, m["error"])
        self.assertTrue(m["continuous_prefix"] and m["complete"])
        self.assertEqual(m["actual"]["rx_gain_db"], 20)
        self.assertEqual(m["first_hardware_sample_frac"], .5)
        self.assertEqual(self.radio.calls, ["open", "start", 25, 20, "stop", "close"])
        self.assertEqual(self.radio.reads, 2)
        history = m["rx_gain_control"]
        self.assertTrue(history["ok"])
        self.assertEqual(history["final_db"], 20)
        self.assertEqual(history["events"], self.events())
        for e, offset, db in zip(history["events"], (20000, 60000), (25, 20)):
            self.assertEqual(e["planned_sample"], offset)
            self.assertEqual((e["start_sample"], e["end_sample"]), (offset, offset + 5003))
            self.assertEqual(int(e["before_tick"]), int(m["first_timestamp_tick"]) + 2*offset)
            self.assertEqual(int(e["after_tick"])-int(e["before_tick"]), 5)
            self.assertEqual(e["actual_db"], db)
            self.assertLessEqual(e["request_ns"], e["set_ns"])
            self.assertLessEqual(e["set_ns"], e["readback_ns"])
        iq = (self.path/"capture.c16").read_bytes()[::4]
        self.assertEqual(iq, bytes([20])*20000 + bytes([25])*40000 + bytes([20])*40000)

    def test_live_cli_during_async_recording(self):
        self.radio.latency_ticks = 0  # A rejected request only probes the clock once.
        runs = []
        def send(db):
            p = subprocess.run([sys.executable, "-B", "-X", "utf8", str(capture.ROOT/"ui/rx_gain_cmd.py"),
                                "set", str(self.path), str(db)], capture_output=True, timeout=5)
            runs.append((p.returncode, (p.stdout+p.stderr).decode("utf8")))
        def hook(r):
            if r.count == 10000:
                until(lambda: self.load("rx_gain_status.json")["state"] == "active")
                send(20)
                send(25)
                send(30)  # Still in the previous transition. Must not kill RX.
            elif r.count == 50000:
                send(20)
        self.radio.hook = hook
        code, m = self.run_job("--rx-gain-live", buffered=False)
        self.assertEqual(code, 0, m["error"])
        self.assertEqual([i for i, _ in runs], [0, 0, 1, 0], runs)
        self.assertIn("稳定期", runs[2][1])
        self.assertEqual(self.load("rx_gain_status.json")["state"], "stopped")
        self.assertEqual([e["actual_db"] for e in self.events()], [25, 20])
        self.assertEqual(self.radio.calls, ["open", "start", 25, 20, "stop", "close"])
        send(30)
        self.assertEqual(runs[-1][0], 1)

    def test_fixed_never_polls_or_creates_control_files(self):
        code, m = self.run_job()
        self.assertEqual(code, 0)
        self.assertNotIn("rx_gain_control", m)
        self.assertEqual(list(self.path.glob("rx_gain*")), [])
        self.assertEqual(self.radio.clock_reads, 0)

    def test_invalid_configuration_before_open(self):
        bad = ["--rx-gain-step " + s for s in ("0:21", "10:77", "10:1.5", "23:20",
                                               "80:23", "25:1 --rx-gain-step 30:2",
                                               "25:1 --rx-gain-step 20:2")]
        bad.extend(["--rx-gain-live --rx-gain-step 10:30", "--rx-gain-settle-ms 5",
                    "--rx-gain-live --rx-gain-settle-ms -1"])
        with contextlib.redirect_stderr(io.StringIO()):
            for opts in bad:
                with self.subTest(opts=opts), self.assertRaises((SystemExit, ValueError)):
                    gain.configure(dict(self.job), self.parser.parse_args(opts.split()))
        gain.configure(self.job, self.parser.parse_args(self.plan.split()))
        for updates in [dict(rx_gain_db=20.5), dict(timing_only=True), dict(pps_epoch="paired_pps"),
                        dict(prs_power_q=184), dict(rx_gain_control=dict(mode="steps", steps=[], settle_ms=5))]:
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                capture.capture(dict(self.job, **updates), self.path, "", threading.Event(), lambda: self.radio)
        self.assertFalse(self.path.exists())
        self.assertFalse(self.radio.calls)

    def test_initial_mismatch_cannot_start(self):
        self.radio.initial = 24
        code, m = self.run_job(self.plan)
        self.assertEqual(code, 1)
        self.assertIn("初始", m["error"])
        self.assertEqual(self.radio.calls, ["open", "close"])

    def failed_step(self):
        def hook(r):
            if r.count == 20000:
                until(lambda: not any(t.name == "rx-gain" for t in threading.enumerate()))
        self.radio.hook = hook
        code, m = self.run_job(self.plan)
        self.assertEqual(code, 1)
        self.assertTrue(m["continuous_prefix"])
        self.assertFalse(m["rx_gain_control"]["ok"] or m["complete"])
        self.assertEqual(self.events()[0]["status"], "failed")
        self.assertEqual(self.radio.calls, ["open", "start", 25, "stop", "close"])
        return m

    def test_wrong_readback_fails_and_preserves_real_value(self):
        self.radio.mismatch = True
        m = self.failed_step()
        self.assertEqual(m["rx_gain_control"]["final_db"], 26)
        self.assertIn("不匹配", m["error"])

    def test_write_error_leaves_gain_unknown(self):
        self.radio.fail_set = True
        m = self.failed_step()
        self.assertIsNone(m["rx_gain_control"]["final_db"])
        self.assertIn("synthetic UHD set failure", m["error"])

    def test_slow_transaction_cannot_catch_up_with_next_step(self):
        self.radio.latency_ticks = 90000
        m = self.failed_step()
        self.assertIn("下一档", m["error"])

    def test_recv_continues_while_gain_write_is_blocked(self):
        entered, release = threading.Event(), threading.Event()
        write = self.radio.set_rx_gain_db
        def slow_write(db):
            entered.set()
            if not release.wait(2):
                raise TimeoutError("RX stopped while gain write blocked")
            write(db)
        def hook(r):
            if r.count == 20000:
                until(entered.is_set)
            if r.count == 35000:
                release.set()
                until(lambda: r.clock_reads == 2)
        self.radio.set_rx_gain_db = slow_write
        self.radio.hook = hook
        code, m = self.run_job("--rx-gain-step 20:25 --rx-gain-settle-ms 5")
        self.assertEqual(code, 0, m["error"])
        change, = self.events()
        self.assertEqual((change["start_sample"], change["end_sample"]), (20000, 40003))
        self.assertEqual(m["samples_written"], 100000)

    def test_stop_during_device_clock_probe_prevents_write(self):
        probed = threading.Event()
        clock = self.radio.hardware_time
        def interrupted_probe():
            self.radio.stop.set()
            probed.set()
            return clock()
        self.radio.hardware_time = interrupted_probe
        self.radio.hook = lambda r: until(probed.is_set) if r.count == 20000 else None
        code, m = self.run_job(self.plan)
        self.assertEqual(code, 130)
        self.assertFalse(m["complete"])
        self.assertEqual(self.radio.calls, ["open", "start", "stop", "close"])

    def test_unreachable_step_does_not_count_as_success(self):
        self.job.update(block_samples=100000)
        self.radio.receive = lambda n: (bytes(n*4), 0, 0.)
        code, m = self.run_job(self.plan)
        self.assertEqual(code, 1)
        self.assertFalse(m["complete"])
        self.assertEqual(m["samples_written"], 100000)
        self.assertEqual(self.events(), [])
        self.assertEqual(self.radio.calls, ["open", "start", "stop", "close"])

    def test_gap_before_due_step(self):
        self.radio.hook = lambda r: setattr(r, "gap", 2 if r.count == 15000 else 0)
        code, m = self.run_job(self.plan)
        self.assertEqual(code, 1)
        self.assertEqual(m["samples_written"], 15000)
        self.assertIn("间断", m["error"])
        self.assertEqual(self.events(), [])

    def test_stop_before_due_step(self):
        self.radio.hook = lambda r: r.stop.set() if r.count == 15000 else None
        code, m = self.run_job(self.plan)
        self.assertEqual(code, 130)
        self.assertFalse(m["rx_gain_control"]["ok"])
        self.assertEqual(self.events(), [])

    def test_release_error_is_visible_in_live_status(self):
        self.radio.fail_close = True
        code, m = self.run_job("--rx-gain-live")
        self.assertEqual(code, 1)
        self.assertFalse(m["rx_gain_control"]["ok"])
        self.assertEqual(self.load("rx_gain_status.json")["state"], "failed")


if __name__ == "__main__":
    unittest.main()
