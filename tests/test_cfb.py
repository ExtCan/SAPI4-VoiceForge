"""Tests for voiceforge.cfb (compound file reader + writer)."""
import os
import random
import struct
import tempfile
import unittest

from voiceforge import cfb, paths
from voiceforge.errors import FormatError

STOCK = ('sam', 'mary', 'mike')


def _stock_files():
    try:
        out = []
        for v in STOCK:
            out.append(paths.stock_ms_voice(v))
            c = paths.stock_ms_cfg(v)
            if c:
                out.append(c)
        return out
    except (FileNotFoundError, KeyError):
        return []


def _windows_read_all(path):
    """Every stream via the real Windows OLE implementation (pywin32), or None if unavailable."""
    try:
        import pythoncom
    except ImportError:
        return None
    STGM_READ, STGM_SHARE_DENY_WRITE, STGM_SHARE_EXCLUSIVE = 0, 0x20, 0x10
    stg = pythoncom.StgOpenStorage(path, None, STGM_READ | STGM_SHARE_DENY_WRITE, None, 0)
    out = {}

    def walk(st, prefix):
        for stat in st.EnumElements(0, None, 0):
            name, typ = stat[0], stat[1]
            if typ == 2:
                s = st.OpenStream(name, None, STGM_READ | STGM_SHARE_EXCLUSIVE, 0)
                chunks = []
                while True:
                    b = s.Read(1 << 20)
                    if not b:
                        break
                    chunks.append(b)
                out[prefix + name] = b''.join(chunks)
            elif typ == 1:
                walk(st.OpenStorage(name, None, STGM_READ | STGM_SHARE_EXCLUSIVE, None, 0), prefix + name + '/')
    walk(stg, '')
    return out


class TestStockFiles(unittest.TestCase):
    def setUp(self):
        self.files = _stock_files()
        if len(self.files) != 6:
            self.skipTest('stock MS voices not found (set VOICEFORGE_PACK)')

    def test_names_and_sizes(self):
        cf = cfb.CompoundFile.open(paths.stock_ms_voice('sam'))
        self.assertEqual(cf.names(), ['Senone', 'VcHeader', 'TreeImage', 'PhoneFile', 'Cdb', 'Inventory', 'AltUnits'])
        self.assertEqual(len(cf.read('VcHeader')), 2296)
        self.assertEqual(len(cf.read('inventory')), 1395733)       # case-insensitive
        self.assertEqual(cf.major, 3)
        self.assertEqual(cf.root.clsid, b'\0' * 16)
        self.assertEqual(cf.check(), [])
        self.assertIn('AltUnits', cf)
        self.assertNotIn('Nope', cf)
        with self.assertRaises(KeyError):
            cf.read('Nope')
        cfg = cfb.CompoundFile.open(paths.stock_ms_cfg('mary'))
        self.assertEqual(cfg.names(), ['VcHeader'] + ['CFG%d' % i for i in range(1, 8)])

    def test_matches_windows_reader(self):
        for f in self.files:
            win = _windows_read_all(f)
            if win is None:
                self.skipTest('pywin32 not available')
            self.assertEqual(cfb.CompoundFile.open(f).streams(), win, f)

    def test_rewrite_identical_streams(self):
        with tempfile.TemporaryDirectory() as td:
            for f in self.files:
                cf = cfb.CompoundFile.open(f)
                s = cf.streams()
                dst = os.path.join(td, os.path.basename(f))
                data = cfb.write_compound(s, dst, root_mtime=cf.root.mtime)
                with open(dst, 'rb') as fh:
                    self.assertEqual(fh.read(), data)
                back = cfb.CompoundFile.open(dst)
                self.assertEqual(back.streams(), s)
                self.assertEqual(list(back.streams()), list(s))        # directory order kept
                self.assertEqual(back.check(), [])
                self.assertEqual(len(data), os.path.getsize(f))       # same sector count as the original
                win = _windows_read_all(dst)
                if win is not None:
                    self.assertEqual(win, s)


