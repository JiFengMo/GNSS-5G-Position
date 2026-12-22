"""Sustained local disk/CPU check. Synthetic IQ only, no hardware calls."""
from pathlib import Path
import argparse
import hashlib
import json
import shutil
import subprocess
import tempfile
import time
import uuid


def digest(path):
    with path.open("rb") as f:
        h = hashlib.sha256()
        for part in iter(lambda: f.read(2**20), b""):
            h.update(part)
        return h.hexdigest()


def bench(binary, out, duration, profiles, volume):
    rates = {"prs20":30720000, "prs40":46080000, "gnss-l1":16368000,
             "gnss-b1c":4092000, "srs40":46080000}
    out.mkdir(parents=True,exist_ok=False)
    needed = sum(rates[k]*duration*4 for k in profiles)
    if shutil.disk_usage(out).free < 50_500_000_000+needed:
        raise RuntimeError("Insufficient working space including reserve")
    results = []
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        jobs = []
        link = uuid.uuid4().hex
        try:
            for profile in profiles:
                args = [str(binary), "run", "--source", "sim", "--profile", profile, "--role",
                        "base" if profile == "srs40" else "terminal", "--duration", str(duration),
                        "--out", tmp, "--link-id", link, "--volume-mib", str(volume)]
                stream = (out / (profile+".jsonl")).open("xb")
                started = time.monotonic()
                proc = subprocess.Popen(args, stdout=stream, stdin=subprocess.DEVNULL)
                jobs.append((profile, proc, stream, started))
            while any(proc.poll() is None for _,proc,_,_ in jobs):
                if time.monotonic()-jobs[0][-1] > 3*duration+60:
                    raise RuntimeError("throughput deadline")
                time.sleep(.025)
            elapsed = time.monotonic()-jobs[0][-1]
            for profile, proc, stream, started in jobs:
                stream.close()
                assert proc.returncode == 0, profile
                data = [json.loads(s) for s in Path(stream.name).read_text(encoding="utf-8").splitlines()]
                last = data[-1]
                root = Path(last["folder"])
                for p in ("capture.json", "blocks.csv", "gain.csv", "plan.json", "events.jsonl"):
                    shutil.copyfile(root/p, out/(profile+"-"+p))
                verification = json.loads(subprocess.check_output([str(binary), "verify", str(root)]))
                status = [x for x in data if x["type"] == "progress"]
                assert int(verification["samples"]) == duration*rates[profile]
                assert last["state"] == "completed" and last["full_coverage"] and verification["continuous"]
                results.append(dict(profile=profile, parts=verification["parts"], samples=last["samples"],
                    nominal_MBps=4*rates[profile]/1e6, max_queue=last["queue_high_water"],
                    min_update_MBps=min((row["mb_s"] for row in status), default=None),
                    peak=last["levels"]["peak"], segments=verification["segments"],
                    drops=last["known_lost_samples"], verification=verification))
        finally:
            for _,proc,stream,_ in jobs:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=10)
                stream.close()
        report = dict(source="sim",binary_sha256=digest(binary), duration=duration,
                      wall_s=elapsed, raw_bytes=needed, sustained_MBps=needed/elapsed/1e6,
                      iq_retention="temporary fixture, indices and reports retained", streams=results)
        (out/"summary.json").write_text(json.dumps(report,indent=2), encoding="utf-8")
        print(json.dumps(report),flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("binary",type=Path)
    p.add_argument("out",type=Path)
    p.add_argument("--duration",type=int,default=10)
    p.add_argument("--volume-mib",type=int,default=512)
    p.add_argument("--profiles",nargs="+",default=["prs40", "gnss-l1"])
    a = p.parse_args()
    if not 1 <= a.duration <= 3600 or len(a.profiles) != len(set(a.profiles)):
        raise ValueError("invalid duration or duplicate profile")
    bench(a.binary.resolve(), a.out.resolve(), a.duration, a.profiles, a.volume_mib)
