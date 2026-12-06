"""Tests for voiceforge.ms.morph (Mary <-> Mike morph, ARCHITECTURE.md section 14).

* fast (stock voices from the pack, no engine): compatibility rules, the float64 decoder against
  the inventory reference, the frame layout identity at t = 0 / 1 per unit, interpolation in
  between, the exact-endpoint shortcut, parameter checks;
* slow (VOICEFORGE_FAST=1 skips): a whole morph at t = 0 through the general path (re-coded
  voice decodes to Mary's units) and at t = 0.5 (valid voice, codebooks retrained);
* engine (Windows + sapi4render, VOICEFORGE_FAST=1 skips): the t = 0.5 morph rendered by the
  original msttssyn.dll lies between Mary and Mike in F0, formant envelope and level, and the
  t = 0 shortcut is PCM-identical to Mary.

Run: ``py -X utf8 -m unittest tests.test_ms_morph -v``
"""
import math
import os
import sys
import unittest

import numpy as np

from voiceforge.errors import ValidationError
from voiceforge.ms import morph as M

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
_V = {}
_MORPH = {}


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


def half_morph():
    """The t = 0.5 Mary/Mike morph (built once, ~1 minute)."""
    if 'half' not in _MORPH:
        _MORPH['half'] = M.morph(stock('mary'), stock('mike'), 0.5, return_report=True)
    return _MORPH['half']


def _ctx():
    a, b = stock('mary'), stock('mike')
    ia, ib = a.inventory, b.inventory
    nb = ia.fft_size // 2 - 1
    nv = float(np.mean(M.inv_mod.noise_table(ia.sample_rate).astype(np.float64) ** 2))
    lay = (M._Layout(ia.exc_cb_a, nb), M._Layout(ia.exc_cb_b, nb), M._Layout(ib.exc_cb_a, nb), M._Layout(ib.exc_cb_b, nb))
    return a, b, ia, ib, nb, nv, lay


class TestCompatibility(unittest.TestCase):
    def test_mary_mike_compatible(self):
        self.assertTrue(M.compatible(stock('mary'), stock('mike')))
        self.assertEqual(M.compatibility_problems(stock('mike'), stock('mary')), [])

    def test_sam_refused(self):
        probs = M.compatibility_problems(stock('sam'), stock('mary'))
        self.assertTrue(any('TreeImage' in p for p in probs))
        with self.assertRaises(ValidationError):
            M.morph(stock('sam'), stock('mary'), 0.5)

    def test_designed_voice_compatible(self):
        """A voice designed from Mary keeps her tree, so it morphs with Mike."""
        v = stock('mary').clone('Mary copy')
        v.base_pitch_hz = 200
        self.assertTrue(M.compatible(v, stock('mike')))

    def test_parameter_checks(self):
        a, b = stock('mary'), stock('mike')
        for bad in (-0.1, 1.2, float('nan')):
            with self.assertRaises(ValidationError):
                M.morph(a, b, bad)
        with self.assertRaises(ValidationError):
            M.morph(a, b, 0.5, exc_entries=300)
        self.assertEqual(M._check_t(1.3, extreme=True), 1.3)
        for k, spec in M.PARAMS.items():
            self.assertTrue(spec.get('help'), k)

    def test_name(self):
        self.assertEqual(M.morph_name(stock('mary'), stock('mike'), 0.25), 'Mary-Mike 25%')


