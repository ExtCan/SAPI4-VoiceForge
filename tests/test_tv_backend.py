"""Tests for voiceforge.tv.backend (the 'truvoice' character backend) and voiceforge.tv.install.

The mapping / validation tests run everywhere; building needs a stock tv_enua.dll; previews need
Windows + sapi4render and are skipped with VOICEFORGE_FAST=1. Install plans are only planned and
written as scripts into a temporary folder (never run). The install state folder is redirected to a
temporary folder (VOICEFORGE_INSTALL_STATE) for these tests.
"""
import math
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import numpy as np

from voiceforge import character as C
from voiceforge import tv
from voiceforge.errors import ValidationError
from voiceforge.tv import backend as B
from voiceforge.tv import engine as E

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
HAVE_DLL = bool(tv.stock_dll())


def _read(path):
    with open(path, encoding='utf-8-sig') as f:
        return f.read()


def _can_render() -> bool:
    if FAST or os.name != 'nt' or not HAVE_DLL:
        return False
    from voiceforge.engines import sapi4
    return bool(sapi4.exe_path())


class MappingTest(unittest.TestCase):
    def setUp(self):
        self.b = B.TruVoiceBackend()

    def test_registered_with_character_module(self):
        self.assertIn('truvoice', C.backends())
        self.assertIsInstance(C.get_backend('truvoice'), B.TruVoiceBackend)
        self.assertIsInstance(C.get_backend('truvoice'), C.Backend)

    def test_voices_without_engine(self):
        v = self.b.voices()
        self.assertEqual([x['id'] for x in v], ['Adult Male #%d' % i for i in range(1, 9)] + ['Adult Female #1', 'Adult Female #2'])
        self.assertEqual(v[0]['default_pitch_hz'], 85)
        self.assertEqual(v[8]['gender'], 'female')
        self.assertEqual(v[5]['default_speed_wpm'], 120)
        self.assertEqual(v[2]['guid'], '{CA141FD0-AC7F-11D1-97A3-006008273002}')

    def test_parameters(self):
        ps = self.b.parameters('Adult Female #1')
        keys = [p['key'] for p in ps]
        for k in ('pitch_semitones', 'speed', 'formant_shift', 'breathiness', 'effect', 'f1_scale', 'jitter',
                  'install_as', 'slot', 'mode_name', 'speaker'):
            self.assertIn(k, keys)
        self.assertNotIn('base_pitch', keys)
        for p in ps:
            self.assertTrue({'key', 'label', 'min', 'max', 'default', 'unit', 'help'} <= set(p), p['key'])
            self.assertTrue(p['help'])
        d = {p['key']: p for p in ps}
        self.assertEqual(d['f1_scale']['default'], 32)
        # pitch range follows the engine's 50..400 Hz from 208 Hz
        self.assertAlmostEqual(d['pitch_semitones']['min'], math.ceil(12 * math.log2(50 / 208) * 10) / 10)
        self.assertLessEqual(d['pitch_semitones']['max'], 12 * math.log2(400 / 208))
        self.assertGreater(d['formant_shift']['max'], 1.0)
        self.assertLess(d['formant_shift']['min'], 1.0)
        with self.assertRaises(ValidationError):
            self.b.parameters('Adult Robot #9')

    def test_settings_mapping(self):
        cv = C.CharacterVoice('Test', 'truvoice', 'Adult Male #1', pitch_semitones=12, speed=1.2, formant_shift=1.1,
                              breathiness=0.5)
        s = self.b.settings(cv)
        self.assertEqual(s['problems'], [])
        p = s['params']
        self.assertEqual(p['base_pitch'], 170)
        self.assertEqual(p['base_speed'], 180)
        self.assertEqual(p['f1_scale'], 10)
        self.assertEqual(p['f3_scale'], 10)
        self.assertEqual(p['f2_scale'], round(B._F2_GAIN * 0.1 * 100))
        self.assertEqual(p['aspiration'], 11)
        self.assertEqual(p['open_quotient'], 10)
        self.assertEqual(s['slot'], 0)
        self.assertEqual(s['install_as'], 'new-engine')
        self.assertNotEqual(s['engine_clsid'], E.ENGINE_CLSID)
        self.assertEqual(s['engine_clsid'], B.character_clsid('test'))          # stable per name
        # explicit raw params override the sliders
        cv2 = cv.copy(params={'f1_scale': -5, 'slot': 7, 'install_as': 'replace'})
        s2 = self.b.settings(cv2)
        self.assertEqual(s2['params']['f1_scale'], -5)
        self.assertEqual(s2['slot'], 7)
        self.assertEqual(s2['engine_clsid'], E.ENGINE_CLSID)
        self.assertIsNone(s2['mode_name'])

    def test_effects(self):
        for eff in B.EFFECTS:
            cv = C.CharacterVoice('E', 'truvoice', 'Adult Male #3', effect=eff)
            s = self.b.settings(cv)
            self.assertEqual(s['problems'], [], eff)
        s = self.b.settings(C.CharacterVoice('E', 'truvoice', 'Adult Male #3', effect='robot'))
        self.assertEqual(s['params']['intonation'], 0)
        self.assertTrue(self.b.settings(C.CharacterVoice('E', 'truvoice', 'Adult Male #3', effect='telephone'))['phone'])
        self.assertTrue(self.b.validate(C.CharacterVoice('E', 'truvoice', 'Adult Male #3', effect='reverb')))

    def test_whisper_settings(self):
        # round 4: the whisper effect asks for the engine's whisper patch; aspiration is then the whisper level
        for i, lab in enumerate(v['id'] for v in self.b.voices()):
            s = self.b.settings(C.CharacterVoice('W', 'truvoice', lab, effect='whisper'))
            self.assertTrue(s['whisper'], lab)
            self.assertEqual((s['params']['aspiration'], s['params']['voice_gain']), (B.WHISPER_ASPIRATION[i], 0))
            self.assertEqual((s['notes'], s['problems']), ([], []), lab)
            self.assertFalse(self.b.settings(C.CharacterVoice('N', 'truvoice', lab))['whisper'])
        # a head size far above 1 lowers the level, never below 1 (a whisper needs a level)
        s = self.b.settings(C.CharacterVoice('W', 'truvoice', 'Adult Male #3', effect='whisper', formant_shift=1.4),
                            extreme=True)
        self.assertEqual(s['params']['aspiration'], 1)
        s = self.b.settings(C.CharacterVoice('W', 'truvoice', 'Adult Male #3', effect='whisper',
                                             params={'aspiration': 0}))
        self.assertTrue(any('whisper level' in p for p in s['problems']), s['problems'])
        s = self.b.settings(C.CharacterVoice('W', 'truvoice', 'Adult Male #3', effect='whisper',
                                             params={'aspiration': 30, 'voice_gain': 3000}))
        self.assertTrue(any('whisper level (aspiration) 30' in n for n in s['notes']), s['notes'])
        self.assertTrue(any('stage whisper' in n for n in s['notes']), s['notes'])
        # voicing 0 without the effect is the old, vowel-less "whisper": say so
        s = self.b.settings(C.CharacterVoice('V', 'truvoice', 'Adult Male #3', params={'voice_gain': 0}))
        self.assertTrue(any('use the whisper effect' in n for n in s['notes']), s['notes'])

    def test_validation(self):
        bad = [
            C.CharacterVoice('X', 'truvoice', 'Adult Male #2', pitch_semitones=-3),             # 50 Hz base: below 50
            C.CharacterVoice('X', 'truvoice', 'Adult Male #1', speed=3.0),                      # 450 wpm
            C.CharacterVoice('X', 'truvoice', 'Adult Female #1', formant_shift=1.5),
            C.CharacterVoice('X', 'truvoice', 'Adult Male #1', params={'open_quotient': 20}),
            C.CharacterVoice('X', 'truvoice', 'Adult Male #1', params={'nonsense': 1}),
            C.CharacterVoice('X', 'truvoice', 'Adult Male #1', params={'fric_scale': 12000, 'f3_scale': 45}),
            C.CharacterVoice('X', 'truvoice', 'Adult Male #1', params={'slot': 12}),
            C.CharacterVoice('X', 'truvoice', 'Adult Male #1', params={'mode_name': 'Café'}),
            C.CharacterVoice('X', 'truvoice', 'Adult Male #9'),
        ]
        for cv in bad:
            self.assertTrue(C.validate(cv), cv)
        self.assertEqual(C.validate(C.CharacterVoice('Okay', 'truvoice', 'Adult Male #8', pitch_semitones=-5)), [])

    def test_presets_valid(self):
        pre = self.b.presets()
        self.assertGreaterEqual(len(pre), 6)
        for p in pre:
            self.assertEqual(self.b.validate(p['character']), [], p['id'])
        self.assertTrue(all(p['character'].voice == 'Adult Male #4' for p in self.b.presets('Adult Male #4')))

    def test_agent_settings_without_build(self):
        cv = C.CharacterVoice('Merlin Jr', 'truvoice', 'Adult Male #7', pitch_semitones=-2, speed=0.9)
        a = C.agent_settings(cv)
        # a one-mode engine (the default) holds the character in slot 0
        self.assertEqual(a['TTSModeID'], E.mode_guid(B.character_clsid('merlin jr'), 0))
        self.assertEqual(a['mode_name'], 'Merlin Jr (VoiceForge)')
        self.assertEqual(a['Pitch'], round(117 * 2 ** (-2 / 12)))
        self.assertEqual(a['Speed'], 135)
        self.assertEqual(a['tags'], '\\Pit=%d\\ \\Spd=135\\ ' % a['Pitch'])        # spaced, as the manual shows
        self.assertIn(a['TTSModeID'], a['vbscript'])
        al = C.agent_settings(cv.copy(params={'engine_modes': 'all'}))
        self.assertEqual(al['TTSModeID'], E.mode_guid(B.character_clsid('merlin jr'), 6))
        r = C.agent_settings(cv.copy(params={'install_as': 'replace'}))
        self.assertEqual(r['TTSModeID'], '{CA141FD0-AC7F-11D1-97A3-006008273006}')
        ph = C.agent_settings(cv.copy(effect='telephone'))
        self.assertEqual(ph['TTSModeID'], E.mode_guid(B.character_clsid('merlin jr'), 10))
        self.assertTrue(ph['mode_name'].endswith('(Phone Optimized)'))

    def test_engine_modes_settings(self):
        cv = C.CharacterVoice('Kiddo', 'truvoice', 'Adult Female #2', pitch_semitones=3)
        s = self.b.settings(cv)
        self.assertEqual((s['engine_modes'], s['engine_slot'], s['mode_count'], s['mode_index']), ('single', 0, 1, 0))
        self.assertEqual(s['slot'], 9)                    # the chosen slot is still reported
        self.assertEqual(s['female_from'], 0)             # slot 0 reports the base voice's gender
        s = self.b.settings(cv.copy(params={'engine_modes': 'all', 'slot': 3}))
        self.assertEqual((s['engine_slot'], s['mode_count'], s['female_from']), (3, 10, 8))
        s = self.b.settings(cv.copy(effect='telephone'))
        self.assertEqual((s['engine_slot'], s['mode_count'], s['mode_index']), (0, 11, 10))
        s = self.b.settings(cv.copy(params={'install_as': 'replace'}))
        self.assertEqual((s['engine_slot'], s['mode_count'], s['engine_modes']), (9, 10, None))
        self.assertTrue(self.b.validate(cv.copy(params={'engine_modes': 'some'})))
        # slot 0 ignores the consonant-noise settings: a note, not a problem
        s = self.b.settings(cv.copy(params={'fric_scale': 3000}))
        self.assertEqual(s['problems'], [])
        self.assertTrue(any('fric_scale' in n for n in s['notes']), s['notes'])
        s = self.b.settings(cv.copy(params={'fric_fmax': 3000, 'engine_modes': 'all'}))
        self.assertFalse(any('fric' in n for n in s['notes']), s['notes'])
        self.assertIn('engine_modes', [p['key'] for p in self.b.parameters('Adult Female #2')])

    def test_level_limits(self):
        # whisper, breathiness and hoarse stay within the measured per-voice limits
        for i, lab in enumerate(v['id'] for v in self.b.voices()):
            st = E.stock_params(i)
            w = self.b.settings(C.CharacterVoice('W', 'truvoice', lab, effect='whisper'))['params']
            self.assertEqual((w['aspiration'], w['voice_gain']), (B.WHISPER_ASPIRATION[i], 0), lab)
            for b in (0.5, 1.0):
                p = self.b.settings(C.CharacterVoice('B', 'truvoice', lab, breathiness=b))['params']
                self.assertLessEqual(p['aspiration'], max(st['aspiration'], B.BREATH_ASPIRATION_MAX[i]), lab)
                self.assertLessEqual(p['open_quotient'], max(st['open_quotient'], B.BREATH_MAX_OPEN_QUOTIENT[i]))
                self.assertGreaterEqual(p['open_quotient'], st['open_quotient'])
                h = self.b.settings(C.CharacterVoice('H', 'truvoice', lab, breathiness=b, effect='hoarse'))
                self.assertLessEqual(h['params']['aspiration'], max(st['aspiration'], B.BREATH_ASPIRATION_MAX[i]))
                self.assertLessEqual(h['params']['open_quotient'], B.HOARSE_MAX_OPEN_QUOTIENT, lab)
                self.assertEqual(h['params']['voice_gain'],
                                 round(st['voice_gain'] * 10 ** (-B.HOARSE_VOICE_TRIM_DB[i] / 20.0)), lab)
                self.assertEqual(h['notes'], [], lab)
            r = self.b.settings(C.CharacterVoice('R', 'truvoice', lab, effect='robot'))['params']
            self.assertLessEqual(r['voice_gain'], st['voice_gain'])
        # head size: a bypassed F5 stays bypassed, a scaled F5 never enters the zone below Nyquist that clips
        for lab, fs in (('Adult Male #2', 0.88), ('Adult Male #7', 0.9), ('Adult Female #1', 0.8)):
            p = self.b.settings(C.CharacterVoice('F', 'truvoice', lab, formant_shift=fs))['params']
            self.assertGreater(p['f5_hz'], E.F5_BYPASS_HZ, lab)
        for lab in ('Adult Male #1', 'Adult Male #3', 'Adult Male #8', 'Adult Female #2'):
            lo, hi = self.b._limits(self.b.voices()[[v['id'] for v in self.b.voices()].index(lab)]['slot'])['formant_shift']
            for fs in (lo, 0.9, 1.05, 1.1, hi):
                p = self.b.settings(C.CharacterVoice('F', 'truvoice', lab, formant_shift=fs))['params']
                self.assertFalse(B.F5_SAFE_MAX_HZ < p['f5_hz'] <= E.F5_BYPASS_HZ and p['b5_hz'] < 400, (lab, fs))
        s = self.b.settings(C.CharacterVoice('F', 'truvoice', 'Adult Male #1', params={'f5_hz': 5200}))
        self.assertTrue(any('Nyquist' in n for n in s['notes']), s['notes'])
        # a larger head lowers the noise limits
        w0 = self.b.settings(C.CharacterVoice('W', 'truvoice', 'Adult Male #1', effect='whisper'))['params']
        w1 = self.b.settings(C.CharacterVoice('W', 'truvoice', 'Adult Male #1', effect='whisper',
                                              formant_shift=1.15))['params']
        self.assertEqual(w0['aspiration'] - w1['aspiration'], round(B.FORMANT_NOISE_STEPS * 0.15))
        # raw values beyond the limits build, with a note
        s = self.b.settings(C.CharacterVoice('N', 'truvoice', 'Adult Female #1', params={'jitter': 9}))
        self.assertTrue(any('click' in n for n in s['notes']), s['notes'])
        s = self.b.settings(C.CharacterVoice('N', 'truvoice', 'Adult Male #3', params={'aspiration': 45}))
        self.assertTrue(any('clip' in n for n in s['notes']), s['notes'])


