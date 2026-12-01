"""Tests for voiceforge.lh.voicefont (locate / decode / encode / save) and the vfharness acceptance runs.

Needs the extracted pack.  Engine tests drive the ORIGINAL voice DLLs through tools/vfharness (32-bit,
Windows) and, for the SAPI 4 route, sapi4render + the installed L&H TTS3000 engine; they are skipped when
those are unavailable or when VOICEFORGE_FAST=1."""
import os
import shutil
import tempfile
import unittest

import numpy as np

from voiceforge import paths
from voiceforge.errors import ValidationError
from voiceforge.lh.pe import PEImage
from voiceforge.lh.voicefont import (DB_SECTION, Frame, VoiceFont, apply_export, decode_segment, encode_segment, export,
                                     quantise_segment)

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
PHONES = ["#'mama#", "#h@'loU 'wQ:ld#", "#'sIsta 'fIS@n'tSIps#"]


def dll_map() -> dict[str, str]:
    out = {}
    for ent in paths.lh_voice_dlls().values():
        for g in ('male', 'female'):
            if g in ent:
                out[os.path.splitext(os.path.basename(ent[g]))[0].lower()] = ent[g]
    return out


DLLS = dll_map()


def need(*names):
    missing = [n for n in names if n not in DLLS]
    if missing:
        raise unittest.SkipTest('voice DLLs not found: %s' % ', '.join(missing))


def harness():
    if FAST:
        raise unittest.SkipTest('VOICEFORGE_FAST=1')
    from voiceforge.engines import lhharness
    if not lhharness.available():
        raise unittest.SkipTest('vfharness.exe not available (Windows + MSVC x86)')
    return lhharness


class LocateTests(unittest.TestCase):
    def test_tables_english_male(self):
        need('engvm160')
        vf = VoiceFont.load(DLLS['engvm160'])
        self.assertEqual((vf.build, vf.codec, vf.lang, vf.gender, vf.name), ('debug', 'q', 'eng', 'male', 'Peter'))
        self.assertEqual(vf.clsid.upper(), '{227A0E41-A92A-11D1-B17B-0020AFED142E}')
        self.assertEqual(vf.code_info.hex(), '251f2539325dc63c321f2056395d205dcc5d2e3b3057bd3a314bbf1f393f2056')
        self.assertEqual(vf.nseg, 2376)
        self.assertEqual(len(vf.present_ids()), 2353)
        self.assertEqual(vf.speakers[0], dict(rate=0, pitch=-48))
        self.assertEqual(vf.speakers[1], dict(rate=-3, pitch=-76))
        self.assertAlmostEqual(vf.voice_quality[0]['tilt'], 0.70, places=5)
        self.assertEqual(vf.volume_table, [0, 8, 17, 26, 34, 52, 72, 101, 144, 205])
        self.assertEqual(len(vf.pitch_table), 357)
        self.assertEqual((vf.codec_tables.rms_limit, vf.codec_tables.rms_usable), (267, 266))
        self.assertEqual(vf.addresses['segtab'], 0x63589ff0)
        self.assertEqual(vf.addresses['framecount'], 0x63510087)
        self.assertGreater(len(vf.segment_names), 2300)
        self.assertEqual(vf.segment_id('m-a'), 545)
        # diphone selection of #'mama# in the real DLL (harness ground truth): 168 545 1321 545 361
        ids = [vf.lookup_pair(ord(a), ord(b)) for a, b in zip('#mama', 'mama#')]
        self.assertEqual(ids, [168, 545, 1321, 545, 361])

    def test_every_voice_locates(self):
        if len(DLLS) < 18:
            self.skipTest('need all 18 voice DLLs')
        expect = {'gedvm160': 'raw8', 'jpjvf160': 'raw8', 'jpjvm160': 'raw8', 'kokvf160': 'raw8', 'kokvm160': 'raw8',
                  'spevf160': 'raw8', 'spevm160': 'raw8'}
        for name, p in DLLS.items():
            vf = VoiceFont.load(p)
            self.assertEqual(vf.codec, expect.get(name, 'q'), name)
            self.assertEqual(len(vf.speakers), 9, name)
            self.assertEqual(len(vf.volume_table), 10, name)
            self.assertEqual(len(vf.code_info), 32, name)
            self.assertEqual(vf.gender, 'female' if name[3:5] == 'vf' else 'male', name)
            self.assertEqual(vf.voice_quality is not None, name.startswith('eng'), name)
            # the RMS table is a ~3 % geometric run: the French voices store it away from DQ_PTR
            r = vf.codec_tables.rms[:vf.codec_tables.rms_usable]
            self.assertTrue(all(b >= a for a, b in zip(r, r[1:])) and r[-1] > 200, name)


