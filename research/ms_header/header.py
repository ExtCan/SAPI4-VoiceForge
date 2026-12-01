"""Microsoft TTS 4.0 ("Whistler", msttssyn.dll 4.0.4.2512) voice metadata: VcHeader, CFGn, Cdb.

Parses and serialises (byte-identical round trip) the three metadata structures of the MS SAPI4
voices Sam / Mary / Mike, exports/imports them as JSON, writes complete .cfg compound files, and
re-implements the engine's mode-enumeration logic (msttssyn.dll 0x6367e0ee and helpers) so that a
voice author can predict exactly which SAPI4 modes the engine will publish for a set of files.

Spec: G:/MS Agent Beginner Pack V2/Voices/Decompiled/notes/ms-header.md

CLI  (run with  py -I header.py <cmd> ...)
  dump      <file.vce|file.cfg|stream.bin>       human readable dump
  tojson    <file.vce|file.cfg> <out.json>       export VcHeader/CFGn/Cdb (+stream list) as JSON
  fromjson  <in.json> <out.cfg|out.vce> [--template src.vce]
                                                 build a .cfg (VcHeader+CFGn) or a .vce (template's
                                                 other streams + JSON VcHeader/Cdb) compound file
  newvoice  <template.vce> <out.vce> --name N [--guid G] [--speaker S] [--gender 1|2] [--age A]
            [--speed WPM] [--pitch HZ] [--pref P] [--mfg M] [--style S]
                                                 clone a voice with a fresh mode GUID / new identity
  newcfg    <out.cfg> --base <voice.vce> [--variant NAME:GUID:EFFECTS ...]
                                                 write a .cfg of variants for a voice. GUID empty = new
                                                 uuid4. EFFECTS = comma list of: whisper | monotone |
                                                 reverbN (N=1..7) | fir=c0/c1/.. | allpole=c0/c1/.. |
                                                 reverb_fir=c0/c1/..   e.g. "Bob Robot::monotone,reverb7"
  exportall <outdir>                             JSON of all stock files + simulated/registry mode list
  simulate  <dir>                                predict the SAPI4 modes msttssyn.dll would enumerate
  regmodes                                       decode the SAPI4 mode cache in the registry (read only)
  selftest                                       round-trip + engine-simulation checks on the real files
"""
import os, sys, re, json, struct, uuid, importlib.util

HERE = os.path.dirname(os.path.abspath(__file__))

# --------------------------------------------------------------------------- constants (CONFIRMED)
FMT_V1 = 'c77c50a3-2867-11d0-847b-444553540000'     # 1996-10-17: Sam.  No trailer words (0x8F4/0x8F6 forced 0)
FMT_V1B = '11825730-70c8-11d1-b1cb-0000f803e456'    # 1997-12-09: accepted; selects TreeImage loader #2 (0x636727fd)
FMT_V2 = '42ff5880-91e0-11d1-b1cd-0000f803e456'     # 1998-01-20: Mary/Mike/.cfg.  Trailer words num_cfg + preference read
VALID_FORMATS = (FMT_V1B, FMT_V1, FMT_V2)            # order of the memcmp chain at 0x6367daa9
CFG_FORMAT = '5b435000-9752-11d1-b1ce-0000f803e456'  # 1998-01-27: GUID@0 of every CFGn record / merged header
ENGINE_CLSID = 'e0725551-286f-11d0-8e73-00a0c9083363'  # CLSID_MSTTS engine ("Microsoft TTS Engine")
PRODUCT_NAME = 'Microsoft Speech Synthesis Engine'   # hard-coded szProductName (0x6371ef44)
NULL_GUID = '00000000-0000-0000-0000-000000000000'
FEATURES_ALWAYS = 0x1A0FF        # OR-ed into dwFeatures by BuildModeInfo (0x6367dc33)
INTERFACES = 0x3F                # dwInterfaces written by BuildModeInfo (0x6367dc38)
TTSFEATURE_PREFERRED = 0x4000
TTSFEATURE_PCOPTIMIZED = 0x100
TTSFEATURE_PHONEOPTIMIZED = 0x200
VCHEADER_SIZE = 0x8F8            # 2296
CFG_FIXED_SIZE = 0xB18           # 2840: fixed part of a CFGn stream, followed by the effect chain
TTSMODEINFO_SIZE = 0xAF0         # 2800

TTSFEATURES = {0: 'ANYWORD', 1: 'VOLUME', 2: 'SPEED', 3: 'PITCH', 4: 'TAGGED', 5: 'IPAUNICODE', 6: 'VISUAL',
               7: 'WORDPOSITION', 8: 'PCOPTIMIZED', 9: 'PHONEOPTIMIZED', 10: 'FIXEDAUDIO', 11: 'SINGLEINSTANCE',
               12: 'THREADSAFE', 13: 'IPATEXTDATA', 14: 'PREFERRED', 15: 'TRANSPLANTED', 16: 'SAPI4'}

