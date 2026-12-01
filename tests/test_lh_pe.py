"""Tests for voiceforge.lh.pe (PE32 reader / rebuilder) on the shipped L&H voice DLLs.

Needs the extracted pack (voiceforge.paths.lh_voice_dlls); the checksum cross-check uses
imagehlp!MapFileAndCheckSumA and runs on Windows only.  No engine is run here."""
import ctypes
import os
import struct
import sys
import unittest

from voiceforge import paths
from voiceforge.errors import FormatError
from voiceforge.lh.pe import (DIR_BASERELOC, IMAGE_REL_BASED_HIGHLOW, IMAGE_SCN_CNT_INITIALIZED_DATA, IMAGE_SCN_MEM_READ,
                              PEEditor, PEImage, align_up, build_reloc_table, pe_checksum)


def voice_dlls() -> list[str]:
    out = []
    for ent in paths.lh_voice_dlls().values():
        out += [ent[g] for g in ('male', 'female') if g in ent]
    return sorted(out)


class PEReadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dlls = voice_dlls()
        if not cls.dlls:
            raise unittest.SkipTest('L&H voice DLLs not found (extract the pack or set VOICEFORGE_EXTRACTED)')

    def test_all_eighteen_present(self):
        self.assertEqual(len(self.dlls), 18)

    def test_exports_and_ordinals(self):
        for p in self.dlls:
            pe = PEImage.from_file(p)
            self.assertEqual(sorted(pe.ordinals), list(range(1, 16)) + [97, 98, 99], p)
            for name in ('vfOpen', 'vfGenPcm', 'vfP2Tic', 'TtsEgGetCodeInfo', 'DllRegisterServer'):
                self.assertIn(name, pe.exports, p)
            self.assertEqual(pe.exports['vfOpen'], pe.ordinals[8])

    def test_reloc_table_reserialises_identically(self):
        for p in self.dlls:
            pe = PEImage.from_file(p)
            rva, size = pe.dirs[DIR_BASERELOC]
            rel = pe.relocations()
            self.assertTrue(rel and all(t == IMAGE_REL_BASED_HIGHLOW for _, t in rel), p)
            self.assertEqual(build_reloc_table(rel), pe.read_rva(rva, size), p)

    @unittest.skipUnless(os.name == 'nt', 'imagehlp is Windows only')
    def test_checksum_equals_imagehlp(self):
        im = ctypes.WinDLL('imagehlp')
        sysdir = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'SysWOW64')   # 32-bit DLLs
        for p in self.dlls + [os.path.join(sysdir, 'kernel32.dll'), os.path.join(sysdir, 'imagehlp.dll')]:
            hdr, calc = ctypes.c_uint32(), ctypes.c_uint32()
            self.assertEqual(im.MapFileAndCheckSumA(p.encode('mbcs'), ctypes.byref(hdr), ctypes.byref(calc)), 0, p)
            self.assertEqual(PEImage.from_file(p).compute_checksum(), calc.value, p)

    def test_original_checksums_are_stale(self):
        # documented quirk: the shipped voices were patched after linking (Spanish ones store 0)
        stale = [p for p in self.dlls if PEImage.from_file(p).checksum != PEImage.from_file(p).compute_checksum()]
        self.assertEqual(len(stale), 18)


class PEEditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        dlls = voice_dlls()
        if not dlls:
            raise unittest.SkipTest('L&H voice DLLs not found')
        cls.eng = next(p for p in dlls if os.path.basename(p).lower() == 'engvm160.dll')
        cls.dun = next(p for p in dlls if os.path.basename(p).lower() == 'dunvm160.dll')

    def test_noop_build_changes_only_the_checksum(self):
        for p in (self.eng, self.dun):
            pe = PEImage.from_file(p)
            expect = bytearray(pe.data)
            struct.pack_into('<I', expect, pe.checksum_offset, pe.compute_checksum())
            self.assertEqual(PEEditor(pe).build(), bytes(expect))

    def test_add_section_and_rebuild_relocations(self):
        for p in (self.eng, self.dun):              # file alignment 0x1000 (debug build) and 0x200 (opt build)
            pe = PEImage.from_file(p)
            ed = PEEditor(pe)
            rva = ed.next_section_rva()
            self.assertEqual(rva, pe.section_by_name('.reloc').rva)
            blob = bytes(range(256)) * 300
            self.assertEqual(ed.add_section('.vfseg', blob, IMAGE_SCN_CNT_INITIALIZED_DATA | IMAGE_SCN_MEM_READ), rva)
            # point one dword at the new data and relocate it
            site = pe.section_by_name('.data').rva + 16
            ed.patch_rva(site, struct.pack('<I', pe.image_base + rva + 100))
            rel = [r for r in pe.relocations() if r[0] != site] + [(site, IMAGE_REL_BASED_HIGHLOW)]
            ed.set_relocations(rel)
            new = PEImage(ed.build())
            self.assertEqual([s.name for s in new.sections][-2:], ['.vfseg', '.reloc'])
            self.assertEqual(new.read_rva(rva, len(blob)), blob)
            self.assertEqual(new.u32(new.image_base + site), pe.image_base + rva + 100)
            self.assertEqual(sorted(new.relocations()), sorted(set(rel)))
            self.assertGreater(new.dirs[DIR_BASERELOC][0], rva)
            self.assertEqual(new.size_of_image, align_up(max(s.end_rva for s in new.sections), new.section_alignment))
            self.assertEqual(new.checksum, new.compute_checksum())
            self.assertEqual(new.exports, pe.exports)
            self.assertEqual(new.ordinals, pe.ordinals)
            for s_old in pe.sections[:-1]:          # everything but .reloc and the patched dword is identical
                a, b = bytearray(new.section_data(new.section_by_name(s_old.name))), bytearray(pe.section_data(s_old))
                if s_old.name == '.data':
                    a[16:20] = b[16:20]
                self.assertEqual(a, b, s_old.name)

    def test_drop_trailing_section_replaces_it_in_place(self):
        pe = PEImage.from_file(self.dun)
        ed = PEEditor(pe)
        self.assertIsNone(ed.drop_trailing_section('.text'))      # not the last section: refused, nothing changes
        self.assertIsNone(ed.drop_trailing_section('.vfseg'))     # no such section
        rva = ed.add_section('.vfseg', b'\1' * 5000, IMAGE_SCN_CNT_INITIALIZED_DATA | IMAGE_SCN_MEM_READ)
        gen1 = PEImage(ed.build())
        ed2 = PEEditor(gen1)
        dropped = ed2.drop_trailing_section('.vfseg')
        self.assertEqual((dropped.name, dropped.rva), ('.vfseg', rva))
        self.assertEqual(ed2.next_section_rva(), rva)
        with self.assertRaises(FormatError):
            self._drop_after_add(gen1)                             # must come before add_section()
        self.assertEqual(ed2.add_section('.vfseg', b'\2' * 3000, IMAGE_SCN_CNT_INITIALIZED_DATA | IMAGE_SCN_MEM_READ), rva)
        gen2 = PEImage(ed2.build())
        self.assertEqual([s.name for s in gen2.sections], [s.name for s in gen1.sections])
        self.assertEqual(gen2.read_rva(rva, 3000), b'\2' * 3000)
        self.assertEqual(sorted(gen2.relocations()), sorted(pe.relocations()))
        self.assertLessEqual(len(gen2.data), len(gen1.data))
        self.assertEqual(gen2.checksum, gen2.compute_checksum())
        self.assertEqual(gen2.size_of_image, align_up(max(s.end_rva for s in gen2.sections), gen2.section_alignment))

    @staticmethod
    def _drop_after_add(pe):
        ed = PEEditor(pe)
        ed.add_section('.x', b'x', IMAGE_SCN_CNT_INITIALIZED_DATA | IMAGE_SCN_MEM_READ)
        ed.drop_trailing_section('.vfseg')

    def test_patch_outside_raw_data_is_refused(self):
        pe = PEImage.from_file(self.eng)
        ed = PEEditor(pe)
        with self.assertRaises(FormatError):
            ed.patch_rva(0x10, b'xx')                         # header
        data = pe.section_by_name('.data')
        with self.assertRaises(FormatError):
            ed.patch_rva(data.rva + data.raw_size - 2, b'xxxx')   # runs past the raw data

    def test_build_reloc_table_blocks(self):
        blob = build_reloc_table([(0x1004, 3), (0x1008, 3), (0x2010, 3), (0x1004, 3)])
        page1, size1 = struct.unpack_from('<II', blob, 0)
        self.assertEqual((page1, size1), (0x1000, 12))              # 2 entries, already even
        page2, size2 = struct.unpack_from('<II', blob, 12)
        self.assertEqual((page2, size2), (0x2000, 12))              # 1 entry + ABSOLUTE padding
        self.assertEqual(struct.unpack_from('<2H', blob, 20), (0x3010, 0))

    def test_checksum_ignores_its_own_field(self):
        pe = PEImage.from_file(self.dun)
        d = bytearray(pe.data)
        struct.pack_into('<I', d, pe.checksum_offset, 0xdeadbeef)
        self.assertEqual(pe_checksum(bytes(d), pe.checksum_offset), pe.compute_checksum())


if __name__ == '__main__':
    unittest.main(argv=sys.argv)
