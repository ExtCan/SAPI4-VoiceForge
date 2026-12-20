"""The desktop program: build the whole app (withdrawn window), check every control has a tooltip,
and drive each page's commands with dialogs answered automatically and slow work stubbed.

Skips when Tk cannot open a display. Nothing is installed: the install tests stub
``voiceforge.install.is_elevated`` / ``apply``; scripts and settings go to a temp folder.
"""
import gc
import os
import shutil
import tempfile
import tkinter as tk
import unittest
from unittest import mock

import numpy as np

from voiceforge import paths

FAST = os.environ.get('VOICEFORGE_FAST') == '1'

INTERACTIVE = {'TButton', 'Button', 'TEntry', 'Entry', 'TScale', 'Scale', 'TCombobox', 'TCheckbutton', 'Checkbutton',
               'TRadiobutton', 'Radiobutton', 'TSpinbox', 'Spinbox', 'Listbox', 'Treeview', 'Text', 'TNotebook'}


def _have_stock():
    try:
        paths.stock_ms_voice('mary')
        return True
    except (KeyError, FileNotFoundError, OSError):
        return False


def walk(widget):
    yield widget
    for c in widget.winfo_children():
        yield from walk(c)


def missing_tooltips(root):
    """Interactive widgets (editable Text only) without a tooltip: [(class, path)]."""
    from voiceforge.gui.tooltip import has_tooltip
    out = []
    for w in walk(root):
        cls = w.winfo_class()
        if cls not in INTERACTIVE:
            continue
        if cls == 'Text' and str(w.cget('state')) == 'disabled':
            continue
        if not has_tooltip(w):
            out.append((cls, str(w)))
    return out


def fake_result(seconds=0.3, rate=22050, engine='python'):
    from voiceforge.ms.pipeline import SpeechResult
    t = np.arange(int(seconds * rate)) / rate
    pcm = (3000 * np.sin(2 * np.pi * 150 * t)).astype(np.int16)
    return SpeechResult(pcm, rate, engine)


