"""Processing stages of a compiled chain (numpy reference of ``fx_stages.c``; section 10).

A user effect expands into one or more stages (``compiler.py``). Every stage maps a float signal
of length N to N aligned samples; a stage with look-ahead ``latency`` L reads at most L samples
past the sample it produces (zeros beyond the end), which is exactly what the streaming C stage
can see when it emits that sample. Stages:

* :class:`BiquadStage`  - cascade of RBJ biquads (C: transposed direct form II; numpy: the cascade's
  impulse response, truncated below 1e-15 of its peak, FFT-convolved);
* :class:`ModDelayStage` - LFO-modulated delay taps (chorus, warble), Catmull-Rom interpolation;
* :class:`AmpModStage`  - gain curves (tremolo, laugh pulses, sob catches, gurgle);
* :class:`ShapeStage`   - drive (tanh), bitcrush (sample-and-hold + quantiser), ring modulator;
* :class:`EchoStage` / :class:`ReverbStage` - feedback delays (Freeverb-style combs + allpasses
  with a two-tap FIR damping in the loop; numpy computes them chunk by chunk);
* :class:`DynamicsStage` - frame-based RMS compressor (5 ms frames, attack/release in dB);
* :class:`NoiseStage`   - filtered seeded noise scaled by the input envelope and/or a trigger
  envelope (breath, gasps, aspiration, line hiss, static, crackle);
* :class:`WhisperStage` - STFT with sqrt-Hann windows, 75 % overlap, smoothed magnitude and
  seeded random phase;
* :class:`BubbleStage`  - rising damped sine blips at seeded random times.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

import numpy as np

from . import rng
from .events import Event, last_trigger, trigger_list
from .pitch import (CRY_SOB_S, TWO_PI, PsolaConfig, cry_cursor, cry_sob, hyst_burst, hyst_cursor, iround,
                    run_psola)

IR_EPS = 1e-15
IR_MAX = 1 << 17


@dataclass
class Ctx:
    """What every stage gets: sample rate, seed, events (aligned positions); the emotion styles also
    the line's text and the syllable kit (voiceforge.fx.emotion)."""
    sr: int
    seed: int
    events: list[Event] = field(default_factory=list)
    text: Optional[str] = None
    kit: Any = None


class Stage:
    kind = 'stage'
    latency = 0

    def run(self, x: np.ndarray, ctx: Ctx) -> np.ndarray:  # pragma: no cover - interface
        raise NotImplementedError

    def describe(self) -> str:
        return self.kind


def _pad(x: np.ndarray, before: int, after: int) -> np.ndarray:
    return np.concatenate([np.zeros(before), x, np.zeros(after)])


def _cubic(xp: np.ndarray, pos: np.ndarray) -> np.ndarray:
    k = np.floor(pos).astype(np.int64)
    t = pos - k
    y0, y1, y2, y3 = xp[k - 1], xp[k], xp[k + 1], xp[k + 2]
    return y1 + 0.5 * t * (y2 - y0 + t * (2.0 * y0 - 5.0 * y1 + 4.0 * y2 - y3 + t * (3.0 * (y1 - y2) + y3 - y0)))


# =============================================================================================
# biquads
# =============================================================================================
BQ_LP, BQ_HP, BQ_BP, BQ_PEAK, BQ_LSHELF, BQ_HSHELF = 1, 2, 3, 4, 5, 6


