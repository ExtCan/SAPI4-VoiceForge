"""Effect and parameter specifications (ARCHITECTURE.md section 10).

Every effect is described by an :class:`EffectSpec` with its parameters as :class:`ParamSpec`
(``key, label, min, max, default, unit, help, extreme_min, extreme_max``, plus ``step`` and, for
enumerations, ``choices``). The GUI builds sliders and tooltips from these records; the C library
(``tools/fantasiax/fxdsp``) gets the same table through the generated header ``fx_params.h``
(``tools/fantasiax/fxdsp/gen_params.py``), so defaults and hard limits are identical in both
implementations.

Value conventions:

* numbers are plain floats in the unit given (``%`` parameters are 0..100, not 0..1); validation
  accepts int/float (numpy numbers too) and rejects ``True``/``False`` and text such as ``'500'``
  (a checkbox value or an unparsed entry field stored in a numeric parameter is a bug to report,
  not something to coerce silently);
* ``unit == 'bool'`` parameters are 0 or 1 (``True``/``False`` accepted);
* ``unit == 'midi'`` parameters take a MIDI number or a note name (``'A3'``, ``'57'``);
* ``choices`` parameters are stored as the choice string (an integer index is accepted too);
* the recommended range is ``min..max``; extreme mode (``voiceforge.limits``) widens it to
  ``extreme_min..extreme_max``, which is also the hard clamp of the C library.
"""
from __future__ import annotations

import math
import numbers
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence, Union

from ..errors import ValidationError

NOTE_NAMES = ('C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B')

#: scale name -> semitone offsets from the key (autotune, section 10)
SCALES: dict[str, tuple[int, ...]] = {
    'major': (0, 2, 4, 5, 7, 9, 11),
    'minor': (0, 2, 3, 5, 7, 8, 10),
    'harmonic_minor': (0, 2, 3, 5, 7, 8, 11),
    'chromatic': tuple(range(12)),
    'pentatonic': (0, 2, 4, 7, 9),
    'minor_pentatonic': (0, 3, 5, 7, 10),
    'blues': (0, 3, 5, 6, 7, 10),
    'dorian': (0, 2, 3, 5, 7, 9, 10),
    'mixolydian': (0, 2, 4, 5, 7, 9, 10),
    'whole_tone': (0, 2, 4, 6, 8, 10),
}

SING_UNITS = ('auto', 'syllable', 'word', 'onset', 'tempo')
RING_SHAPES = ('sine', 'square', 'triangle')


@dataclass(frozen=True)
class ParamSpec:
    """One effect parameter. ``help`` is the one-line tooltip text."""
    key: str
    label: str
    min: float
    max: float
    default: Any
    unit: str
    help: str
    extreme_min: float
    extreme_max: float
    step: float = 1.0
    choices: Optional[tuple[str, ...]] = None

    @property
    def is_choice(self) -> bool:
        return self.choices is not None

    @property
    def is_bool(self) -> bool:
        return self.unit == 'bool'

    @property
    def is_int(self) -> bool:
        """Integer-valued (rounded on validation): counts, bits, bools, choice indices."""
        return self.is_bool or self.is_choice or self.unit in ('voices', 'bits', 'midi')

    def as_dict(self) -> dict:
        d = {'key': self.key, 'label': self.label, 'min': self.min, 'max': self.max, 'default': self.default,
             'unit': self.unit, 'help': self.help, 'extreme_min': self.extreme_min,
             'extreme_max': self.extreme_max, 'step': self.step}
        if self.choices is not None:
            d['choices'] = list(self.choices)
        return d


