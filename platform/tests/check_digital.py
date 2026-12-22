"""Check the local digital channel with synthetic test tones. No device or OAI build required."""
from pathlib import Path
import csv
import hashlib
import json
import math
import struct
import subprocess
import sys
import tempfile
import uuid


def fixture(root,width):
    p = root/str(width)
    p.mkdir()
    index,wave = p/"slots.csv",p/"wave.c16"
    rate = 30720000 if width==20 else 46080000
    slot = rate//2000
    with index.open("x",encoding="utf8",newline="") as stream, wave.open("xb") as raw:
        w = csv.writer(stream)
        w.writerow("index,sfn,slot,virtual_tick,samples,peak".split(","))
        for n in range(40):
            mag = 411 if n in (0,3) else 0
            raw.write(struct.pack("<hh",mag,0)*slot)
            w.writerow([n,n//20,n%20,slot*n,slot,mag])
    ref = "3440c9a1c19ddf50df57e1eb3e6d418a20f1bef8"
    cfg = dict(schema="toa-lab-oai-wave/v1",format="sc16_le",generator=dict(schema="toa-lab-oai-build/v1",
               commit=ref),commit=ref,profile="prs"+str(width),periods=1,is_full_cycle=False,first_sfn=0,
               sample_rate_hz=rate,tx_center_hz=3604860000 if width==20 else 3604800000,bytes=wave.stat().st_size,
               peak=411,slots_sha256=hashlib.sha256(index.read_bytes()).hexdigest(),
               wave_sha256=hashlib.sha256(wave.read_bytes()).hexdigest())
    path = p/"waveform.json"
    path.write_text(json.dumps(cfg),encoding="utf8")
    return path,rate,cfg


def run(pair,root,job,dry=False,ok=True):
    path = root/(uuid.uuid4().hex+".json")
    path.write_text(json.dumps(job),encoding="utf8")
    p = subprocess.run([pair,"--job",path]+(["--plan"] if dry else []),
                       stdin=subprocess.DEVNULL,capture_output=True,timeout=45)
    last = json.loads(p.stdout.splitlines()[-1])
    assert (not p.returncode)==ok,(p.returncode,last,p.stderr[:200])
    return last


def check(pair,root,width,delay):
    wave,rate,info = fixture(root,width)
    job = dict(schema="toa-lab-pair/v1",link_id=uuid.uuid4().hex,profile="prs"+str(width),
               duration_s=.02,physical=False,digital_delay_samples=delay,project="simulation",point="tones",
               terminal=dict(gain_db=20,out=str(root)),base=dict(gain_db=20,out=str(root),oai_config=str(wave)))
    plan = run(pair,root,job,dry=True)
    assert not plan["physical"] and not plan["remote"] and not plan["device_opened"]
    assert "--sim-oai" in plan["terminal"]["args"] and "--sim-oai" not in plan["base"]["args"]
    for bad in (-1,True,1.5,rate//20000+1):
        run(pair,root,dict(job,digital_delay_samples=bad),dry=True,ok=False)
    run(pair,root,dict(job,profile="srs20"),dry=True,ok=False)
    run(pair,root,dict(job,base=dict(out=str(root),gain_db=20)),dry=True,ok=False)
    end = run(pair,root,job)
    assert end["released"] and not end["physical"]
    folder = Path(end["terminal"]["folder"])
    m = json.loads((folder/"capture.json").read_bytes())
    rb = m["readback"]
    assert m["full_coverage"] and rb["digital_waveform_sha256"]==info["wave_sha256"] and rb["delay_samples"]==delay
    files = list(folder.glob("iq-*.c16"))
    assert len(files)==1
    # Compare preamble to the corresponding samples in the active channel.
    with files[0].open("rb") as f:
        def read(i):
            f.seek(i*4)
            return struct.unpack("<hh",f.read(4))
        lead = rate*2//5
        for d in (0,1,4,129,137,rate//2000-1,rate//2000,rate*3//2000,rate*4//2000):
            a,b = read(lead+delay+d)
            e,g = read(delay+d)
            phi = 2*math.pi*(delay+d)/512 if width==20 else 0.
            amp = 411 if d//(rate//2000) in (0,3) else 0
            assert abs((a-e)-amp*math.cos(phi))<=.500001
            assert abs((b-g)-amp*math.sin(phi))<=.500001
        if delay:
            assert read(lead+delay-1)==read(delay-1)
    next_job = dict(job,link_id=uuid.uuid4().hex,duration_s=.04)
    failed = run(pair,root,next_job,ok=False)
    assert failed["state"]=="failed" and failed["released"]


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)/"数字回放"
        folder.mkdir()
        for bw,delay in ((20,9),(40,0)):
            check(Path(sys.argv[1]).resolve(strict=True),folder,bw,delay)
            print("Verified digital channel",bw,flush=True)
