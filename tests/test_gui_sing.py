"""The Sing page of the desktop program.

The helper tests need no display. The page tests build the whole program (withdrawn window, dialogs
answered automatically, jobs run synchronously) and drive the page: the melody library, MIDI import
(track and channel), the text notation, tempo and transposition, piano-roll edits, the syllable preview,
voices and ranges, rendering (stubbed, with progress and cancel), exports (WAV, LWV, MIDI, timeline) and
"Sing in MS Agent" (stubbed).

With VOICEFORGE_FAST unset, Mary sings a short tune exactly and TruVoice through PSOLA, and the LWV of
the song is checked.
"""
import gc
import json
import os
import shutil
import tempfile
import tkinter as tk
import unittest
from unittest import mock

import numpy as np

from tests import stand_in_stock_voices
from voiceforge import sing
from voiceforge.errors import VoiceForgeError
from voiceforge.gui.pages import sing as S

FAST = os.environ.get('VOICEFORGE_FAST') == '1'


def _frontend_missing():
    """True when the offline pronunciation data has not been built (a fresh clone: ``voiceforge setup``)."""
    try:
        from voiceforge import firstrun
        return firstrun.needed()
    except Exception:
        return True


NEEDS_SETUP = _frontend_missing()
INTERACTIVE = {'TButton', 'Button', 'TEntry', 'Entry', 'TScale', 'Scale', 'TCombobox', 'TCheckbutton', 'Checkbutton',
               'TRadiobutton', 'Radiobutton', 'TSpinbox', 'Spinbox', 'Listbox', 'Treeview', 'Text', 'TNotebook'}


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


def fake_result(melody, rate=22050, seconds=2.0, engine='exact', tagged=''):
    """A SingResult with a plausible timeline (two words, four phones) and a tone."""
    t = np.arange(int(seconds * rate)) / rate
    pcm = (6000 * np.sin(2 * np.pi * 220 * t)).astype(np.int16)
    tl = sing.SingTimeline(sample_rate=rate, engine=engine, voice='Mary', transpose=-12,
                           words=[{'text': 'hel-lo', 'start': 0.2, 'end': 0.9}, {'text': 'there', 'start': 1.0,
                                                                                  'end': 1.8}],
                           phones=[{'phone': 'HH', 'start': 0.2, 'end': 0.3}, {'phone': 'AH0', 'start': 0.3, 'end': 0.9},
                                   {'phone': 'DH', 'start': 1.0, 'end': 1.1}, {'phone': 'EH1', 'start': 1.1, 'end': 1.8}],
                           messages=['melody transposed by -12 semitones to fit Mary (G2..D#4)'], melody=melody,
                           duration=seconds, tagged_text=tagged)
    return sing.SingResult(pcm, rate, tl)


