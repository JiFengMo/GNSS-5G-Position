"""Exercise the portable handoff boundary. No RF or networking."""
import csv
import sys
import tempfile
from pathlib import Path

from artifacts import read_json,save_new,verify,lines,sha256
from intake import Intake,SCHEMA,route,handoff_batch,verify_handoff,manifest
import deliver
from gnss_engine import Options
from test_measure import simulate,refuse
from test_gnss import synthetic


def fixture(root,pair,cap,profile="gnss-b1c"):
    _,radio = simulate(root,pair,cap,"srs20")
    gnss = synthetic(root,cap,profile)
    t = read_json(radio["terminal"]/"plan.json")
    g = read_json(gnss/"plan.json")
    link = dict(schema="toa-lab-association/v1",link_5g=t["link_id"],link_gnss=g["link_id"],
                gnss_master_hz=g["template"]["master_clock_hz"],terminal_master_hz=t["template"]["master_clock_hz"],
                time_mapping_verified=False,physical=False,gnss_minus_terminal_s=None)
    (root/"clock").mkdir()
    save_new(root/"clock/time-link.json",link)
    info,timing = deliver.plan(pair=list(radio.values()),capture=cap,joint=(gnss,root/"clock/time-link.json"))
    returns = root/"A"
    checksum = deliver.create(returns,info,timing)
    return returns,checksum,gnss,radio


def dual(root,pair,cap,engine,l1):
    from l1_analysis import Options as Gps
    for profile in ("gnss-b1c","gnss-l1"):
        stage = root/profile
        stage.mkdir()
        folder,checksum,gnss,radio = fixture(stage,pair,cap,profile)
        inputs = dict(handoff=folder)
        settings = dict(capture=cap,l1=l1,engine=engine,
            satellite=Options(prns="3",threads=1,step=500,threshold=10000),
            signals=Gps(channels="G01,E03",threshold=80.,max_doppler=1000.))
        for mode in ("both","l1"):
            path = stage/("result-"+mode)
            stats = Intake(receivers=mode,**settings).execute(inputs,path,checksum)
            assert stats["position_status"]=="no_valid_receiver_fix" and stats["pinned"]
            assert stats["mapping_status"]=="simulation" and not stats["physical"]
            keys = {"5g","l1","b1c"} if mode=="both" else {"5g","l1"}
            assert set(stats["analyses"])==keys
            for key in keys-{"5g"}:
                result = stats["analyses"][key]
                assert result["segments"]==2 and not result["fixes"] and not result["observations"]
                segments = read_json(path/key/"B/summary.json")["segments"]
                assert len(segments)==2 and segments[-1]["lost_before"]==805
            verify_handoff(path,stats["sha256"])
        miss = Intake(capture=cap,receivers="both",engine=engine,satellite=settings["satellite"])
        refuse(lambda:miss.execute(inputs,stage/"reject"))
        assert (stage/"reject/failure.json").exists() and not (stage/"reject/receipt.json").exists()


def check_list(root,cap,folder,checksum):
    cfg = read_json(folder/"handoff.json")
    source = root/"index.csv"
    expected = [folder.name,checksum,str(cfg["bytes"]),str(len(cfg["files"])+1),cfg["runs"]["base"]["link_id"]]
    with source.open("x",encoding="utf-8-sig",newline="") as g:
        writer = csv.writer(g)
        writer.writerow(["handoff","handoff_sha256","bytes","files","link_id"])
        for index in (1,2,3,4):
            changed = list(expected)
            changed[index] = "0"*64
            writer.writerow(changed)
        writer.writerow(expected)
    out = root/"checked-list"
    flow = Intake(capture=cap,audit_only=True)
    refuse(lambda:handoff_batch(source,out,flow,"0"*64))
    assert not out.exists()
    report = handoff_batch(source,out,flow,sha256(source).upper())
    assert report["batch"]["pinned_items"]==5 and report["batch"]["pinned"]
    assert report["batch"]["jobs"]==5 and report["batch"]["failures"]==4
    results = list(lines(out/"index.jsonl"))
    assert [r["ok"] for r in results]==[False]*4+[True]
    assert results[4]["result"]["pinned"] and results[4]["result"]["source_sha256"]==checksum
    verify_handoff(out,report["sha256"])
    with (out/"index.jsonl").open("ab") as g:
        g.write(b" ")
    refuse(lambda:verify_handoff(out,report["sha256"]))
    for n,bad in enumerate([dict(handoff="A",exe="x"),dict(handoff="A",sha256=""),
                            dict(handoff="//do-not-access/input"),dict(handoff="")]):
        p = root/f"bad-{n}.json"
        save_new(p,[bad])
        refuse(lambda:manifest(p))


