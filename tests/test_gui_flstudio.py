"""The FL Studio singer page of the desktop program (round 4, item 6).

The helper tests need no display: where the plugin and its installed copy are, the ini the installed copy reads,
what the page says for each way it can stand, the version of a DLL, and a tune sung through the plugin's singer
(the Wave Synth; Microsoft Sam reads its words, so it skips without him). The page tests build the whole program
(withdrawn window, dialogs answered automatically, jobs run synchronously) and drive the page: the status of a
plugin laid out in temporary folders, Install / Uninstall (you run the script and the page follows it; or, as
administrator, VoiceForge runs it: ``run_script`` stubbed, nothing is ever installed), Copy run command (the
clipboard stubbed), the log and folder buttons, and singing (``sing_song`` stubbed, except once): the result,
the play buttons, Save WAVs and Sing each change.
"""
import gc
import os
import shutil
import tempfile
import time
import tkinter as tk
import unittest
from unittest import mock

import numpy as np

from voiceforge.gui.pages import flstudio as F

from tests import needs_frontend_data, needs_stock_voices
from tests.test_gui_wavesynth import missing_tooltips

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORDS = 'old ma-chines can sing a-gain'


def lay_out(base, built=True, installed=None, ini=None):
    """A VoiceForge folder and a VST3 folder in ``base``: the plugin built (DLL bytes b'built'), installed with
    the given bytes (None: not installed) and the given ini text (None: no ini)."""
    root = os.path.join(base, 'VoiceForge')
    vst3 = os.path.join(base, 'VST3')
    p = F.plugin_paths(root=root, vst3=vst3)
    os.makedirs(p['folder'], exist_ok=True)
    os.makedirs(vst3, exist_ok=True)
    for name in ('install.cmd', 'uninstall.cmd'):
        with open(p[name.split('.')[0]], 'w') as f:
            f.write('@echo off\n')
    if built:
        os.makedirs(os.path.dirname(p['dll']), exist_ok=True)
        with open(p['dll'], 'wb') as f:
            f.write(b'built')
    if installed is not None:
        os.makedirs(os.path.dirname(p['installed_dll']), exist_ok=True)
        with open(p['installed_dll'], 'wb') as f:
            f.write(installed)
        if ini is not None:
            os.makedirs(os.path.dirname(p['ini']), exist_ok=True)
            with open(p['ini'], 'wb') as f:
                f.write(ini if isinstance(ini, bytes) else ini.encode('utf-8'))
    return p


def fake_result(passes=2, shift=-12):
    rate = 8000
    return {'passes': [np.full(rate, 0.1 * (k + 1), np.float32) for k in range(passes)],
            'stats': [{'windows': 9, 'phrases_used': 0, 'late': 1}] +
                     [{'windows': 0, 'phrases_used': 2, 'late': 0} for _ in range(passes - 1)],
            'rate': rate, 'latency': 0.75, 'shift': shift, 'range': 'G#1 to D#4', 'problems': [], 'tempo': 100.0}


