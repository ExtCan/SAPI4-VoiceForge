"""Ready-made :class:`~voiceforge.ms.transform.VoiceDesign` presets for the Microsoft voices.

Every preset works on any of the three stock voices (and on custom voices built on their data);
``PRESET_INFO`` names the base voice it was tuned on and which engine mode gives the intended
sound: ``'voice'`` (the designed voice itself) or the name of one of its CFG variants (``{name}``
stands for the designed voice's name). The engine applies CFG effects only to variant modes, so a
preset whose character comes from an effect (robot, telephone, ...) adds a listed variant; select
it by its GUID (``MSVoice.variant(name)['new_mode_guid']``) in MS Agent, or with
``\\Chr=`` tags where a chr_tag is given.

All presets validate and render in the real engine (tests/test_ms_presets.py); their measured
effects are listed in docs/VOICE_DESIGN.md.

:data:`EXTREME_PRESETS` go past the normal ranges (ARCHITECTURE 16, :mod:`voiceforge.limits`): their
designs carry ``extreme=True``, :func:`names` lists them only while extreme mode is on (or with
``extreme=True``), and every one of them was rendered in the original engine (none is crash-tier).

    >>> from voiceforge.ms import MSVoice, presets, transform
    >>> kid = transform.apply_design(MSVoice.stock('mary'), presets.get('child', name='Kiddo'))
"""
from __future__ import annotations

import copy
import dataclasses
from typing import Dict, List, Optional

from .. import limits
from ..errors import ValidationError
from .transform import VoiceDesign

__all__ = ['PRESETS', 'PRESET_INFO', 'EXTREME_PRESETS', 'EXTREME_INFO', 'TTSAGE', 'get', 'names', 'describe',
           'is_extreme']

# TTSAGE values of the SAPI 4 mode info (ms-header 2.1)
TTSAGE = {'baby': 1, 'toddler': 3, 'child': 6, 'adolescent': 14, 'adult': 30, 'elderly': 70}

PRESETS: Dict[str, VoiceDesign] = {
    'child': VoiceDesign(
        pitch_scale=1.7, formant_shift=1.22, speed_scale=0.95, age=TTSAGE['child'], tilt_db_per_oct=0.5,
        style='Child'),
    'giant': VoiceDesign(
        pitch_scale=0.6, formant_shift=0.78, speed_scale=1.25, tilt_db_per_oct=-1.5, bandwidth_scale=0.85,
        loudness_db=1.0, style='Giant'),
    'elder': VoiceDesign(
        pitch_scale=0.93, formant_shift=0.97, speed_scale=1.18, roughness=0.55, breathiness=0.35,
        tilt_db_per_oct=-1.0, age=TTSAGE['elderly'], style='Elderly'),
    'robot': VoiceDesign(
        pitch_scale=0.95, bandwidth_scale=0.6, speed_scale=1.05, style='Robot',
        variants=[{'name': '{name} Robot', 'effects': ['robot', 'gain:2']},
                  {'name': '{name} Android', 'effects': ['robot2']}]),
    'whisper': VoiceDesign(
        breathiness=0.8, tilt_db_per_oct=1.0, speed_scale=1.08, style='Whisper',
        variants=[{'name': '{name} Whispering', 'effects': ['whisper', 'gain:12'], 'chr_tag': 'Whisper'}]),
    'telephone': VoiceDesign(
        style='Telephone',
        variants=[{'name': '{name} on the Phone', 'effects': ['telephone', 'gain:3']}]),
    'radio': VoiceDesign(
        tilt_db_per_oct=0.5, style='Radio',
        variants=[{'name': '{name} on the Radio', 'effects': ['radio', 'gain:2']},
                  {'name': '{name} Megaphone', 'effects': ['megaphone', 'gain:2']}]),
    'chipmunk': VoiceDesign(
        pitch_scale=2.0, formant_shift=1.35, speed_scale=0.8, tilt_db_per_oct=1.0, style='Chipmunk'),
    'deep-narrator': VoiceDesign(
        pitch_scale=0.78, formant_shift=0.9, speed_scale=1.12, tilt_db_per_oct=-1.5, bandwidth_scale=0.85,
        loudness_db=1.0, style='Narrator',
        variants=[{'name': '{name} in the Hall', 'effects': ['hall']}]),
    'alien': VoiceDesign(
        pitch_scale=1.3, formant_warp=[(500.0, 800.0), (1500.0, 1300.0), (2500.0, 3100.0), (4000.0, 4300.0)],
        bandwidth_scale=0.6, roughness=0.3, style='Alien',
        variants=[{'name': '{name} Transmission', 'effects': ['pipe', 'reverb:2']}]),
    'ghost': VoiceDesign(
        pitch_scale=0.9, breathiness=1.0, speed_scale=1.3, tilt_db_per_oct=-1.0, style='Ghost',
        variants=[{'name': '{name} Haunting', 'effects': ['whisper', 'gain:12', 'space'], 'chr_tag': 'Haunt'},
                  {'name': '{name} Echo', 'effects': ['stadium']}]),
    'monster': VoiceDesign(
        pitch_scale=0.5, formant_shift=0.72, roughness=0.8, speed_scale=1.3, tilt_db_per_oct=-2.0,
        loudness_db=1.0, style='Monster'),
    'cartoon': VoiceDesign(
        pitch_scale=1.4, formant_shift=1.12, speed_scale=0.88, tilt_db_per_oct=0.5, style='Cartoon'),
}

