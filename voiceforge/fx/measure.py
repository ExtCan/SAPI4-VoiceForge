"""Measurements used by the effect tests, demos and docs/EFFECTS.md.

The pitch measurement here is deliberately a *different* algorithm from the effects' own YIN
tracker (normalised autocorrelation of a 1.2 kHz low-passed signal, 40 ms windows, parabolic
peak), so the checks of vibrato depth, autotune snapping and pitch shifting are not circular.
"""
from __future__ import annotations

import math
from typing import Optional

import numpy as np


def _f(x: np.ndarray) -> np.ndarray:
    a = np.asarray(x)
    return a.astype(np.float64) / 32768.0 if a.dtype == np.int16 else a.astype(np.float64)


def lowpass(x: np.ndarray, sr: int, fc: float) -> np.ndarray:
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1.0 / sr)
    X[f > fc] = 0.0
    return np.fft.irfft(X, len(x))


def f0_acf(x: np.ndarray, sr: int, fmin: float = 60.0, fmax: float = 600.0, hop_s: float = 0.005,
           win_s: float = 0.040, vthr: float = 0.6, min_rms: float = 0.004) -> tuple[np.ndarray, np.ndarray]:
    """``(times_s, f0_hz)`` by normalised autocorrelation of the 1.2 kHz low-passed signal over
    ``win_s`` windows (0 = unvoiced): the shortest local peak within 0.03 of the best one, parabolic
    refinement; frames quieter than ``min_rms`` are unvoiced."""
    xf = _f(x)
    y = lowpass(xf, sr, 1200.0)
    n, h = int(win_s * sr), max(1, int(hop_s * sr))
    lo, hi = int(sr / fmax), int(math.ceil(sr / fmin))
    starts = np.arange(0, max(0, len(y) - n - hi), h)
    times = (starts + n / 2) / sr
    f0 = np.zeros(len(starts))
    if not len(starts):
        return times, f0
    nfft = 1 << int(math.ceil(math.log2(n + hi + 1)))
    span = np.arange(n + hi)
    lags = np.arange(lo, hi + 1)
    for b0 in range(0, len(starts), 512):
        st = starts[b0:b0 + 512]
        seg = y[st[:, None] + span[None, :]]
        A = np.fft.rfft(seg[:, :n], nfft)
        B = np.fft.rfft(seg, nfft)
        num = np.fft.irfft(np.conj(A) * B, nfft)[:, lo:hi + 1]
        c2 = np.concatenate([np.zeros((len(st), 1)), np.cumsum(seg * seg, axis=1)], axis=1)
        e0 = c2[:, n]
        eb = np.maximum(c2[:, lags + n] - c2[:, lags], 0.0)
        tot = c2[:, -1:]
        ok = (eb > 1e-9 * tot) & (e0[:, None] > 1e-9 * tot)
        r = np.clip(np.where(ok, num / np.sqrt(np.where(ok, e0[:, None] * eb, 1.0)), 0.0), -1.0, 1.0)
        loud = np.sqrt(np.mean(xf[st[:, None] + np.arange(n)[None, :]] ** 2, axis=1)) >= min_rms
        for k in range(len(st)):
            if not loud[k]:
                continue
            row = r[k]
            i = int(np.argmax(row))
            for c in np.nonzero(row >= row[i] - 0.03)[0]:
                if (c == 0 or row[c] >= row[c - 1]) and (c == len(row) - 1 or row[c] >= row[c + 1]):
                    i = int(c)
                    break
            if row[i] < vthr:
                continue
            lag = float(lo + i)
            if 0 < i < len(row) - 1:
                den = row[i - 1] - 2 * row[i] + row[i + 1]
                if den < 0:
                    lag += 0.5 * (row[i - 1] - row[i + 1]) / den
            f0[b0 + k] = sr / lag
    return times, f0


