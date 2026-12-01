"""The pitch plan of a sung melody: one curve (seconds -> Hz) shared by every rendering path.

Rules (ARCHITECTURE.md section 13; docs/SINGING.md, "Pitch, glides and vibrato"):

* every note holds its pitch from its onset (the beat, where its vowel starts) to the next note;
* between *joined* notes (a melisma, or syllables sung legato with no rest between them) and with
  ``glide > 0`` the pitch moves along a raised-cosine curve in log frequency that is **centred on
  the beat**: it starts ``glide / 2`` before the new note and ends ``glide / 2`` after it, so the
  pitch is exactly halfway (the geometric mean of the two notes) on the beat. The half-width is
  limited to 45 % of either note, so short notes keep a steady middle;
* with ``glide = 0`` joined notes change pitch on the beat; onset consonants in a legato join are
  therefore sung on the previous note's pitch until the glide starts;
* a note that is *not* joined (it follows a rest or a gap) takes its pitch from ``switch`` (its
  first sound, i.e. the start of its onset consonants), so those consonants carry the new note;
* vibrato (``vibrato_cents`` deep, ``vibrato_rate`` Hz) starts ``vibrato_delay`` seconds after the
  beat with phase 0, fades in over ``VIBRATO_FADE_IN`` seconds, and fades out before a glide into
  the next note so the glide starts from the note's own pitch.

numpy only.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

import numpy as np

__all__ = ['CurveNote', 'PitchCurve', 'VIBRATO_FADE_IN', 'VIBRATO_FADE_OUT', 'GLIDE_MAX_SHARE']

#: seconds over which the vibrato depth rises from 0 to full (raised cosine)
VIBRATO_FADE_IN = 0.15
#: seconds over which the vibrato depth falls to 0 before a glide into the next note
VIBRATO_FADE_OUT = 0.08
#: a glide's half-width is at most this share of either note it joins
GLIDE_MAX_SHARE = 0.45
_INF = float('inf')


@dataclass
class CurveNote:
    """One sung note of the plan: ``start`` = its onset (the beat, where the vowel starts),
    ``end`` = the end of its slot, ``hz`` its pitch, ``joined`` = legato from the previous note,
    ``switch`` = when its pitch takes over if it is not joined (its first sound)."""
    start: float
    end: float
    hz: float
    joined: bool = False
    switch: Optional[float] = None


class PitchCurve:
    """The pitch plan (module docstring). ``at(t)`` gives Hz at times ``t`` (scalar or array)."""

    def __init__(self, notes: Sequence[CurveNote], glide: float = 0.0, vibrato_cents: float = 0.0,
                 vibrato_rate: float = 5.5, vibrato_delay: float = 0.2):
        if not notes:
            raise ValueError('a pitch curve needs at least one note')
        self.notes: List[CurveNote] = list(notes)
        self.glide = max(0.0, float(glide))
        self.vib_c = max(0.0, float(vibrato_cents))
        self.vib_r = max(1e-3, float(vibrato_rate))
        self.vib_d = max(0.0, float(vibrato_delay))
        n = len(self.notes)
        hz = np.array([max(1e-3, float(x.hz)) for x in self.notes])
        start = np.array([float(x.start) for x in self.notes])
        end = np.array([max(float(x.end), float(x.start)) for x in self.notes])
        self._lf = np.log2(hz)
        self._hz = hz
        self._start = start
        self._end = end
        # half-width of the glide INTO note k (0: a step), and where note k's region begins
        half = np.zeros(n)
        reg = np.zeros(n)
        reg[0] = -_INF
        for k in range(1, n):
            x = self.notes[k]
            if x.joined:
                if self.glide > 0 and abs(1200.0 * (self._lf[k] - self._lf[k - 1])) > 0.5:
                    half[k] = max(0.0, min(self.glide / 2.0, GLIDE_MAX_SHARE * (start[k] - start[k - 1]),
                                           GLIDE_MAX_SHARE * (end[k] - start[k])))
                reg[k] = start[k] - half[k]
            else:
                sw = x.switch if x.switch is not None else start[k]
                reg[k] = min(float(sw), start[k])
            reg[k] = max(reg[k], reg[k - 1])
        self._half = half
        self._reg = reg
        # vibrato window per note: [v0, v1) with fade-out before a glide into the next note
        v0 = start + self.vib_d
        v1 = np.append(reg[1:], _INF)
        self._v0, self._v1 = v0, v1
        self._fade_out = np.array([(k + 1 < n and self.notes[k + 1].joined) for k in range(n)])

    # ------------------------------------------------------------------ queries
    def index(self, t: float) -> int:
        """Index of the note whose region contains ``t``."""
        return int(max(0, np.searchsorted(self._reg, t, side='right') - 1))

    def glide_in(self, k: int) -> Tuple[float, float]:
        """(start, end) of the glide into note ``k`` ((start, start) when it has none)."""
        s, h = float(self._start[k]), float(self._half[k])
        return s - h, s + h

    def steady(self, k: int) -> Tuple[float, float]:
        """(start, end) of note ``k``'s steady part: after its own glide, before the next one."""
        a = float(self._start[k] + self._half[k])
        b = float(self._end[k])
        if k + 1 < len(self.notes) and self.notes[k + 1].joined:
            b = min(b, float(self._start[k + 1] - self._half[k + 1]))
        return a, max(a, b)

    def _vib_depth(self, k: np.ndarray, t: np.ndarray) -> np.ndarray:
        if self.vib_c <= 0:
            return np.zeros_like(t)
        v0, v1 = self._v0[k], self._v1[k]
        on = (t >= v0) & (t < v1)
        d = np.where(on, 1.0, 0.0)
        fin = np.clip((t - v0) / VIBRATO_FADE_IN, 0.0, 1.0)
        d = d * (0.5 - 0.5 * np.cos(np.pi * fin))
        fo = np.where(self._fade_out[k], np.clip((v1 - t) / VIBRATO_FADE_OUT, 0.0, 1.0), 1.0)
        d = d * (0.5 - 0.5 * np.cos(np.pi * fo))
        return d * self.vib_c

    def at(self, t):
        """Pitch in Hz at time(s) ``t`` (seconds)."""
        scalar = np.ndim(t) == 0
        ta = np.atleast_1d(np.asarray(t, np.float64))
        k = np.clip(np.searchsorted(self._reg, ta, side='right') - 1, 0, len(self.notes) - 1)
        lf = self._lf[k].copy()
        h = self._half[k]
        g = (h > 0) & (ta < self._start[k] + h)
        moving = g.copy()
        if np.any(g):
            kk = k[g]
            u = np.clip((ta[g] - (self._start[kk] - h[g])) / (2.0 * h[g]), 0.0, 1.0)
            a, b = self._lf[kk - 1], self._lf[kk]
            lf[g] = a + (b - a) * (0.5 - 0.5 * np.cos(np.pi * u))
        if self.vib_c > 0:
            dep = self._vib_depth(k, ta)
            ph = 2.0 * np.pi * self.vib_r * (ta - self._v0[k])
            lf = lf + dep * np.sin(ph) / 1200.0
            moving |= dep > 0
        out = np.where(moving, np.exp2(lf), self._hz[k])          # a hold is the note's exact pitch
        return float(out[0]) if scalar else out

    def hold(self, t):
        """The note's pitch where the curve is a plain hold at ``t`` (no glide, no vibrato), else
        None (scalar ``t``) / 0.0 (array)."""
        scalar = np.ndim(t) == 0
        ta = np.atleast_1d(np.asarray(t, np.float64))
        k = np.clip(np.searchsorted(self._reg, ta, side='right') - 1, 0, len(self.notes) - 1)
        h = self._half[k]
        moving = (h > 0) & (ta < self._start[k] + h)
        if self.vib_c > 0:
            moving |= self._vib_depth(k, ta) > 0
        out = np.where(moving, 0.0, self._hz[k])
        if scalar:
            return None if out[0] <= 0 else float(out[0])
        return out

    def vibrato_in(self, a: float, b: float) -> bool:
        """True when vibrato sounds anywhere in ``a``..``b``."""
        if self.vib_c <= 0 or b <= a:
            return False
        ts = np.linspace(a, b, max(3, int(math.ceil((b - a) / 0.005)) + 1))
        k = np.clip(np.searchsorted(self._reg, ts, side='right') - 1, 0, len(self.notes) - 1)
        return bool(np.any(self._vib_depth(k, ts) > 0))

    def span_range(self, a: float, b: float, step: float = 0.002) -> Tuple[float, float]:
        """(lowest, highest) Hz of the curve over ``a``..``b``."""
        n = max(3, min(2000, int(math.ceil((b - a) / step)) + 1))
        v = self.at(np.linspace(a, b, n))
        return float(v.min()), float(v.max())
