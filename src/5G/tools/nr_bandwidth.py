"""Shared n78 offline profiles. Times are full-rate complex samples, SCS 30 kHz."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Profile:
    mhz: int
    fs: int
    nfft: int
    cp: int
    slot: int
    period: int
    rb: int
    grid_rb: int
    prs_start_rb: int
    point_a_bin: int  # relative to the SSB-centred PRS receiver
    ssb_cp: int
    prs_cp: int
    predict: int
    span: int
    radius: int
    guard: int
    decimation: int
    center_hz: int
    point_a_hz: int
    ssb_hz: int


def get_profile(mhz):
    """Use 3/4 sampling at 40 MHz. No device settings are applied here."""
    if type(mhz) is not int or mhz not in (20, 40):
        raise ValueError("bandwidth must be 20 or 40 MHz")
    d, rb, grid_rb, point_a_bin = (2, 48, 51, -304) if mhz == 20 else (3, 104, 106, -636)
    fs, nfft, cp, long_cp = 15_360_000*d, 512*d, 36*d, 44*d
    slot, period = fs//2000, fs//50
    ssb_cp = 2*(nfft+cp) + long_cp-cp
    prs_cp = 4*(nfft+cp) + long_cp-cp
    ssb_hz = 3_604_800_000
    point_a = ssb_hz + 30_000*point_a_bin
    return Profile(mhz, fs, nfft, cp, slot, period, rb, grid_rb, 1, point_a_bin,
                   ssb_cp, prs_cp, 3*slot + prs_cp - ssb_cp, 4*(nfft+cp),
                   8*d, 2*d, d, point_a + 6*grid_rb*30_000, point_a, ssb_hz)
