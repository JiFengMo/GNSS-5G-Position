"""Experimental in-band cycle label, outside the 104 RB pilot symbols.

The label is decoded from received IQ only. It carries no propagation time.
It is not a 3GPP system frame number or a substitute for the measured pilot.
"""
from __future__ import annotations

import hashlib
import struct
import zlib
import numpy as np

from common import LENGTH, PREFIX, PRE, check


def identity(trial, role, run_id):
    return hashlib.sha256(("rtt40-tag1/" + trial + "/" + role + "/" + run_id).encode()).digest()[:8]


# 16 chips per bit. The first half of each group is a local phase reference.
_CHIPS = 2048
_code = np.unpackbits(np.frombuffer(hashlib.shake_128(b"rtt40/spread/v1").digest(512), dtype="u1"))
_code = (1. - 2. * _code).reshape(-1, 2)
_code = (_code[:, 0] + 1j * _code[:, 1]) / np.sqrt(2)
_freq = np.fft.fftfreq(_CHIPS)


def marker(key, i):
    body = struct.pack(">2s8sH", b"R1", key, i)
    payload = body + struct.pack(">I", zlib.crc32(body))
    bits = np.unpackbits(np.frombuffer(payload, dtype="u1"))
    y = _code.copy().reshape(-1, 16)
    y[:, 8:] *= 1. - 2. * bits[:, None]
    # Limit the digital tag to the middle 36 MHz.
    y = np.fft.ifft(np.fft.fft(y.ravel()) * (np.abs(_freq) <= 18 / 46.08))
    return np.rint(np.column_stack((y.real, y.imag)) * 2800).astype("<i2")


def make_burst(signal, pilot, tag):
    check(pilot.shape == (LENGTH[signal], 2) and pilot.dtype == np.dtype("<i2"), "invalid TX pilot")
    out = np.zeros((PREFIX + len(pilot), 2), dtype="<i2")
    out[:_CHIPS] = tag
    out[PREFIX:] = pilot
    return out


def decode(iq, offset, peer_key):
    """Read the tag at a *measured* pilot offset, allowing an unknown RF phase."""
    whole = round(offset)
    k = PRE - PREFIX + whole
    raw = iq[k:k + _CHIPS]
    z = raw[:, 0] + 1j * raw[:, 1]
    z = np.fft.ifft(np.fft.fft(z) * np.exp(2j * np.pi * (offset - whole) * _freq))
    chips = (z * _code.conj()).reshape(-1, 16)
    corr = (chips[:, :8].sum(axis=1).conj() * chips[:, 8:].sum(axis=1)).real
    data = np.packbits(corr < 0).tobytes()
    magic, key, idx, crc = struct.unpack(">2s8sHI", data)
    if magic != b"R1" or crc != zlib.crc32(data[:-4]):
        return None, "tag_corrupt"
    if key != peer_key:
        return None, "foreign_transmitter"
    return idx, ""
