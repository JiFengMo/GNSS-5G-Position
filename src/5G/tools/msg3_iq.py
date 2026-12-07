#!/usr/bin/env python3
"""Generate or receive an offline Msg3 PUSCH using a CRC-verified RAR grant."""

import argparse
from dataclasses import asdict, dataclass
import json
import math
from pathlib import Path
import subprocess
import sys

import numpy as np
from py3gpp import nrDLSCHInfo, nrPRBS, nrTBS

from msg1_iq import C16_BYTES, SCS_HZ, write_burst
from nr_small_tb import QPSK_RATES, encode_tb
from prach_occasion import SLOTS_PER_FRAME, SYMBOLS_PER_SLOT, TDD_SLOTS, initial_bwp


# TS 38.214 Tables 6.1.2.1.1-2/4/5, normal CP and mu=1.
DEFAULT_TDA = ((1, "typeA", 0, 14), (1, "typeA", 0, 12), (1, "typeA", 0, 10),
               (1, "typeB", 2, 10), (1, "typeB", 4, 10), (1, "typeB", 4, 8), (1, "typeB", 4, 6),
               (2, "typeA", 0, 14), (2, "typeA", 0, 12), (2, "typeA", 0, 10),
               (3, "typeA", 0, 14), (3, "typeA", 0, 12), (3, "typeA", 0, 10), (1, "typeB", 8, 6),
               (4, "typeA", 0, 14), (4, "typeA", 0, 10))
MSG3_DELTA = 3
TA_OFFSETS = {None: 25600, "n0": 0, "n25600": 25600, "n39936": 39936}
UL_CCCH_48 = 52
PADDING = 63


@dataclass(frozen=True)
class Msg3Grant:
    pci: int
    sfn: int
    slot: int
    slot_from_anchor: int
    start_symbol: int
    symbols: int
    dmrs_symbols: tuple
    mapping_type: str
    rb_start: int
    start_crb: int
    rb_count: int
    first_bin: int
    mcs: int
    tbs_bits: int
    coded_bits: int
    temporary_c_rnti: int
    k2: int
    delta: int
    timing_advance: int
    ta_offset_tc: int
    advance_samples: int
    nominal_start_sample: int
    tx_start_sample: int
    tx_end_sample: int
    sample_rate_hz: int

    @property
    def nfft(self):
        return self.sample_rate_hz // SCS_HZ