# =============================================================================================
# helpers (no display)
# =============================================================================================
class TestHelpers(unittest.TestCase):
    def test_lwv_timeline_uses_seconds(self):
        """Regression: SingTimeline times are seconds; handed to the LWV writer as they are, every phone
        lands in the first few samples. sing_lwv_timeline passes them as start_s / end_s."""
        from voiceforge.agent import lwv
        mel = sing.melodies.get('scale')
        res = fake_result(mel)
        tl = S.sing_lwv_timeline(res.timeline)
        self.assertEqual(tl['phones'][1], {'phone': 'AH0', 'start_s': 0.3, 'end_s': 0.9})
        self.assertEqual([w['text'] for w in tl['words']], ['hello', 'there'])
        data, f = lwv.build_lwv(res.pcm, res.rate, None, tl)
        self.assertEqual(lwv.validate_lwv(data), [])
        starts = {p.start for p in f.phones}
        self.assertEqual(f.rate, lwv.AGENT_WORDS_RATE)        # words: the rate MS Agent plays at
        self.assertIn(int(round(0.3 * f.rate)), starts)
        self.assertEqual([w.text for w in f.words], ['hello', 'there'])
        self.assertEqual(f.words[1].start, int(round(1.0 * f.rate)))
        self.assertIsNone(S.sing_lwv_timeline(None))
        self.assertIsNone(S.sing_lwv_timeline(sing.SingTimeline(sample_rate=1, engine='exact', voice='x')))

    def test_library_tips(self):
        cat = sing.melodies.catalog()
        self.assertTrue(cat)
        for c in cat:
            t = S.melody_tip(c)
            self.assertIn(c['title'], t)
            self.assertIn('ublic domain', t)

    def test_track_and_channel_labels(self):
        t = {'index': 1, 'name': 'Melody', 'n_notes': 120, 'channels': [0, 3], 'has_lyrics': True}
        self.assertEqual(S.track_label(t), '2: Melody (120 notes; channels 1, 4; lyrics)')
        self.assertEqual(S.track_label({'index': 0, 'name': '', 'n_notes': 5, 'channels': [9]}),
                         '1: track 1 (5 notes; channel 10)')
        ch = S.channel_choices({'channels': [0, 9]})
        self.assertEqual(ch, [('all channels', None), ('channel 1', 0), ('channel 10 (drums)', 9)])
        self.assertEqual(S.channel_choices(None), [('all channels', None)])

    def test_engine_and_transpose_choices(self):
        self.assertEqual(S.engine_choices('ms'), ['auto', 'exact', 'engine', 'psola'])
        self.assertEqual(S.engine_choices('truvoice'), ['auto', 'psola'])
        self.assertEqual(S.engine_choices('wavesynth'), ['auto', 'wavesynth'])
        self.assertEqual(set(S.ENGINE_LABELS), set(sing.ENGINES))
        self.assertIn(('Wave Synth: Classic', 'wavesynth:Classic'), S.wavesynth_choices())
        self.assertEqual(S.split_voice_key('wavesynth:Robot'), ('wavesynth', 'Robot'))
        self.assertEqual(S.split_voice_key('truvoice:Adult Male #1'), ('truvoice', 'Adult Male #1'))
        self.assertEqual(S.transpose_value('auto', 5), 'auto')
        self.assertEqual(S.transpose_value('fit', 5), 'fit')
        self.assertEqual(S.transpose_value('manual', -12), -12)
        from voiceforge.fx.events import is_vowel
        for v, _ in S.VOWELS:
            self.assertTrue(is_vowel(v), v)
        keys = {p['key'] for p in sing.PARAMS}
        self.assertTrue(set(S.SLIDER_KEYS) <= keys)
        self.assertEqual(keys - set(S.SLIDER_KEYS), {'transpose', 'vowel'})

    def test_roll_geometry(self):
        m = sing.parse_notation('T=120 C4/4 E4/4 R/4 G4/2 C5/4')
        g = S.roll_geometry(m, 600, 150)
        self.assertEqual(len(g['rects']), 4)                                       # the rest is a gap, no box
        xs = [r[1] for r in g['rects']]
        self.assertEqual(xs, sorted(xs))
        self.assertGreater(g['rects'][2][1] - g['rects'][1][3], 0.9 * g['ppb'])     # a beat of rest
        y = [r[4] for r in g['rects']]
        self.assertLess(y[3], y[2])                                                # higher note, higher up
        self.assertLess(y[2], y[0])
        for _, x0, y0, x1, y1 in g['rects']:
            self.assertGreaterEqual(x1 - x0, 3)
            self.assertLess(y0, y1)
        a, b = g['rects'][0], g['rects'][1]
        self.assertLess(a[3], b[1])                                                # a visible gap between notes
        self.assertLessEqual(g['width'], 600)
        long = sing.melodies.get('ode_to_joy')
        gl = S.roll_geometry(long, 300, 150)
        self.assertGreater(gl['width'], 300)                                       # scrolls instead of squeezing
        self.assertGreaterEqual(gl['ppb'], 14)

    @unittest.skipIf(NEEDS_SETUP, 'the offline pronunciation data is not built (run "voiceforge setup")')
    def test_syllable_rows_and_summary(self):
        m = sing.parse_notation('C4/4 D4/4 E4/4 F4/4')
        lm = sing.assign_lyrics(m, 'hel-lo _ %', phones_source='python', underflow='vowel')
        rows = S.syllable_rows(lm)
        self.assertEqual(rows[0][1], 'C4')
        self.assertEqual(rows[0][4], 'hel')
        self.assertTrue(any('held' in r[4] for r in rows))
        self.assertIn('4 notes' if len(m.sung_notes) == 4 else 'notes', S.melody_summary(m))
        self.assertIn('C4 to F4', S.melody_summary(m))

    def test_accuracy_text(self):
        self.assertIn('no note', S.accuracy_text({'n_measured': 0}))
        t = S.accuracy_text({'n_measured': 12, 'mean_abs_cents': 2.25, 'max_abs_cents': 9.0, 'n_unvoiced': 2})
        self.assertIn('12 measured notes', t)
        self.assertIn('mean 2.2 cents', t)
        self.assertIn('2 notes were too short', t)

    def test_manual_topic(self):
        from voiceforge.gui import manual
        topics = {t.id: t for t in manual.load_topics()}
        self.assertIn(S.HELP_TOPIC, topics)
        t = topics[S.HELP_TOPIC]
        self.assertGreater(len(t.plain_text()), 4000)
        anchors = [h[2] for h in t.headings]
        for a in ('choose-a-melody', 'midi-files', 'type-the-notes', 'the-piano-roll', 'lyrics', 'voice-and-range',
                  'render', 'sing-in-ms-agent', 'singing-live-in-ms-agent'):
            self.assertIn(a, anchors)
        for c in sing.melodies.catalog():                                          # the tune table is current
            self.assertIn(c['title'], t.text)


