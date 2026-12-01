"""Regression tests for the safety findings on voiceforge.lexicon (round-3 check of L2):

* the install / undo .cmd scripts work with paths such as ``C:\\Program Files (x86)``: they are RUN by
  cmd.exe here, against temporary targets whose paths contain ( ) & % ! ^ ' é and spaces. The copy
  that runs has the administrator check removed, and every script is checked not to name the real
  engine folder before it runs. The TruVoice script runs with ``reg`` replaced by a Python stand-in,
  so the registry is never touched;
* a replacing CSV import never leaves an empty dictionary and needs ``confirm`` when rows were skipped;
* ``restore()`` checks the whole backup before writing;
* the dictionary from before VoiceForge's first change is kept beyond the rolling 30 backups;
* ``test()`` warns about a silent render (TTS3000 codes it cannot use) and, for Microsoft, about
  saved words the engine did not use.

No engine needed (the engine-side checks are in tests/test_lexicon_engine.py). Dictionaries live in a
temporary folder through VOICEFORGE_LEXICON_DIR.
"""
import contextlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

from voiceforge import lexicon as L
from voiceforge import paths
from voiceforge.errors import FormatError, ValidationError
from voiceforge.lexicon import bridge, common, ms, truvoice as tv, tts3000

#: Characters that broke or could break a .cmd script, in one folder name.
SPECIAL = "pf (x86) & 50%! ^x 'é' ;,="
_NO_WINDOW = 0x08000000


class _TempRoot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='vf_lexs_')
        self.env = mock.patch.dict(os.environ, {common.ENV_ROOT: os.path.join(self.tmp, 'lex')})
        self.env.start()
        self.log = logging.getLogger('voiceforge.lexicon')
        self.level = self.log.level
        self.log.setLevel(logging.ERROR)                  # "wrote ... to VoiceForge's copy" etc. are expected here

    def tearDown(self):
        self.log.setLevel(self.level)
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _words(self, engine):
        return [(w.word, w.pron) for w in L.list_words(engine)]

    def _csv(self, text, name='in.csv'):
        p = os.path.join(self.tmp, name)
        with open(p, 'w', encoding='utf-8') as f:
            f.write(text)
        return p


def _read(path):
    with open(path, 'rb') as f:
        return f.read()


# =============================================================================================
# .cmd scripts
# =============================================================================================
class TestScriptText(_TempRoot):
    """Every path is set once in a ``set "NAME=..."`` line, with % doubled, and used only quoted."""

    def _ms_scripts(self, real):
        with mock.patch.object(common, 'is_virtualized_location', return_value=True), \
                mock.patch.object(common, 'virtualization_active', return_value=False):
            loc = common.resolve_location('microsoft', real, 'per-user', True)
        with mock.patch.object(ms, 'location', return_value=loc), \
                mock.patch('voiceforge.paths.work_dir', return_value=self.tmp):
            L.add_word('microsoft', 'tomato', 'T AH0 M AA1 T OW0')
            out = []
            for undo in (False, True):
                with open(L.install_script('microsoft', undo=undo), encoding='utf-8') as f:
                    out.append(f.read())
        return loc, out

    def test_paths_only_in_set_lines(self):
        os.environ[common.ENV_ROOT] = os.path.join(self.tmp, SPECIAL, 'lex')
        real = os.path.join(self.tmp, SPECIAL, 'Program Files (x86)', 'TTS', 'Lex', 'us&er (1).lex')
        loc, scripts = self._ms_scripts(real)
        for text in scripts:
            lines = text.splitlines()
            self.assertIn('setlocal EnableExtensions DisableDelayedExpansion', lines)
            self.assertIn('set "REAL=%s"' % real.replace('%', '%%'), lines)
            self.assertIn('set "STAGED=%s"' % loc.staged_path.replace('%', '%%'), lines)
            for ln in lines:
                if ln.startswith('set "BNAME='):                        # %RANDOM%%RANDOM%-%NAME%: no path
                    continue
                if ln.startswith(('set "', 'rem ')):
                    self.assertNotRegex(ln.replace('%%', ''), r'%(?!RANDOM%|NAME%)', ln)  # every literal % doubled
                    continue
                self.assertNotIn(SPECIAL, ln)                           # paths only through variables
                if '(' in ln and not ln.startswith('echo '):
                    self.assertTrue(ln.startswith('net session'), ln)  # the only ( ... ) block: no paths in it

    def test_quote_in_path_is_refused(self):
        with self.assertRaises(L.LexiconError):
            L._cmd_text('C:\\a"b')


