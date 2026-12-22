"""Run the offline summary over both measurement schemas, including grouped UL."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest
import numpy as np
from test_estimate import synthetic
import estimate as dl
import compare

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/'srs_ul20'))
import estimate_ul as ul


def save(path, data):
    path.write_text(json.dumps(data, allow_nan=False),encoding="utf8")


class Comparison(unittest.TestCase):
    def test_summary(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            iq = np.zeros((ul.u.SAMPLES,2),dtype="<i2")
            for rb in (24,48):
                d = root/f"dl{rb}"
                s = root/f"ul{rb}"
                s.mkdir()
                a = [dict(sfn=2*i,ssb_sample=1024+i*dl.PERIOD,tx_prs_cp_tick=1024+i*dl.PERIOD+dl.PREDICT)
                     for i in range(3)]
                iq.fill(0)
                for i,anchor in enumerate(a):
                    start=anchor["tx_prs_cp_tick"]
                    iq[start:start+dl.SPAN]=synthetic(rb,.125*i)
                info = dl.analyze(iq,a,rb,dl.FS,0,d/"prs")
                save(d/"summary.json",dict(session=f"dl{rb}",rb=rb,prs_report_sha256=compare.digest(d/"prs/report.json"),
                                           prs=dict(valid=info["valid"]),samples=len(iq),max_pair_difference_ticks=0))
                iq.fill(0)
                wave = ul.waveform(rb)
                for i,t in enumerate(ul.u.TICKS):
                    offset = t-ul.u.START+252+i%2
                    iq[offset:offset+len(wave)] = wave
                for n,filename in [(1,"report.json"),(5,"grouped.json")]:
                    r = ul.analyze(iq,ul.u.START,dl.FS,ul.u.TICKS,dl.FS,rb,group=n)
                    r.update(session=f"ul{rb}",pps_delta_ticks=0,sha256={})
                    if n==5:
                        r["single_sha256"] = compare.digest(s/"report.json")
                    save(s/filename,r)
            subprocess.run([sys.executable,"-B",HERE/"compare.py","--prs",root/"dl24",root/"dl48",
                            "--srs",root/"ul24",root/"ul48","--out",root/"summary"],check=True)
            report = compare.read(root/"summary/summary.json")
            self.assertEqual(len(report["rows"]),6)
            self.assertEqual(len(report["comparison"]),3)
            self.assertTrue(all(r["complete"] and r["controls_ok"] for r in report["rows"]))
            report["rows"][0]["controls_ok"]=False
            self.assertIsNone(compare.compare(report["rows"])[0]["sd_ratio_48_over_24"])


if __name__=="__main__":
    unittest.main()
