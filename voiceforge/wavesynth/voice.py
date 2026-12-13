"""A Wave Synth voice: its settings, the presets, checking them, and voice files (.wsv).

A voice is a flat dict of settings (:data:`PARAMS` lists every one, with its range, unit and help). The
numbers are in the units a person thinks in (Hz, %, cents, ms); :func:`to_engine` turns them into the engine
settings the synthesizer works with. Tools have a switch (``vibrato_on``, ``echo_on`` ...) so that turning
one off keeps its settings for later.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ..errors import FormatError, ValidationError
from .engine import ARPEGGIOS, CHORDS

__all__ = ['Param', 'PARAMS', 'PARAM', 'GROUPS', 'TOOLS', 'PRESETS', 'DEFAULT_PRESET', 'READERS', 'LFO_DEPTH',
           'VOICE_EXT', 'VOICE_FORMAT', 'default_voice', 'preset', 'preset_names', 'find_preset', 'validate',
           'tool_on', 'applies', 'adjustable', 'switch_on_value', 'to_engine', 'save_voice', 'load_voice',
           'voice_to_json', 'voice_from_json', 'describe']

VOICE_EXT = '.wsv'
VOICE_FORMAT = 'voiceforge-wavesynth-voice'
VOICE_VERSION = 1

#: the Microsoft voices that can read the text (they set the phones, their lengths and the intonation)
READERS = (('sam', 'Sam'), ('mary', 'Mary'), ('mike', 'Mike'))


@dataclass(frozen=True)
class Param:
    """One setting of a voice. ``kind``: 'choice', 'int', 'float' or 'bool'; ``choices``: (value, label)
    pairs; ``group``: the tab it is on; ``tool``: the switch it belongs to ('' = always used)."""
    key: str
    label: str
    kind: str
    default: Any
    lo: float = 0.0
    hi: float = 0.0
    step: float = 1.0
    unit: str = ''
    choices: Tuple[Tuple[Any, str], ...] = ()
    group: str = ''
    tool: str = ''
    help: str = ''

    def choice_label(self, value: Any) -> str:
        for v, lab in self.choices:
            if v == value:
                return lab
        return str(value)


def _p(key, label, kind, default, lo=0.0, hi=0.0, step=1.0, unit='', choices=(), group='', tool='', help=''):
    return Param(key, label, kind, default, lo, hi, step, unit, tuple(choices), group, tool, help)


#: the tabs of the toolbox, in order: (key, title)
GROUPS = (('sound', 'Sound'), ('voice', 'Voice'), ('pitch', 'Pitch'), ('character', 'Character'),
          ('lfo', 'LFOs'), ('filter', 'Filter'), ('effects', 'Effects'))

_METHODS = (('filters', 'Formant filters (classic)'), ('oscillators', 'Formant oscillators (chip)'),
            ('vocoder', 'Vocoder'))
_BUZZ = (('impulse', 'Impulse (classic)'), ('glottal', 'Glottal (natural)'), ('saw', 'Saw'), ('square', 'Square'),
         ('pulse', 'Pulse'), ('triangle', 'Triangle'), ('sine', 'Sine'), ('none', 'None (whisper)'))
_HISS = (('white', 'White noise'), ('chip', 'Chip noise'), ('chip_metallic', 'Chip noise, metallic'))
_CHIP_WAVES = (('square', 'Square'), ('pulse', 'Pulse'), ('triangle', 'Triangle'), ('sine', 'Sine'))
_CHORDS = (('fifth_octave', 'Root, fifth and octave'), ('octaves', 'Root and octave'), ('major', 'Major chord'),
           ('minor', 'Minor chord'), ('single', 'One note'))
_RATES = ((8000, '8000 Hz'), (11025, '11025 Hz'), (16000, '16000 Hz'), (22050, '22050 Hz'))
_PITCH_MODES = (('smooth', 'Smooth (as spoken)'), ('notes', 'Whole notes'), ('glide', 'Whole notes, gliding'))
_ARPEGGIOS = (('off', 'Off'), ('major', 'Major chord'), ('minor', 'Minor chord'), ('octave', 'Octave'),
              ('fifth_octave', 'Fifth and octave'))
_LFO_TARGETS = (('off', 'Off'), ('pitch', 'Pitch'), ('volume', 'Volume'), ('formants', 'Formants (head size)'),
                ('filter', 'Filter cutoff'), ('pulse_width', 'Pulse width'))
_LFO_SHAPES = (('sine', 'Sine'), ('triangle', 'Triangle'), ('square', 'Square'), ('saw', 'Saw'),
               ('random', 'Random steps'), ('smooth', 'Smooth random'))
_FILTER_MODES = (('lowpass', 'Low-pass'), ('highpass', 'High-pass'), ('bandpass', 'Band-pass'), ('notch', 'Notch'))

#: an LFO's depth is in the unit of what it moves: target -> (unit, highest, default)
LFO_DEPTH: Dict[str, Tuple[str, float, float]] = {
    'off': ('', 1200.0, 120.0), 'pitch': ('cents', 1200.0, 120.0), 'volume': ('%', 100.0, 30.0),
    'formants': ('%', 60.0, 20.0), 'filter': ('octaves', 4.0, 1.5), 'pulse_width': ('%', 45.0, 20.0)}


def _lfo(n: int) -> List[Param]:
    g, t = 'lfo', 'lfo%d' % n
    return [
        _p(t + '_target', 'LFO %d moves' % n, 'choice', 'off', choices=_LFO_TARGETS, group=g,
           help='What LFO %d (a slow oscillator) moves: the pitch, the volume, the formants (the head grows and '
                'shrinks), the filter\'s cutoff (needs the Filter on) or the pulse width (for the Pulse buzz and '
                'the Pulse chip wave). Off: no LFO.' % n),
        _p(t + '_shape', 'Shape', 'choice', 'sine', choices=_LFO_SHAPES, group=g, tool=t,
           help='The wave of the LFO. Random steps: a new value every cycle (sample and hold, the computer '
                'thinking). Smooth random: random values joined smoothly.'),
        _p(t + '_rate', 'Rate', 'float', 3.0, 0.05, 30.0, 0.05, 'Hz', group=g, tool=t,
           help='How many times a second the LFO goes round.'),
        _p(t + '_depth', 'Depth', 'float', 120.0, 0.0, 1200.0, 1.0, '', group=g, tool=t,
           help='How far the LFO moves its target, in the target\'s unit: cents of pitch (100 = a semitone), % of '
                'volume, % of the formants, octaves of the filter\'s cutoff or % of pulse width.'),
    ]


PARAMS: Tuple[Param, ...] = tuple([
    # ---------------------------------------------------------------------------------------- sound
    _p('method', 'Vowels made by', 'choice', 'filters', choices=_METHODS, group='sound',
       help='How the vowels are made. Formant filters: a buzz and a hiss through one resonator per formant, '
            'like the speech chips of the 1980s. Formant oscillators: each formant an oscillator of its own, '
            'like a game console singing (it always buzzes with a chip wave). Vocoder: a formant voice shapes '
            'a chord of saw waves, band by band: the singing robot.'),
    _p('buzz', 'Buzz', 'choice', 'impulse', choices=_BUZZ, group='sound',
       help='The wave that buzzes in the voiced sounds (formant filters only). Impulse: the classic speech '
            'chip. Glottal: like a throat, the most natural. Saw, square, pulse, triangle, sine: brighter or '
            'duller machines. None: a whisper.'),
    _p('pulse_width', 'Pulse width', 'int', 50, 5, 95, 1, '%', group='sound',
       help='How much of each period the Pulse wave is up (the Pulse buzz and the Pulse chip wave). 50 % is '
            'a square; thin pulses sound nasal and reedy.'),
    _p('hiss', 'Hiss', 'choice', 'white', choices=_HISS, group='sound',
       help='The noise of s, f, sh, h and the bursts of p, t, k. White: like breath. Chip noise: the '
            'shift-register noise of old game consoles; metallic is its short, buzzy loop. The chip way always '
            'uses a chip noise.'),
    _p('formants', 'Formants', 'int', 5, 3, 5, 1, '', group='sound',
       help='How many resonators shape the vowels (formant filters and the vocoder). 3 is thinner and more '
            'synthetic; 5 is fuller.'),
    _p('chip_wave', 'Chip wave', 'choice', 'square', choices=_CHIP_WAVES, group='sound',
       help='The wave each formant oscillator plays (formant oscillators only). Square is the classic chip; '
            'triangle is softer; sine is the softest.'),
    _p('chip_frames', 'Chip frames', 'int', 60, 0, 120, 1, 'per s', group='sound',
       help='The chip way changes its sound only this many times a second, like a game console at 60 frames a '
            'second. 0: smooth, no steps.'),
    _p('chip_f2', 'Chip 2nd formant', 'int', 60, 0, 100, 1, '%', group='sound',
       help='The loudness of the second formant\'s oscillator against the first (formant oscillators only). '
            'Louder makes the vowels clearer and brighter.'),
    _p('chip_f3', 'Chip 3rd formant', 'int', 35, 0, 100, 1, '%', group='sound',
       help='The loudness of the third formant\'s oscillator against the first (formant oscillators only).'),
    _p('vocoder_chord', 'Vocoder chord', 'choice', 'fifth_octave', choices=_CHORDS, group='sound',
       help='The notes the vocoder\'s saw waves play over the voice\'s pitch (vocoder only).'),
    _p('vocoder_bands', 'Vocoder bands', 'int', 16, 8, 32, 1, '', group='sound',
       help='How many bands the vocoder splits the voice into (vocoder only). More bands: clearer words; '
            'fewer: more robotic.'),
    _p('rate', 'Sample rate', 'choice', 11025, choices=_RATES, group='sound',
       help='How many samples a second the voice is made at. 8000 is a telephone or an old toy; 22050 is the '
            'clearest. MS Agent plays every rate.'),
    _p('bits', 'Bits', 'int', 16, 4, 16, 1, 'bits', group='sound',
       help='How finely each sample is stored. 16 is clean; 8 is a little gritty; 4 and 5 are the crunchy '
            'sound of old game consoles.'),
    # ---------------------------------------------------------------------------------------- voice
    _p('reader', 'Read by', 'choice', 'sam', choices=READERS, group='voice',
       help='The Microsoft voice that reads the text: it decides the sounds, how long each lasts and how the '
            'pitch moves. The Wave Synth makes the sound itself.'),
    _p('pitch', 'Pitch', 'float', 105.0, 40.0, 400.0, 1.0, 'Hz', group='voice',
       help='How high the voice is (the middle of its pitch). About 100 Hz is a man, 200 Hz a woman, 300 Hz a '
            'child.'),
    _p('intonation', 'Intonation', 'int', 75, 0, 200, 1, '%', group='voice',
       help='How much the pitch goes up and down as the reader says it. 0 % is a monotone robot; 100 % as '
            'read; more is sing-song.'),
    _p('formant_shift', 'Formants', 'int', 100, 70, 140, 1, '%', group='voice',
       help='Moves all the formants. Higher: a smaller head (a child, a cartoon); lower: a bigger one (a '
            'giant, a monster).'),
    _p('speed', 'Speed', 'int', 100, 50, 200, 1, '%', group='voice',
       help='How fast the line is spoken. The lip-sync follows.'),
    _p('breath', 'Breath', 'int', 2, 0, 30, 1, '%', group='voice',
       help='Breath mixed into the voiced sounds (formant filters): a softer, airier voice.'),
    _p('hiss_level', 'Hiss level', 'int', 100, 0, 200, 1, '%', group='voice',
       help='How loud s, f, sh and the other hissing sounds are against the vowels (formant filters).'),
    _p('drift', 'Pitch drift', 'float', 0.0, 0.0, 100.0, 1.0, '%', group='voice',
       help='The pitch wanders a little at random, as a real voice never holds still (formant filters).'),
    # ---------------------------------------------------------------------------------------- pitch
    _p('pitch_mode', 'Pitch moves', 'choice', 'smooth', choices=_PITCH_MODES, group='pitch',
       help='Smooth: the pitch slides as in speech. Whole notes: it jumps from note to note, like a keyboard '
            '(the chip voices). Whole notes, gliding: the notes slide into each other.'),
    _p('glide_time', 'Glide time', 'int', 40, 5, 300, 1, 'ms', group='pitch',
       help='How long a glide from one note to the next takes (Whole notes, gliding).'),
    _p('vibrato_on', 'Vibrato', 'bool', False, group='pitch', tool='vibrato',
       help='A singer\'s vibrato: the pitch wavers up and down.'),
    _p('vibrato_depth', 'Depth', 'float', 35.0, 0.0, 200.0, 1.0, 'cents', group='pitch', tool='vibrato',
       help='How far the vibrato moves the pitch, up and down (100 cents = a semitone).'),
    _p('vibrato_rate', 'Rate', 'float', 5.5, 1.0, 12.0, 0.1, 'Hz', group='pitch', tool='vibrato',
       help='How many times a second the vibrato wavers.'),
    _p('vibrato_delay', 'Delay', 'float', 0.18, 0.0, 1.5, 0.01, 's', group='pitch', tool='vibrato',
       help='How long each sound is held before the vibrato starts (then it fades in), as singers do. 0: from '
            'the start.'),
    _p('arpeggio', 'Arpeggio', 'choice', 'off', choices=_ARPEGGIOS, group='pitch', tool='arpeggio',
       help='The chip chord: the pitch steps very fast through the notes of a chord, as old game consoles '
            'played chords on one channel.'),
    _p('arpeggio_rate', 'Arpeggio rate', 'float', 50.0, 5.0, 100.0, 1.0, 'notes/s', group='pitch',
       tool='arpeggio', help='How many notes of the arpeggio a second (50: one per frame of a game console).'),
    # ---------------------------------------------------------------------------------------- character
    _p('shaky_on', 'Shaky voice', 'bool', False, group='character', tool='shaky',
       help='A quavering, old voice: a tremor in the pitch and the loudness, and rough pulses.'),
    _p('shaky', 'Amount', 'int', 50, 0, 100, 1, '%', group='character', tool='shaky',
       help='How shaky the voice is.'),
    _p('creak_on', 'Creak', 'bool', False, group='character', tool='creak',
       help='Vocal fry: the voice drops into a low, uneven creak at the end of each phrase.'),
    _p('creak', 'Amount', 'int', 50, 0, 100, 1, '%', group='character', tool='creak',
       help='How much the ends of phrases creak.'),
    _p('growl_on', 'Growl', 'bool', False, group='character', tool='growl',
       help='A rough, growling voice: every other pulse is louder (formant filters).'),
    _p('growl', 'Amount', 'int', 50, 0, 100, 1, '%', group='character', tool='growl',
       help='How rough the growl is.'),
    _p('tremolo_on', 'Tremolo', 'bool', False, group='character', tool='tremolo',
       help='The volume pulses up and down.'),
    _p('tremolo_depth', 'Depth', 'int', 40, 0, 100, 1, '%', group='character', tool='tremolo',
       help='How far the volume dips.'),
    _p('tremolo_rate', 'Rate', 'float', 7.0, 0.5, 20.0, 0.1, 'Hz', group='character', tool='tremolo',
       help='How many times a second the volume pulses.'),
    # ---------------------------------------------------------------------------------------- LFOs
] + _lfo(1) + _lfo(2) + [
    # ---------------------------------------------------------------------------------------- filter
    _p('filter_on', 'Filter', 'bool', False, group='filter', tool='filter',
       help='A resonant filter on the whole voice, as on a synthesizer.'),
    _p('filter_mode', 'Kind', 'choice', 'lowpass', choices=_FILTER_MODES, group='filter', tool='filter',
       help='Low-pass: only the low sounds through (muffled, through a wall). High-pass: only the high sounds '
            '(a tiny speaker). Band-pass: a band around the cutoff (a telephone, a radio). Notch: everything but '
            'that band.'),
    _p('filter_cutoff', 'Cutoff', 'float', 1500.0, 100.0, 8000.0, 10.0, 'Hz', group='filter', tool='filter',
       help='Where the filter starts to work (the middle of the band for band-pass and notch). An LFO can move '
            'it.'),
    _p('filter_resonance', 'Resonance', 'float', 1.0, 0.5, 20.0, 0.1, '', group='filter', tool='filter',
       help='How much the filter rings at the cutoff. 0.7 is flat; 5 and up whistles (with an LFO on the '
            'cutoff: the wah-wah).'),
    # ---------------------------------------------------------------------------------------- effects
    _p('ring_on', 'Ring modulator', 'bool', False, group='effects', tool='ring',
       help='Multiplies the voice by a tone: the metallic robot voice.'),
    _p('ring_hz', 'Tone', 'float', 38.0, 5.0, 400.0, 1.0, 'Hz', group='effects', tool='ring',
       help='The tone the voice is multiplied by. Low is a rattle; high is a bell.'),
    _p('ring_depth', 'Depth', 'int', 60, 0, 100, 1, '%', group='effects', tool='ring',
       help='How much of the voice goes through the ring modulator.'),
    _p('tincan_on', 'Tin can', 'bool', False, group='effects', tool='tincan',
       help='A very short echo that rings: the voice in a tin can or a robot\'s chest.'),
    _p('tincan_ms', 'Size', 'float', 9.0, 1.0, 30.0, 0.5, 'ms', group='effects', tool='tincan',
       help='The length of the echo: small cans ring high, big ones low.'),
    _p('tincan_feedback', 'Ring', 'int', 55, 0, 90, 1, '%', group='effects', tool='tincan',
       help='How long the can rings.'),
    _p('chorus_on', 'Chorus', 'bool', False, group='effects', tool='chorus',
       help='Three copies of the voice, a little late and wavering: a choir of one.'),
    _p('chorus_mix', 'Mix', 'int', 50, 0, 100, 1, '%', group='effects', tool='chorus',
       help='How much of the copies is heard.'),
    _p('chorus_depth', 'Depth', 'float', 3.0, 0.5, 10.0, 0.5, 'ms', group='effects', tool='chorus',
       help='How much the copies waver.'),
    _p('flanger_on', 'Flanger', 'bool', False, group='effects', tool='flanger',
       help='A very short echo that sweeps up and down: the jet plane.'),
    _p('flanger_rate', 'Rate', 'float', 0.3, 0.05, 5.0, 0.05, 'Hz', group='effects', tool='flanger',
       help='How many times a second the sweep goes round.'),
    _p('flanger_feedback', 'Feedback', 'int', 60, 0, 90, 1, '%', group='effects', tool='flanger',
       help='How strongly it whooshes.'),
    _p('flanger_mix', 'Mix', 'int', 60, 0, 100, 1, '%', group='effects', tool='flanger',
       help='How much of the sweep is heard.'),
    _p('echo_on', 'Echo', 'bool', False, group='effects', tool='echo',
       help='An echo with repeats: a hall, a canyon or a stadium speaker. It does not make the line longer, '
            'so the last repeats are cut.'),
    _p('echo_delay', 'Delay', 'int', 180, 30, 1000, 10, 'ms', group='effects', tool='echo',
       help='The time between the repeats.'),
    _p('echo_feedback', 'Repeats', 'int', 35, 0, 90, 1, '%', group='effects', tool='echo',
       help='How loud each repeat is against the one before.'),
    _p('echo_mix', 'Mix', 'int', 35, 0, 100, 1, '%', group='effects', tool='echo',
       help='How loud the echo is.'),
    _p('glitch_on', 'Glitch', 'bool', False, group='effects', tool='glitch',
       help='Now and then a short piece stutters, as a broken machine or a scratched record.'),
    _p('glitch_amount', 'Amount', 'int', 50, 0, 100, 1, '%', group='effects', tool='glitch',
       help='How often it stutters.'),
])

PARAM: Dict[str, Param] = {p.key: p for p in PARAMS}

#: the tools with a switch: tool -> the setting that turns it on (an arpeggio and an LFO are on when
#: their choice is not 'off')
TOOLS: Dict[str, str] = {'vibrato': 'vibrato_on', 'arpeggio': 'arpeggio', 'shaky': 'shaky_on',
                         'creak': 'creak_on', 'growl': 'growl_on', 'tremolo': 'tremolo_on',
                         'lfo1': 'lfo1_target', 'lfo2': 'lfo2_target', 'filter': 'filter_on', 'ring': 'ring_on',
                         'tincan': 'tincan_on', 'chorus': 'chorus_on', 'flanger': 'flanger_on',
                         'echo': 'echo_on', 'glitch': 'glitch_on'}


def default_voice() -> dict:
    """Every setting at its default: the Classic voice."""
    return {p.key: p.default for p in PARAMS}


# ============================================================================================= presets
_SMOOTH = dict(buzz='glottal', rate=22050, pitch=110.0, intonation=100, breath=6, drift=4.0, vibrato_on=True,
               vibrato_depth=6.0, vibrato_rate=5.5, vibrato_delay=0.0)
_CHIP = dict(method='oscillators', chip_wave='square', bits=4, pitch=175.0, intonation=100, pitch_mode='notes',
             chip_frames=60)
_ROBOT = dict(buzz='saw', rate=16000, pitch=92.0, intonation=0, formants=4, breath=0, ring_on=True, ring_hz=38.0,
              ring_depth=85, tincan_on=True, tincan_ms=9.0, tincan_feedback=50)
_VOCODER = dict(method='vocoder', rate=16000, pitch=98.0, intonation=60, vocoder_chord='fifth_octave',
                vocoder_bands=16, formants=4, pitch_mode='notes', breath=0)

#: the presets: name -> the settings that differ from the defaults (Classic). The first nine are the voices
#: of the first round, the rest mix the tools; all were approved by ear.
PRESETS: Dict[str, dict] = {
    'Classic': {},
    'Classic higher': dict(pitch=185.0, intonation=85, formants=4, formant_shift=117, breath=5),
    'Smooth': dict(_SMOOTH),
    'Chip': dict(_CHIP),
    'Chip soft': dict(_CHIP, chip_wave='triangle', bits=5, pitch=196.0, chip_f2=75, chip_f3=45),
    'Robot': dict(_ROBOT),
    'Toy': dict(buzz='pulse', pulse_width=30, hiss='chip', rate=8000, bits=8, pitch=135.0, intonation=45,
                formants=4, speed=108, breath=0),
    'Whisper': dict(buzz='none', rate=22050, pitch=110.0, intonation=100, breath=0),
    'Vocoder': dict(_VOCODER),
    'Vocoder octaves': dict(_VOCODER, vocoder_chord='octaves'),
    'Old timer': dict(_SMOOTH, pitch=96.0, intonation=80, drift=0.0, vibrato_on=False, shaky_on=True, shaky=55,
                      creak_on=True, creak=50, speed=94),
    'Alien': dict(pitch=150.0, intonation=120, formant_shift=108,
                  lfo1_target='formants', lfo1_shape='smooth', lfo1_rate=2.5, lfo1_depth=22.0,
                  lfo2_target='pitch', lfo2_shape='sine', lfo2_rate=6.5, lfo2_depth=70.0),
    'Radio': dict(_SMOOTH, vibrato_on=False, filter_on=True, filter_mode='bandpass', filter_cutoff=1700.0,
                  filter_resonance=1.0, echo_on=True, echo_delay=70, echo_feedback=20, echo_mix=15),
    'Arcade': dict(_CHIP, chip_wave='pulse', pulse_width=25, pitch_mode='glide', glide_time=30,
                   lfo1_target='pulse_width', lfo1_shape='triangle', lfo1_rate=0.8, lfo1_depth=18.0),
    'Monster': dict(buzz='saw', pitch=62.0, intonation=60, formant_shift=82, growl_on=True, growl=50,
                    creak_on=True, creak=40, filter_on=True, filter_mode='lowpass', filter_cutoff=2600.0,
                    filter_resonance=0.9),
    'Broken robot': dict(_ROBOT, glitch_on=True, glitch_amount=60,
                         lfo1_target='pitch', lfo1_shape='random', lfo1_rate=6.0, lfo1_depth=250.0),
}
DEFAULT_PRESET = 'Classic'


def preset_names() -> List[str]:
    return list(PRESETS)


def _slug(s: str) -> str:
    return re.sub(r'[^a-z0-9]+', '', s.lower())


def find_preset(name: str) -> Optional[str]:
    """The preset called ``name`` (case, spaces and punctuation ignored: 'chip-soft' finds 'Chip soft')."""
    want = _slug(name)
    for n in PRESETS:
        if _slug(n) == want:
            return n
    return None


def preset(name: str) -> dict:
    """The full settings of a preset."""
    found = find_preset(name)
    if found is None:
        raise ValidationError('no Wave Synth preset called %r (there are: %s)' % (name, ', '.join(PRESETS)))
    return validate(dict(default_voice(), **PRESETS[found]))


# ============================================================================================= checking
_TRUE = ('1', 'true', 'yes', 'on')
_FALSE = ('0', 'false', 'no', 'off')


def _coerce(p: Param, value: Any) -> Any:
    if p.kind == 'bool':
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)) and value in (0, 1):
            return bool(value)
        if isinstance(value, str) and value.strip().lower() in _TRUE + _FALSE:
            return value.strip().lower() in _TRUE
        raise ValidationError('%s must be on or off (got %r)' % (p.key, value))
    if p.kind == 'choice':
        values = [v for v, _ in p.choices]
        if isinstance(values[0], int) and not isinstance(value, bool):
            try:
                value = int(float(value))
            except (TypeError, ValueError):
                pass
        elif isinstance(value, str):
            low = value.strip().lower()
            for v, lab in p.choices:
                if low in (str(v).lower(), lab.lower()):
                    value = v
                    break
        if value not in values:
            raise ValidationError('%s must be one of %s (got %r)' % (p.key, ', '.join(map(str, values)), value))
        return value
    try:
        x = float(value)
    except (TypeError, ValueError):
        raise ValidationError('%s must be a number (got %r)' % (p.key, value)) from None
    if isinstance(value, bool) or x != x or x in (float('inf'), float('-inf')):
        raise ValidationError('%s must be a number (got %r)' % (p.key, value))
    x = min(max(x, float(p.lo)), float(p.hi))
    return int(round(x)) if p.kind == 'int' else x


def validate(voice: Optional[dict], strict: bool = False) -> dict:
    """Every setting present, of the right kind and in its range (numbers are clamped). Missing settings get
    their defaults. ``strict``: an unknown setting is an error (else it is dropped)."""
    if voice is None:
        voice = {}
    if not isinstance(voice, dict):
        raise ValidationError('a Wave Synth voice is a set of named settings (got %s)' % type(voice).__name__)
    if strict:
        unknown = sorted(k for k in voice if k not in PARAM)
        if unknown:
            raise ValidationError('unknown Wave Synth setting%s: %s' % ('s' if len(unknown) > 1 else '',
                                                                      ', '.join(unknown)))
    out = {}
    for p in PARAMS:
        out[p.key] = _coerce(p, voice[p.key]) if p.key in voice else p.default
    for n in (1, 2):                                   # an LFO's depth is in its target's unit
        hi = LFO_DEPTH[out['lfo%d_target' % n]][1]
        out['lfo%d_depth' % n] = min(out['lfo%d_depth' % n], hi)
    return out


def tool_on(voice: dict, tool: str) -> bool:
    """Is the tool (a key of :data:`TOOLS`) switched on?"""
    v = voice.get(TOOLS[tool])
    return v not in (False, 'off', None)


def switch_on_value(tool: str) -> Any:
    """What a tool's switch is set to when the program switches the tool on (one of its settings was changed
    while it was off): on for a check box, the first choice that is not Off for a list (an LFO then moves the
    pitch, the arpeggio plays a major chord)."""
    p = PARAM[TOOLS[tool]]
    if p.kind == 'bool':
        return True
    return next(v for v, _ in p.choices if v != 'off')


def adjustable(voice: dict) -> Dict[str, bool]:
    """Which settings the program lets you change (it greys out the others): those that change the sound
    (:func:`applies`), and a tool's settings while the tool is off as well, since changing one of them
    switches the tool on (:func:`switch_on_value`). A tool that cannot work with the way the vowels are made
    stays greyed out with its settings (the growl is part of the formant filters, for example)."""
    v = validate(voice)
    out = applies(v)
    on = dict(v)
    for tool, key in TOOLS.items():
        if not tool_on(v, tool):
            on[key] = switch_on_value(tool)
    could = applies(on)
    for p in PARAMS:
        if p.tool and TOOLS[p.tool] != p.key:
            out[p.key] = could[p.key]
    return out


def applies(voice: dict) -> Dict[str, bool]:
    """Which settings change the sound of ``voice`` as it is set: a tool's settings while its switch is on,
    and the settings of one way of making the vowels (the buzz, breath, drift and growl belong to the formant
    filters, the chip settings to the oscillators, the chord and bands to the vocoder; the pulse width to the
    Pulse buzz and the Pulse chip wave). The program greys out what :func:`adjustable` says cannot be
    changed."""
    v = validate(voice)
    m = v['method']
    filt, osc, voc = m == 'filters', m == 'oscillators', m == 'vocoder'
    out = {p.key: True for p in PARAMS}
    out.update(buzz=filt, breath=filt, drift=filt, growl_on=filt, formants=not osc, hiss_level=not osc,
               chip_wave=osc, chip_frames=osc, chip_f2=osc, chip_f3=osc, vocoder_chord=voc, vocoder_bands=voc,
               pulse_width=(filt and v['buzz'] == 'pulse') or (osc and v['chip_wave'] == 'pulse'),
               glide_time=v['pitch_mode'] == 'glide')
    for p in PARAMS:
        if p.tool and TOOLS[p.tool] != p.key:
            out[p.key] = out[p.key] and out[TOOLS[p.tool]] and tool_on(v, p.tool)
    return out


# ============================================================================================= to the engine
_LFO_ENGINE_TARGET = {'pitch': 'pitch', 'volume': 'volume', 'formants': 'formants', 'filter': 'filter',
                      'pulse_width': 'duty'}


def _lfo_depth(target: str, depth: float) -> float:
    if target in ('pitch', 'filter'):
        return float(depth)                            # cents, octaves
    return depth / 100                                 # % of volume, formants, pulse width


def to_engine(voice: dict) -> dict:
    """The engine settings for a voice (see :mod:`voiceforge.wavesynth.engine`)."""
    v = validate(voice)
    e: Dict[str, Any] = {
        'mode': v['method'], 'rate': int(v['rate']), 'bits': int(v['bits']),
        'pitch': float(v['pitch']), 'intonation': v['intonation'] / 100, 'formant_scale': v['formant_shift'] / 100,
        'speed': v['speed'] / 100, 'breath': v['breath'] / 100, 'hiss': v['hiss_level'] / 100,
        'formants': int(v['formants']), 'source': v['buzz'], 'duty': v['pulse_width'] / 100,
        'noise': {'white': 'white', 'chip': 'lfsr', 'chip_metallic': 'lfsr_short'}[v['hiss']],
        'wave': v['chip_wave'], 'frame_hz': float(v['chip_frames']),
        'formant_amps': (1.0, v['chip_f2'] / 100, v['chip_f3'] / 100),
        'short_noise': v['hiss'] == 'chip_metallic',
        'chord': CHORDS[v['vocoder_chord']], 'bands': int(v['vocoder_bands']),
    }
    if v['drift']:
        e['jitter'] = v['drift'] / 1000
    mode = v['pitch_mode']
    e['semitones'] = mode != 'smooth'
    if mode == 'glide':
        e['glide_time'] = v['glide_time'] / 1000
    if v['vibrato_on'] and v['vibrato_depth']:
        e['vibrato'] = float(v['vibrato_depth'])
        e['vibrato_rate'] = float(v['vibrato_rate'])
        if v['vibrato_delay'] > 0 or mode != 'smooth':  # a singer's vibrato (after the notes are set)
            e['vibrato_delay'] = float(v['vibrato_delay'])
    if v['arpeggio'] != 'off':
        e['arpeggio'] = {'notes': ARPEGGIOS[v['arpeggio']], 'rate': float(v['arpeggio_rate'])}
    for tool in ('shaky', 'creak', 'growl'):
        if v[tool + '_on'] and v[tool]:
            e[tool] = v[tool] / 100
    if v['tremolo_on']:
        e['tremolo'] = {'depth': v['tremolo_depth'] / 100, 'rate': float(v['tremolo_rate'])}
    for n, key in ((1, 'lfo'), (2, 'lfo2')):
        t = v['lfo%d_target' % n]
        if t != 'off' and v['lfo%d_depth' % n]:
            e[key] = {'target': _LFO_ENGINE_TARGET[t], 'shape': v['lfo%d_shape' % n],
                      'rate': float(v['lfo%d_rate' % n]), 'depth': _lfo_depth(t, v['lfo%d_depth' % n])}
    if v['filter_on']:
        e['filter'] = {'mode': v['filter_mode'], 'cutoff': float(v['filter_cutoff']),
                       'resonance': float(v['filter_resonance'])}
    if v['ring_on']:
        e['ring'] = float(v['ring_hz'])
        e['ring_depth'] = v['ring_depth'] / 100
    if v['tincan_on']:
        e['comb'] = v['tincan_ms'] / 1000
        e['comb_fb'] = v['tincan_feedback'] / 100
    if v['chorus_on']:
        e['chorus'] = {'mix': v['chorus_mix'] / 100, 'depth': v['chorus_depth'] / 1000}
    if v['flanger_on']:
        e['flanger'] = {'rate': float(v['flanger_rate']), 'feedback': v['flanger_feedback'] / 100,
                        'mix': v['flanger_mix'] / 100}
    if v['echo_on']:
        e['echo'] = {'delay': v['echo_delay'] / 1000, 'feedback': v['echo_feedback'] / 100,
                     'mix': v['echo_mix'] / 100}
    if v['glitch_on']:
        e['glitch'] = {'amount': v['glitch_amount'] / 100}
    return e


def describe(voice: dict) -> str:
    """One line about a voice: how it makes its vowels and the tools that are on."""
    v = validate(voice)
    m = PARAM['method'].choice_label(v['method'])
    on = [t for t in TOOLS if tool_on(v, t)]
    names = {'vibrato': 'vibrato', 'arpeggio': 'arpeggio', 'shaky': 'shaky voice', 'creak': 'creak',
             'growl': 'growl', 'tremolo': 'tremolo', 'lfo1': 'LFO 1', 'lfo2': 'LFO 2', 'filter': 'filter',
             'ring': 'ring modulator', 'tincan': 'tin can', 'chorus': 'chorus', 'flanger': 'flanger',
             'echo': 'echo', 'glitch': 'glitch'}
    return '%s, %d Hz, pitch %g Hz%s' % (m, v['rate'], v['pitch'],
                                       ('; ' + ', '.join(names[t] for t in on)) if on else '')


# ============================================================================================= files
def voice_to_json(voice: dict, name: str = '') -> str:
    v = validate(voice)
    doc = {'format': VOICE_FORMAT, 'version': VOICE_VERSION, 'name': str(name or ''), 'settings': v}
    return json.dumps(doc, indent=2, ensure_ascii=False) + '\n'


def voice_from_json(text: str) -> Tuple[dict, str]:
    """(settings, name) from a voice file's text. Settings it does not know (from a newer VoiceForge) are
    dropped; missing ones get their defaults."""
    try:
        doc = json.loads(text)
    except ValueError as e:
        raise FormatError('not a Wave Synth voice file: %s' % e) from e
    if not isinstance(doc, dict) or doc.get('format') != VOICE_FORMAT:
        raise FormatError('not a Wave Synth voice file (format %r)' % (doc.get('format') if isinstance(doc, dict)
                                                                         else None))
    if not isinstance(doc.get('version'), int) or doc['version'] > VOICE_VERSION:
        raise FormatError('this Wave Synth voice file is version %r; this VoiceForge reads version %d and '
                          'older' % (doc.get('version'), VOICE_VERSION))
    settings = doc.get('settings')
    if not isinstance(settings, dict):
        raise FormatError('the voice file has no settings')
    return validate(settings), str(doc.get('name') or '')


def save_voice(path: str, voice: dict, name: str = '') -> str:
    """Write a voice file (.wsv, JSON); returns the path."""
    text = voice_to_json(voice, name)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)
    os.replace(tmp, path)
    return path


def load_voice(path: str) -> Tuple[dict, str]:
    """(settings, name) of a voice file; the name falls back to the file's name."""
    with open(path, encoding='utf-8') as f:
        settings, name = voice_from_json(f.read())
    return settings, name or os.path.splitext(os.path.basename(path))[0]
