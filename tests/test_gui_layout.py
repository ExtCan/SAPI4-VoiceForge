"""Layout, keyboard and robustness checks of the desktop program (regressions of the UX review).

The layout tests show the real window (fully transparent, so nothing flashes on screen) at the
program's minimum size, at 100 % and at 150 % text size (``tk scaling`` 2.0), and check every page:
no control narrower than it asks for, nothing squeezed out of view, every slider track usable, and
no sideways scrolling needed at the minimum size. Skips when Tk cannot open a display. Nothing is
installed and the work folder is a temporary one.
"""
import gc
import os
import shutil
import tempfile
import tkinter as tk
import unittest
from unittest import mock

from tests import size_window
from voiceforge import paths

INTERACTIVE = {'TButton', 'TEntry', 'TScale', 'TCombobox', 'TCheckbutton', 'TRadiobutton', 'TSpinbox', 'Treeview',
               'Text', 'Listbox', 'TNotebook'}


def walk(widget):
    yield widget
    for c in widget.winfo_children():
        yield from walk(c)


def _have_stock():
    try:
        paths.stock_ms_voice('mary')
        return True
    except (KeyError, FileNotFoundError, OSError):
        return False


class _TmpWork(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='vf_gui_layout_')
        cls._old_work = os.environ.get('VOICEFORGE_WORK')
        os.environ['VOICEFORGE_WORK'] = os.path.join(cls.tmp, 'work')
        # the Dictionary page reads dictionaries kept in the temp folder: it never probes the real VirtualStore
        # for UAC virtualization (round 4, item 9) nor touches the user's dictionaries
        cls._old_lex = os.environ.get('VOICEFORGE_LEXICON_DIR')
        os.environ['VOICEFORGE_LEXICON_DIR'] = os.path.join(cls.tmp, 'lexicons')

    @classmethod
    def tearDownClass(cls):
        if cls._old_work is None:
            os.environ.pop('VOICEFORGE_WORK', None)
        else:
            os.environ['VOICEFORGE_WORK'] = cls._old_work
        if cls._old_lex is None:
            os.environ.pop('VOICEFORGE_LEXICON_DIR', None)
        else:
            os.environ['VOICEFORGE_LEXICON_DIR'] = cls._old_lex
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def make_app(self, scaling=None, visible=False):
        try:
            root = tk.Tk()
        except tk.TclError as e:
            self.skipTest('no display for Tk: %s' % e)
        if scaling:
            root.tk.call('tk', 'scaling', scaling)
        if visible:
            try:
                root.attributes('-alpha', 0.0)                 # mapped, so geometry is real, but invisible
            except tk.TclError:
                pass
        else:
            root.withdraw()
        from voiceforge.gui.app import VoiceForgeApp
        from voiceforge.gui.settings import Settings
        app = VoiceForgeApp(root, theme='light', settings=Settings(path=os.path.join(self.tmp, 's.json')),
                            probe=False, testing=True, synchronous_jobs=True)
        self.addCleanup(gc.collect)                     # runs last: the closed window is freed on this thread
        self.addCleanup(self._close, app)
        return app

    @staticmethod
    def _close(app):
        try:
            app.quit(force=True)
        except Exception:
            pass

    @staticmethod
    def pump(app, n=3):
        for _ in range(n):
            app.root.update()
        app.jobs.wait(120, pump=app.root.update)
        app.root.update()


