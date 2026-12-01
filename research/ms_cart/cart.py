#!/usr/bin/env python3
"""
cart.py -- Microsoft TTS "Whistler" voices (msttssyn.dll, "Microsoft Speech Build 4.0.4.2512")
           CART slice: PhoneFile, Senone, TreeImage (binary CART image), AltUnits.

Parses and re-serialises (byte-identical) the four .vce streams that map a phone sequence to
Inventory units, dumps the decision trees (text + JSON, JSON compiles back to the exact bytes),
and re-implements the engine's lookup:

    Tree_Lookup(tree, phone, left, right, wordpos, state)        msttssyn!0x63674184
    unit = offsets[phone] - nBasePhones + senone + 1              msttssyn!0x636874d9
    AltUnits phrase overrides                                     msttssyn!0x63686614 / 0x63685d72

numpy is used only for the vectorised whole-context tables (lookup_table); everything else is
pure Python.  See G:\\MS Agent Beginner Pack V2\\Voices\\Decompiled\\notes\\ms-cart.md for the spec.

CLI (run with `py -I cart.py ...`):
  cart.py dump      <voice> [outdir]       write text/JSON dumps of all four streams
  cart.py roundtrip <voice>                parse+serialise each stream, compare bytes
  cart.py lookup    <voice> PHONE LEFT RIGHT [WP] [STATE]   WP in {0,b,e,s}
  cart.py units     <voice> "# HH EH0 L OW1 # ..."          full phone->unit pipeline
  cart.py compile   <tree.json> <out.bin> [--phonefile PhoneFile.bin]   JSON -> TreeImage bytes
  cart.py oracle    <voice> <oracle.bin>    compare every (phone,left,right,wp) with engine output
  cart.py selftest  [voice ...]             run all checks on the real files (+ engine oracle data)
Authoring API: build_phonefile, build_decision_list_tree, build_trivial_tree, build_senones, unit_map.
<voice> is a .vce file, a directory of dumped streams (…\\streams\\sam.vce), or one of the
names sam / female / male (resolved against the default Decompiled\\streams folder).
"""
import argparse
import json
import math
import os
import re
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DECOMPILED = r'G:\MS Agent Beginner Pack V2\Voices\Decompiled'
STREAMS_DIR = os.path.join(DECOMPILED, 'streams')
OUT_DIR = os.path.join(DECOMPILED, 'research_out', 'ms_cart')
VOICES = ('sam', 'female', 'male')

# word-position codes, exactly as Tree_Lookup (0x63674184) converts its 5th argument
WP_CHAR_TO_BIT = {'b': 1, 'B': 1, 'e': 2, 'E': 2, 's': 4, 'S': 4, 0: 8, '0': 8, '': 8, None: 8}
WP_BIT_NAMES = {1: 'B', 2: 'E', 4: 'S', 8: 'I'}   # Begin / End / Single-phone word / word-Internal

# name rewrites applied to every input phone before any lookup (0x636876b2)
ENGINE_NAME_REWRITES = {'DX': 'T', 'AW0': 'AW1', 'AY0': 'AY1', 'EY0': 'EY1', 'OY0': 'OY1'}


class FormatError(ValueError):
    pass


# =============================================================================================
#  small binary helpers
# =============================================================================================
class _Rd:
    """Cursor over bytes.  TreeImage is big-endian (every int is byte-swapped by the loader)."""

    def __init__(self, data, endian='>'):
        self.d = data
        self.p = 0
        self.e = endian

    def i32(self):
        if self.p + 4 > len(self.d):
            raise FormatError('truncated at %d' % self.p)
        v = struct.unpack_from(self.e + 'i', self.d, self.p)[0]
        self.p += 4
        return v

    def u32(self):
        return self.i32() & 0xFFFFFFFF

    def i16(self):
        if self.p + 2 > len(self.d):
            raise FormatError('truncated at %d' % self.p)
        v = struct.unpack_from(self.e + 'h', self.d, self.p)[0]
        self.p += 2
        return v

    def u8(self):
        v = self.d[self.p]
        self.p += 1
        return v

    def raw(self, n):
        if self.p + n > len(self.d):
            raise FormatError('truncated at %d' % self.p)
        v = self.d[self.p:self.p + n]
        self.p += n
        return v

    def cstr(self):
        e = self.d.find(b'\0', self.p)
        if e < 0:
            raise FormatError('unterminated string at %d' % self.p)
        v = self.d[self.p:e]
        self.p = e + 1
        return v.decode('latin-1')


class _Wr:
    def __init__(self, endian='>'):
        self.b = bytearray()
        self.e = endian

    def i32(self, v):
        if v > 0x7FFFFFFF:
            v -= 1 << 32
        self.b += struct.pack(self.e + 'i', v)

    def i16(self, v):
        if v > 0x7FFF:
            v -= 1 << 16
        self.b += struct.pack(self.e + 'h', v)

    def u8(self, v):
        self.b.append(v & 0xFF)

    def raw(self, b):
        self.b += b

    def cstr(self, s):
        self.b += s.encode('latin-1') + b'\0'


# =============================================================================================
#  PhoneFile  (text, CRLF lines "NAME type nstates base id")
# =============================================================================================
class PhoneEntry:
    """One PhoneFile line, parsed by sscanf("%s%d%d%d%d") at 0x6367f858.

    type     col1: 0 = base (context-independent) phone -> counted in nBasePhones (table+0x28);
                   -2 = multi-state phone, expanded by the loader into NAME(1)..NAME(n-1)
                   (type 1000+k); anything else is stored but not counted.
    nstates  col2: only used when type == -2 (state count).  For type 0 the engine IGNORES it
                   (the shipped files hold 0 = consonant/silence, 1 = monophthong, 2 = diphthong).
    base     col3: id of the base phone (== id for a base phone; byte).  An entry whose base != id
                   is a context-dependent alias whose name is parsed as BASE(LEFT,RIGHT)POS.
    id       col4: index of the entry (array index; must equal the line number).
    """
    __slots__ = ('name', 'type', 'nstates', 'base', 'id', 'raw')

    def __init__(self, name, type=0, nstates=0, base=None, id=None, raw=None):
        self.name, self.type, self.nstates = name, type, nstates
        self.base = base if base is not None else id
        self.id, self.raw = id, raw

    def fields(self):
        return (self.name, self.type, self.nstates, self.base, self.id)

    def to_dict(self):
        return dict(name=self.name, type=self.type, nstates=self.nstates, base=self.base, id=self.id)


class PhoneFile:
    def __init__(self, entries, layout=None, trailer=b''):
        self.entries = list(entries)
        # layout: (name_field_width, end column of col1, col2, col3, col4) used for new lines
        self.layout = layout or (14, 15, 20, 25, 30)
        self.trailer = trailer          # bytes after the last CRLF (none in shipped files)

    # -- engine view -------------------------------------------------------------------------
    @property
    def names(self):
        out = [None] * (max(e.id for e in self.entries) + 1 if self.entries else 0)
        for e in self.entries:
            out[e.id] = e.name
        return out

    @property
    def n_base(self):
        """table+0x28: number of type-0 entries (the tree/senone/AltUnits phone count)."""
        return sum(1 for e in self.entries if e.type == 0)

    def index(self, name):
        """0x6367fb1e: exact (case-sensitive hash) name -> id, -1 if absent."""
        for e in self.entries:
            if e.name == name:
                return e.id
        return -1

    def name_of(self, idx):
        return self.names[idx]

    # -- parse / serialise -------------------------------------------------------------------
    @classmethod
    def parse(cls, data):
        text = data.decode('latin-1')
        if '\0' in text:
            text = text[:text.index('\0')]   # engine stops at NUL (buffer is size+1, NUL-terminated)
        parts = text.split('\r\n')
        trailer = parts.pop() if parts else ''
        entries = []
        layout = None
        for line in parts:
            toks = line.split()
            if len(toks) != 5:
                raise FormatError('PhoneFile line needs 5 fields: %r' % line)
            nm = toks[0]
            vals = [int(t) for t in toks[1:]]
            entries.append(PhoneEntry(nm, vals[0], vals[1], vals[2], vals[3], raw=line))
            if layout is None:
                ends = [m.end() for m in re.finditer(r'\S+', line)]
                starts = [m.start() for m in re.finditer(r'\S+', line)]
                layout = (starts[1],) + tuple(ends[1:])
        return cls(entries, layout, trailer.encode('latin-1'))

    def format_line(self, e):
        w0, *ends = self.layout
        s = e.name.ljust(w0)
        if len(s) > w0 or (len(e.name) == w0):
            s = e.name + ' '
        for v, end in zip((e.type, e.nstates, e.base, e.id), ends):
            t = str(v)
            pad = max(1 if not s.endswith(' ') else 0, end - len(s) - len(t))
            s += ' ' * pad + t
        return s

    def to_bytes(self):
        lines = []
        for e in self.entries:
            if e.raw is not None:
                toks = e.raw.split()
                if toks and (toks[0], *map(int, toks[1:])) == e.fields():
                    lines.append(e.raw)
                    continue
            lines.append(self.format_line(e))
        return ('\r\n'.join(lines) + '\r\n').encode('latin-1') + self.trailer

    def validate(self):
        errs = []
        for i, e in enumerate(self.entries):
            if e.id != i:
                errs.append('line %d has id %d (loader uses id as array index; ids must be 0..n-1 in order)' % (i, e.id))
            if e.type == 0 and e.base != e.id:
                errs.append('%s: base phone must have base == id' % e.name)
            if not (0 <= e.base < 256):
                errs.append('%s: base must fit a byte' % e.name)
        if self.index('SIL') < 0:
            errs.append('no SIL phone (required: TreeImage SIL check, context substitution)')
        return errs

    def to_json(self):
        return dict(format='ms-whistler-phonefile', layout=list(self.layout),
                    entries=[e.to_dict() for e in self.entries])

    @classmethod
    def from_json(cls, j):
        return cls([PhoneEntry(d['name'], d['type'], d['nstates'], d['base'], d['id']) for d in j['entries']],
                   tuple(j.get('layout') or (14, 15, 20, 25, 30)))


