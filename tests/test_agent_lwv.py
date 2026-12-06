"""Tests for voiceforge.agent.lwv (MS Agent LWV lip-sync files).

The format checks need nothing installed. The engine test (real Sam timings) needs Windows, the
SAPI 4 bridge and is skipped with VOICEFORGE_FAST=1.
"""
import os
import struct
import tempfile
import unittest

import numpy as np

from voiceforge import wavio
from voiceforge.agent import lwv
from voiceforge.errors import FormatError, ValidationError

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
SR = 22050


def _tone(n=SR, amp=0.5):
    t = np.arange(n) / SR
    return (amp * np.sin(2 * np.pi * 200 * t) * 32767).astype(np.int16)


def _top_chunks(blob):
    """Top-level chunks the way mmioDescend walks them without a parent (mslwvtts 0x67f733b4)."""
    out, pos = [], 0
    while pos + 8 <= len(blob):
        cid, size = blob[pos:pos + 4], struct.unpack_from('<I', blob, pos + 4)[0]
        kind = blob[pos + 8:pos + 12] if cid in (b'RIFF', b'LIST') else b''
        out.append((cid, kind, pos, size))
        pos += 8 + size + (size & 1)
    return out


class TestLayout(unittest.TestCase):
    def setUp(self):
        self.pcm = _tone()
        self.tl = {'phones': [{'start': 1000, 'end': 5000, 'ipa': 'h'},
                              {'start': 5000, 'end': 9000, 'phone': 'EH1'},
                              {'start': 9000, 'end': 15000, 'ipa': 'tʃ'}],
                   'words': [{'word': 'hello', 'start': 1000}, {'word': 'world', 'start': 9000}]}
        # out_rate=None: these tests check the layout at the audio's own rate (TestAgentRate checks
        # the default, which writes files with words at 16000 Hz)
        self.blob, self.info = lwv.build_lwv(self.pcm, SR, 'hello world', self.tl, out_rate=None)

    def test_riff_then_wpmk_at_top_level(self):
        top = _top_chunks(self.blob)
        self.assertEqual([(c, k) for c, k, _, _ in top], [(b'RIFF', b'WAVE'), (b'LIST', b'WPMK')])
        riff_size = top[0][3]
        # RIFF covers exactly WAVE + fmt + data, so plain WAV readers ignore the marks
        self.assertEqual(riff_size, 4 + (8 + 16) + (8 + 2 * len(self.pcm)))
        self.assertEqual(top[1][2] + 8 + top[1][3], len(self.blob))

    def test_wav_part_reads_as_plain_wav(self):
        x, rate = wavio.read_wav(self.blob, dtype=np.float64)
        self.assertEqual(rate, SR)
        self.assertEqual(len(x), len(self.pcm))
        np.testing.assert_array_equal(wavio.float_to_int16(x), self.pcm)

    def test_sub_lists_and_record_bytes(self):
        top = _top_chunks(self.blob)
        _, _, pos, size = top[1]
        body = self.blob[pos + 12:pos + 8 + size]
        subs = _top_chunks(body)
        self.assertEqual([(c, k) for c, k, _, _ in subs], [(b'LIST', b'WMRK'), (b'LIST', b'PMRK')])
        # first WMRK record: u64 start, u64 end (byte offsets), u32 len, "hello\0"
        w0 = body[subs[0][2] + 12:]
        s, e, n = struct.unpack_from('<QQI', w0, 0)
        self.assertEqual((s, e, n), (2000, 18000, 6))
        self.assertEqual(w0[20:26], b'hello\0')
        # PMRK starts with the silence filler, then 'h' as "0x0068"
        p0 = body[subs[1][2] + 12:]
        s, e, n = struct.unpack_from('<QQI', p0, 0)
        self.assertEqual((s, e, n, p0[20:20 + n]), (0, 2000, 7, b'0x005f\0'))
        s, e, n = struct.unpack_from('<QQI', p0, 20 + n)
        self.assertEqual((s, e), (2000, 10000))

    def test_round_trip(self):
        r = lwv.read_lwv(self.blob)
        self.assertTrue(r.has_marks)
        self.assertEqual(r.rate, SR)
        self.assertEqual(r.text, 'hello world')
        self.assertEqual([(p.start, p.end, p.label) for p in r.phones],
                         [(0, 1000, '0x005f'), (1000, 5000, '0x0068'), (5000, 9000, '0x025b'),
                          (9000, 15000, '0x0074+0x0283'), (15000, SR, '0x005f')])
        self.assertEqual(r.phones[3].codes, (0x74, 0x283))
        self.assertEqual(r.phones[3].ipa, 'tʃ')
        np.testing.assert_array_equal(r.pcm(), self.pcm)
        self.assertEqual(lwv.validate_lwv(r), [])

    def test_write_file_atomic(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'x.lwv')
            info = lwv.write_lwv(p, self.pcm, SR, 'hello world', self.tl, out_rate=None)
            self.assertFalse(os.path.exists(p + '.tmp'))
            with open(p, 'rb') as f:
                self.assertEqual(f.read(), self.blob)
            self.assertEqual(len(info.phones), 5)

    def test_odd_length_audio_is_padded(self):
        blob, _ = lwv.build_lwv(np.zeros(3, np.int16), 8000, None, {'phones': [{'start': 0, 'end': 3, 'ipa': 'a'}]},
                                out_rate=None)
        self.assertEqual(len(blob) % 2, 0)
        self.assertEqual(lwv.read_lwv(blob).frames, 3)


