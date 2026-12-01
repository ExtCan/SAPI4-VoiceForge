"""``PhoneFile``, ``TreeImage``, ``Senone`` and ``AltUnits``: from phone sequences to Inventory units.

Spec: ``docs/formats/ms-cart.md``. Engine: msttssyn.dll 4.0.4.2512 (``.\\libsrc\\cart.cpp``).

Pipeline reproduced here (each step verified against the DLL by exhaustive lookups and by
running the engine's own functions on 3 x 415 phrases)::

    0x636876b2  name rewrite in place: DX->T, AW0->AW1, AY0->AY1, EY0->EY1, OY0->OY1
    0x63687751  segments: phone id, left/right context, word position;
                senone = Tree_Lookup(tree, phone, left, right, wp, 0)        (0x63674184)
    0x63686614  AltUnits phrase overrides (match 0x63685c20, choose 0x636882fc, apply 0x63685d72)
    0x636871a4  unit = SIL ? 0 : forced > nUnits ? forced : offsets[p] - nBase + senone + 1
                dur = rate * Senone.dur_mean * factor / 1000;  amp = sqrt(exp(e1 - e2))

Streams:

* ``PhoneFile``: ASCII lines ``NAME type nstates base id`` + CRLF (loader 0x6367f73d, sscanf
  "%s%d%d%d%d"). Type 0 entries are the base phones (nBase).
* ``TreeImage``: big-endian binary CART image (loader 0x63673312): feature classes, question rows
  (bit masks over word position, left and right phone), one decision tree per phone.
* ``Senone``: one 28-byte record per tree leaf ``{char phone[8]; int32 index (1-based);
  float32 dur_mean_ms, dur_sd, e1, e2}`` (reader 0x63685608).
* ``AltUnits`` (Sam only): canned phrase overrides that force specific units.

Constraints added from the review of the prototype: every phone the front end can emit (other
than exactly ``SIL``) needs a tree with at least one leaf and Senone records (a tree-less phone
gets senone -1 and an out-of-bounds Senone read); the declared node/short totals only have to be
>= the real totals; AltUnits unit ids are 13-bit and only honoured when > nUnits; writers never
emit PhoneFile type -2 (multi-state phones).
"""
from __future__ import annotations

import logging
import math
import re
import struct
from typing import Dict, Iterable, Iterator, List, Optional, Sequence, Tuple, Union

import numpy as np

from ..errors import FormatError

log = logging.getLogger('voiceforge.ms.cart')

__all__ = [
    'PhoneEntry', 'PhoneFile', 'SenoneRecord', 'SenoneTable', 'Feature', 'FeatureSet', 'Node', 'Tree',
    'TreeImage', 'AltEntry', 'AltUnits', 'lookup', 'unit_id', 'unit_number', 'unit_map',
    'rewrite_names', 'phones_to_units', 'build_phonefile', 'build_decision_list_tree',
    'build_trivial_tree', 'build_senones', 'ENGINE_NAME_REWRITES', 'FRONTEND_PHONES',
    'ARPABET_SET', 'WP_CHAR_TO_BIT', 'is_silence_like',
]

# word-position argument of Tree_Lookup (0x63674184) -> mask bit
WP_CHAR_TO_BIT = {'b': 1, 'B': 1, 'e': 2, 'E': 2, 's': 4, 'S': 4, 0: 8, '0': 8, '': 8, None: 8,
                  'i': 8, 'I': 8}
WP_BIT_NAMES = {1: 'B', 2: 'E', 4: 'S', 8: 'I'}     # begin / end / single-phone word / internal

ENGINE_NAME_REWRITES = {'DX': 'T', 'AW0': 'AW1', 'AY0': 'AY1', 'EY0': 'EY1', 'OY0': 'OY1'}

# The phones the engine front end can hand to the CART stage: Sam's base phone set (which works
# for any text) without +NOISE+. Every voice needs a tree + Senone records for each of them except
# SIL (unit 0). AW0 / AY0 / EY0 / OY0 / DX never reach the trees (rewritten above).
FRONTEND_PHONES = tuple(
    'B CH D DH F G HH JH K L M N NG P R S SH SIL T TH V W Y Z ZH '
    'AA1 AE1 AH1 AO1 AW1 AY1 EH1 ER1 EY1 IH1 IY1 OW1 OY1 UH1 UW1 '
    'AA0 AE0 AH0 AO0 EH0 ER0 IH0 IY0 OW0 UH0 UW0'.split())

ARPABET_SET = tuple(('+NOISE+ B CH D DH F G HH JH K L M N NG P R S SH SIL T TH V W Y Z ZH '
                     'AA1 AE1 AH1 AO1 AW1 AY1 EH1 ER1 EY1 IH1 IY1 OW1 OY1 UH1 UW1 '
                     'AA0 AE0 AH0 AO0 AW0 AY0 EH0 ER0 EY0 IH0 IY0 OW0 OY0 UH0 UW0').split())
_DIPHTHONGS = {'AW', 'AY', 'EY', 'OY'}
_BOUNDARY = ('#', '\\')
MAX_BASE_PHONES = 150        # per-phone Senone table pointers at voice+4 .. voice+0x25b


def _is_boundary(rec) -> bool:
    """Front-end records starting with '#' or a backslash (word boundaries, '\\Wrd=12\\' tags) are
    boundaries, not segments (ms-cart 4.6, 0x63687751)."""
    return isinstance(rec, str) and rec[:1] in _BOUNDARY


def is_silence_like(name: str) -> bool:
    """Names the lookup turns into the SIL context: '+...' or 'SIL...' (any case)."""
    return name.startswith('+') or name[:3].upper() == 'SIL'


# =============================================================================================
#  binary helpers
# =============================================================================================
class _Rd:
    """Cursor over bytes (TreeImage is big-endian: the loader byte-swaps every integer)."""

    def __init__(self, data: bytes, endian: str = '>'):
        self.d, self.p, self.e = data, 0, endian

    def _need(self, n: int) -> None:
        if self.p + n > len(self.d):
            raise FormatError('truncated at byte %d' % self.p)

    def i32(self) -> int:
        self._need(4)
        v = struct.unpack_from(self.e + 'i', self.d, self.p)[0]
        self.p += 4
        return v

    def u32(self) -> int:
        return self.i32() & 0xFFFFFFFF

    def i16(self) -> int:
        self._need(2)
        v = struct.unpack_from(self.e + 'h', self.d, self.p)[0]
        self.p += 2
        return v

    def u8(self) -> int:
        self._need(1)
        v = self.d[self.p]
        self.p += 1
        return v

    def raw(self, n: int) -> bytes:
        self._need(n)
        v = self.d[self.p:self.p + n]
        self.p += n
        return v

    def cstr(self) -> str:
        e = self.d.find(b'\0', self.p)
        if e < 0:
            raise FormatError('unterminated string at byte %d' % self.p)
        v = self.d[self.p:e]
        self.p = e + 1
        return v.decode('latin-1')


class _Wr:
    def __init__(self, endian: str = '>'):
        self.b = bytearray()
        self.e = endian

    def i32(self, v: int) -> None:
        if v > 0x7FFFFFFF:
            v -= 1 << 32
        self.b += struct.pack(self.e + 'i', v)

    def i16(self, v: int) -> None:
        if v > 0x7FFF:
            v -= 1 << 16
        self.b += struct.pack(self.e + 'h', v)

    def u8(self, v: int) -> None:
        self.b.append(v & 0xFF)

    def raw(self, b: bytes) -> None:
        self.b += b

    def cstr(self, s: str) -> None:
        self.b += s.encode('latin-1') + b'\0'


# =============================================================================================
#  PhoneFile
# =============================================================================================
Layout = Tuple[int, int, int, int, int]
_DEFAULT_LAYOUT: Layout = (14, 15, 20, 25, 30)


class PhoneEntry:
    """One PhoneFile line ``NAME type nstates base id`` (sscanf at 0x6367f858).

    type     0 = base phone, counted in nBase (table+0x28); -2 = multi-state phone that the loader
             expands into NAME(1)..NAME(n-1) - never written by VoiceForge.
    nstates  ignored unless type == -2 (stock: 0 consonants/silence, 1 vowels, 2 diphthongs).
    base     base phone id (== id for a base phone; one byte).
    id       array index; must equal the line number.
    layout   column layout of this line when it differs from the file's (None = file layout).
    """
    __slots__ = ('name', 'type', 'nstates', 'base', 'id', 'layout', 'raw')

    def __init__(self, name: str, type: int = 0, nstates: int = 0, base: Optional[int] = None,
                 id: Optional[int] = None, layout: Optional[Layout] = None, raw: Optional[str] = None):
        self.name, self.type, self.nstates = name, type, nstates
        self.base = base if base is not None else id
        self.id = id
        self.layout = layout
        self.raw = raw          # only for lines that no column layout reproduces (never in stock)

    def fields(self) -> tuple:
        return (self.name, self.type, self.nstates, self.base, self.id)

    def to_dict(self) -> dict:
        d = dict(name=self.name, type=self.type, nstates=self.nstates, base=self.base, id=self.id)
        if self.layout is not None:
            d['layout'] = list(self.layout)
        return d


def _format_line(fields: tuple, layout: Layout) -> str:
    """Name left-justified to column layout[0], numbers right-aligned to end columns layout[1:]."""
    name, *nums = fields
    w0, *ends = layout
    s = name.ljust(w0) if len(name) < w0 else name + ' '
    for v, end in zip(nums, ends):
        t = str(v)
        s += ' ' * max(0 if s.endswith(' ') else 1, end - len(s) - len(t)) + t
    return s


def _line_layout(line: str) -> Optional[Layout]:
    toks = list(re.finditer(r'\S+', line))
    if len(toks) != 5:
        return None
    return (toks[1].start(),) + tuple(m.end() for m in toks[1:])


