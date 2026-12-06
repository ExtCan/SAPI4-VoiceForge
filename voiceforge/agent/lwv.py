"""LWV files: Microsoft Agent's "linguistically enhanced" lip-sync audio (read, write, validate).

MS Agent 2.0 plays a sound file with ``Character.Speak(text, url)``. For a ``.lwv`` file the
character's mouth follows the phonemes stored in the file. The format was reverse-engineered from
the player, ``C:\\Windows\\msagent\\mslwvtts.dll`` ("Microsoft Labelled Wave File TTS Engine",
CLSID {D45FD31C-5C6E-11D1-9EC1-00C04FD7081F}), and from the mouth table that
``AgentDPv.dll`` builds; the full notes are in ``docs/formats/lwv.md``. Summary:

* An LWV file is an ordinary ``RIFF``/``WAVE`` file (``fmt `` + ``data``) **followed by** a
  top-level ``LIST`` chunk of type ``WPMK``. The RIFF size covers only the WAVE part, so any WAV
  player still plays the file. mslwvtts finds the list with ``mmioDescend(MMIO_FINDLIST)`` from
  offset 0 (0x67f733b4) and the wave with ``MMIO_FINDRIFF`` (0x67f73288).
* ``WPMK`` holds two sub-lists, ``LIST WMRK`` (word marks) and ``LIST PMRK`` (phoneme marks). Their
  bodies are not chunked: they are a packed run of records (reader at 0x67f73361)::

      uint64 start      byte offset into the data chunk
      uint64 end        byte offset (exclusive)
      uint32 len        bytes that follow, NUL included
      char   label[len] ANSI, NUL-terminated

* Several top-level ``WPMK`` lists: for each kind (words, phones) the player reads the first
  sub-list of that kind from one ``WPMK`` list after the other and keeps the last one it read,
  stopping at the first ``WPMK`` list where that kind is missing or empty (loop at 0x67f731b2,
  confirmed in Agent). :func:`read_lwv` picks the marks the same way.
* Word labels are the words of the text. When Agent's ``Speak`` text is given, mslwvtts matches
  each text word against the next ``WMRK`` label (``LCMapStringA`` + ``lstrcmpA``, 0x67f73640)
  and streams the audio up to that word's end, which keeps the word balloon in step with the
  sound. Words that do not match simply leave the audio to be played at the end.
* Phone labels are IPA code points written as C numbers, ``"0x0251"``; several code points are
  joined with ``+`` (``"0x0074+0x0283"`` = tʃ) and share the phone's time evenly (0x67f7446d).
  The six affricate ligatures U+02A3..U+02A8 are expanded to such pairs (0x67f73257); other labels
  must be below U+02A3 or above U+02A8.
* Playback turns the phones into one IPA code per 1/30-second slot (slot size =
  ``nSamplesPerSec / 30 * nBlockAlign``, 0x67f726f6; silence and gaps = ``'_'``) and Agent maps
  each code to one of the character's seven mouth overlays with the table in :data:`IPA_MOUTH`
  (built at AgentDPv.dll 0x67faa24f). A code the table does not list shows the closed mouth
  (confirmed in Agent), so the writer replaces such symbols with the nearest symbol the table
  knows (:func:`nearest_ipa`).

Plain WAV files (no ``WPMK`` list), and LWV files without phone marks, carry no phonemes: the
player then picks the mouth from the loudness of each slot (0x67f71540), which shows as a lip-flap
of a few shapes. With phone marks the loudness is ignored (verified: an all-``m`` LWV keeps the
mouth closed over loud audio).

Sample rate: AgentSvr.exe plays sound files through one of three players, 16-bit mono at 16000,
11025 and 22050 Hz (:data:`AGENT_PLAYER_RATES`). A file with word marks always goes to the
16000 Hz player; any other file goes to the player of its own rate when there is one. Every other
rate is converted by Windows' ACM PCM converter, which resamples without filtering: an 11025 Hz
file through the 16 kHz player gets mirror images 8-11 dB below the speech, a 22050 Hz one is cut
at 8 kHz with aliasing (measured from Agent's own output; this was the "bitcrushed" sound of round
4). So :func:`build_lwv` writes the file at :func:`agent_rate` by default, resampled with
:func:`voiceforge.wavio.resample`.

Positions in this module's public API are in **samples** (``LwvFile.words/phones``); the byte
offsets of the file format are converted with ``nBlockAlign``.
"""
from __future__ import annotations

import logging
import math
import os
import struct
import sys
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional, Sequence, Union

import numpy as np

from ..errors import FormatError, ValidationError

log = logging.getLogger('voiceforge.agent.lwv')

__all__ = [
    'LwvWord', 'LwvPhone', 'LwvFile', 'write_lwv', 'build_lwv', 'read_lwv', 'validate_lwv',
    'normalize_timeline', 'timeline_from_render', 'timeline_from_amplitude', 'phone_to_ipa',
    'ipa_codes', 'nearest_ipa', 'mouth_for_ipa', 'player_mouth', 'mouth_track', 'MOUTH_NAMES',
    'IPA_MOUTH', 'MOUTH_IPA', 'NEUTRAL_IPA', 'agent_rate', 'AGENT_PLAYER_RATES', 'AGENT_WORDS_RATE',
    'SLOTS_PER_SECOND', 'SILENCE_CODE', 'PARAMS', 'check',
]

PathLike = Union[str, os.PathLike]

FOURCC_WPMK = b'WPMK'
FOURCC_WMRK = b'WMRK'
FOURCC_PMRK = b'PMRK'

#: mslwvtts fills one IPA code per 1/30 s of output audio (0x67f726f6: nSamplesPerSec / 30).
SLOTS_PER_SECOND = 30

#: Code mslwvtts uses for "no phone" (gaps and the tail after the last phone): '_' (0x67f738aa);
#: Agent shows it as the closed mouth ('_' -> 'm', 0x67f715f9).
SILENCE_CODE = 0x5F

#: Output rates of MS Agent's three sound-file players, in AgentSvr.exe's order (table at
#: 0x412f10; each player is an MMAudioDest set to 16-bit mono at that rate, 0x412c90).
AGENT_PLAYER_RATES = (16000, 11025, 22050)
#: Rate of the player Agent uses for every file with word marks: the first one. The rate is
#: chosen only for files without word marks (0x412803), and Agent's own output confirms it [C].
AGENT_WORDS_RATE = 16000

#: Agent's seven mouth overlays, in the order of the mouth index (ACS overlay type).
MOUTH_NAMES = ('closed', 'wide1', 'wide2', 'wide3', 'wide4', 'medium', 'narrow')

