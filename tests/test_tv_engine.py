"""Tests for voiceforge.tv.engine (reading and patching tv_enua.dll; no rendering here).

Needs a TruVoice 6.0.0.10 tv_enua.dll (installed, or VOICEFORGE_TRUVOICE); skipped otherwise.
Nothing is written outside a temporary folder.
"""
import os
import shutil
import struct
import tempfile
import unittest

from voiceforge import tv
from voiceforge.errors import FormatError, ValidationError, VoiceForgeError
from voiceforge.tv import engine as E


def _dll():
    p = tv.stock_dll()
    return p


@unittest.skipUnless(_dll(), 'stock TruVoice tv_enua.dll 6.0.0.10 not available')
class TruVoiceDLLTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path = _dll()
        with open(cls.path, 'rb') as f:
            cls.data = f.read()
        cls.tmp = tempfile.mkdtemp(prefix='vf_tv_engine_')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def load(self):
        return E.TruVoiceDLL(self.data, self.path)

    def test_stock_identity_and_modes(self):
        d = self.load()
        self.assertTrue(d.stock)
        self.assertEqual(d.engine_clsid, E.ENGINE_CLSID)
        self.assertEqual(d.engine_key, 'TruVoiceAmEnglish')
        self.assertEqual(d.suffix, ' (TruVoice)')
        self.assertFalse(d.phone_modes)
        self.assertEqual(d.female_from, 8)
        self.assertEqual([(m.name, m.speaker) for m in d.modes], list(E.STOCK_MODES))
        self.assertEqual([m.gender for m in d.modes], ['male'] * 8 + ['female'] * 2)
        self.assertEqual(d.modes[3].guid, '{CA141FD0-AC7F-11D1-97A3-006008273003}')
        self.assertEqual(d.modes[0].full_name(d.suffix), 'Adult Male #1, American English (TruVoice)')

    def test_stock_parameter_tables(self):
        d = self.load()
        for m in d.modes:
            self.assertEqual(m.params, E.stock_params(m.index))
        # the documented headline values
        self.assertEqual([m.params['base_pitch'] for m in d.modes], [85, 50, 125, 73, 129, 89, 117, 203, 208, 152])
        self.assertEqual(d.mode('Amos').params['base_speed'], 120)
        self.assertEqual(d.mode('Wanda').params['f1_scale'], 32)

    def test_unchanged_save_is_byte_identical(self):
        d = self.load()
        self.assertFalse(d.modified)
        self.assertEqual(d.to_bytes(), self.data)
        out = d.save(os.path.join(self.tmp, 'same.dll'))
        with open(out, 'rb') as f:
            self.assertEqual(f.read(), self.data)

    def test_param_patch_roundtrip_and_minimal_diff(self):
        d = self.load()
        d.set_param('Sidney', 'f1_scale', 45)
        d.set_param(8, 'base_pitch', 240)
        d.set_params('Adult Male #3', {'jitter': 7, 'tilt': -50})
        self.assertEqual(len(d.changes()), 4)
        b = d.to_bytes()
        self.assertEqual(len(b), len(self.data))
        diff = [i for i in range(len(b)) if b[i] != self.data[i]]
        # 4 int32 values (only their low bytes differ here) + the PE checksum field
        pe_off = struct.unpack_from('<I', self.data, 0x3c)[0]
        ck = pe_off + 24 + 64
        self.assertTrue(all(ck <= i < ck + 4 or 0x85a00 <= i < 0x85a00 + 0xa1800 for i in diff), diff[:10])
        r = E.TruVoiceDLL(b)
        self.assertEqual(r.mode(1).params['f1_scale'], 45)
        self.assertEqual(r.mode(8).params['base_pitch'], 240)
        self.assertEqual(r.mode(2).params['jitter'], 7)
        self.assertEqual(r.mode(2).params['tilt'], -50)
        self.assertEqual(r.mode(0).params, E.stock_params(0))
        self.assertFalse(r.stock)

    def test_ranges_and_combined_limit(self):
        d = self.load()
        with self.assertRaises(ValueError):
            d.set_param(0, 'base_speed', 40)          # crashes the engine: refused
        with self.assertRaises(ValueError):
            d.set_param(0, 'open_quotient', 17)
        with self.assertRaises(KeyError):
            d.set_param(0, 'no_such_param', 1)
        # F3 far above F2 overruns the frication amplitude table (voiceforge.limits rule truvoice.f3_gap)
        d.set_params(1, {'fric_scale': 12000, 'f3_scale': 45})
        probs = d.validate()
        self.assertTrue(any('F3 too far above F2' in p for p in probs), probs)
        with self.assertRaises(ValidationError):
            d.to_bytes()
        d.set_param(1, 'fric_scale', 6000)            # crashed the engine on test sentences
        self.assertTrue(any('F3 too far above F2' in p for p in d.validate()))
        d.set_param(1, 'fric_scale', -6000)           # lowered consonant noise: F3 +45 % stays below the limit
        self.assertEqual(d.validate(), [])
        d.set_params(1, {'f3_scale': 40, 'fric_scale': 1000})
        self.assertEqual(d.validate(), [])
        d.set_params(1, {'f3_scale': 22, 'fric_scale': 6000})     # product 1.44: the round-3 rule allowed it, crashes
        self.assertTrue(d.validate())
        d.set_params(1, {'f3_scale': 0, 'fric_scale': 0})
        d.set_params(0, {'f3_scale': 45, 'fric_scale': 12000})    # slot 0: the engine skips fric_scale
        self.assertEqual(d.validate(), [])

    def test_rename_adds_section_and_roundtrips(self):
        d = self.load()
        d.rename_mode('Adult Male #2', name='Captain Gruff, American English', speaker='Gruff')
        d.rename_mode(9, speaker='Juliette the Great')
        d.set_suffix(' (VF test)')
        out = d.save(os.path.join(self.tmp, 'renamed.dll'))
        r = E.TruVoiceDLL.load(out)
        self.assertEqual(r.mode(1).name, 'Captain Gruff, American English')
        self.assertEqual(r.mode(1).speaker, 'Gruff')
        self.assertEqual(r.mode(9).speaker, 'Juliette the Great')
        self.assertEqual(r.suffix, ' (VF test)')
        self.assertEqual(r.mode(0).name, E.STOCK_MODES[0][0])
        self.assertIn('.vftv', [s.name for s in r._pe.sections])
        self.assertEqual(r.mode('Gruff').index, 1)
        self.assertEqual(r.mode('Adult Male #2').index, 1)          # stock label still finds the slot
        # renaming again replaces the section instead of stacking another one
        r.rename_mode(1, speaker='Grumpy')
        out2 = r.save(os.path.join(self.tmp, 'renamed2.dll'))
        r2 = E.TruVoiceDLL.load(out2)
        self.assertEqual([s.name for s in r2._pe.sections].count('.vftv'), 1)
        self.assertEqual(r2.mode(1).speaker, 'Grumpy')
        with self.assertRaises(ValueError):
            d.rename_mode(0, name='bad %s name')
        with self.assertRaises(ValueError):
            d.rename_mode(0, speaker='x' * 61)

    def test_new_identity_and_phone_modes(self):
        d = self.load()
        clsid = d.new_identity()
        self.assertNotEqual(clsid, E.ENGINE_CLSID)
        self.assertTrue(clsid.endswith('FF}'))
        self.assertTrue(d.engine_key.startswith('VFTruVoice'))
        self.assertTrue(all(m.guid[:-3] == clsid[:-3] for m in d.modes))
        d.set_phone_modes(True)
        d.set_female_from(9)
        r = E.TruVoiceDLL(d.to_bytes())
        self.assertEqual(r.engine_clsid, clsid)
        self.assertEqual(r.engine_key, d.engine_key)
        self.assertTrue(r.phone_modes)
        self.assertEqual(len(r.mode_guids()), 20)
        self.assertEqual(r.mode(r.mode_guids()[12]).index, 2)
        self.assertEqual([m.gender for m in r.modes].count('female'), 1)
        with self.assertRaises(ValueError):
            d.new_identity('{CA141FD0-AC7F-11D1-97A3-0060082730AA}')     # same 15-byte prefix as the stock engine
        with self.assertRaises(ValueError):
            d.set_engine_key('a' * 20)
        d.restore_stock_identity()
        self.assertEqual(d.modes[0].guid, '{CA141FD0-AC7F-11D1-97A3-006008273000}')

    def test_mode_count_one_mode_engine(self):
        # a one-mode engine lists only slot 0; the other slots stay editable but cannot be selected
        d = self.load()
        self.assertEqual(d.mode_count, 10)
        d.new_identity()
        d.set_mode_count(1)
        self.assertEqual(len(d.mode_guids()), 1)
        self.assertTrue(d.listed(0))
        self.assertFalse(d.listed(3))
        self.assertEqual(d.mode(3).index, 3)                     # editable
        self.assertIn('mode count 1', d.differs_from_stock())
        self.assertIn("mode_count: 10 -> 1", d.changes())
        r = E.TruVoiceDLL(d.to_bytes())
        self.assertEqual(r.mode_count, 1)
        self.assertFalse(r.phone_modes)
        self.assertEqual([m['index'] for m in r.listed_modes()], [0])
        d.set_phone_modes(False)                                 # disabling phone twins keeps a smaller count
        self.assertEqual(d.mode_count, 1)
        d.set_mode_count(11)                                     # slots 0-9 plus the phone twin of slot 0
        self.assertTrue(d.phone_modes)
        lm = d.listed_modes()
        self.assertEqual(len(lm), 11)
        self.assertEqual((lm[10]['slot'], lm[10]['phone']), (0, True))
        self.assertTrue(lm[10]['name'].endswith(' (Phone Optimized)'))
        self.assertEqual(lm[10]['guid'], E.mode_guid(d.engine_clsid, 10))
        with self.assertRaises(KeyError):
            d.mode(11)                                           # phone twin of slot 1 not listed
        for bad in (0, 21, True, 1.0):
            with self.assertRaises(ValueError):
                d.set_mode_count(bad)
        d.set_phone_modes(True)
        self.assertEqual(d.mode_count, 20)

    def test_copy_and_reset_mode(self):
        d = self.load()
        d.copy_mode('Wanda', 'Peter', names=True)
        self.assertEqual(d.mode(0).params, E.stock_params(8))
        self.assertEqual(d.modes[0].speaker, 'Wanda')
        d.reset_mode(0)
        self.assertEqual(d.mode(0).params, E.stock_params(0))
        self.assertEqual(d.modes[0].speaker, 'Peter')
        self.assertFalse(d.modified)

    def test_whisper_patch(self):
        # round 4: a whispering mode is written with its aspiration negated and the frame builder patched
        d = self.load()
        self.assertEqual([m.whisper for m in d.modes], [False] * 10)
        d.set_params(9, {'voice_gain': 0, 'jitter': 0, 'shimmer': 0, 'aspiration': 20})
        d.set_whisper(9)
        self.assertIn('slot 9 whisper: False -> True', d.changes())
        self.assertIn('slot 9 whispers (frame builder patched)', d.differs_from_stock())
        self.assertTrue(d.describe()['whisper_patch'])
        data = d.to_bytes()
        off = d._off                                          # file offset of a VA
        row12 = E.ROW_TABLE + E.ROW_STRIDE * 9 + 4 * 12
        self.assertEqual(struct.unpack_from('<i', data, off(row12))[0], -20)
        self.assertEqual(data[off(E.WHISPER_BLOCK):off(E.WHISPER_BLOCK) + 41], E._WHISPER_CODE)
        for va, old, new in E.WHISPER_READS:
            self.assertEqual(data[off(va):off(va) + 4], new)
        # only the block, the four reads, slot 9's numbers and the PE checksum differ from the stock file
        allowed = set(range(off(E.WHISPER_BLOCK), off(E.WHISPER_BLOCK) + 41))
        for va, _, _ in E.WHISPER_READS:
            allowed |= set(range(off(va), off(va) + 4))
        for p in E.PARAMS:
            va = E.ROW_TABLE + E.ROW_STRIDE * 9 + 4 * p.index if p.where == 'row' else p.va + 4 * 9
            allowed |= set(range(off(va), off(va) + 4))
        pe_off = struct.unpack_from('<I', self.data, 0x3c)[0]
        allowed |= set(range(pe_off + 88, pe_off + 92))
        diff = [i for i in range(len(data)) if data[i] != self.data[i]]
        self.assertTrue(diff and set(diff) <= allowed, [hex(i) for i in diff if i not in allowed][:5])
        back = E.TruVoiceDLL(data, os.path.join(self.tmp, 'w.dll'))
        self.assertEqual([m.whisper for m in back.modes], [False] * 9 + [True])
        self.assertEqual(back.modes[9].params['aspiration'], 20)
        self.assertEqual([m.params for m in back.modes[:9]], [E.stock_params(i) for i in range(9)])
        # switched off again: the stock code and the plain aspiration come back
        back.set_whisper(9, False)
        plain = back.to_bytes()
        self.assertEqual(plain[off(E.WHISPER_BLOCK):off(E.WHISPER_BLOCK) + 41], E._WHISPER_STOCK)
        self.assertEqual(struct.unpack_from('<i', plain, off(row12))[0], 20)
        self.assertFalse(any(m.whisper for m in E.TruVoiceDLL(plain).modes))
        # copy / reset carry the flag; a whisper needs a level of at least 1
        d.copy_mode(9, 3)
        self.assertTrue(d.modes[3].whisper)
        d.reset_mode(3)
        self.assertFalse(d.modes[3].whisper)
        d.set_param(9, 'aspiration', 0)
        self.assertTrue(any('whisper level' in p for p in d.validate()))
        self.assertRaises(ValidationError, d.to_bytes)
        # a frame builder that is neither stock nor the patch is refused
        bad = bytearray(data)
        bad[off(E.WHISPER_BLOCK) + 10] ^= 0x01
        with self.assertRaises(FormatError):
            E.TruVoiceDLL(bytes(bad))

    def test_unknown_build_is_refused(self):
        b = bytearray(self.data)
        off = 0x400 + (0x10037194 - 0x10001000)           # displacement of the speaker-row table reference
        b[off] ^= 0x40
        with self.assertRaises(FormatError):
            E.TruVoiceDLL(bytes(b))
        with self.assertRaises(FormatError):
            E.TruVoiceDLL(b'MZ' + b'\0' * 100)

    def test_save_refuses_source_and_system_folders(self):
        src = os.path.join(self.tmp, 'src.dll')
        shutil.copyfile(self.path, src)
        d = E.TruVoiceDLL.load(src)
        d.set_param(0, 'jitter', 3)
        with self.assertRaises(VoiceForgeError):
            d.save(src)
        if os.name == 'nt' and os.environ.get('WINDIR'):
            with self.assertRaises(VoiceForgeError):
                d.save(os.path.join(os.environ['WINDIR'], 'lhsp', 'tv', 'vf_should_not_exist.dll'))
            self.assertFalse(os.path.exists(os.path.join(os.environ['WINDIR'], 'lhsp', 'tv', 'vf_should_not_exist.dll')))

    def test_describe_is_json(self):
        import json
        d = self.load()
        doc = json.loads(json.dumps(d.describe()))
        self.assertEqual(len(doc['modes']), 10)
        self.assertEqual(len(doc['params']), len(E.PARAMS))
        self.assertTrue(all({'key', 'min', 'max', 'unit', 'help'} <= set(p) for p in doc['params']))


