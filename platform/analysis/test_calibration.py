"""Model arithmetic, disjoint trials, instrument identity and preservation of rejects."""
from pathlib import Path
import sys
import tempfile

from analyze import Pipeline
from artifacts import lines, read_json, save_new, verify
import calibration as cal
import repeat_review as review
from test_measure import refuse, simulate


def cells(tx,rx,bias):
    return dict(tx_db=tx,rx_db=rx,offset_ns=bias)


def algebra():
    inputs = [dict(cells=[cells(x,y,42+2.7*x-1.2*y)]) for x,y in ((0,0),(1,0),(0,1),(1,0))]
    model = cal.fit_parameters(inputs,"affine")
    assert abs(cal.offset(model,.2,.3)-(42+2.7*.2-1.2*.3))<1e-9
    assert cal.offset(model,.8,.8) is None
    assert cal.offset(model,0,-.001) is None
    a = [dict(cells=[cells(10,i,123-i*.08)]) for i in (2,5,7,10)]
    gain = cal.fit_parameters(a,"affine")
    assert abs(cal.offset(gain,10,6)-122.52)<1e-9
    assert cal.offset(gain,9,6) is None and cal.offset(gain,10,1) is None
    refuse(lambda:cal.fit_parameters([dict(cells=[cells(i,2*i,3)]) for i in range(7)],"affine"))
    table = cal.fit_parameters(a,"table")
    assert cal.offset(table,10,6) is None and cal.offset(table,10,7)==123-.56
    v = dict(selected_ns=-20,calibration_status="candidate",tx_db=10,rx_db=7)
    applied = cal.compensate(v,table,7.)
    assert applied["range_m"]<0 and "range_m" not in v
    assert cal.compensate(v,table,888.)["range_m"]==applied["range_m"]
    assert "range_m" not in cal.compensate(dict(v,calibration_status="gain_uncertain"),table,0.)
    assert cal.compensate(dict(v,rx_db=3),table,1.)["calibration_status"]=="unsupported_gain"
    assert cal.stats([]) is None and cal.quality([-3,4])["rmse"]==12.5**.5


