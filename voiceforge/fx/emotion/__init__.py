"""Emotion styles (round 4): Laughter, Hysterical, Crying and Deranged as real performances.

The 1.0.0 effects wobbled the same speech ("a tremolo"); these styles add the voice's own laughs,
giggles and sobs, breaths, gasps and sniffs, change the rhythm (stretched, rushed and held words,
pauses for the inserts) and the melody. They need the whole line and make it longer, so they run
as an *utterance* stage: ``n`` samples in, ``m`` out, plus a :class:`PosMap` that moves events and
bookmarks to where their sound ends up.

    y, pmap = emotion.perform(x, sr, 'crying', 'sobbing', text=text, kit=kit, seed=1)
    out_pos = pmap.map(in_pos)

They use only what Fantasia X can also know live: the audio, its pitch, its pauses and syllable
nuclei, and the text (for the phrase breaks). The kit (:class:`Kit`) holds the base voice's own
vowels; without one the line's longest vowel is used.
"""
from __future__ import annotations

import dataclasses
from typing import Any, Optional, Sequence, Union

import numpy as np

from ..spec import STYLE_CHOICES
from .core import Rand, active_rms, finish
from .designs import DESIGNS
from .kit import KIT_PITCHES, KIT_SYLLABLES, Kit
from .line import PAD_S, Line
from .plan import Build, render
from .synth import Synth

__all__ = ['STYLES', 'CLASSIC', 'EFFECTS', 'Kit', 'KIT_PITCHES', 'KIT_SYLLABLES', 'PosMap', 'EmotionStage', 'perform',
           'is_utterance_style']

CLASSIC = 'classic'
STYLES = STYLE_CHOICES            # effect -> style names (the new styles first, 'classic' last)
EFFECTS = tuple(STYLES)

SUB_BUILD, SUB_SYNTH, SUB_JUMPS = 1, 2, 3      # random sub-streams (rng.P_EMOTION, voice field)


def is_utterance_style(effect: str, style: str) -> bool:
    return effect in STYLES and style in STYLES[effect] and style != CLASSIC


class PosMap:
    """Monotonic input -> output sample map of an utterance stage: segments ``(in_a, in_b, out_a,
    out_b)`` in order; a segment with ``in_a == in_b`` is inserted output (a gap). A position maps
    to its first occurrence, so an event at a gap's input position lands before the insert."""

    def __init__(self, segs: Sequence[tuple[float, float, float, float]], n_in: int, n_out: int):
        self.segs = [tuple(float(v) for v in s) for s in segs]
        self.n_in, self.n_out = int(n_in), int(n_out)

    @classmethod
    def identity(cls, n: int) -> 'PosMap':
        return cls([(0.0, float(n), 0.0, float(n))], n, n)

    def map(self, p: float) -> float:
        for a, b, oa, ob in self.segs:
            if b > a and a <= p <= b:
                return oa + (p - a) / (b - a) * (ob - oa)
            if b == a and p == a:
                return oa
            if a > p:
                return oa
        if not self.segs:
            return p
        a, b, oa, ob = self.segs[-1]
        return ob + (p - b)

    def map_right(self, p: float) -> float:
        """Where the output goes on just after ``p``: past an insert at ``p`` (``map`` is before it)."""
        for a, b, oa, ob in self.segs:
            if b > a and a <= p < b:
                return oa + (p - a) / (b - a) * (ob - oa)
            if a > p:
                return oa
        if not self.segs:
            return p
        a, b, oa, ob = self.segs[-1]
        return ob + (p - b)

    def map_pos(self, p: int) -> int:
        """Integer sample position (rounded half up, clipped to the output)."""
        v = self.map(float(p))
        return max(0, min(self.n_out, int(np.floor(v + 0.5))))

    def is_identity(self, n: Optional[int] = None) -> bool:
        n = self.n_in if n is None else int(n)
        return self.n_in == self.n_out == n and self.segs == [(0.0, float(n), 0.0, float(n))]

    def then(self, other: 'PosMap') -> 'PosMap':
        """This map followed by ``other``: ``then(other).map(p) == other.map(self.map(p))``. The
        segments are split where ``other`` has a corner, and its inserts stay inserts."""
        if other.is_identity(self.n_out):
            return self
        if self.is_identity(other.n_in):
            return PosMap(other.segs, self.n_in, other.n_out)
        cuts = sorted({v for c, d, _, _ in other.segs for v in (c, d)})
        segs: list[tuple[float, float, float, float]] = []
        for a, b, oa, ob in self.segs:
            if b == a or ob <= oa:                  # an insert (or a part that was cut out): one piece
                segs.append((a, b, other.map(oa), other.map(ob)))
                continue
            ts = [oa] + [t for t in cuts if oa < t < ob] + [ob]
            k = (b - a) / (ob - oa)
            for i in range(len(ts) - 1):
                p0 = a + (ts[i] - oa) * k
                p1 = b if i == len(ts) - 2 else a + (ts[i + 1] - oa) * k
                lo, hi = other.map(ts[i]), other.map_right(ts[i])
                if hi > lo:                         # other inserts here
                    segs.append((p0, p0, lo, hi))
                segs.append((p0, p1, hi, other.map(ts[i + 1])))
        if self.segs:                               # other's insert at the very end (a closing sound)
            b, ob = self.segs[-1][1], self.segs[-1][3]
            lo, hi = other.map(ob), other.map_right(ob)
            if hi > lo:
                segs.append((b, b, lo, hi))
        return PosMap(segs, self.n_in, other.n_out)

    def move_events(self, events: Sequence[Any]) -> list:
        """Events (with ``pos``) moved through the map; order is kept."""
        out = []
        for e in events:
            if dataclasses.is_dataclass(e):
                out.append(dataclasses.replace(e, pos=self.map_pos(int(e.pos))))
            elif hasattr(e, '_replace'):
                out.append(e._replace(pos=self.map_pos(int(e.pos))))
            elif isinstance(e, dict):
                d = dict(e)
                d['pos'] = self.map_pos(int(e['pos']))
                out.append(d)
            else:
                raise TypeError('cannot move event %r' % (e,))
        return out