def biquad(kind: int, f: float, q: float, gain_db: float, sr: int) -> tuple[float, float, float, float, float]:
    """RBJ cookbook coefficients ``(b0, b1, b2, a1, a2)`` normalised by a0 (C: ``fx_biquad_design``).
    ``f`` is clamped to 10..0.45*sr, ``q`` to 0.1..30."""
    f = min(max(f, 10.0), 0.45 * sr)
    q = min(max(q, 0.1), 30.0)
    w0 = TWO_PI * f / sr
    cw, sw = math.cos(w0), math.sin(w0)
    al = sw / (2.0 * q)
    A = 10.0 ** (gain_db / 40.0)
    if kind == BQ_LP:
        b0, b1, b2, a0, a1, a2 = (1.0 - cw) / 2.0, 1.0 - cw, (1.0 - cw) / 2.0, 1.0 + al, -2.0 * cw, 1.0 - al
    elif kind == BQ_HP:
        b0, b1, b2, a0, a1, a2 = (1.0 + cw) / 2.0, -(1.0 + cw), (1.0 + cw) / 2.0, 1.0 + al, -2.0 * cw, 1.0 - al
    elif kind == BQ_BP:
        b0, b1, b2, a0, a1, a2 = al, 0.0, -al, 1.0 + al, -2.0 * cw, 1.0 - al
    elif kind == BQ_PEAK:
        b0, b1, b2, a0, a1, a2 = 1.0 + al * A, -2.0 * cw, 1.0 - al * A, 1.0 + al / A, -2.0 * cw, 1.0 - al / A
    elif kind == BQ_LSHELF:
        sa = 2.0 * math.sqrt(A) * al
        b0 = A * ((A + 1.0) - (A - 1.0) * cw + sa)
        b1 = 2.0 * A * ((A - 1.0) - (A + 1.0) * cw)
        b2 = A * ((A + 1.0) - (A - 1.0) * cw - sa)
        a0 = (A + 1.0) + (A - 1.0) * cw + sa
        a1 = -2.0 * ((A - 1.0) + (A + 1.0) * cw)
        a2 = (A + 1.0) + (A - 1.0) * cw - sa
    elif kind == BQ_HSHELF:
        sa = 2.0 * math.sqrt(A) * al
        b0 = A * ((A + 1.0) + (A - 1.0) * cw + sa)
        b1 = -2.0 * A * ((A - 1.0) + (A + 1.0) * cw)
        b2 = A * ((A + 1.0) + (A - 1.0) * cw - sa)
        a0 = (A + 1.0) - (A - 1.0) * cw + sa
        a1 = 2.0 * ((A - 1.0) - (A + 1.0) * cw)
        a2 = (A + 1.0) - (A - 1.0) * cw - sa
    else:
        raise ValueError('unknown biquad kind %r' % kind)
    return b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0


def _section_ir(c: Sequence[float]) -> np.ndarray:
    b0, b1, b2, a1, a2 = c
    out = []
    z1 = z2 = 0.0
    peak = 0.0
    n = 0
    tail = 0.0
    while n < IR_MAX:
        xv = 1.0 if n == 0 else 0.0
        y = b0 * xv + z1
        z1 = b1 * xv - a1 * y + z2
        z2 = b2 * xv - a2 * y
        out.append(y)
        ay = abs(y)
        if ay > peak:
            peak = ay
        n += 1
        if n >= 64 and (n & 63) == 0:
            tail = max(abs(v) for v in out[-64:]) + abs(z1) + abs(z2)
            if tail <= IR_EPS * max(peak, 1e-300):
                break
    return np.asarray(out)


def _fftconv(x: np.ndarray, h: np.ndarray, n_out: int) -> np.ndarray:
    m = len(x) + len(h) - 1
    nfft = 1 << int(math.ceil(math.log2(max(2, m))))
    return np.fft.irfft(np.fft.rfft(x, nfft) * np.fft.rfft(h, nfft), nfft)[:n_out]


def cascade_ir(sections: Sequence[Sequence[float]]) -> np.ndarray:
    """Impulse response of a biquad cascade (truncated per section at 1e-15 of its peak)."""
    h = np.ones(1)
    for c in sections:
        hs = _section_ir(c)
        h = _fftconv(h, hs, len(h) + len(hs) - 1)
    return h