@unittest.skipUnless(os.name == 'nt', 'runs cmd.exe')
class TestScriptsRun(_TempRoot):
    """The Microsoft install and undo scripts, run by cmd.exe against a temporary target."""

    def setUp(self):
        super().setUp()
        self.base = os.path.join(self.tmp, SPECIAL)
        os.environ[common.ENV_ROOT] = os.path.join(self.base, 'lex root')
        self.real = os.path.join(self.base, 'Program Files (x86)', 'TTS', 'Lex', 'us&er (1).lex')
        with mock.patch.object(common, 'is_virtualized_location', return_value=True), \
                mock.patch.object(common, 'virtualization_active', return_value=False):
            self.loc = common.resolve_location('microsoft', self.real, 'per-user', True)
        self.bdir = os.path.join(os.path.dirname(self.loc.staged_path), 'admin-backups')
        self.patches = [mock.patch.object(ms, 'location', return_value=self.loc),
                        mock.patch('voiceforge.paths.work_dir', return_value=self.tmp)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        super().tearDown()

    def _run(self, script):
        with open(script, encoding='utf-8') as f:
            text = f.read()
        for var in ('ProgramFiles', 'ProgramFiles(x86)', 'ProgramW6432', 'SystemRoot'):
            v = os.environ.get(var)
            if v:                                                       # never the real engine folders
                self.assertNotIn(v.lower() + '\\', text.lower())
        self.assertIn('net session', text)
        runnable = os.path.join(self.tmp, 'run.cmd')                   # plain path; admin check removed
        with open(runnable, 'w', encoding='utf-8', newline='\r\n') as f:
            f.write('\n'.join(ln for ln in text.splitlines() if not ln.startswith('net session')) + '\n')
        p = subprocess.run(['cmd', '/d', '/c', runnable], capture_output=True, stdin=subprocess.DEVNULL,
                           timeout=60, creationflags=_NO_WINDOW, cwd=self.tmp)
        out = (p.stdout + p.stderr).decode('utf-8', 'replace')
        self.assertNotIn('was unexpected at this time', out)
        self.assertNotIn('is not recognized', out)
        return p.returncode, out

    def _install(self):
        return self._run(L.install_script('microsoft', os.path.join(self.tmp, 'install.cmd')))

    def _undo(self):
        return self._run(L.install_script('microsoft', os.path.join(self.tmp, 'undo.cmd'), undo=True))

    def _record(self):
        return _read(os.path.join(self.bdir, L.LAST_INSTALL_RECORD)).decode('utf-8')

    def test_install_and_undo_round_trip(self):
        L.add_word('microsoft', 'tomato', 'T AH0 M AA1 T OW0')
        one = _read(self.loc.staged_path)
        rc, out = self._install()
        self.assertEqual(rc, 0, out)
        self.assertEqual(_read(self.real), one)
        self.assertEqual(self._record(), 'none')                       # there was no dictionary before
        L.add_word('microsoft', 'zorbly', 'Z AO1 R B L IY0')
        two = _read(self.loc.staged_path)
        rc, out = self._install()
        self.assertEqual(rc, 0, out)
        self.assertEqual(_read(self.real), two)
        rec = self._record()
        self.assertTrue(rec.endswith('-us&er (1).lex'), rec)
        self.assertEqual(_read(os.path.join(self.bdir, rec)), one)    # the replaced file, backed up
        for _ in range(2):                                              # undo restores exactly that copy
            rc, out = self._undo()
            self.assertEqual(rc, 0, out)
            self.assertEqual(_read(self.real), one)
            self.assertIn('Restored', out)

    def test_undo_removes_a_file_installed_onto_nothing(self):
        L.add_word('microsoft', 'tomato', 'T AH0 M AA1 T OW0')
        self.assertEqual(self._install()[0], 0)
        rc, out = self._undo()
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(self.real))
        self.assertEqual(self._undo()[0], 0)                            # nothing left to remove: still fine

    def test_install_keeps_a_previous_file(self):
        os.makedirs(os.path.dirname(self.real))
        theirs = ms.serialize([L.LexEntry('ABBA', 'AE1 B AH0')])
        with open(self.real, 'wb') as f:
            f.write(theirs)
        L.add_word('microsoft', 'tomato', 'T AH0 M AA1 T OW0')
        self.assertEqual(self._install()[0], 0)
        self.assertEqual(_read(os.path.join(self.bdir, self._record())), theirs)
        self.assertEqual(self._undo()[0], 0)
        self.assertEqual(_read(self.real), theirs)

    def test_undo_never_removes_a_file_it_did_not_install(self):
        os.makedirs(os.path.dirname(self.real))
        theirs = ms.serialize([L.LexEntry('ABBA', 'AE1 B AH0')])
        with open(self.real, 'wb') as f:
            f.write(theirs)
        L.add_word('microsoft', 'tomato', 'T AH0 M AA1 T OW0')       # staged copy differs from theirs
        rc, out = self._undo()
        self.assertEqual(rc, 1, out)
        self.assertEqual(_read(self.real), theirs)

    def test_undo_without_record_removes_only_voiceforge_copy(self):
        L.add_word('microsoft', 'tomato', 'T AH0 M AA1 T OW0')
        os.makedirs(os.path.dirname(self.real))
        shutil.copy(self.loc.staged_path, self.real)                    # as an older install script left it
        rc, out = self._undo()
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(self.real))

    def test_missing_staged_file(self):
        L.add_word('microsoft', 'tomato', 'T AH0 M AA1 T OW0')
        script = L.install_script('microsoft', os.path.join(self.tmp, 'install.cmd'))
        os.remove(self.loc.staged_path)
        rc, out = self._run(script)
        self.assertEqual(rc, 1, out)
        self.assertFalse(os.path.exists(self.real))


