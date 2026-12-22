"""Opt-in read-only collection of one closed base-station trial. No UHD or RF calls."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import stat
import subprocess
import sys
import time
import uuid

from audit import Pair, file
from recording import ensure, no_duplicates, read_json, save_new, sha256
from deliver import RESERVE, RX_FILES, TX_FILES

BLOCK = 1 << 20
SPACE = RESERVE + (128 << 20)
SCHEMA = "toa-lab-collection/v1"
ID = re.compile(r"[0-9a-f]{32}")
DIGEST = re.compile(r"[0-9a-f]{64}")
VOLUME = re.compile(r"iq-[0-9]{6,10}\.c16")
HOST = re.compile(r"(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9_][a-zA-Z0-9_.-]*")

# Fixed reader on the operator-selected host. All variable data go over stdin.
# Walk each component through parent descriptors. Never enumerate a directory,
# follow links, run software from the recording, or write on the base station.
READER = r"""
import hashlib,json,os,re,stat,sys
def require(ok):
    if not ok:
        raise ValueError("invalid or changed trial")
def get():
    data = sys.stdin.buffer.readline(65536)
    require(data.endswith(b"\n"))
    return json.loads(data)
def send(obj):
    sys.stdout.buffer.write(json.dumps(obj,separators=(",",":")).encode()+b"\n")
    sys.stdout.buffer.flush()
def stamp(s):
    return (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
def open_file(name):
    fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=folder)
    s=os.fstat(fd)
    require(stat.S_ISREG(s.st_mode))
    return os.fdopen(fd,"rb"),stamp(s)
def run():
    global folder
    path=get()["path"]
    parts=path.split("/")
    require(parts[0]=="" and all(k not in ("",".","..") for k in parts[1:]))
    require(re.fullmatch("base-[a-f0-9]{32}",parts[-1]))
    flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW
    folder=os.open("/",flags)
    for name in parts[1:]:
        old=folder
        folder=os.open(name,flags,dir_fd=old)
        os.close(old)
    f,proof=open_file("capture.json")
    with f:
        require(proof[2]<=67108864)
        data=f.read()
    receipt=json.loads(data)
    require(receipt["run_id"]==parts[-1][5:] and receipt["released"] is True)
    allowed={"plan.json","events.jsonl","gain.csv","blocks.csv","levels.csv","transport.csv",
             "oai.json","rf-bursts.csv","tx.csv"}
    files=dict(receipt["files"])
    require(files.keys()<=allowed)
    for i,item in enumerate(receipt.get("parts",[])):
        name="iq-%06d.c16"%i
        require(name==item["file"])
        files[name]=item["sha256"]
    info={}
    for name in files:
        f,info[name]=open_file(name)
        f.close()
    digest=hashlib.sha256(data).hexdigest()
    send(dict(kind="manifest",size=len(data),sha256=digest,sizes={k:p[2] for k,p in info.items()}))
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
    while True:
        r=get()
        if r=={"op":"close"}:
            f,check=open_file("capture.json")
            with f:
                require(check==proof and hashlib.sha256(f.read()).hexdigest()==digest)
            for name,start in info.items():
                require(stamp(os.stat(name,dir_fd=folder,follow_symlinks=False))==start)
            send(dict(kind="closed",sha256=digest))
            return
        name,skip=r["name"],r["offset"]
        require(name in info and type(skip) is int and 0<=skip<info[name][2])
        f,check=open_file(name)
        with f:
            require(check==info[name])
            h=hashlib.sha256()
            while f.tell()<skip:
                block=f.read(min(1<<20,skip-f.tell()))
                require(block)
                h.update(block)
            require(h.hexdigest()==r["prefix"])
            send(dict(kind="data",name=name,bytes=check[2]-skip))
            while f.tell()<check[2]:
                block=f.read(min(1<<20,check[2]-f.tell()))
                require(block)
                sys.stdout.buffer.write(block)
            require(stamp(os.fstat(f.fileno()))==check)
            sys.stdout.buffer.flush()
try:
    run()
except Exception as exc:
    print("read-only trial reader:",type(exc).__name__,str(exc)[:150],file=sys.stderr)
    sys.exit(2)