class BiquadStage(Stage):
    kind = 'biquad'

    def __init__(self, sections: Sequence[Sequence[float]], gain: float = 1.0):
        self.sections = [tuple(float(v) for v in s) for s in sections]
        self.gain = float(gain)
        self._ir: Optional[np.ndarray] = None

    def ir(self) -> np.ndarray:
        if self._ir is None:
            self._ir = cascade_ir(self.sections)
        return self._ir

    def run(self, x, ctx):
        if not self.sections:
            return x * self.gain
        return _fftconv(x, self.ir(), len(x)) * self.gain

    def describe(self):
        return 'biquad x%d' % len(self.sections)


def filter_noise(noise: np.ndarray, sections: Sequence[Sequence[float]]) -> np.ndarray:
    if not sections:
        return noise
    return _fftconv(noise, cascade_ir(sections), len(noise))


# =============================================================================================
# modulated delays
# =============================================================================================
class ModDelayStage(Stage):
    """``y = dry*x + sum_v wet_v * x(n - d_v(n))``,
    ``d_v(n) = (base_v + sum_m amp_m*sin(2*pi*f_m*n/sr + ph_m)) * sr/1000`` samples (ms inputs)."""
    kind = 'moddelay'

    def __init__(self, taps: Sequence[tuple[float, float, Sequence[tuple[float, float, float]]]], dry: float):
        self.taps = [(float(b), float(w), [tuple(map(float, c)) for c in comps]) for b, w, comps in taps]
        self.dry = float(dry)

    def max_delay(self, sr: int) -> int:
        m = 0.0
        for base, _, comps in self.taps:
            m = max(m, (base + sum(abs(c[0]) for c in comps)) * sr / 1000.0)
        return int(math.ceil(m)) + 4

    def run(self, x, ctx):
        sr = ctx.sr
        N = len(x)
        D = self.max_delay(sr)
        xp = _pad(x, D + 4, 4)
        n = np.arange(N, dtype=np.float64)
        y = self.dry * x
        for base, wet, comps in self.taps:
            d = np.full(N, base)
            for amp, f, ph in comps:
                d = d + amp * np.sin(TWO_PI * f * n / sr + ph)
            d = d * sr / 1000.0
            y = y + wet * _cubic(xp, (D + 4) + n - d)
        return y