# =============================================================================================
# layout
# =============================================================================================
class TestLayout(_TmpWork):
    def check_pages(self, scaling):
        from voiceforge.gui.app import MIN_SIZE, ui_scale
        from voiceforge.gui.widgets import ParamSlider
        app = self.make_app(scaling=scaling, visible=True)
        s = ui_scale(app.root)
        if scaling:
            self.assertAlmostEqual(s, scaling * 72 / 96.0, places=2)
        w, h = int(round(MIN_SIZE[0] * s)), int(round(MIN_SIZE[1] * s))
        size_window(self, app.root, w, h)
        problems = []
        for key in app.page_order:
            page = app.show_page(key)
            self.pump(app)
            vp = page.viewport
            inner_w, view_w = vp.inner.winfo_reqwidth(), vp.canvas.winfo_width()
            if inner_w > view_w + 1:
                problems.append('%s: needs %d px of width, has %d (sideways scrolling)' % (key, inner_w, view_w))
            for wdg in walk(page):
                cls = wdg.winfo_class()
                if cls not in INTERACTIVE:
                    continue
                mgr = wdg.winfo_manager()
                if not wdg.winfo_viewable():
                    if mgr in ('pack', 'grid') and wdg.master.winfo_viewable():
                        problems.append('%s: %s %s squeezed out of view' % (key, cls, wdg))
                    continue
                if wdg.winfo_width() < wdg.winfo_reqwidth() - 2:
                    problems.append('%s: %s %s is %d px wide, needs %d' % (key, cls, wdg, wdg.winfo_width(),
                                                                         wdg.winfo_reqwidth()))
            for wdg in walk(page):
                if isinstance(wdg, ParamSlider) and wdg.winfo_viewable():
                    if wdg.scale.winfo_width() < ParamSlider.min_track(wdg) - 2:
                        problems.append('%s: slider %r track only %d px' % (key, wdg.label.cget('text'),
                                                                           wdg.scale.winfo_width()))
        self.assertEqual(problems, [], '\n'.join(problems))
        return app

    def test_every_page_at_minimum_size(self):
        self.check_pages(None)

    def test_every_page_at_150_percent(self):
        self.check_pages(2.0)

    def test_navigation_fits_the_smallest_window(self):
        """Sixteen pages in five groups: every navigation entry and the light/dark button stay visible, at their
        full height, at the minimum window size, at 100 % and at 150 % text size."""
        from voiceforge.gui.app import MIN_SIZE, ui_scale
        for scaling in (None, 2.0):
            app = self.make_app(scaling=scaling, visible=True)
            s = ui_scale(app.root)
            size_window(self, app.root, int(round(MIN_SIZE[0] * s)), int(round(MIN_SIZE[1] * s)))
            self.pump(app)
            bottom = app.sidebar.winfo_rooty() + app.sidebar.winfo_height()
            for key, b in app.nav_buttons.items():
                self.assertTrue(b.winfo_viewable(), key)
                self.assertLessEqual(b.winfo_rooty() + b.winfo_height(), bottom, (scaling, key))
            tb = app.theme_btn
            self.assertLessEqual(tb.winfo_rooty() + tb.winfo_height(), bottom + 1, scaling)
            self.assertGreaterEqual(tb.winfo_rooty(), app.nav_buttons['manual'].winfo_rooty(), scaling)
            for b in list(app.nav_buttons.values()) + [tb]:     # nothing squeezed (a full sidebar shrinks the last)
                self.assertGreaterEqual(b.winfo_height(), b.winfo_reqheight() - 1, (scaling, str(b)))

    def test_extreme_mode_keeps_the_layout(self):
        """With extreme values mode on and red badges showing, the Designer still needs no sideways scrolling at
        the minimum size, and every slider's value box stays in line (the badge covers the unit column)."""
        from voiceforge import limits
        from voiceforge.gui.app import MIN_SIZE, ui_scale
        from voiceforge.gui.widgets import ParamSlider
        app = self.make_app(visible=True)
        try:
            s = ui_scale(app.root)                 # Tk keeps the text size of an earlier test's window
            size_window(self, app.root, int(round(MIN_SIZE[0] * s)), int(round(MIN_SIZE[1] * s)))
            app.set_extreme(True)
            d = app.show_page('designer')
            for k, v in (('pitch_scale', 8.0), ('formant_shift', 2.5), ('bandwidth_scale', 0.15)):
                d.sliders[k].set(v)
            self.pump(app)
            self.assertEqual(d.sliders['pitch_scale'].badge_text(), 'EXTREME')
            vp = d.viewport
            self.assertLessEqual(vp.inner.winfo_reqwidth(), vp.canvas.winfo_width() + 1)
            xs = {sl.box.winfo_rootx() for sl in d.sliders.values() if isinstance(sl, ParamSlider)}
            self.assertEqual(len(xs), 1, 'value boxes out of line: %s' % sorted(xs))
        finally:
            app.set_extreme(False)                 # also saves the setting: the next window starts normal
            limits.set_extreme(False)

    def test_word_controls_and_adapt_results_fit_1024x700(self):
        """Round 4, item 9: on a 1024 x 700 window the Speech editor's word controls (down to Reset everything)
        and every result tab of Adapt are in view without scrolling; a taller tab still brings the scroll bar."""
        from voiceforge.gui.app import ui_scale
        app = self.make_app(visible=True)
        s = ui_scale(app.root)
        size_window(self, app.root, int(round(1024 * s)), int(round(700 * s)))

        def in_view(page, last):
            vp = page.viewport
            bottom = vp.canvas.winfo_rooty() + vp.canvas.winfo_height()
            return not vp.vsb.winfo_ismapped(), last.winfo_rooty() + last.winfo_height() <= bottom + 1
        ed = app.show_page('editor')
        # about the longest texts these lines get with a timeline
        ed.info_label.configure(text='Microsoft Sam · variant Whisper · 6.41 s · 12 edits · Exact: original engine '
                                     'timeline, bit-exact back end · Long sounds replay their unit')
        ed.sel_label.configure(text='Selected: "Hello!" · 0.01–0.68 s · 85 Hz average')
        self.pump(app)
        self.assertEqual(in_view(ed, ed.reset_all_btn), (True, True))
        self.assertEqual(in_view(ed, ed.word_buttons[-1]), (True, True))         # Pause: After
        ed.notebook.select(ed.tab_export)                                         # the tallest tab
        self.pump(app)
        self.assertTrue(ed.viewport.vsb.winfo_ismapped())                         # noticed: it scrolls
        ed.notebook.select(ed.tab_word)
        self.pump(app)
        self.assertFalse(ed.viewport.vsb.winfo_ismapped())
        ad = app.show_page('adapt')
        for tab in ad.results.tabs():
            ad.results.select(tab)
            self.pump(app)
            self.assertEqual(in_view(ad, ad.results), (True, True), ad.results.tab(tab, 'text'))

    def test_window_opens_where_planned(self):
        """Size and position are applied before the theme creates the window frame; set later, Windows
        ignored the position once the menu bar was attached and cascaded the window instead."""
        app = self.make_app(visible=True)
        self.pump(app)
        w, h, x, y = app.geometry_plan['size']
        self.assertEqual(app.root.geometry(), '%dx%d+%d+%d' % (w, h, x, y))
        mw, mh = app.geometry_plan['min']
        self.assertEqual(tuple(app.root.minsize()), (mw, mh))

    def test_text_panels_scroll_sideways(self):
        app = self.make_app(visible=True)
        app.root.geometry('1100x700+0+0')
        page = app.show_page('build')
        self.pump(app)
        panel = page.plan_panel
        self.assertIsNotNone(panel.hsb)
        panel.set('short\n')
        self.pump(app)
        self.assertFalse(panel.hsb.winfo_ismapped())
        panel.set('x' * 400 + '\n')
        self.pump(app)
        self.assertTrue(panel.hsb.winfo_ismapped(), 'a long line needs the horizontal scroll bar')

    def test_identity_guid_entry_shows_a_whole_guid(self):
        """Regression: at the default window size the Mode GUID box (36 characters of '0') cut off the
        closing brace of GUIDs with many wide hex letters."""
        from voiceforge.gui.pages.identity import guid_entry_chars
        for scaling in (None, 2.0):
            app = self.make_app(scaling=scaling, visible=True)
            page = app.show_page('identity')
            self.pump(app)
            e = page.guid_entry
            self.assertEqual(int(e.cget('width')), guid_entry_chars(e))
            for guid in ('{C77C5170-2867-11D0-847B-444553540000}', '{DDDDDDDD-DDDD-DDDD-DDDD-DDDDDDDDDDDD}',
                         '{00000000-0000-0000-0000-000000000000}'):
                page.vars['guid'].set(guid)
                e.xview_moveto(0.0)
                self.pump(app)
                self.assertEqual(tuple(round(float(x), 3) for x in e.xview()), (0.0, 1.0),
                                 '%s does not fit (scaling %s)' % (guid, scaling))
                self.assertGreaterEqual(e.winfo_width(), e.winfo_reqwidth() - 2)
            self._close(app)

    def test_wrap_label_follows_width(self):
        from tkinter import ttk
        from voiceforge.gui.widgets import wrap_label
        app = self.make_app(visible=True)
        app.root.geometry('1100x700+0+0')
        f = ttk.Frame(app.root)
        f.place(x=0, y=0, width=300, height=200)
        lab = wrap_label(ttk.Label(f, text='word ' * 80))
        lab.pack(fill='x')
        self.pump(app)
        self.assertLessEqual(int(float(str(lab.cget('wraplength')))), 300)
        self.assertLess(lab.winfo_reqwidth(), 300, 'a wrapping label must not ask for its whole text width')
        f.place_configure(width=600)
        self.pump(app)
        self.assertGreater(int(float(str(lab.cget('wraplength')))), 400)
        f.destroy()


