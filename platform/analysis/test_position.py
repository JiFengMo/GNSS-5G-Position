"""Numerical, time association, failure and replay acceptance tests. No device I/O."""
from __future__ import annotations

import json
import csv
import math
from fractions import Fraction
from pathlib import Path
import subprocess
import sys
import tempfile

import numpy as np

import joint_position as jp
import match_ranges as mr
from coordinates import ecef,geodetic,lever_arm,Origin
from artifacts import read_json,lines,verify

SOLVER = Path(sys.argv[1]).resolve(strict=True)


def rejected(f):
    try:
        f()
    except (ValueError,KeyError,TypeError,RuntimeError,OSError):
        return
    raise AssertionError("expected explicit refusal")


def math_tests():
    for llh in ([0,0,0],[90,0,1200],[-90,0,-10],[45,-149,56],[-32,170,38],[71,131,517.6]):
        ref = Origin(llh)
        np.testing.assert_allclose(ref.rotation@ref.rotation.T,np.eye(3),atol=1e-14)
        np.testing.assert_allclose(geodetic(ecef(llh)),llh,atol=1e-7,rtol=1e-12)
        p = np.array([251.,11.,3.9])
        np.testing.assert_allclose(ref.to_enu(ref.to_ecef(p)),p,atol=1e-8)
    np.testing.assert_allclose(lever_arm([1.,2.,3.],[0,0,0]),[-2,1,3],atol=1e-14)
    np.testing.assert_allclose(lever_arm([1.,2.,3.],[90,0,0]),[1,2,3],atol=1e-14)
    np.testing.assert_allclose(lever_arm([0.,1.,0.],[0,0,90]),[0,0,1],atol=1e-14)
    np.testing.assert_allclose(lever_arm([1.,0.,0.],[0,90,0]),[0,0,1],atol=1e-14)
    rejected(lambda:jp.normalize({"gnss":"x","dimensions":2}))
    rejected(lambda:jp.normalize({"demo":"static","masks":[{}]}))
    rejected(lambda:jp.normalize({"demo":"circle","masks":[{"drop":["C66"]}]}))
    rejected(lambda:jp.normalize({"demo":"circle","ground_sigma_m":0}))
    rejected(lambda:jp.normalize({"demo":"circle","seed":-1}))
    rejected(lambda:jp.normalize({"gnss":"x","ground":[]}))
    rejected(lambda:jp.normalize({"demo":"circle","gnss":"x"}))
    rejected(lambda:jp.normalize({"gnss":"x","dimensions":True}))
    rejected(lambda:jp.normalize({"demo":"x"}))
    for az,expected in [(350,0),(0,0),(1,0),(10,None),(180,None)]:
        assert jp.blockage({"azimuth_deg":az},1.,0,[dict(azimuth_deg=[345.,10.])])==expected


def native(cfg,requests,ok=True):
    text = "".join(json.dumps(r,allow_nan=False)+"\n" for r in [cfg,*requests])
    p = subprocess.run([str(SOLVER),"--stream"],input=text,encoding="utf8",capture_output=True,timeout=30)
    if not ok:
        assert p.returncode and "Position solver:" in p.stderr
        return
    assert p.returncode==0,p.stderr
    results = [json.loads(r) for r in p.stdout.splitlines()]
    assert results.pop()=={"complete":len(requests)}
    return results


