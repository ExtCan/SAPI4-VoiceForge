"""Minimal, dependency-free OLE Compound File (CFB / "structured storage") WRITER.

Writes MS-CFB version 3 files (512-byte sectors, 64-byte mini sectors, mini-stream cutoff 4096),
the same flavour Windows 95-2000 "docfile" produced for the Microsoft TTS .vce/.cfg files.

Features
  * any number of streams and nested storages
  * streams < 4096 bytes go to the mini stream (MiniFAT), larger ones to regular sectors (FAT)
  * FAT + DIFAT (header DIFAT[109] and chained DIFAT sectors for files > ~7 MB)
  * directory entries organised as a *valid red-black tree* per storage (balanced BST built
    from the CFB-sorted child list; the deepest, incomplete level is coloured red, everything
    else black -> every root-to-leaf path has the same number of black nodes, no red-red pair)
  * root CLSID / storage CLSIDs / timestamps / state bits can be set

Usage (library)
    from cfbwriter import CFBWriter, write_cfb, repack
    w = CFBWriter()
    w.add_stream('VcHeader', data)          # 'Sub/Name' creates storage 'Sub' implicitly
    w.write('out.cfg')
    write_cfb('out.cfg', {'VcHeader': b'..', 'CFG1': b'..'})       # order of dict = SID order
    repack('in.vce', 'out.vce')             # read with the shared cfb.py reader and rewrite

CLI
    py -I cfbwriter.py repack <in> <out>
    py -I cfbwriter.py pack <out> <dir-with-*.bin-or-files> [--order a,b,c]
    py -I cfbwriter.py selftest [<tmpdir>]
"""
import os, sys, struct, importlib.util

SECTOR = 512
MINI_SECTOR = 64
MINI_CUTOFF = 4096
FREESECT = 0xFFFFFFFF
ENDOFCHAIN = 0xFFFFFFFE
FATSECT = 0xFFFFFFFD
DIFSECT = 0xFFFFFFFC
NOSTREAM = 0xFFFFFFFF
SIGNATURE = bytes.fromhex('d0cf11e0a1b11ae1')

TYPE_EMPTY, TYPE_STORAGE, TYPE_STREAM, TYPE_ROOT = 0, 1, 2, 5
RED, BLACK = 0, 1


def _cfb_key(name):
    """MS-CFB 2.6.4 ordering: shorter names first, then code-point compare of the upper-cased names."""
    up = []
    for ch in name:
        u = ch.upper()
        up.append(ord(u) if len(u) == 1 else ord(ch))
    return (len(name), up)


class _Entry:
    __slots__ = ('name', 'type', 'data', 'children', 'clsid', 'state', 'ctime', 'mtime',
                 'sid', 'left', 'right', 'child', 'color', 'start', 'size')

    def __init__(self, name, typ, data=None, clsid=b'\0' * 16, state=0, ctime=0, mtime=0):
        self.name, self.type, self.data = name, typ, data
        self.children = []          # insertion order
        self.clsid, self.state, self.ctime, self.mtime = clsid, state, ctime, mtime
        self.sid = None
        self.left = self.right = self.child = NOSTREAM
        self.color = BLACK
        self.start = 0
        self.size = 0


def _check_name(name):
    if not name or len(name) > 31:
        raise ValueError('CFB entry name must be 1..31 UTF-16 chars: %r' % name)
    for bad in '/\\:!':
        if bad in name:
            raise ValueError('illegal character %r in CFB name %r' % (bad, name))


