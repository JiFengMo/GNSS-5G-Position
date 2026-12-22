#!/usr/bin/env python3
"""Convert one instrumented OAI gNB log to SSB CP transmit events."""

import argparse
import csv
from fractions import Fraction
import json
from pathlib import Path
import re
import sys


PPS = re.compile(r"\bTOA_PPS host_tai=(\d+) device_second=(\d+) shift_ms=(\d+)")
PAIRED = re.compile(r"\bTOA_PPS_PAIR session=([0-9a-f]{32}) zero=0 verified=11 count=12 master_hz=([\d.eE+-]+)")
SSB = re.compile(r"\bTOA_SSB sfn=(\d+) pci=(\d+) cp_offset=(\d+)")
TX = re.compile(r"\bTOA_TX sfn=(\d+) tick=(\d+) rate_hz=([\d.eE+-]+) sent=(-?\d+) requested=(\d+)")
TX_ERROR = re.compile(r"\bTOA_TX_ERROR code=(\d+) tick=(-?\d+)")
HEADER = ("epoch", "pci", "sfn", "half_frame", "ssb_index", "tx_tick", "tx_rate_hz", "status")


def validate_pair(timing):
    rows = timing["observations"]
    if (not re.fullmatch(r"[0-9a-f]{32}", timing["session_id"]) or timing["armed_seconds"] != 0
            or timing["verified_pps_seconds"] != 11 or timing["labels_checked"] != 12
            or timing["paired"] != 15 or len(rows) != 15 or timing["clock_basis"] != "shared_external_pps"):
        raise ValueError("missing verified paired PPS epoch")
    previous = None
    worst = 0
    for i, row in enumerate(rows):
        if row["i"] != i or not 0 <= row["exchange_ms"] <= 180:
            raise ValueError("invalid paired PPS evidence")
        ticks = []
        for side in ("windows", "linux"):
            full, frac = row[side]["edge"]
            rate = row[side]["rate"]
            if (type(full) is not int or full < 0 or not 0 <= frac < 1
                    or not abs(rate - 30_720_000) < .5):
                raise ValueError("invalid paired PPS readback")
            ticks.append(round((full + frac) * rate))
        if previous and i != 3 and any(abs(b-a-30_720_000) > 1 for a, b in zip(previous, ticks)):
            raise ValueError("paired PPS interval mismatch")
        if i >= 3:
            worst = max(worst, abs(ticks[0] - ticks[1]))
            if (row["label"] != i-3 or any(abs(t - (i-3)*30_720_000) > 1 for t in ticks)):
                raise ValueError("paired PPS labels inconsistent")
        previous = ticks
    if worst > 1 or timing["max_pair_difference_ticks"] != worst:
        raise ValueError("paired PPS counter mismatch")


def capture_timing(path):
    with path.open(encoding="utf-8") as stream:
        capture = json.load(stream)
    timing = capture["actual"]["pps_epoch"]
    if timing and timing["mode"] == "paired_pps":
        if capture["complete"] is not True:
            raise ValueError(f"{path}: incomplete paired capture")
        validate_pair(timing)
        return timing
    if (not capture["complete"] or timing["mode"] != "oai_tai" or
            timing["verified_host_tai_seconds"] != timing["verified_pps_seconds"] + 1):
        raise ValueError(f"{path}: expected a complete capture with verified OAI PPS timing")
    return timing["tai_shift_ms"]


def convert(stream, epoch, rx_timings=(), *, paired_rate=15_360_000):
    if paired_rate not in (15_360_000, 30_720_000):
        raise ValueError("unsupported paired sample rate")
    paired = [t for t in rx_timings if isinstance(t, dict)]
    if paired:
        if len(rx_timings) != 1:
            raise ValueError("each paired epoch requires exactly one capture")
        if epoch is None:
            epoch = paired[0]["session_id"]
        if epoch != paired[0]["session_id"]:
            raise ValueError("epoch must equal paired session ID")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", epoch or ""):
        raise ValueError("invalid epoch identifier")
    pps = None
    pending = {}
    events = []
    previous_tick = -1
    active_profile = None
    for number, line in enumerate(stream, 1):
        if "TOA_PAIR_FAILED" in line:
            raise ValueError(f"line {number}: failed paired session")
        if match := PAIRED.search(line):
            session, master = match.groups()
            if (pps is not None or not paired or epoch != session or
                    not abs(float(master) - 30_720_000) < .5):
                raise ValueError(f"line {number}: paired session mismatch or missing capture")
            pps = 11
        elif "TOA_PPS_PAIR" in line:
            raise ValueError(f"line {number}: malformed paired PPS marker")
        elif match := PPS.search(line):
            host, device, shift = map(int, match.groups())
            if paired or pps is not None or host != device + 1 or shift not in (0, 500):
                raise ValueError(f"line {number}: invalid PPS epoch or combined OAI runs")
            if any(rx_shift != shift for rx_shift in rx_timings):
                raise ValueError(f"line {number}: OAI and RX use different PPS labeling shifts")
            pps = device
        elif match := SSB.search(line):
            sfn, pci, offset = map(int, match.groups())
            if pps is None or sfn > 1023 or sfn % 2 or pci > 1007 or offset == 0 or sfn in pending:
                raise ValueError(f"line {number}: invalid or duplicate SSB marker")
            pending[sfn] = (pci, offset)
        elif match := TX.search(line):
            frame, hardware_tick, rate_hz, sent, requested = match.groups()
            sfn, tick, sent, requested = map(int, (frame, hardware_tick, sent, requested))
            rate = Fraction(rate_hz)
            if (pps is None or sfn > 1023 or sfn % 2 or rate <= 0 or tick < pps * rate or
                    tick <= previous_tick):
                raise ValueError(f"line {number}: invalid or out-of-order TX timestamp")
            if paired and previous_tick == -1:
                timing = paired[0]
                if (tick != int(timing["first_tx_tick"]) or float(rate) != timing["tx_rate_hz"]
                        or abs(rate-paired_rate) >= Fraction(1, 2) or sent != requested or sent <= 0):
                    raise ValueError(f"line {number}: first TX notification mismatch")
            previous_tick = tick
            marker = pending.pop(sfn, None)
            if marker is None:
                continue
            pci, offset = marker
            if offset >= requested or tick + offset >= 2**64:
                raise ValueError(f"line {number}: SSB CP is outside the TX buffer")
            profile = (pci, offset, rate)
            if active_profile is not None and profile != active_profile:
                raise ValueError(f"line {number}: PCI or radio configuration changed within one trace")
            active_profile = profile
            status = "ok" if sent == requested else "short_send"
            events.append((epoch, pci, sfn, 0, 0, tick + offset, rate_hz, status))
        elif TX_ERROR.search(line):
            raise ValueError(f"line {number}: UHD reported a transmit error; use a clean run")
    if pps is None:
        raise ValueError("missing verified TOA_PPS marker")
    if not any(row[-1] == "ok" for row in events):
        raise ValueError("no complete SSB transmit events")
    return events


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--epoch", help="required for oai_tai, inferred from --capture for paired_pps")
    parser.add_argument("--capture", type=Path, action="append", default=[], help="RX capture.json to verify against OAI")
    args = parser.parse_args()
    try:
        with args.log.open(encoding="utf-8", errors="replace") as stream:
            events = convert(stream, args.epoch, [capture_timing(path) for path in args.capture])
    except (OSError, ValueError, KeyError, TypeError, OverflowError, ZeroDivisionError) as exc:
        parser.exit(1, f"OAI SSB trace: {exc}\n")
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(HEADER)
    writer.writerows(events)


if __name__ == "__main__":
    main()
