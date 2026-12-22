"""Local, offline reference conversion. No downloads, playback transmission or radio access.

Source: https://github.com/tomojitakasu/PocketSDR/tree/23c91c732365a3668d303656de95a36e7604b58a/sample
Check the operator-provided archives against the exact samples used for this regression.
The SHA-256 values identify the inputs, not a cryptographic assertion of the publisher.
"""
import argparse
import hashlib
import json
from math import gcd
from pathlib import Path
import shutil
import subprocess
from zipfile import ZipFile

import numpy as np
import scipy
from scipy.signal import resample_poly

GPS = "L1L2_20220114_004440_8MHz.zip"
GAL = "E1E5B_20220114_005501_24MHz.zip"
CASES = {GPS:("0141cc5538b14b1b17a39c191e84dbbf4b8b1f417d826ee312ec6934554d1792",
               "L1_20220114_004440_8MHz_I.bin",8000000,1,2000000),
         GAL:("cca1a2fb3360a352cedd51795d680585059433385862582281c85103e3bc0af3",
               "E1_20220114_005501_24MHz_IQ.bin",24000000,2,0)}
SCALE = 1024


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(file):
    with file.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def convert(z,file,fs,stride,out,rate):
    # Read exactly 30 seconds. A full millisecond of overlap on each side
    # exceeds both polyphase filters and preserves the phase of the mixer.
    g = gcd(fs,rate)
    p,q = rate//g,fs//g
    ms,step = fs//1000,fs//5
    pad = rate//1000
    total = 30*fs
    check(step%q==ms%q==ms%4==0 and z.getinfo(file).file_size>=total*stride,"bad size or phase")
    def baseband(raw):
        v = np.frombuffer(raw,dtype="i1")
        check(np.all(np.abs(v.astype(np.int16))<=3),"changed frontend word format")
        if stride==1:
            # The public GPS sample is real, IF = +fs/4.
            x = v.astype(np.complex64)
            x[1::4] *= -1j
            x[2::4] *= -1
            x[3::4] *= 1j
            return x
        # The PocketSDR IQ dump's Q sign is reversed by its reader.
        return v[::2].astype(np.float32)-1j*v[1::2].astype(np.float32)
    peak = count = 0
    with z.open(file) as source,out.open("xb") as target:
        history = bytes(ms*stride)
        carry = source.read(ms*stride)
        for n in range(0,total,step):
            take = source.read((step if n+step<total else step-ms)*stride)
            buf = carry + take
            block,carry = buf[:step*stride],buf[step*stride:] or bytes(ms*stride)
            check(len(block)==step*stride and len(carry)==ms*stride,"truncated capture")
            x = baseband(history+block+carry)
            y = resample_poly(x,p,q,window=("kaiser",5.0))[pad:-pad]
            history = block[-ms*stride:]
            check(len(y)==rate//5 and np.isfinite(y).all(),"resampling failure")
            values = np.rint(y.view(np.float32)*SCALE)
            peak = max(peak,int(np.max(np.abs(values))))
            check(peak<32768,"sc16 overflow")
            target.write(values.astype("<i2").tobytes())
            count += len(y)
        while source.read(1<<20):
            pass  # complete ZIP CRC validation
    check(count==30*rate and out.stat().st_size==count*4,"bad output")
    return dict(samples=count,peak=peak,p=p,q=q,overlap_ms=1,scale=SCALE,seconds=30,
                downconversion="I*exp(-j*pi*n/2)" if stride==1 else "I-jQ",
                method="scipy.signal.resample_poly, Kaiser 5.0, round to nearest even")


def prepare(archive,dest,rate,capture=None):
    sha,name,fs,stride,carrier = CASES[archive.name]
    check(digest(archive)==sha,"use the recorded public archive")
    check(rate in (4092000,16368000) and not dest.exists(),"use a fresh directory")
    check(not capture or rate==16368000,"use the gnss-l1 template for platform replay")
    dest.parent.mkdir(parents=True,exist_ok=True)
    check(shutil.disk_usage(dest.parent).free>55_000_000_000+240*rate,"space reserve")
    dest.mkdir()
    output = dest/"reference.c16"
    with ZipFile(archive) as z:
        description = convert(z,name,fs,stride,output,rate)
    description.update(archive=archive.name,archive_sha256=sha,entry=name,fs_in_hz=fs,if_in_hz=carrier,
                       fs_out_hz=rate,sha256=digest(output),numpy=np.__version__,scipy=scipy.__version__,
                       physical=False,basis="public recording imported offline")
    if capture:
        cmd = [capture,"run","--source","file","--input",output,"--profile","gnss-l1",
               "--gain","0","--role","terminal","--duration","0","--out",dest,
               "--project","public-sample","--point",archive.stem.split("_")[0],"--volume-mib","128","--fast"]
        with (dest/"import.jsonl").open("xb") as log:
            subprocess.run(cmd,check=True,stdout=log,timeout=240)
        doc = json.loads((dest/"import.jsonl").read_bytes().splitlines()[-1])
        check(doc["source"]=="file" and doc["state"]=="completed" and doc["full_coverage"] and
              doc["released"] and int(doc["samples"])==30*rate,"incomplete import")
        description.update(input=doc["folder"],parts=doc["part_count"])
    (dest/"fixture.json").write_text(json.dumps(description,indent=2),"utf-8")
    print(json.dumps(description),flush=True)


if __name__=="__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("archive",type=Path)
    ap.add_argument("dest",type=Path)
    ap.add_argument("--rate",type=int,default=16368000)
    ap.add_argument("--capture",type=Path,help="optional trusted file-only toa-capture")
    args = ap.parse_args()
    prepare(args.archive.resolve(),args.dest.resolve(),args.rate,args.capture.resolve() if args.capture else None)
