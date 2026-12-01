"""Tests for voiceforge.limits (extreme values mode, ARCHITECTURE.md section 16) and its use in the validators
(ms.transform, ms.presets, tv.engine, tv.backend, lh.transform, character), the install refusal of crash-tier
values (install.*, confirm_crash=2) and the GUI support (ParamSlider, View > Extreme values).

The registry tests run everywhere. Tests that need the voice pack, the TruVoice DLL or a display skip when
they are missing. Engine renders (one subprocess each; a crash only fails that render) are skipped with
VOICEFORGE_FAST=1. Install plans are only planned and written as scripts into temporary folders (the
install state folder is redirected), never run.
"""
import json
import os
import shutil
import tempfile
import tkinter as tk
import unittest
from unittest import mock

from voiceforge import character as C
from voiceforge import install, limits, paths
from voiceforge.errors import EngineError, InstallError, ValidationError
from voiceforge.ms import presets as MP
from voiceforge.ms import transform as T

FAST = os.environ.get('VOICEFORGE_FAST') == '1'


def _have_tv() -> bool:
    try:
        from voiceforge import tv
        return bool(tv.stock_dll())
    except Exception:
        return False


def _have_ms() -> bool:
    try:
        return os.path.isfile(paths.stock_ms_voice('sam'))
    except (KeyError, FileNotFoundError, OSError):
        return False


def _have_lh() -> bool:
    try:
        d = paths.lh_voice_dlls()
        return bool(d.get('eng', {}).get('male'))
    except Exception:
        return False


def _can_render() -> bool:
    if FAST or os.name != 'nt':
        return False
    from voiceforge.engines import sapi4
    return bool(sapi4.exe_path())


class SwitchCase(unittest.TestCase):
    """Every test starts and ends with extreme mode off."""

    def setUp(self):
        limits.set_extreme(False)

    def tearDown(self):
        limits.set_extreme(False)