# =============================================================================================
# the page
# =============================================================================================
class PageBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='vf_gui_sing_')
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
                                probe=False, testing=True, synchronous_jobs=True)
        if S.SingPage.key not in cls.app._classes:                     # before the page is registered
            cls.app._classes[S.SingPage.key] = S.SingPage
        cls.page = cls.app.show_page('sing')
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

    def pump(self):
        self.root.update()
        self.app.jobs.wait(120, pump=self.root.update)

    def assertNoErrors(self):
        self.assertEqual(self.app.errors, [], 'unexpected error dialogs: %s' % [e['message'] for e in self.app.errors])


class TestMelody(PageBase):
    def test_tooltips_and_help(self):
        p = self.page
        self.assertFalse(hasattr(p, 'notebook'))                         # one page: no tabs (round 4)
        self.root.update()
        self.assertEqual(missing_tooltips(p), [])
        self.assertEqual(p.help_topic, 'singing')
        self.assertIsNotNone(p.melody)                                   # a tune is loaded at the start
        self.assertNoErrors()

    def test_sliders_take_the_singers_extreme_ranges(self):
        """Each singing slider widens in extreme mode to the range the singer declares (``extreme_min`` /
        ``extreme_max`` in voiceforge.sing.PARAMS). The singer refuses values past a range it does not declare,
        so such a slider keeps its range rather than offer values that fail."""
        from voiceforge.gui.pages import sing as SP
        self.assertEqual(SP.extreme_range({'min': 0.0, 'max': 100.0, 'extreme_min': 0, 'extreme_max': 1200}),
                         (0.0, 1200.0))
        self.assertIsNone(SP.extreme_range({'min': 0.0, 'max': 100.0}))
        specs = {q['key']: q for q in sing.PARAMS}
        for k, s in self.page.sliders.items():
            want = SP.extreme_range(specs[k])
            self.assertEqual(s.ext, None if want is None else (min(want[0], s.normal[0]), max(want[1], s.normal[1])),
                             k)

    def test_library(self):
        p = self.page
        for c in sing.melodies.catalog():
            p.lib_var.set(c['title'])
            p.lib_box.event_generate('<<ComboboxSelected>>')
            self.assertEqual(len(p.melody.notes), len(sing.melodies.get(c['name']).notes), c['name'])
            self.assertIn(c['title'], p._lib_tip())
            self.assertTrue(p.notation.get().strip())
            self.assertEqual(float(p.tempo_var.get()), float(sing.melodies.get(c['name']).tempo))
            self.assertTrue(p.roll.find_all())
        self.assertNoErrors()

    def test_notation_tempo_transpose(self):
        p = self.page
        p.notation.set('T=90 K=G C4/4 D4/8 E4/8 R/4 G4/2')
        p.use_notation()
        self.assertEqual([n.name for n in p.melody.sung_notes], ['C4', 'D4', 'E4', 'G4'])
        self.assertEqual(float(p.tempo_var.get()), 90.0)
        p.tempo_var.set('180')
        p.mtrans_var.set('12')
        p._tempo_changed()
        self.assertEqual([n.name for n in p.melody.sung_notes], ['C5', 'D5', 'E5', 'G5'])
        self.assertEqual([n.name for n in p.base.sung_notes], ['C4', 'D4', 'E4', 'G4'])   # the base is kept
        self.assertAlmostEqual(p.melody.duration_seconds, p.base.duration_seconds / 2, places=3)
        self.assertIn('Key: G', p.key_label.cget('text'))
        p.mtrans_var.set('0')
        p._tempo_changed()
        p.notation.set('C4/4 H9/4')
        p.use_notation()
        self.assertEqual(len(self.app.errors), 1)
        self.assertEqual(p.notation_msg.cget('style'), 'Err.TLabel')
        self.assertEqual([n.name for n in p.melody.sung_notes], ['C4', 'D4', 'E4', 'G4'])  # unchanged

    def test_piano_roll_edits(self):
        p = self.page
        p.notation.set('T=120 C4/4 E4/4 G4/4 C5/4')
        p.use_notation()
        self.root.update()
        p.select_note(1)
        self.assertIn('Note 2: E4', p.note_info.cget('text'))
        p.nudge_note(1)
        self.assertEqual(p.base.notes[1].name, 'F4')
        self.assertEqual(p.sel_note, 1)
        self.assertIn('F4', p.notation.get())
        p.nudge_note(-2)
        self.assertEqual(p.base.notes[1].name, 'D#4')
        p.delete_note()
        self.assertEqual([n.name for n in p.base.sung_notes], ['C4', 'G4', 'C5'])
        self.assertIsNone(p.sel_note)
        self.assertIn('disabled', p.up_btn.state())
        self.assertIn('(edited)', p.source)
        # a click on a note's box selects it
        p.roll.update_idletasks()
        g = S.roll_geometry(p.melody, max(p.roll.winfo_width(), 300),
                            max(p.roll.winfo_height(), int(float(p.roll.cget('height')))))
        i, x0, y0, x1, y1 = g['rects'][1]
        p._roll_click(mock.Mock(x=int((x0 + x1) / 2), y=int((y0 + y1) / 2)))
        self.assertEqual(p.sel_note, i)
        self.assertNoErrors()

    def test_midi_import(self):
        p = self.page
        mel = sing.parse_notation('T=96 C4/4:do D4/4:re E4/4:mi F4/4:fa G4/2')
        path = os.path.join(self.tmp, 'tune.mid')
        sing.write_midi(mel, path)
        self.app.auto_answers['open_file'] = path
        p.open_midi()
        self.assertTrue(p.track_box.cget('values'))
        self.assertIn('5 notes', p.track_var.get())
        self.assertIn('tune.mid', p.midi_label.cget('text'))
        self.assertEqual(p.chan_box.cget('values')[0], 'all channels')
        p.chan_var.set(p.chan_box.cget('values')[-1])
        p.import_midi()
        self.assertEqual([n.name for n in p.melody.sung_notes], ['C4', 'D4', 'E4', 'F4', 'G4'])
        self.assertEqual(round(float(p.tempo_var.get())), 96)
        self.assertIn('MIDI tune.mid', p.source)
        bad = os.path.join(self.tmp, 'bad.mid')
        with open(bad, 'wb') as f:
            f.write(b'not a midi file at all')
        self.app.auto_answers['open_file'] = bad
        p.open_midi()
        self.assertEqual(len(self.app.errors), 1)


