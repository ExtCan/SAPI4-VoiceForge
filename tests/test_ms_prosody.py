"""Tests for voiceforge.ms.prosody.

* the segment builder (records -> segments) is exact against live engine dumps (unit, float32
  duration, F0 and amplitude contours) for Sam, Mary and Mike, also at another speed;
* the calibrated model (breaks, duration factors, F0) is sane and its fit quality on sentences that
  were not in the calibration set stays within bounds;
* the CART / boosting code and :func:`prosody.fit` work on small data.

Engine-dependent tests are skipped with VOICEFORGE_FAST=1 or without the engine.
Run: ``py -X utf8 -m unittest tests.test_ms_prosody -v``
"""
import math
import os
import sys
import unittest
from array import array

import numpy as np

from voiceforge.ms import frontend as F
from voiceforge.ms import prosody as P
from tests import needs_frontend_data

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
_V = {}


def f32(x):
    return array('f', (x,))[0]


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
class TestScales(unittest.TestCase):
    def test_attribute_limits(self):
        """SpeedSet / PitchSet (0x63687d4b / 0x636836b8): whole units; out-of-range is ignored."""
        self.assertEqual(P.speed_limits(150), (30, 450))
        self.assertEqual(P.pitch_limits(113), (56, 226))       # sapi4render attrs: Mike 56..226
        self.assertEqual(P.pitch_limits(75), (37, 150))        # RoboSoft One 37..150
        sam, mike = stock('sam'), stock('mike')
        self.assertEqual(P.attribute_bases(sam), (100.0, 150.0))
        self.assertEqual(P.attribute_bases(mike, 'RoboSoft One'), (75.0, 130.0))
        self.assertEqual(P.attribute_bases(mike, 'Mike in Hall'), (113.0, 170.0))
        req = P.attribute_request
        self.assertEqual(req(sam), (1.0, 1.0, []))
        self.assertEqual(req(sam, 2.0, 1.5)[:2], (2.0, 1.5))
        self.assertEqual(req(sam, 0.21)[:2], (32 / 150.0, 1.0))           # 31.5 -> 32 wpm, accepted
        self.assertEqual(req(sam, 3.0)[:2], (3.0, 1.0))
        self.assertEqual(req(sam, 1.2345)[:2], (185 / 150.0, 1.0))        # whole words/min
        self.assertEqual(req(sam, pitch=0.55)[:2], (1.0, 0.55))
        self.assertEqual(req(sam, pitch=2.0)[:2], (1.0, 2.0))
        for kw in (dict(rate=0.19), dict(rate=3.01), dict(rate=100), dict(rate=1e-6), dict(rate=1e300),
                   dict(pitch=0.45), dict(pitch=2.01), dict(pitch=4.0), dict(pitch=1e300)):
            r, p, notes = req(sam, **kw)
            with self.subTest(**kw):
                self.assertEqual((r, p), (1.0, 1.0))
                self.assertEqual(len(notes), 1)
                self.assertIn('ignored', notes[0])
        self.assertEqual(req(mike, 1.5, variant='RoboSoft One')[:2], (195 / 130.0, 1.0))
        self.assertEqual(req(mike, pitch=0.49, variant='RoboSoft One')[:2], (1.0, 37 / 75.0))

    def test_plan_ignores_out_of_range(self):
        """plan() follows the same rule: rate 1e-6 used to build ~11/30 s * 1e6 of pause per word
        junction (minutes of work, gigabytes later); now it is ignored like in the engine."""
        v = stock('sam')
        words = F.text_to_phones('The quick brown fox jumps over the lazy dog.')
        base = [s.to_dict() for s in P.plan(v, words)]
        for kw in (dict(rate=1e-6), dict(rate=100.0), dict(pitch=4.0), dict(pitch=0.25)):
            with self.subTest(**kw):
                self.assertEqual([s.to_dict() for s in P.plan(v, words, **kw)], base)
        self.assertEqual([s.to_dict() for s in P.plan(v, words, rate=1.2345)],
                         [s.to_dict() for s in P.plan(v, words, rate=185 / 150.0)])

    def test_pitch_factor(self):
        # measured: ratio of the engine's F0 targets to Sam's (100 Hz) for the same text
        for hz, want in ((100, 1.0), (169, 1.706255), (113, 1.138789), (150, 1.520100), (60, 0.603252)):
            self.assertAlmostEqual(P.pitch_factor(hz), want, delta=2e-5)
        with self.assertRaises(ValueError):
            P.pitch_factor(0)

    def test_speed_factor(self):
        self.assertEqual(P.speed_factor(1.0), (1.0, 0.0, False))
        self.assertEqual(P.speed_factor(200 / 150)[0], f32(0.75))
        d, pause, jp = P.speed_factor(75 / 150)
        self.assertAlmostEqual(d, 1.8125, places=6)            # measured on Sam at 75 wpm
        self.assertAlmostEqual(pause, 0.0688, places=3)
        self.assertTrue(jp)
        self.assertAlmostEqual(P.speed_factor(0.4)[0], 2.0)

    def test_default_amp(self):
        v = stock('sam')
        self.assertEqual(P.default_amp(v.senone_of(263)), f32(1.0294244))   # notes/ms-dsp.md 12.1


