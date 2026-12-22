#!/usr/bin/env python3
"""Pair hardware-stamped SSB observations with gNB transmit events offline."""

import argparse
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from fractions import Fraction
import json
from pathlib import Path
import re
from statistics import median
import sys


TX_FIELDS = {"epoch", "pci", "sfn", "half_frame", "ssb_index", "tx_tick", "tx_rate_hz", "status"}
RX_PREFIX = "toa_rx: "
NANOSECONDS = 1_000_000_000
LIGHT_M_PER_NS = 0.299792458


@dataclass(frozen=True)
class SsbIdentity:
    epoch: str
    pci: int
    sfn: int
    half_frame: int
    ssb_index: int


@dataclass(frozen=True)
class Event:
    identity: SsbIdentity
    tick: int
    rate: Fraction
    fractional_tick: Fraction = Fraction(0)
    status: str = "ok"

    @property
    def time_ns(self):
        return (self.tick + self.fractional_tick) * NANOSECONDS / self.rate


def bounded_int(value, field, maximum):
    if not re.fullmatch(r"[0-9]+", value or "") or int(value) > maximum:
        raise ValueError(f"invalid {field}: {value!r}")
    return int(value)


def parse_event(fields, side):
    epoch = fields["epoch"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", epoch or ""):
        raise ValueError("invalid epoch")
    identity = SsbIdentity(epoch, bounded_int(fields["pci"], "PCI", 1007),
                           bounded_int(fields["sfn"], "SFN", 1023),
                           bounded_int(fields["half_frame"], "half_frame", 1),
                           bounded_int(fields["ssb_index"], "ssb_index", 63))
    tick = bounded_int(fields[f"{side}_tick"], f"{side}_tick", 2**64 - 1)
    rate = Fraction(fields[f"{side}_rate_hz"])
    if rate <= 0:
        raise ValueError("sample rate must be positive")
    if side == "tx":
        if not fields["status"]:
            raise ValueError("missing TX status")
        return Event(identity, tick, rate, status=fields["status"])
    fractional_tick = Fraction(fields["rx_frac"])
    if not 0 <= fractional_tick < 1:
        raise ValueError("rx_frac must be in [0, 1)")
    return Event(identity, tick, rate, fractional_tick)


def read_tx(path):
    events = []
    with path.open(encoding="utf-8", newline="") as stream:
        rows = csv.DictReader(stream)
        if not rows.fieldnames or not TX_FIELDS.issubset(rows.fieldnames) or len(set(rows.fieldnames)) != len(rows.fieldnames):
            raise ValueError(f"{path}: expected TX CSV columns {', '.join(sorted(TX_FIELDS))}")
        for row in rows:
            try:
                events.append(parse_event(row, "tx"))
            except (ValueError, TypeError, ZeroDivisionError) as exc:
                raise ValueError(f"{path}:{rows.line_num}: {exc}") from exc
    return events


def read_rx(path):
    events = []
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.startswith(RX_PREFIX):
                continue
            try:
                tokens = line[len(RX_PREFIX):].split()
                fields = dict(token.split("=", 1) for token in tokens)
                if len(fields) != len(tokens):
                    raise ValueError("duplicate field in RX observation")
                events.append(parse_event(fields, "rx"))
            except (KeyError, ValueError, ZeroDivisionError) as exc:
                raise ValueError(f"{path}:{line_number}: {exc}") from exc
    return events


def pair_events(rx_events, tx_events, min_ns, max_ns):
    tx_by_identity = defaultdict(list)
    for index, tx in enumerate(tx_events):
        tx_by_identity[tx.identity].append((index, tx.time_ns))

    all_candidates = []
    used = Counter()
    for rx in rx_events:
        rx_ns = rx.time_ns
        candidates = []
        for index, tx_ns in tx_by_identity[rx.identity]:
            delay = rx_ns - tx_ns
            if min_ns <= delay <= max_ns:
                candidates.append((index, delay))
                used[index] += 1
        all_candidates.append(candidates)

    for rx, candidates in zip(rx_events, all_candidates):
        if not candidates:
            yield rx, None, None, "no_tx_in_window"
        elif len(candidates) > 1 or used[candidates[0][0]] > 1:
            yield rx, None, None, "ambiguous"
        else:
            index, delay = candidates[0]
            tx = tx_events[index]
            yield rx, tx, delay, "matched" if tx.status == "ok" else "tx_error"


def profile(rx, tx):
    return {"pci": rx.identity.pci, "ssb_index": rx.identity.ssb_index,
            "rx_rate_hz": str(rx.rate), "tx_rate_hz": str(tx.rate)}


def calibrate(pairs, setup, reference_ns):
    matched = [(rx, tx, delay) for rx, tx, delay, status in pairs if status == "matched"]
    if not matched:
        return None
    rx, tx, _ = matched[0]
    target = profile(rx, tx)
    if any(profile(rx, tx) != target for rx, tx, _ in matched):
        raise ValueError("calibration requires one PCI, SSB index and pair of sample rates")
    delays = [delay for _, _, delay in matched]
    return {"schema": 1, "setup_id": setup, "profile": target, "pairs": len(delays),
            "reference_delay_ns": str(reference_ns),
            "fixed_delay_ns": str(median(delays) - reference_ns)}


def describe_pair(rx, tx, raw_ns, status, calibration, fixed_ns):
    row = {**vars(rx.identity), "rx_tick": str(rx.tick), "rx_frac": float(rx.fractional_tick),
           "rx_rate_hz": str(rx.rate), "status": status}
    if tx is None:
        return row
    row.update(tx_tick=str(tx.tick), tx_rate_hz=str(tx.rate), tx_status=tx.status)
    if status != "matched":
        return row
    row["raw_delay_ns"] = float(raw_ns)
    if calibration is not None:
        if profile(rx, tx) != calibration["profile"]:
            row["status"] = "calibration_profile_mismatch"
        else:
            corrected = raw_ns - fixed_ns
            row["propagation_delay_ns"] = float(corrected)
            if corrected < 0:
                row["status"] = "negative_delay"
            else:
                row["status"] = "ok"
                row["distance_m"] = float(corrected) * LIGHT_M_PER_NS
    return row


def load_calibration(path, setup):
    with path.open(encoding="utf-8") as stream:
        record = json.load(stream)["calibration"]
    if record["schema"] != 1 or record["setup_id"] != setup:
        raise ValueError("calibration schema or setup ID does not match")
    return record, Fraction(record["fixed_delay_ns"])


def parse_ns(text):
    try:
        return Fraction(text)
    except (ValueError, ZeroDivisionError) as exc:
        raise argparse.ArgumentTypeError("expected a finite delay in nanoseconds") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rx", required=True, type=Path, help="replay_toa_iq --toa-rx log")
    parser.add_argument("--tx", required=True, type=Path, help="OAI SSB transmit event CSV")
    parser.add_argument("--setup-id", help="identifies the calibrated RF and clock configuration")
    parser.add_argument("--min-raw-ns", type=parse_ns, default=Fraction(-1_000_000))
    parser.add_argument("--max-raw-ns", type=parse_ns, default=Fraction(1_000_000))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--reference-delay-ns", type=parse_ns, help="known delay to calibrate against")
    mode.add_argument("--calibration", type=Path, help="JSON output from a calibration run")
    args = parser.parse_args()
    try:
        if args.min_raw_ns > args.max_raw_ns:
            raise ValueError("raw delay window is reversed")
        if (args.reference_delay_ns is not None or args.calibration) and not args.setup_id:
            raise ValueError("calibration and calibrated measurements require --setup-id")
        if args.reference_delay_ns is not None and args.reference_delay_ns < 0:
            raise ValueError("reference delay must be nonnegative")
        pairs = list(pair_events(read_rx(args.rx), read_tx(args.tx), args.min_raw_ns, args.max_raw_ns))
        active_calibration, fixed_ns = (load_calibration(args.calibration, args.setup_id)
                                        if args.calibration else (None, None))
        report = {"observations": [describe_pair(*pair, active_calibration, fixed_ns) for pair in pairs]}
        if active_calibration is not None:
            # Keep the identity of the correction for downstream single-use
            # checks. "calibration" remains reserved for calibration runs.
            report["signal"] = "SSB"
            report["applied_calibration"] = active_calibration
        if args.reference_delay_ns is not None:
            report["calibration"] = calibrate(pairs, args.setup_id, args.reference_delay_ns)
        expected = "ok" if args.calibration else "matched"
        report["results"] = sum(row["status"] == expected for row in report["observations"])
        print(json.dumps(report, indent=2, allow_nan=False))
        return 0 if report["results"] else 2
    except (OSError, KeyError, TypeError, ValueError, ZeroDivisionError, OverflowError) as exc:
        print(f"SSB ranging: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