PRESET_INFO: Dict[str, dict] = {
    'child': {'base': 'mary', 'mode': 'voice',
              'description': 'A young child: pitch x1.7 (stored periods rescaled), vocal tract 22% shorter, '
                             'a little faster and brighter; TTSAGE child.'},
    'giant': {'base': 'mike', 'mode': 'voice',
              'description': 'A huge, slow, booming voice: pitch x0.6, formants x0.78, 25% slower, darker and '
                             'with sharper formants.'},
    'elder': {'base': 'mike', 'mode': 'voice',
              'description': 'An old speaker: slightly lower, slower, shimmer/creak (roughness) and some breath, '
                             'darker excitation; TTSAGE elderly.'},
    'robot': {'base': 'sam', 'mode': '{name} Robot',
              'description': 'Robot: the base voice gets sharp formants; the "Robot" variant adds the metallic '
                             '10 ms comb (reverb preset 1) and monotone pitch, the "Android" variant the '
                             'jittered comb (preset 7).'},
    'whisper': {'base': 'mary', 'mode': '{name} Whispering',
                'description': 'Breathy base voice; the "Whispering" variant whispers (all frames noise) with the '
                               'stock high-pass and 12 dB make-up gain, and answers to \\Chr="Whisper"\\.'},
    'telephone': {'base': 'mike', 'mode': '{name} on the Phone',
                  'description': '300-3400 Hz band-pass (127-tap FIR) with +3 dB make-up gain.'},
    'radio': {'base': 'mike', 'mode': '{name} on the Radio',
              'description': 'AM radio (250-4500 Hz, presence peak at 2.5 kHz) and a megaphone variant '
                             '(600-3000 Hz horn, +8 dB at 1.6 kHz).'},
    'chipmunk': {'base': 'mary', 'mode': 'voice',
                 'description': 'Chipmunk: pitch x2, formants x1.35, 20% faster, brighter.'},
    'deep-narrator': {'base': 'mike', 'mode': 'voice',
                      'description': 'Deep documentary narrator: pitch x0.78, formants x0.9, 12% slower, darker '
                                     'with firmer formants; plus a hall variant.'},
    'alien': {'base': 'sam', 'mode': 'voice',
              'description': 'Alien: a non-uniform formant warp (F1 up, F2 down, F3 up), sharp formants, higher '
                             'pitch, a touch of roughness; the "Transmission" variant adds a 700 Hz resonator '
                             'and a comb.'},
    'ghost': {'base': 'mary', 'mode': '{name} Haunting',
              'description': 'Ghost: breathy, slow, lower; the "Haunting" variant whispers (+12 dB) into a 400 ms echo, '
                             'the "Echo" variant uses the stadium reverb.'},
    'monster': {'base': 'mike', 'mode': 'voice',
                'description': 'Monster: an octave down (stored periods rescaled), formants x0.72, rough, slow, '
                               'dark.'},
    'cartoon': {'base': 'sam', 'mode': 'voice',
                'description': 'Cartoon character: pitch x1.4, formants x1.12, quicker and brighter.'},
}


