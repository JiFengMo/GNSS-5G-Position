"""Reproducible file-only PRS/SRS link. The receiver never reads truth.json."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import tempfile

import numpy as np
import nr_sounding as nr

RATE = "15360000.011967678"
BASE = 2**53 + 23111
FIXED = {"prs": 125.375, "srs": 104.625}
METRES = 299792458 / float(RATE)


def write(path, value):
    path.write_text(json.dumps(value, allow_nan=False, indent=2)+"\n", encoding="utf8")


def channel(x, delay):
    """Aperiodic propagation by centered 129-tap sinc convolution on the padded TX slot."""
    whole = int(np.floor(delay))
    k = np.arange(-64,65)
    h = np.sinc(k-(delay-whole))*np.kaiser(129, 8.6)
    return np.convolve(np.pad(x,(512+whole,512-whole)), h/h.sum(), mode="same")


def generate(directory, txdir, epoch, distance_m, *, bias=0., snr=None, seed=0,
             echo=None, mute=False):
    """Generate independent RX files. Bias is UE clock minus gNB clock in samples."""
    rng = np.random.default_rng(seed)
    plan = dict(profile=nr.PROFILE_ID, kind="simulation", epoch=epoch, setup="sim24-1",
                gnb="sim-gnb", ue="sim-ue")
    directory.mkdir()
    truth = dict(distance_m=distance_m,clock_bias_samples=bias,seed=seed,
                 fixed_samples=FIXED,echo=echo,snr_per_re_db=snr,muted=mute)
    for signal,p in nr.PROFILES.items():
        seq = np.fromfile(txdir/f"{signal}.c16",dtype="<i2").reshape(-1,2)
        x=(seq[:,0]+1j*seq[:,1])/4096
        # Capture starts independently in each direction. Leave half-sample alignment in metadata.
        frac = .5 if signal=="prs" else 0.
        offset = bias if signal=="prs" else -bias
        delay = FIXED[signal]+distance_m/METRES+offset-frac
        y = channel(x,delay)
        if echo is not None:
            gap,scale = echo
            y += scale*channel(x, delay+gap)
        # Convert the TX-centred waveform to the receiver LO. Random unknown phase per direction.
        f = p["tx_center_hz"] - p["rx_center_hz"]
        y *= np.exp(1j*(rng.uniform(-np.pi,np.pi)+2*np.pi*f*np.arange(len(y))/nr.FS))
        if mute:
            y.fill(0)
        if snr is not None:
            sigma = 10**(-snr/20)/np.sqrt(2)
            y += sigma*(rng.normal(size=len(y))+1j*rng.normal(size=len(y)))
        payload = nr.sc16(2048*y).tobytes()
        (directory/f"{signal}.c16").write_bytes(payload)
        slot_tick = BASE + p["slot"]*nr.SLOT
        source,dest = ("sim-gnb","sim-ue") if signal=="prs" else ("sim-ue","sim-gnb")
        cp = nr.cp_start(signal)
        event = dict(signal=signal, epoch=epoch, slot=p["slot"], sfn=302, rate_hz=RATE)
        plan[signal] = dict(
            tx=dict(**event, node=source, status="ok", muted=False, sent_samples=nr.SLOT,
                    slot_start_tick=str(slot_tick),
                    symbol=p["first_symbol"], cp_tick=str(slot_tick+cp), center_hz=p["tx_center_hz"]),
            rx=dict(**event, node=dest, format="sc16_le", continuous=True, samples=len(y),
                    sha256=hashlib.sha256(payload).hexdigest(), center_hz=p["rx_center_hz"],
                    first_sample=str(slot_tick-512), first_frac=frac, predicted_cp=512+cp))
    write(directory/"events.json",plan)
    write(directory/"truth.json",truth)


def run(out,trials,seed):
    out.mkdir(parents=True)
    tx=out/"tx"
    nr.export(tx)
    ref_m, target_m = 2.,32.
    ref_ns = ref_m/.299792458
    generate(out/"zero",tx,"zero",ref_m,seed=seed)
    zero = nr.analyze(out/"zero")
    write(out/"reference.json",zero)
    generate(out/"target",tx,"target",target_m,bias=2.25,seed=seed+1)
    target=nr.analyze(out/"target",zero=zero,reference_ns=ref_ns)
    write(out/"measured.json",target)
    cases = {"clean":{}, "snr20":dict(snr=20.), "snr5":dict(snr=5.),
             "weak_echo":dict(snr=20.,echo=(5.5,.35)),
             "echo":dict(snr=20.,echo=(5.5,1.4)), "noise_only":dict(snr=5.,mute=True)}
    summary,rows={},[]
    for label,params in cases.items():
        err=[]
        for i in range(trials):
            distance=ref_m+1+(i*13.137)%80
            # Reuse the same distance, phase and noise across scenarios.
            bias=3.5*np.sin(1+i)
            row=dict(case=label,trial=i,truth_m=distance,ue_bias_samples=float(bias))
            with tempfile.TemporaryDirectory(dir=out) as tmp:
                d=Path(tmp)/"rx"
                generate(d,tx,f"{label}-{i}",distance,bias=bias,seed=seed+2+i,**params)
                try:
                    result=nr.analyze(d,zero=zero,reference_ns=ref_ns)
                    row["detected"]=True
                    if not params.get("mute"):
                        e=result["propagation_ns"]*.299792458-distance
                        row.update(error_m=e,raw_ns=result["raw_ns"],status=result["status"])
                        if result["status"]=="ok":
                            err.append(e)
                except nr.NoDetection as exc:
                    row.update(detected=False,reason=str(exc))
            rows.append(row)
        summary[label]=dict(trials=trials,parameters=params,valid_ranges=len(err),
                         paired_detections=sum(r["detected"] for r in rows if r["case"]==label),
                         rmse_m=float(np.mean(np.square(err))**.5) if err else None,
                         p95_abs_m=float(np.percentile(np.abs(err),95)) if err else None)
    write(out/"trials.json",rows)
    report=dict(seed=seed,python=platform.python_version(),numpy=np.__version__,
                kind="simulation",fixed_reference_m=ref_m, target_m=target_m,
                target_estimate_m=target["distance_m"], results=summary)
    write(out/"summary.json",report)
    return report


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out",type=Path)
    parser.add_argument("--trials",type=int,default=100)
    parser.add_argument("--seed",type=int,default=20261218)
    args=parser.parse_args()
    if args.trials<1:
        parser.error("trials must be positive")
    print(json.dumps(run(args.out,args.trials,args.seed),indent=2))
