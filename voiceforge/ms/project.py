"""The VoiceForge voice project folder (``<name>.vfvoice/``): an editable, lossless form of an MSVoice.

Layout (format version 1)::

    voice.json          format + version, identity (name, guid, gender, ...), the remaining VcHeader
                        fields, stream order of the .vce/.cfg, provenance (informational)
    phones.txt          PhoneFile text exactly as stored (CRLF line ends)
    trees.json          TreeImage JSON (questions also as readable text); compiles back byte-exactly
    senones.csv         phone,index,dur_mean_ms,dur_sd,e1,e2 per tree leaf (+ unit and gain columns,
                        informative); floats are written so they round-trip float32 exactly
    inventory/
      header.json       sample_rate, lpc_order, fft_size, fft_log2 (+ codebook shapes, informative)
      codebooks.npz     every LSF / set-A / set-B codebook (float32)
      units.npz         all unit arrays (period, lsf_idx, gain, exc_codes, unit_nframes, extra)
      units.csv         index,label,frames,samples,voiced% (informative)
    altunits.json       AltUnits (when present)
    cdb.txt             Cdb verbatim (when present)
    variants.json       .cfg header (as differences from the voice header) and the variants:
                        name, guid, hidden, chr_tag, effects, base_guid (only if not the voice),
                        overrides (CFG fields that differ from "inherit")
    extra/vce/*.bin, extra/cfg/*.bin   unknown streams, raw (file names percent-encoded)

Files marked informative are rewritten on save and ignored on load. Editing a field changes the
voice; untouched files reproduce every stream byte for byte (tests/test_ms_project.py).
"""
from __future__ import annotations

import csv
import datetime
import hashlib
import io
import json
import logging
import os
import shutil
import urllib.parse
from typing import Dict

import numpy as np

import voiceforge as _voiceforge

from ..errors import FormatError, VoiceForgeError
from . import header as hdr, inventory as inv_mod
from .cart import AltUnits, PhoneFile, SenoneRecord, SenoneTable, TreeImage
from .voice import MSVoice

log = logging.getLogger('voiceforge.ms.project')

__all__ = ['save_project', 'load_project', 'FORMAT', 'FORMAT_VERSION', 'is_project']

FORMAT = 'voiceforge-ms-voice'
FORMAT_VERSION = 1

# identity key in voice.json -> VcHeader field
_IDENTITY = (('name', 'mode_name'), ('guid', 'mode_guid'), ('gender', 'gender'), ('age', 'age'),
             ('speaker', 'speaker'), ('style', 'style'), ('mfg_name', 'mfg_name'),
             ('base_pitch_hz', 'base_pitch_hz'), ('base_speed_wpm', 'base_speed_wpm'),
             ('preference', 'preference'), ('language_id', 'language_id'), ('dialect', 'dialect'))
_VARIANT_KEYS = ('mode_name', 'mode_guid', 'new_mode_guid', 'chr_tag', 'effects')
_OWNED = ('voice.json', 'phones.txt', 'trees.json', 'senones.csv', 'altunits.json', 'cdb.txt',
          'variants.json', 'inventory', 'extra')
_SENONE_COLS = ['phone', 'index', 'dur_mean_ms', 'dur_sd', 'e1', 'e2']


# --------------------------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------------------------
def _f32(x: float) -> str:
    """Shortest text that parses back (via float) to the same float32."""
    v = np.float32(x)
    s = str(v)
    if np.float32(float(s)) != v:
        s = repr(float(v))
    return s


def _depth(obj) -> int:
    if isinstance(obj, dict):
        return 1 + max((_depth(v) for v in obj.values()), default=0)
    if isinstance(obj, list):
        return 1 + max((_depth(v) for v in obj), default=0)
    return 0


def _json_compact(obj, indent: int = 0, width: int = 200) -> str:
    """JSON that keeps small, shallow containers on one line (readable diffs, modest size)."""
    s = json.dumps(obj, ensure_ascii=False)
    if not isinstance(obj, (dict, list)) or (len(s) <= width and _depth(obj) <= 2):
        return s
    pad = ' ' * indent
    if isinstance(obj, dict):
        items = ['%s %s: %s' % (pad, json.dumps(k, ensure_ascii=False), _json_compact(v, indent + 1, width))
                 for k, v in obj.items()]
        return '{\n' + ',\n'.join(items) + '\n' + pad + '}'
    items = ['%s %s' % (pad, _json_compact(v, indent + 1, width)) for v in obj]
    return '[\n' + ',\n'.join(items) + '\n' + pad + ']'


def _write_text(path: str, text: str) -> None:
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)


def _write_bytes(path: str, data: bytes) -> None:
    with open(path, 'wb') as f:
        f.write(data)


