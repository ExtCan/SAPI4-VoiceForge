"""Tests for voiceforge.ms.voice.MSVoice.

Includes the REAL-ENGINE acceptance: clones of Sam, Mary and Mike (new GUID, new name, every
stream re-serialised by VoiceForge and the compound file written by voiceforge.cfb) are loaded by
the original msttssyn.dll through tools/sapi4render (``--voice-file``; no registry, no install) and
must render PCM identical to the stock voices; the clones' variants must be listed and render
identically to the stock variants. Set VOICEFORGE_FAST=1 to skip the engine tests."""
import copy
import json
import os
import subprocess
import tempfile
import unittest

import numpy as np

from voiceforge import cfb, paths, wavio
from voiceforge.errors import FormatError, ValidationError
from voiceforge.ms import MSVoice, header as H, load_project, save_project
from voiceforge.ms import inventory as I

VOICES = ('sam', 'mary', 'mike')
TEXT = 'Hello, I am a cloned voice. The quick brown fox jumps over the lazy dog, 42 times!'
_CACHE = {}


def stock(v):
    if v not in _CACHE:
        try:
            _CACHE[v] = MSVoice.stock(v)
        except (FileNotFoundError, KeyError):
            raise unittest.SkipTest('stock MS voices not found (set VOICEFORGE_PACK)')
    return copy.deepcopy(_CACHE[v])


def stock_file(v, cfg=False):
    """The path of a stock voice's .vce (or .cfg); skips the test where the stock voices are missing (CI)."""
    try:
        return paths.stock_ms_cfg(v) if cfg else paths.stock_ms_voice(v)
    except (FileNotFoundError, KeyError):
        raise unittest.SkipTest('stock MS voices not found (set VOICEFORGE_PACK)')


def original_streams(v):
    return (cfb.CompoundFile.open(paths.stock_ms_voice(v)).streams(),
            cfb.CompoundFile.open(paths.stock_ms_cfg(v)).streams())


def errors(msgs):
    return [m for m in msgs if m.startswith('error')]


class TestLoadAndStreams(unittest.TestCase):
    def test_not_a_voice_message(self):
        """A file that is no compound file says it is not a SAPI 4 voice (not only 'bad signature')."""
        d = tempfile.mkdtemp(prefix='vf_notvoice_')
        try:
            p = os.path.join(d, 'not_a_voice.vce')
            with open(p, 'wb') as f:
                f.write(b'plain text, not a voice ' * 40)
            with self.assertRaisesRegex(FormatError, r'not_a_voice\.vce is not a Microsoft SAPI 4 voice file'):
                MSVoice.load(p)
        finally:
            import shutil
            shutil.rmtree(d, ignore_errors=True)

    def test_streams_identical(self):
        """Acceptance 1: every stream re-serialised from the object model equals the original."""
        for v in VOICES:
            voice = stock(v)
            vce, cfg = original_streams(v)
            s = voice.streams()
            self.assertEqual(list(s), list(vce), v)
            for name in vce:
                self.assertEqual(s[name], vce[name], (v, name))
            c = voice.cfg_streams()
            self.assertEqual(list(c), list(cfg))
            self.assertEqual(c, cfg, v)
            self.assertEqual(cfb.CompoundFile.open(voice.to_vce_bytes()).streams(), vce)
            self.assertEqual(cfb.CompoundFile.open(voice.to_cfg_bytes()).streams(), cfg)
            self.assertEqual(voice.extra_streams, {})          # nothing passed through raw

    def test_model_contents(self):
        sam, mary = stock('sam'), stock('mary')
        self.assertEqual((sam.name, sam.guid, sam.gender, sam.base_pitch_hz, sam.base_speed_wpm),
                         ('Sam', '{C5C35D60-DA44-11D1-B1F1-0000F803E456}', 'male', 100, 150))
        self.assertIsNotNone(sam.altunits)
        self.assertIsNone(mary.altunits)
        self.assertEqual(len(mary.variants), 7)
        self.assertEqual(len(sam.variants), 1)
        self.assertEqual(sam.variants[0]['new_mode_guid'], H.NULL_GUID)
        self.assertEqual(len(mary.phone_names()), 58)
        self.assertEqual(mary.cfg_header['mode_name'], 'Female')

    def test_stock_validate_clean(self):
        for v in VOICES:
            self.assertEqual(stock(v).validate(), [], v)

    def test_describe(self):
        d = stock('mary').describe()
        json.dumps(d)
        self.assertEqual((d['name'], d['units'], d['senones'], len(d['variants'])), ('Mary', 3333, 3333, 7))
        self.assertEqual(d['variants'][2]['name'], 'Mary in Hall')
        self.assertEqual(d['variants'][2]['effects'][0][:8], 'reverb 3')

    def test_cfg_options(self):
        v = MSVoice.load(stock_file('mike'), cfg=None)
        self.assertEqual(v.variants, [])
        self.assertIsNone(v.to_cfg_bytes())
        v = MSVoice.load(stock_file('mike'), cfg=stock_file('mary', cfg=True))
        self.assertEqual(len(v.variants), 7)
        self.assertTrue(any('does not match' in e for e in errors(v.validate())))

    def test_not_a_voice(self):
        with self.assertRaises(FormatError):
            MSVoice.from_streams({'VcHeader': b'\0' * 2296})
        with self.assertRaises(FormatError):
            MSVoice.load(stock_file('mary', cfg=True))