def _band_db(x, sr, lo, hi, ref_lo, ref_hi):
    """Energy in lo..hi Hz relative to ref_lo..ref_hi Hz (dB), Hann-windowed."""
    X = np.abs(np.fft.rfft(np.asarray(x, np.float64) * np.hanning(len(x)))) ** 2
    f = np.fft.rfftfreq(len(x), 1.0 / sr)
    band = X[(f >= lo) & (f < hi)].sum()
    ref = X[(f >= ref_lo) & (f < ref_hi)].sum()
    return 10 * np.log10(band / ref + 1e-30)


class TestAgentRate(unittest.TestCase):
    """Regression for round 4, item 4 ("MS Agent characters always sound bitcrushed").

    MS Agent plays every LWV with word marks through its 16000 Hz player and converts other rates
    with Windows' ACM converter, which filters nothing: Merlin's own TruVoice voice (11025 Hz)
    came out with mirror images 8-11 dB below the speech. The writer now resamples cleanly to the
    rate Agent plays, so Agent converts nothing."""

    def _tones(self, sr, freqs, seconds=1.0, amp=0.3):
        t = np.arange(int(sr * seconds)) / sr
        return (sum(amp * np.sin(2 * np.pi * f * t) for f in freqs) * 32767).astype(np.int16)

    def test_rule(self):
        self.assertEqual(lwv.AGENT_PLAYER_RATES, (16000, 11025, 22050))
        for sr in (8000, 11025, 16000, 22050, 44100, 48000):
            self.assertEqual(lwv.agent_rate(sr, True), 16000, sr)          # files with words
        for sr, want in ((11025, 11025), (16000, 16000), (22050, 22050), (8000, 11025), (12000, 16000),
                         (32000, 22050), (44100, 22050), (48000, 22050)):
            self.assertEqual(lwv.agent_rate(sr, False), want, sr)

    def test_truvoice_rate_with_words_is_written_at_16k_without_images(self):
        sr = 11025
        pcm = self._tones(sr, (1000, 3000))
        n = len(pcm)
        tl = {'phones': [{'start': 1000, 'end': 5000, 'ipa': 'h'}, {'start': 5000, 'end': 9000, 'ipa': 'a'}],
              'words': [{'word': 'ha', 'start': 1000}]}
        blob, info = lwv.build_lwv(pcm, sr, 'ha', tl)
        self.assertEqual(lwv.validate_lwv(blob), [])
        r = lwv.read_lwv(blob)
        self.assertEqual((r.rate, info.rate), (16000, 16000))
        self.assertEqual(struct.unpack_from('<I', r.fmt, 4)[0], 16000)       # nSamplesPerSec
        self.assertEqual(r.frames, -(-n * 16000 // sr))                       # same length in seconds
        # marks move with the audio: same times, still contiguous from 0 to the end
        self.assertEqual([(p.start, p.end) for p in r.phones],
                         [(0, 1451), (1451, 7256), (7256, 13061), (13061, r.frames)])
        self.assertEqual([(w.start, w.end, w.text) for w in r.words], [(1451, 13061, 'ha')])
        # no mirror images of the tones above the source's 5512 Hz Nyquist (Agent's own conversion
        # put them at -8..-11 dB; a clean resampler leaves nothing)
        y = r.pcm()[2000:-2000]
        self.assertLess(_band_db(y, 16000, 5600, 8000, 900, 3100), -60)
        # and the tones themselves are intact
        self.assertGreater(_band_db(y, 16000, 2900, 3100, 900, 1100), -1)

    def test_22050_with_words_is_band_limited_without_aliasing(self):
        sr = 22050
        pcm = self._tones(sr, (2000, 9500))                 # 9500 Hz is above 16 kHz's Nyquist
        _, info = lwv.build_lwv(pcm, sr, 'la', [{'start': 0, 'end': len(pcm), 'ipa': 'a'}])
        self.assertEqual(info.rate, 16000)
        y = info.pcm()[2000:-2000]
        # 9500 Hz must be filtered out, not folded down to 16000 - 9500 = 6500 Hz
        self.assertLess(_band_db(y, 16000, 6300, 6700, 1900, 2100), -60)

    def test_files_without_words_keep_an_agent_rate(self):
        for sr in (11025, 16000, 22050):
            pcm = self._tones(sr, (440,), 0.3)
            _, info = lwv.build_lwv(pcm, sr, None, [{'start': 0, 'end': len(pcm), 'ipa': 'a'}])
            self.assertEqual(info.rate, sr)
            np.testing.assert_array_equal(info.pcm(), pcm)              # untouched
        pcm = self._tones(44100, (440,), 0.3)
        _, info = lwv.build_lwv(pcm, 44100, None, [{'start': 0, 'end': len(pcm), 'ipa': 'a'}])
        self.assertEqual((info.rate, info.frames), (22050, len(pcm) // 2))

    def test_out_rate_option(self):
        pcm = self._tones(22050, (440,), 0.3)
        tl = [{'start': 0, 'end': len(pcm), 'ipa': 'a'}]
        _, keep = lwv.build_lwv(pcm, 22050, 'la', tl, out_rate=None)
        self.assertEqual(keep.rate, 22050)
        np.testing.assert_array_equal(keep.pcm(), pcm)
        _, forced = lwv.build_lwv(pcm, 22050, 'la', tl, out_rate=11025)
        self.assertEqual((forced.rate, forced.phones[-1].end, forced.words[0].end), (11025, forced.frames, forced.frames))
        for bad in ('fast', 1000):
            with self.assertRaises(ValueError):
                lwv.build_lwv(pcm, 22050, 'la', tl, out_rate=bad)

    def test_stereo_integer_input_is_mixed_not_rescaled(self):
        x = np.stack([np.full(100, 1000, np.int16), np.full(100, 3000, np.int16)], axis=1)
        _, info = lwv.build_lwv(x, 16000, None, [{'start': 0, 'end': 100, 'ipa': 'a'}])
        np.testing.assert_array_equal(info.pcm(), np.full(100, 2000, np.int16))


class TestLabelsAndMouths(unittest.TestCase):
    def test_mouth_table_size_and_examples(self):
        self.assertEqual(len(lwv.IPA_MOUTH), 116)          # entries built at AgentDPv.dll 0x67faa24f
        for ch, m in (('b', 0), ('m', 0), ('_', 0), ('i', 1), ('f', 1), ('t', 2), ('ɡ', 2), ('ə', 3),
                      ('ɑ', 3), ('æ', 4), ('h', 4), ('ʃ', 5), ('ɔ', 5), ('u', 6), ('w', 6), ('ʊ', 6)):
            self.assertEqual(lwv.mouth_for_ipa(ch), m, ch)
        self.assertEqual(lwv.MOUTH_NAMES[lwv.mouth_for_ipa('ɔ')], 'medium')

    def test_ipa_codes(self):
        self.assertEqual(lwv.ipa_codes('ˈɑː'), (0x251,))                  # stress/length dropped
        self.assertEqual(lwv.ipa_codes('g'), (0x261,))                     # ASCII g -> IPA ɡ
        self.assertEqual(lwv.ipa_codes('ʧ'), (0x74, 0x283))            # ligature expanded
        self.assertEqual(lwv.ipa_codes(''), (lwv.SILENCE_CODE,))
        with self.assertLogs('voiceforge.agent.lwv', 'WARNING'):
            self.assertEqual(len(lwv.ipa_codes('aeiouaeiou')), lwv.MAX_CODES_PER_PHONE)

    def test_phone_names(self):
        self.assertEqual(lwv.phone_to_ipa('AA1'), 'ɑ')
        self.assertEqual(lwv.phone_to_ipa('ch'), 'tʃ')
        self.assertEqual(lwv.phone_to_ipa('SIL'), '_')
        with self.assertRaises(ValueError):
            lwv.phone_to_ipa('QQQ')

    def test_label_parsing_like_the_player(self):
        self.assertEqual(lwv._parse_label('0x0251'), (0x251,))
        self.assertEqual(lwv._parse_label('593'), (593,))
        self.assertEqual(lwv._parse_label('0x02a4'), (0x64, 0x292))
        self.assertEqual(lwv._parse_label('0x0064+0x0292'), (0x64, 0x292))

    def test_mouth_track(self):
        ph = [lwv.LwvPhone(0, SR // 2, (0x6d,)), lwv.LwvPhone(SR // 2, SR, (0x61, 0x75))]
        tr = lwv.mouth_track(ph, SR, SR)
        self.assertEqual(len(tr), 30)
        self.assertEqual(tr[:15], [0] * 15)
        self.assertEqual(tr[15:22], [4] * 7)      # a = wide4 (first half of the 'a+u' phone)
        self.assertEqual(tr[-7:], [6] * 7)        # u = narrow


class TestTimelines(unittest.TestCase):
    def test_seconds_mouths_and_gaps(self):
        tl = [{'start_s': 0.1, 'end_s': 0.2, 'mouth': 4}, {'start_s': 0.3, 'end_s': 0.4, 'agent_mouth': 6}]
        ph, words = lwv.normalize_timeline(tl, 1000, 500)
        self.assertEqual([(p.start, p.end, p.codes) for p in ph],
                         [(0, 100, (0x5f,)), (100, 200, (ord('a'),)), (200, 300, (0x5f,)),
                          (300, 400, (ord('u'),)), (400, 500, (0x5f,))])
        self.assertEqual(words, [])

    def test_overlap_and_missing_end(self):
        tl = {'phones': [{'start': 0, 'ipa': 'a'}, {'start': 50, 'end': 80, 'ipa': 'i'}, {'start': 70, 'ipa': 'u'}]}
        ph, _ = lwv.normalize_timeline(tl, 1000, 100)
        self.assertEqual([(p.start, p.end) for p in ph], [(0, 50), (50, 70), (70, 100)])

    def test_shared_starts_are_spread(self):
        tl = [{'start': 0, 'end': 0, 'ipa': 'p'}, {'start': 0, 'end': 0, 'ipa': 'i'}, {'start': 90, 'ipa': 'd'}]
        ph, _ = lwv.normalize_timeline(tl, 1000, 120)
        self.assertEqual([(p.start, p.end, p.ipa) for p in ph], [(0, 45, 'p'), (45, 90, 'i'), (90, 120, 'd')])

    def test_word_ends_default(self):
        tl = {'phones': [{'start': 0, 'end': 40, 'ipa': 'a'}, {'start': 60, 'end': 90, 'ipa': 'i'}],
              'words': [{'word': 'one', 'start': 0}, {'text': 'two', 'start_s': 0.06}]}
        _, words = lwv.normalize_timeline(tl, 1000, 100)
        self.assertEqual([(w.start, w.end, w.text) for w in words], [(0, 40, 'one'), (60, 90, 'two')])

    def test_object_timeline(self):
        class T:
            def to_lwv_timeline(self):
                return {'phones': [{'start': 0, 'end': 10, 'ipa': 'o'}], 'words': [{'word': 'oh', 'start': 0}]}
        ph, words = lwv.normalize_timeline(T(), 1000, 10)
        self.assertEqual((ph[0].ipa, words[0].text), ('o', 'oh'))
        with self.assertRaises(TypeError):
            lwv.normalize_timeline(42, 1000, 10)

    def test_words_spread_from_text(self):
        pcm = _tone(SR)
        tl = {'phones': [{'start': 2205, 'end': 19845, 'ipa': 'a'}]}
        _, info = lwv.build_lwv(pcm, SR, 'aa bbbb', tl, out_rate=None)
        self.assertEqual([w.text for w in info.words], ['aa', 'bbbb'])
        self.assertEqual(info.words[0].start, 2205)
        self.assertEqual(info.words[-1].end, 19845)
        self.assertAlmostEqual((info.words[0].end - 2205) / (19845 - 2205), 1 / 3, places=2)

    def test_amplitude_timeline(self):
        pcm = np.concatenate([np.zeros(SR // 2, np.int16), _tone(SR // 2, 0.8)])
        tl = lwv.timeline_from_amplitude(pcm, SR, fps=10)
        mouths = [p['mouth'] for p in tl['phones']]
        self.assertEqual(mouths[:5], [0] * 5)
        self.assertTrue(all(m == 4 for m in mouths[5:]))        # loudest frames: wide4
        blob, info = lwv.build_lwv(pcm, SR, 'hi')                 # no timeline: loudness
        self.assertEqual(lwv.validate_lwv(blob), [])
        self.assertEqual(info.text, 'hi')

    def test_float_and_stereo_input(self):
        x = np.stack([np.full(100, 0.5), np.full(100, -0.5)], axis=1)
        _, info = lwv.build_lwv(x, 8000, None, [{'start': 0, 'end': 100, 'ipa': 'a'}], out_rate=None)
        self.assertTrue(np.all(info.pcm() == 0))
        _, info = lwv.build_lwv(np.full(100, 0.5), 8000, None, [{'start': 0, 'end': 100, 'ipa': 'a'}], out_rate=None)
        self.assertEqual(int(info.pcm()[0]), 16384)

    def test_bad_input(self):
        with self.assertRaises(ValueError):
            lwv.build_lwv(np.zeros(0, np.int16), SR)
        with self.assertRaises(ValueError):
            lwv.build_lwv(np.zeros(10, np.int16), 1000)
        with self.assertRaises(ValueError):
            lwv.normalize_timeline([{'ipa': 'a'}], SR, 10)


class TestValidation(unittest.TestCase):
    def _blob_with_phones(self, recs, frames=1000):
        """Hand-made LWV with raw PMRK records [(start_byte, end_byte, label)]."""
        data = np.zeros(frames, '<i2').tobytes()
        fmt = struct.pack('<HHIIHH', 1, 1, 8000, 16000, 2, 16)
        wave = b'WAVE' + b'fmt ' + struct.pack('<I', 16) + fmt + b'data' + struct.pack('<I', len(data)) + data
        riff = b'RIFF' + struct.pack('<I', len(wave)) + wave
        pm = lwv._records((s, e, l.encode()) for s, e, l in recs)
        return riff + lwv._list(b'WPMK', lwv._list(b'WMRK', b'') + lwv._list(b'PMRK', pm))

    def test_clean(self):
        self.assertEqual(lwv.validate_lwv(self._blob_with_phones([(0, 2000, '0x0061')])), [])

    def test_problems(self):
        probs = lwv.validate_lwv(self._blob_with_phones([(200, 600, '0x0061'), (800, 1200, '0x02a7'),
                                                         (1000, 2400, '0x4e00')]))
        text = ' | '.join(probs)
        for needle in ('not 0', 'gap', 'ligature', 'overlaps', 'ends after', 'U+4E00'):
            self.assertIn(needle, text)
        with self.assertRaises(ValidationError) as cm:
            lwv.check(self._blob_with_phones([(100, 2000, '0x0061')]))
        self.assertTrue(cm.exception.problems)

    def test_plain_wav_and_garbage(self):
        wav = wavio.write_wav(None, _tone(100), SR)
        info = lwv.read_lwv(wav)
        self.assertFalse(info.has_marks)
        self.assertIn('plain WAV', lwv.validate_lwv(wav)[0])
        with self.assertRaises(FormatError):
            lwv.read_lwv(b'not a riff file at all')
        self.assertTrue(lwv.validate_lwv(b'RIFF\x04\x00\x00\x00WAVE')[0].startswith('format'))

    def test_truncated_record(self):
        blob = self._blob_with_phones([(0, 2000, '0x0061')])
        bad = blob[:-3]
        # the LIST sizes now overrun the file: the reader must refuse cleanly, not crash
        try:
            lwv.read_lwv(bad)
        except FormatError:
            pass


def multi_wpmk(pcm, sr, lists):
    """An LWV whose RIFF WAVE is followed by one top-level WPMK list per entry of ``lists``; each
    entry is ``{'words': [...]|None, 'phones': [labels]|None}`` (None = no such sub-list, [] = an
    empty one). Words/phones share the audio evenly. Also used by test_agent_msagent."""
    riff, _ = lwv.build_lwv(pcm, sr, None, [{'start': 0, 'end': len(pcm), 'ipa': 'm'}])
    riff = riff[:8 + struct.unpack_from('<I', riff, 4)[0]]
    n = len(pcm)

    def recs(labels):
        k = len(labels)
        return lwv._records(((n * i // k) * 2, (n * (i + 1) // k) * 2, lab.encode()) for i, lab in enumerate(labels))
    out = riff
    for spec in lists:
        body = b''
        if spec.get('words') is not None:
            body += lwv._list(b'WMRK', recs(spec['words']))
        if spec.get('phones') is not None:
            body += lwv._list(b'PMRK', recs(spec['phones']))
        out += lwv._list(b'WPMK', body)
    return out


MOVING = ['0x%04x' % ord(lwv.MOUTH_IPA[m]) for m in (0, 4, 6, 2, 5, 3, 1, 0)]
STILL = ['0x006d'] * 8


class TestSeveralMarkLists(unittest.TestCase):
    """read_lwv picks the marks the way mslwvtts does (0x67f731b2 loop, confirmed in Agent):
    per kind, the last WPMK list read, stopping at the first list without that kind."""
    def setUp(self):
        self.pcm = _tone(SR // 2)

    def _read(self, lists):
        return lwv.read_lwv(multi_wpmk(self.pcm, SR, lists))

    def test_last_list_wins(self):
        r = self._read([{'words': ['one'], 'phones': STILL}, {'words': ['two'], 'phones': MOVING}])
        self.assertEqual((r.text, r.phones[1].ipa), ('two', 'a'))
        self.assertEqual((r.mark_lists, r.word_list, r.phone_list), (2, 1, 1))
        self.assertEqual(len(set(r.mouth_track())), 7)
        r = self._read([{'words': ['one'], 'phones': MOVING}, {'words': ['two'], 'phones': STILL}])
        self.assertEqual((r.text, set(r.mouth_track())), ('two', {0}))
        self.assertEqual(lwv.validate_lwv(r), [])

    def test_stops_at_first_list_without_the_kind(self):
        # the player keeps list 0's phones: list 1 has none, so list 2 is never read
        r = self._read([{'words': ['one'], 'phones': STILL}, {'words': ['two']}, {'words': ['three'], 'phones': MOVING}])
        self.assertEqual(set(r.mouth_track()), {0})
        self.assertEqual(r.phone_list, 0)
        self.assertEqual((r.text, r.word_list), ('three', 2))       # every list has words
        # an EMPTY sub-list counts as missing too
        r = self._read([{'words': ['one'], 'phones': MOVING}, {'words': [], 'phones': STILL}])
        self.assertEqual((r.text, r.word_list, r.phone_list), ('one', 0, 1))

    def test_first_list_without_phones(self):
        r = self._read([{'words': ['one']}, {'words': ['two'], 'phones': MOVING}])
        self.assertEqual((r.phones, r.phone_list, r.text), ([], None, 'two'))
        probs = lwv.validate_lwv(r)
        self.assertTrue(any('loudness' in p for p in probs), probs)

    def test_first_sub_list_of_a_kind_inside_one_wpmk(self):
        pm1 = lwv._list(b'PMRK', lwv._records([(0, len(self.pcm) * 2, b'0x0061')]))
        pm2 = lwv._list(b'PMRK', lwv._records([(0, len(self.pcm) * 2, b'0x006d')]))
        blob = multi_wpmk(self.pcm, SR, []) + lwv._list(b'WPMK', pm1 + pm2)
        r = lwv.read_lwv(blob)
        self.assertEqual([p.ipa for p in r.phones], ['a'])

    def test_single_list_unchanged(self):
        blob, _ = lwv.build_lwv(self.pcm, SR, 'hi there', [{'start': 0, 'end': 100, 'ipa': 'a'}])
        r = lwv.read_lwv(blob)
        self.assertEqual((r.mark_lists, r.word_list, r.phone_list, r.text), (1, 0, 0, 'hi there'))


class TestNearestSymbol(unittest.TestCase):
    """Symbols missing from Agent's table are written as the nearest symbol it knows (Agent shows
    the closed mouth for unknown codes), so write_lwv output always validates."""
    def test_examples(self):
        for src, want in (('ʝ', 'j'), ('ʙ', 'b'), ('ʛ', 'ɡ'), ('ã', 'a'), ('A', 'a'), ('ǀ', 'ʗ'),
                          ('ⱱ', 'v'), ('α', 'ɑ'), ('а', 'a'), ('ʡ', 'ʔ'), ('ʢ', 'ʕ'), ('ʬ', 'b'),
                          ('ɐ', 'ə'), ('ɑ', 'ɑ'), ('一', lwv.NEUTRAL_IPA)):
            self.assertEqual(lwv.nearest_ipa(src), want, src)
        for src in ('3', '-', '?', '˞', '˥', 'ʼ'):
            self.assertIsNone(lwv.nearest_ipa(src), src)

    def test_codes_and_modifiers(self):
        self.assertEqual(lwv.ipa_codes('ʝ', warn=False), (ord('j'),))
        self.assertEqual(lwv.ipa_codes('tʰ', warn=False), (ord('t'),))           # aspiration dropped
        self.assertEqual(lwv.ipa_codes('ʰ', warn=False), (ord('h'),))            # nothing else: its letter
        self.assertEqual(lwv.ipa_codes('kʷʲ', warn=False), (ord('k'),))
        self.assertEqual(lwv.ipa_codes('ɚ˞', warn=False), (0x25A,))
        self.assertEqual(lwv.ipa_codes('?!', warn=False), (lwv.SILENCE_CODE,))
        self.assertEqual(lwv.ipa_codes('˥˩', warn=False), (lwv.SILENCE_CODE,))

    def test_mouths(self):
        self.assertEqual(lwv.mouth_for_ipa('ʝ'), lwv.mouth_for_ipa('j'))          # as written
        self.assertEqual(lwv.player_mouth(0x29D), 0)                              # as Agent shows a raw code
        self.assertEqual(lwv.player_mouth('j'), 3)
        ph = [lwv.LwvPhone(0, 100, (0x29D,))]
        self.assertEqual(set(lwv.mouth_track(ph, 1000, 100)), {0})

    def test_warns_once_per_symbol(self):
        lwv._warned_symbols.discard(0x29D)
        with self.assertLogs('voiceforge.agent.lwv', 'WARNING') as cm:
            lwv.ipa_codes('ʝ')
            lwv.ipa_codes('ʝʝ')
        self.assertEqual(len([m for m in cm.output if 'U+029D' in m]), 1)
        self.assertIn("'j'", cm.output[0])

    def test_writer_output_always_validates(self):
        pcm = _tone(SR // 4)
        for sym in ('ʝ', 'ʰ', 'ʼ', 'A', 'ǀ', '˞', 'ⁿ', '一', 'ʩ', 'tʰ', '3'):
            with tempfile.TemporaryDirectory() as d, self.assertLogs('voiceforge.agent.lwv', 'DEBUG'):
                p = os.path.join(d, 'x.lwv')
                info = lwv.write_lwv(p, pcm, SR, 'x', [{'start': 0, 'end': len(pcm), 'ipa': sym}])
                self.assertEqual(lwv.validate_lwv(p), [], sym)
                lwv.check(p)
                self.assertEqual(lwv.read_lwv(p).mouth_track(), info.mouth_track())

    def test_fuzz_any_text_gives_table_codes(self):
        import random
        rng = random.Random(7)
        for _ in range(2000):
            s = ''.join(chr(rng.randrange(0x20, 0x3000)) for _ in range(rng.randrange(1, 6)))
            for c in lwv.ipa_codes(s, warn=False):
                self.assertTrue(c == lwv.SILENCE_CODE or c in lwv.IPA_MOUTH, (s, hex(c)))


def _engine_ok():
    try:
        from voiceforge.engines import sapi4
        return os.name == 'nt' and sapi4.available()
    except Exception:
        return False


@unittest.skipIf(FAST, 'slow (VOICEFORGE_FAST=1)')
@unittest.skipUnless(_engine_ok(), 'needs Windows and sapi4render with the MS voices')
class TestEngineTimeline(unittest.TestCase):
    def test_sam_render_to_lwv(self):
        from voiceforge.engines import sapi4
        text = 'Hello there, my friend.'
        try:
            r = sapi4.render(text, voice='Sam', events=True, dump_segments=True)
        except Exception as e:      # engine not installed on this machine
            self.skipTest('Sam not renderable: %s' % e)
        tl = lwv.timeline_from_render(r)
        self.assertEqual([w['word'] for w in tl['words']], text.split())
        blob, info = lwv.build_lwv(r.pcm, r.rate, text, tl)
        self.assertEqual(lwv.validate_lwv(blob), [])
        self.assertEqual(info.text, text)
        track = info.mouth_track()
        self.assertGreaterEqual(len(set(track)), 4)                 # several mouth shapes
        ipas = ''.join(p.ipa for p in info.phones)
        self.assertIn('l', ipas)
        self.assertIn('ð', ipas)


if __name__ == '__main__':
    unittest.main()