class TestLyricsAndRender(PageBase):
    def setUp(self):
        super().setUp()
        stand_in_stock_voices(self, self.app.session)     # the renders are mocked: no Mary needed (CI)

    def test_syllable_preview(self):
        p = self.page
        p.notation.set('C4/4 D4/4 E4/4 F4/4 G4/4')
        p.use_notation()
        p.lyrics_panel.set('hel-lo good friend _')
        p.phones_var.set('python')
        try:
            p.preview_syllables()
            self.pump()
        except VoiceForgeError as e:                                       # no offline pronunciations here
            self.skipTest(str(e))
        if self.app.errors:
            self.skipTest('lyrics need the engine here: %s' % self.app.errors[0]['message'])
        rows = [p.syl_tree.item(i, 'values') for i in p.syl_tree.get_children()]
        self.assertEqual([r[4] for r in rows][:4], ['hel', 'lo', 'good', 'friend'])
        self.assertIn('held', rows[4][4])
        self.assertIs(p.shown_melody(), p.lyric_melody)
        texts = [p.roll.itemcget(i, 'text') for i in p.roll.find_all() if p.roll.type(i) == 'text']
        self.assertIn('hel', texts)
        p.lyrics_panel.set('other words now')
        p._lyrics_modified()
        self.assertIsNot(p.shown_melody(), p.lyric_melody)                 # the preview is out of date
        self.assertNoErrors()

    def test_voices_and_range(self):
        p = self.page
        keys = [k for _, k in p._voice_items]
        for k in ('ms:stock:sam', 'ms:stock:mary', 'ms:stock:mike'):
            self.assertIn(k, keys)
        rng = {'low': 43, 'high': 63, 'low_hz': 98.0, 'high_hz': 311.1, 'low_name': 'G2', 'high_name': 'D#4',
               'median_hz': 180.0, 'sweet': 53}
        p._ranges['ms:stock:mary'] = rng
        p.set_voice('ms:stock:mary')
        self.assertEqual(p.engine_box.cget('values'), tuple(S.ENGINE_LABELS[k][0] for k in S.engine_choices('ms')))
        p.notation.set('C4/4 E4/4 G4/4 C5/4')
        p.use_notation()
        self.assertIn('G2 to D#4', p.range_label.cget('text'))
        self.assertIn('12 semitones lower', p.range_label.cget('text'))
        p.fit_var.set(S.FIT_CHOICES[2][1])
        p._fit_changed()
        self.assertNotIn('disabled', p.semi_box.state())
        p.semi_var.set('0')
        p._range_text()
        self.assertIn('3 notes outside', p.range_label.cget('text'))          # E4, G4 and C5 above D#4
        self.assertEqual(p.params()['transpose'], 0)
        p.fit_var.set(S.FIT_CHOICES[0][1])
        p._fit_changed()
        self.assertIn('disabled', p.semi_box.state())
        # round 4, item 8: Smoothness is a slider of the exact path (Microsoft voices); other paths grey it out
        sm = p.sliders['smoothness']
        self.assertEqual(p.params()['smoothness'], 50.0)
        self.assertTrue(sm.enabled)
        p.engine_var.set(S.ENGINE_LABELS['engine'][0])
        p._update_exact_only()
        self.assertFalse(sm.enabled)
        p.engine_var.set(S.ENGINE_LABELS['auto'][0])
        p._update_exact_only()
        self.assertTrue(sm.enabled)
        tv = [k for k in keys if k.startswith('truvoice:')]
        if tv:
            p._ranges[tv[0]] = dict(rng, low_name='C#2', high_name='C#4')
            p.set_voice(tv[0])
            self.assertEqual(p.engine_box.cget('values'), tuple(S.ENGINE_LABELS[k][0] for k in ('auto', 'psola')))
            self.assertFalse(sm.enabled)
        # the Wave Synth's presets sing too (they are listed always: nothing to install)
        self.assertIn('wavesynth:Classic', keys)
        p._ranges['wavesynth:Robot'] = dict(rng, low_name='G#1', high_name='D#4')
        p.set_voice('wavesynth:Robot')
        self.assertEqual(p.engine_box.cget('values'), tuple(S.ENGINE_LABELS[k][0] for k in ('auto', 'wavesynth')))
        self.assertFalse(sm.enabled)
        self.assertEqual(p._singer('wavesynth:Robot'), 'wavesynth:Robot')
        p.set_voice('ms:stock:mary')
        self.assertTrue(sm.enabled)
        self.assertNoErrors()

    def test_render_exports_and_agent(self):
        p = self.page
        p.notation.set('T=120 C4/4 D4/4 E4/4 F4/4')
        p.use_notation()
        p._ranges.setdefault('ms:stock:mary', {'error': 'not measured in this test'})
        p.set_voice('ms:stock:mary')
        p.lyrics_panel.set('hel-lo there')
        p.sliders['vibrato_cents'].set(30)
        calls = {}

        def fake_render(voice, melody, engine='auto', text=None, **kw):
            calls.update(voice=voice, melody=melody, engine=engine, text=text, kw=kw)
            kw['progress'](0.5, 'halfway')
            self.assertFalse(kw['cancel']())
            return fake_result(melody, tagged='\\Pit=200\\ hello')
        with mock.patch('voiceforge.sing.render_result', side_effect=fake_render), \
                mock.patch.object(p.app, 'play') as play:
            p.render()
            self.pump()
        self.assertNoErrors()
        self.assertEqual(calls['text'], 'hel-lo there')
        self.assertEqual(calls['engine'], 'auto')
        self.assertEqual(calls['kw']['vibrato_cents'], 30.0)
        self.assertEqual(calls['kw']['transpose'], 'auto')
        self.assertEqual(calls['kw']['vowel'], 'AA1')
        self.assertEqual(calls['kw']['phones_source'], 'auto')
        self.assertEqual(calls['melody'].to_notation(), p.melody.to_notation())
        self.assertEqual(self.app.jobs.history[-1].fraction, 0.5)
        play.assert_called_once()
        self.assertFalse(p.is_stale())
        self.assertIn('transposed by -12', p.messages.get())
        self.assertNotIn('disabled', p.tags_btn.state())
        # exports
        from voiceforge.agent import lwv
        path = os.path.join(self.tmp, 'song.lwv')
        self.app.auto_answers['save_file'] = path
        p.export_lwv()
        f = lwv.read_lwv(path)
        self.assertEqual(lwv.validate_lwv(path), [])
        self.assertEqual([w.text for w in f.words], ['hello', 'there'])
        self.assertEqual(f.rate, lwv.AGENT_WORDS_RATE)       # the rate MS Agent plays it at (round 4, item 4)
        self.assertEqual(f.words[1].start, int(round(1.0 * f.rate)))
        mid = os.path.join(self.tmp, 'song.mid')
        self.app.auto_answers['save_file'] = mid
        p.export_midi()
        self.assertEqual(len(sing.parse_midi(mid).sung_notes), 4)
        js = os.path.join(self.tmp, 'song.json')
        self.app.auto_answers['save_file'] = js
        p.export_timeline()
        with open(js, encoding='utf-8') as fh:
            self.assertEqual(json.load(fh)['format'], 'voiceforge.sing.timeline/1')
        p.copy_tagged()
        self.assertEqual(self.root.clipboard_get(), '\\Pit=200\\ hello')
        # MS Agent: the LWV timeline in seconds, a timeout longer than the song
        from voiceforge.agent.msagent import SpeakResult
        ok = SpeakResult(ok=True, returncode=0, summary={'ok': True}, events=[], captures=[], stderr='')
        with mock.patch('voiceforge.gui.pages.effects.agent_available', return_value=(True, '')), \
                mock.patch('voiceforge.agent.msagent.speak', return_value=ok) as speak:
            p.char_var.set('Peedy')
            p.sing_in_agent()
            self.pump()
        args, kw = speak.call_args
        self.assertEqual(args[0], 'Peedy')
        self.assertIs(kw['audio'][0], p.result.pcm)
        self.assertEqual(kw['timeline']['phones'][1]['start_s'], 0.3)
        self.assertGreaterEqual(kw['timeout'], 60)
        self.assertFalse(kw['cancel']())                 # round 4, item 9: Cancel stops the character
        self.assertIn('Peedy sang', p.agent_state.cget('text'))
        self.assertNoErrors()

    def test_stale_render_runs_first_and_cancel_is_quiet(self):
        p = self.page
        p.notation.set('C4/4 G4/4')
        p.use_notation()
        with mock.patch('voiceforge.sing.render_result', side_effect=lambda v, m, **kw: fake_result(m)) as r, \
                mock.patch.object(p.app, 'play'):
            self.assertTrue(p.is_stale())
            self.app.auto_answers['save_file'] = os.path.join(self.tmp, 'first.lwv')
            p.export_lwv()                                                # renders, then saves
            self.pump()
            self.assertEqual(r.call_count, 1)
            self.assertTrue(os.path.isfile(os.path.join(self.tmp, 'first.lwv')))
            p.sliders['glide'].set(0.0)                                  # any change makes it stale again
            self.assertTrue(p.is_stale())
        with mock.patch('voiceforge.sing.render_result', side_effect=VoiceForgeError('cancelled')):
            p.render()
            self.pump()
        self.assertNoErrors()                                            # a cancelled render is no error
        self.assertIn('disabled', p.cancel_btn.state())
        with mock.patch('voiceforge.sing.render_result', side_effect=VoiceForgeError('the melody is too low')):
            p.render()
            self.pump()
        self.assertEqual(len(self.app.errors), 1)
        self.assertIn('too low', self.app.errors[0]['message'])


