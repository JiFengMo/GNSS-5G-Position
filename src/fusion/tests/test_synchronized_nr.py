"""One calibrated range. Analytic geometry independent of the C implementation."""
from pathlib import Path
import math
import tempfile
from test_nr_bias_prior import make_row, solve, XYZ, SAT, prior, close

SYNC = "--synchronized-nr"


def verify(work):
    sat = [make_row(v, i+1, 0, 7, 1) for i, v in enumerate(
        [(SAT,0,0),(-SAT,0,0),(0,SAT,0),(0,-SAT,0),(0,0,SAT),(0,0,-SAT)])]
    for source in (1, 2):
        ground = make_row((0,0,-200), 10, source, 0, 1)
        rows = sat[:3]+[ground]
        for flags in ([], ["--huber-sigma", "0"]):
            a = solve(work, rows, SYNC, *flags)
            close(math.dist(a["ecef_m"], XYZ), 0)
            close(a["nr_clock_bias_m"], 0)
            close(a["bds_clock_bias_m"], 7)
            close(a["residual_rms_m"], 0)
            assert a["model"] == "synchronized_nr" and a["used_observations"] == 4
        solve(work, rows, expected=4)
        solve(work, rows, SYNC, *prior(0,1), expected=2)
        solve(work, rows+[ground], SYNC, expected=4)
        solve(work, rows+[sat[0]], SYNC, expected=4)
        solve(work, sat[:2]+[ground], SYNC, expected=4)
        solve(work, sat[:3]+[make_row((200,0,0),10,source,0,1)], SYNC, expected=4)
        solve(work, sat+[make_row((0,0,0),10,source,100,1)], SYNC, expected=4)
        solve(work, sat+[(1,*ground[1:])], SYNC, expected=4)
    solve(work, sat, SYNC, expected=4)
    # Two opposing satellites have combined X precision 2. The transverse
    # range curvature is negligible at this scale. A gross NR outlier must
    # have markedly less effect on the robust solution than on plain WLS.
    args = ["--huber-sigma","0"]
    for sigma in (0.05, 1, 5, 250):
        y = make_row((-200,0,0),10,1,2,math.hypot(1,sigma))
        a = solve(work, sat+[y], SYNC, *args)
        b = solve(work, sat+[make_row((-200,0,0),10,1,12,1)], *prior(10,sigma), *args)
        close(a["ecef_m"][0]-XYZ[0], 2/(1+2*(1+sigma**2)))
        close(math.dist(a["ecef_m"], b["ecef_m"]), 0)
        close(a["bds_clock_bias_m"], b["bds_clock_bias_m"])
    bad = sat+[make_row((-200,0,0),10,1,60,1)]
    plain = solve(work,bad,SYNC,*args)
    robust = solve(work,bad,SYNC)
    close(plain["ecef_m"][0]-XYZ[0],20,1e-4)
    close(robust["ecef_m"][0]-XYZ[0],1.5,1e-3)
    print("PASS M1, SSB/PRS, four M3 comparisons, Huber: 20 -> 1.5 m synthetic X shift")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        verify(Path(tmp))
