"""One endpoint per directory. No cross-site transport or controller logs."""
from __future__ import annotations

from contextlib import ExitStack
import datetime as dt
import hashlib
from pathlib import Path
import re
import numpy as np

from common import (CP, LENGTH, MAX_CYCLES, PERIOD, PRE, PROFILE, RATE, RX, TX, WINDOW,
                    check, compact, integer, new_folder, number, parse, read, save, sha, trial_name)
from marker import identity, make_burst, marker

FILES = ("rtt-plan.json", "clock.json", "events.jsonl", "rx.c16", "tx-pilot.c16")


def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")


def plan(trial, role, run_id, cycles, physical=False, **extra):
    return dict(schema="toa-rtt40/endpoint-v1", trial=trial_name(trial), role=role,
                run_id=run_id, cycles=cycles, physical=physical, profile=PROFILE, **extra)


def validate_plan(p):
    check(p["schema"] == "toa-rtt40/endpoint-v1" and p["profile"] == PROFILE,
          "unsupported schedule or pilot")
    trial_name(p["trial"])
    check(p["role"] in TX and type(p["physical"]) is bool, "invalid endpoint")
    check(re.fullmatch("[0-9a-f]{32}", p["run_id"]), "invalid endpoint ID")
    integer(p["cycles"], 1, MAX_CYCLES, "cycle count")


def validate_clock(c, role):
    integer(c["origin_tick"], 0, 2**62, "origin")
    check(c["origin_tick"] % RATE == 0, "unaligned local PPS grid")
    number(c["rate_hz"], RATE-.5, RATE+.5, "readback rate")
    number(c["tx_db"], 0, 70 if role == "base" else 50, "TX gain")
    number(c["rx_db"], 0, 76, "RX gain")
    check(isinstance(c["serial"], str) and c["serial"], "missing serial")
    ticks = c["pps_ticks"]
    check(type(ticks) is list and len(ticks) >= 2, "need two local PPS latches")
    for t in ticks:
        integer(t, 0, 2**62, "PPS tick")
    check(all(abs(b-a-RATE) <= 1 for a,b in zip(ticks, ticks[1:])), "PPS discontinuity")


def validate_event(p, c, i, e):
    role = p["role"]
    anchor = c["origin_tick"] + i * PERIOD
    check(type(e["index"]) is int and e["index"] == i and
          type(e["tx_cp_tick"]) is int and e["tx_cp_tick"] == anchor + CP[TX[role]],
          "out-of-order cycle or wrong TX timing")
    integer(e["rx_first_tick"], 0, 2**63-1, "RX first tick")
    check(abs(e["rx_first_tick"] - (anchor + CP[RX[role]] - PRE)) <= 64, "RX window mistimed")
    check(type(e["ack"]) is bool and type(e["gap"]) is bool, "missing TX or RX status")


