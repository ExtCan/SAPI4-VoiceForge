"""The Wave Synth (voiceforge.wavesynth, ROADMAP E.7): VoiceForge's own voice engine.

The lines are built by hand (PhoneLine.from_phones), so no Microsoft engine or data is needed:

* the line: times, words, the LWV timeline, saving it;
* every preset: 16-bit, at its rate, as long as the line, at the same level, never clipping, the same every
  time;
* every tool: keeps the length and the timing, changes the sound, and off means off;
* the pitch: the voice's pitch and intonation, whole notes, glide, the vibrato's delay, the arpeggio, creak;
* the settings: defaults, ranges, choices, the engine settings, voice files;
* applies(): every setting the program greys out really changes nothing;
* building blocks: the filter's response, the LFO shapes;
* docs/WAVESYNTH.md names every setting and preset.
"""
import json
import math
import os
import tempfile
import unittest

import numpy as np

from voiceforge import wavesynth as W
from voiceforge.errors import FormatError, ValidationError
from voiceforge.wavesynth import dsp, engine, phones as PH
from voiceforge.wavesynth.score import TAIL, score

# "hello, sir"
PHONES = [('', 0.05), ('HH', 0.07), ('AH0', 0.06), ('L', 0.06), ('OW1', 0.22), ('', 0.15), ('S', 0.1),
          ('ER1', 0.28), ('', 0.05)]
WORDS = [('hello', [1, 2, 3, 4]), ('sir', [6, 7])]


def line(rate=22050, **kw):
    return W.PhoneLine.from_phones(PHONES, rate=rate, words=WORDS, text='Hello, sir.', **kw)


def voice(name='Classic', **over):
    return dict(W.preset(name), **over)


def live_db(pcm):
    y = pcm.astype(float) / 32767
    live = np.abs(y) > 1e-4 * np.max(np.abs(y))
    return 20 * math.log10(math.sqrt(float(np.mean(y[live] ** 2))))


CEILING = int(0.95 * 32767) + 1


