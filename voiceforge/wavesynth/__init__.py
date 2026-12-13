"""The Wave Synth: VoiceForge's own voice engine, made of waveforms and noises (round 4, item 7).

A toolbox with presets. A voice picks how its vowels are made (formant filters, formant oscillators or a
vocoder), the wave that buzzes and the noise that hisses, and any of the tools a voice or a synthesizer has:
vibrato, whole notes or glide, arpeggio, shaky voice, creak, growl, tremolo, two LFOs, a resonant filter, ring
modulator, tin can, chorus, flanger, echo and glitch.

The text is read by a Microsoft voice (Sam, Mary or Mike): it decides the sounds, their lengths and the
intonation, so a line keeps the engine's timing and the lip-sync of MS Agent works. The sound itself is all
new: nothing of the Microsoft or L&H engines is in it.

    >>> from voiceforge import wavesynth
    >>> pcm, rate, line = wavesynth.speak('Hello there.', wavesynth.preset('Robot'))
"""
from __future__ import annotations

from typing import Any, Optional, Tuple

import numpy as np

from ..errors import ValidationError
from .engine import render_settings
from .line import LinePhone, LineWord, PhoneLine
from .voice import (DEFAULT_PRESET, GROUPS, LFO_DEPTH, PARAM, PARAMS, PRESETS, READERS, TOOLS, VOICE_EXT, Param,
                    adjustable, applies, default_voice, describe, find_preset, load_voice, preset, preset_names,
                    save_voice, switch_on_value, to_engine, tool_on, validate, voice_from_json, voice_to_json)

__all__ = ['render', 'speak', 'read_line', 'lwv_timeline', 'PhoneLine', 'LinePhone', 'LineWord', 'Param',
           'PARAMS', 'PARAM', 'GROUPS', 'TOOLS', 'PRESETS', 'DEFAULT_PRESET', 'READERS', 'LFO_DEPTH', 'VOICE_EXT',
           'default_voice', 'preset', 'preset_names', 'find_preset', 'validate', 'to_engine', 'tool_on',
           'applies', 'adjustable', 'switch_on_value', 'describe', 'save_voice', 'load_voice', 'voice_to_json',
           'voice_from_json', 'SEED']

#: the seed of the voice's randomness: a voice says a line the same way every time
SEED = 7


def render(line: PhoneLine, voice: Optional[dict] = None, seed: int = SEED) -> Tuple[np.ndarray, int]:
    """16-bit PCM (numpy int16, mono) and its sample rate: ``line`` spoken by ``voice`` (settings; None: the
    default voice). Pitch tags in the line's text (``\\Pit=N\\``, ``\\Rst\\``) move the voice's pitch as far as
    they move the reader's, as in MS Agent (:func:`voiceforge.wavesynth.native.line_pitch_ratio`)."""
    if not isinstance(line, PhoneLine):
        raise ValidationError('render needs a PhoneLine (got %s)' % type(line).__name__)
    if not line.phones or line.seconds <= 0:
        raise ValidationError('the line has nothing to say')
    settings = to_engine(validate(voice))
    from .native import line_pitch_ratio, live_pitch
    ratio = line_pitch_ratio(line.text, line.reader)
    if ratio != 1.0:
        settings['pitch'] = live_pitch(float(settings['pitch']), ratio)
    return render_settings(line, settings, seed)


def read_line(text: str, voice: Optional[dict] = None, engine: str = 'auto') -> PhoneLine:
    """``text`` read by the voice's reader (its phones, their times and the intonation)."""
    if not isinstance(text, str) or not text.strip():
        raise ValidationError('there is no text to say')
    v = validate(voice)
    return PhoneLine.from_text(v['reader'], text, engine=engine)


def speak(text: str, voice: Optional[dict] = None, engine: str = 'auto',
          seed: int = SEED) -> Tuple[np.ndarray, int, PhoneLine]:
    """(PCM, rate, line): ``text`` read by the voice's reader and spoken by the voice. ``engine``: how the
    reader reads ('auto': the installed engine when it is there, else VoiceForge's own front end)."""
    line = read_line(text, voice, engine)
    pcm, rate = render(line, voice, seed)
    return pcm, rate, line


def lwv_timeline(line: PhoneLine, voice: Optional[dict] = None) -> dict:
    """The phones and words of ``line`` in samples of the voice's sound, for an LWV file or MS Agent's
    lip-sync (the voice's rate and speed move them)."""
    e = to_engine(validate(voice))
    return line.lwv_timeline(int(e['rate']), float(e['speed']))
