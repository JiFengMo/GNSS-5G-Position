"""Black-box capture contract tests. Only software inputs are used."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def run_tests(binary, root):
    # Neither driver enumeration nor stream setup is permitted here.
    def inspect(*args, good=True):
        p = subprocess.run([str(binary), *args], capture_output=True, timeout=8)
        assert (p.returncode == 0) == good, (args, p.stdout, p.stderr)
        return json.loads(p.stdout)

    sim = inspect("devices")
    assert sim["source"] == "sim" and not sim["physical"] and not sim["stream_started"]
    assert len({item["serial"] for item in sim["devices"]}) == 3
    for args in (["devices", "--source", "uhd"], ["devices", "--arm"], ["devices", "--source", "file"],
                 ["check", "--winusb-raw"], ["check", "--continuous", "--profile", "srs20"],
                 ["check", "--winusb-raw", "--source", "uhd", "--profile", "srs20",
                  "--serial", "test000", "--arm"]):
        assert inspect(*args, good=False)["type"] == "error"
    check = inspect("check", "--continuous")
    assert check["rx_policy"] == "continuous" and not check["device_opened"]
    assert check["usb_transport"] == "system"
    assert check["requested_recv_frames"] is None
    assert inspect("check","--usb-frames","64",good=False)["type"]=="error"
    if os.name == "nt":
        args = ["check","--source","uhd","--profile","prs20","--serial","fixture","--arm","--winusb-raw"]
        assert inspect(*args)["requested_recv_frames"] == 256
        for size in (64,128,256,512):
            v = inspect(*args,"--usb-frames",str(size))
            assert v["requested_recv_frames"] == size and not v["device_opened"]
        for bad in ("0","-1","192","512.5","1024","4294967360"):
            assert inspect(*args,"--usb-frames",bad,good=False)["type"]=="error"
    cap = check["build_tx_limit_s"]
    if cap < 86400:
        # Plan only. No device is opened for checking bounds.
        assert inspect("check", "--profile", "srs40", "--role", "terminal",
                       "--arm", "--source", "uhd", "--serial", "fixture",
                       "--duration", str(cap+.02), "--max-tx-s", "86400",
                       good=False)["type"] == "error"

    def start(*args, interactive=False):
        cmd = [str(binary), "run", "--out", str(root), "--project", "中英文 · bench", *args]
        if interactive:
            cmd.append("--control")
        return subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, encoding="utf-8")

    def finish(proc, good=True):
        text, err = proc.communicate(timeout=30)
        lines = [json.loads(line) for line in text.splitlines()]
        assert (proc.returncode == 0) == good and lines, (text, err)
        return lines[-1]

    def verify(result, good=True):
        proc = subprocess.run([str(binary), "verify", result["folder"]], timeout=30,
                              capture_output=True, encoding="utf-8")
        assert (proc.returncode == 0) == good, (proc.stdout, proc.stderr)
        return json.loads(proc.stdout)

    def command(proc, **obj):
        proc.stdin.write(json.dumps(obj) + "\n")
        proc.stdin.flush()

    def await_event(proc, event):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            s = proc.stdout.readline()
            assert s, ("missing " + event, proc.stderr.read())
            row = json.loads(s)
            if row["type"] == event:
                return row
        raise AssertionError("timeout waiting for " + event)

    for profile in ("ssb20", "ssb40", "prs20", "prs40", "srs20", "srs40", "gnss-b1c", "gnss-l1"):
        role = "base" if profile.startswith("srs") else "terminal"
        result = finish(start("--profile", profile, "--role", role, "--duration", ".04",
                              "--fast", "--volume-mib", "2", "--queue", "4"))
        meta = verify(result)
        directory = Path(result["folder"])
        plan = load(directory / "plan.json")
        assert plan["physical"] is False and plan["source"] == "sim"
        assert meta["continuous"] and result["full_coverage"] and result["released"]
        assert int(result["samples"]) == plan["template"]["sample_rate_hz"] // 25
        assert plan["template"]["master_clock_hz"] // plan["template"]["sample_rate_hz"] == plan["template"]["ticks_per_sample"]
        for part in load(directory / "capture.json")["parts"]:
            assert hashlib.sha256((directory / part["file"]).read_bytes()).hexdigest() == part["sha256"]
        if not profile.startswith("gnss"):
            tx = finish(start("--profile", profile, "--role", "base" if role == "terminal" else "terminal",
                              "--duration", ".1", "--fast", "--link-id", result["link_id"]))
            assert verify(tx)["events"] == (10 if profile.startswith("prs") else 5)
        print("complete", profile, meta["samples"], meta["parts"], flush=True)

    long_tx = finish(start("--profile", "srs40", "--role", "terminal", "--duration", "60",
                           "--max-tx-s", "60", "--fast"))
    assert verify(long_tx)["events"] == 3000
    with (Path(long_tx["folder"])/"tx.csv").open(encoding="utf-8", newline="") as f:
        tx_rows = list(csv.DictReader(f))
    assert [int(row["sfn"]) for row in tx_rows] == [i*2 % 1024 for i in range(3000)]
    assert int(tx_rows[-1]["cp_tick"])-int(tx_rows[0]["cp_tick"]) == 2999 * (46080000//50)
    short = inspect("check", "--profile", "prs20", "--duration", "600")
    assert int(short["estimated_bytes"]) > 600 * 30720000 * 4
    gap = finish(start("--profile", "prs40", "--duration", ".12", "--drop-at", "240000",
                       "--drop-samples", "64", "--volume-mib", "2", "--fast"))
    assert verify(gap)["segments"] == 2 and not gap["full_coverage"]
    assert int(gap["samples"]) == 5529600 - 64 and int(gap["known_lost_samples"]) == 64
    buffered = finish(start("--profile", "prs40", "--duration", ".12", "--drop-at", "240000",
                            "--drop-samples", "64", "--volume-mib", "2", "--fast", "--buffered"))
    assert verify(buffered)["segments"] == 2
    a,b = [load(Path(r["folder"])/"capture.json") for r in (gap,buffered)]
    assert a["parts"]==b["parts"] and a["levels"]==b["levels"]
    assert a["files"]["blocks.csv"]==b["files"]["blocks.csv"]
    assert b["persisted_samples"]==a["persisted_samples"]==gap["samples"]
    polling=finish(start("--profile", "prs40", "--duration", ".12", "--drop-at", "240000",
                         "--drop-samples","64","--volume-mib","2","--fast","--active-rx"))
    assert verify(polling)["segments"]==2
    c=load(Path(polling["folder"])/"capture.json")
    assert c["parts"]==a["parts"] and c["files"]["blocks.csv"]==a["files"]["blocks.csv"]
    folder = Path(gap["folder"])
    with (folder / "levels.csv").open(encoding="ascii") as f:
        levels = list(csv.DictReader(f))
    assert len(levels) == gap["level_windows"]
    assert sum(int(x["count"]) for x in levels) == int(gap["samples"])
    assert int(levels[0]["count"]) == int(levels[0]["end_tick_exclusive"]) == 240000
    assert int(levels[1]["first_tick"]) == 240064
    assert max(int(x["peak"]) for x in levels) == gap["levels"]["peak"]
    raw = folder / "iq-000001.c16"
    replay = finish(start("--profile", "prs40", "--source", "file", "--input", str(raw),
                          "--duration", "0", "--fast"))
    assert verify(replay)["continuous"]
    assert raw.read_bytes() == (Path(replay["folder"]) / "iq-000000.c16").read_bytes()
    with raw.open("r+b") as f:
        f.seek(10)
        byte = f.read(1)[0]
        f.seek(10)
        f.write(bytes([byte ^ 1]))
    assert verify(gap, False)["type"] == "error"
    assert finish(start("--profile", "prs40", "--run-id", gap["run_id"], "--fast"), False)["type"] == "error"
    for flags in [("--profile", "srs40", "--gain", "50.25"),
                  ("--profile", "srs40", "--duration", "0"),
                  ("--profile", "srs40", "--duration", "30.02"),
                  ("--profile", "srs40", "--duration", "3.01"),
                  ("--profile", "srs40", "--max-tx-s", "4294967300"),
                  ("--buffered", "--duration", "0"),
                  ("--buffered", "--duration", "5"),
                  ("--buffered", "--role", "base"),
                  ("--active-rx", "--role", "base"),
                  ("--profile", "prs20", "--role", "base", "--gain", "70.25"),
                  ("--profile", "gnss-l1", "--role", "base"),
                  ("--point", ".."), ("--gain", "nan"), ("--source", "sim", "--arm"),
                  ("--mode", "track", "--source", "file", "--input", str(raw)),
                  ("--profile", "srs40", "--mode", "tune"), ("--queue", "1")]:
        assert finish(start(*flags),False)["type"] == "error", flags
    print("gaps, replay, tampering, duplicate run and preflight rejection passed", flush=True)

    proc = start("--duration", "0", "--hold", "--profile", "gnss-b1c", interactive=True)
    await_event(proc, "ready")
    command(proc, op="stamp", id="edge")
    assert await_event(proc, "stamp")["id"] == "edge"
    command(proc, op="start")
    await_event(proc, "progress")
    command(proc, op="gain", db=100)
    await_event(proc, "rejected")
    command(proc, op="mark", point="P1", kind="arrive", distance_m=3.5)
    mark = await_event(proc, "marker")
    assert mark["point"] == "P1" and mark["kind"] == "arrive" and mark["distance_m"] == 3.5
    for bad in (dict(id=mark["id"]), dict(kind="bad"), dict(id=None), dict(distance_m=-1)):
        command(proc, op="mark", point="P2", **bad)
        await_event(proc, "rejected")
    for gain in (25, 20):
        command(proc, op="gain", db=gain)
        assert await_event(proc, "gain")["gain_db"] == gain
        await_event(proc, "progress")
    command(proc, op="stop")
    data = await_event(proc, "result")
    assert proc.wait(timeout=5) == 0 and data["state"] == "stopped"
    assert verify(data)["continuous"] and data["gain_changes"] == 2
    with (Path(data["folder"]) / "gain.csv").open(encoding="utf-8") as f:
        changes = list(csv.DictReader(f))
    assert [float(r["actual_db"]) for r in changes] == [20, 25, 20]
    assert all(int(r["end_tick"]) >= int(r["device_tick"]) >= 0 for r in changes[1:])

    for shutdown in ("timeout", "disconnect"):
        proc = start("--duration", "0", "--heartbeat-ms", "1000", "--profile", "gnss-b1c", interactive=True)
        await_event(proc, "progress")
        if shutdown == "disconnect":
            proc.stdin.close()
        result = await_event(proc, "result")
        assert proc.wait(timeout=5) != 0 and result["state"] == "failed" and result["released"]
        assert int(verify(result)["samples"]) > 0
    print("timing, live gain control, manual stop, lost heartbeat and broken pipe passed", flush=True)
    result = finish(start("--profile", "prs20", "--mode", "tune", "--gain", "32",
                          "--duration", "1.2", "--volume-mib", "48"))
    assert verify(result)["continuous"] and result["gain_changes"] > 0 and result["final_gain_db"] < 32
    events = [json.loads(r) for r in (Path(result["folder"]) / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(e.get("reason") == "stable" for e in events)
    print("automatic tune", result["final_gain_db"], flush=True)
    # A stopped OAI dry run with no bursts must still have valid header
    # digests. This one-period fixture is never eligible for RF.
    cycle = root/"digital"
    cycle.mkdir()
    index, wave = cycle/"slots.csv", cycle/"wave.c16"
    with index.open("w",encoding="utf-8",newline="") as stream, wave.open("wb") as iq:
        w = csv.writer(stream)
        w.writerow("index,sfn,slot,virtual_tick,samples,peak".split(","))
        for i in range(40):
            peak=16 if i in (0,3) else 0
            w.writerow([i,i//20,i%20,15360*i,15360,peak])
            iq.write(bytes([peak,0,0,0])*15360)
    commit="3440c9a1c19ddf50df57e1eb3e6d418a20f1bef8"
    cfg=cycle/"waveform.json"
    cfg.write_text(json.dumps(dict(schema="toa-lab-oai-wave/v1",format="sc16_le",
        generator=dict(schema="toa-lab-oai-build/v1",commit=commit),commit=commit,
        profile="prs20",periods=1,is_full_cycle=False,first_sfn=0,sample_rate_hz=30720000,
        tx_center_hz=3604860000,bytes=wave.stat().st_size,peak=16,
        slots_sha256=hashlib.sha256(index.read_bytes()).hexdigest(),
        wave_sha256=hashlib.sha256(wave.read_bytes()).hexdigest())),encoding="utf-8")
    flags=("--profile","prs20","--role","base","--oai-config",str(cfg))
    proc=start(*flags,"--hold",interactive=True)
    await_event(proc,"ready")
    command(proc,op="stop")
    result=await_event(proc,"result")
    assert proc.wait(timeout=5)==0 and result["state"]=="stopped"
    assert verify(result)["events"]==0
    result=finish(start(*flags,"--duration",".08","--fast"))
    assert verify(result)["bursts"]==16
    # The control path must remain responsive during 5 ms timed DL bursts.
    proc=start(*flags, "--duration","2.6",interactive=True)
    await_event(proc,"progress")
    for db in (16.75, 20.0):
        command(proc, op="gain", db=db)
        assert await_event(proc, "gain")["gain_db"] == db
        command(proc, op="stamp", id="tx")
        assert await_event(proc,"stamp")["id"] == "tx"
    tx=await_event(proc,"result")
    assert proc.wait(timeout=5)==0 and tx["state"]=="completed" and tx["released"]
    assert verify(tx)["bursts"]==520 and tx["gain_changes"]==2
    proc=start(*flags,"--duration","4", "--heartbeat-ms","700",interactive=True)
    await_event(proc,"progress")
    failed=await_event(proc,"result")
    assert proc.wait(timeout=5)!=0 and failed["state"]=="failed" and failed["released"]
    assert 0 < verify(failed)["bursts"] < 800
    with wave.open("r+b") as f:
        f.write(b"\xff")
    assert finish(start(*flags,"--fast"),False)["state"]=="failed"
    print("OAI zero-burst audit, partial-cycle simulation and tamper rejection passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("--workspace", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=args.workspace) as temp:
        run_tests(args.binary.resolve(), Path(temp))
