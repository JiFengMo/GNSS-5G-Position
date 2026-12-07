#!/usr/bin/env python3
"""Replay TC-RNTI PDCCH and Msg4 PDSCH, then check the contention identity."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import re
import subprocess
import sys

from msg3_iq import build_grant, demux_ul_ccch, symbol_offset
from replay_rar import css_context


CONTENTION_TIMERS = {f"sf{value}": value for value in range(8, 65, 8)}
TC_TB = re.compile(r"msg4_tb: frame=(\d+) slot=(\d+) end_sample=(\d+) hex=([0-9a-f]+)")
CR_IDENTITY = 62


def contention_identity(data):
    """Parse the supported DL-SCH subPDUs and return its one identity CE."""
    identity = None
    cursor = 0
    while cursor < len(data):
        header = data[cursor]
        cursor += 1
        lcid = header & 63
        if header & 0x80:
            raise ValueError("invalid DL-SCH reserved bit")
        if lcid == 63 and header == 63:
            break
        if lcid == CR_IDENTITY and header == CR_IDENTITY:
            if identity is not None or cursor + 6 > len(data):
                raise ValueError("duplicate or truncated contention identity")
            identity = data[cursor:cursor + 6]
            cursor += 6
        elif lcid == 61 and header == 61:
            cursor += 1  # Fixed timing advance command CE.
        elif 0 <= lcid <= 32:
            width = 2 if header & 0x40 else 1
            if cursor + width > len(data):
                raise ValueError("truncated DL-SCH length")
            length = int.from_bytes(data[cursor:cursor + width], "big")
            if not length:
                raise ValueError("empty DL-SCH SDU")
            cursor += width + length
        else:
            raise ValueError("unsupported DL-SCH subPDU")
        if cursor > len(data):
            raise ValueError("truncated DL-SCH subPDU")
    return identity


def build_plan(sib, rar, msg3, point_a_bin):
    grant = build_grant(sib, rar, point_a_bin)
    # Recompute timing from SIB1 and RAR. The metadata supplies the UE's local UL-CCCH.
    expected = asdict(grant)
    expected["dmrs_symbols"] = list(expected["dmrs_symbols"])
    if msg3["status"] != "generated" or msg3["grant"] != expected:
        raise ValueError("Msg3 metadata does not match the SIB1 and RAR grant")
    tb = bytes.fromhex(msg3["tb_hex"])
    if len(tb) * 8 != grant.tbs_bits:
        raise ValueError("Msg3 metadata has the wrong TBS")
    identity = demux_ul_ccch(tb).hex()
    if msg3["ccch_hex"] != identity:
        raise ValueError("Msg3 metadata CCCH does not match its MAC PDU")
    timer = CONTENTION_TIMERS.get(sib["rach-ConfigCommon"]["ra-ContentionResolutionTimer"])
    if not timer:
        raise ValueError("unsupported random-access contention timer")
    start = grant.tx_end_sample
    end = start + timer * grant.sample_rate_hz // 1000
    search_id, _, _, css_offset, monitor, pack = css_context(sib)
    anchor = sib["frame_timing"]["file_sample"]
    slot_length = symbol_offset(grant.nfft, 14)
    first = (start - anchor) // slot_length
    last = (end - anchor - 1) // slot_length
    monitors = [op for index in range(first, last + 1)
                if (op := monitor(index)) and start <= op[3] + css_offset < end]
    plan = pack(grant.temporary_c_rnti, sib["ssb_index"], start, end, monitors)
    return plan, {"temporary_c_rnti": grant.temporary_c_rnti, "expected_identity_hex": identity,
                  "window_start_sample": start, "window_end_sample": end,
                  "timer_subframes": timer, "ra_search_space": search_id,
                  "monitoring_occasions": len(monitors)}


def interpret_scan(log, report):
    lines = log.splitlines()
    blocks = (match for line in lines if (match := TC_TB.fullmatch(line)))
    first = min(blocks, key=lambda match: int(match[3]), default=None)
    if first:
        result = {**report, "msg4_sfn": int(first[1]), "msg4_slot": int(first[2]),
                  "msg4_end_sample": int(first[3]), "tb_hex": first[4]}
        try:
            identity = contention_identity(bytes.fromhex(first[4]))
        except ValueError as exc:
            return {**result, "status": "invalid_mac", "reason": str(exc)}
        if identity is None:
            return {**result, "status": "identity_missing"}
        result["received_identity_hex"] = identity.hex()
        if identity.hex() != report["expected_identity_hex"]:
            return {**result, "status": "identity_mismatch"}
        return {**result, "status": "resolved", "c_rnti": report["temporary_c_rnti"]}
    complete = "msg4_scan: complete=1" in lines
    if not complete and "msg4_scan: complete=0" not in lines:
        raise ValueError("Msg4 PHY produced no completion record")
    dci_count = sum(line.startswith("msg4_dci:") for line in lines)
    return {**report, "status": "timeout" if complete else "need_iq",
            "reason": "no_crc_passing_msg4" if dci_count else "no_tc_rnti_dci",
            "crc_passing_dci": dci_count}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sib1", type=Path)
    parser.add_argument("rar", type=Path)
    parser.add_argument("msg3", type=Path)
    parser.add_argument("iq", type=Path)
    parser.add_argument("--point-a-bin", type=int, required=True)
    parser.add_argument("--phy", type=Path, required=True, help="built replay_rar_iq executable")
    args = parser.parse_args()
    try:
        sib, rar, msg3 = (json.loads(p.read_text(encoding="utf-8")) for p in (args.sib1, args.rar, args.msg3))
        plan, report = build_plan(sib, rar, msg3, args.point_a_bin)
        phy = subprocess.run([str(args.phy.resolve()), str(args.iq), "--msg4"], input=plan,
                             text=True, capture_output=True, check=False)
        if phy.returncode:
            raise ValueError(phy.stderr.strip() or "Msg4 PHY failed")
        result = interpret_scan(phy.stdout, report)
    except (KeyError, IndexError, TypeError, ValueError, OSError) as exc:
        print(f"Msg4: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "resolved" else 3 if result["status"] == "need_iq" else 2


if __name__ == "__main__":
    sys.exit(main())
