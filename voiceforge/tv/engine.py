"""Read and patch L&H TruVoice American English (``tv_enua.dll`` 6.0.0.10).

TruVoice is a rule-based **formant synthesizer** (Klatt-style cascade/parallel resonators, 22
parameter tracks per frame, 11025 Hz; 8000 Hz for the "Phone Optimized" modes). Its ten SAPI 4
modes ("Adult Male #1".."#8", "Adult Female #1".."#2") are not separate voice files: they are ten
*speaker definitions* inside the DLL, a 15-value row per speaker plus seven per-speaker tables
(``docs/formats/truvoice.md`` has the addresses and the measurements). :class:`TruVoiceDLL` reads
them, lets you change them, rename the modes, give the engine a fresh identity (new engine CLSID,
so all mode GUIDs are new and the copy can be installed next to the stock engine), change how many
modes the engine lists (one mode only, or the ten built-in 8 kHz "Phone Optimized" twins as well),
and writes a patched copy::

    >>> from voiceforge.tv import TruVoiceDLL
    >>> tv = TruVoiceDLL.load()                      # the installed tv_enua.dll (read only)
    >>> m = tv.mode('Adult Male #2')
    >>> tv.set_param(m, 'f1_scale', 35)              # +35 % first formant
    >>> tv.rename_mode(m, name='Captain Gruff, American English', speaker='Gruff')
    >>> tv.new_identity()                            # fresh engine CLSID -> fresh mode GUIDs
    >>> tv.save('build/tv_gruff.dll')

Only data, string pointers and a handful of immediates are changed, plus one optional code patch:
:meth:`TruVoiceDLL.set_whisper` rewrites a 41-byte block of the frame builder so that a whispering
mode's breath noise follows its voicing track (the stock engine has almost no breath noise in vowels,
so a whisper made of voicing level 0 and aspiration alone loses its vowels). Every location is
verified on load (the code that reads each table must still point at it, the whisper block must be
the stock code or that patch), so an unknown build is refused instead of being patched blindly.
Never patch the installed file: :meth:`TruVoiceDLL.save` writes a new file and refuses to overwrite
the source.
"""
from __future__ import annotations

import copy
import hashlib
import logging
import os
import struct
import uuid
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional, Union

from .. import limits
from ..errors import FormatError, ValidationError, VoiceForgeError

log = logging.getLogger('voiceforge.tv.engine')

PathLike = Union[str, 'os.PathLike[str]']

# ---------------------------------------------------------------------------------------------
# identity of the supported build
# ---------------------------------------------------------------------------------------------
ENGINE_CLSID = '{CA141FD0-AC7F-11D1-97A3-0060082730FF}'
"""CLSID of the stock TruVoice engine; mode GUIDs are this GUID with the last byte = mode index."""
ENGINE_KEY = 'TruVoiceAmEnglish'
"""Value name under ``HKLM\\SOFTWARE\\Voice\\TextToSpeech\\Engine`` that registers the engine."""
STOCK_SHA256 = 'e0beb19c3536561f603474e3d5e3c3dff341745d317bc4d1463e2abf182bb18d'
"""SHA-256 of the stock ``tv_enua.dll`` 6.0.0.10 (1,276,416 bytes, 30 Sep 1998)."""
STOCK_SIZE = 1276416
IMAGE_BASE = 0x10000000
SAMPLE_RATE = 11025
PHONE_SAMPLE_RATE = 8000
NUM_SLOTS = 10

# speaker row table: 10 rows x 15 int32 (read by the frame builder 0x100370a0)
ROW_TABLE = 0x100cc368
ROW_STRIDE = 60
# per-speaker int32[10] tables
T_PITCH = 0x100cc618       # default pitch (Hz)          read at 0x1007902a (mode open), 0x1000c7b2 (dialog Default)
T_SPEED = 0x100cc668       # default speed (words/min)   read at 0x1007903f, 0x1000c75e
T_INTONATION = 0x100cc6e0  # accent / intonation range   read at 0x100408a2, 0x10040abe (Q15, 32766 = 1.0)
T_VOICE_GAIN = 0x100cc6b8  # voicing source level        read at 0x100378ae (frame word 0x19d2)
T_TILT = 0x100cc5c0        # output filter coefficient   read at 0x10010407: y = (x - k/100 * x[n-1]) * gain
T_FRIC_SCALE = 0x101287c8  # frication-target scale      read at 0x1005948a.. (skipped for slot 0)
T_FRIC_FMAX = 0x100cc690   # cap of the 4th frication target (Hz), read at 0x10059530, 0x1005f71e
# tables that exist per speaker but have no audible effect in our renders (documented, not exposed)
T_UNUSED_640 = 0x100cc640  # 13 (Amos 9): copied to voice state +0x24 at 0x10039180; no effect found

# displacement fields (VA of the 4-byte address inside the instruction) that must reference each
# table; verified on load so that an unknown build is never patched (all have base relocations)
_TABLE_REFS = {
    ROW_TABLE: (0x10037194, 0x1003719b),
    T_PITCH: (0x1000c7b5, 0x1000c7bf, 0x10039170, 0x100746aa, 0x10077911, 0x1007902d),
    T_SPEED: (0x1000c761, 0x100391ab, 0x1007791f, 0x10079041),
    T_INTONATION: (0x100408a5, 0x10040ac1),
    T_VOICE_GAIN: (0x100378b2,),
    T_TILT: (0x1001040a,),
    T_FRIC_SCALE: (0x1005948d, 0x100594bd, 0x100594e7, 0x1005950d),
    T_FRIC_FMAX: (0x10059533, 0x1005f721),
    T_UNUSED_640: (0x10039183,),
}
# engine CLSID template (16 bytes in .rdata), compared by DllGetClassObject (0x1007cbe0, 16 bytes)
# and ITTSEnum::Select (0x1007e3e4: first 15 bytes; the last byte of a mode GUID is its index)
GUID_TEMPLATE = 0x10084ce8
_GUID_REFS = (0x1007cbe1, 0x1007d5b7, 0x1007e3ea)
# mode enumeration (0x1007d570): count = 10 (immediate), index % 10 = speaker, index / 10 = phone.
# ITTSEnum::Select refuses a mode GUID whose last byte is >= count, so the count also limits which
# slots can be used: count 1 = a one-mode engine (slot 0 only), 20 = all ten plus their phone twins
MODE_COUNT_VAR = 0x1013670c
MODE_COUNT_IMM = 0x1007d586          # imm32 of "mov dword ptr [0x1013670c], 0xa"
_MODE_COUNT_INSN = bytes.fromhex('c7050c671310')
MAX_MODE_COUNT = 20                  # the mode-info array at 0x10128c40 has 20 entries
FEMALE_CMP_IMM = 0x1007d810          # imm8 of "cmp eax, 7" (slot > 7 -> wGender = female)
_FEMALE_CMP_INSN = bytes.fromhex('83f8')
# per slot: (VA of the imm32 that points at the UTF-16 speaker name, VA of the imm32 that points at
# the ASCII mode-name base); slot 0 is the switch's default case
_NAME_REFS = (
    (0x1007d706, 0x1007d715), (0x1007d634, 0x1007d643), (0x1007d64d, 0x1007d65c), (0x1007d666, 0x1007d675),
    (0x1007d67f, 0x1007d68e), (0x1007d698, 0x1007d6a7), (0x1007d6ae, 0x1007d6bd), (0x1007d6c4, 0x1007d6d3),
    (0x1007d6da, 0x1007d6e9), (0x1007d6f0, 0x1007d6ff),
)
SUFFIX_REF = 0x1007d769              # imm32 of "mov edi, 0x1010596c" (' (TruVoice)', appended to mode names)
ENGINE_KEY_REFS = (0x1007cf26, 0x1007d22b)   # DllRegisterServer / DllUnregisterServer push of 'TruVoiceAmEnglish'
ENGINE_KEY_SLOT = 0x10105718         # 'TruVoiceAmEnglish' + 3 NULs = 20 bytes in place
# Whisper patch (round 4, docs/formats/truvoice.md section 6). The frame builder (0x100370a0) adds the
# speaker's aspiration (row[12]) to the frame's aspiration track, caps the sum at 107 and looks it up in the
# level table that the voicing track also uses, 35 steps further down. Steady vowels carry almost no
# aspiration, so with the voicing level at 0 they stay about 22 dB under the consonants at any aspiration (the
# whisper effect of rounds 2-3 lost its vowels). The patched block gives a speaker whose row[12] is negative,
# in every voiced frame, aspiration = max(track, voicing track - row[12]), without the offset: the breath
# noise follows the voicing contour. Other speakers take the stock path. The block makes room by reading the
# pulse shape and the open quotient from the speaker row (edi) at their four uses (WHISPER_READS) instead of
# from two stack copies; edi holds the row from 0x10037198 to past the last use, and no branch enters the
# block or jumps back into that range.
WHISPER_BLOCK = 0x100372b1
_WHISPER_STOCK = bytes.fromhex(
    '8b5734' '8b4738' '89542474' '8b5730' '89442478'  # pulse shape, open quotient -> stack; edx = row[12]
    '8b442434' '03c2'                                  # eax = aspiration track + row[12]
    '83f86b' '89442434' '7e09' 'b86b000000' '89442434')  # capped at 107
