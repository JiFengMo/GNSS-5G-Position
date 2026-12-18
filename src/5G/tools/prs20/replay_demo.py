"""Run the 48 RB offline comparison on deterministic synthetic IQ and SSB times."""
import argparse
import json
from pathlib import Path

if __package__:
    from . import estimate, paired_delay, power_metrics, replay_view
    from .test_estimate import fixture
else:
    import estimate
    import paired_delay
    import power_metrics
    import replay_view
    from test_estimate import fixture


def demo(out):
    session = "synthetic-prs20"
    # Cut inside the first SSB-to-PRS interval and cross the SFN wrap.
    iq, schedule, first = fixture(48, (.125, .25, -.5, .125, -.25, .375), first=30_720_000)
    cut = 54812
    iq = iq[cut:]
    observations = []
    for i, row in enumerate(schedule):
        sample = row["ssb_sample"] - cut
        row["ssb_sample"] = None if i in (0, 2) else sample
        if row["ssb_sample"] is not None:
            observations.append(dict(epoch=session, status="matched", tx_status="ok", pci=0,
                                     half_frame=0, ssb_index=0, sfn=row["sfn"],
                                     tx_rate_hz=str(estimate.FS), raw_delay_ns=254e9/estimate.FS,
                                     tx_tick=row["tx_prs_cp_tick"]-estimate.PREDICT))
    # A searched but empty fifth window must remain rejected in all three modes.
    start = schedule[4]["ssb_sample"] + estimate.PREDICT
    iq[start:start+estimate.SPAN] = 0
    out.mkdir(parents=True, exist_ok=False)
    methods, _, alignment = power_metrics.analyze_methods(
        iq, schedule, estimate.FS, first+cut, out/"metrics", tx_fs=estimate.FS,
        session=session, backfill=True)
    summary = dict(schema="prs20-replay-v1", offline=True, synthetic=True, calibrated=False,
                   session=session, tx_gain_db=None, rx_gain_db=None, pps_ticks=None,
                   alignment=alignment, methods=paired_delay.write_reports(methods, observations, session))
    with (out/"summary.json").open("x", encoding="utf8") as f:
        json.dump(summary, f, indent=2, allow_nan=False)
    replay_view.write_view([out], out/"index.html")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True, help="new output directory")
    args = parser.parse_args()
    demo(args.out)
    print("Synthetic replay:", args.out/"index.html")
