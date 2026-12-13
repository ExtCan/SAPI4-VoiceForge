"""Building blocks of the Wave Synth: waves, noises, resonators, a resonant filter, LFOs and the finish.

numpy only. The recursive filters run as plain loops over Python floats, which is fast enough for a line of
speech (the live engine for MS Agent is to do the same in C). Every function is deterministic: randomness
comes from the generator it is given.
"""
from __future__ import annotations

import math
from typing import Any, Tuple

import numpy as np

__all__ = ['box', 'resonator_coefs', 'run_resonator', 'peak_gain', 'polyblep', 'source_wave', 'noise',
           'quantize_semitones', 'lfo_wave', 'held_random', 'follow', 'impulse_response', 'fft_filter', 'svf',
           'delayed', 'level', 'soft_limit', 'dc_block', 'SOURCES', 'NOISES', 'LFO_SHAPES', 'FILTER_MODES']

#: the waves a voice can buzz with ('none' whispers)
SOURCES = ('glottal', 'impulse', 'saw', 'square', 'pulse', 'triangle', 'sine', 'none')
#: the noises: white, and the shift-register noise of old game consoles (long, or short and metallic)
NOISES = ('white', 'lfsr', 'lfsr_short')
LFO_SHAPES = ('sine', 'triangle', 'square', 'saw', 'random', 'smooth')
FILTER_MODES = ('lowpass', 'highpass', 'bandpass', 'notch')


def box(x: np.ndarray, n: int) -> np.ndarray:
    """A moving average over ``n`` samples, centred, the ends held."""
    if n <= 1:
        return x
    k = np.ones(n) / n
    pad = n // 2
    xp = np.concatenate([np.full(pad, x[0]), x, np.full(n - pad - 1, x[-1])])
    return np.convolve(xp, k, mode='valid')


def resonator_coefs(F: Any, BW: Any, fs: int) -> Tuple[Any, Any, Any]:
    """Klatt's resonator: A, B, C for centre ``F`` and bandwidth ``BW`` (Hz; numbers or arrays)."""
    F = np.minimum(np.asarray(F, float), 0.45 * fs)
    BW = np.maximum(np.asarray(BW, float), 20.0)
    C = -np.exp(-2 * np.pi * BW / fs)
    B = 2 * np.exp(-np.pi * BW / fs) * np.cos(2 * np.pi * F / fs)
    A = 1 - B - C
    return A, B, C


def run_resonator(x: Any, A: Any, B: Any, C: Any) -> np.ndarray:
    """y[n] = A[n] x[n] + B[n] y[n-1] + C[n] y[n-2] (A, B, C arrays or numbers)."""
    n = len(x)
    xs = np.asarray(x, float).tolist()
    As = (np.broadcast_to(A, (n,))).tolist() if np.ndim(A) else [float(A)] * n
    Bs = (np.broadcast_to(B, (n,))).tolist() if np.ndim(B) else [float(B)] * n
    Cs = (np.broadcast_to(C, (n,))).tolist() if np.ndim(C) else [float(C)] * n
    out = [0.0] * n
    y1 = y2 = 0.0
    for i in range(n):
        v = As[i] * xs[i] + Bs[i] * y1 + Cs[i] * y2
        y2 = y1
        y1 = v
        out[i] = v
    return np.array(out)


def peak_gain(A: Any, B: Any, C: Any, F: Any, fs: int) -> Any:
    """The resonator's gain at its centre."""
    w = 2 * np.pi * np.minimum(F, 0.45 * fs) / fs
    z1 = np.exp(-1j * w)
    return np.abs(A / (1 - B * z1 - C * z1 * z1))


def polyblep(t: np.ndarray, dt: np.ndarray) -> np.ndarray:
    y = np.zeros_like(t)
    m = t < dt
    x = t[m] / dt[m]
    y[m] = x + x - x * x - 1
    m2 = t > 1 - dt
    x = (t[m2] - 1) / dt[m2]
    y[m2] = x * x + x + x + 1
    return y


