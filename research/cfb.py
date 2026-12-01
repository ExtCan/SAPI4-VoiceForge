"""Minimal OLE Compound File Binary reader for exploration."""
import struct, sys

class CFB:
    def __init__(self, path):
        self.data = open(path, 'rb').read()
        d = self.data
        assert d[:8] == bytes.fromhex('d0cf11e0a1b11ae1')
        (self.minor, self.major, bo, ss_shift, mss_shift) = struct.unpack_from('<HHHHH', d, 0x18)
        self.ss = 1 << ss_shift
        self.mss = 1 << mss_shift
        (self.n_dir_sect, self.n_fat, self.dir_start, self.txn, self.mini_cutoff,
         self.minifat_start, self.n_minifat, self.difat_start, self.n_difat) = struct.unpack_from('<IIIIIIIII', d, 0x28)
        difat = list(struct.unpack_from('<109I', d, 0x4c))
        s = self.difat_start
        while s not in (0xFFFFFFFE, 0xFFFFFFFF):
            off = self.off(s)
            vals = struct.unpack_from('<%dI' % (self.ss // 4), d, off)
            difat.extend(vals[:-1]); s = vals[-1]
        self.fat = []
        for sec in difat[:self.n_fat]:
            self.fat.extend(struct.unpack_from('<%dI' % (self.ss // 4), d, self.off(sec)))
        dirdata = self.chain(self.dir_start)
        self.entries = []
        for i in range(len(dirdata) // 128):
            e = dirdata[i*128:(i+1)*128]
            nl = struct.unpack_from('<H', e, 64)[0]
            name = e[:max(0, nl-2)].decode('utf-16le')
            typ, color = e[66], e[67]
            l, r, c = struct.unpack_from('<III', e, 68)
            clsid = e[80:96]
            start, size = struct.unpack_from('<IQ', e, 116)
            if self.major == 3: size &= 0xFFFFFFFF
            self.entries.append(dict(i=i, name=name, type=typ, left=l, right=r, child=c, start=start, size=size, clsid=clsid.hex(), state=struct.unpack_from('<I', e, 96)[0]))
        root = self.entries[0]
        self.ministream = self.chain(root['start'])[:root['size']] if root['start'] < 0xFFFFFFF0 else b''
        self.minifat = []
        if self.n_minifat:
            mf = self.chain(self.minifat_start)
            self.minifat = list(struct.unpack_from('<%dI' % (len(mf)//4), mf))

    def off(self, s): return (s + 1) * self.ss

    def chain(self, s):
        out = []; seen = 0
        while s < 0xFFFFFFF0:
            out.append(self.data[self.off(s):self.off(s)+self.ss]); s = self.fat[s]; seen += 1
            if seen > 1_000_000: raise RuntimeError('loop')
        return b''.join(out)

    def minichain(self, s):
        out = []
        while s < 0xFFFFFFF0:
            out.append(self.ministream[s*self.mss:(s+1)*self.mss]); s = self.minifat[s]
        return b''.join(out)

    def read(self, e):
        if isinstance(e, str): e = self.find(e)
        if e['size'] < self.mini_cutoff and e['type'] == 2:
            return self.minichain(e['start'])[:e['size']]
        return self.chain(e['start'])[:e['size']]

    def walk(self, idx=None, path=''):
        if idx is None:
            yield from self.walk(self.entries[0]['child'], '')
            return
        if idx == 0xFFFFFFFF: return
        e = self.entries[idx]
        yield from self.walk(e['left'], path)
        p = path + '/' + e['name']
        yield p, e
        if e['type'] == 1:
            yield from self.walk(e['child'], p)
        yield from self.walk(e['right'], path)

    def find(self, path):
        for p, e in self.walk():
            if p == path or p.lstrip('/') == path.lstrip('/'): return e
        raise KeyError(path)

if __name__ == '__main__':
    c = CFB(sys.argv[1])
    print('ver', c.major, c.minor, 'ss', c.ss, 'root clsid', c.entries[0]['clsid'])
    for p, e in c.walk():
        print('%-50s type=%d size=%d clsid=%s' % (p, e['type'], e['size'], e['clsid']))
