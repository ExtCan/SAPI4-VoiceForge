"""Behaviour of every effect on synthetic signals (exact, engine-free): lengths, determinism,
measured vibrato depth/rate, pitch-shift accuracy, autotune snapping, monotone flatness,
tremolo depth, ring-mod sidebands, bitcrush levels, echo timing, reverb tails, whisper,
filters, events steering sing/boing, laughing/crying modulation and the public PSOLA API.
The pitch measurements use voiceforge.fx.measure (zero crossings of the isolated fundamental),
an algorithm independent of the effects' own tracker."""
import math
import unittest

import numpy as np

from voiceforge import fx
from voiceforge.fx import measure as M
from voiceforge.fx import pitch as P


def vowel(sr, f0=140.0, sec=1.2, **kw):
    return M.synth_vowel(sr, f0, sec, **kw)


def cents_of(f, ref):
    return 1200.0 * np.log2(np.asarray(f) / ref)


def env_rms(y, sr, win=0.005):
    t, e = M.envelope(y, sr, win)
    return t, e


class TestGeneral(unittest.TestCase):
    def test_lengths_types_all_effects_and_presets(self):
        for sr in (8000, 11025, 22050, 44100):
            x = fx.to_int16(vowel(sr, 130.0, 0.5))
            chains = [[{'effect': n}] for n in fx.EFFECTS] + [fx.preset_chain(n) for n in fx.PRESETS]
            for ch in chains:
                y = fx.apply(x, sr, ch)
                self.assertEqual(y.dtype, np.int16)
                if fx.changes_length(ch):          # an emotion style: the line gets longer
                    self.assertGreater(len(y), len(x), (sr, ch))
                else:
                    self.assertEqual(len(y), len(x), (sr, ch))
            self.assertEqual(len(fx.apply(x[:1], sr, fx.preset_chain('Bell choir'))), 1)
            self.assertEqual(len(fx.apply(x[:0], sr, fx.preset_chain('Bell choir'))), 0)

    def test_identity_cases(self):
        x = fx.to_int16(vowel(22050, 130.0, 0.4))
        self.assertTrue(np.array_equal(fx.apply(x, 22050, []), x))
        self.assertTrue(np.array_equal(fx.apply(x, 22050, [{'effect': 'eq'}]), x))
        self.assertTrue(np.array_equal(fx.apply(x, 22050, [{'effect': 'pitch_shift'}]), x))
        self.assertTrue(np.array_equal(fx.apply(x, 22050, [{'effect': 'echo', 'enabled': False}]), x))
        self.assertTrue(np.array_equal(fx.apply(x, 22050, [{'effect': 'reverb', 'mix': 0}]), x))

    def test_determinism_and_seed(self):
        x = fx.to_int16(vowel(11025, 150.0, 0.8))
        for ch in ([{'effect': 'rasp'}], [{'effect': 'whisperize'}], [{'effect': 'deranged'}], fx.preset_chain('Underwater')):
            a = fx.apply(x, 11025, ch, seed=5)
            b = fx.apply(x, 11025, ch, seed=5)
            c = fx.apply(x, 11025, ch, seed=6)
            self.assertTrue(np.array_equal(a, b))
            self.assertFalse(np.array_equal(a, c), ch)

    def test_float_input_and_clipping(self):
        x = vowel(11025, 150.0, 0.3) * 5.0
        y = fx.apply(x, 11025, [{'effect': 'tremolo', 'depth': 0}])
        self.assertEqual(int(np.max(y)), 32767)
        with self.assertRaises(ValueError):
            fx.apply(np.zeros((10, 2)), 11025, [])
        with self.assertRaises(ValueError):
            fx.apply(np.zeros(10), 2000, [{'effect': 'echo'}])


