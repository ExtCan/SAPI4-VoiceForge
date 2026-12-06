"""Guarded TD-PSOLA with an output -> input time map: the resynthesis of the emotion styles.

The same grains as :func:`voiceforge.fx.pitch.run_psola`, plus the guards that keep big melody
changes from turning into a growl an octave down (round 4: the "demonic" dips):

* octave guard: each voiced mark's period is compared with the median of its neighbours (+-8
  marks); a mark found two periods apart (or half a period) is read as the octave error it is,
  and the grains are spaced for the pitch the voice really has;
* soft floor: a target below the voice's own low end (its 5th percentile pitch) bends towards
  at most ``GUARD_BELOW`` semitones under it;
* downward limit: shifts below ``GUARD_KNEE`` semitones bend smoothly towards ``GUARD_MAX_DROP``;
* creak is irregular pulse loudness (rough), never every other pulse (that is an octave growl);
* stretched voiced stretches blend the two nearest grains instead of repeating one.
"""
from __future__ import annotations

import bisect
import math
from typing import Callable, Optional, Sequence

import numpy as np

from .. import rng as R
from ..pitch import (RATIO_MAX, RATIO_MIN, GrainMods, TrackerConfig, _add_grain, _analysis_marks, _track,
                     psola_latency)
from .core import median

GUARD_BELOW = 1.5        # st under the voice's low end a dip may still reach (soft)
GUARD_KNEE = -4.0        # st: downward shifts beyond this bend ...
GUARD_MAX_DROP = -6.5    # ... towards this limit
OCT_LO, OCT_HI = 0.62, 1.6     # neighbour-median / mark period ratios that mean an octave error
BLEND_LO, BLEND_HI = 0.77, 1.3  # neighbouring grains blend when their periods are this close
REF_MARKS = 8


def intonation(f: float, fref: float, exag: float) -> float:
    """Exaggerate (``exag`` > 1) the melody above the voice's median only; below it keep it (or
    flatten it when ``exag`` < 1)."""
    k = exag if f > fref else min(exag, 1.0)
    return fref * (f / fref) ** k


def guard_target(ft: float, f_eff: float, floor: float) -> float:
    if floor > 0.0:
        fl = min(floor, f_eff)
        x = 12.0 * math.log2(ft / fl)
        if x < 0.0:
            ft = fl * 2.0 ** (-GUARD_BELOW * (1.0 - math.exp(x / GUARD_BELOW)) / 12.0)
    r = 12.0 * math.log2(ft / f_eff)
    if r < GUARD_KNEE:
        w = GUARD_KNEE - GUARD_MAX_DROP
        ft = f_eff * 2.0 ** ((GUARD_KNEE - w * (1.0 - math.exp((r - GUARD_KNEE) / w))) / 12.0)
    return ft


class TimeMap:
    """Piecewise-linear output -> input map (samples) through points with strictly increasing
    output times; outside them it continues with slope 1."""

    def __init__(self, to: Sequence[float], ti: Sequence[float]):
        self.to = [float(v) for v in to]
        self.ti = [float(v) for v in ti]

    def __call__(self, s: float) -> float:
        to, ti = self.to, self.ti
        if s <= to[0]:
            return ti[0] + (s - to[0])
        if s >= to[-1]:
            return ti[-1] + (s - to[-1])
        j = bisect.bisect_right(to, s) - 1
        return ti[j] + (ti[j + 1] - ti[j]) * ((s - to[j]) / (to[j + 1] - to[j]))