# IPA code point -> mouth index, as AgentDPv.dll 0x67faa24f builds it (116 entries, extracted by
# emulating the init code; docs/formats/lwv.md section 5).
_MOUTH_GROUPS = {
    0: '\x00 _bmpɓɸʘβ',
    1: 'finvɨɩɪɯɱʇʋ',
    2: 'cdeklqstzðŋɖɗɘɟɡɢɬɭɮɲɳɺɽɾɿʂʈʐʔʗʣʥʦʨθ',
    3: 'jxçɑəɛɠɣɥɧɰɴʀʁʆʌʎʓχ',
    4: 'ahæħɜɦʕʖ',
    5: 'œɒɔɕɚɝɞɤɫɶɹɻʃʄʅʑʒʤʧ',
    6: 'oruwyøɵɷɼʉʊʍʏ',
}
#: IPA code point -> Agent mouth index (0..6, see :data:`MOUTH_NAMES`).
IPA_MOUTH: dict[int, int] = {ord(ch): m for m, chars in _MOUTH_GROUPS.items() for ch in chars}

#: One representative IPA symbol per mouth index (used for amplitude lip-sync and mouth= input).
MOUTH_IPA = {0: 'm', 1: 'ɪ', 2: 't', 3: 'ə', 4: 'a', 5: 'ɔ', 6: 'u'}

# Affricate ligatures the player expands itself (0x67f788d8 table); we expand them on write too.
_LIGATURES = {0x02A3: (0x64, 0x7A), 0x02A4: (0x64, 0x292), 0x02A5: (0x64, 0x293),
              0x02A6: (0x74, 0x73), 0x02A7: (0x74, 0x283), 0x02A8: (0x74, 0x255)}

# Characters dropped from IPA strings before writing (stress, length, ties, syllable marks).
_IPA_DROP = set('ˈˌːˑ.‿͜͡|‖ ') | {'\u0361', '\u035c'}

# Look-alike ASCII/Unicode letters -> the code point Agent's table knows.
_IPA_ALIASES = {'g': 'ɡ', 'ɐ': 'ə', 'ᵻ': 'ɨ', 'ᵿ': 'ʉ'}

# Letter names (from the Unicode character name) -> the IPA symbol in Agent's table they stand
# for; used by nearest_ipa() for symbols the table does not list (Greek, Cyrillic, small capitals...).
_NAME_IPA = {'ALPHA': 'ɑ', 'BETA': 'β', 'GAMMA': 'ɣ', 'EPSILON': 'ɛ', 'THETA': 'θ', 'IOTA': 'ɩ',
             'PHI': 'ɸ', 'CHI': 'χ', 'UPSILON': 'ʊ', 'OMEGA': 'ɷ', 'SCHWA': 'ə', 'ESH': 'ʃ',
             'EZH': 'ʒ', 'ENG': 'ŋ', 'ETH': 'ð', 'AE': 'æ', 'OE': 'œ', 'GLOTTAL': 'ʔ',
             'PHARYNGEAL': 'ʕ', 'CLICK': 'ʗ'}
# Words of a Unicode letter name that describe the shape, not the letter.
_NAME_SKIP = {'LATIN', 'GREEK', 'CYRILLIC', 'SMALL', 'CAPITAL', 'LETTER', 'TURNED', 'REVERSED',
              'INVERTED', 'CLOSED', 'BARRED', 'DOTLESS', 'SCRIPT', 'LONG', 'SIDEWAYS', 'STRETCHED',
              'LENIS', 'RAMS', 'MODIFIER', 'SUPERSCRIPT', 'SUBSCRIPT', 'BILABIAL', 'BIDENTAL',
              'DENTAL', 'ALVEOLAR', 'LATERAL', 'RETROFLEX', 'PALATAL'}
#: Mouth written for a letter whose sound cannot be guessed at all: wide3 (schwa, the neutral
#: open mouth), so the character keeps talking instead of closing its mouth.
NEUTRAL_IPA = 'ə'
_warned_symbols: set[int] = set()

#: The player copies at most this many '+'-joined codes into a 26-WORD stack buffer whose end
#: overlaps a pointer it still needs (0x67f744a8); VoiceForge never writes more than 8.
MAX_CODES_PER_PHONE = 8

# MS PhoneFile / ARPAbet phone names -> IPA (notes/sapi4-oracle.md 6.4, "IPA input" column).
_ARPABET_IPA = {
    'AA': 'ɑ', 'AE': 'æ', 'AH': 'ʌ', 'AO': 'ɔ', 'AW': 'aʊ', 'AY': 'aɪ', 'EH': 'ɛ', 'ER': 'ɝ',
    'EY': 'eɪ', 'IH': 'ɪ', 'IY': 'i', 'OW': 'oʊ', 'OY': 'ɔɪ', 'UH': 'ʊ', 'UW': 'u', 'AX': 'ə',
    'AXR': 'ɚ', 'IX': 'ɨ', 'UX': 'ʉ', 'B': 'b', 'CH': 'tʃ', 'D': 'd', 'DH': 'ð', 'DX': 'ɾ',
    'F': 'f', 'G': 'ɡ', 'HH': 'h', 'H': 'h', 'JH': 'dʒ', 'K': 'k', 'L': 'l', 'EL': 'l', 'M': 'm',
    'EM': 'm', 'N': 'n', 'EN': 'n', 'NG': 'ŋ', 'P': 'p', 'Q': 'ʔ', 'R': 'ɹ', 'S': 's', 'SH': 'ʃ',
    'T': 't', 'TH': 'θ', 'V': 'v', 'W': 'w', 'WH': 'ʍ', 'Y': 'j', 'Z': 'z', 'ZH': 'ʒ',
    'SIL': '_', 'PAU': '_', 'SP': '_', 'H#': '_', '#': '_', '_': '_', '': '_',
}

#: User-facing parameters of :func:`write_lwv` (the GUI builds tooltips from ``help``).
PARAMS = {
    'text': {'label': 'Text', 'help': 'The words spoken in the audio; stored as word marks so Agent can keep its word balloon in step.'},
    'timeline': {'label': 'Timing', 'help': 'Phone and word timings from the engine render or the speech editor; leave empty to animate the mouth from loudness.'},
    'sr': {'label': 'Sample rate', 'help': 'Sample rate of the audio in Hz. The file is written at the rate MS Agent plays without converting (16000 Hz when it has words), because Agent\'s own converter makes the sound harsh, like a bitcrusher.'},
    'out_rate': {'label': 'File sample rate', 'help': '"agent" (default): the rate MS Agent plays without converting, 16000 Hz for a file with words. None keeps the audio\'s own rate; a number resamples to that rate.'},
    'amplitude_fps': {'label': 'Loudness frames/s', 'help': 'How often the mouth may change when it follows loudness (no phone timings); Agent itself updates 30 times per second.', 'min': 5, 'max': 30, 'default': 15},
}


# =============================================================================================
# data model
# =============================================================================================
@dataclass
class LwvWord:
    """A word mark: ``text`` spoken from sample ``start`` to ``end`` (exclusive)."""
    start: int
    end: int
    text: str


