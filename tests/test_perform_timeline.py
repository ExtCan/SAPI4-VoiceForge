"""Tests for voiceforge.perform.timeline (speech editor timeline, ARCHITECTURE.md section 14).

* fast (stock voices, python front end, no engine): edits change exactly what they say, exact
  phone lengths without rendering, drift-free fit_lengths, long-phone looping, undo / redo /
  reset, JSON round trip, LWV events;
* engine (Windows + sapi4render; VOICEFORGE_FAST=1 skips): an unedited timeline renders the
  original engine's PCM sample for sample (Sam, Mary), and engine emphasis equals the engine's own
  ``\\Emp\\`` render.

The python front end reads data built on first run from the user's own engine
(:mod:`voiceforge.firstrun`, never in the repository): tests that need it skip until
``py -m voiceforge setup`` has run; :class:`TestWithoutFrontEndData` checks what the user sees
before that (a clean clone).

Run: ``py -X utf8 -m unittest tests.test_perform_timeline -v``
"""
import contextlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

from voiceforge.errors import ValidationError

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
TEXT = 'Hello there, how are you today? I am fine.'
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


@contextlib.contextmanager
def no_frontend_data():
    """Run the block as in a clean clone: the front end reads an empty data folder (only the shipped
    prosody model). The front end's caches are cleared before and after."""
    from voiceforge import firstrun
    from voiceforge.ms import frontend
    with tempfile.TemporaryDirectory() as d:
        for n in firstrun.SHIPPED_FILES:
            src = os.path.join(frontend.DATA_DIR, n)
            if os.path.isfile(src):
                shutil.copy(src, d)
        firstrun.clear_caches()
        try:
            with mock.patch.object(frontend, 'DATA_DIR', d):
                yield d
        finally:
            firstrun.clear_caches()


def py_timeline(name='sam', text=TEXT):
    from voiceforge.perform.timeline import Timeline
    need_frontend()
    return Timeline.from_text(stock(name), text, engine='python')


class TestBasics(unittest.TestCase):
    def test_python_timeline(self):
        tl = py_timeline()
        self.assertEqual([w.text for w in tl.words], ['Hello', 'there', 'how', 'are', 'you', 'today', 'I', 'am', 'fine'])
        self.assertTrue(all(w.char_offset >= 0 and TEXT[w.char_offset:].startswith(w.text) for w in tl.words))
        self.assertTrue(all((p.word >= 0) == (p.unit != 0) for p in tl.phones))
        pcm, sr = tl.render()
        self.assertEqual(sr, 22050)
        self.assertEqual(pcm.dtype, np.int16)
        self.assertGreater(np.abs(pcm).max(), 1000)
        self.assertEqual(len(pcm), sum(tl.phone_lengths()))
        spans = tl.word_spans()
        self.assertTrue(all(a['end'] <= b['start'] for a, b in zip(spans, spans[1:])))
        t, hz = tl.f0_curve()
        self.assertGreater(np.count_nonzero(hz), 10)

    def test_lengths_without_rendering(self):
        """phone_lengths() lays out the periods like the back end: equal to the render."""
        tl = py_timeline('mary')
        tl.stretch(2.6, word=5)
        tl.set_word_pitch(2, 0.7)
        calc = tl.phone_lengths()
        tl.render()
        self.assertEqual(calc, tl._lengths)

    def test_param_help(self):
        from voiceforge.perform import timeline as T
        for k, spec in T.PARAMS.items():
            self.assertTrue(spec.get('help'), k)


