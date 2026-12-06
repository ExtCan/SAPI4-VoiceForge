"""Tests for the emotion styles of Laughter, Hysterical, Crying and Deranged (voiceforge.fx.emotion,
round 4): the line analysis (phrases, syllables, text), all twelve styles on a synthetic line,
determinism, intensity, the 1.0.0 entries (the classic style), the position map and the moved
events, the chain parts around a style (fx.apply_ex), the syllable kit file and its fallback, the
presets and the Fantasia X chain check. Pure Python, no engines."""
import json
import os
import shutil
import unittest

import numpy as np

from tests import make_test_work_dir
from voiceforge import fantasiax, fx
from voiceforge.errors import ValidationError
from voiceforge.fx import emotion
from voiceforge.fx import measure as M
from voiceforge.fx.compiler import compile_chain
from voiceforge.fx.emotion.core import active_rms
from voiceforge.fx.emotion.kit import KIT_PITCHES, KIT_SYLLABLES, Kit
from voiceforge.fx.emotion.line import Line, clean_text, punctuation_shares
from voiceforge.fx.stages import Ctx

SR = 11025
TEXT = 'One two three, four five. Six seven eight.'
NEW_STYLES = [(e, s) for e, styles in emotion.STYLES.items() for s in styles if s != emotion.CLASSIC]


def syllable(sr, f0, seconds, rise):
    v = M.synth_vowel(sr, f0, seconds, f0_curve=lambda t: f0 * (1.0 + rise * t / seconds))
    return v * np.sin(np.pi * (np.arange(len(v)) + 0.5) / len(v)) ** 0.6


def synth_line(sr=SR, seed=1):
    """Three phrases of 3, 2 and 3 syllables on a falling melody (about 120 Hz): the syllables are
    40 ms apart, the phrases 340 ms; a little noise under it all. 2.9 s."""
    rng = np.random.default_rng(seed)
    parts = [np.zeros(int(0.1 * sr))]
    f0 = 135.0
    for count in (3, 2, 3):
        for k in range(count):
            parts.append(syllable(sr, f0, 0.16 + 0.04 * k, 0.06))
            parts.append(np.zeros(int(0.04 * sr)))
            f0 *= 0.96
        parts.append(np.zeros(int(0.3 * sr)))
    x = np.concatenate(parts) * 0.8
    return x + rng.normal(0.0, 1e-4, len(x))


def line_events(x, sr):
    """A word event at every syllable start, a mark at the end and the text (as an engine gives them)."""
    starts = np.flatnonzero((np.abs(x[1:]) > 0.01) & (np.abs(x[:-1]) <= 0.01))
    words = []
    for p in starts:
        if not words or p - words[-1] > 0.1 * sr:
            words.append(int(p))
    ev = [{'type': 'text', 'pos': 0, 'text': TEXT}]
    ev += [{'type': 'word', 'pos': p, 'text': 'w%d' % i} for i, p in enumerate(words)]
    ev.append({'type': 'mark', 'pos': len(x) - 10, 'text': '7'})
    return ev


def monotonic(v):
    return all(b >= a for a, b in zip(v, v[1:]))


class TestLine(unittest.TestCase):
    def test_text_helpers(self):
        self.assertEqual(clean_text('\\Pit=120\\Hello, \\Spd=50\\world.'), 'Hello, world.')
        self.assertEqual(punctuation_shares('Hello, world.'), [6 / 13])      # the last mark ends the text
        self.assertEqual(punctuation_shares('\\Vol=2\\Hi! Yes'), [3 / 7])
        self.assertEqual(punctuation_shares(''), [])
        self.assertEqual(punctuation_shares('3.14 and 2,5'), [])               # no space after: not a break

    def test_phrases_and_syllables(self):
        for sr in (8000, 11025, 22050):
            x = synth_line(sr)
            with self.subTest(sr=sr):
                ln = Line(x, sr)                     # no text: the pauses of 150 ms or more
                self.assertTrue(ln.ok)
                self.assertEqual(len(ln.spans), 3)
                self.assertEqual([len(ln.nuclei_in(k)) for k in range(3)], [3, 2, 3])
                self.assertAlmostEqual(ln.fref, 120.0, delta=6.0)
                self.assertLess(ln.p5, ln.fref)
                self.assertEqual(Line(x, sr, TEXT).pauses, ln.pauses)              # the text agrees
                self.assertEqual(len(Line(x, sr, 'One two three four, five six seven eight').spans), 2)
                self.assertEqual(len(Line(x, sr, 'one two three four five six seven eight').spans), 1)

    def test_no_voice(self):
        for x in (np.zeros(SR), np.zeros(0), np.full(SR, 0.2)):
            self.assertFalse(Line(x, SR).ok)


