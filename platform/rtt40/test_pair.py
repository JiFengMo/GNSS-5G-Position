"""Integration and negative tests. No device access or external processes except local offline CLI."""
import csv
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from common import CP, PERIOD, PRE, RATE, RX, TX, read, save
from marker import identity, marker, make_burst
from pilots import waveform
from records import record, plan
from simulator import simulate, channel, validate
from solver import join_offset, pair, solve
import numpy as np

HERE = Path(__file__).resolve().parent


def results(folder):
    with (folder/"windows.csv").open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


class PairTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = p = Path(temp.name)
        self.bs, self.ue, self.out = p/"bs", p/"ue", p/"out"
        self.s = read(HERE/"scenes/clean.json")
        for role in TX:
            self.s[role]["cycles"] = 5

    def record_pair(self):
        simulate(self.s, "base", self.bs)
        simulate(self.s, "terminal", self.ue)

    def test_moved_logs_separate_processes(self):
        def cli(cwd, *args):
            subprocess.run([sys.executable, "-B", "-X", "utf8", str(HERE/"rtt40.py"), *args],
                           cwd=cwd, check=True, capture_output=True, timeout=60)

        self.s["base"]["cycles"] = 58
        self.s["terminal"]["start_s"] = 1
        self.s["terminal"]["offset_ns"] = -1840.
        self.s["base"]["offset_ns"] = 2360.
        for role, dest in (("terminal", self.ue), ("base", self.bs)):
            # Destroy each simulator's working directory before starting the next one.
            with tempfile.TemporaryDirectory() as folder:
                save(Path(folder)/"scene.json", self.s)
                cli(folder, "simulate", "--role", role, "--scenario", "scene.json", "--out", "record")
                shutil.copytree(Path(folder)/"record", dest)
            for field in ("distance_m", "start_s", "speed_mps", "offset_ns", "ppm"):
                self.assertNotIn(field, read(dest/"rtt-plan.json"))
        cli(self.path, "solve", "--terminal", "ue", "--base", "bs", "--out", "out")
        report = read(self.out/"report.json")
        self.assertEqual((58, 50, 5, 5), tuple(report[k] for k in
                          ("planned", "offset_cycles", "overlap", "valid")))
        self.assertAlmostEqual(report["median_raw_m"], 12., delta=.002)
        row = results(self.out)[50]
        self.assertEqual(row["terminal_index"], "0")
        self.assertLess(float(row["dl_grid_ns"]), -4100.)
        self.assertGreater(float(row["ul_grid_ns"]), 4200.)

    def test_earlier_terminal_and_static_reference(self):
        self.s["terminal"]["cycles"] = 56
        self.s["base"]["start_s"] = 1
        self.s.update(dl_hw_ns=22, ul_hw_ns=78, speed_mps=10, hold_s=.04, distance_m=1.)
        self.record_pair()
        report = solve(self.bs, self.ue, self.out, (0, 2, 1.))
        self.assertEqual((-50, 5), (report["offset_cycles"], report["valid"]))
        rows = results(self.out)
        self.assertAlmostEqual(float(rows[0]["raw_m"]), 1.+.299792458*50, delta=.002)
        self.assertAlmostEqual(float(rows[-1]["calibrated_m"]),
                               1.+10*(.04+(75720+205716)/2/46080000), delta=.002)

    def test_reject_gaps_and_corrupt_markers(self):
        self.s["base"].update(bad_tag=[0], no_ack=[2])
        self.s["terminal"].update(gap=[1], mute=[3])
        self.record_pair()
        report = solve(self.bs, self.ue, self.out)
        self.assertEqual((5, 4, 1), (report["overlap"], report["searched"], report["valid"]))
        rows = results(self.out)
        for i, why in enumerate(("tag_corrupt", "rx_gap", "base_no_ack", "terminal_no_ack", "ok")):
            self.assertIn(why, rows[i]["status"])
            self.assertEqual(bool(rows[i]["raw_m"]), i == 4)
        with self.assertRaisesRegex(ValueError, "reference"):
            solve(self.bs, self.ue, self.path/"fail", (0, 5, 1.))
        self.assertFalse((self.path/"fail").exists())

    def test_unresolved_no_overlap(self):
        self.s["terminal"]["start_s"] = 1
        self.record_pair()
        report = solve(self.bs, self.ue, self.out)
        self.assertEqual((None, 0, "unresolved"),
                         (report["offset_cycles"], report["valid"], report["status"]))
        self.assertIsNone(report["median_raw_m"])

    def test_no_mutual_pair(self):
        self.s["base"]["gap"] = list(range(5))
        self.record_pair()
        report = solve(self.bs, self.ue, self.out)
        self.assertEqual((5, 0, 0, "no_valid_pairs"), (report["overlap"], report["searched"],
                                                        report["valid"], report["status"]))

    def test_seal_and_collision(self):
        self.record_pair()
        with self.assertRaisesRegex(ValueError, "swapped"):
            solve(self.ue, self.bs, self.out)
        with self.assertRaisesRegex(ValueError, "outside"):
            solve(self.bs, self.ue, self.bs/"inside")
        with self.assertRaises(FileExistsError):
            simulate(self.s, "base", self.bs)
        solve(self.bs, self.ue, self.out)
        with self.assertRaises(FileExistsError):
            solve(self.bs, self.ue, self.out)
        with (self.ue/"rx.c16").open("r+b") as f:
            f.write(b"invalid")
        with self.assertRaisesRegex(ValueError, "changed"):
            solve(self.bs, self.ue, self.path/"again")

    def test_incomplete_capture_rejected(self):
        p = plan("lost", "base", "1"*32, 1)
        with self.assertRaisesRegex(ValueError, "short"):
            record(self.bs, p, waveform("prs"), lambda *args: None)
        self.assertTrue((self.bs/"incomplete.json").exists())
        self.assertFalse((self.bs/"capture.json").exists())

    def test_stale_trial(self):
        simulate(self.s, "base", self.bs)
        self.s["distance_m"] += .5
        simulate(self.s, "terminal", self.ue)
        with self.assertRaisesRegex(ValueError, "different simulations"):
            solve(self.bs, self.ue, self.out)

    def test_local_differences_and_negative_values(self):
        # Large, unrelated time origins and different sample rates.
        base = SimpleNamespace(rate=46080000.25)
        term = SimpleNamespace(rate=46079999.75)
        b = dict(tx_cp_tick=2**58, rx_tick=2**58+130000, rx_frac=-.125)
        t = dict(tx_cp_tick=2**60+130000, rx_tick=2**60, rx_frac=.0625)
        out = pair(base, term, b, t)
        self.assertLess(out["raw_m"], 0.)
        self.assertAlmostEqual(out["rtt_ns"],
            ((130000-.125)/base.rate - (130000-.0625)/term.rate)*1e9, delta=1e-8)

    def test_reject_unstable_mapping(self):
        obs = lambda i, j: dict(index=i, peer_index=j, status="ok")
        self.assertEqual(join_offset([obs(0, 0), obs(1, 0)], [obs(0, 0)])[1], "ambiguous")
        self.assertEqual(join_offset([obs(1, 0)], [obs(0, 1)])[1], "off_pps_grid")

    def test_fresh_run_ids_and_shifted_rx_start(self):
        # Synthesize the interface to record() without using simulator metadata to pair.
        rng = np.random.default_rng(34)
        ids = {"base": "1"*32, "terminal": "2"*32}
        for role, other, dest in (("base", "terminal", self.bs), ("terminal", "base", self.ue)):
            p = plan("two", role, ids[role], 3, simulation_id="3"*64)

            def emit_all(ready, burst, emit):
                origin = (17 if role == "base" else 99)*RATE
                ready(dict(serial=role, rate_hz=RATE, origin_tick=origin,
                           pps_ticks=[origin-RATE, origin], tx_db=0, rx_db=0))
                for i in range(3):
                    peer_key = identity("two", other, ids[other])
                    tag = marker(peer_key, i)
                    shift = 1 if i == 0 else -1
                    tx = make_burst(RX[role], waveform(RX[role]), tag)
                    raw = channel(tx, 3.125-shift, rng, 0)
                    anchor = origin+i*PERIOD
                    emit(i, anchor+CP[TX[role]], anchor+CP[RX[role]]-PRE+shift, raw, True)
            record(dest, p, waveform(TX[role]), emit_all)
        report = solve(self.bs, self.ue, self.out)
        self.assertEqual(report["valid"], 3)
        for row in results(self.out):
            self.assertAlmostEqual(float(row["rtt_ns"]), 6.25e9/RATE, delta=.01)

    def test_reject_disguised_run(self):
        # Valid pilot and CRC, but a burst from a different run with the same trial name.
        old = identity(self.s["trial"], "terminal", "4"*32)
        with patch("simulator.identity", return_value=old):
            simulate(self.s, "base", self.bs)
        simulate(self.s, "terminal", self.ue)
        report = solve(self.bs, self.ue, self.out)
        self.assertEqual(report["base_rx"]["reasons"], {"foreign_transmitter": 5})
        self.assertEqual((report["status"], report["valid"]), ("inconsistent_identity", 0))

    def test_offline_does_not_need_uhd_network_or_remote_control(self):
        with patch.dict(sys.modules, {"uhd": None, "radio": None}), \
                patch("socket.socket", side_effect=AssertionError("network")), \
                patch("subprocess.Popen", side_effect=AssertionError("subprocess")):
            self.record_pair()
            self.assertEqual(solve(self.bs, self.ue, self.out)["valid"], 5)

    def test_unarmed_refusal(self):
        from rtt40 import capture, parser
        a = parser().parse_args(["capture", "--serial", "MOCK", "--trial", "test",
                                 "--role", "terminal", "--tx-db", "0", "--rx-db", "0",
                                 "--cycles", "1", "--out", str(self.ue)])
        with patch.dict(sys.modules, {"uhd": None, "radio": None}):
            with self.assertRaisesRegex(ValueError, "not armed"):
                capture(a)
        self.assertFalse(self.ue.exists())

    def test_invalid_scenarios(self):
        for field, value in (("distance_m", float("inf")), ("noise_rms", -1), ("typo", 3)):
            with self.assertRaises(ValueError):
                validate(self.s | {field: value})
        for field, value in (("cycles", 1501), ("start_s", .5), ("gap", [5]), ("mute", [1, 1])):
            with self.assertRaises(ValueError):
                validate(self.s | {"base": self.s["base"] | {field: value}})


if __name__ == "__main__":
    unittest.main()
