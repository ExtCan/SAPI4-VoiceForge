"""Tests for voiceforge.ms.pipeline (speak / synthesize).

* 'python' works with numpy only and is deterministic;
* 'hybrid' (engine front end + the package's back end) reproduces the original engine's PCM
  EXACTLY: 3 sentences x Sam / Mary / Mike x 2 CFG variants each (Normal + an effect variant),
  CFG selections applied in order (skipped with VOICEFORGE_FAST=1 or without the engine);
* phone input (IPA bridge to the engine), rate / pitch, error handling.

Run: ``py -X utf8 -m unittest tests.test_ms_pipeline -v``
"""
import os
import sys
import unittest

import numpy as np

from voiceforge.ms import frontend as F
from voiceforge.ms import pipeline as PL
from tests import needs_frontend_data

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
_V = {}


def stock(name):
    if name not in _V:
        try:
            from voiceforge.ms import MSVoice
            _V[name] = MSVoice.stock(name)
        except Exception as e:
            raise unittest.SkipTest('stock voice %s not available: %s' % (name, e))
    return _V[name]


def engine_available() -> bool:
    if FAST or sys.platform != 'win32':
        return False
    try:
        from voiceforge.engines import sapi4
        return sapi4.available()
    except Exception:
        return False


@needs_frontend_data
class TestPython(unittest.TestCase):
    def test_python_path_all_voices(self):
        for vn in ('sam', 'mary', 'mike'):
            pcm, sr = PL.speak(stock(vn), 'Hello world, this is the python path.', engine='python')
            self.assertEqual(sr, 22050)
            self.assertEqual(pcm.dtype, np.int16)
            self.assertGreater(len(pcm), sr)                     # > 1 s of speech
            self.assertGreater(np.abs(pcm).max(), 1000)
            pcm2, _ = PL.speak(stock(vn), 'Hello world, this is the python path.', engine='python')
            self.assertTrue(np.array_equal(pcm, pcm2))

    def test_stock_name_and_variant(self):
        r = PL.synthesize('mary', 'Testing the hall.', engine='python', variant='Mary in Hall')
        self.assertEqual(r.engine, 'python')
        dry = PL.synthesize('mary', 'Testing the hall.', engine='python')
        self.assertEqual(len(r.pcm), len(dry.pcm))
        self.assertFalse(np.array_equal(r.pcm, dry.pcm))
        w = PL.synthesize('sam', 'Testing the whisper.', engine='python', variant=1)    # Sam Whisper
        self.assertFalse(np.array_equal(w.pcm, PL.synthesize('sam', 'Testing the whisper.', engine='python').pcm))

    def test_rate_pitch_volume(self):
        base = PL.synthesize('sam', 'One two three four five.', engine='python')
        fast = PL.synthesize('sam', 'One two three four five.', engine='python', rate=1.5)
        self.assertLess(len(fast.pcm), 0.8 * len(base.pcm))
        quiet = PL.synthesize('sam', 'One two three four five.', engine='python', volume=0.25)
        self.assertLess(np.abs(quiet.pcm).max(), 0.4 * np.abs(base.pcm).max())
        PL.synthesize('sam', 'One two three four five.', engine='python', pitch=0.8)

    def test_out_of_range_rate_pitch_ignored(self):
        """Like the engine (SpeedSet / PitchSet refuse and keep the default), the python path
        ignores a rate outside 30 words/min .. 3x base and a pitch outside base/2 .. 2x base.
        Before, rate 100 gave empty audio, rate 0.05 81 s and rate 1e-6 never returned."""
        t = 'The quick brown fox jumps over the lazy dog.'
        base = PL.synthesize('sam', t, engine='python')
        for kw in (dict(rate=100), dict(rate=0.05), dict(rate=1e-6), dict(pitch=4.0), dict(pitch=0.25)):
            r = PL.synthesize('sam', t, engine='python', **kw)
            with self.subTest(**kw):
                self.assertTrue(np.array_equal(r.pcm, base.pcm))
                self.assertTrue(any('ignored' in n for n in r.notes), r.notes)
        ok = PL.synthesize('sam', t, engine='python', rate=0.21)        # 32 wpm: accepted
        self.assertGreater(ok.seconds, 4 * base.seconds)
        self.assertFalse(any('ignored' in n for n in ok.notes))

    def test_very_low_voice_python(self):
        """Periods of 1024+ samples (two octaves down) used to crash map_period (IndexError)."""
        from voiceforge.ms import transform as T
        v = T.apply_design(stock('sam'), T.VoiceDesign(name='VF Low Test', pitch_scale=0.25))
        r = PL.synthesize(v, 'We were away a year ago.', engine='python')
        self.assertGreater(len(r.pcm), r.rate)
        self.assertGreater(np.abs(r.pcm.astype(int)).max(), 1000)

    def test_phones_input(self):
        ws = PL.words_from_phones('HH EH0 L OW1 # W ER1 L D .')
        self.assertEqual([w.phones for w in ws], [['HH', 'EH0', 'L', 'OW1'], ['W', 'ER1', 'L', 'D']])
        self.assertEqual(ws[-1].punct, '.')
        self.assertEqual(len(PL.words_from_phones(['HH', 'AY1', 'SIL', 'DH', 'EH1', 'R'])), 2)
        with self.assertRaises(Exception):
            PL.words_from_phones('HH XX1')
        r = PL.synthesize('sam', phones='HH EH0 L OW1 # W ER1 L D .', engine='python')
        self.assertGreater(len(r.pcm), 5000)
        r2 = PL.synthesize('sam', phones=F.text_to_phones('Hello world.'), engine='python')
        self.assertAlmostEqual(len(r2.pcm) / len(r.pcm), 1.0, delta=0.1)   # text features differ slightly
        self.assertEqual(PL.phones_to_ipa(ws), 'hɛloˈ wˈɚld.'.replace('loˈ', 'lˈo'))

    def test_empty_and_errors(self):
        pcm, sr = PL.speak('sam', '', engine='python')
        self.assertEqual(len(pcm), 0)
        self.assertEqual(sr, 22050)
        self.assertEqual(len(PL.speak('sam', '\\Pau=100\\', engine='python')[0]), 0)
        with self.assertRaises(ValueError):
            PL.speak('sam')
        with self.assertRaises(ValueError):
            PL.speak('sam', 'x', engine='nope')
        with self.assertRaises(ValueError):
            PL.speak('sam', 'x', rate=-1)
        with self.assertRaises(Exception):
            PL.speak('no-such-voice-name', 'x', engine='python')
        self.assertEqual(PL.strip_tags('a \\Pit=120\\ b \\Rst\\ c').split(), ['a', 'b', 'c'])

    def test_available(self):
        a = PL.available_engines()
        self.assertTrue(a['python'])
        self.assertIn('engine', a)


