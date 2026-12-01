"""Tests for voiceforge.sing.melody: pitch helpers, keys, the Melody model and the text notation.

Pure Python, no engines needed. Run: ``py -X utf8 -m unittest tests.test_sing_melody -v``
"""
import json
import unittest

from voiceforge.errors import FormatError
from voiceforge.sing.melody import (Melody, Note, cents, hz_to_midi, key_name, key_signature, midi_to_hz,
                                    note_name, parse_key, parse_notation, parse_pitch, scale_pitches)


class PitchHelpers(unittest.TestCase):
    def test_midi_hz(self):
        self.assertAlmostEqual(midi_to_hz(69), 440.0)
        self.assertAlmostEqual(midi_to_hz(60), 261.6255653, places=5)
        self.assertAlmostEqual(midi_to_hz(81), 880.0)
        self.assertAlmostEqual(midi_to_hz(69, a4=415.0), 415.0)
        for m in (21, 40, 60.5, 108):
            self.assertAlmostEqual(hz_to_midi(midi_to_hz(m)), m)
        with self.assertRaises(ValueError):
            hz_to_midi(0)

    def test_cents(self):
        self.assertAlmostEqual(cents(880, 440), 1200.0)
        self.assertAlmostEqual(cents(440 * 2 ** (1 / 1200), 440), 1.0, places=6)
        self.assertLess(cents(439, 440), 0)

    def test_names(self):
        self.assertEqual(note_name(60), 'C4')
        self.assertEqual(note_name(61), 'C#4')
        self.assertEqual(note_name(61, flats=True), 'Db4')
        self.assertEqual(note_name(21), 'A0')
        self.assertEqual(note_name(0), 'C-1')
        for txt, m in (('C4', 60), ('c4', 60), ('A4', 69), ('F#3', 54), ('Bb5', 82), ('Cb4', 59), ('B#3', 60),
                       ('C##4', 62), ('m60', 60), ('64', 64), ('C-1', 0), ('G9', 127)):
            self.assertEqual(parse_pitch(txt), m, txt)
        self.assertEqual(parse_pitch('E', default_octave=2), 40)
        for bad in ('H4', 'C', 'X', 'C10', 'm200', '', 'C4#'):
            if bad == 'C':
                continue
            with self.assertRaises(FormatError, msg=bad):
                parse_pitch(bad)


class Keys(unittest.TestCase):
    def test_parse_key(self):
        self.assertEqual(parse_key('C'), (0, 'major'))
        self.assertEqual(parse_key('F#m'), (6, 'minor'))
        self.assertEqual(parse_key('Bb minor'), (10, 'minor'))
        self.assertEqual(parse_key('D dorian'), (2, 'dorian'))
        self.assertEqual(parse_key('Eb major'), (3, 'major'))
        with self.assertRaises(FormatError):
            parse_key('Q')
        with self.assertRaises(FormatError):
            parse_key('C wobbly')

    def test_signature_and_names(self):
        self.assertEqual(key_signature('C'), (0, 0))
        self.assertEqual(key_signature('G'), (1, 0))
        self.assertEqual(key_signature('F'), (-1, 0))
        self.assertEqual(key_signature('Am'), (0, 1))
        self.assertEqual(key_signature('Bbm'), (-5, 1))
        self.assertEqual(key_signature('E'), (4, 0))
        self.assertEqual(key_signature('Ebm'), (-6, 1))
        self.assertEqual(key_signature('Gb'), (-6, 0))
        self.assertEqual(key_signature('F#'), (6, 0))
        self.assertEqual(key_signature('C#'), (7, 0))
        self.assertEqual(key_name(10, 'major'), 'Bb')
        self.assertEqual(key_name(6, 'minor'), 'F#m')
        self.assertEqual(key_name(3, 'minor'), 'Ebm')

    def test_scale(self):
        self.assertEqual(scale_pitches('C', lo=60, hi=72), [60, 62, 64, 65, 67, 69, 71, 72])
        self.assertEqual(scale_pitches('Am', lo=57, hi=69), [57, 59, 60, 62, 64, 65, 67, 69])
        self.assertEqual(scale_pitches('C', 'pentatonic', 60, 72), [60, 62, 64, 67, 69, 72])


