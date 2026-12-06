"""TruVoice / TTS3000 lines in the speech editor (voiceforge/perform/source.py, ROADMAP E.1).

* :class:`TestHelpers`: the timing parsers on made-up engine data (TTS3000 ``vfP2Tic`` tracks, TruVoice
  events with their lead), word labels, sound positions, sentence ends.
* :class:`TestSourceTimeline`: a made-up 11025 Hz "recording" (harmonic vowels, noise, silence) as a
  timeline: an unedited line renders the recording exactly; pitch, length, pause and volume edits do what
  they say and leave the rest of the recording untouched; undo / reset, copies, JSON files (the engine
  speaks the line again), the parts that are for Microsoft voices only, and "say it like I said it".
* :class:`TestRealEngines` (skipped with VOICEFORGE_FAST=1 or without the engines): TruVoice and TTS3000
  themselves.

No engine is needed except in the last class; nothing is written outside a temp folder.
"""
import json
import os
import types
import unittest
from unittest import mock

import numpy as np

from voiceforge.errors import EngineError, FormatError, VoiceForgeError
from voiceforge.perform import source as S
from voiceforge.perform.timeline import Timeline

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
SR = 11025
TEXT = 'Hello world. Soon!'

#: (name, seconds, kind, F0 Hz) of the made-up recording; '' = a pause
SPEC = [('', 0.12, 'sil', 0), ('h', 0.06, 'noise', 0), ('e', 0.12, 'voiced', 120), ('l', 0.08, 'voiced', 114),
        ('o', 0.15, 'voiced', 104), ('', 0.10, 'sil', 0), ('w', 0.07, 'voiced', 132), ('3', 0.16, 'voiced', 126),
        ('l', 0.07, 'voiced', 118), ('d', 0.05, 'voiced', 110), ('', 0.12, 'sil', 0), ('s', 0.10, 'noise', 0),
        ('u', 0.18, 'voiced', 145), ('n', 0.09, 'voiced', 100), ('', 0.15, 'sil', 0)]
WORD_OF = [-1, 0, 0, 0, 0, -1, 1, 1, 1, 1, -1, 2, 2, 2, -1]


def synth() -> S.Spoken:
    """The made-up recording with its sounds and words (as :func:`voiceforge.perform.source.speak` gives them)."""
    rng = np.random.default_rng(7)
    out, phones, pos, phase, f_prev = [], [], 0, 0.0, None
    for name, secs, kind, f0 in SPEC:
        n = int(round(secs * SR))
        if kind == 'voiced':
            f_a = f_prev if f_prev else f0
            f = np.linspace(f_a, f0, n)
            ph = phase + 2 * np.pi * np.cumsum(f) / SR
            phase = float(ph[-1])
            x = sum((0.6 / k) * np.sin(k * ph) for k in range(1, 12))
            env = np.minimum(1.0, np.minimum(np.arange(n), n - np.arange(n)) / (0.01 * SR) + 0.3)
            x = 7000.0 * x * env
            f_prev = f0
        elif kind == 'noise':
            x = 1500.0 * rng.standard_normal(n)
            f_prev = None
        else:
            x = np.zeros(n)
            f_prev = None
        out.append(x)
        phones.append((name, pos, pos + n, kind == 'sil'))
        pos += n
    pcm = np.clip(np.round(np.concatenate(out)), -32768, 32767).astype(np.int16)
    starts = {}
    for (name, a, b, pause), w in zip(phones, WORD_OF):
        if w >= 0 and w not in starts:
            starts[w] = a
    words = [('Hello', 0, starts[0]), ('world.', 6, starts[1]), ('Soon!', 13, starts[2])]
    return S.Spoken(pcm, SR, phones, words)


def make(kind='truvoice'):
    sp = synth()
    return S.SourceTimeline.from_spoken(S.SourceVoice(kind, 'Test #1', 'Test voice'), TEXT, sp), sp


def f0_of(pcm):
    from voiceforge.sing import dsp
    return dsp.f0_track(np.asarray(pcm, np.float64), SR)