# =============================================================================================
# the registry
# =============================================================================================
class RegistryTest(SwitchCase):
    def test_range_order_is_enforced(self):
        limits.Range(1, 2, 0, 3, -1, 4)
        with self.assertRaises(ValueError):
            limits.Range(1, 2, 0, 3, 0.5, 4)            # ext_lo above lo
        with self.assertRaises(ValueError):
            limits.Range(1, 5, 0, 3, -1, 4)             # rec_hi above hi
        with self.assertRaises(ValueError):
            limits.Band(0, 1, 'extreme', 'x')            # bands are only unstable or crash

    def test_every_limit_is_documented(self):
        self.assertGreaterEqual(len(limits.keys()), 40)
        for lim in limits.limits():
            with self.subTest(key=lim.key):
                self.assertTrue(lim.help.strip() and '\n' not in lim.help, 'one-line help')
                self.assertTrue(lim.label and lim.evidence)
                self.assertIn(lim.engine, ('ms', 'truvoice', 'tts3000', 'character', 'fx'))
        json.dumps(limits.describe())                    # JSON-able for the CLI and the manual
        self.assertEqual(set(limits.describe()['tiers']), set(limits.TIERS))

    def test_normal_ranges_match_the_modules(self):
        """The 'normal' range of every limit equals what the modules enforced before round 3."""
        for k, (lo, hi, rlo, rhi) in T.RANGES.items():
            r = limits.get('ms', k).range
            self.assertEqual((r.lo, r.hi, r.rec_lo, r.rec_hi), (lo, hi, rlo, rhi), k)
        self.assertEqual(limits.get('ms.age').range.lo, T.AGE_RANGE[0])
        self.assertEqual(limits.get('ms.age').range.hi, T.AGE_RANGE[1])
        self.assertEqual((limits.get('ms.effect_gain_db').range.lo, limits.get('ms.effect_gain_db').range.hi),
                         T.GAIN_DB_RANGE)
        from voiceforge.tv import engine as E
        for p in E.PARAMS:
            r = limits.get('truvoice', p.key).range
            self.assertEqual((r.lo, r.hi), (p.lo, p.hi), p.key)
            self.assertTrue(limits.get('truvoice', p.key).integer)
        for k, (lo, hi) in C.RANGES.items():
            r = limits.get('character', k).range
            self.assertEqual((r.lo, r.hi), (lo, hi), k)
        from voiceforge.lh import transform as LT
        r = limits.get('tts3000.gain_db').range
        self.assertEqual((r.lo, r.hi), LT.GAIN_DB_RANGE)
        self.assertEqual(limits.get('tts3000.pitch_semitones').range.hi, LT.PITCH_SEMITONES_LIMIT)

    def test_stock_values_are_ok(self):
        """Every stock TruVoice speaker value is recommended; no normal preset needs extreme mode."""
        from voiceforge.tv import engine as E
        for slot in range(10):
            for k, v in E.stock_params(slot).items():
                self.assertEqual(limits.tier('truvoice.' + k, v), 'ok', (slot, k, v))
            self.assertEqual(limits.crash_findings('truvoice', E.stock_params(slot)), [], slot)
        for name in MP.PRESETS:
            self.assertFalse(T.design_uses_extreme(MP.get(name)), name)
            self.assertFalse(T.design_to_dict(MP.get(name))['extreme'], name)

    def test_tiers(self):
        self.assertEqual(limits.tier('ms.pitch_scale', 1.0), 'ok')
        self.assertEqual(limits.tier('ms.pitch_scale', 3.0), 'outside-recommended')
        self.assertEqual(limits.tier('ms.pitch_scale', 6.0), 'extreme')
        self.assertEqual(limits.tier('ms.pitch_scale', 0.2), 'unstable')          # periods >= 1024 samples
        self.assertEqual(limits.tier('truvoice.base_speed', 47), 'extreme')
        self.assertEqual(limits.tier('truvoice.base_speed', 40), 'crash')
        self.assertEqual(limits.tier('truvoice.f3_scale', 70), 'crash')
        self.assertEqual(limits.tier('ms.reverb_preset', 8), 'crash')
        self.assertEqual(limits.tier('ms.unit_count', 40000), 'crash')
        self.assertEqual(limits.tier('ms.unvoiced_length', 22050), 'crash')
        self.assertEqual(limits.tier('ms.period', 1500), 'unstable')
        self.assertEqual(limits.tier('tts3000.speaker_pitch', -112), 'crash')
        self.assertEqual(limits.tier('ms.pitch_scale', float('nan')), 'extreme')    # never 'ok'
        self.assertEqual(limits.worst(['ok', 'crash', 'extreme']), 'crash')
        self.assertEqual(limits.worst([]), 'ok')
        with self.assertRaises(ValueError):
            limits.rank('bogus')
        with self.assertRaises(KeyError):
            limits.get('ms.nope')

    def test_bounds_follow_the_switch(self):
        self.assertEqual(limits.bounds('truvoice.base_speed'), (50, 250))
        self.assertEqual(limits.bounds('truvoice.base_speed', extreme=True), (46, 1000))
        self.assertFalse(limits.allowed('ms.formant_shift', 2.2))
        self.assertTrue(limits.allowed('ms.formant_shift', 2.2, extreme=True))
        self.assertFalse(limits.allowed('ms.age', 7.5, extreme=True))             # whole numbers only
        with limits.extreme_mode(True):
            self.assertTrue(limits.extreme())
            self.assertEqual(limits.bounds('truvoice.base_speed'), (46, 1000))
        self.assertFalse(limits.extreme())
        msg = limits.get('ms.formant_shift').problem(2.2)
        self.assertIn('extreme mode allows', msg)
        self.assertIsNone(limits.get('ms.formant_shift').problem(2.2, extreme=True))

    def test_f3_gap_rule_and_assess(self):
        f = limits.assess('truvoice', {'f3_scale': 45, 'fric_scale': 6000})
        self.assertEqual(f[0].key, 'truvoice.f3_gap')
        self.assertEqual(f[0].tier, 'crash')
        self.assertFalse(f[0].allowed)                   # refused with extreme mode off
        self.assertIn('(assumed)', f[0].message)         # no F2 given: the lowest stock F2 (-25 %) is assumed
        self.assertTrue(limits.assess('truvoice', {'f3_scale': 45, 'fric_scale': 6000}, extreme=True)[0].allowed)
        self.assertEqual(limits.tier('truvoice.f3_scale', 45, {'fric_scale': 6000}), 'crash')
        self.assertEqual(limits.tier('truvoice.f3_scale', 43, {'fric_scale': 400, 'f2_scale': 0}),
                         'outside-recommended')
        for safe in ({'f3_scale': 0, 'fric_scale': 32767}, {'f3_scale': 45, 'fric_scale': -12000},
                     {'f3_scale': 0, 'fric_scale': 10000}, {'f3_scale': 45, 'f2_scale': -40, 'fric_scale': 0}):
            self.assertEqual(limits.crash_findings('truvoice', safe), [], safe)
        self.assertEqual(limits.problems('truvoice', {'base_speed': 47}), ['base_speed = 47 is outside 50..250 '
                                                                          'words/min (extreme mode allows 46..1000)'])
        self.assertEqual(limits.problems('truvoice', {'base_speed': 47}, extreme=True), [])
        self.assertTrue(limits.uses_extreme('truvoice', {'base_speed': 47}))
        self.assertFalse(limits.uses_extreme('truvoice', {'base_speed': 200}))

    def test_crash_confirmation(self):
        self.assertFalse(limits.confirm_crash_ok(1))
        self.assertFalse(limits.confirm_crash_ok(True))
        self.assertTrue(limits.confirm_crash_ok(2))
        found = limits.crash_findings('truvoice', {'base_speed': 40})
        self.assertEqual(len(limits.require_crash_confirmation(found, 0)), 1)
        self.assertEqual(limits.require_crash_confirmation(found, 2), [])
        self.assertEqual(limits.require_crash_confirmation([], 0), [])

    def test_badges_and_slider(self):
        self.assertIsNone(limits.badge('ms.pitch_scale', 3.0))                    # normal mode: no badge
        self.assertEqual(limits.badge('ms.pitch_scale', 3.0, extreme=True), 'EXTREME')
        self.assertEqual(limits.badge('ms.pitch_scale', 6.0), 'EXTREME')
        self.assertEqual(limits.badge('ms.pitch_scale', 0.2), 'UNSTABLE')
        self.assertEqual(limits.badge('truvoice.f3_scale', 70), 'CRASH')
        s = limits.slider('truvoice.base_speed')
        self.assertEqual((s['min'], s['max'], s['ext_min'], s['ext_max']), (50, 250, 46, 1000))
        self.assertEqual(limits.slider('truvoice.base_speed', extreme=True)['min'], 46)

    def test_switch_listeners_and_state_file(self):
        seen = []
        limits.subscribe(seen.append)
        try:
            limits.set_extreme(True)
            limits.set_extreme(True)                     # no change, no call
            limits.set_extreme(False)
        finally:
            limits.unsubscribe(seen.append)
        self.assertEqual(seen, [True, False])
        tmp = tempfile.mkdtemp(prefix='vf_limits_')
        try:
            p = os.path.join(tmp, 'sub', 'extreme_mode.json')
            limits.set_extreme(True)
            self.assertEqual(limits.save_state(p), p)
            limits.set_extreme(False)
            self.assertTrue(limits.load_state(p))
            with open(p, 'w') as f:
                f.write('{broken')
            self.assertFalse(limits.load_state(p))      # a damaged file means off
            self.assertFalse(limits.load_state(os.path.join(tmp, 'missing.json')))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_register_more(self):
        lim = limits.Limit('fx.test_depth', 'Depth', '%', 'Test parameter.', limits.Range(0, 50, 0, 100, -10, 400))
        limits.register(lim)
        try:
            with self.assertRaises(ValueError):
                limits.register(lim)
            self.assertEqual(limits.tier('fx.test_depth', 300), 'extreme')
            self.assertIn('fx', limits.engines())
        finally:
            limits._LIMITS.pop('fx.test_depth', None)


# =============================================================================================
# TruVoice crash model (fix-extreme): the F3-F2 gap of the frication amplitude table, F1, speed
# =============================================================================================
#: first crashing F3 scale per stock slot (stock F2 etc.), measured on the 36-paragraph sweep corpus
TV_F3_ONSET = (57, 58, 59, 55, 55, 56, 58, 56, 60, 60)
#: the checker's repro sentence (crashed Adult Male #4 at F3 +58 %, and F1 +990 %)
REPRO = 'Please leave the keys with Lisa and Steve at the cafe by the sea.'


