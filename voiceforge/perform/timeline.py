"""The speech editor's timeline: exact engine segments of a text, editable, rendered exactly.

ARCHITECTURE.md section 14 / ROADMAP.md B4.

:meth:`Timeline.from_text` runs the ORIGINAL Microsoft engine once (``sapi4render
--dump-segments --events``, :mod:`voiceforge.engines.sapi4`) and keeps every synthesis segment the
front end handed to the back end: phone name, Inventory unit, duration, up to five F0 / amplitude
points (``synth.Segment``, docs/formats/ms-dsp.md 2.3), plus the words (``WordPosition`` events)
and the CFG selections. Rendering those segments with the bit-exact back end
(:class:`voiceforge.ms.synth.Synthesizer`) reproduces the engine's PCM sample for sample, so an
unedited timeline sounds exactly like the engine, and every edit changes only what it says:

* :meth:`Timeline.set_word_pitch` - one word higher or lower (factor or target Hz);
* :meth:`Timeline.set_pitch_curve` - draw an F0 curve (Hz, factor or semitones) over a time range;
* :meth:`Timeline.stretch` - lengthen / shorten words or phones;
* :meth:`Timeline.insert_pause` - silence before or after a word;
* :meth:`Timeline.set_emphasis` - the engine's own ``\\Emp\\`` contour (measured by rendering the
  text with the tag), or a model of it when the engine is not available;
* :meth:`Timeline.set_volume`, :meth:`Timeline.set_phone` (low level), :meth:`Timeline.reset`,
  :meth:`Timeline.undo` / :meth:`Timeline.redo`.

Limits the back end imposes (ms-dsp.md 6.2): a voiced frame is used at most 3 times and an unvoiced
one twice, so a phone stretched beyond about 3x its stored unit (the exact limit depends on the
F0) comes out shorter. With ``long_phones='loop'`` (default) :meth:`render` keeps the requested
length: at :attr:`Timeline.smoothness` above 0 (default :data:`SMOOTHNESS_DEFAULT`) the phone is
played once as a smooth walk over the steadiest frames of its unit (:mod:`voiceforge.ms.smoothloop`,
ROADMAP E.8); at 0 it is played as several copies of the unit in a row, the way of 1.2.0 and
earlier. Only that limit triggers either (:func:`frame_limit_loss` above 3 % of the phone); a phone
that merely ends one pitch period early, as voiced phones do, is played once. Each segment has at most 5 F0 points;
:meth:`set_pitch_curve` resamples segments to up to 5 points. F0 values are whole Hz (signed
16-bit in the engine record).

:meth:`to_tagged_text` (see :mod:`voiceforge.perform.tags`) writes the closest SAPI 4 tagged text
for live use (MS Agent apps), and :meth:`measure_tagged` measures how close the engine's
rendering of it comes. :meth:`to_events` gives phone / word timings in samples for LWV export.

Without the engine (non-Windows, CI) :meth:`from_text` falls back to the package's own front end
(``engine='python'``: :mod:`voiceforge.ms.frontend` + :mod:`voiceforge.ms.prosody`), which is
close to but not exactly the engine's timing and intonation. That front end reads pronunciation
data that is built on first run from the user's own engine (:mod:`voiceforge.firstrun`); until
then the offline path raises :class:`voiceforge.errors.FormatError` with
:data:`voiceforge.firstrun.MISSING_HINT` (the engine path does not need the data).
"""
from __future__ import annotations

import bisect
import copy
import json
import logging
import math
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

import numpy as np

from ..errors import EngineError, FormatError, ValidationError, VoiceForgeError
from ..ms import smoothloop
from ..ms.smoothloop import SMOOTHNESS_DEFAULT
from ..ms.synth import Segment, Synthesizer, f32 as _sf32, ftol as _ftol, pitch_marks, to_pcm16

log = logging.getLogger('voiceforge.perform.timeline')

__all__ = ['Timeline', 'Phone', 'WordInfo', 'render', 'PARAMS', 'FORMAT', 'MAX_POINTS',
           'VOICED_STRETCH', 'UNVOICED_STRETCH', 'LOOP_TOLERANCE', 'frame_limit_loss', 'FrontEndDataMissing',
           'offline_phones', 'SMOOTHNESS_DEFAULT']

FORMAT = 'voiceforge.timeline/1'
MAX_POINTS = 5               # F0 / amplitude points per segment (int n @0x18, arrays of 5)
VOICED_STRETCH = 3           # a voiced source frame is used at most 3 times (0x636710da)
UNVOICED_STRETCH = 2         # an unvoiced one twice (forward, then time-reversed)
EMPHASIS_SEMITONES = 3.0     # model of \Emp\: the engine raised "are" by 3.1 st (96 -> 115 Hz, Sam)
DEACCENT_SEMITONES = 1.5     # ... and lowered the rest of the utterance by about 1-2 st
UNDO_DEPTH = 50
LOOP_TOLERANCE = 0.03        # replay a unit only when the frame-use limit costs more than 3 % of the phone
_TAG_RE = re.compile(r'\\[A-Za-z]+(?:=[^\\]*)?\\')

#: Edit parameters for the GUI / CLI (one-line help each).
PARAMS: Dict[str, Dict[str, Any]] = {
    'word_pitch': dict(label='Word pitch', min=0.5, max=2.0, default=1.0, unit='x', extreme_min=0.25, extreme_max=4.0,
                       help='Multiply the pitch of the selected word (1.0 = unchanged, 1.25 = about 4 semitones up).'),
    'word_hz': dict(label='Word pitch (Hz)', min=40, max=500, default=None, unit='Hz',
                    help='Set the average pitch of the selected word to this frequency.'),
    'stretch': dict(label='Stretch', min=0.25, max=4.0, default=1.0, unit='x', extreme_min=0.1, extreme_max=10.0,
                    help='Lengthen (>1) or shorten (<1) the selected word or phones.'),
    'pause': dict(label='Pause', min=0.0, max=3.0, default=0.3, unit='s', extreme_max=30.0,
                  help='Length of the silence to insert before or after the selected word.'),
    'emphasis': dict(label='Emphasis', min=0.0, max=2.0, default=1.0, unit='', extreme_max=4.0,
                     help='Stress the selected word the way the engine\'s \\Emp\\ tag does (0 removes it).'),
    'volume': dict(label='Volume', min=0.0, max=2.0, default=1.0, unit='x', extreme_max=8.0,
                   help='Multiply the loudness of the selected word or phones (1.0 = unchanged).'),
    'curve_mode': dict(label='Curve values', default='hz', choices=['hz', 'factor', 'semitones'],
                       help='How drawn pitch-curve values are read: absolute Hz, a factor, or semitones up/down.'),
    'long_phones': dict(label='Very long phones', default='loop', choices=['loop', 'clip'],
                        help='Phones stretched beyond what one unit can hold (about 3x): replay the unit (loop) or let them come out shorter (clip).'),
    'smoothness': dict(label='Smoothness', min=0, max=100, default=SMOOTHNESS_DEFAULT, unit='',
                       help='How a very long phone is held when it loops: 0 = whole copies of its unit (the old '
                            'loop), higher = once, walking over the steadiest part of the unit with the joins '
                            'blended (low keeps more of the sound\'s own movement, high holds a shorter, steadier '
                            'part).'),
}


class FrontEndDataMissing(FormatError):
    """The offline front end's pronunciation data has not been built yet (:mod:`voiceforge.firstrun`).

    A :class:`~voiceforge.errors.FormatError`, so existing handlers still catch it; the message is
    :data:`voiceforge.firstrun.MISSING_HINT` (what to run), not the path of the missing file."""


def offline_phones(text: str) -> list:
    """:func:`voiceforge.ms.frontend.text_to_phones` of ``text``. Raises :class:`FrontEndDataMissing`
    when the first-run data is missing; other front-end errors pass through unchanged."""
    from ..ms import frontend
    try:
        return frontend.text_to_phones(text)
    except FormatError as e:
        from .. import firstrun
        if not firstrun.needed():
            raise
        raise FrontEndDataMissing(firstrun.MISSING_HINT) from e


