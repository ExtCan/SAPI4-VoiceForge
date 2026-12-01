"""Tests for voiceforge.ms.synth: the bit-exact msttssyn.dll back end.

* SHA-1 digests recorded while the research prototype matched the DLL's own routines bit for bit
  (oracle harness ``dspprobe.exe``, 131/131 checks): IFFT, LSF->LPC, period mapping, noise tables,
  unit decoder (normal + whisper) on 45 units, random prosody scripts, edge cases, FIR, IIR, the
  seven reverb presets (+ type-6 taps) and the four rate converters. The inputs are regenerated
  here with the same random streams, so the package port is checked against those digests.
* The real engine (``sapi4render --dump-segments``): CFG variants including the reverb preset 7
  delay jitter re-render to the engine's PCM exactly (skipped with VOICEFORGE_FAST=1 or without the
  engine). The big hybrid==engine matrix lives in tests/test_ms_pipeline.py.

Run: ``py -X utf8 -m unittest tests.test_ms_synth -v``
"""
import hashlib
import math
import os
import random
import struct
import sys
import unittest

import numpy as np

from voiceforge.ms import synth as S

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
VOICE_KEYS = (('sam', 'sam.vce'), ('mary', 'female.vce'), ('mike', 'male.vce'))

# digests from research/ms_dsp/golden.json (recorded from the bit-exact oracle run)
GOLDEN = {
    'female.vce decode unit 1 flags 0': '80a9816788a25db12d4009a65a8696ebdae8647f',
    'female.vce decode unit 1 flags 1': 'bba7cb0c1c905b44f227c2a4e1f87ab237249b5b',
    'female.vce decode unit 1491 flags 0': '4bb875286aa615fc60179f0be139d8b35f64dd7c',
    'female.vce decode unit 1491 flags 1': '08f4845852bc2d07c77d2cf4b37444e2cafbf436',
    'female.vce decode unit 1526 flags 0': '9a21085c65010ee0ab948b4b60fc7c25377295ac',
    'female.vce decode unit 1526 flags 1': 'c6c15a905f6327b76108161ce8edd33577dcd6ca',
    'female.vce decode unit 2 flags 0': '03a357af2203cce18f1d1fc4b9eef5a301e67d8f',
    'female.vce decode unit 2 flags 1': '076c87c7f7da01e5078badd5f9c3a210b09171e9',
    'female.vce decode unit 2127 flags 0': '6f5e6e93680075558818fe9188f418034da42650',
    'female.vce decode unit 2127 flags 1': '1f2918f14891d3ecaa4d754cd9050701a715eacd',
    'female.vce decode unit 2170 flags 0': '3ce1c73758da695eb4264049e0aa9d455eade64b',
    'female.vce decode unit 2170 flags 1': '3e44c5f81770a63013918d1e59b21d83d6b375ad',
    'female.vce decode unit 2276 flags 0': 'c68e537251cb9638f4188bb4fdd1036f08fc4549',
    'female.vce decode unit 2276 flags 1': '111ec17441687feb2170d53ccf0586d44b0821ec',
    'female.vce decode unit 2311 flags 0': '07bf25f8f11d2a4f708f5fbb98170810e71887c7',
    'female.vce decode unit 2311 flags 1': 'ca325f8bd1190efb050279dd112e8bd5fc3ad615',
    'female.vce decode unit 2387 flags 0': '56f8bb7beeb22708a3d4de9ab2824c2fbbf1ece3',
    'female.vce decode unit 2387 flags 1': '69d35acb81ef186676fbac2ffed0ec924cb47562',
    'female.vce decode unit 259 flags 0': '298a5635ddfaf3fe372fc2ee08c63364fb6f0793',
    'female.vce decode unit 259 flags 1': '298a5635ddfaf3fe372fc2ee08c63364fb6f0793',
    'female.vce decode unit 261 flags 0': '57d0c709eedc7deaac588004d66ad39dcc3fd471',
    'female.vce decode unit 261 flags 1': 'e1eb2787a4ba8cbb8c464e967174b9e8f627d455',
    'female.vce decode unit 2653 flags 0': '8d8e5d757554607a4a32af6117d10dd87af3eb55',
    'female.vce decode unit 2653 flags 1': '9d513bc1a071916f843e6b3535b846d18e6de1c5',
    'female.vce decode unit 2938 flags 0': '26342d0153051fd0c14a79dcf3133e1bfe36d888',
    'female.vce decode unit 2938 flags 1': '636ffc630c108d6450286115dd61f453e1efa521',
    'female.vce decode unit 3212 flags 0': '7b162ac87b9e07495a3c4294de8e12aaa2aec935',
    'female.vce decode unit 3212 flags 1': '64cb26309aa69b66f109e92de923745cbc03da3a',
    'female.vce decode unit 3332 flags 0': 'e0caf8df39faffbe1e1c0e8829e837482e622824',
    'female.vce decode unit 3332 flags 1': 'fe7111cd960b89abf7fc92bc9270f79ba2c1a09c',
    'female.vce noise table (MSVCRT rand + Box-Muller)': '3ddd087a0b210133841d4c7e4be8db44bbe81522',
    'female.vce synth edge cases': '1fc4a2277c2431e2801ab49d44e833dcf63c373f',
    'female.vce synth script 0 (25 segs, flags 0, 63126 samples)': 'e14295752305fc2511240135a4016257f7ebbddc',
    'female.vce synth script 1 (25 segs, flags 1, 61091 samples)': '9c2e0d4e4388f00991d7e988c3d9fc358c2b2324',
    'female.vce synth script 2 (25 segs, flags 0, 59175 samples)': '923537a925a748a8fe37067f32ec7bace73f0403',
    'fir post filter': '556ec07cace3a99cb390cde2204d3ce0271c1485',
    'ifft_512_random': 'f2bcf18010f724805c4e250f16913286a1b367bb',
    'iir post filter': '53b6fe0d933479a0fa5521973e1545dac054dc3c',
    'lsf_to_lpc_random': '48f727bd92c5e3a3ac5b178c3125b6e4429dfdca',
    'male.vce decode unit 1 flags 0': '4cd84894b260d349bfbae7f86c1a74fba561467c',
    'male.vce decode unit 1 flags 1': '9b553856d80ff2e3522f38ce798f19c4a6eec716',
    'male.vce decode unit 1272 flags 0': 'f3ef86525e956c99b281fa62d0c2132e97c8dab1',
    'male.vce decode unit 1272 flags 1': '5ee73655005f1383726ae3125ae3a3702b5398aa',
    'male.vce decode unit 1702 flags 0': '9c6c28aebea9c21738153c3b8f2242c71b440588',
    'male.vce decode unit 1702 flags 1': '5793cade3097f5adcb41f3a5817b5dad697cc80e',
    'male.vce decode unit 1893 flags 0': '8fe78259b26ba3fb5b238b8feb1d65e8604b4fd9',
    'male.vce decode unit 1893 flags 1': '72e7fc74b81f6906f1e34137d89fded369c75578',
    'male.vce decode unit 2 flags 0': '9c1c0a12c9c868dd7aebfac3c322dd41850b6c06',
    'male.vce decode unit 2 flags 1': 'a4c27acadc00729ac835701a3cacf592b1da6107',
    'male.vce decode unit 2163 flags 0': '4909b190c26627acb00f09a88c1a0dbedffdbf8b',
    'male.vce decode unit 2163 flags 1': '5e7498f4924f9f8831d54496282d161463989460',
    'male.vce decode unit 2213 flags 0': '08325f1bdb7884a1448a9c3f91e35de00c8aa54c',
    'male.vce decode unit 2213 flags 1': '7a43ce7c6f616b7af24605938ff1cd58e965a305',
    'male.vce decode unit 223 flags 0': 'c94e95202b5cbca5c7c1db0f3816e456eac9123e',
    'male.vce decode unit 223 flags 1': '5089ef5a44251cab61b4c4c12bd30d2ae784c724',
    'male.vce decode unit 2301 flags 0': '3c070e2d54eff0e062bba3e0a526e284f20c446c',
    'male.vce decode unit 2301 flags 1': '0579cff1a4e8b1df0b5b3f0f1c15a7f4ec18d761',
    'male.vce decode unit 2433 flags 0': '0a03b758d91c4d39df815461d3bea658c188a8c6',
    'male.vce decode unit 2433 flags 1': '32f895f33e76d61851009a71826462c55b684e83',
    'male.vce decode unit 2926 flags 0': '6ba4cc04a082fa0effee733581587b6b55199dad',
    'male.vce decode unit 2926 flags 1': 'c76447fcdb7dc11d04e5720b03fe1ebebff1fa4c',
    'male.vce decode unit 3254 flags 0': '1c9ba73236a348722c1f98026e97663851b51624',
    'male.vce decode unit 3254 flags 1': '9af33441825924327b607ab092d97a011f67cb1e',
    'male.vce decode unit 3332 flags 0': '443879c60bfcaa8f0027fa3a5e671fd71c8ad170',
    'male.vce decode unit 3332 flags 1': '4605544275a7af0e60b0382848f19e18f5e07320',
    'male.vce decode unit 418 flags 0': 'c451e7b7b5af77b75d1ec6cec91aee45eb455b47',
    'male.vce decode unit 418 flags 1': 'b9363457ea4b47639ea883ea6d09deb84ef0cb68',
    'male.vce decode unit 784 flags 0': 'b1c1c7fd46bb438b6e45b4abb6556894b122d061',
    'male.vce decode unit 784 flags 1': '93ba35b30a89c55160446e91832cc8370eee2e3c',
    'male.vce noise table (MSVCRT rand + Box-Muller)': '3ddd087a0b210133841d4c7e4be8db44bbe81522',
    'male.vce synth edge cases': '891af5b8b81fe22deb2a91b87e9aff07e7661c11',
    'male.vce synth script 0 (25 segs, flags 0, 61013 samples)': 'bc3b0b9a458edfb2ad5ccb8853c9a1eef422daef',
    'male.vce synth script 1 (25 segs, flags 1, 71202 samples)': '5713d43e06115895a523b5f8bbbb491b7d5a3d03',
    'male.vce synth script 2 (25 segs, flags 0, 64773 samples)': '2ec5a979d3cb4bc28815677405919637075a6a6d',
    'map_period_200_to_260': '39f073f87a37c093f18434986b618127e6331415',
    'map_period_300_to_151': '6bbb77b5ec8d9428bdcca77b6d74dcc57147d957',
    'map_period_450_to_230': '2ffe375bec0bdfef714160c49347490363ec0656',
    'map_period_60_to_31': 'd0e32ff9581b3825948289cdd3a529b9ca1a00c1',
    'map_period_97_to_194': 'ebadd1e534d8f6ea16466b289938fb3dc3d4f6cc',
    'resampler 11025->8000': '5c69dabbc937ef7e499e67e7e920b79ba5b87033',
    'resampler 22050->16000': '5c69dabbc937ef7e499e67e7e920b79ba5b87033',
    'resampler 22050->8000': '380c722174801d49e32098086b422777492370c6',
    'resampler 8000->11025': 'e19222706ff1b036820efca261bab5a0dbee2552',
    'reverb preset 1': '633705bf8b9c53caf1635bed07cb3d0d79d60ec7',
    'reverb preset 2': 'f754ace6c4293b7ac28766fb07f15b59c51d2387',
    'reverb preset 3': '5fa0337f19b3af9d5e9bd488468e47e89f0a6672',
    'reverb preset 3 + CFG type-6 taps': 'fe094e2b7e43cb4a87df087f5c7c67a35f205465',
    'reverb preset 4': '1a9d26fe4bb596dfc8bdb96090a6999c505c5083',
    'reverb preset 5': 'deff0c3296956000e9b443f3695b2870bf5cc1ad',
    'reverb preset 6': '62d28220a921b22015b6df14e5dff3c5f0ba4876',
    'reverb preset 6 + CFG type-6 taps': '3c2672d0c09036999cce5ac43a425b7f8ef65bc1',
    'reverb preset 7': '2b8b7ffc332bd125b7ec9aa52927ad7d46a29015',
    'sam.vce decode unit 1 flags 0': '88279d64d5ef53e794ca346f641bb11d0806ae27',
    'sam.vce decode unit 1 flags 1': 'b4526132d52ca5abab6891b5215af785b8b8cc08',
    'sam.vce decode unit 144 flags 0': '61b369525691a6faf8ede7d0f419daa362318aa8',
    'sam.vce decode unit 144 flags 1': '5d0c7d878bad8e94c0f99feb665114724e26808a',
    'sam.vce decode unit 1806 flags 0': '8b42ee5e803f36397bc5879b84c5b4dfff625edd',
    'sam.vce decode unit 1806 flags 1': '0ad855c46eb19471af4f85ada8135986bdf13c03',
    'sam.vce decode unit 2 flags 0': 'ce610d0eae5c92dfa5a43b05787c198b68567280',
    'sam.vce decode unit 2 flags 1': 'eaf719b5a7a952823604fe97a0a65f5fb9648a92',
    'sam.vce decode unit 2385 flags 0': '3fc147382c94b62e7c8e50e4652a675e888f834b',
    'sam.vce decode unit 2385 flags 1': '0f1c8ddb07089e053f9421533e50fe32976c1645',
    'sam.vce decode unit 2751 flags 0': 'b16d30137349a8ac968cab9a3ae919935f74edb4',
    'sam.vce decode unit 2751 flags 1': '9f6899c6b78063b65c97e755fe7826d224dbac1b',
    'sam.vce decode unit 2839 flags 0': 'e08245a07829d415b818ade4e26f09d0ae4b64fa',
    'sam.vce decode unit 2839 flags 1': 'd75469b5846fb71ac704cdbdf49e2492b4d65d41',
    'sam.vce decode unit 31 flags 0': 'e4542ab0b939c6fb5a00edf978af805ea933dbc4',
    'sam.vce decode unit 31 flags 1': '5ce5afb4c566574d40debc140d79c636dbbfeb90',
    'sam.vce decode unit 3188 flags 0': 'cc2377748071f5ff337695796bfba4ff691dc6d9',
    'sam.vce decode unit 3188 flags 1': '77c41f1168ea5ee7f2b1b2a330b5deed4e897823',
    'sam.vce decode unit 3306 flags 0': '101fde60dd70d39c747d6bf086f1d88b2ed21cd6',
    'sam.vce decode unit 3306 flags 1': '1f232065dba8c0307ddfd0968f016918a8c6bf6c',
    'sam.vce decode unit 3364 flags 0': 'e95fed32a3812ae236cf817f886306009281ecba',
    'sam.vce decode unit 3364 flags 1': '2416aa89abd22f5d540c16f2eab6697a957c1cc6',
    'sam.vce decode unit 344 flags 0': 'bdcd5cd015d226a7c0f2b46e404fa80fa0aef339',
    'sam.vce decode unit 344 flags 1': '59582069371b012f75dc67db7e8dceea87bbb647',
    'sam.vce decode unit 372 flags 0': '570ccec955ec24240f24f5c4c7e94db0c598cfe9',
    'sam.vce decode unit 372 flags 1': '41ff303de9974c669559c358edb30818bc96e012',
    'sam.vce decode unit 404 flags 0': 'b4cb5294515aad1d62aa9b2fc47c2a381fd46551',
    'sam.vce decode unit 404 flags 1': 'b4cb5294515aad1d62aa9b2fc47c2a381fd46551',
    'sam.vce decode unit 479 flags 0': '0306b0321056367ee039bbf3b9ffce94a4a3cd07',
    'sam.vce decode unit 479 flags 1': '3ce51972f6e41af2ec3012ed119c8e2deb7f214d',
    'sam.vce noise table (MSVCRT rand + Box-Muller)': '3ddd087a0b210133841d4c7e4be8db44bbe81522',
    'sam.vce synth edge cases': 'ddf473acd250fe60a06680e16ebf7ad22546c6d0',
    'sam.vce synth script 0 (25 segs, flags 0, 60329 samples)': '37c2a5a2a4d1c2e74e675129a99edcf43c4464e5',
    'sam.vce synth script 1 (25 segs, flags 1, 70568 samples)': '9cbe2c77bba68894ae0218b63913a46fe07b1705',
    'sam.vce synth script 2 (25 segs, flags 0, 60625 samples)': '07f5aa65725c1b4c7eb3a97474b64a592aa611dd',
}


