#!/usr/bin/env python3
"""Offline, group-level PBCH decoding for one coherent B210 lab profile.

Input is only a raw little-endian sc16 file. The caller must verify continuity
and the capture profile separately. No timestamps, scheduling, SFN or MIB are
read from sidecars. Requires Linux/WSL, NumPy, cc and the project sources.
"""
import argparse
import ctypes as ct
import json
from pathlib import Path
import subprocess
import tempfile

import numpy as np

NFFT, CP, PERIOD = 512, 36, 307200
SYMBOL = NFFT + CP
SOURCES = Path(__file__).resolve().parents[1]


def positions(dmrs):
    return np.asarray([(s, k) for s in (1, 2, 3) for k in range(-120, 120)
                       if (s != 2 or k < -72 or k >= 72) and (k % 4 == 0) == dmrs]).T


DS, DK = positions(True)
BS, BK = positions(False)


class Codec:
    """Build a private, temporary copy of the existing C codec, with no UHD."""
    def __init__(self):
        ssb = SOURCES / "positioning/ssb"
        with tempfile.TemporaryDirectory(prefix="pbch-") as tmp:
            so = Path(tmp) / "codec.so"
            subprocess.run(["cc", "-std=gnu11", "-D_GNU_SOURCE", "-fPIC", "-shared",
                            "-O3", "-Wl,--no-undefined", "-I", SOURCES / "include",
                            "-I", SOURCES, "-I", SOURCES / "third_party/oai",
                            Path(__file__).with_name("pbch_accumulate_codec.c"),
                            ssb / "nr_pbch.c", ssb / "nr_ssb_ref.c", "-lm", "-o", so], check=True)
            self.lib = ct.CDLL(str(so))
        self.lib.pbch_templates.argtypes = [ct.c_void_p] * 4
        self.lib.pbch_mask_bank.argtypes = [ct.c_void_p]
        self.lib.pbch_decode_group.argtypes = [ct.c_void_p, ct.c_void_p]
        a = [np.empty(n, np.float32) for n in (127, 127, 144, 144)]
        bits = np.empty((1024, 864), dtype=np.uint8)
        if (self.lib.pbch_templates(*(v.ctypes.data for v in a)) != 144 or
                self.lib.pbch_mask_bank(bits.ctypes.data) != 0):
            raise RuntimeError("reference generation failed")
        self.pss, self.sss = a[:2]
        # nr_v0_pbch_dmrs_build already returns the conjugated RX template.
        self.dmrs_rx = a[2] + 1j * a[3]
        self.sign = 1.0 - 2.0 * bits

    def decode(self, soft):
        soft = np.ascontiguousarray(soft, dtype=np.float32)
        if soft.shape != (864,) or not np.isfinite(soft).all():
            raise ValueError("invalid LLRs")
        # With PCI 0 the all-zero polar word has a valid CRC. Reject absent
        # evidence before the SCL tie breaker can interpret it as a message.
        if not np.any(soft):
            return None
        fields = np.zeros(4, np.uint32)
        if self.lib.pbch_decode_group(soft.ctypes.data, fields.ctypes.data) != 0:
            return None
        frame, mib, half, k_ssb = map(int, fields)
        return dict(sfn=frame, mib=f"0x{mib:06x}", fixed17=f"0x{mib & 0x1ffff:05x}",
                    half_frame=half, k_ssb=k_ssb)


def locate(x, codec):
    # Circular correlation after folding coherent repetitions. Tail samples
    # can contribute to the decoder but never wrap into a partial SSB.
    n = len(x) // PERIOD
    if n < 1:
        raise ValueError("need at least one 20 ms period")
    folded = np.mean(x[:n*PERIOD].reshape(n, PERIOD, 2), axis=0)
    spectrum = np.fft.fft(folded[:, 0] + 1j * folded[:, 1])

    def energy(symbol, ref):
        fd = np.zeros(NFFT, complex)
        fd[np.arange(-64, 63)] = ref
        waveform = np.fft.ifft(fd)
        c = np.fft.ifft(spectrum * np.fft.fft(waveform, PERIOD).conj())
        power = abs(c)**2
        if not power.mean() > 0:
            raise ValueError("no signal energy")
        return np.roll(power / power.mean(), -CP - SYMBOL * symbol)

    p, s = energy(0, codec.pss), energy(2, codec.sss)
    cp = int(np.argmax(p + s))
    return cp, dict(pss_cp=int(p.argmax()), sss_cp=int(s.argmax()),
                    pss_peak_mean=float(p.max()), sss_peak_mean=float(s.max()))