def _read_json(path: str) -> dict:
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        raise FormatError('project file missing: %s' % path) from None
    except json.JSONDecodeError as ex:
        raise FormatError('%s: invalid JSON (%s)' % (path, ex)) from None


def _read_bytes(path: str) -> bytes:
    try:
        with open(path, 'rb') as f:
            return f.read()
    except FileNotFoundError:
        raise FormatError('project file missing: %s' % path) from None


def _stage_json(e: dict) -> dict:
    d = dict(e)
    if isinstance(d.get('stage'), int):
        d['stage'] = '0x%02X' % d['stage']
    return d


def _stage_parse(e: dict) -> dict:
    d = dict(e)
    if isinstance(d.get('stage'), str):
        d['stage'] = int(d['stage'], 0)
    return d


def is_project(directory: str) -> bool:
    """True if ``directory`` holds a VoiceForge MS voice project."""
    p = os.path.join(os.fspath(directory), 'voice.json')
    if not os.path.isfile(p):
        return False
    try:
        return _read_json(p).get('format') == FORMAT
    except FormatError:
        return False


# --------------------------------------------------------------------------------------------
# variants
# --------------------------------------------------------------------------------------------
def _variant_to_json(v: dict, voice_guid: str) -> dict:
    g = (v.get('new_mode_guid') or hdr.NULL_GUID).lower()
    out = {'name': v.get('mode_name', ''), 'guid': None if g == hdr.NULL_GUID else '{%s}' % g.upper(),
           'hidden': g == hdr.NULL_GUID, 'chr_tag': v.get('chr_tag', ''),
           'effects': None if v.get('effects') is None else [_stage_json(e) for e in v['effects']]}
    base = (v.get('mode_guid') or '').lower()
    if base != voice_guid.lower():
        out['base_guid'] = '{%s}' % base.upper()
    default = hdr.make_cfg(voice_guid, None, '')
    out['overrides'] = {k: x for k, x in v.items() if k not in _VARIANT_KEYS and default.get(k) != x}
    return out


def _variant_from_json(j: dict, voice_guid: str) -> dict:
    try:
        hidden = bool(j.get('hidden')) or not j.get('guid')
        d = hdr.make_cfg(j.get('base_guid') or voice_guid, None if hidden else j['guid'], j.get('name', ''),
                         [], j.get('chr_tag', ''))
        effects = j.get('effects', [])
        d['effects'] = None if effects is None else [_stage_parse(e) for e in effects]
        d.update(j.get('overrides') or {})
    except (KeyError, TypeError, AttributeError) as ex:
        raise FormatError('variants.json: bad variant %r (%s)' % (j.get('name') if isinstance(j, dict) else j, ex)) from None
    return d


# --------------------------------------------------------------------------------------------
# save
# --------------------------------------------------------------------------------------------
def _senones_csv(voice: MSVoice) -> str:
    raw = any(r.name_raw is not None for r in voice.senones.records)
    cols = _SENONE_COLS + ['unit', 'gain'] + (['name_raw_hex'] if raw else [])
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator='\n')
    w.writerow(cols)
    pf, tree = voice.phones, voice.trees
    for r in voice.senones.records:
        p = pf.index(r.phone)
        unit = tree.offsets[p] - pf.n_base + r.index if 0 <= p < tree.nph and tree.offsets else ''
        row = [r.phone, r.index, _f32(r.dur_mean), _f32(r.dur_sd), _f32(r.e1), _f32(r.e2), unit,
               '%.6g' % r.gain]
        if raw:
            row.append(r.name_raw.hex() if r.name_raw is not None else '')
        w.writerow(row)
    return buf.getvalue()


def _units_csv(voice: MSVoice) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator='\n')
    w.writerow(['index', 'label', 'frames', 'samples', 'voiced%'])
    for i, u in enumerate(voice.inventory.units):
        if u is None:
            continue
        w.writerow([i, voice.unit_label(i), u.n_frames, u.n_samples,
                    '%.1f' % (100.0 * float(np.mean(u.period > 0)) if u.n_frames else 0.0)])
    return buf.getvalue()


def _extra_name(name: str) -> str:
    return urllib.parse.quote(name, safe='') + '.bin'