class TestPitchEffects(unittest.TestCase):
    def test_vibrato_depth_and_rate_are_exact(self):
        for sr in (22050, 11025, 8000):
            x = vowel(sr, 150.0, 2.0)
            for depth, rate in ((60.0, 5.0), (200.0, 3.0), (25.0, 8.0)):
                y = fx.apply_float(x, sr, [{'effect': 'vibrato', 'depth': depth, 'rate': rate}])
                d, r = M.vibrato_exact(y, sr, 150.0)
                self.assertLess(abs(d - depth) / depth, 0.03, (sr, depth, rate, d))
                self.assertLess(abs(r - rate), 0.02, (sr, depth, rate, r))

    def test_pitch_shift_ratio(self):
        sr = 22050
        x = vowel(sr, 120.0, 1.0)
        for st in (7.0, -5.0, 12.0):
            y = fx.apply_float(x, sr, [{'effect': 'pitch_shift', 'semitones': st}])
            f0 = 120.0 * 2 ** (st / 12.0)
            t, f = M.cycle_pitch(y, sr, f0)
            m = (t > 0.15) & (t < 0.85)
            self.assertLess(abs(np.median(cents_of(f[m], f0))), 5.0, st)
            self.assertLess(np.percentile(np.abs(cents_of(f[m], f0)), 95), 10.0, st)

    def test_formants_kept_or_moved(self):
        sr = 22050
        x = vowel(sr, 110.0, 1.0, formants=((800, 80), (1300, 90), (2600, 120)))

        def centroid_band(y):          # spectral centroid of the 300..2000 Hz band = F1/F2 region
            Y = np.abs(np.fft.rfft(y[2000:-2000] * np.hanning(len(y) - 4000))) ** 2
            f = np.fft.rfftfreq(len(y) - 4000, 1.0 / sr)
            m = (f > 300) & (f < 2000)
            return float(np.sum(f[m] * Y[m]) / np.sum(Y[m]))
        c0 = centroid_band(x)
        c_shift = centroid_band(fx.apply_float(x, sr, [{'effect': 'pitch_shift', 'semitones': 5}]))
        c_form = centroid_band(fx.apply_float(x, sr, [{'effect': 'pitch_shift', 'semitones': 5, 'formant': 4}]))
        self.assertLess(abs(c_shift - c0) / c0, 0.08)
        self.assertGreater(c_form, c0 * 1.12)

    def test_autotune_snaps_to_the_scale(self):
        sr = 22050
        x = vowel(sr, 150.0, 2.0, f0_curve=lambda t: 150.0 * 2 ** (t / 2.0))      # glide up one octave
        mask = [0, 2, 4, 5, 7, 9, 11]
        y = fx.apply_float(x, sr, [{'effect': 'autotune', 'key': 'C', 'scale': 'major', 'speed': 0}])
        half = len(y) // 2                                   # measure each half in its own band (no harmonics)
        t1, f1 = M.cycle_pitch(y[:half], sr, 178.0, 0.75, 1.35)
        t2, f2 = M.cycle_pitch(y[half:], sr, 252.0, 0.75, 1.35)
        f = np.concatenate([f1[t1 > 0.1], f2[t2 < 0.9]])
        c = 1200 * np.log2(f / 440.0) + 6900
        notes = np.array([n for n in range(40, 90) if n % 12 in mask]) * 100.0
        dev = np.array([np.min(np.abs(notes - v)) for v in c])
        self.assertLess(np.median(dev), 8.0)                      # per cycle: includes PSOLA grain jitter
        self.assertGreater(np.mean(dev < 15.0), 0.85)
        hit = {int(round(v / 100.0)) % 12 for v in c[dev < 15.0]}
        self.assertTrue(hit <= set(mask), hit)
        self.assertGreaterEqual(len(hit), 5)
        # amount 0 leaves the glide alone
        y0 = fx.apply_float(x, sr, [{'effect': 'autotune', 'amount': 0}])
        t0, f0 = M.cycle_pitch(y0[half:], sr, 252.0, 0.75, 1.35)
        c0 = 1200 * np.log2(f0[t0 < 0.9] / 440.0) + 6900
        dev0 = np.array([np.min(np.abs(notes - v)) for v in c0])
        self.assertGreater(np.median(dev0), 20.0)

    def test_monotone_is_flat_on_the_note(self):
        sr = 11025
        x = vowel(sr, 180.0, 1.5, f0_curve=lambda t: 180.0 * 2 ** (0.4 * math.sin(4 * t)))
        y = fx.apply_float(x, sr, [{'effect': 'monotone', 'note': 57}])
        t, f = M.cycle_pitch(y, sr, 220.0)
        m = (t > 0.1) & (t < 1.4)
        self.assertLess(np.median(np.abs(cents_of(f[m], 220.0))), 10.0)   # cycle-to-cycle (grain jitter)
        ta, fa = M.f0_acf(y, sr, fmin=100.0, fmax=400.0, win_s=0.03)
        self.assertLess(np.percentile(np.abs(cents_of(fa[fa > 0], 220.0)), 90), 10.0)   # the held pitch
        y2 = fx.apply_float(x, sr, [{'effect': 'monotone', 'note': 'A2', 'fit_octave': 1}])   # nearest A is A3 for 180 Hz
        t2, f2 = M.cycle_pitch(y2, sr, 220.0)
        self.assertLess(abs(np.median(cents_of(f2[(t2 > 0.2) & (t2 < 1.3)], 220.0))), 6.0)

    def test_harmony_adds_intervals(self):
        sr = 22050
        x = vowel(sr, 150.0, 1.0)
        y = fx.apply_float(x, sr, [{'effect': 'harmony', 'voices': 1, 'interval2': 7, 'detune': 0, 'level': 100}])
        Y = np.abs(np.fft.rfft(y[2000:-2000]))
        f = np.fft.rfftfreq(len(y) - 4000, 1.0 / sr)
        f5 = 150.0 * 2 ** (7 / 12.0)
        band = lambda fc: Y[(f > fc * 0.98) & (f < fc * 1.02)].max()
        self.assertGreater(band(f5), 0.3 * band(150.0))

    def test_sing_follows_word_events(self):
        sr = 22050
        x = vowel(sr, 140.0, 1.8)
        notes = [[57, 0, 1], [60, 1, 1], [64, 2, 1], [55, 3, 1]]
        ev = [{'type': 'word', 'pos': int(p * sr), 'text': 'la'} for p in (0.0, 0.45, 0.9, 1.35)]
        ch = [{'effect': 'sing', 'notes': notes, 'unit': 'word', 'fit_octave': 0, 'glide': 0, 'vib_depth': 0}]
        y = fx.apply_float(x, sr, ch, events=ev)
        for k, n in enumerate(notes):
            f0 = 440.0 * 2 ** ((n[0] - 69) / 12.0)
            seg = y[int((0.45 * k + 0.08) * sr):int((0.45 * k + 0.4) * sr)]
            t, f = M.cycle_pitch(seg, sr, f0, 0.8, 1.25)
            self.assertLess(abs(np.median(cents_of(f, f0))), 8.0, (k, n))

    def test_sing_onsets_without_events(self):
        sr = 11025
        burst = vowel(sr, 140.0, 0.3)
        x = np.concatenate([burst, np.zeros(int(0.1 * sr)), burst, np.zeros(int(0.1 * sr)), burst])
        notes = [[60, 0, 4], [67, 4, 4], [64, 8, 4]]
        y = fx.apply_float(x, sr, [{'effect': 'sing', 'notes': notes, 'unit': 'auto', 'fit_octave': 0, 'glide': 0,
                                    'vib_depth': 0}])
        step = len(burst) + int(0.1 * sr)
        for k, n in enumerate(notes):
            f0 = 440.0 * 2 ** ((n[0] - 69) / 12.0)
            seg = y[k * step + int(0.06 * sr):k * step + len(burst) - int(0.04 * sr)]
            t, f = M.cycle_pitch(seg, sr, f0, 0.8, 1.25)
            self.assertLess(abs(np.median(cents_of(f, f0))), 10.0, (k, n))

    def test_boing_bounces_at_word_events(self):
        sr = 22050
        x = vowel(sr, 150.0, 1.6)
        ev = [{'type': 'word', 'pos': int(0.4 * sr)}, {'type': 'word', 'pos': int(1.0 * sr)}]
        y = fx.apply_float(x, sr, [{'effect': 'boing', 'depth': 6, 'freq': 7, 'decay': 100}], events=ev)
        t, f = M.f0_acf(y, sr, fmin=80.0, fmax=300.0, win_s=0.02, hop_s=0.004)
        c = np.where(f > 0, cents_of(np.maximum(f, 1.0), 150.0), np.nan)
        quiet = (t > 0.88) & (t < 0.99)       # the word at 0.4 s stopped the clock; its bounce has died
        after = (t > 1.0) & (t < 1.15)
        self.assertLess(np.nanmax(np.abs(c[quiet])), 20.0)
        self.assertGreater(np.nanmax(np.abs(c[after])), 250.0)
        self.assertLess(np.nanmax(np.abs(c)), 640.0)

    def test_deranged_and_clock_fallback(self):
        sr = 11025
        x = vowel(sr, 150.0, 2.0)
        y = fx.apply_float(x, sr, [{'effect': 'deranged', 'range': 8, 'wobble': 0, 'interval': 300}])
        t, f = M.f0_acf(y, sr, fmin=70.0, fmax=300.0, win_s=0.025)
        c = cents_of(f[f > 0], 150.0)
        self.assertGreater(np.std(c), 150.0)
        self.assertLess(np.max(np.abs(c)), 830.0)

    def test_laughing_pulses_at_the_laugh_rate(self):
        sr = 11025
        x = vowel(sr, 160.0, 3.0)
        y = fx.apply_float(x, sr, [{'effect': 'hysterical', 'intensity': 100, 'laugh_rate': 5.0}])
        t, e = env_rms(y, sr, 0.005)
        e = e - np.mean(e)
        E = np.abs(np.fft.rfft(e * np.hanning(len(e))))
        fr = np.fft.rfftfreq(len(e), 0.005)
        band = (fr > 1.0) & (fr < 15.0)
        self.assertLess(abs(fr[band][np.argmax(E[band])] - 5.0), 0.6)
        tt, f = M.cycle_pitch(y, sr, 160.0 * 2 ** (1 / 12.0), 0.6, 1.8)
        self.assertGreater(np.std(cents_of(f, 160.0)), 80.0)        # "ha-ha" pitch jumps

    def test_crying_raises_shakes_and_gasps(self):
        sr = 11025
        x = np.concatenate([vowel(sr, 150.0, 1.0), np.zeros(int(0.8 * sr)), vowel(sr, 150.0, 1.0)])
        y = fx.apply_float(x, sr, [{'effect': 'crying', 'intensity': 100, 'sob_rate': 1.0}])
        t, f = M.cycle_pitch(y[:sr], sr, 150.0 * 2 ** (1.5 / 12), 0.6, 1.8)
        c = cents_of(f, 150.0)
        self.assertGreater(np.median(c), 60.0)
        self.assertGreater(np.std(c), 40.0)
        gap = y[int(1.05 * sr):int(1.75 * sr)]
        self.assertGreater(M.rms_db(gap), -60.0)                       # gasps in the pause

    def test_rasp_adds_jitter(self):
        sr = 22050
        x = vowel(sr, 130.0, 1.0)
        y = fx.apply_float(x, sr, [{'effect': 'rasp', 'jitter': 4, 'shimmer': 0, 'noise': 0, 'creak': 0}])
        t, f = M.cycle_pitch(y, sr, 130.0)
        j = np.mean(np.abs(np.diff(1.0 / f[(t > 0.1) & (t < 0.9)]))) * 130.0
        self.assertGreater(j, 0.02)

    def test_shout_brighter_louder_higher(self):
        sr = 22050
        x = vowel(sr, 130.0, 1.0) * 0.3
        y = fx.apply_float(x, sr, [{'effect': 'shout'}])
        self.assertGreater(M.spectral_centroid(y, sr), M.spectral_centroid(x, sr) * 1.2)
        self.assertGreater(M.rms_db(y), M.rms_db(x) + 6.0)
        self.assertLessEqual(np.max(np.abs(y)), 1.0)
        t, f = M.cycle_pitch(y, sr, 130.0 * 2 ** (3 / 12.0))
        self.assertLess(abs(np.median(cents_of(f[(t > 0.2) & (t < 0.8)], 130.0)) - 300.0), 15.0)


