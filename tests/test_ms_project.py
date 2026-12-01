"""Tests for voiceforge.ms.project (the editable .vfvoice folder format)."""
import copy
import csv
import json
import os
import tempfile
import unittest

import numpy as np

from voiceforge import cfb, paths
from voiceforge.errors import FormatError, VoiceForgeError
from voiceforge.ms import MSVoice, header as H, load_project, save_project
from voiceforge.ms import project as P

VOICES = ('sam', 'mary', 'mike')
_CACHE = {}


def stock(v):
    if v not in _CACHE:
        try:
            _CACHE[v] = MSVoice.stock(v)
        except (FileNotFoundError, KeyError):
            raise unittest.SkipTest('stock MS voices not found (set VOICEFORGE_PACK)')
    return copy.deepcopy(_CACHE[v])


def edit_json(path, fn):
    with open(path, encoding='utf-8') as f:
        j = json.load(f)
    fn(j)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(j, f, indent=1)


class TestRoundTrip(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_stock_voices_byte_identical(self):
        """Acceptance 2: save_project -> load_project -> every stream byte-identical (+ .cfg)."""
        for v in VOICES:
            voice = stock(v)
            vce = cfb.CompoundFile.open(paths.stock_ms_voice(v)).streams()
            cfg = cfb.CompoundFile.open(paths.stock_ms_cfg(v)).streams()
            proj = save_project(voice, os.path.join(self.d, v + '.vfvoice'))
            back = load_project(proj)
            s = back.streams()
            self.assertEqual(list(s), list(vce), v)
            for name in vce:
                self.assertEqual(s[name], vce[name], (v, name))
            self.assertEqual(back.cfg_streams(), cfg, v)
            self.assertEqual(list(back.cfg_streams()), list(cfg))
            self.assertEqual(back.validate(), [])
            self.assertTrue(P.is_project(proj))

    def test_layout_and_contents(self):
        proj = save_project(stock('sam'), os.path.join(self.d, 'sam.vfvoice'))
        files = sorted(os.path.relpath(os.path.join(r, f), proj).replace('\\', '/')
                       for r, _, fs in os.walk(proj) for f in fs)
        self.assertEqual(files, ['altunits.json', 'cdb.txt', 'inventory/codebooks.npz', 'inventory/header.json',
                                 'inventory/units.csv', 'inventory/units.npz', 'phones.txt', 'senones.csv',
                                 'trees.json', 'variants.json', 'voice.json'])
        with open(os.path.join(proj, 'phones.txt'), 'rb') as f:
            self.assertEqual(f.read(), stock('sam').streams()['PhoneFile'])      # CRLF text kept verbatim
        with open(os.path.join(proj, 'voice.json'), encoding='utf-8') as f:
            meta = json.load(f)
        self.assertEqual(meta['identity']['name'], 'Sam')
        self.assertEqual(meta['identity']['gender'], 'male')
        self.assertEqual(meta['format_version'], P.FORMAT_VERSION)
        with open(os.path.join(proj, 'senones.csv'), newline='') as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 3333)
        self.assertEqual(rows[0]['unit'], '1')
        with open(os.path.join(proj, 'inventory', 'units.csv'), newline='') as f:
            units = list(csv.DictReader(f))
        self.assertEqual(len(units), 3365)
        self.assertEqual(units[-1]['label'], 'IH0@alt2')
        with open(os.path.join(proj, 'variants.json'), encoding='utf-8') as f:
            vj = json.load(f)
        self.assertEqual(vj['variants'][0]['name'], 'Sam Whisper')
        self.assertTrue(vj['variants'][0]['hidden'])
        self.assertEqual(vj['variants'][0]['overrides'], {})
        self.assertIn('base_pitch_hz', vj['cfg_header'])        # sam.cfg carries Mike's header values

    def test_edits_are_applied(self):
        proj = save_project(stock('mary'), os.path.join(self.d, 'mary.vfvoice'))

        def ident(j):
            j['identity'].update(name='Carla', guid='{11111111-2222-3333-4444-555555555555}', base_pitch_hz=200)
        edit_json(os.path.join(proj, 'voice.json'), ident)

        def var(j):
            j['variants'][2]['effects'][0]['preset'] = 5
            j['variants'][2]['name'] = 'Carla in Hall'
            j['variants'][2]['guid'] = '{11111111-2222-3333-4444-666666666666}'
            j['variants'] = j['variants'][:3]
        edit_json(os.path.join(proj, 'variants.json'), var)
        sp = os.path.join(proj, 'senones.csv')
        with open(sp, newline='') as f:
            rows = list(csv.reader(f))
        rows[1][2] = '123.5'
        with open(sp, 'w', newline='') as f:
            csv.writer(f, lineterminator='\n').writerows(rows)
        v = load_project(proj)
        self.assertEqual((v.name, v.guid, v.base_pitch_hz), ('Carla', '{11111111-2222-3333-4444-555555555555}', 200))
        self.assertEqual(len(v.variants), 3)
        self.assertTrue(all(x['mode_guid'] == '11111111-2222-3333-4444-555555555555' for x in v.variants))
        self.assertEqual(v.variant('Carla in Hall')['effects'][0]['preset'], 5)
        self.assertEqual(v.cfg_header['base_pitch_hz'], 200)       # the .cfg header follows the voice
        self.assertEqual(v.cfg_header['mode_name'], 'Female')
        self.assertEqual(v.senones.records[0].dur_mean, 123.5)
        self.assertEqual(H.parse_vcheader(v.cfg_streams()['VcHeader'])['num_cfg'], 3)
        self.assertEqual(v.validate(), [])
        orig = stock('mary').streams()
        s = v.streams()
        self.assertEqual(s['Inventory'], orig['Inventory'])
        self.assertNotEqual(s['Senone'], orig['Senone'])

    def test_resave_removes_stale_files(self):
        proj = os.path.join(self.d, 'x.vfvoice')
        save_project(stock('sam'), proj)
        self.assertTrue(os.path.isfile(os.path.join(proj, 'altunits.json')))
        save_project(stock('mike'), proj)
        self.assertFalse(os.path.exists(os.path.join(proj, 'altunits.json')))
        self.assertEqual(load_project(proj).streams(), stock('mike').streams())

    def test_extra_streams_embedded_variants_no_cdb(self):
        v = stock('mike').clone(name='Odd')
        v.cdb = None
        v.extra_streams['\x05Summary:Info'] = b'\x00\x01raw'
        v.add_variant('Odd Echo', [H.effect('reverb', preset=6)], chr_tag='\\Chr="Echo"\\', hidden=True, embedded=True)
        v.variants[0]['trailing_hex'] = 'abcd'
        proj = save_project(v, os.path.join(self.d, 'odd.vfvoice'))
        back = load_project(proj)
        self.assertEqual(back.streams(), v.streams())
        self.assertEqual(back.cfg_streams(), v.cfg_streams())
        self.assertNotIn('Cdb', back.streams())
        self.assertEqual(back.extra_streams, v.extra_streams)

    def test_new_voice_without_cfg_header(self):
        v = stock('mike').clone(name='Fresh')
        v.variants = []
        v.cfg_header = None
        v.add_variant('Fresh Hall', [H.effect('reverb', preset=3)])
        proj = save_project(v, os.path.join(self.d, 'fresh.vfvoice'))
        back = load_project(proj)
        self.assertIsNone(back.cfg_header)
        self.assertEqual(back.cfg_streams(), v.cfg_streams())
        ch = H.parse_vcheader(back.cfg_streams()['VcHeader'])
        self.assertEqual((ch['format_guid'], ch['num_cfg'], ch['mode_name']), (H.FMT_V2, 1, 'Fresh'))


