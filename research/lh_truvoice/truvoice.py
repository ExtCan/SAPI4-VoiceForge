#!/usr/bin/env python3
r"""truvoice.py - decompiler / re-encoder / prototype synthesiser for the Lernout & Hauspie
TTS3000 (SDK V6, codec "C3 11") voice-font DLLs:  <Lang>vm160.dll (male) / <Lang>vf160.dll (female)
as shipped in the MS Agent L&H language packs (lhttseng, lhttsdun, lhttsfrf, lhttsged, lhttsiti,
lhttsjpj, lhttskok, lhttsrur, lhttsspe).

Pure python + numpy.  No lief/capstone needed (a tiny PE reader and byte-signature locators are built in).

What it does
  * locates every data structure of the voice font inside the DLL (segment index, bit-stream chunks,
    frame-count table, codec bit-allocation tables, reflection-coefficient de-quantisers, RMS table,
    pitch-period table, speaker presets, volume table, phone map / diphone matrix / polyphone tables,
    registry/identity strings, TtsEgGetCodeInfo licence block)
  * decodes every speech segment (diphone / polyphone) bit-exactly into an object model with all raw
    codes, and RE-ENCODES it back to the identical 32-bit words (round-trip proof -> writer for new voices)
  * exports JSON (+ .npz parameter tracks) and renders segments to WAV with a numpy re-implementation
    of the voice's LPC-12 lattice synthesiser + parametric (KLGLOTT88-like) glottal source
  * self-test over all language packs

CLI
  py -I truvoice.py info      <voice.dll>
  py -I truvoice.py extract   <voice.dll> <outdir> [--wav all|first:N|0] [--no-npz]
  py -I truvoice.py segment   <voice.dll> <segid> [--wav out.wav] [--f0 HZ] [--frame 44]
  py -I truvoice.py say       <voice.dll> <phonestring> <out.wav> [--f0 HZ] [--ms 90]   (naive diphone concatenation)
  py -I truvoice.py roundtrip <voice.dll>
  py -I truvoice.py selftest  [<extracted-root>]
See notes/lh-truvoice.md for the format specification.
"""
import os, sys, re, json, math, struct, wave, argparse, glob

import numpy as np

SR = 11025              # native sample rate of the "C3 11" voices (vfGetCaps(2) returns 11 -> 11025 Hz)
TIC = 11                # samples per "tic" (1 tic ~= 1 ms)
DEFAULT_ROOT = r'G:\MS Agent Beginner Pack V2\Voices\Decompiled\extracted'


# =====================================================================================================
#  Minimal PE reader
# =====================================================================================================
class PEImage:
    def __init__(self, path):
        self.path = path
        d = self.raw = open(path, 'rb').read()
        pe = struct.unpack_from('<I', d, 0x3c)[0]
        if d[pe:pe + 4] != b'PE\0\0':
            raise ValueError('not a PE file: %s' % path)
        nsec, = struct.unpack_from('<H', d, pe + 6)
        optsz, = struct.unpack_from('<H', d, pe + 20)
        opt = pe + 24
        self.base, = struct.unpack_from('<I', d, opt + 28)
        ndd, = struct.unpack_from('<I', d, opt + 92)
        self.dirs = [struct.unpack_from('<II', d, opt + 96 + 8 * i) for i in range(min(ndd, 16))]
        self.sections = []
        so = opt + optsz
        for i in range(nsec):
            name = d[so:so + 8].rstrip(b'\0').decode('latin1')
            vsz, va, rsz, rptr = struct.unpack_from('<IIII', d, so + 8)
            data = d[rptr:rptr + rsz]
            size = max(vsz, rsz)
            data = data + b'\0' * (size - len(data))
            self.sections.append((name, self.base + va, self.base + va + size, data))
            so += 40
        self.exports, self.ordinals = self._exports()

    def sec(self, va):
        for s in self.sections:
            if s[1] <= va < s[2]:
                return s
        return None

    def read(self, va, n):
        s = self.sec(va)
        if not s:
            return b''
        o = va - s[1]
        return s[3][o:o + n]

    def u8(self, va):
        return self.read(va, 1)[0]

    def u16(self, va):
        return struct.unpack('<H', self.read(va, 2))[0]

    def i16(self, va):
        return struct.unpack('<h', self.read(va, 2))[0]

    def u32(self, va):
        b = self.read(va, 4)
        return struct.unpack('<I', b)[0] if len(b) == 4 else None

    def cstr(self, va, maxlen=1024):
        b = self.read(va, maxlen)
        return b.split(b'\0')[0].decode('latin1')

    def text(self):
        for s in self.sections:
            if s[0] == '.text':
                return s
        return self.sections[0]

    def datasecs(self):
        return [s for s in self.sections if s[0] in ('.data', '.rdata')]

    def in_image(self, va):
        return self.sec(va) is not None

    def _exports(self):
        rva, size = self.dirs[0] if self.dirs else (0, 0)
        if not rva:
            return {}, {}
        va = self.base + rva
        hdr = self.read(va, 40)
        obase, nfun, nnam, afun, anam, aord = struct.unpack_from('<IIIIII', hdr, 16)
        funcs = [self.u32(self.base + afun + 4 * i) for i in range(nfun)]
        names = {}
        for i in range(nnam):
            nrva = self.u32(self.base + anam + 4 * i)
            ordi = self.u16(self.base + aord + 2 * i)
            names[self.cstr(self.base + nrva)] = self.base + funcs[ordi]
        ords = {obase + i: self.base + f for i, f in enumerate(funcs) if f}
        return names, ords

    def version_strings(self):
        out = {}
        d = self.raw
        for key in ('CompanyName', 'FileDescription', 'FileVersion', 'InternalName', 'LegalCopyright',
                    'OriginalFilename', 'ProductName', 'ProductVersion'):
            k = (key + '\0').encode('utf-16le')
            i = d.find(k)
            if i < 0:
                continue
            j = i + len(k)
            while j + 1 < len(d) and d[j] == 0 and d[j + 1] == 0:
                j += 2
            e = j
            while e + 1 < len(d) and not (d[e] == 0 and d[e + 1] == 0):
                e += 2
            out[key] = d[j:e].decode('utf-16le', 'replace')
        return out


def _d32(b):
    return struct.unpack('<I', b)[0]


# =====================================================================================================
#  Locator: finds every structure of the voice font.  Works on both builds that ship:
#    * "debug" build  (English Engvm160/Engvf160: unoptimised MSVC code, struct offsets inst+0x4628...)
#    * "opt" build    (all other languages: /O2 code, inst offsets shifted by -4)
#  Data-only structures are found structurally (no code knowledge needed); the rest via byte signatures
#  of the instructions that reference them (each signature documented with the English disassembly VA).
# =====================================================================================================
HDRBITS_SIG = bytes([2, 2, 2, 2, 1, 1, 1, 1, 1, 2])
EN_SIG = bytes([1, 0, 1, 0, 1, 0, 0, 1, 0, 0])
RMSNA = b'\n! RMSNa overflow !\n'


class LocateError(Exception):
    pass


