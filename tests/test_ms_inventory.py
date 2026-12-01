"""Tests for voiceforge.ms.inventory (Inventory stream model, decoder, writer helpers)."""
import copy
import hashlib
import json
import os
import struct
import tempfile
import unittest

import numpy as np

from voiceforge import cfb, paths
from voiceforge.ms import inventory as I

VOICES = {'sam': 'b029893c71b4', 'mary': 'e707148f4c38', 'mike': '1967d702f0b5'}   # notes ms-inventory 7
REF_NAMES = {'sam': 'sam', 'mary': 'female', 'mike': 'male'}
_CACHE = {}


def stock_stream(v, name='Inventory'):
    key = (v, name)
    if key not in _CACHE:
        try:
            _CACHE[key] = cfb.CompoundFile.open(paths.stock_ms_voice(v)).read(name)
        except (FileNotFoundError, KeyError):
            raise unittest.SkipTest('stock MS voices not found (set VOICEFORGE_PACK)')
    return _CACHE[key]


def errors(msgs):
    return [m for m in msgs if m.startswith('error')]


class TestPeriodCode(unittest.TestCase):
    def test_round_trip(self):
        vals = list(range(-1000, 1001))
        enc = b''.join(I.encode_period(v) for v in vals)
        dec, pos = I.decode_period(enc, 0, len(vals))
        self.assertEqual(dec, vals)
        self.assertEqual(pos, len(enc))

    def test_spec_examples(self):
        for hexs, v in (('7f4f', 206), ('7f7f0b', 265), ('7f7f00', 254), ('8094', -236), ('80a5', -219), ('3c', 60)):
            self.assertEqual(I.decode_period(bytes.fromhex(hexs), 0, 1)[0], [v])
            self.assertEqual(I.encode_period(v).hex(), hexs)


class TestStock(unittest.TestCase):
    def test_round_trip_and_validate(self):
        for v, sha in VOICES.items():
            raw = stock_stream(v)
            self.assertEqual(hashlib.sha1(raw).hexdigest()[:12], sha)
            inv = I.parse(raw)
            self.assertEqual(I.serialize(inv), raw, v)
            self.assertEqual(I.validate(inv), [], v)
            self.assertIsNone(inv.units[0])
            self.assertEqual((inv.sample_rate, inv.lpc_order, inv.fft_size, inv.fft_log2), (22050, 20, 512, 9))
            self.assertEqual([c.dim for c in inv.lsf_cb], [3, 3, 3, 3, 4, 4])
            self.assertEqual([c.dim for c in inv.exc_cb_a], [10, 10, 16, 22, 28, 32, 36, 40, 60, 100, 156])

    def test_summary_numbers(self):
        expect = {'sam': (3365, 36728, 29809, 3196), 'mary': (3333, 58601, 45655, 3669),
                  'mike': (3333, 51308, 41078, 3405)}
        for v, (n, frames, voiced, seta) in expect.items():
            s = I.summary(I.parse(stock_stream(v)))
            self.assertEqual((s['n_units'], s['frames']['total'], s['voiced_frames'], s['set_a_frames']),
                             (n, frames, voiced, seta), v)
            json.dumps(s)

    def test_npz_round_trip(self):
        raw = stock_stream('sam')
        inv = I.parse(raw)
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, 'inv.npz')
            I.to_npz(inv, p)
            self.assertEqual(I.serialize(I.from_npz(p)), raw)
        self.assertEqual(I.serialize(I.from_arrays(I.codebook_arrays(inv), I.unit_arrays(inv))), raw)

    def test_senone_linkage(self):
        """Senone record k describes unit k+1 (mean duration correlates with the unit length)."""
        for v in VOICES:
            inv = I.parse(stock_stream(v))
            sd = stock_stream(v, 'Senone')
            n = struct.unpack_from('<i', sd, 0)[0]
            dur = np.array([struct.unpack_from('<f', sd, 4 + 28 * i + 12)[0] for i in range(n)])
            udur = np.array([inv.unit(i + 1).n_samples * 1000.0 / inv.sample_rate for i in range(n)])
            self.assertGreater(np.corrcoef(dur, udur)[0, 1], 0.9, v)


