"""The notes the singer has learned from FL Studio, with their places in the song.

Positions are in **ticks**: 960 per quarter note, from the song position FL Studio reports (its PPQ). A note
heard while FL Studio plays is learned with its tick, pitch, velocity, length and the tempo it played at; a
learned note that should have played and did not (the playhead went over it, without a jump) was deleted or
moved, and is forgotten. The n-th note of the score sings the n-th syllable of the lyrics.

The score is monophonic: of notes that start together (a chord) the highest is kept. Two notes that overlap
are kept as they are; a note ends where the next one starts (:meth:`Score.sung_end`).

A **phrase** is a run of notes with less than ``gap`` seconds of silence between them (0.3 s by default); the
singer renders each learned phrase in one piece. :meth:`Score.phrases` lists them and says which are complete
(every length known, and the silence after the last note heard, or the song looping back right after it).
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple

__all__ = ['Score', 'ScoreNote', 'Phrase', 'TICKS', 'tick_of']

#: ticks per quarter note
TICKS = 960
#: notes this close (ticks) are the same note (FL Studio's own grid is finer than any real difference)
SAME_TICK = 3
#: longest phrase rendered in one piece (seconds); a longer run of notes is split at its widest gap
MAX_PHRASE_S = 40.0
#: loop ends remembered (the latest)
MAX_CUTS = 16


def tick_of(ppq: float) -> int:
    """The tick of a song position in quarter notes."""
    return int(round(float(ppq) * TICKS))


@dataclass
class ScoreNote:
    """A learned note: ``tick`` (start), ``pitch`` (MIDI), ``velocity`` (1..127), ``length`` (ticks; None while
    the note is still held the first time) and ``tempo`` (bpm when it started)."""
    tick: int
    pitch: int
    velocity: int
    length: Optional[int]
    tempo: float

    def to_list(self) -> list:
        return [self.tick, self.pitch, self.velocity, self.length, round(self.tempo, 4)]

    @classmethod
    def from_list(cls, x: list) -> 'ScoreNote':
        return cls(int(x[0]), int(x[1]), int(x[2]), None if x[3] is None else int(x[3]), float(x[4]))

    def seconds(self, ticks: int) -> float:
        """``ticks`` as seconds at this note's tempo."""
        return ticks * 60.0 / (TICKS * max(1e-3, self.tempo))


@dataclass
class Phrase:
    """Notes ``first`` .. ``end - 1`` of the score; ``complete`` when every length is known and the silence after
    it was heard (or the next note is known)."""
    first: int
    end: int
    complete: bool