class TestDecoder(unittest.TestCase):
    def test_lsf_to_lpc_rows_matches_inventory(self):
        rng = np.random.default_rng(3)
        L = np.sort(rng.uniform(0.005, 0.495, (20, 20)), axis=1)
        A = M.lsf_to_lpc_rows(L)
        for row, a in zip(L, A):
            self.assertTrue(np.allclose(a, M.inv_mod.lsf_to_lpc(row), atol=1e-9))

    def test_spectra_match_inventory_reference(self):
        """The flat spectra of _decode_unit equal the packed spectra of inventory.unit_excitation."""
        a, b, ia, ib, nb, nv, lay = _ctx()
        n = ia.fft_size
        for k in (5, 400, 1234, 3000):
            u = ia.units[k]
            f = M._decode_unit(ia, u, lay[0], lay[1], nb, nv)
            _, _, _, spectra = M.inv_mod.unit_excitation(ia, u, return_spectra=True)
            for fi, S in enumerate(spectra):
                if S is None:
                    self.assertFalse(np.any(f.spec[fi]))
                    continue
                re = S[1:nb + 1]
                im = S[n - 1:n - nb - 1:-1]
                self.assertTrue(np.allclose(f.spec[fi, :nb], re, atol=1e-4), (k, fi))
                self.assertTrue(np.allclose(f.spec[fi, nb:], im, atol=1e-4), (k, fi))

    def test_unit_identity_at_endpoints(self):
        """At t = 0 / 1 the frame layout reproduces the endpoint unit exactly (periods, LSF
        vectors, spectra, frame powers), including the 2..7-sample voiced frames."""
        a, b, ia, ib, nb, nv, lay = _ctx()
        for k in list(range(1, 3334, 97)) + [64, 80, 89]:
            fa = M._decode_unit(ia, ia.units[k], lay[0], lay[1], nb, nv)
            fb = M._decode_unit(ib, ib.units[k], lay[2], lay[3], nb, nv)
            for t, f in ((0.0, fa), (1.0, fb)):
                mu = M._morph_unit(fa, fb, t, ia.sample_rate, nb)
                self.assertTrue(np.array_equal(mu.per, f.per), (k, t))
                self.assertTrue(np.allclose(mu.lsf, f.lsf, atol=1e-12), (k, t))
                self.assertTrue(np.allclose(mu.power, f.power, rtol=1e-9), (k, t))
                self.assertTrue(np.allclose(mu.spec, f.spec[f.per > 0], atol=1e-3), (k, t))

    def test_halfway_frames_in_between(self):
        a, b, ia, ib, nb, nv, lay = _ctx()
        tot = {'a': 0, 'b': 0, 'm': 0}
        ratios = []
        for k in range(1, 3334, 37):
            fa = M._decode_unit(ia, ia.units[k], lay[0], lay[1], nb, nv)
            fb = M._decode_unit(ib, ib.units[k], lay[2], lay[3], nb, nv)
            mu = M._morph_unit(fa, fb, 0.5, ia.sample_rate, nb)
            tot['a'] += int(np.abs(fa.per).sum())
            tot['b'] += int(np.abs(fb.per).sum())
            tot['m'] += int(np.abs(mu.per).sum())
            self.assertTrue(np.all(np.diff(np.sort(mu.lsf, axis=1), axis=1) >= 0))
            va, vb, vm = fa.per[fa.per > 0], fb.per[fb.per > 0], mu.per[mu.per > 0]
            if len(va) > 3 and len(vb) > 3 and len(vm) > 3:
                ratios.append(np.median(vm) / math.sqrt(np.median(va) * np.median(vb)))
        # unit lengths interpolate (within a frame per unit), voiced periods sit near the geometric mean
        self.assertAlmostEqual(tot['m'] / (0.5 * (tot['a'] + tot['b'])), 1.0, delta=0.03)
        self.assertAlmostEqual(float(np.median(ratios)), 1.0, delta=0.08)


