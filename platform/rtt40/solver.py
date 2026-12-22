"""Offline four-timestamp solution. Only reads two self-contained endpoint records."""
from __future__ import annotations

from collections import Counter
import csv
from statistics import median, pstdev

from common import (CP, PERIOD, PRE, RATE, RX, check, integer, new_folder, number,
                    save, sha)
from marker import decode
from pilots import estimate
from records import Endpoint, utc

METRES_PER_NS = 0.299792458


def observations(local, peer):
    role = local.p["role"]
    signal = RX[role]
    for i, (event, iq) in enumerate(local.blocks()):
        row = dict(role=role, index=i, signal=signal, tx_cp_tick=event["tx_cp_tick"],
                   tx_ack=event["ack"], rx_first_tick=event["rx_first_tick"],
                   status="rx_gap", searched=False, peer_index=None, offset_samples=None,
                   rx_tick=None, rx_frac=None, grid_ns=None, quality=None,
                   coarse_quality=None, wrong_id_quality=None)
        if event["gap"]:
            yield row
            continue
        obs = estimate(signal, iq, PRE)
        row.update(searched=True, **{k: obs[k] for k in
                   ("offset_samples", "quality", "coarse_quality", "wrong_id_quality")})
        if not obs["ok"]:
            row["status"] = obs["reason"]
            yield row
            continue
        delta = obs["offset_samples"]
        tick = event["rx_first_tick"] + PRE + round(delta)
        frac = delta - round(delta)
        grid = local.clock["origin_tick"] + i*PERIOD + CP[signal]
        row.update(rx_tick=tick, rx_frac=frac, grid_ns=(tick-grid+frac)*1e9/local.rate)
        j, why = decode(iq, delta, peer.key)
        if j is not None and j >= peer.count:
            why = "tag_out_of_range"
        row.update(peer_index=j, status=why or "ok")
        yield row


