#!/usr/bin/env python3
"""One-session B210 PPS comparison. No RF tuning, stream or host clock adjustment."""
import argparse
from contextlib import contextmanager
import ctypes as C
from ipaddress import IPv4Address, IPv4Network
import json
import math
import re
import secrets
import socket
import sys
import threading
import time

if __package__:
    from .uhd_iq import UHDReceiver
else:
    from uhd_iq import UHDReceiver

HZ = 30_720_000
PRE = 3
POST = 12
PORT = 49176
VERSION = "b210-pair/1"


def require(ok, why):
    if not ok:
        raise RuntimeError(why)


def dt(a, b):
    return (a[0] - b[0]) + (a[1] - b[1])


def say(event, **fields):
    print(json.dumps(dict(event=event, **fields), allow_nan=False), flush=True)


class LiveClock:
    """Borrow the already configured radio. Never open, tune, or release it."""
    def __init__(self, radio, zero, stop):
        self.r = r = radio
        self.stop = stop
        self.can_zero = zero
        self.rate = r.number("usrp_get_master_clock_rate", r.usrp, 0)
        require(abs(self.rate - HZ) < 0.5, "unexpected master clock rate")
        deadline = time.monotonic() + 5
        while r.sensor("ref_locked") is not True:
            require(time.monotonic() < deadline, "no 10 MHz lock")
            time.sleep(0.05)
        self.health()
        # Eliminate a stale internal-clock latch before announcing readiness.
        self.next_edge()

    def health(self):
        if self.stop.is_set():
            raise InterruptedError("PPS 配对已中断")
        r = self.r
        require(r.text("usrp_get_clock_source", r.usrp, 0) == "external" and
                r.text("usrp_get_time_source", r.usrp, 0) == "external", "external source changed")
        require(r.sensor("ref_locked") is True, "lost 10 MHz lock")
        require(r.number("usrp_get_master_clock_rate", r.usrp, 0) == self.rate, "master clock changed")

    def next_edge(self, previous=None):
        if previous is None:
            previous = self.r.hardware_time(pps=True)
        return self.r.wait_for_pps(tuple(previous), self.stop)

    def snap(self):
        self.health()
        edge = self.r.hardware_time(pps=True)
        now = self.r.hardware_time()
        require(edge == self.r.hardware_time(pps=True), "PPS crossed while reading")
        age = dt(now, edge)
        require(0.08 < age < 0.70, f"unsafe PPS phase {age:.6f} s, last={edge}, now={now}")
        return {"edge": list(edge), "age": age, "rate": self.rate}

    def arm(self, expected):
        require(self.can_zero, "zeroing not enabled or already requested")
        before = self.snap()
        require(before["edge"] == expected and before["age"] < 0.55, "late or wrong PPS, will not arm")
        self.can_zero = False
        self.r.call("usrp_set_time_next_pps", self.r.usrp, 0, 0.0, 0)
        after = self.snap()
        say("armed", for_next_pps=0, phase_s=after["age"])
        require(after["edge"] == expected and after["age"] < 0.65, "late arm, discard run")
        return after


class Clock(LiveClock):
    """Standalone diagnostic only."""
    def __init__(self, radio, serial, zero):
        r = radio
        require(re.fullmatch("[a-zA-Z0-9_-]+", serial), "invalid serial")
        args = ("type=b200,serial=" + serial).encode("ascii")
        found = r.vector("usrp_find", args)
        require(len(found) == 1 and "serial=" + serial in found[0].split(","), "B210 serial missing or ambiguous")
        r.call("usrp_make", C.byref(r.usrp), args)
        board = r.text("usrp_get_mboard_name", r.usrp, 0)
        require("B210" in board, "not a B210")
        if zero:
            r.bind_pps_setter()
        r.call("usrp_set_clock_source", r.usrp, b"external", 0)
        r.call("usrp_set_time_source", r.usrp, b"external", 0)
        r.call("usrp_set_master_clock_rate", r.usrp, float(HZ), 0)
        super().__init__(r, zero, threading.Event())
        say("ready", board=board, serial=serial, uhd=r.text("get_version_string"),
            master_hz=self.rate, sources="external/external", ref_locked=True)


