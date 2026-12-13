"""Tests for voiceforge.agent.msagent (MS Agent driver through tools/agentspeak).

Offline tests need nothing installed. The live tests start the installed Microsoft Agent server
and briefly show a character on screen; they run in full mode when MS Agent and agentspeak.exe
are available, and are skipped with VOICEFORGE_FAST=1 or VOICEFORGE_NO_AGENT=1.
"""
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib
from unittest import mock

import numpy as np

from voiceforge import paths
from voiceforge.agent import lwv, msagent
from voiceforge.errors import EngineError

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
NO_AGENT = os.environ.get('VOICEFORGE_NO_AGENT') == '1'

#: A folder name the Western ANSI code pages cannot hold (Cyrillic + CJK).
NON_ANSI = 'звук_日本'


def _tone_lwv(path, seconds=1.0, sr=11025, mouths=(4, 6, 2, 0)):
    n = int(sr * seconds)
    pcm = (0.3 * np.sin(2 * np.pi * 170 * np.arange(n) / sr) * 32767).astype(np.int16)
    k = len(mouths)
    tl = [{'start': n * i // k, 'end': n * (i + 1) // k, 'mouth': m} for i, m in enumerate(mouths)]
    return lwv.write_lwv(path, pcm, sr, None, tl)


def _force_staging(src):
    """Make agent_path treat ``src`` as unusable for Agent (as a non-ANSI path without an 8.3
    name would be), whatever the code page and the volume's 8.3 setting are."""
    real = msagent._ansi_for_agent
    target = os.path.normcase(msagent.real_path(src))
    return mock.patch.object(msagent, '_ansi_for_agent',
                             side_effect=lambda p: None if os.path.normcase(p) == target else real(p))


def _png(img: np.ndarray, filters) -> bytes:
    """Encode an RGB uint8 image with the given per-row PNG filter types (test helper)."""
    h, w, c = img.shape
    rows = []
    prev = np.zeros(w * c, np.int32)
    for y in range(h):
        cur = img[y].reshape(-1).astype(np.int32)
        ft = filters[y % len(filters)]
        out = np.zeros_like(cur)
        for x in range(w * c):
            a = cur[x - c] if x >= c else 0
            b = prev[x]
            cc = prev[x - c] if x >= c else 0
            if ft == 0:
                pr = 0
            elif ft == 1:
                pr = a
            elif ft == 2:
                pr = b
            elif ft == 3:
                pr = (a + b) // 2
            else:
                p = a + b - cc
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - cc)
                pr = a if pa <= pb and pa <= pc else (b if pb <= pc else cc)
            out[x] = (cur[x] - pr) & 0xFF
        rows.append(bytes([ft]) + out.astype(np.uint8).tobytes())
        prev = cur

    def chunk(t, d):
        return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(b''.join(rows))) + chunk(b'IEND', b''))


