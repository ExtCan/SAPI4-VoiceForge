"""Singing renderer: a melody (with lyrics) -> int16 PCM + timeline (ARCHITECTURE.md section 13).

Every path follows one pitch plan (:class:`voiceforge.sing.curve.PitchCurve`): a note holds its
pitch from its beat (where its vowel starts); between joined notes the glide is centred on the
beat (the pitch is halfway on it); vibrato fades in after a delay and out before a glide.

Three paths (``engine=``):

``'exact'`` (Microsoft voices: Sam, Mary, Mike and every voice designed from them)
    Builds the back end's own :class:`voiceforge.ms.synth.Segment` list and renders it with the
    bit-exact port of msttssyn.dll's synthesiser (:class:`voiceforge.ms.synth.Synthesizer`), so the
    result is what the original engine's back end produces for those segments, sample for sample
    (``timeline.synthesizer(voice).render_pcm(timeline.segments)`` reproduces the PCM). Per syllable:

    * units come from the voice's own CART lookup (:meth:`MSVoice.phones_to_units`) on the lyric's
      phone stream, so consonants and vowel transitions have their natural context; a unit with a
      voiced period that cannot reach the planned pitch (the back end keeps each new period within
      half / double the recorded one, 0x636710da) is replaced by one with the same real
      neighbour(s) that can (:meth:`_MSContext.pick`);
    * onset consonants are placed *before* the beat, and so is the vowel unit's unvoiced start
      (aspiration), so the voicing starts on the beat; codas end the note; consonants keep their
      Senone mean length (times ``consonant_scale``) and are compressed only on short notes;
    * the vowel takes the rest of the note. The back end repeats a voiced frame at most 3 times and
      an unvoiced one twice, so a long note is a chain of segments: an attack unit (the vowel with
      its real left context), steady "sustain" units of the same vowel (chosen for low spectral
      change, no unvoiced frames and periods that reach the note), and a release unit (real right
      context); diphthongs sustain on their first vowel (AY -> AA ...). With ``smoothness`` above 0
      (default 50) a chain of sustain segments plays ONE smooth walk over the sustain unit's
      steadiest frames (:mod:`voiceforge.ms.smoothloop`, ROADMAP E.8), cut where the segments meet,
      so a held note no longer restarts the unit at every segment (about 5 times a second with
      the default vibrato); 0 plays whole copies of the unit, as before;
    * every segment's length is fitted with the engine's own period layout
      (:func:`voiceforge.ms.synth.pitch_marks`) and the next segment absorbs the rounding;
    * F0 points (whole Hz, as the engine stores them) are read from the plan at each period's
      middle; a held note uses two far-away points whose line gives exactly ``round(sr / f)``
      samples per period (also after a glide into it); between two vowels a note's units end
      where the glide starts, so no segment holds and then bends (_segment_points).

``'psola'`` (L&H TruVoice and TTS3000; also works for Microsoft voices)
    Each word is spoken by the original engine (slowly, near the melody's pitch), split into its
    syllables at energy valleys, and every syllable is pitch-shifted to the plan and
    time-stretched to the note with TD-PSOLA (:func:`voiceforge.fx.psola`, given the syllable's own
    F0 track, when the effects package is installed, else :func:`voiceforge.sing.dsp.psola`; a
    syllable whose effects output strays from the plan is redone with the built-in one). Onset
    consonants keep their spoken length before the beat; the vowel starts where its voicing does;
    joined syllables cross-fade and a vowel without a coda runs on into the next syllable.

``'engine'`` (Microsoft voices)
    The original msttssyn.dll sings from SAPI 4 tagged text (:func:`tagged_text`): a monotone CFG
    variant is added to a copy of the voice, and every word gets ``\\Pit=`` (its first note),
    ``\\Spd=`` (fitted to its note lengths) and rests become ``\\Pau=``; up to four renders move
    each word's first voicing onto its beat. Word-level and approximate (the engine keeps its own
    phone timing), but the same text works live in MS Agent with a voice that has a monotone
    variant.

``'wavesynth'`` (Wave Synth voices, :mod:`voiceforge.wavesynth`)
    VoiceForge's own engine of waveforms and noises sings the phones itself: onset consonants before the
    beat (as long as the voice's reader says them, times ``consonant_scale``), the vowel through the note (a
    diphthong held on its first vowel and moved to the second at the end), codas ending it, and the pitch plan
    as its pitch. The voice's own pitch and intonation give way to the melody, and the singing controls set
    the vibrato (the voice's vibrato tool is not used); every other tool works as in speech. Every phrase of a
    song comes out at one loudness (the voice's level is measured once, on a short sung line).

``'auto'``: 'exact' for Microsoft voices, 'psola' for the L&H engines, 'wavesynth' for Wave Synth voices.

The returned :class:`SingTimeline` lists notes, words and phones with times in seconds (it feeds
LWV lip-sync export); :func:`verify` measures pitch and onsets from the audio.
"""
from __future__ import annotations

import functools
import json
import logging
import math
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np

from ..errors import EngineError, FormatError, ValidationError, VoiceForgeError
from . import dsp
from .curve import CurveNote, PitchCurve
from .lyrics import assign_lyrics, is_vowel, split_syllable
from .melody import A4_HZ, Melody, Note, cents, hz_to_midi, midi_to_hz, note_name

log = logging.getLogger('voiceforge.sing.render')

__all__ = ['render', 'render_result', 'SingTimeline', 'SingResult', 'PARAMS', 'ENGINES', 'resolve_singer', 'Singer',
           'voice_range', 'choose_transpose', 'verify', 'tagged_text', 'singer_kind', 'wavesynth_singer']

#: rendering paths (module docstring)
ENGINES = ('auto', 'exact', 'psola', 'engine', 'wavesynth')
_MS_STOCK = ('sam', 'mary', 'mike', 'female', 'male')
_SUSTAIN_OF = {'AY': 'AA', 'AW': 'AA', 'OY': 'AO', 'EY': 'EH'}       # diphthong -> steady first vowel
_ATTACK_MIN = 0.03
_MIN_VOWEL = 0.5          # the vowel keeps at least this fraction of its note (consonants give way)
_MIN_CONSONANT = 0.35     # ... but consonants are never squeezed below this fraction of their length
_XFADE = 0.010            # psola path: cross-fade (s) where two syllables are sung legato
#: Lowest note (Hz) of a TruVoice singing range: below it the voice only growls. TruVoice's base pitch is the
#: bottom of its intonation (it speaks about 5 semitones higher), so a very low voice such as Adult Male #2
#: (base 50 Hz, speaks at about 68 Hz) would otherwise be moved far down (round 4, item 9).
TRUVOICE_SING_FLOOR_HZ = 65.0
_EPS = 1e-9

#: user-facing parameters of :func:`render` (the GUI builds sliders and tooltips from this)
PARAMS: List[dict] = [
    {'key': 'transpose', 'label': 'Transpose', 'min': -36, 'max': 36, 'default': 'auto', 'unit': 'semitones',
     'help': "Shift the melody: 'auto' moves it by whole octaves into the voice's comfortable range, "
             "'fit' by any number of semitones, or a number of semitones."},
    {'key': 'vibrato_cents', 'label': 'Vibrato depth', 'min': 0.0, 'max': 100.0, 'default': 20.0, 'unit': 'cents',
     'help': 'How far the pitch wobbles on long notes (0 = a straight tone, 20-40 = natural, 100 = a full '
             'semitone). It fades in after the vibrato delay and out before a glide.'},
    {'key': 'vibrato_rate', 'label': 'Vibrato rate', 'min': 2.0, 'max': 9.0, 'default': 5.5, 'unit': 'Hz',
     'help': 'Wobbles per second (5-6 sounds natural; faster sounds nervous).'},
    {'key': 'vibrato_delay', 'label': 'Vibrato delay', 'min': 0.0, 'max': 1.0, 'default': 0.2, 'unit': 's',
     'help': 'How long a note is held straight before the vibrato starts (short notes stay straight).'},
    {'key': 'glide', 'label': 'Glide', 'min': 0.0, 'max': 0.2, 'default': 0.03, 'unit': 's',
     'help': 'Time to slide between joined notes, centred on the beat: half before it, half after, so the '
             'pitch is halfway on the beat (0 = change on the beat; 0.05-0.08 = a smoother legato).'},
    {'key': 'smoothness', 'label': 'Smoothness', 'min': 0.0, 'max': 100.0, 'default': 50.0, 'unit': '',
     'help': 'How a long note holds its vowel (Microsoft voices): 0 = copies of a recorded piece in a row, which '
             'pulse about 5 times a second with vibrato (the old way); higher = the vowel is played once, walking '
             'over its steadiest part with the joins blended (low keeps more of the sound\'s own movement, high is '
             'steadier). TruVoice and TTS3000 voices are stretched another way and do not use it.'},
    {'key': 'consonant_scale', 'label': 'Consonant length', 'min': 0.3, 'max': 2.0, 'default': 1.0, 'unit': 'x',
     'help': 'Length of consonants relative to speech (below 1 = crisper, above 1 = more articulated).'},
    {'key': 'volume', 'label': 'Volume', 'min': 0.0, 'max': 2.0, 'default': 1.0, 'unit': 'x',
     'help': 'Overall loudness factor (1 = the voice\'s normal level; above 1 may clip).'},
    {'key': 'vowel', 'label': 'Default vowel', 'min': None, 'max': None, 'default': 'AA1', 'unit': 'phone',
     'help': 'Vowel sung on notes without lyrics (AA1 = "ah", IY1 = "ee", UW1 = "oo", OW1 = "oh").'},
    {'key': 'lead_in', 'label': 'Lead-in', 'min': 0.0, 'max': 2.0, 'default': 0.15, 'unit': 's',
     'help': 'Silence before the first note (grows if the first word starts with long consonants).'},
    {'key': 'tail', 'label': 'Tail', 'min': 0.0, 'max': 3.0, 'default': 0.3, 'unit': 's',
     'help': 'Silence after the last note.'},
    {'key': 'a4', 'label': 'Tuning (A4)', 'min': 415.0, 'max': 466.0, 'default': A4_HZ, 'unit': 'Hz',
     'help': 'Concert pitch: the frequency of A above middle C (440 = modern standard, 415 = baroque).'},
]
_DEFAULTS = {p['key']: p['default'] for p in PARAMS}


# =============================================================================================
# results
# =============================================================================================
@dataclass
class SingTimeline:
    """What was sung, where (times in seconds from the start of the PCM).

    * ``notes``: one dict per sung note: ``index``, ``pitch`` (MIDI), ``name``, ``target_hz``,
      ``start`` / ``end`` (the note's slot; ``start`` is the beat), ``vowel_start`` /
      ``vowel_end`` (where its vowel sounds), ``steady_start`` / ``steady_end`` (the part of the
      vowel planned to hold the note: after the glide into it and its first voiced period, before
      the glide out of it), ``syllable``, ``word_index``, ``melisma``, ``joined`` (sung legato
      from the previous note), ``onset_phones`` (consonants sung before the beat); 'exact' path
      also, from the back end's own period layout: ``periods`` (voiced periods in the vowel),
      ``clamped_periods`` (periods the back end's [Ls/2, 2 Ls] rule kept off the plan),
      ``clamped`` (their fraction) and ``period_cents_max`` (largest difference between a
      period's pitch and the planned pitch curve);
    * ``words``: ``text``, ``start``, ``end``;
    * ``phones``: ``phone`` (PhoneFile name), ``start``, ``end``, ``note`` (index into notes);
    * ``segments``: the synthesis segments ('exact' path; re-render with
      ``timeline.synthesizer(voice, variant).render_pcm(segments)``); a held note's segments may use
      virtual units (ids from :data:`voiceforge.ms.smoothloop.VIRTUAL_BASE`), pieces of a smooth walk
      described in ``walks`` (``{id: {'walk': Walk, 'piece': (first, end)}}``);
    * ``transpose`` (semitones applied), ``engine`` (path used), ``voice`` (label), ``messages``
      (warnings and notes for the user), ``melody`` (the melody as sung), ``tagged_text``
      ('engine' path), ``peak`` (largest sample before the final clip, as a fraction of full
      scale) and ``safe_volume`` ('exact' path: the largest ``volume``, to 0.01, that does not
      clip)."""
    sample_rate: int
    engine: str
    voice: str
    transpose: int = 0
    notes: List[dict] = field(default_factory=list)
    words: List[dict] = field(default_factory=list)
    phones: List[dict] = field(default_factory=list)
    segments: List[Any] = field(default_factory=list)
    walks: Dict[int, dict] = field(default_factory=dict)
    messages: List[str] = field(default_factory=list)
    melody: Optional[Melody] = None
    duration: float = 0.0
    tagged_text: str = ''
    peak: float = 0.0
    safe_volume: Optional[float] = None

    def to_dict(self) -> dict:
        """JSON-able form (segments as dicts, melody as :meth:`Melody.to_dict`)."""
        return {'format': 'voiceforge.sing.timeline/1', 'sample_rate': self.sample_rate, 'engine': self.engine,
                'voice': self.voice, 'transpose': self.transpose, 'duration': self.duration,
                'notes': self.notes, 'words': self.words, 'phones': self.phones,
                'segments': [s.to_dict() if hasattr(s, 'to_dict') else s for s in self.segments],
                'walks': {str(k): {'walk': v['walk'].to_dict(), 'piece': list(v['piece'])} for k, v in self.walks.items()},
                'messages': self.messages, 'melody': self.melody.to_dict() if self.melody else None,
                'tagged_text': self.tagged_text, 'peak': self.peak, 'safe_volume': self.safe_volume}

    def to_json(self, indent: Optional[int] = 1) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)

    def synthesizer(self, voice: Any, variant: Any = None) -> Any:
        """A :class:`voiceforge.ms.synth.Synthesizer` for ``voice`` (an MSVoice) that knows this timeline's
        virtual units (``walks``), so ``render_pcm(segments)`` gives the sung PCM again ('exact' path)."""
        from ..ms import smoothloop
        from ..ms.synth import Synthesizer
        syn = Synthesizer(voice, variant)
        built: Dict[str, Any] = {}
        for uid in sorted(self.walks):
            w = self.walks[uid]
            walk = w['walk'] if isinstance(w['walk'], smoothloop.Walk) else smoothloop.Walk.from_dict(w['walk'])
            key = json.dumps(walk.to_dict(), sort_keys=True)
            big = built.get(key)
            if big is None:
                big = built[key] = smoothloop.walk_cache(syn.inventory, syn.unit_cache(walk.unit), walk)
            lo, hi = w['piece']
            syn.add_unit(smoothloop.piece(big, int(lo), int(hi)), uid=int(uid))
        return syn

    def unit_periods(self, voice: Any, unit: int) -> List[int]:
        """The signed stored period lengths of ``unit``: an Inventory unit's, or a virtual unit's (``walks``)."""
        w = self.walks.get(int(unit))
        if w is None:
            return [int(p) for p in voice.inventory.units[unit].period]
        from ..ms import smoothloop
        walk = w['walk'] if isinstance(w['walk'], smoothloop.Walk) else smoothloop.Walk.from_dict(w['walk'])
        lo, hi = w['piece']
        return smoothloop.walk_periods(voice.inventory, walk)[int(lo):int(hi)]

    def lip_sync(self) -> dict:
        """``{'words': [{text, start, end}], 'phones': [{phone, start, end}]}`` in seconds: the
        part of the timeline an LWV (MS Agent lip-sync) writer needs."""
        return {'words': [dict(text=w['text'], start=w['start'], end=w['end']) for w in self.words],
                'phones': [dict(phone=p['phone'], start=p['start'], end=p['end']) for p in self.phones]}


@dataclass
class SingResult:
    """:func:`render_result` output: ``pcm`` (int16), ``rate`` and the :class:`SingTimeline`."""
    pcm: np.ndarray
    rate: int
    timeline: SingTimeline

    @property
    def seconds(self) -> float:
        return len(self.pcm) / float(self.rate or 1)


# =============================================================================================
# singers
# =============================================================================================
@dataclass
class Singer:
    """A resolved voice: ``kind`` 'ms' | 'truvoice' | 'tts3000' | 'wavesynth', a ``label``, and the MSVoice,
    :class:`voiceforge.character.CharacterVoice` or Wave Synth settings (``ws_voice``) behind it."""
    kind: str
    label: str
    ms_voice: Any = None
    character: Any = None
    ws_voice: Optional[dict] = None


def singer_kind(voice: Any) -> str:
    """'ms', 'truvoice', 'tts3000' or 'wavesynth' for anything :func:`resolve_singer` accepts."""
    return resolve_singer(voice).kind


def wavesynth_singer(voice: Any, label: Optional[str] = None) -> Singer:
    """A Wave Synth :class:`Singer` from a preset name ('Robot'), a ``.wsv`` voice file or a settings dict."""
    from .. import wavesynth as W
    if isinstance(voice, dict):
        return Singer('wavesynth', label or 'Wave Synth voice', ws_voice=W.validate(voice))
    s = os.fspath(voice).strip()
    if s.lower().endswith(W.VOICE_EXT) or os.path.isfile(s):
        v = W.load_voice(s)
        return Singer('wavesynth', label or 'Wave Synth: %s' % os.path.splitext(os.path.basename(s))[0], ws_voice=v)
    name = W.find_preset(s or W.DEFAULT_PRESET)
    if name is None:
        raise FormatError('no Wave Synth preset %r (presets: %s)' % (s, ', '.join(W.preset_names())))
    return Singer('wavesynth', label or 'Wave Synth: %s' % name, ws_voice=W.preset(name))


