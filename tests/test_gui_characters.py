"""The Character Voices page of the desktop program (L&H TTS3000 and TruVoice characters).

The helper tests need no display. The page tests build the whole program (withdrawn window, dialogs
answered automatically, jobs run synchronously) and drive the page: engine picker and availability,
sliders generated from the backends, overrides, presets, validation, save / open, preview (stubbed),
build, install scripts and the "Use in MS Agent" panel. Nothing is installed: ``install.apply`` and
``install.is_elevated`` are stubbed, scripts go to a temp folder and are never run.

With VOICEFORGE_FAST unset, one TTS3000 and one TruVoice character are also previewed and built with
the original engines.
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

from tests import size_window
from voiceforge import character as C
from voiceforge.gui.pages import characters as P

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
INTERACTIVE = {'TButton', 'Button', 'TEntry', 'Entry', 'TScale', 'Scale', 'TCombobox', 'TCheckbutton', 'Checkbutton',
               'TRadiobutton', 'Radiobutton', 'TSpinbox', 'Spinbox', 'Listbox', 'Treeview', 'Text'}


def _backend(name):
    return C.backends().get(name)


def _tts3000_ok():
    b = _backend('tts3000')
    try:
        return b is not None and bool(b.voices())
    except Exception:
        return False


def _truvoice_ok():
    b = _backend('truvoice')
    try:
        return b is not None and bool(b.available().get('ok'))
    except Exception:
        return False


def _tts3000_engine_ok():
    b = _backend('tts3000')
    try:
        return _tts3000_ok() and bool(b.available().get('ok'))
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
        if cls == 'Text' and str(w.cget('state')) == 'disabled':
            continue
        if not has_tooltip(w):
            out.append((cls, str(w)))
    return out


def sine(seconds=0.4, rate=11025, f=150.0, amp=4000):
    t = np.arange(int(seconds * rate)) / rate
    return (amp * np.sin(2 * np.pi * f * t)).astype(np.int16), rate


# =============================================================================================
# helpers (no display)
# =============================================================================================
class TestHelpers(unittest.TestCase):
    def test_normalize_both_styles(self):
        a = P.normalize_param({'key': 'speaker', 'label': 'Speaker preset', 'min': 1, 'max': 9, 'default': 1, 'step': 1,
                               'kind': 'choice', 'choices': [{'value': 1, 'label': '1: x'}, {'value': 2, 'label': '2: y'}],
                               'help': 'h'})
        self.assertEqual(a['kind'], 'choice')
        self.assertEqual(a['choices'], [(1, '1: x'), (2, '2: y')])
        self.assertEqual(a['group'], 'voice')
        b = P.normalize_param({'key': 'effect', 'label': 'Effect', 'type': 'choice', 'choices': [None, 'robot'],
                               'default': None, 'min': None, 'max': None, 'group': 'basics', 'help': 'e'})
        self.assertEqual(b['choices'], [(None, 'none'), ('robot', 'robot')])
        c = P.normalize_param({'key': 'intonation', 'label': 'Intonation', 'type': 'int', 'min': 0, 'max': 65535,
                               'default': 32766, 'unit': 'x/32766', 'group': 'Pitch & speed', 'help': 'range'})
        self.assertEqual((c['kind'], c['step'], c['group'], c['unit']), ('int', 1, 'pitch & speed', 'raw'))
        self.assertIn('x/32766', c['help'])
        d = P.normalize_param({'key': 'pitch_semitones', 'min': -12, 'max': 12, 'default': 0, 'unit': 'semitones'})
        self.assertEqual((d['group'], d['unit'], d['kind']), ('basics', 'st', 'float'))
        self.assertAlmostEqual(d['step'], 0.24)
        e = P.normalize_param({'key': 'mode_name', 'type': 'text', 'max_length': 40})
        self.assertEqual((e['kind'], e['max_length']), ('text', 40))
        self.assertEqual(P.normalize_param({'key': 'mode', 'kind': 'choice'})['group'], 'build')

    def test_real_parameters_normalize(self):
        for name in ('tts3000', 'truvoice'):
            b = _backend(name)
            if b is None:
                continue
            try:
                vid = b.voices()[0]['id']
            except (IndexError, Exception):
                continue
            specs = [P.normalize_param(p) for p in b.parameters(vid)]
            self.assertTrue(specs)
            for s in specs:
                self.assertIn(s['kind'], ('float', 'int', 'choice', 'bool', 'text'), s)
                self.assertTrue(s['help'], s['key'])
                if s['kind'] in ('float', 'int'):
                    self.assertLess(float(s['min']), float(s['max']), s['key'])
                    self.assertGreater(float(s['step']), 0)
                    self.assertTrue(float(s['min']) <= float(s['default']) <= float(s['max']), s['key'])
            self.assertEqual(P.sort_groups([s['group'] for s in specs])[0], 'basics')

    def test_sort_groups(self):
        self.assertEqual(P.sort_groups(['build', 'zzz', 'vocal tract', 'basics', 'vocal tract', 'pitch & speed']),
                         ['basics', 'pitch & speed', 'vocal tract', 'zzz', 'build'])
        self.assertEqual(P.group_title('basics'), 'Basics')
        self.assertEqual(P.group_title('weird group'), 'Weird group')

    def test_neutral_character(self):
        cv = C.CharacterVoice('X', 'truvoice', 'Adult Male #1', pitch_semitones=3, speed=1.2, formant_shift=1.1,
                              breathiness=0.4, params={'jitter': 5}, effect='robot', text_sample='hi')
        n = P.neutral_character(cv)
        self.assertEqual((n.pitch_semitones, n.speed, n.formant_shift, n.breathiness, n.effect), (0, 1, 1, 0, None))
        self.assertEqual(n.params, {'install_as': 'replace'})
        self.assertEqual(n.voice, 'Adult Male #1')
        self.assertEqual(cv.params, {'jitter': 5})                    # the original is not touched
        self.assertEqual(P.neutral_character(cv.copy(engine='tts3000', voice='eng/male')).params, {})

    def test_inapplicable_build_options(self):
        self.assertIn('slot 0', P.inapplicable({'install_as': 'new-engine', 'engine_modes': 'single'})['slot'])
        self.assertEqual(P.inapplicable({'install_as': 'new-engine', 'engine_modes': 'all'}), {})
        off = P.inapplicable({'install_as': 'replace', 'engine_modes': None})
        self.assertEqual(set(off), {'engine_modes'})
        self.assertIn('new engine', off['engine_modes'])
        self.assertEqual(P.inapplicable({}), {})                         # TTS3000: no resolved settings

    def test_note_sentence(self):
        self.assertEqual(P.note_sentence('slot 3 is not used: x (y)'), 'Slot 3 is not used: x (y).')
        self.assertEqual(P.note_sentence('F5 4400 Hz  sits\nlow.'), 'F5 4400 Hz sits low.')
        self.assertEqual(P.note_sentence(''), '')
        labels = {'fric_scale': 'Consonant noise brightness', 'fric_fmax': 'Consonant noise ceiling'}
        self.assertEqual(P.note_sentence('fric_scale has (almost) no effect in slot 0', labels),
                         'Consonant noise brightness has (almost) no effect in slot 0.')
        self.assertEqual(P.note_sentence('fric_scale and fric_fmax has (almost) no effect in slot 0', labels),
                         'Consonant noise brightness and consonant noise ceiling have (almost) no effect in slot 0.')
        self.assertEqual(P.note_sentence('aspiration 30 is above 22', labels), 'Aspiration 30 is above 22.')
        self.assertEqual(P.note_sentence('odd_key stays', labels), 'Odd_key stays.')

    def test_levels_text(self):
        ok = P.levels_text({'peak_db': -3.24, 'clipped': 0, 'samples': 100, 'clipped_ratio': 0.0, 'ok': True})
        self.assertEqual(ok['style'], 'Ok.TLabel')
        self.assertIn('-3.2 dBFS', ok['text'])
        self.assertIn('no clipping', ok['text'])
        near = P.levels_text({'peak_db': -0.4, 'clipped': 0, 'ok': True})
        self.assertEqual(near['style'], 'Warn.TLabel')
        bad = P.levels_text({'peak_db': 0.0, 'clipped': 1, 'samples': 1000, 'clipped_ratio': 0.001, 'ok': False})
        self.assertEqual(bad['style'], 'Err.TLabel')
        self.assertIn('1 sample at full scale (0.100 %)', bad['text'])

    def test_manual_topics(self):
        from voiceforge.gui import manual
        topics = {t.id: t for t in manual.load_topics()}
        for tid in list(P.HELP_TOPICS.values()) + [P.AGENT_TOPIC]:
            self.assertIn(tid, topics)
            self.assertGreater(len(topics[tid].plain_text()), 3000, tid)
        self.assertIn('tags', [h[2] for h in topics[P.AGENT_TOPIC].headings])
        here = os.path.dirname(os.path.abspath(__file__))
        for f in ('10-character-voices-tts3000.md', '11-character-voices-truvoice.md',
                  '12-character-voice-in-ms-agent.md'):
            self.assertTrue(os.path.isfile(os.path.join(os.path.dirname(here), 'docs', 'manual', f)), f)


# =============================================================================================
# the page
# =============================================================================================
class PageBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='vf_gui_chars_')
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
        cls.page = cls.app.show_page('characters')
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
        self.page.modified = False

    def pump(self):
        self.root.update()
        self.app.jobs.wait(120, pump=self.root.update)

    def assertNoErrors(self):
        self.assertEqual(self.app.errors, [], 'unexpected error dialogs: %s' % [e['message'] for e in self.app.errors])

    def engine(self, name, voice=None):
        p = self.page
        p.modified = False
        self.assertTrue(p.select_engine(name, voice=voice, ask=False))
        if voice:
            p.set_voice(p._find_voice(name, voice))
        p.modified = False
        p._refresh_state()
        return p

    def slider(self, key):
        c = self.page.controls[key]
        self.assertIsNotNone(c.slider, key)
        return c.slider


class TestPageBasics(PageBase):
    def test_loaded_and_tooltips(self):
        p = self.page
        self.assertTrue(p.loaded)
        self.assertEqual(set(p.backends), {'tts3000', 'truvoice'})
        for name in ('tts3000', 'truvoice'):
            if name == 'tts3000' and not _tts3000_ok():
                continue
            self.engine(name)
            for g in p.groups.values():                  # open every group so its controls are laid out
                if not g.opened:
                    g.toggle()
            for tab in range(3):
                p.notebook.select(tab)
                self.root.update()
            self.assertEqual(missing_tooltips(p), [], name)
            self.assertTrue(p.voice_box.cget('values'))
            self.assertIn(p.engine_marks[name].cget('text'), ('✓', '✗'))
            self.assertTrue(p.engine_whys[name].cget('text'))
        self.assertNoErrors()

    def test_help_follows_engine(self):
        p = self.page
        for name in ('truvoice', 'tts3000'):
            if name == 'tts3000' and not _tts3000_ok():
                continue
            self.engine(name)
            self.assertEqual(p.help_topic, P.HELP_TOPICS[name])
            p.help()
            self.assertEqual(self.app.current_page, 'manual')
            self.assertEqual(self.app.page('manual').current, P.HELP_TOPICS[name])
            self.app.show_page('characters')
        self.assertNoErrors()

    def test_sliders_match_parameters(self):
        p = self.engine('truvoice', 'Adult Female #1')
        params = {x['key']: x for x in p.backend.parameters('Adult Female #1')}
        self.assertEqual(set(p.controls), set(params))
        s = self.slider('pitch_semitones')
        self.assertAlmostEqual(s.lo, params['pitch_semitones']['min'])
        self.assertAlmostEqual(s.hi, params['pitch_semitones']['max'])
        self.assertIn(params['f1_scale']['help'][:30], self.slider('f1_scale').tooltip)
        self.assertEqual(p.controls['effect'].kind, 'choice')
        self.assertEqual(p.controls['mode_name'].kind, 'text')
        self.assertIn('8: Adult Female #1', [lab for _, lab in p.controls['slot'].spec['choices']])
        self.assertEqual(p.controls['slot'].get(), 8)          # the effective slot of the base voice
        self.assertNoErrors()

    def test_engine_unavailable(self):
        p = self.engine('truvoice')
        saved = dict(p.avail.get('truvoice') or {})
        try:
            p.avail['truvoice'] = {'ok': False, 'why': 'test: the engine was not found'}
            p._show_availability()
            p._update_buttons()
            self.assertIn('test: the engine was not found', p.engine_whys['truvoice'].cget('text'))
            self.assertEqual(p.engine_marks['truvoice'].cget('text'), '✗')
            self.assertIn('disabled', p.preview_btn.state())
            self.assertIn('disabled', p.build_btn.state())
            self.assertIn('not available', p._avail_tip('truvoice'))
            p.preview()
            self.assertEqual(len(self.app.errors), 1)
            self.assertIn('test: the engine was not found', self.app.errors[0]['message'])
            self.app.errors.clear()
            p.save_btn.state(['!disabled'])                      # designing and saving still work
            self.assertNotIn('disabled', p.save_btn.state())
        finally:
            p.avail['truvoice'] = saved
            p._show_availability()
            p._update_buttons()

    def test_theme_and_hooks(self):
        p = self.engine('truvoice')
        p._clips['b'] = sine()
        self.app.set_theme('dark')
        self.root.update()
        self.app.set_theme('light')
        self.root.update()
        p.open_voice('truvoice', 'none')                           # Library's placeholder row
        self.assertEqual(p.cv.voice, 'Adult Male #1')
        p.open_voice('truvoice', 'Adult Female #2')
        self.assertEqual(p.cv.voice, 'Adult Female #2')
        if _tts3000_ok():
            p.open_voice('tts3000', 'eng/female')
            self.assertEqual((p.engine, p.cv.voice), ('tts3000', 'eng/female'))
            p.open_voice('tts3000', 'ged:male')
            self.assertEqual(p.cv.voice, 'ged/male')
        p.open_voice('nosuchengine', 'x')
        self.assertEqual(len(self.app.errors), 1)
        self.app.errors.clear()
        with mock.patch.object(p.backends['truvoice'], 'preview', return_value=sine()) as pv, \
                mock.patch.object(p, 'available', return_value=True):
            p.preview_voice('truvoice', 'Adult Male #3', 'Hello')
            self.pump()
            self.assertEqual(pv.call_count, 1)
            cv, text = pv.call_args[0]
            self.assertEqual((cv.voice, text, cv.params), ('Adult Male #3', 'Hello', {'install_as': 'replace'}))
        self.assertNoErrors()


class TestPageEditing(PageBase):
    def test_truvoice_basics_and_overrides(self):
        p = self.engine('truvoice', 'Adult Male #2')
        stock = p.backend.settings(p.cv)['params']
        self.slider('pitch_semitones').set(2.0, notify=True)
        self.assertEqual(p.cv.pitch_semitones, 2.0)
        self.assertTrue(p.modified)
        self.slider('formant_shift').set(1.2, notify=True)
        p._refresh_state()
        f1 = p.controls['f1_scale']
        self.assertNotEqual(f1.get(), stock['f1_scale'])            # derived from the head size
        self.assertNotIn('f1_scale', p.cv.params)
        self.assertEqual(str(f1.label.cget('style')), 'TLabel')
        f1.slider.set(-10, notify=True)                              # an override
        p._refresh_state()
        self.assertEqual(p.cv.params['f1_scale'], -10)
        self.assertEqual(str(f1.label.cget('style')), 'Link.TLabel')
        self.assertIn('changed', p.groups['vocal tract'].count.cget('text'))
        p._clear_override('f1_scale')
        self.assertNotIn('f1_scale', p.cv.params)
        self.assertEqual(f1.get(), p.backend.settings(p.cv)['params']['f1_scale'])
        eff = p.controls['effect']
        eff.var.set('whisper')
        eff.widget.event_generate('<<ComboboxSelected>>')
        self.root.update()
        self.assertEqual(p.cv.effect, 'whisper')
        p.controls['mode_name'].var.set('Captain')
        self.assertEqual(p.cv.params['mode_name'], 'Captain')
        p.controls['mode_name'].var.set('')
        self.assertNotIn('mode_name', p.cv.params)
        self.assertIn('unsaved', p.file_label.cget('text'))
        self.assertTrue(self.root.title().startswith('*'))
        self.assertEqual(self.app.pages_unsaved(), ['%s (character)' % p.cv.name])
        p.reset_all()
        self.assertTrue(p.cv.is_neutral())
        self.assertNoErrors()

    @unittest.skipUnless(_tts3000_ok(), 'TTS3000 voices of the pack not available')
    def test_tts3000_defaults_are_not_stored(self):
        p = self.engine('tts3000', 'eng/male')
        spk = p.controls['speaker']
        spk.var.set(spk.spec['choices'][2][1])
        spk.widget.event_generate('<<ComboboxSelected>>')
        self.root.update()
        self.assertEqual(p.cv.params.get('speaker'), 3)
        spk.var.set(spk.spec['choices'][0][1])
        spk.widget.event_generate('<<ComboboxSelected>>')
        self.root.update()
        self.assertNotIn('speaker', p.cv.params)
        self.slider('intonation').set(0.0, notify=True)
        self.slider('vq_tilt').set(0.4, notify=True)
        self.assertEqual(p.cv.params.get('intonation'), 0.0)
        self.assertIn('vq_tilt', p.cv.params)
        p.controls['level_match'].var.set(False)
        p.controls['level_match'].widget.invoke()
        p.controls['level_match'].widget.invoke()
        self.assertIs(p.cv.params.get('level_match'), False)
        self.slider('pitch_semitones').set(4.0, notify=True)
        p.set_voice('ged/male')                                      # no voice-quality table in German
        self.assertEqual(p.cv.voice, 'ged/male')
        self.assertEqual(p.cv.pitch_semitones, 4.0)
        self.assertNotIn('vq_tilt', p.cv.params)
        self.assertEqual(p.cv.params.get('intonation'), 0.0)
        self.assertNotIn('vq_tilt', p.controls)
        p._refresh_state()
        self.assertIn('Patched voice', p.summary_label.cget('text'))
        self.assertTrue(p.agent.get('TTSModeID'))
        p.reset_all()
        p._refresh_state()
        self.assertIn('Settings only', p.summary_label.cget('text'))
        self.assertNoErrors()

    def test_validation_crash_limit(self):
        p = self.engine('truvoice', 'Adult Male #2')
        p.cv.params = {'fric_scale': 12000, 'f3_scale': 45}
        p._load_controls()
        p._refresh_state()
        self.assertTrue(p.problems)
        self.assertIn('⚠', p.valid_label.cget('text'))
        self.assertEqual(p.guid_var.get(), '')
        with mock.patch.object(p, 'available', return_value=True):
            p.preview()
        self.assertEqual(len(self.app.errors), 1)
        self.assertIn('not possible', self.app.errors[0]['message'])
        self.app.errors.clear()
        p.cv.params = {}
        p._load_controls()
        p._refresh_state()
        self.assertFalse(p.problems)
        self.assertTrue(p.guid_var.get().startswith('{'))

    def test_presets(self):
        p = self.engine('truvoice')
        self.assertEqual(len(p._presets), 8)
        self.assertEqual(len(p.preset_frame.winfo_children()), 8)
        ghost = next(x for x in p._presets if x['id'] == 'truvoice/ghost')
        p.load_preset(ghost)
        self.assertEqual((p.cv.name, p.cv.voice, p.cv.effect), ('Ghost', 'Adult Female #2', 'whisper'))
        self.assertFalse(p.modified)
        self.assertIsNone(p.path)
        self.assertEqual(p.voice_var.get(), p._voice_label('Adult Female #2'))
        self.assertEqual(p.controls['effect'].var.get(), 'whisper')
        if _tts3000_ok():
            p.select_engine('tts3000', voice='frf/male', ask=False)
            self.assertEqual(len(p._presets), 8)
            self.assertTrue(all(x['character'].voice.startswith('frf/') for x in p._presets))
            robot = next(x for x in p._presets if x['id'].endswith('robot'))
            self.slider('speed').set(1.33, notify=True)                # unsaved edit: the preset asks first
            self.app.auto_answers['yes_no'] = False
            p.load_preset(robot)
            self.assertNotEqual(p.cv.name, robot['label'])
            self.app.auto_answers['yes_no'] = True
            p.load_preset(robot)
            self.assertEqual(p.cv.params, robot['character'].params)
            self.assertEqual(p.cv.voice, robot['character'].voice)
            self.assertEqual(p.cv.text_sample, robot['character'].text_sample)
        self.assertNoErrors()

    def test_voice_then_preset_on_new_character(self):
        """Picking a voice for a new, untouched character is not unsaved work: a preset loads without
        asking (the manual's steps: preset, then voice; either order works)."""
        p = self.engine('truvoice')
        p.new_character()
        self.assertFalse(p.modified)
        p.set_voice('Adult Male #4')
        self.assertEqual(p.cv.voice, 'Adult Male #4')
        self.assertFalse(p.modified, 'a voice change on an untouched new character is not an edit')
        self.app.messages.clear()
        wizard = next(x for x in p._presets if x['id'].endswith('wizard'))
        p.load_preset(wizard)
        self.assertEqual(self.app.messages, [], 'no "unsaved changes" question for an untouched character')
        self.assertEqual(p.cv.name, wizard['label'])
        p.set_voice('Adult Male #1')                       # an edit after the preset ...
        self.slider('speed').set(1.2, notify=True)         # ... and a real change: now it is unsaved work
        self.assertTrue(p.modified)
        self.assertNoErrors()

    def test_save_and_open(self):
        p = self.engine('truvoice', 'Adult Male #3')
        p.name_var.set('Test Pirate')
        self.slider('speed').set(0.9, notify=True)
        p.desc_var.set('arr')
        p.text_panel.set('Ahoy there!')
        p.text_panel.text.edit_modified(True)
        p._text_modified()
        path = os.path.join(self.tmp, 'chars', 'pirate.vfchar')
        self.app.auto_answers['save_file'] = path
        self.assertEqual(p.save(), os.path.abspath(path))
        self.assertFalse(p.modified)
        self.assertEqual(self.app.settings.recent[0], {'path': os.path.abspath(path), 'name': 'Test Pirate',
                                                       'kind': 'character'})
        cv = C.load_character(path)
        self.assertEqual((cv.name, cv.voice, cv.speed, cv.description, cv.text_sample),
                         ('Test Pirate', 'Adult Male #3', 0.9, 'arr', 'Ahoy there!'))
        self.slider('speed').set(1.2, notify=True)
        self.app.auto_answers['yes_no'] = False
        p.open_character(path)                                       # refused: unsaved edits
        self.assertEqual(p.cv.speed, 1.2)
        self.app.auto_answers['yes_no'] = True
        p.open_character(path)
        self.assertEqual((p.cv.speed, p.path, p.modified), (0.9, os.path.abspath(path), False))
        self.assertEqual(p.text_panel.get().strip(), 'Ahoy there!')
        p.open_character(os.path.join(self.tmp, 'missing.vfchar'))
        self.assertEqual(len(self.app.errors), 1)
        self.app.errors.clear()
        # Home's recent list opens characters through the same hook
        home = self.app.show_page('home')
        home._fill_recent()
        self.app.show_page('characters')
        self.assertNoErrors()

    def test_quit_guard(self):
        p = self.engine('truvoice')
        self.slider('pitch_semitones').set(1.0, notify=True)
        self.app.auto_answers['yes_no'] = False
        self.app.quit()
        self.assertTrue(self.root.winfo_exists())
        self.assertTrue(any('(character)' in m[1] for m in self.app.messages))
        p.modified = False
        self.app.update_title()

    def wait_refresh(self, timeout=3.0):
        """Let the debounced refresh of the page run."""
        end = time.time() + timeout
        while self.page._refresh_after is not None and time.time() < end:
            self.root.update()
            time.sleep(0.02)
        self.assertIsNone(self.page._refresh_after, 'the debounced refresh never ran')

    def test_truvoice_notes_show_live(self):
        """Regression: the engine's hints (slot not used, clip risks of raw values, slot-0 consonant
        settings) appeared only in the build report; now under the validation message, debounced."""
        p = self.engine('truvoice', 'Adult Male #1')
        self.assertEqual(p.notes, [])
        self.assertEqual(p.notes_label.winfo_manager(), '', 'no hints: the label takes no room')
        asp = self.slider('aspiration')
        asp.set(asp.hi, notify=True)
        self.assertEqual(p.notes, [], 'the hints follow the debounced refresh, not every slider step')
        self.assertIsNotNone(p._refresh_after)
        self.wait_refresh()
        self.assertTrue(any(n.startswith('Aspiration %d is above' % asp.hi) for n in p.notes), p.notes)
        self.assertIn('ℹ Aspiration', p.notes_label.cget('text'))
        self.assertEqual(p.notes_label.winfo_manager(), 'grid')
        self.assertFalse(p.problems, 'a hint is not a problem: the character still builds')
        p._changed('fric_scale', 3000)                                # ignored in slot 0 of a one-mode engine
        self.wait_refresh()
        label = p.specs['fric_scale']['label']
        self.assertTrue(any(n.startswith(label) and 'slot 0' in n for n in p.notes), p.notes)
        self.assertFalse(any('fric_scale' in n for n in p.notes), 'raw keys are named by their slider labels')
        p._changed('slot', 3)
        self.wait_refresh()
        self.assertTrue(any(n.startswith('Slot 3 is not used') for n in p.notes), p.notes)
        p.reset_all()
        self.assertEqual(p.notes, [])
        self.assertEqual(p.notes_label.winfo_manager(), '')
        self.assertNoErrors()

    def test_mode_slot_greyed_when_unused(self):
        from voiceforge.gui.tooltip import get_tooltip
        p = self.engine('truvoice', 'Adult Male #1')
        slot, modes, route = p.controls['slot'], p.controls['engine_modes'], p.controls['install_as']
        base_tip = slot.spec['help']
        # default: a one-mode new engine, the character always in slot 0
        self.assertIn('disabled', slot.widget.state())
        self.assertIn('readonly', slot.widget.state())
        self.assertEqual(str(slot.label.cget('style')), 'Sub.TLabel')
        self.assertTrue(get_tooltip(slot.widget).startswith('Not used with the current settings: a one-mode engine'))
        self.assertIn('slot 0', get_tooltip(slot.label))
        self.assertIn(base_tip[:40], get_tooltip(slot.widget), 'the help is still there below the reason')
        self.assertNotIn('disabled', modes.widget.state())
        self.assertNotIn('disabled', slot.reset_btn.state(), 'an old slot value can still be removed')
        # Engine modes = all: the slot chooses the mode
        modes.var.set('all')
        modes.widget.event_generate('<<ComboboxSelected>>')
        p._refresh_state()
        self.assertNotIn('disabled', slot.widget.state())
        self.assertEqual(str(slot.label.cget('style')), 'TLabel')
        self.assertFalse(get_tooltip(slot.widget).startswith('Not used'))
        # Install as = replace: the slot says which stock voice is replaced; engine modes do nothing
        route.var.set('replace')
        route.widget.event_generate('<<ComboboxSelected>>')
        p._refresh_state()
        self.assertNotIn('disabled', slot.widget.state())
        self.assertIn('disabled', modes.widget.state())
        self.assertIn('new engine', get_tooltip(modes.widget))
        self.assertEqual(str(modes.label.cget('style')), 'Sub.TLabel', 'greyed even though it was changed')
        p.reset_all()
        self.assertIn('disabled', slot.widget.state())
        self.assertNotIn('disabled', modes.widget.state())
        self.assertNoErrors()

    def test_check_levels(self):
        p = self.engine('truvoice', 'Adult Male #2')
        self.assertEqual(p.levels_row.winfo_manager(), 'grid')
        b = p.backends['truvoice']
        fine = {'peak_db': -3.2, 'clipped': 0, 'samples': 9000, 'clipped_ratio': 0.0, 'ok': True}
        with mock.patch.object(b, 'level_report', return_value=fine) as lr, \
                mock.patch.object(p, 'available', return_value=True):
            p._update_buttons()
            self.assertNotIn('disabled', p.levels_btn.state())
            p.check_levels()
            self.pump()
            lr.assert_called_once()
            cv = lr.call_args[0][0]
            self.assertIsNot(cv, p.cv, 'the worker gets a copy of the character')
            self.assertEqual((cv.voice, cv.pitch_semitones), ('Adult Male #2', 0.0))
        self.assertIn('-3.2 dBFS', p.levels_label.cget('text'))
        self.assertEqual(str(p.levels_label.cget('style')), 'Ok.TLabel')
        self.assertFalse(p._levels_running)
        self.slider('speed').set(1.1, notify=True)                   # the result is for the old settings
        self.wait_refresh()
        self.assertIn('changed since the last check', p.levels_label.cget('text'))
        clips = {'peak_db': 0.0, 'clipped': 40, 'samples': 9000, 'clipped_ratio': 40 / 9000.0, 'ok': False}
        with mock.patch.object(b, 'level_report', return_value=clips), \
                mock.patch.object(p, 'available', return_value=True):
            p.check_levels()
            self.pump()
        self.assertIn('40 samples at full scale', p.levels_label.cget('text'))
        self.assertEqual(str(p.levels_label.cget('style')), 'Err.TLabel')
        from voiceforge.errors import EngineError
        with mock.patch.object(b, 'level_report', side_effect=EngineError('test: the renderer crashed')), \
                mock.patch.object(p, 'available', return_value=True):
            p.check_levels()
            self.pump()
        self.assertEqual(len(self.app.errors), 1)
        self.app.errors.clear()
        self.assertIn('failed', p.levels_label.cget('text'))
        self.assertFalse(p._levels_running)
        with mock.patch.object(p, 'available', return_value=False):  # no engine: no level check
            p._update_buttons()
            self.assertIn('disabled', p.levels_btn.state())
        p._update_buttons()
        if _tts3000_ok():                                             # TTS3000 has no level report
            self.engine('tts3000', 'eng/male')
            self.assertEqual(p.levels_row.winfo_manager(), '')
        self.assertNoErrors()


class TestPreviewBuildInstall(PageBase):
    def test_preview_stubbed(self):
        p = self.engine('truvoice', 'Adult Male #1')
        self.slider('pitch_semitones').set(3.0, notify=True)
        b = p.backends['truvoice']
        with mock.patch.object(b, 'preview', side_effect=[sine(0.5, f=200), sine(0.4)]) as pv, \
                mock.patch.object(p, 'available', return_value=True):
            p._update_buttons()
            p.compare_var.set(True)
            p.preview()
            self.pump()
            self.assertEqual(pv.call_count, 2)
            self.assertEqual(pv.call_args_list[0][0][0].pitch_semitones, 3.0)
            self.assertTrue(pv.call_args_list[1][0][0].is_neutral() or pv.call_args_list[1][0][0].params ==
                            {'install_as': 'replace'})
        self.assertEqual(len(p.player_b.pcm), int(0.5 * 11025))
        self.assertEqual(len(p.player_a.pcm), int(0.4 * 11025))
        self.assertIn('B  ', p.preview_info.get())
        self.assertIn('A  ', p.preview_info.get())
        with mock.patch.object(b, 'preview', return_value=sine(0.3)) as pv, \
                mock.patch.object(p, 'available', return_value=True):
            p.preview()                                               # A comes from the cache now
            self.pump()
            self.assertEqual(pv.call_count, 1)
        self.assertNoErrors()

    @unittest.skipUnless(_tts3000_ok(), 'TTS3000 voices of the pack not available')
    def test_engine_switch_clears_preview(self):
        """The A/B clips of one engine are not shown (or played) under the other engine."""
        p = self.engine('truvoice')
        p._clips = {'a': sine(), 'b': sine()}
        p.player_a.set_clip(*sine())
        p.player_b.set_clip(*sine())
        p.preview_info.set('B  old clip\n')
        p._draw_clips()
        self.assertTrue(any(p.canvas_b.type(i) == 'image' for i in p.canvas_b.find_all()))
        p.select_engine('tts3000', ask=False)
        self.assertEqual(p._clips, {'a': None, 'b': None})
        self.assertIsNone(p.player_a.pcm)
        self.assertIsNone(p.player_b.pcm)
        self.assertIn('disabled', p.player_b.play_btn.state())
        self.assertNotIn('old clip', p.preview_info.get())
        texts = [p.canvas_b.itemcget(i, 'text') for i in p.canvas_b.find_all() if p.canvas_b.type(i) == 'text']
        self.assertEqual(texts, ['B: your character - press Preview'])
        p.select_engine('tts3000', voice='ged/male', ask=False)    # same engine: nothing to clear
        self.assertNoErrors()

    @unittest.skipUnless(_truvoice_ok(), 'TruVoice not available')
    def test_truvoice_build_scripts_and_agent(self):
        p = self.engine('truvoice', 'Adult Male #4')
        wizard = next(x for x in p._presets if x['id'] == 'truvoice/wizard')
        p.load_preset(wizard)
        p.name_var.set('VF Test Wizard')
        out = os.path.join(self.tmp, 'build_tv')
        p.out_var.set(out)
        p._refresh_state()
        expected = C.agent_settings(p.cv)
        self.assertEqual(p.guid_var.get(), expected['TTSModeID'])
        self.assertEqual(p.tags_var.get(), expected['tags'].strip())
        self.assertIn('Hz', p.acs_var.get())
        self.assertIn(expected['TTSModeID'], p.snippet.get())
        p.lang_var.set('JScript')
        p._show_snippet()
        self.assertIn('ActiveXObject', p.snippet.get())
        p._copy(p.guid_var.get(), 'GUID')
        self.assertEqual(self.root.clipboard_get(), expected['TTSModeID'])
        p.build_character()
        self.pump()
        self.assertNoErrors()
        self.assertTrue(p.built_fresh())
        self.assertTrue(os.path.isfile(p.built['dll']))
        self.assertTrue(os.path.isfile(os.path.join(out, 'agent.json')))
        self.assertEqual(p.guid_var.get(), p.built['mode_guid'])
        self.assertIn('built', p.build_state.cget('text'))
        scripts = os.path.join(self.tmp, 'scripts_tv')
        self.app.auto_answers['directory'] = scripts
        with mock.patch('voiceforge.install.apply') as apply:
            p.write_scripts()
            self.pump()
            self.assertNoErrors()
            self.assertTrue(os.path.isfile(p.script) and os.path.isfile(p.uninstall_script))
            with open(p.script, 'rb') as f:
                data = f.read()
            self.assertIn(b'\r\n', data)
            self.assertIn(b'VF Test Wizard', data)
            self.assertNotIn('disabled', p.install_btn.state())
            p.install_now()                                          # new engine: only the script installs it
            self.assertEqual(self.app.messages[-1][0], 'Run the install script')
            apply.assert_not_called()
        self.slider('speed').set(1.0, notify=True)                   # settings changed: build is stale
        p._refresh_state()
        self.assertFalse(p.built_fresh())
        self.assertIn('build again', p.build_state.cget('text'))

    @unittest.skipUnless(_truvoice_ok(), 'TruVoice not available')
    def test_install_now_needs_elevation_and_confirmation(self):
        p = self.engine('truvoice', 'Adult Male #1')
        p.name_var.set('VF Replace Test')
        p.cv.params = {'install_as': 'replace'}
        p.cv.pitch_semitones = 1.0
        p._load_controls()
        p.out_var.set(os.path.join(self.tmp, 'build_replace'))
        self.app.auto_answers['directory'] = os.path.join(self.tmp, 'scripts_replace')
        with mock.patch('voiceforge.install.apply', return_value=['copied']) as apply, \
                mock.patch('voiceforge.install.is_elevated', return_value=False):
            p.write_scripts()                                        # builds first, then writes the scripts
            self.pump()
            self.assertNoErrors()
            self.assertTrue(p.built_fresh())
            self.assertTrue(os.path.isfile(p.script))
            p.install_now()
            self.assertEqual(self.app.messages[-1][0], 'Administrator rights needed')
            apply.assert_not_called()
        with mock.patch('voiceforge.install.apply', return_value=['copied']) as apply, \
                mock.patch('voiceforge.install.is_elevated', return_value=True):
            self.app.auto_answers['yes_no'] = False
            p.install_now()
            apply.assert_not_called()
            self.app.auto_answers['yes_no'] = True
            p.install_now()
            self.pump()
            apply.assert_called_once()
            self.assertEqual(apply.call_args[1], {'confirm': True})
        self.assertIn('Installed', p.plan_panel.get())
        self.assertNoErrors()

    @unittest.skipUnless(_tts3000_ok(), 'TTS3000 voices of the pack not available')
    def test_tts3000_settings_only_needs_no_install(self):
        p = self.engine('tts3000', 'ged/female')
        self.slider('pitch_semitones').set(2.0, notify=True)
        p.cv.text_sample = ''
        p._refresh_state()
        self.assertIn('Settings only', p.summary_label.cget('text'))
        self.assertIn('nothing to install', p.install_note.cget('text'))
        p.out_var.set(os.path.join(self.tmp, 'build_lh'))
        with mock.patch.object(p, 'available', return_value=True):
            p._update_buttons()
            p.write_scripts()
            self.pump()
        self.assertNoErrors()
        self.assertEqual(p.built.get('mode'), 'settings')
        self.assertIn('Nothing to install', p.plan_panel.get())
        self.assertIsNone(p.script)
        self.assertEqual(p.acs_var.get().split(',')[0], 'Pitch %d' % p.agent['Pitch'])
        self.assertTrue(p.tags_var.get().startswith('\\Pit='))
        self.assertIn(' \\Spd=', p.tags_var.get())                  # TTS3000 tags are separated by a space


class TestSpectrograms(unittest.TestCase):
    """The A/B spectrograms on a real (mapped, fully transparent) window: placeholders on the first
    show, and a redraw at the new size after the window grows (regression: blank canvases until a
    preview or a theme switch; a spectrogram drawn before a maximise kept its old size)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='vf_gui_spec_')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patcher = mock.patch.dict(os.environ, {'VOICEFORGE_WORK': os.path.join(self.tmp, 'work')})
        patcher.start()
        self.addCleanup(patcher.stop)
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest('no display for Tk: %s' % e)
        try:
            self.root.attributes('-alpha', 0.0)
        except tk.TclError:
            pass
        from voiceforge.gui.app import VoiceForgeApp
        from voiceforge.gui.settings import Settings
        self.app = VoiceForgeApp(self.root, theme='light', settings=Settings(path=os.path.join(self.tmp, 's.json')),
                                 probe=False, testing=True, synchronous_jobs=True)
        self.addCleanup(gc.collect)                     # runs last: the closed window is freed on this thread
        self.addCleanup(self._close)
        size_window(self, self.root, 1100, 720)

    def _close(self):
        try:
            self.app.quit(force=True)
        except Exception:
            pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        self.app = self.root = None

    def settle(self, secs=0.6):
        self.app.jobs.wait(120, pump=self.root.update)
        end = time.time() + secs
        while time.time() < end:
            self.root.update()
            time.sleep(0.02)

    @staticmethod
    def texts(canvas):
        return [canvas.itemcget(i, 'text') for i in canvas.find_all() if canvas.type(i) == 'text']

    def test_placeholders_then_spectrogram_follows_the_size(self):
        page = self.app.show_page('characters')
        self.settle()
        for canvas, want in ((page.canvas_a, 'A: the base voice - press Preview'),
                             (page.canvas_b, 'B: your character - press Preview')):
            self.assertTrue(canvas.winfo_ismapped())
            self.assertEqual(self.texts(canvas), [want])
            item = canvas.find_all()[0]
            self.assertAlmostEqual(canvas.coords(item)[0], canvas.winfo_width() // 2, delta=3,
                                   msg='the placeholder is centred on the shown canvas, not on its requested size')
        page.compare_var.set(False)
        page._draw_clips()
        self.assertEqual(self.texts(page.canvas_a), ['A: the base voice (A/B is off)'])
        page.compare_var.set(True)
        self.assertTrue(page.select_engine('truvoice', ask=False))
        b = page.backends['truvoice']
        with mock.patch.object(b, 'preview', side_effect=[sine(0.8, f=220), sine(0.7)]), \
                mock.patch.object(page, 'available', return_value=True):
            page.preview()
            self.settle()
        before = {}
        for which, canvas in (('a', page.canvas_a), ('b', page.canvas_b)):
            self.assertTrue(any(canvas.type(i) == 'image' for i in canvas.find_all()), which)
            img = canvas._vf_image
            self.assertEqual((img.width(), img.height()), (canvas.winfo_width(), canvas.winfo_height()), which)
            before[which] = (canvas.winfo_width(), canvas.winfo_height())
        size_window(self, self.root, 1500, 900)                         # as after a maximise
        self.settle(1.0)
        for which, canvas in (('a', page.canvas_a), ('b', page.canvas_b)):
            size = (canvas.winfo_width(), canvas.winfo_height())
            self.assertGreater(size[0], before[which][0], which)
            img = canvas._vf_image
            self.assertEqual((img.width(), img.height()), size, '%s: the spectrogram fills its canvas' % which)
        self.assertEqual(self.app.errors, [])


@unittest.skipUnless(_truvoice_ok(), 'TruVoice not available')
class TestCliTruVoiceInstall(unittest.TestCase):
    """`voiceforge character install` on a TruVoice character (new-engine route) writes the engine's own
    script, with its registry part (the generic writer cannot express it). The script is never run."""

    def test_install_script(self):
        import contextlib
        import io
        from voiceforge import cli_character
        tmp = tempfile.mkdtemp(prefix='vf_cli_tv_')
        try:
            cv = C.CharacterVoice('VF CLI Test', 'truvoice', 'Adult Male #2', pitch_semitones=2.0)
            built_dir = os.path.join(tmp, 'build')
            C.build(cv, built_dir)
            script = os.path.join(tmp, 'install_cli.ps1')
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                rc = cli_character.main(['character', 'install', built_dir, '-o', script])
            self.assertEqual(rc, 0, out.getvalue())
            with open(script, encoding='utf-8-sig') as f:
                text = f.read()
            self.assertIn('#Requires -RunAsAdministrator', text)
            from voiceforge.tv.backend import character_clsid
            self.assertIn(character_clsid('VF CLI Test'), text)
            self.assertIn('InprocServer32', text)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipIf(FAST, 'engine renders skipped (VOICEFORGE_FAST=1)')
class TestRealEngines(PageBase):
    @unittest.skipUnless(_tts3000_engine_ok(), 'TTS3000 renderer not available')
    def test_tts3000_character_preview_and_build(self):
        p = self.engine('tts3000', 'eng/female')
        kid = next(x for x in p._presets if x['id'].endswith('/kid'))
        p.load_preset(kid)
        p.compare_var.set(True)
        p.preview()
        self.pump()
        self.assertNoErrors()
        b, a = p.player_b.pcm, p.player_a.pcm
        self.assertGreater(len(b), 11025 // 2)
        self.assertGreater(len(a), 11025 // 2)
        self.assertGreater(int(np.abs(b).max()), 1000)
        self.assertNotEqual(len(a), len(b))                         # kid speaks faster than the stock voice
        p.out_var.set(os.path.join(self.tmp, 'real_lh'))
        p.build_character()
        self.pump()
        self.assertNoErrors()
        self.assertEqual(p.built['mode'], 'dll')
        self.assertTrue(os.path.isfile(p.built['dll']))
        self.assertEqual(p.guid_var.get(), p.built['mode_guid'])

    @unittest.skipUnless(_truvoice_ok(), 'TruVoice not available')
    def test_truvoice_character_preview_and_build(self):
        p = self.engine('truvoice', 'Adult Male #1')
        robot = next(x for x in p._presets if x['id'] == 'truvoice/robot')
        p.load_preset(robot)
        p.preview()
        self.pump()
        self.assertNoErrors()
        b, a = p.player_b.pcm, p.player_a.pcm
        self.assertGreater(len(b), 11025 // 2)
        self.assertGreater(int(np.abs(b).max()), 1000)
        self.assertNotEqual(len(a), len(b))                         # robot is slower (speed 0.9)
        p.out_var.set(os.path.join(self.tmp, 'real_tv'))
        p.build_character()
        self.pump()
        self.assertNoErrors()
        self.assertTrue(os.path.isfile(p.built['dll']))
        self.assertEqual(p.built['install_as'], 'new-engine')
        # the preview equals the built DLL rendered with the agent Pitch / Speed
        from voiceforge.tv.render import render
        pcm, _ = render(p._text(), mode=p.built['slot'], dll=p.built['dll'], pitch=p.agent['Pitch'],
                        speed=p.agent['Speed'])
        self.assertTrue(np.array_equal(np.asarray(pcm, np.int16), b))


def tearDownModule():
    """Wait for the job threads and free what is left of the windows here, on the Tk thread (a worker thread
    must never free a Tk object: tests/test_gui_threads.py)."""
    from voiceforge.gui import worker
    worker.wait_for_workers(60)
    gc.collect()


if __name__ == '__main__':
    unittest.main()
