"""``MSVoice``: a whole Microsoft SAPI 4 voice (``.vce`` + optional companion ``.cfg``) as objects.

A ``.vce`` is a compound file with the streams (docs/formats/ms-*.md)::

    VcHeader   identity, pitch/rate calibration, wave format       -> header (dict, ms.header)
    PhoneFile  phone table                                         -> phones (cart.PhoneFile)
    TreeImage  CART decision trees (phone in context -> senone)    -> trees (cart.TreeImage)
    Senone     per-senone duration/energy statistics               -> senones (cart.SenoneTable)
    Inventory  acoustic units (unit k+1 = senone record k)         -> inventory (ms.inventory)
    AltUnits   optional canned phrase overrides (Sam)              -> altunits (cart.AltUnits)
    Cdb        tone codebook text, never read by the engine        -> cdb (bytes)
    CFG1..n    optional variants embedded in the .vce (FMT_V2)     -> embedded_variants
    anything else                                                  -> extra_streams (raw)

The companion ``.cfg`` (same folder, any name) holds a ``VcHeader`` (``cfg_header``; the inherited
defaults of its variants) and ``CFG1..CFGn`` (``variants``). Every stream is re-serialised from
these objects; for the stock voices the result equals the original streams byte for byte.

The engine finds voices by scanning the folder of the loaded msttssyn.dll for ``*.vce`` and
``*.cfg`` and selects them by mode GUID (ms-header 6). Paths must be ANSI-representable.
"""
from __future__ import annotations

import copy
import logging
import os
import re
import uuid
from typing import Dict, Iterable, List, Optional, Tuple, Union

from .. import cfb
from ..errors import FormatError, ValidationError
from . import cart, header as hdr, inventory as inv_mod
from .cart import AltUnits, PhoneFile, SenoneRecord, SenoneTable, TreeImage
from .inventory import Inventory

log = logging.getLogger('voiceforge.ms.voice')

__all__ = ['MSVoice', 'DEFAULT_STREAM_ORDER']

# stock files: Senone, VcHeader, TreeImage, PhoneFile, Cdb, Inventory, AltUnits (directory order)
DEFAULT_STREAM_ORDER = ('Senone', 'VcHeader', 'TreeImage', 'PhoneFile', 'Cdb', 'Inventory', 'AltUnits')
_ROLES = {n.upper(): n for n in DEFAULT_STREAM_ORDER}
_REQUIRED = ('VcHeader', 'PhoneFile', 'TreeImage', 'Senone', 'Inventory')
_CFG_RE = re.compile(r'^CFG(\d+)$', re.IGNORECASE)
# header fields that the .cfg header shares with the voice header (kept in sync by the setters)
_INHERITED = ('mfg_name', 'speaker', 'style', 'gender', 'age', 'base_pitch_hz', 'base_speed_wpm',
              'language_id', 'dialect', 'mode_guid')
# Senone dur_mean upper bound accepted by validate(): the real engine renders 3e6 ms and crashes
# (0xC0000005) at 1e7 ms; stock values are 25..410 ms. 60 s leaves a wide margin on both sides.
MAX_DUR_MEAN_MS = 60000

PathLike = Union[str, os.PathLike]


def _braced(g: str) -> str:
    return '{%s}' % str(g).upper()


def _plain_guid(g: str) -> str:
    try:
        return str(uuid.UUID(str(g).strip().strip('{}')))
    except ValueError:
        raise FormatError('bad GUID %r' % g) from None


def _split_cfgs(streams: Dict[str, bytes]) -> Tuple[List[dict], List[str], Dict[str, bytes]]:
    """CFG1..CFGn (contiguous, parseable) -> (variant dicts, their stream names, the rest)."""
    found = {}
    for name in streams:
        m = _CFG_RE.match(name)
        if m:
            found[int(m.group(1))] = name
    n = len(found)
    if not found or sorted(found) != list(range(1, n + 1)):
        return [], [], dict(streams)
    try:
        variants = [hdr.parse_cfg(streams[found[i]]) for i in range(1, n + 1)]
    except FormatError as ex:
        log.warning('CFG streams kept as raw streams: %s', ex)
        return [], [], dict(streams)
    names = [found[i] for i in range(1, n + 1)]
    rest = {k: v for k, v in streams.items() if k not in names}
    return variants, names, rest


def _ordered(order: Iterable[str], present: Dict[str, bytes], defaults: Iterable[str]) -> Dict[str, bytes]:
    """Streams in the remembered order (and spelling), then the missing defaults, then anything
    new. Stream names are case-insensitive, so the match ignores case."""
    up = {k.upper(): k for k in present}
    out: Dict[str, bytes] = {}
    done = set()
    for name in list(order) + list(defaults) + list(present):
        key = name.upper()
        if key in up and key not in done:
            out[name] = present[up[key]]
            done.add(key)
    return out


