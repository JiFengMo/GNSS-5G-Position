"""Compile the standalone C mapper locally and check every TX RE and RX peak."""
import argparse
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from nr_bandwidth import get_profile
from prs20 import estimate, prs_waveform


def compiler(cc=None):
    """Select a native C compiler. Pass one executable path, without flags."""
    requested = cc or os.environ.get("CC")
    for name in ([requested] if requested else ("gcc", "clang", "cc", "cl")):
        path = shutil.which(name)
        if path:
            return str(Path(path).absolute())
    raise FileNotFoundError("local C compiler unavailable, specify --cc or CC")


def build(cc, tmp):
    exe = tmp / ("grid.exe" if os.name == "nt" else "grid")
    if Path(cc).stem.lower() in ("cl", "clang-cl"):
        args = ["/nologo", "/W4", "/WX", "/TC", "/std:c11", "/O2", "/Fe:"+str(exe)]
    else:
        args = ["-std=c11", "-Wall", "-Wextra", "-Werror", "-pedantic", "-O2", "-o", str(exe)]
    subprocess.run([cc, *args, str(HERE/"grid_check.c")], cwd=tmp, check=True,
                   stdout=subprocess.PIPE)
    return exe


def reference(mhz):
    """Construct Python TX coordinates from the receiver reference and tuning."""
    p = get_profile(mhz)
    q = 184 if mhz == 20 else round(184*math.sqrt(1.5*48/104))
    shift, remainder = divmod(p.center_hz-p.ssb_hz, 30_000)
    if remainder or (p.point_a_bin-shift, q) != {20: (-306, 184), 40: (-636, 153)}[mhz]:
        raise ValueError("inconsistent TX tuning or amplitude")
    bins, chips = estimate.reference(p.rb, 37)
    expected = np.zeros((14, p.nfft), complex)
    expected[np.arange(4, 8)[:, None], (bins-shift) % p.nfft] = (
        q*(np.sign(chips.real)+1j*np.sign(chips.imag)))
    return p, q, shift, expected


def verify(mhz, lines):
    p, q, shift, expected = reference(mhz)
    grid = np.zeros_like(expected)
    for line in lines:
        symbol, k, real, imag = map(int, line.split())
        if (not 4 <= symbol < 8 or not 0 <= k < p.nfft or grid[symbol, k] != 0
                or abs(real) != q or abs(imag) != q):
            raise ValueError("invalid or repeated resource element")
        grid[symbol, k] = complex(real, imag)
    # Equality includes the unoccupied resource elements and adjacent symbols.
    np.testing.assert_array_equal(grid, expected)

    # Ideal digital retuning at each symbol, up to a free per-symbol phase.
    rx = np.roll(grid[4:8], shift, axis=1)
    symbols = np.fft.ifft(rx, axis=1, norm="ortho")
    burst = np.concatenate((symbols[:, -p.cp:], symbols), axis=1).ravel()
    components = np.column_stack((burst.real, burst.imag))
    iq = np.rint(components).astype("<i2")
    # q and (q*sqrt(2))*(1/sqrt(2)) differ by roundoff. At exact half-LSB
    # ties either rounded integer is valid. The complex TX grid above is exact.
    np.testing.assert_allclose(prs_waveform.generate(p.rb, amplitude=q*math.sqrt(2)),
                               components, atol=.50000001, rtol=0)
    d = estimate.detect(iq, 0, p.rb, 37)
    if d["status"] != "ok" or d["quality"] < .999:
        raise ValueError("TX to RX correlation failed")
    delta = d["file_sample"] + d["residual_samples"]
    if abs(delta) > .002 or estimate.detect(iq, 0, p.rb, 38)["status"] == "ok":
        raise ValueError("TX to RX timing or wrong-sequence rejection failed")
    return dict(mhz=mhz, rb=p.rb, q=q, nfft=p.nfft, tx_point_a_bin=p.point_a_bin-shift,
                rx_point_a_bin=p.point_a_bin, re=int(np.count_nonzero(grid)),
                useful_rms=float(np.sqrt(np.mean(np.abs(symbols)**2))),
                peak_samples=delta, quality=d["quality"])


def check(cc=None, widths=(20, 40)):
    cc = compiler(cc)
    with tempfile.TemporaryDirectory() as tmp:
        exe = build(cc, Path(tmp))
        if subprocess.run([exe, "30"], cwd=tmp).returncode != 2:
            raise RuntimeError("expected unsupported bandwidth rejection")
        return [verify(mhz, subprocess.check_output([exe, str(mhz)], cwd=tmp,
                                                   text=True).splitlines()) for mhz in widths]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cc", help="native C compiler executable, default CC or local PATH")
    parser.add_argument("--mhz", type=int, choices=(20, 40), help="default runs both widths")
    args = parser.parse_args()
    print(json.dumps(check(args.cc, (args.mhz,) if args.mhz else (20, 40)), indent=2))


if __name__ == "__main__":
    main()
