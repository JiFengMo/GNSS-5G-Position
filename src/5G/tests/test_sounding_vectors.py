"""Independent 24-RB PRS and SRS slot checks, no hardware or network.

3GPP TS 38.211 V17.10.0, Release 17, sections 5.2.1, 5.2.2.1, 5.3.1,
6.4.1.4.2–3 and 7.4.1.7.2–3. Tables 6.4.1.4.3-1 and 7.4.1.7.3-1.
https://www.etsi.org/deliver/etsi_ts/138200_138299/138211/17.10.00_60/ts_138211v171000p.pdf

Unitary DFT scaling, unit RE amplitudes and zero extra symbol rotations
are conventions of this baseband fixture. No RF phase or scheduling test.
"""

import importlib.util
from pathlib import Path
import sys
import unittest

if importlib.util.find_spec("numpy") is None:
    print("Sounding vector tests require NumPy")
    sys.exit(77)

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from nr_sounding import slot_iq


def prs_qpsk(symbol):
    # Section 7.4.1.7.2, sequence ID 37, slot 3, first RB at Point A.
    # The high part of the ID is zero. Expand bits in chronological order.
    seed = 1024 * (42 + symbol + 1) * 75 + 37
    x1 = [1] + [0] * 30
    x2 = [(seed >> i) & 1 for i in range(31)]
    for n in range(1600 + 144 - 31):
        x1.append(x1[n+3] ^ x1[n])
        x2.append(x2[n+3] ^ x2[n+2] ^ x2[n+1] ^ x2[n])
    chips = [1 - 2 * (a ^ b) for a, b in zip(x1[1600:], x2[1600:])]
    return np.array([complex(i, q) for i, q in zip(chips[::2], chips[1::2])]) / np.sqrt(2)


def srs_sequence():
    # C_SRS=6, B_SRS=0 gives 24 RB. Single port, comb 2 and n_cs=0.
    # ID 84 gives u=24, v=0 without hopping, independent of slot 8.
    # N_ZC=139, q=round(139*25/31)=112. Advance by adjacent phase
    # differences and cyclically extend the 139-chip root to 144 chips.
    phase = -2j * np.pi * 112 / 139
    root = np.cumprod(np.exp(phase * np.arange(139)))
    return np.concatenate((root, root[:5]))


class TestSoundingVectors(unittest.TestCase):
    def check_slot(self, iq, resources):
        self.assertIsInstance(iq, np.ndarray)
        self.assertEqual(iq.shape, (7680,))
        self.assertTrue(np.iscomplexobj(iq))
        self.assertTrue(np.isfinite(iq).all())
        # 15.36 MS/s at 30 kHz SCS. Only symbol 0 has a 44-sample CP.
        # Directly sum signed-frequency sinusoids, including negative time
        # samples for the CP, independently of the generator's inverse FFT.
        expected = np.zeros(7680, dtype=complex)
        for symbol, (bins, values) in resources.items():
            cp = 44 if symbol == 0 else 36
            useful = 44 + 548 * symbol
            window = slice(useful - cp, useful + 512)
            tones = np.exp(2j * np.pi / 512 * np.outer(np.arange(-cp, 512), bins))
            expected[window] = np.sum(tones * values, axis=1) / np.sqrt(512)
            block = iq[window].astype(complex)
            np.testing.assert_allclose(block[:cp], block[-cp:], rtol=0, atol=1e-6)
            # Check every occupied RE, including DC, in signed-bin order.
            grid = np.fft.fftshift(np.fft.fft(block[cp:], norm="ortho"))
            np.testing.assert_array_equal(np.flatnonzero(abs(grid) > 1e-6) - 256, bins)
            np.testing.assert_allclose(grid[bins + 256], values, rtol=0, atol=1e-6)
            self.assertAlmostEqual(float(np.vdot(block[cp:], block[cp:]).real),
                                   len(bins), delta=2e-5)
        # Also covers unused symbols, absolute sample offsets, phase and CP energy.
        np.testing.assert_allclose(iq, expected, rtol=0, atol=1e-6)

    def test_prs(self):
        # 3600 MHz Point A relative to 3604.32 MHz TX or 3604.80 MHz RX.
        for receiver, first in ((False, -144), (True, -160)):
            with self.subTest(receiver=receiver):
                resources = {
                    symbol: (first + shift + 4 * np.arange(72), prs_qpsk(symbol))
                    for symbol, shift in enumerate((0, 2, 1, 3), start=4)
                }
                self.check_slot(slot_iq("prs", receiver=receiver), resources)
                if not receiver:
                    np.testing.assert_array_equal(slot_iq("prs"), slot_iq("prs", receiver=False))

    def test_srs(self):
        resources = {13: (np.arange(-144, 144, 2), srs_sequence())}
        for receiver in (False, True):
            with self.subTest(receiver=receiver):
                self.check_slot(slot_iq("srs", receiver=receiver), resources)
                if not receiver:
                    np.testing.assert_array_equal(slot_iq("srs"), slot_iq("srs", receiver=False))


if __name__ == "__main__":
    unittest.main()
