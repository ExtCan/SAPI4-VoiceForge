"""Desktop program building blocks: tooltips, plots, audio, theme images, settings, session, the CLI
entry. Tk-dependent tests skip without a display; recording from a real microphone runs only with
VOICEFORGE_TEST_MIC=1."""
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
        for name in ('thumb', 'thumb_active', 'trough', 'check_on', 'check_off', 'radio_on', 'radio_off', 'gap'):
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
            s.theme = 'dark'
            f = os.path.join(d, 'a.vce')
            open(f, 'wb').close()
            s.add_recent(f, 'A', 'vce')
            s.add_recent(f, 'A2', 'vce')
            s.save()
            s2 = Settings.load(p)
            self.assertEqual(s2.theme, 'dark')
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

    def test_pages_import(self):
        from voiceforge.gui.pages import PAGE_MODULES, page_classes
        classes = page_classes()
        self.assertEqual(len(classes), len(PAGE_MODULES))          # 15 pages since round 3
        for c in classes:
            self.assertTrue(c.nav_tip, c.__name__)
            self.assertFalse(c.__name__.startswith('Broken'), c.__name__)


if __name__ == '__main__':
    unittest.main()
