"""Voice metadata of the Microsoft SAPI 4 engine: ``VcHeader``, ``.cfg`` variants (``CFGn``), ``Cdb``,
TTSMODEINFO and the engine's mode enumeration.

Spec: ``docs/formats/ms-header.md``. Engine: msttssyn.dll 4.0.4.2512 (image base 0x63670000):
ReadVcHeader 0x6367d9f4, BuildModeInfo 0x6367db68, MergeCfg 0x6367dc4d, ReadCfg 0x6367de79,
directory scan 0x6367e0ee, ITTSEnumW::Next 0x6367ecaa.

* ``VcHeader`` (2296 bytes) is a re-arranged TTSMODEINFOW: format GUID, manufacturer, mode name,
  mode GUID, language, speaker, style, gender, age, base rate (wpm), base pitch (Hz), feature bits,
  WAVEFORMATEX, and for FMT_V2 the number of embedded CFG streams and a preference rank. Parsed into
  a dict whose keys are the field names of :data:`VCHEADER_LAYOUT`.
* ``CFGn`` (0xB18 bytes + effect chain) is a variant: the VcHeader layout used as overrides
  (empty string / 0xFFFF / 0xFFFFFFFF = inherit from the header of the file that contains it), plus
  ``version`` (must be 1), ``new_mode_guid`` (NULL = hidden, tag-only) and ``chr_tag``. ``mode_guid``
  of a CFG is the base voice it binds to.
* Effects (``type = stage_flags << 24 | kind``): ``whisper`` (1), ``fir`` (2, coefs),
  ``iir`` (3, all-pole coefs), ``reverb`` (4, preset 1..7), ``monotone`` (5), ``taps`` (6, a filter
  inside each reverb comb; must follow a reverb). Kinds 2 and 3 share one slot (the last wins).
* ``Cdb`` is a Latin-1 tone codebook that this engine build never reads.

:func:`simulate_enumeration` re-implements the directory scan: on the installed folder all 17
TTSMODEINFOW records it predicts are byte-identical to the real engine's (tests/test_ms_header.py
replays the recorded ``ITTSEnumW::Next`` output).
"""
from __future__ import annotations

import logging
import os
import re
import struct
import uuid
from typing import Dict, Iterable, List, Optional, Sequence, Tuple, Union

from ..errors import FormatError

log = logging.getLogger('voiceforge.ms.header')

__all__ = [
    'FMT_V1', 'FMT_V1B', 'FMT_V2', 'VALID_FORMATS', 'CFG_FORMAT', 'ENGINE_CLSID', 'NULL_GUID',
    'VCHEADER_SIZE', 'CFG_FIXED_SIZE', 'TTSMODEINFO_SIZE', 'VCHEADER_LAYOUT', 'CFG_LAYOUT',
    'EFFECT_KINDS', 'REVERB_PRESETS', 'STOCK_MODES', 'ANSI_CODEPAGE',
    'parse_vcheader', 'build_vcheader', 'default_vcheader', 'engine_view_vcheader', 'validate_vcheader',
    'parse_cfg', 'build_cfg', 'make_cfg', 'validate_cfg', 'effect', 'decode_effect', 'encode_effect',
    'parse_cdb', 'build_cdb', 'parse_modeinfo', 'build_modeinfo', 'merge_cfg', 'simulate_enumeration',
    'gender_name', 'gender_code', 'new_guid', 'ansi_problem', 'describe_effect',
]

# --------------------------------------------------------------------------------------------
# constants
# --------------------------------------------------------------------------------------------
FMT_V1 = 'c77c50a3-2867-11d0-847b-444553540000'     # 1996 (Sam): trailer words 0x8F4/0x8F6 forced 0
FMT_V1B = '11825730-70c8-11d1-b1cb-0000f803e456'    # 1997: selects the v2 TreeImage loader 0x636727fd
FMT_V2 = '42ff5880-91e0-11d1-b1cd-0000f803e456'     # 1998 (Mary, Mike, .cfg): num_cfg + preference read
VALID_FORMATS = (FMT_V1B, FMT_V1, FMT_V2)            # memcmp chain at 0x6367daa9
CFG_FORMAT = '5b435000-9752-11d1-b1ce-0000f803e456'  # GUID@0 of every stock CFGn record
ENGINE_CLSID = 'e0725551-286f-11d0-8e73-00a0c9083363'
PRODUCT_NAME = 'Microsoft Speech Synthesis Engine'   # hard-coded szProductName (0x6371ef44)
NULL_GUID = '00000000-0000-0000-0000-000000000000'
FEATURES_ALWAYS = 0x1A0FF        # OR-ed into dwFeatures by BuildModeInfo
INTERFACES = 0x3F                # dwInterfaces written by BuildModeInfo
TTSFEATURE_PREFERRED = 0x4000
TTSFEATURE_PCOPTIMIZED = 0x100
TTSFEATURE_PHONEOPTIMIZED = 0x200
FEATURE_NO_INVENTORY_LOAD = 0x8000   # BackEnd refuses to load an uncached Inventory (0x6367aa4c)
VCHEADER_SIZE = 0x8F8            # 2296
VCHEADER_READ = 0x8F4            # bytes ReadVcHeader reads before the FMT_V2 trailer
CFG_FIXED_SIZE = 0xB18           # 2840
TTSMODEINFO_SIZE = 0xAF0         # 2800
WSTR_CHARS = 262                 # WCHAR[262] name fields (261 characters + NUL)
ANSI_CODEPAGE = 'cp1252'         # the engine (and MS Agent's ANSI paths) are ANSI internally

TTSFEATURES = {0: 'ANYWORD', 1: 'VOLUME', 2: 'SPEED', 3: 'PITCH', 4: 'TAGGED', 5: 'IPAUNICODE', 6: 'VISUAL',
               7: 'WORDPOSITION', 8: 'PCOPTIMIZED', 9: 'PHONEOPTIMIZED', 10: 'FIXEDAUDIO', 11: 'SINGLEINSTANCE',
               12: 'THREADSAFE', 13: 'IPATEXTDATA', 14: 'PREFERRED', 15: 'TRANSPLANTED', 16: 'SAPI4'}

