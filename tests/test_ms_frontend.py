"""Tests for voiceforge.ms.frontend (offline English text -> PhoneFile phones).

Expected phone strings below were read from the real engine (sapi4render --dump-segments, Sam);
the engine comparison at the end runs live when the engine is available (VOICEFORGE_FAST=1 skips).

Run: ``py -X utf8 -m unittest tests.test_ms_frontend -v``
"""
import os
import shutil
import sys
import tempfile
import unittest

from voiceforge.ms import frontend as F
from tests import needs_frontend_data

FAST = os.environ.get('VOICEFORGE_FAST') == '1'


def engine_available() -> bool:
    if FAST or sys.platform != 'win32':
        return False
    try:
        from voiceforge.engines import sapi4
        return sapi4.available()
    except Exception:
        return False


def phones(text):
    return [' '.join(w.phones) for w in F.text_to_phones(text)]


def lev(a, b):
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[-1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


@needs_frontend_data
class TestRobustness(unittest.TestCase):
    def test_empty_and_odd_input(self):
        self.assertEqual(F.text_to_phones(''), [])
        self.assertEqual(F.text_to_phones('   \n\t '), [])
        self.assertEqual(F.text_to_phones(None), [])
        self.assertEqual(F.text_to_phones('中文 Да'), [])   # no Latin letters
        self.assertEqual(F.text_to_phones('...?!,'), [])
        with self.assertRaises(TypeError):
            F.normalize(123)

    def test_unicode_folding(self):
        a = phones('café naïve “quoted” — dash…')
        b = phones('cafe naive "quoted" - dash...')
        self.assertEqual(a, b)
        ws = F.text_to_phones('It’s fine.')
        self.assertEqual(ws[0].text, "It's")

    def test_very_long_input(self):
        text = ('The quick brown fox, 42 times. ' * 400) + 'x' * 5000
        ws = F.text_to_phones(text)
        self.assertGreater(len(ws), 2400)
        self.assertTrue(all(w.phones for w in ws))
        self.assertTrue(all(len(w.phones) < 200 for w in ws))

    def test_phone_set(self):
        ws = F.text_to_phones('Zyxomorph quizzically jabbers 1,234 xylophones, 388 or 2,388th, at 3:45 PM, $9.99!')
        for w in ws:
            for p in w.phones:
                self.assertIn(p, F.FRONTEND_PHONES, (w.text, p))
            self.assertIn(w.punct, ('',) + F.PHRASE_PUNCT)
            self.assertTrue(w.source)
        self.assertEqual(ws[-1].punct, '!')

    def test_word_dict_roundtrip(self):
        w = F.text_to_phones('hello')[0]
        self.assertEqual(F.Word.from_dict(w.to_dict()), w)


class TestWordForms(unittest.TestCase):
    """The word-form step (-s, -ed, -ing, -er, -est, -ly, -ness of a lexicon word) and the engine's habits."""

    LEX = F.Lexicon({'plate': 'P L EY1 T'.split(), 'plat': 'P L AE1 T'.split(), 'hop': 'HH AA1 P'.split(),
                     'hope': 'HH OW1 P'.split(), 'plan': 'P L AE1 N'.split(), 'plane': 'P L EY1 N'.split(),
                     'wander': 'W AA1 N D ER0'.split(), 'handle': 'HH AE1 N D AH0 L'.split(),
                     'simple': 'S IH1 M P AH0 L'.split(), 'real': 'R IY1 L'.split(),
                     'gentle': 'JH EH1 N T AH0 L'.split(), 'kind': 'K AY1 N D'.split(), 'box': 'B AA1 K S'.split(),
                     'walk': 'W AO1 K'.split(), 'city': 'S IH1 T IY0'.split(), 'dog': 'D AO1 G'.split()})

    def form(self, w):
        return ' '.join(F._morph(w, self.LEX) or ['-'])

    def test_word_forms(self):
        for w, want in (('plates', 'P L EY1 T S'),             # 'plate' + s, not 'plat' + es
                        ('boxes', 'B AA1 K S IH0 Z'), ('cities', 'S IH1 T IY0 Z'), ('dogs', 'D AO1 G Z'),
                        ('hoped', 'HH OW1 P T'), ('hoping', 'HH OW1 P IH0 NG'),    # 'hope', not 'hop'
                        ('hopped', 'HH AA1 P T'), ('planed', 'P L EY1 N D'), ('walked', 'W AO1 K T'),
                        ('wandering', 'W AA1 N D AH0 R IH0 NG'), ('wanderer', 'W AA1 N D AH0 R ER0'),
                        ('handling', 'HH AE1 N D L IH0 NG'), ('handler', 'HH AE1 N D L ER0'),
                        ('simplest', 'S IH1 M P L AH0 S T'),
                        ('really', 'R IY1 L IY0'), ('gently', 'JH EH1 N T L IY0'), ('simply', 'S IH1 M P L IY0'),
                        ('kindly', 'K AY1 N D L IY0'), ('kindness', 'K AY1 N D N IH0 S'),
                        ('kinder', 'K AY1 N D ER0'), ('kindest', 'K AY1 N D AH0 S T')):
            self.assertEqual(self.form(w), want, w)
        self.assertEqual(self.form('zzzing'), '-')
        self.assertEqual(F._word_phones('handling', self.LEX, None), (['HH AE1 N D L IH0 NG'.split()], 'morph'))

    def test_unranked_words(self):
        tmp = tempfile.mkdtemp(prefix='vf_frontend_')
        try:
            path = os.path.join(tmp, 'lexicon.tsv')
            with open(path, 'w', encoding='utf-8') as f:
                f.write('; comment\nthe\tDH AH0\ncat\tK AE1 T\n%s: dictionary words\nzest\tZ EH1 S T\n'
                        'cat\tK AA1 T\n' % F.UNRANKED_MARK)
            lx = F.Lexicon.load(path)
            self.assertEqual(lx.get('zest'), ['Z', 'EH1', 'S', 'T'])
            self.assertEqual(lx.get('cat'), ['K', 'AE1', 'T'])             # the first entry wins
            self.assertEqual(lx.rank, {'the': 0, 'cat': 1})
            self.assertEqual(len(lx), 3)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@needs_frontend_data
class TestEngineReadings(unittest.TestCase):
    """Normalisation against readings observed in the engine."""

    def test_lexicon_words(self):
        self.assertEqual(phones('Hello world'), ['HH EH0 L OW1', 'W ER1 L D'])
        self.assertEqual(phones('the end'), ['DH IY1', 'EH1 N D'])          # 'the' before a vowel
        self.assertEqual(phones('the dog')[0], 'DH AH0')

    def test_numbers(self):
        self.assertEqual(phones('1999'), ['N AY1 N T IY0 N N AY0 N DX IY0 N AY1 N'])
        self.assertEqual(phones('1900'), ['N AY0 N T IY1 N', 'HH AH1 N D R IH0 D'])
        self.assertEqual(phones('1066'), ['W AH1 N TH AW1 Z AH0 N D S IH0 K S T IY0 S IH1 K S'])
        self.assertEqual(phones('2005'), ['T UW1 TH AW1 Z AH0 N D F AY1 V'])
        self.assertEqual(phones('1,234,567'), ['W AH1 N M IH1 L Y AH0 N T UW1 HH AH0 N D R IH0 D TH ER0 DX IY0 F AO1 R '
                                               'TH AW1 Z AH0 N D F AY1 V HH AH0 N D R IH0 D S IH0 K S T IY0 S EH1 V AH0 N'])
        self.assertEqual(phones('45%'), ['F AO0 R DX IY0 F AY1 V', 'P ER0 S EH1 N T'])
        self.assertEqual(phones('-7'), ['M AY1 N AH0 S', 'S EH1 V AH0 N'])
        self.assertEqual(phones('3.14')[:3], ['TH R IY1', 'P OY0 N T', 'W AH1 N'])
        self.assertEqual(len(phones('1234567890123456789')), 19)              # digit by digit

    def test_ordinals(self):
        self.assertEqual(phones('21st'), ['T W EH0 N T IY0 F ER1 S T'])
        self.assertEqual(phones('103rd'), ['W AH1 N HH AH0 N D R IH0 D TH ER1 D'])
        self.assertEqual(phones('2nd'), ['S EH1 K AH0 N D'])
        self.assertEqual(phones('388'), ['TH R IY1 HH AH0 N D R IH0 D', 'EY0 DX IY0', 'EY1 T'])   # engine splits it
        self.assertEqual(phones('1000th'), ['W AH1 N TH AW1 Z AH0 N D TH'])

    def test_money_and_time(self):
        self.assertEqual(phones('$3.50'), ['TH R IY1', 'D AA1 L ER0 Z', 'AE0 N D F IH1 F T IY0', 'S EH1 N T S'])
        self.assertEqual(phones('$12'), ['T W EH1 L V', 'D AA1 L ER0 Z'])
        self.assertEqual(phones('3:00'), ['TH R IY1'])
        self.assertEqual(phones('3:05'), ['TH R IY1', 'OW1', 'F AY1 V'])
        self.assertEqual(phones('3:45'), ['TH R IY1', 'F AO0 R DX IY0 F AY1 V'])
        ws = F.text_to_phones('$3.50')
        self.assertEqual(len(set(w.token for w in ws)), 1)

    def test_dates_and_fractions(self):
        # engine: M/D/Y with a valid month and day is a date with the engine's own month reading
        self.assertEqual(phones('12/25/2024'), ['D IH0 S EH1 M B ER0', 'T W EH0 N T IY0 F IH1 F TH',
                                               'T UW1 TH AW1 Z AH0 N D T W EH0 N T IY0 F AO1 R'])
        self.assertEqual(phones('1/5/99')[0], 'JH AE1 N Y UH0 EH0 R IY0')
        self.assertEqual(phones('8/9/2001')[0], 'AA1 G AH0 S T')           # not the adjective 'august'
        self.assertEqual(phones('2/3/04')[-1], 'F AO1 R')                   # short year: a plain number
        # an impossible month reads the numbers, without 'slash'
        self.assertEqual(phones('13/25/2024')[:2], ['TH ER0 T IY1 N', 'T W EH0 N T IY0 F AY1 V'])
        # two numbers are a fraction, even when they could be a month and a day
        self.assertEqual(phones('3/4'), ['TH R IY1', 'OW1 V ER0', 'F AO1 R'])
        self.assertEqual(phones('12/25'), ['T W EH1 L V', 'OW1 V ER0', 'T W EH0 N T IY0 F AY1 V'])

    def test_acronyms_abbreviations(self):
        self.assertEqual(phones('ABC'), ['EY0 B IY0 S IY1'])
        self.assertEqual(phones('USA'), ['Y UW0 EH0 S EY1'])
        self.assertEqual(phones('HTTP'), ['EY1 CH', 'T IY1', 'T IY1', 'P IY1'])
        self.assertEqual(phones('p.m.'), ['P IY0 EH1 M'])
        self.assertEqual(phones('Dr. Smith')[0], 'D AA1 K T ER0')
        self.assertEqual(phones('Elm Dr. is')[1], 'D R AY1 V')
        self.assertEqual(phones('Oak St. near')[1], 'S T R IY1 T')
        self.assertEqual(phones('Mr. Jones')[0], 'M IH1 S T ER0')
        self.assertEqual(F.spell('ab', one_word=False), [['EY1'], ['B', 'IY1']])

    def test_punctuation(self):
        ws = F.text_to_phones('Well, yes; no: maybe. Really? Wow! Dr. Who - fine')
        self.assertEqual([w.punct for w in ws], [',', ';', ':', '.', '?', '!', '', '-', ''])
        toks = F.words_to_tokens(ws[:2])
        self.assertEqual(toks[:3], ['#', 'W', 'EH1'])
        self.assertIn('SIL', toks)


@needs_frontend_data
class TestLexiconAndLTS(unittest.TestCase):
    def test_lexicon(self):
        lx = F.lexicon()
        self.assertGreater(len(lx), 15000)
        self.assertEqual(lx.get('the'), ['DH', 'AH0'])
        self.assertLess(lx.rank['the'], 5)
        self.assertIsNone(lx.get('zzqqxx'))
        lx2 = F.Lexicon()
        lx2.add('voiceforge', ['V', 'OY1', 'S', 'F', 'AO1', 'R', 'JH'])
        self.assertEqual(F.text_to_phones('VoiceForge', lex=lx2)[0].phones[:2], ['V', 'OY1'])
        with self.assertRaises(Exception):
            lx2.add('bad', ['QQ'])

    def test_lts_model(self):
        m = F.lts_model()
        self.assertGreater(m.n_nodes(), 1000)
        p = m.predict('blorptastic')
        self.assertTrue(p and all(x in F.FRONTEND_PHONES for x in p))
        self.assertEqual(m.predict(''), [])
        self.assertEqual(m.predict('123'), [])
        # serialisation round trip
        m2 = F.LTSModel.from_json(m.to_json())
        for w in ('zorbix', 'quantumly', 'flimflammery', "can't"):
            self.assertEqual(m2.predict(w), m.predict(w))
        # OOV words go through morphology or LTS
        ws = F.text_to_phones('flurbles snorgified')
        self.assertTrue(all(w.source in ('lts', 'morph') for w in ws))

    def test_morphology(self):
        ws = F.text_to_phones("dog's")
        self.assertEqual(ws[0].phones[-1], 'Z')

    def test_train_lts_small(self):
        lex = {'cat': 'K AE1 T'.split(), 'bat': 'B AE1 T'.split(), 'cab': 'K AE1 B'.split(),
               'tab': 'T AE1 B'.split(), 'bit': 'B IH1 T'.split(), 'kit': 'K IH1 T'.split()}
        m = F.train_lts(lex)
        self.assertEqual(m.predict('cat'), ['K', 'AE1', 'T'])
        self.assertEqual(m.predict('tit')[1:], ['IH1', 'T'])
        al = F.align_lexicon({'box': ['B', 'AA1', 'K', 'S']})
        self.assertEqual(al['box'], ['B', 'AA1', 'K S'])

    def test_lts_heldout_accuracy(self):
        """Letter-to-sound trained WITHOUT a held-out 10% of the lexicon (crc32 split) must get a
        reasonable share of those words exactly right (engine pronunciations as reference)."""
        import zlib
        lx = F.lexicon()
        items = [(w, p) for w, p in lx.entries.items() if '#' not in p and w.isalpha()]
        items.sort()
        test = [(w, p) for w, p in items if zlib.crc32(w.encode()) % 10 == 0][:600]
        train = {w: p for w, p in items if zlib.crc32(w.encode()) % 10 != 0}
        m = F.train_lts(train)
        ok = sum(m.predict(w) == p for w, p in test)
        err = sum(lev(m.predict(w), p) for w, p in test)
        n = sum(len(p) for _, p in test)
        self.assertGreater(ok / len(test), 0.45)
        self.assertLess(err / n, 0.18)


@needs_frontend_data
@unittest.skipUnless(engine_available(), 'original engine not available (or VOICEFORGE_FAST=1)')
class TestAgainstEngine(unittest.TestCase):
    def test_sentences(self):
        from voiceforge.engines import sapi4
        from voiceforge import paths
        from voiceforge.ms.cart import rewrite_names
        texts = ['The quick brown fox jumps over the lazy dog.',
                 'Dr. Smith paid $3.50 at 3:05 on Jan. 3rd, 1999.',
                 'Microsoft Agent characters can speak with any voice you create.',
                 'Is the CPU at 45% or 50%?']
        err = n = 0
        for t in texts:
            r = sapi4.render(t, voice_file=paths.stock_ms_voice('sam'), dump_segments=True)
            ref = rewrite_names([s.name for s in r.segments.segments if s.unit])
            mine = rewrite_names([p for w in F.text_to_phones(t) for p in w.phones])
            err += lev(mine, ref)
            n += len(ref)
        self.assertLess(err / n, 0.06)

    def test_dates_fractions_numbers_exact(self):
        from voiceforge.engines import sapi4
        from voiceforge import paths
        from voiceforge.ms.cart import rewrite_names
        texts = ['On 12/25/2024 we met.', 'On 1/5/99 we met.', 'On 2/3/04 we met.', 'On 8/9/2001 we met.',
                 'On 13/25/2024 we met.', 'Use 3/4 cup on 12/25.', 'I saw 99 cats in 1999.']
        for t in texts:
            r = sapi4.render(t, voice_file=paths.stock_ms_voice('sam'), dump_segments=True)
            ref = rewrite_names([s.name for s in r.segments.segments if s.unit])
            mine = rewrite_names([p for w in F.text_to_phones(t) for p in w.phones])
            self.assertEqual(mine, ref, t)


if __name__ == '__main__':
    unittest.main()