class TestGeometry(unittest.TestCase):
    def test_small_laptop(self):
        from voiceforge.gui.app import MIN_SIZE, plan_geometry
        work, frame = (0, 0, 1366, 720), (16, 60)
        (mw, mh), (w, h, x, y) = plan_geometry(work, 1.0, frame)
        self.assertEqual((mw, mh), MIN_SIZE)
        self.assertLessEqual(y + h + frame[1], 720, 'the window must not reach under the taskbar')
        self.assertLessEqual(x + w + frame[0], 1366)
        self.assertGreaterEqual(h, mh)

    def test_scaled_screen(self):
        from voiceforge.gui.app import plan_geometry
        (mw, mh), (w, h, x, y) = plan_geometry((0, 0, 1920, 1032), 1.5, (24, 90))
        self.assertEqual((mw, mh), (1500, 930))
        self.assertGreaterEqual(w, mw)
        self.assertLessEqual(h + 90, 1032)

    def test_tiny_screen_never_exceeds_work_area(self):
        from voiceforge.gui.app import plan_geometry
        (mw, mh), (w, h, x, y) = plan_geometry((0, 0, 1024, 600), 1.0, (16, 60))
        self.assertLessEqual(mw + 16, 1024)
        self.assertLessEqual(mh + 60, 600)
        self.assertLessEqual(h + 60, 600)

    def test_saved_geometry_is_kept_on_screen(self):
        from voiceforge.gui.app import fit_saved_geometry
        self.assertEqual(fit_saved_geometry('1200x700+50+40', (0, 0, 1920, 1040), (16, 60), (1000, 620)),
                         '1200x700+50+40')
        self.assertEqual(fit_saved_geometry('1400x900+-30+2000', (0, 0, 1366, 720), (16, 60), (1000, 620)),
                         '1350x660+0+0')
        self.assertIsNone(fit_saved_geometry('zoomed', (0, 0, 1366, 720), (16, 60), (1000, 620)))


