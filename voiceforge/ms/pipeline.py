"""Speaking with a Microsoft voice: text or phones -> int16 PCM (ARCHITECTURE.md section 3.6).

Three paths:

* ``'engine'``: the original msttssyn.dll renders the voice through ``sapi4render``
  (:mod:`voiceforge.engines.sapi4`; an in-memory voice is saved to a private temp folder). Exact by
  definition. Windows only (32-bit tool), no SAPI 4 runtime needed.
* ``'hybrid'``: the engine's front end runs (``--dump-segments``) and the dumped segments are
  rendered by :class:`voiceforge.ms.synth.Synthesizer` with this voice's data, applying the
  dump's CFG selections in order. Bit-identical to ``'engine'`` for any voice the engine can load
  (tests/test_ms_pipeline.py). When the engine refuses the voice, the front-end records are taken
  from stock Sam rendered at this voice's base pitch / speed and rebuilt into segments with this
  voice's trees and Senones (:func:`voiceforge.ms.prosody.segments_from_records`).
* ``'python'``: numpy only, any platform: :func:`voiceforge.ms.frontend.text_to_phones` ->
  :func:`voiceforge.ms.prosody.plan` -> :class:`~voiceforge.ms.synth.Synthesizer`.

``'auto'`` picks engine > hybrid > python by availability (an engine failure falls through).
"""
from __future__ import annotations

import logging
import math
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Any, List, Optional, Sequence, Tuple, Union

import numpy as np

from ..errors import EngineError, FormatError, VoiceForgeError
from . import frontend, prosody
from .frontend import Word
from .synth import Segment, Synthesizer

log = logging.getLogger('voiceforge.ms.pipeline')

__all__ = ['speak', 'synthesize', 'SpeechResult', 'available_engines', 'resolve_voice', 'words_from_phones',
           'phones_to_ipa', 'strip_tags', 'ENGINES']

ENGINES = ('auto', 'engine', 'hybrid', 'python')
_TAG_RE = re.compile(r'\\[A-Za-z]+(?:=[^\\]*)?\\')

# PhoneFile phone -> IPA accepted by the engine's CHARSET_IPAPHONETIC input (notes/sapi4-oracle.md 6.1/6.4)
_IPA = {'AA': 'ɑ', 'AE': 'æ', 'AH': 'ʌ', 'AO': 'ɔ', 'AW': 'ɑʊ', 'AY': 'ɑɪ',
        'EH': 'ɛ', 'ER': 'ɚ', 'EY': 'e', 'IH': 'ɪ', 'IY': 'i', 'OW': 'o', 'OY': 'ɔɪ',
        'UH': 'ʊ', 'UW': 'u', 'AX': 'ə', 'B': 'b', 'CH': 'tʃ', 'D': 'd', 'DH': 'ð', 'DX': 't',
        'F': 'f', 'G': 'g', 'HH': 'h', 'JH': 'dʒ', 'K': 'k', 'L': 'l', 'M': 'm', 'N': 'n', 'NG': 'ŋ',
        'P': 'p', 'R': 'ɹ', 'S': 's', 'SH': 'ʃ', 'T': 't', 'TH': 'θ', 'V': 'v', 'W': 'w', 'Y': 'j',
        'Z': 'z', 'ZH': 'ʒ'}
_STRESS = 'ˈ'


@dataclass
class SpeechResult:
    """What :func:`synthesize` produced: ``pcm`` (int16), ``rate`` (Hz), ``engine`` (the path that
    ran), ``segments`` (synthesis segments, when known), ``words`` (python path) and ``notes``."""
    pcm: np.ndarray
    rate: int
    engine: str
    segments: List[Segment] = field(default_factory=list)
    words: List[Word] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    @property
    def seconds(self) -> float:
        return len(self.pcm) / float(self.rate) if self.rate else 0.0


# =============================================================================================
# helpers
# =============================================================================================
def resolve_voice(voice: Any) -> Tuple[Any, Optional[str]]:
    """(MSVoice, .vce path or None) for an MSVoice, a stock name ('sam', 'mary', 'mike',
    'female', 'male') or a ``.vce`` path."""
    from .voice import MSVoice
    if isinstance(voice, MSVoice):
        return voice, None
    if isinstance(voice, (str, os.PathLike)):
        s = os.fspath(voice)
        if os.path.isfile(s):
            return MSVoice.load(s), s
        from .. import paths
        try:
            path = paths.stock_ms_voice(s)
        except Exception as e:           # paths raises its own errors for unknown names
            raise FormatError('unknown voice %r (not a file and not a stock voice name)' % s) from e
        return MSVoice.load(path), path
    raise TypeError('voice must be an MSVoice, a stock voice name or a .vce path, not %r' % type(voice).__name__)


