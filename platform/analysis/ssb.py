"""Internal, file-only PBCH replay and optional pre-anchor recovery.

Integer start ticks and fractional first-sample phase are preserved when
making a view. The search executable never sees TX samples or a TX log.
"""
from __future__ import annotations

from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys


def need(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def save(path, data):
    with Path(path).open("x", encoding="utf8", newline="\n") as f:
        json.dump(data, f, indent=2, allow_nan=False, ensure_ascii=False)
        f.write("\n")


class Replay:
    def __init__(self, exe, distro="Ubuntu"):
        self.exe = Path(exe).resolve(strict=True)
        self.build = digest(self.exe)
        self.distro = distro
        self.via_wsl = sys.platform == "win32" and self.exe.suffix.lower() != ".exe"

    def path(self, p):
        p = Path(p).resolve(strict=True)
        if not self.via_wsl:
            return str(p)
        need(re.fullmatch(r"[A-Za-z]:", p.drive), "WSL needs a local Windows drive")
        return "/mnt/" + p.drive[0].lower() + "/" + "/".join(p.parts[1:])

    def run(self, iq, folder, epoch, *, first=False, sib=False, combined=False, workers=1):
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=False)
        need(sum(bool(v) for v in (first,sib,combined))<=1 and
             type(workers) is int and 1<=workers<=16 and (not sib or workers==1) and
             re.fullmatch("[a-f0-9]{32}", epoch), "invalid replay request")
        iq = Path(iq).resolve(strict=True)
        cmd = ["wsl.exe", "-d", self.distro, "--exec"] if self.via_wsl else []
        # MinGW's narrow fopen cannot represent all Windows path names. The
        # derived view has a fixed ASCII name. CreateProcessW handles cwd.
        cwd = iq.parent if sys.platform == "win32" and not self.via_wsl else None
        cmd += [self.path(self.exe), iq.name if cwd else self.path(iq)]
        if sib:
            cmd += ["--sib1"]
        else:
            cmd += ["--toa-rx", epoch, "--ssb-lpf"]
            if first:
                cmd.append("--first-path")
            if combined:
                cmd.append("--both-paths")
            if workers!=1:
                cmd += ["--scan-workers",str(workers)]
        with (folder/"rx.log").open("xb") as o, (folder/"rx.stderr").open("xb") as err:
            rc = subprocess.run(cmd, cwd=cwd, stdout=o, stderr=err, stdin=subprocess.DEVNULL,
                                timeout=max(150, int(Path(iq).stat().st_size / 500000))).returncode
        text = (folder/"rx.log").read_text(encoding="utf8", errors="replace")
        record = dict(executable_sha256=self.build, command=cmd, cwd=str(cwd) if cwd else None, exit_code=rc,
                      log_sha256=digest(folder/"rx.log"), epoch=epoch)
        save(folder/"invocation.json", record)
        need(digest(self.exe) == self.build, "replay executable changed")
        need(text.count("continuity=verified complete=yes") == 1, "unverified replay index")
        if sib:
            blocks = [fields(s) for s in text.splitlines() if s.startswith("sib1_tb: crc=ok ")]
            need((rc == 0 and len(blocks) == 1) or (rc in (2, 3, 4) and not blocks),
                 "SIB1 decoder disagrees with return code")
            for row in blocks:
                need(len(bytes.fromhex(row["hex"])) == int(row["bytes"]), "incomplete SIB1 transport block")
            info = [fields(s) for s in text.splitlines() if s.startswith(("replay_type0: ", "replay_sib1: "))]
            return dict(status="tb_crc_ok" if blocks else "no_verified_tb", blocks=blocks, exit_code=rc,
                        scheduling=info, rrc=decode_rrc(blocks[0]) if blocks else None)
        obs = [fields(s) for s in text.splitlines() if s.startswith("toa_rx: ")]
        need(rc == (0 if obs else 2) and text.rstrip().endswith(f"replay_toa: observations={len(obs)}"),
             "replay output count mismatch")
        need(text.count("replay_ssb_lpf: taps=129 cutoff_hz=4500000 centered=yes") == 1, "missing SSB filter")
        metadata = meta(iq)
        if first or combined:
            fits = [fields(s) for s in text.splitlines() if s.startswith("toa_path: ")]
            need(len(fits) == len(obs), "first-path diagnostics do not match observations")
            for x, fit in zip(obs, fits):
                need(all(x[k] == fit[k] for k in ("epoch", "pci", "sfn", "half_frame", "ssb_index"))
                     and fit["used"] in ("0","1"), "inconsistent first-path identity")
                x["path_fit"] = fit
        combined_peak = []
        original = [fields(s) for s in text.splitlines() if s.startswith("toa_main: ")]
        need(len(original)==(len(obs) if combined else 0),"missing or unexpected main peak")
        for x,peak in zip(obs,original):
            keys = ("epoch","pci","sfn","half_frame","ssb_index")
            need(peak.keys()=={*keys,"rx_tick","rx_frac","file_sample"} and all(x[k]==peak[k] for k in keys),
                 "mismatched original peak")
            combined_peak.append({**{k:v for k,v in x.items() if k!="path_fit"},**peak})
        for x in obs+combined_peak:
            need(x["epoch"] == epoch and 0 <= int(x["file_sample"]) < int(metadata["nsamps"])
                 and 0 <= Fraction(x["rx_frac"]) < 1 and 0 <= int(x["sfn"]) < 1024
                 and abs(float(x["rx_rate_hz"]) - float(metadata["fs_hz"])) < 1e-6
                 and re.fullmatch(r"0x[0-9a-f]{6}", x["mib_payload"]), "invalid decoded identity or time")
            phase = Fraction(x["rx_frac"]) - Fraction(metadata.get("ts_first_frac", "0"))
            absolute = int(x["rx_tick"]) - int(metadata["ts_first"]) + phase
            need(0 <= absolute - int(x["file_sample"]) < 1, "incorrect fractional sample timestamp")
        return (combined_peak,obs) if combined else obs