class TestWriterEdgeCases(unittest.TestCase):
    def test_synthetic(self):
        rnd = random.Random(1234)
        streams = [('Empty', b''), ('Mini4095', bytes(rnd.getrandbits(8) for _ in range(4095))),
                   ('Big4096', bytes(rnd.getrandbits(8) for _ in range(4096))), ('One', b'x')]
        for i in range(37):
            streams.append(('S%02d_%s' % (i, 'abcdefghij'[i % 10] * (i % 7)), bytes([i]) * rnd.randint(1, 9000)))
        streams.append(('Sub/Inner/Deep', b'deep' * 1000))
        streams.append(('Sub/Leaf', b'leaf'))
        streams.append(('Huge', rnd.randbytes(8 * 1024 * 1024 + 123)))   # > 109 FAT sectors -> DIFAT
        data = cfb.write_compound(streams)
        cf = cfb.CompoundFile.open(data)
        self.assertGreater(cf.n_fat, 109)
        self.assertGreaterEqual(cf.n_difat, 1)
        self.assertEqual(cf.streams(), dict(streams))
        self.assertEqual(cf.stream_paths(), [n for n, _ in streams])
        self.assertEqual(cf.names(), [n for n, _ in streams if '/' not in n])
        self.assertEqual(cf.check(), [])
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, 'synthetic.cfb')
            with open(p, 'wb') as f:
                f.write(data)
            win = _windows_read_all(p)
            if win is not None:
                self.assertEqual(win, dict(streams))

    def test_root_clsid_and_times(self):
        g = '42ff5880-91e0-11d1-b1cd-0000f803e456'
        cf = cfb.CompoundFile.open(cfb.write_compound({'A': b'1'}, root_clsid=g, root_mtime=123456789))
        import uuid
        self.assertEqual(cf.root.clsid, uuid.UUID(g).bytes_le)
        self.assertEqual(cf.root.mtime, 123456789)

    def test_names_rejected(self):
        for bad in ('', 'a' * 32, 'x:y', 'x!y', '😀' * 16, 'a' * 30 + '😀'):
            with self.assertRaises(FormatError, msg=bad):
                cfb.write_compound({bad: b''})
        # 31 UTF-16 code units is the limit: a non-BMP character counts twice (review)
        for ok in ('a' * 31, '😀' * 15 + 'a', 'a' * 29 + '😀'):
            back = cfb.CompoundFile.open(cfb.write_compound({ok: b'x', 'B': b'y'}))
            self.assertEqual(back.streams(), {ok: b'x', 'B': b'y'})
            self.assertEqual(back.check(), [])
        with self.assertRaises(FormatError):
            cfb.write_compound([('Dup', b'1'), ('DUP', b'2')])
        with self.assertRaises(FormatError):
            cfb.write_compound([('A', b'1'), ('A/B', b'2')])

    def test_rb_check_detects_bad_colours(self):
        data = bytearray(cfb.write_compound({'S%d' % i: b'x' for i in range(6)}))
        cf = cfb.CompoundFile.open(bytes(data))
        root_child = cf.entries[cf.root.child]
        dir_off = (struct.unpack_from('<I', data, 0x30)[0] + 1) * 512
        data[dir_off + 128 * root_child.sid + 67] = 0           # tree root red
        self.assertTrue(any('not black' in p for p in cfb.CompoundFile.open(bytes(data)).check()))


class TestReaderErrors(unittest.TestCase):
    def test_bad_signature(self):
        with self.assertRaises(FormatError):
            cfb.CompoundFile.open(b'\0' * 1024)

    def test_truncated(self):
        data = cfb.write_compound({'Big': b'z' * 20000})
        with self.assertRaises(FormatError):
            cfb.CompoundFile.open(data[:2048]).read('Big')

    def test_fat_loop(self):
        data = bytearray(cfb.write_compound({'Big': b'z' * 20000}))
        cf = cfb.CompoundFile.open(bytes(data))
        start = cf.entries[1].start
        fat_sector = struct.unpack_from('<I', data, 0x4C)[0]
        # make the stream's second sector point back to its first
        struct.pack_into('<I', data, (fat_sector + 1) * 512 + 4 * (start + 1), start)
        with self.assertRaises(FormatError):
            cfb.CompoundFile.open(bytes(data)).read('Big')

    def test_unsupported_version(self):
        data = bytearray(cfb.write_compound({'A': b'1'}))
        struct.pack_into('<H', data, 0x1A, 5)
        with self.assertRaises(FormatError):
            cfb.CompoundFile.open(bytes(data))


if __name__ == '__main__':
    unittest.main()
