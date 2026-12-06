"""Shared helpers of the emotion styles (C twin: ``fxdsp/fx_emo.c``).

Determinism rules, so that the C library reaches the same decisions:

* a value that decides anything (a threshold, an index, a choice of grain) comes from exact IEEE
  operations in a fixed order (``+ - * / sqrt``, sums in index order via ``cumsum``) or from the
  C library's own functions through :mod:`math` (:func:`vmap`), never from numpy's vectorised
  transcendentals or its pairwise ``sum``;
* every random number comes from the counter generator :mod:`voiceforge.fx.rng` (:class:`Rand`);
* signal values (noise colours, filters, envelopes) may use numpy freely: rounding differences
  there stay far below one LSB of the output, and nothing downstream decides on them (loudness
  matching uses a soft frame weight, see :func:`active_rms`).
"""
from __future__ import annotations

import math
from typing import Callable, Sequence

import numpy as np

from .. import rng as R
from ..pitch import iround
from ..stages import BQ_HP, BQ_HSHELF, BQ_LP, BQ_PEAK, Ctx, WhisperStage, _fftconv, biquad, cascade_ir

__all__ = ['CR', 'TWO_PI', 'BQ_HP', 'BQ_LP', 'BQ_PEAK', 'BQ_HSHELF', 'SHELF_Q', 'iround', 'vmap', 'seqsum', 'lin01',
           'smoothstep', 'median', 'percentile', 'Rand', 'frame_hop', 'frame_energy', 'db10', 'box', 'smooth_noise',
           'spectral_env', 'shaped_noise', 'band_mag', 'tilt', 'bq', 'soft_limit', 'active_rms', 'whisper',
           'pre_emphasis', 'shout', 'finish', 'interp_pts', 'to_rate']

CR = 1000                        # control rate of the emotion curves (points per second)
TWO_PI = 2.0 * math.pi
SHELF_Q = 0.7071067811865476     # RBJ shelf slope S = 1


# =============================================================================================
# exact arithmetic helpers
# =============================================================================================
def vmap(fn: Callable[[float], float], a) -> np.ndarray:
    """``fn`` (a :mod:`math` function) on every element: the C library's own result, bit for bit."""
    a = np.asarray(a, dtype=np.float64)
    return np.fromiter((fn(float(v)) for v in a.ravel()), np.float64, a.size).reshape(a.shape)


def seqsum(a) -> float:
    """Sum in index order (C: a plain loop); numpy's ``sum`` adds pairwise."""
    a = np.asarray(a, dtype=np.float64)
    return float(np.cumsum(a)[-1]) if a.size else 0.0


def lin01(m: int) -> np.ndarray:
    """``m`` points from 0 to 1: ``i / (m - 1)``."""
    if m <= 1:
        return np.zeros(max(int(m), 0))
    return np.arange(m, dtype=np.float64) / (m - 1)


def smoothstep(u) -> np.ndarray:
    u = np.clip(np.asarray(u, dtype=np.float64), 0.0, 1.0)
    return u * u * (3.0 - 2.0 * u)


def median(v: Sequence[float]) -> float:
    s = np.sort(np.asarray(v, dtype=np.float64))
    n = len(s)
    if n == 0:
        return 0.0
    h = n // 2
    return float(s[h]) if n & 1 else float((s[h - 1] + s[h]) / 2.0)


def percentile(v: Sequence[float], q: float) -> float:
    """Linear-interpolation percentile (``s[lo] + (s[hi] - s[lo]) * g``)."""
    s = np.sort(np.asarray(v, dtype=np.float64))
    n = len(s)
    if n == 0:
        return 0.0
    h = (n - 1) * (q / 100.0)
    lo = int(math.floor(h))
    hi = min(lo + 1, n - 1)
    return float(s[lo] + (s[hi] - s[lo]) * (h - lo))


def interp_pts(u: np.ndarray, xs: Sequence[float], ys: Sequence[float]) -> np.ndarray:
    """Piecewise-linear ``ys`` over increasing ``xs`` at ``u`` (held flat outside); the formula
    ``y[j] + (y[j+1] - y[j]) * ((u - x[j]) / (x[j+1] - x[j]))``."""
    u = np.asarray(u, dtype=np.float64)
    xs = np.asarray(xs, dtype=np.float64)
    ys = np.asarray(ys, dtype=np.float64)
    j = np.clip(np.searchsorted(xs, u, side='right') - 1, 0, len(xs) - 2)
    x0, x1, y0, y1 = xs[j], xs[j + 1], ys[j], ys[j + 1]
    out = y0 + (y1 - y0) * ((u - x0) / (x1 - x0))
    out = np.where(u <= xs[0], ys[0], out)
    return np.where(u >= xs[-1], ys[-1], out)


def to_rate(curve: np.ndarray, n: int, sr: int) -> np.ndarray:
    """A control-rate curve (``CR`` points per second) read at every one of ``n`` samples."""
    p = np.arange(n, dtype=np.float64) * CR / sr
    k = np.minimum(np.floor(p).astype(np.int64), len(curve) - 2)
    fr = p - k
    return curve[k] + (curve[k + 1] - curve[k]) * fr


