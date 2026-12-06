"""The Morph page (voiceforge/gui/pages/morph.py).

* :class:`TestMorphText`: the texts (no window): the mix line, the compatibility explanation, why Sam
  cannot be blended.
* :class:`TestMorphPage`: the page in a withdrawn window: tooltips in light and dark, help topic, and
  (with the pack) the compatibility check (Mary/Mike yes, Sam/Mary no and why), the blend slider and the
  automatic name, extreme mode, previews (stubbed), an instant blend at t = 0, the hand-over to
  Build & Install and saving the .vce.
* :class:`TestMorphLayout`: the page at the program's minimum size, at 100 % and 150 % text size.
* :class:`TestMorphBuild` (skipped with VOICEFORGE_FAST=1): a real half-way Mary/Mike morph through the
  page (about a minute), and cancelling one.

Skips (never fails) without a display or the pack. Files go to a temp folder.
"""
import gc
import os
import shutil
import tempfile
import time
import tkinter as tk
import types
import unittest
from unittest import mock

import numpy as np

from voiceforge import paths

FAST = os.environ.get('VOICEFORGE_FAST') == '1'

INTERACTIVE = {'TButton', 'Button', 'TEntry', 'Entry', 'TScale', 'Scale', 'TCombobox', 'TCheckbutton', 'Checkbutton',
               'TRadiobutton', 'Radiobutton', 'TSpinbox', 'Spinbox', 'Listbox', 'Treeview', 'Text', 'TNotebook'}
LAYOUT_INTERACTIVE = {'TButton', 'TEntry', 'TScale', 'TCombobox', 'TCheckbutton', 'TRadiobutton', 'Treeview', 'Text',
                      'Listbox', 'TNotebook', 'TSpinbox'}


def _have_pack():
    try:
        for v in ('sam', 'mary', 'mike'):
            paths.stock_ms_voice(v)
        return True
    except (KeyError, FileNotFoundError, OSError):
        return False


def walk(widget):
    yield widget
    for c in widget.winfo_children():
        yield from walk(c)


def missing_tooltips(root):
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
    return SpeechResult((3000 * np.sin(2 * np.pi * 150 * t)).astype(np.int16), rate, engine)


class TestMorphText(unittest.TestCase):
    def test_share_text(self):
        from voiceforge.gui.pages.morph import share_text
        self.assertEqual(share_text('Mary', 'Mike', 0.35), 'Mary 65 % + Mike 35 %')
        self.assertEqual(share_text('Mary', 'Mike', 0.0), 'Mary 100 % + Mike 0 %')
        self.assertIn('past Mike', share_text('Mary', 'Mike', 1.25))
        self.assertIn('25 %', share_text('Mary', 'Mike', 1.25))
        self.assertIn('past Mary', share_text('Mary', 'Mike', -0.5))

    def test_compat_texts(self):
        from voiceforge.gui.pages.morph import WHY_NOT_SAM, compat_summary
        a = types.SimpleNamespace(name='Mary', guid='{A}')
        b = types.SimpleNamespace(name='Mike', guid='{B}')
        ok, text = compat_summary(a, b, [])
        self.assertTrue(ok)
        self.assertIn('Mary and Mike can be blended', text)
        ok, text = compat_summary(a, a, [])
        self.assertIn('Pick a different voice B', text)
        ok, text = compat_summary(a, b, ['the decision trees differ', 'unit counts differ (3365 vs 3333)'])
        self.assertFalse(ok)
        self.assertIn('cannot be blended: the decision trees differ', text)
        self.assertIn('unit counts differ', text)
        for word in ('TreeImage', 'Sam', 'unit #k', 'Designer', 'Adapt'):
            self.assertIn(word, WHY_NOT_SAM)


