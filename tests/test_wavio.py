"""Tests for voiceforge.wavio."""
import os
import struct
import tempfile
import unittest

import numpy as np

from voiceforge import wavio
from voiceforge.errors import FormatError


def _snr(ref, got):
    e = got - ref
    return 10 * np.log10(np.sum(ref ** 2) / np.sum(e ** 2))


def _riff(chunks):
    body = b''.join(cid + struct.pack('<I', len(b)) + b + (b'\0' if len(b) & 1 else b'') for cid, b in chunks)
    return b'RIFF' + struct.pack('<I', 4 + len(body)) + b'WAVE' + body


class TestReadWrite(unittest.TestCase):
    def setUp(self):
        t = np.arange(2205) / 22050.0
        self.x = 0.6 * np.sin(2 * np.pi * 440 * t)
        self.st = np.stack([self.x, -0.5 * self.x], axis=1)

    def test_formats_round_trip(self):
        tol = {'pcm8': 1 / 128, 'pcm16': 1 / 32768, 'pcm24': 1 / 2 ** 23, 'pcm32': 1 / 2 ** 31,
               'float32': 1e-7, 'float64': 0}
        for sf in wavio.SAMPLE_FORMATS:
            for data in (self.x, self.st):
                blob = wavio.write_wav(None, data, 22050, sf)
                info = wavio.wav_info(blob)
                self.assertEqual((info.rate, info.sample_format, info.frames), (22050, sf, len(self.x)), sf)
                self.assertEqual(info.channels, data.ndim)
                y, rate = wavio.read_wav(blob, mono=False, dtype=np.float64)
                self.assertEqual(rate, 22050)
                self.assertLessEqual(np.max(np.abs(y - data.reshape(len(self.x), -1))), tol[sf] * 0.51 + 1e-12, sf)

    def test_int16_exact(self):
        pcm = (np.arange(-32768, 32768, 7)).astype(np.int16)
        blob = wavio.write_wav(None, pcm, 16000)
        y, rate = wavio.read_wav(blob, dtype=np.int16)
        self.assertEqual(rate, 16000)
        self.assertEqual(y.dtype, np.int16)
        np.testing.assert_array_equal(y, pcm)
        self.assertEqual(blob[44:], pcm.astype('<i2').tobytes())

    def test_file_path_and_mixdown(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, 'a.wav')
            wavio.write_wav(p, self.st, 22050, 'float32')
            y, _ = wavio.read_wav(p)
            self.assertEqual(y.dtype, np.float32)
            np.testing.assert_allclose(y, (self.x - 0.5 * self.x) / 2, atol=1e-6)
            y16, _ = wavio.read_wav(p, dtype=np.int16)
            np.testing.assert_array_equal(y16, wavio.float_to_int16(y.astype(np.float64)))

    def test_float_scale_and_clipping(self):
        y, _ = wavio.read_wav(wavio.write_wav(None, np.array([2.0, -2.0, 0.5]), 8000))
        np.testing.assert_allclose(y, [32767 / 32768, -1.0, 0.5])
        y, _ = wavio.read_wav(wavio.write_wav(None, np.array([16384.0]), 8000, full_scale=32768), dtype=np.int16)
        self.assertEqual(int(y[0]), 16384)
        y, _ = wavio.read_wav(wavio.write_wav(None, np.array([2.0]), 8000, 'float32'))
        self.assertEqual(float(y[0]), 2.0)                   # float files are not clipped

    def test_extensible_and_unknown_chunks(self):
        pcm = np.array([1, -2, 300, -32768], np.int16)
        guid_pcm = struct.pack('<H', 1) + bytes.fromhex('000000001000800000aa00389b71')
        fmt = struct.pack('<HHIIHHHHI', 0xFFFE, 1, 11025, 22050, 2, 16, 22, 16, 4) + guid_pcm
        blob = _riff([(b'LIST', b'abc'), (b'fmt ', fmt), (b'junk', b'12345'), (b'data', pcm.tobytes())])
        y, rate = wavio.read_wav(blob, dtype=np.int16)
        self.assertEqual(rate, 11025)
        np.testing.assert_array_equal(y, pcm)

    def test_oversized_data_chunk_truncated(self):
        pcm = np.array([5, 6, 7], np.int16)
        fmt = struct.pack('<HHIIHH', 1, 1, 8000, 16000, 2, 16)
        blob = bytearray(_riff([(b'fmt ', fmt), (b'data', pcm.tobytes())]))
        struct.pack_into('<I', blob, len(blob) - 6 - 4, 0xFFFFFFFF)
        y, _ = wavio.read_wav(bytes(blob), dtype=np.int16)
        np.testing.assert_array_equal(y, pcm)

    def test_streaming_zero_data_size(self):
        """Review: a data size of 0 left by a streaming writer gave an empty signal."""
        pcm = (np.arange(-500, 500) * 30).astype(np.int16)
        fmt = struct.pack('<HHIIHH', 1, 1, 22050, 44100, 2, 16)
        head = _riff([(b'fmt ', fmt)])
        blob = head + b'data' + struct.pack('<I', 0) + pcm.tobytes()
        y, rate = wavio.read_wav(blob, dtype=np.int16)
        self.assertEqual(rate, 22050)
        np.testing.assert_array_equal(y, pcm)
        # a genuinely empty data chunk followed by another chunk stays empty
        blob = _riff([(b'fmt ', fmt), (b'data', b''), (b'LIST', b'INFOabcd')])
        y, _ = wavio.read_wav(blob, dtype=np.int16)
        self.assertEqual(len(y), 0)

    def test_errors(self):
        with self.assertRaises(FormatError):
            wavio.read_wav(b'RIFX0000WAVE')
        with self.assertRaises(FormatError):
            wavio.read_wav(_riff([(b'data', b'\0\0')]))
        with self.assertRaises(FormatError):
            wavio.read_wav(_riff([(b'fmt ', struct.pack('<HHIIHH', 2, 1, 8000, 4000, 1, 4)), (b'data', b'\0')]))
        with self.assertRaises(ValueError):
            wavio.write_wav(None, self.x, 22050, 'pcm12')


