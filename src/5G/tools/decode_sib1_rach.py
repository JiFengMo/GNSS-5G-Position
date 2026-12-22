#!/usr/bin/env python3
"""Decode a BCCH-DL-SCH SIB1 transport block and report initial UL RACH configuration."""

import argparse
import json
from pathlib import Path
import re
import sys

from prach_occasion import SLOTS_PER_FRAME, plan_prach


TB_LOG = re.compile(
    r"^sib1_tb: crc=ok pci=(\d+) frame=(\d+) slot=(\d+)"
    r" iterations=\d+ bytes=(\d+) hex=([0-9a-fA-F]+)$"
)
REPLAY_PBCH = re.compile(r"^replay: PBCH OK pci=(\d+) ssb=(\d+) .* sfn=(\d+) mib_payload=0x([0-9a-fA-F]+)")
REPLAY_SSB = re.compile(r"^replay_ssb: status=ok file_sample=\d+ cfo_hz=(\S+) half_frame=([01])$")
REPLAY_TIMING = re.compile(
    r"^replay_type0: status=ok .* k_ssb=(\d+) frame_start_file_sample=(-?\d+)(?: fs_hz=(\S+))?"
    r"(?: ssb_freq_offset_hz=(\S+))?(?: coreset_rb_offset=(\d+) coreset_symbols=(\d+))?$")


def load_log(path):
    last = None
    ssb = {}
    anchor_pci = None
    with path.open(encoding="utf-8", errors="replace") as log:
        for line in log:
            line = line.strip()
            if match := REPLAY_PBCH.match(line):
                pci, index, sfn = map(int, match.groups()[:3])
                ssb[pci] = {"ssb_index": index, "ssb_sfn": sfn, "mib_payload": int(match[4], 16)}
                anchor_pci = pci
            elif (match := REPLAY_SSB.fullmatch(line)) and anchor_pci is not None:
                ssb[anchor_pci].update(ssb_cfo_hz=float(match[1]), ssb_half_frame=int(match[2]))
            elif (match := REPLAY_TIMING.fullmatch(line)) and anchor_pci is not None:
                k_ssb, sample, fs, freq_offset, rb_offset, symbols = match.groups()
                ssb[anchor_pci]["frame_timing"] = {
                    "sfn": ssb[anchor_pci]["ssb_sfn"], "file_sample": int(sample),
                    "sample_rate_hz": float(fs) if fs is not None else None,
                    "ssb_freq_offset_hz": float(freq_offset) if freq_offset is not None else None,
                }
                if rb_offset is not None:
                    ssb[anchor_pci]["coreset0"] = {
                        "k_ssb": int(k_ssb), "rb_offset": int(rb_offset), "symbols": int(symbols),
                    }
            elif match := TB_LOG.fullmatch(line):
                pci, frame, slot, size, payload = match.groups()
                data = bytes.fromhex(payload)
                if len(data) == int(size):
                    pci = int(pci)
                    last = (data, {"pci": pci, "frame": int(frame), "slot": int(slot), **ssb.get(pci, {})})
    if last is None:
        raise ValueError("no complete CRC-passing sib1_tb record in log")
    return last