def resolve_singer(voice: Any) -> Singer:
    """A :class:`Singer` from: an MSVoice; a stock name ('sam', 'mary', 'mike'); a ``.vce`` path; a
    :class:`voiceforge.character.CharacterVoice`; 'truvoice' / 'truvoice:Adult Female #1';
    'tts3000' / 'tts3000:eng/female'; 'wavesynth' / 'wavesynth:Robot' / a ``.wsv`` file (also
    'wavesynth:<path>'); or a Singer."""
    if isinstance(voice, Singer):
        return voice
    if isinstance(voice, (str, os.PathLike)):
        ws = os.fspath(voice).strip()
        low = ws.lower()
        if low.endswith('.wsv'):
            return wavesynth_singer(ws)
        for prefix in ('wavesynth', 'ws'):
            if low == prefix or low.startswith(prefix + ':'):
                return wavesynth_singer(ws.split(':', 1)[1].strip() if ':' in ws else '')
    from ..ms.voice import MSVoice
    if isinstance(voice, MSVoice):
        return Singer('ms', voice.name or 'MS voice', ms_voice=voice)
    if hasattr(voice, 'engine') and hasattr(voice, 'voice') and hasattr(voice, 'pitch_semitones'):
        if voice.engine not in ('truvoice', 'tts3000'):
            raise FormatError('character engine %r cannot sing (truvoice or tts3000)' % voice.engine)
        return Singer(voice.engine, voice.name or voice.voice, character=voice)
    if isinstance(voice, (str, os.PathLike)):
        s = os.fspath(voice).strip()
        low = s.lower()
        if low in _MS_STOCK or low.endswith('.vce') or os.path.isfile(s):
            from ..ms.pipeline import resolve_voice
            v, _ = resolve_voice(s)
            return Singer('ms', v.name or s, ms_voice=v)
        for prefix, kind, default in (('truvoice', 'truvoice', 'Adult Male #1'), ('tv', 'truvoice', 'Adult Male #1'),
                                      ('tts3000', 'tts3000', 'eng/male'), ('lh', 'tts3000', 'eng/male')):
            if low == prefix or low.startswith(prefix + ':'):
                from ..character import CharacterVoice
                base = s.split(':', 1)[1].strip() if ':' in s else default
                return Singer(kind, '%s %s' % (kind, base), character=CharacterVoice('Singer', kind, base or default))
    raise FormatError('cannot sing with %r: give an MS voice (sam, mary, mike, a .vce or an MSVoice), '
                      "'truvoice[:mode]', 'tts3000[:lang/gender]', 'wavesynth[:preset]', a .wsv file or a "
                      'CharacterVoice' % (voice,))


# =============================================================================================
# melody preparation
# =============================================================================================
def _merged(params: Dict[str, Any]) -> Dict[str, Any]:
    unknown = set(params) - set(_DEFAULTS) - {'variant', 'progress', 'cancel', 'phones_source', 'overflow',
                                               'underflow', 'source_speed', 'source_hz', 'fixed_gain'}
    if unknown:
        raise TypeError('unknown singing parameter(s): %s' % ', '.join(sorted(unknown)))
    p = dict(_DEFAULTS)
    p.update({k: v for k, v in params.items() if v is not None or k == 'variant'})
    for spec in PARAMS:
        k = spec['key']
        if spec['min'] is None or k == 'transpose':
            continue
        v = float(p[k])
        if not (math.isfinite(v) and spec['min'] <= v <= spec['max']):
            raise ValidationError('%s = %r is outside %g..%g %s' % (spec['label'], p[k], spec['min'], spec['max'],
                                                                     spec['unit']))
        p[k] = v
    if not (isinstance(p['vowel'], str) and is_vowel(p['vowel'])):
        raise ValidationError('vowel %r is not a vowel phone (AA1, IY1, UW1, OW1, EH1 ...)' % (p['vowel'],))
    return p


def choose_transpose(melody: Melody, lo_hz: float, hi_hz: float, sweet_hz: Optional[float] = None,
                     mode: Union[str, int] = 'auto', a4: float = A4_HZ) -> int:
    """Semitones to shift ``melody`` so it fits ``lo_hz``..``hi_hz`` best: 'auto' tries whole
    octaves (keeps the key), 'fit' any shift within three octaves, an int is returned as is. Fewest
    notes outside wins, then the smallest distance of the melody's median note from ``sweet_hz``
    (default: the geometric middle of the range)."""
    if isinstance(mode, (int, float)) and not isinstance(mode, bool):
        return int(mode)
    if mode not in ('auto', 'fit'):
        raise ValueError("transpose must be 'auto', 'fit' or a number of semitones")
    ps = [n.pitch for n in melody.notes if n.pitch is not None]
    if not ps:
        return 0
    sweet = hz_to_midi(sweet_hz or math.sqrt(lo_hz * hi_hz), a4)
    lo, hi = hz_to_midi(lo_hz, a4), hz_to_midi(hi_hz, a4)
    med = float(np.median(ps))
    shifts = range(-48, 49, 12) if mode == 'auto' else range(-36, 37)
    best = None
    for s in shifts:
        if min(ps) + s < 0 or max(ps) + s > 127:
            continue
        out = sum(1 for p in ps if not lo - 1e-6 <= p + s <= hi + 1e-6)
        key = (out, abs(med + s - sweet), abs(s))
        if best is None or key < best[0]:
            best = (key, s)
    return best[1] if best else 0


@dataclass
class _Syl:
    """One sung syllable: its notes (first + melisma continuations) and phones."""
    notes: List[Note]
    note_ids: List[int]
    onset: List[str]
    nucleus: str
    coda: List[str]
    word_index: int
    word: Optional[str]
    # filled by the planners
    t0: float = 0.0
    t_end: float = 0.0
    c_on: float = 0.0
    c_coda: float = 0.0
    c_end: float = 0.0
    v_end: float = 0.0
    adjacent_next: bool = False
    legato_prev: bool = False
    on_scale: float = 1.0
    coda_scale: float = 1.0
    info: Dict[str, Any] = field(default_factory=dict)


def _prepare(melody: Melody, text: Optional[str], params: Dict[str, Any]) -> Melody:
    if not isinstance(melody, Melody):
        raise TypeError('melody must be a voiceforge.sing.Melody, not %r' % type(melody).__name__)
    probs = melody.validate()
    if probs:
        raise ValidationError('the melody has problems: %s' % '; '.join(probs[:3]), probs)
    m = melody if melody.is_monophonic() else melody.monophonic('top')
    if text is not None and str(text).strip():
        m = assign_lyrics(m, text, overflow=params.get('overflow') or 'repeat',
                          underflow=params.get('underflow') or 'stop',
                          phones_source=params.get('phones_source') or 'auto')
    if not m.sung_notes:
        raise FormatError('the melody has no notes to sing')
    return m


def _syllables(m: Melody, vowel: str) -> List[_Syl]:
    """Group the sung notes into syllables (a syllable with its melisma notes)."""
    out: List[_Syl] = []
    notes = sorted([n for n in m.notes if n.pitch is not None], key=lambda n: n.start)
    for i, n in enumerate(notes):
        if n.melisma and out and abs(out[-1].notes[-1].end - n.start) < 1e-6 + 0.25 * n.length:
            out[-1].notes.append(n)
            out[-1].note_ids.append(i)
            continue
        if n.phones:
            s = split_syllable(n.phones)
            nuc = s.nucleus[0] if s.nucleus else vowel
            out.append(_Syl([n], [i], list(s.onset), nuc, list(s.coda), n.word_index, n.word))
        else:
            out.append(_Syl([n], [i], [], vowel, [], -1, None))
    return out


# =============================================================================================
# Microsoft voices: exact
# =============================================================================================
class _MSContext:
    """Per-voice helpers around the bit-exact back end: period layout prediction, stretch limits,
    sustain-unit choice and the voice's comfortable range."""

    def __init__(self, voice: Any, variant: Any = None):
        from ..ms import synth as S
        self.S = S
        self.voice = voice
        self.syn = S.Synthesizer(voice, variant)
        self.inv = voice.inventory
        self.sr = int(self.inv.sample_rate)
        self.srf = S.f32(self.inv.sample_rate)
        self.whisper = bool(self.syn.flags & 1)
        self._units_of: Optional[Dict[str, List[int]]] = None
        self._score: Dict[Any, Dict[int, float]] = {}
        self._lk: Dict[Tuple[str, str, str, Any], Optional[int]] = {}
        self._names: Optional[List[str]] = None
        #: periods of the virtual units registered in ``syn`` (pieces of smooth walks)
        self.virtual: Dict[int, List[int]] = {}

    # ------------------------------------------------------------------ unit facts
    def periods(self, unit: int) -> List[int]:
        per = self.virtual.get(unit)
        if per is None:
            per = [int(p) for p in self.inv.units[unit].period]
        else:
            per = list(per)
        if self.whisper:
            per = [-abs(p) for p in per]
        return per

    def predict_len(self, seg: Any) -> int:
        """Samples the back end produces for ``seg`` (mirrors Synthesizer.render_segment /
        _request without decoding: 0x63681cb2, 0x636715e2, 0x636710da)."""
        S = self.S
        if seg.unit == 0:
            return max(0, S.ftol(S.f32(seg.dur) * self.srf))
        per = self.periods(seg.unit)
        total = float(sum(abs(p) for p in per))
        dur = S.f32(seg.dur)
        times = [S.f32(S.f32(t) * dur * self.srf) for t in seg.t]
        f0 = [float(S._i16(v)) for v in seg.f0]
        ratio = S.f32(S._fdiv(self.srf * dur, total))
        out_len, _, _ = S.pitch_marks(per, ratio, self.srf, times, f0, len(times))
        return int(sum(out_len))

    def max_len(self, unit: int, f0: int) -> int:
        """Longest output of ``unit`` at a flat ``f0`` (voiced frames x3, unvoiced x2)."""
        return self.predict_len(self.S.Segment(unit, 1000.0, [0.0, 1.0], [f0, f0], [1.0, 1.0]))

    def nat_len(self, unit: int, f0: int) -> int:
        """Output length of ``unit`` at ratio 1 (its stored length) and a flat ``f0``."""
        n = sum(abs(p) for p in self.periods(unit))
        return self.predict_len(self.S.Segment(unit, n / float(self.sr), [0.0, 1.0], [f0, f0], [1.0, 1.0]))

    def unvoiced_inside(self, unit: int, where: str) -> bool:
        """True when unit has an unvoiced frame after its first voiced one (where='end')
        or before its last voiced one ('start'): placed inside a sung vowel such a frame is a
        burst of noise. where='lead': an unvoiced frame before its first voiced one."""
        per = self.periods(unit)
        v = [i for i, x in enumerate(per) if x > 0]
        if not v:
            return True
        if where == 'lead':                    # any unvoiced frame before the first voiced one
            return v[0] > 0
        rng = per[v[0]:] if where == 'end' else per[:v[-1] + 1]
        return any(x <= 0 for x in rng)

    def unvoiced_lead(self, unit: int, f0: int, cap: float = 0.06) -> float:
        """Seconds of unvoiced frames before ``unit``'s first voiced one when it is played at
        1.3x its mean Senone length and a flat ``f0`` (at most ``cap``)."""
        d = 1.3 * self.dur_mean(unit)
        seg = self.S.Segment(int(unit), d, [0.0, 1.0], [int(f0), int(f0)], [1.0, 1.0])
        off = self.voiced_offset(seg)
        return min(cap, (off or 0) / float(self.sr))

    def voiced_offset(self, seg: Any) -> Optional[int]:
        """Output-sample offset of the first voiced period of seg (None when it has none)."""
        S = self.S
        per = self.periods(seg.unit)
        dur = S.f32(seg.dur)
        times = [S.f32(S.f32(t) * dur * self.srf) for t in seg.t]
        f0 = [float(S._i16(v)) for v in seg.f0]
        ratio = S.f32(S._fdiv(self.srf * dur, float(sum(abs(p) for p in per))))
        out_len, out_map, _ = S.pitch_marks(per, ratio, self.srf, times, f0, len(times))
        o = 0
        for lt, j in zip(out_len, out_map):
            if per[j] > 0:
                return o
            o += lt
        return None

    def clamped(self, unit: int, f0: int) -> float:
        """Fraction of the unit's voiced frames whose period cannot reach ``f0`` (0x636710da keeps
        each new period within [Ls/2, 2 Ls])."""
        S = self.S
        lt = S.ftol(S._fdiv(self.srf, float(f0)))
        v = [S.ftol(p + 0.5) for p in self.periods(unit) if p > 0]
        if not v:
            return 0.0
        bad = sum(1 for ls in v if lt > 2 * ls or ls > 2 * lt)
        return bad / float(len(v))

    def reach_ok(self, unit: Optional[int], f_lo: float, f_hi: float) -> bool:
        """True when every voiced frame of ``unit`` can take any pitch in ``f_lo``..``f_hi`` Hz
        (one sample of margin each way) without the back end's [Ls/2, 2 Ls] clamp."""
        if not unit:
            return False
        lt_long = int(math.ceil(self.sr / max(1.0, float(f_lo)))) + 1
        lt_short = int(math.floor(self.sr / max(1.0, float(f_hi)))) - 1
        for p in self.periods(unit):
            if p > 0:
                ls = self.S.ftol(p + 0.5)
                if lt_long > 2 * ls or ls > 2 * lt_short:
                    return False
        return True

    def layout(self, seg: Any) -> List[Tuple[int, bool, bool]]:
        """The back end's period layout of ``seg`` (0x636710da): per new period (length,
        voiced, clamped), where clamped means the [Ls/2, 2 Ls] rule changed ``ftol(sr / F)``."""
        S = self.S
        if seg.unit == 0:
            return []
        per = self.periods(seg.unit)
        dur = S.f32(seg.dur)
        times = [S.f32(S.f32(t) * dur * self.srf) for t in seg.t]
        f0 = [float(S._i16(v)) for v in seg.f0]
        ratio = S.f32(S._fdiv(self.srf * dur, float(sum(abs(p) for p in per))))
        out_len, out_map, _ = S.pitch_marks(per, ratio, self.srf, times, f0, len(times))
        res: List[Tuple[int, bool, bool]] = []
        q = 0
        for lt, j in zip(out_len, out_map):
            if per[j] > 0:
                raw = S.ftol(S._fdiv(self.srf, S._interp(q, times, f0, len(times))))
                res.append((int(lt), True, raw != lt))
            else:
                res.append((int(lt), False, False))
            q += lt
        return res

    def flat_points(self, hz: float) -> Tuple[List[float], List[int], int]:
        """F0 points that hold the engine's period at the best integer length for ``hz``.

        The back end evaluates the F0 line per new period (0x636710da: ``F = interp(pos)``,
        ``Lt = ftol(sr / F)``) and stores the points as ``short`` Hz. A flat integer pair can only
        give ``ftol(sr / n)``; instead two integer points ``a`` and ``a + 1`` are placed so far
        before and after the segment (t = 0.5 -+ ~500, fractions of its length) that the line is
        constant to 1e-3 Hz across it, at ``sr / (Lt + 0.5)``: every period is then exactly ``Lt =
        round(sr / hz)`` samples. Returns (t, f0, Lt)."""
        lt = max(2, int(round(self.sr / float(hz))))
        f_eff = self.sr / (lt + 0.5)
        a = int(math.floor(f_eff))
        frac = f_eff - a
        span = 1000.0
        t0 = 0.5 - frac * span
        return [t0, t0 + span], [a, a + 1], lt

    def far_line(self, hz: float) -> Tuple[List[float], List[int], float]:
        """The exact-hold line of :meth:`flat_points` through two points that are both far
        outside the segment (t ~ -500..-1000 and +500..+1000): ``([t_before, t_after], [a - 1,
        a + 1], f_eff)``. Appended after the knots of a glide, the back end's point search passes
        ``t_before`` as soon as the glide is over (:func:`_segment_points`)."""
        lt = max(2, int(round(self.sr / float(hz))))
        f_eff = self.sr / (lt + 0.5)
        a = int(math.floor(f_eff))
        frac = f_eff - a
        span = 1000.0
        t0 = 0.5 - frac * span
        return [t0 - span, t0 + span], [a - 1, a + 1], f_eff

    def best_f0(self, hz: float) -> int:
        """The integer F0 whose engine period ``ftol(sr / F0)`` gives the pitch closest to ``hz``."""
        S = self.S
        best = None
        for f in range(max(1, int(math.floor(hz)) - 3), int(math.ceil(hz)) + 4):
            lt = S.ftol(S._fdiv(self.srf, float(f)))
            if lt <= 0:
                continue
            err = abs(math.log2((self.sr / lt) / hz))
            if best is None or err < best[0] - 1e-12:
                best = (err, f)
        return best[1] if best else max(1, int(round(hz)))

    def default_amp(self, unit: int) -> float:
        from ..ms import prosody
        rec = self.voice.senone_of(unit)
        return prosody.default_amp(rec) if rec is not None else 1.0

    def dur_mean(self, unit: int) -> float:
        rec = self.voice.senone_of(unit)
        return float(rec.dur_mean) / 1000.0 if rec is not None else 0.08

    # ------------------------------------------------------------------ unit choice
    def units_of(self, phone: str) -> List[int]:
        if self._units_of is None:
            from ..ms import cart
            d: Dict[str, List[int]] = {}
            for unit, ph, _ in cart.unit_map(self.voice.phones, self.voice.trees):
                if 0 < unit < len(self.inv.units) and self.inv.units[unit] is not None:
                    d.setdefault(ph, []).append(unit)
            self._units_of = d
        return self._units_of.get(phone, [])

    def has_phone(self, phone: str) -> bool:
        return self.voice.phones.index(phone) >= 0

    def sustain_phone(self, nucleus: str) -> str:
        base = nucleus.rstrip('012')
        base = _SUSTAIN_OF.get(base, base)
        for cand in (base + '1', base + nucleus[len(nucleus.rstrip('012')):], base):
            if cand and self.has_phone(cand) and self.units_of(cand):
                return cand
        return nucleus

    def _scores(self, phone: str) -> Dict[int, float]:
        from ..ms import inventory as inv_mod
        units = self.units_of(phone)
        raw = {}
        for u in units:
            U = self.inv.units[u]
            per = np.asarray(U.period)
            nf = len(per)
            if nf < 3:
                continue
            lsf = np.asarray(inv_mod.unit_lsf(self.inv, U), np.float64)
            step = float(np.mean(np.abs(np.diff(lsf, axis=0))))
            seam = float(np.mean(np.abs(lsf[-1] - lsf[0])))
            g = np.log(np.maximum(np.asarray(U.gain, np.float64), 1e-6))
            gs = float(np.std(np.diff(g))) + abs(float(g[-1] - g[0]))
            unv = float(np.mean(per <= 0))
            raw[u] = (step, seam, gs, unv, nf)
        if not raw:
            return {}
        ms = np.median([r[0] for r in raw.values()]) or 1e-6
        mse = np.median([r[1] for r in raw.values()]) or 1e-6
        mg = np.median([r[2] for r in raw.values()]) or 1e-6
        return {u: r[0] / ms + 1.5 * r[1] / mse + 0.5 * r[2] / mg + 8.0 * r[3] + (1.0 if r[4] < 5 else 0.0)
                for u, r in raw.items()}

    def sustain_unit(self, phone: str, f0: int, f_lo: Optional[float] = None, f_hi: Optional[float] = None
                     ) -> Optional[int]:
        """The steadiest unit of ``phone`` whose voiced frames all reach ``f_lo``..``f_hi`` (default
        ``f0``), else the one that reaches ``f0`` best."""
        if phone not in self._score:
            self._score[phone] = self._scores(phone)
        sc = self._score[phone]
        if not sc:
            return None
        lo = float(f_lo if f_lo is not None else f0)
        hi = float(f_hi if f_hi is not None else f0)
        return min(sc, key=lambda u: (0 if self.reach_ok(u, lo, hi) else 1, round(self.clamped(u, f0), 3), sc[u]))

    def lookup(self, phone: str, left: str, right: str, wp: Any) -> Optional[int]:
        key = (phone, left, right, wp or '')
        if key in self._lk:
            return self._lk[key]
        try:
            u = self.voice.unit_for(phone, left, right, wp or '')
        except (KeyError, ValueError) as e:
            log.debug('no unit for %s (%s, %s, %s): %s', phone, left, right, wp, e)
            u = None
        if u is not None and not (0 < u < len(self.inv.units) and self.inv.units[u] is not None):
            u = None
        self._lk[key] = u
        return u

    def _contexts(self, phone: str, actual: str) -> List[str]:
        """Neighbour phones to try in place of ``actual``: itself, then the vowels (same vowel
        first), then every other phone of the voice."""
        if self._names is None:
            pf = self.voice.phones
            self._names = [x for x in pf.names[:getattr(pf, 'n_base', len(pf.names))] if x and x[0].isalpha()]
        base = phone.rstrip('012')
        vow = sorted((x for x in self._names if is_vowel(x)), key=lambda x: (x.rstrip('012') != base, x))
        out = [actual] + vow + [x for x in self._names if not is_vowel(x)]
        seen = set()
        return [x for x in out if not (x in seen or seen.add(x))]

    def context_units(self, phone: str, left: str, right: str, wp: Any, keep: str, limit: int = 60) -> List[int]:
        """Distinct units for ``phone`` that keep its real ``left`` and/or ``right`` neighbour
        (``keep`` 'both' | 'left' | 'right'), in order of preference: the real context with its
        word position, then other word positions, then (for one kept side) other neighbours on
        the free side."""
        wps: List[Any] = []
        for w in (wp or '', '', 'b', 'e', 's'):
            if w not in wps:
                wps.append(w)
        if keep == 'both':
            ctxs = [(left, right)]
        elif keep == 'left':
            ctxs = [(left, r) for r in self._contexts(phone, right)]
        else:
            ctxs = [(lf, right) for lf in self._contexts(phone, left)]
        out: List[int] = []
        seen = set()
        for lf, r in ctxs:
            for w in wps:
                u = self.lookup(phone, lf, r, w)
                if u and u not in seen:
                    seen.add(u)
                    out.append(u)
                    if len(out) >= limit:
                        return out
        return out

    def pick(self, phone: str, left: str, right: str, wp: Any, keep: str, f_lo: float, f_hi: float,
             avoid: Optional[str] = None) -> Optional[int]:
        """The first of :meth:`context_units` whose voiced periods all reach ``f_lo``..``f_hi``
        (and, with ``avoid`` 'start' / 'end', without an unvoiced frame inside the vowel there);
        None when there is none."""
        avoids = () if avoid is None else ((avoid,) if isinstance(avoid, str) else tuple(avoid))
        for u in self.context_units(phone, left, right, wp, keep):
            if self.reach_ok(u, f_lo, f_hi) and not any(self.unvoiced_inside(u, a) for a in avoids):
                return u
        return None


