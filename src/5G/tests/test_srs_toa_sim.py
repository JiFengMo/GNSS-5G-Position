import importlib.util
from dataclasses import replace
from pathlib import Path
import sys

if importlib.util.find_spec("numpy") is None:
    print("SRS simulation test requires NumPy")
    sys.exit(77)

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from srs_toa_sim import LAB_PROFILE, PROFILE, estimate, receive, reference, simulate


def check_lab_profile():
    p = LAB_PROFILE
    assert p.sample_rate_hz == 15_360_000 and p.symbol == 13 and p.cp_samples == 36
    assert (p.c_srs, p.b_srs, p.rb_count, p.sequence_id) == (6, 0, 24, 84)
    bins, sequence = reference(p)
    expected_bins = np.arange(-144, 144, 2)
    np.testing.assert_array_equal(bins, expected_bins)

    # 84 mod 30 = 24, v=0, q=112. Compute the phase residues in integer
    # arithmetic, including the five repeated chips after the ZC period.
    n = np.arange(144)
    residue = (-112 * n * (n + 1) // 2) % 139
    expected = np.exp(2j * np.pi * residue / 139)
    np.testing.assert_allclose(sequence, expected, rtol=0, atol=2e-11)
    shifted, rotated = reference(replace(p, cyclic_shift=3, comb_offset=1))
    np.testing.assert_array_equal(shifted, expected_bins + 1)
    np.testing.assert_allclose(rotated, expected * np.exp(2j * np.pi * 3 * n / 8), rtol=0, atol=2e-11)

    # A direct sum over physical tones verifies the FFT sign, mapping,
    # unitary scale and an arrival in the known CP window.
    rng = np.random.default_rng(20261218)
    times = np.arange(512) - 8.4
    symbol = np.exp(2j * np.pi * np.outer(times, expected_bins) / 512) @ expected / np.sqrt(512)
    iq = receive(bins, sequence, [(8.75, 1)], -0.35, None, rng, profile=p)
    np.testing.assert_allclose(iq, symbol, rtol=0, atol=2e-11)
    np.testing.assert_allclose(np.vdot(iq, iq), 144, atol=1e-10)
    for delay in estimate(symbol, bins, sequence, search=(0, 16), profile=p).values():
        assert abs(delay - 8.4) < 0.001
    noisy = receive(bins, sequence, [(8.4, 1)], 0, 25, rng, profile=p)
    for delay in estimate(noisy, bins, sequence, search=(0, 16), profile=p).values():
        assert abs(delay - 8.4) < 0.03
    assert estimate(np.zeros(512), bins, sequence, profile=p) == {"strongest": None, "earliest": None}

    for bad in (replace(p, c_srs=14), replace(p, nfft=1024), replace(p, cp_samples=72),
                replace(p, rb_count=52), replace(p, first_bin=-257), replace(p, comb_offset=0.5)):
        with np.testing.assert_raises(ValueError):
            reference(bad)
    with np.testing.assert_raises_regex(ValueError, "CP window"):
        receive(bins, sequence, [(35.75, 1)], 0.25, None, rng, profile=p)
    with np.testing.assert_raises_regex(ValueError, "comb delay period"):
        estimate(iq, bins, sequence, search=(0, 256), profile=p)
    with np.testing.assert_raises_regex(ValueError, "useful symbol"):
        estimate(iq[:-1], bins, sequence, profile=p)
    with np.testing.assert_raises_regex(ValueError, "comb"):
        estimate(iq, *reference(), profile=p)
    with np.testing.assert_raises_regex(ValueError, "comb"):
        receive(bins, np.zeros_like(sequence), [], 0, None, rng, profile=p)


def main():
    check_lab_profile()
    bins, sequence = reference()
    assert len(bins) == 312 and bins[0] == -312 and bins[-1] == 310
    assert np.all(np.diff(bins) == 2)
    np.testing.assert_allclose(sequence[[0, 1, 311]], [1, np.exp(-2j * np.pi * 251 / 311), 1])

    rng = np.random.default_rng(1)
    delay, clock = 17.4, 2.25
    # Direct time-domain synthesis at displaced sample times, independent of the channel FFT path.
    time = np.arange(PROFILE.nfft) - delay - clock
    reference_iq = np.exp(2j * np.pi * np.outer(time, bins) / PROFILE.nfft) @ sequence / np.sqrt(PROFILE.nfft)
    iq = receive(bins, sequence, [(delay, 1)], clock, None, rng)
    np.testing.assert_allclose(iq, reference_iq, atol=2e-12)
    for result in estimate(reference_iq, bins, sequence).values():
        assert abs(result - (delay + clock)) < 0.001
    try:
        estimate(iq, bins, sequence, search=(0, 512))
    except ValueError:
        pass
    else:
        raise AssertionError("accepted both ends of the same comb delay period")
    noise = rng.standard_normal(PROFILE.nfft) + 1j * rng.standard_normal(PROFILE.nfft)
    assert estimate(noise, bins, sequence) == {"strongest": None, "earliest": None}

    results = simulate(24, 20261204)["scenarios"]
    assert results["ideal"]["tdoa_error"]["earliest"]["raw"]["pooled"]["rmse_ns"] < 0.01
    clock = results["awgn_and_clocks"]["tdoa_error"]["earliest"]
    assert clock["calibrated"]["pooled"]["valid"] == 48
    assert clock["raw"]["pooled"]["rmse_ns"] > 60
    assert clock["calibrated"]["pooled"]["rmse_ns"] < 2
    echoes = results["separated_echo"]["tdoa_error"]
    assert echoes["strongest"]["calibrated"]["pooled"]["rmse_ns"] > 50
    assert echoes["earliest"]["calibrated"]["pooled"]["rmse_ns"] < 8


if __name__ == "__main__":
    main()
