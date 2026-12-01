"""Tests for voiceforge.ms.analysis (the measuring instruments behind design, encoder and adaptation).

Synthetic signals only (no voice files, no engine): activity detection against a noise floor,
the envelope warp estimator's behaviour when there is nothing to compare, the vectorised LPC,
cepstra and DTW against straightforward reference implementations, zero-frequency-filter epochs,
the noise gate, mel cepstra and join distances."""
import unittest

import numpy as np

from voiceforge.ms import analysis as A

SR = 22050


def buzz(seconds: float, f0: float = 120.0, level: float = 8000.0, seed: int = 0) -> np.ndarray:
    """A crude voiced sound: a pulse train through two resonances (about 700 and 1200 Hz)."""
    n = int(seconds * SR)
    e = np.zeros(n)
    e[::int(SR / f0)] = 1.0
    y = e
    for f, bw in ((700.0, 90.0), (1200.0, 110.0)):
        r = np.exp(-np.pi * bw / SR)
        c1, c2 = 2 * r * np.cos(2 * np.pi * f / SR), -r * r
        out = np.zeros(n)
        for i in range(n):
            out[i] = y[i] + (c1 * out[i - 1] if i >= 1 else 0.0) + (c2 * out[i - 2] if i >= 2 else 0.0)
        y = out
    return y / np.max(np.abs(y)) * level


def resonate(e: np.ndarray, formants=((700.0, 90.0), (1200.0, 110.0), (2500.0, 150.0))) -> np.ndarray:
    y = np.asarray(e, np.float64)
    for f, bw in formants:
        r = np.exp(-np.pi * bw / SR)
        c1, c2 = 2 * r * np.cos(2 * np.pi * f / SR), -r * r
        out = np.zeros(len(y))
        for i in range(len(y)):
            out[i] = y[i] + (c1 * out[i - 1] if i >= 1 else 0.0) + (c2 * out[i - 2] if i >= 2 else 0.0)
        y = out
    return y


class TestActivity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        gap = np.zeros(int(0.3 * SR))
        cls.speech = np.concatenate([buzz(0.8), gap, buzz(0.6, 150.0)])          # 1.4 s active

    def test_clean_signal_unchanged(self):
        self.assertAlmostEqual(A.active_duration(self.speech, SR), 1.4, delta=0.06)
        self.assertEqual(A.active_duration(self.speech, SR), A.active_duration(self.speech, SR, floor_margin_db=None))
        self.assertLess(A.noise_floor_db(self.speech, SR), -80)
        self.assertEqual(A.speech_threshold_db(self.speech, SR), -40.0)

    def test_noise_floor_is_not_speech(self):
        """Room noise 30 dB below the speech and 0.6 s padding: still 1.4 s of speech."""
        rng = np.random.default_rng(1)
        pad = np.zeros(int(0.6 * SR))
        x = np.concatenate([pad, self.speech, pad])
        rms = np.sqrt(np.mean(self.speech[self.speech != 0] ** 2))
        x = x + rng.standard_normal(len(x)) * rms * 10 ** (-30 / 20)
        self.assertAlmostEqual(A.active_duration(x, SR), 1.4, delta=0.1)
        self.assertGreater(A.active_duration(x, SR, floor_margin_db=None), 2.4)   # the old rule counts the noise
        fl = A.noise_floor_db(x, SR)
        self.assertTrue(-45 < fl < -25, fl)
        thr = A.speech_threshold_db(x, SR)
        self.assertAlmostEqual(thr, fl + 10.0, delta=1e-9)
        self.assertLessEqual(A.speech_threshold_db(np.random.default_rng(2).standard_normal(SR), SR), -20.0)


class TestWarpFactor(unittest.TestCase):
    def test_nothing_to_compare_gives_one(self):
        """Silence or noise has no voiced frames: 1.0, not the search bound (it returned 0.7)."""
        rng = np.random.default_rng(0)
        noise = rng.standard_normal(SR) * 1000
        silence = np.zeros(SR)
        v = buzz(1.0)
        for a, b in ((noise, noise), (silence, silence), (v, silence), (silence, v)):
            self.assertEqual(A.envelope_warp_factor(a, b, SR, lo=0.7, hi=1.5), 1.0)

    def test_voiced_identity(self):
        v = buzz(1.0)
        self.assertAlmostEqual(A.envelope_warp_factor(v, v, SR, lo=0.7, hi=1.5), 1.0, delta=0.01)


