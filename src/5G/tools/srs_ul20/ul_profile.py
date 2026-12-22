"""File-only SRS schedule. No host addresses, device identity or radio imports."""
from pathlib import Path
import math

HERE = Path(__file__).resolve().parent
FS = 30_720_000
SLOT, COUNT, PERIOD, SAMPLES = FS // 2000, 100, FS // 50, 2 * FS
FFT, NORMAL_CP = 1024, 72
START = 13 * FS
TICKS = tuple(START + 8 * SLOT + PERIOD * i for i in range(COUNT))
# Independent direct-DFT reference hashes, including the zero guards.
WAVE = {
    24: "2abdbb16f1a12d541c6c06a4450a6baee5cfd889682a5b4e6c28d1ad7946d57c",
    48: "97fd1e19dffd7237c064702593b30f8b005618bb89d34a3fbb0771ae00c6b144",
}


def need(ok, why):
    if not ok:
        raise RuntimeError(why)


def profile(rb):
    """The two historical 20 MHz templates. Use estimate_ul.profile for 40 MHz."""
    need(type(rb) is int and rb in WAVE, "Choose 24 or 48 RB")
    start, c_srs = {24: (13, 6), 48: (1, 12)}[rb]
    return dict(protocol="SRS-UL20-01", center=3_604_860_000, fs=FS, master=FS,
                bandwidth=20_000_000, fft=FFT, scs=30_000, carrier_rb=51,
                point_a=3_595_680_000, slot=8, symbol=13, sequence_id=84,
                comb=2, comb_offset=0, rb=rb, start_rb=start, first_bin=12*start-306,
                c_srs=c_srs, b_srs=0, cyclic_shift=0, hopping=False, port=1000,
                cp=SLOT-FFT-NORMAL_CP, length=SLOT+4096, period=PERIOD,
                bursts=COUNT, rx_samples=SAMPLES, start_tick=START,
                scale=8192/math.sqrt(rb/24), wave_sha256=WAVE[rb])
