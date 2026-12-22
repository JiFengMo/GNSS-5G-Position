"""Fast radio-free B1C integration tests, including gaps in a two-rate stream."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from artifacts import lines,read_json,verify
from b1c_analysis import Options, Pipeline, SCHEMA, phase_at
from gnss_engine import satellites
from test_measure import refuse


def synthetic(root, cap, profile):
    rate = 4092000 if profile=="gnss-b1c" else 16368000
    out = subprocess.check_output([cap,"run","--profile",profile,"--source","sim","--duration",".14",
                    "--role","terminal","--fast","--out",str(root),"--volume-mib","1",
                    "--drop-at",str(rate//16),"--drop-samples","805"],timeout=30)
    result = json.loads(out.splitlines()[-1])
    assert result["state"]=="completed" and result["part_count"]>1 and result["segments"]==2
    assert int(result["known_lost_samples"])==805 and not result["full_coverage"]
    return Path(result["folder"])


def check_derived(raw, folder, engine):
    opt = Options(prns="1",step=500,threads=1,threshold=10000.)
    flow = Pipeline(engine,opt)
    res = flow.execute(dict(rx=raw),folder)
    assert not res["physical"] and res["fixes"]==res["frames"]==res["observations"]==0
    verify(folder,SCHEMA,checksum=res["sha256"])
    meta = read_json(folder/"C/report.json")
    assert meta["diagnostic_only"] and meta["source"]=="sim" and meta["counts"]["acquisition"]==2
    first,second = read_json(folder/"B/summary.json")["segments"]
    assert first["samples"]==second["file_sample"] and first["first_tick"]==0
    assert second["lost_before"]==805 and second["first_tick"]==(805+first["samples"])*first["ticks_per_sample"]
    for s in (first,second):
        data = list(lines(folder/"B"/s["events"]))
        assert data[0]["kind"]=="acquisition" and int(data[0]["data"]["absolute_sample"])==0
        assert data[-1]["kind"]=="complete" and int(data[-1]["data"]["samples"])==s["samples"]
    derive = Pipeline(engine,opt,"derive")
    paths = dict(rx=raw,events=folder/"B")
    derived = folder.with_name(folder.name+"-derived")
    assert derive.execute(paths,derived)["frames"]==0
    assert meta==read_json(derived/"C/report.json")
    refuse(lambda:Pipeline(engine,Options(),"derive").execute(paths,derived.with_name("options-"+folder.name)))
    with (folder/"B"/first["events"]).open("ab") as f:
        f.write(b"\n")
    refuse(lambda:derive.execute(paths,derived.with_name("changed-"+folder.name)))


def unit(engine):
    assert satellites("1-2,5,63")==[1,2,5,63]
    for arg in ("",",","1-64","4-2","0","1,1","C23","-1","01","3-4,4"):
        refuse(lambda:satellites(arg))
    d = dict(absolute_sample="500",sample_count=100,valid=1,state="locked",carrier_cycles=2.,
             carrier_hz=-500,segment="6",doppler_hz=-600,cn0_db_hz=28.)
    result = phase_at(d,550,1000,100,300)
    assert result["carrier_cycles"]==-23. and result["baseband_phase_cycles"]==-48.
    refuse(lambda:phase_at(d,600,1000,100,300))
    refuse(lambda:phase_at(dict(d,valid=0),550,1000,100,300))
    for count in (3,5):
        p = subprocess.run([engine,*Options(prns="1").arguments(4092000,1)],input=bytes(count),
                           stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=15)
        assert p.returncode==2 and b"complete" not in p.stdout


def main():
    cap,engine = [Path(f).resolve(strict=True) for f in sys.argv[1:]]
    unit(engine)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)/"卫星 回放"
        root.mkdir()
        for profile in ("gnss-l1","gnss-b1c"):
            rx = synthetic(root,cap,profile)
            check_derived(rx,root/(profile+"-report"),engine)
    print("B1C stream integrity, phase basis, gap separation at both rates and reuse passed")


if __name__=="__main__":
    main()
