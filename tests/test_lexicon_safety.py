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
#: Variables of the Microsoft scripts that hold paths (set once, % doubled, used only quoted).
_MS_PATH_VARS = ('REAL', 'LEXDIR', 'STAGED', 'BDIR', 'NAME', 'RECORD', 'FIRST', 'DEPTHF', 'SERIALF')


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
            for undo in (False, True, 'all'):
                with open(L.install_script('microsoft', undo=undo), encoding='utf-8') as f:
                    out.append(f.read())
        return loc, out

    def test_paths_only_in_set_lines(self):
        os.environ[common.ENV_ROOT] = os.path.join(self.tmp, SPECIAL, 'lex')
        real = os.path.join(self.tmp, SPECIAL, 'Program Files (x86)', 'TTS', 'Lex', 'us&er (1).lex')
        loc, scripts = self._ms_scripts(real)
        self.assertEqual(len(set(scripts)), 3)                          # install, undo one, undo all
        for text in scripts:
            lines = text.splitlines()
            self.assertIn('setlocal EnableExtensions DisableDelayedExpansion', lines)
            self.assertIn('set "REAL=%s"' % real.replace('%', '%%'), lines)
            self.assertIn('set "STAGED=%s"' % loc.staged_path.replace('%', '%%'), lines)
            for ln in lines:
                m = re.match(r'set "(\w+)=', ln)
                if m and m.group(1) in _MS_PATH_VARS:
                    self.assertNotRegex(ln.replace('%%', ''), '%', ln)    # every literal % doubled
                    continue
                if ln.startswith('rem '):
                    continue
                self.assertNotIn(SPECIAL, ln)                           # paths only through variables
                self.assertNotIn('RANDOM', ln)                          # backups get sortable numbers
                if '(' in ln and not ln.startswith('echo '):
                    self.assertTrue(ln.startswith('net session'), ln)  # the only ( ... ) block: no paths in it

    def test_quote_in_path_is_refused(self):
        with self.assertRaises(L.LexiconError):
            L._cmd_text('C:\\a"b')

    def test_bad_undo_argument(self):
        with self.assertRaises(L.LexiconError):
            L._undo_mode('everything')


