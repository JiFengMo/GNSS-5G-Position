"""40 MHz RTT pilot generation and file-only delay measurements.

The time reference in both directions is the first sample of the first CP.
The caller supplies the scheduled CP index within the capture and handles
cycle identification, hardware timestamps and any calibration separately.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import sys

import numpy as np

_TOOLS = str(Path(__file__).resolve().parents[2] / "src" / "5G" / "tools")
if _TOOLS not in sys.path:
    sys.path.insert(0, _TOOLS)
from prs20 import estimate as prs, prs_waveform
from srs_ul20 import estimate_ul as srs


RB, PRS_ID, SRS_ID = 104, 37, 84
SEARCH = 1024
GUARD_SEARCH = 3 * SEARCH
# Squared normalized correlation at integer lag. The existing per-comb
# coherence gates still apply to the fractional result in each direction.
MIN_MATCH = 0.015
MAX_RIVAL = 0.60


def _generate(signal, control=False):
    if signal == "prs":
        return prs_waveform.generate(RB, seq=PRS_ID + int(control))
    if signal == "srs":
        return srs.symbol(RB, seq_id=SRS_ID + int(control))
    raise ValueError("expected 'prs' or 'srs'")


def waveform(signal: str) -> np.ndarray:
    """One pilot in little-endian sc16, with CP and without scheduling padding."""
    return _generate(signal)


def _complex(iq):
    return iq[:, 0] + 1j * iq[:, 1]


@lru_cache(maxsize=2)
def _filters(signal):
    ref = _complex(waveform(signal))
    control = _complex(_generate(signal, control=True))
    size = 1 << (len(ref) + 2 * GUARD_SEARCH - 1).bit_length()
    templates = np.array([[ref, control]])
    if signal == "prs":
        # The archived OAI prs40 export rotates each successive OFDM symbol
        # by +pi/2. A plain four-symbol sum cancels at the true CP. Match
        # both phase conventions, including for the wrong-ID control.
        phase = np.repeat([1, 1j, -1, -1j], len(ref) // 4)
        templates = np.concatenate([templates, templates * phase])
    filters = np.fft.fft(templates, n=size, axis=-1).conj()
    energy = np.sum(abs(templates[0]) ** 2, axis=1)
    return templates[:, 0], filters, energy


def estimate(signal: str, iq: np.ndarray, nominal: int) -> dict:
    """Find one pilot within ±1024 samples, preserving the signed fractional lag.

    Quality is the existing OFDM comb coherence. coarse_quality and
    wrong_id_quality are squared matched-filter coherences at the strongest
    full-burst lag of the expected ID and the adjacent control ID respectively.
    No delay is emitted for a rejected window.
    """
    refs, filters, energy = _filters(signal)
    ref = refs[0]
    out = dict(ok=False, reason="", offset_samples=None, quality=None,
               coarse_quality=None, wrong_id_quality=None)

    def reject(reason):
        return dict(out, reason=reason)

    if (not isinstance(iq, np.ndarray) or iq.ndim != 2 or iq.shape[1] != 2
            or iq.dtype != np.dtype("<i2")):
        return reject("invalid_sc16")
    if not isinstance(nominal, (int, np.integer)) or isinstance(nominal, bool):
        return reject("invalid_nominal")
    nominal = int(nominal)
    # Check the surrounding guard too. A stronger out-of-range comb peak
    # must invalidate a plausible alias inside the accepted aperture.
    radius = min(GUARD_SEARCH, nominal, len(iq)-nominal-len(ref))
    if radius < SEARCH:
        return reject("truncated")
    start = nominal - radius
    stop = nominal + len(ref) + radius
    raw = iq[start:stop]
    if raw.min() == -32768 or raw.max() == 32767:
        return reject("clipped")

    # Only valid lags are used, so the FFT need only fit this short aperture.
    # Compare *power* before normalization. Normalizing each lag separately
    # can favor partial overlaps with the comb-2 SRS repeat at ±768 samples.
    x = _complex(raw)
    spectrum = np.fft.fft(x, n=filters.shape[-1])
    by_phase = abs(np.fft.ifft(spectrum * filters, axis=-1)[..., :2 * radius + 1]) ** 2
    power = by_phase.max(axis=0)
    k, other = map(int, power.argmax(axis=1))
    ref = refs[by_phase[:, 0, k].argmax()]
    peak, wrong = power[0, k], power[1, other]
    if peak <= 0:
        return reject("empty_window")

    def coherence(index, value, ref_energy):
        samples = x[index:index + len(ref)]
        total = np.vdot(samples, samples).real * ref_energy
        return min(1., float(value / total)) if total else 0.

    out.update(coarse_quality=coherence(k, peak, energy[0]),
               wrong_id_quality=coherence(other, wrong, energy[1]))
    if wrong >= MAX_RIVAL * peak and out["wrong_id_quality"] >= MIN_MATCH:
        return reject("wrong_sequence")
    if out["coarse_quality"] < MIN_MATCH:
        return reject("low_correlation")
    if abs(k - radius) > SEARCH:
        return reject("outside_delay_window")
    # The 104-RB main lobe can straddle two adjacent samples. Equal
    # responses two or more samples apart are already distinct candidates.
    far = np.abs(np.arange(power.shape[1]) - k) > 1
    if power[0, far].max() >= MAX_RIVAL * peak:
        return reject("ambiguous_peak")
    # An out-of-window SRS can give a convincing half-burst match at a
    # comb alias. Require coherent support at both ends of the selected burst.
    aligned = x[k:k + len(ref)]
    quarter = len(ref) // 4
    for segment in (slice(0, quarter), slice(-quarter, None)):
        if abs(np.vdot(ref[segment], aligned[segment])) ** 2 < 0.005 * peak:
            return reject("incomplete_pilot")

    cp = start + k
    if signal == "prs":
        found = prs.detect(iq, cp, RB, PRS_ID)
    else:
        # The existing SRS detector runs its own ±768 search. Keep that
        # search inside the recording even for short, tightly cut windows.
        margin = srs.profile(RB)["search"]
        center = min(max(cp, margin), len(iq) - len(ref) - margin)
        found = srs.detect(iq, [center], RB, SRS_ID)
    out["quality"] = found.get("quality")
    if found["status"] != "ok":
        return reject(found.get("reason", found["status"]))
    integer = found["file_sample"] if signal == "prs" else center + found["coarse_offset"]
    offset = float(integer - nominal + found["residual_samples"])
    if abs(offset - (cp - nominal)) > 2:
        return reject("coarse_fine_disagreement")
    if abs(offset) > SEARCH + 0.001:
        return reject("outside_delay_window")
    return dict(out, ok=True, offset_samples=offset)
