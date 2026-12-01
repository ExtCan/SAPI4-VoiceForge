"""Tests for voiceforge.ms.transform (parameter-domain voice design).

Fast tests check the exactness claims on the data (LSF warp == per-frame warp, excitation EQ ==
per-bin gain on every decoded voiced spectrum, frame duplication decodes identically, ...).
The engine class renders designed voices with the original msttssyn.dll (tools/sapi4render,
--voice-file, no registry writes) and measures each parameter's effect; the numbers are the ones
quoted in docs/VOICE_DESIGN.md. Set VOICEFORGE_FAST=1 to skip it (about 90 s)."""
import copy
import math
import os
import unittest

import numpy as np

from voiceforge.errors import ValidationError
from voiceforge.ms import analysis as A
from voiceforge.ms import header as hdr
from voiceforge.ms import transform as T
from voiceforge.ms.inventory import unit_excitation, unit_lsf, validate

SR = 22050
TEXT = "We were away a year ago. The quick brown fox jumps over the lazy dog, and my mother is really nice."
_CACHE = {}


def stock(name):
    if name not in _CACHE:
        from voiceforge.ms import MSVoice
        try:
            _CACHE[name] = MSVoice.stock(name)
        except Exception as ex:                         # pack not unpacked on this machine
            raise unittest.SkipTest('stock voice %s unavailable: %s' % (name, ex))
    return _CACHE[name]


def errors(msgs):
    return [m for m in msgs if m.startswith('error')]


class TestDesignObject(unittest.TestCase):
    def test_dict_round_trip(self):
        d = T.VoiceDesign(name='X', pitch_scale=1.3, formant_warp=[(500, 600), (1500, 1700)],
                          excitation_eq=[(1000, 3.0)], duration_scale_by_class={'vowel': 1.2},
                          variants=[{'name': '{name} Phone', 'effects': ['telephone']}])
        j = T.design_to_dict(d)
        self.assertEqual(T.design_from_dict(j), d)
        with self.assertRaises(ValidationError):
            T.design_from_dict({'pitch': 2})

    def test_validation(self):
        self.assertEqual(T.validate_design(T.VoiceDesign()), [])
        self.assertTrue(errors(T.validate_design(T.VoiceDesign(formant_shift=2.0))))
        self.assertTrue(errors(T.validate_design(T.VoiceDesign(formant_warp=[(1000, 900), (900, 1200)]))))
        self.assertTrue(errors(T.validate_design(T.VoiceDesign(gender='robot'))))
        self.assertTrue(errors(T.validate_design(T.VoiceDesign(variants=[{'name': 'x', 'effects': ['nope']}]))))
        w = T.validate_design(T.VoiceDesign(pitch_scale=3.0))
        self.assertTrue(w and all(m.startswith('warning') for m in w))
        # very low pitch: a specific warning about the engine's fade-table over-read
        w = T.validate_design(T.VoiceDesign(pitch_scale=0.25))
        self.assertTrue(any('fade table' in m for m in w), w)
        self.assertFalse(any('fade table' in m for m in T.validate_design(T.VoiceDesign(pitch_scale=0.7))))
        with self.assertRaises(ValidationError):
            T.apply_design(stock('sam'), T.VoiceDesign(speed_scale=10))

    def test_identity_ranges(self):
        """age is a whole number in 0..200 (the header packs it into 16 bits: -5 became 65531)."""
        for bad in (-5, 70000, 201, 30.5, float('nan'), True):
            self.assertTrue(errors(T.validate_design(T.VoiceDesign(age=bad))), bad)
        for good in (0, 6, 30, 70, 200, 30.0):
            self.assertEqual(errors(T.validate_design(T.VoiceDesign(age=good))), [], good)
        self.assertTrue(errors(T.validate_design(T.VoiceDesign(variants=[{'name': 'x', 'effects': ['hall'],
                                                                          'age': 70000}]))))
        self.assertTrue(errors(T.validate_design(T.VoiceDesign(seed=-1))))
        with self.assertRaises(ValidationError):
            T.apply_design(stock('sam'), T.VoiceDesign(age=-5))

    def test_duration_class_names(self):
        """Unknown duration classes are errors (they used to be accepted and ignored)."""
        m = errors(T.validate_design(T.VoiceDesign(duration_scale_by_class={'zzz': 2.0})))
        self.assertTrue(m and 'zzz' in m[0] and 'vowel' in m[0], m)
        ok = {'vowel': 1.2, 'Consonant': 0.9, 'S': 1.5, 'aa1': 1.1, 'NG': 1.0}
        self.assertEqual(errors(T.validate_design(T.VoiceDesign(duration_scale_by_class=ok))), [])
        self.assertEqual(T.duration_key('Vowel'), 'vowel')
        self.assertEqual(T.duration_key('aa1'), 'AA1')
        self.assertIsNone(T.duration_key('AA7'))
        with self.assertRaises(ValidationError):
            T.scale_durations(stock('sam').clone(name='t'), 1.0, {'zzz': 2.0})
        # case-insensitive keys act like the canonical ones
        self.assertEqual(T._duration_factor('AA1', 1.0, {T.duration_key('aa1'): 2.0}), 2.0)

    def test_phone_classes(self):
        self.assertEqual(T.phone_class('AA1'), 'vowel')
        self.assertEqual(T.phone_class('S'), 'fricative')
        self.assertEqual(T.phone_class('NG'), 'nasal')
        self.assertEqual(T._duration_factor('S', 2.0, {'consonant': 0.5}), 1.0)
        self.assertEqual(T._duration_factor('S', 2.0, {'consonant': 0.5, 'S': 2.0}), 4.0)