def _no_window_run(runnable, cwd, env=None):
    p = subprocess.run(['cmd', '/d', '/c', runnable], capture_output=True, stdin=subprocess.DEVNULL, timeout=60,
                       creationflags=_NO_WINDOW, cwd=cwd, env=env)
    return p.returncode, (p.stdout + p.stderr).decode('utf-8', 'replace')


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
        self.n = 0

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
        rc, out = _no_window_run(runnable, self.tmp)
        self.assertNotIn('was unexpected at this time', out)
        self.assertNotIn('is not recognized', out)
        self.assertNotIn('syntax of the command is incorrect', out)
        return rc, out

    def _install(self):
        return self._run(L.install_script('microsoft', os.path.join(self.tmp, 'install.cmd')))

    def _undo(self):
        return self._run(L.install_script('microsoft', os.path.join(self.tmp, 'undo.cmd'), undo=True))

    def _undo_all(self):
        return self._run(L.install_script('microsoft', os.path.join(self.tmp, 'undo-all.cmd'), undo='all'))

    def _edit(self):
        """Another batch of edits (a new word), staged; returns the staged bytes."""
        self.n += 1
        L.add_word('microsoft', 'zorbly' + 'x' * self.n, 'Z AO1 R B L IY0')
        return _read(self.loc.staged_path)

    def _theirs(self):
        os.makedirs(os.path.dirname(self.real), exist_ok=True)
        theirs = ms.serialize([L.LexEntry('ABBA', 'AE1 B AH0')])
        with open(self.real, 'wb') as f:
            f.write(theirs)
        return theirs

    def _ok(self, res):
        rc, out = res
        self.assertEqual(rc, 0, out)
        return out

    def _now(self):
        return _read(self.real) if os.path.exists(self.real) else None

    def test_install_and_undo_round_trip(self):
        one = self._edit()
        self._ok(self._install())
        self.assertEqual(self._now(), one)
        self.assertEqual(L.install_state('microsoft')['records'], ['none'])   # there was no dictionary before
        two = self._edit()
        self._ok(self._install())
        self.assertEqual(self._now(), two)
        st = L.install_state('microsoft')
        self.assertEqual((st['installs'], st['first']), (2, 'none'))
        self.assertEqual(st['records'][1], '000001-us&er (1).lex')               # sortable, in install order
        self.assertEqual(_read(os.path.join(self.bdir, st['records'][1])), one)  # the replaced file, backed up
        self.assertIn('Restored', self._ok(self._undo()))                       # undo 1: back to edit one
        self.assertEqual(self._now(), one)
        self.assertEqual(L.install_state('microsoft')['installs'], 1)
        self.assertIn('Removed', self._ok(self._undo()))                        # undo 2: no dictionary, as before
        self.assertIsNone(self._now())
        self.assertEqual(L.install_state('microsoft')['installs'], 0)
        self.assertIsNone(L.install_state('microsoft')['first'])
        self.assertIn('Nothing to undo', self._ok(self._undo()))                # undo 3: nothing left; still fine
        self.assertIsNone(self._now())

    def test_two_installs_over_a_previous_file_undo_twice(self):
        theirs = self._theirs()
        one = self._edit()
        self._ok(self._install())
        self._edit()
        self._ok(self._install())
        self._ok(self._undo())
        self.assertEqual(self._now(), one)
        out = self._ok(self._undo())
        self.assertEqual(self._now(), theirs)                                   # the pre-VoiceForge file
        self.assertIn('first install', out)
        names = sorted(n for n in os.listdir(self.bdir) if n.endswith('.lex'))
        self.assertEqual(names, ['000001-us&er (1).lex', '000002-us&er (1).lex'])
        self.assertEqual([_read(os.path.join(self.bdir, n)) for n in names], [theirs, one])

    def test_undo_all_returns_to_before_voiceforge(self):
        theirs = self._theirs()
        for _ in range(3):
            self._edit()
            self._ok(self._install())
        self.assertEqual(L.install_state('microsoft')['installs'], 3)
        self.assertIn('first install', self._ok(self._undo_all()))
        self.assertEqual(self._now(), theirs)
        st = L.install_state('microsoft')
        self.assertEqual((st['installs'], st['first'], st['records']), (0, None, []))
        self.assertIn('Nothing to undo', self._ok(self._undo()))
        self.assertEqual(self._now(), theirs)
        four = self._edit()                                                     # a fresh start after undo all
        self._ok(self._install())
        self.assertEqual(self._now(), four)
        self._ok(self._undo_all())
        self.assertEqual(self._now(), theirs)

    def test_undo_all_removes_a_file_installed_onto_nothing(self):
        for _ in range(2):
            self._edit()
            self._ok(self._install())
        self._ok(self._undo_all())
        self.assertIsNone(self._now())
        self.assertEqual(self._ok(self._undo_all()).count('Nothing to undo'), 1)
        self.assertIsNone(self._now())

    def test_undo_after_undo_all_partially(self):
        theirs = self._theirs()
        one = self._edit()
        self._ok(self._install())
        self._edit()
        self._ok(self._install())
        self._ok(self._undo())                                                  # one step back, then all
        self.assertEqual(self._now(), one)
        self._ok(self._undo_all())
        self.assertEqual(self._now(), theirs)

    def test_install_keeps_a_previous_file(self):
        theirs = self._theirs()
        self._edit()
        self._ok(self._install())
        st = L.install_state('microsoft')
        self.assertEqual(st['first'], st['records'][0])
        self.assertEqual(_read(os.path.join(self.bdir, st['first'])), theirs)
        self._ok(self._undo())
        self.assertEqual(self._now(), theirs)

    def test_record_of_an_older_script_is_used_once(self):
        """last-install.txt (one record, written by the scripts before the install stack)."""
        theirs = self._theirs()
        one = self._edit()
        os.makedirs(self.bdir)
        old = '20261201-163111-213598682-us&er (1).lex'
        shutil.copy(self.real, os.path.join(self.bdir, old))
        shutil.copy(self.loc.staged_path, self.real)                             # as the older script left it
        with open(os.path.join(self.bdir, L.LAST_INSTALL_RECORD), 'w', encoding='utf-8') as f:
            f.write(old)
        self.assertEqual(L.install_state('microsoft')['installs'], 1)
        self._edit()
        self._ok(self._install())                                               # the old record becomes install 1
        self.assertFalse(os.path.exists(os.path.join(self.bdir, L.LAST_INSTALL_RECORD)))
        self.assertEqual(L.install_state('microsoft')['records'], [old, '000001-us&er (1).lex'])
        self._ok(self._undo())
        self.assertEqual(self._now(), one)
        self._ok(self._undo())
        self.assertEqual(self._now(), theirs)

    def test_older_record_alone_is_undone_once(self):
        theirs = self._theirs()
        self._edit()
        os.makedirs(self.bdir)
        old = '20261201-163111-213598682-us&er (1).lex'
        shutil.copy(self.real, os.path.join(self.bdir, old))
        shutil.copy(self.loc.staged_path, self.real)
        with open(os.path.join(self.bdir, L.LAST_INSTALL_RECORD), 'w', encoding='utf-8') as f:
            f.write(old)
        self._ok(self._undo())
        self.assertEqual(self._now(), theirs)
        self.assertFalse(os.path.exists(os.path.join(self.bdir, L.LAST_INSTALL_RECORD)))
        rc, out = self._undo()                                                  # no record left: changes nothing
        self.assertEqual(rc, 1, out)
        self.assertEqual(self._now(), theirs)

    def test_undo_never_removes_a_file_it_did_not_install(self):
        theirs = self._theirs()
        self._edit()                                                            # staged copy differs from theirs
        for undo in (self._undo, self._undo_all):
            rc, out = undo()
            self.assertEqual(rc, 1, out)
            self.assertEqual(self._now(), theirs)

    def test_undo_without_record_removes_only_voiceforge_copy(self):
        self._edit()
        os.makedirs(os.path.dirname(self.real))
        shutil.copy(self.loc.staged_path, self.real)                            # as an older install script left it
        self._ok(self._undo())
        self.assertIsNone(self._now())

    def test_missing_staged_file(self):
        self._edit()
        script = L.install_script('microsoft', os.path.join(self.tmp, 'install.cmd'))
        os.remove(self.loc.staged_path)
        rc, out = self._run(script)
        self.assertEqual(rc, 1, out)
        self.assertIsNone(self._now())
        self.assertEqual(L.install_state('microsoft')['installs'], 0)


