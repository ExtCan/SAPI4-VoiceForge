"""Pure-Python Microsoft Cabinet extractor (stored, MSZIP and LZX folders).

Written so VoiceForge can unpack the 1999 voice installers on any OS without 7-Zip,
cabextract or Windows' expand.exe. The LZX decoder follows the public LZX/CAB
specification (canonical Huffman trees with delta-coded lengths, three repeated-offset
registers, verbatim/aligned/uncompressed blocks, 32 KB frames, Intel E8 call translation).

API:
    files = list(extract_all(cab_bytes))   # [(name, bytes), ...]
"""
from __future__ import annotations

import struct
import zlib

FRAME = 32768
NUM_CHARS = 256
PRETREE_N = 20
ALIGNED_N = 8
LENGTH_N = 249
MIN_MATCH = 2

_POSITION_SLOTS = {15: 30, 16: 32, 17: 34, 18: 36, 19: 38, 20: 42, 21: 50}
_EXTRA_BITS = []
_POS_BASE = []
_b = 0
for _i in range(51):
    _POS_BASE.append(_b)
    _e = min(17, max(0, (_i // 2) - 1))
    _EXTRA_BITS.append(_e)
    _b += 1 << _e


class CabError(Exception):
    pass


class _Bits:
    __slots__ = ('d', 'pos', 'buf', 'n')

    def __init__(self, data: bytes):
        self.d = data
        self.pos = 0
        self.buf = 0
        self.n = 0

    def ensure(self, k):
        while self.n < k:
            p = self.pos
            if p + 1 < len(self.d):
                w = self.d[p] | (self.d[p + 1] << 8)
            elif p < len(self.d):
                w = self.d[p]
            else:
                w = 0
            self.pos = p + 2
            self.buf = (self.buf << 16) | w
            self.n += 16

    def read(self, k):
        if k == 0:
            return 0
        self.ensure(k)
        self.n -= k
        v = self.buf >> self.n
        self.buf &= (1 << self.n) - 1
        return v

    def peek(self, k):
        self.ensure(k)
        return self.buf >> (self.n - k)

    def drop(self, k):
        self.n -= k
        self.buf &= (1 << self.n) - 1

    def align16(self):
        if self.n > 0:
            self.ensure(16)
        r = self.n & 15
        if r:
            self.drop(r)

    def raw_bytes(self, k):
        # only valid when the bit buffer is empty (byte aligned)
        b = self.d[self.pos:self.pos + k]
        self.pos += k
        if len(b) < k:
            b = b + bytes(k - len(b))
        return b


class _Huff:
    """Canonical Huffman decoder using a full lookup table of 2**maxlen entries."""
    __slots__ = ('bits', 'table', 'empty')

    def __init__(self, lens):
        maxlen = max(lens) if lens else 0
        self.empty = maxlen == 0
        if self.empty:
            self.bits = 0
            self.table = None
            return
        self.bits = maxlen
        size = 1 << maxlen
        table = [None] * size
        code = 0
        for L in range(1, maxlen + 1):
            for sym, l in enumerate(lens):
                if l == L:
                    shift = maxlen - L
                    start = code << shift
                    if start + (1 << shift) > size:
                        raise CabError('over-subscribed Huffman table')
                    entry = (sym, L)
                    for j in range(start, start + (1 << shift)):
                        table[j] = entry
                    code += 1
            code <<= 1
        self.table = table

    def decode(self, bits: _Bits):
        if self.empty:
            raise CabError('decode from empty Huffman tree')
        v = bits.peek(self.bits)
        e = self.table[v]
        if e is None:
            raise CabError('invalid Huffman code')
        bits.drop(e[1])
        return e[0]


class LZXDecoder:
    def __init__(self, window_bits: int):
        if window_bits not in _POSITION_SLOTS:
            raise CabError('unsupported LZX window %d' % window_bits)
        self.wsize = 1 << window_bits
        self.window = bytearray(self.wsize)
        self.wpos = 0
        self.nslots = _POSITION_SLOTS[window_bits]
        self.main_n = NUM_CHARS + self.nslots * 8
        self.main_lens = [0] * self.main_n
        self.len_lens = [0] * LENGTH_N
        self.R = [1, 1, 1]
        self.header_read = False
        self.intel_filesize = 0
        self.intel_started = False
        self.block_type = 0
        self.block_remaining = 0
        self.block_length = 0
        self.main = self.length = self.aligned = None
        self.frame = 0
        self.offset = 0

    def _read_lens(self, bits, lens, first, last):
        pre = _Huff([bits.read(4) for _ in range(PRETREE_N)])
        x = first
        while x < last:
            z = pre.decode(bits)
            if z == 17:
                y = bits.read(4) + 4
                for _ in range(y):
                    lens[x] = 0; x += 1
            elif z == 18:
                y = bits.read(5) + 20
                for _ in range(y):
                    lens[x] = 0; x += 1
            elif z == 19:
                y = bits.read(1) + 4
                z = pre.decode(bits)
                z = lens[x] - z
                if z < 0:
                    z += 17
                for _ in range(y):
                    lens[x] = z; x += 1
            else:
                z = lens[x] - z
                if z < 0:
                    z += 17
                lens[x] = z; x += 1

    def _copy_match(self, length, off):
        w = self.window
        dst = self.wpos
        if dst + length > self.wsize:
            raise CabError('match runs past window end')
        if off > dst:
            # source wraps around the end of the window
            src = self.wsize - (off - dst)
            for i in range(length):
                w[dst + i] = w[src]
                src += 1
                if src == self.wsize:
                    src = 0
        else:
            src = dst - off
            if off >= length:
                w[dst:dst + length] = w[src:src + length]
            else:
                pat = bytes(w[src:dst])
                reps = (length + off - 1) // off
                w[dst:dst + length] = (pat * reps)[:length]
        self.wpos = dst + length

    def decode_frame(self, bits: _Bits, frame_size: int) -> bytes:
        R = self.R
        if not self.header_read:
            if bits.read(1):
                hi = bits.read(16)
                lo = bits.read(16)
                self.intel_filesize = (hi << 16) | lo
            self.header_read = True
        frame_start = self.wpos
        todo = frame_size
        while todo > 0:
            if self.block_remaining == 0:
                if self.block_type == 3 and (self.block_length & 1):
                    bits.pos += 1
                self.block_type = bits.read(3)
                hi = bits.read(16)
                lo = bits.read(8)
                self.block_remaining = self.block_length = (hi << 8) | lo
                bt = self.block_type
                if bt == 2:
                    self.aligned = _Huff([bits.read(3) for _ in range(ALIGNED_N)])
                if bt in (1, 2):
                    self._read_lens(bits, self.main_lens, 0, 256)
                    self._read_lens(bits, self.main_lens, 256, self.main_n)
                    self.main = _Huff(self.main_lens)
                    if self.main_lens[0xE8]:
                        self.intel_started = True
                    self._read_lens(bits, self.len_lens, 0, LENGTH_N)
                    self.length = _Huff(self.len_lens)
                elif bt == 3:
                    self.intel_started = True
                    if bits.n == 0:
                        bits.ensure(16)
                    bits.n = 0
                    bits.buf = 0
                    rb = bits.raw_bytes(12)
                    R[0], R[1], R[2] = struct.unpack('<III', rb)
                else:
                    raise CabError('bad LZX block type %d' % bt)
            run = min(self.block_remaining, todo)
            todo -= run
            self.block_remaining -= run
            bt = self.block_type
            if bt == 3:
                self.window[self.wpos:self.wpos + run] = bits.raw_bytes(run)
                self.wpos += run
                continue
            main = self.main
            lenh = self.length
            alig = self.aligned
            w = self.window
            while run > 0:
                sym = main.decode(bits)
                if sym < NUM_CHARS:
                    w[self.wpos] = sym
                    self.wpos += 1
                    run -= 1
                    continue
                sym -= NUM_CHARS
                ml = sym & 7
                if ml == 7:
                    ml += lenh.decode(bits)
                ml += MIN_MATCH
                slot = sym >> 3
                if slot == 0:
                    mo = R[0]
                elif slot == 1:
                    mo = R[1]; R[1] = R[0]; R[0] = mo
                elif slot == 2:
                    mo = R[2]; R[2] = R[0]; R[0] = mo
                elif slot == 3:
                    mo = 1; R[2] = R[1]; R[1] = R[0]; R[0] = mo
                else:
                    extra = 17 if slot >= 36 else _EXTRA_BITS[slot]
                    mo = _POS_BASE[slot] - 2
                    if bt == 2:
                        if extra > 3:
                            mo += bits.read(extra - 3) << 3
                            mo += alig.decode(bits)
                        elif extra == 3:
                            mo += alig.decode(bits)
                        elif extra > 0:
                            mo += bits.read(extra)
                        else:
                            mo = 1
                    else:
                        mo += bits.read(extra)
                    R[2] = R[1]; R[1] = R[0]; R[0] = mo
                self._copy_match(ml, mo)
                run -= ml
            if run < 0:
                if -run > self.block_remaining:
                    raise CabError('match overran block')
                self.block_remaining += run
        if self.wpos - frame_start != frame_size:
            raise CabError('frame size mismatch')
        bits.align16()
        out = bytearray(self.window[frame_start:frame_start + frame_size])
        if self.intel_started and self.intel_filesize and self.frame < 32768 and frame_size > 10:
            self._e8(out, frame_size)
        self.frame += 1
        self.offset += frame_size
        if self.wpos == self.wsize:
            self.wpos = 0
        return bytes(out)

    def _e8(self, data, frame_size):
        curpos = self.offset
        fs = self.intel_filesize
        i = 0
        end = frame_size - 10
        while i < end:
            if data[i] != 0xE8:
                i += 1
                curpos += 1
                continue
            abs_off = struct.unpack_from('<i', data, i + 1)[0]
            if -curpos <= abs_off < fs:
                rel = abs_off - curpos if abs_off >= 0 else abs_off + fs
                struct.pack_into('<i', data, i + 1, rel)
            i += 5
            curpos += 5


def _parse(cab: bytes):
    if cab[:4] != b'MSCF':
        raise CabError('not a cabinet')
    (_, _, cb_cab, _, coff_files, _, minor, major, n_folders, n_files, flags, set_id, i_cab) = \
        struct.unpack_from('<4sIIIIIBBHHHHH', cab, 0)
    off = 36
    cb_hdr_res = cb_fold_res = cb_data_res = 0
    if flags & 4:
        cb_hdr_res, cb_fold_res, cb_data_res = struct.unpack_from('<HBB', cab, off)
        off += 4 + cb_hdr_res
    for bit in (1, 2):
        if flags & bit:
            for _ in range(2):
                off = cab.index(b'\0', off) + 1
    folders = []
    for _ in range(n_folders):
        start, n_data, comp = struct.unpack_from('<IHH', cab, off)
        off += 8 + cb_fold_res
        folders.append((start, n_data, comp))
    files = []
    off = coff_files
    for _ in range(n_files):
        size, uoff, ifold, date, time, attr = struct.unpack_from('<IIHHHH', cab, off)
        off += 16
        e = cab.index(b'\0', off)
        files.append((cab[off:e].decode('cp1252'), size, uoff, ifold))
        off = e + 1
    return folders, files, cb_data_res


def _folder_data(cab, folder, cb_data_res):
    start, n_data, comp = folder
    off = start
    blocks = []
    for _ in range(n_data):
        csum, cb, cbu = struct.unpack_from('<IHH', cab, off)
        off += 8 + cb_data_res
        blocks.append((cab[off:off + cb], cbu))
        off += cb
    kind = comp & 0x0F
    total = sum(u for _, u in blocks)
    if kind == 0:
        return b''.join(b for b, _ in blocks)
    if kind == 1:
        out = bytearray()
        zdict = b''
        for b, u in blocks:
            if b[:2] != b'CK':
                raise CabError('bad MSZIP block')
            d = zlib.decompressobj(-15, zdict=zdict) if zdict else zlib.decompressobj(-15)
            chunk = d.decompress(b[2:]) + d.flush()
            out += chunk
            zdict = bytes(out[-32768:])
        return bytes(out)
    if kind == 3:
        wbits = (comp >> 8) & 0x1F
        dec = LZXDecoder(wbits)
        bits = _Bits(b''.join(b for b, _ in blocks))
        out = bytearray()
        while len(out) < total:
            fs = min(FRAME, total - len(out))
            out += dec.decode_frame(bits, fs)
        return bytes(out)
    raise CabError('unsupported compression type %#x (Quantum?)' % comp)


def extract_all(cab: bytes):
    folders, files, cb_data_res = _parse(cab)
    cache = {}
    for name, size, uoff, ifold in files:
        if ifold >= 0xFFFD:
            raise CabError('file %s continues in another cabinet' % name)
        if ifold not in cache:
            cache[ifold] = _folder_data(cab, folders[ifold], cb_data_res)
        yield name, cache[ifold][uoff:uoff + size]


if __name__ == '__main__':
    import os
    import sys
    data = open(sys.argv[1], 'rb').read()
    if data[:2] == b'MZ':
        from .installers import extract_cabinet
        data = extract_cabinet(sys.argv[1])
    dest = sys.argv[2] if len(sys.argv) > 2 else None
    for n, b in extract_all(data):
        print('%9d  %s' % (len(b), n))
        if dest:
            os.makedirs(dest, exist_ok=True)
            open(os.path.join(dest, os.path.basename(n)), 'wb').write(b)