"""


def location(pair,root):
    """Trust the operator's root, constrain untrusted log fields to a single trial."""
    folder = pair["base"]["folder"]
    ensure(isinstance(root,str) and isinstance(folder,str) and root.startswith("/") and
           not root.startswith("//") and folder.startswith("/") and not folder.startswith("//"),
           "provide an absolute Linux base data root")
    for path in (root,folder):
        ensure(not re.search(r"[\x00-\x1f\\]",path) and ".." not in path.split("/") and
               path.rstrip("/")==str(PurePosixPath(path)), "invalid base path")
    top = PurePosixPath(root)
    ensure(top!=PurePosixPath("/") and PurePosixPath(folder).is_relative_to(top),"trial outside base data root")
    rel = PurePosixPath(folder).relative_to(top).parts
    ensure(len(rel)==5 and re.fullmatch(r"\d{4}-\d\d-\d\d",rel[1]) and rel[-2]==pair["profile"] and
           rel[-1]=="base-"+pair["base"]["run_id"], "unexpected base trial path")
    return str(PurePosixPath(folder))


def command(host,identity_file=None,bind_address=None,no_config=False,ed25519_only=False):
    ensure(isinstance(host,str) and HOST.fullmatch(host),"provide the trusted base host or SSH alias")
    exe = Path(os.environ["SystemRoot"])/"System32/OpenSSH/ssh.exe" if os.name=="nt" else Path("/usr/bin/ssh")
    ensure(exe.is_file(),"OpenSSH client unavailable")
    args = [str(exe)]
    if no_config:
        args += ["-F","none"]
    args += ["-T"]
    if bind_address:
        ensure(re.fullmatch(r"[0-9a-fA-F:.]{2,45}",bind_address),"invalid local bind address")
        args += ["-b",bind_address]
    if identity_file:
        key = Path(identity_file)
        ensure(key.is_absolute() and not key.as_posix().startswith("//") and key.is_file(),
               "choose a local SSH identity")
        args += ["-i",str(key)]
    args += ["-oBatchMode=yes"]
    if identity_file:
        args += ["-oIdentitiesOnly=yes","-oIdentityAgent=none"]
    args += ["-oPreferredAuthentications=publickey","-oStrictHostKeyChecking=yes"]
    if ed25519_only:
        args += ["-oHostKeyAlgorithms=ssh-ed25519"]
    args += ["-oUpdateHostKeys=no","-oClearAllForwardings=yes","-oConnectTimeout=6",
             "-oConnectionAttempts=1","-oServerAliveInterval=3","-oServerAliveCountMax=2",
             host,shlex.join(["/usr/bin/python3","-I","-B","-c",READER])]
    return args


def read_exact(f,n):
    data = f.read(n)
    ensure(len(data)==n,"base transfer interrupted")
    return data


class Channel:
    def __init__(self,p):
        self.p = p

    def send(self,payload,kind):
        out = json.dumps(payload,ensure_ascii=True,separators=(",",":")).encode()+b"\n"
        ensure(len(out)<65536,"request too long")
        self.p.stdin.write(out)
        self.p.stdin.flush()
        line = self.p.stdout.readline(64<<20)
        ensure(line.endswith(b"\n"),"base reader did not confirm "+kind)
        reply = json.loads(line,object_pairs_hook=no_duplicates)
        ensure(reply["kind"]==kind,"unexpected transfer response")
        return reply

    def start(self,path):
        reply = self.send(dict(path=path),"manifest")
        n = reply["size"]
        ensure(type(n) is int and 1<=n<=64<<20,"invalid base receipt length")
        data = read_exact(self.p.stdout,n)
        self.digest = hashlib.sha256(data).hexdigest()
        ensure(self.digest==reply["sha256"],"receipt transfer error")
        return data,reply["sizes"]

    def fetch(self,name,total,offset,prefix):
        left = total-offset
        r = self.send(dict(name=name,offset=offset,prefix=prefix),"data")
        ensure(r["name"]==name and r["bytes"]==left,"incorrect response length")
        while left:
            data = read_exact(self.p.stdout,min(BLOCK,left))
            left -= len(data)
            yield data

    def finish(self):
        reply = self.send(dict(op="close"),"closed")
        ensure(reply["sha256"]==self.digest,"base receipt changed")
        self.p.stdin.close()
        try:
            rc = self.p.wait(timeout=30)
        except subprocess.TimeoutExpired:
            raise ValueError("base reader did not close on time") from None
        ensure(rc==0 and self.p.stdout.read(1)==b"","base reader exit error")


@contextmanager
def stream(args):
    env = dict(os.environ)
    if os.name=="posix" and "_PYI_APPLICATION_HOME_DIR" in env:
        # Use system SSH with the host libraries, separate from frozen Python.
        env.pop("LD_LIBRARY_PATH",None)
        if env.get("LD_LIBRARY_PATH_ORIG"):
            env["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH_ORIG"]
    with subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,env=env,
                          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)) as p:
        try:
            yield Channel(p)
        finally:
            if p.poll() is None:
                p.kill()
            p.wait(timeout=15)