@dataclass
class LwvPhone:
    """A phone mark: IPA ``codes`` (one or more code points sharing the span) from ``start`` to
    ``end`` samples. ``label`` is the raw file label (``"0x0251"`` or ``"0x0074+0x0283"``)."""
    start: int
    end: int
    codes: tuple[int, ...]
    label: str = ''

    @property
    def ipa(self) -> str:
        return ''.join(chr(c) for c in self.codes if c != SILENCE_CODE)

    @property
    def mouths(self) -> tuple[int, ...]:
        return tuple(player_mouth(c) for c in self.codes)


@dataclass
class LwvFile:
    """A parsed LWV (or plain WAV) file."""
    rate: int
    channels: int
    bits: int
    format_tag: int
    block_align: int
    fmt: bytes                      # raw fmt chunk body
    data: bytes                     # raw data chunk body
    words: list[LwvWord] = field(default_factory=list)
    phones: list[LwvPhone] = field(default_factory=list)
    has_marks: bool = False         # a LIST WPMK was found
    trailing: bytes = b''           # bytes after the last top-level chunk (should be empty)
    mark_lists: int = 0             # how many top-level LIST WPMK chunks the file has
    word_list: Optional[int] = None    # index of the WPMK list the words come from (as the player picks)
    phone_list: Optional[int] = None   # index of the WPMK list the phones come from

    @property
    def frames(self) -> int:
        return len(self.data) // self.block_align if self.block_align else 0

    @property
    def seconds(self) -> float:
        return self.frames / float(self.rate) if self.rate else 0.0

    @property
    def text(self) -> str:
        """The words of the word marks joined with spaces."""
        return ' '.join(w.text for w in self.words)

    def pcm(self) -> np.ndarray:
        """The audio as int16 mono (16-bit PCM files only; channels are averaged)."""
        if self.format_tag != 1 or self.bits != 16:
            raise FormatError('only 16-bit PCM LWV audio can be decoded here (format %d, %d bits)'
                              % (self.format_tag, self.bits))
        x = np.frombuffer(self.data[:self.frames * self.block_align], '<i2')
        if self.channels > 1:
            x = x.reshape(-1, self.channels).astype(np.int32).mean(axis=1).astype(np.int16)
        return x.copy()

    def mouth_track(self, fps: int = SLOTS_PER_SECOND) -> list[int]:
        """Agent mouth index per 1/``fps`` s, as the player would produce it (see :func:`mouth_track`)."""
        return mouth_track(self.phones, self.rate, self.frames, fps)


# =============================================================================================
# IPA helpers
# =============================================================================================
def player_mouth(code: Union[int, str]) -> int:
    """The mouth (0..6) MS Agent shows for a code point stored in a file: the
    :data:`IPA_MOUTH` entry, and 'closed' (0) for any code the table does not list (confirmed in
    Agent with U+4E00 and U+029D phones over loud audio: the mouth stays closed)."""
    c = ord(code) if isinstance(code, str) else int(code)
    return IPA_MOUTH.get(c, 0)


def _is_modifier(ch: str) -> bool:
    """Superscript/modifier signs (ʰ ʲ ʷ ˠ ˤ ⁿ, tone letters, the rhotic hook...) that colour the
    sound before them rather than being a sound of their own."""
    return unicodedata.category(ch) in ('Lm', 'Sk') and ord(ch) not in IPA_MOUTH


def _in_table(ch: str) -> Optional[str]:
    ch = _IPA_ALIASES.get(ch, ch)
    return ch if len(ch) == 1 and ord(ch) in IPA_MOUTH else None


def _name_guess(ch: str) -> Optional[str]:
    """The table symbol a letter's Unicode name points to: 'LATIN SMALL LETTER J WITH CROSSED-TAIL'
    -> j, 'LATIN LETTER SMALL CAPITAL B' -> b, 'GREEK SMALL LETTER ALPHA' -> ɑ, 'CYRILLIC SMALL
    LETTER A' -> a, '... DENTAL CLICK' -> ʗ."""
    name = unicodedata.name(ch, '')
    if not name:
        return None
    tokens = name.replace('-', ' ').split()
    if 'WITH' in tokens:
        tokens = tokens[:tokens.index('WITH')]
    if 'BILABIAL' in tokens:                          # any bilabial sound: lips closed
        return 'b'
    if 'REVERSED' in tokens and 'GLOTTAL' in tokens:
        return 'ʕ'
    words = [t for t in tokens if t not in _NAME_SKIP]
    for i, t in enumerate(words):
        if t == 'OPEN' and i + 1 < len(words) and words[i + 1] in ('E', 'O'):
            return 'ɛ' if words[i + 1] == 'E' else 'ɔ'
        if t == 'OPEN':
            continue
        if len(t) == 1 and t.isalpha():
            return _in_table(t.lower())
        if t in _NAME_IPA:
            return _NAME_IPA[t]
        if 'DIGRAPH' in words and t.isalpha():
            return _in_table(t[0].lower())
        break
    return None


def nearest_ipa(ch: str) -> Optional[str]:
    """The symbol VoiceForge writes for one IPA character so that MS Agent shows a fitting mouth.

    Symbols in Agent's table (:data:`IPA_MOUTH`) are kept; look-alikes are mapped (``g`` -> ``ɡ``);
    other letters become the nearest symbol the table knows: the base letter (``ã`` -> ``a``),
    else the letter their Unicode name points to (``ʝ`` -> ``j``, ``ʙ`` -> ``b``, Greek ``α`` ->
    ``ɑ``, clicks -> ``ʗ``), else :data:`NEUTRAL_IPA`. Modifier signs (``ʰ ʲ ʷ ˤ``, tone letters)
    map by name when possible, and digits and punctuation return None (no sound of their own).
    Agent shows the closed mouth for any code missing from its table, so writing the raw symbol
    would close the mouth."""
    if not ch:
        return None
    found = _in_table(ch)
    if found:
        return found
    base = unicodedata.normalize('NFD', ch)[:1]
    found = _in_table(base) if base and base != ch else None
    if found:
        return found
    cat = unicodedata.category(ch)
    if cat[0] != 'L' and cat != 'Sk':
        return None
    found = _name_guess(ch)
    if found:
        return found
    return None if _is_modifier(ch) else NEUTRAL_IPA


def mouth_for_ipa(ch: Union[int, str]) -> int:
    """Agent mouth index (0..6) for one IPA symbol as VoiceForge writes it: the
    :data:`IPA_MOUTH` entry (AgentDPv.dll table), or for a symbol the table does not list the
    mouth of :func:`nearest_ipa` (closed for signs without a sound). For codes already stored in a
    file use :func:`player_mouth` (what Agent shows for them)."""
    c = ord(ch) if isinstance(ch, str) else int(ch)
    if c in IPA_MOUTH:
        return IPA_MOUTH[c]
    sym = nearest_ipa(chr(c))
    return IPA_MOUTH[ord(sym)] if sym else 0


