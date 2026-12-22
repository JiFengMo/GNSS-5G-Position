"""Generate a reproducible 10.24 s SFN cycle with the OAI file radio.

No UHD control. Incomplete generations have no waveform.json and cannot
be opened for RF playback. --periods < 512 creates a test-only subset.
"""
import argparse
import csv
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import prepare as p

PROFILES = ("prs20", "prs40", "ssb20", "ssb40")


def verify_build(build):
    identity = json.loads((build / "toalab-build.json").read_text())
    binary = build / "nr-softmodem"
    module = build / "liboai_usrpdevif.so"
    p.check(identity["schema"] == "toa-lab-oai-build/v1" and identity["commit"] == p.HEAD and
            p.sha(binary) == identity["binary"] and p.sha(module) == identity["device"],
            "changed generator binary")
    p.check((build / "liboai_device.so").resolve() == module and b"TOA_FILE_INIT" in module.read_bytes(),
            "wrong module")
    for file in (module,binary):
        listing = p.execute("ldd",file,cwd=build,read=True)
        p.check("libuhd" not in listing, "file generator must not depend on UHD")
    return identity


def validate_slots(index, wave, periods, rate, pilot):
    slot = rate // 2000
    p.check(wave.stat().st_size == 4*slot*periods*40,"incomplete IQ")
    first = None
    tick0 = 0
    peak = 0
    count = 0
    with index.open(encoding="utf-8") as stream:
        for i, row in enumerate(csv.DictReader(stream)):
            n, frame, s, tick, length, power = map(int, row.values())
            if first is None:
                first, tick0 = frame, tick
                p.check(first%2 == 0, "odd initial frame")
            p.check(i == n and length == slot and tick-tick0 == i*slot and s == i%20 and
                    frame == (first+i//20)%1024 and 0 <= power <= 32768, "bad slot index")
            if i%40 == 0 or (pilot and i%40 == 3):
                p.check(power > 0, "empty SSB or PRS slot")
            peak = max(peak,power)
            count += 1
    p.check(count == periods*40 and first is not None,"wrong slot count")
    return first, peak


def generate(build, source, path, profile, periods):
    p.check(sys.platform == "linux" and os.geteuid() != 0, "normal Linux account required")
    p.check(1 <= periods <= 512 and profile in PROFILES,"invalid generation request")
    identity = verify_build(build)
    width = int(profile[-2:])
    rate = 30720000 if width == 20 else 46080000
    pilot = profile.startswith("prs")
    conf = source / p.CONF
    p.check(p.sha(conf) == p.FILES[p.CONF], "unexpected OAI configuration")
    path.mkdir(mode=0o700, parents=True, exist_ok=False)
    p.check(shutil.disk_usage(path).free >= 50_200_000_000 + 4*rate*periods//50, "storage reserve")
    config = path / "lab.conf"
    wave, index = path / "wave.c16", path / "slots.csv"
    config.write_text(p.configuration(conf.read_text(), width),encoding="utf-8")
    args = ["/usr/bin/timeout", "--kill-after=2s", "90s", "/usr/bin/stdbuf","-oL","-eL",
            str(build / "nr-softmodem"),"-O",str(config),"--phy-test","--continuous-tx",
            "--usrp-tx-thread-config","0","--RUs.[0].sdr_addrs","type=toalab-file"]
    if width == 40:
        args.append("-E")
    env = dict(p.env(), LD_LIBRARY_PATH=str(build), TOALAB_WAVE=str(wave),
               TOALAB_INDEX=str(index), TOALAB_PERIODS=str(periods),
               TOALAB_MHZ=str(width), TOALAB_PRS="1" if pilot else "0")
    log = path / "generation.log"
    with log.open("xb") as output:
        proc = subprocess.run(args, cwd=path, env=env, stdin=subprocess.DEVNULL, stdout=output,
                              stderr=subprocess.STDOUT, timeout=100)
    text = log.read_text(encoding="utf-8",errors="replace")
    p.check(proc.returncode == 0 and "TOA_FILE_OK" in text and "TOA_FILE_INIT" in text
            and "TOA_FILE_ERROR" not in text, f"generation failed, see {log}")
    first, peak = validate_slots(index,wave,periods,rate,pilot)
    p.check(text.count("TOA_FILE_SSB ")>=periods and (not pilot or text.count("TOA_FILE_PRS ")>=periods),
            "missing PHY evidence")
    info = {"schema":"toa-lab-oai-wave/v1","commit":p.HEAD,"profile":profile,
            "format":"sc16_le","is_full_cycle":periods == 512,
            "sample_rate_hz":rate,"periods":periods,"first_sfn":first,"peak":peak,
            "tx_center_hz":3604860000 if width == 20 else 3604800000,
            "bytes":str(wave.stat().st_size),"wave_sha256":p.sha(wave),"slots_sha256":p.sha(index),
            "config_sha256":p.sha(config),"log_sha256":p.sha(log),"generator":identity,
            "scope":"OAI PHY-test digital downlink, no measured RX or RF timestamps"}
    with (path / "waveform.json").open("x", encoding="utf-8") as f:
        json.dump(info, f, indent=2)
    print("TOA_WAVE_OK",profile, first, peak, info["wave_sha256"],flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build",type=Path,required=True)
    parser.add_argument("--source",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--periods",type=int,default=512)
    parser.add_argument("--profile",required=True,choices=PROFILES)
    args = parser.parse_args()
    generate(args.build.resolve(), args.source.resolve(), args.out.resolve(), args.profile, args.periods)


if __name__ == "__main__":
    main()