class TestOtherEffects(unittest.TestCase):
    def test_tremolo_depth(self):
        sr = 11025
        x = np.sin(2 * np.pi * 1000 * np.arange(sr) / sr) * 0.5
        y = fx.apply_float(x, sr, [{'effect': 'tremolo', 'depth': 60, 'rate': 4}])
        t, e = env_rms(y, sr, 0.004)
        self.assertAlmostEqual(e.min() / e.max(), 0.4, delta=0.03)

    def test_ring_mod_sidebands(self):
        sr = 22050
        x = np.sin(2 * np.pi * 500 * np.arange(sr) / sr) * 0.5
        y = fx.apply_float(x, sr, [{'effect': 'ring_mod', 'freq': 80}])
        Y = np.abs(np.fft.rfft(y))
        f = np.fft.rfftfreq(len(y), 1.0 / sr)
        top = sorted(f[np.argsort(Y)[-2:]])
        self.assertEqual([round(v) for v in top], [420, 580])

    def test_bitcrush(self):
        sr = 22050
        x = np.sin(2 * np.pi * 300 * np.arange(sr) / sr) * 0.9
        y = fx.apply_float(x, sr, [{'effect': 'bitcrush', 'bits': 3, 'rate': 2205}])
        self.assertLessEqual(len(np.unique(np.round(y, 9))), 2 ** 3 + 1)
        runs = np.diff(np.nonzero(np.diff(y) != 0)[0])
        self.assertAlmostEqual(float(np.median(runs)), 10.0, delta=1.0)

    def test_echo_timing_and_feedback(self):
        sr = 8000
        x = np.zeros(sr)
        x[100] = 0.5
        y = fx.apply_float(x, sr, [{'effect': 'echo', 'delay': 100, 'feedback': 50, 'damping': 0, 'mix': 100}])
        self.assertAlmostEqual(y[900], 0.5, places=9)
        self.assertAlmostEqual(y[1700], 0.25, places=9)

    def test_reverb_tail_grows_with_room(self):
        sr = 11025
        x = np.zeros(3 * sr)
        x[10] = 0.5

        def t60(room):
            y = fx.apply_float(x, sr, [{'effect': 'reverb', 'room': room, 'mix': 100, 'predelay': 0}])
            e = np.cumsum(y[::-1] ** 2)[::-1]
            e = 10 * np.log10(e / e[0] + 1e-30)
            return 2.0 * (np.argmax(e < -35) - np.argmax(e < -5)) / sr
        a, b = t60(20), t60(90)
        self.assertGreater(b, 2.0 * a)
        self.assertGreater(a, 0.2)

    def test_whisper_removes_pitch(self):
        sr = 11025
        x = vowel(sr, 140.0, 1.0)
        y = fx.apply_float(x, sr, [{'effect': 'whisperize'}])
        self.assertGreater(M.voiced_fraction(x, sr), 0.9)
        self.assertLess(M.voiced_fraction(y, sr), 0.1)
        self.assertGreater(M.rms_db(y), M.rms_db(x) - 8.0)

    def test_filters(self):
        sr = 22050
        x = np.random.default_rng(1).normal(0, 0.1, sr)
        tel = fx.apply_float(x, sr, [{'effect': 'telephone', 'noise': 0, 'drive': 0}])
        self.assertLess(M.band_energy_ratio(tel, sr, 0, 150), 0.01)
        self.assertLess(M.band_energy_ratio(tel, sr, 5000, sr / 2), 0.02)
        uw = fx.apply_float(x, sr, [{'effect': 'underwater', 'warble': 0, 'gurgle': 0, 'bubbles': 0}])
        self.assertLess(M.spectral_centroid(uw, sr), 0.3 * M.spectral_centroid(x, sr))
        eq = fx.apply_float(x, sr, [{'effect': 'eq', 'lowcut': 500, 'highcut': 2000}])
        self.assertGreater(M.band_energy_ratio(eq, sr, 300, 3000), 0.85)

    def test_chorus_level(self):
        sr = 22050
        x = vowel(sr, 140.0, 1.0)
        y = fx.apply_float(x, sr, [{'effect': 'chorus', 'voices': 3, 'mix': 50}])
        self.assertLess(abs(M.rms_db(y) - M.rms_db(x)), 2.0)
        self.assertFalse(np.allclose(y, x))