class TestIdentityAndClone(unittest.TestCase):
    def test_properties_sync_cfg_header(self):
        v = stock('mary')
        v.base_pitch_hz = 200
        v.gender = 'male'
        v.speaker = 'Carla'
        v.name = 'Carla'
        self.assertEqual((v.header['base_pitch_hz'], v.header['gender']), (200, 2))
        self.assertEqual(v.cfg_header['base_pitch_hz'], 200)          # inherited defaults follow
        self.assertEqual(v.cfg_header['speaker'], 'Carla')
        self.assertEqual(v.cfg_header['mode_name'], 'Female')         # differed before: untouched
        sam = stock('sam')
        sam.base_pitch_hz = 90
        self.assertEqual(sam.cfg_header['base_pitch_hz'], 113)        # sam.cfg carries Mike's header
        v.guid = '{12345678-1234-1234-1234-1234567890AB}'
        self.assertEqual(v.header['mode_guid'], '12345678-1234-1234-1234-1234567890ab')
        with self.assertRaises(FormatError):
            v.guid = 'nope'

    def test_clone(self):
        mary = stock('mary')
        c = mary.clone(name='Carla')
        self.assertNotEqual(c.guid, mary.guid)
        self.assertEqual(c.name, 'Carla')
        self.assertEqual(c.preference, 0)
        self.assertEqual(mary.name, 'Mary')                          # deep copy
        self.assertEqual([v['mode_name'] for v in c.variants],
                         ['Carla Whisper', 'Carla in Space', 'Carla in Hall', 'Carla in Stadium',
                          'Carla RoboSoft Six', 'Carla RoboSoft Five', 'Carla RoboSoft Four'])
        g = c.header['mode_guid']
        self.assertTrue(all(v['mode_guid'] == g for v in c.variants))
        news = {v['new_mode_guid'] for v in c.variants}
        self.assertEqual(len(news), 7)
        self.assertFalse(news & {v['new_mode_guid'] for v in mary.variants})
        self.assertEqual(c.validate(), [])
        self.assertEqual(c.cfg_header['mode_guid'], g)
        sam = stock('sam').clone(name='Samuel')
        self.assertEqual(sam.variants[0]['new_mode_guid'], H.NULL_GUID)  # hidden stays hidden
        self.assertEqual(sam.variants[0]['mode_name'], 'Samuel Whisper')
        self.assertEqual(sam.validate(), [])
        same = stock('mike').clone(new_guid=False)
        self.assertEqual(same.guid, stock('mike').guid)

    def test_variants_api(self):
        v = stock('mike').clone(name='Bob')
        d = v.add_variant('Bob Deep', [H.effect('reverb', preset=3)], base_pitch_hz=80)
        self.assertIs(v.variant('Bob Deep'), d)
        self.assertIs(v.variant('{%s}' % d['new_mode_guid'].upper()), d)
        with self.assertRaises(KeyError):
            v.variant('nope')
        e = v.add_variant('Bob Echo', [H.effect('reverb', preset=6)], chr_tag='\\Chr="Echo"\\', hidden=True,
                          embedded=True)
        self.assertEqual(e['new_mode_guid'], H.NULL_GUID)
        s = v.streams()
        self.assertIn('CFG1', s)
        self.assertEqual(H.parse_vcheader(s['VcHeader'])['num_cfg'], 1)
        self.assertEqual(H.parse_vcheader(v.cfg_streams()['VcHeader'])['num_cfg'], 8)
        back = MSVoice.from_streams(s, v.cfg_streams())
        self.assertEqual(back.embedded_variants[0]['mode_name'], 'Bob Echo')
        self.assertEqual(back.streams(), s)
        self.assertEqual(v.validate(), [])


