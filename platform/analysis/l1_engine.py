"""Offline GPS L1 C/A and Galileo E1-B tracking. Physical gaps start new arcs."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, asdict
import os
from pathlib import Path
import re
import subprocess
import threading

from artifacts import (DATA, HERE, ensure, code_versions, environment, finish, lines,
                       save_new, sha256, verify)
from gnss_engine import StreamHash

SCHEMA = "toa-internal-l1-events/v1"
FAMILY = {"G": 32, "E": 36}


def satellites(selection):
    result = []
    for key in selection.strip().split(","):
        key = key.strip()
        if key in ("G","E","GE"):
            result.extend(f"{s}{n:02d}" for s in key for n in range(1,FAMILY[s]+1))
        else:
            ensure(re.fullmatch("[GE][0-9]{2}",key) and 0<int(key[1:])<=FAMILY[key[0]],
                   "expected G, E, GE or G01..G32 / E01..E36")
            result.append(key)
    ensure(result and len(result)==len(set(result)),"duplicate channels")
    return result


@dataclass(frozen=True)
class Tracking:
    channels: str = "GE"
    threshold: float = 34.
    max_doppler: float = 8000.
    retry_ms: int = 60000
    if_hz: float = 0.
    period_ms: int = 200
    phase_ms: int = 0

    def validate(self):
        satellites(self.channels)
        ensure(type(self.period_ms) is int and 20<=self.period_ms<=10000 and not self.period_ms%4 and
               type(self.phase_ms) is int and 0<=self.phase_ms<self.period_ms and not self.phase_ms%4 and
               type(self.retry_ms) is int and (self.retry_ms==0 or 1000<=self.retry_ms<=3600000) and
               20<=self.threshold<=80 and 1000<=self.max_doppler<=12000 and abs(self.if_hz)<=100000,
               "L1 options out of range, period and phase must be multiples of 4 ms")

    def parameters(self):
        result = asdict(self)
        result["satellites"] = satellites(result.pop("channels"))
        return result

    def args(self,rate,count):
        ensure(rate in (4092000,16368000),"L1 sampling rate")
        result = ["track","--rate",str(int(rate)),"--samples",str(count)]
        for k,v in self.parameters().items():
            result.extend(("--"+k.replace("_","-"),",".join(v) if isinstance(v,list) else str(v)))
        return result


def identity(rx, settings, exe):
    settings.validate()
    return dict(input_sha256=rx.manifest_digest, run_id=rx.plan["run_id"], executable_sha256=sha256(exe),
                source=rx.plan["source"], options=settings.parameters(), environment=environment(),
                code=code_versions([HERE/"gnss_engine.py",HERE/"l1_engine.py",HERE/"artifacts.py",DATA/"recording.py"]))


def check_segment(path,seg,rate,settings):
    events = lines(path)
    meta = next(events,None)
    expected = dict(kind="header",schema="toa-l1-track/v1",samples=seg.count,rate=rate,**settings.parameters())
    ensure(meta and all(meta.get(k)==value for k,value in expected.items()),"wrong L1 tracking header")
    current = {key:Counter(acquired=0,failed=0,lost=0,frames=0) for key in meta["satellites"]}
    arcs = {}
    total = clipped = quantized = errors = 0
    completed = False
    step = int(rate)//1000
    for row in events:
        ensure(not completed,"events after L1 receipt")
        if row["kind"]=="complete":
            ensure(row["samples"]==seg.count==total==quantized and clipped==row["clipped_components"]
                   and row["channels"]==[dict(sat=name,**v) for name,v in current.items()],
                   "L1 tracking totals differ")
            completed = True
            continue
        start = row["ms"]
        ensure(row["kind"]=="block" and start*step==total and row["samples"]==min(100*step,seg.count-total),
               "invalid tracking block")
        total += row["samples"]
        for level in row["levels"]:
            ensure(level["sample"]==quantized and 0<level["n"]<=100*step and
                   0<=level["clipped_components"]<=level["n"]*2 and level["gain"]>0,"decoder level record")
            quantized += level["n"]
            clipped += level["clipped_components"]
        ensure(total<=quantized<=min(seg.count,total+8*step),"invalid L1 lookahead")
        for e in row["events"]:
            name = e["sat"]
            v = current[name]
            ensure(start<=e["ms"]<start+100 and e["ms"]*step<total,"event outside L1 block")
            kind = e["kind"]
            if kind=="acquisition":
                ensure(name not in arcs,"acquisition during an active arc")
                if e["locked"]:
                    v["acquired"] += 1
                    arcs[name] = v["acquired"]
                    ensure(e["state"]["arc"]==arcs[name],"invalid arc id")
                else:
                    v["failed"] += 1
                continue
            ensure(e["arc"]==arcs.get(name),"missing tracking acquisition")
            if kind=="lost":
                v["lost"] += 1
                del arcs[name]
            elif kind=="frame":
                ensure((240 if name[0]=="G" else 128)==e["bits"]==4*len(e["data"]) and
                       re.fullmatch("[0-9A-F]+",e["data"]) and e["state"]["arc"]==e["arc"] and
                       e["state"]["sat"]==name and e["state"]["ms"]==e["ms"],"L1 payload mismatch")
                v["frames"] += 1
            else:
                ensure(kind=="decode_error","unexpected navigation event")
                errors += 1
        seen = set()
        for trk in row["tracks"]:
            key = trk["sat"],trk["ms"]
            ensure(key not in seen and key[0] in current and start<=key[1]<start+100
                   and key[1]*step<total and key[1]%settings.period_ms==settings.phase_ms
                   and 0<trk["arc"]<=current[key[0]]["acquired"],"duplicate or invalid L1 tracking row")
            seen.add(key)
    ensure(completed,"missing L1 tracking receipt")
    return dict(segment=seg.index,file_sample=seg.sample,first_tick=seg.first_tick,events=path.name,
                samples=total,lost_before=seg.lost_before,ticks_per_sample=seg.ticks_per_sample,
                clipped_components=clipped,channels=current,revision=meta["revision"],decode_errors=errors,
                frames=sum(v["frames"] for v in current.values()))


def flags():
    return subprocess.CREATE_NO_WINDOW if os.name=="nt" else 0


def send_iq(rx,seg,check,exe,settings,folder,notify):
    key = folder/f"segment-{seg.index:06d}"
    path = key.with_suffix(".jsonl")
    log = key.with_suffix(".log")
    with path.open("xb") as target, log.open("xb") as errors:
        cmd = [str(exe),*settings.args(rx.hz,seg.count)]
        with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=target,stderr=errors,creationflags=flags()) as p:
            failures = []
            def send():
                try:
                    with p.stdin as stream:
                        for _,iq in rx.chunks(seg):
                            view = memoryview(iq).cast("B")
                            check.add(view)
                            ensure(stream.write(view)==len(view),"incomplete L1 IQ transfer")
                except BaseException as error:
                    failures.append(error)
            worker = threading.Thread(target=send,name="L1 input",daemon=True)
            worker.start()
            try:
                while p.poll() is None:
                    notify("l1",min(check.total//4,rx.count-1),rx.count)
                    try:
                        p.wait(timeout=.25)
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                if p.poll() is None:
                    p.kill()
                p.wait()
                worker.join()
    if failures and not isinstance(failures[0],BrokenPipeError):
        raise failures[0]
    ensure(not failures and p.returncode==0 and check.total==seg.stop*4,
           "L1 demodulation failed: "+log.read_text(errors="replace")[:460])
    return check_segment(path,seg,rx.hz,settings)


def fresh(rx,settings,exe,out,notify=lambda *_:None):
    provenance = identity(rx,settings,exe)
    out.mkdir()
    check = StreamHash(rx)
    segments = [send_iq(rx,s,check,exe,settings,out,notify) for s in rx.segments]
    ensure(check.total==4*rx.count and check.index==len(rx.parts),"unconsumed L1 samples")
    ensure(sha256(rx.path/"capture.json")==rx.manifest_digest and provenance==identity(rx,settings,exe),
           "recording or L1 engine changed")
    save_new(out/"summary.json",dict(run_id=rx.plan["run_id"],samples=rx.count,rate_hz=rx.hz,
             chronological=rx.chronological,clock_hz=rx.tps*rx.hz,segments=segments,
             clipped_components=sum(s["clipped_components"] for s in segments),
             valid_frames=sum(s["frames"] for s in segments),
             locked=sorted({n for s in segments for n,v in s["channels"].items() if v["acquired"]})))
    notify("l1",rx.count,rx.count)
    return finish(out,SCHEMA,provenance)


def reuse(rx,settings,exe,folder,expected=None):
    return verify(folder,SCHEMA,identity(rx,settings,exe),expected)