class _App(unittest.TestCase):
    synchronous = True

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='vf_gui_morph_')
        cls._old_work = os.environ.get('VOICEFORGE_WORK')
        os.environ['VOICEFORGE_WORK'] = os.path.join(cls.tmp, 'work')
        try:
            cls.root = tk.Tk()
        except tk.TclError as e:
            raise unittest.SkipTest('no display for Tk: %s' % e)
        cls.root.withdraw()
        from voiceforge.gui.app import VoiceForgeApp
        from voiceforge.gui.settings import Settings
        cls.app = VoiceForgeApp(cls.root, theme='light', settings=Settings(path=os.path.join(cls.tmp, 's.json')),
                                probe=False, testing=True, synchronous_jobs=cls.synchronous)
        cls.app.set_extreme(False, persist=False)          # process-wide state another test may have left on
        cls.page = cls.app.show_page('morph')
        cls.root.update()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.app.set_extreme(False, persist=False)
        except Exception:
            pass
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
        shutil.rmtree(cls.tmp, ignore_errors=True)
        cls.app = cls.root = cls.page = None          # free the window's Tk objects here, on the Tk thread
        gc.collect()

    def setUp(self):
        self.app.errors.clear()
        self.app.messages.clear()
        self.app.auto_answers.clear()
        from voiceforge.gui.pages.morph import MorphPage
        self.assertIsInstance(self.page, MorphPage)
        self.app.show_page('morph')
        if self.app.current_page == 'morph':
            self.page._name_auto = True
            self.page.t.set(0.5, notify=True)                   # every test starts half way

    def pump(self):
        for _ in range(3):
            self.root.update()
        self.app.jobs.wait(900, pump=self.root.update)
        self.root.update()

    def assertNoErrors(self):
        self.assertEqual(self.app.errors, [], [e['message'] for e in self.app.errors])

    def pick(self, a, b):
        p = self.page
        p.chooser_a.select(a)
        p.chooser_b.select(b)
        return p.check_voices()


