"""Cross-check modular matching by exhaustive enumeration and fresh RF-free trials."""
from fractions import Fraction
from pathlib import Path
from random import Random
import sys
import tempfile
from types import SimpleNamespace

from analyze import Pipeline, SCHEMA
from artifacts import read_json, save_new, verify, atomic_line
from independent import Independent, solutions, edge_offset, interval
from test_measure import refuse, simulate
from audit import signal_rows


def brute_force():
    rnd = Random(1648)
    for rate in (30720000,46080000):
        for i in range(140):
            cp = rate*11+rate//480
            n = rnd.randrange(30000)
            count = rnd.randrange(1,43000)
            offset = rnd.randrange(-800,800)
            first = rnd.randrange(1024)
            sfn = (first+2*n+(i%4==3))%1024
            rx = cp+n*(rate//50)+offset*rate+Fraction(rnd.randint(-rate//750,rate//750),1)+Fraction(5,9)
            expected = set()
            for j in range(count):
                if (first+2*j)%1024!=sfn:
                    continue
                seconds = (rx-cp-j*(rate//50))/rate
                if abs(seconds-round(seconds))<Fraction(1,1000):
                    expected.add(round(seconds))
            result,_ = solutions(rx,sfn,cp,first,rate,count)
            actual = {result[0]-256*j for j in range(result[1])} if result else set()
            assert expected==actual, (expected,actual)
        r = solutions(4*rate,1022,rate,1022,rate,12801)[0]
        assert r==(3,2,150)
        assert solutions(4*rate+rate//1000,1022,rate,1022,rate,12801)[0] is None


def uplink_grid():
    for shift in (-90,0,4,30000):
        start = 13*50
        at = start+50*shift
        full = interval(range(at,at+150),start,150)
        middle = interval(range(at+50,at+100),start,150)
        late = interval(range(at+50,at+150),start,150)
        assert full["robust_unique"] and full["lowest_s"]==shift==full["highest_s"]
        assert not middle["robust_unique"] and middle["count"]==3
        assert late["count"]==2 and not late["robust_unique"]
        weak = interval([at,at+50,at+106,at+149],start,150)
        assert weak["count"]==1 and not weak["robust_unique"]
        assert interval([at,at+155],start,150)["conflict"]
        assert interval([at+2],start,1)["conflict"]
        refuse(lambda:interval([at,at],start,150))
    assert interval([],100,100)["count"]==0
    rnd = Random(17)
    for i in range(1000):
        k = rnd.randint(1,501)
        candidates = sorted(rnd.sample(range(-180,300),rnd.randint(1,18)))
        data = interval(candidates,0,k)
        matched = [s for s in range(-20,20) if all(0<=q-s*50<k for q in candidates)]
        assert len(matched)==data["count"]
        if data["robust_unique"]:
            for omit in candidates:
                leave = [s for s in range(-20,20) if all(0<=q-s*50<k for q in candidates if q!=omit)]
                assert matched==leave


def reference(out):
    p = SimpleNamespace(rate=30720000,physical=False)
    obj = dict(schema="toa-reference-edges/v1",physical=False,clock_mode="common",epoch="external test")
    for k,t in (("rx",45),("tx",50)):
        edges = [dict(device_tick=(10+i)*p.rate-1,reference_second=t+i) for i in range(3)]
        obj[k] = dict(instrument="test",run_id=k,capture_sha256=k,edges=edges)
        setattr(p,k,SimpleNamespace(plan=dict(run_id=k,clock_mode="common"),digest=k,
                 journal=[dict(type="pps",labelled=True,edge_tick=r["device_tick"]) for r in edges]))
    path = out/"edge.json"
    save_new(path,obj)
    assert edge_offset(p,path)==5
    obj["rx"]["edges"][0]["reference_second"] += 1
    changed = out/"jump.json"
    save_new(changed,obj)
    refuse(lambda:edge_offset(p,changed))
    obj["rx"]["edges"].pop(0)
    obj["rx"]["capture_sha256"]="stale"
    changed = out/"obsolete.json"
    save_new(changed,obj)
    refuse(lambda:edge_offset(p,changed))


def independent_dl(root, inputs, cap, offset):
    # Synthetic, explicit anchors. The demo waveform itself contains no real MIB.
    p = Independent(inputs["base"],inputs["terminal"],cap)
    raw = []
    for ev in signal_rows(p.tx):
        if ev["signal"]=="ssb":
            rx = Fraction(int(ev["cp_tick"])+offset*p.rate+9,p.rate//15360000)
            raw.append(dict(epoch=p.link, sfn=ev["sfn"], pci="0", half_frame="0", ssb_index="0",
                            rx_tick=str(int(rx)), rx_frac=str(rx-int(rx)), source="track"))
    raw[0]["source"]="search"
    for name, rows, status in (("all",raw,"resolved"),("empty",[],"insufficient_pbch"),
                ("dup",raw[:1]+raw[:1],"insufficient_pbch"),
                ("outlier",raw+[dict(raw[0],sfn="4")],"conflict"),
                ("prior",raw[:1]+[dict(raw[1],source="redecode")],"insufficient_pbch")):
        test = root/name
        test.mkdir()
        with (test/"observations.jsonl").open("x",encoding="utf-8") as stream:
            for r in rows:
                atomic_line(stream,dict(observation=r,segment=0))
        duty = Independent(inputs["base"],inputs["terminal"],cap)
        valid = duty.resolve(test,test)
        assert duty.mapping["status"]==status and valid==(status=="resolved"),duty.mapping
        if valid:
            assert duty.offset==offset


def main():
    pair, cap, replay = [Path(x).resolve(strict=True) for x in sys.argv[1:]]
    brute_force()
    uplink_grid()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        reference(root)
        for profile in ("prs20","srs40"):
            linked,paths = simulate(root,pair,cap,profile)
            inputs = {k:v for k,v in paths.items() if k!="pair"}
            flow = Pipeline(independent=True,capture=cap,replay=replay)
            out = root/("ind-"+profile)
            receipt = flow.execute(inputs,out)
            verify(out,SCHEMA,checksum=receipt["sha256"])
            if profile=="prs20":
                assert not (out/"C").exists()
                assert receipt["mapping"]["status"]=="insufficient_pbch"
                independent_dl(root,inputs,cap,linked.offset)
                other = inputs
            else:
                assert receipt["mapping"]["status"]=="resolved"
                assert receipt["mapping"]["source"]=="srs_grid_and_extent"
                assert receipt["mapping"]["rx_minus_tx_s"]==linked.offset
                assert receipt["mapping"]["srs_grid"]["anchors"]==7
                assert receipt["counts"]["srs.single"]==[7,7] and receipt["provenance"]=="simulation"
                refuse(lambda:Independent(inputs["base"],other["terminal"],cap))
            refuse(lambda:flow.execute(paths,root/"nonindependent"))
            assert read_json(out/"audit.json")["whole_seconds_verified"] is False
    print("Independent 5G grid, SFN, ambiguity, reference records and unresolved inputs passed")


if __name__=="__main__":
    main()