class TestResample(unittest.TestCase):
    def check(self, f, r_in, r_out, min_snr, n=None):
        n = n or r_in
        x = np.sin(2 * np.pi * f * np.arange(n) / r_in)
        y = wavio.resample(x, r_in, r_out)
        self.assertEqual(len(y), -(-n * r_out // r_in))
        ref = np.sin(2 * np.pi * f * np.arange(len(y)) / r_out)
        m = int(r_out * 0.02)
        self.assertGreater(_snr(ref[m:-m], y[m:-m]), min_snr, (r_in, r_out))

    def test_sine_accuracy(self):
        self.check(1000, 44100, 22050, 90)
        self.check(1000, 44100, 16000, 90)
        self.check(1000, 48000, 22050, 90)
        self.check(440, 8000, 22050, 90)
        self.check(3000, 22050, 11025, 90)
        self.check(1000, 44100, 22051, 85, n=8000)         # large polyphase count (direct kernels)

    def test_alias_rejection(self):
        x = np.sin(2 * np.pi * 15000 * np.arange(44100) / 44100)
        y = wavio.resample(x, 44100, 22050)
        self.assertLess(20 * np.log10(np.sqrt(np.mean(y[500:-500] ** 2)) / np.sqrt(0.5)), -70)

    def test_dc_identity_stereo(self):
        y = wavio.resample(np.ones(3000), 48000, 22050)
        np.testing.assert_allclose(y[200:-200], 1.0, atol=1e-12)
        x = np.random.default_rng(1).standard_normal(500)
        np.testing.assert_array_equal(wavio.resample(x, 22050, 22050), x)
        st = np.stack([x, 2 * x], axis=1)
        ys = wavio.resample(st, 22050, 16000)
        np.testing.assert_allclose(ys[:, 1], 2 * ys[:, 0])
        self.assertEqual(len(wavio.resample(np.zeros(0), 8000, 16000)), 0)
        with self.assertRaises(ValueError):
            wavio.resample(x, 22050.5, 16000)


class TestLevels(unittest.TestCase):
    def test_helpers(self):
        x = np.array([0.0, 0.25, -0.5, 0.1])
        np.testing.assert_allclose(np.max(np.abs(wavio.peak_normalize(x, 0.9))), 0.9)
        np.testing.assert_array_equal(wavio.peak_normalize(np.zeros(3)), np.zeros(3))
        s = np.sin(2 * np.pi * 7 * np.arange(10000) / 10000)
        self.assertAlmostEqual(wavio.rms_db(s), 10 * np.log10(0.5), places=2)
        self.assertEqual(wavio.rms_db(np.zeros(4)), float('-inf'))
        y = wavio.rms_normalize(s * 0.01, -20.0, max_peak=None)
        self.assertAlmostEqual(wavio.rms_db(y), -20.0, places=6)
        y = wavio.rms_normalize(s * 0.01, 0.0, max_peak=0.5)
        self.assertAlmostEqual(float(np.max(np.abs(y))), 0.5, places=9)
        np.testing.assert_array_equal(wavio.float_to_int16(np.array([1.0, -1.0, 0.5, 2e-5])), [32767, -32768, 16384, 1])
        np.testing.assert_allclose(wavio.int16_to_float(np.array([-32768, 16384], np.int16)), [-1.0, 0.5])

    def test_trim_silence(self):
        rate = 1000
        x = np.zeros(1000)
        x[300:500] = 0.5
        y = wavio.trim_silence(x, rate, threshold_db=-40, pad_ms=10)
        self.assertEqual(len(y), 200 + 20)
        self.assertEqual(len(wavio.trim_silence(np.zeros(100), rate)), 0)


if __name__ == '__main__':
    unittest.main()
