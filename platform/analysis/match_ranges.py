"""Private replay association. Time and recorded sample coverage only, never residual minimization."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from fractions import Fraction
from pathlib import Path

from artifacts import ensure, lines, read_json, verify, sha256, atomic_line, save_new
from audit import Pair
from recording import Recording
from timeline import timeline
from calibration import RANGES, Trial, finite, read_model
from independent import Independent


def axis(sample, spans, starts, side):
    i = bisect_right(starts,sample)-1
    if i>=0 and sample<spans[i][side]["stop"]:
        return i
    return None


def timegrid(record, epochs, spans):
    sat_axis = defaultdict(list)
    starts = [s["gnss"]["sample"] for s in spans]
    previous = -1
    for i,row in enumerate(epochs):
        sample = row["file_sample"]
        tick = row["device_tick"]
        seg = record.segments[row["segment"]]
        ensure(sample>previous and seg.sample<=sample<seg.stop and tick==seg.tick_at(sample),
               "GNSS epoch does not belong to the associated capture")
        previous = sample
        j = axis(sample,spans,starts,"gnss")
        if j is not None:
            ensure(spans[j]["gnss"]["segment"]==seg.index, "GNSS time span mismatch")
            sat_axis[j].append((Fraction(tick,record.rate*record.tps),i))
    return sat_axis


def choose(row, event_time, grid, tolerance):
    """Map one event to one nearest epoch. Ties and uncovered events are ineligible."""
    if not grid:
        return "no_gnss_epoch"
    i = bisect_left(grid,(event_time,))
    closest = sorted((abs(t-event_time),j,event_time-t) for t,j in grid[max(0,i-1):i+1])
    distance,index,delta = closest[0]
    row.update(nearest_epoch=index,delta_ms=float(delta*1000))
    if distance>tolerance:
        return "outside_tolerance"
    if len(closest)>1 and distance==closest[1][0]:
        return "ambiguous_epoch"
    return delta


def match_rows(rows, info, tac, grid, limit, save):
    """Select the closest eligible observation per epoch with no reuse.

    The matching window is usually narrower than half the GNSS epoch. Keep
    the intervening 5G samples with explicit status, including rejected ones.
    """
    spans = tac["sample_overlaps"]
    offset = tac["gnss_minus_terminal_s"]
    ul = info["series"].startswith("srs.")
    rate = info["rate_hz"]
    starts = [a["five_g_rx"]["sample"] for a in spans]
    best = {}
    tied = set()
    previous = None
    total = 0
    tally = Counter()

    def log(row,reason):
        tally[reason] += 1
        save(dict(**row,association=reason))

    for r in rows:
        total += 1
        record = dict(index=r["index"],periods=r["periods"],measurement=r["status"],
                      calibration=r["calibration_status"],range_m=r.get("range_m"),
                      file_sample=r.get("file_sample"),segment=r.get("segment"))
        if r["calibration_status"]!="applied":
            log(record,"no_calibrated_range")
            continue
        ensure(r["status"]=="ok" and finite(r["range_m"]), "unexpected calibrated event")
        sample = r["file_sample"]
        j = axis(sample,spans,starts,"five_g_rx")
        if j is None:
            log(record,"no_shared_coverage")
            continue
        ensure(spans[j]["five_g_rx"]["segment"]==r["segment"],"5G time span mismatch")
        # The user terminal transmits SRS, receives SSB/PRS. Five-period SRS
        # is tagged at its central burst. The PPS tick grid is nominal.
        t = Fraction(r["tx_cp_tick"]) if ul else Fraction(r["rx_tick"])+Fraction(str(r["rx_frac"]))
        t = t/rate+offset
        ensure(previous is None or t>previous,"5G times are not chronological")
        previous = t
        record.update(terminal_event="tx_cp" if ul else "rx",gnss_axis_s=str(t))
        span = spans[j]
        if not (int(span["gnss_axis_start"])<=t*span["units_per_second"]<int(span["gnss_axis_stop"])):
            log(record,"outside_shared_interval")
            continue
        delta = choose(record,t,grid.get(j,[]),limit)
        if isinstance(delta,str):
            log(record,delta)
            continue
        k = record["nearest_epoch"]
        distance = abs(delta)
        if k in best:
            old,old_row = best[k]
            if old<distance:
                log(record,"farther")
                continue
            if old==distance:
                log(record,"ambiguous_5g")
                tied.add(k)
                continue
            log(old_row,"ambiguous_5g" if k in tied else "farther")
        tied.discard(k)
        best[k] = distance,record
    found = {}
    for epoch,(_,row) in sorted(best.items()):
        if epoch in tied:
            log(row,"ambiguous_5g")
            continue
        log(row,"matched")
        found[epoch] = row
    ensure(sum(tally.values())==total==info["rows"], "incomplete matching audit")
    return found,dict(tally)


def active_trial(paths, capture, report):
    t = Trial(paths["result"],report["series"],report["metric"])
    ensure(t.physical and t.complete and t.info()==report["trial"] and
           t.data["rate_hz"]==report["rate_hz"] and t.inputs["rx_minus_tx_s"]==report["rx_minus_tx_s"],
           "range source and original 5G trial disagree")
    base,terminal = paths["base"],paths["terminal"]
    if "pair" in paths:
        p = Pair(paths["pair"],base,terminal,capture)
    else:
        p = Independent(base,terminal,capture)
        mapping = read_json(t.root/"mapping.json")
        ensure(mapping["status"]=="resolved" and mapping["rx_minus_tx_s"]==t.inputs["rx_minus_tx_s"]
               and mapping["tx_link_id"]==p.tx.plan["link_id"] and mapping["rx_link_id"]==p.link,
               "unresolved independent recording")
        p.offset = mapping["rx_minus_tx_s"]
        p.delta = p.rate*p.offset
        p.mapping = mapping
        p.digest = sha256(t.root/"mapping.json")
    ensure(t.inputs==p.summary(), "different original pair, logs or mapping")
    return p,t


def associate(spec, root, paths, folder, capture, provenance, report, epochs, notify):
    ensure(capture is not None and report["physical"] and not report["diagnostic_only"],
           "physical association requires a complete physical GNSS recording and a trusted capture program")
    sat = Recording(paths["gnss_rx"])
    ensure(sat.plan["physical"] and sat.manifest_digest==provenance["input_sha256"]
           and report["run_id"]==sat.plan["run_id"] and
           report["master_clock_hz"]==sat.hz*sat.tps, "different GNSS source")
    limit = Fraction(str(spec["max_dt_ms"]))/1000
    ensure(0<=limit<1, "set a nonnegative matching window below 1000 ms")
    all_rows = {}
    audits = []
    folder.mkdir()
    for n,entry in enumerate(spec["ground"]):
        notify("audit",n,len(spec["ground"]))
        required = {"base","terminal","ranges","result","link","model"}
        ensure(required<=entry.keys()<=required|{"pair"}, "missing or unexpected 5G input")
        inp = {k:(root/entry[k]).resolve(strict=True) for k in entry}
        ranges = inp["ranges"]
        digest = verify(ranges,RANGES)
        r = read_json(ranges/"report.json")
        ensure(r["physical"] and not r["diagnostic_only"] and r["installation"]==spec["installation"]
               and r["series"]==spec["series"] and r["metric"]==spec["metric"] and
               r["using_training_trials"] is False, "5G source must be an independent calibrated field trial")
        model,check = read_model(inp["model"],r["model_sha256"])
        p,t = active_trial(inp,capture,r)
        receipt = read_json(ranges/"receipt.json")["provenance"]
        ensure(check==receipt["model_sha256"] and t.seal==receipt["source_sha256"]
               and model["setup"]==t.chain and model["installation"]==r["installation"]
               and model["series"]==t.series and model["metric"]==t.metric
               and not any(set(q["keys"])&t.ids for q in model["training"]),
               "model provenance mismatch or reused calibration trial")
        ensure(p.rx.plan["clock_mode"]==sat.plan["clock_mode"],"inconsistent clock mode")
        receipt = timeline(pair=p,satellite=sat,association=inp["link"])
        ensure(receipt["mapping_status"]=="overlap", "no verified simultaneous 5G and GNSS coverage")
        save_new(folder/("timeline-%04d.json"%n),receipt)
        grid = timegrid(sat,epochs,receipt["sample_overlaps"])
        with (folder/("events-%04d.jsonl"%n)).open("x",encoding="utf-8",newline="\n") as events:
            matched,tally = match_rows(lines(ranges/"ranges.jsonl"),r,receipt,grid,limit,lambda d:atomic_line(events,d))
        ensure(not (matched.keys() & all_rows.keys()), "multiple ground observations for an epoch")
        ensure(not any(q["link_id"]==p.link for q in audits), "repeated trial")
        all_rows.update({k:dict(**v,trial=n) for k,v in matched.items()})
        audits.append(dict(link_id=p.link,association=tally,trial=n,model_sha256=check,
                           ranges_sha256=digest,result_sha256=t.seal,link_sha256=receipt["time_link_sha256"]))
        verify(ranges,RANGES,checksum=digest)
        p.unchanged()
    sat.assert_unchanged()
    return all_rows,audits
