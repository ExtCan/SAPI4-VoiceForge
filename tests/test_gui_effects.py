"""The Effects & Fantasia X page of the desktop program.

The helper tests need no display. The page tests build the whole program (withdrawn window, dialogs
answered automatically, jobs run synchronously) and drive the page: preset gallery, chain editing,
parameter controls and extreme mode, previews (the engine render is stubbed), A/B, LWV export and
"Speak in MS Agent" (stubbed), chain files, and the Fantasia X voice manager (FantasiaX.json in a
temporary work folder; install scripts are written to a temporary folder and never run).

With VOICEFORGE_FAST unset, Sam is also previewed with the original engine, with VoiceForge's effects and
through the real FantasiaX.dll, and the LWV of the result is checked.
"""
import gc
import json
import os
import shutil
import tempfile
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

from tests import stand_in_stock_voices
from voiceforge import fx, limits
from voiceforge.errors import EngineError
from voiceforge.gui.pages import effects as E

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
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


def vowel(seconds=1.0, rate=22050, f0=120.0):
    """A voiced, vowel-like test signal (a pulse train through two resonances)."""
    n = int(seconds * rate)
    t = np.arange(n) / rate
    x = np.zeros(n)
    for k in range(1, 30):
        if k * f0 < rate / 2:
            amp = 1.0 / k * (1.0 + 2.0 * np.exp(-((k * f0 - 700) / 200.0) ** 2) + np.exp(-((k * f0 - 1200) / 250.0) ** 2))
            x += amp * np.sin(2 * np.pi * k * f0 * t)
    x *= 9000.0 / np.max(np.abs(x))
    return x.astype(np.int16)


