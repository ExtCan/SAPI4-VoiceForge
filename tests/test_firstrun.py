"""Tests for voiceforge.firstrun (the first-run build of the offline pronunciation data) and
voiceforge.cli_setup. Everything except :class:`TestRealEngine` uses a fake engine and runs anywhere."""
import argparse
import contextlib
import gzip
import io
import json
import os
import random
import re
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from voiceforge import cli_setup, firstrun
from voiceforge.errors import EngineError
from voiceforge.ms import frontend

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
BS = chr(92)

LET = {'a': 'AE1', 'b': 'B', 'c': 'K', 'd': 'D', 'e': 'EH1', 'f': 'F', 'g': 'G', 'h': 'HH', 'i': 'IH1', 'j': 'JH',
       'k': 'K', 'l': 'L', 'm': 'M', 'n': 'N', 'o': 'AA1', 'p': 'P', 'q': 'K', 'r': 'R', 's': 'S', 't': 'T',
       'u': 'AH1', 'v': 'V', 'w': 'W', 'x': 'K S', 'y': 'IY1', 'z': 'Z'}
DIG = ['Z IY1 R OW0', 'W AH1 N', 'T UW1', 'TH R IY1', 'F AO1 R', 'F AY1 V', 'S IH1 K S', 'S EH1 V AH0 N', 'EY1 T',
       'N AY1 N']


def fake_phones(tok: str) -> str:
    t = tok.lower()
    if re.fullmatch(r'\d+', t):
        return ' # '.join(DIG[int(c)] for c in t)
    m = re.fullmatch(r'(\d+)(st|nd|rd|th)', t)
    if m:
        return fake_phones(m.group(1)) + ' TH'
    return ' '.join(LET[c] for c in t if c in LET)


def recs(phones: str) -> list:
    return [{'name': p} for p in phones.split()] + [{'name': '#'}]


