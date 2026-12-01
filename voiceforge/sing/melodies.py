"""A small library of PUBLIC-DOMAIN tunes as note data (ARCHITECTURE.md section 13).

Only melodies are stored here, in :mod:`voiceforge.sing.melody` notation: no lyrics, no
arrangements, no recordings. Every tune is old enough to be in the public domain everywhere (the
composers died more than 70 years ago, or the tune is traditional / anonymous). The note data was
written for VoiceForge from the well-known themes; ``info(name)['notes_about']`` says which part
of the piece it covers.

    >>> from voiceforge.sing import melodies
    >>> melodies.names()
    ['dies_irae', 'frere_jacques', 'funeral_march', 'mountain_king', 'ode_to_joy', 'scale', 'twinkle', 'westminster']
    >>> m = melodies.get('ode_to_joy', tempo=100)

Lyrics are always supplied by the user (:func:`voiceforge.sing.lyrics.assign_lyrics`). Aliases
(``'chopin'``, ``'grieg'``, ``'bells'`` ...) are accepted by :func:`get` and :func:`info`.
"""
from __future__ import annotations

from typing import Dict, List, Optional

from ..errors import FormatError
from .melody import Melody, parse_notation

__all__ = ['MELODIES', 'ALIASES', 'names', 'get', 'info', 'catalog']

#: name -> metadata + notation. ``tempo`` is the suggested quarter-note tempo.
MELODIES: Dict[str, dict] = {
    'scale': {
        'title': 'C major scale',
        'composer': '-',
        'year': '-',
        'license': 'public domain (a scale is not a work)',
        'notes_about': 'one octave up and down from middle C',
        'tempo': 100, 'key': 'C', 'time': (4, 4),
        'notation': 'C4/4 D4 E4 F4 | G4 A4 B4 C5 | B4 A4 G4 F4 | E4 D4 C4/2',
    },
    'twinkle': {
        'title': 'Twinkle Twinkle (Ah! vous dirai-je, maman)',
        'composer': 'traditional French melody',
        'year': '1761',
        'license': 'public domain (traditional, 18th century)',
        'notes_about': 'the whole tune (three phrases, the first repeated at the end)',
        'tempo': 100, 'key': 'C', 'time': (4, 4),
        'notation': ('C4/4 C4 G4 G4 | A4 A4 G4/2 | F4/4 F4 E4 E4 | D4 D4 C4/2 | '
                     'G4/4 G4 F4 F4 | E4 E4 D4/2 | G4/4 G4 F4 F4 | E4 E4 D4/2 | '
                     'C4/4 C4 G4 G4 | A4 A4 G4/2 | F4/4 F4 E4 E4 | D4 D4 C4/2'),
    },
    'ode_to_joy': {
        'title': 'Ode to Joy (Symphony No. 9, finale theme)',
        'composer': 'Ludwig van Beethoven',
        'year': '1824',
        'license': 'public domain (composer died 1827)',
        'notes_about': 'the 16-bar theme in D major, in its common simple form',
        'tempo': 110, 'key': 'D', 'time': (4, 4),
        'notation': ('F#4/4 F#4 G4 A4 | A4 G4 F#4 E4 | D4 D4 E4 F#4 | F#4/4. E4/8 E4/2 | '
                     'F#4/4 F#4 G4 A4 | A4 G4 F#4 E4 | D4 D4 E4 F#4 | E4/4. D4/8 D4/2 | '
                     'E4/4 E4 F#4 D4 | E4 F#4/8 G4 F#4/4 D4 | E4 F#4/8 G4 F#4/4 E4 | D4 E4 A3/2 | '
                     'F#4/4 F#4 G4 A4 | A4 G4 F#4 E4 | D4 D4 E4 F#4 | E4/4. D4/8 D4/2'),
    },
    'mountain_king': {
        'title': 'In the Hall of the Mountain King (Peer Gynt)',
        'composer': 'Edvard Grieg',
        'year': '1875',
        'license': 'public domain (composer died 1907)',
        'notes_about': 'the opening four-bar theme in B minor, played twice',
        'tempo': 120, 'key': 'Bm', 'time': (4, 4),
        'notation': ('B3/8 C#4 D4 E4 F#4 D4 F#4/4 | E#4/8 C#4 E#4/4 E4/8 C4 E4/4 | '
                     'B3/8 C#4 D4 E4 F#4 D4 F#4 B4 | A4 F#4 D4 F#4 A4/2 | '
                     'B3/8 C#4 D4 E4 F#4 D4 F#4/4 | E#4/8 C#4 E#4/4 E4/8 C4 E4/4 | '
                     'B3/8 C#4 D4 E4 F#4 D4 F#4 B4 | A4 F#4 D4 F#4 A4/2'),
    },
    'funeral_march': {
        'title': 'Funeral March (Piano Sonata No. 2, third movement)',
        'composer': 'Frederic Chopin',
        'year': '1837',
        'license': 'public domain (composer died 1849)',
        'notes_about': 'the opening two-bar theme in B-flat minor and its repeat',
        'tempo': 54, 'key': 'Bbm', 'time': (4, 4),
        'notation': ('Bb3/4 Bb3/8. Bb3/16 Bb3/2 | Db4/8. C4/16 C4/8. Bb3/16 Bb3/8. A3/16 Bb3/4 | '
                     'Bb3/4 Bb3/8. Bb3/16 Bb3/2 | Db4/8. C4/16 C4/8. Bb3/16 Bb3/8. A3/16 Bb3/2'),
    },
    'dies_irae': {
        'title': 'Dies irae (sequence chant)',
        'composer': 'Gregorian chant, anonymous',
        'year': '13th century',
        'license': 'public domain (medieval chant)',
        'notes_about': 'the first two lines of the chant melody in D dorian, in even note values',
        'tempo': 80, 'key': 'D dorian', 'time': (4, 4),
        'notation': ('F4/4 E4 F4 D4 E4 C4 D4 D4/2 R/4 '
                     'F4/4 F4 G4 F4 E4 D4 C4 E4 F4 E4 D4/2'),
    },
    'westminster': {
        'title': 'Westminster Quarters (clock chimes)',
        'composer': 'attributed to William Crotch',
        'year': '1793',
        'license': 'public domain (18th century)',
        'notes_about': 'the five four-note changes of the chime in E major',
        'tempo': 80, 'key': 'E', 'time': (3, 4),
        'notation': ('G#4/4 F#4 E4 B3/2. | E4/4 G#4 F#4 B3/2. | E4/4 F#4 G#4 E4/2. | '
                     'G#4/4 E4 F#4 B3/2. | B3/4 F#4 G#4 E4/2.'),
    },
    'frere_jacques': {
        'title': 'Frere Jacques (round)',
        'composer': 'traditional French melody',
        'year': '18th century',
        'license': 'public domain (traditional)',
        'notes_about': 'the whole round melody in F major',
        'tempo': 110, 'key': 'F', 'time': (4, 4),
        'notation': ('F4/4 G4 A4 F4 | F4 G4 A4 F4 | A4 Bb4 C5/2 | A4/4 Bb4 C5/2 | '
                     'C5/8 D5 C5 Bb4 A4/4 F4 | C5/8 D5 C5 Bb4 A4/4 F4 | F4 C4 F4/2 | F4/4 C4 F4/2'),
    },
}