@unittest.skipUnless(os.name == 'nt', 'runs cmd.exe')
class TestTruVoiceScriptRuns(_TempRoot):
    """The TruVoice scripts with ``reg`` replaced by a Python stand-in that records its arguments."""

    FAKE = 'import json, os, sys\nwith open(os.environ["VF_FAKE_REG_LOG"], "a", encoding="utf-8") as f:\n' \
           '    f.write(json.dumps(sys.argv[1:]) + "\\n")\n'

    def _run(self, script):
        with open(script, encoding='utf-8') as f:
            text = f.read()
        fake = os.path.join(self.tmp, 'fake_reg.py')
        with open(fake, 'w', encoding='utf-8') as f:
            f.write(self.FAKE)
        stand_in = '"%s" -I "%s" ' % (sys.executable, fake)
        text = re.sub(r'(?m)^reg (add|delete) ', lambda m: stand_in + m.group(1) + ' ', text)
        self.assertIsNone(re.search(r'(?im)(^|[&|(]\s*)reg(\.exe)?\s', text))   # the real reg.exe is never run
        runnable = os.path.join(self.tmp, 'run.cmd')
        with open(runnable, 'w', encoding='utf-8', newline='\r\n') as f:
            f.write(text)
        log = os.path.join(self.tmp, 'reg.log')
        p = subprocess.run(['cmd', '/d', '/c', runnable], capture_output=True, stdin=subprocess.DEVNULL, timeout=60,
                           creationflags=_NO_WINDOW, cwd=self.tmp, env=dict(os.environ, VF_FAKE_REG_LOG=log))
        out = (p.stdout + p.stderr).decode('utf-8', 'replace')
        with open(log, encoding='utf-8') as f:
            calls = [json.loads(ln) for ln in f]
        return p.returncode, out, calls

    def test_setup_and_undo(self):
        os.environ[common.ENV_ROOT] = os.path.join(self.tmp, SPECIAL)
        L.add_word('truvoice', 'zorbly', 'HeLO1')
        target = tv.own_file()
        expect = os.path.join(paths.ansi_form(os.path.dirname(target)), os.path.basename(target))
        with mock.patch('voiceforge.paths.work_dir', return_value=self.tmp):
            rc, out, calls = self._run(L.install_script('truvoice'))
            self.assertEqual(rc, 0, out)
            self.assertEqual(calls, [['add', tv.REG_KEY, '/v', 'ENGLISH', '/t', 'REG_SZ', '/d', expect, '/f']])
            rc, out, calls = self._run(L.install_script('truvoice', undo=True))
            self.assertEqual(rc, 0, out)
            self.assertEqual(calls[-1], ['delete', tv.REG_KEY, '/v', 'ENGLISH', '/f'])