class PhoneFile:
    """The phone table. ``layout`` = (start column of field 2, end columns of fields 2..5)."""

    def __init__(self, entries: Iterable[PhoneEntry], layout: Layout = _DEFAULT_LAYOUT,
                 trailer: bytes = b''):
        self.entries = list(entries)
        self.layout = tuple(layout)
        self.trailer = trailer          # text after the last CRLF; the loader ignores it

    # -- engine view ----------------------------------------------------------------------
    @property
    def names(self) -> List[Optional[str]]:
        out: List[Optional[str]] = [None] * (max(e.id for e in self.entries) + 1 if self.entries else 0)
        for e in self.entries:
            out[e.id] = e.name
        return out

    @property
    def n_base(self) -> int:
        """table+0x28: number of type-0 entries (the phone count of trees, Senone, AltUnits)."""
        return sum(1 for e in self.entries if e.type == 0)

    def index(self, name: str) -> int:
        """0x6367fb1e: exact (case-sensitive) name -> id, -1 if absent."""
        for e in self.entries:
            if e.name == name:
                return e.id
        return -1

    # -- parse / serialise ----------------------------------------------------------------
    @classmethod
    def parse(cls, data: bytes) -> 'PhoneFile':
        text = bytes(data).decode('latin-1')
        if '\0' in text:
            text = text[:text.index('\0')]      # the loader NUL-terminates its buffer
        parts = text.split('\r\n')
        trailer = parts.pop() if parts else ''
        rows = []
        for line in parts:
            toks = line.split()
            if len(toks) != 5:
                raise FormatError('PhoneFile line needs 5 fields: %r' % line)
            try:
                vals = [int(t) for t in toks[1:]]
            except ValueError:
                raise FormatError('PhoneFile line has non-integer fields: %r' % line) from None
            rows.append((line, toks[0], vals))
        layouts = [_line_layout(line) for line, _, _ in rows]
        file_layout = max(set(layouts), key=layouts.count) if layouts else _DEFAULT_LAYOUT
        entries = []
        for (line, nm, vals), lay in zip(rows, layouts):
            e = PhoneEntry(nm, vals[0], vals[1], vals[2], vals[3])
            if _format_line(e.fields(), file_layout) != line:
                if lay is not None and _format_line(e.fields(), lay) == line:
                    e.layout = lay
                else:
                    e.raw = line
            entries.append(e)
        return cls(entries, file_layout, trailer.encode('latin-1'))

    def line(self, e: PhoneEntry) -> str:
        if e.raw is not None and e.raw.split()[0] == e.name and \
                tuple(int(t) for t in e.raw.split()[1:]) == e.fields()[1:]:
            return e.raw
        return _format_line(e.fields(), e.layout or self.layout)

    def to_bytes(self) -> bytes:
        return ''.join(self.line(e) + '\r\n' for e in self.entries).encode('latin-1') + self.trailer

    def validate(self) -> List[str]:
        """Loader constraints (messages prefixed 'error:' / 'warning:')."""
        E = []
        seen = set()
        for i, e in enumerate(self.entries):
            if e.id != i:
                E.append('error: PhoneFile line %d has id %d (ids must be 0..n-1 in line order)' % (i, e.id))
            if e.type == -2:
                E.append('error: PhoneFile %s: type -2 (multi-state phone) must not be used' % e.name)
            if e.type == 0 and e.base != e.id:
                E.append('error: PhoneFile %s: a base phone needs base == id' % e.name)
            if e.base is None or not 0 <= e.base < 256:
                E.append('error: PhoneFile %s: base must fit in a byte' % e.name)
            if not e.name or any(c.isspace() for c in e.name) or len(e.name) > 7:
                E.append('error: PhoneFile name %r must be 1..7 non-blank characters (Senone char[8])' % e.name)
            if e.name in seen:
                E.append('error: PhoneFile has %r twice' % e.name)
            seen.add(e.name)
        if self.index('SIL') < 0:
            E.append('error: PhoneFile has no SIL phone (TreeImage SIL check, context substitution)')
        if self.n_base > MAX_BASE_PHONES:
            E.append('error: %d base phones; the voice object holds at most %d' % (self.n_base, MAX_BASE_PHONES))
        if len(self.entries) > 256:
            E.append('error: %d phones; ids must fit in a byte' % len(self.entries))
        return E

    def to_json(self) -> dict:
        return dict(format='ms-phonefile', layout=list(self.layout), entries=[e.to_dict() for e in self.entries])

    @classmethod
    def from_json(cls, j: dict) -> 'PhoneFile':
        return cls([PhoneEntry(d['name'], d['type'], d['nstates'], d['base'], d['id'],
                               tuple(d['layout']) if d.get('layout') else None) for d in j['entries']],
                   tuple(j.get('layout') or _DEFAULT_LAYOUT))


# =============================================================================================
#  Senone
# =============================================================================================
SENONE_REC = struct.Struct('<8si4f')


class SenoneRecord:
    """Statistics of one tree leaf (one Inventory unit).

    dur_mean  segment duration in ms: dur_s = rate * dur_mean * factor / 1000 (0x636873e1)
    dur_sd    stored by the loader, never read (training standard deviation, presumably)
    e1, e2    default point amplitude sqrt(exp(e1 - e2)) (0x63687341); about ln(mean square) of
              the cluster target (e1) and of the stored unit (e2)
    """
    __slots__ = ('phone', 'index', 'dur_mean', 'dur_sd', 'e1', 'e2', 'name_raw')

    def __init__(self, phone: str, index: int, dur_mean: float, dur_sd: float, e1: float, e2: float,
                 name_raw: Optional[bytes] = None):
        self.phone, self.index = phone, index
        self.dur_mean, self.dur_sd, self.e1, self.e2 = dur_mean, dur_sd, e1, e2
        self.name_raw = name_raw      # the 8-byte field when it has bytes after the NUL

    @property
    def gain(self) -> float:
        return math.sqrt(math.exp(self.e1 - self.e2))


class SenoneTable:
    def __init__(self, records: Iterable[SenoneRecord]):
        self.records = list(records)

    @classmethod
    def parse(cls, data: bytes) -> 'SenoneTable':
        if len(data) < 4:
            raise FormatError('Senone stream too short')
        n = struct.unpack_from('<i', data, 0)[0]
        if n < 0 or 4 + n * SENONE_REC.size != len(data):
            raise FormatError('Senone: %d records do not fill %d bytes' % (n, len(data)))
        recs = []
        for i in range(n):
            nm, idx, a, b, c, d = SENONE_REC.unpack_from(data, 4 + i * SENONE_REC.size)
            name = nm.split(b'\0')[0].decode('latin-1')
            raw = nm if nm != name.encode('latin-1').ljust(8, b'\0') else None
            recs.append(SenoneRecord(name, idx, a, b, c, d, raw))
        return cls(recs)

    def to_bytes(self) -> bytes:
        out = bytearray(struct.pack('<i', len(self.records)))
        for r in self.records:
            nm = r.phone.encode('latin-1')
            if r.name_raw is not None and r.name_raw.split(b'\0')[0] == nm:
                nm = r.name_raw
            elif len(nm) > 7:
                raise FormatError('Senone phone name too long: %r' % r.phone)
            out += SENONE_REC.pack(nm.ljust(8, b'\0'), r.index, r.dur_mean, r.dur_sd, r.e1, r.e2)
        return bytes(out)

    def by_phone(self) -> Dict[str, Dict[int, SenoneRecord]]:
        """{phone: {local (0-based leaf value): record}}."""
        d: Dict[str, Dict[int, SenoneRecord]] = {}
        for r in self.records:
            d.setdefault(r.phone, {})[r.index - 1] = r
        return d

    def get(self, phone: str, local: int) -> Optional[SenoneRecord]:
        """The engine's table entry [phone][local] (local = 0-based leaf value).

        Uses an index rebuilt whenever ``records`` changed (list replaced, resized, or an entry's
        phone/index edited), so lookups in loops are O(1) instead of a scan."""
        idx = getattr(self, '_index', None)
        if idx is None or idx[0] is not self.records or idx[1] != len(self.records):
            idx = (self.records, len(self.records), {(r.phone, r.index): r for r in reversed(self.records)})
            self._index = idx
        r = idx[2].get((phone, local + 1))
        if r is not None and r.phone == phone and r.index == local + 1:
            return r
        for r in self.records:                       # index stale (a record's key was edited in place)
            if r.phone == phone and r.index == local + 1:
                self._index = None
                return r
        return None

    def to_json(self) -> dict:
        return dict(format='ms-senone', fields=['phone', 'index', 'dur_mean_ms', 'dur_sd', 'e1', 'e2'],
                    records=[[r.phone, r.index, r.dur_mean, r.dur_sd, r.e1, r.e2] for r in self.records])

    @classmethod
    def from_json(cls, j: dict) -> 'SenoneTable':
        return cls([SenoneRecord(*rec[:6]) for rec in j['records']])


# =============================================================================================
#  TreeImage
# =============================================================================================
class Feature:
    """A named phone class (from the training feature file). ``mask`` = nwords 32-bit words with
    the question bit layout: bits 0..3 word position (1 B, 2 E, 4 S, 8 I), 4..4+nstate-1 state
    ids, phone p at bit p+nstate+4."""
    __slots__ = ('name', 'mask')

    def __init__(self, name: str, mask: Optional[List[int]]):
        self.name, self.mask = name, (list(mask) if mask is not None else None)


class FeatureSet:
    def __init__(self, path: str, nwords: int, wb_ids: Sequence[int], features: Iterable[Feature],
                 declared_size: Optional[int] = None):
        self.path = path
        self.nwords = nwords
        self.wb_ids = list(wb_ids)        # WDBNDRY_B, _E, _S, _EorS, _WWT feature ids (engine adds 400)
        self.features = list(features)
        self.declared_size = declared_size

    def alloc_size(self) -> int:
        """Bytes the loader needs for the feature block (it callocs declared_size + 8)."""
        nf = len(self.features)
        return (0x2C + nf * 8 + nf * self.nwords * 4 + len(self.path) + 1
                + sum(len(f.name) + 1 for f in self.features))

    @property
    def n_stateid(self) -> int:
        return sum(1 for f in self.features if f.name[:7].upper() == 'STATEID')


class Node:
    """Tree node ``int16 yes, no, extra`` [+ question list ending 0xFFFF when yes >= 0].

    Internal (yes >= 0): go to node[yes] if ANY listed question row matches, else node[no].
    Leaf (yes < 0): ``no`` is the 0-based local senone index (extra == no in the stock data)."""
    __slots__ = ('yes', 'no', 'extra', 'questions')

    def __init__(self, yes: int, no: int, extra: int, questions: Optional[List[int]] = None):
        self.yes, self.no, self.extra = yes, no, extra
        self.questions = list(questions or []) if yes >= 0 else None

    @property
    def is_leaf(self) -> bool:
        return self.yes < 0


