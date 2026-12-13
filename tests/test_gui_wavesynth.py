"""The Wave Synth page of the desktop program (round 4, item 7).

The helper tests need no display. The page tests build the whole program (withdrawn window, dialogs
answered automatically, jobs run synchronously) and drive the page: presets into the controls and back,
greying out what does not apply, the LFO depth's unit, voice files, speaking (the reader is stubbed with a
line built by hand, so no engine is needed), the exports (WAV, LWV) and Speak in MS Agent (stubbed).
Every change is heard: a change of the voice makes the line again by itself (and plays it with Play each change),
Listen's Play plays the line as the controls set it now, a tool's setting switches the tool on, and requests made
while a line is being made wait for it (round 4 feedback: "None of the settings in Wave Synth do anything").
"""
import gc
import json
import os
import shutil
import tempfile
import time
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
        cls.page.remake_delay_ms = None     # the tests that need it turn the remaking after a change on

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
        p = self.page
        p.line = p.line_key = p.result = p.result_key = None      # each test starts with nothing spoken
        p._want = p._job = None
        p._show_result()
        p.autoplay_var.set(True)
        p.use_preset('Classic')

    def pump(self):
        self.root.update()
        self.app.jobs.wait(120, pump=self.root.update)

    def wait_remake(self):
        """Until the line is made again after a change (the remaking waits remake_delay_ms first)."""
        t0 = time.time()
        while (self.page._remake_after is not None or self.page.making()) and time.time() - t0 < 30:
            self.root.update()
            time.sleep(0.005)
        self.pump()

    def capture_play(self):
        """app.play patched: the PCM of every line played is appended to the returned list."""
        played = []
        patch = mock.patch.object(self.app, 'play', side_effect=lambda pcm, rate: played.append(np.array(pcm)))
        patch.start()
        self.addCleanup(patch.stop)
        return played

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

    def state(self, key):
        w = self.page.widgets[key]
        return w.enabled if hasattr(w, 'set_enabled') else 'disabled' not in w.state()

    def test_what_cannot_apply_is_greyed_out(self):
        p, state = self.page, self.state
        self.assertTrue(state('buzz'))
        self.assertFalse(state('chip_wave'))
        self.assertTrue(state('vibrato_depth'))            # a tool's settings: changing one switches it on
        self.assertFalse(state('glide_time'))
        p.vars['method'].set(W.PARAM['method'].choice_label('oscillators'))
        p._changed('method')
        self.assertFalse(state('buzz'))
        self.assertTrue(state('chip_wave'))
        self.assertFalse(state('pulse_width'))
        self.assertFalse(state('growl_on'))                # the growl is part of the formant filters
        self.assertFalse(state('growl'))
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

    def test_a_greyed_out_slider_has_a_grey_knob(self):
        from voiceforge.gui import theme
        imgs = theme.element_images(theme.PALETTES['light'])
        self.assertNotEqual(imgs['thumb_dis'], imgs['thumb'])
        self.assertIn('vf_el_thumb_dis', self.root.image_names())
        self.assertIn('disabled', self.page.widgets['pulse_width'].scale.state())

    def test_a_tools_setting_switches_it_on(self):
        p = self.page
        self.assertFalse(p.control_value('vibrato_on'))
        p.widgets['vibrato_depth'].scale.set(80)          # as a drag does it
        self.assertTrue(p.control_value('vibrato_on'))
        self.assertEqual(p.read_voice()['vibrato_depth'], 80.0)
        self.assertTrue(W.applies(p.voice)['vibrato_depth'])
        p.vars['echo_on'].set(False)
        p._changed('echo_on')
        p.widgets['echo_delay'].set(400)
        p._changed('echo_delay')
        self.assertTrue(p.control_value('echo_on'))
        # a list switch: the LFO moves the pitch, its depth in cents
        p.vars['lfo2_shape'].set(W.PARAM['lfo2_shape'].choice_label('square'))
        p._changed('lfo2_shape')
        self.assertEqual(p.control_value('lfo2_target'), 'pitch')
        self.assertEqual(p.widgets['lfo2_depth'].unit.cget('text'), 'cents')
        p.widgets['arpeggio_rate'].set(25)
        p._changed('arpeggio_rate')
        self.assertEqual(p.control_value('arpeggio'), 'major')
        # a switch already on stays as it is
        p.vars['lfo2_target'].set(W.PARAM['lfo2_target'].choice_label('volume'))
        p._changed('lfo2_target')
        p.widgets['lfo2_rate'].set(9)
        p._changed('lfo2_rate')
        self.assertEqual(p.control_value('lfo2_target'), 'volume')
        self.assertNoErrors()

    def test_lfo_depth_follows_its_target(self):
        p = self.page
        depth = p.widgets['lfo1_depth']
        self.assertTrue(depth.enabled)                     # usable while the LFO is off (it switches it on)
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