def main():
    pair, cap = [Path(x).resolve(strict=True) for x in sys.argv[1:]]
    algebra()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        entries = []
        for i,profile in enumerate(("srs20","srs20","srs40")):
            sub = root/f"synthetic-{i}"
            sub.mkdir()
            p,inputs = simulate(sub,pair,cap,profile)
            result = sub/"result"
            Pipeline(capture=cap).execute(inputs,result)
            entries.append(dict(link_id=p.link,result=result.relative_to(root).as_posix(),
                                distance_m=5.,evidence="test fixture, simulated value"))
        trial = entries[0]
        source = root/trial["result"]
        hold = root/entries[1]["result"]
        train = root/"fit.json"
        data = dict(schema="toa-surveys/v1",installation="fixture only",trials=[trial])
        save_new(train,data)
        folder = root/"models"/"m1"
        res = cal.train(train,folder,"srs.five")
        assert not res["physical"] and res["trials"]==1
        cat = cal.catalogue(folder.parent)
        assert cat[0]["state"]=="verified" and cat[0]["sha256"]==res["sha256"]
        refuse(lambda:cal.apply(folder,source,"fixture only",root/"repeat"))
        refuse(lambda:cal.apply(folder,hold,"other",root/"wrong"))
        refuse(lambda:cal.apply(folder,root/entries[2]["result"],"fixture only",root/"band"))
        refuse(lambda:cal.apply(folder,hold,"fixture only",root/"nolink",distance_m=10.))
        refuse(lambda:cal.apply(folder,hold,"fixture only",root/"wronghash",checksum="0"*64))
        out = root/"ranges"
        r = cal.apply(folder,hold,"fixture only",out,checksum=res["sha256"],distance_m=11.,
                      link_id=entries[1]["link_id"], evidence="deliberately different synthetic truth")
        assert r["rows"]==2 and r["corrected"]==1 and abs(r["holdout"]["mean"]+6)<1e-6
        verify(out,cal.RANGES,checksum=r["sha256"])
        first,partial = lines(out/"ranges.jsonl")
        assert abs(first["range_m"]-5.)<1e-6 and first["selected_ns"]==first["raw_ns"]
        assert partial["status"]=="partial" and "range_m" not in partial
        doc = read_json(out/"report.json")
        assert doc["diagnostic_only"] and doc["truth_m"]==11. and not doc["using_training_trials"]
        report = root/"review"
        result = review.run([source,hold,root/entries[2]["result"]],report)
        verify(report,review.SCHEMA,checksum=result["sha256"])
        html = root/"复核.html"
        flags = ["export",str(report),"--out"]
        receipt = review.main(flags+[str(html),"--sha256",result["sha256"]])
        assert receipt["windows"]==27 and receipt["trials"]==3 and receipt["attempts"]==0
        text = html.read_text("utf8")
        assert result["sha256"] in text and "Content-Security-Policy" in text
        assert '"totals":{"replay":' in text and '"link_id":' not in text
        refuse(lambda:review.main(flags+[str(html)]))
        refuse(lambda:review.main(flags+[str(root/"bad.csv")]))
        refuse(lambda:review.main(flags+[str(root/"bad.html"),"--sha256","0"*64]))
        refuse(lambda:review.main(flags+[str(report/"inside.html")]))
        assert not (root/"bad.html").exists() and not (root/"bad.csv").exists()
        assert html.read_text("utf8")==text and not (report/"inside.html").exists()
        t = read_json(report/"report.json")
        assert len(t["trials"])==3 and len(t["setups"])==2 and len(t["groups"])==4
        assert sum(1 for _ in (report/"windows.csv").open())==28
        entry = t["trials"][0]["measurements"]["srs.five"]
        assert entry["missing"]==1 and entry["singles_per_window"]=={"2":1,"5":1}
        assert entry["usable"]["five_minus_single_median_ns"]["n"]==1
        refuse(lambda:review.run([source,source],root/"duplicate-measurements"))
        points = [dict(first_index=i,periods=1,status="ok",raw_ns=3+i,tx_db=70,rx_db=v,gain_transition=v is None)
                  for i,v in enumerate([20,20,None,25,None,20])]
        windows = list(review.intervals(points))
        assert [q["rows"] for q in windows]==[2,1,1,1,1] and windows[4]["peak_ns"]["median"]==8
        first = dict(points[0],segment=0,sfn=3,phase_ns=2.,first_ns=1.)
        another = dict(first,raw_ns=4.)
        diff = review.paired_delta("prs.guided",first,{"ssb.peak":{0:another}})
        assert diff==dict(prs_minus_ssb_ns=-1.,phase_minus_peak_ns=-1.,first_minus_peak_ns=-2.)
        refuse(lambda:review.paired_delta("prs.guided",first,{"ssb.peak":{0:dict(another,sfn=4)}}))
        group = root/"group"
        compared = cal.compare([source,hold],group,"srs.single")
        assert compared["rows"]==compared["accepted"]==14 and compared["same_fixed_gains"]
        refuse(lambda:cal.compare([source,source],root/"dup","srs.single"))
        save_new(root/"unlabelled.json",dict(data,trials=[dict(result=trial["result"])]))
        refuse(lambda:cal.train(root/"unlabelled.json",root/"no","srs.single"))
        with (folder/"model.json").open("ab") as f:
            f.write(b"\n")
        assert cal.catalogue(folder.parent)[0]["state"]=="invalid"
        refuse(lambda:cal.apply(folder,hold,"fixture only",root/"modified"))
    print("Calibration support, no reused trials, holds real-valued measurements and rejected rows passed")


if __name__=="__main__":
    main()
