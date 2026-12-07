#!/usr/bin/env python3
"""Generate or detect one n78 A2 Msg1 in offline little-endian C16 IQ."""

import argparse
from dataclasses import dataclass
import json
import math
from pathlib import Path
import sys

from prach_occasion import PRACH_RBS, SLOTS_PER_FRAME, SYMBOLS_PER_SLOT

try:
    import numpy as np
except ImportError:
    np = None


SCS_HZ = 30_000
ROOT_LENGTH = 139
K_BAR = 2  # TS 38.211 Table 6.3.3.2-1, L_RA=139 and 30/30 kHz.
NCS = (0, 2, 4, 6, 8, 10, 12, 13, 15, 17, 19, 23, 27, 34, 46, 69)
C16_BYTES = 4
REPETITIONS = 4


@dataclass(frozen=True)
class Msg1:
    sfn: int
    slot: int
    symbol: int
    ssb_index: int
    start_crb: int
    frequency_index: int
    sample_rate_hz: int
    fft_size: int
    cp_samples: int
    nominal_sample: int
    first_bin: int
    logical_root: int
    ncs: int
    preamble_first: int
    preamble_last: int

    @property
    def waveform_samples(self):
        return self.cp_samples + REPETITIONS * self.fft_size


def from_ro(document, point_a_bin, ro_index=0, sample_rate=None):
    try:
        return _from_ro(document, point_a_bin, ro_index, sample_rate)
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError(f"invalid SIB1/RO JSON ({exc})") from exc


def _from_ro(document, point_a_bin, ro_index, sample_rate):
    ro = document["prach_ro"]
    if (ro["band"], ro["preamble_format"], ro["prach_scs_khz"],
        ro["prach_configuration_index"]) != ("n78", "A2", 30, 98):
        raise ValueError("Msg1 supports the n78 A2 30 kHz PRACH index 98 profile")
    if not 0 <= ro_index < len(ro["occasions"]):
        raise ValueError("RO index is outside the planned occasions")
    occasion = ro["occasions"][ro_index]
    sfn, slot, symbol = (occasion[key] for key in ("sfn", "slot", "start_symbol"))
    if (not 0 <= sfn < 1024 or sfn % 2 != 1 or slot != 19 or symbol not in (0, 4, 8)
            or occasion["duration_symbols"] != REPETITIONS or occasion["rb_count"] != PRACH_RBS):
        raise ValueError("RO does not match the supported PRACH time and bandwidth geometry")
    ssb_index = occasion["ssb_index"]
    frequency_index, start_crb = occasion["frequency_index"], occasion["start_crb"]
    if (ssb_index not in ro["active_ssb_indices"] or start_crb < 0
            or not 0 <= frequency_index < 8):
        raise ValueError("RO has an invalid SSB, frequency index or CRB")
    first, last = occasion["cb_preamble_first"], occasion["cb_preamble_last"]
    if not 0 <= first <= last < 64:
        raise ValueError("invalid contention-based preamble range")
    rach = document["rach-ConfigCommon"]
    root_choice, logical_root = rach["prach-RootSequenceIndex"]
    zcz = rach["rach-ConfigGeneric"]["zeroCorrelationZoneConfig"]
    if (root_choice != "l139" or not 0 <= logical_root < ROOT_LENGTH - 1
            or rach["restrictedSetConfig"] != "unrestrictedSet" or not 0 <= zcz < len(NCS)):
        raise ValueError("Msg1 requires a valid unrestricted 139-point preamble configuration")

    timing = document.get("frame_timing")
    if timing:
        recorded_rate = timing["sample_rate_hz"]
        if recorded_rate is not None and sample_rate is not None and recorded_rate != sample_rate:
            raise ValueError("sample rate must match the replay sample coordinate system")
        sample_rate = recorded_rate if sample_rate is None else sample_rate
        if sample_rate is None:
            raise ValueError("legacy replay timing requires --sample-rate")
        # A replay may find SIB1 before the acquisition SSB. Resolve the
        # start frame nearest the timing anchor, then add the RO's frame offset.
        start_delta = (ro["start_sfn"] - timing["sfn"] + 512) % 1024 - 512
        frame_sample = timing["file_sample"]
    else:
        sample_rate = 30_720_000 if sample_rate is None else sample_rate
        start_delta = frame_sample = 0
    if not math.isfinite(sample_rate) or sample_rate != int(sample_rate):
        raise ValueError("sample rate must be an integer in Hz")
    nfft, remainder = divmod(int(sample_rate), SCS_HZ)
    if remainder or not 256 <= nfft <= 4096 or nfft % 128:
        raise ValueError("unsupported sample rate for integer 30 kHz FFT and CP lengths")
    frame_offset = occasion["frame_offset"]
    if frame_offset < 0 or sfn != (ro["start_sfn"] + frame_offset) % 1024:
        raise ValueError("RO SFN does not match its frame offset")

    # Normal UL OFDM has one long CP per 0.5 ms slot. The short-preamble
    # extension at symbol 0 accounts for that same 0.5 ms boundary.
    long_cp_extra = nfft // 64
    symbol_samples = nfft + nfft * 9 // 128
    slot_samples = SYMBOLS_PER_SLOT * symbol_samples + long_cp_extra
    nominal_sample = (frame_sample + ((start_delta + frame_offset) * SLOTS_PER_FRAME + slot) * slot_samples
                      + symbol * symbol_samples + (long_cp_extra if symbol else 0))
    cp = REPETITIONS * (symbol_samples - nfft) + (long_cp_extra if symbol == 0 else 0)
    if nominal_sample < 0:
        raise ValueError("RO is before sample zero on the replay timeline")

    allocation_bin = point_a_bin + 12 * start_crb
    if allocation_bin < -nfft // 2 or allocation_bin + 12 * PRACH_RBS > nfft // 2:
        raise ValueError("PRACH RB allocation is outside the sampled band; check Point A and sample rate")
    return Msg1(sfn, slot, symbol, ssb_index, start_crb, frequency_index, int(sample_rate), nfft, cp,
                nominal_sample, allocation_bin + K_BAR, logical_root, NCS[zcz], first, last)


