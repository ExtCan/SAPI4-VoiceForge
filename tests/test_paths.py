"""Tests for voiceforge.paths: ANSI code page helpers and the staging of helper tools.

The original engines (and sapi4render's registry guard) need paths that the Windows ANSI code page
can represent. These tests build folders whose names hold a character no ANSI code page has (an
emoji) and simulate a volume without 8.3 short names by patching :func:`paths.short_path`. No
engine is needed; nothing outside a temporary folder is written.
"""
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

from voiceforge import paths

NON_ANSI = 'Uni \U0001F3B5 \u58f0 folder'          # an emoji is in no ANSI code page


def _no_short_names(p: str) -> str:
    return p


@unittest.skipUnless(os.name == 'nt', 'ANSI code page paths are a Windows matter')
class TestAnsiHelpers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='vf_paths_')
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_ansi_ok(self):
        self.assertTrue(paths.ansi_ok(r'C:\Program Files\VoiceForge\x.vce'))
        self.assertFalse(paths.ansi_ok('C:\\' + NON_ANSI))
        self.assertTrue(paths.ansi_codepage().startswith('cp'))

    def test_ansi_form(self):
        d = os.path.join(self.tmp, NON_ANSI)
        os.makedirs(d)
        self.assertEqual(paths.ansi_form(self.tmp), self.tmp)
        with mock.patch.object(paths, 'short_path', _no_short_names):
            self.assertIsNone(paths.ansi_form(d))
        sp = paths.short_path(d)
        self.assertEqual(paths.ansi_form(d), sp if paths.ansi_ok(sp) else None)

    def test_ansi_scratch_root_falls_back_to_temp_then_none(self):
        bad = os.path.join(self.tmp, NON_ANSI)
        good_temp = os.path.join(self.tmp, 'temp')
        os.makedirs(good_temp)
        with mock.patch.dict(os.environ, {'VOICEFORGE_WORK': os.path.join(bad, 'work')}), \
                mock.patch.object(paths, 'short_path', _no_short_names):
            with mock.patch.object(paths.tempfile, 'gettempdir', return_value=good_temp):
                self.assertEqual(paths.ansi_scratch_root('sapi4'), os.path.join(good_temp, 'VoiceForge', 'sapi4'))
            with mock.patch.object(paths.tempfile, 'gettempdir', return_value=os.path.join(bad, 'temp')):
                self.assertIsNone(paths.ansi_scratch_root('sapi4'))
                probs = paths.ansi_path_problems()
                self.assertTrue(any('VOICEFORGE_WORK' in p and 'work folder' in p for p in probs), probs)
        with mock.patch.dict(os.environ, {'VOICEFORGE_WORK': os.path.join(self.tmp, 'work')}):
            self.assertEqual(paths.ansi_scratch_root('sapi4'), os.path.join(self.tmp, 'work', 'sapi4'))

    def test_ansi_exe_stages_a_copy_and_refreshes_it(self):
        src_dir = os.path.join(self.tmp, NON_ANSI, 'tools', 'demo')
        os.makedirs(src_dir)
        src = os.path.join(src_dir, 'demo.exe')
        with open(src, 'wb') as f:
            f.write(b'MZ version one')
        work = os.path.join(self.tmp, 'work')
        with mock.patch.dict(os.environ, {'VOICEFORGE_WORK': work}), \
                mock.patch.object(paths, 'short_path', _no_short_names):
            a = paths.ansi_exe(src, 'demo')
            self.assertTrue(paths.ansi_ok(a), a)
            self.assertEqual(os.path.dirname(os.path.dirname(a)), os.path.join(work, 'tools'))
            self.assertEqual(os.path.basename(a), 'demo.exe')
            with open(a, 'rb') as f:
                self.assertEqual(f.read(), b'MZ version one')
            t0 = os.path.getmtime(a)
            self.assertEqual(paths.ansi_exe(src, 'demo'), a)            # reused, not copied again
            self.assertEqual(os.path.getmtime(a), t0)
            time.sleep(0.02)
            with open(src, 'wb') as f:
                f.write(b'MZ version two!')
            b = paths.ansi_exe(src, 'demo')
            self.assertNotEqual(a, b)
            with open(b, 'rb') as f:
                self.assertEqual(f.read(), b'MZ version two!')
            self.assertFalse(os.path.exists(os.path.dirname(a)), 'the old staged version is removed')
            # an ANSI path is returned as is
            plain = os.path.join(self.tmp, 'plain.exe')
            shutil.copy2(src, plain)
            self.assertEqual(paths.ansi_exe(plain, 'plain'), plain)

    def test_ansi_exe_without_any_ansi_folder_returns_the_original(self):
        src_dir = os.path.join(self.tmp, NON_ANSI)
        os.makedirs(src_dir)
        src = os.path.join(src_dir, 'demo.exe')
        with open(src, 'wb') as f:
            f.write(b'MZ')
        with mock.patch.dict(os.environ, {'VOICEFORGE_WORK': os.path.join(src_dir, 'work')}), \
                mock.patch.object(paths, 'short_path', _no_short_names), \
                mock.patch.object(paths.tempfile, 'gettempdir', return_value=os.path.join(src_dir, 'temp')), \
                self.assertLogs('voiceforge.paths', 'WARNING'):
            self.assertEqual(paths.ansi_exe(src, 'demo'), src)

    def test_tool_exe_stages_sapi4render_from_a_non_ansi_folder(self):
        """Regression: sapi4render started from a non-ANSI folder crashed (0xC00000FD) whenever an
        engine loaded; tool_exe now hands out an ANSI copy (other tools keep their own path)."""
        tools = os.path.join(self.tmp, NON_ANSI, 'tools')
        for name in ('sapi4render', 'vfharness'):
            os.makedirs(os.path.join(tools, name))
            with open(os.path.join(tools, name, name + '.exe'), 'wb') as f:
                f.write(b'MZ ' + name.encode())
        work = os.path.join(self.tmp, 'work')
        with mock.patch.object(paths, 'TOOLS_DIR', tools), mock.patch.dict(os.environ, {'VOICEFORGE_WORK': work}), \
                mock.patch.object(paths, 'short_path', _no_short_names):
            exe = paths.tool_exe('sapi4render', build=False)
            self.assertTrue(paths.ansi_ok(exe), exe)
            self.assertTrue(exe.startswith(os.path.join(work, 'tools')), exe)
            self.assertEqual(paths.tool_exe('vfharness', build=False), os.path.join(tools, 'vfharness', 'vfharness.exe'))
            self.assertEqual(paths.ansi_path_problems(), [])


