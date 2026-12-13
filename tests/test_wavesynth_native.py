"""The Wave Synth in C (tools/fantasiax/fxdsp/ws_*.c through voiceforge.wavesynth.native) against the numpy
reference (voiceforge.wavesynth.engine): the engine Fantasia X runs live in MS Agent (ROADMAP E.7).

Stated tolerance: where numpy computes as the C code does (CPUs with AVX2 and FMA, on which numpy's OpenBLAS
runs the kernels ws_score.c repeats; checked by a probe, EXACT below), every output sample is within 1 LSB of
numpy's and at most 0.1 % of the samples differ at all (on the build machine they are identical: numpy's tanh
is vectorised and may differ by an ULP). The vocoder is the exception: numpy filters each band with the
resonators' impulse response cut off where it has died away to 1e-9, the C code runs the resonators themselves,
and with two resonators in series the cut-off leaves up to ~0.12 LSB, so its samples may differ by 1 LSB (2 once
resampled for MS Agent) on up to 5 % of them (numpy with the response cut at 1e-15 gives the C code's samples
exactly, checked once; nobody can hear either). Elsewhere numpy's own moving averages differ in their last bits, so a
threshold moves now and then (the samples that set the vowels' level, the chip voices' 15 loudness steps, the
glitch's places): there the output must still be close (relative RMS error below 10 %; glitch voices: the
length).

Covered: numpy's pairwise sum, np.interp and the moving average; the line of a Microsoft utterance from its
segment records, as Timeline.from_render and PhoneLine.from_timeline read them (hand-made records; with the
engine installed, real ones from Sam); every preset at its rate and resampled for MS Agent; random voices
from the whole toolbox, every tool alone, every LFO target and shape, every filter mode, wave, buzz, hiss
and rate; lines with every phone, unknown phones, other amplitudes and line rates, no pitch, pauses only,
nothing, one short phone, a line shorter than the echo; map_pos; the settings' errors and defaults.

Skipped when the DLL is missing and cannot be built (non-Windows, no MSVC) or with VOICEFORGE_FAST=1 and no
prebuilt DLL.
"""
import json
import math
import os
import unittest

import numpy as np

from voiceforge import wavesynth as W
from voiceforge.errors import EngineError, ValidationError
from voiceforge.fx import native as fxnative
from voiceforge.wavesynth import dsp, native
from voiceforge.wavesynth.engine import render_settings
from voiceforge.wavesynth.line import PhoneLine

FAST = os.environ.get('VOICEFORGE_FAST') == '1'

# every phone of the table (stressed, unstressed, secondary), velars and stops before vowels and pauses,
# affricates, a flap, and names the table does not know (a schwa, silence, lower case)
ALL_PHONES = [('', 0.06), ('HH', 0.05), ('AH0', 0.06), ('L', 0.05), ('OW1', 0.16), ('', 0.08), ('K', 0.07),
              ('AE1', 0.1), ('T', 0.06), ('', 0.05), ('G', 0.06), ('IY2', 0.09), ('NG', 0.07), ('AA1', 0.1),
              ('P', 0.07), ('', 0.06), ('B', 0.06), ('UW1', 0.12), ('D', 0.05), ('EY1', 0.12), ('CH', 0.09),
              ('ER0', 0.08), ('JH', 0.08), ('AY1', 0.14), ('F', 0.08), ('AW1', 0.13), ('TH', 0.07), ('OY1', 0.14),
              ('S', 0.1), ('IH0', 0.05), ('SH', 0.09), ('EH1', 0.08), ('V', 0.06), ('AO1', 0.1), ('DH', 0.04),
              ('AX0', 0.05), ('Z', 0.08), ('UH1', 0.07), ('ZH', 0.08), ('IX0', 0.05), ('W', 0.05), ('Y', 0.05),
              ('R', 0.06), ('M', 0.06), ('N', 0.05), ('DX', 0.03), ('AXR', 0.06), ('Q9', 0.04), ('aa1', 0.08),
              ('T', 0.06), ('', 0.1)]
HELLO = [('', 0.05), ('HH', 0.07), ('AH0', 0.06), ('L', 0.06), ('OW1', 0.22), ('', 0.15), ('S', 0.1),
         ('ER1', 0.28), ('', 0.05)]


def all_line(rate=22050, amps=True, **kw):
    """The line with every phone; with ``amps`` the reader's amplitudes vary (the score's loudness)."""
    ln = PhoneLine.from_phones(ALL_PHONES, rate=rate, **kw)
    if amps:
        rng = np.random.default_rng(4)
        for p in ln.phones:
            if p.name:
                p.amp = float(rng.uniform(300, 3000))
    return ln


