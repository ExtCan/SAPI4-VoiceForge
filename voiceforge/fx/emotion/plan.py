"""The output timeline of an emotion style and its rendering.

A :class:`Build` walks the line phrase by phrase and nucleus by nucleus, keeps / stretches / holds
the speech, opens gaps for inserted sounds and records where everything lands in the output, so a
style can draw its curves (pitch, loudness, breath, creak, shout) on the output timeline. Curves
run at ``CR`` points per second; :func:`render` turns plan and curves into audio.
"""
from __future__ import annotations

import math
from typing import Any, Callable, Optional, Sequence

import numpy as np

from ..pitch import GrainMods
from . import psola
from .core import (CR, BQ_HP, BQ_LP, Rand, active_rms, bq, iround, lin01, pre_emphasis, shout, smooth_noise,
                   smoothstep, interp_pts, to_rate, vmap, whisper)


# =============================================================================================
# plan: segments of the input, stretched, with gaps for inserts
# =============================================================================================
class Plan:
    """``segs``: ``(in_a, in_b, out_len)`` seconds; ``in_a == in_b`` is a gap (the input held)."""

    def __init__(self, start: float):
        self.segs: list[tuple[float, float, float]] = []
        self.inserts: list[tuple[float, np.ndarray]] = []
        self.cursor = start
        self._total = 0.0

    def _add(self, a: float, b: float, L: float) -> None:
        self.segs.append((a, b, L))
        self._total += L

    def keep(self, in_b: float, stretch: float = 1.0) -> None:
        a = self.cursor
        if in_b > a:
            self._add(a, in_b, (in_b - a) * stretch)
            self.cursor = in_b

    def hold(self, in_b: float, dur: float) -> None:
        """Play the input from the cursor to ``in_b`` over ``dur`` seconds."""
        self._add(self.cursor, in_b, dur)
        self.cursor = in_b

    def gap(self, dur: float) -> None:
        self._add(self.cursor, self.cursor, dur)

    def total(self) -> float:
        return self._total

    def out_time(self, t_in: float) -> float:
        """Output time of input time ``t_in`` (its first occurrence)."""
        o = 0.0
        for a, b, L in self.segs:
            if a <= t_in <= b and b > a:
                return o + (t_in - a) / (b - a) * L
            o += L
        return o + (t_in - self.cursor)

    def points(self) -> list[tuple[float, float]]:
        """``(out, in)`` points of the time map, output times strictly increasing."""
        pts = []
        o = 0.0
        for a, b, L in self.segs:
            if b > a:
                pts.append((o, a))
                pts.append((o + L, b))
            else:
                pts.append((o, a))
                pts.append((o + L, a + 1e-6))
            o += L
        clean: list[tuple[float, float]] = []
        for p in pts:
            if clean and p[0] <= clean[-1][0] + 1e-9:
                clean[-1] = (clean[-1][0], max(clean[-1][1], p[1]))
                continue
            clean.append(p)
        return clean


