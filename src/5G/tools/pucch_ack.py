#!/usr/bin/env python3
"""Generate or detect Msg4 HARQ-ACK on common PUCCH Format 0 in offline C16 IQ."""

import argparse
from dataclasses import asdict, dataclass
import json
import math
from pathlib import Path
import sys

import numpy as np
from py3gpp import nrPRBS

from msg1_iq import C16_BYTES, SCS_HZ, write_burst
from msg3_iq import TA_OFFSETS, symbol_offset
from prach_occasion import SLOTS_PER_FRAME, SYMBOLS_PER_SLOT, TDD_SLOTS, initial_bwp


# TS 38.213 V17.10.0 Table 9.2.1-1, non-interlaced Format 0 rows.
COMMON_RESOURCES = {0: (0, (0, 3)), 1: (0, (0, 4, 8)), 2: (3, (0, 4, 8))}
START_SYMBOL = 12
TONES_PER_RB = 12
# TS 38.211 V17.10.0 Table 5.2.2.2-2, one-PRB low-PAPR sequence phases.
PHI = np.array([
    [-3,  1, -3, -3, -3,  3, -3, -1,  1,  1,  1, -3],
    [-3,  3,  1, -3,  1,  3, -1, -1,  1,  3,  3,  3],
    [-3,  3,  3,  1, -3,  3, -1,  1,  3, -3,  3, -3],
    [-3, -3, -1,  3,  3,  3, -3,  3, -3,  1, -1, -3],
    [-3, -1, -1,  1,  3,  1,  1, -1,  1, -1, -3,  1],
    [-3, -3,  3,  1, -3, -3, -3, -1,  3, -1,  1,  3],
    [ 1, -1,  3, -1, -1, -1, -3, -1,  1,  1,  1, -3],
    [-1, -3,  3, -1, -3, -3, -3, -1,  1, -1,  1, -3],
    [-3, -1,  3,  1, -3, -1, -3,  3,  1,  3,  3,  1],
    [-3, -1, -1, -3, -3, -1, -3,  3,  1,  3, -1, -3],
    [-3,  3, -3,  3,  3, -3, -1, -1,  3,  3,  1, -3],
    [-3, -1, -3, -1, -1, -3,  3,  3, -1, -1,  1, -3],
    [-3, -1,  3, -3, -3, -1, -3,  1, -1, -3,  3,  3],
    [-3,  1, -1, -1,  3,  3, -3, -1, -1, -3, -1, -3],
    [ 1,  3, -3,  1,  3,  3,  3,  1, -1,  1, -1,  3],
    [-3,  1,  3, -1, -1, -3, -3, -1, -1,  3,  1, -3],
    [-1, -1, -1, -1,  1, -3, -1,  3,  3, -1, -3,  1],
    [-1,  1,  1, -1,  1,  3,  3, -1, -1, -3,  1, -3],
    [-3,  1,  3,  3, -1, -1, -3,  3,  3, -3,  3, -3],
    [-3, -3,  3, -3, -1,  3,  3,  3, -1, -3,  1, -3],
    [ 3,  1,  3,  1,  3, -3, -1,  1,  3,  1, -1, -3],
    [-3,  3,  1,  3, -3,  1,  1,  1,  1,  3, -3,  3],
    [-3,  3,  3,  3, -1, -3, -3, -1, -3,  1,  3, -3],
    [ 3, -1, -3,  3, -3, -1,  3,  3,  3, -3, -1, -3],
    [-3, -1,  1, -3,  1,  3,  3,  3, -1, -3,  3,  3],
    [-3,  3,  1, -1,  3,  3, -3,  1, -1,  1, -1,  1],
    [-1,  1,  3, -3,  1, -1,  1, -1, -1, -3,  1, -1],
    [-3, -3,  3,  3,  3, -3, -1,  1, -3,  3,  1, -3],
    [ 1, -1,  3,  1,  1, -1, -1, -1,  1,  3, -3,  1],
    [-3,  3, -3,  3, -3, -3,  3, -1, -1,  1,  3, -3],
])
TONES = np.arange(TONES_PER_RB)