@functools.lru_cache(maxsize=16)
def _range_cached(key: int, voice_ref: Any) -> dict:
    return _compute_range(voice_ref)


def _compute_range(voice: Any) -> dict:
    ctx = _MSContext(voice)
    vowels = [p for p in voice.phones.names if p.endswith('1') and is_vowel(p)]
    units = [u for p in vowels for u in ctx.units_of(p)]
    lo = hi = None
    best = (-1.0, 0)
    for midi in range(24, 97):
        f = ctx.best_f0(midi_to_hz(midi))
        ok = np.mean([ctx.clamped(u, f) == 0.0 for u in units]) if units else 0.0
        if ok >= 0.5:
            lo = midi if lo is None else lo
            hi = midi
        if ok > best[0]:
            best = (float(ok), midi)
    per = [int(p) for u in units for p in ctx.inv.units[u].period if p > 0]
    med = ctx.sr / float(np.median(per)) if per else 100.0
    if lo is None:
        lo = hi = best[1]
    return {'low': lo, 'high': hi, 'low_hz': midi_to_hz(lo), 'high_hz': midi_to_hz(hi),
            'low_name': note_name(lo), 'high_name': note_name(hi), 'median_hz': med, 'sweet': best[1]}


def voice_range(voice: Any) -> dict:
    """The comfortable singing range of a Microsoft voice: the MIDI notes at which at least half
    of its stressed-vowel units can reach the pitch with every frame (``low``/``high`` MIDI,
    ``low_hz``/``high_hz``, ``low_name``/``high_name``, ``median_hz`` = natural median F0 of those
    units, ``sweet`` = the note most units reach). For a TruVoice / TTS3000 singer (anything
    :func:`resolve_singer` accepts) a typical range around its natural pitch is returned."""
    s = resolve_singer(voice)
    if s.kind == 'ms':
        return dict(_range_cached(id(s.ms_voice.inventory), s.ms_voice))
    if s.kind == 'wavesynth':
        # waveforms sing any note; around the voice's own pitch it sounds most like itself
        c = int(round(hz_to_midi(float((s.ws_voice or {}).get('pitch') or 110.0))))
        lo, hi = max(24, c - 12), min(96, c + 19)
        return {'low': lo, 'high': hi, 'low_hz': midi_to_hz(lo), 'high_hz': midi_to_hz(hi), 'low_name': note_name(lo),
                'high_name': note_name(hi), 'median_hz': midi_to_hz(c), 'sweet': min(hi, c + 4)}
    nat = _lh_natural_hz(s)
    c = int(round(hz_to_midi(nat)))
    # PSOLA: about an octave either way of the speaking pitch; singing sits a few semitones higher
    lo, hi, sweet = c - 10, c + 14, c + 4
    floor = int(math.ceil(hz_to_midi(TRUVOICE_SING_FLOOR_HZ)))
    if s.kind == 'truvoice' and lo < floor:
        # keep at least an octave above the floor, and the sweet spot a fourth into it
        lo = floor
        hi = max(hi, lo + 12)
        sweet = min(max(sweet, lo + 5), hi)
    return {'low': lo, 'high': hi, 'low_hz': midi_to_hz(lo), 'high_hz': midi_to_hz(hi), 'low_name': note_name(lo),
            'high_name': note_name(hi), 'median_hz': nat, 'sweet': sweet}


