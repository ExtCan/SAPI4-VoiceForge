"""PE32 image reader and rebuilder (just enough for the L&H TTS3000 voice-font DLLs).

The voice DLLs (``<Lang>vm160.dll`` / ``<Lang>vf160.dll``) are plain 32-bit MSVC 5/6 images:
no certificates, no bound imports, no debug directory, no overlay, and ``.reloc`` is the last
section (see ``docs/formats/lh-truvoice.md`` section 9). :class:`PEImage` reads such an image;
:class:`PEEditor` writes a modified copy:

* byte patches anywhere inside the file-backed part of an existing section;
* new sections appended after the last section (the old trailing ``.reloc`` section is dropped and
  rebuilt behind them, so the new sections take its place in the address space);
* a rebuilt base-relocation table (``IMAGE_DIRECTORY_ENTRY_BASERELOC``), one block per 4 KB page,
  entries sorted, each block padded to a multiple of 4 bytes with ``IMAGE_REL_BASED_ABSOLUTE``;
* ``NumberOfSections``, ``SizeOfImage``, ``SizeOfInitializedData`` and ``CheckSum`` updated.

Everything else (exports and their ordinals, imports, resources, code, the TtsEgGetCodeInfo licence
block, the DllRegisterServer table) is kept byte for byte, at the same RVAs.

The checksum is the classic ``CheckSumMappedFile`` algorithm: one's-complement 16-bit sum of the
file with the CheckSum field taken as zero, folded to 16 bits, plus the file length.  It equals
``imagehlp!MapFileAndCheckSumA`` on every voice DLL and on system DLLs (tests/test_lh_pe.py).  The
checksums *stored* in the original voice DLLs are stale (the files were patched after linking, the
Spanish ones store 0); the loader ignores the field for DLLs, and the editor always writes a correct one.
"""
from __future__ import annotations

import logging
import struct
from dataclasses import dataclass
from typing import Iterable

import numpy as np

from ..errors import FormatError

log = logging.getLogger('voiceforge.lh.pe')

IMAGE_SCN_CNT_CODE = 0x00000020
IMAGE_SCN_CNT_INITIALIZED_DATA = 0x00000040
IMAGE_SCN_CNT_UNINITIALIZED_DATA = 0x00000080
IMAGE_SCN_MEM_DISCARDABLE = 0x02000000
IMAGE_SCN_MEM_READ = 0x40000000
IMAGE_SCN_MEM_WRITE = 0x80000000

IMAGE_REL_BASED_ABSOLUTE = 0
IMAGE_REL_BASED_HIGHLOW = 3

DIR_EXPORT, DIR_IMPORT, DIR_RESOURCE, DIR_SECURITY, DIR_BASERELOC, DIR_BOUND_IMPORT = 0, 1, 2, 4, 5, 11

RELOC_CHARACTERISTICS = IMAGE_SCN_CNT_INITIALIZED_DATA | IMAGE_SCN_MEM_DISCARDABLE | IMAGE_SCN_MEM_READ


def align_up(x: int, a: int) -> int:
    """Round ``x`` up to a multiple of ``a`` (a power of two or any positive int)."""
    return (x + a - 1) // a * a


@dataclass
class Section:
    """One IMAGE_SECTION_HEADER (all addresses are RVAs / file offsets)."""
    name: str
    rva: int
    vsize: int
    raw_ptr: int
    raw_size: int
    characteristics: int
    header_offset: int = -1          # file offset of the 40-byte header (-1 for a not-yet-written section)

    @property
    def extent(self) -> int:
        """Size of the section in the mapped image (VirtualSize, or SizeOfRawData when that is 0)."""
        return self.vsize or self.raw_size

    @property
    def end_rva(self) -> int:
        return self.rva + self.extent

    def contains_rva(self, rva: int) -> bool:
        return self.rva <= rva < self.end_rva