# =============================================================================================
# import
# =============================================================================================
class TestImportSafety(_TempRoot):
    def setUp(self):
        super().setUp()
        for w, p in [('tomato', 'T AH0 M AA1 T OW0'), ('zorbly', 'Z AO1 R B L IY0'), ('gif', 'JH IH1 F')]:
            L.add_word('microsoft', w, p)
        self.before = self._words('microsoft')
        self.nback = len(L.backups('microsoft'))

    def _unchanged(self):
        self.assertEqual(self._words('microsoft'), self.before)
        self.assertEqual(len(L.backups('microsoft')), self.nback)

    def test_replace_with_no_usable_row_is_refused(self):
        p = self._csv('word,pron\nR2D2,AA1\nC3PO,S IY1\n')
        with self.assertRaises(ValidationError) as cm:
            L.import_csv('microsoft', p, replace=True, confirm=True)       # even when confirmed
        self.assertEqual(len(cm.exception.problems), 2)
        self.assertNotIsInstance(cm.exception, L.ConfirmationRequired)
        self._unchanged()
        for text in ('', '# only a comment\n', 'word,pron\n'):              # nothing at all
            with self.assertRaises(ValidationError):
                L.import_csv('microsoft', self._csv(text), replace=True, confirm=True)
        self._unchanged()

    def test_replace_with_skipped_rows_needs_confirmation(self):
        p = self._csv('word,pron\nGIF,G IH1 F\nR2D2,AA1\n')
        with self.assertRaises(L.ConfirmationRequired) as cm:
            L.import_csv('microsoft', p, replace=True)
        rep = cm.exception.report
        self.assertEqual((rep['added'], rep['replaced'], rep['removed'], rep['total']), (0, 1, ['TOMATO', 'ZORBLY'], 1))
        self.assertEqual([w for w, _ in rep['skipped']], ['R2D2'])
        self.assertFalse(rep['written'])
        self._unchanged()
        rep = L.import_csv('microsoft', p, replace=True, confirm=True)
        self.assertTrue(rep['written'])
        self.assertEqual(self._words('microsoft'), [('GIF', 'G IH1 F')])
        with open(L.backups('microsoft')[0], 'rb') as f:                   # the replaced dictionary is backed up
            self.assertEqual(len(ms.parse(f.read())[0]), 3)

    def test_replace_without_skips_needs_no_confirmation(self):
        rep = L.import_csv('microsoft', self._csv('word,pron\nGIF,G IH1 F\n'), replace=True)
        self.assertEqual((rep['removed'], rep['needs_confirm']), (['TOMATO', 'ZORBLY'], False))
        self.assertEqual(self._words('microsoft'), [('GIF', 'G IH1 F')])

    def test_dry_run_changes_nothing(self):
        rep = L.import_csv('microsoft', self._csv('word,pron\nR2D2,AA1\n'), replace=True, dry_run=True)
        self.assertTrue(rep['refused'])
        rep = L.import_csv('microsoft', self._csv('word,pron\nGIF,G IH1 F\nR2D2,AA1\n'), replace=True, dry_run=True)
        self.assertTrue(rep['needs_confirm'])
        rep = L.import_csv('microsoft', self._csv('word,pron\nNEW,N UW1\n'), dry_run=True)
        self.assertEqual((rep['added'], rep['total'], rep['written']), (1, 4, False))
        self._unchanged()

    def test_adding_import_with_only_bad_rows_writes_nothing(self):
        rep = L.import_csv('microsoft', self._csv('word,pron\nR2D2,AA1\n'))
        self.assertEqual((rep['added'], rep['written'], len(rep['skipped'])), (0, False, 1))
        self._unchanged()

    def test_spreadsheet_header_names(self):
        rows = common.csv_rows('Name;Pronunciation\nTOMATO;T AH0 M AA1 T OW1\n')
        self.assertEqual([(r['word'], r['pron']) for r in rows], [('TOMATO', 'T AH0 M AA1 T OW1')])
        rows = common.csv_rows('name,N EY1 M\nGIF,G IH1 F\n')                 # no header: "name" is a word
        self.assertEqual([r['word'] for r in rows], ['name', 'GIF'])
        rows = common.csv_rows('word,pronunciation\nGIF,G IH1 F\n')
        self.assertEqual(rows[0]['pron'], 'G IH1 F')

    def test_tts3000_bad_part_of_speech_is_skipped(self):
        rep = L.import_csv('tts3000', self._csv("word,pron,pos\nzorbly,z'O.bli,noun\nblorp,bl'Op,gerund\n"))
        self.assertEqual((rep['added'], [w for w, _ in rep['skipped']]), (1, ['blorp']))