# VcHeader layout (2296 bytes).  kind: guid | wstr(n chars) | u16 | u32
VCHEADER_LAYOUT = [
    ('format_guid',      0x000, 'guid', None),  # must be one of VALID_FORMATS
    ('mfg_name',         0x010, 'wstr', 262),   # -> TTSMODEINFO.szMfgName
    ('mode_name',        0x21C, 'wstr', 262),   # -> TTSMODEINFO.szModeName ("Sam", "Mary", "Mike")
    ('mode_guid',        0x428, 'guid', None),  # -> TTSMODEINFO.gModeID  (must be unique, non-null)
    ('language_id',      0x438, 'u16', None),   # LANGUAGEW.LanguageID (0x0409)
    ('dialect',          0x43A, 'wstr', 64),    # LANGUAGEW.szDialect ("US English")
    ('speaker',          0x4BA, 'wstr', 262),   # -> szSpeaker
    ('style',            0x6C6, 'wstr', 262),   # -> szStyle
    ('gender',           0x8D2, 'u16', None),   # 0 neutral, 1 female, 2 male (GENDER_*)
    ('age',              0x8D4, 'u16', None),   # TTSAGE_* (30 = adult)
    ('base_speed_wpm',   0x8D6, 'u16', None),   # default rate (words/min); legal 30..3*base (0x63687d4b)
    ('base_pitch_hz',    0x8D8, 'u16', None),   # default F0 (Hz); legal base/2..2*base (0x636836b8)
    ('pad_8da',          0x8DA, 'u16', None),   # unused (0)
    ('features',         0x8DC, 'u32', None),   # extra TTSFEATURE_* bits (0x100 PCOPTIMIZED); OR 0x1A0FF
    ('wfx_format_tag',   0x8E0, 'u16', None),   # WAVEFORMATEX of the voice (copied to engine obj+0x1b44)
    ('wfx_channels',     0x8E2, 'u16', None),
    ('wfx_samples_per_sec', 0x8E4, 'u32', None),
    ('wfx_avg_bytes_per_sec', 0x8E8, 'u32', None),
    ('wfx_block_align',  0x8EC, 'u16', None),
    ('wfx_bits_per_sample', 0x8EE, 'u16', None),
    ('wfx_cb_size',      0x8F0, 'u16', None),
    ('pad_8f2',          0x8F2, 'u16', None),   # unused (0)
    ('num_cfg',          0x8F4, 'u16', None),   # FMT_V2 only: number of CFGn streams in this file
    ('preference',       0x8F6, 'u16', None),   # FMT_V2 only: highest per (gender,PC/phone) => PREFERRED
]
CFG_EXTRA_LAYOUT = [
    ('version',          0x8F8, 'u32', None),   # must be 1 (0x6367df76)
    ('new_mode_guid',    0x8FC, 'guid', None),  # gModeID of the variant mode; NULL => hidden (tag-only)
    ('chr_tag',          0x90C, 'wstr', 262),   # SAPI4 tag that activates the audio effects, e.g. \Chr="Whisper"\
]
CFG_LAYOUT = VCHEADER_LAYOUT + CFG_EXTRA_LAYOUT
# CFG override sentinels (MergeCfg 0x6367dc4d): empty string / 0xFFFF / 0xFFFFFFFF = inherit
CFG_INHERIT_WORD_FIELDS = ('gender', 'age', 'base_speed_wpm', 'base_pitch_hz')

EFFECT_KINDS = {1: 'whisper', 2: 'fir', 3: 'allpole', 4: 'reverb', 5: 'monotone', 6: 'reverb_fir'}
EFFECT_DEFAULT_STAGE = {1: 0x10, 2: 0x10, 3: 0x10, 4: 0x10, 5: 0x40, 6: 0x10}
REVERB_PRESETS = {1: 'robot comb 10 ms (dry +7 dB / wet +9 dB)', 2: 'comb 10.6 ms (0/0 dB)',
                  3: 'hall (4 combs 11-31 ms)', 4: 'large room (4 combs 22-81 ms)',
                  5: 'stadium (4 combs 44-162 ms)', 6: 'space echo (400.6 ms)',
                  7: 'robot comb 10 ms (dry +6.5 / wet +9 dB)'}


# --------------------------------------------------------------------------- small helpers
def g2s(b):
    return str(uuid.UUID(bytes_le=bytes(b)))


def s2g(s):
    return uuid.UUID(str(s)).bytes_le


def _ws_decode(raw):
    """Return (text, lossless) for a fixed WCHAR[n] field."""
    s = raw.decode('utf-16le', 'surrogatepass')
    i = s.find('\0')
    if i < 0:
        return s, False
    text = s[:i]
    return text, not any(raw[2 * (i + 1):])


def _ws_encode(text, nchars):
    b = text.encode('utf-16le', 'surrogatepass')
    if len(b) > 2 * (nchars - 1):
        raise ValueError('string too long for WCHAR[%d]: %r' % (nchars, text))
    return b + b'\0' * (2 * nchars - len(b))


def parse_struct(b, layout):
    d = {}
    for name, off, kind, n in layout:
        if kind == 'guid':
            d[name] = g2s(b[off:off + 16])
        elif kind == 'wstr':
            raw = b[off:off + 2 * n]
            text, lossless = _ws_decode(raw)
            d[name] = text
            if not lossless:
                d[name + '__raw'] = raw.hex()
        elif kind == 'u16':
            d[name] = struct.unpack_from('<H', b, off)[0]
        elif kind == 'u32':
            d[name] = struct.unpack_from('<I', b, off)[0]
    return d


def build_struct(d, layout, size):
    out = bytearray(size)
    for name, off, kind, n in layout:
        v = d.get(name)
        if kind == 'guid':
            out[off:off + 16] = s2g(v if v else NULL_GUID)
        elif kind == 'wstr':
            if d.get(name + '__raw'):
                out[off:off + 2 * n] = bytes.fromhex(d[name + '__raw'])
            else:
                out[off:off + 2 * n] = _ws_encode(v or '', n)
        elif kind == 'u16':
            struct.pack_into('<H', out, off, 0xFFFF if v is None else int(v) & 0xFFFF)
        elif kind == 'u32':
            struct.pack_into('<I', out, off, 0xFFFFFFFF if v is None else int(v) & 0xFFFFFFFF)
    return bytes(out)


def _check_layout(layout, size):
    cover = bytearray(size)
    for name, off, kind, n in layout:
        ln = {'guid': 16, 'u16': 2, 'u32': 4}.get(kind) or 2 * n
        for i in range(off, off + ln):
            assert not cover[i], 'overlap at %x (%s)' % (i, name)
            cover[i] = 1
    assert all(cover), 'layout gap'


_check_layout(VCHEADER_LAYOUT, VCHEADER_SIZE)
_check_layout(CFG_LAYOUT, CFG_FIXED_SIZE)


# --------------------------------------------------------------------------- VcHeader
def parse_vcheader(b):
    """Parse a 2296-byte VcHeader stream (lossless)."""
    if len(b) != VCHEADER_SIZE:
        raise ValueError('VcHeader must be %d bytes, got %d' % (VCHEADER_SIZE, len(b)))
    d = parse_struct(b, VCHEADER_LAYOUT)
    return d


