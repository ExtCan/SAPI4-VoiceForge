"""Tests for voiceforge.lh.design (LHDesign / apply_design), voiceforge.lh.presets and the table-only fast save.

DesignTests need only the extracted pack.  RenderTests build preset voices and render them with the original
engine (tools/lhtext, Windows); skipped when unavailable or VOICEFORGE_FAST=1.  All presets of all 9 languages
were verified once with research/build_scripts/lh_character/verify_presets.py (72 of 72 build and render, Decompiled/demo/L1)."""
import os
import shutil
import tempfile
import unittest

import numpy as np

from voiceforge.engines import lhharness as H
from voiceforge.errors import EngineError, ValidationError
from voiceforge.lh import design as D
from voiceforge.lh import presets as P
from voiceforge.lh import runtime as R
from voiceforge.lh.voicefont import SPEAKER_PITCH_RANGE, VoiceFont

FAST = os.environ.get('VOICEFORGE_FAST') == '1'


def stock(code='eng', gender='male') -> VoiceFont:
    try:
        return VoiceFont.load(R.LanguageRuntime.find(code).files[gender])
    except EngineError as e:
        raise unittest.SkipTest(str(e))


class DesignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.vf = stock()

    def test_validation(self):
        for bad in ({'speed': 3.0}, {'speaker': 10}, {'voice_quality': {'tilt': 2.0}}, {'nope': 1},
                    {'voice_quality': {'colour': 0.5}}, {'pitch_semitones': 'high'}):
            with self.assertRaises(ValidationError, msg=bad):
                D.design_from_dict(bad)
        self.assertTrue(D.LHDesign().is_neutral())
        self.assertEqual(D.design_to_dict(D.LHDesign(speed=1.2)), {'speed': 1.2})
        self.assertEqual(D.design_from_dict({'speaker': 3.0}).speaker, 3)

    def test_neutral_design_changes_nothing(self):
        out, rep = D.apply_design(self.vf, D.LHDesign())
        self.assertEqual(out.speakers, self.vf.speakers)
        self.assertEqual(out.pitch_table, self.vf.pitch_table)
        self.assertEqual((rep['pitch_semitones'], rep['speed']), (0.0, 1.0))

    def test_pitch_speed_speaker(self):
        out, rep = D.apply_design(self.vf, {'speaker': 3, 'pitch_semitones': 2.5, 'speed': 1.2})
        base = self.vf.speakers[2]
        self.assertEqual(out.speakers[0]['pitch'], base['pitch'] + 10)
        self.assertEqual(rep['pitch_semitones'], 2.5)
        self.assertEqual(out.speakers[0]['rate'], D.rate_for_speed(base['rate'], 1.2))
        self.assertAlmostEqual(rep['speed'], D.speed_of_rate(base['rate'], out.speakers[0]['rate']), places=3)
        self.assertEqual(out.voice_quality[0], self.vf.voice_quality[2])
        self.assertEqual(out.speakers[1:], self.vf.speakers[1:])          # the other presets are untouched
        self.assertEqual(self.vf.speakers[0], VoiceFont.load(self.vf.path).speakers[0])   # input not modified

    def test_pitch_beyond_preset_range_uses_pitch_table(self):
        fem = stock('eng', 'female')                                     # preset 1 at 0: +24 st = +96 > 64
        out, rep = D.apply_design(fem, {'pitch_semitones': 24.0})
        self.assertEqual(out.speakers[0]['pitch'], SPEAKER_PITCH_RANGE[1])
        self.assertTrue(rep['warnings'])
        self.assertAlmostEqual(rep['pitch_semitones'], 24.0, places=3)
        self.assertLess(out.pitch_table[100], fem.pitch_table[100])       # shorter periods = higher F0

    def test_intonation_zero_is_monotone(self):
        out, _ = D.apply_design(self.vf, {'intonation': 0.0})
        used = out.pitch_table[50:]
        self.assertEqual(len(set(used)), 1)
        wide, _ = D.apply_design(self.vf, {'intonation': 2.0})
        c = D._MID_INDEX + self.vf.speakers[0]['pitch']
        self.assertLess(wide.pitch_table[c + 10], self.vf.pitch_table[c + 10])
        self.assertGreater(wide.pitch_table[c - 10], self.vf.pitch_table[c - 10])

    def test_voice_quality_only_english(self):
        ged = stock('ged', 'male')
        with self.assertRaises(ValidationError):
            D.apply_design(ged, {'voice_quality': {'tilt': 0.5}})
        out, _ = D.apply_design(self.vf, {'voice_quality': {'tilt': 0.5}})
        self.assertAlmostEqual(out.voice_quality[0]['tilt'], 0.5)

    def test_fast_table_save(self):
        out, _ = D.apply_design(self.vf, {'pitch_semitones': -2, 'intonation': 0.5})
        self.assertFalse(out.segments_modified())
        tmp = tempfile.mkdtemp(prefix='vf_lhd_')
        try:
            p = out.save(os.path.join(tmp, 'a.dll'), repack='auto')
            self.assertEqual(os.path.getsize(p), os.path.getsize(self.vf.path))     # same layout, tables patched
            back = VoiceFont.load(p)
            self.assertEqual((back.speakers, back.pitch_table), (out.speakers, out.pitch_table))
            self.assertEqual(back.code_info, self.vf.code_info)
            seg, _ = D.apply_design(self.vf, {'breathiness': 0.2})
            self.assertTrue(seg.segments_modified())
            with self.assertRaises(ValidationError):
                seg.build_image(repack=False)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class PresetTests(unittest.TestCase):
    def test_every_preset_resolves_in_every_language(self):
        self.assertTrue({'robot', 'wizard', 'kid', 'parrot', 'giant', 'old_sage', 'alien'} <= set(P.names()))
        for code in R.LANGUAGES:
            rows = P.for_language(code)
            self.assertEqual(len(rows), len(P.names()))
            for r in rows:
                des = D.design_from_dict(r['design'])
                self.assertEqual(des.problems(), [])
                self.assertEqual(bool(des.voice_quality), code == 'eng' and bool(P.get(r['name']).get('voice_quality')))
                self.assertTrue(r['description'])
                self.assertIn(r['gender'], ('male', 'female'))

    def test_speeds_are_exact_rate_steps(self):
        for name in P.names():
            sp = P.design_for(name).speed
            r = D.rate_for_speed(0, sp)
            self.assertLess(abs(D.speed_of_rate(0, r) - sp), 0.03, name)

    def test_unknown(self):
        with self.assertRaises(ValidationError):
            P.get('dragon')
        self.assertEqual(P.get('Old Sage')['label'], 'Old sage')


