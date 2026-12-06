"""Tests for voiceforge.ms.header (VcHeader, CFG variants and effects, Cdb, mode enumeration)."""
import json
import os
import shutil
import struct
import tempfile
import unittest

from voiceforge import cfb, paths
from voiceforge.errors import FormatError
from voiceforge.ms import header as H

VOICES = ('sam', 'mary', 'mike')


def files(v):
    try:
        return cfb.CompoundFile.open(paths.stock_ms_voice(v)).streams(), \
            cfb.CompoundFile.open(paths.stock_ms_cfg(v)).streams()
    except (FileNotFoundError, KeyError, TypeError):
        raise unittest.SkipTest('stock MS voices not found (set VOICEFORGE_PACK)')


def errors(msgs):
    return [m for m in msgs if m.startswith('error')]


class TestRoundTrips(unittest.TestCase):
    def test_all_stock_streams(self):
        n_cfg = 0
        for v in VOICES:
            vce, cfg = files(v)
            for s in (vce, cfg):
                d = json.loads(json.dumps(H.parse_vcheader(s['VcHeader'])))
                self.assertEqual(H.build_vcheader(d), s['VcHeader'])
                self.assertEqual(H.validate_vcheader(d), [])
                for name, b in s.items():
                    if name.startswith('CFG'):
                        c = json.loads(json.dumps(H.parse_cfg(b)))
                        self.assertEqual(H.build_cfg(c), b, (v, name))
                        self.assertEqual(H.validate_cfg(c, base_guid=H.parse_vcheader(vce['VcHeader'])['mode_guid']), [])
                        n_cfg += 1
            cdb = H.parse_cdb(vce['Cdb'])
            self.assertIn('tones', cdb)
            self.assertEqual(len(cdb['tones']), 18)
            self.assertEqual(H.build_cdb(json.loads(json.dumps(cdb))), vce['Cdb'])
        self.assertEqual(n_cfg, 15)

    def test_documented_values(self):
        expect = {'sam': ('Sam', 'c5c35d60-da44-11d1-b1f1-0000f803e456', 2, 150, 100, 0, H.FMT_V1),
                  'mary': ('Mary', 'c77c5170-2867-11d0-847b-444553540000', 1, 170, 169, 1, H.FMT_V2),
                  'mike': ('Mike', 'c77c5160-2867-11d0-847b-444553540000', 2, 170, 113, 1, H.FMT_V2)}
        for v, (name, guid, gender, wpm, hz, pref, fmt) in expect.items():
            h = H.parse_vcheader(files(v)[0]['VcHeader'])
            self.assertEqual((h['mode_name'], h['mode_guid'], h['gender'], h['base_speed_wpm'], h['base_pitch_hz'],
                              h['preference'], h['format_guid']), (name, guid, gender, wpm, hz, pref, fmt))
            self.assertEqual(H.STOCK_MODES[guid], name)
            self.assertEqual(h['wfx_samples_per_sec'], 22050)
        self.assertEqual(files('sam')[0]['Cdb'], files('mike')[0]['Cdb'])     # Sam reuses Mike's Cdb

    def test_raw_tail_preserved_until_edited(self):
        b = bytearray(files('mike')[0]['VcHeader'])
        b[0x21C + 20] = 0x41                    # garbage after the NUL of "Mike"
        d = H.parse_vcheader(bytes(b))
        self.assertIn('mode_name__raw', d)
        self.assertEqual(H.build_vcheader(d), bytes(b))
        d['mode_name'] = 'Bob'
        out = H.parse_vcheader(H.build_vcheader(d))
        self.assertEqual(out['mode_name'], 'Bob')
        self.assertNotIn('mode_name__raw', out)

    def test_short_header_stream(self):
        b = files('mike')[0]['VcHeader'][:0x8F4]
        d = H.parse_vcheader(b)
        self.assertEqual(H.build_vcheader(d), b)
        with self.assertRaises(FormatError):
            H.parse_vcheader(b[:100])