def test_native():
    cfg = dict(schema="toa-position-input/v1",initial_enu=[19,1,1.5],up_m=2.,accel_sd=2.,clock_accel_sd=7.,
               velocity_sd=2.,drift_sd=10.,reset_s=1.,lever=False)
    rng = np.random.default_rng(357)
    for dims in (2,3):
        cfg["dimensions"] = dims
        z = np.array([18.,-3.,2.])
        sat = rng.normal(size=(9,3))*2e7
        sat[:,2] = abs(sat[:,2])
        extra = np.array([1.,5.,4.])
        sd = rng.uniform(.2,3,size=10)
        def epoch(i):
            d = z + np.array([i*.15,i*.2,0])
            data = [dict(id=str(k),enu=x.tolist(),sigma_m=s,
                         range_m=float(np.linalg.norm(d-x)+(-731102.+5*i if k<9 else 0.)))
                    for k,(x,s) in enumerate(zip([*sat,extra],sd))]
            return dict(index=i,dt_s=.5 if i else 0.,reset=not i,satellites=data[:9],nr=data[9])
        one,two = epoch(0),epoch(1)
        two["nr"]["range_m"] += .1
        results = native(cfg,[one,two])
        for label in ("gnss","joint"):
            with_base = label=="joint"
            first = results[0][label+"_wls"]
            assert first["status"]=="ok" and first["valid"]
            np.testing.assert_allclose(first["enu"],z,rtol=0,atol=1e-5)
            assert abs(first["clock_m"]+731102.)<1e-5
            e = results[0][label+"_ekf"]
            assert e["status"]=="initialized" and e["state_sd"][:dims+1]==first["state_sd"]
            points = np.asarray([*sat,extra] if with_base else sat)
            delta = z-points
            length = np.linalg.norm(delta,axis=1)
            clock = np.ones(len(length))
            if with_base:
                clock[-1] = 0.
            h = np.column_stack([(delta/length[:,None])[:,:dims],clock])
            noise = np.diag(sd[:len(points)]**2)
            cov = np.linalg.inv(h.T@np.linalg.inv(noise)@h)
            np.testing.assert_allclose(first["state_sd"],np.sqrt(np.diag(cov)),rtol=2e-6)
            # Independent dense batch update, including correlations and process noise.
            n = dims+1
            p = np.zeros((2*n,2*n))
            p[:n,:n] = cov
            p[n:,n:] = np.diag([4.]*dims+[100.])
            f = np.eye(2*n)
            f[:n,n:] = np.eye(n)*.5
            q = np.kron(np.array([[.5**3/3,.125],[.125,.5]]),np.diag([4.]*dims+[49.]))
            p = f@p@f.T+q
            h = np.column_stack([h,np.zeros_like(h)])
            gain = p@h.T@np.linalg.inv(h@p@h.T+noise)
            obs = [r["range_m"] for r in two["satellites"]+[two["nr"]]][:len(points)]
            value = np.r_[z[:dims],-731102.,np.zeros(n)]+gain@(obs-length+clock*731102.)
            p = (np.eye(2*n)-gain@h)@p
            r = results[1][label+"_ekf"]
            assert r["valid"] and r["status"]=="updated"
            np.testing.assert_allclose(r["state_sd"],np.sqrt(np.diag(p)),rtol=2e-6)
            np.testing.assert_allclose(r["enu"][:dims]+[r["clock_m"]]+r["velocity_mps"][:dims]+[r["clock_drift_mps"]],
                                       value,rtol=1e-8,atol=2e-5)
        empty = [dict(index=i,dt_s=.5,reset=False,satellites=[]) for i in (1,2,3)]
        r = native(cfg,[one,*empty])
        assert all(x["joint_ekf"]["status"]=="prediction_only" and not x["joint_ekf"]["valid"] for x in r[1:3])
        assert r[-1]["joint_ekf"]["status"]=="insufficient"
        r = native(cfg,[one,dict(empty[0],reset=True,dt_s=0.)])
        assert not r[1]["joint_ekf"]["valid"]
        r = native(cfg,[dict(one,satellites=[dict(one["satellites"][0],id=str(k)) for k in range(8)])])
        assert r[0]["gnss_wls"]["status"]=="geometry"
        native(cfg,[dict(one,reset=False)],False)
        native(cfg,[dict(one,satellites=one["satellites"]*2)],False)
        native(cfg,[dict(one,satellites=[dict(one["satellites"][0],sigma_m=0)])],False)
        r = native(cfg,[dict(one,nr=dict(one["nr"],range_m=-.1))])
        assert r[0]["joint_wls"]["rows"]==10
        native(cfg,[dict(one,index=5)],False)