class Tree:
    """One tree slot: ``int16 nNodes, int16 nLeaves`` (informational), then the nodes."""
    __slots__ = ('n_leaves', 'nodes')

    def __init__(self, n_leaves: int, nodes: Iterable[Node]):
        self.n_leaves, self.nodes = n_leaves, list(nodes)


class TreeImage:
    """The binary CART image (v1 format: any VcHeader format GUID except FMT_V1B)."""

    def __init__(self) -> None:
        self.flags = 0                 # bit1: own phone list + map + centre mask; bit0: 2 ignored masks
        self.fea: Optional[FeatureSet] = None
        self.img_phones: Optional[List[str]] = None     # flags & 2
        self.phone_map: Optional[List[int]] = None      # flags & 2: PhoneFile id -> image phone
        self.tree_dir = ''
        self.tree_ext = ''
        self.n_phonefile = 0           # must equal PhoneFile nBase
        self.ntrees: List[int] = []    # trees (HMM states) per image phone
        self.offsets: List[int] = []   # nph + 1 cumulative senone ids, offsets[0] = nph
        self.n_units = 0               # tree+0x08: AltUnits forced units must be > this
        self.hdr_0c = 0                # tree+0x0c: == n_units in the stock data (no v1 reader)
        self.no_wordpos = 0            # tree+0x14: nonzero forces word position I
        self.sil_index = -1            # tree+0x18: must be PhoneFile.index('SIL')
        self.hash_index = -1           # tree+0x1c: must be PhoneFile.index('#') (or -1)
        self.rows: List[List[int]] = []
        self.trees: List[List[Tree]] = []
        self.declared_nnodes: Optional[int] = None
        self.declared_nshorts: Optional[int] = None

    # -- derived ----------------------------------------------------------------------------
    @property
    def nph(self) -> int:
        return len(self.ntrees)

    @property
    def nwords(self) -> int:
        return self.fea.nwords if self.fea else 0

    @property
    def rowlen(self) -> int:
        nw = self.nwords
        return 2 * nw + (nw if self.flags & 2 else 0) + (2 * nw if self.flags & 1 else 0)

    @property
    def nstate(self) -> int:
        """fea+0x20 after loading: max(ntrees) when STATEID features exist, else 0."""
        if self.fea and self.fea.n_stateid:
            return max(self.ntrees) if self.ntrees else 0
        return 0

    def required_feature_size(self) -> int:
        """Minimum leading size field: the loader callocs size+8 bytes and, in STATEID mode, shifts
        all feature strings up by 4*nstate bytes (0x636737ec..0x63673875)."""
        if self.fea is None:
            return 0
        return self.fea.alloc_size() - 8 + 4 * self.nstate

    def trees_in_file(self, p: int) -> int:
        if self.fea is None:
            return 0
        return 1 if self.fea.n_stateid else self.ntrees[p]

    def total_nodes(self) -> int:
        return sum(len(t.nodes) for ts in self.trees for t in ts)

    def total_shorts(self) -> int:
        return sum(len(n.questions) + 1 for ts in self.trees for t in ts for n in t.nodes if not n.is_leaf)

    def n_senones(self, p: int) -> int:
        """Leaves (senones / units) owned by image phone p: offsets[p+1] - offsets[p] (0 for a
        phone the offsets list does not cover, so a malformed image never raises here)."""
        if not 0 <= p < len(self.offsets) - 1:
            return 0
        return self.offsets[p + 1] - self.offsets[p]

    def unit_range(self, p: int, n_base: int) -> Optional[Tuple[int, int]]:
        """(lowest, highest) Inventory unit the engine computes for phone p's senones,
        ``offsets[p] - nBase + local + 1`` (0x636874b1); None when p owns no senones."""
        k = self.n_senones(p)
        if k < 1:
            return None
        lo = self.offsets[p] - n_base + 1
        return lo, lo + k - 1

    def find_cycle(self, tr: 'Tree') -> Optional[List[int]]:
        """A node path from the root that revisits a node (a loop the engine's Tree_Lookup never
        leaves), or None. Children outside the node list are ignored (validate reports them)."""
        nodes = tr.nodes
        n = len(nodes)
        if not n:
            return None
        state = [0] * n                    # 0 new, 1 on the current path, 2 finished
        path: List[int] = []
        stack: List[Tuple[int, int]] = [(0, 0)]
        while stack:
            i, k = stack.pop()
            nd = nodes[i]
            kids = () if nd.is_leaf else (nd.yes, nd.no)
            if k == 0:
                state[i] = 1
                path.append(i)
            if k < len(kids):
                stack.append((i, k + 1))
                c = kids[k]
                if 0 <= c < n:
                    if state[c] == 1:
                        return path[path.index(c):] + [c]
                    if state[c] == 0:
                        stack.append((c, 0))
                continue
            state[i] = 2
            path.pop()
        return None

    # -- parse ----------------------------------------------------------------------------
    @classmethod
    def parse(cls, data: bytes, n_phonefile: Optional[int] = None) -> 'TreeImage':
        """Mirror of the loader 0x63673312 / 0x63673dc2. ``n_phonefile`` (PhoneFile nBase) is only
        required for flags & 2 images; otherwise it is cross-checked."""
        t = cls()
        r = _Rd(bytes(data), '>')
        v = r.i32()
        if v < 0:
            t.flags = -v
            v = r.i32()
        if v != 0:
            nw = r.i32()
            if not 1 <= nw <= 16:
                raise FormatError('TreeImage: implausible mask width %d words' % nw)
            path = r.cstr()
            nfeat = r.i32()
            if not 0 <= nfeat <= 4096:
                raise FormatError('TreeImage: implausible feature count %d' % nfeat)
            wb = [r.i32() for _ in range(5)]
            feats = []
            for _ in range(nfeat):
                nm = r.cstr()
                feats.append(Feature(nm, [r.u32() for _ in range(nw)]))
            t.fea = FeatureSet(path, nw, wb, feats, v)
        if t.flags & 2:
            n = r.i32()
            t.img_phones = [r.cstr() for _ in range(n)]
            nph = n
            if n_phonefile is None:
                raise FormatError('TreeImage with flags & 2: the PhoneFile phone count is needed')
            t.phone_map = [b if b < 128 else b - 256 for b in r.raw(n_phonefile)]
        else:
            if n_phonefile is None:
                n_phonefile = cls._peek_nph(bytes(data), r.p, t.fea is not None)
            nph = n_phonefile
        if t.fea is not None:
            t.tree_dir = r.cstr()
            t.tree_ext = r.cstr()
        t.n_phonefile = r.i32()
        if t.n_phonefile != n_phonefile:
            raise FormatError('TreeImage phone count %d != PhoneFile %d (the engine fails with E_FAIL)'
                              % (t.n_phonefile, n_phonefile))
        if not 0 <= nph <= 4096:
            raise FormatError('TreeImage: implausible phone count %d' % nph)
        t.ntrees = list(r.raw(nph))
        if t.fea is not None:
            t.offsets = [r.i32() for _ in range(nph + 1)]
        t.n_units, t.hdr_0c, t.no_wordpos, t.sil_index, t.hash_index = (r.i32() for _ in range(5))
        if t.fea is not None:
            nq = r.i32()
            if not 0 <= nq <= 0xFFFF:
                raise FormatError('TreeImage: implausible question count %d' % nq)
            rl = t.rowlen
            t.rows = [[r.u32() for _ in range(rl)] for _ in range(nq)]
            t.declared_nnodes = r.i32()
            t.declared_nshorts = r.i32()
            for p in range(nph):
                ts = []
                for _ in range(t.trees_in_file(p)):
                    nn = r.i16()
                    nl = r.i16()
                    nodes = []
                    for _ in range(max(nn, 0)):
                        y, n_, x = r.i16(), r.i16(), r.i16()
                        q = None
                        if y >= 0:
                            q = []
                            while True:
                                s = r.i16() & 0xFFFF
                                if s == 0xFFFF:
                                    break
                                q.append(s)
                        nodes.append(Node(y, n_, x, q))
                    ts.append(Tree(nl, nodes))
                t.trees.append(ts)
        if r.p != len(data):
            raise FormatError('TreeImage: %d trailing bytes' % (len(data) - r.p))
        return t

    @staticmethod
    def _peek_nph(data: bytes, pos: int, has_fea: bool) -> int:
        r = _Rd(data, '>')
        r.p = pos
        if has_fea:
            r.cstr()
            r.cstr()
        return r.i32()

    # -- serialise --------------------------------------------------------------------------
    def to_bytes(self) -> bytes:
        """Serialise. The declared feature size / node / short totals are written as stored
        (missing ones are computed)."""
        w = _Wr('>')
        size = 0
        if self.fea is not None:
            size = self.fea.declared_size if self.fea.declared_size else self.required_feature_size()
        if self.flags:
            w.i32(-self.flags)
        w.i32(size)
        if self.fea is not None:
            f = self.fea
            w.i32(f.nwords)
            w.cstr(f.path)
            w.i32(len(f.features))
            for x in f.wb_ids:
                w.i32(x)
            for ft in f.features:
                w.cstr(ft.name)
                for m in ft.mask:
                    w.i32(m)
        if self.flags & 2:
            w.i32(len(self.img_phones or []))
            for s in self.img_phones or []:
                w.cstr(s)
            w.raw(bytes(x & 0xFF for x in (self.phone_map or [])))
        if self.fea is not None:
            w.cstr(self.tree_dir)
            w.cstr(self.tree_ext)
        w.i32(self.n_phonefile)
        w.raw(bytes(self.ntrees))
        if self.fea is not None:
            for o in self.offsets:
                w.i32(o)
        for x in (self.n_units, self.hdr_0c, self.no_wordpos, self.sil_index, self.hash_index):
            w.i32(x)
        if self.fea is not None:
            w.i32(len(self.rows))
            for row in self.rows:
                if len(row) != self.rowlen:
                    raise FormatError('question row length %d != %d' % (len(row), self.rowlen))
                for x in row:
                    w.i32(x)
            w.i32(self.declared_nnodes if self.declared_nnodes is not None else self.total_nodes())
            w.i32(self.declared_nshorts if self.declared_nshorts is not None else self.total_shorts())
            for ts in self.trees:
                for tr in ts:
                    w.i16(len(tr.nodes))
                    w.i16(tr.n_leaves)
                    for n in tr.nodes:
                        w.i16(n.yes)
                        w.i16(n.no)
                        w.i16(n.extra)
                        if n.yes >= 0:
                            for q in n.questions:
                                w.i16(q)
                            w.i16(-1)
        return bytes(w.b)

    # -- validation -------------------------------------------------------------------------
    def validate(self, pf: Optional[PhoneFile] = None) -> List[str]:
        """Loader and lookup constraints ('error:' / 'warning:' messages)."""
        E: List[str] = []

        def err(m: str) -> None:
            E.append('error: TreeImage: ' + m)

        if self.flags & 2:
            if len(self.img_phones or []) != self.nph:
                err('%d image phones but %d ntrees entries' % (len(self.img_phones or []), self.nph))
            if len(self.phone_map or []) != self.n_phonefile:
                err('phone map has %d entries for %d PhoneFile phones' % (len(self.phone_map or []), self.n_phonefile))
        elif self.nph != self.n_phonefile:
            # the loader reads n_phonefile ntrees bytes (and n_phonefile + 1 offsets)
            err('%d ntrees entries for n_phonefile %d phones (the loader reads n_phonefile of them)'
                % (self.nph, self.n_phonefile))
        if len(self.trees) != self.nph and self.fea is not None:
            err('%d tree slots for %d phones' % (len(self.trees), self.nph))
            return E
        if self.fea is not None:
            if (self.fea.declared_size or 0) < self.required_feature_size():
                err('feature block size %s < required %d (heap overflow in the loader)'
                    % (self.fea.declared_size, self.required_feature_size()))
            for f in self.fea.features:
                if f.name[:7].upper() == 'STATEID':
                    try:
                        k = int(f.name[7:] or '0')
                    except ValueError:
                        k = 0
                    if not 0 <= k < self.nstate:
                        err('%s: state id must be < max(ntrees) = %d' % (f.name, self.nstate))
                if f.mask is None or len(f.mask) != self.nwords:
                    err('feature %s mask must have %d words' % (f.name, self.nwords))
            nbase = pf.n_base if pf else self.n_phonefile
            if self.nstate + 4 + nbase > self.nwords * 32:
                err('%d phones do not fit in %d-bit masks (use more mask words)' % (nbase, self.nwords * 32))
            if self.total_shorts() > 0xFFFF:
                err('question pool of %d shorts > 65535 (node pool offset is 16-bit)' % self.total_shorts())
            if self.declared_nnodes is not None and self.declared_nnodes < self.total_nodes():
                err('declared node count %d < real %d (the loader under-allocates)'
                    % (self.declared_nnodes, self.total_nodes()))
            if self.declared_nshorts is not None and self.declared_nshorts < self.total_shorts():
                err('declared question-short count %d < real %d (the loader under-allocates)'
                    % (self.declared_nshorts, self.total_shorts()))
            if len(self.offsets) != self.nph + 1:
                err('%d offsets for %d phones' % (len(self.offsets), self.nph))
                return E
            if self.offsets[0] != self.nph:
                E.append('warning: TreeImage: offsets[0] = %d (stock: the phone count %d)' % (self.offsets[0], self.nph))
            if any(b < a for a, b in zip(self.offsets, self.offsets[1:])):
                err('offsets are not cumulative')
            else:
                nb = pf.n_base if pf else self.n_phonefile
                low = [self.unit_range(p, nb) for p in range(self.nph)]
                low = [r for r in low if r is not None]
                if low and low[0][0] < 1:
                    err('offsets[p] - %d + 1 gives unit %d for the first senone (units start at 1; offsets[0] '
                        'must be >= the phone count %d)' % (nb, low[0][0], nb))
            total = self.offsets[-1] - self.offsets[0]
            if self.n_units != total:
                err('n_units %d != number of senones %d' % (self.n_units, total))
            if self.hdr_0c != self.n_units:
                E.append('warning: TreeImage: hdr_0c %d != n_units %d' % (self.hdr_0c, self.n_units))
            for p, ts in enumerate(self.trees):
                nsen = self.n_senones(p)
                for s, tr in enumerate(ts):
                    if len(tr.nodes) > 0x7FFF:
                        err('phone %d: more than 32767 nodes' % p)
                    leaves = [n.no for n in tr.nodes if n.is_leaf]
                    if tr.nodes and nsen < 1:
                        err('phone %d has a tree but owns no senones' % p)
                    if not tr.nodes and nsen:
                        err('phone %d owns %d senones but has no tree' % (p, nsen))
                    if tr.nodes and tr.n_leaves != len(leaves):
                        E.append('warning: TreeImage: phone %d slot says %d leaves, tree has %d'
                                 % (p, tr.n_leaves, len(leaves)))
                    for i, n in enumerate(tr.nodes):
                        if n.is_leaf:
                            if not 0 <= n.no < max(nsen, 1):
                                err('phone %d node %d: leaf %d outside 0..%d' % (p, i, n.no, nsen - 1))
                        else:
                            for c in (n.yes, n.no):
                                if not 0 <= c < len(tr.nodes):
                                    err('phone %d node %d: child %d out of range' % (p, i, c))
                            for q in n.questions:
                                if q >= len(self.rows):
                                    err('phone %d node %d: question %d out of range' % (p, i, q))
                    cyc = self.find_cycle(tr)
                    if cyc is not None:
                        err('phone %d tree %d: cycle through nodes %s (the engine lookup never reaches a '
                            'leaf and hangs)' % (p, s, ' -> '.join(map(str, cyc[:12])) + (' ...' if len(cyc) > 12 else '')))
                    if s == 0 and nsen and set(leaves) != set(range(nsen)):
                        E.append('warning: TreeImage: phone %d: senones %s are not reachable from its tree'
                                 % (p, sorted(set(range(nsen)) - set(leaves))[:8]))
        if pf is not None:
            if self.n_phonefile != pf.n_base:
                err('n_phonefile %d != PhoneFile base phones %d (E_FAIL)' % (self.n_phonefile, pf.n_base))
            if self.sil_index != pf.index('SIL'):
                err('sil_index %d != PhoneFile SIL %d (E_FAIL)' % (self.sil_index, pf.index('SIL')))
            if self.hash_index != pf.index('#'):
                err('hash_index %d != PhoneFile "#" %d (E_FAIL)' % (self.hash_index, pf.index('#')))
        return E

    # -- lookup (0x63674184) ----------------------------------------------------------------
    def _context_index(self, names: Sequence[Optional[str]], idx: int, wpbit: int, is_right: bool) -> int:
        nm = names[idx] or ''
        if is_silence_like(nm):
            return self.sil_index
        if is_right and self.hash_index >= 0 and wpbit in (2, 4):
            return self.hash_index
        return idx

    def lookup(self, pf: PhoneFile, phone: Union[int, str], left: Union[int, str], right: Union[int, str],
               wp=0, state: int = 0, trace: Optional[list] = None) -> int:
        """Exact re-implementation of Tree_Lookup 0x63674184.

        phone/left/right: PhoneFile ids or names; wp: 0/'' (internal) or 'b', 'e', 's'.
        Returns the 0-based local senone index, -1 if the phone has no tree, -2 for invalid
        arguments (exactly like the engine)."""
        names = pf.names
        n = pf.n_base
        phone, left, right = (pf.index(x) if isinstance(x, str) else x for x in (phone, left, right))
        if not (0 <= phone < n and 0 <= left < n and 0 <= right < n):
            return -2
        tp = self.phone_map[phone] if self.phone_map is not None else phone
        if not 0 <= tp < self.nph or state < 0 or state >= self.ntrees[tp]:
            return -2
        if self.fea is None:
            return -1
        ts = self.trees[tp]
        tr = ts[0] if self.fea.n_stateid else ts[state]
        if not tr.nodes:
            return -1
        if wp not in WP_CHAR_TO_BIT:
            return -2
        wpm = WP_CHAR_TO_BIT[wp]
        if self.no_wordpos:
            wpm = 8
        lft = self._context_index(names, left, wpm, False)
        rgt = self._context_index(names, right, wpm, True)
        ns, nw = self.nstate, self.nwords
        lb, rb = lft + ns + 4, rgt + ns + 4
        lw, lm = lb >> 5, 1 << (lb & 31)
        rw, rm = (rb >> 5) + nw, 1 << (rb & 31)
        cw = cm = None
        if self.flags & 2:
            cb = phone + ns + 4
            cw, cm = (cb >> 5) + 2 * nw, 1 << (cb & 31)
        if ns:
            wpm |= 1 << (state + 4)
        idx = 0
        node = tr.nodes[0]
        rows = self.rows
        nn = len(tr.nodes)
        steps = 0
        while not node.is_leaf:
            nxt, hit = node.no, None
            for q in node.questions:
                row = rows[q]
                if (wpm & row[0]) == wpm and row[lw] & lm and row[rw] & rm and (cw is None or row[cw] & cm):
                    nxt, hit = node.yes, q
                    break
            if trace is not None:
                trace.append((idx, hit))
            steps += 1
            if not 0 <= nxt < nn:
                raise FormatError('TreeImage: phone %d node %d: child %d out of range' % (tp, idx, nxt))
            if steps >= nn:
                raise FormatError('TreeImage: phone %d tree has a cycle (no leaf after %d steps); the engine '
                                  'would hang' % (tp, steps))
            idx = nxt
            node = tr.nodes[idx]
        if trace is not None:
            trace.append((idx, 'leaf'))
        return node.no

    def lookup_table(self, pf: PhoneFile, phone: int, state: int = 0) -> np.ndarray:
        """Vectorised :meth:`lookup` for all (left, right, wp) of one phone: int16 array
        [left, right, 4] with wp order (internal, 'b', 'e', 's')."""
        names = pf.names
        n = pf.n_base
        out = np.full((n, n, 4), -2, np.int16)
        tp = self.phone_map[phone] if self.phone_map is not None else phone
        if not 0 <= tp < self.nph or state < 0 or state >= self.ntrees[tp]:
            return out
        if self.fea is None:
            out[:] = -1
            return out
        ts = self.trees[tp]
        tr = ts[0] if self.fea.n_stateid else ts[state]
        if not tr.nodes:
            out[:] = -1
            return out
        wpbits = np.array([8, 1, 2, 4], np.int64)
        if self.no_wordpos:
            wpbits[:] = 8
        if self.nstate:
            wpbits = wpbits | (1 << (state + 4))
        L, R, W = (a.ravel() for a in np.meshgrid(np.arange(n), np.arange(n), np.arange(4), indexing='ij'))
        wpm = wpbits[W]
        lmap = np.array([self._context_index(names, i, 8, False) for i in range(n)])
        rmap_i = np.array([self._context_index(names, i, 8, True) for i in range(n)])
        rmap_e = np.array([self._context_index(names, i, 2, True) for i in range(n)])
        wpbase = wpm & 0xF
        rgt = np.where((wpbase == 2) | (wpbase == 4), rmap_e[R], rmap_i[R])
        ns, nw = self.nstate, self.nwords
        lb, rb = lmap[L] + ns + 4, rgt + ns + 4
        rows = np.array(self.rows, dtype=np.uint32).astype(np.int64)
        res = np.full(L.shape[0], -32768, np.int64)
        frontier = {0: np.arange(L.shape[0])}
        nn = len(tr.nodes)
        depth = 0
        while frontier:
            if depth >= nn:
                raise FormatError('TreeImage: phone %d tree has a cycle (no leaf after %d steps); the engine '
                                  'would hang' % (tp, depth))
            depth += 1
            bad = [c for c in frontier if not 0 <= c < nn]
            if bad:
                raise FormatError('TreeImage: phone %d: child %d out of range' % (tp, bad[0]))
            nxt: Dict[int, np.ndarray] = {}
            for ni, sel in frontier.items():
                nd = tr.nodes[ni]
                if nd.is_leaf:
                    res[sel] = nd.no
                    continue
                hit = np.zeros(sel.shape[0], bool)
                for q in nd.questions:
                    row = rows[q]
                    ok = (wpm[sel] & row[0]) == wpm[sel]
                    ok &= ((row[lb[sel] >> 5] >> (lb[sel] & 31)) & 1).astype(bool)
                    ok &= ((row[(rb[sel] >> 5) + nw] >> (rb[sel] & 31)) & 1).astype(bool)
                    if self.flags & 2:
                        cb = phone + ns + 4
                        ok &= bool((row[(cb >> 5) + 2 * nw] >> (cb & 31)) & 1)
                    hit |= ok
                for child, m in ((nd.yes, hit), (nd.no, ~hit)):
                    if m.any():
                        s2 = sel[m]
                        nxt[child] = np.concatenate([nxt[child], s2]) if child in nxt else s2
            frontier = nxt
        out[L, R, W] = res.astype(np.int16)
        return out

    # -- readable questions -----------------------------------------------------------------
    def phone_bits(self, words: Sequence[int], pf: PhoneFile, word_offset: int = 0) -> List[int]:
        """Phone ids set in the mask words[word_offset : word_offset + nwords]."""
        ns = self.nstate
        out = []
        for p in range(pf.n_base):
            b = p + ns + 4
            if (words[word_offset + (b >> 5)] >> (b & 31)) & 1:
                out.append(p)
        return out

    def phones_to_words(self, phones: Iterable[Union[int, str]], pf: PhoneFile, wpbits: int = 0,
                        statebits: int = 0) -> List[int]:
        ws = [0] * self.nwords
        ns = self.nstate
        for p in phones:
            pi = pf.index(p) if isinstance(p, str) else p
            if pi < 0:
                raise FormatError('unknown phone %r' % p)
            b = pi + ns + 4
            ws[b >> 5] |= 1 << (b & 31)
        ws[0] |= wpbits & 0xF
        ws[0] |= statebits << 4
        return ws

    def _set_name(self, ids: List[int], pf: PhoneFile, cache: dict) -> str:
        n = pf.n_base
        key = tuple(ids)
        if key in cache:
            return cache[key]
        names = pf.names
        s = set(ids)
        res: Optional[str]
        if len(s) == n:
            res = '*'
        elif not s:
            res = '{}'
        else:
            res = None
            if self.fea:
                if '__features__' not in cache:
                    cache['__features__'] = [(f.name, set(self.phone_bits(f.mask, pf))) for f in self.fea.features]
                fsets = cache['__features__']
                comp = set(range(n)) - s
                res = next((nm for nm, fs in fsets if fs == s), None)
                if res is None:
                    res = next(('!' + nm for nm, fs in fsets if fs and fs == comp), None)
            if res is None:
                if len(s) > n // 2:
                    res = '*-{' + ' '.join(names[i] for i in sorted(set(range(n)) - s)) + '}'
                else:
                    res = '{' + ' '.join(names[i] for i in sorted(s)) + '}'
        cache[key] = res
        return res

    def describe_row(self, q: int, pf: PhoneFile, cache: Optional[dict] = None) -> str:
        """Readable question row, e.g. 'WP in {B,S,I} & L=RETRO & R=!STRESS1'."""
        cache = {} if cache is None else cache
        row = self.rows[q]
        nw = self.nwords
        parts = []
        wp = row[0] & 0xF
        if wp != 0xF:
            parts.append('WP in {%s}' % ','.join(WP_BIT_NAMES[b] for b in (1, 2, 4, 8) if wp & b))
        if self.nstate:
            st = (row[0] >> 4) & ((1 << self.nstate) - 1)
            if st != (1 << self.nstate) - 1:
                parts.append('STATE in {%s}' % ','.join(str(i) for i in range(self.nstate) if st >> i & 1))
        ls = self._set_name(self.phone_bits(row, pf, 0), pf, cache)
        rs = self._set_name(self.phone_bits(row, pf, nw), pf, cache)
        if ls != '*':
            parts.append('L=' + ls)
        if rs != '*':
            parts.append('R=' + rs)
        if self.flags & 2:
            cs = self._set_name(self.phone_bits(row, pf, 2 * nw), pf, cache)
            if cs != '*':
                parts.append('C=' + cs)
        return ' & '.join(parts) if parts else 'TRUE'

    def dump_text(self, pf: PhoneFile, senones: Optional[SenoneTable] = None) -> str:
        """Every tree as indented text with decoded questions and per-leaf senone/unit stats."""
        names = pf.names
        out = []
        cache: dict = {}
        out.append('# TreeImage (msttssyn binary CART v1)  flags=%d  features=%d  nwords=%d  rows=%d'
                   % (self.flags, len(self.fea.features) if self.fea else 0, self.nwords, len(self.rows)))
        if self.fea:
            out.append('# feature file: %s   tree dir: %s   ext: %s' % (self.fea.path, self.tree_dir, self.tree_ext))
        out.append('# n_units=%d hdr_0c=%d no_wordpos=%d SIL=%d #=%d nodes=%d shorts=%d'
                   % (self.n_units, self.hdr_0c, self.no_wordpos, self.sil_index, self.hash_index,
                      self.total_nodes(), self.total_shorts()))
        out.append('# "? q1 | q2" goes to YES when ANY question row matches; a row is WP & L & R.')
        out.append('# WP: B word-initial, E word-final, S single-phone word, I word-internal. '
                   'Unit = offsets[p] - nph + local + 1.')
        if self.fea:
            out.append('')
            out.append('## feature classes')
            for i, f in enumerate(self.fea.features):
                ids = self.phone_bits(f.mask, pf)
                wpb = f.mask[0] & 0xF
                extra = ('  wp=%s' % ','.join(WP_BIT_NAMES[b] for b in (1, 2, 4, 8) if wpb & b)) if wpb else ''
                out.append('F%-3d %-12s %s%s' % (i, f.name, ' '.join(names[p] for p in ids), extra))
        sb = senones.by_phone() if senones else {}
        for p in range(self.nph):
            pname = self.img_phones[p] if self.img_phones else (names[p] if p < len(names) else '?%d' % p)
            for s, tr in enumerate(self.trees[p]):
                lo = self.offsets[p] if self.offsets else 0
                out.append('')
                out.append('## TREE %s (phone %d, state %d): %d nodes, %d leaves, units %d..%d'
                           % (pname, p, s, len(tr.nodes), tr.n_leaves, lo - self.nph + 1, lo - self.nph + tr.n_leaves))
                if not tr.nodes:
                    out.append('  (no tree: lookup returns -1)')
                    continue
                stack = [(0, 1, '')]
                while stack:
                    i, depth, label = stack.pop()
                    nd = tr.nodes[i]
                    ind = '  ' * depth
                    if label:
                        out.append('%s%s:' % ('  ' * (depth - 1) + ' ', label))
                    if nd.is_leaf:
                        sr = sb.get(pname, {}).get(nd.no)
                        st = (' dur=%.1fms sd=%.1f gain=%.3f' % (sr.dur_mean, sr.dur_sd, sr.gain)) if sr else ''
                        out.append('%s-> leaf %d (unit %d)%s' % (ind, nd.no, lo - self.nph + nd.no + 1, st))
                        continue
                    qs = ' | '.join('[%d] %s' % (q, self.describe_row(q, pf, cache)) for q in nd.questions)
                    out.append('%sn%d ? %s' % (ind, i, qs))
                    stack.append((nd.no, depth + 1, 'no'))
                    stack.append((nd.yes, depth + 1, 'yes'))
        return '\n'.join(out) + '\n'

    # -- JSON (lossless; compiles back to identical bytes) -------------------------------------
    def to_json(self, pf: Optional[PhoneFile] = None) -> dict:
        names = pf.names if pf else None
        j: dict = dict(format='ms-treeimage-v1', flags=self.flags)
        if self.fea:
            j['feature_set'] = dict(
                declared_size=self.fea.declared_size, path=self.fea.path, nwords=self.fea.nwords,
                word_boundary_feature_ids=self.fea.wb_ids,
                features=[dict(name=f.name, mask_words=['0x%08x' % m for m in f.mask],
                               phones=[names[p] for p in self.phone_bits(f.mask, pf)] if pf else None,
                               wordpos=[WP_BIT_NAMES[b] for b in (1, 2, 4, 8) if f.mask[0] & b])
                          for f in self.fea.features])
        else:
            j['feature_set'] = None
        j.update(img_phones=self.img_phones, phone_map=self.phone_map, tree_dir=self.tree_dir,
                 tree_ext=self.tree_ext, n_phonefile=self.n_phonefile, ntrees=self.ntrees,
                 offsets=self.offsets, n_units=self.n_units, hdr_0c=self.hdr_0c, no_wordpos=self.no_wordpos,
                 sil_index=self.sil_index, hash_index=self.hash_index,
                 declared_nnodes=self.declared_nnodes, declared_nshorts=self.declared_nshorts)
        cache: dict = {}
        j['questions'] = [dict(id=i, words=['0x%08x' % x for x in row],
                               text=self.describe_row(i, pf, cache) if pf else None)
                          for i, row in enumerate(self.rows)]
        trees = []
        for p, ts in enumerate(self.trees):
            for s, tr in enumerate(ts):
                trees.append(dict(phone=(self.img_phones[p] if self.img_phones else
                                         (names[p] if names else p)),
                                  phone_index=p, state=s, n_leaves=tr.n_leaves,
                                  nodes=[[n.yes, n.no, n.extra] + ([n.questions] if not n.is_leaf else [])
                                         for n in tr.nodes]))
        j['trees'] = trees
        return j

    @classmethod
    def from_json(cls, j: dict, pf: Optional[PhoneFile] = None) -> 'TreeImage':
        """Inverse of :meth:`to_json`. Question rows may be ``{"words": [...]}`` or symbolic
        ``{"wp": ["B","E"], "left": [phones | features | "!name"], "right": [...]}`` (needs pf);
        features may give ``phones`` instead of ``mask_words``."""
        try:
            t = cls()
            t.flags = j.get('flags', 0)
            fs = j.get('feature_set')
            if fs:
                feats = [Feature(f['name'], [int(str(x), 0) for x in f['mask_words']]
                                 if f.get('mask_words') is not None else None) for f in fs['features']]
                t.fea = FeatureSet(fs['path'], fs['nwords'], fs['word_boundary_feature_ids'], feats,
                                   fs.get('declared_size'))
            t.img_phones = j.get('img_phones')
            t.phone_map = j.get('phone_map')
            t.tree_dir = j.get('tree_dir', '')
            t.tree_ext = j.get('tree_ext', '')
            t.n_phonefile = j['n_phonefile']
            t.ntrees = list(j['ntrees'])
            t.offsets = list(j.get('offsets') or [])
            t.n_units = j['n_units']
            t.hdr_0c = j.get('hdr_0c', j['n_units'])
            t.no_wordpos, t.sil_index, t.hash_index = j.get('no_wordpos', 0), j['sil_index'], j.get('hash_index', -1)
            t.declared_nnodes = j.get('declared_nnodes')
            t.declared_nshorts = j.get('declared_nshorts')
            if t.fea:
                for f, fj in zip(t.fea.features, fs['features']):
                    if f.mask is None:
                        if pf is None:
                            raise FormatError('feature %s is given by phones: a PhoneFile is needed' % f.name)
                        f.mask = t.phones_to_words(fj.get('phones', []), pf,
                                                   sum(b for b, nm in WP_BIT_NAMES.items() if nm in fj.get('wordpos', [])))
            featmap = {f.name: f for f in (t.fea.features if t.fea else [])}
            for q in j.get('questions', []):
                if q.get('words') is not None:
                    t.rows.append([int(str(x), 0) for x in q['words']])
                else:
                    if pf is None:
                        raise FormatError('symbolic question rows need a PhoneFile')
                    t.rows.append(t.compile_row(q, pf, featmap))
            per: Dict[int, list] = {}
            for tj in j['trees']:
                nodes = [Node(n[0], n[1], n[2], list(n[3]) if len(n) > 3 else None) for n in tj['nodes']]
                per.setdefault(tj['phone_index'], []).append((tj.get('state', 0), Tree(tj['n_leaves'], nodes)))
            if t.fea is not None:
                t.trees = [[tr for _, tr in sorted(per.get(p, []), key=lambda x: x[0])] for p in range(len(t.ntrees))]
        except (KeyError, TypeError, ValueError, IndexError) as ex:
            raise FormatError('bad TreeImage JSON: %r' % ex) from None
        return t

    def compile_row(self, q: dict, pf: PhoneFile, featmap: Dict[str, Feature]) -> List[int]:
        """Symbolic question {"wp", "left", "right"[, "centre"]} -> mask words."""
        def phoneset(spec) -> List[int]:
            if spec in (None, '*'):
                return list(range(pf.n_base))
            ids: set = set()
            for s in spec:
                neg = s.startswith('!')
                s2 = s[1:] if neg else s
                if s2 in featmap:
                    got = set(self.phone_bits(featmap[s2].mask, pf))
                else:
                    i = pf.index(s2)
                    if i < 0:
                        raise FormatError('unknown phone or feature %r' % s)
                    got = {i}
                ids |= (set(range(pf.n_base)) - got) if neg else got
            return sorted(ids)
        wp = q.get('wp', ['B', 'E', 'S', 'I'])
        wpb = sum(b for b, nm in WP_BIT_NAMES.items() if nm in wp)
        row = self.phones_to_words(phoneset(q.get('left')), pf, wpb, (1 << self.nstate) - 1 if self.nstate else 0)
        row += self.phones_to_words(phoneset(q.get('right')), pf, 0xF)
        if self.flags & 2:
            row += self.phones_to_words(phoneset(q.get('centre')), pf, 0xF)
        if self.flags & 1:
            row += [0xFFFFFFFF] * (2 * self.nwords)
        return row


