"""OLE compound files ("structured storage", MS-CFB): reader and writer.

The Microsoft SAPI 4 voices (``*.vce``) and their variant files (``*.cfg``) are compound files. The
engine opens them with ``StgOpenStorage(path, NULL, STGM_READ | STGM_SHARE_DENY_WRITE, ...)`` and
each stream with ``OpenStream(name, 0, STGM_READ | STGM_SHARE_EXCLUSIVE)`` (msttssyn.dll call sites
0x6367da45, 0x6367def7, 0x6367effb, 0x6367aff4; see ``docs/formats/ms-header.md`` section 1).

File layout (MS-CFB version 3, the flavour of every stock file)::

    sector -1   512-byte header: signature D0CF11E0A1B11AE1, minor 0x3E, major 3, byte order FFFE,
                sector shift 9 (512 B), mini sector shift 6 (64 B), #FAT sectors, first directory
                sector, mini-stream cutoff 4096, first MiniFAT sector, #MiniFAT sectors, first DIFAT
                sector, #DIFAT sectors, DIFAT[109] (the first 109 FAT sector numbers)
    sectors     FAT (sector chains), DIFAT (more FAT sector numbers, 127 per sector + next link),
                directory (128-byte entries), MiniFAT (64-byte sector chains inside the mini
                stream), the mini stream (the root entry's data) and the large streams.

Streams shorter than 4096 bytes live in the mini stream; the others are chains of 512-byte sectors.
The children of every storage form a red-black tree ordered by (name length, upper-cased UTF-16),
and stream names compare case-insensitively.

Reader: :class:`CompoundFile` accepts version 3 and 4 files and checks chain integrity (loops,
out-of-range sectors, truncated streams) so that a damaged file raises
:class:`voiceforge.errors.FormatError` instead of returning garbage.

Writer: :func:`write_compound` writes version 3 files with 512-byte sectors, the mini stream for
small streams, DIFAT sectors when more than 109 FAT sectors are needed, and a valid red-black
directory tree per storage (a balanced binary search tree whose deepest, incomplete level is red).
Windows ``StgOpenStorage`` reads every file it writes, and the real msttssyn.dll loads voices written
with it (tests/test_cfb.py, tests/test_ms_voice.py).
"""
from __future__ import annotations

import logging
import os
import struct
import uuid
from dataclasses import dataclass
from typing import Iterable, Iterator, Mapping, Union

from .errors import FormatError

log = logging.getLogger('voiceforge.cfb')

__all__ = ['CompoundFile', 'DirEntry', 'write_compound', 'SIGNATURE']

SIGNATURE = bytes.fromhex('d0cf11e0a1b11ae1')
SECTOR = 512                 # writer: version 3 sector size
MINI_SECTOR = 64
MINI_CUTOFF = 4096
MAXREGSECT = 0xFFFFFFFA
DIFSECT = 0xFFFFFFFC
FATSECT = 0xFFFFFFFD
ENDOFCHAIN = 0xFFFFFFFE
FREESECT = 0xFFFFFFFF
NOSTREAM = 0xFFFFFFFF

TYPE_EMPTY, TYPE_STORAGE, TYPE_STREAM, TYPE_ROOT = 0, 1, 2, 5
RED, BLACK = 0, 1

Source = Union[str, os.PathLike, bytes, bytearray, memoryview]