class TVCrashModelTest(SwitchCase):
    """Regressions for the E1 checker findings: every measured crash is crash tier, the normal ranges stay safe."""

    def stock(self, slot, **changes):
        from voiceforge.tv import engine as E
        p = dict(E.stock_params(slot))
        p.update(changes)
        if slot == 0:
            p.pop('fric_scale')                          # the engine ignores it in slot 0
        return p

    def crash(self, vals):
        return [f.key for f in limits.crash_findings('truvoice', vals)]

    def test_f3_onsets_per_slot_are_crash_tier(self):
        """Each slot's measured first crashing F3 (55..60) is crash tier with a margin; the normal +45 % is not."""
        for slot, onset in enumerate(TV_F3_ONSET):
            self.assertIn('truvoice.f3_gap', self.crash(self.stock(slot, f3_scale=onset)), slot)
            p = self.stock(slot)
            self.assertEqual(limits.tier('truvoice.f3_scale', onset, p), 'crash', slot)
            top = limits.tv_f3_max(p['f2_scale'])
            self.assertLessEqual(top, onset - 4, slot)                       # a safety margin below the crash
            self.assertGreaterEqual(top, 45, slot)                           # the normal range stays allowed
            self.assertEqual(self.crash(self.stock(slot, f3_scale=45)), [], slot)
        # the checker's finding: +58 on Adult Male #4 was 'extreme' (Band(61, inf)); now it is crash tier
        self.assertEqual(limits.tier('truvoice.f3_scale', 58, self.stock(3)), 'crash')
        self.assertEqual(limits.tier('truvoice.f3_scale', 58), 'crash')       # no context: lowest stock F2
        self.assertEqual(limits.badge('truvoice.f3_scale', 58), 'CRASH')

    def test_measured_combination_crashes(self):
        """Renders that crashed (fix-extreme sweep) are crash tier; the old 1.45 product rule allowed some of them."""
        for vals in ({'f2_scale': 0, 'f3_scale': 22, 'fric_scale': 6000},       # product 1.44
                     {'f2_scale': -40, 'f3_scale': 11, 'fric_scale': 10000},    # product 1.45, all normal values
                     {'f2_scale': 0, 'f3_scale': 40, 'fric_scale': 2000},
                     {'f2_scale': 0, 'f3_scale': 60, 'fric_scale': -12000},
                     self.stock(8, f2_scale=-150), self.stock(9, f2_scale=-150), self.stock(2, f2_scale=-150)):
            self.assertIn('truvoice.f3_gap', self.crash(vals), vals)
            self.assertTrue(limits.uses_extreme('truvoice', vals), vals)      # normal mode refuses them
        # rendered on every test text
        for vals in (self.stock(1, f2_scale=-150), self.stock(3, f2_scale=-150),
                     {'f2_scale': 0, 'f3_scale': 21 - limits.TV_GAP_MARGIN, 'fric_scale': 6000},
                     {'f2_scale': 0, 'f3_scale': 0, 'fric_scale': -32768}):
            self.assertEqual(self.crash(vals), [], vals)
        # F4 never crashes: it only feeds clamped lookups
        self.assertEqual(self.crash(self.stock(1, f3_scale=-99, f4_scale=80)), [])

    def test_gap_index_matches_traced_crash(self):
        """The model's gap index for the checker's crash: F2 code 36, F3 code 180 at Male #4 (+58 %) gives 118."""
        self.assertGreaterEqual(limits.tv_gap_index(-25, 58), limits.TV_GAP_TABLE)
        self.assertLess(limits.tv_gap_index(-25, 45), limits.TV_GAP_TABLE - limits.TV_GAP_MARGIN)
        self.assertEqual(limits._tv_scaled(180, 58), 284)                      # engine arithmetic (truncation)
        self.assertEqual(limits._tv_scaled(36, -25), 27)
        self.assertEqual(limits._tv_scaled(255, -150), -127)

    def test_f1_band(self):
        """F1 990/1000 crashed (checker); from +653 % the largest F1 code can reach the next table."""
        self.assertEqual(limits.tier('truvoice.f1_scale', 990), 'crash')
        self.assertEqual(limits.tier('truvoice.f1_scale', 1000), 'crash')
        self.assertEqual(limits.tier('truvoice.f1_scale', limits.TV_F1_CRASH), 'crash')
        self.assertEqual(limits.tier('truvoice.f1_scale', limits.TV_F1_CRASH - 1), 'extreme')
        self.assertEqual(limits._tv_scaled(255, limits.TV_F1_CRASH) >> 3, 240)
        self.assertEqual(limits._tv_scaled(255, limits.TV_F1_CRASH - 1) >> 3, 239)
        self.assertTrue(limits.allowed('truvoice.f1_scale', 990, extreme=True))   # preview / export only

    def test_speed_band(self):
        """Above 250 words/min TruVoice crashes on words ending in b/d/g + s (254..1000 in bands)."""
        for v in (251, 254, 280, 622, 1000):
            self.assertEqual(limits.tier('truvoice.base_speed', v), 'crash', v)
        self.assertEqual(limits.tier('truvoice.base_speed', 250), 'outside-recommended')
        self.assertEqual(limits.tier('truvoice.base_speed', 46), 'extreme')
        self.assertEqual(limits.tier('truvoice.base_speed', 45), 'crash')

    def test_backend_tier_context(self):
        """With the backend's tier_context a slider badge agrees with settings()['crash'] for that base voice."""
        from voiceforge.tv import backend as B
        b = B.TruVoiceBackend()
        cv = C.CharacterVoice('Wanda52', 'truvoice', 'Adult Female #1', params={'f3_scale': 52, 'engine_modes': 'all'})
        ctx = b.tier_context(cv)
        self.assertEqual(ctx['f2_scale'], 36)                            # the stock F2 of Female #1
        self.assertNotEqual(limits.tier('truvoice.f3_scale', 52, ctx), 'crash')
        self.assertEqual(b.settings(cv, extreme=True)['crash'], [])
        self.assertEqual(limits.tier('truvoice.f3_scale', 52), 'crash')   # no context: the lowest stock F2
        cv60 = cv.copy(params={'f3_scale': 60, 'engine_modes': 'all'})
        self.assertEqual(limits.tier('truvoice.f3_scale', 60, b.tier_context(cv60)), 'crash')
        self.assertTrue(b.settings(cv60, extreme=True)['crash'])
        self.assertNotIn('fric_scale', b.tier_context(cv.copy(params={'engine_modes': 'single'})))

    def test_rule_defaults(self):
        r = next(x for x in limits.rules('truvoice') if x.key == 'truvoice.f3_gap')
        self.assertIsNone(limits.Rule('t.x', ('a', 'b'), 'crash', lambda v: True, 'why').inputs({'a': 1}))
        self.assertEqual(r.inputs({'f3_scale': 50}), {'f2_scale': -25.0, 'f3_scale': 50.0, 'fric_scale': 0.0})
        self.assertEqual(r.assumed({'f3_scale': 50, 'fric_scale': None}), ['f2_scale', 'fric_scale'])
        # a rule only reports through assess() when one of its parameters is given
        self.assertEqual(limits.assess('truvoice', {'base_pitch': 100}), [])
        self.assertIn('f3_gap', json.dumps(limits.describe('truvoice')['rules']))



