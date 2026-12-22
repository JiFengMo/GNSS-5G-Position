"""File-independent delay estimates from a despread, uniformly spaced NR comb.

Each symbol has its own unknown complex amplitude. All delays use the FFT window
reference in samples. Only the supplied coarse peak chooses the comb alias.
"""
import math
import numpy as np


def _energy(x):
    return float(np.vdot(x, x).real)


def _phase(x, omega, radius, gate):
    """Fit grouped phase slopes. The pilot peak has removed the coarse rotation."""
    m = x.shape[1]
    width = max(1, m//12)
    groups = m//width
    stop = groups*width
    v = x[:, :stop].reshape(len(x), groups, width).mean(axis=-1)
    f = omega[:stop].reshape(groups, width).mean(axis=-1)
    angle = np.unwrap(np.angle(v), axis=1)
    weight = abs(v)**2
    # Weighted regression with a free phase intercept for every symbol.
    center = (weight*f).sum(axis=1, keepdims=True)/np.maximum(weight.sum(axis=1, keepdims=True), 1e-30)
    df = f-center
    norm = float(np.sum(weight*df**2))
    if norm < 1e-16:
        return None, 0.
    delta = -float(np.sum(weight*df*angle))/norm
    coherence = min(1., _energy((x*np.exp(1j*omega*delta)).mean(axis=1)))
    return (delta if abs(delta) < radius and coherence >= gate else None), coherence


def _fit(x, omega, delays, resolution, radius):
    """Variable projection for one or two shared delays and per-symbol gains."""
    m = x.shape[1]
    for _ in range(10):
        atom = np.exp(-1j*delays[:,None]*omega)
        # Evenly spaced, centered tones make the two-atom Gram matrix real.
        corr = x @ atom.conj().T / m
        if len(delays) == 1:
            coeff = corr
            deriv = -1j*omega*atom
        else:
            r = float(np.vdot(atom[0], atom[1]).real/m)
            if 1-r*r < .05:
                return None
            inv = np.array([[1., -r], [-r, 1.]])/(1-r*r)
            coeff = corr @ inv
            deriv = -1j*omega*atom
            deriv -= ((deriv @ atom.conj().T/m) @ inv) @ atom
        residual = x-coeff @ atom
        jac = (coeff.T[:,:,None]*deriv[:,None,:]).reshape(len(delays), -1)
        lhs = (jac.conj() @ jac.T).real
        rhs = (jac.conj() @ residual.ravel()).real
        if len(delays) == 1:
            step = rhs/max(lhs[0,0], 1e-30)
        else:
            if np.linalg.det(lhs) <= 1e-10*lhs.trace()**2:
                return None
            step = np.linalg.solve(lhs, rhs)
        if np.max(abs(step)) < 1e-6:
            return coeff, residual
        delays += np.clip(step, -.4*resolution, .4*resolution)
        if np.max(abs(delays)) > radius:
            return None
    return None


def _power(x, size, indices):
    response = np.fft.ifft(x, n=size, axis=1)[:,indices]*(size/x.shape[1])
    return np.sum(abs(response)**2, axis=0)


def timing_estimates(channel, bins, nfft, peak_samples, *, radius):
    """Return independent phase-slope and earliest-resolved-path diagnostics.

    H[s,k] = sum_j a[s,j] exp(-2j*pi*bins[s,k]*delay[j]/nfft). Use signed
    FFT bins and matching [tones] or [symbols,tones] inputs. Delays and radius
    are in samples. The peak supplies a center, never an extra measurement.

    Quality is coherent power fraction (for two paths, partial fraction after
    removing the other path). Confidence rescales quality above the search gate
    to [0,1]; it is a heuristic, not a probability. A single resolved component
    cannot rule out a hidden path, and the earliest resolved component need not
    be line of sight. Reject an observable unresolved mixture or a third path.
    In multipath a valid phase slope describes the combined channel and can
    differ substantially from the first arrival.
    """
    h, k = np.asarray(channel, dtype=np.complex128), np.asarray(bins)
    if (h.ndim not in (1,2) or h.shape != k.shape or not h.size or h.shape[-1] < 16
            or k.dtype.kind not in "iuf" or not np.isfinite(k).all() or np.any(k != np.rint(k))
            or not isinstance(nfft, (int, np.integer)) or nfft < 16
            or np.any(k < -nfft/2) or np.any(k >= nfft/2)
            or not math.isfinite(peak_samples) or not math.isfinite(radius) or radius <= 0):
        raise ValueError("expected matching finite signed comb bins, FFT size, center and positive radius")
    h, k = np.atleast_2d(h), np.atleast_2d(k.astype(float))
    symbols, m = h.shape
    stride = k[0,1]-k[0,0]
    if stride <= 0 or not np.all(np.diff(k, axis=1) == stride):
        raise ValueError("expected uniformly increasing comb bins with a shared spacing")
    period = float(nfft/stride)
    resolution = period/m   # rectangular-band first null, not the interpolation grid
    peak, radius = float(peak_samples), float(radius)
    # Conservative noise screen for a local search. Not an RF false-alarm bound.
    t = math.log(1e4*(1+2*radius/resolution))
    gate = (symbols+math.sqrt(2*symbols*t)+t)/(m*symbols)
    out = dict(phase_samples=None, first_samples=None, phase_status="low_coherence",
               first_status="low_coherence", phase_quality=0., first_quality=0.,
               phase_confidence=0., first_confidence=0., path_model="unknown",
               resolution_samples=resolution, coherence_gate=gate,
               first_identifiable=False, phase_identifiable=False)
    if 2*radius >= period or radius < resolution or gate >= 1:
        out.update(phase_status="unresolved", first_status="unresolved")
        return out
    scale = float(np.max(abs(h)))
    if not math.isfinite(scale) or scale == 0:
        reason = "nonfinite" if not math.isfinite(scale) else "empty"
        out.update(phase_status=reason, first_status=reason)
        return out
    # The absolute bin offset factors into the unknown symbol amplitude.
    omega = 2*np.pi*(np.arange(m)-(m-1)/2)/period
    x = (h.real/scale + 1j*(h.imag/scale)) * np.exp(1j*omega*peak)
    x *= math.sqrt(m/_energy(x))

    def confidence(q):
        return float(np.clip((q-gate)/(1-gate), 0, 1))

    delta, quality = _phase(x, omega, radius, gate)
    out["phase_quality"] = quality
    if delta is not None:
        out.update(phase_samples=peak+delta, phase_status="ok", phase_identifiable=True,
                   phase_confidence=confidence(quality))

    size = math.ceil(8*period)
    step = period/size
    edge = math.floor(radius/step)
    indices = np.arange(-edge, edge+1)
    power = _power(x, size, indices)
    top = int(power.argmax())
    if power[top] < gate:
        return out
    if top in (0, len(indices)-1):
        out["first_status"] = "boundary"
        return out
    grid = step*indices
    delays = np.array([grid[top]])
    fit = _fit(x, omega, delays, resolution, radius)
    out["first_status"] = "unresolved"
    if fit is None:
        return out
    coeff, residual = fit
    mono = min(1., _energy(coeff))
    remaining = _energy(residual)/m
    out.update(main_quality=mono, path_model="single")
    if remaining > 1e-10:
        # Orthogonalized matched filter. The denominator accounts for the
        # removed main-path projection of every candidate, including sidelobes.
        gap = grid-delays[0]
        overlap = np.sinc(gap/resolution)/np.sinc(gap/period)
        score = _power(residual, size, indices)/np.maximum(.05, 1-overlap**2)
        second = int(score.argmax())
        q2 = min(1., float(score[second]/remaining))
        out["secondary_quality"] = q2
        if q2 >= gate:
            out["path_model"] = "unresolved"
            if second in (0, len(indices)-1):
                out["first_status"] = "boundary"
                return out
            delays = np.array([delays[0], grid[second]])
            fit = _fit(x, omega, delays, resolution, radius)
            if fit is None:
                return out
            coeff, residual = fit
            gap = abs(float(delays[1]-delays[0]))
            out["separation_samples"] = gap
            if gap < resolution:
                return out
            noise = _energy(residual)/m
            if noise > 1e-10 and _power(residual, size, indices).max() > gate*noise:
                out["path_model"] = "complex"
                return out
            overlap = np.sinc(gap/resolution)/np.sinc(gap/period)
            partial = (1-overlap**2)*np.sum(abs(coeff)**2, axis=0)
            fractions = partial/(partial+noise)
            if min(fractions) < gate:
                return out
            mono = float(fractions[np.argmin(delays)])
            out["path_model"] = "two"
    out.update(first_samples=peak+float(min(delays)), first_status="ok",
               first_quality=mono, first_confidence=confidence(mono), first_identifiable=True)
    return out
