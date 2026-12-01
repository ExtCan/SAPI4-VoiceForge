"""Ready-made character voices for the L&H TTS3000 voices (every language of the pack).

Each preset is an :class:`~voiceforge.lh.design.LHDesign` dict plus the base voice gender it is meant for and a
description.  The English voices also get voice-quality floats (only their build has a voice-quality table);
for the other languages those are dropped automatically.  :func:`for_language` resolves the presets for one
language (``'eng'``, ``'ged'``, ...); :func:`design_for` gives the final :class:`LHDesign`.

Every preset builds and renders in every language (``tests/test_lh_presets.py``).
"""
from __future__ import annotations

import copy

from ..errors import ValidationError
from .design import LHDesign, design_from_dict

#: name -> {label, description, gender ('male'/'female'/None = keep the voice's), design (LHDesign dict),
#: voice_quality (English-only extras), text (a sample line in English)}
PRESETS: dict[str, dict] = {
    'robot': {
        'label': 'Robot',
        'description': 'Flat, buzzy machine voice: no intonation at all, a hard glottal buzz and a slightly '
                       'metallic vocal tract.',
        'gender': None,
        'design': {'intonation': 0.0, 'formant_shift': 0.94, 'speed': 0.9, 'breathiness': -1.0},
        'voice_quality': {'return_decay': 0.02, 'tilt': 0.25, 'shimmer': 0.0, 'oq_jitter': 0.0,
                          'oq_long_period': 0.25, 'oq_short_period': 0.3},
        'text': 'Greetings. I am a robot. All systems are working.',
    },
    'wizard': {
        'label': 'Wizard',
        'description': 'Deep, theatrical old magician: lower pitch, a slightly larger head, slow and very '
                       'expressive, with some breath in the voice.',
        'gender': 'male',
        'design': {'pitch_semitones': -3.0, 'formant_shift': 0.92, 'speed': 0.89, 'intonation': 1.45,
                   'breathiness': 0.3},
        'voice_quality': {'shimmer': 0.15, 'oq_jitter': 0.05},
        'text': 'Behold! The ancient magic awakens once more.',
    },
    'kid': {
        'label': 'Kid',
        'description': 'Small child: high pitch, a short vocal tract, quick and lively.',
        'gender': 'female',
        'design': {'pitch_semitones': 5.0, 'formant_shift': 1.22, 'speed': 1.14, 'intonation': 1.3},
        'voice_quality': {'tilt': 0.75},
        'text': 'Hi! Do you want to play with me? It will be fun!',
    },
    'parrot': {
        'label': 'Parrot',
        'description': 'Squawky cartoon bird: very high and bright, a tiny vocal tract, fast and jumpy.',
        'gender': 'female',
        'design': {'pitch_semitones': 9.0, 'formant_shift': 1.38, 'speed': 1.33, 'intonation': 1.7,
                   'breathiness': -0.5},
        'voice_quality': {'tilt': 0.9, 'return_decay': 0.1},
        'text': 'Hello! Pretty bird! Pretty bird wants a cracker!',
    },
    'giant': {
        'label': 'Giant',
        'description': 'Huge, slow and booming: very low pitch, a long vocal tract and a heavy tempo.',
        'gender': 'male',
        'design': {'pitch_semitones': -7.0, 'formant_shift': 0.78, 'speed': 0.73, 'intonation': 0.8,
                   'gain_db': 2.0},
        'voice_quality': {'tilt': 0.5},
        'text': 'Who is walking across my bridge? I can hear you down there.',
    },
    'old_sage': {
        'label': 'Old sage',
        'description': 'Calm, wise elder: a little lower, slow, breathy and gently shaky.',
        'gender': 'male',
        'design': {'pitch_semitones': -2.0, 'formant_shift': 0.96, 'speed': 0.8, 'intonation': 0.85,
                   'breathiness': 0.45},
        'voice_quality': {'shimmer': 0.25, 'oq_jitter': 0.12, 'p4_scale': 2.0},
        'text': 'Patience, my young friend. Every answer comes in its own time.',
    },
    'alien': {
        'label': 'Alien',
        'description': 'Otherworldly visitor: an unusually small vocal tract with a medium pitch, nearly flat '
                       'melody and a quick, even tempo.',
        'gender': None,
        'design': {'pitch_semitones': 2.0, 'formant_shift': 1.32, 'speed': 1.14, 'intonation': 0.35,
                   'breathiness': 0.2},
        'voice_quality': {'tilt': 0.85, 'return_decay': 0.6},
        'text': 'We come in peace. Take us to your leader.',
    },
    'ghost': {
        'label': 'Ghost',
        'description': 'Airy, whispery spirit: maximum breath noise, soft voice source and a slow, floating '
                       'melody.',
        'gender': None,
        'design': {'pitch_semitones': 1.0, 'speed': 0.8, 'intonation': 1.2, 'breathiness': 1.0, 'gain_db': -3.0},
        'voice_quality': {'p4_scale': 5.0, 'tilt': 0.9, 'return_decay': 0.7},
        'text': 'Who dares to enter this old house? Leave now.',
    },
}


def names() -> list[str]:
    return list(PRESETS)


def get(name: str) -> dict:
    """The preset record (a copy); raises :class:`ValidationError` naming the presets."""
    key = name.strip().lower().replace(' ', '_').replace('-', '_')
    if key not in PRESETS:
        raise ValidationError('unknown L&H preset %r (known: %s)' % (name, ', '.join(PRESETS)))
    return copy.deepcopy(PRESETS[key])


def design_for(name: str, lang: str = 'eng', has_voice_quality: bool | None = None) -> LHDesign:
    """The :class:`LHDesign` of preset ``name`` for language ``lang``.  Voice-quality floats are included only
    for voices that have a voice-quality table (``has_voice_quality``; default: the English voices)."""
    p = get(name)
    d = dict(p['design'])
    vq = has_voice_quality if has_voice_quality is not None else (lang == 'eng')
    if vq and p.get('voice_quality'):
        d['voice_quality'] = dict(p['voice_quality'])
    return design_from_dict(d)


def for_language(lang: str, gender: str | None = None) -> list[dict]:
    """The presets for one language: ``[{id, name, label, description, gender, voice, design (dict), text}]``.
    ``voice`` is the base voice id ('eng/male'); ``gender`` forces a base gender for presets that do not ask for
    one (default: the preset's own, else male)."""
    from .design import design_to_dict
    out = []
    for name, p in PRESETS.items():
        g = p['gender'] or gender or 'male'
        des = design_for(name, lang)
        out.append({'id': '%s/%s' % (lang, name), 'name': name, 'label': p['label'], 'description': p['description'],
                    'gender': g, 'voice': '%s/%s' % (lang, g), 'design': design_to_dict(des), 'text': p['text']})
    return out