@unittest.skipUnless(os.name == 'nt', 'runs cmd.exe')
class TestTruVoiceScriptRuns(_TempRoot):
    """The TruVoice scripts with ``reg`` replaced by a Python stand-in that keeps a fake value in a
    JSON file (``reg query`` prints it the way reg.exe does), so the registry is never touched."""

    FAKE = '\n'.join([
        'import json, os, sys',
        'state, log = os.environ["VF_FAKE_REG_STATE"], os.environ["VF_FAKE_REG_LOG"]',
        'with open(log, "a", encoding="utf-8") as f:',
        '    f.write(json.dumps(sys.argv[1:]) + "\\n")',
        'with open(state, encoding="utf-8") as f:',
        '    value = json.load(f)',
        'op = sys.argv[1]',
        'if op == "query":',
        '    if value is None:',
        '        sys.stderr.write("ERROR: The system was unable to find the specified registry key or value.\\n")',
        '        sys.exit(1)',
        '    out = "\\r\\n%s\\r\\n    ENGLISH    %s    %s\\r\\n\\r\\n" % (sys.argv[2], value[0], value[1])',
        '    sys.stdout.buffer.write(out.encode("utf-8"))',
        '    sys.exit(0)',
        'if op == "add":',
        '    a = sys.argv',
        '    value = [a[a.index("/t") + 1], a[a.index("/d") + 1]]',
        'elif op == "delete":',
        '    value = None',
        'with open(state, "w", encoding="utf-8") as f:',
        '    json.dump(value, f)',
        ''])

    def setUp(self):
        super().setUp()
        os.environ[common.ENV_ROOT] = os.path.join(self.tmp, SPECIAL)
        self.work = mock.patch('voiceforge.paths.work_dir', return_value=self.tmp)
        self.work.start()
        self.state = os.path.join(self.tmp, 'reg_state.json')
        self.log_path = os.path.join(self.tmp, 'reg.log')
        fake = os.path.join(self.tmp, 'fake_reg.py')
        with open(fake, 'w', encoding='utf-8') as f:
            f.write(self.FAKE)
        # a .cmd wrapper without spaces in its path, for the "for /f ('reg query ...')" line
        self.wrapper = os.path.join(self.tmp, 'fakereg.cmd')
        with open(self.wrapper, 'w', encoding='utf-8', newline='\r\n') as f:
            f.write('@"%s" -I "%s" %%*\n' % (sys.executable, fake))
        self.wrapper_short = paths.short_path(self.wrapper)
        self.set_value(None)

    def tearDown(self):
        self.work.stop()
        super().tearDown()

    def set_value(self, value):
        with open(self.state, 'w', encoding='utf-8') as f:
            json.dump(value, f)

    def value(self):
        with open(self.state, encoding='utf-8') as f:
            return json.load(f)

    def _run(self, script):
        with open(script, encoding='utf-8') as f:
            text = f.read()
        if ' ' in self.wrapper_short:
            self.skipTest('no space-free path for the reg stand-in')
        stand_in = '"%s" -I "%s" ' % (sys.executable, os.path.join(self.tmp, 'fake_reg.py'))
        text = re.sub(r'(?m)^reg (add|delete) ', lambda m: stand_in + m.group(1) + ' ', text)
        text = text.replace("('reg query ", "('%s query " % self.wrapper_short)
        self.assertIsNone(re.search(r'(?i)(^|[&|(\'\s])reg(\.exe)?\s', text, re.M))   # the real reg.exe is never run
        runnable = os.path.join(self.tmp, 'run.cmd')
        with open(runnable, 'w', encoding='utf-8', newline='\r\n') as f:
            f.write(text)
        if os.path.exists(self.log_path):
            os.remove(self.log_path)
        rc, out = _no_window_run(runnable, self.tmp,
                                 env=dict(os.environ, VF_FAKE_REG_LOG=self.log_path, VF_FAKE_REG_STATE=self.state))
        self.assertNotIn('was unexpected at this time', out)
        calls = []
        if os.path.exists(self.log_path):
            with open(self.log_path, encoding='utf-8') as f:
                calls = [json.loads(ln) for ln in f]
        return rc, out, calls

    def _dic(self):
        target = tv.own_file()
        return os.path.join(paths.ansi_form(os.path.dirname(target)), os.path.basename(target))

    def _install(self):
        return self._run(L.install_script('truvoice', os.path.join(self.tmp, 'install.cmd')))

    def _undo(self, undo=True):
        return self._run(L.install_script('truvoice', os.path.join(self.tmp, 'undo.cmd'), undo=undo))

    def _saved(self):
        return L.install_state('truvoice')['saved']

    def test_setup_and_undo_without_a_previous_setting(self):
        L.add_word('truvoice', 'zorbly', 'HeLO1')
        rc, out, calls = self._install()
        self.assertEqual(rc, 0, out)
        self.assertEqual(calls[-1], ['add', tv.REG_KEY, '/v', 'ENGLISH', '/t', 'REG_SZ', '/d', self._dic(), '/f'])
        self.assertEqual(self.value(), ['REG_SZ', self._dic()])
        self.assertEqual(self._saved(), 'none')
        rc, out, calls = self._install()                                       # again: keeps the saved "none"
        self.assertEqual((rc, self._saved()), (0, 'none'), out)
        rc, out, calls = self._undo()
        self.assertEqual(rc, 0, out)
        self.assertEqual(calls[-1], ['delete', tv.REG_KEY, '/v', 'ENGLISH', '/f'])
        self.assertIsNone(self.value())
        self.assertIsNone(self._saved())
        rc, out, calls = self._undo()                                          # nothing set: nothing to do
        self.assertEqual(rc, 0, out)
        self.assertEqual([c[0] for c in calls], ['query'])

    def test_previous_setting_is_saved_and_restored(self):
        L.add_word('truvoice', 'zorbly', 'HeLO1')
        mine = 'C:\\Users\\someone\\Dict (old) & more\\my words.dic'
        self.set_value(['REG_SZ', mine])
        rc, out, calls = self._install()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.value(), ['REG_SZ', self._dic()])
        self.assertEqual(self._saved(), 'sz:' + mine)
        self.assertIn('undo script switches it back', out)
        rc, out, calls = self._install()                                       # re-run: the saved value stays
        self.assertEqual(self._saved(), 'sz:' + mine)
        rc, out, calls = self._undo('all')
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.value(), ['REG_SZ', mine])                       # put back, not deleted
        self.assertIsNone(self._saved())

    def test_expandable_setting_keeps_its_type(self):
        L.add_word('truvoice', 'zorbly', 'HeLO1')
        self.set_value(['REG_EXPAND_SZ', '%USERPROFILE%\\english.dic'])
        self.assertEqual(self._install()[0], 0)
        self.assertEqual(self._saved(), 'ex:%USERPROFILE%\\english.dic')
        self.assertEqual(self._undo()[0], 0)
        self.assertEqual(self.value(), ['REG_EXPAND_SZ', '%USERPROFILE%\\english.dic'])

    def test_undo_leaves_a_setting_that_is_not_voiceforges(self):
        L.add_word('truvoice', 'zorbly', 'HeLO1')
        self.assertEqual(self._install()[0], 0)
        other = 'D:\\elsewhere\\english.dic'
        self.set_value(['REG_SZ', other])                                      # changed since, by someone else
        rc, out, calls = self._undo()
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.value(), ['REG_SZ', other])
        self.assertEqual([c[0] for c in calls], ['query'])

    def test_install_is_refused_when_truvoice_reads_a_users_own_file(self):
        L.add_word('truvoice', 'zorbly', 'HeLO1')
        mine = os.path.join(self.tmp, 'mine', 'english.dic')
        with mock.patch.dict(os.environ, {common.ENV_ROOT: ''}), \
                mock.patch.object(tv, 'registry_path', return_value=mine), \
                mock.patch.object(common, 'is_virtualized_location', return_value=False):
            os.environ.pop(common.ENV_ROOT, None)
            with self.assertRaises(L.LexiconError) as cm:
                L.install_script('truvoice', os.path.join(self.tmp, 'install.cmd'))
            self.assertIn('your own dictionary', str(cm.exception))
            L.install_script('truvoice', os.path.join(self.tmp, 'undo.cmd'), undo=True)   # undo is always written
        with mock.patch.object(tv, 'registry_path', return_value=tv.own_file()):
            self.assertIsNone(L._tv_user_file((tv.own_file(),)))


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

    def test_install_script_undo_all(self):
        L.add_word('truvoice', 'zorbly', 'HeLO1')
        with mock.patch('voiceforge.paths.work_dir', return_value=self.tmp):
            rc, out = self._main('install-script', 'tv', '--undo-all', '--out', os.path.join(self.tmp, 'u.cmd'))
        self.assertEqual(rc, 0, out)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, 'u.cmd')))
        with self.assertRaises(SystemExit):                                    # --undo and --undo-all exclude each other
            with contextlib.redirect_stderr(io.StringIO()):
                self._main('install-script', 'tv', '--undo', '--undo-all')