# =============================================================================================
# gain curves
# =============================================================================================
class AmpModStage(Stage):
    """Per-sample gain ``g(n)``; kinds 'tremolo' (depth, rate), 'hyst' (intensity, rate, eff),
    'cry' (intensity, sob_rate, eff), 'gurgle' (amount)."""
    kind = 'ampmod'

    def __init__(self, mode: str, **p: float):
        self.mode = mode
        self.p = p

    def gain(self, N: int, ctx: Ctx) -> np.ndarray:
        sr, p = ctx.sr, self.p
        n = np.arange(N, dtype=np.float64)
        if self.mode == 'tremolo':
            d = p['depth']
            return 1.0 - 0.5 * d * (1.0 - np.sin(TWO_PI * p['rate'] * n / sr))
        if self.mode == 'gurgle':
            g = p['amount']
            return 1.0 - 0.5 * g * (1.0 - np.sin(TWO_PI * 11.0 * n / sr + 2.5 * np.sin(TWO_PI * 1.7 * n / sr)))
        if self.mode == 'hyst':
            i, rate, eff = p['intensity'], p['rate'], int(p['eff'])
            cur = hyst_cursor(ctx.events, sr, ctx.seed, eff)
            times, idx = trigger_list(ctx.events, cur.match, cur.interval, cur.jitter, ctx.seed, cur.stream,
                                      cur.min_gap, float(N))
            g = 1.0 - 0.1 * i * (0.5 - 0.5 * np.cos(TWO_PI * 7.0 * n / sr))
            if len(times):
                lens = np.array([hyst_burst(ctx.seed, eff, int(k), i, sr) for k in idx])
                li = last_trigger(times, n)
                ok = li >= 0
                tau = np.where(ok, n - times[np.maximum(li, 0)], 0.0)
                blen = np.where(ok, lens[np.maximum(li, 0)], 0.0)
                inb = ok & (tau < blen)
                ph = rate * tau / sr
                fr = ph - np.floor(ph)
                h = np.where(fr < 0.08, fr / 0.08, np.exp(-(fr - 0.08) * 4.5))
                g = np.where(inb, 1.0 - 0.85 * i * (1.0 - h), g)
            return g
        if self.mode == 'cry':
            i, eff = p['intensity'], int(p['eff'])
            cur = cry_cursor(ctx.events, sr, ctx.seed, eff, p['sob_rate'])
            times, idx = trigger_list(ctx.events, cur.match, cur.interval, cur.jitter, ctx.seed, cur.stream,
                                      cur.min_gap, float(N))
            g = 1.0 - 0.15 * i * (0.5 - 0.5 * np.sin(TWO_PI * 5.3 * n / sr))
            if len(times):
                sob = np.array([cry_sob(ctx.seed, eff, int(k), i) for k in idx])
                li = last_trigger(times, n)
                ok = li >= 0
                tau = np.where(ok, n - times[np.maximum(li, 0)], 0.0)
                act = ok & sob[np.maximum(li, 0)] & (tau < CRY_SOB_S * sr)
                catch = 1.0 - 0.75 * i * np.exp(-tau / (0.18 * sr)) * (0.5 - 0.5 * np.cos(TWO_PI * 7.5 * tau / sr))
                g = np.where(act, g * catch, g)
            return g
        raise ValueError('unknown ampmod mode %r' % self.mode)

    def run(self, x, ctx):
        return x * self.gain(len(x), ctx)

    def describe(self):
        return 'ampmod %s' % self.mode


# =============================================================================================
# waveshapers
# =============================================================================================
class ShapeStage(Stage):
    """'drive' (``tanh(g x)/tanh(g)``, g = 10^(dB/20)), 'crush' (bits, rate, mix), 'ring'
    (freq, mix, shape 0 sine / 1 square / 2 triangle)."""
    kind = 'shape'

    def __init__(self, mode: str, **p: float):
        self.mode = mode
        self.p = p

    def run(self, x, ctx):
        sr, p = ctx.sr, self.p
        N = len(x)
        if self.mode == 'drive':
            g = 10.0 ** (p['db'] / 20.0)
            return np.tanh(g * x) / math.tanh(g)
        n = np.arange(N, dtype=np.float64)
        if self.mode == 'crush':
            rate = min(max(p['rate'], 1.0), float(sr))
            k = np.floor(n * rate / sr)
            first = np.ones(N, dtype=bool)
            first[1:] = k[1:] != k[:-1]
            src = np.maximum.accumulate(np.where(first, np.arange(N), 0))
            hold = x[src]
            q = 2.0 ** (p['bits'] - 1.0)
            y = np.floor(hold * q + 0.5) / q
            m = p['mix']
            return (1.0 - m) * x + m * y
        if self.mode == 'ring':
            ph = n * p['freq'] / sr
            ph = ph - np.floor(ph)
            shape = int(p['shape'])
            if shape == 1:
                car = np.where(ph < 0.5, 1.0, -1.0)
            elif shape == 2:
                car = 4.0 * np.abs(ph - 0.5) - 1.0
            else:
                car = np.sin(TWO_PI * ph)
            m = p['mix']
            return (1.0 - m) * x + m * x * car
        raise ValueError('unknown shape mode %r' % self.mode)

    def describe(self):
        return 'shape %s' % self.mode