@dataclass(frozen=True)
class EffectSpec:
    """An effect: ``name`` (chain key), ``label`` (GUI), ``category``, ``help`` (one line),
    ``params`` and ``live`` (True: also runs live inside Fantasia X through the C library).
    ``events`` says how the effect uses engine events ('' = not at all)."""
    name: str
    label: str
    category: str
    help: str
    params: tuple[ParamSpec, ...]
    live: bool = True
    events: str = ''
    pitch: bool = False

    def param(self, key: str) -> ParamSpec:
        for p in self.params:
            if p.key == key:
                return p
        raise KeyError('%s has no parameter %r (has: %s)' % (self.name, key, ', '.join(p.key for p in self.params)))

    def defaults(self) -> dict:
        return {p.key: p.default for p in self.params}

    def as_dict(self) -> dict:
        return {'name': self.name, 'label': self.label, 'category': self.category, 'help': self.help,
                'live': self.live, 'events': self.events, 'params': [p.as_dict() for p in self.params]}


def _p(key: str, label: str, lo: float, hi: float, default: Any, unit: str, help: str,
       elo: Optional[float] = None, ehi: Optional[float] = None, step: float = 1.0,
       choices: Optional[Sequence[str]] = None) -> ParamSpec:
    return ParamSpec(key, label, float(lo), float(hi), default, unit, help,
                     float(lo if elo is None else elo), float(hi if ehi is None else ehi), step,
                     tuple(choices) if choices is not None else None)


def _pct(key: str, label: str, default: float, help: str, step: float = 1.0) -> ParamSpec:
    return _p(key, label, 0, 100, default, '%', help, step=step)


def _bool(key: str, label: str, default: int, help: str) -> ParamSpec:
    return _p(key, label, 0, 1, default, 'bool', help)


def _choice(key: str, label: str, choices: Sequence[str], default: str, help: str) -> ParamSpec:
    return _p(key, label, 0, len(choices) - 1, default, 'choice', help, choices=choices)


_EVENTS_WORD = 'word events (engine word timings) when present, an internal clock otherwise'
_EVENTS_TEXT = 'the text (it finds the phrase breaks); word timings are not needed'
_EVENTS_STYLE = 'the text (phrase breaks); classic style: word events when present, an internal clock otherwise'

#: the emotion styles (voiceforge.fx.emotion.STYLES); the new styles first, 'classic' (1.0.0) last
STYLE_CHOICES: dict[str, tuple[str, ...]] = {
    'laughter': ('between words', 'through words', 'belly laugh'),
    'hysterical': ('losing it', 'giggle fit', 'wheezing', 'classic'),
    'crying': ('sobbing', 'tearful', 'bawling', 'classic'),
    'deranged': ('unhinged', 'creepy', 'manic', 'classic'),
}
#: parameters only 1.0.0 entries of these effects have: an entry with one of them but no 'style'
#: is a 1.0.0 entry (a saved chain, FantasiaX.json, a preset) and keeps the classic style
LEGACY_STYLE_KEYS: dict[str, tuple[str, ...]] = {
    'hysterical': ('intensity', 'laugh_rate'),
    'crying': ('intensity', 'sob_rate'),
    'deranged': ('range', 'glide', 'wobble', 'interval'),
}
LEGACY_INTENSITY = 70.0     # the 1.0.0 default of hysterical / crying intensity