class FakeEngine(firstrun._Engine):
    """Synthesises --dump-segments record streams: each token gets a Wrd mark and letter phones.

    ``misread_index``: in batches of more than one token, the token at that index is read wrongly
    (like the engine reading two neighbouring numbers together), so only the check pass finds it."""

    def __init__(self, misread_index=None, fail_text=None):
        self.calls = 0
        self.lock = threading.Lock()
        self.misread_index = misread_index
        self.fail_text = fail_text

    def records(self, text):
        with self.lock:
            self.calls += 1
        if self.fail_text and self.fail_text in text:
            raise EngineError('fake failure')
        m = re.fullmatch(r'On (\d+)/1/2000\.', text)
        if m:
            month = firstrun.MONTHS[int(m.group(1)) - 1]
            return [recs('AA1 N') + recs(fake_phones(month)) + recs(fake_phones('1st')) + recs('T UW1 TH AW1 Z AH0 N D')]
        m = re.fullmatch(r'1((?:,000)+) \.', text)
        if m:
            scale = {1: 'TH AW1 Z AH0 N D', 2: 'M IH1 L Y AH0 N', 3: 'B IH1 L Y AH0 N', 4: 'T R IH1 L Y AH0 N'}
            return [recs(fake_phones('1')) + recs(scale[len(m.group(1)) // 4])]
        out = [{'name': 'SIL'}, {'name': '#'}]
        toks = [(mm.start(), mm.group()) for mm in re.finditer(r'[^ ]+', text)]
        toks = [(s, t[:-1] if t.endswith(',') else t) for s, t in toks]
        toks = [(s, t) for s, t in toks if t not in ('.', '')]
        for i, (s, t) in enumerate(toks):
            ph = self.phones(t, text, i)
            if (self.misread_index is not None and len(toks) > 1 and i == self.misread_index
                    and not text.startswith(firstrun.CARRIER[0])):
                ph = 'ZH ZH'
            out.append({'name': BS + 'Wrd=%d' % (2 * s) + BS})
            out += recs(ph)
        out.append({'name': 'SIL'})
        return [out]

    def phones(self, tok, text, index):
        return fake_phones(tok.rstrip('.') if not re.search(r'[a-z]\.[a-z]', tok) else tok)


class MsEngine(FakeEngine):
    """Reads 'ms.' like the real engine: 'milliseconds' in a list, 'Miz' in front of a name."""
    LIST = 'M IH1 L AH0 S EH0 K AH0 N D Z'
    TITLE = 'M IH1 Z'

    def phones(self, tok, text, index):
        if tok.lower() == 'ms.':
            return self.TITLE if (index == 0 and text.startswith('Ms. Smith')) else self.LIST
        return super().phones(tok, text, index)


def _words(text):
    """The tokens of a text as FakeEngine.records sees them, without a final period."""
    toks = [t[:-1] if t.endswith(',') else t for t in text.split()]
    return [t.rstrip('.') for t in toks if t not in ('.', '')]


class EndEngine(FakeEngine):
    """Reads the end of a text like the real engine: a word right before the period as an abbreviation
    ('ore.' is 'Oregon'), any other word there with the period read as 'point'."""
    OREGON = 'AO1 R AH0 G AA0 N'

    def phones(self, tok, text, index):
        if tok == 'ore.':
            return self.OREGON
        if tok.endswith('.') and not re.search(r'[a-z]\.[a-z]', tok):
            return fake_phones(tok[:-1]) + ' # P OY1 N T'
        return super().phones(tok, text, index)


class TogetherEngine(FakeEngine):
    """Reads two neighbours as one word, like the real engine reads 'no one': the first gets the phones of
    both, the second none. ``pairs``: the (first, second) words read together."""

    def __init__(self, pairs=(('no', 'one'),), delay=0.0, **kw):
        super().__init__(**kw)
        self.pairs = set(pairs)
        self.delay = delay

    def records(self, text):
        if self.delay:
            time.sleep(random.random() * self.delay)
        return super().records(text)

    def phones(self, tok, text, index):
        w = _words(text)
        word = tok.rstrip('.')
        nxt = w[index + 1] if index + 1 < len(w) else None
        prev = w[index - 1] if index else None
        if (word, nxt) in self.pairs:
            return fake_phones(word) + ' ' + fake_phones(nxt)
        if (prev, word) in self.pairs:
            return ''
        return super().phones(tok, text, index)


class SeveralEngine(FakeEngine):
    """Reads ``word`` as two words in a batch, as one word on its own (in the carrier sentence)."""

    def __init__(self, word, **kw):
        super().__init__(**kw)
        self.word = word

    def phones(self, tok, text, index):
        if tok.rstrip('.') == self.word and not text.startswith(firstrun.CARRIER[0]):
            return fake_phones(self.word) + ' # ZH'
        return super().phones(tok, text, index)


class TestParsing(unittest.TestCase):
    def test_join_offsets_are_utf16_bytes(self):
        text, starts = firstrun._join(['ab', 'c', 'def'], ', ', ' .')
        self.assertEqual(text, 'ab, c, def .')
        self.assertEqual(starts, {0: 'ab', 8: 'c', 14: 'def'})

    def test_words_from_records(self):
        u = [[{'name': '#'}, {'name': 'SIL'}, {'name': BS + 'Wrd=0' + BS}, {'name': 'HH'}, {'name': 'AH0'},
              {'name': '#'}, {'name': BS + 'Wrd=12' + BS}, {'name': 'W'}, {'name': 'AH1'}, {'name': 'N'},
              {'name': '#'}, {'name': 'T'}, {'name': 'UW1'}, {'name': '#'}, {'name': BS + 'Mrk=3' + BS},
              {'name': 'SIL'}]]
        got = firstrun.words_from_records(u, {0: 'ha', 12: '12'})
        self.assertEqual(got, {'ha': 'HH AH0', '12': 'W AH1 N # T UW1'})

    def test_unknown_offsets_are_ignored(self):
        u = [[{'name': BS + 'Wrd=4' + BS}, {'name': 'K'}, {'name': '#'}]]
        self.assertEqual(firstrun.words_from_records(u, {0: 'x'}), {})

    def test_ordinal_tokens(self):
        self.assertEqual([firstrun.ordinal_token(n) for n in (0, 1, 2, 3, 4, 11, 12, 13, 21, 101, 111, 112, 999)],
                         ['0th', '1st', '2nd', '3rd', '4th', '11th', '12th', '13th', '21st', '101st', '111th', '112th',
                          '999th'])

    def test_lists(self):
        self.assertEqual(len(firstrun.ABBREVIATIONS), len(set(firstrun.ABBREVIATIONS)))
        self.assertTrue(all(a.endswith('.') and a == a.lower() for a in firstrun.ABBREVIATIONS))
        for w in ('and', 'point', 'percent', 'minus', 'oh', 'dollar', 'dollars', 'cent', 'cents'):
            self.assertIn(w, firstrun.SPECIAL_WORDS)       # voiceforge.ms.frontend reads these keys
        self.assertEqual(len(firstrun.MONTHS), 12)
        self.assertTrue(set(firstrun.NAME_TITLES) <= set(firstrun.ABBREVIATIONS))
        self.assertIn('ms.', firstrun.NAME_TITLES)
        # 'dr.' and 'st.' are read before a name with the SPECIAL_WORDS 'doctor' and 'saint'
        self.assertFalse({'dr.', 'st.'} & set(firstrun.NAME_TITLES))
        self.assertTrue({'doctor', 'saint', 'drive', 'street'} <= set(firstrun.SPECIAL_WORDS))


class TestVocabulary(unittest.TestCase):
    def test_extra_text_only(self):
        v = firstrun.harvest_vocabulary(include_python=False, include_docs=False, include_pack=False,
                                        include_engine=False,
                                        extra_text=['The cat sat. The dog sat, the cat ran! A b x123 I'])
        d = dict(v)
        self.assertEqual(v[0], ('the', 3))
        self.assertEqual(d['cat'], 2)
        self.assertIn('a', d)
        self.assertIn('i', d)
        self.assertNotIn('b', d)                        # one letter: only 'a' and 'i'

    def test_speakable_filter(self):
        self.assertEqual(firstrun._speakable(['the', 'xkcd', 'rhythm', "don't", 'a', 'b', 'c3po']),
                         ['the', 'rhythm', "don't", 'a'])

    def test_inflections(self):
        got = firstrun.inflections(['make', 'carry', 'wish', 'play', 'walk', 'agree', 'runs', 'box', 'walks'])
        self.assertEqual(got, ['makes', 'maked', 'making', 'carries', 'carried', 'carrying', 'wishes', 'wished',
                               'wishing', 'plays', 'played', 'playing', 'walked', 'walking', 'agrees', 'agreed',
                               'agreeing'])                  # 'walks' is already there; short and -s words skipped

    def test_windows_words(self):
        tmp = tempfile.mkdtemp(prefix='vf_firstrun_')
        try:
            text = ('The printer is not ready. Check the printer cable. MyFunctionName xyz '
                    'The cable is loose here.')
            with open(os.path.join(tmp, 'fake.dll.mui'), 'wb') as f:
                f.write(b'MZ\0\0' + text.encode('utf-16-le') + b'\0\0ID_ONLY\0')
            with open(os.path.join(tmp, 'ignored.txt'), 'wb') as f:
                f.write('The printer printer printer'.encode('utf-16-le'))
            got = firstrun.windows_words(min_count=2, root=tmp)
            self.assertEqual(got, ['the', 'printer', 'is', 'cable'])   # 'check', 'ready'... occur once
            once = firstrun.windows_words(min_count=1, root=tmp)
            self.assertEqual(once[:4], ['the', 'printer', 'is', 'cable'])
            self.assertIn('check', once)
            self.assertNotIn('myfunctionname', got)         # identifiers are not message text
            self.assertEqual(firstrun.windows_words(root=os.path.join(tmp, 'missing')), [])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_extra_vocabulary_without_windows(self):
        self.assertEqual(firstrun.extra_vocabulary(['print', 'cable', 'prints'], include_windows=False),
                         ['printed', 'printing', 'cables', 'cabled', 'cabling'])

    def test_python_docstrings(self):
        n = 0
        for name, src in firstrun._python_sources():
            n += 1
            if n >= 5:
                break
        self.assertGreaterEqual(n, 1, 'the standard library sources were not found')


class TestDictionaries(unittest.TestCase):
    """The English spelling dictionaries of other programs: everyday words for the lexicon."""

    ADOBE = ('Common Files/Adobe/Acrobat/DC/Linguistics/Providers/Plugins2/AdobeHunspellPlugin/'
             'Dictionaries')

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='vf_firstrun_')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text):
        path = os.path.join(self.tmp, *rel.split('/'))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as f:
            f.write(text.encode('latin-1'))
        return path

    def test_read_dictionary(self):
        path = self.write('en_US.dic', "12\ncat/SM\nrun/ZGS\nParis/M\nNASA\ncan't\nmp3\nrhythm/S\nhmm\nna\xefve/Y\n"
                                       "b/M\na\ncat/S\n" + 'x' * 30 + 'a\nzebra\tst:zebra\n')
        self.assertEqual(firstrun.read_dictionary(path), ['cat', 'run', 'rhythm', 'a', 'zebra'])
        with self.assertRaises(OSError):
            firstrun.read_dictionary(os.path.join(self.tmp, 'missing.dic'))

    def test_find_dictionaries(self):
        pf, pf86 = os.path.join(self.tmp, 'pf'), os.path.join(self.tmp, 'pf86')
        a_gb = self.write('pf/%s/en_GB/en_GB.dic' % self.ADOBE, '1\ncolour\n')
        a_us = self.write('pf/%s/en_US/en_US.dic' % self.ADOBE, '1\ncolor\n')
        self.write('pf/%s/en_US/hyph_en_US.dic' % self.ADOBE, 'ISO8859-1\n.a4\n')    # hyphenation patterns
        self.write('pf/%s/de_DE/de_DE.dic' % self.ADOBE, '1\nhaus\n')                # not English
        ff = self.write('pf86/Mozilla Firefox/dictionaries/en-US.dic', '1\ncolor\n')
        lo = self.write('pf/LibreOffice/share/extensions/dict-en/en_AU.dic', '1\ncolour\n')
        self.write('pf/LibreOffice/share/extensions/dict-en/th_en_US_v2.dic', 'UTF-8\n')  # a thesaurus
        got = firstrun.find_dictionaries([pf, pf86, pf, os.path.join(self.tmp, 'missing'), None])
        self.assertEqual(got, [a_us, ff, a_gb, lo])                   # American English first, each once
        self.assertEqual(firstrun.find_dictionaries([os.path.join(self.tmp, 'missing')]), [])

    def build(self, sub, **kw):
        kw.setdefault('vocabulary', TestBuild.VOCAB)
        kw.setdefault('extra_words', 50)
        return firstrun.build(out_dir=os.path.join(self.tmp, sub), engine=FakeEngine(), threads=2,
                              lexicon_words=200, **kw)

    def test_build_with_dictionaries(self):
        a = self.write('a/en_US.dic', '5\nthe/S\nzap/S\nzip\nZurich\nzoom/S\n')
        b = self.write('b/en_GB.dic', '2\nzip\nzest\n')
        with self.assertLogs(firstrun.log, 'WARNING') as logs:
            rep = self.build('out', dictionaries=[a, os.path.join(self.tmp, 'missing.dic'), b])
        self.assertIn('missing.dic', logs.output[0])                 # a file it cannot read is left out
        self.assertEqual(rep['dictionary_words'], 4)                  # 'the' is in the lexicon already, 'zip' twice
        self.assertEqual(rep['dictionaries'], [{'file': os.path.abspath(a), 'words': 4},
                                               {'file': os.path.abspath(b), 'words': 2}])
        self.assertEqual(rep['lexicon_words'], 200)
        self.assertEqual(rep['lts_words'], 254)                       # they train the letter-to-sound rules too
        path = os.path.join(self.tmp, 'out', 'lexicon.tsv.gz')
        lx = frontend.Lexicon.load(path)
        self.assertEqual(len(lx), 204)
        self.assertEqual(lx.get('zest'), fake_phones('zest').split())
        self.assertEqual(len(lx.rank), 200)                           # the dictionary words have no rank
        self.assertNotIn('zap', lx.rank)
        self.assertEqual(lx.rank['the'], 0)
        with gzip.open(path, 'rt', encoding='utf-8') as f:
            lines = f.read().splitlines()
        mark = [i for i, line in enumerate(lines) if line.startswith(frontend.UNRANKED_MARK)]
        self.assertEqual(len(mark), 1)
        self.assertEqual([line.split('\t')[0] for line in lines[mark[0] + 1:]], ['zap', 'zip', 'zoom', 'zest'])
        # at most dictionary_words of them, in the order of the dictionaries
        rep = self.build('cap', dictionaries=[a, b], dictionary_words=2)
        self.assertEqual(rep['dictionary_words'], 2)
        lx = frontend.Lexicon.load(os.path.join(self.tmp, 'cap', 'lexicon.tsv.gz'))
        self.assertIn('zip', lx)
        self.assertNotIn('zest', lx)
        # none: no mark, the same lexicon as before there were dictionaries
        rep = self.build('none', dictionaries=[])
        self.assertEqual((rep['dictionary_words'], rep['dictionaries']), (0, []))
        with gzip.open(os.path.join(self.tmp, 'none', 'lexicon.tsv.gz'), 'rt', encoding='utf-8') as f:
            self.assertNotIn(frontend.UNRANKED_MARK, f.read())

    def test_dictionary_words_leave_the_extra_words(self):
        # a dictionary word that would have been one of the extra words is read once, for the lexicon
        extra = TestBuild.VOCAB[200][0]
        d = self.write('en_US.dic', '1\n%s\n' % extra)
        rep = self.build('out', dictionaries=[d], extra_words=500)
        plain = self.build('plain', dictionaries=[], extra_words=500)
        self.assertEqual(rep['dictionary_words'], 1)
        self.assertEqual(rep['extra_words'], plain['extra_words'] - 1)
        self.assertEqual(rep['lts_words'], plain['lts_words'])
        self.assertIn(extra, frontend.Lexicon.load(os.path.join(self.tmp, 'out', 'lexicon.tsv.gz')))

    def test_which_dictionaries_a_build_reads(self):
        d = self.write('en_US.dic', '1\nzap\n')
        # a given vocabulary (tests): none of this computer's
        with mock.patch.object(firstrun, 'find_dictionaries', side_effect=AssertionError('searched')):
            rep = self.build('given')
        self.assertEqual(rep['dictionary_words'], 0)
        # the vocabulary of this computer: the dictionaries found on it
        with mock.patch.object(firstrun, 'harvest_vocabulary', return_value=TestBuild.VOCAB), \
                mock.patch.object(firstrun, 'windows_words', return_value=[]), \
                mock.patch.object(firstrun, 'find_dictionaries', return_value=[d]) as found:
            rep = self.build('found', vocabulary=None)
        self.assertTrue(found.called)
        self.assertEqual(rep['dictionary_words'], 1)
        self.assertEqual(rep['dictionaries'], [{'file': os.path.abspath(d), 'words': 1}])


class TestCapture(unittest.TestCase):
    def test_capture_tokens(self):
        eng = FakeEngine()
        got = firstrun.capture_tokens(['1', '22', 'cab', '1'], batch=2, threads=2, engine=eng)
        self.assertEqual(got, {'1': 'W AH1 N', '22': 'T UW1 # T UW1', 'cab': 'K AE1 B'})

    def test_check_pass_repairs_batch_misreads(self):
        toks = [str(n) for n in range(40)]
        eng = FakeEngine(misread_index=3)
        plain = firstrun.capture_tokens(toks, batch=8, threads=3, engine=eng)
        self.assertTrue(any(v == 'ZH ZH' for v in plain.values()))
        got = firstrun.capture_tokens(toks, batch=8, threads=3, engine=FakeEngine(misread_index=3), verify=True)
        self.assertEqual(got, {t: fake_phones(t) for t in toks})

    def test_titles_are_read_before_a_name(self):
        # regression: 'ms.' alone is 'milliseconds'; before a name the engine says 'Miz'
        eng = MsEngine()
        self.assertEqual(firstrun.capture_tokens(['ms.', 'mr.'], engine=eng)['ms.'], MsEngine.LIST)
        self.assertEqual(firstrun.capture_titles(['ms.', 'mr.'], engine=eng), {'ms.': MsEngine.TITLE,
                                                                               'mr.': fake_phones('mr')})

    def test_progress_is_monotonic(self):
        seen = []
        firstrun.capture_tokens([str(n) for n in range(30)], batch=4, threads=2, engine=FakeEngine(),
                                progress=lambda f, m=None: seen.append(f), verify=True)
        self.assertTrue(seen)
        self.assertEqual(seen, sorted(seen))
        self.assertAlmostEqual(seen[-1], 1.0)


class TestWords(unittest.TestCase):
    """Reading words in batches: what the real engine does at a batch's end and between neighbours."""

    def test_no_word_stands_before_the_period(self):
        # regression: the last word of a batch stood before the period, and the engine read 'ore.' as
        # 'Oregon' and the period after other words as 'point'
        words = ['cat', 'dog', 'ore']
        self.assertEqual(firstrun.capture_words(words, threads=1, engine=EndEngine()),
                         {w: fake_phones(w) for w in words})
        self.assertEqual(firstrun.capture_words(['cat', 'dog'], threads=1, engine=EndEngine()),
                         {'cat': fake_phones('cat'), 'dog': fake_phones('dog')})

    def test_words_read_together_are_read_again_alone(self):
        # regression: the engine reads 'no one' as one word; 'no' got 'N OW1 W AH0 N' and 'one' was lost
        words = ['cat', 'no', 'one', 'dog']
        eng = TogetherEngine()
        self.assertEqual(firstrun.read_words(eng, words), {'cat': fake_phones('cat'), 'dog': fake_phones('dog')})
        calls = eng.calls
        self.assertEqual(firstrun.capture_words(words, threads=2, engine=eng), {w: fake_phones(w) for w in words})
        self.assertEqual(eng.calls - calls, 3)                     # one batch, then 'no' and 'one' on their own

    def test_last_word_read_together_with_the_end_word(self):
        words = ['cat', 'dog']
        eng = TogetherEngine(pairs=[('dog', firstrun.BATCH_END)])
        self.assertEqual(firstrun.read_words(eng, words), {'cat': fake_phones('cat')})
        self.assertEqual(firstrun.capture_words(words, threads=1, engine=eng), {w: fake_phones(w) for w in words})

    def test_end_word_may_be_one_of_the_words(self):
        words = ['cat', firstrun.BATCH_END, 'dog']
        self.assertEqual(firstrun.read_words(FakeEngine(), words), {w: fake_phones(w) for w in words})

    def test_word_read_as_several_words_is_read_again_alone(self):
        words = ['cat', 'dog', 'emu']
        self.assertEqual(firstrun.capture_words(words, threads=2, engine=SeveralEngine('dog')),
                         {w: fake_phones(w) for w in words})

    def test_the_order_of_the_words_whatever_order_the_renders_finish_in(self):
        words = ['w' + ''.join(random.Random(i).choice('aeioukmst') for _ in range(5)) + str(i) for i in range(90)]
        words = [w.rstrip('0123456789') + 'x' * (i % 7) for i, w in enumerate(words)]
        words = list(dict.fromkeys(words))
        pairs = [(words[10], words[11]), (words[40], words[41])]
        got = firstrun.capture_words(words, batch=6, threads=6, engine=TogetherEngine(pairs=pairs, delay=0.01))
        self.assertEqual(list(got), words)
        self.assertEqual(got, {w: fake_phones(w) for w in words})

    def test_words_of_a_failed_render_are_read_alone(self):
        # 'cat' fails in every text it is in, alone too; the other words of its batch are read on their own
        words = ['dog', 'cat', 'emu', 'gnu', 'yak']
        eng = FakeEngine(fail_text='cat')
        self.assertEqual(firstrun.capture_words(words, batch=3, threads=2, engine=eng),
                         {w: fake_phones(w) for w in words if w != 'cat'})

    def test_progress_and_cancel(self):
        seen = []
        firstrun.capture_words(['cat', 'no', 'one', 'dog'] * 3, batch=2, threads=2, engine=TogetherEngine(),
                               progress=lambda f, m=None: seen.append(f))
        self.assertEqual(seen, sorted(seen))
        self.assertAlmostEqual(seen[-1], 1.0)
        with self.assertRaises(firstrun.SetupCancelled):
            firstrun.capture_words(['cat', 'dog'], engine=FakeEngine(), cancel=lambda: True)


class TestBuild(unittest.TestCase):
    # a made-up vocabulary: 'the', 'cat', 'may', then consonant-vowel-consonant(-vowel) words
    VOCAB = [(w, 1000 - i) for i, w in enumerate(
        ['the', 'cat', 'may'] + sorted({c1 + v + c2 + e for c1 in 'bdfgklmnprst' for v in 'aeiou' for c2 in 'dgkmnt'
                                        for e in ('', 'o')})[:257])]

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='vf_firstrun_')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_build_with_fake_engine(self):
        seen = []
        rep = firstrun.build(out_dir=self.tmp, vocabulary=self.VOCAB, engine=FakeEngine(), threads=3,
                             lexicon_words=200, extra_words=50, progress=lambda f, m=None: seen.append((f, m)))
        for n in firstrun.BUILT_FILES:
            self.assertTrue(os.path.isfile(os.path.join(self.tmp, n)), n)
        self.assertEqual(rep['lexicon_words'], 200)
        self.assertEqual(rep['lts_words'], 250)                     # 200 lexicon + 50 extra words
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, firstrun.MARKER)))
        self.assertEqual([f for f, _ in seen], sorted(f for f, _ in seen))
        self.assertAlmostEqual(seen[-1][0], 1.0)
        # the front end can read what was written
        lx = frontend.Lexicon.load(os.path.join(self.tmp, 'lexicon.tsv.gz'))
        self.assertEqual(lx.entries['cat'], fake_phones('cat').split())
        self.assertEqual(len(lx.entries), 200)
        self.assertEqual(lx.rank['the'], 0)
        lts = frontend.LTSModel.load(os.path.join(self.tmp, 'lts.json.gz'))
        self.assertGreater(lts.n_nodes(), 1)
        with gzip.open(os.path.join(self.tmp, 'frontend_tables.json.gz'), 'rt', encoding='utf-8') as f:
            t = json.load(f)
        self.assertEqual(t['format'], 'voiceforge.frontend_tables/1')
        self.assertEqual(len(t['cardinal']), 1000)
        self.assertEqual(len(t['ordinal']), 1000)
        self.assertEqual(len(t['year']), 1100)
        self.assertEqual(t['cardinal'][7], 'S EH1 V AH0 N')
        self.assertEqual(t['ordinal'][1], 'W AH1 N TH')
        self.assertEqual(t['scale']['million'], 'M IH1 L Y AH0 N')
        self.assertEqual(sorted(t['letters']), [chr(c) for c in range(65, 91)])
        self.assertEqual(sorted(t['abbrev']), sorted(firstrun.ABBREVIATIONS))
        self.assertEqual(sorted(t['words']), sorted(firstrun.SPECIAL_WORDS))
        self.assertEqual(len(t['month']), 12)
        self.assertEqual(t['month']['may'], fake_phones('may'))

    def test_extra_words_use_inflections(self):
        # regression: the vocabulary alone did not reach lexicon_words + extra_words, so the tree got
        # fewer words than asked for; now inflections fill the gap
        rep = firstrun.build(out_dir=self.tmp, vocabulary=self.VOCAB, engine=FakeEngine(), threads=3,
                             lexicon_words=200, extra_words=300)
        self.assertEqual(rep['lexicon_words'], 200)
        self.assertEqual(rep['extra_words'], 300)
        self.assertEqual(rep['lts_words'], 500)
        lx = frontend.Lexicon.load(os.path.join(self.tmp, 'lexicon.tsv.gz'))
        self.assertEqual(len(lx.entries), 200)                   # inflections never go into the lexicon

    def test_ms_title_in_tables_and_front_end(self):
        firstrun.build(out_dir=self.tmp, vocabulary=self.VOCAB + [('smith', 1), ('here', 1), ('is', 1)],
                       engine=MsEngine(), threads=2, lexicon_words=263, extra_words=0)
        with gzip.open(os.path.join(self.tmp, 'frontend_tables.json.gz'), 'rt', encoding='utf-8') as f:
            t = json.load(f)
        self.assertEqual(t['abbrev']['ms.'], MsEngine.TITLE)
        self.assertEqual(t['abbrev']['mr.'], fake_phones('mr'))
        try:
            with mock.patch.object(frontend, 'DATA_DIR', self.tmp):
                firstrun.clear_caches()
                words = frontend.text_to_phones('Ms. Smith is here.')
            self.assertEqual(words[0].phones, MsEngine.TITLE.split())
            self.assertEqual(words[1].phones, fake_phones('smith').split())
        finally:
            firstrun.clear_caches()

    def test_build_is_repeatable(self):
        # regression: the words were kept in the order their renders finished, and the letter-to-sound
        # tree came out a little different every time
        def run(sub):
            out = os.path.join(self.tmp, sub)
            firstrun.build(out_dir=out, vocabulary=self.VOCAB, threads=4, lexicon_words=200, extra_words=50,
                           engine=TogetherEngine(pairs=[('cat', 'may')], delay=0.005))
            data = {}
            for n in ('lexicon.tsv.gz', 'lts.json.gz'):
                with gzip.open(os.path.join(out, n), 'rb') as f:
                    data[n] = f.read()
            return data
        a, b = run('a'), run('b')
        self.assertEqual(a, b)
        lx = frontend.Lexicon.load(os.path.join(self.tmp, 'a', 'lexicon.tsv.gz'))
        self.assertEqual(lx.entries['cat'], fake_phones('cat').split())     # read again on its own
        self.assertEqual(lx.entries['may'], fake_phones('may').split())

    def test_skips_when_present_unless_forced(self):
        for n in firstrun.BUILT_FILES:
            open(os.path.join(self.tmp, n), 'wb').close()
        eng = FakeEngine()
        rep = firstrun.build(out_dir=self.tmp, vocabulary=self.VOCAB, engine=eng)
        self.assertTrue(rep.get('skipped'))
        self.assertEqual(eng.calls, 0)

    def test_cancel_writes_nothing(self):
        ev = threading.Event()

        def prog(f, m=None):
            if f > 0.2:
                ev.set()
        with self.assertRaises(firstrun.SetupCancelled):
            firstrun.build(out_dir=self.tmp, vocabulary=self.VOCAB, engine=FakeEngine(), threads=2,
                           lexicon_words=200, progress=prog, cancel=ev)
        self.assertEqual([n for n in os.listdir(self.tmp) if not n.startswith('.')], [])

    def test_engine_failures_raise(self):
        with self.assertRaises(EngineError):
            firstrun.build(out_dir=self.tmp, vocabulary=self.VOCAB, engine=FakeEngine(fail_text=' '),
                           lexicon_words=200, threads=2)
        self.assertFalse(any(os.path.isfile(os.path.join(self.tmp, n)) for n in firstrun.BUILT_FILES))


