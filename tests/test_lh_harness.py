"""Tests for voiceforge.engines.lhharness (the vfharness wrapper and the SAPI 4 text route) and for the
bounds of the L&H table / gain edits.

The first classes need no engine.  The engine classes drive the ORIGINAL voice DLLs through
tools/vfharness (32-bit, Windows) and, for the text route, sapi4render + the installed L&H TTS3000 engine;
they are skipped when those are unavailable or when VOICEFORGE_FAST=1."""
import json
import logging
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave
from unittest import mock

import numpy as np

from voiceforge import paths
from voiceforge.engines import lhharness as H
from voiceforge.errors import EngineError, ValidationError
from voiceforge.lh import transform as T
from voiceforge.lh.pe import PEImage
from voiceforge.lh.voicefont import DB_SECTION, SPEAKER_PITCH_RANGE, VoiceFont

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
ENG_CLSID = '{227A0E41-A92A-11D1-B17B-0020AFED142E}'


def voice(code: str, gender: str = 'male') -> str:
    v = paths.lh_voice_dlls().get(code, {}).get(gender)
    if not v:
        raise unittest.SkipTest('L&H voice %s %s not found' % (code, gender))
    return v


def write(path: str, data: bytes) -> None:
    with open(path, 'wb') as f:
        f.write(data)


def read(path: str) -> bytes:
    with open(path, 'rb') as f:
        return f.read()


def harness():
    if FAST:
        raise unittest.SkipTest('VOICEFORGE_FAST=1')
    if not H.available():
        raise unittest.SkipTest('vfharness.exe not available (Windows + MSVC x86)')
    return H


def text_route():
    harness()
    if not paths.tool_exe('sapi4render', build=False) or not paths.installed_lh_dir():
        raise unittest.SkipTest('sapi4render or the installed L&H TTS3000 engine missing')


class PhoneInputTests(unittest.TestCase):
    def test_non_byte_phone_characters_are_a_clear_error(self):
        with self.assertRaises(EngineError) as cm:
            H.escape_phones('#\u014b#')
        self.assertIn('U+014B', str(cm.exception))
        self.assertEqual(H.escape_phones('#m\xe9\\a\t#'), '#m\\xe9\\\\a\\x09#')

    def test_check_phones_length_and_alphabet(self):
        eng = voice('eng')
        self.assertEqual(H.check_phones(eng, "#h@'loU 'wQ:ld#"), b"#h@'loU 'wQ:ld#")
        with self.assertRaises(EngineError) as cm:
            H.check_phones(eng, '#' + 'ma' * H.MAX_PHONES + '#')
        self.assertIn('at most %d' % H.MAX_PHONES, str(cm.exception))
        with self.assertRaises(EngineError) as cm:
            H.check_phones(eng, "#'m\xc6ma#")                    # crashes the original code (access violation)
        self.assertIn('0xc6', str(cm.exception))
        with self.assertRaises(EngineError):
            H.check_phones(eng, '#ma\x04ma#')

    def test_job_args_tracks_and_fill(self):
        a = H._job_args('x.dll', '#ma#', a6='AA', a7='B', fill=(0x7e, 0x7e, 0x7e, 0, 0))
        self.assertIn('--a6', a)
        self.assertIn('--a7', a)
        self.assertEqual(a[a.index('--fill') + 1], '7e,7e,7e,0,0')
        with self.assertRaises(EngineError):
            H._job_args('x.dll', '#ma#', fill=(1, 2))


class ResultTests(unittest.TestCase):
    ROW = {'ok': True, 'cmd': 'render', 'dll': 'v.dll', 'p2tic_rc': 0, 'samples': 3, 'rate': 11025,
           'module_base': '0x63500000', 'preferred_base': '0x63500000'}

    def test_failed_p2tic_is_an_error(self):
        with self.assertRaises(EngineError) as cm:
            H._result(dict(self.ROW, p2tic_rc=-3, samples=0, nphones_in=1), None)
        self.assertIn('vfP2Tic', str(cm.exception))

    def test_no_audio_is_an_error(self):
        with self.assertRaises(EngineError):
            H._result(dict(self.ROW, samples=0), None)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'x.pcm')
            np.array([1, 2, 3], '<i2').tofile(p)
            self.assertEqual(H._result(self.ROW, p).pcm.tolist(), [1, 2, 3])
            open(p, 'wb').close()
            self.assertEqual(len(H._result(self.ROW, p, synth_range=(0, 0)).pcm), 0)   # an empty range is fine

    def test_crash_rows_and_exit_codes(self):
        with self.assertRaises(EngineError) as cm:
            H._result({'ok': False, 'crash': '0xc0000005', 'error': 'the voice DLL crashed', 'dll': 'v.dll'}, None)
        self.assertIn('crashed', str(cm.exception))
        self.assertIn('access violation', H._exit_meaning(-1073741819))
        self.assertIn('heap corruption', H._exit_meaning(0xC0000374))
        self.assertEqual(H._exit_meaning(1), 'exit 1')