def save_project(voice: MSVoice, directory: str) -> str:
    """Write ``voice`` as a project folder (created if needed) and return its path.

    An existing folder must be a VoiceForge project (or empty); the files it owns are replaced,
    so stale files from an earlier save (e.g. altunits.json) disappear."""
    d = os.fspath(directory)
    if os.path.isdir(d) and os.listdir(d) and not is_project(d):
        raise VoiceForgeError('%s exists and is not a VoiceForge voice project; refusing to overwrite it' % d)
    os.makedirs(d, exist_ok=True)
    for n in _OWNED:
        p = os.path.join(d, n)
        if os.path.isdir(p):
            shutil.rmtree(p)
        elif os.path.isfile(p):
            os.remove(p)
    h = voice.header
    identity = {}
    for key, field in _IDENTITY:
        if field == 'mode_guid':
            identity[key] = voice.guid
        elif field == 'gender':
            identity[key] = voice.gender
        else:
            identity[key] = h.get(field)
    rest = {k: v for k, v in h.items() if k not in {f for _, f in _IDENTITY}}
    hashed = True
    try:
        streams = voice.streams()
        cfg_streams = voice.cfg_streams()
    except FormatError as ex:
        hashed = False
        # an edit the binary streams cannot hold (validate() reports it): the project still keeps
        # every value as edited, so it can be fixed later; only the provenance hashes are lost
        log.warning('%s: saving the project without stream hashes: %s', voice.name, ex)
        streams = {n: b'' for n in voice.stream_order}
        cfg_streams = {n: b'' for n in voice.cfg_stream_order or ['VcHeader']} \
            if (voice.variants or voice.cfg_extra_streams) else None
    meta = {
        'format': FORMAT, 'format_version': FORMAT_VERSION,
        'identity': identity,
        'header': rest,
        'streams': {'vce': list(streams), 'cfg': list(cfg_streams) if cfg_streams else None},
        'root_mtime': {'vce': voice.root_mtime, 'cfg': voice.cfg_root_mtime},
        'provenance': {
            'source': voice.source_path,
            'saved_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),
            'tool': 'voiceforge %s' % getattr(_voiceforge, '__version__', 'dev'),
            'stream_sha1': {k: hashlib.sha1(b).hexdigest() for k, b in streams.items()} if hashed else {},
        },
        'summary': {k: v for k, v in voice.describe().items() if k not in ('streams', 'variants')},
    }
    _write_text(os.path.join(d, 'voice.json'), _json_compact(meta) + '\n')
    _write_bytes(os.path.join(d, 'phones.txt'), voice.phones.to_bytes())
    _write_text(os.path.join(d, 'trees.json'), _json_compact(voice.trees.to_json(voice.phones)) + '\n')
    _write_text(os.path.join(d, 'senones.csv'), _senones_csv(voice))
    inv = voice.inventory
    idir = os.path.join(d, 'inventory')
    os.makedirs(idir)
    _write_text(os.path.join(idir, 'header.json'), _json_compact({
        'sample_rate': inv.sample_rate, 'lpc_order': inv.lpc_order, 'fft_size': inv.fft_size,
        'fft_log2': inv.fft_log2, 'n_units': inv.n_units,
        'codebooks (informative)': {'lsf': [[c.n, c.dim] for c in inv.lsf_cb],
                                    'set_a': [[c.n, c.dim] for c in inv.exc_cb_a],
                                    'set_b': [[c.n, c.dim] for c in inv.exc_cb_b]}}) + '\n')
    np.savez(os.path.join(idir, 'codebooks.npz'), **inv_mod.codebook_arrays(inv))
    np.savez(os.path.join(idir, 'units.npz'), **inv_mod.unit_arrays(inv))
    _write_text(os.path.join(idir, 'units.csv'), _units_csv(voice))
    if voice.altunits is not None:
        _write_text(os.path.join(d, 'altunits.json'), _json_compact(voice.altunits.to_json(voice.phones)) + '\n')
    if voice.cdb is not None:
        _write_bytes(os.path.join(d, 'cdb.txt'), bytes(voice.cdb))
    plain = h.get('mode_guid') or hdr.NULL_GUID
    if cfg_streams is not None or voice.embedded_variants:
        cfg_diff = None
        if voice.cfg_header is not None:
            keys = set(voice.cfg_header) | set(h)
            cfg_diff = {k: voice.cfg_header.get(k) for k in sorted(keys)
                        if k != 'num_cfg' and voice.cfg_header.get(k) != h.get(k)}
        _write_text(os.path.join(d, 'variants.json'), _json_compact({
            'format': 'voiceforge-ms-variants',
            'cfg_header': cfg_diff,
            'variants': [_variant_to_json(v, plain) for v in voice.variants],
            'embedded_variants': [_variant_to_json(v, plain) for v in voice.embedded_variants],
        }) + '\n')
    for sub, extra in (('vce', voice.extra_streams), ('cfg', voice.cfg_extra_streams)):
        if extra:
            ed = os.path.join(d, 'extra', sub)
            os.makedirs(ed, exist_ok=True)
            for name, b in extra.items():
                _write_bytes(os.path.join(ed, _extra_name(name)), bytes(b))
    log.info('saved project %s (%s)', d, voice.name)
    return d


