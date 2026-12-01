"""Tests for the L&H TTS3000 TEXT route without SAPI or registry: voiceforge.lh.runtime (virtual registry) and
voiceforge.engines.lhharness.render_text_direct (tools/lhtext).

RuntimeTests need only the extracted pack.  The engine classes run the pack's TTS3000 runtime through
tools/lhtext (32-bit, Windows); the fidelity class also needs sapi4render and the INSTALLED TTS3000 engine as the
reference.  Engine classes are skipped when unavailable or when VOICEFORGE_FAST=1."""
import os
import shutil
import subprocess
import tempfile
import unittest
import wave

import numpy as np

from voiceforge import paths
from voiceforge.engines import lhharness as H
from voiceforge.errors import EngineError, ValidationError
from voiceforge.lh import runtime as R
from voiceforge.lh.voicefont import VoiceFont

FAST = os.environ.get('VOICEFORGE_FAST') == '1'


def runtime(code='eng'):
    try:
        return R.LanguageRuntime.find(code)
    except EngineError as e:
        raise unittest.SkipTest(str(e))


def lhtext():
    if FAST:
        raise unittest.SkipTest('VOICEFORGE_FAST=1')
    if not H.direct_available(language='eng'):
        raise unittest.SkipTest('tools/lhtext or the extracted L&H runtime is not available')