class Locator:
    def __init__(self, pe):
        self.pe = pe
        self.t = pe.text()
        self.code = self.t[3]
        self.tbase = self.t[1]
        self.ev = {}            # evidence: name -> description

    # ---- helpers ------------------------------------------------------------------------------------
    def code_find(self, pat):
        return [(self.tbase + m.start(), m) for m in re.finditer(pat, self.code, re.S)]

    def data_find(self, needle):
        hits = []
        for n, a, b, d in self.pe.datasecs():
            i = d.find(needle)
            while i >= 0:
                hits.append(a + i)
                i = d.find(needle, i + 1)
        return hits

    # ---- build flavour ------------------------------------------------------------------------------
    def build(self):
        # vfOpen of the debug build starts with "55 8b ec" (push ebp; mov ebp,esp); /O2 build with "53 33 db"
        va = self.pe.exports.get('vfOpen')
        b = self.pe.read(va, 4) if va else b''
        return 'debug' if b[:3] == b'\x55\x8b\xec' else 'opt'

    # ---- segment index (vfSetSegDb is a stub; the index is static) ----------------------------------
    def segtab(self):
        """Returns VA of entry 0 of the segment index: entries are {u32 chunk_base_va, u32 word_offset},
        index = segment id (1..N), entry 0 unused.  Code: Engvm160 0x6350d51b (sub_6350d510)."""
        pats = [rb'\x8b\x14\xcd(....)\x8b\x04\xc5(....)\x8d\x0c\x90',          # debug  mov edx,[ecx*8+T+4]; mov eax,[eax*8+T]; lea ecx,[eax+edx*4]
                rb'\x8b\x88(....)\x8b\x80(....)\x8d\x04\x88',                  # opt    mov ecx,[eax+T+4]; mov eax,[eax+T]; lea eax,[eax+ecx*4]
                rb'\x8b\x88(....)\x8b\x90(....)\x8d\x04\x8a']                  # opt (jpj)
        for p in pats:
            for va, m in self.code_find(p):
                t4, t0 = _d32(m.group(1)), _d32(m.group(2))
                if t4 == t0 + 4:
                    self.ev['segtab'] = 'code signature @%08x' % va
                    return t0
        # structural fallback: longest run of {ptr-in-image|0, off<2^20}
        best = None
        for n, a, b, d in self.pe.datasecs():
            for al in (0, 4):
                i, run, start = al, 0, None
                while i + 8 <= len(d):
                    p, o = struct.unpack_from('<II', d, i)
                    ok = (p == 0 and o == 0) or (self.pe.in_image(p) and o < 0x100000 and p % 4 == 0)
                    if ok:
                        if run == 0:
                            start = a + i
                        run += 1
                    else:
                        if run > 100 and (best is None or run > best[1]):
                            best = (start, run)
                        run = 0
                    i += 8
        if not best:
            raise LocateError('segment index not found')
        self.ev['segtab'] = 'structural run @%08x (ambiguous by one entry; resolved by decoding)' % best[0]
        return best[0] - 8

    # ---- codec bit allocation ---------------------------------------------------------------------
    def codec_tables(self):
        """HDRBITS[12], FULLBITS[12], ENABLED[12] (Engvm160 0x63585de4/0x63585df0/0x63585dfc;
        Dunvm160 0x63210570/80/90).  CB (coefficient bits) are derived from the de-quantiser pointer array."""
        hits = self.data_find(HDRBITS_SIG)
        if not hits:
            raise LocateError('HDRBITS table not found')
        h = hits[0]
        en = None
        for off in range(10, 80):
            if self.pe.read(h + off, 10) == EN_SIG:
                en = h + off
                break
        if en is None:
            raise LocateError('ENABLED table not found')
        stride = (en - h) // 2
        res = dict(hdrbits_va=h, fullbits_va=h + stride, enabled_va=en, stride=stride,
                   hdrbits=list(self.pe.read(h, 12)), fullbits=list(self.pe.read(h + stride, 12)),
                   enabled=list(self.pe.read(en, 12)))
        return res

    def dequant(self):
        """Pointer array of 12 de-quantisation tables (signed-byte reflection coefficients, Q7) followed
        immediately by the RMS table (u16).  Engvm160 0x63589db0 (+0x30 = RMS 0x63589de0)."""
        cands = []
        for n, a, b, d in self.pe.datasecs():
            for i in range(0, len(d) - 48, 4):
                p = struct.unpack_from('<12I', d, i)
                if not self.pe.in_image(p[0]):
                    continue
                ok = True
                for k in range(11):
                    dd = p[k + 1] - p[k]
                    if dd not in (4, 8, 16, 32, 64, 128, 256):
                        ok = False
                        break
                if ok:
                    cands.append((a + i, p))
        for va, p in cands:
            cb = [int(math.log2(p[k + 1] - p[k])) for k in range(11)]
            rms0 = self.pe.read(va + 48, 8)
            if rms0[:2] == b'\0\0':              # RMS table starts with small values 0,0,0,..
                return va, list(p), cb
        if cands:
            va, p = cands[0]
            return va, list(p), [int(math.log2(p[k + 1] - p[k])) for k in range(11)]
        raise LocateError('de-quantiser pointer array not found')

    def coef_bits(self, ctab, cb11):
        """Full CB[12]: find the 11-byte prefix in data (closest to HDRBITS) to recover CB[11]."""
        pref = bytes(cb11)
        hits = self.data_find(pref)
        if hits:
            h = min(hits, key=lambda x: abs(x - ctab['hdrbits_va']))
            return h, list(self.pe.read(h, 12))
        return None, cb11 + [cb11[-1]]

    def rms_table_from_code(self):
        """mov ax, w [eax*2 + RMS] right after the 'RMSNa overflow' fprintf (Gedvm160 0x640b877c)."""
        s = self.data_find(RMSNA)
        if s:
            i = self.code.find(b'\x68' + struct.pack('<I', s[0]))
            # mov r16, word [eax*2 + RMS]   (66 8b /r, ModRM 00 rrr 100, SIB 01 000 101)
            m = re.search(rb'\x66\x8b[\x04\x0c\x14\x1c\x2c\x34\x3c]\x45(....)', self.code[i:i + 64], re.S)
            if m:
                self.ev['rms'] = 'mov ax,[eax*2+T] after RMSNa @%08x' % (self.tbase + i)
                return _d32(m.group(1))
        raise LocateError('RMS table not found')

    def rms_len(self, rms_va):
        """Number of valid RMS indices: from the 'cmp idx, LIMIT' guarding the "RMSNa overflow" message
        (Engvm160 0x6350db03 cmp eax,0x10b; Dunvm160 0x632086e1 cmp w[..],0x103)."""
        s = self.data_find(RMSNA)
        lim = None
        if s:
            i = self.code.find(b'\x68' + struct.pack('<I', s[0]))
            if i > 0:
                win = self.code[max(0, i - 40):i]
                for m in re.finditer(rb'\x3d(..)\x00\x00', win, re.S):            # cmp eax, imm32
                    lim = struct.unpack('<H', m.group(1))[0]
                for m in re.finditer(rb'\x66\x81\x3d....(..)', win, re.S):         # cmp word [m], imm16
                    lim = struct.unpack('<H', m.group(1))[0]
                if lim:
                    self.ev['rms_len'] = 'cmp before RMSNa push @%08x' % (self.tbase + i)
                    return lim
        n, prev = 0, -1
        while n < 1024:
            v = self.pe.u16(rms_va + 2 * n)
            if v < prev:
                break
            prev = v
            n += 1
        return n

    # ---- frame-count table ------------------------------------------------------------------------
    def framecount_candidates(self, segents):
        """byte table FC[id] (id 1..N): number of frames of segment id; FC[id]==0 <=> segment absent.
        Code: Engvm160 0x63501989 movzx dx,byte [ecx+0x63510087].  Found structurally by matching the
        zero pattern of the segment index."""
        N = len(segents) - 1
        mask = np.array([1 if segents[i][0] else 0 for i in range(1, N + 1)], np.uint8)
        out = []
        for n, a, b, d in self.pe.datasecs():
            arr = np.frombuffer(d, np.uint8)
            nz = (arr != 0).astype(np.uint8)
            L = len(arr) - N
            if L <= 0:
                continue
            cand = np.arange(L)
            for k in range(0, N, max(1, N // 97)):
                cand = cand[nz[cand + k] == mask[k]]
                if len(cand) == 0:
                    break
            for c in cand[:200]:
                if np.array_equal(nz[c:c + N], mask):
                    out.append(a + int(c) - 1)          # VA such that FC[id] = byte at va+id
        return out

    # ---- speaker presets ----------------------------------------------------------------------------
    def speaker_table(self):
        """{i16 rate_offset, i16 pitch_offset}[10] indexed by speaker 1..9 (vfSetSpkr).
        Engvm160 0x6357f504 (refs 0x63508caf movsx edx,w[eax*4+T]; 0x63508eed mov dx,w[eax*4+T+2])."""
        a = {}
        for va, m in self.code_find(rb'\x0f\xbf[\x04\x0c\x14\x1c\x34\x3c][\x85\x8d\x95\x9d\xb5\xbd](....)'):
            a.setdefault(_d32(m.group(1)), []).append(va)
        b = {}
        for va, m in self.code_find(rb'\x66\x8b[\x04\x0c\x14\x1c\x34\x3c][\x85\x8d\x95\x9d\xb5\xbd](....)'):
            b.setdefault(_d32(m.group(1)), []).append(va)
        for d in sorted(a):
            if d + 2 in b and self.pe.in_image(d):
                self.ev['speaker_table'] = 'movsx [r*4+%08x] @%08x + mov [r*4+%08x] @%08x' % (d, a[d][0], d + 2, b[d + 2][0])
                return d
        return None

    def voice_quality_table(self):
        """9 records x 0x24 bytes (9 floats) per speaker, loaded by sub_6350b31e (Engvm160 0x63589a38).
        debug build: imul eax,eax,0x24 ; mov ecx,[eax+T]."""
        cands = {}
        for va, m in self.code_find(rb'\x6b[\xc0\xc9\xd2]\x24\x8b[\x80-\xbf](....)'):
            cands.setdefault(_d32(m.group(1)), []).append(va)
        if len(cands) >= 5:
            t = min(cands)
            self.ev['voice_quality'] = 'imul *0x24 refs @%08x' % cands[t][0]
            return t
        return None

    def pitch_table(self):
        """Pitch-period table: u16 P[idx] ~= P0 * 2^(-idx/48) samples (Engvm160 0x63587014, 358 entries,
        ref 0x63501fdd mov dx,w[eax*2+T] after add eax,[ecx+0xaef4])."""
        for va, m in self.code_find(rb'\x03\x81\xf4\xae\x00\x00\x66\x8b\x14\x45(....)'):
            self.ev['pitch_table'] = 'code @%08x' % va
            return _d32(m.group(1))
        for n, a, b, d in self.pe.datasecs():
            for al in (0, 2):
                arr = np.frombuffer(d[al:len(d) - ((len(d) - al) % 2)], '<u2').astype(np.int32)
                for i in np.nonzero((arr > 200) & (arr < 700))[0]:
                    if i + 200 >= len(arr):
                        continue
                    seg = arr[i:i + 49]
                    if np.all(np.diff(seg) < 0) and abs(seg[48] * 2 - seg[0]) <= 3:
                        if i > 0 and seg[0] < arr[i - 1] < 1000:
                            continue
                        self.ev['pitch_table'] = 'structural (geometric run)'
                        return a + al + 2 * int(i)
        return None

    def volume_table(self):
        """i16 VOL[10] (vfSetVol 0..9 -> lattice input gain, Q8).  Engvm160 0x635109d0 (sub_6350256e)."""
        for va, m in self.code_find(rb'\x0f\xbf[\x04\x0c\x14]\x45(....)'):
            t = _d32(m.group(1))
            b = self.pe.read(t, 20)
            if len(b) < 20:
                continue
            v = struct.unpack('<10h', b)
            if v[0] == 0 and all(v[i] < v[i + 1] for i in range(9)) and v[9] < 2000:
                self.ev['volume_table'] = 'movsx r,[r*2+T] @%08x' % va
                return t
        return None

    def phone_tables(self):
        """phone byte -> class index map (256 bytes) and diphone matrix (u16, row stride S words).
        debug: Engvm160 0x63509c8a mov dl,[ecx+PMAP]; imul edx,edx,0x66; mov dx,[edx+ecx*2+MAT]
        opt:   Dunvm160 0x63206609 imul eax,eax,0x2f; add eax,ecx; mov ax,[eax*2+MAT]; and ah,0x9f"""
        r = {}
        if self.build() == 'debug':
            h = [x for x in self.code_find(rb'\x8a\x91(....)\x6b\xd2(.)') if self.pe.in_image(_d32(x[1].group(1)))]
            h2 = [x for x in self.code_find(rb'\x66\x8b\x94\x4a(....)') if self.pe.in_image(_d32(x[1].group(1)))]
            if h and h2:
                r['pmap'] = _d32(h[0][1].group(1))
                r['row_bytes'] = h[0][1].group(2)[0]
                r['matrix'] = _d32(h2[0][1].group(1))
        if 'matrix' not in r:
            h = self.code_find(rb'\x6b\xc0(.)\x03\xc1\x66\x8b\x04\x45(....)\x80\xe4\x9f')
            if h:
                r['row_bytes'] = h[0][1].group(1)[0] * 2
                r['matrix'] = _d32(h[0][1].group(2))
                w = self.code[h[0][0] - self.tbase - 16:h[0][0] - self.tbase]
                m = re.search(rb'\x0f\xb6\x05(....)\x0f\xb6\x0d(....)', w, re.S)
                if m:
                    r['fallback_pair_va'] = (_d32(m.group(1)), _d32(m.group(2)))
        if 'matrix' not in r:
            return None
        if 'pmap' not in r:
            nph = r['row_bytes'] // 2 - 1
            fb = r.get('fallback_pair_va')
            cands = ([fb[0] - 0x23] if fb else [])
            for va in cands:
                t = self.pe.read(va, 256)
                if len(t) == 256 and t[0] == 0 and max(t) == nph:
                    r['pmap'] = va
        # boundary-diphone offset ('-' between words): ids 1..LIM get +OFS
        m = self.code_find(rb'\x81\xf9(....)\x7f.\x0f\xbf\x55\xe0\x85\xd2\x7e.\x66\x8b\x45\xe0\x66\x05(..)')
        if m:
            r['boundary_limit'] = _d32(m[0][1].group(1)); r['boundary_offset'] = struct.unpack('<H', m[0][1].group(2))[0]
        else:
            m = self.code_find(rb'\x66\x3d(..)\x7f.\x66\x85\xc0\x7e.\x05(....)')
            if m:
                r['boundary_limit'] = struct.unpack('<H', m[0][1].group(1))[0]; r['boundary_offset'] = _d32(m[0][1].group(2))
        # polyphone tables (debug build): T1[v] range, then (lo,hi) per extension, strings/ids per length
        m1 = self.code_find(rb'\x66\x8b\x0c\x45(....)\x66\x89\x4d\xfc\x0f\xbf\x55\xe0\x0f\xbf\x04\x55(....)')
        m2 = self.code_find(rb'\x66\x8b\x14\x45(....)\x52\x0f\xbf\x45\xfc\x0f\xbf\x4d\xec\x03\xc1\x66\x8b\x14\x45(....)')
        m3 = self.code_find(rb'\x8b\x0c\xcd(....)\x33\xc0\x8a\x44\x11\xff')
        if m1 and m2 and m3:
            r['poly_index'] = _d32(m1[0][1].group(1))           # u16 per diphone id: first ext index
            r['poly_hi'] = _d32(m2[0][1].group(1))               # u16 per ext: hi index
            r['poly_lo'] = _d32(m2[0][1].group(2))               # u16 per ext: lo index
            r['poly_strtab'] = _d32(m3[0][1].group(1))           # {u8* strings, u16* ids}[len]
        return r

    def registration(self):
        """Registry block written by DllRegisterServer (Engvm160 0x63590258): voice name/CLSID/MiscInfo."""
        out = {}
        d = self.pe.raw
        m = re.search(rb'SOFTWARE\\L&H\\TTS\\V6\.0\\Voice\\([A-Z_]+)\x00', d)
        if m:
            out['lang_key'] = m.group(1).decode()
        m = re.search(rb'CLSID\\(\{[0-9A-Fa-f-]{36}\})\\MiscInfo', d)
        if m:
            out['clsid'] = m.group(1).decode()
            i = d.find(m.group(1) + b'\0')
            while i >= 0:
                nm = d[i - 0x200:i].split(b'\0')[0]
                if nm and len(nm) < 40 and all(32 <= c for c in nm):
                    out['name'] = nm.decode('latin1')
                    break
                i = d.find(m.group(1) + b'\0', i + 1)
        for key in (b'Name', b'Voice Type', b'Age', b'Data File', b'Version'):
            for mm in re.finditer(re.escape(key) + rb'\x00', d):
                if d[mm.start() - 1] != 0:
                    continue
                v = d[mm.start() + 0x200:mm.start() + 0x400].split(b'\0')[0]
                if v and all(32 <= c < 127 for c in v):
                    out[key.decode()] = v.decode('latin1')
                    break
        return out

    def code_info(self):
        """32-byte block returned by TtsEgGetCodeInfo (ordinal 99), used by the core as licence check."""
        va = self.pe.exports.get('TtsEgGetCodeInfo')
        if not va:
            return None
        b = self.pe.read(va, 64)
        for pat in (rb'\x68(....)', rb'\xbe(....)'):
            m = re.search(pat, b, re.S)
            if m and self.pe.in_image(_d32(m.group(1))):
                return self.pe.read(_d32(m.group(1)), 32)
        return None


# =====================================================================================================
#  Bit stream (MSB-first inside little-endian 32-bit words) - Engvm160 sub_6350d5ec / Dunvm160 0x6320840e
# =====================================================================================================
class BitReader:
    def __init__(self, words, pos=0):
        self.w = words          # array of u32
        self.p = pos            # word index
        self.cur = int(words[pos]) if pos < len(words) else 0
        self.left = 32
        self.nbits = 0

    def get(self, n):
        self.nbits += n
        if n == 0:
            return 0
        hi = 0
        if n > self.left:
            hi = (self.cur >> (32 - n)) & 0xffffffff
            self.p += 1
            self.cur = int(self.w[self.p]) if self.p < len(self.w) else 0
            n -= self.left
            self.left = 32
        r = hi + (self.cur >> (32 - n))
        self.cur = (self.cur << n) & 0xffffffff
        self.left -= n
        return r & 0xffff


class BitWriter:
    def __init__(self):
        self.bits = []

    def put(self, v, n):
        for i in range(n - 1, -1, -1):
            self.bits.append((int(v) >> i) & 1)

    def words(self):
        # The original encoder always flushes floor(nbits/32)+1 words: when nbits is a multiple of 32 an
        # extra all-zero word follows (verified on every segment of every voice).
        b = self.bits + [0] * (32 - (len(self.bits) % 32))
        out = []
        for i in range(0, len(b), 32):
            v = 0
            for x in b[i:i + 32]:
                v = (v << 1) | x
            out.append(v)
        return out


# =====================================================================================================
#  Codec + segment object model
# =====================================================================================================
class Codec:
    """Bit allocation of one voice font.  Parameter groups (index i, enabled when ENABLED[i]):
         0 : 12 reflection coefficients (k1..k12), delta coded against a per-segment key
         2 : RMS index (-> RMS table = excitation/residual RMS)
         4 : 'p4'  glottal aspiration (breathiness) amount, scaled by x/256 * speaker factor
         7 : voicing (0 = unvoiced noise excitation, >0 voiced pulse; 3-bit in some voices)
       variant 'q'    : key base = getbits(CB[k]); frame idx = code+base -> DQ[k][idx]  (Engvm160 sub_6350d6b6)
       variant 'raw8' : key base = getbits(FULLBITS[0]=8); frame value = int8(code+base-0x80)   (Gedvm160 0x640b8537)"""
    def __init__(self, hdrbits, fullbits, enabled, cb, dq_tables, rms):
        self.hdrbits, self.fullbits, self.enabled, self.cb = hdrbits, fullbits, enabled, cb
        self.dq = dq_tables
        self.rms = rms
        self.variant = 'q' if dq_tables else 'raw8'
        self.updflag = self.variant == 'q'      # per-frame "coefficients updated" bit exists only in 'q' builds

    def keybits(self, k):
        return self.cb[k] if self.variant == 'q' else self.fullbits[0]

    def kvalue(self, k, base, code):
        if self.variant == 'q':
            v = (code + ((base + 0x80) & 0xff) - 0x80) & 0xff
            return v, (self.dq[k][v] if self.cb[k] < 8 and v < len(self.dq[k]) else (v - 256 if v > 127 else v))
        v = (code + base - 0x80) & 0xff
        return v, (v - 256 if v > 127 else v)

    def to_json(self):
        return dict(variant=self.variant, hdrbits=self.hdrbits, fullbits=self.fullbits, enabled=self.enabled,
                    cb=self.cb, dq=self.dq, rms=self.rms)


def decode_segment(codec, words, pos, nframes):
    """Decode one segment.  Returns dict with raw codes (enough to re-encode bit-exactly) and decoded
    parameters per frame.  Mirrors Engvm160 sub_6350d56c (segment header) + sub_6350da6b (frame)."""
    br = BitReader(words, pos)
    C = codec
    hdr = [0] * 10
    key0 = None
    pkey = {}
    for i in range(10):
        if not C.enabled[i]:
            continue
        hdr[i] = br.get(C.hdrbits[i])
        if i == 0:
            if hdr[0] == 0:
                base = [br.get(C.keybits(k)) for k in range(12)]
                dbits = [br.get(4) for k in range(12)]
                key0 = dict(base=base, dbits=dbits)
        elif i != 9:
            if hdr[i] == 0:
                b = br.get(C.fullbits[i]); db = br.get(4)
                pkey[i] = dict(mode=0, base=b, dbits=db)
            elif hdr[i] == 1:
                nb = br.get(4); mag = br.get(nb); sign = br.get(1); db = br.get(4)
                pkey[i] = dict(mode=1, nb=nb, mag=mag, sign=sign, dbits=db)
            else:
                pkey[i] = dict(mode=hdr[i])
    frames = []
    cur_idx = [0] * 12
    cur_k = [0] * 12
    last = {i: None for i in range(10)}
    out = {i: 0 for i in range(10)}
    for f in range(nframes):
        fr = dict(sil=br.get(1))
        for i in range(10):
            if not C.enabled[i]:
                continue
            if i == 0:
                if fr['sil']:
                    continue
                upd = br.get(1) if C.updflag else 1         # 'raw8' builds have no update flag
                fr['upd'] = upd
                if upd and hdr[0] == 0:
                    codes = [br.get(key0['dbits'][k]) for k in range(12)]
                    fr['kc'] = codes
                    for k in range(12):
                        cur_idx[k], cur_k[k] = C.kvalue(k, key0['base'][k], codes[k])
            elif i != 9:
                if fr['sil']:
                    last[i] = None
                    continue
                pk = pkey.get(i, {})
                if pk.get('mode') == 0:
                    c = br.get(pk['dbits']); fr['p%d' % i] = c
                    out[i] = (pk['base'] + c) & 0xffff
                elif pk.get('mode') == 1:
                    base = -pk['mag'] if pk['sign'] == 1 else pk['mag']
                    if last[i] is not None:
                        c = br.get(pk['dbits']); fr['p%d' % i] = c
                        out[i] = (last[i] + c + base) & 0xffff
                    else:
                        c = br.get(C.fullbits[i]); fr['p%d' % i] = c
                        out[i] = c
                    last[i] = out[i]
        fr['k'] = list(cur_k)
        fr['kidx'] = list(cur_idx)
        if fr['sil']:
            fr['rms_idx'] = 0; fr['rms'] = 0; fr['voicing'] = 0
        else:
            ri = out[2]
            fr['rms_idx'] = ri
            fr['rms'] = C.rms[ri] if 0 <= ri < len(C.rms) else 0
            fr['voicing'] = out[7]
        fr['p4val'] = out[4]
        frames.append(fr)
    return dict(hdr=hdr, key0=key0, pkey={str(k): v for k, v in pkey.items()}, frames=frames,
                nbits=br.nbits, words_used=br.nbits // 32 + 1)


def encode_segment(codec, seg):
    """Inverse of decode_segment: returns the list of u32 words (zero padded, floor(nbits/32)+1 words)."""
    C = codec
    bw = BitWriter()
    hdr = seg['hdr']
    key0 = seg['key0']
    pkey = {int(k): v for k, v in seg['pkey'].items()}
    for i in range(10):
        if not C.enabled[i]:
            continue
        bw.put(hdr[i], C.hdrbits[i])
        if i == 0:
            if hdr[0] == 0:
                for k in range(12):
                    bw.put(key0['base'][k], C.keybits(k))
                for k in range(12):
                    bw.put(key0['dbits'][k], 4)
        elif i != 9:
            pk = pkey.get(i, {})
            if pk.get('mode') == 0:
                bw.put(pk['base'], C.fullbits[i]); bw.put(pk['dbits'], 4)
            elif pk.get('mode') == 1:
                bw.put(pk['nb'], 4); bw.put(pk['mag'], pk['nb']); bw.put(pk['sign'], 1); bw.put(pk['dbits'], 4)
    last = {i: None for i in range(10)}
    for fr in seg['frames']:
        bw.put(fr['sil'], 1)
        for i in range(10):
            if not C.enabled[i]:
                continue
            if i == 0:
                if fr['sil']:
                    continue
                if C.updflag:
                    bw.put(fr['upd'], 1)
                if (fr['upd'] or not C.updflag) and hdr[0] == 0:
                    for k in range(12):
                        bw.put(fr['kc'][k], key0['dbits'][k])
            elif i != 9:
                if fr['sil']:
                    last[i] = None
                    continue
                pk = pkey.get(i, {})
                if pk.get('mode') == 0:
                    bw.put(fr['p%d' % i], pk['dbits'])
                elif pk.get('mode') == 1:
                    bw.put(fr['p%d' % i], pk['dbits'] if last[i] is not None else C.fullbits[i])
                    last[i] = 1
    return bw.words()


def quantise_segment(codec, frames, p4_default=77):
    """WRITER for new voices: build a raw segment (all header modes 0) from decoded parameters.
    frames: list of dict(k=[12 ints, Q7], rms_idx=int, voicing=int, p4val=int, sil=0/1).
    'q' variant: k values are mapped to the nearest de-quantiser entry.  Returns a seg dict accepted by
    encode_segment (and decode_segment(encode_segment(x)) reproduces the quantised parameters)."""
    C = codec
    idx_frames = []
    for fr in frames:
        if fr.get('sil'):
            idx_frames.append(None)
            continue
        if C.variant == 'q':
            idx = [int(np.argmin(np.abs(np.array(C.dq[k]) - fr['k'][k]))) for k in range(12)]
        else:
            idx = [(int(fr['k'][k]) + 128) for k in range(12)]       # biased so that min is >= 0
        idx_frames.append(idx)
    real = [x for x in idx_frames if x is not None]
    base = [min(x[k] for x in real) if real else 0 for k in range(12)]
    dbits = [int(max(x[k] for x in real) - base[k]).bit_length() if real else 0 for k in range(12)]
    # 'q'   : decoder idx = code + base        -> key = base
    # 'raw8': decoder v = code + key - 0x80 with v = k & 0xff and idx = k + 128 -> key = base (idx domain)
    seg = dict(hdr=[0] * 10, key0=dict(base=list(base), dbits=dbits), pkey={}, frames=[])
    names = {2: 'rms_idx', 4: 'p4val', 7: 'voicing'}
    for i in (2, 4, 7):
        if not C.enabled[i]:
            continue
        vals = [int(fr.get(names[i], p4_default if i == 4 else 0)) for fr in frames if not fr.get('sil')]
        b = min(vals) if vals else 0
        seg['pkey'][str(i)] = dict(mode=0, base=b, dbits=int((max(vals) - b) if vals else 0).bit_length())
    prev = None
    for fr, idx in zip(frames, idx_frames):
        o = dict(sil=1 if fr.get('sil') else 0)
        if not o['sil']:
            o['upd'] = 1 if (idx != prev or not C.updflag) else 0
            if o['upd']:
                o['kc'] = [idx[k] - base[k] for k in range(12)]
                prev = idx
            for i in (2, 4, 7):
                if C.enabled[i]:
                    o['p%d' % i] = int(fr.get(names[i], p4_default if i == 4 else 0)) - seg['pkey'][str(i)]['base']
        seg['frames'].append(o)
    return seg


# =====================================================================================================
#  Voice font
# =====================================================================================================
class VoiceFont:
    def __init__(self, path):
        self.path = path
        self.pe = PEImage(path)
        self.loc = Locator(self.pe)
        self.build = self.loc.build()
        self._tables = None
        self._load()

    def _load(self):
        pe, L = self.pe, self.loc
        ct = L.codec_tables()
        # 'raw8' builds read the coefficient keys with an absolute "movzx ax, byte [FULLBITS+0]"
        # (Gedvm160 0x640b854a, Kokvm160 0x64d699f8, Spevm160 0x10007b98, Jpjvm160 0x64a6b578)
        # (the debug build also contains that instruction, but in a dead '#if 0' branch -> always 'q')
        raw8 = self.build == 'opt' and bool(L.code_find(re.escape(b'\x66\x0f\xb6\x05' + struct.pack('<I', ct['fullbits_va']))))
        try:
            if raw8:
                L.ev['variant'] = 'raw8: movzx ax,[FULLBITS] in coefficient key loop'
                raise LocateError('raw8')
            dqva, dqptr, cb11 = L.dequant()
            cbva, cb = L.coef_bits(ct, cb11)
            dq = []
            for k in range(12):
                n = 1 << cb[k]
                dq.append([x - 256 if x > 127 else x for x in pe.read(dqptr[k], n)])
            rms_va = dqva + 48
        except LocateError:
            dqva = dqptr = cbva = None                      # 'raw8' variant: no de-quantiser
            cb = [ct['fullbits'][0]] * 12
            dq = None
            rms_va = L.rms_table_from_code()
        nrms = L.rms_len(rms_va)
        rms = list(struct.unpack('<%dH' % nrms, pe.read(rms_va, 2 * nrms)))
        self.codec = Codec(ct['hdrbits'], ct['fullbits'], ct['enabled'], cb, dq, rms)
        self.addr = dict(hdrbits=ct['hdrbits_va'], fullbits=ct['fullbits_va'], enabled=ct['enabled_va'],
                         cb=cbva, dq_ptrs=dqva, rms=rms_va)
        self.dq_table_vas = dqptr
        self._load_segments(L.segtab())

    def _seg_entries(self, t0):
        ents = [(0, 0)]
        i = 1
        while True:
            b = self.pe.read(t0 + 8 * i, 8)
            if len(b) < 8:
                break
            p, o = struct.unpack('<II', b)
            if not ((p == 0 and o == 0) or (self.pe.in_image(p) and o < 0x100000)):
                break
            ents.append((p, o))
            i += 1
        while len(ents) > 1 and ents[-1] == (0, 0):
            ents.pop()
        return ents

    def _load_segments(self, t0):
        best = None
        for t in (t0, t0 + 8, t0 - 8):
            ents = self._seg_entries(t)
            if len(ents) < 50:
                continue
            for fc in self.loc.framecount_candidates(ents):
                score = self._validate(ents, fc, sample=64)
                if best is None or score > best[0]:
                    best = (score, t, ents, fc)
            if best and best[0] >= 0.999:
                break
        if not best:
            raise LocateError('frame count table not found')
        score, t0, ents, fcva = best
        self.addr['segtab'] = t0
        self.addr['framecount'] = fcva
        self.entries = ents
        self.nseg = len(ents) - 1
        self.framecount = [0] + list(self.pe.read(fcva + 1, self.nseg))
        self.chunks = {}
        for p, o in ents:
            if p:
                self.chunks[p] = max(self.chunks.get(p, 0), o)
        self._words = {}
        for p in self.chunks:
            sec = self.pe.sec(p)
            n = (sec[2] - p) // 4
            self._words[p] = np.frombuffer(self.pe.read(p, 4 * n), '<u4')

    def _validate(self, ents, fcva, sample=None):
        nseg = len(ents) - 1
        fcs = self.pe.read(fcva + 1, nseg)
        ok = tot = 0
        ids = [i for i in range(1, nseg + 1) if ents[i][0]]
        if sample:
            ids = ids[::max(1, len(ids) // sample)]
        words = {}
        for i in ids:
            p, o = ents[i]
            nxt = self._next_offset(ents, i)
            if nxt is None:
                continue
            if p not in words:
                sec = self.pe.sec(p)
                words[p] = np.frombuffer(self.pe.read(p, (sec[2] - p) // 4 * 4), '<u4')
            tot += 1
            try:
                s = decode_segment(self.codec, words[p], o, fcs[i - 1])
                if s['words_used'] == nxt - o:
                    ok += 1
            except Exception:
                pass
        return ok / tot if tot else 0

    @staticmethod
    def _next_offset(ents, i):
        p, o = ents[i]
        for j in range(i + 1, len(ents)):
            if ents[j][0] == p:
                return ents[j][1]
            if ents[j][0]:
                return None
        return None

    # --------------------------------------------------------------------------------------------
    def segment(self, sid):
        p, o = self.entries[sid]
        if not p:
            return None
        s = decode_segment(self.codec, self._words[p], o, self.framecount[sid])
        s['id'] = sid
        s['chunk'] = p
        s['offset'] = o
        nxt = self._next_offset(self.entries, sid)
        s['words_alloc'] = (nxt - o) if nxt is not None else None
        return s

    def original_words(self, sid, n):
        p, o = self.entries[sid]
        return [int(x) for x in self._words[p][o:o + n]]

    # --------------------------------------------------------------------------------------------
    def tables(self):
        """Everything except the segment bit streams (cached)."""
        if self._tables is not None:
            return self._tables
        pe, L = self.pe, self.loc
        out = dict(file=os.path.basename(self.path), build=self.build, image_base='0x%08x' % pe.base,
                   version=pe.version_strings(), registration=L.registration())
        ci = L.code_info()
        out['code_info_hex'] = ci.hex() if ci else None
        if ci:
            out['code_info_text'] = ''.join(chr(c) if 32 <= c < 127 else '.' for c in ci)
        st = L.speaker_table()
        if st:
            self.addr['speaker_table'] = st
            out['speakers'] = [dict(id=s, rate_offset=pe.i16(st + 4 * s), pitch_offset=pe.i16(st + 4 * s + 2))
                               for s in range(1, 10)]
        vq = L.voice_quality_table() if self.build == 'debug' else None
        if vq and 'speakers' in out:
            self.addr['voice_quality'] = vq
            # field semantics from sub_6350b31e -> setters 0x6350b2c0..0x6350b311 and their uses in sub_6350a652
            names = ['return_decay', 'p4_scale', 'shimmer', 'oq_jitter', 'oq_long_period', 'oq_short_period',
                     'unused_18', 'unused_1c', 'tilt']
            for s in range(1, 10):
                v = struct.unpack('<9f', pe.read(vq + (s - 1) * 0x24, 0x24))
                out['speakers'][s - 1]['voice_quality'] = {n: round(x, 6) for n, x in zip(names, v)}
        # intonation label table (debug build, sub_6350d014): 16-byte records {u16 label char, 7 x i16 shape params}
        # referenced as [eax+T+8]==1 / w[edx+T+0xc] / b[ecx+T] (Engvm160 0x63589c20, 25 records); the label
        # chars are the values of the a4 input track (e.g. 'A' = pitch accent, verified with the harness).
        if self.build == 'debug':
            m = [x for x in L.code_find(rb'\x83\xb8(....)\x01') if pe.in_image(_d32(x[1].group(1)))]
            if m:
                tb = _d32(m[0][1].group(1)) - 8
                labs = []
                for i in range(64):
                    rec = struct.unpack('<8h', pe.read(tb + 16 * i, 16))
                    if not (32 < rec[0] < 127):
                        break
                    labs.append(dict(label=chr(rec[0]), params=list(rec[1:])))
                self.addr['intonation_labels'] = tb
                out['intonation_labels'] = labs
        pt = L.pitch_table()
        if pt:
            self.addr['pitch_table'] = pt
            vals = []
            while len(vals) < 512:
                v = pe.i16(pt + 2 * len(vals))
                if vals and (v > vals[-1] or v <= 0):
                    break
                vals.append(v)
            out['pitch_period_table'] = vals
        vt = L.volume_table()
        if vt:
            self.addr['volume_table'] = vt
            out['volume_table'] = list(struct.unpack('<10h', pe.read(vt, 20)))
        ph = L.phone_tables()
        if ph:
            try:
                out['phones'] = self._phones(ph)
            except Exception as e:
                out['phones_error'] = repr(e)
        out['addresses'] = {k: ('0x%08x' % v if isinstance(v, int) else v) for k, v in self.addr.items()}
        out['evidence'] = L.ev
        self._tables = out
        return out

    def _phones(self, ph):
        pe = self.pe
        r = dict(row_bytes=ph['row_bytes'])
        nph = ph['row_bytes'] // 2 - 1
        self.nph = nph
        if 'pmap' in ph:
            pm = pe.read(ph['pmap'], 256)
            inv = {}
            for c in range(256):
                if pm[c]:
                    inv.setdefault(pm[c], []).append(c)
            r['pmap_va'] = '0x%08x' % ph['pmap']
            r['phone_codes'] = {str(k): [('%c' % c) if 33 <= c < 127 else '\\x%02x' % c for c in v]
                                for k, v in sorted(inv.items())}
            self.phone_of_class = {k: v[0] for k, v in inv.items()}
            self.class_of_byte = list(pm)
        n = (nph + 1) * (nph + 1)
        mat = struct.unpack('<%dH' % n, pe.read(ph['matrix'], 2 * n))
        self.matrix = mat
        r['matrix_va'] = '0x%08x' % ph['matrix']
        r['nphones'] = nph
        for k in ('boundary_limit', 'boundary_offset', 'poly_index', 'poly_lo', 'poly_hi', 'poly_strtab'):
            if k in ph:
                r[k] = ph[k] if k.startswith('boundary') else '0x%08x' % ph[k]
        self.boundary = (ph.get('boundary_limit'), ph.get('boundary_offset'))
        names = {}
        if hasattr(self, 'phone_of_class'):
            def pn(cl):
                c = self.phone_of_class.get(cl)
                return ('%c' % c) if c is not None and 33 <= c < 127 else ('\\x%02x' % c if c is not None else '?')
            bl, bo = self.boundary
            for L_ in range(1, nph + 1):
                for R_ in range(1, nph + 1):
                    sid = mat[L_ * (nph + 1) + R_] & 0x9fff
                    if sid:
                        names.setdefault(sid, []).append(pn(L_) + '-' + pn(R_))
                        if bl is not None and 0 < sid <= bl:
                            names.setdefault(sid + bo, []).append(pn(L_) + '_-_' + pn(R_))
            if 'poly_index' in ph:
                try:
                    self._polyphones(ph, names, pn)
                except Exception as e:  # pragma: no cover
                    r['poly_error'] = repr(e)
        self.segnames = {k: sorted(set(v)) for k, v in names.items()}
        r['named_segments'] = len(self.segnames)
        return r

    def _polyphones(self, ph, names, pn):
        """Debug-build polyphone tables (Engvm160 sub_63509c56 / sub_63509fc4)."""
        pe = self.pe
        nph = self.nph
        for L_ in range(1, nph + 1):
            for R_ in range(1, nph + 1):
                v = self.matrix[L_ * (nph + 1) + R_] & 0x9fff
                if not v:
                    continue
                a = pe.i16(ph['poly_index'] + 2 * v)
                b = pe.i16(ph['poly_index'] + 2 * v + 2)
                for ext in range(1, b - a + 1):
                    lo = pe.i16(ph['poly_lo'] + 2 * (a + ext))
                    hi = pe.i16(ph['poly_hi'] + 2 * (a + ext))
                    sp = pe.u32(ph['poly_strtab'] + 8 * ext)
                    ip = pe.u32(ph['poly_strtab'] + 8 * ext + 4)
                    if not sp or not ip or not (0 < lo <= hi < 4096):
                        continue
                    for j in range(lo, hi + 1):
                        s = pe.read(sp + (j - 1) * ext, ext)
                        sid = pe.i16(ip + 2 * (j - 1))
                        if sid > 0:
                            ss = ''.join(('%c' % c) if 33 <= c < 127 else '\\x%02x' % c for c in s)
                            names.setdefault(sid, []).append(pn(L_) + '-' + pn(R_) + '+' + ss)

    def lookup_pair(self, a, b):
        """segment id for the phone pair (bytes a,b) through the diphone matrix (sub_63509c56)."""
        self.tables()
        la, lb = self.class_of_byte[a], self.class_of_byte[b]
        return self.matrix[la * (self.nph + 1) + lb] & 0x9fff


# =====================================================================================================
#  Prototype synthesiser (numpy).  Structure follows Engvm160:
#     excitation per pitch period  sub_6350a652 (voiced: polynomial glottal pulse + aspiration, unvoiced:
#     uniform noise with RMS = excitation RMS, sqrt(3) scaling) ->  12-stage lattice  sub_63501000
#     (k in Q7, x_{i-1} = x_i - k_i b_{i-1}, b_i = b_{i-1} + k_i x_{i-1}) -> de-emphasis y += D*y[-1]
#     (D = 217/256) -> DC blocker -> >>4.   Excitation RMS is re-normalised when coefficients are
#     interpolated so that the signal RMS (= rms*sqrt(1/prod(1-k^2))) is preserved (sub_635028cf).
#  Not bit exact: the voice smooths the coefficient trajectories with a 31-tap FIR in a transformed domain
#  (sub_63502fe1) and adds flutter/jitter/shimmer; we use per-period linear interpolation.
# =====================================================================================================
def lattice_synth(exc, kframes, state=None):
    """exc: excitation samples (float); kframes: (n,12) array of k (float, -1..1) per sample."""
    b = np.zeros(13) if state is None else state
    y = np.zeros(len(exc))
    for n in range(len(exc)):
        x = exc[n]
        k = kframes[n]
        for i in range(11, -1, -1):
            x = x - k[i] * b[i]
            if i < 11:
                b[i + 1] = b[i] + k[i] * x
        b[0] = x
        y[n] = x
    return y, b


def glottal_period(N, oq=0.6, tilt=0.7, asp=0.0, rng=None, decay=0.3, A=1.0, state=None):
    """One pitch period of the voiced excitation, following Engvm160 sub_6350a652 -> sub_6350ab03 ->
    sub_6350b018 / sub_6350b284 (float re-implementation of the Q10 fixed-point code):
      Nopen = round(oq*N); open phase  v(i) = a*i*(i - 2/3*Nopen),  a = A / (Nopen^2 * sqrt(2*oq/135))
        (the 2/135 constant makes the open-phase RMS over the whole period equal A = excitation RMS)
      closed (return) phase  v(i) = decay * v(i-1)          (decay = speaker record +0x00, 0.3 for spk 1)
      breathiness            v *= 1 + asp*u, u ~ U(-1,1)    (asp = p4/256 * speaker record +0x04)
      spectral tilt          y(i) = v(i) - tilt*v(i-1)      (tilt = speaker record +0x20)
    state: dict carrying the previous period (inter-period smoothing 0.556*(v + 0.8*prev), sub_6350b018)."""
    no = max(2, min(N, int(round(oq * N))))
    i = np.arange(N, dtype=float)
    a = A / (no * no * math.sqrt(2.0 * oq / 135.0))
    v = np.zeros(N)
    v[:no] = a * i[:no] * (i[:no] - 2.0 * no / 3.0)
    if no < N:
        v[no:] = v[no - 1] * decay ** np.arange(1, N - no + 1)
    if state is not None:
        prev = state.get('prev')
        if prev is not None:
            m = min(len(prev), N)
            v[:m] = 0.556 * (v[:m] + 0.8 * prev[:m])
        state['prev'] = v.copy()
    if asp and rng is not None:
        v *= 1.0 + asp * rng.uniform(-1, 1, N)
    last = state.get('last', 0.0) if state is not None else 0.0
    y = v - tilt * np.concatenate([[last], v[:-1]])
    if state is not None:
        state['last'] = v[-1]
    return y


def synth_frames(frames, frame_len=44, f0=100.0, vol_gain=144, oq=(0.6, 0.7), tilt=0.7, p4_scale=0.6, seed=1,
                 f0_track=None, frame_lens=None, decay=0.3, speaker=None):
    """Render decoded frames (decode_segment()['frames']) to int16 PCM at 11025 Hz.
    frame_len : samples per frame (44 = 4 ms = the unstretched frame period of the voices)
    frame_lens: optional per-frame lengths (overrides frame_len) - as computed by the voice per phone
    f0        : constant pitch (Hz) or f0_track: per-frame list of Hz.
    speaker   : optional voice_quality dict (VoiceFont.tables()['speakers'][i]['voice_quality']) which
                overrides oq/tilt/p4_scale/decay."""
    if speaker:
        oq = (speaker.get('oq_long_period', oq[0]), speaker.get('oq_short_period', oq[1]))
        tilt = speaker.get('tilt', tilt)
        p4_scale = speaker.get('p4_scale', p4_scale)
        decay = speaker.get('return_decay', decay)
    rng = np.random.default_rng(seed)
    gstate = {}
    nfr = len(frames)
    if nfr == 0:
        return np.zeros(0, np.int16)
    fl = np.array(frame_lens if frame_lens is not None else [frame_len] * nfr, int)
    starts = np.concatenate([[0], np.cumsum(fl)])
    total = int(starts[-1])
    K = np.array([[c / 128.0 for c in fr['k']] for fr in frames])
    R = np.array([float(fr['rms']) for fr in frames])
    V = np.array([fr['voicing'] for fr in frames])
    P4 = np.array([fr['p4val'] for fr in frames], float)
    G = np.array([1.0 / max(1e-6, np.prod(1 - k * k)) for k in K])
    sigrms = R * np.sqrt(G)
    exc = np.zeros(total)
    ks = np.zeros((total, 12))
    pos = 0
    while pos < total:
        fi = int(np.searchsorted(starts, pos, 'right') - 1)
        fi = min(fi, nfr - 1)
        ff = f0_track[fi] if f0_track is not None else f0
        N = int(round(SR / ff)) if (V[fi] > 0 and ff > 0) else 55      # unvoiced "period": Engvm160 0x63501ee2 (0x37)
        N = max(10, min(N, 400))
        end = min(total, pos + N)
        c = (pos + end) / 2.0
        cf = (c - starts[fi]) / fl[fi] + fi - 0.5
        i0 = int(np.clip(np.floor(cf), 0, nfr - 1)); i1 = min(nfr - 1, i0 + 1); a = float(np.clip(cf - i0, 0, 1))
        k = (1 - a) * K[i0] + a * K[i1]
        g = 1.0 / max(1e-6, np.prod(1 - k * k))
        erms = ((1 - a) * sigrms[i0] + a * sigrms[i1]) / math.sqrt(g)
        n = end - pos
        if frames[fi]['sil']:
            e = np.zeros(n)
            gstate.clear()
        elif V[fi] > 0:
            # open quotient vs period (sub_6350af0f): <=35 samples -> oq_short, >=100 -> oq_long, linear between
            oqv = oq[0] if N >= 100 else (oq[1] if N <= 35 else oq[1] + (oq[0] - oq[1]) * (N - 35) / 65.0)
            e = glottal_period(N, oqv, tilt, P4[fi] / 256.0 * p4_scale, rng, decay=decay, A=erms, state=gstate)[:n]
        else:
            e = rng.uniform(-1, 1, n) * math.sqrt(3.0) * erms          # sub_6350a652 unvoiced branch
            gstate.clear()
        exc[pos:end] = e
        ks[pos:end] = k
        pos = end
    y, _ = lattice_synth(exc * vol_gain / 16.0, ks)
    D = 217 / 256.0                         # Engvm160 [0x635872e8] = 0xd9
    out = np.zeros_like(y)
    s = z = yprev = 0.0
    for n in range(len(y)):
        s = y[n] + D * s
        z = z * D + s - yprev
        yprev = s
        out[n] = z
    return np.clip(out, -32000, 32000).astype(np.int16)


def write_wav(path, pcm, rate=SR):
    with wave.open(path, 'wb') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(np.asarray(pcm, np.int16).tobytes())


# =====================================================================================================
#  Export helpers
# =====================================================================================================
def default_f0(vf):
    t = vf.tables()
    return 200.0 if t.get('registration', {}).get('Voice Type', '').lower().startswith('f') else 100.0


def extract(path, outdir, wav='first:40', npz=True, quiet=False):
    vf = VoiceFont(path)
    os.makedirs(outdir, exist_ok=True)
    tabs = dict(vf.tables())
    tabs['codec'] = vf.codec.to_json()
    tabs['nsegments'] = vf.nseg
    tabs['chunks'] = {'0x%08x' % p: n for p, n in vf.chunks.items()}
    segs = []
    bad = 0
    arrs = dict(seg_id=[], frame=[], sil=[], voicing=[], rms=[], rms_idx=[], p4=[], k=[])
    for sid in range(1, vf.nseg + 1):
        s = vf.segment(sid)
        if s is None:
            continue
        if s['words_alloc'] is not None and s['words_used'] != s['words_alloc']:
            bad += 1
        segs.append(dict(id=sid, names=getattr(vf, 'segnames', {}).get(sid, []), nframes=len(s['frames']),
                         chunk='0x%08x' % s['chunk'], word_offset=s['offset'], nbits=s['nbits'],
                         words_used=s['words_used'], words_alloc=s['words_alloc'],
                         hdr=s['hdr'], key0=s['key0'], pkey=s['pkey'],
                         frames=[{k: v for k, v in fr.items() if k != 'kidx'} for fr in s['frames']]))
        for j, fr in enumerate(s['frames']):
            arrs['seg_id'].append(sid); arrs['frame'].append(j); arrs['sil'].append(fr['sil'])
            arrs['voicing'].append(fr['voicing']); arrs['rms'].append(fr['rms']); arrs['rms_idx'].append(fr['rms_idx'])
            arrs['p4'].append(fr['p4val']); arrs['k'].append(fr['k'])
    tabs['segment_length_mismatches'] = bad
    base = os.path.splitext(os.path.basename(path))[0]
    with open(os.path.join(outdir, base + '.tables.json'), 'w') as f:
        json.dump(tabs, f, indent=1)
    import gzip
    with gzip.open(os.path.join(outdir, base + '.segments.json.gz'), 'wt', encoding='utf-8') as f:
        json.dump(segs, f)
    if npz:
        np.savez_compressed(os.path.join(outdir, base + '.frames.npz'),
                            **{k: np.array(v, np.int16 if k == 'k' else np.int32) for k, v in arrs.items()})
    nw = 0
    if wav and wav != '0':
        # loose WAVs for the first N segments; with --wav all every segment goes into one .zip
        # (thousands of tiny files waste a lot of space on large-cluster file systems)
        import zipfile, io
        wd = os.path.join(outdir, base + '_wav')
        os.makedirs(wd, exist_ok=True)
        f0 = default_f0(vf)
        ids = [s['id'] for s in segs]
        nloose = 40 if wav == 'all' else int(wav.split(':')[-1])
        if wav != 'all':
            ids = ids[:nloose]
        sp = (tabs.get('speakers') or [{}])[0].get('voice_quality', {})
        zf = zipfile.ZipFile(os.path.join(outdir, base + '_segments_wav.zip'), 'w', zipfile.ZIP_DEFLATED) if wav == 'all' else None
        for n, sid in enumerate(ids):
            s = vf.segment(sid)
            pcm = synth_frames(s['frames'], 44, f0, speaker=sp)
            nm = (getattr(vf, 'segnames', {}).get(sid) or ['seg'])[0]
            nm = re.sub(r'[^A-Za-z0-9_+\-]', lambda m: 'x%02x' % ord(m.group()), nm)
            fn = '%04d_%s.wav' % (sid, nm)
            if n < nloose:
                write_wav(os.path.join(wd, fn), pcm)
            if zf:
                bio = io.BytesIO()
                write_wav(bio, pcm)
                zf.writestr(fn, bio.getvalue())
            nw += 1
        if zf:
            zf.close()
    if not quiet:
        print('%s: build=%s variant=%s segments=%d frames=%d mismatches=%d wavs=%d -> %s' % (
            os.path.basename(path), vf.build, vf.codec.variant, len(segs), len(arrs['frame']), bad, nw, outdir))
    return vf, tabs, segs


def roundtrip(path, verbose=True):
    vf = VoiceFont(path)
    nseg = ok = 0
    nbytes = 0
    first_bad = None
    for sid in range(1, vf.nseg + 1):
        s = vf.segment(sid)
        if s is None:
            continue
        nseg += 1
        enc = encode_segment(vf.codec, s)
        orig = vf.original_words(sid, len(enc))
        if enc == orig and (s['words_alloc'] is None or s['words_alloc'] == len(enc)):
            ok += 1
            nbytes += 4 * len(enc)
        elif first_bad is None:
            first_bad = sid
    if verbose:
        print('%-14s build=%-5s variant=%-4s segs=%4d roundtrip_exact=%4d bytes=%7d %s' % (
            os.path.basename(path), vf.build, vf.codec.variant, nseg, ok, nbytes,
            '' if ok == nseg else 'FIRST_BAD=%s' % first_bad))
    return nseg, ok


def say(vf, phones, f0=100.0, ms=90):
    """Naive demo: concatenate the diphones of a phone string (bytes of the voice's phone alphabet),
    each diphone time-scaled to ms milliseconds. Not the voice's prosody - just a listening aid."""
    vf.tables()
    out = []
    ph = phones.encode('latin1')
    for a, b in zip(ph[:-1], ph[1:]):
        sid = vf.lookup_pair(a, b)
        if not sid or sid > vf.nseg or vf.entries[sid][0] == 0:
            continue
        s = vf.segment(sid)
        n = len(s['frames'])
        out.append(synth_frames(s['frames'], max(10, int(ms * TIC / max(1, n))), f0))
    return np.concatenate(out) if out else np.zeros(1, np.int16)


# =====================================================================================================
#  Self test
# =====================================================================================================
def selftest(root=DEFAULT_ROOT):
    dlls = sorted(glob.glob(os.path.join(root, 'lhtts*', '*v[mf]160.dll')))
    if not dlls:
        print('FAIL: no voice DLLs under', root)
        return 1
    allok = True
    print('== locate + decode + bit-exact re-encode of every segment, all language packs')
    for p in dlls:
        try:
            nseg, ok = roundtrip(p)
            if nseg == 0 or ok != nseg:
                allok = False
        except Exception as e:
            print('%-14s ERROR %r' % (os.path.basename(p), e))
            allok = False
    print('== table extraction')
    for p in dlls:
        try:
            vf = VoiceFont(p)
            t = vf.tables()
            sp = t.get('speakers', [])
            nm = len(getattr(vf, 'segnames', {}))
            npresent = sum(1 for e in vf.entries if e[0])
            print('  %-13s name=%-10s %-6s spk=%s pitchtab=%d vol=%s nph=%s named=%d/%d' % (
                os.path.basename(p), t['registration'].get('name'), t['registration'].get('Voice Type'),
                [(s['rate_offset'], s['pitch_offset']) for s in sp][:3], len(t.get('pitch_period_table', [])),
                (t.get('volume_table') or [None])[-1], t.get('phones', {}).get('nphones'), nm, npresent))
            if os.path.basename(p).lower().startswith('eng') and (not sp or nm < 0.95 * npresent):
                allok = False
        except Exception as e:
            print('  %-13s ERROR %r' % (os.path.basename(p), e))
            allok = False
    p = [x for x in dlls if os.path.basename(x).lower() == 'engvm160.dll']
    if p:
        vf = VoiceFont(p[0])
        sid = vf.lookup_pair(ord('m'), ord('a'))
        s = vf.segment(sid)
        pcm = synth_frames(s['frames'], 44, 100.0)
        r = float(np.sqrt(np.mean(pcm.astype(float) ** 2)))
        good = 100 < r < 20000 and sid == 545
        print('== synth smoke test: m-a diphone id=%d (harness ground truth 545) frames=%d samples=%d rms=%.0f %s' % (
            sid, len(s['frames']), len(pcm), r, 'PASS' if good else 'FAIL'))
        allok &= good
        q = quantise_segment(vf.codec, s['frames'])
        w = encode_segment(vf.codec, q)
        d = decode_segment(vf.codec, np.array(w + [0], np.uint32), 0, len(s['frames']))
        same = all(a['k'] == b['k'] and a['rms_idx'] == b['rms_idx'] and a['voicing'] == b['voicing']
                   for a, b in zip(d['frames'], s['frames']) if not a['sil'])
        print('== writer test (quantise->encode->decode reproduces parameters): %s (%d words vs original %d)' % (
            'PASS' if same else 'FAIL', len(w), s['words_used']))
        allok &= same
    print('SELFTEST', 'PASS' if allok else 'FAIL')
    return 0 if allok else 1


# =====================================================================================================
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd')
    a = sub.add_parser('info'); a.add_argument('dll')
    a = sub.add_parser('extract'); a.add_argument('dll'); a.add_argument('outdir')
    a.add_argument('--wav', default='first:40', help="'all', 'first:N' or '0'"); a.add_argument('--no-npz', action='store_true')
    a = sub.add_parser('segment'); a.add_argument('dll'); a.add_argument('segid', type=int)
    a.add_argument('--wav'); a.add_argument('--f0', type=float, default=0); a.add_argument('--frame', type=int, default=44)
    a = sub.add_parser('say'); a.add_argument('dll'); a.add_argument('phones'); a.add_argument('out')
    a.add_argument('--f0', type=float, default=0); a.add_argument('--ms', type=int, default=90)
    a = sub.add_parser('roundtrip'); a.add_argument('dll')
    a = sub.add_parser('selftest'); a.add_argument('root', nargs='?', default=DEFAULT_ROOT)
    args = ap.parse_args(argv)
    if args.cmd == 'info':
        vf = VoiceFont(args.dll)
        t = dict(vf.tables())
        t['codec'] = {k: v for k, v in vf.codec.to_json().items() if k != 'dq'}
        t['nsegments'] = vf.nseg
        t['chunks'] = {'0x%08x' % p: n for p, n in vf.chunks.items()}
        t.pop('pitch_period_table', None)
        if 'phones' in t:
            t['phones'] = {k: v for k, v in t['phones'].items() if k != 'phone_codes'}
        print(json.dumps(t, indent=1))
    elif args.cmd == 'extract':
        extract(args.dll, args.outdir, args.wav, not args.no_npz)
    elif args.cmd == 'segment':
        vf = VoiceFont(args.dll)
        vf.tables()
        s = vf.segment(args.segid)
        print('segment %d names=%s frames=%d bits=%d words=%d/%s hdr=%s key0=%s pkey=%s' % (
            args.segid, getattr(vf, 'segnames', {}).get(args.segid), len(s['frames']), s['nbits'], s['words_used'],
            s['words_alloc'], s['hdr'], s['key0'], s['pkey']))
        for j, fr in enumerate(s['frames']):
            print('  %3d sil=%d v=%d rms=%4d(%3d) p4=%3d k=%s' % (j, fr['sil'], fr['voicing'], fr['rms'], fr['rms_idx'],
                                                               fr['p4val'], ' '.join('%4d' % x for x in fr['k'])))
        if args.wav:
            write_wav(args.wav, synth_frames(s['frames'], args.frame, args.f0 or default_f0(vf)))
    elif args.cmd == 'say':
        vf = VoiceFont(args.dll)
        write_wav(args.out, say(vf, args.phones, args.f0 or default_f0(vf), args.ms))
    elif args.cmd == 'roundtrip':
        nseg, ok = roundtrip(args.dll)
        return 0 if nseg == ok else 1
    elif args.cmd == 'selftest':
        return selftest(args.root)
    else:
        ap.print_help()
    return 0


if __name__ == '__main__':
    sys.exit(main())
