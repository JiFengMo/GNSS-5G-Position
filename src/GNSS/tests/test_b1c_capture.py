"""Exercise the finite recorder with the mock transport only. No UHD linkage."""
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import b1c_single as single

RECORDER, REPLAY = [Path(s).resolve() for s in sys.argv[1:]]
if RECORDER.name != "test_b1c_capture_transport":
    raise ValueError("Only the test transport may be used")


class CaptureTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.run_dir = self.root / "record one"
        self.run_dir.mkdir()
        self.config = self.run_dir / "config.f"
        self.profile = single.CONFIG.read_text(encoding="utf-8").replace("serial =", "serial = fractional")
        self.profile = self.profile.replace("prn_list = 1-63", "prn_list = 23")
        self.profile = self.profile.replace("= -8000", "= 0").replace("= 8000", "= 0")
        self.config.write_text(self.profile, encoding="utf-8")

    def test_capture_then_replay_and_detect_corruption(self):
        run = self.run_dir
        meta, job, digest = single.capture(RECORDER, run, .05)
        self.assertGreater(int(meta["first_tick"]), 2**53)
        self.assertEqual(meta["sample_rate_hz"], 4092000.0037)
        self.assertEqual(meta["gain_db"], job["gain_db"])
        self.assertEqual(int(meta["sample_count"]), 204600)
        self.assertEqual(int(meta["iq"]["near_full_scale_samples"]), 4)
        iq = run / "rx/iq.cf32"
        with iq.open("rb") as stream:
            self.assertEqual(struct.unpack("<ff", stream.read(8)), (-.125, -1.))
        original = {p: single.sha256(p) for p in run.rglob("*") if p.is_file()}
        analysis = self.root / "analysis one"
        analysis.mkdir()
        result = single.analyze(REPLAY, run, analysis, single.inspect(run))
        self.assertTrue(result["continuous"])
        self.assertEqual(result["sample_rate_hz"], meta["sample_rate_hz"])
        self.assertEqual(result["searched_prns"], [23])
        self.assertFalse(result["position_observed"])
        self.assertEqual(original, {p: single.sha256(p) for p in run.rglob("*") if p.is_file()})
        self.assertEqual(single.sha256(iq), digest)
        with iq.open("r+b") as stream:
            stream.write(b"\x01")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            single.inspect(run)

    def test_corrupt_ledger_independent_of_hash(self):
        run = self.run_dir
        single.capture(RECORDER, run, .04)
        ledger = run / "rx/blocks.csv"
        data = ledger.read_text().splitlines()
        for changed in (data[:-1], [data[0], data[2], data[1], *data[3:]], data + [data[-1]]):
            ledger.write_text("\n".join(changed) + "\n")
            with self.assertRaisesRegex(ValueError, "索引|时标"):
                single.verify(run, {name: single.sha256(run / name) for name in single.FILES})

    def test_interrupted_or_invalid_transport_does_not_publish(self):
        for fault in ("gap", "overflow", "timeout", "backward", "missing", "bad-rate"):
            with self.subTest(fault=fault):
                dest = self.root / fault
                result = subprocess.run([RECORDER, "--serial", fault, "--output-dir", dest, "--seconds", ".05"],
                                        capture_output=True, text=True, timeout=5)
                self.assertNotEqual(result.returncode, 0, result.stderr)
                self.assertFalse((dest / "capture.json").exists())

    def test_never_overwrite_existing_run(self):
        result = subprocess.run([RECORDER, "--output-dir", self.run_dir, "--seconds", ".02"],
                                capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(self.run_dir.iterdir()), [self.config])

    def test_zero_capture_fails_with_diagnostic(self):
        self.config.write_text(self.profile.replace("fractional", "zeros"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "全零"):
            single.capture(RECORDER, self.run_dir, .04)
        self.assertTrue((self.run_dir / "manifest.json").is_file())

    def test_static_check_and_invalid_parameters_do_not_spawn(self):
        with patch.object(single.subprocess, "Popen") as launch:
            for command in (["check"], [], ["capture", "nan"], ["capture", "-1"]):
                with patch.object(sys, "argv", ["b1c_single.py", *command]):
                    if "capture" in command:
                        with self.assertRaises(ValueError):
                            single.main()
                    else:
                        single.main()
            for old, new in (("internal", "external"), ("type=b200", "type=b200,serial=abc"),
                             ("1575420000", "1561098000"), ("gain_db = 42", "gain_db = nan"),
                             ("RX2", "unknown"), ("fractional", "x,bad")):
                self.config.write_text(self.profile.replace(old, new), encoding="utf-8")
                with self.assertRaises(ValueError):
                    single.settings(self.config)
            launch.assert_not_called()


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]], verbosity=2)