class PEImage:
    """Read-only view of a PE32 image held in memory.

    Addresses: ``va`` = absolute virtual address at the preferred ``image_base``; ``rva`` = relative to
    the image base; ``offset`` = file offset."""

    def __init__(self, data: bytes, path: str | None = None):
        self.data = bytes(data)
        self.path = path
        d = self.data
        if len(d) < 0x40 or d[:2] != b'MZ':
            raise FormatError('%s: not an MZ executable' % (path or 'image'))
        self.pe_offset = struct.unpack_from('<I', d, 0x3c)[0]
        if d[self.pe_offset:self.pe_offset + 4] != b'PE\0\0':
            raise FormatError('%s: no PE signature' % (path or 'image'))
        fh = self.pe_offset + 4
        (self.machine, nsec, self.timestamp, _, _, self.opt_size,
         self.file_characteristics) = struct.unpack_from('<HHIIIHH', d, fh)
        self.opt_offset = fh + 20
        magic = struct.unpack_from('<H', d, self.opt_offset)[0]
        if magic != 0x10b:
            raise FormatError('%s: only PE32 (not PE32+) images are supported' % (path or 'image'))
        o = self.opt_offset
        self.image_base = struct.unpack_from('<I', d, o + 28)[0]
        self.section_alignment, self.file_alignment = struct.unpack_from('<II', d, o + 32)
        self.size_of_image, self.size_of_headers, self.checksum = struct.unpack_from('<III', d, o + 56)
        self.size_of_initialized_data = struct.unpack_from('<I', d, o + 8)[0]
        ndirs = struct.unpack_from('<I', d, o + 92)[0]
        self.dirs: list[tuple[int, int]] = [struct.unpack_from('<II', d, o + 96 + 8 * i) for i in range(min(ndirs, 16))]
        self.section_table_offset = o + self.opt_size
        self.sections: list[Section] = []
        for i in range(nsec):
            so = self.section_table_offset + 40 * i
            name = d[so:so + 8].rstrip(b'\0').decode('latin1')
            vsz, rva, rsz, rptr = struct.unpack_from('<IIII', d, so + 8)
            ch = struct.unpack_from('<I', d, so + 36)[0]
            self.sections.append(Section(name, rva, vsz, rptr, rsz, ch, so))
        self.exports, self.ordinals = self._parse_exports()

    # -- construction -------------------------------------------------------------------------
    @classmethod
    def from_file(cls, path) -> 'PEImage':
        with open(path, 'rb') as f:
            return cls(f.read(), str(path))

    # -- offsets / headers ------------------------------------------------------------------------
    @property
    def checksum_offset(self) -> int:
        return self.opt_offset + 64

    @property
    def section_table_end(self) -> int:
        return self.section_table_offset + 40 * len(self.sections)

    def section_by_name(self, name: str) -> Section | None:
        return next((s for s in self.sections if s.name == name), None)

    def section_at_rva(self, rva: int) -> Section | None:
        for s in self.sections:
            if s.contains_rva(rva):
                return s
        return None

    def section_at_va(self, va: int) -> Section | None:
        return self.section_at_rva(va - self.image_base)

    def in_image(self, va: int) -> bool:
        return self.section_at_va(va) is not None

    def rva_to_offset(self, rva: int) -> int | None:
        """File offset of ``rva``; None when the byte is not file-backed (zero-fill tail / not mapped)."""
        if rva < self.size_of_headers:
            return rva
        s = self.section_at_rva(rva)
        if s is None or rva - s.rva >= s.raw_size:
            return None
        return s.raw_ptr + rva - s.rva

    # -- reading --------------------------------------------------------------------------------------
    def read_rva(self, rva: int, n: int) -> bytes:
        """``n`` bytes of the mapped image at ``rva`` (zero-filled beyond the raw data, short at the
        end of the section, empty outside every section)."""
        s = self.section_at_rva(rva)
        if s is None:
            return b''
        n = max(0, min(n, s.end_rva - rva))
        rel = rva - s.rva
        raw = self.data[s.raw_ptr + rel:s.raw_ptr + min(s.raw_size, rel + n)] if rel < s.raw_size else b''
        return raw + b'\0' * (n - len(raw))

    def read(self, va: int, n: int) -> bytes:
        return self.read_rva(va - self.image_base, n)

    def u8(self, va: int) -> int:
        return self.read(va, 1)[0]

    def u16(self, va: int) -> int:
        return struct.unpack('<H', self.read(va, 2))[0]

    def i16(self, va: int) -> int:
        return struct.unpack('<h', self.read(va, 2))[0]

    def u32(self, va: int) -> int | None:
        b = self.read(va, 4)
        return struct.unpack('<I', b)[0] if len(b) == 4 else None

    def cstr(self, va: int, maxlen: int = 1024) -> str:
        return self.read(va, maxlen).split(b'\0')[0].decode('latin1')

    def section_data(self, s: Section) -> bytes:
        """The mapped bytes of a section (raw data + zero fill up to its extent)."""
        return self.read_rva(s.rva, s.extent)

    # -- exports ------------------------------------------------------------------------------------
    def _parse_exports(self) -> tuple[dict[str, int], dict[int, int]]:
        rva, size = self.dirs[DIR_EXPORT] if self.dirs else (0, 0)
        if not rva:
            return {}, {}
        hdr = self.read_rva(rva, 40)
        if len(hdr) < 40:
            raise FormatError('export directory outside the image')
        obase, nfun, nnam, afun, anam, aord = struct.unpack_from('<IIIIII', hdr, 16)
        funcs = [struct.unpack('<I', self.read_rva(afun + 4 * i, 4))[0] for i in range(nfun)]
        names: dict[str, int] = {}
        for i in range(nnam):
            nrva = struct.unpack('<I', self.read_rva(anam + 4 * i, 4))[0]
            ordi = struct.unpack('<H', self.read_rva(aord + 2 * i, 2))[0]
            names[self.read_rva(nrva, 256).split(b'\0')[0].decode('latin1')] = self.image_base + funcs[ordi]
        ords = {obase + i: self.image_base + f for i, f in enumerate(funcs) if f}
        return names, ords

    # -- relocations ----------------------------------------------------------------------------------
    def relocations(self) -> list[tuple[int, int]]:
        """Base relocations as ``(rva, type)``, in table order, without ABSOLUTE padding entries."""
        rva, size = self.dirs[DIR_BASERELOC] if len(self.dirs) > DIR_BASERELOC else (0, 0)
        out: list[tuple[int, int]] = []
        if not rva:
            return out
        blob = self.read_rva(rva, size)
        pos = 0
        while pos + 8 <= len(blob):
            page, bsize = struct.unpack_from('<II', blob, pos)
            if bsize < 8 or pos + bsize > len(blob):
                raise FormatError('corrupt base relocation block at +0x%x' % pos)
            for (e,) in struct.iter_unpack('<H', blob[pos + 8:pos + bsize]):
                typ, off = e >> 12, e & 0xfff
                if typ != IMAGE_REL_BASED_ABSOLUTE:
                    out.append((page + off, typ))
            pos += bsize
        return out

    # -- checksum ---------------------------------------------------------------------------------------
    def compute_checksum(self) -> int:
        return pe_checksum(self.data, self.checksum_offset)