def multi_clock():
    cfg = dict(schema="toa-position-input/v1",initial_enu=[6,7,.5],up_m=.5,accel_sd=2.,clock_accel_sd=7.,
               velocity_sd=2.,drift_sd=10.,reset_s=1.,lever=False)
    point = np.array([8.,-2.,.5])
    sats = np.random.default_rng(72).normal(size=(12,3))*2e7
    scale = dict(C=-731102.,G=2110063.,E=2110009.)
    def epoch(i,names):
        rows = [dict(id=name,system=name[0],enu=sats[int(name[1:])].tolist(),sigma_m=3.,
                     range_m=float(np.linalg.norm(point-sats[int(name[1:])])+scale[name[0]])) for name in names]
        return dict(index=i,dt_s=.2 if i else 0.,reset=not i,satellites=rows)
    b = [f"C{k:02}" for k in range(1,6)]
    g = ["G06","G07","G08"]
    e = ["E09","E10","E11"]
    for dims in (2,3):
        cfg["dimensions"] = dims
        data = [epoch(0,b),epoch(1,["G06","E09"]),epoch(2,b+g+e),epoch(3,e+g),
                epoch(4,[]),epoch(5,b+g+e)]
        ans = native(cfg,data)
        assert ans[0]["gnss_ekf"]["clock_order"]=="C"
        assert ans[1]["gnss_wls"]["status"]=="insufficient"
        assert ans[3]["gnss_wls"]["clock_order"]=="GE"
        assert ans[4]["gnss_ekf"]["status"]=="prediction_only"
        for i,r in enumerate(ans[1:],1):
            f = r["gnss_ekf"]
            assert f["clock_order"]=="CGE" and "clock_m" not in f
            assert f["status"]==("prediction_only" if i==4 else "updated")
            np.testing.assert_allclose(f["enu"],point,rtol=0,atol=2e-5)
            for key,expected in scale.items():
                assert abs(f["clocks_m"][key]-expected)<2e-5
        for row in [ans[2],ans[5]]:
            r = row["joint_wls"]
            assert r["valid"] and len(r["state_sd"])==dims+3
            np.testing.assert_allclose(r["enu"],point,rtol=0,atol=1e-5)
            for key,expected in scale.items():
                assert abs(r["clocks_m"][key]-expected)<1e-5
        # First row of an unknown clock must not move or overconstrain the receiver.
        def H(j):
            line = point-sats[j]
            return (line/np.linalg.norm(line))[:dims]
        design = np.array([np.r_[H(j),1.] for j in range(1,6)])
        variance = 9.*np.linalg.inv(design.T@design)
        variance += np.diag([.2**2*4.+.2**3*4./3]*dims+[.2**2*100.+.2**3*49./3])
        add = [9.+H(j)@variance[:dims,:dims]@H(j) for j in (6,9)]
        np.testing.assert_allclose(np.square(ans[1]["gnss_ekf"]["state_sd"][:dims+3]),
                                   [*np.diag(variance),*add],rtol=2e-6)
        restart = native(cfg,[*data[:2],dict(epoch(2,e+g),reset=True,dt_s=0.)])[-1]["gnss_ekf"]
        assert restart["status"]=="initialized" and restart["clock_order"]=="GE"
        bad = epoch(0,b)
        bad["satellites"][0]["system"]="G"
        native(cfg,[bad],False)


