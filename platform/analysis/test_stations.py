"""Explicit timing and coverage checks with terminal F8 equivalents sent to a simulated pair."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace as Stub
import uuid

from artifacts import read_json,save_new,lines,verify
from analyze import Pipeline
from calibration import Trial,MODEL
from capture_coverage import disposition,assessed
import stations as st
from test_measure import refuse


def marker(t,kind,point="p1",distance=None):
    return dict(tick=str(t),point=point,kind=kind,distance_m=distance,master_clock_hz=1000,id=str(t))


def units():
    start = marker(5,"arrive",distance=3.)
    stop = marker(95,"depart",distance=3.)
    after = [marker(110,"arrive"),marker(190,"depart")]
    marks = [start,stop]+after
    visits,issues = st.marker_intervals(marks,1000,5.)
    assert not issues and len(visits)==2 and visits[0]["distance_m"]==3. and visits[1]["distance_m"] is None
    for span,index,result in [((10,89),0,"in_station"),((89,90),None,"straddles_boundary"),
                              ((90,114),None,"outside_station"),((94,118),None,"straddles_boundary"),
                              ((115,169),1,"in_station"),((2,202),None,"straddles_boundary"),
                              (None,None,"unlogged_tx")]:
        assert st.visit_of(span,visits,[10,115])==(index,result)
    assert st.anchor(dict(tx_cp_tick=2000,index=3,first_index=1,periods=5),1000,-1)==(960,1040)
    for bad in ([start],[stop],[start,marker(7,"pass"),stop],[start,dict(stop,point="p2")],
                [start,dict(stop,distance_m=4.)],[start,dict(stop,tick="6")]):
        v,e = st.marker_intervals(bad,1000,2)
        assert not v and e
    refuse(lambda:st.marker_intervals([stop,start],1000))
    m = dict(state="stopped",full_coverage=False,released=True,continuous=True,host_discarded_samples="0",
             known_lost_samples="0",driver_discontinuities=0,trailing_discontinuity=False)
    rx = Stub(plan=dict(duration_s=0,target_samples=0,source="sim"),manifest=m,count=2100,chronological=True,
              segments=[Stub(first_tick=970,end_tick=3070)])
    p = Stub(record=rx,start=2000,delta=-1000,rate=1000,expected=100,tx=Stub(capture=dict(state="completed",released=True)),
             mapping=dict(status="resolved",covered_nominal_events=100),event_count=100)
    assert assessed(p)["complete_experiment"] and not disposition(rx)["programmed_coverage"]
    for change in [dict(continuous=False),dict(released=False),dict(host_discarded_samples="5"),
                   dict(trailing_discontinuity=True),dict(state="failed"),dict(driver_discontinuities=1)]:
        rx.manifest = dict(m,**change)
        assert not assessed(p)["complete_experiment"]
    rx.manifest = m
    p.mapping["covered_nominal_events"] = 99
    assert not assessed(p)["complete_experiment"]
    p.mapping["covered_nominal_events"] = 100
    rx.segments[0].end_tick = 2999
    assert not assessed(p)["complete_experiment"]
    rx.segments[0].end_tick = 3050
    rx.plan["duration_s"] = 100
    assert not assessed(p)["complete_experiment"]


def paired(root,pair,capture):
    root.mkdir()
    cfg = dict(schema="toa-lab-pair/v1",link_id=uuid.uuid4().hex,profile="srs20",project="离线演练",
               physical=False,duration_s=1.8,volume_mib=32,point="test",base=dict(gain_db=20,out=str(root)),
               terminal=dict(gain_db=20,out=str(root)))
    path = root/"configuration.json"
    save_new(path,cfg)
    command = [str(pair),"--job",str(path),"--control"]
    history = []
    seen = threading.Event()
    with subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as proc:
        def read():
            for line in proc.stdout:
                msg = json.loads(line)
                history.append(msg)
                if msg["type"]=="pair_started":
                    seen.set()
        t = threading.Thread(target=read,daemon=True)
        t.start()
        def send(obj):
            proc.stdin.write((json.dumps(obj)+"\n").encode("ascii"))
            proc.stdin.flush()
        try:
            start = time.monotonic()
            while not seen.wait(.12) and proc.poll() is None:
                assert time.monotonic()-start<16
                send(dict(op="ping"))
            assert seen.is_set(),history[-1:]
            start = time.monotonic()
            for delay,kind,d in ((.08,"arrive",4.),(.67,"depart",4.),(.82,"arrive",11.),(1.49,"depart",11.)):
                while time.monotonic()-start<delay:
                    send(dict(op="ping"))
                    time.sleep(.02)
                key = uuid.uuid4().hex
                for side in ("terminal","base"):
                    send(dict(op="mark",id=key,kind=kind,point=f"P{int(d)}",distance_m=d,side=side))
            # Keep the controller alive through final flushing and collect the
            # peer's release and error evidence if the simulation fails.
            limit = time.monotonic()+12
            while proc.poll() is None:
                assert time.monotonic()<limit,history[-5:]
                try:
                    proc.wait(timeout=.15)
                except subprocess.TimeoutExpired:
                    try:
                        send(dict(op="ping"))
                    except BrokenPipeError:
                        break
            status = proc.wait(timeout=3)
            t.join(3)
            assert status==0 and not t.is_alive(),(status,history[-7:])
        finally:
            if proc.poll() is None:
                send(dict(op="stop"))
                proc.wait(timeout=10)
    final = history[-1]
    inputs = dict(pair=Path(final["folder"]),base=Path(final["base"]["folder"]),terminal=Path(final["terminal"]["folder"]))
    result = root/"delay"
    Pipeline(capture=capture).execute(inputs,result)
    trial = Trial(result,"srs.single","raw_ns")
    assert trial.complete and not trial.physical
    return result,inputs["terminal"]


def check():
    pair,capture = [Path(p).resolve(strict=True) for p in sys.argv[1:]]
    units()
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        s,t = paired(root/"train",pair,capture)
        h,r = paired(root/"hold",pair,capture)
        for tag,series,windows in (("single","srs.single",90),("five","srs.five",18)):
            out = root/tag
            obj = st.review(s,t,out,series,guard_ms=30)
            verify(out,st.SCHEMA,checksum=obj["sha256"])
            report = read_json(out/"report.json")
            rows = list(lines(out/"windows.jsonl"))
            assert obj["visits"]==2 and not obj["issues"] and 0<obj["classified"]<windows==len(rows)
            assert all(r["classification"]=="in_station" for r in rows if r["visit"] is not None)
            assert all(q["delays"]>0 and q["rows"]==q["delays"] for q in report["visits"])
            assert abs(report["visits"][1]["delta_error_m"]+7.)<1.e-4
            assert report["visits"][0]["same_fixed_gains"] and not obj["calibrated"]
            if tag=="five":
                assert "straddles_boundary" in report["unassigned"]
        model = root/"model"
        obj = st.train(s,t,model,"fixture","srs.single",guard_ms=30)
        verify(model,MODEL,checksum=obj["sha256"])
        refuse(lambda:st.review(s,t,root/"again","srs.single",model=model,installation="fixture"))
        refuse(lambda:st.review(h,t,root/"wrong","srs.single"))
        refuse(lambda:st.review(h,r,root/"mismatch","srs.single",model=model,installation="other"))
        st.review(h,r,root/"score","srs.single",guard_ms=30,model=model,installation="fixture")
        visits = read_json(root/"score/report.json")["visits"]
        for v in visits:
            assert v["error_m"]["n"]==v["delays"]
            assert abs(v["ranges_m"]["median"]-7.5)<1e-4
            assert abs(v["error_m"]["rmse"]-3.5)<1e-4
        with (r/"events.jsonl").open("ab") as f:
            f.write(b'{"type":"extension"}\n')
        refuse(lambda:st.review(h,r,root/"tampered","srs.single"))
    print("PASS marked windows, manual stop coverage, multiple stops, survey binding, complete holdout")


if __name__=="__main__":
    check()
