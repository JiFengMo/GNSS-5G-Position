"""Shared local schedule. Tick zero means a local PPS, never a UTC label."""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path


RATE = 46_080_000
PERIOD = RATE // 50
CP = {"prs": 3 * 23040 + 6600, "srs": 8 * 23040 + 21396}
LENGTH = {"prs": 6576, "srs": 1644}
PREFIX, PRE, WINDOW = 4096, 8192, 20480
TX = {"base": "prs", "terminal": "srs"}
RX = {"base": "srs", "terminal": "prs"}
MAX_CYCLES = 1500
PROFILE = dict(id="rtt40-tag1", rate=RATE, center_hz=3604800000, bandwidth=40000000,
               rb=104, fft=1536, scs_hz=30000, period=PERIOD, cp=CP, lengths=LENGTH,
               prefix=PREFIX, pre=PRE, window=WINDOW, format="sc16_le",
               prs_id=37, srs_id=84, prs_comb=4, srs_comb=2)


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def number(x, lo, hi, label):
    check(type(x) in (int, float) and math.isfinite(x) and lo <= x <= hi, "invalid " + label)
    return x


def integer(x, lo, hi, label):
    check(type(x) is int and lo <= x <= hi, "invalid " + label)
    return x


def trial_name(name):
    check(isinstance(name, str) and re.fullmatch(r"[\w.-]{1,80}", name), "invalid trial ID")
    return name


def compact(obj):
    return json.dumps(obj, allow_nan=False, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def parse(text):
    def unique(pairs):
        out = dict(pairs)
        check(len(out) == len(pairs), "duplicate JSON key")
        return out

    def invalid(s):
        raise ValueError("non-finite JSON number: " + s)

    return json.loads(text, object_pairs_hook=unique, parse_constant=invalid)


def read(path):
    return parse(Path(path).read_text(encoding="utf-8-sig"))


def save(path, obj):
    with Path(path).open("x", encoding="utf8") as stream:
        json.dump(obj, stream, allow_nan=False, indent=2, ensure_ascii=False)
        stream.write("\n")


def sha(path):
    check(path.is_file() and not path.is_symlink(), "missing or linked file " + path.name)
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def new_folder(path):
    dest = Path(path).resolve()
    for p in dest.parents:
        check(not any((p / f).exists() for f in ("capture.json", "handoff.json", "pair.json",
                                                "rtt-plan.json", "rtt-result.json")),
              "keep output outside existing recordings and results")
    dest.mkdir(parents=True, exist_ok=False)
    return dest