def phone_to_ipa(name: str) -> str:
    """IPA for an MS PhoneFile / ARPAbet phone name (``'AA1'``, ``'SIL'``, ``'tS'``...).

    Stress digits are ignored. Unknown names raise :class:`ValueError`."""
    n = str(name).strip()
    key = n.rstrip('0123456789').upper()
    if key in _ARPABET_IPA:
        return _ARPABET_IPA[key]
    raise ValueError('unknown phone name %r (give ipa= instead)' % (name,))


def _note_symbol(ch: str, sym: Optional[str], warn: bool) -> None:
    """Log (once per symbol and process at WARNING, then at DEBUG) what was written for a symbol
    Agent's table does not list."""
    c = ord(ch)
    level = logging.WARNING if warn and c not in _warned_symbols else logging.DEBUG
    if warn:
        _warned_symbols.add(c)
    if sym:
        log.log(level, 'IPA symbol %r (U+%04X) is not in Agent\'s mouth table; writing %r (mouth %s)',
                ch, c, sym, MOUTH_NAMES[IPA_MOUTH[ord(sym)]])
    else:
        log.log(level, 'IPA symbol %r (U+%04X) has no mouth shape of its own; left out', ch, c)


def ipa_codes(ipa: str, warn: bool = True) -> tuple[int, ...]:
    """The code points written for an IPA string, all of them in Agent's mouth table: stress and
    length marks dropped, look-alikes mapped (``g`` -> ``ɡ``), ligatures U+02A3..U+02A8 expanded,
    symbols the table does not list replaced by :func:`nearest_ipa` (``ʝ`` -> ``j``), modifier
    signs (``ʰ ʲ ʷ``) dropped unless the phone has nothing else, at most
    :data:`MAX_CODES_PER_PHONE`. ``'_'``, an empty string or one without sounds is silence (0x5F).
    ``warn`` logs each replaced symbol once (WARNING), so files always pass :func:`validate_lwv`."""
    out: list[int] = []
    mods: list[str] = []
    s = unicodedata.normalize('NFC', str(ipa))
    for ch in s:
        if ch in _IPA_DROP or unicodedata.combining(ch):
            continue
        ch = _IPA_ALIASES.get(ch, ch)
        c = ord(ch)
        if c in _LIGATURES:
            out.extend(_LIGATURES[c])
            continue
        if c in IPA_MOUTH:
            out.append(c)
            continue
        if _is_modifier(ch):
            mods.append(ch)
            continue
        sym = nearest_ipa(ch)
        _note_symbol(ch, sym, warn)
        if sym:
            out.append(ord(sym))
    if not out and mods:            # a phone made only of modifier letters (e.g. 'ʰ'): use their letter
        for ch in mods:
            sym = nearest_ipa(ch)
            _note_symbol(ch, sym, warn)
            if sym:
                out.append(ord(sym))
    if not out:
        return (SILENCE_CODE,)
    if len(out) > MAX_CODES_PER_PHONE:
        log.warning('phone %r has %d symbols; keeping the first %d', ipa, len(out), MAX_CODES_PER_PHONE)
        out = out[:MAX_CODES_PER_PHONE]
    return tuple(out)


def _label(codes: Sequence[int]) -> str:
    return '+'.join('0x%04x' % c for c in codes)


def _parse_label(label: str) -> tuple[int, ...]:
    """Parse a PMRK label the way the player does (strtoul base 0, '+' separated)."""
    out = []
    for part in label.split('+'):
        part = part.strip()
        if not part:
            continue
        try:
            v = int(part, 0)
        except ValueError:
            # strtoul stops at the first bad character; mirror that loosely
            digits = ''
            for ch in part:
                if ch.isalnum():
                    digits += ch
                else:
                    break
            try:
                v = int(digits, 0) if digits else 0
            except ValueError:
                v = 0
        if v in _LIGATURES:
            out.extend(_LIGATURES[v])
        else:
            out.append(v & 0xFFFF)
    return tuple(out) or (SILENCE_CODE,)


def mouth_track(phones: Sequence[LwvPhone], rate: int, frames: int,
                fps: int = SLOTS_PER_SECOND) -> list[int]:
    """Mouth index per slot of 1/``fps`` s over ``frames`` samples, following the player: each
    phone's codes share its span evenly, uncovered slots are silence (mouth 0) and codes outside
    Agent's table are closed (:func:`player_mouth`). With the default ``fps`` = 30 this is the
    sequence Agent animates (0x67f7446d; approximate at phone edges)."""
    if rate <= 0 or frames <= 0:
        return []
    n = int(math.ceil(frames * fps / float(rate)))
    track = [0] * n
    for p in phones:
        if p.end <= p.start:
            continue
        k = len(p.codes)
        for j, c in enumerate(p.codes):
            a = p.start + (p.end - p.start) * j // k
            b = p.start + (p.end - p.start) * (j + 1) // k
            s0 = int(math.floor(a * fps / float(rate) + 0.5))
            s1 = int(math.floor(b * fps / float(rate) + 0.5))
            for s in range(max(0, s0), min(n, max(s1, s0 + 1))):
                track[s] = player_mouth(c)
    return track


# =============================================================================================
# timelines
# =============================================================================================
def _get(d: Any, *keys: str, default: Any = None) -> Any:
    for k in keys:
        if isinstance(d, dict):
            if k in d and d[k] is not None:
                return d[k]
        elif getattr(d, k, None) is not None:
            return getattr(d, k)
    return default


def _pos(e: Any, which: str, sr: int) -> Optional[int]:
    """Sample position of ``start``/``end`` from samples (int) or seconds (``*_s``/``*_ms``)."""
    v = _get(e, which, which + '_sample', 'sample' if which == 'start' else '__none__')
    if v is not None:
        return int(round(float(v)))
    v = _get(e, which + '_s', 'time_s' if which == 'start' else '__none__')
    if v is not None:
        return int(round(float(v) * sr))
    v = _get(e, which + '_ms')
    if v is not None:
        return int(round(float(v) * sr / 1000.0))
    return None


def _phone_ipa(e: Any) -> str:
    ipa = _get(e, 'ipa')
    if isinstance(ipa, str) and ipa not in ('', '\x00'):
        return ipa
    if isinstance(ipa, str) and ipa == '\x00':
        return '_'
    m = _get(e, 'agent_mouth')
    if m is None and isinstance(_get(e, 'mouth'), (int, np.integer)):
        m = _get(e, 'mouth')
    if m is not None:
        return MOUTH_IPA[int(m) % 7]
    name = _get(e, 'phone', 'name', 'label')
    if name is not None:
        return phone_to_ipa(str(name))
    return '_'


