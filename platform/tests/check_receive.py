"""Exercise resumable base recovery. Local pipes and synthetic recordings only."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
from unittest import mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"data"))
import receive as rc
from recording import read_json,sha256
from deliver import plan,create,review


def refuse(action):
    try:
        action()
    except (OSError,ValueError,KeyError):
        return
    raise AssertionError("accepted invalid transfer")


def simulate(root,pair,profile):
    job = dict(schema="toa-lab-pair/v1",profile=profile,project="本地 演练",point="P01",
               base=dict(out=str(root),gain_db=10),terminal=dict(out=str(root),gain_db=12),
               physical=False,duration_s=.08,volume_mib=8,clock_mode="common")
    path = root/(profile+".json")
    path.write_text(json.dumps(job,ensure_ascii=False),encoding="utf-8")
    res = json.loads(subprocess.check_output([pair,"--job",path],timeout=24).splitlines()[-1])
    return [Path(res["folder"]),Path(res["base"]["folder"]),Path(res["terminal"]["folder"])]


def addressing(doc):
    name = "base-"+doc["base"]["run_id"]
    top = "/home/operator/IQ work"
    rel = "station/2026-01-16/测点 4/"+doc["profile"]+"/"+name
    def replace(path):
        return dict(doc,base=dict(doc["base"],folder=path))
    assert rc.location(replace(top+"/"+rel),top+"/")==top+"/"+rel
    for p in ("/home/operator/IQ work2/"+rel,top+"/../"+rel,top+"/"+rel+"/extra",
              top+"/more/"+rel,top+"/\n"+rel,top+"/../"+rel,top+"/wrong",top+"/"+rel[:-1]):
        refuse(lambda:rc.location(replace(p),top))
    for host in ("-q"," bad","a\nhello","a@b@c","a b","",None):
        refuse(lambda:rc.command(host))
    if Path("/usr/bin/ssh").is_file():
        args = rc.command("base@example.invalid",bind_address="127.0.0.1",ed25519_only=True,no_config=True)
        assert args[-2]=="base@example.invalid" and shlex.split(args[-1])==[
            "/usr/bin/python3","-I","-B","-c",rc.READER]
        assert "-oStrictHostKeyChecking=yes" in args and "-oHostKeyAlgorithms=ssh-ed25519" in args
        assert "-oBatchMode=yes" in args and "-oClearAllForwardings=yes" in args


def interrupted(job):
    # Break the producer midway through the first IQ volume.
    normal = job.open
    @contextmanager
    def broken():
        with normal() as source:
            orig = source.fetch
            def cut(name,*args):
                for block in orig(name,*args):
                    yield block
                    if name.endswith(".c16"):
                        raise InterruptedError()
            source.fetch = cut
            yield source
    job.open = broken
    try:
        refuse(job.collect)
    finally:
        job.open = normal
    folder = Path(job.plan()["folder"])
    assert not (folder/"capture.json").exists()
    prefix = folder/"iq-000000.c16"
    assert prefix.stat().st_size==rc.BLOCK
    assert not list(folder.parent.glob("verified-*.json"))
    return prefix


def exercise(root,pair,cap):
    p,b,t = simulate(root,pair,"srs40")
    q,c,u = simulate(root,pair,"prs20")
    target = root/"local"
    target.mkdir()
    reject = lambda **kwargs: rc.Collection(p,t,target,cap,**kwargs)
    refuse(lambda:reject(host="bad",remote_root="/home/operator"))
    refuse(lambda:reject(host="bad",local=b))
    refuse(lambda:rc.Collection(p,u,target,cap,local=b))
    refuse(lambda:rc.Collection(p,t,t,cap,local=b))
    job = reject(local=b)
    assert not list(target.iterdir())
    addressing(job.doc)
    assert job.doc["base"]["capture_sha256"]==sha256(b/"capture.json")
    refuse(lambda:rc.index_files((b/"capture.json").read_bytes()+b" ",job.doc))
    with mock.patch.object(rc.shutil,"disk_usage",return_value=mock.Mock(free=rc.RESERVE-1)):
        refuse(job.collect)
    assert not list(target.iterdir())
    (b/"other.key").write_bytes(b"dummy")
    prefix = interrupted(job)
    before = sha256(prefix)
    result = job.collect()
    folder = Path(result["folder"])
    assert result["complete"] and result["coverage"] and result["pinned_by_controller"] and result["reused"]>=rc.BLOCK
    assert not (folder/"other.key").exists() and sha256(prefix)==sha256(b/prefix.name)!=before
    assert result["total"]==sum(f.stat().st_size for f in folder.iterdir())
    again = job.collect()
    assert again["reused"]==result["total"]-(b/"capture.json").stat().st_size
    dest = target/"handoff"
    receipt = create(dest,*plan(pair=[p,folder,t],capture=cap))
    assert review(dest,cap,receipt)["sha256"]==receipt
    assert len(list(folder.parent.glob("verified-*.json")))==2
    other = root/"broken"
    other.mkdir()
    bad = rc.Collection(p,t,other,cap,local=b)
    damaged = interrupted(bad)
    with damaged.open("r+b") as f:
        ch = f.read(1)[0]
        f.seek(0)
        f.write(bytes([ch^1]))
    changed = sha256(damaged)
    refuse(bad.collect)
    assert sha256(damaged)==changed and not (damaged.parent/"capture.json").exists()
    assert rc.Collection(q,u,target,cap,local=c).collect()["complete"]
    raw = json.loads((b/"capture.json").read_bytes())
    raw["parts"][0]["file"] = "../bad.c16"
    invalid = json.dumps(raw).encode("utf-8")
    refuse(lambda:rc.index_files(invalid,job.doc))
    forged = dict(job.doc,base=dict(job.doc["base"],capture_sha256=hashlib.sha256(invalid).hexdigest()))
    refuse(lambda:rc.index_files(invalid,forged))
    # A previous version lacks the additional receipt binding. File and size
    # restrictions still apply to those recordings.
    del forged["base"]["capture_sha256"]
    refuse(lambda:rc.index_files(invalid,forged))
    assert rc.index_files((b/"capture.json").read_bytes(),forged)[1]
    if os.name!="nt":
        remote = root/"pipe"
        remote.mkdir()
        copy = rc.Collection(p,t,remote,cap,local=b)
        copy.open = lambda:rc.stream([sys.executable,"-I","-B","-c",rc.READER])
        interrupted(copy)
        assert copy.collect()["reused"]>=rc.BLOCK
        assert not (Path(copy.plan()["folder"])/"other.key").exists()
        # The same read-only helper rejects indirect paths and invalid prefix hashes.
        link = root/b.name
        link.symlink_to(b,target_is_directory=True)
        def transaction(path,skip):
            with copy.open() as chan:
                _,sizes = chan.start(str(path))
                first = "iq-000000.c16"
                next(chan.fetch(first,sizes[first],skip,hashlib.sha256(b"").hexdigest()))
        refuse(lambda:transaction(link,0))
        refuse(lambda:transaction(b,7))
        refuse(lambda:transaction(b,8<<20))
        assert sha256(b/"iq-000000.c16")==sha256(folder/"iq-000000.c16")
    print("Origin, no network, path boundaries, interrupted transfer, resume, rejection and A handoff passed")


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        exercise(Path(tmp).resolve(),*[Path(p).resolve() for p in sys.argv[1:]])
