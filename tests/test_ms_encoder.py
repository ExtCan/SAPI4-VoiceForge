"""Tests for voiceforge.ms.encoder (waveform -> units, unit replacement, codebooks, adaptation).

* fast: signal preparation, pitch-synchronous analysis of a synthetic pulse train, unit encoding
  with the engine's set-A/B rule, replace_units / retrain_codebooks bookkeeping;
* resynthesis quality (decode stock unit -> encode -> decode) on random units of each voice; the
  200-unit distribution is in docs/VOICE_DESIGN.md (VOICEFORGE_FULL_BENCH=1 runs it here);
* adapt_voice input checks (silent / noise-only / too short recordings refused), band matching of
  band-limited recordings and the noise-robust speaking-rate measure (python synth, no engine);
* the vectorised paths (decoder, excitation, LPC rows, residual envelope) against the reference
  code, zero-frequency-filter marks, parallel encoding (identical to serial), progress / cancel,
  the unit cache, blend and edge smoothing, the adapt parameter table;
* engine (VOICEFORGE_FAST=1 skips): a unit replaced by Mary's audio is heard in Sam's engine
  render, adapt_voice moves Sam toward Mary's reference render, recorded units get quality
  scores with fallback (a take with a noisy middle), and a noisy 11025 Hz recording of Mary
  adapts Mary to herself.
"""
import json
import os
import unittest
import unittest.mock

import numpy as np

from voiceforge import wavio
from voiceforge.errors import ValidationError
from voiceforge.ms import analysis as A
from voiceforge.ms import encoder as E
from voiceforge.ms.inventory import Inventory, serialize_unit, validate
from tests import needs_frontend_data

SR = 22050
_CACHE = {}


def stock(name):
    if name not in _CACHE:
        from voiceforge.ms import MSVoice
        try:
            _CACHE[name] = MSVoice.stock(name)
        except Exception as ex:
            raise unittest.SkipTest('stock voice %s unavailable: %s' % (name, ex))
    return _CACHE[name]


def errors(msgs):
    return [m for m in msgs if m.startswith('error')]


class TestSignal(unittest.TestCase):
    def test_prepare(self):
        x = (np.sin(np.arange(2205) * 0.1) * 0.5).astype(np.float32)
        y = E.prepare_signal(x, SR)
        self.assertAlmostEqual(np.abs(y).max(), 0.5 * 32768, delta=20)
        self.assertEqual(len(E.prepare_signal(x, 11025)), 4410)
        st = np.stack([x, x], axis=1)
        np.testing.assert_allclose(E.prepare_signal(st, SR), y)
        i16 = (x * 30000).astype(np.int16)
        np.testing.assert_allclose(E.prepare_signal(i16, SR), i16.astype(np.float64))

    def test_analysis_of_a_pulse_train(self):
        # 200-sample pulse train through a 2-pole resonance, preceded by noise
        rng = np.random.default_rng(0)
        e = np.zeros(6000)
        e[2000::200] = 3000.0
        e[:1800] = rng.standard_normal(1800) * 300
        y = np.zeros_like(e)
        for n in range(len(e)):
            y[n] = e[n] + 1.6 * y[n - 1] - 0.8 * y[n - 2] if n >= 2 else e[n]
        an = E.analyze(y, SR, period_range=(100, 400))
        self.assertEqual(int(np.abs(an.period).sum()), len(y))
        voiced = an.period[an.prior == 1]                  # 2 = undecided, settled by the encoder
        self.assertGreater(len(voiced), 15)
        self.assertLess(np.max(np.abs(voiced - 200)), 3)
        starts = an.starts[:-1][an.prior == 1]
        self.assertTrue(np.all(starts >= 1700))
        self.assertTrue(np.all(((starts + E.PULSE_OFFSET - 2000) % 200 <= 2) | ((starts + E.PULSE_OFFSET - 2000) % 200 >= 198)))

    def test_empty(self):
        with self.assertRaises(ValidationError):
            E.analyze(np.zeros(0), SR)

    def test_float_scale_follows_dtype(self):
        """Float audio is full-scale 1.0 even when it peaks above 1.0 (it used to be read as int16
        scale and encoded as near-silence); int16-scale floats (decoder output) stay as they are."""
        x = np.sin(np.arange(2205) * 0.1)
        with self.assertLogs('voiceforge.ms.encoder', 'WARNING') as cm:
            y = E.prepare_signal(x * 1.2, SR)
            self.assertAlmostEqual(np.abs(y).max(), 1.2 * 32768, delta=30)
            y = E.prepare_signal((x * 1.2).astype(np.float32), SR)
            self.assertAlmostEqual(np.abs(y).max(), 1.2 * 32768, delta=30)
        self.assertIn('over full scale', cm.output[0])
        np.testing.assert_allclose(E.prepare_signal(x * 5000.0, SR), x * 5000.0)       # int16-scale float64
        np.testing.assert_allclose(E.prepare_signal(x * 0.5, SR, full_scale=32768.0), x * 0.5)
        np.testing.assert_allclose(E.prepare_signal(x * 3.0, SR, full_scale=4.0), x * 3.0 * 8192.0)
        for bad in (np.array([0.1, np.nan, 0.2]), np.array([1.0, np.inf])):
            with self.assertRaises(ValidationError):
                E.prepare_signal(bad, SR)
        with self.assertRaises(ValidationError):
            E.prepare_signal(x, SR, full_scale=0)


