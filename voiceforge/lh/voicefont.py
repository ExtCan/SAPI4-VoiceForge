r"""L&H TTS3000 (SDK V6, codec "C3 11") voice fonts: ``<Lang>vm160.dll`` / ``<Lang>vf160.dll``.

A voice DLL is a self-contained back end: prosody rules, unit selection over a diphone matrix, a
compressed LPC-12 *segment database* and a lattice synthesiser (``docs/formats/lh-truvoice.md``).
This module

* locates every data structure inside the DLL (segment index ``SEG``, bit-stream chunks, frame-count
  table ``FC``, codec tables, de-quantisers, RMS table, pitch-period table, speaker presets, voice
  quality floats, volume table, phone map / diphone matrix / polyphone tables, registration strings,
  the TtsEgGetCodeInfo licence block) -- spec sections 3, 4, 7;
* decodes every segment bit-exactly into :class:`Segment` / :class:`Frame` objects and re-encodes them
  to the identical 32-bit words (verified on all 26,711 segments of the 18 shipped DLLs);
* quantises edited frames back into the voice's codec ('q' = de-quantiser tables, 'raw8' = 8-bit k);
* writes a NEW DLL with :meth:`VoiceFont.save`: the whole segment database is re-packed into a new
  PE section ``.vfseg`` (chunks <= 64 KB, word aligned, segments in id order, ``floor(nbits/32)+1``
  words each), the SEG index ``{chunk_va, word_offset}`` (absolute VAs) and the u8 frame-count table
  are rewritten, the base relocations of the old chunk pointers are removed and one HIGHLOW
  relocation per present segment is emitted, and SizeOfImage / SizeOfInitializedData / the section
  table / the PE checksum are updated (:mod:`voiceforge.lh.pe`).  Exports, ordinals, code, the
  TtsEgGetCodeInfo block and the DllRegisterServer table are untouched.

Addresses quoted in comments are Engvm160.dll (image base 0x63500000, unoptimised "debug" build) unless
another DLL is named; Dunvm160.dll is the reference for the /O2 "opt" build of all other languages.
"""
from __future__ import annotations

import copy
import functools
import io
import json
import logging
import math
import os
import re
import struct
import zipfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field

import numpy as np

from ..errors import FormatError, ValidationError
from .pe import IMAGE_REL_BASED_HIGHLOW, IMAGE_SCN_CNT_INITIALIZED_DATA, IMAGE_SCN_MEM_READ, PEEditor, PEImage

log = logging.getLogger('voiceforge.lh.voicefont')

SR = 11025              #: native sample rate (vfGetCaps(2) returns 11 -> 11025 Hz)
TIC = 11                #: samples per "tic" (~1 ms); vfP2Tic durations are in tics
FRAME_SAMPLES = 44      #: unstretched frame length (4 ms)
CHUNK_WORDS = 16384     #: max words per bit-stream chunk (64 KB, like the shipped DLLs)
MAX_FRAMES = 255        #: FC[] is a u8
DB_SECTION = '.vfseg'   #: name of the section save() adds
#: entries of the pitch-period table PT (the decreasing run is 357 entries long in all 18 voices; the engine
#: reads PT[clamp(p + 50, 50, 356) + 8*(tuneB - 5)], spec 5.2).  A fixed length, so edited tables reload.
PITCH_TABLE_LEN = 357
#: Range of an EDITED speaker-preset pitch offset (pitch-table indices, 48 per octave; stock presets lie in
#: -95..+24).  The engine adds vfTuneSpkr pitch steps (+-32 indices) and the intonation contour on top, and
#: the voices fail outside a narrow window: measured on all 18 voices, an offset of -96 crashes Frf at pitch
#: step 1, -112 hangs 12 voices (endless loop), and from about +96 the periods shrink to a few samples
#: (level -10..-25 dB at step 9, an endless loop in Ged at +200).  -88..+64 rendered every voice at steps
#: 1/5/9, also with every phone accented.  A preset may keep its loaded value when that lies outside.
SPEAKER_PITCH_RANGE = (-88, 64)

#: language key in the registration block -> (3-letter code, language name)
LANGUAGES = {
    'ENG_GB': ('eng', 'British English'), 'DUT_N': ('dun', 'Dutch'), 'FRE_F': ('frf', 'French'),
    'GER_D': ('ged', 'German'), 'ITA_I': ('iti', 'Italian'), 'JPN_J': ('jpj', 'Japanese'),
    'KOR_K': ('kok', 'Korean'), 'RUS_R': ('rur', 'Russian'), 'SPA_E': ('spe', 'Spanish'),
    'POR_B': ('ptb', 'Brazilian Portuguese'),
}

#: the 9 floats of a debug-build voice-quality record (VQ, 0x24 bytes per speaker, sub_6350b31e)
VQ_FIELDS = ('return_decay', 'p4_scale', 'shimmer', 'oq_jitter', 'oq_long_period', 'oq_short_period',
             'unused_18', 'unused_1c', 'tilt')

_HDRBITS_SIG = bytes([2, 2, 2, 2, 1, 1, 1, 1, 1, 2])
_ENABLED_SIG = bytes([1, 0, 1, 0, 1, 0, 0, 1, 0, 0])
_RMSNA = b'\n! RMSNa overflow !\n'
_GROUP_FIELD = {2: 'rms_idx', 4: 'p4', 7: 'voicing'}     # scalar parameter groups -> Frame attribute


class LocateError(FormatError):
    """A voice-font structure could not be found in the DLL."""


def _d32(b: bytes) -> int:
    return struct.unpack('<I', b)[0]