# =============================================================================================
# restore
# =============================================================================================
class TestRestoreSafety(_TempRoot):
    def _file(self, data, name='x.bin'):
        p = os.path.join(self.tmp, name)
        with open(p, 'wb') as f:
            f.write(data)
        return p

    def test_garbage_with_nuls_is_refused(self):
        L.add_word('truvoice', 'zorbly', 'HeLO1')
        cur = _read(L.location('truvoice').path)
        n = len(L.backups('truvoice'))
        wav_like = self._file(b'RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00')
        self.assertTrue(L.check_backup('truvoice', wav_like))
        with self.assertRaises(ValidationError) as cm:
            L.restore('truvoice', wav_like)
        self.assertTrue(any('RIFF' in p for p in cm.exception.problems))
        self.assertEqual(_read(L.location('truvoice').path), cur)
        self.assertEqual(len(L.backups('truvoice')), n)
        L.add_word('truvoice', 'blorp', 'BLgP')                               # the dictionary still works

    def test_other_formats_are_refused(self):
        L.add_word('microsoft', 'tomato', 'T AH0 M AA1 T OW0')
        with self.assertRaises(FormatError):
            L.restore('truvoice', L.location('microsoft').path)
        with self.assertRaises(FormatError):
            L.restore('microsoft', self._file(b'BLORP\x00BLgP\x00'))
        with self.assertRaises(FormatError):
            L.restore('tts3000', self._file(b'{"format": "something else"}'))

    def test_ms_file_the_engine_would_drop(self):
        L.add_word('microsoft', 'tomato', 'T AH0 M AA1 T OW0')
        cur = _read(L.location('microsoft').path)
        bad = self._file(ms.HEADER + b'ZEBRA\tZ IY1 B R AH0 \r\nABBA\tAE2 B AH0 \r\nQ2\tK Y UW1 \r\n')
        with self.assertRaises(ValidationError):
            L.restore('microsoft', bad)
        self.assertEqual(_read(L.location('microsoft').path), cur)
        L.restore('microsoft', bad, repair=True)                              # only what the engine can read
        self.assertEqual(self._words('microsoft'), [('ABBA', 'AE0 B AH0'), ('ZEBRA', 'Z IY1 B R AH0')])
        self.assertEqual(L.problems('microsoft'), [])

    def test_tts3000_bad_part_of_speech(self):
        data = json.dumps({'format': tts3000.FORMAT, 'entries': [{'word': 'zorbly', 'pron': "z'O.bli", 'pos': 'gerund'}]})
        with self.assertRaises(ValidationError):
            L.restore('tts3000', self._file(data.encode('utf-8')))

    def test_too_big(self):
        with mock.patch.object(L, 'MAX_RESTORE_BYTES', 10):
            with self.assertRaises(L.LexiconError):
                L.restore('truvoice', self._file(b'ZORBLY\x00HeLO1\x00'))

    def test_good_backup_round_trip(self):
        L.add_word('microsoft', 'tomato', 'T AH0 M AA1 T OW0')
        L.add_word('microsoft', 'zorbly', 'Z AO1 R B L IY0')
        L.restore('microsoft', L.backups('microsoft')[0])
        self.assertEqual(self._words('microsoft'), [('TOMATO', 'T AH0 M AA1 T OW0')])