def preamble_sequence(parameters, preamble):
    """Select the unrestricted cyclic shift, then DFT the Zadoff-Chu root."""
    if not parameters.preamble_first <= preamble <= parameters.preamble_last:
        raise ValueError("preamble index is outside the selected SSB's contention-based range")
    shifts = ROOT_LENGTH // parameters.ncs if parameters.ncs else 1
    root_delta, shift_index = divmod(preamble, shifts)
    logical_root = (parameters.logical_root + root_delta) % (ROOT_LENGTH - 1)
    root = logical_root // 2 + 1 if logical_root % 2 == 0 else ROOT_LENGTH - (logical_root // 2 + 1)
    cyclic_shift = shift_index * parameters.ncs
    k = (np.arange(ROOT_LENGTH) + cyclic_shift) % ROOT_LENGTH
    sequence = np.exp(-1j * np.pi * root * (k * (k + 1) % (2 * ROOT_LENGTH)) / ROOT_LENGTH)
    return np.fft.fft(sequence, norm="ortho"), root, cyclic_shift


def generate_waveform(parameters, preamble):
    """A2 complex baseband with one CP preceding four useful repetitions."""
    tones, root, shift = preamble_sequence(parameters, preamble)
    grid = np.zeros(parameters.fft_size, dtype=np.complex128)
    bins = (parameters.first_bin + np.arange(ROOT_LENGTH)) % parameters.fft_size
    grid[bins] = tones
    useful = np.fft.ifft(grid) * parameters.fft_size / math.sqrt(ROOT_LENGTH)
    return np.concatenate((useful[-parameters.cp_samples:], np.tile(useful, REPETITIONS))), root, shift