class Rand:
    """Sequential random draws from one counter stream (C: ``fx_emo_rand``). Draw *i* uses the
    counter values ``4i .. 4i+3`` (a normal is their Irwin-Hall sum, a uniform the first), so the
    draws of one stream never share values."""

    def __init__(self, seed: int, eff: int, sub: int):
        self.seed = int(seed) & 0xFFFFFFFF
        self.strm = R.stream(int(eff), R.P_EMOTION, int(sub))
        self.i = 0

    def uniform(self) -> float:
        v = R.uniform(self.seed, self.strm, 4 * self.i)
        self.i += 1
        return v

    def normal(self) -> float:
        v = R.gauss(self.seed, self.strm, self.i)
        self.i += 1
        return v

    def uniforms(self, n: int) -> np.ndarray:
        i0 = self.i
        self.i += n
        return R.uniform_at(self.seed, self.strm, np.arange(i0, i0 + n, dtype=np.uint64) * np.uint64(4))

    def normals(self, n: int) -> np.ndarray:
        i0 = self.i
        self.i += n
        u = R.uniform_array(self.seed, self.strm, 4 * i0, 4 * n).reshape(n, 4)
        return (((u[:, 0] + u[:, 1]) + u[:, 2]) + u[:, 3] - 2.0) * 1.7320508075688772

    def sub_seed(self) -> int:
        """A seed (1 .. 2**30) for a nested generator."""
        v = R.u64(self.seed, self.strm, 4 * self.i)
        self.i += 1
        return int(v >> 34) + 1


# =============================================================================================
# frames, smoothing, noise
# =============================================================================================
def frame_hop(sr: int) -> int:
    """5 ms frames (the pitch tracker's hop, so frame k of both is centred on sample ``k*hop``)."""
    return max(1, iround(sr * 0.005))