class TestUnits(unittest.TestCase):
    def test_unit_helpers(self):
        v = stock('sam')
        u = v.unit_for('T', 'AA1', 'SIL', 'e')
        ph = v.unit_phone(u)
        self.assertEqual(ph[0], 'T')
        self.assertEqual(v.unit_label(u), 'T[%d]' % (ph[1] + 1))
        self.assertEqual(v.senone_of(u).phone, 'T')
        self.assertEqual(v.unit_label(0), 'SIL')
        self.assertEqual(v.unit_label(3335), 'AW1@alt1')                # EH0 substituted by AW1
        self.assertEqual(v.unit_label(3364), 'L@alt2')                  # the 'Merlin' entry
        self.assertEqual(v.unit_for('AY0', 'B', 'T'), v.unit_for('AY1', 'B', 'T'))   # engine rewrite
        self.assertEqual(v.unit_for('SIL', 'B', 'T'), 0)
        segs = v.phones_to_units('# SIL # M ER1 L IH0 N # SIL'.split())
        self.assertEqual([s['unit'] for s in segs][2:5], [3363, 3364, 3365])
        with self.assertRaises(KeyError):
            v.unit_label(99999)

    def test_phones(self):
        self.assertEqual(stock('sam').phone_names()[:3], ['+NOISE+', 'B', 'CH'])


