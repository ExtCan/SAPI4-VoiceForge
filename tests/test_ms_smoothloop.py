"""Smooth loops for long sounds (voiceforge.ms.smoothloop, ROADMAP E.8).

* planning (no voice): the walk keeps the way in and out, moves only between neighbouring frames,
  holds the wanted length; smoother = a shorter, steadier stretch; a diphthong holds its first part;
* the virtual unit (stock voices): the way in and out are the unit's frames bit for bit; the
  synthesizer renders it like any unit;
* the Speech Editor's timeline (stock voices, no engine or front end needed): smoothness 0 is the
  old loop sample for sample; above 0 the phone is one segment of the wanted length, its length is
  known without rendering, the joins of the old loop are gone, and the setting is saved with the line.
"""
import json
import random
import unittest

import numpy as np

from voiceforge.ms import smoothloop as SL

_V = {}


def stock(name):
    if name not in _V:
        try:
            from voiceforge.ms.voice import MSVoice
            _V[name] = MSVoice.stock(name)
        except (OSError, KeyError, ValueError) as e:
            _V[name] = e
    v = _V[name]
    if isinstance(v, Exception):
        raise unittest.SkipTest('stock voice %s not available: %s' % (name, v))
    return v


def synthetic_unit(n_voiced=30, seed=3):
    """Periods (3 unvoiced, n voiced, 3 unvoiced), slowly moving LSFs (with one steady stretch) and gains."""
    rng = np.random.default_rng(seed)
    per = np.r_[[-80] * 3, 120 + rng.integers(-3, 4, n_voiced), [-80] * 3].astype(int)
    nf = len(per)
    base = np.linspace(0.02, 0.45, 14)
    drift = np.cumsum(rng.normal(0, 0.004, (nf, 1)), axis=0)
    if nf > 20:
        drift[12:20] = drift[12]                                    # the steadiest part: frames 12..19
    lsf = np.sort(base + drift, axis=1).astype(np.float32)
    gain = np.exp(rng.normal(0, 0.05, nf))
    return per, lsf, gain


class TestPlan(unittest.TestCase):
    def test_walk_keeps_the_ends_and_moves_between_neighbours(self):
        per, lsf, gain = synthetic_unit()
        for s in (0.0, 0.5, 1.0):
            a, b = SL.steady_window(per, lsf, gain, s)
            want = 8.0 * float(np.abs(per).sum())
            onset, loop, offset = SL.walk_plan(per, a, b, want, random.Random(1))
            self.assertEqual(onset, list(range(a)))
            self.assertEqual(offset, list(range(b + 1, len(per))))
            self.assertEqual(loop[0], a)
            self.assertEqual(loop[-1], b)                           # ends going forward into the way out
            self.assertTrue(all(abs(x - y) == 1 for x, y in zip(loop, loop[1:])), s)
            self.assertTrue(all(a <= j <= b for j in loop))
            got = sum(abs(per[j]) for j in onset + loop + offset)
            self.assertGreaterEqual(got, want)
            self.assertLess(got, want + 4 * 120 * (b - a + 1))      # no more than finishing the last pass

    def test_smoother_holds_a_shorter_stretch_of_voiced_frames(self):
        per, lsf, gain = synthetic_unit()
        a0, b0 = SL.steady_window(per, lsf, gain, 0.0)
        a1, b1 = SL.steady_window(per, lsf, gain, 1.0)
        self.assertGreater(b0 - a0, b1 - a1)
        self.assertTrue(all(per[j] > 0 for j in range(a0, b0 + 1)))
        self.assertTrue(all(per[j] > 0 for j in range(a1, b1 + 1)))
        self.assertTrue(a1 <= 16 <= b1, (a1, b1))                   # it found the steady part

    def test_diphthong_holds_its_first_part(self):
        per, lsf, gain = synthetic_unit()
        a, b = SL.steady_window(per, lsf, gain, 1.0, 'AY1')         # after the way in, within the first 60 %
        self.assertGreaterEqual(a, 3 + int(0.15 * 30))
        self.assertLessEqual(b, 3 + int(0.6 * 30))
        a, b = SL.steady_window(per, lsf, gain, 0.0, 'AY1')         # a long stretch starts right after the way in
        self.assertEqual(a, 3 + int(0.15 * 30))

    def test_one_frame_and_short_units(self):
        per = np.array([100])
        onset, loop, offset = SL.walk_plan(per, 0, 0, 1000.0, random.Random(0))
        self.assertEqual((onset, offset), ([], []))
        self.assertEqual(set(loop), {0})
        self.assertGreaterEqual(100 * len(loop), 1000)
        per, lsf, gain = synthetic_unit(n_voiced=2)
        a, b = SL.steady_window(per, lsf, gain, 1.0)
        self.assertEqual((a, b), (3, 4))                            # the whole (short) voiced run

    def test_smoothness_values(self):
        self.assertEqual(SL.smoothness_fraction(50), 0.5)
        self.assertEqual(SL.smoothness_fraction(250), 1.0)
        self.assertEqual(SL.smoothness_fraction(-3), 0.0)
        for bad in (None, 'x', float('nan'), float('inf')):
            self.assertEqual(SL.smoothness_fraction(bad), 0.0)
        self.assertEqual(SL.walk_seed(5, 2), SL.walk_seed(5, 2))
        self.assertNotEqual(SL.walk_seed(5, 2), SL.walk_seed(5, 3))
        w = SL.Walk(7, [0, 1, 2, 1, 2, 3], 1, 5, 0.5)
        self.assertEqual(SL.Walk.from_dict(json.loads(json.dumps(w.to_dict()))), w)