def sha1(a) -> str:
    return hashlib.sha1(np.ascontiguousarray(a).tobytes()).hexdigest()


_VOICES = {}


def stock(name):
    if name not in _VOICES:
        try:
            from voiceforge.ms import MSVoice
            _VOICES[name] = MSVoice.stock(name)
        except Exception as e:       # pack missing
            raise unittest.SkipTest('stock voice %s not available: %s' % (name, e))
    return _VOICES[name]


def engine_available() -> bool:
    if FAST or sys.platform != 'win32':
        return False
    try:
        from voiceforge.engines import sapi4
        return sapi4.available()
    except Exception:
        return False


def random_script(inv, rng, nseg):
    """The research self-test's random prosody script generator (same random stream)."""
    segs = []
    for _ in range(nseg):
        if rng.random() < 0.12:
            segs.append(S.Segment(0, round(rng.uniform(0.01, 0.12), 4), [], [], []))
            continue
        u = rng.randrange(1, inv.n_units)
        tot = float(np.abs(np.asarray(inv.units[u].period)).sum())
        dur = round(tot / inv.sample_rate * rng.uniform(0.5, 2.0), 4)
        k = rng.randrange(2, 6)
        ts = sorted([0.0, 1.0] + [round(rng.random(), 3) for _ in range(k - 2)])
        f0s = [rng.randrange(50, 330) for _ in range(k)]
        am = [round(rng.uniform(0.2, 2.0), 3) for _ in range(k)]
        segs.append(S.Segment(u, dur, ts, f0s, am))
    return segs