# =============================================================================================
#  AltUnits
# =============================================================================================
_ALT_OPS = {0xC000: 'substitute', 0x8000: 'insert', 0x4000: 'drop', 0x0000: 'unit'}


class AltEntry:
    """A phrase override keyed by the first phone of ``pattern``.

    pattern  phone ids (PhoneFile), NUL-terminated in the file (phone 0 cannot appear)
    flags    bit0: the first pattern phone gets a unit; bit1: the last one does; bit2/bit3: left /
             right context lists present (compared with senone ids; effectively unusable, see
             the matcher notes)
    units    uint16 codes: low 13 bits = unit id (honoured only if > nUnits); 0xC000 substitute
             this segment's phone by the next ``repl`` phone, 0x8000 insert the next ``repl``
             phone before it, 0x4000 drop it (two phones -> one unit), 0x2000 drop it and the next
    repl     replacement phone ids
    """
    __slots__ = ('pattern', 'flags', 'left', 'right', 'units', 'repl')

    def __init__(self, pattern: bytes, flags: int, left: Optional[List[int]], right: Optional[List[int]],
                 units: Iterable[int], repl: bytes):
        self.pattern, self.flags, self.left, self.right = bytes(pattern), flags, left, right
        self.units, self.repl = list(units), bytes(repl)

    def covered_range(self) -> Tuple[int, int]:
        """Pattern positions [lo, hi) that receive units (0x63685cb0)."""
        lo = 0 if self.flags & 1 else 1
        hi = len(self.pattern) if self.flags & 2 else len(self.pattern) - 1
        return lo, hi


