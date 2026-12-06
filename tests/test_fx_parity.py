"""Parity of the streaming C library (tools/fantasiax/fxdsp, 64-bit test DLL via ctypes) with the
numpy reference voiceforge.fx (ARCHITECTURE.md section 10).

Stated tolerance: after removing the reported latency, every output sample is within 1 LSB of
the numpy result and at most 0.1 % of the samples differ at all (both implementations evaluate
the same IEEE double expressions in the same order; on the build machine they are bit-identical).
Covered: every effect at its defaults, every preset (with engine-style events), seeded random
chains with extreme values at 8 / 11.025 / 16 / 22.05 / 44.1 kHz, block sizes from 1 sample up,
flush/reset reuse and the flush return contract, reported latency, JSON forms, wrong JSON value
types and errors, quantised (bitcrushed) input before every pitch effect, and the octave fit on a
spurious onset and at the octave boundary.

The emotion styles of Laughter, Hysterical, Crying and Deranged (voiceforge.fx.emotion) are not
streaming effects: they need the whole line and make it longer. These streaming tests use their
classic style (laughter has none and is left out); the C library rejects the other styles with a
clear error until it has the whole-utterance engine.

Skipped when the DLL is missing and cannot be built (non-Windows, no MSVC) or with VOICEFORGE_FAST=1
and no prebuilt DLL.
"""
import json
import os
import random
import unittest

import numpy as np

from tests import streaming_chain
from voiceforge import fx
from voiceforge.errors import EngineError, VoiceForgeError
from voiceforge.fx import measure as M
from voiceforge.fx import native

FAST = os.environ.get('VOICEFORGE_FAST') == '1'


def speechlike(sr, seed=1):
    """Vowel glide 70->400 Hz, silence, noise burst, vibrato vowel, a quiet tail."""
    rng = np.random.default_rng(seed)
    a = M.synth_vowel(sr, 70.0, 0.7, f0_curve=lambda t: 70 + 470 * t)
    b = np.zeros(int(0.12 * sr))
    c = rng.normal(0, 0.06, int(0.15 * sr))
    d = M.synth_vowel(sr, 210.0, 0.5, f0_curve=lambda t: 210 * 2 ** (0.4 * np.sin(9 * t)))
    e = M.synth_vowel(sr, 120.0, 0.25) * 0.01
    return fx.to_int16(np.concatenate([a, b, c, d, e]) * 0.8)


def rough_vowel(sr, f0=120.0, seconds=1.0, seed=1):
    """A vowel with a wandering pitch and a little noise (int16): after bitcrush its tracker
    correlations hit exact ties at neighbouring lags often enough to tell tie-breaking apart."""
    rng = np.random.default_rng(seed)
    x = M.synth_vowel(sr, f0, seconds, f0_curve=lambda t: f0 * (1 + 0.015 * np.sin(23 * t) + 0.008 * np.sin(57 * t)))
    return fx.to_int16((x + rng.normal(0, 0.01, len(x))) * 0.6)


def word_events(n, sr, step=0.31):
    ev, t, k = [], int(0.05 * sr), 0
    names = ['HH', 'EH1', 'L', 'OW1', 'W', 'ER1', 'S', 'AY2']
    while t < n:
        ev.append({'type': 'word', 'pos': t, 'text': 'w%d' % k})
        ev.append({'type': 'phone', 'pos': t + int(0.04 * sr), 'text': names[k % len(names)]})
        ev.append({'type': 'mark', 'pos': t + int(0.06 * sr)})
        t += int(step * sr)
        k += 1
    return ev


def _ensure_dll() -> bool:
    if native.available():
        return True
    if FAST or os.name != 'nt':
        return False
    try:
        native.build()
    except (EngineError, OSError):
        return False
    return native.available()


class ParityBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not _ensure_dll():
            raise unittest.SkipTest('fxdsp64.dll not built and cannot be built here')

    def check(self, x, sr, chain, events=None, seed=1, block=(257, 1000, 31, 4096), label=''):
        js = fx.chain_to_json(chain) if not isinstance(chain, str) else chain
        a = fx.apply(x, sr, json.loads(js), events=events, seed=seed)
        b = native.apply(x, sr, js, events=events, seed=seed, block=list(block))
        self.assertEqual(len(a), len(b))
        d = np.abs(a.astype(np.int64) - b.astype(np.int64))
        self.assertLessEqual(int(d.max()), 1, '%s: max diff %d (first at %s)' % (label, d.max(), np.argmax(d > 1)))
        self.assertLessEqual(float(np.mean(d > 0)), 0.001, label)
        return a


