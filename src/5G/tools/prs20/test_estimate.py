"""Independent OFDM fixture and tests for the two 20 MHz PRS widths, no radio."""
import csv
import json
from pathlib import Path
import statistics
import tempfile
import unittest

import numpy as np

if __package__:
    from . import estimate as e
else:
    import estimate as e


def _gold(seq, symbol):
    """TS 38.211 V17.10.0 §§5.2.1 and 7.4.1.7.2. Expand a full 51 RB grid."""
    seed = (1 << 10) * (43 + symbol) * (2*seq+1) + seq
    a = [1]+[0]*30
    b = [(seed >> i) & 1 for i in range(31)]
    for n in range(1600+306-31):
        a.append(a[n+3]^a[n])
        b.append(b[n+3]^b[n+2]^b[n+1]^b[n])
    chips = np.array([1-2*(x^y) for x,y in zip(a[1600:],b[1600:])])
    return chips[::2]+1j*chips[1::2]


def synthetic(rb, delay=0., seq=37):
    """Four sc16 PRS symbols at RX tuning. Delay is a signed shift in samples."""
    first, last, amp = {24:(39,111,260),48:(3,147,184)}[rb]
    symbols = []
    for symbol,offset in enumerate([0,2,1,3],4):
        # TX offsets are relative to Point A at bin -306. Tune 60 kHz lower.
        k = -306 + 4*np.arange(first,last) + offset + 2
        grid = np.zeros(1024,complex)
        grid[k] = amp*_gold(seq,symbol)[first:last]*np.exp(-2j*np.pi*k*delay/1024)
        x = np.fft.ifft(grid,norm="ortho")
        symbols.extend((x[-72:],x))
    x = np.concatenate(symbols)
    return np.rint(np.column_stack([x.real,x.imag])).astype("<i2")


def fixture(rb, delay=(.125,-.75), first=2**54+3):
    iq = np.zeros((614400*len(delay),2),dtype="<i2")
    anchors = []
    for i,d in enumerate(delay):
        pos = 10000+i*614400
        iq[pos+48272:pos+52656] = synthetic(rb,d)
        anchors.append(dict(sfn=(1022+2*i)%1024,ssb_sample=pos,
                            tx_prs_cp_tick=first+pos+48272-254))
    return iq,anchors,first


def awgn_comparison():
    """Single path, perfect SSB anchor. Identical noise realizations at both widths."""
    results = {}
    truth = .375
    for rb in (24,48):
        rng = np.random.default_rng(20261218)
        iq = synthetic(rb,truth)
        errors = []
        wrong = blank = 0
        for _ in range(100):
            # Real and imaginary noise std is 300 sc16 units, independently.
            noise = np.rint(rng.normal(0,300,(2,*iq.shape))).astype("<i2")
            m = e.detect(iq+noise[0],0,rb,37)
            wrong += e.detect(iq+noise[0],0,rb,38)["status"]=="ok"
            blank += e.detect(noise[1],0,rb,37)["status"]=="ok"
            if m["status"]=="ok":
                error = m["file_sample"] + m["residual_samples"] - truth
                errors.append(error*1e9/e.FS)
        results[rb] = dict(valid=len(errors), wrong=wrong, blank=blank,
                           mean_ns=statistics.mean(errors),sd_ns=statistics.stdev(errors))
    return results