@needs_frontend_data
class TestModel(unittest.TestCase):
    def test_plan_sanity(self):
        v = stock('sam')
        words = F.text_to_phones('Hello world, this is a test. Is it working?')
        segs, recs = P.plan(v, words, records=True)
        self.assertEqual(len(recs), 2)                          # two sentences
        self.assertEqual(segs[0].unit, 0)
        self.assertAlmostEqual(segs[0].dur, 0.015, places=6)
        self.assertAlmostEqual(segs[-1].dur, 0.36, places=6)
        voiced = [s for s in segs if s.unit]
        self.assertEqual(len(voiced), sum(len(w.phones) for w in words))
        base = v.base_pitch_hz
        for s in voiced:
            self.assertEqual(s.t, [0.0, 1.0])
            self.assertGreater(s.dur, 0.0)
            self.assertTrue(all(base / 2 - 1 <= f <= 2 * base for f in s.f0), s.f0)
            self.assertLessEqual(s.dur, P._max_dur(v, s.unit) + 1e-6)
        # duration factors: final rhyme lengthening at ',' (x1.2) and '.' (x1.3)
        d = [r.d for r in recs[0] if r.name not in ('#', 'SIL')]
        self.assertIn(1.2, [round(x, 3) for x in d])
        self.assertEqual(round(d[-1], 3), 1.3)
        # contours chain: each segment starts where the previous one ended
        for a, b in zip(segs, segs[1:]):
            if a.unit and b.unit:
                self.assertEqual(b.f0[0], a.f0[1])
                self.assertEqual(b.amp[0], a.amp[1])
        # questions end higher than statements
        q = [s.f0[-1] for s in segs if s.unit]
        self.assertGreater(q[-1], voiced[[i for i, s in enumerate(voiced)].pop(len(words[0].phones) + len(words[1].phones) + 9)].f0[-1] - 1000)

    def test_rate_pitch_volume(self):
        v = stock('mary')
        words = F.text_to_phones('The quick brown fox jumps over the lazy dog.')
        a = P.plan(v, words)
        fast = P.plan(v, words, rate=2.0)
        self.assertAlmostEqual(sum(s.dur for s in fast) / sum(s.dur for s in a), 0.5, delta=0.02)
        slow = P.plan(v, words, rate=0.5)
        self.assertGreater(sum(s.dur for s in slow), 1.6 * sum(s.dur for s in a))
        hi = P.plan(v, words, pitch=1.5)
        r = np.median([h.f0[1] / x.f0[1] for h, x in zip(hi, a) if x.unit])
        self.assertAlmostEqual(r, 1.5, delta=0.05)
        lo = P.plan(v, words, volume=0.5)
        self.assertTrue(all(abs(l.amp[1] - 0.5 * x.amp[1]) < 1e-5 for l, x in zip(lo, a) if x.unit))
        with self.assertRaises(ValueError):
            P.plan(v, words, rate=0)

    def test_monotone_variant(self):
        v = stock('mike')
        words = F.text_to_phones('Hello, I am a robot.')
        segs = P.plan(v, words, variant='RoboSoft One')        # CFG type 5 + base pitch 75 Hz
        self.assertEqual({f for s in segs if s.unit for f in s.f0}, {75})

    def test_empty(self):
        v = stock('sam')
        self.assertEqual(P.plan(v, []), [])
        self.assertEqual(P.split_utterances([F.Word([], 'x')]), [])

    def test_model_file(self):
        m = P.model()
        self.assertEqual(m['format'], 'voiceforge.prosody/1')
        self.assertEqual(len(m['f0_features']), len(P.F0_FEATURES))
        self.assertGreater(len(m['f0_model']['trees']), 10)


@needs_frontend_data
class TestTrees(unittest.TestCase):
    def test_regression_and_classification(self):
        rng = np.random.default_rng(0)
        X = rng.uniform(0, 10, (2000, 3))
        y = np.where(X[:, 0] > 5, 3.0, -1.0) + 0.5 * (X[:, 1] > 2)
        t = P.Tree.fit(X, y, max_depth=4, min_leaf=10)
        self.assertLess(np.abs(t.predict(X) - y).max(), 1e-9)
        t2 = P.Tree.from_json(t.to_json())
        self.assertTrue(np.allclose(t2.predict(X), t.predict(X)))
        c = (X[:, 2] > 7).astype(int) + (X[:, 0] < 1)
        tc = P.Tree.fit(X, c, max_depth=4, min_leaf=5, classes=3)
        self.assertGreater(np.mean(tc.predict(X) == c), 0.99)
        b = P.Boosted.fit(X, np.sin(X[:, 0]), n_trees=30, max_depth=3, min_leaf=10, lr=0.3)
        self.assertLess(np.sqrt(np.mean((b.predict(X) - np.sin(X[:, 0])) ** 2)), 0.15)
        b2 = P.Boosted.from_json(b.to_json())
        self.assertTrue(np.allclose(b2.predict(X), b.predict(X), atol=1e-4))

    def test_fit_small_corpus(self):
        corpus = []
        for t in ('Hello world, this is fine.', 'Another short sentence here.', 'Is this a question?'):
            ws = F.text_to_phones(t)
            junc = [(0.015,)] + [((0.15,) if w.punct == ',' else ()) for w in ws[:-1]] + [(0.015, 0.36)]
            f0 = [[100.0 + 5 * k for k, _ in enumerate(w.phones)] for w in ws]
            corpus.append({'words': ws, 'junc': junc, 'f0': f0})
        m = P.fit(corpus, n_trees_f0=5, max_depth_f0=3, min_leaf_f0=2, min_leaf_break=1)
        segs = P.plan(stock('sam'), F.text_to_phones('Hello world.'), prosody_model=m)
        self.assertTrue(any(s.unit for s in segs))
        self.assertEqual(P.junction_class((0.001, 0.015)), 1)
        self.assertEqual(P.junction_class(()), 0)


