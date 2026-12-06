"""Tests for voiceforge.perform.tags (closest SAPI 4 tagged text, ARCHITECTURE.md section 14).

* fast (stock voices, python front end; skipped until ``py -m voiceforge setup`` has built the
  front end's data): word-level differences, the tags each edit becomes,
  speed / volume wrapped around the word only, sentence vs word pitch placement, quarter-semitone
  pitch values;
* engine (Windows + sapi4render; VOICEFORGE_FAST=1 skips): the engine's rendering of the tagged
  text is much closer to the edited render than the plain text (word timing, F0), and a
  sentence-level pitch edit is reproduced almost exactly.

Run: ``py -X utf8 -m unittest tests.test_perform_tags -v``
"""
import math
import os
import sys
import unittest

from voiceforge.errors import ValidationError

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
TEXT = 'Hello there, how are you today? I am fine, thank you very much.'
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


def need_frontend():
    """Skip unless the offline front end's data is there. It is built on first run from the user's
    own engine (``py -m voiceforge setup``) and never distributed, so a clean clone has none."""
    from voiceforge import firstrun
    if firstrun.needed():
        raise unittest.SkipTest('offline front-end data not built yet (py -m voiceforge setup)')


def py_timeline(name='sam', text=TEXT):
    from voiceforge.perform.timeline import Timeline
    need_frontend()
    return Timeline.from_text(stock(name), text, engine='python')


class TestValues(unittest.TestCase):
    def test_best_pitch_hz(self):
        from voiceforge.ms.prosody import pitch_factor
        from voiceforge.perform.tags import best_pitch_hz
        self.assertEqual(best_pitch_hz(100, 1.0), 100)
        for f in (0.7, 1.1, 1.25, 1.6):
            hz = best_pitch_hz(100, f)
            got = pitch_factor(hz) / pitch_factor(100)
            self.assertLess(abs(12 * math.log2(got / f)), 0.25 + 1e-9)        # quarter-semitone steps
        self.assertEqual(best_pitch_hz(100, 5.0), 200)                     # range end
        self.assertEqual(best_pitch_hz(100, 0.1), 50)

    def test_param_help(self):
        from voiceforge.perform.tags import PARAMS
        for k, spec in PARAMS.items():
            self.assertTrue(spec.get('help'), k)


class TestWordChanges(unittest.TestCase):
    def test_unedited(self):
        from voiceforge.perform.tags import to_tagged_text, word_changes
        tl = py_timeline()
        for r in word_changes(tl):
            self.assertAlmostEqual(r['pitch'], 1.0)
            self.assertAlmostEqual(r['stretch'], 1.0)
            self.assertAlmostEqual(r['volume'], 1.0)
            self.assertEqual(r['pause_before'], 0.0)
        self.assertEqual(to_tagged_text(tl), TEXT)

    def test_edits_detected(self):
        from voiceforge.perform.tags import word_changes
        tl = py_timeline()
        tl.set_word_pitch(4, 1.3)
        tl.stretch(1.4, word=5)
        tl.insert_pause(0.3, after_word=1)
        tl.set_volume(0.6, word=9)
        tl.set_emphasis(7, mode='model')
        rows = word_changes(tl)
        self.assertAlmostEqual(rows[4]['pitch'], 1.3, delta=0.01)
        self.assertAlmostEqual(rows[5]['stretch'], 1.4, delta=0.01)
        self.assertAlmostEqual(rows[2]['pause_before'], 0.3, delta=1e-6)
        self.assertAlmostEqual(rows[9]['volume'], 0.6, delta=1e-3)
        self.assertEqual(rows[7]['emphasis'], 1.0)
        # the emphasis contour itself is not counted as a pitch edit (it becomes \Emp\)
        self.assertAlmostEqual(rows[7]['pitch'], 1.0, delta=0.01)
        self.assertAlmostEqual(rows[8]['pitch'], 1.0, delta=0.01)


class TestTagText(unittest.TestCase):
    def test_tags(self):
        from voiceforge.perform.tags import to_tagged_text
        tl = py_timeline()
        tl.set_word_pitch(4, 1.3)
        tl.stretch(1.4, word=5)
        tl.insert_pause(0.3, after_word=1)
        tl.set_volume(0.6, word=9)
        tl.set_emphasis(7, mode='model')
        s = to_tagged_text(tl)
        self.assertIn('there, \\Pau=300\\ how', s)
        self.assertNotIn('\\Emp\\ you', s)                        # a raised word alone: no \Emp\ by default
        self.assertIn('\\Emp\\ you', to_tagged_text(tl, raise_to_emphasis=1.15))
        self.assertIn('\\Spd=107\\ today\\Spd=150\\?', s)          # speed wraps the word, not the pause
        self.assertIn('\\Emp\\ am', s)
        self.assertIn('\\Vol=39321\\ thank\\Vol=65535\\', s)
        self.assertNotIn('\\Pit=', s)
        plain = s
        for tag in ('\\Pau=300\\ ', '\\Emp\\ ', '\\Spd=107\\ ', '\\Spd=150\\', '\\Vol=39321\\ ', '\\Vol=65535\\', '\\Pit=100\\ '):
            plain = plain.replace(tag, '')
        self.assertEqual(plain, TEXT)

    def test_pitch_modes(self):
        from voiceforge.perform.tags import to_tagged_text
        tl = py_timeline()
        for w in range(6, 13):
            tl.set_word_pitch(w, 1.25)
        s = to_tagged_text(tl)
        import re
        from voiceforge.ms.prosody import pitch_factor
        m = re.search(r'today\? \\Pit=(\d+)\\ I am', s)
        self.assertIsNotNone(m, s)
        self.assertAlmostEqual(pitch_factor(int(m.group(1))), 2 ** (15 / 48))   # closest step to 1.25
        self.assertTrue(s.endswith('\\Pit=100\\'))                 # restored for the next line
        self.assertEqual(s.count('\\Pit='), 2)
        tl2 = py_timeline()
        tl2.set_word_pitch(3, 1.4)
        w = to_tagged_text(tl2, pitch='word')
        self.assertIn('\\Pit=', w.split('are')[0])
        self.assertNotIn('\\Pit=', to_tagged_text(tl2, pitch='none'))
        with self.assertRaises(ValidationError):
            to_tagged_text(tl2, pitch='bogus')