def matching():
    import constellations as cs
    for bad in (dict(gnss_secondary="x"),dict(gnss="x",max_gnss_dt_ms=1.),
                dict(gnss="x",gnss_secondary="y"),dict(gnss="x",gnss_secondary="y",max_gnss_dt_ms=-1.)):
        rejected(lambda:jp.normalize(bad))
    assert all(jp.valid_id(k) for k in ("C63","G32","E36"))
    assert not any(jp.valid_id(k) for k in ("G33","E00","E37","C00","x","G2","E０１"))
    assert cs.nearest([(1,0),(3,1)],2,1)==(None,"ambiguous")
    assert cs.nearest([(1,0),(4,1)],2,1)==((1,0),"candidate")
    assert cs.nearest([(1,0),(4,1)],2,Fraction(1,2))==(None,"outside_tolerance")
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp)
        def src(kind,grid,digest="same"):
            path = p/kind
            if not path.exists():
                (path/"C").mkdir(parents=True)
                with (path/"C/epochs.jsonl").open("x") as f:
                    for i,(seg,tick) in enumerate(grid):
                        print(json.dumps(dict(solution=dict(segment=seg,file_sample=i,device_tick=tick))),file=f)
            meta = dict(epochs=len(grid),master_clock_hz=1000,sample_rate_hz=1000,run_id="a",link_id="b",
                        profile="gnss-b1c",center_hz=1575420000,source="sim",physical=False,full_coverage=False)
            return cs.Source(path,next(s for s,v in cs.FAMILIES.items() if v==kind),"d",meta,dict(input_sha256=digest))
        a = src("b1c",[(0,10),(0,20),(0,30),(1,50)])
        b = src("l1",[(0,8),(0,11),(0,19),(0,21),(0,25),(0,40),(1,32),(2,50)])
        m,report = cs.associate(a,b,5.,p/"check.jsonl")
        assert list(m)==[0] and m[0]["secondary"]==1 and m[0]["delta_ms"]==1.
        assert report["secondary_status"]==dict(matched=1,not_reciprocal=1,ambiguous=3,
                                                 outside_tolerance=2,no_shared_segment=1)
        assert [len(rows) for _,rows,_ in cs.aligned(a,b,m)]==[2,1,1,1]
        rejected(lambda:cs.associate(a,a,1.,p/"reject.jsonl"))
        rejected(lambda:cs.associate(a,src("l1",[],"different"),1.,p/"reject.jsonl"))
    grid = {0:[(Fraction(i),i) for i in (4,5,6)]}
    span = dict(five_g_rx=dict(segment=2,sample=100,stop=600),gnss_axis_start="300",gnss_axis_stop="700",
                units_per_second=100)
    for ul in (False,True):
        journal = []
        for i,tick in enumerate((390,395,403,450,499,501,605,620)):
            journal.append(dict(index=i,file_sample=120+i*50,segment=2,periods=1,range_m=1.-i,
                                tx_cp_tick=tick+100 if ul else 20,rx_tick=15 if ul else tick+100,rx_frac=0.,
                                status="ok",calibration_status="applied"))
        journal.extend([dict(journal[-1],index=8,file_sample=612),dict(journal[-1],index=9,calibration_status="gain_uncertain")])
        spec = dict(rows=10,series="srs.single" if ul else "prs.guided",rate_hz=100)
        tac = dict(gnss_minus_terminal_s=-1,sample_overlaps=[span])
        logs = []
        found,tally = mr.match_rows(journal,spec,tac,grid,Fraction(1,2),logs.append)
        assert sum(tally.values())==len(journal)==len(logs)
        assert sorted(found)==[4,6] and found[4]["index"]==2 and found[4]["range_m"]==-1
        assert found[6]["delta_ms"]==50. and tally["ambiguous_epoch"]==1 and tally["ambiguous_5g"]==2
        assert tally["farther"]==3 and tally["no_shared_coverage"]==1 and tally["no_calibrated_range"]==1
        assert all(z["terminal_event"]==("tx_cp" if ul else "rx") for z in found.values())
        rejected(lambda:mr.match_rows(journal,dict(spec,rows=7),tac,grid,Fraction(1,2),logs.append))
    assert mr.axis(80,[{"gnss":{"stop":80}}],[50],"gnss") is None
    assert mr.choose({},Fraction(102,100),[(Fraction(1),2)],Fraction(1,100))=="outside_tolerance"


def pipeline():
    with tempfile.TemporaryDirectory() as root:
        folder = Path(root)/"分析结果"
        spec = dict(demo="circle",epochs=150,ground_noise_m=0.,sat_noise_m=0.,lever_flu_m=[2.,1.,0.],
                    masks=[dict(drop=["C01","C02","C03","C04","C05"],from_s=7,to_s=8)],
                    reset_epochs=[80],drop_ground=[0,2,3])
        ans = jp.run(spec,SOLVER,folder)
        assert ans["basis"]=="synthetic" and ans["with_ground"]==147
        verify(folder,jp.SCHEMA,checksum=ans["sha256"])
        report = read_json(folder/"report.json")
        assert report["counts"]["segments"]==2 and report["counts"]["excluded_by_mask"]==50
        assert report["channels"]["gnss_wls"]["valid"]==140
        assert report["channels"]["joint_wls"]["valid"]==150
        assert report["channels"]["joint_wls"]["error"]["rmse_3d_m"]<.00002
        assert report["channels"]["without_arm_wls"]["error"]["rmse_3d_m"]>.01
        assert report["channels"]["joint_ekf"]["statuses"]["initialized"]==2
        for k in ("reference_enu","reference_clock_m","spp_enu","truth"):
            assert k not in (folder/"input.jsonl").read_text()
        rejected(lambda:jp.run(spec,SOLVER,folder))
        with (folder/"positions.csv").open("a") as damaged:
            damaged.write("changed")
        rejected(lambda:verify(folder,jp.SCHEMA))
        config = dict(demo="static",dimensions=2,up_m=2.2,base_llh=[40.,116.,80.],epochs=12,sat_noise_m=0.,
                      ground_noise_m=0.,masks=[dict(drop=["C01","C02","C03","C04","C05","C06"],from_s=1.,to_s=2.)])
        alt = folder.parent/"other"
        jp.run(config,SOLVER,alt)
        assert read_json(alt/"report.json")["channels"]["joint_wls"]["valid"]==12
        assert all(z["estimates"]["joint_ekf"]["enu"][2]==2.2 for z in lines(alt/"epochs.jsonl"))