def _as_timeline(timeline: Any) -> tuple[list, list]:
    """Split the accepted timeline shapes into raw (phones, words) lists."""
    if timeline is None:
        return [], []
    for meth in ('to_lwv_timeline', 'lwv_timeline'):
        f = getattr(timeline, meth, None)
        if callable(f):
            timeline = f()
            break
    if isinstance(timeline, dict):
        return list(timeline.get('phones') or []), list(timeline.get('words') or [])
    if isinstance(timeline, (list, tuple)):
        return list(timeline), []
    phones = getattr(timeline, 'phones', None)
    words = getattr(timeline, 'words', None)
    if phones is not None or words is not None:
        return list(phones() if callable(phones) else phones or []), list(words() if callable(words) else words or [])
    raise TypeError('timeline must be a dict {phones, words}, a list of phones or an object with '
                    'phones/words (got %s)' % type(timeline).__name__)


def normalize_timeline(timeline: Any, sr: int, frames: int) -> tuple[list[LwvPhone], list[LwvWord]]:
    """Turn an accepted timeline into sorted, non-overlapping phones covering ``[0, frames)`` (gaps
    filled with silence) and sorted words, all in samples.

    Accepted shapes: ``{'phones': [...], 'words': [...]}``, a plain list of phones, or an object
    with ``phones``/``words`` attributes (or a ``to_lwv_timeline()`` method). A phone is a dict (or
    object) with ``start``/``end`` in samples, or ``start_s``/``end_s`` in seconds, or ``start_ms``;
    its sound is ``ipa`` (IPA string), ``phone``/``name`` (PhoneFile/ARPAbet name, e.g. ``'AA1'``)
    or ``mouth``/``agent_mouth`` (Agent mouth index 0..6). A missing ``end`` is the next start.
    A word has ``word``/``text`` and the same time keys (a missing end runs to the next word, or
    to the end of the last phone that starts before the next word)."""
    raw_p, raw_w = _as_timeline(timeline)
    pts = []
    for e in raw_p:
        s = _pos(e, 'start', sr)
        if s is None:
            raise ValueError('phone without a start time: %r' % (e,))
        pts.append((s, _pos(e, 'end', sr), _phone_ipa(e)))
    pts.sort(key=lambda t: t[0])
    pts = _spread_shared_starts(pts, frames)
    phones: list[LwvPhone] = []
    for i, (s, e, ipa) in enumerate(pts):
        if e is None:
            e = pts[i + 1][0] if i + 1 < len(pts) else frames
        s = max(0, min(frames, s))
        e = max(s, min(frames, e))
        if phones and s < phones[-1].end:          # overlap: earlier phone yields
            phones[-1].end = max(phones[-1].start, s)
        codes = ipa_codes(ipa)
        phones.append(LwvPhone(s, e, codes, _label(codes)))
    phones = [p for p in phones if p.end > p.start]
    # fill gaps with silence so the player never reads ahead of a phone (0x67f7536d)
    filled: list[LwvPhone] = []
    pos = 0
    sil = (SILENCE_CODE,)
    for p in phones:
        if p.start > pos:
            filled.append(LwvPhone(pos, p.start, sil, _label(sil)))
        filled.append(p)
        pos = p.end
    if phones and pos < frames:
        filled.append(LwvPhone(pos, frames, sil, _label(sil)))
    # merge neighbouring silences
    merged: list[LwvPhone] = []
    for p in filled:
        if merged and p.codes == sil and merged[-1].codes == sil and merged[-1].end == p.start:
            merged[-1].end = p.end
        else:
            merged.append(p)

    wts = []
    for e in raw_w:
        text = _get(e, 'word', 'text', 'label')
        s = _pos(e, 'start', sr)
        if text is None or s is None:
            raise ValueError('word needs text and a start time: %r' % (e,))
        wts.append((s, _pos(e, 'end', sr), str(text)))
    wts.sort(key=lambda t: t[0])
    words: list[LwvWord] = []
    for i, (s, e, text) in enumerate(wts):
        nxt = wts[i + 1][0] if i + 1 < len(wts) else frames
        if e is None:
            # end of the last non-silent phone that starts before the next word
            ends = [p.end for p in merged if p.codes != sil and s <= p.start < nxt]
            e = max(ends) if ends else nxt
        s = max(0, min(frames, s))
        e = max(s, min(frames, e, nxt if i + 1 < len(wts) else frames))
        for w in _split_word(text):
            words.append(LwvWord(s, e, w))
    return merged, words


