"""Separate a recorder's stop condition from coverage of a scientific observation."""
from __future__ import annotations


def disposition(rx):
    """Record the operator stop without promoting a failed/short programmed capture."""
    p,m = rx.plan,rx.manifest
    intact = bool(m["released"] and not m.get("error") and m["continuous"] and
                  rx.chronological and len(rx.segments)==1 and rx.count>0 and
                  not m["trailing_discontinuity"] and int(m["host_discarded_samples"])==0 and
                  int(m["known_lost_samples"])==0 and m["driver_discontinuities"]==0)
    normal_end = m["state"]=="completed" and m["full_coverage"]
    stopped = (m["state"]=="stopped" and p["duration_s"]==0 and int(p["target_samples"])==0 and
               p["source"] in ("uhd","sim"))
    return dict(state=m["state"],programmed_coverage=m["full_coverage"],continuous_and_released=intact,
                stopped_open_ended=stopped,eligible_interval=bool(intact and (normal_end or stopped)))


def assessed(p):
    rx = p.record
    result = disposition(rx)
    tx = p.tx.capture
    begin = p.start+p.delta
    end = begin+p.expected*(p.rate//50)
    overlap = any(s.first_tick<=begin<end<=s.end_tick for s in rx.segments)
    independent = hasattr(p,"mapping")
    mapping = getattr(p,"mapping",{})
    link = (mapping.get("status")=="resolved" and mapping.get("covered_nominal_events")==p.event_count
            if independent else p.completed)
    whole = bool(link and tx["state"]=="completed" and tx["released"] and
                 result["eligible_interval"] and overlap)
    result.update(tx_start_rx_tick=begin,tx_end_rx_tick_exclusive=end,tx_within_one_segment=overlap,
                  complete_experiment=whole,independent=independent)
    return result