class RuntimeTests(unittest.TestCase):
    def test_language_lookup(self):
        for name in ('eng', 'ENG_GB', 'British English', 'en', 'english'):
            self.assertEqual(R.language(name).code, 'eng')
        self.assertEqual(R.language('de').code, 'ged')
        self.assertEqual(R.language('Russian').g2p_key, 'RUR_N')
        with self.assertRaises(EngineError):
            R.language('klingon')

    def test_clsid_family(self):
        li = R.language('eng')
        self.assertEqual([li.clsid(i)[1:9] for i in range(4)], ['227A0E40', '227A0E41', '227A0E42', '227A0E43'])

    def test_voice_clsids_match_the_dlls(self):
        for code, li in R.LANGUAGES.items():
            try:
                rt = R.LanguageRuntime.find(code)
            except EngineError:
                continue
            for i, g in enumerate(('female', 'male')):
                self.assertEqual(VoiceFont.load(rt.files[g]).clsid.upper(), li.clsid(i).upper(), (code, g))

    def test_registry_text(self):
        rt = runtime()
        txt = rt.registry_text()
        self.assertIn('ROOT HKLM\\SOFTWARE\\L&H', txt)
        self.assertIn('VAL British English=%s' % rt.files['core'], txt)
        self.assertIn('VAL Carol=', txt)
        self.assertIn('VAL Peter=', txt)
        only = rt.registry_text(voices={'male': rt.files['male']}, only='male')
        self.assertNotIn('VAL Carol=', only)
        self.assertIn('VAL Peter=', only)
        with self.assertRaises(EngineError):
            rt.registry_text(voices={'male': 'C:\\' + 'x' * 100 + '.dll'})
        with self.assertRaises(EngineError):
            rt.registry_text(only='robot')

    def test_registry_text_extras(self):
        try:
            rt = R.LanguageRuntime.find('jpj')
        except EngineError as e:
            raise unittest.SkipTest(str(e))
        txt = rt.registry_text()
        self.assertIn('TPP\\JPN_J\\PARSER', txt)
        self.assertIn('VAL TTS Version=V6.0\n', txt)

    def test_staging(self):
        rt = runtime()
        tmp = tempfile.mkdtemp(prefix='vf_rt_')
        try:
            st = rt.staged(base=tmp)
            self.assertFalse(st.needs_staging())
            for role, p in st.files.items():
                self.assertTrue(os.path.isfile(p), role)
                self.assertEqual(os.path.getsize(p), os.path.getsize(rt.files[role]))
            again = rt.staged(base=tmp)                     # an up-to-date copy is reused
            self.assertEqual(again.files, st.files)
            long_dll = os.path.join(tmp, 'd' * 90, 'v.dll')
            os.makedirs(os.path.dirname(long_dll))
            shutil.copyfile(rt.files['male'], long_dll)
            sp = R.stage_voice(long_dll, st, tmp)
            self.assertLessEqual(len(sp), R.MAX_PATH_CHARS)
            self.assertTrue(os.path.isfile(sp))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_incomplete_folder(self):
        tmp = tempfile.mkdtemp(prefix='vf_rt_')
        try:
            with self.assertRaises(EngineError) as cm:
                R.LanguageRuntime.find('eng', tmp)
            self.assertIn('ENGCT160.dll', str(cm.exception))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class DirectRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        lhtext()
        cls.rt = runtime()
        cls.tmp = tempfile.mkdtemp(prefix='vf_lhtext_')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_render_and_p2tic(self):
        r = H.render_text_direct('Hello world.', 'eng', 'male', dump_p2tic=True)
        self.assertEqual(r.rate, 11025)
        self.assertGreater(len(r.pcm), 5000)
        self.assertEqual(r.mode, {'volume': 9, 'speaker': 1, 'speed': 5, 'pitch': 5, 'silence': 2, 'm6': 2})
        self.assertEqual(r.raw['regguard_blocked'], 0)
        self.assertEqual(len(r.p2tic), 1)
        call = r.p2tic[0]
        self.assertIn('hello', call['a3'])                      # the orthography track
        self.assertIn("'", call['a2'])                          # stress marks in the phone string
        self.assertEqual(len(call['dur']), len(call['phones']))
        # the dumped tracks reproduce the voice's durations through vfharness
        if H.available():
            hr = H.render_phones(self.rt.files['male'], call['a2'], a1=call['a1'], a3=call['a3'], a4=call['a4'],
                                 a5=call['a5'])
            self.assertEqual(hr.total_tics, call['total_tics'])
            self.assertEqual([d for _, d in hr.phones], call['dur'])

    def test_deterministic_and_gender(self):
        a = H.render_text_direct('Good morning.', 'eng', 'female')
        b = H.render_text_direct('Good morning.', 'eng', 'female')
        c = H.render_text_direct('Good morning.', 'eng', 'male')
        self.assertEqual(a.pcm.tobytes(), b.pcm.tobytes())
        self.assertNotEqual(a.pcm.tobytes(), c.pcm.tobytes())

    def test_steps_and_inline_commands(self):
        base = H.render_text_direct('Testing the steps.', 'eng', 'male')
        slow = H.render_text_direct('Testing the steps.', 'eng', 'male', speed=1)
        self.assertGreater(len(slow.pcm), len(base.pcm) * 1.3)
        esc = H.render_text_direct('\x1bR1 Testing the steps.', 'eng', 'male')
        self.assertGreater(len(esc.pcm), len(base.pcm) * 1.3)
        with self.assertRaises(ValidationError):
            H.render_text_direct('x', 'eng', 'male', pitch=10)
        with self.assertRaises(ValidationError):
            H.render_text_direct('x', 'eng', 'male', speaker=0)
        with self.assertRaises(EngineError):
            H.render_text_direct('   ', 'eng', 'male')

    def test_custom_dll_long_and_non_ascii_paths(self):
        ref = H.render_text_direct('Path probe.', dll=self.rt.files['male'])
        for sub in ('caf\u00e9', 'x' * 80):
            d = os.path.join(self.tmp, sub)
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, 'Engvm160.dll')
            shutil.copyfile(self.rt.files['male'], p)
            r = H.render_text_direct('Path probe.', dll=p)
            self.assertEqual(r.pcm.tobytes(), ref.pcm.tobytes(), sub)
            self.assertEqual((r.language, r.gender), ('eng', 'male'))

    def test_wrong_language_and_broken_dll(self):
        try:
            ged = R.LanguageRuntime.find('ged').files['male']
        except EngineError as e:
            raise unittest.SkipTest(str(e))
        with self.assertRaises(EngineError):
            H.render_text_direct('Hello.', 'eng', dll=ged)
        bad = os.path.join(self.tmp, 'Engvm160_trunc.dll')
        with open(self.rt.files['male'], 'rb') as f:
            data = f.read()
        with open(bad, 'wb') as f:
            f.write(data[:len(data) // 3])
        with self.assertRaises(EngineError):
            H.render_text_direct('Hello.', dll=bad, preflight=False)

    def test_render_text_routes(self):
        pcm, rate = H.render_text(self.rt.files['male'], 'One route.')
        r = H.render_text_direct('One route.', dll=self.rt.files['male'])
        self.assertEqual(pcm.tobytes(), r.pcm.tobytes())
        with self.assertRaises(EngineError):
            H.render_text(self.rt.files['male'], 'x', route='other')
        # text_route() names the route render_text takes (here: direct, lhtext is available)
        self.assertEqual(H.text_route(self.rt.files['male']), 'direct')
        self.assertEqual(H.text_route(self.rt.files['male'], clsid='{X}'), 'sapi')
        self.assertIn('lhtext', H.ROUTE_LABELS['direct'])

    def test_long_text_is_not_cut_silently(self):
        # regression: lhtext stops at --max-seconds and reported "truncated", which Python ignored
        text = 'This sentence is a little longer than one second of speech. ' * 3
        with self.assertRaisesRegex(EngineError, 'longer than 1 s'):
            H.render_text_direct(text, 'eng', 'male', max_seconds=1)
        with self.assertLogs('voiceforge.engines.lhharness', 'WARNING'):
            r = H.render_text_direct(text, 'eng', 'male', max_seconds=1, allow_truncated=True)
        self.assertTrue(r.truncated)
        self.assertEqual(len(r.pcm), r.rate)
        self.assertFalse(H.render_text_direct('Short.', 'eng', 'male').truncated)
        with self.assertRaises(ValidationError):
            H.render_text_direct('x', 'eng', 'male', max_seconds=0)

    def test_lh_speak_helper(self):
        from voiceforge import lh
        pcm, rate = lh.speak('Hallo.', 'ged/female')
        self.assertEqual(rate, 11025)
        self.assertGreater(len(pcm), 1000)
        # every voice form parse_voice accepts (regression: 'eng-male' raised EngineError)
        ref, _ = lh.speak('Hi.', 'eng/male')
        for v in ('eng-male', 'English male', 'en-GB/male', 'eng'):
            pcm, _ = lh.speak('Hi.', v)
            self.assertEqual(pcm.tobytes(), ref.tobytes(), v)
        with self.assertRaises(ValidationError):
            lh.speak('Hi.', 'eng/robot')


def yin_f0(pcm: np.ndarray, rate: int, fmin: float = 50.0, fmax: float = 600.0) -> np.ndarray:
    """Frame-wise F0 (Hz) of the voiced, loud frames (YIN, threshold 0.15; vectorised over frames)."""
    x = np.asarray(pcm, float)
    n = int(0.03 * rate)
    tmin, tmax = int(rate / fmax), int(rate / fmin)
    starts = np.arange(0, len(x) - n - tmax, n // 2)
    if not len(starts):
        return np.zeros(0)
    fr = x[starts[:, None] + np.arange(n + tmax)[None, :]]
    fr = fr[np.sqrt((fr[:, :n] ** 2).mean(1)) >= 800]
    d = np.zeros((len(fr), tmax + 1))
    for t in range(1, tmax + 1):
        d[:, t] = ((fr[:, :n] - fr[:, t:t + n]) ** 2).sum(1)
    cm = np.ones_like(d)
    cm[:, 1:] = d[:, 1:] * np.arange(1, tmax + 1) / np.maximum(np.cumsum(d[:, 1:], 1), 1e-9)
    out = []
    for row in cm:
        c = np.where(row[tmin:] < 0.15)[0]
        if len(c):
            t = tmin + c[0]
            while t + 1 <= tmax and row[t + 1] < row[t]:
                t += 1
            out.append(rate / t)
    return np.array(out)


class PitchStepTests(unittest.TestCase):
    """The tune pitch step size per language (regression: Japanese steps are 3 semitones, not 2)."""

    @classmethod
    def setUpClass(cls):
        lhtext()

    def test_step_size_per_language(self):
        from voiceforge.lh import backend as LB
        langs = R.available_languages()
        if not langs:
            raise unittest.SkipTest('no TTS3000 language in the extracted pack')
        for code in langs:
            text = LB.calibration_text(code)
            f0 = {}
            for b in (3, 5, 7):
                r = H.render_text_direct(text, code, 'male', pitch=b)
                f0[b] = float(np.median(yin_f0(r.pcm, r.rate)))
            for b in (3, 7):
                st = 12 * np.log2(f0[b] / f0[5])
                self.assertAlmostEqual(st, LB.step_semitones(code, b), delta=0.6, msg='%s step %d' % (code, b))


class FidelityTests(unittest.TestCase):
    """The direct route renders exactly what the installed engine renders through SAPI 4."""

    @classmethod
    def setUpClass(cls):
        lhtext()
        cls.sapi = paths.tool_exe('sapi4render', build=False)
        if not cls.sapi or not paths.installed_lh_dir():
            raise unittest.SkipTest('sapi4render or the installed L&H TTS3000 engine missing (reference)')
        cls.tmp = tempfile.mkdtemp(prefix='vf_lhfid_')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def sapi_render(self, clsid, text):
        tf = os.path.join(self.tmp, 't.txt')
        with open(tf, 'w', encoding='utf-8') as f:
            f.write(text)
        out = os.path.join(self.tmp, 'o.wav')
        r = subprocess.run([self.sapi, 'render', '--voice', clsid, '--text-file', tf, '--out', out],
                           capture_output=True, timeout=120)
        if r.returncode:
            self.skipTest('SAPI reference render failed: %s' % r.stderr[-200:])
        with wave.open(out) as w:
            return np.frombuffer(w.readframes(w.getnframes()), '<i2').copy()

    def test_bit_identical_to_installed_engine(self):
        cases = [('eng', 'male', 'This is a short test of the new voice.'),
                 ('eng', 'female', 'It costs 42 pounds, on the 3rd of May.'),
                 ('ged', 'male', 'Das ist ein kurzer Test der Stimme.'),
                 ('frf', 'female', 'Bonjour, comment allez-vous?'),
                 ('spe', 'male', 'Esta es una prueba corta de la voz.')]
        for code, g, text in cases:
            try:
                R.LanguageRuntime.find(code)
            except EngineError:
                continue
            with self.subTest(lang=code, gender=g):
                d = H.render_text_direct(text, code, g)
                s = self.sapi_render(R.LANGUAGES[code].clsid(1 if g == 'male' else 0), text)
                self.assertEqual(d.pcm.tobytes(), s.tobytes())


if __name__ == '__main__':
    unittest.main()