# =============================================================================================
# keyboard and focus
# =============================================================================================
class TestKeyboard(_TmpWork):
    def test_labels_with_tooltips_are_no_tab_stops(self):
        app = self.make_app()
        app.build_all_pages()
        self.pump(app)
        from voiceforge.gui.tooltip import has_tooltip
        stops = []
        for w in walk(app.root):
            if w.winfo_class() in ('TLabel', 'Label', 'Canvas', 'TFrame', 'TProgressbar') and has_tooltip(w):
                if w.bind('<KeyPress>'):
                    stops.append('%s %s' % (w.winfo_class(), w))
        self.assertEqual(stops, [], 'non-interactive widgets with key bindings become invisible Tab stops')

    def test_focus_is_visible(self):
        app = self.make_app()
        st = app.theme.style
        for style in ('Accent.TButton', 'Nav.Toolbutton'):
            self.assertNotEqual(str(st.lookup(style, 'focuscolor')), str(st.lookup(style, 'background')), style)
        self.assertIn('vf_el_thumb_focus', app.root.image_names())

    def test_ctrl_o_in_text_opens_and_inserts_nothing(self):
        app = self.make_app(visible=True)
        page = app.show_page('characters')
        self.pump(app)
        t = page.text_panel.text
        t.delete('1.0', 'end')
        t.insert('1.0', 'Hello')
        t.mark_set('insert', '1.2')
        t.focus_force()
        self.pump(app)
        with mock.patch.object(type(page), 'open_dialog') as opened, \
                mock.patch.object(type(app), 'open_file_dialog') as ms_open:
            t.event_generate('<Control-o>')
            self.pump(app)
        self.assertEqual(t.get('1.0', 'end-1c'), 'Hello', 'Ctrl+O must not insert a line break')
        opened.assert_called_once()                         # the Character Voices page opens a character
        ms_open.assert_not_called()

    def test_shortcuts_follow_the_page(self):
        app = self.make_app()
        app.show_page('characters')
        with mock.patch.object(type(app.pages['characters']), 'save') as saved:
            app.shortcut_save()
        saved.assert_called_once()
        app.show_page('home')
        with mock.patch.object(type(app), 'open_file_dialog') as ms_open:
            app.shortcut_open()
        ms_open.assert_called_once()

    def test_escape_cancels_running_job(self):
        app = self.make_app()

        class FakeJob:
            label, cancellable = 'designing', True
        with mock.patch.object(type(app.jobs), 'active', new_callable=mock.PropertyMock,
                               return_value=[FakeJob()]), mock.patch.object(app, 'cancel_jobs') as cancel:
            app._escape()
        cancel.assert_called_once()
        self.assertIn('Cancelling designing', app.status_var.get())
        with mock.patch.object(app, 'cancel_jobs') as cancel:
            app._escape()                                   # nothing running: nothing happens
        cancel.assert_not_called()