#: other accepted names
ALIASES: Dict[str, str] = {
    'chopin': 'funeral_march', 'funeral': 'funeral_march', 'march': 'funeral_march',
    'grieg': 'mountain_king', 'hall_of_the_mountain_king': 'mountain_king', 'peer_gynt': 'mountain_king',
    'beethoven': 'ode_to_joy', 'ode': 'ode_to_joy', 'joy': 'ode_to_joy',
    'dies': 'dies_irae', 'chant': 'dies_irae',
    'bells': 'westminster', 'chimes': 'westminster', 'big_ben': 'westminster',
    'twinkle_twinkle': 'twinkle', 'abc': 'twinkle',
    'frere': 'frere_jacques', 'round': 'frere_jacques',
    'c_major_scale': 'scale', 'do_re_mi': 'scale',
}


def _key(name: str) -> str:
    k = str(name).strip().lower().replace(' ', '_').replace('-', '_')
    k = ALIASES.get(k, k)
    if k not in MELODIES:
        raise FormatError('unknown melody %r (choose one of: %s)' % (name, ', '.join(names())))
    return k


def names() -> List[str]:
    """The library's melody names, sorted."""
    return sorted(MELODIES)


def info(name: str) -> dict:
    """Metadata of a melody: name, title, composer, year, license, notes_about, tempo, key, time
    signature, number of notes and length in seconds at the suggested tempo."""
    k = _key(name)
    d = dict(MELODIES[k])
    m = get(k)
    lo, hi = m.pitch_range()
    d.update(name=k, n_notes=len(m.sung_notes), seconds=round(m.duration_seconds, 2), lowest=lo, highest=hi)
    d.pop('notation', None)
    return d


def get(name: str, tempo: Optional[float] = None, transpose: int = 0) -> Melody:
    """A fresh :class:`Melody` of a library tune (``tempo`` in quarter notes per minute
    overrides the suggested one; ``transpose`` in semitones)."""
    k = _key(name)
    d = MELODIES[k]
    m = parse_notation(d['notation'], tempo=tempo or d['tempo'], key=d['key'], title=d['title'])
    m.time_signature = tuple(d['time'])
    m.source = 'voiceforge.sing.melodies:%s (%s)' % (k, d['license'])
    return m.transposed(transpose) if transpose else m


def catalog() -> List[dict]:
    """:func:`info` of every melody (for a picker in the GUI)."""
    return [info(n) for n in names()]