@dataclass(frozen=True)
class PucchResource:
    sfn: int
    slot: int
    k1: int
    harq_process_number: int
    common_resource: int
    resource_index: int
    bwp_start_crb: int
    bwp_size_rb: int
    hop_prbs: tuple[int, int]
    first_bins: tuple[int, int]
    initial_cyclic_shift: int
    hopping_id: int
    sample_rate_hz: int
    start_symbol: int
    nominal_start_sample: int
    advance_samples: int
    tx_start_sample: int
    tx_end_sample: int
    processing_gap_samples: int
    minimum_gap_samples: int

    @property
    def nfft(self):
        return self.sample_rate_hz // SCS_HZ


def plan_pucch(sib, response, msg4, point_a_bin, sample_rate):
    if msg4["status"] != "resolved" or response["status"] != "matched" or sib["prach_ro"]["band"] != "n78":
        raise ValueError("Msg4 ACK requires resolved contention and a matching n78 RAR")
    rar = response["rar"]
    rnti = rar["temporary_c_rnti"]
    if not 1 <= rnti <= 0xffef or msg4["temporary_c_rnti"] != rnti or msg4["c_rnti"] != rnti:
        raise ValueError("Msg4 and RAR C-RNTIs disagree")
    if sib.get("frequencyShift7p5khz") is not None or sib.get("useInterlacePUCCH-PUSCH-r16") is not None:
        raise ValueError("PUCCH requires non-interlaced mapping without a 7.5 kHz shift")
    pucch = sib.get("pucch-ConfigCommon")
    if not pucch or pucch[0] != "setup":
        raise ValueError("initial UL BWP lacks PUCCH-ConfigCommon setup")
    config = pucch[1]
    common_index = config.get("pucch-ResourceCommon")
    if common_index not in COMMON_RESOURCES or config["pucch-GroupHopping"] != "neither":
        raise ValueError("PUCCH supports common Format 0 resources with pucch-GroupHopping=neither")
    hopping_id = config.get("hoppingId", sib["pci"])
    if not 0 <= hopping_id <= 1023:
        raise ValueError("invalid PUCCH hopping ID")

    feedback = msg4.get("harq_feedback")
    if feedback is None:
        raise ValueError("Msg4 report lacks DCI feedback fields; regenerate it with the current replay tool")
    cce, count = feedback["first_cce"], feedback["n_cce_total"]
    pri = feedback["pucch_resource_indicator"]
    timing_indicator = feedback["harq_feedback_timing_indicator"]
    process = feedback["harq_process_number"]
    if not (0 <= cce < count and 0 <= pri < 8 and 0 <= timing_indicator < 8 and 0 <= process < 16):
        raise ValueError("invalid Msg4 DCI feedback fields")
    resource_index = 2 * cce // count + 2 * pri
    k1 = timing_indicator + 1
    bwp_crb, bwp_size = initial_bwp(sib["initialUplinkBWP"], sib["frequencyInfoUL"])
    prb_offset, shifts = COMMON_RESOURCES[common_index]
    prb_delta, shift_index = divmod(resource_index % 8, len(shifts))
    low_prb = prb_offset + prb_delta
    high_prb = bwp_size - 1 - low_prb
    if high_prb < 0:
        raise ValueError("common PUCCH hops are outside the initial UL BWP")
    prbs = (high_prb, low_prb) if resource_index >= 8 else (low_prb, high_prb)
    first_bins = tuple(point_a_bin + TONES_PER_RB * (bwp_crb + prb) for prb in prbs)

    timing = sib["frame_timing"]
    dl_rate = timing["sample_rate_hz"]
    if (not 7_680_000 <= dl_rate <= sample_rate <= 122_880_000
            or dl_rate % (SCS_HZ * 128) or sample_rate % dl_rate):
        raise ValueError("PUCCH IQ needs a supported integer multiple of the 30 kHz DL IQ rate")
    scale = sample_rate // int(dl_rate)
    nfft = sample_rate // SCS_HZ
    if any(start < -nfft // 2 or start + TONES_PER_RB > nfft // 2 for start in first_bins):
        raise ValueError(f"PUCCH hops at bins {first_bins} are outside the IQ band at {sample_rate} samples/s")

    slot_length = symbol_offset(nfft, SYMBOLS_PER_SLOT)
    anchor = timing["file_sample"] * scale
    pdsch_end = msg4["msg4_end_sample"] * scale
    # The end sample is exclusive and may coincide with the next slot's sample zero.
    pdsch_index = (pdsch_end - anchor - 1) // slot_length
    pdsch_frame, pdsch_slot = divmod(pdsch_index, SLOTS_PER_FRAME)
    if ((timing["sfn"] + pdsch_frame) % 1024, pdsch_slot) != (msg4["msg4_sfn"], msg4["msg4_slot"]):
        raise ValueError("Msg4 end sample disagrees with its PDSCH frame and slot")
    index = pdsch_index + k1
    frame, slot = divmod(index, SLOTS_PER_FRAME)
    sfn = (timing["sfn"] + frame) % 1024
    tdd = sib["tdd-UL-DL-ConfigurationCommon"]
    if tdd["referenceSubcarrierSpacing"] != "kHz30" or "pattern2" in tdd:
        raise ValueError("PUCCH requires a single 30 kHz TDD pattern")
    pattern = tdd["pattern1"]
    period = TDD_SLOTS.get(pattern["dl-UL-TransmissionPeriodicity"])
    if not period or "dl-UL-TransmissionPeriodicity-v1530" in pattern:
        raise ValueError("unsupported TDD period for PUCCH")
    ul_slots, ul_symbols = pattern["nrofUplinkSlots"], pattern["nrofUplinkSymbols"]
    ul_start = SYMBOLS_PER_SLOT * (period - ul_slots) - ul_symbols
    dl_end = SYMBOLS_PER_SLOT * pattern["nrofDownlinkSlots"] + pattern["nrofDownlinkSymbols"]
    if not (0 <= ul_symbols < SYMBOLS_PER_SLOT and 0 <= dl_end <= ul_start <= period * SYMBOLS_PER_SLOT):
        raise ValueError("invalid TDD slot or symbol allocation for PUCCH")
    if SYMBOLS_PER_SLOT * (slot % period) + START_SYMBOL < ul_start:
        raise ValueError("Msg4 feedback is outside the configured UL symbols")

    ta = rar["timing_advance"]
    offset = TA_OFFSETS.get(sib.get("n-TimingAdvanceOffset"))
    if offset is None or not 0 <= ta <= 3846:
        raise ValueError("invalid or reserved timing advance")
    advance = (ta * 512 + offset) * nfft // 65536
    nominal = anchor + index * slot_length + symbol_offset(nfft, START_SYMBOL)
    tx_start = nominal - advance
    tx_end = anchor + (index + 1) * slot_length - advance
    # TS 38.213 §8.4 and TS 38.214 Table 5.3-1, additional DM-RS at 30 kHz.
    minimum_gap = 13 * (nfft + 9 * nfft // 128) + sample_rate // 2000
    gap = tx_start - pdsch_end
    if gap < minimum_gap or tx_start < 0:
        raise ValueError("Msg4 feedback violates the minimum processing gap")
    return PucchResource(sfn, slot, k1, process, common_index, resource_index, bwp_crb, bwp_size,
                         prbs, first_bins, shifts[shift_index], hopping_id, sample_rate, START_SYMBOL,
                         nominal, advance, tx_start, tx_end, gap, minimum_gap)


def sequence_parameters(resource):
    first_bit = 8 * (SYMBOLS_PER_SLOT * resource.slot + resource.start_symbol)
    gold = nrPRBS(resource.hopping_id, first_bit + 16)[first_bit:]
    shifts = (gold.reshape(2, 8) @ (1 << np.arange(8)) + resource.initial_cyclic_shift) % TONES_PER_RB
    return np.exp(1j * np.pi * PHI[resource.hopping_id % 30] / 4), shifts


def generate_ack(resource, path):
    base, shifts = sequence_parameters(resource)
    symbols = []
    for hop, first_bin in enumerate(resource.first_bins):
        # TS 38.213 Table 9.2.3-3, a single ACK has m_cs=6 (NACK has m_cs=0).
        sequence = base * np.exp(2j * np.pi * TONES * (shifts[hop] + 6) / TONES_PER_RB)
        grid = np.zeros(resource.nfft, dtype=complex)
        grid[(first_bin + TONES) % resource.nfft] = sequence
        symbol = np.fft.ifft(grid)
        cp = 9 * resource.nfft // 128
        symbols.extend((symbol[-cp:], symbol))
    write_burst(path, np.concatenate(symbols), resource.tx_start_sample)
    return {"status": "generated", "harq_bit": 1}


def receive(resource, path, iq_delay=0, cfo=0.0):
    begin = resource.tx_start_sample + iq_delay
    length = resource.tx_end_sample - resource.tx_start_sample
    if begin < 0 or not math.isfinite(cfo):
        raise ValueError("invalid PUCCH IQ start sample or CFO")
    with path.open("rb") as iq:
        if path.stat().st_size % C16_BYTES:
            raise ValueError("PUCCH input is not a complete C16 sample stream")
        iq.seek(begin * C16_BYTES)
        raw = iq.read(length * C16_BYTES)
    if len(raw) != length * C16_BYTES:
        return {"status": "need_iq", "iq_start_sample": begin}
    words = np.frombuffer(raw, dtype="<i2").reshape(-1, 2)
    samples = (words[:, 0] + 1j * words[:, 1]) * np.exp(
        -2j * np.pi * cfo * np.arange(length) / resource.sample_rate_hz)
    base, shifts = sequence_parameters(resource)
    power_by_shift = np.zeros((2, TONES_PER_RB))
    for hop, first_bin in enumerate(resource.first_bins):
        end = (hop + 1) * (length // 2)
        tones = np.fft.fft(samples[end - resource.nfft:end])[(first_bin + TONES) % resource.nfft]
        power = np.abs(np.fft.fft(tones * base.conj())) ** 2
        if power.sum():
            power_by_shift[hop] = power / power.sum()

    # Require both hops to support the same bit. Each hop can have its own channel phase.
    nack = power_by_shift[np.arange(2), shifts]
    ack = power_by_shift[np.arange(2), (shifts + 6) % TONES_PER_RB]
    result = {"iq_start_sample": begin, "hop_ack_scores": ack.tolist(), "hop_nack_scores": nack.tolist()}
    if np.all(ack >= 0.7):
        return {"status": "ack", "harq_bit": 1, **result}
    if np.all(nack >= 0.7):
        return {"status": "nack", "harq_bit": 0, **result}
    return {"status": "not_detected", **result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    common = argparse.ArgumentParser(add_help=False)
    for name in ("sib1", "rar", "msg4", "iq"):
        common.add_argument(name, type=Path)
    common.add_argument("--point-a-bin", type=int, required=True, help="UL Point A in signed 30 kHz FFT bins")
    common.add_argument("--sample-rate-hz", type=int, required=True, help="UL C16 rate, with time zero shared with DL")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("generate", parents=[common])
    rx = commands.add_parser("receive", parents=[common])
    rx.add_argument("--iq-delay-samples", type=int, default=0)
    rx.add_argument("--cfo-hz", type=float, default=0.0)
    args = parser.parse_args()
    try:
        reports = [json.loads(path.read_text(encoding="utf-8")) for path in (args.sib1, args.rar, args.msg4)]
        resource = plan_pucch(*reports, args.point_a_bin, args.sample_rate_hz)
        result = (generate_ack(resource, args.iq) if args.command == "generate" else
                  receive(resource, args.iq, args.iq_delay_samples, args.cfo_hz))
    except (KeyError, IndexError, TypeError, ValueError, OSError) as exc:
        print(f"PUCCH: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({**result, "resource": asdict(resource)}, indent=2))
    return 3 if result["status"] == "need_iq" else 2 if result["status"] == "not_detected" else 0


if __name__ == "__main__":
    sys.exit(main())