# =============================================================================================
# data model
# =============================================================================================
@dataclass
class Phone:
    """One synthesis segment of the timeline (the engine's 0x50-byte record ``S`` plus links).

    ``dur`` seconds; ``t`` point positions as fractions of ``dur``; ``f0`` whole Hz; ``amp`` linear.
    ``word``: index into :attr:`Timeline.words` (-1 for pauses); ``origin``: index of the engine
    segment it came from (-1 = inserted by an edit); ``utt``: engine utterance number."""
    name: str
    unit: int
    dur: float
    t: List[float] = field(default_factory=list)
    f0: List[int] = field(default_factory=list)
    amp: List[float] = field(default_factory=list)
    word: int = -1
    origin: int = -1
    utt: int = -1

    @property
    def is_pause(self) -> bool:
        return self.unit == 0

    def segment(self) -> Segment:
        return Segment(int(self.unit), float(self.dur), [float(x) for x in self.t], [int(x) for x in self.f0],
                       [float(x) for x in self.amp], self.name)

    def to_dict(self) -> dict:
        return {'name': self.name, 'unit': int(self.unit), 'dur': float(self.dur), 't': [float(x) for x in self.t],
                'f0': [int(x) for x in self.f0], 'amp': [float(x) for x in self.amp], 'word': int(self.word),
                'origin': int(self.origin), 'utt': int(self.utt)}

    @classmethod
    def from_dict(cls, d: dict) -> 'Phone':
        return cls(str(d.get('name', '')), int(d['unit']), float(d['dur']), [float(x) for x in d.get('t', [])],
                   [int(x) for x in d.get('f0', [])], [float(x) for x in d.get('amp', [])], int(d.get('word', -1)),
                   int(d.get('origin', -1)), int(d.get('utt', -1)))

    def f0_at(self, frac: float) -> Optional[float]:
        """F0 (Hz) at a fraction of the phone, by the engine's linear contour interpolation."""
        if not self.t:
            return None
        return float(np.interp(frac, self.t, self.f0))

    def amp_at(self, frac: float) -> Optional[float]:
        if not self.t:
            return None
        return float(np.interp(frac, self.t, self.amp))


@dataclass
class WordInfo:
    """A word of the text: ``text`` as written, ``char_offset`` in :attr:`Timeline.text` (-1 =
    unknown), ``utt`` the engine utterance it is in."""
    index: int
    text: str
    char_offset: int = -1
    utt: int = -1

    def to_dict(self) -> dict:
        return {'index': self.index, 'text': self.text, 'char_offset': self.char_offset, 'utt': self.utt}

    @classmethod
    def from_dict(cls, d: dict) -> 'WordInfo':
        return cls(int(d['index']), str(d.get('text', '')), int(d.get('char_offset', -1)), int(d.get('utt', -1)))


def _f32(x: float) -> float:
    return float(np.float32(x))


def _i16(x: float) -> int:
    return int(max(1, min(32767, int(round(x)))))


# =============================================================================================
# voices
# =============================================================================================
def _resolve_voice(voice: Any) -> Tuple[Any, Optional[str], dict]:
    """(MSVoice, .vce path or None, JSON reference) for an MSVoice, stock name or .vce path."""
    from ..ms.pipeline import resolve_voice
    v, path = resolve_voice(voice)
    if isinstance(voice, str) and not os.path.isfile(voice):
        ref = {'kind': 'stock', 'name': voice.lower()}
    elif path is not None:
        ref = {'kind': 'file', 'path': os.path.abspath(path)}
    else:
        src = getattr(v, 'source_path', None)
        ref = {'kind': 'memory', 'name': v.name, 'guid': v.guid}
        if src:
            ref['source_path'] = src
    return v, path, ref


def _voice_from_ref(ref: dict) -> Any:
    from ..ms.pipeline import resolve_voice
    kind = (ref or {}).get('kind')
    if kind == 'stock':
        return resolve_voice(ref['name'])[0]
    if kind == 'file' and os.path.isfile(ref.get('path', '')):
        return resolve_voice(ref['path'])[0]
    raise VoiceForgeError('this timeline was made with an in-memory voice (%s); pass voice= to load it'
                          % (ref or {}).get('name', '?'))


def _engine_ok() -> bool:
    try:
        from ..engines import sapi4
        return os.name == 'nt' and sapi4.available()
    except Exception as e:                       # pragma: no cover - odd setups
        log.debug('engine unavailable: %s', e)
        return False


def _variant_text(v: Any, variant: Any) -> Tuple[Optional[str], str]:
    """(engine mode name for sapi4render, text prefix) of a CFG variant. A hidden variant (NULL
    mode GUID) is not a mode of its own and is reached through its ``\\Chr`` tag instead."""
    if variant is None:
        return None, ''
    if isinstance(variant, dict):
        d = variant
    else:
        try:
            d = v.variant(str(variant))
        except KeyError:
            return str(variant), ''
    g = (d.get('new_mode_guid') or '').strip('{}').lower()
    if (not g or set(g) <= set('0-')) and d.get('chr_tag'):
        return None, d['chr_tag'] + ' '
    return d.get('mode_name'), ''


def engine_render(voice: Any, text: str, variant: Any = None, pitch: Any = None, speed: Any = None,
                  path: Optional[str] = None):
    """The original engine's render of ``text`` with segment dump and events
    (:class:`voiceforge.engines.sapi4.RenderResult`). ``path``: the voice's .vce when unchanged."""
    from ..engines import sapi4
    kw: Dict[str, Any] = dict(dump_segments=True, events=True)
    if pitch is not None:
        kw['pitch'] = pitch
    if speed is not None:
        kw['speed'] = speed
    mode, prefix = _variant_text(voice, variant)
    if path is not None:
        return sapi4.render(prefix + text, voice=mode, voice_file=path, **kw)
    return sapi4.render_voice_file(voice, prefix + text, variant=mode, **kw)