def fake_dry(rate=22050, seconds=1.2):
    pcm = vowel(seconds, rate)
    n = len(pcm)
    evs = [{'type': 'word', 'pos': 0, 'text': 'Hello'}, {'type': 'phone', 'pos': 0, 'text': 'HH'},
           {'type': 'phone', 'pos': n // 4, 'text': 'AH0'}, {'type': 'word', 'pos': n // 2, 'text': 'there'},
           {'type': 'phone', 'pos': n // 2, 'text': 'DH'}, {'type': 'phone', 'pos': 3 * n // 4, 'text': 'EH1'}]
    return E.DryRender(pcm, rate, evs, E.events_timeline(evs, n, rate), 'a test signal', [])


# =============================================================================================
# helpers (no display)
# =============================================================================================
class TestHelpers(unittest.TestCase):
    def test_param_kinds_cover_every_parameter(self):
        kinds = {}
        for spec in fx.EFFECTS.values():
            for p in spec.params:
                k = E.param_kind(p)
                self.assertIn(k, ('bool', 'choice', 'note', 'melody', 'slider'), (spec.name, p.key))
                kinds[(spec.name, p.key)] = k
                self.assertTrue(p.help, (spec.name, p.key))
        self.assertEqual(kinds[('sing', 'melody')], 'melody')
        self.assertEqual(kinds[('monotone', 'note')], 'note')
        self.assertEqual(kinds[('monotone', 'fit_octave')], 'bool')
        self.assertEqual(kinds[('autotune', 'key')], 'choice')
        self.assertEqual(kinds[('vibrato', 'depth')], 'slider')

    def test_format_and_labels(self):
        vib = fx.EFFECTS['vibrato']
        self.assertEqual(E.format_value(vib.param('depth'), 120), '120 cents')
        self.assertEqual(E.format_value(fx.EFFECTS['tremolo'].param('depth'), 60), '60%')
        self.assertEqual(E.format_value(fx.EFFECTS['monotone'].param('note'), 57), 'A3')
        self.assertEqual(E.format_value(fx.EFFECTS['monotone'].param('note'), 'C4'), 'C4')
        self.assertEqual(E.format_value(fx.EFFECTS['monotone'].param('fit_octave'), 0), 'off')
        self.assertEqual(E.format_value(fx.EFFECTS['shout'].param('compression'), 4), '4.0:1')
        self.assertEqual(E.entry_summary({'effect': 'vibrato'}), 'defaults')
        self.assertEqual(E.entry_summary(dict(vib.defaults(), effect='vibrato', depth=120)), 'depth 120 cents')
        self.assertIn('mid width (Q) 1.5 Q', E.entry_summary(fx.preset_chain('Sheep')[3], n=9))
        self.assertTrue(E.entry_label(0, {'effect': 'vibrato'}).startswith('1. ✓ Vibrato'))
        self.assertIn('✗ off', E.entry_label(1, {'effect': 'echo', 'enabled': False}))
        self.assertIn('unknown effect', E.entry_label(0, {'effect': 'nope'}))

    def test_chain_helpers(self):
        chain = [{'effect': 'vibrato', 'depth': 600}, {'effect': 'echo', 'enabled': False}]
        self.assertTrue(E.chain_problems(chain, extreme=False))              # 600 cents: extreme only
        self.assertEqual(E.chain_problems(chain, extreme=True), [])
        self.assertTrue(E.chain_problems([{'effect': 'vibrato', 'depth': 5000}], extreme=True))
        self.assertEqual([e['effect'] for e in E.active_chain(chain)], ['vibrato'])
        self.assertEqual(E.chain_label(chain), 'Vibrato')
        self.assertEqual(E.chain_label(chain, 'Sheep'), 'Sheep')
        self.assertEqual(E.chain_label([]), 'No effect')
        self.assertIn('71 ms', E.latency_text([{'effect': 'pitch_shift', 'semitones': 3}]))
        self.assertIn('unchanged', E.latency_text([]))

    def test_every_preset_has_a_tooltip(self):
        self.assertGreaterEqual(len(fx.PRESETS), 21)
        for name in ('Laughing', 'Sheep', 'Underwater', 'Spring', 'Deranged', 'Alien trio', 'Ring-mod robot',
                     'Bell choir', 'Organ chant', 'Funeral singer', 'Victory singer', 'Cello song', 'Raspy old man',
                     'Whisper', 'Shouting', 'Crying', 'Hysterical', 'Autotune pop', 'Robot monotone in A',
                     'Chipmunk chorus', '8-bit'):
            self.assertIn(name, fx.PRESETS)
            t = E.preset_tooltip(name)
            self.assertIn(fx.PRESETS[name]['description'], t)
            self.assertIn('Effects:', t)

    def test_fast_route_tooltip_names_the_event_presets(self):
        """Regression (round-3 release check): the fast route's tooltip said it matches the live effects closely,
        but the event-driven presets differ completely from what MS Agent plays (about 75 % of the samples of
        Laughing). It names them and points to the Fantasia X DLL route for an exact preview."""
        events = {name for name, p in fx.PRESETS.items() if p.get('events')}
        self.assertEqual(set(E.EVENT_PRESETS), events)
        tip = dict((k, t) for k, _, t in E.ROUTES)['numpy']
        for name in ('Laughing', 'Hysterical', 'Crying', 'Spring', 'Deranged', 'Bell choir'):
            self.assertIn(name, tip)
        self.assertIn('Fantasia X DLL (exactly as live)', tip)
        self.assertIn(dict((k, l) for k, l, _ in E.ROUTES)['fantasiax'], tip)

    def test_events_timeline_feeds_lwv(self):
        from voiceforge.agent import lwv
        d = fake_dry()
        tl = d.timeline
        self.assertEqual([p.get('phone', p.get('ipa')) for p in tl['phones']], ['HH', 'AH0', 'DH', 'EH1'])
        self.assertEqual([w['text'] for w in tl['words']], ['Hello', 'there'])
        self.assertEqual(tl['words'][0]['end'], len(d.pcm) // 2)
        data, f = lwv.build_lwv(d.pcm, d.rate, 'Hello there', tl)
        self.assertEqual(lwv.validate_lwv(data), [])
        self.assertEqual([w.text for w in f.words], ['Hello', 'there'])
        # a file with words is written at the rate MS Agent plays it at (round 4, item 4)
        self.assertEqual(f.rate, lwv.AGENT_WORDS_RATE)
        self.assertAlmostEqual(f.words[1].start / f.rate, (len(d.pcm) // 2) / d.rate, places=4)
        ipa = E.events_timeline([{'type': 'phone', 'pos': 0, 'text': 'h'}, {'type': 'phone', 'pos': 10, 'text': 'ɛ'}],
                                100, 11025)
        self.assertEqual([p['ipa'] for p in ipa['phones']], ['h', 'ɛ'])
        self.assertIsNone(E.events_timeline([], 100, 11025))
        self.assertIsNone(E.events_timeline([{'type': 'mark', 'pos': 3, 'text': ''}], 100, 11025))

    def test_map_timeline_keeps_words_without_an_end(self):
        """The Microsoft engine's words have a start only (lwv.timeline_from_render). Moving them through an
        emotion style's map failed with KeyError 'end' (round 4, item 9), so Export LWV and Speak in MS Agent
        failed for Sam, Mary and Mike with a style."""
        from voiceforge.fx import PosMap
        tl = {'phones': [{'start': 0, 'end': 100, 'ipa': 'h'}], 'words': [{'word': 'Hello', 'start': 0}]}
        out = E.map_timeline(tl, PosMap.identity(200), 200)
        self.assertEqual(out['words'], [{'word': 'Hello', 'start': 0}])
        self.assertEqual(out['phones'], [{'start': 0, 'end': 100, 'ipa': 'h'}])

    def test_spoken_timeline_closes_the_mouth_in_pauses(self):
        """Round 4, item 9: a TruVoice line with a pause kept the mouth open through it. The sounds placed on
        the audio keep their pauses as '_', the words end at a pause, and the LWV mouth is closed there."""
        from voiceforge.agent import lwv
        sr = 11025
        pcm = np.concatenate([np.zeros(1400), vowel(0.6, sr), np.zeros(11025), vowel(0.4, sr)]).astype(np.int16)
        a, b, c = 1400, 1400 + int(0.6 * sr), 1400 + int(0.6 * sr) + 11025
        sp = SimpleNamespace(pcm=pcm, rate=sr, words=[('Hello', 0, a), ('again.', 8, c)],
                             phones=[('', 0, a, True), ('h', a, a + 900, False), ('ɛ', a + 900, a + 3000, False),
                                     ('l', a + 3000, a + 4000, False), ('o', a + 4000, b, False), ('', b, c, True),
                                     ('ə', c, c + 2000, False), ('n', c + 2000, len(pcm), False)])
        tl = E.spoken_timeline(sp)
        self.assertEqual([p['ipa'] for p in tl['phones']], ['_', 'h', 'ɛ', 'l', 'o', '_', 'ə', 'n'])
        self.assertEqual([(w['text'], w['start'], w['end']) for w in tl['words']],
                         [('Hello', a, b), ('again.', c, len(pcm))])
        data, f = lwv.build_lwv(pcm, sr, 'Hello again.', tl)
        self.assertEqual(lwv.validate_lwv(data), [])
        fps = lwv.SLOTS_PER_SECOND
        mouth = f.mouth_track(fps)
        in_pause = mouth[int((b / sr + 0.1) * fps):int((c / sr - 0.1) * fps)]
        self.assertTrue(in_pause)
        self.assertEqual(set(in_pause), {0})                         # closed all through the pause
        self.assertTrue(any(mouth[int((a / sr + 0.05) * fps):int(b / sr * fps)]))   # open while speaking
        self.assertIsNone(E.spoken_timeline(SimpleNamespace(pcm=pcm, rate=sr, phones=[], words=[])))

    def test_truvoice_dry_render_puts_the_mouth_on_the_audio(self):
        """The Effects page's TruVoice line: the effect events keep the engine's own times (Fantasia X gets
        those live), and the lip-sync timeline moves the sounds onto the audio (the events lead it by its
        leading silence) and keeps the pause."""
        sr = 11025
        lead = 1433
        pcm = np.concatenate([np.zeros(lead), vowel(0.5, sr), np.zeros(8000), vowel(0.3, sr)]).astype(np.int16)
        fake = SimpleNamespace(pcm=pcm, rate=sr, events={'events': []})
        vis = [{'start': 0, 'end': 2000, 'ipa': 'h'}, {'start': 2000, 'end': 5500, 'ipa': 'ɛ'},
               {'start': 5500, 'end': 13500, 'ipa': ''}, {'start': 13500, 'end': 16000, 'ipa': 'o'}]
        words = [{'word': 'Hey', 'char_offset': 0, 'sample': 0}, {'word': 'oh', 'char_offset': 4, 'sample': 13500}]
        with mock.patch('voiceforge.tv.render.render_result', return_value=fake), \
                mock.patch('voiceforge.engines.sapi4.phone_timings', return_value=vis), \
                mock.patch('voiceforge.engines.sapi4.word_timings', return_value=words):
            d = E.render_dry('truvoice', 'Adult Male #1', None, 'Hey \\Pau=700\\ oh')
        self.assertEqual([(e['type'], e['pos']) for e in d.events],
                         [('word', 0), ('phone', 0), ('phone', 2000), ('word', 13500), ('phone', 13500)])
        ph = d.timeline['phones']
        self.assertEqual([p['ipa'] for p in ph], ['_', 'h', 'ɛ', '_', 'o'])
        shift = ph[1]['start']
        self.assertLessEqual(abs(shift - lead), int(0.005 * sr))            # the measured leading silence
        self.assertEqual((ph[3]['start'] - shift, ph[3]['end'] - shift), (5500, 13500))
        self.assertEqual([(w['text'], w['start'] - shift) for w in d.timeline['words']], [('Hey', 0), ('oh', 13500)])

    def test_voice_keys_and_bases(self):
        from voiceforge import fantasiax as FX
        self.assertEqual(E.tv_base_key('Adult Male #3'), 'truvoice_m3')
        self.assertEqual(E.tv_base_key('Adult Female #2'), 'truvoice_f2')
        self.assertIsNone(E.tv_base_key('Peter'))
        self.assertEqual(E.lh_base_key('eng/male'), 'lh_eng_m')
        self.assertEqual(E.lh_base_key('frf/female'), 'lh_frf_f')
        self.assertIsNone(E.lh_base_key('english'))
        keys = {b['key'] for b in FX.STOCK_BASES}
        for i in range(1, 9):
            self.assertIn(E.tv_base_key('Adult Male #%d' % i), keys)
        for i in (1, 2):
            self.assertIn(E.tv_base_key('Adult Female #%d' % i), keys)
        from voiceforge.install import LH_VOICES
        for code in LH_VOICES:
            for g in ('male', 'female'):
                self.assertIn(E.lh_base_key('%s/%s' % (code, g)), keys)
        self.assertEqual(E.split_key('ms:stock:sam'), ('ms', 'stock:sam'))
        self.assertEqual(E.split_key('truvoice:Adult Male #1'), ('truvoice', 'Adult Male #1'))
        with self.assertRaises(ValueError):
            E.split_key('sam')

        class FakeSession:
            def choices(self, stock_refs=False):
                return [('Sam (stock)', 'stock:sam'), ('My voice', 'v1')]
        ch = E.voice_choices(FakeSession(), [{'id': 'Adult Male #1', 'label': 'Adult Male #1 (Peter)'}],
                             [{'id': 'eng/female', 'label': 'Carol'}])
        self.assertEqual([k for _, k in ch], ['ms:stock:sam', 'ms:v1', 'truvoice:Adult Male #1', 'tts3000:eng/female'])
        self.assertEqual(ch[2][0], 'TruVoice: Adult Male #1 (Peter)')

    def test_agent_timeout_covers_long_audio(self):
        self.assertEqual(E.agent_timeout(5), 60.0)
        self.assertEqual(E.agent_timeout(75), 105.0)
        self.assertEqual(E.default_character(['Genie', 'Merlin']), 'Merlin')
        self.assertEqual(E.default_character(['Bonzi']), 'Bonzi')
        self.assertEqual(E.default_character([]), 'Merlin')

    def test_apply_routes(self):
        d = fake_dry()
        chain = [{'effect': 'monotone', 'note': 50, 'amount': 100}, {'effect': 'echo', 'enabled': False}]
        y = E.apply_route('numpy', d, chain, 1)
        self.assertEqual((y.dtype, len(y)), (np.int16, len(d.pcm)))
        self.assertTrue(np.array_equal(y, fx.apply(d.pcm, d.rate, chain[:1], events=d.events, seed=1)))
        self.assertTrue(np.array_equal(E.apply_route('numpy', d, [], 1), d.pcm))
        from voiceforge.fx import native
        if not native.available():
            self.skipTest('fxdsp64.dll not built')
        z = E.apply_route('native', d, chain, 1)                  # parity itself: tests/test_fx_parity.py
        self.assertEqual((z.dtype, len(z)), (np.int16, len(d.pcm)))
        self.assertTrue(np.array_equal(E.apply_route('native', d, [{'effect': 'echo'}], 1),
                                       fx.apply(d.pcm, d.rate, [{'effect': 'echo'}], seed=1)))

    def test_emotion_style_routes_kit_and_timeline(self):
        """An emotion style makes B longer: apply_route_ex returns the position map, uses the voice's
        kit, and the LWV timeline follows the words through the map."""
        d = fake_dry()
        y0, none = E.apply_route_ex('numpy', d, [{'effect': 'echo'}], 1)
        self.assertIsNone(none)
        self.assertTrue(np.array_equal(y0, E.apply_route('numpy', d, [{'effect': 'echo'}], 1)))
        chain = [{'effect': 'laughter', 'style': 'between words'}]
        y, pm = E.apply_route_ex('numpy', d, chain, 3)
        self.assertEqual(y.dtype, np.int16)
        self.assertGreater(len(y), len(d.pcm))
        self.assertTrue(np.array_equal(y, fx.apply(d.pcm, d.rate, chain, events=d.events, seed=3)))
        from voiceforge.fx.emotion.kit import KIT_PITCHES, KIT_SYLLABLES, Kit
        from voiceforge.fx import measure as M
        kit = Kit(d.rate)
        for syl, _ in KIT_SYLLABLES[:4]:
            for p in KIT_PITCHES[:2]:
                kit.add(syl, p, M.synth_vowel(d.rate, p * 0.9, 0.22), p * 0.9)
        tmp = tempfile.mkdtemp(prefix='vf_kit_')
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, 'voice.vfkit')
        kit.save(path)
        yk, _ = E.apply_route_ex('numpy', d, chain, 3, kit=path)
        self.assertFalse(len(yk) == len(y) and np.array_equal(yk, y))             # the kit's laughs
        tl = E.map_timeline(d.timeline, pm, len(y))
        for k in ('phones', 'words'):
            self.assertEqual(len(tl[k]), len(d.timeline[k]))
            for a, b in zip(d.timeline[k], tl[k]):
                self.assertEqual(b['start'], min(len(y), pm.map_pos(a['start'])))
                self.assertLessEqual(b['start'], b['end'])
                self.assertLessEqual(b['end'], len(y))
        self.assertEqual([w['text'] for w in tl['words']], ['Hello', 'there'])
        from voiceforge.fx import native
        if not native.available():
            self.skipTest('fxdsp64.dll not built')
        z, pmc = E.apply_route_ex('native', d, chain, 3, kit=path)                # parity: tests/test_fx_parity.py
        self.assertEqual(len(z), len(yk))
        self.assertLessEqual(int(np.max(np.abs(z.astype(np.int64) - yk.astype(np.int64)))), 1)
        self.assertEqual(pmc.map_pos(len(d.pcm) // 2), E.apply_route_ex('numpy', d, chain, 3, kit=path)[1].map_pos(len(d.pcm) // 2))

    def test_preview_kit(self):
        from voiceforge import fantasiax as FX
        with mock.patch.object(FX, 'base_kit', return_value='C:\\kits\\sam.vfkit') as bk:
            self.assertEqual(E.preview_kit('ms', 'Sam', None, 'sam'), ('C:\\kits\\sam.vfkit', ''))
        self.assertEqual(bk.call_args[0][0].mode_guid, FX.stock_base('sam')['mode_guid'])
        with mock.patch.object(FX, 'base_kit', return_value=None), \
                mock.patch.object(FX, 'dll_path', return_value=None), \
                mock.patch.object(FX, 'ensure_kit') as ek:
            kit, why = E.preview_kit('ms', 'Sam', None, 'sam')
        self.assertIsNone(kit)
        self.assertIn('not built yet', why)
        self.assertIn(E.NO_KIT, why)
        ek.assert_not_called()
        seen = []
        with mock.patch.object(FX, 'base_kit', return_value=None), \
                mock.patch.object(FX, 'dll_path', return_value='C:\\x\\FantasiaX.dll') as dp, \
                mock.patch.object(FX, 'ensure_kit', return_value='C:\\kits\\new.vfkit') as ek:
            self.assertEqual(E.preview_kit('ms', 'Sam', None, 'sam', progress=lambda d, t: seen.append(d)),
                             ('C:\\kits\\new.vfkit', ''))
        self.assertEqual(dp.call_args[1], {'build': False})                      # never builds the DLL for this
        ek.call_args[1]['progress'](3, 40)
        self.assertEqual(seen, [3])
        with mock.patch.object(FX, 'base_kit', return_value=None), \
                mock.patch.object(FX, 'dll_path', return_value='C:\\x\\FantasiaX.dll'), \
                mock.patch.object(FX, 'ensure_kit', side_effect=EngineError('the engine is gone')):
            kit, why = E.preview_kit('ms', 'Sam', None, 'sam')
        self.assertIsNone(kit)
        self.assertIn('the engine is gone', why)
        kit, why = E.preview_kit('tts3000', 'No such voice', None, None)
        self.assertIsNone(kit)
        self.assertIn('no syllable kit for this voice', why)

    def test_manual_topic(self):
        from voiceforge.gui import manual
        topics = {t.id: t for t in manual.load_topics()}
        self.assertIn(E.HELP_TOPIC, topics)
        t = topics[E.HELP_TOPIC]
        self.assertGreater(len(t.plain_text()), 4000)
        anchors = [h[2] for h in t.headings]
        for a in ('presets', 'build-a-chain', 'preview-on-any-voice', 'speak-in-ms-agent', 'fantasia-x-voices',
                  'install-fantasia-x', 'extreme-values'):
            self.assertIn(a, anchors)


# =============================================================================================
# the page
# =============================================================================================
class PageBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='vf_gui_fx_')
        cls._old_work = os.environ.get('VOICEFORGE_WORK')
        os.environ['VOICEFORGE_WORK'] = os.path.join(cls.tmp, 'work')
        cls._old_extreme = limits.extreme()
        limits.set_extreme(False)
        try:
            cls.root = tk.Tk()
        except tk.TclError as e:
            raise unittest.SkipTest('no display for Tk: %s' % e)
        cls.root.withdraw()
        from voiceforge.gui.app import VoiceForgeApp
        from voiceforge.gui.settings import Settings
        cls.app = VoiceForgeApp(cls.root, theme='light', settings=Settings(path=os.path.join(cls.tmp, 's.json')),
                                probe=False, testing=True, synchronous_jobs=True)
        if E.EffectsPage.key not in cls.app._classes:                   # before the page is registered
            cls.app._classes[E.EffectsPage.key] = E.EffectsPage
        cls.page = cls.app.show_page('effects')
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
        limits.set_extreme(cls._old_extreme)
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


class TestChainEditor(PageBase):
    def test_tooltips_everywhere(self):
        p = self.page
        p.set_chain([])
        for name in fx.EFFECTS:                       # one of each effect: every kind of control is built
            p.add_effect(name)
            self.root.update()
            self.assertEqual(missing_tooltips(p), [], name)
        for tab in range(len(p.notebook.tabs())):
            p.notebook.select(tab)
            self.root.update()
        p.select_mode(p.cfg.modes[0].mode_guid)
        self.root.update()
        self.assertEqual(missing_tooltips(p), [])
        self.assertEqual(p.help_topic, 'effects-and-fantasia-x')
        self.assertNoErrors()

    def test_presets_load_their_chains(self):
        p = self.page
        self.assertEqual(set(p.preset_buttons), set(fx.PRESETS))
        for name, b in p.preset_buttons.items():
            b.invoke()
            self.assertEqual([e['effect'] for e in p.chain], [e['effect'] for e in fx.preset_chain(name)], name)
            self.assertEqual(p.preset_name, name)
            self.assertEqual(p.sel, 0)
            self.assertTrue(p.controls, name)
            self.assertEqual(p.problems_label.cget('style'), 'Ok.TLabel', name)
            self.assertEqual(p.chain_list.size(), len(p.chain))
        self.assertNoErrors()

    def test_add_move_toggle_remove_clear(self):
        p = self.page
        p.set_chain([])
        self.assertEqual(p.chain_list.get(0), '(empty: choose a preset or add an effect)')
        p.add_effect('vibrato')
        p.add_effect('echo')
        p.select(0)
        p.add_effect('chorus')                         # inserted after the selection
        self.assertEqual([e['effect'] for e in p.chain], ['vibrato', 'chorus', 'echo'])
        p.select(2)
        p.move(-1)
        self.assertEqual([e['effect'] for e in p.chain], ['vibrato', 'echo', 'chorus'])
        self.assertEqual(p.sel, 1)
        p.move(-5)                                     # out of range: nothing
        p.toggle_selected()
        self.assertIs(p.chain[1]['enabled'], False)
        self.assertIn('✗ off', p.chain_list.get(1))
        self.assertEqual([e['effect'] for e in E.active_chain(p.chain)], ['vibrato', 'chorus'])
        p.toggle_selected()
        self.assertNotIn('enabled', p.chain[1])
        p.remove_selected()
        self.assertEqual([e['effect'] for e in p.chain], ['vibrato', 'chorus'])
        self.app.auto_answers['yes_no'] = True
        p.clear_chain()
        self.assertEqual(p.chain, [])
        self.assertIsNone(p.sel)
        self.assertIn('disabled', p.remove_btn.state())
        self.assertNoErrors()

    def test_controls_edit_the_chain(self):
        p = self.page
        p.set_chain([{'effect': 'vibrato'}, {'effect': 'autotune'}, {'effect': 'monotone'}, {'effect': 'sing'}])
        p.select(0)
        s = p.controls['depth'].slider
        self.assertEqual((s.lo, s.hi), (0.0, 200.0))
        self.assertIn('Peak pitch deviation', s.tooltip)
        s.set(80, notify=True)
        self.assertEqual(p.chain[0]['depth'], 80)
        p.select(1)
        c = p.controls['scale']
        c.set('minor')
        c.widget.event_generate('<<ComboboxSelected>>')
        self.assertEqual(p.chain[1]['scale'], 'minor')
        p.select(2)
        self.assertEqual(p.controls['note'].slider.unit.cget('text'), 'A3')
        p.controls['note'].slider.set(60, notify=True)
        self.assertEqual(p.chain[2]['note'], 60)
        self.assertEqual(p.controls['note'].slider.unit.cget('text'), 'C4')
        chk = p.controls['fit_octave'].widget
        chk.invoke()
        self.assertEqual(p.chain[2]['fit_octave'], 0)
        p.select(3)
        mel = p.controls['melody']
        self.assertIn('twinkle', mel.widget.cget('values'))
        mel.set('ode_to_joy')
        mel.widget.event_generate('<<ComboboxSelected>>')
        self.assertEqual(p.chain[3]['melody'], 'ode_to_joy')
        self.assertIsNone(p.preset_name)
        self.assertEqual(E.chain_problems(p.chain), [])
        self.assertNoErrors()

    def test_extreme_mode_widens_and_narrows(self):
        p = self.page
        p.set_chain([{'effect': 'vibrato'}])
        p.select(0)
        try:
            self.app.set_extreme(True)
            s = p.controls['depth'].slider
            self.assertEqual((s.lo, s.hi), (0.0, 1200.0))
            s.set(900, notify=True)
            self.assertEqual(p.chain[0]['depth'], 900)
            self.assertEqual(s.badge_text(), 'EXTREME')
            self.assertEqual(p.problems_label.cget('style'), 'Ok.TLabel')
            self.assertIn('extreme', p.problems_label.cget('text'))
            self.app.set_extreme(False)
            self.assertEqual(p.chain[0]['depth'], 200)             # clamped back and reported to the page
            self.assertEqual(p.problems_label.cget('style'), 'Ok.TLabel')
            # a loaded chain past the normal range is kept (not clamped) and reported
            p.set_chain([{'effect': 'vibrato', 'depth': 700}])
            self.assertEqual(p.chain[0]['depth'], 700)
            self.assertEqual(p.problems_label.cget('style'), 'Err.TLabel')
            self.assertIn('extreme values mode', p.problems_label.cget('text'))
        finally:
            self.app.set_extreme(False)
        self.assertNoErrors()

    def test_chain_files(self):
        p = self.page
        p.load_preset('Funeral singer')
        path = os.path.join(self.tmp, 'chain.json')
        self.app.auto_answers['save_file'] = path
        p.save_chain()
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        self.assertEqual(data['label'], 'Funeral singer')
        self.assertIn('notes', data['chain'][0])                       # the melody is baked in
        p.set_chain([])
        self.app.auto_answers['open_file'] = path
        p.open_chain()
        self.assertEqual([e['effect'] for e in p.chain], ['sing', 'reverb'])
        self.assertNotIn('notes', p.chain[0])                          # edited by name again
        # nested {'effect', 'params'} entries are flattened
        p.set_chain([{'effect': 'echo', 'params': {'delay': 400}}])
        self.assertEqual(p.chain[0]['delay'], 400)
        bad = os.path.join(self.tmp, 'bad.json')
        with open(bad, 'w', encoding='utf-8') as f:
            f.write('{"chain": [{"effect": "nope"}]}')
        self.app.auto_answers['open_file'] = bad
        p.open_chain()
        self.assertEqual(len(self.app.errors), 1)


class TestPreview(PageBase):
    def setUp(self):
        super().setUp()
        stand_in_stock_voices(self, self.app.session)     # the renders are mocked: no Sam needed (CI)

    def test_voice_list(self):
        p = self.page
        keys = [k for _, k in p._voice_items]
        for k in ('ms:stock:sam', 'ms:stock:mary', 'ms:stock:mike'):
            self.assertIn(k, keys)
        self.assertEqual(p.voice_key(), 'ms:stock:sam')
        for name in ('truvoice', 'tts3000'):
            for v in p.voice_lists.get(name) or []:
                self.assertIn('%s:%s' % (name, v['id']), keys)
        with self.assertRaises(KeyError):
            p.set_voice('truvoice:nobody')

    def test_preview_ab_lwv_and_agent(self):
        p = self.page
        p.load_preset('Robot monotone in A')
        p.set_route('numpy')
        p._dry_cache.clear()
        dry = fake_dry()
        with mock.patch.object(E, 'render_dry', return_value=dry) as rd, \
                mock.patch.object(p.app, 'play') as play:
            p.preview()
            self.pump()
            self.assertEqual(rd.call_count, 1)
            self.assertIsNotNone(p.wet)
            self.assertEqual(len(p.wet), len(dry.pcm))
            self.assertFalse(np.array_equal(p.wet, dry.pcm))
            self.assertFalse(p.is_stale())
            play.assert_called()
            self.assertIn('A: a test signal', p.preview_info.get())
            self.assertIn('Engine timings: 2 words, 4 phones', p.preview_info.get())
            p.play_ab()
            ab = play.call_args[0][0]
            self.assertEqual(len(ab), 2 * len(dry.pcm) + int(0.4 * dry.rate))
            # the dry render is cached: a new chain renders B only
            p.load_preset('Whisper')
            self.assertTrue(p.is_stale())
            p.preview()
            self.assertEqual(rd.call_count, 1)
        self.assertIs(p.lwv_timeline(), dry.timeline)
        from voiceforge.agent import lwv
        path = os.path.join(self.tmp, 'b.lwv')
        self.app.auto_answers['save_file'] = path
        p.export_lwv()
        f = lwv.read_lwv(path)
        self.assertEqual(lwv.validate_lwv(path), [])
        # written at the rate MS Agent plays it at (16000 Hz with words), same length in seconds
        self.assertEqual(f.rate, lwv.AGENT_WORDS_RATE)
        self.assertEqual(f.frames, -(-len(p.wet) * f.rate // p.wet_rate))
        self.assertEqual([w.text for w in f.words], ['Hello', 'there'])
        from voiceforge.agent.msagent import SpeakResult
        ok = SpeakResult(ok=True, returncode=0, summary={'ok': True}, events=[], captures=[], stderr='')
        with mock.patch.object(p, 'agent_state_now', return_value=(True, '')), \
                mock.patch('voiceforge.agent.msagent.speak', return_value=ok) as speak:
            p.char_var.set('Genie')
            p.speak_in_agent()
            self.pump()
        args, kw = speak.call_args
        self.assertEqual(args[0], 'Genie')
        self.assertIs(kw['audio'][0], p.wet)
        self.assertEqual(kw['audio'][1], dry.rate)
        self.assertIs(kw['timeline'], dry.timeline)
        self.assertGreaterEqual(kw['timeout'], 60)
        self.assertNotIn('\\', kw['text'])
        self.assertFalse(kw['cancel']())                 # round 4, item 9: Cancel stops the character
        self.assertIn('Genie spoke', p.agent_state.cget('text'))
        self.assertNoErrors()

    def test_agent_renders_first_and_reports_failure(self):
        p = self.page
        p.load_preset('Shouting')
        p._dry_cache.clear()
        p.text_panel.set('A new line to say.')
        from voiceforge.agent.msagent import SpeakResult
        bad = SpeakResult(ok=False, returncode=3, summary={'ok': False, 'error': 'no server'}, events=[], captures=[],
                          stderr='x')
        with mock.patch.object(E, 'render_dry', return_value=fake_dry()) as rd, \
                mock.patch.object(p.app, 'play'), \
                mock.patch.object(p, 'agent_state_now', return_value=(True, '')), \
                mock.patch('voiceforge.agent.msagent.speak', return_value=bad) as speak:
            self.assertTrue(p.is_stale())
            p.speak_in_agent()
            self.pump()
        self.assertEqual(rd.call_count, 1)
        self.assertEqual(speak.call_count, 1)
        self.assertEqual(len(self.app.errors), 1)
        self.assertIn('MS Agent could not speak', self.app.errors[0]['message'])
        with mock.patch.object(p, 'agent_state_now', return_value=(False, 'MS Agent is not installed')):
            self.app.errors.clear()
            p.speak_in_agent()
            self.assertIn('not available', self.app.errors[0]['message'])

    def test_fantasiax_route_and_errors(self):
        p = self.page
        p.load_preset('8-bit')
        p.set_route('fantasiax')
        dry = fake_dry()
        r = mock.Mock(pcm=fx.apply(dry.pcm, dry.rate, fx.preset_chain('8-bit')), rate=dry.rate)
        with mock.patch.object(E, 'render_dry', return_value=dry), \
                mock.patch.object(E, 'render_fantasiax', return_value=r) as rf, \
                mock.patch.object(p.app, 'play'):
            p.seed_var.set('7')
            p.preview()
            self.pump()
        args = rf.call_args[0]
        self.assertEqual(args[0], 'ms')
        self.assertEqual(args[3], 'sam')                                 # a stock base, nothing staged
        self.assertEqual([e['effect'] for e in args[5]], ['autotune', 'bitcrush'])
        self.assertEqual(args[6], 7)
        self.assertIn('Fantasia X DLL', p.preview_info.get())
        p.set_route('numpy')
        p.set_chain([{'effect': 'vibrato', 'depth': 99999}])
        p.preview()
        self.assertIn('problems', self.app.errors[-1]['message'])

    def test_emotion_style_preview_uses_the_kit_and_moves_the_mouth(self):
        p = self.page
        p.load_preset('Laughing')
        p.set_route('numpy')
        p._dry_cache.clear()
        dry = fake_dry()
        with mock.patch.object(E, 'render_dry', return_value=dry), \
                mock.patch.object(E, 'preview_kit', return_value=(None, 'no kit in this test')) as pk, \
                mock.patch.object(p.app, 'play'):
            p.preview()
            self.pump()
        self.assertEqual(pk.call_count, 1)
        self.assertEqual((pk.call_args[0][0], pk.call_args[0][3]), ('ms', 'sam'))
        self.assertTrue(callable(pk.call_args[1]['progress']))
        self.assertGreater(len(p.wet), len(dry.pcm))
        self.assertIsNotNone(p.wet_map)
        self.assertIn('no kit in this test', p.preview_info.get())
        self.assertEqual(p.lwv_timeline(), E.map_timeline(dry.timeline, p.wet_map, len(p.wet)))
        p.load_preset('Whisper')                                  # no style: no kit, no map
        with mock.patch.object(E, 'render_dry', return_value=dry), \
                mock.patch.object(E, 'preview_kit') as pk, \
                mock.patch.object(p.app, 'play'):
            p.preview()
            self.pump()
        pk.assert_not_called()
        self.assertIsNone(p.wet_map)
        self.assertIs(p.lwv_timeline(), dry.timeline)
        p.load_preset('Laughing')                                 # Fantasia X: longer by design, no warning
        p.set_route('fantasiax')
        from voiceforge.fx import native
        y, pm = E.apply_route_ex('numpy', dry, E.active_chain(p.chain), p._seed())
        moved = [dict(e, pos=pm.map_pos(e['pos'])) for e in dry.events]    # where Fantasia X puts the events
        r = mock.Mock(pcm=y, rate=dry.rate)
        with mock.patch.object(E, 'render_dry', return_value=dry), \
                mock.patch.object(E, 'render_fantasiax', return_value=r) as rf, \
                mock.patch.object(E, 'preview_kit', return_value=(None, 'no kit in this test')), \
                mock.patch.object(native, 'available', return_value=False), \
                mock.patch.object(fx, 'events_from_render', return_value=moved), \
                mock.patch.object(p.app, 'play'):
            p.preview()
            self.pump()
        self.assertTrue(callable(rf.call_args[1]['progress']))
        self.assertNotIn('Fantasia X gave', p.preview_info.get())
        # round 4, item 9: the live render keeps the lip-sync (it used the loudness mouth): the dry line's phones
        # moved through the style's map, which puts the engine's events where Fantasia X put them
        self.assertIsNotNone(p.wet_map)
        self.assertEqual(p.lwv_timeline(), E.map_timeline(dry.timeline, p.wet_map, len(p.wet)))
        own = {'phones': [{'start': 0, 'end': 10, 'ipa': 'a'}], 'words': []}
        r2 = mock.Mock(pcm=np.concatenate([dry.pcm, dry.pcm]), rate=dry.rate)    # not what the map gives
        with mock.patch.object(E, 'render_dry', return_value=dry), \
                mock.patch.object(E, 'render_fantasiax', return_value=r2), \
                mock.patch.object(E, 'preview_kit', return_value=(None, 'no kit in this test')), \
                mock.patch.object(native, 'available', return_value=False), \
                mock.patch.object(E, 'render_timeline', return_value=own) as rt, \
                mock.patch.object(p.app, 'play'):
            p.preview()
            self.pump()
        self.assertIsNone(p.wet_map)
        self.assertIs(p.lwv_timeline(), own)                      # B's own events, as Fantasia X moved them
        self.assertEqual(rt.call_args[0][:2], ('ms', r2))
        self.assertNoErrors()


class TestStaleB(PageBase):
    def setUp(self):
        super().setUp()
        stand_in_stock_voices(self, self.app.session)     # the renders are mocked: no Sam needed (CI)

    def test_b_is_marked_out_of_date_and_a_then_b_renders_again(self):
        """Regression (round-3 review): after a preset change, A then B, B Play and B Save still used the
        previous chain's render and the info box still named the old preset."""
        p = self.page
        p.load_preset('Laughing')
        p.set_route('numpy')
        p._dry_cache.clear()
        dry = fake_dry()
        with mock.patch.object(E, 'render_dry', return_value=dry), mock.patch.object(p.app, 'play') as play:
            p.preview()
            self.pump()
            old_b = p.wet.copy()
            self.assertIsNotNone(p.player_b.pcm)
            self.assertNotIn('disabled', p.player_b.play_btn.state())
            p.load_preset('Autotune pop')
            self.assertTrue(p.is_stale())
            self.assertIsNone(p.player_b.pcm)                                # B Play / Save are disabled
            self.assertIn('disabled', p.player_b.save_btn.state())
            self.assertIn('out of date', p.player_b.info.cget('text'))
            self.assertIn('out of date', p.preview_info.get())
            play.reset_mock()
            p.play_ab()                                                      # renders B for the new chain first
            self.pump()
            self.assertFalse(p.is_stale())
            ab = play.call_args[0][0]
            b = ab[len(dry.pcm) + int(0.4 * dry.rate):]
            self.assertFalse(np.array_equal(b, old_b))
            self.assertTrue(np.array_equal(b, p.wet))
            self.assertIsNotNone(p.player_b.pcm)
            self.assertIn('Autotune pop', p.preview_info.get())
            self.assertNotIn('out of date', p.preview_info.get())
            # changing the variation also makes B out of date; going back restores it
            p.seed_var.set('99')
            self.assertIsNone(p.player_b.pcm)
            p.seed_var.set('1')
            self.assertIsNotNone(p.player_b.pcm)
        self.assertNoErrors()


class TestFantasiaXInAgent(PageBase):
    def test_not_installed_says_so(self):
        """Regression (round-3 review): with nothing installed, 'Test in MS Agent' blamed FantasiaX.json."""
        p = self.page
        p._load_config()
        p.select_mode(p.cfg.modes[0].mode_guid)
        with mock.patch.object(p, 'agent_state_now', return_value=(True, '')), \
                mock.patch.object(E, 'FX_installed', return_value=None), \
                mock.patch('voiceforge.agent.msagent.speak') as speak:
            p.test_mode_in_agent()
            self.pump()
        speak.assert_not_called()                                            # nothing started to fail
        msg = self.app.errors[-1]['message']
        self.assertIn('not installed', msg)
        self.assertIn('Write install scripts', msg)
        self.assertNotIn('is it in the installed', msg)
        self.app.errors.clear()
        from voiceforge.agent.msagent import SpeakResult
        bad = SpeakResult(ok=False, returncode=5, summary={'ok': False, 'error': 'SetTTSModeID failed'}, events=[],
                          captures=[], stderr='x')
        inst = {'dll': os.path.join('fx', 'FantasiaX.dll'), 'config': os.path.join('fx', 'FantasiaX.json'),
                'engine_value': 'x'}
        with mock.patch.object(p, 'agent_state_now', return_value=(True, '')), \
                mock.patch.object(E, 'FX_installed', return_value=inst), \
                mock.patch('voiceforge.agent.msagent.speak', return_value=bad) as speak:
            p.test_mode_in_agent()
            self.pump()
        self.assertFalse(speak.call_args[1]['cancel']())                    # Cancel stops the character
        msg = self.app.errors[-1]['message']
        self.assertIn('Fantasia X is installed', msg)
        self.assertIn('FantasiaX.json', msg)
        p.revert_config()

    def test_wave_synth_voice_with_an_old_install(self):
        """A Wave Synth voice that MS Agent speaks with its reader's own voice: said after the test."""
        from voiceforge import fantasiax as fxx, wavesynth as W
        from voiceforge.agent.msagent import SpeakResult
        p = self.page
        p._load_config()
        m = p.add_wavesynth_voice(W.preset('Robot'), 'Robot')
        self.assertEqual(p._mode().mode_guid, m.mode_guid)
        ok = SpeakResult(ok=True, returncode=0, summary={'ok': True}, events=[], captures=[], stderr='')
        inst = {'dll': os.path.join('fx', 'FantasiaX.dll'), 'config': os.path.join('fx', 'FantasiaX.json'),
                'engine_value': 'x'}
        for problem, reader in (('the installed Fantasia X (x) is older than the Wave Synth, so ...', ''),
                                ('', 'msttssyn.dll is not the build of msttssyn.dll the Wave Synth knows'), ('', '')):
            self.app.errors.clear()
            with mock.patch.object(p, 'agent_state_now', return_value=(True, '')), \
                    mock.patch.object(E, 'FX_installed', return_value=inst), \
                    mock.patch.object(fxx, 'agent_problem', return_value=problem), \
                    mock.patch.object(fxx, 'wavesynth_reader_problem', return_value=reader), \
                    mock.patch('voiceforge.agent.msagent.speak', return_value=ok):
                p.test_mode_in_agent()
                self.pump()
            if problem or reader:
                self.assertEqual(len(self.app.errors), 1)
                self.assertIn(' spoke, but ' + (problem or reader), self.app.errors[0]['message'])
            else:
                self.assertNoErrors()
        p.revert_config()


class TestSmallWindowLayout(PageBase):
    def test_new_voice_from_edited_chain_settles_at_1024x700(self):
        """Regression (round-3 review, blocker): at 1024 x 700, '+ New from chain' with an edited chain made
        the MS Agent script box's horizontal scroll bar appear and disappear forever; the window could
        then not be closed (quit hung in update_idletasks)."""
        from voiceforge.gui.app import run_idle_bounded
        import _tkinter
        p = self.page
        self.root.deiconify()
        self.root.geometry('1024x700+20+20')
        try:
            self.root.update()
            p._load_config()
            p.load_preset('Sheep')
            sel = next(i for i, e in enumerate(p.chain) if e['effect'] == 'vibrato')
            p.select(sel)
            p.controls['depth'].slider.set(50, notify=True)
            p.notebook.select(p.tab_modes)
            self.root.update()
            p.new_mode()
            self.assertIn('Vibrato', p.mode_name_var.get())
            settled = False
            flags = _tkinter.ALL_EVENTS | _tkinter.DONT_WAIT
            for _ in range(4000):
                if not self.root.tk.dooneevent(flags):
                    settled = True
                    break
            self.assertTrue(settled, 'the layout keeps changing (busy loop)')
            self.assertLessEqual(p.snippet_panel.hsb_shown, 3)
            self.assertLess(run_idle_bounded(self.root, limit=500), 500)     # what quit() runs: it returns
            p.revert_config()
        finally:
            self.root.withdraw()


class TestFantasiaXVoices(PageBase):
    def test_starter_set_and_crud(self):
        from voiceforge import fantasiax as FX
        p = self.page
        p._load_config()
        self.assertEqual(len(p.cfg.modes), len(FX.STARTER_SET))
        self.assertEqual(len(p.mode_tree.get_children()), len(FX.STARTER_SET))
        self.assertFalse(p.cfg_dirty)
        # new voice from the editor chain on Mary
        p.load_preset('Sheep')
        p.base_var.set('Mary')
        p.new_mode()
        m = p._mode()
        self.assertEqual(m.name, 'Mary (Fantasia X: Sheep)')
        self.assertEqual(m.mode_guid, FX.mode_guid_for(FX.stock_base('mary')['mode_guid'], m.name))
        self.assertEqual(m.gender, 1)
        self.assertEqual(p.guid_var.get(), m.mode_guid)
        self.assertIn(m.mode_guid, p.snippet_panel.get())
        self.assertTrue(p.cfg_dirty)
        self.assertEqual(p.unsaved_names(), ['Fantasia X voices (FantasiaX.json)'])
        p.new_mode()                                                     # same name again: numbered
        self.assertEqual(p._mode().name, 'Mary (Fantasia X: Sheep) 2')
        # rename keeps the TTSModeID
        guid = p._mode().mode_guid
        p.mode_name_var.set('Mary the sheep')
        p.desc_var.set('baa')
        p.apply_mode_fields()
        self.assertEqual(p._mode().mode_guid, guid)
        self.assertEqual(p._mode().name, 'Mary the sheep')
        self.assertEqual(p._mode().description, 'baa')
        # edit its chain in tab 1 and store it back
        p.edit_mode_chain()
        self.assertEqual([e['effect'] for e in p.chain], ['pitch_shift', 'vibrato', 'tremolo', 'eq'])
        p.select(1)
        p.remove_selected()
        p.use_editor_chain()
        self.assertEqual([e['effect'] for e in p._mode().chain], ['pitch_shift', 'tremolo', 'eq'])
        # the JScript snippet and the Agent character of a TruVoice base
        merlin = next(x for x in p.cfg.modes if x.name.startswith('TruVoice Male #3'))
        p.select_mode(merlin.mode_guid)
        self.assertEqual(p.mode_char_var.get(), 'Merlin')
        p.lang_var.set('JScript')
        p._show_snippet()
        self.assertIn('ch.TTSModeID = "%s";' % merlin.mode_guid, p.snippet_panel.get())
        p.lang_var.set('VBScript')
        # save, reload: the same voices
        self.assertTrue(p.save_config())
        path = os.path.join(os.environ['VOICEFORGE_WORK'], 'fantasiax', 'FantasiaX.json')
        self.assertTrue(os.path.isfile(path))
        self.assertFalse(p.cfg_dirty)
        names = [x.name for x in p.cfg.modes]
        p._load_config()
        self.assertEqual([x.name for x in p.cfg.modes], names)
        # remove, revert
        self.app.auto_answers['yes_no'] = True
        p.select_mode('Mary the sheep')
        p.remove_mode()
        self.assertNotIn('Mary the sheep', [x.name for x in p.cfg.modes])
        p.revert_config()
        self.assertIn('Mary the sheep', [x.name for x in p.cfg.modes])
        # start empty, then the starter voices come back
        p.start_empty()
        self.assertEqual(p.cfg.modes, [])
        p.restore_starter()
        self.assertEqual(len(p.cfg.modes), len(FX.STARTER_SET))
        p.restore_starter()                                              # nothing added twice
        self.assertEqual(len(p.cfg.modes), len(FX.STARTER_SET))
        p.revert_config()
        self.assertNoErrors()

    def test_extreme_values_need_the_mode_to_save(self):
        p = self.page
        p._load_config()
        p.set_chain([{'effect': 'vibrato', 'depth': 800}])
        p.base_var.set('Sam')
        p.new_mode()
        name = p._mode().name
        self.assertFalse(p.save_config())                                # extreme mode off: refused
        self.assertIn('Extreme values', self.app.errors[-1]['message'])
        self.app.errors.clear()
        try:
            self.app.set_extreme(True)
            self.app.auto_answers['yes_no'] = False
            self.assertFalse(p.save_config())                            # asked once, declined
            self.app.auto_answers['yes_no'] = True
            self.assertTrue(p.save_config())
        finally:
            self.app.set_extreme(False)
        self.app.auto_answers['yes_no'] = True
        p.select_mode(name)
        p.remove_mode()
        self.assertTrue(p.save_config())
        self.assertNoErrors()

    def test_crash_tier_base_needs_two_confirmations(self):
        """Regression (round-3 release check): a base voice with values known to crash the engine was always
        refused with a developer message ('confirm_crash=2'). Now two explicit dialogs, as on Character Voices."""
        from voiceforge import fantasiax as FX
        p = self.page
        p._load_config()
        p.cfg_dirty = False
        crash_msg = ('this Fantasia X voice uses values known to crash the original engine (tv: F1 +700 %); a crash '
                     'inside MS Agent closes the whole program. Previews and WAV export are fine; to install it '
                     'anyway confirm twice (confirm_crash=2)')
        finding = 'Adult Male #2 (tv_enua.dll copy): F1 scale 700 % crashes the engine'
        calls = []

        def plan_install(cfg, extreme=False, confirm_crash=0, **kw):
            calls.append(('plan', confirm_crash))
            ok = confirm_crash == 2
            return SimpleNamespace(ok=ok, errors=[] if ok else [crash_msg], describe=lambda: 'the plan')

        def write_scripts(cfg, out_dir=None, extreme=False, confirm_crash=0, **kw):
            calls.append(('write', confirm_crash))
            return (os.path.join(out_dir, 'Install-FantasiaX.ps1'), os.path.join(out_dir, 'Uninstall-FantasiaX.ps1'),
                    plan_install(cfg, extreme, confirm_crash))
        out = os.path.join(self.tmp, 'crash_scripts')
        with mock.patch.object(FX, 'dll_path', return_value='FantasiaX.dll'), \
                mock.patch.object(FX, 'plan_install', side_effect=plan_install), \
                mock.patch.object(FX, 'write_scripts', side_effect=write_scripts), \
                mock.patch.object(FX, 'crash_findings', return_value=[finding]):
            for answers in ([False], [True, False]):
                calls.clear()
                self.app.auto_answers['directory'] = out
                with mock.patch.object(self.app, 'ask_yes_no', side_effect=list(answers)) as ask:
                    p.write_scripts()
                    self.pump()
                self.assertEqual(ask.call_count, len(answers))
                self.assertIn('Values that crash the engine (1 of 2)', ask.call_args_list[0][0][0])
                self.assertIn(finding, ask.call_args_list[0][0][1])               # the finding, in plain words
                self.assertNotIn('confirm_crash', ask.call_args_list[0][0][1])
                self.assertEqual(calls, [('plan', 0)])                              # nothing written
                self.assertIn('No script was written', p.plan_panel.get())
                self.assertNoErrors()
            calls.clear()
            self.app.auto_answers['directory'] = out
            with mock.patch.object(self.app, 'ask_yes_no', side_effect=[True, True]):
                p.write_scripts()
                self.pump()
            self.assertEqual(calls[:3], [('plan', 0), ('plan', 2), ('write', 2)])
            text = p.plan_panel.get()
            self.assertIn('Written (not run)', text)
            self.assertIn('confirmed twice', text)
            self.assertNoErrors()
            # any other planning error: a plain error dialog, nothing written
            with mock.patch.object(FX, 'plan_install', return_value=SimpleNamespace(
                    ok=False, errors=['the base voice tv_enua.dll was not found'], describe=lambda: '')):
                self.app.auto_answers['directory'] = out
                p.write_scripts()
                self.pump()
            self.assertEqual(len(self.app.errors), 1)
            self.assertIn('cannot be planned: the base voice tv_enua.dll was not found', self.app.errors[0]['message'])
            self.app.errors.clear()

    def test_write_install_scripts(self):
        from voiceforge import fantasiax as FX
        if not FX.dll_path(build=False):
            self.skipTest('FantasiaX.dll is not built')
        p = self.page
        p._load_config()
        out = os.path.join(self.tmp, 'scripts')
        self.app.auto_answers['directory'] = out
        # the syllable kits of the starter voices with a laughing / crying style are rendered first (short
        # previews through sapi4render, not part of this test); nothing else may run
        with mock.patch('subprocess.run', side_effect=AssertionError('nothing may be run')), \
                mock.patch('subprocess.Popen', side_effect=AssertionError('nothing may be run')), \
                mock.patch.object(FX, 'ensure_kits', return_value={}) as kits:
            p.write_scripts()
            self.pump()
        self.assertNoErrors()
        self.assertEqual(kits.call_count, 1)
        inst = os.path.join(out, 'Install-FantasiaX.ps1')
        self.assertTrue(os.path.isfile(inst))
        self.assertTrue(os.path.isfile(os.path.join(out, 'Uninstall-FantasiaX.ps1')))
        text = p.plan_panel.get()
        self.assertIn('Written (not run)', text)
        self.assertIn('administrator', text)
        self.assertIn(p.cfg.modes[0].mode_guid, text)
        self.assertFalse(p.cfg_dirty)                                    # saved before writing
        p.cfg.modes = []
        p.write_scripts()
        self.assertIn('no voices', self.app.errors[-1]['message'])
        p.revert_config()


@unittest.skipIf(FAST, 'engine test (VOICEFORGE_FAST=1)')
class TestRealPreview(PageBase):
    def test_sam_numpy_and_fantasiax(self):
        from voiceforge import fantasiax as FX
        from voiceforge.engines import sapi4
        if not sapi4.available():
            self.skipTest('the Microsoft engine (sapi4render) is not available')
        p = self.page
        p.set_voice('ms:stock:sam')
        p.text_panel.set('Testing one two three.')
        p.load_preset('Robot monotone in A')
        p.set_route('numpy')
        with mock.patch.object(p.app, 'play'):
            p.preview()
            self.pump()
        self.assertNoErrors()
        self.assertEqual(len(p.wet), len(p.dry.pcm))
        self.assertTrue(p.dry.events)
        self.assertTrue(p.lwv_timeline()['phones'])
        numpy_wet = p.wet.copy()
        if not FX.dll_path(build=False):
            self.skipTest('FantasiaX.dll is not built')
        p.set_route('fantasiax')
        with mock.patch.object(p.app, 'play'):
            p.preview()
            self.pump()
        self.assertNoErrors()
        self.assertEqual(p.wet_rate, p.dry.rate)
        self.assertLess(abs(len(p.wet) - len(numpy_wet)), p.dry.rate // 10)
        from voiceforge.agent import lwv
        path = os.path.join(self.tmp, 'sam.lwv')
        self.app.auto_answers['save_file'] = path
        p.export_lwv()
        self.assertEqual(lwv.validate_lwv(path), [])
        self.assertTrue(lwv.read_lwv(path).phones)


class TestRealTruVoicePause(unittest.TestCase):
    def test_mouth_closes_in_a_pause(self):
        """Round 4, item 9, with the real engine: \\Pau=1000\\ is a pause in the lip-sync timeline, where the
        audio is silent, and the LWV file keeps the mouth closed there."""
        from voiceforge.agent import lwv
        try:
            d = E.render_dry('truvoice', 'Adult Male #1', None, 'Hello there. \\Pau=1000\\ How are you?')
        except (EngineError, OSError) as e:
            self.skipTest('TruVoice is not available: %s' % e)
        sr, x = d.rate, d.pcm.astype(float)
        pauses = [p for p in d.timeline['phones']                       # between the sentences
                  if p['ipa'] == '_' and p['end'] - p['start'] > 0.8 * sr and p['end'] < len(x)]
        self.assertEqual(len(pauses), 1)
        a, b = pauses[0]['start'], pauses[0]['end']
        loud = float(np.sqrt(np.mean(x ** 2)))
        mid = x[a + int(0.1 * sr):b - int(0.1 * sr)]
        self.assertLess(float(np.sqrt(np.mean(mid ** 2))), 0.01 * loud)             # the audio is silent there
        data, f = lwv.build_lwv(d.pcm, sr, 'Hello there. How are you?', d.timeline)
        self.assertEqual(lwv.validate_lwv(data), [])
        fps = lwv.SLOTS_PER_SECOND
        mouth = f.mouth_track(fps)
        self.assertEqual(set(mouth[int((a / sr + 0.1) * fps):int((b / sr - 0.1) * fps)]), {0})
        self.assertEqual([w['text'] for w in d.timeline['words']], ['Hello', 'there.', 'How', 'are', 'you?'])


def tearDownModule():
    """Wait for the job threads and free what is left of the windows here, on the Tk thread (a worker thread
    must never free a Tk object: tests/test_gui_threads.py)."""
    from voiceforge.gui import worker
    worker.wait_for_workers(60)
    gc.collect()


if __name__ == '__main__':
    unittest.main()