class GuiBase(unittest.TestCase):
    """One app per test class (building it takes about a second)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='vf_gui_test_')
        cls._old_work = os.environ.get('VOICEFORGE_WORK')
        os.environ['VOICEFORGE_WORK'] = os.path.join(cls.tmp, 'work')
        # the Dictionary page reads dictionaries kept in the temp folder: it never probes the real VirtualStore
        # for UAC virtualization (round 4, item 9) nor touches the user's dictionaries
        cls._old_lex = os.environ.get('VOICEFORGE_LEXICON_DIR')
        os.environ['VOICEFORGE_LEXICON_DIR'] = os.path.join(cls.tmp, 'lexicons')
        try:
            cls.root = tk.Tk()
        except tk.TclError as e:
            raise unittest.SkipTest('no display for Tk: %s' % e)
        cls.root.withdraw()
        from voiceforge.gui.app import VoiceForgeApp
        from voiceforge.gui.settings import Settings
        cls.app = VoiceForgeApp(cls.root, theme='light', settings=Settings(path=os.path.join(cls.tmp, 's.json')),
                                probe=False, testing=True, synchronous_jobs=True)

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
        if cls._old_work is None:
            os.environ.pop('VOICEFORGE_WORK', None)
        else:
            os.environ['VOICEFORGE_WORK'] = cls._old_work
        if cls._old_lex is None:
            os.environ.pop('VOICEFORGE_LEXICON_DIR', None)
        else:
            os.environ['VOICEFORGE_LEXICON_DIR'] = cls._old_lex
        shutil.rmtree(cls.tmp, ignore_errors=True)
        cls.app = cls.root = None          # free the window's Tk objects here, on the Tk thread
        gc.collect()

    def setUp(self):
        self.app.errors.clear()
        self.app.messages.clear()
        self.app.auto_answers.clear()

    def pump(self):
        self.root.update()
        self.app.jobs.wait(120, pump=self.root.update)

    def assertNoErrors(self):
        self.assertEqual(self.app.errors, [], 'unexpected error dialogs: %s' % [e['message'] for e in self.app.errors])


class TestAppStructure(GuiBase):
    def test_pages_and_tooltips(self):
        app = self.app
        app.build_all_pages()
        self.assertEqual(app.page_order, ['home', 'library', 'designer', 'units', 'adapt', 'morph', 'variants',
                                          'identity', 'build', 'characters', 'wavesynth', 'effects', 'sing',
                                          'flstudio', 'editor', 'dictionary', 'manual'])
        for key in app.page_order:
            app.show_page(key)
            self.root.update()
        self.pump()
        miss = missing_tooltips(self.root)
        self.assertEqual(miss, [], 'controls without a tooltip:\n' + '\n'.join('%s %s' % m for m in miss))
        if not _have_stock():      # CI: the Microsoft-voice pages say they cannot open Mary; nothing else
            self.app.errors[:] = [e for e in self.app.errors if 'stock voice' not in e['message']]
        self.assertNoErrors()

    def test_dialogs_have_tooltips(self):
        from voiceforge.gui.widgets import ErrorDialog, RecorderDialog
        d = ErrorDialog(self.app, 'Something failed', 'Traceback...\nline 2', problems=['a', 'b'])
        r = RecorderDialog(self.app, 'Record', 'Say something.', lambda *a: None, transcript='hello')
        try:
            self.root.update()
            d.toggle()
            d.toggle()
            self.assertEqual(missing_tooltips(d), [])
            self.assertEqual(missing_tooltips(r), [])
        finally:
            d.destroy()
            r.cancel()

    def test_every_page_has_help(self):
        from voiceforge.gui import manual
        topics = {t.id: t for t in manual.load_topics()}
        for key in self.app.page_order:
            p = self.app.page(key)
            self.assertIn(p.help_topic, topics, '%s: help topic %s missing' % (key, p.help_topic))
            if p.help_anchor:
                self.assertIn(p.help_anchor, [h[2] for h in topics[p.help_topic].headings])
            p.help()
            self.assertEqual(self.app.current_page, 'manual')
            self.assertEqual(self.app.page('manual').current, p.help_topic)

    def test_theme_toggle(self):
        app = self.app
        app.build_all_pages()
        before = app.theme.name
        app.toggle_theme()
        self.root.update()
        self.assertNotEqual(app.theme.name, before)
        self.assertIn('mode', app.theme_btn.cget('text'))
        app.set_theme('light')
        self.assertEqual(app.theme.name, 'light')
        self.assertNoErrors()

    def test_job_errors_and_cancel(self):
        app = self.app
        app.run_job('failing job', lambda job: (_ for _ in ()).throw(ValueError('bad value')))
        self.assertEqual(len(app.errors), 1)
        self.assertIn('bad value', app.errors[0]['message'])
        self.assertIn('ValueError', app.errors[0]['details'])
        got = []
        app.run_job('ok job', lambda job: 41 + 1, got.append)
        self.assertEqual(got, [42])

    def test_threaded_jobs(self):
        from voiceforge.gui.worker import JobRunner
        r = JobRunner(self.root)
        got = []
        r.submit('t', lambda job: (job.progress(0.5, 'half'), 7)[1], got.append)
        self.assertTrue(r.wait(10))
        self.assertEqual(got, [7])
        import threading
        ev = threading.Event()
        cancelled = []

        def slow(job):
            ev.wait(5)
            job.check()
            return 1
        j = r.submit('slow', slow, got.append, on_cancel=cancelled.append)
        r.cancel(j)
        ev.set()
        self.assertTrue(r.wait(10))
        self.assertEqual(cancelled, [j])
        self.assertEqual(got, [7])
        r.close()

    def test_title_shows_unsaved(self):
        if not _have_stock():
            self.skipTest('pack not available')
        app = self.app
        e = app.session.open('sam')
        self.assertFalse(app.root.title().startswith('*'))
        app.session.own_guid(e)
        app.session.changed(e)
        self.assertTrue(app.root.title().startswith('*'))
        self.assertIn('Sam Custom', app.root.title())
        app.auto_answers['yes_no'] = False
        app.quit()                                     # refused: unsaved voice
        self.assertTrue(self.root.winfo_exists())
        app.session.close(e.id)
        self.assertFalse(app.root.title().startswith('*'))


class TestRound3Integration(GuiBase):
    """Navigation of the round-3 pages, lazy imports, extreme values mode wiring, crash-tier confirmations."""

    def test_pages_are_imported_lazily(self):
        """Building the window imports no page module: a page that fails or is missing cannot stop the start."""
        from voiceforge.gui import pages
        from voiceforge.gui.app import VoiceForgeApp
        from voiceforge.gui.settings import Settings
        top = tk.Toplevel(self.root)
        try:
            with mock.patch.object(pages, 'load_page', side_effect=AssertionError('imported at start')), \
                    mock.patch('voiceforge.gui.app.load_page', side_effect=AssertionError('imported at start')):
                app = VoiceForgeApp(top, theme='light', settings=Settings(path=os.path.join(self.tmp, 's2.json')),
                                    probe=False, testing=True, synchronous_jobs=True)
                self.assertEqual(app._loaded, {})
                self.assertEqual(set(app.nav_buttons), set(app.page_order))
        finally:
            try:
                app.jobs.close()
            except Exception:
                pass
            top.destroy()

    def test_aliases_and_titles(self):
        from voiceforge.gui.pages import resolve_key
        self.assertEqual(resolve_key('lexicon'), 'dictionary')
        self.assertEqual(resolve_key('fx'), 'effects')
        self.assertEqual(resolve_key('speech-editor'), 'editor')
        p = self.app.show_page('lexicon')
        self.assertEqual(self.app.current_page, 'dictionary')
        self.assertIs(p, self.app.page('dictionary'))
        # once loaded, the navigation shows the page's own title
        for key in ('dictionary', 'adapt'):
            cls = self.app.page_class(key)
            self.assertEqual(self.app.nav_buttons[key].cget('text'), cls.title)

    def test_missing_and_broken_page_modules(self):
        from voiceforge.gui import manual, pages
        from voiceforge.gui.tooltip import has_tooltip
        spec = pages.PageSpec('zz_not_there', 'ZzPage', 'zz', 'Zz page', 'A page still being built.', 'perform',
                              help_topic='no-such-topic', cli='voiceforge zz run')
        cls = pages.load_page(spec)
        self.assertTrue(cls.__name__.startswith('Pending'))
        self.assertIn(cls.help_topic, [t.id for t in manual.load_topics()])
        page = cls(self.app.content, self.app)
        try:
            self.root.update()
            self.assertEqual([w for w in walk(page) if w.winfo_class() in INTERACTIVE and not has_tooltip(w)], [])
        finally:
            page.destroy()
        real_import = pages.importlib.import_module

        def failing(name, *a, **kw):
            if name.endswith('.home'):
                raise SyntaxError('broken on purpose')
            return real_import(name, *a, **kw)
        with mock.patch.object(pages.importlib, 'import_module', side_effect=failing):
            broken = pages.load_page(pages.spec_for('home'))
        self.assertTrue(broken.__name__.startswith('Broken'))

    def test_discovered_page_module(self):
        """A page module under a name the registry does not know is found by its page key."""
        import types
        from voiceforge.gui import pages

        class FoundPage(pages.Page):
            key = 'zzfound'
            title = 'Found'
        fake = types.ModuleType('voiceforge.gui.pages.zz_other_name')
        FoundPage.__module__ = fake.__name__
        fake.FoundPage = FoundPage
        spec = pages.PageSpec('zz_missing', 'NoSuchPage', 'zzkey', 'Zz', 'tip', 'perform', keys=('zzkey', 'zzfound'))
        info = types.SimpleNamespace(name='zz_other_name')
        real_import = pages.importlib.import_module
        with mock.patch.object(pages.pkgutil, 'iter_modules', return_value=[info]), \
                mock.patch.object(pages.importlib, 'import_module',
                                  side_effect=lambda n, *a, **k: fake if n.endswith('zz_other_name') else
                                  real_import(n, *a, **k)):
            self.assertIs(pages.load_page(spec), FoundPage)

    def test_sidebar_fits_the_smallest_window(self):
        from voiceforge.gui.app import MIN_SIZE, ui_scale
        self.root.update()
        s = ui_scale(self.root)
        status = self.app.status_label.master.winfo_reqheight()
        self.assertLessEqual(self.app.sidebar.winfo_reqheight() + status, int(round(MIN_SIZE[1] * s)),
                             'the navigation column must fit the minimum window height')
        self.assertEqual(set(self.app.nav_headings), {'ms', 'lh', 'synth', 'perform', 'words'})

    def test_home_tiles_lead_somewhere(self):
        from voiceforge.gui import manual
        from voiceforge.gui.pages import home, resolve_key
        topics = {t.id for t in manual.load_topics()}
        for _text, target, tip_text in home.TILES:
            self.assertTrue(tip_text)
            if target.startswith('manual:'):
                self.assertIn(target.split(':', 1)[1], topics)
            else:
                self.assertIn(resolve_key(target), self.app.page_order)
        keys = {k for k, _, _ in home.ENGINE_ROWS}
        self.assertTrue({'msagent', 'fantasiax'} <= keys)
        from voiceforge.gui.app import engine_state
        st = engine_state({'msagent': True, 'fantasiax': 'x.dll'})
        self.assertTrue(st['msagent'] and st['fantasiax'])

    def test_extreme_switch_survives_a_failing_page_callback(self):
        """Regression (E1 checker): narrowing a slider calls the page's on_change; when that raised, the switch
        stopped before the pages' on_extreme hooks and before the setting was saved."""
        from voiceforge import limits
        from voiceforge.gui.widgets import ParamSlider
        app = self.app
        home = app.page('home')
        calls = []

        def boom(v):
            calls.append(v)
            raise RuntimeError('page callback failed')
        s = ParamSlider(app.content, 'Pitch', 0.25, 4.0, 1.0, 0.05, 'x', 'Pitch factor.', limit='ms.pitch_scale',
                        on_change=boom)
        other = ParamSlider(app.content, 'Other', 0.25, 4.0, 1.0, 0.05, 'x', 'Pitch factor.', limit='ms.pitch_scale')
        try:
            app.set_extreme(True)
            self.assertTrue(home.extreme_row.winfo_manager())
            s.set(10.0)
            other.set(12.0)
            self.assertEqual(s.badge_text(), 'EXTREME')
            app.set_extreme(False)
            self.assertEqual(calls, [4.0])                            # clamped and reported
            self.assertAlmostEqual(other.value, 4.0)                  # the other sliders were still narrowed
            self.assertFalse(limits.extreme())
            self.assertFalse(home.extreme_row.winfo_manager())       # the page hook still ran
            self.assertFalse(app.extreme_badge.visible)
            self.assertEqual(len(app.errors), 1)
            self.assertIn('page callback failed', app.errors[0]['message'])
            import json
            with open(app._extreme_state_path(), encoding='utf-8') as f:
                self.assertFalse(json.load(f)['extreme'])             # and the setting was saved
        finally:
            limits.set_extreme(False)
            s.destroy()
            other.destroy()

    def test_confirm_crash_twice(self):
        from voiceforge.gui.widgets import confirm_crash_twice, is_crash_error
        msg = ('this voice uses values known to crash the original engine (x); a crash inside MS Agent closes the '
               'whole program. Previews and WAV export are fine; to install it anyway confirm twice (confirm_crash=2)')
        self.assertTrue(is_crash_error(msg))
        self.assertFalse(is_crash_error('the voice has no GUID'))
        for answers, expected in (([False], False), ([True, False], False), ([True, True], True)):
            with mock.patch.object(self.app, 'ask_yes_no', side_effect=list(answers)) as ask:
                self.assertEqual(confirm_crash_twice(self.app, 'Kiddo', [msg]), expected)
                self.assertEqual(ask.call_count, len(answers))

    def test_designer_follows_extreme_mode(self):
        from voiceforge import limits
        from voiceforge.ms import presets
        d = self.app.page('designer')
        try:
            self.app.set_extreme(True)
            self.assertIn('mosquito', d.preset_box.cget('values'))
            self.assertEqual(float(d.sliders['pitch_scale'].hi), limits.get('ms.pitch_scale').range.ext_hi)
            sp = dict((k, w) for w, k in d.limit_spins)['ms.base_pitch_hz']
            self.assertEqual(float(sp.cget('to')), 4000.0)
            d.sliders['pitch_scale'].set(8.0)
            dd = d.design_dict()
            self.assertTrue(dd.get('extreme'))                          # saved designs record extreme mode
            if _have_stock():                                           # the UNSTABLE badge knows the base voice
                d.base.select('stock:sam')
                d.sliders['pitch_scale'].set(0.45)                      # 595 samples / 0.45 >= 1024
                self.assertEqual(d.sliders['pitch_scale'].badge_text(), 'UNSTABLE')
                d.sliders['pitch_scale'].set(0.6)
                self.assertNotEqual(d.sliders['pitch_scale'].badge_text(), 'UNSTABLE')
            self.app.set_extreme(False)
            self.assertNotIn('mosquito', d.preset_box.cget('values'))
            self.assertEqual(float(sp.cget('to')), 1000.0)
            # loading an extreme preset with the mode off asks to switch it on
            self.app.auto_answers['yes_no'] = True
            d.preset.set('mosquito')
            d.load_preset()
            self.assertTrue(limits.extreme())
            self.assertAlmostEqual(d.sliders['pitch_scale'].value, presets.get('mosquito').pitch_scale)
        finally:
            self.app.set_extreme(False)
            d.reset_all()
            self.app.errors.clear()

    def test_identity_limits_follow_extreme_mode(self):
        from voiceforge import limits
        from voiceforge.gui.pages.identity import check_identity_form
        form = {'name': 'Test', 'gender': 'male', 'age': '30', 'speaker': '', 'style': '', 'pitch': '3000',
                'wpm': ''}
        _vals, probs = check_identity_form(form)
        self.assertTrue(any('Base pitch' in p for p in probs))
        with limits.extreme_mode(True):
            vals, probs = check_identity_form(dict(form, age='300'))
            self.assertEqual(probs, [])
            self.assertEqual((vals['base_pitch_hz'], vals['age']), (3000.0, 300))