# =============================================================================================
# feedback delays
# =============================================================================================
def _feedback_comb(inp: np.ndarray, D: int, fb: float, d: float) -> np.ndarray:
    """``line[n] = inp[n] + fb*e[n]``, ``e[n] = (1-d)*line[n-D] + d*line[n-D-1]``; returns e."""
    N = len(inp)
    line = np.zeros(N + D + 1)       # line[D+1+n] = line(n), zeros before
    e = np.zeros(N)
    o = D + 1
    for c in range(0, N, D):
        c1 = min(N, c + D)
        ec = (1.0 - d) * line[o + c - D:o + c1 - D] + d * line[o + c - D - 1:o + c1 - D - 1]
        e[c:c1] = ec
        line[o + c:o + c1] = inp[c:c1] + fb * ec
    return e


def _allpass(inp: np.ndarray, D: int, g: float) -> np.ndarray:
    """Freeverb allpass: ``a[n] = in[n] + g*a[n-D]``, ``out[n] = a[n-D] - in[n]``."""
    N = len(inp)
    a = np.zeros(N + D)
    out = np.zeros(N)
    for c in range(0, N, D):
        c1 = min(N, c + D)
        prev = a[c:c1]                     # a[n-D] (offset D)
        a[D + c:D + c1] = inp[c:c1] + g * prev
        out[c:c1] = prev - inp[c:c1]
    return out


class EchoStage(Stage):
    kind = 'echo'

    def __init__(self, delay_ms: float, feedback: float, damping: float, mix: float):
        self.delay_ms, self.fb, self.d, self.mix = delay_ms, feedback, damping, mix

    def D(self, sr: int) -> int:
        return max(1, iround(self.delay_ms * sr / 1000.0))

    def run(self, x, ctx):
        return x + self.mix * _feedback_comb(x, self.D(ctx.sr), self.fb, self.d)


REVERB_COMBS = (1116, 1188, 1277, 1356, 1422, 1491, 1557, 1617)
REVERB_ALLPASSES = (556, 441, 341, 225)
REVERB_IN_GAIN = 0.03
REVERB_WET_GAIN = 2.5        # times sqrt(1 - fb^2): about the dry loudness at any room size
WHISPER_GAIN = 1.632993161855452   # sqrt(8/3): incoherent overlap-add of random-phase frames


class ReverbStage(Stage):
    kind = 'reverb'

    def __init__(self, room: float, damping: float, mix: float, predelay_ms: float):
        self.fb = 0.70 + 0.28 * room
        self.d = 0.4 * damping
        self.mix = mix
        self.predelay_ms = predelay_ms

    @staticmethod
    def delays(sr: int) -> tuple[list[int], list[int], ]:
        s = sr / 44100.0
        return ([max(2, iround(c * s)) for c in REVERB_COMBS], [max(2, iround(a * s)) for a in REVERB_ALLPASSES])

    def pre(self, sr: int) -> int:
        return iround(self.predelay_ms * sr / 1000.0)

    def run(self, x, ctx):
        sr = ctx.sr
        combs, aps = self.delays(sr)
        P = self.pre(sr)
        N = len(x)
        xin = np.concatenate([np.zeros(min(P, N)), x[:max(0, N - P)]]) if P > 0 else x.copy()
        xin = xin * REVERB_IN_GAIN
        wet = np.zeros(len(x))
        for D in combs:
            wet = wet + _feedback_comb(xin, D, self.fb, self.d)
        for D in aps:
            wet = _allpass(wet, D, 0.5)
        wg = REVERB_WET_GAIN * math.sqrt(1.0 - self.fb * self.fb)
        return math.sqrt(1.0 - self.mix) * x + math.sqrt(self.mix) * wg * wet


# =============================================================================================
# envelope follower, dynamics
# =============================================================================================
def follower_hop(sr: int) -> int:
    return max(1, iround(sr * 0.005))