def source_wave(kind: str, f0: np.ndarray, fs: int, duty: Any = 0.5) -> np.ndarray:
    """One buzz per pitch period, shaped as ``kind`` (:data:`SOURCES`); ``duty``: the pulse width (a number or one
    per sample)."""
    dt = np.clip(f0 / fs, 1e-6, 0.5)
    ph = np.cumsum(dt) % 1.0
    if kind == 'glottal':                              # Rosenberg pulse, then the lips (a difference)
        tp, tn = 0.42, 0.16
        g = np.where(ph < tp, 0.5 * (1 - np.cos(np.pi * ph / tp)),
                     np.where(ph < tp + tn, np.cos(np.pi * (ph - tp) / (2 * tn)), 0.0))
        return np.diff(g, prepend=0.0) * 8.0
    if kind == 'impulse':                              # one click per period, softened: the classic buzz
        imp = np.zeros_like(ph)
        wraps = np.nonzero(np.diff(ph, prepend=ph[0]) < 0)[0]
        imp[wraps] = 1.0
        A, B, C = resonator_coefs(0.0, 100.0, fs)
        y = run_resonator(imp, A, B, C)
        return np.diff(y, prepend=0.0) * 6.0
    if kind == 'saw':
        return (2 * ph - 1 - polyblep(ph, dt)) * 0.6
    if kind == 'square':
        sq = np.where(ph < 0.5, 1.0, -1.0) + polyblep(ph, dt) - polyblep((ph + 0.5) % 1.0, dt)
        return sq * 0.45
    if kind == 'pulse':
        return (np.where(ph < duty, 1.0, 0.0) - duty) * 0.8
    if kind == 'triangle':
        return (1 - 4 * np.abs(ph - 0.5)) * 0.8
    if kind == 'sine':
        return np.sin(2 * np.pi * ph)
    if kind == 'none':
        return np.zeros_like(ph)
    raise ValueError('unknown wave %r' % kind)


def noise(kind: str, n: int, fs: int, rng: Any) -> np.ndarray:
    """``n`` samples of white noise or of a 15-bit shift register (:data:`NOISES`)."""
    if kind == 'white':
        return rng.standard_normal(n) * 0.5
    if kind in ('lfsr', 'lfsr_short'):                 # as in old game consoles; the short one sounds metallic
        tap = 6 if kind == 'lfsr_short' else 1
        out = [0.0] * n
        reg = 1
        clock = 0.9 * fs
        acc = 0.0
        bit = 1.0
        for i in range(n):
            acc += clock / fs
            while acc >= 1.0:
                acc -= 1.0
                fb = (reg ^ (reg >> tap)) & 1
                reg = (reg >> 1) | (fb << 14)
                bit = 1.0 if reg & 1 else -1.0
            out[i] = bit
        return np.array(out) * 0.5
    raise ValueError('unknown noise %r' % kind)


def quantize_semitones(f0: np.ndarray, ref: float = 440.0) -> np.ndarray:
    """Every pitch moved to the nearest whole note (equal temperament, A = ``ref``)."""
    st = np.round(12 * np.log2(np.maximum(f0, 1) / ref))
    return ref * 2 ** (st / 12.0)


def lfo_wave(shape: str, rate: float, n: int, fs: int, rng: Any, phase: float = 0.0) -> np.ndarray:
    """A low-frequency oscillator, -1..1: sine, triangle, square, saw (rising), random (a new value every cycle,
    held: sample and hold) or smooth (random values joined smoothly)."""
    t = np.arange(n) / float(fs)
    ph = (rate * t + phase) % 1.0
    if shape == 'sine':
        return np.sin(2 * np.pi * ph)
    if shape == 'triangle':
        return 1.0 - 4.0 * np.abs(ph - 0.5)
    if shape == 'square':
        return np.where(ph < 0.5, 1.0, -1.0)
    if shape == 'saw':
        return 2.0 * ph - 1.0
    if shape in ('random', 'smooth'):
        k = np.floor(rate * t + phase).astype(int)
        vals = rng.uniform(-1.0, 1.0, int(k.max()) + 2 if n else 1)
        if shape == 'random':
            return vals[k]
        frac = (rate * t + phase) % 1.0
        w = 0.5 - 0.5 * np.cos(np.pi * frac)               # cosine joins
        return vals[k] * (1 - w) + vals[k + 1] * w
    raise ValueError('unknown LFO shape %r' % shape)