class TestValidationCatches(unittest.TestCase):
    """Acceptance 4: a deliberately broken voice for every class of engine constraint."""

    @classmethod
    def setUpClass(cls):
        cls.base = stock('mike').clone(name='Broken')

    def voice(self):
        return copy.deepcopy(self.base)

    def assertCatches(self, v, needle):
        errs = errors(v.validate())
        self.assertTrue(any(needle in e for e in errs), (needle, errs[:6]))
        with self.assertRaises(ValidationError):
            v.check()

    def test_baseline_clean(self):
        self.assertEqual(self.voice().validate(), [])

    def test_unit_count_mismatch(self):
        v = self.voice()
        v.inventory.units = v.inventory.units[:3000]
        self.assertCatches(v, 'Inventory has only 2999')

    def test_senone_count_mismatch(self):
        v = self.voice()
        del v.senones.records[100]
        self.assertCatches(v, 'Senone has 3332 records')

    def test_leaf_count_mismatch(self):
        v = self.voice()
        p = v.phones.index('K')
        leaf = next(n for n in v.trees.trees[p][0].nodes if n.is_leaf)
        leaf.no = v.trees.n_senones(p) + 2
        self.assertCatches(v, 'outside 0..')
        v = self.voice()
        v.trees.offsets[5:] = [o + 1 for o in v.trees.offsets[5:]]      # one senone more than leaves/records
        self.assertCatches(v, 'n_units 3333 != number of senones 3334')

    def test_treeless_non_sil_phone(self):
        v = self.voice()
        p = v.phones.index('ZH')
        k = v.trees.n_senones(p)
        v.trees.trees[p][0].nodes = []
        v.trees.offsets[p + 1:] = [o - k for o in v.trees.offsets[p + 1:]]
        v.trees.n_units -= k
        v.trees.hdr_0c -= k
        v.senones.records = [r for r in v.senones.records if r.phone != 'ZH']
        self.assertCatches(v, 'ZH has no tree')

    def test_missing_frontend_phone(self):
        v = self.voice()
        e = next(e for e in v.phones.entries if e.name == 'UH0')
        e.name = 'XX0'
        for r in v.senones.records:
            if r.phone == 'UH0':
                r.phone = 'XX0'
        self.assertCatches(v, 'can emit UH0')

    def test_unit_index_too_large(self):
        v = self.voice()
        u = v.inventory.unit(1)
        v.inventory.units = v.inventory.units + [u] * (I.MAX_UNITS - v.inventory.n_units + 1)
        self.assertCatches(v, 'signed 16-bit')

    def test_lsf_out_of_range(self):
        v = self.voice()
        v.inventory.lsf_cb[3].data[10, 0] = 0.55
        self.assertCatches(v, '(0, 0.5)')

    def test_unvoiced_too_long(self):
        v = self.voice()
        u = next(x for x in v.inventory.units[1:] if np.any(x.period < 0))
        u.period[int(np.nonzero(u.period < 0)[0][0])] = -30000
        self.assertCatches(v, 'noise table')

    def test_header_rate_mismatch(self):
        v = self.voice()
        v.header.update(wfx_samples_per_sec=16000, wfx_avg_bytes_per_sec=32000)
        self.assertCatches(v, 'VcHeader sample rate 16000 != Inventory sample rate 22050')

    def test_null_and_duplicate_guids(self):
        v = self.voice()
        v.header['mode_guid'] = H.NULL_GUID
        self.assertCatches(v, 'NULL')
        v = self.voice()
        v.variants[3]['new_mode_guid'] = v.variants[1]['new_mode_guid']
        self.assertCatches(v, 'reuses the mode GUID')
        v = self.voice()
        v.variants[0]['new_mode_guid'] = v.header['mode_guid']
        self.assertCatches(v, 'equals its base GUID')

    def test_stock_guid_warning(self):
        v = self.voice()
        v.header['mode_guid'] = 'c77c5160-2867-11d0-847b-444553540000'
        self.assertTrue(any('stock mode' in m for m in v.validate()))
        self.assertEqual(stock('mike').validate(), [])

    def test_non_ansi_names(self):
        v = self.voice()
        v.name = 'Ωmega'
        self.assertCatches(v, 'ANSI')
        v = self.voice()
        v.variants[2]['mode_name'] = '小明'
        self.assertCatches(v, 'ANSI')

    def test_reverb_preset_out_of_range(self):
        v = self.voice()
        for p in (0, 8):
            v.variants[4]['effects'][0]['preset'] = p
            self.assertCatches(v, 'outside 1..7')

    def test_cfg_base_guid_mismatch(self):
        v = self.voice()
        v.variants[1]['mode_guid'] = H.new_guid()
        self.assertCatches(v, 'does not match the voice')

    def test_save_refuses_invalid(self):
        v = self.voice()
        v.variants[1]['mode_guid'] = H.new_guid()
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValidationError):
                v.save(os.path.join(td, 'x.vce'))
            self.assertEqual(os.listdir(td), [])

    # -- review findings (each crashed or hung the real engine, or our own code) ------------------
    def test_tree_cycle(self):
        v = self.voice()
        root = v.trees.trees[v.phones.index('AA1')][0].nodes[0]
        root.yes = root.no = 0
        self.assertCatches(v, 'cycle')
        with self.assertRaises(FormatError):                 # was: an endless loop
            v.unit_for('AA1', 'K', 'R')

    def test_senone_duration_bounds(self):
        for val, needle in ((-1.0, 'negative dur_mean'), (-50.0, 'negative dur_mean'),
                            (1e7, 'above 60000 ms')):
            v = self.voice()
            for r in v.senones.records:
                if r.phone == 'AA1':
                    r.dur_mean = val
            self.assertCatches(v, needle)
        v = self.voice()
        v.senones.records[5].dur_mean = 0.0                  # renders (segment skipped): a warning only
        self.assertEqual(errors(v.validate()), [])
        self.assertTrue(any('dur_mean 0 ms' in m for m in v.validate()))
        v = self.voice()
        v.senones.records[5].dur_mean = 3000.0               # long but sane
        self.assertEqual(errors(v.validate()), [])

    def test_shifted_offsets(self):
        """offsets[p] - nBase + local + 1 must stay inside 1..Inventory units (the engine crashed)."""
        v = self.voice()
        v.trees.offsets = [o + 200 for o in v.trees.offsets]
        self.assertCatches(v, 'past the last Inventory unit')
        v = self.voice()
        v.trees.offsets = [o - 20 for o in v.trees.offsets]
        self.assertCatches(v, 'units must be >= 1')

    def test_malformed_trees_reported_not_raised(self):
        v = self.voice()
        v.trees.offsets.pop()
        self.assertCatches(v, 'offsets for')
        v = self.voice()
        v.trees.offsets.pop()
        v.trees.ntrees.pop()
        v.trees.trees.pop()
        errs = errors(v.validate())                            # must not raise IndexError
        self.assertTrue(errs)

    def test_header_word_range(self):
        for field, val in (('base_pitch_hz', 70000), ('base_pitch_hz', 65536), ('base_speed_wpm', 65536),
                           ('age', -1), ('base_pitch_hz', 'abc')):
            v = self.voice()
            v.header[field] = val
            self.assertCatches(v, field)
            with self.assertRaises(FormatError):            # never written as 4464 / 0
                v.streams()
        v = self.voice()
        v.base_pitch_hz = 0xFFFF
        self.assertCatches(v, 'inherit')
        v = self.voice()
        v.preference = -1                                    # a signed WORD for the engine
        self.assertEqual(errors(v.validate()), [])
        self.assertEqual(H.parse_vcheader(v.streams()['VcHeader'])['preference'], 0xFFFF)
        v = self.voice()
        v.variants[1]['base_pitch_hz'] = 70000
        self.assertCatches(v, 'base_pitch_hz = 70000')
        v = self.voice()
        v.variants[1]['base_speed_wpm'] = 0
        self.assertCatches(v, 'base_speed_wpm 0')

    def test_voiced_period_too_long_for_whisper(self):
        v = self.voice()
        u = next(x for x in v.inventory.units[1:] if np.any(x.period > 0))
        u.period[int(np.nonzero(u.period > 0)[0][0])] = 30000
        self.assertCatches(v, 'voiced period >= the sample rate')