class CodecTests(unittest.TestCase):
    def test_bit_exact_roundtrip(self):
        names = sorted(DLLS) if not FAST else [n for n in ('engvm160', 'gedvm160', 'frfvf160') if n in DLLS]
        if not names:
            self.skipTest('no voice DLLs')
        total = 0
        for name in names:
            vf = VoiceFont.load(DLLS[name])
            for sid in vf.present_ids():
                self.assertEqual(vf.segment_words(sid), vf.original_words(sid), '%s segment %d' % (name, sid))
                total += 1
        if len(names) == 18:
            self.assertEqual(total, 26711)

    def test_requantise_reproduces_frames(self):
        for name in ('engvm160', 'gedvm160'):           # 'q' and 'raw8'
            need(name)
            vf = VoiceFont.load(DLLS[name])
            for sid in vf.present_ids()[::7]:
                s = vf.get_segment(sid)
                words = encode_segment(vf.codec_tables, quantise_segment(vf.codec_tables, s.frames))
                frames, _ = decode_segment(vf.codec_tables, np.array(words + [0], np.uint32), 0, s.nframes)
                self.assertEqual([f.key() for f in frames], [f.key() for f in s.frames], '%s %d' % (name, sid))

    def test_set_segment_quantises_and_validates(self):
        need('engvm160')
        vf = VoiceFont.load(DLLS['engvm160'])
        s = vf.get_segment(545)
        frames = [Frame(f.sil, [min(127, x + 3) for x in f.k], f.rms_idx, f.p4, f.voicing) for f in s.frames]
        new = vf.set_segment(545, frames)
        q = vf.codec_tables
        for f in new.frames:
            if not f.sil:
                self.assertTrue(all(f.k[c] in q.dq[c] for c in range(12)))      # snapped to the de-quantisers
        self.assertTrue(vf.is_modified(545))
        with self.assertRaises(ValidationError):
            vf.set_segment(545, [Frame(0, [0] * 12, 0, 77, 1)] * 256)          # FC is a u8
        with self.assertRaises(ValidationError):
            vf.set_segment(545, [Frame(0, [0] * 12, q.rms_usable, 77, 1)])
        with self.assertRaises(ValidationError):
            vf.set_segment(vf.nseg + 1, frames)


class SaveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='vf_lh_')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_save_layout(self):
        need('engvm160')
        vf = VoiceFont.load(DLLS['engvm160'])
        out = vf.save(os.path.join(self.tmp, 'Engvm160_rt.dll'))           # verify=True re-decodes everything
        pe0, pe1 = vf.pe, PEImage.from_file(out)
        names = [s.name for s in pe1.sections]
        self.assertEqual(names, [s.name for s in pe0.sections][:-1] + [DB_SECTION, '.reloc'])
        db = pe1.section_by_name(DB_SECTION)
        new = VoiceFont.load(out)
        chunks = set()
        for sid in new.present_ids():
            p, o = new.segment_address(sid)
            self.assertTrue(db.contains_rva(p - pe1.image_base), sid)
            self.assertLess(o, 16384)
            chunks.add(p)
        self.assertGreaterEqual(len(chunks), 7)
        # one relocation per present SEG entry, none for absent ones, all others kept
        t0 = vf.addresses['segtab'] - pe0.image_base
        sites = {r for r, _ in pe1.relocations()}
        present = set(new.present_ids())
        for sid in range(1, vf.nseg + 1):
            self.assertEqual(t0 + 8 * sid in sites, sid in present, sid)
        seg_sites = {t0 + 8 * i for i in range(1, vf.nseg + 1)}
        self.assertEqual({r for r, _ in pe0.relocations()} - seg_sites, sites - seg_sites)
        self.assertEqual(pe1.checksum, pe1.compute_checksum())
        self.assertEqual(pe1.exports, pe0.exports)
        self.assertEqual(new.code_info, vf.code_info)
        self.assertEqual(new.registration, vf.registration)
        # the old segment words were wiped
        p, o = vf.segment_address(545)
        self.assertEqual(pe1.read(p + 4 * o, 64), b'\0' * 64)

    def test_save_refuses_source(self):
        need('dunvm160')
        src = os.path.join(self.tmp, 'Dunvm160.dll')
        shutil.copy(DLLS['dunvm160'], src)
        with self.assertRaises(ValidationError):
            VoiceFont.load(src).save(src)

    def test_table_edits_are_written(self):
        need('engvf160')
        vf = VoiceFont.load(DLLS['engvf160'])
        vf.speakers[2] = dict(rate=1, pitch=-10)
        vf.voice_quality[0]['tilt'] = 0.5
        vf.volume_table[8] = 150
        vf.pitch_table[100] = 99
        new = VoiceFont.load(vf.save(os.path.join(self.tmp, 'Engvf160_t.dll')))
        self.assertEqual(new.speakers[2], dict(rate=1, pitch=-10))
        self.assertAlmostEqual(new.voice_quality[0]['tilt'], 0.5)
        self.assertEqual((new.volume_table[8], new.pitch_table[100]), (150, 99))
        bad = VoiceFont.load(DLLS['engvf160'])
        bad.pitch_table[60] = 500                            # > 400-sample excitation buffer
        with self.assertRaises(ValidationError):
            bad.save(os.path.join(self.tmp, 'bad.dll'))

    def test_export_and_apply(self):
        need('gedvm160')
        vf = VoiceFont.load(DLLS['gedvm160'])
        res = export(vf, self.tmp, wav='first:3')
        self.assertEqual(res['segments'], len(vf.present_ids()))
        self.assertEqual(res['wavs'], 3)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, 'Gedvm160.frames.npz')))
        again = VoiceFont.load(DLLS['gedvm160'])
        self.assertEqual(apply_export(again, self.tmp), [])
        # edit one frame in the NPZ and re-apply
        z = dict(np.load(os.path.join(self.tmp, 'Gedvm160.frames.npz')))
        j = int(np.flatnonzero((z['seg_id'] == vf.present_ids()[10]) & (z['sil'] == 0))[0])
        z['rms_idx'][j] = max(20, int(z['rms_idx'][j]) - 10)
        np.savez_compressed(os.path.join(self.tmp, 'Gedvm160.frames.npz'), **z)
        self.assertEqual(apply_export(again, self.tmp), [vf.present_ids()[10]])