def long_vowel_timeline(voice_name='sam', factor=8.0):
    """'no' with its OW1 stretched ``factor`` times, built from the voice's own unit choice (no engine and no
    front-end data needed)."""
    from voiceforge.ms import synth as S
    from voiceforge.perform.timeline import Phone, Timeline, WordInfo
    v = stock(voice_name)
    recs = v.phones_to_units(['#', 'SIL', '#', 'N', 'OW1', '#', 'SIL', '#'], use_altunits=False)
    units = {r['phone']: int(r['unit']) for r in recs if r.get('unit')}
    base = [Phone('SIL', 0, 0.15, [], [], [], -1, 0, 0)]
    for k, ph in enumerate(('N', 'OW1')):
        seg = S.natural_segment(v.inventory, units[ph])
        base.append(Phone(ph, units[ph], float(seg.dur), list(seg.t), list(seg.f0), list(seg.amp), 0, k + 1, 0))
    base.append(Phone('SIL', 0, 0.15, [], [], [], -1, 3, 0))
    phones = [Phone(p.name, p.unit, p.dur, list(p.t), list(p.f0), list(p.amp), p.word, p.origin, p.utt) for p in base]
    phones[2].dur = float(np.float32(phones[2].dur * factor))
    tl = Timeline(v, phones, [WordInfo(0, 'no', 0, 0)], 'no', int(v.inventory.sample_rate), base=base,
                  voice_ref={'kind': 'stock', 'name': voice_name})
    return v, tl


def flux(pcm, sr, a, b, hop=0.01):
    """Largest change of the log spectrum (dB, 2048-point frames) from one 10 ms step to the next in a..b s."""
    x = np.asarray(pcm, np.float64)
    n, h = 1024, int(hop * sr)
    win = np.hanning(n)
    specs = [20 * np.log10(np.abs(np.fft.rfft(x[i:i + n] * win))[3:200] + 1.0)
             for i in range(int(a * sr), int(b * sr) - n, h)]
    return max(float(np.sqrt(np.mean((p - q) ** 2))) for p, q in zip(specs, specs[1:]))