class TestPublicPsola(unittest.TestCase):
    def test_pitch_track(self):
        sr = 16000
        x = vowel(sr, 180.0, 1.0)
        t, f = fx.pitch_track(fx.to_int16(x), sr)
        self.assertAlmostEqual(t[1] - t[0], 0.005)
        v = f[(t > 0.1) & (t < 0.9)]
        self.assertGreater(np.mean(v > 0), 0.98)
        self.assertLess(abs(np.median(cents_of(v[v > 0], 180.0))), 3.0)
        z, fz = fx.pitch_track(np.zeros(4000, dtype=np.int16), sr)
        self.assertTrue(np.all(fz == 0))

    def test_ratio_curve_callable_and_stretch(self):
        sr = 22050
        x = fx.to_int16(vowel(sr, 120.0, 1.0))
        y = fx.psola(x, sr, None, 2.0)
        self.assertEqual(y.dtype, np.int16)
        self.assertEqual(len(y), len(x))
        t, f = M.cycle_pitch(y, sr, 240.0)
        self.assertLess(abs(np.median(cents_of(f[(t > 0.1) & (t < 0.9)], 240.0))), 4.0)
        tr = fx.pitch_track(x, sr)
        y2 = fx.psola(x, sr, tr, (np.array([0.0, 1.0]), np.array([200.0, 200.0])))
        t2, f2 = M.cycle_pitch(y2, sr, 200.0)
        self.assertLess(abs(np.median(cents_of(f2[(t2 > 0.1) & (t2 < 0.9)], 200.0))), 4.0)
        y3 = fx.psola(x, sr, None, lambda ts, f: 150.0)
        t3, f3 = M.cycle_pitch(y3, sr, 150.0)
        self.assertLess(abs(np.median(cents_of(f3[(t3 > 0.1) & (t3 < 0.9)], 150.0))), 4.0)
        y4 = fx.time_stretch(x, sr, 2.0)
        self.assertEqual(len(y4), 2 * len(x))
        t4, f4 = M.cycle_pitch(y4, sr, 120.0)
        self.assertLess(abs(np.median(cents_of(f4[(t4 > 0.2) & (t4 < 1.8)], 120.0))), 4.0)
        y5 = fx.psola(x, sr, None, 1.0, out_len=len(x) // 2)
        self.assertEqual(len(y5), len(x) // 2)
        with self.assertRaises(ValueError):
            fx.psola(x, sr, None, -1.0)

    def test_events_from_timeline_dict(self):
        ev = fx.events_from_render({'words': [{'start': 10, 'text': 'hi'}], 'phones': [{'sample': 12, 'name': 'AY1'}]})
        self.assertEqual([(e['type'], e['pos']) for e in ev], [('word', 10), ('phone', 12)])


def onset_signal(sr, blip_hz=434.0, blip_s=0.015, gap_s=0.03, f0=110.0, sec=1.0, seed=3):
    """A 110 Hz vowel after a short high-pitched blip, like the 'Ch' of "Check" (the tracker reports
    a few voiced frames at 434 Hz there before the real 110 Hz voicing)."""
    rng = np.random.default_rng(seed)
    blip = 0.5 * vowel(sr, blip_hz, blip_s)
    gap = rng.normal(0, 0.003, int(gap_s * sr))
    return np.concatenate([np.zeros(int(0.05 * sr)), blip, gap, vowel(sr, f0, sec), np.zeros(int(0.05 * sr))])


def median_hz(y, sr, t0=0.3):
    t, f = fx.pitch_track(y, sr)
    m = (t > t0) & (f > 0)
    return float(np.median(f[m]))


class TestOctaveFit(unittest.TestCase):
    """fit_octave (monotone, sing): the octave follows the voice's register, not an onset blip
    (regression: the old 5-mark lock put "Check the settings first." two octaves up)."""

    def test_spurious_onset_does_not_pick_the_octave(self):
        for sr in (22050, 11025):
            x = onset_signal(sr)
            t, f = fx.pitch_track(x, sr)
            v = f[f > 0]
            self.assertGreater(v[0], 400.0, 'the test signal must start with a spurious high "voiced" blip')
            y = fx.apply_float(x, sr, [{'effect': 'monotone', 'note': 57}])
            self.assertLess(abs(cents_of(median_hz(y, sr), 110.0)), 10.0, sr)        # A2, not A4
            y = fx.apply_float(x, sr, [{'effect': 'sing', 'melody': 'funeral_march', 'unit': 'onset'}])
            self.assertLess(abs(cents_of(median_hz(y, sr), 110.0)), 700.0, sr)       # the tune near 110 Hz

    def test_the_first_voiced_stretch_sets_the_register(self):
        # a long (counted) stretch is the register: 0.4 s at 440 Hz, then 110 Hz -> stays on A4
        sr = 22050
        x = np.concatenate([vowel(sr, 440.0, 0.4), np.zeros(int(0.1 * sr)), vowel(sr, 110.0, 0.8)])
        y = fx.apply_float(x, sr, [{'effect': 'monotone', 'note': 57}])
        t, f = fx.pitch_track(y, sr)
        late = f[(t > 0.7) & (f > 0)]
        self.assertLess(abs(np.median(cents_of(late, 440.0))), 10.0)

    def test_near_the_boundary_stays_in_one_octave(self):
        sr = 22050
        b = 110.0 * 2 ** 0.5                            # half way between A2 and A3
        x = vowel(sr, b, 2.0, f0_curve=lambda t: b * 2 ** (0.4 / 12 * np.sin(2 * np.pi * 0.7 * t)))
        y = fx.apply_float(x, sr, [{'effect': 'monotone', 'note': 57}])
        t, f = fx.pitch_track(y, sr)
        c = cents_of(f[(t > 0.15) & (t < 1.85) & (f > 0)], 110.0)
        on_a2, on_a3 = np.mean(np.abs(c) < 50), np.mean(np.abs(c - 1200) < 50)
        self.assertGreater(max(on_a2, on_a3), 0.97, (on_a2, on_a3))

    def test_fitted_note_stays_in_the_tracker_range(self):
        sr = 22050
        y = fx.apply_float(vowel(sr, 70.0, 1.2), sr, [{'effect': 'monotone', 'note': 57}])
        self.assertLess(abs(cents_of(median_hz(y, sr, 0.2), 110.0)), 10.0)          # A2, not A1 (55 Hz)
        y = fx.apply_float(vowel(sr, 70.0, 1.2), sr, [{'effect': 'monotone', 'note': 'A1', 'fit_octave': 0}])
        t, f = M.cycle_pitch(y, sr, 55.0, lo=0.7, hi=1.4)
        self.assertLess(abs(np.median(cents_of(f[(t > 0.2) & (t < 1.0)], 55.0))), 10.0)   # off: exactly A1

    def test_octave_fit_unit(self):
        sr = 10000
        o = P.OctaveFit(5700.0, True, sr)
        self.assertEqual(o.octave(6900.0, 0.0), 1)              # nothing counted yet: the value itself
        for _ in range(20):                                     # a 20 ms blip an octave up ...
            self.assertEqual(o.octave(6900.0, 10.0), 1)
        o.unvoiced()                                            # ... shorter than MIN_RUN_S: dropped
        self.assertEqual(o.wc + o.wp, 0.0)
        for i in range(int(P.OctaveFit.LOCK_S * sr / 10.0) + 1):  # 0.3 s at A2
            k = o.octave(4500.0, 10.0)
        self.assertEqual(k, -1)
        self.assertEqual(o.locked, -1)
        self.assertEqual(o.octave(6900.0, 10.0), -1)            # locked
        self.assertEqual(P.OctaveFit(5700.0, True, sr).octave(9300.0), 1)   # A5 (880 Hz) is above FMAX: A4
        h = P.OctaveFit(5700.0, True, sr)                       # hysteresis: starts in A3's half ...
        h.octave(5400.0, 10.0)
        self.assertEqual(h.octave(5050.0, 10000.0), 0)          # ... locks 50 cents past the boundary: still A3
        self.assertEqual(P.OctaveFit(5700.0, False, sr).octave(4500.0, 10.0), 0)


class TestTrackerArithmetic(unittest.TestCase):
    def test_correlations_are_exact_on_quantised_input(self):
        """The tracker's correlations are exact for int16 / bitcrushed input (so exact ties between
        lags break the same way as in C's sequential sums; an FFT rounds them: regression)."""
        rng = np.random.default_rng(7)
        W = P_ = 90
        q = rng.integers(-3, 4, size=(6, W + P_)) * 512                 # three-bit steps, like bitcrush
        seg = q / 32768.0
        r = P._correlations(seg, W, P_)
        exact = np.array([[sum(int(a) * int(b) for a, b in zip(row[:W], row[t:t + W])) for t in range(P_ + 1)]
                          for row in q], dtype=np.float64) / 2.0 ** 30
        self.assertTrue(np.array_equal(r, exact))


class TestPsolaFlatness(unittest.TestCase):
    """Fractional analysis marks: a held note is flat at 11025 Hz too (regression: whole-sample
    marks gave about 10 cents of cycle jitter and up to 9 cents of bias at 11025 Hz)."""

    def test_held_pitch_is_flat(self):
        for sr in (11025, 22050):
            for f0 in (118.0, 150.0, 210.0):
                x = vowel(sr, f0, 2.0)
                for chain, tgt in (([{'effect': 'monotone', 'note': 57, 'fit_octave': 0}], 220.0),
                                   ([{'effect': 'pitch_shift', 'semitones': 3}], f0 * 2 ** 0.25)):
                    y = fx.apply_float(x, sr, chain)
                    t, f = M.cycle_pitch(y, sr, tgt)
                    c = cents_of(f[(t > 0.3) & (t < 1.7)], tgt)
                    with self.subTest(sr=sr, f0=f0, effect=chain[0]['effect']):
                        self.assertLess(abs(np.mean(c)), 1.5)
                        self.assertLess(np.std(c), 3.0)
                        self.assertLess(np.max(np.abs(c)), 6.0)

    def test_marks_are_fractional_and_phase_locked(self):
        sr = 11025
        f0 = 118.0                                              # period 93.43 samples
        x = np.concatenate([np.zeros(10), vowel(sr, f0, 1.0)])
        xp = np.concatenate([np.zeros(200), x, np.zeros(4000)])
        c = P.TrackerConfig.for_rate(sr)
        tr = P._track(xp, 200, len(x) // c.hop + 8, c)
        mk = P._analysis_marks(xp, 200, tr, c, len(x))
        pos = np.array([p for p, v in zip(mk.pos, mk.voiced) if v])
        d = np.diff(pos[(pos > 0.2 * sr) & (pos < 0.8 * sr)])
        self.assertLess(abs(np.mean(d) - sr / f0), 0.02)        # no drift
        self.assertLess(np.std(d), 0.1)                          # whole-sample marks: 0.49


if __name__ == '__main__':
    unittest.main()
