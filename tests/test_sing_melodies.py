"""Tests for voiceforge.sing.melodies: the public-domain tune library (note data only).

Run: ``py -X utf8 -m unittest tests.test_sing_melodies -v``
"""
import unittest

from voiceforge.errors import FormatError
from voiceforge.sing import melodies
from voiceforge.sing.melody import note_name


class Library(unittest.TestCase):
    def test_every_melody(self):
        self.assertGreaterEqual(len(melodies.names()), 7)
        for name in melodies.names():
            m = melodies.get(name)
            self.assertEqual(m.validate(), [], name)
            self.assertTrue(m.is_monophonic(), name)
            self.assertGreaterEqual(len(m.sung_notes), 12, name)
            lo, hi = m.pitch_range()
            self.assertLessEqual(hi - lo, 19, name)                     # singable: about an octave and a half
            self.assertTrue(48 <= lo and hi <= 84, '%s %s..%s' % (name, note_name(lo), note_name(hi)))
            # note data only: no lyrics or phones in the library
            self.assertTrue(all(n.syllable is None and n.phones is None for n in m.notes), name)
            self.assertIn('public domain', m.source)
            info = melodies.info(name)
            for key in ('title', 'composer', 'year', 'license', 'notes_about', 'tempo', 'key', 'n_notes', 'seconds'):
                self.assertIn(key, info, name)
            self.assertNotIn('notation', info)
            self.assertIn('public domain', info['license'])
            self.assertGreater(info['seconds'], 5.0)

    def test_known_openings(self):
        self.assertEqual([n.name for n in melodies.get('twinkle').notes[:7]],
                         ['C4', 'C4', 'G4', 'G4', 'A4', 'A4', 'G4'])
        self.assertEqual([n.name for n in melodies.get('ode_to_joy').notes[:4]], ['F#4', 'F#4', 'G4', 'A4'])
        self.assertEqual([n.name for n in melodies.get('mountain_king').notes[:7]],
                         ['B3', 'C#4', 'D4', 'E4', 'F#4', 'D4', 'F#4'])
        self.assertEqual([n.name for n in melodies.get('dies_irae').notes[:8]],
                         ['F4', 'E4', 'F4', 'D4', 'E4', 'C4', 'D4', 'D4'])
        self.assertEqual([n.name for n in melodies.get('westminster').notes[:4]], ['G#4', 'F#4', 'E4', 'B3'])
        fm = melodies.get('funeral_march')
        self.assertEqual([n.length for n in fm.notes[:4]], [1.0, 0.75, 0.25, 2.0])

    def test_bars_add_up(self):
        for name in ('twinkle', 'ode_to_joy', 'mountain_king', 'frere_jacques', 'scale'):
            m = melodies.get(name)
            beats = m.duration_beats
            self.assertAlmostEqual(beats % m.time_signature[0], 0.0, msg=name)

    def test_options_and_aliases(self):
        m = melodies.get('scale', tempo=60, transpose=-12)
        self.assertEqual(m.tempo, 60.0)
        self.assertEqual(m.notes[0].name, 'C3')
        self.assertEqual(melodies.get('chopin').title, melodies.get('funeral_march').title)
        self.assertEqual(melodies.info('Grieg')['name'], 'mountain_king')
        self.assertEqual(melodies.info('big-ben')['name'], 'westminster')
        with self.assertRaises(FormatError):
            melodies.get('no such tune')
        self.assertEqual(len(melodies.catalog()), len(melodies.names()))
        a, b = melodies.get('twinkle'), melodies.get('twinkle')
        a.notes[0].pitch = 0
        self.assertEqual(b.notes[0].pitch, 60)                         # fresh copies


if __name__ == '__main__':
    unittest.main()