def strip_tags(text: str) -> str:
    """Remove SAPI 4 control tags (``\\Pit=120\\``, ``\\Rst\\`` ...) - the python path ignores them."""
    return _TAG_RE.sub(' ', text)


def words_from_phones(phones: Any) -> List[Word]:
    """Words from phone input: a list of :class:`Word` / dicts, a list of phone names with '#'
    word boundaries and punctuation tokens (',', '.', '?' ...), or the same as one string."""
    if isinstance(phones, str):
        phones = phones.replace('|', ' # ').split()
    out: List[Word] = []
    cur: List[str] = []

    def flush(punct: str = '') -> None:
        if cur:
            out.append(Word(list(cur), '', punct, 'user', len(out)))
            cur.clear()
        elif punct and out:
            out[-1].punct = punct
    for p in phones or []:
        if isinstance(p, Word):
            flush()
            out.append(p)
        elif isinstance(p, dict):
            flush()
            out.append(Word.from_dict(p))
        elif p == '#':
            flush()
        elif p in frontend.PHRASE_PUNCT:
            flush(p)
        elif p in frontend.FRONTEND_PHONES:
            if p == 'SIL':
                flush(',')
            else:
                cur.append(p)
        else:
            raise FormatError('unknown phone %r (PhoneFile names with stress digits, "#", punctuation)' % (p,))
    flush()
    return out


def phones_to_ipa(words: Sequence[Word]) -> str:
    """IPA text for the engine's CHARSET_IPAPHONETIC input (stressed vowels marked with U+02C8)."""
    parts = []
    for w in words:
        s = ''
        for p in w.phones:
            base = p.rstrip('01')
            ipa = _IPA.get(base)
            if ipa is None:
                continue
            if p.endswith('1'):
                s += _STRESS
            s += ipa
        if s:
            parts.append(s + (w.punct if w.punct in (',', '.', '?', '!', ';', ':') else ''))
    return ' '.join(parts)


_NULL_GUID = '00000000-0000-0000-0000-000000000000'


def _variant_dict(voice: Any, variant: Any) -> Optional[dict]:
    if variant is None or variant == 0:
        return None
    if isinstance(variant, dict):
        return variant
    lst = list(voice.variants) + list(getattr(voice, 'embedded_variants', []))
    if isinstance(variant, int):
        if not 1 <= variant <= len(lst):
            raise KeyError('variant index %d out of range 1..%d' % (variant, len(lst)))
        return lst[variant - 1]
    try:
        return voice.variant(str(variant))
    except KeyError:
        return None


def _engine_variant(voice: Any, variant: Any) -> Tuple[Optional[str], str]:
    """(mode name or GUID for sapi4render, text prefix). A hidden variant (NULL mode GUID, e.g.
    'Sam Whisper') is not an engine mode; it is reached through its ``Chr`` tag instead."""
    if variant is None or variant == 0:
        return None, ''
    d = _variant_dict(voice, variant)
    if d is None:
        return str(variant), ''
    guid = (d.get('new_mode_guid') or '').strip('{}').lower()
    if (not guid or guid == _NULL_GUID) and d.get('chr_tag'):
        return None, d['chr_tag'] + ' '
    return d.get('mode_name'), ''


def available_engines() -> dict:
    """Which paths can run here: {'engine': bool, 'hybrid': bool, 'python': True}."""
    ok = False
    if sys.platform == 'win32':
        try:
            from ..engines import sapi4
            ok = bool(sapi4.available())
        except Exception as e:            # pragma: no cover - import problems on odd setups
            log.debug('sapi4 bridge unavailable: %s', e)
    return {'engine': ok, 'hybrid': ok, 'python': True}


def _engine_bases(voice: Any, variant: Any) -> Tuple[float, float]:
    """(base Hz, base words/min) of the engine mode that renders ``variant``. A CFG variant
    selected as a mode has its own (header overrides, e.g. RoboSoft One 75 Hz / 130 wpm). A hidden
    variant reached through its ``Chr`` tag runs in the base voice's mode."""
    if variant is None or variant == 0:
        return prosody.attribute_bases(voice)
    _, prefix = _engine_variant(voice, variant)
    return prosody.attribute_bases(voice, None if prefix else variant)


def _engine_kw(voice: Any, rate: float, pitch: float, volume: float,
               bases: Optional[Tuple[float, float]] = None) -> dict:
    """sapi4render attributes for factors that :func:`prosody.attribute_request` accepted
    (``bases``: the mode's base Hz / words/min, default the voice's own)."""
    hz, wpm = bases if bases is not None else prosody.attribute_bases(voice)
    kw: dict = {}
    if rate != 1.0:
        kw['speed'] = int(round(wpm * rate))
    if pitch != 1.0:
        kw['pitch'] = int(round(hz * pitch))
    if volume != 1.0:
        kw['volume'] = float(max(0.0, min(1.0, volume)))
    return kw


