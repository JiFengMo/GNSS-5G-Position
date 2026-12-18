"""Offline, matched digital-level diagnostics for the 48 RB power series.

The caller checks the RX profile, continuity, and, for paired runs, the actual
TX amplitude and session. These functions never open a device. dBFS is not dBm.
"""
import csv
import hashlib
import json
import math
from pathlib import Path
import statistics

import numpy as np

if __package__:
    from . import compare, estimate
else:
    import compare
    import estimate


need = compare.need
LEVELS = (184, 206, 232, 260)
THRESHOLD = 6000
GAP = 3000
CHUNK = 1 << 20
FFT = 1024


def _digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _dbfs(component):
    return 20 * math.log10(component / 32768) if component else None


def _scan(iq):
    """Return all inclusive burst spans. Merge gaps even across chunk boundaries."""
    peak = clipped = hits = energy = 0
    spans = []
    for start in range(0, len(iq), CHUNK):
        x = iq[start:start+CHUNK]
        # Promote before taking absolute values, including the -32768 endpoint.
        peak = max(peak, -int(x.min()), int(x.max()))
        clipped += int(np.count_nonzero((x == -32768) | (x == 32767)))
        energy += int(np.square(x, dtype=np.int32).sum(dtype=np.int64))
        indices = np.flatnonzero((x[:, 0] < -THRESHOLD) | (x[:, 0] > THRESHOLD) |
                                 (x[:, 1] < -THRESHOLD) | (x[:, 1] > THRESHOLD))
        if not len(indices):
            continue
        hits += len(indices)
        for group in np.split(indices, np.flatnonzero(np.diff(indices) > GAP) + 1):
            a, b = start + int(group[0]), start + int(group[-1])
            if spans and a - spans[-1][1] <= GAP:
                spans[-1] = spans[-1][0], b
            else:
                spans.append((a, b))
    occupied = sum(b - a + 1 for a, b in spans)
    return spans, dict(full_component_peak=peak, full_component_peak_dBFS=_dbfs(peak),
                       full_complex_rms_dBFS=_dbfs(math.sqrt(energy / len(iq))),
                       clipped_components=clipped, bursts=len(spans),
                       above_threshold_samples=hits, above_threshold_percent=100 * hits / len(iq),
                       burst_span_samples=occupied, burst_occupancy_percent=100 * occupied / len(iq))


