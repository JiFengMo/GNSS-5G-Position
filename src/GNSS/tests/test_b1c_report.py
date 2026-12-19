"""File-only tests for the B1C replay summary."""
from contextlib import redirect_stdout
import csv
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from b1c_report import report


def event(kind, **data):
    return dict(kind=kind, data=data)


def track(n, start, **extra):
    row = dict(prn=23, generation="0", segment="1", valid=1, state="locked",
               cn0_db_hz=38, absolute_sample=str(start), epoch=str(n), sample_count=40920)
    return event("tracking", **(row | extra))


class TestReport(unittest.TestCase):
    def check(self, events, *, duration=60, first_tick=None, **override):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        samples = str(4092000 * duration)
        summary = dict(sample_rate_hz=4092000, signal_s=duration, complete=True,
                       received_samples=samples, processed_sample=samples,
                       queue_dropped_samples="0", queue_overruns="0",
                       valid_frames="0", valid_fixes="0") | override
        (root / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
        (root / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
        output = io.StringIO()
        with redirect_stdout(output):
            data = report(root, first_tick=first_tick)
        self.assertIn(data["diagnosis"], output.getvalue())
        self.assertEqual(data, json.loads((root / "b1c_report.json").read_text(encoding="utf-8")))
        return root, data

    def test_short_and_contiguous_locks(self):
        root, r = self.check([
            event("acquisition", prn=23, acquired=1, peak_metric=41.1),
            event("acquisition", prn=42, acquired=0, peak_metric=7.5),
            track(0, 0), track(1, 40920, cn0_db_hz=42),
            track(2, 81840, valid=0, cn0_db_hz=1),
            track(3, 122760), track(4, 163681),
            track(5, 204601, segment="2"), track(6, 245521, segment="2", generation="1"),
            event("event", prn=23, event="lost"),
        ], duration=2)
        self.assertEqual(r["searched_prns"], [23, 42])
        self.assertEqual(r["acquired_prns"], [23])
        self.assertEqual(r["locked_prns"], [23])
        c = r["channels"][0]
        self.assertEqual(c["lost"], 1)
        self.assertEqual(c["longest_lock_s"], 0.02)
        self.assertAlmostEqual(c["mean_cn0_db_hz"], 38 + 4 / 6)
        self.assertFalse(r["position_observed"])
        self.assertIn("短窗", r["diagnosis"])
        self.assertIsNone(r["first_fix_s"])
        with self.assertRaises(FileExistsError):
            report(root)

    def test_position_and_incomplete_replays(self):
        events = []
        for p in (23, 27, 28, 37):
            events.extend([event("acquisition", prn=p, acquired=1, peak_metric=14),
                           track(0, 0, prn=p), event("frame", prn=p, valid=1)])
        events += [event("frame", prn=43, valid=0, status="crc2_failed"),
                   event("position", solution=dict(valid=0, status="insufficient_satellites"),
                         exclusions=[dict(reason="tracking_unavailable")])]
        events += [event("position", solution=dict(valid=1, time_s=t, satellites=4),
                         exclusions=[]) for t in (25.3, 59.8)]
        counts = dict(valid_frames="4", valid_fixes="2")
        _, r = self.check(events, **counts)
        self.assertTrue(r["position_observed"])
        self.assertEqual((r["first_fix_s"], r["last_fix_s"]), (25.3, 59.8))
        self.assertEqual(r["exclusions"], {"tracking_unavailable": 1})
        self.assertEqual(r["frame_failures"], {"crc2_failed": 1})
        self.assertEqual(r["position_failures"], {"insufficient_satellites": 1})
        for patch in (dict(queue_overruns="1"), dict(queue_dropped_samples="1"),
                      dict(complete=False), dict(processed_sample="0")):
            _, r = self.check(events, **counts, **patch)
            self.assertFalse(r["position_observed"])
        _, r = self.check(events + [event("gap")], **counts)
        self.assertFalse(r["continuous"])
        self.assertFalse(r["position_observed"])
        _, r = self.check(events[1:], **counts)
        self.assertFalse(r["position_observed"])
        with self.assertRaisesRegex(ValueError, "summary.json"):
            self.check(events, valid_frames="4")

    def test_measurements_preserve_hardware_counter_and_missing_values(self):
        origin = 2**53 + 1
        row = dict(index="0", absolute_sample="123456789", valid=0, time_s=30.17,
                   satellites=3, status="insufficient_satellites")
        root, result = self.check([event("position", solution=row, exclusions=[], observations=[
            dict(prn=23, absolute_sample=row["absolute_sample"], raw_pseudorange_m=21234567.25, used=0)])],
            first_tick=origin)
        self.assertFalse(result["position_observed"])
        for name in ("positions.csv", "observations.csv"):
            with (root / name).open(newline="") as stream:
                record, = csv.DictReader(stream)
            self.assertEqual(record["hardware_tick"], str(origin + 123456789))
            if name == "positions.csv":
                self.assertEqual(record["latitude_deg"], "")
            else:
                self.assertEqual(record["raw_pseudorange_m"], "21234567.25")
                self.assertEqual(record["residual_m"], "")


if __name__ == "__main__":
    unittest.main()