class TestThreadedRender(PageBase):
    def setUp(self):
        super().setUp()
        stand_in_stock_voices(self, self.app.session)     # the render is mocked: no Mary needed (CI)

    def test_progress_bar_and_cancel(self):
        """In the real program the render runs in a thread: the page's own bar follows its progress and
        Cancel stops it without an error message."""
        import threading
        import time
        p = self.page
        p.notation.set('C4/4 E4/4 G4/4')
        p.use_notation()
        started = threading.Event()

        def slow(voice, melody, **kw):
            for i in range(400):
                kw['progress'](i / 400.0, 'note %d' % i)      # raises JobCancelled once cancelled
                started.set()
                time.sleep(0.01)
            return fake_result(melody)

        def pump_for(seconds, until=lambda: False):
            t0 = time.time()
            while time.time() - t0 < seconds and not until():
                self.root.update()
                time.sleep(0.02)
        self.app.jobs.synchronous = False
        try:
            with mock.patch('voiceforge.sing.render_result', side_effect=slow), mock.patch.object(p.app, 'play'):
                p.render()
                self.assertIsNotNone(p._job)
                self.assertNotIn('disabled', p.cancel_btn.state())
                self.assertIn('disabled', p.sing_btn.state())
                pump_for(10, started.is_set)
                pump_for(5, lambda: float(p.progress.cget('value')) > 0)
                self.assertGreater(float(p.progress.cget('value')), 0)
                self.assertTrue(p.progress_msg.cget('text').startswith('note '))
                p.cancel_render()
                self.app.jobs.wait(30, pump=self.root.update)
                pump_for(0.5)
        finally:
            self.app.jobs.synchronous = True
        self.assertNoErrors()
        self.assertIsNone(p._job)
        self.assertIn('disabled', p.cancel_btn.state())
        self.assertNotIn('disabled', p.sing_btn.state())
        self.assertIn('cancelled', self.app.status_var.get())
        self.assertIsNone(p.result if p.result is not None and p.result_key == p._render_key() else None)


