"""What the Wave Synth speaks: a line of phones with their times and the intonation.

The Wave Synth makes only the sound. Which phones a text has, how long each one lasts and how the pitch moves
come from a *reader*: the Microsoft engine's front end (Sam, Mary, Mike or a voice of your own), through
:class:`voiceforge.perform.timeline.Timeline`. A :class:`PhoneLine` keeps just what the synthesizer needs from
it, so the synthesizer never depends on the Microsoft engine, and tests can build a line by hand
(:meth:`PhoneLine.from_phones`).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np

from ..errors import ValidationError

__all__ = ['LinePhone', 'LineWord', 'PhoneLine', 'F0_STEP']

#: the step of the stored pitch curve (seconds)
F0_STEP = 0.005


@dataclass
class LinePhone:
    """A phone of the line: its engine name (``'AA1'``; ``''`` for a pause), its start and end in samples at
    :attr:`PhoneLine.rate`, the reader's mean amplitude for it (0 = not known) and the word it belongs to."""
    name: str
    start: int
    end: int
    amp: float = 0.0
    word: int = -1

    @property
    def is_pause(self) -> bool:
        return not self.name


@dataclass
class LineWord:
    """A word of the text and the indices of its phones."""
    text: str
    phones: List[int] = field(default_factory=list)