_WHISPER_CODE = bytes.fromhex(
    '8b5730'                  # mov edx, [edi+0x30]      row[12]
    '8b442434'                # mov eax, [esp+0x34]      aspiration track
    '85d2' '7910'             # test edx, edx; jns add   row[12] >= 0: stock path
    '8b4c242c' 'e308'         # mov ecx, [esp+0x2c]; jecxz none   voicing track (0: unvoiced frame)
    '2bca' '3bc1' '7d02' '8bc1'  # ecx = voicing - row[12]; eax = max(eax, ecx)
    '33d2'                    # none: xor edx, edx      no offset
    '03c2'                    # add: add eax, edx
    '83f86b' '7e03' '6a6b' '58'  # cap at 107
    '89442434')               # mov [esp+0x34], eax
WHISPER_READS = (            # (VA, stock: the stack copy, patched: the speaker row field + nop)
    (0x100373e3, bytes.fromhex('8b5c2474'), bytes.fromhex('8b5f3490')),   # mov ebx, pulse shape
    (0x10037425, bytes.fromhex('8b542478'), bytes.fromhex('8b573890')),   # mov edx, open quotient
    (0x10037472, bytes.fromhex('8b4c2474'), bytes.fromhex('8b4f3490')),   # mov ecx, pulse shape
    (0x1003749f, bytes.fromhex('8b4c2478'), bytes.fromhex('8b4f3890')),   # mov ecx, open quotient
)

#: Old (rounds 2-3) limit of (1 + fric_scale/32768) * (1 + f3_scale/100); kept for imports only. The crash it
#: approximated is the F3-F2 gap of the frication amplitude table, now the voiceforge.limits rule 'truvoice.f3_gap'
#: (it also depends on F2, and e.g. F3 +22 % with fric_scale 6000, product 1.44, crashes).
MAX_FRIC_COMBINED = limits.TV_FRIC_SAFE
MAX_MODE_NAME = 100                  # sprintf buffer is 128 bytes incl. the suffix
MAX_SPEAKER = 60
MAX_SUFFIX = 24
_VF_SECTION = '.vftv'
_VF_MAGIC = b'VFTV1\0\0\0'

STOCK_MODES = (
    ('Adult Male #1, American English', 'Peter'),
    ('Adult Male #2, American English', 'Sidney'),
    ('Adult Male #3, American English', 'Eddie'),
    ('Adult Male #4, American English', 'Douglas'),
    ('Adult Male #5, American English', 'Biff'),
    ('Adult Male #6, American English', 'Amos'),
    ('Adult Male #7, American English', 'Melvin'),
    ('Adult Male #8, American English', 'Alex'),
    ('Adult Female #1, American English', 'Wanda'),
    ('Adult Female #2, American English', 'Julia'),
)
STOCK_SUFFIX = ' (TruVoice)'


# ---------------------------------------------------------------------------------------------
# parameters
# ---------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ParamSpec:
    """One editable speaker parameter.

    ``where`` is ``'row'`` (field ``index`` of the 15-value speaker row at :data:`ROW_TABLE`) or
    ``'table'`` (int32[10] table at ``va``). ``lo``/``hi`` are the limits the writer enforces with
    extreme mode off: the engine itself does not range-check these values and reads lookup tables
    with them, so values outside the tested range can crash it. The extreme range, the recommended
    range and the crash tiers come from :mod:`voiceforge.limits` (``'truvoice.<key>'``, measured)."""
    key: str
    label: str
    where: str
    index: int
    va: int
    lo: int
    hi: int
    unit: str
    group: str
    help: str

    @property
    def limit(self) -> 'limits.Limit':
        """The measured limits of this parameter (:mod:`voiceforge.limits`)."""
        return limits.get('truvoice', self.key)

    def bounds(self, extreme: Optional[bool] = None) -> tuple[int, int]:
        """``(lo, hi)`` the writer accepts: :attr:`lo`..:attr:`hi`, or the extreme range in extreme mode
        (``extreme`` None = the switch of :mod:`voiceforge.limits`)."""
        if not limits.resolve(extreme):
            return self.lo, self.hi
        lo, hi = self.limit.bounds(True)
        return int(min(lo, self.lo)), int(max(hi, self.hi))

    def to_dict(self, extreme: Optional[bool] = None) -> dict:
        """Slider description; ``min``/``max`` follow the mode, ``rec_min``.. ``ext_max`` give every range."""
        lo, hi = self.bounds(extreme)
        r = self.limit.range
        return {'key': self.key, 'label': self.label, 'type': 'int', 'min': lo, 'max': hi, 'unit': self.unit,
                'group': self.group, 'help': self.help, 'step': 1, 'rec_min': r.rec_lo, 'rec_max': r.rec_hi,
                'normal_min': self.lo, 'normal_max': self.hi, 'ext_min': r.ext_lo, 'ext_max': r.ext_hi}


def _row(key, label, idx, lo, hi, unit, group, help_):
    return ParamSpec(key, label, 'row', idx, ROW_TABLE, lo, hi, unit, group, help_)


def _tab(key, label, va, lo, hi, unit, group, help_):
    return ParamSpec(key, label, 'table', 0, va, lo, hi, unit, group, help_)