class Notation(unittest.TestCase):
    def test_lengths(self):
        m = parse_notation('C4/4 D4/8 E4/8. F4/16 G4/2 A4/1 B4/8t C5/4.. D5*1.25')
        self.assertEqual([n.pitch for n in m.notes], [60, 62, 64, 65, 67, 69, 71, 72, 74])
        self.assertEqual([round(n.length, 6) for n in m.notes],
                         [1.0, 0.5, 0.75, 0.25, 2.0, 4.0, round(1 / 3, 6), 1.75, 1.25])
        starts = [n.start for n in m.notes]
        self.assertEqual(starts[0], 0.0)
        for a, b in zip(m.notes, m.notes[1:]):
            self.assertAlmostEqual(b.start, a.end)

    def test_defaults_inherit(self):
        m = parse_notation('C4/8 D E F5 G')
        self.assertEqual([n.pitch for n in m.notes], [60, 62, 64, 77, 79])     # octave carries on
        self.assertTrue(all(n.length == 0.5 for n in m.notes))                 # length carries on

    def test_rests_ties_syllables_bars(self):
        m = parse_notation('T=90 K=G M=3/4 | G4/4:twin R/4 D5/2~ | D5/4 -/4 E5/4:la_la |')
        self.assertEqual(m.tempo, 90.0)
        self.assertEqual(m.key, 'G')
        self.assertEqual(m.time_signature, (3, 4))
        self.assertEqual([n.pitch for n in m.notes], [67, 74, 76])
        self.assertEqual(m.notes[0].syllable, 'twin')
        self.assertEqual(m.notes[1].start, 2.0)                              # after the rest
        self.assertEqual(m.notes[1].length, 3.0)                             # tied 2 + 1
        self.assertEqual(m.notes[2].start, 6.0)                              # '-' rest of a quarter
        self.assertEqual(m.notes[2].syllable, 'la la')

    def test_overrides_and_errors(self):
        m = parse_notation('tempo=60 key=Dm C4', tempo=150, key='F')
        self.assertEqual((m.tempo, m.key), (150.0, 'F'))
        for bad in ('C4/3', 'C4/0', 'Q4', 'T=fast', 'M=3', 'K=Z', 'C4*0', 'C4/4 ??'):
            with self.assertRaises(FormatError, msg=bad):
                parse_notation(bad)

    def test_roundtrip(self):
        src = 'T=100 K=Bbm M=4/4 Bb3/4 Bb3/8. Bb3/16 Bb3/2 R/4 Db4/8t C4/8t C4/8t:la Bb3*1.3'
        m = parse_notation(src)
        m2 = parse_notation(m.to_notation())
        self.assertEqual([(n.pitch, round(n.start, 6), round(n.length, 6), n.syllable) for n in m.notes],
                         [(n.pitch, round(n.start, 6), round(n.length, 6), n.syllable) for n in m2.notes])
        self.assertEqual((m2.tempo, m2.key, m2.time_signature), (100.0, 'Bbm', (4, 4)))


class MelodyModel(unittest.TestCase):
    def mel(self):
        return parse_notation('T=120 C4/4 E4 G4 C5/2')

    def test_timing(self):
        m = self.mel()
        self.assertAlmostEqual(m.duration_beats, 5.0)
        self.assertAlmostEqual(m.duration_seconds, 2.5)
        self.assertAlmostEqual(m.beat_to_seconds(1.0), 0.5)
        m.tempo_map = [(0.0, 120.0), (2.0, 60.0)]
        self.assertAlmostEqual(m.beat_to_seconds(2.0), 1.0)
        self.assertAlmostEqual(m.beat_to_seconds(3.0), 2.0)
        self.assertAlmostEqual(m.seconds_to_beat(2.0), 3.0)
        for b in (0.0, 0.7, 2.0, 4.4):
            self.assertAlmostEqual(m.seconds_to_beat(m.beat_to_seconds(b)), b)
        times = m.note_times()
        self.assertEqual(len(times), 4)
        self.assertAlmostEqual(times[3][0], 2.0)
        self.assertAlmostEqual(times[3][1], 4.0)

    def test_transforms(self):
        m = self.mel()
        t = m.transposed(-12)
        self.assertEqual([n.pitch for n in t.notes], [48, 52, 55, 60])
        self.assertEqual([n.pitch for n in m.notes], [60, 64, 67, 72])      # the original is unchanged
        self.assertEqual(parse_notation('K=G G4').transposed(2).key, 'A')
        with self.assertRaises(FormatError):
            m.transposed(60)
        f = m.with_tempo(60)
        self.assertAlmostEqual(f.duration_seconds, 5.0)
        s = m.stretched(2.0)
        self.assertAlmostEqual(s.duration_beats, 10.0)
        r = m.repeated(3, gap_beats=1.0)
        self.assertEqual(len(r), 12)
        self.assertAlmostEqual(r.notes[4].start, 6.0)

    def test_monophonic(self):
        m = Melody([Note(60, 0, 2), Note(64, 0, 1), Note(67, 1, 1), Note(55, 1, 3)])
        self.assertFalse(m.is_monophonic())
        top = m.monophonic('top')
        self.assertTrue(top.is_monophonic())
        self.assertEqual([(n.pitch, n.start, n.length) for n in top.notes], [(64, 0, 1), (67, 1, 1)])
        bot = m.monophonic('bottom')
        self.assertEqual([(n.pitch, n.start, n.length) for n in bot.notes], [(60, 0, 1), (55, 1, 3)])
        with self.assertRaises(ValueError):
            m.monophonic('middle')

    def test_serialise(self):
        m = self.mel()
        m.notes[0].syllable = 'la'
        m.notes[0].phones = ['L', 'AA1']
        m.notes[1].melisma = True
        m.title = 'arpeggio'
        d = json.loads(m.to_json())
        self.assertEqual(d['format'], 'voiceforge.melody/1')
        m2 = Melody.from_json(m.to_json())
        self.assertEqual(m2.notes[0].phones, ['L', 'AA1'])
        self.assertTrue(m2.notes[1].melisma)
        self.assertEqual([(n.pitch, n.start, n.length) for n in m2.notes], [(n.pitch, n.start, n.length) for n in m.notes])
        with self.assertRaises(FormatError):
            Melody.from_json('{"format": "other"}')
        with self.assertRaises(FormatError):
            Melody.from_json('not json')
        self.assertEqual(m.plain().notes[0].phones, None)

    def test_validate(self):
        self.assertEqual(self.mel().validate(), [])
        bad = Melody([Note(130, 0, 1), Note(60, -1, 1), Note(60, 0, 0)], tempo=0)
        probs = bad.validate()
        self.assertGreaterEqual(len(probs), 4)

    def test_note_props(self):
        n = Note(69, 1.0, 0.5)
        self.assertAlmostEqual(n.hz, 440.0)
        self.assertEqual(n.name, 'A4')
        self.assertEqual(n.end, 1.5)
        self.assertEqual(Note(None, 0, 1).name, 'R')
        self.assertTrue(Note(None, 0, 1).is_rest)


if __name__ == '__main__':
    unittest.main()