class TestOffline(unittest.TestCase):
    def test_read_png_all_filters(self):
        rng = np.random.default_rng(1)
        img = rng.integers(0, 256, (7, 5, 3), dtype=np.uint8)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'x.png')
            with open(p, 'wb') as f:
                f.write(_png(img, [0, 1, 2, 3, 4]))
            np.testing.assert_array_equal(msagent.read_png(p), img)
            with open(p, 'wb') as f:
                f.write(b'nope')
            with self.assertRaises(ValueError):
                msagent.read_png(p)

    def test_characters_listing(self):
        with tempfile.TemporaryDirectory() as d:
            for name, size in (('Zed.acs', 100), ('alpha.ACS', 200), ('stub.acs', 8), ('notes.txt', 100)):
                with open(os.path.join(d, name), 'wb') as f:
                    f.write(b'\0' * size)
            chars = msagent.characters(d)
            self.assertEqual([c['name'] for c in chars], ['alpha', 'Zed'])     # tiny stubs skipped
            self.assertEqual(chars[0]['size'], 200)
        self.assertEqual(msagent.characters(os.path.join(tempfile.gettempdir(), 'no_such_dir_vf')), [])

    def test_params_have_help(self):
        for table in (msagent.PARAMS, lwv.PARAMS):
            for key, spec in table.items():
                self.assertTrue(spec.get('help'), key)
                self.assertTrue(spec.get('label'), key)

    def test_speak_needs_something(self):
        with self.assertRaises(ValueError):
            msagent.speak('Merlin')

    def test_result_helpers(self):
        r = msagent.SpeakResult(ok=False, returncode=6, summary={'speak_req': 7, 'speak_ms': 12.5},
                                events=[{'event': 'RequestStart', 'req': 7, 't_ms': 100.0},
                                        {'event': 'RequestComplete', 'req': 7, 't_ms': 350.0}])
        self.assertEqual(r.speak_window(), (100.0, 350.0))
        self.assertEqual(r.error, 'timeout')
        self.assertEqual(r.speak_ms, 12.5)

    def test_mouth_activity_synthetic(self):
        rest = np.zeros((20, 20, 3), np.uint8)
        open_ = rest.copy()
        open_[10:14, 8:12] = 200
        with tempfile.TemporaryDirectory() as d:
            caps = []
            for i, (phase, im) in enumerate([('pre', rest), ('speak', rest), ('speak', open_), ('speak', rest),
                                             ('speak', open_), ('post', rest)]):
                p = os.path.join(d, 'f%d.png' % i)
                with open(p, 'wb') as f:
                    f.write(_png(im, [0]))
                caps.append({'event': 'capture', 'phase': phase, 'file': p, 't_ms': i * 30.0})
            r = msagent.SpeakResult(ok=True, returncode=0, captures=caps)
            a = msagent.mouth_activity(r)
            self.assertEqual(a['region'], (8, 10, 12, 14))
            self.assertEqual(a['frames'], 4)
            self.assertEqual(a['changed_frames'], 2)
            self.assertEqual(a['distinct'], 2)

    def test_ansi_path_passthrough(self):
        p = os.path.abspath(__file__)
        if msagent.real_path(p) != p:
            self.skipTest('the test folder is redirected here')
        self.assertEqual(msagent.agent_path(p), (p, None))
        self.assertEqual(msagent._ansi_audio_path(p), p)

    def test_help_texts_match_the_behaviour(self):
        cap = msagent.PARAMS['capture_dir']['help']
        self.assertIn('nothing from the desktop', cap)          # default capture is the window (PrintWindow)
        self.assertNotIn('include whatever is behind', cap)
        self.assertIn('desktop', msagent.PARAMS['capture_pad']['help'])
        self.assertIn('raised automatically', msagent.PARAMS['timeout']['help'])