class TestEdits(unittest.TestCase):
    def test_word_pitch(self):
        tl = py_timeline()
        idx = tl.word_phones(3)
        before = [list(tl.phones[i].f0) for i in idx]
        tl.set_word_pitch(3, 1.5)
        for i, f in zip(idx, before):
            if tl.phones[i].unit:
                self.assertEqual(tl.phones[i].f0, [int(round(x * 1.5)) for x in f])
        others = [i for i, p in enumerate(tl.phones) if p.word != 3]
        self.assertTrue(all(tl.phones[i].f0 == tl.base[i].f0 for i in others))
        tl.set_word_pitch(4, hz=200)
        self.assertAlmostEqual(tl.word_spans()[4]['f0_mean'], 200, delta=2)
        with self.assertRaises(ValidationError):
            tl.set_word_pitch(99, 1.2)

    def test_stretch_and_pause(self):
        tl = py_timeline()
        n0 = sum(tl.phone_lengths())
        w = tl.word_spans()[5]
        tl.stretch(1.5, word=5)
        w2 = tl.word_spans()[5]
        self.assertAlmostEqual((w2['end'] - w2['start']) / (w['end'] - w['start']), 1.5, delta=0.08)
        n1 = sum(tl.phone_lengths())
        pos = tl.insert_pause(0.25, after_word=1)
        self.assertEqual(tl.phones[pos].unit, 0)
        self.assertEqual(tl.phones[pos].origin, -1)
        self.assertEqual(sum(tl.phone_lengths()) - n1, int(np.float32(0.25) * np.float32(22050)))
        self.assertGreater(n1, n0)

    def test_volume_and_curve(self):
        tl = py_timeline()
        tl.set_volume(0.5, word=0)
        for i in tl.word_phones(0):
            self.assertTrue(np.allclose(tl.phones[i].amp, np.array(tl.base[i].amp) * 0.5, rtol=1e-6))
        spans = tl.word_spans()
        a, b = spans[2]['start_s'], spans[4]['end_s']
        tl.set_pitch_curve([(a, 150.0), (b, 90.0)])
        t, hz = tl.f0_curve(0.002)
        m = (t > a + 0.02) & (t < b - 0.02) & (hz > 0)
        want = np.interp(t[m], [a, b], [150.0, 90.0])
        self.assertLess(np.max(np.abs(hz[m] - want)), 6.0)
        self.assertTrue(all(2 <= len(tl.phones[i].t) <= 5 for i in range(len(tl.phones)) if tl.phones[i].unit))
        tl.set_pitch_curve([(0.0, 2.0)], start=0.0, end=spans[0]['end_s'], mode='semitones')
        with self.assertRaises(ValidationError):
            tl.set_pitch_curve([(0.0, -5.0)])

    def test_emphasis_model(self):
        tl = py_timeline()
        used = tl.set_emphasis(3, 1.0, mode='model')
        self.assertEqual(used, 'model')
        i = next(i for i in tl.word_phones(3) if tl.phones[i].unit)
        self.assertAlmostEqual(tl.phones[i].f0[-1] / tl.base[i].f0[-1], 2 ** (3 / 12), delta=0.02)
        self.assertEqual(tl.word_marks[3]['emphasis'], 1.0)
        tl.set_emphasis(3, 0.0, mode='model')                     # "set" semantics: back to normal
        self.assertTrue(all(abs(a - b) <= 1 for p, q in zip(tl.phones, tl.base) for a, b in zip(p.f0, q.f0)))

    def test_undo_redo_reset(self):
        tl = py_timeline()
        tl.set_word_pitch(1, 1.4)
        tl.stretch(2.0, word=2)
        snap = [p.to_dict() for p in tl.phones]
        self.assertTrue(tl.undo())
        self.assertEqual(len(tl.history), 1)
        self.assertTrue(tl.redo())
        self.assertEqual([p.to_dict() for p in tl.phones], snap)
        tl.reset(word=1)
        self.assertTrue(all(tl.phones[i].f0 == tl.base[i].f0 for i in tl.word_phones(1)))
        tl.reset()
        self.assertEqual([p.to_dict() for p in tl.phones], [p.to_dict() for p in tl.base])
        while tl.undo():
            pass
        self.assertEqual(tl.history, [])

    def test_long_phones_loop(self):
        """Beyond the 3x / 2x frame reuse limit the unit is replayed, so the length is kept."""
        from voiceforge.perform.timeline import max_duration
        tl = py_timeline()
        i = next(i for i, p in enumerate(tl.phones) if p.name.startswith('EY'))
        lim = max_duration(stock('sam').inventory, tl.phones[i].unit)
        tl.set_phone(i, dur=3.0 * lim)
        loop = tl.phone_samples(i)
        clip = tl.phone_samples(i, long_phones='clip')
        self.assertAlmostEqual(loop / (3.0 * lim * 22050), 1.0, delta=0.06)
        self.assertLess(clip, 0.5 * loop)
        segs, owner = tl.segments()
        self.assertGreater(owner.count(i), 1)

    def test_fit_lengths(self):
        tl = py_timeline('mary')
        base = tl.phone_lengths()
        target = [int(n * 1.37) for n in base]
        worst = tl.fit_lengths(target)
        got = tl.phone_lengths()
        err = np.abs(np.cumsum(target) - np.cumsum(got))
        self.assertLess(err.max(), 0.012 * 22050)                 # no drift: within a pitch period
        self.assertEqual(worst, err.max())

    def test_json_round_trip(self):
        from voiceforge.perform.timeline import Timeline
        tl = py_timeline()
        tl.set_word_pitch(2, 1.2)
        tl.insert_pause(0.1, before_word=4)
        tl.set_emphasis(6, mode='model')
        s = tl.to_json()
        d = json.loads(s)
        self.assertEqual(d['format'], 'voiceforge.timeline/1')
        self.assertEqual(d['voice'], {'kind': 'memory', 'name': 'Sam', 'guid': stock('sam').guid,
                                      **({'source_path': stock('sam').source_path} if stock('sam').source_path else {})})
        tl2 = Timeline.from_json(s, voice=stock('sam'))
        self.assertTrue(np.array_equal(tl.render()[0], tl2.render()[0]))
        self.assertEqual(tl2.word_marks[6]['emphasis'], 1.0)
        from voiceforge.errors import VoiceForgeError
        with self.assertRaises(VoiceForgeError):
            Timeline.from_json(s).render()                       # in-memory voice: must be given
        ref = Timeline.from_text('sam', 'Testing.', engine='python')
        self.assertEqual(json.loads(ref.to_json())['voice'], {'kind': 'stock', 'name': 'sam'})
        self.assertTrue(np.array_equal(Timeline.from_json(ref.to_json()).render()[0], ref.render()[0]))

    def test_events(self):
        tl = py_timeline()
        ev = tl.to_events()
        self.assertEqual(len(ev['words']), len(tl.words))
        self.assertEqual(ev['phones'][-1]['end'], sum(tl.phone_lengths()))
        self.assertTrue(all(p['start'] <= p['end'] for p in ev['phones']))