@unittest.skipIf(FAST, 'engine test (VOICEFORGE_FAST=1)')
class TestRealSinging(PageBase):
    def test_mary_exact_and_truvoice(self):
        p = self.page
        p.notation.set('T=120 C4/4 E4/4 G4/4 C5/2')
        p.use_notation()
        p.lyrics_panel.set('')
        p.set_voice('ms:stock:mary')
        with mock.patch.object(p.app, 'play'):
            p.render()
            self.pump()
        self.assertNoErrors()
        res = p.result
        self.assertEqual(res.timeline.engine, 'exact')
        self.assertGreater(res.seconds, 1.5)
        p.measure()
        self.pump()
        self.assertIn('Pitch accuracy', p.messages.get())
        from voiceforge.agent import lwv
        path = os.path.join(self.tmp, 'mary.lwv')
        self.app.auto_answers['save_file'] = path
        p.export_lwv()
        f = lwv.read_lwv(path)
        self.assertEqual(lwv.validate_lwv(path), [])
        self.assertGreater(len(f.phones), 2)
        self.assertGreater(max(ph.start for ph in f.phones), res.rate // 2)   # spread over the song, in samples
        tv = [k for _, k in p._voice_items if k.startswith('truvoice:')]
        if not tv:
            self.skipTest('TruVoice is not installed')
        p.set_voice(tv[0])
        with mock.patch.object(p.app, 'play'):
            p.render()
            self.pump()
        self.assertNoErrors()
        self.assertEqual(p.result.timeline.engine, 'psola')


def tearDownModule():
    """Wait for the job threads and free what is left of the windows here, on the Tk thread (a worker thread
    must never free a Tk object: tests/test_gui_threads.py)."""
    from voiceforge.gui import worker
    worker.wait_for_workers(60)
    gc.collect()


if __name__ == '__main__':
    unittest.main()