@contextmanager
def device(serial, zero):
    r = UHDReceiver()
    try:
        yield Clock(r, serial, zero)
    finally:
        r.close()
        say("released", serial=serial)


def bracket(a, remote, b, elapsed):
    """A remote read must fall inside the local request/reply on a single PPS interval."""
    for snap in (a, remote, b):
        sec, frac = snap["edge"]
        require(type(sec) is int and 0 <= sec < 2**40 and 0 <= frac < 1, "bad device time")
        require(0.08 < snap["age"] < 0.70 and abs(snap["rate"] - HZ) < 0.5, "invalid snapshot")
    require(a["edge"] == b["edge"], "PPS crossed during exchange")
    lo, hi = a["age"], b["age"]
    require(0 <= elapsed <= 0.18 and 0 <= hi - lo <= 0.18, "exchange took too long")
    # This is a coarse edge selection guard only. It cannot measure PPS cable skew.
    require(lo - 0.001 <= remote["age"] <= hi + 0.001, "inconsistent PPS phases")
    return round((hi - lo) * 1000, 3)


def interval(last, snap):
    require(last["rate"] == snap["rate"], "rate changed")
    cycles = dt(snap["edge"], last["edge"]) * snap["rate"]
    skew = round(cycles) - HZ
    require(abs(skew) <= 1, f"missing or irregular PPS, {cycles:.5f} ticks")
    return skew


def check_label(snap, label):
    # Compare integer tick counts, not large floating-point seconds. A 30.72 MHz
    # B210 can report 30720000.023935355 Hz for the time_spec conversion.
    seconds, fraction = snap["edge"]
    ticks = round((seconds + fraction) * snap["rate"])
    error = ticks - label * HZ
    require(abs(error) <= 1, f"wrong PPS label {label}, {error} ticks from target")
    return error


def send(stream, kind, **payload):
    stream.write((json.dumps(dict(kind=kind, **payload), allow_nan=False) + "\n").encode("ascii"))
    stream.flush()


def receive(stream, kind):
    line = stream.readline(2049)
    require(line.endswith(b"\n") and len(line) <= 2048, "peer closed or invalid frame")
    msg = json.loads(line)
    require(isinstance(msg, dict) and msg.get("kind") == kind, f"expected {kind}")
    return msg


def handshake(stream, leader, zero):
    options = dict(version=VERSION, leader=leader, zero=zero, pre=PRE, post=POST)
    send(stream, "hello", **options)
    options["leader"] = not leader
    require(receive(stream, "hello") == dict(kind="hello", **options), "protocol or --zero mismatch")


def serve(stream, clock, zero):
    for i in range(PRE + POST):
        require(receive(stream, "sample")["i"] == i, "sequence mismatch")
        snap = clock.snap()
        send(stream, "sampled", i=i, snapshot=snap)
        say("sample", i=i, snapshot=snap)
        if zero and i == PRE - 1:
            require(receive(stream, "arm")["edge"] == snap["edge"], "unexpected arm edge")
            send(stream, "armed", snapshot=clock.arm(snap["edge"]))
    receive(stream, "verified")
    clock.health()
    send(stream, "done")


class DiagnosticPeer:
    def __init__(self, stream):
        self.stream = stream

    def sample(self, i):
        send(self.stream, "sample", i=i)
        msg = receive(self.stream, "sampled")
        require(msg["i"] == i, "stale reply")
        return msg["snapshot"]

    def arm(self, edge):
        send(self.stream, "arm", edge=edge)
        return receive(self.stream, "armed")["snapshot"]

    def finish(self):
        send(self.stream, "verified")
        receive(self.stream, "done")