PARAMS: tuple[ParamSpec, ...] = (
    _tab('base_pitch', 'Baseline pitch', T_PITCH, 50, 400, 'Hz', 'pitch & speed',
         'Default pitch of the mode (the SAPI pitch attribute when a program sets none). The intonation '
         'rises above it. Male #1 85, Female #1 208. A program\'s pitch setting or a \\Pit=\\ tag overrides it.'),
    _tab('base_speed', 'Default speed', T_SPEED, 50, 250, 'words/min', 'pitch & speed',
         'Default speaking rate (the SAPI speed attribute). 150 for all modes except Male #6 (120). '
         'Values below 50 crash the engine. A program\'s speed setting or \\Spd=\\ overrides it.'),
    _tab('intonation', 'Intonation range', T_INTONATION, 0, 65535, 'x/32766', 'pitch & speed',
         'How far accents and phrase contours rise above the baseline: 32766 = normal, 0 = nearly '
         'monotone (median pitch falls to the baseline), 65535 = about twice the normal excursions.'),
    _row('f1_scale', 'Formant 1 (F1)', 0, -40, 60, '%', 'vocal tract',
         'Scales the first formant (mouth opening). Female #1 +32 %. Together with F2-F4: + = smaller head/younger, '
         '- = bigger head/deeper.'),
    _row('f2_scale', 'Formant 2 (F2)', 2, -40, 60, '%', 'vocal tract',
         'Scales the coded second formant (F2 = 504 Hz + 8 Hz x code, so +30 % moves F2 by about 30 % of '
         '(F2 - 504 Hz)). Female #1 +36 %.'),
    _row('f3_scale', 'Formant 3 (F3)', 4, -40, 45, '%', 'vocal tract',
         'Scales the third formant. Female #1 +25 %. Keep it at or below +45 %: higher values can read past the '
         'engine\'s frequency table.'),
    _row('f4_scale', 'Formant 4 (F4)', 6, -40, 45, '%', 'vocal tract',
         'Scales the fourth formant (kept at least 320 Hz above F3 and below Nyquist by the engine). Female +8 %.'),
    _row('f5_hz', 'Formant 5 (F5)', 8, 2500, 6000, 'Hz', 'vocal tract',
         'Fixed fifth formant (raised to F4 + 400 Hz when lower). Above 5512 Hz the resonator is bypassed '
         '(Female #1, Male #2 and #7 use 5970-6000). Male #1 3970. Avoid about 4600-5511 Hz with a narrow B5: '
         'a resonance just below the Nyquist frequency boosts the output, and 5100-5500 Hz clips heavily.'),
    _row('b1_scale', 'Bandwidth 1 (B1)', 1, -50, 150, '%', 'vocal tract',
         'Scales the F1 bandwidth: + = duller, more damped (and quieter), - = sharper, more ringing.'),
    _row('b2_scale', 'Bandwidth 2 (B2)', 3, -50, 150, '%', 'vocal tract', 'Scales the F2 bandwidth.'),
    _row('b3_scale', 'Bandwidth 3 (B3)', 5, -50, 150, '%', 'vocal tract', 'Scales the F3 bandwidth.'),
    _row('b4_hz', 'Bandwidth 4 (B4)', 7, 40, 1400, 'Hz', 'vocal tract', 'Fixed F4 bandwidth. Male #1 300, Female #1 600.'),
    _row('b5_hz', 'Bandwidth 5 (B5)', 9, 40, 1400, 'Hz', 'vocal tract', 'Fixed F5 bandwidth. Male #1 200, Female #2 500.'),
    _row('pulse_shape', 'Glottal pulse shape', 13, 0, 31, 'index', 'voice source',
         'Shape of the voicing pulse: low = smooth, soft, darker and quieter (Female #2 uses 1); high = sharp, '
         'bright, pressed and louder (Male #1 uses 17); 26-31 is harsh and buzzy.'),
    _row('open_quotient', 'Open quotient', 14, 1, 16, 'index', 'voice source',
         'How long the glottis stays open per period: low = tense, creaky; high = lax, soft, breathy '
         '(H1-H2 rises from -6 dB at 2 to +7 dB at 16). Male #1 8, Female #1 15.'),
    _row('aspiration', 'Breathiness (aspiration)', 12, 0, 70, 'dB', 'voice source',
         'Offset added to the aspiration-noise track (dB-like units, steep level table). Up to about 40 it adds '
         'breath to /h/, onsets and transitions (steady vowels barely change); about 45-50 makes vowels noisy; '
         'from 50 the noise drowns the voice and the output clips. Female #1 15. With the whisper effect it is the '
         'whisper level instead: the breath noise follows the voicing track this many steps above it.'),
    _row('jitter', 'Jitter (pitch wobble)', 10, 0, 15, 'step', 'voice source',
         'Random period-to-period pitch perturbation: 0 = perfectly steady, 4-8 = natural/rough, 15 = '
         'very hoarse (measured local jitter 3.7 % -> 55 %).'),
    _row('shimmer', 'Shimmer (loudness wobble)', 11, 0, 15, 'step', 'voice source',
         'Random period-to-period amplitude perturbation: 0 = steady, 15 = strongly rough (measured local '
         'shimmer 5 % -> 26 %).'),
    _tab('voice_gain', 'Voicing level', T_VOICE_GAIN, 0, 32767, 'x/32768', 'voice source',
         'Level of the voiced (periodic) source relative to the noise sources: 17368 for most voices, '
         '30000 for Male #4. Lower = weaker vowels and relatively stronger consonant noise.'),
    _tab('tilt', 'Output tilt', T_TILT, -100, 100, '%', 'output',
         'First-order output filter y = x - (tilt/100) x[n-1]: + = brighter/thinner, - = darker/warmer. '
         'Male #8 and Female #1 use -85.'),
    _tab('fric_scale', 'Consonant noise brightness', T_FRIC_SCALE, -12000, 12000, 'x/32768', 'output',
         'Scales the frication (hiss) resonances of consonants by (1 + value/32768). Ignored by the engine '
         'for slot 0 (Adult Male #1). 0 for all stock voices.'),
    _tab('fric_fmax', 'Consonant noise ceiling', T_FRIC_FMAX, 1000, 5000, 'Hz', 'output',
         'Upper limit of the highest frication resonance (4090 for all stock voices); lower = duller s/sh. '
         'Slot 0 (Adult Male #1) largely ignores it: the engine skips the main cap for that slot.'),
)
F5_BYPASS_HZ = 5512                  # Nyquist at 11025 Hz: an F5 above it bypasses the resonator
F5_CLIP_ZONE = (5000, F5_BYPASS_HZ)  # F5 here with B5 200 clipped the output heavily (measured)
SLOT0_IGNORED = ('fric_scale', 'fric_fmax')
"""Parameters the engine skips (fric_scale) or mostly skips (fric_fmax) for speaker slot 0
(``cmp eax, ebx; je`` at 0x10059482 jumps over the scale reads and the first ceiling read)."""
PARAM_KEYS = tuple(p.key for p in PARAMS)
_SPEC = {p.key: p for p in PARAMS}