EDGE = [S.Segment(5, 0.15, [0.0, 0.5, 0.5, 1.0], [120, 140, 90, 100], [1.0] * 4),
        S.Segment(7, 0.02, [0.0, 1.0], [40, 40], [1.0, 1.0]),
        S.Segment(0, 0.03, [], [], []),
        S.Segment(9, 0.4, [0.0, 1.0], [400, 30], [1.0, 1.0]),
        S.Segment(11, 0.6, [0.0, 0.5, 1.0], [100, 100, 100], [0.0, 3.0, 0.0])]


class TestPrimitives(unittest.TestCase):
    """IFFT, LSF->LPC and the period cross-fade against the oracle digests."""

    def test_primitives_golden(self):
        nprng = np.random.default_rng(7)
        X = (nprng.standard_normal((20, 512)) * nprng.uniform(0.01, 3000, (20, 1))).astype(np.float32)
        self.assertEqual(sha1(S.irvfft(X)), GOLDEN['ifft_512_random'])
        ref = np.fft.irfft(X[:, :257] + 0j, 512)          # sanity: it is an inverse real FFT
        self.assertEqual(S.irvfft(X).shape, (20, 512))
        L = np.sort(nprng.uniform(0.002, 0.49, (40, 20)), axis=1).astype(np.float32)
        L[::5] = L[::5][:, ::-1]
        L[1::7, 3], L[1::7, 4] = L[1::7, 4], L[1::7, 3]
        self.assertEqual(sha1(S.lsf_to_lpc(L)), GOLDEN['lsf_to_lpc_random'])
        fade = S._fade(512)
        for ls, lt in [(200, 260), (300, 151), (97, 97 * 2), (450, 230), (60, 31)]:
            src = (nprng.standard_normal(ls) * 1000).astype(np.float32)
            self.assertEqual(sha1(S.map_period(src, ls, lt, fade)), GOLDEN['map_period_%d_to_%d' % (ls, lt)])
        del ref

    def test_map_period_long_periods(self):
        """Periods of 1024+ samples (F0 < 21.5 Hz): the engine's last step(s) read one float past
        the 512-entry fade table. That used to raise IndexError; the port now uses FADE_PAST_END
        there and otherwise follows the engine's loop step by step."""
        def ref(x, Ls, Lt, fade):                       # ms-dsp.md 6.4, one step at a time
            n = len(fade)
            tab = [float(v) for v in fade] + [S.FADE_PAST_END]
            y = np.zeros(Lt, np.float32)
            y[0] = x[0]
            m, p = min(Ls, Lt), 0.5
            for k in range(1, m):
                p += n / m
                w = tab[S.ftol(p)]
                y[k] = np.float32(float(x[k]) * w + float(y[k]))
                y[Lt - k] = np.float32(w * float(x[Ls - k]) + float(y[Lt - k]))
            return y
        rng = np.random.default_rng(3)
        self.assertEqual(S.FADE_PAST_END, 0.0)
        for n, ls, lt in [(512, 1024, 1030), (512, 1030, 1024), (512, 1700, 2149), (512, 2100, 1500),
                          (512, 2048, 4096), (512, 1023, 2046), (256, 600, 520), (256, 513, 1026)]:
            fade = S._fade(n)
            src = (rng.standard_normal(ls) * 300).astype(np.float32)
            with self.subTest(n=n, Ls=ls, Lt=lt):
                got = S.map_period(src, ls, lt, fade)
                self.assertEqual(got.shape, (lt,))
                self.assertTrue(np.isfinite(got).all())
                self.assertTrue(np.array_equal(got, ref(src, ls, lt, fade)))

    def test_irvfft_matches_numpy(self):
        rng = np.random.default_rng(1)
        spec = rng.standard_normal(512).astype(np.float32)
        spec[0] = spec[256] = 0.0
        x = S.irvfft(spec)
        X = np.zeros(257, complex)
        X[1:256] = spec[1:256] + 1j * spec[511:256:-1]
        self.assertLess(np.abs(x - np.fft.irfft(X, 512)).max(), 1e-5 * np.abs(x).max())

    def test_msvcrt_rand(self):
        r = S.MsvcrtRand(1)
        self.assertEqual([r.rand() for _ in range(5)], [41, 18467, 6334, 26500, 19169])

    def test_f32_ftol(self):
        self.assertEqual(S.ftol(-2.7), -2)
        self.assertEqual(S.ftol(float('nan')), -2 ** 31)
        self.assertEqual(S.ftol(1e300), -2 ** 31)
        self.assertEqual(S.f32(0.1), float(np.float32(0.1)))

    def test_segment_pack_roundtrip(self):
        s = S.Segment(263, 0.0844981, [0.0, 1.0], [97, 101], [1.0294244, 1.2637713], 'HH')
        raw = s.pack()
        self.assertEqual(len(raw), 0x50)
        t = S.Segment.unpack(raw)
        self.assertEqual((t.unit, t.name, t.f0), (263, 'HH', [97, 101]))
        self.assertEqual(t.dur, S.f32(0.0844981))
        self.assertEqual(S.Segment.from_dict(s.to_dict()).to_dict(), s.to_dict())
        with self.assertRaises(Exception):
            S.Segment(1, 0.1, [0, 0.5, 1], [1, 2], [1, 1, 1]).pack()

    def test_to_pcm16(self):
        y = np.array([0.5, 1.5, 2.5, -0.5, 40000.0, -40000.0, np.nan], np.float32)
        self.assertEqual(S.to_pcm16(y).tolist(), [0, 2, 2, 0, 32767, -32768, -32768])