class TestLine(unittest.TestCase):
    def test_times_and_words(self):
        ln = line()
        self.assertEqual(len(ln.phones), len(PHONES))
        self.assertAlmostEqual(ln.seconds, sum(s for _, s in PHONES), places=3)
        self.assertTrue(ln.phones[0].is_pause and not ln.phones[1].is_pause)
        self.assertEqual([p.word for p in ln.phones], [-1, 0, 0, 0, 0, -1, 1, 1, -1])
        self.assertEqual(ln.balloon_text(), 'hello sir')
        # the phones follow each other without gaps
        for a, b in zip(ln.phones, ln.phones[1:]):
            self.assertEqual(a.end, b.start)

    def test_no_pitch_in_pauses(self):
        ln = line()
        p = ln.phones[5]
        t = ln.f0_times
        inside = (t >= p.start / ln.rate) & (t < p.end / ln.rate)
        self.assertTrue(inside.any())
        self.assertTrue(np.all(ln.f0_hz[inside] == 0))
        self.assertTrue(np.all(ln.f0_hz[(t > 0.15) & (t < 0.4)] > 0))

    def test_spans_follow_rate_and_speed(self):
        ln = line(rate=22050)
        s1 = ln.spans(11025)
        s2 = ln.spans(11025, speed=2.0)
        self.assertEqual(s1[-1][1], int(round(ln.phones[-1].end / 2)))
        self.assertAlmostEqual(s2[-1][1], s1[-1][1] / 2, delta=1)

    def test_lwv_timeline(self):
        ln = line()
        tl = ln.lwv_timeline(16000)
        spans = ln.spans(16000)
        self.assertEqual([(p['start'], p['end']) for p in tl['phones']], spans)
        self.assertEqual(tl['phones'][0]['name'], '_')
        self.assertEqual([w['text'] for w in tl['words']], ['hello', 'sir'])
        self.assertEqual(tl['words'][0]['start'], spans[1][0])
        self.assertEqual(tl['words'][0]['end'], spans[4][1])
        self.assertEqual(tl['words'][1]['start'], spans[6][0])

    def test_a_word_without_phones_shares_the_one_before(self):
        ln = W.PhoneLine.from_phones([('AW1', 0.2), ('T', 0.08), ('AH0', 0.05), ('V', 0.06)],
                                     words=[('out', [0, 1]), ('of', [2, 3])])
        ln.words.insert(1, W.LineWord('-', []))
        tl = ln.lwv_timeline(22050)
        self.assertEqual([w['text'] for w in tl['words']], ['out', '-', 'of'])
        self.assertEqual(tl['words'][0]['end'], tl['words'][1]['start'])
        self.assertEqual(tl['words'][1]['end'], ln.spans(22050)[1][1])

    def test_save_and_load(self):
        ln = line()
        back = W.PhoneLine.from_dict(json.loads(json.dumps(ln.to_dict())))
        self.assertEqual([(p.name, p.start, p.end, p.word) for p in back.phones],
                         [(p.name, p.start, p.end, p.word) for p in ln.phones])
        self.assertTrue(np.array_equal(back.f0_hz, ln.f0_hz))
        a, _ = W.render(ln, voice())
        b, _ = W.render(back, voice())
        self.assertTrue(np.array_equal(a, b))
        with self.assertRaises(ValidationError):
            W.PhoneLine.from_dict({'rate': 22050})

    def test_bad_lines(self):
        with self.assertRaises(ValidationError):
            W.PhoneLine.from_phones([('AA1', -0.1)])
        with self.assertRaises(ValidationError):
            W.render(W.PhoneLine.from_phones([]), voice())
        with self.assertRaises(ValidationError):
            W.render('hello', voice())
        with self.assertRaises(ValidationError):
            W.read_line('   ')

    def test_pitch_curve_given(self):
        ln = W.PhoneLine.from_phones([('AA1', 0.3)], f0=150.0)
        self.assertTrue(np.allclose(ln.f0_hz, 150.0))
        ln = W.PhoneLine.from_phones([('AA1', 0.3)], f0=([0.0, 0.3], [100.0, 200.0]))
        self.assertAlmostEqual(float(np.interp(0.15, ln.f0_times, ln.f0_hz)), 150.0, places=6)


class TestPhones(unittest.TestCase):
    def test_table(self):
        for name, e in PH.PH.items():
            kind = e[0]
            self.assertIn(kind, 'VDSNFZHPBAJX', name)
            if kind != 'H':
                self.assertEqual(len(e[1]), 3, name)
            if kind == 'D':
                self.assertEqual(len(e[2]), 3, name)
            if kind in 'FZPBAJ':
                self.assertEqual(len(e[2]), 3, name)

    def test_info(self):
        (kind, f, f2, nz, stress), known = PH.phone_info('AY1')
        self.assertEqual((kind, stress, known), ('D', 1, True))
        self.assertIsNotNone(f2)
        (kind, f, f2, nz, stress), known = PH.phone_info('S')
        self.assertEqual((kind, stress), ('F', -1))
        self.assertIsNotNone(nz)
        info, known = PH.phone_info('EQ0')            # an unknown vowel: a schwa
        self.assertEqual((info[0], info[1], known), ('V', PH.SCHWA, False))
        info, known = PH.phone_info('QQ')             # anything else unknown: silence
        self.assertEqual((info, known), (PH.PAUSE_INFO, False))