# =============================================================================================
# Microsoft voices: transform and presets
# =============================================================================================
class MSDesignTest(SwitchCase):
    def errors(self, msgs):
        return [m for m in msgs if m.startswith('error')]

    def test_validate_normal_vs_extreme(self):
        d = T.VoiceDesign(formant_shift=2.2, speed_scale=3.8, loudness_db=30.0, age=500)
        e = self.errors(T.validate_design(d))
        self.assertEqual(len(e), 4, e)
        self.assertIn('extreme mode allows', e[0])
        m = T.validate_design(d, extreme=True)
        self.assertEqual(self.errors(m), [])
        self.assertTrue(any('extreme value' in x for x in m), m)
        with limits.extreme_mode(True):
            self.assertEqual(self.errors(T.validate_design(d)), [])
        self.assertTrue(self.errors(T.validate_design(T.VoiceDesign(formant_shift=3.5), extreme=True)))
        # unchanged messages with extreme mode off
        self.assertIn('error: formant_shift = 2 is outside [0.6, 1.6]', self.errors(T.validate_design(
            T.VoiceDesign(formant_shift=2.0)))[0])

    def test_design_records_extreme(self):
        d = T.VoiceDesign(pitch_scale=6.0)
        self.assertTrue(T.design_uses_extreme(d))
        dd = T.design_to_dict(d)
        self.assertTrue(dd['extreme'])
        back = T.design_from_dict(dd)
        self.assertTrue(back.extreme)
        self.assertEqual(self.errors(T.validate_design(back)), [])               # the record opts in
        self.assertFalse(T.design_to_dict(T.VoiceDesign(pitch_scale=1.5))['extreme'])
        self.assertTrue(T.design_uses_extreme(T.VoiceDesign(duration_scale_by_class={'vowel': 6.0})))
        self.assertTrue(T.design_uses_extreme(T.VoiceDesign(variants=[{'name': 'x', 'effects': ['gain:50']}])))

    def test_design_records_extreme_filters(self):
        """A variant FIR / taps filter past the normal +60 dB peak needs extreme mode (checker finding)."""
        fir = {'kind': 'fir', 'coefs': [3000.0]}                                 # one tap, +69.5 dB
        d = T.VoiceDesign(variants=[{'name': 'Loud', 'effects': [fir]}])
        self.assertTrue(T.design_uses_extreme(d))
        self.assertTrue(T.design_to_dict(d)['extreme'])
        self.assertTrue(self.errors(T.validate_design(d, extreme=False)))
        self.assertEqual(self.errors(T.validate_design(T.design_from_dict(T.design_to_dict(d)))), [])
        # two gains inside the normal +-40 dB that convolve to +80 dB
        self.assertTrue(T.design_uses_extreme(T.VoiceDesign(variants=[{'name': 'x', 'effects': ['gain:40', 'gain:40']}])))
        self.assertFalse(T.design_uses_extreme(T.VoiceDesign(variants=[{'name': 'x', 'effects': ['gain:30', 'telephone']}])))
        self.assertFalse(T.design_uses_extreme(T.VoiceDesign(variants=[{'name': 'x', 'effects': [{'kind': 'fir', 'coefs': [0.5, 0.5]}]}])))
        # invalid in every mode (+130 dB): not an extreme-mode question
        self.assertFalse(T.design_uses_extreme(T.VoiceDesign(variants=[{'name': 'x', 'effects': [{'kind': 'fir', 'coefs': [10 ** 6.5]}]}])))

    def test_long_period_rule(self):
        """The UNSTABLE badge follows the base voice's longest stored period (rule ms.long_periods)."""
        self.assertEqual(limits.tier('ms.pitch_scale', 0.35), 'unstable')           # checker: Sam at 0.35
        self.assertEqual(limits.badge('ms.pitch_scale', 0.35), 'UNSTABLE')
        self.assertEqual(limits.tier('ms.pitch_scale', 0.59), 'ok')
        mike = {'longest_period': limits.MS_STOCK_LONGEST['mike']}
        self.assertEqual(limits.tier('ms.pitch_scale', 0.5, mike), 'ok')            # 476 x 2 = 952 < 1024
        self.assertEqual(limits.tier('ms.pitch_scale', 0.46, mike), 'unstable')     # 476 / 0.46 = 1035
        self.assertEqual(limits.tier('ms.pitch_scale', 0.35, dict(mike, period_scale=2.1)),          # abyss
                         'outside-recommended')
        self.assertEqual(limits.tier('ms.period_scale', 1.72), 'ok')
        self.assertEqual(limits.tier('ms.period_scale', 1.73), 'unstable')
        self.assertTrue(any('lowest notes' in m for m in T.validate_design(T.VoiceDesign(pitch_scale=0.35))))
        self.assertFalse(any('lowest notes' in m for m in T.validate_design(T.VoiceDesign(pitch_scale=0.6))))

    @unittest.skipUnless(_have_ms(), 'Microsoft stock voices not available')
    def test_badge_agrees_with_apply_design(self):
        """limits.tier with tier_context(voice, design) is 'unstable' exactly when apply_design reports it."""
        from voiceforge.ms.voice import MSVoice
        for name in ('sam', 'mike'):
            base = MSVoice.stock(name)
            self.assertEqual(T.longest_period(base), limits.MS_STOCK_LONGEST[name])
            for p in (0.35, 0.5, 0.6):
                d = T.VoiceDesign(name='VF Low', pitch_scale=p)
                _v, rep = T.apply_design(base, d, return_report=True, extreme=True)
                badge = limits.tier('ms.pitch_scale', p, T.tier_context(base, d)) == 'unstable'
                self.assertEqual(rep.get('tier') == 'unstable', badge, (name, p, rep.get('tier')))

    def test_effects(self):
        with self.assertRaises(ValidationError):
            T.named_effect('gain:50')
        self.assertEqual(len(T.named_effect('gain:50', extreme=True)), 1)
        with self.assertRaises(ValidationError):
            T.named_effect('reverb:8', extreme=True)                 # crashes the engine: never written
        with self.assertRaises(ValidationError):
            T.check_filter('fir', [3000.0])                          # +69.5 dB
        T.check_filter('fir', [3000.0], extreme=True)
        self.assertTrue(self.errors(T.validate_design(T.VoiceDesign(variants=[{'name': 'x', 'effects': ['gain:50']}]))))

    def test_presets(self):
        self.assertFalse(set(MP.EXTREME_PRESETS) & set(MP.names()))
        self.assertTrue(set(MP.EXTREME_PRESETS) <= set(MP.names(extreme=True)))
        with limits.extreme_mode(True):
            self.assertTrue(set(MP.EXTREME_PRESETS) <= set(MP.names()))
        self.assertEqual(set(MP.EXTREME_PRESETS), set(MP.EXTREME_INFO))
        for name in MP.EXTREME_PRESETS:
            d = MP.get(name)
            self.assertTrue(d.extreme and MP.is_extreme(name))
            self.assertEqual(self.errors(T.validate_design(d)), [], name)
            self.assertTrue(self.errors(T.validate_design(d, extreme=False)), name)
            info = MP.describe(name)
            self.assertTrue(info['extreme'] and info['description'].startswith('EXTREME'))
            self.assertIn(info['base'], ('sam', 'mary', 'mike'))
            vals = dict(T._design_values(d), longest_period=limits.MS_STOCK_LONGEST[info['base']])
            found = limits.assess('ms', vals, extreme=True)
            self.assertNotIn(limits.worst(found), ('unstable', 'crash'), name)
        self.assertFalse(MP.describe('child')['extreme'])

    @unittest.skipUnless(_have_ms(), 'Microsoft stock voices not available')
    def test_apply_design_extreme_report(self):
        from voiceforge.ms.voice import MSVoice
        base = MSVoice.stock('sam')
        d = T.VoiceDesign(name='VF Extreme', speed_scale=3.8, loudness_db=25.0)
        with self.assertRaises(ValidationError):
            T.apply_design(base, d)
        v, rep = T.apply_design(base, d, return_report=True, extreme=True)
        self.assertTrue(rep['extreme'])
        self.assertEqual(rep['tier'], 'extreme')
        self.assertEqual([m for m in v.validate() if m.startswith('error')], [])