class TestCompare(unittest.TestCase):
    def test_duration_error_sees_trailing_pauses(self):
        """Word starts / ends miss a pause after the last word; duration_err_ms does not."""
        from voiceforge.perform.tags import compare
        a = py_timeline()
        b = a.copy()
        b.insert_pause(0.0375, after_word=len(b.words) - 1)
        m = compare(a, b)
        self.assertEqual(m['word_start_mae_ms'], 0.0)
        self.assertEqual(m['word_end_mae_ms'], 0.0)
        self.assertAlmostEqual(m['duration_err_ms'], 37.5, delta=0.1)


@unittest.skipUnless(engine_available(), 'needs Windows + sapi4render + msttssyn.dll (and not VOICEFORGE_FAST)')
class TestEngine(unittest.TestCase):
    def test_timing_only_exactness(self):
        """What 'timing-only edits are exact' really covers (docs/PERFORMANCE.md 3):
        * a whole-number wpm (Sam 150 / 1.25 = 120) on a word inside the sentence: exact;
        * the same on the sentence's LAST word: the words are exact, but the engine also scales the
          15 ms SIL before the final pause (18.75 ms), which duration_err_ms shows;
        * a factor without a whole-number wpm (Mary 170 / 1.3 = 130.8 -> 131) over a whole sentence:
          a little drift (measured 0.4 ms word starts, 4 ms in total with the final SIL)."""
        from voiceforge.perform.timeline import Timeline
        text = 'Please open the door and let the cat outside now.'
        tl = Timeline.from_text('sam', text)
        tl.stretch(1.25, word=3)
        m = tl.measure_tagged()
        self.assertIn('\\Spd=120\\', m['tagged'])
        self.assertEqual(m['word_start_mae_ms'], 0.0)
        self.assertLess(m['duration_err_ms'], 0.05)
        tl = Timeline.from_text('sam', text)
        tl.stretch(1.25, word=len(tl.words) - 1)
        m = tl.measure_tagged()
        self.assertEqual(m['word_start_mae_ms'], 0.0)
        self.assertAlmostEqual(m['duration_err_ms'], 3.75, delta=0.1)
        tl = Timeline.from_text('mary', 'We will meet again on the first day of spring.')
        tl.stretch(1.3, start=0.0, end=tl.duration, include_pauses=False)
        m = tl.measure_tagged()
        self.assertIn('\\Spd=131\\', m['tagged'])
        self.assertGreater(m['word_start_mae_ms'], 0.0)
        self.assertLess(m['word_start_mae_ms'], 5.0)
        self.assertGreater(m['duration_err_ms'], 1.0)
        self.assertLess(m['duration_err_ms'], 10.0)

    def test_measure_edits(self):
        from voiceforge.perform.timeline import Timeline
        tl = Timeline.from_text('sam', TEXT)
        tl.set_word_pitch(4, 1.3)
        tl.stretch(1.4, word=5)
        tl.insert_pause(0.3, after_word=1)
        tl.set_emphasis(7)
        tl.set_volume(0.6, word=9)
        m = tl.measure_tagged()
        self.assertEqual(m['words'], 13)
        self.assertLess(m['word_start_mae_ms'], 40)                # measured 19 ms
        self.assertLess(m['word_start_mae_ms'], 0.2 * m['baseline']['word_start_mae_ms'])
        self.assertLess(m['word_f0_rms_semitones'], m['baseline']['word_f0_rms_semitones'])
        self.assertGreater(m['f0_contour_corr'], m['baseline']['f0_contour_corr'])

    def test_sentence_pitch_close(self):
        from voiceforge.perform.timeline import Timeline
        tl = Timeline.from_text('mary', TEXT)
        for w in range(6, 13):
            tl.set_word_pitch(w, 1.25)
        m = tl.measure_tagged()
        self.assertIn('\\Pit=', m['tagged'])
        self.assertLess(m['word_start_mae_ms'], 10)
        self.assertLess(m['word_f0_rms_semitones'], 0.6)
        self.assertGreater(m['f0_contour_corr'], 0.97)


if __name__ == '__main__':
    unittest.main()