# =============================================================================================
#  Senone  (LE: int32 count, count x {char name[8]; int32 idx(1-based); float32 x4})
# =============================================================================================
SENONE_REC = struct.Struct('<8si4f')


class SenoneRecord:
    """Per-senone statistics (one record per tree leaf).

    dur_mean  [0]  mean duration in ms -> seg duration = rate * dur_mean * factor / 1000
                   (0x636873e1..0x6368741c, also returned by 0x63687ffd)
    dur_sd    [1]  loaded into the engine table (+4) but never read by the synthesis code found
    lp_target [2]  log-power value A (engine keeps A at +8 and exp(A-B) at +0xc)
    lp_unit   [3]  log-power value B; amplitude gain applied per segment = sqrt(exp(A - B))
                   (0x63687341..0x6368738a).  A ~ B ~ 13..17 (ln of mean-square sample value).
    """
    __slots__ = ('phone', 'index', 'dur_mean', 'dur_sd', 'lp_target', 'lp_unit', 'name_raw')

    def __init__(self, phone, index, dur_mean, dur_sd, lp_target, lp_unit, name_raw=None):
        self.phone, self.index = phone, index
        self.dur_mean, self.dur_sd, self.lp_target, self.lp_unit = dur_mean, dur_sd, lp_target, lp_unit
        self.name_raw = name_raw

    def gain(self):
        return math.sqrt(math.exp(self.lp_target - self.lp_unit))


class SenoneTable:
    def __init__(self, records, declared_count=None):
        self.records = list(records)
        self.declared_count = declared_count

    @classmethod
    def parse(cls, data):
        n = struct.unpack_from('<i', data, 0)[0]
        if 4 + n * SENONE_REC.size != len(data):
            raise FormatError('Senone: %d records do not fill %d bytes' % (n, len(data)))
        recs = []
        for i in range(n):
            nm, idx, a, b, c, d = SENONE_REC.unpack_from(data, 4 + i * SENONE_REC.size)
            name = nm.split(b'\0')[0].decode('latin-1')
            raw = nm if nm != name.encode('latin-1').ljust(8, b'\0') else None
            recs.append(SenoneRecord(name, idx, a, b, c, d, raw))
        return cls(recs, n)

    def to_bytes(self):
        out = bytearray(struct.pack('<i', len(self.records)))
        for r in self.records:
            nm = r.name_raw if r.name_raw is not None else r.phone.encode('latin-1')
            if len(nm) > 8 or (r.name_raw is None and len(nm) > 7):
                raise FormatError('Senone phone name too long: %r' % r.phone)
            out += SENONE_REC.pack(nm.ljust(8, b'\0'), r.index, r.dur_mean, r.dur_sd, r.lp_target, r.lp_unit)
        return bytes(out)

    def by_phone(self):
        d = {}
        for r in self.records:
            d.setdefault(r.phone, {})[r.index - 1] = r
        return d

    def get(self, phone, local):
        """engine table entry [phone][local] (local = 0-based tree leaf value)."""
        return self.by_phone().get(phone, {}).get(local)

    def to_json(self):
        return dict(format='ms-whistler-senone', count=len(self.records),
                    fields=['phone', 'index(1-based)', 'dur_mean_ms', 'dur_sd_ms', 'lp_target', 'lp_unit'],
                    records=[[r.phone, r.index, r.dur_mean, r.dur_sd, r.lp_target, r.lp_unit] for r in self.records])

    @classmethod
    def from_json(cls, j):
        return cls([SenoneRecord(*rec) for rec in j['records']])


# =============================================================================================
#  TreeImage  (big-endian binary CART image, loader 0x63673312, lookup 0x63674184)
# =============================================================================================
class Feature:
    """A named phone class from the training feature file (standard.fea).  mask = nwords
    32-bit words, bit layout identical to a question mask: bits 0..3 word position
    (1=B 2=E 4=S 8=I), bits 4..4+nstate-1 state ids, phone p at bit p+nstate+4."""
    __slots__ = ('name', 'mask')

    def __init__(self, name, mask):
        self.name, self.mask = name, list(mask)


class FeatureSet:
    def __init__(self, path, nwords, wb_ids, features, declared_size=None):
        self.path = path
        self.nwords = nwords
        self.wb_ids = list(wb_ids)      # 5 feature indices: WDBNDRY_B,E,S,EorS,WWT (engine adds 400)
        self.features = list(features)
        self.declared_size = declared_size

    def alloc_size(self):
        """bytes the loader really needs (it callocs declared_size + 8)."""
        return (0x2C + len(self.features) * 8 + len(self.features) * self.nwords * 4 +
                len(self.path) + 1 + sum(len(f.name) + 1 for f in self.features))

    @property
    def n_stateid(self):
        return sum(1 for f in self.features if f.name[:7].upper() == 'STATEID')


class Node:
    """Tree node.  File: int16 yes, int16 no, int16 extra [+ int16 question list, -1 terminated
    when yes >= 0].  yes < 0 => leaf, value `no` = 0-based senone index within the phone
    (extra == value in all shipped data; ignored by the lookup).  Internal: if ANY listed question
    row matches go to node[yes] else node[no] (indices local to the tree)."""
    __slots__ = ('yes', 'no', 'extra', 'questions')

    def __init__(self, yes, no, extra, questions=None):
        self.yes, self.no, self.extra = yes, no, extra
        self.questions = questions if yes >= 0 else None

    @property
    def is_leaf(self):
        return self.yes < 0


class Tree:
    """One tree slot: int16 nNodes, int16 nLeaves(informational), then nNodes nodes."""
    __slots__ = ('n_leaves', 'nodes')

    def __init__(self, n_leaves, nodes):
        self.n_leaves, self.nodes = n_leaves, list(nodes)