class TestEffects(unittest.TestCase):
    def test_stock_effects_decoded(self):
        vce, cfg = files('mary')
        c1 = H.parse_cfg(cfg['CFG1'])
        self.assertEqual(c1['effects'], [{'kind': 'whisper', 'stage': 0x90},
                                         {'kind': 'fir', 'stage': 0x10, 'coefs': [0.25, -0.5, 0.25]}])
        c5 = H.parse_cfg(cfg['CFG5'])
        self.assertEqual(c5['effects'], [{'kind': 'reverb', 'stage': 0x10, 'preset': 7}, {'kind': 'monotone', 'stage': 0x40}])
        self.assertEqual((c5['base_speed_wpm'], c5['base_pitch_hz']), (130, 100))
        self.assertEqual(c1['chr_tag'], '\\Chr="Whisper"\\')

    def test_encode_decode(self):
        for e in (H.effect('whisper'), H.effect('fir', coefs=[0.5, -0.25]), H.effect('iir', coefs=[1.0, 0.5]),
                  H.effect('reverb', preset=3), H.effect('monotone'), H.effect('taps', coefs=[0.5]),
                  H.effect('allpole', coefs=[0.9]), H.effect('reverb_fir', coefs=[0.1], stage=0x80)):
            b = H.encode_effect(e)
            etype, size = struct.unpack_from('<II', b)
            self.assertEqual(H.decode_effect(etype, b[8:8 + size]), e)
        self.assertEqual(H.effect('allpole', coefs=[1])['kind'], 'iir')
        self.assertEqual(H.effect('monotone')['stage'], 0x40)
        unk = H.decode_effect(0x10000009, b'\1\2')
        self.assertEqual((unk['kind'], unk['code'], unk['data_hex']), ('unknown', 9, '0102'))
        self.assertEqual(H.encode_effect(unk), struct.pack('<II', 0x10000009, 2) + b'\1\2')
        odd = H.decode_effect(0x10000004, b'\1\2\3')
        self.assertEqual(H.encode_effect(odd)[8:], b'\1\2\3')
        with self.assertRaises(FormatError):
            H.effect('chorus')

    def test_make_cfg(self):
        base = 'c77c5160-2867-11d0-847b-444553540000'
        d = H.make_cfg(base, H.new_guid(), 'Bob Robot', [H.effect('reverb', preset=7), H.effect('monotone')],
                       base_pitch_hz=90, base_speed_wpm=130)
        b = H.build_cfg(d)
        back = H.parse_cfg(b)
        self.assertEqual(H.build_cfg(back), b)
        self.assertEqual(back['base_pitch_hz'], 90)
        self.assertEqual(back['gender'], 0xFFFF)                # inherit
        self.assertEqual(H.validate_cfg(back, base), [])
        with self.assertRaises(FormatError):
            H.make_cfg(base, None, 'x', bogus=1)

    def test_validate_cfg(self):
        base = 'c77c5160-2867-11d0-847b-444553540000'

        def has(d, needle, base_guid=base):
            return any(needle in m for m in H.validate_cfg(d, base_guid))
        for p in (0, 8, 0x63700000):
            d = H.make_cfg(base, H.new_guid(), 'x', [H.effect('reverb', preset=p)])
            self.assertTrue(has(d, 'outside 1..7'), p)
        d = H.make_cfg(base, H.new_guid(), 'x')
        d['version'] = 2
        self.assertTrue(has(d, 'version'))
        self.assertTrue(has(H.make_cfg(H.new_guid(), H.new_guid(), 'x'), 'does not match'))
        self.assertTrue(has(H.make_cfg(base, base, 'x'), 'equals its base'))
        self.assertTrue(has(H.make_cfg(base, H.new_guid(), 'x', [H.effect('taps', coefs=[1])]), 'before any reverb'))
        self.assertTrue(has(H.make_cfg(base, H.new_guid(), 'x', [H.effect('fir', coefs=[1]), H.effect('iir', coefs=[1])]),
                            'share one slot'))
        self.assertTrue(has(H.make_cfg(base, None, 'hidden'), 'never be used'))
        self.assertTrue(has(H.make_cfg(base, H.new_guid(), 'x', [H.effect('monotone', stage=0x10)]), 'stage check'))
        self.assertTrue(errors(H.validate_cfg(H.make_cfg(base, H.new_guid(), 'Ωmega'))))


