"""Tests for voiceforge.ms.presets: every preset validates, applies, and renders in the real engine.

The engine class applies presets to the stock voice they were tuned on, renders the designed
voice (and the variant named by PRESET_INFO['mode']) with the original msttssyn.dll through
tools/sapi4render --voice-file (no registry writes) and checks the measured pitch, formant warp and
duration against the design. By default it runs 5 presets that cover every mechanism and base
voice (about 90 s); VOICEFORGE_FULL_PRESETS=1 runs all 13 (about 5 minutes); VOICEFORGE_FAST=1
skips the engine class."""
import os
import unittest

import numpy as np

from voiceforge.errors import ValidationError
from voiceforge.ms import analysis as A
from voiceforge.ms import presets as P
from voiceforge.ms import transform as T

SR = 22050
TEXT = "We were away a year ago. The quick brown fox jumps over the lazy dog, and my mother is really nice."


class TestPresetTable(unittest.TestCase):
    def test_at_least_the_required_presets(self):
        need = {'child', 'giant', 'elder', 'robot', 'whisper', 'telephone', 'radio', 'chipmunk', 'deep-narrator',
                'alien', 'ghost'}
        self.assertTrue(need <= set(P.names()))
        self.assertGreaterEqual(len(P.PRESETS), 10)
        self.assertEqual(set(P.PRESETS), set(P.PRESET_INFO))

    def test_all_validate(self):
        for name in P.names():
            d = P.get(name)
            self.assertEqual([m for m in T.validate_design(d) if m.startswith('error')], [], name)
            info = P.describe(name)
            self.assertTrue(info['description'])
            self.assertIn(info['base'], ('sam', 'mary', 'mike'))
            self.assertEqual(T.design_from_dict(info['design']), d)
            if info['mode'] != 'voice':
                self.assertIn(info['mode'], [v['name'] for v in d.variants])

    def test_get(self):
        d = P.get('Deep Narrator', name='Bob')
        self.assertEqual(d.name, 'Bob')
        self.assertIsNone(P.PRESETS['deep-narrator'].name)             # presets are copied
        with self.assertRaises(ValidationError):
            P.get('nope')
        with self.assertRaises(ValidationError):
            P.get('child', colour='red')


def _engine():
    if os.environ.get('VOICEFORGE_FAST'):
        raise unittest.SkipTest('VOICEFORGE_FAST=1: engine tests skipped')
    from voiceforge.engines import sapi4
    if not sapi4.available():
        raise unittest.SkipTest('sapi4render / msttssyn.dll not available')
    return sapi4


class TestPresetsInEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sapi4 = _engine()
        from voiceforge.ms import MSVoice
        cls.voices, cls.base = {}, {}
        for b in ('sam', 'mary', 'mike'):
            try:
                cls.voices[b] = MSVoice.stock(b)
            except Exception as ex:
                raise unittest.SkipTest('stock voice %s unavailable: %s' % (b, ex))
            cls.base[b] = cls.sapi4.render_voice_file(cls.voices[b].clone(name='VF Base'), TEXT).pcm.astype(np.float64)

    def test_presets_render(self):
        full = bool(os.environ.get('VOICEFORGE_FULL_PRESETS'))
        for name in (P.names() if full else ['robot', 'telephone', 'chipmunk', 'giant', 'whisper']):
            with self.subTest(preset=name):
                info = P.PRESET_INFO[name]
                d = P.get(name, name='VF %s' % name.title())
                v = T.apply_design(self.voices[info['base']], d)
                self.assertEqual([m for m in v.validate() if m.startswith('error')], [])
                x = self.sapi4.render_voice_file(v, TEXT).pcm.astype(np.float64)
                x0 = self.base[info['base']]
                self.assertGreater(A.active_duration(x, SR), 2.0)
                f0r = A.f0_stats(x, SR, fmin=35)['median'] / A.f0_stats(x0, SR, fmin=35)['median']
                if not d.breathiness:
                    self.assertAlmostEqual(f0r, d.pitch_scale, delta=0.06 * d.pitch_scale)
                if d.formant_shift != 1.0:
                    al = A.envelope_warp_factor(x0, x, SR)
                    self.assertAlmostEqual(al, d.formant_shift, delta=0.05 * d.formant_shift + 0.01)
                dr = A.active_duration(x, SR) / A.active_duration(x0, SR)
                self.assertAlmostEqual(dr, d.speed_scale, delta=0.08 * d.speed_scale)
                if info['mode'] != 'voice':
                    vn = info['mode'].replace('{name}', v.name)
                    y = self.sapi4.render_voice_file(v, TEXT, variant=vn).pcm.astype(np.float64)
                    self.assertGreater(A.active_duration(y, SR), 2.0)
                    self.assertGreater(A.active_level_db(y, SR), A.active_level_db(x0, SR) - 8.0)


if __name__ == '__main__':
    unittest.main()