# (name, offset, kind, wchar count); kinds guid | wstr | u16 | u32
VCHEADER_LAYOUT = [
    ('format_guid', 0x000, 'guid', 0),
    ('mfg_name', 0x010, 'wstr', 262),
    ('mode_name', 0x21C, 'wstr', 262),
    ('mode_guid', 0x428, 'guid', 0),
    ('language_id', 0x438, 'u16', 0),
    ('dialect', 0x43A, 'wstr', 64),
    ('speaker', 0x4BA, 'wstr', 262),
    ('style', 0x6C6, 'wstr', 262),
    ('gender', 0x8D2, 'u16', 0),             # 0 neutral, 1 female, 2 male
    ('age', 0x8D4, 'u16', 0),                # TTSAGE_* (30 = adult)
    ('base_speed_wpm', 0x8D6, 'u16', 0),     # SpeedSet accepts 30..3*base (0x63687d4b)
    ('base_pitch_hz', 0x8D8, 'u16', 0),      # PitchSet accepts base/2..2*base (0x636836b8)
    ('pad_8da', 0x8DA, 'u16', 0),
    ('features', 0x8DC, 'u32', 0),           # TTSFEATURE bits (0x100 PCOPTIMIZED); | 0x1A0FF when listed
    ('wfx_format_tag', 0x8E0, 'u16', 0),     # WAVEFORMATEX of the voice
    ('wfx_channels', 0x8E2, 'u16', 0),
    ('wfx_samples_per_sec', 0x8E4, 'u32', 0),
    ('wfx_avg_bytes_per_sec', 0x8E8, 'u32', 0),
    ('wfx_block_align', 0x8EC, 'u16', 0),
    ('wfx_bits_per_sample', 0x8EE, 'u16', 0),
    ('wfx_cb_size', 0x8F0, 'u16', 0),
    ('pad_8f2', 0x8F2, 'u16', 0),
    ('num_cfg', 0x8F4, 'u16', 0),            # FMT_V2: CFG1..n streams inside this file
    ('preference', 0x8F6, 'u16', 0),         # FMT_V2: preference rank (signed compare)
]
CFG_LAYOUT = VCHEADER_LAYOUT + [
    ('version', 0x8F8, 'u32', 0),            # must be 1 (0x6367df76)
    ('new_mode_guid', 0x8FC, 'guid', 0),     # NULL = bound but not listed (tag-only)
    ('chr_tag', 0x90C, 'wstr', 262),         # e.g. \Chr="Whisper"\
]
_STR_FIELDS = [n for n, _, k, _ in VCHEADER_LAYOUT if k == 'wstr']
_CFG_INHERIT_U16 = ('gender', 'age', 'base_speed_wpm', 'base_pitch_hz')

EFFECT_KINDS = {1: 'whisper', 2: 'fir', 3: 'iir', 4: 'reverb', 5: 'monotone', 6: 'taps'}
_KIND_CODES = {v: k for k, v in EFFECT_KINDS.items()}
_KIND_ALIASES = {'allpole': 'iir', 'reverb_fir': 'taps'}
_DEFAULT_STAGE = {1: 0x10, 2: 0x10, 3: 0x10, 4: 0x10, 5: 0x40, 6: 0x10}
REVERB_PRESETS = {1: 'robot comb 10 ms (in +7 dB / dry +9 dB)', 2: 'comb 10.6 ms (0 / 0 dB)',
                  3: 'hall (4 combs 11-31 ms)', 4: 'large room (4 combs 22-81 ms)',
                  5: 'stadium (4 combs 44-162 ms)', 6: 'space echo (400.6 ms)',
                  7: 'robot comb 10 ms with jitter (in +6.5 / dry +9 dB)'}

# stock mode GUID -> mode name (3 voices + 15 variants; ms-header 3.5)
STOCK_MODES = {
    'c5c35d60-da44-11d1-b1f1-0000f803e456': 'Sam',
    'c77c5170-2867-11d0-847b-444553540000': 'Mary',
    'c77c5160-2867-11d0-847b-444553540000': 'Mike',
    '8e127230-726e-11d1-b1cb-0000f803e456': 'Female Whisper',
    'd97e9f61-0fb9-11d2-b201-0000f803e456': 'Mary in Space',
    'd97e9f62-0fb9-11d2-b201-0000f803e456': 'Mary in Hall',
    'd97e9f60-0fb9-11d2-b201-0000f803e456': 'Mary in Stadium',
    'd97e9f68-0fb9-11d2-b201-0000f803e456': 'RoboSoft Six',
    'd97e9f67-0fb9-11d2-b201-0000f803e456': 'RoboSoft Five',
    'd97e9f66-0fb9-11d2-b201-0000f803e456': 'RoboSoft Four',
    '8e127232-726e-11d1-b1cb-0000f803e456': 'Male Whisper',
    'b674ffb0-a161-11d1-9019-006097b010e2': 'RoboSoft One',
    'b674ffb0-a161-11d1-9019-006097b010e3': 'RoboSoft Two',
    'b674ffb0-a161-11d1-9019-006097b010e6': 'RoboSoft Three',
    'b674ffb0-a161-11d1-9019-006097b010e5': 'Mike in Hall',
    'b674ffb0-a161-11d1-9019-006097b010e4': 'Mike in Stadium',
    'b674ffb0-a161-11d1-9019-006097b010e7': 'Mike in Space',
}

_GENDERS = {0: 'neutral', 1: 'female', 2: 'male'}


def gender_name(code: int) -> Union[str, int]:
    """0/1/2 -> 'neutral'/'female'/'male' (other values are returned unchanged)."""
    return _GENDERS.get(code, code)


def gender_code(g: Union[str, int]) -> int:
    """'male'/'female'/'neutral' (or an int) -> WORD value."""
    if isinstance(g, str):
        rev = {v: k for k, v in _GENDERS.items()}
        if g.lower() not in rev:
            raise ValueError('gender must be male, female or neutral, not %r' % g)
        return rev[g.lower()]
    return int(g)


def new_guid() -> str:
    """A fresh random (uuid4) GUID string."""
    return str(uuid.uuid4())


