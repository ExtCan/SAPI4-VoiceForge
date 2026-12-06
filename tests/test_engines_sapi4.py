"""Tests for voiceforge.engines.sapi4 (bridge to sapi4render.exe and the original SAPI 4 engines).

The parsing tests run everywhere. The engine tests need Windows, sapi4render.exe and the pack's
msttssyn.dll; the slow bit-exactness tests (engine segment dump re-rendered by the Python back end)
are skipped with VOICEFORGE_FAST=1.
"""
import importlib.util
import os
import shutil
import struct
import tempfile
import unittest
import wave
from unittest import mock

import numpy as np

from voiceforge import paths
from voiceforge.engines import sapi4
from voiceforge.errors import EngineError

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
HELLO_PHONES = ['SIL', 'HH', 'EH0', 'L', 'OW1', 'W', 'ER1', 'L', 'D', 'SIL', 'SIL']


def _engine_ok() -> bool:
    return os.name == 'nt' and sapi4.available() and bool(paths.stock_ms_voice_dirs())


def _seg_raw(name, unit, dur, t, f0, amp):
    raw = bytearray(0x50)
    raw[:len(name)] = name.encode('ascii')
    struct.pack_into('<h', raw, 0x10, unit)
    struct.pack_into('<fi', raw, 0x14, dur, len(t))
    struct.pack_into('<%df' % len(t), raw, 0x1c, *t)
    struct.pack_into('<%dh' % len(f0), raw, 0x30, *f0)
    struct.pack_into('<%df' % len(amp), raw, 0x3c, *amp)
    return bytes(raw)