_SPECS = [
    EffectSpec('pitch_shift', 'Pitch shift', 'pitch', 'Moves the voice up or down while keeping its vowels (PSOLA).', (
        _p('semitones', 'Semitones', -12, 12, 0.0, 'st', 'Pitch change in semitones; +12 is one octave up.', -24, 24, 0.1),
        _p('cents', 'Fine tune', -100, 100, 0.0, 'cents', 'Extra pitch change in cents (1/100 of a semitone).', step=1),
        _p('formant', 'Formant shift', -4, 4, 0.0, 'st', 'Moves the vowel resonances too; + sounds smaller (chipmunk), - bigger.', -12, 12, 0.1),
    ), pitch=True),
    EffectSpec('vibrato', 'Vibrato', 'pitch', 'Periodic pitch wobble with exact depth and rate.', (
        _p('depth', 'Depth', 0, 200, 50.0, 'cents', 'Peak pitch deviation in cents (100 = one semitone either way).', 0, 1200, 1),
        _p('rate', 'Rate', 0.5, 12, 5.5, 'Hz', 'Wobbles per second.', 0.05, 40, 0.1),
    ), pitch=True),
    EffectSpec('tremolo', 'Tremolo', 'amplitude', 'Periodic loudness wobble.', (
        _pct('depth', 'Depth', 50.0, 'How far the loudness dips each cycle (100 = to silence).'),
        _p('rate', 'Rate', 0.5, 20, 5.0, 'Hz', 'Wobbles per second (in phase with vibrato at the same rate).', 0.05, 60, 0.1),
    )),
    EffectSpec('autotune', 'Autotune', 'pitch', 'Snaps the voice to the notes of a key and scale.', (
        _choice('key', 'Key', NOTE_NAMES, 'C', 'Key (tonic) of the scale the voice is snapped to.'),
        _choice('scale', 'Scale', tuple(SCALES), 'major', 'Which notes are allowed (chromatic = every semitone).'),
        _p('speed', 'Retune speed', 0, 400, 20.0, 'ms', 'Time to glide onto a note; 0 = instant hard robot snap.', 0, 2000, 1),
        _pct('amount', 'Amount', 100.0, 'How much of the correction is applied; 100 % = exactly on the note.'),
    ), pitch=True),
    EffectSpec('monotone', 'Monotone', 'pitch', 'Flattens the voice onto one note.', (
        _p('note', 'Note', 24, 96, 57, 'midi', 'Target note as a MIDI number (57 = A3 = 220 Hz, 69 = A4 = 440 Hz).', 0, 127),
        _bool('fit_octave', 'Nearest octave', 1, 'Use the octave of the note closest to the voice (keeps male/female range); off = exactly this note.'),
        _pct('amount', 'Amount', 100.0, 'How flat: 100 % = exactly on the note, less keeps some intonation.'),
    ), pitch=True),
    EffectSpec('chorus', 'Chorus', 'modulation', 'Several slightly delayed, wobbling copies: a classic ensemble chorus.', (
        _p('voices', 'Voices', 1, 6, 3, 'voices', 'Number of delayed copies mixed with the voice.', 1, 8),
        _p('depth', 'Depth', 0, 10, 3.0, 'ms', 'How far each copy\'s delay swings (more = more detuning).', 0, 30, 0.1),
        _p('rate', 'Rate', 0.05, 8, 0.8, 'Hz', 'Speed of the delay swing.', 0.01, 20, 0.05),
        _pct('mix', 'Mix', 50.0, 'Share of the chorus copies in the output.'),
        _p('delay', 'Delay', 5, 40, 15.0, 'ms', 'Average delay of the copies.', 1, 100, 0.5),
    )),
    EffectSpec('bitcrush', 'Bitcrush', 'distortion', 'Lo-fi digital grit: fewer bits and a lower sample rate.', (
        _p('bits', 'Bits', 2, 16, 6, 'bits', 'Bits per sample kept (fewer = grittier).', 1, 16),
        _p('rate', 'Target rate', 1000, 22050, 6000.0, 'Hz', 'Sample rate the sound is held down to (clamped to the input rate).', 100, 48000, 50),
        _pct('mix', 'Mix', 100.0, 'Share of the crushed signal in the output.'),
    )),
    EffectSpec('ring_mod', 'Ring modulator', 'distortion', 'Multiplies the voice by a tone: the classic metallic robot.', (
        _p('freq', 'Frequency', 10, 1000, 80.0, 'Hz', 'Frequency of the modulating tone (30-100 Hz = robot, higher = bell-like).', 0.1, 8000, 1),
        _pct('mix', 'Mix', 100.0, 'Share of the modulated signal in the output.'),
        _choice('shape', 'Waveform', RING_SHAPES, 'sine', 'Waveform of the modulating tone.'),
    )),
    EffectSpec('shout', 'Shout', 'voice', 'Shouting: higher, brighter, pressed, saturated and compressed.', (
        _p('drive', 'Drive', 0, 24, 9.0, 'dB', 'Saturation (pressed, strained voice).', 0, 40, 0.5),
        _pct('brightness', 'Brightness', 60.0, 'Boost of the presence and treble bands.'),
        _p('lift', 'Pitch lift', 0, 7, 3.0, 'st', 'Pitch raise in semitones (people shout higher).', -12, 12, 0.1),
        _p('compression', 'Compression', 1, 12, 4.0, 'ratio', 'Compressor ratio (evens out the loudness).', 1, 40, 0.5),
    ), pitch=True),
    EffectSpec('laughter', 'Laughter', 'voice', 'Laughing with the voice\'s own "ha-ha": between the words, through the words, or a big belly laugh. The line gets longer.', (
        _choice('style', 'Style', STYLE_CHOICES['laughter'], STYLE_CHOICES['laughter'][0], 'How it laughs: between the words, through the words (the vowels break into "ha"s) or a big belly laugh.'),
        _p('intensity', 'Intensity', 0, 150, 100.0, '%', 'Strength of the melody, breath and laughs (100 % = as designed; the timing stays the same).', 0, 200),
    ), live=False, events=_EVENTS_TEXT, pitch=True),
    EffectSpec('hysterical', 'Hysterical', 'voice', 'A laughing fit: losing it, a giggle fit or a wheezing silent laugh. "classic" is the 1.0.0 laugh wobble.', (
        _choice('style', 'Style', STYLE_CHOICES['hysterical'], STYLE_CHOICES['hysterical'][0], 'losing it (builds up), giggle fit, wheezing (the silent laugh), or classic (the 1.0.0 effect, same length).'),
        _p('intensity', 'Intensity', 0, 150, 100.0, '%', 'How strong: melody, breath and laughs (100 % = as designed). Classic: strength and frequency of the bursts.', 0, 200),
        _p('laugh_rate', 'Laugh rate', 2, 9, 4.5, 'Hz', 'Classic style only: "ha"s per second inside a burst.', 0.5, 20, 0.1),
    ), events=_EVENTS_STYLE, pitch=True),
    EffectSpec('crying', 'Crying', 'voice', 'Crying: sobbing, tearful (quiet weeping) or bawling. "classic" is the 1.0.0 shaky voice.', (
        _choice('style', 'Style', STYLE_CHOICES['crying'], STYLE_CHOICES['crying'][0], 'sobbing, tearful (quiet weeping), bawling (wailing), or classic (the 1.0.0 effect, same length).'),
        _p('intensity', 'Intensity', 0, 150, 100.0, '%', 'How strong: melody, shaking, breath and sobs (100 % = as designed). Classic: how strong the sobbing is.', 0, 200),
        _p('sob_rate', 'Sob rate', 0.2, 3, 0.8, 'Hz', 'Classic style only: sobs per second when the engine gives no word timings.', 0.05, 8, 0.05),
    ), events=_EVENTS_STYLE, pitch=True),
    EffectSpec('rasp', 'Rasp', 'voice', 'Rough, raspy, old voice: period jitter, shimmer, creak and breath noise.', (
        _p('jitter', 'Jitter', 0, 10, 2.0, '%', 'Random period-to-period pitch variation.', 0, 30, 0.1),
        _p('shimmer', 'Shimmer', 0, 6, 1.5, 'dB', 'Random period-to-period loudness variation.', 0, 12, 0.1),
        _pct('noise', 'Breath noise', 30.0, 'Breathy aspiration noise following the voice.'),
        _pct('creak', 'Creak', 30.0, 'Vocal fry: every other pulse is weaker (period doubling).'),
    ), pitch=True),
    EffectSpec('whisperize', 'Whisper', 'voice', 'Turns voiced speech into a whisper (noise with the same vowels).', (
        _pct('amount', 'Amount', 100.0, 'Share of the whisper in the output (100 % = no voice left).'),
        _p('lowcut', 'Low cut', 0, 1500, 300.0, 'Hz', 'Removes the low rumble a whisper does not have.', 0, 4000, 10),
        _p('smooth', 'Smoothing', 150, 1000, 400.0, 'Hz', 'Spectral smoothing width; wider removes more of the pitch.', 50, 3000, 10),
    )),
    EffectSpec('echo', 'Echo', 'space', 'Repeating echo with feedback.', (
        _p('delay', 'Delay', 20, 1000, 250.0, 'ms', 'Time between repeats.', 1, 3000, 1),
        _p('feedback', 'Feedback', 0, 90, 35.0, '%', 'How much of each repeat comes back again.', 0, 99, 1),
        _pct('damping', 'Damping', 30.0, 'Each repeat gets duller.'),
        _pct('mix', 'Mix', 40.0, 'Loudness of the repeats.'),
    )),
    EffectSpec('reverb', 'Reverb', 'space', 'Room reverberation (Schroeder/Freeverb-style).', (
        _pct('room', 'Room size', 60.0, 'Bigger rooms ring longer.'),
        _pct('damping', 'Damping', 40.0, 'Soft rooms absorb the treble.'),
        _pct('mix', 'Mix', 30.0, 'Share of the reverberation in the output.'),
        _p('predelay', 'Pre-delay', 0, 100, 10.0, 'ms', 'Gap before the reverberation starts.', 0, 500, 1),
    )),
    EffectSpec('eq', 'Equalizer', 'filter', 'Three-band tone control with optional low and high cut.', (
        _p('low_gain', 'Bass', -18, 18, 0.0, 'dB', 'Low shelf at 200 Hz.', -30, 30, 0.5),
        _p('mid_gain', 'Mid', -18, 18, 0.0, 'dB', 'Peaking band at the mid frequency.', -30, 30, 0.5),
        _p('mid_freq', 'Mid frequency', 200, 5000, 1000.0, 'Hz', 'Centre of the mid band.', 50, 10000, 10),
        _p('mid_q', 'Mid width (Q)', 0.3, 6, 1.0, 'Q', 'Higher Q = narrower mid band.', 0.1, 20, 0.1),
        _p('high_gain', 'Treble', -18, 18, 0.0, 'dB', 'High shelf at 4 kHz.', -30, 30, 0.5),
        _p('lowcut', 'Low cut', 0, 1000, 0.0, 'Hz', 'High-pass below this frequency (0 = off).', 0, 4000, 10),
        _p('highcut', 'High cut', 0, 12000, 0.0, 'Hz', 'Low-pass above this frequency (0 = off).', 0, 20000, 50),
    )),
    EffectSpec('telephone', 'Telephone', 'filter', 'Narrow telephone band with a little line distortion.', (
        _p('low', 'Low edge', 150, 800, 300.0, 'Hz', 'Lowest frequency the line passes.', 50, 2000, 10),
        _p('high', 'High edge', 2000, 5000, 3400.0, 'Hz', 'Highest frequency the line passes.', 1000, 10000, 50),
        _p('drive', 'Distortion', 0, 18, 6.0, 'dB', 'Line and earpiece distortion.', 0, 36, 0.5),
        _pct('noise', 'Line noise', 5.0, 'Hiss on the line.'),
    )),
    EffectSpec('radio', 'Radio', 'filter', 'Old AM radio: band-limited, squashed, with static.', (
        _p('low', 'Low edge', 80, 600, 200.0, 'Hz', 'Lowest frequency the radio passes.', 30, 2000, 10),
        _p('high', 'High edge', 2000, 8000, 4500.0, 'Hz', 'Highest frequency the radio passes.', 1000, 12000, 50),
        _p('drive', 'Distortion', 0, 18, 6.0, 'dB', 'Speaker and tube distortion.', 0, 36, 0.5),
        _pct('static', 'Static', 15.0, 'Hiss and crackle.'),
        _p('compress', 'Compression', 1, 12, 4.0, 'ratio', 'Broadcast compressor ratio.', 1, 40, 0.5),
    )),
    EffectSpec('underwater', 'Underwater', 'space', 'Muffled, warbling, gurgling voice with bubbles.', (
        _pct('depth', 'Depth', 60.0, 'How muffled (deeper = darker).'),
        _pct('warble', 'Warble', 50.0, 'Slow wavering of the pitch.'),
        _pct('gurgle', 'Gurgle', 40.0, 'Fast bubbly loudness flutter.'),
        _pct('bubbles', 'Bubbles', 40.0, 'Rising bubble blips mixed in.'),
    )),
    EffectSpec('sing', 'Sing', 'pitch', 'Sings a melody: each syllable or word gets the next note.', (
        _p('melody', 'Melody', 0, 0, 'scale', 'name', 'Tune from the melody library (voiceforge.sing.melodies).'),
        _choice('unit', 'Notes follow', SING_UNITS, 'auto', 'What moves to the next note: syllables, words, voiced onsets or the tune\'s own tempo (auto = best available).'),
        _p('transpose', 'Transpose', -12, 12, 0.0, 'st', 'Moves the whole tune up or down.', -36, 36, 1),
        _bool('fit_octave', 'Fit octave', 1, 'Move the tune by octaves to sit near the voice\'s own pitch.'),
        _p('glide', 'Glide', 0, 200, 40.0, 'ms', 'Slide time between notes (portamento).', 0, 1000, 1),
        _pct('amount', 'Amount', 100.0, 'How exactly the notes are hit (100 % = exactly).'),
        _p('vib_depth', 'Vibrato depth', 0, 100, 25.0, 'cents', 'Singer\'s vibrato on held notes.', 0, 400, 1),
        _p('vib_rate', 'Vibrato rate', 3, 8, 5.5, 'Hz', 'Singer\'s vibrato speed.', 0.5, 20, 0.1),
        _p('tempo', 'Tempo', 50, 200, 100.0, '%', 'Speed of the tune for "tempo" and "onset" timing.', 10, 400, 1),
        _bool('loop', 'Loop', 1, 'Start the tune again when it runs out of notes.'),
    ), events='syllable or word events when present, voiced onsets otherwise', pitch=True),
    EffectSpec('boing', 'Boing', 'pitch', 'Springy bouncing pitch on every word.', (
        _p('depth', 'Bounce', 0, 12, 5.0, 'st', 'Size of the spring bounce in semitones.', 0, 24, 0.1),
        _p('freq', 'Spring rate', 2, 16, 7.0, 'Hz', 'Bounces per second.', 0.5, 40, 0.1),
        _p('decay', 'Decay', 50, 800, 250.0, 'ms', 'How quickly each bounce dies away.', 10, 3000, 5),
        _p('interval', 'Clock', 200, 1500, 500.0, 'ms', 'Time between bounces when the engine gives no word timings.', 50, 5000, 10),
    ), events=_EVENTS_WORD, pitch=True),
    EffectSpec('deranged', 'Deranged', 'pitch', 'Deranged: unhinged, creepy or manic. "classic" is the 1.0.0 random pitch jumps.', (
        _choice('style', 'Style', STYLE_CHOICES['deranged'], STYLE_CHOICES['deranged'][0], 'unhinged, creepy (low, whispered, then a shout), manic, or classic (the 1.0.0 pitch jumps, same length).'),
        _p('intensity', 'Intensity', 0, 150, 100.0, '%', 'How strong: pitch swings, whispers, shouts and inserted sounds (100 % = as designed). Not used by classic.', 0, 200),
        _p('range', 'Range', 0, 12, 7.0, 'st', 'Classic style only: largest random jump in semitones.', 0, 24, 0.1),
        _p('glide', 'Glide', 0, 300, 60.0, 'ms', 'Classic style only: slide time to each new random pitch.', 0, 2000, 1),
        _p('wobble', 'Wobble', 0, 6, 1.5, 'st', 'Classic style only: extra random wobble within each word.', 0, 12, 0.1),
        _p('interval', 'Clock', 100, 1000, 300.0, 'ms', 'Classic style only: time between jumps when the engine gives no word timings.', 50, 5000, 10),
    ), events=_EVENTS_STYLE, pitch=True),
    EffectSpec('harmony', 'Harmony', 'pitch', 'Adds one or two extra voices at fixed intervals (detuned trio, organum, choir).', (
        _p('voices', 'Extra voices', 1, 2, 2, 'voices', 'How many extra voices are added.', 1, 2),
        _p('interval2', 'Interval 1', -24, 24, 4.0, 'st', 'Pitch of the first extra voice in semitones.', -36, 36, 0.1),
        _p('interval3', 'Interval 2', -24, 24, 7.0, 'st', 'Pitch of the second extra voice in semitones.', -36, 36, 0.1),
        _pct('level', 'Level', 70.0, 'Loudness of the extra voices.'),
        _p('detune', 'Detune', 0, 30, 8.0, 'cents', 'Detunes the extra voices for a thicker sound.', 0, 100, 1),
    ), pitch=True),
]