class TestPresets(unittest.TestCase):
    def test_every_preset(self):
        ln = line()
        self.assertEqual(len(W.PRESETS), 16)
        self.assertEqual(W.DEFAULT_PRESET, 'Classic')
        for name in W.preset_names():
            with self.subTest(preset=name):
                v = W.preset(name)
                pcm, rate = W.render(ln, v)
                self.assertEqual(pcm.dtype, np.int16)
                self.assertEqual(rate, v['rate'])
                speed = v['speed'] / 100
                self.assertEqual(len(pcm), ln.spans(rate, speed)[-1][1] + int(TAIL * rate))
                self.assertLessEqual(int(np.max(np.abs(pcm.astype(int)))), CEILING)
                self.assertGreater(int(np.max(np.abs(pcm.astype(int)))), 3000)
                self.assertAlmostEqual(live_db(pcm), -18.0, delta=3.0)
                again, _ = W.render(ln, v)
                self.assertTrue(np.array_equal(pcm, again))

    def test_default_is_classic(self):
        self.assertEqual(W.default_voice(), W.preset('Classic'))

    def test_find_preset(self):
        self.assertEqual(W.find_preset('chip-soft'), 'Chip soft')
        self.assertEqual(W.find_preset('BROKEN ROBOT'), 'Broken robot')
        self.assertIsNone(W.find_preset('nope'))
        with self.assertRaises(ValidationError):
            W.preset('nope')

    def test_the_seed(self):
        ln = line()
        a, _ = W.render(ln, voice(), seed=7)
        b, _ = W.render(ln, voice(), seed=8)
        self.assertEqual(len(a), len(b))
        self.assertFalse(np.array_equal(a, b))

    def test_silence_stays_silent(self):
        pcm, _ = W.render(W.PhoneLine.from_phones([('', 0.3)]), voice())
        self.assertEqual(int(np.max(np.abs(pcm))), 0)


TOOL_ON = {
    'vibrato': dict(vibrato_on=True), 'arpeggio': dict(arpeggio='major'), 'shaky': dict(shaky_on=True),
    'creak': dict(creak_on=True), 'growl': dict(growl_on=True), 'tremolo': dict(tremolo_on=True),
    'lfo1': dict(lfo1_target='pitch'), 'lfo2': dict(lfo2_target='volume', lfo2_depth=30),
    'filter': dict(filter_on=True), 'ring': dict(ring_on=True), 'tincan': dict(tincan_on=True),
    'chorus': dict(chorus_on=True), 'flanger': dict(flanger_on=True), 'echo': dict(echo_on=True),
    'glitch': dict(glitch_on=True, glitch_amount=100),
}
# the settings of each tool, changed while it is off
TOOL_SETTINGS = {
    'vibrato': dict(vibrato_depth=150), 'arpeggio': dict(arpeggio_rate=10), 'shaky': dict(shaky=100),
    'creak': dict(creak=100), 'growl': dict(growl=100), 'tremolo': dict(tremolo_depth=100),
    'lfo1': dict(lfo1_shape='random', lfo1_depth=900), 'lfo2': dict(lfo2_rate=12), 'filter': dict(filter_cutoff=300),
    'ring': dict(ring_hz=300), 'tincan': dict(tincan_ms=20), 'chorus': dict(chorus_mix=100),
    'flanger': dict(flanger_mix=100), 'echo': dict(echo_mix=100), 'glitch': dict(glitch_amount=100),
}


