"""Synthetic 20 MHz PRS and SSB timing records. No IQ or radio required."""
import unittest

if __package__:
    from . import estimate, paired_delay
else:
    import estimate
    import paired_delay


SESSION = "a"*32
START = 2**54 + 1


def observation(i, ns):
    return dict(epoch=SESSION, status="matched", tx_status="ok", pci=0, half_frame=0, ssb_index=0,
                tx_rate_hz=str(estimate.FS), tx_tick=str(START+i*estimate.PERIOD),
                sfn=(1022+2*i) % 1024, raw_delay_ns=ns)


class TestPairedDelay(unittest.TestCase):
    def setUp(self):
        windows = [dict(tx_prs_cp_tick=START+i*estimate.PERIOD+estimate.PREDICT, sfn=(1022+2*i) % 1024,
                        ssb_sample=100+i*estimate.PERIOD, status="ok", raw_ns=ns)
                   for i, ns in enumerate((500, 101, 111, 110, 120))]
        windows[-1]["status"] = "rejected"
        del windows[-1]["raw_ns"]
        self.report = dict(windows=windows, valid=4, tx_hz=str(estimate.FS))

    def test_same_frame_only(self):
        # The first ssb_sample is predicted. A later SFN 1022 is not a match.
        obs = [observation(i, ns) for i, ns in [(512, 500), (4, 150), (3, 112), (1, 100), (2, 110)]]
        result = paired_delay.summarize(self.report, obs, SESSION)
        self.assertEqual((result["paired"], result["unpaired_prs"]), (3, 1))
        self.assertEqual([w["sfn"] for w in result["windows"]], [0, 2, 4])
        self.assertEqual(result["prs_ns"], estimate.stats([101, 111, 110]))
        self.assertEqual(result["ssb_ns"], estimate.stats([100, 110, 112]))
        self.assertEqual(result["delta_ns"], estimate.stats([1, 1, -2]))

    def test_empty_or_single_pair(self):
        result = paired_delay.summarize(self.report, [], SESSION)
        self.assertEqual((result["paired"], result["unpaired_prs"]), (0, 4))
        self.assertIsNone(result["delta_ns"])
        result = paired_delay.summarize(self.report, [observation(0, 501)], SESSION)
        self.assertIsNone(result["delta_ns"]["stdev"])
        self.assertEqual(result["delta_ns"]["median"], -1)

    def test_invalid_evidence(self):
        obs = observation(0, 501)
        for field, value in (("epoch", "another"), ("tx_status", "error"), ("status", "ambiguous"),
                             ("sfn", 0), ("tx_tick", str(START+1)), ("tx_tick", 1.5),
                             ("raw_delay_ns", float("nan")), ("tx_rate_hz", "15360000")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                paired_delay.summarize(self.report, [{**obs, field: value}], SESSION)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            paired_delay.summarize(self.report, [obs, obs], SESSION)
        self.report["windows"][0]["raw_ns"] = float("inf")
        with self.assertRaises(ValueError):
            paired_delay.summarize(self.report, [], SESSION)


if __name__ == "__main__":
    unittest.main()