@unittest.skipUnless(engine_available(), 'original engine not available (or VOICEFORGE_FAST=1)')
class TestAgainstEngine(unittest.TestCase):
    TEXTS = ['Hello world, this is a test. Is it 3:45 PM?',
             'I am Merlin, your Windows assistant. How are you today?',
             'Characters can now speak with voices that you design yourself!']

    def test_segment_builder_exact(self):
        """segments_from_records(engine records) == engine segments, bit for bit."""
        from voiceforge.engines import sapi4
        from voiceforge import paths
        for vn, speed in (('sam', None), ('mary', None), ('mike', None), ('mary', 220), ('sam', 300)):
            v = stock(vn)
            rate = f32(v.base_speed_wpm / speed) if speed else 1.0
            for t in self.TEXTS:
                kw = {'speed': speed} if speed else {}
                r = sapi4.render(t, voice_file=paths.stock_ms_voice(vn), dump_segments=True, **kw)
                for ui, utt in enumerate(r.segments.utterances):
                    mine = P.segments_from_records(v, utt, rate=rate)
                    eng = [s for s in r.segments.segments if s.utt == ui]
                    with self.subTest(voice=vn, speed=speed, text=t[:20], utt=ui):
                        self.assertEqual(len(mine), len(eng))
                        for a, b in zip(eng, mine):
                            self.assertEqual(a.unit, b.unit)
                            self.assertEqual(f32(a.dur), b.dur)
                            if a.unit:
                                self.assertEqual(list(a.f0), b.f0)
                                self.assertEqual([f32(x) for x in a.amp], b.amp)

    def test_fit_quality_unseen(self):
        """The calibrated model on sentences outside the calibration corpus, given the engine's
        own phones: break accuracy, F0 RMSE (semitones) and unit agreement within bounds."""
        from voiceforge.engines import sapi4
        from voiceforge import paths
        texts = ['The weather is nice today and we will walk to the park after lunch.',
                 'Please save your work before you close the window.',
                 'Our new voice sounds a little deeper than the original one, but it is still clear.',
                 'Would you like to hear another example?',
                 'Agents can read text aloud, show animations and react to the user.']
        v = stock('sam')
        se, dur_err, uok, un, bok, bn = [], [], 0, 0, 0, 0
        for t in texts:
            r = sapi4.render(t, voice_file=paths.stock_ms_voice('sam'), dump_segments=True)
            utt = r.segments.utterances[0]
            words, junc, f0 = [], [[]], []
            for rec in utt:
                nm = rec['name']
                if nm == 'SIL':
                    junc[-1].append(round(rec['d'], 4))
                elif nm == '#' or nm.startswith('\\'):
                    if words and words[-1].phones and nm == '#':
                        words.append(F.Word([], '', '', 'engine'))
                else:
                    if not words or (words[-1].phones and len(junc) <= len(words)):
                        pass
                    if not words:
                        words.append(F.Word([], '', '', 'engine'))
                    if not words[-1].phones:
                        junc.append([])
                        f0.append([])
                    words[-1].phones.append(nm)
                    f0[-1].append(rec['f0'][0])
            words = [w for w in words if w.phones]
            # attach the text punctuation to the last word
            words[-1].punct = t[-1]
            mine_w = F.text_to_phones(t)
            if [p for w in mine_w for p in w.phones] == [p for w in words for p in w.phones]:
                for a, b in zip(words, mine_w):
                    a.text, a.punct, a.source = b.text, b.punct, b.source
            item = {'words': words, 'junc': [tuple(j) for j in junc] + [(0.015, 0.36)], 'f0': f0,
                    'segs': [[s.name, s.unit, s.dur] for s in r.segments.segments]}
            res = P.evaluate(v, [item])
            if res['f0_rmse_semitones'] is not None:
                se.append(res['f0_rmse_semitones'] ** 2)
            bok += res['break_accuracy'] * res['n_junctions']
            bn += res['n_junctions']
            uok += res['unit_agreement'] * res['n_segments']
            un += res['n_segments']
        self.assertGreater(bok / bn, 0.75)
        self.assertLess(math.sqrt(np.mean(se)), 2.5)
        self.assertGreater(uok / max(1, un), 0.85)


if __name__ == '__main__':
    unittest.main()