def pe_checksum(data: bytes, checksum_offset: int) -> int:
    """``CheckSumMappedFile``: one's-complement sum of 16-bit LE words (CheckSum field = 0) + length.

    Summing everything and folding once is equivalent to the per-word end-around carry of the
    original algorithm (one's-complement addition is associative)."""
    buf = bytearray(data)
    buf[checksum_offset:checksum_offset + 4] = b'\0\0\0\0'
    if len(buf) % 2:
        buf.append(0)
    s = int(np.frombuffer(bytes(buf), '<u2').sum(dtype=np.uint64))
    while s >> 16:
        s = (s & 0xffff) + (s >> 16)
    return (s + len(data)) & 0xffffffff


def build_reloc_table(entries: Iterable[tuple[int, int]]) -> bytes:
    """Serialise ``(rva, type)`` entries into IMAGE_BASE_RELOCATION blocks (one per 4 KB page,
    sorted by address, each block padded to 4 bytes with an ABSOLUTE entry, as MSVC's linker does)."""
    pages: dict[int, list[tuple[int, int]]] = {}
    for rva, typ in sorted(set(entries)):
        pages.setdefault(rva & ~0xfff, []).append((rva & 0xfff, typ))
    out = bytearray()
    for page in sorted(pages):
        ents = [(typ << 12) | off for off, typ in pages[page]]
        if len(ents) % 2:
            ents.append(IMAGE_REL_BASED_ABSOLUTE << 12)
        out += struct.pack('<II', page, 8 + 2 * len(ents))
        out += struct.pack('<%dH' % len(ents), *ents)
    return bytes(out)


@dataclass
class _NewSection:
    name: str
    data: bytes
    characteristics: int
    rva: int
    vsize: int