@dataclass
class PhoneLine:
    rate: int
    phones: List[LinePhone]
    f0_times: np.ndarray
    f0_hz: np.ndarray
    words: List[LineWord] = field(default_factory=list)
    text: str = ''
    reader: str = ''

    # ------------------------------------------------------------------ making one
    @classmethod
    def from_timeline(cls, tl: Any, reader: str = '') -> 'PhoneLine':
        """The phones, times, amplitudes, words and pitch curve of a Speech editor timeline
        (:class:`voiceforge.perform.timeline.Timeline`), as the Microsoft engine would place them."""
        spans = tl.phone_spans()
        phones = [LinePhone(p.name if p.unit else '', int(a), int(b), float(np.mean(p.amp)) if p.amp else 0.0,
                            int(getattr(p, 'word', -1))) for p, (a, b) in zip(tl.phones, spans)]
        times, hz = tl.f0_curve(step=F0_STEP)
        by_word: Dict[int, List[int]] = {}
        for i, p in enumerate(tl.phones):
            if getattr(p, 'word', -1) >= 0:
                by_word.setdefault(int(p.word), []).append(i)
        words = [LineWord(str(w.text), by_word.get(int(w.index), [])) for w in tl.words]
        return cls(int(tl.sample_rate), phones, np.asarray(times, float), np.asarray(hz, float), words,
                   str(getattr(tl, 'text', '') or ''), reader)

    @classmethod
    def from_text(cls, reader: Any, text: str, engine: str = 'auto') -> 'PhoneLine':
        """``text`` read by ``reader`` (a Microsoft voice: ``'sam'``, ``'mary'``, ``'mike'``, a .vce path or an
        open voice): the installed engine when it is there, else VoiceForge's own front end (``engine``)."""
        from ..perform.timeline import Timeline
        tl = Timeline.from_text(reader, text, engine=engine)
        name = reader if isinstance(reader, str) else str(getattr(reader, 'name', '') or '')
        return cls.from_timeline(tl, name)

    @classmethod
    def from_phones(cls, phones: Sequence[Tuple[str, float]], rate: int = 22050,
                    f0: Union[None, float, Tuple[Sequence[float], Sequence[float]]] = None,
                    text: str = '', words: Optional[Sequence[Tuple[str, Sequence[int]]]] = None,
                    amp: float = 1.0) -> 'PhoneLine':
        """A line built by hand: ``phones`` as (name, seconds); ``''`` or ``'_'`` is a pause. ``f0``: a pitch
        curve (times, Hz), one pitch for the whole line, or None for a speaking contour that falls from 120 to
        90 Hz with a rise on every stressed vowel."""
        out: List[LinePhone] = []
        pos = 0
        for name, secs in phones:
            if not (secs >= 0 and math.isfinite(secs)):
                raise ValidationError('a phone needs a length of 0 s or more (got %r for %r)' % (secs, name))
            n = int(round(float(secs) * rate))
            nm = '' if name in ('', '_') else str(name)
            out.append(LinePhone(nm, pos, pos + n, 0.0 if not nm else float(amp)))
            pos += n
        total = pos / float(rate)
        times = np.arange(int(math.ceil(total / F0_STEP)) + 1) * F0_STEP
        if f0 is None:
            hz = 120.0 - 30.0 * times / max(total, 1e-9)
            for p in out:                              # an accent on stressed vowels
                if p.name[-1:] == '1':
                    a, b = p.start / float(rate), p.end / float(rate)
                    hz = hz + 12.0 * np.exp(-0.5 * ((times - 0.5 * (a + b)) / max(0.04, 0.4 * (b - a))) ** 2)
        elif isinstance(f0, (int, float)):
            hz = np.full(len(times), float(f0))
        else:
            ft, fh = (np.asarray(x, float) for x in f0)
            hz = np.interp(times, ft, fh)
        for p in out:                                  # no pitch in pauses, as the engine's curve
            if p.is_pause:
                a, b = p.start / float(rate), p.end / float(rate)
                hz[(times >= a) & (times < b)] = 0.0
        ws = [LineWord(str(t), [int(i) for i in idx]) for t, idx in (words or [])]
        for w_i, w in enumerate(ws):
            for i in w.phones:
                if 0 <= i < len(out):
                    out[i].word = w_i
        return cls(int(rate), out, times, hz, ws, text or ' '.join(w.text for w in ws))

    # ------------------------------------------------------------------ what it is
    @property
    def seconds(self) -> float:
        return (self.phones[-1].end / float(self.rate)) if self.phones else 0.0

    def spans(self, rate: int, speed: float = 1.0) -> List[Tuple[int, int]]:
        """The phones' (start, end) in samples at ``rate`` for a line spoken ``speed`` times as fast: exactly
        where the synthesizer puts them."""
        scale = rate / float(self.rate) / float(speed)
        return [(int(round(p.start * scale)), int(round(p.end * scale))) for p in self.phones]

    def balloon_text(self) -> str:
        """The words joined by spaces: the text MS Agent's balloon shows."""
        return ' '.join(w.text for w in self.words if w.text) or self.text

    def lwv_timeline(self, rate: int, speed: float = 1.0) -> dict:
        """The phones (by name) and words in samples at ``rate``, for
        :func:`voiceforge.agent.lwv.write_lwv` and Speak in MS Agent. A word the reader spoke together with
        the one before it ("out of") shares that word's time by its number of letters."""
        spans = self.spans(rate, speed)
        phones = [{'name': p.name or '_', 'start': a, 'end': b} for p, (a, b) in zip(self.phones, spans)]
        words: List[dict] = []
        groups: List[Tuple[int, int, List[str]]] = []
        for w in self.words:
            idx = [i for i in w.phones if 0 <= i < len(spans)]
            if idx:
                groups.append((spans[idx[0]][0], spans[idx[-1]][1], [w.text]))
            elif groups and w.text:
                groups[-1][2].append(w.text)
        for a, b, texts in groups:
            n = [max(1, len(re.sub(r'\W', '', t))) for t in texts]
            total, acc = float(sum(n)), 0
            for t, k in zip(texts, n):
                s = a + int(round((b - a) * acc / total))
                acc += k
                e = a + int(round((b - a) * acc / total))
                words.append({'text': t, 'start': s, 'end': e})
        return {'phones': phones, 'words': words}

    # ------------------------------------------------------------------ files
    def to_dict(self) -> dict:
        return {'rate': self.rate, 'text': self.text, 'reader': self.reader,
                'phones': [[p.name, p.start, p.end, p.amp, p.word] for p in self.phones],
                'words': [[w.text, list(w.phones)] for w in self.words],
                'f0_times': [float(x) for x in self.f0_times], 'f0_hz': [float(x) for x in self.f0_hz]}

    @classmethod
    def from_dict(cls, d: dict) -> 'PhoneLine':
        try:
            phones = [LinePhone(str(n), int(a), int(b), float(amp), int(w)) for n, a, b, amp, w in d['phones']]
            words = [LineWord(str(t), [int(i) for i in idx]) for t, idx in d.get('words') or []]
            return cls(int(d['rate']), phones, np.asarray(d['f0_times'], float), np.asarray(d['f0_hz'], float),
                       words, str(d.get('text') or ''), str(d.get('reader') or ''))
        except (KeyError, TypeError, ValueError) as e:
            raise ValidationError('not a Wave Synth phone line: %s' % e) from e