def _cfb_key(name: str) -> tuple:
    """MS-CFB 2.6.4 sibling order: shorter names first, then the upper-cased name. Lengths and
    values are UTF-16 code units (the stored name length; WCHAR comparison), which equals code
    points for names inside the BMP."""
    up: list[int] = []
    for ch in name:
        u = ch.upper()
        c = u if len(u) == 1 else ch
        b = c.encode('utf-16le', 'surrogatepass')
        up.extend(struct.unpack('<%dH' % (len(b) // 2), b))
    return (len(name.encode('utf-16le', 'surrogatepass')) // 2, up)


@dataclass
class DirEntry:
    """One 128-byte directory entry (MS-CFB 2.6)."""
    sid: int
    name: str
    type: int           # 0 empty, 1 storage, 2 stream, 5 root
    color: int          # 0 red, 1 black
    left: int
    right: int
    child: int
    clsid: bytes
    state: int
    ctime: int          # FILETIME
    mtime: int
    start: int
    size: int


# =============================================================================================
#  reader
# =============================================================================================
class CompoundFile:
    """Read-only view of a compound file held in memory.

    ``names()`` / ``streams()`` list the streams in directory-entry (SID) order, which is the order
    in which the original authoring tool created them; :func:`write_compound` keeps the order it is
    given, so ``write_compound(cf.streams())`` reproduces the original directory layout.
    """

    def __init__(self, data: bytes):
        self.data = bytes(data)
        d = self.data
        if len(d) < 512 or d[:8] != SIGNATURE:
            raise FormatError('not an OLE compound file (bad signature)')
        self.minor, self.major, byte_order, ss_shift, mss_shift = struct.unpack_from('<HHHHH', d, 0x18)
        if byte_order != 0xFFFE:
            raise FormatError('compound file: unsupported byte order 0x%04X' % byte_order)
        if self.major not in (3, 4) or not (7 <= ss_shift <= 16) or not (2 <= mss_shift < ss_shift):
            raise FormatError('compound file: unsupported version %d (sector shift %d, mini %d)'
                              % (self.major, ss_shift, mss_shift))
        self.sector_size = 1 << ss_shift
        self.mini_sector_size = 1 << mss_shift
        (_n_dir, n_fat, dir_start, _txn, self.mini_cutoff, minifat_start, n_minifat,
         difat_start, n_difat) = struct.unpack_from('<9I', d, 0x28)
        self.n_fat, self.n_difat = n_fat, n_difat
        self._n_sectors = max(0, (len(d) - self.sector_size) // self.sector_size)
        difat = list(struct.unpack_from('<109I', d, 0x4C))
        s, seen = difat_start, set()
        per = self.sector_size // 4
        while s <= MAXREGSECT and len(seen) <= n_difat:
            if s in seen or s >= self._n_sectors:
                raise FormatError('compound file: broken DIFAT chain at sector %d' % s)
            seen.add(s)
            vals = struct.unpack_from('<%dI' % per, d, self._off(s))
            difat.extend(vals[:-1])
            s = vals[-1]
        fat: list[int] = []
        for sec in difat[:n_fat]:
            if sec > MAXREGSECT or sec >= self._n_sectors:
                raise FormatError('compound file: FAT sector %d out of range' % sec)
            fat.extend(struct.unpack_from('<%dI' % per, d, self._off(sec)))
        self._fat = fat
        dirdata = self._chain(dir_start, 'directory')
        self.entries: list[DirEntry] = []
        for i in range(len(dirdata) // 128):
            self.entries.append(self._parse_entry(i, dirdata[i * 128:(i + 1) * 128]))
        if not self.entries or self.entries[0].type != TYPE_ROOT:
            raise FormatError('compound file: first directory entry is not the root')
        root = self.entries[0]
        self._ministream = b''
        if root.start <= MAXREGSECT and root.size:
            self._ministream = self._chain(root.start, 'mini stream')[:root.size]
        self._minifat: list[int] = []
        if n_minifat and minifat_start <= MAXREGSECT:
            mf = self._chain(minifat_start, 'MiniFAT')
            self._minifat = list(struct.unpack_from('<%dI' % (len(mf) // 4), mf))
        self._paths = self._collect_paths()

    # ------------------------------------------------------------------ construction
    @classmethod
    def open(cls, src: Source) -> 'CompoundFile':
        """Open a compound file from a path or from its bytes."""
        if isinstance(src, (bytes, bytearray, memoryview)):
            return cls(bytes(src))
        with open(src, 'rb') as f:
            return cls(f.read())

    # ------------------------------------------------------------------ low level
    def _off(self, s: int) -> int:
        return (s + 1) * self.sector_size

    def _chain(self, start: int, what: str) -> bytes:
        out, s, seen = [], start, set()
        while s <= MAXREGSECT:
            if s in seen or s >= len(self._fat) or s >= self._n_sectors:
                raise FormatError('compound file: broken %s chain at sector %d' % (what, s))
            seen.add(s)
            out.append(self.data[self._off(s):self._off(s) + self.sector_size])
            s = self._fat[s]
        return b''.join(out)

    def _minichain(self, start: int, what: str) -> bytes:
        out, s, seen = [], start, set()
        m = self.mini_sector_size
        while s <= MAXREGSECT:
            if s in seen or s >= len(self._minifat) or (s + 1) * m > len(self._ministream):
                raise FormatError('compound file: broken mini chain of %s at mini sector %d' % (what, s))
            seen.add(s)
            out.append(self._ministream[s * m:(s + 1) * m])
            s = self._minifat[s]
        return b''.join(out)

    def _parse_entry(self, sid: int, e: bytes) -> DirEntry:
        nl = struct.unpack_from('<H', e, 64)[0]
        if nl > 64 or nl % 2:
            raise FormatError('compound file: directory entry %d has a bad name length %d' % (sid, nl))
        name = e[:max(0, nl - 2)].decode('utf-16le', 'surrogatepass')
        left, right, child = struct.unpack_from('<III', e, 68)
        state, ctime, mtime = struct.unpack_from('<IQQ', e, 96)
        start, size = struct.unpack_from('<IQ', e, 116)
        if self.major == 3:
            size &= 0xFFFFFFFF          # MS-CFB: the high DWORD may be garbage in version 3 files
        return DirEntry(sid, name, e[66], e[67], left, right, child, bytes(e[80:96]), state, ctime,
                        mtime, start, size)

    def _children(self, sid: int, visited: set) -> Iterator[DirEntry]:
        """In-order walk of one storage's child tree (sorted by name)."""
        stack, cur = [], sid
        while stack or cur != NOSTREAM:
            while cur != NOSTREAM:
                if cur in visited or cur >= len(self.entries):
                    raise FormatError('compound file: directory tree loop/out of range at %d' % cur)
                visited.add(cur)
                stack.append(cur)
                cur = self.entries[cur].left
            e = self.entries[stack.pop()]
            yield e
            cur = e.right

    def _collect_paths(self) -> dict[int, str]:
        """sid -> '/'-joined path for every stream and storage reachable from the root."""
        paths: dict[int, str] = {}
        visited: set = {0}

        def walk(storage_sid: int, prefix: str) -> None:
            for e in self._children(self.entries[storage_sid].child, visited):
                p = prefix + e.name
                if e.type == TYPE_STREAM:
                    paths[e.sid] = p
                elif e.type == TYPE_STORAGE:
                    paths[e.sid] = p
                    walk(e.sid, p + '/')
        walk(0, '')
        return paths

    # ------------------------------------------------------------------ public API
    @property
    def root(self) -> DirEntry:
        return self.entries[0]

    def stream_paths(self) -> list[str]:
        """Every stream ('Sub/Name' for nested ones) in directory-entry order."""
        return [self._paths[i] for i in sorted(self._paths) if self.entries[i].type == TYPE_STREAM]

    def names(self) -> list[str]:
        """Top-level stream names in directory-entry order, e.g. ['Senone', 'VcHeader', ...]."""
        return [p for p in self.stream_paths() if '/' not in p]

    def _find(self, name: str) -> DirEntry:
        want = name.replace('\\', '/').strip('/').upper()
        for sid, p in self._paths.items():
            if p.upper() == want and self.entries[sid].type == TYPE_STREAM:
                return self.entries[sid]
        raise KeyError('no stream %r in compound file' % name)

    def __contains__(self, name: str) -> bool:
        try:
            self._find(name)
        except KeyError:
            return False
        return True

    def read(self, name: str) -> bytes:
        """Bytes of the stream ``name`` ('Sub/Name' for nested streams; case-insensitive)."""
        e = self._find(name)
        if e.size == 0:
            return b''
        if e.size < self.mini_cutoff:
            data = self._minichain(e.start, e.name)
        else:
            data = self._chain(e.start, e.name)
        if len(data) < e.size:
            raise FormatError('compound file: stream %r is truncated (%d of %d bytes)'
                              % (e.name, len(data), e.size))
        return data[:e.size]

    def streams(self) -> dict[str, bytes]:
        """{path: bytes} for every stream, in directory-entry order."""
        return {p: self.read(p) for p in self.stream_paths()}

    def check(self) -> list[str]:
        """Structural problems of the directory: red-black properties and sibling order.

        Windows tolerates many violations, but a clean file has none; the writer's output is
        checked with this in the tests."""
        problems: list[str] = []
        ents = self.entries

        def black_height(i: int, parent_red: bool) -> int:
            if i == NOSTREAM:
                return 1
            e = ents[i]
            red = e.color == RED
            if red and parent_red:
                problems.append('red node %r has a red parent' % e.name)
            for c, less in ((e.left, True), (e.right, False)):
                if c != NOSTREAM:
                    a, b = (_cfb_key(ents[c].name), _cfb_key(e.name)) if less else \
                        (_cfb_key(e.name), _cfb_key(ents[c].name))
                    if not a < b:
                        problems.append('sibling order violated at %r' % e.name)
            lh, rh = black_height(e.left, red), black_height(e.right, red)
            if lh != rh:
                problems.append('black height differs under %r' % e.name)
            return lh + (0 if red else 1)

        for e in ents:
            if e.type in (TYPE_ROOT, TYPE_STORAGE) and e.child != NOSTREAM:
                if ents[e.child].color != BLACK:
                    problems.append('tree root %r is not black' % ents[e.child].name)
                black_height(e.child, False)
        return problems


# =============================================================================================
#  writer
# =============================================================================================
class _Node:
    __slots__ = ('name', 'type', 'data', 'children', 'clsid', 'ctime', 'mtime', 'sid', 'left',
                 'right', 'child', 'color', 'start', 'size')

    def __init__(self, name: str, typ: int, data: bytes = b'', clsid: bytes = b'\0' * 16,
                 ctime: int = 0, mtime: int = 0):
        self.name, self.type, self.data = name, typ, data
        self.children: list['_Node'] = []
        self.clsid, self.ctime, self.mtime = clsid, ctime, mtime
        self.sid = 0
        self.left = self.right = self.child = NOSTREAM
        self.color = BLACK
        self.start = 0
        self.size = 0


def _check_name(name: str) -> None:
    # the 64-byte name field holds 31 UTF-16 code units + NUL: a character outside the BMP takes two
    if not name or len(name.encode('utf-16le', 'surrogatepass')) > 62:
        raise FormatError('compound-file entry names must have 1..31 UTF-16 code units: %r' % name)
    for bad in '/\\:!':
        if bad in name:
            raise FormatError('illegal character %r in compound-file entry name %r' % (bad, name))


def _build_rb_tree(children: list[_Node]) -> int:
    """Arrange siblings as a balanced BST coloured as a valid red-black tree; returns the root sid.

    All levels above the deepest are complete, so colouring the deepest level red (when it is
    incomplete) gives every root-to-leaf path the same number of black nodes and no red pair."""
    if not children:
        return NOSTREAM
    srt = sorted(children, key=lambda e: _cfb_key(e.name))
    depth: dict[int, int] = {}

    def build(lo: int, hi: int, d: int):
        if lo > hi:
            return None
        mid = (lo + hi) // 2
        node = srt[mid]
        depth[id(node)] = d
        lft, rgt = build(lo, mid - 1, d + 1), build(mid + 1, hi, d + 1)
        node.left = lft.sid if lft else NOSTREAM
        node.right = rgt.sid if rgt else NOSTREAM
        return node

    root = build(0, len(srt) - 1, 0)
    maxd = max(depth.values())
    n = len(srt)
    perfect = ((n + 1) & n) == 0
    for e in srt:
        e.color = RED if (not perfect and maxd > 0 and depth[id(e)] == maxd) else BLACK
    return root.sid


def _dir_entry(e: _Node) -> bytes:
    b = bytearray(128)
    nm = e.name.encode('utf-16le', 'surrogatepass')      # the reader decodes with surrogatepass too
    if len(nm) > 62:
        raise FormatError('compound-file entry name %r is longer than 31 UTF-16 code units' % e.name)
    b[0:len(nm)] = nm
    struct.pack_into('<H', b, 64, len(nm) + 2)
    b[66] = e.type
    b[67] = e.color
    struct.pack_into('<III', b, 68, e.left, e.right, e.child)
    b[80:96] = e.clsid
    struct.pack_into('<IQQ', b, 96, 0, e.ctime, e.mtime)
    if e.type == TYPE_STORAGE:
        struct.pack_into('<IQ', b, 116, 0, 0)
    else:
        struct.pack_into('<IQ', b, 116, e.start, e.size)
    return bytes(b)


def _empty_entry() -> bytes:
    e = bytearray(128)
    struct.pack_into('<III', e, 68, NOSTREAM, NOSTREAM, NOSTREAM)
    return bytes(e)


def _serialize(root: _Node) -> bytes:
    # 1. directory ids: pre-order in insertion order (root = 0, then children as added)
    entries: list[_Node] = []

    def assign(e: _Node) -> None:
        e.sid = len(entries)
        entries.append(e)
        for c in e.children:
            assign(c)
    assign(root)
    for e in entries:
        if e.type in (TYPE_ROOT, TYPE_STORAGE):
            e.child = _build_rb_tree(e.children)
    root.color = BLACK

    # 2. mini stream for small streams, regular sectors for the others
    mini = bytearray()
    minifat: list[int] = []
    big: list[_Node] = []
    for e in entries:
        if e.type != TYPE_STREAM:
            continue
        e.size = len(e.data)
        if e.size == 0:
            e.start = ENDOFCHAIN
        elif e.size < MINI_CUTOFF:
            nsec = (e.size + MINI_SECTOR - 1) // MINI_SECTOR
            first = len(minifat)
            e.start = first
            minifat.extend(first + i + 1 if i < nsec - 1 else ENDOFCHAIN for i in range(nsec))
            mini += e.data + b'\0' * (nsec * MINI_SECTOR - e.size)
        else:
            big.append(e)

    n_dir = (len(entries) + 3) // 4
    n_minifat = (len(minifat) + 127) // 128
    n_ministream = (len(mini) + SECTOR - 1) // SECTOR
    n_big = [(e.size + SECTOR - 1) // SECTOR for e in big]
    n_data = n_dir + n_minifat + n_ministream + sum(n_big)

    # 3. number of FAT and DIFAT sectors (they also need FAT entries)
    n_fat = 1
    while True:
        n_difat = 0 if n_fat <= 109 else (n_fat - 109 + 126) // 127
        if n_fat * 128 >= n_fat + n_difat + n_data:
            break
        n_fat += 1
    total = n_fat + n_difat + n_data
    fat = [FREESECT] * (n_fat * 128)
    fat_secs = list(range(0, n_fat))
    difat_secs = list(range(n_fat, n_fat + n_difat))
    for s in fat_secs:
        fat[s] = FATSECT
    for s in difat_secs:
        fat[s] = DIFSECT
    nxt = n_fat + n_difat

    def chain(count: int) -> int:
        nonlocal nxt
        if count == 0:
            return ENDOFCHAIN
        first = nxt
        for i in range(count):
            fat[nxt] = nxt + 1 if i < count - 1 else ENDOFCHAIN
            nxt += 1
        return first

    dir_start = chain(n_dir)
    minifat_start = chain(n_minifat)
    ministream_start = chain(n_ministream)
    for e, n in zip(big, n_big):
        e.start = chain(n)
    root.start = ministream_start
    root.size = len(mini)

    # 4. header
    hdr = bytearray(SECTOR)
    hdr[0:8] = SIGNATURE
    struct.pack_into('<HHHHH', hdr, 0x18, 0x3E, 3, 0xFFFE, 9, 6)
    struct.pack_into('<9I', hdr, 0x28, 0, n_fat, dir_start, 0, MINI_CUTOFF, minifat_start, n_minifat,
                     difat_secs[0] if difat_secs else ENDOFCHAIN, n_difat)
    struct.pack_into('<109I', hdr, 0x4C, *((fat_secs[:109] + [FREESECT] * 109)[:109]))

    # 5. sectors (all chains are contiguous by construction)
    sectors: list[bytes] = [b''] * total
    for i, s in enumerate(fat_secs):
        sectors[s] = struct.pack('<128I', *fat[i * 128:(i + 1) * 128])
    rest = fat_secs[109:]
    for i, s in enumerate(difat_secs):
        vals = (rest[i * 127:(i + 1) * 127] + [FREESECT] * 127)[:127]
        link = difat_secs[i + 1] if i + 1 < len(difat_secs) else ENDOFCHAIN
        sectors[s] = struct.pack('<128I', *(vals + [link]))

    def put(start: int, blob: bytes, count: int) -> None:
        blob = bytes(blob) + b'\0' * (count * SECTOR - len(blob))
        for i in range(count):
            sectors[start + i] = blob[i * SECTOR:(i + 1) * SECTOR]

    dirbuf = b''.join(_dir_entry(e) for e in entries)
    dirbuf += _empty_entry() * (n_dir * 4 - len(entries))
    put(dir_start, dirbuf, n_dir)
    if n_minifat:
        mf = minifat + [FREESECT] * (n_minifat * 128 - len(minifat))
        put(minifat_start, struct.pack('<%dI' % len(mf), *mf), n_minifat)
    if n_ministream:
        put(ministream_start, bytes(mini), n_ministream)
    for e, n in zip(big, n_big):
        put(e.start, e.data, n)
    return bytes(hdr) + b''.join(sectors)


def _clsid_bytes(clsid: Union[bytes, str]) -> bytes:
    if isinstance(clsid, str):
        return uuid.UUID(clsid).bytes_le
    if len(clsid) != 16:
        raise FormatError('a CLSID must be 16 bytes')
    return bytes(clsid)


def write_compound(streams: Union[Mapping[str, bytes], Iterable[tuple[str, bytes]]],
                   path: Union[str, os.PathLike, None] = None,
                   root_clsid: Union[bytes, str] = b'\0' * 16, *,
                   root_ctime: int = 0, root_mtime: int = 0) -> bytes:
    """Build a compound file from ``{name: bytes}`` (or ``(name, bytes)`` pairs) and return it.

    Directory entries are created in the given order (a 'Sub/Name' path creates the storage
    'Sub' on first use). ``root_ctime`` / ``root_mtime`` are FILETIMEs for the root entry (the stock
    voices carry only a root mtime). When ``path`` is given the file is written atomically (a
    temporary file next to it, then ``os.replace``)."""
    root = _Node('Root Entry', TYPE_ROOT, clsid=_clsid_bytes(root_clsid), ctime=root_ctime,
                 mtime=root_mtime)
    items = streams.items() if isinstance(streams, Mapping) else streams
    for name, data in items:
        parts = [p for p in str(name).replace('\\', '/').split('/') if p]
        if not parts:
            raise FormatError('empty stream name')
        node = root
        for p in parts[:-1]:
            hit = next((c for c in node.children if c.name.upper() == p.upper()), None)
            if hit is None:
                _check_name(p)
                hit = _Node(p, TYPE_STORAGE)
                node.children.append(hit)
            elif hit.type != TYPE_STORAGE:
                raise FormatError('%r is a stream, not a storage' % p)
            node = hit
        leaf = parts[-1]
        _check_name(leaf)
        if any(c.name.upper() == leaf.upper() for c in node.children):
            raise FormatError('duplicate compound-file entry %r (names are case-insensitive)' % name)
        node.children.append(_Node(leaf, TYPE_STREAM, data=bytes(data)))
    out = _serialize(root)
    if path is not None:
        path = os.fspath(path)
        tmp = path + '.tmp-voiceforge'
        with open(tmp, 'wb') as f:
            f.write(out)
        os.replace(tmp, path)
        log.debug('wrote %s (%d bytes)', path, len(out))
    return out
