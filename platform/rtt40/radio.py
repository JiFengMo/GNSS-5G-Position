"""Optional single-B210 TDD endpoint. Importing this module never opens UHD."""
from __future__ import annotations

import re
import time
import traceback
from typing import Callable

import numpy as np

from common import (CP, LENGTH, MAX_CYCLES, PERIOD, PRE, PREFIX, PROFILE, RATE, RX,
                    TX, WINDOW, check, integer, number)


def _locked(dev):
    return (dev.get_mboard_sensor("ref_locked", 0).to_bool()
            and dev.get_tx_sensor("lo_locked", 0).to_bool()
            and dev.get_rx_sensor("lo_locked", 0).to_bool())


def _configure(dev, types, serial, tx_db, rx_db):
    check("B210" in dev.get_mboard_name(0)
          and dev.get_usrp_rx_info(0)["mboard_serial"] == serial, "unexpected B210")
    dev.set_clock_source("external", 0)
    dev.set_time_source("external", 0)
    dev.set_master_clock_rate(RATE, 0)
    dev.set_rx_agc(False, 0)
    for direction, gain in (("tx", tx_db), ("rx", rx_db)):
        for field, value in (("rate", RATE), ("freq", types.TuneRequest(PROFILE["center_hz"])),
                             ("antenna", "TX/RX"), ("bandwidth", PROFILE["bandwidth"]),
                             ("gain", gain)):
            getattr(dev, f"set_{direction}_{field}")(value, 0)
    deadline = time.monotonic() + 3
    while not _locked(dev):
        check(time.monotonic() < deadline, "external reference or LO unlock")
        time.sleep(.05)


def _readback(dev, tx_db, rx_db):
    rate = dev.get_master_clock_rate(0)
    check(abs(rate - RATE) < .5 and _locked(dev)
          and dev.get_time_source(0) == dev.get_clock_source(0) == "external",
          "clock, PPS source or LO mismatch")
    meta = dict(rate_hz=rate, clock_source="external", time_source="external",
                time_basis="device-pps-local", antenna="TX/RX", channel=0,
                ref_locked=True, lo_locked=True, cpu_format="fc32", otw_format="sc16")
    for direction, gain in (("tx", tx_db), ("rx", rx_db)):
        check(getattr(dev, f"get_{direction}_antenna")(0) == "TX/RX", "antenna mismatch")
        for field, key, expected, tol in (("rate", "hz", rate, .01),
                                          ("freq", "center_hz", PROFILE["center_hz"], 1),
                                          ("bandwidth", "bw_hz", PROFILE["bandwidth"], 1),
                                          ("gain", "db", gain, .02)):
            actual = getattr(dev, f"get_{direction}_{field}")(0)
            check(abs(actual - expected) < tol, f"{direction} {field} mismatch: {actual}")
            meta[f"{direction}_{key}"] = actual
    return meta