def batch_jobs():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        static = dict(demo="circle",seed=26,epochs=60,sat_noise_m=1.,ground_noise_m=.15,
                      lever_flu_m=[.7,.3,0.])
        spec = [static,dict(static,dimensions=2,up_m=.6),
                dict(static,masks=[dict(drop=["C04","C05","C06","C07","C08"],from_s=2.,to_s=4.)]),
                dict(static,seed=27),dict(static,dimensions=1)]
        tasks = []
        for i,doc in enumerate(spec):
            item = root/f"test-{i}.json"
            item.write_text(json.dumps(doc),encoding="utf8")
            tasks.append(dict(job=item.name))
        path = root/"列表.json"
        path.write_text(json.dumps(tasks),encoding="utf8")
        result = jp.run_batch(path,SOLVER,root/"all")
        assert result["batch"]["failures"]==1
        assert result["comparison"]["groups"]==2 and result["comparison"]["failed_jobs"]==[5]
        assert result["comparison"]["comparison_rows"]==25
        with (root/"all/comparison.csv").open(encoding="utf8",newline="") as f:
            rows = list(csv.DictReader(f))
        assert rows[-1]["ok"]=="0" and rows[-1]["job"]=="5" and not rows[-1]["valid"]
        wls = [d for d in rows if d["channel"]=="gnss_wls"]
        assert [d["group"] for d in wls]==["1","1","1","2"]
        assert [d["valid"] for d in wls]==["60","60","50","60"]
        assert [d["common_valid"] for d in wls]==["50","50","50",""]
        assert [d["common_error_epochs"] for d in wls]==["50","50","50",""]
        # WLS warm starts depend on the last valid solution. After the gap the
        # estimates need not be bit-identical. Recompute each metric from ENU.
        cohort = [i for i in range(60) if not 10<=i<20]
        results = []
        for index,row in enumerate(wls[:3],1):
            with (root/f"all/item-{index:05d}"/"positions.csv").open(encoding="utf8",newline="") as f:
                points = [r for r in csv.DictReader(f) if r["channel"]=="gnss_wls"]
            assert len(points)==60 and all(points[i]["valid"]=="1" for i in cohort)
            total = math.fsum(float(points[i]["error_"+a+"_m"])**2 for i in cohort for a in "enu")
            assert math.isclose(math.sqrt(total/50),float(row["common_rmse_3d_m"]),
                                abs_tol=1e-12,rel_tol=1e-12)
            results.append(points)
        assert results[0][:10]==results[2][:10]
        assert all(r["valid"]=="0" for r in results[2][10:20])
        for i in cohort:
            for key in ("east_m","north_m","up_m"):
                assert abs(float(results[0][i][key])-float(results[2][i][key]))<2e-6
        assert wls[0]["common_rmse_3d_m"]!=wls[0]["rmse_3d_m"]
        verify(root/"all",jp.BATCH_SCHEMA,checksum=result["sha256"])
        rejected(lambda:jp.run_batch(path,SOLVER,root/"all/nested"))
        assert not (root/"all/nested").exists()
        verify(root/"all",jp.BATCH_SCHEMA,checksum=result["sha256"])
        for marker in ("capture.json","pair.json","handoff.json","plan.json"):
            source = root/marker.split(".")[0]
            source.mkdir()
            (source/marker).write_text("{}")
            rejected(lambda:jp.run_batch(path,SOLVER,source/"nested/sub"))
            assert not (source/"nested").exists()
        with (root/"all/item-00001/positions.csv").open("a") as f:
            f.write("extra")
        rejected(lambda:verify(root/"all",jp.BATCH_SCHEMA))


if __name__=="__main__":
    math_tests()
    test_native()
    multi_clock()
    matching()
    pipeline()
    batch_jobs()
    print("PASS WGS84, lever, QR, EKF batch covariance, degeneracy, gaps, both timing directions, 2D/3D, holdout")