def _add_notes(notes: List[str], new: Sequence[str]) -> None:
    for n in new:
        if n not in notes:
            notes.append(n)
            log.warning('%s', n)


def _engine_text(text: Optional[str], words: Optional[List[Word]]) -> Tuple[str, str]:
    if text is not None:
        return text, 'text'
    return phones_to_ipa(words or []), 'ipa'


# =============================================================================================
# the three paths
# =============================================================================================
def _run_engine(voice: Any, path: Optional[str], text: str, charset: str, variant: Any, kw: dict,
                dump: bool):
    from ..engines import sapi4
    vname, prefix = _engine_variant(voice, variant)
    if prefix and charset == 'text':
        text = prefix + text
    if path is not None:
        return sapi4.render(text, voice=vname, voice_file=path, charset=charset, dump_segments=dump, **kw)
    return sapi4.render_voice_file(voice, text, variant=vname, charset=charset, dump_segments=dump, **kw)


def _hybrid_donor(voice: Any, text: str, charset: str, rate: float, pitch: float, volume: float,
                  variant: Any, notes: List[str], why: str = '') -> Tuple[np.ndarray, List[Segment]]:
    """Front-end records from stock Sam at this voice's base pitch and speed, segments rebuilt with
    this voice's trees / Senones, rendered by the python back end. ``rate``/``pitch`` are factors
    that :func:`prosody.attribute_request` accepted. Sam accepts only 50..200 Hz and 30..450
    words/min, so a pitch outside that range is asked for at the nearest limit and its F0 targets
    are scaled back up/down, and a speed outside it only changes the pauses (durations still
    follow this voice's own speed).

    The note that says so goes first in ``notes`` (callers that show one note show this one);
    ``why`` is the reason the engine could not load the voice."""
    from ..engines import sapi4
    from .. import paths
    _, mono = prosody._variant_fields(voice, variant)
    base_hz, base_wpm = prosody.attribute_bases(voice, variant)
    wpm = int(round(base_wpm * rate))
    hz = int(round(base_hz * pitch))
    lo, hi = prosody.pitch_limits(prosody.SAM_BASE_HZ)
    ask_hz = min(hi, max(lo, hz))
    slo, shi = prosody.speed_limits(prosody.SAM_BASE_WPM)
    ask_wpm = min(shi, max(slo, wpm))
    if ask_hz != hz:
        notes.append('hybrid: pitch %d Hz is outside the donor Sam\'s %d..%d Hz; its F0 targets are scaled by %.4g'
                     % (hz, lo, hi, hz / float(ask_hz)))
    if ask_wpm != wpm:
        notes.append('hybrid: speed %d words/min is outside the donor Sam\'s %d..%d; pauses are approximate'
                     % (wpm, slo, shi))
    r = sapi4.render(text, voice_file=paths.stock_ms_voice('sam'), charset=charset, dump_segments=True,
                     pitch=ask_hz, speed=ask_wpm)
    dscale = prosody._f32(base_wpm / wpm) if wpm > 0 else 1.0
    fscale = hz / float(ask_hz)
    segs: List[Segment] = []
    for utt in r.segments.utterances:
        recs = []
        for rec in utt:
            rec = dict(rec)
            if mono and rec.get('f0'):
                rec['f0'] = [base_hz * pitch]
            elif fscale != 1.0 and rec.get('f0'):
                f = rec['f0']
                rec['f0'] = [x * fscale for x in f] if isinstance(f, (list, tuple)) else f * fscale
            recs.append(rec)
        segs += prosody.segments_from_records(voice, recs, rate=dscale, volume=volume)
    notes.insert(0, 'hybrid: front end of stock Sam, because the engine could not load this voice%s; timing and '
                    'intonation only approximate it' % (' (%s)' % why if why else ''))
    syn = Synthesizer(voice, variant=variant)
    return syn.render_pcm(segs), segs