def _pps(dev, types, rate):
    """Observe two edges, label one future edge once, verify three labelled edges."""
    prev = dev.get_time_last_pps(0).to_ticks(rate)
    ticks = []
    for k in range(-2, 3):
        deadline = time.monotonic() + 1.65
        while (tick := dev.get_time_last_pps(0).to_ticks(rate)) == prev:
            check(time.monotonic() < deadline, "missing external PPS")
            time.sleep(.004)
        check(0 <= dev.get_time_now(0).to_ticks(rate) - tick < RATE // 4, "late PPS read")
        if k not in (-2, 0):
            check(abs(tick - prev - RATE) <= 1, "invalid PPS interval")
        if k == -1:
            dev.set_time_next_pps(types.TimeSpec(10.0), 0)
            check(0 <= dev.get_time_now(0).to_ticks(rate) - tick < RATE // 2, "late PPS arm")
        if k >= 0:
            check(abs(tick - round(10 * rate) - k * RATE) <= 1, "incorrect PPS label")
            ticks.append(tick)
        prev = tick
    return ticks


def _receive(rx, types, rate, expected):
    data = np.empty((1, WINDOW), dtype=np.complex64)
    md = types.RXMetadata()
    total = 0
    while total < WINDOW:
        n = rx.recv(data[:, total:], md, .15)
        check(md.error_code == types.RXMetadataErrorCode.none and md.has_time_spec
              and not md.out_of_sequence and 0 < n <= WINDOW - total,
              f"bad RX metadata: {md.error_code}, samples={n}")
        tick = md.time_spec.to_ticks(rate)
        if total == 0:
            first = tick
            check(abs(first - expected) <= 1, "unexpected RX start")
        check(tick == first + total, "RX timestamp discontinuity")
        total += n
        check(md.end_of_burst == (total == WINDOW), "RX burst boundary mismatch")
    check(np.isfinite(data).all(), "nonfinite RX samples")
    iq = np.rint(data.view(np.float32).reshape(-1, 2) * 32768)
    return first, iq.clip(-32768, 32767).astype("<i2")


def _run(dev, tx, rx, types, role, serial, tx_db, rx_db, cycles, burst, emit, ready):
    meta = _readback(dev, tx_db, rx_db)
    rate = meta["rate_hz"]
    # Require Python bindings with asynchronous TX status before any timed command.
    event = types.TXAsyncMetadata()
    poll = tx.recv_async_msg
    stamps = _pps(dev, types, rate)
    origin = 13 * RATE
    ready(dict(meta, origin_tick=origin, pps_ticks=stamps, serial=serial))
    for i in range(cycles):
        start = origin + i * PERIOD
        cp = start + CP[TX[role]]
        send_tick, receive_tick = cp - PREFIX, start + CP[RX[role]] - PRE
        raw = burst(i)
        check(raw.dtype == np.dtype("<i2") and raw.shape == (PREFIX + LENGTH[TX[role]], 2),
              "invalid sc16 burst")
        buf = np.ascontiguousarray(raw, dtype=np.float32).view(np.complex64).reshape(1, -1)
        buf /= 32768
        cmd = types.StreamCMD(types.StreamMode.num_done)
        cmd.num_samps, cmd.stream_now = WINDOW, False
        cmd.time_spec = types.TimeSpec.from_ticks(receive_tick, rate)
        md = types.TXMetadata()
        md.start_of_burst = md.end_of_burst = md.has_time_spec = True
        md.time_spec = types.TimeSpec.from_ticks(send_tick, rate)
        if i == 0:
            ahead = (start - dev.get_time_now(0).to_ticks(rate)) / rate
            time.sleep(max(0., ahead - .050))
        if i % 50 == 0:
            edge = dev.get_time_last_pps(0).to_ticks(rate)
            check(_locked(dev) and abs(edge - (start - RATE)) <= 1, "lost PPS or lock")
        check(not poll(event, 0.), "unexpected prior TX event")
        first = min(send_tick, receive_tick)
        check(first - dev.get_time_now(0).to_ticks(rate) > RATE // 250, "missed TDD lead time")
        rx.issue_stream_cmd(cmd)
        check(send_tick - dev.get_time_now(0).to_ticks(rate) > RATE // 500, "missed TX lead time")
        check(tx.send(buf, md, .1) == len(raw), "short TX burst")
        tick, iq = _receive(rx, types, rate, receive_tick)
        # Only one burst may be outstanding. An ACK is not an RF timestamp.
        check(poll(event, .15) and event.channel == 0 and int(event.event_code) == 1,
              "missing TX ACK or asynchronous TX error")
        if event.has_time_spec:
            check(send_tick <= event.time_spec.to_ticks(rate) < send_tick + PERIOD,
                  "TX ACK outside burst period")
        check(not poll(event, 0.), "extra TX event")
        emit(i, cp, tick, iq, True)
    check(not poll(event, .025), "late asynchronous TX error")
    _readback(dev, tx_db, rx_db)


def capture(*, role: str, serial: str, tx_db: float, rx_db: float, cycles: int,
            burst: Callable[[int], np.ndarray], emit: Callable[..., None],
            ready: Callable[[dict], None], armed: bool = False) -> None:
    """Execute a finite local plan. There is no discovery, retry or peer control."""
    check(armed is True, "B210 capture requires explicit arming")
    check(role in TX and isinstance(serial, str) and re.fullmatch("[A-Za-z0-9]{1,32}", serial),
          "invalid role or serial")
    number(tx_db, 0, 70 if role == "base" else 50, "TX gain")
    number(rx_db, 0, 76, "RX gain")
    integer(cycles, 1, MAX_CYCLES, "cycles")
    try:
        import uhd
    except ImportError as exc:
        raise RuntimeError("B210 capture requires the UHD Python bindings") from exc

    dev = uhd.usrp.MultiUSRP("type=b200,serial=" + serial)
    tx = rx = None
    try:
        _configure(dev, uhd.types, serial, tx_db, rx_db)
        args = uhd.usrp.StreamArgs("fc32", "sc16")
        args.channels = [0]
        rx = dev.get_rx_stream(args)
        tx = dev.get_tx_stream(args)
        _run(dev, tx, rx, uhd.types, role, serial, tx_db, rx_db, cycles, burst, emit, ready)
    except BaseException as exc:
        # No more TX calls. A previously queued finite SOB/EOB cannot be revoked.
        traceback.clear_frames(exc.__traceback__)
        if rx is not None:
            try:
                rx.issue_stream_cmd(uhd.types.StreamCMD(uhd.types.StreamMode.stop_cont))
            except Exception as stop_error:
                exc.add_note(f"RX stop also failed: {stop_error}")
        raise
    finally:
        # UHD Python streamers and MultiUSRP own their C++ handles via RAII.
        del tx, rx, dev