class TestStatus(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='vf_firstrun_')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_status_missing_and_ready(self):
        with mock.patch.object(frontend, 'DATA_DIR', self.tmp):
            st = firstrun.status(check_engine=False)
            self.assertFalse(st.ready)
            self.assertEqual(st.missing, list(firstrun.BUILT_FILES))
            self.assertTrue(firstrun.needed())
            self.assertIn('missing', st.summary)
            self.assertIn('summary', st.to_dict())
            for n in firstrun.BUILT_FILES + firstrun.SHIPPED_FILES:
                open(os.path.join(self.tmp, n), 'wb').close()
            st = firstrun.status(check_engine=False)
            self.assertTrue(st.ready)
            self.assertFalse(firstrun.needed())
            self.assertEqual(st.shipped_missing, [])
            self.assertIn('ready', st.summary)

    def test_can_build_returns_reason(self):
        ok, why = firstrun.can_build()
        self.assertIsInstance(ok, bool)
        if not ok:
            self.assertTrue(why)

    def test_unwritable_target(self):
        target = os.path.join(self.tmp, 'file_not_dir')
        open(target, 'w').close()
        with self.assertRaises(Exception):
            firstrun.build(out_dir=target, vocabulary=TestBuild.VOCAB, engine=FakeEngine(), force=True)


