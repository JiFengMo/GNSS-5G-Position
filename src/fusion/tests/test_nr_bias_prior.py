"""Closed-form clock/position tests for one synthetic epoch. No RF input."""
import csv
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile

XYZ = (1115000, -4843000, 3987000)
SAT = 20_000_000


def make_row(offset, ident, source, clock, sigma):
    xyz = [a + b for a, b in zip(XYZ, offset)]
    return (420000000, source, ident, *xyz, math.hypot(*offset) + clock, sigma, 40, 1)


def solve(directory, rows, *args, expected=0):
    path = directory / "epoch.csv"
    with path.open("w", encoding="ascii", newline="") as stream:
        csv.writer(stream).writerows(rows)
    cmd = [str(Path(sys.argv[1]).resolve()), "--observations", str(path)]
    for axis, coord in zip("xyz", XYZ):
        cmd.extend(["--initial-" + axis, str(coord)])
    run = subprocess.run([*cmd, *args], text=True, capture_output=True, check=False)
    if run.returncode != expected:
        raise AssertionError((cmd, args, run.returncode, run.stdout, run.stderr))
    if expected:
        if run.stdout:
            raise AssertionError("failed solve printed a position")
        return
    return json.loads(run.stdout)


def close(actual, expected, atol=2e-6):
    if not math.isclose(actual, expected, abs_tol=atol, rel_tol=0):
        raise AssertionError((actual, expected, atol))


def prior(mean, sigma):
    return ["--nr-bias-prior-m", str(mean), "--nr-bias-sigma-m", str(sigma)]


def check_symmetric(directory):
    sat = []
    for axis in range(3):
        for sign in (-1, 1):
            p = [0, 0, 0]
            p[axis] = sign * SAT
            sat.append(make_row(p, len(sat), 0, 0, 2))
    # One or two collinear transmitters share the same true 12 m NR bias.
    nr = [make_row((-300, 0, 0), 11, 1, 12, 1), make_row((-600, 0, 0), 12, 2, 12, 1)]
    print("n_nr prior_sigma_m dx_m nr_bias_m residual_rms_m")
    for k in (1, 2):
        rows = sat + nr[:k]
        free = solve(directory, rows, "--huber-sigma", "0")
        close(free["ecef_m"][0], XYZ[0])
        close(free["nr_clock_bias_m"], 12)
        print(k, "free", free["ecef_m"][0] - XYZ[0], free["nr_clock_bias_m"], free["residual_rms_m"])
        for sigma in (0.01, 1, 10, 10000):
            # The 2 opposed X satellites have combined precision 2/2^2.
            # Eliminate ONE common Gaussian bias: effective variance 1/k + sigma^2.
            # The four cross-axis satellite terms are quadratic in dx and <1e-7 m.
            var = 1 / k + sigma**2
            dx = (12 - 10) / (1 + 0.5 * var)
            bias = 10 + (12 - 10 - dx) * sigma**2 / var
            result = solve(directory, rows, *prior(10, sigma), "--huber-sigma", "0")
            for value, target in zip(result["ecef_m"], (XYZ[0] + dx, XYZ[1], XYZ[2])):
                close(value, target)
            close(result["nr_clock_bias_m"], bias)
            close(result["used_observations"], len(rows), 0)
            rms = math.sqrt((2 * dx**2 + k * (12 - dx - bias)**2) / len(rows))
            close(result["residual_rms_m"], rms)
            print(k, sigma, round(result["ecef_m"][0] - XYZ[0], 6),
                  result["nr_clock_bias_m"], result["residual_rms_m"])
    for args in (["--nr-bias-prior-m", "0"], ["--nr-bias-sigma-m", "2"],
                 prior(0, 0), prior(0, -1), prior(0, "nan"), prior("inf", 2),
                 prior("bad", 1), prior(0, "1m"), ["--huber-sigma", "-1"]):
        solve(directory, sat + nr, *args, expected=2)
    solve(directory, sat, *prior(0, 2), expected=4)
    solve(directory, sat + [make_row((0, 0, 0), 1, 1, 12, 1)], *prior(0, 2), expected=4)
    solve(directory, sat + [make_row((-300, 0, 0), 1, 1, 12, 0)], *prior(0, 2), expected=4)
    shifted = (nr[0][0] + 1, *nr[0][1:])
    solve(directory, sat + [shifted], *prior(10, 1), expected=4)


def check_minimum_geometry(directory):
    # Three satellites and one free-bias NR range leave ECEF Z undetermined here.
    sat = [make_row(p, i, 0, 7, 1) for i, p in
           enumerate([(SAT, 0, 0), (-SAT, 0, 0), (0, SAT, 0)])]
    nr = make_row((0, 0, -200), 10, 1, -5, 1)
    solve(directory, sat + [nr], expected=4)
    fixed = solve(directory, sat + [nr], *prior(-5, 2))
    close(fixed["bds_clock_bias_m"], 7)
    close(fixed["nr_clock_bias_m"], -5)
    close(fixed["used_observations"], 4, 0)
    for value, target in zip(fixed["ecef_m"], XYZ):
        close(value, target)
    # A bad prior can bias the only vertical observation with zero residual.
    wrong = solve(directory, sat + [nr], *prior(-6, 2))
    close(wrong["ecef_m"][2], XYZ[2] + 1)
    close(wrong["residual_rms_m"], 0)
    print("prior_mean_m dz_m residual_rms_m")
    for mean, fit in [(-5, fixed), (-6, wrong)]:
        print(mean, fit["ecef_m"][2] - XYZ[2], fit["residual_rms_m"])
    flat = make_row((-200, 0, 0), 10, 1, -5, 1)
    solve(directory, sat + [flat], *prior(-5, 2), expected=4)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="fusion-wls-") as work:
        check_symmetric(Path(work))
        check_minimum_geometry(Path(work))
    print("Independent NR prior tests passed")