def main():
    pair,cap,engine,*extra = [Path(x).resolve(strict=True) for x in sys.argv[1:]]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)/"本地 交接"
        root.mkdir()
        folder,checksum,gnss,radio = fixture(root,pair,cap)
        inputs = dict(handoff=folder)
        pipe = Intake(capture=cap,engine=engine,satellite=Options(prns="3",threads=1,step=500,threshold=10000))
        reject = root/"reject"
        refuse(lambda:pipe.execute(inputs,reject,"0"*64))
        assert (reject/"failure.json").exists() and not (reject/"5g").exists()
        refuse(lambda:pipe.execute(inputs,folder/"analysis"))
        refuse(lambda:pipe.execute({"handoff":folder,"engine":pair},root/"wrong"))
        path = root/"combined"
        report = pipe.execute(inputs,path,checksum.upper())
        assert report["pinned"] and not report["physical"]
        assert report["mapping_status"]=="simulation" and report["profile"]=="srs20"
        cell,sat = [report["analyses"][key] for key in ("5g","b1c")]
        assert cell["counts"]=={"srs.single":[7,7],"srs.five":[1,2]} and sat["segments"]==2
        assert sat["fixes"]==0 and report["status"]=="processed"
        verify(path,SCHEMA,checksum=report["sha256"])
        with (path/"5g/C/measurements.csv").open("ab") as fp:
            fp.write(b"\n")
        refuse(lambda:verify(path,SCHEMA,checksum=report["sha256"]))
        for name,inputs in [("solo",dict(rx=gnss)),("only_rx",dict(rx=radio["base"])),
                            ("only_tx",dict(tx=radio["terminal"]))]:
            handoff = root/name
            digest = deliver.create(handoff,*deliver.plan(capture=cap,**inputs))
            res = pipe.execute(dict(handoff=handoff),root/(name+"-result"),digest)
            if name=="solo":
                assert res["analyses"]["b1c"]["segments"]==2
            else:
                assert res["status"]=="missing_counterpart" and not res["analyses"]
        assert route(dict(runs=dict(rx=dict(profile="prs40"))))==("prs40","decode",None)
        b = root/"batch.json"
        save_new(b,[dict(handoff="solo"),dict(handoff="missing"),dict(handoff="A",sha256=checksum)])
        batch = handoff_batch(b,root/"all",Intake(capture=cap,audit_only=True))
        assert batch["batch"]["pinned_items"]==1 and not batch["batch"]["pinned"]
        assert read_json(root/"all/item-00003/summary.json")["pinned"]
        check_list(root,cap,folder,checksum)
        if extra:
            dual(root,pair,cap,engine,*extra)
        assert read_json(root/"all/summary.json")["failures"]==1
        assert read_json(root/"all/item-00003/summary.json")["status"]=="verified"
        changed = folder/"rogue.exe"
        changed.write_bytes(b"unindexed data")
        refuse(lambda:pipe.execute(dict(handoff=folder),root/"extra",checksum))
        assert not (root/"extra/5g").exists()
    print("validated separate and joint handoffs, both stages, missing/extra files and changed receipts")


if __name__=="__main__":
    main()