# =============================================================================================
# parsers and helpers
# =============================================================================================
class TestHelpers(unittest.TestCase):
    def test_word_labels(self):
        L = S._label_words
        # the letter track drops letters ("thee") and merges words it spoke as one ("amfine")
        self.assertEqual(L(['hello', 'thee', 'i', 'amfine'], 'Hello there, I am fine.'),
                         [('Hello', 0), ('there,', 6), ('I', 13), ('am fine.', 15)])
        self.assertEqual(L(['do', 'you', 'have', '42', 'apples'], 'Do you have 42 apples?'),
                         [('Do', 0), ('you', 3), ('have', 7), ('42', 12), ('apples?', 15)])
        # a written word spoken as two keeps its writing on both parts
        self.assertEqual(L(['forty', 'two', 'apples'], '42 apples'), [('42', 0), ('42', 0), ('apples', 3)])
        # SAPI tags are not words; an engine word without a written one keeps its letters
        self.assertEqual(L(['hi', 'there'], r'\Pau=200\ Hi'), [('Hi', 10), ('there', 10)])
        self.assertEqual(L([], 'Hello'), [])
        self.assertEqual(L(['hm'], ''), [('hm', -1)])

    def test_phone_positions(self):
        # '?' (a glottal stop the voice added) is not in the front end's track; '-' and '#' are boundaries
        self.assertEqual(S._phone_positions('#?Ym-fYn#', "# 'Ym 'fYn~ . #"), [-1, -2, 3, 4, -1, 7, 8, 9, -1])
        self.assertEqual(S._phone_positions('P$lz', " 'p$lz"), [2, 3, 4, 5])          # the voice changed the case

    def test_contiguous_and_onset(self):
        raw = [('', 0, 0, True), ('h', 50, 0, False), ('e', 80, 0, False), ('', 120, 0, True), ('', 130, 0, True)]
        self.assertEqual(S._contiguous(raw, 200), [('', 0, 50, True), ('h', 50, 80, False), ('e', 80, 120, False),
                                                   ('', 120, 200, True)])
        self.assertEqual(S._contiguous([('a', 30, 0, False)], 100), [('', 0, 30, True), ('a', 30, 100, False)])
        self.assertEqual(S._contiguous([], 100), [('', 0, 100, True)])
        x = np.zeros(3000)
        x[1430:2500] = 8000 * np.sin(np.arange(1070) * 0.2)
        self.assertLessEqual(abs(S._onset(x, SR) - 1430), int(0.005 * SR))
        self.assertEqual(S._onset(np.zeros(500), SR), 0)

    def test_sentence_ends(self):
        words = [('Hello', 0, 0), ('world.', 6, 10), ('Soon', 13, 20)]
        self.assertEqual(S._sentence_ends(words, 'Hello world. Soon'), [1])
        self.assertEqual(S._sentence_ends([('a', -1, 0), ('b?', -1, 5)], ''), [1])

    def test_tts3000_tracks(self):
        """vfP2Tic as tools/lhtext dumps it: 11 samples per tic, dur[i] is the length of phones[i + 1] (the '-'
        boundaries get 0), the leading pause is what the sounds and the trailing silence (TTS3000_TAIL_TICS)
        leave of the call's total; neighbouring pauses join; '?' belongs to the next word."""
        tail = S.TTS3000_TAIL_TICS
        calls = [{'phones': '#hE-lO-w3ld#', 'dur': [8, 6, 0, 9, 7, 0, 8, 12, 9, 5, 3, 0], 'total_tics': 10 + 67 + tail,
                  'a2': "# hE-'lO 'w3ld . #", 'a3': '# hello~ world . #'},
                 {'phones': '#?Vp#', 'dur': [4, 10, 6, 2, 0], 'total_tics': 5 + 22 + tail,
                  'a2': "# 'Vp ! #", 'a3': '# up~ ! #'}]
        end = 10 + 67 + 5 + 22 + 2 * tail
        fake = types.SimpleNamespace(pcm=np.zeros(end * 11, np.int16), rate=SR, p2tic=calls)
        with mock.patch('voiceforge.engines.lhharness.render_text_direct', return_value=fake), \
                mock.patch('voiceforge.engines.lhharness.direct_available', return_value=True), \
                mock.patch('voiceforge.lh.backend.parse_voice', return_value=('eng', 'male')):
            sp = S.speak('tts3000', 'eng/male', 'Hello world. Up!')
        t = 11
        self.assertEqual([(n, a // t, b // t, p) for n, a, b, p in sp.phones],
                         [('', 0, 10, True), ('h', 10, 18, False), ('E', 18, 24, False), ('l', 24, 33, False),
                          ('O', 33, 40, False), ('w', 40, 48, False), ('3', 48, 60, False), ('l', 60, 69, False),
                          ('d', 69, 74, False), ('', 74, 77 + tail + 5, True), ('?', 480, 484, False),
                          ('V', 484, 494, False), ('p', 494, 500, False), ('', 500, end, True)])
        self.assertEqual(sp.owner, [-1, 0, 0, 0, 0, 1, 1, 1, 1, -1, 2, 2, 2, -1])
        self.assertEqual(sp.words, [('Hello', 0, 10 * t), ('world.', 6, 40 * t), ('Up!', 13, 480 * t)])
        self.assertEqual(sp.notes, [])
        tl = S.SourceTimeline.from_spoken(S.SourceVoice('tts3000', 'eng/male'), 'Hello world. Up!', sp)
        self.assertEqual([w.utt for w in tl.words], [0, 0, 1])
        self.assertEqual([p.word for p in tl.phones], sp.owner)
        # without the runtime: a clear error
        with mock.patch('voiceforge.engines.lhharness.direct_available', return_value=False), \
                mock.patch('voiceforge.lh.backend.parse_voice', return_value=('eng', 'male')):
            with self.assertRaises(EngineError):
                S.speak('tts3000', 'eng/male', 'Hello')

    def test_truvoice_events_lead_the_audio(self):
        """TruVoice's events start at 0 while its audio starts after the leading silence: everything moves by
        the measured onset; sounds reported at one chunk share its time."""
        n_sil = 1433
        pcm = np.concatenate([np.zeros(n_sil), 8000 * np.sin(np.arange(5512) * 0.07), np.zeros(1102)]).astype(np.int16)
        fake = types.SimpleNamespace(pcm=pcm, rate=SR, events={'events': []})
        vis = [{'start': 0, 'end': 0, 'ipa': 'h'}, {'start': 0, 'end': 2000, 'ipa': 'ɛ'},
               {'start': 2000, 'end': 4000, 'ipa': 'l'}, {'start': 4000, 'end': 6000, 'ipa': 'o'},
               {'start': 6000, 'end': 7000, 'ipa': ''}]
        words = [{'word': 'Hello', 'char_offset': 0, 'sample': 0}, {'word': '\\Pau=100\\', 'char_offset': 6,
                                                                     'sample': 3000}]
        with mock.patch('voiceforge.tv.render.render_result', return_value=fake), \
                mock.patch('voiceforge.engines.sapi4.phone_timings', return_value=vis), \
                mock.patch('voiceforge.engines.sapi4.word_timings', return_value=words):
            sp = S.speak('truvoice', 'Adult Male #1', 'Hello')
        lead = sp.phones[1][1]
        self.assertLessEqual(abs(lead - n_sil), int(0.005 * SR))
        self.assertEqual([(n, a - lead, b - lead if b < len(pcm) else -1, p) for n, a, b, p in sp.phones],
                         [('', -lead, 0, True), ('h', 0, 1000, False), ('ɛ', 1000, 2000, False),
                          ('l', 2000, 4000, False), ('o', 4000, 6000, False), ('', 6000, -1, True)])
        self.assertEqual(sp.words, [('Hello', 0, lead)])                        # tags are not words
        with self.assertRaises(VoiceForgeError):
            S.speak('truvoice', 'Adult Male #1', '   ')
        with self.assertRaises(VoiceForgeError):
            S.speak('sapi5', 'x', 'Hello')


# =============================================================================================
# the timeline on a made-up recording
# =============================================================================================
class TestSourceTimeline(unittest.TestCase):
    def test_model(self):
        tl, sp = make()
        self.assertEqual(len(tl.phones), len(SPEC))
        self.assertEqual([p.word for p in tl.phones], WORD_OF)
        self.assertEqual([p.unit for p in tl.phones], [0 if k == 'sil' else 1 for _, _, k, _ in SPEC])
        self.assertEqual([w.text for w in tl.words], ['Hello', 'world.', 'Soon!'])
        self.assertEqual([w.utt for w in tl.words], [0, 0, 1])
        self.assertTrue(all(2 <= len(p.t) <= 5 and len(p.t) == len(p.f0) == len(p.amp) for p in tl.phones if p.unit))
        e = tl.phones[2]                                              # 'e': 120 Hz, measured
        self.assertLess(abs(float(np.median(e.f0)) - 120) / 120, 0.06)
        self.assertEqual(tl.phone_lengths(), [b - a for _, a, b, _ in sp.phones])
        self.assertEqual(tl.source, 'truvoice')
        self.assertEqual(tl.voice_ref, {'kind': 'truvoice', 'voice': 'Test #1', 'label': 'Test voice'})
        self.assertTrue(S.is_source(tl))
        self.assertIn('Test voice', repr(tl))
        with self.assertRaises(VoiceForgeError):
            S.SourceTimeline.from_spoken(S.SourceVoice('truvoice', 'x'), TEXT,
                                         S.Spoken(sp.pcm, SR, sp.phones[:-1], sp.words))   # a gap at the end

    def test_unedited_render_is_the_recording(self):
        tl, sp = make()
        pcm, sr = tl.render()
        self.assertEqual(sr, SR)
        self.assertTrue(np.array_equal(pcm, sp.pcm))
        self.assertAlmostEqual(tl.duration, len(sp.pcm) / SR)

    def test_word_pitch_changes_that_word_only(self):
        tl, sp = make()
        tl.set_word_pitch(1, factor=1.25)
        pcm, _ = tl.render()
        self.assertEqual(len(pcm), len(sp.pcm))
        w = tl.word_spans()[1]
        a, b = w['start'], w['end']
        t, f_new = f0_of(pcm)
        _, f_old = f0_of(sp.pcm)
        m = (t > a / SR + 0.02) & (t < b / SR - 0.02) & (f_new > 0) & (f_old > 0)
        self.assertGreater(m.sum(), 10)
        self.assertAlmostEqual(float(np.median(f_new[m] / f_old[m])), 1.25, delta=0.03)
        xf = int(S.XFADE_S * SR)
        self.assertTrue(np.array_equal(pcm[:a - xf], sp.pcm[:a - xf]))           # untouched audio is copied
        self.assertTrue(np.array_equal(pcm[b + xf:], sp.pcm[b + xf:]))

    def test_stretch_pause_and_volume(self):
        tl, sp = make()
        n0 = len(sp.pcm)
        tl.stretch(1.5, word=0)
        w0 = tl.word_spans()[0]
        old0 = sum(b - a for (_, a, b, _), w in zip(sp.phones, WORD_OF) if w == 0)
        self.assertAlmostEqual(w0['end'] - w0['start'], 1.5 * old0, delta=4)
        pcm, _ = tl.render()
        self.assertEqual(len(pcm), sum(tl.phone_lengths()))
        grow = len(pcm) - n0
        self.assertGreater(grow, 0)
        w2 = tl.word_spans()[2]
        xf = int(S.XFADE_S * SR)
        self.assertTrue(np.array_equal(pcm[w2['start']:], sp.pcm[w2['start'] - grow:]))   # later words: copied
        # a pause: silence of exactly that length, the audio fading out and in around it
        k = tl.insert_pause(0.25, after_word=1)
        pcm2, _ = tl.render()
        self.assertEqual(len(pcm2), len(pcm) + int(round(0.25 * SR)))
        a, b = tl.phone_spans()[k]
        self.assertFalse(np.any(pcm2[a:b]))
        self.assertTrue(np.array_equal(pcm2[b + xf:], pcm[a + xf:]))
        # volume: the word at half its level
        tl.set_volume(0.5, word=2)
        pcm3, _ = tl.render()
        w2 = tl.word_spans()[2]
        edge = int(0.01 * SR)
        seg_old = pcm2[w2['start'] + edge:w2['end'] - edge].astype(float)
        seg_new = pcm3[w2['start'] + edge:w2['end'] - edge].astype(float)
        self.assertAlmostEqual(np.sqrt((seg_new ** 2).mean() / (seg_old ** 2).mean()), 0.5, delta=0.02)
        tl.set_volume(0.0, word=0)
        pcm4, _ = tl.render()
        w0 = tl.word_spans()[0]
        self.assertLess(np.abs(pcm4[w0['start'] + edge:w0['end'] - edge]).max(), 1)

    def test_curve_emphasis_and_fit(self):
        tl, sp = make()
        tl.set_pitch_curve([(0.0, 150.0), (tl.duration, 150.0)], mode='hz')
        pcm, _ = tl.render()
        t, f = f0_of(pcm)
        w = tl.word_spans()[1]
        m = (t > w['start'] / SR + 0.02) & (t < w['end'] / SR - 0.02) & (f > 0)
        self.assertAlmostEqual(float(np.median(f[m])), 150.0, delta=8.0)
        self.assertEqual(tl.set_emphasis(0, 1.0), 'model')                   # the engine's own \Emp\ is for MS
        with self.assertRaises(EngineError):
            tl.set_emphasis(0, 1.0, mode='engine')
        # fit_lengths is exact; the recorded lengths give the recording back
        tl.reset()
        want = [int(n * 1.2) for n in tl.phone_lengths()]
        self.assertEqual(tl.fit_lengths(want), 0.0)
        self.assertEqual(tl.phone_lengths(), want)
        tl.fit_lengths(list(tl.src_lengths))
        self.assertTrue(np.array_equal(tl.render()[0], sp.pcm))

    def test_undo_reset_copy_snapshot(self):
        tl, sp = make()
        tl.set_word_pitch(0, factor=0.8)
        tl.stretch(1.3, word=2)
        edited = tl.render()[0]
        c = tl.copy()
        s = tl.snapshot()
        self.assertIs(c.shared, tl.shared)                       # the recording is shared, not copied
        self.assertIs(s.shared, tl.shared)
        c.set_volume(0.3)
        self.assertTrue(np.array_equal(tl.render()[0], edited))
        self.assertTrue(np.array_equal(s.render()[0], edited))
        self.assertTrue(tl.undo())
        self.assertTrue(tl.undo())
        self.assertTrue(np.array_equal(tl.render()[0], sp.pcm))
        self.assertTrue(tl.redo())
        tl.reset()
        self.assertTrue(np.array_equal(tl.render()[0], sp.pcm))

    def test_microsoft_only_parts(self):
        tl, _ = make()
        for fn in (tl.segments, tl.to_tagged_text, tl.measure_tagged):
            with self.assertRaises(VoiceForgeError):
                fn()

    def test_json_file_speaks_the_line_again(self):
        tl, sp = make('tts3000')
        tl.set_word_pitch(1, factor=1.2)
        tl.insert_pause(0.2, before_word=2)
        want = tl.render()[0]
        d = json.loads(tl.to_json())
        self.assertEqual(d['voice']['kind'], 'tts3000')
        self.assertEqual(d['src_lengths'], tl.src_lengths)
        back = Timeline.from_json(json.dumps(d))                   # dispatches on the voice kind
        self.assertIsInstance(back, S.SourceTimeline)
        self.assertEqual(back.history, tl.history)
        self.assertEqual(back.voice.name, 'Test voice')
        # the lengths are known without the audio (LWV word marks need no render)
        with mock.patch.object(S, 'speak', side_effect=AssertionError('no engine needed')):
            ev = back.to_events()
        self.assertEqual(ev['phones'][-1]['end'], len(want))
        with mock.patch.object(S, 'speak', return_value=sp) as spk:
            self.assertTrue(np.array_equal(back.render()[0], want))
            spk.assert_called_once_with('tts3000', 'Test #1', TEXT)
        # the engine now says it differently: a clear error
        other = Timeline.from_json(json.dumps(d))
        short = S.Spoken(sp.pcm[:-50], SR, [], [])
        with mock.patch.object(S, 'speak', return_value=short):
            with self.assertRaises(VoiceForgeError):
                other.render()
        bad = dict(d, src_lengths=[1, 2])
        with self.assertRaises(FormatError):
            Timeline.from_json(json.dumps(bad))
        with self.assertRaises(FormatError):
            S.SourceTimeline.from_json(json.dumps(dict(d, voice={'kind': 'stock', 'name': 'sam'})))

    def test_say_it_like_i_said_it(self):
        from voiceforge.perform import transfer
        tl, sp = make()
        take = tl.snapshot()
        take.stretch(1.3)
        take.set_pitch_curve([(0.0, 1.2), (take.duration, 1.2)], start=0.0, end=take.duration + 1, mode='factor')
        rec, _ = take.render()
        out = transfer.from_recording(None, rec, SR, TEXT, base=tl)
        self.assertIsInstance(out, S.SourceTimeline)
        self.assertEqual(out.history[-1]['op'], 'from_recording')
        pcm, _ = out.render()
        self.assertEqual(len(pcm), sum(out.phone_lengths()))
        self.assertAlmostEqual(len(pcm) / len(rec), 1.0, delta=0.2)


# =============================================================================================
# the engines themselves
# =============================================================================================
@unittest.skipIf(FAST, 'engine test (VOICEFORGE_FAST=1)')
class TestRealEngines(unittest.TestCase):
    LINE = 'Hello there, I am fine. Do you have some apples?'

    def line(self, kind, voice):
        try:
            return S.SourceTimeline.from_engine(kind, voice, self.LINE)
        except (EngineError, OSError) as e:
            self.skipTest('%s is not available: %s' % (kind, e))

    def check(self, tl):
        self.assertGreaterEqual(len(tl.words), 9)
        pcm, sr = tl.render()
        self.assertEqual(sr, SR)
        self.assertTrue(np.array_equal(pcm, tl.source_pcm()))
        _, f_old = f0_of(pcm)
        tl.set_word_pitch(1, factor=1.3)
        new, _ = tl.render()
        t, f_new = f0_of(new)
        w = tl.word_spans()[1]
        m = (t > w['start_s'] + 0.02) & (t < w['end_s'] - 0.02) & (f_new > 0) & (f_old > 0)
        self.assertGreater(m.sum(), 3)
        self.assertAlmostEqual(float(np.median(f_new[m] / f_old[m])), 1.3, delta=0.05)
        back = Timeline.from_json(tl.to_json())
        self.assertTrue(np.array_equal(back.render()[0], new))            # spoken again, the same

    def test_truvoice(self):
        tl = self.line('truvoice', 'Adult Male #1')
        self.assertEqual(tl.words[1].text, 'there,')
        self.check(tl)

    def test_tts3000(self):
        tl = self.line('tts3000', 'eng/male')
        self.assertEqual([w.text for w in tl.words[:4]], ['Hello', 'there,', 'I', 'am fine.'])
        self.assertEqual(tl.meta['notes'], [])                       # the tic lengths add up to the audio
        self.check(tl)

    def test_tts3000_sounds_sit_on_their_audio(self):
        """The sounds line up with the recording: hissing sounds are noisy, vowels voiced, pauses silent (with
        the lengths read one sound off, under half of them were)."""
        try:
            sp = S.speak('tts3000', 'eng/male', 'Sue sees six sad sheep. She sells sea shells.')
        except (EngineError, OSError) as e:
            self.skipTest('TTS3000 is not available: %s' % e)
        x, hop = sp.pcm.astype(float), 55                                # 5 ms frames
        fr = [x[i:i + hop] for i in range(0, len(x) - hop, hop)]
        db = np.array([20 * np.log10(np.sqrt(np.mean(f * f)) + 1e-9) for f in fr])
        zcr = np.array([np.mean(np.abs(np.diff(np.sign(f)))) / 2 * SR for f in fr])
        got = {'hiss': [], 'vowel': [], 'pause': []}
        for name, a, b, pause in sp.phones:
            k = slice(int(np.ceil(a / hop)), b // hop)
            if pause and a > 0:
                got['pause'].append(np.mean(db[k] < 35))
            elif name in ('s', 'S'):
                got['hiss'].append(np.mean((zcr[k] > 2500) & (db[k] > 25)))
            elif name in ('i', 'u', 'E', 'I'):
                got['vowel'].append(np.mean((zcr[k] < 2000) & (db[k] > 55)))
        for what, v in got.items():
            self.assertGreaterEqual(len(v), 2, what)
            self.assertGreater(float(np.mean(v)), 0.85, '%s: %s' % (what, np.round(v, 2)))


if __name__ == '__main__':
    unittest.main()