def _norm_guid(s: str) -> str:
    try:
        return str(uuid.UUID(str(s).strip()))
    except ValueError:
        raise FormatError('bad GUID %r' % s) from None


def g2s(b: bytes) -> str:
    return str(uuid.UUID(bytes_le=bytes(b)))


def s2g(s: str) -> bytes:
    return uuid.UUID(_norm_guid(s)).bytes_le


def ansi_problem(text: str, codepage: str = ANSI_CODEPAGE) -> Optional[str]:
    """None if ``text`` round-trips through the ANSI code page, else the offending characters."""
    bad = sorted({c for c in text if c.encode(codepage, 'replace') == b'?' and c != '?'})
    return ''.join(bad) if bad else None


# --------------------------------------------------------------------------------------------
# fixed structs
# --------------------------------------------------------------------------------------------
def _ws_decode(raw: bytes) -> Tuple[str, bool]:
    """(text up to the NUL, True if everything after the NUL is zero)."""
    s = raw.decode('utf-16le', 'surrogatepass')
    i = s.find('\0')
    if i < 0:
        return s, False
    return s[:i], not any(raw[2 * (i + 1):])


def _ws_encode(text: str, nchars: int, field: str) -> bytes:
    b = text.encode('utf-16le', 'surrogatepass')
    if len(b) > 2 * (nchars - 1):
        raise FormatError('%s is too long for WCHAR[%d] (%d characters max): %r' % (field, nchars, nchars - 1, text))
    return b + b'\0' * (2 * nchars - len(b))


def _parse_struct(b: bytes, layout) -> dict:
    d: dict = {}
    for name, off, kind, n in layout:
        if kind == 'guid':
            d[name] = g2s(b[off:off + 16])
        elif kind == 'wstr':
            raw = b[off:off + 2 * n]
            text, clean = _ws_decode(raw)
            d[name] = text
            if not clean:
                d[name + '__raw'] = raw.hex()
        elif kind == 'u16':
            d[name] = struct.unpack_from('<H', b, off)[0]
        else:
            d[name] = struct.unpack_from('<I', b, off)[0]
    return d


# integer fields: kind -> (lowest, highest) value accepted; 'preference' is compared as a signed
# WORD by the engine, so -32768..-1 are accepted for it (stored as 0x8000..0xFFFF)
_INT_RANGE = {'u16': (0, 0xFFFF), 'u32': (0, 0xFFFFFFFF)}
_SIGNED_U16 = ('preference',)


def _int_value(name: str, v) -> Optional[int]:
    """``v`` as an exact integer, or None when it is not one (bools count as 0/1; strings with
    decimal digits as their value; a float only when integral)."""
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, float):
        return int(v) if v == v and v not in (float('inf'), float('-inf')) and v == int(v) else None
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):
        return None


def _int_bounds(name: str, kind: str) -> Tuple[int, int]:
    lo, hi = _INT_RANGE[kind]
    if name in _SIGNED_U16:
        lo = -0x8000
    return lo, hi


def _check_int_field(name: str, kind: str, v) -> Optional[str]:
    """None if ``v`` fits the field, else the reason (used by the writer and the validators)."""
    iv = _int_value(name, v)
    if iv is None:
        return '%s must be an integer, not %r' % (name, v)
    lo, hi = _int_bounds(name, kind)
    if not lo <= iv <= hi:
        return '%s = %d is outside %d..%d (a %s field)' % (name, iv, lo, hi, 'WORD' if kind == 'u16' else 'DWORD')
    return None


def _build_struct(d: dict, layout, size: int) -> bytes:
    out = bytearray(size)
    for name, off, kind, n in layout:
        v = d.get(name)
        if kind == 'guid':
            out[off:off + 16] = s2g(v if v else NULL_GUID)
        elif kind == 'wstr':
            raw = d.get(name + '__raw')
            # keep bytes after the NUL only while the visible text is unchanged
            if raw and _ws_decode(bytes.fromhex(raw))[0] == (v or ''):
                out[off:off + 2 * n] = bytes.fromhex(raw)
            else:
                out[off:off + 2 * n] = _ws_encode(v or '', n, name)
        elif v is None:
            struct.pack_into('<H' if kind == 'u16' else '<I', out, off, 0xFFFF if kind == 'u16' else 0xFFFFFFFF)
        else:
            bad = _check_int_field(name, kind, v)
            if bad:
                raise FormatError(bad)                 # never silently wrap (65536 Hz -> 0 Hz)
            iv = _int_value(name, v)
            if kind == 'u16':
                struct.pack_into('<H', out, off, iv & 0xFFFF)
            else:
                struct.pack_into('<I', out, off, iv)
    return bytes(out)


def _validate_ints(d: dict, layout, where: str) -> List[str]:
    """Range errors of the integer fields present in ``d``."""
    E = []
    for name, _off, kind, _n in layout:
        if kind in _INT_RANGE and d.get(name) is not None:
            bad = _check_int_field(name, kind, d[name])
            if bad:
                E.append('error: %s %s' % (where, bad))
    return E


def parse_vcheader(b: bytes) -> dict:
    """Parse a VcHeader stream (lossless: bytes after a string's NUL are kept as '<field>__raw').

    Streams of 0x8F4..0x8F8 bytes (accepted by the engine) are zero-extended."""
    if not VCHEADER_READ <= len(b) <= VCHEADER_SIZE:
        raise FormatError('VcHeader must be %d bytes (got %d)' % (VCHEADER_SIZE, len(b)))
    d = _parse_struct(bytes(b) + bytes(VCHEADER_SIZE - len(b)), VCHEADER_LAYOUT)
    if len(b) != VCHEADER_SIZE:
        d['stream_size'] = len(b)
    return d


def build_vcheader(d: dict) -> bytes:
    out = _build_struct(d, VCHEADER_LAYOUT, VCHEADER_SIZE)
    return out[:d.get('stream_size', VCHEADER_SIZE)]