class TestTools(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.line = line(rate=11025)
        cls.base, cls.rate = W.render(cls.line, voice())

    def test_every_tool_is_listed(self):
        self.assertEqual(set(TOOL_ON), set(W.TOOLS))
        for tool, key in W.TOOLS.items():
            self.assertIn(key, W.PARAM)
            self.assertTrue(any(p.tool == tool for p in W.PARAMS), tool)

    def test_each_tool_keeps_the_timing_and_changes_the_sound(self):
        for tool, on in TOOL_ON.items():
            with self.subTest(tool=tool):
                v = voice(**on)
                self.assertTrue(W.tool_on(v, tool))
                pcm, rate = W.render(self.line, v)
                self.assertEqual((len(pcm), rate), (len(self.base), self.rate))
                self.assertFalse(np.array_equal(pcm, self.base))
                self.assertLessEqual(int(np.max(np.abs(pcm.astype(int)))), CEILING)
                self.assertEqual(W.lwv_timeline(self.line, v), W.lwv_timeline(self.line, voice()))

    def test_off_means_off(self):
        for tool, settings in TOOL_SETTINGS.items():
            with self.subTest(tool=tool):
                v = voice(**settings)
                self.assertFalse(W.tool_on(v, tool))
                pcm, _ = W.render(self.line, v)
                self.assertTrue(np.array_equal(pcm, self.base))

    def test_every_way_of_making_vowels(self):
        for method in ('filters', 'oscillators', 'vocoder'):
            for buzz in ('glottal', 'saw', 'square', 'pulse', 'triangle', 'sine', 'none'):
                if method != 'filters' and buzz != 'glottal':
                    continue
                with self.subTest(method=method, buzz=buzz):
                    pcm, rate = W.render(self.line, voice(method=method, buzz=buzz))
                    self.assertEqual(len(pcm), len(self.base))
                    self.assertAlmostEqual(live_db(pcm), -18.0, delta=3.0)

    def test_sound_choices(self):
        for over in (dict(hiss='chip'), dict(hiss='chip_metallic'), dict(formants=3), dict(rate=8000),
                     dict(bits=6), dict(method='oscillators', chip_wave='sine', chip_frames=0),
                     dict(method='oscillators', hiss='chip_metallic'), dict(method='vocoder', vocoder_bands=8),
                     dict(method='vocoder', vocoder_chord='single')):
            with self.subTest(**over):
                v = voice(**over)
                pcm, rate = W.render(self.line, v)
                self.assertEqual(rate, v['rate'])
                self.assertEqual(len(pcm), self.line.spans(rate)[-1][1] + int(TAIL * rate))
                self.assertLessEqual(int(np.max(np.abs(pcm.astype(int)))), CEILING)

    def test_a_line_shorter_than_the_echo(self):
        """Regression: a line between half and the whole echo delay long raised a numpy broadcast error."""
        from voiceforge.wavesynth.line import PhoneLine
        for secs in (0.1, 0.25, 0.4, 0.7, 1.2):
            with self.subTest(secs=secs):
                ln = PhoneLine.from_phones([('HH', 0.05), ('AY1', secs)])
                v = voice(echo_on=True, echo_delay=1000, echo_feedback=50, echo_mix=60)
                pcm, rate = W.render(ln, v)
                self.assertEqual(len(pcm), ln.spans(rate)[-1][1] + int(TAIL * rate))
                self.assertLessEqual(int(np.max(np.abs(pcm.astype(int)))), CEILING)

    def test_speed_moves_the_lip_sync_too(self):
        v = voice(speed=150)
        pcm, rate = W.render(self.line, v)
        tl = W.lwv_timeline(self.line, v)
        self.assertEqual(tl['phones'][-1]['end'] + int(TAIL * rate), len(pcm))
        self.assertAlmostEqual(tl['phones'][-1]['end'], self.line.spans(rate)[-1][1] / 1.5, delta=2)

    def test_lwv_file(self):
        from voiceforge.agent import lwv
        v = voice('Robot')
        pcm, rate = W.render(self.line, v)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'line.lwv')
            lwv.write_lwv(path, pcm, rate, self.line.balloon_text(), W.lwv_timeline(self.line, v))
            self.assertEqual(lwv.validate_lwv(path), [])