# --------------------------------------------------------------------------------------------
# load
# --------------------------------------------------------------------------------------------
def _load_senones(path: str) -> SenoneTable:
    try:
        with open(path, encoding='utf-8', newline='') as f:
            rows = list(csv.DictReader(f))
    except FileNotFoundError:
        raise FormatError('project file missing: %s' % path) from None
    recs = []
    for i, r in enumerate(rows, 2):
        try:
            raw = bytes.fromhex(r['name_raw_hex']) if r.get('name_raw_hex') else None
            recs.append(SenoneRecord(r['phone'], int(r['index']), float(r['dur_mean_ms']), float(r['dur_sd']),
                                     float(r['e1']), float(r['e2']), raw))
        except (KeyError, ValueError, TypeError) as ex:
            raise FormatError('%s line %d: %s' % (path, i, ex)) from None
    return SenoneTable(recs)


def _load_npz(path: str) -> Dict[str, np.ndarray]:
    try:
        with np.load(path, allow_pickle=False) as z:
            return {k: z[k] for k in z.files}
    except FileNotFoundError:
        raise FormatError('project file missing: %s' % path) from None
    except (OSError, ValueError) as ex:
        raise FormatError('%s: %s' % (path, ex)) from None


def load_project(directory: str) -> MSVoice:
    """Read a project folder back into an MSVoice."""
    d = os.fspath(directory)
    meta = _read_json(os.path.join(d, 'voice.json'))
    if meta.get('format') != FORMAT:
        raise FormatError('%s is not a VoiceForge MS voice project (format %r)' % (d, meta.get('format')))
    if int(meta.get('format_version', 0)) > FORMAT_VERSION:
        raise FormatError('%s uses project format %s; this VoiceForge reads up to %d'
                          % (d, meta.get('format_version'), FORMAT_VERSION))
    ident = meta.get('identity') or {}
    h = dict(meta.get('header') or {})
    for key, field in _IDENTITY:
        if key not in ident:
            continue
        v = ident[key]
        if field == 'mode_guid':
            v = str(v).strip().strip('{}').lower()
        elif field == 'gender':
            v = hdr.gender_code(v)
        h[field] = v
    header = hdr.default_vcheader(**h)
    pf = PhoneFile.parse(_read_bytes(os.path.join(d, 'phones.txt')))
    trees = TreeImage.from_json(_read_json(os.path.join(d, 'trees.json')), pf)
    senones = _load_senones(os.path.join(d, 'senones.csv'))
    ih = _read_json(os.path.join(d, 'inventory', 'header.json'))
    cb = _load_npz(os.path.join(d, 'inventory', 'codebooks.npz'))
    try:
        cb['header'] = np.array([ih['sample_rate'], ih['lpc_order'], ih['fft_size'], ih['fft_log2']], np.int32)
    except KeyError as ex:
        raise FormatError('inventory/header.json lacks %s' % ex) from None
    inventory = inv_mod.from_arrays(cb, _load_npz(os.path.join(d, 'inventory', 'units.npz')))
    ap = os.path.join(d, 'altunits.json')
    altunits = AltUnits.from_json(_read_json(ap), pf) if os.path.isfile(ap) else None
    cp = os.path.join(d, 'cdb.txt')
    cdb = _read_bytes(cp) if os.path.isfile(cp) else None
    order = meta.get('streams') or {}

    def extras(sub: str) -> Dict[str, bytes]:
        ed = os.path.join(d, 'extra', sub)
        if not os.path.isdir(ed):
            return {}
        found = {urllib.parse.unquote(f[:-4]): _read_bytes(os.path.join(ed, f))
                 for f in sorted(os.listdir(ed)) if f.endswith('.bin')}
        known = [n for n in (order.get(sub) or []) if n in found]
        return {n: found[n] for n in known + [n for n in found if n not in known]}

    voice = MSVoice(header, pf, trees, senones, inventory, altunits, cdb, extras('vce'),
                    cfg_extra_streams=extras('cfg'), source_path=None,
                    stream_order=list(order.get('vce') or []), cfg_stream_order=list(order.get('cfg') or []),
                    root_mtime=int((meta.get('root_mtime') or {}).get('vce') or 0),
                    cfg_root_mtime=int((meta.get('root_mtime') or {}).get('cfg') or 0))
    vp = os.path.join(d, 'variants.json')
    if os.path.isfile(vp):
        vj = _read_json(vp)
        plain = header['mode_guid']
        voice.variants = [_variant_from_json(v, plain) for v in vj.get('variants') or []]
        voice.embedded_variants = [_variant_from_json(v, plain) for v in vj.get('embedded_variants') or []]
        diff = vj.get('cfg_header')
        if diff is not None:
            ch = dict(header)
            for k, v in diff.items():
                if v is None:
                    ch.pop(k, None)
                else:
                    ch[k] = v
            ch['num_cfg'] = len(voice.variants)
            voice.cfg_header = ch
    log.info('loaded project %s (%s)', d, voice.name)
    return voice
