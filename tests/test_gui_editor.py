"""The Speech editor page (voiceforge/gui/pages/editor.py).

* :class:`TestHelpers`: the pure helpers (no window, no pack): tags, word groups for merged words,
  LWV word marks, pitch scale, ruler steps, speech length.
* :class:`TestEditorPage`: the page in a withdrawn window: tooltips on every control, light and dark,
  the empty state, and (with the pack) a timeline made by the python front end (the engine is switched
  off, so it is fast and the same everywhere): drags, the Selected word tab, undo/redo, rollback of a
  failing edit, exports (WAV, LWV, timeline JSON), tagged text, prosody transfer and the MS Agent
  hand-over (stubbed).
* :class:`TestEditorLayout`: the page at the program's minimum size, at 100 % and 150 % text size.
* :class:`TestEditorEngine` (skipped with VOICEFORGE_FAST=1 or without the original engine): exact
  engine timelines, engine emphasis, words the engine merges, the tag measurement; and one real MS Agent
  run (skipped with VOICEFORGE_NO_AGENT=1).

Skips (never fails) without a display, the pack, the engine or MS Agent. Files go to a temp folder.
"""
import gc
import json
import os
import shutil
import tempfile
import tkinter as tk
import types
import unittest
from unittest import mock

import numpy as np

from tests import size_window
from voiceforge import paths

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
NO_AGENT = os.environ.get('VOICEFORGE_NO_AGENT') == '1'

INTERACTIVE = {'TButton', 'Button', 'TEntry', 'Entry', 'TScale', 'Scale', 'TCombobox', 'TCheckbutton', 'Checkbutton',
               'TRadiobutton', 'Radiobutton', 'TSpinbox', 'Spinbox', 'Listbox', 'Treeview', 'Text', 'TNotebook',
               'Canvas'}
LAYOUT_INTERACTIVE = {'TButton', 'TEntry', 'TScale', 'TCombobox', 'TCheckbutton', 'TRadiobutton', 'Treeview', 'Text',
                      'Listbox', 'TNotebook', 'TSpinbox'}


def _have_stock():
    try:
        paths.stock_ms_voice('sam')
        return True
    except (KeyError, FileNotFoundError, OSError):
        return False


def _frontend_missing():
    """True when the offline pronunciation data has not been built (a fresh clone: ``voiceforge setup``)."""
    try:
        from voiceforge import firstrun
        return firstrun.needed()
    except Exception:
        return True


def _have_engine():
    try:
        from voiceforge.ms.pipeline import available_engines
        return bool(available_engines()['engine'])
    except Exception:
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
        if cls == 'Canvas' and getattr(w, '_vf_role', '') == 'bg':     # scroll containers
            continue
        if cls == 'Text' and str(w.cget('state')) == 'disabled':
            continue
        if not has_tooltip(w):
            out.append((cls, str(w)))
    return out


# =============================================================================================
# helpers without a window
# =============================================================================================
def fake_tl(words, phones, sr=22050):
    """A timeline-shaped object: words = [text], phones = [(name, word, unit)]."""
    W = [types.SimpleNamespace(index=i, text=t) for i, t in enumerate(words)]
    P = [types.SimpleNamespace(name=n, word=w, unit=u, is_pause=(u == 0)) for n, w, u in phones]
    return types.SimpleNamespace(words=W, phones=P, sample_rate=sr)


class TestHelpers(unittest.TestCase):
    def test_strip_tags(self):
        from voiceforge.gui.pages.editor import strip_tags
        self.assertEqual(strip_tags(r'\Pit=120\ Hello \Emp\there,  \Pau=300\ you.'), 'Hello there, you.')
        self.assertEqual(strip_tags(''), '')

    def test_merged_words_join_the_word_before(self):
        from voiceforge.gui.pages.editor import word_groups, word_spans_from
        # "get out of here": the engine speaks "out of" as one word, so "of" has no phones
        tl = fake_tl(['get', 'out', 'of', 'here'],
                     [('SIL', -1, 0), ('G', 0, 5), ('EH1', 0, 6), ('AW1', 1, 7), ('T', 1, 8), ('AH0', 1, 9),
                      ('V', 1, 10), ('HH', 3, 11), ('IY1', 3, 12)])
        spans = [(i * 100, i * 100 + 100) for i in range(9)]
        ws = word_spans_from(tl, spans)
        self.assertEqual(ws[2]['phones'], [])
        groups = word_groups(ws)
        self.assertEqual([g['text'] for g in groups], ['get', 'out of', 'here'])
        self.assertEqual(groups[1]['main'], 1)
        self.assertEqual(groups[1]['words'], [1, 2])
        self.assertEqual((groups[1]['start'], groups[1]['end']), (300, 700))
        # a phone-less word at the very start joins the next word
        tl2 = fake_tl(['uh', 'hi'], [('HH', 1, 3), ('AY1', 1, 4)])
        g2 = word_groups(word_spans_from(tl2, [(0, 50), (50, 120)]))
        self.assertEqual(g2[0]['words'], [0, 1])
        self.assertEqual(g2[0]['main'], 1)

    def test_lwv_timeline_gives_every_word_a_time_in_order(self):
        """Checker finding: merged words got start=end=0, so LWV word marks went back to 0 s."""
        from voiceforge.gui.pages.editor import lwv_timeline
        tl = fake_tl(['get', 'out', 'of', 'here'],
                     [('SIL', -1, 0), ('G', 0, 5), ('EH1', 0, 6), ('AW1', 1, 7), ('T', 1, 8), ('AH0', 1, 9),
                      ('V', 1, 10), ('HH', 3, 11), ('IY1', 3, 12)])
        spans = [(i * 100, i * 100 + 100) for i in range(9)]
        ev = lwv_timeline(tl, spans)
        self.assertEqual([w['text'] for w in ev['words']], ['get', 'out', 'of', 'here'])
        starts = [w['start'] for w in ev['words']]
        self.assertEqual(starts, sorted(starts))
        out, of = ev['words'][1], ev['words'][2]
        self.assertEqual((out['start'], of['end']), (300, 700))          # 'out of' shares its block
        self.assertEqual(out['end'], of['start'])
        self.assertGreater(out['end'] - out['start'], of['end'] - of['start'])   # by letter count: 3 vs 2
        self.assertTrue(all(w['end'] > w['start'] for w in ev['words']))
        self.assertEqual(len(ev['phones']), 9)
        self.assertEqual(ev['phones'][1], {'name': 'G', 'start': 100, 'end': 200})

    def test_pitch_scale_round_trip(self):
        from voiceforge.gui.pages.editor import hz_to_y, view_range, y_to_hz
        for hz in (60.0, 110.0, 250.0):
            y = hz_to_y(hz, 50.0, 300.0, 10.0, 110.0)
            self.assertAlmostEqual(y_to_hz(y, 50.0, 300.0, 10.0, 110.0), hz, places=6)
        self.assertEqual(hz_to_y(1000, 50, 300, 10, 110), 10)          # clamped to the area
        lo, hi = view_range([100, 105])
        self.assertGreaterEqual(hi / lo, 2.0 - 1e-9)                    # at least an octave
        self.assertEqual(view_range([]), (60.0, 300.0))
        lo, hi = view_range([80, 0, float('nan'), 240])
        self.assertLess(lo, 80)
        self.assertGreater(hi, 240)

    def test_ruler_step_and_speech_length(self):
        from voiceforge.gui.pages.editor import nice_step, speech_seconds
        self.assertGreaterEqual(nice_step(200) * 200, 60)
        self.assertEqual(nice_step(6000), 0.01)
        sr = 16000
        x = np.zeros(sr * 3)
        t = np.arange(sr) / sr
        x[sr:2 * sr] = 8000 * np.sin(2 * np.pi * 200 * t)
        self.assertAlmostEqual(speech_seconds(x.astype(np.int16), sr), 1.0, delta=0.03)
        self.assertEqual(speech_seconds(np.zeros(0), sr), 0.0)

    def test_measure_text(self):
        from voiceforge.gui.pages.editor import SpeechEditorPage
        s = SpeechEditorPage.describe_measure({'word_start_mae_ms': 7.7, 'word_f0_rms_semitones': 1.25,
                                               'f0_contour_corr': 0.9,
                                               'baseline': {'word_start_mae_ms': 381.0, 'word_f0_rms_semitones': 2.63,
                                                            'f0_contour_corr': float('nan')}})
        self.assertIn('7.7 ms', s)
        self.assertIn('381.0 ms', s)
        self.assertIn('n/a', s)

    def test_long_phones_choice(self):
        from voiceforge.gui.pages.editor import long_phones_for
        self.assertEqual(long_phones_for(None, 'loop'), 'loop')
        self.assertEqual(long_phones_for(None, 'clip'), 'clip')
        self.assertEqual(long_phones_for(None, 'auto'), 'loop')