# =============================================================================================
# UAC virtualization probe and messages
# =============================================================================================
@unittest.skipUnless(os.name == 'nt', 'Windows folders')
class TestVirtualizationProbe(unittest.TestCase):
    def _folders(self):
        out = []
        for var in ('CommonProgramFiles(x86)', 'CommonProgramFiles'):
            v = os.environ.get(var)
            if v:
                out.append(os.path.join(v, 'microsoft shared', 'SpeechEngines', 'TTS'))
        win = os.environ.get('SystemRoot') or os.environ.get('WINDIR')
        if win:
            out.append(os.path.join(win, 'msagent'))
        return out

    def test_never_virtualized_folders_are_not_probed(self):
        """Windows never virtualizes these (measured): no probe file or VirtualStore folder is made."""
        folders = self._folders()
        self.assertTrue(folders)
        common._VCACHE.clear()
        with mock.patch('subprocess.run', side_effect=AssertionError('probe ran')), \
                mock.patch.object(common.os, 'makedirs', side_effect=AssertionError('folder created')):
            for d in folders:
                self.assertTrue(common.is_virtualized_location(d), d)
                self.assertTrue(common.never_virtualized(d), d)
                self.assertIs(common.virtualization_active(d), False)

    def test_two_probes_at_once_leave_no_folder(self):
        """Round 4, item 9: two probes of one folder at the same moment (two VoiceForge processes, here two
        threads) left an empty folder in VirtualStore: the second one found the folder made by the first, so
        it did not remove it, and the first could not while the second's probe file was in it. One probe runs
        at a time now; without the lock this test leaves VirtualStore\\Windows\\lhsp\\tv behind."""
        # two processes have a result cache each: here two spellings of the folder, so neither finds the other's
        calls, results = self._two_probes([r'C:\Windows\lhsp\tv', r'C:\Windows\lhsp\TV\..\tv2'])
        self.assertEqual(len(calls), 2)                       # both really probed
        self.assertEqual(results, [True, True])

    def test_a_probe_that_waited_uses_the_result_it_waited_for(self):
        """Two threads of one process: the second waits for the lock and then takes the first one's result
        from the cache instead of probing again."""
        calls, results = self._two_probes([r'C:\Windows\lhsp\tv'] * 2)
        self.assertEqual(len(calls), 1)
        self.assertEqual(results, [True, True])

    def _two_probes(self, folders):
        """Start a probe of ``folders[0]`` and, once it is inside sapi4render, one of ``folders[1]`` (both in
        the same VirtualStore folder); assert that nothing is left in VirtualStore. Returns (the sapi4render
        calls, the two results)."""
        import threading
        import time
        tmp = tempfile.mkdtemp(prefix='vf_test_vstore_')
        self.addCleanup(shutil.rmtree, tmp, True)
        store = os.path.join(tmp, 'VirtualStore')
        os.makedirs(store)
        arrived = threading.Barrier(2)
        inside = threading.Event()
        calls = []
        done = subprocess.CompletedProcess([], 0, b'{"virtualization": true, "paths": [{"exists": true}]}', b'')

        def fake_run(cmd, **kw):
            calls.append(cmd)
            first = len(calls) == 1
            inside.set()
            try:
                arrived.wait(0.5)              # both probes inside at once? (only without the lock)
            except threading.BrokenBarrierError:
                pass
            if not first:
                time.sleep(0.3)                # the one that made the folder finishes first
            return done
        common._VCACHE.clear()
        self.addCleanup(common._VCACHE.clear)
        with mock.patch.object(common, 'virtual_store_path', side_effect=lambda f: os.path.join(store, 'Windows', 'lhsp', 'tv')), \
                mock.patch.object(common, 'is_virtualized_location', return_value=True), \
                mock.patch.object(common, 'never_virtualized', return_value=False), \
                mock.patch('voiceforge.engines.sapi4.exe_path', return_value='sapi4render.exe'), \
                mock.patch('subprocess.run', side_effect=fake_run):
            results = [None, None]

            def probe(i):
                results[i] = common.virtualization_active(folders[i])
            ts = [threading.Thread(target=probe, args=(i,)) for i in range(2)]
            ts[0].start()
            self.assertTrue(inside.wait(5))                   # the first probe has made the folder...
            ts[1].start()                                     # ...when the second one looks for it
            for th in ts:
                th.join(10)
        self.assertEqual(os.listdir(store), [])               # nothing is left in VirtualStore
        return calls, results

    def test_lhsp_is_still_probed(self):
        win = os.environ.get('SystemRoot') or os.environ.get('WINDIR') or 'C:\\Windows'
        d = os.path.join(win, 'lhsp', 'tv')
        self.assertFalse(common.never_virtualized(d))
        self.assertFalse(common.never_virtualized(os.path.join(win, 'msagentx')))   # a boundary, not a prefix
        self.assertFalse(common.never_virtualized(os.path.join(self._folders()[0], '..', '..', '..', 'Other')))


class TestMessages(unittest.TestCase):
    def test_bad_phones_named_once_with_one_phone_list(self):
        probs = ms.phone_problems('Q Q9 ZZ Q')
        self.assertEqual(len(probs), 1, probs)
        msg = probs[0]
        self.assertIn("'Q', 'Q9', 'ZZ' are not phones", msg)
        self.assertEqual(msg.count('ZH'), 1)                                   # the phone list once
        self.assertEqual(msg.count("'Q'"), 1)
        self.assertIn("'Q' is not a phone", ms.phone_problems('Q')[0])
        self.assertEqual(ms.phone_problems('T AH0 M AA1 T OW0'), [])

    def test_help_has_no_api_wording(self):
        for key in ('pron', 'replace'):
            self.assertNotIn('ipa=True', L.PARAM_HELP[key])
            self.assertNotIn('needs confirm', L.PARAM_HELP[key])


if __name__ == '__main__':
    unittest.main()