class TextRouteUnitTests(unittest.TestCase):
    def test_engine_voice_path(self):
        with tempfile.TemporaryDirectory(prefix='vfp_') as tmp:
            if len(tmp) > 50 or not tmp.isascii():
                self.skipTest('TEMP is too deep / not ASCII for this test')
            ok = os.path.join(tmp, 'v.dll')
            write(ok, b'MZ')
            self.assertEqual(H._engine_voice_path(ok, tmp), ok)
            for sub in ('caf\u00e9', '\u0436', 'x' * 60):       # non-ASCII (also ANSI-representable) or too long
                d = os.path.join(tmp, sub)
                os.makedirs(d)
                src = os.path.join(d, 'Engvm160.dll')
                write(src, b'MZ' + sub.encode('utf-8'))
                with tempfile.TemporaryDirectory(dir=tmp) as work:
                    p = H._engine_voice_path(src, work)
                    self.assertTrue(p.isascii() and len(p) <= H.MAX_VOICE_PATH, p)
                    self.assertEqual(read(p), read(src))

    def test_loader_trace_check(self):
        p = r'C:\T\v.dll'
        ok = '[api t1] LoadLibraryA(C:\\WINDOWS\\LHSP\\Voice\\ENGVF160.DLL) = 63460000 err=0\n' \
             '[api t1] LoadLibraryA(C:\\T\\v.dll) = 09C00000 err=0\n'
        H._check_voice_loaded(ok, p, p, ENG_CLSID)
        bad = '[api t1] LoadLibraryA(C:\\WINDOWS\\LHSP\\Voice\\ENGVF160.DLL) = 63460000 err=0\n' \
              '[api t1] LoadLibraryA(C:\\T\\v.dll) = 00000000 err=193\n'
        with self.assertRaises(EngineError) as cm:
            H._check_voice_loaded(bad, p, p, ENG_CLSID)
        self.assertIn('193', str(cm.exception))
        with self.assertRaises(EngineError) as cm:
            H._check_voice_loaded(ok.splitlines()[0], p, p, ENG_CLSID)
        self.assertIn('never loaded', str(cm.exception))

    def test_text_goes_through_a_file(self):
        eng = voice('eng')
        seen = {}

        def fake_run(cmd, **kw):
            seen['cmd'] = cmd
            seen['timeout'] = kw.get('timeout')
            if cmd[1] == 'render':
                tf = cmd[cmd.index('--text-file') + 1]
                with open(tf, encoding='utf-8') as f:
                    seen['text'] = f.read()
                with wave.open(cmd[cmd.index('--out') + 1], 'wb') as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(11025)
                    w.writeframes(b'\0\0' * 100)
                vp = cmd[cmd.index('--lh-voice-dll') + 1].split('=', 1)[1]
                trace = '[api t1] LoadLibraryA(%s) = 09C00000 err=0\n' % vp
                return subprocess.CompletedProcess(cmd, 0, b'{"status":"done"}', trace.encode())
            raise AssertionError(cmd)
        text = 'A sentence of some length. ' * 2000                # ~54 000 characters
        with mock.patch.object(H.paths, 'tool_exe', return_value='sapi4render.exe'), \
                mock.patch.object(H, 'harness_exe', return_value=None), \
                mock.patch.object(H.subprocess, 'run', side_effect=fake_run):
            pcm, rate = H.render_text(eng, text, clsid=ENG_CLSID)
        self.assertEqual((len(pcm), rate), (100, 11025))
        self.assertNotIn('--text', seen['cmd'])
        self.assertIn('--apitrace', seen['cmd'])
        self.assertEqual(seen['text'], text)
        self.assertGreater(seen['timeout'], 120)                  # scaled with the text length


class EditBoundTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.eng = VoiceFont.load(voice('eng'))
        cls.engf = VoiceFont.load(voice('eng', 'female'))

    def test_speaker_pitch_bounds(self):
        lo, hi = SPEAKER_PITCH_RANGE
        v = self.eng.copy()
        for bad in (9999, hi + 1, lo - 1, -400):
            with self.assertRaises(ValidationError):
                T.set_speaker(v, 1, pitch=bad)
            self.assertEqual(v.speakers[0]['pitch'], -48)        # restored
        T.set_speaker(v, 1, pitch=hi)
        T.set_speaker(v, 1, pitch=lo)
        v.speakers[0]['pitch'] = 300                               # direct edits are caught by validate()
        self.assertTrue(any('pitch offset 300' in p for p in v.validate()))
        with self.assertRaises(ValidationError):
            v.save(os.path.join(tempfile.gettempdir(), 'never_written.dll'))

    def test_stock_presets_outside_the_range_are_kept(self):
        dun = VoiceFont.load(voice('dun'))
        self.assertEqual(dun.speakers[1]['pitch'], -95)            # a stock preset below the edit range
        self.assertEqual(dun.validate(), [])
        with self.assertLogs('voiceforge.lh.transform', logging.WARNING):
            v = T.shift_pitch(dun.copy(), -2)                      # cannot go lower: stays where it was
        self.assertEqual(v.speakers[1]['pitch'], -95)
        self.assertEqual(v.speakers[0]['pitch'], -45 - 8)
        v = T.shift_pitch(dun.copy(), 1)
        self.assertEqual(v.speakers[1]['pitch'], -91)
        self.assertEqual(v.validate(), [])

    def test_pitch_semitones_bounds(self):
        for bad in (100, -100, 24.5, float('nan')):
            with self.assertRaises(ValidationError):
                T.shift_pitch(self.eng.copy(), bad)
        with self.assertLogs('voiceforge.lh.transform', logging.WARNING):
            v = T.shift_pitch(self.engf.copy(), 24)               # 0 + 96 -> limited to the top of the range
        self.assertEqual(v.speakers[0]['pitch'], SPEAKER_PITCH_RANGE[1])
        self.assertEqual(v.validate(), [])
        with self.assertLogs('voiceforge.lh.transform', logging.WARNING):
            v = T.shift_pitch(self.eng.copy(), -10)
        self.assertEqual(v.speakers[0]['pitch'], -88)

    def test_gain_bounds(self):
        lo, hi = T.GAIN_DB_RANGE
        sid = self.eng.segment_id('m-a')
        for bad in (100, hi + 0.5, lo - 0.5, -100, float('nan')):
            with self.assertRaises(ValidationError):
                T.gain(self.eng.copy(), bad, ids=[sid])
        T.gain(self.eng.copy(), hi, ids=[sid])
        T.gain(self.eng.copy(), lo, ids=[sid])


class RebuildGenerationTests(unittest.TestCase):
    def test_rebuilding_a_rebuilt_dll_does_not_grow_it(self):
        src = voice('spe', 'female')
        with tempfile.TemporaryDirectory(prefix='vf_gen_') as tmp:
            g1 = VoiceFont.load(src).save(os.path.join(tmp, 'g1.dll'))
            vf1 = VoiceFont.load(g1)
            T.shift_pitch(vf1, 1)
            g2 = vf1.save(os.path.join(tmp, 'g2.dll'))              # verify=True: decodes every segment again
            g3 = VoiceFont.load(g2).save(os.path.join(tmp, 'g3.dll'))
            self.assertEqual(os.path.getsize(g2), os.path.getsize(g1))
            self.assertEqual(os.path.getsize(g3), os.path.getsize(g1))
            pe1, pe3 = PEImage.from_file(g1), PEImage.from_file(g3)
            self.assertEqual([s.name for s in pe3.sections], [s.name for s in pe1.sections])
            self.assertEqual([s.name for s in pe3.sections].count(DB_SECTION), 1)
            self.assertEqual(pe3.section_by_name(DB_SECTION).rva, pe1.section_by_name(DB_SECTION).rva)
            self.assertEqual(pe3.checksum, pe3.compute_checksum())
            v3 = VoiceFont.load(g3)
            self.assertEqual(v3.speakers[0]['pitch'], VoiceFont.load(src).speakers[0]['pitch'] + 4)
            # no relocation entries are left inside the replaced section other than ours
            db = pe3.section_by_name(DB_SECTION)
            self.assertFalse([r for r, _ in pe3.relocations() if db.contains_rva(r)])
            if not FAST and H.available():
                r = H.render_many([dict(dll=g2, phones="#'mama#"), dict(dll=g3, phones="#'mama#", reserve_base=True)])
                self.assertEqual(r[0].pcm.tobytes(), r[1].pcm.tobytes())


class HarnessEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.H = harness()
        cls.eng = voice('eng')
        cls.tmp = tempfile.mkdtemp(prefix='vf_lhh2_')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _raw(self, lines: str) -> tuple[int, list]:
        r = subprocess.run([self.H.harness_exe(), 'batch', '-'], input=lines.encode('utf-8'), capture_output=True,
                           timeout=120)
        return r.returncode, [json.loads(x) for x in r.stdout.decode('utf-8').splitlines() if x.startswith('{')]

    def test_nothing_to_speak_is_an_error(self):
        for ph in ('#', ''):
            with self.assertRaises(EngineError) as cm:
                self.H.render_phones(self.eng, ph)
            self.assertIn('vfP2Tic', str(cm.exception))

    def test_crash_is_reported_and_stops_the_batch(self):
        with self.assertRaises(EngineError) as cm:
            self.H.render_phones(self.eng, "#'m\xc6ma#", check=False)
        self.assertIn('crashed', str(cm.exception))
        line = 'render\t%s\t--phones\t%s\n' % (self.eng, self.H.escape_phones("#'m\xc6ma#"))
        ok = 'render\t%s\t--phones\t#ma#\n' % self.eng
        rc, rows = self._raw(ok + line + ok)
        self.assertEqual(rc, 3)
        self.assertEqual(len(rows), 3)
        self.assertTrue(rows[0]['ok'])
        self.assertEqual((rows[1]['crash'], rows[1]['crash_in'], rows[1]['crash_module'].lower()),
                         ('0xc0000005', 'vfP2Tic', 'engvm160.dll'))
        self.assertTrue(rows[2]['skipped'] and not rows[2]['ok'])

    def test_overlong_input_is_rejected_not_truncated(self):
        ph = '#' + 'ma' * 700 + '#'
        rc, rows = self._raw('render\t%s\t--phones\t%s\n' % (self.eng, ph))
        self.assertFalse(rows[0]['ok'])
        self.assertIn('longer than %d' % self.H.MAX_PHONES, rows[0]['error'])
        with self.assertRaises(EngineError):
            self.H.render_phones(self.eng, ph, check=False)

    def test_any_dll_path_works(self):
        ref = self.H.render_phones(self.eng, "#'mama#")
        for sub in ('\u0436\u043e\u0440\u0430', '\u58f0\u97f3', 'caf\u00e9', '\u20acuro'):
            d = os.path.join(self.tmp, sub)
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, 'x.dll')
            shutil.copyfile(self.eng, p)
            r = self.H.render_phones(p, "#'mama#")
            self.assertEqual(r.pcm.tobytes(), ref.pcm.tobytes(), sub)
            self.assertEqual(self.H.info(p)['ok'], True)
            self.assertEqual(r.raw['dll'], p)                       # echoed back intact (JSON \\u escapes)

    def test_japanese_tracks_are_defined(self):
        jpj = voice('jpj')
        base = self.H.render_many([dict(dll=jpj, phones='#mama#'), dict(dll=jpj, phones='#mama#', a6='~' * 6,
                                                                         a7='~' * 6)])
        self.assertEqual(base[0].pcm.tobytes(), base[1].pcm.tobytes())    # blank and '~' both mean unset
        accent = self.H.render_phones(jpj, '#bmnSjxjGpuHRvmjt2s#', a7='A' * 20)
        plain = self.H.render_phones(jpj, '#bmnSjxjGpuHRvmjt2s#')
        self.assertNotEqual(accent.pcm.tobytes(), plain.pcm.tobytes())      # a7 = Japanese intonation labels

    def test_broken_dll_fails_info(self):
        pe = PEImage.from_file(self.eng)
        b = bytearray(pe.data)
        struct.pack_into('<I', b, pe.opt_offset + 56, 0x1000)               # SizeOfImage the loader refuses
        bad = os.path.join(self.tmp, 'Engvm160_badsoi.dll')
        write(bad, b)
        with self.assertRaises(EngineError) as cm:
            self.H.info(bad)
        self.assertIn('LoadLibrary failed', str(cm.exception))


class TextRouteEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        text_route()
        cls.eng = voice('eng')
        cls.tmp = tempfile.mkdtemp(prefix='vf_lht_')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_unloadable_dll_never_falls_back_to_another_voice(self):
        pe = PEImage.from_file(self.eng)
        b = bytearray(pe.data)
        struct.pack_into('<I', b, pe.opt_offset + 56, 0x1000)
        bad = os.path.join(self.tmp, 'Engvm160_bad.dll')
        write(bad, b)
        with self.assertRaises(EngineError):
            H.render_text(bad, 'Fallback probe.')                       # the vfharness pre-flight
        with mock.patch.object(H, 'harness_exe', return_value=None):
            with self.assertRaises(EngineError) as cm:
                H.render_text(bad, 'Fallback probe.', clsid=ENG_CLSID)  # the loader trace of the render
        self.assertIn('193', str(cm.exception))

    def test_non_ascii_paths(self):
        ref, _ = H.render_text(self.eng, 'Path probe.')
        for sub in ('caf\u00e9', '\u0436'):
            d = os.path.join(self.tmp, sub)
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, 'x.dll')
            shutil.copyfile(self.eng, p)
            pcm, _ = H.render_text(p, 'Path probe.')
            self.assertEqual(pcm.tobytes(), ref.tobytes(), sub)


if __name__ == '__main__':
    unittest.main()
