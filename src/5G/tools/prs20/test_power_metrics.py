"""File-only fixtures for the 48 RB power-series reports."""
import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

if __package__:
    from . import estimate as e, power_metrics as pm
    from .test_estimate import fixture, synthetic
else:
    import estimate as e
    import power_metrics as pm
    from test_estimate import fixture, synthetic


class TestPowerMetrics(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.raw = self.out/"raw"
        self.raw.mkdir()

    def write(self, iq, first=None):
        iq.tofile(self.raw/"capture.c16")
        epoch = dict(session_id="c"*32, tx_rate_hz=e.FS) if first is not None else None
        meta = dict(actual=dict(sample_rate_hz=e.FS, center_freq_hz=3604800000,
                                pps_epoch=epoch), samples_written=len(iq), complete=False,
                    first_timestamp_tick=str(first), format="sc16_le")
        (self.raw/"capture.json").write_text(json.dumps(meta), encoding="utf8")

    def source(self, iq, anchors, first):
        self.write(iq, first)
        e.analyze(iq, anchors, 48, e.FS, first, self.out/"ref")
        return self.out/"ref/report.json"

    def test_background_silent(self):
        self.write(np.zeros((30720, 2), dtype="<i2"))
        result = pm.summarize(self.raw, None, self.out, complete=False)
        self.assertIsNone(result["full_component_peak_dBFS"])
        self.assertIsNone(result["prs_clipped_components"])
        self.assertEqual((result["bursts"], result["methods"]), (0, {}))
        self.assertEqual(result, json.loads((self.out/"metrics/summary.json").read_text()))
        with self.assertRaises(FileExistsError):
            pm.summarize(self.raw, None, self.out, complete=False)

    def test_signed_endpoints_and_cross_chunk_occupancy(self):
        iq = np.zeros((12000, 2), dtype="<i2")
        iq[1] = (-6000, 6000)
        iq[1001] = (-32768, 32767)
        iq[4001] = (0, -6001)
        iq[7002] = (6001, 0)
        self.write(iq)
        with patch.object(pm, "CHUNK", 1024):
            s = pm.summarize(self.raw, None, self.out, complete=False)
        self.assertEqual(s["bursts"], 2)
        self.assertEqual((s["clipped_components"], s["full_component_peak_dBFS"]), (2, 0.))
        self.assertEqual((s["above_threshold_samples"], s["burst_span_samples"]), (3, 3002))
        self.assertAlmostEqual(s["burst_occupancy_percent"], 100*3002/12000)
        with (self.out/"metrics/bursts.csv").open() as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(rows[0]["overlaps_search"], "")
        self.assertEqual(rows[1]["peak_offset_hz"], "")

    def test_signed_frequency(self):
        t = np.arange(15360)
        for k in (-298, 128):
            x = 15000*np.exp(2j*np.pi*t*k/1024)
            y = np.rint(np.column_stack([x.real, x.imag])).astype("<i2")
            self.assertAlmostEqual(pm._spectrum(y, e.FS), k*30000)

    def test_recover_only_after_anchor(self):
        iq, a, first = fixture(48, (.125, .25, -.5))
        a[0]["ssb_sample"] = a[2]["ssb_sample"] = None
        report = self.source(iq, a, first)
        s = pm.summarize(self.raw, 206, self.out, report, complete=False)
        primary, pred = s["methods"]["per-frame"], s["methods"]["first-anchor"]
        self.assertEqual((primary["valid"], pred["valid"], pred["planned"]), (1, 2, 3))
        self.assertEqual((primary["no_ssb"], pred["no_ssb"]), (2, 1))
        self.assertEqual(s["alignment"]["anchor_sfn"], 0)
        self.assertAlmostEqual(pred["valid_percent"], 200/3)
        self.assertEqual(pred["accepted_of_searched_percent"], 100)
        self.assertGreater(pred["median_projected_energy"], 0)
        self.assertIsNone(primary["sd_ns"])
        self.assertGreater(pred["sd_ns"], 0)
        self.assertTrue(pred["controls_ok"])
        self.assertTrue(s["diagnostic_only"])
        self.assertFalse(pred["timing_valid"])

    def test_zero_detections_and_missing_ssb(self):
        iq, a, first = fixture(48)
        a[0]["ssb_sample"] = None
        report = self.source(iq*0, a, first)
        s = pm.summarize(self.raw, 184, self.out, report, complete=False)
        pred = s["methods"]["first-anchor"]
        self.assertEqual((pred["valid"], pred["attempted"], pred["no_ssb"]), (0, 1, 1))
        self.assertEqual(pred["reasons"], {"zero_comb_energy":1})
        self.assertIsNone(pred["sd_ns"])
        self.assertIsNone(pred["median_projected_energy"])
        self.assertEqual(s["prs_peak"], 0)
        # No detection can also be a genuine outcome of a complete session.
        zero = pm._method(pm.compare.read(report), report, "c"*32, True)
        self.assertTrue(zero["source_complete"])
        self.assertFalse(zero["diagnostic_only"])
        self.assertFalse(zero["estimator_complete"])

    def test_backfill_is_opt_in_and_keeps_forward_metrics(self):
        iq, a, first = fixture(48, (.125, .25, -.5))
        a[0]["ssb_sample"] = a[2]["ssb_sample"] = None
        report = self.source(iq, a, first)
        base = pm.summarize(self.raw, 184, self.out, report, complete=False)
        self.assertEqual(set(base["methods"]), {"per-frame","first-anchor"})
        dest = self.out/"offline"
        dest.mkdir()
        updated = pm.summarize(self.raw, 184, dest, report, complete=False, backfill=True)
        for name, old in base["methods"].items():
            self.assertEqual(old["sha256"], updated["methods"][name]["sha256"])
        added = updated["methods"]["first-anchor-backfill"]
        self.assertEqual((added["valid"],added["backfill"]["valid"],updated["prs_windows"]), (3,1,2))
        self.assertEqual(updated["alignment"], base["alignment"])
        self.assertEqual(pm.compare.read(Path(added["report"]))["ssb_matched"], 1)
        self.assertFalse(added["timing_valid"])

    def test_no_anchor(self):
        iq, a, first = fixture(48)
        for row in a:
            row["ssb_sample"] = None
        report = self.source(iq, a, first)
        s = pm.summarize(self.raw, 260, self.out, report, complete=False)
        pred = s["methods"]["first-anchor"]
        self.assertIsNone(s["alignment"]["anchor_index"])
        self.assertEqual((pred["attempted"], pred["no_ssb"]), (0, 2))
        self.assertIsNone(pred["accepted_of_searched_percent"])
        self.assertFalse(pred["controls_ok"])

    def test_control_and_prs_overlap(self):
        iq, a, first = fixture(48)
        pos = 10000 + e.PREDICT
        iq[pos+1,0] = -32768
        iq[pos+e.PERIOD//2:pos+e.PERIOD//2+e.SPAN] = synthetic(48)
        report = self.source(iq, a, first)
        s = pm.summarize(self.raw, 232, self.out, report, complete=False)
        self.assertEqual(s["bursts_overlapping_prs"], 1)
        self.assertEqual(s["prs_clipped_components"], 1)
        self.assertEqual(s["methods"]["per-frame"]["wrong_time"], 1)
        self.assertFalse(s["methods"]["first-anchor"]["controls_ok"])

    def test_reject_bad_profile_and_missing_or_changed_report(self):
        iq, a, first = fixture(48)
        report = self.source(iq, a, first)
        for bad in (None, 0, 184., 185, True):
            with self.assertRaises(ValueError):
                pm.summarize(self.raw, bad, self.out, complete=False)
        with self.assertRaises(ValueError):
            pm.summarize(self.raw, 184, self.out, report, complete=True)
        s = pm.summarize(self.raw, 184, self.out, complete=False)
        self.assertTrue(s["diagnostic_only"])
        self.assertEqual(s["methods"], {})
        self.write(iq*0, first)
        dest = self.out/"altered"
        dest.mkdir()
        with self.assertRaisesRegex(ValueError, "does not reproduce"):
            pm.summarize(self.raw, 184, dest, report, complete=False)
        self.assertFalse((dest/"metrics/summary.json").exists())


if __name__ == "__main__":
    unittest.main()