class TreeImage:
    def __init__(self):
        self.flags = 0               # tree+0x20; bit1: own phone list+map, 3rd (centre) mask; bit0: 2 extra masks
        self.neg_header = False      # flags were given as a negative first int
        self.fea = None              # FeatureSet or None
        self.img_phones = None       # list[str] if flags & 2
        self.phone_map = None        # list[int] (PhoneFile id -> image phone) if flags & 2
        self.tree_dir = ''
        self.tree_ext = ''
        self.n_phonefile = 0         # must equal PhoneFile nBasePhones
        self.ntrees = []             # per image phone: number of trees (HMM states)
        self.offsets = []            # nph+1 cumulative senone ids (offsets[0] = nph)
        self.n_units = 0             # tree+0x08: AltUnits forced units must be > this
        self.hdr_0c = 0              # tree+0x0c: == n_units in shipped data, use unknown
        self.no_wordpos = 0          # tree+0x14: !=0 => word position forced to I
        self.sil_index = -1          # tree+0x18: must equal PhoneFile index of "SIL"
        self.hash_index = -1         # tree+0x1c: must equal PhoneFile index of "#" (or -1)
        self.rows = []               # question rows (rowlen uint32 words each)
        self.trees = []              # per image phone: list[Tree]
        self.declared_nnodes = None
        self.declared_nshorts = None

    # -- derived --------------------------------------------------------------------------
    @property
    def nph(self):
        return len(self.ntrees)

    @property
    def nwords(self):
        return self.fea.nwords if self.fea else 0

    @property
    def rowlen(self):
        nw = self.nwords
        return 2 * nw + (nw if self.flags & 2 else 0) + (2 * nw if self.flags & 1 else 0)

    @property
    def nstate(self):
        """fea+0x20 after loading: max(ntrees) when STATEID features exist, else 0."""
        if self.fea and self.fea.n_stateid:
            return max(self.ntrees) if self.ntrees else 0
        return 0

    def required_feature_size(self):
        """minimum value of the leading size field: the loader callocs size+8 bytes and, in STATEID
        mode, additionally shifts all strings up by 4*nstate bytes (0x636737ec..0x63673875)."""
        if self.fea is None:
            return 0
        return self.fea.alloc_size() - 8 + 4 * self.nstate

    def trees_in_file(self, p):
        if self.fea is None:
            return 0
        return 1 if self.fea.n_stateid else self.ntrees[p]

    def total_nodes(self):
        return sum(len(t.nodes) for ts in self.trees for t in ts)

    def total_shorts(self):
        return sum(len(n.questions) + 1 for ts in self.trees for t in ts for n in t.nodes if not n.is_leaf)

    # -- parse ---------------------------------------------------------------------------
    @classmethod
    def parse(cls, data, n_phonefile=None):
        """Mirror of 0x63673312 / 0x63673dc2.  n_phonefile (PhoneFile nBasePhones) is needed only
        when flags & 2 is clear; it is cross-checked against the value stored in the image."""
        t = cls()
        r = _Rd(data, '>')
        v = r.i32()
        if v < 0:
            t.flags, t.neg_header = -v, True
            v = r.i32()
        if v != 0:
            nw = r.i32()
            path = r.cstr()
            nfeat = r.i32()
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
        else:
            if n_phonefile is None:
                n_phonefile = cls._peek_nph(data, r.p, t.fea is not None)
            nph = n_phonefile
        if t.flags & 2:
            if n_phonefile is None:
                raise FormatError('flags&2 image: pass n_phonefile')
            t.phone_map = [b if b < 128 else b - 256 for b in r.raw(n_phonefile)]
        if t.fea is not None:
            t.tree_dir = r.cstr()
            t.tree_ext = r.cstr()
        t.n_phonefile = r.i32()
        if n_phonefile is not None and t.n_phonefile != n_phonefile:
            raise FormatError('TreeImage phone count %d != PhoneFile %d (engine fails E_FAIL)' % (t.n_phonefile, n_phonefile))
        t.ntrees = list(r.raw(nph))
        if t.fea is not None:
            t.offsets = [r.i32() for _ in range(nph + 1)]
        t.n_units, t.hdr_0c, t.no_wordpos, t.sil_index, t.hash_index = (r.i32() for _ in range(5))
        if t.fea is not None:
            nq = r.i32()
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
    def _peek_nph(data, pos, has_fea):
        r = _Rd(data, '>')
        r.p = pos
        if has_fea:
            r.cstr()
            r.cstr()
        return r.i32()

    # -- serialise -----------------------------------------------------------------------
    def to_bytes(self, keep_declared=True):
        w = _Wr('>')
        size = 0
        if self.fea is not None:
            size = self.fea.declared_size if (keep_declared and self.fea.declared_size) else self.required_feature_size()
        if self.flags:                      # a negative first int carries the flags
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
            w.i32(len(self.img_phones))
            for s in self.img_phones:
                w.cstr(s)
            w.raw(bytes(x & 0xFF for x in self.phone_map))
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
            nn = self.declared_nnodes if (keep_declared and self.declared_nnodes is not None) else self.total_nodes()
            ns = self.declared_nshorts if (keep_declared and self.declared_nshorts is not None) else self.total_shorts()
            w.i32(nn)
            w.i32(ns)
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

    # -- validation (constraints of the engine loader / lookup) ---------------------------
    def validate(self, pf=None):
        errs = []
        if self.fea is not None:
            if (self.fea.declared_size or 0) < self.required_feature_size():
                errs.append('feature block size %s too small (needs >= %d): heap overflow in loader'
                            % (self.fea.declared_size, self.required_feature_size()))
            for f in self.fea.features:
                if f.name[:7].upper() == 'STATEID':
                    try:
                        k = int(f.name[7:] or '0')
                    except ValueError:
                        k = 0
                    if not (0 <= k < self.nstate):
                        errs.append('%s: state id must be < max(ntrees)=%d (loader writes fea+0x1c[id])' % (f.name, self.nstate))
            maxbit = self.nwords * 32
            if self.nstate + 4 + (pf.n_base if pf else self.n_phonefile) > maxbit:
                errs.append('phones do not fit in %d-bit masks' % maxbit)
            if self.total_shorts() > 0xFFFF:
                errs.append('question pool %d shorts > 65535 (node pool offset is uint16)' % self.total_shorts())
            if self.declared_nnodes is not None and self.declared_nnodes != self.total_nodes():
                errs.append('declared node count %d != %d' % (self.declared_nnodes, self.total_nodes()))
            if self.declared_nshorts is not None and self.declared_nshorts != self.total_shorts():
                errs.append('declared short count %d != %d' % (self.declared_nshorts, self.total_shorts()))
            if self.offsets and self.offsets[0] != self.nph:
                errs.append('offsets[0]=%d (shipped data: == number of phones)' % self.offsets[0])
            for p, ts in enumerate(self.trees):
                nsen = self.offsets[p + 1] - self.offsets[p]
                for tr in ts:
                    if len(tr.nodes) > 0x7FFF:
                        errs.append('phone %d: >32767 nodes' % p)
                    for i, n in enumerate(tr.nodes):
                        if n.is_leaf:
                            if not (0 <= n.no < max(nsen, 1)):
                                errs.append('phone %d node %d leaf %d outside 0..%d' % (p, i, n.no, nsen - 1))
                        else:
                            for c in (n.yes, n.no):
                                if not (0 <= c < len(tr.nodes)):
                                    errs.append('phone %d node %d child %d out of range' % (p, i, c))
                            for q in n.questions:
                                if q >= len(self.rows):
                                    errs.append('phone %d node %d question %d out of range' % (p, i, q))
        if pf is not None:
            if self.n_phonefile != pf.n_base:
                errs.append('n_phonefile %d != PhoneFile base phones %d' % (self.n_phonefile, pf.n_base))
            if self.sil_index != pf.index('SIL'):
                errs.append('sil_index %d != PhoneFile SIL %d (engine refuses the voice)' % (self.sil_index, pf.index('SIL')))
            if self.hash_index != pf.index('#'):
                errs.append('hash_index %d != PhoneFile "#" %d (engine refuses the voice)' % (self.hash_index, pf.index('#')))
        return errs

    # -- the engine lookup (0x63674184) --------------------------------------------------
    def _context_index(self, pf_names, idx, wpbit, is_right):
        nm = pf_names[idx]
        if nm.startswith('+') or nm[:3].upper() == 'SIL':
            return self.sil_index
        if is_right and self.hash_index >= 0 and wpbit in (2, 4):
            return self.hash_index
        return idx

    def lookup(self, pf, phone, left, right, wp=0, state=0, trace=None):
        """Exact re-implementation of msttssyn!0x63674184.
        phone/left/right: PhoneFile ids or names.  wp: 0 (word-internal) or 'b','e','s'.
        Returns the 0-based senone index within `phone` (tree leaf value), -1 if the phone has
        no tree, -2 for invalid arguments (exactly like the engine)."""
        names = pf.names
        n = pf.n_base
        phone, left, right = (pf.index(x) if isinstance(x, str) else x for x in (phone, left, right))
        if not (0 <= phone < n and 0 <= left < n and 0 <= right < n):
            return -2
        tp = self.phone_map[phone] if self.phone_map is not None else phone
        if state < 0 or state >= self.ntrees[tp]:
            return -2
        ts = self.trees[tp]
        tr = ts[0] if self.fea.n_stateid else ts[state]     # STATEID images share one tree per phone
        if len(tr.nodes) == 0:
            return -1
        if wp not in WP_CHAR_TO_BIT:
            return -2
        wpm = WP_CHAR_TO_BIT[wp]
        if self.no_wordpos:
            wpm = 8
        lft = self._context_index(names, left, wpm, False)
        rgt = self._context_index(names, right, wpm, True)
        ns = self.nstate
        nw = self.nwords
        lb, rb = lft + ns + 4, rgt + ns + 4
        lw, lm = lb >> 5, 1 << (lb & 31)
        rw, rm = (rb >> 5) + nw, 1 << (rb & 31)
        cw = cm = None
        if self.flags & 2:
            cb = phone + ns + 4
            cw, cm = (cb >> 5) + 2 * nw, 1 << (cb & 31)
        if ns:
            wpm |= 1 << (state + 4)
        node = tr.nodes[0]
        idx = 0
        rows = self.rows
        while not node.is_leaf:
            nxt = node.no
            hit = None
            for q in node.questions:
                row = rows[q]
                if (wpm & row[0]) == wpm and row[lw] & lm and row[rw] & rm and (cw is None or row[cw] & cm):
                    nxt = node.yes
                    hit = q
                    break
            if trace is not None:
                trace.append((idx, hit))
            idx = nxt
            node = tr.nodes[idx]
        if trace is not None:
            trace.append((idx, 'leaf'))
        return node.no

    def lookup_table(self, pf, phone, state=0):
        """Vectorised lookup for ALL (left, right, wp) of one phone and state.
        Returns numpy int16 array [left, right, 4] with wp order (0,'b','e','s')."""
        import numpy as np
        names = pf.names
        n = pf.n_base
        out = np.full((n, n, 4), -2, np.int16)
        tp = self.phone_map[phone] if self.phone_map is not None else phone
        if state < 0 or state >= self.ntrees[tp]:
            return out
        ts = self.trees[tp]
        tr = (ts[0] if self.fea.n_stateid else ts[state]) if ts else None
        if tr is None or not tr.nodes:
            out[:] = -1
            return out
        wpbits = np.array([8, 1, 2, 4], np.int64)
        if self.no_wordpos:
            wpbits[:] = 8
        if self.nstate:
            wpbits = wpbits | (1 << (state + 4))
        L, R, W = np.meshgrid(np.arange(n), np.arange(n), np.arange(4), indexing='ij')
        L, R, W = L.ravel(), R.ravel(), W.ravel()
        wpm = wpbits[W]
        lmap = np.array([self._context_index(names, i, 8, False) for i in range(n)])
        rmap_i = np.array([self._context_index(names, i, 8, True) for i in range(n)])
        rmap_e = np.array([self._context_index(names, i, 2, True) for i in range(n)])
        lft = lmap[L]
        wpbase = wpm & 0xF
        rgt = np.where((wpbase == 2) | (wpbase == 4), rmap_e[R], rmap_i[R])
        ns, nw = self.nstate, self.nwords
        lb, rb = lft + ns + 4, rgt + ns + 4
        rows = np.array(self.rows, dtype=np.uint32).astype(np.int64) if self.rows else np.zeros((0, self.rowlen), np.int64)
        cur = np.zeros(L.shape[0], np.int64)
        res = np.full(L.shape[0], -32768, np.int64)
        active = np.ones(L.shape[0], bool)
        nodes = tr.nodes
        # breadth-first partition of the context set
        frontier = {0: np.arange(L.shape[0])}
        while frontier:
            nf = {}
            for ni, sel in frontier.items():
                nd = nodes[ni]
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
                        nf[child] = np.concatenate([nf[child], s2]) if child in nf else s2
            frontier = nf
        out[L, R, W] = res.astype(np.int16)
        return out

    # -- human-readable questions --------------------------------------------------------
    def phone_bits(self, words, pf, word_offset=0):
        """Decode the phone set of a mask (words[word_offset:word_offset+nwords])."""
        ns = self.nstate
        out = []
        for p in range(pf.n_base):
            b = p + ns + 4
            if (words[word_offset + (b >> 5)] >> (b & 31)) & 1:
                out.append(p)
        return out

    def phones_to_words(self, phones, pf, wpbits=0, statebits=0):
        ws = [0] * self.nwords
        ns = self.nstate
        for p in phones:
            pi = pf.index(p) if isinstance(p, str) else p
            if pi < 0:
                raise FormatError('unknown phone %r' % p)
            b = pi + ns + 4
            ws[b >> 5] |= 1 << (b & 31)
        ws[0] |= wpbits & 0xF
        ws[0] |= (statebits << 4)
        return ws

    def _set_name(self, ids, pf, cache):
        n = pf.n_base
        key = tuple(ids)
        if key in cache:
            return cache[key]
        names = pf.names
        s = set(ids)
        if len(s) == n:
            res = '*'
        elif not s:
            res = '{}'
        else:
            res = None
            if self.fea:
                for f in self.fea.features:
                    fs = set(self.phone_bits(f.mask, pf))
                    if fs == s:
                        res = f.name
                        break
                if res is None:
                    comp = set(range(n)) - s
                    for f in self.fea.features:
                        fs = set(self.phone_bits(f.mask, pf))
                        if fs and fs == comp:
                            res = '!' + f.name
                            break
            if res is None:
                if len(s) > n // 2:
                    res = '*-{' + ' '.join(names[i] for i in sorted(set(range(n)) - s)) + '}'
                else:
                    res = '{' + ' '.join(names[i] for i in sorted(s)) + '}'
        cache[key] = res
        return res

    def describe_row(self, q, pf, cache=None):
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

    def dump_text(self, pf, senones=None):
        names = pf.names
        out = []
        cache = {}
        out.append('# TreeImage dump (msttssyn binary CART v1).  flags=%d  features=%d  nwords=%d  rows=%d'
                   % (self.flags, len(self.fea.features) if self.fea else 0, self.nwords, len(self.rows)))
        if self.fea:
            out.append('# feature file: %s   tree dir: %s   ext: %s' % (self.fea.path, self.tree_dir, self.tree_ext))
        out.append('# n_units=%d hdr_0c=%d no_wordpos=%d SIL=%d #=%d nodes=%d shorts=%d'
                   % (self.n_units, self.hdr_0c, self.no_wordpos, self.sil_index, self.hash_index,
                      self.total_nodes(), self.total_shorts()))
        out.append('# A node "? q1 | q2 ..." goes to YES when ANY question row matches.  Row = WP & L & R.')
        out.append('# WP: B=word-initial E=word-final S=single-phone word I=word-internal.  Leaf -> senone '
                   'local index, global id, Inventory unit = offsets[p]-nph+local+1')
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
                out.append('')
                lo = self.offsets[p] if self.offsets else 0
                out.append('## TREE %s (phone %d, state %d): %d nodes, %d leaves, global senones %d..%d, units %d..%d'
                           % (pname, p, s, len(tr.nodes), tr.n_leaves, lo, lo + tr.n_leaves - 1,
                              lo - self.nph + 1, lo - self.nph + tr.n_leaves))
                if not tr.nodes:
                    out.append('  (no tree: lookup returns -1)')
                    continue

                def rec(i, depth):
                    nd = tr.nodes[i]
                    ind = '  ' * depth
                    if nd.is_leaf:
                        sr = sb.get(pname, {}).get(nd.no)
                        st = (' dur=%.1fms sd=%.1f gain=%.3f' % (sr.dur_mean, sr.dur_sd, sr.gain())) if sr else ''
                        out.append('%s-> leaf %d (senone %d, unit %d)%s' % (ind, nd.no, lo + nd.no, lo - self.nph + nd.no + 1, st))
                        return
                    qs = ' | '.join('[%d] %s' % (q, self.describe_row(q, pf, cache)) for q in nd.questions)
                    out.append('%sn%d ? %s' % (ind, i, qs))
                    out.append('%s yes:' % ind)
                    rec(nd.yes, depth + 1)
                    out.append('%s no:' % ind)
                    rec(nd.no, depth + 1)
                sys.setrecursionlimit(max(10000, sys.getrecursionlimit()))
                rec(0, 1)
        return '\n'.join(out) + '\n'

    # -- JSON (lossless; compiles back to identical bytes) --------------------------------
    def to_json(self, pf=None):
        names = pf.names if pf else None
        j = dict(format='ms-whistler-treeimage-v1', flags=self.flags, neg_header=self.neg_header)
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
        cache = {}
        j['questions'] = [dict(id=i, words=['0x%08x' % x for x in row],
                               text=self.describe_row(i, pf, cache) if pf else None) for i, row in enumerate(self.rows)]
        trees = []
        for p, ts in enumerate(self.trees):
            for s, tr in enumerate(ts):
                trees.append(dict(phone=(names[p] if names and not self.img_phones else
                                         (self.img_phones[p] if self.img_phones else p)),
                                  phone_index=p, state=s, n_leaves=tr.n_leaves,
                                  nodes=[[n.yes, n.no, n.extra] + ([n.questions] if not n.is_leaf else [])
                                         for n in tr.nodes]))
        j['trees'] = trees
        return j

    @classmethod
    def from_json(cls, j, pf=None):
        """Inverse of to_json.  Question rows may be given as {"words":[...]} or symbolically as
        {"wp":["B","E"], "left":[phones or feature names], "right":[...]} (needs pf)."""
        t = cls()
        t.flags = j.get('flags', 0)
        t.neg_header = j.get('neg_header', False)
        fs = j.get('feature_set')
        if fs:
            feats = []
            for f in fs['features']:
                if f.get('mask_words') is not None:
                    feats.append(Feature(f['name'], [int(str(x), 0) for x in f['mask_words']]))
                else:
                    feats.append(Feature(f['name'], None))
            t.fea = FeatureSet(fs['path'], fs['nwords'], fs['word_boundary_feature_ids'], feats, fs.get('declared_size'))
        t.img_phones = j.get('img_phones')
        t.phone_map = j.get('phone_map')
        t.tree_dir = j.get('tree_dir', '')
        t.tree_ext = j.get('tree_ext', '')
        t.n_phonefile = j['n_phonefile']
        t.ntrees = list(j['ntrees'])
        t.offsets = list(j.get('offsets') or [])
        t.n_units, t.hdr_0c = j['n_units'], j.get('hdr_0c', j['n_units'])
        t.no_wordpos, t.sil_index, t.hash_index = j.get('no_wordpos', 0), j['sil_index'], j.get('hash_index', -1)
        t.declared_nnodes = j.get('declared_nnodes')
        t.declared_nshorts = j.get('declared_nshorts')
        if t.fea:
            for f, fj in zip(t.fea.features, fs['features']):
                if f.mask is None:
                    f.mask = t.phones_to_words(fj.get('phones', []), pf,
                                               sum(b for b, nm in WP_BIT_NAMES.items() if nm in fj.get('wordpos', [])))
        t.rows = []
        featmap = {f.name: f for f in (t.fea.features if t.fea else [])}
        for q in j.get('questions', []):
            if q.get('words') is not None:
                t.rows.append([int(str(x), 0) for x in q['words']])
            else:
                t.rows.append(t.compile_row(q, pf, featmap))
        per = {}
        for tj in j['trees']:
            nodes = [Node(n[0], n[1], n[2], list(n[3]) if len(n) > 3 else None) for n in tj['nodes']]
            per.setdefault(tj['phone_index'], []).append((tj.get('state', 0), Tree(tj['n_leaves'], nodes)))
        t.trees = [[tr for _, tr in sorted(per.get(p, []), key=lambda x: x[0])] for p in range(len(t.ntrees))]
        return t

    def compile_row(self, q, pf, featmap):
        nw = self.nwords

        def phoneset(spec):
            if spec in (None, '*'):
                return list(range(pf.n_base))
            ids = set()
            for s in spec:
                neg = s.startswith('!')
                s2 = s[1:] if neg else s
                if s2 in featmap:
                    got = set(self.phone_bits(featmap[s2].mask, pf))
                else:
                    i = pf.index(s2)
                    if i < 0:
                        raise FormatError('unknown phone/feature %r' % s)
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
            row += [0xFFFFFFFF] * (2 * nw)
        return row