class TestParityEffects(ParityBase):
    def test_every_effect_defaults(self):
        for sr in (11025, 22050):
            x = speechlike(sr)
            ev = word_events(len(x), sr)
            for name in fx.EFFECTS:
                chain = streaming_chain([{'effect': name}])
                if not chain:
                    continue
                with self.subTest(effect=name, sr=sr):
                    self.check(x, sr, chain, events=ev, label='%s@%d' % (name, sr))

    def test_every_preset(self):
        sr = 22050
        x = speechlike(sr, 2)
        ev = word_events(len(x), sr, 0.27)
        for name in fx.PRESETS:
            if fx.changes_length(fx.preset_chain(name)):
                continue
            with self.subTest(preset=name):
                self.check(x, sr, fx.preset_chain(name), events=ev, seed=1234, label=name)
        x8 = speechlike(8000, 3)
        for name in ('Bell choir', 'Crying', 'Whisper', 'Underwater', 'Chipmunk chorus', 'Raspy old man'):
            with self.subTest(preset=name, sr=8000):
                self.check(x8, 8000, fx.preset_chain(name), seed=7, label=name + '@8000')

    def test_random_chains(self):
        rnd = random.Random(20261201)
        names = list(fx.EFFECTS)
        for trial in range(24):
            sr = rnd.choice([8000, 11025, 16000, 22050, 44100])
            x = speechlike(sr, trial)
            chain = []
            for _ in range(rnd.randint(1, 4)):
                sp = fx.EFFECTS[rnd.choice(names)]
                e = {'effect': sp.name}
                for p in sp.params:
                    if p.key == 'melody':
                        e[p.key] = rnd.choice(['scale', 'twinkle', 'dies_irae'])
                    elif p.choices:
                        e[p.key] = rnd.choice(p.choices)
                    else:
                        lo, hi = (p.extreme_min, p.extreme_max) if rnd.random() < 0.3 else (p.min, p.max)
                        v = rnd.uniform(lo, hi)
                        e[p.key] = int(round(v)) if p.is_int else v
                chain.append(e)
            chain = streaming_chain(chain)
            ev = word_events(len(x), sr, rnd.uniform(0.1, 0.6)) if rnd.random() < 0.5 else None
            blocks = rnd.choice([(1,), (7, 300), (4096,), (33, 1, 999)])
            with self.subTest(trial=trial, sr=sr, chain=[c['effect'] for c in chain]):
                self.check(x, sr, chain, events=ev, seed=rnd.randint(0, 2 ** 32 - 1), block=blocks, label=str(trial))

    def test_quantised_input_before_pitch_effects(self):
        """bitcrush (quantised and held samples) before every pitch (PSOLA) effect. Quantised input
        makes exact ties between the tracker's correlations at neighbouring lags; both
        implementations must break them the same way (regression: the numpy tracker used an FFT,
        whose rounding broke them differently: 45 of 909 chains differed, up to 56232 LSB)."""
        pitch = [n for n, sp in fx.EFFECTS.items() if sp.pitch]
        self.assertGreaterEqual(len(pitch), 10)
        crushes = ({'effect': 'bitcrush'}, {'effect': 'bitcrush', 'bits': 8, 'rate': 11025, 'mix': 100},
                   {'effect': 'bitcrush', 'bits': 3, 'rate': 4000, 'mix': 70})
        for sr in (11025, 22050):
            x = np.concatenate([speechlike(sr, 4), rough_vowel(sr, 114.0, 0.8, 5), rough_vowel(sr, 196.0, 0.8, 6)])
            ev = word_events(len(x), sr)
            for name in pitch:
                for k, crush in enumerate(crushes):
                    chain = streaming_chain([crush, {'effect': name}])
                    if len(chain) < 2:
                        continue
                    with self.subTest(sr=sr, effect=name, crush=k):
                        self.check(x, sr, chain, events=ev, label='crush%d>%s@%d' % (k, name, sr))

    def test_octave_fit_after_a_spurious_onset(self):
        """The fitted-octave presets on a voice that starts with a high blip (the case the octave fit
        must ignore) and on one that sits at the octave boundary."""
        for sr in (11025, 22050):
            rng = np.random.default_rng(3)
            blip = 0.5 * M.synth_vowel(sr, 434.0, 0.015)
            onset = np.concatenate([np.zeros(int(0.05 * sr)), blip, rng.normal(0, 0.003, int(0.03 * sr)),
                                    M.synth_vowel(sr, 110.0, 1.0)])
            b = 110.0 * 2 ** 0.5
            boundary = M.synth_vowel(sr, b, 1.5, f0_curve=lambda t: b * 2 ** (0.4 / 12 * np.sin(4.4 * t)))
            for sig_name, sig in (('onset', onset), ('boundary', boundary)):
                x = fx.to_int16(sig * 0.8)
                for name in ('Robot monotone in A', 'Ring-mod robot', 'Alien trio', 'Funeral singer', 'Cello song'):
                    with self.subTest(sr=sr, signal=sig_name, preset=name):
                        self.check(x, sr, fx.preset_chain(name), label='%s %s@%d' % (name, sig_name, sr))

    def test_formant_and_rates(self):
        for sr in (8000, 44100):
            x = speechlike(sr, 5)
            for f in (-12.0, -4.0, 6.0):
                with self.subTest(sr=sr, formant=f):
                    self.check(x, sr, [{'effect': 'pitch_shift', 'semitones': 3, 'formant': f}], label='formant')