def regular(path):
    s = path.lstat()
    ensure(stat.S_ISREG(s.st_mode) and not path.is_symlink() and
           not getattr(s,"st_file_attributes",0)&getattr(stat,"FILE_ATTRIBUTE_REPARSE_POINT",0)
           and s.st_nlink==1,"expected an ordinary, private file")
    return s.st_size


def ensure_local(path):
    p = Path(path).absolute()
    ensure(not p.as_posix().startswith("//") and not p.is_symlink(),"select a local folder")
    r = p.resolve()
    ensure(not r.as_posix().startswith("//"),"select a local folder")
    return r


def existing_dir(root,name):
    p = root/name
    ensure(not p.is_symlink() and p.resolve()==p,"indirect destination")
    p.mkdir(exist_ok=True)
    ensure(p.is_dir(),"invalid destination")
    return p


@contextmanager
def locked(root):
    path = root/"receive.lock"
    if path.exists() or path.is_symlink():
        regular(path)
        mode = "r+b"
    else:
        mode = "x+b"
    with path.open(mode) as f:
        if os.name=="nt":
            import msvcrt
            msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(f.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield


def pin(path,content):
    if path.exists() or path.is_symlink():
        ensure(regular(path)==len(content) and path.read_bytes()==content,
               "previous collection is different or incomplete, choose another location")
    else:
        with path.open("xb") as out:
            ensure(out.write(content)==len(content),"short receipt write")
            out.flush()
            os.fsync(out.fileno())


def index_files(data,pair):
    receipt = json.loads(data,object_pairs_hook=no_duplicates)
    claim = pair["base"]
    if "capture_sha256" in claim:
        ensure(hashlib.sha256(data).hexdigest()==claim["capture_sha256"],"changed base receipt")
    ensure(receipt["schema"]=="toa-lab-capture/v1" and receipt["link_id"]==pair["link_id"]
           and receipt["released"] is True and
           all(receipt[k]==claim[k] for k in ("direction","run_id","source","state","files")),
           "base receipt differs from controller record")
    logs = receipt["files"]
    ensure({"plan.json","events.jsonl","gain.csv"}<=logs.keys()<=
           (RX_FILES if claim["direction"]=="rx" else TX_FILES),"unexpected base sidecar")
    hashes = dict(logs)
    volumes = {}
    for i,item in enumerate(receipt.get("parts",[])):
        name = item["file"]
        size = int(item["bytes"])
        ensure(name=="iq-%06d.c16"%i and VOLUME.fullmatch(name) and size>0 and size%4==0
               and size<=1<<40,"unexpected or incomplete IQ volume")
        hashes[name] = item["sha256"]
        volumes[name] = size
    ensure((not volumes if claim["direction"]=="tx" else
            sum(volumes.values())==4*int(receipt["persisted_samples"])),
           "unexplained IQ total")
    ensure(all(isinstance(v,str) and DIGEST.fullmatch(v) for v in hashes.values()),"invalid base digest")
    return hashes,volumes


class Mirror:
    """Exactly the same client workflow using an already local base directory."""
    def __init__(self,path,doc):
        self.path = path
        self.doc = doc

    def start(self,_):
        meta = file(self.path,"capture.json")
        ensure(meta.stat().st_size<=64<<20,"oversized base receipt")
        self.data = meta.read_bytes()
        hashes,_ = index_files(self.data,self.doc)
        self.sizes = {k:regular(file(self.path,k)) for k in hashes}
        return self.data,self.sizes

    def fetch(self,name,total,offset,prefix):
        with file(self.path,name).open("rb") as f:
            h = hashlib.sha256()
            while f.tell()<offset:
                h.update(read_exact(f,min(BLOCK,offset-f.tell())))
            ensure(h.hexdigest()==prefix,"partial collection differs, choose a new destination")
            while f.tell()<total:
                yield read_exact(f,min(BLOCK,total-f.tell()))
            ensure(not f.read(1),"base file grew")

    def finish(self):
        ensure(file(self.path,"capture.json").read_bytes()==self.data and all(
            regular(file(self.path,n))==size for n,size in self.sizes.items()),"changed base source")


def prepare(pair,terminal):
    src = file(pair,"pair.json")
    sha = sha256(src)
    p = read_json(src)
    ensure(p["schema"]=="toa-lab-pair-result/v1" and ID.fullmatch(p["link_id"])
           and re.fullmatch(r"(ssb|prs|srs)(20|40)",p["profile"]) and p["released"] is True
           and p["state"] in ("completed","stopped","failed")
           and sha256(file(pair,"pair-events.jsonl"))==p["events_sha256"]
           and sha==sha256(src),"invalid, modified or open pair")
    for role in ("base","terminal"):
        x = p[role]
        ensure(x["role"]==role and x["exited"] is True and x["released"] is True
               and ID.fullmatch(x["run_id"]) and x["direction"] in ("tx","rx")
               and p[x["direction"]+"_role"]==role,"missing release or trial identity")
    term = read_json(file(terminal,"capture.json"))
    if "capture_sha256" in p["terminal"]:
        ensure(sha256(file(terminal,"capture.json"))==p["terminal"]["capture_sha256"],
               "changed terminal receipt")
    ensure(term["link_id"]==p["link_id"] and term["files"]==p["terminal"]["files"]
           and term["run_id"]==p["terminal"]["run_id"] and term["released"] is True
           and term["files"]["plan.json"]==sha256(file(terminal,"plan.json")),
           "wrong terminal, unconfirmed release or changed plan")
    return p,sha


class Collection:
    def __init__(self,pair,terminal,into,capture,*,local=None,host=None,remote_root=None,
                 identity_file=None,bind_address=None,no_config=False,ed25519_only=False):
        self.pair,self.terminal,self.into = map(ensure_local,(pair,terminal,into))
        self.capture = ensure_local(capture)
        self.inputs = [self.pair,self.terminal]
        self.doc,self.sha = prepare(self.pair,self.terminal)
        ensure(self.capture.is_file() and self.into.is_dir(),"choose an existing local storage root and verifier")
        self.name = "collected-"+self.doc["link_id"]
        if local is not None:
            ensure(not any([host,remote_root,identity_file,bind_address,no_config,ed25519_only]),
                   "do not mix local and SSH collection")
            self.local = ensure_local(local)
            self.inputs.append(self.local)
            self.path = str(self.local)
            self.args = None
        else:
            ensure(self.doc["physical"] is True,"SSH collection requires an existing physical trial")
            self.path = location(self.doc,remote_root)
            self.args = command(host,identity_file,bind_address,no_config,ed25519_only)
        ensure(not any((self.into/self.name).is_relative_to(x) for x in self.inputs),
               "store copies outside all inputs")

    @contextmanager
    def open(self):
        if self.args is None:
            yield Mirror(self.local,self.doc)
        else:
            with stream(self.args) as channel:
                yield channel

    def plan(self):
        return dict(link_id=self.doc["link_id"],run_id=self.doc["base"]["run_id"],
                    profile=self.doc["profile"],pair_sha256=self.sha,
                    mode="local" if self.args is None else "ssh",
                    source=self.path,folder=str(self.into/self.name/"base"))

    def collect(self,notify=lambda **kw:None):
        ensure(shutil.disk_usage(self.into).free>=SPACE,"storage reserve")
        root = existing_dir(self.into,self.name)
        with locked(root):
            out = existing_dir(root,"base")
            doc = dict(schema=SCHEMA,link_id=self.doc["link_id"],
                       run_id=self.doc["base"]["run_id"],pair_sha256=self.sha)
            pin(root/"session.json",json.dumps(doc,sort_keys=True).encode())
            attempt = uuid.uuid4().hex
            log = root/("attempt-"+attempt+".jsonl")
            with log.open("x",encoding="utf-8",newline="\n") as f:
                def record(stage,**items):
                    f.write(json.dumps(dict(stage=stage,time_ns=str(time.time_ns()),**items),
                                       ensure_ascii=True,separators=(",",":"))+"\n")
                    f.flush()
                try:
                    record("start",mode="local" if self.args is None else "ssh")
                    with self.open() as source:
                        stats = self.copy(source,root,out,record,notify)
                    notify(stage="verify",**stats)
                    check = Pair(self.pair,out,self.terminal,self.capture)
                    ensure(check.digest==self.sha and check.link==doc["link_id"],
                           "pair changed during collection")
                    report = dict(**doc,**stats,folder=str(out),pair_state=check.doc["state"],
                                  complete=check.completed,coverage=check.rx.capture["full_coverage"],
                                  capture_sha256=sha256(out/"capture.json"),attempt=attempt,
                                  pinned_by_controller="capture_sha256" in self.doc["base"])
                    save_new(root/("verified-"+attempt+".json"),report)
                    record("verified",attempt=attempt)
                    return report
                except BaseException as exc:
                    record("incomplete",reason=type(exc).__name__)
                    raise


    def copy(self,source,root,out,record,notify):
        data,sizes = source.start(self.path)
        hashes,volumes = index_files(data,self.doc)
        ensure(hashes.keys()==sizes.keys() and all(type(v) is int and v>=0 for v in sizes.values())
               and all(sizes[k]==n for k,n in volumes.items()),"base listing differs from manifest")
        total = sum(sizes.values())+len(data)
        pin(root/"source.json",data)
        done = 0
        existing = {}
        for p in out.iterdir():
            ensure(p.name in sizes or p.name=="capture.json","unexpected file in destination")
            n = regular(p)
            if p.name!="capture.json":
                ensure(n<=sizes[p.name],"extra bytes, choose another destination")
                existing[p.name] = n
                done += n
        ensure(shutil.disk_usage(root).free>=total-done+SPACE,"collection would violate disk reserve")
        if (out/"capture.json").exists():
            ensure(set(existing)==set(sizes) and all(existing[k]==sizes[k] for k in sizes),
                   "incomplete previously published trial, keep it and choose another location")
            pin(out/"capture.json",data)
        saved = done
        record("manifest",files=len(sizes)+1,total=total,present=saved,sha256=hashlib.sha256(data).hexdigest())
        last = 0.
        for name,expected in hashes.items():
            size = sizes[name]
            offset = existing.get(name,0)
            h = hashlib.sha256()
            path = out/name
            if name in existing:
                with path.open("rb") as f:
                    while chunk := f.read(BLOCK):
                        h.update(chunk)
                    ensure(f.tell()==offset,"existing file changed")
            notify(stage="file",name=name,done=done,total=total)
            if offset<size or name not in existing:
                # The reader hashes the remote prefix before acknowledging a resume.
                mode = "ab" if name in existing else "xb"
                record("request",file=name,offset=offset,size=size)
                with path.open(mode) as f:
                    ensure(f.tell()==offset,"size changed")
                    if size>offset:
                        for chunk in source.fetch(name,size,offset,h.hexdigest()):
                            if time.monotonic()-last>=.3:
                                ensure(shutil.disk_usage(root).free>=SPACE,"storage reserve")
                                notify(stage="copy",name=name,done=done,total=total)
                                last = time.monotonic()
                            ensure(0<len(chunk)<=BLOCK and f.tell()+len(chunk)<=size and
                                   f.write(chunk)==len(chunk),"incorrect transfer length")
                            h.update(chunk)
                            done += len(chunk)
                    f.flush()
                    os.fsync(f.fileno())
            ensure(h.hexdigest()==expected and regular(path)==size and
                   (offset==size or sha256(path)==expected),"changed or corrupt file "+name+
                   ", retain and choose a new destination")
            record("checked",file=name,bytes=size,reused=offset,sha256=expected)
        source.finish()
        ensure(done+len(data)==total and shutil.disk_usage(root).free>=SPACE,"collection size or reserve changed")
        pin(out/"capture.json",data)
        return dict(files=len(hashes)+1,total=total,reused=saved,done=total)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    p.add_argument("--pair",type=Path,required=True,help="local folder with pair.json")
    p.add_argument("--terminal",type=Path,required=True,help="local terminal trial folder")
    p.add_argument("--into",type=Path,required=True,help="existing local parent, one subfolder per link ID")
    p.add_argument("--capture",type=Path,required=True)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--local",type=Path,help="copy from a local base folder without a network")
    group.add_argument("--host",help="operator-confirmed SSH host")
    p.add_argument("--remote-root",help="trusted absolute Linux base data root")
    p.add_argument("--identity-file",type=Path)
    p.add_argument("--bind-address")
    p.add_argument("--no-config",action="store_true")
    p.add_argument("--ed25519-only",action="store_true")
    p.add_argument("--progress",action="store_true")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan",action="store_true",help="inspect local paths only")
    mode.add_argument("--receive",action="store_true",help="explicitly start collection")
    a = vars(p.parse_args(argv))
    dry = a.pop("plan")
    a.pop("receive")
    progress = a.pop("progress")
    def emit(**row):
        print(json.dumps(row,ensure_ascii=True,allow_nan=False,separators=(",",":")),flush=True)
    try:
        job = Collection(**a)
        if dry:
            emit(stage="plan",**job.plan())
        else:
            emit(stage="verified",**job.collect(emit if progress else lambda **kw:None))
        return 0
    except (OSError,ValueError,TypeError,KeyError,IndexError,subprocess.SubprocessError) as e:
        print(f"collection failed: {e}",file=sys.stderr)
        return 2


if __name__=="__main__":
    sys.exit(main())