class TestSoundFilePaths(unittest.TestCase):
    """How sound files reach AgentSvr.exe: real path (packaged hosts), ANSI form, staged copies."""
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='vf_test_agent_')
        self.addCleanup(shutil.rmtree, self.d, True)
        self.src = os.path.join(self.d, 'speech.lwv')
        _tone_lwv(self.src, 0.5)

    def test_real_path(self):
        rp = msagent.real_path(self.src)
        self.assertTrue(os.path.samefile(rp, self.src))
        missing = os.path.join(self.d, 'nope.lwv')
        self.assertEqual(msagent.real_path(missing), os.path.abspath(missing))

    @unittest.skipUnless(os.name == 'nt', 'Windows paths')
    def test_real_path_redirection_rules(self):
        p = r'C:\Users\u\AppData\Local\VoiceForge\agent\x.lwv'
        real = r'C:\Users\u\AppData\Local\Packages\App_1\LocalCache\Local\VoiceForge\agent\x.lwv'
        with mock.patch.object(msagent, '_long_path', side_effect=lambda q: q):
            with mock.patch.object(msagent, '_final_path', return_value=real):
                self.assertEqual(msagent.real_path(p), real)             # packaged host: the real file
            with mock.patch.object(msagent, '_final_path', return_value=p.upper()):
                self.assertEqual(msagent.real_path(p), p)                # same file: keep the spelling
            with mock.patch.object(msagent, '_final_path', return_value=r'\\server\share\x.lwv'):
                self.assertEqual(msagent.real_path(r'Z:\x.lwv'), r'Z:\x.lwv')   # mapped drive kept
            with mock.patch.object(msagent, '_final_path', return_value=None):
                self.assertEqual(msagent.real_path(p), p)

    def test_staged_copies_are_unique(self):
        roots = [os.path.join(self.d, 'stage')]
        with _force_staging(self.src), mock.patch.object(msagent, '_staging_roots', return_value=roots):
            a, sa = msagent.agent_path(self.src)
            b, sb = msagent.agent_path(self.src)
        self.assertNotEqual(sa, sb)
        for path, staged in ((a, sa), (b, sb)):
            self.assertTrue(os.path.basename(staged).startswith('vf_speak_'))
            self.assertTrue(staged.endswith('.lwv'))
            self.assertTrue(paths.ansi_ok(path))
            self.assertTrue(os.path.samefile(path, staged))
            with open(staged, 'rb') as f1, open(self.src, 'rb') as f2:
                self.assertEqual(f1.read(), f2.read())
        self.assertTrue(msagent._remove(sa) and msagent._remove(sb))
        self.assertEqual(os.listdir(roots[0]), [])

    def test_falls_back_to_the_next_folder(self):
        roots = [os.path.join(self.d, 'first'), os.path.join(self.d, 'second')]
        real = msagent._ansi_for_agent

        def fake(p):        # nothing in 'first' (nor the source) is usable for Agent
            return None if (os.sep + 'first' + os.sep) in p or p.endswith('speech.lwv') else real(p)
        with mock.patch.object(msagent, '_ansi_for_agent', side_effect=fake), \
                mock.patch.object(msagent, '_staging_roots', return_value=roots):
            path, staged = msagent.agent_path(self.src)
        self.assertEqual(os.path.dirname(staged), roots[1])
        self.assertEqual(os.listdir(roots[0]), [])            # the failed copy was removed
        msagent._remove(staged)

    def test_clear_error_when_no_folder_works(self):
        roots = [os.path.join(self.d, 'a'), os.path.join(self.d, 'b')]
        with mock.patch.object(msagent, '_ansi_for_agent', return_value=None), \
                mock.patch.object(msagent, '_staging_roots', return_value=roots):
            with self.assertRaises(EngineError) as cm:
                msagent.agent_path(self.src)
        msg = str(cm.exception)
        for needle in ('ANSI code page', 'VOICEFORGE_WORK', roots[0], roots[1], self.src):
            self.assertIn(needle, msg)
        self.assertEqual(os.listdir(roots[0]) + os.listdir(roots[1]), [])

    def test_real_staging_roots(self):
        roots = msagent._staging_roots()
        self.assertTrue(roots[0].startswith(tempfile.gettempdir()))    # TEMP first
        self.assertEqual(len(roots), len({os.path.normcase(r) for r in roots}))

    def test_sweep_stale(self):
        root = os.path.join(self.d, 'sweep')
        os.makedirs(root)
        old = time.time() - 2 * 3600
        for name, age in (('vf_speak_old.lwv', old), ('speech.lwv', old), ('vf_speak_new.lwv', None), ('other.lwv', old)):
            p = os.path.join(root, name)
            with open(p, 'wb') as f:
                f.write(b'x')
            if age:
                os.utime(p, (age, age))
        self.assertEqual(msagent._sweep_stale(root), 2)
        self.assertEqual(sorted(os.listdir(root)), ['other.lwv', 'vf_speak_new.lwv'])

    def test_audio_seconds(self):
        self.assertAlmostEqual(msagent.audio_seconds(self.src), 0.5, places=3)
        wav = os.path.join(self.d, 'x.wav')
        from voiceforge import wavio
        wavio.write_wav(wav, np.zeros(8000, np.int16), 8000)
        self.assertAlmostEqual(msagent.audio_seconds(wav), 1.0, places=3)
        with open(wav, 'r+b') as f:                       # a streaming-style header (data size 0xFFFFFFFF)
            blob = f.read()
            i = blob.index(b'data')
            f.seek(i + 4)
            f.write(struct.pack('<I', 0xFFFFFFFF))
        self.assertAlmostEqual(msagent.audio_seconds(wav), 1.0, places=2)
        junk = os.path.join(self.d, 'junk.wav')
        with open(junk, 'wb') as f:
            f.write(b'not a wave')
        self.assertIsNone(msagent.audio_seconds(junk))
        self.assertIsNone(msagent.audio_seconds(os.path.join(self.d, 'missing.wav')))

    def test_speak_timeout(self):
        m = msagent.TIMEOUT_MARGIN_S
        self.assertEqual(msagent.speak_timeout(60, audio_s=2.0), 60)
        self.assertAlmostEqual(msagent.speak_timeout(60, audio_s=100.0), 110 + m)
        self.assertAlmostEqual(msagent.speak_timeout(5, audio_s=9.5), 9.5 * 1.1 + m)
        self.assertEqual(msagent.speak_timeout(60, text='Hello there.'), 60)
        long_text = ' '.join(['word'] * 300)                   # 300 words at 100 wpm = 180 s
        self.assertAlmostEqual(msagent.speak_timeout(60, text=long_text), 180 + m)
        self.assertAlmostEqual(msagent.speak_timeout(60, text=long_text, speed=300), 60 + m)


