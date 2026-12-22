"""File-only 2:1 or 3:1 anti-aliased copy for the 15.36 MS/s SSB decoder.

Sample k is centred on full-rate sample d*k. PRS never reads this copy.
"""
import csv
from pathlib import Path
import numpy as np

R = 48
u = 2*6.0/30.72
TAPS = u*np.sinc(u*np.arange(-R,R+1))*np.kaiser(2*R+1,8.6)
TAPS /= TAPS.sum()


def chunks(iq, block=None, *, decimation=2):
    d = decimation
    if type(d) is not int or d not in (2, 3):
        raise ValueError("expected 2:1 or 3:1 decimation")
    if block is None:
        block = 262144*d
    if len(iq)%d or block%d or block < d:
        raise ValueError("sample and block lengths must be divisible by decimation")
    # Same 6 MHz cutoff and time aperture at both rates. A full odd-length
    # support around every output centre avoids block-boundary transients.
    radius = 24*d
    taps = TAPS
    if d == 3:
        cutoff = 2*6.0/46.08
        taps = cutoff*np.sinc(cutoff*np.arange(-radius,radius+1))*np.kaiser(2*radius+1,8.6)
        taps /= taps.sum()
    for lo in range(0,len(iq),block):
        hi = min(len(iq),lo+block)
        part = iq[max(lo-radius,0):hi+radius].astype(np.float64)
        x = np.pad(part, ((max(0,radius-lo),max(0,hi+radius-len(iq))),(0,0)))
        # Odd tap count and symmetric extension by zeros remove group delay.
        y = np.stack([np.convolve(c,taps,mode="valid")[::d] for c in x.T],axis=1)
        y = np.rint(y)
        if y.min() < -32768 or y.max() > 32767 or len(y)*d != hi-lo:
            raise ValueError("SSB view clipped or lost alignment")
        yield y.astype("<i2")


def make(iq, first, fs, center, folder):
    """Supply a derived sample index. The original RX blocks are audited separately."""
    d = round(fs/15_360_000)
    if d not in (2,3) or abs(fs-d*15_360_000) >= .5 or len(iq)%d:
        raise ValueError("expected full blocks at 30.72 or 46.08 MS/s")
    folder = Path(folder)
    folder.mkdir()
    path = folder/"ssb.c16"
    count = 0
    with path.open("xb") as f, (folder/"blocks.csv").open("x",newline="",encoding="utf-8") as stream:
        rows = csv.writer(stream)
        rows.writerow("block,file_offset_bytes,samples,hardware_sample,time_full_s,time_frac_s".split(","))
        for i, y in enumerate(chunks(iq, decimation=d)):
            tick = first+d*count
            t = tick/fs
            rows.writerow([i,4*count,len(y),tick//d,int(t),t-int(t)])
            y.tofile(f)
            count += len(y)
    if d*count != len(iq) or path.stat().st_size != count*4:
        raise ValueError("incomplete SSB view")
    meta = dict(tag="raw_iq_capture",format="sc16_le",fs_hz=fs/d,center_freq_hz=center,
                nsamps=count,ts_first=first//d,complete=1,ts_first_frac=(first%d)/d,
                ssb_scs_khz=30,ssb_period_ms=20,ssb_freq_offset_hz=0,target_pci=0,nr_band=78)
    path.with_suffix(".meta.txt").write_text("".join(f"{k}={v}\n" for k,v in meta.items()),encoding="ascii")
    return path