def default_vcheader(**kw) -> dict:
    """A clean FMT_V2 header (Mike-like values, fresh GUID); override any field by keyword."""
    d = dict(format_guid=FMT_V2, mfg_name='Microsoft', mode_name='Custom', mode_guid=new_guid(),
             language_id=0x0409, dialect='US English', speaker='Custom Voice',
             style='Clear low-accented North American English native', gender=2, age=30,
             base_speed_wpm=170, base_pitch_hz=113, pad_8da=0, features=TTSFEATURE_PCOPTIMIZED,
             wfx_format_tag=1, wfx_channels=1, wfx_samples_per_sec=22050, wfx_avg_bytes_per_sec=44100,
             wfx_block_align=2, wfx_bits_per_sample=16, wfx_cb_size=0, pad_8f2=0, num_cfg=0, preference=0)
    d.update(kw)
    return d


def engine_view_vcheader(b: bytes) -> Optional[bytes]:
    """What ReadVcHeader (0x6367d9f4) keeps: 0x8F4 bytes, plus the two trailer WORDs for FMT_V2
    only (forced to 0 otherwise). None if the engine rejects the header."""
    if len(b) < VCHEADER_READ:
        return None
    fmt = g2s(b[0:16])
    if fmt not in VALID_FORMATS:
        return None
    h = bytearray(b[:VCHEADER_READ]) + bytearray(4)
    if fmt == FMT_V2:
        tail = b[VCHEADER_READ:VCHEADER_SIZE]
        h[VCHEADER_READ:VCHEADER_READ + len(tail)] = tail
    return bytes(h)


def _validate_strings(d: dict, where: str, fields: Sequence[str], errors_for: Sequence[str]) -> List[str]:
    E = []
    for f in fields:
        v = d.get(f) or ''
        n = 64 if f == 'dialect' else WSTR_CHARS
        if len(v.encode('utf-16le', 'surrogatepass')) > 2 * (n - 1):
            E.append('error: %s %s is longer than %d characters' % (where, f, n - 1))
        bad = ansi_problem(v)
        if bad:
            level = 'error' if f in errors_for else 'warning'
            E.append('%s: %s %s %r has characters outside the ANSI code page (%s): %r'
                     % (level, where, f, v, ANSI_CODEPAGE, bad))
    return E


def validate_vcheader(d: dict, where: str = 'VcHeader') -> List[str]:
    """Constraints on a voice header ('error:' / 'warning:' messages)."""
    E: List[str] = []
    fmt = (d.get('format_guid') or '').lower()
    if fmt not in VALID_FORMATS:
        E.append('error: %s format GUID %s is not one of the three the engine accepts: the file is ignored'
                 % (where, fmt))
    elif fmt == FMT_V1B:
        E.append('error: %s uses FMT_V1B, which selects the undecoded v2 TreeImage loader' % where)
    guid = (d.get('mode_guid') or NULL_GUID).lower()
    if guid == NULL_GUID:
        E.append('error: %s mode GUID is NULL: the mode is never listed or selectable' % where)
    if not (d.get('mode_name') or '').strip():
        E.append('error: %s mode name is empty' % where)
    E += _validate_strings(d, where, _STR_FIELDS, ('mode_name', 'speaker'))
    E += _validate_ints(d, VCHEADER_LAYOUT, where)
    n = {name: _int_value(name, d.get(name)) for name, _o, kind, _n in VCHEADER_LAYOUT if kind in _INT_RANGE}
    if n['gender'] not in (0, 1, 2):
        E.append('warning: %s gender %r is not 0/1/2' % (where, d.get('gender')))
    if not d.get('base_pitch_hz'):
        E.append('error: %s base_pitch_hz must be > 0' % where)
    elif n['base_pitch_hz'] == 0xFFFF:
        E.append('error: %s base_pitch_hz 0xFFFF is the CFG "inherit" marker, not a pitch' % where)
    if not d.get('base_speed_wpm'):
        E.append('error: %s base_speed_wpm must be > 0 (the rate scale is base/current)' % where)
    elif n['base_speed_wpm'] == 0xFFFF:
        E.append('error: %s base_speed_wpm 0xFFFF is the CFG "inherit" marker, not a rate' % where)
    feats = n['features'] or 0
    if feats & FEATURE_NO_INVENTORY_LOAD:
        E.append('error: %s features bit 0x8000 is set: the BackEnd refuses to load the Inventory' % where)
    if feats & TTSFEATURE_PREFERRED:
        E.append('warning: %s features has PREFERRED (0x4000) set; the engine computes it' % where)
    tag, ch, bits = n['wfx_format_tag'], n['wfx_channels'], n['wfx_bits_per_sample']
    rate, align, avg = n['wfx_samples_per_sec'], n['wfx_block_align'], n['wfx_avg_bytes_per_sec']
    if tag != 1 or ch != 1 or bits not in (8, 16):
        E.append('error: %s wave format must be PCM mono 8/16-bit (got tag %r, %r ch, %r bits)'
                 % (where, d.get('wfx_format_tag'), d.get('wfx_channels'), d.get('wfx_bits_per_sample')))
    elif align != ch * bits // 8 or avg != (rate or 0) * (align or 0):
        E.append('error: %s WAVEFORMATEX block align / byte rate are inconsistent' % where)
    if fmt != FMT_V2 and n['num_cfg']:
        E.append('warning: %s num_cfg = %d is ignored unless the format is FMT_V2' % (where, n['num_cfg']))
    return E


