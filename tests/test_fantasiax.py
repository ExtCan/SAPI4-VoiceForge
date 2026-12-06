"""Tests for voiceforge.fantasiax and tools/fantasiax (Fantasia X, ARCHITECTURE.md section 11).

The configuration, validation, install-plan and script tests run everywhere. The engine tests need
Windows, tools/fantasiax/FantasiaX.dll, sapi4render.exe and the original engines; they skip
otherwise. The slower ones (TruVoice, the lifecycle probe) are skipped with VOICEFORGE_FAST=1.
Nothing here installs anything or writes the registry: install plans are only written as scripts
into temporary folders and inspected.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import numpy as np

from tests import streaming_chain
from voiceforge import fantasiax as fxx
from voiceforge import paths
from voiceforge.errors import InstallError, ValidationError

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
SAM = '{C5C35D60-DA44-11D1-B1F1-0000F803E456}'
TV_M1 = '{CA141FD0-AC7F-11D1-97A3-006008273000}'
TEXT = r'Hello there. \Mrk=7\ How are you \Pit=150\ today? \Pau=200\ Fine, \Vol=30000\ thanks.'


def _fx_available() -> bool:
    return fxx._fx() is not None


def _parity_problem(wet: np.ndarray, ref: np.ndarray, chain=None, sr=None) -> str:
    """'' when the live (x86) output matches the numpy reference within the live tolerance
    (voiceforge.fantasiax.live_parity_problem: at most 0.1 % of the samples differ, by 1 LSB, or by
    one bitcrush quantizer step in a run no longer than its hold: 32-bit CRT near-ties)."""
    return fxx.live_parity_problem(wet, ref, chain, sr)


def _local_lags_ms(events: dict, dry: np.ndarray, wet: np.ndarray, sr: int) -> list:
    """Per speech Visual event (a phone start): the lag (ms, positive = wet later, within +-100 ms)
    that best aligns the wet log-energy envelope (1 ms hop, 10 ms window) with the dry one in a
    window from 40 ms before to 80 ms after the event (Pearson correlation)."""
    hop, win = max(1, sr // 1000), max(1, sr // 100)

    def env(x):
        c = np.concatenate([[0.0], np.cumsum(x.astype(np.float64) ** 2)])
        s = np.arange(0, len(x) - win + 1, hop)
        e = 10 * np.log10((c[s + win] - c[s]) / win + 1.0)
        return np.maximum(e, e.max() - 50.0)
    a, b = env(dry), env(wet)
    n = min(len(a), len(b))
    pre, post, lim = 40, 80, 100
    out, seen = [], set()
    for e in events['events']:
        if e['src'] != 'tts' or e['type'] != 'Visual' or (e.get('engine') or {}).get('ch') in (' ', '', None):
            continue
        f = (e.get('stream_pos', 0) // 2) // hop
        if f in seen or f - pre - lim < 0 or f + post + lim > n:
            continue
        seen.add(f)
        x = a[f - pre:f + post]
        if x.std() < 1.0:
            continue
        x = (x - x.mean()) / x.std()
        scores = []
        for k in range(-lim, lim + 1):
            y = b[f - pre + k:f + post + k]
            scores.append(float(np.dot(x, (y - y.mean()) / y.std())) if y.std() > 1e-6 else -np.inf)
        out.append((int(np.argmax(scores)) - lim) * hop * 1000.0 / sr)
    return out


_PS_PARSE = ("$e = $null; $t = $null; foreach ($p in @(%s)) { "
             "[void][System.Management.Automation.Language.Parser]::ParseFile($p, [ref]$t, [ref]$e); "
             "foreach ($x in $e) { Write-Output ($p + ':' + $x.Extent.StartLineNumber + ': ' + $x.Message) } }; "
             "Write-Output 'parsed'")


def _assert_ps_parses(test: unittest.TestCase, *scripts: str) -> None:
    """The generated scripts parse in Windows PowerShell (the parser only: nothing is run). Skipped
    silently off Windows or without powershell.exe."""
    exe = shutil.which('powershell') if os.name == 'nt' else None
    if not exe:
        return
    cmd = _PS_PARSE % ', '.join("'%s'" % s.replace("'", "''") for s in scripts)
    p = subprocess.run([exe, '-NoProfile', '-NonInteractive', '-Command', cmd],
                       capture_output=True, text=True, timeout=120, creationflags=0x08000000)
    test.assertEqual(p.stdout.strip(), 'parsed', 'PowerShell parse errors')


def _starter_problems() -> list:
    """Differences between tools/fantasiax/FantasiaX.json and starter_config() (melody notes of the
    sing presets excluded: they come from voiceforge.sing.melodies)."""
    def strip(d):
        modes = []
        for m in d['modes']:
            m = dict(m)
            m['chain'] = [{k: v for k, v in e.items() if k not in ('notes', 'bpm')} for e in m['chain']]
            modes.append(m)
        return modes
    with open(fxx.bundled_config_path(), encoding='utf-8') as f:
        bundled = json.load(f)
    want = json.loads(fxx.starter_config().to_json())
    a, b = strip(bundled), strip(want)
    if len(a) != len(b):
        return ['%d modes bundled, %d in the starter set' % (len(a), len(b))]
    return ['%s differs' % y['name'] for x, y in zip(a, b) if x != y]


@unittest.skipUnless(_fx_available(), 'voiceforge.fx not available')
class TestStarterSet(unittest.TestCase):
    def test_starter_set_is_valid(self):
        from voiceforge import fx
        cfg = fxx.starter_config()
        self.assertEqual(len(cfg), len(fxx.STARTER_SET))
        self.assertEqual(cfg.problems(), [])
        for (base, preset), m in zip(fxx.STARTER_SET, cfg):
            self.assertIn(preset, fx.PRESETS)
            self.assertTrue(m.name.endswith('(Fantasia X: %s)' % preset), m.name)
            self.assertEqual(m.mode_guid, fxx.mode_guid_for(fxx.stock_base(base)['mode_guid'], m.name))
            self.assertTrue(m.description)
        self.assertEqual(cfg.modes[0].name, 'Sam (Fantasia X: Robot monotone in A)')
        bases = {b for b, _ in fxx.STARTER_SET}
        for character, key in fxx.AGENT_CHARACTER_BASES.items():
            self.assertIn(key, bases, '%s has no starter mode' % character)
            self.assertTrue(any(character in m.description for m in cfg))

    def test_bundled_config_is_current(self):
        if not os.path.isfile(fxx.bundled_config_path()):
            self.skipTest('tools/fantasiax/FantasiaX.json not present')
        self.assertEqual(_starter_problems(), [], 'regenerate it: py -m voiceforge.fantasiax starter')
        self.assertEqual(fxx.load_config(fxx.bundled_config_path()).problems(), [])

    def test_default_config_is_the_starter_set(self):
        d = tempfile.mkdtemp()
        try:
            work = os.path.join(d, 'fantasiax', 'FantasiaX.json')
            with mock.patch.object(fxx, 'default_config_path', return_value=work):
                cfg = fxx.load_config()
                self.assertEqual([m.name for m in cfg], [m.name for m in fxx.starter_config()])
                self.assertEqual(cfg.path, work)
                self.assertFalse(os.path.exists(work), 'loading must not write')
                self.assertEqual(len(fxx.load_config(starter=False)), 0)
                cfg.remove_mode(cfg.modes[0].mode_guid)
                fxx.save_config(cfg)
                self.assertEqual(len(fxx.load_config()), len(fxx.STARTER_SET) - 1)   # the saved file wins
            self.assertEqual(len(fxx.load_config(os.path.join(d, 'missing.json'))), 0)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_cli_starter_and_modes(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, 'x', 'FantasiaX.json')
            self.assertEqual(fxx.main(['starter', '--out', p]), 0)
            self.assertEqual(len(fxx.load_config(p)), len(fxx.STARTER_SET))
            with mock.patch('sys.stdout') as out:
                self.assertEqual(fxx.main(['modes', '--config', p]), 0)
            self.assertIn('Robot monotone in A', ''.join(c.args[0] for c in out.write.call_args_list))
            self.assertEqual(fxx.main(['modes', '--config', os.path.join(d, 'bad', 'none.json')]), 0)   # empty
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestModel(unittest.TestCase):
    def test_stock_bases(self):
        self.assertEqual(fxx.stock_base('sam')['mode_guid'], SAM)
        self.assertEqual(fxx.stock_base('Mary')['kind'], 'msttssyn')
        self.assertEqual(fxx.stock_base('truvoice_m1')['mode_guid'], TV_M1)
        self.assertEqual(fxx.stock_base('truvoice_f2')['mode_guid'], '{CA141FD0-AC7F-11D1-97A3-006008273009}')
        lh = fxx.stock_base('lh_eng_m')
        self.assertEqual((lh['kind'], lh['clsid']), ('clsid', fxx.TTS3000_ENGINE_CLSID))
        with self.assertRaises(ValidationError):
            fxx.stock_base('nobody')

    def test_mode_guid_is_deterministic(self):
        a = fxx.mode_guid_for(SAM, 'Sam (Fantasia X: Vibrato)')
        self.assertEqual(a, fxx.mode_guid_for(SAM.lower().strip('{}'), 'Sam (Fantasia X: Vibrato)'))
        self.assertNotEqual(a, fxx.mode_guid_for(SAM, 'Sam (Fantasia X: Chorus)'))
        self.assertRegex(a, r'^\{[0-9A-F-]{36}\}$')

    def test_crud(self):
        cfg = fxx.FantasiaXConfig()
        m = cfg.add_mode('sam', chain=[{'effect': 'gain', 'db': -3}])
        self.assertEqual(m.name, 'Sam (Fantasia X: Gain)')
        self.assertEqual(m.gender, 2)
        self.assertIs(cfg.mode(m.mode_guid), m)
        self.assertIs(cfg.mode(m.mode_guid.strip('{}').lower()), m)
        self.assertIs(cfg.mode('sam (fantasia x: gain)'), m)
        with self.assertRaises(ValidationError):                      # same name -> same GUID
            cfg.add_mode('sam', chain=[{'effect': 'gain', 'db': -3}])
        tv = cfg.add_mode({'kind': 'truvoice', 'mode_guid': TV_M1}, chain=[], name='TV test')
        self.assertEqual(len(cfg), 2)
        u = cfg.update_mode('TV test', chain=[{'effect': 'passthrough'}], age=40)
        self.assertEqual((u.age, u.chain[0]['effect']), (40, 'passthrough'))
        with self.assertRaises(ValidationError):
            cfg.update_mode('TV test', name=m.name)                   # clashes with the other mode
        with self.assertRaises(ValidationError):
            cfg.update_mode('TV test', bogus=1)
        cfg.remove_mode(tv.mode_guid)
        self.assertEqual([x.name for x in cfg], [m.name])
        with self.assertRaises(KeyError):
            cfg.mode('TV test')

    def test_validation(self):
        def probs(**kw):
            d = dict(mode_guid='{11111111-2222-3333-4444-555555555555}', name='X',
                     base=fxx.BaseVoice('msttssyn', SAM), chain=[])
            d.update(kw)
            return fxx.FantasiaXMode(**d).problems()
        self.assertEqual(probs(), [])
        self.assertTrue(probs(mode_guid='nope'))
        self.assertTrue(probs(mode_guid='{00000000-0000-0000-0000-000000000000}'))
        self.assertTrue(any('original voice' in p for p in probs(mode_guid=SAM)))
        self.assertTrue(probs(name=''))
        self.assertTrue(probs(name='x' * 300))
        self.assertTrue(probs(name='bad\nname'))
        self.assertTrue(probs(gender=5))
        self.assertTrue(probs(age=-1))
        self.assertTrue(probs(base=fxx.BaseVoice('bogus', SAM)))
        self.assertTrue(probs(base=fxx.BaseVoice('clsid', '{227A0E41-A92A-11D1-B17B-0020AFED142E}')))   # needs clsid
        self.assertTrue(probs(base=fxx.BaseVoice('clsid', SAM, clsid=fxx.CLSID)))                      # itself
        self.assertTrue(probs(base=fxx.BaseVoice('msttssyn', SAM, dll=r'C:\x\FantasiaX.dll')))
        self.assertTrue(probs(chain=[{'effect': 'gain', 'db': 100}]))
        self.assertTrue(probs(chain=[{'effect': 'gain', 'bogus': 1}]))
        self.assertTrue(probs(chain=[{'effect': 'latency_test', 'samples': -1}]))
        self.assertTrue(probs(chain=[{'nothing': 1}]))
        self.assertTrue(probs(chain={'effect': 'gain'}))

    def test_duplicates_in_config(self):
        a = fxx.FantasiaXMode('{11111111-2222-3333-4444-555555555555}', 'A', fxx.BaseVoice('msttssyn', SAM))
        b = fxx.FantasiaXMode('{11111111-2222-3333-4444-555555555555}', 'a', fxx.BaseVoice('msttssyn', SAM))
        cfg = fxx.FantasiaXConfig([a, b])
        p = cfg.problems()
        self.assertTrue(any('used twice' in x and 'GUID' in x for x in p))
        self.assertTrue(any('name' in x and 'used twice' in x for x in p))
        with self.assertRaises(ValidationError) as cm:
            cfg.validate()
        self.assertGreaterEqual(len(cm.exception.problems), 2)

    @unittest.skipUnless(_fx_available(), 'voiceforge.fx not available')
    def test_fx_chains(self):
        from voiceforge import fx
        live = [n for n, s in fx.EFFECTS.items() if getattr(s, 'live', True)]
        self.assertTrue(live)
        name = live[0]
        self.assertEqual(fxx.chain_problems([{'effect': name}]), [])
        self.assertTrue(fxx.chain_problems([{'effect': 'no_such_effect'}]))
        self.assertTrue(fxx.chain_problems([{'effect': name}, {'effect': 'gain', 'db': 1}]))   # no mixing
        not_live = [n for n, s in fx.EFFECTS.items() if not getattr(s, 'live', True)]
        if not_live:
            self.assertTrue(any('live' in p for p in fxx.chain_problems([{'effect': not_live[0]}])))
        full = fxx.normalize_chain([{'effect': name}])
        self.assertEqual(full[0]['effect'], name)
        self.assertTrue(set(p.key for p in fx.EFFECTS[name].params) <= set(full[0]))
        # out of the recommended range but inside the extreme range: fine with extreme=True only
        for n in live:
            for p in fx.EFFECTS[n].params:
                if not p.is_choice and p.key != 'melody' and p.extreme_max > p.max:
                    e = [{'effect': n, p.key: p.extreme_max}]
                    self.assertTrue(fxx.chain_problems(e))
                    self.assertEqual(fxx.chain_problems(e, extreme=True), [])
                    return

    def test_builtin_chains(self):
        self.assertEqual(fxx.normalize_chain([{'effect': 'gain', 'db': -6}]), [{'effect': 'gain', 'db': -6}])
        self.assertEqual(fxx.chain_latency([{'effect': 'latency_test', 'samples': 300}, {'effect': 'passthrough'}], 22050), 300)
        self.assertEqual(fxx.chain_latency([], 22050), 0)
        eff = fxx.live_effects()
        names = [e['name'] for e in eff]
        for b in fxx.BUILTIN_EFFECTS:
            self.assertIn(b, names)
        for e in eff:
            self.assertTrue(e['help'])
            for p in e['params']:
                self.assertTrue(p['help'], '%s.%s has no help text' % (e['name'], p['key']))
        for k, h in fxx.MODE_FIELDS_HELP.items():
            self.assertTrue(h, k)

    def test_save_load_roundtrip(self):
        d = tempfile.mkdtemp()
        try:
            cfg = fxx.FantasiaXConfig()
            cfg.add_mode('mike', chain=[{'effect': 'latency_test', 'samples': 64}], age=33, description='test')
            cfg.add_mode({'kind': 'clsid', 'clsid': fxx.TTS3000_ENGINE_CLSID, 'mode_guid': '{227A0E41-A92A-11D1-B17B-0020AFED142E}'},
                         chain=[], name='British (Fantasia X)', gender='male' and 2)
            p = fxx.save_config(cfg, os.path.join(d, 'sub', 'FantasiaX.json'))
            with open(p, encoding='utf-8') as f:
                raw = json.load(f)
            self.assertEqual(raw['version'], fxx.CONFIG_VERSION)
            self.assertEqual(raw['modes'][0]['base'], {'kind': 'msttssyn', 'mode_guid': fxx.stock_base('mike')['mode_guid']})
            back = fxx.load_config(p)
            self.assertEqual([m.to_dict() for m in back], [m.to_dict() for m in cfg])
            self.assertEqual(back.path, p)
            self.assertEqual(len(fxx.load_config(os.path.join(d, 'missing.json'))), 0)
            with open(os.path.join(d, 'bad.json'), 'w') as f:
                f.write('{not json')
            with self.assertRaises(ValidationError):
                fxx.load_config(os.path.join(d, 'bad.json'))
            bad = fxx.FantasiaXConfig([fxx.FantasiaXMode('x', 'X', fxx.BaseVoice('msttssyn', SAM))])
            with self.assertRaises(ValidationError):
                fxx.save_config(bad, os.path.join(d, 'never.json'))
            self.assertFalse(os.path.exists(os.path.join(d, 'never.json')))
            # string genders in hand-written files
            m = fxx.FantasiaXMode.from_dict({'mode_guid': '{11111111-2222-3333-4444-555555555555}', 'name': 'x',
                                             'gender': 'female', 'base': {'mode_guid': SAM}})
            self.assertEqual((m.gender, m.base.kind), (1, 'msttssyn'))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_clsid_matches_dll_source(self):
        h = os.path.join(paths.TOOLS_DIR, 'fantasiax', 'sapi4x.h')
        if not os.path.isfile(h):
            self.skipTest('tools/fantasiax sources not present')
        with open(h, encoding='utf-8') as f:
            src = f.read()
        m = re.search(r'S4_GUID\(CLSID_FantasiaX,\s*0x([0-9A-F]+),\s*0x([0-9A-F]+),\s*0x([0-9A-F]+),((?:\s*0x[0-9A-F]+,?){8})\)', src)
        self.assertIsNotNone(m)
        b = [int(x, 16) for x in re.findall(r'0x([0-9A-F]+)', m.group(4))]
        g = '{%08X-%04X-%04X-%02X%02X-%s}' % (int(m.group(1), 16), int(m.group(2), 16), int(m.group(3), 16), b[0], b[1],
                                             ''.join('%02X' % x for x in b[2:]))
        self.assertEqual(g, fxx.CLSID)

    def test_agent_snippet(self):
        m = fxx.FantasiaXMode('{11111111-2222-3333-4444-555555555555}', 'Sam (Fantasia X: Vibrato)', fxx.BaseVoice('msttssyn', SAM))
        vb = fxx.agent_snippet(m)
        self.assertIn('ch.TTSModeID = "{11111111-2222-3333-4444-555555555555}"', vb)
        self.assertIn('merlin.acs', vb)
        js = fxx.agent_snippet('11111111-2222-3333-4444-555555555555', 'jscript', character='Genie')
        self.assertIn('ch.TTSModeID = "{11111111-2222-3333-4444-555555555555}";', js)
        self.assertIn('genie.acs', js)
        with self.assertRaises(ValueError):
            fxx.agent_snippet(m, 'python')
        with self.assertRaises(ValueError):
            fxx.agent_snippet(m, character='x"; evil')

    def test_dll_info_marker(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, 'FantasiaX.dll')
            with open(p, 'wb') as f:
                f.write(b'MZ...FantasiaX-backends: builtin+fxdsp...')
            self.assertTrue(fxx.dll_info(p)['fxdsp'])
            with open(p, 'wb') as f:
                f.write(b'MZ...FantasiaX-backends: builtin\0')
            self.assertFalse(fxx.dll_info(p)['fxdsp'])
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestInstallPlans(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dll = os.path.join(self.tmp, 'build', 'FantasiaX.dll')
        os.makedirs(os.path.dirname(self.dll))
        with open(self.dll, 'wb') as f:
            f.write(b'MZ fake FantasiaX-backends: builtin')
        self.state = os.path.join(self.tmp, 'state')
        self.patch = mock.patch.object(paths, 'install_state_dir', return_value=self.state)
        self.patch.start()
        self.cfg = fxx.FantasiaXConfig()
        self.cfg.add_mode('sam', chain=[{'effect': 'gain', 'db': -6}], name="Sam's (Fantasia X: Gain)")
        self.cfg.add_mode('truvoice_f1', chain=[], name='Wanda (Fantasia X)')

    def tearDown(self):
        self.patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_plan_and_scripts(self):
        target = os.path.join(self.tmp, 'Program Files', 'VoiceForge', 'FantasiaX')
        plan = fxx.plan_install(self.cfg, target_dir=target, dll=self.dll)
        self.assertEqual(plan.errors, [])
        acts = [s.action for s in plan.steps]
        self.assertEqual(acts[:3], [fxx.CHECK_STEP, 'copy', fxx.CONFIG_STEP])
        self.assertEqual(acts[-1], 'write-manifest')
        reg = {(r.key, r.name): r.value for r in plan.registry}
        self.assertEqual(reg[('Classes\\CLSID\\%s\\InprocServer32' % fxx.CLSID, '')], os.path.join(target, 'FantasiaX.dll'))
        self.assertEqual(reg[('Classes\\CLSID\\%s\\InprocServer32' % fxx.CLSID, 'ThreadingModel')], 'Apartment')
        self.assertEqual(reg[('Voice\\TextToSpeech\\Engine', fxx.ENGINE_NAME)], fxx.CLSID)
        self.assertFalse(any(r.key.startswith('Voice\\TextToSpeech\\Engine\\') for r in plan.registry),
                         'no mode-cache key may be created (speech.dll must ask the engine live)')
        cfg_written = json.loads(plan.steps[2].data)
        self.assertEqual([m['name'] for m in cfg_written['modes']], [m.name for m in self.cfg])
        self.assertIn('MS Agent: Character.TTSModeID', plan.describe())
        s = plan.write_script(os.path.join(self.tmp, 'install.ps1'))
        with open(s, encoding='utf-8-sig') as f:
            text = f.read()
        self.assertTrue(text.startswith('#Requires -RunAsAdministrator'))
        self.assertIn("Assert-Sha256 '%s'" % self.dll, text)
        self.assertIn("Set-Value 'Voice\\TextToSpeech\\Engine' '%s' '%s'" % (fxx.ENGINE_NAME, fxx.CLSID), text)
        self.assertIn("Remove-Key 'Voice\\TextToSpeech\\Engine\\%s'" % fxx.CLSID, text)
        self.assertIn("Sam''s (Fantasia X: Gain)", text)                     # quote escaped in the here-string
        self.assertIn('WOW6432Node', text)
        self.assertFalse(os.path.exists(target), 'writing a script must not install anything')
        self.assertFalse(os.path.exists(self.state))
        u = fxx.write_uninstall_script(plan, os.path.join(self.tmp, 'uninstall.ps1'))
        with open(u, encoding='utf-8-sig') as f:
            ut = f.read()
        self.assertIn("Remove-ItemProperty -LiteralPath $k -Name '%s'" % fxx.ENGINE_NAME, ut)
        self.assertIn("Remove-Key 'Classes\\CLSID\\%s'" % fxx.CLSID, ut)
        self.assertIn(os.path.join(target, 'FantasiaX.json'), ut)
        self.assertNotIn('Copy-Item', ut)
        _assert_ps_parses(self, s, u)

    def test_config_here_string_safe(self):
        self.cfg.update_mode("Sam's (Fantasia X: Gain)", description="line1\n'@ evil")
        plan = fxx.plan_install(self.cfg, target_dir=os.path.join(self.tmp, 't'), dll=self.dll)
        s = plan.write_script(os.path.join(self.tmp, 'i.ps1'))
        with open(s, encoding='utf-8-sig') as f:
            text = f.read()
        self.assertNotIn("\n'@ evil", text)          # JSON escapes the newline: no line can close the here-string
        for line in text.splitlines():
            self.assertFalse(line.lstrip().startswith("'@") and line.strip() != "'@", line)

    def test_plan_errors(self):
        plan = fxx.plan_install(fxx.FantasiaXConfig(), target_dir=self.tmp, dll=self.dll)
        self.assertTrue(any('no modes' in e for e in plan.errors))
        with self.assertRaises(InstallError):
            plan.write_script(os.path.join(self.tmp, 'x.ps1'))
        plan = fxx.plan_install(self.cfg, target_dir=self.tmp, dll=os.path.join(self.tmp, 'missing.dll'))
        self.assertTrue(any('missing' in e for e in plan.errors))
        bad = fxx.FantasiaXConfig([fxx.FantasiaXMode('{11111111-2222-3333-4444-555555555555}', 'X',
                                                     fxx.BaseVoice('msttssyn', SAM, dll=os.path.join(self.tmp, 'nope.dll')))])
        plan = fxx.plan_install(bad, target_dir=self.tmp, dll=self.dll)
        self.assertTrue(any('does not exist' in e for e in plan.errors))

    def test_generic_apply_refuses(self):
        from voiceforge import install
        plan = fxx.plan_install(self.cfg, target_dir=os.path.join(self.tmp, 't'), dll=self.dll)
        with self.assertRaises(InstallError):
            install.apply(plan, confirm=True)
        with self.assertRaises(InstallError):
            fxx.write_install_script(install.InstallPlan(kind='ms-install', item_id='x', target_dir=None), os.path.join(self.tmp, 'y.ps1'))

    @unittest.skipUnless(_fx_available(), 'voiceforge.fx not available')
    def test_write_scripts_for_the_starter_set(self):
        target = os.path.join(self.tmp, 'Program Files', 'VoiceForge', 'FantasiaX')
        out = os.path.join(self.tmp, 'scripts')
        with mock.patch.object(fxx, 'kit_dir', return_value=os.path.join(self.tmp, 'no kits')):
            inst, uninst, plan = fxx.write_scripts(fxx.starter_config(), out_dir=out, target_dir=target, dll=self.dll,
                                                   kits=False)
        styled = [m.name for m in fxx.starter_config() if fxx.needs_kit(m.chain)]
        self.assertEqual(len(styled), 3)                                 # Laughing, Deranged, Hysterical
        for name in styled:                                              # no kit rendered: each one is named
            self.assertTrue(any(repr(name) in w and 'syllable kit' in w for w in plan.warnings), name)
        self.assertEqual((os.path.basename(inst), os.path.basename(uninst)), ('Install-FantasiaX.ps1', 'Uninstall-FantasiaX.ps1'))
        with open(inst, encoding='utf-8-sig') as f:
            text = f.read()
        for m in fxx.starter_config():
            self.assertIn(m.mode_guid, text)
        self.assertIn('"notes"', text)                                   # sing melodies baked into the installed JSON
        self.assertFalse(os.path.exists(target), 'writing scripts must not install anything')
        self.assertFalse(os.path.exists(self.state))
        self.assertTrue(any('fxdsp' in w for w in plan.warnings))        # the fake DLL has no effect library
        with self.assertRaises(InstallError):
            fxx.write_scripts(fxx.FantasiaXConfig(), out_dir=out, target_dir=target, dll=self.dll)

    def test_uninstall_from_record(self):
        rec_dir = os.path.join(self.state, 'installed')
        os.makedirs(rec_dir)
        with open(os.path.join(rec_dir, 'fantasiax.json'), 'w', encoding='utf-8') as f:
            json.dump({'target_dir': os.path.join(self.tmp, 'Recorded'), 'modes': [{'name': 'A', 'guid': '{X}'}]}, f)
        plan = fxx.plan_uninstall()
        self.assertEqual(plan.target_dir, os.path.join(self.tmp, 'Recorded'))
        self.assertEqual(plan.modes, [{'name': 'A', 'guid': '{X}'}])
        self.assertEqual([s.action for s in plan.steps],
                         ['delete', 'delete', fxx.TREE_STEP, fxx.TREE_STEP, fxx.ENGINE_VALUE_STEP, fxx.KEY_STEP,
                          fxx.KEY_STEP, 'delete-manifest', fxx.EMPTY_DIR_STEP, fxx.EMPTY_DIR_STEP])
        p = fxx.write_uninstall_script(None, os.path.join(self.tmp, 'u.ps1'))
        self.assertTrue(os.path.isfile(p))

    def test_uninstall_order_and_cleanup(self):
        """review3: files are deleted (after an in-use check) before the registry is touched; the engine
        message is printed only when the value existed; empty folders the install made are removed."""
        state = os.path.join(self.tmp, 'ProgramData', 'VoiceForge')
        with mock.patch.object(paths, 'install_state_dir', return_value=state):
            target = os.path.join(self.tmp, 'Program Files (x86)', 'VoiceForge', 'FantasiaX')
            plan = fxx.plan_install(self.cfg, target_dir=target, dll=self.dll)
            u = fxx.write_uninstall_script(plan, os.path.join(self.tmp, 'u.ps1'))
        with open(u, encoding='utf-8-sig') as f:
            text = f.read()
        lines = text.splitlines()

        def first(pattern):
            hits = [i for i, l in enumerate(lines) if pattern in l and not l.lstrip().startswith('#')]
            self.assertTrue(hits, pattern)
            return hits[0]
        busy = first('if ($busy.Count -gt 0) { throw')
        del_dll = first("Remove-Item -LiteralPath '%s'" % os.path.join(target, 'FantasiaX.dll'))
        value = first("Remove-ItemProperty -LiteralPath $k -Name '%s'" % fxx.ENGINE_NAME)
        key = first("Remove-Key 'Classes\\CLSID\\%s'" % fxx.CLSID)
        record = first("Remove-Item -LiteralPath '%s'" % os.path.join(state, 'installed', 'fantasiax.json'))
        self.assertLess(busy, del_dll)
        self.assertLess(del_dll, value)
        self.assertLess(value, key)
        self.assertLess(key, record)
        self.assertNotIn('SilentlyContinue', lines[value])
        self.assertIn("($null -ne (Get-Item -LiteralPath $k).GetValue('%s'))" % fxx.ENGINE_NAME, lines[value])
        for d in (target, os.path.dirname(target), os.path.join(state, 'installed'), state):
            self.assertIn("Remove-EmptyDir '%s'" % d, text)
        self.assertGreater(first("Remove-EmptyDir '%s'" % os.path.dirname(target)), first("Remove-EmptyDir '%s'" % target))
        self.assertIn("Remove-Item -LiteralPath '%s' -Recurse -Force" % os.path.join(target, fxx.BASES_DIR), text)
        self.assertIn("Remove-Item -LiteralPath '%s' -Recurse -Force" % os.path.join(target, fxx.KITS_DIR), text)
        _assert_ps_parses(self, u)

    def test_uninstall_record_cannot_delete_outside_the_target(self):
        rec_dir = os.path.join(self.state, 'installed')
        os.makedirs(rec_dir)
        target = os.path.join(self.tmp, 'Recorded')
        outside = os.path.join(self.tmp, 'precious.dll')
        inside = os.path.join(target, 'bases', 'ABC', 'tv_x.dll')
        with open(os.path.join(rec_dir, 'fantasiax.json'), 'w', encoding='utf-8') as f:
            json.dump({'target_dir': target, 'files': [{'path': outside}, {'path': inside}, {'path': target},
                                                       {'path': 'relative.dll'}]}, f)
        plan = fxx.plan_uninstall()
        deleted = [s.dst for s in plan.steps if s.action == 'delete']
        self.assertIn(inside, deleted)
        self.assertNotIn(outside, deleted)
        self.assertNotIn(target, deleted)
        self.assertNotIn('relative.dll', deleted)


class TestBaseEnginesAndCrashGate(unittest.TestCase):
    """review3 findings: a private base engine (base.dll) is copied into the install folder and
    SHA-256 checked, and base engines with crash-tier values need confirm_crash=2 on every install path
    (library, scripts, CLI). The crash check itself is voiceforge.install.crash_findings; here it is
    replaced by a stand-in that flags files named *crash*, so these tests run without the engines."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dll = os.path.join(self.tmp, 'build', 'FantasiaX.dll')
        os.makedirs(os.path.dirname(self.dll))
        with open(self.dll, 'wb') as f:
            f.write(b'MZ fake FantasiaX-backends: builtin')
        self.state = os.path.join(self.tmp, 'state')
        self.target = os.path.join(self.tmp, 'Program Files', 'VoiceForge', 'FantasiaX')
        self.work = os.path.join(self.tmp, 'work')
        os.makedirs(self.work)
        from voiceforge import install
        self.install = install

        def fake(arg):
            files = [s.src for s in arg.steps if s.action == 'copy'] if isinstance(arg, install.InstallPlan) else list(arg)
            return ['%s: slot 1: f3_scale 60 crashes' % os.path.basename(f) for f in files
                    if f and 'crash' in os.path.basename(f).lower()]
        self.patches = [mock.patch.object(paths, 'install_state_dir', return_value=self.state),
                        mock.patch.object(install, 'crash_findings', side_effect=fake),
                        mock.patch.object(fxx, 'protected_roots', return_value=[os.path.join(self.tmp, 'Windows')])]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _file(self, *parts, data=b'MZ engine copy'):
        p = os.path.join(self.tmp, *parts)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'wb') as f:
            f.write(data)
        return p

    def _tv_config(self, name='tv_crash.dll'):
        dll = self._file('work', name)
        cfg = fxx.FantasiaXConfig()
        cfg.add_mode({'kind': 'truvoice', 'mode_guid': '{062B2E5A-E7DA-4CBF-9E23-3955D330C401}', 'dll': dll,
                      'clsid': '{062B2E5A-E7DA-4CBF-9E23-3955D330C4FF}'},
                     chain=[{'effect': 'gain', 'db': -3}], name='Crashy (Fantasia X: Gain)')
        return cfg, dll

    def test_crash_tier_base_needs_two_confirmations(self):
        cfg, dll = self._tv_config()
        self.assertTrue(fxx.crash_findings(cfg))
        for cc in (0, 1, True, 2.0, '2'):
            plan = fxx.plan_install(cfg, target_dir=self.target, dll=self.dll, confirm_crash=cc)
            self.assertTrue(any('crash' in e for e in plan.errors), cc)
            with self.assertRaises(InstallError):
                plan.write_script(os.path.join(self.tmp, 'x.ps1'))
            with self.assertRaises(InstallError):
                self.install.write_install_script(plan, os.path.join(self.tmp, 'x.ps1'))
        with self.assertRaises(InstallError):
            fxx.write_scripts(cfg, out_dir=os.path.join(self.tmp, 's'), target_dir=self.target, dll=self.dll)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 's', 'Install-FantasiaX.ps1')))
        # confirmed twice: allowed, with a warning
        with self.assertLogs('voiceforge.limits', 'WARNING'):
            plan = fxx.plan_install(cfg, target_dir=self.target, dll=self.dll, confirm_crash=2)
            self.assertEqual(plan.errors, [])
            self.assertTrue(any('crash' in w for w in plan.warnings))
            inst, uninst, plan = fxx.write_scripts(cfg, out_dir=os.path.join(self.tmp, 's'), target_dir=self.target,
                                                   dll=self.dll, confirm_crash=2)
        self.assertTrue(os.path.isfile(inst))
        self.assertFalse(os.path.exists(self.target), 'writing scripts must not install anything')

    def test_cleared_errors_cannot_bypass_the_gate(self):
        cfg, dll = self._tv_config()
        plan = fxx.plan_install(cfg, target_dir=self.target, dll=self.dll)
        self.assertTrue(plan.errors)
        plan.errors = []
        for write in (lambda: plan.write_script(os.path.join(self.tmp, 'a.ps1')),
                      lambda: fxx.write_install_script(plan, os.path.join(self.tmp, 'b.ps1')),
                      lambda: self.install.write_install_script(plan, os.path.join(self.tmp, 'c.ps1')),
                      lambda: self.install.write_install_script(plan, os.path.join(self.tmp, 'd.ps1'), confirm_crash=1)):
            with self.assertRaises(InstallError):
                write()
        self.assertEqual([f for f in os.listdir(self.tmp) if f.endswith('.ps1')], [])
        self.assertTrue(os.path.isfile(fxx.write_install_script(plan, os.path.join(self.tmp, 'e.ps1'), confirm_crash=2)))
        # a base engine used in place (protected folder) is checked too, not only copies
        win = self._file('Windows', 'lhsp', 'tv', 'vf_crash.dll')
        cfg.update_mode('Crashy (Fantasia X: Gain)', base=dict(cfg.modes[0].base.to_dict(), dll=win))
        plan = fxx.plan_install(cfg, target_dir=self.target, dll=self.dll)
        self.assertTrue(any('crash' in e for e in plan.errors))
        self.assertIn(fxx.VERIFY_STEP, [s.action for s in plan.steps])
        plan.errors = []
        with self.assertRaises(InstallError):
            fxx.write_install_script(plan, os.path.join(self.tmp, 'f.ps1'))

    def test_cli_install_script_needs_confirm_crash(self):
        cfg, dll = self._tv_config()
        cfg_path = fxx.save_config(cfg, os.path.join(self.work, 'FantasiaX.json'))
        out = os.path.join(self.tmp, 'cli')
        args = ['install-script', '--config', cfg_path, '--out-dir', out, '--target', self.target]
        quiet = (mock.patch.dict(os.environ, {'FANTASIAX_DLL': self.dll}), mock.patch('logging.basicConfig'),
                 mock.patch('sys.stdout'), mock.patch('sys.stderr'))
        with quiet[0], quiet[1], quiet[2], quiet[3]:
            with self.assertLogs('voiceforge.fantasiax', 'ERROR') as logs:
                self.assertEqual(fxx.main(args), 1)
                self.assertEqual(fxx.main(args + ['--confirm-crash', '1']), 1)
            self.assertTrue(all('crash' in r for r in logs.output))
            self.assertFalse(os.path.exists(os.path.join(out, 'Install-FantasiaX.ps1')))
            with self.assertLogs('voiceforge', 'INFO'):
                self.assertEqual(fxx.main(args + ['--confirm-crash', '2']), 0)
        self.assertTrue(os.path.isfile(os.path.join(out, 'Install-FantasiaX.ps1')))

    def test_voiceforge_cli_install_script_double_confirmation(self):
        """Round-3 release review: 'voiceforge fantasiax install-script' had no way to confirm a crash-tier
        base and refused with the library's 'confirm_crash=2'. It now takes --confirm-crash twice."""
        import contextlib
        import io
        from voiceforge import cli
        cfg, dll = self._tv_config()
        cfg_path = fxx.save_config(cfg, os.path.join(self.work, 'FantasiaX.json'))
        out = os.path.join(self.tmp, 'cli2')
        args = ['fantasiax', 'install-script', '--config', cfg_path, '--out-dir', out, '--target', self.target]

        def run(*extra):
            o, e = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
                rc = cli.main(args + list(extra))
            return rc, o.getvalue(), e.getvalue()
        with mock.patch.dict(os.environ, {'FANTASIAX_DLL': self.dll}):
            for extra in ((), ('--confirm-crash',)):
                rc, o, e = run(*extra)
                self.assertEqual(rc, 1, o + e)
                self.assertIn('known to crash', e)
                self.assertIn('--confirm-crash --confirm-crash', e)
                self.assertNotIn('confirm_crash', o + e)
                self.assertFalse(os.path.exists(os.path.join(out, 'Install-FantasiaX.ps1')))
            self.assertIn('given only once', e)
            rc, o, e = run('--confirm-crash', '--confirm-crash')
            self.assertEqual(rc, 0, o + e)
            self.assertIn('WARNING: you confirmed twice', e)
            self.assertIn('Uninstall-FantasiaX.ps1', e)
            self.assertIn('known to crash', o)                               # the plan's warning line
        self.assertTrue(os.path.isfile(os.path.join(out, 'Install-FantasiaX.ps1')))
        self.assertFalse(os.path.exists(self.target), 'writing scripts must not install anything')

    def test_base_dll_is_copied_hashed_and_listed(self):
        cfg, dll = self._tv_config('tv_peter.dll')
        plan = fxx.plan_install(cfg, target_dir=self.target, dll=self.dll)
        self.assertEqual(plan.errors, [])
        copies = [s for s in plan.steps if s.action == 'copy' and s.src == dll]
        self.assertEqual(len(copies), 1)
        dst = copies[0].dst
        self.assertEqual(os.path.dirname(os.path.dirname(dst)), os.path.join(self.target, fxx.BASES_DIR))
        self.assertEqual(os.path.basename(dst), 'tv_peter.dll')
        self.assertEqual(copies[0].sha256, fxx._sha256(dll))
        installed_cfg = json.loads(plan.config_text)
        self.assertEqual(installed_cfg['modes'][0]['base']['dll'], dst, 'the installed FantasiaX.json names the copy')
        self.assertEqual(cfg.modes[0].base.dll, dll, 'the working configuration is not changed')
        self.assertIn(dst, [f['path'] for f in plan.manifest['files']])
        self.assertEqual(plan.bases[0]['installed'], dst)
        self.assertTrue(plan.bases[0]['copied'])
        text = plan.describe()
        self.assertIn(dll, text)
        self.assertIn(dst, text)
        s = plan.write_script(os.path.join(self.tmp, 'i.ps1'))
        u = fxx.write_uninstall_script(plan, os.path.join(self.tmp, 'u.ps1'))
        with open(s, encoding='utf-8-sig') as f:
            it = f.read()
        self.assertIn("Copy-Item -LiteralPath '%s' -Destination '%s'" % (dll, dst), it)
        self.assertIn("Assert-Sha256 '%s' '%s'" % (dst, copies[0].sha256), it)
        self.assertLess(it.index("Copy-Item -LiteralPath '%s'" % dll), it.index('$config = '))
        with open(u, encoding='utf-8-sig') as f:
            ut = f.read()
        self.assertIn("Remove-Item -LiteralPath '%s' -Force" % dst, ut)
        self.assertFalse(os.path.exists(self.target))
        _assert_ps_parses(self, s, u)
        # two modes on the same engine copy share one copy
        cfg.add_mode(dict(cfg.modes[0].base.to_dict()), chain=[], name='Peter dry (Fantasia X)')
        plan = fxx.plan_install(cfg, target_dir=self.target, dll=self.dll)
        self.assertEqual(len([s for s in plan.steps if s.action == 'copy' and s.src == dll]), 1)
        self.assertEqual(plan.bases[0]['modes'], ['Crashy (Fantasia X: Gain)', 'Peter dry (Fantasia X)'])
        self.assertEqual({m['base']['dll'] for m in json.loads(plan.config_text)['modes']}, {dst})

    def test_msttssyn_copy_brings_its_voices(self):
        d = os.path.join(self.work, 'myvoices')
        ms = self._file('work', 'myvoices', 'msttssyn.dll')
        for n in ('Robo.vce', 'robo.cfg', 'notes.txt', 'Robo.vce.bak'):
            self._file('work', 'myvoices', n, data=n.encode())
        cfg = fxx.FantasiaXConfig()
        cfg.add_mode({'kind': 'msttssyn', 'mode_guid': '{3B5B1CE1-5C44-4A0E-9C55-3A7E9C3B0A11}', 'dll': ms},
                     chain=[], name='Robo (Fantasia X)')
        self.assertEqual([os.path.basename(f) for f in fxx.base_files(cfg.modes[0].base)],
                         ['msttssyn.dll', 'robo.cfg', 'Robo.vce'])
        plan = fxx.plan_install(cfg, target_dir=self.target, dll=self.dll)
        self.assertEqual(plan.errors, [])
        copied = {os.path.basename(s.src) for s in plan.steps if s.action == 'copy' and s.src.startswith(d)}
        self.assertEqual(copied, {'msttssyn.dll', 'robo.cfg', 'Robo.vce'})
        dsts = {os.path.dirname(s.dst) for s in plan.steps if s.action == 'copy' and s.src.startswith(d)}
        self.assertEqual(len(dsts), 1, 'the engine copy and its voices share one folder')
        # a crash-tier voice next to the engine copy blocks the install
        self._file('work', 'myvoices', 'crash.vce')
        plan = fxx.plan_install(cfg, target_dir=self.target, dll=self.dll)
        self.assertTrue(any('crash.vce' in e for e in plan.errors))

    def test_protected_base_is_used_in_place(self):
        win = self._file('Windows', 'lhsp', 'tv', 'vf_peter.dll')
        cfg = fxx.FantasiaXConfig()
        cfg.add_mode({'kind': 'truvoice', 'mode_guid': '{062B2E5A-E7DA-4CBF-9E23-3955D330C401}', 'dll': win,
                      'clsid': '{062B2E5A-E7DA-4CBF-9E23-3955D330C4FF}'}, chain=[], name='Peter (Fantasia X)')
        plan = fxx.plan_install(cfg, target_dir=self.target, dll=self.dll)
        self.assertEqual(plan.errors, [])
        self.assertFalse([s for s in plan.steps if s.action == 'copy' and s.src == win])
        ver = [s for s in plan.steps if s.action == fxx.VERIFY_STEP]
        self.assertEqual([(s.src, s.sha256) for s in ver], [(win, fxx._sha256(win))])
        self.assertEqual(json.loads(plan.config_text)['modes'][0]['base']['dll'], win)
        s = plan.write_script(os.path.join(self.tmp, 'i.ps1'))
        with open(s, encoding='utf-8-sig') as f:
            self.assertIn("Assert-Sha256 '%s'" % win, f.read())
        self.assertNotIn(win, [x.dst for x in fxx.plan_uninstall(self.target, _from_plan=plan).steps])

    def test_clsid_base_outside_protected_folders_is_refused(self):
        eng = self._file('work', 'other', 'engine.dll')
        cfg = fxx.FantasiaXConfig()
        cfg.add_mode({'kind': 'clsid', 'clsid': '{11111111-2222-3333-4444-555555555555}',
                      'mode_guid': '{11111111-2222-3333-4444-555555555556}', 'dll': eng}, chain=[], name='Other (Fantasia X)')
        plan = fxx.plan_install(cfg, target_dir=self.target, dll=self.dll)
        self.assertTrue(any('administrator' in e and eng in e for e in plan.errors), plan.errors)
        cfg.update_mode('Other (Fantasia X)', base=dict(cfg.modes[0].base.to_dict(), dll=self._file('Windows', 'x', 'engine.dll')))
        self.assertEqual(fxx.plan_install(cfg, target_dir=self.target, dll=self.dll).errors, [])

    def test_relative_base_dll_is_taken_from_the_config_folder(self):
        self._file('work', 'engines', 'tv_rel.dll')
        cfg = fxx.FantasiaXConfig()
        cfg.add_mode({'kind': 'truvoice', 'mode_guid': '{062B2E5A-E7DA-4CBF-9E23-3955D330C401}',
                      'dll': os.path.join('engines', 'tv_rel.dll'), 'clsid': '{062B2E5A-E7DA-4CBF-9E23-3955D330C4FF}'},
                     chain=[], name='Rel (Fantasia X)')
        path = fxx.save_config(cfg, os.path.join(self.work, 'FantasiaX.json'))
        loaded = fxx.load_config(path)
        self.assertEqual(loaded.problems(check_files=True), [])
        plan = fxx.plan_install(loaded, target_dir=self.target, dll=self.dll)
        self.assertEqual(plan.errors, [])
        self.assertEqual([os.path.basename(s.src) for s in plan.steps if s.action == 'copy'], ['FantasiaX.dll', 'tv_rel.dll'])
        self.assertTrue(os.path.isabs(json.loads(plan.config_text)['modes'][0]['base']['dll']))

    def test_agent_problem(self):
        cfg = fxx.FantasiaXConfig()
        m = cfg.add_mode('sam', chain=[{'effect': 'gain', 'db': -3}], name='Sam (Fantasia X: Quiet)')
        with mock.patch.object(fxx, 'installed', return_value=None):
            msg = fxx.agent_problem(m)
            self.assertIn('not installed', msg)
            self.assertNotIn('installed FantasiaX.json', msg)
        inst_dir = os.path.join(self.tmp, 'inst')
        cfg_path = os.path.join(inst_dir, 'FantasiaX.json')
        info = {'dll': os.path.join(inst_dir, 'FantasiaX.dll'), 'config': cfg_path, 'engine_value': fxx.CLSID}
        with mock.patch.object(fxx, 'installed', return_value=info):
            self.assertIn('FantasiaX.json', fxx.agent_problem(m))
            fxx.save_config(cfg, cfg_path)
            self.assertEqual(fxx.agent_problem(m), '')
            self.assertEqual(fxx.agent_problem(m.mode_guid), '')
            self.assertIn('is not in the installed', fxx.agent_problem('{11111111-2222-3333-4444-555555555555}'))
        with mock.patch.object(fxx, 'installed', return_value=dict(info, engine_value=None)):
            self.assertIn(fxx.ENGINE_NAME, fxx.agent_problem(m))