def hello(rate=22050, **kw):
    return PhoneLine.from_phones(HELLO, rate=rate, **kw)


def engine(voice):
    return W.to_engine(W.validate(voice))


def random_voice(rng, **over):
    v = {}
    for p in W.PARAMS:
        if p.kind == 'choice':
            v[p.key] = p.choices[int(rng.integers(len(p.choices)))][0]
        elif p.kind == 'bool':
            v[p.key] = bool(rng.integers(2))
        elif p.kind == 'int':
            v[p.key] = int(rng.integers(int(p.lo), int(p.hi) + 1))
        else:
            v[p.key] = round(float(rng.uniform(p.lo, p.hi)), 3)
    v.update(over)
    return W.validate(v)


def _numpy_like_c() -> bool:
    """True when numpy computes what the C code computes: its moving averages (OpenBLAS's sums) and its
    sin, cos, exp, log, tan and pow (the C library's)."""
    rng = np.random.default_rng(11)
    x = rng.standard_normal(2500)
    x[800:1900] = 0.8
    try:
        for w in (5, 16, 66, 88, 132, 176, 242, 485):
            if not np.array_equal(native.np_box(x, w), dsp.box(x, w)):
                return False
    except (EngineError, OSError):
        return False
    p = rng.uniform(-40.0, 40.0, 4000)
    a = np.abs(p) + 1e-3
    for f, g, v in ((np.sin, math.sin, p), (np.cos, math.cos, p), (np.exp, math.exp, p / 8), (np.tan, math.tan, p / 30),
                    (np.log, math.log, a), (np.log2, math.log2, a), (np.log10, math.log10, a)):
        if not np.array_equal(f(v), np.array([g(t) for t in v.tolist()])):
            return False
    return np.array_equal(np.power(2.0, p / 12), np.array([2.0 ** t for t in (p / 12).tolist()]))


def _ensure_dll() -> bool:
    if native.available():
        return True
    if FAST or os.name != 'nt':
        return False
    try:
        fxnative.build()
    except (EngineError, OSError):
        return False
    return native.available()


EXACT = None


class NativeBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global EXACT
        if not _ensure_dll():
            raise unittest.SkipTest('fxdsp64.dll with the Wave Synth is not built and cannot be built here')
        if EXACT is None:
            EXACT = _numpy_like_c()

    def same(self, ref, got, label, glitch=False, lsb=1, share=0.001):
        """``got`` (C) is ``ref`` (numpy): within ``lsb`` on at most ``share`` of the samples (the module's
        docstring)."""
        self.assertEqual(len(ref), len(got), '%s: %d samples in numpy, %d in C' % (label, len(ref), len(got)))
        d = np.abs(ref.astype(np.int64) - got.astype(np.int64))
        if EXACT:
            self.assertLessEqual(int(d.max(initial=0)), lsb, '%s: max diff %d at %d' % (label, d.max(), np.argmax(d)))
            self.assertLessEqual(float(np.mean(d > 0)) if len(d) else 0.0, share, label)
        elif not glitch:
            r = float(np.sqrt(np.mean(ref.astype(float) ** 2))) or 1.0
            self.assertLess(float(np.sqrt(np.mean(d.astype(float) ** 2))) / r, 0.1, label)

    def compare(self, line, settings, label, seed=W.SEED, live=True):
        """The C voice against numpy at the voice's rate, and resampled for MS Agent."""
        ref, rate = render_settings(line, settings, seed)
        glitch = bool(settings.get('glitch'))
        voc = settings.get('mode') == 'vocoder'         # numpy cuts the bands' responses off (module docstring)
        share = 0.05 if voc else 0.001
        with native.NativeVoice(settings, seed) as v:
            self.assertEqual(v.rate, rate)
            self.same(ref, v.render_line(line), label, glitch, 1, share)
            if live and rate != native.LIVE_RATE:
                self.same(native.live_render(line, settings, seed), v.render_line(line, native.LIVE_RATE),
                          label + ' (live)', glitch, 2 if voc else 1, share)


