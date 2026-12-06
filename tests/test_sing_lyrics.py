"""Tests for voiceforge.sing.lyrics: syllabification and one-syllable-per-note assignment.

The offline front end is used (``phones_source='python'``), so no engine is needed; one test checks
the engine's own phones when sapi4render and stock Sam are available (skipped otherwise and with
VOICEFORGE_FAST=1). Run: ``py -X utf8 -m unittest tests.test_sing_lyrics -v``
"""
import os
import unittest

from voiceforge.errors import FormatError
from voiceforge.sing.lyrics import (assign_lyrics, is_vowel, lyric_words, split_syllable, syllabify, syllable_labels,
                                    word_phones)
from voiceforge.sing.melody import parse_notation

FAST = os.environ.get('VOICEFORGE_FAST') == '1'


def need_frontend(case):
    """Skip when the offline front end's data (engine-derived lexicon, kept out of public
    releases) is not installed."""
    try:
        from voiceforge.ms import frontend
        frontend.lexicon()
        frontend.lts_model()
    except Exception as e:                       # FormatError: data file missing
        case.skipTest('offline front-end data not available: %s' % e)


def syl(phones):
    return [str(s) for s in syllabify(phones.split())]


class Syllables(unittest.TestCase):
    def test_maximal_onset(self):
        self.assertEqual(syl('T W IH1 NG K AH0 L'), ['T W IH1 NG', 'K AH0 L'])
        self.assertEqual(syl('L IH1 T AH0 L'), ['L IH1', 'T AH0 L'])
        self.assertEqual(syl('S T AA1 R'), ['S T AA1 R'])
        self.assertEqual(syl('EH1 K S T R AH0'), ['EH1 K', 'S T R AH0'])          # "extra": STR is an onset
        self.assertEqual(syl('AE1 B S T R AE0 K T'), ['AE1 B', 'S T R AE0 K T'])
        self.assertEqual(syl('W AH1 N D ER0'), ['W AH1 N', 'D ER0'])
        self.assertEqual(syl('HH EH0 L OW1'), ['HH EH0', 'L OW1'])
        self.assertEqual(syl('IY1 V IH0 NG'), ['IY1', 'V IH0 NG'])
        self.assertEqual(syl('AY1'), ['AY1'])
        self.assertEqual(syl('# S IH1 NG IH0 NG SIL'), ['S IH1', 'NG IH0 NG'][:1] + ['NG IH0 NG'] if False else
                         ['S IH1 NG', 'IH0 NG'])                                   # NG is never an onset

    def test_no_vowel(self):
        self.assertEqual(syl('HH M M'), ['HH M M'])
        s = split_syllable(['HH', 'M'])
        self.assertEqual((s.onset, s.nucleus, s.coda), (['HH'], ['M'], []))
        s = split_syllable(['S', 'T'])
        self.assertEqual(s.nucleus, ['S'])
        self.assertEqual(syllabify([]), [])

    def test_is_vowel(self):
        self.assertTrue(is_vowel('AA1'))
        self.assertTrue(is_vowel('ER0'))
        self.assertTrue(is_vowel('AH'))
        self.assertFalse(is_vowel('NG'))
        self.assertFalse(is_vowel('SIL'))

    def test_labels(self):
        self.assertEqual(syllable_labels('twin-kle', 2), ['twin', 'kle'])
        self.assertEqual(syllable_labels('star', 1), ['star'])
        self.assertEqual(syllable_labels('wonder', 2, [1, 1], [1, 0]), ['won', 'der'])
        self.assertEqual(syllable_labels('twinkle', 2, [2, 1], [1, 1]), ['twin', 'kle'])
        self.assertEqual(syllable_labels('little', 2, [1, 1], [0, 1]), ['lit', 'tle'])
        self.assertEqual(syllable_labels('extra', 2, [0, 3], [1, 0]), ['ex', 'tra'])
        self.assertEqual(syllable_labels('singing', 2, [1, 0], [1, 1]), ['sing', 'ing'])
        self.assertEqual(syllable_labels('hello', 2, [1, 1], [0, 0]), ['hel', 'lo'])
        self.assertEqual(syllable_labels('evening', 2, [0, 1], [0, 1]), ['eve', 'ning'])
        lab = syllable_labels('wonder', 2)
        self.assertEqual(len(lab), 2)
        self.assertEqual(''.join(lab), 'wonder')
        self.assertTrue(all(lab))
        lab = syllable_labels('rhythm', 2)
        self.assertEqual(''.join(lab), 'rhythm')
        self.assertEqual(len(syllable_labels('a', 3)), 3)


