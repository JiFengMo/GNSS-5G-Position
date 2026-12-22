"""Read and verify ToA Lab sc16 recordings. No radio or analysis dependencies.

Sample numbers are zero-based indices into the data that actually reached
disk. Device ticks can advance across an interval with no stored samples.
Contiguous segments, not file boundaries, determine where a window may lie.
"""
from __future__ import annotations
import bisect
import csv
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from typing import Iterator

import numpy as np


def ensure(condition, message):
    if not condition:
        raise ValueError(message)


def number(value):
    ensure(type(value) is int or (isinstance(value, str) and re.fullmatch(r"0|[1-9][0-9]*", value)),
           f"invalid index {value!r}")
    value = int(value)
    ensure(0 <= value < 2**63, "index out of range")
    return value


def sha256(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def no_duplicates(pairs):
    obj = dict(pairs)
    ensure(len(obj) == len(pairs), "duplicate field in JSON")
    return obj


def read_json(path):
    def reject(value):
        raise ValueError(f"nonfinite JSON constant {value}")
    return json.loads(Path(path).read_bytes(), object_pairs_hook=no_duplicates, parse_constant=reject)


def save_new(path, data):
    with Path(path).open("x", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")


@dataclass(frozen=True)
class Segment:
    index: int
    sample: int
    count: int
    first_tick: int
    ticks_per_sample: int
    lost_before: int | None

    @property
    def end_tick(self):
        return self.first_tick + self.count * self.ticks_per_sample

    @property
    def stop(self):
        return self.sample + self.count

    def tick_at(self, sample):
        ensure(self.sample <= sample < self.stop, "sample not in this segment")
        return self.first_tick + (sample - self.sample) * self.ticks_per_sample


class Recording:
    """Only manifests with verified lengths, block continuity and hashes.

    This intentionally accepts an interrupted recording with a valid prefix.
    Preserve state, full_coverage and trailing flags in downstream reports.
    A missing manifest or an inconsistent file is a validation failure.
    """

    def __init__(self, folder):
        self.path = Path(folder).resolve(strict=True)
        self.manifest = read_json(self.file("capture.json"))
        self.plan = read_json(self.file("plan.json"))
        self.manifest_digest = sha256(self.file("capture.json"))
        m, p = self.manifest, self.plan
        ensure(m["schema"] == "toa-lab-capture/v1" and p["schema"] == "toa-lab-plan/v1", "unknown schema")
        ensure(p["direction"] == m["direction"] == "rx" and m["source"] in ("sim", "file", "uhd"),
               "expected a receive recording")
        ensure(m["state"] in ("completed", "stopped", "failed"), "invalid completion state")
        ensure(all(p[k] == m[k] for k in ("run_id", "link_id", "source")), "recording identity mismatch")
        ensure(all(re.fullmatch("[a-f0-9]{32}", p[k]) for k in ("run_id", "link_id")), "invalid identifier")
        ensure(p["physical"] is (m["source"] == "uhd"), "inconsistent data source")
        required = {"events.jsonl", "gain.csv", "plan.json", "blocks.csv"}
        ensure(required <= set(m["files"]) <= required | {"transport.csv", "levels.csv"}, "invalid sidecars")
        ensure(("level_windows" in m) == ("levels.csv" in m["files"]), "missing level trace")
        ensure(not p["physical"] or "transport.csv" in m["files"], "missing transport log")
        for name, checksum in m["files"].items():
            ensure(sha256(self.file(name)) == checksum, f"modified metadata {name}")
        t = self.template = p["template"]
        self.tps = number(t["ticks_per_sample"])
        self.rate = number(t["sample_rate_hz"])
        ensure(t["format"] == "sc16_le" and self.rate > 0 and self.tps > 0 and
               self.rate * self.tps == number(t["master_clock_hz"]), "invalid IQ format or clock ratio")
        self.hz = float(m["readback"]["actual_rate_hz"])
        self.center = float(m["readback"]["center_hz"] if p["physical"] else t["rx_center_hz"])
        ensure(abs(self.hz - self.rate) < .5 and abs(self.center - t["rx_center_hz"]) <= 1.,
               "inconsistent rate or center frequency")
        self.count = number(m["samples"])
        ensure(self.count > 0 and self.count == number(m["persisted_samples"]), "empty or unwritten samples")
        self.starts, self.parts = [], []
        total = 0
        for i, part in enumerate(m["parts"]):
            name = part["file"]
            ensure(name == f"iq-{i:06d}.c16" and total == number(part["first_sample"]), "incorrect volume sequence")
            f = self.file(name)
            length = number(part["bytes"])
            ensure(0 < length == f.stat().st_size and length % 4 == 0 and sha256(f) == part["sha256"],
                   f"changed or incomplete IQ in {name}")
            self.starts.append(total)
            self.parts.append(f)
            total += length // 4
        ensure(total == self.count, "recorded sample count mismatch")
        ensure(set(self.path.glob("iq-*.c16")) == set(self.parts), "unindexed IQ file")
        self.starts.append(total)
        self.segments = self._segments()
        self._bases = [s.sample for s in self.segments]
        self.chronological = all(a.end_tick <= b.first_tick for a, b in zip(self.segments, self.segments[1:]))
        self._ticks = [s.first_tick for s in self.segments]
        if "level_windows" in m:
            self._check_levels()
        self.assert_unchanged()

    def file(self, name):
        path = self.path / name
        ensure(path.is_file() and not path.is_symlink() and path.resolve().parent == self.path,
               f"missing or indirect recording file {name}")
        return path

    def assert_unchanged(self):
        ensure(self.manifest_digest == sha256(self.file("capture.json")), "recording manifest changed")

    def blocks(self):
        with self.file("blocks.csv").open(newline="", encoding="ascii") as f:
            reader = csv.reader(f)
            ensure(next(reader, []) == "row,part,offset_bytes,sample,count,first_tick,segment".split(","),
                   "unrecognized block index")
            for row in reader:
                ensure(len(row) == 7, "malformed block row")
                yield tuple(map(number, row))

    def _check_levels(self):
        sample = rows = clips = peak = 0
        with self.file("levels.csv").open(newline="", encoding="ascii") as stream:
            for row in csv.DictReader(stream):
                n = number(row["count"])
                ensure(number(row["window"]) == rows and number(row["sample"]) == sample and
                       0 < n <= self.count-sample, "invalid level window")
                seg = self.segments[bisect.bisect_right(self._bases, sample)-1]
                tick = seg.tick_at(sample)
                ensure(number(row["first_tick"]) == tick and sample+n <= seg.stop and
                       number(row["end_tick_exclusive"]) == tick+n*self.tps, "levels cross gap")
                clipped = number(row["clipped_components"])
                ensure(clipped <= 2*n and abs(float(row["clip_ratio"])-clipped/(2*n)) < 1e-14,
                       "invalid clip count")
                peak = max(peak, number(row["peak"]))
                clips += clipped
                sample += n
                rows += 1
        m = self.manifest
        ensure(sample == self.count and rows == number(m["level_windows"]) and
               peak == m["levels"]["peak"] and clips == m["levels"]["clipped_components"],
               "inconsistent signal levels")

    def _segments(self):
        segs = []
        m = self.manifest
        start = expected = number(m["first_tick"])
        sample = base = index = part = rows = known = unknown = 0
        lost = 0
        for row, i, offset, pos, n, tick, seg in self.blocks():
            ensure(part < len(self.parts) and row == rows and i == part and pos == sample and
                   offset == 4*(pos-self.starts[i]) and 0 < n <= self.plan["block_samples"] and
                   pos+n <= self.starts[i+1], f"incorrect volume mapping at block {row}")
            if seg != index:
                ensure(seg == index+1 and pos > base, "invalid segment index")
                segs.append(Segment(index, base, pos-base, start, self.tps, lost))
                diff = tick - expected
                if diff > 0 and diff % self.tps == 0:
                    lost = diff // self.tps
                    known += lost
                else:
                    lost = None
                    unknown += 1
                index, start, base = seg, tick, pos
            else:
                ensure(tick == expected, f"unreported timestamp gap at block {row}")
            sample += n
            rows += 1
            expected = tick + n*self.tps
            if sample == self.starts[i+1]:
                part += 1
        segs.append(Segment(index, base, sample-base, start, self.tps, lost))
        ensure(rows == number(m["rows"]) and part == len(self.parts) and sample == self.count and
               expected == number(m["end_tick_exclusive"]) and len(segs) == number(m["segments"]) and
               known == number(m["known_lost_samples"]) and unknown == number(m["unknown_gap_count"])
               and m["continuous"] is (len(segs) == 1), "recording timeline mismatch")
        if m["full_coverage"]:
            ensure(len(segs) == 1 and not m["trailing_discontinuity"] and not number(m["driver_discontinuities"])
                   and not number(m["host_discarded_samples"]) and m["reached_end"] and
                   number(self.plan["target_samples"]) in (0, sample), "false full coverage claim")
        return segs

    def locate(self, tick, count=1):
        """Return (segment, file sample) only for a unique complete tick range."""
        ensure(type(tick) is int and type(count) is int and count > 0, "invalid tick range")
        end = tick + count*self.tps
        if self.chronological:
            i = bisect.bisect_right(self._ticks, tick)-1
            choices = [self.segments[i]] if i >= 0 else []
        else:
            choices = [s for s in self.segments if s.first_tick < end and tick < s.end_tick]
        if len(choices) != 1:
            return None
        s = choices[0]
        if tick < s.first_tick or end > s.end_tick or (tick - s.first_tick) % self.tps:
            return None
        return s, s.sample + (tick-s.first_tick)//self.tps

    def read(self, sample, count):
        """A copied N × 2 int16 aperture. Reading across a gap is forbidden."""
        ensure(0 <= sample < sample+count <= self.count, "window beyond recording")
        s = self.segments[bisect.bisect_right(self._bases, sample)-1]
        ensure(sample+count <= s.stop, "window crosses a discontinuity")
        buf = np.empty((count, 2), dtype="<i2")
        at = 0
        while at < count:
            off = sample + at
            part = bisect.bisect_right(self.starts, off)-1
            size = min(count-at, self.starts[part+1]-off)
            with self.parts[part].open("rb") as f:
                f.seek(4*(off-self.starts[part]))
                n = f.readinto(memoryview(buf[at:at+size]).cast("B"))
                ensure(n == 4*size, "short read")
            at += size
        return buf

    def chunks(self, segment, count=1048576) -> Iterator[tuple[int, np.ndarray]]:
        ensure(count > 0, "expected a positive chunk size")
        for offset in range(segment.sample, segment.stop, count):
            yield offset, self.read(offset, min(count, segment.stop-offset))