# =============================================================================================
# the page
# =============================================================================================
class _App(unittest.TestCase):
    """One app per test class; the original engine is switched off for the timeline (python path)
    unless ``engine`` is set."""
    engine = False

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='vf_gui_editor_')
        cls._old_work = os.environ.get('VOICEFORGE_WORK')
        os.environ['VOICEFORGE_WORK'] = os.path.join(cls.tmp, 'work')
        try:
            cls.root = tk.Tk()
        except tk.TclError as e:
            raise unittest.SkipTest('no display for Tk: %s' % e)
        cls.root.withdraw()
        cls._patch = None
        if not cls.engine:
            cls._patch = mock.patch('voiceforge.perform.timeline._engine_ok', return_value=False)
            cls._patch.start()
        from voiceforge.gui.app import VoiceForgeApp
        from voiceforge.gui.settings import Settings
        cls.app = VoiceForgeApp(cls.root, theme='light', settings=Settings(path=os.path.join(cls.tmp, 's.json')),
                                probe=False, testing=True, synchronous_jobs=True)
        cls.app.set_extreme(False, persist=False)          # process-wide state another test may have left on
        cls.page = cls.app.show_page('editor')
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
        if cls._patch is not None:
            cls._patch.stop()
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
        from voiceforge.gui.pages.editor import SpeechEditorPage
        self.assertIsInstance(self.page, SpeechEditorPage)

    def pump(self):
        for _ in range(3):
            self.root.update()
        self.page.flush()
        self.app.jobs.wait(120, pump=self.root.update)
        self.root.update()

    def assertNoErrors(self):
        self.assertEqual(self.app.errors, [], [e['message'] for e in self.app.errors])

    def make(self, text='The quick brown fox jumps over the lazy dog.', voice='stock:sam'):
        p = self.page
        p.voice.select(voice)
        p._refresh_variants()
        p.variant_var.set('(none)')
        p.text.text.delete('1.0', 'end')
        p.text.text.insert('1.0', text)
        p.make_timeline(confirm=False)
        self.pump()
        self.assertNoErrors()
        self.assertIsNotNone(p.tl)
        return p.tl


class TestEditorPage(_App):
    def test_tooltips_everywhere_light_and_dark(self):
        for theme in ('dark', 'light'):
            self.app.set_theme(theme)
            self.root.update()
            for i in range(len(self.page.notebook.tabs())):
                self.page.notebook.select(i)
                self.root.update()
            miss = missing_tooltips(self.page)
            self.assertEqual(miss, [], 'controls without a tooltip:\n' + '\n'.join('%s %s' % m for m in miss))
        self.assertNoErrors()

    def test_help_topic_exists(self):
        from voiceforge.gui import manual
        topics = {t.id: t for t in manual.load_topics()}
        self.assertIn(self.page.help_topic, topics)
        self.assertIn('say it like i said it', topics['speech-editor'].plain_text().lower())
        self.page.help()
        self.assertEqual(self.app.current_page, 'manual')
        self.app.show_page('editor')

    def test_empty_state_is_safe(self):
        p = self.page
        saved = p.tl
        p.tl = None
        try:
            p._update_controls()
            p.canvas.redraw()
            for fn in (p.play, p.play_original, p.undo, p.redo, p.export_wav, p.export_lwv, p.save_timeline,
                       p.copy_tags, p.speak_in_agent, p.apply_pitch, p.apply_emphasis, p.reset_word, p.play_word,
                       p.play_recording):
                fn()
            self.assertIn('disabled', p.play_btn.state())
            self.assertEqual(p.unsaved_names(), [])
            self.assertNoErrors()
        finally:
            p.tl = saved
            p._update_controls()

    def test_canvas_describe_without_timeline(self):
        p = self.page
        saved = p.tl
        p.tl = None
        try:
            key, text, cursor = p.canvas.describe(10, 10)
            self.assertIsNone(key)
            self.assertIn('timeline', text)
        finally:
            p.tl = saved