# =============================================================================================
# the timeline
# =============================================================================================
class Timeline:
    """Editable synthesis timeline of one text for one Microsoft voice (module docstring)."""

    def __init__(self, voice: Any, phones: List[Phone], words: List[WordInfo], text: str = '',
                 sample_rate: int = 22050, cfg_events: Optional[List[Tuple[int, int]]] = None,
                 base: Optional[List[Phone]] = None, voice_ref: Optional[dict] = None, variant: Any = None,
                 source: str = 'engine', meta: Optional[dict] = None, lengths: Optional[List[int]] = None,
                 smoothness: Any = None):
        self.voice = voice
        self.phones: List[Phone] = list(phones)
        self.words: List[WordInfo] = list(words)
        self.text = text
        self.sample_rate = int(sample_rate)
        self.cfg_events: List[Tuple[int, int]] = [tuple(e) for e in (cfg_events or [])]
        self.base: List[Phone] = copy.deepcopy(base if base is not None else self.phones)
        self.voice_ref = dict(voice_ref or {})
        self.variant = variant if not isinstance(variant, dict) else variant.get('mode_name')
        self.source = source
        self.meta: Dict[str, Any] = dict(meta or {})
        self.word_marks: Dict[int, Dict[str, float]] = {}
        self.history: List[dict] = []
        self._undo: List[Tuple[List[Phone], Dict[int, Dict[str, float]], List[dict]]] = []
        self._redo: List[Tuple[List[Phone], Dict[int, Dict[str, float]], List[dict]]] = []
        self._lengths: Optional[List[int]] = list(lengths) if lengths is not None else None
        #: how very long phones loop (0..100, ROADMAP E.8): 0 = copies of the unit, else a smooth walk
        self.smoothness: float = _smoothness(smoothness)

    # ------------------------------------------------------------------ construction
    @classmethod
    def from_text(cls, voice: Any, text: str, variant: Any = None, pitch: Any = None, speed: Any = None,
                  engine: str = 'auto') -> 'Timeline':
        """The engine's segments for ``text`` (tags allowed) spoken by ``voice`` (MSVoice, stock
        name 'sam' / 'mary' / 'mike' or .vce path). ``variant``: CFG variant name / GUID.
        ``pitch`` / ``speed``: engine attributes (int Hz / words per minute, or float factors).
        ``engine``: 'auto' (engine when available, else python), 'engine' or 'python'.

        The python path raises :class:`FrontEndDataMissing` until the first-run data is built; when
        'auto' tried the engine first and it failed, that engine error is raised instead (with the
        reason the offline path could not stand in)."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError('from_text needs a non-empty text')
        if engine not in ('auto', 'engine', 'python'):
            raise ValueError("engine must be 'auto', 'engine' or 'python'")
        v, path, ref = _resolve_voice(voice)
        engine_error: Optional[EngineError] = None
        if engine == 'engine' or (engine == 'auto' and _engine_ok()):
            try:
                r = engine_render(v, text, variant, pitch, speed, path)
            except EngineError as e:
                if engine == 'engine':
                    raise
                engine_error = e
                log.warning('engine render failed; using the python front end', exc_info=True)
            else:
                mode, prefix = _variant_text(v, variant)
                return cls.from_render(v, prefix + text, r, voice_ref=ref, variant=variant)
        if pitch is not None or speed is not None:
            log.warning('pitch/speed attributes are ignored by the python front end path')
        try:
            return cls._from_python(v, text, variant, ref)
        except FrontEndDataMissing as e:
            if engine_error is None:
                raise
            # the engine was tried first: its failure is the news, the missing data only explains
            # why there is no fallback
            raise EngineError('%s (the offline path cannot stand in: %s)' % (engine_error, e)) from e
        except KeyError as e:
            if variant is None:
                raise
            names = [d.get('mode_name') for d in (getattr(v, 'variants', None) or []) if isinstance(d, dict)]
            raise ValidationError('voice %s has no variant %r%s' % (
                getattr(v, 'name', '?'), variant, (' (it has: %s)' % ', '.join(n for n in names if n)) if names else ''
            )) from e

    @classmethod
    def from_render(cls, voice: Any, text: str, result: Any, voice_ref: Optional[dict] = None,
                    variant: Any = None) -> 'Timeline':
        """A timeline from a :class:`voiceforge.engines.sapi4.RenderResult` made with
        ``dump_segments=True`` (and ``events=True`` for the words) of ``text``."""
        from ..engines import sapi4
        sd = result.segments
        if sd is None:
            raise EngineError('the render has no segment dump (render with dump_segments=True)')
        wt = sapi4.word_timings(result)
        words = [WordInfo(i, w['word'], int(w['char_offset']) if w.get('char_offset') is not None else -1)
                 for i, w in enumerate(wt)]
        starts = [int(w['sample']) for w in wt]
        phones: List[Phone] = []
        for i, s in enumerate(sd.segments):
            w = -1
            if s.unit != 0 and starts:
                k = bisect.bisect_right(starts, s.offset) - 1
                w = k if k >= 0 else 0
            phones.append(Phone(s.name, int(s.unit), float(s.dur), list(s.t), [int(x) for x in s.f0],
                                list(s.amp), w, i, int(s.utt)))
            if w >= 0 and words[w].utt < 0:
                words[w].utt = int(s.utt)
        if not words:                                 # no events: group by the dump's word calls
            key_to_word: Dict[Tuple[int, int], int] = {}
            for ph, s in zip(phones, sd.segments):
                if ph.unit:
                    key = (s.utt, s.word)
                    if key not in key_to_word:
                        key_to_word[key] = len(words)
                        words.append(WordInfo(len(words), '', -1, s.utt))
                    ph.word = key_to_word[key]
        # word tokens: tags removed from the text; tokens that are only punctuation (a tag right
        # before '?' makes the engine report the '?' as a word of its own) are dropped
        keep = [i for i, w in enumerate(words) if any(ch.isalnum() for ch in _TAG_RE.sub('', w.text))]
        if len(keep) != len(words):
            remap = {old: new for new, old in enumerate(keep)}
            for ph in phones:
                ph.word = remap.get(ph.word, -1) if ph.word >= 0 else -1
            words = [WordInfo(new, words[old].text, words[old].char_offset, words[old].utt)
                     for new, old in enumerate(keep)]
        for w in words:
            w.text = _TAG_RE.sub('', w.text)
        _assign_merged_words(phones, words)
        events = [(int(e.before_segment), int(e.index)) for e in sd.cfg_events]
        lengths = [int(s.out_samples) for s in sd.segments] if sd.consistent else None
        tl = cls(voice, phones, words, text, sd.sample_rate or result.rate, events, voice_ref=voice_ref,
                 variant=variant, source='engine', lengths=lengths)
        tl.meta['engine_samples'] = int(len(result.pcm))
        return tl

    @classmethod
    def _from_python(cls, v: Any, text: str, variant: Any, ref: dict) -> 'Timeline':
        """Offline approximation: :func:`voiceforge.ms.frontend.text_to_phones` +
        :func:`voiceforge.ms.prosody.plan` (not the engine's exact timing and intonation)."""
        from ..ms import prosody
        from ..ms.pipeline import strip_tags
        events: List[Tuple[int, int]] = []
        if variant is not None:                       # the variant's CFG record, selected up front
            syn = Synthesizer(v)                      # (an unknown variant fails here, before the front end)
            d = syn.resolve_variant(variant if not isinstance(variant, dict) else variant)
            lst = syn.cfg_list()
            idx = next((k + 1 for k, x in enumerate(lst) if x is d), 0)
            if idx:
                events.append((0, idx))
        plain = strip_tags(text)
        fw = offline_phones(plain)
        segs = prosody.plan(v, fw, variant=variant)
        words: List[WordInfo] = []
        pos = 0
        for i, w in enumerate(fw):
            off = text.find(w.text, pos) if w.text else -1
            if off >= 0:
                pos = off + len(w.text)
            words.append(WordInfo(i, w.text, off))
        phones: List[Phone] = []
        wi, left = 0, (len(fw[0].phones) if fw else 0)
        utt = 0
        for i, s in enumerate(segs):
            w = -1
            if s.unit:
                while wi < len(fw) and left <= 0:
                    wi += 1
                    left = len(fw[wi].phones) if wi < len(fw) else 0
                w = min(wi, len(fw) - 1) if fw else -1
                left -= 1
            elif s.dur >= 0.3:
                utt += 1
            phones.append(Phone(s.name, int(s.unit), float(s.dur), list(s.t), [int(x) for x in s.f0],
                                list(s.amp), w, i, utt))
            if w >= 0 and words[w].utt < 0:
                words[w].utt = utt
        return cls(v, phones, words, text, int(v.inventory.sample_rate), events, voice_ref=ref, variant=variant,
                   source='python')

    @classmethod
    def from_segments(cls, voice: Any, segments: Sequence[Segment], words: Optional[Sequence[str]] = None,
                      text: str = '') -> 'Timeline':
        """A timeline from plain synthesis segments (e.g. singing). ``words``: optional word texts;
        segments are then assigned to words in order between pauses."""
        v, _, ref = _resolve_voice(voice)
        phones = [Phone(s.name, int(s.unit), float(s.dur), list(s.t), [int(x) for x in s.f0], list(s.amp), -1, i, 0)
                  for i, s in enumerate(segments)]
        wl: List[WordInfo] = []
        if words:
            wl = [WordInfo(i, w) for i, w in enumerate(words)]
            k, inside = -1, False
            for ph in phones:
                if ph.unit and not inside:
                    k = min(k + 1, len(wl) - 1)
                inside = bool(ph.unit)
                if ph.unit:
                    ph.word = k
        return cls(v, phones, wl, text, int(v.inventory.sample_rate), [], voice_ref=ref, source='segments')

    def copy(self) -> 'Timeline':
        """Deep copy (the voice object is shared)."""
        voice, self.voice = self.voice, None
        try:
            tl = copy.deepcopy(self)
        finally:
            self.voice = voice
        tl.voice = voice
        return tl

    # ------------------------------------------------------------------ queries
    def __len__(self) -> int:
        return len(self.phones)

    def __repr__(self) -> str:
        return '<Timeline %r: %d words, %d phones, %.2f s, %d edits>' % (
            self.text[:40], len(self.words), len(self.phones), self.duration, len(self.history))

    def phone_lengths(self) -> List[int]:
        """Samples per phone, exact: from the last :meth:`render` (or the engine), else computed
        with the back end's period layout (:func:`segment_samples`, whisper CFG variants included;
        no audio is synthesised)."""
        if self._lengths is not None and len(self._lengths) == len(self.phones):
            return list(self._lengths)
        if self.voice is None:
            try:
                self._require_voice()
            except VoiceForgeError:
                return [max(0, int(_f32(p.dur) * self.sample_rate)) for p in self.phones]
        inv = self.voice.inventory
        wh = self._whisper_flags()
        return [self.phone_samples(i, inv, whisper=wh[i]) for i in range(len(self.phones))]

    def phone_samples(self, i: int, inv: Any = None, long_phones: str = 'loop',
                      whisper: Optional[bool] = None, smoothness: Any = None) -> int:
        """Output samples of phone ``i`` as the back end lays it out (with long-phone looping;
        ``whisper``: the whisper flag of a CFG variant, default from the timeline's CFG events;
        ``smoothness``: default :attr:`smoothness`)."""
        inv = inv if inv is not None else self._require_voice().inventory
        if whisper is None:
            whisper = self._whisper_flags()[i] if self.cfg_events else False
        seg = self.phones[i].segment()
        if long_phones == 'loop' and self._loopable(i):
            walk = self._walk(i, seg, inv, whisper, smoothness)
            if walk is not None:
                return segment_samples(inv, seg, whisper, periods=smoothloop.walk_periods(inv, walk))
            parts = _split_long(seg, inv, whisper=whisper)
        else:
            parts = [seg]
        return sum(segment_samples(inv, s, whisper) for s in parts)

    def _walk(self, i: int, seg: Segment, inv: Any, whisper: bool, smoothness: Any = None
              ) -> Optional['smoothloop.Walk']:
        """The smooth walk phone ``i`` is played as (:mod:`voiceforge.ms.smoothloop`), or None: smoothness 0,
        a phone no edit lengthened, or one that one copy of its unit can hold."""
        sm = self.smoothness if smoothness is None else _smoothness(smoothness)
        if sm <= 0 or not self._loopable(i) or not _needs_loop(seg, inv, whisper=whisper):
            return None
        return smoothloop.plan_walk(inv, seg.unit, float(seg.dur) * inv.sample_rate, sm,
                                    smoothloop.walk_seed(seg.unit, self.phones[i].origin), seg.name)

    def _cfg_positions(self) -> Dict[int, List[int]]:
        """{phone index: CFG indexes selected before it} (engine CFG events mapped through edits)."""
        ev: Dict[int, List[int]] = {}
        for before, idx in self.cfg_events:
            pos = next((k for k, p in enumerate(self.phones) if p.origin >= before), len(self.phones))
            ev.setdefault(pos, []).append(int(idx))
        return ev

    def _whisper_flags(self) -> List[bool]:
        """Per phone: is the back end's whisper flag (CFG effect 1: voiced frames become noise,
        0x636719fa) set? CFG 0 clears it, a record with a whisper effect sets it."""
        out = [False] * len(self.phones)
        if not self.cfg_events or self.voice is None:
            return out
        syn = Synthesizer(self.voice)
        on = False
        ev = self._cfg_positions()
        for i in range(len(self.phones)):
            for idx in ev.get(i, []):
                try:
                    d = syn.resolve_variant(idx)
                except KeyError:
                    d = None
                if d is None:
                    on = False
                elif any(e.get('kind') == 'whisper' for e in d.get('effects') or []):
                    on = True
            out[i] = on
        return out

    def _loopable(self, i: int) -> bool:
        """Long-phone looping applies to phones whose duration an edit set (the engine's own
        segments stay as the engine plays them, even where it asks for more than a unit holds)."""
        p = self.phones[i]
        if not p.unit:
            return False
        return not (0 <= p.origin < len(self.base)) or p.dur != self.base[p.origin].dur

    def fit_lengths(self, targets: Sequence[int], max_iter: int = 4) -> float:
        """Set the phone durations so that the rendered phone boundaries follow ``targets``
        (samples per phone) without drift: phone by phone, each aims at the target END time
        given where the previous phones really end (a voiced unit can only end on a pitch
        period, so each phone absorbs the rounding of the ones before it). Returns the largest
        remaining boundary error in samples. Not recorded as an edit of its own."""
        if len(targets) != len(self.phones):
            raise ValidationError('need one target length per phone (%d)' % len(self.phones))
        inv = self._require_voice().inventory
        wh = self._whisper_flags()
        sr = float(self.sample_rate)
        t_end = 0
        r_end = 0
        worst = 0.0
        for i, (p, tgt) in enumerate(zip(self.phones, targets)):
            t_end += int(max(0, tgt))
            want = max(0, t_end - r_end)
            if p.unit == 0:
                p.dur = _f32(want / sr)
                got = self.phone_samples(i, inv, whisper=wh[i])
            else:
                best_d, best_n = p.dur, self.phone_samples(i, inv, whisper=wh[i])
                d = max(want, 1) / sr
                for _ in range(max_iter):
                    p.dur = _f32(max(d, 1.0 / sr))
                    n = self.phone_samples(i, inv, whisper=wh[i])
                    if abs(n - want) < abs(best_n - want):
                        best_d, best_n = p.dur, n
                    if n == want or n <= 0:
                        break
                    d = d * want / n if n > 0 else d * 2
                p.dur = best_d
                got = best_n
            r_end += got
            worst = max(worst, abs(t_end - r_end))
        self._lengths = None
        return worst

    @property
    def duration(self) -> float:
        """Length in seconds (exact when known, see :meth:`phone_lengths`)."""
        return sum(self.phone_lengths()) / float(self.sample_rate)

    def phone_spans(self) -> List[Tuple[int, int]]:
        """(start, end) sample of every phone."""
        out, pos = [], 0
        for n in self.phone_lengths():
            out.append((pos, pos + n))
            pos += n
        return out

    def word_phones(self, word: int) -> List[int]:
        """Indices of the phones of word ``word``."""
        self._check_word(word)
        return [i for i, p in enumerate(self.phones) if p.word == word]

    def _word_anchor(self, word: int) -> int:
        """Phone index where a word WITHOUT phones of its own sits (a word the engine spoke as
        part of a neighbour and :func:`_assign_merged_words` could not split off): right before
        the first phone of a later word, else right after the last phone of an earlier one."""
        for i, p in enumerate(self.phones):
            if p.word > word:
                return i
        last = max((i for i, p in enumerate(self.phones) if 0 <= p.word < word), default=-1)
        return last + 1 if last >= 0 else 0

    def word_spans(self) -> List[dict]:
        """Per word: index, text, start / end (samples and seconds), phones, mean F0 (Hz). A word
        without phones of its own gets an empty span (start == end) at its place in the text."""
        spans = self.phone_spans()
        sr = float(self.sample_rate)
        out = []
        for w in self.words:
            idx = [i for i, p in enumerate(self.phones) if p.word == w.index]
            if not idx:
                k = self._word_anchor(w.index)
                at = spans[k][0] if k < len(spans) else (spans[-1][1] if spans else 0)
                out.append(dict(w.to_dict(), start=at, end=at, start_s=at / sr, end_s=at / sr, phones=[],
                                f0_mean=0.0, marks=dict(self.word_marks.get(w.index, {}))))
                continue
            a, b = spans[idx[0]][0], spans[idx[-1]][1]
            out.append(dict(w.to_dict(), start=a, end=b, start_s=a / sr, end_s=b / sr, phones=idx,
                            f0_mean=self._mean_f0(idx), marks=dict(self.word_marks.get(w.index, {}))))
        return out

    def _mean_f0(self, idx: Iterable[int]) -> float:
        num = den = 0.0
        for i in idx:
            p = self.phones[i]
            if p.unit and p.f0:
                num += p.dur * float(np.mean(np.log(np.maximum(p.f0, 1))))
                den += p.dur
        return float(math.exp(num / den)) if den > 0 else 0.0

    def f0_curve(self, step: float = 0.005) -> Tuple[np.ndarray, np.ndarray]:
        """The target F0 contour (times in s, Hz; 0 in pauses) sampled every ``step`` seconds."""
        spans = self.phone_spans()
        sr = float(self.sample_rate)
        n = int(math.ceil(self.duration / step)) + 1
        times = np.arange(n) * step
        hz = np.zeros(n)
        for p, (a, b) in zip(self.phones, spans):
            if not p.unit or not p.t or b <= a:
                continue
            m = (times >= a / sr) & (times < b / sr)
            hz[m] = np.interp((times[m] - a / sr) / ((b - a) / sr), p.t, p.f0)
        return times, hz

    def edited(self) -> bool:
        return bool(self.history)

    # ------------------------------------------------------------------ edit plumbing
    def _check_word(self, word: int) -> None:
        if not isinstance(word, (int, np.integer)) or not 0 <= int(word) < len(self.words):
            raise ValidationError('word %r out of range 0..%d' % (word, len(self.words) - 1))

    def _push(self, op: str, **args: Any) -> None:
        self._undo.append((copy.deepcopy(self.phones), copy.deepcopy(self.word_marks), list(self.history)))
        del self._undo[:-UNDO_DEPTH]
        self._redo.clear()
        self.history.append(dict(op=op, **{k: v for k, v in args.items() if v is not None}))
        self._lengths = None

    def undo(self) -> bool:
        """Undo the last edit (True when there was one)."""
        if not self._undo:
            return False
        self._redo.append((copy.deepcopy(self.phones), copy.deepcopy(self.word_marks), list(self.history)))
        self.phones, self.word_marks, self.history = self._undo.pop()
        self._lengths = None
        return True

    def redo(self) -> bool:
        """Redo an undone edit (True when there was one)."""
        if not self._redo:
            return False
        self._undo.append((copy.deepcopy(self.phones), copy.deepcopy(self.word_marks), list(self.history)))
        self.phones, self.word_marks, self.history = self._redo.pop()
        self._lengths = None
        return True

    def _select(self, word: Optional[int] = None, phones: Optional[Sequence[int]] = None,
                start: Optional[float] = None, end: Optional[float] = None, voiced_only: bool = False) -> List[int]:
        """Phone indices by word, explicit indices or a time range (seconds, phones overlapping it)."""
        if word is not None:
            sel = self.word_phones(int(word))
        elif phones is not None:
            sel = sorted({int(i) for i in phones})
            if sel and not (0 <= sel[0] and sel[-1] < len(self.phones)):
                raise ValidationError('phone index out of range 0..%d' % (len(self.phones) - 1))
        elif start is not None or end is not None:
            a = -math.inf if start is None else float(start) * self.sample_rate
            b = math.inf if end is None else float(end) * self.sample_rate
            sel = [i for i, (s, e) in enumerate(self.phone_spans()) if e > a and s < b]
        else:
            sel = list(range(len(self.phones)))
        if voiced_only:
            sel = [i for i in sel if self.phones[i].unit]
        return sel

    # ------------------------------------------------------------------ edits
    def set_word_pitch(self, word: int, factor: Optional[float] = None, hz: Optional[float] = None) -> None:
        """Raise / lower one word: multiply its F0 points by ``factor``, or scale them so that the
        word's mean F0 becomes ``hz``."""
        self._check_word(word)
        idx = self._select(word=word, voiced_only=True)
        if not idx:
            return
        if hz is not None:
            cur = self._mean_f0(idx)
            if not (hz > 0 and cur > 0):
                raise ValidationError('hz must be positive')
            factor = float(hz) / cur
        if factor is None or not (factor > 0 and math.isfinite(factor)):
            raise ValidationError('give a positive factor or hz')
        self._push('set_word_pitch', word=int(word), factor=float(factor))
        for i in idx:
            p = self.phones[i]
            p.f0 = [_i16(f * factor) for f in p.f0]

    def set_pitch_curve(self, points: Sequence[Tuple[float, float]], start: Optional[float] = None,
                        end: Optional[float] = None, mode: str = 'hz') -> None:
        """Draw an F0 curve: ``points`` = [(time s, value)], linearly interpolated (held flat
        outside). ``mode``: 'hz' (absolute), 'factor' (multiplies the current contour) or
        'semitones' (shifts it). Applies to the voiced phones overlapping [start, end] (default the
        points' span); each gets up to 5 evenly spaced points (one per ~30 ms)."""
        if mode not in ('hz', 'factor', 'semitones'):
            raise ValidationError("mode must be 'hz', 'factor' or 'semitones'")
        # Everything is validated and the new points are built BEFORE the edit is recorded, so a
        # bad value (NaN, infinity, text) leaves the timeline and its history untouched.
        try:
            pts = sorted((float(a), float(b)) for a, b in points)
        except (TypeError, ValueError) as e:
            raise ValidationError('curve points must be (time in s, value) pairs of numbers') from e
        if not pts:
            raise ValidationError('the curve needs at least one point')
        if not all(math.isfinite(x) and math.isfinite(v) for x, v in pts):
            raise ValidationError('curve points must be finite numbers (no NaN or infinity)')
        try:
            a = pts[0][0] if start is None else float(start)
            b = pts[-1][0] if end is None else float(end)
        except (TypeError, ValueError) as e:
            raise ValidationError('start / end must be times in seconds') from e
        if not (math.isfinite(a) and math.isfinite(b)):
            raise ValidationError('start / end must be finite times in seconds')
        if mode == 'hz' and any(v <= 0 for _, v in pts):
            raise ValidationError('Hz values must be positive')
        if mode == 'factor' and any(v <= 0 for _, v in pts):
            raise ValidationError('factors must be positive')
        xs, ys = np.array([p[0] for p in pts]), np.array([p[1] for p in pts])
        sel = self._select(start=a, end=b, voiced_only=True)
        spans = self.phone_spans()
        sr = float(self.sample_rate)
        new_points: List[Tuple[int, List[float], List[int], List[float]]] = []
        for i in sel:
            p = self.phones[i]
            if not p.t:
                continue
            s, e = spans[i]
            n = int(min(MAX_POINTS, max(2, 1 + round(p.dur / 0.03))))
            tt = list(np.linspace(0.0, 1.0, n))
            times = (s + np.array(tt) * (e - s)) / sr
            inside = (times >= a - 1e-9) & (times <= b + 1e-9)
            cur = np.array([p.f0_at(x) for x in tt])
            val = np.interp(times, xs, ys)
            with np.errstate(over='ignore', invalid='ignore'):
                if mode == 'hz':
                    new = val
                elif mode == 'factor':
                    new = cur * val
                else:
                    new = cur * 2.0 ** (val / 12.0)
            new = np.where(inside, new, cur)
            new = np.clip(np.nan_to_num(new, nan=1.0, posinf=32767.0, neginf=1.0), 1.0, 32767.0)
            new_points.append((i, [_f32(x) for x in tt], [_i16(x) for x in new], [_f32(p.amp_at(x)) for x in tt]))
        if not new_points:
            return
        self._push('set_pitch_curve', points=[[x, v] for x, v in pts], start=a, end=b, mode=mode)
        for i, t_, f0_, amp_ in new_points:
            p = self.phones[i]
            p.t, p.f0, p.amp = t_, f0_, amp_

    def stretch(self, factor: float, word: Optional[int] = None, phones: Optional[Sequence[int]] = None,
                start: Optional[float] = None, end: Optional[float] = None, include_pauses: bool = True) -> None:
        """Multiply the durations of a word, phones or time range by ``factor`` (>1 = slower)."""
        if not (factor > 0 and math.isfinite(factor)):
            raise ValidationError('stretch factor must be positive')
        sel = self._select(word, phones, start, end)
        if not include_pauses:
            sel = [i for i in sel if self.phones[i].unit]
        if not sel:                                    # nothing selected: no edit, no undo step
            return
        self._push('stretch', factor=float(factor), word=word, phones=list(phones) if phones is not None else None,
                   start=start, end=end)
        for i in sel:
            self.phones[i].dur = _f32(self.phones[i].dur * factor)

    def insert_pause(self, seconds: float, before_word: Optional[int] = None, after_word: Optional[int] = None,
                     at_phone: Optional[int] = None) -> int:
        """Insert a silence of ``seconds`` (like ``\\Pau=ms\\``) before / after a word or before
        phone ``at_phone``. Returns the new phone's index."""
        if not (seconds >= 0 and math.isfinite(seconds)):
            raise ValidationError('pause length must be >= 0 s')
        if sum(x is not None for x in (before_word, after_word, at_phone)) != 1:
            raise ValidationError('give exactly one of before_word, after_word, at_phone')
        if before_word is not None:
            idx = self.word_phones(int(before_word))
            pos = idx[0] if idx else self._word_anchor(int(before_word))
        elif after_word is not None:
            idx = self.word_phones(int(after_word))
            pos = idx[-1] + 1 if idx else self._word_anchor(int(after_word))
        else:
            pos = int(at_phone)
            if not 0 <= pos <= len(self.phones):
                raise ValidationError('at_phone out of range 0..%d' % len(self.phones))
        self._push('insert_pause', seconds=float(seconds), before_word=before_word, after_word=after_word,
                   at_phone=at_phone)
        utt = self.phones[min(pos, len(self.phones) - 1)].utt if self.phones else 0
        self.phones.insert(pos, Phone('SIL', 0, _f32(seconds), [], [], [], -1, -1, utt))
        return pos

    def set_volume(self, factor: float, word: Optional[int] = None, phones: Optional[Sequence[int]] = None,
                   start: Optional[float] = None, end: Optional[float] = None) -> None:
        """Multiply the amplitude points of a word, phones or time range by ``factor``."""
        if not (factor >= 0 and math.isfinite(factor)):
            raise ValidationError('volume factor must be >= 0')
        sel = self._select(word, phones, start, end, voiced_only=True)
        if not sel:                                    # nothing selected: no edit, no undo step
            return
        self._push('set_volume', factor=float(factor), word=word, phones=list(phones) if phones is not None else None,
                   start=start, end=end)
        for i in sel:
            p = self.phones[i]
            p.amp = [_f32(a * factor) for a in p.amp]
        if word is not None:
            self.word_marks.setdefault(int(word), {})['volume'] = \
                self.word_marks.get(int(word), {}).get('volume', 1.0) * float(factor)

    def set_phone(self, index: int, dur: Optional[float] = None, f0: Optional[Sequence[float]] = None,
                  amp: Optional[Sequence[float]] = None, t: Optional[Sequence[float]] = None) -> None:
        """Low-level edit of one phone (durations in s, F0 Hz, linear amplitudes, point times as
        fractions 0..1; t / f0 / amp must end up the same length, at most 5)."""
        if not 0 <= int(index) < len(self.phones):
            raise ValidationError('phone index out of range')
        p = copy.deepcopy(self.phones[int(index)])
        for nm, vals in (('t', t), ('f0', f0), ('amp', amp)):
            if vals is None:
                continue
            try:
                ok = all(math.isfinite(float(x)) for x in vals)
            except (TypeError, ValueError):
                ok = False
            if not ok:
                raise ValidationError('%s must be finite numbers (no NaN or infinity)' % nm)
        if dur is not None:
            if not (dur >= 0 and math.isfinite(dur)):
                raise ValidationError('duration must be >= 0')
            p.dur = _f32(dur)
        if t is not None:
            p.t = [_f32(x) for x in t]
        if f0 is not None:
            p.f0 = [_i16(x) for x in f0]
        if amp is not None:
            p.amp = [_f32(x) for x in amp]
        if p.unit and not (2 <= len(p.t) <= MAX_POINTS and len(p.t) == len(p.f0) == len(p.amp)):
            raise ValidationError('a phone needs 2..%d points with matching t / f0 / amp' % MAX_POINTS)
        self._push('set_phone', index=int(index), dur=dur, f0=list(f0) if f0 is not None else None,
                   amp=list(amp) if amp is not None else None, t=list(t) if t is not None else None)
        self.phones[int(index)] = p

    def set_emphasis(self, word: int, amount: float = 1.0, mode: str = 'auto') -> str:
        """Stress word ``word``. ``mode``: 'engine' applies the change the original engine makes
        for ``\\Emp\\`` before that word (rendered once with the tag; the F0 / duration / amplitude
        ratios of every phone in the utterance, raised to the power ``amount``); 'model' raises
        the word by 3 semitones x amount and lowers the rest of its utterance by 1.5 semitones x
        amount; 'auto' = engine when available. Returns the mode used. ``amount`` 0 is a no-op
        apart from removing the word's emphasis mark."""
        self._check_word(word)
        if mode not in ('auto', 'engine', 'model'):
            raise ValidationError("mode must be 'auto', 'engine' or 'model'")
        if not (amount >= 0 and math.isfinite(amount)):
            raise ValidationError('emphasis amount must be >= 0')
        ratios = None
        if mode in ('auto', 'engine') and amount > 0:
            try:
                ratios = self._engine_emphasis_ratios(int(word))
            except (EngineError, VoiceForgeError, OSError) as e:
                if mode == 'engine':
                    raise
                log.info('engine emphasis unavailable (%s); using the model', e)
        used = 'engine' if ratios is not None else 'model'
        self._push('set_emphasis', word=int(word), amount=float(amount), mode=used)
        marks = self.word_marks.setdefault(int(word), {})
        # "set" semantics: take out an earlier emphasis of this word first
        for o, fr, dr, ar in marks.pop('emp_ratios', []):
            self._scale_origin(int(o), fr, dr, ar, inverse=True)
        marks['emphasis'] = float(amount)
        if amount == 0:
            return used
        if ratios is None:                                  # the model
            up = 2.0 ** (EMPHASIS_SEMITONES / 12.0)
            down = 2.0 ** (-DEACCENT_SEMITONES / 12.0)
            idx = self.word_phones(int(word))
            last = idx[-1] if idx else -1
            utt = self.words[int(word)].utt
            ratios = {}
            for i in idx:
                if self.phones[i].unit and self.phones[i].origin >= 0:
                    ratios[self.phones[i].origin] = ([up], 1.0, [1.0])
            for i in range(last + 1, len(self.phones)):
                p = self.phones[i]
                if utt >= 0 and p.utt != utt:
                    break
                if p.unit and p.origin >= 0:
                    ratios[p.origin] = ([down], 1.0, [1.0])
        applied = []
        for o, (fr, dr, ar) in sorted(ratios.items()):
            fr = [float(x) ** amount for x in fr]
            ar = [float(x) ** amount for x in ar]
            dr = float(dr) ** amount
            self._scale_origin(o, fr, dr, ar)
            applied.append([int(o), fr, dr, ar])
        marks['emp_ratios'] = applied
        return used

    def _scale_origin(self, origin: int, fr: Sequence[float], dr: float, ar: Sequence[float],
                      inverse: bool = False) -> None:
        """Multiply (``inverse``: divide) the F0 points, duration and amplitude points of the
        phone(s) that came from engine segment ``origin`` (:func:`apply_ratios`)."""
        for p in self.phones:
            if p.origin == origin:
                p.f0 = [_i16(v) for v in apply_ratios(p.f0, fr, inverse)]
                p.dur = _f32(p.dur / dr if inverse else p.dur * dr)
                p.amp = [_f32(v) for v in apply_ratios(p.amp, ar, inverse)]

    def _engine_emphasis_ratios(self, word: int) -> Dict[int, Tuple[List[float], float, List[float]]]:
        """{engine segment index: (F0 ratio per point, duration ratio, amplitude ratio per point)} of the engine's
        ``\\Emp\\`` before ``word`` against the plain text (same utterance, same phones)."""
        if self.source != 'engine' or self.voice is None:
            raise EngineError('engine emphasis needs a timeline made by the engine')
        if not _engine_ok():
            raise EngineError('the original engine is not available')
        w = self.words[word]
        if w.char_offset < 0:
            raise EngineError('the word has no text position')
        tagged = self.text[:w.char_offset] + '\\Emp\\ ' + self.text[w.char_offset:]
        path = self.voice_ref.get('path') if self.voice_ref.get('kind') == 'file' else None
        if self.voice_ref.get('kind') == 'stock':
            from .. import paths
            path = paths.stock_ms_voice(self.voice_ref['name'])
        r = engine_render(self.voice, tagged, self.variant, path=path)
        segs = r.segments.segments
        if len(segs) != len(self.base) or any(s.unit != b.unit for s, b in zip(segs, self.base)):
            raise EngineError('the engine changed the phones for \\Emp\\; cannot transfer its contour')
        out: Dict[int, Tuple[float, float, float]] = {}
        for i, (s, b) in enumerate(zip(segs, self.base)):
            if not b.unit:
                continue
            fr = _point_ratios(s.f0, b.f0)
            ar = _point_ratios(s.amp, b.amp)
            dr = float(s.dur / b.dur) if b.dur > 0 else 1.0
            if any(abs(x - 1) > 1e-6 for x in fr + ar) or abs(dr - 1) > 1e-6:
                out[i] = (fr, dr, ar)
        return out

    def reset(self, word: Optional[int] = None) -> None:
        """Back to the engine's values: one word's phones, or the whole timeline (pauses inserted
        by edits are removed with it)."""
        self._push('reset', word=word)
        if word is None:
            self.phones = copy.deepcopy(self.base)
            self.word_marks = {}
            return
        self._check_word(word)
        for o, fr, dr, ar in self.word_marks.get(int(word), {}).get('emp_ratios', []):
            self._scale_origin(int(o), fr, dr, ar, inverse=True)       # its emphasis reached other words
        for i, p in enumerate(self.phones):
            if p.word == word and 0 <= p.origin < len(self.base):
                self.phones[i] = copy.deepcopy(self.base[p.origin])
        self.word_marks.pop(int(word), None)

    # ------------------------------------------------------------------ rendering
    def _require_voice(self) -> Any:
        if self.voice is None:
            self.voice = _voice_from_ref(self.voice_ref)
        return self.voice

    def segments(self, long_phones: str = 'loop') -> Tuple[List[Segment], List[int]]:
        """The segment list the back end renders, and for each one the phone it belongs to.
        With ``long_phones='loop'`` a phone longer than its unit can be stretched (voiced frames
        3x, unvoiced 2x) is played as several consecutive copies of the unit."""
        if long_phones not in ('loop', 'clip'):
            raise ValidationError("long_phones must be 'loop' or 'clip'")
        v = self._require_voice()
        inv = v.inventory
        wh = self._whisper_flags()
        out: List[Segment] = []
        owner: List[int] = []
        for i, p in enumerate(self.phones):
            seg = p.segment()
            if long_phones == 'loop' and self._loopable(i):
                parts = _split_long(seg, inv, whisper=wh[i])
            else:
                parts = [seg]
            out += parts
            owner += [i] * len(parts)
        return out, owner

    def render(self, long_phones: str = 'loop', smoothness: Any = None) -> Tuple[np.ndarray, int]:
        """Exact render with the bit-exact back end: ``(int16 PCM, sample rate)``. An unedited
        engine timeline gives the engine's PCM sample for sample. CFG selections of the engine
        render are applied before the phone they preceded. ``smoothness`` (default
        :attr:`smoothness`): how very long phones loop (module docstring)."""
        if long_phones not in ('loop', 'clip'):
            raise ValidationError("long_phones must be 'loop' or 'clip'")
        v = self._require_voice()
        syn = Synthesizer(v)
        sm = self.smoothness if smoothness is None else _smoothness(smoothness)
        if long_phones == 'loop' and sm > 0:
            segs, owner = self._walk_segments(syn, sm)
        else:
            segs, owner = self.segments(long_phones)
        ev: Dict[int, List[int]] = {}
        for before, idx in self.cfg_events:
            pos = next((k for k, o in enumerate(owner) if self.phones[o].origin >= before), len(segs))
            ev.setdefault(pos, []).append(idx)
        outs = []
        lengths = [0] * len(self.phones)
        for k, s in enumerate(segs):
            for idx in ev.get(k, []):
                syn.set_variant(idx)
            y = syn.render_segment(s)
            lengths[owner[k]] += len(y)
            outs.append(y)
        self._lengths = lengths
        y = np.concatenate(outs) if outs else np.zeros(0, np.float32)
        return to_pcm16(y), int(syn.out_rate)

    def _walk_segments(self, syn: Synthesizer, smoothness: float) -> Tuple[List[Segment], List[int]]:
        """One segment per phone; a phone that loops is a smooth walk, registered in ``syn`` as a virtual unit."""
        inv = syn.inventory
        wh = self._whisper_flags()
        out: List[Segment] = []
        for i, p in enumerate(self.phones):
            seg = p.segment()
            walk = self._walk(i, seg, inv, wh[i], smoothness)
            if walk is not None:
                uid = syn.add_unit(smoothloop.walk_cache(inv, syn.unit_cache(seg.unit), walk))
                seg = Segment(uid, seg.dur, list(seg.t), list(seg.f0), list(seg.amp), seg.name)
            out.append(seg)
        return out, list(range(len(self.phones)))

    # ------------------------------------------------------------------ exports
    def to_events(self) -> dict:
        """Phone and word timings in samples (exact; renders once if needed) for LWV export:
        ``{'sample_rate', 'phones': [{name, unit, start, end, start_s, end_s, word}],
        'words': [{text, start, end, start_s, end_s, char_offset}]}``."""
        if self._lengths is None or len(self._lengths) != len(self.phones):
            self.render()
        sr = float(self.sample_rate)
        spans = self.phone_spans()
        ph = [{'name': p.name, 'unit': p.unit, 'start': a, 'end': b, 'start_s': a / sr, 'end_s': b / sr,
               'word': p.word} for p, (a, b) in zip(self.phones, spans)]
        words = [{'text': w['text'], 'start': w['start'], 'end': w['end'], 'start_s': w['start_s'],
                  'end_s': w['end_s'], 'char_offset': w['char_offset']} for w in self.word_spans()]
        return {'sample_rate': self.sample_rate, 'phones': ph, 'words': words, 'text': self.text}

    def to_tagged_text(self, **kw: Any) -> str:
        """The closest SAPI 4 tagged text for live use (:func:`voiceforge.perform.tags.to_tagged_text`)."""
        from .tags import to_tagged_text
        return to_tagged_text(self, **kw)

    def measure_tagged(self, tagged: Optional[str] = None, **kw: Any) -> dict:
        """How close the engine's rendering of the tagged text comes to this timeline
        (:func:`voiceforge.perform.tags.measure`)."""
        from .tags import measure
        return measure(self, tagged, **kw)

    def to_json(self, indent: Optional[int] = None) -> str:
        """JSON text (format ``voiceforge.timeline/1``); the voice is stored as a reference."""
        d = {
            'format': FORMAT, 'text': self.text, 'sample_rate': self.sample_rate, 'voice': self.voice_ref,
            'variant': self.variant, 'source': self.source,
            'words': [w.to_dict() for w in self.words],
            'phones': [p.to_dict() for p in self.phones],
            'base': [p.to_dict() for p in self.base],
            'cfg_events': [list(e) for e in self.cfg_events],
            'word_marks': {str(k): v for k, v in self.word_marks.items()},
            'history': self.history, 'meta': _jsonable(self.meta), 'smoothness': self.smoothness,
        }
        return json.dumps(d, indent=indent, ensure_ascii=False)

    @classmethod
    def from_json(cls, s: Union[str, bytes, dict], voice: Any = None) -> 'Timeline':
        """Inverse of :meth:`to_json`. ``voice``: the voice to render with (default: resolved from
        the stored reference, a stock voice or a .vce path)."""
        d = json.loads(s) if isinstance(s, (str, bytes)) else s
        if d.get('format') != FORMAT:
            raise FormatError('not a %s document (format=%r)' % (FORMAT, d.get('format')))
        if cls is Timeline and (d.get('voice') or {}).get('kind') in ('truvoice', 'tts3000'):
            from .source import SourceTimeline           # a TruVoice / TTS3000 line (perform.source)
            return SourceTimeline.from_json(d, voice)
        try:
            phones = [Phone.from_dict(p) for p in d['phones']]
            base = [Phone.from_dict(p) for p in d.get('base', d['phones'])]
            words = [WordInfo.from_dict(w) for w in d.get('words', [])]
        except (KeyError, TypeError, ValueError) as e:
            raise FormatError('bad timeline JSON: %s' % e) from e
        v = voice
        if v is not None and not hasattr(v, 'inventory'):
            v = _resolve_voice(v)[0]
        tl = cls(v, phones, words, d.get('text', ''), int(d.get('sample_rate', 22050)),
                 [tuple(e) for e in d.get('cfg_events', [])], base, d.get('voice') or {}, d.get('variant'),
                 d.get('source', 'engine'), d.get('meta') or {}, smoothness=d.get('smoothness'))
        tl.word_marks = {int(k): dict(v_) for k, v_ in (d.get('word_marks') or {}).items()}
        tl.history = list(d.get('history') or [])
        return tl

    def save(self, path: Union[str, os.PathLike]) -> None:
        with open(os.fspath(path), 'w', encoding='utf-8') as f:
            f.write(self.to_json(indent=1))

    @classmethod
    def load(cls, path: Union[str, os.PathLike], voice: Any = None) -> 'Timeline':
        with open(os.fspath(path), 'r', encoding='utf-8') as f:
            return cls.from_json(f.read(), voice)


# =============================================================================================
# words the engine merged into a neighbour
# =============================================================================================
_PRON_CACHE: Dict[str, Optional[Tuple[str, ...]]] = {}


def _bare(phone: str) -> str:
    """Phone name without its stress digit ('AH0' -> 'AH')."""
    return phone.rstrip('012')


def _predicted_phones(text: str) -> Optional[Tuple[str, ...]]:
    """Stress-free phones the package's front end predicts for one word token (None when it
    cannot tell); only used to decide where a merged word starts."""
    key = text.lower()
    if key not in _PRON_CACHE:
        try:
            from ..ms import frontend
            ph = tuple(_bare(x) for w in frontend.text_to_phones(text) for x in w.phones)
        except Exception as e:                          # pragma: no cover - missing data files
            log.debug('no pronunciation for %r: %s', text, e)
            ph = ()
        _PRON_CACHE[key] = ph or None
    return _PRON_CACHE[key]


def _edit_distance(a: Sequence[str], b: Sequence[str]) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, y in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y))
        prev = cur
    return prev[-1]