def symbol_offset(nfft, symbol):
    return symbol * (nfft + 9 * nfft // 128) + (nfft // 64 if symbol else 0)


def time_allocation(sib, index):
    pusch = sib.get("pusch-ConfigCommon")
    rows = pusch[1].get("pusch-TimeDomainAllocationList", []) if pusch and pusch[0] == "setup" else []
    if not rows:
        return DEFAULT_TDA[index]
    if index >= len(rows):
        raise ValueError("RAR time assignment is outside the common PUSCH table")
    row = rows[index]
    q, r = divmod(row["startSymbolAndLength"], SYMBOLS_PER_SLOT)
    start, count = (r, q + 1) if q + r < 14 else (13 - r, 15 - q)
    k2, mapping = row.get("k2", 1), row["mappingType"]
    if not 0 <= k2 <= 32 or not 0 <= start < 14 or not 0 < count <= 14 - start or mapping not in ("typeA", "typeB"):
        raise ValueError("invalid common PUSCH allocation")
    return k2, mapping, start, count


def frequency_allocation(rar_field, size):
    states = size * (size + 1) // 2
    width = states.bit_length() - 1  # TS 38.213 §8.3 for BWP <= 180 PRBs.
    riv = rar_field & ((1 << width) - 1)
    q, r = divmod(riv, size)
    return (r, q + 1) if q + r < size else (size - 1 - r, size + 1 - q)


def dmrs_positions(sib, mapping, start, count):
    # TS 38.211 Table 6.4.1.1.3-3, type 1, single-symbol, pos2, no hopping.
    if mapping == "typeA":
        first = 2 + (sib["mib_payload"] >> 11 & 1)
        end = start + count
        if end < 4 or not start <= first < end or (first == 3 and end == 4):
            raise ValueError("Msg3 allocation does not contain a valid type-A DMRS")
        return (first,) if end < 8 else (first, 7) if end < 10 else (
            (first, 6, 9) if end < 13 else (first, 7, 11))
    extra = {5: (4,), 6: (4,), 7: (4,), 8: (3, 6), 9: (3, 6),
             10: (4, 8), 11: (4, 8), 12: (5, 10), 13: (5, 10), 14: (5, 10)}
    return (start, *(start + symbol for symbol in extra.get(count, ())))


def build_grant(sib, response, point_a_bin):
    if response["status"] != "matched" or sib["prach_ro"]["band"] != "n78":
        raise ValueError("Msg3 requires a matching contention-based RAR on n78")
    rar = response["rar"]
    if response["expected_rapid"] != rar["rapid"] or not 1 <= rar["temporary_c_rnti"] <= 0xffef:
        raise ValueError("RAR has an invalid RAPID or temporary C-RNTI")
    rach = sib["rach-ConfigCommon"]
    if (rach.get("msg3-transformPrecoder") == "enabled" or rar["frequency_hopping"] or rar["csi_request"]
            or sib.get("frequencyShift7p5khz") is not None):
        raise ValueError("Msg3 requires CP-OFDM without hopping, 7.5 kHz shift or CSI")
    bwp_crb, bwp_size = initial_bwp(sib["initialUplinkBWP"], sib["frequencyInfoUL"])
    if not 1 <= bwp_size <= 180:
        raise ValueError("Msg3 supports up to 180 RBs in the initial UL BWP")
    grant_bits = rar["ul_grant"]
    if (not 0 <= grant_bits < 1 << 27 or grant_bits >> 26 or grant_bits & 1 or
            not 0 <= rar["timing_advance"] <= 3846):
        raise ValueError("unsupported RAR grant bits or reserved timing advance")
    rb_start, rb_count = frequency_allocation((grant_bits >> 12) & 0x3fff, bwp_size)
    k2, mapping, start, count = time_allocation(sib, (grant_bits >> 8) & 15)
    mcs = (grant_bits >> 4) & 15
    if mcs >= len(QPSK_RATES) or count < 3:
        raise ValueError("Msg3 requires QPSK and at least three allocated symbols")

    timing = sib["frame_timing"]
    fs = timing["sample_rate_hz"]
    if not 7680000 <= fs <= 122880000 or fs % (SCS_HZ * 128):
        raise ValueError("Msg3 requires a supported integral 30 kHz OFDM sample rate")
    nfft = int(fs) // SCS_HZ
    slot_length = symbol_offset(nfft, 14)
    rar_sfn, rar_slot = response["rar_sfn"], response["rar_slot"]
    if not 0 <= rar_sfn < 1024 or not 0 <= rar_slot < 20:
        raise ValueError("invalid RAR frame/slot")
    rar_index = (rar_sfn - timing["sfn"]) % 1024 * SLOTS_PER_FRAME + rar_slot
    rar_sample = timing["file_sample"] + rar_index * slot_length
    if rar_sample + slot_length <= response["window_start_sample"] or rar_sample >= response["window_end_sample"]:
        raise ValueError("RAR slot is outside the recorded response window")
    index = rar_index + k2 + MSG3_DELTA
    frame, slot = divmod(index, SLOTS_PER_FRAME)
    tdd = sib["tdd-UL-DL-ConfigurationCommon"]
    pattern = tdd["pattern1"]
    period = TDD_SLOTS.get(pattern["dl-UL-TransmissionPeriodicity"])
    if not period or tdd["referenceSubcarrierSpacing"] != "kHz30" or "pattern2" in tdd:
        raise ValueError("Msg3 requires a single 30 kHz TDD pattern")
    ul_start = 14 * (period - pattern["nrofUplinkSlots"]) - pattern["nrofUplinkSymbols"]
    if 14 * (slot % period) + start < ul_start:
        raise ValueError("RAR schedules Msg3 outside the configured UL symbols")
    crb = bwp_crb + rb_start
    first_bin = point_a_bin + 12 * crb
    if first_bin < -nfft // 2 or first_bin + 12 * rb_count > nfft // 2:
        raise ValueError("Msg3 allocation is outside the IQ band")
    dmrs = dmrs_positions(sib, mapping, start, count)
    # Two CDM groups without data. The initial Msg3 has no UCI or xOverhead.
    data_re = 12 * (count - len(dmrs))
    rate = QPSK_RATES[mcs] / 1024
    tbs = int(nrTBS("QPSK", 1, rb_count, data_re, rate))
    if not 56 <= tbs <= 3824 or nrDLSCHInfo(tbs, rate)["BGN"] != 2:
        raise ValueError("Msg3 requires a BG2 TBS of 56 to 3824 bits")
    offset = TA_OFFSETS.get(sib.get("n-TimingAdvanceOffset"))
    if offset is None:
        raise ValueError("invalid n-TimingAdvanceOffset")
    advance = (rar["timing_advance"] * 512 + offset) * nfft // 65536
    base = timing["file_sample"] + index * slot_length
    nominal = base + symbol_offset(nfft, start)
    tx = nominal - advance
    if tx < 0:
        raise ValueError("Msg3 begins before file sample zero")
    return Msg3Grant(sib["pci"], (timing["sfn"] + frame) % 1024, slot, index, start, count, dmrs,
                     mapping, rb_start, crb, rb_count, first_bin, mcs, tbs, 2 * data_re * rb_count,
                     rar["temporary_c_rnti"], k2, MSG3_DELTA, rar["timing_advance"], offset, advance,
                     nominal, tx, base + symbol_offset(nfft, start + count) - advance, int(fs))


def mac_pdu(ccch, count):
    if len(ccch) != 6 or count < 7:
        raise ValueError("Msg3 needs a 48-bit UL-CCCH SDU and TBS of at least 7 bytes")
    head = bytes([UL_CCCH_48]) + ccch
    return head if len(head) == count else (head + bytes([PADDING])).ljust(count, b"\0")


def demux_ul_ccch(data):
    if len(data) < 7 or data[0] != UL_CCCH_48 or (len(data) > 7 and data[7] != PADDING):
        raise ValueError("expected a 48-bit UL-CCCH subPDU followed by optional padding")
    return data[1:7]


def qpsk(bits):
    signs = 1.0 - 2.0 * bits
    return (signs[::2] + 1j * signs[1::2]) / np.sqrt(2)


def dmrs_reference(grant, symbol):
    seed = ((1 << 17) * (14 * grant.slot + symbol + 1) * (2 * grant.pci + 1) + 2 * grant.pci) & 0x7fffffff
    skip = 12 * grant.start_crb
    return np.sqrt(2) * qpsk(nrPRBS(seed, skip + 12 * grant.rb_count)[skip:])


def data_scrambling(grant):
    return nrPRBS((grant.temporary_c_rnti << 15) + grant.pci, grant.coded_bits)


def generate(grant, ccch, path):
    tb = mac_pdu(ccch, grant.tbs_bits // 8)
    encoded = encode_tb(tb, QPSK_RATES[grant.mcs] / 1024, grant.coded_bits)
    data = iter(qpsk(encoded ^ data_scrambling(grant)).reshape(-1, 12 * grant.rb_count))
    bins = (grant.first_bin + np.arange(12 * grant.rb_count)) % grant.nfft
    waveform = []
    for sym in range(grant.start_symbol, grant.start_symbol + grant.symbols):
        spectrum = np.zeros(grant.nfft, dtype=complex)
        if sym in grant.dmrs_symbols:
            spectrum[bins[::2]] = dmrs_reference(grant, sym)
        else:
            spectrum[bins] = next(data)
        useful = np.fft.ifft(spectrum)
        cp = symbol_offset(grant.nfft, sym + 1) - symbol_offset(grant.nfft, sym) - grant.nfft
        waveform.append(np.r_[useful[-cp:], useful])
    write_burst(path, np.concatenate(waveform), grant.tx_start_sample)
    return {"status": "generated", "ccch_hex": ccch.hex(), "tb_hex": tb.hex()}


def receive(grant, path, decoder, iq_delay=0, cfo=0.0):
    begin = grant.tx_start_sample + iq_delay
    length = grant.tx_end_sample - grant.tx_start_sample
    if begin < 0 or not math.isfinite(cfo) or abs(cfo) >= SCS_HZ / 2:
        raise ValueError("invalid Msg3 replay timing or frequency correction")
    with path.open("rb") as iq:
        if path.stat().st_size % C16_BYTES:
            raise ValueError("Msg3 input is not a complete C16 sample stream")
        iq.seek(begin * C16_BYTES)
        raw = iq.read(length * C16_BYTES)
    if len(raw) != length * C16_BYTES:
        return {"status": "need_iq"}
    words = np.frombuffer(raw, dtype="<i2").reshape(-1, 2)
    samples = (words[:, 0] + 1j * words[:, 1]) * np.exp(
        -2j * np.pi * cfo * np.arange(length) / grant.sample_rate_hz)
    bins = (grant.first_bin + np.arange(12 * grant.rb_count)) % grant.nfft
    grid = {}
    base = symbol_offset(grant.nfft, grant.start_symbol)
    for sym in range(grant.start_symbol, grant.start_symbol + grant.symbols):
        end = symbol_offset(grant.nfft, sym + 1) - base
        grid[sym] = np.fft.fft(samples[end - grant.nfft:end])[bins]
    estimates = []
    for sym in grant.dmrs_symbols:
        pilots = grid[sym][::2].reshape(-1, 6) / dmrs_reference(grant, sym).reshape(-1, 6)
        estimates.append(pilots)
    pilots = np.array(estimates)
    h = pilots.mean(axis=2)
    total = float(np.mean(np.abs(pilots) ** 2))
    coherence = float(np.mean(np.abs(h) ** 2) / total) if total else 0.0
    metrics = {"dmrs_coherence": coherence, "iq_start_sample": begin}
    if coherence < 0.5:
        return {"status": "no_dmrs", **metrics}
    soft = []
    for sym, row in grid.items():
        if sym in grant.dmrs_symbols:
            continue
        channel = np.array([np.interp(sym, grant.dmrs_symbols, values.real)
                            + 1j * np.interp(sym, grant.dmrs_symbols, values.imag) for values in h.T])
        equalized = row * np.repeat(channel.conj(), 12) / total
        soft.extend(np.column_stack((equalized.real, equalized.imag)).ravel())
    llr = 8 * np.asarray(soft) * (1 - 2 * data_scrambling(grant).astype(np.int16))
    text = f"{grant.tbs_bits} {len(llr)}\n" + " ".join(f"{v:.7g}" for v in llr)
    decoded = subprocess.run([str(decoder.resolve())], input=text, capture_output=True, text=True, check=False)
    if decoded.returncode == 2:
        return {"status": "crc_fail", **metrics}
    if decoded.returncode:
        raise ValueError(decoded.stderr.strip() or "UL-SCH decoder failed")
    tb = bytes.fromhex(decoded.stdout.strip())
    if len(tb) * 8 != grant.tbs_bits:
        raise ValueError("UL-SCH decoder returned an unexpected TBS")
    try:
        ccch = demux_ul_ccch(tb)
    except ValueError:
        return {"status": "invalid_mac", "tb_hex": tb.hex(), **metrics}
    return {"status": "decoded", "tb_hex": tb.hex(), "ccch_hex": ccch.hex(), **metrics}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("sib1", type=Path)
    common.add_argument("rar", type=Path)
    common.add_argument("iq", type=Path)
    common.add_argument("--point-a-bin", type=int, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    tx = commands.add_parser("generate", parents=[common])
    tx.add_argument("--ccch-hex", required=True)
    rx = commands.add_parser("receive", parents=[common])
    rx.add_argument("--decoder", type=Path, required=True)
    rx.add_argument("--iq-delay-samples", type=int, default=0)
    rx.add_argument("--cfo-hz", type=float, default=0.0)
    args = parser.parse_args()
    try:
        sib, rar = (json.loads(p.read_text(encoding="utf-8")) for p in (args.sib1, args.rar))
        grant = build_grant(sib, rar, args.point_a_bin)
        result = (generate(grant, bytes.fromhex(args.ccch_hex), args.iq) if args.command == "generate" else
                  receive(grant, args.iq, args.decoder, args.iq_delay_samples, args.cfo_hz))
    except (KeyError, IndexError, TypeError, ValueError, OSError) as exc:
        print(f"Msg3: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"grant": asdict(grant), **result}, indent=2))
    return 0 if result["status"] in ("generated", "decoded") else 3 if result["status"] == "need_iq" else 2


if __name__ == "__main__":
    sys.exit(main())