# =============================================================================================
# helpers (no display)
# =============================================================================================
class TestHelpers(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='vf_flstudio_')
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_ini(self):
        path = os.path.join(self.tmp, 'a.ini')
        cases = [
            ('\ufeff; written by install.cmd\n[voiceforge]\nfolder=D:\\VF \u00e9 & x\n', 'D:\\VF \u00e9 & x', 'utf-8'),
            ('[other]\nfolder=no\n[VoiceForge]\n# a comment\n  Folder = C:\\VF  \n', 'C:\\VF', 'utf-8'),
            ('[voiceforge]\r\nfolder=C:\\Stimme \u00fc\r\n', 'C:\\Stimme \u00fc', 'utf-16'),   # (with its BOM)
            ('\ufeff[voiceforge]\r\nfolder=C:\\x\r\n', 'C:\\x', 'utf-16-le'),
            ('[voiceforge]\nfolder=\n', None, 'utf-8'),
            ('[other]\nfolder=C:\\x\n', None, 'utf-8'),
        ]
        for text, want, enc in cases:
            with open(path, 'wb') as f:
                f.write(text.encode(enc))
            self.assertEqual(F.read_ini_folder(path), want, text)
        self.assertIsNone(F.read_ini_folder(os.path.join(self.tmp, 'none.ini')))

    def test_status(self):
        def status(**kw):
            base = tempfile.mkdtemp(dir=self.tmp)
            p = lay_out(base, **kw)
            st = F.plugin_status(p)
            return st, F.status_text(st, p), p
        st, (text, how), p = status(built=False)
        self.assertEqual((st['built'], st['installed'], how), (False, False, 'build'))
        self.assertIn('build.cmd', text)
        st, (text, how), p = status()
        self.assertEqual((st['built'], st['installed'], how), (True, False, 'install'))
        self.assertIn('not installed', text)
        here = '[voiceforge]\nfolder=%s\n'
        st, (text, how), p = status(installed=b'built', ini=here % os.path.join(self.tmp, 'x'))
        self.assertTrue(st['installed'] and st['same'] and not st['folder_here'])
        self.assertEqual(how, 'install')
        self.assertIn('starts the VoiceForge in %s' % os.path.join(self.tmp, 'x'), text)
        base = tempfile.mkdtemp(dir=self.tmp)
        root = os.path.join(base, 'VoiceForge')
        p = lay_out(base, installed=b'built', ini=here % (root + '\\'))
        st = F.plugin_status(p)
        self.assertEqual(F.status_text(st, p)[1], 'ready')
        self.assertTrue(st['folder_here'])
        self.assertIn('ready for FL Studio', F.status_text(st, p)[0])
        p = lay_out(tempfile.mkdtemp(dir=self.tmp), installed=b'older')
        st = F.plugin_status(p)
        self.assertEqual(F.status_text(st, p)[1], 'install')
        self.assertIn('does not know where VoiceForge is', F.status_text(st, p)[0])
        base = tempfile.mkdtemp(dir=self.tmp)
        p = lay_out(base, installed=b'older', ini=here % os.path.join(base, 'VoiceForge'))
        st = F.plugin_status(p)
        self.assertFalse(st['same'])
        self.assertIn('older or other build', F.status_text(st, p)[0])

    @unittest.skipUnless(os.name == 'nt', 'Windows')
    def test_run_script(self):
        script = os.path.join(self.tmp, 'a (b) & c.cmd')
        with open(script, 'w') as f:
            f.write('@echo off\r\necho ran with %1\r\nexit /b 3\r\n')
        self.assertEqual(F.run_script(script), (3, 'ran with /q'))
        self.assertEqual(F.run_command(script), '"%s"' % script)

    def test_paths(self):
        p = F.plugin_paths()
        self.assertTrue(p['dll'].endswith(os.path.join('tools', 'singer', 'VoiceForge Singer.vst3', 'Contents',
                                                       'x86_64-win', 'VoiceForge Singer.vst3')))
        self.assertTrue(os.path.isfile(p['install']) and os.path.isfile(p['uninstall']))
        self.assertTrue(p['vst3'].endswith('VST3'))
        with mock.patch.dict(os.environ, {'VOICEFORGE_SINGER_LOG': os.path.join(self.tmp, 'x.log')}):
            self.assertEqual(F.singer_log_path(), os.path.join(self.tmp, 'x.log'))

    @unittest.skipUnless(os.name == 'nt', 'Windows')
    def test_dll_version(self):
        dll = F.plugin_paths()['dll']
        if os.path.isfile(dll):
            with open(os.path.join(ROOT, 'tools', 'singer', 'ids.h'), encoding='utf-8') as f:
                import re
                want = re.search(r'#define VFS_VERSION "([\d.]+)"', f.read()).group(1)
            self.assertEqual(F.dll_version(dll), want)
        p = os.path.join(self.tmp, 'not.dll')
        with open(p, 'wb') as f:
            f.write(b'MZ not really')
        self.assertIsNone(F.dll_version(p))
        self.assertIsNone(F.dll_version(os.path.join(self.tmp, 'missing.dll')))

    def test_result_text(self):
        t = F.result_text(fake_result(3), 'Wave Synth: Classic')
        self.assertIn('Moved 1 octave down to fit Wave Synth: Classic (G#1 to D#4).', t)
        self.assertIn('1st time: note by note (9 windows), 1 note late.', t)
        self.assertIn('2nd time: from 2 learned phrases, no note late.', t)
        self.assertIn('3rd time:', t)
        t = F.result_text(dict(fake_result(1), shift=0), 'Sam')
        self.assertIn('Sam sings best from G#1 to D#4.', t)
        self.assertIn('Lookahead 0.75 s.', t)

    def test_tunes(self):
        tunes = F.tune_choices()
        self.assertIn(F.DEFAULT_TUNE, [n for _, n in tunes])
        self.assertTrue(all(l for l, _ in tunes))

    @needs_frontend_data
    @needs_stock_voices
    def test_sing_a_tune(self):
        """Through the plugin's singer, as an export: the first time note by note, the second from the learned
        phrases, every note sung."""
        res = F.sing_song(F.DEFAULT_TUNE, WORDS, 'wavesynth:Classic', 'auto', passes=2, offline=True)
        self.assertEqual(len(res['passes']), 2)
        self.assertEqual(res['shift'] % 12, 0)
        self.assertRegex(res['range'], r'^[A-G]#?-?\d to [A-G]#?-?\d$')
        self.assertGreater(res['stats'][0]['windows'], 0)
        self.assertGreater(res['stats'][1]['phrases_used'], 0)
        self.assertEqual([s['late'] for s in res['stats']], [0, 0])
        for a in res['passes']:
            self.assertGreater(float(np.abs(a).max()), 0.05)
            self.assertLess(float(np.abs(a).max()), 1.0)


