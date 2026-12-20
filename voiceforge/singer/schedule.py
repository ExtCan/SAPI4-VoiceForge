"""The audio the plugin will play, and how a new take is spliced into it.

The plugin keeps a buffer of what it will play at each sample (its **schedule**); the singer sends it
**edits**: "from sample ``t0`` on, play this instead, cross-fading over ``fade`` samples; silence after it".
The singer keeps the same schedule (:class:`Schedule`, the plugin's C++ code does exactly the same
arithmetic), so it always knows what is planned.

Where to splice (:func:`plan_splice`): the old schedule is right up to the point where the new take first
differs from it (``D``: where a note that the old schedule does not have begins, or where a note both have
stops holding its vowel). Before that, and after the earliest moment the plugin can still change (``t_min``),
the singer looks for the first place where the two agree: both silent, or both holding the same vowel of the
same note. In a held vowel the new take is moved by up to half a pitch period so its waves line up with the
old ones before the cross-fade (a few milliseconds, never heard). With no such place the switch happens just
before ``D`` (or at ``t_min`` when ``D`` has passed: the take came late).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence

import numpy as np

from .takes import Take, TakeNote

__all__ = ['Edit', 'Schedule', 'Splice', 'plan_splice', 'crossfade_weights', 'SILENCE']

#: a sample below this (about -74 dBFS) is silence
SILENCE = 2e-4
#: a note's vowel is trusted to hold until this long before its steady part ends (the vibrato fades out there)
END_GUARD = 0.10
#: cross-fades (seconds): between silences, inside a held vowel (from 3 periods, within these), otherwise
FADE_SILENCE = 0.002
FADE_STEADY = (0.015, 0.040)
FADE_OTHER = 0.015


def crossfade_weights(n: int) -> np.ndarray:
    """Weights of the new audio over an ``n``-sample cross-fade (a raised cosine from 0 to 1)."""
    if n <= 0:
        return np.zeros(0, np.float32)
    return (0.5 - 0.5 * np.cos(np.pi * (np.arange(n, dtype=np.float64) + 0.5) / n)).astype(np.float32)


@dataclass
class Edit:
    """From sample ``t0`` on play ``pcm`` (float32) instead, cross-fading over the first ``fade`` samples;
    silence after it. An empty ``pcm`` fades the schedule out over ``fade`` samples from ``t0``."""
    t0: int
    fade: int
    pcm: np.ndarray
    how: str = ''

    @property
    def stop(self) -> int:
        return self.t0 + max(len(self.pcm), self.fade)


class Schedule:
    """What will play at each sample from ``base`` on (silence where nothing is planned)."""

    def __init__(self) -> None:
        self.base = 0
        self.buf = np.zeros(0, np.float32)

    @property
    def stop(self) -> int:
        return self.base + len(self.buf)

    def read(self, t: int, n: int) -> np.ndarray:
        out = np.zeros(max(0, int(n)), np.float32)
        a, b = max(int(t), self.base), min(int(t) + int(n), self.stop)
        if b > a:
            out[a - int(t):b - int(t)] = self.buf[a - self.base:b - self.base]
        return out

    def apply(self, e: Edit, now: Optional[int] = None) -> None:
        """Apply an edit. ``now`` (the plugin's side): the part before it has played already and is skipped; the
        cross-fade then starts at ``now`` (at least 64 samples long)."""
        t0, pcm, fade = int(e.t0), np.asarray(e.pcm, np.float32), int(e.fade)
        if len(pcm) == 0:
            pcm = np.zeros(max(fade, 0), np.float32)
        if now is not None and t0 < now:
            skip = int(now) - t0
            pcm = pcm[skip:]
            fade = min(len(pcm), max(fade - skip, 64))
            t0 = int(now)
        fade = max(0, min(fade, len(pcm)))
        old = self.read(t0, fade)
        w = crossfade_weights(fade)
        head = old * (1.0 - w) + pcm[:fade] * w
        if t0 <= self.base:
            keep, self.base = np.zeros(0, np.float32), t0
        else:
            keep = self.read(self.base, t0 - self.base)
        self.buf = np.concatenate([keep, head.astype(np.float32), pcm[fade:]]).astype(np.float32)

    def forget(self, before: int) -> None:
        """Drop what plays before sample ``before`` (the past)."""
        if before > self.base:
            cut = min(len(self.buf), int(before) - self.base)
            self.buf = self.buf[cut:]
            self.base += cut

    def clear(self, t: int) -> None:
        """Nothing planned from ``t`` on."""
        if t <= self.base:
            self.buf = np.zeros(0, np.float32)
            self.base = int(t)
        elif t < self.stop:
            self.buf = self.buf[:int(t) - self.base]


@dataclass
class Splice:
    """Where a take goes in: cross-fade from ``t0`` over ``fade`` samples, the take moved ``shift`` samples;
    ``how`` 'silence' | 'steady' | 'before' | 'late'; ``d`` the point where the old schedule went wrong."""
    t0: int
    fade: int
    shift: int
    how: str
    d: int
    quality: float = 1.0


def _silent_frames(x: np.ndarray, f: int) -> np.ndarray:
    n = len(x) // f
    if n <= 0:
        return np.zeros(0, bool)
    return np.abs(x[:n * f]).reshape(n, f).max(axis=1) < SILENCE


def _align(old: np.ndarray, new_ext: np.ndarray) -> tuple:
    """(best lag into ``new_ext``, normalised correlation) for ``old`` (W samples) against ``new_ext``
    (W + 2h samples)."""
    w = len(old)
    c = np.correlate(new_ext.astype(np.float64), old.astype(np.float64), mode='valid')
    e2 = np.cumsum(np.concatenate([[0.0], new_ext.astype(np.float64) ** 2]))
    en = np.sqrt(np.maximum(e2[w:] - e2[:-w], 1e-20))
    eo = math.sqrt(max(float(np.dot(old, old)), 1e-20))
    q = c / (en[:len(c)] * eo)
    k = int(np.argmax(q))
    return k, float(q[k])


def plan_splice(sched: Schedule, old_notes: Sequence[TakeNote], take: Take, t_min: int, rate: int) -> Optional[Splice]:
    """Where to put ``take`` into ``sched`` (module docstring); None when the take changes nothing."""
    guard = int(END_GUARD * rate)
    t_min = int(t_min)
    by_ident = {}
    for o in old_notes:
        if o.end + rate > t_min:
            by_ident[o.ident] = o
    first_new = min((n.onset for n in take.notes), default=take.start)
    tol = int(0.015 * rate)
    d = math.inf
    pairs = []
    seen = set()
    for k, nn in enumerate(take.notes):
        if nn.end <= t_min:
            continue                             # over before anything can change: nothing to compare
        o = by_ident.get(nn.ident)
        if o is None:
            d = min(d, nn.first)
            continue
        seen.add(nn.ident)
        pairs.append((o, nn))
        # the two agree up to the end of the note's held vowel; past it only if the note ends alike in both and
        # the take goes on with a next note (which then decides)
        same_end = o.known and nn.known and abs(o.end - nn.end) <= tol
        if not (same_end and k + 1 < len(take.notes)):
            d = min(d, min(o.steady1, nn.steady1) - (nn.guard or guard))
    for o in old_notes:
        if o.ident not in seen and o.onset >= first_new - guard and o.end > t_min:
            d = min(d, o.first)
    if not take.notes:
        d = min(d, take.start)
    if math.isinf(d):
        if take.stop <= t_min or sched.stop <= t_min and not len(take.pcm):
            return None
        d = take.stop
    d = int(d)
    if d < t_min:
        return Splice(t_min, int(FADE_OTHER * rate), 0, 'late', d, 0.0)
    # planned notes before the take that it does not sing again stay: not cut before they end (unless the take
    # starts sooner: then where it starts)
    lo = t_min
    for o in old_notes:
        if o.ident not in seen and o.onset < first_new - guard and o.end > t_min:
            lo = max(lo, min(int(o.end), d))
    # candidates in [lo, d]
    best: Optional[Splice] = None
    # 1. both silent
    f = max(1, rate // 1000)
    n = d - lo + f * 4
    if n > 0:
        so = _silent_frames(sched.read(lo, n), f)
        sn = _silent_frames(take.audio(lo, n), f)
        both = so & sn
        run = 3
        if len(both) >= run:
            ok = np.convolve(both.astype(np.int32), np.ones(run, np.int32), mode='valid') == run
            idx = np.flatnonzero(ok)
            if len(idx):
                t = lo + int(idx[0]) * f
                if t <= d:
                    best = Splice(t, int(FADE_SILENCE * rate), 0, 'silence', d)
    # 2. the same vowel held in both
    for o, nn in pairs:
        hz = nn.hz or o.hz or 100.0
        per = max(8, int(round(rate / hz)))
        fade = int(min(max(3 * per, FADE_STEADY[0] * rate), FADE_STEADY[1] * rate))
        g = nn.guard or guard
        a = max(o.steady0, nn.steady0, lo)
        b = min(o.steady1, nn.steady1) - g - fade
        b = min(b, d - fade)
        if b < a:
            continue
        if best is not None and best.t0 <= a:
            continue
        h = per // 2 + 1
        w = max(2 * per, int(0.010 * rate))
        old = sched.read(a, w)
        if float(np.max(np.abs(old))) < SILENCE:
            continue
        lag, q = _align(old, take.audio(a - h, w + 2 * h))
        shift = h - lag
        if q < 0.3:
            fade = int(FADE_STEADY[1] * rate)
            if a + fade > min(o.steady1, nn.steady1) - g:
                fade = max(int(FADE_STEADY[0] * rate), min(o.steady1, nn.steady1) - g - a)
        best = Splice(a, fade, shift, 'steady', d, q)
    if best is not None:
        return best
    fade = int(FADE_OTHER * rate)
    return Splice(max(t_min, d - fade), fade, 0, 'before', d, 0.0)


def edit_for(take: Take, s: Splice) -> Edit:
    """The :class:`Edit` that puts ``take`` in at ``s``."""
    src = s.t0 - s.shift                    # where t0 falls in the (unmoved) take
    pcm = take.audio(src, max(0, take.stop - src))
    return Edit(s.t0, s.fade, pcm, s.how)


def merged_notes(old: Iterable[TakeNote], take: Take, s: Splice) -> List[TakeNote]:
    """The notes planned after the splice: the old ones that started before it (and are not in the take),
    then the take's (moved by the splice's shift) that are still to end."""
    new = [n.shifted(s.shift) for n in take.notes]
    ids = {n.ident for n in new}
    keys = {n.key for n in new}
    out = [o for o in old if o.onset < s.t0 and o.ident not in ids and o.key not in keys]
    out += [n for n in new if n.end > s.t0]
    out.sort(key=lambda n: n.onset)
    return out
