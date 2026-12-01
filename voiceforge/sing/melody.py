"""Melodies as note data: the :class:`Melody` / :class:`Note` model, pitch helpers and a compact text
notation (ARCHITECTURE.md section 13).

A :class:`Melody` is a list of :class:`Note` objects measured in *beats* (one beat = one quarter
note), plus a tempo (beats per minute, optionally a tempo map), a key and a time signature. Notes
may carry a sung syllable (text label), its phones (PhoneFile names such as ``'T' 'W' 'IH1' 'NG'``)
and the word they belong to; :func:`voiceforge.sing.lyrics.assign_lyrics` fills those in.

Notation (:func:`parse_notation`), one token per note, separated by spaces; ``|`` bar lines are
ignored::

    T=100 K=C M=4/4  C4/4 C4 G4 G4 | A4 A4 G4/2 | R/4 E4/8. D4/16 C4/2~ C4/4

* pitch: a letter ``A``..``G``, any number of ``#`` (sharp) or ``b`` (flat), then the octave
  (scientific pitch: ``C4`` = middle C = MIDI 60, ``A4`` = 440 Hz). Without an octave the previous
  note's octave is used (4 at the start). ``R`` (or ``r``, ``-``) is a rest; ``m60`` is a MIDI
  number;
* length: ``/4`` quarter, ``/8`` eighth, ``/2`` half, ``/1`` whole, ``/16``, ``/32``, ``/64``;
  each trailing ``.`` adds half of the previous value (dotted); a trailing ``t`` makes it a
  triplet (2/3); ``*1.5`` gives the length in beats directly. Without a length the previous one is
  used (a quarter at the start);
* ``~`` at the end of a note ties it to the next note (same pitch; the lengths add up);
* ``:syl`` after a note sets its syllable label (e.g. ``C4/4:la``);
* directives: ``T=120`` (tempo, quarter notes per minute), ``K=G`` / ``K=F#m`` (key), ``M=3/4``
  (time signature); also spelled ``tempo=``, ``key=``, ``time=``.

Everything here is pure Python (no numpy needed) and JSON-able (:meth:`Melody.to_dict`).
"""
from __future__ import annotations

import copy
import json
import logging
import math
import re
from dataclasses import asdict, dataclass, field
from typing import Dict, Iterator, List, Optional, Tuple

from ..errors import FormatError

log = logging.getLogger('voiceforge.sing.melody')

__all__ = ['Note', 'Melody', 'midi_to_hz', 'hz_to_midi', 'note_name', 'parse_pitch', 'cents',
           'parse_notation', 'parse_key', 'key_name', 'key_signature', 'scale_pitches', 'SCALES',
           'A4_HZ', 'NOTATION_HELP']

#: concert pitch used by :func:`midi_to_hz` (MIDI 69 = A4)
A4_HZ = 440.0
#: one-line help for the notation box in the GUI
NOTATION_HELP = ('Notes like C4/4 D4/8 E4/8. F#4/2, R/4 = rest, ~ = tie, :la = syllable, | = bar line (ignored), '
                 'T=120 tempo, K=G key, M=3/4 time signature.')

_LETTER = {'C': 0, 'D': 2, 'E': 4, 'F': 5, 'G': 7, 'A': 9, 'B': 11}
_SHARP_NAMES = ('C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B')
_FLAT_NAMES = ('C', 'Db', 'D', 'Eb', 'E', 'F', 'Gb', 'G', 'Ab', 'A', 'Bb', 'B')
#: scale interval patterns (semitones above the tonic)
SCALES: Dict[str, Tuple[int, ...]] = {
    'major': (0, 2, 4, 5, 7, 9, 11),
    'minor': (0, 2, 3, 5, 7, 8, 10),
    'harmonic_minor': (0, 2, 3, 5, 7, 8, 11),
    'dorian': (0, 2, 3, 5, 7, 9, 10),
    'pentatonic': (0, 2, 4, 7, 9),
    'minor_pentatonic': (0, 3, 5, 7, 10),
    'blues': (0, 3, 5, 6, 7, 10),
    'chromatic': tuple(range(12)),
}
# key signature (number of sharps > 0 / flats < 0) of each major key's tonic pitch class
_MAJOR_SF = {0: 0, 7: 1, 2: 2, 9: 3, 4: 4, 11: 5, 6: 6, 1: -5, 8: -4, 3: -3, 10: -2, 5: -1}
_EPS = 1e-9