class TestPitch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fs = 11025
        cls.sc = score(line(), cls.fs)
        cls.trng = lambda self=None: np.random.default_rng(1)

    def track(self, **over):
        e = W.to_engine(voice(**over))
        return engine.pitch_track(self.sc, e, self.fs, np.random.default_rng(1),
                                  e['mode'] != 'filters')

    def test_pitch_and_intonation(self):
        f0 = self.track(pitch=140)
        self.assertAlmostEqual(float(np.median(f0)), 140.0, places=6)
        flat = self.track(pitch=140, intonation=0)
        self.assertTrue(np.allclose(flat, 140.0))
        wide = self.track(pitch=140, intonation=200)
        self.assertGreater(np.ptp(np.log(wide)), 1.9 * np.ptp(np.log(f0)))

    def test_whole_notes_and_glide(self):
        f0 = self.track(pitch_mode='notes')
        st = 12 * np.log2(f0 / 440.0)
        self.assertTrue(np.allclose(st, np.round(st), atol=1e-9))
        g = self.track(pitch_mode='glide', glide_time=40)
        st = 12 * np.log2(g / 440.0)
        self.assertFalse(np.allclose(st, np.round(st), atol=1e-6))   # between the notes while it glides
        self.assertLess(float(np.max(np.abs(np.diff(st)))), 0.05)    # no jumps

    def test_vibrato_waits(self):
        base = self.track()
        vib = self.track(vibrato_on=True, vibrato_depth=50, vibrato_delay=0.1)
        cents = 1200 * np.log2(vib / base)
        on = np.nonzero(self.sc['AV'] > 0.25)[0][0]
        self.assertLess(float(np.max(np.abs(cents[on:on + int(0.09 * self.fs)]))), 1e-6)
        self.assertGreater(float(np.max(np.abs(cents))), 45)
        self.assertLessEqual(float(np.max(np.abs(cents))), 50 + 1e-6)

    def test_smooth_vibrato_from_the_start(self):
        e = W.to_engine(voice('Smooth'))
        self.assertEqual(e['vibrato'], 6.0)
        self.assertNotIn('vibrato_delay', e)            # the plain vibrato of the first round
        e = W.to_engine(voice('Smooth', pitch_mode='notes'))
        self.assertIn('vibrato_delay', e)               # on top of the notes

    def test_arpeggio(self):
        base = self.track(pitch_mode='notes')
        arp = self.track(pitch_mode='notes', arpeggio='major', arpeggio_rate=50)
        cents = np.round(1200 * np.log2(arp / base))
        self.assertEqual(set(np.unique(cents).tolist()), {0.0, 400.0, 700.0})

    def test_creak_at_the_ends_of_phrases(self):
        reg = engine.creak_region(self.sc, self.fs)
        f0 = self.track(creak_on=True, creak=100)
        full = reg > 0.999
        self.assertTrue(full.any())
        self.assertLess(float(np.max(f0[full])), 48 * 2 ** (300 / 1200) + 1e-6)
        self.assertTrue(np.allclose(f0[reg == 0], self.track()[reg == 0]))
        # only where the voice sounds; at full strength where each phrase reaches its pause, and over its
        # last 0.35 s of voice
        voiced = self.sc['AV'] > 0.3
        self.assertFalse(np.any(reg[~voiced]))
        pauses = [a for (a, b), inf in zip(self.sc['spans'], self.sc['infos']) if inf[0] == 'Q' and a > 0]
        prev = 0
        for pause in pauses:
            last = int(np.nonzero(voiced[:pause])[0][-1])
            self.assertGreater(reg[last], 0.999)
            first = prev + int(np.nonzero(reg[prev:pause])[0][0])
            self.assertLessEqual(int(np.sum(voiced[first:pause])), int(0.35 * self.fs))
            prev = pause

    def test_shaky(self):
        base = self.track()
        sh = self.track(shaky_on=True, shaky=100)
        cents = 1200 * np.log2(sh / base)
        self.assertGreater(float(np.std(cents)), 30)


