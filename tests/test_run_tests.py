"""Tests for run_tests.py: module isolation (--isolate, the default for test_gui_*), the journal that
survives a crashed or hung module process, and the summary table."""
import contextlib
import io
import os
import re
import shutil
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import run_tests  # noqa: E402

BOOM = '''
import os
import time
import unittest


class TestBoom(unittest.TestCase):
    def test_a_pass(self):
        pass

    def test_b_skip(self):
        self.skipTest('not here')

    def test_c_fail(self):
        self.assertEqual(1, 2)

    def test_d_crash(self):
        if os.environ.get('VF_BOOM') == 'hang':
            time.sleep(60)
        if os.environ.get('VF_BOOM') == 'crash':
            print('about to crash', flush=True)
            os._exit(3)                  # what Tcl_AsyncDelete did to the whole run


@unittest.skip('a skipped class')
class TestSkippedClass(unittest.TestCase):
    def test_x(self):
        pass
'''


class TestIsolatedModule(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='vf_run_tests_test_')
        pkg = os.path.join(cls.tmp, 'vfisopkg')
        os.makedirs(pkg)
        with open(os.path.join(pkg, '__init__.py'), 'w') as f:
            f.write('')
        with open(os.path.join(pkg, 'test_boom.py'), 'w') as f:
            f.write(textwrap.dedent(BOOM))
        with open(os.path.join(pkg, 'test_broken.py'), 'w') as f:
            f.write('import no_such_module_anywhere\n')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_mod(self, name, boom='', timeout=120.0):
        env = {'PYTHONPATH': self.tmp + os.pathsep + os.environ.get('PYTHONPATH', ''), 'VF_BOOM': boom}
        with mock.patch.dict(os.environ, env):
            return run_tests._run_isolated('vfisopkg.' + name, verbose=False, failfast=False, timeout=timeout)

    def test_counts_like_in_process(self):
        run, fail, err, skip, bad, kind = self.run_mod('test_boom')
        self.assertIsNone(kind)
        self.assertEqual((run, fail, err, skip), (5, 1, 0, 2))
        self.assertIn('test_c_fail', bad[0][0])
        self.assertIn('AssertionError', bad[0][1])

    def test_crash_is_one_error_naming_the_test(self):
        """A module whose process dies (the Tcl_AsyncDelete abort of the round-3 release run) is an error
        in the table, the tests before it still count, and the run goes on."""
        run, fail, err, skip, bad, kind = self.run_mod('test_boom', boom='crash')
        self.assertEqual((run, fail, err, skip), (4, 1, 1, 1))
        tid, msg = bad[-1]
        self.assertIn('test_d_crash', tid)
        self.assertIn('exit code 3', msg)
        self.assertIn('about to crash', msg)                # the end of the process output
        self.assertTrue(msg.strip().splitlines()[-1].startswith('the test process ended'), msg)

    def test_hang_is_stopped(self):
        run, fail, err, skip, bad, kind = self.run_mod('test_boom', boom='hang', timeout=8)
        self.assertEqual(err, 1)
        self.assertIn('timed out', bad[-1][1])
        self.assertIn('test_d_crash', bad[-1][0])

    def test_import_error(self):
        # the loader turns an import error into one failing test (as in the in-process run)
        run, fail, err, skip, bad, kind = self.run_mod('test_broken')
        self.assertEqual(err, 1)
        self.assertIn('no_such_module_anywhere', '\n'.join(tb for _, tb in bad))


class TestMain(unittest.TestCase):
    def run_main(self, *argv):
        buf = io.StringIO()
        cwd = os.getcwd()
        try:
            with contextlib.redirect_stdout(buf):
                rc = run_tests.main(list(argv))
        finally:
            os.chdir(cwd)
        return rc, buf.getvalue()

    def test_isolate_keeps_the_table(self):
        rc, out = self.run_main('wavio', '--isolate')
        self.assertEqual(rc, 0, out)
        self.assertIn('1 in their own process', out)
        self.assertTrue(re.search(r'^test_wavio\s+\d+ run\s+0 fail\s+0 error\s+\d+ skip\s+[\d.]+ s  OK$', out, re.M), out)
        self.assertTrue(re.search(r'^TOTAL \d+ tests: \d+ passed, 0 failed, 0 errors, \d+ skipped', out, re.M), out)

    def test_gui_modules_are_isolated_by_default(self):
        with mock.patch.object(run_tests, '_run_isolated', return_value=(1, 0, 0, 0, [], None)) as iso:
            rc, out = self.run_main('gui_manual', 'wavio')
        self.assertEqual(rc, 0, out)
        self.assertEqual([c.args[0] for c in iso.call_args_list], ['tests.test_gui_manual'])
        with mock.patch.object(run_tests, '_run_isolated', return_value=(1, 0, 0, 0, [], None)) as iso:
            self.run_main('wavio', '--no-isolate')
        self.assertFalse(iso.called)

    def test_github_annotations(self):
        """On GitHub Actions each failed test is also an ::error annotation (the summary page shows those
        without a sign-in; the log does not), at the deepest repository line of its traceback."""
        tb = ('Traceback (most recent call last):\n  File "%s", line 7, in test_x\n    self.assertEqual(1, 2)\n'
              'AssertionError: 1 != 2 : 50%%, done' % os.path.join(run_tests.HERE, 'tests', 'test_gui_manual.py'))
        bad = [('tests.test_gui_manual.T.test_x', tb), ('output of tests.test_gui_manual', 'Last output: x')]
        notes = {}
        for env in ('true', ''):
            with mock.patch.object(run_tests, '_run_isolated', return_value=(1, 1, 0, 0, bad, None)), \
                    mock.patch.dict(os.environ, {'GITHUB_ACTIONS': env}):
                rc, out = self.run_main('gui_manual')
            self.assertEqual(rc, 1)
            notes[env] = [ln for ln in out.splitlines() if ln.startswith('::error')]
        self.assertEqual(notes[''], [])                                           # only on GitHub
        self.assertEqual(len(notes['true']), 1)                                   # not the process output
        note = notes['true'][0]
        self.assertTrue(note.startswith('::error file=tests/test_gui_manual.py,line=7,'
                                        'title=tests.test_gui_manual.T.test_x::Traceback'), note)
        self.assertIn('%0AAssertionError: 1 != 2 : 50%25, done', note)            # one line, escaped

    def test_tests_never_use_the_real_work_folder(self):
        """tests/__init__.py points VOICEFORGE_WORK at a temporary folder (round-3 release review:
        test_studio filled %LOCALAPPDATA%\\VoiceForge\\install-staging on every run)."""
        import tests
        from voiceforge import paths
        self.assertEqual(os.path.normcase(paths.work_dir()), os.path.normcase(tests.TEST_WORK_DIR))
        real = os.path.normcase(os.path.join(os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'), 'VoiceForge'))
        self.assertNotEqual(os.path.normcase(tests.TEST_WORK_DIR), real)
        self.assertEqual(os.environ.get(tests.TEST_WORK_ENV), tests.TEST_WORK_DIR)


if __name__ == '__main__':
    unittest.main()