class HarnessAcceptanceTests(unittest.TestCase):
    """save() re-encodes and re-packs the whole DB; the real DLL must not notice (bit-identical PCM),
    also when the rebuilt image is relocated."""
    VOICES = ['engvm160', 'engvf160', 'gedvm160', 'spevf160', 'frfvm160', 'jpjvm160', 'kokvm160', 'rurvf160',
              'dunvm160', 'itivf160']

    @classmethod
    def setUpClass(cls):
        cls.H = harness()
        cls.tmp = tempfile.mkdtemp(prefix='vf_lhh_')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_rebuilt_dll_renders_bit_identically(self):
        for name in self.VOICES:
            if name not in DLLS:
                continue
            with self.subTest(voice=name):
                vf = VoiceFont.load(DLLS[name])
                rt = vf.save(os.path.join(self.tmp, name + '_rt.dll'), verify=False)
                rq = vf.save(os.path.join(self.tmp, name + '_rq.dll'), requantize=True, verify=False)
                jobs = []
                for ph in PHONES:
                    jobs += [dict(dll=DLLS[name], phones=ph, dump=True, keep=True),   # original at its base
                             dict(dll=rt, phones=ph, dump=True),                       # relocated (base taken)
                             dict(dll=rq, phones=ph, dump=True),
                             dict(dll=rq, phones=ph, speaker=3, rate=2, pitch=7, reserve_base=True)]
                    jobs += [dict(dll=DLLS[name], phones=ph, speaker=3, rate=2, pitch=7)]
                res = self.H.render_many(jobs)
                for i in range(0, len(res), 5):
                    o, a, b, c, o2 = res[i:i + 5]
                    self.assertGreater(len(o.pcm), 5000)
                    self.assertEqual(a.pcm.tobytes(), o.pcm.tobytes())
                    self.assertEqual(b.pcm.tobytes(), o.pcm.tobytes())
                    self.assertEqual(c.pcm.tobytes(), o2.pcm.tobytes())
                    self.assertEqual(a.segments, o.segments)
                    self.assertTrue(a.relocated and b.relocated and c.relocated and not o.relocated)
                    self.assertEqual(a.code_info, o.code_info)

    def test_edited_segment_renders_as_decoded(self):
        need('engvm160')
        vf = VoiceFont.load(DLLS['engvm160'])
        s = vf.get_segment(545)                                  # m-a, used twice in #'mama#
        vf.set_segment(545, [Frame(f.sil, f.k, max(0, f.rms_idx - 25), f.p4, f.voicing) for f in s.frames])
        a = vf.save(os.path.join(self.tmp, 'edit_a.dll'))
        b = vf.save(os.path.join(self.tmp, 'edit_b.dll'), requantize=True)
        r0, ra, rb = self.H.render_many([dict(dll=DLLS['engvm160'], phones="#'mama#", dump=True),
                                         dict(dll=a, phones="#'mama#", dump=True), dict(dll=b, phones="#'mama#")])
        self.assertNotEqual(ra.pcm.tobytes(), r0.pcm.tobytes())
        self.assertEqual(ra.pcm.tobytes(), rb.pcm.tobytes())    # the engine sees only the decoded parameters
        self.assertEqual(ra.segments, r0.segments)
        # the edit is local: the first unit (#-m, 10 frames) renders identically
        n = 10 * 44
        self.assertEqual(ra.pcm[:n].tobytes(), r0.pcm[:n].tobytes())
        self.assertLess(float(np.sqrt(np.mean(ra.pcm.astype(float) ** 2))), float(np.sqrt(np.mean(r0.pcm.astype(float) ** 2))))

    def test_render_units(self):
        need('engvm160')
        self.assertEqual(self.H.unit_phone_string(['m-a', 'a_-_b', 's-t+rJ', '#-m']), b'#ma#a b#strJ#m#')
        r = self.H.render_units(DLLS['engvm160'], [545, 'a-m'], dump=True)
        ids = [s['id'] for s in r.segments]
        self.assertIn(545, ids)
        self.assertIn(1321, ids)
        self.assertGreater(len(r.pcm), 5000)

    def test_sapi4_route_english_male(self):
        from voiceforge.engines import lhharness
        if not paths.tool_exe('sapi4render', build=False) or not paths.installed_lh_dir():
            self.skipTest('sapi4render or the installed L&H TTS3000 engine missing')
        need('engvm160')
        vf = VoiceFont.load(DLLS['engvm160'])
        rq = vf.save(os.path.join(self.tmp, 'Engvm160_sapi.dll'), requantize=True)
        text = 'Hello, my name is Peter.'
        pcm0, rate0 = lhharness.render_text(DLLS['engvm160'], text)
        pcm1, rate1 = lhharness.render_text(rq, text)               # path > 79 chars is served from a short copy
        self.assertEqual(rate0, 11025)
        self.assertGreater(len(pcm0), 11025)
        self.assertEqual(pcm1.tobytes(), pcm0.tobytes())


if __name__ == '__main__':
    unittest.main()