def _plan_map(plan, line, n_out: int) -> PosMap:
    """The plan as a sample map. The output is ``int(total * sr)`` samples, so the positions are
    clipped to it; the end of a long trailing silence that the plan leaves out maps to the end."""
    sr = line.sr
    segs = []
    o = 0.0
    for a, b, L in plan.segs:
        ia = (a - line.pad_s) * sr
        ib = (b - line.pad_s) * sr
        segs.append((ia, ib, min(o * sr, float(n_out)), min((o + L) * sr, float(n_out))))
        o += L
    if segs and segs[-1][1] < line.n_in:
        end = segs[-1][3]
        segs.append((segs[-1][1], float(line.n_in), end, end))
    return PosMap(segs, line.n_in, n_out)


def resolve_kit(kit: Union[None, str, Kit], line: Line) -> Kit:
    if isinstance(kit, str):
        try:
            kit = Kit.load(kit)
        except (OSError, ValueError):
            kit = None
    if isinstance(kit, Kit) and len(kit) and kit.sr == line.sr:
        return kit
    return Kit.from_line(line)


def perform(x: np.ndarray, sr: int, effect: str, style: str, intensity: float = 100.0, text: Optional[str] = None,
            kit: Union[None, str, Kit] = None, seed: int = 1, eff: int = 0) -> tuple[np.ndarray, PosMap]:
    """Perform float line ``x`` in ``style`` of ``effect``; returns ``(y, posmap)``.

    ``intensity`` (%) scales the melody, breath, creak and shout and the loudness of the inserted
    sounds (100 = as designed); the timing stays. ``text`` finds the phrase breaks (without it the
    pauses of 150 ms or more are used). ``eff`` is the effect's index in its chain (random streams)."""
    x = np.asarray(x, dtype=np.float64)
    n = len(x)
    if n == 0 or not is_utterance_style(effect, style):
        return x.copy(), PosMap.identity(n)
    line = Line(x, sr, text)
    if not line.ok:
        return x.copy(), PosMap.identity(n)
    k = resolve_kit(kit, line)
    if not len(k):
        return x.copy(), PosMap.identity(n)
    seed = int(seed) & 0xFFFFFFFF
    synth = Synth(line, k, Rand(seed, eff, SUB_SYNTH), eff)
    B = Build(line, k, synth, Rand(seed, eff, SUB_BUILD))
    B.jumps = Rand(seed, eff, SUB_JUMPS)
    curves_fn, opts = DESIGNS[effect][style](B, synth)
    y = render(line, B.P, curves_fn, opts, seed, eff, intensity / 100.0)
    y = finish(y, sr, active_rms(x, sr))
    return y, _plan_map(B.P, line, len(y))


class EmotionStage:
    """The chain stage of an emotion style: a whole utterance in, a longer one out
    (``changes_length``); :func:`voiceforge.fx.apply_ex` calls :meth:`perform` and moves the events."""
    kind = 'emotion'
    latency = 0
    changes_length = True

    def __init__(self, eff: int, effect: str, style: str, intensity: float):
        self.eff, self.effect, self.style, self.intensity = int(eff), effect, style, float(intensity)

    def perform(self, x: np.ndarray, ctx: Any) -> tuple[np.ndarray, PosMap]:
        return perform(x, ctx.sr, self.effect, self.style, self.intensity, getattr(ctx, 'text', None),
                       getattr(ctx, 'kit', None), ctx.seed, self.eff)

    def run(self, x: np.ndarray, ctx: Any) -> np.ndarray:
        return self.perform(x, ctx)[0]

    def describe(self) -> str:
        return 'emotion %s / %s' % (self.effect, self.style)
