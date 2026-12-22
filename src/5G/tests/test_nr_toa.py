"""Cross-profile and file round-trip tests. No radio or lab services."""
from contextlib import redirect_stderr, redirect_stdout
import csv
import io
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tools"))
import nr_toa as cli
from prs20 import paired_delay, ssb_view


class Profiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def run_cli(self, folder, *args):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return cli.main(["--out", str(self.root/folder), *map(str,args)])

    def test_bad_arguments(self):
        for args in (("--signal","srs","--backfill"), ("--signal","prs","--group",5),
                     ("--signal","srs","--bandwidth-mhz",30),
                     ("--signal","prs","--bandwidth-mhz",40,"--archive",self.root),
                     ("--signal","prs","--echo-phase",20)):
            with self.assertRaises(SystemExit):
                self.run_cli("bad",*args)
        self.assertFalse((self.root/"bad").exists())
        with self.assertRaises(ValueError):
            cli.local("//machine/share/file")

    def test_40_iq_roundtrip(self):
        opts = ("--signal","srs","--bandwidth-mhz",40)
        self.assertEqual(self.run_cli("sim",*opts,"--save-iq"),0)
        src = self.root/"sim"
        self.assertEqual(self.run_cli("again",*opts,"--input",src),0)
        for name in ("summary.json","estimates.csv"):
            self.assertEqual((src/name).read_bytes(), (self.root/"again"/name).read_bytes())
        self.assertEqual(self.run_cli("phase",*opts,"--input",src,"--group",5,"--method","phase"),0)
        r = cli.read(self.root/"phase"/"summary.json")
        self.assertEqual(list(r["methods"]), ["phase"])
        self.assertEqual(r["methods"]["phase"]["valid"],20)
        self.assertTrue(r["controls_passed"] and r["all_windows_valid"])
        with self.assertRaises(FileExistsError):
            self.run_cli("sim",*opts)
        with self.assertRaisesRegex(ValueError,"metadata"):
            cli.load_export(src,cli.get_profile(20),"srs")
        with (src/"capture.c16").open("r+b") as f:
            f.write(b"\x01")
        with self.assertRaisesRegex(ValueError,"hash"):
            cli.load_export(src,cli.get_profile(40),"srs")

    def test_local_recording_checks(self):
        # Small synthetic stand-in for a bundle supplied by a different capture program.
        from dataclasses import asdict
        p = cli.get_profile(40)
        iq = np.zeros((p.period,2),dtype="<i2")
        first = 2**54+5
        pos = p.predict+p.ssb_cp
        iq[pos:pos+p.span] = cli.prs_waveform.generate(104,.375)
        iq.tofile(self.root/"capture.c16")
        info = dict(schema=cli.SCHEMA, source="recorded", signal="prs", profile=asdict(p),
                    format="sc16_le", samples=len(iq), first_tick=first, tx_hz=p.fs, rx_hz=p.fs,
                    tx_session="example", rx_session="example", session="example",
                    blocks=[dict(tick=first,start=0,count=100),
                            dict(tick=first+100,start=100,count=len(iq)-100)],
                    anchors=[dict(sfn=4,ssb_sample=p.ssb_cp,tx_prs_cp_tick=first+pos)],
                    sha256=cli.digest(iq))
        cli.save(self.root/"input.json",info)
        raw, meta = cli.load_export(self.root,p,"prs")
        out=self.root/"analysis"
        out.mkdir()
        result=cli.analyze(raw,meta,out)
        self.assertTrue(result["all_windows_valid"])
        for method in result["methods"].values():
            self.assertAlmostEqual(method["raw_ns"]["median"], .375*1e9/p.fs, delta=.01)
            self.assertNotIn("rmse_ns", method)
        obs = dict(epoch="example",status="matched",tx_status="ok",pci=0,half_frame=0,
                   ssb_index=0,tx_tick=str(first+p.ssb_cp),tx_rate_hz=str(p.fs),sfn=4,raw_delay_ns=0.)
        self.assertEqual(paired_delay.summarize(cli.read(out/"detection/report.json"),
                                               [obs],"example")["paired"],1)
        for change in (dict(tx_session="other"), dict(samples=len(iq)-1), dict(tx_hz=30720000),
                       dict(simulation={}), dict(anchors=[dict(info["anchors"][0],tx_prs_cp_tick=first-1)])):
            with self.assertRaises(ValueError):
                cli.validate_recording(dict(info, **change),p,"prs")
        info["blocks"][1]["tick"] += 1
        with self.assertRaisesRegex(ValueError,"discontinuous"):
            cli.validate_recording(info,p,"prs")

    def test_resolution_and_no_fallback(self):
        for mhz in (20,40):
            folder = str(mhz)
            rc = self.run_cli(folder,"--signal","prs","--bandwidth-mhz",mhz,
                              "--echo-ns",40,"--echo-gain",.4)
            r=cli.read(self.root/folder/"summary.json")
            self.assertEqual((r["detected"], r["controls_passed"]),(100,True))
            self.assertEqual(rc,2 if mhz==20 else 0)
            self.assertEqual(r["methods"]["first"]["counts"],
                             {"unresolved":100} if mhz==20 else {"ok":100})
            with (self.root/folder/"estimates.csv").open(encoding="utf8") as f:
                rows=list(csv.DictReader(f))
            self.assertEqual(len(rows),100)
            if mhz==20:
                self.assertTrue(all(r["first_ns"]==r["first_relative_ns"]=="" for r in rows))
            else:
                self.assertLess(r["methods"]["first"]["max_abs_ns"],.1)

    def test_ssb_filter_and_fractional_time(self):
        p = cli.get_profile(40)
        self.assertEqual((p.predict,p.span,p.period,p.point_a_bin),(72408,6576,921600,-636))
        for mhz in (3.6,12.):
            t=np.arange(12288)
            z=1e4*np.exp(2j*np.pi*t*mhz/46.08)
            iq=np.rint(np.column_stack([z.real,z.imag])).astype("<i2")
            y=np.concatenate(list(ssb_view.chunks(iq,block=768,decimation=3)))
            ref=iq[::3] if mhz<5 else np.zeros_like(y)
            self.assertLessEqual(abs(y[32:-32]-ref[32:-32]).max(),2)
        for first in (18001,18002):
            f=ssb_view.make(iq,first,p.fs+.15,p.ssb_hz,self.root/str(first))
            m=dict(line.split("=") for line in f.with_suffix(".meta.txt").read_text().splitlines())
            self.assertEqual(int(m["ts_first"]),first//3)
            self.assertEqual(float(m["ts_first_frac"]),(first%3)/3)
            np.testing.assert_array_equal(np.fromfile(f,dtype="<i2").reshape(-1,2),y)


if __name__ == "__main__":
    unittest.main()
