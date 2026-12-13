"""The Wave Synth page of the desktop program (round 4, item 7).

The helper tests need no display. The page tests build the whole program (withdrawn window, dialogs
answered automatically, jobs run synchronously) and drive the page: presets into the controls and back,
greying out what does not apply, the LFO depth's unit, voice files, speaking (the reader is stubbed with a
line built by hand, so no engine is needed), the exports (WAV, LWV) and Speak in MS Agent (stubbed).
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

from voiceforge import wavesynth as W
from voiceforge.gui.pages import wavesynth as P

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


def hello_line():
    return W.PhoneLine.from_phones([('', 0.05), ('HH', 0.07), ('AH0', 0.06), ('L', 0.06), ('OW1', 0.25), ('', 0.1),
                                    ('DH', 0.05), ('EH1', 0.2), ('R', 0.08), ('', 0.05)],
                                   words=[('Hello', [1, 2, 3, 4]), ('there', [6, 7, 8])], text='Hello there.')


# =============================================================================================
# helpers (no display)
# =============================================================================================
class TestHelpers(unittest.TestCase):
    def test_lfo_depth_units(self):
        self.assertEqual(P.lfo_depth_spec('pitch'), (0.0, 1200.0, 120.0, 1.0, 'cents'))
        self.assertEqual(P.lfo_depth_spec('filter'), (0.0, 4.0, 1.5, 0.05, 'octaves'))
        self.assertEqual(P.lfo_depth_spec('pulse_width')[4], '%')

    def test_choices(self):
        p = W.PARAM['method']
        self.assertEqual(P.choice_value(p, P.choice_labels(p)[2]), 'vocoder')
        self.assertEqual(P.choice_value(W.PARAM['rate'], '16000 Hz'), 16000)
        self.assertEqual(set(P.GROUP_TIPS), {g for g, _ in W.GROUPS})


# =============================================================================================
# the page
# =============================================================================================
class PageBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='vf_gui_wavesynth_')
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
        cls.page = cls.app.show_page('wavesynth')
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
        cls.app = cls.root = cls.page = None
        gc.collect()

    def setUp(self):
        self.app.errors.clear()
        self.app.messages.clear()
        self.app.auto_answers.clear()
        self.page.use_preset('Classic')

    def pump(self):
        self.root.update()
        self.app.jobs.wait(120, pump=self.root.update)

    def assertNoErrors(self):
        self.assertEqual(self.app.errors, [], 'unexpected error dialogs: %s' % [e['message'] for e in self.app.errors])


class TestControls(PageBase):
    def test_page_is_registered_with_help(self):
        from voiceforge.gui import manual
        self.assertIsInstance(self.page, P.WaveSynthPage)
        self.assertIn(P.HELP_TOPIC, {t.id for t in manual.load_topics()})
        self.assertIn('wavesynth', self.app.page_order)

    def test_every_control_has_a_tooltip(self):
        for g, _ in W.GROUPS:                          # every tab, as it is shown
            self.page.notebook.select(self.page.tabs[g])
            self.pump()
        self.assertEqual(missing_tooltips(self.page), [])
        self.assertEqual(set(self.page.widgets), set(W.PARAM))

    def test_every_preset_round_trips(self):
        p = self.page
        for name in W.preset_names():
            with self.subTest(preset=name):
                p.preset_var.set(name)
                p.preset_box.event_generate('<<ComboboxSelected>>')
                self.pump()
                self.assertEqual(p.read_voice(), W.preset(name))
                self.assertTrue(p.desc.cget('text').startswith(name + ':'))
        self.assertNoErrors()

    def test_what_does_not_apply_is_greyed_out(self):
        p = self.page
        state = lambda k: 'disabled' not in p.widgets[k].state() if not hasattr(p.widgets[k], 'set_enabled') \
            else p.widgets[k].enabled                                                    # noqa: E731
        self.assertTrue(state('buzz'))
        self.assertFalse(state('chip_wave'))
        self.assertFalse(state('vibrato_depth'))
        self.assertFalse(state('glide_time'))
        p.vars['method'].set(W.PARAM['method'].choice_label('oscillators'))
        p._changed('method')
        self.assertFalse(state('buzz'))
        self.assertTrue(state('chip_wave'))
        self.assertFalse(state('pulse_width'))
        p.vars['chip_wave'].set(W.PARAM['chip_wave'].choice_label('pulse'))
        p._changed('chip_wave')
        self.assertTrue(state('pulse_width'))
        p.vars['vibrato_on'].set(True)
        p._changed('vibrato_on')
        self.assertTrue(state('vibrato_depth'))
        p.vars['pitch_mode'].set(W.PARAM['pitch_mode'].choice_label('glide'))
        p._changed('pitch_mode')
        self.assertTrue(state('glide_time'))
        self.assertIn('(changed)', p.desc.cget('text'))
        p.reset_voice()
        self.assertEqual(p.read_voice(), W.preset('Classic'))
        self.assertNotIn('(changed)', p.desc.cget('text'))

    def test_lfo_depth_follows_its_target(self):
        p = self.page
        depth = p.widgets['lfo1_depth']
        self.assertFalse(depth.enabled)
        p.vars['lfo1_target'].set(W.PARAM['lfo1_target'].choice_label('filter'))
        p._changed('lfo1_target')
        self.assertEqual((depth.hi, depth.value, depth.unit.cget('text')), (4.0, 1.5, 'octaves'))
        self.assertTrue(depth.enabled)
        p.vars['lfo1_target'].set(W.PARAM['lfo1_target'].choice_label('pitch'))
        p._changed('lfo1_target')
        self.assertEqual((depth.hi, depth.value, depth.unit.cget('text')), (1200.0, 120.0, 'cents'))
        v = p.read_voice()
        self.assertEqual((v['lfo1_target'], v['lfo1_depth']), ('pitch', 120.0))

    def test_voice_files(self):
        p = self.page
        p.use_preset('Robot')
        p.widgets['pitch'].set(80)
        p._changed('pitch')
        path = os.path.join(self.tmp, 'tin man.wsv')
        self.app.auto_answers['save_file'] = path
        p.save_voice()
        v, name = W.load_voice(path)
        self.assertEqual((name, v['pitch'], v['ring_on']), ('tin man', 80.0, True))
        self.assertTrue(p.desc.cget('text').startswith('tin man:'))
        p.use_preset('Chip')
        self.app.auto_answers['open_file'] = path
        p.open_voice()
        self.assertEqual(p.read_voice(), v)
        bad = os.path.join(self.tmp, 'bad.wsv')
        with open(bad, 'w', encoding='utf-8') as f:
            f.write('{"format": "something else"}')
        self.app.auto_answers['open_file'] = bad
        p.open_voice()
        self.assertEqual(len(self.app.errors), 1)
        self.assertEqual(p.read_voice(), v)                 # nothing changed


class TestSpeaking(PageBase):
    def test_speak_export_and_ms_agent(self):
        p = self.page
        p.text_box.set('Hello there.')
        with mock.patch('voiceforge.wavesynth.read_line', return_value=hello_line()) as rl:
            self.assertTrue(p.is_stale())
            p.speak()
            self.pump()
            self.assertEqual(rl.call_count, 1)
            res = p.result
            self.assertIsNotNone(res)
            self.assertEqual(res['rate'], 11025)
            self.assertFalse(p.is_stale())
            self.assertIsNotNone(p.player.pcm)
            # a change of the voice makes the sound again; the reading is kept
            p.vars['echo_on'].set(True)
            p._changed('echo_on')
            self.assertTrue(p.is_stale())
            wav = os.path.join(self.tmp, 'hello.wav')
            self.app.auto_answers['save_file'] = wav
            p.export_wav()                                     # speaks first, then saves
            self.pump()
            self.assertEqual(rl.call_count, 1)
            self.assertTrue(p.result['voice']['echo_on'])
            from voiceforge.wavio import read_wav
            pcm, rate = read_wav(wav, dtype=np.int16)
            self.assertTrue(np.array_equal(pcm, p.result['pcm']))
            lwv_path = os.path.join(self.tmp, 'hello.lwv')
            self.app.auto_answers['save_file'] = lwv_path
            p.export_lwv()
            from voiceforge.agent import lwv
            self.assertEqual(lwv.validate_lwv(lwv_path), [])
            info = lwv.read_lwv(lwv_path)
            self.assertEqual([w.text for w in info.words], ['Hello', 'there'])
            # another text: the reader reads again
            p.text_box.set('Bye.')
            p.speak()
            self.pump()
            self.assertEqual(rl.call_count, 2)
        from voiceforge.agent.msagent import SpeakResult
        ok = SpeakResult(ok=True, returncode=0, summary={'ok': True}, events=[], captures=[], stderr='')
        with mock.patch('voiceforge.gui.pages.effects.agent_available', return_value=(True, '')), \
                mock.patch('voiceforge.agent.msagent.speak', return_value=ok) as speak:
            p.char_var.set('Peedy')
            p.speak_in_agent()
            self.pump()
        args, kw = speak.call_args
        self.assertEqual(args[0], 'Peedy')
        self.assertIs(kw['audio'][0], p.result['pcm'])
        self.assertEqual(kw['timeline'], W.lwv_timeline(p.result['line'], p.result['voice']))
        self.assertGreaterEqual(kw['timeout'], 60)
        self.assertFalse(kw['cancel']())
        self.assertIn('Peedy said', p.agent_state.cget('text'))
        self.assertNoErrors()

    def test_nothing_to_say(self):
        p = self.page
        p.text_box.set('   ')
        p.speak()
        self.assertEqual(len(self.app.errors), 1)
        self.assertIn('Type something', self.app.errors[0]['message'])

    def test_the_reader_is_part_of_the_voice(self):
        p = self.page
        p.vars['reader'].set('Mary')
        p._changed('reader')
        self.assertEqual(p.read_voice()['reader'], 'mary')
        p.text_box.set('Hello there.')
        with mock.patch('voiceforge.wavesynth.read_line', return_value=hello_line()) as rl:
            p.speak()
            self.pump()
        self.assertEqual(rl.call_args[0][1]['reader'], 'mary')
        self.assertNoErrors()


if __name__ == '__main__':
    unittest.main()