class TestCli(unittest.TestCase):
    def test_register(self):
        ap = argparse.ArgumentParser()
        sub = ap.add_subparsers(dest='command')
        cli_setup.register(sub)
        a = ap.parse_args(['setup', '--status', '--json', '--threads', '2'])
        self.assertIs(a.func, cli_setup.cmd_setup)
        self.assertTrue(a.status and a.json)
        self.assertEqual(a.threads, 2)

    def test_status_command(self):
        tmp = tempfile.mkdtemp(prefix='vf_firstrun_')
        try:
            with mock.patch.object(frontend, 'DATA_DIR', tmp), \
                    mock.patch.object(firstrun, 'can_build', return_value=(False, 'no engine (test)')):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    rc = cli_setup.main(['--status', '--json'])
                self.assertEqual(rc, cli_setup.EXIT_MISSING)
                d = json.loads(out.getvalue())
                self.assertFalse(d['ready'])
                self.assertEqual(d['reason'], 'no engine (test)')
                err = io.StringIO()
                with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                    rc = cli_setup.main([])
                self.assertEqual(rc, 1)
                self.assertIn('no engine (test)', err.getvalue())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_dictionary_options(self):
        rep = {'seconds': 1.0, 'lexicon_words': 10, 'dictionary_words': 5, 'lts_words': 15, 'lts_nodes': 3,
               'out_dir': 'x'}
        with mock.patch.object(firstrun, 'build', return_value=rep) as b, \
                contextlib.redirect_stderr(io.StringIO()):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli_setup.main(['--force', '--dictionary', 'a.dic', '--dictionary', 'b.dic']), 0)
            self.assertEqual(b.call_args.kwargs['dictionaries'], ['a.dic', 'b.dic'])
            self.assertIn('15 words in the lexicon (5 of them from the spelling dictionary)', out.getvalue())
            with contextlib.redirect_stdout(io.StringIO()):
                cli_setup.main(['--force', '--no-dictionary'])
            self.assertEqual(b.call_args.kwargs['dictionaries'], [])
            with contextlib.redirect_stdout(io.StringIO()):
                cli_setup.main(['--force'])
            self.assertNotIn('dictionaries', b.call_args.kwargs)        # the setup finds them itself

    def test_status_names_the_dictionaries(self):
        out = io.StringIO()
        with mock.patch.object(firstrun, 'find_dictionaries', return_value=['X:/en_US.dic']), \
                contextlib.redirect_stdout(out):
            cli_setup.main(['--status'])
        self.assertIn('spelling dictionaries: X:/en_US.dic', out.getvalue())
        out = io.StringIO()
        with mock.patch.object(firstrun, 'find_dictionaries', return_value=[]), contextlib.redirect_stdout(out):
            cli_setup.main(['--status'])
        self.assertIn('spelling dictionaries: none found', out.getvalue())