class TestVoicesGolden(unittest.TestCase):
    """Per voice: noise table, decoder, random scripts, edge cases; then the CFG effects and the
    rate converters on Sam's last script (same order and random stream as the oracle run)."""

    @classmethod
    def setUpClass(cls):
        cls.voices = {k: stock(n) for n, k in VOICE_KEYS}

    def test_golden_sequence(self):
        rng = random.Random(1234)
        sig = None
        for name, key in VOICE_KEYS:
            v = self.voices[key]
            inv = v.inventory
            with self.subTest(voice=key, what='noise'):
                self.assertEqual(sha1(S.noise_table(inv.sample_rate, 1)), GOLDEN['%s noise table (MSVCRT rand + Box-Muller)' % key])
            units = [1, 2, inv.n_units - 1] + rng.sample(range(1, inv.n_units), 12)
            for u in units:
                for flags in (0, 1):
                    syn = S.Synthesizer(v)
                    syn.flags = flags
                    d = syn.decode_unit(u)
                    mine = np.concatenate([np.asarray(d.periods, np.float32), d.lpc.ravel(), d.gains, d.exc]).astype(np.float32)
                    with self.subTest(voice=key, unit=u, flags=flags):
                        self.assertEqual(sha1(mine), GOLDEN['%s decode unit %d flags %d' % (key, u, flags)])
            for trial, flags in enumerate((0, 1, 0)):
                segs = random_script(inv, rng, 25)
                syn = S.Synthesizer(v)
                syn.flags = flags
                y = syn.render(segs)
                k = '%s synth script %d (%d segs, flags %d, %d samples)' % (key, trial, len(segs), flags, len(y))
                with self.subTest(voice=key, script=trial):
                    self.assertIn(k, GOLDEN)
                    self.assertEqual(sha1(y), GOLDEN[k])
            if key == 'sam.vce':
                sig = y.copy()
            with self.subTest(voice=key, what='edge cases'):
                self.assertEqual(sha1(S.Synthesizer(v).render(EDGE)), GOLDEN['%s synth edge cases' % key])
        from array import array
        for name, coef in [('fir', [0.25, -0.5, 0.25]), ('iir', [0.3, 0.9, -0.4])]:
            cf = [S.f32(c) for c in coef]
            fn = S._fir if name == 'fir' else S._iir
            with self.subTest(effect=name):
                self.assertEqual(sha1(fn(sig, cf, array('f', [0.0] * len(cf)))), GOLDEN['%s post filter' % name])
        for preset in range(1, 8):
            with self.subTest(reverb=preset):
                self.assertEqual(sha1(S.Reverb(preset).process(sig)), GOLDEN['reverb preset %d' % preset])
        for preset in (3, 6):
            r = S.Reverb(preset)
            r.set_taps([0.5, 0.3, 0.15])
            with self.subTest(reverb=preset, taps=True):
                self.assertEqual(sha1(r.process(sig)), GOLDEN['reverb preset %d + CFG type-6 taps' % preset])
        from voiceforge import paths
        if paths.msttssyn_dll(prefer='extracted') is None:
            self.skipTest('msttssyn.dll not available for the converter tables')
        for kind in ('22050->8000', '11025->8000', '8000->11025', '22050->16000'):
            r = S.Resampler(kind)
            y = np.concatenate([r.process(sig[o:o + 2500]) for o in range(0, len(sig), 2500)])
            with self.subTest(resampler=kind):
                self.assertEqual(sha1(y), GOLDEN['resampler %s' % kind])