def _ms_render(voice: Any, m: Melody, p: Dict[str, Any], tl: SingTimeline) -> np.ndarray:
    """The 'exact' path (module docstring). Returns int16 PCM; fills ``tl``."""
    from ..ms import synth as S
    ctx = _MSContext(voice, p.get('variant'))
    sr = ctx.sr
    syls = _syllables(m, p['vowel'])
    a4 = float(p['a4'])
    progress: Optional[Callable] = p.get('progress')
    cancel: Optional[Callable] = p.get('cancel')
    # ---- the phone stream for the CART lookup ------------------------------------------------
    for s in syls:
        bad = [ph for ph in s.onset + [s.nucleus] + s.coda if not ctx.has_phone(ph)
               and not ctx.has_phone(ph.rstrip('012') + '1') and ph != 'DX']
        if bad:
            tl.messages.append('phones %s are not in this voice; left out' % ' '.join(bad))
            s.onset = [x for x in s.onset if x not in bad]
            s.coda = [x for x in s.coda if x not in bad]
            if s.nucleus in bad:
                s.nucleus = p['vowel']
    toks: List[str] = ['#', 'SIL', '#']
    roles: List[Tuple[int, str, int]] = [(-1, 'sil', 0)]
    prev: Optional[_Syl] = None
    for i, s in enumerate(syls):
        t_start = m.beat_to_seconds(s.notes[0].start)
        new_word = prev is None or s.word_index < 0 or s.word_index != prev.word_index
        gap = prev is not None and t_start - m.beat_to_seconds(prev.notes[-1].end) > 0.08
        if gap:
            toks += ['SIL', '#']
            roles.append((-1, 'sil', 0))
        elif new_word and prev is not None:
            toks.append('#')
        for k, ph in enumerate(s.onset):
            toks.append(ph)
            roles.append((i, 'on', k))
        toks.append(s.nucleus)
        roles.append((i, 'nuc', 0))
        for k, ph in enumerate(s.coda):
            toks.append(ph)
            roles.append((i, 'coda', k))
        prev = s
    toks += ['#', 'SIL', '#']
    roles.append((-1, 'sil', 0))
    recs = voice.phones_to_units(toks, use_altunits=False)
    if len(recs) != len(roles):
        raise VoiceForgeError('internal: %d unit records for %d phones' % (len(recs), len(roles)))
    for (i, role, k), r in zip(roles, recs):
        if i < 0:
            continue
        s = syls[i]
        s.info.setdefault(role, {})[k] = r
    # ---- transposition and note pitches ----------------------------------------------------
    rng = voice_range(voice)
    shift = choose_transpose(m, rng['low_hz'], rng['high_hz'], midi_to_hz(rng['sweet']), p['transpose'], a4)
    tl.transpose = shift
    if shift:
        tl.messages.append('melody transposed by %+d semitones to fit %s (%s..%s)'
                           % (shift, tl.voice, rng['low_name'], rng['high_name']))
    out_range = sorted({note_name(n.pitch + shift) for s in syls for n in s.notes
                        if not rng['low'] <= n.pitch + shift <= rng['high']})
    if out_range:
        tl.messages.append('notes outside the comfortable range of %s (%s..%s): %s; their pitch may be clamped'
                           % (tl.voice, rng['low_name'], rng['high_name'], ', '.join(out_range)))
    for s in syls:
        s.info['hz'] = [midi_to_hz(n.pitch + shift, a4) for n in s.notes]
        s.info['f0'] = [ctx.best_f0(h) for h in s.info['hz']]
    # ---- timing ----------------------------------------------------------------------------
    cs = float(p['consonant_scale'])

    def cdur(rec: dict, f0: int) -> float:
        u = rec.get('unit')
        if not u:
            return 0.0
        d = (rec.get('dur_mean_ms') or 80.0) / 1000.0 * cs
        return min(d, 0.9 * ctx.max_len(u, f0) / sr)
    for s in syls:
        f_first, f_last = s.info['f0'][0], s.info['f0'][-1]
        s.info['on_d'] = [cdur(s.info['on'][k], f_first) for k in range(len(s.onset))]
        s.info['coda_d'] = [cdur(s.info['coda'][k], f_last) for k in range(len(s.coda))]
        s.c_on = sum(s.info['on_d'])
        s.c_coda = sum(s.info['coda_d'])
    # the vowel's first unit is chosen now, because it decides the timing: a unit that starts
    # unvoiced (aspiration after P, T, K; a breathy start after a rest) sounds that part before
    # the beat with the consonants, so its voicing (and its pitch) starts on the beat. A vowel
    # sung legato straight out of the previous one avoids such units (no breath in a slur).
    vib_c0 = float(p['vibrato_cents'])
    for i, s in enumerate(syls):
        t0 = m.beat_to_seconds(s.notes[0].start)
        t1 = m.beat_to_seconds(s.notes[0].end)
        prev = syls[i - 1] if i else None
        hz = [s.info['hz'][0]]
        legato_guess = prev is not None and m.beat_to_seconds(prev.notes[-1].end) >= t0 - 0.03
        if legato_guess:
            hz.append(prev.info['hz'][-1])
        allow_nat = not (vib_c0 > 0 and t1 - t0 > float(p['vibrato_delay'])
                         and t1 - t0 > 0.75 / float(p['vibrato_rate']))
        s.info['first'] = _choose_first(ctx, s, min(hz), max(hz), 0.9 * (t1 - t0) if len(s.notes) == 1 else 0.0,
                                        allow_nat, no_lead=legato_guess and not s.onset)
        u, role = s.info['first']
        s.info['uv_lead'] = ctx.unvoiced_lead(int(u), s.info['f0'][0]) if u else 0.0
        s.c_on += s.info['uv_lead']
    lead = max(float(p['lead_in']), syls[0].c_on + 0.03)
    for s in syls:
        s.t0 = lead + m.beat_to_seconds(s.notes[0].start)
        s.t_end = lead + m.beat_to_seconds(s.notes[-1].end)
        s.info['parts'] = [(lead + m.beat_to_seconds(n.start), lead + m.beat_to_seconds(n.end)) for n in s.notes]
    short_cons: List[str] = []
    short_plain: List[str] = []
    for i, s in enumerate(syls):
        nxt = syls[i + 1] if i + 1 < len(syls) else None
        s.adjacent_next = nxt is not None and (nxt.t0 - nxt.c_on) - s.t_end < 0.03
        if nxt is not None:
            nxt.legato_prev = s.adjacent_next
        s.c_end = (nxt.t0 - nxt.c_on) if s.adjacent_next else s.t_end
        s.v_end = s.c_end - s.c_coda
        min_v = max(_ATTACK_MIN, _MIN_VOWEL * (s.t_end - s.t0))
        if s.v_end - s.t0 < min_v:
            limit = nxt.t0 if s.adjacent_next else s.t_end
            need = s.c_coda + (nxt.c_on if s.adjacent_next else 0.0)
            avail = limit - s.t0 - min_v
            f = max(_MIN_CONSONANT, avail / need) if need > 0 else 1.0
            f = min(f, 1.0)
            s.coda_scale = f
            s.c_coda *= f
            s.info['coda_d'] = [d * f for d in s.info['coda_d']]
            if s.adjacent_next:
                nxt.on_scale = f
                nxt.c_on *= f
                nxt.info['on_d'] = [d * f for d in nxt.info['on_d']]
                nxt.info['uv_lead'] *= f
                s.c_end = nxt.t0 - nxt.c_on
            s.v_end = s.c_end - s.c_coda
            if s.v_end - s.t0 < 0.02:
                label = '%s at %.2f s' % (note_name(s.notes[0].pitch + shift), s.t0)
                (short_cons if need > 0 else short_plain).append(label)
                s.v_end = s.t0 + 0.02
                s.c_end = s.v_end + s.c_coda
    _short_note_messages(tl, short_cons, short_plain)
    # ---- the pitch plan: one curve for the whole song (curve.py) ----------------------------
    vib_c, vib_r, vib_d = float(p['vibrato_cents']), float(p['vibrato_rate']), float(p['vibrato_delay'])
    glide = float(p['glide'])
    curve = _build_curve(syls, glide, vib_c, vib_r, vib_d)
    # ---- rendering ---------------------------------------------------------------------------
    segs: List[Any] = []
    outs: List[np.ndarray] = []
    layout: List[Tuple[int, int, bool, bool]] = []          # (start sample, Lt, voiced, clamped) per period
    layout_ok = [True]
    pos = 0                                                 # output samples so far
    prev_amp: Optional[float] = None
    volume = float(p['volume'])
    smooth = float(p['smoothness'])
    phones_tl: List[dict] = []

    def contour(unit: int, a: float, b: float, dur: float, amps: Tuple[float, float]
                ) -> Tuple[List[float], List[int], List[float]]:
        """F0 / amplitude points for a segment that starts at ``a`` and should end at ``b``
        (seconds) with duration ``dur``: the curve's exact hold (far-away points) where it is
        flat, otherwise its knots (at most 5 points, whole Hz as the engine stores them)."""
        return _segment_points(ctx, curve, a, max(b, a + 1.0 / sr), dur, amps)

    def fit(unit: int, start: int, t_end: float, name: str, lo_hi: Optional[Tuple[float, float]],
            amps: Tuple[float, float]) -> Any:
        """The segment of ``unit`` starting at sample ``start`` whose duration makes it end
        within a period of ``t_end`` (s), by the engine's own period layout (not rendered)."""
        a_s = start / float(sr)
        target_end = int(round(t_end * sr))
        want = max(1, target_end - start)
        d = want / float(sr)
        if lo_hi:
            d = min(max(d, lo_hi[0]), lo_hi[1])
        best = None
        for _ in range(6):
            dur = float(np.float32(max(d, 1e-4)))
            tt, ff, aa = contour(unit, a_s, t_end, dur, amps)
            seg = S.Segment(int(unit), dur, tt, ff, aa, name)
            got = ctx.predict_len(seg)
            err = got - want
            if best is None or abs(err) < abs(best[0]):
                best = (err, seg)
            if abs(err) <= 1 or got <= 0:
                break
            d = d * want / float(got)
            if lo_hi:
                d = min(max(d, lo_hi[0]), lo_hi[1])
        return best[1]

    def emit(unit: int, t_end: float, name: str, lo_hi: Optional[Tuple[float, float]], amps: Tuple[float, float]
             ) -> Tuple[int, int, Any]:
        """Render ``unit`` from the current position to ``t_end`` (s): its duration is fitted with
        the engine's own period layout so it ends within a period of ``t_end``. Returns (start,
        end, segment)."""
        nonlocal pos
        seg = fit(unit, pos, t_end, name, lo_hi, amps)
        y = ctx.syn.render_segment(seg)
        a = pos
        lay = ctx.layout(seg)
        if sum(q[0] for q in lay) == len(y):        # the back end's own layout (0x636710da); a variant
            q0 = pos                                 # with rate conversion changes the length: no stats
            for lt, voiced, clamp in lay:
                layout.append((q0, lt, voiced, clamp))
                q0 += lt
        else:
            layout_ok[0] = False
        pos += len(y)
        segs.append(seg)
        outs.append(y)
        return a, pos, seg

    def walk_pieces(unit: int, ends: List[float], name: str, seed: int) -> Optional[List[int]]:
        """Virtual units for a chain of sustain segments of ``unit`` that end at ``ends`` (s), the first starting
        here: ONE smooth walk over the unit (voiceforge.ms.smoothloop), cut where the segments are planned to
        meet. None when the walk has fewer frames than the chain has segments (it never has)."""
        from ..ms import smoothloop
        want = [max(1.0, ends[0] * sr - pos)] + [max(1.0, (b - a) * sr) for a, b in zip(ends, ends[1:])]
        walk = smoothloop.plan_walk(ctx.inv, unit, sum(want), smooth, seed, name)
        big = smoothloop.walk_cache(ctx.inv, ctx.syn.unit_cache(unit), walk)
        n = len(big.periods)
        if n < len(want):
            return None
        cum = np.cumsum([abs(q) for q in big.periods])
        edges, acc = [0], 0.0
        for w in want[:-1]:
            acc += w
            edges.append(int(np.searchsorted(cum, acc * cum[-1] / sum(want))) + 1)
        edges.append(n)
        for q in range(1, len(edges) - 1):              # every piece at least one frame
            edges[q] = min(max(edges[q], edges[q - 1] + 1), n - (len(edges) - 1 - q))
        ids = []
        for q in range(len(want)):
            piece = smoothloop.piece(big, edges[q], edges[q + 1])
            uid = ctx.syn.add_unit(piece)
            ctx.virtual[uid] = [int(v) for v in piece.periods]
            tl.walks[uid] = {'walk': walk, 'piece': (edges[q], edges[q + 1])}
            ids.append(uid)
        return ids

    def silence_to(t_end: float) -> None:
        nonlocal prev_amp, pos
        n = int(round(t_end * sr)) - pos
        if n > 0:
            seg = S.Segment.silence((n + 0.5) / float(sr))      # ftol(f32(dur) * sr) = n
            got = ctx.predict_len(seg)
            if got != n:
                seg = S.Segment.silence((n + 0.5 + (n - got)) / float(sr))
            y = ctx.syn.render_segment(seg)
            segs.append(seg)
            outs.append(y)
            pos += len(y)
            prev_amp = None

    def amp_pair(unit: int, note: Note) -> Tuple[float, float]:
        nonlocal prev_amp
        a = float(np.float32(ctx.default_amp(unit) * volume * (note.velocity / 100.0)))
        pair = (prev_amp if prev_amp is not None else a, a)
        prev_amp = a
        return pair

    def lo_hi_for(unit: int, d: float, f_low: float) -> Tuple[float, float]:
        mx = 0.95 * ctx.max_len(int(unit), max(1, int(math.floor(f_low)))) / sr
        return 0.2 * d, max(0.2 * d, mx)

    def phone_seg(rec: dict, phone: str, d: float, note: Note, t_target: float, note_index: int) -> None:
        u = rec.get('unit')
        if not u:
            return
        a_s = pos / float(sr)
        f_low, f_high = curve.span_range(a_s, max(a_s + 1e-3, t_target))
        if not ctx.reach_ok(int(u), f_low, f_high) and any(q > 0 for q in ctx.periods(int(u))):
            # a voiced consonant whose recorded periods cannot all reach the pitch: the same
            # neighbours at another word position, if one can
            alt = ctx.pick(rec.get('phone') or phone, rec.get('left') or 'SIL', rec.get('right') or 'SIL',
                           rec.get('wp') or '', 'both', f_low, f_high)
            if alt:
                u = alt
        a, b, _ = emit(int(u), t_target, phone, lo_hi_for(int(u), d, f_low), amp_pair(int(u), note))
        phones_tl.append({'phone': phone, 'start': a / sr, 'end': b / sr, 'note': note_index})

    total = len(syls)
    for i, s in enumerate(syls):
        if cancel is not None and cancel():
            raise VoiceForgeError('cancelled')
        if progress is not None:
            progress(i / float(total), 'syllable %d of %d' % (i + 1, total))
        f0s = s.info['f0']
        nuc_rec = s.info['nuc'][0]
        u_nat = nuc_rec.get('unit')
        sus_phone = ctx.sustain_phone(s.nucleus)
        left = s.onset[-1] if s.onset else (nuc_rec.get('left') or 'SIL')
        right = s.coda[0] if s.coda else (nuc_rec.get('right') or 'SIL')
        wp = nuc_rec.get('wp') or ''
        parts = s.info['parts']
        nxt_s = syls[i + 1] if i + 1 < len(syls) else None
        vowel_join_next = bool(nxt_s is not None and s.adjacent_next and not s.coda and not nxt_s.onset
                               and nxt_s.info.get('uv_lead', 0.0) <= 0.0)

        def plan_part(j: int, p_start: float) -> Tuple[List[Tuple[int, float, str]], float]:
            """(unit, wanted end time, role) list for the vowel part of note j, and its f_lo."""
            f0 = f0s[j]
            first, last = j == 0, j == len(parts) - 1
            p_end = s.v_end if last else parts[j + 1][0]
            # vowel straight into vowel with a glide: this note's units end where the glide starts
            # and the next note's first unit sings all of it, so this hold stays exact (a hold
            # followed by a bend in one segment cannot be, _segment_points)
            k = s.info['k'][j]
            if k + 1 < len(curve.notes) and curve.notes[k + 1].joined and (not last or vowel_join_next):
                g0, g1 = curve.glide_in(k + 1)
                if g1 > g0:
                    p_end = min(p_end, g0)
            span = p_end - p_start
            f_lo, f_hi = curve.span_range(p_start, max(p_end, p_start + 1e-3))
            f_low = max(1, int(math.floor(f_lo)))
            sus = ctx.sustain_unit(sus_phone, f0, f_lo, f_hi)
            plan: List[Tuple[int, float, str]] = []
            head = None
            if first:
                # the first unit was chosen with the timing (_choose_first): one natural unit
                # while it needs little stretching (the back end stretches unvoiced frames too, up
                # to 2x, which would draw out aspiration such as K's in "kle") and not under a
                # full vibrato cycle, else an attack keeping the vowel's real left context (the
                # transition out of the consonant); every period reaches the note
                fu, frole = s.info['first']
                if fu and not ctx.reach_ok(fu, f_lo, f_hi):
                    # (a replacement keeps the timing's promise: no unvoiced start if none was planned)
                    fu, frole = _choose_first(ctx, s, f_lo, f_hi, span, frole == 'nat',
                                              no_lead=s.info.get('uv_lead', 0.0) <= 0.0)
                if frole == 'nat' and fu and last and span * sr <= 0.92 * ctx.max_len(fu, f_low):
                    return [(fu, p_end, 'nat')], f_lo
                head = fu if (fu and frole == 'attack') else (
                    ctx.pick(sus_phone, left, sus_phone, wp, 'left', f_lo, f_hi, avoid='end') or sus)
            tail = None
            if last:
                # the release keeps the real right context; no unvoiced frame before its voicing ends
                tail = ctx.pick(s.nucleus, sus_phone, right, wp, 'right', f_lo, f_hi, avoid='start')
                if tail is None:
                    ok_nat = (u_nat and ctx.reach_ok(u_nat, f_lo, f_hi)
                              and not ctx.unvoiced_inside(u_nat, 'start'))
                    tail = sus if (s.nucleus == sus_phone or not ok_nat) else u_nat
            a_len = min(1.3 * ctx.dur_mean(head), 0.9 * ctx.max_len(head, f_low) / sr) if head else 0.0
            r_len = min(1.3 * ctx.dur_mean(tail), 0.9 * ctx.max_len(tail, f_low) / sr) if tail else 0.0
            if a_len + r_len >= span:
                tot = (a_len + r_len) or 1.0
                if head:
                    plan.append((head, p_start + span * a_len / tot, 'attack'))
                if tail:
                    plan.append((tail, p_end, 'release'))
                if not plan and sus:
                    plan = [(sus, p_end, 'sustain')]
                return plan, f_lo
            if head:
                plan.append((head, p_start + a_len, 'attack'))
            rem_start = p_start + a_len
            rem = span - a_len - r_len
            if sus is None:
                sus = head or tail or u_nat
            cap = 0.85 * ctx.max_len(sus, f_low) / sr
            if vib_c > 0:
                cap = min(cap, 1.0 / vib_r)              # at most one vibrato cycle per segment
            k_n = max(1, int(math.ceil(rem / max(cap, 1e-3))))
            for q in range(k_n):
                plan.append((sus, rem_start + rem * (q + 1) / k_n, 'sustain'))
            if tail:
                plan.append((tail, p_end, 'release'))
            return plan, f_lo

        # onset consonants: before the beat, on the pitch the curve has there; they end where the
        # vowel's unvoiced start (aspiration) begins, so its voicing starts on the beat. The
        # first vowel segment is fitted as it will be played (the back end repeats unvoiced
        # frames when it stretches a unit), twice, to find that start.
        lead_uv = s.info['uv_lead']
        if lead_uv > 0:
            for _ in range(2):
                p0 = s.t0 - lead_uv
                plan0, f_lo0 = plan_part(0, p0)
                if not plan0 or plan0[0][2] not in ('nat', 'attack'):
                    break
                u0, te0, _ = plan0[0]
                d0 = max(0.005, te0 - p0)
                trial = fit(int(u0), int(round(p0 * sr)), te0, s.nucleus, lo_hi_for(int(u0), d0, f_lo0),
                            (1.0, 1.0))
                # legato: the previous syllable already ends where it was planned to; after a rest
                # the onset may move into the silence (not past the previous sound)
                room = s.c_on if s.legato_prev else s.t0 - sum(s.info['on_d']) - pos / float(sr) - 0.005
                lead_uv = max(0.0, min(room, (ctx.voiced_offset(trial) or 0) / float(sr)))
        if not s.legato_prev:
            silence_to(s.t0 - lead_uv - sum(s.info['on_d']))
        t = s.t0 - lead_uv - sum(s.info['on_d'])
        for k, ph in enumerate(s.onset):
            d = s.info['on_d'][k]
            t += d
            phone_seg(s.info['on'][k], ph, d, s.notes[0], t, s.note_ids[0])
        # vowel, one part per note of the syllable
        v_start_sample = pos
        s.info['voiced_start'] = [None] * len(s.notes)
        s.info['units'] = []
        for j in range(len(parts)):
            note = s.notes[j]
            plan, f_lo = plan_part(j, pos / float(sr))
            pieces: Dict[int, int] = {}                 # plan index -> virtual unit (a piece of a smooth walk)
            for q, (unit, t_end, role) in enumerate(plan):
                if unit is None:
                    continue
                src = int(unit)
                if smooth > 0 and role == 'sustain' and q not in pieces:
                    run = [q]
                    while run[-1] + 1 < len(plan) and plan[run[-1] + 1][2] == 'sustain' and plan[run[-1] + 1][0] == unit:
                        run.append(run[-1] + 1)
                    if len(run) >= 2:
                        from ..ms.smoothloop import walk_seed
                        ids = walk_pieces(src, [plan[r][1] for r in run], s.nucleus, walk_seed(src, 16 * i + j))
                        if ids:
                            pieces.update(zip(run, ids))
                use = pieces.get(q, src)
                d = max(0.005, t_end - pos / float(sr))
                a_seg, _, seg = emit(use, t_end, s.nucleus, lo_hi_for(use, d, f_lo), amp_pair(src, note))
                s.info['units'].append((src, role))
                if s.info['voiced_start'][j] is None:
                    off = ctx.voiced_offset(seg)
                    if off is not None:
                        s.info['voiced_start'][j] = (a_seg + off) / float(sr)
        v_end_sample = pos
        phones_tl.append({'phone': s.nucleus, 'start': v_start_sample / sr, 'end': v_end_sample / sr,
                          'note': s.note_ids[0]})
        s.info['v_samples'] = (v_start_sample, v_end_sample)
        # coda consonants
        t = s.v_end
        for k, ph in enumerate(s.coda):
            d = s.info['coda_d'][k]
            t += d
            phone_seg(s.info['coda'][k], ph, d, s.notes[-1], t, s.note_ids[-1])
    silence_to(pos / float(sr) + float(p['tail']))
    if progress is not None:
        progress(1.0, 'done')
    y = np.concatenate(outs) if outs else np.zeros(0, np.float32)
    pcm = S.to_pcm16(y)
    _clip_report(tl, y, volume)
    tl.segments = segs
    tl.phones = sorted(phones_tl, key=lambda d: d['start'])
    _fill_notes(tl, syls, m, shift, a4, sr, lambda s: s.info['v_samples'], curve=curve)
    if layout_ok[0]:
        _layout_stats(tl, curve, layout, sr, rng)
    return pcm


def _vowel_context(ctx: '_MSContext', s: _Syl) -> Tuple[Optional[int], str, str, str, Any]:
    """(CART unit, sustain phone, left, right, word position) of a syllable's vowel."""
    nuc_rec = s.info['nuc'][0]
    left = s.onset[-1] if s.onset else (nuc_rec.get('left') or 'SIL')
    right = s.coda[0] if s.coda else (nuc_rec.get('right') or 'SIL')
    return nuc_rec.get('unit'), ctx.sustain_phone(s.nucleus), left, right, nuc_rec.get('wp') or ''


def _choose_first(ctx: '_MSContext', s: _Syl, f_lo: float, f_hi: float, span: float, allow_nat: bool,
                  no_lead: bool = False) -> Tuple[Optional[int], str]:
    """(unit, 'nat' | 'attack') that starts a syllable's vowel: one natural unit (both real
    neighbours) when the note is short enough for it, else an attack unit keeping the real left
    neighbour; every voiced period must reach ``f_lo``..``f_hi``; the attack has no unvoiced
    frame after its voicing starts; with ``no_lead`` neither starts with an unvoiced frame."""
    u_nat, sus_phone, left, right, wp = _vowel_context(ctx, s)
    f0 = s.info['f0'][0]
    sr = ctx.sr
    if len(s.notes) == 1 and allow_nat:
        nat = ctx.pick(s.nucleus, left, right, wp, 'both', f_lo, f_hi, avoid='lead' if no_lead else None)
        if nat and span * sr <= min(1.6 * ctx.nat_len(nat, f0),
                                    0.92 * ctx.max_len(nat, max(1, int(math.floor(f_lo))))):
            return nat, 'nat'
    avoid = ('end', 'lead') if no_lead else 'end'
    head = (ctx.pick(sus_phone, left, sus_phone, wp, 'left', f_lo, f_hi, avoid=avoid)
            or ctx.sustain_unit(sus_phone, f0, f_lo, f_hi))
    return head, 'attack'


def _short_note_messages(tl: SingTimeline, short_cons: List[str], short_plain: List[str]) -> None:
    """User messages for notes whose vowel cannot get 20 ms (one each, listing up to 6 notes)."""
    def lst(x: List[str]) -> str:
        return ', '.join(x[:6]) + (' ...' if len(x) > 6 else '')
    if short_cons:
        tl.messages.append('%d note(s) are too short for their consonants (%s): their vowel is held 20 ms and the '
                           'next note starts up to 20 ms late' % (len(short_cons), lst(short_cons)))
    if short_plain:
        tl.messages.append('%d note(s) are shorter than 20 ms (%s): each is sung 20 ms long and the next note '
                           'starts up to 20 ms late' % (len(short_plain), lst(short_plain)))


def _build_curve(syls: List[_Syl], glide: float, vib_c: float, vib_r: float, vib_d: float) -> PitchCurve:
    """The song's pitch plan (curve.py) from the planned syllables: one curve note per sung note;
    a note is joined to the previous one inside a melisma and across a legato join."""
    cn: List[CurveNote] = []
    for s in syls:
        s.info['k'] = []
        for j, (pa, pb) in enumerate(s.info['parts']):
            cn.append(CurveNote(start=s.t0 if j == 0 else pa, end=pb, hz=s.info['hz'][j],
                                joined=bool(j > 0 or s.legato_prev), switch=s.t0 - s.c_on))
            s.info['k'].append(len(cn) - 1)
    return PitchCurve(cn, glide, vib_c, vib_r, vib_d)


def _knots(ts: np.ndarray, vals: np.ndarray, fvals: np.ndarray, max_pts: int) -> List[int]:
    """Indices of at most ``max_pts`` knots (the two ends first, then greedily the sample worst
    approximated in cents) of the piecewise-linear F0 line through ``fvals`` at those knots."""
    idx = [0, len(ts) - 1]
    while len(idx) < max_pts:
        approx = np.interp(ts, ts[idx], fvals[idx])
        err = np.abs(1200.0 * np.log2(np.maximum(approx, 1e-3) / vals))
        q = int(np.argmax(err))
        if err[q] < 1.5 or q in idx:
            break
        idx = sorted(idx + [q])
    return idx