class TestSave(unittest.TestCase):
    def test_save_load(self):
        v = stock('mary').clone(name='Carla')
        with tempfile.TemporaryDirectory() as td:
            written = v.save(os.path.join(td, 'carla.vce'))
            self.assertEqual([os.path.basename(p) for p in written], ['carla.vce', 'carla.cfg'])
            back = MSVoice.load(written[0])
            self.assertEqual(back.streams(), v.streams())
            self.assertEqual(back.cfg_streams(), v.cfg_streams())
            self.assertEqual(back.source_path, written[0])
            v2 = stock('mike').clone(name='Solo')
            written = v2.save(os.path.join(td, 'solo.vce'), cfg_path=None)
            self.assertEqual(len(written), 1)
            self.assertFalse(os.path.exists(os.path.join(td, 'solo.cfg')))
            modes = H.simulate_enumeration(td)
            names = [m['info']['mode_name'] for m in modes if m['listed']]
            self.assertIn('Carla in Hall', names)
            self.assertIn('Solo', names)
            nested = v2.save(os.path.join(td, 'new', 'sub', 'solo2.vce'))       # folders are created
            self.assertTrue(os.path.isfile(nested[0]))
            v2.variants = []
            self.assertEqual(len(v2.save(os.path.join(td, 'solo3.vce'))), 1)          # no variants: no .cfg
            with self.assertRaises(ValidationError):
                v2.save(os.path.join(td, 'solo4.vce'), cfg_path=os.path.join(td, 'solo4.cfg'))
            self.assertFalse(os.path.exists(os.path.join(td, 'solo4.vce')))

    def test_removing_the_last_variant_removes_the_stale_cfg(self):
        """Review: the old same-stem .cfg survived, so the engine kept listing the removed variant."""
        with tempfile.TemporaryDirectory() as td:
            v = stock('mike').clone(name='Stale')
            v.variants = v.variants[:1]
            vce = os.path.join(td, 'stale.vce')
            self.assertEqual(len(v.save(vce)), 2)
            w = MSVoice.load(vce)
            self.assertEqual(len(w.variants), 1)
            w.variants = []
            self.assertEqual(w.save(vce), [vce])
            self.assertEqual(w.removed_paths, [os.path.join(td, 'stale.cfg')])
            self.assertEqual(sorted(os.listdir(td)), ['stale.vce'])
            self.assertEqual(MSVoice.load(vce).variants, [])
            self.assertEqual([m['info']['mode_name'] for m in H.simulate_enumeration(td) if m['listed']], ['Stale'])

            # a same-stem .cfg whose variants bind to another voice is not ours: kept
            other = stock('mary').clone(name='Other')
            other.save(os.path.join(td, 'other.vce'))
            os.replace(os.path.join(td, 'other.cfg'), os.path.join(td, 'stale.cfg'))
            w.save(vce)
            self.assertEqual(w.removed_paths, [])
            self.assertTrue(os.path.isfile(os.path.join(td, 'stale.cfg')))
            # cfg_path=None means "do not manage the .cfg": nothing is deleted either
            v.save(vce)                                          # stale.cfg is ours again
            w.save(vce, cfg_path=None)
            self.assertTrue(os.path.isfile(os.path.join(td, 'stale.cfg')))
            self.assertEqual(w.removed_paths, [])


