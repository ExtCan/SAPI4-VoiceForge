"""Takes: sung audio for a few notes or a whole phrase, at the plugin's sample rate, with where each note sits.

A take is made by the same renderer as the Sing page (:func:`voiceforge.sing.render.render_result`). Its
positions are plugin samples: a note's ``onset`` is its beat, ``first`` its first sound (the consonants sung
before the beat), ``steady0``..``steady1`` the part of its vowel that holds the note (two takes of the same
note agree there, so the singer switches from one take to another inside it) and ``end`` the end of its slot.
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

log = logging.getLogger('voiceforge.singer.takes')

__all__ = ['Spec', 'TakeNote', 'Take', 'render_take', 'warm_words', 'LEAD_IN', 'TAIL']

#: silence before the first note of a take (grows when its first consonants are long)
LEAD_IN = 0.05
#: silence after the last note (its release)
TAIL = 0.3
#: TruVoice / TTS3000 takes are multiplied by this and never turned down one by one (the Sing page turns a loud
#: render down to fit): the voices peak up to about +1 dB at full level
LH_GAIN = 0.7
#: Microsoft voices sing at this much of their volume: sung low, Sam and Mary reach full scale (the renderer works
#: in 16 bits, so the plugin's own headroom cannot save a sample that is cut there)
MS_GAIN = 0.7


@dataclass
class Spec:
    """A note to sing: ``key`` (its identity), ``onset`` (the beat) and ``end`` in samples, ``pitch``, ``velocity``,
    the syllable (``phones``; None = the default vowel; ``label``, ``word``, ``word_index``, ``melisma``), whether
    the end is ``known`` (False = a guess) and ``trust``: the take matches a full rendering of the note only from
    this sample on (a note whose start was moved later to save time), None = from its steady part."""
    key: Any
    onset: int
    end: int
    pitch: int
    velocity: int = 100
    phones: Optional[Tuple[str, ...]] = None
    label: str = ''
    word: Optional[str] = None
    word_index: int = -1
    melisma: bool = False
    known: bool = True
    heard: bool = True
    trust: Optional[int] = None

    def ident(self) -> Tuple:
        """Two takes with notes of the same ident sing the same note."""
        return (self.key, int(self.pitch), tuple(self.phones or ()), bool(self.melisma))


@dataclass
class TakeNote:
    """Where a note sits in a take (module docstring). ``known``: its end is known (False = a guess); ``heard``:
    its note-on came (False: expected, from a learned phrase); ``off_ok``: its end came as expected."""
    key: Any
    ident: Tuple
    pitch: int
    onset: int
    first: int
    steady0: int
    steady1: int
    end: int
    hz: float
    known: bool = True
    heard: bool = True
    off_ok: bool = False
    missed: bool = False
    #: how long before ``steady1`` the vowel may already move (the vibrato fading out before a glide)
    guard: int = 0

    def shifted(self, d: int) -> 'TakeNote':
        return replace(self, onset=self.onset + d, first=self.first + d, steady0=self.steady0 + d,
                       steady1=self.steady1 + d, end=self.end + d)


@dataclass
class Take:
    """``pcm`` (float32, the plugin's rate) starting at sample ``start``, its ``notes``, the render time
    (``seconds``) and the renderer's ``messages``."""
    pcm: np.ndarray
    start: int
    notes: List[TakeNote] = field(default_factory=list)
    seconds: float = 0.0
    messages: List[str] = field(default_factory=list)

    @property
    def stop(self) -> int:
        return self.start + len(self.pcm)

    def shifted(self, d: int) -> 'Take':
        """The same take ``d`` samples later."""
        return Take(self.pcm, self.start + int(d), [n.shifted(int(d)) for n in self.notes], self.seconds,
                    self.messages)

    def audio(self, t: int, n: int) -> np.ndarray:
        """Samples ``t`` .. ``t + n`` (silence outside the take)."""
        out = np.zeros(max(0, int(n)), np.float32)
        a, b = max(int(t), self.start), min(int(t) + int(n), self.stop)
        if b > a:
            out[a - int(t):b - int(t)] = self.pcm[a - self.start:b - self.start]
        return out

    def cropped(self, t: int, fade: int) -> 'Take':
        """Silence before sample ``t`` (the sound fades in over ``fade`` samples from ``t``); notes that end
        before ``t`` are left out."""
        t = int(t)
        if t <= self.start:
            return self
        pcm = self.pcm[t - self.start:].copy() if t < self.stop else np.zeros(0, np.float32)
        f = min(int(fade), len(pcm))
        if f > 0:
            pcm[:f] *= (0.5 - 0.5 * np.cos(np.pi * (np.arange(f) + 0.5) / f)).astype(np.float32)
        return Take(pcm, t, [n for n in self.notes if n.end > t], self.seconds, self.messages)


_BANKS: Dict[Tuple[int, int], Tuple[np.ndarray, int]] = {}


def resample(x: np.ndarray, rate_in: int, rate_out: int) -> np.ndarray:
    """:func:`voiceforge.wavio.resample` (same filter, same output to rounding), faster for the singer's many
    short takes: the filter bank is made once per pair of rates and each of its phases is applied to a strided
    view of the input (no copies)."""
    from ..wavio import _kernel
    rate_in, rate_out = int(rate_in), int(rate_out)
    x = np.asarray(x, np.float64)
    if rate_in == rate_out or len(x) == 0:
        return x.copy()
    g = math.gcd(rate_in, rate_out)
    up, down = rate_out // g, rate_in // g
    bank = _BANKS.get((up, down))
    if bank is None:
        scale = min(1.0, up / down) * 0.945
        half = 32 / scale
        kmax = int(math.ceil(half))
        k = np.arange(-kmax + 1, kmax + 1, dtype=np.float64)
        bank = (_kernel(np.arange(up) / up, k, scale, half, 8.6), kmax)
        _BANKS[(up, down)] = bank
    table, kmax = bank
    n_out = (len(x) * up + down - 1) // down
    xp = np.concatenate([np.zeros(kmax), x, np.zeros(kmax + down + 2)])
    win = np.lib.stride_tricks.sliding_window_view(xp, 2 * kmax)
    out = np.empty(n_out)
    inv = pow(down, -1, up) if up > 1 else 0
    for ph in range(up):
        m0 = (ph * inv) % up if up > 1 else 0
        if m0 >= n_out:
            continue
        cnt = (n_out - 1 - m0) // up + 1
        b0 = (m0 * down) // up
        rows = win[b0 + 1:b0 + 1 + (cnt - 1) * down + 1:down]
        out[m0::up] = rows @ table[ph]
    return out


def _melody(specs: Sequence[Spec], rate: int):
    from ..sing.melody import Melody, Note
    t0 = specs[0].onset
    notes = []
    for i, s in enumerate(specs):
        start = (s.onset - t0) / float(rate)
        end = (s.end - t0) / float(rate)
        if i + 1 < len(specs):
            end = min(end, (specs[i + 1].onset - t0) / float(rate))
        length = max(0.03, end - start)
        notes.append(Note(int(s.pitch), start, length, syllable=s.label or None,
                          phones=list(s.phones) if s.phones else None, word=s.word, word_index=int(s.word_index),
                          melisma=bool(s.melisma), velocity=int(max(1, min(127, s.velocity)))))
    return Melody(notes, tempo=60.0)


def render_take(singer: Any, specs: Sequence[Spec], params: Dict[str, Any], rate: int,
                source_hz: Optional[float] = None) -> Take:
    """Sing ``specs`` (in order, not overlapping) with ``singer`` (a :class:`voiceforge.sing.render.Singer`) and
    the singing ``params`` (:data:`voiceforge.sing.render.PARAMS` keys; transpose a number of semitones);
    returns the :class:`Take` at ``rate`` Hz, placed so each note's beat is at its spec's ``onset``."""
    from ..sing.render import render_result
    if not specs:
        return Take(np.zeros(0, np.float32), 0)
    p = dict(params)
    p['transpose'] = int(round(float(p.get('transpose') or 0)))
    p.setdefault('lead_in', LEAD_IN)
    p.setdefault('tail', TAIL)
    if source_hz:
        p['source_hz'] = float(source_hz)
    kind = getattr(singer, 'kind', '')
    if kind in ('truvoice', 'tts3000'):
        p.setdefault('fixed_gain', LH_GAIN)      # every take of a song at the same level
    elif kind == 'ms':
        p['volume'] = float(p.get('volume', 1.0)) * MS_GAIN
    t = time.perf_counter()
    r = render_result(singer, _melody(specs, rate), **p)
    x = r.pcm.astype(np.float32) / 32768.0
    if r.rate != rate:
        x = resample(x, r.rate, rate).astype(np.float32)
    tl = r.timeline
    from ..sing.curve import VIBRATO_FADE_OUT
    vib_c = float(p.get('vibrato_cents') or 0.0)
    vib_d = float(p.get('vibrato_delay') or 0.0)
    if not tl.notes:
        return Take(x, specs[0].onset, [], time.perf_counter() - t, list(tl.messages))
    n0 = tl.notes[0]
    start = int(specs[int(n0.get('index', 0))].onset) - int(round(float(n0['start']) * rate))
    first: Dict[int, float] = {}
    for ph in tl.phones:
        k = ph.get('note')
        if k is not None and float(ph['end']) > float(ph['start']):
            first[int(k)] = min(first.get(int(k), float('inf')), float(ph['start']))
    notes: List[TakeNote] = []
    for j, n in enumerate(tl.notes):
        i = int(n.get('index', j))
        if not 0 <= i < len(specs):
            continue
        s = specs[i]

        def at(sec: float) -> int:
            return start + int(round(float(sec) * rate))
        onset = at(n['start'])
        st0, st1 = at(n.get('steady_start', n['start'])), at(n.get('steady_end', n['end']))
        if s.trust is not None:
            st0 = max(st0, int(s.trust))
        f = first.get(j)
        vib = vib_c > 0 and (st1 - onset) / float(rate) > vib_d
        guard = int(((VIBRATO_FADE_OUT + 0.02) if vib else 0.03) * rate)
        notes.append(TakeNote(s.key, s.ident(), int(s.pitch), onset, at(f) if f is not None and f < n['start']
                              else onset, st0, max(st0, st1), at(n['end']), float(n.get('target_hz') or 0.0),
                              known=s.known, heard=s.heard, guard=guard))
    return Take(x, start, notes, time.perf_counter() - t, list(tl.messages))


def warm_words(singer: Any, words: Sequence[str], source_hz: Optional[float]) -> int:
    """Speak the lyrics' words once with a TruVoice / TTS3000 singer, so the renders that follow find them in
    memory (the first render of a word asks the engine, which takes most of a second). Returns how many words
    were new."""
    if getattr(singer, 'kind', '') not in ('truvoice', 'tts3000') or not words:
        return 0
    from ..sing.render import _WORD_AUDIO, _speak_words, _speakable, _word_key
    texts = list(dict.fromkeys(_speakable(w) for w in words if w))
    hz = float(source_hz or 150.0)
    new = [w for w in texts if _word_key(singer, w, hz, 0.8) not in _WORD_AUDIO]
    if new:
        _speak_words(singer, new, hz, 0.8, [])
    return len(new)