class ParamSpecTest(unittest.TestCase):
    def test_specs_cover_stock_values(self):
        for i in range(10):
            st = E.stock_params(i)
            for p in E.PARAMS:
                self.assertTrue(p.lo <= st[p.key] <= p.hi, (i, p.key, st[p.key]))
        self.assertEqual(len(set(E.PARAM_KEYS)), len(E.PARAMS))
        self.assertEqual(sorted(p.index for p in E.PARAMS if p.where == 'row'), list(range(15)))

    def test_guid_helpers(self):
        self.assertEqual(E.mode_guid(E.ENGINE_CLSID, 9), '{CA141FD0-AC7F-11D1-97A3-006008273009}')
        g = E.new_engine_clsid()
        self.assertTrue(g.startswith('{') and g.endswith('FF}'))
        self.assertNotEqual(g, E.new_engine_clsid())

    def test_slot0_limits_are_documented(self):
        self.assertEqual(set(E.SLOT0_IGNORED), {'fric_scale', 'fric_fmax'})
        for k in E.SLOT0_IGNORED:
            self.assertIn('slot 0', E.param_spec(k).help.lower())


class EngineValueTest(unittest.TestCase):
    """render.engine_value: how pitch / speed arguments become engine values (no engine needed)."""

    def test_ints_and_large_floats_are_absolute(self):
        import numpy as np
        from voiceforge.tv.render import PITCH_RANGE, SPEED_RANGE, engine_value
        self.assertEqual(engine_value('pitch', 150, 85, PITCH_RANGE, 'Hz'), 150)
        self.assertEqual(engine_value('pitch', 150.0, 85, PITCH_RANGE, 'Hz'), 150)         # not 85 x 150
        self.assertEqual(engine_value('pitch', np.float64(150.0), 85, PITCH_RANGE, 'Hz'), 150)
        self.assertEqual(engine_value('pitch', np.int64(120), 85, PITCH_RANGE, 'Hz'), 120)
        self.assertEqual(engine_value('speed', 180.0, 150, SPEED_RANGE, 'words/min'), 180)

    def test_small_floats_are_factors(self):
        import numpy as np
        from voiceforge.tv.render import PITCH_RANGE, SPEED_RANGE, engine_value
        self.assertEqual(engine_value('pitch', 1.25, 100, PITCH_RANGE, 'Hz'), 125)
        self.assertEqual(engine_value('pitch', np.float32(2.0), 85, PITCH_RANGE, 'Hz'), 170)
        self.assertEqual(engine_value('speed', 0.8, 150, SPEED_RANGE, 'words/min'), 120)

    def test_errors_name_the_rule(self):
        from voiceforge.tv.render import PITCH_RANGE, engine_value
        with self.assertRaises(ValueError) as cm:
            engine_value('pitch', 6.0, 85, PITCH_RANGE, 'Hz')
        self.assertIn('factor', str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            engine_value('pitch', 30, 85, PITCH_RANGE, 'Hz')
        self.assertIn('50..400', str(cm.exception))
        for bad in (True, '150', None):
            with self.assertRaises(ValueError):
                engine_value('pitch', bad, 85, PITCH_RANGE, 'Hz')

    def test_unlisted_mode_is_refused_before_rendering(self):
        from voiceforge.tv.render import _mode_guid
        if not tv.stock_dll():
            self.skipTest('stock tv_enua.dll not available')
        d = E.TruVoiceDLL.load(tv.stock_dll())
        d.new_identity()
        d.set_mode_count(1)
        self.assertEqual(_mode_guid(d, 0)[1], 0)
        for bad in (3, 'Adult Male #4', E.mode_guid(d.engine_clsid, 3)):
            with self.assertRaises(ValueError):
                _mode_guid(d, bad)


if __name__ == '__main__':
    unittest.main()
