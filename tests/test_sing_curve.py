"""Tests for voiceforge.sing.curve (the pitch plan) and the audio onset estimators in
voiceforge.sing.dsp (pitch_crossing, voicing_onset). Synthetic signals only: no voices, no engines.

Regression for the round-3 checker findings on S1:
* glides start on the beat, so the audible pitch change lagged it by about a glide's length
  -> the glide is now centred on the beat (the pitch is halfway at the beat);
* verify()'s onsets were timeline values, not measurements -> dsp.pitch_crossing /
  dsp.voicing_onset measure them from the audio; checked here against signals with known events.

Run: ``py -X utf8 -m unittest tests.test_sing_curve -v``
"""
import math
import unittest

import numpy as np

from voiceforge.sing import dsp
from voiceforge.sing.curve import GLIDE_MAX_SHARE, VIBRATO_FADE_IN, CurveNote, PitchCurve

SR = 22050


def cents(a, b):
    return 1200.0 * math.log2(a / b)


def pulses(f0_fn, seconds, start=0.0, noise_before=0.0, seed=1, formant=700.0, bw=120.0):
    """A glottal-pulse train through one resonance; each period's length follows ``f0_fn`` at the
    period's middle, so the signal's pitch at time t is f0_fn(t)."""
    n = int(seconds * SR)
    x = np.zeros(n)
    t = start * SR
    while t < n:
        x[int(t)] = 1.0
        p = SR / f0_fn(t / SR)
        for _ in range(3):
            p = SR / f0_fn((t + p / 2) / SR)
        t += p
    r = math.exp(-math.pi * bw / SR)
    a1, a2 = 2 * r * math.cos(2 * math.pi * formant / SR), -r * r
    y = np.zeros(n)
    for i in range(n):
        y[i] = x[i] + a1 * (y[i - 1] if i else 0.0) + a2 * (y[i - 2] if i > 1 else 0.0)
    y = y / np.abs(y).max() * 12000.0
    if noise_before > 0:
        k = int(start * SR)
        m = int(noise_before * SR)
        y[k - m:k] += np.random.default_rng(seed).normal(0, 3000, m)
    return y


class Curve(unittest.TestCase):
    def notes(self, joined=True):
        return [CurveNote(0.5, 1.0, 110.0), CurveNote(1.0, 1.5, 165.0, joined=joined, switch=0.9),
                CurveNote(1.5, 1.55, 147.0, joined=joined, switch=1.45)]

    def test_glide_is_centred_on_the_beat(self):
        c = PitchCurve(self.notes(), glide=0.06)
        self.assertAlmostEqual(c.at(1.0), math.sqrt(110.0 * 165.0), places=6)      # halfway on the beat
        self.assertAlmostEqual(c.at(1.0 - 0.03), 110.0, places=6)                 # starts half a glide early
        self.assertAlmostEqual(c.at(1.0 + 0.03), 165.0, places=6)                 # ends half a glide late
        self.assertLess(c.at(0.99), math.sqrt(110.0 * 165.0))
        self.assertEqual(c.glide_in(1), (0.97, 1.03))
        # the short last note (50 ms) limits its glide to 45 % of it
        a, b = c.glide_in(2)
        self.assertAlmostEqual(b - a, 2 * GLIDE_MAX_SHARE * 0.05, places=9)
        self.assertAlmostEqual(c.at(1.5), math.sqrt(165.0 * 147.0), places=6)
        # steady parts: after the glide in, before the glide out
        self.assertEqual(c.steady(1), (1.03, 1.5 - GLIDE_MAX_SHARE * 0.05))
        self.assertIsNone(c.hold(1.0))
        self.assertEqual(c.hold(1.2), 165.0)

    def test_steps_and_rests(self):
        c = PitchCurve(self.notes(), glide=0.0)
        self.assertEqual(c.at(0.9999), 110.0)                                     # joined, no glide: on the beat
        self.assertEqual(c.at(1.0), 165.0)
        r = PitchCurve(self.notes(joined=False), glide=0.06)
        self.assertEqual(r.at(0.8999), 110.0)                                     # after a rest: from its first sound
        self.assertEqual(r.at(0.9), 165.0)
        self.assertEqual(r.glide_in(1), (1.0, 1.0))
        arr = r.at(np.array([0.6, 0.95, 1.2]))
        self.assertTrue(np.allclose(arr, [110.0, 165.0, 165.0]))

    def test_vibrato(self):
        n = [CurveNote(0.0, 2.0, 200.0), CurveNote(2.0, 3.0, 220.0, joined=True)]
        c = PitchCurve(n, glide=0.04, vibrato_cents=30.0, vibrato_rate=5.0, vibrato_delay=0.3)
        self.assertEqual(c.at(0.29), 200.0)                                       # straight before the delay
        self.assertEqual(c.hold(0.29), 200.0)
        self.assertIsNone(c.hold(0.5))
        t = np.linspace(0.3 + VIBRATO_FADE_IN, 1.9, 2000)
        dev = np.array([cents(f, 200.0) for f in c.at(t)])
        self.assertAlmostEqual(float(dev.max()), 30.0, delta=0.5)
        self.assertAlmostEqual(float(dev.min()), -30.0, delta=0.5)
        self.assertLess(abs(cents(c.at(1.98 - 0.0), 200.0)), 1.0)               # faded out before the glide
        self.assertTrue(c.vibrato_in(0.5, 0.6))
        self.assertFalse(c.vibrato_in(0.0, 0.29))
        lo, hi = c.span_range(0.0, 1.9)
        self.assertAlmostEqual(cents(hi, 200.0), 30.0, delta=1.0)


