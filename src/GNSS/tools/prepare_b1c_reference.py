"""Convert this project's CU-SDR reference recording for offline B1C replay."""
import argparse
import hashlib
import json
import platform
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np


SOURCE = Path("../通导一体化/CU-SDR-Collection-main/L1_IF20KHz_FS18MHz.bin")
EXPECTED = "6e16f2e6f37d72d22da1700f0e2139f54ce0f4a946238054ed984da806defe9b"
FI, FO, IF_HZ = 18_000_000, 4_092_000, 20_000
PASS, STOP = 1_800_000, 2_040_000
GUARD_MS, CORE_MS, COUNT = 1, 48, 1280
N_MS = CORE_MS + 2 * GUARD_MS
NI, NO = (f * N_MS // 1000 for f in (FI, FO))
GI, GO = (f * GUARD_MS // 1000 for f in (FI, FO))
CI, CO = NI - 2 * GI, NO - 2 * GO
assert NI * IF_HZ % FI == 0 and CI * IF_HZ % FI == 0 and GI * IF_HZ % FI == 0
FBIN = np.fft.fftfreq(NO, d=1.0 / FO)
SOURCE_BINS = (np.rint(FBIN * NI / FI).astype(np.int64) + IF_HZ * NI // FI) % NI
WEIGHT = (NO / NI) * (0.5 + 0.5 * np.cos(np.pi * np.clip((abs(FBIN) - PASS) / (STOP - PASS), 0, 1)))


def digest(path):
    with path.open("rb") as src:
        h = hashlib.sha256()
        for block in iter(lambda: src.read(4 * 1024 * 1024), b""):
            h.update(block)
        return h.hexdigest()


def downconvert(x):
    # Each start time is an integer millisecond, hence the 20 kHz NCO phase
    # is zero at block start. Trim both overlapping guards after the IFFT.
    y = np.fft.ifft(np.fft.fft(x)[SOURCE_BINS] * WEIGHT)
    return y[GO:GO + CO]


def read_block(iq, first):
    begin = first - GI
    x = np.zeros(NI, dtype=np.complex128)
    x[max(0, -begin):] = iq[max(0, begin):begin + NI].astype(np.float64).view(np.complex128).ravel()
    return downconvert(x)


def verify(iq):
    # Deliberately off-bin tones exercise block edges and alias rejection.
    t = (np.arange(NI) - GI) / FI
    pass_hz, reject_hz = 1_023_123, 2_500_123
    tone = downconvert(np.exp(2j * np.pi * (IF_HZ + pass_hz) * t))
    wanted = np.exp(2j * np.pi * pass_hz * np.arange(CO) / FO)
    pass_error = float(np.max(abs(tone - wanted)))
    alias = float(np.max(abs(downconvert(np.exp(2j * np.pi * (IF_HZ + reject_hz) * t)))))
    # Compare the same actual output time interval under two FFT boundaries.
    stitched = np.concatenate((read_block(iq, 0)[CO//2:], read_block(iq, CI)[:CO//2]))
    centered = read_block(iq, CI//2)
    peak_relative = float(np.max(abs(stitched - centered)) / np.sqrt(np.mean(abs(centered)**2)))
    if not max(pass_error, alias, peak_relative) < 1e-5:
        raise RuntimeError((pass_error, alias, peak_relative))
    return dict(pass_tone_hz=pass_hz, max_complex_error=pass_error,
                stop_tone_hz=reject_hz, max_leakage=alias,
                first_seam_peak_error_over_rms=peak_relative)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", type=Path, default=SOURCE)
    ap.add_argument("--out", type=Path, required=True, help="New output directory (about 2 GB)")
    ap.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    args = ap.parse_args()
    dst = args.out / "reference-4092000.cf32"
    tmp = dst.with_suffix(".cf32.partial")
    manifest = args.out / "reference.json"
    args.out.mkdir(parents=True, exist_ok=False)
    if any(p.exists() for p in (dst, tmp, manifest)):
        raise FileExistsError("Use an unused output directory")
    start = time.monotonic()
    if args.input.stat().st_size != 2_412_000_000 or digest(args.input) != EXPECTED:
        raise ValueError("Unexpected reference recording")
    iq = np.memmap(args.input, mode="r", dtype=np.int8).reshape(-1, 2)
    assert len(iq) >= COUNT * CI + GI
    checks = verify(iq)
    print("checks", checks, flush=True)
    h = hashlib.sha256()
    with tmp.open("xb") as out, ThreadPoolExecutor(args.workers) as pool:
        def process(index):
            y = read_block(iq, index * CI)
            if not np.isfinite(y).all():
                raise ValueError("Non-finite output block")
            return y.astype("<c8").tobytes()
        for base in range(0, COUNT, 2 * args.workers):
            indexes = range(base, min(COUNT, base + 2 * args.workers))
            for raw in pool.map(process, indexes):
                out.write(raw)
                h.update(raw)
            if base % 160 == 0:
                print(f"{base + len(indexes)}/{COUNT} blocks, {time.monotonic()-start:.1f} s", flush=True)
    if tmp.stat().st_size != COUNT * CO * 8 or digest(tmp) != h.hexdigest():
        raise RuntimeError("Output verification failed")
    tmp.rename(dst)
    report = {
        "origin": "CU-SDR real reference IQ, digitally downconverted and resampled. No new hardware capture.",
        "source": dict(path=str(args.input), bytes=args.input.stat().st_size, sha256=EXPECTED,
                       format="ci8 I Q interleaved", sample_rate_hz=FI, if_hz=IF_HZ, sample_zero=0),
        "conversion": dict(algorithm="overlapped FFT, bin translation, raised-cosine lowpass, spectrum crop, scaled IFFT",
                           pass_hz=PASS, stop_hz=STOP, ideal_group_delay_samples=0, nco_hz=-IF_HZ,
                           amplitude_scaling="unity, original ADC units", start_guard="zero padded",
                           other_guards="adjacent real IQ", guard_ms_each_side=GUARD_MS, core_ms=CORE_MS,
                           fft_in=NI, fft_out=NO, blocks=COUNT, ratio="341/1500", workers=args.workers),
        "checks": checks,
        "output": dict(file=dst.name, bytes=dst.stat().st_size, sha256=h.hexdigest(), samples=COUNT*CO,
                       format="cf32 little-endian I Q interleaved", sample_rate_hz=FO, if_hz=0, seconds=COUNT*CO/FO),
        "python": platform.python_version(), "numpy": np.__version__,
        "script_sha256": digest(Path(__file__)), "elapsed_s": time.monotonic() - start,
    }
    with manifest.open("x", encoding="utf-8") as out:
        json.dump(report, out, indent=2, ensure_ascii=False)
        out.write("\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