# stock values (row fields by index, then tables), checked by the tests against the real DLL
STOCK_ROWS = (
    (0, 0, 0, 0, 0, 0, 0, 300, 3970, 200, 0, 0, 0, 17, 8),
    (20, 9, 7, 10, -4, -4, 0, 400, 5970, 200, 1, 2, 15, 17, 10),
    (24, 12, 25, 13, 15, 14, 7, 290, 4100, 280, 1, 1, 7, 10, 9),
    (-18, -19, -25, -25, -22, -22, -18, 280, 3500, 230, 1, 1, 5, 11, 10),
    (-30, -30, -24, -25, -29, -29, -25, 300, 3770, 200, 1, 1, 5, 16, 10),
    (-8, -8, -8, -7, -7, -8, -5, 300, 3800, 200, 5, 3, 6, 10, 9),
    (24, -14, 12, 0, 10, 0, 0, 437, 5970, 200, 2, 2, 0, 4, 8),
    (-8, 8, -9, 10, -8, 12, 0, 300, 3970, 200, 2, 2, 12, 5, 11),
    (32, 37, 36, 37, 25, 38, 8, 600, 6000, 400, 1, 1, 15, 4, 15),
    (19, 19, 27, 14, 21, 18, 8, 586, 4900, 500, 1, 2, 13, 1, 14),
)
STOCK_TABLES = {
    T_PITCH: (85, 50, 125, 73, 129, 89, 117, 203, 208, 152),
    T_SPEED: (150, 150, 150, 150, 150, 120, 150, 150, 150, 150),
    T_INTONATION: (32766,) * 10,
    T_VOICE_GAIN: (17368, 17368, 17368, 30000, 17368, 24000, 24000, 17368, 17368, 20000),
    T_TILT: (0, 2, -80, -22, 11, -42, 26, -85, -85, -36),
    T_FRIC_SCALE: (0,) * 10,
    T_FRIC_FMAX: (4090,) * 10,
}


def stock_params(slot: int) -> dict[str, int]:
    """The stock parameter values of mode slot ``slot`` (0..9) of tv_enua.dll 6.0.0.10."""
    out = {}
    for p in PARAMS:
        out[p.key] = STOCK_ROWS[slot][p.index] if p.where == 'row' else STOCK_TABLES[p.va][slot]
    return out


def param_spec(key: str) -> ParamSpec:
    """The :class:`ParamSpec` for ``key`` (raises KeyError with the valid keys)."""
    try:
        return _SPEC[key]
    except KeyError:
        raise KeyError('unknown TruVoice parameter %r (valid: %s)' % (key, ', '.join(PARAM_KEYS))) from None


# ---------------------------------------------------------------------------------------------
# GUID helpers
# ---------------------------------------------------------------------------------------------
def _guid_str(b: bytes) -> str:
    return '{%s}' % str(uuid.UUID(bytes_le=bytes(b))).upper()


def _guid_bytes(s: str) -> bytes:
    try:
        return uuid.UUID(s.strip().strip('{}')).bytes_le
    except (ValueError, AttributeError) as e:
        raise ValueError('not a GUID: %r' % (s,)) from e


def mode_guid(engine_clsid: str, index: int) -> str:
    """Mode GUID = the engine CLSID with its last byte replaced by the mode index."""
    b = bytearray(_guid_bytes(engine_clsid))
    b[15] = index & 0xff
    return _guid_str(bytes(b))


def new_engine_clsid() -> str:
    """A fresh random engine CLSID whose last byte is 0xFF (as the stock one), so that no mode GUID
    (last byte = 0..19) can equal it."""
    b = bytearray(uuid.uuid4().bytes_le)
    b[15] = 0xff
    return _guid_str(bytes(b))


# ---------------------------------------------------------------------------------------------
# model
# ---------------------------------------------------------------------------------------------
@dataclass
class TruVoiceMode:
    """One of the ten mode slots. ``name`` is the mode-name base (the engine appends
    :attr:`TruVoiceDLL.suffix`); ``params`` holds every key of :data:`PARAMS`. ``whisper``: the mode
    whispers (:meth:`TruVoiceDLL.set_whisper`); its ``aspiration`` is then the whisper level, how many
    level steps the breath noise lies above the voicing track."""
    index: int
    name: str
    speaker: str
    gender: str
    guid: str
    params: dict = field(default_factory=dict)
    whisper: bool = False

    @property
    def label(self) -> str:
        """The short name used across VoiceForge, e.g. 'Adult Male #1'."""
        return self.name.split(',')[0].strip()

    def full_name(self, suffix: str = STOCK_SUFFIX) -> str:
        """The SAPI mode name (szModeName) the engine reports."""
        return self.name + suffix

    def to_dict(self, suffix: str = STOCK_SUFFIX) -> dict:
        return {'index': self.index, 'name': self.name, 'mode_name': self.full_name(suffix), 'label': self.label,
                'speaker': self.speaker, 'gender': self.gender, 'guid': self.guid, 'params': dict(self.params),
                'whisper': self.whisper}