class OnsetEstimators(unittest.TestCase):
    def test_pitch_crossing_steps_and_glides(self):
        errs = []
        for fa, fb in ((70, 80), (100, 120), (196, 147), (220, 262)):
            for t0 in (0.2, 0.2137):
                x = pulses(lambda t: fa if t < t0 else fb, 0.45)
                c = dsp.pitch_crossing(x, SR, t0 - 0.1, t0 + 0.12, fa, fb)
                self.assertIsNotNone(c)
                self.assertLess(abs(c - t0), 0.006, (fa, fb, t0, c))
                h = 0.015

                def glide(t):
                    if t < t0 - h:
                        return fa
                    if t > t0 + h:
                        return fb
                    u = (t - t0 + h) / (2 * h)
                    return math.exp(math.log(fa) + math.log(fb / fa) * (0.5 - 0.5 * math.cos(math.pi * u)))
                x = pulses(glide, 0.45)
                c = dsp.pitch_crossing(x, SR, t0 - 0.1, t0 + 0.12, fa, fb)
                self.assertIsNotNone(c)
                errs.append(c - t0)
        self.assertLess(max(abs(e) for e in errs), 0.012)
        self.assertLess(abs(float(np.mean(errs))), 0.004)                        # no systematic lag
        # no change in the stretch: nothing to report
        x = pulses(lambda t: 120.0, 0.4)
        self.assertIsNone(dsp.pitch_crossing(x, SR, 0.1, 0.3, 120.0, 150.0))

    def test_voicing_onset(self):
        for f in (70.0, 130.0, 260.0):
            for noise in (0.0, 0.06):                     # after silence, after an unvoiced consonant
                x = pulses(lambda t: f, 0.45, start=0.15, noise_before=noise)
                c = dsp.voicing_onset(x, SR, 0.05, 0.3, f)
                self.assertIsNotNone(c)
                self.assertLess(abs(c - 0.15), 0.004, (f, noise, c))
        self.assertIsNone(dsp.voicing_onset(np.zeros(SR // 2), SR, 0.05, 0.3, 120.0))

    def test_local_period_track_is_symmetric(self):
        x = pulses(lambda t: 100.0 if t < 0.2 else 150.0, 0.4)
        t, f = dsp.local_period_track(x, SR, 0.05, 0.35, 85.0, 170.0)
        # (a frame whose split point falls exactly on a synthetic impulse can be off: 98 %)
        self.assertGreater(np.mean(np.abs(f[t < 0.185] - 100.0) < 1.5), 0.98)
        self.assertGreater(np.mean(np.abs(f[t > 0.215] - 150.0) < 2.0), 0.98)


if __name__ == '__main__':
    unittest.main()