def _spectrum(x, fs):
    """Strongest mean periodogram bin in a burst, relative to RX center."""
    if len(x) < 128:
        return None
    width = min(FFT, len(x))
    window = np.hanning(width)
    power = np.zeros(FFT)
    # Nonoverlapping complete windows. Zero-pad bursts shorter than one FFT.
    for i in range(0, len(x) - width + 1, width * 128):
        samples = x[i:i + min(128, (len(x) - i)//width) * width]
        z = (samples[:, 0] + 1j * samples[:, 1]).reshape(-1, width)
        power += (abs(np.fft.fft(z * window, n=FFT, axis=1))**2).sum(axis=0)
    if power.max() == 0:
        return None
    return float(np.fft.fftfreq(FFT, d=1/fs)[power.argmax()])


def _bursts(path, iq, spans, starts, fs, center):
    cols = ("start_sample", "end_sample", "span_us", "peak_abs", "peak_dBFS",
            "peak_offset_hz", "peak_rf_hz", "overlaps_search")
    overlaps = 0
    with path.open("x", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for a, b in spans:
            x = iq[a:b+1]
            peak = max(-int(x.min()), int(x.max()))
            freq = _spectrum(x, fs)
            hit = None
            if starts:
                hit = any(a < t+estimate.SPAN and b >= t for t in starts)
                overlaps += int(hit)
            w.writerow(dict(start_sample=a, end_sample=b, span_us=(b-a+1)*1e6/fs,
                            peak_abs=peak, peak_dBFS=_dbfs(peak), peak_offset_hz=freq,
                            peak_rf_hz=center+freq if freq is not None else None,
                            overlaps_search=hit))
    return overlaps if starts else None


def _predict(anchors):
    first = next((i for i,a in enumerate(anchors) if a["ssb_sample"] is not None), None)
    if first is None:
        return anchors, None, []
    origin = anchors[first]["ssb_sample"]
    predicted, residuals = [], []
    for i, a in enumerate(anchors):
        pos = origin + (i-first)*estimate.PERIOD if i >= first else None
        if a["ssb_sample"] is not None:
            residuals.append(a["ssb_sample"] - pos)
        predicted.append(dict(a, ssb_sample=pos))
    return predicted, first, residuals


def _method(r, path, session, complete):
    def median(key):
        values = [w[key] for w in r["windows"] if key in w]
        return statistics.median(values) if values else None

    row = compare.metrics(r, "PRS", 48, 1, session, path)
    # In estimate.py "complete" refers to accepted results with good controls.
    # A complete recording with zero hits still measures detection probability.
    row["estimator_complete"] = row.pop("complete")
    row.update(source_complete=complete, diagnostic_only=not complete,
               planned=r["planned"], valid_percent=100*r["valid"]/r["planned"],
               accepted_of_searched_percent=100*r["valid"]/r["attempted"] if r["attempted"] else None,
               no_ssb=r["counts"].get("no_ssb", 0), edge=r["counts"].get("edge", 0),
               reasons=r["reasons"], quality_all_searched=median("quality"),
               median_comb_energy=median("comb_energy_fs2_samples"),
               median_ns=(r["raw_ns"] or {}).get("median"),
               wrong_id_searched=r["controls"]["wrong_id"]["attempted"],
               wrong_time_searched=r["controls"]["odd_frame"]["attempted"],
               timing_valid=bool(complete and row["controls_ok"] and row["sd_ns"] is not None))
    return row


def _replay(iq, meta, report, dest, complete, *, backfill=False):
    actual = meta["actual"]
    epoch = actual["pps_epoch"]
    first = int(meta["first_timestamp_tick"])
    r = compare.read(report)
    need(r["schema"] == "prs20-v1" and r["rb"] == 48 and r["first_master_tick"] == first,
         "Expected the 48 RB per-frame report from this acquisition")
    need((estimate.MIN_COHERENCE, estimate.MIN_PEAK_RATIO, estimate.RADIUS, estimate.GUARD)
         == (.1, 2., 16, 4), "Unexpected estimator gates")
    ref = [{k:w[k] for k in ("sfn", "ssb_sample", "tx_prs_cp_tick")} for w in r["windows"]]
    if complete:
        need(len(ref) in (99, 100, 101), "Incomplete schedule for two seconds")
    return analyze_methods(iq, ref, actual["sample_rate_hz"], first, dest, tx_fs=epoch["tx_rate_hz"],
                           session=epoch["session_id"], backfill=backfill, complete=complete, reference=r)


def analyze_methods(iq, ref, fs, first, dest, *, tx_fs, session, backfill=False,
                    complete=False, reference=None):
    """Run 48 RB methods on one measured schedule. Simulations stay diagnostic."""
    need(not complete or reference is not None, "Complete replay requires an original report")
    pred, idx, residuals = _predict(ref)
    methods = {}
    plans = [("per-frame", ref), ("first-anchor", pred)]
    if backfill:
        plans.append(("first-anchor-backfill", ref))
    for name, anchors in plans:
        out = dest/name
        result = estimate.analyze(iq, anchors, 48, fs, first, out, tx_fs=tx_fs,
                                  first_anchor_backfill=name=="first-anchor-backfill")
        if name == "per-frame" and reference is not None:
            need(result == reference, "PRS report does not reproduce from this IQ")
        if name == "first-anchor":
            # Keep the original population for all digital peak and overlap metrics.
            starts = [w["predicted_file_sample"] for w in result["windows"]
                      if w["status"] in ("ok", "rejected")]
        methods[name] = _method(result, out/"report.json", session, complete)
        if "backfill" in result:
            methods[name]["backfill"] = result["backfill"]
    alignment = dict(anchor_index=idx, anchor_sfn=ref[idx]["sfn"] if idx is not None else None,
                     ssb_count=len(residuals),
                     residual_samples=[min(residuals), max(residuals)] if residuals else None)
    return methods, starts, alignment


def summarize(folder: Path, rb_q: int | None, dest: Path, report: Path | None = None,
              *, complete: bool, backfill: bool = False) -> dict:
    """Write a fresh metrics directory. None for rb_q denotes a TX-off capture.

    Only verified, complete 2 s runs count as complete. A missing report on a
    paired capture leaves all PRS metrics unavailable, never zero by default.
    """
    need(rb_q is None or (type(rb_q) is int and rb_q in LEVELS), "Unexpected amplitude")
    need(type(complete) is bool and (rb_q is not None or report is None), "Invalid capture mode")
    need(type(backfill) is bool and (not backfill or report is not None), "Backfill requires a PRS report")
    folder, out = Path(folder), Path(dest)/"metrics"
    meta_path, raw = folder/"capture.json", folder/"capture.c16"
    files = [raw, meta_path] + ([Path(report)] if report is not None else [])
    hashes = {p.name:_digest(p) for p in files}
    meta = compare.read(meta_path)
    a = meta["actual"]
    fs, fc = a["sample_rate_hz"], a["center_freq_hz"]
    n = meta["samples_written"]
    need(meta["format"] == "sc16_le" and type(n) is int and n > 0 and raw.stat().st_size == 4*n,
         "Invalid sc16 capture length")
    need(abs(fs-estimate.FS) < .5 and abs(fc-3604800000) < .5, "Invalid tuning")
    if complete:
        need(meta["complete"] is True and n == estimate.FS*2, "Incomplete power series capture")
    session = (a.get("pps_epoch") or {}).get("session_id") if isinstance(a.get("pps_epoch"), dict) else None
    need(bool(session) == (rb_q is not None), "Unexpected pairing state")
    out.mkdir(exist_ok=False)
    iq = np.memmap(raw, mode="r", dtype="<i2").reshape(-1, 2)
    spans, stats = _scan(iq)
    methods, starts, alignment = {}, [], None
    if report is not None:
        methods, starts, alignment = _replay(iq, meta, Path(report), out, complete, backfill=backfill)
    prs_peak = prs_clips = None
    if starts:
        windows = np.stack([iq[t:t+estimate.SPAN] for t in starts])
        prs_peak = max(-int(windows.min()), int(windows.max()))
        prs_clips = int(np.count_nonzero((windows == -32768) | (windows == 32767)))
    overlaps = _bursts(out/"bursts.csv", iq, spans, starts, fs, fc)
    need(all(_digest(p) == hashes[p.name] for p in files), "Input changed during power analysis")
    summary = dict(schema="prs20-power-v2" if backfill else "prs20-power-v1",
                   q=rb_q, session=session, source_complete=complete,
                   diagnostic_only=not complete or (rb_q is not None and not methods),
                   samples=n, duration_s=n/fs, fs_hz=fs, center_hz=fc, sha256=hashes, **stats,
                   burst_threshold_exclusive=THRESHOLD, max_gap_samples=GAP, fft_bins=FFT,
                   bursts_overlapping_prs=overlaps, prs_windows=len(starts), prs_peak=prs_peak,
                   prs_peak_dBFS=_dbfs(prs_peak), prs_clipped_components=prs_clips,
                   methods=methods, alignment=alignment, calibrated=False,
                   note="PRS peak and overlap use all searched first-anchor windows. "
                        "Burst occupancy includes gaps within a burst. Spectral peaks use Hann windows. "
                        "Component levels are digital. Timing SD is conditional on valid windows.")
    with (out/"summary.json").open("x", encoding="utf8") as f:
        json.dump(summary, f, allow_nan=False, indent=2)
        f.write("\n")
    return summary