# ------------------------------------------------------------------------------------------------
# real engine
# ------------------------------------------------------------------------------------------------
def _exe():
    if os.environ.get('VOICEFORGE_FAST'):
        raise unittest.SkipTest('VOICEFORGE_FAST=1: engine tests skipped')
    if os.name != 'nt':
        raise unittest.SkipTest('the original engines need Windows')
    exe = paths.tool_exe('sapi4render', build=False)
    if not exe or not paths.installed_ms_engine_dll():
        raise unittest.SkipTest('sapi4render.exe or the installed msttssyn.dll not available')
    return exe


def _run(exe, *args):
    r = subprocess.run([exe] + list(args), capture_output=True, text=True, timeout=180)
    if r.returncode:
        raise AssertionError('sapi4render %s failed: %s %s' % (' '.join(args[:1]), r.stdout[-400:], r.stderr[-400:]))
    return r.stdout


def _render(exe, out, voice_file, voice=None, text=TEXT):
    args = ['render', '--voice-file', voice_file, '--text', text, '--out', out]
    if voice:
        args += ['--voice', voice]
    _run(exe, *args)
    pcm, rate = wavio.read_wav(out, dtype=np.int16)
    return pcm, rate


def _modes(exe, voice_file):
    return [(m['szModeName'], m['gModeID']) for m in json.loads(_run(exe, 'list', '--voice-file', voice_file, '--json'))['modes']]


