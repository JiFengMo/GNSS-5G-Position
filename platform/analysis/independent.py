"""Independent-start 5G analysis. No controller timestamps or prior distances.

This never infers that station files belong together from their dates. The
operator must select the two records of the same experiment. The direct PBCH
path assumes the stated isolated link with an unbroken PPS reference. Reused
or simultaneous transmitters with identical PCI and payload are inseparable.
"""
from __future__ import annotations

import math
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
import re

from artifacts import atomic_line, ensure, lines, read_json, save_new, sha256
from audit import Endpoint, Pair, signal_rows, unique
from recording import Recording, number
from downlink import tick


def solutions(rx, sfn, cp, first, rate, count):
    """Solve time and SFN modulo the 20 ms scheduling grid without a nearest-hit search.

    q = n + 50*offset,  2*n == sfn - first (mod 1024). The candidates for n are
    n0 + 512*k, with k == 21*(q-n0)/2 (mod 25). The next simultaneous solution
    is 12800 periods / 256 integer seconds later. Bounds are the actual TX log.
    """
    step = rate//50
    q = round((rx-cp)/step)
    if abs(rx-cp-q*step) >= rate//1000:
        return None, "outside_slot_tolerance"
    if (sfn-first)%2:
        return None, "different_frame_parity"
    n0 = ((sfn-first)//2)%512
    if (q-n0)%2:
        return None, "inconsistent_grid"
    n = n0 + 512*(21*((q-n0)//2)%25)
    if n >= count:
        return None, "no_tx_with_this_identity"
    return ((q-n)//50, (count-1-n)//12800+1, q), ""


def anchors(p, source, out):
    """Intersect all directly decoded, compatible PBCH constraints.

    The output of the decoder includes every rejected observation. A prior
    decode never establishes a new pairing. Ambiguity never goes to a vote.
    """
    row0 = next(signal_rows(p.tx), None)
    first = int(row0["sfn"]) if row0 else 0
    cp = p.start+p.template["nr"]["ssb_cp"]
    periods = (p.event_count + int(p.prs))//(1+int(p.prs))
    factor = p.rate//15_360_000
    tally = Counter()
    high = low = q0 = None
    distinct = conflict = False
    with (out/"anchors.jsonl").open("x",encoding="utf8",newline="\n") as f:
        for index, obj in enumerate(lines(Path(source)/"observations.jsonl")):
            row = obj["observation"]
            rx = tick(row, factor)
            loc = p.record.locate(math.floor(rx))
            result = None
            sfn = number(row["sfn"])
            ensure(0 <= sfn < 1024, "invalid PBCH frame number")
            if row["source"] not in ("search","track"):
                why = "not_direct"
            elif row["epoch"] != p.link or not row["pci"] == row["half_frame"] == row["ssb_index"] == "0":
                why = "different_identity"
            elif not loc or loc[0].index != obj["segment"]:
                why = "ambiguous_rx_time"
            else:
                result, why = solutions(rx, sfn, cp, first, p.rate, periods)
                if why in ("inconsistent_grid","no_tx_with_this_identity"):
                    conflict = True
            note = dict(observation=index, sfn=sfn, status=why or "anchor")
            if result is not None:
                hi, count, q = result
                lo = hi-256*(count-1)
                note.update(first_s=lo, step_s=256, count=count)
                if high is None:
                    high, low, q0 = hi, lo, q
                else:
                    distinct |= q != q0
                    conflict |= bool((high-hi)%256)
                    high,low = min(high,hi),max(low,lo)
                    conflict |= high < low
            tally[note["status"]] += 1
            atomic_line(f,note)
    values = [] if conflict or high is None else list(range(low,high+1,256))
    return dict(counts=dict(tally), candidates_s=values, independent_occasions=distinct,
                conflict=conflict, tolerance_ms=1, period_s=256)


def interval(accepted_slots, start_slot, sent):
    """Bound integer offset using *positive* SRS observations only.

    Each distinct RX grid index m requires 0 <= m - start_slot - 50*s < sent.
    A unique solution must survive dropping any one positive detection.
    Non-detections place no constraint, including outside recorded samples.
    """
    ensure(sent>0,"empty TX schedule")
    low = high = last = None
    nlow = nhigh = anchors_used = 0
    for slot in accepted_slots:
        ensure(last is None or slot>last,"nonunique or reversed SRS observation")
        last = slot
        anchors_used += 1
        q = slot-start_slot
        a,b = -((sent-1-q)//50),q//50
        if low is None or low<a:
            low,nlow = a,0
        if high is None or high>b:
            high,nhigh = b,0
        nlow += int(low==a)
        nhigh += int(high==b)
    feasible = 0 if low is None else max(0,high-low+1)
    return dict(anchors=anchors_used,lowest_s=low,highest_s=high,count=feasible,
                support_low=nlow,support_high=nhigh,robust_unique=feasible==1 and min(nlow,nhigh)>=2,
                conflict=bool(anchors_used and not feasible))


def srs_anchors(p, out, notify):
    """Search the entire RX grid, independent of TX onset and record length.

    The index is derived from the configured slot, symbol and RX tick, never
    from host timestamps, the first detected peak or an expected distance.
    """
    from measurement import detect_ul, srs
    nr,pilot = p.template["nr"],p.template["pilot"]
    ensure(pilot["id"]==84 and pilot["slot"]==8 and nr["period_samples"]==p.rate//50
           and srs.profile(p.template["rb"])["fs"]==p.rate,"unexpected SRS grid")
    period = p.rate//50
    cp = nr["slot_samples"]*pilot["slot"]+pilot["cp_offset"]
    stub = SimpleNamespace(record=p.record,template=p.template,delta=0)
    counts = Counter()
    def found(f):
        for seg in p.record.segments:
            first = -((cp-seg.first_tick)//period)
            end = -((cp-seg.end_tick)//period)
            for slot in range(first,end):
                tick0 = slot*period+cp
                if slot%25==0:
                    notify("srs_grid",seg.sample+tick0-seg.first_tick,p.record.count)
                seq = [dict(cp_tick=tick0)]
                primary = detect_ul(stub,seq,0,84,False)
                other = detect_ul(stub,seq,0,85,False)
                odd = detect_ul(stub,seq,p.rate//100,84,False)
                false = other["status"]=="ok" or odd["status"]=="ok"
                counts["controls_triggered"] += int(false)
                counts["searched"] += 1
                counts["controls_missing"] += int(other["status"]=="edge" or odd["status"]=="edge")
                counts["detected"] += int(primary["status"]=="ok")
                valid = primary["status"]=="ok" and other["status"]==odd["status"]=="rejected"
                atomic_line(f,dict(segment=seg.index,index=slot,nominal_rx_tick=tick0,
                                  identity=primary,wrong_id=other,odd_frame=odd,anchor=valid))
                if valid:
                    yield slot
    if not p.record.chronological:
        return dict(conflict=True,reason="nonmonotone_rx")
    with (out/"srs-grid.jsonl").open("x",encoding="utf8",newline="\n") as f:
        result = interval(found(f),p.start//period,p.expected)
    result.update(counts=dict(counts))
    if counts["controls_triggered"]:
        result.update(conflict=True,reason="blind_negative_control")
    return result


def edge_offset(p, path):
    """Read independently logged PPS edge labels. No inferred UTC or F8 times.

    The two time instruments must apply the same integer epoch. Matching
    measured edge ticks, trial IDs and immutable log exports is checkable
    here. Whether the instruments are really aligned is a field prerequisite.
    """
    data = read_json(path)
    ensure(data["schema"]=="toa-reference-edges/v1" and data["clock_mode"]==p.rx.plan["clock_mode"]
           and type(data["epoch"]) is str and data["epoch"].strip()
           and data["physical"] is p.physical, "invalid reference evidence")
    bias = {}
    for role,side in (("rx",p.rx),("tx",p.tx)):
        ext = data[role]
        ensure(ext["run_id"]==side.plan["run_id"] and ext["capture_sha256"]==side.digest
               and type(ext["instrument"]) is str and ext["instrument"].strip(),
               "instrument report from different trial")
        labelled = {number(e["edge_tick"]) for e in side.journal if e["type"]=="pps" and e["labelled"]}
        known = set()
        for item in ext["edges"]:
            edge = number(item["device_tick"])
            t = number(item["reference_second"])
            ensure(edge in labelled and edge not in known, "PPS edge absent or repeated")
            delta = (edge+p.rate//2)//p.rate - t
            ensure(bias.setdefault(role,delta) == delta, "reference second jump")
            known.add(edge)
        ensure(len(known)>=2, "two externally numbered PPS edges required per clock")
    return bias["rx"]-bias["tx"]


class Independent:
    """Expose the same verified measurement inputs as a network Pair.

    Acquisition link IDs may differ. The decoder always uses the receiver's
    own ID. The TX record keeps its original ID, never rewritten in place.
    """
    def __init__(self, base, terminal, capture):
        self.sides = {"base":Endpoint.load(base,"base"),"terminal":Endpoint.load(terminal,"terminal")}
        self.rx = self.sides["terminal"] if self.sides["terminal"].plan["direction"]=="rx" else self.sides["base"]
        self.tx = self.sides["base"] if self.rx is self.sides["terminal"] else self.sides["terminal"]
        a, b = self.rx.plan, self.tx.plan
        self.link = a["link_id"]
        self.template = a["template"]
        self.rate = number(self.template["sample_rate_hz"])
        self.profile = self.template["id"]
        self.srs, self.prs = self.profile.startswith("srs"), self.profile.startswith("prs")
        self.physical = a["physical"]
        self.start = number(unique(self.tx.journal,"armed")["first_tick"])
        self.duration = b["duration_s"]
        self.expected = round(self.duration*50)
        ensure(re.fullmatch(r"(?:ssb|prs|srs)(?:20|40)", self.profile)
               and self.rate in (30720000,46080000) and self.start%self.rate == 0
               and self.template == b["template"] and a["template_sha256"]==b["template_sha256"]
               and self.srs == (b["role"]=="terminal") and b["direction"]=="tx" and a["direction"]=="rx"
               and a["run_id"] != b["run_id"] and a["clock_mode"]==b["clock_mode"]
               and self.physical is b["physical"], "incompatible records")
        ensure(0 < self.expected <= 86400*50 and abs(self.duration*50-self.expected)<1e-8
               and number(b["target_samples"])==self.expected*(self.rate//50), "incorrect TX duration")
        if self.physical:
            ensure(a["serial"] != b["serial"] and a["source"]=="uhd"
                   and b["source"]==("uhd" if self.srs else "oai"), "invalid physical sources")
        else:
            ensure(a["source"] == b["source"] == "sim", "simulation needs two simulation inputs")
        self.completed = self.tx.capture["state"] == "completed"
        Pair._transmit(self,capture)
        if self.completed:
            drained = unique(self.tx.journal,"tx_drained")
            ensure(drained["accepted"]==drained["acknowledged"]==self.confirmed, "missing TX drain")
        self.record = Recording(self.rx.path)
        ensure(self.record.plan==a and self.record.manifest==self.rx.capture, "inconsistent RX recording")
        self.completed &= self.rx.capture["state"]=="completed"
        self.offset = self.delta = self.digest = None
        self.mapping = dict(status="pending")
        self.unchanged()

    def resolve(self, decoded, out, reference=None, notify=lambda *_:None):
        out = Path(out)
        dl = None if self.srs else anchors(self, decoded, out)
        ext = edge_offset(self,reference) if reference else None
        ul = srs_anchors(self,out,notify) if self.srs else None
        mapping = dict(pbch=dl, srs_grid=ul, reference_offset_s=ext, status="unresolved",
                       model="integer_seconds_external_pps", source="none",
                       tx_link_id=self.tx.plan["link_id"], rx_link_id=self.link,
                       group="shared_link_id" if self.link==self.tx.plan["link_id"] else "operator_selected")
        offset = None
        if self.tx.capture["state"] != "completed":
            mapping.update(status="incomplete_tx")
        elif dl and (dl["conflict"] or (ext is not None and dl["candidates_s"] and ext not in dl["candidates_s"])):
            mapping.update(status="conflict")
        elif ul and (ul["conflict"] or (ext is not None and ul["anchors"] and
                                       not ul["lowest_s"]<=ext<=ul["highest_s"])):
            mapping.update(status="conflict")
        elif ext is not None:
            offset = ext
            mapping.update(source="external_edge_records")
        elif dl and dl["independent_occasions"] and len(dl["candidates_s"])==1:
            offset = dl["candidates_s"][0]
            mapping.update(source="direct_pbch")
        elif self.srs and ul["robust_unique"]:
            offset = ul["lowest_s"]
            mapping.update(source="srs_grid_and_extent")
        elif self.srs:
            mapping.update(status="ambiguous" if ul["count"]>1 else "periodic_srs")
        elif len(dl["candidates_s"])>1:
            mapping.update(status="ambiguous")
        else:
            mapping.update(status="insufficient_pbch")
        if offset is not None:
            cells = sum(self.record.locate(number(r["cp_tick"])+offset*self.rate) is not None
                        for r in signal_rows(self.tx))
            mapping.update(covered_nominal_events=cells)
            if cells:
                self.offset = offset
                self.delta = offset*self.rate
                mapping.update(status="resolved",rx_minus_tx_s=offset)
            else:
                mapping.update(status="no_overlap")
        self.mapping = mapping
        save_new(out/"mapping.json",mapping)
        self.digest = sha256(out/"mapping.json")
        return self.offset is not None

    def unchanged(self):
        self.rx.unchanged()
        self.tx.unchanged()

    def summary(self):
        return dict(schema="toa-independent-5g/v1", link_id=self.link, profile=self.profile,
                    physical=self.physical, state="completed" if self.completed else "partial",
                    released=True, full_coverage=self.rx.capture["full_coverage"],
                    segments=len(self.record.segments), samples=self.record.count,
                    tx_acknowledged=self.confirmed, events=self.event_count,
                    planned_periods=self.expected, rx_minus_tx_s=self.offset, mapping=self.mapping,
                    clock_mode=self.rx.plan["clock_mode"],
                    whole_seconds_verified=self.physical and self.offset is not None,
                    calibration_applied=False, mapping_sha256=self.digest,
                    captures={k:dict(sha256=v.digest,run_id=v.plan["run_id"],state=v.capture["state"])
                              for k,v in self.sides.items()})