class TruVoiceDLL:
    """An in-memory tv_enua.dll with editable speaker definitions and identity.

    Attributes: ``modes`` (10 :class:`TruVoiceMode`, listed or not), ``engine_clsid``, ``engine_key``,
    ``suffix``, ``mode_count`` (how many modes the engine lists: 1..10 = slots 0..n-1, 11..20 = all
    ten slots plus the 8 kHz "Phone Optimized" twins 10..n-1; stock 10), ``phone_modes`` (read-only:
    ``mode_count > 10``), ``female_from`` (first slot reported as female; 8 in the stock engine),
    ``source_path``, ``sha256`` (of the loaded bytes), ``stock`` (True when the loaded file is the
    unmodified 6.0.0.10 build)."""

    #: extreme mode for :meth:`set_param`, :meth:`validate`, :meth:`to_bytes` and :meth:`save` when they are
    #: called without ``extreme=`` (None = the switch of :mod:`voiceforge.limits`); set by the character
    #: backend so that a render of an extreme character (tv.render.resolve -> to_bytes()) is accepted
    extreme: Optional[bool] = None

    def __init__(self, data: bytes, path: Optional[str] = None):
        from ..lh.pe import PEImage          # PE reader shared with the TTS3000 voice fonts
        self._data = bytes(data)
        self.source_path = os.path.abspath(path) if path else None
        self.sha256 = hashlib.sha256(self._data).hexdigest()
        self.stock = self.sha256 == STOCK_SHA256
        try:
            self._pe = PEImage(self._data, path)
        except FormatError as e:
            raise FormatError('%s is not a PE image: %s' % (path or 'data', e)) from e
        self._check_build()
        self._read()
        self._orig = self._snapshot()

    # -- construction ---------------------------------------------------------------------------
    @classmethod
    def load(cls, path: Optional[PathLike] = None) -> 'TruVoiceDLL':
        """Load ``path`` (default: the installed tv_enua.dll, see :func:`voiceforge.tv.installed_dll`)."""
        if path is None:
            from . import installed_dll
            path = installed_dll()
            if path is None:
                raise VoiceForgeError('TruVoice (tv_enua.dll) is not installed and no path was given. Install '
                                      'the L&H TruVoice American English engine (tv_enua.exe, the MS Agent '
                                      'download) or set VOICEFORGE_TRUVOICE to a copy of tv_enua.dll.')
        p = os.fspath(path)
        try:
            with open(p, 'rb') as f:
                data = f.read()
        except OSError as e:
            raise VoiceForgeError('cannot read %s: %s' % (p, e)) from e
        return cls(data, p)

    @classmethod
    def from_bytes(cls, data: bytes) -> 'TruVoiceDLL':
        return cls(data)

    # -- low level ------------------------------------------------------------------------------
    def _off(self, va: int) -> int:
        off = self._pe.rva_to_offset(va - IMAGE_BASE)
        if off is None:
            raise FormatError('VA 0x%08x is not file-backed in this image' % va)
        return off

    def _u32(self, va: int, data: Optional[bytes] = None) -> int:
        return struct.unpack_from('<I', data if data is not None else self._data, self._off(va))[0]

    def _i32(self, va: int) -> int:
        return struct.unpack_from('<i', self._data, self._off(va))[0]

    def _read_va(self, va: int, n: int) -> bytes:
        o = self._off(va)
        return self._data[o:o + n]

    def _cstr(self, va: int, limit: int = 256) -> str:
        b = self._pe.read(va, limit)
        i = b.find(b'\0')
        if i < 0:
            raise FormatError('unterminated string at 0x%08x' % va)
        return b[:i].decode('latin1')

    def _wstr(self, va: int, limit: int = 256) -> str:
        b = self._pe.read(va, 2 * limit)
        for i in range(0, len(b) - 1, 2):
            if b[i] == 0 and b[i + 1] == 0:
                return b[:i].decode('utf-16-le')
        raise FormatError('unterminated UTF-16 string at 0x%08x' % va)

    def _check_build(self) -> None:
        pe = self._pe
        if pe.machine != 0x14c or pe.image_base != IMAGE_BASE:
            raise FormatError('not the 32-bit TruVoice engine (machine 0x%x, base 0x%x)' % (pe.machine, pe.image_base))
        if 'DllGetClassObject' not in pe.exports:
            raise FormatError('no DllGetClassObject export: not a SAPI 4 engine DLL')
        problems = []
        for table, refs in _TABLE_REFS.items():
            for r in refs:
                try:
                    if self._u32(r) != table:
                        problems.append('code at 0x%08x does not reference table 0x%08x' % (r, table))
                except FormatError:
                    problems.append('0x%08x not in the image' % r)
        for r in _GUID_REFS:
            if self._u32(r) != GUID_TEMPLATE:
                problems.append('GUID template reference at 0x%08x moved' % r)
        if self._read_va(MODE_COUNT_IMM - 6, 6) != _MODE_COUNT_INSN:
            problems.append('mode-count instruction not found at 0x%08x' % (MODE_COUNT_IMM - 6))
        if self._read_va(FEMALE_CMP_IMM - 2, 2) != _FEMALE_CMP_INSN:
            problems.append('gender split instruction not found at 0x%08x' % (FEMALE_CMP_IMM - 2))
        for sp, nm in _NAME_REFS:
            if self._read_va(sp - 1, 1) != b'\x68' or self._read_va(nm - 1, 1) != b'\xbf':
                problems.append('mode-name instructions not found at 0x%08x/0x%08x' % (sp, nm))
        if self._read_va(SUFFIX_REF - 1, 1) != b'\xbf':
            problems.append('mode-name suffix instruction not found at 0x%08x' % SUFFIX_REF)
        if self._whisper_code() is None:
            problems.append('the frame builder at 0x%08x is neither the stock code nor the whisper patch' % WHISPER_BLOCK)
        for r in ENGINE_KEY_REFS:
            if self._u32(r) != ENGINE_KEY_SLOT:
                problems.append('engine key reference at 0x%08x moved' % r)
        if problems:
            raise FormatError('unsupported tv_enua.dll build (only TruVoice 6.0.0.10 is supported): '
                              + '; '.join(problems[:5]))

    def _read(self) -> None:
        self.engine_clsid = _guid_str(self._read_va(GUID_TEMPLATE, 16))
        count = self._u32(MODE_COUNT_IMM)
        if not 1 <= count <= MAX_MODE_COUNT:
            raise FormatError('unexpected mode count %d' % count)
        self.mode_count = count
        cmp = struct.unpack('b', self._read_va(FEMALE_CMP_IMM, 1))[0]
        self.female_from = cmp + 1
        self.suffix = self._cstr(self._u32(SUFFIX_REF))
        self.engine_key = self._cstr(self._u32(ENGINE_KEY_REFS[0]))
        self.modes: list[TruVoiceMode] = []
        patched = bool(self._whisper_code())
        for i, (sp, nm) in enumerate(_NAME_REFS):
            params = {}
            for p in PARAMS:
                if p.where == 'row':
                    params[p.key] = self._i32(ROW_TABLE + ROW_STRIDE * i + 4 * p.index)
                else:
                    params[p.key] = self._i32(p.va + 4 * i)
            whisper = patched and params['aspiration'] < 0      # the patch marks a whispering mode this way
            if whisper:
                params['aspiration'] = -params['aspiration']
            self.modes.append(TruVoiceMode(index=i, name=self._cstr(self._u32(nm)), speaker=self._wstr(self._u32(sp)),
                                           gender='female' if i >= self.female_from else 'male',
                                           guid=mode_guid(self.engine_clsid, i), params=params, whisper=whisper))

    def _whisper_code(self) -> Optional[bool]:
        """False = the stock frame builder, True = the whisper patch, None = neither (unknown build)."""
        block = self._read_va(WHISPER_BLOCK, len(_WHISPER_STOCK))
        reads = [self._read_va(va, len(old)) for va, old, _ in WHISPER_READS]
        if block == _WHISPER_STOCK and reads == [old for _, old, _ in WHISPER_READS]:
            return False
        if block == _WHISPER_CODE and reads == [new for _, _, new in WHISPER_READS]:
            return True
        return None

    def _snapshot(self) -> dict:
        return {'engine_clsid': self.engine_clsid, 'engine_key': self.engine_key, 'suffix': self.suffix,
                'mode_count': self.mode_count, 'female_from': self.female_from,
                'modes': [(m.name, m.speaker, dict(m.params)) for m in self.modes],
                'whisper': [m.whisper for m in self.modes]}

    # -- queries --------------------------------------------------------------------------------
    @property
    def sample_rate(self) -> int:
        return SAMPLE_RATE

    @property
    def phone_modes(self) -> bool:
        """True when the engine also lists "Phone Optimized" twins (mode count above 10)."""
        return self.mode_count > NUM_SLOTS

    def listed(self, index: int) -> bool:
        """True when the engine lists (and lets programs select) mode index ``index`` (0..19)."""
        return 0 <= index < self.mode_count

    def mode(self, key: Union[int, str, TruVoiceMode]) -> TruVoiceMode:
        """A mode by slot index (0..9, listed or not; 10..19 = a listed phone-optimized twin), mode GUID,
        full or short name ('Adult Male #1'), or speaker name ('Peter'); case-insensitive."""
        if isinstance(key, TruVoiceMode):
            return self.modes[key.index]
        if isinstance(key, int):
            if 0 <= key < NUM_SLOTS or NUM_SLOTS <= key < self.mode_count:
                return self.modes[key % 10]
            raise KeyError('no TruVoice mode slot %d' % key)
        k = str(key).strip().lower()
        for m in self.modes:
            if k in (m.guid.lower(), m.guid.lower().strip('{}'), m.name.lower(), m.label.lower(), m.speaker.lower(),
                     m.full_name(self.suffix).lower()):
                return m
        if k.startswith('{') or len(k) == 36:
            try:
                b = _guid_bytes(k)
            except ValueError:
                b = None
            if b is not None and b[:15] == _guid_bytes(self.engine_clsid)[:15] and self.listed(b[15]):
                return self.modes[b[15] % 10]
        stock = {lbl.lower(): i for i, lbl in enumerate(n.split(',')[0] for n, _ in STOCK_MODES)}
        stock.update({spk.lower(): i for i, (_, spk) in enumerate(STOCK_MODES)})
        if k in stock:                       # stock label of a renamed slot
            return self.modes[stock[k]]
        raise KeyError('no TruVoice mode %r (modes: %s)' % (key, ', '.join(m.label for m in self.modes)))

    def mode_guids(self) -> list[str]:
        """GUIDs of every mode the engine lists (index i = mode index i; 20 with phone modes)."""
        return [mode_guid(self.engine_clsid, i) for i in range(self.mode_count)]

    def listed_modes(self) -> list[dict]:
        """The modes the engine lists, in order: ``{index, slot, name (szModeName), speaker, gender,
        guid, phone}``."""
        out = []
        for i in range(self.mode_count):
            m = self.modes[i % NUM_SLOTS]
            phone = i >= NUM_SLOTS
            out.append({'index': i, 'slot': m.index, 'speaker': m.speaker, 'gender': m.gender, 'phone': phone,
                        'name': m.name + ' (Phone Optimized)' if phone else m.full_name(self.suffix),
                        'guid': mode_guid(self.engine_clsid, i)})
        return out

    def changes(self) -> list[str]:
        """Human-readable list of what differs from the loaded file."""
        out = []
        o = self._orig
        for k in ('engine_clsid', 'engine_key', 'suffix', 'mode_count', 'female_from'):
            if getattr(self, k) != o[k]:
                out.append('%s: %r -> %r' % (k, o[k], getattr(self, k)))
        for m, (name, spk, params) in zip(self.modes, o['modes']):
            if m.name != name:
                out.append('slot %d name: %r -> %r' % (m.index, name, m.name))
            if m.speaker != spk:
                out.append('slot %d speaker: %r -> %r' % (m.index, spk, m.speaker))
            for k in PARAM_KEYS:
                if m.params[k] != params[k]:
                    out.append('slot %d %s: %d -> %d' % (m.index, k, params[k], m.params[k]))
            if m.whisper != o['whisper'][m.index]:
                out.append('slot %d whisper: %s -> %s' % (m.index, o['whisper'][m.index], m.whisper))
        return out

    @property
    def modified(self) -> bool:
        return bool(self.changes())

    def differs_from_stock(self) -> list[str]:
        """Parameters, names and identity that differ from the stock 6.0.0.10 engine."""
        out = []
        if self.engine_clsid != ENGINE_CLSID:
            out.append('engine CLSID %s' % self.engine_clsid)
        if self.engine_key != ENGINE_KEY:
            out.append('engine key %r' % self.engine_key)
        if self.suffix != STOCK_SUFFIX:
            out.append('suffix %r' % self.suffix)
        if self.mode_count == MAX_MODE_COUNT:
            out.append('phone modes enabled')
        elif self.mode_count != NUM_SLOTS:
            out.append('mode count %d' % self.mode_count)
        if self.female_from != 8:
            out.append('female from slot %d' % self.female_from)
        for m in self.modes:
            n, s = STOCK_MODES[m.index]
            if m.name != n or m.speaker != s:
                out.append('slot %d named %r / %r' % (m.index, m.name, m.speaker))
            st = stock_params(m.index)
            for k in PARAM_KEYS:
                if m.params[k] != st[k]:
                    out.append('slot %d %s=%d (stock %d)' % (m.index, k, m.params[k], st[k]))
            if m.whisper:
                out.append('slot %d whispers (frame builder patched)' % m.index)
        return out

    def describe(self) -> dict:
        """JSON-able summary."""
        return {'path': self.source_path, 'sha256': self.sha256, 'stock_build': self.stock,
                'engine_clsid': self.engine_clsid, 'engine_key': self.engine_key, 'suffix': self.suffix,
                'mode_count': self.mode_count, 'phone_modes': self.phone_modes, 'female_from': self.female_from,
                'sample_rate': SAMPLE_RATE, 'modes': [m.to_dict(self.suffix) for m in self.modes],
                'whisper_patch': any(m.whisper for m in self.modes),
                'listed_modes': self.listed_modes(),
                'params': [p.to_dict() for p in PARAMS], 'changes': self.changes()}

    # -- edits ----------------------------------------------------------------------------------
    def _ext(self, extreme: Optional[bool]) -> bool:
        return limits.resolve(extreme if extreme is not None else self.extreme)

    def set_param(self, mode: Union[int, str, TruVoiceMode], key: str, value: Union[int, float],
                  extreme: Optional[bool] = None) -> None:
        """Set one speaker parameter (rounded to int; raises ValueError outside the safe range, or outside
        the measured extreme range in extreme mode, see :meth:`ParamSpec.bounds`)."""
        spec = param_spec(key)
        m = self.mode(mode)
        v = int(round(float(value)))
        lo, hi = spec.bounds(self._ext(extreme))
        if not lo <= v <= hi:
            raise ValueError('%s = %s is outside %d..%d %s' % (key, value, lo, hi, spec.unit))
        m.params[key] = v

    def set_params(self, mode: Union[int, str, TruVoiceMode], values: dict, extreme: Optional[bool] = None) -> None:
        """Set several parameters at once (all are checked before any is changed)."""
        m = self.mode(mode)
        new = dict(m.params)
        ext = self._ext(extreme)
        for k, v in values.items():
            spec = param_spec(k)
            iv = int(round(float(v)))
            lo, hi = spec.bounds(ext)
            if not lo <= iv <= hi:
                raise ValueError('%s = %s is outside %d..%d %s' % (k, v, lo, hi, spec.unit))
            new[k] = iv
        m.params = new

    def reset_mode(self, mode: Union[int, str, TruVoiceMode], to: str = 'stock') -> None:
        """Put a slot's parameters (and names) back to the stock engine's (``to='stock'``) or the
        loaded file's (``to='loaded'``)."""
        m = self.mode(mode)
        if to == 'stock':
            m.params = stock_params(m.index)
            m.name, m.speaker = STOCK_MODES[m.index]
            m.whisper = False
        elif to == 'loaded':
            m.name, m.speaker, params = self._orig['modes'][m.index]
            m.params = dict(params)
            m.whisper = self._orig['whisper'][m.index]
        else:
            raise ValueError("to must be 'stock' or 'loaded'")

    def copy_mode(self, src: Union[int, str, TruVoiceMode], dst: Union[int, str, TruVoiceMode],
                  names: bool = False) -> TruVoiceMode:
        """Copy the speaker parameters of ``src`` into slot ``dst`` (and the names with ``names=True``).
        This is how a new voice is put into another slot while the source slot stays as it was.

        Into slots 1..9 the copy renders bit-identically to the source. Slot 0 is special
        (docs/formats/truvoice.md section 3): the engine ignores ``fric_scale`` and most of the
        ``fric_fmax`` ceiling there, and slot 0's ``aspiration`` is also applied to the first
        0.1-0.2 s of every utterance of *every* slot. A copy into slot 0 therefore sounds very
        slightly different (consonant noise, breath at the start), and changing slot 0's
        aspiration changes the onsets of the other nine voices too."""
        s, d = self.mode(src), self.mode(dst)
        d.params = dict(s.params)
        d.whisper = s.whisper
        if names:
            d.name, d.speaker = s.name, s.speaker
        return d

    def set_whisper(self, mode: Union[int, str, TruVoiceMode], on: bool = True) -> TruVoiceMode:
        """Make a mode whisper (or stop): its breath noise then follows its voicing track, so the vowels keep
        their level and formants; with the voicing level at 0 that is a whisper, with some voicing a breathy
        stage whisper. The mode's ``aspiration`` becomes the whisper level: how many level steps (about
        1 dB each) the noise lies above the voicing track, 1..70 (the stock voices keep 3 dB of headroom at
        ``voiceforge.tv.backend.WHISPER_ASPIRATION``). The aspiration offset of the /h/ and the other breath
        noise of the mode is then 0.

        Saving writes the mode's aspiration negated, which marks it for the patched frame builder (see
        :data:`WHISPER_BLOCK`); the code patch is written whenever a mode whispers, and the other modes
        sound exactly as before. A whispering slot 0 leaves the other slots bit-identical (measured: unlike a
        raised slot-0 aspiration, see :meth:`copy_mode`, it adds no breath to their silent leading frames)."""
        m = self.mode(mode)
        m.whisper = bool(on)
        return m

    def rename_mode(self, mode: Union[int, str, TruVoiceMode], name: Optional[str] = None,
                    speaker: Optional[str] = None) -> TruVoiceMode:
        """Rename a slot. ``name`` is the mode-name base (the engine appends :attr:`suffix`, e.g.
        'Captain Gruff, American English' -> '... (TruVoice)'); ``speaker`` is the SAPI speaker name.
        ASCII printable only (the engine builds the name with sprintf). The new strings are stored
        in an added section on save."""
        m = self.mode(mode)
        if name is not None:
            m.name = _check_text(name, MAX_MODE_NAME, 'mode name')
        if speaker is not None:
            m.speaker = _check_text(speaker, MAX_SPEAKER, 'speaker name')
        return m

    def set_suffix(self, suffix: str) -> None:
        """Text the engine appends to every mode name (stock ' (TruVoice)'; may be empty)."""
        self.suffix = _check_text(suffix, MAX_SUFFIX, 'suffix', allow_empty=True)

    def new_identity(self, clsid: Optional[str] = None, engine_key: Optional[str] = None) -> str:
        """Give this copy its own engine CLSID (fresh random one by default) and registry key name, so
        that all its mode GUIDs are new and it can be registered next to the stock TruVoice engine.
        Returns the CLSID."""
        if clsid is None:
            clsid = new_engine_clsid()
        b = _guid_bytes(clsid)
        if b[:15] == _guid_bytes(ENGINE_CLSID)[:15] and clsid.upper() != ENGINE_CLSID:
            raise ValueError('the CLSID must differ from the stock engine in its first 15 bytes')
        if b[15] < 20:
            raise ValueError('the last byte of the engine CLSID must be >= 0x14 (mode GUIDs use 0x00..0x13)')
        self.engine_clsid = _guid_str(b)
        if engine_key is None:
            engine_key = 'VFTruVoice' + self.engine_clsid[1:9]
        self.set_engine_key(engine_key)
        for m in self.modes:
            m.guid = mode_guid(self.engine_clsid, m.index)
        return self.engine_clsid

    def set_engine_key(self, key: str) -> None:
        """Registry value name the engine's DllRegisterServer uses (max 19 ASCII characters)."""
        key = _check_text(key, 19, 'engine key')
        if '\\' in key:
            raise ValueError('engine key may not contain a backslash')
        self.engine_key = key

    def restore_stock_identity(self) -> None:
        """Back to the stock engine CLSID and registry key (for an in-place replacement)."""
        self.engine_clsid = ENGINE_CLSID
        self.engine_key = ENGINE_KEY
        for m in self.modes:
            m.guid = mode_guid(ENGINE_CLSID, m.index)

    def set_phone_modes(self, enabled: bool) -> None:
        """List the ten built-in "Phone Optimized" twins (8000 Hz, same speakers, GUID index 10..19):
        mode count 20. Disabling sets the count back to at most 10."""
        self.mode_count = MAX_MODE_COUNT if enabled else min(self.mode_count, NUM_SLOTS)

    def set_mode_count(self, count: int) -> None:
        """How many modes the engine lists (and lets programs select): 1..10 = slots 0..count-1,
        11..20 = all ten slots plus the phone twins of slots 0..count-11. ``1`` makes a one-mode engine
        that lists only slot 0 (the other slots stay in the file, unused). Only the immediate of the
        enumeration loop changes; ``ITTSEnum::Select`` refuses a mode index >= count."""
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= MAX_MODE_COUNT:
            raise ValueError('mode count must be 1..%d' % MAX_MODE_COUNT)
        self.mode_count = count

    def set_female_from(self, slot: int) -> None:
        """Slots >= ``slot`` report gender female in their SAPI mode info (stock 8; 10 = all male,
        0 = all female). Only the label changes, not the sound."""
        if not 0 <= int(slot) <= 10:
            raise ValueError('female_from must be 0..10')
        self.female_from = int(slot)
        for m in self.modes:
            m.gender = 'female' if m.index >= self.female_from else 'male'

    # -- validation and writing -----------------------------------------------------------------
    def crash_findings(self, listed_only: bool = True) -> list[str]:
        """Values of the (listed) modes that are known to crash the original engine on some texts
        (crash tier of :mod:`voiceforge.limits`), as messages; ``[]`` when none. Extreme mode lets such
        a DLL be written for previews and WAV export; :mod:`voiceforge.install` refuses to install it
        unless confirmed twice."""
        out = []
        used = {r['index'] % NUM_SLOTS for r in self.listed_modes()} if listed_only else set(range(NUM_SLOTS))
        for m in self.modes:
            if m.index not in used:
                continue
            vals = dict(m.params)
            if m.index == 0:              # the engine skips the frication scale for slot 0 (SLOT0_IGNORED)
                vals.pop('fric_scale', None)
            for f in limits.crash_findings('truvoice', vals):
                out.append('slot %d: %s' % (m.index, f.message))
        return out

    def validate(self, extreme: Optional[bool] = None) -> list[str]:
        """Problems that would make :meth:`save` refuse (empty list = fine). In extreme mode the measured
        extreme ranges apply and crash-tier values are allowed (see :meth:`crash_findings`)."""
        ext = self._ext(extreme)
        probs = []
        for m in self.modes:
            for k in PARAM_KEYS:
                spec = _SPEC[k]
                v = m.params.get(k)
                lo, hi = spec.bounds(ext)
                if not isinstance(v, int) or not lo <= v <= hi:
                    probs.append('slot %d: %s = %r outside %d..%d' % (m.index, k, v, lo, hi))
            p = m.params
            if m.whisper and isinstance(p.get('aspiration'), int) and p['aspiration'] < 1:
                probs.append('slot %d: a whispering mode needs a whisper level (aspiration) of at least 1' % m.index)
            if not ext and all(isinstance(p.get(k), int) for k in ('f2_scale', 'f3_scale', 'fric_scale')):
                # combinations inside the normal ranges that crash the engine (rule truvoice.f3_gap: F3 far above
                # F2 overruns the frication amplitude table); slot 0 ignores the consonant-noise scale
                vals = {k: p[k] for k in ('f2_scale', 'f3_scale', 'fric_scale')}
                if m.index == 0:
                    vals['fric_scale'] = 0
                for f in limits.crash_findings('truvoice', vals):
                    if not limits.has(f.key):
                        probs.append('slot %d: %s; lower f3_scale or fric_scale, or raise f2_scale'
                                     % (m.index, f.message))
            try:
                _check_text(m.name, MAX_MODE_NAME, 'mode name')
                _check_text(m.speaker, MAX_SPEAKER, 'speaker name')
            except ValueError as e:
                probs.append('slot %d: %s' % (m.index, e))
        names = [m['name'].lower() for m in self.listed_modes()]
        if len(set(names)) != len(names):
            probs.append('two modes have the same name')
        if not 1 <= self.mode_count <= MAX_MODE_COUNT:
            probs.append('mode count %r outside 1..%d' % (self.mode_count, MAX_MODE_COUNT))
        if len(self.suffix) + max(len(m.name) for m in self.modes) > 126:
            probs.append('mode name plus suffix longer than 126 characters')
        return probs

    def to_bytes(self, extreme: Optional[bool] = None) -> bytes:
        """The patched image (identical to the loaded bytes when nothing changed); ``extreme`` as in
        :meth:`validate` (None = :attr:`extreme`, else the switch)."""
        probs = self.validate(extreme)
        if probs:
            raise ValidationError('TruVoice DLL not valid: ' + '; '.join(probs[:4]), probs)
        if not self.modified:
            return self._data
        from ..lh.pe import PEEditor, PEImage, IMAGE_SCN_CNT_INITIALIZED_DATA, pe_checksum
        buf = bytearray(self._data)

        def put(va: int, b: bytes) -> None:
            o = self._off(va)
            buf[o:o + len(b)] = b

        for m in self.modes:
            for p in PARAMS:
                va = ROW_TABLE + ROW_STRIDE * m.index + 4 * p.index if p.where == 'row' else p.va + 4 * m.index
                v = m.params[p.key]
                put(va, struct.pack('<i', -v if m.whisper and p.key == 'aspiration' else v))
        whisper = any(m.whisper for m in self.modes)
        put(WHISPER_BLOCK, _WHISPER_CODE if whisper else _WHISPER_STOCK)
        for va, old, new in WHISPER_READS:
            put(va, new if whisper else old)
        put(GUID_TEMPLATE, _guid_bytes(self.engine_clsid))
        put(MODE_COUNT_IMM, struct.pack('<I', self.mode_count))
        put(FEMALE_CMP_IMM, struct.pack('b', self.female_from - 1))
        put(ENGINE_KEY_SLOT, self.engine_key.encode('ascii').ljust(20, b'\0'))
        names_changed = (self.suffix != self._orig['suffix'] or
                         any(m.name != n or m.speaker != s for m, (n, s, _) in zip(self.modes, self._orig['modes'])))
        if not names_changed:
            pe = PEImage(bytes(buf))
            struct.pack_into('<I', buf, pe.checksum_offset, pe_checksum(bytes(buf), pe.checksum_offset))
            return bytes(buf)
        # names: a new read-only section with every string (old one dropped if this file has one)
        pe = PEImage(bytes(buf), self.source_path)
        ed = PEEditor(pe)
        had = ed.drop_trailing_section(_VF_SECTION)
        rva = ed.next_section_rva()
        blob = bytearray(_VF_MAGIC)
        refs: list[tuple[int, int]] = []

        def add(s: bytes) -> int:
            while len(blob) % 4:
                blob.append(0)
            va = IMAGE_BASE + rva + len(blob)
            blob.extend(s)
            return va

        for m, (sp, nm) in zip(self.modes, _NAME_REFS):
            refs.append((sp, add(m.speaker.encode('utf-16-le') + b'\0\0')))
            refs.append((nm, add(m.name.encode('ascii') + b'\0')))
        refs.append((SUFFIX_REF, add(self.suffix.encode('ascii') + b'\0')))
        for at, target in refs:
            ed.patch_va(at, struct.pack('<I', target))
        if had is not None:
            log.debug('replaced the earlier %s section', _VF_SECTION)
        ed.add_section(_VF_SECTION, bytes(blob), IMAGE_SCN_CNT_INITIALIZED_DATA | 0x40000000)
        # the patched immediates keep their base relocations (they are absolute addresses already)
        return ed.build()

    def save(self, path: PathLike, overwrite: bool = True, extreme: Optional[bool] = None) -> str:
        """Write the patched DLL to ``path`` (a new file; never the file it was loaded from, never a
        system folder) and return the absolute path. The written file is re-loaded and checked.
        ``extreme`` as in :meth:`validate`."""
        dst = os.path.abspath(os.fspath(path))
        if self.source_path and os.path.normcase(dst) == os.path.normcase(self.source_path):
            raise VoiceForgeError('refusing to overwrite the source DLL %s; save to another file' % dst)
        _refuse_system_path(dst)
        if os.path.exists(dst) and not overwrite:
            raise VoiceForgeError('%s exists' % dst)
        data = self.to_bytes(extreme)
        os.makedirs(os.path.dirname(dst) or '.', exist_ok=True)
        tmp = dst + '.tmp'
        with open(tmp, 'wb') as f:
            f.write(data)
        try:
            back = TruVoiceDLL(data, dst)
            for a, b in zip(back.modes, self.modes):
                if (a.params, a.name, a.speaker, a.whisper) != (b.params, b.name, b.speaker, b.whisper):
                    raise VoiceForgeError('verification of the written DLL failed for slot %d' % a.index)
            if (back.engine_clsid != self.engine_clsid or back.mode_count != self.mode_count
                    or back.female_from != self.female_from):
                raise VoiceForgeError('verification of the written DLL identity failed')
            os.replace(tmp, dst)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        log.info('wrote %s (%d changes)', dst, len(self.changes()))
        return dst

    def copy(self) -> 'TruVoiceDLL':
        """An independent copy with the current edits (its 'loaded' state is the original file)."""
        return copy.deepcopy(self)