# =============================================================================================
# robustness and messages
# =============================================================================================
class TestRobustness(_TmpWork):
    def test_unusable_work_folder(self):
        from voiceforge.gui.settings import Settings
        bad = os.path.join(self.tmp, 'a_file.txt')
        with open(bad, 'w') as f:
            f.write('x')
        with mock.patch.dict(os.environ, {'VOICEFORGE_WORK': bad}):
            s = Settings.load()
            self.assertIn('work folder', s.problem)
            self.assertIn('VOICEFORGE_WORK', s.problem)
            s.save()                                        # nothing happens, nothing raised
            try:
                root = tk.Tk()
            except tk.TclError as e:
                self.skipTest('no display for Tk: %s' % e)
            root.withdraw()
            from voiceforge.gui.app import VoiceForgeApp
            app = VoiceForgeApp(root, theme='light', settings=s, probe=False, testing=True, synchronous_jobs=True)
            try:
                for _ in range(10):
                    root.update()
                root.after(400, root.quit)
                root.mainloop()
                self.assertIn('Work folder unavailable', [m[0] for m in app.messages])
            finally:
                app.quit(force=True)

    def test_theme_works_without_nametofont_root(self):
        """Python 3.9's tkinter.font.nametofont has no root= keyword."""
        import tkinter.font as tkfont
        real = tkfont.nametofont

        def old_nametofont(name):                          # the 3.9 signature
            return real(name)
        with mock.patch.object(tkfont, 'nametofont', old_nametofont):
            app = self.make_app()
        self.assertEqual(app.theme.name, 'light')

    def test_friendly_errors(self):
        from voiceforge.errors import EngineError, FormatError
        from voiceforge.gui.app import friendly_error, is_user_error
        self.assertIn('not a Microsoft SAPI 4 voice', friendly_error(FormatError('not an OLE compound file '
                                                                                 '(bad signature)')))
        self.assertTrue(is_user_error(FormatError('x')))
        self.assertFalse(is_user_error(EngineError('crash')))
        self.assertFalse(is_user_error(TypeError('bug')))
        app = self.make_app()
        bogus = os.path.join(self.tmp, 'not_a_voice.vce')
        with open(bogus, 'wb') as f:
            f.write(b'hello, I am not a voice' * 40)
        app.open_path(bogus)
        self.pump(app)
        self.assertEqual(len(app.errors), 1)
        self.assertIn('not a Microsoft SAPI 4 voice', app.errors[0]['message'])
        self.assertEqual(app.errors[0]['details'], '', 'a user error needs no traceback')

    def test_tooltip_text_has_no_punctuation_glitch(self):
        from voiceforge.gui.pages.characters import normalize_param
        spec = normalize_param({'key': 'pitch', 'label': 'Pitch', 'min': -9.1, 'max': 26.8, 'default': 0.0,
                                'step': 0.1, 'unit': 'semitones', 'help': 'Base pitch. TruVoice accepts 50..400 Hz.'})
        self.assertNotIn('.)', spec['help'])
        app = self.make_app()
        from voiceforge.gui.widgets import ParamSlider
        s = ParamSlider(app.root, spec['label'], spec['min'], spec['max'], spec['default'], spec['step'],
                        spec['unit'], spec['help'])
        self.assertNotIn('.).', s.tooltip)
        self.assertNotIn('..', s.tooltip.replace('50..400', ''))
        s.destroy()


