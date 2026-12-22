"""Prepare the receive-only, file-input subset of a separately supplied PocketSDR tree."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import argparse
import json
import subprocess

LOCK = Path(__file__).with_name("pocket.lock.json")


def source_bytes(root, name, expected):
    f = root/name
    if f.is_file():
        raw = f.read_bytes()
    elif (root/".git").exists():
        raw = subprocess.check_output(["git","-C",str(root),"show",expected+":"+name])
    else:
        raise FileNotFoundError(name)
    return raw


def prepare(pkg,dst):
    lock = json.loads(LOCK.read_bytes())
    files = {}
    for name,checksum in lock["files"].items():
        data = source_bytes(pkg,name,lock["commit"])
        if sha256(data).hexdigest()!=checksum:
            data = data.replace(b"\r\n",b"\n")
        if sha256(data).hexdigest()!=checksum:
            raise ValueError(f"{name}: expected unmodified PocketSDR {lock['commit']}")
        files[name] = data
    # Native channel functions only. The upstream header contains a few opaque
    # USB pointers even for file input. No USB or network libraries are needed.
    header = "src/pocket_sdr.h"
    files[header] = files[header].replace(b"#include <libusb-1.0/libusb.h>",
        b"typedef struct libusb_context libusb_context;\ntypedef struct libusb_device_handle libusb_device_handle;")
    name = "src/sdr_func.c"
    data = files[name].replace(b"    strinitcom();",b"").replace(b"    enable_console_esc();",b"")
    i,j = data.index(b"stream_t *sdr_str_open("),data.index(b"int sdr_parse_nums(")
    files[name] = data[:i]+data[j:]
    # A negative fractional delay belongs to the previous code period.
    # At 4.092 MS/s E1-B has three CBOC components per sample: truncating
    # -1.2 or -2.7 and taking a signed remainder gives a negative index.
    # Apply the same circular floor convention to the replica and the FFT.
    name = "src/sdr_code.c"
    pattern = b"int j = (int)((coff * fs + i) * dx) % len_code;"
    if files[name].count(pattern)!=2:
        raise ValueError("code bank indexing guard")
    files[name] = files[name].replace(pattern,
        b"int j = (int)floor((coff * fs + i) * dx) % len_code;\n"
        b"        if (j < 0) j += len_code;")
    # Only broadcast word decoders, not receiver-specific raw stream readers.
    name = "lib/RTKLIB/src/rcvraw.c"
    files[name] = files[name].split(b"/* initialize receiver raw data control ")[0]
    if b"extern int init_raw" in files[name]:
        raise ValueError("RTKLIB split guard")
    # The upstream first pntpos linearisation skips both atmospheric
    # models. Initialise the three outstanding C locals on that pass to
    # zero, as is already done for dtrp, before the models have run.
    name = "lib/RTKLIB/src/pntpos.c"
    pattern = b"dion,dtrp=0.0,vmeas,vion,vtrp,rr"
    if files[name].count(pattern)!=1:
        raise ValueError("RTKLIB first-iteration guard")
    files[name] = files[name].replace(pattern,b"dion=0.0,dtrp=0.0,vmeas,vion=0.0,vtrp=0.0,rr")
    dst.mkdir(parents=True,exist_ok=True)
    for name,data in files.items():
        f = dst/name
        f.parent.mkdir(parents=True,exist_ok=True)
        if not f.is_file() or f.read_bytes()!=data:
            f.write_bytes(data)
    print(lock["commit"])


if __name__=="__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("output",type=Path)
    opts = p.parse_args()
    source = opts.root.resolve(strict=True)
    output = opts.output.resolve()
    if source==output or output.is_relative_to(source) or output.is_relative_to(LOCK.parent.resolve()):
        p.error("use a dedicated build directory separate from the source trees")
    prepare(source,output)