def decode_sib1_rach(data):
    from pycrate_asn1dir.RRCNR import NR_RRC_Definitions
    from pycrate_asn1rt.err import ASN1Err
    from pycrate_core.charpy import Charpy, CharpyErr

    if not data or len(data) > 478:
        raise ValueError("expected a SIB1 transport block of 1 to 478 bytes")
    buf = Charpy(data)
    message = NR_RRC_Definitions.BCCH_DL_SCH_Message
    try:
        message.from_uper(buf)
        outer, choice = message.get_val()["message"]
    except (ASN1Err, CharpyErr, AssertionError, ValueError, TypeError) as exc:
        raise ValueError(f"invalid BCCH-DL-SCH UPER: {exc}") from exc
    if outer != "c1" or choice[0] != "systemInformationBlockType1":
        raise ValueError("BCCH-DL-SCH message does not carry SIB1")
    inner, sib1 = choice

    common = sib1.get("servingCellConfigCommon", {})
    dl_common = common.get("downlinkConfigCommon", {})
    dl = dl_common.get("frequencyInfoDL", {})
    dl_bwp = dl_common.get("initialDownlinkBWP", {})
    ul = common.get("uplinkConfigCommon", {})
    bwp = ul.get("initialUplinkBWP", {})
    setup = bwp.get("rach-ConfigCommon")
    result = {
        "rrc_message": inner,
        "rrc_bytes": len(data) - buf.len_bit() // 8,
        "ssb-PositionsInBurst": common.get("ssb-PositionsInBurst"),
        "downlinkFrequencyBands": [band["freqBandIndicatorNR"] for band in dl.get("frequencyBandList", [])
                                   if "freqBandIndicatorNR" in band],
        "offsetToPointA": dl.get("offsetToPointA"),
        "ssb-PeriodicityServingCell": common.get("ssb-PeriodicityServingCell"),
        "pdcch-ConfigCommon": dl_bwp.get("pdcch-ConfigCommon"),
        "pdsch-ConfigCommon": dl_bwp.get("pdsch-ConfigCommon"),
        "initialUplinkBWP": bwp.get("genericParameters"),
        "pusch-ConfigCommon": bwp.get("pusch-ConfigCommon"),
        "pucch-ConfigCommon": bwp.get("pucch-ConfigCommon"),
        "useInterlacePUCCH-PUSCH-r16": bwp.get("useInterlacePUCCH-PUSCH-r16"),
        "n-TimingAdvanceOffset": common.get("n-TimingAdvanceOffset"),
        "frequencyShift7p5khz": ul.get("frequencyInfoUL", {}).get("frequencyShift7p5khz"),
        "frequencyInfoUL": ul.get("frequencyInfoUL"),
        "tdd-UL-DL-ConfigurationCommon": common.get("tdd-UL-DL-ConfigurationCommon"),
        "rach-ConfigCommon": setup[1] if setup and setup[0] == "setup" else None,
    }
    return result


def ro_start(args, source_info):
    ssb_index = args.ssb_index if args.ssb_index is not None else source_info.get("ssb_index")
    if ssb_index is None:
        raise ValueError("RO needs a replay PBCH record or an explicit --ssb-index")
    if args.start_sfn is not None:
        return ssb_index, args.start_sfn, args.start_slot if args.start_slot is not None else 0
    if "frame" not in source_info:
        raise ValueError("RO without a replay log requires --start-sfn")
    sfn = source_info["frame"]
    if args.start_slot is not None:
        return ssb_index, sfn, args.start_slot
    next_frame, slot = divmod(source_info["slot"] + 1, SLOTS_PER_FRAME)
    return ssb_index, (sfn + next_frame) % 1024, slot


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--hex", help="transport block bytes in air order, CRC removed")
    source.add_argument("--tb", type=Path, help="binary transport block, CRC removed")
    source.add_argument("--log", type=Path, help="read the last CRC-passing sib1_tb record")
    parser.add_argument("--ro", action="store_true", help="list n78 Msg1 PRACH occasions for the selected SSB")
    parser.add_argument("--ssb-index", type=int, help="SSB index for --ro, defaults to the PBCH in the replay log")
    parser.add_argument("--start-sfn", type=int, help="first SFN to search for --ro")
    parser.add_argument("--start-slot", type=int, help="first 30 kHz slot to search for --ro")
    parser.add_argument("--frames", type=int, help="frames to search for --ro, defaults to one association period")
    args = parser.parse_args(argv)
    if not args.ro and any(value is not None for value in
                           (args.ssb_index, args.start_sfn, args.start_slot, args.frames)):
        parser.error("--ssb-index, --start-sfn, --start-slot and --frames require --ro")
    try:
        source_info = {}
        if args.log:
            data, source_info = load_log(args.log)
        elif args.tb:
            with args.tb.open("rb") as tb:
                data = tb.read(479)
        else:
            data = bytes.fromhex(args.hex)
        result = decode_sib1_rach(data)
        if args.ro:
            result["prach_ro"] = plan_prach(result, *ro_start(args, source_info), frames=args.frames)
    except ImportError:
        print("SIB1 ASN.1 decoder requires pycrate==0.7.11", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"SIB1 decode failed: {exc}", file=sys.stderr)
        return 1

    print(json.dumps({**source_info, **result}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