def frame_rms(x: np.ndarray, sr: int, n_frames: int) -> np.ndarray:
    """RMS of frames centred on ``k*He`` over ``[kHe-He, kHe+He)`` (He = 5 ms), k = 0..n_frames-1."""
    he = follower_hop(sr)
    total = (n_frames + 1) * he
    xp = np.concatenate([np.zeros(he), x, np.zeros(max(0, total - len(x)))])[:total + he]
    b = (xp[:(n_frames + 1) * he].reshape(n_frames + 1, he) ** 2).sum(axis=1)   # block j covers [(j-1)He, jHe)
    e = b[:n_frames] + b[1:n_frames + 1]
    return np.sqrt(np.maximum(e, 0.0) / (2 * he))


def interp_frames(v: np.ndarray, N: int, he: int) -> np.ndarray:
    n = np.arange(N)
    k = n // he
    fr = (n - k * he) / he
    return v[k] + fr * (v[k + 1] - v[k])


class DynamicsStage(Stage):
    kind = 'dynamics'

    def __init__(self, threshold: float, ratio: float, attack_ms: float, release_ms: float, makeup: float, sr: int):
        self.thr, self.ratio, self.att, self.rel, self.makeup = threshold, ratio, attack_ms, release_ms, makeup
        self.latency = 2 * follower_hop(sr)

    def gains_db(self, x: np.ndarray, sr: int) -> np.ndarray:
        he = follower_hop(sr)
        nf = len(x) // he + 2
        rms = frame_rms(x, sr, nf)
        aa = 1.0 - math.exp(-he / (self.att * sr / 1000.0))
        ar = 1.0 - math.exp(-he / (self.rel * sr / 1000.0))
        slope = 1.0 - 1.0 / self.ratio
        g = 0.0
        out = np.empty(nf)
        for k in range(nf):
            lvl = 20.0 * math.log10(max(rms[k], 1e-6))
            over = lvl - self.thr
            tgt = -over * slope if over > 0.0 else 0.0
            g += (aa if tgt < g else ar) * (tgt - g)
            out[k] = g
        return out

    def run(self, x, ctx):
        he = follower_hop(ctx.sr)
        gdb = interp_frames(self.gains_db(x, ctx.sr), len(x), he)
        return x * 10.0 ** ((gdb + self.makeup) / 20.0)