class TestCrashGateWithTruVoice(unittest.TestCase):
    """The review3 scenario with a real crash-tier TruVoice engine copy (needs the user's tv_enua.dll)."""

    def test_real_crash_tier_engine_copy(self):
        import voiceforge.tv as tv
        if not tv.stock_dll():
            self.skipTest('L&H TruVoice (stock tv_enua.dll) not available')
        from voiceforge.tv import engine as E
        tmp = tempfile.mkdtemp()
        try:
            d = E.TruVoiceDLL.load(tv.stock_dll())
            d.extreme = True
            d.set_param(1, 'f3_scale', 60)
            d.new_identity()
            dll = os.path.join(tmp, 'tv_hot.dll')
            d.save(dll, extreme=True)
            cfg = fxx.FantasiaXConfig()
            cfg.add_mode({'kind': 'truvoice', 'mode_guid': d.modes[1].guid, 'dll': dll, 'clsid': d.engine_clsid},
                         chain=[{'effect': 'gain', 'db': -3}], name='Hot (Fantasia X: Gain)')
            self.assertTrue(fxx.crash_findings(cfg))
            fake = os.path.join(tmp, 'FantasiaX.dll')
            with open(fake, 'wb') as f:
                f.write(b'MZ fake')
            with mock.patch.object(paths, 'install_state_dir', return_value=os.path.join(tmp, 'state')):
                target = os.path.join(tmp, 'target')
                plan = fxx.plan_install(cfg, target_dir=target, dll=fake)
                self.assertTrue(any('crash' in e for e in plan.errors))
                plan.errors = []
                with self.assertRaises(InstallError):
                    fxx.write_install_script(plan, os.path.join(tmp, 'i.ps1'))
                with self.assertLogs('voiceforge.limits', 'WARNING'):
                    ok = fxx.plan_install(cfg, target_dir=target, dll=fake, confirm_crash=2)
                self.assertEqual(ok.errors, [])
                self.assertTrue(any(s.action == 'copy' and s.src == dll for s in ok.steps))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def _fake_syllable(m, text, pitch=None, **kw):
    """A stand-in for one kit render (render() of a mode without effects): a short synthetic vowel
    at 0.9 x the engine pitch, at the base engine's rate (TruVoice 11025 Hz, else 22050 Hz)."""
    from types import SimpleNamespace
    from voiceforge.fx import measure as M
    sr = 11025 if m.base.kind == 'truvoice' else 22050
    v = np.asarray(M.synth_vowel(sr, float(pitch) * 0.9, 0.25), dtype=np.float64)
    pcm = np.round(v / np.max(np.abs(v)) * 16000.0).astype(np.int16)
    gap = np.zeros(sr // 40, np.int16)
    return SimpleNamespace(pcm=np.concatenate([gap, pcm, gap]), rate=sr)


@unittest.skipUnless(_fx_available(), 'voiceforge.fx not available')
class TestKits(unittest.TestCase):
    """The syllable kits of the emotion styles: rendered once per base voice into the work folder,
    named per mode in a preview's and the installed FantasiaX.json, copied by the install. No engine
    is needed: the kit renders are faked."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='vf_fxkit_')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for p in (mock.patch.object(fxx, 'kit_dir', return_value=os.path.join(self.tmp, 'kits')),
                  mock.patch.object(paths, 'install_state_dir', return_value=os.path.join(self.tmp, 'state'))):
            p.start()
            self.addCleanup(p.stop)
        self.renders = []
        from voiceforge.fx.emotion.kit import KIT_PITCHES, KIT_SYLLABLES
        self.n = len(KIT_PITCHES) * len(KIT_SYLLABLES)
        self.pitches = list(KIT_PITCHES)

    def fake_render(self, m, text, pitch=None, **kw):
        self.renders.append((m.base.mode_guid, text, pitch, kw.get('kit'), list(m.chain)))
        return _fake_syllable(m, text, pitch)

    def fake_dll(self, fxdsp=True):
        p = os.path.join(self.tmp, 'build', 'FantasiaX.dll')
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'wb') as f:
            f.write(b'MZ fake FantasiaX-backends: builtin' + (b'+fxdsp' if fxdsp else b'\0'))
        return p

    def test_mode_field(self):
        d = {'mode_guid': '{11111111-2222-3333-4444-555555555555}', 'name': 'X', 'chain': [{'effect': 'laughter'}],
             'base': {'kind': 'msttssyn', 'mode_guid': SAM}, 'kit': 'kits\\x.vfkit'}
        m = fxx.FantasiaXMode.from_dict(d)
        self.assertEqual(m.to_dict()['kit'], 'kits\\x.vfkit')
        self.assertEqual(m.resolved_kit(self.tmp), os.path.join(self.tmp, 'kits', 'x.vfkit'))
        self.assertNotIn('kit', fxx.FantasiaXMode.from_dict(dict(d, kit='')).to_dict())
        self.assertIsNone(fxx.FantasiaXMode.from_dict(dict(d, kit=None)).resolved_kit(self.tmp))
        self.assertEqual(m.problems(), [])
        m.kit = 'a\nb.vfkit'
        self.assertTrue(any('kit must be' in p for p in m.problems()))
        cfg = fxx.FantasiaXConfig([fxx.FantasiaXMode.from_dict(d)])
        self.assertEqual(cfg.update_mode('X', kit='other.vfkit').kit, 'other.vfkit')

    def test_kit_names(self):
        sam = fxx.BaseVoice('msttssyn', SAM)
        self.assertEqual(fxx.kit_name(sam), fxx.kit_name(fxx.BaseVoice('msttssyn', SAM.lower().strip('{}'))))
        self.assertRegex(fxx.kit_name(sam), r'^sam-[0-9A-F]{12}\.vfkit$')
        tv = fxx.BaseVoice('truvoice', TV_M1)
        self.assertTrue(fxx.kit_name(tv).startswith('truvoice_m1-'))
        self.assertNotEqual(fxx.kit_name(sam), fxx.kit_name(tv))
        self.assertTrue(fxx.kit_name(fxx.BaseVoice('msttssyn', '{11111111-2222-3333-4444-555555555555}')).startswith('voice-'))
        dll = os.path.join(self.tmp, 'tv_copy.dll')
        with open(dll, 'wb') as f:
            f.write(b'x')
        priv = fxx.BaseVoice('truvoice', TV_M1, dll=dll, clsid='{11111111-2222-3333-4444-555555555555}')
        first = fxx.kit_name(priv)
        self.assertNotEqual(first, fxx.kit_name(tv))                     # another engine copy: a kit of its own
        other = os.path.join(self.tmp, 'staged')
        os.makedirs(other)
        shutil.copyfile(dll, os.path.join(other, 'tv_copy.dll'))       # the same copy in another folder (a preview
        moved = fxx.BaseVoice('truvoice', TV_M1, dll=os.path.join(other, 'tv_copy.dll'), clsid=priv.clsid)
        self.assertEqual(fxx.kit_name(moved), first)                     # stages each voice anew): the same kit
        with open(dll, 'wb') as f:
            f.write(b'xy')
        self.assertNotEqual(fxx.kit_name(priv), first)                   # the copy changed
        ms_dll = os.path.join(other, 'msttssyn.dll')
        with open(ms_dll, 'wb') as f:
            f.write(b'engine')
        with open(os.path.join(other, 'voice.vce'), 'wb') as f:
            f.write(b'voice 1')
        mine = fxx.BaseVoice('msttssyn', '{11111111-2222-3333-4444-555555555555}', dll=ms_dll)
        before = fxx.kit_name(mine)
        with open(os.path.join(other, 'voice.vce'), 'wb') as f:
            f.write(b'voice 1, edited')
        self.assertNotEqual(fxx.kit_name(mine), before)                  # the voice next to the engine copy changed
        rel = fxx.BaseVoice('truvoice', TV_M1, dll='tv_copy.dll', clsid=priv.clsid)
        self.assertEqual(fxx.kit_name(rel, self.tmp), fxx.kit_name(priv))  # relative to the FantasiaX.json
        self.assertEqual(os.path.dirname(fxx.kit_path(sam)), os.path.join(self.tmp, 'kits'))

    def test_ensure_kit_renders_once(self):
        from voiceforge import fx
        cfg = fxx.FantasiaXConfig()
        m = cfg.add_mode('sam', chain=[{'effect': 'laughter'}], name='Sam (Fantasia X: test laugh)')
        self.assertIsNone(fxx.mode_kit(m))
        seen = []
        with mock.patch.object(fxx, 'render', side_effect=self.fake_render):
            p = fxx.ensure_kit(m, progress=lambda d, t: seen.append((d, t)))
            self.assertEqual(p, fxx.kit_path(m.base))
            self.assertEqual(len(self.renders), self.n)
            self.assertEqual((len(seen), seen[-1]), (self.n, (self.n, self.n)))
            self.assertTrue(all(r[3] is False and r[4] == [] for r in self.renders))   # dry, without a kit
            self.assertEqual(sorted({r[2] for r in self.renders}), self.pitches)
            self.assertEqual({r[0] for r in self.renders}, {SAM})
            kit = fx.Kit.load(p)
            self.assertEqual((kit.sr, len(kit)), (22050, self.n))
            self.assertEqual(fxx.mode_kit(m), p)
            self.assertEqual(fxx.ensure_kit(m), p)                       # cached: nothing rendered
            self.assertEqual(len(self.renders), self.n)
            with open(p, 'wb') as f:
                f.write(b'VFKT\x01\x00')                                 # damaged: rendered again
            self.assertIsNone(fxx.mode_kit(m))
            fxx.ensure_kit(m)
            self.assertEqual(len(self.renders), 2 * self.n)
            fxx.ensure_kit(m.base, force=True)
            self.assertEqual(len(self.renders), 3 * self.n)
        own = os.path.join(self.tmp, 'own.vfkit')
        shutil.copy(p, own)
        m.kit = own
        self.assertEqual((fxx.mode_kit(m), fxx.ensure_kit(m)), (own, own))   # the mode's own kit wins
        m.kit = os.path.join(self.tmp, 'missing.vfkit')
        self.assertEqual(fxx.mode_kit(m), p)                              # missing: the base voice's kit

    def test_ensure_kits_once_per_base(self):
        from voiceforge import fx
        cfg = fxx.FantasiaXConfig()
        cfg.add_mode('sam', chain=[{'effect': 'laughter'}], name='A')
        cfg.add_mode('sam', chain=[{'effect': 'crying', 'style': 'tearful'}, {'effect': 'echo'}], name='B')
        cfg.add_mode('truvoice_m1', chain=[{'effect': 'deranged', 'style': 'manic'}], name='C')
        cfg.add_mode('mary', chain=[{'effect': 'echo'}], name='D')
        cfg.add_mode('mike', chain=[{'effect': 'crying', 'intensity': 80}], name='E')     # 1.0.0: classic
        seen = []
        with mock.patch.object(fxx, 'render', side_effect=self.fake_render):
            got = fxx.ensure_kits(cfg, progress=lambda d, t: seen.append((d, t)))
        self.assertEqual(sorted(got), ['A', 'B', 'C'])
        self.assertEqual(len(self.renders), 2 * self.n)
        self.assertEqual(got['A'], got['B'])
        self.assertNotEqual(got['A'], got['C'])
        self.assertEqual(seen[-1], (2 * self.n, 2 * self.n))
        self.assertEqual(fx.Kit.load(got['C']).sr, 11025)

    def test_preview_names_the_kit(self):
        """render() names the kit with an absolute path in the preview's FantasiaX.json; kit=False or a
        chain without an emotion style leaves it out."""
        from voiceforge import fx
        from voiceforge.engines import sapi4
        from voiceforge.errors import EngineError
        dll = self.fake_dll()
        cfg = fxx.FantasiaXConfig()
        cfg.path = os.path.join(self.tmp, 'cfg', 'FantasiaX.json')
        m = cfg.add_mode('sam', chain=[{'effect': 'laughter', 'style': 'belly laugh'}], name='Sam (Fantasia X: test kit)')
        plain = cfg.add_mode('sam', chain=[{'effect': 'echo'}], name='Sam (Fantasia X: test echo)', )
        plain.kit = 'kits\\ignored.vfkit'
        with mock.patch.object(fxx, 'render', side_effect=self.fake_render):
            kit = fxx.ensure_kit(m)
        seen = []

        def fake_run(args, **kw):
            with open(kw['env']['FANTASIAX_CONFIG'], encoding='utf-8') as f:
                seen.append(json.load(f)['modes'][0])
            raise subprocess.TimeoutExpired(args, 1)

        with mock.patch.object(sapi4, 'exe_path', return_value=os.path.join(self.tmp, 'sapi4render.exe')), \
                mock.patch.object(fxx, '_registered', return_value='msttssyn.dll'), \
                mock.patch.object(fxx.subprocess, 'run', side_effect=fake_run):
            other = os.path.join(self.tmp, 'other.vfkit')
            for mode, k in ((m, True), (m, False), (m, other), (plain, True)):
                with self.assertRaises(EngineError):
                    fxx.render(cfg, 'Hello.', mode=mode.name, dll=dll, events=False, kit=k)
        self.assertEqual([s.get('kit') for s in seen], [kit, None, other, None])
        self.assertTrue(os.path.isabs(seen[0]['kit']))
        self.assertEqual(len(fx.Kit.load(seen[0]['kit'])), self.n)

    def test_install_copies_the_kits(self):
        from voiceforge import fx
        dll = self.fake_dll()
        cfg = fxx.FantasiaXConfig()
        cfg.add_mode('sam', chain=[{'effect': 'laughter'}], name='A')
        cfg.add_mode('sam', chain=[{'effect': 'crying', 'style': 'tearful'}], name='B')
        cfg.add_mode('mary', chain=[{'effect': 'hysterical', 'style': 'giggle fit'}], name='C')
        d = cfg.add_mode('mike', chain=[{'effect': 'echo'}], name='D')
        d.kit = 'kits\\not-needed.vfkit'
        e = cfg.add_mode('truvoice_m1', chain=[{'effect': 'laughter', 'style': 'belly laugh'}], name='E')
        with mock.patch.object(fxx, 'render', side_effect=self.fake_render):
            sam_kit = fxx.ensure_kit(cfg.mode('A'))
            # E brings its own kit whose file name is the same as Sam's
            own = os.path.join(self.tmp, 'own', os.path.basename(sam_kit))
            os.makedirs(os.path.dirname(own))
            k = fx.Kit(11025)
            k.add('ha', 120, _fake_syllable(e, 'hah', 120).pcm[300:2500], 108.0)
            k.save(own)
            e.kit = own
            target = os.path.join(self.tmp, 'Program Files', 'VoiceForge', 'FantasiaX')
            plan = fxx.plan_install(cfg, target_dir=target, dll=dll)
            self.assertEqual(plan.errors, [])
            kd = os.path.join(target, fxx.KITS_DIR)
            copies = [s for s in plan.steps if s.action == 'copy' and os.path.dirname(s.dst) == kd]
            self.assertEqual([s.src for s in copies], [sam_kit, own])          # A and B share Sam's kit
            self.assertEqual(copies[0].sha256, fxx._sha256(sam_kit))
            rows = {r['name']: r for r in json.loads(plan.config_text)['modes']}
            self.assertEqual(rows['A']['kit'], 'kits\\' + os.path.basename(sam_kit))
            self.assertEqual(rows['B']['kit'], rows['A']['kit'])
            self.assertNotIn('kit', rows['C'])                                  # not rendered yet: a warning
            self.assertNotIn('kit', rows['D'])                                  # no style: no kit
            stem = os.path.splitext(os.path.basename(sam_kit))[0]
            self.assertRegex(rows['E']['kit'], r'^kits\\%s-[0-9A-F]{8}\.vfkit$' % re.escape(stem))
            self.assertEqual(os.path.basename(copies[1].dst), rows['E']['kit'][5:])
            self.assertTrue(any("'C'" in w and 'syllable kit' in w for w in plan.warnings), plan.warnings)
            self.assertEqual([(x['modes'], x['installed']) for x in plan.kits],
                             [(['A', 'B'], copies[0].dst), (['E'], copies[1].dst)])
            self.assertEqual(sorted(f['path'] for f in plan.manifest['files'] if os.path.dirname(f['path']) == kd),
                             sorted(s.dst for s in copies))
            self.assertEqual(fxx._plan_files(plan), [])                         # kits are not engine files
            s = plan.write_script(os.path.join(self.tmp, 'i.ps1'))
            with open(s, encoding='utf-8-sig') as f:
                text = f.read()
            self.assertIn("Copy-Item -LiteralPath '%s' -Destination '%s' -Force" % (sam_kit, copies[0].dst), text)
            u = fxx.write_uninstall_script(plan, os.path.join(self.tmp, 'u.ps1'))
            with open(u, encoding='utf-8-sig') as f:
                ut = f.read()
            self.assertIn("Remove-Item -LiteralPath '%s' -Force" % copies[0].dst, ut)
            self.assertIn("Remove-Item -LiteralPath '%s' -Recurse -Force" % kd, ut)
            _assert_ps_parses(self, s, u)
            # writing the scripts renders the missing kit (Mary's) first
            n0 = len(self.renders)
            inst, uninst, plan2 = fxx.write_scripts(cfg, out_dir=os.path.join(self.tmp, 's'), target_dir=target, dll=dll)
            self.assertEqual(len(self.renders) - n0, self.n)
            self.assertEqual({r[0] for r in self.renders[n0:]}, {fxx.stock_base('mary')['mode_guid']})
            self.assertEqual(len(plan2.kits), 3)
            self.assertFalse(any('syllable kit' in w for w in plan2.warnings), plan2.warnings)
            self.assertFalse(os.path.exists(target), 'writing scripts must not install anything')
            fxx.write_scripts(cfg, out_dir=os.path.join(self.tmp, 's'), target_dir=target, dll=dll)
            self.assertEqual(len(self.renders) - n0, self.n)                    # nothing left to render


# =============================================================================================
# with the real engines
# =============================================================================================
def _engines_ok() -> bool:
    if os.name != 'nt' or not fxx.dll_path(build=False):
        return False
    from voiceforge.engines import sapi4
    return sapi4.available()


@unittest.skipUnless(_engines_ok(), 'needs Windows, tools/fantasiax/FantasiaX.dll, sapi4render.exe and the MS engine')
class TestEngine(unittest.TestCase):
    """Phase-1 proofs (docs/formats/fantasiax.md section 6) on Microsoft Sam; the build_tmp
    harness covers all engines."""

    @classmethod
    def setUpClass(cls):
        from voiceforge.engines import sapi4
        cls.sapi4 = sapi4
        try:
            cls.base = sapi4.render(TEXT, voice=SAM if sapi4.runtime_installed() else 'Sam', events=True)
        except Exception as e:                         # noqa: BLE001
            raise unittest.SkipTest('base engine cannot render: %s' % e)
        cls.cfg = fxx.FantasiaXConfig()
        cls.pass_mode = cls.cfg.add_mode('sam', chain=[], name='Sam (Fantasia X: test pass)')
        cls.lat_mode = cls.cfg.add_mode('sam', chain=[{'effect': 'latency_test', 'samples': 777}], name='Sam (Fantasia X: test latency)')
        cls.gain_mode = cls.cfg.add_mode('sam', chain=[{'effect': 'gain', 'db': -6.0206}], name='Sam (Fantasia X: test gain)')

    @staticmethod
    def _positioned(ev):
        keys = {'Visual': ('ipa', 'engine', 'mouth'), 'WordPosition': ('byte_offset',), 'BookMark': ('mark',)}
        return [(e['src'], e['type'], e.get('stream_pos'), e.get('qTimeStamp'), tuple(json.dumps(e.get(k), sort_keys=True) for k in keys.get(e['type'], ())))
                for e in ev['events'] if e['src'] in ('tts', 'buf') and e.get('stream_pos') is not None]

    @staticmethod
    def _stream_positions(ev):
        """Visual / WordPosition / BookMark at their exact stream positions (``stream_pos``: the
        raising bookmark's byte offset for TruVoice, whose qTimeStamp varies between runs of the
        engine itself; the exact qTimeStamp for Microsoft voices)."""
        keys = {'Visual': ('ipa', 'engine', 'mouth'), 'WordPosition': ('byte_offset',), 'BookMark': ('mark',)}
        return [(e['src'], e['type'], e.get('stream_pos')) + tuple(json.dumps(e.get(k), sort_keys=True) for k in keys[e['type']])
                for e in ev['events'] if e['src'] in ('tts', 'buf') and e['type'] in keys]

    def test_lists_modes_without_registry(self):
        exe = self.sapi4.exe_path()
        d = tempfile.mkdtemp()
        try:
            p = fxx.save_config(self.cfg, os.path.join(d, 'FantasiaX.json'))
            r = subprocess.run([exe, 'list', '--json', '--engine-dll', fxx.dll_path(build=False), '--engine-clsid', fxx.CLSID],
                               capture_output=True, env=dict(os.environ, FANTASIAX_CONFIG=p), timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr.decode(errors='replace'))
            modes = json.loads(r.stdout.decode('utf-8'))['modes']
        finally:
            shutil.rmtree(d, ignore_errors=True)
        self.assertEqual(sorted(m['gModeID'].upper() for m in modes), sorted(m.mode_guid for m in self.cfg))
        for m in modes:
            self.assertEqual(m['gEngineID'].upper(), fxx.CLSID)
            self.assertEqual(m['szProductName'], 'Fantasia X')
            feat = m['dwFeatures'] if isinstance(m['dwFeatures'], int) else int(m['dwFeatures'], 0)
            self.assertFalse(feat & 0x4000, 'Fantasia X modes must not be PREFERRED')
            self.assertTrue(m['szStyle'].endswith('(Fantasia X)'))

    def test_pass_through_identical(self):
        r = fxx.render(self.cfg, TEXT, mode=self.pass_mode.name)
        self.assertTrue(np.array_equal(r.pcm, self.base.pcm))
        self.assertEqual(self._positioned(r.events), self._positioned(self.base.events))

    def test_latency_compensation(self):
        """A 777-sample delay chain: identical PCM, every Visual/WordPosition/BookMark at the same position."""
        r = fxx.render(self.cfg, TEXT, mode=self.lat_mode.mode_guid)
        self.assertTrue(np.array_equal(r.pcm, self.base.pcm))
        self.assertEqual(self._positioned(r.events), self._positioned(self.base.events))
        self.assertEqual([b['mark'] for b in self.sapi4.bookmarks(r)], [7])

    def test_chain_processes_audio(self):
        r = fxx.render(self.cfg, TEXT, mode=self.gain_mode.name)
        a = self.base.pcm.astype(np.float64) * 10 ** (-6.0206 / 20)
        want = np.where(a < 0, np.ceil(a - 0.5), np.floor(a + 0.5)).astype(np.int16)
        self.assertTrue(np.array_equal(r.pcm, want))

    def test_live_effects_match_reference(self):
        """Phase 2: fxdsp effects run live; the audio equals voiceforge.fx.apply() on the dry engine
        output and every lip-sync / word / bookmark event keeps its position (latency compensated)."""
        if not fxx.dll_info(fxx.dll_path(build=False))['fxdsp'] or not _fx_available():
            self.skipTest('this FantasiaX.dll was built without fxdsp (or voiceforge.fx is missing)')
        from voiceforge import fx
        cfg = fxx.FantasiaXConfig()
        for chain in ([{'effect': 'vibrato', 'depth': 80, 'rate': 5.5}], [{'effect': 'echo'}]):
            m = cfg.add_mode('sam', chain=chain)
            r = fxx.render(cfg, TEXT, mode=m.name)
            ref = fx.apply(self.base.pcm, self.base.rate, chain)
            self.assertEqual(len(r.pcm), len(self.base.pcm))
            self.assertTrue(np.array_equal(r.pcm, ref), '%s differs from voiceforge.fx.apply' % chain[0]['effect'])
            self.assertEqual(self._positioned(r.events), self._positioned(self.base.events))
        self.assertGreater(fxx.chain_latency([{'effect': 'vibrato'}], 22050), 0)   # the compensation was exercised

    def test_dry_render_is_refused(self):
        """A chain that needs fxdsp on a DLL built without it: EngineError instead of a silent dry voice."""
        if fxx.dll_info(fxx.dll_path(build=False))['fxdsp'] or not _fx_available():
            self.skipTest('this FantasiaX.dll has fxdsp (or voiceforge.fx is missing)')
        from voiceforge.errors import EngineError
        cfg = fxx.FantasiaXConfig()
        m = cfg.add_mode('sam', chain=[{'effect': 'vibrato'}], name='Sam (Fantasia X: dry test)')
        with self.assertRaises(EngineError):
            fxx.render(cfg, 'Hello.', mode=m.name)
        r = fxx.render(cfg, 'Hello.', mode=m.name, allow_dry=True, events=False)
        self.assertGreater(len(r.pcm), 0)

    def test_attributes_pass_through(self):
        r = fxx.render(self.cfg, TEXT, mode=self.lat_mode.name, pitch='x1.25', speed='x0.8', volume='x0.5')
        b = self.sapi4.render(TEXT, voice=SAM if self.sapi4.runtime_installed() else 'Sam', events=True,
                              pitch='x1.25', speed='x0.8', volume='x0.5')
        self.assertTrue(np.array_equal(r.pcm, b.pcm))
        self.assertEqual(r.events['attribute_sets'], b.events['attribute_sets'])
        self.assertEqual(self._positioned(r.events), self._positioned(b.events))

    def test_bundled_starter_set_lists(self):
        """With no FANTASIAX_CONFIG the DLL reads the FantasiaX.json next to it: the starter set."""
        if not os.path.isfile(fxx.bundled_config_path()) or not _fx_available():
            self.skipTest('no bundled FantasiaX.json (or voiceforge.fx missing)')
        env = {k: v for k, v in os.environ.items() if k != 'FANTASIAX_CONFIG'}
        r = subprocess.run([self.sapi4.exe_path(), 'list', '--json', '--engine-dll', fxx.dll_path(build=False),
                            '--engine-clsid', fxx.CLSID], capture_output=True, env=env, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr.decode(errors='replace'))
        listed = sorted(m['gModeID'].upper() for m in json.loads(r.stdout.decode('utf-8'))['modes'])
        self.assertEqual(listed, sorted(m.mode_guid for m in fxx.load_config(fxx.bundled_config_path())))

    def _live_matrix(self, base_key, items, text):
        """Render every (label, chain) through Fantasia X on a base voice (4 at a time) and compare
        with fx.apply(dry render) and the dry event positions. Returns the failures."""
        import concurrent.futures as cf
        from voiceforge import fx
        b = fxx.stock_base(base_key)
        kw = {'engine_dll': fxx._registered(fxx.TRUVOICE_ENGINE_CLSID)} if b['kind'] == 'truvoice' else {}
        dry = self.sapi4.render(text, voice=b['mode_guid'] if self.sapi4.runtime_installed() else b['label'], events=True, **kw)

        def one(item):
            label, chain = item
            cfg = fxx.FantasiaXConfig()
            m = cfg.add_mode(base_key, chain=chain, name='%s (Fantasia X: test %s)' % (base_key, label), extreme=True)
            r = fxx.render(cfg, text, mode=m.name)
            p = _parity_problem(r.pcm, fx.apply(dry.pcm, dry.rate, fxx.normalize_chain(chain), seed=m.seed),
                                chain, dry.rate)
            if self._stream_positions(r.events) != self._stream_positions(dry.events):
                p += ' events moved'
            if np.array_equal(r.pcm, dry.pcm):
                p += ' no audible change'
            return '%s: %s' % (label, p) if p else ''
        with cf.ThreadPoolExecutor(4) as ex:
            return [x for x in ex.map(one, items) if x]

    @unittest.skipIf(FAST, 'slow (VOICEFORGE_FAST=1)')
    def test_every_effect_and_preset_live_on_sam(self):
        """Every voiceforge.fx effect (audible settings) and preset runs live through FantasiaX.dll on
        Sam: output == fx.apply(dry Sam) within the parity tolerance, every lip-sync / word / bookmark
        event at its dry position (the latency compensation)."""
        if not fxx.dll_info(fxx.dll_path(build=False))['fxdsp'] or not _fx_available():
            self.skipTest('this FantasiaX.dll was built without fxdsp (or voiceforge.fx is missing)')
        from voiceforge import fx
        audible = {'pitch_shift': {'semitones': 5.0}, 'eq': {'low_gain': 6.0, 'high_gain': 9.0, 'highcut': 6000.0}}
        items = [('effect ' + n, streaming_chain([dict({'effect': n}, **audible.get(n, {}))])) for n in fx.EFFECTS]
        items = [it for it in items if it[1]]
        items += [('preset ' + n, fx.preset_chain(n)) for n in fx.PRESETS if not fx.changes_length(fx.preset_chain(n))]
        self.assertEqual(self._live_matrix('sam', items, TEXT), [])

    def _style_matrix(self, base_key):
        """Every emotion style preset through Fantasia X on a base voice (4 at a time), each with the kit
        VoiceForge rendered for that voice, against fx.apply_ex(dry render, the same kit): the PCM within
        the live tolerance and every positioned event at its mapped position. Returns the failures."""
        import concurrent.futures as cf
        from voiceforge import fx
        b = fxx.stock_base(base_key)
        kw = {'engine_dll': fxx._registered(fxx.TRUVOICE_ENGINE_CLSID)} if b['kind'] == 'truvoice' else {}
        dry = self.sapi4.render(TEXT, voice=b['mode_guid'] if self.sapi4.runtime_installed() else b['label'], events=True, **kw)
        probe = fxx.FantasiaXConfig().add_mode(base_key, chain=[{'effect': 'laughter'}], name='kit')
        kit = fxx.ensure_kit(probe)                    # rendered once here; every render below finds it
        self.assertEqual(fxx.mode_kit(probe), kit)
        dpos = self._stream_positions(dry.events)
        items = [(n, fx.preset_chain(n)) for n in fx.PRESETS if fx.changes_length(fx.preset_chain(n))]
        self.assertEqual(len(items), 12)
        x = dry.pcm.astype(np.float64) / 32768.0                 # the kit is used: it changes the laughs
        laugh = fxx.normalize_chain(fx.preset_chain('Laughing'))
        self.assertFalse(np.array_equal(fx.apply_ex(x, dry.rate, laugh, text=TEXT, kit=kit)[0],
                                        fx.apply_ex(x, dry.rate, laugh, text=TEXT)[0]))

        def one(item):
            label, chain = item
            cfg = fxx.FantasiaXConfig()
            m = cfg.add_mode(base_key, chain=chain, name='%s (Fantasia X: test %s)' % (base_key, label))
            r = fxx.render(cfg, TEXT, mode=m.name)
            y, pm = fx.apply_ex(dry.pcm.astype(np.float64) / 32768.0, dry.rate, fxx.normalize_chain(chain), seed=m.seed,
                                text=TEXT, kit=kit)
            p = _parity_problem(r.pcm, fx.to_int16(y), chain, dry.rate)
            want = [(s, t, None if sp is None else 2 * pm.map_pos(sp // 2)) + tuple(rest) for (s, t, sp, *rest) in dpos]
            if self._stream_positions(r.events) != want:
                p += ' events not at their mapped positions'
            if len(r.pcm) == len(dry.pcm):
                p += ' same length as the dry line'
            return '%s: %s' % (label, p) if p else ''
        with cf.ThreadPoolExecutor(4) as ex:
            return [x for x in ex.map(one, items) if x]

    @unittest.skipIf(FAST, 'slow (VOICEFORGE_FAST=1)')
    def test_emotion_styles_live_on_sam(self):
        """Whole-utterance mode: the 12 emotion styles run live through FantasiaX.dll on Sam with Sam's
        kit, equal to fx.apply_ex of the dry line, events moved through the position map."""
        if not fxx.dll_info(fxx.dll_path(build=False))['fxdsp'] or not _fx_available():
            self.skipTest('this FantasiaX.dll was built without fxdsp (or voiceforge.fx is missing)')
        self.assertEqual(self._style_matrix('sam'), [])

    @unittest.skipIf(FAST, 'slow (VOICEFORGE_FAST=1)')
    def test_emotion_styles_live_on_truvoice(self):
        if not fxx._registered(fxx.TRUVOICE_ENGINE_CLSID):
            self.skipTest('L&H TruVoice not installed')
        if not fxx.dll_info(fxx.dll_path(build=False))['fxdsp'] or not _fx_available():
            self.skipTest('this FantasiaX.dll was built without fxdsp (or voiceforge.fx is missing)')
        self.assertEqual(self._style_matrix('truvoice_m1'), [])

    @unittest.skipIf(FAST, 'slow (VOICEFORGE_FAST=1)')
    def test_utterances_on_one_central(self):
        """MS Agent keeps one central per character: three utterances with an emotion style, each with
        its own text and length, then an AudioReset in the middle of the first; the rest stay exact."""
        probe = os.path.join(paths.TOOLS_DIR, 'fantasiax', 'test', 'fxprobe.exe')
        dll = fxx._registered(fxx.MS_ENGINE_CLSID)
        if not os.path.isfile(probe) or not dll:
            self.skipTest('fxprobe.exe or the registered MS engine missing')
        if not fxx.dll_info(fxx.dll_path(build=False))['fxdsp'] or not _fx_available():
            self.skipTest('this FantasiaX.dll was built without fxdsp (or voiceforge.fx is missing)')
        from voiceforge import fx
        d = tempfile.mkdtemp()
        try:
            cfg = fxx.FantasiaXConfig()
            m = cfg.add_mode('sam', preset='Crying', name='Sam (Fantasia X: test utterances)')
            p = fxx.save_config(cfg, os.path.join(d, 'FantasiaX.json'))
            texts = ['Hello there, how are you?', r'I am fine. \Mrk=3\ Thank you, really.', 'Goodbye!']
            files = []
            for i, t in enumerate(texts):
                files.append(os.path.join(d, 't%d.txt' % i))
                with open(files[-1], 'w', encoding='utf-8') as f:
                    f.write(t)

            def run(dllp, clsid, voice, tag, reset=0):
                args = [probe, 'speak', '--engine-dll', dllp, '--engine-clsid', clsid, '--voice', voice, '--out', os.path.join(d, tag)]
                for t in files:
                    args += ['--text-file', t]
                if reset:
                    args += ['--reset-after', str(reset)]
                r = subprocess.run(args, capture_output=True, env=dict(os.environ, FANTASIAX_CONFIG=p), timeout=300)
                self.assertEqual(r.returncode, 0, r.stderr.decode(errors='replace'))
                out = json.loads(r.stdout.decode('utf-8'))
                out['pcm'] = [np.fromfile(os.path.join(d, '%s%d.pcm' % (tag, i)), '<i2') for i in range(len(files))]
                return out
            b = run(dll, fxx.MS_ENGINE_CLSID, SAM, 'b')
            f = run(fxx.dll_path(build=False), fxx.CLSID, m.mode_guid, 'f')
            self.assertEqual(f['status'], ['done'] * 3)
            posk = ('Visual', 'WordPosition', 'BookMark')
            for i, t in enumerate(texts):
                y, pm = fx.apply_ex(b['pcm'][i].astype(np.float64) / 32768.0, 22050, fxx.normalize_chain(m.chain),
                                    seed=m.seed, text=t)
                self.assertEqual(_parity_problem(f['pcm'][i], fx.to_int16(y), m.chain, 22050), '', 'utterance %d' % i)
                db, wb = 2 * sum(len(q) for q in b['pcm'][:i]), 2 * sum(len(q) for q in f['pcm'][:i])
                want = [(e[1], e[2], wb + 2 * pm.map_pos((e[3] - db) // 2) if e[3] >= 0 else e[3], e[5])
                        for e in b['events'] if e[0] == i and e[2] in posk and e[1] != 'app']
                got = [(e[1], e[2], e[3], e[5]) for e in f['events'] if e[0] == i and e[2] in posk and e[1] != 'app']
                self.assertEqual(got, want, 'utterance %d' % i)
            r = run(fxx.dll_path(build=False), fxx.CLSID, m.mode_guid, 'r', reset=5)
            for i in (1, 2):
                y, _ = fx.apply_ex(b['pcm'][i].astype(np.float64) / 32768.0, 22050, fxx.normalize_chain(m.chain),
                                   seed=m.seed, text=texts[i])
                self.assertEqual(_parity_problem(r['pcm'][i], fx.to_int16(y), m.chain, 22050), '', 'after the reset, %d' % i)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    @unittest.skipIf(FAST, 'slow (VOICEFORGE_FAST=1)')
    def test_every_preset_live_on_truvoice(self):
        if not fxx._registered(fxx.TRUVOICE_ENGINE_CLSID):
            self.skipTest('L&H TruVoice not installed')
        if not fxx.dll_info(fxx.dll_path(build=False))['fxdsp'] or not _fx_available():
            self.skipTest('this FantasiaX.dll was built without fxdsp (or voiceforge.fx is missing)')
        from voiceforge import fx
        items = [('preset ' + n, fx.preset_chain(n)) for n in fx.PRESETS if not fx.changes_length(fx.preset_chain(n))]
        self.assertEqual(self._live_matrix('truvoice_m1', items, TEXT), [])

    def test_lip_sync_energy_alignment(self):
        """Independent of the reference: around every phone start (a Visual event) the processed
        audio's energy envelope lines up with the dry engine audio (median local lag within 10 ms),
        while the same audio WITHOUT the latency compensation would lag by about the chain latency."""
        if not fxx.dll_info(fxx.dll_path(build=False))['fxdsp'] or not _fx_available():
            self.skipTest('this FantasiaX.dll was built without fxdsp (or voiceforge.fx is missing)')
        from voiceforge import fx
        cfg = fxx.FantasiaXConfig()
        m = cfg.add_mode('sam', preset='Robot monotone in A', name='Sam (Fantasia X: test lip-sync)')
        r = fxx.render(cfg, TEXT, mode=m.name)
        lat = fxx.chain_latency(m.chain, r.rate)
        self.assertGreater(lat, 1000)
        late = np.concatenate([np.zeros(lat, np.int16), r.pcm[:-lat]])
        lag = np.median(_local_lags_ms(self.base.events, self.base.pcm, r.pcm, r.rate))
        lag_late = np.median(_local_lags_ms(self.base.events, self.base.pcm, late, r.rate))
        self.assertLessEqual(abs(lag), 10.0)
        self.assertAlmostEqual(lag_late, lat * 1000.0 / r.rate, delta=10.0)

    @unittest.skipIf(FAST, 'slow (VOICEFORGE_FAST=1)')
    def test_agent_path_with_effects(self):
        """MS Agent's call sequence (fxprobe agentsim: speech.dll's enumerator, ITTSAttributesA speed
        and pitch, buffer notifications) with a real effect chain: PCM == fx.apply(base on the same
        path), every positioned event identical."""
        probe = os.path.join(paths.TOOLS_DIR, 'fantasiax', 'test', 'fxprobe.exe')
        dll = fxx._registered(fxx.MS_ENGINE_CLSID)
        if not os.path.isfile(probe) or not dll:
            self.skipTest('fxprobe.exe or the registered MS engine missing')
        if not fxx.dll_info(fxx.dll_path(build=False))['fxdsp'] or not _fx_available():
            self.skipTest('this FantasiaX.dll was built without fxdsp (or voiceforge.fx is missing)')
        from voiceforge import fx
        d = tempfile.mkdtemp()
        try:
            cfg = fxx.FantasiaXConfig()
            m = cfg.add_mode('sam', preset='Chipmunk chorus', name='Sam (Fantasia X: test agent)')
            p = fxx.save_config(cfg, os.path.join(d, 'FantasiaX.json'))
            tf = os.path.join(d, 't.txt')
            with open(tf, 'w', encoding='utf-8') as f:
                f.write(r'Hello, I am your assistant. \Pau=250\ Shall we start?')

            def sim(dllp, clsid, voice, tag):
                a = [probe, 'agentsim', '--engine-dll', dllp, '--engine-clsid', clsid, '--voice', voice, '--text-file', tf,
                     '--sink', 'custom', '--out', os.path.join(d, tag + '_'), '--speed', '170', '--pitch', '110']
                r = subprocess.run(a, capture_output=True, env=dict(os.environ, FANTASIAX_CONFIG=p), timeout=180)
                self.assertIn(r.returncode, (0, 3), r.stderr.decode(errors='replace'))
                out = json.loads(r.stdout.decode('utf-8'))
                out['pcm'] = np.fromfile(os.path.join(d, tag + '_0.pcm'), '<i2')
                return out
            b = sim(dll, fxx.MS_ENGINE_CLSID, SAM, 'b')
            f = sim(fxx.dll_path(build=False), fxx.CLSID, m.mode_guid, 'f')
            self.assertEqual((f['attributesA_hr'], f['speedset_hr'], f['status']), ('0x00000000', '0x00000000', 'done'))
            self.assertEqual(_parity_problem(f['pcm'], fx.apply(b['pcm'], 22050, m.chain, seed=m.seed), m.chain, 22050), '')
            pos = lambda r: [(e[2], e[3], e[5]) for e in r['events'] if e[2] in ('Visual', 'WordPosition', 'BookMark')]
            self.assertEqual(pos(f), pos(b))
            self.assertTrue(pos(b))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    @unittest.skipIf(FAST, 'slow (VOICEFORGE_FAST=1)')
    def test_truvoice_pass_through(self):
        if not fxx._registered(fxx.TRUVOICE_ENGINE_CLSID):
            self.skipTest('L&H TruVoice not installed')
        cfg = fxx.FantasiaXConfig()
        m = cfg.add_mode('truvoice_m1', chain=[{'effect': 'latency_test', 'samples': 333}], name='TV (Fantasia X: test)')
        r = fxx.render(cfg, TEXT, mode=m.name)
        b = self.sapi4.render(TEXT, engine_dll=fxx._registered(fxx.TRUVOICE_ENGINE_CLSID), voice=TV_M1, events=True)
        self.assertTrue(np.array_equal(r.pcm, b.pcm))
        # TruVoice raises its events inside the bookmark delivery: compare those positions (its
        # qTimeStamp = IAudio::TotalGet at callback time varies between runs of the engine itself)
        bm = lambda ev: sorted((e['type'], e['bm_pos'], json.dumps(e.get('ipa'))) for e in ev['events'] if 'bm_pos' in e and e['src'] in ('tts', 'buf'))
        self.assertEqual(bm(r.events), bm(b.events))

    @unittest.skipIf(FAST, 'slow (VOICEFORGE_FAST=1)')
    def test_lifecycle_probe(self):
        """One central, three utterances (MS Agent keeps a central per character): identical to the base."""
        probe = os.path.join(paths.TOOLS_DIR, 'fantasiax', 'test', 'fxprobe.exe')
        dll = fxx._registered(fxx.MS_ENGINE_CLSID)
        if not os.path.isfile(probe) or not dll:
            self.skipTest('fxprobe.exe or the registered MS engine missing')
        d = tempfile.mkdtemp()
        try:
            p = fxx.save_config(self.cfg, os.path.join(d, 'FantasiaX.json'))
            texts = []
            for i, t in enumerate(['Hello there.', r'Second \Mrk=3\ one.', 'Third.']):
                texts.append(os.path.join(d, 't%d.txt' % i))
                with open(texts[-1], 'w', encoding='utf-8') as f:
                    f.write(t)

            def run(dllp, clsid, voice, tag):
                args = [probe, 'speak', '--engine-dll', dllp, '--engine-clsid', clsid, '--voice', voice, '--out', os.path.join(d, tag)]
                for t in texts:
                    args += ['--text-file', t]
                r = subprocess.run(args, capture_output=True, env=dict(os.environ, FANTASIAX_CONFIG=p), timeout=300)
                self.assertEqual(r.returncode, 0, r.stderr.decode(errors='replace'))
                out = json.loads(r.stdout.decode('utf-8'))
                out['pcm'] = []
                for i in range(len(texts)):
                    with open(os.path.join(d, '%s%d.pcm' % (tag, i)), 'rb') as fh:
                        out['pcm'].append(fh.read())
                out['events'] = [e for e in out['events'] if e[1] != 'app' and e[2] != 'AttribChanged']
                return out
            b = run(dll, fxx.MS_ENGINE_CLSID, SAM, 'b')
            f = run(fxx.dll_path(build=False), fxx.CLSID, self.lat_mode.mode_guid, 'f')
            self.assertEqual(f['status'], ['done'] * 3)
            self.assertEqual(f['pcm'], b['pcm'])
            self.assertEqual(f['events'], b['events'])
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestPreviewSandbox(unittest.TestCase):
    """Previews add sapi4render's %WINDIR%\\TEMP overlay like every other render: an L&H TTS3000 base
    rewrites C:\\Windows\\Temp\\~LHSAPI.DCT whenever one of its voices starts."""

    @unittest.skipUnless(os.name == 'nt', 'Fantasia X runs on Windows only')
    def test_render_overlays_the_windows_temp_folder(self):
        from voiceforge.engines import sapi4
        from voiceforge.errors import EngineError
        tmp = tempfile.mkdtemp(prefix='vf_fxov_')
        self.addCleanup(shutil.rmtree, tmp, True)
        dll = os.path.join(tmp, 'FantasiaX.dll')
        open(dll, 'wb').close()
        cfg = fxx.FantasiaXConfig()
        m = cfg.add_mode('sam', chain=[{'effect': 'passthrough'}], name='Sam (Fantasia X: overlay test)')
        seen = []

        def fake_run(args, **kw):
            seen.append(list(args))
            raise subprocess.TimeoutExpired(args, 1)

        with mock.patch.object(sapi4, 'exe_path', return_value=os.path.join(tmp, 'sapi4render.exe')), \
                mock.patch.object(fxx, '_registered', return_value='msttssyn.dll'), \
                mock.patch.object(fxx.subprocess, 'run', side_effect=fake_run):
            with self.assertRaises(EngineError):
                fxx.render(cfg, 'Hello.', mode=m.name, dll=dll, events=False)
        self.assertEqual(len(seen), 1)
        cmd = seen[0]
        self.assertIn('--overlay', cmd)
        frm = cmd[cmd.index('--overlay') + 1].split('=', 1)[0]
        self.assertEqual(os.path.normcase(frm), os.path.normcase(sapi4.windows_temp()))


if __name__ == '__main__':
    unittest.main()