def cents(f: np.ndarray, ref: float = 440.0) -> np.ndarray:
    """Absolute cents (MIDI*100) of the voiced entries; NaN where unvoiced."""
    f = np.asarray(f, dtype=np.float64)
    out = np.full(len(f), np.nan)
    v = f > 0
    out[v] = 1200.0 * np.log2(f[v] / ref) + 6900.0
    return out


def fit_sine(t: np.ndarray, y: np.ndarray, rate_lo: float = 0.3, rate_hi: float = 15.0,
             detrend_s: float = 0.0) -> tuple[float, float]:
    """Best-fitting sinusoid ``A sin(2 pi f t + p)`` to the finite samples of ``y`` (after removing
    a running mean of ``detrend_s`` seconds when > 0): returns ``(A, f)`` (peak amplitude, Hz)."""
    m = np.isfinite(y)
    t, y = t[m], y[m].copy()
    if len(t) < 8:
        return 0.0, 0.0
    if detrend_s > 0:
        dt = np.median(np.diff(t))
        k = max(1, int(detrend_s / dt))
        pad = np.pad(y, (k, k), mode='edge')
        cs = np.cumsum(np.concatenate([[0.0], pad]))
        y = y - (cs[2 * k + 1:] - cs[:-2 * k - 1]) / (2 * k + 1)
    else:
        y = y - np.mean(y)
    best = (0.0, 0.0, -1.0)
    for f in np.arange(rate_lo, rate_hi, 0.01):
        X = np.stack([np.sin(2 * np.pi * f * t), np.cos(2 * np.pi * f * t)], axis=1)
        coef, res, *_ = np.linalg.lstsq(X, y, rcond=None)
        e = float(np.sum((X @ coef - y) ** 2))
        if best[2] < 0 or e < best[2]:
            best = (float(np.hypot(*coef)), float(f), e)
    return best[0], best[1]


def snr_db(ref: np.ndarray, test: np.ndarray) -> float:
    r, t = _f(ref), _f(test)
    n = min(len(r), len(t))
    e = np.sum((r[:n] - t[:n]) ** 2)
    return float('inf') if e == 0 else 10.0 * math.log10(np.sum(r[:n] ** 2) / e)


def rms_db(x: np.ndarray) -> float:
    a = _f(x)
    return 20.0 * math.log10(max(1e-12, float(np.sqrt(np.mean(a ** 2)))))


def envelope(x: np.ndarray, sr: int, win_s: float = 0.010) -> tuple[np.ndarray, np.ndarray]:
    """RMS envelope every ``win_s`` (times, rms)."""
    a = _f(x)
    n = max(1, int(win_s * sr))
    m = len(a) // n
    e = np.sqrt(np.mean(a[:m * n].reshape(m, n) ** 2, axis=1))
    return (np.arange(m) + 0.5) * n / sr, e


def spectral_centroid(x: np.ndarray, sr: int) -> float:
    a = _f(x)
    X = np.abs(np.fft.rfft(a * np.hanning(len(a)))) ** 2
    f = np.fft.rfftfreq(len(a), 1.0 / sr)
    return float(np.sum(f * X) / max(1e-20, np.sum(X)))


def band_energy_ratio(x: np.ndarray, sr: int, lo: float, hi: float) -> float:
    a = _f(x)
    X = np.abs(np.fft.rfft(a)) ** 2
    f = np.fft.rfftfreq(len(a), 1.0 / sr)
    return float(np.sum(X[(f >= lo) & (f < hi)]) / max(1e-20, np.sum(X)))


def harmonicity(x: np.ndarray, sr: int) -> float:
    """Mean peak normalised autocorrelation over voiced-looking frames (1 = perfectly periodic)."""
    t, f = f0_acf(x, sr, vthr=0.0)
    return float(np.mean(f > 0)) if len(f) else 0.0


def voiced_fraction(x: np.ndarray, sr: int, vthr: float = 0.6) -> float:
    t, f = f0_acf(x, sr, vthr=vthr)
    a = _f(x)
    return float(np.mean(f > 0)) if len(f) else 0.0


