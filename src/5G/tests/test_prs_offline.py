"""Independent chronological bit arrays and time-domain synthesis for PRS."""
from pathlib import Path
import json
import math
import importlib.util
import subprocess
import sys
import tempfile
import unittest
if importlib.util.find_spec("numpy") is None:
    print("Offline PRS tests require NumPy")
    sys.exit(77)

import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import prs_one_way as prs

FS=15360000
BASE=1_987_654_321*FS
CP=25240


def schedule():
    identity=dict(sequence_id=37,resource_id=2,resource_set=3,trp=7,frequency_layer=0,
                  first_symbol=4,start_rb=8,num_rb=24,comb_offset=0,point_a_bin=-240,
                  tx_rate_hz=FS*2,rx_rate_hz=FS)
    event=dict(epoch="run1",slot=3,rx_cp_index=CP,tx_tick=(BASE+CP)*2,
               resource_id=2,tx_status="ok",continuous=True,muted=False,occasion=0,repetition=0)
    return dict(profile=dict(identity,epoch="run1",rx_first_tick=BASE,setup_id="prs1",
                             radius_samples=14,min_coherence=.45,min_peak_ratio=2.0),
                events=[event],calibration=dict(profile=identity,setup_id="prs1",fixed_delay_ns="80"))


def waveform(delay):
    # TS 38.211 section 5.2.1, independently expand each shift register
    # from the four known c_init values, skipping 24 QPSK symbols before RB 8.
    samples=np.zeros(CP+4*548,dtype="<c8")
    for j,(init,shift) in enumerate(zip((3609637,3686437,3763237,3840037),(0,2,1,3))):
        x=[1]+[0]*30
        y=[(init>>i)&1 for i in range(31)]
        for n in range(1800):
            x.append(x[n]^x[n+3])
            y.append(y[n]^y[n+1]^y[n+2]^y[n+3])
        b=[1-2*(a^d) for a,d in zip(x[1648:1792],y[1648:1792])]
        refs=np.array([complex(i,q) for i,q in zip(b[::2],b[1::2])])/math.sqrt(2)
        bins=np.arange(-144+shift,144,4)
        grid=np.zeros(512,dtype=complex)
        grid[bins%512]=refs*np.exp(-2j*np.pi*bins*delay/512+0.7j*j)
        iq=np.fft.ifft(grid)
        pos=CP+j*548
        samples[pos:pos+548]=np.r_[iq[-36:],iq]
    return samples


class TestResource(unittest.TestCase):
    def test_fractional_and_negative_offsets(self):
        p=schedule()
        for delay in (-3.4,0,2.7648,6.25):
            result,quality=prs.estimate(waveform(delay),p["profile"],p["events"][0])
            self.assertAlmostEqual(result,delay,delta=.001)
            self.assertGreater(quality,.99)

    def test_independent_reference(self):
        p=schedule()
        del p["calibration"]
        p["reference_delay_ns"]=50
        ref=prs.report(waveform(1.9968),p)
        self.assertNotIn("observations",ref)
        check=schedule()
        check["calibration"]=ref["calibration"]
        r=prs.report(waveform(2.7648),check)
        self.assertAlmostEqual(r["observations"][0]["distance_m"],29.9792458,delta=.02)
        with self.assertRaises(ValueError):
            prs.report(waveform(2.7648),dict(check,reference_delay_ns=50))
        check["events"]*=2
        with self.assertRaises(ValueError):
            prs.report(waveform(2.7648),check)

    def test_rejected(self):
        iq=waveform(1)
        for changes in (dict(muted=True),dict(continuous=False),dict(epoch="old"),
                        dict(resource_id=5),dict(tx_status="short_send"),dict(slot=1)):
            p=schedule()
            p["events"][0].update(changes)
            with self.assertRaises(ValueError):
                prs.report(iq,p)
        for signal in (iq*0, iq[:-1], waveform(14), waveform(-6)+waveform(6)):
            with self.assertRaises(ValueError):
                prs.report(signal,schedule())
        p=schedule()
        p["profile"]["sequence_id"]=39
        with self.assertRaises(ValueError):
            prs.report(iq,p)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as temp:
            cfg=Path(temp)/"schedule.json"
            cfg.write_text(json.dumps(schedule()))
            path=Path(temp)/"window.cf32"
            waveform(2.7648).tofile(path)
            result=json.loads(subprocess.check_output([sys.executable,prs.__file__,"--iq",str(path),
                                                     "--schedule",str(cfg)]))
            row=result["observations"][0]
            self.assertEqual(row["status"],"ok")
            self.assertAlmostEqual(row["distance_m"],29.9792458,delta=.01)
            self.assertGreater(int(row["rx_tick"]),2**53)
            print("Synthetic PRS raw ns, corrected m:",row["raw_delay_ns"],row["distance_m"])


if __name__=="__main__":
    unittest.main()