def _segment_points(ctx: '_MSContext', curve: PitchCurve, a: float, b: float, dur: float,
                    amps: Tuple[float, float]) -> Tuple[List[float], List[int], List[float]]:
    """F0 and amplitude points (segment fractions) for a segment covering ``a``..``b`` seconds
    with duration ``dur``; the back end evaluates the F0 line once per new period.

    * a plain hold over the whole segment: two far-away whole-Hz points whose line gives exactly
      the period ``round(sr / hz)`` (:meth:`_MSContext.flat_points`);
    * a glide or vibrato followed by a hold to the end: up to three knots of the moving part, then
      two far-away points on the same exact line. The back end's search (``while pos > t[j]: j++``)
      walks past the far point placed *before* the segment as soon as the moving part is over, so
      the hold is exact here too;
    * anything else (a hold that ends in a glide, vibrato): up to five whole-Hz knots."""
    a0, a1 = amps
    n = max(6, min(400, int(math.ceil((b - a) / 0.002)) + 1))
    sr = ctx.sr
    # the segment's periods start in [a, b). The back end reads F0 where a period starts; the
    # period should sound the pitch the curve has at its middle, so the curve is read half a
    # period later (a period straddling a beat takes the note it mostly belongs to)
    ts = np.linspace(a, max(a + 0.5 / sr, b - 0.5 / sr), n)
    te = ts + 0.5 / curve.at(ts)
    holds = curve.hold(te)
    head = float(holds[0])
    if head > 0:
        i = 0
        while i + 1 < n and holds[i + 1] == head:
            i += 1
        # a plain hold, or a hold whose change starts within its last period (the next segment,
        # which starts there, carries the change): the exact hold
        if i == n - 1 or b - float(ts[i + 1]) < 1.0 / head:
            t, f, _ = ctx.flat_points(head)
            return t, f, [a1, a1]
    vals = curve.at(te)
    best: Dict[float, int] = {}

    def fval(q: int) -> int:
        h = float(holds[q])
        if h > 0:
            if h not in best:
                best[h] = ctx.best_f0(h)
            return best[h]
        return max(1, int(round(float(vals[q]))))
    tail = float(holds[-1])
    i = n - 1
    if tail > 0:
        while i > 0 and holds[i - 1] == tail:
            i -= 1
    if tail > 0 and 0 < i < n - 1:
        fv = np.array([fval(q) for q in range(i + 1)], np.float64)
        ft, ff, f_eff = ctx.far_line(tail)
        fv[i] = int(round(f_eff))
        idx = _knots(ts[:i + 1], vals[:i + 1], fv, 3)
        tt = [(float(ts[q]) - a) / dur for q in idx] + ft
        fo = [int(fv[q]) for q in idx] + ff
        return tt, fo, [a0] + [a1] * (len(tt) - 1)
    fv = np.array([fval(q) for q in range(n)], np.float64)
    idx = _knots(ts, vals, fv, 5)
    tt = [(float(ts[q]) - a) / dur for q in idx]
    return tt, [int(fv[q]) for q in idx], [a0] + [a1] * (len(tt) - 1)


def _clip_report(tl: SingTimeline, y: np.ndarray, volume: float) -> None:
    """Peak (before the engine's final clip), the largest volume that does not clip, and a message
    when samples clip. The back end is linear in the segment amplitudes (a reverb variant clips
    inside, so there the value is an estimate)."""
    yf = np.asarray(y, np.float64)
    peak = float(np.max(np.abs(yf))) if len(yf) else 0.0
    tl.peak = round(peak / 32767.0, 4)
    tl.safe_volume = (math.floor(volume * 32767.0 / peak * 100.0) / 100.0) if peak > 0 else None
    n_clip = int(np.count_nonzero((yf > 32767.0) | (yf < -32768.0)))
    if n_clip:
        tl.messages.append('%d sample(s) clip at full scale (peak %.2f x full scale at volume %.2f); '
                           'volume=%.2f or lower avoids it' % (n_clip, peak / 32767.0, volume, tl.safe_volume))


def _layout_stats(tl: SingTimeline, curve: PitchCurve, layout: List[Tuple[int, int, bool, bool]], sr: int,
                  rng: dict) -> None:
    """Per note, from the back end's own period layout (0x636710da, no measurement): the number
    of voiced periods in its vowel, how many the [Ls/2, 2 Ls] rule clamped, and the largest
    difference (cents) between a period's pitch ``sr / Lt`` and the planned curve at its middle
    over the note's steady part (``steady_start``..``steady_end``)."""
    if not layout:
        return
    st = np.array([q[0] for q in layout], np.float64) / sr
    lt = np.array([q[1] for q in layout], np.float64)
    vo = np.array([q[2] for q in layout], bool)
    cl = np.array([q[3] for q in layout], bool)
    with np.errstate(divide='ignore', invalid='ignore'):
        err = 1200.0 * np.log2((sr / np.maximum(lt, 1.0)) / curve.at(st + 0.5 * lt / sr))   # at its middle
    bad: List[str] = []
    n_bad = 0
    for n in tl.notes:
        sel = vo & (st >= n['vowel_start'] - 1e-9) & (st < n['vowel_end'])
        nv = int(np.count_nonzero(sel))
        nc = int(np.count_nonzero(sel & cl))
        n['periods'] = nv
        n['clamped_periods'] = nc
        n['clamped'] = round(nc / float(nv), 3) if nv else 0.0
        mid_t = st + 0.5 * lt / sr                    # periods that start in the steady part (not the
        sel_s = vo & (st >= n['steady_start']) & (mid_t < n['steady_end'])     # glide's last one)
        n['period_cents_max'] = round(float(np.max(np.abs(err[sel_s]))), 1) if np.any(sel_s) else None
        if nc:
            n_bad += nc
            in_range = rng['low'] <= n['pitch'] <= rng['high']
            bad.append('%s%s (%s) at %.2f s' % (n['name'], '' if in_range else '*', n.get('syllable') or 'ah',
                                                 n['start']))
    if bad:
        tl.messages.append('the back end clamped %d vowel period(s) of %d note(s) (it keeps each period within '
                           'half/double the recorded one; * = outside the comfortable range): %s%s'
                           % (n_bad, len(bad), ', '.join(bad[:8]), ' ...' if len(bad) > 8 else ''))


def _fill_notes(tl: SingTimeline, syls: List[_Syl], m: Melody, shift: int, a4: float, sr: int,
                vowel_span: Callable[[_Syl], Tuple[int, int]], curve: Optional[PitchCurve] = None) -> None:
    notes: List[dict] = []
    words: List[dict] = []
    k = 0
    for si, s in enumerate(syls):
        va, vb = vowel_span(s)
        parts = s.info['parts']
        for j, n in enumerate(s.notes):
            pa, pb = parts[j]
            vs = va / sr if j == 0 else pa
            ve = (parts[j + 1][0] if j + 1 < len(parts) else vb / sr)
            # the steady pitch: after the glide into the note and its first voiced period, before
            # the glide out of it
            ss, se = vs, ve
            if curve is not None:
                g0, g1 = curve.steady(k)
                ss, se = max(vs, g0), min(ve, g1)
            vz = (s.info.get('voiced_start') or [None] * len(s.notes))[j]
            if vz is not None and vz < se:
                ss = max(ss, vz)
            if j > 0 or (s.legato_prev and not s.onset):
                vz = pa                        # straight out of the previous vowel: the voice never stops
            notes.append({'index': s.note_ids[j], 'pitch': n.pitch + shift, 'name': note_name(n.pitch + shift),
                          'target_hz': midi_to_hz(n.pitch + shift, a4), 'start': pa, 'end': pb,
                          'vowel_start': vs, 'vowel_end': ve, 'syllable': n.syllable,
                          'word_index': s.word_index, 'melisma': bool(j > 0 or n.melisma),
                          'joined': bool(j > 0 or s.legato_prev),
                          'onset_phones': list(s.onset) if j == 0 else [],
                          'voicing_start': vz if vz is not None else vs,
                          'clamped': 0.0, 'steady_start': ss, 'steady_end': max(ss, se)})
            k += 1
        start = min([ph['start'] for ph in tl.phones if ph['note'] in s.note_ids] or [va / sr])
        end = max([ph['end'] for ph in tl.phones if ph['note'] in s.note_ids] or [vb / sr])
        same_word = si > 0 and s.word_index >= 0 and syls[si - 1].word_index == s.word_index and words
        if same_word:
            words[-1]['end'] = max(words[-1]['end'], end)
        else:
            words.append({'text': s.word or (s.notes[0].syllable or 'ah'), 'start': start, 'end': end})
    tl.notes = notes
    tl.words = words


# =============================================================================================
# L&H engines (and any voice): PSOLA
# =============================================================================================
def _lh_natural_hz(s: Singer) -> float:
    cv = s.character
    if s.kind == 'truvoice':
        try:
            from ..tv import backend as tvb
            be = tvb.get_backend()
            _, st = be.make_dll(cv)
            return float(st['params']['base_pitch']) * 2.0 ** (float(getattr(cv, 'pitch_semitones', 0.0)) / 12.0)
        except Exception as e:              # engine missing: a typical value per gender
            log.debug('TruVoice base pitch unknown (%s)', e)
        return 110.0 if 'female' not in str(cv.voice).lower() else 200.0
    if s.kind == 'tts3000':
        base = 200.0 if 'female' in str(cv.voice).lower() else 110.0
        return base * 2.0 ** (float(getattr(cv, 'pitch_semitones', 0.0)) / 12.0)
    return 110.0


#: words spoken by the L&H engines, kept for the next render (key: singer, word, pitch, speed)
_WORD_AUDIO: Dict[Tuple[Any, ...], Tuple[np.ndarray, int]] = {}
_WORD_AUDIO_MAX = 4000


def _word_key(s: Singer, word: str, pitch_hz: float, speed: float) -> Tuple[Any, ...]:
    cv = s.character
    fields = ('voice', 'pitch_semitones', 'speed', 'formant_shift', 'breathiness', 'params', 'effect', 'extreme')
    who = json.dumps({f: getattr(cv, f, None) for f in fields}, sort_keys=True, default=str)
    return (s.kind, who, word, int(round(pitch_hz)), round(float(speed), 3))


def _speak_words(s: Singer, words: List[str], pitch_hz: float, speed: float, messages: List[str]
                 ) -> Dict[str, Tuple[np.ndarray, int]]:
    """Audio of each distinct word, spoken by the singer's engine (batched where possible). A word spoken
    before at the same pitch and speed comes from memory (a song's words are spoken once, not per render)."""
    uniq = list(dict.fromkeys(w for w in words if w))
    out: Dict[str, Tuple[np.ndarray, int]] = {}
    for w in uniq:
        got = _WORD_AUDIO.get(_word_key(s, w, pitch_hz, speed))
        if got is not None:
            out[w] = got
    todo = [w for w in uniq if w not in out]
    if todo:
        new = _speak_new_words(s, todo, pitch_hz, speed, messages)
        if len(_WORD_AUDIO) + len(new) > _WORD_AUDIO_MAX:
            _WORD_AUDIO.clear()
        for w, a in new.items():
            _WORD_AUDIO[_word_key(s, w, pitch_hz, speed)] = a
        out.update(new)
    return out


def _speak_new_words(s: Singer, uniq: List[str], pitch_hz: float, speed: float, messages: List[str]
                     ) -> Dict[str, Tuple[np.ndarray, int]]:
    """Audio of each word, spoken by the singer's engine now (batched where possible)."""
    out: Dict[str, Tuple[np.ndarray, int]] = {}
    if not uniq:
        return out
    if s.kind == 'truvoice':
        try:
            from ..tv import backend as tvb
            from ..tv import render as tvr
            be = tvb.get_backend()
            tv, st = be.make_dll(s.character)
            sep = ' \\Pau=700\\ '
            r = tvr.render_result(sep.join(uniq), mode=st['mode_index'], dll=tv,
                                  pitch=int(min(400, max(50, round(pitch_hz)))),
                                  speed=int(min(250, max(50, round(st['params']['base_speed'] * speed)))),
                                  events=True)
            pos = [e for e in (r.events or {}).get('events', []) if e.get('type') == 'WordPosition']
            spans = dsp.split_on_silence(r.pcm, r.rate, len(uniq), min_gap=0.3)
            if spans is not None:
                for w, (a, b) in zip(uniq, spans):
                    out[w] = (np.asarray(r.pcm[a:b], np.int16), r.rate)
                return out
            messages.append('TruVoice batch could not be split (%d word events); rendering word by word' % len(pos))
        except Exception as e:              # fall back to the backend's plain preview per word
            log.info('TruVoice batch render failed (%s); word by word', e)
    from .. import character as C
    be = C.get_backend(s.kind)
    cv = s.character
    if s.kind == 'tts3000':
        try:
            # speak slower and nearer the melody's pitch: less stretching and shifting to do
            nat = _lh_natural_hz(s)
            st = float(min(12.0, max(-12.0, cv.pitch_semitones + 12.0 * math.log2(pitch_hz / nat))))
            cv = cv.copy(speed=float(min(2.0, max(0.5, cv.speed * speed))), pitch_semitones=round(st, 1))
        except Exception as e:              # keep the character as given
            log.debug('TTS3000 source settings unchanged: %s', e)
        try:
            pcm, rate = be.preview(cv, ' . '.join(uniq) + ' .')
            spans = dsp.split_on_silence(pcm, rate, len(uniq), min_gap=0.15)
            if spans is not None:
                for w, (a, b) in zip(uniq, spans):
                    out[w] = (np.asarray(pcm[a:b], np.int16), rate)
                return out
        except EngineError:
            raise
        except Exception as e:
            log.info('TTS3000 batch render failed (%s); word by word', e)
    for w in uniq:
        pcm, rate = be.preview(cv, w)
        out[w] = (np.asarray(dsp.trim_silence(np.asarray(pcm, np.int16), rate), np.int16), rate)
    return out


def _ms_speak_words(voice: Any, words: List[str]) -> Dict[str, Tuple[np.ndarray, int]]:
    from ..ms import pipeline
    out = {}
    for w in dict.fromkeys(words):
        pcm, rate = pipeline.speak(voice, w)
        out[w] = (np.asarray(dsp.trim_silence(np.asarray(pcm, np.int16), rate), np.int16), rate)
    return out


_REL_DUR = {'vowel': 1.0, 'son': 0.6, 'cons': 0.55}


def _phone_weight(ph: str) -> float:
    if is_vowel(ph):
        return _REL_DUR['vowel']
    return _REL_DUR['son'] if ph.rstrip('012') in ('M', 'N', 'NG', 'L', 'R', 'W', 'Y') else _REL_DUR['cons']


def _syllable_cuts(x: np.ndarray, sr: int, sylls: List[List[str]]) -> List[int]:
    """Sample positions splitting a spoken word into its syllables: near the boundary predicted
    from relative phone lengths, at the lowest energy within +-35 % of a syllable."""
    n = len(sylls)
    if n <= 1:
        return []
    w = [sum(_phone_weight(p) for p in s) or 1.0 for s in sylls]
    tot = sum(w)
    e = dsp.frame_energy_db(x, sr, 0.005)
    hop = max(1, int(round(0.005 * sr)))
    cuts = []
    acc = 0.0
    last = 0
    for k in range(n - 1):
        acc += w[k]
        guess = acc / tot * len(e)
        span = 0.35 * min(w[k], w[k + 1]) / tot * len(e)
        a = int(max(last + 1, guess - span))
        b = int(min(len(e) - 1, guess + span))
        if b <= a:
            c = int(guess)
        else:
            c = a + int(np.argmin(e[a:b]))
        cuts.append(c * hop)
        last = c
    return cuts


def _vowel_region(x: np.ndarray, sr: int, t: np.ndarray, f0: np.ndarray, onset: bool = True,
                  coda: bool = True) -> Tuple[int, int]:
    """(start, end) samples of the syllable nucleus: the longest voiced run within 15 dB of the
    loudest frame (the middle half when nothing is voiced). Without ``onset`` consonants, or
    when the last one is unvoiced (``onset='unvoiced'``: P T K F S ...), the nucleus starts
    where that run's voicing starts (voiced frames within 35 dB of the loudest one, walking
    back), so a vowel's soft attack is not mistaken for a consonant; without ``coda``
    consonants it likewise ends where the voicing ends."""
    n = len(x)
    if n == 0:
        return 0, 0
    hop = 0.005
    e = dsp.frame_energy_db(x, sr, hop)
    vo = np.zeros(len(e), bool)
    for i in range(len(e)):
        tc = (i + 0.5) * hop
        k = int(np.clip(np.searchsorted(t, tc), 0, max(0, len(t) - 1))) if len(t) else 0
        vo[i] = bool(len(f0) and f0[k] > 0) and e[i] > e.max() - 15.0
    best = (0, 0)
    i = 0
    while i < len(vo):
        if vo[i]:
            j = i
            while j < len(vo) and vo[j]:
                j += 1
            if j - i > best[1] - best[0]:
                best = (i, j)
            i = j
        else:
            i += 1
    if best[1] - best[0] < 2:
        return n // 4, 3 * n // 4
    a, b = best

    def voiced(i: int) -> bool:
        k = int(np.clip(np.searchsorted(t, (i + 0.5) * hop), 0, max(0, len(t) - 1))) if len(t) else 0
        return bool(len(f0) and f0[k] > 0 and e[i] > e.max() - 35.0)
    if not onset or onset == 'unvoiced':
        while a > 0 and voiced(a - 1):
            a -= 1
    if not coda:
        while b < len(e) and voiced(b):
            b += 1
    h = int(round(hop * sr))
    return a * h, min(n, b * h)