class TestExtreme(unittest.TestCase):
    """Extreme blends (t outside 0..1) are anchored caricatures of the nearer voice (checker
    finding: extrapolating every frame pair made t = 1.5 largely aperiodic, clipped and octave-jumpy)."""

    def test_anchored_units(self):
        a, b, ia, ib, nb, nv, lay = _ctx()
        ratios = {1.5: [], -0.5: []}
        for k in list(range(1, 3334, 61)) + [64, 80, 89]:
            fa = M._decode_unit(ia, ia.units[k], lay[0], lay[1], nb, nv)
            fb = M._decode_unit(ib, ib.units[k], lay[2], lay[3], nb, nv)
            for t, anc in ((1.5, fb), (-0.5, fa)):
                mu = M._morph_unit(fa, fb, t, ia.sample_rate, nb)
                v = anc.per > 0
                # the anchor's frames: same count and voicing, pulse phases untouched
                self.assertEqual(len(mu.per), anc.n, (k, t))
                self.assertTrue(np.array_equal(mu.per > 0, v), (k, t))
                self.assertTrue(np.array_equal(mu.per[~v], anc.per[~v]), (k, t))
                self.assertTrue(np.allclose(mu.power, anc.power), (k, t))
                # LSFs valid, at most MAX_LSF_SHIFT away (after the gap rule, plus the repair's floor)
                L = mu.lsf
                self.assertTrue(np.all(np.diff(L, axis=1) >= M.MIN_LSF_GAP - 1e-12), (k, t))
                self.assertTrue(L.min() > 0 and L.max() < 0.5, (k, t))
                gap_a = np.diff(np.sort(anc.lsf, axis=1), axis=1)
                gap = np.diff(L, axis=1)
                self.assertTrue(np.all(gap >= np.minimum(M.GAP_RATIO[0] * gap_a, M.MIN_LSF_GAP) - 1e-9), (k, t))
                # excitation: the anchor's spectra within +-3 dB (smoothed tilt, capped)
                if v.any():
                    X = np.hypot(mu.spec[:, :nb], mu.spec[:, nb:])
                    Y = np.hypot(anc.spec[v][:, :nb], anc.spec[v][:, nb:])
                    m = Y > 1e-6
                    self.assertLess(np.max(np.abs(20 * np.log10(X[m] / Y[m]))), 3.02, (k, t))
                    ph = np.angle((mu.spec[:, :nb] + 1j * mu.spec[:, nb:])[m]) - np.angle((anc.spec[v][:, :nb] + 1j * anc.spec[v][:, nb:])[m])
                    self.assertLess(np.max(np.abs(np.angle(np.exp(1j * ph)))), 1e-3, (k, t))
                    ratios[t].append(float(np.median(mu.per[v] / anc.per[v])))
                self.assertTrue(np.all(np.isfinite(mu.spec)) and np.all(np.isfinite(mu.lsf)), (k, t))
        # periods move on in the direction of the far voice (Mike's are longer than Mary's)
        self.assertGreater(np.median(ratios[1.5]), 1.02)
        self.assertLess(np.median(ratios[-0.5]), 0.98)

    def test_continuous_at_the_ends(self):
        """Just past t = 1 the unit is Mike's own (no jump between the normal and extreme ranges)."""
        a, b, ia, ib, nb, nv, lay = _ctx()
        for k in (5, 400, 1234, 3000):
            fa = M._decode_unit(ia, ia.units[k], lay[0], lay[1], nb, nv)
            fb = M._decode_unit(ib, ib.units[k], lay[2], lay[3], nb, nv)
            mu = M._morph_unit(fa, fb, 1.0 + 1e-9, ia.sample_rate, nb)
            self.assertTrue(np.array_equal(mu.per, fb.per), k)
            self.assertTrue(np.allclose(mu.lsf, np.sort(fb.lsf, axis=1), atol=1e-7), k)
            self.assertTrue(np.allclose(mu.spec, fb.spec[fb.per > 0], rtol=1e-5, atol=1e-4), k)

    def test_keep_gaps(self):
        xa = np.array([[0.01, 0.02, 0.10, 0.11, 0.30]])
        x = np.array([[0.012, 0.0205, 0.10, 0.111, 0.31]])            # first pair squeezed to 0.85 ... 0.0085
        y = M._keep_gaps(x, xa)
        g, ga = np.diff(y, axis=1), np.diff(xa, axis=1)
        self.assertTrue(np.all(g >= M.GAP_RATIO[0] * ga - 1e-12) and np.all(g <= M.GAP_RATIO[1] * ga + 1e-12))
        self.assertAlmostEqual(float(y[0, 4]), 0.31, places=6)       # far LSFs stay where they were put
        x2 = np.array([[0.01, 0.05, 0.10, 0.11, 0.30]])                # first gap widened 4x, second squeezed
        g2 = np.diff(M._keep_gaps(x2, xa), axis=1)
        self.assertTrue(np.all(g2 >= M.GAP_RATIO[0] * ga - 1e-12) and np.all(g2 <= M.GAP_RATIO[1] * ga + 1e-12), g2)


