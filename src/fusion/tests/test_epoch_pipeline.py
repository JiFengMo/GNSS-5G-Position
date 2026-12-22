"""BDS position fixture -> exported observables -> calibrated NR -> C WLS.

All clock anchors and all NR signals here are synthetic. No UHD dependency.
"""
import copy
import csv
from fractions import Fraction
import gzip
import importlib.util
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

if importlib.util.find_spec("numpy") is None:
    print("Epoch pipeline tests require NumPy")
    sys.exit(77)

SRC = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(SRC/"fusion/tools"),str(SRC/"5G/tools"),str(SRC/"5G/tests")]
import fuse_epochs as bridge
import ssb_one_way as ssb
from test_prs_offline import schedule, waveform, prs, CP, BASE, FS
from test_oai_toa_bench import replay_fixture, PPS_DEVICE, TICK_NS

NS = 10**9
RATE = 18000000
SAMPLE = 78298943
POS = [-1286600.7795807312,-4721052.1772395177,4079865.3644353426]
DISTANCE = 29.9792458
FIXTURE = SRC/"GNSS/tests/data/b1c_position_matlab.json.gz"


def config():
    # Common edge at BASE. The offset to the BDS test epoch is 29,578 BDS ticks.
    return dict(bds_rate_hz=RATE,bds_sigma_m=2,initial_ecef_m=[POS[0]+3,POS[1]-2,POS[2]+1],
                anchor_id=7,anchor_ecef_m=[POS[0]-DISTANCE+1,*POS[1:]],lever_ecef_m=[1,0,0],
                max_epoch_gap_ns=1000000,motion_budget_m=.2,speed_bound_mps=20,max_range_m=500,
                max_condition=10000,troposphere="saved",huber_sigma=0,
                clock=dict(epoch="run1",verified=True,continuous=True,
                           bds_sample=SAMPLE-29578,end_bds_sample=SAMPLE-29578+18*RATE,
                           rx_tick=BASE,end_rx_tick=BASE+18*FS,rx_rate_hz=FS,
                           rx_minus_bds_path_ns=0,alignment_uncertainty_ns=500),
                signals=dict(SSB=dict(setup_id="ssb1",valid=True,sigma_m=2,expected_bias_ns=80,
                            profile=dict(pci=84,ssb_index=0,tx_rate_hz=str(2*FS),rx_rate_hz=str(FS))),
                             PRS=dict(setup_id="prs1",valid=True,sigma_m=1,expected_bias_ns=80,
                                      profile=schedule()["calibration"]["profile"])))


def make_ssb(root, delay=180):
    def capture(epoch, delay, args):
        tx,rx=root/(epoch+".csv"),root/(epoch+".log")
        tx.write_text("epoch,pci,sfn,half_frame,ssb_index,tx_tick,tx_rate_hz,status\n"
                      f"{epoch},84,6,0,0,{2*(BASE+CP)},{2*FS},ok\n",encoding="ascii")
        ticks=Fraction(delay*FS,NS)
        rx.write_text(f"toa_rx: epoch={epoch} pci=84 sfn=6 half_frame=0 ssb_index=0 "
                      f"rx_tick={BASE+CP+int(ticks)} rx_frac={ticks%1} rx_rate_hz={FS}\n")
        return json.loads(subprocess.check_output([sys.executable,ssb.__file__,"--rx",str(rx),
                "--tx",str(tx),"--setup-id","ssb1",*args]))
    calibration=capture("independent",130,["--reference-delay-ns","50"])
    path=root/"cal.json"
    path.write_text(json.dumps(calibration))
    return capture("run1",delay,["--calibration",str(path)])


def fixture(root, allowed=None):
    data=json.loads(gzip.decompress(FIXTURE.read_bytes()))
    for prn,rows in data["tracking"].items():
        if allowed and int(prn) not in allowed:
            continue
        with (root/f"prn_{int(prn):02d}.csv").open("w",newline="") as stream:
            w=csv.writer(stream)
            w.writerow(data["tracking_columns"])
            w.writerows(rows)
    with (root/"frames.csv").open("w",newline="") as stream:
        w=csv.writer(stream)
        w.writerow(data["navigation_columns"])
        w.writerows(r for r in data["navigation_frames"] if not allowed or int(r[0]) in allowed)
    path=root/"out"
    subprocess.run([str(bds_cli),"--tracking-dir",str(root),"--navigation-dir",str(root),
                    "--sample-rate",str(RATE),"--output-dir",str(path),"--fusion-observations"],
                   capture_output=True,check=True)
    return path


class Pipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        cls.root=Path(cls.tmp.name)
        cls.bds=fixture(cls.root)
        cls.ssb=make_ssb(cls.root)
        cls.prs=prs.report(waveform(2.7648),schedule())
        cls.epochs=bridge.bds_epochs(cls.bds,config())

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_matlab_and_synthetic_range(self):
        self.assertEqual(self.epochs[0][0],SAMPLE)
        config_path,ssb_path=self.root/"config.json",self.root/"ssb.json"
        config_path.write_text(json.dumps(config()))
        ssb_path.write_text(json.dumps(self.ssb))
        report=json.loads(subprocess.check_output([sys.executable,bridge.__file__,"--bds",str(self.bds),
                         "--nr",str(ssb_path),"--config",str(config_path),"--solver",str(solver)]))
        self.assertEqual(report["modes"],{"M1":1,"M0":89})
        e=report["epochs"][0]
        self.assertAlmostEqual(e["station"]["distance_m"],DISTANCE,places=7)
        self.assertEqual(e["inputs"][-1][0],1)
        self.assertEqual(e["solution"]["used_observations"],8)
        self.assertLess(math.dist(e["solution"]["ecef_m"],POS),.002)
        ref=json.loads(gzip.decompress(FIXTURE.read_bytes()))["solutions"]
        errors=[math.dist(z["solution"]["ecef_m"],[float(r[k+"_m"]) for k in "xyz"])
                for z,r in zip(report["epochs"][1:],ref[1:])]
        self.assertLess(max(errors),.01)
        print("BDS fixture, synthetic SSB:",report["modes"],"max M0 deviation (m)",max(errors))

    def test_oai_iq_to_solution(self):
        # Exercise the real SSB estimator on independent IQ, paired with
        # synthetic TX trace records from the existing OAI bench fixture.
        args=replay_fixture(str(replay_cli), self.root/"iqcal",0,2,4)
        cal=self.root/"iq_calibration.json"
        cal.write_bytes(subprocess.check_output([*args,"--reference-delay-ns",str(2*TICK_NS)]))
        args=replay_fixture(str(replay_cli), self.root/"iqtest",2,5,4)
        report=json.loads(subprocess.check_output([*args,"--calibration",str(cal)]))
        cfg=config()
        cfg["signals"]["SSB"].update(setup_id="cable-bench",
                                   expected_bias_ns=json.loads(cal.read_text())["calibration"]["fixed_delay_ns"])
        cfg["signals"]["SSB"]["profile"]["pci"]=0
        origin=PPS_DEVICE*FS
        shift=round(RATE*(.02+8192/FS))
        cfg["clock"].update(epoch="bench-run",rx_tick=origin,end_rx_tick=origin+18*FS,
                            bds_sample=SAMPLE-shift,end_bds_sample=SAMPLE-shift+18*RATE)
        cfg["anchor_ecef_m"][0]=POS[0]+1-5*bridge.C/FS
        path=self.root/"iq_events.jsonl"
        path.write_text(json.dumps(dict(kind="position",data=dict(solution=dict(absolute_sample=SAMPLE),
                                                       observations=self.epochs[0][1])))+"\n")
        result=bridge.process(solver,path,[report],cfg)
        self.assertEqual(result["modes"],{"M1":1},result)
        e=result["epochs"][0]
        self.assertAlmostEqual(e["station"]["distance_m"],5*bridge.C/FS,delta=.06)
        print("Synthetic SSB IQ to M1:",e["station"]["distance_m"],"m")

    def test_prs_and_ssb_select_once(self):
        r=bridge.process(solver,self.bds,[self.ssb,self.prs],config())
        self.assertEqual(r["rejected_nr"],{"same_anchor_alternative":1})
        e=r["epochs"][0]
        self.assertEqual(e["mode"],"M1")
        self.assertEqual(e["inputs"][-1][0],2)
        self.assertEqual(len(e["inputs"]),8)
        self.assertAlmostEqual(e["station"]["distance_m"],DISTANCE,delta=.01)
        cfg=config()
        cfg["signals"]["PRS"]["sigma_m"]=3
        best,_=bridge.associate([SAMPLE,SAMPLE+1000],[self.prs,self.ssb],cfg)
        self.assertEqual(len(best),1)
        self.assertEqual(best[SAMPLE]["signal"],"SSB")

    def test_bad_epoch_and_calibration(self):
        for key,value in [("tx_tick",str(2*(BASE+CP+FS))),("epoch","old"),("status","ambiguous"),
                          ("distance_m",5.9958492),("rx_frac","nan"),("tx_status","short_send")]:
            bad=copy.deepcopy(self.ssb)
            bad["observations"][0][key]=value
            chosen,errors=bridge.associate([SAMPLE],[bad],config())
            self.assertFalse(chosen,key)
            self.assertTrue(errors,key)
        for key,value in [("verified",False),("continuous",False),("end_rx_tick",BASE+17*FS),
                          ("rx_rate_hz",FS/2),("epoch","other"),("alignment_uncertainty_ns",100000000)]:
            cfg=config()
            cfg["clock"][key]=value
            self.assertFalse(bridge.associate([SAMPLE],[self.ssb],cfg)[0],key)
        for key,value in [("valid",False),("setup_id","old"),("fixed_delay_ns",80),("expected_bias_ns",90)]:
            cfg=config()
            cfg["signals"]["SSB"][key]=value
            self.assertFalse(bridge.associate([SAMPLE],[self.ssb],cfg)[0],key)
        self.assertFalse(bridge.associate([SAMPLE+RATE],[self.ssb],config())[0])
        self.assertFalse(bridge.associate([SAMPLE],[self.ssb,self.ssb],config())[0])
        self.assertFalse(bridge.associate([SAMPLE],[self.prs,self.prs],config())[0])
        row=self.epochs[0][1][0].copy()
        row["clock_corrected_pseudorange_m"]=row["receiver_corrected_pseudorange_m"]
        with self.assertRaises(ValueError):
            bridge.satellite(row,SAMPLE,POS,True,2)

    def test_jsonl_gap_and_fallback(self):
        path=self.root/"replay.jsonl"
        data=dict(solution=dict(absolute_sample=SAMPLE),observations=self.epochs[0][1])
        event=json.dumps(dict(kind="position",data=data))+"\n"
        path.write_text(event)
        cfg=config()
        cfg["clock"]["continuous"]=False
        r=bridge.process(solver,path,[self.ssb],cfg)
        self.assertEqual(r["modes"],{"M0":1})
        self.assertEqual(r["rejected_nr"],{"unverified_clock":1})
        cfg=config()
        cfg["huber_sigma"]=3
        r=bridge.process(solver,path,[self.ssb],cfg)
        self.assertEqual(r["modes"],{"M1":1},r)
        cfg=config()
        cfg["anchor_ecef_m"]=[cfg["initial_ecef_m"][0]+1,*cfg["initial_ecef_m"][1:]]
        self.assertEqual(bridge.process(solver,path,[self.ssb],cfg)["modes"],{"M0":1})
        path.write_text(event+json.dumps(dict(kind="gap",data={})))
        with self.assertRaises(ValueError):
            bridge.process(solver,path,[self.ssb],cfg)
        path.write_text(event+json.dumps(dict(kind="runtime",data={"pps_detected":False})))
        with self.assertRaises(ValueError):
            bridge.process(solver,path,[self.ssb],cfg)

    def test_restart_and_continuity(self):
        path = self.root/"live.jsonl"
        cfg = dict(config(), bds_run_id="capture")
        device = dict(clock_source="external", time_source="external", pps_detected=True,
                      reference_locked=True)
        records = [dict(kind="config", data=dict(sample_rate_hz=RATE, device=device)),
                   dict(kind="hardware_origin", data=dict(sample_rate_hz=RATE, hardware_sample="423")),
                   dict(kind="position", data=dict(solution=dict(absolute_sample=SAMPLE),
                                                   observations=self.epochs[0][1]))]
        def write(events):
            path.write_text("".join(json.dumps(dict({"seq": str(i+8), "run_id": "capture"}, **r))
                                    +"\n" for i,r in enumerate(events)))

        write(records)
        self.assertEqual(bridge.bds_epochs(path, cfg)[0][0], SAMPLE)
        for bad in [records+[records[1]], records+[dict(kind="runtime", data=dict(stage="error"))],
                    records+[dict(kind="runtime", data={}, seq="0")],
                    records+[dict(kind="runtime", data={}, run_id="other")],
                    [dict(kind="config", data=dict(device=dict(device, pps_detected=False))), *records]]:
            write(bad)
            with self.assertRaises(ValueError):
                bridge.bds_epochs(path, cfg)

    def test_three_from_export(self):
        root=self.root/"three"
        root.mkdir()
        path=fixture(root,{23,27,28})
        cfg=config()
        cfg["troposphere"]="off"
        epochs=bridge.bds_epochs(path,cfg)
        self.assertEqual(len(epochs[0][1]),3)
        cfg["clock"]["bds_sample"]=epochs[0][0]-29578
        cfg["clock"]["end_bds_sample"]=cfg["clock"]["bds_sample"]+18*RATE
        results=bridge.process(solver,path,[self.ssb],cfg)
        e=results["epochs"][0]
        self.assertEqual(e["mode"],"M1",e)
        self.assertEqual(e["redundancy"],0)
        self.assertEqual(results["modes"]["unavailable"],len(epochs)-1)
        cfg["clock"]["verified"]=False
        self.assertEqual(bridge.process(solver,path,[self.ssb],cfg)["modes"],{"unavailable":len(epochs)})
        print("3-satellite export:",results["modes"],"zero redundancy")