class TestEffects(unittest.TestCase):
    def response_db(self, h, f):
        H = np.fft.rfft(h, 8192)
        return 20 * np.log10(np.abs(H[int(round(f / SR * 8192))]) + 1e-12)

    def test_fir_designs(self):
        h = T.bandpass_fir(300, 3400, 127)
        self.assertAlmostEqual(self.response_db(h, 1000), 0.0, delta=0.3)
        self.assertLess(self.response_db(h, 100), -20)              # 127 taps: ~330 Hz transition
        self.assertLess(self.response_db(h, 5000), -40)
        m = T.design_fir([(0, -40), (1600, 8), (4000, -30), (11025, -40)], 127)
        self.assertGreater(self.response_db(m, 1600), 5)             # +8 dB vertex, smoothed by 127 taps

    def test_resonator(self):
        c = T.resonator_iir(700, 60)
        h = T._iir_to_fir(c, 4096)
        H = np.abs(np.fft.rfft(h, 8192))
        self.assertAlmostEqual(np.argmax(H) * SR / 8192, 700, delta=10)
        self.assertAlmostEqual(H.max(), 1.0, delta=0.01)

    def test_combination(self):
        e = T.variant_effects(['telephone', 'gain:6', 'hall', 'monotone'])
        kinds = [x['kind'] for x in e]
        self.assertEqual(kinds, ['fir', 'reverb', 'monotone'])
        h = np.convolve(T.bandpass_fir(300, 3400), [10 ** 0.3])
        np.testing.assert_allclose(e[0]['coefs'], h, rtol=1e-6, atol=1e-7)
        e = T.variant_effects(['resonator:700:60', 'resonator:2000:100'])
        self.assertEqual([x['kind'] for x in e], ['iir'])
        self.assertEqual(len(e[0]['coefs']), 5)
        e = T.variant_effects(['pipe', 'telephone'])                # IIR + FIR -> one FIR
        self.assertEqual([x['kind'] for x in e], ['fir'])
        e = T.variant_effects(['whisper', {'kind': 'reverb', 'preset': 6}])
        self.assertEqual([x['kind'] for x in e], ['whisper', 'fir', 'reverb'])
        with self.assertRaises(ValidationError):
            T.variant_effects(['hall', 'stadium'])
        with self.assertRaises(ValidationError):
            T.named_effect('reverb:9')
        for name in T.NAMED_EFFECTS:
            for rec in T.variant_effects([name]):
                hdr.encode_effect(rec)                              # every record is encodable

    def test_effect_ranges(self):
        """Out-of-range effect specs are ValidationErrors, never a traceback or an unstable filter."""
        for spec in ('gain:1000', 'gain:400', 'gain:-61', 'gain:nan', 'resonator:700:-50', 'resonator:700:0',
                     'resonator:20000:50', 'resonator:0:50', 'bandpass:3000:300', 'bandpass:300:3400:0',
                     'bandpass:300:3400:-5', 'bandpass:300:3400:5000', 'bandpass:-10:3000', 'lowpass:0',
                     'lowpass:11025', 'highpass:-5', 'reverb:3.5'):
            with self.assertRaises(ValidationError, msg=spec):
                T.named_effect(spec)
            m = errors(T.validate_design(T.VoiceDesign(variants=[{'name': 'x', 'effects': [spec]}])))
            self.assertTrue(m, spec)
        for spec in ('gain:40', 'gain:-60', 'resonator:700:1', 'bandpass:0:11025', 'bandpass:300:3400:1023'):
            T.variant_effects([spec])
        # raw coefficient dicts: unstable IIR, non-finite or absurd FIR
        for eff in ({'kind': 'iir', 'coefs': [0.003, 1.974, -1.014]}, {'kind': 'iir', 'coefs': [0.0, 0.5]},
                    {'kind': 'fir', 'coefs': [float('nan'), 1.0]}, {'kind': 'fir', 'coefs': [1e30]},
                    {'kind': 'fir', 'coefs': []}):
            with self.assertRaises(ValidationError, msg=str(eff)):
                T.variant_effects([eff])
        T.check_filter('iir', T.resonator_iir(700, 60))
        T.check_filter('fir', [0.25, -0.5, 0.25])