class Words(unittest.TestCase):
    def setUp(self):
        need_frontend(self)

    def test_python_phones(self):
        ph, src = word_phones(['twinkle', 'star', '42'], 'python')
        self.assertEqual(src, 'python')
        self.assertEqual(ph[1], ['S', 'T', 'AA1', 'R'])
        self.assertGreaterEqual(sum(1 for p in ph[2] if is_vowel(p)), 3)      # forty-two
        with self.assertRaises(ValueError):
            word_phones(['a'], 'magic')

    def test_lyric_words_markers(self):
        ws = lyric_words('Twin-kle, _ little %% star!', 'python')
        self.assertEqual([w.mark or w.text for w in ws], ['Twin-kle', 'melisma', 'little', 'skip', 'skip', 'star'])
        self.assertEqual(ws[0].labels, ['Twin', 'kle'])
        self.assertEqual(len(ws[0].syllables), 2)
        self.assertEqual(lyric_words('... !!', 'python'), [])

    @unittest.skipIf(FAST, 'VOICEFORGE_FAST=1: no engine runs')
    def test_engine_phones(self):
        ph, src = word_phones(['twinkle', 'Dr', 'star'], 'auto')      # as lyric_words passes it
        if src != 'engine':
            self.skipTest('the Microsoft engine (sapi4render + stock Sam) is not available')
        self.assertEqual(ph[0], ['T', 'W', 'IH1', 'NG', 'K', 'AH0', 'L'])
        self.assertEqual(ph[2], ['S', 'T', 'AA1', 'R'])
        self.assertEqual(sum(1 for p in ph[1] if is_vowel(p)), 2)                # "doctor"


