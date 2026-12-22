"""Offline two-rate, two-span GPS/Galileo regression. No external files or RF."""
from dataclasses import replace
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile

from artifacts import lines,read_json,verify
from test_measure import refuse
from test_gnss import synthetic
from l1_engine import satellites
from l1_analysis import Options,Pipeline,SCHEMA,corrected,C,OMEGA,main as command


def unit(exe):
    subprocess.run([exe,"--self-test"],check=True,timeout=10)
    assert satellites("G01,E36")==["G01","E36"] and len(satellites("GE"))==68
    for text in ("","G0","G33","E37","G01,G01","GE,E","G,E,","e01","C32","E1","G00"):
        refuse(lambda:satellites(text))
    for p in (Options(channels="G",systems="GE"),Options(phase_ms=1),Options(phase_ms=200),
              Options(period_ms=0),Options(elevation=90),Options(max_doppler=500),
              Options(retry_ms=999),Options(threshold=float("nan"))):
        refuse(p.validate)
    sat,receiver = [13100100.,22301000.,-2201000.],[-1000300.,4115600.,4170000.]
    clock = .002
    a = dict(satellite_ecef_m=sat,ionosphere_m=4.,troposphere_m=3.,residual_m=1.,satellite_clock_s=1e-6,
             group_delay_s=2.e-9)
    a["pseudorange_m"] = math.dist(sat,receiver)+C*(clock+2.e-9-1.e-6)+8.+(
                         sat[0]*receiver[1]-receiver[0]*sat[1])*OMEGA/C
    assert abs(corrected(a,receiver,clock)["closure_m"])<1e-7
    refuse(lambda:corrected(dict(a,satellite_clock_s=-1e-6),receiver,clock))
    def native(args,data):
        return subprocess.run([exe,*args],input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=12)
    cmd = Options(channels="G01,E02").tracking().args(4092000,1)
    data = native(cmd,bytes(4))
    assert data.returncode==0 and b'"kind":"complete"' in data.stdout
    for length in (3,5):
        p = native(cmd,bytes(length))
        assert p.returncode==2 and b'"kind":"complete"' not in p.stdout
    raw = data.stdout.splitlines()
    for payload in (data.stdout+b"\n",data.stdout[:-20],raw[0]+b"\n"+raw[-1]+b"\n",
                    data.stdout.replace(b'"samples":1',b'"samples":5',1),data.stdout.replace(b"G01",b"G00")):
        p = native(["solve"],payload)
        assert p.returncode==2 and b'"kind":"complete"' not in p.stdout


def stages(rx,root,exe):
    p = Options(channels="G01,E03",threshold=80.,max_doppler=1000.,period_ms=20,phase_ms=4)
    dst = root/"mixed"
    paths = dict(rx=rx)
    res = Pipeline(exe,p).execute(paths,dst)
    assert not res["physical"] and res["fixes"]==res["frames"]==res["observations"]==0
    assert verify(dst,SCHEMA)==res["sha256"]
    meta = read_json(dst/"C/report.json")
    assert meta["diagnostic_only"] and meta["source"]=="sim" and meta["status"]=={"no_epoch_anchor":7}
    assert not meta["decoded"] and meta["max_abs_closure_m"] is None
    one,two = read_json(dst/"B/summary.json")["segments"]
    assert one["samples"]==two["file_sample"] and two["lost_before"]==805
    step = one["ticks_per_sample"]
    assert (one["samples"]+805)*step==two["first_tick"]
    for span in (one,two):
        head,*blocks,tail = list(lines(dst/"B"/span["events"]))
        assert head["samples"]==span["samples"]==tail["samples"] and head["phase_ms"]==4
        assert blocks[0]["ms"]==0 and len(blocks)==1
        assert len(tail["channels"])==2 and all(v["failed"]==1 for v in tail["channels"])
    for row in lines(dst/"C/epochs.jsonl"):
        sol = row["solution"]
        assert sol["device_tick"]==(sol["file_sample"]+805*sol["segment"])*step
        assert sol["index"]*20+4==round(sol["time_s"]*1000.)
    paths["events"] = dst/"B"
    for system in ("G","E"):
        result = Pipeline(exe,replace(p,systems=system,elevation=22.),"derive").execute(paths,root/system)
        assert result["fixes"]==0 and result["systems"]=={}
    refuse(lambda:Pipeline(exe,replace(p,if_hz=1.),"derive").execute(paths,root/"changed"))
    refuse(lambda:Pipeline(exe,p,"derive").execute(paths,root/"G"))
    with (paths["events"]/two["events"]).open("ab") as f:
        f.write(b"\n")
    refuse(lambda:Pipeline(exe,p,"derive").execute(paths,root/"damaged"))


def check_batch(root,rx,exe):
    src = root/"batch.json"
    src.write_text(json.dumps([{"rx":"unavailable"},{"rx":str(rx)}]),encoding="utf8")
    dst = root/"batch-output"
    code = command(["batch","--list",str(src),"--out",str(dst),"--engine",str(exe),"--channels","G01",
                    "--systems","G","--stage","decode","--max-doppler","1000","--threshold","80"])
    report = read_json(dst/"summary.json")
    assert code==2 and report["failures"]==1 and report["jobs"]==2
    assert (dst/"item-00002/B").is_dir() and not (dst/"item-00002/C").exists()


def main():
    cap,exe = (Path(name).resolve(strict=True) for name in sys.argv[1:])
    unit(exe)
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)/"流式 解调"
        root.mkdir()
        for profile in ("gnss-l1","gnss-b1c"):
            rx = synthetic(root,cap,profile)
            stages(rx,root/profile,exe)
        check_batch(root,rx,exe)
    print("GPS/Galileo segment isolation, timing, correction, receipt and batch checks passed")


if __name__=="__main__":
    main()
