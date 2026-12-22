"""Receiver-only SSB decoding. Split at actual discontinuities and use overlapping bounded views."""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, asdict
from fractions import Fraction
from pathlib import Path
import csv
import os
import shutil
import tempfile
from collections import deque
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from artifacts import (DATA, HERE, NR, environment, code_versions, sha256, ensure, save_new,
                       atomic_line, finish, verify)
from ssb import recover_previous
from prs20 import ssb_view

SCHEMA = "toa-internal-ssb/v1"


@dataclass(frozen=True)
class Search:
    seconds: int = 6
    recover: bool = False
    path_fit: bool = False
    sib1: bool = False
    keep_views: bool = False
    workers: int = 0
    separate_paths: bool = False

    def threads(self):
        ensure(type(self.workers) is int and 0<=self.workers<=16, "scan workers must be 0..16")
        return self.workers or min(8, max(1,(os.cpu_count() or 2)//2))

    def identity(self, record, replay):
        self.threads()
        ensure(1 <= self.seconds <= 20, "SSB split must be 1 to 20 seconds")
        paths = [HERE/"downlink.py", HERE/"artifacts.py", HERE/"ssb.py", NR/"prs20/ssb_view.py",
                 DATA/"recording.py"]
        if self.sib1:
            paths.append(NR/"decode_sib1_rach.py")
        return dict(options=asdict(self), rx_sha256=record.manifest_digest,
                    link_id=record.plan["link_id"], executable_sha256=replay.build,
                    environment=environment(), code=code_versions(paths))


class Slice:
    """The anti-alias filter asks for overlapping slices, never a complete long capture."""
    def __init__(self, record, sample, count):
        self.record, self.sample, self.count = record, sample, count

    def __len__(self):
        return self.count

    def __getitem__(self, key):
        a, b, d = key.indices(self.count)
        ensure(d == 1 and a < b, "invalid IQ filter window")
        return self.record.read(self.sample+a, b-a)


def tick(x, factor):
    return (int(x["rx_tick"]) + Fraction(x["rx_frac"])) * factor


def identity(x):
    return tuple(x[k] for k in ("epoch", "pci", "sfn", "half_frame", "ssb_index"))


def add_path(primary, alternative, factor):
    ensure(len(primary) == len(alternative), "additional first-path pass changed SSB count")
    for x, opt in zip(primary, alternative):
        fit = opt["path_fit"]
        ensure(identity(x) == identity(opt) and x["mib_payload"] == opt["mib_payload"],
               "different PBCH in diagnostic pass")
        delta = (float(fit["first_samp"])-float(fit["main_samp"]))*factor
        ensure(abs(float(tick(opt, factor)-tick(x, factor))-delta) < 1e-5, "unexpected path timestamp")
        x["path_fit"] = fit
        if fit["used"] == "1":
            x.update(first_tick=opt["rx_tick"], first_frac=opt["rx_frac"])


def segments(record, seconds):
    d = record.rate//15_360_000
    ensure(d in (2,3) and record.tps == 1 and record.rate == 15_360_000*d, "unexpected SSB rate")
    edge = record.rate//25
    for s in record.segments:
        size = s.count - s.count%d
        width = record.rate*seconds
        for i in range(0, max(1, size), width):
            hi = min(i+width, size)
            start, stop = max(0, i-edge), min(size, hi+edge)
            yield dict(segment=s.index, factor=d, from_sample=s.sample+start, count=stop-start,
                       first_tick=s.first_tick+start, own_from=s.first_tick+i, own_to=s.first_tick+hi,
                       discarded_tail=s.count-size if hi == size else 0,
                       segment_start=i == 0, segment_end=hi == size)


def filtered_chunks(source,d,workers):
    """Same tap support, floating point convolution and rounding as ssb_view.chunks.

    Bound pending input apertures and restore the source order before writing.
    Each read opens a separate handle. Only the full continuous interval may
    supply halo samples, irrespective of the raw part or worker boundary.
    """
    ensure(type(workers) is int and 1<=workers<=16 and d in (2,3) and
           len(source)>0 and len(source)%d==0,"invalid filter window")
    block = 262144*d
    radius = 24*d
    taps = ssb_view.TAPS
    if d==3:
        u = 2*6./46.08
        taps = u*np.sinc(u*np.arange(-radius,radius+1))*np.kaiser(2*radius+1,8.6)
        taps /= taps.sum()
    def one(start):
        stop = min(len(source),start+block)
        data = source[max(0,start-radius):min(len(source),stop+radius)].astype(np.float64)
        x = np.pad(data,((max(0,radius-start),max(0,stop+radius-len(source))),(0,0)))
        y = np.rint(np.stack([np.convolve(c,taps,mode="valid")[::d] for c in x.T],axis=1))
        ensure(len(y)*d==stop-start and y.min()>=-32768 and y.max()<=32767,"SSB view clipped or lost alignment")
        return y.astype("<i2")
    depth = min(workers,6)
    with ThreadPoolExecutor(max_workers=depth,thread_name_prefix="ssb-fir") as pool:
        pending = deque()
        for block_start in range(0,len(source),block):
            pending.append(pool.submit(one,block_start))
            if len(pending)>=depth:
                yield pending.popleft().result()
        while pending:
            yield pending.popleft().result()


def filtered_view(part,first,fs,center,folder,workers):
    """Keep the reference implementation available for a direct serial comparison."""
    if workers==1:
        return ssb_view.make(part,first,fs,center,folder)
    d = round(fs/15_360_000)
    ensure(abs(fs-d*15_360_000)<.5,"unexpected sample clock")
    folder.mkdir()
    dest = folder/"ssb.c16"
    done = 0
    with dest.open("xb") as raw,(folder/"blocks.csv").open("x",newline="",encoding="utf8") as idx:
        writer = csv.writer(idx)
        writer.writerow("block,file_offset_bytes,samples,hardware_sample,time_full_s,time_frac_s".split(","))
        for i,chunk in enumerate(filtered_chunks(part,d,workers)):
            tick = first+d*done
            t = tick/fs
            writer.writerow([i,4*done,len(chunk),tick//d,int(t),t-int(t)])
            chunk.tofile(raw)
            done += len(chunk)
    ensure(done*d==len(part) and dest.stat().st_size==4*done,"incomplete SSB view")
    meta = dict(tag="raw_iq_capture",format="sc16_le",fs_hz=fs/d,center_freq_hz=center,
        nsamps=done,ts_first=first//d,complete=1,ts_first_frac=(first%d)/d,
        ssb_scs_khz=30,ssb_period_ms=20,ssb_freq_offset_hz=0,target_pci=0,nr_band=78)
    with dest.with_suffix(".meta.txt").open("x",encoding="ascii") as f:
        for k,v in meta.items():
            f.write(f"{k}={v}\n")
    return dest


def do_view(record, desc, options, replay, folder, scratch):
    d = desc["factor"]
    folder.mkdir()
    desc.update(status="short", decoded=0, retained=0, recovered=0)
    if desc["count"] < record.rate//1000:
        return []
    ensure(shutil.disk_usage(scratch).free >= 4*desc["count"]//d + (256 << 20),
           "not enough free space for a temporary SSB view")
    epoch = record.plan["link_id"]
    part = Slice(record, desc["from_sample"], desc["count"])
    workers = options.threads()
    desc["workers"] = workers
    view = filtered_view(part, desc["first_tick"], record.hz, record.center, Path(scratch)/"view",workers)
    desc.update(view_sha256=sha256(view), meta_sha256=sha256(view.with_suffix(".meta.txt")),
                blocks_sha256=sha256(view.parent/"blocks.csv"))
    if options.path_fit and not options.separate_paths:
        obs,alternative = replay.run(view,folder/"combined",epoch,combined=True,workers=workers)
        add_path(obs,alternative,d)
    else:
        obs = replay.run(view,folder/"peak",epoch,workers=workers)
        if options.path_fit and obs:
            add_path(obs,replay.run(view,folder/"paths",epoch,first=True,workers=workers),d)
    desc.update(status="processed", decoded=len(obs))
    if options.sib1:
        desc["sib1"] = replay.run(view, folder/"sib1", epoch, sib=True)
    retained = []
    for row in obs:
        rx = tick(row, d)
        if desc["own_from"] <= rx < desc["own_to"]:
            retained.append(row)
    desc["retained"] = len(retained)
    if options.recover and desc["segment_start"]:
        anchor = min((x for x in retained if int(x["sfn"])%2 == 0 and
                      x["pci"] == x["half_frame"] == x["ssb_index"] == "0"),
                     key=lambda x: tick(x,d), default=None)
        if anchor:
            check = recover_previous(replay, view, folder/"previous", epoch, anchor)
            desc["prior_check"] = check["status"]
            x = check["accepted"]
            if x and desc["own_from"] <= tick(x,d) < desc["own_to"]:
                x.update(anchor_sfn=anchor["sfn"], uses_future_anchor=True)
                retained.insert(0, x)
                desc["recovered"] = 1
    return retained


def collect(record, replay, options, out, notify=lambda *_: None):
    """The C receiver can only see a filtered copy of one continuous segment at a time."""
    out = Path(out)
    provenance = options.identity(record, replay)
    out.mkdir(parents=True, exist_ok=False)
    summary = dict(views=0, decoded=0, recovered=0, short=0, original_samples=record.count,
                   discarded_tail=0, segments=len(record.segments))
    with (out/"windows.jsonl").open("x", encoding="utf8", newline="\n") as windows, \
         (out/"observations.jsonl").open("x", encoding="utf8", newline="\n") as results:
        for i, desc in enumerate(segments(record, options.seconds)):
            desc["window"] = i
            notify("ssb", desc["from_sample"], record.count)
            folder = out/f"v{i:06d}"
            context = nullcontext(folder) if options.keep_views else tempfile.TemporaryDirectory(dir=out)
            with context as scratch:
                obs = do_view(record, desc, options, replay, folder, scratch)
            for row in obs:
                atomic_line(results, dict(window=i, segment=desc["segment"], observation=row))
            atomic_line(windows, desc)
            summary["views"] += 1
            summary["decoded"] += desc["retained"]
            summary["recovered"] += desc["recovered"]
            summary["discarded_tail"] += desc["discarded_tail"]
            summary["short"] += desc["status"] == "short"
    record.assert_unchanged()
    ensure(options.identity(record, replay) == provenance, "code changed during decoding")
    save_new(out/"summary.json", summary)
    return finish(out, SCHEMA, provenance)


def reuse(record, replay, options, folder, checksum=None):
    return verify(folder, SCHEMA, options.identity(record, replay), checksum)