class TestWorkDir(unittest.TestCase):
    """Regression: VOICEFORGE_WORK naming an existing file raised a bare FileExistsError from
    os.makedirs; now a VoiceForgeError that names the folder and says what to do."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='vf_workdir_')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.file = os.path.join(self.tmp, 'a_file.txt')
        with open(self.file, 'w') as f:
            f.write('not a folder')

    def test_creates_the_folder(self):
        d = os.path.join(self.tmp, 'work', 'nested')
        with mock.patch.dict(os.environ, {'VOICEFORGE_WORK': d}):
            self.assertEqual(paths.work_dir(), d)
            self.assertTrue(os.path.isdir(d))
            self.assertEqual(paths.work_dir(), d)                     # an existing folder is fine

    def test_a_file_is_a_clear_error(self):
        from voiceforge.errors import VoiceForgeError
        with mock.patch.dict(os.environ, {'VOICEFORGE_WORK': self.file}):
            with self.assertRaises(VoiceForgeError) as cm:
                paths.work_dir()
        e = cm.exception
        self.assertIsInstance(e, paths.WorkDirError)
        self.assertNotIsInstance(e, FileExistsError)
        msg = str(e)
        self.assertIn(self.file, msg)
        self.assertIn('is a file, not a folder', msg)
        self.assertIn('VOICEFORGE_WORK', msg)
        self.assertIn('--work-dir', msg)
        self.assertNotIn('Errno', msg)
        # still an OSError with the folder and a short reason, for code that guards work_dir() that way
        self.assertIsInstance(e, OSError)
        self.assertEqual(e.filename, self.file)
        self.assertTrue(e.strerror)
        with mock.patch.dict(os.environ, {'VOICEFORGE_WORK': self.file}):
            try:
                paths.work_dir()
            except OSError as caught:
                self.assertIs(type(caught), paths.WorkDirError)
            else:
                self.fail('no error')

    def test_an_uncreatable_folder_is_a_clear_error(self):
        from voiceforge.errors import VoiceForgeError
        below_a_file = os.path.join(self.file, 'work')
        with mock.patch.dict(os.environ, {'VOICEFORGE_WORK': below_a_file}):
            with self.assertRaises(VoiceForgeError) as cm:
                paths.work_dir()
        msg = str(cm.exception)
        self.assertTrue(msg.startswith('cannot create the work folder %s (VOICEFORGE_WORK): ' % below_a_file), msg)
        self.assertIn('a folder you can write to', msg)
        self.assertIsNotNone(cm.exception.__cause__, 'the OS error is kept as the cause')
        self.assertEqual(cm.exception.filename, below_a_file)

    def test_callers_that_catch_oserror_still_cope(self):
        from voiceforge.gui.settings import Settings
        temp = os.path.join(self.tmp, 'temp')
        os.makedirs(temp)
        with mock.patch.dict(os.environ, {'VOICEFORGE_WORK': self.file}), \
                mock.patch.object(paths.tempfile, 'gettempdir', return_value=temp):
            self.assertEqual(paths.ansi_scratch_root('sapi4'), os.path.join(temp, 'VoiceForge', 'sapi4'))
            s = Settings.load()
            self.assertIn(self.file, s.problem)
            self.assertIn('a file of that name exists', s.problem)


if __name__ == '__main__':
    unittest.main()