class TestSettings(unittest.TestCase):
    def test_params(self):
        keys = [p.key for p in W.PARAMS]
        self.assertEqual(len(keys), len(set(keys)))
        groups = {g for g, _ in W.GROUPS}
        for p in W.PARAMS:
            with self.subTest(param=p.key):
                self.assertIn(p.group, groups)
                self.assertTrue(p.help and p.label)
                self.assertIn(p.kind, ('choice', 'int', 'float', 'bool'))
                if p.kind == 'choice':
                    self.assertIn(p.default, [v for v, _ in p.choices])
                elif p.kind in ('int', 'float'):
                    self.assertTrue(p.lo <= p.default <= p.hi)
        for name in W.preset_names():
            self.assertEqual(set(W.preset(name)), set(keys))
            self.assertTrue(set(W.PRESETS[name]) <= set(keys), name)

    def test_validate(self):
        v = W.validate({'pitch': 5, 'intonation': 75.6, 'method': 'Vocoder', 'rate': '16000', 'reader': 'Mary',
                        'echo_on': 'on', 'glitch_on': 0})
        self.assertEqual((v['pitch'], v['intonation'], v['method'], v['rate'], v['reader']),
                         (40.0, 76, 'vocoder', 16000, 'mary'))
        self.assertIs(v['echo_on'], True)
        self.assertIs(v['glitch_on'], False)
        self.assertEqual(W.validate({'pitch': 1e6})['pitch'], 400.0)
        for bad in ({'method': 'laser'}, {'pitch': 'high'}, {'pitch': float('nan')}, {'echo_on': 'maybe'},
                    {'rate': 12345}, {'pitch': True}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                W.validate(bad)
        self.assertNotIn('nope', W.validate({'nope': 1}))
        with self.assertRaises(ValidationError):
            W.validate({'nope': 1}, strict=True)
        with self.assertRaises(ValidationError):
            W.validate([1, 2])

    def test_lfo_depth_in_the_targets_unit(self):
        v = W.validate({'lfo1_target': 'filter', 'lfo1_depth': 50})
        self.assertEqual(v['lfo1_depth'], 4.0)
        e = W.to_engine(v)
        self.assertEqual(e['lfo']['target'], 'filter')
        self.assertEqual(e['lfo']['depth'], 4.0)
        e = W.to_engine({'lfo2_target': 'pulse_width', 'lfo2_depth': 20})
        self.assertEqual((e['lfo2']['target'], e['lfo2']['depth']), ('duty', 0.2))
        self.assertNotIn('lfo', e)
        for target, (unit, hi, default) in W.LFO_DEPTH.items():
            self.assertLessEqual(default, hi, target)

    def test_engine_settings(self):
        e = W.to_engine(voice('Robot'))
        self.assertEqual((e['ring'], e['ring_depth'], e['comb'], e['comb_fb']), (38.0, 0.85, 0.009, 0.5))
        e = W.to_engine(voice(hiss='chip_metallic'))
        self.assertEqual((e['noise'], e['short_noise']), ('lfsr_short', True))
        e = W.to_engine(voice(shaky_on=True, shaky=55))
        self.assertEqual(e['shaky'], 0.55)
        self.assertNotIn('shaky', W.to_engine(voice(shaky=55)))
        self.assertNotIn('creak', W.to_engine(voice(creak_on=True, creak=0)))

    def test_describe(self):
        self.assertEqual(W.describe(voice()), 'Formant filters (classic), 11025 Hz, pitch 105 Hz')
        self.assertIn('ring modulator, tin can', W.describe(voice('Robot')))


class TestApplies(unittest.TestCase):
    """applies(): what the program greys out must really do nothing."""

    @staticmethod
    def other(p, value):
        if p.kind == 'bool':
            return not value
        if p.kind == 'choice':
            return next(v for v, _ in p.choices if v != value)
        return p.hi if value != p.hi else p.lo

    def test_what_does_not_apply_changes_nothing(self):
        ln = line()
        for name in ('Classic', 'Smooth', 'Chip', 'Vocoder', 'Alien'):
            base = voice(name)
            ref, _ = W.render(ln, base)
            on = W.applies(base)
            off = [p for p in W.PARAMS if not on[p.key]]
            self.assertGreater(len(off), 20, name)
            for p in off:
                with self.subTest(preset=name, setting=p.key):
                    pcm, _ = W.render(ln, dict(base, **{p.key: self.other(p, base[p.key])}))
                    self.assertTrue(np.array_equal(pcm, ref))

    def test_the_way_of_making_vowels_decides(self):
        on = W.applies(voice())
        self.assertEqual((on['buzz'], on['chip_wave'], on['vocoder_chord'], on['pulse_width']),
                         (True, False, False, False))
        on = W.applies(voice('Arcade'))
        self.assertEqual((on['buzz'], on['chip_wave'], on['pulse_width'], on['glide_time'], on['lfo1_depth']),
                         (False, True, True, True, True))
        on = W.applies(voice('Vocoder'))
        self.assertEqual((on['buzz'], on['vocoder_bands'], on['formants']), (False, True, True))
        on = W.applies(voice(echo_on=True))
        self.assertTrue(on['echo_delay'] and on['echo_mix'])
        self.assertFalse(W.applies(voice())['echo_delay'])
        self.assertFalse(all(W.applies(voice()).values()))


class TestAdjustable(unittest.TestCase):
    """adjustable(): what the program lets you change (a tool's settings switch it on); switch_on_value()."""

    def test_a_tools_settings_can_be_changed_while_it_is_off(self):
        v = voice()
        on, ad = W.applies(v), W.adjustable(v)
        for tool, key in W.TOOLS.items():
            self.assertFalse(W.tool_on(v, tool), tool)
            for p in W.PARAMS:
                if p.tool == tool and p.key != key:
                    self.assertFalse(on[p.key], p.key)
                    self.assertTrue(ad[p.key], p.key)
        for key in ('chip_wave', 'chip_frames', 'vocoder_bands', 'pulse_width', 'glide_time'):
            self.assertFalse(ad[key], key)              # another way of making vowels, another pitch mode

    def test_every_preset(self):
        for name in W.preset_names():
            v = W.preset(name)
            on, ad = W.applies(v), W.adjustable(v)
            for p in W.PARAMS:
                with self.subTest(preset=name, setting=p.key):
                    if on[p.key]:
                        self.assertTrue(ad[p.key])      # what changes the sound can always be changed
                    elif ad[p.key]:                     # else only a setting of a tool that is off
                        self.assertTrue(p.tool and W.TOOLS[p.tool] != p.key and not W.tool_on(v, p.tool))
                        sw = W.TOOLS[p.tool]
                        self.assertTrue(W.applies(dict(v, **{sw: W.switch_on_value(p.tool)}))[p.key])

    def test_a_tool_that_cannot_work_stays_greyed_out(self):
        ad = W.adjustable(voice('Chip'))                # formant oscillators: no growl
        self.assertEqual((ad['growl_on'], ad['growl'], ad['vibrato_depth']), (False, False, True))

    def test_switch_on_value(self):
        for tool, key in W.TOOLS.items():
            with self.subTest(tool=tool):
                self.assertTrue(W.tool_on(W.validate(voice(**{key: W.switch_on_value(tool)})), tool))
        self.assertEqual((W.switch_on_value('lfo1'), W.switch_on_value('arpeggio')), ('pitch', 'major'))
        self.assertIs(W.switch_on_value('echo'), True)


class TestDocs(unittest.TestCase):
    def test_every_setting_and_preset_is_documented(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'docs', 'WAVESYNTH.md')
        with open(path, encoding='utf-8') as f:
            text = f.read()
        self.assertEqual([p.key for p in W.PARAMS if '`%s`' % p.key not in text], [])
        self.assertEqual([n for n in W.preset_names() if '| %s |' % n not in text], [])


class TestVoiceFiles(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'tin man' + W.VOICE_EXT)
            v = voice('Robot', pitch=80.0, echo_on=True)
            W.save_voice(path, v, 'Tin man')
            back, name = W.load_voice(path)
            self.assertEqual((back, name), (v, 'Tin man'))
            W.save_voice(path, v)
            self.assertEqual(W.load_voice(path)[1], 'tin man')       # no name: the file's name
            self.assertFalse(os.path.exists(path + '.tmp'))

    def test_newer_and_broken_files(self):
        good = json.loads(W.voice_to_json(voice()))
        newer = dict(good, settings=dict(good['settings'], laser_eyes=True))
        newer['settings'].pop('pitch')
        v, _ = W.voice_from_json(json.dumps(newer))
        self.assertNotIn('laser_eyes', v)
        self.assertEqual(v['pitch'], W.PARAM['pitch'].default)
        for bad in ('not json', json.dumps([1]), json.dumps(dict(good, format='other')),
                    json.dumps(dict(good, version=2)), json.dumps(dict(good, settings=None))):
            with self.subTest(bad=bad[:30]), self.assertRaises(FormatError):
                W.voice_from_json(bad)


class TestBuildingBlocks(unittest.TestCase):
    @staticmethod
    def gain(fn, f, fs=16000):
        t = np.arange(int(0.5 * fs)) / fs
        x = np.sin(2 * np.pi * f * t)
        y = fn(x)
        k = len(x) // 2
        return 20 * math.log10(float(np.std(y[k:])) / float(np.std(x[k:])))

    def test_filter(self):
        fs = 16000
        lp = lambda x: dsp.svf(x, fs, 1000.0, 1 / math.sqrt(2), 'lowpass')
        self.assertAlmostEqual(self.gain(lp, 1000), -3.0, delta=0.3)
        self.assertAlmostEqual(self.gain(lp, 100), 0.0, delta=0.2)
        self.assertLess(self.gain(lp, 4000), -20)
        hp = lambda x: dsp.svf(x, fs, 1000.0, 1 / math.sqrt(2), 'highpass')
        self.assertAlmostEqual(self.gain(hp, 1000), -3.0, delta=0.3)
        self.assertLess(self.gain(hp, 250), -20)
        bp = lambda x: dsp.svf(x, fs, 1500.0, 2.0, 'bandpass')
        self.assertAlmostEqual(self.gain(bp, 1500), 0.0, delta=0.2)
        notch = lambda x: dsp.svf(x, fs, 1500.0, 1.0, 'notch')
        self.assertLess(self.gain(notch, 1500), -30)
        res = lambda x: dsp.svf(x, fs, 1000.0, 5.0, 'lowpass')
        self.assertAlmostEqual(self.gain(res, 1000), 20 * math.log10(5.0), delta=0.5)
        with self.assertRaises(ValueError):
            dsp.svf(np.zeros(10), fs, 1000.0, 1.0, 'comb')

    def test_lfo_shapes(self):
        rng = np.random.default_rng(1)
        for shape in dsp.LFO_SHAPES:
            w = dsp.lfo_wave(shape, 4.0, 8000, 8000, rng)
            self.assertLessEqual(float(np.max(np.abs(w))), 1.0 + 1e-12, shape)
        sq = dsp.lfo_wave('square', 4.0, 8000, 8000, rng)
        self.assertEqual(set(np.unique(sq).tolist()), {-1.0, 1.0})
        rnd = dsp.lfo_wave('random', 4.0, 8000, 8000, rng)
        self.assertEqual(len(np.unique(rnd[:2000])), 1)    # held for a whole cycle
        with self.assertRaises(ValueError):
            dsp.lfo_wave('wobble', 1.0, 10, 8000, rng)

    def test_semitones(self):
        f = dsp.quantize_semitones(np.array([440.0, 452.0, 466.0, 100.0]))
        st = 12 * np.log2(f / 440.0)
        self.assertTrue(np.allclose(st, np.round(st)))
        self.assertEqual(f[0], 440.0)

    def test_noises_and_waves(self):
        rng = np.random.default_rng(1)
        for kind in dsp.NOISES:
            x = dsp.noise(kind, 4000, 16000, rng)
            self.assertEqual(len(x), 4000)
            self.assertGreater(float(np.std(x)), 0.2, kind)
        f0 = np.full(1600, 100.0)
        for kind in dsp.SOURCES:
            y = dsp.source_wave(kind, f0, 16000)
            self.assertEqual(len(y), 1600)
            self.assertEqual(bool(np.any(y)), kind != 'none', kind)
        with self.assertRaises(ValueError):
            dsp.noise('pink', 10, 16000, rng)


if __name__ == '__main__':
    unittest.main()
