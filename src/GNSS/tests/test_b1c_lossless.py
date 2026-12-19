"""File-only B1C replay. Every output is created under a fresh test directory."""
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest


REPLAY = str(Path(sys.argv[1]).resolve())


def data_period():
    """Synthetic PRN 23 data component, 4 samples/chip, zero IF, ci8."""
    residues = {x * x % 10243 for x in range(1, 5122)}
    iq = bytearray()
    for k in range(6827 - 1, 6827 - 1 + 10230):
        bit = (k % 10243 in residues) ^ ((k + 882) % 10243 in residues)
        chip = -32 if bit else 32
        for i in (-chip, -chip, chip, chip):
            iq.extend((i & 255, 0))
    return bytes(iq)


class LosslessReplay(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.iq = self.root / "input.iq"
        self.iq.write_bytes(bytes(2 * 81840))

    def run_replay(self, name, *args, fmt="ci8", expected=0):
        out = self.root / name
        result = subprocess.run(
            [REPLAY, "--input", str(self.iq), "--input-format", fmt,
             "--output-dir", str(out), "--prns", "23", "--doppler-min", "0",
             "--doppler-max", "0", *args],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, expected, result.stderr)
        report = out / "summary.json"
        if expected:
            self.assertFalse(report.exists())
            return
        summary = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(summary, json.loads(result.stdout))
        return summary

    def test_all_samples_and_same_dsp_events_as_sufficient_queue(self):
        count = 900001
        self.iq.write_bytes((data_period() * 23)[:2 * count])
        args = ("--chunk-samples", "450000", "--sample-rate", "4092000.0037",
                "--dll-bandwidth", "1.5", "--pll-bandwidth", "12", "--early-late", ".08",
                "--period-ms", "250", "--elevation-mask", "8")
        reference = self.run_replay("reference", *args)
        self.assertFalse(reference["lossless"])
        self.assertEqual(int(reference["queue_dropped_samples"]), 0)
        # Each full block exceeds the 0.1 s queue's capacity. Legacy mode drops
        # those blocks even if the consumer is fast enough to keep up.
        limited = self.run_replay("limited", *args, "--queue-seconds", ".1")
        self.assertEqual(int(limited["queue_dropped_samples"]), 900000)
        summary = self.run_replay("full", *args, "--queue-seconds", ".1", "--lossless", "1")
        self.assertTrue(summary["complete"] and summary["lossless"])
        self.assertFalse(summary["paced"])
        self.assertEqual(summary["sample_rate_hz"], 4092000.0037)
        self.assertEqual(summary["dll_bandwidth_hz"], 1.5)
        self.assertEqual(summary["pll_bandwidth_hz"], 12)
        self.assertEqual(summary["early_late_offset_chips"], .08)
        self.assertEqual(summary["period_ms"], 250)
        self.assertEqual(summary["elevation_mask_deg"], 8)
        for field in ("received_samples", "processed_sample"):
            self.assertEqual(int(summary[field]), count)
        for field in ("queue_overruns", "queue_dropped_samples", "queue_peak_samples"):
            self.assertEqual(int(summary[field]), 0)
        timeline = (self.root / "full/timeline.jsonl").read_text(encoding="utf-8").splitlines()
        rows = [json.loads(line) for line in timeline]
        self.assertEqual([int(row["processed_sample"]) for row in rows], [450000, 900000, count])
        self.assertTrue(all(row["received_samples"] == row["processed_sample"] for row in rows))
        events = (self.root / "full/events.jsonl").read_bytes()
        self.assertEqual(events, (self.root / "reference/events.jsonl").read_bytes())
        decoded = [json.loads(line) for line in events.splitlines()]
        self.assertTrue(any(e["kind"] == "tracking" for e in decoded))
        self.assertFalse(any(e["kind"] in ("gap", "position") for e in decoded))

    def test_cf32_limit_and_invalid_tail(self):
        # A corrupt value between acquisition windows must also be rejected.
        self.iq.write_bytes(bytes(8 * 140000) + struct.pack("<ff", 0, float("nan")))
        summary = self.run_replay("prefix", "--lossless", "1", "--seconds", ".02", fmt="cf32")
        self.assertEqual(int(summary["processed_sample"]), 81840)
        self.run_replay("corrupt", "--lossless", "1", fmt="cf32", expected=2)
        self.iq.write_bytes(bytes(8 * 81840 + 1))
        self.run_replay("partial", "--lossless", "1", fmt="cf32", expected=2)

    def test_invalid_settings_rejected_before_output(self):
        for args in [("--lossless", "1", "--paced", "1"), ("--lossless", "0.5"),
                     ("--dll-bandwidth", "0"), ("--pll-bandwidth", "19"),
                     ("--early-late", ".5"), ("--period-ms", "0"),
                     ("--elevation-mask", "90"), ("--early-late", "nan")]:
            with self.subTest(args=args):
                self.run_replay("invalid", *args, expected=2)
                self.assertFalse((self.root / "invalid").exists())

    def test_no_unused_queue_limit_for_18_msps_file(self):
        self.iq.write_bytes(bytes(2 * 360000))
        self.run_replay("queued", "--sample-rate", "18000000", expected=2)
        summary = self.run_replay("direct", "--sample-rate", "18000000", "--lossless", "1")
        self.assertEqual(int(summary["processed_sample"]), 360000)
        self.assertEqual(int(summary["queue_peak_samples"]), 0)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]], verbosity=2)
