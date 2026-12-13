"""The phones the Wave Synth knows, with the formants and the hiss each one is made of.

The names are the Microsoft engine's phone set (``AA1``: the phone, then its stress digit). The formants
are those of an adult male: Klatt (1980) and Peterson & Barney (1952); diphthongs glide to a second set.
Nothing here comes from the speech engines' data.
"""
from __future__ import annotations

from typing import Dict, Optional, Tuple

__all__ = ['PH', 'VOICED_KINDS', 'SCHWA', 'BANDWIDTHS', 'HIGH_FORMANTS', 'PhoneInfo', 'phone_info', 'PAUSE_INFO']

# kind: V vowel, D diphthong, S semivowel / liquid, N nasal, F unvoiced fricative, Z voiced fricative,
#       H aspirate, P unvoiced stop, B voiced stop, A unvoiced affricate, J voiced affricate, X flap
# formants: (F1, F2, F3) in Hz; noise: (centre Hz, bandwidth Hz, level) of a fricative's hiss or a stop's burst
PH: Dict[str, tuple] = {
    'IY': ('V', (310, 2020, 2960)),
    'IH': ('V', (400, 1800, 2570)),
    'EH': ('V', (530, 1680, 2500)),
    'AE': ('V', (620, 1660, 2430)),
    'AA': ('V', (700, 1220, 2600)),
    'AO': ('V', (600, 990, 2570)),
    'AH': ('V', (620, 1220, 2550)),
    'UH': ('V', (450, 1100, 2350)),
    'ER': ('V', (470, 1270, 1540)),
    'AX': ('V', (500, 1400, 2300)),
    'IX': ('V', (420, 1700, 2500)),
    'UW': ('D', (350, 1250, 2200), (320, 900, 2200)),
    'EY': ('D', (480, 1720, 2520), (330, 2020, 2600)),
    'AY': ('D', (660, 1200, 2550), (400, 1880, 2500)),
    'AW': ('D', (640, 1230, 2550), (420, 940, 2350)),
    'OW': ('D', (540, 1100, 2300), (450, 900, 2300)),
    'OY': ('D', (550, 960, 2400), (360, 1820, 2450)),
    'W': ('S', (290, 610, 2150)),
    'Y': ('S', (260, 2070, 3020)),
    'R': ('S', (310, 1060, 1380)),
    'L': ('S', (310, 1050, 2880)),
    'M': ('N', (250, 1270, 2130)),
    'N': ('N', (250, 1340, 2470)),
    'NG': ('N', (250, 2000, 2900)),
    'F': ('F', (340, 1100, 2080), (5000, 6000, 0.22)),
    'TH': ('F', (320, 1290, 2540), (5000, 5000, 0.18)),
    'S': ('F', (320, 1390, 2530), (5600, 2000, 1.0)),
    'SH': ('F', (300, 1840, 2750), (2900, 1300, 0.95)),
    'HH': ('H', None),
    'V': ('Z', (220, 1100, 2080), (5000, 6000, 0.14)),
    'DH': ('Z', (270, 1290, 2540), (5000, 5000, 0.10)),
    'Z': ('Z', (240, 1390, 2530), (5600, 2000, 0.55)),
    'ZH': ('Z', (300, 1840, 2750), (2900, 1300, 0.5)),
    'P': ('P', (400, 900, 2150), (1500, 3000, 0.55)),
    'T': ('P', (400, 1700, 2600), (4300, 2500, 0.9)),
    'K': ('P', (300, 2000, 2500), (2600, 1500, 0.9)),
    'B': ('B', (200, 900, 2150), (1500, 3000, 0.35)),
    'D': ('B', (200, 1700, 2600), (4300, 2500, 0.5)),
    'G': ('B', (200, 2000, 2500), (2600, 1500, 0.5)),
    'CH': ('A', (300, 1840, 2750), (2900, 1300, 0.9)),
    'JH': ('J', (300, 1840, 2750), (2900, 1300, 0.5)),
    'DX': ('X', (300, 1600, 2600)),
}
VOICED_KINDS = set('VDSNXZBJ')
SCHWA = (500, 1450, 2450)
BANDWIDTHS = (70, 100, 160, 250, 200)       # B1..B5
HIGH_FORMANTS = (3300, 3750)                 # F4, F5 of an adult male

#: (kind, formants, end formants, noise, stress)
PhoneInfo = Tuple[str, Optional[tuple], Optional[tuple], Optional[tuple], int]
#: what a pause (or a phone the table does not know and that is no vowel) is
PAUSE_INFO: PhoneInfo = ('Q', None, None, None, -1)


def phone_info(name: str) -> Tuple[PhoneInfo, bool]:
    """((kind, formants, end formants, noise, stress), known) of an engine phone name such as ``'AA1'``.
    A name the table does not know is a schwa when it starts with a vowel letter, else silence."""
    base = name.upper().rstrip('012')
    stress = int(name[-1]) if name[-1:].isdigit() else -1
    e = PH.get(base)
    if e is None:
        return (('V', SCHWA, None, None, 0) if base[:1] in 'AEIOU' else PAUSE_INFO), False
    kind = e[0]
    if kind == 'D':
        return (kind, e[1], e[2], None, stress), True
    if kind in 'FZPBAJ':
        return (kind, e[1], None, e[2], stress), True
    return (kind, e[1], None, None, stress), True