def build_vcheader(d):
    return build_struct(d, VCHEADER_LAYOUT, VCHEADER_SIZE)


def engine_view_vcheader(b):
    """What ReadVcHeader (0x6367d9f4) leaves in memory: first 0x8F4 bytes, + the two trailer
    WORDs only for FMT_V2 (otherwise forced to 0). Returns None if the engine rejects it."""
    if len(b) < 0x8F4:
        return None
    fmt = g2s(b[0:16])
    if fmt not in VALID_FORMATS:
        return None
    h = bytearray(b[:0x8F4]) + bytearray(4)
    if fmt == FMT_V2:
        if len(b) >= 0x8F8:
            h[0x8F4:0x8F8] = b[0x8F4:0x8F8]
        elif len(b) >= 0x8F6:
            h[0x8F4:0x8F6] = b[0x8F4:0x8F6]
    return bytes(h)


def default_vcheader(**kw):
    """A clean FMT_V2 header with Mike-like defaults; override any field by keyword."""
    d = dict(format_guid=FMT_V2, mfg_name='Microsoft', mode_name='Custom', mode_guid=str(uuid.uuid4()),
             language_id=0x0409, dialect='US English', speaker='Custom Voice',
             style='Clear low-accented North American English native', gender=2, age=30,
             base_speed_wpm=170, base_pitch_hz=113, pad_8da=0, features=TTSFEATURE_PCOPTIMIZED,
             wfx_format_tag=1, wfx_channels=1, wfx_samples_per_sec=22050, wfx_avg_bytes_per_sec=44100,
             wfx_block_align=2, wfx_bits_per_sample=16, wfx_cb_size=0, pad_8f2=0, num_cfg=0, preference=0)
    d.update(kw)
    return d