def run(x: np.ndarray, sr: int, tmap: Callable[[float], float], out_len: int,
        pitch_fn: Callable[[float, float], float], phi: float = 1.0, rasp: Optional[GrainMods] = None,
        seed: int = 1, floor: float = 0.0, log: Optional[list] = None) -> np.ndarray:
    """Resynthesise ``out_len`` samples from ``x``: output sample ``s`` reads input ``tmap(s)``;
    ``pitch_fn(t_out_seconds, f_hz)`` gives the target pitch of every voiced grain. ``log`` (a list)
    receives ``(t_out_s, f_in, f_eff, f_target)`` of every voiced grain (the breath puffs follow them)."""
    c = TrackerConfig.for_rate(sr)
    N = len(x)
    M = int(out_len)
    phi = float(phi)
    lat = psola_latency(sr, phi)
    off = c.pmax + 8
    tail = lat + 7 * c.amax + 2 * c.pmax + 4 * c.hop + 16
    xp = np.concatenate([np.zeros(off), np.asarray(x, dtype=np.float64), np.zeros(tail)])
    span_in = max(N, int(math.ceil(tmap(M + 2 * c.amax)))) + lat + 3 * c.amax
    n_frames = span_in // c.hop + 4
    marks = _analysis_marks(xp, off, _track(xp, off, n_frames, c), c, span_in)
    pos, voiced, period = marks.pos, marks.voiced, marks.period
    npos = len(pos)
    ref = [0.0] * npos
    for i in range(npos):
        if voiced[i]:
            ref[i] = median([period[q] for q in range(max(0, i - REF_MARKS), min(npos, i + REF_MARKS + 1))
                             if voiced[q]])
    gmax = int(math.ceil(c.amax / min(phi, 1.0)))
    oo = gmax + 4
    out = np.zeros(oo + M + 4 * gmax + c.amax + 8)
    limit = (M - 1) + c.amax / min(phi, 1.0)
    rs = rasp
    s, j, k = 0.0, 0, 0
    while s <= limit:
        ta = tmap(s)
        while k < npos - 1 and pos[k] < ta:
            k += 1
        i = k
        if k > 0 and (pos[k] - ta) >= (ta - pos[k - 1]):
            i = k - 1
        if i >= npos - 1:
            break
        i0, i1 = (k - 1, k) if k > 0 else (k, k)
        w1 = 0.0
        if i1 != i0 and pos[i1] > pos[i0]:
            w1 = min(1.0, max(0.0, (ta - pos[i0]) / (pos[i1] - pos[i0])))
        both = (i0 >= 1 and i1 < npos - 1 and voiced[i0] and voiced[i1]
                and BLEND_LO < period[i0] / period[i1] < BLEND_HI)
        a = pos[i]
        lw = a - pos[i - 1] if i > 0 else c.tu
        rw = pos[i + 1] - a
        gain = 1.0
        if voiced[i]:
            per = (1.0 - w1) * period[i0] + w1 * period[i1] if both else period[i]
            f_in = sr / per
            f_eff = f_in
            if ref[i] > 0.0:
                q = ref[i] / per
                if q < OCT_LO:
                    f_eff = 2.0 * f_in          # marks two periods apart
                elif q > OCT_HI:
                    f_eff = 0.5 * f_in          # an extra mark inside each period
            f = pitch_fn(s / sr, f_eff)
            if not f > 0.0:
                f = f_eff
            f = guard_target(f, f_eff, floor)
            if log is not None:
                log.append((s / sr, f_in, f_eff, f))
            # grains two periods long (octave-low marks) go one intended period apart, grains of
            # half a period (octave-high marks) half an intended period apart
            f_ret = f / f_eff * max(f_in, f_eff)
            r = min(RATIO_MAX, max(RATIO_MIN, f_ret / f_in))
            if rs is not None:
                if rs.jitter > 0.0:
                    g = max(-2.5, min(2.5, R.gauss(seed, R.stream(rs.eff, R.P_JITTER, 0), j)))
                    r = min(RATIO_MAX, max(RATIO_MIN, r * (1.0 + rs.jitter * g)))
                if rs.shimmer > 0.0:
                    g = max(-2.5, min(2.5, R.gauss(seed, R.stream(rs.eff, R.P_SHIMMER, 0), j)))
                    gain *= 10.0 ** (rs.shimmer * g / 20.0)
                if rs.creak > 0.0:
                    u = min(1.0, abs(R.gauss(seed, R.stream(rs.eff, R.P_SHIMMER, 1), j)) / 1.6)
                    gain *= 1.0 - 0.75 * rs.creak * u
            step = per / r
            gphi = phi
            gain *= math.sqrt(phi / r)
        else:
            step = float(rw)
            gphi = 1.0
        if both:
            for ii, ww in ((i0, 1.0 - w1), (i1, w1)):
                if ww > 1e-4:
                    _add_grain(out, oo, xp, off, pos[ii], pos[ii] - pos[ii - 1], pos[ii + 1] - pos[ii], s, gphi,
                               gain * ww)
        else:
            _add_grain(out, oo, xp, off, a, lw, rw, s, gphi, gain)
        s += step
        j += 1
    return out[oo:oo + M]