def write_burst(path, samples, start):
    peak = max(np.max(np.abs(samples.real)), np.max(np.abs(samples.imag)))
    if not peak or not np.isfinite(peak) or start < 0:
        raise ValueError("invalid waveform amplitude or start sample")
    scale = 16_000 / peak
    iq = np.empty((len(samples), 2), dtype="<i2")
    iq[:, 0] = np.rint(samples.real * scale)
    iq[:, 1] = np.rint(samples.imag * scale)
    with path.open("xb") as file:
        file.seek(start * C16_BYTES)
        file.write(iq.tobytes())


def generate_file(parameters, preamble, path, delay, cfo):
    if not math.isfinite(cfo) or abs(cfo) >= SCS_HZ / 2:
        raise ValueError("frequency offset must be within the unambiguous range (-15, 15) kHz")
    waveform, root, shift = generate_waveform(parameters, preamble)
    start = parameters.nominal_sample + delay
    if cfo:
        waveform *= np.exp(2j * np.pi * cfo * np.arange(len(waveform)) / parameters.sample_rate_hz)
    write_burst(path, waveform, start)
    return {"status": "generated", "preamble_index": preamble, "zc_root": root, "cyclic_shift": shift,
            "waveform_start_sample": start, "injected_delay_samples": delay, "injected_cfo_hz": cfo}


