"""Offline guard, frequency-grid and demodulation checks for the C mapper."""
import unittest

import numpy as np

if __package__:
    from . import check_grid as cg
else:
    import check_grid as cg


def vector(mhz):
    grid = cg.reference(mhz)[3]
    return [f"{l} {k} {int(grid[l,k].real)} {int(grid[l,k].imag)}"
            for l, k in zip(*np.nonzero(grid))]


class TestWideGrid(unittest.TestCase):
    def test_native_mapper(self):
        try:
            cc = cg.compiler()
        except FileNotFoundError as exc:
            self.skipTest(str(exc))
        a, b = cg.check(cc)
        self.assertEqual((a["re"], b["re"]), (576, 1248))
        self.assertLess(abs(a["useful_rms"]/b["useful_rms"]-1), .001)

    def test_signed_tx_grid_and_retuning(self):
        for mhz, nfft, q, lo, hi in ((20, 1024, 184, -294, 281), (40, 1536, 153, -624, 623)):
            lines = vector(mhz)
            ref = cg.verify(mhz, lines)
            self.assertEqual((ref["nfft"], ref["q"]), (nfft, q))
            self.assertLess(abs(ref["peak_samples"]), .002)
            signed = []
            for line in lines:
                symbol, k, i, j = map(int, line.split())
                self.assertEqual((abs(i), abs(j)), (q, q))
                signed.append((k+nfft//2) % nfft - nfft//2)
                self.assertEqual((signed[-1]-lo) % 4, (0, 2, 1, 3)[symbol-4])
            self.assertEqual(sorted(signed), list(range(lo, hi+1)))

    def test_reject_corrupted_vectors(self):
        for mhz in (20, 40):
            good = vector(mhz)
            s, k, i, j = map(int, good[0].split())
            with self.assertRaises(ValueError):
                cg.verify(mhz, good + [good[0]])
            with self.assertRaises(AssertionError):
                cg.verify(mhz, good[:-1])
            with self.assertRaises(AssertionError):
                cg.verify(mhz, [f"{s} {k} {-i} {j}", *good[1:]])


if __name__ == "__main__":
    unittest.main()