class TestMorphPage(_App):
    def test_tooltips_light_and_dark(self):
        for theme in ('dark', 'light'):
            self.app.set_theme(theme)
            self.root.update()
            miss = missing_tooltips(self.page)
            self.assertEqual(miss, [], 'controls without a tooltip:\n' + '\n'.join('%s %s' % m for m in miss))
        self.assertNoErrors()

    def test_help_topic(self):
        from voiceforge.gui import manual
        topics = {t.id: t for t in manual.load_topics()}
        self.assertIn(self.page.help_topic, topics)
        text = topics['morph'].plain_text()
        self.assertIn('Sam cannot be blended', text)
        self.page.help()
        self.assertEqual(self.app.current_page, 'manual')

    @unittest.skipUnless(_have_pack(), 'needs the stock voices (pack)')
    def test_compatibility(self):
        p = self.page
        self.assertTrue(self.pick('stock:mary', 'stock:mike'))
        self.assertIn('can be blended', p.banner.cget('text'))
        self.assertNotIn('disabled', p.build_btn.state())
        self.assertFalse(self.pick('stock:sam', 'stock:mary'))
        text = p.banner.cget('text')
        self.assertIn('cannot be blended', text)
        self.assertIn('decision trees', text)
        self.assertIn('disabled', p.build_btn.state())
        p.build_morph()
        self.assertEqual(len(self.app.errors), 1)                       # refused with the reason
        self.assertIn('decision trees', self.app.errors[0]['message'])
        self.app.errors.clear()
        p.swap()
        self.assertEqual((p.chooser_a.ref, p.chooser_b.ref), ('stock:mary', 'stock:sam'))
        self.assertTrue(self.pick('stock:mike', 'stock:mary'))
        self.assertEqual(p.share.cget('text'), 'Mike 50 % + Mary 50 %')
        self.pick('stock:mary', 'stock:mike')

    @unittest.skipUnless(_have_pack(), 'needs the stock voices (pack)')
    def test_blend_name_and_extreme(self):
        p = self.page
        self.pick('stock:mary', 'stock:mike')
        p._name_auto = True
        p.t.set(0.25, notify=True)
        self.assertEqual(p.name.get(), 'Mary-Mike 25%')
        self.assertEqual(p.share.cget('text'), 'Mary 75 % + Mike 25 %')
        self.assertEqual(p.extreme_note.cget('text'), '')
        self.assertEqual((p.t.lo, p.t.hi), (0.0, 1.0))
        self.app.set_extreme(True)
        try:
            self.assertEqual((p.t.lo, p.t.hi), (-0.5, 1.5))
            p.t.set(1.3, notify=True)
            self.assertIn('caricature', p.share.cget('text'))
            self.assertIn('t = 1.5', p.extreme_note.cget('text'))
            self.assertEqual(p.t.badge_text(), 'EXTREME')
        finally:
            self.app.set_extreme(False)
        self.assertLessEqual(p.t.value, 1.0)                           # clamped back
        self.assertEqual(p.extreme_note.cget('text'), '')
        p.name.set('My Blend')
        p._name_auto = False
        p.t.set(0.5, notify=True)
        self.assertEqual(p.name.get(), 'My Blend')                     # a typed name stays
        p._name_auto = True
        p.t.set(0.5, notify=True)
        self.assertNoErrors()

    @unittest.skipUnless(_have_pack(), 'needs the stock voices (pack)')
    def test_previews_are_stubbed(self):
        p = self.page
        self.pick('stock:mary', 'stock:mike')
        with mock.patch('voiceforge.ms.pipeline.synthesize', return_value=fake_result()) as syn:
            p.preview_ab()
            self.pump()
        self.assertEqual(syn.call_count, 2)
        self.assertIsNotNone(p.p_a.pcm)
        self.assertIsNotNone(p.p_b.pcm)
        self.assertIn('Mary', p.p_a.info.cget('text'))
        self.assertNoErrors()

    @unittest.skipUnless(_have_pack(), 'needs the stock voices (pack)')
    def test_instant_blend_and_hand_over(self):
        from voiceforge import cli
        p = self.page
        self.pick('stock:mary', 'stock:mike')
        p._name_auto = True
        p.t.set(0.0, notify=True)
        self.assertIn('disabled', p.handoff_btn.state())
        with mock.patch('voiceforge.ms.pipeline.synthesize', return_value=fake_result()):
            p.build_morph()
            self.pump()
        self.assertNoErrors()
        self.assertIsNotNone(p.result)
        v = p.result['voice']
        self.assertEqual(v.name, 'Mary-Mike 0%')
        mary = self.app.session.stock_voice('mary')
        self.assertNotEqual(v.guid, mary.guid)                           # a fresh GUID, never Mary's
        self.assertIn('exact copy', p.report.get())
        self.assertNotIn('disabled', p.handoff_btn.state())
        self.assertIsNotNone(p.p_m.pcm)
        # hand over to Build & Install
        p.to_build()
        self.assertEqual(self.app.current_page, 'build')
        cur = self.app.session.current
        self.assertIs(cur.voice, v)
        self.assertTrue(cur.modified)
        n = len(self.app.session.entries)
        self.app.show_page('morph')
        p.to_build()                                                     # the same entry, not a second copy
        self.assertEqual(len(self.app.session.entries), n)
        # save the .vce
        self.app.show_page('morph')
        out = os.path.join(self.tmp, 'blend0.vce')
        self.app.auto_answers['save_file'] = out
        p.save_vce()
        self.pump()
        self.assertNoErrors()
        self.assertTrue(os.path.isfile(out))
        self.assertEqual(cli.load_ms_voice(out).name, 'Mary-Mike 0%')
        # regression (round-3 review): after Save .vce the report and the hand-over still said 'unsaved'
        self.assertIn('Saved as', p.report.get())
        self.assertNotIn('Not saved yet', p.report.get())
        p.to_build()
        self.assertNotIn('unsaved', self.app.status_var.get())
        self.assertIn('saved as', self.app.status_var.get())
        self.app.show_page('morph')
        # a new blend value means the morph player is out of date
        p.t.set(0.4, notify=True)
        self.assertIsNone(p.p_m.pcm)