# =====================================================================================================
#  Locator (spec section 3.3 / 7): data-only structures are found structurally, the rest from byte
#  signatures of the instructions that reference them.
# =====================================================================================================
class Locator:
    """Finds the voice-font structures in a :class:`PEImage`; ``evidence`` records how."""

    def __init__(self, pe: PEImage):
        self.pe = pe
        text = pe.section_by_name('.text') or pe.sections[0]
        self.code = pe.section_data(text)
        self.tbase = pe.image_base + text.rva
        self.evidence: dict[str, str] = {}

    def code_find(self, pat: bytes) -> list[tuple[int, re.Match]]:
        return [(self.tbase + m.start(), m) for m in re.finditer(pat, self.code, re.S)]

    def datasecs(self):
        """(section, VA, bytes) of .rdata/.data."""
        for s in self.pe.sections:
            if s.name in ('.data', '.rdata'):
                yield s, self.pe.image_base + s.rva, self.pe.section_data(s)

    def data_find(self, needle: bytes) -> list[int]:
        hits = []
        for _, a, d in self.datasecs():
            i = d.find(needle)
            while i >= 0:
                hits.append(a + i)
                i = d.find(needle, i + 1)
        return hits

    def build(self) -> str:
        """'debug' (English, vfOpen starts ``push ebp; mov ebp,esp``) or 'opt' (/O2, ``53 33 db``)."""
        va = self.pe.exports.get('vfOpen')
        if va is None:
            raise LocateError('no vfOpen export: not an L&H TTS3000 voice DLL')
        return 'debug' if self.pe.read(va, 3) == b'\x55\x8b\xec' else 'opt'

    def segtab(self) -> int:
        """VA of entry 0 of SEG ({u32 chunk_va, u32 word_offset}[N+1]); Engvm160 0x6350d51b
        ``mov edx,[ecx*8+T+4]; mov eax,[eax*8+T]; lea ecx,[eax+edx*4]``."""
        pats = [rb'\x8b\x14\xcd(....)\x8b\x04\xc5(....)\x8d\x0c\x90',     # debug
                rb'\x8b\x88(....)\x8b\x80(....)\x8d\x04\x88',             # opt
                rb'\x8b\x88(....)\x8b\x90(....)\x8d\x04\x8a']             # opt (Jpj)
        for p in pats:
            for va, m in self.code_find(p):
                t4, t0 = _d32(m.group(1)), _d32(m.group(2))
                if t4 == t0 + 4:
                    self.evidence['segtab'] = 'code signature @%08x' % va
                    return t0
        best = None                    # structural fallback: longest run of {ptr-in-image | 0, small offset}
        for _, a, d in self.datasecs():
            for al in (0, 4):
                run, start = 0, None
                for i in range(al, len(d) - 7, 8):
                    p, o = struct.unpack_from('<II', d, i)
                    if (p == 0 and o == 0) or (self.pe.in_image(p) and o < 0x100000 and p % 4 == 0):
                        if run == 0:
                            start = a + i
                        run += 1
                    else:
                        if run > 100 and (best is None or run > best[1]):
                            best = (start, run)
                        run = 0
        if not best:
            raise LocateError('segment index not found')
        self.evidence['segtab'] = 'structural run @%08x (resolved by decoding)' % best[0]
        return best[0] - 8

    def codec_tables(self) -> dict:
        """HDRBITS[12], FULLBITS[12], ENABLED[12] (Engvm160 0x63585de4/df0/dfc, stride 12; opt build
        stride 16, Dunvm160 0x63210570/80/90)."""
        hits = self.data_find(_HDRBITS_SIG)
        if not hits:
            raise LocateError('HDRBITS table not found')
        h = hits[0]
        en = next((h + off for off in range(10, 80) if self.pe.read(h + off, 10) == _ENABLED_SIG), None)
        if en is None:
            raise LocateError('ENABLED table not found')
        stride = (en - h) // 2
        return dict(hdrbits_va=h, fullbits_va=h + stride, enabled_va=en,
                    hdrbits=list(self.pe.read(h, 12)), fullbits=list(self.pe.read(h + stride, 12)),
                    enabled=list(self.pe.read(en, 12)))

    def is_raw8(self, fullbits_va: int) -> bool:
        """'raw8' opt builds read the coefficient keys with ``movzx ax, byte [FULLBITS+0]`` (Gedvm160
        0x640b854a, Kokvm160 0x64d699f8, Spevm160 0x10007b98, Jpjvm160 0x64a6b578).  The debug build
        has the instruction only in a dead branch, so it is always 'q'."""
        return bool(self.code_find(re.escape(b'\x66\x0f\xb6\x05' + struct.pack('<I', fullbits_va))))

    def dequant(self) -> tuple[int, list[int], list[int]]:
        """Pointer array DQ_PTR[12] of the 'q' de-quantisers (Engvm160 0x63589db0): consecutive table
        sizes are powers of two (2^CB[k] signed bytes).  Returns (va, pointers, CB[0..10])."""
        cands = []
        for _, a, d in self.datasecs():
            for i in range(0, len(d) - 48, 4):
                p = struct.unpack_from('<12I', d, i)
                if self.pe.in_image(p[0]) and all((p[k + 1] - p[k]) in (4, 8, 16, 32, 64, 128, 256) for k in range(11)):
                    cands.append((a + i, list(p)))
        if not cands:
            raise LocateError('de-quantiser pointer array not found')
        va, p = cands[0]
        self.evidence['dequant'] = 'power-of-two pointer run @%08x' % va
        return va, p, [int(math.log2(p[k + 1] - p[k])) for k in range(11)]

    def coef_bits(self, ctab: dict, cb11: list[int]) -> tuple[int | None, list[int]]:
        """CB[12]: the 11-byte prefix found in data next to HDRBITS gives CB[11] too."""
        hits = self.data_find(bytes(cb11))
        if hits:
            h = min(hits, key=lambda x: abs(x - ctab['hdrbits_va']))
            return h, list(self.pe.read(h, 12))
        return None, cb11 + [cb11[-1]]

    def _rmsna_push(self) -> int | None:
        s = self.data_find(_RMSNA)
        if not s:
            return None
        i = self.code.find(b'\x68' + struct.pack('<I', s[0]))
        return i if i >= 0 else None

    def rms_table_from_code(self) -> int | None:
        """``mov r16,[idx*2+RMS]`` (or movzx) right after the 'RMSNa overflow' fprintf
        (Engvm160 0x6350db2b, Gedvm160 0x640b877c).  The Frf voices do NOT store RMS right after DQ_PTR,
        so this is the primary locator."""
        i = self._rmsna_push()
        if i is None:
            return None
        sib = rb'[\x45\x4d\x55\x5d\x6d\x75\x7d]'               # scale 2, any index, no base
        modrm = rb'[\x04\x0c\x14\x1c\x2c\x34\x3c]'
        m = re.search(rb'(?:\x66\x8b|\x0f\xb7)' + modrm + sib + rb'(....)', self.code[i:i + 80], re.S)
        if not m:
            return None
        self.evidence['rms'] = 'mov r16,[idx*2+T] after RMSNa @%08x' % (self.tbase + i)
        return _d32(m.group(1))

    def rms_limit(self) -> int | None:
        """Number of valid RMS indices: ``cmp idx, LIMIT; jb ok`` guarding the RMSNa message
        (Engvm160 0x6350db03 cmp eax,0x10b; Dunvm160 0x632086e1 cmp w[..],0x103).  An index >= LIMIT
        only prints the message; the table is still read."""
        i = self._rmsna_push()
        if i is None or i <= 0:
            return None
        win = self.code[max(0, i - 40):i]
        lim = None
        for m in re.finditer(rb'\x3d(..)\x00\x00', win, re.S):
            lim = struct.unpack('<H', m.group(1))[0]
        for m in re.finditer(rb'\x66\x81\x3d....(..)', win, re.S):
            lim = struct.unpack('<H', m.group(1))[0]
        if lim:
            self.evidence['rms_limit'] = 'cmp before RMSNa push @%08x' % (self.tbase + i)
        return lim

    def framecount_candidates(self, entries: list[tuple[int, int]]) -> list[int]:
        """FC[id] (u8, frames of segment id, 0 <=> absent): VAs such that FC[id] = byte at va + id.

        First the single code reference ``movzx r16, byte [r32 + FC]`` (Engvm160 0x63501989
        ``66 0f b6 91 87005163``, Dunvf160 0x631015f7, Jpjvm160 0x64a616ae), then a structural search for
        the zero pattern of SEG (ambiguous for voices without absent segments, e.g. Jpj)."""
        n = len(entries) - 1
        mask = np.array([1 if entries[i][0] else 0 for i in range(1, n + 1)], np.uint8)
        out = []
        modrm_disp32 = rb'[\x80-\x83\x85-\x8b\x8d-\x93\x95-\x9b\x9d-\xa3\xa5-\xab\xad-\xb3\xb5-\xbb\xbd-\xbf]'
        for va, m in self.code_find(rb'\x66\x0f\xb6' + modrm_disp32 + rb'(....)'):
            t = _d32(m.group(1))
            b = self.pe.read(t + 1, n)
            if len(b) == n and np.array_equal((np.frombuffer(b, np.uint8) != 0).astype(np.uint8), mask):
                self.evidence['framecount'] = 'movzx r16,[r32+FC] @%08x' % va
                out.append(t)
        if out:
            return out
        for _, a, d in self.datasecs():
            nz = (np.frombuffer(d, np.uint8) != 0).astype(np.uint8)
            if len(nz) <= n:
                continue
            cand = np.arange(len(nz) - n)
            for k in range(0, n, max(1, n // 97)):
                cand = cand[nz[cand + k] == mask[k]]
                if len(cand) == 0:
                    break
            for c in cand[:200]:
                if np.array_equal(nz[c:c + n], mask):
                    out.append(a + int(c) - 1)
        return out

    def speaker_table(self) -> int | None:
        """SPK[10] = {i16 rate_offset, i16 pitch_offset} for vfSetSpkr(1..9) (Engvm160 0x6357f504; refs
        0x63508caf ``movsx edx,w[eax*4+T]`` and 0x63508eed ``mov dx,w[eax*4+T+2]``)."""
        a: dict[int, list[int]] = {}
        for va, m in self.code_find(rb'\x0f\xbf[\x04\x0c\x14\x1c\x34\x3c][\x85\x8d\x95\x9d\xb5\xbd](....)'):
            a.setdefault(_d32(m.group(1)), []).append(va)
        b: dict[int, list[int]] = {}
        for va, m in self.code_find(rb'\x66\x8b[\x04\x0c\x14\x1c\x34\x3c][\x85\x8d\x95\x9d\xb5\xbd](....)'):
            b.setdefault(_d32(m.group(1)), []).append(va)
        for d in sorted(a):
            if d + 2 in b and self.pe.in_image(d):
                self.evidence['speaker_table'] = 'movsx [r*4+%08x] @%08x' % (d, a[d][0])
                return d
        return None

    def voice_quality_table(self) -> int | None:
        """VQ[9] x 0x24 bytes (9 floats) per speaker, debug build only (Engvm160 0x63589a38, loaded by
        sub_6350b31e: ``imul eax,eax,0x24; mov ecx,[eax+T]``)."""
        cands: dict[int, list[int]] = {}
        for va, m in self.code_find(rb'\x6b[\xc0\xc9\xd2]\x24\x8b[\x80-\xbf](....)'):
            cands.setdefault(_d32(m.group(1)), []).append(va)
        if len(cands) >= 5:
            t = min(cands)
            self.evidence['voice_quality'] = 'imul *0x24 refs @%08x' % cands[t][0]
            return t
        return None

    def pitch_table(self) -> int | None:
        """PT[i] ~= 453 * 2^(-i/48) samples (u16, 358 entries; Engvm160 0x63587014, ref 0x63501fdd
        ``add eax,[ecx+0xaef4]; mov dx,w[eax*2+T]``); opt builds: structural geometric run."""
        for va, m in self.code_find(rb'\x03\x81\xf4\xae\x00\x00\x66\x8b\x14\x45(....)'):
            self.evidence['pitch_table'] = 'code @%08x' % va
            return _d32(m.group(1))
        for _, a, d in self.datasecs():
            for al in (0, 2):
                arr = np.frombuffer(d[al:len(d) - ((len(d) - al) % 2)], '<u2').astype(np.int32)
                for i in np.nonzero((arr > 200) & (arr < 700))[0]:
                    if i + 200 >= len(arr):
                        continue
                    seg = arr[i:i + 49]
                    if np.all(np.diff(seg) < 0) and abs(seg[48] * 2 - seg[0]) <= 3:
                        if i > 0 and seg[0] < arr[i - 1] < 1000:
                            continue
                        self.evidence['pitch_table'] = 'structural (geometric run)'
                        return a + al + 2 * int(i)
        return None

    def volume_table(self) -> int | None:
        """VOL[10] (i16, vfSetVol 0..9 -> lattice input gain; Engvm160 0x635109d0, sub_6350256e)."""
        for va, m in self.code_find(rb'\x0f\xbf[\x04\x0c\x14]\x45(....)'):
            t = _d32(m.group(1))
            b = self.pe.read(t, 20)
            if len(b) == 20:
                v = struct.unpack('<10h', b)
                if v[0] == 0 and all(v[i] < v[i + 1] for i in range(9)) and v[9] < 2000:
                    self.evidence['volume_table'] = 'movsx r,[r*2+T] @%08x' % va
                    return t
        return None

    def intonation_labels(self) -> int | None:
        """Debug build: 16-byte records {u16 label, 7 x i16} (Engvm160 0x63589c20, sub_6350d014)."""
        m = [x for x in self.code_find(rb'\x83\xb8(....)\x01') if self.pe.in_image(_d32(x[1].group(1)))]
        return _d32(m[0][1].group(1)) - 8 if m else None

    def phone_tables(self, build: str) -> dict | None:
        """Phone map PMAP[256] and diphone matrix MAT (u16, NPH+1 entries per row).
        debug: Engvm160 0x63509c8a ``mov dl,[ecx+PMAP]; imul edx,edx,0x66; mov dx,[edx+ecx*2+MAT]``
        opt:   Dunvm160 0x63206609 ``imul eax,eax,0x2f; add eax,ecx; mov ax,[eax*2+MAT]; and ah,0x9f``"""
        r: dict = {}
        if build == 'debug':
            h = [x for x in self.code_find(rb'\x8a\x91(....)\x6b\xd2(.)') if self.pe.in_image(_d32(x[1].group(1)))]
            h2 = [x for x in self.code_find(rb'\x66\x8b\x94\x4a(....)') if self.pe.in_image(_d32(x[1].group(1)))]
            if h and h2:
                r.update(pmap=_d32(h[0][1].group(1)), row_bytes=h[0][1].group(2)[0], matrix=_d32(h2[0][1].group(1)))
        if 'matrix' not in r:
            h = self.code_find(rb'\x6b\xc0(.)\x03\xc1\x66\x8b\x04\x45(....)\x80\xe4\x9f')
            if h:
                r.update(row_bytes=h[0][1].group(1)[0] * 2, matrix=_d32(h[0][1].group(2)))
            else:
                # Frf/Jpj/Kok compute row*stride with lea/shl chains (Frfvm160 0x63d073b3, Kokvm160 0x64d677e0,
                # Jpjvm160 0x64a690e6): only ``mov ax,[r*2+MAT]; and ah,0x9f`` is common.  The stride follows
                # from the phone map, which in every build is the 256 bytes right before MAT.
                h = self.code_find(rb'\x66\x8b\x04[\x45\x4d\x55\x5d\x6d\x75\x7d](....)\x80\xe4\x9f')
                if not h:
                    return None
                mat = _d32(h[0][1].group(1))
                t = self.pe.read(mat - 0x100, 256)
                nph = max(t) if len(t) == 256 else 0
                if not (t[0] == 0 and nph > 1 and len(set(t) - {0}) == nph):
                    return None
                r.update(row_bytes=2 * (nph + 1), matrix=mat, pmap=mat - 0x100)
                self.evidence['phone_tables'] = 'mov ax,[r*2+MAT]; and ah,0x9f @%08x, PMAP = MAT - 0x100' % h[0][0]
        if 'pmap' not in r:
            t = self.pe.read(r['matrix'] - 0x100, 256)             # PMAP precedes MAT in every build
            if len(t) == 256 and t[0] == 0 and max(t) == r['row_bytes'] // 2 - 1:
                r['pmap'] = r['matrix'] - 0x100
        # boundary diphones ('-' between words): ids 1..LIMIT get +OFFSET (Engvm160 0x63509d55)
        m = self.code_find(rb'\x81\xf9(....)\x7f.\x0f\xbf\x55\xe0\x85\xd2\x7e.\x66\x8b\x45\xe0\x66\x05(..)')
        if m:
            r['boundary_limit'] = _d32(m[0][1].group(1))
            r['boundary_offset'] = struct.unpack('<H', m[0][1].group(2))[0]
        else:
            m = self.code_find(rb'\x66\x3d(..)\x7f.\x66\x85\xc0\x7e.\x05(....)')
            if m:
                r['boundary_limit'] = struct.unpack('<H', m[0][1].group(1))[0]
                r['boundary_offset'] = _d32(m[0][1].group(2))
        # polyphone tables (debug build, sub_63509c56 / sub_63509fc4)
        m1 = self.code_find(rb'\x66\x8b\x0c\x45(....)\x66\x89\x4d\xfc\x0f\xbf\x55\xe0\x0f\xbf\x04\x55(....)')
        m2 = self.code_find(rb'\x66\x8b\x14\x45(....)\x52\x0f\xbf\x45\xfc\x0f\xbf\x4d\xec\x03\xc1\x66\x8b\x14\x45(....)')
        m3 = self.code_find(rb'\x8b\x0c\xcd(....)\x33\xc0\x8a\x44\x11\xff')
        if m1 and m2 and m3:
            r.update(poly_index=_d32(m1[0][1].group(1)), poly_hi=_d32(m2[0][1].group(1)),
                     poly_lo=_d32(m2[0][1].group(2)), poly_strtab=_d32(m3[0][1].group(1)))
        return r

    def registration(self) -> dict:
        """DllRegisterServer block (Engvm160 0x63590258: {HKEY, path[0x200], count, {name[0x200],
        value[0x200]}[]}): language key, voice CLSID, speaker name, MiscInfo values."""
        out: dict = {}
        d = self.pe.data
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

    def code_info(self) -> bytes | None:
        """The 32 bytes TtsEgGetCodeInfo (ordinal 99) copies out: the licence block the language core
        checks (Engvm160 0x63590688)."""
        va = self.pe.exports.get('TtsEgGetCodeInfo')
        if not va:
            return None
        b = self.pe.read(va, 64)
        for pat in (rb'\x68(....)', rb'\xbe(....)'):
            m = re.search(pat, b, re.S)
            if m and self.pe.in_image(_d32(m.group(1))):
                return self.pe.read(_d32(m.group(1)), 32)
        return None


def version_strings(data: bytes) -> dict[str, str]:
    """VS_VERSIONINFO string values found by key (UTF-16LE)."""
    out = {}
    for key in ('CompanyName', 'FileDescription', 'FileVersion', 'InternalName', 'LegalCopyright',
                'OriginalFilename', 'ProductName', 'ProductVersion'):
        k = (key + '\0').encode('utf-16le')
        i = data.find(k)
        if i < 0:
            continue
        j = i + len(k)
        while j + 1 < len(data) and data[j] == 0 and data[j + 1] == 0:
            j += 2
        e = j
        while e + 1 < len(data) and not (data[e] == 0 and data[e + 1] == 0):
            e += 2
        out[key] = data[j:e].decode('utf-16le', 'replace')
    return out


# =====================================================================================================
#  Bit stream: MSB-first inside little-endian u32 words (Engvm160 sub_6350d5ec, Dunvm160 0x6320840e)
# =====================================================================================================
class BitReader:
    """Exact model of the DLL's bit reader: ``get(n)`` (n <= 16) returns the next n bits, unsigned."""
    __slots__ = ('w', 'p', 'cur', 'left', 'nbits')

    def __init__(self, words, pos: int = 0):
        self.w = words
        self.p = pos
        self.cur = int(words[pos]) if pos < len(words) else 0
        self.left = 32
        self.nbits = 0

    def get(self, n: int) -> int:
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
    """Inverse of :class:`BitReader`."""
    __slots__ = ('acc', 'nbits')

    def __init__(self) -> None:
        self.acc = 0
        self.nbits = 0

    def put(self, v: int, n: int) -> None:
        if n:
            if v < 0 or v >> n:
                raise ValidationError('value %d does not fit in %d bits' % (v, n))
            self.acc = (self.acc << n) | v
            self.nbits += n

    def words(self) -> list[int]:
        """``floor(nbits/32) + 1`` words, zero padded: like the original encoder, an all-zero word follows
        when nbits is a multiple of 32 (true for every shipped segment)."""
        nw = self.nbits // 32 + 1
        v = self.acc << (32 * nw - self.nbits)
        return [(v >> (32 * (nw - 1 - i))) & 0xffffffff for i in range(nw)]


# =====================================================================================================
#  Codec + segment object model (spec section 3.4)
# =====================================================================================================
@dataclass
class Codec:
    """Bit allocation of one voice font.  Parameter groups (index i, coded when ENABLED[i]):
    0 = 12 reflection coefficients (delta coded against a per-segment key), 2 = RMS index,
    4 = 'p4' breathiness, 7 = voicing.  Variant 'q': key base = get(CB[k]), idx = code + base,
    k = DQ[k][idx] (Engvm160 sub_6350d6b6).  Variant 'raw8': key base = get(FULLBITS[0] = 8),
    k = int8(code + base - 0x80), no per-frame update bit (Gedvm160 0x640b8537)."""
    hdrbits: list[int]
    fullbits: list[int]
    enabled: list[int]
    cb: list[int]
    dq: list[list[int]] | None          # 12 de-quantisers (signed Q7) for 'q', None for 'raw8'
    rms: list[int]                      # RMS table, valid indices 0..rms_limit-1
    rms_limit: int
    _lut: list[list[int]] | None = field(default=None, repr=False, compare=False)

    @property
    def variant(self) -> str:
        return 'q' if self.dq else 'raw8'

    @property
    def updflag(self) -> bool:
        """Per-frame 'coefficients updated' bit (exists only in 'q' builds)."""
        return self.dq is not None

    @functools.cached_property
    def rms_usable(self) -> int:
        """Indices 0..rms_usable-1 form the RMS table proper (non-decreasing, ~3 % steps).  In most DLLs the
        last index below ``rms_limit`` already reads neighbouring data (0, or a stray value such as 2570 in
        Kokvf160); no shipped segment uses an index >= rms_usable (checked on all 18 voices)."""
        n = 1
        while n < self.rms_limit and n < len(self.rms):
            a, b = self.rms[n - 1], self.rms[n]
            if b < a or (a >= 20 and b > 1.2 * a):
                break
            n += 1
        return n

    def keybits(self, k: int) -> int:
        return self.cb[k] if self.dq else self.fullbits[0]

    def kvalue(self, k: int, base: int, code: int) -> tuple[int, int]:
        """(index, k value in Q7) for coefficient k from its key base and frame code."""
        if self.dq:
            v = (code + ((base + 0x80) & 0xff) - 0x80) & 0xff
            if self.cb[k] < 8 and v < len(self.dq[k]):
                return v, self.dq[k][v]
            return v, v - 256 if v > 127 else v
        v = (code + base - 0x80) & 0xff
        return v, v - 256 if v > 127 else v

    def k_index(self, k: int, value: int) -> int:
        """Codec index of the representable coefficient nearest to ``value`` (Q7, clamped to +-127;
        'q' never picks a de-quantiser entry of -128 = k -1.0, which would make the lattice unstable)."""
        value = max(-127, min(127, int(value)))
        if self.dq:
            if self._lut is None:
                self._lut = [self._nearest_table(t) for t in self.dq]
            return self._lut[k][value + 127]
        return value + 128

    @staticmethod
    def _nearest_table(t: list[int]) -> list[int]:
        ok = [i for i in range(len(t)) if abs(t[i]) < 128]
        return [min(ok, key=lambda i: (abs(t[i] - v), abs(t[i]), i)) for v in range(-127, 128)]

    def to_json(self) -> dict:
        return dict(variant=self.variant, hdrbits=self.hdrbits, fullbits=self.fullbits, enabled=self.enabled,
                    cb=self.cb, dq=self.dq, rms=self.rms, rms_limit=self.rms_limit, rms_usable=self.rms_usable)


@dataclass
class Frame:
    """One decoded 4 ms frame, exactly what the voice's synthesiser receives (spec 3.4).

    ``k`` are the 12 reflection coefficients in Q7 (k_i * 128).  For a silence frame (``sil=1``) the
    coefficients are carried over from the previous frame, ``rms_idx`` and ``voicing`` are 0 and ``p4``
    is the carried decoder value; the encoder ignores those fields."""
    sil: int = 0
    k: list[int] = field(default_factory=lambda: [0] * 12)
    rms_idx: int = 0
    p4: int = 0
    voicing: int = 0

    def key(self) -> tuple:
        return (self.sil, tuple(self.k), self.rms_idx, self.p4, self.voicing)

    def to_dict(self) -> dict:
        return dict(sil=self.sil, k=list(self.k), rms_idx=self.rms_idx, p4=self.p4, voicing=self.voicing)

    @classmethod
    def from_dict(cls, d: dict) -> 'Frame':
        return cls(int(d.get('sil', 0)), [int(x) for x in d['k']], int(d.get('rms_idx', 0)),
                   int(d.get('p4', d.get('p4val', 0))), int(d.get('voicing', 0)))


@dataclass
class CodedSegment:
    """Bit-level representation of a segment (enough to re-encode it to identical words).

    ``hdr``: coding mode per group (10); ``key_base`` / ``key_dbits``: coefficient key (group 0, mode 0);
    ``groups``: {2|4|7: {'mode': 0, 'base', 'dbits'} | {'mode': 1, 'nb', 'mag', 'sign', 'dbits'}};
    ``codes``: per frame {'sil', 'upd', 'kc': [12] | None, 2: code, 4: code, 7: code}."""
    hdr: list[int]
    key_base: list[int] | None
    key_dbits: list[int] | None
    groups: dict[int, dict]
    codes: list[dict]
    nbits: int = 0

    @property
    def nwords(self) -> int:
        return self.nbits // 32 + 1


@dataclass
class Segment:
    """A speech segment (diphone / polyphone unit) of the database."""
    id: int
    frames: list[Frame]
    coded: CodedSegment
    names: list[str] = field(default_factory=list)

    @property
    def nframes(self) -> int:
        return len(self.frames)


def decode_segment(codec: Codec, words, pos: int, nframes: int) -> tuple[list[Frame], CodedSegment]:
    """Decode one segment (Engvm160 sub_6350d56c header + sub_6350da6b per frame)."""
    br = BitReader(words, pos)
    get = br.get
    hdr = [0] * 10
    key_base = key_dbits = None
    groups: dict[int, dict] = {}
    for i in range(10):
        if not codec.enabled[i]:
            continue
        hdr[i] = get(codec.hdrbits[i])
        if i == 0:
            if hdr[0] == 0:
                key_base = [get(codec.keybits(k)) for k in range(12)]
                key_dbits = [get(4) for _ in range(12)]
        elif i != 9:
            if hdr[i] == 0:
                b = get(codec.fullbits[i])
                groups[i] = dict(mode=0, base=b, dbits=get(4))
            elif hdr[i] == 1:
                nb = get(4)
                mag = get(nb)
                sign = get(1)
                groups[i] = dict(mode=1, nb=nb, mag=mag, sign=sign, dbits=get(4))
            else:
                raise FormatError('segment header mode %d for group %d is not used by any voice' % (hdr[i], i))
    frames: list[Frame] = []
    codes: list[dict] = []
    cur_k = [0] * 12
    last: dict[int, int | None] = {i: None for i in groups}
    out = {2: 0, 4: 0, 7: 0}
    for _ in range(nframes):
        sil = get(1)
        c: dict = dict(sil=sil, upd=0, kc=None)
        if codec.enabled[0] and not sil:
            upd = get(1) if codec.updflag else 1
            c['upd'] = upd
            if upd and hdr[0] == 0:
                kc = [get(key_dbits[k]) for k in range(12)]
                c['kc'] = kc
                cur_k = [codec.kvalue(k, key_base[k], kc[k])[1] for k in range(12)]
        for i, g in groups.items():
            if sil:
                last[i] = None
                continue
            if g['mode'] == 0:
                v = get(g['dbits'])
                out[i] = (g['base'] + v) & 0xffff
            else:
                off = -g['mag'] if g['sign'] else g['mag']
                if last[i] is not None:
                    v = get(g['dbits'])
                    out[i] = (last[i] + v + off) & 0xffff
                else:
                    v = get(codec.fullbits[i])
                    out[i] = v
                last[i] = out[i]
            c[i] = v
        codes.append(c)
        if sil:
            frames.append(Frame(1, list(cur_k), 0, out[4], 0))
        else:
            frames.append(Frame(0, list(cur_k), out[2], out[4], out[7]))
    return frames, CodedSegment(hdr, key_base, key_dbits, groups, codes, br.nbits)


def encode_segment(codec: Codec, coded: CodedSegment) -> list[int]:
    """Inverse of :func:`decode_segment`: the segment's u32 words (``floor(nbits/32)+1``)."""
    bw = BitWriter()
    put = bw.put
    hdr = coded.hdr
    for i in range(10):
        if not codec.enabled[i]:
            continue
        put(hdr[i], codec.hdrbits[i])
        if i == 0:
            if hdr[0] == 0:
                for k in range(12):
                    put(coded.key_base[k], codec.keybits(k))
                for k in range(12):
                    put(coded.key_dbits[k], 4)
        elif i != 9:
            g = coded.groups[i]
            if g['mode'] == 0:
                put(g['base'], codec.fullbits[i])
                put(g['dbits'], 4)
            else:
                put(g['nb'], 4)
                put(g['mag'], g['nb'])
                put(g['sign'], 1)
                put(g['dbits'], 4)
    have_last = {i: False for i in coded.groups}
    for c in coded.codes:
        put(c['sil'], 1)
        if codec.enabled[0] and not c['sil']:
            if codec.updflag:
                put(c['upd'], 1)
            if (c['upd'] or not codec.updflag) and hdr[0] == 0:
                for k in range(12):
                    put(c['kc'][k], coded.key_dbits[k])
        for i, g in coded.groups.items():
            if c['sil']:
                have_last[i] = False
                continue
            if g['mode'] == 0:
                put(c[i], g['dbits'])
            else:
                put(c[i], g['dbits'] if have_last[i] else codec.fullbits[i])
                have_last[i] = True
    coded.nbits = bw.nbits
    return bw.words()


def _bitlen(x: int) -> int:
    return int(x).bit_length()


def _plan_group(codec: Codec, i: int, frames: list[Frame]) -> dict:
    """Cheapest header for scalar group i (mode 0 = base + delta, mode 1 = delta to the previous
    non-silent frame with a constant signed offset; absolute FULLBITS value after silence)."""
    attr = _GROUP_FIELD[i]
    vals = [getattr(f, attr) for f in frames if not f.sil]
    if not vals:
        return dict(mode=0, base=0, dbits=0)
    b = min(vals)
    m0 = dict(mode=0, base=b, dbits=_bitlen(max(vals) - b))
    cost0 = codec.fullbits[i] + 4 + len(vals) * m0['dbits']
    deltas, nabs = [], 0
    prev = None
    for f in frames:
        if f.sil:
            prev = None
            continue
        v = getattr(f, attr)
        if prev is None:
            nabs += 1
        else:
            deltas.append(v - prev)
        prev = v
    off = min(deltas) if deltas else 0
    dbits = _bitlen(max(deltas) - off) if deltas else 0
    nb = _bitlen(abs(off))
    if nb > 15 or dbits > 15:
        return m0
    cost1 = 4 + nb + 1 + 4 + nabs * codec.fullbits[i] + len(deltas) * dbits
    if cost1 < cost0:
        return dict(mode=1, nb=nb, mag=abs(off), sign=1 if off < 0 else 0, dbits=dbits)
    return m0


def validate_frames(codec: Codec, frames: list[Frame]) -> list[str]:
    """Constraint violations of a frame list against the codec (empty list = OK)."""
    problems = []
    if not 1 <= len(frames) <= MAX_FRAMES:
        problems.append('a segment needs 1..%d frames (got %d)' % (MAX_FRAMES, len(frames)))
    for j, f in enumerate(frames):
        if f.sil:
            continue
        if len(f.k) != 12:
            problems.append('frame %d: need 12 reflection coefficients' % j)
        elif any(not -128 <= int(x) <= 127 for x in f.k):
            problems.append('frame %d: k outside the Q7 int8 range' % j)
        if not 0 <= f.rms_idx < min(codec.rms_usable, 1 << codec.fullbits[2]):
            problems.append('frame %d: rms_idx %d outside the RMS table 0..%d' % (j, f.rms_idx, codec.rms_usable - 1))
        if codec.enabled[4] and not 0 <= f.p4 < (1 << codec.fullbits[4]):
            problems.append('frame %d: p4 %d does not fit %d bits' % (j, f.p4, codec.fullbits[4]))
        if codec.enabled[7] and not 0 <= f.voicing < (1 << codec.fullbits[7]):
            problems.append('frame %d: voicing %d does not fit %d bits' % (j, f.voicing, codec.fullbits[7]))
    return problems


def quantise_segment(codec: Codec, frames: list[Frame]) -> CodedSegment:
    """WRITER: code a frame list in this codec.  'q': each k is mapped to the nearest de-quantiser
    entry; key base = min(idx), dbits = bitlen(max - min) per coefficient; the update bit is cleared
    when the coefficients repeat.  Scalar groups use the cheaper of header modes 0/1.
    ``decode_segment(encode_segment(quantise_segment(f)))`` reproduces the quantised frames."""
    problems = validate_frames(codec, frames)
    if problems:
        raise ValidationError('invalid segment frames: ' + '; '.join(problems[:5]), problems)
    idx_frames = [None if f.sil else [codec.k_index(k, f.k[k]) for k in range(12)] for f in frames]
    real = [x for x in idx_frames if x is not None]
    base = [min(x[k] for x in real) if real else 0 for k in range(12)]
    dbits = [_bitlen(max(x[k] for x in real) - base[k]) if real else 0 for k in range(12)]
    groups = {i: _plan_group(codec, i, frames) for i in (2, 4, 7) if codec.enabled[i]}
    codes = []
    prev = None
    last: dict[int, int | None] = {i: None for i in groups}
    for f, idx in zip(frames, idx_frames):
        c: dict = dict(sil=1 if f.sil else 0, upd=0, kc=None)
        if f.sil:
            for i in groups:
                last[i] = None
            codes.append(c)
            continue
        upd = 1 if (idx != prev or not codec.updflag) else 0
        c['upd'] = upd
        if upd:
            c['kc'] = [idx[k] - base[k] for k in range(12)]
            prev = idx
        for i, g in groups.items():
            v = getattr(f, _GROUP_FIELD[i])
            if g['mode'] == 0:
                c[i] = v - g['base']
            elif last[i] is None:
                c[i] = v
            else:
                c[i] = v - last[i] - (-g['mag'] if g['sign'] else g['mag'])
            last[i] = v
        codes.append(c)
    hdr = [0] * 10
    for i, g in groups.items():
        hdr[i] = g['mode']
    return CodedSegment(hdr, base, dbits, groups, codes)


# =====================================================================================================
#  Voice font
# =====================================================================================================
class SegmentMap(Mapping):
    """Read-only lazy mapping id -> :class:`Segment` over the present segments (decoded on access)."""

    def __init__(self, vf: 'VoiceFont'):
        self._vf = vf

    def __getitem__(self, sid: int) -> Segment:
        s = self._vf.get_segment(sid)
        if s is None:
            raise KeyError(sid)
        return s

    def __iter__(self) -> Iterator[int]:
        return iter(self._vf.present_ids())

    def __len__(self) -> int:
        return len(self._vf.present_ids())


class VoiceFont:
    """An L&H TTS3000 voice DLL as an editable object.

    Attributes (see spec sections 3, 4, 7): ``lang`` (3-letter code), ``language``, ``lang_key``,
    ``gender`` ('male'/'female'), ``name`` (speaker), ``clsid``, ``build`` ('debug'/'opt'), ``codec``
    ('q'|'raw8'), ``codec_tables`` (:class:`Codec`), ``segments`` (lazy id -> :class:`Segment`),
    ``segment_names`` (id -> list of 'L-R' names), ``speakers`` (9 x {'rate', 'pitch'}; editable),
    ``voice_quality`` (9 x {VQ_FIELDS}; debug build only, else None; editable), ``pitch_table``
    (u16 periods; editable), ``volume_table`` (10 x i16; editable), ``code_info`` (32 bytes),
    ``registration``, ``intonation_labels``, ``phones``, ``addresses``."""

    def __init__(self, data: bytes, path: str | None = None):
        self.path = path
        self.pe = PEImage(data, path)
        self.loc = Locator(self.pe)
        self.build = self.loc.build()
        self._cache: dict[int, Segment] = {}
        self._fingerprint: dict[int, tuple] = {}
        self._edited: set[int] = set()
        self._load_codec()
        self._load_segments(self.loc.segtab())
        self._load_tables()

    @classmethod
    def load(cls, dll_path) -> 'VoiceFont':
        with open(dll_path, 'rb') as f:
            return cls(f.read(), os.fspath(dll_path))

    # -- loading ----------------------------------------------------------------------------------------
    def _load_codec(self) -> None:
        pe, L = self.pe, self.loc
        ct = L.codec_tables()
        self.addresses: dict[str, int] = dict(hdrbits=ct['hdrbits_va'], fullbits=ct['fullbits_va'], enabled=ct['enabled_va'])
        dq = None
        cb = [ct['fullbits'][0]] * 12
        dq_va = None
        if self.build == 'opt' and L.is_raw8(ct['fullbits_va']):
            L.evidence['variant'] = 'raw8: movzx ax,[FULLBITS] in the coefficient key loop'
        else:
            dq_va, dq_ptrs, cb11 = L.dequant()
            cb_va, cb = L.coef_bits(ct, cb11)
            dq = [[x - 256 if x > 127 else x for x in pe.read(dq_ptrs[k], 1 << cb[k])] for k in range(12)]
            self.addresses['dq_ptrs'] = dq_va
            if cb_va:
                self.addresses['cb'] = cb_va
        rms_va = L.rms_table_from_code()
        if rms_va is None:
            if dq_va is None:
                raise LocateError('RMS table not found')
            rms_va = dq_va + 48                      # debug build: RMS follows DQ_PTR (Engvm160 0x63589de0)
            L.evidence['rms'] = 'DQ_PTR + 0x30'
        limit = L.rms_limit()
        if limit is None:
            limit = 1
            while limit < 1024 and pe.u16(rms_va + 2 * limit) >= pe.u16(rms_va + 2 * limit - 2):
                limit += 1
        self.addresses['rms'] = rms_va
        rms = list(struct.unpack('<%dH' % limit, pe.read(rms_va, 2 * limit)))
        self.codec_tables = Codec(ct['hdrbits'], ct['fullbits'], ct['enabled'], cb, dq, rms, limit)

    def _seg_entries(self, t0: int) -> list[tuple[int, int]]:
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

    def _load_segments(self, t0: int) -> None:
        best = None
        for t in (t0, t0 + 8, t0 - 8):
            ents = self._seg_entries(t)
            if len(ents) < 50:
                continue
            for fc in self.loc.framecount_candidates(ents):
                score = self._validate_layout(ents, fc, sample=64)
                if best is None or score > best[0]:
                    best = (score, t, ents, fc)
            if best and best[0] >= 0.999:
                break
        if not best or best[0] < 0.9:
            raise LocateError('frame-count table not found (best decode score %s)' % (best[0] if best else None))
        _, t0, ents, fcva = best
        self.addresses['segtab'] = t0
        self.addresses['framecount'] = fcva
        self._entries = ents
        self.nseg = len(ents) - 1
        self._framecount = [0] + list(self.pe.read(fcva + 1, self.nseg))
        self._words: dict[int, np.ndarray] = {}
        for p, _ in ents:
            if p and p not in self._words:
                s = self.pe.section_at_va(p)
                self._words[p] = np.frombuffer(self.pe.read(p, (self.pe.image_base + s.end_rva - p) // 4 * 4), '<u4')
        self._present = [i for i in range(1, self.nseg + 1) if ents[i][0] and self._framecount[i]]
        self._present_set = set(self._present)

    def _validate_layout(self, ents, fcva: int, sample: int) -> float:
        """Fraction of sampled segments whose decoded length matches the gap to the next segment."""
        fcs = self.pe.read(fcva + 1, len(ents) - 1)
        ids = [i for i in range(1, len(ents)) if ents[i][0]]
        ids = ids[::max(1, len(ids) // sample)]
        words: dict[int, np.ndarray] = {}
        ok = tot = 0
        for i in ids:
            p, o = ents[i]
            j = next((j for j in range(i + 1, len(ents)) if ents[j][0]), None)
            if j is None or ents[j][0] != p:                 # last segment of its chunk: length unknown
                continue
            nxt = ents[j][1]
            if p not in words:
                s = self.pe.section_at_va(p)
                words[p] = np.frombuffer(self.pe.read(p, (self.pe.image_base + s.end_rva - p) // 4 * 4), '<u4')
            tot += 1
            try:
                _, cs = decode_segment(self.codec_tables, words[p], o, fcs[i - 1])
                ok += cs.nwords == nxt - o
            except (FormatError, IndexError):
                pass
        return ok / tot if tot else 0.0

    def _load_tables(self) -> None:
        pe, L = self.pe, self.loc
        self.registration = L.registration()
        self.version = version_strings(pe.data)
        self.code_info = L.code_info()
        lk = self.registration.get('lang_key', '')
        stem = os.path.basename(self.path or '')[:3].lower()
        self.lang_key = lk
        self.lang, self.language = LANGUAGES.get(lk, (stem or lk.lower(), lk))
        vt = self.registration.get('Voice Type', '').lower()
        self.gender = 'female' if vt.startswith('f') else 'male' if vt.startswith('m') else (
            'female' if os.path.basename(self.path or '').lower()[3:5] == 'vf' else 'male')
        self.name = self.registration.get('name')
        self.clsid = self.registration.get('clsid')
        st = L.speaker_table()
        self.speakers: list[dict] = []
        if st:
            self.addresses['speaker_table'] = st
            self.speakers = [dict(rate=pe.i16(st + 4 * s), pitch=pe.i16(st + 4 * s + 2)) for s in range(1, 10)]
        self.voice_quality: list[dict] | None = None
        vq = L.voice_quality_table() if self.build == 'debug' else None
        if vq:
            self.addresses['voice_quality'] = vq
            self.voice_quality = [dict(zip(VQ_FIELDS, struct.unpack('<9f', pe.read(vq + 0x24 * s, 0x24)))) for s in range(9)]
        self.pitch_table: list[int] = []
        pt = L.pitch_table()
        if pt:
            self.addresses['pitch_table'] = pt
            self.pitch_table = list(struct.unpack('<%dH' % PITCH_TABLE_LEN, pe.read(pt, 2 * PITCH_TABLE_LEN)))
        self.volume_table: list[int] = []
        vt_va = L.volume_table()
        if vt_va:
            self.addresses['volume_table'] = vt_va
            self.volume_table = list(struct.unpack('<10h', pe.read(vt_va, 20)))
        self.intonation_labels: list[dict] = []
        if self.build == 'debug':
            tb = L.intonation_labels()
            if tb:
                self.addresses['intonation_labels'] = tb
                for i in range(64):
                    rec = struct.unpack('<8h', pe.read(tb + 16 * i, 16))
                    if not 32 < rec[0] < 127:
                        break
                    self.intonation_labels.append(dict(label=chr(rec[0]), params=list(rec[1:])))
        self.phones: dict = {}
        self.segment_names: dict[int, list[str]] = {}
        self._matrix = None
        ph = L.phone_tables(self.build)
        if ph:
            self._load_phones(ph)
        self._orig_tables = self._table_state()

    def _load_phones(self, ph: dict) -> None:
        pe = self.pe
        nph = ph['row_bytes'] // 2 - 1
        self.nph = nph
        self.phones = dict(nphones=nph, matrix_va=ph['matrix'])
        n = (nph + 1) * (nph + 1)
        self._matrix = struct.unpack('<%dH' % n, pe.read(ph['matrix'], 2 * n))
        self.addresses['matrix'] = ph['matrix']
        self._class_of_byte = None
        for k in ('boundary_limit', 'boundary_offset'):
            if k in ph:
                self.phones[k] = ph[k]
        if 'pmap' not in ph:
            return
        self.addresses['pmap'] = ph['pmap']
        pm = pe.read(ph['pmap'], 256)
        self._class_of_byte = list(pm)
        inv: dict[int, list[int]] = {}
        for c in range(256):
            if pm[c]:
                inv.setdefault(pm[c], []).append(c)
        phone_of_class = {k: v[0] for k, v in inv.items()}
        self.phones['phone_codes'] = {k: [_pchr(c) for c in v] for k, v in sorted(inv.items())}

        def pn(cl: int) -> str:
            c = phone_of_class.get(cl)
            return _pchr(c) if c is not None else '?'
        names: dict[int, list[str]] = {}
        bl, bo = ph.get('boundary_limit'), ph.get('boundary_offset')
        mat = self._matrix
        for a in range(1, nph + 1):
            for b in range(1, nph + 1):
                sid = mat[a * (nph + 1) + b] & 0x9fff
                if sid:
                    names.setdefault(sid, []).append(pn(a) + '-' + pn(b))
                    if bl is not None and 0 < sid <= bl:
                        names.setdefault(sid + bo, []).append(pn(a) + '_-_' + pn(b))
        if 'poly_index' in ph:
            for k in ('poly_index', 'poly_lo', 'poly_hi', 'poly_strtab'):
                self.addresses[k] = ph[k]
            for a in range(1, nph + 1):
                for b in range(1, nph + 1):
                    v = mat[a * (nph + 1) + b] & 0x9fff
                    if not v:
                        continue
                    lo_ext = pe.i16(ph['poly_index'] + 2 * v)
                    hi_ext = pe.i16(ph['poly_index'] + 2 * v + 2)
                    for ext in range(1, hi_ext - lo_ext + 1):
                        lo = pe.i16(ph['poly_lo'] + 2 * (lo_ext + ext))
                        hi = pe.i16(ph['poly_hi'] + 2 * (lo_ext + ext))
                        sp = pe.u32(ph['poly_strtab'] + 8 * ext)
                        ip = pe.u32(ph['poly_strtab'] + 8 * ext + 4)
                        if not sp or not ip or not 0 < lo <= hi < 4096:
                            continue
                        for j in range(lo, hi + 1):
                            s = pe.read(sp + (j - 1) * ext, ext)
                            sid = pe.i16(ip + 2 * (j - 1))
                            if sid > 0:
                                names.setdefault(sid, []).append(pn(a) + '-' + pn(b) + '+' + ''.join(_pchr(c) for c in s))
        self.segment_names = {k: sorted(set(v)) for k, v in names.items()}

    # -- identity / summary -------------------------------------------------------------------------------
    @property
    def codec(self) -> str:
        """'q' or 'raw8'."""
        return self.codec_tables.variant

    @property
    def image_base(self) -> int:
        return self.pe.image_base

    def present_ids(self) -> list[int]:
        return list(self._present)

    @property
    def segments(self) -> SegmentMap:
        return SegmentMap(self)

    def segment_address(self, sid: int) -> tuple[int, int] | None:
        """``SEG[sid]`` of the loaded image as (absolute chunk VA, word offset); None when absent."""
        if not 0 < sid <= self.nseg or not self._entries[sid][0]:
            return None
        return self._entries[sid]

    def frame_count(self, sid: int) -> int:
        """Number of frames of segment ``sid`` (0 = absent)."""
        if sid in self._cache:
            return self._cache[sid].nframes
        return self._framecount[sid] if 0 < sid <= self.nseg and self._entries[sid][0] else 0

    def rms_value(self, idx: int) -> int:
        r = self.codec_tables.rms
        return r[idx] if 0 <= idx < len(r) else 0

    def default_f0(self, speaker: int = 1) -> float:
        """Typical F0 of a speaker preset (mid-utterance pitch index 87 + speaker offset; ~89 Hz for
        Engvm160 speaker 1, ~176 Hz for Engvf160)."""
        off = self.speakers[speaker - 1]['pitch'] if self.speakers else (-48 if self.gender == 'male' else 0)
        if not self.pitch_table:
            return 24.3 * 2 ** ((87 + off + 50) / 48.0)
        i = max(50, min(len(self.pitch_table) - 1, 137 + off))
        return SR / self.pitch_table[i]

    def describe(self) -> dict:
        """JSON-able summary (identity, codec, tables, addresses)."""
        return dict(file=os.path.basename(self.path) if self.path else None, lang=self.lang, language=self.language,
                    lang_key=self.lang_key, gender=self.gender, name=self.name, clsid=self.clsid, build=self.build,
                    codec=self.codec, image_base='0x%08x' % self.image_base, nseg=self.nseg,
                    present_segments=len(self._present), named_segments=len(self.segment_names),
                    rms_limit=self.codec_tables.rms_limit, rms_usable=self.codec_tables.rms_usable,
                    speakers=self.speakers, voice_quality=self.voice_quality, volume_table=self.volume_table,
                    pitch_table_len=len(self.pitch_table), code_info=self.code_info.hex() if self.code_info else None,
                    registration=self.registration, version=self.version,
                    phones={k: v for k, v in self.phones.items() if k != 'phone_codes'},
                    addresses={k: '0x%08x' % v for k, v in self.addresses.items()}, evidence=self.loc.evidence)

    # -- phones / units ---------------------------------------------------------------------------------
    def lookup_pair(self, a: int, b: int) -> int:
        """Segment id of the phone pair (voice-alphabet bytes a, b) through the diphone matrix
        (sub_63509c56; ``#'mama#`` -> 168 545 1321 545 361 in Engvm160, harness ground truth)."""
        if self._matrix is None or self._class_of_byte is None:
            raise LocateError('%s: phone map / diphone matrix not located' % (self.path or 'voice'))
        la, lb = self._class_of_byte[a & 0xff], self._class_of_byte[b & 0xff]
        return self._matrix[la * (self.nph + 1) + lb] & 0x9fff

    def segment_id(self, name: str) -> int | None:
        """Id of the segment called ``name`` (e.g. 'm-a'), or None."""
        for sid, names in self.segment_names.items():
            if name in names:
                return sid
        return None

    # -- segments -----------------------------------------------------------------------------------------
    def _decode(self, sid: int) -> Segment:
        p, o = self._entries[sid]
        frames, coded = decode_segment(self.codec_tables, self._words[p], o, self._framecount[sid])
        return Segment(sid, frames, coded, self.segment_names.get(sid, []))

    def get_segment(self, sid: int) -> Segment | None:
        """The (decoded, possibly edited) segment ``sid``; None when absent."""
        s = self._cache.get(sid)
        if s is not None:
            return s
        if sid not in self._present_set:
            return None
        s = self._decode(sid)
        self._cache[sid] = s
        self._fingerprint[sid] = tuple(f.key() for f in s.frames)
        return s

    def set_segment(self, sid: int, frames: list) -> Segment:
        """Replace segment ``sid`` (1..nseg) with ``frames`` (:class:`Frame` or dicts).  The frames are
        quantised to the codec immediately, so the returned segment holds exactly what the voice will
        decode after :meth:`save`."""
        if not 1 <= sid <= self.nseg:
            raise ValidationError('segment id %d outside the index 1..%d' % (sid, self.nseg))
        fr = [f if isinstance(f, Frame) else Frame.from_dict(f) for f in frames]
        coded = quantise_segment(self.codec_tables, fr)
        words = encode_segment(self.codec_tables, coded)
        dec, coded2 = decode_segment(self.codec_tables, np.array(words + [0], np.uint32), 0, len(fr))
        seg = Segment(sid, dec, coded2, self.segment_names.get(sid, []))
        self._cache[sid] = seg
        self._fingerprint[sid] = tuple(f.key() for f in dec)
        self._edited.add(sid)
        if sid not in self._present_set:
            self._present_set.add(sid)
            self._present = sorted(self._present_set)
        return seg

    def is_modified(self, sid: int) -> bool:
        s = self._cache.get(sid)
        if s is None:
            return False
        return sid in self._edited or tuple(f.key() for f in s.frames) != self._fingerprint[sid]

    def segment_words(self, sid: int, requantize: bool = False) -> list[int]:
        """Encoded words of segment ``sid`` as save() will write them."""
        s = self.get_segment(sid)
        if s is None:
            raise KeyError(sid)
        if requantize or self.is_modified(sid):
            coded = quantise_segment(self.codec_tables, s.frames)
        else:
            coded = s.coded
        return encode_segment(self.codec_tables, coded)

    def original_words(self, sid: int) -> list[int]:
        """The words of segment ``sid`` as stored in the loaded DLL."""
        p, o = self._entries[sid]
        if not p:
            raise KeyError(sid)
        n = self._decode(sid).coded.nwords
        return [int(x) for x in self._words[p][o:o + n]]

    def copy(self) -> 'VoiceFont':
        """Independent copy (shares the immutable image bytes; edits and tables are deep-copied)."""
        new = copy.copy(self)
        new._cache = copy.deepcopy(self._cache)
        new._fingerprint = dict(self._fingerprint)
        new._edited = set(self._edited)
        new._present = list(self._present)
        new._present_set = set(self._present)
        for k in ('speakers', 'voice_quality', 'pitch_table', 'volume_table'):
            setattr(new, k, copy.deepcopy(getattr(self, k)))
        return new

    # -- tables ---------------------------------------------------------------------------------------------
    def _table_state(self) -> dict:
        return copy.deepcopy(dict(speakers=self.speakers, voice_quality=self.voice_quality,
                                  pitch_table=self.pitch_table, volume_table=self.volume_table))

    def speaker_pitch_limits(self, idx: int) -> tuple[int, int]:
        """Allowed pitch offset of speaker preset ``idx`` (1..9): :data:`SPEAKER_PITCH_RANGE`, widened to the
        value the preset had when the DLL was loaded (some stock presets lie at -90..-95)."""
        lo, hi = SPEAKER_PITCH_RANGE
        orig = self._orig_tables['speakers']
        if 1 <= idx <= len(orig):
            v = int(orig[idx - 1]['pitch'])
            lo, hi = min(lo, v), max(hi, v)
        return lo, hi

    def validate(self) -> list[str]:
        """Constraint check of the editable tables and of every edited segment."""
        p: list[str] = []
        if len(self.speakers) != len(self._orig_tables['speakers']):
            p.append('speakers: the table has exactly %d presets' % len(self._orig_tables['speakers']))
        orig_spk = self._orig_tables['speakers']
        for i, s in enumerate(self.speakers):
            for key in ('rate', 'pitch'):
                if not -32768 <= int(s[key]) <= 32767:
                    p.append('speaker %d: %s out of int16 range' % (i + 1, key))
            lo, hi = self.speaker_pitch_limits(i + 1) if i < len(orig_spk) else SPEAKER_PITCH_RANGE
            if not lo <= int(s['pitch']) <= hi:
                p.append('speaker %d: pitch offset %d outside %d..%d (pitch-table indices; the engine crashes, '
                         'hangs or breaks up beyond, spec 5.2)' % (i + 1, s['pitch'], lo, hi))
            # durations scale by (13 - (tuneA + rate)) / 8 for tuneA 1..9: keep the factor in (0, 2.5]
            if not -8 <= int(s['rate']) <= 3:
                p.append('speaker %d: rate offset %d outside -8..3' % (i + 1, s['rate']))
        if (self.voice_quality is None) != (self._orig_tables['voice_quality'] is None):
            p.append('voice_quality exists only in the debug (English) build')
        for i, vq in enumerate(self.voice_quality or []):
            if set(vq) != set(VQ_FIELDS):
                p.append('voice_quality %d: fields must be %s' % (i + 1, ', '.join(VQ_FIELDS)))
                continue
            for k in ('oq_long_period', 'oq_short_period'):
                if not 0.05 <= vq[k] <= 0.99:
                    p.append('voice_quality %d: %s=%.3f outside 0.05..0.99' % (i + 1, k, vq[k]))
            if not 0.0 <= vq['tilt'] < 1.0:
                p.append('voice_quality %d: tilt=%.3f outside [0, 1)' % (i + 1, vq['tilt']))
            if not 0.0 <= vq['return_decay'] < 1.0:
                p.append('voice_quality %d: return_decay outside [0, 1)' % (i + 1))
        if len(self.pitch_table) != len(self._orig_tables['pitch_table']):
            p.append('pitch_table must keep %d entries' % len(self._orig_tables['pitch_table']))
        if any(not 1 <= v <= 400 for v in self.pitch_table[50:]) or any(not 0 <= v <= 0xffff for v in self.pitch_table):
            p.append('pitch_table: the periods used (indices >= 50) must lie in 1..400 samples (excitation buffer)')
        if len(self.volume_table) != len(self._orig_tables['volume_table']) or \
                any(not 0 <= v <= 2047 for v in self.volume_table):
            p.append('volume_table: 10 gains in 0..2047')
        for sid in sorted(self._cache):
            if self.is_modified(sid):
                p += ['segment %d: %s' % (sid, m) for m in validate_frames(self.codec_tables, self._cache[sid].frames)]
        return p

    # -- saving -----------------------------------------------------------------------------------------------
    def segments_modified(self) -> bool:
        """True when any segment differs from the loaded DLL (a save then has to re-pack the database)."""
        return any(self.is_modified(sid) for sid in self._cache)

    def build_image(self, *, requantize: bool = False, wipe_old: bool = True, repack: bool | str = True) -> bytes:
        """The bytes of a new DLL (see :meth:`save`).  ``repack`` 'auto' re-packs the segment database only when
        a segment was edited (or ``requantize``); False / a table-only edit patches the speaker, voice-quality,
        pitch and volume tables in a copy of the image (same size, same layout, new checksum)."""
        problems = self.validate()
        if problems:
            raise ValidationError('voice font does not validate: ' + '; '.join(problems[:5]), problems)
        if repack == 'auto':
            repack = requantize or self.segments_modified()
        if not repack:
            if requantize or self.segments_modified():
                raise ValidationError('edited segments need repack=True')
            ed = PEEditor(self.pe)
            self._patch_tables(ed)
            return ed.build()
        pe = self.pe
        ed = PEEditor(pe)
        # 0. an image rebuilt before already has a segment-database section: the new one replaces it (same
        #    place in the address space) instead of being appended after it, so that rebuilding a rebuilt DLL
        #    does not grow the file by a whole database each generation
        old_db = ed.drop_trailing_section(DB_SECTION)
        if pe.section_by_name(DB_SECTION) is not None and old_db is None:
            log.warning('%s: the existing %s section is not the last one; the new database is appended',
                        self.path, DB_SECTION)
        # 1. encode every present segment and pack the chunks (id order, <= CHUNK_WORDS words each)
        chunks: list[list[int]] = [[]]
        place: dict[int, tuple[int, int]] = {}
        nframes: dict[int, int] = {}
        for sid in self._present:
            w = self.segment_words(sid, requantize)
            if len(w) > CHUNK_WORDS:
                raise ValidationError('segment %d needs %d words (> %d)' % (sid, len(w), CHUNK_WORDS))
            if len(chunks[-1]) + len(w) > CHUNK_WORDS:
                chunks.append([])
            place[sid] = (len(chunks) - 1, len(chunks[-1]))
            chunks[-1].extend(w)
            nframes[sid] = self.get_segment(sid).nframes
        blob = bytearray()
        chunk_off = []
        for c in chunks:
            blob += b'\0' * (-len(blob) % 16)
            chunk_off.append(len(blob))
            blob += struct.pack('<%dI' % len(c), *c)
        sec_rva = ed.next_section_rva()
        chunk_va = [pe.image_base + sec_rva + off for off in chunk_off]
        # 2. SEG index (absolute VAs) + frame-count table
        t0 = self.addresses['segtab']
        index = bytearray()
        fc = bytearray()
        for sid in range(1, self.nseg + 1):
            if sid in place:
                ci, wo = place[sid]
                index += struct.pack('<II', chunk_va[ci], wo)
                fc.append(nframes[sid])
            else:
                index += struct.pack('<II', 0, 0)
                fc.append(0)
        ed.patch_va(t0 + 8, bytes(index))
        ed.patch_va(self.addresses['framecount'] + 1, bytes(fc))
        # 3. old segment words are zeroed so that nothing can still use them
        if wipe_old:
            for sid in range(1, self.nseg + 1):
                p, o = self._entries[sid]
                if old_db is not None and old_db.contains_rva(p - pe.image_base):
                    continue                                 # its section is replaced as a whole
                if p and self._framecount[sid]:
                    n = self._decode(sid).coded.nwords if sid not in self._cache or self.is_modified(sid) \
                        else self._cache[sid].coded.nwords
                    ed.patch_va(p + 4 * o, b'\0' * (4 * n))
        # 4. tables
        self._patch_tables(ed)
        # 5. relocations: drop the old chunk_va sites, add one per present segment
        seg_sites = {t0 - pe.image_base + 8 * i for i in range(1, self.nseg + 1)}
        old = pe.relocations()
        dropped = [r for r in old if r[0] in seg_sites]
        if len(dropped) != sum(1 for i in range(1, self.nseg + 1) if self._entries[i][0]):
            log.warning('SEG index had %d relocations for %d present entries', len(dropped),
                        sum(1 for i in range(1, self.nseg + 1) if self._entries[i][0]))
        new = [r for r in old if r[0] not in seg_sites and not (old_db is not None and old_db.contains_rva(r[0]))]
        new += [(t0 - pe.image_base + 8 * sid, IMAGE_REL_BASED_HIGHLOW) for sid in place]
        rva = ed.add_section(DB_SECTION, bytes(blob), IMAGE_SCN_CNT_INITIALIZED_DATA | IMAGE_SCN_MEM_READ)
        assert rva == sec_rva
        ed.set_relocations(new)
        log.info('rebuilt %s: %d segments in %d chunks (%d bytes) at rva 0x%x', self.path, len(place), len(chunks),
                 len(blob), sec_rva)
        return ed.build()

    def _patch_tables(self, ed: PEEditor) -> None:
        a = self.addresses
        if self.speakers != self._orig_tables['speakers']:
            for s, sp in enumerate(self.speakers, 1):
                ed.patch_va(a['speaker_table'] + 4 * s, struct.pack('<hh', int(sp['rate']), int(sp['pitch'])))
        if self.voice_quality is not None and self.voice_quality != self._orig_tables['voice_quality']:
            for s, vq in enumerate(self.voice_quality):
                ed.patch_va(a['voice_quality'] + 0x24 * s, struct.pack('<9f', *[float(vq[k]) for k in VQ_FIELDS]))
        if self.pitch_table != self._orig_tables['pitch_table']:
            ed.patch_va(a['pitch_table'], struct.pack('<%dH' % len(self.pitch_table), *[int(v) for v in self.pitch_table]))
        if self.volume_table != self._orig_tables['volume_table']:
            ed.patch_va(a['volume_table'], struct.pack('<10h', *[int(v) for v in self.volume_table]))

    def save(self, path, *, requantize: bool = False, wipe_old: bool = True, verify: bool = True,
             repack: bool | str = True) -> str:
        """Write a NEW voice DLL to ``path`` and return the path.

        When segments were edited (or ``repack=True``) the whole segment database is re-encoded and re-packed
        into a new section (see module doc).  Unedited segments are re-encoded from their exact codes
        (identical words); edited ones (via :meth:`set_segment` or by mutating ``Segment.frames`` in place) are
        quantised.  With ``requantize=True`` every segment is re-quantised from its decoded frames (different
        bit streams, identical decoded parameters).  ``wipe_old`` zeroes the old segment words.
        ``repack='auto'`` re-packs only when a segment was edited: with only table edits (speakers, voice quality,
        pitch / volume tables) the tables are patched in a copy of the image instead (same size, ~10x faster);
        ``repack=False`` insists on that.  The default (True) always re-packs.  ``verify`` re-opens the written image and
        checks exports, code_info, every segment's frames and the tables."""
        if repack == 'auto':
            repack = requantize or self.segments_modified()
        data = self.build_image(requantize=requantize, wipe_old=wipe_old, repack=repack)
        path = os.fspath(path)
        if self.path and os.path.abspath(path) == os.path.abspath(self.path):
            raise ValidationError('refusing to overwrite the source DLL %s' % path)
        if verify:
            self._verify_image(data, segments=bool(repack))
        with open(path, 'wb') as f:
            f.write(data)
        return path

    def _verify_image(self, data: bytes, segments: bool = True) -> None:
        new = VoiceFont(data, self.path)
        problems = []
        if new.pe.ordinals.keys() != self.pe.ordinals.keys() or new.pe.exports != self.pe.exports:
            problems.append('exports changed')
        if new.code_info != self.code_info:
            problems.append('TtsEgGetCodeInfo block changed')
        if new.present_ids() != self._present:
            problems.append('present segment set changed')
        for sid in (self._present if segments else ()):
            a = [f.key() for f in self.get_segment(sid).frames]
            b = [f.key() for f in new.get_segment(sid).frames]
            if a != b:
                problems.append('segment %d decodes differently' % sid)
                if len(problems) > 10:
                    break
        for k in ('speakers', 'voice_quality', 'pitch_table', 'volume_table'):
            mine, theirs = getattr(self, k), getattr(new, k)
            if k == 'voice_quality' and mine is not None:
                mine = [{f: float(np.float32(v)) for f, v in q.items()} for q in mine]
            if mine != theirs:
                problems.append('%s not written as expected' % k)
        if problems:
            raise ValidationError('rebuilt DLL failed verification: ' + '; '.join(problems[:5]), problems)


def _pchr(c: int) -> str:
    return chr(c) if 33 <= c < 127 else '\\x%02x' % c


# =====================================================================================================
#  Export / import (JSON + NPZ + WAV previews)
# =====================================================================================================
def export(vf: VoiceFont, out_dir, wav: str = 'first:40', npz: bool = True) -> dict:
    """Decompile ``vf`` into ``out_dir``:

    * ``<stem>.voicefont.json``: identity, codec, speakers, voice quality, pitch/volume tables, phones,
      intonation labels, addresses and one record per segment {id, names, nframes, nbits, words};
    * ``<stem>.frames.npz``: every frame of every present segment (arrays seg_id, frame, sil, k[n,12],
      rms_idx, rms, p4, voicing) -- edit it and :func:`apply_export` it back;
    * ``<stem>_wav/NNNN_<name>.wav``: previews (approximate synthesiser, 44-sample frames, speaker-1 F0);
      ``wav`` = 'first:N', 'all' (first 40 loose + a zip of all) or '0'.
    Returns a summary dict with the written paths."""
    from .synth import render_segment, write_wav
    out_dir = os.fspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(vf.path or 'voice'))[0]
    info = vf.describe()
    info['codec_tables'] = vf.codec_tables.to_json()
    info['pitch_table'] = vf.pitch_table
    info['intonation_labels'] = vf.intonation_labels
    info['phone_codes'] = vf.phones.get('phone_codes')
    arrs: dict[str, list] = dict(seg_id=[], frame=[], sil=[], k=[], rms_idx=[], rms=[], p4=[], voicing=[])
    seg_info = []
    for sid in vf.present_ids():
        s = vf.get_segment(sid)
        seg_info.append(dict(id=sid, names=s.names, nframes=s.nframes, nbits=s.coded.nbits, words=s.coded.nwords))
        for j, f in enumerate(s.frames):
            arrs['seg_id'].append(sid)
            arrs['frame'].append(j)
            arrs['sil'].append(f.sil)
            arrs['k'].append(f.k)
            arrs['rms_idx'].append(f.rms_idx)
            arrs['rms'].append(vf.rms_value(f.rms_idx))
            arrs['p4'].append(f.p4)
            arrs['voicing'].append(f.voicing)
    info['segments'] = seg_info
    written = []
    jp = os.path.join(out_dir, stem + '.voicefont.json')
    with open(jp, 'w', encoding='utf-8') as f:
        json.dump(info, f, indent=1)
    written.append(jp)
    if npz:
        np_path = os.path.join(out_dir, stem + '.frames.npz')
        np.savez_compressed(np_path, seg_id=np.array(arrs['seg_id'], np.int16), frame=np.array(arrs['frame'], np.int16),
                            sil=np.array(arrs['sil'], np.uint8), k=np.array(arrs['k'], np.int16).reshape(-1, 12),
                            rms_idx=np.array(arrs['rms_idx'], np.int16), rms=np.array(arrs['rms'], np.int32),
                            p4=np.array(arrs['p4'], np.int16), voicing=np.array(arrs['voicing'], np.uint8))
        written.append(np_path)
    nwav = 0
    if wav and wav != '0':
        ids = vf.present_ids()
        nloose = 40 if wav == 'all' else int(wav.split(':')[-1])
        wd = os.path.join(out_dir, stem + '_wav')
        os.makedirs(wd, exist_ok=True)
        zf = zipfile.ZipFile(os.path.join(out_dir, stem + '_segments_wav.zip'), 'w', zipfile.ZIP_DEFLATED) \
            if wav == 'all' else None
        for n, sid in enumerate(ids if wav == 'all' else ids[:nloose]):
            pcm = render_segment(vf, sid)
            nm = re.sub(r'[^A-Za-z0-9_+\-]', lambda m: 'x%02x' % ord(m.group()), (vf.segment_names.get(sid) or ['seg'])[0])
            fn = '%04d_%s.wav' % (sid, nm)
            if n < nloose:
                write_wav(os.path.join(wd, fn), pcm)
                nwav += 1
            if zf:
                bio = io.BytesIO()
                write_wav(bio, pcm)
                zf.writestr(fn, bio.getvalue())
        if zf:
            zf.close()
            written.append(zf.filename)
        written.append(wd)
    log.info('exported %s: %d segments, %d frames, %d wavs -> %s', stem, len(seg_info), len(arrs['frame']), nwav, out_dir)
    return dict(json=jp, files=written, segments=len(seg_info), frames=len(arrs['frame']), wavs=nwav)


def apply_export(vf: VoiceFont, out_dir) -> list[int]:
    """Apply an (edited) :func:`export` folder back onto ``vf``: the speaker / voice-quality / pitch /
    volume tables from the JSON and every segment whose frames differ in the NPZ.  Returns the ids of
    the segments that were replaced."""
    out_dir = os.fspath(out_dir)
    stem = os.path.splitext(os.path.basename(vf.path or 'voice'))[0]
    jp = os.path.join(out_dir, stem + '.voicefont.json')
    if os.path.isfile(jp):
        with open(jp, encoding='utf-8') as f:
            info = json.load(f)
        for k in ('speakers', 'voice_quality', 'volume_table', 'pitch_table'):
            if info.get(k) is not None:
                setattr(vf, k, info[k])
    changed = []
    np_path = os.path.join(out_dir, stem + '.frames.npz')
    if os.path.isfile(np_path):
        with np.load(np_path) as z:                     # NpzFile decompresses on every item access
            arr = {k: z[k].tolist() for k in ('seg_id', 'sil', 'k', 'rms_idx', 'p4', 'voicing')}
        ids = np.array(arr['seg_id'])
        bounds = np.flatnonzero(np.diff(ids)) + 1
        for a, b in zip(np.r_[0, bounds], np.r_[bounds, len(ids)]):
            sid = int(ids[a])
            frames = [Frame(arr['sil'][j], arr['k'][j], arr['rms_idx'][j], arr['p4'][j], arr['voicing'][j])
                      for j in range(a, b)]
            cur = vf.get_segment(sid)
            if cur is None or [f.key() for f in cur.frames] != [f.key() for f in frames]:
                vf.set_segment(sid, frames)
                changed.append(sid)
    return changed