def compare(peer, clock, zero):
    prev = None
    pair_errors = []
    records = []
    max_exchange = 0.0
    for i in range(PRE + POST):
        edge = clock.next_edge(None if prev is None else prev[0]["edge"])
        time.sleep(0.20)
        start = time.monotonic()
        a = clock.snap()
        require(tuple(a["edge"]) == tuple(edge) and a["age"] < 0.38, "missed comparison window")
        remote = peer.sample(i)
        b = clock.snap()
        ms = bracket(a, remote, b, time.monotonic() - start)
        max_exchange = max(ms, max_exchange)
        detail = {}
        if prev is not None and not (zero and i == PRE):
            detail["interval_ticks_minus_nominal"] = [interval(prev[0], a), interval(prev[1], remote)]
        if zero and i >= PRE:
            label = i - PRE
            w, l = check_label(a, label), check_label(remote, label)
            require(abs(w - l) <= 1, "PPS latches differ by more than one nominal tick")
            pair_errors.append(w - l)
            detail.update(label=label, label_error_ticks=[w, l])
        record = dict(i=i, windows=a, linux=remote, after_age=b["age"], exchange_ms=ms, **detail)
        records.append(record)
        say("pair", **record)
        if zero and i == PRE - 1:
            require(b["age"] < 0.42, "insufficient time to arm both radios")
            armed = peer.arm(remote["edge"])
            c = clock.snap()
            require(armed["edge"] == remote["edge"], "remote PPS changed before arm")
            bracket(b, armed, c, time.monotonic() - start)
            clock.arm(a["edge"])
        prev = a, remote
    clock.health()
    peer.finish()
    summary = dict(paired=PRE+POST, labels_checked=len(pair_errors),
                   max_pair_difference_ticks=max(map(abs, pair_errors), default=None),
                   max_exchange_ms=max_exchange, rf_phase_or_range_verified=False)
    say("summary", **summary)
    return dict(**summary, observations=records)


def session(sock, leader, serial, zero):
    sock.settimeout(50)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    with sock.makefile("rwb") as stream:
        handshake(stream, leader, zero)
        with device(serial, zero) as clock:
            send(stream, "ready")
            receive(stream, "ready")
            sock.settimeout(5)
            if leader:
                compare(DiagnosticPeer(stream), clock, zero)
            else:
                serve(stream, clock, zero)

PRS_POWER_Q = (184, 206, 232, 260)
PRS_GAIN_RX_DB = tuple(range(20, 51, 5))
PRS_GAIN2_RX_DB = tuple(range(77))
_GAIN_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUV"


def parse_rx(text):
    """B210 RX gain in whole dB, with no rounding or implicit signs."""
    if not isinstance(text, str) or not re.fullmatch(r"0|[1-9][0-9]?", text) or int(text) not in PRS_GAIN2_RX_DB:
        raise ValueError("RX gain must be an integer within 0 to 76 dB")
    return int(text)


def parse_tx(text):
    """Read a decimal dB setting into exact quarter-dB units without rounding."""
    match = re.fullmatch(r"(0|[1-9][0-9]?)(?:\.(0|00|25|5|50|75))?", text) if isinstance(text, str) else None
    if not match:
        raise ValueError("TX gain must be a decimal number in 0.25 dB steps")
    txq = 4 * int(match[1]) + int((match[2] or "").ljust(2, "0")) // 25
    if txq > 359:
        raise ValueError("TX gain must be within 0 to 89.75 dB")
    return txq


def gain_code(txq, gain):
    """Preserve all deployed T codes. Z encodes the remaining AD9361 gain pairs."""
    require(type(txq) is int and 0 <= txq <= 359, "invalid TX quarter-dB value")
    require(type(gain) is int and gain in PRS_GAIN2_RX_DB, "unsupported PRS RX gain")
    if txq <= 280 and gain in PRS_GAIN_RX_DB:
        return f"T{txq * 8 + (gain - 20) // 5:03X}"
    n = txq * 77 + gain
    return "Z" + "".join(_GAIN_ALPHABET[(n >> shift) & 31] for shift in (10, 5, 0))