# =============================================================================================
# noise
# =============================================================================================
class NoiseStage(Stage):
    """``y = x + filt(noise)*(a*env + b*S + c*env*S + d) + crackle``. ``sched``: 'none',
    'hyst' (breath at each laugh pulse) or 'cry' (gasp after each sob)."""
    kind = 'noise'

    def __init__(self, eff: int, sections: Sequence[Sequence[float]], a: float = 0.0, b: float = 0.0, c: float = 0.0,
                 d: float = 0.0, sched: str = 'none', sched_p: Optional[dict] = None, crackle_p: float = 0.0,
                 crackle_amp: float = 0.0, sr: int = 22050):
        self.eff = eff
        self.sections = [tuple(map(float, s)) for s in sections]
        self.a, self.b, self.c, self.d = a, b, c, d
        self.sched = sched
        self.sp = sched_p or {}
        self.crackle_p, self.crackle_amp = crackle_p, crackle_amp
        self.latency = 2 * follower_hop(sr) if (a != 0.0 or c != 0.0) else 0

    def sched_env(self, N: int, ctx: Ctx) -> np.ndarray:
        sr = ctx.sr
        n = np.arange(N, dtype=np.float64)
        if self.sched == 'hyst':
            i, rate = self.sp['intensity'], self.sp['rate']
            cur = hyst_cursor(ctx.events, sr, ctx.seed, self.eff)
            times, idx = trigger_list(ctx.events, cur.match, cur.interval, cur.jitter, ctx.seed, cur.stream,
                                      cur.min_gap, float(N))
            if not len(times):
                return np.zeros(N)
            lens = np.array([hyst_burst(ctx.seed, self.eff, int(k), i, sr) for k in idx])
            li = last_trigger(times, n)
            ok = li >= 0
            tau = np.where(ok, n - times[np.maximum(li, 0)], 0.0)
            inb = ok & (tau < np.where(ok, lens[np.maximum(li, 0)], 0.0))
            ph = rate * tau / sr
            fr = ph - np.floor(ph)
            return np.where(inb, np.exp(-fr * 12.0), 0.0)
        if self.sched == 'cry':
            i = self.sp['intensity']
            cur = cry_cursor(ctx.events, sr, ctx.seed, self.eff, self.sp['sob_rate'])
            times, idx = trigger_list(ctx.events, cur.match, cur.interval, cur.jitter, ctx.seed, cur.stream,
                                      cur.min_gap, float(N))
            if not len(times):
                return np.zeros(N)
            sob = np.array([cry_sob(ctx.seed, self.eff, int(k), i) for k in idx])
            li = last_trigger(times, n)
            ok = li >= 0
            tau = np.where(ok, n - times[np.maximum(li, 0)], 0.0)
            act = ok & sob[np.maximum(li, 0)]
            g0 = CRY_SOB_S * sr                     # the gasp follows the sob catch
            u = (tau - g0) / (0.35 * sr)
            env = np.where((u >= 0.0) & (u < 1.0), np.where(u < 0.6, np.sin(0.5 * math.pi * u / 0.6) ** 2,
                                                             np.cos(0.5 * math.pi * (u - 0.6) / 0.4) ** 2), 0.0)
            return np.where(act, env, 0.0)
        return np.zeros(N)

    def run(self, x, ctx):
        sr = ctx.sr
        N = len(x)
        noise = 2.0 * rng.uniform_array(ctx.seed, rng.stream(self.eff, rng.P_NOISE), 0, N) - 1.0
        nf = filter_noise(noise, self.sections)
        lvl = np.full(N, self.d)
        if self.a != 0.0 or self.c != 0.0:
            he = follower_hop(sr)
            env = interp_frames(frame_rms(x, sr, N // he + 2), N, he)
        else:
            env = None
        S = self.sched_env(N, ctx) if (self.b != 0.0 or self.c != 0.0) else None
        if env is not None and self.a != 0.0:
            lvl = lvl + self.a * env
        if S is not None and self.b != 0.0:
            lvl = lvl + self.b * S
        if env is not None and S is not None and self.c != 0.0:
            lvl = lvl + self.c * env * S
        y = x + nf * lvl
        if self.crackle_p > 0.0:
            u = rng.uniform_array(ctx.seed, rng.stream(self.eff, rng.P_CRACKLE), 0, N)
            v = rng.uniform_array(ctx.seed, rng.stream(self.eff, rng.P_CRACKLE_AMP), 0, N)
            y = y + np.where(u < self.crackle_p, (2.0 * v - 1.0) * self.crackle_amp, 0.0)
        return y

    def describe(self):
        return 'noise %s' % self.sched


# =============================================================================================
# whisper (STFT)
# =============================================================================================
def stft_size(sr: int) -> int:
    n = 1
    while n < 0.032 * sr:
        n <<= 1
    return max(n, 64)


class WhisperStage(Stage):
    kind = 'whisper'

    def __init__(self, eff: int, amount: float, lowcut: float, smooth: float, sr: int):
        self.eff, self.amount, self.lowcut, self.smooth = eff, amount, lowcut, smooth
        self.nf = stft_size(sr)
        self.latency = self.nf - 1

    def run(self, x, ctx):
        sr = ctx.sr
        nf, hop = self.nf, self.nf // 4
        K = nf // 2 + 1
        N = len(x)
        m0 = -(nf // hop - 1)
        m1 = (N - 1) // hop
        xp = np.concatenate([np.zeros(nf), x, np.zeros(nf + hop)])
        o = nf
        win = np.sqrt(0.5 - 0.5 * np.cos(TWO_PI * np.arange(nf) / nf))
        ms = np.arange(m0, m1 + 1)
        frames = xp[(o + ms * hop)[:, None] + np.arange(nf)[None, :]] * win
        X = np.fft.rfft(frames, axis=1)
        P = X.real ** 2 + X.imag ** 2
        B = max(1, iround(0.5 * self.smooth / (sr / nf)))
        cs = np.concatenate([np.zeros((len(ms), 1)), np.cumsum(P, axis=1)], axis=1)
        k = np.arange(K)
        lo = np.maximum(0, k - B)
        hi = np.minimum(K - 1, k + B)
        S = (cs[:, hi + 1] - cs[:, lo]) / (hi - lo + 1)
        mag = np.sqrt(np.maximum(S, 0.0))
        fk = k * sr / nf
        if self.lowcut > 0.0:
            wl = np.where(fk >= self.lowcut, 1.0, (fk / self.lowcut) ** 2)
            mag = mag * wl
        idx = ((ms - m0)[:, None] * K + k[None, :]).astype(np.uint64)
        th = TWO_PI * rng.uniform_at(ctx.seed, rng.stream(self.eff, rng.P_PHASE), idx)
        Y = mag * np.cos(th) + 1j * (mag * np.sin(th))
        y = np.fft.irfft(Y, nf, axis=1) * win * 0.5
        out = np.zeros(len(xp))
        for r, m in enumerate(ms):
            out[o + m * hop:o + m * hop + nf] += y[r]
        wh = out[o:o + N] * WHISPER_GAIN
        return (1.0 - self.amount) * x + self.amount * wh

    def describe(self):
        return 'whisper stft %d' % self.nf


# =============================================================================================
# bubbles
# =============================================================================================
class BubbleStage(Stage):
    kind = 'bubbles'

    def __init__(self, eff: int, amount: float):
        self.eff, self.amount = eff, amount

    def bubbles(self, N: int, ctx: Ctx) -> list[tuple[int, float, int, float]]:
        """``(start, f0, dur, amp)`` of every bubble starting before ``N``."""
        sr, b = ctx.sr, self.amount
        s = rng.stream(self.eff, rng.P_BUBBLE)
        mean_gap = sr * (0.6 - 0.45 * b)
        out = []
        t, k = 0, 0
        while True:
            t += iround((0.5 + rng.uniform(ctx.seed, s, 5 * k)) * mean_gap)
            if t >= N:
                break
            f0 = min(250.0 + 900.0 * rng.uniform(ctx.seed, s, 5 * k + 1), 0.4 * sr / 4.0)
            dur = max(8, iround((0.04 + 0.08 * rng.uniform(ctx.seed, s, 5 * k + 2)) * sr))
            amp = 0.06 * b * (0.5 + 0.5 * rng.uniform(ctx.seed, s, 5 * k + 3))
            out.append((t, f0, dur, amp))
            k += 1
        return out

    def run(self, x, ctx):
        sr = ctx.sr
        N = len(x)
        y = x.copy()
        for t, f0, dur, amp in self.bubbles(N, ctx):
            tau = np.arange(min(dur, N - t), dtype=np.float64)
            ph = TWO_PI * f0 * (tau + 1.5 * tau * tau / dur) / sr
            env = np.sin(math.pi * tau / dur) * np.exp(-3.0 * tau / dur)
            y[t:t + len(tau)] += amp * env * np.sin(ph)
        return y


# =============================================================================================
# PSOLA wrapper
# =============================================================================================
class PsolaStage(Stage):
    kind = 'psola'

    def __init__(self, cfg: PsolaConfig, sr: int, labels: Sequence[str]):
        from .pitch import psola_latency
        self.cfg = cfg
        self.labels = list(labels)
        self.latency = psola_latency(sr, cfg.phi)

    def run(self, x, ctx):
        return run_psola(x, ctx.sr, self.cfg, seed=ctx.seed)

    def describe(self):
        return 'psola [%s]%s' % (', '.join(self.labels), '' if len(self.cfg.voices) == 1 else ' x%d voices' % len(self.cfg.voices))
