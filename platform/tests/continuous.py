"""Dual-terminal simulation. Exercise rolling volumes, markers, gains, manual stop and verification.

No hardware, no network, no temporary removal. Allow 250 MB/s plus margin and
50 GB reserve on the selected volume. The requested seconds are a test goal,
the actual end of each lane is recorded without truncation.
"""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import time
import uuid
import json

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"data"))
from recording import Recording, sha256, save_new, ensure
from timeline import timeline


def scale_events(total):
    sequence = []
    for n,value in enumerate((1.5,10.,30.)):
        for action,step in (("arrive",1),("depart",3)):
            sequence.append(((step+n*4)/14*total,dict(op="mark",kind=action,id=uuid.uuid4().hex,
                      distance_m=value,point=f"模拟静态{n+1}",note="simulation, no surveyed distance")))
    sequence.extend([(total*.18,dict(op="gain",db=25)),(total*.46,dict(op="mode",mode="track")),
                     (total*.78,dict(op="gain",db=20)),(total*.84,dict(op="mode",mode="tune")),
                     (total*.93,dict(op="mark",kind="pass",point="模拟绕站",id=uuid.uuid4().hex))])
    return sorted(sequence,key=lambda a:a[0])


def read_stream(name,proc,events):
    try:
        for raw in proc.stdout:
            events.put((name,time.monotonic(),json.loads(raw)))
    except BaseException as exc:
        events.put((name,time.monotonic(),dict(type="stream_error",reason=str(exc))))
    finally:
        events.put((name,time.monotonic(),dict(type="end_of_pipe")))


class Lane:
    def __init__(self,folder,name,command,events,plan,commands):
        self.out = folder
        self.name = name
        self.proc = None
        self.commands = list(commands)
        self.counts = Counter()
        self.markers = {}
        self.gains = []
        self.progress = []
        self.result = None
        self.stop = self.end = None
        self.measured = None
        self.plan = plan
        self.stream = (folder/(name+".jsonl")).open("x",encoding="utf8",newline="\n")
        self.err = (folder/(name+".log")).open("xb")
        self.start = time.monotonic()
        self.proc = subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=self.err)
        self.thread = threading.Thread(target=read_stream,args=(name,self.proc,events),daemon=True)
        self.thread.start()

    def send(self,msg):
        self.proc.stdin.write((json.dumps(msg)+"\n").encode("ascii"))
        self.proc.stdin.flush()

    def process(self,now,event,duration):
        t = event["type"]
        self.stream.write(json.dumps(dict(host_s=now-self.start,message=event),ensure_ascii=False)+"\n")
        self.stream.flush()
        self.counts[t] += 1
        ensure(t not in ("rejected","stream_error","error","lock_failure"),"unexpected "+str(event)[:1000])
        if t=="receiving" and self.measured is None:
            self.measured = now
        elif t=="progress":
            self.progress.append(event)
            ensure(int(event["free_bytes"])>51_000_000_000,"working space reserve")
            while self.commands and event["seconds"]>=self.commands[0][0]:
                self.send(self.commands.pop(0)[1])
            if self.stop is None and event["seconds"]>=duration:
                self.send(dict(op="stop"))
                self.stop = time.monotonic()
        elif t=="result":
            self.result = event
        elif t=="end_of_pipe":
            self.end = now
        elif t=="marker":
            self.markers[event["id"]] = event
        elif t=="gain_transition":
            self.gains.append(float(event["gain_db"]))

    def close(self):
        if self.proc.poll() is None:
            try:
                if self.stop is None:
                    self.send(dict(op="stop"))
                self.proc.wait(timeout=8)
            except (OSError,subprocess.TimeoutExpired):
                self.proc.kill()
                self.proc.wait(timeout=5)
        self.thread.join(timeout=2)
        self.stream.close()
        self.proc.stdin.close()
        self.proc.stdout.close()
        self.err.close()

    def inspect(self,exe,labels,seconds):
        r = self.result
        ensure(self.proc.returncode==0 and r and r["released"] and r["state"]=="stopped","incomplete manual stop")
        ensure(self.stop and self.measured and self.end and not self.commands,"missing timing evidence")
        ensure(self.markers.keys()==labels and self.gains[:1]==[25.] and 20. in self.gains,"missing marker or gain evidence")
        folder = Path(r["folder"])
        chk = json.loads(subprocess.check_output([str(exe),"verify",str(folder)],timeout=300))
        ensure(chk["continuous"] and chk["segments"]==1 and int(chk["samples"])==int(r["samples"]),
               "non-contiguous stream")
        ensure(int(r["known_lost_samples"])==0 and not self.counts["gap"],"missing samples")
        rx = Recording(folder)
        duration = rx.count/rx.rate
        ensure(not rx.plan["physical"] and rx.plan["source"]=="sim" and rx.plan["direction"]=="rx" and
               rx.count==int(r["samples"]) and seconds<=duration<=seconds+3., "unexpected recording")
        events = timeline(rx=rx)
        ensure(all(r["position"]=="mapped" for r in events["markers"]["rx"]), "marker outside sample range")
        save_new(self.out/(self.name+"-timeline.json"),events)
        ensure(not any(int(row["lost_samples"]) or row["unknown_gaps"] for row in self.progress),
               "loss indicated by progress")
        return dict(profile=self.name,elapsed_s=self.end-self.start,data_duration_s=duration,
                    start_to_first_s=self.measured-self.start,stop_to_exit_s=self.end-self.stop,
                    raw_MBps=4*rx.count/(self.end-self.start)/1e6,planned_MBps=4*rx.rate/1e6,
                    raw_bytes=rx.count*4,markers=len(self.markers),gain_changes=len(self.gains),
                    min_free_bytes=min(int(e["free_bytes"]) for e in self.progress),
                    max_queue=int(r["queue_high_water"]),counts=dict(self.counts),verification=chk,
                    directory=str(folder),manifest_sha256=rx.manifest_digest)


