"""Align independent GNSS reductions of exactly the same continuous IQ segments."""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter,defaultdict
from dataclasses import dataclass
from fractions import Fraction
import math
from pathlib import Path

from artifacts import atomic_line,ensure,lines,read_json,verify
import b1c_analysis
import l1_analysis

FAMILIES = {b1c_analysis.SCHEMA:"b1c",l1_analysis.SCHEMA:"l1"}


@dataclass(frozen=True)
class Source:
    path: Path
    schema: str
    digest: str
    info: dict
    meta: dict

    @property
    def epochs(self):
        return self.path/"C/epochs.jsonl"

    @property
    def family(self):
        return FAMILIES[self.schema]

    def check(self):
        verify(self.path,self.schema,checksum=self.digest)


def source(path):
    schema = read_json(path/"receipt.json")["schema"]
    ensure(schema in FAMILIES,"expected a sealed B1C or GPS/Galileo analysis")
    digest = verify(path,schema)
    meta = read_json(path/"receipt.json")["provenance"]
    report = read_json(path/"C/report.json")
    ensure(report["navigation"]=="decoded_from_iq" and report["schema"]==
           "toa-internal-"+FAMILIES[schema]+"-observations/v1","incorrect GNSS observation format")
    return Source(path,schema,digest,report,meta)


def time_grid(src):
    grid = defaultdict(list)
    last_sample = last_segment = -1
    i = 0
    for row in lines(src.epochs):
        sol = row["solution"]
        index = sol["file_sample"]
        seg = sol["segment"]
        tick = sol["device_tick"]
        ensure(type(seg) is int and seg>=0 and type(tick) is int and type(index) is int and index>last_sample
               and seg>=last_segment and (not grid[seg] or tick>grid[seg][-1][0]),"non-monotone epoch grid")
        grid[seg].append((tick,i))
        last_sample,last_segment = index,seg
        i += 1
    ensure(i==src.info["epochs"],"inconsistent GNSS epoch count")
    return grid


def nearest(group,tick,limit):
    if not group:
        return None,"no_shared_segment"
    k = bisect_left(group,(tick,-1))
    choices = sorted((abs(t-tick),t,i) for t,i in group[max(k-1,0):k+1])
    if choices[0][0]>limit:
        return None,"outside_tolerance"
    if len(choices)>1 and choices[0][0]==choices[1][0]:
        return None,"ambiguous"
    return choices[0][1:],"candidate"


def associate(primary,secondary,max_ms,log):
    ensure(primary.family!=secondary.family and
           primary.meta["input_sha256"]==secondary.meta["input_sha256"] and
           all(primary.info[k]==secondary.info[k] for k in
               ("run_id","link_id","sample_rate_hz","master_clock_hz","profile","center_hz",
                "source","physical","full_coverage")),"two distinct decoders of the very same IQ are required")
    hz = Fraction(str(primary.info["master_clock_hz"]))
    limit = Fraction(str(max_ms))*hz/1000
    left,right = time_grid(primary),time_grid(secondary)
    matched = {}
    tally = Counter()
    with log.open("x",encoding="utf8",newline="\n") as f:
        for seg,group in right.items():
            for tick,idx in group:
                match,status = nearest(left.get(seg),tick,limit)
                detail = dict(segment=seg,secondary=idx,secondary_tick=tick)
                if match:
                    t,i = match
                    opposite,reason = nearest(group,t,limit)
                    detail.update(primary=i,primary_tick=t,delta_ms=float((tick-t)*1000/hz))
                    if opposite==(tick,idx):
                        ensure(i not in matched,"secondary GNSS reuse")
                        detail["secondary_family"] = secondary.family
                        matched[i] = detail
                        status = "matched"
                    else:
                        status = "ambiguous" if reason=="ambiguous" else "not_reciprocal"
                tally[status] += 1
                atomic_line(f,dict(status=status,**detail))
    indices = [v["secondary"] for _,v in sorted(matched.items())]
    ensure(all(x<y for x,y in zip(indices,indices[1:])),"secondary time order")
    return matched,dict(primary=primary.family,secondary=secondary.family,max_dt_ms=max_ms,
                        policy="reciprocal_nearest_no_reuse",secondary_status=dict(tally),
                        primary_epochs=primary.info["epochs"],primary_only=primary.info["epochs"]-len(matched),
                        max_abs_dt_ms=max((abs(x["delta_ms"]) for x in matched.values()),default=None))