class TestShortcut(unittest.TestCase):
    def test_exact_endpoint_copies(self):
        a, b = stock('mary'), stock('mike')
        v0, rep = M.morph(a, b, 0.0, name='Blend Zero', return_report=True)
        self.assertTrue(rep.shortcut)
        st, sa = v0.streams(), a.streams()
        self.assertEqual(st['Inventory'], sa['Inventory'])
        self.assertEqual(st['Senone'], sa['Senone'])
        self.assertEqual(st['TreeImage'], sa['TreeImage'])
        self.assertEqual(v0.name, 'Blend Zero')
        self.assertNotEqual(v0.guid, a.guid)
        self.assertEqual(v0.variants, [])
        v1 = M.morph(a, b, 1.0, keep_variants=True)
        self.assertEqual(v1.streams()['Inventory'], b.streams()['Inventory'])
        self.assertEqual(len(v1.variants), len(b.variants))
        self.assertEqual(v1.base_pitch_hz, b.base_pitch_hz)

    def test_cancel(self):
        with self.assertRaises(M.MorphCancelled):
            M.morph(stock('mary'), stock('mike'), 0.5, cancel=lambda: True)


@unittest.skipIf(FAST, 'slow (whole-voice morphs); VOICEFORGE_FAST=1')
class TestWholeMorph(unittest.TestCase):
    def test_general_path_t0_recodes_mary(self):
        """t = 0 without the shortcut: retrained codebooks reproduce Mary's units (periods and
        LSF vectors exactly, spectra to float32, gains to float32 rounding)."""
        a, b = stock('mary'), stock('mike')
        v, rep = M.morph(a, b, 0.0, exact_endpoints=False, iters=1, return_report=True)
        self.assertFalse(rep.shortcut)
        self.assertEqual(rep.frames_out, rep.frames_a)
        self.assertLess(rep.lsf_rms_hz, 1e-3)
        self.assertGreater(rep.exc_snr_db, 100)
        ia, iv = a.inventory, v.inventory
        for k in range(1, len(ia.units), 53):
            ua, uv = ia.units[k], iv.units[k]
            self.assertTrue(np.array_equal(ua.period, uv.period), k)
            self.assertTrue(np.array_equal(M.inv_mod.unit_lsf(ia, ua), M.inv_mod.unit_lsf(iv, uv)), k)
            self.assertTrue(np.allclose(uv.gain, ua.gain, rtol=1e-5), k)
        self.assertEqual(v.base_pitch_hz, a.base_pitch_hz)

    def test_half_morph_valid(self):
        v, rep = half_morph()
        self.assertEqual([p for p in v.validate() if p.startswith('error')], [])
        self.assertEqual(v.base_pitch_hz, 138)                     # sqrt(169 * 113)
        self.assertEqual(v.inventory.n_units, stock('mary').inventory.n_units)
        self.assertTrue(all(cb.n <= M.MAX_EXC_ENTRIES for cb in v.inventory.exc_cb_a + v.inventory.exc_cb_b))
        self.assertGreater(rep.frames_out, min(rep.frames_a, rep.frames_b))
        self.assertLess(rep.frames_out, max(rep.frames_a, rep.frames_b))
        self.assertLess(rep.lsf_rms_hz, 60.0)
        sa, sb, sv = stock('mary').senones.records, stock('mike').senones.records, v.senones.records
        for i in range(0, len(sv), 101):
            lo, hi = sorted((sa[i].dur_mean, sb[i].dur_mean))
            self.assertTrue(lo - 1e-3 <= sv[i].dur_mean <= hi + 1e-3)
        # the morph is a valid python-path voice too (that path needs the first-run front-end
        # data, which a clean clone does not have)
        from voiceforge import firstrun
        if not firstrun.needed():
            from voiceforge.ms.pipeline import speak
            pcm, sr = speak(v, 'Hello there.', engine='python')
            self.assertGreater(np.abs(pcm).max(), 1000)