class TestLiveInAgent(PageBase):
    """Live in MS Agent…: the voice becomes a Fantasia X voice on the Effects page, and back."""
    def setUp(self):
        super().setUp()
        from voiceforge import fantasiax as fxx
        self.fxx = fxx
        self.eff = self.app.page('effects')
        cfg = fxx.FantasiaXConfig()
        cfg.path = os.path.join(self.tmp, 'FantasiaX.json')
        self.eff._load_config(cfg)
        for name, value in (('dll_path', None), ('wavesynth_reader_problem', '')):
            patch = mock.patch.object(fxx, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_add_update_and_edit(self):
        p, eff = self.page, self.eff
        p.use_preset('Robot')
        p.live_in_agent()
        self.assertNoErrors()
        self.assertEqual(self.app.current_page, 'effects')
        self.assertEqual(str(eff.notebook.select()), str(eff.tab_modes))
        self.assertTrue(eff.cfg_dirty)
        [m] = eff.cfg.modes
        self.assertEqual(m.name, 'Wave Synth: Robot (Sam)')
        self.assertEqual(m.chain, self.fxx.wavesynth_chain(W.preset('Robot')))
        self.assertEqual(eff._mode().mode_guid, m.mode_guid)                 # selected in the list
        self.assertEqual(p.live_guid, m.mode_guid)
        self.assertIn('Install-FantasiaX.ps1', self.app.status_var.get())
        self.assertIn(m.mode_guid, self.app.status_var.get())
        self.assertIn('Wave Synth voice', eff.mode_tree.item(eff.mode_tree.selection()[0], 'values'))
        # changed: the same voice (name, TTSModeID) gets the new settings
        self.app.show_page('wavesynth')
        p.widgets['pitch'].set(150.0, notify=True)
        p.live_in_agent()
        [m2] = eff.cfg.modes
        self.assertEqual((m2.name, m2.mode_guid), (m.name, m.mode_guid))
        self.assertEqual(m2.chain[0]['voice']['pitch'], 150.0)
        self.assertEqual(m2.chain[0]['settings']['pitch'], 150.0)
        self.assertIn('read by Sam', m2.description)
        # another reader: its name, gender and reader follow; still the same TTSModeID
        p.vars['reader'].set(P.choice_labels(W.PARAM['reader'])[1])
        p._changed('reader')
        self.assertEqual(p.read_voice()['reader'], 'mary')
        p.live_in_agent()
        [m3] = eff.cfg.modes
        self.assertEqual((m3.name, m3.mode_guid, m3.gender), ('Wave Synth: Robot (Mary)', m.mode_guid, 1))
        self.assertEqual(m3.base.mode_guid, self.fxx.stock_base('mary')['mode_guid'])
        self.assertIn('read by Mary', m3.description)
        self.assertEqual(eff.cfg.problems(), [])
        # Edit its chain on the Effects page opens it here
        p.use_preset('Classic')
        self.assertIsNone(p.live_guid)
        self.app.show_page('effects')
        eff.edit_mode_chain()
        self.assertEqual(self.app.current_page, 'wavesynth')
        self.assertEqual(p.live_guid, m.mode_guid)
        self.assertEqual(p.read_voice(), m3.chain[0]['voice'])
        self.assertEqual(p.source_name, m3.name)
        self.assertIn(m3.name, p._live_tip() + self.app.status_var.get())
        # a preset is a new voice; changed, it is "custom"
        p.use_preset('Classic')
        p.widgets['speed'].set(130, notify=True)
        self.assertEqual(p.live_name(), 'Classic custom')
        p.live_in_agent()
        self.assertEqual([x.name for x in eff.cfg.modes], ['Wave Synth: Robot (Mary)', 'Wave Synth: Classic custom (Sam)'])
        # removed from the list, made live again: its name is kept, a new TTSModeID
        guid = p.live_guid
        eff.cfg.remove_mode(guid)
        p.live_in_agent()
        self.assertEqual(eff.cfg.modes[-1].name, 'Wave Synth: Classic custom (Sam)')
        self.assertNoErrors()

    def test_what_is_left_to_do(self):
        """An old FantasiaX.dll or another build of the reader: said at once."""
        old = os.path.join(self.tmp, 'old', 'FantasiaX.dll')
        os.makedirs(os.path.dirname(old), exist_ok=True)
        with open(old, 'wb') as f:
            f.write(b'MZ fake FantasiaX-backends: builtin+fxdsp\0')
        self.page.use_preset('Toy')
        with mock.patch.object(self.fxx, 'dll_path', return_value=old), \
                mock.patch.object(self.fxx, 'wavesynth_reader_problem',
                                  return_value='msttssyn.dll is not the build of msttssyn.dll the Wave Synth reads'):
            self.page.live_in_agent()
        [e] = self.app.errors
        self.assertIn('older than the Wave Synth', e['message'])
        self.assertIn('Msttssyn.dll is not the build', e['message'])
        self.assertIn('Install-FantasiaX.ps1', e['message'])
        self.assertEqual(len(self.eff.cfg.modes), 1)                          # added all the same
        # an installed Fantasia X without the Wave Synth: the status says the install replaces it
        self.app.errors.clear()
        self.page.use_preset('Chip')
        inst = {'dll': old, 'config': os.path.join(self.tmp, 'old', 'FantasiaX.json'), 'engine_value': 'x'}
        with mock.patch.object(self.fxx, 'installed', return_value=inst):
            self.page.live_in_agent()
        self.assertNoErrors()
        self.assertIn('the install script replaces it', self.app.status_var.get())

    def test_engine_settings_only(self):
        """A chain written by hand with only the engine's settings: said, nothing changes."""
        m = self.fxx.FantasiaXMode.from_dict({'mode_guid': '{11111111-2222-3333-4444-555555555555}', 'name': 'Hand',
                                              'base': {'kind': 'msttssyn', 'mode_guid': self.fxx.stock_base('sam')['mode_guid']},
                                              'chain': [{'effect': 'wavesynth', 'settings': {'pitch': 120.0}}]})
        v = self.page.read_voice()
        self.page.open_live_voice(m)
        self.assertEqual(len(self.app.errors), 1)
        self.assertIn('engine', self.app.errors[0]['message'])
        self.assertEqual(self.page.read_voice(), v)
        self.assertIsNone(self.page.live_guid)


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

    def test_every_change_is_heard(self):
        """The round-4 report: a change of a setting must be heard without pressing anything else."""
        p = self.page
        played = self.capture_play()
        p.text_box.set('Hello there.')
        p.autoplay_var.set(True)
        p.remake_delay_ms = 1
        self.addCleanup(setattr, p, 'remake_delay_ms', None)
        with mock.patch('voiceforge.wavesynth.read_line', return_value=hello_line()) as rl:
            p.speak()
            self.pump()
            self.assertEqual(len(played), 1)
            p.widgets['pitch'].scale.set(200)              # a drag; no button pressed
            self.assertIn('out of date', p.player.info.cget('text'))
            self.wait_remake()
            self.assertEqual(len(played), 2)
            self.assertFalse(np.array_equal(played[0], played[1]))
            self.assertFalse(p.is_stale())
            self.assertTrue(np.array_equal(p.player.pcm, played[1]))   # Listen has the new line
            self.assertNotIn('out of date', p.player.info.cget('text'))
            # a preset is heard too
            p.preset_var.set('Robot')
            p.preset_box.event_generate('<<ComboboxSelected>>')
            self.wait_remake()
            self.assertEqual(len(played), 3)
            self.assertEqual(p.result['voice'], W.preset('Robot'))
            # Play each change off: the line is made again (the spectrogram shows it), not played
            p.autoplay_chk.invoke()
            self.assertFalse(p.autoplay_var.get())
            self.assertFalse(self.app.settings.wavesynth_autoplay)
            p.widgets['pitch'].scale.set(150)
            self.wait_remake()
            self.assertEqual(len(played), 3)
            self.assertFalse(p.is_stale())
            self.assertEqual(p.result['voice']['pitch'], 150.0)
            p.player.play_btn.invoke()
            self.pump()
            self.assertEqual(len(played), 4)
            self.assertTrue(np.array_equal(played[3], p.result['pcm']))
            self.assertEqual(rl.call_count, 1)             # the reading is kept
        p.autoplay_chk.invoke()
        self.assertTrue(self.app.settings.wavesynth_autoplay)
        self.assertNoErrors()

    def test_play_plays_the_settings_as_they_are_now(self):
        p = self.page
        played = self.capture_play()
        p.text_box.set('Hello there.')
        with mock.patch('voiceforge.wavesynth.read_line', return_value=hello_line()):
            p.speak()
            self.pump()
            first = p.result['pcm']
            p.widgets['speed'].scale.set(160)
            self.assertTrue(p.is_stale())
            self.assertIn('out of date', p.player.info.cget('text'))
            p.player.play_btn.invoke()                      # Listen's Play, not Speak
            self.pump()
        self.assertEqual(len(played), 2)
        self.assertLess(len(played[1]), len(first))         # faster: the line is shorter
        self.assertTrue(np.array_equal(played[1], p.result['pcm']))
        self.assertEqual(p.result['voice']['speed'], 160)
        self.assertFalse(p.is_stale())
        # nothing changed: Speak plays the same line again without making it
        with mock.patch('voiceforge.wavesynth.render') as render:
            p.speak()
            self.pump()
        render.assert_not_called()
        self.assertEqual(len(played), 3)
        self.assertNoErrors()

    def test_requests_wait_for_the_line_being_made(self):
        p = self.page
        played = self.capture_play()
        p.text_box.set('Hello there.')
        real_render = W.render
        calls = []
        done = []

        def export():
            done.append(dict(p.result['voice']))

        def render(line, voice, *a, **k):
            calls.append(dict(voice))
            if len(calls) == 1:                            # meanwhile: Play, an export (pressed twice), a change
                p.play_line()
                p.speak(play=False, then=export)
                p.speak(play=False, then=export)
                p.widgets['pitch'].set(222)
                p._changed('pitch')
            return real_render(line, voice, *a, **k)
        with mock.patch('voiceforge.wavesynth.read_line', return_value=hello_line()), \
                mock.patch('voiceforge.wavesynth.render', side_effect=render):
            p.speak(play=False)
            self.pump()
        self.assertEqual([c['pitch'] for c in calls], [105.0, 222.0])   # made again for the change, once
        self.assertEqual(len(played), 1)                    # played once, the line as it is now
        self.assertTrue(np.array_equal(played[0], p.result['pcm']))
        self.assertEqual([d['pitch'] for d in done], [222.0])
        self.assertFalse(p.making())
        self.assertNoErrors()

    def test_a_reader_that_fails_is_not_tried_after_every_change(self):
        from voiceforge.errors import EngineError
        p = self.page
        played = self.capture_play()
        p.text_box.set('Hello there.')
        p.remake_delay_ms = 1
        self.addCleanup(setattr, p, 'remake_delay_ms', None)
        with mock.patch('voiceforge.wavesynth.read_line', side_effect=EngineError('no engine here')) as rl:
            p.speak()
            self.pump()
            self.assertEqual((rl.call_count, len(self.app.errors)), (1, 1))
            p.widgets['pitch'].scale.set(200)
            self.wait_remake()
            self.assertEqual((rl.call_count, len(self.app.errors)), (1, 1))   # one error, not one per change
            p.speak()                                       # Speak tries again
            self.pump()
            self.assertEqual((rl.call_count, len(self.app.errors)), (2, 2))
        self.assertFalse(p.making())
        with mock.patch('voiceforge.wavesynth.read_line', return_value=hello_line()):
            p.speak()
            self.pump()
            self.assertEqual(len(played), 1)
            p.widgets['pitch'].scale.set(150)               # it works again: changes are heard again
            self.wait_remake()
        self.assertEqual(len(played), 2)
        self.app.errors.clear()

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