class TestNumpyTwins(NativeBase):
    def test_pairwise_sum(self):
        rng = np.random.default_rng(5)
        for n in list(range(0, 40)) + [127, 128, 129, 255, 256, 257, 1000, 4097, 33333]:
            a = rng.standard_normal(n) * 10 ** rng.uniform(-3, 3, n)
            self.assertEqual(native.np_sum(a), float(np.sum(a)), n)

    def test_interp(self):
        rng = np.random.default_rng(6)
        for m in (1, 2, 3, 4, 5, 8, 9, 50):
            xp = np.cumsum(rng.uniform(0.01, 1.0, m))
            fp = rng.standard_normal(m)
            x = np.concatenate([rng.uniform(xp[0] - 1, xp[-1] + 1, 3000), xp, [np.nan], np.sort(rng.uniform(0, 5, 500))])
            got, ref = native.np_interp(x, xp, fp), np.interp(x, xp, fp)
            self.assertTrue(np.array_equal(got, ref, equal_nan=True), m)

    def test_moving_average(self):
        rng = np.random.default_rng(7)
        x = rng.standard_normal(3000)
        x[1000:2000] = 0.55
        for w in (0, 1, 2, 3, 11, 12, 15, 16, 17, 31, 32, 33, 66, 485, 2999, 3000, 3500):
            got, ref = native.np_box(x, w), dsp.box(x, w)
            if EXACT:
                self.assertTrue(np.array_equal(got, ref), w)
            else:
                np.testing.assert_allclose(got, ref, rtol=1e-12, atol=1e-12, err_msg=str(w))