class TestDecoderAgainstEngine(unittest.TestCase):
    """Replays units decoded by the original msttssyn.dll (Decompiled/reference/ms_inventory)."""

    def test_reference_vectors(self):
        root = paths.pack_root()
        if not root:
            self.skipTest('pack not found')
        for v, ref in REF_NAMES.items():
            p = os.path.join(root, 'Decompiled', 'reference', 'ms_inventory', '%s_unit_decode_vectors.json' % ref)
            if not os.path.isfile(p):
                self.skipTest('reference vectors missing: %s' % p)
            with open(p) as f:
                j = json.load(f)
            raw = stock_stream(v)
            self.assertEqual(hashlib.sha1(raw).hexdigest(), j['inventory_sha1'])
            inv = I.parse(raw)
            noise = I.noise_table(inv.sample_rate)
            np.testing.assert_array_equal(noise[:64], j['noise_table_first64'])
            for rec in j['units']:
                u = inv.unit(rec['unit'])
                self.assertEqual(I.serialize_unit(u, len(inv.exc_cb_b)).hex(), rec['unit_bytes_hex'])
                np.testing.assert_array_equal(u.period.astype(np.float32), np.float32(rec['period']))
                np.testing.assert_array_equal(u.gain, np.float32(rec['gain']))
                lpc = I.unit_lpc(inv, u)
                self.assertLess(float(np.max(np.abs(lpc - np.array(rec['coef'], np.float32)))), 2e-6)
                exc, starts, _ = I.unit_excitation(inv, u, noise, 0)
                ref_exc = np.array(rec['exc'], np.float32)
                self.assertEqual(len(exc), len(ref_exc))
                self.assertLess(float(np.max(np.abs(exc - ref_exc)) / np.max(np.abs(ref_exc))), 1e-5)
                self.assertEqual(int(starts[-1]), u.n_samples)


class TestValidate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inv = I.parse(stock_stream('mike'))

    def broken(self):
        return copy.deepcopy(self.inv)

    def assertError(self, inv, needle):
        errs = errors(I.validate(inv))
        self.assertTrue(any(needle in e for e in errs), (needle, errs[:5]))

    def test_lsf_outside_open_interval(self):
        inv = self.broken()
        inv.lsf_cb[5].data[7, 3] = 0.5
        self.assertError(inv, 'outside the open interval')
        inv = self.broken()
        inv.lsf_cb[0].data[0, 0] = 0.0
        self.assertError(inv, 'outside the open interval')

    def test_lsf_spacing_warning(self):
        inv = self.broken()
        inv.lsf_cb[2].data[4, 1] = inv.lsf_cb[2].data[4, 0] + 1e-4
        msgs = I.validate(inv)
        self.assertFalse(errors(msgs))
        self.assertTrue(any('closer than 1e-3' in m for m in msgs))

    def test_unvoiced_too_long(self):
        inv = self.broken()
        u = next(x for x in inv.units[1:] if np.any(x.period < 0))
        f = int(np.nonzero(u.period < 0)[0][0])
        u.period[f] = -22050
        self.assertError(inv, 'noise table')

    def test_voiced_period_too_long(self):
        """Review: whisper variants read voiced frames from the noise table too."""
        inv = self.broken()
        u = next(x for x in inv.units[1:] if np.any(x.period > 0))
        f = int(np.nonzero(u.period > 0)[0][0])
        u.period[f] = inv.sample_rate
        self.assertError(inv, 'voiced period >= the sample rate')
        u.period[f] = inv.sample_rate - 1
        self.assertFalse(any('sample rate' in e for e in errors(I.validate(inv))))

    def test_too_many_units(self):
        inv = self.broken()
        u = inv.unit(1)
        inv.units = [None] + [u] * I.MAX_UNITS + [u]
        self.assertError(inv, 'signed 16-bit')

    def test_unit_zero_and_empty_units(self):
        inv = self.broken()
        inv.units[0] = inv.unit(1)
        self.assertError(inv, 'unit 0 must be empty')
        inv = self.broken()
        inv.units[5] = None
        self.assertError(inv, 'unit 5 is empty')

    def test_header_constraints(self):
        inv = self.broken()
        inv.fft_size, inv.fft_log2 = 1024, 10
        self.assertError(inv, 'fft_size 1024')
        inv = self.broken()
        inv.fft_log2 = 8
        self.assertError(inv, 'fft_log2')
        inv = self.broken()
        inv.exc_cb_a[0] = I.Codebook(np.zeros((128, 11), np.float32) + 0.1)
        self.assertError(inv, 'odd dim')
        inv = self.broken()
        inv.lpc_order = 18
        self.assertError(inv, 'sum to 20')

    def test_frame_constraints(self):
        inv = self.broken()
        inv.unit(3).period[0] = 0
        self.assertError(inv, 'zero-length frame')
        inv = self.broken()
        u = inv.unit(4)
        f = int(np.nonzero(u.period > 0)[0][0])
        u.exc[f] = u.exc[f][:-1]
        self.assertError(inv, 'excitation codes')
        inv = self.broken()
        inv.exc_cb_a[0] = I.Codebook(inv.exc_cb_a[0].data[:3])
        self.assertError(inv, 'excitation index out of range')