def _backend():
    """The verified research back end research/ms_dsp/synth.py (loaded by path for this test only;
    the package itself never imports research/), or None."""
    path = os.path.join(paths.VOICEFORGE_DIR, 'research', 'ms_dsp', 'synth.py')
    if not os.path.isfile(path):
        return None
    import sys
    sys.path.insert(0, os.path.dirname(path))          # synth.py imports its sibling srfft.py
    try:
        spec = importlib.util.spec_from_file_location('_vf_research_synth', path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        sys.path.remove(os.path.dirname(path))
    return mod


class TestParsing(unittest.TestCase):
    """Result parsing (no engine needed)."""

    def test_attr_arg(self):
        self.assertEqual(sapi4._attr_arg(150), '150')
        self.assertEqual(sapi4._attr_arg('x0.8'), 'x0.8')
        self.assertEqual(sapi4._attr_arg(1.25), 'x1.25')
        self.assertEqual(sapi4._attr_arg(0.5, volume=True), str(0x8000 | (0x8000 << 16)))
        self.assertEqual(sapi4._attr_arg(1.0, volume=True), str(0xFFFFFFFF))
        with self.assertRaises(ValueError):
            sapi4._attr_arg(True)

    def _dump(self):
        segs = [_seg_raw('SIL', 0, 0.015, [0.0, 1.0], [110, 110], [110.0, 110.0]),
                _seg_raw('HH', 263, 0.0844981074, [0.0, 1.0], [92, 92], [1.02942443, 1.02942443])]
        return {'format': 'voiceforge.segments/1', 'instrumented': True, 'sample_rate': 22050, 'consistent': True,
                'cfg_events': [{'before_segment': 0, 'index': 3}], 'mode': {'szModeName': 'Sam'}, 'text': 'Hi',
                'utterances': [{'index': 0, 'records': [{'name': '#'}, {'name': 'HH', 'd': 1.0}]}],
                'segments': [{'i': 0, 'raw': segs[0].hex(), 'offset': 0, 'out_samples': 330, 'utt': 0, 'word': 0, 'pos': 0},
                             {'i': 1, 'raw': segs[1].hex(), 'offset': 330, 'out_samples': 1922, 'utt': 0, 'word': 1, 'pos': 0,
                              'rec': {'name': 'HH', 'd': 1.0}}]}

    def test_parse_segment_dump(self):
        d = sapi4.parse_segment_dump(self._dump())
        self.assertEqual(d.phones(), ['SIL', 'HH'])
        hh = d.segments[1]
        self.assertEqual((hh.unit, hh.f0, hh.offset, hh.end), (263, [92, 92], 330, 2252))
        self.assertEqual(hh.dur, float(np.float32(0.0844981074)))      # exact float32 from the raw record
        self.assertEqual(hh.amp[0], float(np.float32(1.02942443)))
        self.assertEqual(d.cfg_events[0].index, 3)
        self.assertEqual(d.utterances[0][1]['name'], 'HH')

    def test_parse_segment_dump_rejects(self):
        bad = self._dump()
        bad['format'] = 'x'
        with self.assertRaises(EngineError):
            sapi4.parse_segment_dump(bad)
        bad = self._dump()
        bad['instrumented'] = False
        bad['error'] = 'unexpected code'
        with self.assertRaisesRegex(EngineError, 'unexpected code'):
            sapi4.parse_segment_dump(bad)

    def test_phone_timings_join_visual(self):
        ev = {'wave': {'format': {'nBlockAlign': 2, 'nSamplesPerSec': 22050}, 'data_bytes': 2252 * 2},
              'events': [{'type': 'Visual', 'seq': 1, 'stream_pos': 0, 'ipa': {'ch': ''}, 'engine': {'ch': ' '}, 'mouth': None},
                         {'type': 'Visual', 'seq': 2, 'stream_pos': 660, 'ipa': {'ch': 'h'}, 'engine': {'ch': 'H'}, 'mouth': {'jaw': 1}},
                         {'type': 'WordPosition', 'stream_pos': 660, 'word': 'Hi', 'char_offset': 0}]}
        r = sapi4.RenderResult(np.zeros(2252, np.int16), 22050, ev, sapi4.parse_segment_dump(self._dump()))
        pt = sapi4.phone_timings(r)
        self.assertEqual([(p['name'], p['start'], p['end']) for p in pt], [('SIL', 0, 330), ('HH', 330, 2252)])
        self.assertEqual(pt[1]['engine_char'], 'H')
        self.assertAlmostEqual(pt[1]['dur_s'], 1922 / 22050)
        r.segments = None
        self.assertEqual([p['name'] for p in sapi4.phone_timings(r)], [' ', 'H'])
        self.assertEqual(sapi4.word_timings(r), [{'word': 'Hi', 'char_offset': 0, 'sample': 330, 'time_s': 330 / 22050}])

    def test_read_wav_8_and_16_bit(self):
        with tempfile.TemporaryDirectory() as d:
            for sw, data, want in ((2, struct.pack('<3h', 1, -2, 300), [1, -2, 300]), (1, bytes([128, 129, 0]), [0, 256, -32768])):
                p = os.path.join(d, 'x%d.wav' % sw)
                with wave.open(p, 'wb') as w:
                    w.setnchannels(1)
                    w.setsampwidth(sw)
                    w.setframerate(11025)
                    w.writeframes(data)
                rate, a = sapi4.read_wav(p)
                self.assertEqual((rate, a.dtype, a.tolist()), (11025, np.int16, want))
            with self.assertRaises(EngineError):
                sapi4.read_wav(os.path.join(d, 'missing.wav'))

    def test_lh_overlay_mismatch_warns(self):
        """An lh_voice_dll overlay that maps a German voice CLSID to an English voice DLL renders
        garbled speech: render() logs a warning (checked without running the engine)."""
        try:
            eng = paths.lh_voice_dlls().get('eng', {}).get('male') if paths.extracted_root() else None
        except (OSError, ValueError):
            eng = None
        if not eng:
            self.skipTest('needs the unpacked L&H English pack')
        ged_male, eng_male = '{3A1FB761-A92B-11D1-B17B-0020AFED142E}', '{227A0E41-A92A-11D1-B17B-0020AFED142E}'
        with self.assertLogs('voiceforge.engines.sapi4', 'WARNING') as cm:
            sapi4._warn_lh_overlay_mismatch(ged_male, eng)
        self.assertIn('German', cm.output[0])
        self.assertIn('garbled', cm.output[0])
        with mock.patch.object(sapi4.log, 'warning') as w:
            sapi4._warn_lh_overlay_mismatch(eng_male, eng)              # the DLL's own voice
            sapi4._warn_lh_overlay_mismatch('{00000000-0000-0000-0000-000000000001}', eng)   # unknown CLSID
        w.assert_not_called()


NON_ANSI = 'Uni \U0001F3B5 \u58f0 folder'          # an emoji is in no ANSI code page


def _no_short_names(p):
    """Stand-in for paths.short_path on a volume that keeps no 8.3 names."""
    return p


class TestAnsiPaths(unittest.TestCase):
    """The bridge on paths the ANSI code page cannot represent (no engine needed)."""

    def test_crash_status_is_named(self):
        self.assertIn('stack overflow', sapi4._rc_meaning(3221225725))       # 0xC00000FD as Python reports it
        self.assertIn('stack overflow', sapi4._rc_meaning(-1073741571))      # the same as a signed int
        self.assertEqual(sapi4._rc_meaning(3), sapi4._RC_MEANING[3])
        self.assertEqual(sapi4._rc_meaning(77), 'crash?')
        self.assertIn('stack overflow', str(sapi4._fail('list', 3221225725, '', '')))

    @unittest.skipUnless(os.name == 'nt', 'Windows only')
    def test_require_exe_explains_a_non_ansi_bridge(self):
        bad = os.path.join('C:\\', NON_ANSI, 'sapi4render.exe')
        with mock.patch.object(sapi4, 'exe_path', return_value=bad):
            with self.assertRaisesRegex(EngineError, 'ANSI code page.*VOICEFORGE_WORK'):
                sapi4._require_exe()

    @unittest.skipUnless(os.name == 'nt', 'Windows only')
    def test_ansi_dir_message(self):
        bad = os.path.join(tempfile.gettempdir(), NON_ANSI)
        with mock.patch.object(paths, 'short_path', _no_short_names):
            with self.assertRaisesRegex(EngineError, 'ANSI code page .*8.3'):
                sapi4._ansi_dir(bad)

    @unittest.skipUnless(bool(paths.stock_ms_voice_dirs()), 'needs the unpacked pack')
    def test_unchanged_source(self):
        from voiceforge.ms.voice import MSVoice
        sam = paths.stock_ms_voice('sam')
        v = MSVoice.load(sam)
        self.assertEqual(os.path.normcase(sapi4._unchanged_source(v)), os.path.normcase(os.path.abspath(sam)))
        self.assertIsNone(sapi4._unchanged_source(v.clone(name='VF Changed')))
        self.assertIsNone(sapi4._unchanged_source(MSVoice.load(sam, cfg=None)), 'the .cfg on disk differs')
        tmp = tempfile.mkdtemp(prefix='vf_src_')
        self.addCleanup(shutil.rmtree, tmp, True)
        shutil.copy2(sam, os.path.join(tmp, 'sam.vce'))
        shutil.copy2(os.path.splitext(sam)[0] + '.cfg', os.path.join(tmp, 'sam.cfg'))
        alone = MSVoice.load(os.path.join(tmp, 'sam.vce'))
        self.assertIsNotNone(sapi4._unchanged_source(alone))
        shutil.copy2(paths.stock_ms_voice('mike'), os.path.join(tmp, 'male.vce'))
        self.assertIsNone(sapi4._unchanged_source(alone), 'another voice in the folder: the engine would see it too')


@unittest.skipUnless(_engine_ok(), 'needs Windows, sapi4render.exe and the unpacked pack')
class TestEngine(unittest.TestCase):
    """Renders with the real msttssyn.dll (from the pack; nothing is installed or registered)."""

    @classmethod
    def setUpClass(cls):
        cls.dirs = paths.stock_ms_voice_dirs()
        cls.sam = paths.stock_ms_voice('sam')

    def test_list_modes_engine_dll(self):
        modes = sapi4.list_modes(engine_dll=os.path.join(self.dirs['sam'], 'msttssyn.dll'))
        self.assertEqual([m['name'] for m in modes], ['Sam'])
        self.assertEqual(modes[0]['guid'], '{C5C35D60-DA44-11D1-B1F1-0000F803E456}')
        self.assertEqual(modes[0]['engine'], 'microsoft')
        mary = sapi4.list_modes(voice_dir=self.dirs['mary'])
        self.assertEqual(len(mary), 8)
        self.assertIn('Mary in Hall', [m['name'] for m in mary])

    def test_render_voice_file_deterministic_and_dump_consistent(self):
        a = sapi4.render('Hello world.', voice_file=self.sam, events=True, dump_segments=True)
        b = sapi4.render('Hello world.', voice_file=self.sam)
        self.assertEqual(a.rate, 22050)
        self.assertGreater(len(a.pcm), 20000)
        self.assertTrue(np.array_equal(a.pcm, b.pcm), 'two renders differ')
        d = a.segments
        self.assertTrue(d.consistent)
        self.assertEqual(d.phones(), HELLO_PHONES)
        self.assertEqual(sum(s.out_samples for s in d.segments), len(a.pcm))
        off = 0
        for s in d.segments:
            self.assertEqual(s.offset, off)
            off = s.end
        self.assertEqual([s.unit for s in d.segments[1:5]], [263, 2927, 521, 2432])    # Sam "Hello" (ms-dsp §12.1)
        # every segment starts exactly where the engine reported a phoneme (Visual) event
        pt = sapi4.phone_timings(a)
        self.assertTrue(all('engine_char' in p for p in pt), pt)
        self.assertEqual([w['char_offset'] for w in sapi4.word_timings(a)], [0, 6])
        self.assertFalse(sapi4.speech_dll_loaded(a))

    def test_isolated_needs_no_sapi4_runtime(self):
        """--isolated blocks the engine's speech.dll helpers: same PCM, speech.dll never loaded."""
        r1 = sapi4.render('The quick brown fox.', voice_file=self.sam)
        r2 = sapi4.render('The quick brown fox.', voice_file=self.sam, isolated=True, events=True)
        self.assertTrue(np.array_equal(r1.pcm, r2.pcm))
        self.assertIs(sapi4.speech_dll_loaded(r2), False)
        proc = r2.events['process']
        self.assertTrue(proc['isolated'])
        self.assertFalse(any(os.path.basename(m).lower() == 'speech.dll' for m in proc['modules']))
        with self.assertRaises(ValueError):
            sapi4.render('x', voice='Sam', isolated=True)

    def test_attributes_and_volume_factor(self):
        at = sapi4.attributes('Sam', voice_file=self.sam)
        self.assertEqual((at['default']['pitch'], at['default']['speed']), (100, 150))
        full = sapi4.render('Hello there.', voice_file=self.sam)
        half = sapi4.render('Hello there.', voice_file=self.sam, volume=0.5)
        ratio = np.sqrt(np.mean(half.pcm.astype(float) ** 2) / np.mean(full.pcm.astype(float) ** 2))
        self.assertAlmostEqual(20 * np.log10(ratio), -6.0, delta=0.2)

    def test_variant_and_offline_resolution(self):
        """Without the SAPI 4 runtime, stock names resolve to the pack's installer folders."""
        with mock.patch.object(sapi4, 'runtime_installed', return_value=False):
            sapi4._offline_modes_cache.clear()
            names = [m['name'] for m in sapi4.list_modes()]
            self.assertIn('Sam', names)
            self.assertIn('Mike in Space', names)
            r = sapi4.render('Hello.', voice='Mary in Hall', dump_segments=True)
            self.assertEqual(r.voice, 'Mary in Hall')
            self.assertEqual([(e.before_segment, e.index) for e in r.segments.cfg_events], [(0, 3)])
            with self.assertRaisesRegex(EngineError, 'not found'):
                sapi4.render('Hello.', voice='No Such Voice')

    def test_errors(self):
        with self.assertRaises(ValueError):
            sapi4.render('', voice_file=self.sam)
        with self.assertRaisesRegex(EngineError, 'not found'):
            sapi4.render('x', voice_file=os.path.join(tempfile.gettempdir(), 'nope', 'nope.vce'))
        with self.assertRaisesRegex(EngineError, 'not found'):
            sapi4.render('x', voice='No Such Voice', voice_file=self.sam)

    def test_render_voice_file_in_memory(self):
        try:
            from voiceforge.ms.voice import MSVoice
        except ImportError as e:
            self.skipTest('voiceforge.ms.voice unavailable: %s' % e)
        v = MSVoice.stock('mike').clone(name='VF Test Clone')
        r = sapi4.render_voice_file(v, 'Testing one two.', dump_segments=True)
        self.assertEqual(r.voice, 'VF Test Clone')
        self.assertTrue(r.segments.consistent)
        ref = sapi4.render('Testing one two.', voice_file=paths.stock_ms_voice('mike'))
        self.assertTrue(np.array_equal(r.pcm, ref.pcm), 'a renamed clone must sound identical')

    def test_bridge_from_a_non_ansi_folder(self):
        """Regression: sapi4render.exe in a folder the ANSI code page cannot represent crashed with
        0xC00000FD (stack overflow) as soon as it loaded an engine. exe_path() now runs a copy staged
        in the (ASCII) work folder; listing and rendering work and give the same PCM."""
        ref = sapi4.render('Hello there.', voice_file=self.sam)
        tmp = tempfile.mkdtemp(prefix='vf_bridge_')
        self.addCleanup(shutil.rmtree, tmp, True)
        d = os.path.join(tmp, NON_ANSI)
        os.makedirs(d)
        exe = os.path.join(d, 'sapi4render.exe')
        shutil.copy2(sapi4.exe_path(build=False), exe)
        with mock.patch.dict(os.environ, {'VOICEFORGE_SAPI4RENDER': exe, 'VOICEFORGE_WORK': os.path.join(tmp, 'work')}), \
                mock.patch.object(paths, 'short_path', _no_short_names):
            staged = sapi4.exe_path(build=False)
            self.assertNotEqual(staged, exe)
            self.assertTrue(paths.ansi_ok(staged), staged)
            modes = sapi4.list_modes(engine_dll=os.path.join(self.dirs['sam'], 'msttssyn.dll'))
            self.assertEqual([m['name'] for m in modes], ['Sam'])
            r = sapi4.render('Hello there.', voice_file=self.sam)
        self.assertTrue(np.array_equal(r.pcm, ref.pcm))

    def test_render_voice_file_without_an_ansi_work_folder(self):
        """With no ANSI work or temp folder, an unchanged stock voice renders from its own file
        (exact engine path, same PCM); a changed voice gets a clear error naming VOICEFORGE_WORK."""
        from voiceforge.ms.voice import MSVoice
        v = MSVoice.stock('sam')
        ref = sapi4.render_voice_file(v, 'Hello there.')
        # regression: rendering used to leave source_path pointing at the deleted staged copy
        self.assertEqual(v.source_path, paths.stock_ms_voice('sam'))
        with mock.patch.object(paths, 'ansi_scratch_root', return_value=None):
            r = sapi4.render_voice_file(v, 'Hello there.')
            self.assertTrue(np.array_equal(r.pcm, ref.pcm))
            with self.assertRaisesRegex(EngineError, 'VOICEFORGE_WORK'):
                sapi4.render_voice_file(v.clone(name='VF Changed'), 'Hello there.')

    @unittest.skipIf(FAST, 'slow (VOICEFORGE_FAST=1)')
    def test_dump_rerenders_bit_exact(self):
        """The dumped segment list + the bit-exact back end reproduce the engine PCM exactly."""
        synth = _backend()
        if synth is None:
            self.skipTest('no bit-exact back end available')
        from voiceforge.cfb import CompoundFile
        cases = [('sam', 'Hello, my name is Sam. Is it 3:45 PM?', {}),
                 ('mary', r'\Pit=220\ Hello there. \Spd=230\ Faster now. \Pau=200\ \Rst\ Normal again.', {}),
                 ('mike', 'The quick brown fox jumps over the lazy dog.', {'pitch': 1.3, 'speed': 200})]
        for voice, text, kw in cases:
            with self.subTest(voice=voice):
                vce = paths.stock_ms_voice(voice)
                r = sapi4.render(text, voice_file=vce, dump_segments=True, **kw)
                inv = synth.Inventory(CompoundFile.open(vce).read('Inventory'))
                st = synth.SynthState(inv)
                segs = [synth.Segment(s.unit, s.dur, s.t, s.f0, s.amp, s.name) for s in r.segments.segments]
                mine = synth.to_pcm16(synth.render_segments(st, segs))
                self.assertEqual(len(mine), len(r.pcm))
                self.assertEqual(int(np.sum(mine != r.pcm)), 0)

    @unittest.skipIf(FAST, 'slow (VOICEFORGE_FAST=1)')
    def test_dump_rerenders_with_package_synth(self):
        """Integration with voiceforge.ms.synth (B2): SegmentDump.synth_segments() -> Synthesizer."""
        try:
            from voiceforge.ms.synth import Synthesizer
            from voiceforge.ms.voice import MSVoice
        except ImportError as e:
            self.skipTest('voiceforge.ms.synth not available yet: %s' % e)
        vce = paths.stock_ms_voice('mary')
        r = sapi4.render('Hello world, this is Mary.', voice_file=vce, dump_segments=True)
        mine = np.asarray(Synthesizer(MSVoice.load(vce, cfg=False)).render_pcm(r.segments.synth_segments()))
        self.assertEqual(len(mine), len(r.pcm))
        self.assertEqual(int(np.sum(mine != r.pcm)), 0)


class TestWindowsTempOverlay(unittest.TestCase):
    """L&H TTS3000 rewrites C:\\Windows\\Temp\\~LHSAPI.DCT when a voice starts: every sapi4render call
    that can start an engine sends that folder to VoiceForge's scratch folder (review of round 3)."""

    def _args(self, call):
        seen = []

        def fake_run(args, timeout):
            seen.append(list(args))
            if args[0] == 'render':
                out = args[args.index('--out') + 1]
                with wave.open(out, 'wb') as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(11025)
                    w.writeframes(b'\0\0' * 10)
                return 0, '{"status": "done"}\n', ''
            return 0, '{}', ''
        with mock.patch.object(sapi4, '_run', side_effect=fake_run), \
                mock.patch.object(sapi4, 'runtime_installed', return_value=True):
            call()
        self.assertEqual(len(seen), 1)
        return seen[0]

    def test_every_engine_command_gets_the_overlay(self):
        for name, call in (('render', lambda: sapi4.render('Hello.', voice='Adult Female #1 Dutch (L&H)')),
                           ('attrs', lambda: sapi4.attributes('Adult Female #1 Dutch (L&H)')),
                           ('phonemes', lambda: sapi4.phonemes('Adult Female #1 Dutch (L&H)', 'Hello.'))):
            with self.subTest(command=name):
                args = self._args(call)
                self.assertEqual(args[0], name)
                i = args.index('--overlay')
                frm, to = args[i + 1].split('=', 1)
                self.assertEqual(os.path.normcase(frm), os.path.normcase(sapi4.windows_temp()))
                self.assertTrue(os.path.normcase(os.path.abspath(to)).startswith(
                    os.path.normcase(os.path.abspath(paths.work_dir()))) or 'VoiceForge' in to, to)
                self.assertFalse(os.path.exists(to), 'the scratch folder is removed after the call')

    def test_lh_sapi_route_gets_the_overlay(self):
        from voiceforge.engines import lhharness
        tmp = tempfile.mkdtemp(prefix='vf_wt_')
        self.addCleanup(shutil.rmtree, tmp, True)
        dll = os.path.join(tmp, 'Engvm160.dll')
        with open(dll, 'wb') as f:
            f.write(b'MZ')
        seen = []

        def fake_run(cmd, **kw):
            seen.append(list(cmd))
            with wave.open(cmd[cmd.index('--out') + 1], 'wb') as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(11025)
                w.writeframes(b'\0\0' * 10)
            return mock.Mock(returncode=0, stdout=b'', stderr=b'')
        with mock.patch.object(paths, 'tool_exe', return_value='sapi4render.exe'), \
                mock.patch.object(lhharness, 'harness_exe', return_value=None), \
                mock.patch.object(lhharness, '_check_voice_loaded'), \
                mock.patch.object(lhharness.subprocess, 'run', side_effect=fake_run):
            lhharness.render_text_sapi(dll, 'Hello.', clsid='{00000000-0000-0000-0000-000000000000}')
        cmd = seen[0]
        frm = cmd[cmd.index('--overlay') + 1].split('=', 1)[0]
        self.assertEqual(os.path.normcase(frm), os.path.normcase(sapi4.windows_temp()))

    def test_overlay_folder_is_in_work(self):
        tmp = tempfile.mkdtemp(prefix='vf_wt_')
        self.addCleanup(shutil.rmtree, tmp, True)
        a = sapi4.windows_temp_overlay(tmp)
        self.assertEqual(a[0], '--overlay')
        self.assertTrue(os.path.isdir(os.path.join(tmp, 'wintemp')))
        self.assertTrue(a[1].lower().endswith('=' + paths.ansi_form(os.path.join(tmp, 'wintemp')).lower()))

    @unittest.skipIf(FAST, 'slow (VOICEFORGE_FAST=1)')
    @unittest.skipUnless(os.name == 'nt' and sapi4.available(), 'needs Windows and sapi4render.exe')
    def test_tts3000_render_leaves_the_system_temp_dictionary_alone(self):
        try:
            lh = [m['name'] for m in sapi4.list_modes() if m['engine'] == 'tts3000']
        except EngineError as e:
            self.skipTest('no SAPI 4 modes: %s' % e)
        if not lh:
            self.skipTest('L&H TTS3000 is not installed')
        dct = os.path.join(sapi4.windows_temp(), '~LHSAPI.DCT')

        def stamp():
            try:
                st = os.stat(dct)
                return st.st_size, st.st_mtime_ns
            except OSError:
                return None
        before = stamp()
        r = sapi4.render('Hello there, check the settings.', voice=lh[0])
        self.assertGreater(len(r.pcm), 1000)
        self.assertEqual(stamp(), before, '%s was rewritten by a render' % dct)


if __name__ == '__main__':
    unittest.main()