@unittest.skipUnless(HAVE_DLL, 'stock TruVoice tv_enua.dll 6.0.0.10 not available')
class BuildTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='vf_tv_backend_')
        cls.env = mock.patch.dict(os.environ, {'VOICEFORGE_INSTALL_STATE': os.path.join(cls.tmp, 'state')})
        cls.env.start()

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_make_dll_new_engine(self):
        b = B.TruVoiceBackend()
        cv = C.CharacterVoice('Captain Gruff', 'truvoice', 'Adult Male #2', pitch_semitones=3, formant_shift=0.92,
                              params={'jitter': 5})
        d, s = b.make_dll(cv)                         # default: a one-mode engine, the character in slot 0
        m = d.modes[0]
        self.assertEqual(d.mode_count, 1)
        self.assertEqual([x['name'] for x in d.listed_modes()], ['Captain Gruff (VoiceForge)'])
        self.assertEqual(m.name, 'Captain Gruff')
        self.assertEqual(m.speaker, 'Captain Gruff')
        self.assertEqual(d.suffix, B.NEW_ENGINE_SUFFIX)
        self.assertEqual(m.params['jitter'], 5)
        self.assertEqual(m.params['base_pitch'], round(50 * 2 ** 0.25))
        self.assertEqual(d.engine_clsid, B.character_clsid('Captain Gruff'))
        self.assertTrue(d.engine_key.startswith('VFTV_'))
        self.assertEqual(d.modes[1].params, E.stock_params(1))            # other slots untouched
        # all ten modes: the character in its slot, the other nine renamed per character
        d2, _ = b.make_dll(cv.copy(params={'jitter': 5, 'engine_modes': 'all'}))
        self.assertEqual(d2.mode_count, 10)
        self.assertEqual(d2.modes[1].name, 'Captain Gruff')
        self.assertEqual(d2.modes[0].params, E.stock_params(0))
        names = [x['name'] for x in d2.listed_modes()]
        self.assertEqual(names[3], 'Captain Gruff spare 3 - Adult Male #4 (VoiceForge)')
        self.assertEqual(len(set(names)), 10)
        self.assertEqual(d2.modes[3].speaker, 'Douglas')
        # the whisper effect: only the character's mode whispers
        d3, s3 = b.make_dll(C.CharacterVoice('Hush', 'truvoice', 'Adult Female #2', effect='whisper'))
        self.assertEqual([m.whisper for m in d3.modes], [True] + [False] * 9)
        self.assertEqual(d3.modes[0].params['aspiration'], B.WHISPER_ASPIRATION[9])
        self.assertFalse(any(m.whisper for m in d.modes))

    def test_build_and_install_plans(self):
        cv = C.CharacterVoice('Robo Bob', 'truvoice', 'Adult Male #1', effect='robot', pitch_semitones=-1)
        out = os.path.join(self.tmp, 'robo')
        built = C.build(cv, out)
        self.assertTrue(os.path.isfile(built['dll']))
        self.assertTrue(any(f.endswith('.vfchar') for f in built['files']))
        self.assertEqual(built['agent']['TTSModeID'], built['mode_guid'])
        d = E.TruVoiceDLL.load(built['dll'])
        self.assertEqual(d.mode(built['mode_guid']).name, 'Robo Bob')
        self.assertEqual(d.mode(0).params['intonation'], 0)
        plan = C.install_plan(cv, built)
        from voiceforge.tv import install as tvi
        self.assertIsInstance(plan, tvi.TruVoiceEnginePlan)
        self.assertEqual(plan.errors, [])
        self.assertEqual(plan.clsid, d.engine_clsid)
        ps1 = plan.write_script(os.path.join(self.tmp, 'add.ps1'))
        un = plan.write_uninstall_script(os.path.join(self.tmp, 'remove.ps1'))
        txt = _read(ps1)
        self.assertIn('#Requires -RunAsAdministrator', txt)
        self.assertIn('WOW6432Node', txt)
        self.assertIn(d.engine_clsid, txt)
        self.assertIn("'Voice\\TextToSpeech\\Engine' '%s'" % d.engine_key, txt)
        self.assertNotIn('Software\\L&H\\TruVoice', _read(un))   # never the shared tree
        # replace route: the stock CLSID is kept and the generic install machinery handles the plan
        cv2 = cv.copy(params={'install_as': 'replace'})
        built2 = C.build(cv2, os.path.join(self.tmp, 'robo2'))
        d2 = E.TruVoiceDLL.load(built2['dll'])
        self.assertEqual(d2.engine_clsid, E.ENGINE_CLSID)
        self.assertEqual(d2.modes[0].name, E.STOCK_MODES[0][0])
        plan2 = C.install_plan(cv2, built2)
        if tv.registered_dll():
            from voiceforge import install
            self.assertEqual(plan2.errors, [])
            self.assertEqual([s.action for s in plan2.steps], ['backup', 'copy', 'write-manifest'])
            p = install.write_install_script(plan2, os.path.join(self.tmp, 'replace.ps1'))
            self.assertIn('Assert-Sha256', _read(p))
            rev = install.reverse_plan(plan2)
            self.assertEqual(rev.steps[0].action, 'restore')
            p2 = tvi.write_install_script(plan2, os.path.join(self.tmp, 'replace_tv.ps1'))
            u2 = tvi.write_uninstall_script(plan2, os.path.join(self.tmp, 'restore_tv.ps1'))
            self.assertIn('# Replace the L&H TruVoice engine (tv_enua.dll)', _read(p2))
            self.assertIn('Restore the original L&H TruVoice engine', _read(u2))
            with open(p2, 'rb') as f:
                raw = f.read()
            self.assertEqual(raw.count(b'\r\n'), raw.count(b'\n'))          # CRLF throughout
            self.assertEqual(tvi.plan_restore().kind, 'lh-restore')
        # a new-engine DLL can not replace the stock engine
        self.assertTrue(tvi.plan_replace(built['dll']).errors)

    def _tts_line(self, text):
        return [l for l in text.splitlines() if 'Character.TTSModeID' in l]

    def test_plan_names_the_character_mode(self):
        # regression: the plan used to print slot 0's GUID for every character
        from voiceforge.tv import install as tvi
        wiz = next(p['character'] for p in B.BACKEND.presets() if p['id'] == 'truvoice/wizard')
        self.assertEqual(wiz.voice, 'Adult Male #4')
        for modes, idx, count in (('all', 3, 10), ('single', 0, 1)):
            cv = wiz.copy(name='Review Wizard %s' % modes, params=dict(wiz.params, engine_modes=modes))
            built = C.build(cv, os.path.join(self.tmp, 'wiz_' + modes))
            self.assertEqual(built['mode_guid'], E.mode_guid(B.character_clsid(cv.name), idx))
            self.assertEqual(built['mode_count'], count)
            plan = C.install_plan(cv, built)
            self.assertEqual(plan.mode_guid, built['mode_guid'])
            self.assertEqual(len(plan.modes), count)
            lines = self._tts_line(plan.describe())
            self.assertEqual(len(lines), 1)
            self.assertIn(built['mode_guid'], lines[0])
            for script in (plan.write_script(os.path.join(self.tmp, 'w_%s.ps1' % modes)),
                           plan.write_uninstall_script(os.path.join(self.tmp, 'w_%s_rm.ps1' % modes))):
                ls = self._tts_line(_read(script))
                self.assertEqual(len(ls), 1, script)
                self.assertIn(built['mode_guid'], ls[0])
            self.assertIn('MS Agent TTSModeID: ' + built['mode_guid'], _read(os.path.join(self.tmp, 'w_%s.ps1' % modes)))
            self.assertEqual(built['agent']['TTSModeID'], built['mode_guid'])
        # without the hint the plan finds the one changed mode itself, and a wrong GUID is an error
        p2 = tvi.plan_add_engine(built['dll'])
        self.assertEqual(p2.mode_guid, built['mode_guid'])
        p3 = tvi.plan_add_engine(built['dll'], mode_guid=E.mode_guid(B.character_clsid('x'), 0))
        self.assertTrue(p3.errors)

    def test_generic_apply_stops_before_changing_anything(self):
        # a new-engine plan needs registry entries that only its script writes: the generic executor must
        # refuse it at the first step, before the DLL is copied or the install is recorded
        from voiceforge import install
        from voiceforge.tv import install as tvi
        cv = C.CharacterVoice('Guard Test', 'truvoice', 'Adult Male #3', pitch_semitones=1)
        built = C.build(cv, os.path.join(self.tmp, 'guard'))
        target = os.path.join(self.tmp, 'engines')
        plan = tvi.plan_add_engine(built['dll'], target_dir=target, mode_guid=built['mode_guid'])
        self.assertEqual(plan.errors, [])
        self.assertTrue(plan.ok)
        self.assertEqual(plan.steps[0].action, tvi.CHECK_STEP)
        self.assertEqual([s.action for s in plan.steps].count(tvi.REGISTRY_STEP), 4)
        dirty = []
        with self.assertRaises(install.InstallError):
            install._execute(plan, lambda: dirty.append(1))
        self.assertFalse(os.path.exists(target))
        self.assertFalse(any(os.path.exists(s.dst) for s in plan.steps if s.action == 'write-manifest'))
        self.assertEqual(dirty, [])
        with self.assertRaises(install.InstallError):        # refused (own scripts, or not elevated)
            install.apply(plan, confirm=True)
        self.assertFalse(os.path.exists(target))
        # the generic writer either hands the plan to its own writer or refuses it; never a files-only script
        try:
            g = _read(install.write_install_script(plan, os.path.join(self.tmp, 'generic.ps1')))
        except (install.InstallError, KeyError):
            g = None
        if g is not None:
            self.assertIn('Set-Value', g)
        txt = _read(plan.write_script(os.path.join(self.tmp, 'guard.ps1')))
        self.assertLess(txt.index('registry check passed'), txt.index('Copy-Item'))
        self.assertLess(txt.index('Copy-Item'), txt.index("\nSet-Value '"))

    def test_replace_plan_checks(self):
        from voiceforge.tv import install as tvi
        d = E.TruVoiceDLL.load(tv.stock_dll())
        d.set_mode_count(1)
        p = d.save(os.path.join(self.tmp, 'one_mode_stock_clsid.dll'))
        self.assertTrue(any('lists only 1' in e for e in tvi.plan_replace(p).errors))
        cv = C.CharacterVoice('Breathy Pete', 'truvoice', 'Adult Male #1', breathiness=0.8,
                              params={'install_as': 'replace'})
        built = C.build(cv, os.path.join(self.tmp, 'breathy'))
        self.assertTrue(any('first 0.1-0.2 s' in n for n in built['notes']), built['notes'])
        if tv.registered_dll():
            plan = C.install_plan(cv, built)
            self.assertTrue(any('slot 0' in w and 'start' in w for w in plan.warnings), plan.warnings)

    def test_powershell_scripts_parse(self):
        if os.name != 'nt' or not shutil.which('powershell'):
            self.skipTest('needs Windows PowerShell')
        cv = C.CharacterVoice('Parse Check', 'truvoice', 'Adult Female #2', pitch_semitones=2)
        built = C.build(cv, os.path.join(self.tmp, 'parse'))
        plan = C.install_plan(cv, built)
        files = [plan.write_script(os.path.join(self.tmp, 'p_add.ps1')),
                 plan.write_uninstall_script(os.path.join(self.tmp, 'p_rm.ps1'))]
        for f in files:                      # parse only; the scripts are never executed
            cmd = ("$t=$null;$e=$null;[void][System.Management.Automation.Language.Parser]::ParseFile('%s',[ref]$t,[ref]$e);"
                   "$e.Count" % f.replace("'", "''"))
            r = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', cmd], capture_output=True,
                               text=True, timeout=120)
            self.assertEqual(r.stdout.strip(), '0', r.stdout + r.stderr)

    @unittest.skipUnless(_can_render(), 'needs sapi4render + TruVoice (and not VOICEFORGE_FAST)')
    def test_preview_sounds_like_the_built_dll(self):
        from voiceforge.tv.render import render
        cv = C.CharacterVoice('Preview Pal', 'truvoice', 'Adult Female #1', pitch_semitones=2, speed=1.1,
                              breathiness=0.4)
        pcm, rate = C.preview(cv, 'Hello there, nice to meet you.')
        self.assertEqual(rate, 11025)
        self.assertGreater(len(pcm), rate)
        built = C.build(cv, os.path.join(self.tmp, 'pal'))
        a = built['agent']
        pcm2, _ = render('Hello there, nice to meet you.', mode=built['mode_guid'], dll=built['dll'],
                         pitch=a['Pitch'], speed=a['Speed'])
        self.assertTrue(np.array_equal(pcm, pcm2))
        stock, _ = render('Hello there, nice to meet you.', mode=8)
        self.assertFalse(len(stock) == len(pcm) and np.array_equal(stock, pcm))

    @unittest.skipUnless(_can_render(), 'needs sapi4render + TruVoice (and not VOICEFORGE_FAST)')
    def test_presets_render(self):
        b = B.TruVoiceBackend()
        for p in b.presets():
            pcm, rate = b.preview(p['character'], 'Testing one two three.')
            self.assertGreater(len(pcm), rate // 2, p['id'])
            self.assertLess(np.mean(np.abs(pcm.astype(np.int32)) >= 32767), 0.01, p['id'])

    @unittest.skipUnless(_can_render(), 'needs sapi4render + TruVoice (and not VOICEFORGE_FAST)')
    def test_noise_effects_do_not_clip_on_any_voice(self):
        # regression: whisper / hoarse / full breathiness clipped on several voices (up to 2 % of the samples)
        b = B.TruVoiceBackend()
        bad = []
        for lab in (v['id'] for v in b.voices()):
            for eff, br in (('whisper', 0.0), ('hoarse', 0.0), ('hoarse', 1.0), (None, 1.0), ('robot', 0.0)):
                cv = C.CharacterVoice('Level', 'truvoice', lab, effect=eff, breathiness=br)
                rep = b.level_report(cv)
                if not rep['ok']:
                    bad.append('%s %s/%g: %d clipped, peak %.1f dB' % (lab, eff, br, rep['clipped'], rep['peak_db']))
        self.assertEqual(bad, [])

    @unittest.skipUnless(_can_render(), 'needs sapi4render + TruVoice (and not VOICEFORGE_FAST)')
    def test_whisper_preview_keeps_the_vowels(self):
        # regression (round 4): the whisper effect lost the vowels (about 34 dB under the plain voice, only the
        # consonants left); now the vowels keep their level as noise, louder than or level with the consonants
        from tests.test_tv_render import frame_stats, vowel_frames
        text = 'Hello, my name is Peter. I am a text to speech voice.'
        bad = []
        for lab in ('Adult Male #1', 'Adult Male #3', 'Adult Female #2'):
            plain, r = C.preview(C.CharacterVoice('Plain', 'truvoice', lab), text)
            wh, _ = C.preview(C.CharacterVoice('Hush', 'truvoice', lab, effect='whisper'), text)
            plain, wh = plain.astype(np.float64), wh.astype(np.float64)
            vowel = vowel_frames(plain, r)
            _, e0, _ = frame_stats(plain, r)
            _, e1, p1 = frame_stats(wh, r)
            n = min(len(e0), len(e1))
            v = vowel[:n]
            cons = ~v & (e0[:n] > e0[:n].max() - 35) & (e0[:n] > e0[:n].max() - 50)
            level = np.median(e1[:n][v] - e0[:n][v])
            balance = np.median(e1[:n][v]) - np.median(e1[:n][cons])
            if level < -10 or balance < -3 or np.median(p1[:n][v]) > 0.45 or np.abs(wh).max() >= 32767:
                bad.append('%s: vowels %.1f dB vs plain, %.1f dB vs consonants, periodicity %.2f, peak %d'
                           % (lab, level, balance, np.median(p1[:n][v]), np.abs(wh).max()))
        self.assertEqual(bad, [])

    @unittest.skipUnless(_can_render(), 'needs sapi4render + TruVoice (and not VOICEFORGE_FAST)')
    def test_head_size_does_not_clip(self):
        # regression: Male #2 / #7 at head size 0.88 moved F5 to ~5250 Hz and clipped ~1000 samples
        b = B.TruVoiceBackend()
        bad = []
        for v in b.voices():
            lo, hi = b._limits(v['slot'])['formant_shift']
            for fs in (lo, 0.88, hi):
                if not lo <= fs <= hi:
                    continue
                rep = b.level_report(C.CharacterVoice('Head', 'truvoice', v['id'], formant_shift=fs),
                                     B.CALIBRATION_TEXTS[:3])
                if not rep['ok']:
                    bad.append('%s head %.2f: %d clipped' % (v['id'], fs, rep['clipped']))
        self.assertEqual(bad, [])

    @unittest.skipUnless(_can_render(), 'needs sapi4render + TruVoice (and not VOICEFORGE_FAST)')
    def test_one_mode_engine_lists_only_the_character(self):
        from voiceforge.tv.render import list_modes
        cv = C.CharacterVoice('Solo Sue', 'truvoice', 'Adult Female #2', pitch_semitones=2)
        built = C.build(cv, os.path.join(self.tmp, 'solo'))
        modes = list_modes(built['dll'])
        self.assertEqual([m['name'] for m in modes], ['Solo Sue (VoiceForge)'])
        self.assertEqual(modes[0]['guid'], built['mode_guid'])
        self.assertEqual(modes[0].get('wGender'), 1)                    # GENDER_FEMALE, like the base voice
        tel = C.build(cv.copy(name='Solo Tel', effect='telephone'), os.path.join(self.tmp, 'solo_tel'))
        tm = list_modes(tel['dll'])
        self.assertEqual(len(tm), 11)
        self.assertEqual(tm[10]['guid'], tel['mode_guid'])
        self.assertEqual(tm[10]['name'], 'Solo Tel (Phone Optimized)')


if __name__ == '__main__':
    unittest.main()
