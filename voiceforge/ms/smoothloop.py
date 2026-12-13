"""Smooth loops for long sounds (ROADMAP.md E.8).

The back end can stretch a recorded unit only so far: a voiced frame is used at most 3 times and
an unvoiced one twice (ms-dsp.md 6.2). A longer sound used to be played as whole copies of the
unit (the Speech Editor's ``long_phones='loop'``, the singer's chain of "sustain" units), and every
copy started again with the unit's own way in from the sound before it, so a long "o" came out as
"o-o-o-o" and a long "ng" got little gaps.

A *walk* plays the sound once instead: the unit's first frames (the way in), then back and forth
over the steadiest stretch of its frames for as long as needed, then its last frames (the way
out). Neighbouring frames always follow each other, so nothing jumps, and the walk may turn early
now and then (a quarter of the time), so the repeats are not all alike. Along the walk the
spectrum (the LSFs) is averaged over the frames around each one, a pitch-synchronous cross-fade of
the spectral envelope, and the level runs in a straight line (in dB) from the walk's first frame
to its last, so it never swells with the walk.

``smoothness`` (0..100) sets:

* how short and steady the walked stretch is: 70 % of the unit's longest voiced run near 0, down
  to 35 % at 100 (a diphthong holds its first part, after the way in);
* how much the spectrum and the level are averaged: 1 frame each way near 0, 8 at 100.

0 means no walk at all: the old copies of the unit, kept for those who like them as an effect.

A walk becomes a *virtual unit*: a :class:`voiceforge.ms.synth._UnitCache` made of the unit's own
decoded frames, registered in a :class:`~voiceforge.ms.synth.Synthesizer` with
:meth:`~voiceforge.ms.synth.Synthesizer.add_unit` under an id above the 16-bit unit range
(:data:`VIRTUAL_BASE`), so the back end's own period layout and filter run on it unchanged. The
way in and the way out keep the unit's frames bit for bit.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import inventory as inv_mod

__all__ = ['SMOOTHNESS_DEFAULT', 'SMOOTHNESS_MAX', 'VIRTUAL_BASE', 'Walk', 'steady_window', 'walk_plan',
           'plan_walk', 'walk_cache', 'walk_periods', 'piece', 'smoothness_fraction', 'walk_seed']

#: the starting value of the Smoothness sliders (the user's choice after listening, 13 December 2026: 25 and 50
#: both sounded excellent; 50 was heard on all three voices and in singing)
SMOOTHNESS_DEFAULT = 50
SMOOTHNESS_MAX = 100
#: ids of virtual units start here: above every Inventory unit (unit ids are 16-bit in the engine's records)
VIRTUAL_BASE = 1 << 20
#: the chance that the walk turns before it reaches an end of the walked stretch
TURN_CHANCE = 0.25
_DIPHTHONGS = frozenset({'AY', 'AW', 'OY', 'EY', 'OW'})
_NFFT = 4096                      # energy of a frame through its filter, from the spectrum (see _energies)


def smoothness_fraction(smoothness: Any) -> float:
    """0..100 (the sliders) -> 0..1, clamped; None or nonsense counts as 0."""
    try:
        v = float(smoothness)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(v):
        return 0.0
    return min(1.0, max(0.0, v / float(SMOOTHNESS_MAX)))


def walk_seed(unit: int, salt: int) -> int:
    """A fixed seed for the walk of ``unit`` (``salt``: something stable about the sound, such as the engine
    segment it came from), so a line renders the same every time."""
    return (int(unit) * 7919 + (int(salt) + 1) * 104729) & 0x7FFFFFFF


@dataclass
class Walk:
    """One long sound played as a walk over ``unit``'s frames.

    ``plan``: the source frame of every frame of the walk; ``lo`` .. ``hi`` (end exclusive): the walked part of
    the plan (before it the way in, after it the way out, both as recorded); ``s``: the smoothness, 0..1."""
    unit: int
    plan: List[int]
    lo: int
    hi: int
    s: float

    def to_dict(self) -> dict:
        return {'unit': int(self.unit), 'plan': [int(j) for j in self.plan], 'lo': int(self.lo), 'hi': int(self.hi),
                's': float(self.s)}

    @classmethod
    def from_dict(cls, d: dict) -> 'Walk':
        return cls(int(d['unit']), [int(j) for j in d['plan']], int(d['lo']), int(d['hi']), float(d['s']))


# =============================================================================================
# planning (cheap: the unit's periods, LSFs and gains, no synthesis)
# =============================================================================================
def _runs(per: Sequence[int]) -> List[Tuple[int, int, bool]]:
    """Runs of frames with the same voicing: (first, last, voiced)."""
    out, i, nf = [], 0, len(per)
    while i < nf:
        j = i
        while j + 1 < nf and (per[j + 1] > 0) == (per[i] > 0):
            j += 1
        out.append((i, j, bool(per[i] > 0)))
        i = j + 1
    return out


def steady_window(per: Sequence[int], lsf: np.ndarray, gain: Sequence[float], s: float, name: str = ''
                  ) -> Tuple[int, int]:
    """(a, b): the frames to walk over, inclusive. The steadiest stretch (least change of spectrum and level) of
    the unit's longest same-voicing run, preferring voiced runs and the middle; ``m(s)`` frames long (70 % of
    the run at s = 0, 35 % at s = 1, at least 3 frames or the whole run). A diphthong holds its first part,
    after the way in (15 % of the run)."""
    runs = _runs(per)
    pool = [r for r in runs if r[2]] or runs
    r0, r1, _ = max(pool, key=lambda r: (r[1] - r[0], -abs((r[0] + r[1]) / 2 - len(per) / 2)))
    n = r1 - r0 + 1
    m = max(min(3, n), int(round(n * (0.7 - 0.35 * s))))
    diph = name.rstrip('012') in _DIPHTHONGS
    hi_a = r1 - m + 1
    lo_a = r0
    if diph:
        lo_a = min(hi_a, r0 + int(0.15 * n))
        hi_a = max(lo_a, min(hi_a, r0 + int(0.6 * n) - m))
    d = np.r_[np.linalg.norm(np.diff(np.asarray(lsf, np.float64), axis=0), axis=1), 0.0]
    lg = np.log(np.maximum(np.asarray(gain, np.float64), 1e-9))
    gd = np.r_[np.abs(np.diff(lg)), 0.0]
    centre = (r0 + r1) / 2.0
    best: Optional[Tuple[float, int, int]] = None
    for a in range(lo_a, hi_a + 1):
        b = a + m - 1
        cost = float(d[a:b].sum() + 0.02 * gd[a:b].sum())
        if not diph:
            cost *= 1.0 + 0.5 * abs((a + b) / 2.0 - centre) / max(1, n)
        if best is None or cost < best[0]:
            best = (cost, a, b)
    assert best is not None
    return best[1], best[2]


def walk_plan(per: Sequence[int], a: int, b: int, want: float, rng: random.Random
              ) -> Tuple[List[int], List[int], List[int]]:
    """(way in, walk, way out) as lists of source frames: the frames before ``a``, a walk over ``a``..``b`` that
    starts at ``b`` going back and ends going forward at ``b``, and the frames after ``b``. The walk is long
    enough that the three together hold ``want`` source samples."""
    nf = len(per)
    lens = [abs(int(v)) for v in per]
    onset, offset = list(range(0, a)), list(range(b + 1, nf))
    need = want - sum(lens[j] for j in onset) - sum(lens[j] for j in offset)
    loop = list(range(a, b + 1))
    got = sum(lens[j] for j in loop)
    if a == b:
        while got < need:
            loop.append(a)
            got += lens[a]
        return onset, loop, offset
    cur, step = b, -1
    while got < need:
        nxt = cur + step
        if nxt < a or nxt > b or (a < cur < b and rng.random() < TURN_CHANCE):
            step = -step
            nxt = cur + step
        loop.append(nxt)
        got += lens[nxt]
        cur = nxt
    while cur < b:                       # end going forward, so the unit's way out follows naturally
        cur += 1
        loop.append(cur)
    return onset, loop, offset


def plan_walk(inv: Any, unit: int, want: float, smoothness: Any, seed: int, name: str = '') -> Walk:
    """The walk that plays ``unit`` for ``want`` source samples (the sound's wanted length in samples at the
    voice's rate) at ``smoothness`` (0..100). ``seed``: :func:`walk_seed`."""
    u = inv.units[unit]
    per = np.asarray(u.period)
    s = smoothness_fraction(smoothness)
    a, b = steady_window(per, inv_mod.unit_lsf(inv, u), u.gain, s, name)
    onset, loop, offset = walk_plan(per, a, b, float(want), random.Random(seed))
    return Walk(int(unit), onset + loop + offset, len(onset), len(onset) + len(loop), s)


def walk_periods(inv: Any, walk: Walk, whisper: bool = False) -> List[int]:
    """The signed period lengths of a walk's frames (as the decoder hands them over: all unvoiced in whisper)."""
    per = inv.units[walk.unit].period
    out = [int(per[j]) for j in walk.plan]
    return [-abs(p) for p in out] if whisper else out


# =============================================================================================
# the virtual unit
# =============================================================================================
_TAIL = 256                       # the response is measured over the excitation plus this many samples
_IMPULSE = 64                     # ... and a noise frame by an impulse of this length (then times its period)


def _energies(cache: Any, frames: Sequence[int], lpc_rows: np.ndarray) -> np.ndarray:
    """Output energy of each source frame ``frames[k]`` through ``1/A(z)`` of ``lpc_rows[k]``, from rest: a voiced
    frame's pulse over its length plus _TAIL samples; an unvoiced frame as noise at its gain (the energy of the
    impulse response over _IMPULSE + _TAIL samples, times gain squared and its period). The response is
    computed in the frequency domain (_NFFT points, far longer than the filters ring)."""
    inv_a = 1.0 / np.fft.rfft(np.asarray(lpc_rows, np.float64), _NFFT, axis=-1)
    out = np.empty(len(frames))
    spectra: Dict[int, np.ndarray] = {}
    for k, j in enumerate(frames):
        if cache.periods[j] > 0 and j in cache.pulses:
            x = spectra.get(j)
            if x is None:
                x = spectra[j] = np.fft.rfft(np.asarray(cache.pulses[j], np.float64), _NFFT)
            y = np.fft.irfft(x * inv_a[k], _NFFT)[:len(cache.pulses[j]) + _TAIL]
            out[k] = float(np.dot(y, y))
        else:
            h = np.fft.irfft(inv_a[k], _NFFT)[:_IMPULSE + _TAIL]
            g = float(cache.gains[j])
            out[k] = g * g * float(np.dot(h, h)) * abs(int(cache.periods[j]))
    return out


def walk_cache(inv: Any, cache: Any, walk: Walk) -> Any:
    """The virtual unit of ``walk``: a :class:`voiceforge.ms.synth._UnitCache` whose frames are the unit's
    decoded frames (``cache``: the unit's own cache) in walk order. In the walked part the LSFs are averaged
    along the walk (a triangle, 1 + round(7 s) frames each way) and every frame is scaled so that it comes out at
    a level on the straight line (dB) between the walk's ends, averaged the same way; the way in and the way out
    are the unit's frames unchanged."""
    from . import synth as S
    u = inv.units[walk.unit]
    plan = list(walk.plan)
    lo, hi = int(walk.lo), int(walk.hi)
    lsf = inv_mod.unit_lsf(inv, u)
    L = lsf[plan].astype(np.float64)
    n = len(plan)
    w = 1 + int(round(7 * walk.s))
    uniq = sorted(set(plan))
    lpc_o = np.asarray(cache.lpc, np.float64)
    e_o = dict(zip(uniq, np.maximum(_energies(cache, uniq, lpc_o[uniq]), 1e-12)))
    le = np.log(np.array([e_o[j] for j in plan]))
    Ls, T = L.copy(), le.copy()
    for k in range(lo, hi):
        a, b = max(0, k - w), min(n, k + w + 1)
        wt = np.array([w + 1 - abs(q - k) for q in range(a, b)], np.float64)
        wt /= wt.sum()
        Ls[k] = (L[a:b] * wt[:, None]).sum(axis=0)
        T[k] = float((le[a:b] * wt).sum())
    if hi - lo > 1:                      # the level: a straight line (dB) between the walk's ends, no swells
        t0, t1 = T[lo], T[hi - 1]
        for k in range(lo, hi):
            T[k] = t0 + (t1 - t0) * (k - lo) / float(hi - 1 - lo)
    lpc = S.lsf_to_lpc(Ls.astype(np.float32))
    periods = [int(cache.periods[j]) for j in plan]
    gains = np.asarray(cache.gains, np.float32)[plan].copy()
    scale = np.ones(n)
    if hi > lo:
        e_new = np.maximum(_energies(cache, plan[lo:hi], np.asarray(lpc[lo:hi], np.float64)), 1e-12)
        scale[lo:hi] = np.sqrt(np.exp(T[lo:hi]) / e_new)
    pulses: Dict[int, np.ndarray] = {}
    for k, j in enumerate(plan):
        sc = float(scale[k])
        if cache.periods[j] > 0 and j in cache.pulses:
            p = cache.pulses[j]
            pulses[k] = p if not lo <= k < hi else (p.astype(np.float64) * sc).astype(np.float32)
        if lo <= k < hi:                 # (a voiced frame's gain matters only in whisper, where it becomes noise)
            gains[k] = np.float32(float(cache.gains[j]) * sc)
    return S._UnitCache(periods, lpc, gains, pulses)


def piece(cache: Any, lo: int, hi: int) -> Any:
    """Frames ``lo`` .. ``hi`` (end exclusive) of a unit cache, as a unit of their own (the singer cuts one walk
    into the segments of a held note)."""
    from . import synth as S
    return S._UnitCache([int(p) for p in cache.periods[lo:hi]], cache.lpc[lo:hi], cache.gains[lo:hi],
                        {k - lo: v for k, v in cache.pulses.items() if lo <= k < hi})
