"""Tests for voiceforge.lexicon: file formats, notation conversion, the dictionary API and locations.

No engine needed (runs everywhere). Every test keeps its dictionaries in a temporary folder through
VOICEFORGE_LEXICON_DIR, so the real user dictionaries are never read or written. The facts these
tests pin down were verified against the original engines (tests/test_lexicon_engine.py and
docs/formats/lexicons.md).
"""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from voiceforge import lexicon as L
from voiceforge.errors import FormatError, ValidationError
from voiceforge.lexicon import common, ms, truvoice as tv, tts3000


class _TempRoot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='vf_lex_')
        self.env = mock.patch.dict(os.environ, {common.ENV_ROOT: self.tmp})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestMSFormat(unittest.TestCase):
    """Microsoft ``<user>.lex`` (msttssyn 0x636751e0 / 0x6367561a)."""

    def test_serialize_matches_engine_writer(self):
        # byte layout of a file the engine itself wrote (ILexPronounce::Add, sapi4render lex)
        data = ms.serialize([L.LexEntry('Zorbly', 'z ao1 r b l iy0'), L.LexEntry('voiceforge', 'V OY1 S F AO0 R D ZH')])
        self.assertEqual(data, b'[MSTTSUSERLEXVER100]\r\nVOICEFORGE\tV OY1 S F AO0 R D ZH \r\nZORBLY\tZ AO1 R B L IY0 \r\n')

    def test_parse_round_trip(self):
        data = ms.serialize([L.LexEntry('tomato', 'T AH0 M AA1 T OW0'), L.LexEntry("o'neil", 'OW0 N IY1 L')])
        entries, probs = ms.parse(data)
        self.assertEqual(probs, [])
        self.assertEqual([(e.word, e.pron) for e in entries], [("O'NEIL", 'OW0 N IY1 L'), ('TOMATO', 'T AH0 M AA1 T OW0')])
        self.assertEqual(entries[1].ipa, 'təmˈɑtoʊ')

    def test_problems_that_kill_the_whole_file(self):
        # each case made the real engine ignore the ENTIRE lexicon (sapi4render lex get, dwLex 2)
        bad = {
            'stress2': b'QAAA\tAO1 \r\nQBBB\tB AE2 \r\n',
            'unsorted': b'QAAZ\tB AE1 \r\nQAAA\tAO1 \r\n',
            'duplicate': b'QAAA\tAO1 \r\nqaaa\tB AE1 \r\n',
            'digit_word': b'QAAA\tAO1 \r\nQB2B\tB AE1 \r\n',
            'cons_stress': b'QAAA\tAO1 \r\nQBBB\tB1 AE1 \r\n',
            'lf_only': b'QAAA\tAO1 \r\nQBBB\tB AE1 \n',
            'unknown_phone': b'QAAA\tAO1 \r\nQBBB\tQQ AE1 \r\n',
        }
        for name, body in bad.items():
            _, probs = ms.parse(ms.HEADER + body)
            self.assertTrue(probs, name)
        # ... and these loaded fine
        good = [b'QAAA\tAO1 \r\nQBBB\tB  AE1 \r\n', b'QAAA\tAO1 \r\nQBBB\tB AE1\r\n', b'QAAA\tAO1 \r\nQBBB\tb ae1 \r\n',
                b'QAAA\tAO1 \r\nQBBB\tB AE \r\n', b'QAAA\tAO1 \r\nqbbb\tB AE1 \r\n', b'QAAA\tAO1 \r\nQBBB\tDX AE1 \r\n',
                b'QAAA\tAO1 \r\nQBBB\tAX AE1 \r\n', b'QAAA\tAO1 \r\nQBBB\t\r\n']
        for body in good:
            _, probs = ms.parse(ms.HEADER + body)
            self.assertEqual(probs, [], body)

    def test_not_a_lexicon(self):
        with self.assertRaises(FormatError):
            ms.parse(b'hello\r\n')
        self.assertEqual(ms.parse(b''), ([], []))

    def test_word_rules(self):
        self.assertEqual(ms.word_problems("O'Brien-Smith."), [])
        for w in ('R2D2', 'two words', 'naïve', ''):
            self.assertTrue(ms.word_problems(w), w)

    def test_normalize_phones(self):
        self.assertEqual(ms.normalize_phones('t ah0  m aa1 t ow2'), 'T AH0 M AA1 T OW0')   # 2 -> 0
        self.assertEqual(ms.normalize_phones('AX DX'), 'AH0 T')
        for bad in ('', 'B1 AE1', 'QQ', 'AE3'):
            with self.assertRaises(ValueError):
                ms.normalize_phones(bad)

    def test_ipa_to_phones_engine_table(self):
        # the engine's own IPA table (verified through ILexPronounce::Add): single symbols
        pairs = {'ˈɔ': 'AO1', 'ˈɑ': 'AA1', 'ˈæ': 'AE1', 'ˈɪ': 'IH1', 'ˈi': 'IY1', 'ˈʊ': 'UH1', 'ˈu': 'UW1', 'ˈɛ': 'EH1',
                 'ˈɚ': 'ER1', 'ˈʌ': 'AH1', 'ˈe': 'EY1', 'ˈo': 'OW1', 'ˈɑɪ': 'AY1', 'ˈɑʊ': 'AW1', 'ˈɔɪ': 'OY1',
                 'ˈæɾ': 'AE1 T', 'ˈæʤ': 'AE1 JH', 'ˈæʧ': 'AE1 CH', 'ˈæŋ': 'AE1 NG', 'ˈæɫ': 'AE1 L', 'ˈæh': 'AE1 HH'}
        for ipa, ph in pairs.items():
            self.assertEqual(ms.ipa_to_phones(ipa), ph, ipa)

    def test_ipa_to_phones_words(self):
        self.assertEqual(ms.ipa_to_phones('təˈmɑːtoʊ'), 'T AH0 M AA1 T OW0')
        self.assertEqual(ms.ipa_to_phones('/həˈloʊ/'), 'HH AH0 L OW1')
        self.assertEqual(ms.ipa_to_phones("vˌɔɪsfˈɔɹdʒ"), 'V OY0 S F AO1 R JH')      # secondary -> 0
        self.assertEqual(ms.ipa_to_phones('ˈaɪ'), 'AY1')
        with self.assertRaises(ValueError):
            ms.ipa_to_phones('ʔæ')

    def test_phones_to_ipa(self):
        self.assertEqual(ms.phones_to_ipa('HH EH0 L OW1'), 'hɛlˈoʊ')
        self.assertEqual(ms.phones_to_ipa('B ER0 D'), 'bɚd')