class TestPRS20(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)

    def test_grid(self):
        self.assertEqual((e.SSB_CP,e.PRS_CP,e.PREDICT,e.SPAN),(2208,4400,48272,4384))
        for rb,edges in ((24,(-148,139)),(48,(-292,283))):
            bins,ref = e.reference(rb,37)
            self.assertEqual((bins.min(),bins.max()),edges)
            self.assertEqual(np.unique(bins).size,12*rb)
            iq = synthetic(rb)
            x = (iq[:,0]+1j*iq[:,1]).reshape(4,1096)
            np.testing.assert_array_equal(x[:,:72],x[:,-72:])
            y = np.fft.fft(x[:,72:],norm="ortho")
            amp = 260 if rb==24 else 184
            # sc16 rounds in time, where each component has a strict half-LSB
            # error bound. FFT bin errors may exceed one LSB after summation.
            target = np.zeros_like(y)
            target[np.arange(4)[:,None],bins%1024] = ref*amp*np.sqrt(2)
            error = np.fft.ifft(y-target,norm="ortho")
            self.assertLessEqual(float(abs(error.real).max()),.50000001)
            self.assertLessEqual(float(abs(error.imag).max()),.50000001)
            expected = 12*rb*2*amp**2
            self.assertAlmostEqual(float(np.sum(abs(y)**2))/expected,1,delta=.001)
            self.assertEqual(int((abs(y)>10).sum()),12*rb)

    def test_timing(self):
        for rb in (24,48):
            for d in (-15.5,-1.34,0.,.625,14.81):
                x = synthetic(rb,d)
                m = e.detect(x,0,rb,37)
                self.assertEqual(m["status"],"ok")
                self.assertAlmostEqual(m["file_sample"]+m["residual_samples"],d,delta=.002)
                self.assertGreater(m["quality"],.99)
                self.assertEqual(e.detect(x,0,rb,38)["status"],"rejected")
            self.assertEqual(e.detect(synthetic(rb,16.),0,rb,37)["reason"],"boundary_peak")

    def test_shifted_anchor_and_noise(self):
        for rb in (24,48):
            rng = np.random.default_rng(2048)
            x = synthetic(rb,.25)
            y = np.rint(rng.normal(0,3,size=(len(x)+40,2))).astype("<i2")
            y[20:-20] += x
            for prediction in (10,20,30):
                m = e.detect(y,prediction,rb,37)
                self.assertEqual(m["status"],"ok")
                self.assertAlmostEqual(m["file_sample"]+m["residual_samples"],20.25,delta=.01)

    def test_reject_ambiguous_and_blank(self):
        for rb in (24,48):
            x = synthetic(rb,7)+synthetic(rb,-7)
            self.assertEqual(e.detect(x,0,rb,37)["reason"],"ambiguous_peak")
            self.assertEqual(e.detect(x*0,0,rb,37)["reason"],"zero_comb_energy")
            self.assertEqual(e.detect(x,5,rb,37)["status"],"edge")

    def test_fixed_energy_awgn(self):
        # 288 × 2 × 260² and 576 × 2 × 184² differ by <0.2% on useful symbols.
        result = awgn_comparison()
        for record in result.values():
            self.assertEqual((record["valid"],record["wrong"],record["blank"]),(100,0,0))
            self.assertLess(abs(record["mean_ns"]),1.)
            self.assertLess(record["sd_ns"],5.)

    def test_wrap_fractional_ticks_and_files(self):
        fs = 30_720_000.023935355
        for rb in (24,48):
            x,anchors,first = fixture(rb)
            out = self.out / str(rb)
            r = e.analyze(x,anchors,rb,fs,first,out)
            self.assertEqual(r,json.loads((out/"report.json").read_text(encoding="utf8")))
            self.assertTrue(r["complete"])
            self.assertEqual(r["valid"],2)
            self.assertAlmostEqual(r["zero_ns"],254.125*1e9/fs,delta=.04)
            self.assertAlmostEqual(r["windows"][1]["relative_m"],-.875*299792458/fs,delta=.02)
            for name in ("windows","wrong_id","odd_frame"):
                with (out/(name+".csv")).open(encoding="utf8") as f:
                    self.assertEqual(len(list(csv.DictReader(f))),2)
            with self.assertRaises(FileExistsError):
                e.analyze(x,anchors,rb,fs,first,out)

    def test_actual_rates(self):
        x,a,first = fixture(48,(0.,),first=12345678)
        f = 30720000.25
        t = a[0]["tx_prs_cp_tick"]
        r = e.analyze(x,a,48,e.FS,first,self.out/"rates",tx_fs=f)
        self.assertAlmostEqual(r["zero_ns"],((t+254)/e.FS-t/f)*1e9,delta=.04)

    def test_backfill_before_file_and_sfn_wrap(self):
        for rb in (24,48):
            x,a,first = fixture(rb)
            cut = 54812
            a[0]["ssb_sample"] = None
            a[1]["ssb_sample"] -= cut
            r = e.analyze(x[cut:],a,rb,e.FS,first+cut,self.out/str(rb),first_anchor_backfill=True)
            self.assertEqual((r["valid"],r["ssb_matched"],r["backfill"]["anchor_sfn"]),(2,1,0))
            self.assertEqual((r["backfill"]["attempted"],r["backfill"]["valid"]),(1,1))
            self.assertTrue(r["complete"] and r["backfill"]["requires_future_ssb"])
            w = r["windows"][0]
            self.assertEqual((w["sfn"], w["ssb_sample"], w["prediction"]), (1022,None,"backfill"))
            self.assertEqual((w["predicted_ssb_sample"],w["predicted_file_sample"]),(-44812,3460))
            self.assertAlmostEqual(r["zero_ns"],254.125*1e9/e.FS,delta=.04)
            for c in r["controls"].values():
                self.assertEqual((c["attempted"], c["valid"]), (2,0))
                self.assertEqual(c["windows"][0]["predicted_file_sample"],3460+c["shift_samples"])

    def test_backfill_edges_and_missing_anchors(self):
        x,a,first = fixture(48,(0.,0.,0.))
        a[0]["ssb_sample"] = a[1]["ssb_sample"] = None
        for extra in (0,1):
            cut = 58272 + extra
            b = [*a[:2],dict(a[2],ssb_sample=a[2]["ssb_sample"]-cut)]
            # The last PRS is truncated by one sample.
            iq = x[cut:58272+2*614400+4383]
            r = e.analyze(iq,b,48,e.FS,first+cut,self.out/str(extra),first_anchor_backfill=True)
            self.assertEqual(r["counts"],dict(ok=2-extra,edge=1+extra))
            self.assertEqual(r["windows"][0]["predicted_file_sample"],-extra)
            self.assertEqual((r["backfill"]["before_anchor"],r["backfill"]["attempted"]),(2,2-extra))
        a[2]["ssb_sample"] = None
        r = e.analyze(x,a,48,e.FS,first,self.out/"none",first_anchor_backfill=True)
        self.assertEqual((r["counts"],r["attempted"],r["backfill"]["anchor_sfn"]),({"no_ssb":3},0,None))
        self.assertFalse(r["controls_passed"])
        for pos in (-1,len(x)):
            a[0]["ssb_sample"] = pos
            with self.assertRaises(ValueError):
                e.analyze(x,a,48,e.FS,first,self.out/"bad",first_anchor_backfill=True)

    def test_backfill_keeps_gates_and_negative_controls(self):
        x,a,first = fixture(48)
        a[0]["ssb_sample"] = None
        x[58272:62656] = synthetic(48,seq=38)
        x[365472:369856] = synthetic(48)
        r = e.analyze(x,a,48,e.FS,first,self.out/"controls",first_anchor_backfill=True)
        self.assertEqual((r["valid"],r["backfill"]["valid"]),(1,0))
        for c in r["controls"].values():
            self.assertEqual(c["valid"],1)
        self.assertFalse(r["complete"])
        r = e.analyze(x,a,48,e.FS,first+2000,self.out/"delay",first_anchor_backfill=True)
        self.assertEqual(r["reasons"]["outside_short_path_window"],1)

    def test_no_anchor_or_failed_control(self):
        x,a,first = fixture(24)
        a[1]["ssb_sample"] = None
        x[10000+48272+307200:10000+52656+307200] = synthetic(24)
        r = e.analyze(x,a,24,e.FS,first,self.out/"false")
        self.assertEqual(r["counts"],dict(ok=1,no_ssb=1))
        self.assertEqual(r["controls"]["odd_frame"]["valid"],1)
        self.assertFalse(r["complete"])
        r = e.analyze(x*0,a,24,e.FS,first,self.out/"blank")
        self.assertIsNone(r["zero_ns"])
        self.assertFalse(r["complete"])

    def test_bad_schedule_and_wrong_profile(self):
        x,a,first = fixture(48)
        for items,rb,fs,start in (([a[0],a[0]],48,e.FS,first),(a,48,e.FS//2,first),
                                   (a,36,e.FS,first),(a,24,e.FS,1.5),([],24,e.FS,first)):
            with self.assertRaises(ValueError):
                e.analyze(x,items,rb,fs,start,self.out/"invalid")
        r = e.analyze(x,a,48,e.FS,first+2000,self.out/"bad_tick")
        self.assertEqual(r["reasons"],{"outside_short_path_window":2})
        self.assertFalse(r["complete"])


if __name__=="__main__":
    unittest.main()