class TestSynthesizerAPI(unittest.TestCase):
    def test_render_unit_and_state(self):
        v = stock('sam')
        y = S.render_unit(v, 263)
        self.assertEqual(y.dtype, np.int16)
        self.assertGreater(len(y), 1000)
        y2 = S.render_unit(v, 263, natural=False)
        self.assertGreater(np.abs(y2).max(), 100)
        syn = S.Synthesizer(v)
        a = syn.render_pcm([S.natural_segment(v.inventory, 263)])
        syn.reset()
        b = syn.render_pcm([S.natural_segment(v.inventory, 263)])
        self.assertTrue(np.array_equal(a, b))
        self.assertTrue(np.array_equal(a, y))

    def test_variants(self):
        v = stock('mary')
        syn = S.Synthesizer(v, variant='Mary in Hall')
        self.assertEqual(syn.flags, 8)
        self.assertIsNotNone(syn.reverb)
        syn = S.Synthesizer(v, variant='Female Whisper')
        self.assertEqual(syn.flags, 1 | 2)
        syn = S.Synthesizer(v, variant='RoboSoft Six')
        self.assertTrue(syn.monotone)
        self.assertEqual(syn.reverb.preset, 7)
        syn.set_variant(None)
        self.assertEqual(syn.flags, 0)
        with self.assertRaises(KeyError):
            S.Synthesizer(v, variant='no such variant')

    def test_reverb_preset7_jitter(self):
        """Preset 7 (damp 0.05): after each call obj+0x2c = f32(rand()*2^-12) and the next call's
        delay is ftol(D*f32(1 - damp*r)); other presets ignore it."""
        x = (np.random.default_rng(2).standard_normal(3000) * 3000).astype(np.float32)
        r = S.Reverb(7, rng=S.MsvcrtRand(1))
        a1 = r.process(x)
        self.assertEqual(r.jitter, S.f32(41 * 2.0 ** -12))
        a2 = r.process(x)
        self.assertEqual(r.scale, S.f32(1.0 - S.f32(0.05) * S.f32(41 * 2.0 ** -12)))
        q = S.Reverb(7, rng=S.MsvcrtRand(1))
        q.damp = 0.0
        q.process(x)
        self.assertFalse(np.array_equal(a2, q.process(x)))
        self.assertTrue(np.array_equal(a1, S.Reverb(7).process(x)))

    def test_out_rate(self):
        from voiceforge import paths
        if paths.msttssyn_dll(prefer='extracted') is None:
            self.skipTest('no msttssyn.dll for converter tables')
        v = stock('sam')
        y = S.Synthesizer(v, out_rate=8000).render([S.natural_segment(v.inventory, 263)])
        z = S.Synthesizer(v).render([S.natural_segment(v.inventory, 263)])
        # the converter keeps H = 100 input samples of look-ahead for the next block (ms-dsp 9.3)
        self.assertAlmostEqual(len(y), (len(z) - 100) * 4.0 / 11.0, delta=2)
        with self.assertRaises(ValueError):
            S.Synthesizer(v, out_rate=44100)

    def test_bad_input(self):
        v = stock('sam')
        syn = S.Synthesizer(v)
        with self.assertRaises(Exception):
            syn.render([S.Segment(5, 0.1, [0.0], [100], [1.0])])      # needs 2..5 points
        with self.assertRaises(Exception):
            syn.render([S.Segment(999999, 0.1, [0.0, 1.0], [100, 100], [1.0, 1.0])])
        self.assertEqual(len(syn.render([])), 0)
        with self.assertRaises(TypeError):
            S.Synthesizer(object())

    def test_bad_durations_raise_instead_of_hanging(self):
        # The engine's buffer-retry loop never ends for these; the port must refuse them.
        syn = S.Synthesizer(stock('sam'))
        unit = next(i for i, u in enumerate(stock('sam').inventory.units) if u is not None and i > 0)
        for dur in (-0.1, float('nan'), float('inf'), float('-inf')):
            with self.assertRaises(Exception, msg=repr(dur)):
                syn.render([S.Segment(unit, dur, [0.0, 1.0], [100, 100], [1.0, 1.0])])
        # zero duration is legal (engine renders it) and returns promptly
        y = syn.render([S.Segment(0, 0.0, [0.0, 1.0], [100, 100], [1.0, 1.0]),
                        S.Segment(unit, 0.0, [0.0, 1.0], [100, 100], [1.0, 1.0])])
        self.assertTrue(np.all(np.isfinite(y)))