@unittest.skipUnless(_have_stock(), 'pack not available')
class TestPages(GuiBase):
    def test_library_open_listen_duplicate(self):
        app = self.app
        lib = app.show_page('library')
        self.pump()
        self.assertTrue(lib.tree.exists('stock:mary'))
        lib.tree.selection_set('stock:mary')
        self.root.update()
        self.assertIn('Mary', lib.details.get())
        with mock.patch('voiceforge.ms.pipeline.synthesize', return_value=fake_result()):
            lib.listen()
        lib.open_selected()
        self.pump()
        self.assertEqual(app.session.current.voice.name, 'Mary')
        lib.clone_name.set('Mary Twin')
        lib.clone_selected()
        self.assertEqual(app.session.current.voice.name, 'Mary Twin')
        self.assertNotEqual(app.session.current.voice.guid, app.session.stock_voice('mary').guid)
        self.assertNoErrors()

    def test_designer_round_trip_and_preview(self):
        app = self.app
        d = app.show_page('designer')
        d.preset.set('child')
        d.load_preset()
        dd = d.design_dict()
        self.assertAlmostEqual(dd['pitch_scale'], 1.7)
        self.assertAlmostEqual(dd['formant_shift'], 1.22)
        self.assertEqual(dd['age'], 6)
        self.assertTrue(d.base.ref.endswith('mary'))
        d.set_design(dd)
        self.assertEqual(d.design_dict(), dd)
        d.variants_text.set('{name} on the Phone = telephone, gain:3 ; tag=Phone\n')
        self.assertEqual(d.design_dict()['variants'], [{'name': '{name} on the Phone', 'effects': ['telephone', 'gain:3'],
                                                        'chr_tag': 'Phone'}])
        # a cheap design and stubbed rendering: the preview and keep paths
        d.reset_all()
        d.sliders['pitch_scale'].set(1.2)
        d.name.set('Test Pitch')
        n = len(app.session.entries)
        with mock.patch('voiceforge.ms.pipeline.synthesize', side_effect=lambda *a, **k: fake_result()):
            d.preview()
            self.pump()
            self.assertNoErrors()
            self.assertIsNotNone(d.candidate)
            self.assertIsNotNone(d.player_b.pcm)
            d.keep()
            self.pump()
        self.assertEqual(len(app.session.entries), n + 1)
        self.assertEqual(app.session.current.voice.name, 'Test Pitch')
        self.assertTrue(app.session.current.modified)
        # a bad value shows an error, nothing crashes
        d.base_pitch.set('abc')
        d.set_base_pitch.set(True)
        d.preview()
        self.assertEqual(len(app.errors), 1)
        d.set_base_pitch.set(False)

    def test_base_chooser_keeps_pristine_stock(self):
        app = self.app
        d = app.page('designer')
        d.base.select('stock:mike')
        e = app.session.open('mike')                       # opened (and then edited) elsewhere
        self.assertEqual(d.base.ref, 'stock:mike')
        app.session.own_guid(e)
        app.session.changed(e)
        self.assertEqual(d.base.ref, 'stock:mike')
        self.assertEqual(app.session.voice_obj(d.base.ref).name, 'Mike')
        labels = [c[0] for c in d.base._choices]
        self.assertIn('Mike (stock)', labels)
        self.assertIn('Mike Custom *', labels)
        app.session.close(e.id)

    def test_designer_save_and_load_design(self):
        d = self.app.page('designer')
        d.reset_all()
        d.sliders['speed_scale'].set(1.3)
        d.warp.set('500:800, 1500:1300')
        path = os.path.join(self.tmp, 'my.json')
        self.app.auto_answers['save_file'] = path
        d.save_design()
        d.reset_all()
        self.assertNotIn('speed_scale', d.design_dict())
        d.load_design(path)
        dd = d.design_dict()
        self.assertAlmostEqual(dd['speed_scale'], 1.3)
        self.assertEqual(dd['formant_warp'], [(500.0, 800.0), (1500.0, 1300.0)])
        self.assertNoErrors()

    @unittest.skipIf(FAST, 'renders with the python path')
    def test_designer_real_python_preview(self):
        d = self.app.page('designer')
        d.reset_all()
        d.base.select('stock:sam')
        d.sliders['pitch_scale'].set(1.3)
        d.engine.set('Offline python')
        d.text.set('Hello there.')
        d.preview()
        self.pump()
        self.assertNoErrors()
        self.assertGreater(len(d.player_b.pcm), 1000)
        self.assertGreater(len(d.player_a.pcm), 1000)

    def test_units_page(self):
        app = self.app
        app.session.open('mary')
        u = app.show_page('units')
        u.query.set('AA1')
        u.search()
        kids = u.tree.get_children()
        self.assertGreater(len(kids), 10)
        self.assertTrue(all(u.tree.item(k, 'values')[1].startswith('AA1') for k in kids))
        u.tree.selection_set(kids[0])
        self.root.update()
        self.assertIsNotNone(u.unit_pcm)
        self.assertTrue(u.spec.find_all())                 # drawn
        with mock.patch('voiceforge.ms.pipeline.synthesize',
                        return_value=type('R', (), {'engine': 'python', 'segments': []})()):
            u.sentence_units()
        self.assertNoErrors()

    @unittest.skipIf(FAST, 'runs the encoder')
    def test_units_replace(self):
        app = self.app
        e = app.session.open('mary')
        u = app.show_page('units')
        u.query.set('AA1')
        u.search()
        uid = int(u.tree.item(u.tree.get_children()[3], 'values')[0])
        u.show_unit(uid)
        sr = 22050
        t = np.arange(int(0.12 * sr)) / sr
        rec = (6000 * np.sin(2 * np.pi * 180 * t) * np.hanning(len(t))).astype(np.int16)
        rec = np.concatenate([np.zeros(2000, np.int16), rec, np.zeros(2000, np.int16)])
        u.replace(rec, sr)
        self.pump()
        self.assertNoErrors()
        cur = app.session.current
        self.assertTrue(cur.modified)
        self.assertEqual(cur.voice.name, 'Mary Custom')
        self.assertIsNotNone(u.after_.pcm)
        self.assertIn('replaced', u.result.get())
        app.session.close(cur.id)
        if e.id in app.session.entries:
            app.session.close(e.id)

    def test_trim_ends(self):
        from voiceforge.gui.pages.units import trim_ends
        sr = 22050
        x = np.zeros(sr, np.int16)
        x[5000:7000] = (8000 * np.sin(np.arange(2000) * 0.2)).astype(np.int16)
        y = trim_ends(x, sr)
        self.assertLess(len(y), 2000 + 2 * 441 + 3 * 220)
        self.assertGreaterEqual(len(y), 2000)

    def test_variants_identity_build(self):
        app = self.app
        app.session.open('mary')
        v = app.show_page('variants')
        before = len(v.tree.get_children())
        v.vname.set('{name} Test Radio')
        v.effects.selection_clear(0, 'end')
        v.effects.selection_set(v.effect_names.index('radio'))
        v.more.set('gain:2')
        v.add()
        self.assertNoErrors()
        cur = app.session.current
        self.assertEqual(cur.voice.name, 'Mary Custom')           # stock voice copied first
        self.assertEqual(len(v.tree.get_children()), before + 1)
        names = [v.tree.item(k, 'text') for k in v.tree.get_children()]
        self.assertIn('Mary Custom Test Radio', names)
        with mock.patch('voiceforge.ms.pipeline.synthesize', return_value=fake_result()):
            v.tree.selection_set(v.tree.get_children()[-1])
            v.preview()
        self.assertIsNotNone(v.player.pcm)
        v.remove()
        self.assertEqual(len(v.tree.get_children()), before)
        # hidden without tag is refused
        v.hidden.set(True)
        v.tag.set('')
        v.add()
        self.assertEqual(len(app.errors), 1)
        v.hidden.set(False)
        app.errors.clear()
        # identity
        i = app.show_page('identity')
        i.vars['name'].set('Mary Test')
        i.vars['pitch'].set('180')
        old_guid = cur.voice.guid
        i.new_guid.set(True)
        i.apply()
        self.assertNoErrors()
        self.assertEqual(cur.voice.name, 'Mary Test')
        self.assertEqual(cur.voice.base_pitch_hz, 180)
        self.assertNotEqual(cur.voice.guid, old_guid)
        i.vars['name'].set('')
        i.apply()
        self.assertEqual(len(app.errors), 1)                       # empty name refused
        self.assertEqual(cur.voice.name, 'Mary Test')
        app.errors.clear()
        # build: validate, save, scripts, install-now guard
        b = app.show_page('build')
        b.validate()
        self.assertIn('OK', b.check_panel.get())
        vce = os.path.join(self.tmp, 'out', 'Mary_Test.vce')
        os.makedirs(os.path.dirname(vce), exist_ok=True)
        app.auto_answers['save_file'] = vce
        b.save(False)
        self.pump()
        self.assertTrue(os.path.isfile(vce))
        self.assertFalse(cur.modified)
        self.assertEqual(b.guid_var.get(), cur.voice.guid)
        self.assertIn(cur.voice.guid, b.snippet.get())
        if not paths.installed_ms_engine_dir():
            return
        scripts = os.path.join(self.tmp, 'scripts')
        app.auto_answers['directory'] = scripts
        b.write_scripts()
        self.pump()
        self.assertNoErrors()
        self.assertTrue(b.plan.ok, b.plan.errors)
        self.assertTrue(os.path.isfile(os.path.join(scripts, 'install_Mary_Test.ps1')))
        self.assertTrue(os.path.isfile(os.path.join(scripts, 'uninstall_Mary_Test.ps1')))
        from voiceforge import install
        with mock.patch.object(install, 'is_elevated', return_value=False), \
                mock.patch.object(install, 'apply', side_effect=AssertionError('must not install')):
            b.install_now()
        self.assertIn('Administrator', app.messages[-1][0])
        calls = []
        app.auto_answers['yes_no'] = False
        with mock.patch.object(install, 'is_elevated', return_value=True), \
                mock.patch.object(install, 'apply', side_effect=lambda plan, confirm=False: calls.append(confirm) or []):
            b.install_now()                                         # declined
            self.assertEqual(calls, [])
            app.auto_answers['yes_no'] = True
            b.install_now()
            self.pump()
        self.assertEqual(calls, [True])

    def test_build_asks_twice_for_crash_values(self):
        """An install plan refused only for values that crash the engine is made again with confirm_crash=2 after
        two Yes answers (ROADMAP D.3), and not at all after a No."""
        from voiceforge import install
        app = self.app
        app.session.open('mary')
        e = app.session.current
        app.session.own_guid(e)
        b = app.show_page('build')
        calls = []

        def plan(v, cfg=None, confirm_crash=0, **kw):
            calls.append(confirm_crash)
            errs = [] if confirm_crash == 2 else ['this voice uses values known to crash the original engine (reverb '
                                                  'preset 9); confirm twice (confirm_crash=2)']
            return install.InstallPlan(kind='ms-install', item_id='x', target_dir=None, errors=errs,
                                       confirm_crash=confirm_crash)
        folder = os.path.join(self.tmp, 'crash_scripts')
        app.auto_answers['directory'] = folder
        with mock.patch.object(install, 'plan_install_ms', side_effect=plan), \
                mock.patch.object(install, 'write_install_script', side_effect=lambda p, path, **k: path), \
                mock.patch.object(install, 'write_uninstall_script', side_effect=lambda p, path, **k: path), \
                mock.patch.object(app, 'ask_yes_no', side_effect=[True, False]):
            b.write_scripts()
            self.pump()
        self.assertEqual(calls, [0])                                   # declined at the second question
        self.assertIsNone(b.script)
        calls.clear()
        with mock.patch.object(install, 'plan_install_ms', side_effect=plan), \
                mock.patch.object(install, 'write_install_script', side_effect=lambda p, path, **k: path), \
                mock.patch.object(install, 'write_uninstall_script', side_effect=lambda p, path, **k: path), \
                mock.patch.object(app, 'ask_yes_no', side_effect=[True, True]):
            b.write_scripts()
            self.pump()
        self.assertEqual(calls, [0, 2])
        self.assertTrue(b.script and b.script.endswith('.ps1'))
        self.assertEqual(b.plan.confirm_crash, 2)
        app.session.close(e.id)

    def test_adapt_page(self):
        app = self.app
        a = app.show_page('adapt')
        a.adapt()                                                   # no recordings yet
        self.assertEqual(len(app.errors), 1)
        app.errors.clear()
        sr = 22050
        t = np.arange(sr) / sr
        pcm = (4000 * np.sin(2 * np.pi * 140 * t)).astype(np.int16)
        a._add(pcm, sr, '', 'take 1')
        a.adapt()                                                   # missing transcript
        self.assertIn('no transcript', app.errors[-1]['message'])
        app.errors.clear()
        a.transcript.set('Hello there.')
        a.set_transcript()
        self.assertEqual(a.recs[0]['text'], 'Hello there.')
        base = app.session.stock_voice('mike')
        with mock.patch('voiceforge.ms.pipeline.available_engines', return_value={'engine': True, 'hybrid': True,
                                                                                  'python': True}), \
                mock.patch('voiceforge.ms.encoder.adapt_voice',
                           side_effect=lambda b, recs, **kw: (b.clone(name=kw.get('name')), {'warnings': []})), \
                mock.patch('voiceforge.ms.pipeline.synthesize', return_value=fake_result()):
            a.base.select('stock:mike')
            a.name.set('Mike Me')
            a.adapt()
            self.pump()
        self.assertNoErrors()
        self.assertEqual(app.session.current.voice.name, 'Mike Me')
        self.assertNotEqual(app.session.current.voice.guid, base.guid)
        self.assertIsNotNone(a.p_new.pcm)
        a.tree.selection_set(a.recs[0]['iid'])
        a.remove_selected()
        self.assertEqual(a.recs, [])

    def test_manual_page(self):
        m = self.app.show_page('manual')
        m.open_topic('designing', 'vocal-tract-and-timbre')
        self.assertEqual(m.current, 'designing')
        m.query.set('TTSModeID')
        m.search()
        self.assertTrue(m.toc.get_children())
        self.assertGreater(len(m.view._matches), 0)
        m.next_hit()
        m.query.set('record microphone')                  # several words: each one is found and marked
        m.search()
        self.assertTrue(m.toc.get_children())
        self.assertIn('mention all of', m.hits.cget('text'))
        marked = {m.view.text.get(a, b).lower()[:6] for a, b in zip(*[iter(m.view.text.tag_ranges('match'))] * 2)}
        self.assertTrue({'record', 'microp'} <= marked, marked)
        m.follow_link('page:units')
        self.assertEqual(self.app.current_page, 'units')
        self.app.show_page('manual')
        prev = m.current
        m.follow_link('glossary')
        self.assertEqual(m.current, 'glossary')
        m.back()
        self.assertEqual(m.current, prev)
        m.open_topic('no-such-topic')
        self.assertEqual(m.current, m.topics[0].id)
        m.show_toc()
        self.assertNoErrors()

    def test_home_and_engines(self):
        from voiceforge.gui import app as A
        h = self.app.show_page('home')
        h.on_engines({'ms_engine': True, 'lh_harness': False, 'truvoice': None, 'characters': {'truvoice': {'ok': True}},
                      'recording_devices': ['mic']})
        mark, _ = h.engine_marks['truvoice']
        self.assertEqual(mark.cget('text'), '✓')
        mark, _ = h.engine_marks['lh']
        self.assertEqual(mark.cget('text'), '✗')
        st = A.engine_state({'lh_harness': True, 'characters': {'tts3000': {'ok': False, 'why': 'x'}}})
        self.assertFalse(st['lh'])
        info = A.probe_engines()
        self.assertIn('ms_engine', info)
        self.assertIn('recording_devices', info)
        self.assertNoErrors()

    def test_first_run_setup_on_home(self):
        """Regression (round-3 release review): a release user was never led to the first-run step; Home
        always showed 'Offline python path ✓' while the pronunciation data was missing."""
        from unittest import mock
        from voiceforge import firstrun
        from voiceforge.gui import app as A
        missing = firstrun.SetupStatus(ready=False, data_dir='d', missing=list(firstrun.BUILT_FILES),
                                       buildable=True)
        h = self.app.show_page('home')
        with mock.patch.object(firstrun, 'needed', return_value=True), \
                mock.patch.object(firstrun, 'status', return_value=missing):
            self.assertFalse(A.probe_engines()['python'])
            self.assertFalse(A.engine_state({'python': False})['python'])
            h.refresh_setup()
            self.pump()
            self.assertTrue(h.setup_box.winfo_manager())
            self.assertIn('missing', h.setup_summary.cget('text'))
            self.assertNotIn('disabled', h.setup_btn.state())
            h.on_engines({'python': False})
            self.assertEqual(h.engine_marks['python'][0].cget('text'), '✗')
            # the raw "file is missing" error now points at the setup
            hint = A.friendly_error(ValueError('front-end data file x\\lexicon.tsv.gz is missing or unreadable'))
            self.assertIn('One-time setup', hint or '')
            # cancelling writes nothing and says so (the status bar says 'cancelled', not 'failed')

            def cancelled_build(progress=None, cancel=None, **kw):
                self.assertTrue(cancel())                               # the user pressed Cancel meanwhile
                raise firstrun.SetupCancelled('cancelled')
            orig = self.app.run_job

            def run_job(label, fn, *a, **kw):
                def wrapped(job):
                    job.cancel()
                    return fn(job)
                return orig(label, wrapped, *a, **kw)
            with mock.patch.object(firstrun, 'build', side_effect=cancelled_build), \
                    mock.patch.object(self.app, 'run_job', side_effect=run_job):
                h.build_setup()
                self.pump()
            self.assertIn('Cancelled', h.setup_stage.cget('text'))
            self.assertNotIn('failed', self.app.status_var.get())
            self.assertNoErrors()
            # a finished build hides the box and ticks the offline path
            with mock.patch.object(firstrun, 'build', return_value={'seconds': 95.0, 'lexicon_words': 20000}) as b:
                h.build_setup()
                self.pump()
            self.assertTrue(b.call_args.kwargs['force'])
            self.assertFalse(h.setup_box.winfo_manager())
            self.assertEqual(h.engine_marks['python'][0].cget('text'), '✓')
            self.assertIn('built in 95 s', self.app.status_var.get())
        # with the data present the box stays hidden
        with mock.patch.object(firstrun, 'needed', return_value=False):
            h.refresh_setup()
            self.assertFalse(h.setup_box.winfo_manager())
        self.assertNoErrors()

    def test_open_and_save_via_app(self):
        app = self.app
        src = paths.stock_ms_voice('sam')
        app.open_path(src)
        self.pump()
        e = app.session.current
        self.assertEqual(e.voice.name, 'Sam')
        self.assertEqual(app.settings.recent[0]['path'], os.path.abspath(src))
        proj_parent = os.path.join(self.tmp, 'projects')
        app.auto_answers['directory'] = proj_parent
        app.save_current(ask=True, project=True)
        self.pump()
        self.assertTrue(os.path.isdir(os.path.join(proj_parent, 'Sam.vfvoice')))
        self.assertEqual(e.project_path, os.path.abspath(os.path.join(proj_parent, 'Sam.vfvoice')))
        self.assertNoErrors()


def tearDownModule():
    """Wait for the job threads and free what is left of the windows here, on the Tk thread (a worker thread
    must never free a Tk object: tests/test_gui_threads.py)."""
    from voiceforge.gui import worker
    worker.wait_for_workers(60)
    gc.collect()


if __name__ == '__main__':
    unittest.main()