# =============================================================================================
# pitch helpers
# =============================================================================================
def midi_to_hz(pitch: float, a4: float = A4_HZ) -> float:
    """Frequency in Hz of a MIDI note number (69 = A4 = ``a4`` Hz, equal temperament)."""
    return float(a4) * 2.0 ** ((float(pitch) - 69.0) / 12.0)


def hz_to_midi(hz: float, a4: float = A4_HZ) -> float:
    """Fractional MIDI note number of a frequency (inverse of :func:`midi_to_hz`)."""
    if not hz > 0:
        raise ValueError('frequency must be positive, got %r' % (hz,))
    return 69.0 + 12.0 * math.log2(float(hz) / float(a4))


def cents(hz: float, ref_hz: float) -> float:
    """Interval from ``ref_hz`` to ``hz`` in cents (100 cents = one semitone)."""
    if not (hz > 0 and ref_hz > 0):
        raise ValueError('frequencies must be positive')
    return 1200.0 * math.log2(float(hz) / float(ref_hz))


def note_name(pitch: int, flats: bool = False) -> str:
    """Scientific pitch name of a MIDI number: 60 -> 'C4', 61 -> 'C#4' (or 'Db4' with ``flats``)."""
    p = int(pitch)
    names = _FLAT_NAMES if flats else _SHARP_NAMES
    return '%s%d' % (names[p % 12], p // 12 - 1)


_PITCH_RE = re.compile(r'^([A-Ga-g])([#b]*)(-?\d+)?$')


def parse_pitch(text: str, default_octave: int = 4) -> int:
    """MIDI number of a pitch name ('C4', 'F#3', 'Bb5', 'Cb4', 'c#'), or of 'm60' / '60'.

    Raises :class:`voiceforge.errors.FormatError` for anything else or a result outside 0..127."""
    s = str(text).strip()
    if re.fullmatch(r'm?\d{1,3}', s):
        p = int(s.lstrip('m'))
    else:
        m = _PITCH_RE.match(s)
        if not m:
            raise FormatError('not a pitch: %r (use e.g. C4, F#3, Bb5 or m60)' % text)
        letter, acc, octv = m.groups()
        octave = int(octv) if octv is not None else int(default_octave)
        p = (octave + 1) * 12 + _LETTER[letter.upper()] + acc.count('#') - acc.count('b')
    if not 0 <= p <= 127:
        raise FormatError('pitch %r is outside the MIDI range 0..127' % text)
    return p


# =============================================================================================
# keys and scales
# =============================================================================================
def parse_key(key: str) -> Tuple[int, str]:
    """(tonic pitch class 0..11, 'major' | 'minor' | other scale name) of a key name such as
    'C', 'G', 'F#m', 'Bbm', 'D minor', 'A dorian', 'Eb major'."""
    s = str(key or 'C').strip()
    m = re.match(r'^([A-Ga-g])([#b]?)\s*(.*)$', s)
    if not m:
        raise FormatError('not a key: %r (use e.g. C, G, F#m, Bb minor)' % key)
    letter, acc, rest = m.groups()
    pc = (_LETTER[letter.upper()] + (1 if acc == '#' else -1 if acc == 'b' else 0)) % 12
    rest = rest.strip().lower().replace(' ', '_')
    if rest in ('', 'maj', 'major', 'ionian'):
        mode = 'major'
    elif rest in ('m', 'min', 'minor', 'aeolian'):
        mode = 'minor'
    elif rest in SCALES:
        mode = rest
    else:
        raise FormatError('unknown key mode %r in %r (major, minor or one of %s)' % (rest, key, ', '.join(SCALES)))
    return pc, mode


_MAJOR_NAMES = ('C', 'Db', 'D', 'Eb', 'E', 'F', 'F#', 'G', 'Ab', 'A', 'Bb', 'B')
_MINOR_NAMES = ('C', 'C#', 'D', 'Eb', 'E', 'F', 'F#', 'G', 'G#', 'A', 'Bb', 'B')


def key_name(tonic: int, mode: str = 'major') -> str:
    """'C', 'F#m', 'Bb', 'Ebm' ... for a tonic pitch class and mode (the usual spelling of each
    key: Db rather than C#, F# rather than Gb, Ebm rather than D#m)."""
    tonic %= 12
    if mode == 'minor':
        return _MINOR_NAMES[tonic] + 'm'
    return _MAJOR_NAMES[tonic] + ('' if mode == 'major' else ' ' + mode)


def key_signature(key: str) -> Tuple[int, int]:
    """(sharps > 0 / flats < 0, 0 = major / 1 = minor) as in a MIDI key-signature event (FF 59).
    The tonic's spelling decides between enharmonic keys ('Gb' -6, 'F#' +6, 'C#' +7). Modes other
    than major/minor use their relative major's signature and report major."""
    pc, mode = parse_key(key)
    if mode == 'minor':
        sf, mi = _MAJOR_SF[(pc + 3) % 12], 1
    elif mode == 'dorian':
        sf, mi = _MAJOR_SF[(pc - 2) % 12], 0
    else:
        sf, mi = _MAJOR_SF.get(pc, 0), 0
    acc = str(key).strip()[1:2]
    if acc == 'b' and sf > 0:
        sf -= 12
    elif acc == '#' and sf < 0:
        sf += 12
    return sf, mi


def scale_pitches(key: str = 'C', scale: Optional[str] = None, lo: int = 0, hi: int = 127) -> List[int]:
    """All MIDI pitches lo..hi in a key's scale (``scale`` overrides the key's own mode)."""
    pc, mode = parse_key(key)
    pattern = SCALES[scale or mode] if (scale or mode) in SCALES else SCALES['major']
    pcs = {(pc + i) % 12 for i in pattern}
    return [p for p in range(int(lo), int(hi) + 1) if p % 12 in pcs]


# =============================================================================================
# notes and melodies
# =============================================================================================
@dataclass
class Note:
    """One note of a melody.

    * ``pitch``: MIDI note number (60 = C4), or None for a rest;
    * ``start`` / ``length``: in beats (quarter notes) from the start of the melody;
    * ``syllable``: text label of the sung syllable (display only);
    * ``phones``: the syllable's phones in the Microsoft PhoneFile set (``['T', 'W', 'IH1', 'NG']``),
      None = sing on the renderer's default vowel;
    * ``word`` / ``word_index``: the word this syllable belongs to (``word`` set on its first
      syllable; ``word_index`` -1 = none);
    * ``melisma``: True when this note continues the previous note's syllable (vowel held, pitch
      moves; no new consonants);
    * ``velocity``: 1..127 loudness (MIDI velocity; 100 = normal)."""
    pitch: Optional[int]
    start: float
    length: float
    syllable: Optional[str] = None
    phones: Optional[List[str]] = None
    word: Optional[str] = None
    word_index: int = -1
    melisma: bool = False
    velocity: int = 100

    @property
    def end(self) -> float:
        """End in beats (start + length)."""
        return self.start + self.length

    @property
    def is_rest(self) -> bool:
        return self.pitch is None

    @property
    def hz(self) -> Optional[float]:
        """Frequency at A4 = 440 Hz (None for a rest)."""
        return None if self.pitch is None else midi_to_hz(self.pitch)

    @property
    def name(self) -> str:
        """'C4', 'F#3' or 'R' (rest)."""
        return 'R' if self.pitch is None else note_name(self.pitch)

    def to_dict(self) -> dict:
        d = asdict(self)
        return {k: v for k, v in d.items() if v not in (None, False) or k in ('pitch', 'start', 'length')}

    @classmethod
    def from_dict(cls, d: dict) -> 'Note':
        p = d.get('pitch')
        return cls(pitch=None if p is None else int(p), start=float(d['start']), length=float(d['length']),
                   syllable=d.get('syllable'), phones=list(d['phones']) if d.get('phones') is not None else None,
                   word=d.get('word'), word_index=int(d.get('word_index', -1)), melisma=bool(d.get('melisma', False)),
                   velocity=int(d.get('velocity', 100)))


@dataclass
class Melody:
    """A melody: ``notes`` (:class:`Note`, beats), ``tempo`` (quarter notes per minute at beat 0),
    ``key`` ('C', 'F#m', ...), ``time_signature`` (numerator, denominator), ``title`` and an
    optional ``tempo_map``: ``[(beat, bpm), ...]`` tempo changes (the first entry, when present,
    must be at beat 0 and overrides ``tempo``). ``source`` is free text (where the data came from)."""
    notes: List[Note] = field(default_factory=list)
    tempo: float = 120.0
    key: str = 'C'
    time_signature: Tuple[int, int] = (4, 4)
    title: str = ''
    tempo_map: List[Tuple[float, float]] = field(default_factory=list)
    source: str = ''

    # ------------------------------------------------------------------ basics
    def __len__(self) -> int:
        return len(self.notes)

    def __iter__(self) -> Iterator[Note]:
        return iter(self.notes)

    def copy(self) -> 'Melody':
        """A deep copy."""
        return copy.deepcopy(self)

    @property
    def sung_notes(self) -> List[Note]:
        """The notes that are not rests."""
        return [n for n in self.notes if n.pitch is not None]

    def pitch_range(self) -> Tuple[Optional[int], Optional[int]]:
        """(lowest, highest) MIDI pitch, (None, None) without notes."""
        ps = [n.pitch for n in self.notes if n.pitch is not None]
        return (min(ps), max(ps)) if ps else (None, None)

    @property
    def duration_beats(self) -> float:
        """End of the last note, in beats."""
        return max((n.end for n in self.notes), default=0.0)

    @property
    def duration_seconds(self) -> float:
        return self.beat_to_seconds(self.duration_beats)

    def is_monophonic(self) -> bool:
        """True when no two sounding notes overlap."""
        ns = sorted(self.sung_notes, key=lambda n: (n.start, n.pitch))
        return all(b.start >= a.end - _EPS for a, b in zip(ns, ns[1:]))

    # ------------------------------------------------------------------ time
    def _tempo_segments(self) -> List[Tuple[float, float]]:
        tm = sorted((float(b), float(t)) for b, t in (self.tempo_map or []))
        if not tm or tm[0][0] > _EPS:
            tm.insert(0, (0.0, float(self.tempo)))
        for _, bpm in tm:
            if not bpm > 0:
                raise FormatError('tempo must be positive, got %r' % bpm)
        return tm

    def beat_to_seconds(self, beat: float) -> float:
        """Seconds from the melody's start to ``beat``, following the tempo map."""
        tm = self._tempo_segments()
        t = 0.0
        for i, (b0, bpm) in enumerate(tm):
            b1 = tm[i + 1][0] if i + 1 < len(tm) else math.inf
            if beat <= b1:
                return t + (beat - b0) * 60.0 / bpm
            t += (b1 - b0) * 60.0 / bpm
        return t

    def seconds_to_beat(self, seconds: float) -> float:
        """Inverse of :meth:`beat_to_seconds`."""
        tm = self._tempo_segments()
        t = 0.0
        for i, (b0, bpm) in enumerate(tm):
            b1 = tm[i + 1][0] if i + 1 < len(tm) else math.inf
            dt = (b1 - b0) * 60.0 / bpm
            if seconds <= t + dt:
                return b0 + (seconds - t) * bpm / 60.0
            t += dt
        return tm[-1][0]

    def note_times(self) -> List[Tuple[float, float, Note]]:
        """(start seconds, end seconds, note) for every note, in start order."""
        return [(self.beat_to_seconds(n.start), self.beat_to_seconds(n.end), n)
                for n in sorted(self.notes, key=lambda n: n.start)]

    # ------------------------------------------------------------------ transformations
    def transposed(self, semitones: int) -> 'Melody':
        """A copy shifted by ``semitones`` (the key name follows). Raises FormatError when a note
        would leave 0..127."""
        m = self.copy()
        st = int(semitones)
        for n in m.notes:
            if n.pitch is not None:
                p = n.pitch + st
                if not 0 <= p <= 127:
                    raise FormatError('transposing %s by %d leaves the MIDI range' % (n.name, st))
                n.pitch = p
        try:
            pc, mode = parse_key(self.key)
            m.key = key_name(pc + st, mode)
        except FormatError:
            pass
        return m

    def with_tempo(self, bpm: float) -> 'Melody':
        """A copy at ``bpm`` (a tempo map is scaled by the same factor)."""
        if not bpm > 0:
            raise ValueError('tempo must be positive')
        m = self.copy()
        f = float(bpm) / float(self._tempo_segments()[0][1])
        m.tempo = float(bpm)
        m.tempo_map = [(b, t * f) for b, t in self.tempo_map]
        return m

    def stretched(self, factor: float) -> 'Melody':
        """A copy with every start and length multiplied by ``factor`` (beats)."""
        if not factor > 0:
            raise ValueError('factor must be positive')
        m = self.copy()
        for n in m.notes:
            n.start *= factor
            n.length *= factor
        m.tempo_map = [(b * factor, t) for b, t in m.tempo_map]
        return m

    def monophonic(self, policy: str = 'top') -> 'Melody':
        """A copy with one note at a time: of notes starting together keep the highest
        (``policy='top'``) or lowest ('bottom'); a note still sounding when the next one starts is
        cut there. Rests are dropped (gaps stay gaps)."""
        if policy not in ('top', 'bottom'):
            raise ValueError("policy must be 'top' or 'bottom'")
        groups: Dict[float, List[Note]] = {}
        for n in self.sung_notes:
            groups.setdefault(round(n.start, 6), []).append(n)
        chosen = []
        for st in sorted(groups):
            g = groups[st]
            pick = max(g, key=lambda n: n.pitch) if policy == 'top' else min(g, key=lambda n: n.pitch)
            chosen.append(copy.deepcopy(pick))
        for a, b in zip(chosen, chosen[1:]):
            if a.end > b.start + _EPS:
                a.length = max(b.start - a.start, _EPS)
        m = self.copy()
        m.notes = chosen
        return m

    def repeated(self, times: int, gap_beats: float = 0.0) -> 'Melody':
        """The melody played ``times`` times in a row (lyrics/phones are kept on every copy)."""
        if times < 1:
            raise ValueError('times must be >= 1')
        m = self.copy()
        span = self.duration_beats + float(gap_beats)
        out: List[Note] = []
        for k in range(int(times)):
            for n in self.notes:
                c = copy.deepcopy(n)
                c.start += k * span
                out.append(c)
        m.notes = out
        if self.tempo_map:
            m.tempo_map = [(b + k * span, t) for k in range(int(times)) for b, t in self.tempo_map]
        return m

    def plain(self) -> 'Melody':
        """A copy without syllables, phones and word links (note data only)."""
        m = self.copy()
        for n in m.notes:
            n.syllable, n.phones, n.word, n.word_index, n.melisma = None, None, None, -1, False
        return m

    def validate(self) -> List[str]:
        """Problems with the data (empty list = fine)."""
        out = []
        try:
            self._tempo_segments()
        except FormatError as e:
            out.append(str(e))
        for i, n in enumerate(self.notes):
            if n.pitch is not None and not 0 <= n.pitch <= 127:
                out.append('note %d: pitch %r outside 0..127' % (i, n.pitch))
            if not (n.length > 0 and math.isfinite(n.length)):
                out.append('note %d: length must be positive, got %r' % (i, n.length))
            if not (n.start >= 0 and math.isfinite(n.start)):
                out.append('note %d: start must be >= 0, got %r' % (i, n.start))
            if not 1 <= int(n.velocity) <= 127:
                out.append('note %d: velocity %r outside 1..127' % (i, n.velocity))
        try:
            parse_key(self.key)
        except FormatError as e:
            out.append(str(e))
        return out

    # ------------------------------------------------------------------ serialisation
    def to_dict(self) -> dict:
        return {'format': 'voiceforge.melody/1', 'title': self.title, 'tempo': self.tempo, 'key': self.key,
                'time_signature': list(self.time_signature), 'tempo_map': [list(x) for x in self.tempo_map],
                'source': self.source, 'notes': [n.to_dict() for n in self.notes]}

    @classmethod
    def from_dict(cls, d: dict) -> 'Melody':
        if d.get('format', 'voiceforge.melody/1') != 'voiceforge.melody/1':
            raise FormatError('unknown melody format %r' % d.get('format'))
        ts = d.get('time_signature') or (4, 4)
        return cls(notes=[Note.from_dict(n) for n in d.get('notes', [])], tempo=float(d.get('tempo', 120.0)),
                   key=str(d.get('key') or 'C'), time_signature=(int(ts[0]), int(ts[1])),
                   title=str(d.get('title') or ''), tempo_map=[(float(b), float(t)) for b, t in d.get('tempo_map') or []],
                   source=str(d.get('source') or ''))

    def to_json(self, indent: Optional[int] = 1) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)

    @classmethod
    def from_json(cls, s: str) -> 'Melody':
        try:
            return cls.from_dict(json.loads(s))
        except (ValueError, KeyError, TypeError) as e:
            raise FormatError('not a melody JSON document: %s' % e) from e

    def to_notation(self, directives: bool = True) -> str:
        """The melody in :func:`parse_notation` syntax (gaps become rests; syllables kept)."""
        parts: List[str] = []
        if directives:
            parts += ['T=%g' % self.tempo, 'K=%s' % self.key.replace(' ', ''), 'M=%d/%d' % tuple(self.time_signature)]
        t = 0.0
        for n in sorted(self.notes, key=lambda n: n.start):
            if n.start > t + 1e-6:
                parts.append('R' + _length_token(n.start - t))
            tok = n.name + _length_token(n.length)
            if n.syllable:
                tok += ':' + re.sub(r'\s+', '_', n.syllable)
            parts.append(tok)
            t = max(t, n.end)
        return ' '.join(parts)

    def __str__(self) -> str:
        lo, hi = self.pitch_range()
        rng = '%s..%s' % (note_name(lo), note_name(hi)) if lo is not None else 'empty'
        return '%s (%d notes, %s, %g bpm, %.1f s)' % (self.title or 'melody', len(self.notes), rng, self.tempo,
                                                     self.duration_seconds)


