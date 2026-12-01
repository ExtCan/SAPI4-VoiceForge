"""Ready-made effect chains in the spirit of the old Macintosh novelty voices (section 10).

Generic names only; the sung presets use public-domain tunes from
:mod:`voiceforge.sing.melodies` (resolved by name when the chain runs or is exported; ``a|b``
lists fallbacks). Every preset is ``{'chain': [...], 'description': str, 'events': str}``;
``events`` says what engine events improve it ('' = none needed).
"""
from __future__ import annotations

from typing import Any

PRESETS: dict[str, dict[str, Any]] = {
    'Laughing': {
        'description': 'Laughs all the way through: ha-ha pitch and loudness pulses with breath.',
        'events': 'word timings place the laughs on words',
        'chain': [{'effect': 'hysterical', 'intensity': 100, 'laugh_rate': 5.0}],
    },
    'Sheep': {
        'description': 'Bleating: a fast, wide vibrato locked to a tremolo, nasal and a little higher.',
        'events': '',
        'chain': [{'effect': 'pitch_shift', 'semitones': 3},
                  {'effect': 'vibrato', 'depth': 120, 'rate': 7.5},
                  {'effect': 'tremolo', 'depth': 60, 'rate': 7.5},
                  {'effect': 'eq', 'mid_gain': 6, 'mid_freq': 1200, 'mid_q': 1.5, 'lowcut': 200}],
    },
    'Underwater': {
        'description': 'Muffled and gurgling, wavering pitch, with bubbles.',
        'events': '',
        'chain': [{'effect': 'underwater', 'depth': 65, 'warble': 60, 'gurgle': 45, 'bubbles': 50}],
    },
    'Spring': {
        'description': 'Boing: every word bounces on a spring.',
        'events': 'word timings start a bounce on each word',
        'chain': [{'effect': 'boing', 'depth': 6, 'freq': 7, 'decay': 300},
                  {'effect': 'echo', 'delay': 110, 'feedback': 20, 'mix': 18}],
    },
    'Deranged': {
        'description': 'Wild random pitch jumps and wobbles.',
        'events': 'word timings move the jumps to word starts',
        'chain': [{'effect': 'deranged', 'range': 9, 'glide': 50, 'wobble': 2, 'interval': 280},
                  {'effect': 'tremolo', 'depth': 15, 'rate': 6}],
    },
    'Alien trio': {
        'description': 'Three detuned, half-flattened voices with a metallic edge.',
        'events': '',
        'chain': [{'effect': 'monotone', 'note': 57, 'fit_octave': 1, 'amount': 60},
                  {'effect': 'harmony', 'voices': 2, 'interval2': 4, 'interval3': -8, 'level': 85, 'detune': 20},
                  {'effect': 'ring_mod', 'freq': 40, 'mix': 30}],
    },
    'Ring-mod robot': {
        'description': 'Flat robotic monotone through a ring modulator.',
        'events': '',
        'chain': [{'effect': 'monotone', 'note': 50, 'fit_octave': 1, 'amount': 90},
                  {'effect': 'ring_mod', 'freq': 55, 'mix': 70}],
    },
    'Bell choir': {
        'description': 'Sings a chime tune in octaves with a bell-like metallic ring.',
        'events': 'syllable or word timings move to the next note',
        'chain': [{'effect': 'sing', 'melody': 'westminster|bells|twinkle', 'glide': 10, 'vib_depth': 0},
                  {'effect': 'harmony', 'voices': 2, 'interval2': 12, 'interval3': 19, 'level': 50, 'detune': 3},
                  {'effect': 'ring_mod', 'freq': 440, 'mix': 25},
                  {'effect': 'reverb', 'room': 80, 'mix': 35}],
    },
    'Organ chant': {
        'description': 'Chants the Dies Irae in parallel fourths and octaves in a big church.',
        'events': 'syllable or word timings move to the next note',
        'chain': [{'effect': 'sing', 'melody': 'dies_irae|chant', 'glide': 60, 'vib_depth': 10},
                  {'effect': 'harmony', 'voices': 2, 'interval2': -5, 'interval3': -12, 'level': 70, 'detune': 4},
                  {'effect': 'chorus', 'voices': 2, 'depth': 1.5, 'rate': 5.5, 'mix': 30},
                  {'effect': 'reverb', 'room': 90, 'mix': 40, 'predelay': 30}],
    },
    'Funeral singer': {
        'description': 'Sings Chopin\'s funeral march, slow vibrato, in a hall.',
        'events': 'syllable or word timings move to the next note',
        'chain': [{'effect': 'sing', 'melody': 'funeral_march|chopin', 'vib_depth': 40, 'vib_rate': 5.0, 'glide': 60},
                  {'effect': 'reverb', 'room': 70, 'mix': 30}],
    },
    'Victory singer': {
        'description': 'Sings a triumphant march tune, bright and strong.',
        'events': 'syllable or word timings move to the next note',
        'chain': [{'effect': 'sing', 'melody': 'pomp_and_circumstance|pomp|elgar|ode_to_joy', 'vib_depth': 30, 'glide': 30},
                  {'effect': 'shout', 'drive': 4, 'brightness': 40, 'lift': 0, 'compression': 3},
                  {'effect': 'reverb', 'room': 50, 'mix': 25}],
    },
    'Cello song': {
        'description': 'Sings In the Hall of the Mountain King low and bowed.',
        'events': 'syllable or word timings move to the next note',
        'chain': [{'effect': 'sing', 'melody': 'mountain_king|grieg', 'transpose': -12, 'vib_depth': 35, 'glide': 25},
                  {'effect': 'rasp', 'jitter': 0.5, 'shimmer': 0.5, 'noise': 15, 'creak': 0},
                  {'effect': 'eq', 'low_gain': 4, 'mid_gain': 3, 'mid_freq': 400, 'high_gain': -6},
                  {'effect': 'reverb', 'room': 50, 'mix': 20}],
    },
    'Raspy old man': {
        'description': 'Low, rough, creaky and breathy, with an old man\'s tremor.',
        'events': '',
        'chain': [{'effect': 'pitch_shift', 'semitones': -2},
                  {'effect': 'rasp', 'jitter': 3, 'shimmer': 2.5, 'noise': 35, 'creak': 45},
                  {'effect': 'tremolo', 'depth': 12, 'rate': 5.5},
                  {'effect': 'eq', 'lowcut': 120, 'high_gain': -3}],
    },
    'Whisper': {
        'description': 'A breathy whisper with the same words.',
        'events': '',
        'chain': [{'effect': 'whisperize', 'amount': 100, 'lowcut': 400}],
    },
    'Shouting': {
        'description': 'Raised, bright, strained and compressed: shouting.',
        'events': '',
        'chain': [{'effect': 'shout'}],
    },
    'Crying': {
        'description': 'Sobbing: shaky falling pitch, catches in the voice and gasps.',
        'events': 'word timings put the sobs on word starts',
        'chain': [{'effect': 'crying', 'intensity': 80}],
    },
    'Hysterical': {
        'description': 'Talking while trying not to laugh: giggle bursts between words.',
        'events': 'word timings put the giggles on word starts',
        'chain': [{'effect': 'hysterical', 'intensity': 70}],
    },
    'Autotune pop': {
        'description': 'Hard-snapped to C major, doubled and shiny.',
        'events': '',
        'chain': [{'effect': 'autotune', 'key': 'C', 'scale': 'major', 'speed': 0, 'amount': 100},
                  {'effect': 'chorus', 'voices': 2, 'depth': 1.5, 'mix': 25},
                  {'effect': 'reverb', 'room': 40, 'mix': 20}],
    },
    'Robot monotone in A': {
        'description': 'Dead flat on the note A (nearest octave), slightly digital.',
        'events': '',
        'chain': [{'effect': 'monotone', 'note': 57, 'fit_octave': 1, 'amount': 100},
                  {'effect': 'bitcrush', 'bits': 8, 'rate': 11025, 'mix': 50}],
    },
    'Chipmunk chorus': {
        'description': 'Three tiny high voices singing along in a chord.',
        'events': '',
        'chain': [{'effect': 'pitch_shift', 'semitones': 12, 'formant': 4},
                  {'effect': 'harmony', 'voices': 2, 'interval2': 4, 'interval3': 7, 'level': 60, 'detune': 10},
                  {'effect': 'chorus', 'voices': 2, 'depth': 2, 'mix': 25}],
    },
    '8-bit': {
        'description': 'Chiptune: pitch stepped to semitones and crushed to a few bits.',
        'events': '',
        'chain': [{'effect': 'autotune', 'key': 'C', 'scale': 'chromatic', 'speed': 0, 'amount': 100},
                  {'effect': 'bitcrush', 'bits': 5, 'rate': 5500, 'mix': 100}],
    },
}


def preset_names() -> list[str]:
    return list(PRESETS)


def preset(name: str) -> dict:
    """The preset called ``name`` (case-insensitive; '-', '_' and spaces are interchangeable)."""
    key = name.strip().lower().replace('_', ' ').replace('-', ' ')
    for k, v in PRESETS.items():
        if k.lower().replace('-', ' ') == key:
            return v
    raise KeyError('no preset %r (have: %s)' % (name, ', '.join(PRESETS)))


def preset_chain(name: str) -> list[dict]:
    """A fresh copy of the preset's chain."""
    return [dict(e) for e in preset(name)['chain']]