def exercise(binary,output,duration,volume):
    ensure(12<=duration<=3600 and 16<=volume<=4096,"unsupported test duration or volume size")
    root = output.resolve()
    exe = binary.resolve(strict=True)
    root.mkdir(exist_ok=False,parents=True)
    raw = root/"synthetic"
    rates = {"prs40":46080000,"gnss-l1":16368000}
    mark = scale_events(duration)
    labels = {entry["id"] for _,entry in mark if entry["op"]=="mark"}
    needed = 4*sum(rates.values())*(duration+15)
    free = shutil.disk_usage(root).free
    ensure(free>needed+55_000_000_000,"not enough disk above reserve")
    events = queue.Queue()
    tasks = {}
    commands = {}
    plans = {}
    for ident in rates:
        flags = ["--profile",ident,"--role","terminal","--source","sim","--continuous","--duration","0",
                 "--project","连续模拟演练","--point","组一","--out",str(raw),"--volume-mib",str(volume),
                 "--run-id",uuid.uuid4().hex,"--link-id",uuid.uuid4().hex,"--gain","20","--control"]
        info = json.loads(subprocess.check_output([str(exe),"check",*flags],timeout=10))
        ensure(not info["device_opened"] and not info["physical"] and info["direction"]=="rx" and
               info["template"]["sample_rate_hz"]==rates[ident] and info["source"]=="sim","unexpected bench plan")
        commands[ident] = [str(exe),"run",*flags]
        plans[ident] = info
    save_new(root/"request.json",dict(commands=commands,plans=plans,schedule=mark,duration=duration,
             reserve=50_000_000_000,binary_sha256=sha256(exe),script_sha256=sha256(Path(__file__))))
    begin = time.monotonic()
    try:
        for k in rates:
            tasks[k] = Lane(root,k,commands[k],events,plans[k],mark)
        last = begin
        while not all(t.end for t in tasks.values()):
            ensure(time.monotonic()-begin<=duration+12,"deadline exceeded")
            try:
                name,now,body = events.get(timeout=.5)
                tasks[name].process(now,body,duration)
                if now-last>=30:
                    print(f"{now-begin:.1f} s  "+", ".join(f"{k} {t.progress[-1]['seconds']:.2f} s"
                          for k,t in tasks.items() if t.progress),flush=True)
                    last = now
            except queue.Empty:
                continue
    finally:
        for lane in tasks.values():
            lane.close()
    reports = [lane.inspect(exe,labels,duration) for lane in tasks.values()]
    elapsed = max(t.end for t in tasks.values())-begin
    total = sum(q["raw_bytes"] for q in reports)
    summary = dict(mode="simulation",requested_seconds=duration,wall_s=elapsed,streams=reports,
                   raw_bytes=total,sustained_MBps=total/elapsed/1e6,verified=True,
                   simultaneous_device_time_verified=False)
    save_new(root/"summary.json",summary)
    print(json.dumps(summary,ensure_ascii=False))


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe",type=Path)
    parser.add_argument("out",type=Path)
    parser.add_argument("--seconds",type=int,default=30)
    parser.add_argument("--volume",type=int,default=256)
    args = parser.parse_args()
    try:
        exercise(args.exe,args.out,args.seconds,args.volume)
    except Exception as err:
        print(type(err).__name__,str(err),file=sys.stderr)
        raise