class TestSpeakPlumbing(unittest.TestCase):
    """speak() end to end with the agentspeak call replaced: staging, timeout, cleanup, errors."""
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='vf_test_agent_')
        self.addCleanup(shutil.rmtree, self.d, True)
        sub = os.path.join(self.d, NON_ANSI)
        os.makedirs(sub)
        self.src = os.path.join(sub, 'звук.lwv')
        self.info = _tone_lwv(self.src, 2.0)
        self.roots = [os.path.join(self.d, 'stage')]
        self.calls = []
        if msagent._ansi_for_agent(msagent.real_path(self.d)) is None:
            self.skipTest('the temp folder has no ANSI form here, so nothing can be staged in it')

    def _fake_run(self, rc=0, summary=None):
        def run(args, timeout, cancel=None):
            audio = args[args.index('--audio') + 1] if '--audio' in args else None
            self.calls.append({'args': list(args), 'outer': timeout, 'cancel': cancel,
                               'audio_exists': bool(audio and os.path.isfile(audio))})
            return rc, [dict(summary or {'ok': True, 'speak_ms': 2000.0, 'hr': '0x00000000'})], ''
        return mock.patch.object(msagent, '_run', side_effect=run)

    def test_staged_copy_used_then_removed(self):
        with _force_staging(self.src), mock.patch.object(msagent, '_staging_roots', return_value=self.roots), \
                self._fake_run():
            r = msagent.speak('Merlin', audio=self.src, timeout=1)
        call = self.calls[0]
        audio = call['args'][call['args'].index('--audio') + 1]
        self.assertTrue(call['audio_exists'])                    # Agent got a real file...
        self.assertTrue(paths.ansi_ok(audio))                     # ...under an ANSI path
        self.assertTrue(os.path.basename(audio).startswith('vf_speak_'))
        self.assertEqual(r.audio_path, audio)
        self.assertFalse(os.path.exists(audio))                   # and it is gone afterwards
        self.assertEqual(os.listdir(self.roots[0]), [])
        # timeout raised to the sound's length + margin; the outer guard covers it
        t = float(call['args'][call['args'].index('--timeout') + 1])
        self.assertAlmostEqual(t, 2.0 * 1.1 + msagent.TIMEOUT_MARGIN_S, places=3)
        self.assertEqual(r.timeout_s, t)
        self.assertGreater(call['outer'], t + 30)

    def test_pcm_audio_timeout_and_cleanup(self):
        pcm = np.zeros(8000 * 90, np.int16)                       # 90 s of (silent) audio
        with self._fake_run():
            r = msagent.speak('Merlin', 'la la', audio=(pcm, 8000), timeout=60)
        t = float(self.calls[0]['args'][self.calls[0]['args'].index('--timeout') + 1])
        self.assertAlmostEqual(t, 99 + msagent.TIMEOUT_MARGIN_S, places=3)
        self.assertTrue(self.calls[0]['audio_exists'])
        self.assertFalse(os.path.exists(r.audio_path))            # the temporary LWV is removed too

    def test_text_only_timeout(self):
        with self._fake_run():
            msagent.speak('Merlin', ' '.join(['word'] * 300), timeout=60)
        args = self.calls[0]['args']
        self.assertNotIn('--audio', args)
        self.assertGreater(float(args[args.index('--timeout') + 1]), 180)

    def test_unopenable_file_is_named_in_the_error(self):
        bad = {'ok': False, 'error': 'speak request failed', 'hr': '0x80070003'}
        with _force_staging(self.src), mock.patch.object(msagent, '_staging_roots', return_value=self.roots), \
                self._fake_run(5, bad):
            r = msagent.speak('Merlin', audio=self.src)
            with self.assertRaises(EngineError) as cm:
                msagent.speak('Merlin', audio=self.src, check=True)
        self.assertFalse(r.ok)
        self.assertIn('could not open the sound file', r.error)
        self.assertIn('path not found', r.error)
        self.assertIn(r.audio_path, r.error)
        self.assertEqual(r.summary['agent_error'], 'speak request failed')
        self.assertIn('could not open the sound file', str(cm.exception))
        self.assertEqual(os.listdir(self.roots[0]), [])

    def test_other_failures_keep_agents_message(self):
        with self._fake_run(4, {'ok': False, 'error': 'character not found', 'hr': '0x80004005'}):
            r = msagent.speak('NoSuchCharacter', audio=self.src)
        self.assertEqual(r.error, 'character not found')