# --------------------------------------------------------------------------- CFGn
def _f32_list(blob):
    return list(struct.unpack('<%df' % (len(blob) // 4), blob))


def decode_effect(etype, data):
    low, stage = etype & 0xFFFFFF, etype >> 24
    e = {'type': '0x%08X' % etype, 'kind': EFFECT_KINDS.get(low, 'unknown%d' % low), 'stage_flags': '0x%02X' % stage}
    params = None
    if low in (1, 5) and len(data) == 0:
        params = {}
    elif low in (2, 3, 6) and len(data) >= 4:
        n = struct.unpack_from('<I', data, 0)[0]
        if len(data) == 4 + 4 * n:
            params = {'coefs': _f32_list(data[4:])}
    elif low == 4 and len(data) == 4:
        p = struct.unpack_from('<I', data, 0)[0]
        params = {'preset': p}
        if p in REVERB_PRESETS:
            e['preset_desc'] = REVERB_PRESETS[p]
    if params is not None and encode_effect_params(low, params) == data:
        e['params'] = params
    else:
        e['data_hex'] = data.hex()
    return e


def encode_effect_params(low, params):
    if low in (1, 5):
        return b''
    if low in (2, 3, 6):
        c = params['coefs']
        return struct.pack('<I%df' % len(c), len(c), *c)
    if low == 4:
        return struct.pack('<I', int(params['preset']))
    raise ValueError('cannot encode params for effect type %d; give data_hex' % low)


def effect_type(e):
    """Full 32-bit effect type of an effect dict ('type', or 'kind' + optional 'stage_flags')."""
    if e.get('type') is not None:
        return int(e['type'], 0) if isinstance(e['type'], str) else int(e['type'])
    low = {v: k for k, v in EFFECT_KINDS.items()}[e['kind']]
    stage = e.get('stage_flags', EFFECT_DEFAULT_STAGE[low])
    stage = int(stage, 0) if isinstance(stage, str) else int(stage)
    return (stage << 24) | low


def encode_effect(e):
    etype = effect_type(e)
    if e.get('data_hex') is not None:
        data = bytes.fromhex(e['data_hex'])
    else:
        data = encode_effect_params(etype & 0xFFFFFF, e.get('params', {}))
    return struct.pack('<II', etype, len(data)) + data


def parse_cfg(b):
    """Parse one CFGn stream (fixed 0xB18 part + effect chain). Lossless."""
    if len(b) < CFG_FIXED_SIZE:
        raise ValueError('CFG stream too short (%d)' % len(b))
    d = parse_struct(b, CFG_LAYOUT)
    effects = []
    pos = CFG_FIXED_SIZE
    if len(b) >= pos + 4:
        n = struct.unpack_from('<I', b, pos)[0]
        pos += 4
        for _ in range(n):
            etype, size = struct.unpack_from('<II', b, pos)
            pos += 8
            effects.append(decode_effect(etype, b[pos:pos + size]))
            pos += size
        d['effects'] = effects
    else:
        d['effects'] = None          # no effect-count DWORD at all
    if pos < len(b):
        d['trailing_hex'] = b[pos:].hex()
    return d


def build_cfg(d):
    out = bytearray(build_struct(d, CFG_LAYOUT, CFG_FIXED_SIZE))
    if d.get('effects') is not None:
        out += struct.pack('<I', len(d['effects']))
        for e in d['effects']:
            out += encode_effect(e)
    if d.get('trailing_hex'):
        out += bytes.fromhex(d['trailing_hex'])
    return bytes(out)


def make_cfg(base_mode_guid, new_mode_guid, name, effects=(), chr_tag='', **overrides):
    """Build a CFG record dict.  Inherited fields use the engine's sentinels."""
    d = {k: '' for k, _, kind, _ in VCHEADER_LAYOUT if kind == 'wstr'}
    d.update(format_guid=CFG_FORMAT, mode_guid=base_mode_guid, mode_name=name, language_id=0xFFFF,
             gender=0xFFFF, age=0xFFFF, base_speed_wpm=0xFFFF, base_pitch_hz=0xFFFF, pad_8da=0,
             features=0xFFFFFFFF, wfx_format_tag=0, wfx_channels=0, wfx_samples_per_sec=0,
             wfx_avg_bytes_per_sec=0, wfx_block_align=0, wfx_bits_per_sample=0, wfx_cb_size=0, pad_8f2=0,
             num_cfg=0, preference=0, version=1, new_mode_guid=new_mode_guid or NULL_GUID, chr_tag=chr_tag,
             effects=list(effects))
    d.update(overrides)
    return d


def validate_cfg(d, known_mode_guids=None):
    """Engine acceptance rules (ReadCfg 0x6367de79) + runtime pitfalls. Returns list of messages."""
    msg = []
    if d.get('version') != 1:
        msg.append('ERROR version != 1: engine skips this CFG (0x6367df76)')
    if known_mode_guids is not None and d['mode_guid'] not in known_mode_guids:
        msg.append('ERROR base mode %s not enumerated: CFG skipped' % d['mode_guid'])
    if d.get('new_mode_guid', NULL_GUID) == NULL_GUID:
        msg.append('note: new_mode_guid is NULL -> variant not listed by ITTSEnum::Next, usable only via chr_tag')
    seen_reverb = False
    for e in d.get('effects') or []:
        t = effect_type(e)
        low, stage = t & 0xFFFFFF, t >> 24
        if not stage & 0x80:
            okd = True
            if stage & 0x40 and low != 5: okd = False
            if stage & 0x20: okd = False
            if stage & 0x10 and low not in (1, 2, 3, 4, 6): okd = False
            if not okd:
                msg.append('warn effect 0x%08X fails stage validation: ReadCfg returns 0x32 and stops validating '
                           '(mode still listed)' % t)
        if low == 4:
            p = (e.get('params') or {}).get('preset')
            if p is None and e.get('data_hex'):
                p = struct.unpack('<I', bytes.fromhex(e['data_hex'])[:4])[0]
            if p not in REVERB_PRESETS:
                msg.append('ERROR reverb preset %r outside 1..7: engine dereferences it as a pointer (crash)' % p)
            seen_reverb = True
        if low == 6 and not seen_reverb:
            msg.append('warn reverb_fir before any reverb: ignored')
    return msg


# --------------------------------------------------------------------------- Cdb (tone codebook text)
_CDB_RE = re.compile(r'^(\S+) \((\d+)\) on: m=(-?\d+)= sd=(-?\d+)=; off: m=(-?\d+)= sd=(-?\d+)=$')


def _cdb_line(t):
    return '%s (%d) on: m=%d= sd=%d=; off: m=%d= sd=%d=' % (t['label'], t['count'], t['on_mean'], t['on_sd'],
                                                          t['off_mean'], t['off_sd'])


def parse_cdb(b):
    """Parse the Cdb text stream. Lossless (falls back to verbatim lines if non-canonical)."""
    text = b.decode('latin1')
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
        sep = lines[i]
        trailer = lines[i + 1:]
    elif i < len(lines):
        return {'verbatim_hex': b.hex()}
    d = {'tones': tones, 'separator': sep, 'trailer': trailer, 'final_crlf': final_crlf}
    rules = _parse_cdb_trailer(trailer)
    if rules is not None:
        d['trailer_decoded'] = rules
    if build_cdb(d) != b:
        return {'verbatim_hex': b.hex()}
    return d


def _parse_cdb_trailer(lines):
    """Trailer after '#---#': groups of 3 lines  '<i> <i> <label> <target>' / ints / ints (dead-code parser
    at 0x636772ab..0x63677548). Informational only."""
    if len(lines) % 3:
        return None
    out = []
    for k in range(0, len(lines), 3):
        a = lines[k].split()
        if len(a) < 4:
            return None
        try:
            out.append({'a': int(a[0]), 'b': int(a[1]), 'label': a[2], 'target': a[3],
                        'list1': [int(x) for x in lines[k + 1].split()],
                        'list2': [int(x) for x in lines[k + 2].split()]})
        except ValueError:
            return None
    return out


def build_cdb(d):
    if d.get('verbatim_hex'):
        return bytes.fromhex(d['verbatim_hex'])
    lines = [_cdb_line(t) for t in d['tones']]
    if d.get('separator') is not None:
        lines.append(d['separator'])
        lines += d.get('trailer', [])
    s = '\r\n'.join(lines) + ('\r\n' if d.get('final_crlf', True) else '')
    return s.encode('latin1')


# --------------------------------------------------------------------------- TTSMODEINFOW
TTSMODEINFO_LAYOUT = [
    ('engine_id', 0x000, 'guid', None), ('mfg_name', 0x010, 'wstr', 262), ('product_name', 0x21C, 'wstr', 262),
    ('mode_id', 0x428, 'guid', None), ('mode_name', 0x438, 'wstr', 262), ('language_id', 0x644, 'u16', None),
    ('dialect', 0x646, 'wstr', 64), ('speaker', 0x6C6, 'wstr', 262), ('style', 0x8D2, 'wstr', 262),
    ('gender', 0xADE, 'u16', None), ('age', 0xAE0, 'u16', None), ('pad_ae2', 0xAE2, 'u16', None),
    ('features', 0xAE4, 'u32', None), ('interfaces', 0xAE8, 'u32', None), ('engine_features', 0xAEC, 'u32', None)]
_check_layout(TTSMODEINFO_LAYOUT, TTSMODEINFO_SIZE)


def parse_modeinfo(b):
    d = parse_struct(b, TTSMODEINFO_LAYOUT)
    d['features_names'] = [v for k, v in TTSFEATURES.items() if d['features'] >> k & 1]
    return d


def _wcscpy_field(dst, doff, src, soff, nchars):
    i = 0
    while i < nchars:
        ch = src[soff + 2 * i: soff + 2 * i + 2]
        if ch == b'\0\0':
            break
        dst[doff + 2 * i: doff + 2 * i + 2] = ch
        i += 1


def build_modeinfo(h):
    """Mirror of BuildModeInfo 0x6367db68 (h = engine view of a VcHeader / merged header)."""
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
    return mi


def merge_cfg(cfg_fixed, file_hdr):
    """Mirror of MergeCfg 0x6367dc4d.  cfg_fixed: 0xB18-byte CFG record as read by the engine (0x8F4
    already replaced by -index); file_hdr: engine view of the VcHeader of the file that CONTAINS the CFG.
    Returns (stored_record_0xB18, merged_header_0x8F8, modeinfo)."""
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
    cfg[0:0x8F4] = tmp[0:0x8F4]
    cfg[0x428:0x438] = saved428
    cfg[0:16] = saved0
    return bytes(cfg), bytes(tmp), build_modeinfo(tmp)


# --------------------------------------------------------------------------- compound-file I/O
def _cfb():
    spec = importlib.util.spec_from_file_location('shared_cfb', os.path.join(os.path.dirname(HERE), 'cfb.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _cfbw():
    spec = importlib.util.spec_from_file_location('ms_cfbwriter', os.path.join(HERE, 'cfbwriter.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def read_streams(path):
    """[(name, bytes)] in directory (SID) order using the shared reader."""
    return _cfbw().read_streams(path)[0]


def load_file(path):
    """Parse a .vce or .cfg compound file into a JSON-able dict."""
    streams = read_streams(path)
    sd = dict(streams)
    out = {'source': os.path.basename(path), 'stream_order': [n for n, _ in streams],
           'stream_sizes': {n: len(b) for n, b in streams}}
    if 'VcHeader' in sd:
        out['VcHeader'] = parse_vcheader(sd['VcHeader'])
    if 'Cdb' in sd:
        out['Cdb'] = parse_cdb(sd['Cdb'])
    cfgs = sorted([n for n in sd if re.fullmatch(r'CFG\d+', n)], key=lambda n: int(n[3:]))
    if cfgs:
        out['CFG'] = [dict(stream=n, **parse_cfg(sd[n])) for n in cfgs]
    return out


def write_cfg_file(path, vcheader, cfgs, root_mtime=0):
    """Write a complete .cfg compound file: VcHeader (forced to FMT_V2 with num_cfg=len(cfgs)) + CFG1..n.
    vcheader / cfgs: dicts (as produced by parse_*) or raw bytes."""
    if isinstance(vcheader, (bytes, bytearray)):
        vcheader = parse_vcheader(bytes(vcheader))
    vh = dict(vcheader)
    vh['format_guid'] = FMT_V2
    vh['num_cfg'] = len(cfgs)
    items = [('VcHeader', build_vcheader(vh))]
    for i, c in enumerate(cfgs, 1):
        items.append(('CFG%d' % i, c if isinstance(c, (bytes, bytearray)) else build_cfg(c)))
    return _cfbw().write_cfb(path, items, root_mtime=root_mtime)


def write_vce_file(path, template_vce, vcheader=None, cdb=None, extra_streams=None, drop=()):
    """Copy every stream of template_vce, replacing VcHeader / Cdb (dicts or bytes) and adding extras."""
    items = []
    for n, b in read_streams(template_vce):
        if n in drop:
            continue
        if n == 'VcHeader' and vcheader is not None:
            b = vcheader if isinstance(vcheader, (bytes, bytearray)) else build_vcheader(vcheader)
        elif n == 'Cdb' and cdb is not None:
            b = cdb if isinstance(cdb, (bytes, bytearray)) else build_cdb(cdb)
        items.append((n, bytes(b)))
    for n, b in (extra_streams or {}).items():
        items = [(k, v) for k, v in items if k != n] + [(n, b)]
    return _cfbw().write_cfb(path, items)


def from_json(obj, out_path, template=None):
    if 'CFG' in obj and not template:
        return write_cfg_file(out_path, obj['VcHeader'], obj['CFG'])
    if not template:
        raise ValueError('a .vce needs --template <voice.vce> for the waveform/model streams')
    return write_vce_file(out_path, template, obj.get('VcHeader'), obj.get('Cdb'),
                          extra_streams={c['stream']: build_cfg(c) for c in obj.get('CFG', [])})


# --------------------------------------------------------------------------- engine enumeration model
def _engine_read_cfg(stream_bytes, index):
    """ReadCfg (0x6367de79) acceptance; returns the 0xB18 record (with 0x8F4 = -index, 0x8F6 from stream)."""
    if stream_bytes is None or len(stream_bytes) < CFG_FIXED_SIZE:
        return None, 'stream missing/short'
    rec = bytearray(stream_bytes[:CFG_FIXED_SIZE])
    if struct.unpack_from('<I', rec, 0x8F8)[0] != 1:
        return None, 'version != 1'
    struct.pack_into('<h', rec, 0x8F4, -index)
    return bytes(rec), None


def _category(flags, gender):
    cat = 'phone' if flags & 0x200 else ('pc' if flags & 0x100 else None)
    sex = 'male' if gender & 2 else ('female' if gender & 1 else None)
    return (cat, sex) if cat and sex else None


def simulate_enumeration(directory, verbose=False, sort=False):
    """Re-implementation of the msttssyn.dll mode scan (0x6367e0ee) + ITTSEnum::Next filter (0x6367ecaa).
    Returns list of dicts: {file, kind, cfg_index, record(bytes), modeinfo(bytes), listed(bool)}."""
    def ls(ext):
        try:
            names = [n for n in os.listdir(directory) if n.lower().endswith(ext)]
        except FileNotFoundError:
            return []
        # os.listdir uses FindFirstFileW/FindNextFileW => same order the engine sees
        # (alphabetical on NTFS, creation order on FAT/exFAT)
        return sorted(names, key=lambda n: n.upper()) if sort else names

    modes = []
    maxpref = {}

    def upd(flags, gender, pref):
        k = _category(flags, gender)
        if k is None:
            return
        cur = maxpref.get(k, 0)
        p = struct.unpack('<h', struct.pack('<H', pref))[0]
        if not cur > p:
            maxpref[k] = p

    def stream_map(path):
        try:
            return dict(read_streams(path))
        except Exception as ex:
            if verbose:
                print('  cannot open %s: %s' % (path, ex))
            return None

    def upd_buf(buf):
        upd(struct.unpack_from('<I', buf, 0x8DC)[0], struct.unpack_from('<H', buf, 0x8D2)[0],
            struct.unpack_from('<H', buf, 0x8F6)[0])

    # The engine reuses two stack buffers ([ebp-0x1778] VcHeader, [ebp-0xe7c] CFG) for every file and
    # updates the preference maxima BEFORE checking the read result (0x6367e17e / 0x6367e2a2), so a
    # rejected file contributes whatever the buffer holds (quirk reproduced here; assumes zeroed stack).
    vbuf = bytearray(VCHEADER_SIZE)
    cbuf = bytearray(CFG_FIXED_SIZE)
    for n in ls('.vce'):
        path = os.path.join(directory, n)
        sm = stream_map(path)
        ok = False
        if sm is not None and 'VcHeader' in sm:
            raw = sm['VcHeader']
            got = raw[:0x8F4]
            vbuf[0:len(got)] = got
            if len(got) == 0x8F4 and g2s(got[:16]) in VALID_FORMATS:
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
            if verbose: print('  %s: VcHeader rejected' % n)
            continue
        h = bytes(vbuf)
        base = dict(file=n, kind='vce', cfg_index=0, record=bytearray(h), modeinfo=build_modeinfo(h))
        modes.append(base)
        ncfg = struct.unpack_from('<H', h, 0x8F4)[0]
        for i in range(1, ncfg + 1):
            s = sm.get('CFG%d' % i)
            ok2, err = False, 'stream missing'
            if s is not None:
                cbuf[0x8F6:0x8F8] = b'\0\0'
                got = s[:CFG_FIXED_SIZE]
                cbuf[0:len(got)] = got
                if len(got) < CFG_FIXED_SIZE:
                    err = 'short'
                elif struct.unpack_from('<I', cbuf, 0x8F8)[0] != 1:
                    err = 'version != 1'
                elif not any(m['modeinfo'][0x428:0x438] == cbuf[0x428:0x438] for m in modes):
                    err = 'base mode %s not found' % g2s(cbuf[0x428:0x438])
                else:
                    ok2 = True
            struct.pack_into('<h', cbuf, 0x8F4, -i)
            upd_buf(cbuf)
            if not ok2:
                if verbose: print('  %s embedded CFG%d: %s' % (n, i, err))
                continue
            stored, merged, mi = merge_cfg(bytes(cbuf), h)
            modes.append(dict(file=n, kind='vce-cfg', cfg_index=i, record=bytearray(stored), modeinfo=mi))
    for n in ls('.cfg'):
        path = os.path.join(directory, n)
        sm = stream_map(path)
        if not sm or 'VcHeader' not in sm:
            continue
        h = engine_view_vcheader(sm['VcHeader'])
        if h is None:
            if verbose: print('  %s: VcHeader rejected' % n)
            continue
        ncfg = struct.unpack_from('<H', h, 0x8F4)[0]
        for i in range(1, ncfg + 1):
            rec, err = _engine_read_cfg(sm.get('CFG%d' % i), i)
            if rec is None:
                if verbose: print('  %s CFG%d: %s' % (n, i, err))
                continue
            base_guid = rec[0x428:0x438]
            bidx = next((k for k, m in enumerate(modes) if m['modeinfo'][0x428:0x438] == base_guid), None)
            if bidx is None:
                if verbose: print('  %s CFG%d: base mode %s not found' % (n, i, g2s(base_guid)))
                continue
            upd(struct.unpack_from('<I', rec, 0x8DC)[0], struct.unpack_from('<H', rec, 0x8D2)[0],
                struct.unpack_from('<H', rec, 0x8F6)[0])
            b = modes[bidx]['record']
            struct.pack_into('<H', b, 0x8F4, (struct.unpack_from('<H', b, 0x8F4)[0] + 1) & 0xFFFF)
            stored, merged, mi = merge_cfg(rec, h)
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
    return modes


def registry_modes():
    """Read the SAPI4 TTS mode cache of the MS engine (32-bit registry view, READ ONLY)."""
    import winreg
    key = r'SOFTWARE\Voice\TextToSpeech\Engine\{%s}' % ENGINE_CLSID.upper()
    out = {'key': 'HKLM\\' + key, 'values': {}}
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | winreg.KEY_WOW64_32KEY) as k:
        i = 0
        while True:
            try:
                n, v, t = winreg.EnumValue(k, i)
            except OSError:
                break
            out['values'][n] = (v, t)
            i += 1
    count = out['values'].get('Count', (0, 0))[0]
    out['modes'] = [bytes(out['values']['Mode%d' % i][0]) for i in range(count) if 'Mode%d' % i in out['values']]
    return out


# --------------------------------------------------------------------------- pretty dump
def describe(path):
    lines = []
    if path.lower().endswith(('.vce', '.cfg')):
        obj = load_file(path)
        lines.append('%s: streams %s' % (path, ', '.join('%s(%d)' % (n, obj['stream_sizes'][n]) for n in obj['stream_order'])))
        vh = obj.get('VcHeader')
        if vh:
            lines.append('VcHeader:')
            for k, v in vh.items():
                lines.append('   %-24s %s' % (k, ('0x%X (%d)' % (v, v)) if isinstance(v, int) else repr(v)))
            fmt = {FMT_V1: 'FMT_V1 (1996, trailer ignored)', FMT_V1B: 'FMT_V1B (TreeImage loader 2)',
                   FMT_V2: 'FMT_V2 (num_cfg/preference read)'}.get(vh['format_guid'], 'REJECTED by engine')
            lines.append('   => format: %s' % fmt)
        for c in obj.get('CFG', []):
            lines.append('%s: "%s"  base=%s  new=%s  tag=%r' % (c['stream'], c['mode_name'], c['mode_guid'], c['new_mode_guid'], c['chr_tag']))
            ov = {k: c[k] for k in CFG_INHERIT_WORD_FIELDS if c[k] != 0xFFFF}
            if ov: lines.append('     overrides: %s' % ov)
            for e in c['effects'] or []:
                lines.append('     effect %s %-10s %s' % (e['type'], e['kind'], e.get('params', e.get('data_hex'))))
            for m in validate_cfg(c):
                lines.append('     ' + m)
        cdb = obj.get('Cdb')
        if cdb and 'tones' in cdb:
            lines.append('Cdb: %d tone classes, separator %r, trailer %r' % (len(cdb['tones']), cdb['separator'], cdb['trailer']))
            for t in cdb['tones']:
                lines.append('   %-3s n=%-6d onset %3d+-%-3d Hz  offset %3d+-%-3d Hz' % (t['label'], t['count'], t['on_mean'], t['on_sd'], t['off_mean'], t['off_sd']))
    else:
        b = open(path, 'rb').read()
        if len(b) == VCHEADER_SIZE:
            lines.append(json.dumps(parse_vcheader(b), indent=1))
        elif len(b) >= CFG_FIXED_SIZE:
            lines.append(json.dumps(parse_cfg(b), indent=1))
        else:
            lines.append(json.dumps(parse_cdb(b), indent=1))
    return '\n'.join(lines)


# --------------------------------------------------------------------------- self test
def _data_paths():
    root = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
    ext = os.path.join(root, 'Decompiled', 'extracted')
    st = os.path.join(root, 'Decompiled', 'streams')
    return ext, st, {'sam': os.path.join(ext, 'vSamVoiceInstaller'), 'female': os.path.join(ext, 'vMaryVoiceInstaller'),
                     'male': os.path.join(ext, 'vMikeVoiceInstaller')}


def selftest():
    ok = True

    def rep(name, cond, extra=''):
        nonlocal ok
        ok &= bool(cond)
        print('  [%s] %s %s' % ('PASS' if cond else 'FAIL', name, extra))

    ext, st, dirs = _data_paths()
    print('header.py selftest')
    # 1. byte-identical round trips on every dumped stream
    for v in ('sam', 'female', 'male'):
        for kind in ('vce', 'cfg'):
            d = os.path.join(st, '%s.%s' % (v, kind))
            for n in sorted(os.listdir(d)):
                b = open(os.path.join(d, n), 'rb').read()
                if n == 'VcHeader.bin':
                    p = parse_vcheader(b); rb = build_vcheader(json.loads(json.dumps(p)))
                elif n.startswith('CFG'):
                    p = parse_cfg(b); rb = build_cfg(json.loads(json.dumps(p)))
                elif n == 'Cdb.bin':
                    p = parse_cdb(b); rb = build_cdb(json.loads(json.dumps(p)))
                    rep('%s.%s/%s decoded (not verbatim)' % (v, kind, n), 'tones' in p, '(%d tone classes)' % len(p.get('tones', [])))
                else:
                    continue
                rep('%s.%s/%s JSON round trip byte-identical' % (v, kind, n), rb == b, '(%d bytes)' % len(b))
    # 2. whole-file JSON export/import -> .cfg written by cfbwriter has identical streams
    tmp = os.path.join(HERE, 'tmp', 'selftest'); os.makedirs(tmp, exist_ok=True)
    for v in ('sam', 'female', 'male'):
        src = os.path.join(dirs[v], '%s.cfg' % v)
        obj = json.loads(json.dumps(load_file(src)))
        dst = os.path.join(tmp, '%s_fromjson.cfg' % v)
        from_json(obj, dst)
        rep('%s.cfg -> JSON -> .cfg streams identical' % v, read_streams(dst) == read_streams(src))
        srcv = os.path.join(dirs[v], '%s.vce' % v)
        objv = json.loads(json.dumps(load_file(srcv)))
        dstv = os.path.join(tmp, '%s_fromjson.vce' % v)
        from_json(objv, dstv, template=srcv)
        rep('%s.vce -> JSON(+template) -> .vce streams identical' % v, read_streams(dstv) == read_streams(srcv))
        try:
            w = _cfbw().windows_read_all(dst)
            rep('%s.cfg rebuilt: Windows StgOpenStorage reads it' % v, w == dict(read_streams(src)))
        except Exception as ex:
            rep('%s.cfg rebuilt: Windows StgOpenStorage reads it' % v, False, repr(ex))
    # 3. engine model vs. the SAPI4 registry cache written from the real engine's ITTSEnum::Next
    inst = r'C:\Program Files (x86)\Common Files\microsoft shared\SpeechEngines\TTS'
    sim = [m for m in simulate_enumeration(inst) if m['listed']]
    try:
        reg = registry_modes()['modes']
        rep('simulated mode count == registry Count', len(sim) == len(reg), '(%d vs %d)' % (len(sim), len(reg)))
        same = [s['modeinfo'] == r for s, r in zip(sim, reg)]
        rep('every simulated TTSMODEINFOW byte-identical to registry ModeN', all(same) and len(sim) == len(reg),
            '(%d/%d identical)' % (sum(same), len(reg)))
        for i, (s, r) in enumerate(zip(sim, reg)):
            if s['modeinfo'] != r:
                print('     Mode%d differs: sim %s / reg %s' % (i, parse_modeinfo(s['modeinfo'])['mode_name'], parse_modeinfo(r)['mode_name']))
    except OSError as ex:
        print('  [SKIP] registry not readable: %r' % ex)
    hidden = [parse_modeinfo(m['modeinfo'])['mode_name'] for m in simulate_enumeration(inst) if not m['listed']]
    rep('Sam Whisper (NULL new_mode_guid) is bound but hidden', hidden == ['Sam Whisper'], str(hidden))
    # 4. Cdb: identical for Sam & Mike (engine never reads it)
    rep('Cdb(sam) == Cdb(male)  (Sam reuses Mike\'s tone codebook)',
        open(os.path.join(st, 'sam.vce', 'Cdb.bin'), 'rb').read() == open(os.path.join(st, 'male.vce', 'Cdb.bin'), 'rb').read())
    print('header.py selftest:', 'ALL PASS' if ok else 'FAILURES')
    return ok


# --------------------------------------------------------------------------- CLI
def _parse_variant(spec, base_guid):
    """NAME:GUID:EFFECTS   EFFECTS = comma list of whisper | monotone | reverbN | fir=a/b/c | allpole=a/b/c"""
    name, guid, eff = (spec.split(':') + ['', ''])[:3]
    effects = []
    for tok in [t for t in eff.split(',') if t]:
        if tok == 'whisper':
            effects.append({'kind': 'whisper'})
        elif tok == 'monotone':
            effects.append({'kind': 'monotone'})
        elif tok.startswith('reverb'):
            effects.append({'kind': 'reverb', 'params': {'preset': int(tok[6:])}})
        elif tok.startswith(('fir=', 'allpole=', 'reverb_fir=')):
            k, v = tok.split('=')
            effects.append({'kind': k, 'params': {'coefs': [float(x) for x in v.split('/')]}})
        else:
            raise ValueError('unknown effect %r' % tok)
    return make_cfg(base_guid, guid or str(uuid.uuid4()), name, effects)


def main(argv):
    if not argv:
        print(__doc__); return 0
    cmd = argv[0]
    if cmd == 'dump':
        print(describe(argv[1]))
    elif cmd == 'tojson':
        obj = load_file(argv[1])
        with open(argv[2], 'w', encoding='utf-8') as f:
            json.dump(obj, f, indent=1, ensure_ascii=False)
        print('wrote', argv[2])
    elif cmd == 'fromjson':
        obj = json.load(open(argv[1], encoding='utf-8'))
        tpl = argv[argv.index('--template') + 1] if '--template' in argv else None
        n = from_json(obj, argv[2], template=tpl)
        print('wrote %s (%d bytes)' % (argv[2], n))
    elif cmd == 'newvoice':
        tpl, out = argv[1], argv[2]
        opts = dict(zip(argv[3::2], argv[4::2]))
        vh = parse_vcheader(dict(read_streams(tpl))['VcHeader'])
        vh['format_guid'] = FMT_V1B if vh['format_guid'] == FMT_V1B else FMT_V2
        vh['mode_guid'] = opts.get('--guid', str(uuid.uuid4()))
        vh['num_cfg'] = 0
        for opt, field, conv in (('--name', 'mode_name', str), ('--speaker', 'speaker', str), ('--mfg', 'mfg_name', str),
                                 ('--style', 'style', str), ('--gender', 'gender', int), ('--age', 'age', int),
                                 ('--speed', 'base_speed_wpm', int), ('--pitch', 'base_pitch_hz', int),
                                 ('--pref', 'preference', int)):
            if opt in opts:
                vh[field] = conv(opts[opt])
        if '--pref' not in opts:
            vh['preference'] = 0
        n = write_vce_file(out, tpl, vcheader=vh, drop=[s for s, _ in read_streams(tpl) if re.fullmatch(r'CFG\d+', s)])
        print('wrote %s (%d bytes)  mode "%s" {%s}' % (out, n, vh['mode_name'], vh['mode_guid']))
    elif cmd == 'newcfg':
        out = argv[1]
        base = argv[argv.index('--base') + 1]
        vh = parse_vcheader(dict(read_streams(base))['VcHeader'])
        variants = [argv[i + 1] for i, a in enumerate(argv) if a == '--variant']
        cfgs = [_parse_variant(v, vh['mode_guid']) for v in variants]
        for c in cfgs:
            for m in validate_cfg(c):
                print('  %s: %s' % (c['mode_name'], m))
        n = write_cfg_file(out, vh, cfgs)
        print('wrote %s (%d bytes, %d variants of "%s")' % (out, n, len(cfgs), vh['mode_name']))
    elif cmd == 'simulate':
        for i, m in enumerate(simulate_enumeration(argv[1], verbose=True)):
            mi = parse_modeinfo(m['modeinfo'])
            print('%-3s %-12s %-8s cfg%-2d {%s} %-18r gender=%d feat=0x%05X%s' % (
                i if m['listed'] else '-', m['file'], m['kind'], m['cfg_index'], mi['mode_id'], mi['mode_name'],
                mi['gender'], mi['features'], ' PREFERRED' if mi['features'] & TTSFEATURE_PREFERRED else '')
                + ('' if m['listed'] else '   (hidden: NULL mode GUID)'))
    elif cmd == 'regmodes':
        r = registry_modes()
        print(r['key'])
        for n, (v, t) in r['values'].items():
            if not n.startswith('Mode'):
                print('  %s = %r (type %d)' % (n, v, t))
        for i, b in enumerate(r['modes']):
            mi = parse_modeinfo(b)
            print('  Mode%-2d {%s} %-18r spk=%r gender=%d age=%d feat=0x%X %s if=0x%X' % (
                i, mi['mode_id'], mi['mode_name'], mi['speaker'], mi['gender'], mi['age'], mi['features'],
                '|'.join(mi['features_names']), mi['interfaces']))
    elif cmd == 'exportall':
        outdir = argv[1]
        os.makedirs(outdir, exist_ok=True)
        ext, st, dirs = _data_paths()
        for v in ('sam', 'female', 'male'):
            for e in ('vce', 'cfg'):
                obj = load_file(os.path.join(dirs[v], '%s.%s' % (v, e)))
                with open(os.path.join(outdir, '%s.%s.json' % (v, e)), 'w', encoding='utf-8') as f:
                    json.dump(obj, f, indent=1, ensure_ascii=False)
        inst = r'C:\Program Files (x86)\Common Files\microsoft shared\SpeechEngines\TTS'
        sim = []
        for m in simulate_enumeration(inst):
            mi = parse_modeinfo(m['modeinfo'])
            sim.append(dict(file=m['file'], kind=m['kind'], cfg_index=m['cfg_index'], listed=m['listed'], modeinfo=mi))
        try:
            reg = [parse_modeinfo(b) for b in registry_modes()['modes']]
        except OSError:
            reg = None
        with open(os.path.join(outdir, 'mode_enumeration.json'), 'w', encoding='utf-8') as f:
            json.dump({'installed_dir': inst, 'simulated': sim, 'registry_cache': reg}, f, indent=1, ensure_ascii=False)
        print('wrote JSON exports to', outdir)
    elif cmd == 'selftest':
        return 0 if selftest() else 1
    else:
        print(__doc__)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
