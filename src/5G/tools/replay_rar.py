#!/usr/bin/env python3
"""Receive a four-step random-access response from a downlink IQ file."""

import argparse
import json
import math
from pathlib import Path
import re
import subprocess
import sys

from prach_occasion import SLOTS_PER_FRAME, SYMBOLS_PER_SLOT, TDD_SLOTS


TB = re.compile(r"^rar_tb: frame=(\d+) slot=(\d+) hex=([0-9a-f]+)$")
RA_WINDOW_SLOTS = {"sl1": 1, "sl2": 2, "sl4": 4, "sl8": 8, "sl10": 10, "sl20": 20}


def parse_rar(data):
    """Decode the BI and each RAPID plus its seven-byte contention-based RAR."""
    entries = []
    bi = None
    pos = 0
    while pos < len(data):
        header = data[pos]
        pos += 1
        if header & 0x40:
            payload = data[pos:pos + 7]
            if len(payload) != 7 or payload[0] & 0x80:
                raise ValueError("truncated RAR payload or invalid reserved bit")
            value = int.from_bytes(payload, "big")
            grant = (value >> 16) & ((1 << 27) - 1)
            entries.append({
                "rapid": header & 0x3f, "timing_advance": (value >> 43) & 0xfff,
                "ul_grant": grant, "temporary_c_rnti": value & 0xffff,
                "frequency_hopping": (grant >> 26) & 1, "frequency_assignment": (grant >> 12) & 0x3fff,
                "time_assignment": (grant >> 8) & 0xf, "mcs": (grant >> 4) & 0xf,
                "tpc_command": (grant >> 1) & 7, "csi_request": grant & 1,
            })
            pos += 7
        else:
            if pos != 1 or header & 0x30:
                raise ValueError("invalid placement or reserved bits in RAR Backoff Indicator")
            bi = header & 0xf
        if not header & 0x80:
            return bi, entries
    raise ValueError("RAR extension flag requires another subPDU")


def _type1_search_space(sib):
    pdcch = sib["pdcch-ConfigCommon"]
    if not pdcch or pdcch[0] != "setup":
        raise ValueError("SIB1 has no PDCCH-ConfigCommon setup for random access")
    common = pdcch[1]
    search_id = common.get("ra-SearchSpace")
    ss = next((s for s in common.get("commonSearchSpaceList", []) if s["searchSpaceId"] == search_id), None)
    if not search_id or ss is None or ss.get("controlResourceSetId") != 0:
        raise ValueError("RAR replay requires an explicit Type1 CSS on CORESET0")
    css = ss.get("searchSpaceType")
    if not css or css[0] != "common" or "dci-Format0-0-AndFormat1-0" not in css[1]:
        raise ValueError("Type1 CSS must configure DCI formats 0_0 and 1_0")
    period, offset = ss["monitoringSlotPeriodicityAndOffset"]
    if not period.startswith("sl"):
        raise ValueError("unsupported Type1 monitoring periodicity")
    period = int(period[2:])
    offset = 0 if period == 1 else offset
    duration = ss.get("duration", 1)
    bitmap, bits = ss["monitoringSymbolsWithinSlot"]
    if (not 0 < bitmap < 1 << SYMBOLS_PER_SLOT or bits != SYMBOLS_PER_SLOT or
            bitmap & (bitmap - 1) or period < 1 or not 0 <= offset < period or
            not 1 <= duration <= period or 1024 * SLOTS_PER_FRAME % period):
        raise ValueError("RAR replay supports a single start symbol and a periodic Type1 CSS")
    symbol = SYMBOLS_PER_SLOT - bitmap.bit_length()
    counts = [int(ss["nrofCandidates"][f"aggregationLevel{al}"][1:]) for al in (1, 2, 4, 8, 16)]
    if any(counts[:2]) or not any(counts[2:]):
        raise ValueError("RAR replay supports aggregation levels 4, 8 and 16")
    return search_id, period, offset, duration, symbol, counts[2:]


def _pdsch_allocations(sib):
    pdsch = sib.get("pdsch-ConfigCommon")
    if not pdsch or pdsch[0] == "release":
        return []
    rows = []
    for tda in pdsch[1].get("pdsch-TimeDomainAllocationList", []):
        sliv = tda["startSymbolAndLength"]
        q, r = divmod(sliv, SYMBOLS_PER_SLOT)
        start, count = (r, q + 1) if q + r < 14 else (13 - r, 15 - q)
        k0 = tda.get("k0", 0)
        mapping = tda["mappingType"]
        if not 0 <= k0 <= 32 or not 0 <= start < 14 or not 0 < count <= 14 - start or mapping not in ("typeA", "typeB"):
            raise ValueError("invalid common PDSCH time-domain allocation")
        rows.append((k0, start, count, int(mapping == "typeA")))
    return rows