class CFBWriter:
    def __init__(self, root_clsid=b'\0' * 16, root_mtime=0, root_ctime=0, root_state=0):
        if isinstance(root_clsid, str):
            import uuid
            root_clsid = uuid.UUID(root_clsid).bytes_le
        self.root = _Entry('Root Entry', TYPE_ROOT, clsid=root_clsid, state=root_state,
                           ctime=root_ctime, mtime=root_mtime)

    # ------------------------------------------------------------------ building
    def _storage(self, parts, create=True):
        node = self.root
        for p in parts:
            hit = None
            for c in node.children:
                if c.name.upper() == p.upper():
                    hit = c
                    break
            if hit is None:
                if not create:
                    raise KeyError('/'.join(parts))
                _check_name(p)
                hit = _Entry(p, TYPE_STORAGE)
                node.children.append(hit)
            elif hit.type != TYPE_STORAGE:
                raise ValueError('%s is a stream, not a storage' % p)
            node = hit
        return node

    def add_storage(self, path, clsid=b'\0' * 16, state=0, ctime=0, mtime=0):
        parts = [p for p in path.replace('\\', '/').split('/') if p]
        st = self._storage(parts)
        st.clsid, st.state, st.ctime, st.mtime = clsid, state, ctime, mtime
        return st

    def add_stream(self, path, data):
        parts = [p for p in path.replace('\\', '/').split('/') if p]
        parent = self._storage(parts[:-1])
        name = parts[-1]
        _check_name(name)
        for c in parent.children:
            if c.name.upper() == name.upper():
                raise ValueError('duplicate entry %r' % path)
        parent.children.append(_Entry(name, TYPE_STREAM, data=bytes(data)))

    # ------------------------------------------------------------------ RB tree
    @staticmethod
    def _build_tree(children):
        """Return sid of tree root; sets left/right/color on children (already have sids)."""
        if not children:
            return NOSTREAM
        srt = sorted(children, key=lambda e: _cfb_key(e.name))
        depth_of = {}

        def build(lo, hi, depth):
            if lo > hi:
                return None
            mid = (lo + hi) // 2
            node = srt[mid]
            depth_of[id(node)] = depth
            l = build(lo, mid - 1, depth + 1)
            r = build(mid + 1, hi, depth + 1)
            node.left = l.sid if l else NOSTREAM
            node.right = r.sid if r else NOSTREAM
            return node

        root = build(0, len(srt) - 1, 0)
        maxd = max(depth_of.values())
        n = len(srt)
        perfect = ((n + 1) & n) == 0        # n == 2^k - 1
        for e in srt:
            e.color = RED if (not perfect and depth_of[id(e)] == maxd and maxd > 0) else BLACK
        return root.sid

    # ------------------------------------------------------------------ serialisation
    def tobytes(self):
        # 1. assign SIDs (pre-order, insertion order => root=0, then children in the order added)
        entries = []

        def assign(e):
            e.sid = len(entries)
            entries.append(e)
            for c in e.children:
                assign(c)

        assign(self.root)
        for e in entries:
            if e.type in (TYPE_ROOT, TYPE_STORAGE):
                e.child = self._build_tree(e.children)
        self.root.color = BLACK

        # 2. mini stream
        mini = bytearray()
        minifat = []
        big = []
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
                for i in range(nsec):
                    minifat.append(first + i + 1 if i < nsec - 1 else ENDOFCHAIN)
                mini += e.data + b'\0' * (nsec * MINI_SECTOR - e.size)
            else:
                big.append(e)

        n_dir = (len(entries) + 3) // 4
        n_minifat = (len(minifat) + 127) // 128
        n_ministream = (len(mini) + SECTOR - 1) // SECTOR
        n_big = [(e.size + SECTOR - 1) // SECTOR for e in big]
        n_data = n_dir + n_minifat + n_ministream + sum(n_big)

        # 3. how many FAT / DIFAT sectors
        n_fat = 1
        while True:
            n_difat = 0 if n_fat <= 109 else (n_fat - 109 + 126) // 127
            if n_fat * 128 >= n_fat + n_difat + n_data:
                break
            n_fat += 1
        total = n_fat + n_difat + n_data
        fat = [FREESECT] * (n_fat * 128)

        sec = 0
        fat_secs = list(range(sec, sec + n_fat)); sec += n_fat
        difat_secs = list(range(sec, sec + n_difat)); sec += n_difat
        for s in fat_secs:
            fat[s] = FATSECT
        for s in difat_secs:
            fat[s] = DIFSECT

        def chain(count):
            nonlocal sec
            if count == 0:
                return ENDOFCHAIN
            first = sec
            for i in range(count):
                fat[sec] = sec + 1 if i < count - 1 else ENDOFCHAIN
                sec += 1
            return first

        dir_start = chain(n_dir)
        minifat_start = chain(n_minifat) if n_minifat else ENDOFCHAIN
        ministream_start = chain(n_ministream) if n_ministream else ENDOFCHAIN
        for e, n in zip(big, n_big):
            e.start = chain(n)
        assert sec == total

        self.root.start = ministream_start
        self.root.size = len(mini)

        # 4. directory bytes
        dirbuf = bytearray()
        for e in entries:
            dirbuf += self._dir_entry(e)
        while len(dirbuf) < n_dir * SECTOR:
            dirbuf += self._empty_entry()

        # 5. header
        difat_all = fat_secs
        hdr = bytearray(SECTOR)
        hdr[0:8] = SIGNATURE
        struct.pack_into('<HHHHH', hdr, 0x18, 0x3E, 3, 0xFFFE, 9, 6)
        struct.pack_into('<IIIIIIIII', hdr, 0x28, 0, n_fat, dir_start, 0, MINI_CUTOFF,
                         minifat_start, n_minifat,
                         difat_secs[0] if difat_secs else ENDOFCHAIN, n_difat)
        head_difat = (difat_all[:109] + [FREESECT] * 109)[:109]
        struct.pack_into('<109I', hdr, 0x4C, *head_difat)

        out = bytearray(hdr)
        sectors = {}
        # FAT sectors
        for i, s in enumerate(fat_secs):
            sectors[s] = struct.pack('<128I', *fat[i * 128:(i + 1) * 128])
        # DIFAT sectors
        rest = difat_all[109:]
        for i, s in enumerate(difat_secs):
            vals = (rest[i * 127:(i + 1) * 127] + [FREESECT] * 127)[:127]
            nxt = difat_secs[i + 1] if i + 1 < len(difat_secs) else ENDOFCHAIN
            sectors[s] = struct.pack('<128I', *(vals + [nxt]))
        # payload chains (contiguous by construction)
        def put(start, blob, count):
            blob = bytes(blob) + b'\0' * (count * SECTOR - len(blob))
            for i in range(count):
                sectors[start + i] = blob[i * SECTOR:(i + 1) * SECTOR]
        put(dir_start, dirbuf, n_dir)
        if n_minifat:
            mf = minifat + [FREESECT] * (n_minifat * 128 - len(minifat))
            put(minifat_start, struct.pack('<%dI' % len(mf), *mf), n_minifat)
        if n_ministream:
            put(ministream_start, mini, n_ministream)
        for e, n in zip(big, n_big):
            put(e.start, e.data, n)
        for s in range(total):
            out += sectors[s]
        return bytes(out)

    @staticmethod
    def _empty_entry():
        e = bytearray(128)
        struct.pack_into('<III', e, 68, NOSTREAM, NOSTREAM, NOSTREAM)
        return bytes(e)

    @staticmethod
    def _dir_entry(e):
        b = bytearray(128)
        nm = e.name.encode('utf-16le')
        b[0:len(nm)] = nm
        struct.pack_into('<H', b, 64, len(nm) + 2)
        b[66] = e.type
        b[67] = e.color
        struct.pack_into('<III', b, 68, e.left, e.right, e.child)
        b[80:96] = e.clsid
        struct.pack_into('<IQQ', b, 96, e.state, e.ctime, e.mtime)
        if e.type == TYPE_STORAGE:
            struct.pack_into('<IQ', b, 116, 0, 0)
        else:
            struct.pack_into('<IQ', b, 116, e.start, e.size)
        return bytes(b)

    def write(self, path):
        data = self.tobytes()
        with open(path, 'wb') as f:
            f.write(data)
        return len(data)


# ---------------------------------------------------------------------- helpers
def write_cfb(path, streams, root_clsid=b'\0' * 16, root_mtime=0):
    """streams: dict or list of (name, bytes); names may contain '/' for sub-storages."""
    w = CFBWriter(root_clsid=root_clsid, root_mtime=root_mtime)
    items = streams.items() if isinstance(streams, dict) else streams
    for name, data in items:
        w.add_stream(name, data)
    return w.write(path)


def _load_shared_cfb():
    here = os.path.dirname(os.path.abspath(__file__))
    spec = importlib.util.spec_from_file_location('shared_cfb', os.path.join(os.path.dirname(here), 'cfb.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def read_streams(path):
    """Return [(path, bytes)] for all streams (shared cfb.py reader), in directory (SID) order."""
    C = _load_shared_cfb()
    c = C.CFB(path)
    paths = {}
    for p, e in c.walk():
        paths[e['i']] = (p.lstrip('/'), e)
    out = []
    for i in sorted(paths):
        p, e = paths[i]
        if e['type'] == 2:
            out.append((p, c.read(e)))
    return out, c


def repack(src, dst):
    """Re-write src's streams into a fresh compound file dst (keeps root CLSID + root mtime + SID order)."""
    streams, c = read_streams(src)
    root = c.entries[0]
    dirdata = c.chain(c.dir_start)            # root entry = first directory entry
    ctime, mtime = struct.unpack_from('<QQ', dirdata, 100)
    w = CFBWriter(root_clsid=bytes.fromhex(root['clsid']), root_mtime=mtime, root_ctime=ctime)
    for p, data in streams:
        w.add_stream(p, data)
    return w.write(dst)


# ---------------------------------------------------------------------- verification helpers
def windows_read_all(path):
    """Open with the real Windows OLE implementation (pywin32 pythoncom.StgOpenStorage) and
    return {path: bytes} for every stream. Raises if Windows rejects the file."""
    import pythoncom
    STGM_READ, STGM_SHARE_DENY_WRITE, STGM_SHARE_EXCLUSIVE = 0, 0x20, 0x10
    stg = pythoncom.StgOpenStorage(path, None, STGM_READ | STGM_SHARE_DENY_WRITE, None, 0)
    out = {}

    def walk(st, prefix):
        for stat in st.EnumElements(0, None, 0):
            name, typ, size = stat[0], stat[1], stat[2]
            if typ == 2:  # STGTY_STREAM
                s = st.OpenStream(name, None, STGM_READ | STGM_SHARE_EXCLUSIVE, 0)
                chunks = []
                while True:
                    b = s.Read(1 << 20)
                    if not b:
                        break
                    chunks.append(b)
                data = b''.join(chunks)
                if len(data) != size:
                    raise IOError('size mismatch %s: %d vs %d' % (name, len(data), size))
                out[prefix + name] = data
            elif typ == 1:  # STGTY_STORAGE
                sub = st.OpenStorage(name, None, STGM_READ | STGM_SHARE_EXCLUSIVE, None, 0)
                walk(sub, prefix + name + '/')
    walk(stg, '')
    return out


def check_rb_tree(path):
    """Validate the red-black property of every storage's child tree using the raw directory."""
    C = _load_shared_cfb()
    c = C.CFB(path)
    dd = c.chain(c.dir_start)
    ents = []
    for i in range(len(dd) // 128):
        e = dd[i * 128:(i + 1) * 128]
        nl = struct.unpack_from('<H', e, 64)[0]
        ents.append(dict(name=e[:max(0, nl - 2)].decode('utf-16le'), type=e[66], color=e[67],
                         l=struct.unpack_from('<I', e, 68)[0], r=struct.unpack_from('<I', e, 72)[0],
                         c=struct.unpack_from('<I', e, 76)[0]))
    problems = []

    def bh(i, parent_red):
        if i == NOSTREAM:
            return 1
        e = ents[i]
        red = e['color'] == RED
        if red and parent_red:
            problems.append('red-red at %s' % e['name'])
        a, b = bh(e['l'], red), bh(e['r'], red)
        if a != b:
            problems.append('black-height mismatch under %s' % e['name'])
        # BST order
        if e['l'] != NOSTREAM and not _cfb_key(ents[e['l']]['name']) < _cfb_key(e['name']):
            problems.append('order L %s' % e['name'])
        if e['r'] != NOSTREAM and not _cfb_key(e['name']) < _cfb_key(ents[e['r']]['name']):
            problems.append('order R %s' % e['name'])
        return a + (0 if red else 1)

    for e in ents:
        if e['type'] in (TYPE_ROOT, TYPE_STORAGE) and e['c'] != NOSTREAM:
            if ents[e['c']]['color'] != BLACK:
                problems.append('tree root %s not black' % ents[e['c']]['name'])
            bh(e['c'], False)
    return problems


def selftest(tmpdir=None):
    import random, hashlib
    here = os.path.dirname(os.path.abspath(__file__))
    tmpdir = tmpdir or os.path.join(here, 'tmp', 'cfbtest')
    os.makedirs(tmpdir, exist_ok=True)
    ext = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(here))), 'Decompiled', 'extracted')
    files = [os.path.join(ext, 'vSamVoiceInstaller', 'sam.vce'), os.path.join(ext, 'vSamVoiceInstaller', 'sam.cfg'),
             os.path.join(ext, 'vMaryVoiceInstaller', 'female.vce'), os.path.join(ext, 'vMaryVoiceInstaller', 'female.cfg'),
             os.path.join(ext, 'vMikeVoiceInstaller', 'male.vce'), os.path.join(ext, 'vMikeVoiceInstaller', 'male.cfg')]
    ok = True

    def report(name, cond, extra=''):
        nonlocal ok
        ok &= bool(cond)
        print('  [%s] %s %s' % ('PASS' if cond else 'FAIL', name, extra))

    print('cfbwriter selftest  (tmp=%s)' % tmpdir)
    for f in files:
        dst = os.path.join(tmpdir, 'repacked_' + os.path.basename(f))
        n = repack(f, dst)
        orig, _ = read_streams(f)
        back, _ = read_streams(dst)
        report('repack %-11s shared-cfb.py streams identical' % os.path.basename(f), orig == back,
               '(%d streams, %d -> %d bytes)' % (len(orig), os.path.getsize(f), n))
        try:
            win = windows_read_all(dst)
            report('repack %-11s Windows StgOpenStorage reads identical streams' % os.path.basename(f),
                   win == dict(orig), '(%d streams)' % len(win))
        except Exception as ex:  # pragma: no cover
            report('repack %-11s Windows StgOpenStorage' % os.path.basename(f), False, repr(ex))
        report('repack %-11s red-black tree valid' % os.path.basename(f), not check_rb_tree(dst), str(check_rb_tree(dst)))

    # synthetic edge cases: empty stream, cutoff boundaries, many names, nested storage, DIFAT (>109 FAT sectors)
    rnd = random.Random(1234)
    streams = [('Empty', b''), ('Mini4095', bytes(rnd.getrandbits(8) for _ in range(4095))),
               ('Big4096', bytes(rnd.getrandbits(8) for _ in range(4096))), ('One', b'x')]
    for i in range(37):
        streams.append(('S%02d_%s' % (i, 'abcdefghij'[i % 10] * (i % 7)), bytes([i]) * rnd.randint(1, 9000)))
    streams.append(('Sub/Inner/Deep', b'deep' * 1000))
    streams.append(('Sub/Leaf', b'leaf'))
    huge = os.urandom(8 * 1024 * 1024 + 123)  # needs 130+ FAT sectors -> DIFAT sector
    streams.append(('Huge', huge))
    dst = os.path.join(tmpdir, 'synthetic.cfb')
    write_cfb(dst, streams)
    back, c = read_streams(dst)
    report('synthetic: shared reader identical', dict(back) == dict(streams), '(%d streams, n_fat=%d, n_difat=%d)' % (len(streams), c.n_fat, c.n_difat))
    report('synthetic: DIFAT chain exercised', c.n_difat >= 1)
    try:
        win = windows_read_all(dst)
        report('synthetic: Windows StgOpenStorage identical', win == dict(streams), '(%d streams)' % len(win))
    except Exception as ex:
        report('synthetic: Windows StgOpenStorage', False, repr(ex))
    report('synthetic: red-black tree valid', not check_rb_tree(dst), str(check_rb_tree(dst)[:3]))
    os.remove(dst)
    print('cfbwriter selftest:', 'ALL PASS' if ok else 'FAILURES')
    return ok


def main(argv):
    if len(argv) >= 3 and argv[0] == 'repack':
        n = repack(argv[1], argv[2])
        print('wrote %s (%d bytes)' % (argv[2], n))
    elif len(argv) >= 3 and argv[0] == 'pack':
        out, d = argv[1], argv[2]
        names = sorted(os.listdir(d))
        if '--order' in argv:
            names = argv[argv.index('--order') + 1].split(',')
        items = []
        for n in names:
            p = os.path.join(d, n if os.path.exists(os.path.join(d, n)) else n + '.bin')
            items.append((os.path.splitext(n)[0] if n.endswith('.bin') else n, open(p, 'rb').read()))
        print('wrote %s (%d bytes)' % (out, write_cfb(out, items)))
    elif argv and argv[0] == 'selftest':
        sys.exit(0 if selftest(argv[1] if len(argv) > 1 else None) else 1)
    else:
        print(__doc__)


if __name__ == '__main__':
    main(sys.argv[1:])