def held_random(n: int, fs: int, seconds: float, rng: Any) -> np.ndarray:
    """Random values, -1..1, each held for ``seconds``."""
    h = max(1, int(seconds * fs))
    v = rng.uniform(-1.0, 1.0, n // h + 2)
    return v[np.arange(n) // h]


def follow(x: np.ndarray, fs: int, seconds: float) -> np.ndarray:
    """A one-pole smoother with the time constant ``seconds``."""
    r = math.exp(-1.0 / (seconds * fs))
    xs = x.tolist()
    out = [0.0] * len(xs)
    y = 0.0
    for i, v in enumerate(xs):
        y = v + r * (y - v)
        out[i] = y
    return np.array(out)


def impulse_response(A: Any, B: Any, C: Any, bw: float, fs: int) -> np.ndarray:
    """The resonator's impulse response, long enough to die away (to 1e-9)."""
    r = math.exp(-math.pi * max(bw, 1.0) / fs)
    L = int(min(fs * 2, 20.7 / max(1e-9, -math.log(r)))) + 8
    imp = np.zeros(L)
    imp[0] = 1.0
    return run_resonator(imp, A, B, C)


def fft_filter(x: np.ndarray, h: np.ndarray) -> np.ndarray:
    """``x`` through the filter whose impulse response is ``h`` (as long as ``x``)."""
    m = len(x) + len(h) - 1
    nf = 1 << (m - 1).bit_length()
    return np.fft.irfft(np.fft.rfft(x, nf) * np.fft.rfft(h, nf), nf)[:len(x)]


def svf(x: np.ndarray, fs: int, cutoff: Any, resonance: float, mode: str) -> np.ndarray:
    """A resonant state-variable filter (Simper's, :data:`FILTER_MODES`): ``cutoff`` in Hz (a number or one per
    sample), ``resonance`` the Q: 0.5 (none), 0.707 (flat), up to 20 (it rings)."""
    n = len(x)
    fc = np.clip(np.broadcast_to(np.asarray(cutoff, float), (n,)), 20.0, 0.45 * fs)
    g = np.tan(np.pi * fc / fs)
    k = 1.0 / max(0.5, float(resonance))
    a1 = 1.0 / (1.0 + g * (g + k))
    a2 = g * a1
    a3 = g * a2
    a1l, a2l, a3l, xs = a1.tolist(), a2.tolist(), a3.tolist(), np.asarray(x, float).tolist()
    low = [0.0] * n
    band = [0.0] * n
    ic1 = ic2 = 0.0
    for i in range(n):
        v3 = xs[i] - ic2
        v1 = a1l[i] * ic1 + a2l[i] * v3
        v2 = ic2 + a2l[i] * ic1 + a3l[i] * v3
        ic1 = 2.0 * v1 - ic1
        ic2 = 2.0 * v2 - ic2
        low[i] = v2
        band[i] = v1
    lo, bd = np.array(low), np.array(band)
    if mode == 'lowpass':
        return lo
    if mode == 'bandpass':
        return bd * k                                  # unity gain at the centre
    hi = np.asarray(x, float) - k * bd - lo
    if mode == 'highpass':
        return hi
    if mode == 'notch':
        return lo + hi
    raise ValueError('unknown filter mode %r' % mode)


def delayed(y: np.ndarray, delay: np.ndarray) -> np.ndarray:
    """``y`` read ``delay`` samples back (fractional, linear), zero before the start."""
    idx = np.arange(len(y)) - delay
    return np.interp(idx, np.arange(len(y)), y, left=0.0, right=0.0)


def level(y: np.ndarray, db: float) -> np.ndarray:
    """``y`` scaled so that its sounding part has the RMS level ``db`` (dB of full scale)."""
    live = np.abs(y) > 1e-4 * (np.max(np.abs(y)) if len(y) else 1)
    rms = math.sqrt(float(np.mean(y[live] ** 2))) if live.any() else 1.0
    return y * (10 ** (db / 20.0) / max(rms, 1e-9))


def soft_limit(y: np.ndarray, ceiling: float = 0.95, knee: float = 0.7) -> np.ndarray:
    """Unchanged below ``knee``; above it the peaks bend smoothly towards ``ceiling`` (never past it)."""
    a = np.abs(y)
    over = a > knee
    if over.any():
        room = ceiling - knee
        y = y.copy()
        y[over] = np.sign(y[over]) * (knee + room * np.tanh((a[over] - knee) / room))
    return y


def dc_block(y: np.ndarray, fs: int, hz: float = 20.0) -> np.ndarray:
    """Remove the offset (square waves and fading oscillators have one) but keep silence silent."""
    r = math.exp(-2 * math.pi * hz / fs)
    xs = y.tolist()
    out = [0.0] * len(xs)
    x1 = y1 = 0.0
    for i, x in enumerate(xs):
        y1 = x - x1 + r * y1
        x1 = x
        out[i] = y1
    return np.array(out)