def _best_split(names: Sequence[str], prons: Sequence[Sequence[str]]) -> Tuple[float, Optional[Tuple[int, ...]]]:
    """Cut ``names`` (the engine's phones of one merged stretch) into len(prons) consecutive
    non-empty parts that best match the predicted pronunciations: (cost, cut positions)."""
    import itertools
    m, g = len(names), len(prons)
    if m < g:
        return math.inf, None
    if math.comb(m - 1, g - 1) > 5000:
        return math.inf, None
    best: Tuple[float, Optional[Tuple[int, ...]]] = (math.inf, None)
    for cuts in itertools.combinations(range(1, m), g - 1):
        b = (0,) + cuts + (m,)
        cost = sum(_edit_distance(names[b[k]:b[k + 1]], prons[k]) for k in range(g))
        if cost < best[0]:
            best = (cost, cuts)
    return best


def _assign_merged_words(phones: List[Phone], words: List[WordInfo]) -> int:
    """Give phones to words the engine spoke as part of a neighbour. Example: Sam and Mike say
    "out of" as ONE lexicon word (AW1 T AH0 V, one dump word); the ``WordPosition`` event of "of"
    then lands on the first sample of the NEXT word, so the event-based assignment leaves "of"
    without phones (empty span at 0 s, pauses inserted at the end of the text, stretches that do
    nothing). For each run of such words, the previous or next word's phones are split between
    them where the front end's predicted pronunciations fit best, provided the split explains the
    phones better than the neighbour alone. Returns the number of words repaired; words that still
    have no phones are handled by :meth:`Timeline._word_anchor`."""
    has: Dict[int, List[int]] = {}
    for i, p in enumerate(phones):
        if p.word >= 0:
            has.setdefault(p.word, []).append(i)
    empty = [w.index for w in words if w.index not in has and any(ch.isalnum() for ch in w.text)]
    if not empty:
        return 0
    runs: List[List[int]] = []
    for k in empty:
        if runs and runs[-1][-1] == k - 1:
            runs[-1].append(k)
        else:
            runs.append([k])
    fixed = 0
    for run in runs:
        prons = {k: _predicted_phones(words[k].text.strip(_PUNCT)) for k in run}
        if any(v is None for v in prons.values()):
            continue
        best = None
        for nb, group in ((run[0] - 1, [run[0] - 1] + run), (run[-1] + 1, run + [run[-1] + 1])):
            if nb < 0 or nb >= len(words) or nb not in has:
                continue
            own = _predicted_phones(words[nb].text.strip(_PUNCT))
            if own is None:
                continue
            idx = has[nb]
            names = [_bare(phones[i].name) for i in idx]
            cost, cuts = _best_split(names, [own if k == nb else prons[k] for k in group])
            gain = _edit_distance(names, own) - cost
            if cuts is not None and gain > 0 and (best is None or gain > best[0]):
                best = (gain, group, idx, cuts)
        if best is None:
            continue
        _, group, idx, cuts = best
        b = (0,) + tuple(cuts) + (len(idx),)
        for k, w in enumerate(group):
            for i in idx[b[k]:b[k + 1]]:
                phones[i].word = w
            if words[w].utt < 0:
                words[w].utt = phones[idx[b[k]]].utt
        fixed += len(run)
        log.debug('merged words %s split from word %d', [words[k].text for k in run], best[1][0])
    return fixed