# =============================================================================================
# backups: the original is kept for good
# =============================================================================================
class TestOriginalBackup(_TempRoot):
    def test_pre_voiceforge_dictionary_outlives_the_rolling_backups(self):
        path = L.location('truvoice').path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        theirs = tv.serialize([L.LexEntry('BLORP', 'BLgP')])                  # made before VoiceForge
        with open(path, 'wb') as f:
            f.write(theirs)
        for i in range(L.KEEP_BACKUPS + 5):
            L.add_word('truvoice', 'word' + chr(ord('a') + i % 26) * (1 + i // 26), 'W3D')
        b = L.backups('truvoice')
        self.assertEqual(len(b), L.KEEP_BACKUPS + 1)
        self.assertEqual(b[-1], L.original_backup('truvoice'))
        self.assertEqual(_read(b[-1]), theirs)
        self.assertNotIn(theirs, [_read(x) for x in b[:-1]])                 # pinned once, not twice
        L.restore('truvoice', b[-1])
        self.assertEqual(self._words('truvoice'), [('BLORP', 'BLgP')])
        self.assertEqual(L.original_backup('truvoice'), b[-1])                # still pinned after use

    def test_no_dictionary_before_voiceforge(self):
        for i in range(L.KEEP_BACKUPS + 3):
            L.add_word('microsoft', 'word' + chr(ord('a') + i % 26) * (1 + i // 26), 'W ER1 D')
        self.assertIsNone(L.original_backup('microsoft'))
        self.assertTrue(common.original_recorded('microsoft'))
        self.assertEqual(len(L.backups('microsoft')), L.KEEP_BACKUPS)        # rolling only; nothing pinned later

    def test_backup_false_still_pins(self):
        path = L.location('tts3000').path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        theirs = tts3000.serialize([L.LexEntry('zorbly', "z'O.bli")])
        with open(path, 'wb') as f:
            f.write(theirs)
        L.add_word('tts3000', 'blorp', "bl'Op", backup=False)
        self.assertEqual(_read(L.original_backup('tts3000')), theirs)
        self.assertEqual(L.backups('tts3000'), [L.original_backup('tts3000')])

    def test_older_rolling_backups_are_adopted(self):
        d = common.backup_dir('truvoice')
        for k, data in enumerate([b'OLDEST\x00HeLO1\x00', b'NEWER\x00HeLO1\x00']):
            with open(os.path.join(d, '2026010%d-000000-000000-english.dic' % (k + 1)), 'wb') as f:
                f.write(data)
        L.add_word('truvoice', 'zorbly', 'HeLO1')
        self.assertEqual(_read(L.original_backup('truvoice')), b'OLDEST\x00HeLO1\x00')
        self.assertEqual(len(L.backups('truvoice')), 2)                       # NEWER + the original

    def test_pruning_ignores_the_original_folder(self):
        L.add_word('microsoft', 'tomato', 'T AH0 M AA1 T OW0')
        for i in range(3):
            common.make_backup('microsoft', L.location('microsoft').path, keep=1)
        self.assertTrue(os.path.isdir(common.original_dir('microsoft')))
        self.assertTrue(all(os.path.isfile(b) for b in L.backups('microsoft')))


# =============================================================================================
# test(): warnings the GUI can show
# =============================================================================================
def _run_result(pcm, rate=11025, names=None):
    segs = SimpleNamespace(segments=[SimpleNamespace(name=n) for n in names]) if names is not None else None
    return bridge.LexRun(results=[], render={'status': 'done'}, pcm=pcm, rate=rate, segments=segs)


class TestRenderWarnings(_TempRoot):
    def test_silent_tts3000_render_names_the_word(self):
        L.add_word('tts3000', 'zorbly', 'XXXX')
        L.add_word('tts3000', 'blorp', "bl'Op")
        voice = np.full(11025, 3000, np.int16)
        calls = []

        def fake_run(engine, ops, voice_name, **kw):
            calls.append([o.word for o in ops])
            return _run_result(np.zeros(0, np.int16) if any(o.pron == 'XXXX' for o in ops) else voice)

        with mock.patch.object(bridge, 'run', side_effect=fake_run):
            r = L.test('tts3000', 'zorbly', text='hello zorbly world')
            self.assertEqual(r.seconds, 0.0)
            self.assertEqual(len(r.warnings), 1)
            self.assertIn('no audio', r.warnings[0])
            self.assertIn('zorbly = XXXX', r.warnings[0])
            self.assertNotIn('blorp', r.warnings[0])                           # not in the text
            self.assertIn('1.00 s without them', r.warnings[0])
            self.assertEqual(calls[1], [])                                    # the check ran without user words
            calls.clear()
            r = L.test('tts3000', 'zorbly', "z'O.bli", text='hello zorbly world')
            self.assertEqual((r.warnings, len(calls)), ([], 1))               # no extra render when it is fine

    def test_silent_without_user_words(self):
        with mock.patch.object(bridge, 'run', return_value=_run_result(np.zeros(5, np.int16))) as run:
            r = L.test('truvoice', 'hello', text='hello')
            self.assertEqual(r.warnings, ['the engine produced no audio for this text'])
            self.assertEqual(run.call_count, 1)
        with mock.patch.object(bridge, 'run', return_value=_run_result(None, 0)):
            r = L.test('truvoice', 'hello', text='...')                       # nothing to say: no warning
            self.assertEqual((r.warnings, len(r.pcm)), ([], 0))

    def test_microsoft_word_not_used(self):
        L.add_word('microsoft', 'C' * 10, 'Z AO1 R B L IY0')
        L.add_word('microsoft', 'tomato', 'T AH0 M AA1 T OW0')
        audio = np.full(11025, 3000, np.int16)
        said = ['SIL', 'S', 'EY1', 'T', 'AH0', 'M', 'AA1', 'T', 'OW0', 'N', 'AW1', 'SIL']
        with mock.patch.object(bridge, 'run', return_value=_run_result(audio, names=said)):
            r = L.test('microsoft', 'tomato', text='say tomato %s now' % ('C' * 10))
        self.assertEqual(len(r.warnings), 1, r.warnings)
        self.assertIn('did not use your pronunciation of %s' % ('C' * 10), r.warnings[0])
        self.assertIn('copies of the same letter', r.warnings[0])
        self.assertEqual(r.spoken, 'S EY1 T AH0 M AA1 T OW0 N AW1')

    def test_word_warnings(self):
        self.assertTrue(L.word_warnings('microsoft', 'C' * 10))
        self.assertTrue(L.word_warnings('ms', 'c' * 11 + 'D'))
        longest = ('abcdefghij' * 60)[:ms.MAX_SPOKEN_WORD]
        for ok in ('C' * 9 + 'D', 'D' + 'C' * 11, 'A' + 'C' * 10 + 'D', longest):
            self.assertEqual(L.word_warnings('microsoft', ok), [], ok)
        self.assertTrue(L.word_warnings('microsoft', 'ab' * 300))            # 600 letters
        self.assertEqual(L.word_warnings('truvoice', 'C' * 10), [])


# =============================================================================================
# CLI
# =============================================================================================
class TestCLISafety(_TempRoot):
    def _main(self, *argv):
        from voiceforge.lexicon.__main__ import main
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = main(list(argv))
        return rc, out.getvalue()

    def test_remove_missing_word_exits_1(self):
        self.assertEqual(self._main('remove', 'ms', 'nothere')[0], 1)
        L.add_word('microsoft', 'tomato', 'T AH0 M AA1 T OW0')
        self.assertEqual(self._main('remove', 'ms', 'tomato')[0], 0)

    def test_import_replace_needs_yes(self):
        L.add_word('microsoft', 'tomato', 'T AH0 M AA1 T OW0')
        p = self._csv('word,pron\nGIF,G IH1 F\nR2D2,AA1\n')
        rc, out = self._main('import', 'ms', p, '--replace')
        self.assertEqual(rc, 1)
        self.assertIn('--yes', out)
        self.assertEqual(self._words('microsoft'), [('TOMATO', 'T AH0 M AA1 T OW0')])
        self.assertEqual(self._main('import', 'ms', self._csv('word,pron\nR2D2,AA1\n', 'bad.csv'), '--replace', '--yes')[0], 1)
        self.assertEqual(self._main('import', 'ms', p, '--replace', '--yes')[0], 0)
        self.assertEqual(self._words('microsoft'), [('GIF', 'G IH1 F')])

    def test_backups_and_restore(self):
        L.add_word('truvoice', 'zorbly', 'HeLO1')
        L.add_word('truvoice', 'blorp', 'BLgP')
        rc, out = self._main('backups', 'tv')
        self.assertEqual(rc, 0)
        first = out.splitlines()[0].strip()
        self.assertEqual(self._main('restore', 'tv', first)[0], 0)
        self.assertEqual(self._words('truvoice'), [('ZORBLY', 'HeLO1')])
        bad = os.path.join(self.tmp, 'bad.dic')
        with open(bad, 'wb') as f:
            f.write(b'RIFF\x00\x00')
        self.assertEqual(self._main('restore', 'tv', bad)[0], 2)


if __name__ == '__main__':
    unittest.main()