class TestMorphLayout(unittest.TestCase):
    def check(self, scaling, extreme=False):
        tmp = tempfile.mkdtemp(prefix='vf_gui_morph_layout_')
        self.addCleanup(shutil.rmtree, tmp, True)
        try:
            root = tk.Tk()
        except tk.TclError as e:
            self.skipTest('no display for Tk: %s' % e)
        if scaling:
            root.tk.call('tk', 'scaling', scaling)
        try:
            root.attributes('-alpha', 0.0)
        except tk.TclError:
            pass
        from voiceforge.gui.app import MIN_SIZE, VoiceForgeApp, ui_scale
        from voiceforge.gui.settings import Settings
        from voiceforge.gui.widgets import ParamSlider
        app = VoiceForgeApp(root, theme='light', settings=Settings(path=os.path.join(tmp, 's.json')), probe=False,
                            testing=True, synchronous_jobs=True)
        self.addCleanup(gc.collect)                     # runs last: the closed window is freed on this thread
        self.addCleanup(lambda: app.quit(force=True))
        s = ui_scale(root)
        root.minsize(1, 1)
        root.geometry('%dx%d+0+0' % (int(MIN_SIZE[0] * s), int(MIN_SIZE[1] * s)))
        page = app.show_page('morph')
        if extreme:                                      # the red badge and the extrapolation note showing
            app.set_extreme(True, persist=False)
            self.addCleanup(lambda: app.set_extreme(False, persist=False))
            page.t.set(1.4, notify=True)
            self.assertEqual(page.t.badge_text(), 'EXTREME')
        for _ in range(4):
            root.update()
        problems = []
        vp = page.viewport
        if vp.inner.winfo_reqwidth() > vp.canvas.winfo_width() + 1:
            problems.append('needs %d px of width, has %d' % (vp.inner.winfo_reqwidth(), vp.canvas.winfo_width()))
        for w in walk(page):
            cls = w.winfo_class()
            if cls not in LAYOUT_INTERACTIVE:
                continue
            if not w.winfo_viewable():
                if w.winfo_manager() in ('pack', 'grid') and w.master.winfo_viewable():
                    problems.append('%s %s squeezed out of view' % (cls, w))
                continue
            if w.winfo_width() < w.winfo_reqwidth() - 2:
                problems.append('%s %s is %d px wide, needs %d' % (cls, w, w.winfo_width(), w.winfo_reqwidth()))
            if isinstance(w.master, ParamSlider) and w is w.master.scale and \
                    w.winfo_width() < ParamSlider.min_track(w.master) - 2:
                problems.append('slider track %s only %d px' % (w, w.winfo_width()))
        self.assertEqual(problems, [], '\n'.join(problems))

    def test_minimum_size(self):
        self.check(None)

    def test_minimum_size_150_percent(self):
        self.check(2.0)

    def test_minimum_size_extreme_badges(self):
        self.check(None, extreme=True)


@unittest.skipIf(FAST, 'a real morph takes about a minute (VOICEFORGE_FAST=1)')
@unittest.skipUnless(_have_pack(), 'needs the stock voices (pack)')
class TestMorphBuild(_App):
    synchronous = False

    def test_half_way_morph_and_cancel(self):
        from voiceforge.ms import morph
        p = self.page
        self.pick('stock:mary', 'stock:mike')
        p._name_auto = True
        p.t.set(0.5, notify=True)
        p.text.set('Hello.')
        # cancel one first: the job ends as cancelled, nothing is kept, no error dialog
        p.build_morph()
        t0 = time.time()
        while time.time() - t0 < 120 and not any((j.fraction or 0) > 0.05 for j in self.app.jobs.active):
            self.root.update()
            time.sleep(0.05)
        self.app.cancel_jobs()
        self.pump()
        self.assertIsNone(p.result)
        self.assertNoErrors()
        self.assertTrue(any(j.status == 'cancelled' for j in self.app.jobs.history))
        # then a whole one
        p.build_morph()
        self.pump()
        self.assertNoErrors()
        v, rep = p.result['voice'], p.result['report']
        self.assertEqual(v.name, 'Mary-Mike 50%')
        self.assertEqual(v.base_pitch_hz, 138)
        self.assertFalse(rep.shortcut)
        self.assertGreater(rep.units, 3000)
        self.assertTrue(morph.compatible(v, self.app.session.stock_voice('mary')))   # blendable again
        self.assertIn('units blended', p.report.get())
        self.assertIsNotNone(p.p_m.pcm)
        self.assertGreater(len(p.p_m.pcm), 2000)


def tearDownModule():
    """Wait for the job threads and free what is left of the windows here, on the Tk thread (a worker thread
    must never free a Tk object: tests/test_gui_threads.py)."""
    from voiceforge.gui import worker
    worker.wait_for_workers(60)
    gc.collect()


if __name__ == '__main__':
    unittest.main()
