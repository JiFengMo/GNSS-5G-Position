"""Private offline launcher for the local ToA workbench. Never ship in the capture kit."""
from __future__ import annotations

import hashlib
import importlib
import json
from pathlib import Path
import os
import runpy
import sys

FROZEN = bool(getattr(sys, "frozen", False))
HOME = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parents[2]
ROOT = HOME/"research" if FROZEN else HOME
ANALYSIS = ROOT/"platform/analysis"
TOOLS = {"5g":"analyze", "b1c":"b1c_analysis","l1":"l1_analysis", "position":"joint_position",
         "calibrate":"calibration", "stations":"stations", "handoff":"intake", "review":"repeat_review"}
KERNELS = {"--replay":"replay_toa_iq", "--capture":"toa-capture",
           "--engine":"toa-b1c-stream","--l1":"toa-l1", "--solver":"toa-position"}


def check_assets():
    # Corruption check for local research files. Compare the outer archive digest
    # separately. A checksum manifest stored next to the program is not a signature.
    if FROZEN:
        inventory = json.loads((HOME/"kernels.json").read_text(encoding="utf-8"))
        actual = {x.relative_to(HOME).as_posix() for folder in ("research","kernels")
                  for x in (HOME/folder).rglob("*") if x.is_file()}
        programs = {f"kernels/{key}{'.exe' if os.name=='nt' else ''}" for key in KERNELS.values()}
        sources = {f"research/platform/analysis/{name}.py" for name in (*TOOLS.values(),"workbench")}
        if (not isinstance(inventory,dict) or not (programs|sources)<=actual
                or set(inventory)!=actual):
            raise ValueError("incomplete or unexpected local components, check the archive")
        for name, checksum in inventory.items():
            file = (HOME/name).resolve(strict=True)
            if not file.is_relative_to(HOME) or hashlib.sha256(file.read_bytes()).hexdigest()!=checksum:
                raise ValueError(f"invalid local component {name}")


def option(args, name, value):
    if not any(x==name or x.startswith(name+"=") for x in args):
        args += [name,str(value)]


def main():
    # Qt and external scripts consume redirected diagnostics and JSON as
    # UTF-8, regardless of the Windows console or ANSI code page.
    for stream in (sys.stdout,sys.stderr):
        if hasattr(stream,"reconfigure"):
            stream.reconfigure(encoding="utf-8",errors="backslashreplace")
    sys.dont_write_bytecode = True
    check_assets()
    sys.path.insert(0,str(ANALYSIS))
    args = sys.argv[1:]
    if args[:1]==["--self-test"]:
        for module in ("workbench","decode_sib1_rach","pycrate_asn1dir.RRCNR",
                       "prach_occasion","pycrate_asn1rt.err","pycrate_core.charpy",*TOOLS.values()):
            importlib.import_module(module)
        importlib.import_module("joint_position").baseline()
        print("Research modules OK")
        return 0
    if args[:1]==["--tool"]:
        if len(args)<2 or args[1] not in TOOLS:
            print(f"usage: {Path(sys.argv[0]).name} --tool {'|'.join(TOOLS)} --help",file=sys.stderr)
            return 2
        task = args[1]
        args = args[2:]
    else:
        task = "gui"
    if FROZEN:
        binaries = HOME/"kernels"
        if task=="gui":
            option(args,"--bin",binaries)
            option(args,"--out",HOME.parent/"Results")
        elif args and args[0] in ("run","batch","demo"):
            defaults = {"5g":["--capture","--replay"],"b1c":["--engine"],"l1":["--engine"],
                        "handoff":["--capture","--replay","--engine","--l1","--solver"],
                        "position":["--solver"]+(["--capture"] if args[0]!="demo" else [])}
            for opt in defaults.get(task,[]):
                key = "--l1" if task=="l1" and opt=="--engine" else opt
                option(args,opt,binaries/(KERNELS[key]+(".exe" if os.name=="nt" else "")))
    script = ANALYSIS/(TOOLS.get(task,"workbench")+".py")
    sys.argv = [str(script),*args]
    runpy.run_path(str(script),run_name="__main__")
    return 0


if __name__=="__main__":
    try:
        sys.exit(main())
    except (Exception,KeyboardInterrupt) as exc:
        text = f"{type(exc).__name__}: {exc}"
        if FROZEN and os.name=="nt" and len(sys.argv)<=1:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None,text,"ToA Lab · 本地分析启动失败",0x10)
        else:
            print(text,file=sys.stderr)
        sys.exit(2)
