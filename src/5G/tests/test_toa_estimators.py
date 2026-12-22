"""Analytic and discrete-time oracles for the common PRS/SRS timing estimators."""
from importlib.util import find_spec
import json
from pathlib import Path
import sys
import unittest

if find_spec("numpy") is None:
    sys.exit(77)
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tools"))
from toa_estimators import timing_estimates


def comb(nfft=1024, rb=48, stride=4):
    first = -6*rb-4
    base = np.arange(first, first+12*rb, stride)
    if stride == 2:
        return base
    return base + np.array([0,2,1,3])[:,None]


def path(bins, nfft, delay):
    # Generate the ideal frequency response from integer and fractional cycles.
    cycles = np.remainder(-bins*delay/nfft, 1.)
    return np.cos(2*np.pi*cycles)+1j*np.sin(2*np.pi*cycles)


class Timing(unittest.TestCase):
    def test_fractional_single_path_phase_offsets_and_comb_alias(self):
        for nfft, rb, radius in ((1024,24,16), (1024,48,16), (2048,96,24), (2048,100,24)):
            for stride in (2,4):
                bins = comb(nfft, rb, stride)
                gain = 1. if stride == 2 else np.array([1j,.8,-1.2j,-.7])[:,None]
                for delay in (-4.375, .125, 16.90625, nfft/stride+.375):
                    with self.subTest(nfft=nfft, rb=rb, stride=stride, delay=delay):
                        r = timing_estimates(gain*path(bins,nfft,delay), bins, nfft, round(delay), radius=radius)
                        json.dumps(r, allow_nan=False)
                        self.assertEqual(r["path_model"], "single")
                        self.assertAlmostEqual(r["resolution_samples"], nfft/(12*rb))
                        for name in ("phase", "first"):
                            self.assertEqual(r[name+"_status"], "ok")
                            self.assertAlmostEqual(r[name+"_samples"], delay, delta=2e-6)
                            self.assertAlmostEqual(r[name+"_quality"], 1.)
                            self.assertAlmostEqual(r[name+"_confidence"], 1.)

    def test_time_domain_integer_taps_independent_of_phase_formula(self):
        for nfft, rb, radius in ((1024,48,16), (2048,96,24)):
            for stride in (2,4):
                bins = comb(nfft,rb,stride)
                taps = np.zeros(nfft, complex)
                taps[6], taps[12] = .2j, 1.
                h = np.fft.fft(taps)[bins]
                r = timing_estimates(h, bins, nfft, 12, radius=radius)
                self.assertEqual(r["path_model"], "two")
                self.assertAlmostEqual(r["first_samples"], 6., delta=1e-4)
                self.assertAlmostEqual(r["separation_samples"], 6., delta=1e-4)
                self.assertGreater(r["phase_samples"], 11.)

    def test_weak_earlier_or_later_component(self):
        bins = comb()
        main = path(bins,1024,16.33)
        for sign in (-1,1):
            h = main + .18*path(bins,1024,16.33+sign*5.75)
            result = timing_estimates(h,bins,1024,16.31,radius=16)
            self.assertEqual(result["path_model"], "two")
            self.assertAlmostEqual(result["first_samples"], 10.58 if sign < 0 else 16.33, delta=1e-4)
            self.assertAlmostEqual(result["separation_samples"], 5.75, delta=1e-4)

    def test_resolution_uses_tone_span_not_ifft_oversampling(self):
        for rb in (24,48):
            bins = comb(rb=rb)
            h = path(bins,1024,10.25)+.25j*path(bins,1024,7.75)
            r = timing_estimates(h,bins,1024,10.,radius=16)
            if rb == 24:
                self.assertGreater(r["resolution_samples"], 2.5)
                self.assertEqual(r["first_status"], "unresolved")
                self.assertFalse(r["first_identifiable"])
                self.assertIsNone(r["first_samples"])
            else:
                self.assertLess(r["resolution_samples"], 2.5)
                self.assertAlmostEqual(r["first_samples"], 7.75, delta=1e-4)

    def test_too_close_or_too_many_components(self):
        bins = comb()
        for h in (path(bins,1024,9.)+.4*path(bins,1024,8.75),
                  path(bins,1024,9.)+.5j*path(bins,1024,4.)+.3*path(bins,1024,15.)):
            r = timing_estimates(h,bins,1024,9,radius=16)
            self.assertEqual(r["first_status"], "unresolved")
            self.assertIsNone(r["first_samples"])
            self.assertEqual(r["first_confidence"], 0.)

    def test_boundary_and_alias_ambiguity(self):
        bins = comb()
        h = path(bins,1024,16.)
        r = timing_estimates(h,bins,1024,0.,radius=16)
        self.assertEqual(r["first_status"], "boundary")
        self.assertIsNone(r["first_samples"])
        r = timing_estimates(h,bins,1024,0.,radius=128)
        self.assertIsNone(r["first_samples"])
        self.assertIsNone(r["phase_samples"])

    def test_noise_and_no_signal(self):
        rng = np.random.default_rng(3105)
        for stride in (2,4):
            bins = comb(stride=stride)
            for level in (0., np.inf, np.nan):
                r = timing_estimates(np.full(bins.shape,level),bins,1024,0,radius=16)
                json.dumps(r, allow_nan=False)
                self.assertIsNone(r["first_samples"])
                self.assertIsNone(r["phase_samples"])
            for _ in range(16):
                h = rng.normal(size=bins.shape)+1j*rng.normal(size=bins.shape)
                r = timing_estimates(h,bins,1024,0,radius=16)
                self.assertEqual((r["first_status"], r["phase_status"]), ("low_coherence",)*2)

    def test_noisy_recovery(self):
        rng = np.random.default_rng(42)
        bins = comb()
        main = path(bins,1024,15.125)
        weaker = .22*path(bins,1024,9.25)
        for _ in range(12):
            noise = .1*(rng.normal(size=bins.shape)+1j*rng.normal(size=bins.shape))
            single = timing_estimates(main+noise,bins,1024,15,radius=16)
            self.assertAlmostEqual(single["phase_samples"], 15.125, delta=.04)
            self.assertAlmostEqual(single["first_samples"], 15.125, delta=.04)
            two = timing_estimates(main+weaker+noise,bins,1024,15,radius=16)
            self.assertEqual(two["path_model"], "two")
            self.assertAlmostEqual(two["first_samples"], 9.25, delta=.1)

    def test_input_contract(self):
        k = comb()
        h = path(k,1024,4)
        bad = k.copy()
        bad[1,12] = bad[1,11]
        for bins, center, radius in ((k[0],4,16), (bad,4,16), (k+.1,4,16),
                                     (k%1024,4,16), (k,np.nan,16), (k,4,0)):
            with self.assertRaises(ValueError):
                timing_estimates(h,bins,1024,center,radius=radius)


if __name__ == "__main__":
    unittest.main()