def frame_energy(x: np.ndarray, sr: int) -> np.ndarray:
    """Mean square of 25 ms windows centred on every frame (``len(x)//hop + 1`` frames)."""
    h = frame_hop(sr)
    w = iround(sr * 0.025)
    x = np.asarray(x, dtype=np.float64)
    n = len(x) // h + 1
    xp = np.concatenate([np.zeros(w), x, np.zeros(w)])
    c = np.concatenate([[0.0], np.cumsum(xp * xp)])
    idx = np.arange(n) * h + w
    a = np.clip(idx - w // 2, 0, len(xp))
    b = np.clip(idx + w // 2, 0, len(xp))
    return (c[b] - c[a]) / np.maximum(1, b - a)


def db10(e: np.ndarray) -> np.ndarray:
    return vmap(lambda v: 10.0 * math.log10(v + 1e-12), e)


def box(v: np.ndarray, n: int) -> np.ndarray:
    """Centred moving average over ``n`` values, edges held (running sums)."""
    v = np.asarray(v, dtype=np.float64)
    if n <= 1 or len(v) == 0:
        return v.copy()
    vp = np.concatenate([np.full(n // 2, v[0]), v, np.full(n - 1 - n // 2, v[-1])])
    c = np.concatenate([[0.0], np.cumsum(vp)])
    return (c[n:] - c[:-n]) / n


def smooth_noise(n: int, fs: float, rate_hz: float, rnd: Rand, order: int = 2) -> np.ndarray:
    """Band-limited random curve of ``n`` points at ``fs`` points per second (about ``rate_hz``
    wiggles per second), unit RMS."""
    step = max(1, int(fs / (rate_hz * 2.0)))
    m = n // step + 4
    pts = rnd.normals(m)
    if n <= 0:
        return np.zeros(0)
    i = np.arange(n)
    k = i // step
    y = pts[k] + (pts[k + 1] - pts[k]) * ((i - k * step) / step)
    for _ in range(order):
        y = box(y, step)
    mu = seqsum(y) / n
    d = y - mu
    s = math.sqrt(seqsum(d * d) / n)
    return y / s if s > 0.0 else y


def spectral_env(seg: np.ndarray, sr: int, nfft: int = 1024, lifter_s: float = 0.0022) -> np.ndarray:
    """Smoothed magnitude envelope (``nfft//2 + 1`` bins) of a voiced stretch (cepstral smoothing)."""
    seg = np.asarray(seg, dtype=np.float64)
    if len(seg) < nfft:
        seg = np.concatenate([seg, np.zeros(nfft - len(seg))])
    hop = nfft // 4
    fr = 1 + (len(seg) - nfft) // hop
    idx = np.arange(nfft)[None, :] + hop * np.arange(fr)[:, None]
    P = np.mean(np.abs(np.fft.rfft(seg[idx] * np.hanning(nfft), axis=1)) ** 2, axis=0) + 1e-12
    c = np.fft.irfft(np.log(P), nfft)
    q = max(5, int(lifter_s * sr))
    lift = np.zeros(nfft)
    lift[:q] = 1.0
    lift[-q + 1:] = 1.0
    lift[q - 4:q] = np.linspace(1, 0, 4)
    return np.exp(0.5 * np.fft.rfft(c * lift, nfft).real)


def shaped_noise(n: int, sr: int, mag: np.ndarray, rnd: Rand, nfft: int = 1024) -> np.ndarray:
    """White noise through a magnitude envelope (zero-phase FIR), unit RMS."""
    if n <= 0:
        return np.zeros(0)
    h = np.fft.irfft(mag, nfft)
    h = np.roll(h, nfft // 2) * np.hanning(nfft)
    w = rnd.normals(n + nfft)
    y = _fftconv(w, h, nfft + n)[nfft:nfft + n]
    s = math.sqrt(seqsum(y * y) / n)
    return y / s if s > 0.0 else y


def band_mag(sr: int, nfft: int, peaks: Sequence[tuple[float, float, float]], floor: float = 0.02,
             hp: float = 0.0, lp: float = 0.0) -> np.ndarray:
    """A magnitude envelope from ``(freq, bandwidth, gain)`` resonances, optional HP/LP."""
    f = np.fft.rfftfreq(nfft, 1.0 / sr)
    m = np.full_like(f, floor)
    for fc, bw, g in peaks:
        m += g / (1.0 + ((f - fc) / (bw / 2.0)) ** 2)
    if hp > 0.0:
        m *= 1.0 / np.sqrt(1.0 + (hp / np.maximum(f, 1.0)) ** 4)
    if lp > 0.0:
        m *= 1.0 / np.sqrt(1.0 + (f / lp) ** 4)
    return m


def tilt(mag: np.ndarray, sr: int, nfft: int, db_per_oct: float, f0: float = 1000.0) -> np.ndarray:
    f = np.fft.rfftfreq(nfft, 1.0 / sr)
    g = np.ones_like(f)
    above = f > f0
    g[above] = 10.0 ** (db_per_oct * np.log2(f[above] / f0) / 20.0)
    return mag * g


# =============================================================================================
# filters and dynamics
# =============================================================================================
def bq(x: np.ndarray, sr: int, *sections: tuple[int, float, float, float]) -> np.ndarray:
    """A cascade of RBJ biquads ``(kind, freq, q, gain_db)`` over ``x`` (same length)."""
    x = np.asarray(x, dtype=np.float64)
    if len(x) == 0:
        return x.copy()
    secs = [biquad(k, f, q, g, sr) for k, f, q, g in sections]
    return _fftconv(x, cascade_ir(secs), len(x))


def soft_limit(y: np.ndarray, ceiling: float = 0.97) -> np.ndarray:
    a = np.abs(y)
    k = 0.8 * ceiling
    r = ceiling - k
    out = np.asarray(y, dtype=np.float64).copy()
    over = a > k
    out[over] = np.sign(y[over]) * (k + r * np.tanh((a[over] - k) / r))
    return out


def active_rms(y: np.ndarray, sr: int) -> float:
    """RMS of the sounding part: frames down to 35 dB below the loudest count fully, frames more
    than 41 dB down not at all, a smooth weight in between (so the result is continuous in the
    signal and tiny rounding differences can't move a frame in or out)."""
    e = frame_energy(y, sr)
    if len(e) == 0:
        return 1e-9
    top = float(np.max(e))
    if not top > 0.0:
        return 1e-9
    d = db10(e) - 10.0 * math.log10(top + 1e-12)
    w = smoothstep((d + 41.0) / 6.0)
    sw = seqsum(w)
    return math.sqrt(seqsum(w * e) / sw) if sw > 0.0 else 1e-9


def whisper(y: np.ndarray, sr: int, seed: int, eff: int, lowcut: float = 250.0, smooth: float = 400.0) -> np.ndarray:
    """VoiceForge's whisper (random-phase STFT) of ``y``, full wet."""
    return WhisperStage(eff, 1.0, lowcut, smooth, sr).run(np.asarray(y, dtype=np.float64), Ctx(sr, seed))


def pre_emphasis(w: np.ndarray, a: float = 0.85) -> np.ndarray:
    if len(w) == 0:
        return w.copy()
    return np.concatenate([[w[0]], w[1:] - a * w[:-1]])


def shout(y: np.ndarray, sr: int, drive_db: float = 9.0) -> np.ndarray:
    """Shouted colour: no rumble, more presence, driven into a soft clip."""
    z = bq(y, sr, (BQ_HP, 140.0, 0.707, 0.0))
    z = bq(z, sr, (BQ_PEAK, min(2500.0, 0.22 * sr), 1.0, 6.0))
    g = 10.0 ** (drive_db / 20.0)
    s = math.sqrt(seqsum(z * z) / max(1, len(z))) + 1e-12
    return np.tanh(z / s * 0.3 * g) * s / (0.3 * g) * 1.6


def finish(y: np.ndarray, sr: int, ref_rms: float) -> np.ndarray:
    """Match the active loudness to ``ref_rms`` and soft-limit the peaks."""
    r = active_rms(y, sr)
    return soft_limit(y * (ref_rms / max(r, 1e-9)), 0.97)