def _length_token(beats: float) -> str:
    """'/4', '/8.', '/8t' or '*1.25' for a length in beats."""
    for den in (1, 2, 4, 8, 16, 32, 64):
        base = 4.0 / den
        for dots, mult in ((0, 1.0), (1, 1.5), (2, 1.75)):
            if abs(beats - base * mult) < 1e-6:
                return '/%d%s' % (den, '.' * dots)
        if abs(beats - base * 2.0 / 3.0) < 1e-6:
            return '/%dt' % den
    return '*%s' % ('%.6g' % beats)


# =============================================================================================
# notation parser
# =============================================================================================
_TOKEN_RE = re.compile(r'''^(?P<pitch>[A-Ga-g][#b]*-?\d*|[Rr-]|m\d{1,3})
                           (?:(?P<slash>/(?P<den>\d+)(?P<dots>\.*)(?P<trip>t?))|(?:\*(?P<beats>\d+(?:\.\d*)?|\.\d+)))?
                           (?P<tie>~?)
                           (?::(?P<syl>.*))?$''', re.X)


def parse_notation(text: str, tempo: Optional[float] = None, key: Optional[str] = None,
                   title: str = '') -> Melody:
    """Parse the text notation described in the module docstring into a :class:`Melody`.

    ``tempo`` / ``key`` override any ``T=`` / ``K=`` directive. Raises
    :class:`voiceforge.errors.FormatError` naming the bad token."""
    notes: List[Note] = []
    t = 0.0
    length = 1.0
    octave = 4
    mel_tempo, mel_key, ts = 120.0, 'C', (4, 4)
    tie_pending = False
    for raw in re.split(r'\s+', str(text).strip()):
        tok = raw.strip().strip('|')
        if not tok or tok in ('|', '||'):
            continue
        dm = re.match(r'^(T|tempo|K|key|M|time)\s*[=:]\s*(.+)$', tok, re.I)
        if dm:
            name, val = dm.group(1).lower(), dm.group(2)
            if name in ('t', 'tempo'):
                try:
                    mel_tempo = float(val)
                except ValueError:
                    raise FormatError('bad tempo %r' % tok) from None
                if not mel_tempo > 0:
                    raise FormatError('tempo must be positive: %r' % tok)
            elif name in ('k', 'key'):
                parse_key(val)
                mel_key = val
            else:
                mm = re.fullmatch(r'(\d+)/(\d+)', val)
                if not mm:
                    raise FormatError('bad time signature %r (use e.g. M=3/4)' % tok)
                ts = (int(mm.group(1)), int(mm.group(2)))
            continue
        m = _TOKEN_RE.match(tok)
        if not m:
            raise FormatError('cannot read note %r (expected e.g. C4/4, F#3/8., R/2, Bb4*1.5)' % raw)
        if m.group('slash'):
            den = int(m.group('den'))
            if den <= 0 or den & (den - 1) or den > 128:
                raise FormatError('note value /%d in %r is not 1, 2, 4, 8, 16, 32, 64 or 128' % (den, raw))
            base = 4.0 / den
            length = base
            add = base
            for _ in m.group('dots'):
                add /= 2.0
                length += add
            if m.group('trip'):
                length *= 2.0 / 3.0
        elif m.group('beats'):
            length = float(m.group('beats'))
            if not length > 0:
                raise FormatError('length must be positive in %r' % raw)
        ptxt = m.group('pitch')
        syl = m.group('syl')
        syl = syl.replace('_', ' ') if syl else None
        if ptxt in ('R', 'r', '-'):
            pitch = None
        else:
            pm = _PITCH_RE.match(ptxt)
            if pm and pm.group(3) is not None:
                octave = int(pm.group(3))
            pitch = parse_pitch(ptxt, octave)
        if tie_pending and notes and pitch is not None and notes[-1].pitch == pitch \
                and abs(notes[-1].end - t) < 1e-9:
            notes[-1].length += length
        else:
            if tie_pending:
                log.debug('tie before %r ignored (different pitch)', raw)
            if pitch is not None:
                notes.append(Note(pitch, t, length, syllable=syl))
        tie_pending = bool(m.group('tie')) and pitch is not None
        t += length
    return Melody(notes=notes, tempo=float(tempo) if tempo else mel_tempo, key=key or mel_key,
                  time_signature=ts, title=title)