def _off_plan(y: np.ndarray, sr: int, target: Callable[[float], float], a: float, b: float) -> float:
    """Share of the voiced 10 ms frames of ``y[a:b]`` (a sung vowel) more than 50 cents from
    ``target(sample)``: 0 when it follows the plan."""
    a, b = int(max(0, a)), int(min(len(y), b))
    if b - a < int(0.05 * sr):
        return 0.0
    t, f = dsp.f0_track(y[a:b], sr, fmin=40.0, fmax=700.0, hop_s=0.01)
    v = f > 0
    if not np.any(v):
        return 0.0
    want = np.array([target(a + q * sr) for q in t[v]])
    return float(np.mean(np.abs(1200.0 * np.log2(f[v] / want)) > 50.0))


def _mapped_f0(f0t: Tuple[np.ndarray, np.ndarray], sr: int, n_out: int, k_out: Sequence[float],
               k_in: Sequence[float], v_a: float, v_b: float, hop: float = 0.005,
               spoken_hz: Optional[float] = None) -> Tuple[np.ndarray, np.ndarray]:
    """The source syllable's own F0 track carried through the time map onto the stretched
    output (``hop`` frames): what the effects PSOLA should treat as voiced. Inside the vowel
    (output samples ``v_a``..``v_b``) unvoiced gaps between voiced frames are filled, so a
    vowel stretched far past its spoken length is shifted all the way to its end; a vowel in
    which the tracker found nothing voiced at all (a weak unstressed one) is taken as voiced
    at ``spoken_hz``, the pitch the engine was asked to speak at, so it is shifted too."""
    t_src, f_src = (np.asarray(a, np.float64) for a in f0t)
    t_o = np.arange(0.0, n_out / float(sr) + hop, hop)
    pos_in = np.interp(t_o * sr, k_out, k_in) / float(sr)
    if not len(t_src):
        return t_o, np.zeros(len(t_o))
    k = np.clip(np.searchsorted(t_src, pos_in), 0, len(t_src) - 1)
    f = f_src[k].copy()
    inside = (t_o * sr >= v_a) & (t_o * sr < v_b)
    vi = np.nonzero(inside & (f > 0))[0]
    if len(vi):
        fill = inside & (f <= 0)
        f[fill] = np.interp(t_o[fill], t_o[vi], f[vi])
    elif spoken_hz:
        sv = f_src[f_src > 0]
        f[inside] = float(np.median(sv)) if len(sv) else float(spoken_hz)
    # short drop-outs (< 50 ms) between voiced frames anywhere in the syllable (a nasal or an R
    # the tracker lost for a moment): voiced too, so they are moved to the note as well
    vi = np.nonzero(f > 0)[0]
    for q0, q1 in zip(vi[:-1], vi[1:]):
        if 1 < q1 - q0 and (t_o[q1] - t_o[q0]) < 0.05:
            f[q0 + 1:q1] = np.interp(t_o[q0 + 1:q1], [t_o[q0], t_o[q1]], [f[q0], f[q1]])
    return t_o, f


def _lh_render(s: Singer, m: Melody, p: Dict[str, Any], tl: SingTimeline) -> Tuple[np.ndarray, int]:
    """The 'psola' path (module docstring)."""
    syls = _syllables(m, p['vowel'])
    a4 = float(p['a4'])
    progress: Optional[Callable] = p.get('progress')
    cancel: Optional[Callable] = p.get('cancel')
    # transposition: around the singer's natural pitch
    if s.kind == 'ms':
        rng = voice_range(s.ms_voice)
    else:
        rng = voice_range(s)
    shift = choose_transpose(m, rng['low_hz'], rng['high_hz'], midi_to_hz(rng['sweet']), p['transpose'], a4)
    tl.transpose = shift
    if shift:
        tl.messages.append('melody transposed by %+d semitones to fit %s' % (shift, tl.voice))
    for x in syls:
        x.info['hz'] = [midi_to_hz(n.pitch + shift, a4) for n in x.notes]
    # words to speak: group syllables by word
    groups: List[List[int]] = []
    for i, x in enumerate(syls):
        if groups and x.word_index >= 0 and syls[groups[-1][-1]].word_index == x.word_index:
            groups[-1].append(i)
        else:
            groups.append([i])
    texts = []
    for g in groups:
        x = syls[g[0]]
        if x.word:
            texts.append(_speakable(x.word))
        else:
            texts.append(_vowel_word(x.nucleus))
    med = float(p.get('source_hz') or np.median([h for x in syls for h in x.info['hz']]))
    speed = float(p.get('source_speed') or 0.8)
    if progress is not None:
        progress(0.02, 'speaking the words')
    if s.kind == 'ms':
        audio = _ms_speak_words(s.ms_voice, texts)
    else:
        audio = _speak_words(s, texts, med, speed, tl.messages)
    sr = next(iter(audio.values()))[1]
    use_fx = dsp.fx_available()
    tl.messages.append('pitch shifting with %s' % ('voiceforge.fx.psola' if use_fx else
                                                    'the built-in TD-PSOLA (voiceforge.fx not available)'))
    # cut syllables, analyse
    cs = float(p['consonant_scale'])
    for gi, g in enumerate(groups):
        x_word, _ = audio[texts[gi]]
        xw = np.asarray(x_word, np.float64)
        sy_ph = [syls[i].onset + [syls[i].nucleus] + syls[i].coda for i in g]
        cuts = _syllable_cuts(xw, sr, sy_ph)
        bounds = [0] + cuts + [len(xw)]
        for k, i in enumerate(g):
            seg = xw[bounds[k]:bounds[k + 1]]
            t, f0 = dsp.f0_track(seg, sr, fmin=50.0, fmax=600.0)
            x = syls[i]
            # a syllable without onset consonants starts its vowel where its voicing starts (the
            # soft attack belongs on the beat, not before it); one without coda consonants sings
            # its vowel to the end of the voicing and keeps at most 60 ms of the spoken word's
            # breathy fade (none in a legato join, below)
            ons: Any = bool(x.onset)
            if x.onset and x.onset[-1].rstrip('012') not in _VOICED_CONSONANTS:
                ons = 'unvoiced'
            va, vb = _vowel_region(seg, sr, t, f0, onset=ons, coda=bool(x.coda))
            keep = len(seg) - vb if x.coda else min(len(seg) - vb, int(0.06 * sr))
            x.info.update(src=seg, f0t=(t, f0), va=va, vb=vb, in_end=vb + keep)
            x.c_on = va / sr * cs if x.onset else 0.0          # (no onset: what precedes the voicing is dropped)
            x.c_coda = keep / sr * cs
    lead = max(float(p['lead_in']), syls[0].c_on + 0.03)
    for x in syls:
        x.t0 = lead + m.beat_to_seconds(x.notes[0].start)
        x.t_end = lead + m.beat_to_seconds(x.notes[-1].end)
        x.info['parts'] = [(lead + m.beat_to_seconds(n.start), lead + m.beat_to_seconds(n.end)) for n in x.notes]
    for i, x in enumerate(syls):
        nxt = syls[i + 1] if i + 1 < len(syls) else None
        # the same legato rule as the 'exact' path: the next syllable's sound starts within 30 ms
        x.adjacent_next = nxt is not None and (nxt.t0 - nxt.c_on) - x.t_end < 0.03
        if nxt is not None:
            nxt.legato_prev = x.adjacent_next
        if x.adjacent_next and not x.coda:            # legato: the vowel runs on into the next syllable
            x.c_coda = 0.0
            x.info['in_end'] = x.info['vb']
        x.c_end = (nxt.t0 - nxt.c_on) if x.adjacent_next else x.t_end
        x.v_end = x.c_end - x.c_coda
        min_v = max(_ATTACK_MIN, _MIN_VOWEL * (x.t_end - x.t0))
        if x.v_end - x.t0 < min_v:
            limit = nxt.t0 if x.adjacent_next else x.t_end
            need = x.c_coda + (nxt.c_on if x.adjacent_next else 0.0)
            f = min(1.0, max(_MIN_CONSONANT, (limit - x.t0 - min_v) / need)) if need > 0 else 1.0
            x.c_coda *= f
            x.coda_scale = f
            if x.adjacent_next:
                nxt.c_on *= f
                nxt.on_scale = f
                x.c_end = nxt.t0 - nxt.c_on
            x.v_end = max(x.t0 + 0.02, x.c_end - x.c_coda)
    vib_c, vib_r, vib_d = float(p['vibrato_cents']), float(p['vibrato_rate']), float(p['vibrato_delay'])
    glide = float(p['glide'])
    curve = _build_curve(syls, glide, vib_c, vib_r, vib_d)
    volume = float(p['volume'])
    ov = int(round(_XFADE * sr))                  # legato joins cross-fade instead of dipping
    total = syls[-1].c_end + float(p['tail'])
    out = np.zeros(int(round(total * sr)) + sr)
    phones_tl: List[dict] = []
    n_fallback = 0
    for i, x in enumerate(syls):
        if cancel is not None and cancel():
            raise VoiceForgeError('cancelled')
        if progress is not None:
            progress(0.1 + 0.9 * i / len(syls), 'syllable %d of %d' % (i + 1, len(syls)))
        seg, va, vb = x.info['src'], x.info['va'], x.info['vb']
        on_out = x.c_on
        v_out = x.v_end - x.t0
        coda_out = x.c_end - x.v_end
        start = x.t0 - on_out
        ext = ov if x.adjacent_next else 0
        n_out = int(round((on_out + v_out + coda_out) * sr)) + ext
        in_end = int(x.info['in_end'])
        # time map (output sample -> input sample): onset consonants at their spoken length, the
        # vowel stretched to the note, the coda (or kept fade) at its spoken length
        if on_out * sr >= 1.0:
            k_out, k_in = [0.0, on_out * sr], [0.0, float(va)]
        else:
            k_out, k_in = [0.0], [float(va)]
        if in_end > vb and coda_out * sr >= 1.0:
            k_out += [(on_out + v_out) * sr, float(n_out)]
            k_in += [float(vb), float(in_end)]
        else:                                          # no tail: the vowel fills the rest (and the cross-fade)
            k_out += [float(n_out)]
            k_in += [float(vb)]

        def target(pos: float, start: float = start) -> float:
            # read where the period that starts here has its middle (as on the 'exact' path)
            t = start + pos / sr
            return float(curve.at(t + 0.5 / curve.at(t)))
        marks = dsp.pitch_marks(seg, sr, *x.info['f0t'])
        y = None
        if use_fx:
            stretched = dsp.psola(seg, sr, n_out, k_out, k_in, None, marks)
            y = dsp.fx_psola(stretched, sr, target,
                             f0_in=_mapped_f0(x.info['f0t'], sr, n_out, k_out, k_in, on_out * sr,
                                              (on_out + v_out) * sr, spoken_hz=med))
            if y is not None:
                # far-stretched vowels can slip back to the spoken pitch in the effects PSOLA:
                # then the built-in one does this syllable, whichever follows the plan better
                bad = _off_plan(y, sr, target, on_out * sr, (on_out + v_out) * sr)
                if bad > 0.1:
                    y2 = dsp.psola(seg, sr, n_out, k_out, k_in, target, marks)
                    if _off_plan(y2, sr, target, on_out * sr, (on_out + v_out) * sr) < bad:
                        y = y2
                        n_fallback += 1
        if y is None:
            y = dsp.psola(seg, sr, n_out, k_out, k_in, target, marks)
        # keep the spoken vowel's loudness
        src_v = seg[va:vb]
        out_v = y[int(on_out * sr):int((on_out + v_out) * sr)]
        if len(src_v) and len(out_v):
            rs, ro = np.sqrt(np.mean(src_v ** 2)), np.sqrt(np.mean(out_v ** 2))
            if ro > 1e-6:
                y = y * min(4.0, rs / ro)
        f_in = ov if x.legato_prev else int(0.004 * sr)
        f_out = ov if x.adjacent_next else int(0.006 * sr)
        y = dsp.fade(y, f_in, f_out) * volume * (x.notes[0].velocity / 100.0)
        a = int(round(start * sr))
        if a < 0:
            y = y[-a:]
            a = 0
        b = min(len(out), a + len(y))
        out[a:b] += y[:b - a]
        # timeline
        t_on0 = start
        for k, ph in enumerate(x.onset):
            d = on_out / max(1, len(x.onset))
            phones_tl.append({'phone': ph, 'start': t_on0 + k * d, 'end': t_on0 + (k + 1) * d, 'note': x.note_ids[0]})
        phones_tl.append({'phone': x.nucleus, 'start': x.t0, 'end': x.v_end, 'note': x.note_ids[0]})
        for k, ph in enumerate(x.coda):
            d = coda_out / max(1, len(x.coda))
            phones_tl.append({'phone': ph, 'start': x.v_end + k * d, 'end': x.v_end + (k + 1) * d,
                              'note': x.note_ids[-1]})
        x.info['v_samples'] = (int(round(x.t0 * sr)), int(round(x.v_end * sr)))
    if n_fallback:
        tl.messages.append('%d syllable(s) used the built-in PSOLA where voiceforge.fx.psola strayed from the '
                           'note' % n_fallback)
    out = out[:int(round(total * sr))]
    fixed = p.get('fixed_gain')
    if fixed is not None:
        out *= float(fixed)
    peak = float(np.max(np.abs(out))) if len(out) else 0.0
    tl.peak = round(peak / 32767.0, 4)
    if fixed is not None:
        if peak > 32767.0:
            tl.messages.append('%d sample(s) clip at full scale' % int(np.sum(np.abs(out) > 32767.0)))
    elif peak > 32000.0:                     # PSOLA overlap can exceed full scale: scale, never clip
        out *= 32000.0 / peak
        tl.messages.append('output scaled by %.1f dB to avoid clipping' % (20 * math.log10(32000.0 / peak)))
    pcm = np.clip(np.round(out), -32768, 32767).astype(np.int16)
    if progress is not None:
        progress(1.0, 'done')
    tl.phones = sorted(phones_tl, key=lambda d: d['start'])
    _fill_notes(tl, syls, m, shift, a4, sr, lambda x: x.info['v_samples'], curve=curve)
    return pcm, sr


# =============================================================================================
# Wave Synth voices
# =============================================================================================
_WS_READERS: Dict[str, Any] = {}
_WS_LEVELS: Dict[str, dict] = {}
#: a diphthong is held on its first vowel and moves to the second over this long at the end of its note
_WS_DIPHTHONG_END = 0.14
#: the phone line's rate (the reader's): times are kept in samples at it
_WS_LINE_RATE = 22050
_WS_SEED = 7
#: the sung line a Wave Synth voice's loudness is measured on ("so let's sing a little song")
_WS_LEVEL_LINE = (('', 0.05), ('S', 0.10), ('OW1', 0.35), ('L', 0.06), ('EH1', 0.28), ('T', 0.07), ('S', 0.10),
                  ('S', 0.08), ('IH1', 0.32), ('NG', 0.06), ('AH0', 0.14), ('L', 0.06), ('IH1', 0.25), ('T', 0.06),
                  ('AH0', 0.10), ('L', 0.06), ('S', 0.10), ('AO1', 0.45), ('NG', 0.08), ('', 0.1))


def _ws_reader(name: str) -> Any:
    """The Microsoft voice that reads for a Wave Synth voice (it sets the consonants' lengths), loaded once."""
    key = str(name or 'sam').lower()
    v = _WS_READERS.get(key)
    if v is None:
        from ..ms.pipeline import resolve_voice
        v, _ = resolve_voice(key)
        _WS_READERS[key] = v
    return v


def ws_settings(voice: dict) -> dict:
    """The Wave Synth engine settings a sung line uses: the voice's, with the melody as the pitch (no own pitch
    or intonation), the buzz as loud on every note, normal speed, and the singing controls' vibrato instead of the
    voice's vibrato tool."""
    from .. import wavesynth as W
    st = W.to_engine(W.validate(voice))
    st['pitch_absolute'] = True
    st['steady_source'] = True
    st['speed'] = 1.0
    for k in ('vibrato', 'vibrato_rate', 'vibrato_delay'):
        st.pop(k, None)
    return st


def ws_levels(st: dict) -> dict:
    """The fixed loudness of a Wave Synth singer (engine ``levels``, see
    :func:`voiceforge.wavesynth.engine.render_settings`): measured once on a short sung line ("la la la" around
    the voice's own pitch, with the hissing and stopping consonants a song has), so every phrase of a song is
    as loud as every other."""
    from ..wavesynth.engine import render_settings
    from ..wavesynth.line import PhoneLine
    key = json.dumps(st, sort_keys=True, default=str)
    lv = _WS_LEVELS.get(key)
    if lv is None:
        f = float(st.get('pitch') or 110.0) * 2.0 ** (4 / 12.0)      # the voice's sweet spot (voice_range)
        line = PhoneLine.from_phones(_WS_LEVEL_LINE, rate=_WS_LINE_RATE,
                                     f0=([0.0, 1.0, 1.05, 2.0, 2.05, 3.0], [f, f, f * 1.12, f * 1.12, f * 0.89, f]))
        lv = {}
        render_settings(line, st, _WS_SEED, levels=lv)
        _WS_LEVELS[key] = lv
    return dict(lv)


