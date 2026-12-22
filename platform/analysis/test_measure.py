"""Hardware-free integration with the simulation fixtures and file-only C decoder."""
from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import uuid

import analyze
from artifacts import read_json, save_new, atomic_line, verify, lines, batch
from audit import Pair, signal_rows
from measurement import Clock, downlink, detect_ul, measure_ul
from downlink import Search, segments, reuse
from recording import Segment
from ssb import Replay


def refuse(action):
    try:
        action()
    except (ValueError, OSError):
        return
    raise AssertionError("accepted an invalid input")


def simulate(out, pair, capture, profile):
    cfg = dict(schema="toa-lab-pair/v1", link_id=uuid.uuid4().hex, profile=profile, project="离线验证",
               physical=False, duration_s=.14, volume_mib=8, point="A 01",
               base=dict(gain_db=20, out=str(out)), terminal=dict(gain_db=20, out=str(out)))
    path = out/(profile+".json")
    save_new(path,cfg)
    log = subprocess.check_output([str(pair),"--job",str(path)], timeout=25)
    res = json.loads(log.splitlines()[-1])
    assert res["released"] and res["state"] == "completed" and not res["physical"]
    inputs = dict(pair=Path(res["folder"]), base=Path(res["base"]["folder"]),
                  terminal=Path(res["terminal"]["folder"]))
    p = Pair(*inputs.values(), capture)
    assert not p.physical and p.expected == 7 and len(p.record.parts) > 1
    return p, inputs


def ul_check(p, paths, out, capture):
    pipeline = analyze.Pipeline(capture=capture)
    summary = pipeline.execute(paths,out)
    assert summary["counts"] == {"srs.single":[7,7],"srs.five":[1,2]}
    assert verify(out, analyze.SCHEMA, checksum=summary["sha256"])
    report = read_json(out/"C/report.json")
    assert report["diagnostic_only"] and report["provenance"] == "simulation"
    for name in ("srs.single","srs.five"):
        data = report["measurements"][name]
        assert data["false_detections"] == 0 and data["submitted"] == data["periods"] == 7
        assert abs(data["raw_ns"]["median"]*p.rate/1.e9-9) < .02, data["raw_ns"]
        assert data["controls"]["wrong_id"]["attempted"] == (7 if name.endswith("single") else 1)
    assert report["measurements"]["srs.five"]["counts"]["status"] == {"ok":1,"partial":1}
    refuse(lambda: pipeline.execute(paths,out))
    refuse(lambda: pipeline.execute(paths,p.rx.path/"processing"))
    # Place a simulated gap inside the group while each single window stays readable.
    events = list(signal_rows(p.tx))[:5]
    original = p.record.locate
    limit = int(events[2]["cp_tick"])
    def split(t, width):
        s, i = original(t,width)
        return replace(s, index=int(t>limit)), i
    p.record.locate = split
    assert detect_ul(p,events,0,84,False)["reason"] == "group_crosses_gap"
    p.record.locate = lambda *args: None
    assert detect_ul(p,events[:1],0,84,False)["status"] == "edge"
    p.record.locate = original
    bad = dict(events[0],ack_code="0")
    assert measure_ul(Clock(p),p,[bad],0,False)["status"] == "unconfirmed"
    # The receipt must cover all of B/C and metadata, not only report.json.
    with (out/"C/diagnostics.jsonl").open("ab") as f:
        f.write(b"\n")
    refuse(lambda: verify(out,analyze.SCHEMA))
    refuse(lambda: verify(out,analyze.SCHEMA,checksum="0"*64))


