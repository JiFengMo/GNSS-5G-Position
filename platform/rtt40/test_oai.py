"""Fake OAI file-radio exports only. No external generator or device."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

from common import CP, PERIOD, PROFILE, RATE, sha
from oai import COMMIT, SLOT, load_prs
from pilots import waveform


class ExportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.path = root / "waveform.json"
        self.index = root / "slots.csv"
        self.wave = root / "wave.c16"
        self.pilot = waveform("prs")

    def export(self, periods=1, delta=0):
        rows = ["index,sfn,slot,virtual_tick,samples,peak"]
        iq = np.zeros((PERIOD, 2), "<i2")
        iq[0] = (512, 16)
        pos = CP["prs"] + delta
        iq[pos:pos + len(self.pilot)] = self.pilot
        peaks = abs(iq.astype(np.int32)).reshape(40, -1).max(axis=1)
        with self.wave.open("wb") as out:
            for j in range(periods):
                out.write(iq.tobytes())
                iq *= -1
                for slot, power in enumerate(peaks):
                    n = j * 40 + slot
                    rows.append(f"{n},{(1022 + n // 20) % 1024},{n % 20},{123 + n * SLOT},{SLOT},{power}")
        self.index.write_bytes(("\n".join(rows) + "\n").encode())
        self.cfg = dict(schema="toa-lab-oai-wave/v1", format="sc16_le", commit=COMMIT,
                        generator=dict(schema="toa-lab-oai-build/v1", commit=COMMIT),
                        profile="prs40", sample_rate_hz=RATE, tx_center_hz=PROFILE["center_hz"],
                        periods=periods, first_sfn=1022, peak=int(peaks.max()), is_full_cycle=False,
                        bytes=str(self.wave.stat().st_size), slots_sha256=sha(self.index),
                        wave_sha256=sha(self.wave))
        self.update()

    def update(self, **changes):
        self.path.write_text(json.dumps(self.cfg | changes), encoding="utf8")

    def test_extract_only_first_pilot_across_sfn_wrap(self):
        self.export(periods=2)
        pilot, source = load_prs(self.path)
        np.testing.assert_array_equal(pilot, self.pilot)
        self.assertEqual(pilot.shape, (6576, 2))
        self.assertEqual(pilot.dtype, np.dtype("<i2"))
        self.assertEqual(source["manifest_sha256"], sha(self.path))
        self.assertEqual(source["wave_sha256"], sha(self.wave))
        self.assertEqual(source["slots_sha256"], sha(self.index))
        self.assertEqual(source["pilot_sha256"], hashlib.sha256(self.pilot.tobytes()).hexdigest())
        self.assertLess(abs(source["selfcheck_offset_samples"]), .001)
        json.dumps(source, allow_nan=False)

    def test_manifest_and_index(self):
        self.export()
        for case in (dict(profile="prs20"), dict(commit="other"), dict(periods=513),
                     dict(periods=0), dict(first_sfn=1), dict(tx_center_hz=3604860000),
                     dict(generator=dict(schema="toa-lab-oai-build/v1", commit="other"))):
            self.update(**case)
            with self.subTest(case=case), self.assertRaises(ValueError):
                load_prs(self.path)
        self.update()
        self.index.write_bytes(self.index.read_bytes().replace(b",123,", b",124,", 1))
        with self.assertRaisesRegex(ValueError, "slot digest"):
            load_prs(self.path)
        self.update(slots_sha256=sha(self.index))
        with self.assertRaisesRegex(ValueError, "unexpected OAI slot"):
            load_prs(self.path)

    def test_later_waveform_damage(self):
        self.export(periods=2)
        with self.wave.open("r+b") as f:
            f.seek(PERIOD * 4 + 2)
            f.write(b"\x20\x00")
        with self.assertRaisesRegex(ValueError, "wave digest"):
            load_prs(self.path)

    def test_shifted_and_unrelated_pilot(self):
        self.export(delta=4)
        with self.assertRaisesRegex(ValueError, "CP position"):
            load_prs(self.path)
        self.pilot = np.random.default_rng(20261222).integers(-128, 128, self.pilot.shape, dtype="<i2")
        self.export()
        with self.assertRaisesRegex(ValueError, "self-check"):
            load_prs(self.path)


if __name__ == "__main__":
    unittest.main()