class TestSegments(NativeBase):
    """The line Fantasia X builds from an utterance's segment records is the one Python reads."""

    def records(self):
        rec = native.segment_record
        segs = [(rec('', 0, 0.05), 1102),
                (rec('HH', 12, 0.06, (0.0, 1.0), (120, 118), (0.3, 0.5)), 1323),
                (rec('EH1', 34, 0.1, (0.0, 0.3, 0.7, 1.0), (118, 131, 125, 110), (1.2, 1.5, 1.4, 1.1)), 2205),
                (rec('L', 40, 0.05, (0.5,), (108,), (0.9,)), 1100),
                (rec('OW1', 41, 0.2, (0.0, 0.25, 0.5, 0.75, 1.0), (112, 124, 121, 104, 96), (1.3, 1.6, 1.5, 1.2, 0.8)), 4411),
                (rec('XYZ', 0, 0.1, (0.2,), (90,), (0.1,)), 2205),        # a pause with a name and points
                (rec('S', 5, 0.08), 1764),                                   # no points
                (rec('AXR', 9, 0.0, (0.0, 1.0), (100, 98), (0.6, 0.7)), 0),  # no samples
                (rec('ER1', 30, 0.28, (0.0, 0.4, 1.0), (115, 140, 100), (1.0, 1.4, 0.9)), 6174),
                (rec('ABCDEFGHIJKLMNO', 2, 0.03, (0.0, 0.5, 1.0), (99, 101, 97), (0.2, 0.2, 0.2)), 661),
                (rec('', 0, 0.05), 1103)]
        return b''.join(r for r, _ in segs), [k for _, k in segs]

    @staticmethod
    def python_line(records, nout, rate=22050):
        """Timeline.from_render's phones and lengths, and PhoneLine.from_timeline (no engine needed)."""
        from voiceforge.engines import sapi4
        from voiceforge.perform.timeline import Phone, Timeline
        segs = [sapi4._segment_from_json({'raw': records[80 * i:80 * i + 80].hex(), 'offset': 0, 'out_samples': k})
                for i, k in enumerate(nout)]
        phones = [Phone(s.name, int(s.unit), float(s.dur), list(s.t), [int(x) for x in s.f0], list(s.amp))
                  for s in segs]
        tl = Timeline(None, phones, [], '', rate, lengths=[int(s.out_samples) for s in segs])
        return PhoneLine.from_timeline(tl)

    def assertSameLine(self, a, b):
        self.assertEqual(a.rate, b.rate)
        self.assertEqual([(p.name, p.start, p.end) for p in a.phones], [(p.name, p.start, p.end) for p in b.phones])
        self.assertEqual([p.amp for p in a.phones], [p.amp for p in b.phones])
        self.assertTrue(np.array_equal(a.f0_times, b.f0_times))
        self.assertTrue(np.array_equal(a.f0_hz, b.f0_hz))

    def test_line_from_records(self):
        recs, nout = self.records()
        for rate in (22050, 11025):
            self.assertSameLine(native.segments_line(recs, nout, rate), self.python_line(recs, nout, rate))

    def test_speak_from_records(self):
        recs, nout = self.records()
        line = self.python_line(recs, nout)
        for name in ('Classic', 'Chip', 'Vocoder', 'Old timer'):
            e = engine(W.preset(name))
            with native.NativeVoice(e) as v:
                self.same(native.live_render(line, e), v.render_segments(recs, nout, 22050, 22050), name)
                self.same(render_settings(line, e, W.SEED)[0], v.render_segments(recs, nout, 22050, v.rate), name)

    def test_bad_records(self):
        recs, nout = self.records()
        with native.NativeVoice(engine(W.preset('Classic'))) as v:
            with self.assertRaises(ValidationError):
                v.render_segments(recs[:-1], nout)
            with self.assertRaises(EngineError):
                v.render_segments(recs, [5] * (len(nout) - 1) + [-1])
            self.assertEqual(len(v.render_segments(b'', [])), -(-int(0.15 * v.rate) * 22050 // v.rate))   # the tail

    @unittest.skipIf(FAST, 'the engine is slow; VOICEFORGE_FAST=1')
    def test_real_utterance(self):
        from voiceforge.engines import sapi4
        if os.name != 'nt' or not sapi4.available():
            self.skipTest('the Microsoft engine is not installed')
        from voiceforge.perform import timeline as T
        text = 'Hello, I am the Wave Synth. Can you hear me?'
        v, path, ref = T._resolve_voice('sam')
        r = T.engine_render(v, text, None, None, None, path)
        sd = r.segments
        self.assertTrue(sd.consistent)
        recs = b''.join(s.raw for s in sd.segments)
        nout = [int(s.out_samples) for s in sd.segments]
        line = PhoneLine.from_timeline(T.Timeline.from_render(v, text, r, voice_ref=ref))
        self.assertSameLine(native.segments_line(recs, nout, sd.sample_rate), line)
        for name in ('Robot', 'Smooth', 'Arcade'):
            e = engine(W.preset(name))
            with native.NativeVoice(e) as nv:
                self.same(native.live_render(line, e), nv.render_segments(recs, nout, sd.sample_rate, 22050), name)


class TestVoices(NativeBase):
    def test_presets(self):
        for line_ in (all_line(), hello()):
            for name in W.preset_names():
                self.compare(line_, engine(W.preset(name)), name)

    def test_random_voices(self):
        rng = np.random.default_rng(2026)
        line_ = all_line()
        for i in range(10 if FAST else 48):
            v = random_voice(rng)
            self.compare(line_, engine(v), 'random voice %d: %s' % (i, json.dumps(engine(v))), seed=int(rng.integers(100)))

    def test_every_tool_alone(self):
        line_ = hello()
        base = W.preset('Classic')
        for t, key in W.TOOLS.items():
            v = dict(base, **{key: W.switch_on_value(t)})
            for method in ('filters', 'oscillators', 'vocoder'):
                self.compare(line_, engine(dict(v, method=method)), '%s (%s)' % (t, method))

    def test_lfos(self):
        line_ = hello()
        base = dict(W.preset('Classic'), filter_on=True, buzz='pulse')
        targets = [c[0] for c in W.PARAM['lfo1_target'].choices if c[0] != 'off']
        shapes = [c[0] for c in W.PARAM['lfo1_shape'].choices]
        for i, t in enumerate(targets):
            for j, sh in enumerate(shapes):
                v = dict(base, lfo1_target=t, lfo1_shape=sh, lfo1_rate=0.7 + i + j, lfo1_depth=W.PARAM['lfo1_depth'].hi / (2 + j),
                         lfo2_target=targets[(i + 1) % len(targets)], lfo2_shape=shapes[(j + 2) % len(shapes)],
                         lfo2_rate=5.0, lfo2_depth=40.0)
                self.compare(line_, engine(v), 'lfo %s %s' % (t, sh), live=False)

    def test_choices(self):
        line_ = hello()
        base = W.preset('Classic')
        for key in ('buzz', 'hiss', 'chip_wave', 'filter_mode', 'vocoder_chord', 'rate', 'pitch_mode', 'arpeggio'):
            for value, _ in W.PARAM[key].choices:
                for method in ('filters', 'oscillators', 'vocoder'):
                    v = dict(base, method=method, filter_on=True, **{key: value})
                    self.compare(line_, engine(v), '%s=%s (%s)' % (key, value, method), live=key == 'rate')


class TestLines(NativeBase):
    def test_line_rates_speeds_and_pitch(self):
        for rate in (8000, 11025, 16000, 22050, 44100):
            for speed in (50, 100, 173, 200):
                self.compare(all_line(rate), engine(dict(W.preset('Robot'), speed=speed)), 'line %d Hz, speed %d' % (rate, speed),
                             live=False)
        self.compare(all_line(f0=0.0), engine(W.preset('Classic')), 'no pitch')
        self.compare(all_line(f0=([0.0, 0.5, 1.0, 3.0], [90.0, 250.0, 60.0, 140.0])), engine(W.preset('Chip')), 'a pitch curve')
        self.compare(all_line(amps=False), engine(W.preset('Smooth')), 'no amplitudes')

    def test_odd_lines(self):
        e = engine(W.preset('Classic'))
        self.compare(PhoneLine.from_phones([('', 0.3)]), e, 'pauses only')
        self.compare(PhoneLine.from_phones([]), e, 'nothing')
        self.compare(PhoneLine.from_phones([('AA1', 0.004)]), e, 'one short phone')
        self.compare(PhoneLine.from_phones([('AA1', 0.0), ('', 0.0), ('S', 0.1)]), e, 'empty phones')

    def test_line_shorter_than_the_echo(self):
        for secs in (0.2, 0.4, 0.8, 1.6):
            line_ = PhoneLine.from_phones([('', 0.02), ('AA1', secs), ('', 0.02)])
            v = dict(W.preset('Classic'), echo_on=True, echo_delay=1000, echo_feedback=50, echo_mix=60)
            self.compare(line_, engine(v), 'echo over a %g s line' % secs)


class TestApi(NativeBase):
    def test_map_pos(self):
        line_ = all_line()
        e = engine(dict(W.preset('Classic'), speed=150))
        with native.NativeVoice(e) as v:
            out = v.render_line(line_, 22050)
            self.assertEqual(v.speed, 1.5)
            lwv = W.lwv_timeline(line_, dict(W.preset('Classic'), speed=150))
            for p, q in zip(line_.phones, lwv['phones'] if isinstance(lwv, dict) and 'phones' in lwv else []):
                self.assertLessEqual(abs(v.map_pos(p.start) - round(q['start'] * 22050 / v.rate)), 2)
            for pos in (0, 1, 1000, 12345, line_.phones[-1].end):
                self.assertEqual(v.map_pos(pos), min(len(out), int(np.rint(pos * (22050 / 22050 / 1.5)))))
            self.assertEqual(v.map_pos(10 ** 9), len(out))
            self.assertEqual(v.map_pos(-5), 0)

    def test_same_every_time(self):
        e = engine(W.preset('Broken robot'))
        with native.NativeVoice(e) as a, native.NativeVoice(json.dumps({'settings': e})) as b:
            x = a.render_line(hello(), 22050)
            self.assertTrue(np.array_equal(x, a.render_line(hello(), 22050)))
            self.assertTrue(np.array_equal(x, b.render_line(hello(), 22050)))
        with native.NativeVoice(e, seed=8) as c:
            self.assertFalse(np.array_equal(x, c.render_line(hello(), 22050)))

    def test_defaults(self):
        with native.NativeVoice('{}') as v:
            self.assertEqual((v.rate, v.speed), (22050, 1.0))
            self.assertGreater(int(np.abs(v.render_line(hello())).max()), 1000)

    def test_bad_settings(self):
        e = engine(W.preset('Classic'))
        for bad in ('', 'not json', '[1, 2]', '{"rate": "fast"}', json.dumps(dict(e, source='kazoo')),
                    json.dumps(dict(e, noise='pink')), json.dumps(dict(e, formants=7)), json.dumps(dict(e, rate=500)),
                    json.dumps(dict(e, bands=600)), json.dumps(dict(e, speed=0)), json.dumps(dict(e, pitch=-1)),
                    json.dumps(dict(e, chord=[])), json.dumps(dict(e, bits=1)), json.dumps(dict(e, filter='on')),
                    json.dumps(dict(e, filter={'mode': 'comb'})), json.dumps(dict(e, lfo={'depth': 1, 'shape': 'zigzag'}))):
            with self.assertRaises(ValidationError, msg=bad):
                native.NativeVoice(bad)
        # what Python ignores, the C ignores too: an unknown mode is the classic one, an unknown wave a sine
        self.compare(hello(), dict(e, mode='laser'), 'unknown mode')
        self.compare(hello(), dict(e, mode='oscillators', wave='zigzag'), 'unknown wave')
        self.compare(hello(), dict(e, lfo={'target': 'nowhere', 'depth': 3.0}), 'an LFO aimed at nothing')

    def test_bad_lines(self):
        with native.NativeVoice(engine(W.preset('Classic'))) as v:
            bad = hello()
            bad.phones[2].end = bad.phones[2].start - 1
            with self.assertRaises(EngineError):
                v.render_line(bad)
            with self.assertRaises(EngineError):
                v.render_line(hello(rate=500))
            v.close()
            with self.assertRaises(EngineError):
                v.render_line(hello())


if __name__ == '__main__':
    unittest.main()
