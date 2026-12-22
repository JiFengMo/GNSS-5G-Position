"""Same-frame PRS minus measured SSB delay for one verified 20/40 MHz replay."""
import json
import math
from pathlib import Path

if __package__:
    from . import estimate
else:
    import estimate


def _delay(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("expected finite raw delay in ns")
    return value


def summarize(report, observations, session):
    """Caller verifies the PRS source, controls and original SSB pair records.

    A predicted ssb_sample is never evidence of an SSB measurement. Both
    marginal statistics and the differences use the exact same paired subset.
    """
    if not session or report.get("session", session) != session:
        raise ValueError("wrong PRS session")
    profile = estimate._profile(report.get("rb", 48))
    estimate._rate(report["tx_hz"], profile.fs)
    schedule = estimate._schedule(report["windows"], profile.period)
    first_sfn, _, first_tick = schedule[0]
    measured = {}
    for obs in observations:
        if (obs["epoch"] != session or obs["status"] != "matched" or obs["tx_status"] != "ok"
                or (obs["pci"], obs["half_frame"], obs["ssb_index"]) != (0, 0, 0)
                or obs["tx_rate_hz"] != report["tx_hz"]):
            raise ValueError("wrong SSB session, status or profile")
        tick = obs["tx_tick"]
        if isinstance(tick, str) and tick.isascii() and tick.isdecimal():
            tick = int(tick)
        prs_tick = estimate._uint(tick) + profile.predict
        # Check the grid even for extra SSBs beyond the PRS recording edges.
        offset, remainder = divmod(prs_tick - first_tick, profile.period)
        if remainder or estimate._uint(obs["sfn"]) != (first_sfn + 2*offset) % 1024:
            raise ValueError("inconsistent SSB tick or SFN")
        if prs_tick in measured:
            raise ValueError("duplicate SSB transmission")
        measured[prs_tick] = _delay(obs["raw_delay_ns"])

    windows = []
    valid = 0
    for (sfn, _, tick), w in zip(schedule, report["windows"]):
        if w["status"] != "ok":
            continue
        valid += 1
        prs = _delay(w["raw_ns"])
        if tick in measured:
            ssb = measured[tick]
            windows.append(dict(sfn=sfn, tx_prs_cp_tick=tick, tx_ssb_cp_tick=tick-profile.predict,
                                prs_ns=prs, ssb_ns=ssb, delta_ns=prs-ssb))
    if valid != report["valid"]:
        raise ValueError("incorrect PRS detection count")
    return dict(session=session, paired=len(windows), unpaired_prs=valid-len(windows), windows=windows,
                **{k: estimate.stats([w[k] for w in windows]) for k in ("prs_ns", "ssb_ns", "delta_ns")})


def write_reports(methods, observations, session):
    """Pair each estimator output with the same SSB evidence, leaving its report intact."""
    results = {}
    for name, method in methods.items():
        if not method["controls_ok"] or method["session"] != session:
            raise ValueError(f"{name} failed negative controls or session check")
        path = Path(method["report"])
        report = json.loads(path.read_text(encoding="utf8"))
        paired = summarize(report, observations, session)
        with path.with_name("paired-delay.json").open("x", encoding="utf8") as f:
            json.dump(paired, f, indent=2, allow_nan=False)
            f.write("\n")
        results[name] = dict(method, paired_delay={k:v for k,v in paired.items() if k != "windows"})
    return results