class TestExactEdits(unittest.TestCase):
    """The codebook-domain edits equal the intended per-frame edits."""

    @classmethod
    def setUpClass(cls):
        cls.voice = stock('sam')
        cls.units = list(range(1, 3334, 61))

    def inv(self):
        return copy.deepcopy(self.voice.inventory)

    def test_lsf_value_warp_equals_frame_warp(self):
        inv0 = self.voice.inventory
        inv = self.inv()
        xs, ys = T.formant_warp_knots(1.15)
        r = T.warp_lsf_codebooks(inv, xs, ys)
        self.assertGreater(r['min_gap'], 1e-3)
        for ui in self.units:
            a = np.sort(unit_lsf(inv0, inv0.units[ui]).astype(np.float64), axis=1)
            b = np.sort(unit_lsf(inv, inv.units[ui]).astype(np.float64), axis=1)
            np.testing.assert_allclose(b, np.interp(a, xs, ys), atol=4e-8)
        for cb in inv.lsf_cb:
            self.assertTrue(np.all((cb.data > 0) & (cb.data < 0.5)))
            self.assertTrue(np.all(np.diff(cb.data, axis=1) > 0))

    def test_envelope_warp(self):
        inv = self.inv()
        xs, ys = T.formant_warp_knots(0.85)
        r = T.warp_envelopes(inv, xs, ys)
        self.assertLess(r['lsd_db_median'], 2.5)
        self.assertEqual([cb.data.shape for cb in inv.lsf_cb], [cb.data.shape for cb in self.voice.inventory.lsf_cb])
        self.assertEqual(errors(validate(inv)), [])
        # the mean frame envelope moved like the warp: compare with the analysis estimator
        nb = 257
        f = np.arange(nb) * SR / 512
        e0 = np.mean([-10 * np.log10(T.lsf_power_response(unit_lsf(self.voice.inventory, self.voice.inventory.units[u]), nb)).mean(0)
                      for u in self.units], axis=0)
        e1 = np.mean([-10 * np.log10(T.lsf_power_response(unit_lsf(inv, inv.units[u]), nb)).mean(0) for u in self.units], axis=0)
        band = (f > 300) & (f < 3500)
        best = min(np.linspace(0.7, 1.2, 101), key=lambda al: np.mean(
            ((np.interp(f[band] * al, f, e1) - np.interp(f[band] * al, f, e1).mean()) - (e0[band] - e0[band].mean())) ** 2))
        self.assertAlmostEqual(best, 0.85, delta=0.03)

    def test_bandwidth_keeps_entry_ends(self):
        inv = self.inv()
        T.scale_lsf_bandwidth(inv, 0.5)
        for c0, c1 in zip(self.voice.inventory.lsf_cb, inv.lsf_cb):
            np.testing.assert_allclose(c1.data[:, [0, -1]], c0.data[:, [0, -1]], atol=1e-7)
            g0, g1 = np.diff(c0.data, axis=1), np.diff(c1.data, axis=1)
            narrow = g0 == g0.min(axis=1, keepdims=True)
            self.assertTrue(np.all(g1[narrow] <= g0[narrow] + 1e-7))
            self.assertTrue(np.all(g1 >= 1.2e-3 - 1e-7))
        self.assertEqual(errors(validate(inv)), [])

    def test_excitation_gain_is_per_bin_gain_of_every_spectrum(self):
        inv0 = self.voice.inventory
        inv = self.inv()
        G = T.excitation_gain_curve(3.0, [(500, -2.0), (4000, 4.0)], 512, SR)
        T.apply_excitation_gains(inv, G, level_compensation=False)
        N = 512
        G2 = np.ones(N)
        G2[1:N // 2] = G[1:N // 2]
        G2[N // 2 + 1:] = G[1:N // 2][::-1]
        n = 0
        for ui in self.units[:20]:
            _, _, _, s0 = unit_excitation(inv0, inv0.units[ui], return_spectra=True)
            _, _, _, s1 = unit_excitation(inv, inv.units[ui], return_spectra=True)
            for a, b in zip(s0, s1):
                if a is None:
                    continue
                np.testing.assert_allclose(b, a * G2, rtol=2e-5, atol=2e-5 * np.abs(a).max())
                n += 1
        self.assertGreater(n, 100)                                    # set A and set B frames

    def test_period_rescale_duplicates_exactly(self):
        inv0 = self.voice.inventory
        inv = self.inv()
        r = T.rescale_periods(inv, 0.5)
        self.assertEqual(r['repeat'], 2)
        self.assertEqual(inv.exc_cb_b[0].n, 129)
        self.assertFalse(inv.exc_cb_b[0].data[128].any())
        self.assertEqual(errors(validate(inv)), [])
        for ui in self.units[:15]:
            u0, u1 = inv0.units[ui], inv.units[ui]
            _, _, _, s0 = unit_excitation(inv0, u0, return_spectra=True)
            _, _, _, s1 = unit_excitation(inv, u1, return_spectra=True)
            j = 0
            for f in range(u0.n_frames):
                if u0.period[f] > 0:
                    self.assertEqual(int(u1.period[j]), max(2, int(round(u0.period[f] * 0.5))))
                    for k in range(2):
                        np.testing.assert_allclose(s1[j + k], s0[f], atol=1e-5)
                        np.testing.assert_array_equal(u1.lsf_idx[j + k], u0.lsf_idx[f])
                        self.assertEqual(u1.gain[j + k], u0.gain[f])
                    j += 2
                else:
                    self.assertEqual(int(u1.period[j]), int(u0.period[f]))
                    j += 1
            self.assertEqual(j, u1.n_frames)
        inv = self.inv()
        T.rescale_periods(inv, 1.5)
        u0, u1 = inv0.units[600], inv.units[600]
        np.testing.assert_array_equal(u1.period[u0.period <= 0], u0.period[u0.period <= 0])
        np.testing.assert_array_equal(u1.period[u0.period > 0], np.round(u0.period[u0.period > 0] * 1.5))

    def test_durations_loudness(self):
        v = self.voice.clone(name='t')
        recs0 = copy.deepcopy(v.senones.records)
        r = T.scale_durations(v, 1.5, {'vowel': 1.2})
        self.assertGreater(r['clamped'], 0)
        inv = v.inventory
        for k, (a, b) in enumerate(zip(recs0, v.senones.records)):
            want = a.dur_mean * 1.5 * (1.2 if T.phone_class(a.phone) == 'vowel' else 1.0)
            per = inv.units[k + 1].period.astype(np.int64)
            lim = (3 * per[per > 0].sum() + 2 * (-per[per <= 0]).sum()) * 1000 / SR * 0.95
            self.assertAlmostEqual(b.dur_mean, max(min(want, lim), a.dur_mean), delta=1e-3 * a.dur_mean)
        T.scale_loudness(v, -6.0)
        for a, b in zip(recs0, v.senones.records):
            self.assertAlmostEqual(b.gain / a.gain, 10 ** (-6 / 20), delta=1e-5)

    def test_durations_follow_phone_index_not_row_order(self):
        """A re-sorted Senone table (valid for the engine) gives the same durations."""
        a = self.voice.clone(name='VF A')
        b = self.voice.clone(name='VF B')
        b.senones.records.sort(key=lambda r: (r.phone, r.index))
        self.assertEqual(errors(b.validate()), [])
        self.assertNotEqual([(r.phone, r.index) for r in a.senones.records],
                            [(r.phone, r.index) for r in b.senones.records])
        ra, rb = T.scale_durations(a, 2.5), T.scale_durations(b, 2.5)
        self.assertEqual(ra['clamped'], rb['clamped'])
        da = {(r.phone, r.index): r.dur_mean for r in a.senones.records}
        db = {(r.phone, r.index): r.dur_mean for r in b.senones.records}
        self.assertEqual(da, db)
        for ui, r in T.senone_units(b):
            self.assertIs(b.senone_of(ui), r)

    def test_roughness_and_breathiness(self):
        inv0 = self.voice.inventory
        inv = self.inv()
        T.add_roughness(inv, 0.5, seed=3)
        for ui in self.units[:20]:
            u0, u1 = inv0.units[ui], inv.units[ui]
            uv = u0.period <= 0
            np.testing.assert_array_equal(u1.gain[uv], u0.gain[uv])
            if (~uv).any():
                self.assertFalse(np.array_equal(u1.gain[~uv], u0.gain[~uv]))
        inv = self.inv()
        r = T.add_breathiness(inv, 1.0, seed=3, units=self.units[:15])
        self.assertAlmostEqual(r['cutoff_hz'], 1894.9, delta=1.0)
        cut_a = [k for k, (a, _) in enumerate(T._split_ranges(inv.exc_cb_a)) if a >= 44]
        changed = 0
        for ui in self.units[:15]:
            u0, u1 = inv0.units[ui], inv.units[ui]
            for f in range(u0.n_frames):
                if u0.exc[f] is None:
                    continue
                if u0.exc_set(f, 13) == 'A':
                    low = [k for k in range(11) if k not in cut_a]
                    np.testing.assert_array_equal(u1.exc[f][low], u0.exc[f][low])
                changed += int(not np.array_equal(u1.exc[f], u0.exc[f]))
        self.assertGreater(changed, 20)
        self.assertEqual(errors(validate(inv)), [])

    def test_apply_design_leaves_input_alone(self):
        v = self.voice
        before = v.streams()
        d = T.VoiceDesign(name='VF Test Design', gender='female', age=14, speaker='Tester', style='Bright',
                          pitch_scale=1.25, tilt_db_per_oct=2, loudness_db=-1, roughness=0.2,
                          variants=[{'name': '{name} on the Phone', 'effects': ['telephone']},
                                    {'name': 'hidden one', 'effects': ['whisper'], 'hidden': True, 'chr_tag': 'Psst'},
                                    {'name': '{name} High', 'pitch_scale': 1.2}])
        nv, rep = T.apply_design(v, d, return_report=True)
        self.assertEqual(v.streams(), before)
        self.assertNotEqual(nv.guid, v.guid)
        self.assertEqual((nv.name, nv.gender, nv.age, nv.speaker, nv.style), ('VF Test Design', 'female', 14, 'Tester', 'Bright'))
        self.assertEqual(nv.base_pitch_hz, 125)
        names = [x['mode_name'] for x in nv.variants]
        self.assertIn('VF Test Design on the Phone', names)
        self.assertIn('VF Test Design Whisper', names)              # Sam's hidden whisper, renamed
        self.assertEqual(nv.variant('VF Test Design High')['base_pitch_hz'], 150)
        self.assertEqual(hdr.NULL_GUID, nv.variant('hidden one')['new_mode_guid'])
        self.assertEqual(errors(nv.validate()), [])
        self.assertIn('excitation_eq', rep)


def _engine():
    if os.environ.get('VOICEFORGE_FAST'):
        raise unittest.SkipTest('VOICEFORGE_FAST=1: engine tests skipped')
    from voiceforge.engines import sapi4
    if not sapi4.available():
        raise unittest.SkipTest('sapi4render / msttssyn.dll not available')
    return sapi4


class TestRealEngine(unittest.TestCase):
    """Each parameter rendered by the original engine and measured (docs/VOICE_DESIGN.md)."""

    @classmethod
    def setUpClass(cls):
        cls.sapi4 = _engine()
        cls.sam = stock('sam')
        cls.base = cls.render(cls.sam.clone(name='VF Base'))

    @classmethod
    def render(cls, voice, variant=None):
        return cls.sapi4.render_voice_file(voice, TEXT, variant=variant).pcm.astype(np.float64)

    def design(self, **kw):
        return self.render(T.apply_design(self.sam, T.VoiceDesign(name='VF T', **kw)))

    def test_pitch(self):
        f0 = A.f0_stats(self.base, SR, fmin=35)['median']
        for ps, per, lo, hi in ((1.5, None, 1.45, 1.55), (0.6, None, 0.57, 0.63), (2.0, 1.0, 1.80, 1.95), (2.0, None, 1.95, 2.05)):
            r = A.f0_stats(self.design(pitch_scale=ps, period_scale=per), SR, fmin=35)['median'] / f0
            self.assertTrue(lo <= r <= hi, 'pitch x%s (period_scale %s): measured F0 ratio %.3f' % (ps, per, r))

    def test_formants(self):
        for fs in (0.85, 1.2):
            al = A.envelope_warp_factor(self.base, self.design(formant_shift=fs), SR)
            self.assertAlmostEqual(al, fs, delta=0.03 * fs)

    def test_bandwidth_tilt_level_duration(self):
        b0 = A.formants(self.base, SR)['bw']
        sharp = A.formants(self.design(bandwidth_scale=0.5), SR)['bw']
        self.assertLess(sharp[0] / b0[0], 0.85)
        t0 = A.spectral_tilt(self.base, SR)
        x = self.design(tilt_db_per_oct=4.0)
        self.assertGreater(A.spectral_tilt(x, SR) - t0, 2.0)
        self.assertAlmostEqual(A.active_level_db(x, SR), A.active_level_db(self.base, SR), delta=1.5)
        r = A.active_duration(self.design(speed_scale=1.4), SR) / A.active_duration(self.base, SR)
        self.assertAlmostEqual(r, 1.4, delta=0.07)
        d = A.active_level_db(self.design(loudness_db=-6.0), SR) - A.active_level_db(self.base, SR)
        self.assertAlmostEqual(d, -6.0, delta=0.3)

    def test_voice_quality(self):
        s0 = A.period_perturbation(self.base, SR)['shimmer_db']
        self.assertGreater(A.period_perturbation(self.design(roughness=1.0), SR)['shimmer_db'] - s0, 0.5)
        h0 = A.hnr_db(self.base, SR, band=(1500, 4500))
        self.assertLess(A.hnr_db(self.design(breathiness=1.0), SR, band=(1500, 4500)) - h0, -1.0)

    def test_stored_period_jitter_has_no_pitch_effect(self):
        v = self.sam.clone(name='VF Jitter')
        rng = np.random.default_rng(3)
        for u in v.inventory.units:
            if u is not None:
                p = u.period.astype(float)
                u.period = np.where(p > 0, np.maximum(10, np.round(p * (1 + 0.15 * rng.standard_normal(len(p))))), p).astype(np.int32)
        x = self.render(v)
        self.assertAlmostEqual(A.f0_stats(x, SR)['median'] / A.f0_stats(self.base, SR)['median'], 1.0, delta=0.02)

    def test_variants(self):
        d = T.VoiceDesign(name='VF FX', keep_variants=False, variants=[
            {'name': '{name} Phone', 'effects': ['telephone']}, {'name': '{name} Mono', 'effects': ['monotone']},
            {'name': '{name} Whisper', 'effects': ['whisper']}])
        v = T.apply_design(self.sam, d)
        hf0 = A.band_level_db(self.base, SR, 3400, 11025)
        ph = self.render(v, 'VF FX Phone')
        self.assertLess(A.band_level_db(ph, SR, 3400, 11025) - hf0, -10)      # Sam -11.8 dB, Mike -20.9 dB
        mono = A.f0_stats(self.render(v, 'VF FX Mono'), SR)
        self.assertAlmostEqual(mono['median'], v.base_pitch_hz, delta=0.05 * v.base_pitch_hz)
        self.assertLess(A.f0_stats(self.render(v, 'VF FX Whisper'), SR)['voiced_frac'], 0.15)


if __name__ == '__main__':
    unittest.main()