class TestTruVoiceFormat(unittest.TestCase):
    """TruVoice english.dic (tv_enua 0x1007f6a0 reader, 0x1000eb90 writer)."""

    def test_serialize_matches_engine_writer(self):
        data = tv.serialize([L.LexEntry('zorbly', 'ZOrbLi'), L.LexEntry('blorp', 'BLgP')])
        self.assertEqual(data, b'BLORP\x00BLgP\x00ZORBLY\x00ZOrbLi\x00')
        entries, probs = tv.parse(data)
        self.assertEqual(probs, [])
        self.assertEqual([(e.word, e.pron) for e in entries], [('BLORP', 'BLgP'), ('ZORBLY', 'ZOrbLi')])

    def test_limits(self):
        self.assertTrue(tv.word_problems("o'neil"))           # letters only
        self.assertTrue(tv.word_problems('a' * 40))           # < 40
        self.assertTrue(tv.pron_problems('He LO'))            # space not allowed
        self.assertTrue(tv.pron_problems('H' * 40))
        self.assertEqual(tv.pron_problems('T@MA1tO'), [])
        with self.assertRaises(ValueError):
            tv.serialize([L.LexEntry('x%d' % i, 'A') for i in range(2)])

    def test_parse_reports_bad_records(self):
        entries, probs = tv.parse(b'GOOD\x00HeLO1\x00BAD WORD\x00He\x00ODD\x00')
        self.assertEqual(len(entries), 2)
        self.assertTrue(any('record 2' in p for p in probs))
        self.assertTrue(any('middle of a record' in p for p in probs))
        with self.assertRaises(FormatError):
            tv.parse(b'no separators here')

    def test_ipa(self):
        self.assertEqual(tv.from_ipa('təˈmeɪɾoʊ'), 'T@MA1tO')
        self.assertEqual(tv.from_ipa('ˈhɛloʊ'), 'He1LO')
        self.assertEqual(tv.to_ipa('HeLO1'), 'hɛlˈoʊ')
        self.assertEqual(tv.to_ipa('Zg1BLE'), 'zˈɔɹbli')
        with self.assertRaises(ValueError):
            tv.from_ipa('ɮ')
        for code in tv.ALLOWED:
            self.assertIn(code, tv.SYMBOLS)