EFFECTS: dict[str, EffectSpec] = {s.name: s for s in _SPECS}

#: alternative names accepted in chains (old or descriptive spellings)
ALIASES = {'pitch': 'pitch_shift', 'pitchshift': 'pitch_shift', 'ringmod': 'ring_mod', 'ring': 'ring_mod',
           'whisper': 'whisperize', 'bit_crush': 'bitcrush', 'crush': 'bitcrush', 'phone': 'telephone',
           'laugh': 'hysterical', 'laughing': 'hysterical', 'cry': 'crying', 'spring': 'boing',
           'autotune_hard': 'autotune', 'harmonize': 'harmony', 'equalizer': 'eq'}

_META_KEYS = ('effect', 'enabled', 'notes', 'bpm', 'label')


def effect_name(name: str) -> str:
    """Canonical effect name for ``name`` (case-insensitive, accepts :data:`ALIASES`)."""
    k = str(name).strip().lower().replace('-', '_').replace(' ', '_')
    k = ALIASES.get(k, k)
    if k not in EFFECTS:
        raise ValidationError('unknown effect %r' % (name,), ['unknown effect %r (known: %s)' % (name, ', '.join(EFFECTS))])
    return k


def note_number(v: Union[str, int, float]) -> float:
    """MIDI number from 57, '57', 'A3', 'a#2', 'Bb4' (C4 = 60)."""
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    try:
        return float(s)
    except ValueError:
        pass
    if not s or s[0].upper() not in 'CDEFGAB':
        raise ValueError('not a note: %r' % (v,))
    pc = {'C': 0, 'D': 2, 'E': 4, 'F': 5, 'G': 7, 'A': 9, 'B': 11}[s[0].upper()]
    i = 1
    while i < len(s) and s[i] in '#b':
        pc += 1 if s[i] == '#' else -1
        i += 1
    octave = int(s[i:]) if i < len(s) else 4
    return float(12 * (octave + 1) + pc)