class AltUnits:
    """The AltUnits stream: ``int32 size``, then per base phone ``int32 n`` + n entries."""

    def __init__(self, blocks: List[List[AltEntry]], tail: bytes = b''):
        self.blocks = blocks          # per base phone (PhoneFile order)
        self.tail = tail              # bytes after the declared blob (none in Sam)

    @classmethod
    def parse(cls, data: bytes, nphones: int) -> 'AltUnits':
        if len(data) < 4:
            raise FormatError('AltUnits stream too short')
        size = struct.unpack_from('<i', data, 0)[0]
        if not 0 <= size <= len(data) - 4:
            raise FormatError('AltUnits: declared size %d exceeds the stream' % size)
        blob = data[4:4 + size]
        r = _Rd(blob, '<')
        blocks = []
        for _ in range(nphones):
            n = r.i32()
            if not 0 <= n <= 0xFFFF:
                raise FormatError('AltUnits: implausible entry count %d' % n)
            ents = []
            for _ in range(n):
                pat = r.cstr().encode('latin-1')
                fl = r.u8()
                left = right = None
                if fl & 4:
                    c = r.u8()
                    left = list(struct.unpack('<%dH' % c, r.raw(2 * c)))
                if fl & 8:
                    c = r.u8()
                    right = list(struct.unpack('<%dH' % c, r.raw(2 * c)))
                nu = r.i16()
                if nu < 0:
                    raise FormatError('AltUnits: negative unit count')
                units = list(struct.unpack('<%dH' % nu, r.raw(2 * nu)))
                rep = r.cstr().encode('latin-1')
                ents.append(AltEntry(pat, fl, left, right, units, rep))
            blocks.append(ents)
        if r.p != len(blob):
            raise FormatError('AltUnits: %d unparsed bytes inside the declared size' % (len(blob) - r.p))
        return cls(blocks, bytes(data[4 + size:]))

    def _blob(self) -> Tuple[bytes, Dict[int, int]]:
        """Serialised blob + {entry id: offset just after its units array} (for engine over-reads)."""
        w = _Wr('<')
        ends: Dict[int, int] = {}
        k = 0
        for ents in self.blocks:
            w.i32(len(ents))
            for e in ents:
                k += 1
                if 0 in e.pattern or 0 in e.repl:
                    raise FormatError('AltUnits entry %d: phone id 0 cannot appear in a NUL-terminated '
                                      'pattern / replacement list' % k)
                w.raw(e.pattern + b'\0')
                w.u8(e.flags)
                for lst, bit in ((e.left, 4), (e.right, 8)):
                    if e.flags & bit and (lst is None or len(lst) > 255):
                        raise FormatError('AltUnits context lists must have 0..255 entries')
                if e.flags & 4:
                    w.u8(len(e.left))
                    w.raw(struct.pack('<%dH' % len(e.left), *e.left))
                if e.flags & 8:
                    w.u8(len(e.right))
                    w.raw(struct.pack('<%dH' % len(e.right), *e.right))
                w.i16(len(e.units))
                w.raw(struct.pack('<%dH' % len(e.units), *e.units))
                ends[k] = len(w.b)
                w.raw(e.repl + b'\0')
        return bytes(w.b), ends

    def to_bytes(self) -> bytes:
        blob, _ = self._blob()
        return struct.pack('<i', len(blob)) + blob + self.tail

    def entries(self) -> Iterator[Tuple[int, int, AltEntry]]:
        """(global 1-based entry id, first phone, entry) in engine numbering."""
        k = 0
        for p, ents in enumerate(self.blocks):
            for e in ents:
                k += 1
                yield k, p, e

    def forced_units(self) -> List[int]:
        """Every nonzero unit id (low 13 bits) that an entry forces."""
        return [c & 0x1FFF for _, _, e in self.entries() for c in e.units if c & 0x1FFF]

    def validate(self, pf: PhoneFile, n_tree_units: int) -> List[str]:
        E = []
        if len(self.blocks) != pf.n_base:
            E.append('error: AltUnits has %d phone blocks, PhoneFile %d base phones' % (len(self.blocks), pf.n_base))
        for k, p, e in self.entries():
            if not e.pattern:
                E.append('error: AltUnits entry %d has an empty pattern' % k)
            elif e.pattern[0] != p:
                E.append('warning: AltUnits entry %d sits in the block of phone %d but starts with %d' % (k, p, e.pattern[0]))
            if any(c >= pf.n_base for c in e.pattern + e.repl):
                E.append('error: AltUnits entry %d names a phone id >= %d' % (k, pf.n_base))
            for what, ids in (('pattern', e.pattern), ('replacement list', e.repl)):
                if 0 in ids:
                    E.append('error: AltUnits entry %d: phone id 0 (%s) in its %s; the list is NUL-terminated '
                             'in the stream, so the stream would be corrupt' % (k, pf.names[0] if pf.names else '?', what))
            lo, hi = e.covered_range()
            if len(e.units) < hi - lo:
                E.append('warning: AltUnits entry %d has %d codes for %d covered positions (the engine reads past them)'
                         % (k, len(e.units), hi - lo))
            nrep = sum(1 for c in e.units if c & 0x8000)
            if nrep > len(e.repl):
                E.append('error: AltUnits entry %d needs %d replacement phones, has %d' % (k, nrep, len(e.repl)))
            for c in e.units:
                u = c & 0x1FFF
                if 0 < u <= n_tree_units:
                    E.append('warning: AltUnits entry %d code 0x%04x: unit %d <= nUnits %d is ignored (tree senone kept)'
                             % (k, c, u, n_tree_units))
        return E

    def to_json(self, pf: PhoneFile) -> dict:
        names = pf.names
        out = []
        for k, p, e in self.entries():
            lo, hi = e.covered_range()
            out.append(dict(id=k, first_phone=names[p], flags=e.flags,
                            pattern=[names[c] for c in e.pattern], left=e.left, right=e.right,
                            units=[dict(code='0x%04x' % u, unit=u & 0x1FFF,
                                        op=_ALT_OPS.get(u & 0xE000, 'drop2' if u & 0x2000 else 'unit'))
                                   for u in e.units],
                            covered_positions=[lo, hi],
                            replacement=[names[c] if c < len(names) else c for c in e.repl]))
        return dict(format='ms-altunits', nphones=len(self.blocks), tail_hex=self.tail.hex(), entries=out)

    @classmethod
    def from_json(cls, j: dict, pf: PhoneFile) -> 'AltUnits':
        try:
            blocks: List[List[AltEntry]] = [[] for _ in range(j['nphones'])]
            for ej in j['entries']:
                p = pf.index(ej['first_phone'])
                if p < 0:
                    raise FormatError('AltUnits JSON: unknown phone %r' % ej['first_phone'])
                ids = []
                for x in list(ej['pattern']) + list(ej['replacement']):
                    i = pf.index(x) if isinstance(x, str) else int(x)
                    if i < 0:
                        raise FormatError('AltUnits JSON: unknown phone %r' % x)
                    ids.append(i)
                np_ = len(ej['pattern'])
                blocks[p].append(AltEntry(bytes(ids[:np_]), ej['flags'], ej.get('left'), ej.get('right'),
                                          [int(str(u['code']), 0) for u in ej['units']], bytes(ids[np_:])))
            return cls(blocks, bytes.fromhex(j.get('tail_hex', '')))
        except (KeyError, TypeError, ValueError, IndexError) as ex:
            raise FormatError('bad AltUnits JSON: %r' % ex) from None


