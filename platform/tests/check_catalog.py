"""Offline catalog contract, including failures, divergent copies and moved directories."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid


def write(file, doc):
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("x",encoding="utf8") as f:
        json.dump(doc,f,ensure_ascii=False)


def check(capture,pair,root):
    def invoke(*argv,ok=True):
        p = subprocess.run(list(map(str,argv)),stdout=subprocess.PIPE,timeout=30)
        data = list(map(json.loads,p.stdout.splitlines()))
        assert data and (p.returncode==0)==ok,(p.returncode,data[-1:])
        return data

    def read(folder):
        rows = invoke(capture,"catalog",folder)
        total = rows.pop()
        assert total["type"]=="catalog" and total["schema"]=="toa-trial-catalog/v1"
        assert total["metadata_only"] and total["rows"]==len(rows)
        assert all(r["metadata_only"] and r["type"]=="trial" for r in rows)
        assert total["flagged"]==sum(bool(r["flags"]) for r in rows)
        assert all(Path(r["folder"]).resolve(strict=True).is_relative_to(folder.resolve(strict=True)) for r in rows)
        return rows,total

    assert invoke(capture,"catalog",root/"missing",ok=False)[0]["type"]=="error"
    assert invoke(capture,"catalog",root,"--fast",ok=False)[0]["type"]=="error"
    assert read(root)[0]==[]
    working = root/"原始记录"
    cfg = dict(schema="toa-lab-pair/v1",link_id=uuid.uuid4().hex,profile="prs20",duration_s=.16,
               physical=False,project="测试",point="P 01",volume_mib=8,distance_m=0,
               terminal=dict(gain_db=20,out=str(working)),base=dict(gain_db=10,out=str(working)))
    write(root/"job.json",cfg)
    last = invoke(pair,"--job",root/"job.json")[-1]
    assert last["released"] and not last["physical"]
    gap = invoke(capture,"run","--source","sim","--out",working,"--profile","prs40","--duration",".12",
                 "--drop-at","240000","--drop-samples","64","--fast","--distance-m","0")[-1]
    a,t = read(working)
    assert len(a)==2 and t["runs"]==3 and t["paired_runs"]==2
    p = next(r for r in a if r["kind"]=="pair")
    missed = next(r for r in a if r["kind"]=="run")
    assert "gap_or_unknown" in missed["flags"] and "incomplete_rx" in missed["flags"]
    assert missed["known_lost_samples"]=="64" and missed["distance_m"]==0
    assert p["point"]=="P 01" and p["profile"]=="prs20" and not p["physical"]
    assert p["terminal"]["samples"] and p["base"]["acknowledged_bursts"]>0
    assert "serial" not in json.dumps(p) and "readback" not in json.dumps(p)
    folders = {k:Path(last[k]["folder"]) for k in ["base","terminal"]}
    for k,r in folders.items():
        digest = hashlib.sha256((r/"capture.json").read_bytes()).hexdigest()
        assert p[k]["capture_sha256"]==last[k]["capture_sha256"]==digest
    body = json.loads((Path(last["folder"])/"pair.json").read_bytes())

    def clone(target,k,label=None,alter=None):
        path = target/(label or k)
        for name in ["plan.json","capture.json"]:
            raw = (folders[k]/name).read_bytes()
            if alter:
                raw = alter(name,raw)
            if raw:
                path.mkdir(parents=True,exist_ok=True)
                with (path/name).open("xb") as f:
                    f.write(raw)

    subset = root/"只读元数据"
    write(subset/"controller/pair.json",body)
    clone(subset,"terminal")
    rows,totals = read(subset)
    assert len(rows)==1 and "missing_base" in rows[0]["flags"]
    assert "folder" not in rows[0]["base"] and "folder" in rows[0]["terminal"]
    clone(subset,"base")
    rows,totals = read(subset)
    assert len(rows)==1 and totals["paired_runs"]==2
    assert rows[0]["flags"]==p["flags"]
    # No samples were copied. This metadata match must not grant integrity.
    assert invoke(capture,"verify",subset/"terminal",ok=False)[-1]["type"]=="error"

    clone(subset,"terminal","another-copy")
    rows,totals = read(subset)
    assert len(rows)==3 and totals["paired_runs"]==1
    assert sum("duplicate_run" in r["flags"] for r in rows)==2
    assert sum("ambiguous_terminal" in r["flags"] for r in rows)==1
    write(subset/"more/pair.json",body)
    rows,t = read(subset)
    assert len(rows)==5 and t["paired_runs"]==0 and sum("duplicate_pair" in r["flags"] for r in rows)==2

    # A single receiver may overlap several trials. Treat matching
    # identifiers as candidates only, even in a simulated fixture.
    combined = root/"不同步"
    write(combined/"controller/pair.json",body)
    clone(combined,"terminal")
    clone(combined,"base")
    g = invoke(capture,"run","--source","sim","--out",combined,"--profile","gnss-l1",
               "--duration",".08","--fast")[-1]
    gp = json.loads((Path(g["folder"])/"plan.json").read_bytes())
    cp = json.loads((combined/"terminal/plan.json").read_bytes())
    assoc = dict(schema="toa-lab-association/v1",physical=False,link_5g=body["link_id"],link_gnss=gp["link_id"],
                 status="simulation",gnss_master_hz=gp["template"]["master_clock_hz"],
                 terminal_master_hz=cp["template"]["master_clock_hz"])
    write(combined/".control/id/time-link.json",assoc)
    rows,t = read(combined)
    assert len(rows)==2 and t["joint_candidates"]==1 and t["unreadable_links"]==0
    linked = next(r for r in rows if r["kind"]=="pair")
    assert linked["association_status"]=="simulation" and linked["gnss_run_id"]==gp["run_id"]
    assert Path(linked["gnss_folder"]).resolve()==Path(g["folder"]).resolve()
    assert "time_mapping_verified" not in linked
    write(combined/"copy/time-link.json",assoc)
    write(combined/"damaged/time-link.json",{})
    rows,t = read(combined)
    assert t["joint_candidates"]==0 and t["unreadable_links"]==1
    assert any("ambiguous_link" in r["flags"] for r in rows)

    bad = root/"摘要变更"
    write(bad/"controller/pair.json",body)
    clone(bad,"terminal",alter=lambda n,b:b+b"\n" if n=="capture.json" else b)
    rows,t = read(bad)
    assert len(rows)==2 and t["paired_runs"]==0
    assert sum("conflict_terminal" in r["flags"] for r in rows)==1
    partial = root/"中断"
    clone(partial,"base",alter=lambda n,b:None if n=="capture.json" else b)
    write(partial/"damaged/capture.json",{})
    write(partial/"unknown/pair.json",{})
    (partial/"running").mkdir()
    (partial/"running/pair-events.jsonl").touch(exist_ok=False)
    rows,t = read(partial)
    assert t["flagged"]==4 and sorted(k for r in rows for k in r["flags"])==[
        "invalid_pair","invalid_plan","missing_capture","missing_pair"]
    try:
        (partial/"loop").symlink_to(root,target_is_directory=True)
    except OSError:
        pass
    else:
        rows,t = read(partial)
        assert len(rows)==4 and t["skipped_directories"]>=1
    again,t = read(working)
    assert a==again and Path(gap["folder"]).is_dir()


if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="toa-catalog-") as name:
        check(Path(sys.argv[1]).resolve(strict=True),Path(sys.argv[2]).resolve(strict=True),Path(name))
    print("Metadata only. Unique associations, missing and conflicting data, gaps and diagnostics passed.")
