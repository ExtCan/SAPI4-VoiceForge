"""Tests for voiceforge.lh.transform: numerics offline, measured effects through the real voice DLLs.

Engine tests render edited DLLs with tools/vfharness and measure the change (F0 ratio, formant ratio,
level, spectral centroid, harmonicity).  They are skipped without the harness or with VOICEFORGE_FAST=1."""
import math
import os
import shutil
import tempfile
import unittest

import numpy as np

from voiceforge import paths
from voiceforge.errors import ValidationError
from voiceforge.lh import transform as T
from voiceforge.lh.synth import analyze, formant_ratio, render_segment
from voiceforge.lh.voicefont import VoiceFont

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
PHONES = ["#'mama 'wQz 'h{pI#", "#h@'loU 'wQ:ld#", "#D@ 'kwIk 'braUn 'fQks#", "#'a: 'i: 'u: 'e: 'o:#"]


def dll(name: str) -> str:
    for ent in paths.lh_voice_dlls().values():
        for g in ('male', 'female'):
            if g in ent and os.path.basename(ent[g]).lower() == name.lower() + '.dll':
                return ent[g]
    raise unittest.SkipTest('%s not found' % name)


class NumericsTests(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(7)
        self.k = rng.uniform(-0.95, 0.95, (200, 12))

    def test_reflection_lpc_roundtrip(self):
        a = T.refl_to_lpc(self.k)
        k2, ok = T.lpc_to_refl(a)
        self.assertTrue(ok.all())
        self.assertLess(np.abs(k2 - self.k).max(), 1e-9)
        self.assertEqual(T.refl_to_lpc(self.k[0]).shape, (13,))
        np.testing.assert_allclose(T.refl_to_lpc([0.5]), [1.0, 0.5])           # A(z) = 1 + k1 z^-1

    def test_lsf_roundtrip_and_interlacing(self):
        a = T.refl_to_lpc(self.k)
        p, q, ok = T.lpc_to_lsf(a)
        self.assertTrue(ok.all())
        both = np.sort(np.concatenate([p, q], 1), 1)
        self.assertTrue((np.diff(both, axis=1) > 0).all())
        np.testing.assert_allclose(T.lsf_to_lpc(p, q), a, atol=1e-8)

    def test_warps(self):
        p, q, _ = T.lpc_to_lsf(T.refl_to_lpc(self.k))
        lsf = np.sort(np.concatenate([p, q], 1), 1)
        np.testing.assert_allclose(T.warp_lsf(lsf, 1.0), lsf)
        for f in (0.7, 0.85, 1.2, 1.4):
            w = T.warp_lsf(lsf, f)
            self.assertTrue((np.diff(w, axis=1) > 0).all() and (w > 0).all() and (w < math.pi).all(), f)
            kw, ok = T.warp_reflection(np.round(self.k * 128), f)
            self.assertTrue(ok.all() and (np.abs(kw) < 1).all(), f)
            ks, gain = T.warp_spectral(np.round(self.k * 128), f)
            self.assertTrue((np.abs(ks) < 1).all() and (gain > 0).all(), f)
        # (identity of the spectral refit is checked on real frames: random k can put poles at |z| > 0.999,
        #  whose envelope a finite FFT grid cannot represent)
        # a pure low-frequency scaling: the lowest LSF of every frame moves by the factor
        np.testing.assert_allclose(T.warp_lsf(lsf, 0.8)[:, 0], 0.8 * lsf[:, 0])


class VoiceFontEditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.eng = VoiceFont.load(dll('Engvm160'))
        cls.ged = VoiceFont.load(dll('Gedvm160'))
        cls.ids = cls.eng.present_ids()[::40]

    def test_spectral_identity_on_real_frames(self):
        K = np.array([f.k for sid in self.eng.present_ids()[::25] for f in self.eng.get_segment(sid).frames if not f.sil])
        ks, gain = T.warp_spectral(K, 1.0)
        self.assertLess(np.abs(ks * 128 - K).max(), 0.5)           # below half a Q7 step: rounding restores K
        self.assertLess(np.abs(gain - 1).max(), 1e-2)

    def test_identity_shift_changes_nothing(self):
        for vf in (self.eng, self.ged):
            for method in ('lsf', 'spectral'):
                v = T.formant_shift(vf.copy(), 1.0, ids=vf.present_ids()[::40], method=method)
                self.assertFalse(any(v.is_modified(s) for s in vf.present_ids()[::40]), method)

    def test_shift_stays_codable(self):
        for f in (0.75, 1.3):
            v = T.formant_shift(self.ged.copy(), f, ids=self.ged.present_ids()[::30])
            self.assertEqual(v.validate(), [])
            for sid in self.ged.present_ids()[::30]:
                for fr in v.get_segment(sid).frames:
                    self.assertTrue(all(-127 <= x <= 127 for x in fr.k))

    def test_speaker_and_quality_validation(self):
        v = self.eng.copy()
        T.set_speaker(v, 1, rate=-2, pitch=-36)
        self.assertEqual(v.speakers[0], dict(rate=-2, pitch=-36))
        self.assertEqual(self.eng.speakers[0], dict(rate=0, pitch=-48))          # copy() is independent
        with self.assertRaises(ValidationError):
            T.set_speaker(v, 1, rate=4)
        with self.assertRaises(ValidationError):
            T.set_speaker(v, 10, pitch=0)
        T.set_voice_quality(v, 2, tilt=0.5, p4_scale=2.0)
        self.assertEqual((v.voice_quality[1]['tilt'], v.voice_quality[1]['p4_scale']), (0.5, 2.0))
        with self.assertRaises(ValidationError):
            T.set_voice_quality(v, 1, oq=0.5)
        with self.assertRaises(ValidationError):
            T.set_voice_quality(v, 1, tilt=1.5)
        with self.assertRaises(ValidationError):
            T.set_voice_quality(self.ged.copy(), 1, tilt=0.5)                   # opt build: no VQ table
        T.shift_pitch(v, 3)
        self.assertEqual(v.speakers[0]['pitch'], -36 + 12)

    def test_tables(self):
        v = T.scale_pitch_table(self.eng.copy(), 0.25)
        self.assertTrue(max(v.pitch_table[50:]) <= 400 and v.validate() == [])
        v = T.scale_pitch_table(self.eng.copy(), 2.0)
        self.assertEqual(v.pitch_table[60], round(self.eng.pitch_table[60] / 2))
        v = T.scale_volume_table(self.eng.copy(), 1.5)
        self.assertEqual(v.volume_table[8], 216)

    def test_breathiness_and_gain(self):
        sid = self.eng.segment_id('m-a')
        v = T.breathiness(self.eng.copy(), 1.0, ids=[sid])
        pmax = (1 << self.eng.codec_tables.fullbits[4]) - 1
        self.assertTrue(all(f.p4 == pmax for f in v.get_segment(sid).frames if f.voicing and not f.sil))
        with self.assertRaises(ValidationError):
            T.breathiness(self.eng.copy(), 1.5)
        v = T.gain(self.eng.copy(), 6.0, ids=[sid])
        d = [b.rms_idx - a.rms_idx for a, b in zip(self.eng.get_segment(sid).frames, v.get_segment(sid).frames)
             if not a.sil and self.eng.rms_value(a.rms_idx) > 0 and a.rms_idx < 240]
        self.assertTrue(d and 20 <= np.median(d) <= 26)                         # 6 dB / 0.26 dB per step

    def test_python_preview_follows_formant_shift(self):
        sid = self.eng.segment_id('a-m')
        v = T.formant_shift(self.eng.copy(), 1.25, ids=[sid])
        a, b = render_segment(self.eng, sid, f0=100.0), render_segment(v, sid, f0=100.0)
        r = formant_ratio(a, b, min_rms=200)
        self.assertIsNotNone(r)
        self.assertAlmostEqual(r, 1.25, delta=0.06)


class EngineEffectTests(unittest.TestCase):
    """Every edit produces a DLL that loads and renders in the real engine with the expected change."""

    @classmethod
    def setUpClass(cls):
        if FAST:
            raise unittest.SkipTest('VOICEFORGE_FAST=1')
        from voiceforge.engines import lhharness
        if not lhharness.available():
            raise unittest.SkipTest('vfharness.exe not available')
        cls.H = lhharness
        cls.tmp = tempfile.mkdtemp(prefix='vf_lht_')
        cls.results = {}
        voices = {'eng': VoiceFont.load(dll('Engvm160')), 'ged': VoiceFont.load(dll('Gedvm160'))}
        # segments the test phrases use (from the original DLL's instance dump) -> fast segment edits
        used = {}
        for key, vf in voices.items():
            res = cls.H.render_many([dict(dll=vf.path, phones=ph, dump=True) for ph in PHONES])
            used[key] = sorted({s['id'] for r in res for s in r.segments if s['id'] > 0})
        e, g = 'eng', 'ged'
        edits = {
            'orig_eng': (e, lambda v: v),
            'orig_ged': (g, lambda v: v),
            'formant_1.2': (e, lambda v: T.formant_shift(v, 1.2, ids=used[e])),
            'formant_0.85': (e, lambda v: T.formant_shift(v, 0.85, ids=used[e])),
            'formant_lsf_1.15': (e, lambda v: T.formant_shift(v, 1.15, ids=used[e], method='lsf')),
            'ged_formant_1.15': (g, lambda v: T.formant_shift(v, 1.15, ids=used[g])),
            'spk_pitch+12': (e, lambda v: T.set_speaker(v, 1, pitch=v.speakers[0]['pitch'] + 12)),
            'spk_rate-2': (e, lambda v: T.set_speaker(v, 1, rate=v.speakers[0]['rate'] - 2)),
            'ged_shift+3st': (g, lambda v: T.shift_pitch(v, 3)),
            'pitchtab_1.3': (e, lambda v: T.scale_pitch_table(v, 1.3)),
            'ged_pitchtab_0.8': (g, lambda v: T.scale_pitch_table(v, 0.8)),
            'vq_tilt_0.95': (e, lambda v: T.set_voice_quality(v, 1, tilt=0.95)),
            'vq_p4scale_3': (e, lambda v: T.set_voice_quality(v, 1, p4_scale=3.0)),
            'breath_0.6': (e, lambda v: T.breathiness(v, 0.6, ids=used[e])),
            'gain_-6': (e, lambda v: T.gain(v, -6.0, ids=used[e])),
        }
        jobs, order = [], []
        for name, (key, fn) in edits.items():
            vf = voices[key]
            path = vf.path if name.startswith('orig') else fn(vf.copy()).save(os.path.join(cls.tmp, name + '.dll'), verify=False)
            for ph in PHONES:
                jobs.append(dict(dll=path, phones=ph))
            order.append(name)
        res = cls.H.render_many(jobs)
        n = len(PHONES)
        for i, name in enumerate(order):
            cls.results[name] = res[i * n:(i + 1) * n]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def pcm(self, name):
        return np.concatenate([r.pcm for r in self.results[name]])

    def ratio(self, name, key, ref='orig_eng'):
        a, b = analyze(self.pcm(ref)), analyze(self.pcm(name))
        return b[key] / a[key]

    def test_formant_shift(self):
        for name, ref, f in (('formant_1.2', 'orig_eng', 1.2), ('formant_0.85', 'orig_eng', 0.85),
                             ('formant_lsf_1.15', 'orig_eng', 1.15), ('ged_formant_1.15', 'orig_ged', 1.15)):
            meas = [formant_ratio(a.pcm, b.pcm) for a, b in zip(self.results[ref], self.results[name])]
            with self.subTest(edit=name, measured=meas):
                self.assertAlmostEqual(float(np.median(meas)), f, delta=0.04)
                self.assertTrue(0.8 < self.ratio(name, 'rms', ref) < 1.25)            # level kept within 2 dB
                self.assertEqual(len(self.pcm(name)), len(self.pcm(ref)))          # timing untouched

    def test_speaker_pitch_and_rate(self):
        self.assertAlmostEqual(self.ratio('spk_pitch+12', 'f0_median'), 2 ** (12 / 48), delta=0.03)
        dur = lambda name: sum(sum(d for _, d in r.phones) for r in self.results[name])
        self.assertAlmostEqual(dur('spk_rate-2') / dur('orig_eng'), 10 / 8, delta=0.05)
        self.assertAlmostEqual(self.ratio('ged_shift+3st', 'f0_median', 'orig_ged'), 2 ** (12 / 48), delta=0.03)

    def test_pitch_table(self):
        self.assertAlmostEqual(self.ratio('pitchtab_1.3', 'f0_median'), 1.3, delta=0.03)
        self.assertAlmostEqual(self.ratio('ged_pitchtab_0.8', 'f0_median', 'orig_ged'), 0.8, delta=0.03)

    def test_voice_quality(self):
        self.assertGreater(self.ratio('vq_tilt_0.95', 'centroid'), 1.08)
        self.assertLess(self.ratio('vq_p4scale_3', 'harmonicity'), 0.95)
        self.assertGreater(self.ratio('vq_p4scale_3', 'highband'), 2.0)

    def test_breathiness_and_gain(self):
        self.assertLess(self.ratio('breath_0.6', 'harmonicity'), 0.95)
        self.assertGreater(self.ratio('breath_0.6', 'highband'), 2.0)
        self.assertAlmostEqual(self.ratio('gain_-6', 'rms'), 10 ** (-6 / 20), delta=0.06)


if __name__ == '__main__':
    unittest.main()