class TestStyles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.x = synth_line()
        cls.out = {}
        for effect, style in NEW_STYLES:
            cls.out[effect, style] = emotion.perform(cls.x, SR, effect, style, text=TEXT, seed=5)

    def test_every_style_performs(self):
        x = self.x
        self.assertEqual(len(NEW_STYLES), 12)
        for (effect, style), (y, pm) in self.out.items():
            with self.subTest(effect=effect, style=style):
                self.assertTrue(np.all(np.isfinite(y)))
                self.assertGreater(len(y), 2 * len(x))         # the laughs, sobs and breaths, held words
                self.assertLess(len(y), 6 * len(x))
                self.assertLess(float(np.max(np.abs(y))), 0.98)
                self.assertAlmostEqual(active_rms(y, SR) / active_rms(x, SR), 1.0, delta=0.02)
                self.assertEqual((pm.n_in, pm.n_out), (len(x), len(y)))
                outs = [pm.map(p) for p in range(0, len(x) + 1, 97)]
                self.assertTrue(monotonic(outs))
                self.assertGreaterEqual(outs[0], 0.0)
                self.assertLessEqual(outs[-1], len(y))
                self.assertTrue(monotonic([v for s in pm.segs for v in s[2:]]))

    def test_styles_differ(self):
        ys = [y for y, _ in self.out.values()]
        for i in range(len(ys)):
            for j in range(i + 1, len(ys)):
                self.assertFalse(len(ys[i]) == len(ys[j]) and np.allclose(ys[i], ys[j]))

    def test_deterministic(self):
        for effect, style in (('laughter', 'belly laugh'), ('hysterical', 'giggle fit'), ('deranged', 'manic')):
            with self.subTest(style=style):
                y, pm = emotion.perform(self.x, SR, effect, style, text=TEXT, seed=5)
                y0, pm0 = self.out[effect, style]
                self.assertTrue(np.array_equal(y, y0))
                self.assertEqual(pm.segs, pm0.segs)
                y2, _ = emotion.perform(self.x, SR, effect, style, text=TEXT, seed=6)
                self.assertFalse(len(y2) == len(y) and np.array_equal(y2, y))
                y3, _ = emotion.perform(self.x, SR, effect, style, text=TEXT, seed=5, eff=2)  # chain index
                self.assertFalse(len(y3) == len(y) and np.array_equal(y3, y))

    def test_intensity_keeps_the_timing(self):
        y100, pm100 = self.out['crying', 'sobbing']
        for k in (0.0, 50.0, 150.0, 200.0):
            with self.subTest(intensity=k):
                y, pm = emotion.perform(self.x, SR, 'crying', 'sobbing', k, TEXT, seed=5)
                self.assertTrue(np.all(np.isfinite(y)))
                self.assertEqual(len(y), len(y100))
                self.assertEqual(pm.segs, pm100.segs)
                self.assertFalse(np.array_equal(y, y100))

    def test_other_rates(self):
        for sr, style in ((8000, ('crying', 'tearful')), (22050, ('hysterical', 'wheezing')),
                          (16000, ('deranged', 'creepy'))):
            with self.subTest(sr=sr):
                x = synth_line(sr)
                y, pm = emotion.perform(x, sr, *style, text=TEXT, seed=1)
                self.assertTrue(np.all(np.isfinite(y)))
                self.assertGreater(len(y), 2 * len(x))
                self.assertEqual(pm.n_out, len(y))

    def test_unchanged_without_a_style_or_a_voice(self):
        x = self.x
        for effect, style in (('crying', 'classic'), ('echo', 'sobbing'), ('crying', 'nope')):
            y, pm = emotion.perform(x, SR, effect, style)
            self.assertTrue(np.array_equal(y, x))
            self.assertEqual(pm.map(1234), 1234)
        for sig in (np.zeros(SR), np.zeros(0), np.full(SR // 2, 0.2)):
            y, pm = emotion.perform(sig, SR, 'laughter', 'belly laugh', text=TEXT)
            self.assertTrue(np.array_equal(y, sig))
            self.assertEqual(pm.n_out, len(sig))


class TestPosMap(unittest.TestCase):
    def test_map(self):
        pm = emotion.PosMap([(0, 100, 0, 100), (100, 100, 100, 150), (100, 200, 150, 350)], 200, 350)
        self.assertEqual(pm.map(50), 50)
        self.assertEqual(pm.map(100), 100)            # an insert's position: its first occurrence (before it)
        self.assertEqual(pm.map(150), 250)            # stretched to twice its length
        self.assertEqual(pm.map(200), 350)
        self.assertEqual(pm.map_pos(201), 350)        # clipped to the output
        self.assertEqual(pm.map_pos(-5), 0)
        self.assertEqual(pm.map_right(100), 150)      # just after the insert
        self.assertEqual(pm.map_right(150), 250)
        self.assertIs(pm.then(emotion.PosMap.identity(350)), pm)
        self.assertEqual(emotion.PosMap.identity(200).then(pm).segs, pm.segs)
        both = pm.then(emotion.PosMap([(0, 350, 0, 700)], 350, 700))
        self.assertEqual((both.map(150), both.n_in, both.n_out), (500, 200, 700))
        idn = emotion.PosMap.identity(10)
        self.assertEqual((idn.map(3), idn.map(12)), (3, 12))
        self.assertTrue(idn.is_identity() and not pm.is_identity())

    def test_then_composes(self):
        a = emotion.PosMap([(0, 100, 0, 100), (100, 100, 100, 150), (100, 200, 150, 350)], 200, 350)
        others = (emotion.PosMap([(0, 120, 0, 60), (120, 120, 60, 90), (120, 350, 90, 550)], 350, 550),  # insert inside a's
                  emotion.PosMap([(0, 60, 0, 60), (60, 60, 60, 80), (60, 350, 80, 370)], 350, 370),     # inside a segment
                  emotion.PosMap([(0, 100, 0, 100), (100, 100, 100, 130), (100, 350, 130, 380)], 350, 380),  # at a's insert
                  emotion.PosMap([(-20, 0, 0, 10), (0, 350, 10, 360), (350, 350, 360, 400)], 350, 400))  # ends
        for b in others:
            c = a.then(b)
            self.assertEqual((c.n_in, c.n_out), (200, b.n_out))
            for p in np.linspace(-3.0, 203.0, 825):
                self.assertAlmostEqual(c.map(p), b.map(a.map(p)), places=9, msg=(p, b.segs))
            self.assertTrue(monotonic([v for s in c.segs for v in s[2:]]))
        c = a.then(others[1])
        self.assertIn((60.0, 60.0, 60.0, 80.0), c.segs)      # the second map's insert stays an insert
        self.assertEqual((c.map(60), c.map_right(60)), (60.0, 80.0))

    def test_move_events(self):
        pm = emotion.PosMap([(0, 100, 0, 100), (100, 100, 100, 150), (100, 200, 150, 350)], 200, 350)
        evs = fx.normalize_events([{'type': 'word', 'pos': 30, 'text': 'a'}, {'type': 'word', 'pos': 150, 'text': 'b'},
                                   {'type': 'mark', 'pos': 199, 'text': '3'}])
        moved = pm.move_events(evs)
        self.assertEqual([e.pos for e in moved], [30, 250, 348])
        self.assertEqual([(e.type, e.text) for e in moved], [(e.type, e.text) for e in evs])
        self.assertEqual(pm.move_events([{'pos': 150, 'type': 'word'}]), [{'pos': 250, 'type': 'word'}])
        with self.assertRaises(TypeError):
            pm.move_events([150])


class TestChains(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.x = synth_line()
        cls.ev = line_events(cls.x, SR)

    def test_apply_ex_parts_and_events(self):
        """The streaming effects before the style run on the input, the style on the whole line, the
        rest on the longer line with the moved events and their own chain index (random streams)."""
        x, seed = self.x, 77
        chain = [{'effect': 'rasp', 'jitter': 4.0}, {'effect': 'laughter', 'style': 'between words'},
                 {'effect': 'whisperize', 'amount': 30.0}, {'effect': 'hysterical', 'style': 'classic'}]
        y, pm = fx.apply_ex(x, SR, chain, events=self.ev, seed=seed)
        evs = fx.normalize_events(self.ev)
        ctx = Ctx(SR, seed, evs, TEXT, None)
        a = x
        for st in compile_chain(chain[:1], SR, seed, evs):
            a = st.run(a, ctx)
        b, m = emotion.perform(a, SR, 'laughter', 'between words', 100.0, TEXT, None, seed, 1)
        evs2 = fx.normalize_events(m.move_events(evs))
        for st in compile_chain(chain[2:], SR, seed, evs2, eff_base=2):
            b = st.run(b, Ctx(SR, seed, evs2, TEXT, None))
        self.assertTrue(np.array_equal(y, b))
        self.assertEqual(pm.segs, m.segs)
        words = [e for e in evs2 if e.type == fx.EV_WORD]
        self.assertTrue(monotonic([e.pos for e in words]))
        self.assertEqual([e.pos for e in words], [pm.map_pos(e.pos) for e in evs if e.type == fx.EV_WORD])
        self.assertTrue(all(0 <= e.pos <= len(y) for e in evs2))
        # int16 apply: the same longer output
        pcm = fx.apply(fx.to_int16(x), SR, chain, events=self.ev, seed=seed)
        self.assertEqual(len(pcm), len(y))
        # the text comes from the engine's text events when it is not given
        no_text = [e for e in self.ev if e['type'] != 'text']
        y2, _ = fx.apply_ex(x, SR, chain, events=no_text, seed=seed, text=TEXT)
        self.assertTrue(np.array_equal(y, y2))

    def test_two_styles_compose(self):
        chain = [{'effect': 'crying', 'style': 'tearful'}, {'effect': 'deranged', 'style': 'manic'}]
        y, pm = fx.apply_ex(self.x, SR, chain, events=self.ev, seed=3)
        y1, m1 = emotion.perform(self.x, SR, 'crying', 'tearful', 100.0, TEXT, None, 3, 0)
        y2, m2 = emotion.perform(y1, SR, 'deranged', 'manic', 100.0, TEXT, None, 3, 1)
        self.assertTrue(np.array_equal(y, y2))
        self.assertGreater(len(y), len(y1))
        self.assertEqual((pm.n_in, pm.n_out), (len(self.x), len(y)))
        for p in range(0, len(self.x) + 1, 101):
            self.assertAlmostEqual(pm.map(p), m2.map(m1.map(p)), delta=1e-6)
        self.assertTrue(monotonic([pm.map(p) for p in range(0, len(self.x), 101)]))

    def test_streaming_chains_are_unchanged(self):
        chain = [{'effect': 'crying', 'intensity': 80}, {'effect': 'echo'}]
        self.assertFalse(fx.changes_length(chain))
        y, pm = fx.apply_ex(self.x, SR, chain, events=self.ev)
        self.assertEqual(len(y), len(self.x))
        self.assertEqual(pm.segs, emotion.PosMap.identity(len(self.x)).segs)
        self.assertTrue(np.array_equal(y, fx.apply_float(self.x, SR, chain, events=self.ev)))
        self.assertFalse(fx.changes_length([{'effect': 'crying', 'style': 'sobbing', 'enabled': False}]))
        self.assertTrue(fx.changes_length([{'effect': 'echo'}, {'effect': 'laughter'}]))


class TestSpecs(unittest.TestCase):
    def test_style_parameter(self):
        for effect, styles in emotion.STYLES.items():
            sp = fx.EFFECTS[effect]
            self.assertEqual(sp.params[0].key, 'style')
            self.assertEqual(tuple(sp.params[0].choices), styles)
            self.assertEqual(sp.params[0].default, styles[0])
            ip = [p for p in sp.params if p.key == 'intensity'][0]
            self.assertEqual((ip.min, ip.max, ip.default), (0, 150, 100))
        self.assertNotIn(emotion.CLASSIC, emotion.STYLES['laughter'])
        self.assertTrue(fx.EFFECTS['laughter'].live)          # Fantasia X runs it on whole utterances
        self.assertEqual(fx.effect_name('laugh'), 'hysterical')

    def test_legacy_entries_are_classic(self):
        v = fx.validate_effect
        self.assertEqual((v({'effect': 'crying', 'intensity': 80})['style'],
                          v({'effect': 'crying', 'intensity': 80})['intensity']), ('classic', 80))
        e = v({'effect': 'hysterical', 'laugh_rate': 5})
        self.assertEqual((e['style'], e['intensity'], e['laugh_rate']), ('classic', 70.0, 5))
        self.assertEqual(v({'effect': 'crying', 'sob_rate': 2})['intensity'], 70.0)
        self.assertEqual(v({'effect': 'deranged', 'range': 9})['style'], 'classic')
        self.assertEqual(v({'effect': 'deranged', 'glide': 20})['intensity'], 100)
        # a new entry: the new default style, its own values
        self.assertEqual(v({'effect': 'crying'})['style'], 'sobbing')
        self.assertEqual(v({'effect': 'laugh'})['style'], 'losing it')
        e = v({'effect': 'crying', 'style': 'tearful', 'intensity': 80})
        self.assertEqual((e['style'], e['intensity']), ('tearful', 80))
        with self.assertRaises(ValidationError):
            v({'effect': 'crying', 'style': 'giggle fit'})
        # what a saved chain writes keeps its style
        for chain in ([{'effect': 'crying', 'intensity': 80}], [{'effect': 'laughter', 'style': 'belly laugh'}]):
            back = fx.validate_chain(fx.chain_from_json(fx.chain_to_json(chain)))
            self.assertEqual(back[0]['style'], fx.validate_effect(chain[0])['style'])
            self.assertIn('"style"', fx.chain_to_json(chain))

    def test_presets(self):
        # the 1.0.0 names play each effect's main style; their 1.0.0 chains are kept as '<name> (1.0)'
        main = {'Laughing': ('laughter', 'between words'), 'Hysterical': ('hysterical', 'losing it'),
                'Crying': ('crying', 'sobbing'), 'Deranged': ('deranged', 'unhinged')}
        old = {'Laughing': [{'effect': 'hysterical', 'intensity': 100, 'laugh_rate': 5.0}],
               'Hysterical': [{'effect': 'hysterical', 'intensity': 70}],
               'Crying': [{'effect': 'crying', 'intensity': 80}],
               'Deranged': [{'effect': 'deranged', 'range': 9, 'glide': 50, 'wobble': 2, 'interval': 280},
                            {'effect': 'tremolo', 'depth': 15, 'rate': 6}]}
        for name, (effect, style) in main.items():
            e = fx.validate_effect(fx.preset_chain(name)[0])
            self.assertEqual((e['effect'], e['style']), (effect, style), name)
            classic = fx.preset_chain(name + ' (1.0)')
            self.assertFalse(fx.changes_length(classic), name)
            self.assertEqual(fx.chain_to_json(classic), fx.chain_to_json(old[name]), name)   # the 1.0.0 sound
        styled = [n for n in fx.PRESETS if fx.changes_length(fx.preset_chain(n))]
        self.assertEqual(len(styled), 12)
        got = sorted((fx.validate_effect(fx.preset_chain(n)[0])['effect'], fx.validate_effect(fx.preset_chain(n)[0])['style'])
                     for n in styled)
        self.assertEqual(got, sorted(NEW_STYLES))
        for n in styled:
            self.assertEqual(fx.preset(n)['events'], '')               # they need the text only

    def test_fantasiax_chain_check(self):
        # the styles run live (Fantasia X holds each utterance), at most MAX_LIVE_STYLES in one chain
        for chain in ([{'effect': 'crying', 'style': 'tearful'}], [{'effect': 'deranged'}], [{'effect': 'laughter'}],
                      [{'effect': 'crying', 'intensity': 80}], [{'effect': 'hysterical', 'style': 'classic'}],
                      json.loads(fx.chain_to_json(fx.preset_chain('Deranged'))),
                      [{'effect': 'laughter'}, {'effect': 'echo'}, {'effect': 'crying', 'style': 'bawling'}]):
            self.assertEqual(fantasiax.chain_problems(chain), [], chain)
        self.assertTrue(fantasiax.needs_kit([{'effect': 'echo'}, {'effect': 'laughter'}]))
        self.assertFalse(fantasiax.needs_kit([{'effect': 'crying', 'intensity': 80}]))
        self.assertFalse(fantasiax.needs_kit([{'effect': 'passthrough'}]))
        many = [{'effect': 'laughter'}] * (fantasiax.MAX_LIVE_STYLES + 1)
        self.assertTrue(any('at most %d' % fantasiax.MAX_LIVE_STYLES in p for p in fantasiax.chain_problems(many)))


class TestKit(unittest.TestCase):
    def setUp(self):
        self.dir = make_test_work_dir('vf_kit_')
        self.addCleanup(shutil.rmtree, self.dir, True)

    def make_kit(self, sr=SR):
        kit = Kit(sr)
        for syl, _ in KIT_SYLLABLES[:3]:
            for p in KIT_PITCHES[:2]:
                kit.add(syl, p, M.synth_vowel(sr, p * 0.9, 0.2), p * 0.9)
        kit.add('oo', 330, M.synth_vowel(sr, 300.0, 0.03), 300.0)          # too short for best()
        return kit

    def test_save_load(self):
        kit = self.make_kit()
        path = os.path.join(self.dir, 'voice.vfkit')
        kit.save(path)
        self.assertFalse(os.path.exists(path + '.tmp'))
        k2 = Kit.load(path)
        self.assertEqual((k2.sr, len(k2)), (SR, len(kit)))
        for key, (v, f0) in kit.entries.items():
            self.assertTrue(np.array_equal(k2.entries[key][0], v))
            self.assertEqual(k2.entries[key][1], f0)
        v, f0 = k2.vowel('he', 170)
        self.assertEqual(f0, 153.0)
        self.assertEqual(k2.vowel('he', 200)[1], 153.0)          # nearest pitch
        self.assertEqual(k2.vowel('aw', 120)[1], 108.0)          # no such syllable: any, nearest pitch
        self.assertEqual(k2.best('hi', 115.0)[1], 108.0)
        self.assertEqual(k2.best('oo', 300.0)[1], 300.0)         # short, but the only 'oo'
        self.assertEqual(k2.best('ah', 300.0)[1], 153.0)         # no 'ah': the long vowels first

    def test_damaged_files(self):
        path = os.path.join(self.dir, 'voice.vfkit')
        self.make_kit().save(path)
        with open(path, 'rb') as fh:
            data = fh.read()
        for k, bad in enumerate((b'nope', data[:12], data[:40], data[:-7], b'VFKT' + b'\x02' + data[5:])):
            p = os.path.join(self.dir, 'bad%d.vfkit' % k)
            with open(p, 'wb') as fh:
                fh.write(bad)
            with self.assertRaises(ValueError):
                Kit.load(p)
        x = synth_line()
        ref = emotion.perform(x, SR, 'laughter', 'through words', text=TEXT)[0]
        for kit in (os.path.join(self.dir, 'bad3.vfkit'), os.path.join(self.dir, 'missing.vfkit'), Kit(SR),
                    self.make_kit(22050)):
            y = emotion.perform(x, SR, 'laughter', 'through words', text=TEXT, kit=kit)[0]   # the line's own vowel
            self.assertTrue(np.array_equal(y, ref))

    def test_kit_changes_the_sound(self):
        x = synth_line()
        path = os.path.join(self.dir, 'voice.vfkit')
        self.make_kit().save(path)
        a = emotion.perform(x, SR, 'hysterical', 'giggle fit', text=TEXT)[0]
        b = emotion.perform(x, SR, 'hysterical', 'giggle fit', text=TEXT, kit=path)[0]
        c = emotion.perform(x, SR, 'hysterical', 'giggle fit', text=TEXT, kit=Kit.load(path))[0]
        self.assertFalse(len(a) == len(b) and np.array_equal(a, b))
        self.assertTrue(np.array_equal(b, c))

    def test_from_line_and_render(self):
        ln = Line(synth_line(), SR)
        kit = Kit.from_line(ln)
        self.assertEqual((list(kit.entries), kit.source), ([('ha', 0)], 'line'))
        self.assertAlmostEqual(kit.vowel('hi', 240)[1], 118.0, delta=20.0)
        self.assertEqual(len(Kit.from_line(Line(np.zeros(SR), SR))), 0)
        seen = []

        def render(text, pitch):
            return fx.to_int16(np.concatenate([np.zeros(300), syllable(SR, pitch * 0.8, 0.25, 0.0), np.zeros(300)])), SR
        kit = Kit.render(render, progress=lambda done, total: seen.append((done, total)))
        n = len(KIT_SYLLABLES) * len(KIT_PITCHES)
        self.assertEqual((len(kit), seen[-1]), (n, (n, n)))
        self.assertAlmostEqual(kit.vowel('ha', 240)[1], 192.0, delta=6.0)
        with self.assertRaises(RuntimeError):
            Kit.render(lambda text, pitch: (np.zeros(SR, dtype=np.int16), SR))


if __name__ == '__main__':
    unittest.main()