class PEEditor:
    """Builds a modified copy of a :class:`PEImage`.

    Usage::

        ed = PEEditor(pe)
        rva = ed.next_section_rva()              # where add_section() will place the next section
        ed.patch_rva(some_rva, b'...')           # inside the raw data of an existing section
        ed.add_section('.vfseg', blob, IMAGE_SCN_CNT_INITIALIZED_DATA | IMAGE_SCN_MEM_READ)
        ed.set_relocations(entries)              # complete new table [(rva, type), ...]
        new_bytes = ed.build()

    The trailing ``.reloc`` section (when it holds the relocation directory and is last) is dropped and
    re-created after the new sections, so ``next_section_rva()`` is the RVA the old ``.reloc`` had (or
    the end of the image when there is none)."""

    def __init__(self, pe: PEImage):
        self.pe = pe
        self._buf = bytearray(pe.data)
        self._new: list[_NewSection] = []
        self._relocs: list[tuple[int, int]] | None = None
        sec = self.pe.dirs[DIR_SECURITY] if len(self.pe.dirs) > DIR_SECURITY else (0, 0)
        if sec[0]:
            raise FormatError('signed images (certificate table) cannot be rebuilt')
        last = max(self.pe.sections, key=lambda s: s.raw_ptr + s.raw_size)
        self._file_end = last.raw_ptr + last.raw_size
        if len(self.pe.data) > self._file_end:
            raise FormatError('images with an overlay after the last section are not supported')
        self._reloc_section = self._droppable_reloc_section()
        self._dropped: list[Section] = []

    def _droppable_reloc_section(self) -> Section | None:
        rva, size = self.pe.dirs[DIR_BASERELOC] if len(self.pe.dirs) > DIR_BASERELOC else (0, 0)
        if not rva:
            return None
        last = self.pe.sections[-1]
        if last.name == '.reloc' and last.rva == rva and rva + size <= last.end_rva and \
                last.raw_ptr + last.raw_size == self._file_end:
            return last
        return None

    def _rebuild_relocs(self) -> bool:
        """The relocation table is rewritten when it was replaced or when sections are added or dropped."""
        return self._relocs is not None or bool(self._new) or bool(self._dropped)

    def _kept_sections(self) -> list[Section]:
        drop = self._reloc_section if self._rebuild_relocs() else None
        return [s for s in self.pe.sections if s is not drop and not any(s is d for d in self._dropped)]

    def drop_trailing_section(self, name: str) -> Section | None:
        """Remove the section ``name`` when it is the last one before the trailing ``.reloc`` (by RVA and by
        file offset) and no data directory points into it, so that :meth:`add_section` can put a new
        section in its place (e.g. a rebuilt segment database replacing the previous one instead of
        stacking up).  Returns the dropped section, or None when it cannot be dropped (nothing changes).
        Must be called before :meth:`add_section`.  Base relocations inside the dropped section are the
        caller's business (:meth:`set_relocations`)."""
        if self._new:
            raise FormatError('drop_trailing_section() must come before add_section()')
        cand = [s for s in self.pe.sections if s is not self._reloc_section and not any(s is d for d in self._dropped)]
        if not cand:
            return None
        s = max(cand, key=lambda x: x.rva)
        if s.name != name or s is not max(cand, key=lambda x: x.raw_ptr + x.raw_size) or len(cand) < 2:
            return None
        for i, (rva, size) in enumerate(self.pe.dirs):
            if i != DIR_BASERELOC and rva and size and rva < s.end_rva and rva + size > s.rva:
                return None
        self._dropped.append(s)
        return s

    def next_section_rva(self) -> int:
        """RVA at which the next :meth:`add_section` call will place its section."""
        if self._new:
            n = self._new[-1]
            return align_up(n.rva + n.vsize, self.pe.section_alignment)
        end = max(s.end_rva for s in self.pe.sections
                  if s is not self._reloc_section and not any(s is d for d in self._dropped))
        return align_up(end, self.pe.section_alignment)

    def patch_rva(self, rva: int, data: bytes) -> None:
        """Overwrite bytes of an existing section (must be file-backed and inside one section)."""
        off = self.pe.rva_to_offset(rva)
        end = self.pe.rva_to_offset(rva + len(data) - 1) if data else off
        if off is None or end is None or end - off != len(data) - 1 or rva < self.pe.size_of_headers:
            raise FormatError('patch at rva 0x%x (+%d) is not inside the raw data of one section' % (rva, len(data)))
        self._buf[off:off + len(data)] = data

    def patch_va(self, va: int, data: bytes) -> None:
        self.patch_rva(va - self.pe.image_base, data)

    def add_section(self, name: str, data: bytes, characteristics: int) -> int:
        """Append a section holding ``data``; returns its RVA (== :meth:`next_section_rva` before the call)."""
        if len(name.encode('latin1')) > 8:
            raise FormatError('section name %r longer than 8 bytes' % name)
        rva = self.next_section_rva()
        self._new.append(_NewSection(name, bytes(data), characteristics, rva, max(1, len(data))))
        return rva

    def set_relocations(self, entries: Iterable[tuple[int, int]]) -> None:
        """Replace the whole base-relocation table with ``entries`` ((rva, type) pairs)."""
        self._relocs = sorted(set(entries))

    # -- build ----------------------------------------------------------------------------------------
    def build(self) -> bytes:
        """Serialise the edited image (always with a correct CheckSum)."""
        pe = self.pe
        fa, sa = pe.file_alignment, pe.section_alignment
        kept = self._kept_sections()
        file_end = max(s.raw_ptr + s.raw_size for s in kept)
        out = bytearray(self._buf[:file_end])           # kept sections stay at their file offsets
        headers: list[Section] = list(kept)
        for n in self._new:
            raw_ptr = align_up(len(out), fa)
            out += b'\0' * (raw_ptr - len(out))
            raw_size = align_up(len(n.data), fa)
            out += n.data + b'\0' * (raw_size - len(n.data))
            headers.append(Section(n.name, n.rva, n.vsize, raw_ptr, raw_size, n.characteristics))
        reloc_dir = pe.dirs[DIR_BASERELOC] if len(pe.dirs) > DIR_BASERELOC else (0, 0)
        nrelocs = len(pe.relocations())
        if self._rebuild_relocs():
            relocs = self._relocs if self._relocs is not None else pe.relocations()
            nrelocs = len(relocs)
            reloc_blob = build_reloc_table(relocs)
            reloc_dir = (0, 0)
            if reloc_blob:
                rva = align_up(max(s.end_rva for s in headers), sa)
                raw_ptr = align_up(len(out), fa)
                out += b'\0' * (raw_ptr - len(out))
                raw_size = align_up(len(reloc_blob), fa)
                out += reloc_blob + b'\0' * (raw_size - len(reloc_blob))
                ch = self._reloc_section.characteristics if self._reloc_section else RELOC_CHARACTERISTICS
                headers.append(Section('.reloc', rva, len(reloc_blob), raw_ptr, raw_size, ch))
                reloc_dir = (rva, len(reloc_blob))

        # section table (must still fit in the header area; the bytes it grows into must be unused)
        table_end = pe.section_table_offset + 40 * len(headers)
        first_raw = min(s.raw_ptr for s in pe.sections if s.raw_size)
        if table_end > min(pe.size_of_headers, first_raw):
            raise FormatError('no room for %d section headers (headers end at 0x%x)' % (len(headers), pe.size_of_headers))
        if table_end > pe.section_table_end and any(out[pe.section_table_end:table_end]):
            raise FormatError('bytes after the section table are in use (bound imports?)')
        clear_end = max(table_end, pe.section_table_end)
        out[pe.section_table_offset:clear_end] = b'\0' * (clear_end - pe.section_table_offset)
        for i, s in enumerate(headers):
            # existing headers keep their reserved fields (relocation / line-number pointers)
            h = bytearray(pe.data[s.header_offset:s.header_offset + 40]) if s.header_offset >= 0 else bytearray(40)
            h[0:8] = s.name.encode('latin1').ljust(8, b'\0')
            struct.pack_into('<IIII', h, 8, s.vsize, s.rva, s.raw_size, s.raw_ptr)
            struct.pack_into('<I', h, 36, s.characteristics)
            out[pe.section_table_offset + 40 * i:pe.section_table_offset + 40 * (i + 1)] = h

        # file / optional header fields
        o = pe.opt_offset
        struct.pack_into('<H', out, pe.pe_offset + 6, len(headers))
        size_of_image = align_up(max(s.end_rva for s in headers), sa)
        struct.pack_into('<I', out, o + 56, size_of_image)

        def init_size(secs: Iterable[Section]) -> int:
            return sum(s.raw_size for s in secs if s.characteristics & IMAGE_SCN_CNT_INITIALIZED_DATA)
        soid = pe.size_of_initialized_data + init_size(headers) - init_size(pe.sections)
        struct.pack_into('<I', out, o + 8, max(0, soid))
        struct.pack_into('<II', out, o + 96 + 8 * DIR_BASERELOC, *reloc_dir)
        # always store a valid checksum (the stored checksums of the original voice DLLs are stale)
        struct.pack_into('<I', out, pe.checksum_offset, pe_checksum(bytes(out), pe.checksum_offset))
        log.debug('rebuilt image: %d sections, SizeOfImage 0x%x, %d relocations', len(headers), size_of_image, nrelocs)
        return bytes(out)