def _spread_shared_starts(pts: list, frames: int) -> list:
    """Phones that share one start position (TruVoice reports several phones at one synthesis
    chunk boundary, notes/sapi4-oracle.md 5) share the span up to the next distinct start evenly,
    instead of collapsing to zero length."""
    out = []
    i = 0
    while i < len(pts):
        j = i
        while j + 1 < len(pts) and pts[j + 1][0] == pts[i][0]:
            j += 1
        if j == i:
            out.append(pts[i])
        else:
            s = pts[i][0]
            nxt = pts[j + 1][0] if j + 1 < len(pts) else frames
            ends = [e for _, e, _ in pts[i:j + 1] if e is not None and e > s]
            end = max(ends + [nxt]) if ends else nxt
            k = j - i + 1
            for n, (_, _, ipa) in enumerate(pts[i:j + 1]):
                out.append((s + (end - s) * n // k, s + (end - s) * (n + 1) // k, ipa))
        i = j + 1
    return out


def _split_word(text: str) -> list[str]:
    parts = [p for p in str(text).split() if p]
    return parts or []


def _words_from_text(text: str, phones: list[LwvPhone], frames: int) -> list[LwvWord]:
    """Approximate word marks: spread the words of ``text`` over the voiced stretches in
    proportion to their letter counts (used when the timeline has no word timings)."""
    words = [w for w in str(text).split() if w]
    if not words:
        return []
    sil = (SILENCE_CODE,)
    voiced = [(p.start, p.end) for p in phones if p.codes != sil]
    if not voiced:
        voiced = [(0, frames)]
    # merge spans separated by short pauses into a single speech run
    lo, hi = voiced[0][0], voiced[-1][1]
    weights = np.array([max(1, sum(ch.isalnum() for ch in w)) for w in words], float)
    edges = lo + np.concatenate([[0.0], np.cumsum(weights)]) / weights.sum() * (hi - lo)
    edges = np.round(edges).astype(int)
    return [LwvWord(int(edges[i]), int(edges[i + 1]), w) for i, w in enumerate(words)]


def timeline_from_render(result: Any) -> dict:
    """A timeline from a :class:`voiceforge.engines.sapi4.RenderResult` rendered with
    ``events=True`` (and, for MS voices, optionally ``dump_segments=True``): the engine's own
    phone spans with IPA from its ``Visual`` notifications, and its ``WordPosition`` words.

    Word texts come from ``WordPosition`` byte offsets into the UTF-16 text when the event carries
    no word; ``result.summary['text']`` or the segment dump's text is used for that."""
    from ..engines import sapi4   # lazy: optional dependency on the engine bridge
    phones = []
    exact = result.segments is not None
    for p in sapi4.phone_timings(result):
        name = p.get('name') or ''
        ipa = None
        if exact:
            # MS segment dump: the PhoneFile name gives both halves of a diphthong (AY -> a+ɪ),
            # where the Visual event reports only the last one (notes/sapi4-oracle.md 6.2)
            try:
                ipa = phone_to_ipa(name)
            except ValueError:
                ipa = None
        if not ipa:
            ipa = p.get('ipa')
        if not ipa:
            try:
                ipa = phone_to_ipa(name)
            except ValueError:
                ipa = '_' if name in ('', ' ', '#') else name
        if ipa == '\x00':
            ipa = '_'
        phones.append({'start': int(p['start']), 'end': int(p['end']), 'ipa': ipa})
    words = []
    wt = sapi4.word_timings(result)
    text = ''
    if result.segments is not None and getattr(result.segments, 'text', ''):
        text = result.segments.text
    text = text or (result.summary or {}).get('text', '') or ''
    for w in wt:
        word = w.get('word') or ''
        if not word and text and w.get('char_offset') is not None:
            word = _word_at(text, int(w['char_offset']) // 2)
        if word:
            words.append({'word': word, 'start': int(w['sample'])})
    return {'phones': phones, 'words': words}


def _word_at(text: str, idx: int) -> str:
    if idx < 0 or idx >= len(text):
        return ''
    j = idx
    while j < len(text) and not text[j].isspace():
        j += 1
    return text[idx:j].strip()


def timeline_from_amplitude(pcm: np.ndarray, sr: int, fps: int = 15, gate_db: float = -45.0) -> dict:
    """An APPROXIMATE timeline for audio without phone timings (recordings, effect renders):
    the mouth opens with loudness. Each 1/``fps`` s frame becomes one phone whose IPA is the
    representative symbol of a mouth chosen from the frame's level relative to the loudest frame
    (closed below ``gate_db``, then narrow -> medium -> wide1..wide4), so Agent's lip-sync
    follows the energy of the sound. No words are produced."""
    x = np.asarray(pcm)
    if x.ndim > 1:
        x = x.mean(axis=1)
    x = x.astype(np.float64)
    if np.issubdtype(np.asarray(pcm).dtype, np.integer):
        x = x / 32768.0
    hop = max(1, int(round(sr / float(fps))))
    n = int(math.ceil(len(x) / float(hop))) if len(x) else 0
    if n == 0:
        return {'phones': [], 'words': []}
    pad = np.zeros(n * hop)
    pad[:len(x)] = x
    rms = np.sqrt(np.mean(pad.reshape(n, hop) ** 2, axis=1) + 1e-12)
    db = 20 * np.log10(rms)
    ref = float(db.max())
    # ladder from small to big opening
    ladder = [6, 5, 1, 2, 3, 4]       # narrow, medium, wide1, wide2, wide3, wide4
    phones = []
    for i in range(n):
        rel = db[i] - ref
        if db[i] < gate_db or rel < -30:
            m = 0
        else:
            k = int(min(len(ladder) - 1, max(0, (rel + 30) / 30.0 * len(ladder))))
            m = ladder[k]
        phones.append({'start': i * hop, 'end': min(len(x), (i + 1) * hop), 'mouth': m})
    return {'phones': phones, 'words': []}


# =============================================================================================
# writing
# =============================================================================================
def _ansi(text: str) -> bytes:
    enc = 'mbcs' if sys.platform == 'win32' else 'cp1252'
    try:
        return text.encode(enc, errors='replace')
    except LookupError:
        return text.encode('cp1252', errors='replace')


def _records(items: Iterable[tuple[int, int, bytes]]) -> bytes:
    out = bytearray()
    for s, e, lab in items:
        lab = lab.replace(b'\0', b'') + b'\0'
        out += struct.pack('<QQI', s, e, len(lab)) + lab
    return bytes(out)


def _list(kind: bytes, body: bytes) -> bytes:
    blob = kind + body
    return b'LIST' + struct.pack('<I', len(blob)) + blob + (b'\0' if len(blob) & 1 else b'')


def _mono_units(pcm: Any) -> np.ndarray:
    """``pcm`` as 1-D float64 in int16 units (full scale 32768): integer input is taken as int16
    values, float input as -1..1; 2-D input (frames x channels) is mixed to mono."""
    x = np.asarray(pcm)
    is_int = np.issubdtype(x.dtype, np.integer)
    if x.ndim == 2:
        if x.shape[1] > 1:
            log.info('mixing %d channels down to mono', x.shape[1])
        x = x.astype(np.float64).mean(axis=1)
    elif x.ndim != 1:
        raise ValueError('pcm must be 1-D (or frames x channels)')
    x = x.astype(np.float64)
    return x if is_int else x * 32768.0


def agent_rate(sr: int, has_words: bool) -> int:
    """The sample rate at which MS Agent plays a sound file without converting it.

    AgentSvr.exe has three sound-file players, 16-bit mono at 16000, 11025 and 22050 Hz
    (:data:`AGENT_PLAYER_RATES`). A file with word marks always plays through the 16000 Hz one
    (:data:`AGENT_WORDS_RATE`). Other files play through the player with their own rate when there
    is one. A file at any other rate is converted by Windows' ACM PCM converter, which filters
    nothing and sounds harsh. For such files this returns the lowest player rate at or above
    ``sr``, or 22050 Hz above that, so no part of the sound that Agent can play is lost."""
    if has_words:
        return AGENT_WORDS_RATE
    sr = int(sr)
    if sr in AGENT_PLAYER_RATES:
        return sr
    higher = [r for r in sorted(AGENT_PLAYER_RATES) if r >= sr]
    return higher[0] if higher else max(AGENT_PLAYER_RATES)


def _map_pos(pos: int, src_frames: int, sr: int, out_sr: int, out_frames: int) -> int:
    """A sample position at ``sr`` as the position at ``out_sr`` (rounded half up; the end of the
    source maps to the end of the resampled audio)."""
    if pos >= src_frames:
        return out_frames
    return min(out_frames, (2 * pos * out_sr + sr) // (2 * sr))


def _resample_marks(phones: list[LwvPhone], words: list[LwvWord], src_frames: int, sr: int,
                    out_sr: int, out_frames: int) -> tuple[list[LwvPhone], list[LwvWord]]:
    """Phones and words moved from ``sr`` to ``out_sr``. Shared boundaries map to the same
    position, so the phones stay contiguous; phones that shrink to nothing are dropped."""
    def m(p: int) -> int:
        return _map_pos(p, src_frames, sr, out_sr, out_frames)
    ph = [LwvPhone(m(p.start), m(p.end), p.codes, p.label) for p in phones]
    ph = [p for p in ph if p.end > p.start]
    wd = [LwvWord(m(w.start), m(w.end), w.text) for w in words]
    return ph, wd


def build_lwv(pcm: Any, sr: int, text: Optional[str] = None, timeline: Any = None, *,
              amplitude_fps: int = 15, words_from_text: bool = True,
              out_rate: Union[str, int, None] = 'agent') -> tuple[bytes, LwvFile]:
    """Build LWV file bytes (16-bit mono PCM) and the parsed view of what was written.

    ``pcm``: int16 samples, or float in -1..1 (2-D input is mixed to mono). ``timeline``: see
    :func:`normalize_timeline`; ``None`` animates the mouth from loudness
    (:func:`timeline_from_amplitude`, approximate). ``text``: the words; used for the word marks
    when the timeline has none (spread over the speech by letter count, approximate) and checked
    against the timeline's words otherwise.

    ``out_rate``: the sample rate of the file. ``'agent'`` (default) is :func:`agent_rate`, the
    rate MS Agent plays without converting: 16000 Hz for a file with words. Agent's own converter
    makes the sound harsh, so the audio is resampled here with :func:`voiceforge.wavio.resample`
    and the marks are moved with it. ``None`` keeps ``sr``; a number resamples to that rate."""
    sr = int(sr)
    if sr < 4000 or sr > 96000:
        raise ValueError('sample rate %d Hz is outside 4000..96000' % sr)
    units = _mono_units(pcm)
    x = np.clip(np.round(units), -32768, 32767).astype(np.int16)
    frames = len(x)
    if frames == 0:
        raise ValueError('pcm is empty')
    if timeline is None:
        log.info('no timeline: lip-sync follows loudness (approximate)')
        timeline = timeline_from_amplitude(x, sr, fps=amplitude_fps)
    phones, words = normalize_timeline(timeline, sr, frames)
    if not phones:
        phones = [LwvPhone(0, frames, (SILENCE_CODE,), _label((SILENCE_CODE,)))]
    if not words and text and words_from_text:
        words = _words_from_text(text, phones, frames)
    elif words and text:
        tw = [w for w in str(text).split() if w]
        if [w.text.lower() for w in words] != [w.lower() for w in tw]:
            log.warning('timeline words (%d) differ from text words (%d); Agent may not keep the '
                        'balloon in step', len(words), len(tw))
    if out_rate == 'agent':
        target = agent_rate(sr, bool(words))
    elif out_rate is None:
        target = sr
    elif isinstance(out_rate, str):
        raise ValueError("out_rate must be 'agent', None or a sample rate, not %r" % (out_rate,))
    else:
        target = int(out_rate)
        if target < 4000 or target > 96000:
            raise ValueError('out_rate %d Hz is outside 4000..96000' % target)
    if target != sr:
        from ..wavio import resample
        y = resample(units, sr, target)
        x = np.clip(np.round(y), -32768, 32767).astype(np.int16)
        phones, words = _resample_marks(phones, words, frames, sr, target, len(x))
        log.info('LWV audio resampled from %d to %d Hz, the rate MS Agent plays it at%s', sr, target,
                 ' (a file with words always plays at %d Hz)' % AGENT_WORDS_RATE if words else '')
        sr, frames = target, len(x)
    blk = 2
    fmt = struct.pack('<HHIIHH', 1, 1, sr, sr * blk, blk, 16)
    data = x.astype('<i2').tobytes()
    wave_body = b'WAVE' + b'fmt ' + struct.pack('<I', len(fmt)) + fmt + b'data' + struct.pack('<I', len(data)) + data
    if len(data) & 1:
        wave_body += b'\0'
    riff = b'RIFF' + struct.pack('<I', len(wave_body)) + wave_body
    wm = _list(FOURCC_WMRK, _records((w.start * blk, w.end * blk, _ansi(w.text)) for w in words))
    pm = _list(FOURCC_PMRK, _records((p.start * blk, p.end * blk, p.label.encode('ascii')) for p in phones))
    blob = riff + _list(FOURCC_WPMK, wm + pm)
    info = LwvFile(rate=sr, channels=1, bits=16, format_tag=1, block_align=blk, fmt=fmt, data=data,
                   words=words, phones=phones, has_marks=True)
    return blob, info


def write_lwv(path: PathLike, pcm: Any, sr: int, text: Optional[str] = None, timeline: Any = None,
              **kw: Any) -> LwvFile:
    """Write an LWV file that MS Agent plays with lip-sync (``Speak text, "file.lwv"``).

    ``timeline`` gives the phones (and words): engine events (:func:`timeline_from_render`), a
    sing/perform timeline, or a dict/list (:func:`normalize_timeline`). Without one the mouth follows
    loudness. The file is written at the rate MS Agent plays without converting (16000 Hz when it
    has words; ``out_rate=None`` keeps ``sr``, see :func:`build_lwv`). Returns the parsed view of
    the written file. Keyword arguments go to :func:`build_lwv`."""
    blob, info = build_lwv(pcm, sr, text, timeline, **kw)
    path = os.fspath(path)
    tmp = path + '.tmp'
    with open(tmp, 'wb') as f:
        f.write(blob)
    os.replace(tmp, path)
    log.info('wrote %s: %.2f s, %d phones, %d words', path, info.seconds, len(info.phones), len(info.words))
    return info


# =============================================================================================
# reading / validation
# =============================================================================================
def _chunks(buf: bytes, start: int, end: int):
    """Yield (fourcc, body_start, body_size, next_pos) for the chunks in buf[start:end]."""
    pos = start
    while pos + 8 <= end:
        cid = buf[pos:pos + 4]
        size = struct.unpack_from('<I', buf, pos + 4)[0]
        body = pos + 8
        nxt = body + size + (size & 1)
        yield cid, body, size, nxt
        pos = nxt


def _read_records(buf: bytes, start: int, end: int, what: str) -> list[tuple[int, int, bytes]]:
    out = []
    pos = start
    while pos < end:
        if pos + 20 > end:
            raise FormatError('%s list: truncated record header at byte %d' % (what, pos))
        s, e, n = struct.unpack_from('<QQI', buf, pos)
        pos += 20
        if pos + n > end:
            raise FormatError('%s list: label of %d bytes runs past the list at byte %d' % (what, n, pos))
        lab = buf[pos:pos + n]
        pos += n
        out.append((s, e, lab.split(b'\0', 1)[0]))
    return out


def _decode_ansi(b: bytes) -> str:
    enc = 'mbcs' if sys.platform == 'win32' else 'cp1252'
    try:
        return b.decode(enc, errors='replace')
    except LookupError:
        return b.decode('cp1252', errors='replace')


def _player_marks(buf: bytes, wpmks: Sequence[tuple[int, int]], kind: bytes
                  ) -> tuple[Optional[int], list[tuple[int, int, bytes]]]:
    """The records of one mark ``kind`` (WMRK/PMRK) that MS Agent uses, and the index of the WPMK
    list they come from. mslwvtts (0x67f73188..0x67f73214) calls its reader (0x67f73361) once per
    top-level WPMK list, in file order: each call takes the first ``kind`` sub-list of the next WPMK
    list and returns nothing when that list has no such sub-list or it is empty. The caller keeps
    the last list read and stops at the first nothing. Confirmed in Agent (Merlin): 'm' marks then
    moving marks -> the mouth moves; moving then 'm' -> it stays closed; moving, a list without
    PMRK, then 'm' -> it moves."""
    kept: tuple[Optional[int], list] = (None, [])
    for i, (body, size) in enumerate(wpmks):
        recs: list = []
        for cid, b, s, _ in _chunks(buf, body + 4, body + size):
            if cid == b'LIST' and buf[b:b + 4] == kind:
                recs = _read_records(buf, b + 4, min(b + s, body + size), kind.decode('ascii'))
                break
        if not recs:
            break
        kept = (i, recs)
    return kept


def read_lwv(src: Union[PathLike, bytes, bytearray]) -> LwvFile:
    """Parse an LWV (or plain WAV) file. Raises :class:`voiceforge.errors.FormatError` when the
    WAVE part or a mark list is malformed. A plain WAV gives ``has_marks=False``.

    When the file has several top-level WPMK lists the words and phones are the ones MS Agent uses
    (see :func:`_player_marks`); ``mark_lists``, ``word_list`` and ``phone_list`` say which."""
    if isinstance(src, (bytes, bytearray, memoryview)):
        buf = bytes(src)
    else:
        with open(os.fspath(src), 'rb') as f:
            buf = f.read()
    if len(buf) < 12:
        raise FormatError('file too short for RIFF')
    riff = None
    wpmks: list[tuple[int, int]] = []
    end_of_chunks = 0
    for cid, body, size, nxt in _chunks(buf, 0, len(buf)):
        if body + size > len(buf):
            if cid == b'RIFF' and riff is None:
                riff = (body, len(buf) - body)
            end_of_chunks = len(buf)
            break
        if cid == b'RIFF' and riff is None and buf[body:body + 4] == b'WAVE':
            riff = (body, size)
        elif cid == b'LIST' and buf[body:body + 4] == FOURCC_WPMK:
            wpmks.append((body, size))
        end_of_chunks = min(nxt, len(buf))
    if riff is None:
        raise FormatError('no RIFF WAVE chunk')
    fmt = data = None
    for cid, body, size, _ in _chunks(buf, riff[0] + 4, riff[0] + riff[1]):
        if cid == b'fmt ' and fmt is None:
            fmt = buf[body:body + size]
        elif cid == b'data' and data is None:
            data = buf[body:body + size]
    if fmt is None or len(fmt) < 16:
        raise FormatError('WAVE without a valid fmt chunk')
    if data is None:
        raise FormatError('WAVE without a data chunk')
    tag, ch, rate, _avg, blk, bits = struct.unpack_from('<HHIIHH', fmt, 0)
    info = LwvFile(rate=rate, channels=ch, bits=bits, format_tag=tag, block_align=blk or 1, fmt=fmt,
                   data=data, has_marks=bool(wpmks), trailing=buf[end_of_chunks:],
                   mark_lists=len(wpmks))
    if not wpmks:
        return info
    b = info.block_align
    info.word_list, recs = _player_marks(buf, wpmks, FOURCC_WMRK)
    info.words = [LwvWord(int(s // b), int(e // b), _decode_ansi(lab)) for s, e, lab in recs]
    info.phone_list, recs = _player_marks(buf, wpmks, FOURCC_PMRK)
    info.phones = [LwvPhone(int(s // b), int(e // b), _parse_label(lab.decode('ascii', 'replace')),
                            lab.decode('ascii', 'replace')) for s, e, lab in recs]
    return info


def validate_lwv(src: Union[PathLike, bytes, bytearray, LwvFile]) -> list[str]:
    """Check a file against what the player needs; returns a list of problems (empty = OK).

    Checks: a WPMK list exists with WMRK and PMRK lists; the WAVE is PCM; marks are sorted, inside
    the data chunk, phones do not overlap and start at 0 without gaps; labels parse to IPA code
    points Agent's mouth table knows; ligatures are expanded; at most 8 codes per phone. With
    several WPMK lists the marks Agent uses are checked (see :func:`read_lwv`). Files written by
    :func:`write_lwv` always pass."""
    problems: list[str] = []
    try:
        info = src if isinstance(src, LwvFile) else read_lwv(src)
    except FormatError as e:
        return ['format: %s' % e]
    if info.format_tag != 1:
        problems.append('audio is format %d, not PCM (Agent converts it through ACM; untested)' % info.format_tag)
    if not info.has_marks:
        problems.append('no LIST WPMK: a plain WAV, the mouth gets no phonemes (it follows loudness)')
        return problems
    if not info.phones:
        problems.append('no phone marks (PMRK): Agent moves the mouth from loudness only, like a plain WAV')
    frames = info.frames
    prev_end = 0
    for i, p in enumerate(info.phones):
        if p.end < p.start:
            problems.append('phone %d ends before it starts' % i)
        if p.start < prev_end:
            problems.append('phone %d overlaps the previous one' % i)
        if i == 0 and p.start != 0:
            problems.append('phones start at sample %d, not 0 (the player labels the gap with the next phone)' % p.start)
        elif i and p.start > prev_end:
            problems.append('gap before phone %d (%d samples)' % (i, p.start - prev_end))
        if p.end > frames:
            problems.append('phone %d ends after the audio (%d > %d)' % (i, p.end, frames))
        if len(p.codes) > MAX_CODES_PER_PHONE:
            problems.append('phone %d has %d codes (max %d)' % (i, len(p.codes), MAX_CODES_PER_PHONE))
        for c in p.codes:
            if c != SILENCE_CODE and c not in IPA_MOUTH:
                problems.append('phone %d: U+%04X is not in Agent\'s mouth table (Agent shows the closed mouth)' % (i, c))
        if any(0x2A3 <= v <= 0x2A8 for v in _raw_codes(p.label)):
            problems.append('phone %d uses a ligature code (U+02A3..U+02A8); the player expands it' % i)
        prev_end = max(prev_end, p.end)
    prev = -1
    for i, w in enumerate(info.words):
        if w.start < prev:
            problems.append('word %d (%r) is out of order' % (i, w.text))
        if w.end > frames or w.end < w.start:
            problems.append('word %d (%r) has a bad span' % (i, w.text))
        if not w.text.strip():
            problems.append('word %d is empty' % i)
        prev = w.start
    if info.trailing.strip(b'\0'):
        problems.append('%d unexpected bytes after the last chunk' % len(info.trailing))
    return problems


def _raw_codes(label: str) -> list[int]:
    out = []
    for part in str(label).split('+'):
        try:
            out.append(int(part.strip(), 0))
        except ValueError:
            pass
    return out


def check(src: Union[PathLike, bytes, bytearray, LwvFile]) -> LwvFile:
    """Read and validate; raise :class:`voiceforge.errors.ValidationError` listing the problems."""
    info = src if isinstance(src, LwvFile) else read_lwv(src)
    problems = validate_lwv(info)
    if problems:
        raise ValidationError('LWV file has %d problem(s)' % len(problems), problems)
    return info