def _is_bool(v: Any) -> bool:
    t = type(v)                                                        # Python or numpy bool
    return isinstance(v, bool) or (t.__module__ == 'numpy' and t.__name__ in ('bool', 'bool_'))


def _is_number(v: Any) -> bool:
    return isinstance(v, numbers.Real) and not _is_bool(v)


def _coerce(spec: EffectSpec, p: ParamSpec, v: Any, extreme: bool, problems: list[str]) -> Any:
    where = '%s.%s' % (spec.name, p.key)
    if p.key == 'melody':
        if not isinstance(v, str) or not v.strip():
            problems.append('%s must be a melody name' % where)
            return p.default
        return v.strip()
    if p.is_choice:
        if isinstance(v, str):
            k = v.strip()
            hit = [c for c in p.choices if c.lower() == k.lower()]
            if not hit:
                problems.append('%s must be one of %s, not %r' % (where, ', '.join(p.choices), v))
                return p.default
            return hit[0]
        if not _is_number(v) or not math.isfinite(float(v)):
            problems.append('%s must be one of %s, not %r' % (where, ', '.join(p.choices), v))
            return p.default
        i = int(v)
        if not 0 <= i < len(p.choices):
            problems.append('%s index %d out of range' % (where, i))
            return p.default
        return p.choices[i]
    if p.unit == 'midi' and isinstance(v, str):
        try:
            v = note_number(v)
        except ValueError as e:
            problems.append('%s: %s' % (where, e))
            return p.default
    if _is_bool(v):
        if not p.is_bool:
            problems.append('%s must be a number, not %r (true/false is only for on/off settings)' % (where, v))
            return p.default
        v = int(v)
    elif isinstance(v, str):
        problems.append('%s must be a number, not the text %r' % (where, v))
        return p.default
    elif not _is_number(v):
        problems.append('%s must be a number, not %r' % (where, v))
        return p.default
    x = float(v)
    if not math.isfinite(x):
        problems.append('%s must be finite' % where)
        return p.default
    lo, hi = (p.extreme_min, p.extreme_max) if extreme else (p.min, p.max)
    if x < lo - 1e-9 or x > hi + 1e-9:
        problems.append('%s = %g is outside %g..%g%s' % (where, x, lo, hi, '' if extreme else ' (extreme mode allows %g..%g)'
                                                          % (p.extreme_min, p.extreme_max)))
        x = min(max(x, lo), hi)
    if p.is_int:
        x = float(int(math.floor(x + 0.5)))
    return x


