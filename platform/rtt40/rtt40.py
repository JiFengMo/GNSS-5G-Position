"""Local RTT40 entry points. No network controller or shared trial directory."""
import argparse
from pathlib import Path
import sys
from uuid import uuid4

from common import MAX_CYCLES, TX, check, compact, integer, number, read


def local_path(value):
    if value.startswith(("//", "\\\\")):
        raise argparse.ArgumentTypeError("use a local directory")
    return Path(value)


def parser():
    p = argparse.ArgumentParser(description="40 MHz PRS/SRS RTT", allow_abbrev=False)
    commands = p.add_subparsers(dest="command", required=True)
    sim = commands.add_parser("simulate", allow_abbrev=False, help="synthesize a local record, no UHD")
    sim.add_argument("--scenario", type=local_path, required=True)
    sim.add_argument("--oai", type=local_path, help="optional local prs40 waveform.json for both simulations")
    solve = commands.add_parser("solve", allow_abbrev=False, help="two existing local records, no UHD")
    for role in TX:
        solve.add_argument("--"+role, type=local_path, required=True)
    solve.add_argument("--reference-start", type=int, help="first base index, zero based")
    solve.add_argument("--reference-count", type=int)
    solve.add_argument("--reference-m", type=float)
    cap = commands.add_parser("capture", allow_abbrev=False,
                              help="LIVE single B210 timed TX and RX, requires separate approval")
    cap.add_argument("--trial", required=True)
    cap.add_argument("--serial", required=True)
    cap.add_argument("--cycles", type=int, required=True)
    cap.add_argument("--tx-db", type=float, required=True)
    cap.add_argument("--rx-db", type=float, required=True)
    cap.add_argument("--oai", type=local_path, help="base only, verified prs40 waveform.json")
    cap.add_argument("--arm-live-tx-rx", action="store_true", help="authorize this live endpoint")
    for c in (cap, sim):
        c.add_argument("--role", choices=list(TX), required=True)
    for c in (sim, solve, cap):
        c.add_argument("--out", type=local_path, required=True, help="must be a new directory")
    return p


def capture(a):
    check(a.arm_live_tx_rx, "live not armed, no device opened")
    check((a.role == "base") == bool(a.oai), "--oai required for base only")
    integer(a.cycles, 1, MAX_CYCLES, "cycles")
    number(a.tx_db, 0, 50 if sys.platform == "win32" or a.role == "terminal" else 70, "TX gain")
    number(a.rx_db, 0, 76, "RX gain")
    from records import plan, record
    from radio import capture as radio_capture
    if a.role == "base":
        from oai import load_prs
        pilot, source = load_prs(a.oai)
    else:
        from pilots import waveform
        pilot, source = waveform("srs"), {"kind": "srs104-local"}
    p = plan(a.trial, a.role, uuid4().hex, a.cycles, physical=True, pilot_source=source,
             requested_tx_db=a.tx_db, requested_rx_db=a.rx_db)

    def produce(ready, burst, emit):
        radio_capture(role=a.role, serial=a.serial, tx_db=a.tx_db, rx_db=a.rx_db,
                      cycles=a.cycles, burst=burst, emit=emit, ready=ready, armed=a.arm_live_tx_rx)

    return record(a.out, p, pilot, produce)


def main(args=None):
    a = parser().parse_args(args)
    try:
        if a.command == "simulate":
            from simulator import simulate
            result = simulate(read(a.scenario), a.role, a.out, a.oai)
        elif a.command == "solve":
            from solver import solve
            ref = (a.reference_start, a.reference_count, a.reference_m)
            check(None not in ref or ref == (None, None, None), "need all three reference arguments")
            result = solve(a.base, a.terminal, a.out, None if ref[0] is None else ref)
        else:
            result = capture(a)
        print(compact(result))
        return 0 if result.get("valid", True) else 2
    except (ValueError, TypeError, KeyError, OSError, ImportError, RuntimeError, OverflowError) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