def _check_text(s: Any, limit: int, what: str, allow_empty: bool = False) -> str:
    if not isinstance(s, str):
        raise ValueError('%s must be a string' % what)
    if not s and not allow_empty:
        raise ValueError('%s may not be empty' % what)
    if len(s) > limit:
        raise ValueError('%s longer than %d characters' % (what, limit))
    if any(not (32 <= ord(c) < 127) for c in s) or '%' in s:
        raise ValueError('%s must be printable ASCII without %%: %r' % (what, s))
    return s


def _refuse_system_path(path: str) -> None:
    """Library code never writes into Windows or Program Files folders (install scripts do that)."""
    if os.name != 'nt':
        return
    p = os.path.normcase(os.path.abspath(path))
    roots = [os.environ.get(k) for k in ('SystemRoot', 'windir', 'ProgramFiles', 'ProgramFiles(x86)', 'ProgramW6432')]
    for r in roots:
        if r and (p + os.sep).startswith(os.path.normcase(os.path.abspath(r)) + os.sep):
            raise VoiceForgeError('refusing to write into the system folder %s (use an install script)' % r)


def iter_param_specs(group: Optional[str] = None) -> Iterable[ParamSpec]:
    """The parameter specs, optionally of one group ('pitch & speed', 'vocal tract', 'voice source', 'output')."""
    return (p for p in PARAMS if group is None or p.group == group)
