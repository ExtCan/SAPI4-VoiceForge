"""Desktop program building blocks: tooltips, plots, audio, theme images, settings, session, the CLI
entry. Tk-dependent tests skip without a display; recording from a real microphone runs only with
VOICEFORGE_TEST_MIC=1."""
import gc
import os
import shutil
import struct
import sys
import tempfile
import tkinter as tk
import unittest
import zlib
from unittest import mock

import numpy as np

from voiceforge import paths


def _have_stock():
    try:
        paths.stock_ms_voice('sam')
        return True
    except (KeyError, FileNotFoundError, OSError):
        return False


class TkCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.root = tk.Tk()
        except tk.TclError as e:
            raise unittest.SkipTest('no display for Tk: %s' % e)
        cls.root.withdraw()

    @classmethod
    def tearDownClass(cls):
        cls.root.destroy()
        cls.root = None          # free the window's Tk objects here, on the Tk thread
        gc.collect()


class TestTooltip(TkCase):
    def test_attach_read_replace(self):
        from voiceforge.gui import tooltip
        from tkinter import ttk
        b = ttk.Button(self.root, text='x')
        self.assertFalse(tooltip.has_tooltip(b))
        tooltip.tip(b, 'First text.')
        self.assertEqual(tooltip.get_tooltip(b), 'First text.')
        tooltip.tip(b, lambda: 'Dynamic')
        self.assertEqual(tooltip.get_tooltip(b), 'Dynamic')
        t = getattr(b, '_vf_tooltip')
        b.pack()
        self.root.deiconify()
        self.root.update()
        t.show()
        self.root.update()
        self.assertIsNotNone(t._win)
        t.hide()
        self.assertIsNone(t._win)
        self.root.withdraw()
        b.destroy()

    def test_wrap(self):
        from voiceforge.gui.tooltip import wrap
        text = wrap('word ' * 40 + '\nsecond paragraph', 60)
        self.assertTrue(all(len(line) <= 60 for line in text.splitlines()))
        self.assertIn('second paragraph', text)

    def test_broken_callable(self):
        from voiceforge.gui import tooltip
        lab = tk.Label(self.root)
        tooltip.tip(lab, lambda: 1 / 0)
        self.assertEqual(tooltip.get_tooltip(lab), '')


class TestParamSlider(TkCase):
    def test_default_wording(self):
        """Regression: defaults other than 0 / 1 ended the tooltip with 'Default 0.60 = default.'."""
        from voiceforge.gui.widgets import ParamSlider, default_text
        self.assertEqual(default_text(0.6, 0.01), 'Default: 0.60.')
        self.assertEqual(default_text(32766, 1), 'Default: 32766.')
        self.assertEqual(default_text(-60, 1), 'Default: -60.')
        self.assertEqual(default_text(1.0, 0.05), 'Default: 1.00 (no change).')
        self.assertEqual(default_text(0, 0.5), 'Default: 0.0 (no change).')
        s = ParamSlider(self.root, 'Tilt', 0.0, 1.0, 0.6, 0.01, '', 'Spectral tilt.')
        self.assertTrue(s.tooltip.endswith('\nDefault: 0.60.'), s.tooltip)
        self.assertNotIn('= default', s.tooltip)
        s2 = ParamSlider(self.root, 'Speed', 0.5, 2.0, 1.0, 0.05, 'x', 'Speaking rate.')
        self.assertTrue(s2.tooltip.endswith('\nDefault: 1.00 (no change).'), s2.tooltip)
        s.destroy()
        s2.destroy()