# =============================================================================================
#  AltUnits  (LE: int32 size, then per base phone: int32 n, n x entry)   loader 0x6368587f
# =============================================================================================
class AltEntry:
    """Phrase override keyed by the first phone of `pattern`.

    pattern  bytes  phone ids (PhoneFile), NUL-terminated (so phone 0 cannot appear)
    flags    u8     bit0: first pattern phone receives a unit; bit1: last phone receives a unit;
                    bit2: left-context list present; bit3: right-context list present
    left/right      uint16 lists (u8 count + count x u16) compared with senone indices
    units    int16 count + count x u16 codes: low 13 bits unit id (only honoured if > n_units),
                    0xC000 = substitute this segment's phone by the next phone of `repl`,
                    0x8000 = insert next `repl` phone before this segment, 0x4000 = drop this
                    segment (code goes to the following one), 0x2000 = drop this and the next.
    repl     bytes  replacement phone ids, NUL-terminated
    """
    __slots__ = ('pattern', 'flags', 'left', 'right', 'units', 'repl', 'tail')

    def __init__(self, pattern, flags, left, right, units, repl):
        self.pattern, self.flags, self.left, self.right = bytes(pattern), flags, left, right
        self.units, self.repl = list(units), bytes(repl)
        self.tail = None   # blob bytes that follow `units` (engine reads them as codes when it overruns)

    def code(self, ui):
        """units[ui]; for ui >= len(units) the engine reads past the array into the following bytes
        (replacement string, next entries) -- reproduced from `tail` (0 beyond the blob)."""
        if 0 <= ui < len(self.units):
            return self.units[ui]
        k = 2 * (ui - len(self.units))
        t = self.tail if self.tail is not None else self.repl + b'\0'
        if ui < 0 or k + 2 > len(t):
            return 0
        return t[k] | (t[k + 1] << 8)

    def covered_range(self):
        """pattern positions that receive units (0x63685cb0)."""
        lo = 0 if self.flags & 1 else 1
        hi = len(self.pattern) if self.flags & 2 else len(self.pattern) - 1
        return lo, hi


