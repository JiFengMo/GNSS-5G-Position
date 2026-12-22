"""Offline 20/40 MHz DL PRS checks. No receiver, device or network calls."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

if __package__:
    from . import estimate as e, prs_waveform as wave
else:
    import estimate as e
    import prs_waveform as wave


def independent_104(delay, seq=37, amplitude=2048.):
    """Expand the full 106 RB grid, including the two unoccupied edge RBs."""
    symbols = []
    for symbol, offset in enumerate((0, 2, 1, 3), 4):
        seed = (43 + symbol)*1024*(2*seq + 1) + seq
        x = [1] + [0]*30
        y = [(seed >> j) & 1 for j in range(31)]
        for n in range(1600 + 106*6 - 31):
            x.append(x[n+3] ^ x[n])
            y.append(y[n+3] ^ y[n+2] ^ y[n+1] ^ y[n])
        bits = np.array([1 - 2*(i ^ j) for i, j in zip(x[1600:], y[1600:])])
        qpsk = (bits[::2] + 1j*bits[1::2])/np.sqrt(2)
        k = np.arange(-636 + offset, 636, 4)
        grid = np.zeros(1536, complex)
        grid[k] = amplitude*qpsk*np.exp(-2j*np.pi*k*delay/1536)
        grid[k[:3]] = grid[k[-3:]] = 0.
        s = np.fft.ifft(grid, norm="ortho")
        symbols.extend((s[-108:], s))
    z = np.concatenate(symbols)
    return np.rint(np.column_stack((z.real, z.imag))).astype("<i2")


def fixture(first, *, base_delay=381):
    x = np.zeros((2*921600, 2), dtype="<i2")
    anchors = []
    for n, delay in enumerate((.375, -.75)):
        pos = 10000 + n*921600
        x[pos+72408:pos+72408+6576] = independent_104(delay)
        anchors.append(dict(sfn=(1022 + 2*n) % 1024, ssb_sample=pos,
                            tx_prs_cp_tick=first+pos+72408-base_delay))
    return x, anchors


class WidebandPRS(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)

    def test_grid_and_independent_gold(self):
        k, chips = e.reference(104, 37)
        self.assertEqual(chips.shape, (4, 312))
        np.testing.assert_array_equal(np.sort(k.ravel()), np.arange(-624, 624))
        for delay in (-17.825, .375, 3.125):
            ref = independent_104(delay)
            x = wave.generate(104, delay)
            self.assertEqual((x.shape, x.dtype), ((6576, 2), np.dtype("<i2")))
            np.testing.assert_array_equal(x, ref)
            x = x.reshape(4, 1644, 2)
            np.testing.assert_array_equal(x[:, :108], x[:, -108:])
            result = e.detect(ref, 0, 104, 37)
            self.assertEqual(result["status"], "ok")
            self.assertAlmostEqual(result["file_sample"]+result["residual_samples"],
                                   delay, delta=.002)
            self.assertNotIn("phase_samples", result)

    def test_delay_reference_and_gates(self):
        for rb, radius in ((24, 16), (48, 16), (104, 24)):
            for d in (-radius+.1, -.625, .875, radius-.1):
                x = np.pad(wave.generate(rb, d), ((19, 0), (0, 0)))
                m = e.detect(x, 19, rb, 37, methods=True)
                self.assertEqual(m["status"], "ok")
                for method in ("phase", "first"):
                    self.assertEqual(m[method+"_status"], "ok")
                    self.assertAlmostEqual(m[method+"_samples"], d, delta=.002)
                    self.assertGreater(m[method+"_quality"], .99)
                self.assertEqual(e.detect(x, 19, rb, 38)["status"], "rejected")
            self.assertEqual(e.detect(wave.generate(rb, radius), 0, rb, 37)["reason"],
                             "boundary_peak")
            self.assertEqual(e.detect(wave.generate(rb)[:-1], 0, rb, 37)["status"], "edge")

    def test_weak_first_path_and_unresolved(self):
        for rb in (48, 104):
            late = wave.generate(rb, 2)
            two = late + wave.generate(rb, -3, amplitude=800)
            m = e.detect(two, 0, rb, 37, methods=True)
            self.assertEqual(m["path_model"], "two")
            self.assertAlmostEqual(m["first_samples"], -3, delta=.01)
            self.assertEqual(m["file_sample"], 2)
            close = e.detect(late+wave.generate(rb, 1, amplitude=800), 0, rb, 37, methods=True)
            self.assertEqual(close["first_status"], "unresolved")
            self.assertIsNone(close["first_samples"])

    def test_actual_rates_and_controls(self):
        first, rx, tx = 12345678, 46080000.25, 46079999.875
        x, anchors = fixture(first, base_delay=600)
        path = self.out/"report"
        r = e.analyze(x, anchors, 104, rx, first, path, tx_fs=tx, methods=True)
        self.assertEqual(r, json.loads((path/"report.json").read_text(encoding="utf8")))
        self.assertEqual((r["schema"], r["valid"], r["num_re"]), ("prs40-v1", 2, 1248))
        self.assertEqual((r["start_rb"], r["point_a_bin"]), (1, -636))
        self.assertTrue(r["complete"])
        self.assertEqual(r["controls"]["odd_frame"]["shift_samples"], 460800)
        for control in r["controls"].values():
            self.assertEqual((control["attempted"], control["valid"]), (2, 0))
        for w, d in zip(r["windows"], (.375, -.75)):
            t = w["tx_prs_cp_tick"]
            expected = ((t+600+d)/rx - t/tx)*1e9
            for name in ("raw_ns", "phase_ns", "first_ns"):
                self.assertAlmostEqual(w[name], expected, delta=.04)
                self.assertEqual(r[name]["n"], 2)
        for name in ("phase_status", "first_status"):
            self.assertEqual(r[name], {"ok": 2})
        self.assertFalse(e.analyze(x, anchors, 104, rx, first+2000,
                                   self.out/"far", tx_fs=tx)["complete"])

    def test_wrap_backfill_and_control_failures(self):
        first, cut = 2**54 + 3, 80000
        x, anchors = fixture(first)
        anchors[0]["ssb_sample"] = None
        anchors[1]["ssb_sample"] -= cut
        r = e.analyze(x[cut:], anchors, 104, 46080000, first+cut, self.out/"early",
                      methods=True, first_anchor_backfill=True)
        self.assertTrue(r["complete"])
        self.assertEqual((r["schema"], r["backfill"]["valid"]), ("prs40-v2", 1))
        early = r["windows"][0]
        self.assertEqual((early["predicted_ssb_sample"], early["predicted_file_sample"]),
                         (-70000, 2408))
        for name in ("raw_ns", "phase_ns", "first_ns"):
            self.assertAlmostEqual(early[name], 381.375*1e9/46080000, delta=.04)
        x[82408:82408+6576] = independent_104(0, seq=38)
        x[82408+460800:82408+460800+6576] = independent_104(0)
        r = e.analyze(x[cut:], anchors, 104, 46080000, first+cut, self.out/"false",
                      first_anchor_backfill=True)
        self.assertFalse(r["complete"])
        self.assertEqual(r["valid"], 1)
        for control in r["controls"].values():
            self.assertEqual(control["valid"], 1)

    def test_no_fallback_for_unresolved_method(self):
        x, anchors = fixture(5000)
        x[82408:82408+6576] = wave.generate(104, 2) + wave.generate(104, 1, amplitude=800)
        r = e.analyze(x, anchors, 104, 46080000, 5000, self.out/"mixture", methods=True)
        self.assertTrue(r["complete"])
        self.assertEqual((r["valid"], r["first_ns"]["n"]), (2, 1))
        self.assertEqual(r["first_status"], {"ok": 1, "unresolved": 1})
        self.assertIsNone(r["windows"][0]["first_ns"])

    def test_optional_imports_and_old_reports(self):
        with patch.dict(sys.modules, {"toa_estimators": None, "nr_bandwidth": None}):
            for rb in (24, 48):
                x = np.zeros((614400, 2), dtype="<i2")
                x[48272:52656] = wave.generate(rb)
                anchors = [dict(sfn=2, ssb_sample=0, tx_prs_cp_tick=48272)]
                r = e.analyze(x, anchors, rb, 30720000, 0, self.out/str(rb))
                self.assertTrue(r["complete"])
                self.assertEqual(r["schema"], "prs20-v1")
                self.assertNotIn("phase_ns", r)
                self.assertNotIn("first_status", r["windows"][0])

    def test_reject_invalid_inputs(self):
        for options in (dict(rb=52), dict(rb=104, delay=np.nan), dict(rb=104, seq=4096),
                        dict(rb=104, amplitude=1e6), dict(rb=104, amplitude=0)):
            with self.assertRaises(ValueError):
                wave.generate(**options)
        x, anchors = fixture(0)
        for kwargs in (dict(fs=30720000), dict(fs=46080000, tx_fs=30720000),
                       dict(fs=46080000, methods=1)):
            with self.assertRaises(ValueError):
                e.analyze(x, anchors, 104, first_tick=0, out=self.out/"bad", **kwargs)
        anchors[1]["tx_prs_cp_tick"] -= 307200
        with self.assertRaises(ValueError):
            e.analyze(x, anchors, 104, 46080000, 0, self.out/"invalid")


if __name__ == "__main__":
    unittest.main()