class TestStreamingContract(ParityBase):
    def test_latency_matches_reference(self):
        for sr in (8000, 11025, 22050, 48000):
            for chain in [[{'effect': n}] for n in fx.EFFECTS] + [fx.preset_chain(n) for n in fx.PRESETS]:
                chain = streaming_chain(chain)
                with native.NativeChain(sr, chain) as ch:
                    self.assertEqual(ch.latency, fx.latency(chain, sr), (sr, chain))

    def test_output_is_delayed_input_and_flush_resets(self):
        sr = 11025
        x = speechlike(sr, 9)
        chain = fx.preset_chain('Shouting')
        with native.NativeChain(sr, chain, seed=3) as ch:
            L = ch.latency
            y1 = np.concatenate([ch.process(x[:1000]), ch.process(x[1000:]), ch.flush()])
            self.assertEqual(len(y1), len(x) + L)
            self.assertTrue(np.all(y1[:L] == 0))
            y2 = np.concatenate([ch.process(x), ch.flush()])          # reset by flush: same again
            self.assertTrue(np.array_equal(y1, y2))
            ch.process(x[:500])
            ch.reset()
            y3 = np.concatenate([ch.process(x), ch.flush()])
            self.assertTrue(np.array_equal(y1, y3))
            self.assertEqual(ch.faults(), 0)
        ref = fx.apply(x, sr, chain, seed=3)
        self.assertTrue(np.array_equal(y1[L:], ref))

    def test_flush_contract(self):
        """fx_chain_flush returns the count it wrote: 0 for a NULL buffer or a negative max (the tail
        is dropped, the chain is still reset), min(latency, max) otherwise."""
        import ctypes
        sr = 22050
        x = speechlike(sr, 6)
        P16 = ctypes.POINTER(ctypes.c_int16)
        with native.NativeChain(sr, fx.preset_chain('Robot monotone in A')) as ch:
            lib, h, L = ch._lib, ch._h, ch.latency
            ref = np.concatenate([ch.process(x), ch.flush()])
            buf = np.zeros(L + 10, np.int16)
            for out, mx, want in ((None, 0, 0), (None, 100, 0), (None, -3, 0), (buf, -3, 0), (buf, 0, 0),
                                  (buf, 10, 10), (buf, L + 10, L)):
                ch.process(x)
                got = lib.fx_chain_flush(h, None if out is None else out.ctypes.data_as(P16), mx)
                self.assertEqual(got, want, (out is None, mx))
                y = np.concatenate([ch.process(x), ch.flush()])       # reset every time
                self.assertTrue(np.array_equal(y, ref), (out is None, mx))
            self.assertEqual(ch.faults(), 0)
        self.assertEqual(lib.fx_chain_flush(None, None, 5), 0)

    def test_short_streams_and_empty_chain(self):
        sr = 22050
        x = speechlike(sr)[:300]
        with native.NativeChain(sr, fx.preset_chain('Robot monotone in A')) as ch:
            y = np.concatenate([ch.process(x), ch.flush()])
            self.assertEqual(len(y), len(x) + ch.latency)
            self.assertTrue(np.array_equal(y[ch.latency:], fx.apply(x, sr, fx.preset_chain('Robot monotone in A'))))
        for js in ('[]', 'null', '{"chain": []}'):
            with native.NativeChain(sr, js) as ch:
                self.assertEqual(ch.latency, 0)
                self.assertTrue(np.array_equal(ch.process(x), x))

    def test_json_forms_and_errors(self):
        sr = 11025
        x = speechlike(sr)
        hand = json.dumps({'chain': [{'effect': 'Ring-Mod', 'params': {'freq': 120}, 'shape': 'SQUARE'},
                                     {'effect': 'monotone', 'note': 'A3', 'fit_octave': True},
                                     {'effect': 'echo', 'enabled': False}]})
        ref = fx.apply(x, sr, fx.chain_from_json(hand))
        self.assertTrue(np.array_equal(native.apply(x, sr, hand), ref))
        for bad, msg in (('[{"effect": "nope"}]', 'unknown effect'), ('[{"echo": 1}]', 'no "effect"'),
                         ('[1, 2]', 'not a JSON object'), ('[{"effect": "echo",}]', 'JSON'), ('{"chain": 5}', 'array')):
            with self.assertRaises(VoiceForgeError) as cm:
                native.NativeChain(sr, bad)
            self.assertIn(msg, str(cm.exception))
        with self.assertRaises(VoiceForgeError):
            native.NativeChain(1000, '[]')
        # a value of the wrong JSON type is ignored (the default is used), as voiceforge.fx rejects it;
        # true/false is for on/off parameters and text for notes and choices only
        dflt = fx.apply(x, sr, [{'effect': 'echo'}])
        for js in ('[{"effect": "echo", "delay": true}]', '[{"effect": "echo", "delay": "500"}]',
                   '[{"effect": "echo", "params": {"delay": false}}]'):
            self.assertTrue(np.array_equal(native.apply(x, sr, js), dflt), js)
        self.assertTrue(np.array_equal(native.apply(x, sr, '[{"effect": "monotone", "note": "A2", "fit_octave": false}]'),
                                       fx.apply(x, sr, [{'effect': 'monotone', 'note': 45, 'fit_octave': 0}])))
        self.assertTrue(np.array_equal(native.apply(x, sr, '[{"effect": "autotune", "key": true}]'),
                                       fx.apply(x, sr, [{'effect': 'autotune'}])))
        # values beyond the hard limits are clamped, not rejected
        with native.NativeChain(sr, '[{"effect": "vibrato", "depth": 99999, "rate": -5}]') as ch:
            self.assertGreater(ch.latency, 0)

    def test_emotion_styles_classic_and_legacy(self):
        """A 1.0.0 entry (one of its old parameters, no 'style') is the classic style on both sides,
        with the old default intensity; the new styles are refused with a clear message until the
        C library has the whole-utterance engine."""
        sr = 11025
        x = speechlike(sr, 6)
        ev = word_events(len(x), sr)
        for js in ('[{"effect": "crying", "intensity": 80}]', '[{"effect": "hysterical", "laugh_rate": 5}]',
                   '[{"effect": "deranged", "range": 9, "interval": 280}]', '[{"effect": "crying", "sob_rate": 2}]',
                   '[{"effect": "hysterical", "style": "classic", "intensity": 120}]'):
            with self.subTest(js=js):
                self.assertFalse(fx.changes_length(json.loads(js)))
                self.check(x, sr, js, events=ev, label=js)
        self.assertTrue(np.array_equal(native.apply(x, sr, '[{"effect": "crying", "sob_rate": 2}]', events=ev),
                                       native.apply(x, sr, '[{"effect": "crying", "style": "classic", "intensity": 70,'
                                                           ' "sob_rate": 2}]', events=ev)))
        for js in ('[{"effect": "laughter"}]', '[{"effect": "crying"}]', '[{"effect": "deranged", "style": "manic"}]',
                   '[{"effect": "echo"}, {"effect": "hysterical", "style": "wheezing", "intensity": 70}]'):
            with self.subTest(js=js):
                self.assertTrue(fx.changes_length(json.loads(js)))
                with self.assertRaises(VoiceForgeError) as cm:
                    native.NativeChain(sr, js)
                self.assertIn('whole-utterance', str(cm.exception))

    def test_version_and_stage_names(self):
        self.assertRegex(native.version(), r'^\d+\.\d+\.\d+$')
        with native.NativeChain(22050, fx.preset_chain('Hysterical')) as ch:
            self.assertEqual(ch.stages(), ['psola', 'ampmod hyst', 'noise hyst'])


if __name__ == '__main__':
    unittest.main()