@unittest.skipUnless(_have_stock(), 'needs the stock voices (pack)')
@unittest.skipIf(_frontend_missing(), 'the offline pronunciation data is not built (run "voiceforge setup")')
class TestEditorWithVoice(_App):
    def test_make_and_draw(self):
        tl = self.make()
        p = self.page
        self.assertEqual(tl.source, 'python')
        self.assertIn('Approximate timing', p.info_label.cget('text'))
        groups = p.canvas._groups
        self.assertEqual(len(groups), 9)
        self.assertTrue(all(g['x1'] > g['x0'] for g in groups))
        self.assertTrue(p.canvas.points())
        self.assertIsNotNone(p.rendered_now())                      # the unedited render comes with the timeline
        self.assertNotIn('disabled', p.play_btn.state())
        self.assertIn('disabled', p.undo_btn.state())
        self.assertEqual(p.unsaved_names(), [])

    def test_drag_word_edge_stretches_and_undoes(self):
        tl = self.make()
        p, c = self.page, self.page.canvas
        g = c._groups[3]
        y = sum(c.lane('words')) / 2.0
        w = g['x1'] - g['x0']
        before = tl.phones[g['phones'][0]].dur
        c.press(g['x1'], y)
        c.motion(g['x1'] + w, y)                                       # twice as long
        c.release(g['x1'] + w, y)
        self.pump()
        self.assertEqual(p.tl.history[-1]['op'], 'stretch')
        self.assertAlmostEqual(p.tl.history[-1]['factor'], 2.0, delta=0.05)
        self.assertAlmostEqual(p.tl.phones[g['phones'][0]].dur, before * 2.0, delta=before * 0.06)
        self.assertEqual(p.selected, g['main'])
        self.assertNotIn('disabled', p.undo_btn.state())
        self.assertTrue(p.unsaved_names())
        p.undo()
        self.assertEqual(p.tl.history, [])
        self.assertAlmostEqual(p.tl.phones[g['phones'][0]].dur, before, places=6)
        p.redo()
        self.assertEqual(len(p.tl.history), 1)
        # the keyboard: Ctrl+Z on the page, but not while typing
        ev = types.SimpleNamespace(widget=c)
        self.assertEqual(p._key_undo(ev), 'break')
        self.assertEqual(p.tl.history, [])
        self.assertIsNone(p._key_redo(types.SimpleNamespace(widget=p.text.text)))
        self.assertEqual(p.tl.history, [])
        self.assertEqual(p._key_redo(ev), 'break')
        self.assertEqual(len(p.tl.history), 1)
        self.pump()
        self.assertIsNotNone(p.rendered_now())
        self.assertNoErrors()

    def test_stretch_is_limited_to_the_range(self):
        self.make()
        p, c = self.page, self.page.canvas
        g = c._groups[1]
        y = sum(c.lane('words')) / 2.0
        c.press(g['x1'], y)
        c.release(g['x1'] + 50 * (g['x1'] - g['x0']), y)
        self.pump()
        self.assertLessEqual(p.tl.history[-1]['factor'], p.stretch_limits()[1] + 1e-9)

    def test_drag_phone_edge_and_pause(self):
        tl = self.make()
        p, c = self.page, self.page.canvas
        i = next(k for k, (a, b) in enumerate(c._phones) if b - a >= 12 and tl.phones[k].unit)
        a, b = c.phone_x(i)
        y = sum(c.lane('phones')) / 2.0
        c.press(b, y)
        c.motion(b + (b - a) * 0.5, y)
        c.release(b + (b - a) * 0.5, y)
        self.pump()
        self.assertEqual(p.tl.history[-1]['op'], 'stretch')
        self.assertEqual(p.tl.history[-1]['phones'], [i])
        # a pause: drag sets its length directly
        p.select_word(2)
        p.s_pause.set(0.4)
        p.insert_pause(True)
        self.pump()
        k = next(k for k, ph in enumerate(p.tl.phones) if ph.is_pause and abs(ph.dur - 0.4) < 1e-6)
        a, b = c.phone_x(k)
        c.press(b, y)
        c.release(b + (b - a), y)
        self.pump()
        self.assertEqual(p.tl.history[-1]['op'], 'set_phone')
        self.assertAlmostEqual(p.tl.phones[k].dur, 0.8, delta=0.03)
        self.assertNoErrors()

    def test_drag_pitch_point_and_draw_curve(self):
        tl = self.make()
        p, c = self.page, self.page.canvas
        # a point at a phone boundary: the end of one phone and the start of the next move together
        pt = next(q for q in c.points() if q[3] == 0 and q[2] > 2 and len(c.coincident(q)) == 2)
        x, y, i, k = pt
        (i1, k1), (i2, k2) = sorted(c.coincident(pt))
        self.assertEqual((i2, k2), (i, 0))
        self.assertEqual(tl.phones[i1].f0[k1], tl.phones[i2].f0[k2])
        target = tl.phones[i].f0[k] * 1.6                                # past the top of the view: extrapolated
        ty = c.y_of_hz(target, clamp=False)
        c.press(x, y)
        c.motion(x, ty)
        c.release(x, ty)
        self.pump()
        self.assertEqual(p.tl.history[-1]['op'], 'set_phone')
        self.assertAlmostEqual(p.tl.phones[i2].f0[k2], target, delta=max(3.0, target * 0.03))
        self.assertEqual(p.tl.phones[i1].f0[k1], p.tl.phones[i2].f0[k2])   # no step in the curve
        self.assertEqual(len(p.tl.history), 2)                            # two library edits ...
        p.undo()                                                          # ... one undo step
        self.assertEqual(p.tl.history, [])
        p.redo()
        self.assertEqual(len(p.tl.history), 2)
        # far above everything: limited to the pitch range of the mode
        x, y, i, k = c.points()[0]
        c.press(x, y)
        c.motion(x, -100000)
        c.release(x, -100000)
        self.pump()
        lo, hi = p.hz_limits()
        self.assertEqual(p.tl.phones[i].f0[k], int(hi))
        # draw a falling curve across the middle of the line
        a, b = c.lane('pitch')
        x0, x1 = c.x_of(0.4), c.x_of(1.2)
        c.press(x0, a + 5)
        for s in range(1, 21):
            c.motion(x0 + (x1 - x0) * s / 20.0, a + 5 + (b - a - 10) * s / 20.0)
        c.release(x1, b - 5)
        self.pump()
        h = p.tl.history[-1]
        self.assertEqual(h['op'], 'set_pitch_curve')
        self.assertEqual(h['mode'], 'hz')
        self.assertGreater(h['points'][0][1], h['points'][-1][1])
        self.assertNoErrors()

    def test_selected_word_tab(self):
        tl = self.make()
        p = self.page
        p.scope.set('word')
        p.select_word(None)
        p.apply_pitch()
        self.assertEqual(p.tl.history, [])                               # nothing selected: nothing happens
        self.assertIn('Select a word', self.app.status_var.get())
        p.select_word(4)
        self.assertIn(tl.words[4].text, p.sel_label.cget('text'))
        p.s_pitch.set(1.3)
        p.apply_pitch()
        self.assertEqual(p.tl.history[-1], {'op': 'set_word_pitch', 'word': 4, 'factor': 1.3})
        self.assertEqual(p.s_pitch.value, 1.0)                           # relative: back to 1 after Apply
        p.s_stretch.set(1.5)
        p.apply_stretch()
        p.s_volume.set(0.5)
        p.apply_volume()
        p.s_emph.set(1.0)
        p.apply_emphasis()
        self.assertEqual(p.tl.history[-1]['op'], 'set_emphasis')
        self.assertEqual(p.tl.history[-1]['mode'], 'model')              # the engine is switched off here
        p.s_pause.set(0.25)
        p.insert_pause(False)
        self.assertEqual(p.tl.history[-1]['after_word'], 4)
        self.assertIn('emphasis', p.sel_label.cget('text'))
        p.scope.set('line')
        p.s_stretch.set(0.8)
        p.apply_stretch()
        self.assertEqual(p.tl.history[-1], {'op': 'stretch', 'factor': 0.8})
        p.s_pitch.set(1.2)
        p.apply_pitch()
        self.assertEqual(p.tl.history[-1]['op'], 'set_pitch_curve')
        self.assertEqual(p.tl.history[-1]['mode'], 'factor')
        n = len(p.tl.history)
        p.reset_word()
        self.assertEqual(p.tl.history[-1]['op'], 'reset')
        p.reset_all()
        self.assertEqual(len(p.tl.history), n + 2)
        self.assertEqual([ph.dur for ph in p.tl.phones], [ph.dur for ph in p.tl.base])
        self.pump()
        self.assertNoErrors()

    def test_failed_edit_is_rolled_back(self):
        """Checker finding: an edit that raised half-way (set_pitch_curve with a NaN) left a broken phone
        that made every later render fail. The page validates first, and rolls back an edit that fails
        anyway, however many library steps it had made."""
        self.make()
        p = self.page
        p.select_word(1)
        p.s_pitch.set(1.2)
        p.apply_pitch()
        self.pump()
        good = json.loads(p.tl.to_json())['phones']
        n = len(p.tl.history)

        def half_made(t):
            t.stretch(2.0)
            t.set_volume(0.5)
            raise ValueError('failed half-way')
        self.assertFalse(p.apply_edit('a half-made edit', half_made))
        ok = p.apply_edit('a broken curve', lambda t: t.set_pitch_curve([(0.1, float('nan')), (0.5, 120.0)]))
        self.assertFalse(ok)
        self.assertEqual(len(self.app.errors), 2)
        self.app.errors.clear()
        self.assertEqual(len(p.tl.history), n)
        self.assertEqual(json.loads(p.tl.to_json())['phones'], good)
        self.assertFalse(p.tl.redo())                                    # the broken state cannot come back
        p.tl.render()                                                    # renders again
        p.undo()                                                          # older edits still undo
        self.assertEqual(p.tl.history, [])
        # the drawing path never sends a NaN
        p.draw_curve([(0.1, float('nan')), (0.2, 120.0)])
        self.assertEqual(p.tl.history, [])
        self.assertNoErrors()

    def test_long_sounds(self):
        """Checker finding: 'loop' replayed units for ordinary period rounding, so shortened words came out
        up to 25 % too long. Shorter lines must keep their length with the page's default ('loop')."""
        from voiceforge.gui.pages.editor import long_phones_for, snapshot
        tl = self.make()
        self.assertEqual(long_phones_for(tl, 'auto'), 'loop')
        p = self.page
        self.assertEqual(p.long_var.get(), 'loop')
        for f in (0.5, 0.8):
            short = snapshot(tl)
            short.stretch(f)
            pcm, sr = short.render(long_phones='loop')
            want = sum(ph.dur for ph in short.phones) * sr
            self.assertLess(abs(len(pcm) / want - 1.0), 0.03, f)
        long = snapshot(tl)
        long.stretch(5.0)
        want = sum(ph.dur for ph in long.phones) * long.sample_rate
        self.assertLess(abs(len(long.render(long_phones='loop')[0]) / want - 1.0), 0.03)
        self.assertLess(len(long.render(long_phones='clip')[0]) / want, 0.8)     # clip: very long sounds shorter
        p.long_var.set('clip')
        p._edited_render_only()
        self.pump()
        self.assertEqual(p.rendered_now()['mode'], 'clip')
        p.long_var.set('loop')
        p._edited_render_only()
        self.pump()
        self.assertEqual(p.rendered_now()['mode'], 'loop')

    def test_smoothness_slider(self):
        """Round 4, item 8: the Smoothness slider sets how long sounds loop. A new line takes the slider's value,
        the line keeps it (it is saved with it), and a render made at another value is never taken for the
        current one."""
        from voiceforge.ms.smoothloop import SMOOTHNESS_DEFAULT
        p = self.page
        self.assertEqual(p.smooth.value, SMOOTHNESS_DEFAULT)
        self.addCleanup(p.smooth.set, SMOOTHNESS_DEFAULT)
        p.smooth.set(30, notify=True)
        tl = self.make()
        self.assertEqual(tl.smoothness, 30)
        self.assertTrue(p.smooth.enabled)
        self.assertTrue(p.apply_edit('stretch', lambda t: t.stretch(6.0, word=1)))     # "quick", past one unit
        self.pump()
        r = p.rendered_now()
        self.assertEqual((r['mode'], r['smooth']), ('loop', 30.0))
        self.assertIn('loop smoothly', p.info_label.cget('text'))
        smooth_pcm = r['pcm']
        p.smooth.set(0, notify=True)
        self.assertEqual(p.tl.smoothness, 0.0)
        self.assertIsNone(p.rendered_now())                                 # that render was made at 30
        self.pump()
        r = p.rendered_now()
        self.assertEqual(r['smooth'], 0.0)
        self.assertFalse(np.array_equal(r['pcm'], smooth_pcm))
        self.assertTrue(np.array_equal(r['pcm'], p.tl.render(smoothness=0)[0]))
        self.assertIn('replay their unit', p.info_label.cget('text'))
        self.assertEqual(json.loads(p.tl.to_json())['smoothness'], 0.0)
        # clip: nothing loops, so the slider has nothing to do
        p.long_var.set('clip')
        p._update_controls()
        self.assertFalse(p.smooth.enabled)
        p.long_var.set('loop')
        p._update_controls()
        self.assertTrue(p.smooth.enabled)
        self.assertNoErrors()

    def test_exports_and_timeline_file(self):
        from voiceforge.agent import lwv
        from voiceforge.wavio import read_wav
        tl = self.make('Get out of here, said the wizard.')
        p = self.page
        p.select_word(1)
        p.s_stretch.set(1.4)
        p.apply_stretch()
        self.pump()
        d = os.path.join(self.tmp, 'out')
        os.makedirs(d, exist_ok=True)
        self.app.auto_answers['save_file'] = os.path.join(d, 'line.wav')
        p.export_wav()
        self.pump()
        pcm, sr = read_wav(os.path.join(d, 'line.wav'), dtype=np.int16)
        r = p.rendered_now()
        self.assertTrue(np.array_equal(pcm, r['pcm']))
        self.assertEqual(p.unsaved_names(), [])                           # an export counts as saved
        self.app.auto_answers['save_file'] = os.path.join(d, 'line.lwv')
        p.export_lwv()
        self.pump()
        f = lwv.read_lwv(os.path.join(d, 'line.lwv'))
        self.assertEqual(lwv.validate_lwv(f), [])
        # written at the rate MS Agent plays it at (16000 Hz with words), same length in seconds
        self.assertEqual(f.rate, lwv.AGENT_WORDS_RATE)
        self.assertEqual(f.frames, -(-len(r['pcm']) * f.rate // r['sr']))
        self.assertEqual([w.text for w in f.words], [w.text for w in tl.words])
        starts = [w.start for w in f.words]
        self.assertEqual(starts, sorted(starts))
        self.assertTrue(all(0 <= w.start < w.end <= f.frames for w in f.words))
        self.assertGreater(len(f.phones), len(tl.words))
        # timeline JSON round trip renders the same
        self.app.auto_answers['save_file'] = os.path.join(d, 'line.timeline.json')
        p.save_timeline()
        before = p.rendered_now()['pcm']
        hist = list(p.tl.history)
        self.app.auto_answers['open_file'] = os.path.join(d, 'line.timeline.json')
        p.open_timeline()
        self.pump()
        self.assertNoErrors()
        self.assertEqual(p.tl.history, hist)
        self.assertTrue(np.array_equal(p.rendered_now()['pcm'], before))
        # a file that is not a timeline: a message, the timeline stays
        bad = os.path.join(d, 'bad.json')
        with open(bad, 'w', encoding='utf-8') as fh:
            fh.write('[1, 2]')
        self.app.auto_answers['open_file'] = bad
        p.open_timeline()
        self.assertEqual(len(self.app.errors), 1)
        self.app.errors.clear()
        self.assertEqual(p.tl.history, hist)

    def test_tagged_text(self):
        self.make()
        p = self.page
        self.assertTrue(p.tags.get().strip())
        p.select_word(2)
        p.s_stretch.set(1.6)
        p.apply_stretch()
        self.assertIn('\\Spd=', p.tags.get())
        p.tag_opts['speed'].set(False)
        p.update_tags()
        self.assertNotIn('\\Spd=', p.tags.get())
        p.tag_opts['speed'].set(True)
        p.copy_tags()
        self.assertEqual(self.root.clipboard_get().strip(), p.tags.get().strip())
        self.assertNoErrors()

    def test_say_it_like_i_said_it(self):
        from voiceforge.cli import write_wav_file
        from voiceforge.gui.pages.editor import snapshot
        text = 'Please open the red door slowly.'
        tl = self.make(text, voice='stock:mary')
        p = self.page
        # the "speaker": the same line, 40 % slower and higher (a stand-in for a recording)
        spk = snapshot(tl)
        spk.stretch(1.4)
        spk.set_pitch_curve([(0.0, 1.25), (spk.duration, 1.25)], start=0.0, end=spk.duration + 1, mode='factor')
        pcm, sr = spk.render(long_phones='loop')
        wav = os.path.join(self.tmp, 'take.wav')
        write_wav_file(wav, pcm, sr)
        self.app.auto_answers['open_file'] = wav
        p.load_recording()
        self.pump()
        self.assertNoErrors()
        self.assertEqual(p.tl.history[-1]['op'], 'from_recording')
        self.assertAlmostEqual(p.tl.duration, spk.duration, delta=0.15 * spk.duration)
        self.assertIn('Transferred', p.tr_notes.get())
        self.assertNotIn('disabled', p.my_rec_btn.state())
        self.assertTrue(p.unsaved_names())
        p.tr_pitch.set('none')
        p.reapply_transfer()
        self.pump()
        self.assertEqual(p.tl.history[-1]['op'], 'from_recording')
        self.assertEqual(len(p.tl.history), 1)                           # replaces the first transfer
        p.undo()                                                          # back to before the transfer
        self.assertEqual(p.tl.history, [])
        p.tr_pitch.set('relative')
        # checker finding: a recording of a different (here: three times longer) sentence was accepted silently
        p.transfer(np.concatenate([pcm, pcm, pcm]), sr, 'three times')
        self.pump()
        self.assertIn('check that you said exactly this line', p.tr_notes.get())
        p.undo()
        # a silent take, or one with invalid samples, is refused with a message
        p.transfer(np.zeros(22050, np.int16), 22050, 'silence')
        bad = np.zeros(22050, np.float32)
        bad[100] = np.nan
        p.transfer(bad, 22050, 'nan')
        p.transfer(pcm, 0, 'no rate')
        self.assertEqual(len(self.app.errors), 3)
        self.app.errors.clear()
        # the recorder hands its take to the transfer
        with mock.patch('voiceforge.gui.pages.editor.RecorderDialog') as dlg, \
                mock.patch.object(p, 'transfer') as tr:
            p.record_line()
            on_use = dlg.call_args[0][3]
            on_use(pcm, sr, '')
            tr.assert_called_once()
        self.assertNoErrors()

    def test_speak_in_ms_agent_is_wired(self):
        """The LWV hand-over to voiceforge.agent.msagent.speak (stubbed: nothing appears on screen)."""
        tl = self.make('Merlin flew out of the hat.')
        p = self.page
        p.agent_ok = True
        p._update_controls()
        p.char_var.set('Merlin')
        res = types.SimpleNamespace(ok=True, error='', speak_ms=1200.0, stderr='')
        with mock.patch('voiceforge.agent.msagent.speak', return_value=res) as sp, \
                mock.patch.object(self.app, 'run_job', wraps=self.app.run_job) as rj:
            p.agent_mode.set('lwv')
            p.speak_in_agent()
            self.pump()
            args, kw = sp.call_args
            self.assertEqual(args[0], 'Merlin')
            # round 4, item 9: Cancel (or Esc) stops the character, so the job can be cancelled and hands its
            # cancel on to msagent.speak
            job = [c for c in rj.call_args_list if c[0][0] == 'speaking in MS Agent']
            self.assertEqual(len(job), 1)
            self.assertTrue(job[0][1].get('cancellable', True))
            self.assertFalse(kw['cancel']())
            pcm, sr = kw['audio']
            self.assertEqual(len(pcm), len(p.rendered_now()['pcm']))
            self.assertEqual([w['text'] for w in kw['timeline']['words']], [w.text for w in tl.words])
            self.assertEqual(kw['text'], ' '.join(w.text for w in tl.words))
            self.assertGreaterEqual(kw['timeout'], 60)
            # checker finding: agentspeak stops the speech at its timeout, so a long line gets a longer one
            p.s_stretch.set(4.0)
            p.scope.set('line')
            p.apply_stretch()
            p.scope.set('word')
            p.speak_in_agent()
            self.pump()
            kw = sp.call_args[1]
            secs = len(kw['audio'][0]) / float(kw['audio'][1])
            self.assertGreater(secs, 5.0)
            self.assertGreaterEqual(kw['timeout'], max(60.0, secs + 30.0))
            p.undo()
            p.agent_mode.set('live')
            p.speak_in_agent()
            self.pump()
            kw = sp.call_args[1]
            self.assertEqual(kw['tts_mode_guid'], tl.voice.guid)
            self.assertEqual(kw['language'], 1033)
            self.assertNotIn('audio', kw)
        self.assertIn('Merlin said the line', p.agent_label.cget('text'))
        res2 = types.SimpleNamespace(ok=False, error='speak request failed', speak_ms=0.0, stderr='')
        with mock.patch('voiceforge.agent.msagent.speak', return_value=res2):
            p.speak_in_agent()
            self.pump()
        self.assertEqual(len(self.app.errors), 1)
        self.assertIn('install', self.app.errors[0]['message'])
        self.app.errors.clear()
        p.agent_mode.set('lwv')

    def test_word_menu_and_keys(self):
        self.make()
        p, c = self.page, self.page.canvas
        p.select_word(None)
        p.select_next(1)
        self.assertEqual(p.selected, c._groups[0]['main'])
        p.select_next(1)
        self.assertEqual(p.selected, c._groups[1]['main'])
        p.select_next(-5)
        self.assertEqual(p.selected, c._groups[0]['main'])
        with mock.patch.object(tk.Menu, 'tk_popup') as pop:
            p.word_menu(10, 10)
            pop.assert_called_once()
        p._menu_pause(True)
        self.assertEqual(p.tl.history[-1]['op'], 'insert_pause')
        # tooltips of the canvas follow the item under the pointer
        g = c._groups[0]
        key, text, cur = c.describe((g['x0'] + g['x1']) / 2, sum(c.lane('words')) / 2)
        self.assertEqual(key, ('w', g['main']))
        self.assertIn(p.tl.words[g['main']].text, text)
        key, text, cur = c.describe(g['x1'], sum(c.lane('words')) / 2)
        self.assertEqual(key[0], 'wedge')
        x, y, i, k = c.points()[0]
        self.assertEqual(c.describe(x, y)[0][0], 'pt')
        self.assertNoErrors()

    def test_zoom_and_extreme(self):
        self.make()
        p, c = self.page, self.page.canvas
        pps = c.pps
        c.zoom(2.0)
        self.assertFalse(c.fit)
        self.assertAlmostEqual(c.pps, pps * 2.0, places=3)
        c.fit_view()
        self.root.update()
        self.assertTrue(c.fit)
        self.app.set_extreme(True)
        try:
            self.assertEqual(p.hz_limits()[0], 22.0)
            self.assertEqual(p.s_stretch.hi, 10.0)
            self.assertGreater(p.stretch_limits()[1], 4.0)
        finally:
            self.app.set_extreme(False)
        self.assertEqual(p.s_stretch.hi, 4.0)
        self.assertNoErrors()


# =============================================================================================
# layout at the minimum window size
# =============================================================================================
class TestEditorSourceVoices(_App):
    """TruVoice and TTS3000 in the editor (perform.source), with a made-up engine recording instead of the
    engines (tests/test_perform_source.py tests them for real)."""
    TV, LH = 'truvoice:Adult Male #1', 'tts3000:eng/male'

    def setUp(self):
        super().setUp()
        from tests.test_perform_source import TEXT, synth
        from voiceforge.perform import source
        self.text = TEXT
        self.spoken = synth()
        p = self.page
        p._source_voices = [('TruVoice: Adult Male #1 (Peter)', self.TV), ('TTS3000: Peter (male)', self.LH)]
        p.voice.refresh()
        patch = mock.patch.object(source, 'speak', side_effect=self.fake_speak)
        self.speak = patch.start()
        self.addCleanup(patch.stop)

    def fake_speak(self, kind, value, text):
        from voiceforge.perform import source
        sp = self.spoken
        if kind == 'tts3000':                           # its own sound codes, words by owner
            from tests.test_perform_source import WORD_OF
            return source.Spoken(sp.pcm, sp.rate, [(('82' if n == 'e' else n), a, b, q) for n, a, b, q in sp.phones],
                                 sp.words, [], list(WORD_OF))
        return sp

    def test_truvoice_line(self):
        from voiceforge.perform.source import SourceTimeline
        tl = self.make(self.text, voice=self.TV)
        p = self.page
        self.assertIsInstance(tl, SourceTimeline)
        self.assertEqual(tl.voice.label, 'TruVoice: Adult Male #1 (Peter)')
        self.assertEqual(p.voice.ref, self.TV)
        self.assertIn('TruVoice engine', p.info_label.cget('text'))
        self.assertNotIn('Long sounds', p.info_label.cget('text'))         # no units to replay
        for w in (p.variant_box, p.long_box, p.copy_tags_btn, p.live_radio, p.measure_btn):
            self.assertIn('disabled', w.state(), str(w))
        self.assertFalse(p.smooth.enabled)                                  # nothing loops in a recording
        self.assertIn('Microsoft voices', p.tags.get())
        self.assertTrue(np.array_equal(p.rendered_now()['pcm'], self.spoken.pcm))    # unedited = the recording
        self.assertEqual([g['text'] for g in p.canvas._groups], ['Hello', 'world.', 'Soon!'])
        p.select_word(1)
        p.s_pitch.set(1.3)
        p.apply_pitch()
        p.s_stretch.set(1.5)
        p.apply_stretch()
        p.apply_emphasis()
        self.pump()
        self.assertNoErrors()
        self.assertEqual(p.tl.history[-1]['mode'], 'model')
        r = p.rendered_now()
        self.assertEqual(len(r['pcm']), sum(p.tl.phone_lengths()))
        self.assertGreater(len(r['pcm']), len(self.spoken.pcm))
        for _ in range(3):
            p.undo()
        self.pump()
        self.assertTrue(np.array_equal(p.rendered_now()['pcm'], self.spoken.pcm))
        # the parts that are for Microsoft voices only answer with a message, not an error
        p.copy_tags()
        p.measure_tags()
        self.assertEqual(len(self.app.errors), 1)
        self.app.errors.clear()

    def test_exports_file_and_agent(self):
        from voiceforge.agent import lwv
        from voiceforge.gui.pages.editor import lwv_timeline
        self.make(self.text, voice=self.TV)
        p = self.page
        p.select_word(0)
        p.s_pitch.set(0.8)
        p.apply_pitch()
        self.pump()
        d = os.path.join(self.tmp, 'src')
        os.makedirs(d, exist_ok=True)
        self.app.auto_answers['save_file'] = os.path.join(d, 'tv.lwv')
        p.export_lwv()
        self.pump()
        f = lwv.read_lwv(os.path.join(d, 'tv.lwv'))
        self.assertEqual(lwv.validate_lwv(f), [])
        self.assertEqual([w.text for w in f.words], ['Hello', 'world.', 'Soon!'])
        r = p.rendered_now()
        ph = lwv_timeline(r['tl'], r['spans'], r['pcm'])['phones']
        self.assertEqual([x['ipa'] for x in ph[:3]], ['_', 'h', 'e'])                # TruVoice gives IPA
        # the timeline file: the engine speaks the line again when it is opened
        self.app.auto_answers['save_file'] = os.path.join(d, 'tv.timeline.json')
        p.save_timeline()
        before, hist = r['pcm'], list(p.tl.history)
        p.voice.select('stock:sam')
        n = self.speak.call_count
        self.app.auto_answers['open_file'] = os.path.join(d, 'tv.timeline.json')
        p.open_timeline()
        self.pump()
        self.assertNoErrors()
        self.assertEqual(p.voice.ref, self.TV)
        self.assertEqual(p.tl.history, hist)
        self.assertTrue(np.array_equal(p.rendered_now()['pcm'], before))
        self.assertEqual(self.speak.call_count, n + 1)
        # MS Agent: live (tagged text) is for Microsoft voices; the exact sound is used instead
        p.agent_ok = True
        p._update_controls()
        p.agent_mode.set('live')
        res = types.SimpleNamespace(ok=True, error='', speak_ms=900.0, stderr='')
        with mock.patch('voiceforge.agent.msagent.speak', return_value=res) as sp:
            p.speak_in_agent()
            self.pump()
            kw = sp.call_args[1]
        self.assertIn('audio', kw)
        self.assertEqual(p.agent_mode.get(), 'lwv')
        self.assertNoErrors()

    def test_tts3000_line_and_transfer(self):
        from voiceforge.cli import write_wav_file
        from voiceforge.gui.pages.editor import lwv_timeline, snapshot
        tl = self.make(self.text, voice=self.LH)
        p = self.page
        self.assertEqual(tl.source, 'tts3000')
        self.assertIn('TTS3000 engine', p.info_label.cget('text'))
        self.assertIn('82', [ph.name for ph in tl.phones])
        r = p.rendered_now()
        ev = lwv_timeline(r['tl'], r['spans'], r['pcm'])
        self.assertTrue(ev['phones'])                                     # the mouth follows the loudness
        self.assertTrue(all('name' not in x for x in ev['phones']))
        self.assertEqual([w['text'] for w in ev['words']], ['Hello', 'world.', 'Soon!'])
        # say it like I said it: a slower, higher take of the same line
        spk = snapshot(tl)
        spk.stretch(1.3)
        pcm, sr = spk.render()
        wav = os.path.join(self.tmp, 'lh_take.wav')
        write_wav_file(wav, pcm, sr)
        self.app.auto_answers['open_file'] = wav
        p.load_recording()
        self.pump()
        self.assertNoErrors()
        self.assertEqual(p.tl.source, 'tts3000')
        self.assertEqual(p.tl.history[-1]['op'], 'from_recording')
        self.assertAlmostEqual(p.tl.duration, spk.duration, delta=0.2 * spk.duration)
        # switching to a Microsoft voice gives the Microsoft-only controls back with its timeline
        p.undo()

    def test_voice_box_lists_them_after_the_microsoft_voices(self):
        p = self.page
        labels = list(p.voice.box.cget('values'))
        self.assertIn('TruVoice: Adult Male #1 (Peter)', labels)
        self.assertLess(labels.index('TruVoice: Adult Male #1 (Peter)'), labels.index('TTS3000: Peter (male)'))
        first = min(i for i, lab in enumerate(labels) if lab.startswith(('TruVoice', 'TTS3000')))
        self.assertTrue(all(lab.startswith(('TruVoice', 'TTS3000')) for lab in labels[first:]))   # after the MS voices
        saved = p.tl
        p.tl = None
        try:
            p.voice.select(self.LH)
            p._voice_changed(self.LH)
            self.assertIn('disabled', p.variant_box.state())
            self.assertIn('disabled', p.long_box.state())
            self.assertIsNone(p._variant())
        finally:
            p.tl = saved
            p.voice.select('stock:sam')
            p._refresh_variants()
            p._update_controls()


class TestEditorLayout(unittest.TestCase):
    def check(self, scaling, extreme=False):
        tmp = tempfile.mkdtemp(prefix='vf_gui_editor_layout_')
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
        size_window(self, root, int(MIN_SIZE[0] * s), int(MIN_SIZE[1] * s))
        page = app.show_page('editor')
        if extreme:                                      # red badges showing next to the value boxes
            app.set_extreme(True, persist=False)
            self.addCleanup(lambda: app.set_extreme(False, persist=False))
            for sl, v in ((page.s_stretch, 8.0), (page.s_pitch, 3.5), (page.s_volume, 6.0), (page.s_pause, 20.0),
                          (page.tr_range, 3.0)):
                sl.set(v)
            self.assertEqual(page.s_stretch.badge_text(), 'EXTREME')
        problems = []
        for tab in range(len(page.notebook.tabs())):
            page.notebook.select(tab)
            for _ in range(4):
                root.update()
            vp = page.viewport
            if vp.inner.winfo_reqwidth() > vp.canvas.winfo_width() + 1:
                problems.append('tab %d: needs %d px, has %d' % (tab, vp.inner.winfo_reqwidth(),
                                                                  vp.canvas.winfo_width()))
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
        self.assertGreater(page.canvas.winfo_height(), 100)

    def test_minimum_size(self):
        self.check(None)

    def test_minimum_size_150_percent(self):
        self.check(2.0)

    def test_minimum_size_extreme_badges(self):
        self.check(None, extreme=True)


# =============================================================================================
# with the original engine
# =============================================================================================
@unittest.skipIf(FAST, 'engine test (VOICEFORGE_FAST=1)')
@unittest.skipUnless(_have_stock() and _have_engine(), 'needs the pack and the original engine')
class TestEditorEngine(_App):
    engine = True

    def test_exact_timeline_and_merged_words(self):
        from voiceforge.engines import sapi4
        text = 'Merlin flew out of the hat!'
        tl = self.make(text)
        p = self.page
        self.assertEqual(tl.source, 'engine')
        self.assertIn('Exact', p.info_label.cget('text'))
        ref = sapi4.render(text, voice='Sam')
        self.assertTrue(np.array_equal(p.rendered_now()['pcm'], ref.pcm))      # sample for sample
        self.assertTrue(np.array_equal(p.original[0], ref.pcm))
        # The engine speaks "out of" as one word. Checker finding: "of" had no phones, so a pause "before
        # of" went to the end of the line and its LWV word mark to 0 s. The library now splits the stretch;
        # the page also copes when it cannot (one "out of" block, selected as "out").
        texts = [g['text'] for g in p.canvas._groups]
        self.assertTrue('out of' in texts or ('out' in texts and 'of' in texts), texts)
        of = next(i for i, w in enumerate(tl.words) if w.text == 'of')
        p.select_word(of)
        self.assertIn(tl.words[p.selected].text, ('of', 'out'))
        p.s_pause.set(0.3)
        p.insert_pause(True)
        k = next(i for i, ph in enumerate(p.tl.phones) if ph.is_pause and abs(ph.dur - 0.3) < 1e-6)
        the = next(i for i, w in enumerate(tl.words) if w.text == 'the')
        first_the = min(i for i, ph in enumerate(p.tl.phones) if ph.word == the)
        self.assertLess(k, first_the)                                             # before "of", not at the end
        self.pump()
        r = p.rendered_now()
        from voiceforge.gui.pages.editor import lwv_timeline
        words = lwv_timeline(r['tl'], r['spans'])['words']
        self.assertEqual([w['text'] for w in words], [w.text for w in tl.words])
        starts = [w['start'] for w in words]
        self.assertEqual(starts, sorted(starts))
        self.assertTrue(all(w['end'] > w['start'] > 0 for w in words))
        self.assertNoErrors()

    def test_engine_emphasis_and_measure(self):
        tl = self.make('Are you sure about that?')
        p = self.page
        p.select_word(0)
        p.s_emph.set(1.0)
        p.apply_emphasis()
        self.pump()
        self.assertEqual(p.tl.history[-1]['mode'], 'engine')
        self.assertIn('\\Emp\\', p.tags.get())
        p.measure_tags()
        self.pump()
        text = p.measure_label.cget('text')
        self.assertIn('Measured in the engine', text)
        self.assertIn('ms', text)
        self.assertNoErrors()
        del tl

    @unittest.skipIf(NO_AGENT, 'VOICEFORGE_NO_AGENT=1')
    def test_real_ms_agent(self):
        """Merlin really says the edited line from an LWV file (about 8 s on screen)."""
        p = self.page
        p.refresh_agent()
        if not p.agent_ok or 'Merlin' not in p.char_box.cget('values'):
            self.skipTest('MS Agent with Merlin is not available')
        self.make('Hello there.')
        p.select_word(1)
        p.s_pitch.set(1.4)
        p.apply_pitch()
        p.char_var.set('Merlin')
        p.agent_mode.set('lwv')
        p.speak_in_agent()
        self.pump()
        self.assertNoErrors()
        self.assertIn('Merlin said the line', p.agent_label.cget('text'))


def tearDownModule():
    """Wait for the job threads and free what is left of the windows here, on the Tk thread (a worker thread
    must never free a Tk object: tests/test_gui_threads.py)."""
    from voiceforge.gui import worker
    worker.wait_for_workers(60)
    gc.collect()


if __name__ == '__main__':
    unittest.main()
