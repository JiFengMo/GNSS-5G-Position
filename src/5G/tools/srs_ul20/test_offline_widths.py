"""Independent SRS vectors and timestamped 40 MHz IQ. No radios or shared folders."""
from fractions import Fraction
import hashlib
import json
import unittest

import numpy as np

if __package__:
    from . import estimate_ul as ul
else:
    import estimate_ul as ul


def reference40(delay):
    """Direct DFT with recursive ZC phases, independent of the FFT implementation."""
    # C_SRS=25, B_SRS=0, no hopping. The sequence extends cyclically past 619.
    i = np.arange(624)
    code = np.cumprod(np.exp((-2j*np.pi*499/619)*i))
    time = np.arange(1536)-delay
    carriers = np.exp((2j*np.pi/1536)*np.outer(time, 2*i-624))
    useful = (carriers @ code)*(3072/np.sqrt(624))
    burst = np.r_[np.zeros(21396), useful[-108:], useful, np.zeros(6144)]
    return np.rint(np.column_stack((burst.real, burst.imag))).astype("<i2")


class TestOfflineWidths(unittest.TestCase):
    def test_width_and_vector(self):
        p = ul.profile(104)
        self.assertEqual((p["fs"], p["fft"], p["carrier_rb"]), (46080000, 1536, 106))
        self.assertEqual((p["center"], p["point_a"]), (3604800000, 3585720000))
        self.assertEqual((p["c_srs"], p["b_srs"], p["start_rb"]), (25, 0, 1))
        self.assertEqual((p["cp"], p["slot_samples"], p["length"]), (21396, 23040, 29184))
        self.assertEqual((p["ticks"][0], p["ticks"][-1]), (599224320, 690462720))
        _, bins, code = ul.template(104)
        np.testing.assert_array_equal(bins, np.arange(-624, 624, 2))
        np.testing.assert_array_equal(code[-5:], code[:5])
        for d in (0., .375, -.49):
            np.testing.assert_array_equal(ul.waveform(104, d), reference40(d))
        for rb in (24, 48, 104):
            wave = ul.waveform(rb)
            p = ul.profile(rb)
            self.assertEqual(hashlib.sha256(wave.tobytes()).hexdigest(), p["wave_sha256"])
            useful = wave[p["slot_samples"]-p["fft"]:p["slot_samples"]].astype(float)
            self.assertAlmostEqual(np.sqrt(np.mean(np.sum(useful**2, axis=1))), 3072, delta=.1)
            for group in (1, 5):
                self.assertLess(ul.false_alarm_bound(rb, group), .01)

    def test_reject_profiles_and_keep_hardware_unchanged(self):
        for rb in (24, 48, 104):
            self.assertTrue({"tx", "rx", "tx_gain", "rx_gain"}.isdisjoint(ul.profile(rb)))
        with self.assertRaises(RuntimeError):
            ul.u.profile(104)
        for rb in (52, 106, True, 104.):
            with self.assertRaises(RuntimeError):
                ul.template(rb)
        with self.assertRaises(ValueError):
            ul.symbol(104, float("nan"))
        with self.assertRaises(ValueError):
            ul.detect(None, [0], 104, methods=1)

    def test_signed_offsets_and_controls(self):
        for rb in (48, 104):
            center = 1400
            for offset in (-111, 120):
                iq = np.zeros((5000, 2), dtype="<i2")
                symbol = ul.symbol(rb, -.25)
                start = center+offset
                iq[start:start+len(symbol)] = symbol
                r = ul.detect(iq, [center], rb, methods=True)
                self.assertEqual(r["status"], "ok")
                self.assertAlmostEqual(r["coarse_offset"]+r["residual_samples"], offset-.25, delta=.002)
                for mode in ("phase", "first"):
                    self.assertEqual(r[mode+"_status"], "ok")
                    self.assertAlmostEqual(r[mode+"_samples"], offset-.25, delta=.002)
                    self.assertGreater(r[mode+"_quality"], .99)
                self.assertEqual(ul.detect(iq, [center], rb, 85)["status"], "rejected")
                self.assertEqual(ul.detect(iq, [0], rb)["status"], "edge")

    def test_weaker_first_path(self):
        for rb in (48, 104):
            iq = np.zeros((5000, 2), dtype="<i2")
            x = ul.symbol(rb, .375)
            iq[1620:1620+len(x)] = x
            iq[1612:1612+len(x)] += np.rint(.30*x).astype("<i2")
            r = ul.detect(iq, [1500], rb, methods=True)
            self.assertEqual(r["path_model"], "two")
            self.assertAlmostEqual(r["first_samples"], 112.375, delta=.02)
            self.assertAlmostEqual(r["coarse_offset"]+r["residual_samples"], 120.375, delta=.1)

    def test_two_seconds_independent_clocks_and_false_positive(self):
        first = 599040000+77
        ticks = [599224320+921600*i for i in range(100)]
        rx, tx = 46080000.25, 46080000.125
        iq = np.zeros((92160000, 2), dtype="<i2")
        wave = reference40(.375)
        for tick in ticks:
            pos = tick-first+378
            iq[pos:pos+len(wave)] = wave
        for group in (1, 5):
            report = ul.analyze(iq, first, rx, ticks, tx, 104, group, methods=True)
            self.assertEqual(report["profile"], "n78-ul40-rb104")
            self.assertTrue(report["complete"] and report["controls_passed"])
            self.assertEqual(report["valid"], 100//group)
            self.assertEqual(report["first_status"], {"ok": 100//group})
            self.assertEqual(report["phase_status"], {"ok": 100//group})
            self.assertEqual(json.loads(json.dumps(report, allow_nan=False)), report)
            for j, row in enumerate(report["windows"]):
                cp = ticks[j*group+group//2]+21396
                expected = ((cp+Fraction(3027, 8))/Fraction(rx)-Fraction(cp, 1)/Fraction(tx))*10**9
                self.assertEqual(row["tx_cp_tick"], cp)
                for key in ("raw_ns", "phase_ns", "first_ns"):
                    self.assertAlmostEqual(row[key], float(expected), delta=.02)
        for bad_ticks, bad_fs in ((ticks[1:], tx), (ticks, 30720000)):
            with self.assertRaises(RuntimeError):
                ul.analyze(iq, first, rx, bad_ticks, bad_fs, 104)
        # Erase one burst and inject a real reference into an odd-frame control.
        start = ticks[0]-first+378
        iq[start:start+len(wave)] = 0
        other = start+460800
        iq[other:other+len(wave)] = wave
        r = ul.analyze(iq, first, rx, ticks, tx, 104, methods=True)
        self.assertEqual((r["valid"], r["controls"]["odd_frame"]["valid"]), (99, 1))
        self.assertFalse(r["complete"] or r["controls_passed"])
        self.assertIsNone(r["windows"][0]["first_ns"])
        self.assertEqual(r["first_ns"]["n"], 99)


if __name__ == "__main__":
    unittest.main()