class TestTTS3000Store(_TempRoot):
    def test_round_trip_and_pos(self):
        data = tts3000.serialize([L.LexEntry('Zorbly', "z'O.bli", pos='noun')], 'British English')
        entries, probs = tts3000.parse(data)
        self.assertEqual(probs, [])
        self.assertEqual((entries[0].word, entries[0].pron, entries[0].pos), ('Zorbly', "z'O.bli", 'noun'))
        self.assertEqual(tts3000.pos_code('proper noun'), 5)
        with self.assertRaises(ValueError):
            tts3000.pos_code('gerund')
        with self.assertRaises(FormatError):
            tts3000.parse(b'{"format": "other"}')

    def test_strip_boundaries(self):
        self.assertEqual(tts3000.strip_boundaries("#t$.'mA.to&U#"), "t$.'mA.to&U")


class TestAPI(_TempRoot):
    def test_add_list_remove_microsoft(self):
        e = L.add_word('microsoft', 'tomato', 'təˈmɑːtoʊ', ipa=True)
        self.assertEqual((e.word, e.pron), ('TOMATO', 'T AH0 M AA1 T OW0'))
        L.add_word('microsoft', 'Zorbly', 'Z AO1 R B L IY0')
        L.add_word('microsoft', 'zorbly', 'Z AO1 R B L IY1')                 # replaces (any case)
        words = L.list_words('microsoft')
        self.assertEqual([(w.word, w.pron) for w in words], [('TOMATO', 'T AH0 M AA1 T OW0'), ('ZORBLY', 'Z AO1 R B L IY1')])
        path = L.location('microsoft').path
        self.assertTrue(path.startswith(self.tmp))
        with open(path, 'rb') as f:
            self.assertEqual(ms.parse(f.read())[1], [])
        self.assertTrue(L.remove_word('microsoft', 'TOMATO'))
        self.assertFalse(L.remove_word('microsoft', 'tomato'))
        self.assertEqual(len(L.list_words('microsoft')), 1)
        self.assertGreaterEqual(len(L.backups('microsoft')), 2)

    def test_validation_errors(self):
        with self.assertRaises(ValidationError):
            L.add_word('microsoft', 'R2D2', 'AA1 R')
        with self.assertRaises(ValidationError):
            L.add_word('microsoft', 'thing', 'XX YY')
        with self.assertRaises(ValidationError):
            L.add_word('truvoice', 'o-k', 'O1KA1')
        with self.assertRaises(ValidationError):
            L.add_word('tts3000', 'zorbly', 'zorbli', ipa=True)
        with self.assertRaises(L.LexiconError):
            L.add_word('klatt', 'x', 'y')
        self.assertEqual(L.list_words('microsoft'), [])

    def test_pos_only_kept_for_tts3000(self):
        e = L.add_word('microsoft', 'record', 'R EH1 K ER0 D', pos='noun')
        self.assertEqual(e.pos, '')
        e = L.add_word('tts3000', 'record', "'rE.kO:d", pos='noun')
        self.assertEqual(e.pos, 'noun')
        self.assertEqual(L.list_words('tts3000')[0].pos, 'noun')

    def test_csv_round_trip_and_cross_engine_import(self):
        L.add_word('microsoft', 'tomato', 'T AH0 M AA1 T OW0')
        L.add_word('microsoft', 'zorbly', 'Z AO1 R B L IY0')
        csv_path = os.path.join(self.tmp, 'words.csv')
        self.assertEqual(L.export_csv('microsoft', csv_path), 2)
        rep = L.import_csv('truvoice', csv_path)                              # via the ipa column
        self.assertEqual((rep['added'], rep['replaced'], rep['skipped']), (2, 0, []))
        self.assertEqual({w.word: w.pron for w in L.list_words('truvoice')}, {'TOMATO': 'T@Mo1TO', 'ZORBLY': 'Zg1BLE'})
        rep = L.import_csv('microsoft', csv_path, replace=True)
        # the same two words: both "replaced" (they were there), nothing removed
        self.assertEqual((rep['added'], rep['replaced'], rep['removed'], rep['total']), (0, 2, [], 2))
        self.assertTrue(rep['written'])

    def test_import_plain_two_columns_and_skips(self):
        p = os.path.join(self.tmp, 'in.csv')
        with open(p, 'w', encoding='utf-8') as f:
            f.write('# my words\nGIF,JH IH1 F\nR2D2,AA1 R\nbad,QQ\n')
        rep = L.import_csv('microsoft', p)
        self.assertEqual(rep['added'], 1)
        self.assertEqual(sorted(w for w, _ in rep['skipped']), ['R2D2', 'bad'])

    def test_repair_and_problems(self):
        loc = L.location('microsoft')
        os.makedirs(os.path.dirname(loc.path), exist_ok=True)
        with open(loc.path, 'wb') as f:          # what the engine's own Add writes for IPA "ˌ": unreadable for it
            f.write(ms.HEADER + b'ZEBRA\tZ IY1 B R AH0 \r\nABBA\tAE2 B AH0 \r\nQ2\tK Y UW1 \r\n')
        self.assertTrue(L.problems('microsoft'))
        dropped = L.repair('microsoft')
        self.assertEqual(len(dropped), 1)                                    # Q2: digit in the word
        self.assertEqual(L.problems('microsoft'), [])
        self.assertEqual([(w.word, w.pron) for w in L.list_words('microsoft')],
                         [('ABBA', 'AE2 B AH0'.replace('2', '0')), ('ZEBRA', 'Z IY1 B R AH0')])

    def test_restore_backup(self):
        L.add_word('truvoice', 'zorbly', 'HeLO1')
        L.add_word('truvoice', 'blorp', 'BLgP')
        b = L.backups('truvoice')[0]                                         # before blorp
        L.restore('truvoice', b)
        self.assertEqual([w.word for w in L.list_words('truvoice')], ['ZORBLY'])

    def test_engines_listing(self):
        es = {e['id']: e for e in L.engines()}
        self.assertEqual(set(es), {'microsoft', 'truvoice', 'tts3000'})
        self.assertFalse(es['tts3000']['persistent'])
        for e in es.values():
            self.assertTrue(e['notation_help'])
        self.assertTrue(all(k in L.PARAM_HELP for k in ('engine', 'word', 'pron', 'ipa', 'pos')))