class TestRegressions(unittest.TestCase):
    """Checker findings on round 3 (P1): bad curve values, needless unit replays, merged words."""

    def test_bad_curve_values_leave_timeline_untouched(self):
        """NaN / infinity in set_pitch_curve raise ValidationError BEFORE anything changes (it used
        to raise a raw ValueError after rewriting t / amp, leaving phones with 4 t and 2 f0 points
        and the failed edit in the history, so render() failed until undo())."""
        tl = py_timeline()
        tl.set_word_pitch(1, 1.2)
        snap = [p.to_dict() for p in tl.phones]
        hist = list(tl.history)
        pcm0 = tl.render()[0]
        nan, inf = float('nan'), float('inf')
        for kw in (dict(points=[(0.1, nan), (0.5, 120)]), dict(points=[(0.1, inf), (0.5, 120)]),
                   dict(points=[(nan, 100), (0.5, 120)]), dict(points=[(0.1, 2.0)], mode='semitones', start=nan),
                   dict(points=[(0.1, -inf)], mode='semitones'), dict(points=[(0.1, 'x')]), dict(points=[(0.1,)])):
            with self.assertRaises(ValidationError, msg=kw):
                tl.set_pitch_curve(**kw)
            self.assertEqual([p.to_dict() for p in tl.phones], snap, kw)
            self.assertEqual(tl.history, hist, kw)
        self.assertTrue(np.array_equal(tl.render()[0], pcm0))
        self.assertTrue(tl.undo())                                  # the undo stack is still the good one
        self.assertEqual(tl.history, [])
        with self.assertRaises(ValidationError):
            tl.set_phone(3, f0=[nan, 100])
        # huge but finite values are clamped to the engine's 16-bit F0, not a crash
        tl.set_pitch_curve([(0.0, 900.0), (5.0, 900.0)], mode='semitones')
        self.assertTrue(all(1 <= f <= 32767 for p in tl.phones if p.unit for f in p.f0))
        json.loads(tl.to_json())                                    # history stays JSON-able
        tl.render()

    def test_no_replay_within_unit_capacity(self):
        """long_phones='loop' replays a unit only when the frame-use limit (not pitch-period
        rounding) costs the phone: a x0.5 .. x1.3 stretch replays nothing, so 'loop' equals
        'clip' (it used to replay 10 of 26 phones at x0.5 and lengthen words by 10 %)."""
        from voiceforge.perform.timeline import LOOP_TOLERANCE, _longest_period, frame_limit_loss
        for name in ('sam', 'mary'):
            base = py_timeline(name)
            inv = stock(name).inventory
            for f in (0.5, 0.7, 0.9, 1.1, 1.3):
                tl = base.copy()
                tl.stretch(f, include_pauses=False)
                segs, owner = tl.segments('loop')
                self.assertEqual(len(segs), len(tl.phones), (name, f))
                self.assertTrue(np.array_equal(tl.render('loop')[0], tl.render('clip')[0]), (name, f))
            tl = base.copy()
            tl.stretch(2.5, include_pauses=False)
            segs, owner = tl.segments('loop')
            for i in sorted(set(owner)):
                if owner.count(i) > 1:                              # every replay is a real capacity limit
                    seg = tl.phones[i].segment()
                    want = seg.dur * inv.sample_rate
                    self.assertGreater(frame_limit_loss(inv, seg), max(LOOP_TOLERANCE * want, _longest_period(inv, seg)))
            # and the replays bring the phones closer to what was asked
            want = [p.dur * 22050 for p in tl.phones]
            loop = tl.copy()
            loop.render('loop')
            clip = tl.copy()
            clip.render('clip')
            err_l = np.abs(np.array(loop._lengths) - want).sum()
            err_c = np.abs(np.array(clip._lengths) - want).sum()
            self.assertLessEqual(err_l, err_c)

    def test_merged_word_gets_its_phones(self):
        """The engine says 'out of' as one lexicon word (AW1 T AH0 V) and reports 'of' at the next
        word's first sample, so 'of' got no phones. _assign_merged_words splits it off."""
        from voiceforge.perform.timeline import Phone, WordInfo, _assign_merged_words, _predicted_phones
        if _predicted_phones('out') is None:
            self.skipTest('no front-end lexicon')
        names = [('F', 0), ('L', 0), ('UW1', 0), ('AW1', 1), ('T', 1), ('AH0', 1), ('V', 1), ('DH', 3), ('AH0', 3),
                 ('HH', 4), ('AE1', 4), ('T', 4)]
        phones = [Phone(n, 5, 0.05, [0.0, 1.0], [100, 100], [1.0, 1.0], w, i, 0) for i, (n, w) in enumerate(names)]
        words = [WordInfo(i, t, -1, 0) for i, t in enumerate(['flew', 'out', 'of', 'the', 'hat!'])]
        self.assertEqual(_assign_merged_words(phones, words), 1)
        self.assertEqual([p.name for p in phones if p.word == 1], ['AW1', 'T'])
        self.assertEqual([p.name for p in phones if p.word == 2], ['AH0', 'V'])
        self.assertEqual([p.word for p in phones], sorted(p.word for p in phones))
        # a word that is not in its neighbours' phones at all stays empty (no forced split)
        phones2 = [Phone(n, 5, 0.05, [0.0, 1.0], [100, 100], [1.0, 1.0], w, i, 0)
                   for i, (n, w) in enumerate([('F', 0), ('L', 0), ('UW1', 0), ('DH', 2), ('AH0', 2)])]
        words2 = [WordInfo(i, t) for i, t in enumerate(['flew', 'banana', 'the'])]
        self.assertEqual(_assign_merged_words(phones2, words2), 0)

    def test_word_without_phones_is_safe(self):
        """A word left without phones gets an empty span at its place (not at 0 s), a pause before
        it goes there (not at the end of the text), and edits on it are no-ops without an undo
        step."""
        tl = py_timeline()
        k = 3                                                     # 'are': hand its phones to 'how'
        for p in tl.phones:
            if p.word == k:
                p.word = k - 1
        spans = tl.word_spans()
        starts = [w['start'] for w in spans]
        self.assertEqual(starts, sorted(starts))
        self.assertEqual(spans[k]['start'], spans[k]['end'])
        self.assertEqual(spans[k]['start'], spans[k + 1]['start'])
        ev = tl.to_events()
        self.assertGreater(ev['words'][k]['start_s'], 0.0)
        n = len(tl.history)
        tl.stretch(2.0, word=k)
        tl.set_volume(0.5, word=k)
        tl.set_word_pitch(k, 1.5)
        self.assertEqual(len(tl.history), n)
        first_next = tl.word_phones(k + 1)[0]
        self.assertEqual(tl.insert_pause(0.2, before_word=k), first_next)

    def test_unknown_variant_is_a_validation_error(self):
        from voiceforge.perform.timeline import Timeline
        with self.assertRaises(ValidationError):
            Timeline.from_text(stock('sam'), 'Hello.', variant='No Such Variant', engine='python')


