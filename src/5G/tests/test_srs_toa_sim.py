import importlib.util
from pathlib import Path
import sys

if importlib.util.find_spec("numpy") is None:
    print("SRS simulation test requires NumPy")
    sys.exit(77)

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from srs_toa_sim import PROFILE, estimate, receive, reference, simulate


def main():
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