class AltUnits:
    def __init__(self, blocks, declared_size=None, tail=b''):
        self.blocks = blocks            # list (per base phone) of list[AltEntry]
        self.declared_size = declared_size
        self.tail = tail                # bytes after the declared blob (none in Sam)

    @classmethod
    def parse(cls, data, nphones):
        size = struct.unpack_from('<i', data, 0)[0]
        blob = data[4:4 + size]
        r = _Rd(blob, '<')
        blocks = []
        for _ in range(nphones):
            n = r.i32()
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
                units = list(struct.unpack('<%dH' % nu, r.raw(2 * nu)))
                tail = blob[r.p:]
                rep = r.cstr().encode('latin-1')
                ents.append(AltEntry(pat, fl, left, right, units, rep))
                ents[-1].tail = tail
            blocks.append(ents)
        if r.p != len(blob):
            raise FormatError('AltUnits: %d unparsed bytes inside declared size' % (len(blob) - r.p))
        return cls(blocks, size, data[4 + size:])

    def to_bytes(self):
        w = _Wr('<')
        for ents in self.blocks:
            w.i32(len(ents))
            for e in ents:
                w.raw(e.pattern + b'\0')
                fl = e.flags
                w.u8(fl)
                for lst, bit in ((e.left, 4), (e.right, 8)):
                    if fl & bit and (lst is None or len(lst) > 255):
                        raise FormatError('AltUnits context list must have 0..255 entries')
                if fl & 4:
                    w.u8(len(e.left))
                    w.raw(struct.pack('<%dH' % len(e.left), *e.left))
                if fl & 8:
                    w.u8(len(e.right))
                    w.raw(struct.pack('<%dH' % len(e.right), *e.right))
                w.i16(len(e.units))
                w.raw(struct.pack('<%dH' % len(e.units), *e.units))
                w.raw(e.repl + b'\0')
        blob = bytes(w.b)
        return struct.pack('<i', len(blob)) + blob + self.tail

    def entries(self):
        """(global 1-based entry id, first phone, AltEntry) in engine numbering (block base + j + 1)."""
        k = 0
        for p, ents in enumerate(self.blocks):
            for e in ents:
                k += 1
                yield k, p, e

    def to_json(self, pf):
        names = pf.names
        out = []
        for k, p, e in self.entries():
            lo, hi = e.covered_range()
            out.append(dict(id=k, first_phone=names[p], flags=e.flags,
                            pattern=[names[c] for c in e.pattern], left=e.left, right=e.right,
                            units=[dict(code='0x%04x' % u, unit=u & 0x1FFF,
                                        op={0xC000: 'substitute', 0x8000: 'insert', 0x4000: 'drop',
                                            0x0000: 'unit'}.get(u & 0xE000, 'drop2' if u & 0x2000 else 'unit'))
                                   for u in e.units],
                            covered_positions=[lo, hi],
                            replacement=[names[c] if c < len(names) else c for c in e.repl]))
        return dict(format='ms-whistler-altunits', nphones=len(self.blocks), entries=out)

    @classmethod
    def from_json(cls, j, pf):
        blocks = [[] for _ in range(j['nphones'])]
        for ej in j['entries']:
            p = pf.index(ej['first_phone'])
            pat = bytes(pf.index(x) for x in ej['pattern'])
            rep = bytes(pf.index(x) if isinstance(x, str) else x for x in ej['replacement'])
            blocks[p].append(AltEntry(pat, ej['flags'], ej.get('left'), ej.get('right'),
                                      [int(u['code'], 0) for u in ej['units']], rep))
        return cls(blocks)