def export_example(root):
    """Materialize a synthetic example without overwriting an existing recording."""
    root.mkdir(parents=True, exist_ok=False)

    def save(name, content):
        path = root/name
        path.write_text(json.dumps(content, allow_nan=False, indent=2)+"\n", encoding="utf-8")
        return path

    def measured(name, samples, plan):
        iq = root/(name+".cf32")
        waveform(samples).tofile(iq)
        schedule_path = save(name+"-schedule.json", plan)
        return json.loads(subprocess.check_output([sys.executable, prs.__file__, "--iq", str(iq),
                                                   "--schedule", str(schedule_path)]))

    bds = fixture(root)
    ssb_path = save("ssb.json", make_ssb(root))
    ref = schedule()
    del ref["calibration"]
    ref["reference_delay_ns"] = 50
    ref["profile"]["epoch"] = ref["events"][0]["epoch"] = "reference"
    calibration = measured("reference", 1.9968, ref)
    save("prs-calibration.json", calibration)
    plan = schedule()
    plan.update(calibration)
    prs_path = save("prs.json", measured("prs", 2.7648, plan))
    cfg = config()
    cfg["signals"]["PRS"]["expected_bias_ns"] = calibration["calibration"]["fixed_delay_ns"]
    cfg_path = save("config.json", cfg)
    result = json.loads(subprocess.check_output([
        sys.executable, bridge.__file__, "--bds", str(bds), "--nr", str(ssb_path),
        "--nr", str(prs_path), "--config", str(cfg_path), "--solver", str(solver)]))
    path = save("positions.json", result)
    first = result["epochs"][0]
    if (result["modes"] != {"M1": 1, "M0": 89} or first["mode"] != "M1" or
            first["station"]["signal"] != "PRS" or
            abs(first["station"]["distance_m"]-DISTANCE) > .02):
        raise RuntimeError("unexpected synthetic result: "+str(path))
    print("Synthetic example:", path, result["modes"], first["station"]["signal"],
          first["station"]["distance_m"], "m")


if __name__=="__main__":
    solver,bds_cli,replay_cli=map(Path,sys.argv[1:4])
    del sys.argv[1:4]
    if len(sys.argv) == 3 and sys.argv[1] == "--export-example":
        export_example(Path(sys.argv[2]))
    else:
        unittest.main()