class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if FAST:
            raise unittest.SkipTest('VOICEFORGE_FAST=1')
        if not H.direct_available(language='eng'):
            raise unittest.SkipTest('tools/lhtext or the extracted L&H runtime is not available')
        cls.tmp = tempfile.mkdtemp(prefix='vf_lhp_')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def build(self, code, name):
        p = P.get(name)
        vf = stock(code, p['gender'] or 'male')
        out, rep = D.apply_design(vf, P.design_for(name, code))
        path = out.save(os.path.join(self.tmp, '%s_%s.dll' % (code, name)), repack='auto', verify=False)
        return path, rep

    @staticmethod
    def f0(pcm):
        x = pcm.astype(float)
        n, hop, sr = 441, 110, 11025
        out = []
        for s in range(0, len(x) - n, hop):
            fr = x[s:s + n] - x[s:s + n].mean()
            if (fr ** 2).mean() < 1e5:
                continue
            ac = np.correlate(fr, fr, 'full')[n - 1:]
            k = 22 + int(np.argmax(ac[22:220]))
            if ac[k] > 0.4 * ac[0]:
                out.append(sr / k)
        return np.array(out)

    def test_robot_is_monotone_and_kid_is_higher(self):
        text = 'Hello, this is a test of the character voice.'
        robot, _ = self.build('eng', 'robot')
        kid, _ = self.build('eng', 'kid')
        r = H.render_text_direct(text, dll=robot)
        s = H.render_text_direct(text, 'eng', 'male')
        k = H.render_text_direct(text, dll=kid)
        sf = H.render_text_direct(text, 'eng', 'female')
        fr, fs = self.f0(r.pcm), self.f0(s.pcm)
        iqr = lambda f: float(np.subtract(*np.percentile(12 * np.log2(f / np.median(f)), [75, 25])))
        self.assertLess(iqr(fr), 0.6)
        self.assertGreater(iqr(fs), 2.0)
        self.assertGreater(np.median(self.f0(k.pcm)), np.median(self.f0(sf.pcm)) * 2 ** (4 / 12.0))
        self.assertLess(len(k.pcm), len(sf.pcm))                            # faster

    def test_presets_in_other_languages_render(self):
        for code, name in (('ged', 'wizard'), ('frf', 'giant'), ('spe', 'parrot')):
            try:
                R.LanguageRuntime.find(code)
            except EngineError:
                continue
            with self.subTest(lang=code, preset=name):
                path, rep = self.build(code, name)
                r = H.render_text_direct('Hallo Bonjour Hola.', dll=path)
                self.assertGreater(len(r.pcm), 5000)
                self.assertLess(float((np.abs(r.pcm) >= 32000).mean()), 0.02)


if __name__ == '__main__':
    unittest.main()