class TestEncodeUnit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sam = stock('sam')

    def check_unit(self, inv, u):
        inv2 = Inventory(inv.sample_rate, inv.lpc_order, inv.fft_size, inv.fft_log2, inv.lsf_cb, inv.exc_cb_a,
                         inv.exc_cb_b, [None, u])
        self.assertEqual(errors(validate(inv2)), [])
        serialize_unit(u, len(inv.exc_cb_b))

    def test_oracle_periods_resynthesis(self):
        inv = self.sam.inventory
        snrs = []
        for ui in (600, 1600, 2422, 521):
            u = inv.units[ui]
            x = E.decode_unit(inv, u)
            nu = E.encode_unit(inv, x, SR, index=ui, period=u.period)
            self.check_unit(inv, nu)
            np.testing.assert_array_equal(nu.period, u.period)
            snrs.append(A.snr_db(x, E.decode_unit(inv, nu)))
        self.assertGreater(np.median(snrs), 14.0, snrs)

    def test_set_rule_and_cross_voice(self):
        mary = stock('mary')
        u_m = mary.inventory.units[mary.unit_for('AA1', 'K', 'T')]
        x = E.decode_unit(mary, u_m)
        nu = E.encode_unit(self.sam, x.astype(np.int16), SR)          # Mary's audio, Sam's codebooks
        self.check_unit(self.sam.inventory, nu)
        for f in range(nu.n_frames):
            if nu.period[f] > 0:
                k = 11 if (f == 0 or nu.period[f - 1] < 0) else 13
                self.assertEqual(len(nu.exc[f]), k)
        self.assertGreater(A.snr_db(x, E.decode_unit(self.sam, nu)), 10.0)

    def test_benchmark_sample(self):
        """Resynthesis of random stock units; the estimated-mark numbers are the encoder proper."""
        n = 210 if os.environ.get('VOICEFORGE_FULL_BENCH') else 12
        for name in ('sam', 'mary', 'mike'):
            r = E.benchmark(stock(name), n_units=n, seed=7)
            sv = r['segsnr_voiced_db']
            self.assertGreater(sv['median'], 12.0, (name, sv))
            if n >= 200:
                self.assertGreater(sv['median'], 14.0, (name, sv))
            o = E.benchmark(stock(name), n_units=min(n, 12), seed=7, use_periods=True)['segsnr_voiced_db']
            self.assertGreater(o['median'], 15.0, (name, o))