def demod(x, ix):
    starts = ix[:, None, None] + CP + SYMBOL * np.arange(4)[None, :, None]
    z = x[starts + np.arange(NFFT)]
    return np.fft.fft(z[..., 0] + 1j * z[..., 1], axis=-1) / np.sqrt(NFFT)


def softbits(g, codec):
    # Constant channel within each OFDM symbol across the chosen group.
    # Do not pool symbols of different phase. Total data power is a robust
    # common scale for weak signals, not an independent noise measurement.
    h = g[:, DS, DK] * codec.dmrs_rx
    per_symbol = np.array([h[:, DS == i].mean() for i in (1, 2, 3)])
    data = g[:, BS, BK]
    power = np.mean(abs(data)**2)
    if not power > 0:
        raise ValueError("empty PBCH data")
    z = data * per_symbol[BS - 1].conj()
    llr = np.stack((z.real, z.imag), axis=-1).reshape(len(g), 864)
    return 2 * np.sqrt(2) * llr / power, per_symbol


def search(llr, codec):
    # Positions are consecutive 20 ms intervals, including weak windows.
    # Compare every candidate with its OWN decoded SFN. No TX labels here.
    if llr.ndim != 2 or llr.shape[1] != 864 or not np.isfinite(llr).all():
        raise ValueError("expected an array of 864 soft values per SSB")
    if not np.any(llr):
        return []
    step = 2 * np.arange(len(llr))
    sign = codec.sign
    matches = []
    for first in range(1024):
        weights = sign[(first + step) % 1024] * sign[first]
        combined = np.sum(llr * weights, axis=0)
        decoded = codec.decode(combined)
        if decoded and decoded["sfn"] == first and decoded["half_frame"] == 0:
            matches.append((decoded, combined))
    return matches


def read_iq(path):
    if not path.stat().st_size or path.stat().st_size % 4:
        raise ValueError("expected whole little-endian sc16 samples")
    return np.memmap(path, mode="r", dtype="<i2").reshape(-1, 2)


def analyze(x, codec):
    cp, timing = locate(x, codec)
    ix = np.arange(cp, len(x) - 4*SYMBOL + 1, PERIOD)
    if len(ix) < 2:
        raise ValueError("need at least two full SSB windows")
    llr, h = softbits(demod(x, ix), codec)
    matches = search(llr, codec)
    report = dict(method="offline_pbch_group", windows=len(ix), cp_in_slice=cp,
                  candidates_tested=1024, timing=timing,
                  phase_deg=np.angle(h, deg=True).round(2).tolist(),
                  raw_sum=codec.decode(llr.sum(0)), matches=[v for v, _ in matches],
                  unique=len(matches) == 1, independent_toa=False)
    return report, (matches[0][1] if len(matches) == 1 else None)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("iq", type=Path, help="centered n78 SSB, 15.36 MS/s, SCS 30 kHz, 20 ms, PCI 0, SSB 0")
    p.add_argument("--skip-periods", type=int, default=0)
    p.add_argument("--periods", type=int)
    p.add_argument("--llr-out", type=Path, help="create a new 864-element .npy file for independent checks")
    a = p.parse_args()
    x = read_iq(a.iq)
    first = a.skip_periods * PERIOD
    last = len(x) if a.periods is None else first + a.periods * PERIOD
    if not 0 <= first < last <= len(x):
        p.error("invalid slice")
    report, soft = analyze(x[first:last], Codec())
    report["file_sample"] = first + report["cp_in_slice"]
    print(json.dumps(report, indent=2, allow_nan=False))
    if soft is None:
        return 2
    if a.llr_out:
        with a.llr_out.open("xb") as f:
            np.save(f, soft, allow_pickle=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