class TestErrors(unittest.TestCase):
    def test_bad_projects(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(FormatError):
                load_project(td)
            with open(os.path.join(td, 'voice.json'), 'w') as f:
                f.write('{"format": "something-else"}')
            with self.assertRaises(FormatError):
                load_project(td)
            with open(os.path.join(td, 'voice.json'), 'w') as f:
                f.write('{not json')
            with self.assertRaises(FormatError):
                load_project(td)
            with open(os.path.join(td, 'voice.json'), 'w') as f:
                json.dump({'format': P.FORMAT, 'format_version': 99}, f)
            with self.assertRaises(FormatError):
                load_project(td)
            other = os.path.join(td, 'other')
            os.makedirs(other)
            with open(os.path.join(other, 'keep.txt'), 'w') as f:
                f.write('x')
            with self.assertRaises(VoiceForgeError):
                save_project(stock('mike'), other)
            self.assertEqual(os.listdir(other), ['keep.txt'])

    def test_missing_and_corrupt_files(self):
        with tempfile.TemporaryDirectory() as td:
            proj = save_project(stock('mike'), os.path.join(td, 'm.vfvoice'))
            os.remove(os.path.join(proj, 'inventory', 'units.npz'))
            with self.assertRaises(FormatError):
                load_project(proj)
            proj = save_project(stock('mike'), os.path.join(td, 'm.vfvoice'))
            sp = os.path.join(proj, 'senones.csv')
            with open(sp, 'a') as f:
                f.write('AA1,notanumber,1,1,1,1\n')
            with self.assertRaises(FormatError):
                load_project(proj)

    def test_hand_edits_validate_without_raising(self):
        """Review: a trees.json edit made MSVoice.validate() raise IndexError."""
        with tempfile.TemporaryDirectory() as td:
            proj = save_project(stock('mike'), os.path.join(td, 'm.vfvoice'))
            edit_json(os.path.join(proj, 'trees.json'), lambda j: j['offsets'].pop())
            v = load_project(proj)
            errs = [m for m in v.validate() if m.startswith('error')]
            self.assertTrue(any('offsets for' in e for e in errs), errs[:3])

    def test_out_of_range_header_value_saves_and_reports(self):
        """A value the VcHeader cannot hold is reported by validate(), never wrapped, and the
        project (the editable form) can still be saved and fixed later."""
        with tempfile.TemporaryDirectory() as td:
            proj = save_project(stock('mike'), os.path.join(td, 'm.vfvoice'))
            edit_json(os.path.join(proj, 'voice.json'), lambda j: j['identity'].__setitem__('base_pitch_hz', 70000))
            v = load_project(proj)
            self.assertTrue(any('base_pitch_hz = 70000' in m for m in v.validate()))
            with self.assertRaises(FormatError):
                v.streams()
            proj2 = save_project(v, os.path.join(td, 'm2.vfvoice'))
            self.assertEqual(load_project(proj2).base_pitch_hz, 70000)

    def test_float_text_round_trip(self):
        for x in (81.23, 1e-7, 3.4e38, -0.0, 13.000001, 0.1):
            f = np.float32(x)
            self.assertEqual(np.float32(float(P._f32(f))), f)


if __name__ == '__main__':
    unittest.main()
