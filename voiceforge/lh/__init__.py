"""Lernout & Hauspie TTS3000 voice-font DLLs (``<Lang>vm160.dll`` / ``<Lang>vf160.dll``).

Start here::

    from voiceforge import lh
    vf = lh.stock_voice('eng', 'male')                       # VoiceFont of the pack's Engvm160.dll
    new, report = lh.apply_design(vf, lh.presets.design_for('wizard', 'eng'))
    new.save('Engvm160_wizard.dll', repack='auto')
    pcm, rate = lh.speak('Hello there.', dll='Engvm160_wizard.dll')   # the original engine, no install

Modules:

* :mod:`voiceforge.lh.voicefont` :class:`VoiceFont`: locate, decode, edit, re-encode, ``save()`` a new DLL;
  :func:`export` / :func:`apply_export` (JSON + NPZ + WAV previews)
* :mod:`voiceforge.lh.design`    :class:`LHDesign` + :func:`apply_design`: one-call voice design (pitch, speed,
  intonation, formants, breathiness, voice quality, speaker preset), always aimed at preset 1 (SAPI / MS Agent)
* :mod:`voiceforge.lh.presets`   ready-made characters (robot, wizard, kid, parrot, giant, old sage, alien, ghost)
* :mod:`voiceforge.lh.transform` the individual edits (formant shift, speaker presets, voice quality, pitch table,
  breathiness, gain)
* :mod:`voiceforge.lh.runtime`   the pack's TTS3000 language runtimes (text rendering without the registry)
* :mod:`voiceforge.lh.backend`   the ``'tts3000'`` backend of :mod:`voiceforge.character`
* :mod:`voiceforge.lh.synth`     approximate numpy preview synthesiser

The exact renderer is the original code: ``tools/vfharness`` (phone strings) and ``tools/lhtext`` (text), driven by
:mod:`voiceforge.engines.lhharness`.  Format spec: ``docs/formats/lh-truvoice.md``.
"""
from . import presets
from .design import LHDesign, apply_design, design_from_dict, design_to_dict
from .runtime import LANGUAGES, LanguageRuntime, language
from .voicefont import Codec, CodedSegment, Frame, Segment, VoiceFont, apply_export, export

__all__ = ['VoiceFont', 'Segment', 'Frame', 'Codec', 'CodedSegment', 'export', 'apply_export',
           'LHDesign', 'apply_design', 'design_from_dict', 'design_to_dict', 'presets',
           'LANGUAGES', 'LanguageRuntime', 'language', 'stock_voice', 'stock_voice_path', 'voices', 'speak']


def stock_voice_path(lang: str = 'eng', gender: str = 'male') -> str:
    """Path of a stock voice DLL of the extracted pack (``lang`` as in :func:`language`: 'eng', 'German', 'de',
    ...; ``gender`` 'male' / 'female').  Raises :class:`~voiceforge.errors.EngineError` when it is missing."""
    from ..errors import ValidationError
    g = str(gender).lower()
    if g not in ('male', 'female'):
        raise ValidationError("gender must be 'male' or 'female'")
    return LanguageRuntime.find(language(lang).code).files[g]


def stock_voice(lang: str = 'eng', gender: str = 'male') -> VoiceFont:
    """The :class:`VoiceFont` of a stock voice (see :func:`stock_voice_path`)."""
    return VoiceFont.load(stock_voice_path(lang, gender))


def voices() -> list[dict]:
    """The stock voices of the pack: ``[{id: 'eng/male', label, language, lang, gender, mode_guid, ...}]``."""
    from .backend import BACKEND
    return BACKEND.voices()


def speak(text: str, voice: str = 'eng/male', dll=None, **kw):
    """Text -> (int16 PCM, 11025) with the original TTS3000 engine of the pack (no SAPI, no registry):
    ``voice`` 'eng/male' etc. (every form :func:`voiceforge.lh.backend.parse_voice` accepts: 'eng-male',
    'German/female', ...; a bare language means its male voice), ``dll`` a custom voice DLL of that language (its
    language / gender win), plus the keyword arguments of :func:`voiceforge.engines.lhharness.render_text_direct`
    (``speed``, ``pitch`` steps 1..9, ``speaker`` 1..9, ...)."""
    import re

    from ..engines import lhharness
    from ..errors import EngineError
    from .backend import parse_voice
    if dll is not None:
        lang = gender = None
    elif re.search(r'(male|female)\s*$', str(voice), re.IGNORECASE):
        lang, gender = parse_voice(voice)
    else:
        try:
            lang, gender = language(voice).code, 'male'             # a bare language: its male voice
        except EngineError:
            if re.search(r'[/\\\s-]', str(voice)):
                parse_voice(voice)                                    # raises, naming the bad gender
            raise
    r = lhharness.render_text_direct(text, lang, gender, dll=dll, **kw)
    return r.pcm, r.rate