# --------------------------------------------------------------------------------------------
# effects
# --------------------------------------------------------------------------------------------
def _f32_list(blob: bytes) -> List[float]:
    return list(struct.unpack('<%df' % (len(blob) // 4), blob))


def _kind_code(kind: str) -> int:
    k = _KIND_ALIASES.get(kind, kind)
    if k not in _KIND_CODES:
        raise FormatError('unknown effect kind %r (choose %s)' % (kind, ', '.join(_KIND_CODES)))
    return _KIND_CODES[k]


def effect(kind: str, **params) -> dict:
    """A canonical effect dict: ``effect('reverb', preset=3)``, ``effect('fir', coefs=[...])``,
    ``effect('whisper')``, ``effect('monotone')``; ``stage=0x90`` overrides the stage flags.
    Coefficients are rounded to float32 (the stored precision)."""
    code = _kind_code(kind)
    e: dict = {'kind': EFFECT_KINDS[code], 'stage': params.pop('stage', _DEFAULT_STAGE[code])}
    if code == 4:
        e['preset'] = int(params.pop('preset'))
    elif code in (2, 3, 6):
        e['coefs'] = [struct.unpack('<f', struct.pack('<f', float(c)))[0] for c in params.pop('coefs')]   # as stored
    if params:
        raise FormatError('unexpected parameters for effect %s: %s' % (kind, sorted(params)))
    return e


def decode_effect(etype: int, data: bytes) -> dict:
    """One effect record -> dict {kind, stage, [preset | coefs]} (or 'code' + 'data_hex' when the
    data is not in the canonical form of its kind)."""
    low, stage = etype & 0xFFFFFF, etype >> 24
    e: dict = {'kind': EFFECT_KINDS.get(low, 'unknown'), 'stage': stage}
    if low not in EFFECT_KINDS:
        e['code'] = low
        e['data_hex'] = data.hex()
        return e
    if low in (1, 5) and not data:
        return e
    if low == 4 and len(data) == 4:
        e['preset'] = struct.unpack('<I', data)[0]
        return e
    if low in (2, 3, 6) and len(data) >= 4:
        n = struct.unpack_from('<I', data, 0)[0]
        if len(data) == 4 + 4 * n:
            e['coefs'] = _f32_list(data[4:])
            return e
    e['data_hex'] = data.hex()
    return e


def _effect_type(e: dict) -> int:
    stage = e.get('stage')
    if e.get('kind') == 'unknown':
        low = int(e['code'])
    else:
        low = _kind_code(e['kind'])
    if stage is None:
        stage = _DEFAULT_STAGE.get(low, 0)
    stage = int(stage, 0) if isinstance(stage, str) else int(stage)
    return ((stage & 0xFF) << 24) | (low & 0xFFFFFF)


def encode_effect(e: dict) -> bytes:
    """Effect dict -> ``DWORD type; DWORD size; BYTE data[size]``."""
    etype = _effect_type(e)
    low = etype & 0xFFFFFF
    if e.get('data_hex') is not None:
        data = bytes.fromhex(e['data_hex'])
    elif low in (1, 5):
        data = b''
    elif low == 4:
        data = struct.pack('<I', int(e['preset']) & 0xFFFFFFFF)
    elif low in (2, 3, 6):
        c = list(e['coefs'])
        data = struct.pack('<I%df' % len(c), len(c), *c)
    else:
        raise FormatError('effect of unknown kind %d needs data_hex' % low)
    return struct.pack('<II', etype, len(data)) + data


def describe_effect(e: dict) -> str:
    """Short readable form, e.g. 'reverb 3 (hall ...)' or 'fir [0.25, -0.5, 0.25]'."""
    k = e.get('kind')
    if k == 'reverb' and 'preset' in e:
        return 'reverb %d (%s)' % (e['preset'], REVERB_PRESETS.get(e['preset'], 'INVALID preset'))
    if 'coefs' in e:
        return '%s %s' % (k, [round(c, 4) for c in e['coefs']])
    return str(k)


# --------------------------------------------------------------------------------------------
# CFGn
# --------------------------------------------------------------------------------------------
def parse_cfg(b: bytes) -> dict:
    """Parse one CFGn stream (fixed 0xB18 part + effect chain); lossless."""
    if len(b) < CFG_FIXED_SIZE:
        raise FormatError('CFG stream too short (%d < %d bytes)' % (len(b), CFG_FIXED_SIZE))
    d = _parse_struct(b, CFG_LAYOUT)
    pos = CFG_FIXED_SIZE
    if len(b) >= pos + 4:
        n = struct.unpack_from('<I', b, pos)[0]
        pos += 4
        effects = []
        for _ in range(n):
            if pos + 8 > len(b):
                raise FormatError('CFG effect chain truncated')
            etype, size = struct.unpack_from('<II', b, pos)
            pos += 8
            if pos + size > len(b):
                raise FormatError('CFG effect data truncated')
            effects.append(decode_effect(etype, b[pos:pos + size]))
            pos += size
        d['effects'] = effects
    else:
        d['effects'] = None              # no effect-count DWORD at all
    if pos < len(b):
        d['trailing_hex'] = b[pos:].hex()
    return d


def build_cfg(d: dict) -> bytes:
    out = bytearray(_build_struct(d, CFG_LAYOUT, CFG_FIXED_SIZE))
    if d.get('effects') is not None:
        out += struct.pack('<I', len(d['effects']))
        for e in d['effects']:
            out += encode_effect(e)
    if d.get('trailing_hex'):
        out += bytes.fromhex(d['trailing_hex'])
    return bytes(out)


def normalize_chr_tag(tag: Optional[str]) -> str:
    """'Whisper' / '"Whisper"' / 'Chr=Whisper' -> '\\Chr="Whisper"\\'; a full tag (starting with a
    backslash) and '' are returned unchanged."""
    t = (tag or '').strip()
    if not t or t.startswith('\\'):
        return t
    if t.lower().startswith('chr='):
        t = t[4:]
    return '\\Chr="%s"\\' % t.strip().strip('"')


def make_cfg(base_mode_guid: str, new_mode_guid: Optional[str], name: str, effects: Iterable[dict] = (),
             chr_tag: str = '', **overrides) -> dict:
    """A variant record. Unset fields use the engine's inherit sentinels (empty string, 0xFFFF,
    0xFFFFFFFF); ``overrides`` sets any CFG field (e.g. base_pitch_hz=100, base_speed_wpm=130).
    ``new_mode_guid`` None = hidden (tag-only) variant. ``chr_tag`` is the whole tag the engine
    compares with the text's tag (``\\Chr="Whisper"\\``); a bare word ('Whisper') is wrapped into
    that form, because the engine ignores a bare word (verified with the real engine)."""
    chr_tag = normalize_chr_tag(chr_tag)
    d: dict = {k: '' for k in _STR_FIELDS}
    d.update(format_guid=CFG_FORMAT, mode_guid=_norm_guid(base_mode_guid), mode_name=name, language_id=0xFFFF,
             gender=0xFFFF, age=0xFFFF, base_speed_wpm=0xFFFF, base_pitch_hz=0xFFFF, pad_8da=0,
             features=0xFFFFFFFF, wfx_format_tag=0, wfx_channels=0, wfx_samples_per_sec=0,
             wfx_avg_bytes_per_sec=0, wfx_block_align=0, wfx_bits_per_sample=0, wfx_cb_size=0, pad_8f2=0,
             num_cfg=0, preference=0, version=1,
             new_mode_guid=_norm_guid(new_mode_guid) if new_mode_guid else NULL_GUID,
             chr_tag=chr_tag, effects=[dict(e) for e in effects])
    for k, v in overrides.items():
        if k not in d:
            raise FormatError('unknown CFG field %r' % k)
        d[k] = v
    return d


def _reverb_preset(e: dict) -> Optional[int]:
    if 'preset' in e:
        return int(e['preset'])
    if e.get('data_hex'):
        raw = bytes.fromhex(e['data_hex'])
        return struct.unpack('<I', raw[:4])[0] if len(raw) >= 4 else None
    return None


def validate_cfg(d: dict, base_guid: Optional[str] = None, where: Optional[str] = None) -> List[str]:
    """ReadCfg (0x6367de79) acceptance rules and runtime pitfalls of one variant."""
    w = where or 'variant %r' % d.get('mode_name')
    E: List[str] = []
    if d.get('version') != 1:
        E.append('error: %s: version %r != 1, the engine skips it' % (w, d.get('version')))
    if base_guid is not None and (d.get('mode_guid') or '').lower() != _norm_guid(base_guid):
        E.append('error: %s: base GUID %s does not match the voice %s (the CFG is skipped)'
                 % (w, d.get('mode_guid'), _norm_guid(base_guid)))
    new = (d.get('new_mode_guid') or NULL_GUID).lower()
    if new != NULL_GUID and new == (d.get('mode_guid') or '').lower():
        E.append('error: %s: new mode GUID equals its base GUID' % w)
    if new == NULL_GUID and not (d.get('chr_tag') or ''):
        E.append('warning: %s: hidden (NULL GUID) and no \\Chr tag: it can never be used' % w)
    E += _validate_strings(d, w, _STR_FIELDS + ['chr_tag'], ('mode_name',))
    E += _validate_ints(d, CFG_LAYOUT, w + ':')
    for f in ('base_pitch_hz', 'base_speed_wpm'):
        if d.get(f) is not None and _int_value(f, d[f]) == 0:
            E.append('error: %s: %s 0 overrides the voice with 0 (use 0xFFFF = inherit)' % (w, f))
    seen_reverb = False
    effects = d.get('effects') or []
    for e in effects:
        try:
            t = _effect_type(e)
        except (FormatError, KeyError, ValueError) as ex:
            E.append('error: %s: bad effect %r: %s' % (w, e, ex))
            continue
        low, stage = t & 0xFFFFFF, t >> 24
        if not stage & 0x80:
            ok = not (stage & 0x40 and low != 5) and not stage & 0x20 and \
                not (stage & 0x10 and low not in (1, 2, 3, 4, 6))
            if not ok:
                E.append('warning: %s: effect 0x%08X fails the stage check (ReadCfg stops validating; '
                         'the mode is still listed)' % (w, t))
        if low == 4:
            p = _reverb_preset(e)
            if p not in REVERB_PRESETS:
                E.append('error: %s: reverb preset %r outside 1..7: the engine dereferences it as a pointer'
                         % (w, p))
            seen_reverb = True
        if low in (2, 3, 6) and 'coefs' in e and not e['coefs']:
            E.append('error: %s: %s filter without coefficients' % (w, EFFECT_KINDS[low]))
        if low == 6 and not seen_reverb:
            E.append('warning: %s: taps (reverb filter) before any reverb is ignored' % w)
    kinds = [_KIND_CODES.get(_KIND_ALIASES.get(e.get('kind'), e.get('kind')), 0) for e in effects]
    if 2 in kinds and 3 in kinds:
        E.append('warning: %s: fir and iir share one slot; only the last one is applied' % w)
    return E


# --------------------------------------------------------------------------------------------
# Cdb (tone codebook text; never read by this engine build)
# --------------------------------------------------------------------------------------------
_CDB_RE = re.compile(r'^(\S+) \((\d+)\) on: m=(-?\d+)= sd=(-?\d+)=; off: m=(-?\d+)= sd=(-?\d+)=$')


def parse_cdb(b: bytes) -> dict:
    """Parse the Cdb text: {'tones': [{label, count, on_mean, on_sd, off_mean, off_sd}],
    'separator', 'trailer' (lines), 'final_crlf'}; {'verbatim_hex': ...} if not canonical."""
    text = bytes(b).decode('latin-1')
    lines = text.split('\r\n')
    final_crlf = lines[-1] == ''
    if final_crlf:
        lines = lines[:-1]
    tones, sep, trailer = [], None, []
    i = 0
    while i < len(lines) and not lines[i].startswith('#'):
        m = _CDB_RE.match(lines[i])
        if not m:
            break
        tones.append(dict(label=m.group(1), count=int(m.group(2)), on_mean=int(m.group(3)), on_sd=int(m.group(4)),
                          off_mean=int(m.group(5)), off_sd=int(m.group(6))))
        i += 1
    if i < len(lines) and lines[i].startswith('#'):
        sep, trailer = lines[i], lines[i + 1:]
    elif i < len(lines):
        return {'verbatim_hex': bytes(b).hex()}
    d = {'tones': tones, 'separator': sep, 'trailer': trailer, 'final_crlf': final_crlf}
    if build_cdb(d) != bytes(b):
        return {'verbatim_hex': bytes(b).hex()}
    return d


def build_cdb(d: dict) -> bytes:
    if d.get('verbatim_hex'):
        return bytes.fromhex(d['verbatim_hex'])
    lines = ['%s (%d) on: m=%d= sd=%d=; off: m=%d= sd=%d=' % (t['label'], t['count'], t['on_mean'], t['on_sd'],
                                                            t['off_mean'], t['off_sd']) for t in d['tones']]
    if d.get('separator') is not None:
        lines.append(d['separator'])
        lines += d.get('trailer', [])
    return ('\r\n'.join(lines) + ('\r\n' if d.get('final_crlf', True) else '')).encode('latin-1')


# --------------------------------------------------------------------------------------------
# TTSMODEINFOW, MergeCfg, enumeration
# --------------------------------------------------------------------------------------------
TTSMODEINFO_LAYOUT = [
    ('engine_id', 0x000, 'guid', 0), ('mfg_name', 0x010, 'wstr', 262), ('product_name', 0x21C, 'wstr', 262),
    ('mode_id', 0x428, 'guid', 0), ('mode_name', 0x438, 'wstr', 262), ('language_id', 0x644, 'u16', 0),
    ('dialect', 0x646, 'wstr', 64), ('speaker', 0x6C6, 'wstr', 262), ('style', 0x8D2, 'wstr', 262),
    ('gender', 0xADE, 'u16', 0), ('age', 0xAE0, 'u16', 0), ('pad_ae2', 0xAE2, 'u16', 0),
    ('features', 0xAE4, 'u32', 0), ('interfaces', 0xAE8, 'u32', 0), ('engine_features', 0xAEC, 'u32', 0)]


def parse_modeinfo(b: bytes) -> dict:
    """TTSMODEINFOW (2800 bytes) -> dict (+ 'features_names')."""
    if len(b) != TTSMODEINFO_SIZE:
        raise FormatError('TTSMODEINFOW must be %d bytes' % TTSMODEINFO_SIZE)
    d = _parse_struct(b, TTSMODEINFO_LAYOUT)
    d['features_names'] = [v for k, v in TTSFEATURES.items() if d['features'] >> k & 1]
    return d


def _wcscpy_field(dst: bytearray, doff: int, src: bytes, soff: int, nchars: int) -> None:
    for i in range(nchars):
        ch = src[soff + 2 * i: soff + 2 * i + 2]
        if ch == b'\0\0':
            break
        dst[doff + 2 * i: doff + 2 * i + 2] = ch


def build_modeinfo(h: bytes) -> bytes:
    """BuildModeInfo 0x6367db68 for an engine-view header (or merged CFG header)."""
    mi = bytearray(TTSMODEINFO_SIZE)
    mi[0:16] = s2g(ENGINE_CLSID)
    _wcscpy_field(mi, 0x10, h, 0x10, 262)
    mi[0x21C:0x21C + 2 * len(PRODUCT_NAME)] = PRODUCT_NAME.encode('utf-16le')
    mi[0x428:0x438] = h[0x428:0x438]
    _wcscpy_field(mi, 0x438, h, 0x21C, 262)
    mi[0x644:0x644 + 0x82] = h[0x438:0x438 + 0x82]
    _wcscpy_field(mi, 0x6C6, h, 0x4BA, 262)
    _wcscpy_field(mi, 0x8D2, h, 0x6C6, 262)
    mi[0xADE:0xAE0] = h[0x8D2:0x8D4]
    mi[0xAE0:0xAE2] = h[0x8D4:0x8D6]
    struct.pack_into('<II', mi, 0xAE4, struct.unpack_from('<I', h, 0x8DC)[0] | FEATURES_ALWAYS, INTERFACES)
    return bytes(mi)


def merge_cfg(cfg_fixed: bytes, file_hdr: bytes) -> Tuple[bytes, bytes, bytes]:
    """MergeCfg 0x6367dc4d. ``cfg_fixed``: the 0xB18-byte record as read (0x8F4 = -index);
    ``file_hdr``: engine view of the header of the file that CONTAINS the CFG.
    Returns (stored record, merged header, TTSMODEINFOW)."""
    cfg = bytearray(cfg_fixed)
    tmp = bytearray(file_hdr[:VCHEADER_SIZE])
    tmp[0x428:0x438] = cfg[0x8FC:0x90C]
    tmp[0:16] = s2g(CFG_FORMAT)
    for off in (0x10, 0x21C, 0x4BA, 0x6C6):
        if cfg[off:off + 2] != b'\0\0':
            tmp[off:off + 0x20C] = cfg[off:off + 0x20C]
    if cfg[0x438:0x43A] != b'\xff\xff':
        tmp[0x438:0x438 + 0x82] = cfg[0x438:0x438 + 0x82]
    for off in (0x8D2, 0x8D4, 0x8D6, 0x8D8):
        if cfg[off:off + 2] != b'\xff\xff':
            tmp[off:off + 2] = cfg[off:off + 2]
    if cfg[0x8DC:0x8E0] != b'\xff\xff\xff\xff':
        tmp[0x8DC:0x8E0] = cfg[0x8DC:0x8E0]
    tmp[0x8F6:0x8F8] = cfg[0x8F6:0x8F8]
    saved0, saved428 = bytes(cfg[0:16]), bytes(cfg[0x428:0x438])
    cfg[0:VCHEADER_READ] = tmp[0:VCHEADER_READ]
    cfg[0x428:0x438] = saved428
    cfg[0:16] = saved0
    return bytes(cfg), bytes(tmp), build_modeinfo(bytes(tmp))


def _category(flags: int, gender: int) -> Optional[Tuple[str, str]]:
    cat = 'phone' if flags & TTSFEATURE_PHONEOPTIMIZED else ('pc' if flags & TTSFEATURE_PCOPTIMIZED else None)
    sex = 'male' if gender & 2 else ('female' if gender & 1 else None)
    return (cat, sex) if cat and sex else None


def _stream_map(path: str) -> Optional[Dict[str, bytes]]:
    from ..cfb import CompoundFile
    try:
        cf = CompoundFile.open(path)
        return {n.upper(): cf.read(n) for n in cf.names()}
    except (OSError, FormatError) as ex:
        log.debug('cannot open %s: %s', path, ex)
        return None


def simulate_enumeration(source: Union[str, os.PathLike, Sequence[Union[str, os.PathLike]]]) -> List[dict]:
    """Predict the modes msttssyn.dll publishes for a folder (scan 0x6367e0ee + Next 0x6367ecaa).

    ``source``: a directory (scanned in ``os.listdir`` order, which is FindFirstFile's order:
    alphabetical on NTFS, creation order on FAT/exFAT) or an explicit list of .vce/.cfg paths in
    scan order. Returns dicts {file, kind ('vce' | 'vce-cfg' | 'cfg'), cfg_index, record (bytes),
    modeinfo (TTSMODEINFOW bytes), info (parsed modeinfo), listed (False for NULL GUIDs)}.

    Reproduces the stale-buffer quirk: the scan reuses one header and one CFG buffer and updates
    the preference maxima before checking whether a read succeeded."""
    if isinstance(source, (str, os.PathLike)):
        d = os.fspath(source)
        try:
            names = os.listdir(d)
        except FileNotFoundError:
            names = []
        files = [os.path.join(d, n) for n in names]
    else:
        files = [os.fspath(p) for p in source]
    vces = [p for p in files if p.lower().endswith('.vce')]
    cfgs = [p for p in files if p.lower().endswith('.cfg')]

    modes: List[dict] = []
    maxpref: Dict[Tuple[str, str], int] = {}

    def upd(flags: int, gender: int, pref: int) -> None:
        k = _category(flags, gender)
        if k is None:
            return
        p = struct.unpack('<h', struct.pack('<H', pref & 0xFFFF))[0]
        if not maxpref.get(k, 0) > p:
            maxpref[k] = p

    def upd_buf(buf: bytes) -> None:
        upd(struct.unpack_from('<I', buf, 0x8DC)[0], struct.unpack_from('<H', buf, 0x8D2)[0],
            struct.unpack_from('<H', buf, 0x8F6)[0])

    vbuf = bytearray(VCHEADER_SIZE)
    cbuf = bytearray(CFG_FIXED_SIZE)
    for path in vces:
        n = os.path.basename(path)
        sm = _stream_map(path)
        ok = False
        if sm is not None and 'VCHEADER' in sm:
            raw = sm['VCHEADER']
            got = raw[:VCHEADER_READ]
            vbuf[0:len(got)] = got
            if len(got) == VCHEADER_READ and g2s(got[:16]) in VALID_FORMATS:
                if g2s(got[:16]) == FMT_V2:
                    t1 = raw[0x8F4:0x8F6]
                    vbuf[0x8F4:0x8F4 + len(t1)] = t1
                    vbuf[0x8F6:0x8F8] = b'\0\0'
                    t2 = raw[0x8F6:0x8F8]
                    vbuf[0x8F6:0x8F6 + len(t2)] = t2
                else:
                    vbuf[0x8F4:0x8F8] = bytes(4)
                ok = True
        upd_buf(vbuf)
        if not ok:
            log.debug('%s: VcHeader rejected', n)
            continue
        h = bytes(vbuf)
        modes.append(dict(file=n, kind='vce', cfg_index=0, record=bytearray(h), modeinfo=build_modeinfo(h)))
        for i in range(1, struct.unpack_from('<H', h, 0x8F4)[0] + 1):
            s = sm.get('CFG%d' % i)
            ok2 = False
            if s is not None:
                cbuf[0x8F6:0x8F8] = b'\0\0'
                got = s[:CFG_FIXED_SIZE]
                cbuf[0:len(got)] = got
                ok2 = (len(got) == CFG_FIXED_SIZE and struct.unpack_from('<I', cbuf, 0x8F8)[0] == 1 and
                       any(m['modeinfo'][0x428:0x438] == cbuf[0x428:0x438] for m in modes))
            struct.pack_into('<h', cbuf, 0x8F4, -i)
            upd_buf(cbuf)
            if not ok2:
                log.debug('%s: embedded CFG%d rejected', n, i)
                continue
            stored, _, mi = merge_cfg(bytes(cbuf), h)
            modes.append(dict(file=n, kind='vce-cfg', cfg_index=i, record=bytearray(stored), modeinfo=mi))
    for path in cfgs:
        n = os.path.basename(path)
        sm = _stream_map(path)
        if not sm or 'VCHEADER' not in sm:
            continue
        h = engine_view_vcheader(sm['VCHEADER'])
        if h is None:
            log.debug('%s: VcHeader rejected', n)
            continue
        for i in range(1, struct.unpack_from('<H', h, 0x8F4)[0] + 1):
            s = sm.get('CFG%d' % i)
            if s is None or len(s) < CFG_FIXED_SIZE or struct.unpack_from('<I', s, 0x8F8)[0] != 1:
                log.debug('%s CFG%d: missing, short or version != 1', n, i)
                continue
            rec = bytearray(s[:CFG_FIXED_SIZE])
            struct.pack_into('<h', rec, 0x8F4, -i)
            base_guid = bytes(rec[0x428:0x438])
            bidx = next((k for k, m in enumerate(modes) if m['modeinfo'][0x428:0x438] == base_guid), None)
            if bidx is None:
                log.debug('%s CFG%d: base mode %s not enumerated', n, i, g2s(base_guid))
                continue
            upd(struct.unpack_from('<I', rec, 0x8DC)[0], struct.unpack_from('<H', rec, 0x8D2)[0],
                struct.unpack_from('<H', rec, 0x8F6)[0])
            b = modes[bidx]['record']
            struct.pack_into('<H', b, 0x8F4, (struct.unpack_from('<H', b, 0x8F4)[0] + 1) & 0xFFFF)
            stored, _, mi = merge_cfg(bytes(rec), h)
            modes.append(dict(file=n, kind='cfg', cfg_index=i, record=bytearray(stored), modeinfo=mi))
    for m in modes:
        r = m['record']
        k = _category(struct.unpack_from('<I', r, 0x8DC)[0], struct.unpack_from('<H', r, 0x8D2)[0])
        if k is not None and struct.unpack_from('<h', r, 0x8F6)[0] == maxpref.get(k, 0):
            mi = bytearray(m['modeinfo'])
            struct.pack_into('<I', mi, 0xAE4, struct.unpack_from('<I', mi, 0xAE4)[0] | TTSFEATURE_PREFERRED)
            m['modeinfo'] = bytes(mi)
        m['listed'] = m['modeinfo'][0x428:0x438] != b'\0' * 16
        m['record'] = bytes(r)
        m['info'] = parse_modeinfo(m['modeinfo'])
    return modes