_PUNCT = '.,;:!?"\'()[]{}-'


def _jsonable(x: Any) -> Any:
    if isinstance(x, dict):
        return {str(k): _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    if isinstance(x, np.generic):
        return x.item()
    if isinstance(x, np.ndarray):
        return x.tolist()
    return x


def _point_ratios(new: Sequence[float], old: Sequence[float]) -> List[float]:
    """Point-by-point ratios new/old when both have the same points, else one overall ratio."""
    if new and old and len(new) == len(old) and all(v > 0 for v in old):
        return [float(a) / float(b) for a, b in zip(new, old)]
    if new and old and np.mean(old) > 0:
        return [float(np.exp(np.mean(np.log(np.maximum(new, 1e-9))) - np.mean(np.log(np.maximum(old, 1e-9)))))]
    return [1.0]


def apply_ratios(values: Sequence[float], ratios: Any, inverse: bool = False) -> List[float]:
    """``values`` times ``ratios`` point by point when the counts agree, else times their
    geometric mean (``inverse`` divides). Used by emphasis and by the tag export."""
    r = [float(x) for x in (ratios if isinstance(ratios, (list, tuple)) else [ratios])]
    if len(r) != len(values):
        r = [float(np.exp(np.mean(np.log(np.maximum(r, 1e-9)))))] * len(values)
    return [v / k if inverse else v * k for v, k in zip(values, r)]


def segment_samples(inv: Any, seg: Segment, whisper: bool = False, periods: Optional[Sequence[int]] = None) -> int:
    """Samples the back end produces for one segment at the native rate, without synthesising:
    ``ftol(f32(dur) * sr)`` for a silence, else the length of the new period train laid out by
    0x636710da (:func:`voiceforge.ms.synth.pitch_marks`) with the driver's float32 roundings
    (0x63681cb2): ``ratio = f32(sr * f32(dur) / total)``, point times ``f32(f32(t) * dur * sr)``.
    ``whisper``: the CFG whisper flag, under which the decoder hands every frame over as unvoiced.
    ``periods``: the unit's signed period lengths, when they are not the Inventory's (a smooth walk,
    :func:`voiceforge.ms.smoothloop.walk_periods`)."""
    sr = _sf32(inv.sample_rate)
    dur = _sf32(seg.dur)
    if seg.unit == 0:
        return max(0, _ftol(dur * sr))
    if periods is None:
        u = inv.units[seg.unit] if 0 < seg.unit < len(inv.units) else None
        if u is None:
            return 0
        periods = u.period
    if len(seg.t) < 2:
        return 0
    periods = [-abs(int(v)) for v in periods] if whisper else [int(v) for v in periods]
    total = float(sum(abs(v) for v in periods))
    if total <= 0:
        return 0
    times = [_sf32(_sf32(t) * dur * sr) for t in seg.t]
    f0 = [float(((int(v) + 0x8000) & 0xFFFF) - 0x8000) for v in seg.f0]
    ratio = _sf32(sr * dur / total)
    if ratio <= 0:
        return 0
    out_len, _, _ = pitch_marks(periods, ratio, sr, times, f0, len(times))
    return int(sum(out_len))


def max_duration(inv: Any, unit: int) -> float:
    """Longest duration (s) one segment of ``unit`` can realise: voiced frames are used at most
    3x and unvoiced frames 2x (0x636710da), at the stored period lengths."""
    if not 0 < unit < len(inv.units) or inv.units[unit] is None:
        return math.inf
    per = inv.units[unit].period
    v = int(per[per > 0].sum())
    uv = -int(per[per < 0].sum())
    return (VOICED_STRETCH * v + UNVOICED_STRETCH * uv) / float(inv.sample_rate)


def _free_layout_samples(inv: Any, seg: Segment, whisper: bool = False, max_uses: int = 256) -> int:
    """Like :func:`segment_samples`, but as if every source frame could be used any number of
    times: the period layout of 0x636710da without its frame-use limit (voiced 3x, unvoiced 2x).
    The difference to :func:`segment_samples` is what the limit costs at the segment's F0; the
    rest of any shortfall is ordinary pitch-period rounding."""
    from ..ms.synth import _fdiv, _i32, _interp
    sr = _sf32(inv.sample_rate)
    dur = _sf32(seg.dur)
    if seg.unit == 0:
        return max(0, _ftol(dur * sr))
    u = inv.units[seg.unit] if 0 < seg.unit < len(inv.units) else None
    if u is None or len(seg.t) < 2:
        return 0
    periods = [-abs(int(v)) for v in u.period] if whisper else [int(v) for v in u.period]
    total_src = float(sum(abs(v) for v in periods))
    if total_src <= 0:
        return 0
    times = [_sf32(_sf32(t) * dur * sr) for t in seg.t]
    f0 = [float(((int(v) + 0x8000) & 0xFFFF) - 0x8000) for v in seg.f0]
    ratio = _sf32(sr * dur / total_src)
    if ratio <= 0:
        return 0
    npts = len(times)
    A = acc = 0.0
    i = pos = rep = total = 0
    while i < len(periods):
        s = float(periods[i])
        if s < 0.0:
            Ls = _ftol(-s + 0.5)
            Lt = Ls
        else:
            F = _interp(pos, times, f0, npts)
            Ls = _ftol(s + 0.5)
            Lt = _ftol(_fdiv(sr, F))
            if Lt > _i32(2 * Ls):
                Lt = _i32(2 * Ls)
            if Ls > _i32(2 * Lt):
                Lt = int(Ls / 2)
        te0_d = _fdiv(Lt * -0.5, ratio)
        te0 = _sf32(te0_d)
        thr = _sf32(Ls + acc)
        skip = A - te0_d > thr
        if not skip:
            pos += Lt
            rep += 1
            A = A + _fdiv(Lt, ratio)
            total += Lt
        if A - te0 > thr or rep >= max_uses or skip or Lt <= 0:
            acc = thr
            i += 1
            rep = 0
    return int(total)


def frame_limit_loss(inv: Any, seg: Segment, whisper: bool = False) -> int:
    """Samples the back end's frame-use limit (voiced frames 3x, unvoiced 2x) takes off one
    segment at its F0: 0 when one copy of the unit can hold the requested duration."""
    if seg.unit == 0 or len(seg.t) < 2:
        return 0
    return max(0, _free_layout_samples(inv, seg, whisper) - segment_samples(inv, seg, whisper))


def _longest_period(inv: Any, seg: Segment, whisper: bool = False) -> int:
    """The longest output period one segment can contain (samples): an unvoiced frame's length,
    or a voiced period at the segment's lowest F0 (within the back end's [Ls/2, 2 Ls] range).
    The layouts round to whole periods, so differences below this are rounding, not capacity."""
    u = inv.units[seg.unit] if 0 < seg.unit < len(inv.units) else None
    if u is None or not len(u.period):
        return 0
    per = np.asarray(u.period, np.int64)
    unv = np.abs(per) if whisper else -per[per < 0]
    out = int(unv.max()) if len(unv) else 0
    if not whisper and (per > 0).any():
        f = max(1.0, float(min(seg.f0))) if len(seg.f0) else 100.0
        out = max(out, int(min(2 * int(per[per > 0].max()), inv.sample_rate / f)))
    return out


def _needs_loop(seg: Segment, inv: Any, tol: float = LOOP_TOLERANCE, whisper: bool = False) -> bool:
    """True when the requested duration of ``seg`` is beyond what ONE copy of its unit can hold at
    the segment's F0, i.e. when the frame-use limit (:func:`frame_limit_loss`) would take off more
    than ``tol`` of it and more than one period. Ordinary pitch-period rounding (a phone ending one
    period early) never makes a phone loop."""
    if seg.unit == 0 or len(seg.t) < 2:
        return False
    want = float(seg.dur) * inv.sample_rate
    if want <= 0 or segment_samples(inv, seg, whisper) <= 0:
        return False
    return frame_limit_loss(inv, seg, whisper) > max(tol * want, _longest_period(inv, seg, whisper))


def _split_long(seg: Segment, inv: Any, tol: float = LOOP_TOLERANCE, whisper: bool = False) -> List[Segment]:
    """``seg`` as k consecutive copies of its unit when it needs a loop (:func:`_needs_loop`), the
    way very long phones play at smoothness 0. k is the smallest number of copies each of which
    holds its share; F0 / amplitude points are resampled onto each copy's part. The copies are
    used only when they come closer to the requested length."""
    if not _needs_loop(seg, inv, tol, whisper):
        return [seg]
    want = float(seg.dur) * inv.sample_rate
    got = segment_samples(inv, seg, whisper)
    slack = _longest_period(inv, seg, whisper)
    k0 = max(2, int(want // max(got, 1)))
    out = [seg]
    for k in range(k0, k0 + 64):
        out = _split_parts(seg, k)
        if all(frame_limit_loss(inv, s, whisper) <= max(tol * want / k, slack) for s in out):
            break
    if abs(sum(segment_samples(inv, s, whisper) for s in out) - want) >= abs(got - want):
        return [seg]
    return out


def _split_parts(seg: Segment, k: int) -> List[Segment]:
    out = []
    for j in range(k):
        a, b = j / k, (j + 1) / k
        inner = [x for x in seg.t if a < x < b]
        tt = [a] + inner[:MAX_POINTS - 2] + [b]
        f0 = [int(round(float(np.interp(x, seg.t, seg.f0)))) for x in tt]
        amp = [_f32(float(np.interp(x, seg.t, seg.amp))) for x in tt]
        rel = [_f32((x - a) / (b - a)) for x in tt]
        out.append(Segment(seg.unit, _f32(seg.dur / k), rel, f0, amp, seg.name))
    return out


def _smoothness(value: Any) -> float:
    """A smoothness setting as a number 0..100 (None = :data:`SMOOTHNESS_DEFAULT`)."""
    if value is None:
        return float(SMOOTHNESS_DEFAULT)
    return smoothloop.smoothness_fraction(value) * smoothloop.SMOOTHNESS_MAX


def render(timeline: Timeline, long_phones: str = 'loop', smoothness: Any = None) -> Tuple[np.ndarray, int]:
    """``(int16 PCM, sample rate)`` of a timeline (:meth:`Timeline.render`)."""
    return timeline.render(long_phones, smoothness)