def dl_check(p, paths, out, exe, capture):
    # Explicit unit-test inputs, separate from actual receiver output. Omit the first
    # SSB and duplicate a later one to test independent rejection and backfill.
    mock = out/"test-only"
    mock.mkdir(parents=True)
    with (mock/"observations.jsonl").open("x",encoding="utf-8") as f:
        for i, e in enumerate(r for r in signal_rows(p.tx) if r["signal"] == "ssb"):
            if not i:
                continue
            rx = Fraction(int(e["cp_tick"])+p.delta+9, p.rate//15_360_000)
            row = dict(epoch=p.link, sfn=e["sfn"], pci="0", half_frame="0", ssb_index="0",
                       rx_tick=str(int(rx)), rx_frac=str(rx-int(rx)), quality="0.9", source="test-only")
            obj = dict(segment=0, observation=row)
            atomic_line(f,obj)
            if i == 3:
                atomic_line(f,obj)
            if i == 6:
                atomic_line(f,dict(obj,observation=dict(row, sfn="101")))
    results = list(downlink(Clock(p), p, mock, out, False, True))
    ssb = [r for r in results if r["signal"]=="ssb"]
    assert ssb[3]["status"] == "ambiguous" and ssb[0]["status"] == "no_ssb"
    assert read_json(out/"association-summary.json")["unmatched"] == {"sfn_mismatch":1}
    for name, expected in (("guided",5),("from_first",7)):
        rows = [r for r in results if r["method"]==name and r["status"]=="ok"]
        assert len(rows) == expected
        assert all(abs(r["raw_ns"]*p.rate/1.e9-9)<.03 and
                   r["wrong_id"]==r["odd_frame"]=="rejected" for r in rows)
        if name == "from_first":
            assert rows[0]["uses_future_anchor"] and rows[0]["prediction"]=="backfill"
    if p.profile != "prs20":
        return
    # Genuine receiver-only decode. The simulation has PSS/SSS and PRS,
    # intentionally no PBCH. Both methods must report no usable anchor.
    step = analyze.Pipeline(stage="decode", replay=exe)
    decoded = step.execute({"rx":paths["terminal"]},out/"decode")
    assert decoded["decoder"]["decoded"] == 0
    folder = out/"decode/B"
    inputs = dict(paths, decoded=folder)
    m = analyze.Pipeline(stage="measure", replay=exe, capture=capture, predict=True)
    result = m.execute(inputs,out/"measure")
    assert result["counts"] == {"ssb.peak":[0,7],"prs.guided":[0,7],"prs.from_first":[0,7]}
    refuse(lambda: reuse(p.record,Replay(exe),Search(recover=True),folder))
    with (folder/"observations.jsonl").open("ab") as f:
        f.write(b"\n")
    refuse(lambda: m.execute(inputs,out/"changed"))
    assert (out/"changed/failure.json").is_file() and not (out/"changed/receipt.json").exists()


def boundaries():
    for d in (2,3):
        hz = d*15_360_000
        a = Segment(0,0,2*hz+1,hz*3+1,1,0)
        b = Segment(1,a.stop,hz-1,a.end_tick+1000,1,1000)
        rec = SimpleNamespace(rate=hz,tps=1,segments=[a,b])
        desc = list(segments(rec,1))
        assert len(desc)==3 and [r["discarded_tail"] for r in desc]==[0,1,d-1]
        assert desc[0]["own_to"]==desc[1]["own_from"] and desc[1]["own_to"]<desc[2]["own_from"]
        for r in desc:
            s = rec.segments[r["segment"]]
            assert r["count"]%d == 0 and s.sample<=r["from_sample"]<r["from_sample"]+r["count"]<=s.stop


def main():
    pair, capture, replay = (Path(p).resolve(strict=True) for p in sys.argv[1:4])
    boundaries()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)/"分析 test"
        root.mkdir()
        for profile in ("srs20","srs40","prs40","prs20"):
            p, paths = simulate(root,pair,capture,profile)
            if p.srs:
                ul_check(p,paths,root/profile,capture)
            else:
                dl_check(p,paths,root/profile,replay,capture)
            print("OK",profile,flush=True)
        req = root/"batch.json"
        jobs = [{k:str(v) for k,v in paths.items()}]
        save_new(req,[dict(jobs[0],pair=str(root/"absent")),jobs[0]])
        status = batch(req,root/"series",analyze.Pipeline(stage="audit",capture=capture).execute,paths)
        assert status==2 and [r["ok"] for r in lines(root/"series/index.jsonl")]==[False,True]


if __name__ == "__main__":
    main()
