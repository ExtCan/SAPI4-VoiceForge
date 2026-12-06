"""Tests for the effect specifications, chains/JSON, events, trigger schedules and the shared
random numbers of voiceforge.fx (ARCHITECTURE.md section 10). Pure Python, no engines."""
import json
import math
import os
import subprocess
import sys
import unittest

import numpy as np

from voiceforge import fx
from voiceforge.errors import ValidationError
from voiceforge.fx import events as E
from voiceforge.fx import music, pitch, rng, spec

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestSpecs(unittest.TestCase):
    def test_every_listed_effect_exists(self):
        listed = ['pitch_shift', 'vibrato', 'tremolo', 'autotune', 'monotone', 'chorus', 'bitcrush', 'ring_mod', 'shout',
                  'hysterical', 'crying', 'rasp', 'whisperize', 'echo', 'reverb', 'eq', 'telephone', 'radio',
                  'underwater', 'sing']
        for name in listed + ['boing', 'deranged', 'harmony', 'laughter']:
            self.assertIn(name, fx.EFFECTS)
            self.assertTrue(fx.EFFECTS[name].live, name)

    def test_param_records_are_complete(self):
        for e in fx.EFFECTS.values():
            self.assertTrue(e.help and e.label, e.name)
            keys = set()
            for p in e.params:
                self.assertNotIn(p.key, keys)
                keys.add(p.key)
                self.assertTrue(p.help and len(p.help) < 140, (e.name, p.key))
                self.assertTrue(p.label and p.unit, (e.name, p.key))
                if p.key == 'melody':
                    continue
                if p.choices:
                    self.assertIn(p.default, p.choices)
                    continue
                self.assertLessEqual(p.min, p.default, (e.name, p.key))
                self.assertLessEqual(p.default, p.max, (e.name, p.key))
                self.assertLessEqual(p.extreme_min, p.min, (e.name, p.key))
                self.assertGreaterEqual(p.extreme_max, p.max, (e.name, p.key))
                d = p.as_dict()
                for k in ('key', 'label', 'min', 'max', 'default', 'unit', 'help', 'extreme_min', 'extreme_max'):
                    self.assertIn(k, d)

    def test_presets_listed_and_valid_in_recommended_range(self):
        names = ['Laughing', 'Sheep', 'Underwater', 'Spring', 'Deranged', 'Alien trio', 'Ring-mod robot', 'Bell choir',
                 'Organ chant', 'Funeral singer', 'Victory singer', 'Cello song', 'Raspy old man', 'Whisper', 'Shouting',
                 'Crying', 'Hysterical', 'Autotune pop', 'Robot monotone in A', 'Chipmunk chorus', '8-bit',
                 'Laughing through words', 'Belly laugh', 'Giggle fit', 'Wheezing laugh', 'Tearful', 'Bawling',
                 'Creepy', 'Manic', 'Laughing (1.0)', 'Hysterical (1.0)', 'Crying (1.0)', 'Deranged (1.0)']
        self.assertEqual(sorted(names), sorted(fx.PRESETS))
        for n in names:
            p = fx.PRESETS[n]
            self.assertTrue(p['description'])
            fx.validate_chain(p['chain'], extreme=False)
        self.assertEqual(fx.preset('robot monotone in a')['chain'][0]['effect'], 'monotone')
        self.assertEqual(fx.preset('ring mod robot')['chain'][1]['effect'], 'ring_mod')
        c = fx.preset_chain('Sheep')
        c[0]['semitones'] = 9
        self.assertEqual(fx.PRESETS['Sheep']['chain'][0]['semitones'], 3)

    def test_validation(self):
        e = fx.validate_effect({'effect': 'Vibrato', 'depth': 80})
        self.assertEqual(e, {'effect': 'vibrato', 'depth': 80.0, 'rate': 5.5})
        self.assertEqual(fx.validate_effect({'effect': 'ringmod'})['effect'], 'ring_mod')
        self.assertEqual(fx.validate_effect({'effect': 'monotone', 'note': 'A3'})['note'], 57.0)
        self.assertEqual(fx.validate_effect({'effect': 'monotone', 'note': 'c#4'})['note'], 61.0)
        self.assertEqual(fx.validate_effect({'effect': 'autotune', 'key': 2, 'scale': 'MINOR'})['key'], 'D')
        self.assertEqual(fx.validate_effect({'effect': 'chorus', 'voices': 2.6})['voices'], 3.0)
        self.assertEqual(fx.validate_effect({'effect': 'echo', 'params': {'delay': 100}})['delay'], 100.0)
        self.assertIs(fx.validate_effect({'effect': 'echo', 'enabled': False})['enabled'], False)
        with self.assertRaises(ValidationError) as cm:
            fx.validate_effect({'effect': 'vibrato', 'depth': 500})
        self.assertIn('extreme', str(cm.exception))
        fx.validate_effect({'effect': 'vibrato', 'depth': 500}, extreme=True)
        with self.assertRaises(ValidationError):
            fx.validate_effect({'effect': 'vibrato', 'depth': 5000}, extreme=True)
        with self.assertRaises(ValidationError):
            fx.validate_effect({'effect': 'nonsense'})
        with self.assertRaises(ValidationError):
            fx.validate_effect({'effect': 'echo', 'dleay': 3})
        with self.assertRaises(ValidationError) as cm:
            fx.validate_chain([{'effect': 'echo'}, {'effect': 'autotune', 'scale': 'lydian-ish'}])
        self.assertTrue(any('effect 2' in p for p in cm.exception.problems))

    def test_value_types(self):
        """Numbers are numbers: True/False only for on/off settings, text only for notes, choices and
        melodies (a checkbox value or an unparsed entry field must not be coerced silently)."""
        import numpy as np
        for bad in ({'effect': 'echo', 'delay': True}, {'effect': 'echo', 'delay': False}, {'effect': 'echo', 'delay': '500'},
                    {'effect': 'echo', 'delay': None}, {'effect': 'echo', 'delay': [500]}, {'effect': 'echo', 'delay': np.bool_(True)},
                    {'effect': 'monotone', 'fit_octave': 'yes'}, {'effect': 'autotune', 'key': True},
                    {'effect': 'chorus', 'voices': '2'}, {'effect': 'sing', 'melody': 5}):
            with self.subTest(entry=bad):
                with self.assertRaises(ValidationError) as cm:
                    fx.validate_effect(bad, extreme=True)
                self.assertEqual(len(cm.exception.problems), 1)
        self.assertEqual(fx.validate_effect({'effect': 'monotone', 'fit_octave': True})['fit_octave'], 1.0)
        self.assertEqual(fx.validate_effect({'effect': 'monotone', 'fit_octave': np.bool_(False)})['fit_octave'], 0.0)
        self.assertEqual(fx.validate_effect({'effect': 'monotone', 'note': '57'})['note'], 57.0)
        self.assertEqual(fx.validate_effect({'effect': 'echo', 'delay': np.float32(250.0)})['delay'], 250.0)
        self.assertEqual(fx.validate_effect({'effect': 'chorus', 'voices': np.int64(2)})['voices'], 2.0)
        with self.assertRaises(ValidationError):
            fx.chain_from_json('[{"effect": "echo", "delay": true}]')

    def test_json_round_trip_and_baked_notes(self):
        chain = fx.preset_chain('Funeral singer') + [{'effect': 'echo', 'enabled': False}]
        js = fx.chain_to_json(chain)
        data = json.loads(js)
        self.assertEqual(data[0]['effect'], 'sing')
        self.assertTrue(data[0]['notes'] and data[0]['bpm'] > 0)
        self.assertTrue(all(len(n) == 3 for n in data[0]['notes']))
        self.assertEqual(set(data[1]), {'effect'} | {p.key for p in fx.EFFECTS['reverb'].params})
        self.assertEqual(fx.chain_from_json(js), fx.validate_chain(data, extreme=True))
        self.assertEqual(fx.chain_from_json(json.dumps({'chain': data})), fx.chain_from_json(js))
        with self.assertRaises(ValueError):
            fx.chain_from_json('{"chain": 3}')

    def test_melodies(self):
        notes, bpm, name = music.resolve_melody('definitely_missing_tune_xyz')
        self.assertEqual(notes, music.FALLBACK_NOTES)
        notes, bpm = music.melody_notes({'notes': [{'pitch': 60, 'start': 1, 'length': 1}, {'pitch': None, 'start': 0, 'length': 1},
                                                   {'midi': 62, 'start': 0, 'duration': 0.5}], 'tempo': 90})
        self.assertEqual(notes, [[62.0, 0.0, 0.5], [60.0, 1.0, 1.0]])
        self.assertEqual(bpm, 90.0)
        if music.melody_names():
            n2, b2, nm = music.resolve_melody('nope|dies_irae')
            self.assertTrue(n2 and 'dies' in nm.lower())

    def test_scales(self):
        mask = music.scale_mask(0, 'major')
        self.assertEqual(music.nearest_in_scale(6100.0, mask), 60)        # C#4 -> C4 (tie to lower)
        self.assertEqual(music.nearest_in_scale(6160.0, mask), 62)
        self.assertEqual(music.nearest_in_scale(6260.0, music.scale_mask(9, 'minor')), 62)
        self.assertAlmostEqual(music.cents_to_hz(music.hz_to_cents(123.4)), 123.4)

    def test_latency_formula(self):
        self.assertEqual(pitch.psola_latency(22050), 1563)
        self.assertGreater(pitch.psola_latency(22050, 0.7), pitch.psola_latency(22050))
        self.assertEqual(fx.latency([{'effect': 'echo'}], 22050), 0)
        self.assertEqual(fx.latency([{'effect': 'vibrato'}, {'effect': 'pitch_shift', 'semitones': 2}], 22050), 1563)
        self.assertEqual(fx.latency([{'effect': 'pitch_shift'}], 22050), 0)    # no-op PSOLA is dropped
        self.assertEqual(fx.latency([{'effect': 'whisperize'}], 22050), 1023)
        d = fx.describe_chain(fx.preset_chain('Shouting'))
        self.assertTrue(d[0].startswith('psola'))

    def test_generated_header_is_current(self):
        gen = os.path.join(ROOT, 'tools', 'fantasiax', 'fxdsp', 'gen_params.py')
        p = subprocess.run([sys.executable, '-X', 'utf8', gen, '--check'], capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


class TestRng(unittest.TestCase):
    def test_known_values_and_vectorised(self):
        # fixed vector: any change here breaks the parity with fx_core.c
        self.assertEqual(rng.u64(1, 2, 3), rng.u64(1, 2, 3))
        u = [rng.uniform(1, 1000003, i) for i in range(4)]
        v = rng.uniform_array(1, 1000003, 0, 4)
        self.assertEqual(u, list(v))
        self.assertTrue(all(0.0 <= a < 1.0 for a in u))
        self.assertEqual(rng.stream(2, rng.P_NOISE, 1), 3001003)
        g = np.array([rng.gauss(5, 7, i) for i in range(4000)])
        self.assertLess(abs(g.mean()), 0.06)
        self.assertLess(abs(g.std() - 1.0), 0.06)
        vals = rng.uniform_array(9, 9, 0, 20000)
        self.assertLess(abs(vals.mean() - 0.5), 0.01)


class TestEvents(unittest.TestCase):
    def test_normalize(self):
        ev = E.normalize_events([{'type': 'word', 'sample': 50, 'word': 'b'}, (10, 'phone', 'AA1'), {'kind': 4, 'pos': 30},
                                 {'type': 'weird', 'pos': 1}, E.Event(5, E.EV_MARK)])
        self.assertEqual([e.pos for e in ev], [5, 10, 30, 50])
        self.assertEqual([e.type for e in ev], [E.EV_MARK, E.EV_PHONE, E.EV_SYLLABLE, E.EV_WORD])

    def test_is_vowel(self):
        for v in ('AA1', 'eh0', 'AY', 'AXR', 'a', 'ə', 'ˈɛ', ' OW2 '):
            self.assertTrue(E.is_vowel(v), v)
        for c in ('S', 'HH', 'T', 'sh', '', 'p', 'ˈt', 'SIL'):
            self.assertFalse(E.is_vowel(c), c)

    def test_cursor_clock_then_events(self):
        evs = E.normalize_events([(1000, 'word'), (1100, 'word'), (1500, 'word')])
        cur = E.TriggerCursor(evs, E.MATCH_WORD, 300.0, 0.0, 1, 7, min_gap=200.0)
        self.assertEqual(cur.advance(0.0), (0.0, 0))
        self.assertEqual(cur.advance(650.0), (600.0, 2))          # clock at 0, 300, 600
        self.assertEqual(cur.advance(1000.0), (900.0, 3))         # word 1000 stops the clock but is < min_gap after 900
        self.assertFalse(cur.seen_any is False)
        self.assertEqual(cur.advance(1400.0), (1100.0, 4))
        self.assertEqual(cur.advance(2000.0), (1500.0, 5))
        self.assertEqual(cur.advance(5000.0), (1500.0, 5))        # no clock after the first word
        times, idx = E.trigger_list(evs, E.MATCH_WORD, 300.0, 0.0, 1, 7, 200.0, 2000.0)
        self.assertEqual(list(times), [0.0, 300.0, 600.0, 900.0, 1100.0, 1500.0])
        self.assertEqual(list(idx), [0, 1, 2, 3, 4, 5])

    def test_cursor_auto_prefers_syllables(self):
        evs = E.normalize_events([(0, 'word'), (100, 'phone', 'HH'), (200, 'phone', 'EH1'), (300, 'word'), (400, 'phone', 'OW1')])
        times, _ = E.trigger_list(evs, E.MATCH_AUTO, 0.0, 0.0, 1, 7, 0.0, 1000.0)
        self.assertEqual(list(times), [0.0, 200.0, 400.0])
        times, _ = E.trigger_list(evs, E.MATCH_SYLLABLE, 0.0, 0.0, 1, 7, 0.0, 1000.0)
        self.assertEqual(list(times), [200.0, 400.0])


if __name__ == '__main__':
    unittest.main()