# =============================================================================================
# curves over output time (control rate)
# =============================================================================================
class Curves:
    def __init__(self, total_s: float):
        n = int(total_s * CR) + 2
        self.n = n
        self.semi = np.zeros(n)        # pitch offset (semitones)
        self.gain = np.ones(n)         # loudness factor
        self.breath = np.zeros(n)      # breathiness 0..1
        self.creak = np.zeros(n)       # creaky voice 0..1
        self.drive = np.zeros(n)       # shout 0..1

    def span(self, a: float, b: float) -> tuple[int, int]:
        return max(0, int(a * CR)), min(self.n, int(b * CR))

    def add_semi(self, a: float, b: float, shape_fn: Callable[[np.ndarray], np.ndarray]) -> None:
        ia, ib = self.span(a, b)
        if ib > ia:
            self.semi[ia:ib] += shape_fn(lin01(ib - ia))

    def ramp(self, arr: np.ndarray, a: float, b: float, v0: float, v1: float, fade: float = 0.02) -> None:
        """Blend ``arr`` over ``[a, b)`` towards a ramp ``v0 -> v1``, fading in and out over ``fade`` s."""
        ia, ib = self.span(a, b)
        if ib <= ia:
            return
        m = ib - ia
        val = v0 + (v1 - v0) * lin01(m)
        w = np.ones(m)
        k = min(max(1, int(fade * CR)), m // 2)
        if k > 0:
            w[:k] = smoothstep(lin01(k))
            w[m - k:] = smoothstep(1.0 - lin01(k))
        arr[ia:ib] = arr[ia:ib] * (1.0 - w) + val * w


def pulse_curves(cv: Curves, rec: dict, hi_st: float = 4.0, drop_st: float = 3.0, floor: float = 0.3,
                 breath_dip: float = 1.0, breath_peak: float = 0.3) -> None:
    """Laugh pulses in a held vowel: per pulse a falling pitch, a loudness bump, breath in between."""
    rate = rec['rate']
    pulses = rec['pulses']
    for i, t0 in enumerate(pulses):
        a, b = cv.span(t0, t0 + 1.0 / rate)
        if b <= a:
            continue
        u = lin01(b - a)
        g = smoothstep(u / 0.14) * vmap(math.exp, -2.6 * np.clip(u - 0.14, 0.0, None) / 0.86)
        g = floor + (1.0 - floor) * g
        if i == len(pulses) - 1:               # the last pulse leads back into the word
            g = np.maximum(g, smoothstep((u - 0.5) / 0.5))
        cv.gain[a:b] *= g
        cv.breath[a:b] = np.maximum(cv.breath[a:b],
                                    breath_peak + (breath_dip - breath_peak) * (1.0 - (g - floor) / (1.0 - floor)))
        cv.semi[a:b] += hi_st - drop_st * u


def tremor(cv: Curves, depth_st: float, rate: float, rnd: Rand, amp: float = 0.0, a: float = 0.0,
           b: Optional[float] = None) -> None:
    ia, ib = cv.span(a, b if b is not None else cv.n / CR)
    m = ib - ia
    if m <= 0:
        return
    cv.semi[ia:ib] += depth_st * smooth_noise(m, CR, rate, rnd)
    if amp:
        cv.gain[ia:ib] *= np.clip(1.0 + amp * smooth_noise(m, CR, rate * 1.1, rnd), 0.2, 2.0)


def semi_shape(cv: Curves, a: float, b: float, pts: Sequence[tuple[float, float]]) -> None:
    """Add a piecewise-linear semitone shape ``[(u, st), ...]`` over output span ``[a, b)``."""
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    cv.add_semi(a, b, lambda u: interp_pts(u, xs, ys))


def voice_break(cv: Curves, t: float, dur: float, jump: float) -> None:
    """A sudden jump up and back (a crack into falsetto)."""
    semi_shape(cv, t, t + dur, [(0.0, 0.0), (0.12, jump), (0.85, jump), (1.0, 0.0)])


def catch(cv: Curves, t: float, dur: float = 0.045) -> None:
    """Glottal catch: the voice stops for a moment."""
    a, b = cv.span(t, t + dur)
    if b > a:
        u = lin01(b - a)
        cv.gain[a:b] *= 1.0 - smoothstep(u / 0.2) * smoothstep((1.0 - u) / 0.2)


# =============================================================================================
# the walk over the line
# =============================================================================================
class Build:
    def __init__(self, line, kit, synth, rnd: Rand):
        self.L, self.K, self.S = line, kit, synth
        self.sr = line.sr
        self.f = line.fref
        self.P = Plan(line.pad_s)
        self.rng = rnd
        self.nuc: list[dict] = []        # per nucleus: k, j, n, last, lv, in, oa/ob (vowel), syl, pulses ...
        self.gaps: list[tuple[float, float]] = []
        self.phrases: list[tuple[float, float]] = []
        self.K_phrases = len(line.spans)

    def t(self) -> float:
        return self.P.total()

    def gap_with(self, sound: np.ndarray, pre: float = 0.03, post: float = 0.05) -> float:
        oa = self.t()
        dur = pre + len(sound) / self.sr + post
        self.P.gap(dur)
        self.P.inserts.append((oa + pre, sound))
        self.gaps.append((oa, oa + dur))
        return oa + pre

    def span_copy(self, a: float, b: float, semi: Any = 0.0, stretch: float = 1.0, exag: float = 1.0,
                  formant: float = 0.0) -> np.ndarray:
        """A re-voiced copy of input ``[a, b)`` (repeats, stutters)."""
        L, sr = self.L, self.sr
        seg = L.x[int(a * sr):int(b * sr)].copy()
        f = min(len(seg) // 2, int(0.008 * sr))
        if f > 0:
            seg[:f] *= lin01(f)
            seg[len(seg) - f:] *= 1.0 - lin01(f)
        dur = (b - a) * stretch
        fref = L.fref
        semi_fn = semi if callable(semi) else (lambda u, s=semi: s)

        def fn(t: float, fi: float) -> float:
            u = min(1.0, max(0.0, t / dur))
            return psola.intonation(fi, fref, exag) * 2.0 ** (semi_fn(u) / 12.0)
        tm = psola.TimeMap([0.0, dur * sr], [0.0, (b - a) * 0.999 * sr])
        return psola.run(seg, sr, tm, int(dur * sr), fn, phi=2.0 ** (formant / 12.0), floor=L.p5)

    def build(self, phrase_stretch: Optional[Callable[[int], float]] = None, nuc_op: Optional[Callable] = None,
              pause_op: Optional[Callable] = None, lead_op: Optional[Callable] = None, keep_lead: float = 0.12,
              keep_tail: float = 0.2) -> 'Build':
        L, P = self.L, self.P
        pauses = L.pauses
        phrase_stretch = phrase_stretch or (lambda k: 1.0)
        nuc_op = nuc_op or (lambda b, k, j, n, nu: None)
        P.keep(pauses[0][1] - keep_lead)
        if lead_op:
            lead_op(self)
        K = len(L.spans)
        for k, (sa, sb) in enumerate(L.spans):
            st = phrase_stretch(k)
            P.keep(sa, 1.0)
            pa_out = self.t()
            nucs = L.nuclei_in(k)
            nn = len(nucs)
            syl_start = self.t()
            for j, nu in enumerate(nucs):
                na, npk, nb, lv = nu
                op = nuc_op(self, k, j, nn, nu) or {}
                end_in = sb if j == nn - 1 else L.cut_point(nb, nucs[j + 1][0])
                if op.get('gap_before') is not None:
                    self.gap_with(op['gap_before'], pre=0.0, post=op.get('gap_before_post', 0.04))
                    syl_start = self.t()
                P.keep(na, op.get('stretch_c', st))
                oa = self.t()
                Lv = nb - na
                rec = {'k': k, 'j': j, 'n': nn, 'last': j == nn - 1, 'lv': lv, 'in': (na, nb)}
                if op.get('pulses'):
                    npl, rate = op['pulses']
                    D = npl / rate
                    P.keep(na + 0.2 * Lv, st)
                    rest = max(0.04, D - (self.t() - oa))
                    P.hold(na + 0.8 * Lv, rest)
                    P.keep(nb, st)
                    rec['pulses'] = [oa + i / rate for i in range(npl)]
                    rec['rate'] = rate
                elif op.get('hold'):
                    P.keep(na + 0.15 * Lv, st)
                    P.hold(na + 0.85 * Lv, op['hold'])
                    P.keep(nb, st)
                else:
                    P.keep(nb, op.get('stretch', st))
                rec['oa'], rec['ob'] = oa, self.t()
                P.keep(end_in, op.get('stretch_c', st))
                rec['syl'] = (syl_start, self.t())
                self.nuc.append(rec)
                if op.get('gap_after') is not None:
                    self.gap_with(op['gap_after'], pre=op.get('gap_after_pre', 0.02),
                                  post=op.get('gap_after_post', 0.05))
                syl_start = self.t()
            P.keep(sb, st)
            self.phrases.append((pa_out, self.t()))
            pa, pb = pauses[k + 1]
            last = k == K - 1
            P.keep(pa + min(0.05, 0.4 * (pb - pa)))
            if pause_op:
                pause_op(self, k, last)
            P.keep(min(pb, pa + keep_tail) if last else pb)
        return self


# =============================================================================================
# rendering
# =============================================================================================
BREATH_ASP_HZ = 1200.0       # the breath stays above this while the voice still sounds
BREATH_WHISPER_HZ = 350.0    # ... and comes down to this near a full whisper
BREATH_PULSE_FLOOR = 0.25
BREATH_ASP_GAIN = 1.3


def pulse_envelope(grains: Sequence[tuple[float, float, float, float]], n: int, sr: int, floor: float) -> np.ndarray:
    """1 where the voice is silent; in voiced stretches ``floor + (1 - floor) * puff`` around every
    voice pulse (the breath comes out with each pulse and fuses with the voice)."""
    env = np.ones(n)
    if not grains:
        return env
    puff = np.zeros(n)
    voiced = np.zeros(n)
    last = -1.0
    for t, _, _, f in grains:
        per = 1.0 / max(f, 30.0)
        if t - last < 0.75 * per:
            continue
        last = t
        c = t - 0.2 * per
        h = 0.3 * per
        a0, b0 = max(0, int((c - h) * sr)), min(n, int((c + h) * sr) + 1)
        if b0 > a0:
            u = (np.arange(a0, b0) / sr - c) / h
            puff[a0:b0] = np.maximum(puff[a0:b0], 0.5 * (1.0 + np.cos(math.pi * np.clip(u, -1.0, 1.0))))
        va, vb = max(0, int((t - 1.5 * per) * sr)), min(n, int((t + 1.5 * per) * sr))
        if vb > va:
            voiced[va:vb] = 1.0
    w = max(1, int(0.005 * sr))
    voiced = np.convolve(voiced, np.ones(w) / w, mode='same')
    return voiced * (floor + (1.0 - floor) * puff) + (1.0 - voiced)


def breath_mix(y: np.ndarray, sr: int, b: np.ndarray, grains: Sequence, seed: int, eff: int) -> np.ndarray:
    """Breathy voice. The voice gets softer and darker as it gets breathier; the breath is the
    voice's own whisper made brighter (no glottal tilt), kept above ~1.2 kHz while the voice still
    sounds and puffed with every voice pulse. Only near a full whisper does it get its lower vowel
    range back. (Laying the plain whisper under the voice gave a low "second voice".)"""
    b = np.clip(b, 0.0, 1.0)
    w = pre_emphasis(whisper(y, sr, seed, eff), 0.85)
    n_wh = bq(w, sr, (BQ_HP, BREATH_WHISPER_HZ, 0.707, 0.0), (BQ_HP, BREATH_WHISPER_HZ, 0.707, 0.0))
    k = active_rms(y, sr) / max(active_rms(n_wh, sr), 1e-9)
    n_wh = n_wh * k
    hz = min(BREATH_ASP_HZ, 0.4 * sr)
    n_asp = bq(w * k, sr, (BQ_HP, hz, 0.707, 0.0), (BQ_HP, hz, 0.707, 0.0)) * BREATH_ASP_GAIN
    full = b ** 3
    noise = n_asp * (1.0 - full) + n_wh * full
    puff = pulse_envelope(grains, len(y), sr, BREATH_PULSE_FLOOR)
    noise = noise * (1.0 - (1.0 - b) * (1.0 - puff))
    soft = bq(y, sr, (BQ_LP, min(1500.0, 0.3 * sr), 0.707, 0.0))
    voice = (y * (1.0 - b) + soft * b) * (1.0 - b ** 1.5)
    return voice + noise * b * 0.9


def render(line, plan: Plan, curves_fn: Callable[[Curves], None], opts: dict, seed: int, eff: int,
           intensity: float = 1.0) -> np.ndarray:
    """Plan + curves -> audio: PSOLA with the time map and the pitch curve, creak, breath and shout
    mixes, the loudness curve, the inserts and the style's final filter."""
    sr = line.sr
    T = plan.total()
    M = int(T * sr)
    cv = Curves(T)
    cv.semi += opts.get('base_semi', 0.0)
    curves_fn(cv)
    k = float(intensity)
    exag = opts.get('exag', 1.0)
    if k != 1.0:
        cv.semi *= k
        cv.gain = np.maximum(1.0 + (cv.gain - 1.0) * k, 0.0)
        cv.breath = np.clip(cv.breath * k, 0.0, 1.0)
        cv.creak = np.clip(cv.creak * k, 0.0, 1.0)
        cv.drive = np.clip(cv.drive * k, 0.0, 1.0)
        exag = 1.0 + (exag - 1.0) * k
    sg = cv.semi
    fref = line.fref
    last = len(sg) - 1

    def fn(t: float, f: float) -> float:
        p = t * CR
        q = int(p)
        if q >= last:
            s = sg[last]
        elif q < 0:
            s = sg[0]
        else:
            fr = p - q
            s = sg[q] * (1.0 - fr) + sg[q + 1] * fr
        return psola.intonation(f, fref, exag) * 2.0 ** (s / 12.0)
    pts = plan.points()
    tm = psola.TimeMap([p[0] * sr for p in pts], [p[1] * sr for p in pts])
    phi = 2.0 ** (opts.get('formant_st', 0.0) / 12.0)
    grains: list = []
    y = psola.run(line.x, sr, tm, M, fn, phi=phi, seed=seed, floor=line.p5, log=grains)
    rasp = opts.get('creak_rasp')
    if rasp is not None and np.any(cv.creak > 0.0):
        rasp = GrainMods(rasp.jitter, rasp.shimmer, rasp.creak, eff)
        yc = psola.run(line.x, sr, tm, M, fn, phi=phi, rasp=rasp, seed=seed + 1, floor=line.p5)
        c = to_rate(cv.creak, M, sr)
        y = y * (1.0 - c) + yc * c
    if np.any(cv.breath > 0.0):
        y = breath_mix(y, sr, to_rate(cv.breath, M, sr), grains, seed, eff)
    if np.any(cv.drive > 0.0):
        d = to_rate(cv.drive, M, sr)
        y = y * (1.0 - d) + shout(y, sr, opts.get('drive_db', 9.0)) * d
    y = y * to_rate(cv.gain, M, sr)
    ins = math.sqrt(max(k, 0.0))
    for ts, s in plan.inserts:
        i = iround(ts * sr)
        if i < 0:
            s = s[-i:]
            i = 0
        j = min(len(y), i + len(s))
        if j > i:
            y[i:j] += s[:j - i] * ins
    post = opts.get('post')
    if post is not None:
        y = post(y)
    return y