def validate_effect(entry: dict, extreme: bool = False) -> dict:
    """Return a complete copy of one chain entry (defaults filled in, values coerced).

    Raises :class:`ValidationError` (``problems`` lists every issue) for unknown effects or
    parameters and values outside the recommended range (``extreme=False``) or the hard range."""
    if not isinstance(entry, dict):
        raise ValidationError('a chain entry must be a dict', ['chain entry %r is not a dict' % (entry,)])
    if 'effect' not in entry:
        raise ValidationError('a chain entry needs "effect"', ['chain entry without "effect": %r' % (entry,)])
    spec = EFFECTS[effect_name(entry['effect'])]
    problems: list[str] = []
    out: dict = {'effect': spec.name}
    params = entry.get('params') if isinstance(entry.get('params'), dict) else {}
    src = dict(params, **{k: v for k, v in entry.items() if k != 'params'})
    known = {p.key for p in spec.params}
    for k in src:
        if k not in known and k not in _META_KEYS:
            problems.append('%s has no parameter %r (has: %s)' % (spec.name, k, ', '.join(sorted(known))))
    for p in spec.params:
        out[p.key] = _coerce(spec, p, src[p.key], extreme, problems) if p.key in src else p.default
    if spec.name in LEGACY_STYLE_KEYS and 'style' not in src and any(k in src for k in LEGACY_STYLE_KEYS[spec.name]):
        out['style'] = 'classic'
        if 'intensity' not in src and spec.name != 'deranged':
            out['intensity'] = LEGACY_INTENSITY
    if 'enabled' in src and not src['enabled']:
        out['enabled'] = False
    for k in ('notes', 'bpm'):
        if k in src:
            out[k] = src[k]
    if problems:
        raise ValidationError('invalid %s settings: %s' % (spec.name, '; '.join(problems)), problems)
    return out


def validate_chain(chain: Sequence[dict], extreme: bool = False) -> list[dict]:
    """Validate a whole chain (see :func:`validate_effect`); returns the completed copies."""
    if chain is None:
        return []
    if isinstance(chain, dict):
        chain = chain.get('chain', [])
    out, problems = [], []
    for i, e in enumerate(chain):
        try:
            out.append(validate_effect(e, extreme=extreme))
        except ValidationError as err:
            problems += ['effect %d: %s' % (i + 1, p) for p in (err.problems or [str(err)])]
    if problems:
        raise ValidationError('invalid effect chain: ' + '; '.join(problems), problems)
    return out


def choice_index(spec_name: str, key: str, value: Any) -> int:
    """Index of a choice value (as the C library stores it)."""
    p = EFFECTS[spec_name].param(key)
    if isinstance(value, str):
        return [c.lower() for c in p.choices].index(value.lower())
    return int(value)