def _dl_symbols(sib):
    tdd = sib["tdd-UL-DL-ConfigurationCommon"]
    pattern = tdd["pattern1"]
    period = TDD_SLOTS.get(pattern["dl-UL-TransmissionPeriodicity"])
    dl_slots = pattern["nrofDownlinkSlots"]
    dl_symbols = pattern["nrofDownlinkSymbols"]
    if ("pattern2" in tdd or tdd["referenceSubcarrierSpacing"] != "kHz30" or
            not period or not 0 <= dl_slots <= period or not 0 <= dl_symbols < 14 or
            (dl_slots == period and dl_symbols) or "dl-UL-TransmissionPeriodicity-v1530" in pattern):
        raise ValueError("RAR replay requires the 30 kHz single-pattern TDD profile")
    limits = [14] * dl_slots
    if dl_slots < period:
        limits.extend([dl_symbols] + [0] * (period - dl_slots - 1))
    return limits * (SLOTS_PER_FRAME // period)


def css_context(sib):
    search_id, period, offset, duration, symbol, counts = _type1_search_space(sib)
    coreset = sib["coreset0"]
    mib = sib["mib_payload"]
    offset_to_a = sib["offsetToPointA"]
    if (not (mib & (1 << 16)) or coreset["k_ssb"] % 2 or not 1 <= coreset["symbols"] <= 3
            or offset_to_a is None or offset_to_a % 2):
        raise ValueError("Type1 replay requires an integer 30 kHz CORESET0 CRB reference")
    crb = offset_to_a // 2 - coreset["rb_offset"]
    if not 0 <= crb < 275:
        raise ValueError("CORESET0 CRB implied by SIB1 is out of range")
    dl_limits = _dl_symbols(sib)
    timing = sib["frame_timing"]
    fs = timing["sample_rate_hz"]
    nfft = int(fs) // 30000
    short_symbol = nfft + 9 * nfft // 128
    slot_samples = 14 * short_symbol + nfft // 64

    def monitor(index):
        frame, slot = divmod(index, SLOTS_PER_FRAME)
        sfn = (timing["sfn"] + frame) % 1024
        if (symbol + coreset["symbols"] <= dl_limits[slot] and
                (sfn * SLOTS_PER_FRAME + slot - offset) % period < duration):
            return sfn, slot, symbol, timing["file_sample"] + index * slot_samples
        return None

    def pack(rnti, ssb, start, end, monitors):
        tdas = _pdsch_allocations(sib)
        header = (sib["pci"], timing["sfn"], timing["file_sample"], fs, sib["ssb_cfo_hz"],
                  timing["ssb_freq_offset_hz"], ssb, mib >> 7 & 15, mib >> 3 & 15,
                  coreset["k_ssb"], mib >> 11 & 1, rnti, crb, start, end,
                  *counts, len(tdas), len(monitors))
        return "\n".join(" ".join(map(str, row)) for row in (header, dl_limits, *tdas, *monitors)) + "\n"

    symbol_offset = symbol * short_symbol + (nfft // 64 if symbol else 0)
    return search_id, period, symbol, symbol_offset, monitor, pack


def build_plan(sib, msg1):
    ro = sib["prach_ro"]
    if (ro["band"], ro["prach_configuration_index"], ro["prach_scs_khz"]) != ("n78", 98, 30):
        raise ValueError("RAR replay requires the n78 index 98 RO profile")
    msg1_ro = msg1["ro"]
    rapid = msg1["preamble_index"]
    matches = [row for row in ro["occasions"]
               if all(row[key] == msg1_ro[key] for key in
                      ("sfn", "slot", "start_symbol", "ssb_index", "frequency_index", "start_crb"))]
    if len(matches) != 1:
        raise ValueError("Msg1 must refer to exactly one RO in the SIB1 plan")
    occasion = matches[0]
    if not occasion["cb_preamble_first"] <= rapid <= occasion["cb_preamble_last"]:
        raise ValueError("Msg1 preamble is outside the selected RO's contention-based range")
    slot = occasion["slot"]
    start_symbol = occasion["start_symbol"]
    # 38.321 §5.1.3: normal uplink, 30 kHz short PRACH.
    rnti = 1 + start_symbol + 14 * slot + 14 * 80 * occasion["frequency_index"]

    generic = sib["rach-ConfigCommon"]["rach-ConfigGeneric"]
    window_slots = RA_WINDOW_SLOTS.get(generic["ra-ResponseWindow"])
    if not window_slots or "ra-ResponseWindow-v1610" in generic or "ra-ResponseWindow-v1700" in generic:
        raise ValueError("RAR replay requires a regular licensed FR1 response window up to 10 ms")
    timing = sib.get("frame_timing")
    if not timing or timing.get("ssb_freq_offset_hz") is None or timing.get("sample_rate_hz") is None:
        raise ValueError("regenerate the SIB1 JSON from a replay log containing frame timing, sample rate and SSB offset")
    fs = timing["sample_rate_hz"]
    if not math.isfinite(fs) or not 7680000 <= fs <= 122880000 or fs % (30000 * 128) or fs != msg1["sample_rate_hz"]:
        raise ValueError("downlink and Msg1 rate must share the replay sample coordinate system")
    nfft = int(fs) // 30000
    cp_extra = nfft // 64
    short_symbol = nfft + 9 * nfft // 128
    slot_samples = 14 * short_symbol + cp_extra
    anchor = timing["file_sample"]
    anchor_sfn = timing["sfn"]
    start_delta = (ro["start_sfn"] - anchor_sfn + 512) % 1024 - 512
    prach_slot = (start_delta + occasion["frame_offset"]) * SLOTS_PER_FRAME + slot
    prach_symbol = prach_slot * 14 + start_symbol
    prach_end_symbol = prach_symbol + occasion["duration_symbols"]
    expected_start = anchor + prach_slot * slot_samples + start_symbol * short_symbol + (cp_extra if start_symbol else 0)
    if (expected_start != msg1["nominal_start_sample"] or
            (anchor_sfn + prach_slot // SLOTS_PER_FRAME) % 1024 != occasion["sfn"]):
        raise ValueError("Msg1 sample timing does not match the replay anchor and selected RO")

    search_id, period, symbol, symbol_offset, css_monitor, pack = css_context(sib)
    first_slot = prach_end_symbol // 14

    def monitor(sl):
        return css_monitor(sl) if sl * 14 + symbol >= prach_end_symbol else None

    cycle = math.lcm(period, SLOTS_PER_FRAME)
    first = next((sl for sl in range(first_slot, first_slot + cycle + 1)
                  if monitor(sl)), None)
    if first is None:
        raise ValueError("no Type1 PDCCH monitoring occasion matches the broadcast TDD pattern")
    monitors = [op for sl in range(first, first + window_slots) if (op := monitor(sl))]
    start_sample = anchor + first * slot_samples + symbol_offset
    end_sample = start_sample + window_slots * slot_samples
    if start_sample < 0 or monitors[0][3] < 0:
        raise ValueError("RAR monitoring window begins before sample zero")
    plan = pack(rnti, msg1_ro["ssb_index"], start_sample, end_sample, monitors)
    return plan, {"ra_rnti": rnti, "expected_rapid": rapid, "ra_search_space": search_id,
                  "window_start_sfn": monitors[0][0], "window_start_slot": monitors[0][1],
                  "window_start_sample": start_sample, "window_end_sample": end_sample,
                  "monitoring_occasions": len(monitors)}


def interpret_scan(log, report):
    rapids = []
    malformed = 0
    tb_count = dci_count = 0
    for line in log.splitlines():
        if line.startswith("rar_dci:"):
            dci_count += 1
        if match := TB.fullmatch(line):
            tb_count += 1
            try:
                bi, entries = parse_rar(bytes.fromhex(match[3]))
            except ValueError:
                malformed += 1
                continue
            for entry in entries:
                rapids.append(entry["rapid"])
                if entry["rapid"] == report["expected_rapid"]:
                    return {**report, "status": "matched", "rar_sfn": int(match[1]), "rar_slot": int(match[2]),
                            "backoff_indicator": bi, "rar": entry}
    if "rar_scan: complete=1" in log.splitlines():
        status = "timeout"
    elif "rar_scan: complete=0" in log.splitlines():
        status = "need_iq"
    else:
        raise ValueError("RAR PHY produced no completion record")
    reason = ("rapid_mismatch" if rapids else "no_rapid_in_rar" if tb_count > malformed else
              "invalid_mac_pdu" if malformed else
              "no_crc_passing_rar" if dci_count else "no_ra_rnti_dci")
    return {**report, "status": status, "reason": reason, "received_rapids": rapids,
            "crc_passing_dci": dci_count, "crc_passing_transport_blocks": tb_count}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sib1_json", type=Path)
    parser.add_argument("msg1_json", type=Path, help="output of msg1_iq.py generate")
    parser.add_argument("iq", type=Path, help="downlink C16 on the same file sample axis as SIB1 replay")
    parser.add_argument("--phy", type=Path, required=True, help="built replay_rar_iq executable")
    args = parser.parse_args(argv)
    try:
        sib = json.loads(args.sib1_json.read_text(encoding="utf-8"))
        msg1 = json.loads(args.msg1_json.read_text(encoding="utf-8"))
        plan, report = build_plan(sib, msg1)
        phy = subprocess.run([str(args.phy.resolve()), str(args.iq)], input=plan, text=True,
                             capture_output=True, check=True)
        result = interpret_scan(phy.stdout, report)
    except subprocess.CalledProcessError as exc:
        print(f"RAR replay: {exc.stderr.strip() or exc.stdout.strip() or exc}", file=sys.stderr)
        return 1
    except (KeyError, TypeError, ValueError, OSError) as exc:
        print(f"RAR replay: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return {"matched": 0, "timeout": 2, "need_iq": 3}[result["status"]]


if __name__ == "__main__":
    sys.exit(main())
