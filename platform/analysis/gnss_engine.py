"""Private BeiDou B1C processing on verified, possibly divided sc16 captures."""
from __future__ import annotations

from dataclasses import dataclass, asdict
import hashlib
import os
from pathlib import Path
import re
import subprocess
import threading

from artifacts import (DATA, HERE, ensure, sha256, code_versions, environment, lines,
                       save_new, finish, verify)
from recording import Recording, number

SCHEMA = "toa-internal-b1c-events/v1"


def satellites(text):
    parts = str(text).split(",")
    values = set()
    for k in parts:
        ensure(re.fullmatch(r"[1-9][0-9]?(?:-[1-9][0-9]?)?",k.strip()), "invalid PRN selection")
        endpoints = [int(x) for x in k.split("-")]
        ensure(1<=endpoints[0]<=endpoints[-1]<=63, "B1C PRNs must be between 1 and 63")
        add = set(range(endpoints[0],endpoints[-1]+1))
        ensure(not values & add, "repeated satellite")
        values.update(add)
    return sorted(values)


@dataclass(frozen=True)
class Options:
    prns: str = "1-63"
    threads: int = 8
    step: int = 50
    threshold: float = 10.
    if_hz: float = 0.
    period_ms: int = 200
    elevation: float = 5.

    def validate(self):
        satellites(self.prns)
        ensure(self.step in (25,50,100,200,250,400,500) and type(self.step) is int and
               type(self.threads) is int and 1<=self.threads<=63 and 0.01<=self.threshold<=1e6
               and abs(self.if_hz)<=100000 and type(self.period_ms) is int and 10<=self.period_ms<=10000
               and -90<=self.elevation<=89, "invalid B1C parameters")

    def arguments(self, rate, count):
        self.validate()
        return ["--rate",str(rate),"--samples",str(count),"--prns",",".join(map(str,satellites(self.prns))),
                "--threads",str(self.threads),"--step",str(self.step),"--threshold",str(self.threshold),
                "--if",str(self.if_hz),"--period",str(self.period_ms),"--elevation",str(self.elevation)]


def read_input(path):
    rx = Recording(path)
    profiles = {"gnss-l1":16368000,"gnss-b1c":4092000}
    ensure(profiles.get(rx.template["id"])==rx.rate and abs(rx.center-1575420000)<=1.
           and rx.plan["role"]=="terminal" and rx.rate*rx.tps==32736000, "select an L1/B1C recording")
    return rx


def identity(rx, options, exe):
    options.validate()
    return dict(input_sha256=rx.manifest_digest, run_id=rx.plan["run_id"], executable_sha256=sha256(exe),
                source=rx.plan["source"], options=asdict(options), environment=environment(),
                code=code_versions([HERE/"gnss_engine.py", HERE/"artifacts.py", DATA/"recording.py"]))


class StreamHash:
    """Hash the bytes actually handed to the demodulator, respecting original volumes."""
    def __init__(self, rx):
        self.parts = rx.manifest["parts"]
        self.h = hashlib.sha256()
        self.index = self.current = self.total = 0

    def add(self, buf):
        while len(buf):
            part = self.parts[self.index]
            size = number(part["bytes"])
            n = min(len(buf), size-self.current)
            ensure(n>0,"unexpected volume length")
            self.h.update(buf[:n])
            buf = buf[n:]
            self.current += n
            self.total += n
            if self.current==size:
                ensure(self.h.hexdigest()==part["sha256"], "changed IQ while demodulating")
                self.h = hashlib.sha256()
                self.index += 1
                self.current = 0


def demodulate(rx, segment, check, options, exe, out, notify):
    """Start a new tracking generation on each side of an actual timestamp gap."""
    name = f"segment-{segment.index:06d}"
    events = out/(name+".jsonl")
    errors = out/(name+".log")
    args = [str(exe),*options.arguments(rx.hz,segment.count)]
    failures = []
    with events.open("xb") as data, errors.open("xb") as log:
        child = subprocess.Popen(args,stdin=subprocess.PIPE,stdout=data,stderr=log,
                                 creationflags=subprocess.CREATE_NO_WINDOW if os.name=="nt" else 0)
        def send():
            try:
                with child.stdin as stream:
                    for _, iq in rx.chunks(segment):
                        buf = memoryview(iq).cast("B")
                        check.add(buf)
                        ensure(stream.write(buf)==len(buf),"short IQ write")
            except BaseException as error:
                failures.append(error)
        worker = threading.Thread(target=send,name="B1C input",daemon=True)
        worker.start()
        try:
            while child.poll() is None:
                notify("b1c", min(check.total//4,rx.count-1), rx.count)
                try:
                    child.wait(timeout=.3)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if child.poll() is None:
                child.kill()
            child.wait()
            worker.join()
    if failures and not isinstance(failures[0],BrokenPipeError):
        raise failures[0]
    ensure(child.returncode==0, "native B1C engine failed: "+errors.read_text(errors="replace")[:450])
    ensure(not failures and check.total==segment.stop*4, "engine did not consume this segment")
    last = None
    for item in lines(events):
        ensure(last is None or last["kind"]!="complete","events after segment end")
        last = item
    ensure(last and last["kind"]=="complete" and number(last["data"]["samples"])==segment.count
           and last["data"]["rate_hz"]==rx.hz,"missing or mismatched processing receipt")
    return dict(segment=segment.index, events=events.name, file_sample=segment.sample,
                first_tick=segment.first_tick, lost_before=segment.lost_before,
                ticks_per_sample=rx.tps, samples=segment.count, frames=number(last["data"]["frames"]),
                fixes=number(last["data"]["fixes"]))


def fresh(rx, options, exe, out, notify=lambda *_:None):
    provenance = identity(rx,options,exe)
    out.mkdir()
    check = StreamHash(rx)
    records = [demodulate(rx,s,check,options,exe,out,notify) for s in rx.segments]
    ensure(check.total==4*rx.count and check.index==len(rx.parts),"unconsumed IQ data")
    ensure(sha256(rx.path/"capture.json")==rx.manifest_digest and provenance==identity(rx,options,exe),
           "record or processor changed")
    save_new(out/"summary.json",dict(run_id=rx.plan["run_id"],rate_hz=rx.hz,segments=records,
             samples=rx.count, chronological=rx.chronological, clock_hz=rx.hz*rx.tps,
             valid_fixes=sum(x["fixes"] for x in records),valid_frames=sum(x["frames"] for x in records)))
    notify("b1c",rx.count,rx.count)
    return finish(out,SCHEMA,provenance)


def reuse(rx, options, exe, folder, expected=None):
    return verify(folder,SCHEMA,identity(rx,options,exe),expected)