def aligned(primary,secondary,matched):
    # Stream both full epoch journals. Do not keep satellite states for a long
    # recording in memory. Unmatched secondary rows remain in their original C.
    rows = iter(lines(secondary.epochs)) if secondary else iter(())
    pos = -1
    for i,first in enumerate(lines(primary.epochs)):
        selected = [(primary.family,first)]
        assoc = matched.get(i)
        if assoc is not None:
            ensure(pos<assoc["secondary"],"nonmonotone observation reuse")
            while pos<assoc["secondary"]:
                second = next(rows,None)
                pos += 1
            ensure(second and first["solution"]["device_tick"]==assoc["primary_tick"] and
                   second["solution"]["device_tick"]==assoc["secondary_tick"] and
                   first["solution"]["segment"]==second["solution"]["segment"]==assoc["segment"],
                   "GNSS timestamp changed after association")
            selected.append((secondary.family,second))
        yield i,selected,assoc


def l1_range(row,ref,use_tropo):
    # Keep the broadcast code bias, ionosphere and optionally the saved
    # troposphere from the unmasked receiver. Recompute rotation at the ENU
    # origin, so a blocked satellite cannot pass a position in this column.
    sat = row["satellite_ecef_m"]
    ensure(row["used"] and row["status"]=="used" and len(sat)==3 and math.hypot(*sat)>1e7,
           "unsupported GPS/Galileo measurement")
    p = row["pseudorange_m"]+l1_analysis.C*(row["satellite_clock_s"]-row["group_delay_s"])
    p -= row["ionosphere_m"] + (row["troposphere_m"] if use_tropo else 0.)
    p -= l1_analysis.OMEGA/l1_analysis.C*(sat[0]*ref.xyz[1]-sat[1]*ref.xyz[0])
    ensure(math.isfinite(p) and p>0,"invalid corrected GPS/Galileo pseudorange")
    return ref.to_enu(sat),float(p)


def measurements(selected,ref,spec,correction,module):
    obs,omitted,exclusions = [],[],[]
    for kind,source_row in selected:
        sol = source_row["solution"]
        exclusions.extend(source_row.get("exclusions",[]))
        for r in source_row["observations"]:
            if kind=="b1c":
                ident = "C%02d"%r["prn"]
                if r.get("raw_pseudorange_m") is None or not math.isfinite(r["raw_pseudorange_m"]):
                    omitted.append(dict(id=ident,reason="no_pseudorange"))
                    continue
                if spec["apply_tropo"] and r.get("troposphere_m") is None:
                    omitted.append(dict(id=ident,reason="missing_saved_tropo"))
                    continue
                q = module.satellite(r,int(sol["absolute_sample"]),ref.xyz,spec["apply_tropo"],spec["sat_sigma_m"])
                pos,value = ref.to_enu(q[2:5]),q[5]+correction
            else:
                ident = r["sat"]
                if not r["used"]:
                    omitted.append(dict(id=ident,reason=r["status"]))
                    continue
                pos,value = l1_range(r,ref,spec["apply_tropo"])
            a = math.degrees(math.atan2(pos[0],pos[1]))%360
            e = math.degrees(math.atan2(pos[2],math.hypot(*pos[:2])))
            obs.append(dict(id=ident,enu=pos.tolist(),azimuth_deg=a,elevation_deg=e,range_m=value))
    return obs,omitted,exclusions


def clocks(src):
    """B1C's local oscillator includes each previous clock update, even
    when the corresponding row did not match the primary time grid."""
    if not src or src.family!="b1c":
        return {}
    shifts = {}
    prev = -1
    for row in lines(src.epochs):
        s = row["solution"]
        if s["segment"]!=prev:
            offset = 0.
            prev = s["segment"]
        shifts[s["file_sample"]] = offset
        if s["valid"]:
            change = s["clock_correction_m"]
            ensure(math.isfinite(change) and abs(change)<=1e9,"invalid prior clock correction")
            offset += change
    return shifts
