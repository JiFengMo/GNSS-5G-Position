"""Read-only cross-check of a ToA Lab pair. No discovery, SSH or radio actions."""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess

from recording import Recording, ensure, no_duplicates, number, read_json, sha256


def signed(v):
    ensure(type(v) is int or (type(v) is str and re.fullmatch(r"0|-?[1-9]\d*", v)), "invalid signed tick")
    ensure(-(1 << 63) < int(v) < (1 << 63), "signed tick out of range")
    return int(v)


def integer_offset(before, during, after, rate_a, rate_b):
    """Return the unique A minus B whole second shift, or None.

    Use integers, including at rollover and for unrelated master rates. Allow
    one timestamp tick of resolution per clock. Never round a propagation time.
    """
    a, b, c, ra, rb = map(number, (before, during, after, rate_a, rate_b))
    if not (1_000_000 <= ra <= 100_000_000 and 1_000_000 <= rb <= 100_000_000
            and 0 < 5 * (c-a) < ra):
        return None
    denominator = ra * rb
    lower = a * rb - b * ra - ra - rb
    upper = c * rb - b * ra + ra + rb
    left = -(-lower // denominator)
    right = upper // denominator
    return left if left == right else None


def file(root, name):
    ensure(name and Path(name).name == name and "/" not in name and "\\" not in name, "unexpected file name")
    path = root / name
    ensure(path.is_file() and not path.is_symlink() and path.resolve().parent == root,
           "missing or indirect file " + name)
    return path


def events(path, keep):
    """Ignore high-rate progress reports, but check JSON parsing and order."""
    with path.open("rb") as stream:
        for i, line in enumerate(stream):
            obj = json.loads(line, object_pairs_hook=no_duplicates)
            ensure(isinstance(obj.get("type"), str), f"missing event type on line {i+1}")
            if obj["type"] in keep:
                yield obj


def unique(rows, kind, side=None):
    found = [r for r in rows if r["type"] == kind and r.get("side") == side]
    ensure(len(found) == 1, f"missing or duplicated {kind} for {side}")
    return found[0]


def native_check(program, directory):
    """Use only the operator-supplied verifier, never an executable path from the trial."""
    exe = Path(program).resolve(strict=True)
    env = os.environ.copy()
    if "_PYI_APPLICATION_HOME_DIR" in env and os.name == "posix":
        env["LD_LIBRARY_PATH"] = env.get("LD_LIBRARY_PATH_ORIG","")
        if not env["LD_LIBRARY_PATH"]:
            env.pop("LD_LIBRARY_PATH")
    need = subprocess.run([str(exe), "verify", str(directory)], stdin=subprocess.DEVNULL, env=env,
                          capture_output=True, timeout=300)
    ensure(need.returncode == 0, "TX verification failed: " + need.stdout.decode("utf-8", "replace")[:500])
    r = json.loads(need.stdout)
    ensure(r["type"] == "verified" and r["direction"] == "tx", "invalid native result")
    return r


@dataclass(frozen=True)
class Endpoint:
    path: Path
    plan: dict
    capture: dict
    journal: list
    digest: str

    @classmethod
    def load(cls, path, role):
        d = Path(path).resolve(strict=True)
        meta = file(d, "capture.json")
        identity = sha256(meta)
        c = read_json(meta)
        p = read_json(file(d, "plan.json"))
        ensure(p["schema"] == "toa-lab-plan/v1" and c["schema"] == "toa-lab-capture/v1"
               and p["role"] == role and p["direction"] in ("rx", "tx")
               and all(p[k] == c[k] for k in ("run_id", "link_id", "direction", "source")),
               f"{role} identity mismatch")
        ensure(all(re.fullmatch("[0-9a-f]{32}", p[k]) for k in ("run_id", "link_id")),
               f"{role} invalid trial identifier")
        ensure(c["released"] is True and c["state"] in ("failed", "stopped", "completed"),
               f"{role} missing release receipt or state")
        ensure(p["physical"] is (p["source"] in ("uhd", "oai")), "physical flag")
        log = list(events(file(d, "events.jsonl"),
                   {"opening", "pps", "stamp", "armed", "gain_transition", "released", "ending",
                    "tx_drained", "lock_failure", "health", "gain_interval", "transport_closed", "marker"}))
        ready = unique(log, "opening")
        ensure(all(ready[k] == p[k] for k in ("run_id","link_id","direction","source","physical"))
               and unique(log, "ending")["state"] == c["state"] and unique(log, "released")["closed"] is True,
               "inconsistent journal boundaries")
        ensure(len([e for e in log if e["type"] == "gain_transition"]) == c["gain_changes"],
               "gain trace mismatch")
        marked = [e for e in log if e["type"] == "marker"]
        ensure(len(marked) == c.get("marker_count", 0) == len({e["id"] for e in marked}) and
               all(e["link_id"] == p["link_id"] and e["run_id"] == p["run_id"] for e in marked),
               "marker trace mismatch")
        actual = c["readback"]
        t = p["template"]
        ensure(t["ticks_per_sample"] == 1 and t["sample_rate_hz"] == t["master_clock_hz"]
               and abs(actual["actual_rate_hz"]-t["sample_rate_hz"]) < .5
               and abs(actual["master_clock_hz"]-t["master_clock_hz"]) < .5, "5G clock mismatch")
        if p["physical"]:
            ensure(actual["physical"] and actual["clock_source"] == actual["time_source"] == "external"
                   and actual["ref_locked"] and actual["lo_locked"] and actual["serial"] == p["serial"],
                   "unconfirmed external clock or device")
            labelled = [e for e in log if e["type"] == "pps" and e["labelled"]]
            ensure([e["index"] for e in labelled] == [0, 1, 2], "missing labelled PPS evidence")
            ticks = [number(e["edge_tick"]) for e in labelled]
            rate = t["master_clock_hz"]
            ensure(all(abs(signed(e["label_error_ticks"])) <= 1 and
                       abs(ticks[i]-(10+i)*rate) <= 2 for i, e in enumerate(labelled))
                   and all(abs(b-a-rate) <= 1 for a, b in zip(ticks, ticks[1:])), "PPS evidence mismatch")
            ensure(not any(e["type"] == "lock_failure" or
                           (e["type"] == "health" and not (e["ref_locked"] and e["lo_locked"]))
                           for e in log), "reference or LO unlocked")
            if p.get("usb_transport") == "winusb-raw":
                usb = unique(log, "transport_closed")["usb"]
                ensure(all(usb[k] is True for k in ("requested","confirmed","received"))
                       and usb["libusb_sha256"] == actual["usb"]["libusb_sha256"], "unverified transport")
        return cls(d, p, c, log, identity)

    def unchanged(self):
        ensure(sha256(file(self.path, "capture.json")) == self.digest, "capture manifest changed")


def signal_rows(tx):
    with file(tx.path, "tx.csv").open(encoding="utf-8", newline="") as f:
        for index, row in enumerate(csv.DictReader(f)):
            ensure(number(row["index"]) == index, "invalid TX sequence")
            yield row


class Pair:
    """A pair with attributable raw data. Stopped pairs stay diagnostic-only."""

    def __init__(self, pair_dir, base_dir, terminal_dir, capture):
        self.path = Path(pair_dir).resolve(strict=True)
        self.digest = sha256(file(self.path, "pair.json"))
        doc = self.doc = read_json(file(self.path, "pair.json"))
        ensure(doc["schema"] == "toa-lab-pair-result/v1" and doc["released"] is True and
               doc["state"] in ("completed","stopped","failed") and
               {doc["tx_role"], doc["rx_role"]} == {"base","terminal"}, "invalid pair or release")
        self.link = doc["link_id"]
        self.rate = number(doc["sample_rate_hz"])
        self.physical = doc["physical"]
        self.offset = signed(doc["rx_minus_tx_s"])
        self.start = number(doc["tx_tick"])
        self.delta = self.rate * self.offset
        self.profile = doc["profile"]
        self.srs = self.profile.startswith("srs")
        self.prs = self.profile.startswith("prs")
        self.completed = doc["state"] == "completed"
        ensure((doc["tx_role"] == "terminal") == self.srs and
               re.fullmatch(r"(?:ssb|prs|srs)(?:20|40)", self.profile), "incorrect roles")
        ensure(self.start % self.rate == 0 and
               number(doc["rx_tick"]) == self.start + self.delta - self.rate*2//5, "scheduled start mismatch")
        self.sides = {"base": Endpoint.load(base_dir, "base"), "terminal": Endpoint.load(terminal_dir, "terminal")}
        self.rx = self.sides[doc["rx_role"]]
        self.tx = self.sides[doc["tx_role"]]
        self.template = self.rx.plan["template"]
        self.duration = doc["duration_s"]
        self.expected = round(self.duration * 50)
        ensure(1 <= self.expected <= 86400*50 and abs(self.duration*50-self.expected) < 1e-8,
               "invalid pair duration")
        ensure(self.tx.plan["run_id"] != self.rx.plan["run_id"] and
               self.tx.plan["template"] == self.template and self.template["id"] == self.profile
               and self.template["sample_rate_hz"] == self.rate, "mixed recordings")
        if self.physical:
            ensure(self.tx.plan["serial"] != self.rx.plan["serial"], "same physical device in both roles")
        el = file(self.path, "pair-events.jsonl")
        ensure(sha256(el) == doc["events_sha256"], "changed pair events")
        rows = list(events(el, {"pair_opening", "stamp", "bracket", "schedule", "armed", "primed",
                                "receiving", "pair_started", "peer_exit", "result", "pair_ending", "tx_drained"}))
        ensure(unique(rows, "pair_opening")["link_id"] == self.link and
               unique(rows, "pair_ending")["state"] == doc["state"] and
               unique(rows, "pair_ending")["released"] is True, "changed pair boundaries")
        self._cross_check("rx", self.rx, rows)
        self._cross_check("tx", self.tx, rows)
        self._witness(rows)
        self._transmit(capture)
        self.record = Recording(self.rx.path)
        ensure(self.record.manifest == self.rx.capture and self.record.plan == self.rx.plan and
               number(self.rx.capture["first_tick"]) == number(doc["first_rx_tick"]) ==
               number(unique(rows, "receiving", doc["rx_role"])["first_tick"]), "incorrect first RX sample")
        ensure(self.rx.capture["full_coverage"] is doc[doc["rx_role"]]["full_coverage"], "coverage mismatch")
        self.unchanged()

    def _cross_check(self, direction, side, rows):
        o, m, p = side.plan, side.capture, self.doc
        role = p[direction+"_role"]
        claim = p[role]
        ensure(o["link_id"] == self.link and o["direction"] == direction and
               o["physical"] is self.physical and o["clock_mode"] == p["clock_mode"] and
               o["template_sha256"] == p["template_sha256"] and
               all(claim[k] == o[k] for k in ("run_id", "role", "source", "direction")) and
               all(claim[k] == m[k] for k in ("released", "state", "files")) and claim["exited"] is True,
               "mismatched role, trial or clock")
        ensure(abs(o["duration_s"]-self.duration-(.55 if direction == "rx" else 0.)) < 1e-8 and
               number(o["target_samples"]) == round(o["duration_s"]*self.rate), "duration mismatch")
        src = ("oai" if direction == "tx" and not self.srs else "uhd") if self.physical else "sim"
        ensure(o["source"] == src, "different source")
        planned = p[direction+"_tick"]
        ensure(unique(side.journal, "armed")["first_tick"] == planned ==
               unique(rows,"armed",role)["first_tick"], "start command mismatch")
        result = unique(rows,"result",role)
        if "capture_sha256" in claim or "capture_sha256" in result:
            ensure(claim.get("capture_sha256")==result.get("capture_sha256")==side.digest,
                   "capture receipt differs from controller digest")
        ensure(all(k in result and result[k] == v for k,v in m.items() if k != "parts")
               and result.get("part_count",0) == len(m.get("parts",[])), "result differs from terminal record")
        exit_info = unique(rows, "peer_exit",role)
        ensure(exit_info["normal"] is True and exit_info["got_result"] is True and exit_info["released"] is True
               and exit_info["exit_code"] == (2 if m["state"] == "failed" else 0), "unclean endpoint exit")
        if self.completed:
            ensure(m["state"] == "completed", "false completion claim")
        if direction == "tx" and m["state"] == "completed":
            for row in (unique(side.journal,"tx_drained"), unique(rows,"tx_drained",role)):
                ensure(row["accepted"] == row["acknowledged"] == m["acknowledged_bursts"],
                       "unconfirmed burst sequence")

    def _witness(self, rows):
        doc = self.doc
        schedule = unique(rows, "schedule")
        ensure(all(schedule[k] == doc[k] for k in ("rx_tick","tx_tick","tx_role")) and
               signed(schedule["offset_s"]) == self.offset, "pair schedule modified")
        rx, tx = doc["rx_role"], doc["tx_role"]
        priming = unique(rows, "primed", rx)
        ensure(priming["continuous"] and rows.index(unique(rows, "receiving", rx)) <
               rows.index(priming) < rows.index(unique(rows, "armed", tx)), "RX was not primed before TX")
        if not self.physical:
            ensure(self.offset == 0 and not doc["witnesses"] and schedule["clock_evidence"] == "simulated",
                   "simulation has claimed physical timing")
            return
        ensure(schedule["clock_evidence"] == "pps_and_roundtrip" and len(doc["witnesses"]) == 7,
               "incomplete clock evidence")
        # After scheduling, the terminal may receive further requests while
        # establishing a separate GNSS link. Only the pre-launch set is used.
        pre = rows[:rows.index(schedule)]
        stamps = [e for e in pre if e["type"] in ("stamp","bracket")]
        ensure(len(stamps) == 28 and all(0 <= number(e["after_ns"])-number(e["before_ns"]) < 600_000_000
                                         for e in stamps if e["type"] == "stamp"), "invalid clock query")
        origin = {}
        for side, endpoint in self.sides.items():
            for row in endpoint.journal:
                if row["type"] == "stamp":
                    key = (side, row["id"])
                    ensure(key not in origin, "reused stamp id")
                    origin[key] = row
        seen = set()
        for index, w in enumerate(doc["witnesses"]):
            group = stamps[4*index:4*(index+1)]
            ensure(w["index"] == index and w["type"] == "bracket" and w["valid"] is True and
                   all(group[-1].get(k) == v for k,v in w.items()), "different witness record")
            for row, endpoint, field in zip(group[:3], (rx,tx,rx), ("rx_before","tx","rx_after")):
                key = (endpoint, row["id"])
                ensure(row["type"] == "stamp" and row["side"] == endpoint and key in origin
                       and row["tick"] == w[field] and key not in seen and
                       all(row[k] == origin[key][k] for k in ("tick", "before_ns","after_ns")),
                       "stamp absent from the original journal")
                seen.add(key)
            off = integer_offset(w["rx_before"], w["tx"], w["rx_after"], self.rate, self.rate)
            ensure(off is not None and off == self.offset == signed(w["rx_minus_tx_s"]),
                   "inconsistent whole-second association")
        gate = unique(self.rx.journal, "gain_interval")
        ensure(number(gate["first_tick"]) == self.start+self.delta and
               number(gate["end_tick_exclusive"]) == self.start+self.delta+number(self.tx.plan["target_samples"]),
               "RX observation interval mismatch")

    def _transmit(self, program):
        m = self.tx.capture
        verify = native_check(program, self.tx.path)
        ensure(all(verify[k] == m[k] for k in ("state","source","run_id")), "incorrect TX verification")
        kinds = ("srs",) if self.srs else ("ssb","prs") if self.prs else ("ssb",)
        nr = self.template["nr"]
        period, slot = self.rate//50, self.rate//2000
        first = read_json(file(self.tx.path,"oai.json"))["first_sfn"] if self.tx.plan["oai_cycle"] else 0
        count = 0
        for row in signal_rows(self.tx):
            seq, j = divmod(count, len(kinds))
            kind = kinds[j]
            n = {"ssb":0,"prs":3,"srs":8}[kind]
            start = self.start + seq*period + n*slot
            cp = nr["ssb_cp"] if kind == "ssb" else self.template["pilot"]["cp_offset"]
            ensure(row["signal"] == kind and number(row["slot"]) == n and
                   number(row["sfn"]) == (first+2*seq) % 1024 and
                   number(row["start_tick"]) == start and number(row["cp_tick"]) == start + cp,
                   f"TX schedule differs at event {count}")
            if self.completed:
                ensure(number(row["ack_code"]) == 1 and row["planned_samples"] == row["sent_samples"],
                       "missing burst acknowledgement")
            count += 1
        ensure(count == verify["events"] == m["signal_events"] and count <= self.expected*len(kinds)
               and (not self.completed or count == self.expected*len(kinds)), "transmission length mismatch")
        self.confirmed = verify["acknowledged"]
        self.event_count = count

    def unchanged(self):
        self.tx.unchanged()
        self.rx.unchanged()
        ensure(sha256(file(self.path, "pair.json")) == self.digest, "pair manifest changed")

    def summary(self):
        return dict(schema="toa-lab-pair-audit/v1", profile=self.profile, link_id=self.link,
                    physical=self.physical, state=self.doc["state"], released=self.doc["released"],
                    full_coverage=self.rx.capture["full_coverage"], segments=len(self.record.segments),
                    samples=self.record.count, tx_acknowledged=self.confirmed,
                    events=self.event_count, planned_periods=self.expected, rx_minus_tx_s=self.offset,
                    clock_mode=self.doc["clock_mode"], whole_seconds_verified=self.physical,
                    reference="external_pps" if self.physical else "simulation",
                    calibration_applied=False, pair_sha256=self.digest,
                    captures={k: dict(sha256=v.digest, run_id=v.plan["run_id"], state=v.capture["state"])
                              for k, v in self.sides.items()})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("pair", type=Path)
    p.add_argument("base", type=Path)
    p.add_argument("terminal", type=Path)
    p.add_argument("--capture", type=Path, default=Path(__file__).resolve().parents[2]/"bin"/
                   ("toa-capture.exe" if os.name == "nt" else "toa-capture"))
    args = p.parse_args()
    result = Pair(args.pair, args.base, args.terminal, args.capture)
    print(json.dumps(result.summary(), indent=2))


if __name__ == "__main__":
    main()