@unittest.skipUnless(engine_available(), 'needs Windows + sapi4render + msttssyn.dll (and not VOICEFORGE_FAST)')
class TestEngine(unittest.TestCase):
    TEXTS = ('Hello there, how are you today? I am fine, thank you very much.',
             'The quick brown fox jumps over the lazy dog.')

    def render(self, voice):
        from voiceforge.engines import sapi4
        return np.concatenate([sapi4.render_voice_file(voice, t).pcm.astype(np.float64) for t in self.TEXTS])

    def test_shortcut_pcm_identical(self):
        from voiceforge.engines import sapi4
        a = stock('mary')
        v0 = M.morph(a, stock('mike'), 0.0)
        r0 = sapi4.render_voice_file(v0, self.TEXTS[0])
        ra = sapi4.render_voice_file(a, self.TEXTS[0])
        self.assertTrue(np.array_equal(r0.pcm, ra.pcm))

    def test_half_between_mary_and_mike(self):
        from voiceforge.ms import analysis as A
        v, _ = half_morph()
        xa, xb, xm = self.render(stock('mary')), self.render(stock('mike')), self.render(v)
        fa, fb, fm = (A.f0_stats(x, 22050)['median'] for x in (xa, xb, xm))
        self.assertTrue(fb < fm < fa, (fa, fm, fb))
        fr = np.arange(1025) * 22050 / 2048
        band = (fr >= 300) & (fr <= 5000)
        env = {}
        for k, x in (('a', xa), ('b', xb), ('m', xm)):
            e = A.lpc_envelope_db(x, 22050, 20, 2048)[band]
            env[k] = e - e.mean()
        d = env['b'] - env['a']
        pos = float(np.dot(env['m'] - env['a'], d) / np.dot(d, d))
        self.assertTrue(0.2 < pos < 0.8, pos)                      # measured 0.40
        la, lb, lm = (A.active_level_db(x, 22050) for x in (xa, xb, xm))
        self.assertTrue(min(la, lb) - 1.0 < lm < max(la, lb) + 1.0, (la, lm, lb))

    def test_extreme_blend_clean(self):
        """t = 1.5 (anchored caricature of Mike): goes past Mike in pitch and envelope, without the
        clipping, octave jumps and roughness of the first, frame-pair extrapolation."""
        from voiceforge.ms import analysis as A
        v, rep = M.morph(stock('mary'), stock('mike'), 1.5, extreme=True, return_report=True)
        self.assertTrue(any('anchored on Mike' in n for n in rep.notes), rep.notes)
        xa, xb, xm = self.render(stock('mary')), self.render(stock('mike')), self.render(v)
        self.assertLessEqual(int(np.sum(np.abs(xm) >= 32767)), 2)               # was 112 on 8.9 s
        fb, fm = A.f0_stats(xb, 22050), A.f0_stats(xm, 22050)
        self.assertLess(fm['median'], fb['median'])
        f0 = A.f0_track(xm, 22050)[1]
        f0 = f0[f0 > 0]
        self.assertLess(np.percentile(f0, 90), 1.5 * np.median(f0))              # no octave jumps (p90 was 3.4x the median)
        self.assertGreater(A.hnr_db(xm, 22050), A.hnr_db(xb, 22050) - 1.5)      # measured 7.9 against 8.4
        fr = np.arange(1025) * 22050 / 2048
        band = (fr >= 300) & (fr <= 5000)
        env = {}
        for k, x in (('a', xa), ('b', xb), ('m', xm)):
            e = A.lpc_envelope_db(x, 22050, 20, 2048)[band]
            env[k] = e - e.mean()
        d = env['b'] - env['a']
        pos = float(np.dot(env['m'] - env['a'], d) / np.dot(d, d))
        self.assertGreater(pos, 1.05)                                           # measured 1.27
        self.assertLess(A.active_level_db(xm, 22050), A.active_level_db(xb, 22050) + 0.5)   # never louder


if __name__ == '__main__':
    unittest.main()