@unittest.skipUnless(os.name == 'nt', 'Windows only')
class TestTaskbar(_TmpWork):
    def test_relaunch_properties(self):
        from voiceforge.gui import winshell
        try:
            root = tk.Tk()
        except tk.TclError as e:
            self.skipTest('no display for Tk: %s' % e)
        root.withdraw()
        try:
            exe = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'VoiceForge.exe')
            if not os.path.isfile(exe):
                self.skipTest('VoiceForge.exe not built')
            self.assertTrue(winshell.set_relaunch(root, exe))
            props = winshell.window_properties(root)
            self.assertEqual(props['ID'], winshell.APP_ID)
            self.assertEqual(props['RelaunchCommand'], '"%s"' % exe)
            self.assertEqual(props['RelaunchDisplayNameResource'], 'VoiceForge')
            self.assertTrue(props['RelaunchIconResource'].endswith('.exe,0'))
            self.assertTrue(winshell.clear_relaunch(root))
            self.assertIsNone(winshell.window_properties(root)['RelaunchCommand'])
        finally:
            root.destroy()

    def test_find_launcher_prefers_the_starting_exe(self):
        from voiceforge.gui import winshell
        fake = os.path.join(self.tmp, 'VoiceForge.exe')
        with open(fake, 'wb') as f:
            f.write(b'MZ')
        with mock.patch.dict(os.environ, {'VOICEFORGE_EXE': fake}):
            self.assertEqual(winshell.find_launcher(), os.path.abspath(fake))