def _ws_render(sg: Singer, m: Melody, p: Dict[str, Any], tl: SingTimeline) -> Tuple[np.ndarray, int]:
    """The 'wavesynth' path (module docstring)."""
    from .. import wavesynth as W
    from ..wavesynth.engine import render_settings
    from ..wavesynth.line import F0_STEP, LinePhone, LineWord, PhoneLine
    from ..wavesynth.phones import phone_info
    voice = W.validate(sg.ws_voice)
    syls = _syllables(m, p['vowel'])
    a4 = float(p['a4'])
    progress: Optional[Callable] = p.get('progress')
    cancel: Optional[Callable] = p.get('cancel')
    rng = voice_range(sg)
    shift = choose_transpose(m, rng['low_hz'], rng['high_hz'], midi_to_hz(rng['sweet']), p['transpose'], a4)
    tl.transpose = shift
    if shift:
        tl.messages.append('melody transposed by %+d semitones to fit %s' % (shift, tl.voice))
    for x in syls:
        x.info['hz'] = [midi_to_hz(n.pitch + shift, a4) for n in x.notes]
    # ---- the consonants' lengths: the reader's (its units' mean lengths in context, as the 'exact' path) -----
    reader = _ws_reader(voice['reader'])
    known = set(reader.phones.names)
    for x in syls:
        drop = [ph for ph in x.onset + x.coda if ph not in known or not phone_info(ph)[1]]
        if drop:
            tl.messages.append('phones %s are not known; left out' % ' '.join(drop))
            x.onset = [ph for ph in x.onset if ph not in drop]
            x.coda = [ph for ph in x.coda if ph not in drop]
    toks: List[str] = ['#', 'SIL', '#']
    roles: List[Tuple[int, str, int]] = [(-1, 'sil', 0)]
    for i, x in enumerate(syls):
        prev = syls[i - 1] if i else None
        if prev is not None and m.beat_to_seconds(x.notes[0].start) - m.beat_to_seconds(prev.notes[-1].end) > 0.08:
            toks += ['SIL', '#']
            roles.append((-1, 'sil', 0))
        elif prev is not None and (x.word_index < 0 or x.word_index != prev.word_index):
            toks.append('#')
        for k, ph in enumerate(x.onset):
            toks.append(ph)
            roles.append((i, 'on', k))
        toks.append(x.nucleus if x.nucleus in known else p['vowel'])
        roles.append((i, 'nuc', 0))
        for k, ph in enumerate(x.coda):
            toks.append(ph)
            roles.append((i, 'coda', k))
    toks += ['#', 'SIL', '#']
    roles.append((-1, 'sil', 0))
    recs = reader.phones_to_units(toks, use_altunits=False)
    if len(recs) != len(roles):
        raise VoiceForgeError('internal: %d unit records for %d phones' % (len(recs), len(roles)))
    for (i, role, k), r in zip(roles, recs):
        if i >= 0:
            syls[i].info.setdefault(role, {})[k] = r
    cs = float(p['consonant_scale'])

    def cdur(rec: dict) -> float:
        return min(0.25, (rec.get('dur_mean_ms') or 80.0) / 1000.0) * cs
    for x in syls:
        x.info['on_d'] = [cdur(x.info['on'][k]) for k in range(len(x.onset))]
        x.info['coda_d'] = [cdur(x.info['coda'][k]) for k in range(len(x.coda))]
        x.c_on = sum(x.info['on_d'])
        x.c_coda = sum(x.info['coda_d'])
    # ---- timing: the 'psola' path's rules -------------------------------------------------------------------
    lead = max(float(p['lead_in']), syls[0].c_on + 0.03)
    for x in syls:
        x.t0 = lead + m.beat_to_seconds(x.notes[0].start)
        x.t_end = lead + m.beat_to_seconds(x.notes[-1].end)
        x.info['parts'] = [(lead + m.beat_to_seconds(n.start), lead + m.beat_to_seconds(n.end)) for n in x.notes]
    for i, x in enumerate(syls):
        nxt = syls[i + 1] if i + 1 < len(syls) else None
        x.adjacent_next = nxt is not None and (nxt.t0 - nxt.c_on) - x.t_end < 0.03
        if nxt is not None:
            nxt.legato_prev = x.adjacent_next
        x.c_end = (nxt.t0 - nxt.c_on) if x.adjacent_next else x.t_end
        x.v_end = x.c_end - x.c_coda
        min_v = max(_ATTACK_MIN, _MIN_VOWEL * (x.t_end - x.t0))
        if x.v_end - x.t0 < min_v:
            limit = nxt.t0 if x.adjacent_next else x.t_end
            need = x.c_coda + (nxt.c_on if x.adjacent_next else 0.0)
            f = min(1.0, max(_MIN_CONSONANT, (limit - x.t0 - min_v) / need)) if need > 0 else 1.0
            x.c_coda *= f
            x.coda_scale = f
            x.info['coda_d'] = [d * f for d in x.info['coda_d']]
            if x.adjacent_next:
                nxt.c_on *= f
                nxt.on_scale = f
                nxt.info['on_d'] = [d * f for d in nxt.info['on_d']]
                x.c_end = nxt.t0 - nxt.c_on
            x.v_end = max(x.t0 + 0.02, x.c_end - x.c_coda)
    vib_c, vib_r, vib_d = float(p['vibrato_cents']), float(p['vibrato_rate']), float(p['vibrato_delay'])
    curve = _build_curve(syls, float(p['glide']), vib_c, vib_r, vib_d)
    # ---- the phone line -------------------------------------------------------------------------------------
    lr = _WS_LINE_RATE
    phones: List[LinePhone] = []
    words: List[LineWord] = []
    note_of: List[int] = []

    def put(name: str, a_s: float, b_s: float, amp: float, word: int, note: int) -> None:
        a, b = int(round(a_s * lr)), int(round(b_s * lr))
        end = phones[-1].end if phones else 0
        a = max(a, end)
        if b <= a:
            return
        if a > end:
            phones.append(LinePhone('', end, a))
            note_of.append(-1)
        phones.append(LinePhone(name, a, b, amp, word))
        note_of.append(note)
        if word >= 0:
            words[word].phones.append(len(phones) - 1)
    for i, x in enumerate(syls):
        if cancel is not None and cancel():
            raise VoiceForgeError('cancelled')
        n0 = x.notes[0]
        amp = max(0.05, min(1.27, n0.velocity / 100.0))
        new_word = i == 0 or x.word_index < 0 or x.word_index != syls[i - 1].word_index
        if new_word:
            words.append(LineWord(x.word or (n0.syllable or 'ah')))
        w = len(words) - 1
        t = x.t0 - x.c_on
        for k, ph in enumerate(x.onset):
            put(ph, t, t + x.info['on_d'][k], amp, w, x.note_ids[0])
            t += x.info['on_d'][k]
        nuc = x.nucleus if phone_info(x.nucleus)[1] else p['vowel']
        base, stress = nuc.rstrip('012'), nuc[len(nuc.rstrip('012')):]
        hold = _SUSTAIN_OF.get(base)
        if hold and x.v_end - x.t0 > 2.5 * _WS_DIPHTHONG_END:
            put(hold + (stress or '1'), x.t0, x.v_end - _WS_DIPHTHONG_END, amp, w, x.note_ids[0])
            put(nuc, x.v_end - _WS_DIPHTHONG_END, x.v_end, amp, w, x.note_ids[-1])
        else:
            put(nuc, x.t0, x.v_end, amp, w, x.note_ids[0])
        t = x.v_end
        for k, ph in enumerate(x.coda):
            put(ph, t, t + x.info['coda_d'][k], amp, w, x.note_ids[-1])
            t += x.info['coda_d'][k]
    total = syls[-1].c_end + float(p['tail'])
    put('', 0.0, total, 0.0, -1, -1)
    times = np.arange(int(math.ceil(total / F0_STEP)) + 1) * F0_STEP
    hz = np.asarray(curve.at(times), np.float64)
    for ph in phones:
        if ph.is_pause:
            hz[(times >= ph.start / lr) & (times < ph.end / lr)] = 0.0
    line = PhoneLine(lr, phones, times, hz, words, ' '.join(wd.text for wd in words), str(voice['reader']))
    if progress is not None:
        progress(0.2, 'synthesizing')
    st = ws_settings(voice)
    pcm, sr = render_settings(line, st, _WS_SEED, levels=ws_levels(st))
    volume = float(p['volume'])
    y = pcm.astype(np.float64) * volume
    _clip_report(tl, y, volume)
    pcm = np.clip(np.round(y), -32768, 32767).astype(np.int16)
    # ---- the timeline -------------------------------------------------------------------------------------
    tl.phones = [{'phone': ph.name, 'start': ph.start / lr, 'end': ph.end / lr, 'note': k}
                 for ph, k in zip(phones, note_of) if not ph.is_pause]
    for x in syls:
        x.info['v_samples'] = (int(round(x.t0 * sr)), int(round(x.v_end * sr)))
    _fill_notes(tl, syls, m, shift, a4, sr, lambda x: x.info['v_samples'], curve=curve)
    if progress is not None:
        progress(1.0, 'done')
    return pcm, sr


def _speakable(word: str) -> str:
    w = ''.join(ch for ch in word if ch.isalnum() or ch in "'-")
    return w.replace('-', '') or 'ah'


_VOWEL_WORDS = {'AA': 'ah', 'AE': 'at', 'AH': 'uh', 'AO': 'awe', 'AW': 'ow', 'AY': 'eye', 'EH': 'eh', 'ER': 'her',
                'EY': 'ay', 'IH': 'it', 'IY': 'ee', 'OW': 'oh', 'OY': 'oy', 'UH': 'book', 'UW': 'ooh'}


def _vowel_word(nucleus: str) -> str:
    return _VOWEL_WORDS.get(nucleus.rstrip('012'), 'ah')


# =============================================================================================
# Microsoft voices: the original engine from tagged text
# =============================================================================================
@dataclass
class _EngineWord:
    """One word of the 'engine' path: target times (s, melody clock), pitch, text, tag values."""
    text: str
    t0: float
    t1: float
    hz: float
    notes: List[Note]
    nat: float
    pause_ms: int = 0
    wpm: int = 150
    pit: int = 100


def _engine_words(m: Melody, ms_voice: Any, transpose: int, a4: float, wpm0: float, hz0: float,
                  messages: Optional[List[str]] = None) -> List[_EngineWord]:
    """Group the sung notes into words (a word's later syllables and melisma notes join it) with
    first-guess tag values: ``\\Pit=`` the first note (within base/2..2x base), ``\\Spd=`` from the
    word's natural Senone length (up to 1.5x slower; the engine fills slower requests with pauses),
    ``\\Pau=`` the rest before it."""
    notes = sorted([n for n in m.notes if n.pitch is not None], key=lambda n: n.start)
    lo_hz, hi_hz = int(hz0 * 0.5), int(2 * hz0)
    out: List[_EngineWord] = []
    clamped = set()
    i = 0
    while i < len(notes):
        n = notes[i]
        group = [n]
        j = i + 1
        while j < len(notes) and n.word_index >= 0 and notes[j].word_index == n.word_index and not notes[j].word:
            group.append(notes[j])
            j += 1
        t0, t1 = m.beat_to_seconds(n.start), m.beat_to_seconds(group[-1].end)
        hz = midi_to_hz(n.pitch + transpose, a4)
        pit = int(round(min(hi_hz, max(lo_hz, hz))))
        if pit != int(round(hz)):
            clamped.add(note_name(n.pitch + transpose))
        if n.word:
            word = _speakable(n.word)
        elif n.phones:
            word = ' '.join(x.syllable or '' for x in group).strip() or _vowel_word('AA1')
        else:
            word = _vowel_word('AA1')
        phones = [ph for x in group for ph in (x.phones or [])]
        nat = 0.0
        if ms_voice is not None and phones:
            for r in ms_voice.phones_to_units(['#'] + phones + ['#'], use_altunits=False):
                nat += (r.get('dur_mean_ms') or 0.0) / 1000.0
        nat = nat or 0.25 * len(group)
        stretch = min(1.5, max(1.0 / 3.0, (t1 - t0) / nat))
        wpm = int(round(min(3 * wpm0, max(30, wpm0 / stretch))))
        gap = t0 - (out[-1].t1 if out else 0.0)
        pause = int(round(max(0.0, gap) * 1000)) if gap > 0.03 else 0
        out.append(_EngineWord(word, t0, t1, hz, group, nat, pause, wpm, pit))
        i = j
    if clamped and messages is not None:
        messages.append("notes %s are outside the engine's pitch range %d..%d Hz and were clamped"
                        % (', '.join(sorted(clamped)), lo_hz, hi_hz))
    return out


def _tagged(words: Sequence[_EngineWord], marks: bool = False) -> str:
    """The tagged text of planned words (``marks``: a ``\\Mrk=k\\`` bookmark before word k)."""
    parts = []
    for k, w in enumerate(words):
        if w.pause_ms > 0:
            parts.append('\\Pau=%d\\' % w.pause_ms)
        mark = ('\\Mrk=%d\\ ' % (k + 1)) if marks else ''
        parts.append('%s\\Pit=%d\\ \\Spd=%d\\ %s' % (mark, w.pit, w.wpm, w.text))
    return ' '.join(parts)


def tagged_text(melody: Melody, voice: Any = None, transpose: int = 0, a4: float = A4_HZ,
                base_wpm: Optional[float] = None) -> str:
    """SAPI 4 tagged text that makes a Microsoft voice approximate ``melody`` (with lyrics) word by
    word: ``\\Pit=<Hz>\\`` of each word's first note, ``\\Spd=<words/min>\\`` fitted to the word's
    note lengths (from the voice's Senone durations; at most 1.5x slower than the base speed) and
    ``\\Pau=<ms>\\`` for rests. Pitches are clamped to the engine's base/2..2x base. Use it with a
    voice that has a monotone variant (otherwise the engine adds its own intonation around each
    pitch). :func:`render` with ``engine='engine'`` refines these values against real renders."""
    m = melody if melody.is_monophonic() else melody.monophonic('top')
    hz0, wpm0 = 100.0, 150.0
    ms_voice = None
    if voice is not None:
        sg = resolve_singer(voice)
        if sg.kind != 'ms':
            raise FormatError('tagged_text is for Microsoft voices')
        ms_voice = sg.ms_voice
        from ..ms import prosody
        hz0, wpm0 = prosody.attribute_bases(ms_voice)
    if base_wpm:
        wpm0 = float(base_wpm)
    return _tagged(_engine_words(m, ms_voice, transpose, a4, wpm0, hz0))


def _voiced_start(ctx: _MSContext, sg: Any) -> int:
    """Samples from the start of a segment-dump segment to its first voiced period (0 when it
    has none or cannot be laid out)."""
    from ..ms import synth as S
    try:
        off = ctx.voiced_offset(S.Segment(unit=sg.unit, dur=sg.dur, t=list(sg.t), f0=list(sg.f0), amp=list(sg.amp),
                                          name=sg.name))
    except (IndexError, ValueError, ZeroDivisionError, AttributeError) as e:
        log.debug('no period layout for dump segment %s: %s', getattr(sg, 'name', '?'), e)
        return 0
    return int(off or 0)