class TestWriterHelpers(unittest.TestCase):
    def test_encoder_baseline(self):
        inv = I.parse(stock_stream('mike'))
        noise = I.noise_table(inv.sample_rate)
        snrs = []
        inv2 = copy.deepcopy(inv)
        for i in (1, 100, 600, 1600):
            u = inv.unit(i)
            y, _, _ = I.synth_unit(inv, u, noise, 0)
            u2 = I.analyze_unit(inv, y, u.period, i)
            y2, _, _ = I.synth_unit(inv, u2, noise, 0)
            snrs.append(10 * np.log10(np.sum(y ** 2) / max(np.sum((y - y2) ** 2), 1e-9)))
            inv2.units[i] = u2
        self.assertGreater(float(np.median(snrs)), 3.0, snrs)
        b2 = I.serialize(inv2)
        self.assertEqual(I.serialize(I.parse(b2)), b2)
        self.assertFalse(errors(I.validate(inv2)))

    def test_lsf_lpc_inverse(self):
        inv = I.parse(stock_stream('mary'))
        lsf = np.sort(I.unit_lsf(inv, inv.unit(50))[0].astype(np.float64))
        back = I.lpc_to_lsf(I.lsf_to_lpc(lsf))
        np.testing.assert_allclose(back, lsf, atol=1e-6)
        q = I.quantize_lsf(inv, lsf)
        self.assertEqual(q.shape, (6,))

    def test_encode_voiced_frame_exact_codebook_vectors(self):
        inv = I.parse(stock_stream('sam'))
        u = next(x for x in inv.units[1:] if x.exc_set(0, len(inv.exc_cb_b)) == 'A')
        _, _, _, spectra = I.unit_excitation(inv, u, return_spectra=True)
        f = 0
        codes, buf, s = I.encode_voiced_frame(inv, spectra[f], None)
        self.assertEqual(s, 'A')
        np.testing.assert_array_equal(codes, u.exc[f])
        np.testing.assert_allclose(buf, spectra[f])

    def test_kmeans_and_training(self):
        rng = np.random.default_rng(3)
        X = np.concatenate([rng.normal(c, 0.01, (50, 2)) for c in (0.1, 0.3, 0.6)])
        C = I.kmeans(X, 3, seed=1)
        self.assertEqual(C.shape, (3, 2))
        np.testing.assert_allclose(np.sort(C[:, 0]), [0.1, 0.3, 0.6], atol=0.01)
        np.testing.assert_array_equal(C, I.kmeans(X, 3, seed=1))
        lsf = np.sort(rng.uniform(0.01, 0.49, (300, 20)), axis=1)
        cbs = I.train_lsf_codebooks(lsf, n=16, iters=5)
        self.assertEqual([c.data.shape for c in cbs], [(16, 3)] * 4 + [(16, 4)] * 2)
        A, B = I.train_exc_codebooks(rng.standard_normal((40, 512)), rng.standard_normal((40, 512)), n=8, iters=3)
        self.assertEqual([c.dim for c in A], [10, 10, 16, 22, 28, 32, 36, 40, 60, 100, 156])
        self.assertEqual(len(B), 13)

    def test_make_unit_and_track(self):
        inv = I.parse(stock_stream('sam'))
        u = inv.unit(2)
        m = I.make_unit(2, list(u.period), u.lsf_idx.tolist(), list(u.gain), [None if e is None else list(e) for e in u.exc])
        self.assertEqual(I.serialize_unit(m, 13), I.serialize_unit(u, 13))
        tr = I.unit_track(inv, u)
        json.dumps(tr)
        self.assertEqual(tr['n_frames'], u.n_frames)


class TestParseErrors(unittest.TestCase):
    def test_truncated(self):
        raw = stock_stream('sam')
        from voiceforge.errors import FormatError
        for cut in (10, 100, len(raw) - 1):
            with self.assertRaises(FormatError):
                I.parse(raw[:cut])


if __name__ == '__main__':
    unittest.main()