def record(dest, p, pilot, produce):
    """Seal only after the producer returned and the endpoint was released."""
    validate_plan(p)
    dest = new_folder(dest)
    save(dest/"rtt-plan.json", p)
    n = 0
    role = p["role"]
    clock = None
    key = identity(p["trial"], role, p["run_id"])
    try:
        tags = [marker(key, i) for i in range(p["cycles"])]
        check(pilot.dtype == np.dtype("<i2") and pilot.shape == (LENGTH[TX[role]], 2),
              "bad local pilot")
        with (dest/"tx-pilot.c16").open("xb") as f:
            f.write(pilot.tobytes())
        with ExitStack() as stack:
            events = stack.enter_context((dest/"events.jsonl").open("x", encoding="utf8"))
            raw = stack.enter_context((dest/"rx.c16").open("xb"))

            def ready(meta):
                nonlocal clock
                check(clock is None, "device reinitialized")
                validate_clock(meta, role)
                save(dest/"clock.json", meta)
                clock = dict(meta)

            def burst(i):
                return make_burst(TX[role], pilot, tags[i])

            def emit(i, tx_cp_tick, rx_first_tick, iq, ack, gap=False):
                nonlocal n
                check(clock is not None and n < p["cycles"], "unexpected cycle")
                check(iq.shape == (WINDOW, 2) and iq.dtype == np.dtype("<i2"), "RX must be sc16")
                e = dict(index=i, tx_cp_tick=tx_cp_tick, rx_first_tick=rx_first_tick, ack=ack, gap=gap,
                         burst_sha256=hashlib.sha256(burst(i).tobytes()).hexdigest())
                validate_event(p, clock, n, e)
                raw.write(iq.tobytes())
                events.write(compact(e)+"\n")
                n += 1

            produce(ready, burst, emit)
            check(clock is not None and n == p["cycles"], "short endpoint recording")
        manifest = dict(schema="toa-rtt40/capture-v1", completed=True, physical=p["physical"],
                        run_id=p["run_id"], files={f: sha(dest/f) for f in FILES}, sealed=utc())
        save(dest/"capture.json", manifest)
        digest = sha(dest/"capture.json")
        (dest/"capture.sha256").write_text(digest+"\n", encoding="ascii")
        return dict(folder=str(dest), role=role, cycles=n, physical=p["physical"], sha256=digest)
    except BaseException as error:
        save(dest/"incomplete.json", dict(cycles=n, error=str(error), at=utc()))
        raise


class Endpoint:
    def __init__(self, path, role):
        self.path = Path(path).resolve(strict=True)
        self.seal = sha(self.path/"capture.json")
        check(not (self.path/"incomplete.json").exists() and
              (self.path/"capture.sha256").read_text("ascii").strip() == self.seal, "unsealed endpoint")
        cap = read(self.path/"capture.json")
        check(cap["schema"] == "toa-rtt40/capture-v1" and cap["completed"] is True,
              "unrecognized or incomplete capture")
        self.files = cap["files"]
        self.verify()
        self.p = p = read(self.path/"rtt-plan.json")
        validate_plan(p)
        check(p["role"] == role and p["run_id"] == cap["run_id"] and
              p["physical"] is cap["physical"], "swapped or inconsistent endpoint")
        self.clock = read(self.path/"clock.json")
        validate_clock(self.clock, role)
        self.key = identity(p["trial"], role, p["run_id"])
        self.count = p["cycles"]
        self.rate = self.clock["rate_hz"]
        check((self.path/"rx.c16").stat().st_size == self.count * WINDOW * 4,
              "wrong RX window count")
        with (self.path/"events.jsonl").open(encoding="utf8") as stream:
            self.events = [parse(line) for line in stream]
        check(len(self.events) == self.count, "missing events")
        tx = np.fromfile(self.path/"tx-pilot.c16", dtype="<i2").reshape(-1,2)
        for i, row in enumerate(self.events):
            validate_event(p, self.clock, i, row)
            wave = make_burst(TX[role], tx, marker(self.key, i))
            check(hashlib.sha256(wave.tobytes()).hexdigest() == row["burst_sha256"],
                  "TX burst mismatch")

    def blocks(self):
        # A view retained by a detector must not keep a Windows file mapping locked.
        with (self.path/"rx.c16").open("rb") as f:
            for event in self.events:
                raw = f.read(WINDOW * 4)
                check(len(raw) == WINDOW * 4, "short RX window")
                yield event, np.frombuffer(raw, dtype="<i2").reshape(WINDOW, 2)
            check(not f.read(1), "trailing RX samples")

    def verify(self):
        check(sha(self.path/"capture.json") == self.seal and set(self.files) == set(FILES)
              and (self.path/"capture.sha256").read_text("ascii").strip() == self.seal
              and not (self.path/"incomplete.json").exists(),
              "manifest changed")
        for name in FILES:
            check(self.files[name] == sha(self.path/name), name+" changed")