# =============================================================================================
# TruVoice: engine, backend, install refusal
# =============================================================================================
@unittest.skipUnless(_have_tv(), 'TruVoice (tv_enua.dll) not available')
class TruVoiceTest(SwitchCase):
    @classmethod
    def setUpClass(cls):
        from voiceforge.tv import engine as E
        cls.E = E
        cls.tmp = tempfile.mkdtemp(prefix='vf_limits_tv_')
        cls.env = mock.patch.dict(os.environ, {'VOICEFORGE_INSTALL_STATE': os.path.join(cls.tmp, 'state')})
        cls.env.start()

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def load(self):
        from voiceforge import tv
        return self.E.TruVoiceDLL.load(tv.stock_dll())

    def test_engine_ranges(self):
        d = self.load()
        with self.assertRaises(ValueError):
            d.set_param(1, 'base_speed', 47)
        d.set_param(1, 'base_speed', 47, extreme=True)
        self.assertTrue(d.validate())                    # normal mode refuses it
        self.assertEqual(d.validate(extreme=True), [])
        with self.assertRaises(ValidationError):
            d.to_bytes()
        d.extreme = True                                 # what the character backend sets
        self.assertTrue(d.to_bytes())
        with self.assertRaises(ValueError):
            d.set_param(1, 'base_speed', 40, extreme=True)          # always crashes: outside even the extreme range
        spec = self.E.param_spec('base_speed')
        self.assertEqual(spec.bounds(), (50, 250))
        self.assertEqual(spec.bounds(True), (46, 1000))
        dd = spec.to_dict(True)
        self.assertEqual((dd['min'], dd['max'], dd['normal_min'], dd['ext_max']), (46, 1000, 50, 1000))

    def test_crash_findings(self):
        d = self.load()
        d.set_params(1, {'f3_scale': 45, 'fric_scale': 6000}, extreme=True)
        self.assertTrue(any('F3 too far above F2' in p for p in d.validate()))
        self.assertEqual(d.validate(extreme=True), [])
        self.assertTrue(any(p.startswith('slot 1:') for p in d.crash_findings()))
        d.set_params(1, {'f3_scale': 45, 'fric_scale': 0})
        d.set_params(0, {'f3_scale': 45, 'fric_scale': 12000})   # slot 0 skips the frication scale
        self.assertEqual(d.crash_findings(), [])
        d.set_param(0, 'f3_scale', 70, extreme=True)
        self.assertTrue(d.crash_findings())

    def test_backend_extreme(self):
        from voiceforge.tv import backend as B
        b = B.TruVoiceBackend()
        cv = C.CharacterVoice('Speedy', 'truvoice', 'Adult Male #2', speed=0.31)       # 46.5 -> 46 words/min
        self.assertTrue(b.validate(cv))
        self.assertEqual(b.validate(cv, extreme=True), [])
        s = b.settings(cv, extreme=True)
        self.assertEqual(s['params']['base_speed'], 46)
        self.assertEqual(s['tier'], 'extreme')
        agent = b.agent_settings(cv.copy(extreme=True))
        self.assertIsNone(agent['Speed'])                # SpeedSet refuses 46: leave it to the mode default
        self.assertNotIn('Spd=', agent['tags'])
        p_norm = {p['key']: p for p in b.parameters('Adult Male #2')}
        p_ext = {p['key']: p for p in b.parameters('Adult Male #2', extreme=True)}
        self.assertGreater(p_ext['speed']['max'], p_norm['speed']['max'])
        self.assertLess(p_ext['pitch_semitones']['min'], p_norm['pitch_semitones']['min'])
        self.assertEqual(p_ext['tilt']['max'], 300)
        crash = C.CharacterVoice('Hiss', 'truvoice', 'Adult Male #2',
                                 params={'f3_scale': 45, 'fric_scale': 6000, 'engine_modes': 'all'})
        self.assertTrue(any('crashes' in p for p in b.validate(crash)))
        s = b.settings(crash, extreme=True)
        self.assertEqual(s['problems'], [])
        self.assertEqual(s['tier'], 'crash')
        self.assertTrue(any('crash-tier' in n for n in s['notes']))

    def test_install_refuses_crash_tier(self):
        from voiceforge.tv import backend as B
        from voiceforge.tv import install as tvi
        b = B.TruVoiceBackend()
        crash = C.CharacterVoice('Hiss', 'truvoice', 'Adult Male #2',
                                 params={'f3_scale': 45, 'fric_scale': 6000, 'engine_modes': 'all'})
        out = os.path.join(self.tmp, 'hiss')
        built = b.build(crash, out, extreme=True)        # export is allowed
        self.assertEqual(built['tier'], 'crash')
        self.assertTrue(os.path.isfile(built['dll']))
        self.assertTrue(install.crash_findings([built['dll']]))
        plan = b.install_plan(crash, built)
        self.assertTrue(any('confirm_crash=2' in e for e in plan.errors), plan.errors)
        plan2 = b.install_plan(crash, built, confirm_crash=2)
        self.assertFalse(any('confirm_crash' in e for e in plan2.errors), plan2.errors)
        self.assertTrue(any('confirmed twice' in w for w in plan2.warnings))
        # the generic writer checks again, also for plans made elsewhere (tv.install)
        rp = tvi.plan_replace(built['dll'])
        rp.errors = [e for e in rp.errors if 'mode' not in e]       # only the crash check matters here
        if not rp.errors:
            with self.assertRaises(InstallError):
                install.write_install_script(rp, os.path.join(self.tmp, 'x.ps1'))
            path = install.write_install_script(rp, os.path.join(self.tmp, 'ok.ps1'), confirm_crash=2)
            self.assertTrue(os.path.isfile(path))
        # a clean character: no findings, no errors about crashes
        clean = C.CharacterVoice('Calm', 'truvoice', 'Adult Male #2')
        cb = b.build(clean, os.path.join(self.tmp, 'calm'))
        self.assertEqual(install.crash_findings([cb['dll']]), [])
        self.assertFalse(any('crash' in e for e in b.install_plan(clean, cb).errors))

    def test_checker_repro_character_is_gated(self):
        """F3 +58 % on Adult Male #4 (checker repro): crash tier in both engine modes, no install without
        the double confirmation."""
        from voiceforge.tv import backend as B
        b = B.TruVoiceBackend()
        for modes in ('all', 'single'):
            cv = C.CharacterVoice('Doug58%s' % modes[0], 'truvoice', 'Adult Male #4',
                                  params={'f3_scale': 58, 'engine_modes': modes})
            s = b.settings(cv, extreme=True)
            self.assertEqual(s['tier'], 'crash', modes)
            self.assertTrue(s['crash'], modes)
            self.assertTrue(b.validate(cv, extreme=False))
            built = C.build(cv, os.path.join(self.tmp, 'doug_' + modes), extreme=True)
            self.assertEqual(built['tier'], 'crash')
            plan = C.install_plan(cv, built)
            self.assertTrue(any('confirm_crash=2' in e for e in plan.errors), plan.errors)
            self.assertEqual(sum('confirm_crash=2' in e for e in plan.errors), 1, plan.errors)   # said once
            self.assertFalse(any('confirm_crash' in e for e in C.install_plan(cv, built, confirm_crash=2).errors))
            saved = C.load_character(os.path.join(self.tmp, 'doug_' + modes, built['character_file']))
            self.assertTrue(saved.extreme)

    def test_tv_install_writers_check_crash(self):
        """tv.install planners and writers refuse a crash-tier DLL themselves (the checker's bypass)."""
        from voiceforge.tv import install as tvi
        d = self.load()
        d.extreme = True
        d.set_param(1, 'f3_scale', 58)
        d.new_identity()
        dll = os.path.join(self.tmp, 'gap.dll')
        d.save(dll, extreme=True)
        tgt = os.path.join(self.tmp, 'engines')
        plan = tvi.plan_add_engine(dll, target_dir=tgt)
        self.assertTrue(any('confirm_crash=2' in e for e in plan.errors), plan.errors)
        with self.assertRaises(InstallError):
            plan.write_script(os.path.join(self.tmp, 'a.ps1'))
        plan.errors = []                                 # even a plan whose errors were cleared is re-checked
        with self.assertRaises(InstallError):
            plan.write_script(os.path.join(self.tmp, 'b.ps1'))
        with self.assertRaises(InstallError):
            tvi.write_install_script(plan, os.path.join(self.tmp, 'c.ps1'))
        with self.assertRaises(InstallError):
            install.write_install_script(plan, os.path.join(self.tmp, 'd.ps1'))
        self.assertTrue(os.path.isfile(tvi.write_install_script(plan, os.path.join(self.tmp, 'e.ps1'), confirm_crash=2)))
        self.assertTrue(os.path.isfile(install.write_install_script(plan, os.path.join(self.tmp, 'f.ps1'),
                                                                    confirm_crash=2)))
        ok = tvi.plan_add_engine(dll, target_dir=tgt, confirm_crash=2)
        self.assertFalse(any('confirm_crash' in e for e in ok.errors), ok.errors)
        self.assertTrue(any('confirmed twice' in w for w in ok.warnings))
        self.assertTrue(os.path.isfile(ok.write_script(os.path.join(self.tmp, 'g.ps1'))))

    @unittest.skipUnless(_can_render(), 'engine renders skipped (VOICEFORGE_FAST=1 or no sapi4render)')
    def test_render_measured_crash_points(self):
        """The crash points behind the new limits, in the original engine (each render is its own process)."""
        from voiceforge.tv import render as R

        def renders(slot, vals, text):
            d = self.load()
            d.extreme = True
            d.modes[slot].params.update(vals)
            d.validate = lambda *a, **k: []          # raw values, even past the extreme range
            try:
                R.render(text, mode=slot, dll=d)
                return True
            except EngineError:
                return False
        self.assertFalse(renders(3, {'f3_scale': 58}, REPRO))
        self.assertTrue(renders(3, {'f3_scale': limits.tv_f3_max(-25)}, REPRO))
        self.assertFalse(renders(1, {'f1_scale': 990}, REPRO))
        self.assertTrue(renders(1, {'f1_scale': limits.TV_F1_CRASH - 1}, REPRO))
        self.assertFalse(renders(8, {'f2_scale': -150}, 'The cafe by the sea is easy to reach, says Lisa.'
                                                        ' Steve needs the keys.'))
        self.assertFalse(renders(1, {'base_speed': 280}, 'He reads the words and needs the cards.'))
        self.assertTrue(renders(1, {'base_speed': 250}, 'He reads the words and needs the cards.'))

    @unittest.skipUnless(_can_render(), 'engine renders skipped (VOICEFORGE_FAST=1 or no sapi4render)')
    def test_render_extreme_and_crash_values(self):
        """An extreme value renders; a crash-tier value only fails its own render process."""
        from voiceforge.tv import render as R
        d = self.load()
        d.extreme = True
        d.set_param(1, 'base_speed', 47)
        d.set_param(1, 'tilt', 250)
        pcm, rate = R.render('Hello there, this is an extreme test.', mode=1, dll=d)
        self.assertGreater(len(pcm), rate)
        d2 = self.load()
        d2.extreme = True
        d2.set_param(1, 'f3_scale', 76)
        with self.assertRaises(EngineError):            # every text crashes from +77 %; +76 crashes this one
            R.render('Six thick thistle sticks. Fresh fish, zebras, vision, chips and a judge.', mode=1, dll=d2)
        pcm2, _ = R.render('Hello there.', mode=1, dll=d)        # the next render works again
        self.assertGreater(len(pcm2), 1000)