@unittest.skipIf(FAST, 'engine test (VOICEFORGE_FAST=1)')
class TestRealEngine(unittest.TestCase):
    """A few tokens through the original engine (needs Windows, sapi4render and the Microsoft engine)."""

    @classmethod
    def setUpClass(cls):
        ok, why = firstrun.can_build()
        if not ok:
            raise unittest.SkipTest(why)

    def test_numbers_and_letters(self):
        got = firstrun.capture_tokens(['1', '2nd', '1999', 'B'], threads=2, verify=True)
        self.assertEqual(got.get('1'), 'W AH1 N')
        self.assertEqual(got.get('B'), 'B IY1')
        self.assertTrue(got.get('2nd', '').startswith('S EH1 K'))
        self.assertIn('#', got.get('1999', '') + ' #')

    def test_ms_title(self):
        self.assertEqual(firstrun.capture_titles(['ms.']), {'ms.': 'M IH1 Z'})

    def test_words_batch(self):
        eng = firstrun._Engine()
        got = eng.batch(['hello', 'world'], ' ', '.')
        self.assertEqual(set(got), {'hello', 'world'})
        self.assertTrue(all(got.values()))

    def test_words_read_cleanly(self):
        """Regression: 'ore' before the batch's period was read 'Oregon', and 'no' before 'one' got the phones
        of 'no one' (and 'one' none)."""
        words = ['will', 'string', 'no', 'one', 'use', 'ugly', 'keepends', 'ore']
        got = firstrun.capture_words(words, threads=2)
        self.assertEqual(got.get('ore'), 'AO1 R')
        self.assertEqual(got.get('no'), 'N OW1')
        self.assertEqual(got.get('one'), 'W AH1 N')
        self.assertEqual(list(got), words)


if __name__ == '__main__':
    unittest.main()