def fields(line):
    return dict(s.split("=", 1) for s in line.split()[1:] if "=" in s)


def decode_rrc(block):
    """Decode BCCH-DL-SCH only after the transport block CRC succeeds."""
    need(block["crc"] == "ok", "SIB1 transport block CRC missing")
    from decode_sib1_rach import decode_sib1_rach
    data = bytes.fromhex(block["hex"])
    need(len(data) == int(block["bytes"]), "SIB1 block length mismatch")
    try:
        return dict(status="decoded", fields=decode_sib1_rach(data))
    except ValueError as exc:
        return dict(status="uper_failed", reason=str(exc))


def meta(path):
    return dict(line.split("=", 1) for line in Path(path).with_suffix(".meta.txt").read_text("ascii").splitlines())


def extract_view(iq, dest, start, count):
    """Take a contiguous subview without retiming its first sample."""
    iq, dest = Path(iq), Path(dest)
    data = meta(iq)
    need(iq.stat().st_size == int(data["nsamps"]) * 4 and int(data["complete"]) == 1, "truncated view")
    need(0 <= start < start + count <= int(data["nsamps"]), "outside view")
    dest.mkdir(parents=True, exist_ok=False)
    out = dest/"ssb.c16"
    with iq.open("rb") as f, out.open("xb") as g:
        f.seek(4 * start)
        remaining = count * 4
        while remaining:
            chunk = f.read(min(1048576, remaining))
            need(chunk, "short subview")
            g.write(chunk)
            remaining -= len(chunk)
    data.update(nsamps=str(count), ts_first=str(int(data["ts_first"]) + start))
    with out.with_suffix(".meta.txt").open("x", encoding="ascii") as f:
        for k, v in data.items():
            f.write(f"{k}={v}\n")
    tick = int(data["ts_first"])
    seconds = (tick + Fraction(data.get("ts_first_frac", "0"))) / Fraction(data["fs_hz"])
    full = math.floor(seconds)
    with (dest/"blocks.csv").open("x", encoding="ascii", newline="\n") as f:
        f.write("block,file_offset_bytes,samples,hardware_sample,time_full_s,time_frac_s\n")
        f.write(f"0,0,{count},{tick},{full},{float(seconds-full):.17g}\n")
    return out


def recover_previous(replay, view, output, epoch, anchor, periods=1):
    """Only a newly decoded matching PBCH can produce a recovered SSB.

    Search a fixed 1 ms subview, centered on an earlier SSB as predicted by
    a measured anchor. Identity, CP proximity and frame number are tested
    after receiver-only replay. Original search output remains unchanged.
    """
    need(isinstance(periods, int) and 1 <= periods <= 500, "invalid recovery horizon")
    data = meta(view)
    rate = round(float(data["fs_hz"]))
    need(rate == 15360000 and int(data["ssb_period_ms"]) == 20, "invalid SSB view")
    need(anchor["epoch"] == epoch and int(anchor["sfn"]) % 2 == 0, "invalid SSB anchor")
    expected = (int(anchor["sfn"]) - periods * 2) % 1024
    predicted = int(anchor["file_sample"]) - periods * (rate // 50)
    left = predicted - rate // 2000
    record = dict(schema="toa-recover-ssb/v1", mode="prior_pbch_redecode", anchor=anchor, expected_sfn=expected,
                  predicted_sample=predicted, count=rate // 1000, start=left, uses_future_anchor=True,
                  candidates=[], accepted=None)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    if left < 0 or left + record["count"] > int(data["nsamps"]):
        record["status"] = "incomplete_aperture"
    else:
        part = extract_view(view, output/"input", left, record["count"])
        obs = replay.run(part, output/"decoder", epoch)
        record["candidates"] = obs
        valid = [x for x in obs if all(x[k] == anchor[k] for k in ("pci", "ssb_index", "half_frame"))
                 and int(x["sfn"]) == expected and abs(int(x["file_sample"]) + left - predicted) <= 24]
        record["status"] = "ambiguous" if len(valid) > 1 else "redecoded" if valid else "no_verified_pbch"
        if len(valid) == 1:
            x = valid[0]
            record["accepted"] = dict(x, file_sample=str(int(x["file_sample"]) + left), source="redecode")
    save(output/"recovery.json", record)
    return record