@unittest.skipUnless(engine_available(), 'original engine not available (or VOICEFORGE_FAST=1)')
class TestHybridEqualsEngine(unittest.TestCase):
    TEXTS = ['Hello world, this is a test. Is it 3:45 PM?',
             '\\Pit=150\\ Higher now. \\Spd=220\\ And faster. \\Pau=300\\ \\Rst\\ Back to normal!',
             'Whisper test \\Chr="Whisper"\\ now whispering \\Chr="Normal"\\ and normal again.']
    CASES = (('sam', None), ('sam', 'Sam Whisper'), ('mary', None), ('mary', 'Mary in Hall'),
             ('mike', None), ('mike', 'RoboSoft One'))

    def test_matrix(self):
        n = 0
        for vn, var in self.CASES:
            v = stock(vn)
            for t in self.TEXTS:
                e = PL.synthesize(v, t, engine='engine', variant=var)
                h = PL.synthesize(v, t, engine='hybrid', variant=var)
                with self.subTest(voice=vn, variant=var, text=t[:24]):
                    self.assertEqual(h.engine, 'hybrid')
                    self.assertGreater(len(e.pcm), 10000)
                    self.assertTrue(np.array_equal(e.pcm, h.pcm),
                                    'hybrid != engine (%d vs %d samples)' % (len(h.pcm), len(e.pcm)))
                n += 1
        self.assertEqual(n, 18)

    def test_rate_pitch_and_auto(self):
        v = stock('mike')
        e = PL.synthesize(v, 'Rate and pitch through the engine.', engine='engine', rate=1.3, pitch=0.9)
        h = PL.synthesize(v, 'Rate and pitch through the engine.', engine='hybrid', rate=1.3, pitch=0.9)
        self.assertTrue(np.array_equal(e.pcm, h.pcm))
        a = PL.synthesize(v, 'Automatic.', engine='auto')
        self.assertEqual(a.engine, 'engine')

    def test_rate_pitch_ranges_match_engine(self):
        """Out-of-range requests leave every path at its default (the engine refuses them), and
        rate / pitch are factors of the selected mode's base: RoboSoft One is 75 Hz / 130 wpm, so
        rate 1.5 means 195 wpm there (it used to send 1.5 x Mike's 170 = 255 wpm)."""
        t = 'The quick brown fox jumps over the lazy dog.'
        sam = stock('sam')
        e0 = PL.synthesize(sam, t, engine='engine')
        p0 = PL.synthesize(sam, t, engine='python')
        for kw in (dict(rate=10), dict(rate=0.05), dict(pitch=4.0), dict(pitch=0.45)):
            with self.subTest(**kw):
                self.assertTrue(np.array_equal(PL.synthesize(sam, t, engine='engine', **kw).pcm, e0.pcm))
                self.assertTrue(np.array_equal(PL.synthesize(sam, t, engine='python', **kw).pcm, p0.pcm))
        mike = stock('mike')
        e = PL.synthesize(mike, t, engine='engine', variant='RoboSoft One', rate=1.5)
        h = PL.synthesize(mike, t, engine='hybrid', variant='RoboSoft One', rate=1.5)
        p = PL.synthesize(mike, t, engine='python', variant='RoboSoft One', rate=1.5)
        e1 = PL.synthesize(mike, t, engine='engine', variant='RoboSoft One')
        self.assertTrue(np.array_equal(e.pcm, h.pcm))
        self.assertAlmostEqual(e.seconds / e1.seconds, 1 / 1.5, delta=0.05)
        self.assertAlmostEqual(p.seconds / e.seconds, 1.0, delta=0.06)

    def test_hybrid_donor_pitch_outside_sam_range(self):
        """The donor Sam refuses pitches above 200 Hz; the records are now asked for at 200 Hz and
        scaled, so a 250 Hz voice no longer speaks at Sam's 100 Hz."""
        from voiceforge.ms import MSVoice
        v = MSVoice.stock('mary')
        t = 'The quick brown fox jumps over the lazy dog.'
        f0s = {}
        for hz in (169, 250):
            v.base_pitch_hz = hz
            notes = []
            _, segs = PL._hybrid_donor(v, t, 'text', 1.0, 1.0, 1.0, None, notes)
            f0s[hz] = float(np.median([s.f0[-1] for s in segs if s.unit]))
        self.assertAlmostEqual(f0s[250] / f0s[169], 250 / 169.0, delta=0.05)

    def test_phones_via_ipa(self):
        ws = F.text_to_phones('Hello world, they go home now.')
        from voiceforge.engines import sapi4
        from voiceforge.ms.cart import rewrite_names
        r = sapi4.render(PL.phones_to_ipa(ws), voice_file=PL.resolve_voice('sam')[1], charset='ipa', dump_segments=True)
        self.assertEqual([s.name for s in r.segments.segments if s.unit], rewrite_names([p for w in ws for p in w.phones]))
        e = PL.synthesize('sam', phones=ws, engine='engine')
        self.assertGreater(len(e.pcm), 10000)

    def test_hybrid_fallback_note_comes_first_and_names_the_reason(self):
        """When the engine cannot load the voice, the hybrid result says so in its first note (the
        one the GUI status line shows), with the reason."""
        from unittest import mock
        from voiceforge.errors import EngineError
        v = stock('mary')
        with mock.patch.object(PL, '_run_engine', side_effect=EngineError('voice folder X cannot be opened')):
            r = PL.synthesize(v, 'Hello there.', engine='hybrid', rate=3.0)
        self.assertEqual(r.engine, 'hybrid')
        self.assertGreater(len(r.notes), 1)
        self.assertTrue(r.notes[0].startswith('hybrid: front end of stock Sam'), r.notes)
        self.assertIn('voice folder X cannot be opened', r.notes[0])

    def test_hybrid_donor_front_end(self):
        """When the engine cannot load the voice, hybrid rebuilds the segments from stock Sam's
        records; for stock Mary this must equal the engine's own rendering."""
        v = stock('mary')
        notes = []
        pcm, _ = PL._hybrid_donor(v, 'Hello world, this is a test.', 'text', 1.0, 1.0, 1.0, None, notes)
        e = PL.synthesize(v, 'Hello world, this is a test.', engine='engine')
        self.assertTrue(np.array_equal(pcm, e.pcm))


if __name__ == '__main__':
    unittest.main()