# =============================================================================================
# TTS3000 voice fonts and characters
# =============================================================================================
class LHAndCharacterTest(SwitchCase):
    @unittest.skipUnless(_have_lh(), 'L&H voice DLLs not available')
    def test_lh_gain_and_pitch(self):
        from voiceforge.lh import transform as LT
        from voiceforge.lh.voicefont import VoiceFont
        vf = VoiceFont.load(paths.lh_voice_dlls()['eng']['male'])
        with self.assertRaises(ValidationError):
            LT.gain(vf, 30.0)
        LT.gain(vf, 30.0, extreme=True)
        with self.assertRaises(ValidationError):
            LT.gain(vf, 45.0, extreme=True)
        with self.assertRaises(ValidationError):
            LT.shift_pitch(vf, 30.0)
        LT.shift_pitch(vf, 30.0, extreme=True)           # presets stop at the safe offsets
        lo, hi = limits.get('tts3000.speaker_pitch').bounds()
        self.assertTrue(all(min(lo, -95) <= s['pitch'] <= hi for s in vf.speakers))
        self.assertEqual(install.crash_findings([paths.lh_voice_dlls()['eng']['male']]), [])

    def test_character_ranges_and_record(self):
        cv = C.CharacterVoice('Far', 'tts3000', 'eng/male', pitch_semitones=30.0, speed=6.0)
        self.assertEqual(len(cv.problems()), 2)
        self.assertEqual(cv.problems(extreme=True), [])
        self.assertTrue(cv.uses_extreme())
        with limits.extreme_mode(True):
            self.assertEqual(cv.problems(), [])
        tmp = tempfile.mkdtemp(prefix='vf_limits_char_')
        try:
            with self.assertRaises(ValidationError):
                C.save_character(cv, os.path.join(tmp, 'far'))         # extreme mode is off
            with limits.extreme_mode(True):
                path = C.save_character(cv, os.path.join(tmp, 'far'))
            with open(path, encoding='utf-8') as f:
                self.assertTrue(json.load(f)['extreme'])
            back = C.load_character(path)                # loads with extreme mode off: the record opts in
            self.assertTrue(back.extreme)
            self.assertEqual(back.problems(), [])
            self.assertFalse(C.CharacterVoice('Near', 'tts3000', 'eng/male').to_dict()['extreme'])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertTrue(C.CharacterVoice('X', 'tts3000', 'v', extreme='yes').problems())

    def test_saved_character_records_raw_extreme_params(self):
        """save_character records extreme for raw backend params (checker: F1 +900 % was saved as false)."""
        for params in ({'f1_scale': 900}, {'f3_scale': 45, 'fric_scale': 6000}, {'tilt': 250}):
            cv = C.CharacterVoice('Wide', 'truvoice', 'Adult Male #2', params=params)
            self.assertTrue(cv.uses_extreme(), params)
            self.assertTrue(C.validate(cv, extreme=False), params)
        self.assertFalse(C.CharacterVoice('Calm', 'truvoice', 'Adult Male #2', params={'tilt': 20}).uses_extreme())
        tmp = tempfile.mkdtemp(prefix='vf_limits_char_')
        try:
            with limits.extreme_mode(True):
                cv = C.CharacterVoice('Wide', 'truvoice', 'Adult Male #2', params={'f1_scale': 900})
                self.assertEqual(C.validate(cv), [])
                path = C.save_character(cv, os.path.join(tmp, 'wide'))
            with open(path, encoding='utf-8') as f:
                self.assertTrue(json.load(f)['extreme'])
            back = C.load_character(path)                # the switch is off again
            self.assertTrue(back.extreme)
            self.assertEqual(C.validate(back), [])       # the record opts in
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_install_plan_refuses_crash_build(self):
        class FakePlan:
            def __init__(self):
                self.errors, self.warnings = [], []

        class FakeBackend:
            name = 'fakecrash'

            def available(self):
                return {'ok': True, 'why': ''}

            def voices(self):
                return [{'id': 'v'}]

            def parameters(self, voice):
                return []

            def preview(self, cv, text):
                return None

            def build(self, cv, out_dir):
                return {}

            def install_plan(self, cv, built):
                return FakePlan()

        C.register_backend('fakecrash', FakeBackend())
        try:
            cv = C.CharacterVoice('X', 'fakecrash', 'v')
            built = {'tier': 'crash', 'crash': ['f3_scale = 70: crashes']}
            self.assertTrue(C.install_plan(cv, built).errors)
            self.assertEqual(C.install_plan(cv, built, confirm_crash=2).errors, [])
            self.assertEqual(C.install_plan(cv, {'tier': 'extreme'}).errors, [])
        finally:
            C.unregister_backend('fakecrash')