class TestReplaceAndRetrain(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sam = stock('sam')
        cls.mary = stock('mary')

    def test_replace_units(self):
        uid = self.sam.unit_for('IY1', 'S', 'T')
        x = E.decode_unit(self.mary, self.mary.inventory.units[self.mary.unit_for('IY1', 'S', 'T')])
        v, rep = E.replace_units(self.sam, {uid: (x, SR)})
        self.assertNotEqual(v.guid, self.sam.guid)                       # stock GUID replaced
        self.assertEqual(v.name, 'Sam Custom')
        self.assertEqual(errors(v.validate()), [])
        for i in (1, uid - 1, uid + 1, 3000):
            self.assertEqual(serialize_unit(v.inventory.units[i], 13), serialize_unit(self.sam.inventory.units[i], 13))
        self.assertNotEqual(serialize_unit(v.inventory.units[uid], 13), serialize_unit(self.sam.inventory.units[uid], 13))
        r = rep[uid]
        self.assertGreater(r['snr_db'], 8.0)
        rec = v.senone_of(uid)
        y = E.decode_unit(v, v.inventory.units[uid])
        self.assertAlmostEqual(rec.e2, np.log(np.mean(y * y)) + E.e2_offset(self.sam), delta=0.05)
        with self.assertRaises(ValidationError):
            E.replace_unit(self.sam, 99999, x, SR)

    def test_e2_offset(self):
        self.assertAlmostEqual(E.e2_offset(self.sam), 0.26, delta=0.15)
        b = self.sam.clone(name='VF sorted', new_guid=False)
        b.senones.records.sort(key=lambda r: (r.phone, r.index))         # any order is valid for the engine
        self.assertAlmostEqual(E.e2_offset(b), E.e2_offset(self.sam), places=6)

    def test_replace_refuses_silence(self):
        """A muted microphone (zeros, or +-3 LSB hiss) is refused, not normalised into a loud burst."""
        uid = self.sam.unit_for('AA1', 'HH', 'T')
        for pcm in (np.zeros(3000, np.int16), np.random.default_rng(1).integers(-3, 4, 3000).astype(np.int16),
                    np.zeros(3000)):
            with self.assertRaises(ValidationError) as cm:
                E.replace_units(self.sam, {uid: (pcm, SR)})
            self.assertIn('unit %d' % uid, str(cm.exception))
            self.assertIn('silent', str(cm.exception))

    def test_replace_quiet_recording_keeps_amplitude(self):
        """The default amplitude stays in the voice's range whatever the recording level, and the
        played level (amplitude x decoded unit) does not depend on it."""
        uid = self.sam.unit_for('AA1', 'HH', 'T')
        x = E.decode_unit(self.mary, self.mary.inventory.units[self.mary.unit_for('AA1', 'HH', 'T')])
        old_amp = self.sam.senone_of(uid).gain
        played = []
        for att_db in (0.0, -30.0):
            v, rep = E.replace_units(self.sam, {uid: (x * 10 ** (att_db / 20), SR)})
            rec = v.senone_of(uid)
            self.assertAlmostEqual(rec.gain, old_amp, delta=0.01 * old_amp)
            self.assertFalse(rep[uid]['amp_limited'])
            y = E.decode_unit(v, v.inventory.units[uid])
            played.append(rec.gain * np.sqrt(np.mean(y * y)))
            self.assertAlmostEqual(rec.e2, np.log(np.mean(y * y)) + E.e2_offset(self.sam), delta=0.05)
        self.assertAlmostEqual(played[1] / played[0], 1.0, delta=0.01)

    def test_retrain_extend_keeps_other_units(self):
        uid = self.sam.unit_for('AA1', 'K', 'T')
        x = E.decode_unit(self.mary, self.mary.inventory.units[self.mary.unit_for('AA1', 'K', 'T')])
        rec = {uid: (x, SR)}
        v, rep = E.retrain_codebooks(self.sam, rec, mode='extend')
        self.assertEqual(rep['units'], 1)
        self.assertTrue(all(cb.n <= 255 for cb in v.inventory.exc_cb_a + v.inventory.exc_cb_b))
        self.assertTrue(any(cb.n > 128 for cb in v.inventory.exc_cb_b))
        for cb0, cb1 in zip(self.sam.inventory.exc_cb_b, v.inventory.exc_cb_b):
            np.testing.assert_array_equal(cb1.data[:cb0.n], cb0.data)
        for i in (5, 600, 2000):
            self.assertEqual(serialize_unit(v.inventory.units[i], 13), serialize_unit(self.sam.inventory.units[i], 13))
        self.assertEqual(errors(v.validate()), [])
        self.assertGreaterEqual(rep['snr_db_median_after'], rep['snr_db_median_before'] - 0.5)

    def test_retrain_full_small_inventory(self):
        inv0 = self.sam.inventory
        import copy
        units = [None] + [copy.deepcopy(inv0.units[i]) for i in range(100, 3300, 300)]
        inv = Inventory(inv0.sample_rate, inv0.lpc_order, inv0.fft_size, inv0.fft_log2,
                        copy.deepcopy(inv0.lsf_cb), copy.deepcopy(inv0.exc_cb_a), copy.deepcopy(inv0.exc_cb_b), units)
        _, rep = E.retrain_codebooks(inv, mode='full', inplace=True, iters=3, refine_lsf=False)
        self.assertEqual(rep['units'], len(units) - 1)
        self.assertEqual([cb.data.shape for cb in inv.lsf_cb], [cb.data.shape for cb in inv0.lsf_cb])
        self.assertEqual(errors(validate(inv)), [])
        with self.assertRaises(ValidationError):
            E.retrain_codebooks(self.sam, mode='full', units=[5])


@needs_frontend_data
class TestAdaptInputs(unittest.TestCase):
    """adapt_voice checks the recordings before it renders anything (no engine needed)."""

    @classmethod
    def setUpClass(cls):
        cls.sam = stock('sam')
        from voiceforge.ms import pipeline
        cls.speech = pipeline.synthesize(stock('mary'), 'Seven small boxes of fresh bread are waiting in the kitchen.',
                                         engine='python').pcm.astype(np.float64)

    def test_refuses_unusable_recordings(self):
        rng = np.random.default_rng(3)
        cases = [(np.zeros(3 * SR, np.int16), 'silent'),                                   # dead microphone
                 ((rng.standard_normal(3 * SR) * 2000).astype(np.int16), 'voiced'),       # noise only
                 (self.speech[:int(0.2 * SR)].astype(np.int16), None)]                     # far too short
        for pcm, word in cases:
            with self.assertRaises(ValidationError) as cm:
                E.adapt_voice(self.sam, [(self.speech.astype(np.int16), SR, 'Seven small boxes.'),
                                         (pcm, SR, 'Hello there, how are you today?', 'take2.wav')])
            self.assertIn('take2.wav', str(cm.exception))
            if word:
                self.assertIn(word, str(cm.exception))
        with self.assertRaises(ValidationError):
            E.adapt_voice(self.sam, [(self.speech.astype(np.int16), SR, '  ')])

    def test_band_limited_recording_compares_like_with_like(self):
        """A recording made at 11025 Hz reads as the same voice (it used to read as -8 dB/oct darker)."""
        x = self.speech
        rec11 = E.prepare_signal(wavio.resample(x, SR, 11025), 11025, SR, full_scale=32768.0)
        c = E._compare(rec11, x, SR, 11025)
        self.assertLess(abs(c['tilt_diff']), 0.3, c)
        self.assertAlmostEqual(c['dur_ratio_raw'], 1.0, delta=0.03)
        self.assertAlmostEqual(c['level_diff'], 0.0, delta=0.3)
        unmatched = A.spectral_tilt(rec11, SR) - A.spectral_tilt(x, SR)
        self.assertLess(unmatched, -3.0)                                  # the bias the band matching removes

    def test_room_noise_does_not_slow_the_voice(self):
        """Padding + white noise 30 dB below the speech leaves the speaking-rate ratio at 1 (it read 1.66)."""
        x = self.speech
        rng = np.random.default_rng(5)
        pad = np.zeros(int(0.6 * SR))
        xn = np.concatenate([pad, x, pad])
        rms = np.sqrt(np.mean(x[np.abs(x) > 0] ** 2))
        xn = xn + rng.standard_normal(len(xn)) * rms * 10 ** (-30 / 20)
        c = E._compare(xn, x, SR, SR)
        self.assertAlmostEqual(c['dur_ratio_raw'], 1.0, delta=0.05)
        self.assertGreater(A.active_duration(xn, SR, floor_margin_db=None) / A.active_duration(x, SR), 1.3)


class TestFastPaths(unittest.TestCase):
    """The vectorised decoder, excitation, residual envelope and LPC rows equal the reference code."""

    @classmethod
    def setUpClass(cls):
        cls.sam = stock('sam')

    def test_decode_and_excitation(self):
        from voiceforge.ms.inventory import unit_excitation
        inv = self.sam.inventory
        coder = E._coder_for(inv)
        for ui in (5, 600, 1600, 2422, 3000, 548, 784):
            u = inv.units[ui]
            np.testing.assert_array_equal(E._excitation_fast(coder, u)[0], unit_excitation(inv, u)[0])
            y0 = E.decode_unit(inv, u, exact=True)
            y1 = E.decode_unit(inv, u)
            # the documented bound: 1e-8 of the peak (unit 548 was 1.5e-7 off when the vectorised
            # LSF -> LPC conversion rounded one float32 coefficient the other way)
            self.assertLess(np.abs(y0 - y1).max(), 1e-8 * np.abs(y0).max(), ui)
            y2 = E._decode_fast(coder, u)                                 # the encoder's own coefficients
            self.assertLess(np.abs(y0 - y2).max(), 3e-7 * np.abs(y0).max(), ui)

    def test_lsf_lpc_rows(self):
        from voiceforge.ms.inventory import lsf_to_lpc, unit_lsf
        L = unit_lsf(self.sam.inventory, self.sam.inventory.units[600]).astype(np.float64)
        np.testing.assert_allclose(E._lsf_to_lpc_rows(L), np.stack([lsf_to_lpc(r) for r in L]), atol=1e-12)
        np.testing.assert_allclose(E._lpc_to_lsf_rows(E._lsf_to_lpc_rows(L)), L, atol=2e-6)

    def test_residual_envelope_rows(self):
        from voiceforge.ms.inventory import lpc_analysis
        rng = np.random.default_rng(2)
        F = np.cumsum(rng.standard_normal((6, 441)), axis=1)
        np.testing.assert_allclose(E._lpc_analysis_rows(F, 20, SR), np.stack([lpc_analysis(f, 20, SR) for f in F]),
                                   rtol=1e-8, atol=1e-10)

    def test_slice_keeps_whole_frames(self):
        x = E.decode_unit(self.sam, self.sam.inventory.units[2098])
        an = E.analyze(np.tile(x, 3), SR, full_scale=32768.0, marks='zff')
        sub, s, e = an.slice(1000, 3000)
        self.assertIn(s, set(an.starts.tolist()))
        self.assertIn(e, set(an.starts.tolist()))
        self.assertEqual(int(np.abs(sub.period).sum()), e - s)
        self.assertEqual(len(sub.x), e - s)
        re = an.reframe(an.pulse_offset + 3)
        self.assertEqual(int(np.abs(re.period).sum()), len(an.x))
        np.testing.assert_array_equal(re.marks, an.marks)


class TestZffAnalysis(unittest.TestCase):
    def test_pulse_train_marks(self):
        """A long pulse train: the zero-frequency-filter marks sit on the pulses, one per period."""
        e = np.zeros(SR)
        e[2000:SR - 500:200] = 3000.0
        y = np.zeros_like(e)
        for n in range(len(e)):
            y[n] = e[n] + 1.6 * y[n - 1] - 0.8 * y[n - 2] if n >= 2 else e[n]
        an = E.analyze(y, SR, period_range=(100, 400), marks='zff')
        voiced = an.period[an.prior == 1]
        self.assertGreater(len(voiced), 80)
        self.assertLess(np.max(np.abs(voiced - 200)), 3)
        with self.assertRaises(ValidationError):
            E.analyze(y, SR, marks='nonsense')


class TestParallelAndCancel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mary = stock('mary')
        inv = cls.mary.inventory
        cls.items = {u: (E.decode_unit(inv, inv.units[u]), SR) for u in (700, 1500, 2200, 2900)}

    def test_parallel_equals_serial(self):
        """Byte-identical units from worker processes (one BLAS thread each) and from this process
        (several BLAS threads). Mary's units 2580 and 951 came out different in a few frames before
        the excitation search decided its near-ties in float64."""
        inv = self.mary.inventory
        items = dict(self.items)
        items.update({u: (E.decode_unit(inv, inv.units[u]), SR) for u in (2580, 951)})
        E.clear_caches()
        par = E.encode_units(self.mary, items, workers=2, full_scale=32768.0)
        E.clear_caches()
        ser = E.encode_units(self.mary, items, workers=1, full_scale=32768.0)
        for u in items:
            self.assertEqual(serialize_unit(par[u], 13), serialize_unit(ser[u], 13), u)
        one = E.encode_unit(self.mary, self.items[700][0], SR, index=700, full_scale=32768.0)
        self.assertEqual(serialize_unit(one, 13), serialize_unit(ser[700], 13))

    def test_search_decides_in_float64(self):
        """The float32 search with float64 re-decisions picks the same codes as a search done
        entirely in float64, frame by frame (so BLAS rounding cannot change a choice)."""
        inv = self.mary.inventory
        orig = E._Coder.search
        seen = {'rows': 0, 'differ': 0, 'redecided': 0}

        def both(coder, Y, offs, t, z0, passes=2, exact=None):
            c = orig(coder, Y, offs, t, z0, passes, exact)
            if exact is not None:
                h, key = exact
                H = E._Coder.filt_matrices(h)
                E64 = coder.entry_rows64(key, Y.shape[2], np.arange(Y.shape[1]))
                c64 = orig(coder, np.matmul(E64, H.transpose(0, 2, 1)), offs, t, z0, passes, None)
                seen['rows'] += len(c)
                seen['differ'] += int(np.any(c != c64, axis=1).sum())
            return c
        E._SEARCH_STATS = {'picks': 0, 'multi': 0, 'cands': 0}
        try:
            with unittest.mock.patch.object(E._Coder, 'search', both):
                E.clear_caches()
                E.encode_units(self.mary, {2580: (E.decode_unit(inv, inv.units[2580]), SR)}, workers=1,
                               full_scale=32768.0)
            seen['redecided'] = E._SEARCH_STATS['multi']
        finally:
            E._SEARCH_STATS = None
            E.clear_caches()
        self.assertGreater(seen['rows'], 50)
        self.assertGreater(seen['redecided'], 0)                         # near-ties do occur
        self.assertEqual(seen['differ'], 0, seen)

    def test_progress_and_cancel(self):
        import threading
        E.clear_caches()
        seen = []
        E.encode_units(self.mary, self.items, workers=1, full_scale=32768.0, progress=lambda f, m: seen.append(f))
        self.assertEqual(seen[-1], 1.0)
        self.assertEqual(seen, sorted(seen))
        ev = threading.Event()
        ev.set()
        E.clear_caches()
        with self.assertRaises(E.AdaptCancelled):
            E.encode_units(self.mary, self.items, workers=1, full_scale=32768.0, cancel=ev)
        with self.assertRaises(E.AdaptCancelled):            # adapt_voice stops before rendering anything
            E.adapt_voice(self.mary, [(self.items[700][0], SR, 'Hello.')], cancel=lambda: True)

    def test_cache_hands_out_copies(self):
        E.clear_caches()
        a = E.encode_units(self.mary, {1500: self.items[1500]}, workers=1, full_scale=32768.0)[1500]
        a.gain[:] = 0.0
        b = E.encode_units(self.mary, {1500: self.items[1500]}, workers=1, full_scale=32768.0)[1500]
        self.assertTrue(np.all(b.gain > 0))


class TestBlendAndSmooth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sam, cls.mary = stock('sam'), stock('mary')
        cls.uid = cls.sam.unit_for('AA1', 'K', 'T')
        cls.stock = cls.sam.inventory.units[cls.uid]
        x = E.decode_unit(cls.mary, cls.mary.inventory.units[cls.mary.unit_for('AA1', 'K', 'T')])
        cls.user = E.encode_unit(cls.sam, x, SR, index=cls.uid, full_scale=32768.0)

    def test_blend_ends_and_middle(self):
        from voiceforge.ms.inventory import unit_lsf
        inv = self.sam.inventory
        b0 = E.blend_units(inv, self.stock, self.user, 0.0)
        b1 = E.blend_units(inv, self.stock, self.user, 1.0)
        self.assertEqual(serialize_unit(b0, 13), serialize_unit(self.stock, 13))
        self.assertEqual(serialize_unit(b1, 13), serialize_unit(self.user, 13))
        for b, dom in ((0.3, self.stock), (0.7, self.user)):
            m = E.blend_units(inv, self.stock, self.user, b)
            np.testing.assert_array_equal(m.period, dom.period)
            lm = unit_lsf(inv, m).mean(0)
            ls, lu = unit_lsf(inv, self.stock).mean(0), unit_lsf(inv, self.user).mean(0)
            d_su = np.abs(ls - lu).mean()
            self.assertLess(np.abs(lm - ls).mean(), d_su)
            self.assertLess(np.abs(lm - lu).mean(), d_su)
        with self.assertRaises(ValidationError):
            E.blend_units(inv, self.stock, self.user, 1.5)

    def test_smoothing_moves_edges_only(self):
        from voiceforge.ms.inventory import unit_lsf
        inv = self.sam.inventory
        sm = E.smooth_unit_edges(inv, self.user, self.stock)
        np.testing.assert_array_equal(sm.period, self.user.period)
        L0, L1, Lr = (unit_lsf(inv, u).astype(np.float64) for u in (self.user, sm, self.stock))
        st = np.concatenate([[0], np.cumsum(np.abs(self.user.period.astype(np.int64)))])
        c = (st[:-1] + st[1:]) / 2
        mid = (c > 0.03 * SR) & (c < st[-1] - 0.03 * SR)
        self.assertTrue(np.array_equal(L0[mid], L1[mid]))               # the middle is untouched
        self.assertLess(np.abs(L1[0] - Lr[0]).mean(), np.abs(L0[0] - Lr[0]).mean())
        self.assertLess(np.abs(L1[-1] - Lr[-1]).mean(), np.abs(L0[-1] - Lr[-1]).mean())

    def test_edge_level_matching(self):
        """With the full level weight over most of the edge the first and last 20 ms play at the
        stock unit's edge levels (relative to the mean) more closely than with the ramp alone."""
        inv = self.sam.inventory
        ys = E.decode_unit(inv, self.stock)
        n = int(0.02 * SR)

        def gap(u):
            y = E.decode_unit(inv, u)
            y = y * np.sqrt(np.mean(ys ** 2) / np.mean(y ** 2))
            return sum(abs(10 * np.log10(np.mean(a ** 2) / np.mean(b ** 2))) for a, b in
                       ((y[:n], ys[:n]), (y[-n:], ys[-n:])))
        g_ramp = gap(E.smooth_unit_edges(inv, self.user, self.stock, spectral=False, tilt=False))
        g_flat = gap(E.smooth_unit_edges(inv, self.user, self.stock, spectral=False, tilt=False, level_amount=1.0,
                                         level_flat=0.67, max_db=9.0))
        self.assertLess(g_flat, g_ramp + 1e-9)
        w_s, w_e = E._edge_weights(np.array([0, 100, 200, 300, 400, 1000, 1100]), 300, 0.67)
        self.assertEqual(w_s[0], 1.0)
        self.assertEqual(w_s[1], 1.0)
        self.assertEqual(w_s[-1], 0.0)
        self.assertEqual(w_e[-1], 1.0)


def _py_render(voice, text):
    """Python-path render with its segment list as (name, unit, start, end) samples."""
    from voiceforge.ms import pipeline
    r = pipeline.synthesize(voice, text, engine='python')
    x = r.pcm.astype(np.float64)
    segs, t = [], 0.0
    for s in r.segments:
        a, t = int(round(t * SR)), t + float(s.dur)
        segs.append((s.name, int(s.unit), a, min(int(round(t * SR)), len(x))))
    return x, segs


@needs_frontend_data
class TestTranscriptCheck(unittest.TestCase):
    """A take that says another sentence than its transcript is found (Mary's python-path renders
    as the takes, Sam's as the voice; no engine)."""

    @classmethod
    def setUpClass(cls):
        cls.sam, cls.mary = stock('sam'), stock('mary')

    def test_wrong_transcript_is_flagged(self):
        # no homographs: the offline reading of a word like 'read' depends on how the user's
        # pronunciation data was built, and the per-unit numbers below with it
        said = ['Would you like me to open your new messages now?',
                'Look at the small green boat drifting under the bridge.',
                'Let me show you where the settings are kept.']
        label = [said[0], 'The printer is ready, and your report has three pages.', said[2]]
        recs, gated, cur = [], [], []
        for s, lab in zip(said, label):
            x = _py_render(self.mary, s)[0]
            recs.append((x, lab, SR, 'take%d.wav' % (len(recs) + 1)))
            gated.append(x)
            cur.append(_py_render(self.sam, lab))
        dec = [_py_render(self.sam, t) for t in E.TRANSCRIPT_DECOYS]
        aligns = [None] * 3
        checks = E._transcript_stage(self.sam, recs, gated, cur, aligns, None, False, dec)
        self.assertTrue(all(a is not None for a in aligns))
        self.assertEqual([c['ok'] for c in checks], [True, False, True], [c['rel'] for c in checks])
        self.assertLess(max(checks[0]['rel'], checks[2]['rel']), -0.2)
        self.assertGreater(checks[1]['rel'], -0.05)
        # per unit: on a correct take most units read near the take's own level (0), well below
        # that of unrelated text (1); a take at the unrelated level has no scale at all
        spans0 = E._align_units(cur[0][0], cur[0][1], gated[0], SR, SR, aligns[0])
        q_ok = [q for q in E._content_levels(checks[0], spans0) if q is not None]
        self.assertGreater(len(q_ok), 20)
        self.assertLess(np.median(q_ok), 0.4)
        self.assertLess(np.mean(np.array(q_ok) > E.CONTENT_RAMP[0]), 0.1)
        spans = E._align_units(cur[1][0], cur[1][1], gated[1], SR, SR, aligns[1])
        self.assertTrue(all(q is None for q in E._content_levels(checks[1], spans)))

    def test_phone_templates(self):
        """The nearest-phone distances are the minimum over each phone's template frames."""
        rng = np.random.default_rng(0)
        F = [rng.standard_normal((40, 5)), rng.standard_normal((30, 5))]
        L = [rng.integers(-1, 4, 40), rng.integers(-1, 4, 30)]
        t = E._PhoneTemplates(F, L, 5, step=1)
        X = rng.standard_normal((7, 5))
        D = t.distances(X)
        allF, allL = np.concatenate(F), np.concatenate(L)
        for p in range(5):
            if np.any(allL == p):
                ref = np.sqrt(((X[:, None, :] - allF[allL == p][None]) ** 2).sum(-1)).min(1)
                np.testing.assert_allclose(D[:, p], ref, rtol=1e-9, atol=1e-9)
            else:
                self.assertTrue(np.all(np.isinf(D[:, p])))
        g = E._gop(np.array([[0, 0], [1, 1], [1, 2], [2, 3]]), np.array([0, -1, 2]), D[:4])
        self.assertTrue(np.isnan(g[1]) and np.isnan(g[2]))
        self.assertAlmostEqual(g[0], D[0, 0] - D[0].min())


class TestAdaptParams(unittest.TestCase):
    def test_help_and_signature(self):
        import inspect
        sig = inspect.signature(E.adapt_voice).parameters
        for k, spec in E.ADAPT_PARAMS.items():
            self.assertTrue(spec['help'] and len(spec['help']) < 220, k)
            self.assertIn(k, sig, k)
            if spec['type'] != 'bool':
                self.assertLessEqual(spec['min'], spec['default'])
                self.assertLessEqual(spec['default'], spec['max'])

    def test_bad_blend_refused(self):
        x = np.zeros(SR)
        for kw in ({'blend': 1.5}, {'blend': -0.1}, {'quality_threshold': 2.0}):
            with self.assertRaises(ValidationError):
                E.adapt_voice(stock('sam'), [(x, SR, 'Hello.')], **kw)

    def test_scores(self):
        self.assertEqual(E._ramp(5.0, 0.0, 10.0), 0.5)
        self.assertEqual(E._ramp(15.0, 10.0, 0.0), 0.0)
        self.assertAlmostEqual(E._score({'align': 1.0, 'fidelity': 1.0}), 1.0)
        self.assertLess(E._score({'align': 1.0, 'fidelity': 0.0}), 0.2)


def _engine():
    if os.environ.get('VOICEFORGE_FAST'):
        raise unittest.SkipTest('VOICEFORGE_FAST=1: engine tests skipped')
    from voiceforge.engines import sapi4
    if not sapi4.available():
        raise unittest.SkipTest('sapi4render / msttssyn.dll not available')
    return sapi4


class TestRealEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sapi4 = _engine()
        cls.sam, cls.mary = stock('sam'), stock('mary')

    def test_replaced_unit_is_heard(self):
        """Sam's unit for the vowel of 'keep' is replaced by Mary's own rendition of it."""
        text = 'Keep it.'
        r0 = self.sapi4.render_voice_file(self.sam.clone(name='VF Sam'), text, dump_segments=True)
        seg = next(s for s in r0.segments.segments if s.name == 'IY1')
        rm = self.sapi4.render_voice_file(self.mary.clone(name='VF Mary'), text, dump_segments=True)
        mseg = next(s for s in rm.segments.segments if s.name == 'IY1')
        xm = E.decode_unit(self.mary, self.mary.inventory.units[mseg.unit])
        v = E.replace_unit(self.sam, seg.unit, xm, SR, name='VF Sam Mary IY')
        r1 = self.sapi4.render_voice_file(v, text, dump_segments=True)
        seg1 = next(s for s in r1.segments.segments if s.name == 'IY1')
        self.assertEqual(seg1.unit, seg.unit)
        a, b = seg.offset, seg.end
        np.testing.assert_array_equal(r1.pcm[:a], r0.pcm[:a])         # everything before is untouched
        new, old = r1.pcm[a:seg1.end].astype(np.float64), r0.pcm[a:b].astype(np.float64)
        self.assertLess(A.snr_db(old[:len(new)], new), 3.0)               # the segment changed
        # its spectral envelope is now Mary's IY, not Sam's
        e_new = A.lpc_envelope_db(new, SR)
        e_sam = A.lpc_envelope_db(E.decode_unit(self.sam, self.sam.inventory.units[seg.unit]), SR)
        e_mary = A.lpc_envelope_db(xm, SR)

        def dist(p, q):
            return float(np.sqrt(np.mean(((p - p.mean()) - (q - q.mean()))[10:400] ** 2)))
        self.assertLess(dist(e_new, e_mary), 0.6 * dist(e_new, e_sam))

    def test_adapt_sam_toward_mary(self):
        from voiceforge import paths
        root = paths.pack_root()
        ref = os.path.join(root or '', 'Decompiled', 'reference', 'sapi4oracle', 'ms_mary')
        if not os.path.isfile(os.path.join(ref, 'pangram.wav')):
            raise unittest.SkipTest('Mary reference renders not found')
        recs = []
        for n in ('hello', 'pangram'):
            x, sr = wavio.read_wav(os.path.join(ref, n + '.wav'), dtype=np.int16)
            with open(os.path.join(ref, n + '.json'), encoding='utf-8') as f:
                recs.append((x, sr, json.load(f)['text']))
        v, rep = E.adapt_voice(self.sam, recs, name='VF Sam as Mary')
        self.assertEqual(errors(v.validate()), [])
        self.assertGreater(rep['design']['pitch_scale'], 1.5)
        self.assertGreater(rep['design']['formant_shift'], 1.1)
        for m in rep['measured']:
            f_rec, f_base, f_ad = (m[k]['f0_median_hz'] for k in ('recording', 'base', 'adapted'))
            self.assertLess(abs(f_ad / f_rec - 1), 0.06)
            self.assertGreater(abs(f_base / f_rec - 1), 0.3)
            self.assertLess(abs(np.log(m['warp_recording_vs_adapted'])), abs(np.log(m['warp_recording_vs_base'])))
            self.assertLess(m['cepstral_distance_adapted'], m['cepstral_distance_base'])

    def test_adapt_units_scores_and_fallback(self):
        """replace_units with two prompts spoken by Mary (her renders): every unit gets a score in
        0..1; in the second take the middle third is replaced by noise, and the units there fall
        back to the converted stock units and the take is listed for re-recording. blend 0 keeps
        every converted stock unit."""
        texts = ['I found four new files in your documents.', 'Please wait a moment while I check your mail.']
        recs = []
        for i, t in enumerate(texts):
            x = self.sapi4.render_voice_file(self.mary.clone(name='VF Mary'), t).pcm.astype(np.float64)
            if i == 1:
                a, b = int(0.35 * len(x)), int(0.65 * len(x))
                x[a:b] = np.random.default_rng(3).standard_normal(b - a) * np.sqrt(np.mean(x ** 2))
            recs.append((np.round(x).astype(np.int16), SR, t, 'take%d.wav' % (i + 1)))
        v, rep = E.adapt_voice(self.sam, recs, replace_units=True, per_class=False, name='VF Sam units')
        self.assertEqual(errors(v.validate()), [])
        rows = rep['units']
        self.assertTrue(all(0.0 <= r['score'] <= 1.0 for r in rows))
        self.assertGreater(rep['replaced']['units'], 15)
        good = [r['score'] for r in rows if r['recording'] == 'take1.wav']
        n2 = [r for r in rows if r['recording'] == 'take2.wav']
        mid = [r for r in n2 if 0.4 < (r['start_s'] + r['end_s']) / 2 / (len(recs[1][0]) / SR) < 0.6]
        self.assertGreater(np.median(good), 0.7)
        self.assertTrue(mid)
        self.assertGreater(sum(not r['used'] for r in mid), 0.6 * len(mid))
        self.assertTrue(any(r['recording'] == 'take2.wav' for r in rep['rerecord']))
        for r in rows:
            if not r['used']:
                continue
            self.assertNotEqual(serialize_unit(v.inventory.units[r['unit']], 13),
                                serialize_unit(self.sam.inventory.units[r['unit']], 13))
        v0, rep0 = E.adapt_voice(self.sam, recs, replace_units=True, per_class=False, blend=0.0, name='VF Sam b0')
        self.assertEqual(rep0['replaced']['units'], 0)

    def test_wrong_transcript_take_is_left_out(self):
        """The review's case: Mary saying one sentence under another sentence's transcript. The
        transcript check finds it, none of its units are installed, the per-sound and global steps
        leave it out and the report says why; the correct take is used. With the check off its
        units used to go in (30 of 34, median score 0.92)."""
        said = ['I found four new files in your documents.', 'Look at the small green boat drifting under the bridge.']
        label = [said[0], 'The printer is ready, and your report has three pages.']
        recs = []
        for i, t in enumerate(said):
            x = self.sapi4.render_voice_file(self.mary.clone(name='VF Mary'), t).pcm
            recs.append((np.asarray(x).astype(np.int16), SR, label[i], 'take%d.wav' % (i + 1)))
        v, rep = E.adapt_voice(self.sam, recs, replace_units=True, name='VF Sam wrong text')
        self.assertEqual(errors(v.validate()), [])
        tr = {t['recording']: t for t in rep['transcript']}
        self.assertIs(tr['take1.wav']['ok'], True)
        self.assertIs(tr['take2.wav']['ok'], False)
        self.assertLess(tr['take1.wav']['rel'], -0.2)
        self.assertFalse(any(u['recording'] == 'take2.wav' for u in rep['units']))
        self.assertGreater(rep['replaced']['units'], 10)
        self.assertEqual(rep['replaced']['recordings_left_out'], ['take2.wav'])
        self.assertEqual(rep.get('estimates_used'), [0])                   # the global design without it
        rr = [r for r in rep['rerecord'] if r['recording'] == 'take2.wav']
        self.assertEqual(rr[0]['reason'], 'transcript')
        self.assertTrue(any('take2.wav does not seem to say its transcript' in w for w in rep['warnings']))
        _, rep0 = E.adapt_voice(self.sam, recs, replace_units=True, per_class=False, check_transcripts=False,
                                name='VF Sam unchecked')
        self.assertNotIn('transcript', rep0)
        self.assertTrue(any(u['recording'] == 'take2.wav' and u['used'] for u in rep0['units']))

    def test_adapt_noisy_band_limited_control(self):
        """Mary's own render, recorded at 11025 Hz in a quiet room (0.6 s padding, white noise 30 dB
        below the speech), adapts Mary to (nearly) herself: no false tempo or tilt change."""
        text = 'The quick brown fox jumps over the lazy dog.'
        x = self.sapi4.render_voice_file(self.mary.clone(name='VF Mary'), text).pcm.astype(np.float64)
        rng = np.random.default_rng(9)
        pad = np.zeros(int(0.6 * SR))
        xn = np.concatenate([pad, x, pad])
        xn = xn + rng.standard_normal(len(xn)) * np.sqrt(np.mean(x[np.abs(x) > 0] ** 2)) * 10 ** (-30 / 20)
        rec = np.round(wavio.resample(xn, SR, 11025)).astype(np.int16)
        with self.assertLogs('voiceforge.ms.encoder', 'WARNING'):
            v, rep = E.adapt_voice(self.mary, [(rec, 11025, text, 'quiet_room.wav')], per_class=False,
                                   name='VF Mary control')
        d = rep['design']
        self.assertAlmostEqual(d['speed_scale'], 1.0, delta=0.05)
        self.assertLess(abs(d['tilt_db_per_oct']), 1.5)
        self.assertAlmostEqual(d['pitch_scale'], 1.0, delta=0.02)
        self.assertTrue(any('11025 Hz' in w and 'quiet_room.wav' in w for w in rep['warnings']), rep['warnings'])


if __name__ == '__main__':
    unittest.main()
