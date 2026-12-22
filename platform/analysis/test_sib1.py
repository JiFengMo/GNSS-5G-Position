"""Independent n78 test downlink on both full-rate A profiles. No RF or OAI."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import numpy as np

from artifacts import NR, lines, verify
from analyze import Pipeline, SCHEMA
from downlink import Search, filtered_view
from ssb import Replay

# py3gpp 0.6.0, nrBCH(unpackbits(0x7f608c),1023,1,8,0,0), packed MSB first.
# The same call with PCI 84 reproduces the reference module's BCH_N78.
PCI0 = ("1513851a945e6198fba8f191e0d58f23292f8c75b9261c7ca8620d38c79462ce5da4f8fe"
        "cdad68f7dce979b3b31f1645b04920403104c4c25ef254cb458f2a791513851a945e6198"
        "fba8f191e0d58f23292f8c75b9261c7ca8620d38c79462ce5da4f8fecdad68f7dce979b3")
src = importlib.util.spec_from_file_location("independent_nr",NR.parent/"tests/test_replay_sib1.py")
v = importlib.util.module_from_spec(src)
src.loader.exec_module(v)
v.PCI = 0


def waveform(path,d,invert):
    """Grid, CP and carrier are assembled independently of the platform receiver."""
    fs = d*15360000
    n = d*v.FFT
    start = v.FRAME_1023+5*v.SLOT_SAMPLES+2*v.FFT+44+36
    pdcch = v.PDCCH_START+5*v.SLOT_SAMPLES
    buffer = np.zeros(d*(pdcch+v.SLOT_SAMPLES+1024),complex)

    def put(start,grid,cp):
        bins = np.zeros(n,complex)
        for k,s in grid.items():
            bins[k] = s
        samples = np.fft.ifft(bins)*n*90
        waveform = np.r_[samples[-cp*d:],samples]
        buffer[start*d:start*d+len(waveform)] = waveform
        return start+v.FFT+cp

    for grid in v.ssb_symbols(True,pci=0,bch=PCI0):
        start = put(start,grid,36)
    start = pdcch
    first = v.CORESET_FIRST_SC+12
    for grid,cp in zip(v.pdcch_symbols(first),(44,36)):
        start = put(start,grid,cp)
    for grid in v.pdsch_symbols(invert,True,first):
        start = put(start,grid,36)
    assert start==pdcch+v.SLOT_SAMPLES
    buffer *= np.exp(2j*np.pi*v.CFO*np.arange(len(buffer))/fs)
    raw = np.rint(np.c_[buffer.real,buffer.imag])
    assert np.abs(raw).max()<32768
    with path.open("xb") as f:
        raw.astype("<i2").tofile(f)


def make(root,cap,d,invert):
    profile = {2:"ssb20",3:"ssb40"}[d]
    root.mkdir(parents=True)
    data = root/"输入.c16"
    waveform(data,d,invert)
    result = subprocess.check_output([cap,"run","--source","file","--input",str(data),"--fast",
             "--profile",profile,"--role","terminal","--duration","0","--volume-mib","1",
             "--out",str(root),"--project","离线解码"],timeout=25)
    info = json.loads(result.splitlines()[-1])
    plan = json.loads((Path(info["folder"])/"plan.json").read_bytes())
    assert plan["source"]=="file" and not plan["physical"] and info["state"]=="completed"
    return Path(info["folder"])


def check(out,invert):
    window, = list(lines(out/"B/windows.jsonl"))
    row, = list(lines(out/"B/observations.jsonl"))
    ssb = row["observation"]
    assert ssb["mib_payload"]=="0x7f608c" and ssb["pci"]=="0" and ssb["sfn"]=="1023"
    assert window["decoded"]==1 and window["retained"]==1
    assert not (out/"C").exists()
    sib = window["sib1"]
    if invert:
        assert sib["status"]=="no_verified_tb" and not sib["blocks"] and sib["rrc"] is None
        assert "sib1_tb: status=crc_fail" in (out/"B/v000000/sib1/rx.log").read_text()
    else:
        assert sib["status"]=="tb_crc_ok" and sib["blocks"][0]["hex"]==v.TB_N78
        assert sib["rrc"]["status"]=="decoded"
        fields = sib["rrc"]["fields"]
        assert fields["rrc_message"]=="systemInformationBlockType1"
        assert fields["rach-ConfigCommon"]["rach-ConfigGeneric"]["prach-ConfigurationIndex"]==98


def ordered_scan(replay,folder,d):
    """Force queue reuse, silent spans, recovered PBCH and non-aligned read splits."""
    rng = np.random.default_rng(2123)
    one = np.fromfile(folder/"输入.c16","<i2").reshape(-1,2)
    size = 15_360_000*d//100
    length = max(4*size,((len(one)+size-1)//size)*size)
    assert len(one)<length
    # The repeated SSB vector exercises loss and reacquisition. This is a
    # kernel regression, not a valid measurement or an assumed SFN sequence.
    raw = rng.integers(-12,13,size=(5*length+7*d,2),dtype=np.int16)
    raw[length:3*length] = 0
    for j in (0,3,4):
        raw[j*length:j*length+len(one)] = one
    params = (raw,7*d+1,d*15_360_000,3_604_800_000)
    view = filtered_view(*params,folder/"serial",1)
    for threads in (2,8):
        alt = filtered_view(*params,folder/f"fir{threads}",threads)
        for file in view.parent.iterdir():
            assert (alt.parent/file.name).read_bytes()==file.read_bytes()
    engine = Replay(replay)
    epoch = "5"*32
    main = engine.run(view,folder/"old0",epoch)
    first = engine.run(view,folder/"old1",epoch,first=True)
    assert 2<=len(main)==len(first)
    log = (folder/"old1/rx.log").read_bytes().splitlines()
    for n in (1,2,3,8,16):
        target = folder/f"threads{n}"
        new_main,new_first = engine.run(view,target,epoch,combined=True,workers=n)
        assert main==new_main and first==new_first
        assert [x for x in (target/"rx.log").read_bytes().splitlines() if not x.startswith(b"toa_main: ")]==log
    for args in (["--scan-workers","17"],["--scan-workers","0"],["--scan-workers","1","--scan-workers","1"],
                 ["--both-paths","--first-path"],["--scan-workers","-1"]):
        r = subprocess.run([replay,view.name,"--toa-rx",epoch,"--ssb-lpf",*args],cwd=view.parent,
                           stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=10)
        assert r.returncode==1 and not r.stdout


def run(cap,replay,root):
    for d in (2,3):
        for flip in (0,1):
            folder = root/f"factor-{d}-flip-{flip}"
            rx = make(folder,cap,d,flip)
            out = folder/"解码"
            pipe = Pipeline(replay=replay,stage="decode",options=Search(path_fit=True,sib1=True))
            pipe.execute(dict(rx=rx),out)
            verify(out,SCHEMA)
            check(out,flip)
            if not flip:
                ordered_scan(replay,folder,d)
            print(d,flip,"passed",flush=True)


if __name__=="__main__":
    with TemporaryDirectory() as tmp:
        run(*[Path(p).resolve(strict=True) for p in sys.argv[1:]],Path(tmp))