# =============================================================================================
# install: Microsoft voices
# =============================================================================================
@unittest.skipUnless(_have_ms(), 'Microsoft stock voices not available')
class MSInstallTest(SwitchCase):
    def test_stock_voice_has_no_crash_findings(self):
        self.assertEqual(install.crash_findings([paths.stock_ms_voice('sam')]), [])

    def test_reverb_preset_is_detected(self):
        from voiceforge.ms.voice import MSVoice
        v = MSVoice.stock('sam').clone(name='VF Crash Test')
        v.variants.append({'mode_name': 'bad', 'effects': [{'kind': 'reverb', 'preset': 9}]})
        with mock.patch.object(MSVoice, 'load', return_value=v):
            tmp = tempfile.mkdtemp(prefix='vf_limits_ms_')
            try:
                p = os.path.join(tmp, 'x.cfg')
                open(os.path.join(tmp, 'x.vce'), 'wb').close()
                open(p, 'wb').close()
                found = install.crash_findings([p])
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        self.assertTrue(any('reverb' in f or 'preset' in f for f in found), found)


# =============================================================================================
# GUI
# =============================================================================================
class GuiTest(SwitchCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.root = tk.Tk()
        except tk.TclError as e:
            raise unittest.SkipTest('no display for Tk: %s' % e)
        cls.root.withdraw()

    @classmethod
    def tearDownClass(cls):
        cls.root.destroy()

    def test_slider_widens_and_badges(self):
        from voiceforge.gui.widgets import ParamSlider
        changed = []
        s = ParamSlider(self.root, 'Pitch', 0.25, 4.0, 1.0, 0.05, 'x', 'Pitch factor.', limit='ms.pitch_scale',
                        on_change=changed.append)
        plain = ParamSlider(self.root, 'Other', 0.0, 1.0, 0.5, 0.05, '', 'No extreme range.', rec=(0.2, 0.8))
        try:
            self.assertEqual((s.lo, s.hi), (0.25, 4.0))
            self.assertIn('extreme mode allows', s.tooltip)
            s.set(3.0)
            self.assertIsNone(s.badge_text())            # outside recommended, extreme mode off
            self.assertFalse(s.badge.visible)
            limits.set_extreme(True)
            self.assertGreaterEqual(ParamSlider.apply_extreme_all(), 2)
            self.assertEqual((s.lo, s.hi), (0.1, 20.0))
            self.assertEqual(float(s.scale.cget('to')), 20.0)
            self.assertEqual(s.badge_text(), 'EXTREME')
            self.assertTrue(s.badge.visible)
            self.assertEqual((plain.lo, plain.hi), (0.0, 1.0))         # no extreme range: unchanged
            plain.set(0.9)
            self.assertEqual(plain.badge_text(), 'EXTREME')            # outside recommended in extreme mode
            s.set(12.0, notify=True)
            self.assertEqual(s.value, 12.0)
            s.set(0.2)
            self.assertEqual(s.badge_text(), 'UNSTABLE')
            s.set(12.0)
            limits.set_extreme(False)
            ParamSlider.apply_extreme_all()
            self.assertEqual((s.lo, s.hi), (0.25, 4.0))
            self.assertEqual(s.value, 4.0)               # clamped and reported
            self.assertEqual(changed[-1], 4.0)
            s.set(1.0)
            self.assertFalse(s.badge.visible)
        finally:
            s.destroy()
            plain.destroy()

    def test_app_toggle_persists(self):
        from voiceforge.gui.app import VoiceForgeApp
        from voiceforge.gui.settings import Settings
        tmp = tempfile.mkdtemp(prefix='vf_limits_gui_')
        old = os.environ.get('VOICEFORGE_WORK')
        os.environ['VOICEFORGE_WORK'] = os.path.join(tmp, 'work')
        top = tk.Toplevel(self.root)
        top.withdraw()
        app = None
        try:
            settings = Settings(path=os.path.join(tmp, 's.json'))
            app = VoiceForgeApp(top, theme='light', settings=settings, probe=False, testing=True,
                                synchronous_jobs=True)
            self.assertFalse(app.extreme_var.get())
            self.assertFalse(app.extreme_badge.visible)
            app.set_extreme(True)
            self.assertTrue(limits.extreme())
            self.assertTrue(app.extreme_var.get())
            self.assertTrue(app.extreme_badge.visible)
            self.assertIn('Extreme values mode on', app.status_var.get())
            with open(os.path.join(tmp, 'extreme_mode.json'), encoding='utf-8') as f:
                self.assertTrue(json.load(f)['extreme'])
            labels = [app.view_menu.entrycget(i, 'label') for i in range(app.view_menu.index('end') + 1)
                      if app.view_menu.type(i) == 'checkbutton']
            self.assertTrue(any('Extreme' in x for x in labels), labels)
            app.toggle_extreme()
            self.assertFalse(limits.extreme())
            self.assertFalse(app.extreme_badge.visible)
            app.set_extreme(True)
            app.quit(force=True)
            app = None
            limits.set_extreme(False)
            top = tk.Toplevel(self.root)
            top.withdraw()
            app = VoiceForgeApp(top, theme='light', settings=Settings(path=os.path.join(tmp, 's.json')), probe=False,
                                testing=True, synchronous_jobs=True)
            self.assertTrue(limits.extreme())            # restored from the saved setting
            self.assertTrue(app.extreme_badge.visible)
        finally:
            if app is not None:
                app.quit(force=True)
            if old is None:
                os.environ.pop('VOICEFORGE_WORK', None)
            else:
                os.environ['VOICEFORGE_WORK'] = old
            shutil.rmtree(tmp, ignore_errors=True)


# =============================================================================================
# engine: extreme MS presets load and render
# =============================================================================================
@unittest.skipUnless(_can_render() and _have_ms(), 'engine renders skipped (VOICEFORGE_FAST=1, no sapi4render or pack)')
class MSEngineTest(SwitchCase):
    def test_extreme_presets_render_deterministically(self):
        import numpy as np
        from voiceforge.engines import sapi4
        from voiceforge.ms.voice import MSVoice
        names = list(MP.EXTREME_PRESETS) if os.environ.get('VOICEFORGE_FULL_PRESETS') else ['helium', 'slow-motion']
        for name in names:
            with self.subTest(preset=name):
                info = MP.EXTREME_INFO[name]
                v, rep = T.apply_design(MSVoice.stock(info['base']), MP.get(name, name='VF %s' % name), return_report=True)
                self.assertEqual(rep.get('tier'), 'extreme')
                a = sapi4.render_voice_file(v, 'Hello, this is an extreme voice.').pcm
                b = sapi4.render_voice_file(v, 'Hello, this is an extreme voice.').pcm
                self.assertGreater(len(a), 5000)
                self.assertTrue(np.array_equal(a, b))


if __name__ == '__main__':
    unittest.main()