class TestVectorised(unittest.TestCase):
    """The batched implementations agree with the plain frame-by-frame ones."""

    def test_lpc_batch_equals_lpc(self):
        rng = np.random.default_rng(4)
        F = np.cumsum(rng.standard_normal((12, 551)), axis=1) + rng.standard_normal((12, 551)) * 3
        F[3] = 0.0                                                  # a silent row
        a, g = A.lpc_batch(F, 20)
        for i, f in enumerate(F):
            ar, gr = A.lpc(f, 20)
            np.testing.assert_allclose(a[i], ar, rtol=1e-9, atol=1e-12)
            self.assertAlmostEqual(g[i], gr, delta=1e-9 * max(1.0, abs(gr)))

    def test_cepstra_matches_recursion(self):
        rng = np.random.default_rng(5)
        x = np.cumsum(rng.standard_normal(SR // 2)) * 20 + rng.standard_normal(SR // 2) * 100
        got = A.cepstra(x, SR, n=12)
        y = np.append(x[0], x[1:] - 0.97 * x[:-1])
        F = A.frames(y, int(0.025 * SR), int(0.01 * SR))
        ref = np.zeros((len(F), 13))
        for i, f in enumerate(F):
            a, g = A.lpc(f, 20)
            c = np.zeros(13)
            for m in range(1, 13):
                acc = -a[m]
                for k in range(1, m):
                    acc -= (k / m) * c[k] * a[m - k]
                c[m] = acc
            ref[i, :12] = c[1:]
            ref[i, 12] = 0.5 * np.log(g * len(f) + 1e-3)
        np.testing.assert_allclose(got, ref, rtol=1e-7, atol=1e-9)

    def test_dtw_is_optimal(self):
        """The row-vectorised DTW finds a path of minimal total cost (brute-force recursion), with
        and without a band, and only takes unit steps."""
        rng = np.random.default_rng(6)
        for n, m, band in ((30, 26, None), (40, 40, 8), (60, 45, 5), (25, 50, None)):
            a, b = rng.standard_normal((n, 3)), rng.standard_normal((m, 3))
            C = np.sqrt(((a[:, None, :] - b[None]) ** 2).sum(-1))
            if band is not None:
                ii = np.arange(n)[:, None] * (m / n)
                C = np.where(np.abs(ii - np.arange(m)[None]) > band, np.inf, C)
            D = np.full((n + 1, m + 1), np.inf)
            D[0, 0] = 0
            for i in range(1, n + 1):
                for j in range(1, m + 1):
                    D[i, j] = C[i - 1, j - 1] + min(D[i - 1, j - 1], D[i - 1, j], D[i, j - 1])
            path, _ = A.dtw(a, b, band=band)
            self.assertEqual(tuple(path[0]), (0, 0))
            self.assertEqual(tuple(path[-1]), (n - 1, m - 1))
            steps = {tuple(s) for s in np.diff(path, axis=0).tolist()}
            self.assertTrue(steps <= {(1, 0), (0, 1), (1, 1)}, steps)
            self.assertAlmostEqual(float(C[path[:, 0], path[:, 1]].sum()), float(D[n, m]), places=9)

    def test_dtw_penalty_prefers_the_diagonal(self):
        rng = np.random.default_rng(7)
        a = rng.standard_normal((80, 4)) * 0.01                    # two nearly constant signals
        b = rng.standard_normal((80, 4)) * 0.01
        p0, _ = A.dtw(a, b)
        p1, _ = A.dtw(a, b, penalty=0.5)
        diag = lambda p: int(np.sum(np.all(np.diff(p, axis=0) == 1, axis=1)))
        self.assertGreaterEqual(diag(p1), diag(p0))
        self.assertEqual(diag(p1), 79)

    def test_f0_cache_returns_copies(self):
        x = buzz(0.5)
        t1, f1 = A.f0_track(x, SR)
        f1[:] = -1.0
        t2, f2 = A.f0_track(x, SR)
        self.assertFalse(np.any(f2 < 0))
        self.assertGreater(np.median(f2[f2 > 0]), 110)


class TestZFF(unittest.TestCase):
    def setUp(self):
        n = SR
        e = np.zeros(n)
        self.pos = []
        p = 1000.0
        while p < n - 1000:                       # 120 Hz with a slow +-20 Hz drift
            self.pos.append(int(p))
            p += SR / (120 + 20 * np.sin(p / 3000))
        e[self.pos] = 1.0
        y = resonate(e)
        self.y = y / np.abs(y).max() * 10000

    def check(self, z):
        ep = z['epochs']
        d = np.array([ep[np.argmin(np.abs(ep - q))] - q for q in self.pos[2:-2]])
        self.assertLessEqual(int(np.max(np.abs(d - np.median(d)))), 2, d)       # one consistent offset
        self.assertLessEqual(abs(np.median(d)), 6)

    def test_epochs_both_polarities(self):
        self.check(A.zff_epochs(self.y, SR))
        z = A.zff_epochs(-self.y, SR)
        self.check(z)
        self.assertEqual(z['polarity'], -A.zff_epochs(self.y, SR)['polarity'])

    def test_silence_has_no_epochs(self):
        z = A.zff_epochs(np.zeros(SR), SR)
        self.assertEqual(len(z['epochs']), 0)
        self.assertEqual(len(A.zff_signal(np.zeros(3), SR)), 3)


class TestNoiseGate(unittest.TestCase):
    def test_clean_signal_passes_unchanged(self):
        x = np.concatenate([np.zeros(SR // 2), buzz(0.6), np.zeros(SR // 2)])
        y, info = A.noise_gate(x, SR)
        self.assertFalse(info['applied'])
        np.testing.assert_array_equal(y, x)

    def test_noise_reduced_speech_kept(self):
        rng = np.random.default_rng(8)
        sp = buzz(0.8)
        pad = int(0.5 * SR)
        x = np.concatenate([np.zeros(pad), sp, np.zeros(pad)])
        noise = rng.standard_normal(len(x)) * np.sqrt(np.mean(sp ** 2)) * 10 ** (-30 / 20)
        y, info = A.noise_gate(x + noise, SR, reduction_db=12.0)
        self.assertTrue(info['applied'])
        self.assertEqual(len(y), len(x))
        quiet_in = np.mean((x + noise)[:pad - 2048] ** 2)
        quiet_out = np.mean(y[:pad - 2048] ** 2)
        self.assertLess(10 * np.log10(quiet_out / quiet_in), -8.0)              # the noise went down
        mid = slice(pad + 4096, pad + len(sp) - 4096)
        self.assertLess(abs(10 * np.log10(np.mean(y[mid] ** 2) / np.mean((x + noise)[mid] ** 2))), 1.0)


class TestFeatures(unittest.TestCase):
    def test_mfcc_shape_and_normalisation(self):
        x = buzz(0.5)
        C = A.mfcc(x, SR, n=13)
        self.assertEqual(C.shape[1], 26)
        np.testing.assert_allclose(C.mean(0), 0.0, atol=1e-9)
        self.assertEqual(A.mfcc(x, SR, deltas=False, cmvn=False).shape[1], 13)

    def test_join_distances(self):
        x = buzz(1.0)
        y = x.copy()
        b = SR // 2
        y[b:] *= 0.1                                                             # a 20 dB step
        d_x = A.join_distances(x, SR, [b])
        d_y = A.join_distances(y, SR, [b])
        self.assertLess(d_x[0, 0], 1.0)
        self.assertAlmostEqual(d_y[0, 0], 20.0, delta=1.0)
        self.assertTrue(np.all(np.isnan(A.join_distances(x, SR, [10]))))          # too close to the edge


if __name__ == '__main__':
    unittest.main()