# =============================================================================================
#  lookups and the phone -> unit pipeline
# =============================================================================================
def lookup(pf: PhoneFile, tree: TreeImage, phone, left, right, wp=0, state: int = 0) -> int:
    """Tree_Lookup 0x63674184: local senone index (-1 no tree, -2 invalid arguments)."""
    return tree.lookup(pf, phone, left, right, wp, state)


def unit_number(pf: PhoneFile, tree: TreeImage, phone: Union[int, str], local: int) -> int:
    """Inventory unit of (phone, local senone): (uint16)(offsets[p] - nBase + local + 1)."""
    p = pf.index(phone) if isinstance(phone, str) else phone
    if not 0 <= p < pf.n_base:
        raise KeyError('unknown phone %r' % phone)
    return (tree.offsets[p] - pf.n_base + local + 1) & 0xFFFF


def unit_id(pf: PhoneFile, tree: TreeImage, phone: Union[int, str], left: Union[int, str],
            right: Union[int, str], wp=0) -> int:
    """Inventory unit the engine plays for ``phone`` in context (0x636874b1).

    Exactly SIL gives 0 (silence). A phone without a tree gets senone -1 and therefore unit
    offsets[p] - nBase (an engine quirk: 3333 for SILb/SILe in Mary and Mike)."""
    p = pf.index(phone) if isinstance(phone, str) else phone
    if p < 0:
        raise KeyError('unknown phone %r' % phone)
    if p == pf.index('SIL'):
        return 0
    sen = tree.lookup(pf, p, left, right, wp)
    if sen == -2:
        raise ValueError('invalid lookup arguments %r / %r / %r / %r' % (phone, left, right, wp))
    return (tree.offsets[p] - pf.n_base + sen + 1) & 0xFFFF