class TestLocations(_TempRoot):
    """Location rules for protected folders (staging, scripts), with the probes mocked."""

    def _protected(self, virtualized):
        return [mock.patch.object(common, 'is_virtualized_location', return_value=True),
                mock.patch.object(common, 'virtualization_active', return_value=virtualized)]

    def test_protected_not_virtualized_is_staged(self):
        real = os.path.join(self.tmp, 'Program Files', 'TTS', 'Lex', 'user.lex')
        with self._protected(False)[0], self._protected(False)[1]:
            loc = common.resolve_location('microsoft', real, 'per-user', True)
        self.assertFalse(loc.writable)
        self.assertEqual(loc.path, real)
        self.assertTrue(loc.staged_path.startswith(os.path.join(self.tmp, 'staged')))
        self.assertEqual(loc.edit_path, loc.staged_path)
        self.assertFalse(loc.virtualized)

    def test_virtualized_reads_virtualstore_copy(self):
        real = os.path.join(self.tmp, 'Windows', 'tv', 'english.dic')
        fake_local = os.path.join(self.tmp, 'local')
        with mock.patch.dict(os.environ, {'LOCALAPPDATA': fake_local}), self._protected(True)[0], self._protected(True)[1]:
            virt = common.virtual_store_path(real)
            os.makedirs(os.path.dirname(virt))
            with open(virt, 'wb') as f:
                f.write(b'A\x00B\x00')
            loc = common.resolve_location('truvoice', real, 'per-machine', False)
        self.assertEqual(loc.path, virt)
        self.assertTrue(loc.virtualized)
        self.assertFalse(loc.writable)                     # VoiceForge never writes VirtualStore itself
        self.assertEqual(loc.read_path, virt)

    def test_staged_edit_and_install_script(self):
        real = os.path.join(self.tmp, 'Program Files', 'TTS', 'Lex', 'user.lex')
        p1, p2 = self._protected(False)
        with p1, p2:
            loc = common.resolve_location('microsoft', real, 'per-user', True)
            with mock.patch.object(ms, 'location', return_value=loc), \
                    mock.patch('voiceforge.paths.work_dir', return_value=self.tmp):
                L.add_word('microsoft', 'tomato', 'T AH0 M AA1 T OW0')
                self.assertFalse(os.path.exists(real))                       # the real file is untouched
                self.assertTrue(os.path.isfile(loc.staged_path))
                self.assertTrue(L.pending('microsoft'))
                self.assertEqual(L.list_words('microsoft')[0].word, 'TOMATO')  # staged edits are listed
                script = L.install_script('microsoft')
                with open(script, encoding='utf-8') as f:
                    text = f.read()
                self.assertIn('net session', text)
                self.assertIn('set "STAGED=%s"' % loc.staged_path, text)
                self.assertIn('set "REAL=%s"' % real, text)
                self.assertIn('copy /y "%STAGED%" "%REAL%"', text)
                undo = L.install_script('microsoft', undo=True)
                with open(undo, encoding='utf-8') as f:
                    self.assertIn('set /p LAST=<"%RECORD%"', f.read())
        # running both scripts against a temporary target: tests/test_lexicon_safety.py

    def test_truvoice_setup_script(self):
        L.add_word('truvoice', 'zorbly', 'HeLO1')
        with mock.patch('voiceforge.paths.work_dir', return_value=self.tmp):
            p = L.install_script('truvoice')
            with open(p, encoding='utf-8') as f:
                text = f.read()
        self.assertIn(r'set "KEY=HKCU\Software\L&H\TruVoice\TextToSpeech\Dictionary"', text)
        self.assertIn('reg add "%KEY%" /v ENGLISH /t REG_SZ /d "%DIC%" /f', text)
        self.assertIn(tv.own_file().split(os.sep)[-1], text)
        self.assertNotIn('net session', text)                               # per-user: no admin rights

    def test_virtual_store_path(self):
        with mock.patch.dict(os.environ, {'LOCALAPPDATA': r'C:\Users\u\AppData\Local'}):
            self.assertEqual(common.virtual_store_path(r'C:\Windows\lhsp\tv\english.dic'),
                             r'C:\Users\u\AppData\Local\VirtualStore\Windows\lhsp\tv\english.dic')

    @unittest.skipUnless(os.name == 'nt', 'Windows paths')
    def test_protected_roots(self):
        win = os.environ.get('WINDIR', r'C:\Windows')
        self.assertTrue(common.is_virtualized_location(os.path.join(win, 'lhsp', 'tv', 'english.dic')))
        self.assertFalse(common.is_virtualized_location(os.path.join(self.tmp, 'x.lex')))


class TestCLI(_TempRoot):
    def test_add_list_check(self):
        from voiceforge.lexicon.__main__ import main
        import io
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(main(['add', 'microsoft', 'tomato', 'T AH0 M AA1 T OW0']), 0)
            self.assertEqual(main(['list', 'microsoft']), 0)
            self.assertEqual(main(['check', 'microsoft']), 0)
            self.assertEqual(main(['notation', 'truvoice']), 0)
        self.assertIn('TOMATO', buf.getvalue())
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(['add', 'microsoft', 'R2D2', 'AA1']), 2)


if __name__ == '__main__':
    unittest.main()