# =============================================================================================
#  Voice container + engine pipeline
# =============================================================================================
def _load_cfb():
    import importlib.util
    p = os.path.join(HERE, '..', 'cfb.py')
    spec = importlib.util.spec_from_file_location('ms_cfb', p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m.CFB


def read_streams(voice):
    """voice: .vce path | dir of <Stream>.bin | 'sam'/'female'/'male'.  -> {name: bytes}"""
    if voice in VOICES:
        voice = os.path.join(STREAMS_DIR, voice + '.vce')
    if os.path.isdir(voice):
        out = {}
        for fn in os.listdir(voice):
            if fn.endswith('.bin'):
                with open(os.path.join(voice, fn), 'rb') as f:
                    out[fn[:-4]] = f.read()
        return out
    CFB = _load_cfb()
    c = CFB(voice)
    return {p.strip('/'): c.read(e) for p, e in c.walk() if e['type'] == 2}


class CartVoice:
    def __init__(self, streams):
        self.raw = streams
        self.pf = PhoneFile.parse(streams['PhoneFile'])
        self.tree = TreeImage.parse(streams['TreeImage'], self.pf.n_base)
        self.senones = SenoneTable.parse(streams['Senone'])
        self.alt = AltUnits.parse(streams['AltUnits'], self.pf.n_base) if 'AltUnits' in streams else None
        self._sen = self.senones.by_phone()

    @classmethod
    def load(cls, voice):
        return cls(read_streams(voice))

    # -- ids ---------------------------------------------------------------------------
    def senone_global(self, phone, local):
        return self.tree.offsets[phone] + local

    def unit_id(self, phone, local):
        """0x636874d9: (uint16)(offsets[phone] - nBasePhones + local + 1).  1-based Inventory unit."""
        return (self.tree.offsets[phone] - self.pf.n_base + local + 1) & 0xFFFF

    def lookup(self, phone, left, right, wp=0, state=0):
        return self.tree.lookup(self.pf, phone, left, right, wp, state)

    # -- full pipeline -------------------------------------------------------------------
    def phones_to_units(self, tokens, use_altunits=True):
        """Mimic msttssyn 0x63687974 (minus prosody): tokens = phone names, '#' = word boundary,
        '\\' = control record (treated like '#').  Returns a list of dicts, one per phone."""
        pf = self.pf
        recs = [ENGINE_NAME_REWRITES.get(t, t) for t in tokens]          # 0x636876b2
        sil = pf.index('SIL')
        # 0x63687751: build segments + tree lookup
        segs = []
        nph = sum(1 for r in recs if r not in ('#', '\\'))
        begin = False
        left = sil
        k = 0
        wbflag = []
        pending_wb = False
        for i, r in enumerate(recs):
            if r in ('#', '\\'):
                begin = True
                pending_wb = True
                continue
            pid = pf.index(r)
            end = (i + 1 < len(recs) and recs[i + 1] in ('#', '\\'))
            wp = 's' if (end and begin) else 'b' if begin else 'e' if end else 0
            # right context: next phone, SIL after the last one
            nxt = None
            for r2 in recs[i + 1:]:
                if r2 not in ('#', '\\'):
                    nxt = r2
                    break
            right = pf.index(nxt) if (k + 1 < nph and nxt is not None) else sil
            sen = self.tree.lookup(pf, pid, left, right, wp, 0) if pid >= 0 else -2
            segs.append(dict(phone=r, pid=pid, left=left, right=right, wp=wp, senone=sen, forced=sen))
            wbflag.append(1 if pending_wb else 0)
            pending_wb = False
            begin = False
            left = pid
            k += 1
        if use_altunits and self.alt is not None:
            self._apply_altunits(segs, wbflag)
        # 0x636874b1..0x63687503: unit numbers
        for s in segs:
            f = s['forced'] - 0x10000 if s['forced'] >= 0x8000 else s['forced']   # int16 in engine
            if s['pid'] == sil:
                s['unit'] = 0
            elif f > self.tree.n_units:
                s['unit'] = f
            elif not (0 <= s['pid'] < pf.n_base):
                s['unit'] = None                       # engine would index offsets[-1]
            else:
                # no special case for senone -1/-2: phones without a tree (+NOISE+, SILb, SILe)
                # really get unit offsets[p]-nph+0 (e.g. 3333 for SILb in Mary/Mike)
                s['unit'] = (self.tree.offsets[s['pid']] - pf.n_base + s['senone'] + 1) & 0xFFFF
            sr = self._sen.get(s['phone'], {}).get(s['senone']) if s['pid'] != sil else None
            s['dur_mean_ms'] = sr.dur_mean if sr else None
            s['gain'] = sr.gain() if sr else None
            s['left'] = pf.names[s['left']] if s['left'] >= 0 else None
            s['right'] = pf.names[s['right']] if s['right'] >= 0 else None
        return segs

    def _apply_altunits(self, segs, wbflag):
        """0x63686614 (match) + 0x636882fc (choose) + 0x63685d72 (apply), reproduced including the
        engine quirks (first-candidate choice, merged adjacent identical matches, reads past the
        units array, unshifted word-boundary flags).  Oracle-tested on the real engine."""
        pf = self.pf
        sil = pf.index('SIL')
        s = bytes((x['pid'] & 0xFF) for x in segs)
        n = len(s)
        cands = [[] for _ in range(n)]
        flat = list(self.alt.entries())
        for pos in range(n):
            if s[pos] >= len(self.alt.blocks):
                continue
            base = sum(len(b) for b in self.alt.blocks[:s[pos]])
            for j, e in enumerate(self.alt.blocks[s[pos]]):
                pat = e.pattern
                if len(pat) > n - pos or s[pos:pos + len(pat)] != pat:
                    continue
                if e.flags & 0xC:
                    # 0x63685c58..0x63685c9f: BOTH lists must contain the value (an absent list has
                    # count 0 and never matches); the engine indexes the senone array at
                    # [2*pos] and [2*pos+len] (sic -- the pointer it gets is already &u264[pos])
                    sh = [x['forced'] & 0xFFFF for x in segs]
                    lv = sh[2 * pos] if 2 * pos < n else None
                    rv = sh[2 * pos + len(pat)] if 2 * pos + len(pat) < n else None
                    if lv not in (e.left or []) or rv not in (e.right or []):
                        continue
                lo, hi = e.covered_range()
                for kk in range(lo, hi):
                    cands[pos + kk].append(base + j + 1)
        # 0x636882fc is written as a Viterbi over the per-position candidate lists with transition
        # cost 0x63685d00 (0.0 if equal ids else 1.0), but every cost cell starts at 0.0 (calloc) and
        # is only replaced by a STRICTLY smaller value, so nothing is ever updated: all back pointers
        # stay 0 and the result is simply the FIRST candidate recorded at each position (earliest
        # start position, then block order).  Positions without candidates get 0.
        choice = [c[0] if c else 0 for c in cands]
        byid = {k: e for k, _, e in flat}
        # ---- 0x63685d72: walk the chosen entries exactly like the engine -----------------
        # choice[] is indexed by k (adjusted for inserts/deletes, never shifted); the word-boundary
        # flag array is NOT shifted either (engine quirk, reproduced).
        nseg0 = len(segs)

        def relookup(c, ri, nrep):
            if c < 0 or c >= len(segs):
                return
            b = c < len(wbflag) and bool(wbflag[c])
            en = (c + 1 < len(segs)) and (c + 1 < len(wbflag)) and bool(wbflag[c + 1])
            wp = 's' if (b and en) else 'b' if b else 'e' if en else 0
            lf = segs[c - 1]['pid'] if c > 0 else sil
            # engine: right = SIL only if (last == c && ri == strlen(repl)); otherwise seg[c+1]
            # (for the final segment that reads a stale slot -- we use SIL there)
            rt = segs[c + 1]['pid'] if c + 1 < len(segs) else sil
            segs[c]['senone'] = self.tree.lookup(pf, segs[c]['pid'], lf, rt, wp, 0)
            segs[c]['left'], segs[c]['right'], segs[c]['wp'] = lf, rt, wp

        k = s = 0
        changed = prev_changed = 0
        while k < nseg0:
            eid = choice[k]
            if not eid:
                k += 1
                s += 1
                continue
            e = byid[eid]
            units, nunits, rep = e.units, len(e.units), e.repl
            ri, s0, k0 = 0, s, k
            while True:
                cur = choice[k] if k < len(choice) else 0
                if cur != choice[k0] and ri == len(rep):
                    break
                if s >= len(segs):
                    break
                ui = s - s0
                code = e.code(ui)
                if code & 0x2000:                                   # 3 phones -> 1 segment
                    del segs[s:s + 2]
                    k += 2
                    if s < len(segs):
                        segs[s]['forced'] = code & 0x1FFF
                    changed = 1
                    if s >= len(segs):
                        break
                if ui >= nunits or (code & 0x4000 and not code & 0x8000):   # 2 phones -> 1 segment
                    del segs[s]
                    k += 1
                    if s < len(segs):
                        segs[s]['forced'] = code & 0x1FFF
                    changed = 1
                elif code & 0x8000 and code & 0x4000:               # substitute phone
                    newp = rep[ri]
                    ri += 1
                    segs[s]['phone'], segs[s]['pid'] = pf.names[newp], newp
                    segs[s]['forced'] = code & 0x1FFF
                    changed = 1
                elif code & 0x8000:                                 # insert phone before
                    newp = rep[ri]
                    ri += 1
                    segs.insert(s, dict(segs[s], phone=pf.names[newp], pid=newp, forced=code & 0x1FFF))
                    k -= 1
                    changed = 1
                else:                                               # plain forced unit
                    segs[s]['forced'] = code & 0x1FFF
                if s < len(segs):
                    segs[s]['altunits'] = eid
                if prev_changed or changed:
                    relookup(s, ri, len(rep))
                    if changed and s > 0:
                        relookup(s - 1, ri, len(rep))
                prev_changed, changed = changed, 0
                k += 1
                s += 1

    # -- round trip ----------------------------------------------------------------------
    def roundtrip(self):
        res = {}
        res['PhoneFile'] = self.pf.to_bytes() == self.raw['PhoneFile']
        res['TreeImage'] = self.tree.to_bytes() == self.raw['TreeImage']
        res['Senone'] = self.senones.to_bytes() == self.raw['Senone']
        if self.alt is not None:
            res['AltUnits'] = self.alt.to_bytes() == self.raw['AltUnits']
        j = json.loads(json.dumps(self.tree.to_json(self.pf)))
        res['TreeImage(json)'] = TreeImage.from_json(j, self.pf).to_bytes() == self.raw['TreeImage']
        res['PhoneFile(json)'] = PhoneFile.from_json(json.loads(json.dumps(self.pf.to_json()))).to_bytes() == self.raw['PhoneFile']
        res['Senone(json)'] = SenoneTable.from_json(json.loads(json.dumps(self.senones.to_json()))).to_bytes() == self.raw['Senone']
        if self.alt is not None:
            res['AltUnits(json)'] = AltUnits.from_json(json.loads(json.dumps(self.alt.to_json(self.pf))), self.pf).to_bytes() == self.raw['AltUnits']
        return res


# =============================================================================================
#  builders for new voices
# =============================================================================================
ARPABET_SET = ('+NOISE+ B CH D DH F G HH JH K L M N NG P R S SH SIL T TH V W Y Z ZH '
               'AA1 AE1 AH1 AO1 AW1 AY1 EH1 ER1 EY1 IH1 IY1 OW1 OY1 UH1 UW1 '
               'AA0 AE0 AH0 AO0 AW0 AY0 EH0 ER0 EY0 IH0 IY0 OW0 OY0 UH0 UW0').split()
DIPHTHONGS = {'AW', 'AY', 'EY', 'OY'}


def build_phonefile(names=ARPABET_SET, layout=(14, 15, 20, 25, 30)):
    """PhoneFile with every name as a base phone (type 0, base == id).  col2 (ignored by the engine)
    is filled like the shipped files: 0 consonant/silence, 1 vowel, 2 diphthong."""
    ents = []
    for i, nm in enumerate(names):
        core = nm.rstrip('012')
        col2 = 0 if (nm == core or nm.startswith('+')) else (2 if core in DIPHTHONGS else 1)
        ents.append(PhoneEntry(nm, 0, col2, i, i))
    return PhoneFile(ents, layout)


def _features_from(template, nw, pf=None):
    """Feature classes for a new image.  template: CartVoice (features are re-encoded BY PHONE NAME
    onto `pf`, so a different phone set/order is fine) or TreeImage (masks copied verbatim, only
    valid when the PhoneFile is identical)."""
    if isinstance(template, CartVoice):
        tv = template
        out = []
        for f in tv.tree.fea.features:
            names = [tv.pf.names[i] for i in tv.tree.phone_bits(f.mask, tv.pf)]
            ws = [0] * nw
            for nm in names:
                i = pf.index(nm)
                if i >= 0:
                    ws[(i + 4) >> 5] |= 1 << ((i + 4) & 31)
            ws[0] |= f.mask[0] & 0xF
            out.append(Feature(f.name, ws))
        return out, tv.tree.fea.path, list(tv.tree.fea.wb_ids)
    if template is not None and template.fea is not None:
        return list(template.fea.features), template.fea.path, list(template.fea.wb_ids)
    feats = [Feature('WDBNDRY_B', [1] + [0] * (nw - 1)), Feature('WDBNDRY_E', [2] + [0] * (nw - 1)),
             Feature('WDBNDRY_S', [4] + [0] * (nw - 1)), Feature('WDBNDRY_EorS', [6] + [0] * (nw - 1)),
             Feature('WDBNDRY_WWT', [8] + [0] * (nw - 1))]
    return feats, 'voiceforge.fea', [0, 1, 2, 3, 4]


def build_decision_list_tree(pf, rules, template=None, no_tree=('SIL',), nwords=None,
                             tree_dir='voiceforge', tree_ext='tree'):
    """Author a TreeImage without CART training.

    rules: {phone: [rule, rule, ...]} -- each rule becomes ONE senone/unit of that phone, in order;
           a rule is a dict with optional keys
             "wp":    list of 'B','E','S','I'      (default: any)
             "left":  list of phone names / feature names / '!name'   (default: any)
             "right": same                                            (default: any)
             "any_of": [ {wp,left,right}, ... ]   OR of several conjunctions (overrides the above)
           The first rule whose condition matches wins; the LAST rule of a phone is its default and
           its condition is ignored.  Phones missing from `rules` get one context-free unit;
           phones in `no_tree` (and '+...') get no tree (engine returns -1, unit 0 is used for SIL).
    Each phone's tree is a right-branching decision list: node 2k asks rule k, YES -> leaf k,
    NO -> node 2k+2 ... ; leaves are numbered in rule order so local senone index == rule index.
    template: CartVoice whose feature classes (VOWEL, NASAL, ... usable in rules) are re-encoded
    by phone name onto `pf`, or a TreeImage sharing the same PhoneFile."""
    nw = nwords or max(2, (pf.n_base + 4 + 31) // 32)
    feats, path, wb = _features_from(template, nw, pf)
    t = TreeImage()
    t.fea = FeatureSet(path, nw, wb, feats)
    t.tree_dir, t.tree_ext = tree_dir, tree_ext
    n = pf.n_base
    if n + 4 > 32 * nw:
        raise FormatError('%d phones need nwords >= %d' % (n, (n + 4 + 31) // 32))
    t.n_phonefile, t.ntrees, t.offsets = n, [1] * n, [n]
    featmap = {f.name: f for f in feats}
    rowcache = {}
    t.trees = []
    for p in range(n):
        nm = pf.names[p]
        if nm in no_tree or nm.startswith('+'):
            t.trees.append([Tree(0, [])])
            t.offsets.append(t.offsets[-1])
            continue
        rl = list(rules.get(nm) or [{}])
        k = len(rl)
        nodes = []
        for i, r in enumerate(rl[:-1]):
            qids = []
            for conj in (r.get('any_of') or [r]):
                row = tuple(t.compile_row(conj, pf, featmap))
                if row not in rowcache:
                    rowcache[row] = len(t.rows)
                    t.rows.append(list(row))
                qids.append(rowcache[row])
            here = len(nodes)
            # node here: question; yes -> leaf (here+1); no -> next question (here+2) or final leaf
            nodes.append(Node(here + 1, here + 2, -1, qids))
            nodes.append(Node(-1, i, i))
        nodes.append(Node(-1, k - 1, k - 1))
        t.trees.append([Tree(k, nodes)])
        t.offsets.append(t.offsets[-1] + k)
    t.n_units = t.hdr_0c = t.offsets[-1] - n
    t.sil_index = pf.index('SIL')
    t.hash_index = pf.index('#')
    t.fea.declared_size = t.required_feature_size()
    return t


def build_trivial_tree(pf, leaves_per_phone=None, template=None, no_tree=('SIL',)):
    """One context-free unit per phone (equivalent to build_decision_list_tree with no rules)."""
    return build_decision_list_tree(pf, {}, template=template, no_tree=no_tree)


def build_senones(pf, tree, dur_ms=None, dur_sd=None, lp=13.0):
    """Senone stream consistent with `tree`: one record per leaf, in PhoneFile order, index 1..n.
    dur_ms / dur_sd: {phone: value or [per-senone values]} (defaults 80 / 20 ms).  lp_target and
    lp_unit are both set to `lp` so the amplitude gain sqrt(exp(A-B)) is exactly 1."""
    recs = []
    for p in range(pf.n_base):
        nm = pf.names[p]
        cnt = tree.offsets[p + 1] - tree.offsets[p]
        for i in range(cnt):
            def pick(d, default):
                v = (d or {}).get(nm, default)
                return v[i] if isinstance(v, (list, tuple)) else v
            recs.append(SenoneRecord(nm, i + 1, float(pick(dur_ms, 80.0)), float(pick(dur_sd, 20.0)), lp, lp))
    return SenoneTable(recs)


def unit_map(pf, tree):
    """[(unit_id, phone, local_senone)] for every Inventory unit addressed by the trees
    (unit_id = offsets[p] - nBasePhones + local + 1; unit 0 = silence, never stored)."""
    out = []
    for p in range(pf.n_base):
        for i in range(tree.offsets[p + 1] - tree.offsets[p]):
            out.append(((tree.offsets[p] - pf.n_base + i + 1), pf.names[p], i))
    return out


# =============================================================================================
#  dumps / self-test / CLI
# =============================================================================================
def dump_voice(voice, outdir=OUT_DIR, tag=None):
    v = CartVoice.load(voice)
    tag = tag or os.path.basename(str(voice)).replace('.vce', '')
    os.makedirs(outdir, exist_ok=True)
    files = []

    def w(name, text):
        p = os.path.join(outdir, '%s_%s' % (tag, name))
        with open(p, 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)
        files.append(p)
    w('tree.txt', v.tree.dump_text(v.pf, v.senones))
    w('tree.json', json.dumps(v.tree.to_json(v.pf), indent=1))
    w('phonefile.json', json.dumps(v.pf.to_json(), indent=1))
    w('senone.json', json.dumps(v.senones.to_json(), indent=1))
    lines = ['unit\tphone\tlocal\tglobal_senone\tdur_mean_ms\tdur_sd_ms\tlp_target\tlp_unit\tgain']
    for r in v.senones.records:
        p = v.pf.index(r.phone)
        lines.append('%d\t%s\t%d\t%d\t%.4f\t%.4f\t%.5f\t%.5f\t%.5f' % (
            v.unit_id(p, r.index - 1), r.phone, r.index - 1, v.senone_global(p, r.index - 1),
            r.dur_mean, r.dur_sd, r.lp_target, r.lp_unit, r.gain()))
    w('units.tsv', '\n'.join(lines) + '\n')
    if v.alt is not None:
        w('altunits.json', json.dumps(v.alt.to_json(v.pf), indent=1))
    return files


def selftest(voices=VOICES, oracle_dir=OUT_DIR):
    ok_all = True

    def check(cond, msg):
        nonlocal ok_all
        ok_all &= bool(cond)
        print(('PASS ' if cond else 'FAIL ') + msg)
    for vn in voices:
        print('=== %s' % vn)
        v = CartVoice.load(vn)
        for k, good in v.roundtrip().items():
            check(good, '%s byte-identical round trip (%d bytes)' % (k, len(v.raw[k.split('(')[0]])))
        check(not v.pf.validate(), 'PhoneFile validates (%d entries, %d base)' % (len(v.pf.entries), v.pf.n_base))
        errs = v.tree.validate(v.pf)
        check(not errs, 'TreeImage validates %s' % (errs[:3] if errs else ''))
        nleaf = sum(1 for ts in v.tree.trees for t in ts for nd in t.nodes if nd.is_leaf)
        check(nleaf == v.tree.n_units == len(v.senones.records),
              'leaves (%d) == n_units (%d) == Senone records (%d)' % (nleaf, v.tree.n_units, len(v.senones.records)))
        okleaf = all(sorted(nd.no for nd in t.nodes if nd.is_leaf) == list(range(v.tree.offsets[p + 1] - v.tree.offsets[p]))
                     and t.n_leaves == v.tree.offsets[p + 1] - v.tree.offsets[p]
                     for p, ts in enumerate(v.tree.trees) for t in ts)
        check(okleaf, 'each tree has leaves 0..n-1 exactly once, n == slot n_leaves == offsets[p+1]-offsets[p]')
        sb = v.senones.by_phone()
        oksen = all(set(sb.get(v.pf.names[p], {}).keys()) == set(range(v.tree.offsets[p + 1] - v.tree.offsets[p]))
                    for p in range(v.pf.n_base))
        check(oksen, 'Senone records cover exactly (phone, 1..n) of every tree')
        # spot checks against hand-traced engine behaviour
        r = v.lookup('B', 'SIL', 'AA1', 'b')
        check(0 <= r < 1000, 'lookup(B | SIL _ AA1, b) = %d' % r)
        check(v.lookup('SIL', 'B', 'D') == -1, 'SIL has no tree -> -1')
        check(v.lookup(999, 1, 1) == -2, 'bad phone -> -2')
        # oracle (engine output written by oracle/build/cart_oracle.exe)
        ob = os.path.join(oracle_dir, '%s_oracle.bin' % vn)
        if os.path.exists(ob):
            n_bad, n_tot = compare_oracle(v, ob)
            check(n_bad == 0, 'engine oracle: %d / %d (phone,left,right,wp) lookups identical' % (n_tot - n_bad, n_tot))
        else:
            print('SKIP engine oracle (no %s; run oracle\\run_oracle.cmd)' % ob)
        pp = os.path.join(oracle_dir, '%s_pipeline_phrases.txt' % vn)
        po = os.path.join(oracle_dir, '%s_pipeline_oracle.txt' % vn)
        if os.path.exists(pp) and os.path.exists(po):
            n_bad, n_tot, n_ph = compare_pipeline(v, pp, po)
            check(n_bad == 0, 'engine pipeline oracle (names, contexts, word position, AltUnits): '
                              '%d / %d segments of %d phrases identical' % (n_tot - n_bad, n_tot, n_ph))
        else:
            print('SKIP pipeline oracle (run oracle\\run_oracle.cmd)')
        if v.alt is not None:
            toks = '# HH EH0 L OW1 # SIL # AY1 # AE1 M # M ER1 L IH0 N # SIL # Y AO1 R # W IH1 N D OW0 Z # AH0 S IH1 S T AH0 N T # SIL'.split()
            segs = v.phones_to_units(toks)
            units = [s['unit'] for s in segs]
            check(units[:4] == [3334, 3335, 3336, 3337] and segs[1]['phone'] == 'AW1',
                  'AltUnits phrase -> units %s..., EH0 substituted by %s' % (units[:6], segs[1]['phone']))
            segs2 = v.phones_to_units('# SIL # M ER1 L IH0 N # SIL'.split())
            check([s['unit'] for s in segs2][2:5] == [3363, 3364, 3365],
                  'AltUnits "Merlin" inner units %s' % [s['unit'] for s in segs2][1:6])
    sdir = os.path.join(oracle_dir, 'synthetic')
    if os.path.isdir(sdir):
        print('=== synthetic (tool-generated) streams vs the real engine')
        check_synthetic(sdir, check)
    else:
        print('SKIP synthetic engine tests (run oracle\\run_synth_oracle.cmd)')
    print('SELFTEST %s' % ('PASSED' if ok_all else 'FAILED'))
    return ok_all


SYNTH_CASES = ('trivial', 'symbolic', 'flags2', 'flags3', 'stateid', 'altops', 'authored')


def check_synthetic(root=None, check=None):
    """Compare cart.py with the real engine on the synthetic stream folders produced by
    tools/synth_tests.py + oracle/run_synth_oracle.cmd.  Returns True if all present cases pass."""
    import numpy as np
    import random
    root = root or os.path.join(OUT_DIR, 'synthetic')
    ok = True

    def rep(cond, msg):
        nonlocal ok
        ok &= bool(cond)
        if check:
            check(cond, msg)
        else:
            print(('PASS ' if cond else 'FAIL ') + msg)
    sam_sen = None
    for name in SYNTH_CASES:
        d = os.path.join(root, name)
        if not os.path.isdir(d):
            continue
        streams = read_streams(d)
        if 'Senone' not in streams:
            sam_sen = sam_sen or read_streams('sam')['Senone']
            streams['Senone'] = sam_sen
        v = CartVoice(streams)
        errs = v.tree.validate(v.pf) + v.pf.validate()
        ob = os.path.join(d, 'oracle.bin')
        if os.path.exists(ob):
            with open(ob, 'rb') as f:
                n, ns = struct.unpack('<ii', f.read(8))
                eng = np.frombuffer(f.read(), '<i2').reshape(ns, n, n, n, 4)
            bad = 0
            for st in range(ns):
                for p in range(n):
                    bad += int((v.tree.lookup_table(v.pf, p, st) != eng[st, p]).sum())
            rnd = random.Random(7)
            for _ in range(2000):
                st, p, l, r, w = rnd.randrange(ns), rnd.randrange(n), rnd.randrange(n), rnd.randrange(n), rnd.randrange(4)
                if v.tree.lookup(v.pf, p, l, r, [0, 'b', 'e', 's'][w], st) != eng[st, p, l, r, w]:
                    bad += 1
            rep(bad == 0 and not errs, 'synthetic %-8s: real engine loaded it; %d state(s) x %d^3 x 4 lookups, %d mismatches%s'
                % (name, ns, n, bad, (' validate: %s' % errs[:2]) if errs else ''))
        else:
            print('SKIP synthetic %s (no oracle output)' % name)
        po = os.path.join(d, 'pipeline_oracle.txt')
        if os.path.exists(po):
            bad, tot, nph = compare_pipeline(v, os.path.join(d, 'phrases.txt'), po)
            rep(bad == 0, 'synthetic %-8s: AltUnits/pipeline %d / %d segments of %d phrases identical'
                % (name, tot - bad, tot, nph))
    return ok


def compare_oracle(v, path, max_report=5):
    import numpy as np
    with open(path, 'rb') as f:
        n = struct.unpack('<i', f.read(4))[0]
        eng = np.frombuffer(f.read(), dtype='<i2').reshape(n, n, n, 4)
    bad = 0
    for p in range(n):
        mine = v.tree.lookup_table(v.pf, p)
        d = np.argwhere(mine != eng[p])
        bad += len(d)
        for (l, r, w) in d[:max_report]:
            print('  mismatch phone %d left %d right %d wp %d: mine %d engine %d' % (p, l, r, w, mine[l, r, w], eng[p, l, r, w]))
    # also cross-check the scalar lookup on a deterministic sample
    import random
    rnd = random.Random(1)
    wpc = [0, 'b', 'e', 's']
    for _ in range(3000):
        p, l, r, w = rnd.randrange(n), rnd.randrange(n), rnd.randrange(n), rnd.randrange(4)
        if v.tree.lookup(v.pf, p, l, r, wpc[w]) != eng[p, l, r, w]:
            bad += 1
    return bad, n * n * n * 4 + 3000


def compare_pipeline(v, phrases_path, oracle_path, max_report=5):
    """Compare phones_to_units() with the engine's own 0x636876b2+0x63687751+0x63686614 run
    (oracle 'pipeline' mode).  Returns (n_bad_segments, n_segments, n_phrases)."""
    with open(phrases_path) as f:
        phrases = [l.split() for l in f if l.strip()]
    with open(oracle_path) as f:
        lines = [l.rstrip('\n') for l in f]
    blocks = []
    for l in lines[1:]:
        if l.startswith('PHRASE'):
            blocks.append((l.split()[1:], []))
        elif l.startswith('SEG'):
            _, k, ph, sen, forced, unit = l.split()
            blocks[-1][1].append((ph, int(sen), int(forced), int(unit)))
    bad = tot = 0
    for toks, (final, segs_e) in zip(phrases, blocks):
        mine = v.phones_to_units(toks)
        fin_e = [x for x in final if x not in ('#', chr(92))]
        if [s['phone'] for s in mine] != fin_e or len(mine) != len(segs_e):
            bad += max(len(mine), len(segs_e))
            tot += max(len(mine), len(segs_e))
            if max_report > 0:
                print('  phrase mismatch:', ' '.join(toks))
                max_report -= 1
            continue
        for s, (ph, sen, forced, unit) in zip(mine, segs_e):
            tot += 1
            mu = s['unit'] if s['unit'] is not None else -9999
            mf = s['forced'] if s['forced'] < 0x8000 else s['forced'] - 0x10000
            if (s['phone'], s['senone'], mf, mu) != (ph, sen, forced, unit):
                bad += 1
                if max_report > 0:
                    print('  seg mismatch in "%s": mine %s engine %s' % (' '.join(toks), (s['phone'], s['senone'], mf, mu), (ph, sen, forced, unit)))
                    max_report -= 1
    return bad, tot, len(blocks)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd')
    a = sub.add_parser('dump'); a.add_argument('voice'); a.add_argument('outdir', nargs='?', default=OUT_DIR)
    a = sub.add_parser('roundtrip'); a.add_argument('voice')
    a = sub.add_parser('lookup'); a.add_argument('voice'); a.add_argument('phone'); a.add_argument('left')
    a.add_argument('right'); a.add_argument('wp', nargs='?', default='0'); a.add_argument('state', nargs='?', type=int, default=0)
    a = sub.add_parser('units'); a.add_argument('voice'); a.add_argument('phones'); a.add_argument('--no-alt', action='store_true')
    a = sub.add_parser('compile'); a.add_argument('json'); a.add_argument('out'); a.add_argument('--phonefile')
    a = sub.add_parser('oracle'); a.add_argument('voice'); a.add_argument('bin')
    a = sub.add_parser('selftest'); a.add_argument('voices', nargs='*')
    args = ap.parse_args(argv)
    if args.cmd == 'dump':
        for f in dump_voice(args.voice, args.outdir):
            print(f)
    elif args.cmd == 'roundtrip':
        for k, good in CartVoice.load(args.voice).roundtrip().items():
            print('%-18s %s' % (k, 'identical' if good else 'DIFFERENT'))
    elif args.cmd == 'lookup':
        v = CartVoice.load(args.voice)
        wp = 0 if args.wp in ('0', '') else args.wp
        tr = []
        res = v.tree.lookup(v.pf, args.phone, args.left, args.right, wp, args.state, trace=tr)
        p = v.pf.index(args.phone)
        for ni, q in tr:
            print('  node %d %s' % (ni, ('-> YES via row %d: %s' % (q, v.tree.describe_row(q, v.pf))) if isinstance(q, int)
                                       else ('-> NO' if q is None else 'LEAF')))
        print('senone local %d  global %d  unit %d' % (res, v.senone_global(p, res), v.unit_id(p, res)) if res >= 0 else 'result %d' % res)
        sr = v.senones.get(args.phone, res)
        if sr:
            print('dur_mean %.2f ms  dur_sd %.2f  gain %.4f' % (sr.dur_mean, sr.dur_sd, sr.gain()))
    elif args.cmd == 'units':
        v = CartVoice.load(args.voice)
        for s in v.phones_to_units(args.phones.split(), use_altunits=not args.no_alt):
            print('%-5s L=%-5s R=%-5s wp=%-2s senone=%-4s unit=%-5s dur=%s%s' % (
                s['phone'], s['left'], s['right'], s['wp'] or '-', s['senone'], s['unit'],
                ('%.1f' % s['dur_mean_ms']) if s['dur_mean_ms'] else '-',
                ('  [AltUnits #%d]' % s['altunits']) if s.get('altunits') else ''))
    elif args.cmd == 'compile':
        with open(args.json, encoding='utf-8') as f:
            j = json.load(f)
        pf = None
        if args.phonefile:
            with open(args.phonefile, 'rb') as f:
                pf = PhoneFile.parse(f.read())
        t = TreeImage.from_json(j, pf)
        with open(args.out, 'wb') as f:
            f.write(t.to_bytes())
        print('wrote %s (%d bytes)' % (args.out, len(t.to_bytes())))
    elif args.cmd == 'oracle':
        v = CartVoice.load(args.voice)
        bad, tot = compare_oracle(v, args.bin)
        print('%d mismatches out of %d' % (bad, tot))
        return 1 if bad else 0
    elif args.cmd == 'selftest':
        return 0 if selftest(args.voices or VOICES) else 1
    else:
        ap.print_help()
    return 0


if __name__ == '__main__':
    sys.exit(main())