class TestWithoutFrontEndData(unittest.TestCase):
    """Release review (round 3): in a clean clone the offline path failed with the path of a missing
    lexicon file. It now says how to build the data, the engine path does not need it, and input
    errors are still reported first."""

    def test_python_path_says_how_to_build_the_data(self):
        from voiceforge import firstrun
        from voiceforge.errors import FormatError
        from voiceforge.perform.timeline import FrontEndDataMissing, Timeline
        v = stock('sam')
        with no_frontend_data():
            self.assertTrue(firstrun.needed())
            with self.assertRaises(FrontEndDataMissing) as cm:
                Timeline.from_text(v, 'Hello there.', engine='python')
        self.assertIsInstance(cm.exception, FormatError)          # old handlers still catch it
        msg = str(cm.exception)
        self.assertEqual(msg, firstrun.MISSING_HINT)
        self.assertIn('voiceforge setup', msg)
        self.assertNotIn('lexicon.tsv.gz', msg)

    def test_unknown_variant_is_reported_before_the_missing_data(self):
        from voiceforge.perform.timeline import Timeline
        v = stock('sam')
        with no_frontend_data():
            with self.assertRaises(ValidationError):
                Timeline.from_text(v, 'Hello.', variant='No Such Variant', engine='python')

    def test_auto_reports_the_engine_failure(self):
        """'auto' tried the engine and it failed: that is the error to show, with the reason the
        offline path could not stand in."""
        from voiceforge.errors import EngineError
        from voiceforge.perform import timeline as T
        v = stock('sam')

        def broken(*a, **k):
            raise EngineError('sapi4render exited with code 3')
        with no_frontend_data(), mock.patch.object(T, '_engine_ok', return_value=True), \
                mock.patch.object(T, 'engine_render', side_effect=broken):
            with self.assertRaises(EngineError) as cm,                     self.assertLogs('voiceforge.perform.timeline', 'WARNING'):    # the fallback is logged
                T.Timeline.from_text(v, 'Hello.', engine='auto')
        msg = str(cm.exception)
        self.assertIn('sapi4render exited with code 3', msg)
        self.assertIn('voiceforge setup', msg)
        self.assertIsInstance(cm.exception.__cause__, T.FrontEndDataMissing)

    def test_other_front_end_errors_pass_through(self):
        """Only a missing first-run file becomes the hint; with the data present, a front-end
        FormatError is passed on unchanged."""
        from voiceforge.errors import FormatError
        from voiceforge.perform import timeline as T

        def bad(text):
            raise FormatError('front-end data file lts.json.gz is damaged')
        with mock.patch('voiceforge.firstrun.needed', return_value=False), \
                mock.patch('voiceforge.ms.frontend.text_to_phones', side_effect=bad):
            with self.assertRaises(FormatError) as cm:
                T.offline_phones('Hello.')
        self.assertNotIsInstance(cm.exception, T.FrontEndDataMissing)
        self.assertIn('damaged', str(cm.exception))

    def test_engine_timeline_needs_no_front_end_data(self):
        """The speech editor's engine path (sapi4render segments) works before setup; only the
        merged-word split consults the front end, and it tolerates the missing data."""
        if not engine_available():
            self.skipTest('needs Windows + sapi4render + msttssyn.dll (and not VOICEFORGE_FAST)')
        from voiceforge.perform import timeline as T
        stock('sam')
        T._PRON_CACHE.clear()
        try:
            with no_frontend_data():
                tl = T.Timeline.from_text('sam', 'We went out of the house.', engine='engine')
        finally:
            T._PRON_CACHE.clear()                                    # forget the None answers
        self.assertEqual(tl.source, 'engine')
        self.assertEqual([w.text.strip('.') for w in tl.words], ['We', 'went', 'out', 'of', 'the', 'house'])
        pcm, sr = tl.render()
        self.assertGreater(len(pcm), sr // 2)



@unittest.skipUnless(engine_available(), 'needs Windows + sapi4render + msttssyn.dll (and not VOICEFORGE_FAST)')
class TestEngine(unittest.TestCase):
    def test_exact_render(self):
        from voiceforge import paths
        from voiceforge.engines import sapi4
        from voiceforge.perform.timeline import Timeline
        for name in ('sam', 'mary'):
            tl = Timeline.from_text(name, TEXT)
            self.assertEqual(tl.source, 'engine')
            ref = sapi4.render(TEXT, voice_file=paths.stock_ms_voice(name))
            pcm, _ = tl.render()
            self.assertTrue(np.array_equal(pcm, ref.pcm), name)
            self.assertEqual([w.text for w in tl.words][:3], ['Hello', 'there,', 'how'])
            ev = tl.to_events()
            self.assertEqual(ev['phones'][-1]['end'], len(ref.pcm))

    def test_merged_words_engine(self):
        """'out of' (one engine word): every word gets phones, 'of' = AH0 V, word times are
        monotonic, and the render is still the engine's PCM (only the word labels changed). The split
        uses the front end's predicted pronunciations, so before first-run setup 'of' keeps no
        phones (the rest still holds)."""
        from voiceforge import firstrun, paths
        from voiceforge.engines import sapi4
        from voiceforge.perform.timeline import Timeline
        text = 'Get out of here, and take all of them with you.'
        split = not firstrun.needed()
        for name in ('sam', 'mike'):
            tl = Timeline.from_text(name, text)
            spans = tl.word_spans()
            if split:
                self.assertTrue(all(w['phones'] for w in spans), name)
                of = next(w for w in spans if w['text'] == 'of')
                self.assertEqual([tl.phones[i].name[:2] for i in of['phones']], ['AH', 'V'])
            starts = [w['start'] for w in spans]
            self.assertEqual(starts, sorted(starts))
            ref = sapi4.render(text, voice_file=paths.stock_ms_voice(name))
            self.assertTrue(np.array_equal(tl.render()[0], ref.pcm), name)

    def test_engine_emphasis_equals_tag(self):
        """Engine emphasis on 'are' = the engine's render of the text with \\Emp\\ before it."""
        from voiceforge.perform.timeline import Timeline
        tl = Timeline.from_text('sam', TEXT)
        self.assertEqual(tl.set_emphasis(3), 'engine')
        tagged = Timeline.from_text('sam', TEXT.replace('are', '\\Emp\\ are'))
        for p, q in zip(tl.phones, tagged.phones):
            self.assertEqual(p.unit, q.unit)
            self.assertTrue(all(abs(a - b) <= 1 for a, b in zip(p.f0, q.f0)), (p.name, p.f0, q.f0))
            self.assertAlmostEqual(p.dur, q.dur, places=5)


if __name__ == '__main__':
    unittest.main()