def join_offset(bs, ue):
    """All decoded labels must agree. Never choose by nearest time or distance."""
    offsets = Counter()
    for records, sign in ((bs, 1), (ue, -1)):
        for r in records:
            if r["status"] == "ok":
                offsets[sign*(r["index"]-r["peer_index"])] += 1
            if r["status"] in ("tag_out_of_range", "foreign_transmitter"):
                return None, "inconsistent_identity"
    if not offsets:
        return None, "unresolved"
    if len(offsets) != 1:
        return None, "ambiguous"
    offset = next(iter(offsets))
    if offset % (RATE // PERIOD):
        return None, "off_pps_grid"
    return offset, "ok"


def pair(base, term, b, u):
    """Subtract integer local ticks first, preserving fractional samples."""
    t1, t3 = b["tx_cp_tick"], u["tx_cp_tick"]
    t2, f2, t4, f4 = u["rx_tick"], u["rx_frac"], b["rx_tick"], b["rx_frac"]
    bs_ns = ((t4 - t1) + f4) * 1e9 / base.rate
    ue_ns = ((t3 - t2) - f2) * 1e9 / term.rate
    rtt = bs_ns - ue_ns
    return dict(t1_tick=t1, t2_tick=t2, t2_frac=f2, t3_tick=t3, t4_tick=t4, t4_frac=f4,
                base_elapsed_ns=bs_ns, terminal_turnaround_ns=ue_ns, rtt_ns=rtt,
                raw_m=rtt*METRES_PER_NS/2)


def windows(base, term, bs, ue, offset, issue):
    for i, b in enumerate(bs):
        row = dict(base_index=i, terminal_index=None, status=issue, searched=False,
                   ul_status=b["status"], dl_status=None, ul_grid_ns=b["grid_ns"], dl_grid_ns=None,
                   ul_quality=b["quality"], dl_quality=None, t1_tick=None, t2_tick=None,
                   t2_frac=None, t3_tick=None, t4_tick=None, t4_frac=None, base_elapsed_ns=None,
                   terminal_turnaround_ns=None, rtt_ns=None, raw_m=None, calibrated_m=None)
        if offset is None:
            yield row
            continue
        j = i - offset
        if not 0 <= j < len(ue):
            row["status"] = "outside_overlap"
            yield row
            continue
        u = ue[j]
        row.update(terminal_index=j, dl_status=u["status"], dl_grid_ns=u["grid_ns"],
                   dl_quality=u["quality"], searched=b["searched"] and u["searched"])
        reasons = []
        for obs, other, link in ((b, j, "ul"), (u, i, "dl")):
            if obs["status"] != "ok":
                reasons.append(link+"_"+obs["status"])
            elif obs["peer_index"] != other:
                reasons.append(link+"_not_mutual")
        if not b["tx_ack"]:
            reasons.append("base_no_ack")
        if not u["tx_ack"]:
            reasons.append("terminal_no_ack")
        if reasons:
            row["status"] = "+".join(reasons)
        else:
            row.update(pair(base, term, b, u))
        yield row


def calibrate(rows, reference):
    """Optional same-session reference, specified in base cycle numbers."""
    if reference is None:
        return None
    first, count, metres = reference
    integer(first, 0, len(rows)-1, "reference start")
    integer(count, 1, len(rows)-first, "reference count")
    number(metres, 0, 1e6, "reference distance")
    ref = rows[first:first+count]
    check(all(r["status"] == "ok" for r in ref), "reference must have complete valid coverage")
    zero = median(r["rtt_ns"] for r in ref)
    for r in rows:
        if r["status"] == "ok":
            r["calibrated_m"] = metres + (r["rtt_ns"] - zero)*METRES_PER_NS/2
    return dict(first=first, count=count, metres=metres, median_rtt_ns=zero)


def write_csv(path, rows):
    with path.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def solve(base_path, terminal_path, out, reference=None):
    base = Endpoint(base_path, "base")
    term = Endpoint(terminal_path, "terminal")
    a, b = base.p, term.p
    check(a["trial"] == b["trial"] and a["physical"] == b["physical"] and
          a["run_id"] != b["run_id"] and base.clock["serial"] != term.clock["serial"],
          "incompatible trial, source or endpoint")
    if not a["physical"]:
        check(a.get("simulation_id") and a["simulation_id"] == b.get("simulation_id"),
              "different simulations")
    bs = list(observations(base, term))
    ue = list(observations(term, base))
    offset, status = join_offset(bs, ue)
    rows = list(windows(base, term, bs, ue, offset, status))
    valid = [r for r in rows if r["status"] == "ok"]
    times = [r["rtt_ns"] for r in valid]
    if status == "ok" and not valid:
        status = "no_valid_pairs"
    calibration = calibrate(rows, reference)
    summary = dict(schema="toa-rtt40/report-v1", trial=a["trial"], physical=a["physical"],
                   status=status, planned=len(bs), terminal_planned=len(ue),
                   offset_cycles=offset, overlap=sum(r["terminal_index"] is not None for r in rows),
                   searched=sum(r["searched"] for r in rows), valid=len(valid),
                   reasons=dict(Counter(r["status"] for r in rows)),
                   base_seal=base.seal, terminal_seal=term.seal,
                   base_rate_hz=base.rate, terminal_rate_hz=term.rate,
                   calibration=calibration, median_rtt_ns=median(times) if times else None,
                   std_rtt_ns=pstdev(times) if times else None,
                   median_raw_m=median(r["raw_m"] for r in valid) if times else None,
                   median_calibrated_m=median(r["calibrated_m"] for r in valid) if calibration else None)
    for role, obs in (("base", bs), ("terminal", ue)):
        summary[role+"_rx"] = dict(searched=sum(r["searched"] for r in obs),
                                    reasons=dict(Counter(r["status"] for r in obs)))
    base.verify()
    term.verify()
    dest = new_folder(out)
    write_csv(dest/"observations.csv", bs+ue)
    write_csv(dest/"windows.csv", rows)
    save(dest/"report.json", summary)
    files = {f: sha(dest/f) for f in ("report.json", "windows.csv", "observations.csv")}
    save(dest/"rtt-result.json", dict(schema="toa-rtt40/result-v1", files=files, at=utc()))
    return summary