class TestCancel(unittest.TestCase):
    """Cancel stops the character, and one performance never overlaps another (round 4, item 9)."""
    OK = {'ok': True, 'speak_ms': 10.0, 'hr': '0x00000000'}

    def test_cancel_is_handed_to_agentspeak(self):
        stop = lambda: False                                               # noqa: E731
        with mock.patch.object(msagent, '_run', return_value=(0, [dict(self.OK)], '')) as run:
            r = msagent.speak('Merlin', 'Hi', cancel=stop)
        self.assertTrue(r.ok)
        self.assertIs(run.call_args[0][2], stop)

    def test_one_performance_at_a_time(self):
        spans, lock = [], threading.Lock()

        def run(args, timeout, cancel=None):
            a = time.monotonic()
            time.sleep(0.3)
            with lock:
                spans.append((a, time.monotonic()))
            return 0, [dict(self.OK)], ''
        with mock.patch.object(msagent, '_run', side_effect=run):
            ts = [threading.Thread(target=msagent.speak, args=('Merlin', 'Hi %d' % i)) for i in range(3)]
            for th in ts:
                th.start()
            for th in ts:
                th.join(10)
        spans.sort()
        self.assertEqual(len(spans), 3)
        for (a0, a1), (b0, b1) in zip(spans, spans[1:]):
            self.assertGreaterEqual(b0, a1)                                # the next starts after the last ends

    def test_cancel_while_waiting_for_the_one_before(self):
        self.assertTrue(msagent._PERFORMANCE.acquire(timeout=5))             # a performance is running
        try:
            with mock.patch.object(msagent, '_run', side_effect=AssertionError('must not start')):
                t0 = time.monotonic()
                r = msagent.speak('Merlin', 'Hi', cancel=lambda: time.monotonic() - t0 > 0.2)
        finally:
            msagent._PERFORMANCE.release()
        self.assertFalse(r.ok)
        self.assertEqual((r.returncode, r.error), (7, 'stopped'))
        self.assertLess(time.monotonic() - t0, 3)

    def test_old_agentspeak_is_left_to_finish(self):
        done = subprocess.CompletedProcess([], 0, '{"ok": true}\n', '')
        with mock.patch.object(msagent, '_require_exe', return_value='agentspeak.exe'), \
                mock.patch.object(msagent, '_supports_stop', return_value=False), \
                mock.patch.object(msagent.subprocess, 'run', return_value=done) as run, \
                mock.patch.object(msagent, '_run_cancellable', side_effect=AssertionError('no stop event')):
            rc, lines, _err = msagent._run(['speak'], 30, lambda: True)
        self.assertEqual((rc, lines), (0, [{'ok': True}]))
        self.assertNotIn('--stop-event', run.call_args[0][0])

    @unittest.skipUnless(os.name == 'nt', 'Windows events')
    def test_stop_event_reaches_the_process(self):
        with mock.patch.object(msagent, '_require_exe', return_value='agentspeak.exe'), \
                mock.patch.object(msagent, '_supports_stop', return_value=True), \
                mock.patch.object(msagent, '_run_cancellable', return_value=(0, '', '')) as rc_:
            msagent._run(['speak', '--char', 'Merlin'], 30, lambda: False)
        cmd = rc_.call_args[0][0]
        self.assertEqual(cmd[-2], '--stop-event')
        # a stand-in for agentspeak that waits on the named event as agentspeak does
        child = ('import ctypes, sys\n'
                 'from ctypes import wintypes\n'
                 'k = ctypes.WinDLL("kernel32")\n'
                 'k.OpenEventW.restype = wintypes.HANDLE\n'
                 'k.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]\n'
                 'k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]\n'
                 'h = k.OpenEventW(0x00100000, False, sys.argv[1])\n'
                 'sys.exit(3 if not h else 7 if k.WaitForSingleObject(h, 20000) == 0 else 6)\n')
        stop = msagent._StopEvent()
        try:
            self.assertTrue(stop.handle)
            t0 = time.monotonic()
            rc, _out, _err = msagent._run_cancellable([sys.executable, '-I', '-c', child, stop.name], 30,
                                                      lambda: time.monotonic() - t0 > 0.5, stop)
        finally:
            stop.close()
        self.assertEqual(rc, 7)                                            # it saw the event and stopped
        self.assertLess(time.monotonic() - t0, 10)