@unittest.skipUnless(engine_available(), 'original engine not available (or VOICEFORGE_FAST=1)')
class TestAgainstEngine(unittest.TestCase):
    """The engine's dumped segments re-rendered by the port equal the engine's PCM, including the
    RoboSoft One / Six variants whose reverb preset 7 uses the rand()-driven delay jitter."""

    def test_variants_exact(self):
        from voiceforge.engines import sapi4
        from voiceforge import paths
        text = 'Hello, I am a robot. \\Chr="Normal"\\ And now back to normal.'
        for vn, var in (('mike', 'RoboSoft One'), ('mary', 'RoboSoft Six'), ('mary', 'Female Whisper')):
            r = sapi4.render(text, voice=var, voice_file=paths.stock_ms_voice(vn), dump_segments=True)
            mine = S.Synthesizer(stock(vn)).render_engine_dump(r.segments)
            with self.subTest(voice=vn, variant=var):
                self.assertTrue(np.array_equal(mine, r.pcm), 'differs in %d samples' % int(np.sum(mine[:len(r.pcm)] != r.pcm[:len(mine)])))

    def test_very_low_voice(self):
        """A voice two octaves down (stored periods up to ~1900 samples) renders through the port
        exactly like the engine. At the default pitch the samples weighted by the entry past the
        fade table are zero, so the engine's stray read cannot show (with a lower target pitch the
        engine's output differs between runs, see ms-dsp.md 6.4)."""
        from voiceforge.engines import sapi4
        from voiceforge.ms import transform as T
        v = T.apply_design(stock('sam'), T.VoiceDesign(name='VF Low Test', pitch_scale=0.25))
        long_periods = [p for u in v.inventory.units if u is not None for p in u.period if p >= 1024]
        self.assertTrue(long_periods)
        r = sapi4.render_voice_file(v, 'We were away a year ago.', dump_segments=True)
        mine = S.Synthesizer(v).render_engine_dump(r.segments)
        self.assertTrue(np.array_equal(mine, r.pcm), 'differs in %d samples' % int(np.sum(mine[:len(r.pcm)] != r.pcm[:len(mine)])))


if __name__ == '__main__':
    unittest.main()