def check_prs_gain(settings):
    """The gain experiment has a separate handshake from the q sweep."""
    gain = settings.get("prs_gain_rx_db")
    allowed = PRS_GAIN2_RX_DB if "prs_gain_tx_qdb" in settings else PRS_GAIN_RX_DB
    require(type(gain) is int and gain in allowed and settings.get("rx_gain_db") == gain,
            "PRS gain step must match the configured RX gain")
    if "prs_gain_tx_qdb" in settings:
        gain_code(settings["prs_gain_tx_qdb"], gain)
    require(settings.get("prs20_rb") == 48 and type(settings.get("prs_power_q")) is int
            and settings["prs_power_q"] == 184 and settings.get("buffer_in_memory") is True
            and settings.get("pps_epoch") == "paired_pps"
            and settings.get("clock_source") == settings.get("time_source") == "external"
            and settings.get("master_clock_rate_hz") == settings.get("sample_rate_hz") == HZ
            and settings.get("bandwidth_hz") == 20_000_000
            and settings.get("center_freq_hz") == 3_604_800_000
            and settings.get("rx_antenna") == "TX/RX",
            "PRS gain step requires the buffered 48 RB, q=184 external PPS profile")


class OaiPeer:
    """The OAI plugin owns TX. Its dedicated protocol cannot pair with the diagnostic."""
    def __init__(self, stream, prs20_rb=None, prs_power_q=None, prs_gain_rx_db=None, prs_gain_tx_qdb=None):
        self.stream = stream
        self.session_id = secrets.token_hex(16)
        require(prs20_rb in (None, 24, 48), "unsupported OAI PRS profile")
        self.tx_rate = HZ if prs20_rb else HZ/2
        hello = f"G{prs20_rb}B" if prs20_rb else "GNB3"
        if prs_power_q is not None:
            require(prs20_rb == 48 and type(prs_power_q) is int and prs_power_q in PRS_POWER_Q,
                    "unsupported PRS power step")
            hello = f"P{prs_power_q}"
        if prs_gain_tx_qdb is not None:
            require(prs_power_q == 184, "TX/RX gain pairing requires q=184")
            hello = gain_code(prs_gain_tx_qdb, prs_gain_rx_db)
        elif prs_gain_rx_db is not None:
            require(prs_power_q == 184 and type(prs_gain_rx_db) is int and prs_gain_rx_db in PRS_GAIN_RX_DB,
                    "unsupported PRS gain step")
            hello = f"G{prs_gain_rx_db:03d}"
        self.command(hello + " " + self.session_id)
        self.reply("READY", self.session_id)

    def command(self, line):
        self.stream.write((line + "\n").encode("ascii"))
        self.stream.flush()

    def reply(self, kind, ident, extra=0):
        raw = self.stream.readline(257)
        require(raw.endswith(b"\n") and len(raw) <= 256, "OAI closed connection or invalid message")
        fields = raw.decode("ascii").split()
        require(len(fields) == 2 + extra and fields[:2] == [kind, str(ident)],
                f"expected OAI {kind} for this session")
        return fields[2:]

    def snapshot(self, kind, i):
        sec, frac, age, rate = self.reply(kind, i, 4)
        return dict(edge=[int(sec), float(frac)], age=float(age), rate=float(rate))

    def sample(self, i):
        self.command(f"S {i}")
        return self.snapshot("P", i)

    def arm(self, edge):
        self.command("Z")
        return self.snapshot("A", PRE-1)

    def finish(self):
        self.command("V")
        self.reply("PASS", self.session_id)

    def first_tx(self):
        tick, rate = self.reply("TX", self.session_id, 2)
        rate = float(rate)
        require(abs(rate - self.tx_rate) < 0.5 and tick.isdigit() and
                (POST - 1) * rate <= int(tick) < 2**64, "invalid OAI TX notification")
        return int(tick), rate