class TestPlots(TkCase):
    def test_spectrogram_and_photo(self):
        from voiceforge.gui import plots
        sr = 22050
        t = np.arange(sr // 4) / sr
        pcm = (8000 * np.sin(2 * np.pi * 1000 * t)).astype(np.int16)
        rgb = plots.spectrogram_rgb(pcm, sr, 200, 80, dark=True)
        self.assertEqual(rgb.shape, (80, 200, 3))
        self.assertEqual(rgb.dtype, np.uint8)
        # the 1 kHz tone is the brightest row, near 1000 / 11025 of the height from the bottom
        row = int(np.argmax(rgb.astype(int).sum(axis=(1, 2))))
        self.assertLess(abs((80 - row) / 80.0 - 1000 / 11025.0), 0.05)
        img = plots.rgb_photo(rgb, master=self.root)
        self.assertEqual((img.width(), img.height()), (200, 80))
        self.assertEqual(plots.colormap(True).shape, (256, 3))
        cols = plots.waveform_columns(pcm, 50)
        self.assertEqual(cols.shape, (50, 2))
        self.assertTrue(np.all(cols[:, 0] <= cols[:, 1]))

    def test_draw(self):
        from voiceforge.gui import plots
        from voiceforge.gui.theme import PALETTES
        c = tk.Canvas(self.root, width=300, height=100)
        pcm = (np.random.RandomState(1).randn(2000) * 3000).astype(np.int16)
        plots.draw_waveform(c, pcm, 22050, PALETTES['light'], marks=[0, 500, 1000])
        self.assertTrue(c.find_all())
        plots.draw_spectrogram(c, pcm, 22050, PALETTES['dark'], True)
        self.assertTrue(c.find_all())
        track = {'lsf_hz': (np.sort(np.random.RandomState(2).rand(8, 20), axis=1) * 11025).tolist(),
                 'f0_hz': [150.0] * 4 + [0.0] * 4}
        plots.draw_lsf_tracks(c, track, 22050, PALETTES['light'])
        self.assertTrue(c.find_all())
        plots.draw_waveform(c, np.zeros(0, np.int16), 22050, PALETTES['light'])
        plots.draw_lsf_tracks(c, {}, 22050, PALETTES['light'])
        c.destroy()


class TestTheme(TkCase):
    def test_png_and_elements(self):
        from voiceforge.gui import theme
        imgs = theme.element_images(theme.PALETTES['dark'], 1.5)
        for name in ('thumb', 'thumb_active', 'thumb_dis', 'trough', 'check_on', 'check_off', 'radio_on', 'radio_off', 'gap'):
            data = imgs[name]
            self.assertTrue(data.startswith(b'\x89PNG\r\n\x1a\n'), name)
            w, h = struct.unpack('>II', data[16:24])
            self.assertGreater(w, 0)
            self.assertGreater(h, 0)
            ln = struct.unpack('>I', data[8:12])[0]
            self.assertEqual(zlib.crc32(data[12:16 + ln]) & 0xFFFFFFFF, struct.unpack('>I', data[16 + ln:20 + ln])[0])
        tm = theme.ThemeManager(self.root, 'light')
        self.assertEqual(tm.name, 'light')
        tm.toggle()
        self.assertEqual(tm.name, 'dark')
        self.assertEqual(self.root.cget('background'), theme.PALETTES['dark']['bg'])
        tm2 = theme.ThemeManager(self.root, 'dark')            # a second manager on the same root works
        self.assertTrue(tm2.dark)
        self.assertIn(theme.ThemeManager.resolve('auto'), ('light', 'dark'))
        if sys.platform == 'win32':
            self.assertIn(theme.windows_prefers_dark(), (True, False, None))


def idle_settles(root, limit=3000):
    """Run idle work and window events without waiting; True when the queue empties before ``limit``."""
    import _tkinter
    flags = _tkinter.ALL_EVENTS | _tkinter.DONT_WAIT
    for _ in range(limit):
        if not root.tk.dooneevent(flags):
            return True
    return False


class TestTextPanel(TkCase):
    def test_horizontal_bar_does_not_toggle_forever(self):
        """Regression (round-3 review): in a box of fixed height the auto-hiding horizontal bar pushed the
        one long line out of view, hid itself, brought the line back and showed itself again, forever; the
        window then hung in update_idletasks() when it was closed."""
        from voiceforge.gui import theme
        from voiceforge.gui.widgets import TextPanel
        from tkinter import ttk

        class FakeApp:
            pass
        app = FakeApp()
        app.theme = theme.ThemeManager(self.root, 'light')
        self.root.deiconify()
        self.root.geometry('420x300+40+40')
        try:
            for lines in range(2, 9):                        # the long line lands on each visible row in turn
                box = ttk.Frame(self.root, width=300, height=150)
                box.grid_propagate(False)
                box.rowconfigure(0, weight=1)
                box.columnconfigure(0, weight=1)
                box.grid(row=0, column=0)
                p = TextPanel(box, app, height=6, mono=True, wrap='none', width=20)
                p.grid(row=0, column=0, sticky='nsew')
                self.root.update_idletasks()
                box.configure(height=p.winfo_reqheight())  # the bar can only appear by squeezing the text
                p.set('\n'.join(['short'] * (lines - 1) + ['x' * 200] + ['short'] * 3))
                self.assertTrue(idle_settles(self.root), 'layout never settles (long line on row %d)' % lines)
                self.assertLessEqual(p.hsb_shown, 1)
                # replacing the text with short lines hides the bar again
                p.set('short\nlines')
                self.assertTrue(idle_settles(self.root))
                self.assertFalse(p.hsb.winfo_manager())
                p.set('y' * 300)
                self.assertTrue(idle_settles(self.root))
                self.assertTrue(p.hsb.winfo_manager())
                box.destroy()
        finally:
            self.root.withdraw()

    def test_quit_idle_is_bounded(self):
        from voiceforge.gui.app import run_idle_bounded
        state = {'run': True}

        def again():
            if state['run']:
                self.root.after_idle(again)                 # idle work that re-schedules itself "forever"
        self.root.after_idle(again)
        n = run_idle_bounded(self.root, limit=500, seconds=5.0)
        self.assertEqual(n, 500)
        state['run'] = False
        run_idle_bounded(self.root)
        self.assertEqual(run_idle_bounded(self.root), 0)    # nothing pending: returns at once


class TestAudio(unittest.TestCase):
    def test_level(self):
        from voiceforge.gui.audio import level_dbfs
        self.assertEqual(level_dbfs(np.zeros(10, np.int16)), float('-inf'))
        self.assertAlmostEqual(level_dbfs(np.array([16384], np.int16)), -6.02, places=1)

    def test_player_muted(self):
        from voiceforge.gui import audio
        p = audio.Player()
        p.muted = True
        try:
            secs = p.play(np.zeros(11025, np.int16), 22050)
            self.assertAlmostEqual(secs, 0.5)
            self.assertTrue(os.path.isfile(p.last_path))
            self.assertTrue(p.is_playing())
            p.stop()
            self.assertFalse(p.is_playing())
            with self.assertRaises(audio.AudioError):
                p.play(np.zeros(0, np.int16), 22050)
            p.play(np.zeros(100, np.float32), 8000)       # float input is converted
        finally:
            p.close()

    def test_recorder_without_device(self):
        from voiceforge.gui import audio
        if sys.platform != 'win32':
            with self.assertRaises(audio.AudioError):
                audio.Recorder().start()
            self.assertEqual(audio.input_devices(), [])
            return

        class FakeWinmm:
            def waveInGetNumDevs(self):
                return 0
        with mock.patch.object(audio, '_winmm', return_value=FakeWinmm()):
            with self.assertRaises(audio.AudioError) as cm:
                audio.Recorder().start()
            self.assertIn('no microphone', str(cm.exception))
            self.assertEqual(audio.input_devices(), [])
            self.assertFalse(audio.recording_available())

    @unittest.skipUnless(os.environ.get('VOICEFORGE_TEST_MIC') == '1', 'set VOICEFORGE_TEST_MIC=1 to record')
    def test_recorder_real_device(self):
        import time
        from voiceforge.gui import audio
        r = audio.Recorder()
        r.start()
        time.sleep(0.4)
        pcm = r.stop()
        self.assertGreater(len(pcm), 0.2 * r.rate)
        self.assertEqual(pcm.dtype, np.int16)


class TestSettingsSession(unittest.TestCase):
    def test_settings(self):
        from voiceforge.gui.settings import Settings
        d = tempfile.mkdtemp(prefix='vf_set_')
        try:
            p = os.path.join(d, 's.json')
            s = Settings.load(p)
            self.assertEqual(s.theme, 'auto')
            self.assertTrue(s.wavesynth_autoplay)
            s.theme = 'dark'
            s.wavesynth_autoplay = False
            f = os.path.join(d, 'a.vce')
            open(f, 'wb').close()
            s.add_recent(f, 'A', 'vce')
            s.add_recent(f, 'A2', 'vce')
            s.save()
            s2 = Settings.load(p)
            self.assertEqual(s2.theme, 'dark')
            self.assertFalse(s2.wavesynth_autoplay)
            self.assertEqual([r['name'] for r in s2.existing_recent()], ['A2'])
            with open(p, 'w') as fh:
                fh.write('{broken')
            self.assertEqual(Settings.load(p).theme, 'auto')
        finally:
            shutil.rmtree(d, ignore_errors=True)

    @unittest.skipUnless(_have_stock(), 'pack not available')
    def test_session(self):
        from voiceforge.gui.session import Session
        s = Session()
        events = []
        s.subscribe(events.append)
        self.assertEqual([r for _, r in s.choices()], ['stock:sam', 'stock:mary', 'stock:mike'])
        e = s.open('sam')
        self.assertIn('current', events)
        self.assertIs(s.open('sam'), e)                     # an unmodified stock voice is reused
        self.assertEqual(e.display(), 'Sam (stock)')
        self.assertNotIn('stock:sam', [r for _, r in s.choices()])
        notes = s.own_guid(e)
        self.assertTrue(notes)
        self.assertEqual(e.voice.name, 'Sam Custom')
        self.assertTrue(e.modified)
        self.assertEqual(s.unsaved(), [e])
        self.assertIsNot(s.open('sam'), e)                  # a fresh stock copy
        self.assertEqual(s.stock_voice('sam').name, 'Sam')  # the cached stock voice is untouched
        s.close(e.id)
        self.assertNotIn(e.id, s.entries)


class TestCliEntry(unittest.TestCase):
    def test_gui_command_parses(self):
        from voiceforge import cli
        p = cli.build_parser()
        a = p.parse_args(['gui', '--page', 'designer', '--theme', 'dark', 'x.vce'])
        self.assertEqual(a.func, cli.cmd_gui)
        self.assertEqual(a.page, 'designer')
        self.assertEqual(a.paths, ['x.vce'])
        from voiceforge.gui import build_arg_parser
        self.assertEqual(build_arg_parser().parse_args(['--theme', 'light']).theme, 'light')
        # (the FL Studio plugin's Manual button)
        self.assertEqual(p.parse_args(['gui', '--page', 'manual', '--manual', 'fl-studio-singer']).manual,
                         'fl-studio-singer')

    def test_page_help_lists_every_page(self):
        """Round-3 review: --page help and the module docstring listed only the round-2 pages."""
        import voiceforge.gui as G
        from voiceforge.gui.pages import PAGES
        self.assertEqual(list(G.PAGE_KEYS), [s.key for s in PAGES])
        text = G.build_arg_parser().format_help()
        for k in G.PAGE_KEYS:
            self.assertIn(k, text)
        for title in ('Effects & Fantasia X', 'Wave Synth', 'Sing', 'Speech editor', 'Morph', 'Dictionary'):
            self.assertIn(title, G.__doc__)

    def test_pages_import(self):
        from voiceforge.gui.pages import PAGE_MODULES, page_classes
        classes = page_classes()
        self.assertEqual(len(classes), len(PAGE_MODULES))          # 16 pages since round 4 (Wave Synth)
        for c in classes:
            self.assertTrue(c.nav_tip, c.__name__)
            self.assertFalse(c.__name__.startswith('Broken'), c.__name__)


def tearDownModule():
    """Wait for the job threads and free what is left of the windows here, on the Tk thread (a worker thread
    must never free a Tk object: tests/test_gui_threads.py)."""
    from voiceforge.gui import worker
    worker.wait_for_workers(60)
    gc.collect()


if __name__ == '__main__':
    unittest.main()
