"""Tests for voiceforge.perform.transfer (prosody transfer, ARCHITECTURE.md section 14).

* fast (numpy, stock voices, python front end): features, the phone-constrained aligner on
  synthetic data, the pitch tracker wrapper, a self-transfer (a voice's own edited render as the
  "speaker") that recovers the edited timing and the raised word, errors (the self-transfer
  skips until ``py -m voiceforge setup`` has built the front end's data);
* engine (Windows + sapi4render; VOICEFORGE_FAST=1 skips): Mary renders with other timing and
  intonation (tags) drive Sam; phone boundaries and F0 contour follow Mary (measured against her
  segment dump), also from a 16 kHz noisy copy.

Run: ``py -X utf8 -m unittest tests.test_perform_transfer -v``
"""
import math
import os
import sys
import unittest

import numpy as np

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


class TestPieces(unittest.TestCase):
    def test_features(self):
        from voiceforge.perform.transfer import features
        rng = np.random.default_rng(1)
        x = rng.standard_normal(22050) * 1000
        F = features(x, 22050)
        self.assertEqual(F.shape[1], 26)
        self.assertAlmostEqual(len(F), 1 + (22050 - 551) // 110, delta=1)
        self.assertTrue(np.allclose(F[:, :13].mean(0), 0, atol=1e-6))
        self.assertTrue(np.allclose(F[:, :13].std(0), 1, atol=1e-3))
        self.assertEqual(features(x[:8000], 16000).shape[1], 26)         # any sample rate

    def test_align_synthetic(self):
        """Blocks of distinct feature vectors, re-timed: every block's span is recovered."""
        from voiceforge.perform.transfer import align_phones
        rng = np.random.default_rng(7)
        protos = rng.standard_normal((8, 6)) * 3
        n_ref = [5, 12, 8, 20, 6, 15, 9, 11]
        n_usr = [9, 7, 16, 25, 3, 30, 9, 6]
        R = np.concatenate([np.repeat(protos[k][None], n, 0) for k, n in enumerate(n_ref)])
        U = np.concatenate([np.repeat(protos[k][None], n, 0) for k, n in enumerate(n_usr)])
        U = U + 0.1 * rng.standard_normal(U.shape)
        spans, pos = [], 0
        for n in n_ref:
            spans.append((pos, pos + n))
            pos += n
        path, cost = align_phones(R, spans, [False] * 8, U)
        got = [b - a for a, b in path]
        self.assertEqual(got, n_usr)
        self.assertLess(cost, 1.0)

    def test_optional_pause_takes_silence(self):
        """An optional pause (span = template row) absorbs silence inserted in the user signal."""
        from voiceforge.perform.transfer import align_phones
        rng = np.random.default_rng(2)
        a, b, sil = rng.standard_normal((3, 4)) * 3
        R = np.concatenate([np.repeat(a[None], 10, 0), np.repeat(b[None], 10, 0), sil[None]])
        U = np.concatenate([np.repeat(a[None], 12, 0), np.repeat(sil[None], 20, 0), np.repeat(b[None], 9, 0)])
        path, _ = align_phones(R, [(0, 10), (20, 21), (10, 20)], [False, True, False], U, insert_cost=[0, 2.0, 0])
        self.assertEqual([y - x for x, y in path], [12, 20, 9])

    def test_f0_contour(self):
        from voiceforge.perform.transfer import _f0_contour
        sr = 16000
        t = np.arange(int(1.2 * sr)) / sr
        f = 120 * 2 ** (t / 1.2)                                       # one octave up in 1.2 s
        x = 8000 * np.sin(2 * np.pi * np.cumsum(f) / sr)
        x[int(0.5 * sr):int(0.6 * sr)] = 0                              # a gap: bridged
        tt, ff, voiced = _f0_contour(x, sr, 25.0)
        m = (tt > 0.1) & (tt < 1.1)
        want = 120 * 2 ** (tt[m] / 1.2)
        self.assertLess(np.median(np.abs(12 * np.log2(ff[m] / want))), 0.3)
        self.assertTrue(np.all(ff[m] > 0))

    def test_param_help(self):
        from voiceforge.perform.transfer import PARAMS
        for k, spec in PARAMS.items():
            self.assertTrue(spec.get('help'), k)


def need_frontend():
    """Skip unless the offline front end's data is there. It is built on first run from the user's
    own engine (``py -m voiceforge setup``) and never distributed, so a clean clone has none."""
    from voiceforge import firstrun
    if firstrun.needed():
        raise unittest.SkipTest('offline front-end data not built yet (py -m voiceforge setup)')


class TestSelfTransfer(unittest.TestCase):
    """The voice's own edited render plays the speaker (python front end, no engine needed)."""

    @classmethod
    def setUpClass(cls):
        from voiceforge.perform.timeline import Timeline
        need_frontend()
        cls.base = Timeline.from_text(stock('mary'), TEXT, engine='python')
        u = cls.base.copy()
        u.stretch(1.6, word=1)
        u.stretch(0.8, word=9)
        u.set_word_pitch(4, 1.3)
        cls.user = u
        cls.pcm, cls.sr = u.render()

    def test_recovers_timing_and_pitch(self):
        from voiceforge.perform.transfer import from_recording
        out = from_recording(stock('mary'), self.pcm, self.sr, TEXT, base=self.base)
        rep = out.meta['transfer']
        self.assertGreater(rep['voiced_frames'], 100)
        sa, sb = out.phone_spans(), self.user.phone_spans()
        pa = [(s, e) for (s, e), p in zip(sa, out.phones) if p.unit]
        pb = [(s, e) for (s, e), p in zip(sb, self.user.phones) if p.unit]
        self.assertEqual(len(pa), len(pb))
        err = [abs(x[0] - y[0]) / self.sr * 1000 for x, y in zip(pa, pb)]
        self.assertLess(np.median(err), 25.0)
        w = out.word_spans()
        ratio = w[4]['f0_mean'] / math.sqrt(w[3]['f0_mean'] * w[5]['f0_mean'])
        r0 = self.base.word_spans()
        ratio0 = r0[4]['f0_mean'] / math.sqrt(r0[3]['f0_mean'] * r0[5]['f0_mean'])
        self.assertGreater(ratio / ratio0, 1.15)                         # the raised word stays raised
        self.assertEqual(out.history[-1]['op'], 'from_recording')

    def test_options_and_errors(self):
        from voiceforge.perform.transfer import from_recording
        flat = from_recording(stock('mary'), self.pcm, self.sr, TEXT, base=self.base, pitch='none', timing=False)
        self.assertEqual([p.f0 for p in flat.phones], [p.f0 for p in self.base.phones])
        self.assertEqual([p.dur for p in flat.phones], [p.dur for p in self.base.phones])
        floaty = from_recording(stock('mary'), self.pcm.astype(np.float32) / 32768.0, self.sr, TEXT,
                                base=self.base, pitch_range=0.0)
        hz = [f for p in floaty.phones if p.unit for f in p.f0]
        self.assertLess(np.std(np.log(hz)), 0.02)                        # range 0 = monotone
        with self.assertRaises(ValidationError):
            from_recording(stock('mary'), np.zeros(1000, np.int16), 22050, TEXT, base=self.base)
        with self.assertRaises(ValidationError):
            from_recording(stock('mary'), np.zeros(22050, np.int16), 22050, TEXT, base=self.base)
        with self.assertRaises(ValidationError):
            from_recording(stock('mary'), self.pcm, self.sr, TEXT, base=self.base, pitch='loud')
        # checker findings: sr=0 and NaN samples gave raw / misleading errors
        for bad_sr in (0, -22050, float('nan'), 'x'):
            with self.assertRaises(ValidationError, msg=bad_sr):
                from_recording(stock('mary'), self.pcm, bad_sr, TEXT, base=self.base)
        x = self.pcm.astype(np.float32) / 32768.0
        x[1000] = np.nan
        with self.assertRaisesRegex(ValidationError, 'NaN'):
            from_recording(stock('mary'), x, self.sr, TEXT, base=self.base)


@unittest.skipUnless(engine_available(), 'needs Windows + sapi4render + msttssyn.dll (and not VOICEFORGE_FAST)')
class TestMaryDrivesSam(unittest.TestCase):
    TAGGED = ('\\Spd=120\\ Hello there, \\Pau=250\\ how are \\Emp\\ you today? I am \\Emp\\ fine, '
              'thank you very much.')

    @classmethod
    def setUpClass(cls):
        from voiceforge import paths
        from voiceforge.engines import sapi4
        r = sapi4.render(cls.TAGGED, voice_file=paths.stock_ms_voice('mary'), dump_segments=True)
        cls.pcm, cls.sr = r.pcm, r.rate
        cls.ref = [(s.name, s.offset, s.end) for s in r.segments.segments]

    def test_transfer(self):
        from voiceforge.perform.transfer import evaluate, from_recording
        tl = from_recording('sam', self.pcm, self.sr, TEXT)
        ev = evaluate(tl, self.pcm, self.sr, self.ref)
        tr, bl = ev['transfer'], ev['baseline']
        self.assertEqual(tr['phones'], 36)
        self.assertLess(tr['boundary_mae_ms'], 60)                       # measured 34 ms
        self.assertLess(tr['boundary_mae_ms'], 0.25 * bl['boundary_mae_ms'])
        self.assertGreater(tr['f0_corr'], 0.85)                          # measured 0.95
        self.assertGreater(tr['f0_corr'], bl['f0_corr'] + 0.3)
        self.assertAlmostEqual(tr['duration_s'], ev['reference_s'], delta=0.5)

    def test_resampled_noisy(self):
        """The same 'speaker' at 16 kHz with background noise (about 35 dB below the speech)."""
        from voiceforge.perform.transfer import evaluate, from_recording
        from voiceforge.wavio import resample
        x = resample(self.pcm.astype(np.float64), self.sr, 16000)
        rng = np.random.default_rng(5)
        x = x + rng.standard_normal(len(x)) * 0.018 * np.sqrt(np.mean(x ** 2))
        tl = from_recording('sam', x.astype(np.float32) / 32768.0, 16000, TEXT)
        scale = 16000 / self.sr
        ref = [(n, int(a * scale), int(b * scale)) for n, a, b in self.ref]
        ev = evaluate(tl, x, 16000, ref)
        self.assertLess(ev['transfer']['boundary_mae_ms'], 70)
        self.assertGreater(ev['transfer']['f0_corr'], 0.8)


if __name__ == '__main__':
    unittest.main()
