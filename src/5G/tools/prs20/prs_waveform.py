"""Four-symbol, CP-prefixed DL PRS at RX tuning for offline simulations."""
import math
from numbers import Real

import numpy as np

if __package__:
    from . import estimate
else:
    import estimate


def generate(rb, delay=0., seq=37, *, amplitude=2048.):
    """Return little-endian sc16 [I,Q] samples starting at the first PRS CP.

    Delay is a signed, possibly fractional, full-rate sample offset applied
    cyclically within each symbol. It does not move the enclosing burst.
    Amplitude is the magnitude on each occupied RE in a unitary FFT, in sc16
    units. Raise on overflow instead of clipping or wrapping the simulation.
    """
    p = estimate._profile(rb)
    seq = estimate._uint(seq)
    if seq > 4095:
        raise ValueError("expected PRS sequence ID in 0..4095")
    for value in (delay, amplitude):
        if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value):
            raise ValueError("expected finite numeric delay and amplitude")
    if amplitude <= 0:
        raise ValueError("expected positive amplitude")
    bins, chips = estimate.reference(rb, seq)
    grid = np.zeros((4, p.nfft), complex)
    shift = math.remainder(delay, p.nfft)
    grid[np.arange(4)[:, None], bins] = (
        float(amplitude)*chips*np.exp(-2j*np.pi*bins*shift/p.nfft))
    symbols = np.fft.ifft(grid, axis=1, norm="ortho")
    x = np.concatenate((symbols[:, -p.cp:], symbols), axis=1).ravel()
    iq = np.rint(np.column_stack((x.real, x.imag)))
    if not np.all((iq >= -32768) & (iq <= 32767)):
        raise ValueError("PRS waveform exceeds sc16 range")
    return iq.astype("<i2")