class TestVirtualUnit(unittest.TestCase):
    def test_way_in_and_out_are_the_units_own_frames(self):
        from voiceforge.ms.synth import Synthesizer
        v, tl = long_vowel_timeline()
        inv = v.inventory
        unit = tl.phones[2].unit
        syn = Synthesizer(v)
        c = syn.unit_cache(unit)
        walk = SL.plan_walk(inv, unit, 6 * float(np.abs(inv.units[unit].period).sum()), 50, 1, 'OW1')
        w = SL.walk_cache(inv, c, walk)
        self.assertEqual(len(w.periods), len(walk.plan))
        self.assertEqual(SL.walk_periods(inv, walk), w.periods)
        for k in list(range(walk.lo)) + list(range(walk.hi, len(walk.plan))):
            j = walk.plan[k]
            self.assertTrue(np.array_equal(w.lpc[k], c.lpc[j]))
            if j in c.pulses:
                self.assertTrue(np.array_equal(w.pulses[k], c.pulses[j]))
        uid = syn.add_unit(w)
        self.assertGreaterEqual(uid, SL.VIRTUAL_BASE)
        self.assertEqual(syn.add_unit(w), uid + 1)
        with self.assertRaises(ValueError):
            syn.add_unit(w, uid=5)
        part = SL.piece(w, 2, 6)
        self.assertEqual(part.periods, w.periods[2:6])
        self.assertTrue(all(0 <= k < 4 for k in part.pulses))


class TestTimeline(unittest.TestCase):
    def test_zero_is_the_old_loop(self):
        from voiceforge.ms.synth import Synthesizer
        v, tl = long_vowel_timeline()
        segs, owner = tl.segments('loop')
        self.assertGreater(owner.count(2), 1)                       # copies of the unit
        pcm, _ = tl.render(smoothness=0)
        self.assertTrue(np.array_equal(pcm, Synthesizer(v).render_pcm(segs)))
        tl.smoothness = 0
        self.assertTrue(np.array_equal(tl.render()[0], pcm))

    def test_smooth_walk(self):
        v, tl = long_vowel_timeline()
        sr = tl.sample_rate
        self.assertEqual(tl.smoothness, SL.SMOOTHNESS_DEFAULT)
        want = tl.phones[2].dur * sr
        old, _ = tl.render(smoothness=0)
        old_lengths = list(tl._lengths)
        for sm in (25, 50, 100):
            tl.smoothness = sm
            tl._lengths = None
            predicted = tl.phone_lengths()                         # without rendering
            pcm, _ = tl.render()
            self.assertEqual(predicted, tl._lengths, sm)
            self.assertLess(abs(tl._lengths[2] / want - 1.0), 0.03, sm)
            self.assertEqual(sum(tl._lengths), len(pcm))
            self.assertEqual(tl.phone_lengths()[:2], old_lengths[:2])           # the rest is untouched
            self.assertTrue(np.array_equal(pcm[:sum(old_lengths[:2])], old[:sum(old_lengths[:2])]))
            # the old loop restarts the unit (its way in from N) every copy: big jumps of the spectrum
            # in the held vowel; the walk has none
            a = (sum(tl._lengths[:2]) + 0.1 * tl._lengths[2]) / sr
            b = (sum(tl._lengths[:3]) - 0.1 * tl._lengths[2]) / sr
            self.assertLess(flux(pcm, sr, a, b), 0.6 * flux(old, sr, a, b), sm)
        self.assertTrue(np.array_equal(tl.render('clip')[0], tl.render('clip', smoothness=0)[0]))

    def test_saved_with_the_line(self):
        from voiceforge.perform.timeline import Timeline
        v, tl = long_vowel_timeline()
        tl.smoothness = 25
        d = json.loads(tl.to_json())
        self.assertEqual(d['smoothness'], 25)
        self.assertEqual(Timeline.from_json(d, voice=v).smoothness, 25)
        del d['smoothness']                                         # a line saved by 1.2.0 or earlier
        self.assertEqual(Timeline.from_json(d, voice=v).smoothness, SL.SMOOTHNESS_DEFAULT)
        self.assertEqual(tl.copy().smoothness, 25)
        self.assertEqual(Timeline(v, [], [], smoothness=140).smoothness, 100)

    def test_unedited_phones_never_walk(self):
        v, tl = long_vowel_timeline(factor=1.0)
        self.assertTrue(np.array_equal(tl.render()[0], tl.render(smoothness=0)[0]))
        self.assertTrue(np.array_equal(tl.render()[0], tl.render('clip')[0]))


if __name__ == '__main__':
    unittest.main()
