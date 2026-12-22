"""Gain segmentation on synthetic IQ, without access to a radio or an archive."""
from contextlib import redirect_stderr
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest

if __package__:
    from . import estimate as e, gain_windows as gw
    from .test_estimate import fixture
else:
    import estimate as e
    import gain_windows as gw
    from test_estimate import fixture


def event(a, b, gain):
    return dict(status="applied", actual_db=gain, start_sample=a, end_sample=b)


class GainWindows(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.iq, self.a, self.first = fixture(48, (.125, .25, -.5, 0.))

    def inputs(self, *, backfill=False, cut=0):
        n, first = len(self.iq)-cut, self.first+cut
        anchors = [dict(a, ssb_sample=None if a["ssb_sample"] is None else a["ssb_sample"]-cut)
                   for a in self.a]
        report = e.analyze(self.iq[cut:], anchors, 48, e.FS, first, self.root/"prs",
                           first_anchor_backfill=backfill)
        meta = dict(kind="raw_iq_capture", status="complete", complete=True, error=None,
                    continuous_prefix=True, format="sc16_le", file_bytes=4*n, target_samples=n,
                    samples_received=n, samples_written=n, first_timestamp_tick=str(first),
                    first_hardware_sample=str(first), first_hardware_sample_frac=0.,
                    timestamp_rate_hz=e.FS, ticks_per_sample=1,
                    requested=dict(duration_s=n/e.FS, prs20_rb=48),
                    actual=dict(sample_rate_hz=e.FS, master_clock_rate_hz=e.FS, rx_gain_db=20.,
                                center_freq_hz=3_604_800_000, bandwidth_hz=20_000_000,
                                pps_epoch=dict(session_id="synthetic", tx_rate_hz=e.FS)),
                    rx_gain_control=dict(initial_db=20, events=[], ok=True))
        return meta, report

    def test_disjoint_segments_half_open_and_rejection(self):
        start = self.a[2]["ssb_sample"] + e.PREDICT
        self.iq[start:start+e.SPAN] = 0
        meta, report = self.inputs()
        # Both boundaries touch the adjacent analysis windows without overlap.
        end = self.a[0]["ssb_sample"] + e.PREDICT + e.SPAN
        meta["rx_gain_control"]["events"] = [event(end, self.a[1]["ssb_sample"], 25),
                                             event(3*e.PERIOD, self.a[3]["ssb_sample"], 20)]
        original = deepcopy((meta, report))
        result = gw.summarize(meta, report)
        self.assertEqual((meta, report), original)
        self.assertEqual(result["counts"], {"stable":4})
        self.assertEqual([(s["segment"], s["gain_db"], s["valid"], s["attempted"], s["planned"])
                          for s in result["segments"]], [(1,20,1,1,1), (2,25,1,2,2), (3,20,1,1,1)])
        self.assertEqual(result["windows"][2]["reason"], "zero_comb_energy")
        self.assertEqual(result["segments"][1]["raw_ns"]["median"], report["windows"][1]["raw_ns"])
        self.assertIsNone(result["segments"][1]["raw_ns"]["stdev"])

    def test_single_sample_overlap_at_both_ends_and_missing_ssb(self):
        self.a[2]["ssb_sample"] = None
        meta, report = self.inputs()
        end = self.a[0]["ssb_sample"] + e.PREDICT + e.SPAN
        meta["rx_gain_control"]["events"] = [event(end-1, self.a[1]["ssb_sample"]+1, 25)]
        result = gw.summarize(meta, report)
        self.assertEqual(result["counts"], {"transition":2, "stable":1, "no_ssb":1})
        self.assertEqual([w["segment"] for w in result["windows"]], [None, None, None, 2])
        self.assertEqual(result["windows"][2]["status"], "no_ssb")
        self.assertIsNone(result["segments"][0]["raw_ns"])

    def test_backfilled_prs_not_a_measured_ssb(self):
        self.a[0]["ssb_sample"] = None
        self.a[2]["ssb_sample"] -= 2
        meta, report = self.inputs(backfill=True, cut=54812)
        earlier = self.a[2]["ssb_sample"]-54812
        meta["rx_gain_control"]["events"] = [event(earlier-1, earlier+1, 22)]
        result = gw.summarize(meta, report)
        first = result["windows"][0]
        self.assertEqual((first["classification"], first["status"], first["start_sample"]),
                         ("edge", "ok", -44812))
        self.assertIsNone(first["ssb_sample"])
        self.assertEqual(result["windows"][2]["classification"], "transition")
        self.assertEqual(result["counts"], {"edge":1, "stable":2, "transition":1})

    def test_backfill_within_file_marked_separately(self):
        self.a[0]["ssb_sample"] = None
        meta, report = self.inputs(backfill=True)
        result = gw.summarize(meta, report)
        self.assertEqual(result["segments"][0]["backfilled"], 1)
        self.assertEqual(result["segments"][0]["raw_ns"], report["raw_ns"])
        self.assertIsNone(result["windows"][0]["ssb_sample"])

    def test_adjacent_transitions_no_empty_stable_span(self):
        meta, report = self.inputs()
        meta["rx_gain_control"]["events"] = [event(0, 20, 25.), event(20, 30, 21.5)]
        result = gw.summarize(meta, report)
        self.assertEqual(len(result["segments"]), 1)
        self.assertEqual(result["segments"][0]["gain_db"], 21.5)
        self.assertEqual(result["segments"][0]["valid"], 4)
        self.assertEqual(result["segments"][0]["start_sample"], 30)

    def test_inconsistent_inputs_rejected(self):
        meta, report = self.inputs()
        for obj, key, wrong in (
            (meta, "complete", False), (meta, "continuous_prefix", False),
            (meta, "file_bytes", 42), (meta, "samples_received", len(self.iq)-1),
            (meta, "first_timestamp_tick", str(self.first+1)), (meta, "ticks_per_sample", 2),
            (meta["actual"]["pps_epoch"], "tx_rate_hz", e.FS+.25),
            (meta["rx_gain_control"], "ok", False),
            (report, "rx_hz", str(e.FS+.25)), (report, "valid", 2),
            (report, "controls_passed", False), (report, "complete", False),
            (report["windows"][0], "predicted_file_sample", 0),
            (report["windows"][0], "raw_ns", 0),
            (report["controls"]["wrong_id"], "valid", 1),
            (report["controls"]["odd_frame"]["windows"][0], "sfn", 2)):
            with self.subTest(key=key):
                old, obj[key] = obj[key], wrong
                with self.assertRaises(ValueError):
                    gw.summarize(meta, report)
                obj[key] = old
        for events in ([event(1, 0, 20)], [event(0, 20, 78)], [event(2, 10, 22), event(9, 15, 24)],
                       [event(.5, 1, 30)], [dict(event(0, 10, 22), status="failed")]):
            meta["rx_gain_control"]["events"] = events
            with self.assertRaises(ValueError):
                gw.summarize(meta, report)

    def test_cli_preserves_inputs_and_existing_output(self):
        meta, report = self.inputs()
        src, dest = self.root/"capture.json", self.root/"windows.json"
        src.write_text(json.dumps(meta), encoding="utf8")
        args = ["--meta", str(src), "--report", str(self.root/"prs/report.json"), "--out", str(dest)]
        gw.main(args)
        data = dest.read_bytes()
        self.assertEqual(json.loads(data)["counts"], {"stable":4})
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            gw.main(args)
        self.assertEqual(dest.read_bytes(), data)
        self.assertEqual(json.loads(src.read_bytes()), meta)


if __name__ == "__main__":
    unittest.main()