def synth_vowel(sr: int, f0: float = 120.0, seconds: float = 2.0, formants=((700, 80), (1200, 90), (2600, 120)),
                f0_curve=None, amp: float = 0.3) -> np.ndarray:
    """A steady synthetic vowel for exact tests: band-limited additive harmonics (-12 dB/octave
    source tilt) shaped by formant resonances. ``f0_curve(t_s) -> Hz`` overrides ``f0``.
    Returns float with peak ``amp``."""
    n = int(seconds * sr)
    t = np.arange(n) / sr
    f = np.full(n, float(f0)) if f0_curve is None else np.asarray([f0_curve(v) for v in t], dtype=np.float64)
    ph = 2.0 * np.pi * np.cumsum(f) / sr
    y = np.zeros(n)
    kmax = int(0.45 * sr / max(1.0, float(np.min(f))))
    for k in range(1, kmax + 1):
        fk = k * f
        g = 1.0 / (k * k) ** 0.5
        for fc, bw in formants:
            g = g * (1.0 + 8.0 / (1.0 + ((fk - fc) / (0.5 * bw)) ** 2))
        y += np.where(fk < 0.45 * sr, g * np.sin(k * ph), 0.0)
    return y / (np.max(np.abs(y)) + 1e-12) * amp


def vibrato_measure(x: np.ndarray, sr: int, ref: np.ndarray, fmax: float = 400.0, win_s: float = 0.025
                    ) -> tuple[float, float]:
    """``(depth_cents, rate_hz)`` of the pitch modulation of ``x`` relative to ``ref`` (the same
    signal without vibrato), corrected for the analysis window's averaging
    (``sin(pi f W)/(pi f W)``)."""
    t, f = f0_acf(x, sr, fmax=fmax, win_s=win_s, hop_s=0.002)
    t0, f0 = f0_acf(ref, sr, fmax=fmax, win_s=win_s, hop_s=0.002)
    n = min(len(f), len(f0))
    c = cents(f[:n]) - cents(f0[:n])
    a, rate = fit_sine(t[:n], c, 0.5, 15.0)
    z = math.pi * rate * win_s
    att = math.sin(z) / z if z > 0 else 1.0
    return a / att, rate


def cycle_pitch(x: np.ndarray, sr: int, f0: float, lo: float = 0.6, hi: float = 1.6) -> tuple[np.ndarray, np.ndarray]:
    """Per-cycle pitch of a signal whose fundamental stays within ``lo..hi`` times ``f0``:
    zero-phase band-pass around the fundamental, then the times of upward zero crossings
    (linearly interpolated). Returns ``(times_s, f_hz)`` with one entry per cycle."""
    a = _f(x)
    X = np.fft.rfft(a)
    f = np.fft.rfftfreq(len(a), 1.0 / sr)
    X[(f < lo * f0) | (f > hi * f0)] = 0.0
    y = np.fft.irfft(X, len(a))
    i = np.nonzero((y[:-1] < 0.0) & (y[1:] >= 0.0))[0]
    tz = (i + y[i] / (y[i] - y[i + 1])) / sr
    per = np.diff(tz)
    return 0.5 * (tz[1:] + tz[:-1]), 1.0 / per


def vibrato_exact(x: np.ndarray, sr: int, f0: float, skip_s: float = 0.15) -> tuple[float, float]:
    """``(depth_cents, rate_hz)`` of a vibrato on a steady tone of nominal ``f0`` (per-cycle
    zero-crossing pitch, sine fit; the first and last ``skip_s`` are ignored)."""
    t, f = cycle_pitch(x, sr, f0)
    m = (t > skip_s) & (t < len(x) / sr - skip_s)
    c = 1200.0 * np.log2(f[m] / f0)
    return fit_sine(t[m], c, 0.5, 15.0)
