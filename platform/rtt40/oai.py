"""Read a local OAI file-radio export and isolate one verified 40 MHz PRS."""
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np

from common import CP, LENGTH, PERIOD, PROFILE, RATE, check, integer, parse
import pilots


COMMIT = "3440c9a1c19ddf50df57e1eb3e6d418a20f1bef8"
SLOT = RATE // 2000


def _slots(data, periods, sfn, peak):
    rows = data.decode("ascii").splitlines()
    check(len(rows) == 1 + 40 * periods and
          rows[0] == "index,sfn,slot,virtual_tick,samples,peak", "invalid OAI slot table")
    peaks = []
    for i, line in enumerate(rows[1:]):
        fields = line.split(",")
        check(len(fields) == 6 and all(f.isdecimal() for f in fields), "malformed OAI slot")
        index, frame, slot, tick, n, power = map(int, fields)
        if not i:
            start = tick
        check(index == i and frame == (sfn + i // 20) % 1024 and slot == i % 20
              and tick == start + i * SLOT and n == SLOT and power <= 32768
              and (i % 10 < 4 or power == 0) and (i % 40 not in (0, 3) or power > 0),
              f"unexpected OAI slot {i}")
        peaks.append(power)
    check(max(peaks) == peak, "OAI peak mismatch")
    return np.asarray(peaks).reshape(periods, 40)


def _extract(wave, peaks, digest):
    # Hash the same bytes we inspect. Even a full 512-period cycle only needs
    # one period of working memory. Retain no SSB or other downlink payload.
    h = hashlib.sha256()
    with wave.open("rb") as f:
        for i, expected in enumerate(peaks):
            chunk = f.read(PERIOD * 4)
            check(len(chunk) == PERIOD * 4, "short OAI IQ file")
            h.update(chunk)
            iq = np.frombuffer(chunk, "<i2")
            slots = iq.reshape(40, SLOT * 2)
            actual = np.maximum(slots.max(axis=1), -slots.min(axis=1).astype(np.int32))
            check(np.array_equal(actual, expected), f"OAI slot peak mismatch in period {i}")
            if i == 0:
                pilot = iq.reshape(-1, 2)[CP["prs"]:CP["prs"] + LENGTH["prs"]].copy()
        check(not f.read(1) and h.hexdigest() == digest, "OAI wave digest mismatch")
    return pilot


def load_prs(manifest: Path) -> tuple[np.ndarray, dict]:
    """Validate the entire export and return the first CP-prefixed pilot unchanged."""
    manifest = Path(manifest)
    index = manifest.with_name("slots.csv")
    wave = manifest.with_name("wave.c16")
    for path in (manifest, index, wave):
        check(path.is_file() and not path.is_symlink(), "missing or linked OAI file " + path.name)
    raw = manifest.read_bytes()
    info = parse(raw.decode("utf-8-sig"))
    check(isinstance(info, dict) and info.get("schema") == "toa-lab-oai-wave/v1"
          and info.get("profile") == "prs40" and info.get("format") == "sc16_le"
          and info.get("sample_rate_hz") == RATE and info.get("tx_center_hz") == PROFILE["center_hz"],
          "expected an OAI prs40 export")
    gen = info.get("generator")
    check(isinstance(gen, dict) and gen.get("schema") == "toa-lab-oai-build/v1"
          and gen.get("commit") == info.get("commit") == COMMIT, "unexpected OAI generator")
    periods = integer(info.get("periods"), 1, 512, "OAI periods")
    first = integer(info.get("first_sfn"), 0, 1023, "OAI first SFN")
    peak = integer(info.get("peak"), 1, 32768, "OAI peak")
    check(first % 2 == 0, "odd OAI first SFN")
    size = periods * PERIOD * 4
    check(str(info.get("bytes")) == str(size) and wave.stat().st_size == size, "OAI IQ size mismatch")
    table = index.read_bytes()
    check(hashlib.sha256(table).hexdigest() == info.get("slots_sha256"), "OAI slot digest mismatch")
    peaks = _slots(table, periods, first, peak)
    pilot = _extract(wave, peaks, info.get("wave_sha256"))
    padded = np.pad(pilot, ((pilots.SEARCH, pilots.SEARCH), (0, 0)))
    result = pilots.estimate("prs", padded, pilots.SEARCH)
    check(result["ok"], "OAI PRS self-check failed: " + result["reason"])
    check(abs(result["offset_samples"]) < .5, "unexpected OAI PRS CP position")
    return pilot, dict(kind="oai-prs40", profile="prs40", commit=COMMIT, periods=periods,
                       first_sfn=first, cp_sample=CP["prs"], samples=len(pilot),
                       manifest_sha256=hashlib.sha256(raw).hexdigest(),
                       slots_sha256=info["slots_sha256"], wave_sha256=info["wave_sha256"],
                       pilot_sha256=hashlib.sha256(pilot.tobytes()).hexdigest(),
                       selfcheck_offset_samples=float(result["offset_samples"]),
                       selfcheck_quality=float(result["quality"]))