# Extreme presets: values past the normal ranges, each rendered in msttssyn.dll (E1, 2026-12-01).
EXTREME_PRESETS: Dict[str, VoiceDesign] = {
    'abyss': VoiceDesign(
        pitch_scale=0.35, period_scale=2.1, formant_shift=0.5, speed_scale=1.5, tilt_db_per_oct=-6.0, roughness=0.4,
        style='Abyss', extreme=True),
    'helium': VoiceDesign(
        pitch_scale=3.5, formant_shift=2.2, speed_scale=0.7, tilt_db_per_oct=3.0, style='Helium', extreme=True),
    'mosquito': VoiceDesign(
        pitch_scale=8.0, formant_shift=2.5, speed_scale=0.5, bandwidth_scale=0.15, style='Mosquito',
        extreme=True),
    'slow-motion': VoiceDesign(
        pitch_scale=0.6, speed_scale=4.0, formant_shift=0.9, style='Slow motion', extreme=True),
    'blown-speaker': VoiceDesign(
        loudness_db=28.0, tilt_db_per_oct=18.0, roughness=1.5, style='Blown speaker', extreme=True),
}

EXTREME_INFO: Dict[str, dict] = {
    'abyss': {'base': 'mike', 'mode': 'voice',
              'description': 'EXTREME. A voice from the deep: pitch x0.35 (stored periods x2.1, kept below the '
                             'unstable 1024 samples), formants halved (x0.5, past the normal 0.6), slow, dark and '
                             'rough.'},
    'helium': {'base': 'mary', 'mode': 'voice',
               'description': 'EXTREME. Helium balloon: pitch x3.5, formants x2.2 (normal limit 1.6), fast and '
                              'bright.'},
    'mosquito': {'base': 'sam', 'mode': 'voice',
                 'description': 'EXTREME. A tiny whining insect: pitch x8 (normal limit 4), formants x2.5, very '
                                'sharp formants, twice as fast.'},
    'slow-motion': {'base': 'mike', 'mode': 'voice',
                    'description': 'EXTREME. Slow motion: every sound stretched 4 times (the engine repetition '
                                   'limit; normal limit 3), low pitch.'},
    'blown-speaker': {'base': 'sam', 'mode': 'voice',
                      'description': 'EXTREME. A blown loudspeaker: +28 dB into hard clipping, a harsh +18 dB/oct '
                                     'tilt and roughness 1.5 (normal limits 20 dB, 12 dB/oct, 1).'},
}


def _key(preset: str) -> str:
    return preset.strip().lower().replace('_', '-').replace(' ', '-')


def is_extreme(preset: str) -> bool:
    """True for a preset of :data:`EXTREME_PRESETS`."""
    return _key(preset) in EXTREME_PRESETS


def names(extreme: Optional[bool] = None) -> List[str]:
    """Preset names in a stable order; the extreme presets follow while extreme mode is on (``extreme``
    None = the switch of :mod:`voiceforge.limits`)."""
    return list(PRESETS) + (list(EXTREME_PRESETS) if limits.resolve(extreme) else [])


def get(preset: str, **overrides) -> VoiceDesign:
    """A copy of preset ``preset`` (case-insensitive; '_' or ' ' may replace '-') with fields
    replaced by ``overrides`` (e.g. ``name='Kiddo'``). Extreme presets are found in any mode; their
    designs carry ``extreme=True``."""
    key = _key(preset)
    table = PRESETS if key in PRESETS else EXTREME_PRESETS
    if key not in table:
        raise ValidationError('unknown preset %r (choose %s)' % (preset, ', '.join(list(PRESETS) + list(EXTREME_PRESETS))))
    d = copy.deepcopy(table[key])
    fields = {f.name for f in dataclasses.fields(VoiceDesign)}
    bad = sorted(set(overrides) - fields)
    if bad:
        raise ValidationError('unknown VoiceDesign field(s): %s' % ', '.join(bad), bad)
    return dataclasses.replace(d, **overrides)


def describe(name: str) -> dict:
    """{'name', 'description', 'base', 'mode', 'design': design_to_dict(...), 'extreme'} of a preset."""
    from .transform import design_to_dict
    key = _key(name)
    d = get(key)
    info = PRESET_INFO[key] if key in PRESET_INFO else EXTREME_INFO[key]
    return dict(info, name=key, design=design_to_dict(d), extreme=key in EXTREME_PRESETS)