class Score:
    """The learned notes (module docstring). ``version`` grows with every change."""

    def __init__(self) -> None:
        self.notes: List[ScoreNote] = []
        self._ticks: List[int] = []
        #: song ranges played through without a jump ([start, end) ticks, merged): what is known to be there
        self.heard_ranges: List[Tuple[int, int]] = []
        #: where FL Studio jumped back from (ticks): loop ends. A phrase that ends there is complete.
        self.cuts: List[int] = []
        self.version = 0
        #: grows when the heard ranges grow (a phrase may have become complete)
        self.ranges_version = 0

    # ------------------------------------------------------------------ lookups
    def __len__(self) -> int:
        return len(self.notes)

    def find(self, tick: int, tol: int = SAME_TICK) -> Optional[int]:
        """Index of the note at ``tick`` (within ``tol``), else None."""
        i = bisect.bisect_left(self._ticks, tick - tol)
        best = None
        while i < len(self._ticks) and self._ticks[i] <= tick + tol:
            if best is None or abs(self._ticks[i] - tick) < abs(self._ticks[best] - tick):
                best = i
            i += 1
        return best

    def rank(self, tick: int) -> int:
        """How many learned notes start before ``tick`` (= the syllable number of a note at ``tick``)."""
        i = self.find(tick)
        return i if i is not None else bisect.bisect_left(self._ticks, tick)

    def sung_end(self, i: int) -> Optional[int]:
        """Where note ``i`` stops sounding (ticks): its end, or the start of the next note if that is sooner.
        None while its length is unknown and no later note is known."""
        n = self.notes[i]
        nxt = self.notes[i + 1].tick if i + 1 < len(self.notes) else None
        if n.length is None:
            return nxt
        end = n.tick + n.length
        return min(end, nxt) if nxt is not None else end

    def known(self, a: int, b: int) -> bool:
        """True when the song from tick ``a`` to ``b`` was played through (nothing else is there)."""
        for x, y in self.heard_ranges:
            if x <= a and b <= y:
                return True
        return False

    # ------------------------------------------------------------------ learning
    def _changed(self) -> None:
        self.version += 1

    def note_on(self, tick: int, pitch: int, velocity: int, tempo: float) -> Tuple[int, bool]:
        """Learn a note starting at ``tick`` (a learned note there takes its pitch, velocity and tempo). Returns
        (its index, whether the score changed). The caller keeps only the top note of a chord."""
        i = self.find(tick)
        tempo = float(tempo)
        if i is not None:
            n = self.notes[i]
            changed = (n.pitch != pitch or n.velocity != velocity or abs(n.tempo - tempo) > 0.01)
            if changed:
                n.pitch, n.velocity, n.tempo = int(pitch), int(velocity), tempo
                n.length = None
                self._changed()
            return i, changed
        j = bisect.bisect_left(self._ticks, tick)
        self.notes.insert(j, ScoreNote(int(tick), int(pitch), int(velocity), None, tempo))
        self._ticks.insert(j, int(tick))
        self._changed()
        return j, True

    def note_off(self, tick_on: int, tick_off: int) -> bool:
        """The note that started at ``tick_on`` ended at ``tick_off``. Returns whether the score changed."""
        i = self.find(tick_on)
        if i is None:
            return False
        n = self.notes[i]
        length = max(1, int(tick_off) - n.tick)
        if n.length is not None and abs(n.length - length) <= SAME_TICK:
            return False
        n.length = length
        self._changed()
        return True

    def passed(self, a: int, b: int, heard: Iterable[int]) -> List[ScoreNote]:
        """The playhead went from tick ``a`` to ``b`` without a jump and these note ticks were heard: forget the
        learned notes in [a, b) that were not (deleted or moved), remember the range as known. Returns them."""
        if b <= a:
            return []
        hs = sorted(int(h) for h in heard)
        gone: List[ScoreNote] = []
        lo = bisect.bisect_left(self._ticks, a)
        hi = bisect.bisect_left(self._ticks, b)
        keep: List[ScoreNote] = []
        for n in self.notes[lo:hi]:
            k = bisect.bisect_left(hs, n.tick - SAME_TICK)
            if k < len(hs) and hs[k] <= n.tick + SAME_TICK:
                keep.append(n)
            else:
                gone.append(n)
        if gone:
            self.notes[lo:hi] = keep
            self._ticks = [n.tick for n in self.notes]
            self._changed()
        self._add_range(a, b)
        return gone

    def _add_range(self, a: int, b: int) -> None:
        rs = sorted(self.heard_ranges + [(int(a), int(b))])
        out: List[Tuple[int, int]] = []
        for x, y in rs:
            if out and x <= out[-1][1] + SAME_TICK:
                out[-1] = (out[-1][0], max(out[-1][1], y))
            else:
                out.append((x, y))
        if out != self.heard_ranges:
            self.heard_ranges = out
            self.ranges_version += 1

    def add_cut(self, tick: int) -> None:
        """FL Studio jumped back from ``tick`` (a loop's end)."""
        tick = int(tick)
        if any(abs(c - tick) <= SAME_TICK for c in self.cuts):
            return
        self.cuts = (self.cuts + [tick])[-MAX_CUTS:]
        self.ranges_version += 1

    def clear(self) -> None:
        """Forget everything."""
        self.notes, self._ticks, self.heard_ranges, self.cuts = [], [], [], []
        self._changed()

    # ------------------------------------------------------------------ phrases
    def gap_after(self, i: int) -> Optional[float]:
        """Seconds of silence between note ``i``'s end and the next note (None when either is unknown)."""
        if i + 1 >= len(self.notes):
            return None
        end = self.sung_end(i)
        if end is None:
            return None
        return self.notes[i].seconds(self.notes[i + 1].tick - end)

    def phrases(self, gap: float = 0.3) -> List[Phrase]:
        """The phrases of the score (module docstring)."""
        out: List[Phrase] = []
        n = len(self.notes)
        if not n:
            return out
        start = 0
        for i in range(n):
            g = self.gap_after(i)
            last = i + 1 >= n or (g is not None and g >= gap)
            if not last:
                continue
            out.extend(self._split(start, i + 1, gap))
            start = i + 1
        return out

    def _split(self, a: int, b: int, gap: float) -> List[Phrase]:
        """Phrase(s) for notes a..b-1: complete or not, split when longer than :data:`MAX_PHRASE_S`."""
        notes = self.notes
        span = self.phrase_seconds(a, b)
        if span > MAX_PHRASE_S and b - a > 1:
            gaps = [(self.notes[i].seconds(self.notes[i + 1].tick - (self.sung_end(i) or self.notes[i + 1].tick)), i)
                    for i in range(a, b - 1)]
            # the widest gap nearest the middle
            mid = notes[a].tick + (notes[b - 1].tick - notes[a].tick) // 2
            _, cut = max(gaps, key=lambda g: (round(g[0], 3), -abs(notes[g[1]].tick - mid)))
            return self._split(a, cut + 1, gap) + self._split(cut + 1, b, gap)
        lens_ok = all(notes[i].length is not None for i in range(a, b))
        end = self.sung_end(b - 1)
        after_ok = False
        if lens_ok and end is not None:
            if b < len(notes):
                after_ok = True                  # the next note is known and far enough away
            else:
                g = int(round(gap * notes[b - 1].tempo * TICKS / 60.0))
                after_ok = self.known(end, end + g) or any(
                    end - 2 * SAME_TICK <= c <= end + g and (c <= end + 8 or self.known(end, c - 8))
                    for c in self.cuts)          # the song loops back right after it
        return [Phrase(a, b, bool(lens_ok and after_ok))]

    def phrase_seconds(self, a: int, b: int) -> float:
        """Seconds from the start of note ``a`` to the end of note ``b - 1`` (unknown lengths count as one beat)."""
        t = 0.0
        for i in range(a, b - 1):
            t += self.notes[i].seconds(self.notes[i + 1].tick - self.notes[i].tick)
        end = self.sung_end(b - 1)
        last = self.notes[b - 1]
        t += last.seconds((end - last.tick) if end is not None else TICKS)
        return t

    def phrase_of(self, i: int, gap: float = 0.3) -> Optional[Phrase]:
        """The phrase holding note ``i``."""
        for p in self.phrases(gap):
            if p.first <= i < p.end:
                return p
        return None

    # ------------------------------------------------------------------ saving
    def to_dict(self) -> Dict[str, Any]:
        return {'format': 'voiceforge.singer.score/1', 'ticks': TICKS, 'notes': [n.to_list() for n in self.notes],
                'heard': [list(r) for r in self.heard_ranges], 'cuts': list(self.cuts)}

    @classmethod
    def from_dict(cls, d: Optional[dict]) -> 'Score':
        s = cls()
        if not isinstance(d, dict):
            return s
        try:
            scale = TICKS / float(d.get('ticks') or TICKS)
            notes = [ScoreNote.from_list(x) for x in d.get('notes') or []]
            for n in notes:
                n.tick = int(round(n.tick * scale))
                if n.length is not None:
                    n.length = max(1, int(round(n.length * scale)))
            notes.sort(key=lambda n: n.tick)
            s.notes = notes
            s._ticks = [n.tick for n in notes]
            s.heard_ranges = [(int(round(a * scale)), int(round(b * scale))) for a, b in d.get('heard') or []]
            s.cuts = [int(round(c * scale)) for c in d.get('cuts') or []][-MAX_CUTS:]
        except (TypeError, ValueError, IndexError):
            return cls()
        return s
