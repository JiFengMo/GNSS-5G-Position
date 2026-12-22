"""Optional digital end-to-end acceptance with local, generated OAI cycles, no hardware or network."""
import argparse
from pathlib import Path
import sys
import uuid
import subprocess
import json

import numpy as np

from artifacts import ensure,read_json,save_new,sha256,lines,verify
from audit import Pair
from analyze import Pipeline,SCHEMA
from downlink import Search


def exercise(bins,manifest,out,delay,periods):
    ext = ".exe" if sys.platform=="win32" else ""
    cap = (bins/("toa-capture"+ext)).resolve(strict=True)
    pair = (bins/("toa-pair"+ext)).resolve(strict=True)
    replay = (bins/("replay_toa_iq"+ext)).resolve(strict=True)
    info = read_json(manifest)
    ensure(2<=periods<=info["periods"],"select at least two available periods")
    out.mkdir(exist_ok=False,parents=True)
    cfg = dict(schema="toa-lab-pair/v1",link_id=uuid.uuid4().hex,profile=info["profile"],physical=False,
               duration_s=periods/50,project="数字波形回归",point="回放",volume_mib=16,
               base=dict(gain_db=20,out=str(out),oai_config=str(manifest)),terminal=dict(gain_db=20,out=str(out)),
               digital_delay_samples=delay)
    save_new(out/"job.json",cfg)
    with (out/"controller.jsonl").open("xb") as log:
        subprocess.run([pair,"--job",out/"job.json"],stdout=log,timeout=90,check=True)
    final = list(lines(out/"controller.jsonl"))[-1]
    ensure(final["state"]=="completed" and final["released"] and not final["physical"],"invalid fixture")
    src = dict(pair=Path(final["folder"]),base=Path(final["base"]["folder"]),terminal=Path(final["terminal"]["folder"]))
    p = Pair(*src.values(),cap)
    ensure(not p.physical and p.event_count==periods*(2 if p.prs else 1) and p.completed,"event count")
    rb = p.rx.capture["readback"]
    ensure(rb["digital_waveform_sha256"]==info["wave_sha256"] and rb["delay_samples"]==delay,"wrong loop source")
    # Take the noise directly from the 400 ms lead, compare the actual
    # ADC words against an independent complex oscillator across all volumes.
    rate = p.rate
    length = rate//50
    f = p.template["tx_center_hz"]-p.template["rx_center_hz"]
    omega = np.arange(length)*2j*np.pi*f/rate
    rotation = np.exp(omega)
    raw = np.memmap(manifest.parent/"wave.c16",mode="r",dtype="<i2").reshape(-1,2)
    first = (p.start+p.delta)-p.record.segments[0].first_tick+delay
    noise = p.record.read(delay,length).astype(np.int32)
    error = 0
    for j in range(periods):
        x = raw[j*length:(j+1)*length]
        z = (x[:,0]+1j*x[:,1])*np.roll(rotation,-delay)
        expected = np.clip(np.column_stack([z.real,z.imag]).round()+noise,-32768,32767)
        data = p.record.read(first+j*length,length)
        error = max(error,int(np.max(np.abs(expected-data))))
    ensure(error<=(1 if f else 0),"incorrect digital mixing, noise, scaling, delay or sample count")
    flow = Pipeline(capture=cap,replay=replay,options=Search(recover=True,path_fit=True,sib1=True),predict=True)
    result = flow.execute(src,out/"delays")
    verify(out/"delays",SCHEMA,checksum=result["sha256"])
    report = read_json(out/"delays/C/report.json")
    ensure(not report["unexpected_controls"] and report["provenance"]=="simulation","incorrect detection mode")
    errors = {}
    for r in lines(out/"delays/C/diagnostics.jsonl"):
        key = r["signal"]+"."+r["method"]
        row = errors.setdefault(key,dict(raw_ns=[],phase_ns=[],first_ns=[]))
        for k in row:
            row[k].append((r[k]*1e-9*rate-delay) if r.get(k) is not None else None)
    log = dict(physical=False,error_unit="original_rx_samples",digital_samples=length*periods,max_component_difference=error,
               period_count=periods,injected_samples=delay,nominal_rate_hz=rate,sample_errors=errors,
               oai_sha256=info["wave_sha256"],counts=result["counts"],result_sha256=result["sha256"])
    save_new(out/"comparison.json",log)
    print(json.dumps(log,allow_nan=False),flush=True)
    key = "prs.guided" if p.prs else "ssb.peak"
    ensure(result["counts"][key]==[periods,periods] and
           all(x is not None and abs(x)<.1 for x in errors[key]["raw_ns"]),"incorrect digital reference delay")
    for series in (["ssb.peak","prs.guided"] if p.prs else ["ssb.peak"]):
        ensure(all(x is not None and abs(x)<.1 for x in errors[series]["phase_ns"]),
               "missing or incorrect digital phase-slope estimate")
    # Withhold controller logs and verify the terminal alone finds the correct integer shift.
    reuse = Pipeline(capture=cap,replay=replay,options=flow.options,stage="measure",predict=True,independent=True)
    other = reuse.execute(dict(terminal=src["terminal"],base=src["base"],decoded=out/"delays/B"),out/"independent")
    ensure(other["mapping"]["status"]=="resolved" and other["mapping"]["rx_minus_tx_s"]==p.offset and
           sha256(out/"independent/C/measurements.csv")==sha256(out/"delays/C/measurements.csv"),
           "independent replay differs")


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for opt in ("bin","manifest","out"):
        parser.add_argument("--"+opt,type=Path,required=True)
    parser.add_argument("--delay",type=int,default=9)
    parser.add_argument("--periods",type=int,default=4)
    args = parser.parse_args()
    exercise(args.bin.resolve(),args.manifest.resolve(strict=True),args.out.resolve(),args.delay,args.periods)