def _ms_engine_render(voice: Any, m: Melody, p: Dict[str, Any], tl: SingTimeline) -> Tuple[np.ndarray, int]:
    """The 'engine' path: the original msttssyn.dll renders tagged text with a temporary monotone
    CFG variant (on a copy of the voice, rendered from a private temp folder; nothing installed).
    Up to four renders: after each, every word's first vowel is located in the segment dump (via
    the ``\\Mrk=`` bookmark before the word) and the pauses / speeds are corrected so the vowels
    fall on their notes (relative to the first one)."""
    from ..engines import sapi4
    from ..ms import header as hdr
    from ..ms import prosody
    rng = voice_range(voice)
    shift = choose_transpose(m, rng['low_hz'], rng['high_hz'], midi_to_hz(rng['sweet']), p['transpose'], p['a4'])
    tl.transpose = shift
    hz0, wpm0 = prosody.attribute_bases(voice)
    words = _engine_words(m, voice, shift, float(p['a4']), wpm0, hz0, tl.messages)
    v2 = voice.clone(name=(voice.name or 'Voice')[:20] + ' Sing', new_guid=True)
    name = 'VoiceForge Sing Monotone'
    v2.add_variant(name, [hdr.effect('monotone')])
    progress: Optional[Callable] = p.get('progress')
    cancel: Optional[Callable] = p.get('cancel')
    ectx = _MSContext(voice)                     # the same inventory: period layouts of dump segments
    best = None
    for it in range(4):
        if cancel is not None and cancel():
            raise VoiceForgeError('cancelled')
        if progress is not None:
            progress(it / 4.0, 'engine render %d' % (it + 1))
        r = sapi4.render_voice_file(v2, _tagged(words, marks=True), variant=name, events=True, dump_segments=True)
        marks = {int(b['mark']): int(b['sample']) for b in sapi4.bookmarks(r)}
        segs = r.segments.segments if r.segments is not None else []
        onset = []
        for k in range(len(words)):
            ms = marks.get(k + 1)
            sg = next((sg for sg in segs if ms is not None and sg.offset >= ms and is_vowel(sg.name)), None)
            # where the first vowel's voicing starts (its unit may begin with aspiration): that is
            # what has to land on the beat
            v = sg.offset + _voiced_start(ectx, sg) if sg is not None else ms
            onset.append((v if v is not None else 0) / float(r.rate))
        lead = onset[0] - words[0].t0
        err = [(w.t0 + lead) - a for w, a in zip(words, onset)]
        worst = max(abs(e) for e in err)
        if best is None or worst < best[0]:
            best = (worst, r, onset, lead, _tagged(words))
        log.info('engine path render %d: worst onset error %.0f ms', it + 1, worst * 1000)
        if worst < 0.02:
            break
        for k in range(1, len(words)):
            delta = err[k] - err[k - 1]                     # > 0: word k comes too early after word k-1
            w, prev = words[k], words[k - 1]
            if delta > 0:
                w.pause_ms += int(round(delta * 1000))
            else:
                cut = min(w.pause_ms, int(round(-delta * 1000)))
                w.pause_ms -= cut
                rest = -delta - cut / 1000.0
                if rest > 0.005:
                    span = max(0.05, onset[k] - onset[k - 1] - prev.pause_ms / 1000.0)
                    prev.wpm = int(round(min(3 * wpm0, max(30, prev.wpm * span / max(0.02, span - rest)))))
    worst, r, onset, lead, text = best
    tl.tagged_text = text
    tl.messages.append('engine path: the original engine sang it with word-level pitch; in its segment dump the '
                       "words' first vowels start within %.0f ms of the beat" % (worst * 1000))
    pcm = np.asarray(r.pcm, np.int16)
    sr = int(r.rate)
    segs = r.segments.segments if r.segments is not None else []
    tl.segments = r.segments.synth_segments() if r.segments is not None else []
    tl.phones = [{'phone': sg.name, 'start': sg.offset / sr, 'end': sg.end / sr, 'note': -1}
                 for sg in segs if sg.unit != 0 and sg.name not in ('SIL', '#')]
    # each word's own stretch of the dump (from its bookmark to the next one): its vowel
    # segments give the notes' vowel spans, the phones before the first vowel its onset
    marks = {int(b['mark']): int(b['sample']) for b in sapi4.bookmarks(r)}
    sounding = [sg for sg in segs if sg.unit != 0 and sg.name not in ('SIL', '#')]
    notes_tl, words_tl = [], []
    idx = 0
    prev_end: Optional[float] = None
    n_unsung = 0
    for k, w in enumerate(words):
        end = onset[k + 1] if k + 1 < len(words) else len(pcm) / float(sr)
        words_tl.append({'text': w.text, 'start': onset[k], 'end': end})
        r0 = marks.get(k + 1, int(round(onset[k] * sr)))
        r1 = marks.get(k + 2, len(pcm))
        mine = [sg for sg in sounding if r0 <= sg.offset < r1]
        vowels = [sg for sg in mine if is_vowel(sg.name)]
        first_v = vowels[0].offset if vowels else None
        onset_ph = [sg.name for sg in mine if first_v is not None and sg.offset < first_v]
        joined_word = (prev_end is not None and bool(mine) and mine[0].offset / sr - prev_end < 0.03)
        first_idx = idx
        for j, n in enumerate(w.notes):
            ts = m.beat_to_seconds(n.start) + lead
            te = m.beat_to_seconds(n.end) + lead
            if j < len(vowels):
                vs, ve = vowels[j].offset / sr, vowels[j].end / sr
                vz = min(ve, (vowels[j].offset + _voiced_start(ectx, vowels[j])) / sr)
            else:                              # the engine sang no vowel of its own for this note
                vs = ve = vz = ts
                n_unsung += 1
            notes_tl.append({'index': idx, 'pitch': n.pitch + shift, 'name': note_name(n.pitch + shift),
                             'target_hz': midi_to_hz(n.pitch + shift, float(p['a4'])), 'start': ts, 'end': te,
                             'vowel_start': vs, 'vowel_end': ve, 'voicing_start': vz, 'steady_start': vz,
                             'steady_end': ve,
                             'syllable': n.syllable, 'word_index': n.word_index, 'melisma': j > 0,
                             'joined': bool(j > 0 or joined_word), 'onset_phones': onset_ph if j == 0 else [],
                             'clamped': 0.0})
            idx += 1
        if mine:
            prev_end = mine[-1].end / sr
        for ph in tl.phones:
            if ph['note'] < 0 and onset[k] - 0.3 <= ph['start'] < end:
                ph['note'] = first_idx
    if n_unsung:
        tl.messages.append('engine path: %d note(s) have no vowel of their own (a word holds one pitch); they are '
                           'not sung at their pitch' % n_unsung)
    tl.notes = notes_tl
    tl.words = words_tl
    if progress is not None:
        progress(1.0, 'done')
    return pcm, sr


# =============================================================================================
# entry points
# =============================================================================================
def render_result(voice: Any, melody: Melody, engine: str = 'auto', text: Optional[str] = None, **params: Any
                  ) -> SingResult:
    """Sing ``melody`` (optionally with lyrics ``text``, see
    :func:`voiceforge.sing.lyrics.assign_lyrics`) with ``voice``; returns a :class:`SingResult`.

    ``voice``: see :func:`resolve_singer`. ``engine``: 'auto' | 'exact' | 'psola' | 'engine'
    (module docstring). ``params``: the keys of :data:`PARAMS` (transpose, vibrato_cents,
    vibrato_rate, vibrato_delay, glide, consonant_scale, volume, vowel, lead_in, tail, a4) plus
    ``variant`` (MS CFG variant), ``overflow`` / ``underflow`` / ``phones_source`` (lyrics),
    ``source_speed`` (psola: speaking-rate factor of the source words, default 0.8), ``source_hz`` (psola: the
    pitch the source words are spoken at, default the melody's median; a fixed one lets every phrase of a song
    use the same spoken words, as :mod:`voiceforge.singer` does), ``fixed_gain`` (psola: multiply the output by
    this and never turn a loud render down to fit, so every render of a song has the same level: the singer),
    ``progress(fraction, message)`` and ``cancel() -> bool`` callbacks."""
    if engine not in ENGINES:
        raise ValueError('engine must be one of %s' % ', '.join(ENGINES))
    p = _merged(params)
    if not isinstance(melody, Melody):
        raise TypeError('melody must be a voiceforge.sing.Melody, not %r' % type(melody).__name__)
    probs = melody.validate()
    if probs:
        raise ValidationError('the melody has problems: %s' % '; '.join(probs[:3]), probs)
    sg = resolve_singer(voice)
    m = _prepare(melody, text, p)
    path = engine
    if engine == 'auto':
        path = {'ms': 'exact', 'wavesynth': 'wavesynth'}.get(sg.kind, 'psola')
    if path == 'wavesynth' and sg.kind != 'wavesynth':
        raise FormatError("the 'wavesynth' path is for Wave Synth voices, not %s" % sg.kind)
    if sg.kind == 'wavesynth' and path != 'wavesynth':
        raise FormatError("Wave Synth voices sing on the 'wavesynth' path only (not %r)" % path)
    if path in ('exact', 'engine') and sg.kind != 'ms':
        raise FormatError("the %r path is for Microsoft voices; use 'psola' for %s" % (path, sg.kind))
    tl = SingTimeline(sample_rate=0, engine=path, voice=sg.label)
    if path == 'exact':
        pcm = _ms_render(sg.ms_voice, m, p, tl)
        sr = int(sg.ms_voice.inventory.sample_rate)
    elif path == 'engine':
        pcm, sr = _ms_engine_render(sg.ms_voice, m, p, tl)
    elif path == 'wavesynth':
        pcm, sr = _ws_render(sg, m, p, tl)
    else:
        pcm, sr = _lh_render(sg, m, p, tl)
    tl.sample_rate = sr
    tl.duration = len(pcm) / float(sr)
    tl.melody = m.transposed(tl.transpose) if tl.transpose else m
    for msg in tl.messages:
        log.info('%s', msg)
    return SingResult(pcm, sr, tl)


def render(voice: Any, melody: Melody, engine: str = 'auto', text: Optional[str] = None, **params: Any
           ) -> Tuple[np.ndarray, int, SingTimeline]:
    """Sing ``melody`` with ``voice`` -> ``(int16 pcm, sample rate, timeline)``. Same arguments as
    :func:`render_result`."""
    r = render_result(voice, melody, engine=engine, text=text, **params)
    return r.pcm, r.rate, r.timeline


#: consonants that are voiced: a note starting with one has no clean voicing onset to measure
_VOICED_CONSONANTS = frozenset('B D G V Z ZH DH JH M N NG L R W Y DX'.split())
#: smallest interval (cents) whose pitch change verify() times
ONSET_MIN_INTERVAL = 150.0
#: verify(): chunk length (s) for the spread of a note's pitch
_CHUNK = 0.06


def _measure_onset(x: np.ndarray, sr: int, n: dict, prev: Optional[dict], phones: Sequence[dict]
                   ) -> Tuple[Optional[float], Optional[str]]:
    """(onset error in ms, method) of note ``n`` measured from the audio (:func:`verify`)."""
    T = float(n['start'])
    hi = T + min(0.15, 0.6 * max(0.02, float(n['end']) - T))
    joined = n.get('joined')
    if joined is None:                     # a timeline saved before 'joined' existed
        joined = prev is not None and float(prev['end']) >= T - 0.03
    ons = n.get('onset_phones')
    unvoiced = [ph for ph in (ons or []) if ph.rstrip('012') not in _VOICED_CONSONANTS]
    if prev is not None and joined and abs(cents(n['target_hz'], prev['target_hz'])) < ONSET_MIN_INTERVAL:
        return None, None                  # too close to the previous note to tell them apart
    if prev is not None and joined and not unvoiced:
        # the sound stays voiced through the join (vowel to vowel, nasals, liquids): time the
        # pitch change itself
        lo = T - min(0.12, 0.6 * max(0.02, T - float(prev['start'])))
        t = dsp.pitch_crossing(x, sr, lo, hi, float(prev['target_hz']), float(n['target_hz']))
        return (round((t - T) * 1000.0, 2), 'pitch') if t is not None else (None, None)
    if ons is None or (not unvoiced and ons):
        return None, None                  # starts with a voiced consonant after a rest: no clean onset
    # after a rest, or through an unvoiced consonant (no pitch is heard there): when the new
    # vowel's voicing starts, searched from the consonant's start (the previous sound has ended)
    lo = T - 0.1
    if prev is not None:
        lo = max(lo, float(prev['end']) if not joined else T - 0.12)
    if unvoiced:
        own = [ph for ph in phones if ph.get('note') == n['index'] and ph['phone'] in unvoiced
               and ph['start'] < n['vowel_start'] + 1e-6]
        if own:
            lo = max(lo, min(ph['start'] for ph in own))
    t = dsp.voicing_onset(x, sr, lo, hi, float(n['target_hz']),
                          f_prev=float(prev['target_hz']) if (prev is not None and joined) else None)
    return (round((t - T) * 1000.0, 2), 'voicing') if t is not None else (None, None)


def verify(pcm: np.ndarray, sr: int, timeline: SingTimeline, skip_short: float = 0.06) -> dict:
    """Measure what was sung, from the audio. Per note (``notes``, one row per timeline note):

    * ``measured_hz`` / ``cents``: the F0 of the note's steady part (``steady_start`` ..
      ``steady_end``: after the glide into it, before the glide out of it) against
      ``target_hz``. ``method`` 'period-residual': the median of :func:`dsp.local_period_track`
      (each period correlated with the next, searched within 2 semitones of the note) over the
      middle 80 %, run on the LPC residual (:func:`dsp.residual_stretch`: pulses, not pulled by
      moving formants), used when at least half of it is periodic there; 'period': the same on the
      waveform. The Microsoft paths ('exact', 'engine': LPC synthesis) try the residual first, the
      'psola' path (overlap-added grains) the waveform first. 'yin': otherwise the YIN median
      refined by the residual autocorrelation, searched within 10 semitones (so a note that is
      far off still reads far off, and an octave error reads as unvoiced: None). Not measured
      (``short``) when the steady part is under ``skip_short`` seconds;
    * ``cents_low`` / ``cents_high``: the pitch period by period (:func:`dsp.local_period_track`,
      searched within 2 semitones of the target) over the same span, as the lowest and highest
      median of consecutive ``_CHUNK`` (60 ms) chunks (inner chunks smoothed by a median of
      three), in cents: a falling end or a drift shows here even when the note's median is on
      pitch (vibrato slower than a chunk counts too; a fall beyond 2 semitones reads as
      unvoiced);
    * ``onset_ms`` / ``onset_method``: when the note starts in the audio relative to its beat.
      'pitch': after a joined note at least :data:`ONSET_MIN_INTERVAL` cents away, when the
      join stays voiced (no unvoiced onset consonant), the time the pitch crosses the middle of
      the two notes (:func:`dsp.pitch_crossing`); 'voicing': through an unvoiced onset consonant
      (no pitch is heard there), or after a rest for a note without voiced onset consonants,
      where its vowel's voicing starts (:func:`dsp.voicing_onset`); None for the other notes
      (after a rest with a voiced onset consonant; joined notes closer than the interval).
      ``planned_onset_ms`` is the
      timeline's own voicing start (``voicing_start``, else ``vowel_start``) against the beat
      (not a measurement);
    * 'exact' path: ``period_cents_max`` and ``clamped_periods`` copied from the timeline (the
      back end's own period layout).

    Summary: ``n_measured`` (notes long enough), ``n_unvoiced``, ``max_abs_cents``,
    ``mean_abs_cents``, ``max_abs_spread_cents``, ``n_onsets``, ``max_abs_onset_ms``,
    ``mean_onset_ms`` (signed: a systematic lag shows), ``onsets_over_20ms``,
    ``max_abs_planned_onset_ms``, and for the 'exact' path ``max_period_cents`` /
    ``clamped_periods``."""
    x = np.asarray(pcm, np.float64).ravel()
    rows = []
    notes = timeline.notes
    for i, n in enumerate(notes):
        prev = notes[i - 1] if i > 0 else None
        a = n.get('steady_start', n['vowel_start'])
        b = n.get('steady_end', n['vowel_end'])
        row: Dict[str, Any] = {'index': n['index'], 'name': n['name'], 'target_hz': round(n['target_hz'], 2),
                               'measured_hz': None, 'cents': None, 'cents_low': None, 'cents_high': None,
                               'short': bool(b - a < skip_short)}
        if not row['short']:
            tgt = float(n['target_hz'])
            # the period-by-period pitch searched within 2 semitones of the note (it measures the
            # pitch periods themselves; YIN frames are biased by moving formants and slip to 3:2
            # errors on low voices) over the middle 80 % of the steady part: on the LPC residual
            # (pulses, not pulled by formant transitions), else on the waveform ...
            f = 0.0
            # (residual pulses correlate less than whole periods: a lower peak threshold there). The
            # Microsoft paths are LPC synthesis, whose residual is exactly its pulse train: residual
            # first; PSOLA output is overlap-added waveform grains, whose residual has seams:
            # waveform first
            tries = [(lambda: dsp.residual_stretch(x, sr, a, b), 'period-residual', 1.0, 0.3),
                     (lambda: x, 'period', 0.2, 0.6)]
            if timeline.engine == 'psola':
                tries.reverse()
            for make, how, zmax, r_min in tries:
                src = make()
                tq, fq = dsp.local_period_track(src, sr, a, b, tgt / 1.12, tgt * 1.12, hop_s=0.002, min_r=r_min,
                                                max_zcr=zmax)
                mid_sel = (tq >= a + 0.1 * (b - a)) & (tq < b - 0.1 * (b - a))
                vq = fq[mid_sel & (fq > 0)]
                if len(vq) >= 5 and len(vq) >= 0.5 * np.count_nonzero(mid_sel):
                    f, row['method'] = float(np.median(vq)), how
                    break
            if f <= 0:
                # ... else (not near the note, or not periodic) YIN within +-10 semitones: a real
                # octave error then shows up as "no pitch found" (None), not folded onto the note
                lo_f, hi_f = max(30.0, tgt / 1.78), tgt * 1.78
                f, row['method'] = dsp.measure_f0(x, sr, a, b, fmin=lo_f, fmax=hi_f, trim=0.1), 'yin'
            row['measured_hz'] = round(f, 2)
            if f > 0:
                row['cents'] = round(cents(f, n['target_hz']), 2)
                # spread: the same period track in ~60 ms chunks, lowest and highest chunk median
                k_n = max(1, int((b - a) // _CHUNK))
                cc = []
                for q in range(k_n):
                    ca, cb = a + (b - a) * q / k_n, a + (b - a) * (q + 1) / k_n
                    sel = (tq >= ca) & (tq < cb)
                    v = fq[sel & (fq > 0)]
                    if len(v) and len(v) >= 0.5 * np.count_nonzero(sel):
                        cc.append(cents(float(np.median(v)), n['target_hz']))
                # inner chunks: median of three (a unit join can bias one chunk's period
                # estimate); the first and last chunk stay as they are, so a falling end shows
                if len(cc) >= 3:
                    cc = [cc[0]] + [float(np.median(cc[q - 1:q + 2])) for q in range(1, len(cc) - 1)] + [cc[-1]]
                if cc:
                    row['cents_low'] = round(min(cc), 1)
                    row['cents_high'] = round(max(cc), 1)
        row['onset_ms'], row['onset_method'] = _measure_onset(x, sr, n, prev, timeline.phones)
        row['planned_onset_ms'] = round((n.get('voicing_start', n['vowel_start']) - n['start']) * 1000.0, 2)
        for key in ('period_cents_max', 'clamped_periods'):
            if key in n:
                row[key] = n[key]
        rows.append(row)
    meas = [r for r in rows if not r['short']]
    cs = [abs(r['cents']) for r in meas if r['cents'] is not None]
    sp = [max(abs(r['cents_low']), abs(r['cents_high'])) for r in meas if r['cents_low'] is not None]
    on = [r['onset_ms'] for r in rows if r['onset_ms'] is not None]
    pl = [abs(r['planned_onset_ms']) for r in rows]
    out = {'notes': rows, 'n_measured': len(meas), 'n_unvoiced': sum(1 for r in meas if r['cents'] is None),
           'max_abs_cents': max(cs) if cs else None, 'mean_abs_cents': float(np.mean(cs)) if cs else None,
           'max_abs_spread_cents': max(sp) if sp else None,
           'n_onsets': len(on), 'max_abs_onset_ms': max(abs(v) for v in on) if on else None,
           'mean_onset_ms': round(float(np.mean(on)), 2) if on else None,
           'onsets_over_20ms': sum(1 for v in on if abs(v) > 20.0),
           'max_abs_planned_onset_ms': max(pl) if pl else None}
    pc = [n['period_cents_max'] for n in notes if n.get('period_cents_max') is not None]
    if pc or any('clamped_periods' in n for n in notes):
        out['max_period_cents'] = max(pc) if pc else None
        out['clamped_periods'] = int(sum(n.get('clamped_periods', 0) for n in notes))
    return out