# =============================================================================================
# small behaviours
# =============================================================================================
class TestSmallFixes(_TmpWork):
    def test_status_hints_for_empty_clicks(self):
        app = self.make_app()
        home = app.show_page('home')
        app.set_status('Ready.')
        home._open_recent()
        self.assertIn('Select a voice', app.status_var.get())
        adapt = app.page('adapt')
        for fn in (adapt.play_selected, adapt.remove_selected, adapt.set_transcript):
            app.set_status('Ready.')
            fn()
            self.assertIn('No recordings yet', app.status_var.get())

    def test_designer_report_is_readable(self):
        from voiceforge.gui.pages.designer import report_detail_lines, report_lines
        rep = {'pitch': {'old_hz': 169, 'new_hz': 220, 'period_scale': 1.3},
               'lsf_level': {'gain_change_db_median': 1.418, 'gain_change_db_p5': -0.8287},
               'durations': {'mean_scale': 0.85, 'clamped': 0}, 'loudness': {'db': 3.0}, 'name': 'X', 'guid': '{G}'}
        lines = report_lines(rep)
        text = '\n'.join(lines)
        self.assertIn('Pitch: 169 Hz -> 220 Hz', text)
        self.assertIn('15 % shorter', text)
        self.assertIn('+3.0 dB', text)
        self.assertNotIn('lsf_level', text)
        self.assertNotIn('gain_change', text)
        self.assertTrue(any('gain_change_db_median' in x for x in report_detail_lines(rep)))

    def test_lsf_caption_is_not_struck_through(self):
        import numpy as np
        from voiceforge.gui import plots
        app = self.make_app()
        c = tk.Canvas(app.root, width=300, height=130)
        track = {'lsf_hz': (np.linspace(200, 10500, 20)[None, :] * np.ones((12, 1))).tolist(),
                 'f0_hz': [120.0] * 12}
        plots.draw_lsf_tracks(c, track, 22050, app.theme.colors)
        texts = [i for i in c.find_all() if c.type(i) == 'text']
        self.assertTrue(texts)
        cap_bottom = max(c.bbox(i)[3] for i in texts)
        lines = [i for i in c.find_all() if c.type(i) == 'line']
        top_of_traces = min(min(c.coords(i)[1::2]) for i in lines)
        self.assertGreaterEqual(top_of_traces, cap_bottom - 1, 'a trace crosses the caption')
        c.destroy()

    def test_spaced_tags(self):
        from voiceforge.gui.pages.characters import spaced_tags
        self.assertEqual(spaced_tags('\\Pit=69\\\\Spd=120\\'), '\\Pit=69\\ \\Spd=120\\')
        self.assertEqual(spaced_tags('\\Pit=69\\ \\Spd=120\\'), '\\Pit=69\\ \\Spd=120\\')
        self.assertEqual(spaced_tags(''), '')

    def test_notebook_tabs_have_tooltips(self):
        from voiceforge.gui.tooltip import has_tooltip
        app = self.make_app()
        nb = app.page('characters').notebook
        self.assertTrue(has_tooltip(nb))
        t = getattr(nb, '_vf_tooltip')
        self.assertEqual(set(t.tab_texts), set(str(x) for x in nb.tabs()))

    def test_library_listens_to_lh_text(self):
        app = self.make_app()
        lib = app.show_page('library')
        if not lib.tree.exists('g:lh'):
            self.skipTest('no Library tree')
        if not lib.tree.exists('lh:dun:male'):
            lib.tree.insert('g:lh', 'end', iid='lh:dun:male', text='Dutch male', values=('L&H TTS3000', ''))
        lib.tree.selection_set('lh:dun:male')
        lib.say.set('Good morning, this is my own sentence.')
        chars = app.page('characters')
        with mock.patch.object(type(lib), '_lh_text_route', return_value=True), \
                mock.patch.object(type(chars), 'preview_voice') as pv:
            lib.listen()
        pv.assert_called_once_with('tts3000', 'dun/male', 'Good morning, this is my own sentence.')


@unittest.skipUnless(_have_stock(), 'pack not available')
class TestWithStock(_TmpWork):
    def test_title_has_one_unsaved_marker(self):
        app = self.make_app()
        e = app.session.open('sam')
        app.session.own_guid(e)
        app.session.changed(e)
        title = app.root.title()
        self.assertTrue(title.startswith('*'))
        self.assertEqual(title.count('*'), 1, title)

    def test_identity_messages_and_change_list(self):
        app = self.make_app()
        page = app.show_page('identity')
        self.pump(app)
        before = app.session.current.voice.base_pitch_hz
        page.vars['pitch'].set('5000')
        page.apply()
        self.assertEqual(len(app.errors), 1)
        self.assertEqual(app.errors[0]['message'], 'Base pitch must be a number between 30 and 1000 Hz.')
        self.assertNotIn('base_pitch_hz', app.errors[0]['message'])
        self.assertEqual(app.session.current.voice.base_pitch_hz, before)
        app.errors.clear()
        page.load()
        page.vars['speaker'].set('Captain Pip')
        page.vars['pitch'].set('150')
        page.apply()
        self.assertEqual(app.errors, [])
        notes = page.notes.get()
        self.assertIn('Changed:', notes)
        self.assertIn("Speaker: ", notes)
        self.assertIn("'Captain Pip'", notes)
        self.assertIn('Base pitch: %d -> 150' % before, notes)


def tearDownModule():
    """Wait for the job threads and free what is left of the windows here, on the Tk thread (a worker thread
    must never free a Tk object: tests/test_gui_threads.py)."""
    from voiceforge.gui import worker
    worker.wait_for_workers(60)
    gc.collect()


if __name__ == '__main__':
    unittest.main()