def unit_map(pf: PhoneFile, tree: TreeImage) -> List[Tuple[int, str, int]]:
    """[(unit, phone, local senone)] for every unit addressed by the trees."""
    out = []
    for p in range(pf.n_base):
        for i in range(tree.n_senones(p)):
            out.append((tree.offsets[p] - pf.n_base + i + 1, pf.names[p], i))
    return out


def rewrite_names(tokens: Iterable[str]) -> List[str]:
    """0x636876b2: DX->T, AW0->AW1, AY0->AY1, EY0->EY1, OY0->OY1 (all voices)."""
    return [ENGINE_NAME_REWRITES.get(t, t) for t in tokens]


def phones_to_units(pf: PhoneFile, tree: TreeImage, senones: SenoneTable, altunits: Optional[AltUnits],
                    tokens: Sequence[str], use_altunits: bool = True) -> List[dict]:
    """The engine's phone -> unit pipeline (0x63687974 without prosody).

    tokens: phone names, '#' = word boundary, '\\\\' = control record (also a boundary).
    Returns one dict per segment: phone, pid, left, right (names), wp, senone, forced, unit,
    dur_mean_ms, gain (Senone defaults) and 'altunits' (entry id) where an override applied."""
    recs = rewrite_names(tokens)
    sil = pf.index('SIL')
    segs: List[dict] = []
    wbflag: List[int] = []
    nph = sum(1 for r in recs if not _is_boundary(r))
    begin = pending_wb = False
    left = sil
    k = 0
    for i, r in enumerate(recs):                      # 0x63687751
        if _is_boundary(r):
            begin = pending_wb = True
            continue
        pid = pf.index(r)
        end = i + 1 < len(recs) and _is_boundary(recs[i + 1])
        wp = 's' if (end and begin) else 'b' if begin else 'e' if end else 0
        nxt = next((r2 for r2 in recs[i + 1:] if not _is_boundary(r2)), None)
        right = pf.index(nxt) if (k + 1 < nph and nxt is not None) else sil
        sen = tree.lookup(pf, pid, left, right, wp, 0) if pid >= 0 else -2
        segs.append(dict(phone=r, pid=pid, left=left, right=right, wp=wp, senone=sen, forced=sen))
        wbflag.append(1 if pending_wb else 0)
        pending_wb = begin = False
        left = pid
        k += 1
    if use_altunits and altunits is not None:
        _apply_altunits(pf, tree, altunits, segs, wbflag)
    sen_by = senones.by_phone()
    names = pf.names
    for s in segs:                                    # 0x636874b1..0x63687503
        f = s['forced'] - 0x10000 if s['forced'] >= 0x8000 else s['forced']
        if s['pid'] == sil:
            s['unit'] = 0
        elif f > tree.n_units:
            s['unit'] = f
        elif not 0 <= s['pid'] < pf.n_base:
            s['unit'] = None                          # the engine would index offsets[-1]
        else:
            s['unit'] = (tree.offsets[s['pid']] - pf.n_base + s['senone'] + 1) & 0xFFFF
        sr = sen_by.get(s['phone'], {}).get(s['senone']) if s['pid'] != sil else None
        s['dur_mean_ms'] = sr.dur_mean if sr else None
        s['gain'] = sr.gain if sr else None
        s['left'] = names[s['left']] if s['left'] >= 0 else None
        s['right'] = names[s['right']] if s['right'] >= 0 else None
    return segs