class Assign(unittest.TestCase):
    def setUp(self):
        need_frontend(self)

    def mel(self, n=8):
        return parse_notation(' '.join(['C4/4', 'D4', 'E4', 'F4', 'G4', 'A4', 'B4', 'C5'][:n]))

    def test_one_per_note(self):
        m = assign_lyrics(self.mel(), 'twinkle twinkle little star', phones_source='python')
        sung = [n for n in m.notes if n.pitch is not None]
        self.assertEqual(len(sung), 7)                                            # underflow='stop'
        self.assertEqual([n.syllable for n in sung][:2], ['twin', 'kle'])
        self.assertEqual(sung[0].phones, ['T', 'W', 'IH1', 'NG'])
        self.assertEqual(sung[1].phones, ['K', 'AH0', 'L'])
        self.assertEqual(sung[0].word, 'twinkle')
        self.assertIsNone(sung[1].word)
        self.assertEqual([n.word_index for n in sung], [0, 0, 1, 1, 2, 2, 3])
        self.assertIsNone(self.mel().notes[0].phones)                            # the input is not modified

    def test_melisma_and_skip(self):
        m = assign_lyrics(self.mel(), 'la _ _ ma % la', phones_source='python')
        ns = m.notes
        self.assertEqual(ns[0].phones, ['L', 'AA1'])
        self.assertTrue(ns[1].melisma and ns[2].melisma)
        self.assertEqual(ns[1].word_index, ns[0].word_index)
        self.assertEqual(ns[3].phones, ['M', 'AA1'])
        self.assertIsNone(ns[4].pitch)                                            # '%' = rest
        self.assertEqual(ns[5].phones, ['L', 'AA1'])
        self.assertEqual(len(ns), 6)

    def test_overflow(self):
        text = 'one two three four five six'
        rep = assign_lyrics(self.mel(4), text, phones_source='python')
        self.assertEqual(len(rep.notes), 6)
        self.assertEqual([n.pitch for n in rep.notes], [60, 62, 64, 65, 60, 62])  # the melody played again
        sq = assign_lyrics(self.mel(4), text, overflow='squeeze', phones_source='python')
        self.assertEqual(len(sq.notes), 6)
        self.assertAlmostEqual(sum(n.length for n in sq.notes[3:]), 1.0)
        self.assertEqual(sq.duration_beats, 4.0)
        dr = assign_lyrics(self.mel(4), text, overflow='drop', phones_source='python')
        self.assertEqual(len(dr.notes), 4)
        self.assertTrue(all(n.phones for n in dr.notes))

    def test_underflow(self):
        m = self.mel(6)
        self.assertEqual(len(assign_lyrics(m, 'la la', phones_source='python').notes), 2)
        r = assign_lyrics(m, 'la la', underflow='rest', phones_source='python')
        self.assertEqual([n.pitch is None for n in r.notes], [False, False, True, True, True, True])
        mel = assign_lyrics(m, 'la la', underflow='melisma', phones_source='python')
        self.assertTrue(all(n.melisma for n in mel.notes[2:]))
        rp = assign_lyrics(m, 'la ma', underflow='repeat', phones_source='python')
        self.assertEqual([n.phones[0] for n in rp.notes], ['L', 'M', 'L', 'M', 'L', 'M'])
        vw = assign_lyrics(m, 'la', underflow='vowel', phones_source='python')
        self.assertEqual(len(vw.notes), 6)
        self.assertIsNone(vw.notes[3].phones)
        for bad in ({'overflow': 'x'}, {'underflow': 'x'}):
            with self.assertRaises(ValueError):
                assign_lyrics(m, 'la', phones_source='python', **bad)
        with self.assertRaises(FormatError):
            assign_lyrics(m, '!!! ...', phones_source='python')

    def test_polyphonic_input_is_reduced(self):
        m = parse_notation('C4/4 E4')
        m.notes.append(type(m.notes[0])(67, 0.0, 1.0))
        out = assign_lyrics(m, 'la la', phones_source='python')
        self.assertTrue(out.is_monophonic())
        self.assertEqual([n.pitch for n in out.notes], [67, 64])


class WithoutFrontEndData(unittest.TestCase):
    """Release review (round 3): before ``voiceforge setup`` has built the front end's data (a clean
    clone), the offline lyrics path said only that a lexicon file was missing. It now says what to
    run, and stays a FormatError so the Sing page and the CLI still catch it."""

    def test_offline_phones_say_how_to_build_the_data(self):
        from unittest import mock
        from voiceforge import firstrun
        from tests.test_perform_timeline import no_frontend_data
        with no_frontend_data():
            with self.assertRaises(FormatError) as cm:
                word_phones(['hello'], source='python')
            with self.assertRaises(FormatError) as cm2:
                assign_lyrics(parse_notation('C4/4 D4/4'), 'hel-lo', phones_source='python')
            with mock.patch('voiceforge.sing.lyrics._engine_phones', return_value=None):
                with self.assertRaises(FormatError) as cm3:          # 'auto' without the engine
                    word_phones(['hello'], source='auto')
        for e in (cm.exception, cm2.exception, cm3.exception):
            self.assertEqual(str(e), firstrun.MISSING_HINT)
            self.assertNotIn('lexicon.tsv.gz', str(e))

    def test_other_front_end_errors_pass_through(self):
        from unittest import mock

        def bad(text):
            raise FormatError('front-end data file lts.json.gz is damaged')
        with mock.patch('voiceforge.firstrun.needed', return_value=False),                 mock.patch('voiceforge.ms.frontend.text_to_phones', side_effect=bad):
            with self.assertRaises(FormatError) as cm:
                word_phones(['hello'], source='python')
        self.assertIn('damaged', str(cm.exception))


if __name__ == '__main__':
    unittest.main()