def sync_capture(radio, settings, stop):
    """Bind the paired epoch to this open RX handle through the first full marked TX."""
    if "prs_gain_rx_db" in settings or "prs_gain_tx_qdb" in settings:
        check_prs_gain(settings)
        # A mismatch must prevent the hello, before the peer can arm its transmitter.
        require(radio.number("usrp_get_rx_gain", radio.usrp, 0, b"") == settings["prs_gain_rx_db"],
                "PRS RX gain readback does not match the selected step")
    local = lab_ip(settings["pps_local_ip"])
    peer_ip = lab_ip(settings["pps_peer_ip"])
    require(local != peer_ip, "PPS peers need different addresses")
    clock = LiveClock(radio, True, stop)
    say("connecting_oai", peer=peer_ip, port=PORT)
    with socket.create_connection((peer_ip, PORT), timeout=6, source_address=(local, 0)) as sock:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with sock.makefile("rwb") as stream:
            peer = OaiPeer(stream, settings.get("prs20_rb"), settings.get("prs_power_q"),
                           settings.get("prs_gain_rx_db"), settings.get("prs_gain_tx_qdb"))
            result = compare(peer, clock, True)
            say("waiting_for_oai_tx", session_id=peer.session_id)
            sock.settimeout(15)
            tick, rate = peer.first_tx()
    clock.health()
    full, frac = radio.hardware_time()
    # A notification concerns a scheduled buffer, not RF reception. Check the
    # same relative time origin is still in use before issuing any RX command.
    require(-1 < (full + frac) - tick/rate < 2, "TX/RX epochs diverged before capture")
    if "prs_power_q" in settings:
        result["prs_power_q"] = settings["prs_power_q"]
    if "prs_gain_rx_db" in settings:
        result["prs_gain_rx_db"] = settings["prs_gain_rx_db"]
    if "prs_gain_tx_qdb" in settings:
        result["prs_gain_tx_qdb"] = settings["prs_gain_tx_qdb"]
    return dict(**result, mode="paired_pps", session_id=peer.session_id,
                clock_basis="shared_external_pps", armed_seconds=0, verified_pps_seconds=POST-1,
                first_tx_tick=str(tick), tx_rate_hz=rate)


def lab_ip(s):
    address = IPv4Address(s)
    if not any(address in IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("use a private IPv4 address on the bench LAN")
    return str(address)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("role", choices=("linux", "windows"))
    parser.add_argument("--serial", required=True)
    parser.add_argument("--local", required=True, type=lab_ip)
    parser.add_argument("--peer", required=True, type=lab_ip)
    parser.add_argument("--zero", action="store_true", help="both sides opt in to loading zero at one PPS")
    args = parser.parse_args()
    try:
        require(args.local != args.peer, "specify two separate hosts")
        if args.role == "linux":
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind((args.local, PORT))
                listener.listen(1)
                listener.settimeout(900)
                say("LISTENING", ip=args.local, peer=args.peer, port=PORT, zero=args.zero, timeout_s=900)
                conn, (ip, _) = listener.accept()
            with conn:
                require(ip == args.peer, "unexpected peer, stopping before device access")
                session(conn, False, args.serial, args.zero)
        else:
            with socket.create_connection((args.peer, PORT), timeout=6, source_address=(args.local, 0)) as conn:
                session(conn, True, args.serial, args.zero)
        print("PASS: " + ("COMMON_PPS_LABELS_0_TO_11" if args.zero else "READ_ONLY_PAIRS_NO_EPOCH"), flush=True)
        print("Scope: this device session only. No RF or precision alignment test.", flush=True)
        return 0
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, OverflowError, KeyboardInterrupt) as exc:
        print(f"FAIL: {exc!r}. Discard this run. No automatic retry.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