# =============================================================================================
# the page
# =============================================================================================
class TestPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='vf_gui_flstudio_')
        cls._old_work = os.environ.get('VOICEFORGE_WORK')
        os.environ['VOICEFORGE_WORK'] = os.path.join(cls.tmp, 'work')
        # (listing the TruVoice / TTS3000 voices would start their helpers)
        cls._engines = mock.patch('voiceforge.singer.voices._engine_voices', return_value={})
        cls._engines.start()
        try:
            cls.root = tk.Tk()
        except tk.TclError as e:
            cls._engines.stop()
            raise unittest.SkipTest('no display for Tk: %s' % e)
        cls.root.withdraw()
        from voiceforge.gui.app import VoiceForgeApp
        from voiceforge.gui.settings import Settings
        cls.app = VoiceForgeApp(cls.root, theme='light', settings=Settings(path=os.path.join(cls.tmp, 's.json')),
                                probe=False, testing=True, synchronous_jobs=True)
        cls.page = cls.app.show_page('flstudio')
        cls.app.jobs.wait(120, pump=cls.root.update)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.app.quit(force=True)
        except Exception:
            pass
        try:
            cls.root.destroy()
        except tk.TclError:
            pass
        cls._engines.stop()
        if cls._old_work is None:
            os.environ.pop('VOICEFORGE_WORK', None)
        else:
            os.environ['VOICEFORGE_WORK'] = cls._old_work
        shutil.rmtree(cls.tmp, ignore_errors=True)
        cls.app = cls.root = cls.page = None
        gc.collect()

    def setUp(self):
        self.app.errors.clear()
        self.app.messages.clear()
        self.app.auto_answers.clear()
        p = self.page
        p.result = p.result_key = None
        p.each_var.set(False)
        p.tune_var.set(next(l for l, n in p.tunes if n == F.DEFAULT_TUNE))
        p.lyrics_var.set(F.DEFAULT_LYRICS)
        p.fit_var.set(True)
        p.transpose_var.set(0)
        p.passes_var.set(2)
        p.export_var.set(False)
        p.lookahead_var.set('Auto')
        p._show_result()
        p.paths = F.plugin_paths()
        p.refresh_status()

    def pump(self):
        self.root.update()
        self.app.jobs.wait(120, pump=self.root.update)

    def capture_play(self):
        played = []
        patch = mock.patch.object(self.app, 'play', side_effect=lambda pcm, rate: played.append((np.array(pcm), rate)))
        patch.start()
        self.addCleanup(patch.stop)
        return played

    def use_layout(self, **kw):
        p = lay_out(tempfile.mkdtemp(dir=self.tmp), **kw)
        self.page.paths = p
        self.page.refresh_status()
        return p

    # ------------------------------------------------------------------ the plugin
    def test_tooltips_and_voices(self):
        self.pump()
        self.assertEqual(missing_tooltips(self.page), [])
        keys = [k for _, k in self.page._voices]
        self.assertIn('wavesynth:Classic', keys)
        self.assertEqual(self.page.voice_key, 'wavesynth:Classic')
        self.assertEqual(self.app.errors, [])

    def test_status_and_buttons(self):
        page = self.page
        self.use_layout(built=False)
        self.assertIn('build.cmd', page.status_label.cget('text'))
        self.assertTrue(page.install_btn.instate(['disabled']))
        self.assertTrue(page.uninstall_btn.instate(['disabled']))
        self.use_layout()
        self.assertFalse(page.install_btn.instate(['disabled']))
        self.assertTrue(page.uninstall_btn.instate(['disabled']))
        self.assertEqual(page.install_btn.cget('text'), 'Install in FL Studio…')
        self.use_layout(installed=b'older', ini='[voiceforge]\nfolder=C:\\Elsewhere\n')
        self.assertFalse(page.uninstall_btn.instate(['disabled']))
        self.assertEqual(page.install_btn.cget('text'), 'Install again…')
        self.assertIn('C:\\Elsewhere', page.status_label.cget('text'))

    def installed_by_hand(self, p):
        """What install.cmd does: the plugin in the VST3 folder, knowing this VoiceForge."""
        os.makedirs(os.path.dirname(p['installed_dll']), exist_ok=True)
        shutil.copy(p['dll'], p['installed_dll'])
        os.makedirs(os.path.dirname(p['ini']), exist_ok=True)
        with open(p['ini'], 'w', encoding='utf-8') as f:
            f.write('[voiceforge]\nfolder=%s\n' % p['root'])

    def test_install_yourself(self):
        """VoiceForge does not run as administrator: it shows the script, and the page follows the install."""
        page = self.page
        p = self.use_layout()
        with mock.patch('voiceforge.install.is_elevated', return_value=False), \
                mock.patch.object(F, 'run_script') as run:
            page.install()
        run.assert_not_called()
        title, text = self.app.messages[-2]
        self.assertEqual(title, 'Install VoiceForge Singer')
        self.assertIn('right-click install.cmd and choose Run as administrator', text)
        self.assertEqual(self.app.messages[-1], ('select', p['install']))
        self.assertIsNotNone(page._watching)
        page._watch_tick()                                  # nothing happened yet: still watching
        self.assertIsNotNone(page._watching)
        self.installed_by_hand(p)                           # you ran it
        page._watch_tick()
        self.assertIsNone(page._watching)
        self.assertIn('ready for FL Studio', page.status_label.cget('text'))
        self.assertEqual(self.app.status_var.get(), 'VoiceForge Singer is installed.')
        # watching ends after a while, too
        page._watch(time.monotonic() - 1, True)
        page._watch_tick()
        self.assertIsNone(page._watching)
        self.assertEqual(self.app.errors, [])

    def test_install_as_administrator(self):
        """VoiceForge runs as administrator: it runs the script itself, after asking."""
        page = self.page
        p = self.use_layout()

        def fake(script):
            self.installed_by_hand(p)
            return 0, 'installed'
        with mock.patch('voiceforge.install.is_elevated', return_value=True):
            with mock.patch.object(F, 'run_script', side_effect=fake) as run:
                self.app.auto_answers['yes_no'] = False
                page.install()
                self.pump()
                run.assert_not_called()                     # said no: nothing runs
                self.app.auto_answers['yes_no'] = True
                page.install()
                self.pump()
            run.assert_called_once_with(p['install'])
            self.assertIn('ready for FL Studio', page.status_label.cget('text'))
            self.assertEqual(page.state_how, 'ready')
            with mock.patch.object(F, 'run_script', return_value=(3, 'Access is denied.')) as run:
                page.uninstall()
                self.pump()
            run.assert_called_once_with(p['uninstall'])
        self.assertEqual(len(self.app.errors), 1)
        self.assertIn('install.cmd ended with 3'.replace('install', 'uninstall'), self.app.errors[0]['message'])
        self.assertIn('Access is denied.', self.app.errors[0]['details'])

    def test_install_without_a_plugin(self):
        self.use_layout(built=False)
        with mock.patch.object(F, 'run_script') as run:
            self.page.install()
            self.pump()
        run.assert_not_called()
        self.assertIn('no plugin to install', self.app.errors[0]['message'])

    def test_copy_command(self):
        page = self.page
        got = []
        with mock.patch.object(page, 'clipboard_clear'), \
                mock.patch.object(page, 'clipboard_append', side_effect=got.append):
            page.copy_command()
        self.assertEqual(got, ['"%s"' % page.paths['install']])

    def test_log_and_folder(self):
        log = os.path.join(self.tmp, 'singer.log')
        with mock.patch.dict(os.environ, {'VOICEFORGE_SINGER_LOG': log}):
            if os.path.exists(log):
                os.remove(log)
            self.page.open_log()
            self.assertEqual(self.app.messages[-1][0], 'No log yet')
            with open(log, 'w') as f:
                f.write('x')
            self.page.open_log()
            self.assertEqual(self.app.messages[-1], ('open', log))
        self.page.open_folder()
        self.assertEqual(self.app.messages[-1], ('open', self.page.paths['folder']))

    # ------------------------------------------------------------------ hearing it
    def test_sing_play_and_save(self):
        page = self.page
        played = self.capture_play()
        with mock.patch.object(F, 'sing_song', return_value=fake_result(2)) as sing:
            page.lyrics_var.set(WORDS)
            page.sing()
            self.pump()
        args = sing.call_args[0]
        self.assertEqual(args[:4], (F.DEFAULT_TUNE, WORDS, 'wavesynth:Classic', 'auto'))
        self.assertEqual(args[4:], (2, False, 'auto'))
        self.assertIn('1st time: note by note', page.result_label.cget('text'))
        # every time through, one after the other, with a short gap
        self.assertEqual(len(played), 1)
        pcm, rate = played[0]
        self.assertEqual(rate, 8000)
        self.assertEqual(len(pcm), 2 * 8000 + int(F.GAP_S * 8000))
        self.assertEqual([b.cget('text') for b in page._play_buttons], ['▶ 1st time', '▶ 2nd time', '▶ All'])
        page._play_buttons[1].invoke()
        self.assertAlmostEqual(float(played[-1][0][0]), 0.2, places=6)
        # a setting changed: the result says so
        page.passes_var.set(3)
        self.assertIn('settings changed', page.result_label.cget('text'))
        # save
        out = os.path.join(self.tmp, 'song.wav')
        self.app.auto_answers['save_file'] = out
        page.save_wavs()
        for k in (1, 2):
            self.assertTrue(os.path.isfile(os.path.join(self.tmp, 'song-%d.wav' % k)))
        self.assertEqual(self.app.errors, [])

    def test_settings_reach_the_singer(self):
        page = self.page
        self.capture_play()
        page.fit_var.set(False)
        page.transpose_var.set(-5)
        page.export_var.set(True)
        page.lookahead_var.set('1 s')
        self.assertTrue(page.transpose_spin.instate(['!disabled']))
        with mock.patch.object(F, 'sing_song', return_value=fake_result(2, shift=-5)) as sing:
            page.sing()
            self.pump()
        self.assertEqual(sing.call_args[0][3:], (-5, 2, True, 1.0))
        self.assertIn('Moved 5 semitones down', page.result_label.cget('text'))
        page.fit_var.set(True)
        self.assertTrue(page.transpose_spin.instate(['disabled']))
        page.export_var.set(False)
        page.lookahead_var.set('Auto')
        page.lyrics_var.set('')
        page.sing()
        self.assertIn('Type some words', self.app.errors[-1]['message'])

    def test_sing_each_change(self):
        """Every change is heard: a moment after a setting changes, the tune is sung again and played."""
        page = self.page
        played = self.capture_play()
        page.each_var.set(True)
        with mock.patch.object(F, 'sing_song', side_effect=lambda *a, **k: fake_result(int(a[4]))) as sing:
            page.lyrics_var.set(WORDS)
            self.assertEqual(sing.call_count, 0)              # nothing sung yet: a change does not start it
            page.sing()
            self.pump()
            self.assertEqual(sing.call_count, 1)
            page.passes_var.set(3)
            t0 = time.time()
            while sing.call_count < 2 and time.time() - t0 < 10:
                self.root.update()
                time.sleep(0.01)
            self.pump()
        self.assertEqual(sing.call_count, 2)
        self.assertEqual(sing.call_args[0][4], 3)
        self.assertEqual(len(played), 2)
        self.assertEqual(len(page._play_buttons), 4)
        self.assertNotIn('settings changed', page.result_label.cget('text'))

    def test_a_change_while_it_sings(self):
        """While a song is being sung, a change leaves "Singing…" on the page."""
        page = self.page
        page.result = None
        page.result_label.configure(text='Singing…')
        page._job = object()
        try:
            page.lyrics_var.set('la la la')
            page._changed()
            self.assertEqual(page.result_label.cget('text'), 'Singing…')
        finally:
            page._job = None
        page._changed()
        self.assertEqual(page.result_label.cget('text'), 'Not sung yet.')


if __name__ == '__main__':
    unittest.main()