def _detector_template(parameters, preamble):
    """Build a reference using the closed-form ZC DFT and the shift phase ramp."""
    n = ROOT_LENGTH
    shifts_per_root = max(1, n // parameters.ncs) if parameters.ncs else 1
    logical = (parameters.logical_root + preamble // shifts_per_root) % (n - 1)
    root = (logical + 2) // 2
    if logical & 1:
        root = n - root
    shift = preamble % shifts_per_root * parameters.ncs
    k = np.arange(n)
    exponent = (k * (1 + pow(root, -1, n) * k) * ((n + 1) // 2) + shift * k) % n
    grid = np.zeros(parameters.fft_size, dtype=np.complex128)
    grid[(k + parameters.first_bin) % parameters.fft_size] = np.exp(2j * np.pi * exponent / n)
    useful = np.fft.ifft(grid)
    indices = np.arange(-parameters.cp_samples, REPETITIONS * parameters.fft_size)
    return useful[indices % parameters.fft_size]


def detect_file(parameters, path, search, min_score):
    if not 0 <= search <= parameters.fft_size // 2 or not 0 < min_score <= 1:
        raise ValueError("search radius must be 0 to FFT/2 samples and score threshold in (0, 1]")
    length = parameters.waveform_samples
    nominal = parameters.nominal_sample
    with path.open("rb") as file:
        total, remainder = divmod(file.seek(0, 2), C16_BYTES)
        begin = max(0, nominal - search)
        last = min(nominal + search, total - length)
        if remainder or last < begin:
            raise ValueError("C16 input has no complete Msg1 search window")
        file.seek(begin * C16_BYTES)
        raw = file.read((last - begin + length) * C16_BYTES)
        if len(raw) != (last - begin + length) * C16_BYTES:
            raise ValueError("short read of Msg1 search window")
    iq = np.frombuffer(raw, dtype="<i2").reshape(-1, 2)
    samples = iq[:, 0].astype(np.float64) + 1j * iq[:, 1]
    # Two middle repetitions lie inside the burst for offsets of up to FFT/2.
    fft = parameters.fft_size
    middle = (begin + last) // 2 - begin + parameters.cp_samples + fft
    cross = np.vdot(samples[middle:middle + fft], samples[middle + fft:middle + 2 * fft])
    cfo = float(np.angle(cross) * SCS_HZ / (2 * np.pi))
    samples *= np.exp(-2j * np.pi * cfo * np.arange(len(samples)) / parameters.sample_rate_hz)
    cumulative = np.concatenate(([0.0], np.cumsum(np.abs(samples) ** 2)))
    window_energy = cumulative[length:] - cumulative[:-length]
    valid = last - begin + 1
    dft_size = 1 << (len(samples) + length - 2).bit_length()
    observed = np.fft.fft(samples, dft_size)
    best_score, best_preamble, best_offset = 0.0, None, 0
    for preamble in range(parameters.preamble_first, parameters.preamble_last + 1):
        template = _detector_template(parameters, preamble)
        corr = np.fft.ifft(observed * np.fft.fft(template, dft_size).conj())[:valid]
        power = np.abs(corr) ** 2
        norm = window_energy * np.vdot(template, template).real
        score = np.divide(power, norm, out=np.zeros_like(power), where=norm > 0)
        peak = int(np.argmax(score))
        if score[peak] > best_score:
            best_score, best_preamble, best_offset = float(score[peak]), preamble, peak
    best_score = min(1.0, best_score)
    if best_score < min_score:
        return {"status": "not_detected", "score": best_score}
    found = begin + best_offset
    first_useful = best_offset + parameters.cp_samples
    useful = samples[first_useful:first_useful + REPETITIONS * fft].reshape(REPETITIONS, fft)
    # After timing is known, use the first and last full repetitions for
    # a longer CFO measurement baseline and a smaller phase-to-Hz scale.
    residual_cfo = float(np.angle(np.vdot(useful[0], useful[-1])) * SCS_HZ /
                         (2 * np.pi * (REPETITIONS - 1)))
    derotated = useful[0] * np.exp(-2j * np.pi * residual_cfo * np.arange(fft) / parameters.sample_rate_hz)
    tone_energy = np.abs(np.fft.fft(derotated)) ** 2
    bins = (parameters.first_bin + np.arange(ROOT_LENGTH)) % fft
    return {"status": "detected", "preamble_index": best_preamble, "first_sample": found,
            "delay_samples": found - nominal, "estimated_cfo_hz": cfo + residual_cfo, "score": best_score,
            "in_tone_energy_fraction": float(tone_energy[bins].sum() / tone_energy.sum())}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("ro_json", type=Path, help="JSON from decode_sib1_rach.py --ro")
    common.add_argument("iq", type=Path, help="C16 waveform file")
    common.add_argument("--ro-index", type=int, default=0)
    common.add_argument("--point-a-bin", type=int, required=True, help="signed 30 kHz bin of Point A relative to IQ DC")
    common.add_argument("--sample-rate", type=int, help="Hz, defaults to replay rate or 30.72 MS/s for standalone RO")
    commands = parser.add_subparsers(dest="command", required=True)
    tx = commands.add_parser("generate", parents=[common])
    tx.add_argument("--preamble", type=int, required=True)
    tx.add_argument("--delay-samples", type=int, default=0)
    tx.add_argument("--cfo-hz", type=float, default=0.0)
    rx = commands.add_parser("detect", parents=[common])
    rx.add_argument("--search-samples", type=int, default=64, help="maximum magnitude of timing offset")
    rx.add_argument("--min-score", type=float, default=0.5, help="normalized squared correlation threshold")
    args = parser.parse_args(argv)
    if np is None:
        print("Msg1 IQ processing requires NumPy", file=sys.stderr)
        return 1
    try:
        document = json.loads(args.ro_json.read_text(encoding="utf-8"))
        parameters = from_ro(document, args.point_a_bin, args.ro_index, args.sample_rate)
        if args.command == "generate":
            result = generate_file(parameters, args.preamble, args.iq, args.delay_samples, args.cfo_hz)
        else:
            result = detect_file(parameters, args.iq, args.search_samples, args.min_score)
    except (OSError, ValueError) as exc:
        print(f"Msg1 IQ: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({
        "ro_index": args.ro_index,
        "ro": {"sfn": parameters.sfn, "slot": parameters.slot, "start_symbol": parameters.symbol,
               "ssb_index": parameters.ssb_index, "start_crb": parameters.start_crb,
               "frequency_index": parameters.frequency_index},
        "sample_rate_hz": parameters.sample_rate_hz, "nominal_start_sample": parameters.nominal_sample,
        "cp_samples": parameters.cp_samples, "waveform_samples": parameters.waveform_samples,
        "first_tone_bin": parameters.first_bin, "last_tone_bin": parameters.first_bin + ROOT_LENGTH - 1,
        **result,
    }, indent=2))
    return 2 if result["status"] == "not_detected" else 0


if __name__ == "__main__":
    sys.exit(main())