class TestValidateHeader(unittest.TestCase):
    def setUp(self):
        self.h = H.parse_vcheader(files('mike')[0]['VcHeader'])

    def check(self, needle, **changes):
        d = dict(self.h, **changes)
        errs = errors(H.validate_vcheader(d))
        self.assertTrue(any(needle in e for e in errs), (needle, errs))

    def test_rules(self):
        self.check('not one of the three', format_guid=H.new_guid())
        self.check('FMT_V1B', format_guid=H.FMT_V1B)
        self.check('NULL', mode_guid=H.NULL_GUID)
        self.check('ANSI', mode_name='Ωmega')
        self.check('ANSI', speaker='日本')
        self.check('longer than 261', mode_name='x' * 262)
        self.check('0x8000', features=0x8100)
        self.check('PCM mono', wfx_bits_per_sample=24)
        self.check('inconsistent', wfx_avg_bytes_per_sec=1)
        self.check('base_pitch_hz', base_pitch_hz=0)
        self.assertEqual(H.validate_vcheader(dict(self.h, mode_name='Café')), [])     # cp1252 is fine
        self.assertTrue(H.validate_vcheader(dict(self.h, style='Ω')))                 # warning only
        self.assertFalse(errors(H.validate_vcheader(dict(self.h, style='Ω'))))
        with self.assertRaises(FormatError):
            H.build_vcheader(dict(self.h, mode_name='x' * 300))

    def test_integer_ranges(self):
        """Review: u16 fields were masked silently (70000 Hz -> 4464, 65536 -> 0) and passed."""
        for field, val in (('base_pitch_hz', 70000), ('base_pitch_hz', 65536), ('base_speed_wpm', 65536),
                           ('gender', -1), ('wfx_samples_per_sec', 1 << 32), ('features', -1),
                           ('base_pitch_hz', 120.5), ('age', 'thirty')):
            self.check(field, **{field: val})
            with self.assertRaises(FormatError):
                H.build_vcheader(dict(self.h, **{field: val}))
        self.check('inherit', base_pitch_hz=0xFFFF)
        self.check('inherit', base_speed_wpm=0xFFFF)
        # values that are fine: integral floats / numeric strings (as before), signed preference
        for field, val in (('base_pitch_hz', 120.0), ('base_pitch_hz', '120'), ('preference', -1),
                           ('preference', 0xFFFF), ('base_speed_wpm', 0xFFFE)):
            d = dict(self.h, **{field: val})
            self.assertEqual(errors(H.validate_vcheader(d)), [], (field, val))
            H.build_vcheader(d)
        self.assertEqual(H.parse_vcheader(H.build_vcheader(dict(self.h, preference=-2)))['preference'], 0xFFFE)
        # CFG: 0xFFFF = inherit is valid, 0 is not, the range check applies too
        c = H.make_cfg(self.h['mode_guid'], H.new_guid(), 'V')
        self.assertEqual(errors(H.validate_cfg(c, self.h['mode_guid'])), [])
        for field, val, needle in (('base_pitch_hz', 0, 'inherit'), ('base_pitch_hz', 65536, 'outside'),
                                   ('language_id', -5, 'outside'), ('version', 'x', 'integer')):
            errs = errors(H.validate_cfg(dict(c, **{field: val}), self.h['mode_guid']))
            self.assertTrue(any(needle in e for e in errs), (field, errs))
        with self.assertRaises(FormatError):
            H.build_cfg(dict(c, base_pitch_hz=65536))

    def test_engine_view(self):
        sam = files('sam')[0]['VcHeader']
        b = bytearray(sam)
        struct.pack_into('<HH', b, 0x8F4, 3, 9)              # FMT_V1: trailer ignored
        self.assertEqual(H.engine_view_vcheader(bytes(b))[0x8F4:], b'\0' * 4)
        mary = files('mary')[0]['VcHeader']
        self.assertEqual(H.engine_view_vcheader(mary)[0x8F4:], mary[0x8F4:])
        bad = bytearray(mary)
        bad[0] ^= 1
        self.assertIsNone(H.engine_view_vcheader(bytes(bad)))