class TestRealEngine(unittest.TestCase):
    """Acceptance 3 (slow: about 40 engine runs)."""

    @classmethod
    def setUpClass(cls):
        cls.exe = _exe()
        cls.tmp = tempfile.TemporaryDirectory(prefix='vf_b1_engine_')

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def assertSamePCM(self, a, b, what):
        (pa, ra), (pb, rb) = a, b
        self.assertEqual(ra, rb, what)
        self.assertGreater(len(pa), 22050, what)
        self.assertEqual(len(pa), len(pb), what)
        self.assertTrue(np.array_equal(pa, pb), what + ': PCM differs')

    def clone_dir(self, v, name):
        d = os.path.join(self.tmp.name, v)
        os.makedirs(d, exist_ok=True)
        return d

    def test_clones_render_identically(self):
        for v, nm in (('sam', 'Sam'), ('mary', 'Mary'), ('mike', 'Mike')):
            src = stock(v)
            clone = src.clone(name='VF %s Clone' % nm)
            d = self.clone_dir(v, clone.name)
            written = clone.save(os.path.join(d, 'vf_%s.vce' % v))
            a = _render(self.exe, os.path.join(d, 'stock.wav'), paths.stock_ms_voice(v))
            b = _render(self.exe, os.path.join(d, 'clone.wav'), written[0])
            self.assertSamePCM(a, b, v)
            modes = _modes(self.exe, written[0])
            self.assertIn((clone.name, clone.guid), modes)
            self.assertNotIn(src.guid, [g for _, g in modes])
            for sv, cv in zip(src.variants, clone.variants):
                if sv['new_mode_guid'] == H.NULL_GUID:
                    self.assertNotIn(cv['mode_name'], [n for n, _ in modes])
                    continue
                cg = '{%s}' % cv['new_mode_guid'].upper()
                self.assertIn((cv['mode_name'], cg), modes)
                if v == 'mary' or sv['mode_name'] in ('Male Whisper', 'RoboSoft One', 'Mike in Hall'):
                    a = _render(self.exe, os.path.join(d, 's_var.wav'), paths.stock_ms_voice(v),
                                '{%s}' % sv['new_mode_guid'].upper())
                    b = _render(self.exe, os.path.join(d, 'c_var.wav'), written[0], cg)
                    self.assertSamePCM(a, b, '%s variant %s' % (v, sv['mode_name']))

    def test_hidden_whisper_tag(self):
        """Sam's NULL-GUID 'Sam Whisper' still works through \\Chr="Whisper"\\ on the clone."""
        clone = stock('sam').clone(name='VF Sam Whisper Test')
        d = self.clone_dir('sam_whisper', clone.name)
        written = clone.save(os.path.join(d, 'vf_samw.vce'))
        text = '\\Chr="Whisper"\\ Hello there, can you hear me?'
        a = _render(self.exe, os.path.join(d, 'stock.wav'), paths.stock_ms_voice('sam'), text=text)
        b = _render(self.exe, os.path.join(d, 'clone.wav'), written[0], text=text)
        self.assertSamePCM(a, b, 'Sam whisper')
        n = _render(self.exe, os.path.join(d, 'plain.wav'), written[0], text='Hello there, can you hear me?')
        self.assertFalse(len(n[0]) == len(b[0]) and np.array_equal(n[0], b[0]), 'the whisper tag had no effect')

    def test_project_round_trip_renders_identically(self):
        clone = stock('mike').clone(name='VF Mike Project')
        d = self.clone_dir('mike_project', clone.name)
        proj = save_project(clone, os.path.join(d, 'mike.vfvoice'))
        back = load_project(proj)
        written = back.save(os.path.join(d, 'vf_mike_proj.vce'))
        a = _render(self.exe, os.path.join(d, 'stock.wav'), paths.stock_ms_voice('mike'))
        b = _render(self.exe, os.path.join(d, 'proj.wav'), written[0])
        self.assertSamePCM(a, b, 'project-built Mike')
        self.assertIn((clone.name, clone.guid), _modes(self.exe, written[0]))


if __name__ == '__main__':
    unittest.main()