def synthesize(voice: Any, text: Optional[str] = None, phones: Any = None, engine: str = 'auto',
               rate: float = 1.0, pitch: float = 1.0, volume: float = 1.0, variant: Any = None) -> SpeechResult:
    """Like :func:`speak` but returns a :class:`SpeechResult` (which path ran, segments, words)."""
    if engine not in ENGINES:
        raise ValueError('engine must be one of %s' % ', '.join(ENGINES))
    if text is None and phones is None:
        raise ValueError('give text or phones')
    if not (rate > 0 and pitch > 0 and volume >= 0) or not all(map(math.isfinite, (rate, pitch, volume))):
        raise ValueError('rate and pitch must be positive, volume non-negative')
    v, path = resolve_voice(voice)
    rate_out = int(v.inventory.sample_rate)
    words_in = words_from_phones(phones) if phones is not None else None
    if text is not None and not strip_tags(text).strip():
        return SpeechResult(np.zeros(0, np.int16), rate_out, 'none', notes=['empty text'])
    if words_in is not None and not words_in:
        return SpeechResult(np.zeros(0, np.int16), rate_out, 'none', notes=['no phones'])
    avail = available_engines()
    order = {'auto': ['engine', 'hybrid', 'python'], 'engine': ['engine'], 'hybrid': ['hybrid'],
             'python': ['python']}[engine]
    notes: List[str] = []
    last_err: Optional[Exception] = None
    for path_name in order:
        if path_name in ('engine', 'hybrid') and not avail[path_name]:
            notes.append('%s path unavailable (needs Windows and tools/sapi4render)' % path_name)
            if engine != 'auto':
                raise EngineError('the %s path needs the original engine (Windows + sapi4render.exe)' % path_name)
            continue
        try:
            if path_name in ('engine', 'hybrid'):
                # the engine ignores out-of-range SpeedSet / PitchSet requests: never send one
                bases = _engine_bases(v, variant)
                er, ep, lim = prosody.attribute_request(v, rate, pitch, bases=bases)
                _add_notes(notes, lim)
            if path_name == 'engine':
                etext, cs = _engine_text(text, words_in)
                r = _run_engine(v, path, etext, cs, variant, _engine_kw(v, er, ep, volume, bases), dump=False)
                if volume > 1.0:
                    notes.append('engine volume is limited to 1.0')
                log.info('engine path: %d samples', len(r.pcm))
                return SpeechResult(np.asarray(r.pcm, np.int16), int(r.rate), 'engine', notes=notes)
            if path_name == 'hybrid':
                etext, cs = _engine_text(text, words_in)
                try:
                    r = _run_engine(v, path, etext, cs, variant, _engine_kw(v, er, ep, min(volume, 1.0), bases),
                                    dump=True)
                except EngineError as e:
                    log.warning('the engine could not load the voice (%s); hybrid falls back to the front end '
                                'of stock Sam', e)
                    pr, pp, lim = prosody.attribute_request(v, rate, pitch, variant)
                    _add_notes(notes, lim)
                    why = str(e).splitlines()[0] if str(e) else type(e).__name__
                    pcm, segs = _hybrid_donor(v, etext, cs, pr, pp, volume, variant, notes, why=why)
                    return SpeechResult(pcm, rate_out, 'hybrid', segs, notes=notes)
                syn = Synthesizer(v)
                pcm = syn.render_engine_dump(r.segments)
                return SpeechResult(pcm, rate_out, 'hybrid', r.segments.synth_segments(), notes=notes)
            # python: same acceptance rule as the engine (prosody.plan applies it too)
            pr, pp, lim = prosody.attribute_request(v, rate, pitch, variant)
            _add_notes(notes, lim)
            words = words_in if words_in is not None else frontend.text_to_phones(strip_tags(text or ''))
            segs = prosody.plan(v, words, rate=pr, pitch=pp, volume=volume, variant=variant)
            syn = Synthesizer(v, variant=variant)
            pcm = syn.render_pcm(segs)
            return SpeechResult(pcm, rate_out, 'python', segs, list(words), notes)
        except EngineError as e:
            last_err = e
            notes.append('%s path failed: %s' % (path_name, str(e).splitlines()[0] if str(e) else e))
            log.warning('%s path failed: %s', path_name, e)
            if engine != 'auto':
                raise
    raise last_err if last_err else VoiceForgeError('no synthesis path available')


def speak(voice: Union[Any, str], text: Optional[str] = None, phones: Optional[list] = None, engine: str = 'auto',
          rate: float = 1.0, pitch: float = 1.0, volume: float = 1.0, variant: Any = None) -> Tuple[np.ndarray, int]:
    """Speak ``text`` (or ``phones``) with ``voice`` -> ``(int16 PCM, sample rate)``.

    ``voice``: :class:`~voiceforge.ms.voice.MSVoice`, stock name or ``.vce`` path. ``phones``: see
    :func:`words_from_phones`. ``engine``: 'auto' | 'engine' | 'hybrid' | 'python' (module doc).
    ``rate``: speaking-rate factor (2.0 = twice as fast); ``pitch``: base-pitch factor; ``volume``:
    linear factor (the engine paths cap it at 1.0); ``variant``: CFG variant name, GUID, 1-based
    index or dict. Rate and pitch are factors of the voice's (or variant mode's) base speed and
    pitch. Every path follows the engine: they become whole words/min and Hz, and a value outside
    30 words/min .. 3x base or base/2 .. 2x base is ignored (default kept; :attr:`SpeechResult.notes`
    and the log say so). Empty text gives an empty array."""
    r = synthesize(voice, text, phones, engine, rate, pitch, volume, variant)
    return r.pcm, r.rate
