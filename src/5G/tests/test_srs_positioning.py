import importlib.util
from dataclasses import asdict
import json
from pathlib import Path
import sys
import tempfile

if importlib.util.find_spec("numpy") is None:
    print("SRS positioning replay requires NumPy")
    sys.exit(77)

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from srs_positioning import Schedule, TdoaSolver, generate, replay, score
from srs_toa_sim import LAB_PROFILE


def main():
    # An independent, exact geometry check at the centre of a rectangle.
    solver = TdoaSolver([(0, 0), (60, 0), (60, 80), (0, 80)])
    np.testing.assert_allclose(solver.solve([0, 0, 0])["xy_m"], [30, 40], atol=1e-7)
    try:
        TdoaSolver([(0, 0), (30, 0), (60, 0), (90, 0)])
    except ValueError as exc:
        assert "non-collinear" in str(exc)
    else:
        raise AssertionError("accepted collinear TRPs")

    with tempfile.TemporaryDirectory(prefix="srs-position-test-") as temp:
        root = Path(temp)
        # A valid laboratory waveform must not silently inherit the legacy
        # 30.72 MS/s multi-TRP slot stride or clock conversion.
        mixed = root / "wrong-grid"
        with np.testing.assert_raises_regex(ValueError, "1024-point"):
            generate(mixed, "ideal", Schedule(epochs=1), seed=7, profile=LAB_PROFILE)
        assert not mixed.exists()
        ideal = root / "ideal"
        truth = generate(ideal, "ideal", Schedule(period_slots=4, offset_slots=2, epochs=3), seed=7)
        mixed.mkdir()
        meta = json.loads((ideal / "recording.json").read_text(encoding="utf-8"))
        meta["profile"] = asdict(LAB_PROFILE)
        (mixed / "recording.json").write_text(json.dumps(meta), encoding="utf-8")
        with np.testing.assert_raises_regex(ValueError, "1024-point"):
            replay(mixed)
        # The replay takes only IQ and recording metadata.
        (ideal / "truth.json").rename(root / "truth.json")
        report = replay(ideal)
        assert report["calibration"]["slot"] == 0
        assert [row["slot"] for row in report["epochs"]] == [2, 6, 10]
        assert report["epochs"][0]["fft_start_sample"] == 45056
        stats = score(report, truth)["earliest"]
        assert stats["position"]["valid"] == 3 and stats["position"]["max_m"] < 0.01, stats
        assert stats["tdoa"]["pooled"]["p95_abs_ns"] < 0.01, stats
        assert not any(truth["clipped_iq_components"].values())

        # Suppress one TRP's SRS at one epoch, with equal, valid file sizes.
        with (ideal / "trp1.c16").open("r+b") as file:
            file.seek(4 * 45056)
            file.write(bytes(4 * 1024))
        rows = replay(ideal)["epochs"]
        assert rows[0]["methods"]["earliest"]["status"] == "missing_srs"
        assert rows[0]["methods"]["earliest"]["missing_trps"] == ["trp1"]
        assert rows[1]["methods"]["earliest"]["status"] == "positioned"
        with (ideal / "trp2.c16").open("r+b") as file:
            file.seek(-4, 2)
            file.truncate()
        try:
            replay(ideal)
        except ValueError as exc:
            assert "IQ length" in str(exc)
        else:
            raise AssertionError("accepted a truncated TRP")

        drift = root / "drift"
        truth = generate(drift, "drift_fast", Schedule(epochs=9), seed=7)
        stats = score(replay(drift), truth)["earliest"]
        assert stats["position"]["valid"] == 9
        assert 20 < stats["first_path_budget_exceed_ms"] < 40, stats
        end = stats["epochs"][-1]
        # Check the sign and growth of each drift against its injected slope.
        slopes = np.array([80, -45, 115])
        np.testing.assert_allclose(end["tdoa_error_ns"], slopes * end["calibration_age_ms"] / 1000, atol=0.65)


if __name__ == "__main__":
    main()