def _apply_altunits(pf: PhoneFile, tree: TreeImage, alt: AltUnits, segs: List[dict], wbflag: List[int]) -> None:
    """Match (0x63686614 / 0x63685c20), choose (0x636882fc) and apply (0x63685d72) AltUnits,
    including the engine quirks: first-candidate choice, merged adjacent identical matches,
    reads past the units array, unshifted word-boundary flags, offset context-list index."""
    sil = pf.index('SIL')
    s = bytes((x['pid'] & 0xFF) for x in segs)
    n = len(s)
    cands: List[List[int]] = [[] for _ in range(n)]
    blob, ends = alt._blob()
    byid = {k: e for k, _, e in alt.entries()}
    block_base = []
    acc = 0
    for b in alt.blocks:
        block_base.append(acc)
        acc += len(b)
    for pos in range(n):
        if s[pos] >= len(alt.blocks):
            continue
        for j, e in enumerate(alt.blocks[s[pos]]):
            pat = e.pattern
            if len(pat) > n - pos or s[pos:pos + len(pat)] != pat:
                continue
            if e.flags & 0xC:
                # both lists must contain the value (an absent list never matches); the engine
                # indexes the senone array at [2*pos] and [2*pos+len] (pointer already offset)
                sh = [x['forced'] & 0xFFFF for x in segs]
                lv = sh[2 * pos] if 2 * pos < n else None
                rv = sh[2 * pos + len(pat)] if 2 * pos + len(pat) < n else None
                if lv not in (e.left or []) or rv not in (e.right or []):
                    continue
            lo, hi = e.covered_range()
            for kk in range(lo, hi):
                cands[pos + kk].append(block_base[s[pos]] + j + 1)
    # 0x636882fc is a Viterbi whose cost cells start at 0.0 and are only replaced by strictly
    # smaller values, so it degenerates to the first candidate recorded at each position.
    choice = [c[0] if c else 0 for c in cands]

    def code(eid: int, ui: int) -> int:
        e = byid[eid]
        if 0 <= ui < len(e.units):
            return e.units[ui]
        k = ends[eid] + 2 * (ui - len(e.units))      # the engine reads the following blob bytes
        if ui < 0 or k + 2 > len(blob):
            return 0
        return blob[k] | (blob[k + 1] << 8)

    def relookup(c: int) -> None:
        if not 0 <= c < len(segs):
            return
        b = c < len(wbflag) and bool(wbflag[c])
        en = c + 1 < len(segs) and c + 1 < len(wbflag) and bool(wbflag[c + 1])
        wp = 's' if (b and en) else 'b' if b else 'e' if en else 0
        lf = segs[c - 1]['pid'] if c > 0 else sil
        rt = segs[c + 1]['pid'] if c + 1 < len(segs) else sil
        segs[c]['senone'] = tree.lookup(pf, segs[c]['pid'], lf, rt, wp, 0)
        segs[c]['left'], segs[c]['right'], segs[c]['wp'] = lf, rt, wp

    nseg0 = len(segs)
    k = si = 0
    changed = prev_changed = 0
    while k < nseg0:
        eid = choice[k]
        if not eid:
            k += 1
            si += 1
            continue
        e = byid[eid]
        nunits, rep = len(e.units), e.repl
        ri, s0, k0 = 0, si, k
        while True:
            cur = choice[k] if k < len(choice) else 0
            if cur != choice[k0] and ri == len(rep):
                break
            if si >= len(segs):
                break
            ui = si - s0
            c = code(eid, ui)
            if c & 0x2000:                                    # three phones -> one segment
                del segs[si:si + 2]
                k += 2
                if si < len(segs):
                    segs[si]['forced'] = c & 0x1FFF
                changed = 1
                if si >= len(segs):
                    break
            if ui >= nunits or (c & 0x4000 and not c & 0x8000):   # two phones -> one segment
                del segs[si]
                k += 1
                if si < len(segs):
                    segs[si]['forced'] = c & 0x1FFF
                changed = 1
            elif c & 0x8000 and c & 0x4000:                   # substitute the phone
                newp = rep[ri]
                ri += 1
                segs[si]['phone'], segs[si]['pid'] = pf.names[newp], newp
                segs[si]['forced'] = c & 0x1FFF
                changed = 1
            elif c & 0x8000:                                  # insert a phone before
                newp = rep[ri]
                ri += 1
                segs.insert(si, dict(segs[si], phone=pf.names[newp], pid=newp, forced=c & 0x1FFF))
                k -= 1
                changed = 1
            else:                                             # plain forced unit
                segs[si]['forced'] = c & 0x1FFF
            if si < len(segs):
                segs[si]['altunits'] = eid
            if prev_changed or changed:
                relookup(si)
                if changed and si > 0:
                    relookup(si - 1)
            prev_changed, changed = changed, 0
            k += 1
            si += 1


# =============================================================================================
#  builders for new voices
# =============================================================================================
def build_phonefile(names: Sequence[str] = ARPABET_SET, layout: Layout = _DEFAULT_LAYOUT) -> PhoneFile:
    """A PhoneFile with every name as a base phone (type 0, base == id). The ignored nstates column
    is filled like the stock files: 0 consonant/silence, 1 vowel, 2 diphthong."""
    ents = []
    for i, nm in enumerate(names):
        core = nm.rstrip('012')
        col2 = 0 if (nm == core or nm.startswith('+')) else (2 if core in _DIPHTHONGS else 1)
        ents.append(PhoneEntry(nm, 0, col2, i, i))
    return PhoneFile(ents, layout)


def _features_from(template: Optional[TreeImage], template_pf: Optional[PhoneFile], nw: int,
                   pf: PhoneFile) -> Tuple[List[Feature], str, List[int]]:
    """Feature classes for a new image: re-encoded by phone name from a template image (when its
    PhoneFile is given), copied verbatim (same PhoneFile), or the five word-boundary classes."""
    if template is not None and template.fea is not None:
        if template_pf is None:
            return [Feature(f.name, f.mask) for f in template.fea.features], template.fea.path, list(template.fea.wb_ids)
        out = []
        for f in template.fea.features:
            ws = [0] * nw
            for p in template.phone_bits(f.mask, template_pf):
                i = pf.index(template_pf.names[p])
                if i >= 0:
                    ws[(i + 4) >> 5] |= 1 << ((i + 4) & 31)
            ws[0] |= f.mask[0] & 0xF
            out.append(Feature(f.name, ws))
        return out, template.fea.path, list(template.fea.wb_ids)
    feats = [Feature(nm, [bit] + [0] * (nw - 1)) for nm, bit in
             (('WDBNDRY_B', 1), ('WDBNDRY_E', 2), ('WDBNDRY_S', 4), ('WDBNDRY_EorS', 6), ('WDBNDRY_WWT', 8))]
    return feats, 'voiceforge.fea', [0, 1, 2, 3, 4]


def build_decision_list_tree(pf: PhoneFile, rules: Dict[str, List[dict]],
                             template: Optional[TreeImage] = None, template_pf: Optional[PhoneFile] = None,
                             no_tree: Sequence[str] = ('SIL',), nwords: Optional[int] = None,
                             tree_dir: str = 'voiceforge', tree_ext: str = 'tree') -> TreeImage:
    """Author a TreeImage without CART training.

    rules: {phone: [rule, ...]}; each rule becomes one senone/unit of that phone, in order. A rule
    is a dict with optional "wp" (list of 'B','E','S','I'), "left" and "right" (lists of phone
    names, feature names or '!name'), or "any_of": [conjunctions...]. The first matching rule wins;
    the last rule of a phone is its default (its condition is ignored). Phones missing from
    ``rules`` get one context-free unit; phones in ``no_tree`` and silence-like names ('+...',
    'SIL...') get no tree. Each tree is a right-branching decision list whose leaf k is rule k.
    ``template`` (+ ``template_pf``): an image whose feature classes (VOWEL, NASAL, ...) are
    re-encoded by phone name so rules can use them."""
    nw = nwords or max(2, (pf.n_base + 4 + 31) // 32)
    n = pf.n_base
    if n + 4 > 32 * nw:
        raise FormatError('%d phones need at least %d mask words' % (n, (n + 4 + 31) // 32))
    feats, path, wb = _features_from(template, template_pf, nw, pf)
    t = TreeImage()
    t.fea = FeatureSet(path, nw, wb, feats)
    t.tree_dir, t.tree_ext = tree_dir, tree_ext
    t.n_phonefile, t.ntrees, t.offsets = n, [1] * n, [n]
    featmap = {f.name: f for f in feats}
    rowcache: Dict[tuple, int] = {}
    for p in range(n):
        nm = pf.names[p]
        if nm in no_tree or is_silence_like(nm):
            t.trees.append([Tree(0, [])])
            t.offsets.append(t.offsets[-1])
            continue
        rl = list(rules.get(nm) or [{}])
        k = len(rl)
        nodes: List[Node] = []
        for i, r in enumerate(rl[:-1]):
            qids = []
            for conj in (r.get('any_of') or [r]):
                row = tuple(t.compile_row(conj, pf, featmap))
                if row not in rowcache:
                    rowcache[row] = len(t.rows)
                    t.rows.append(list(row))
                qids.append(rowcache[row])
            here = len(nodes)
            nodes.append(Node(here + 1, here + 2, -1, qids))
            nodes.append(Node(-1, i, i))
        nodes.append(Node(-1, k - 1, k - 1))
        t.trees.append([Tree(k, nodes)])
        t.offsets.append(t.offsets[-1] + k)
    t.n_units = t.hdr_0c = t.offsets[-1] - n
    t.sil_index = pf.index('SIL')
    t.hash_index = pf.index('#')
    t.fea.declared_size = t.required_feature_size()
    t.declared_nnodes, t.declared_nshorts = t.total_nodes(), t.total_shorts()
    return t


def build_trivial_tree(pf: PhoneFile, template: Optional[TreeImage] = None,
                       template_pf: Optional[PhoneFile] = None, no_tree: Sequence[str] = ('SIL',)) -> TreeImage:
    """One context-free unit per phone."""
    return build_decision_list_tree(pf, {}, template=template, template_pf=template_pf, no_tree=no_tree)


def build_senones(pf: PhoneFile, tree: TreeImage, dur_ms: Optional[dict] = None, dur_sd: Optional[dict] = None,
                  e: float = 13.0) -> SenoneTable:
    """Senone records matching ``tree``: one per leaf, PhoneFile order, index 1..K.

    dur_ms / dur_sd: {phone: value or [value per senone]} (defaults 80 / 20 ms). e1 = e2 = ``e``
    so the default amplitude sqrt(exp(e1 - e2)) is exactly 1."""
    recs = []
    for p in range(pf.n_base):
        nm = pf.names[p]
        for i in range(tree.n_senones(p)):
            def pick(d: Optional[dict], default: float) -> float:
                v = (d or {}).get(nm, default)
                return float(v[i] if isinstance(v, (list, tuple)) else v)
            recs.append(SenoneRecord(nm, i + 1, pick(dur_ms, 80.0), pick(dur_sd, 20.0), e, e))
    return SenoneTable(recs)
