"""Synthetic IQ tests for RTT40. No radio, capture files or peer required."""
import json
import unittest

import numpy as np

from pilots import estimate, waveform
from prs20 import prs_waveform
from srs_ul20 import estimate_ul


CP = 8192
WINDOW = 20480
SIGNALS = ("prs", "srs")


def capture(samples, lag=0):
    iq = np.zeros((WINDOW, 2), dtype="<i2")
    start = CP + lag
    iq[start:start + len(samples)] = samples
    return iq


def delayed(samples, lag, rng, snr_db):
    """Apply one continuous fractional delay to the whole window, including CPs."""
    iq = capture(samples, round(lag))
    z = iq[:, 0] + 1j * iq[:, 1]
    phase = 1.73 - 2 * np.pi * np.fft.fftfreq(WINDOW) * (lag - round(lag))
    shifted = np.fft.ifft(np.fft.fft(z) * np.exp(1j * phase))
    sigma = np.sqrt(np.sum(abs(z) ** 2) / (2 * len(samples))) * 10 ** (-snr_db / 20)
    raw = np.column_stack((shifted.real, shifted.imag)) + rng.normal(0, sigma, iq.shape)
    assert np.max(np.abs(raw)) < 32766
    return np.rint(raw).astype("<i2")


class PilotTests(unittest.TestCase):
    def check_rejection(self, signal, iq, reason=None, nominal=CP):
        result = estimate(signal, iq, nominal)
        json.dumps(result, allow_nan=False)
        self.assertIs(result["ok"], False, result)
        self.assertIsNone(result["offset_samples"])
        self.assertTrue(result["reason"])
        if reason:
            self.assertEqual(reason, result["reason"], result)
        return result

    def test_cp_shape_and_reference(self):
        for signal, count in (("prs", 4), ("srs", 1)):
            with self.subTest(signal=signal):
                pilot = waveform(signal)
                self.assertEqual(pilot.dtype, np.dtype("<i2"))
                self.assertEqual(pilot.shape, (1644 * count, 2))
                symbols = pilot.reshape(count, 1644, 2)
                np.testing.assert_array_equal(symbols[:, :108], symbols[:, -108:])
                ref = (prs_waveform.generate(104, seq=37) if signal == "prs"
                       else estimate_ul.symbol(104, seq_id=84))
                np.testing.assert_array_equal(pilot, ref)
                pilot.fill(0)
                np.testing.assert_array_equal(waveform(signal), ref)
        with self.assertRaises(ValueError):
            waveform("ssb")

    def test_fractional_signed_iq_in_noise(self):
        rng = np.random.default_rng(20261222)
        for signal in SIGNALS:
            pilot = waveform(signal)
            for lag in (-1023.8, -400.25, -76.5, -1.63, -0.1, 0., 0.1, 0.49,
                        1.75, 137.43, 399.87, 768.25, 1023.6):
                with self.subTest(signal=signal, lag=lag):
                    iq = delayed(pilot, lag, rng, snr_db=12.)
                    result = estimate(signal, iq, CP)
                    json.dumps(result, allow_nan=False)
                    self.assertIs(result["ok"], True, result)
                    self.assertAlmostEqual(lag, result["offset_samples"], delta=0.015)
                    self.assertGreater(result["quality"], 0.90)
                    self.assertLess(result["wrong_id_quality"], 0.02)

    def test_oai_prs_phase_and_wrong_id(self):
        rng = np.random.default_rng(20261222)
        for seq in (37, 38):
            iq = prs_waveform.generate(104, seq=seq)
            z = (iq[:, 0] + 1j*iq[:, 1]) * np.repeat([-1j, 1, 1j, -1], 1644)
            pilot = np.column_stack((z.real, z.imag)).astype("<i2")
            for lag in (-820.5, -22.7, .125, 512.5):
                rx = delayed(pilot, lag, rng, 12.)
                if seq == 37:
                    result = estimate("prs", rx, CP)
                    self.assertTrue(result["ok"], result)
                    self.assertAlmostEqual(lag, result["offset_samples"], delta=.015)
                else:
                    self.check_rejection("prs", rx, "wrong_sequence")

    def test_search_bound_and_wrong_time(self):
        for signal in SIGNALS:
            for lag in (-1024, 1024):
                with self.subTest(signal=signal, lag=lag):
                    result = estimate(signal, capture(waveform(signal), lag), CP)
                    self.assertTrue(result["ok"], result)
                    self.assertAlmostEqual(lag, result["offset_samples"], delta=0.001)
            # A comb-2 SRS can produce an in-window peak 768 samples away.
            for lag in (-1720, -1100, 1025, 1220):
                with self.subTest(signal=signal, lag=lag):
                    self.check_rejection(signal, capture(waveform(signal), lag))

    def test_short_window_still_covers_signed_offsets(self):
        for signal in SIGNALS:
            pilot = waveform(signal)
            for lag in (-400, 400):
                with self.subTest(signal=signal, lag=lag):
                    iq = capture(pilot, lag)[CP - 1024:CP + len(pilot) + 1024]
                    result = estimate(signal, iq, 1024)
                    self.assertTrue(result["ok"], result)
                    self.assertAlmostEqual(lag, result["offset_samples"], delta=0.001)

    def test_wrong_sequence(self):
        for signal, wrong in (("prs", prs_waveform.generate(104, seq=38)),
                              ("srs", estimate_ul.symbol(104, seq_id=85))):
            with self.subTest(signal=signal):
                result = self.check_rejection(signal, capture(wrong, -315), "wrong_sequence")
                self.assertGreater(result["wrong_id_quality"], 0.99)

    def test_ambiguous_and_missing(self):
        rng = np.random.default_rng(6789)
        for signal in SIGNALS:
            with self.subTest(signal=signal):
                pilot = waveform(signal)
                for gap in (2, 3, 84, 768):
                    ambiguous = capture(pilot, -41) + capture(pilot, -41 + gap)
                    self.check_rejection(signal, ambiguous, "ambiguous_peak")
                self.check_rejection(signal, capture(pilot[:len(pilot) // 2]))
                self.check_rejection(signal, np.zeros_like(ambiguous), "empty_window")
                for _ in range(8):
                    noise = rng.normal(0, 800., ambiguous.shape).astype("<i2")
                    self.check_rejection(signal, noise)

    def test_capture_integrity(self):
        for signal in SIGNALS:
            with self.subTest(signal=signal):
                pilot = waveform(signal)
                iq = capture(pilot)
                self.check_rejection(signal, iq[:CP + len(pilot) - 1], "truncated")
                self.check_rejection(signal, iq, "truncated", nominal=20)
                self.check_rejection(signal, iq, "invalid_nominal", nominal=0.5)
                self.check_rejection(signal, iq.astype(float), "invalid_sc16")
                self.check_rejection(signal, iq[:, 0], "invalid_sc16")
                for value in (-32768, 32767):
                    iq[CP + 100, 1] = value
                    self.check_rejection(signal, iq, "clipped")


if __name__ == "__main__":
    unittest.main()
