"""Synthetic log-only checks for the finite RX summary."""
import json
from pathlib import Path
import tempfile
import unittest

from rx_timing import summarize


class Timing(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.folder = Path(td.name)
        self.m = dict(requested=dict(block_samples=61440), actual=dict(sample_rate_hz=30_720_000),
                      timestamp_rate_hz=30_720_000, ticks_per_sample=1, first_timestamp_tick="12",
                      samples_received=204800, target_samples=204800, finite_samples=204800,
                      status="measured", benchmark_passed=True, end_of_burst=True,
                      timing_rows=4, error=None)
        names = ("rx_metadata_free", "rx_streamer_free", "usrp_free")
        self.log = [f"UHD_RELEASE {n} {s} t_ns={i*2000000+j*1000000}\n"
                    for i,n in enumerate(names) for j,s in enumerate(("begin", "ok"))]
        self.trace = [
            "offset_samples,requested,returned,between_uhd_ns,uhd_ns,after_uhd_ns,receive_ok,timestamp_tick,accepted",
            "0,61440,61440,,202000000,20000,1,12,1",
            "61440,61440,61440,100000,2000000,10000,1,61452,1",
            "122880,61440,61440,50000,1800000,20000,1,122892,1",
            "184320,20480,20480,30000,680000,10000,1,184332,1"]

    def summary(self, name="timing.json"):
        (self.folder/name).write_text(json.dumps(self.m), encoding="utf8")
        (self.folder/"capture.log").write_text("".join(self.log), encoding="utf8")
        (self.folder/"rx_timing.csv").write_text("\n".join(self.trace), encoding="utf8")
        return summarize(self.folder)

    def test_steady_interval(self):
        r = self.summary()
        self.assertTrue(r["timing_ok"] and r["ticks_contiguous"])
        self.assertEqual(r["usrp_free_ms"], 1)
        self.assertEqual(r["first_call"]["uhd_ms"], 202)
        self.assertEqual(r["steady_calls"], 2)
        self.assertEqual(r["tail"][0]["returned"], 20480)
        self.assertEqual(r["gap_us"], dict(p50=75, p99=99.5, max=100))
        self.assertEqual(r["uhd_ms"]["max"], 2)
        self.assertAlmostEqual(r["drift_ms"]["max"], .1)
        self.assertAlmostEqual(r["drift_ms"]["last"], -.05)

    def test_capture_overflow(self):
        self.m.update(status="failed", complete=False, end_of_burst=None, error="RX_METADATA code=8",
                      samples_received=123080)
        self.trace[-2:] = ["122880,61440,200,50000,12000000,20000,1,122892,1",
                           "123080,61440,0,30000,6000,10000,0,,0"]
        r = self.summary("capture.json")
        self.assertTrue(r["ticks_contiguous"] and r["release_ok"])
        self.assertFalse(r["timing_ok"])
        self.assertEqual(r["steady_calls"], 1)
        self.assertEqual(r["uhd_ms"]["max"], 2)
        self.assertEqual([t["uhd_ms"] for t in r["tail"]], [12, .006])
        self.assertEqual(r["error"], "RX_METADATA code=8")

    def test_tick_gap_and_missing_rows(self):
        self.trace[2] = self.trace[2].replace("61452", "61453")
        self.assertFalse(self.summary()["ticks_contiguous"])
        self.trace.pop(2)
        self.assertFalse(self.summary()["timing_ok"])

    def test_release_and_eob(self):
        self.m["end_of_burst"] = False
        self.assertFalse(self.summary()["timing_ok"])
        self.m["end_of_burst"] = True
        self.log.pop()
        r = self.summary()
        self.assertFalse(r["timing_ok"] or r["release_ok"])
        self.assertIsNone(r["usrp_free_ms"])

    def test_no_calls(self):
        self.m.update(status="failed", samples_received=0, timing_rows=0, actual=None,
                      first_timestamp_tick=None, error="early failure")
        self.trace.clear()
        r = self.summary()
        self.assertFalse(r["timing_ok"] or r["ticks_contiguous"])
        self.assertIsNone(r["first_call"])
        self.assertIsNone(r["drift_ms"])


if __name__ == "__main__":
    unittest.main()