class TestEnumeration(unittest.TestCase):
    def stock_order(self):
        # extracted_root() can name an empty folder: extracted_root(create=True), called by other tests,
        # makes <pack>/Decompiled/extracted even when VOICEFORGE_PACK names a folder without the pack
        # (round-3 release review: this errored instead of skipping), so check the files themselves
        ext = paths.extracted_root()
        if not ext:
            self.skipTest('extracted pack not found')
        files = [os.path.join(ext, d, f) for d, f in
                 (('vSamVoiceInstaller', 'sam.vce'), ('vMaryVoiceInstaller', 'female.vce'), ('vMikeVoiceInstaller', 'male.vce'),
                  ('vMaryVoiceInstaller', 'female.cfg'), ('vMikeVoiceInstaller', 'male.cfg'), ('vSamVoiceInstaller', 'sam.cfg'))]
        if not all(os.path.isfile(p) for p in files):
            self.skipTest('the stock voices are not in %s (set VOICEFORGE_PACK)' % ext)
        return files

    def test_matches_real_engine(self):
        """The real ITTSEnumW::Next output for the stock files (exFAT scan order) is reproduced."""
        root = paths.pack_root()
        ref = os.path.join(root or '', 'Decompiled', 'reference', 'msttssyn_enum_stock_17modes.bin')
        if not os.path.isfile(ref):
            self.skipTest('reference enumeration missing')
        with open(ref, 'rb') as f:
            data = f.read()
        refs = [data[i:i + H.TTSMODEINFO_SIZE] for i in range(0, len(data), H.TTSMODEINFO_SIZE)]
        modes = H.simulate_enumeration(self.stock_order())
        listed = [m for m in modes if m['listed']]
        self.assertEqual(len(listed), 17)
        self.assertEqual([m['modeinfo'] for m in listed], refs)
        hidden = [m['info']['mode_name'] for m in modes if not m['listed']]
        self.assertEqual(hidden, ['Sam Whisper'])
        pref = [m['info']['mode_name'] for m in listed if 'PREFERRED' in m['info']['features_names']]
        self.assertEqual(pref, ['Mary', 'Mike'])

    def test_directory_and_preference(self):
        with tempfile.TemporaryDirectory() as td:
            for p in self.stock_order()[:3]:
                shutil.copy(p, td)
            streams, _ = files('mike')
            h = H.parse_vcheader(streams['VcHeader'])
            h.update(mode_name='Bob', mode_guid=H.new_guid(), preference=5)
            s = dict(streams, VcHeader=H.build_vcheader(h))
            cfb.write_compound(s, os.path.join(td, 'zbob.vce'))
            names = {m['info']['mode_name']: m['info']['features_names'] for m in H.simulate_enumeration(td)}
            self.assertEqual(sorted(names), ['Bob', 'Mary', 'Mike', 'Sam'])
            self.assertIn('PREFERRED', names['Bob'])
            self.assertNotIn('PREFERRED', names['Mike'])          # Bob took the male PC bucket
            self.assertIn('PREFERRED', names['Mary'])

    def test_merge_cfg(self):
        vce, cfg = files('mary')
        h = H.engine_view_vcheader(cfg['VcHeader'])
        rec = bytearray(cfg['CFG5'][:H.CFG_FIXED_SIZE])
        struct.pack_into('<h', rec, 0x8F4, -5)
        stored, merged, mi = H.merge_cfg(bytes(rec), h)
        info = H.parse_modeinfo(mi)
        self.assertEqual(info['mode_name'], 'RoboSoft Six')
        self.assertEqual(info['speaker'], 'Default Female Voice')        # inherited from the .cfg header
        md = H.parse_vcheader(merged)
        self.assertEqual((md['base_pitch_hz'], md['base_speed_wpm']), (100, 130))
        self.assertEqual(md['mode_guid'], 'd97e9f68-0fb9-11d2-b201-0000f803e456')


class TestHelpers(unittest.TestCase):
    def test_gender_and_guid(self):
        self.assertEqual(H.gender_name(1), 'female')
        self.assertEqual(H.gender_code('Male'), 2)
        self.assertEqual(H.gender_name(7), 7)
        with self.assertRaises(ValueError):
            H.gender_code('robot')
        self.assertEqual(len(H.new_guid()), 36)
        self.assertIsNone(H.ansi_problem('Mary in Hall'))
        self.assertEqual(H.ansi_problem('aΩb'), 'Ω')
        d = H.default_vcheader(mode_name='X')
        self.assertEqual(H.validate_vcheader(d), [])
        self.assertEqual(H.parse_vcheader(H.build_vcheader(d))['mode_name'], 'X')


if __name__ == '__main__':
    unittest.main()
