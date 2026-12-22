"""File contract, independent time arithmetic and negative controls for the 24-RB link."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

if not importlib.util.find_spec("numpy"):
    sys.exit(77)
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tools"))
import nr_sounding as rx
import sounding_loopback as sim


class Link(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.tx = self.path/"tx"
        self.d = self.path/"burst"
        self.ref = self.path/"ref"
        rx.export(self.tx)
        sim.generate(self.d, self.tx, "target", 32, bias=2.25, seed=1)
        sim.generate(self.ref, self.tx, "reference", 2)
        self.file = self.d/"events.json"

    def test_time_reference(self):
        (self.d/"truth.json").unlink()
        meta = json.loads(self.file.read_text())
        self.assertEqual(meta["prs"]["tx"]["slot"], 3)
        self.assertEqual(meta["srs"]["tx"]["slot"], 8)
        self.assertEqual(rx.cp_start("prs"), 2200)
        self.assertEqual(rx.cp_start("srs"), 7132)
        self.assertGreater(int(meta["prs"]["rx"]["first_sample"]), 2**53)
        zero = rx.analyze(self.ref)
        self.assertNotIn("distance_m", zero)
        val = rx.analyze(self.d, zero=zero)
        self.assertNotIn("distance_m", val)
        expected = 32/.299792458
        step = 1e9/15360000.011967678
        self.assertAlmostEqual(val["raw_ns"]["prs"], expected+127.625*step, delta=.05)
        self.assertAlmostEqual(val["raw_ns"]["srs"], expected+102.375*step, delta=.05)
        self.assertAlmostEqual(val["distance_change_m"], 30, delta=.01)
        cal = rx.analyze(self.d, zero=zero, reference_ns=2/.299792458)
        self.assertAlmostEqual(cal["distance_m"], 32, delta=.01)
        with self.assertRaises(ValueError):
            rx.analyze(self.d, reference_ns=0)
        for wrong in (dict(zero, setup="other"), dict(zero, epoch="target"),
                      dict(zero, kind="recording"), dict(zero, profile="stale")):
            with self.assertRaises(ValueError):
                rx.analyze(self.d, zero=wrong)

    def test_reject_bad_event(self):
        raw = self.file.read_text()
        changes = [("prs","tx","muted",True), ("prs","tx","slot",8), ("prs","rx","sfn",3),
                   ("prs","tx","slot_start_tick","0"), ("srs","rx","node","sim-ue"),
                   ("srs","tx","status","partial"), ("srs","tx","sent_samples",7679),
                   ("srs","rx","continuous",False), ("srs","rx","epoch","old"),
                   ("prs","rx","predicted_cp",20), ("prs","rx","rate_hz",30720000),
                   ("prs","rx","first_frac",1), ("prs","rx","center_hz",3604320000),
                   ("prs","rx","sha256","stale"), ("prs","tx","signal","srs")]
        for name, side, field, val in changes:
            obj = json.loads(raw)
            obj[name][side][field] = val
            sim.write(self.file,obj)
            with self.subTest(field=field), self.assertRaises(ValueError):
                rx.analyze(self.d)
        obj = json.loads(raw)
        for side in ("tx","rx"):
            obj["srs"][side]["sfn"] = 304
        sim.write(self.file,obj)
        with self.assertRaises(ValueError):
            rx.analyze(self.d)
        obj = json.loads(raw)
        for field in ("slot_start_tick", "cp_tick"):
            obj["srs"]["tx"][field] = str(int(obj["srs"]["tx"][field])+30)
        sim.write(self.file, obj)
        with self.assertRaisesRegex(ValueError,"spacing"):
            rx.analyze(self.d)
        obj = json.loads(raw)
        obj.update(kind="recording",pps=dict(epoch="target",clock_source="external",
                   time_source="external",ref_locked=True,labels_checked=12,max_pair_difference_ticks=2))
        sim.write(self.file, obj)
        with self.assertRaisesRegex(ValueError,"PPS"):
            rx.analyze(self.d)

    def test_stronger_delayed_copy_is_not_a_range(self):
        # A false lock on the delayed peak would move the result by ~107 m.
        for k in (0, 3, 7, 16):
            delayed = self.path/f"echo-{k}"
            sim.generate(delayed, self.tx, "echo", 3+(k*13.137)%80, bias=3.5*np.sin(1+k),
                         seed=20261220+k, snr=20., echo=(5.5, 1.4))
            with self.assertRaises(rx.NoDetection):
                rx.analyze(delayed)

    def test_noise_and_ambiguity(self):
        rng = np.random.default_rng(21)
        for signal in ("prs","srs"):
            for _ in range(10):
                noise = rng.standard_normal(4096) + 1j*rng.standard_normal(4096)
                with self.assertRaises(rx.NoDetection):
                    rx.acquire(signal,noise,512)
            # Equal, separated copies must not be reported as a unique path.
            buf = np.pad(rx.slot_iq(signal,receiver=True),(512,512))
            with self.assertRaises(rx.NoDetection):
                rx.acquire(signal,buf+np.roll(buf,50),512+rx.cp_start(signal))
            with self.assertRaises(rx.NoDetection):
                rx.acquire(signal,np.zeros_like(buf),512+rx.cp_start(signal))


if __name__=="__main__":
    unittest.main()