class MSVoice:
    """A Microsoft SAPI 4 voice. See the module docstring for the stream <-> attribute mapping.

    Convenience properties read and write the header (and, for inherited fields, the ``.cfg``
    header wherever it agreed with the voice header): ``name``, ``guid`` ('{...}'), ``gender``
    ('male'/'female'/'neutral'), ``age``, ``speaker``, ``style``, ``base_pitch_hz``,
    ``base_speed_wpm``, ``preference``, ``language_id``, ``dialect``."""

    def __init__(self, header: dict, phones: PhoneFile, trees: TreeImage, senones: SenoneTable,
                 inventory: Inventory, altunits: Optional[AltUnits] = None, cdb: Optional[bytes] = None,
                 extra_streams: Optional[Dict[str, bytes]] = None, cfg_header: Optional[dict] = None,
                 variants: Optional[List[dict]] = None, embedded_variants: Optional[List[dict]] = None,
                 cfg_extra_streams: Optional[Dict[str, bytes]] = None, source_path: Optional[str] = None,
                 stream_order: Optional[List[str]] = None, cfg_stream_order: Optional[List[str]] = None,
                 root_mtime: int = 0, cfg_root_mtime: int = 0):
        self.header = header
        self.phones = phones
        self.trees = trees
        self.senones = senones
        self.inventory = inventory
        self.altunits = altunits
        self.cdb = cdb                                    # None = no Cdb stream
        self.extra_streams = dict(extra_streams or {})
        self.cfg_header = cfg_header                      # None = derive from header when writing
        self.variants = list(variants or [])              # CFGn of the companion .cfg
        self.embedded_variants = list(embedded_variants or [])   # CFGn inside the .vce
        self.cfg_extra_streams = dict(cfg_extra_streams or {})
        self.source_path = source_path
        self.stream_order = list(stream_order or DEFAULT_STREAM_ORDER)
        self.cfg_stream_order = list(cfg_stream_order or [])
        self.root_mtime = root_mtime                      # FILETIME of the root entry (cosmetic)
        self.cfg_root_mtime = cfg_root_mtime
        self.removed_paths: List[str] = []                # stale files the last save() deleted

    # ------------------------------------------------------------------ loading
    @classmethod
    def from_streams(cls, streams: Dict[str, bytes], cfg_streams: Optional[Dict[str, bytes]] = None,
                     source_path: Optional[str] = None) -> 'MSVoice':
        """Build from {stream name: bytes} of the .vce (and of the .cfg)."""
        byname = {k.upper(): k for k in streams}
        missing = [n for n in _REQUIRED if n.upper() not in byname]
        if missing:
            raise FormatError('%s is not an MS voice: missing stream(s) %s' % (source_path or 'input', ', '.join(missing)))

        def get(n: str) -> bytes:
            return streams[byname[n.upper()]]
        try:
            header = hdr.parse_vcheader(get('VcHeader'))
            phones = PhoneFile.parse(get('PhoneFile'))
            trees = TreeImage.parse(get('TreeImage'), phones.n_base)
            senones = SenoneTable.parse(get('Senone'))
            inventory = inv_mod.parse(get('Inventory'))
            altunits = AltUnits.parse(get('AltUnits'), phones.n_base) if 'ALTUNITS' in byname else None
        except FormatError as ex:
            raise FormatError('%s: %s' % (source_path or 'voice', ex)) from None
        cdb = get('Cdb') if 'CDB' in byname else None
        rest = {k: v for k, v in streams.items() if k.upper() not in _ROLES}
        embedded, _, extra = _split_cfgs(rest)
        voice = cls(header, phones, trees, senones, inventory, altunits, cdb, extra,
                    embedded_variants=embedded, source_path=source_path, stream_order=list(streams))
        if cfg_streams is not None:
            cb = {k.upper(): k for k in cfg_streams}
            if 'VCHEADER' not in cb:
                raise FormatError('.cfg has no VcHeader stream')
            voice.cfg_header = hdr.parse_vcheader(cfg_streams[cb['VCHEADER']])
            rest = {k: v for k, v in cfg_streams.items() if k.upper() != 'VCHEADER'}
            voice.variants, _, voice.cfg_extra_streams = _split_cfgs(rest)
            voice.cfg_stream_order = list(cfg_streams)
        return voice

    @classmethod
    def load(cls, vce: PathLike, cfg: Union[PathLike, None, bool] = True) -> 'MSVoice':
        """Load a .vce; ``cfg=True`` also loads the same-stem .cfg if it exists, a path loads that
        file, None/False loads no variants."""
        vce = os.fspath(vce)
        try:
            cf = cfb.CompoundFile.open(vce)
        except FormatError as e:
            # the reader's message ('not an OLE compound file') means nothing to most users
            raise FormatError('%s is not a Microsoft SAPI 4 voice file (.vce): %s'
                              % (os.path.basename(vce), e)) from e
        cfg_path: Optional[str] = None
        if cfg is True:
            cand = os.path.splitext(vce)[0] + '.cfg'
            cfg_path = cand if os.path.isfile(cand) else None
        elif cfg:
            cfg_path = os.fspath(cfg)
        cfg_streams, cfg_mtime = None, 0
        if cfg_path:
            cc = cfb.CompoundFile.open(cfg_path)
            cfg_streams, cfg_mtime = cc.streams(), cc.root.mtime
        voice = cls.from_streams(cf.streams(), cfg_streams, source_path=vce)
        voice.root_mtime, voice.cfg_root_mtime = cf.root.mtime, cfg_mtime
        log.debug('loaded %s (%s variants)', vce, len(voice.variants))
        return voice

    @classmethod
    def stock(cls, name: str) -> 'MSVoice':
        """'sam' | 'mary' | 'mike' (aliases 'female', 'male') from the pack via voiceforge.paths."""
        from .. import paths
        return cls.load(paths.stock_ms_voice(name), cfg=True)

    # ------------------------------------------------------------------ identity properties
    def _set_field(self, field: str, value) -> None:
        old = self.header.get(field)
        if self.cfg_header is not None and field in _INHERITED and self.cfg_header.get(field) == old:
            self.cfg_header[field] = value
        self.header[field] = value

    @property
    def name(self) -> str:
        return self.header.get('mode_name', '')

    @name.setter
    def name(self, v: str) -> None:
        self.header['mode_name'] = v

    @property
    def guid(self) -> str:
        return _braced(self.header.get('mode_guid', hdr.NULL_GUID))

    @guid.setter
    def guid(self, v: str) -> None:
        self._set_field('mode_guid', _plain_guid(v))

    @property
    def gender(self) -> Union[str, int]:
        return hdr.gender_name(self.header.get('gender', 0))

    @gender.setter
    def gender(self, v: Union[str, int]) -> None:
        self._set_field('gender', hdr.gender_code(v))

    def _simple(field: str, doc: str):           # noqa: N805 - property factory
        def fget(self):
            return self.header.get(field)

        def fset(self, v):
            self._set_field(field, v if isinstance(v, str) else int(v))
        return property(fget, fset, doc=doc)

    age = _simple('age', 'TTSAGE value (30 = adult).')
    speaker = _simple('speaker', 'Speaker description.')
    style = _simple('style', 'Style description.')
    base_pitch_hz = _simple('base_pitch_hz', 'Default baseline F0 in Hz; the whole contour scales with it.')
    base_speed_wpm = _simple('base_speed_wpm', 'Natural rate in words/minute (calibrates rate requests).')
    language_id = _simple('language_id', 'LANGID (0x0409 = US English).')
    dialect = _simple('dialect', 'Dialect text.')
    del _simple

    @property
    def preference(self) -> int:
        return self.header.get('preference', 0)

    @preference.setter
    def preference(self, v: int) -> None:
        self.header['preference'] = int(v)

    # ------------------------------------------------------------------ serialisation
    def _cfg_header_effective(self) -> dict:
        if self.cfg_header is not None:
            h = dict(self.cfg_header)
        else:
            h = {k: v for k, v in self.header.items() if k != 'stream_size'}
            h['preference'] = 0
        h['format_guid'] = hdr.FMT_V2
        h['num_cfg'] = len(self.variants)
        return h

    def streams(self) -> Dict[str, bytes]:
        """The .vce streams serialised from the object model, in the original order and names.

        Derived fields: for FMT_V2 headers ``num_cfg`` is the number of embedded variants."""
        h = dict(self.header)
        if (h.get('format_guid') or '').lower() == hdr.FMT_V2:
            h['num_cfg'] = len(self.embedded_variants)
        present: Dict[str, bytes] = {
            'VcHeader': hdr.build_vcheader(h),
            'PhoneFile': self.phones.to_bytes(),
            'TreeImage': self.trees.to_bytes(),
            'Senone': self.senones.to_bytes(),
            'Inventory': inv_mod.serialize(self.inventory),
        }
        if self.altunits is not None:
            present['AltUnits'] = self.altunits.to_bytes()
        if self.cdb is not None:
            present['Cdb'] = bytes(self.cdb)
        cfg_names = ['CFG%d' % (i + 1) for i in range(len(self.embedded_variants))]
        for n, v in zip(cfg_names, self.embedded_variants):
            present[n] = hdr.build_cfg(v)
        for n, b in self.extra_streams.items():
            if n.upper() in {p.upper() for p in present}:
                raise FormatError('extra stream %r collides with a modelled stream' % n)
            present[n] = bytes(b)
        order = [n for n in self.stream_order if not _CFG_RE.match(n) or n.upper() in {c.upper() for c in cfg_names}]
        return _ordered(order, present, list(DEFAULT_STREAM_ORDER) + cfg_names)

    def cfg_streams(self) -> Optional[Dict[str, bytes]]:
        """The .cfg streams (VcHeader + CFG1..n), or None when the voice has no variants.

        The .cfg VcHeader is ``cfg_header`` (or, when that is None, a copy of the voice header
        with preference 0), always FMT_V2 with ``num_cfg`` = number of variants: its fields are the
        defaults every variant inherits (MergeCfg uses the header of the file holding the CFG)."""
        if not self.variants and not self.cfg_extra_streams:
            return None
        present = {'VcHeader': hdr.build_vcheader(self._cfg_header_effective())}
        cfg_names = ['CFG%d' % (i + 1) for i in range(len(self.variants))]
        for n, v in zip(cfg_names, self.variants):
            present[n] = hdr.build_cfg(v)
        present.update({k: bytes(v) for k, v in self.cfg_extra_streams.items()})
        order = [n for n in self.cfg_stream_order if not _CFG_RE.match(n) or n.upper() in {c.upper() for c in cfg_names}]
        return _ordered(order, present, ['VcHeader'] + cfg_names)

    def to_vce_bytes(self) -> bytes:
        return cfb.write_compound(self.streams(), root_mtime=self.root_mtime)

    def to_cfg_bytes(self) -> Optional[bytes]:
        """The .cfg file, or None when there are no variants."""
        s = self.cfg_streams()
        return None if s is None else cfb.write_compound(s, root_mtime=self.cfg_root_mtime)

    def save(self, vce_path: PathLike, cfg_path: Union[PathLike, None, bool] = True,
             check: bool = True) -> List[str]:
        """Write the .vce (and the .cfg: ``True`` = same stem, a path, or None/False = none).

        With ``check`` a voice with validation errors is refused (ValidationError). Returns the
        written paths. Files are written atomically.

        With ``cfg_path=True`` the same-stem .cfg is managed too: when the voice has no variants
        (e.g. the last one was removed) an existing same-stem .cfg whose variants all bind to this
        voice's mode GUID is deleted, since the engine would otherwise keep listing them and the
        next load would bring them back. Its path is put in ``self.removed_paths`` and logged. A
        .cfg holding anything else is left alone (with a warning)."""
        if check:
            errs = self.validate(strict=False)
            if errs:
                raise ValidationError('voice %r has %d validation error(s): %s' % (self.name, len(errs), errs[0]), errs)
        vce_path = os.fspath(vce_path)
        if hdr.ansi_problem(os.path.abspath(vce_path)):
            log.warning('%s is not representable in the ANSI code page: the engine (FindFirstFileA) '
                        'will not find it', vce_path)
        written: List[str] = []
        self.removed_paths = []
        cfg_streams = self.cfg_streams()
        same_stem = os.path.splitext(vce_path)[0] + '.cfg'
        manage_cfg = cfg_path is True
        if cfg_path is True:
            cfg_path = same_stem if cfg_streams is not None else None
        if cfg_path and cfg_streams is None:
            raise ValidationError('voice %r has no variants to write to %s' % (self.name, cfg_path))
        os.makedirs(os.path.dirname(os.path.abspath(vce_path)), exist_ok=True)
        cfb.write_compound(self.streams(), vce_path, root_mtime=self.root_mtime)
        written.append(vce_path)
        if cfg_path:
            cfg_path = os.fspath(cfg_path)
            cfb.write_compound(cfg_streams, cfg_path, root_mtime=self.cfg_root_mtime)
            written.append(cfg_path)
        elif cfg_streams is None and os.path.isfile(same_stem):
            if manage_cfg and self._cfg_file_is_own(same_stem):
                os.remove(same_stem)
                self.removed_paths.append(same_stem)
                log.warning('removed %s: its variants belonged to this voice, which now has none', same_stem)
            else:
                log.warning('%s exists next to the new .vce but this voice has no variants; it was left '
                            'alone (the engine still reads it)', same_stem)
        self.source_path = vce_path
        return written

    def _cfg_file_is_own(self, path: str) -> bool:
        """True if the .cfg at ``path`` holds only a VcHeader and CFGn variants that all bind to
        this voice's mode GUID (so it is a stale companion of this voice, safe to delete)."""
        try:
            streams = cfb.CompoundFile.open(path).streams()
        except (FormatError, OSError, ValueError):
            return False
        mine = (self.header.get('mode_guid') or hdr.NULL_GUID).lower()
        if mine == hdr.NULL_GUID:
            return False
        header_name = None
        cfgs = []
        for name in streams:
            if name.upper() == 'VCHEADER':
                header_name = name
            elif _CFG_RE.match(name):
                cfgs.append(name)
            else:
                return False                     # an unknown stream: not ours to delete
        if header_name is None:
            return False
        try:
            binds = [(hdr.parse_cfg(streams[n]).get('mode_guid') or '').lower() for n in cfgs]
            if not cfgs:
                binds = [(hdr.parse_vcheader(streams[header_name]).get('mode_guid') or '').lower()]
        except FormatError:
            return False
        return all(g == mine for g in binds)

    # ------------------------------------------------------------------ validation
    def validate(self, strict: bool = True) -> List[str]:
        """Every per-stream and cross-stream check. Messages start with 'error:' (the engine would
        reject, crash or misbehave) or 'warning:'; ``strict=False`` returns only the errors."""
        pf, tree, inv = self.phones, self.trees, self.inventory
        M: List[str] = []
        checks = [lambda: hdr.validate_vcheader(self.header), pf.validate, lambda: tree.validate(pf),
                  lambda: inv_mod.validate(inv)]
        # the cross-stream checks index the trees by phone: only run them on a well-formed image
        # (TreeImage.validate has already reported the shape problem otherwise)
        if self._tree_shape_ok():
            checks += [self._check_senones, self._check_frontend_phones, self._check_units]
        checks.append(self._check_variants)
        for chk in checks:
            try:
                M += chk()
            except Exception as ex:       # noqa: BLE001 - validate() reports, it never raises
                log.debug('validation check failed', exc_info=True)
                M.append('error: validation stopped on malformed data (%s: %s)' % (type(ex).__name__, ex))
        rate = self.header.get('wfx_samples_per_sec')
        if rate != inv.sample_rate:
            M.append('error: VcHeader sample rate %s != Inventory sample rate %d' % (rate, inv.sample_rate))
        g = (self.header.get('mode_guid') or '').lower()
        if g in hdr.STOCK_MODES and hdr.STOCK_MODES[g] != self.name:
            M.append('warning: mode GUID %s belongs to the stock mode %r: give the voice a fresh GUID '
                     '(clone()) or the engine selects whichever file it scans first' % (self.guid, hdr.STOCK_MODES[g]))
        if not strict:
            M = [m for m in M if m.startswith('error')]
        return M

    def check(self) -> None:
        """Raise ValidationError if :meth:`validate` reports errors."""
        errs = self.validate(strict=False)
        if errs:
            raise ValidationError('voice %r is invalid: %s' % (self.name, errs[0]), errs)

    def _tree_shape_ok(self) -> bool:
        """One tree slot per image phone and nph + 1 offsets (when the image has trees)."""
        t = self.trees
        if t.fea is None:
            return True
        return len(t.trees) == t.nph and len(t.offsets) == t.nph + 1

    def _check_senones(self) -> List[str]:
        pf, tree = self.phones, self.trees
        E: List[str] = []
        if tree.fea is None:
            return E
        counts: Dict[str, List[int]] = {}
        for r in self.senones.records:
            counts.setdefault(r.phone, []).append(r.index)
            vals = (r.dur_mean, r.dur_sd, r.e1, r.e2)
            if any(v != v or abs(v) == float('inf') for v in vals):
                E.append('error: Senone %s[%d] has NaN/inf statistics' % (r.phone, r.index))
            elif r.dur_mean < 0:
                E.append('error: Senone %s[%d] has a negative dur_mean (%.3g ms): the engine crashes '
                         '(access violation)' % (r.phone, r.index, r.dur_mean))
            elif r.dur_mean > MAX_DUR_MEAN_MS:
                E.append('error: Senone %s[%d] dur_mean %.3g ms is above %d ms (the engine crashes on huge '
                         'durations)' % (r.phone, r.index, r.dur_mean, MAX_DUR_MEAN_MS))
            elif r.dur_mean == 0:
                E.append('warning: Senone %s[%d] has dur_mean 0 ms (the segment is skipped)' % (r.phone, r.index))
        for nm in counts:
            p = pf.index(nm)
            if not 0 <= p < pf.n_base:
                E.append('error: Senone records for %r, which is not a PhoneFile base phone' % nm)
        total = tree.offsets[-1] - tree.offsets[0] if tree.offsets else 0
        if len(self.senones.records) != total:
            E.append('error: Senone has %d records, the trees have %d senones' % (len(self.senones.records), total))
        for p in range(min(pf.n_base, tree.nph)):
            nm = pf.names[p]
            k = tree.n_senones(p)
            got = sorted(counts.get(nm, []))
            if got != list(range(1, k + 1)):
                E.append('error: phone %s has %d tree senones but Senone indices %s (need 1..%d exactly once)'
                         % (nm, k, _short(got), k))
        return E

    def _check_frontend_phones(self) -> List[str]:
        pf, tree = self.phones, self.trees
        E: List[str] = []
        for nm in cart.FRONTEND_PHONES:
            if nm == 'SIL':
                continue
            p = pf.index(nm)
            if p < 0 or p >= pf.n_base:
                E.append('error: the engine front end can emit %s but the PhoneFile has no such base phone' % nm)
            elif tree.n_senones(p) < 1 or p >= len(tree.trees) or not tree.trees[p] or not tree.trees[p][0].nodes:
                E.append('error: %s has no tree / no leaf: the segment gets senone -1 and the engine reads '
                         'outside the Senone table (crash)' % nm)
        for p in range(min(pf.n_base, tree.nph)):
            nm = pf.names[p] or ''
            if nm in cart.FRONTEND_PHONES or cart.is_silence_like(nm):
                continue
            if tree.n_senones(p) < 1:
                E.append('warning: phone %s has no tree; it must never be emitted (AltUnits replacements)' % nm)
        return E

    def _check_units(self) -> List[str]:
        tree, inv = self.trees, self.inventory
        E: List[str] = []
        if tree.n_units > inv_mod.MAX_UNITS:
            E.append('error: the trees address %d units; unit numbers are signed 16-bit' % tree.n_units)
        if inv.n_units < tree.n_units:
            E.append('error: the trees address units 1..%d but the Inventory has only %d' % (tree.n_units, inv.n_units))
        # the unit numbers the engine actually computes: offsets[p] - nBase + local + 1 (0x636874b1)
        nb = self.phones.n_base
        ranges = [(p, tree.unit_range(p, nb)) for p in range(min(nb, tree.nph))]
        ranges = [(p, r) for p, r in ranges if r is not None]
        if ranges:
            lo = min(ranges, key=lambda x: x[1][0])
            hi = max(ranges, key=lambda x: x[1][1])
            if lo[1][0] < 1:
                E.append('error: phone %s maps to unit %d (offsets[p] - %d + 1): tree units must be >= 1'
                         % (self.phones.names[lo[0]], lo[1][0], nb))
            if hi[1][1] > inv.n_units:
                E.append('error: phone %s maps to unit %d (offsets[p] - %d + senone), past the last Inventory '
                         'unit %d (TreeImage offsets shifted?); the engine reads outside the Inventory'
                         % (self.phones.names[hi[0]], hi[1][1], nb, inv.n_units))
            elif hi[1][1] > inv_mod.MAX_UNITS:
                E.append('error: phone %s maps to unit %d; unit numbers are signed 16-bit'
                         % (self.phones.names[hi[0]], hi[1][1]))
            elif hi[1][1] > tree.n_units:
                E.append('warning: the trees reach unit %d but n_units is %d: AltUnits forced units above '
                         'n_units collide with tree units' % (hi[1][1], tree.n_units))
        forced = set(self.altunits.forced_units()) if self.altunits else set()
        if self.altunits is not None:
            E += self.altunits.validate(self.phones, tree.n_units)
            for u in sorted(forced):
                if u > tree.n_units and (u > inv.n_units or inv.units[u] is None):
                    E.append('error: AltUnits forces unit %d, which the Inventory does not hold' % u)
        extra = [u for u in range(tree.n_units + 1, inv.n_units + 1) if u not in forced]
        if extra:
            E.append('warning: %d Inventory units above the trees are not referenced by AltUnits (%s)'
                     % (len(extra), _short(extra)))
        return E

    def _check_variants(self) -> List[str]:
        E: List[str] = []
        base = self.header.get('mode_guid') or hdr.NULL_GUID
        guids: Dict[str, str] = {base.lower(): 'the voice'}
        names = {self.name: 'the voice'}
        for where, lst in (('.cfg', self.variants), ('.vce', self.embedded_variants)):
            for i, v in enumerate(lst, 1):
                w = 'variant %r (%s CFG%d)' % (v.get('mode_name'), where, i)
                E += hdr.validate_cfg(v, base, where=w)
                g = (v.get('new_mode_guid') or hdr.NULL_GUID).lower()
                if g != hdr.NULL_GUID:
                    if g in guids:
                        E.append('error: %s reuses the mode GUID of %s' % (w, guids[g]))
                    guids[g] = w
                    if g in hdr.STOCK_MODES and hdr.STOCK_MODES[g] != v.get('mode_name'):
                        E.append('warning: %s uses the GUID of the stock mode %r' % (w, hdr.STOCK_MODES[g]))
                nm = v.get('mode_name')
                if nm and g != hdr.NULL_GUID:
                    if nm in names:
                        E.append('warning: %s has the same name as %s' % (w, names[nm]))
                    names[nm] = w
        if self.embedded_variants and (self.header.get('format_guid') or '').lower() != hdr.FMT_V2:
            E.append('warning: embedded CFG streams are ignored unless the VcHeader format is FMT_V2')
        if self.variants:
            ch = self._cfg_header_effective()
            if ch.get('wfx_samples_per_sec') != self.inventory.sample_rate:
                E.append('error: the .cfg VcHeader sample rate %s != Inventory %d (variants use the .cfg wave format)'
                         % (ch.get('wfx_samples_per_sec'), self.inventory.sample_rate))
            for m in hdr.validate_vcheader(dict(ch, mode_name=ch.get('mode_name') or 'cfg'), where='.cfg VcHeader'):
                if 'mode GUID' not in m:
                    E.append(m)
        return E

    # ------------------------------------------------------------------ cloning and variants
    def clone(self, name: Optional[str] = None, new_guid: bool = True) -> 'MSVoice':
        """Deep copy. ``new_guid``: fresh mode GUID, variants rebased onto it with fresh GUIDs
        of their own (hidden NULL-GUID variants stay hidden) and preference reset to 0 so the
        clone does not take PREFERRED from a stock voice. ``name``: new mode name; variant names
        containing the old voice name (or the .cfg header name) get the new one, the others are
        prefixed with it."""
        v = copy.deepcopy(self)
        v.source_path = None
        if new_guid:
            old = (self.header.get('mode_guid') or '').lower()
            g = hdr.new_guid()
            v.guid = g
            for var in v.variants + v.embedded_variants:
                if (var.get('mode_guid') or '').lower() == old:
                    var['mode_guid'] = g
                if (var.get('new_mode_guid') or hdr.NULL_GUID).lower() != hdr.NULL_GUID:
                    var['new_mode_guid'] = hdr.new_guid()
            v.preference = 0
        if name:
            olds = [o for o in (self.name, (self.cfg_header or {}).get('mode_name')) if o]
            v.name = name
            if v.cfg_header is not None and v.cfg_header.get('mode_name') == self.name:
                v.cfg_header['mode_name'] = name
            for var in v.variants + v.embedded_variants:
                vn = var.get('mode_name') or ''
                hit = next((o for o in olds if o in vn), None)
                var['mode_name'] = vn.replace(hit, name) if hit else ('%s %s' % (name, vn)).strip()
        return v

    def variant(self, key: str) -> dict:
        """A variant by name or by its mode GUID (with or without braces)."""
        k = key.strip()
        for var in self.variants + self.embedded_variants:
            if var.get('mode_name') == k:
                return var
        try:
            g = _plain_guid(k)
        except FormatError:
            g = None
        for var in self.variants + self.embedded_variants:
            if g and (var.get('new_mode_guid') or '').lower() == g:
                return var
        raise KeyError('no variant %r' % key)

    def add_variant(self, name: str, effects: Iterable[dict] = (), chr_tag: str = '',
                    guid: Optional[str] = None, hidden: bool = False, embedded: bool = False,
                    **overrides) -> dict:
        """Append a variant bound to this voice (``effects`` from :func:`header.effect`).
        ``hidden`` gives it a NULL GUID (usable only through ``chr_tag``); otherwise ``guid`` or a
        fresh one. ``overrides``: CFG fields such as base_pitch_hz=100, base_speed_wpm=130.
        ``embedded`` stores it inside the .vce instead of the .cfg."""
        g = None if hidden else (_plain_guid(guid) if guid else hdr.new_guid())
        d = hdr.make_cfg(self.header['mode_guid'], g, name, effects, chr_tag, **overrides)
        (self.embedded_variants if embedded else self.variants).append(d)
        return d

    # ------------------------------------------------------------------ phones and units
    def phone_names(self) -> List[str]:
        """Base phones in PhoneFile order."""
        return [e.name for e in self.phones.entries if e.type == 0]

    def unit_for(self, phone: str, left: str, right: str, wp: str = '') -> int:
        """Inventory unit the engine plays for ``phone`` between ``left`` and ``right`` (engine name
        rewrites DX->T, AW0->AW1, ... applied; wp '' / 'b' / 'e' / 's'). AltUnits not applied."""
        p, l_, r = cart.rewrite_names([phone, left, right])
        return cart.unit_id(self.phones, self.trees, p, l_, r, wp or 0)

    def phones_to_units(self, tokens: Iterable[str], use_altunits: bool = True) -> List[dict]:
        """The engine's segment pipeline on phone tokens ('#' = word boundary)."""
        return cart.phones_to_units(self.phones, self.trees, self.senones, self.altunits, list(tokens), use_altunits)

    def unit_phone(self, unit_id: int) -> Optional[Tuple[str, int]]:
        """(phone, 0-based local senone) of a tree unit, None for 0 and for AltUnits-only units."""
        pf, tree = self.phones, self.trees
        for p in range(min(pf.n_base, tree.nph)):
            lo = tree.offsets[p] - pf.n_base + 1
            if lo <= unit_id < lo + tree.n_senones(p):
                return pf.names[p], unit_id - lo
        return None

    def senone_of(self, unit_id: int) -> Optional[SenoneRecord]:
        """The Senone record (duration/energy statistics) of a tree unit."""
        ph = self.unit_phone(unit_id)
        return self.senones.get(ph[0], ph[1]) if ph else None

    def unit_label(self, unit_id: int) -> str:
        """'SIL' for 0, 'AA1[12]' (phone + 1-based senone index) for tree units, 'HH@alt1' for
        units forced by AltUnits entry 1, 'unit3400' otherwise."""
        if not 0 <= unit_id <= max(self.inventory.n_units, self.trees.n_units):
            raise KeyError('unit %d does not exist' % unit_id)
        if unit_id == 0:
            return 'SIL'
        ph = self.unit_phone(unit_id)
        if ph:
            return '%s[%d]' % (ph[0], ph[1] + 1)
        if self.altunits is not None:
            names = self.phones.names
            for k, _, e in self.altunits.entries():
                lo, _hi = e.covered_range()
                ri = 0
                for i, c in enumerate(e.units):
                    pos = lo + i
                    phone = names[e.pattern[pos]] if pos < len(e.pattern) else '?'
                    if c & 0x8000:
                        phone = names[e.repl[ri]] if ri < len(e.repl) else phone
                        ri += 1
                    if c & 0x1FFF == unit_id:
                        return '%s@alt%d' % (phone, k)
        return 'unit%d' % unit_id

    # ------------------------------------------------------------------ summary
    def describe(self) -> dict:
        """JSON-able summary of the voice."""
        s = inv_mod.summary(self.inventory)
        fmt = (self.header.get('format_guid') or '').lower()
        try:
            sizes: Dict[str, int] = {k: len(b) for k, b in self.streams().items()}
        except FormatError as ex:              # an invalid edit; validate() names the problem
            log.debug('describe: streams not serialisable: %s', ex)
            sizes = {}

        def var(v: dict, where: str) -> dict:
            g = (v.get('new_mode_guid') or hdr.NULL_GUID).lower()
            return dict(name=v.get('mode_name'), guid=None if g == hdr.NULL_GUID else _braced(g),
                        hidden=g == hdr.NULL_GUID, chr_tag=v.get('chr_tag') or '', where=where,
                        effects=[hdr.describe_effect(e) for e in (v.get('effects') or [])],
                        overrides={k: v[k] for k in ('base_pitch_hz', 'base_speed_wpm', 'gender', 'age')
                                   if v.get(k) not in (None, 0xFFFF)})
        return {
            'name': self.name, 'guid': self.guid, 'gender': self.gender, 'age': self.age,
            'speaker': self.speaker, 'style': self.style, 'base_pitch_hz': self.base_pitch_hz,
            'base_speed_wpm': self.base_speed_wpm, 'preference': self.preference,
            'language_id': self.language_id, 'dialect': self.dialect,
            'format': {hdr.FMT_V1: 'FMT_V1', hdr.FMT_V1B: 'FMT_V1B', hdr.FMT_V2: 'FMT_V2'}.get(fmt, 'unknown'),
            'sample_rate': self.inventory.sample_rate,
            'phones': len(self.phone_names()), 'senones': len(self.senones.records),
            'tree_nodes': self.trees.total_nodes(), 'question_rows': len(self.trees.rows),
            'units': self.inventory.n_units, 'frames': s.get('frames', {}).get('total', 0),
            'seconds_of_speech': round(s.get('total_seconds', 0.0), 2),
            'altunits': len(list(self.altunits.entries())) if self.altunits else 0,
            'variants': [var(v, '.cfg') for v in self.variants] + [var(v, '.vce') for v in self.embedded_variants],
            'streams': sizes,
            'source_path': self.source_path,
        }

    def __repr__(self) -> str:
        return '<MSVoice %r %s, %d units, %d variants>' % (self.name, self.guid, self.inventory.n_units,
                                                           len(self.variants) + len(self.embedded_variants))


def _short(xs: List[int], n: int = 8) -> str:
    return '[%s%s]' % (', '.join(map(str, xs[:n])), ', ...' if len(xs) > n else '')