def _live_ok():
    return os.name == 'nt' and not FAST and not NO_AGENT and msagent.available(build=False)


@unittest.skipUnless(_live_ok(), 'needs MS Agent + agentspeak.exe (skipped with VOICEFORGE_FAST=1 / VOICEFORGE_NO_AGENT=1)')
class TestLive(unittest.TestCase):
    def test_version_and_info(self):
        self.assertEqual(msagent.version()['agent_version'], '2.0')
        names = [c['name'].lower() for c in msagent.characters()]
        if 'merlin' not in names:
            self.skipTest('Merlin.acs not installed')
        info = msagent.character_info('Merlin')
        self.assertEqual(info['name'], 'Merlin')
        self.assertIn('Show', info['animations'])
        self.assertTrue(info['tts_mode'].startswith('{'))

    def test_lwv_drives_the_mouth(self):
        if 'merlin' not in [c['name'].lower() for c in msagent.characters()]:
            self.skipTest('Merlin.acs not installed')
        sr, seg = 22050, 11025
        t = np.arange(seg * 6) / sr
        pcm = (0.4 * np.sin(2 * np.pi * 180 * t) * 32767).astype(np.int16)
        moving = {'phones': [{'start': seg * i, 'end': seg * (i + 1), 'mouth': m} for i, m in enumerate([0, 4, 6, 2, 5, 0])]}
        still = {'phones': [{'start': 0, 'end': len(pcm), 'ipa': 'm'}]}
        with tempfile.TemporaryDirectory() as d:
            r1 = msagent.speak('Merlin', audio=(pcm, sr), timeline=moving, position=(200, 200),
                               capture_dir=os.path.join(d, 'a'), capture_ms=30, hold_ms=100, timeout=30)
            r2 = msagent.speak('Merlin', audio=(pcm, sr), timeline=still, position=(200, 200),
                               capture_dir=os.path.join(d, 'b'), capture_ms=30, hold_ms=100, timeout=30)
            self.assertTrue(r1.ok, r1.stderr)
            self.assertTrue(r2.ok, r2.stderr)
            self.assertGreater(r1.speak_ms, 2500)                 # the 3 s sound really played
            a1, a2 = msagent.mouth_activity(r1), msagent.mouth_activity(r2)
            self.assertGreaterEqual(a1['distinct'], 4, a1)         # closed, wide4, narrow, wide2, medium
            self.assertEqual(a2['changed_frames'], 0, a2)          # all 'm': the mouth stays put

    def test_cancel_stops_the_character(self):
        if 'merlin' not in [c['name'].lower() for c in msagent.characters()]:
            self.skipTest('Merlin.acs not installed')
        if not msagent._supports_stop(msagent.exe_path(build=False)):
            self.skipTest('this agentspeak.exe predates --stop-event (rebuild tools/agentspeak)')
        t0 = time.monotonic()
        r = msagent.speak('Merlin', 'This sentence is long, and Merlin says it again and again. ' * 10,
                          position=(200, 200), hold_ms=0, timeout=120, cancel=lambda: time.monotonic() - t0 > 4)
        took = time.monotonic() - t0
        self.assertEqual((r.returncode, r.error), (7, 'stopped'), r.stderr)
        self.assertLess(took, 4 + msagent.STOP_GRACE_S)                     # not the minute the text takes
        hidden = [e for e in r.events if e.get('event') == 'VisibleState' and e.get('visible') == 0]
        self.assertTrue(hidden, r.events)                                  # and the character went away

    def test_tts_mode(self):
        if 'genie' not in [c['name'].lower() for c in msagent.characters()]:
            self.skipTest('Genie.acs not installed')
        r = msagent.speak('Genie', 'Testing one two.', tts_mode_guid='{C5C35D60-DA44-11D1-B1F1-0000F803E456}',
                          language=1033, pitch=110, speed=170, position=(200, 200), hold_ms=0, timeout=30)
        if not r.ok and 'SetTTSModeID' in (r.error or ''):
            self.skipTest('Microsoft Sam is not installed')
        self.assertTrue(r.ok, r.stderr)
        self.assertEqual(r.character.get('tts_mode', '').upper(), '{C5C35D60-DA44-11D1-B1F1-0000F803E456}')


@unittest.skipUnless(_live_ok(), 'needs MS Agent + agentspeak.exe (skipped with VOICEFORGE_FAST=1 / VOICEFORGE_NO_AGENT=1)')
class TestLiveSoundFiles(unittest.TestCase):
    """Regression tests for the round-3 checker findings, in the real MS Agent (Merlin)."""
    KW = dict(position=(200, 200), balloon=False, hold_ms=100)     # no fast_show: it leaves no 'pre' (rest) frames

    def setUp(self):
        if 'merlin' not in [c['name'].lower() for c in msagent.characters()]:
            self.skipTest('Merlin.acs not installed')
        self.d = tempfile.mkdtemp(prefix='vf_test_agent_')
        self.addCleanup(shutil.rmtree, self.d, True)

    def _speak(self, path, name, **kw):
        args = dict(self.KW, capture_dir=os.path.join(self.d, 'cap_' + name), capture_ms=30, timeout=20)
        args.update(kw)
        return msagent.speak('Merlin', audio=path, **args)

    def test_staged_non_ansi_file_plays_and_is_removed(self):
        sub = os.path.join(self.d, NON_ANSI)
        os.makedirs(sub)
        src = os.path.join(sub, 'звук.lwv')
        _tone_lwv(src, 1.0)
        with _force_staging(src):
            r = self._speak(src, 'staged', capture_dir=None)
        self.assertTrue(r.ok, (r.error, r.stderr))
        self.assertIn('vf_speak_', r.audio_path)
        self.assertTrue(paths.ansi_ok(r.audio_path))
        self.assertFalse(os.path.exists(r.audio_path))

    def test_file_in_the_work_folder_plays(self):
        # in a packaged (MSIX) host this folder is redirected, and Agent needs the real path
        d = os.path.join(paths.work_dir(), 'agent')
        os.makedirs(d, exist_ok=True)
        fd, p = tempfile.mkstemp(prefix='vf_test_', suffix='.lwv', dir=d)
        os.close(fd)
        self.addCleanup(msagent._remove, p)
        _tone_lwv(p, 1.0)
        r = self._speak(p, 'work', capture_dir=None)
        self.assertTrue(r.ok, (r.error, r.stderr, r.audio_path))

    def test_long_sound_is_not_cut_off(self):
        p = os.path.join(self.d, 'long.lwv')
        _tone_lwv(p, 6.0, mouths=(4, 0) * 6)
        r = self._speak(p, 'long', capture_dir=None, timeout=2)
        self.assertTrue(r.ok, (r.error, r.stderr))
        self.assertGreater(r.speak_ms, 5500)
        self.assertGreater(r.timeout_s, 6)

    def test_last_mark_list_wins(self):
        from tests.test_agent_lwv import MOVING, STILL, multi_wpmk
        sr = 11025
        pcm = (0.4 * np.sin(2 * np.pi * 170 * np.arange(int(sr * 1.6)) / sr) * 32767).astype(np.int16)
        res = {}
        for name, lists in (('still_moving', [{'phones': STILL}, {'phones': MOVING}]),
                            ('moving_still', [{'phones': MOVING}, {'phones': STILL}])):
            p = os.path.join(self.d, name + '.lwv')
            with open(p, 'wb') as f:
                f.write(multi_wpmk(pcm, sr, lists))
            r = self._speak(p, name)
            self.assertTrue(r.ok, (r.error, r.stderr))
            res[name] = (msagent.mouth_activity(r)['changed_frames'], len(set(lwv.read_lwv(p).mouth_track())))
        self.assertGreater(res['still_moving'][0], 5, res)       # Agent animates the LAST list...
        self.assertGreater(res['still_moving'][1], 1, res)       # ...and read_lwv predicts that
        self.assertEqual(res['moving_still'], (0, 1), res)

    def test_symbol_missing_from_the_table_still_moves_the_mouth(self):
        sr = 11025
        n = int(sr * 1.6)
        pcm = (0.4 * np.sin(2 * np.pi * 170 * np.arange(n) / sr) * 32767).astype(np.int16)
        tl = [{'start': n * i // 8, 'end': n * (i + 1) // 8, 'ipa': 'ʝ' if i % 2 else 'm'} for i in range(8)]
        p = os.path.join(self.d, 'jj.lwv')
        with self.assertLogs('voiceforge.agent.lwv', 'DEBUG'):
            info = lwv.write_lwv(p, pcm, sr, None, tl)
        self.assertIn(3, info.mouth_track())                     # ʝ written as j (wide3), not raw
        r = self._speak(p, 'jj')
        self.assertTrue(r.ok, (r.error, r.stderr))
        self.assertGreater(msagent.mouth_activity(r)['changed_frames'], 5)

    def test_unopenable_file_is_reported_clearly(self):
        missing = os.path.join(self.d, 'missing.lwv')
        src = os.path.join(self.d, 'x.lwv')
        _tone_lwv(src, 0.5)
        with mock.patch.object(msagent, 'agent_path', return_value=(missing, None)):
            r = self._speak(src, 'missing', capture_dir=None)
        self.assertFalse(r.ok)
        self.assertIn('could not open the sound file', r.error)
        self.assertIn(missing, r.error)


if __name__ == '__main__':
    unittest.main()
