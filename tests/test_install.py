"""Tests for voiceforge.install: planning, conflict checks and script generation only.

Nothing is ever installed: plans target temporary folders that stand in for the engine folder (and,
read-only, the real one), the install-state folder is redirected to a temporary folder, and
apply() is only exercised for its refusals (file copies and registry writes are patched to fail).
Install/uninstall sequences are carried out by the step executor behind apply() (``_execute``) on
those temporary folders only, with the registry step replaced by a stub; every step path is
checked to be inside the temporary folder first. Generated PowerShell is only parsed, and string
literals are evaluated in an isolated PowerShell that runs nothing else.
"""
import base64
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import uuid
from dataclasses import dataclass, field
from unittest import mock

from voiceforge import install, paths
from voiceforge.cfb import CompoundFile, write_compound
from voiceforge.errors import InstallError


def _pack_ok() -> bool:
    try:
        return all(os.path.isfile(paths.stock_ms_voice(v)) for v in ('sam', 'mary'))
    except (KeyError, FileNotFoundError):
        return False


def _make_voice(src_vce: str, dst: str, name: str, guid: str = None, preference: int = None) -> str:
    """Copy of a stock voice with a new mode GUID/name (VcHeader +0x428 / +0x21C; ms-header.md §2)."""
    cf = CompoundFile.open(src_vce)
    streams = {n: cf.read(n) for n in cf.names()}
    h = bytearray(streams['VcHeader'])
    h[0x428:0x438] = uuid.UUID(guid or str(uuid.uuid4())).bytes_le
    h[0x21C:0x21C + 524] = name.encode('utf-16-le').ljust(524, b'\0')
    if preference is not None:
        h[0x8F6:0x8F8] = preference.to_bytes(2, 'little')
    streams['VcHeader'] = bytes(h)
    write_compound(streams, dst)
    return dst


def _read(path: str) -> str:
    with open(path, encoding='utf-8-sig') as f:
        return f.read()


def _powershell():
    return shutil.which('powershell') or shutil.which('pwsh')


def _sha(path: str) -> str:
    return install._sha256(path)


# PowerShell that parses a script file (never runs it) and prints "<parse errors>|<command names>"
_PS_PARSE = ('$t=$null;$e=$null;$a=[System.Management.Automation.Language.Parser]::ParseFile(%s,[ref]$t,[ref]$e);'
             '$c=@($a.FindAll({param($n) $n -is [System.Management.Automation.Language.CommandAst]},$true) | '
             'ForEach-Object { $_.GetCommandName() } | Sort-Object -Unique);'
             '[Console]::Out.Write([string]$e.Count + "|" + ($c -join ","))')
# every command an install/uninstall script may contain
_PS_COMMANDS = {'Set-StrictMode', 'New-Object', 'Get-FileHash', 'Test-Path', 'New-Item', 'Out-Null', 'New-ItemProperty', 'Write-Host',
                'Copy-Item', 'Remove-Item', 'Set-Content', 'Assert-Sha256', 'Set-MsTtsDirty'}


def _ps_parse(path: str) -> tuple:
    """(parse error count, set of command names) of a PowerShell script, parsed only."""
    r = subprocess.run([_powershell(), '-NoProfile', '-NonInteractive', '-Command', _PS_PARSE % install._ps(path)],
                       capture_output=True, text=True, timeout=120)
    n, _, cmds = r.stdout.strip().partition('|')
    return int(n), set(c for c in cmds.split(',') if c)


def _execute_in(test, plan, root):
    """Carry out ``plan`` with the executor behind apply(), after checking that every path it
    touches is inside the scratch folder ``root`` (the registry step is a stub)."""
    r = os.path.normcase(os.path.abspath(root))
    for s in plan.steps:
        for p in (s.src, s.dst):
            if p:
                test.assertTrue(os.path.normcase(os.path.abspath(p)).startswith(r + os.sep), 'step outside scratch: %s' % p)
    with mock.patch.object(install, '_set_dirty', side_effect=AssertionError('must not touch the registry')):
        return install._execute(plan, lambda: None)


@unittest.skipUnless(_pack_ok(), 'needs the unpacked pack (stock Sam and Mary)')
class TestPlanMs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='vf_install_')
        cls.sam, cls.mary = paths.stock_ms_voice('sam'), paths.stock_ms_voice('mary')
        cls.mary_cfg = paths.stock_ms_cfg('mary')
        cls.src = os.path.join(cls.tmp, 'src')
        os.makedirs(cls.src)
        cls.bob_guid = '{%s}' % str(uuid.uuid4()).upper()
        cls.bob = _make_voice(cls.sam, os.path.join(cls.src, 'bob.vce'), 'Bob', cls.bob_guid)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.state = tempfile.mkdtemp(prefix='state_', dir=self.tmp)
        self.env = mock.patch.dict(os.environ, {'VOICEFORGE_INSTALL_STATE': self.state,
                                                'VOICEFORGE_WORK': os.path.join(self.tmp, 'work')})
        self.env.start()
        self.engine = tempfile.mkdtemp(prefix='engine_', dir=self.tmp)       # stands in for ...\SpeechEngines\TTS
        for p in (self.sam, self.mary, self.mary_cfg):
            shutil.copy(p, self.engine)

    def tearDown(self):
        self.env.stop()

    def test_plan_fresh_voice(self):
        before = sorted(os.listdir(self.engine))
        p = install.plan_install_ms(self.bob, target_dir=self.engine)
        self.assertTrue(p.ok, p.errors)
        self.assertEqual(p.item_id, 'ms-' + self.bob_guid.strip('{}').lower())
        self.assertEqual([(m['name'], m['guid']) for m in p.modes], [('Bob', self.bob_guid)])
        self.assertEqual([s.action for s in p.steps], ['copy', 'set-dirty', 'write-manifest'])
        self.assertEqual(p.steps[0].dst, os.path.join(self.engine, 'bob.vce'))
        self.assertEqual(len(p.steps[0].sha256), 64)
        self.assertEqual(json.loads(p.steps[-1].data)['modes'][0]['guid'], self.bob_guid)
        self.assertIn('TTSModeID = "%s"' % self.bob_guid, p.describe())
        self.assertEqual(sorted(os.listdir(self.engine)), before, 'planning must not touch the target')
        self.assertEqual(os.listdir(self.state), [], 'planning must not write install state')

    def test_duplicate_guid_is_an_error(self):
        dup = os.path.join(self.src, 'samcopy.vce')
        shutil.copy(self.sam, dup)
        p = install.plan_install_ms(dup, target_dir=self.engine)
        self.assertFalse(p.ok)
        self.assertTrue(any('{C5C35D60-DA44-11D1-B1F1-0000F803E456}' in e and 'already used' in e for e in p.errors), p.errors)
        self.assertTrue(any('fresh GUIDs' in e and 'Studio' in e for e in p.errors), p.errors)   # a route that is not Python-only
        self.assertTrue(any("also called 'Sam'" in w for w in p.warnings), p.warnings)

    def test_stock_file_name_is_an_error(self):
        d = tempfile.mkdtemp(dir=self.src)
        v = _make_voice(self.sam, os.path.join(d, 'female.vce'), 'Not Mary')
        p = install.plan_install_ms(v, target_dir=self.engine)
        self.assertTrue(any('stock file' in e for e in p.errors), p.errors)

    def test_reinstall_same_voice_backs_up(self):
        shutil.copy(self.bob, self.engine)
        p = install.plan_install_ms(self.bob, target_dir=self.engine)
        self.assertTrue(p.ok, p.errors)
        self.assertEqual([s.action for s in p.steps][:2], ['backup', 'copy'])
        self.assertTrue(p.steps[0].dst.startswith(os.path.join(self.state, 'backup')))
        self.assertTrue(any('will be replaced' in w for w in p.warnings))

    def test_other_voice_same_file_name(self):
        _make_voice(self.sam, os.path.join(self.engine, 'bob.vce'), 'Someone Else')
        p = install.plan_install_ms(self.bob, target_dir=self.engine)
        self.assertTrue(any('holds another voice' in e for e in p.errors), p.errors)
        p2 = install.plan_install_ms(self.bob, target_dir=self.engine, replace=True)
        self.assertTrue(p2.ok, p2.errors)

    def test_preference_takes_preferred(self):
        d = tempfile.mkdtemp(dir=self.src)
        v = _make_voice(self.mary, os.path.join(d, 'carla.vce'), 'Carla', preference=5)   # Mary's header is FMT_V2
        p = install.plan_install_ms(v, cfg=False, target_dir=self.engine)
        self.assertTrue(p.ok, p.errors)
        self.assertTrue(p.modes[0]['preferred'])
        self.assertTrue(any("'Mary' loses the PREFERRED flag" in w for w in p.warnings), p.warnings)

    def test_orphan_variants_warn(self):
        d = tempfile.mkdtemp(dir=self.src)
        v = _make_voice(self.sam, os.path.join(d, 'dora.vce'), 'Dora')
        shutil.copy(self.mary_cfg, os.path.join(d, 'dora.cfg'))      # its CFGs bind to Mary's GUID
        lonely = tempfile.mkdtemp(dir=self.tmp)
        shutil.copy(self.sam, lonely)
        p = install.plan_install_ms(v, target_dir=lonely)
        self.assertTrue(p.ok, p.errors)
        self.assertEqual([m['name'] for m in p.modes], ['Dora'])
        self.assertTrue(any('7 of 7 CFG variants will not appear' in w for w in p.warnings), p.warnings)
        # next to Mary the same variants bind to her and would duplicate female.cfg's GUIDs
        p2 = install.plan_install_ms(v, target_dir=self.engine)
        self.assertTrue(any('already used' in e for e in p2.errors), p2.errors)

    def test_ansi_path_check(self):
        name = 'voix_\u4e2d\u6587'
        if install.ansi_problem(name) is None:
            self.skipTest('the ANSI code page of this machine can represent %r' % name)
        bad = os.path.join(self.tmp, name)
        os.makedirs(bad, exist_ok=True)
        shutil.copy(self.sam, bad)
        p = install.plan_install_ms(self.bob, target_dir=bad)
        self.assertTrue(any('ANSI' in e for e in p.errors), p.errors)

    def test_missing_engine(self):
        p = install.plan_install_ms(self.bob, target_dir=os.path.join(self.tmp, 'does-not-exist'))
        self.assertFalse(p.ok)
        with mock.patch.object(paths, 'installed_ms_engine_dir', return_value=None):
            p = install.plan_install_ms(self.bob)
        self.assertTrue(any('not registered' in e for e in p.errors))

    def test_msvoice_is_staged(self):
        try:
            from voiceforge.ms.voice import MSVoice
        except ImportError as e:
            self.skipTest('voiceforge.ms.voice unavailable: %s' % e)
        v = MSVoice.stock('mary').clone(name='Mary Clone')
        p = install.plan_install_ms(v, target_dir=self.engine)
        self.assertTrue(p.ok, p.errors)
        self.assertEqual(p.modes[0]['name'], 'Mary Clone')
        self.assertEqual(len(p.modes), 8)                          # the clone keeps Mary's 7 variants
        self.assertTrue(all(s.src.startswith(os.path.join(self.tmp, 'work')) for s in p.steps if s.action == 'copy'))

    def test_scripts(self):
        shutil.copy(self.bob, self.engine)                         # reinstall: backup + restore paths
        p = install.plan_install_ms(self.bob, target_dir=self.engine)
        ps = install.write_install_script(p, os.path.join(self.tmp, 'install.ps1'))
        un = install.write_uninstall_script(p, os.path.join(self.tmp, 'uninstall.ps1'))
        text = _read(ps)
        self.assertTrue(text.startswith('#Requires -RunAsAdministrator'))
        self.assertIn('IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)', text)
        self.assertIn("Copy-Item -LiteralPath '%s'" % self.bob, text)
        self.assertIn(p.steps[1].sha256, text)
        self.assertIn('Set-MsTtsDirty', text)
        utext = _read(un)
        self.assertIn("restored %s" % os.path.join(self.engine, 'bob.vce'), utext)
        self.assertIn('Remove-Item -LiteralPath', utext)
        rev = install.reverse_plan(p)
        # the original is put back, then its (now redundant) backup removed
        self.assertEqual([s.action for s in rev.steps], ['restore', 'delete', 'set-dirty', 'delete-manifest'])
        self.assertEqual(rev.steps[1].dst, rev.steps[0].src)
        if _powershell():
            for f in (ps, un):
                errors, cmds = _ps_parse(f)
                self.assertEqual(errors, 0, 'PowerShell parse errors in %s' % f)
                self.assertLessEqual(cmds, _PS_COMMANDS)
        bad = install.plan_install_ms(self.sam, target_dir=self.engine)
        with self.assertRaises(InstallError):
            install.write_install_script(bad, os.path.join(self.tmp, 'bad.ps1'))

    def test_apply_refuses(self):
        p = install.plan_install_ms(self.bob, target_dir=self.engine)
        with mock.patch('shutil.copy2', side_effect=AssertionError('apply must not copy')), \
                mock.patch.object(install, '_set_dirty', side_effect=AssertionError('apply must not touch the registry')):
            with self.assertRaisesRegex(InstallError, 'confirm=True'):
                install.apply(p)
            with mock.patch.object(install, 'is_elevated', return_value=False):
                with self.assertRaisesRegex(InstallError, 'elevated'):
                    install.apply(p, confirm=True)
            bad = install.plan_install_ms(self.sam, target_dir=self.engine)
            with self.assertRaisesRegex(InstallError, 'errors'):
                install.apply(bad, confirm=True)
        self.assertNotIn('bob.vce', os.listdir(self.engine))

    def test_records_list_and_uninstall_plan(self):
        p = install.plan_install_ms(self.bob, target_dir=self.engine)
        # what the install script would leave behind: the copied file + the record
        shutil.copy(self.bob, self.engine)
        rec = [s for s in p.steps if s.action == 'write-manifest'][0]
        os.makedirs(os.path.dirname(rec.dst))
        with open(rec.dst, 'w', encoding='utf-8') as f:
            f.write(rec.data)
        _make_voice(self.sam, os.path.join(self.engine, 'loose.vce'), 'Loose Voice')
        items = {i['id']: i for i in install.list_custom_installed(target_dir=self.engine, include_lh=False)}
        self.assertEqual(items[p.item_id]['status'], 'ok')
        self.assertTrue(items[p.item_id]['managed'])
        loose = [i for i in items.values() if not i['managed']]
        self.assertEqual([m['name'] for m in loose[0]['modes']], ['Loose Voice'])
        un = install.plan_uninstall_ms('Bob', target_dir=self.engine)
        self.assertTrue(un.ok, un.errors)
        self.assertEqual([s.action for s in un.steps], ['delete', 'set-dirty', 'delete-manifest'])
        un2 = install.plan_uninstall_ms('loose.vce', target_dir=self.engine)
        self.assertEqual([s.action for s in un2.steps], ['delete', 'set-dirty'])
        self.assertFalse(install.plan_uninstall_ms('Mary', target_dir=self.engine).ok)

    # --- re-installs: the record decides what is an original (review: re-install broke uninstall)
    def _stock_state(self):
        return sorted(os.listdir(self.engine))

    def test_reinstall_same_voice_then_uninstall_leaves_nothing(self):
        before = self._stock_state()
        p1 = install.plan_install_ms(self.bob, target_dir=self.engine)
        _execute_in(self, p1, self.tmp)
        p2 = install.plan_install_ms(self.bob, target_dir=self.engine)
        self.assertTrue(p2.ok, p2.errors)
        # VoiceForge's own copy is not an original: no backup, no restore in the uninstall script
        self.assertEqual([s.action for s in p2.steps], ['copy', 'set-dirty', 'write-manifest'])
        self.assertIsNone(p2.manifest['files'][0]['backup'])
        self.assertTrue(any('installed earlier by VoiceForge' in w for w in p2.warnings), p2.warnings)
        self.assertEqual([s.action for s in install.reverse_plan(p2).steps], ['delete', 'set-dirty', 'delete-manifest'])
        _execute_in(self, p2, self.tmp)
        un = install.plan_uninstall_ms('Bob', target_dir=self.engine)
        self.assertEqual([s.action for s in un.steps], ['delete', 'set-dirty', 'delete-manifest'])
        _execute_in(self, un, self.tmp)
        self.assertEqual(self._stock_state(), before)
        self.assertEqual(os.listdir(os.path.join(self.state, 'installed')), [])
        self.assertEqual([i for i in install.list_custom_installed(target_dir=self.engine, include_lh=False)], [])

    def test_reinstall_without_cfg_removes_the_old_variants(self):
        try:
            from voiceforge.ms.voice import MSVoice
        except ImportError as e:
            self.skipTest('voiceforge.ms.voice unavailable: %s' % e)
        before = self._stock_state()
        v = MSVoice.stock('mary').clone(name='Twice Voice')
        p1 = install.plan_install_ms(v, target_dir=self.engine)
        self.assertEqual(len(p1.modes), 8)
        _execute_in(self, p1, self.tmp)
        cfg = [f['path'] for f in p1.manifest['files'] if f['path'].lower().endswith('.cfg')][0]
        p2 = install.plan_install_ms(v, cfg=False, target_dir=self.engine)
        self.assertTrue(p2.ok, p2.errors)
        self.assertIn(('delete', cfg), [(s.action, s.dst) for s in p2.steps])
        self.assertTrue(any('not part of this install' in w for w in p2.warnings), p2.warnings)
        self.assertEqual([m['name'] for m in p2.modes], ['Twice Voice'])
        self.assertEqual([os.path.basename(f['path']) for f in p2.manifest['files']], ['twice_voice.vce'])
        _execute_in(self, p2, self.tmp)
        self.assertNotIn(os.path.basename(cfg), os.listdir(self.engine))
        _execute_in(self, install.plan_uninstall_ms('Twice Voice', target_dir=self.engine), self.tmp)
        self.assertEqual(self._stock_state(), before)

    def test_reinstall_keeps_the_original_backup(self):
        # a same-GUID voice copied in by hand (no record), then the voice installed twice
        hand = _make_voice(self.sam, os.path.join(self.engine, 'bob.vce'), 'Bob (hand copy)', self.bob_guid)
        h0 = _sha(hand)
        p1 = install.plan_install_ms(self.bob, target_dir=self.engine)
        self.assertEqual([s.action for s in p1.steps][:2], ['backup', 'copy'])
        self.assertTrue(p1.steps[0].only_if_missing)
        _execute_in(self, p1, self.tmp)
        bak = p1.steps[0].dst
        self.assertEqual(_sha(bak), h0)
        p2 = install.plan_install_ms(self.bob, target_dir=self.engine)
        self.assertNotIn('backup', [s.action for s in p2.steps])
        self.assertEqual(p2.manifest['files'][0]['backup'], bak)           # the first backup stays the original
        _execute_in(self, p2, self.tmp)
        self.assertEqual(_sha(bak), h0)
        rev = install.reverse_plan(p2)
        self.assertEqual([(s.action, s.src, s.dst) for s in rev.steps[:2]],
                         [('restore', bak, os.path.join(self.engine, 'bob.vce')), ('delete', None, bak)])
        _execute_in(self, install.plan_uninstall_ms('Bob', target_dir=self.engine), self.tmp)
        self.assertEqual(_sha(os.path.join(self.engine, 'bob.vce')), h0)
        self.assertFalse(os.path.exists(bak))

    def test_backup_restore_is_case_insensitive(self):
        hand = _make_voice(self.sam, os.path.join(self.engine, 'CaseVoice.vce'), 'Case Voice', self.bob_guid)
        h0 = _sha(hand)
        src = os.path.join(tempfile.mkdtemp(dir=self.src), 'casevoice.vce')
        shutil.copy(self.bob, src)
        p = install.plan_install_ms(src, target_dir=self.engine)
        self.assertTrue(p.ok, p.errors)
        copy = [s for s in p.steps if s.action == 'copy'][0]
        self.assertEqual(copy.dst, os.path.join(self.engine, 'CaseVoice.vce'))   # the spelling already there
        rev = install.reverse_plan(p)
        self.assertEqual([s.action for s in rev.steps][:2], ['restore', 'delete'])
        # a plan without a record (hand-made) is reversed from its steps, also case-insensitively
        bare = install.InstallPlan(kind='ms-install', item_id='x', target_dir=self.engine, steps=[
            install.InstallStep('backup', src=os.path.join(self.engine, 'CaseVoice.vce'), dst=os.path.join(self.state, 'b.vce')),
            install.InstallStep('copy', src=src, dst=os.path.join(self.engine, 'casevoice.vce'))])
        self.assertEqual([s.action for s in install.reverse_plan(bare).steps], ['restore', 'delete', 'set-dirty'])
        _execute_in(self, p, self.tmp)
        _execute_in(self, install.plan_uninstall_ms('casevoice.vce', target_dir=self.engine), self.tmp)
        self.assertEqual(_sha(os.path.join(self.engine, 'CaseVoice.vce')), h0)

    def test_failed_step_rolls_everything_back(self):
        hand = _make_voice(self.sam, os.path.join(self.engine, 'bob.vce'), 'Bob (hand copy)', self.bob_guid)
        h0 = _sha(hand)
        p = install.plan_install_ms(self.bob, target_dir=self.engine)

        def boom():
            raise OSError('registry write refused')
        with mock.patch.object(install, '_set_dirty', side_effect=AssertionError('must not touch the registry')):
            with self.assertRaisesRegex(InstallError, 'rolled back'):
                install._execute(p, boom)
        self.assertEqual(_sha(hand), h0)
        self.assertFalse(os.path.exists(os.path.join(self.state, 'backup', p.item_id, 'bob.vce')))
        self.assertFalse(os.path.exists(os.path.join(self.state, 'installed', p.item_id + '.json')))

    def test_scripts_with_typographic_quotes(self):
        """PowerShell reads U+2018..U+201B as single quotes too: names and paths with them must neither
        break the generated scripts nor inject commands (review: blocker)."""
        names = {'apos': 'Ann’s Voice',
                 'inject': 'X’; Write-Output INJECTED; ’',
                 'mixed': "a'b‘c‚d‛e’",
                 'ctrl': 'Line Break‮RLO'}
        folder = os.path.join(self.src, 'Ann’s ‛voices‘')
        os.makedirs(folder, exist_ok=True)
        for tag, name in names.items():
            vce = _make_voice(self.sam, os.path.join(folder, tag + '.vce'), name)
            p = install.plan_install_ms(vce, target_dir=self.engine)
            self.assertTrue(p.ok, p.errors)
            if p.modes[0]['name'] != name:
                if tag == 'ctrl':
                    continue
                self.skipTest('voice names do not round-trip through the header (%r)' % p.modes[0]['name'])
            ps = install.write_install_script(p, os.path.join(self.tmp, 'q_%s_install.ps1' % tag))
            un = install.write_uninstall_script(p, os.path.join(self.tmp, 'q_%s_uninstall.ps1' % tag))
            for line in _read(ps).splitlines():
                if line.startswith('#'):
                    self.assertNotIn(' ', line)
                    self.assertNotIn('‮', line)
            if _powershell():
                for f in (ps, un):
                    errors, cmds = _ps_parse(f)
                    self.assertEqual(errors, 0, '%s: %s' % (tag, f))
                    self.assertLessEqual(cmds, _PS_COMMANDS, '%s: unexpected commands in %s' % (tag, f))

    def test_real_engine_folder_dry_run(self):
        target = paths.installed_ms_engine_dir()
        if not target:
            self.skipTest('the Microsoft engine is not installed')
        before = sorted(os.listdir(target))
        p = install.plan_install_ms(self.bob)
        self.assertEqual(p.target_dir, target)
        self.assertTrue(p.ok, p.errors)
        self.assertEqual(sorted(os.listdir(target)), before)


class TestLh(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='vf_lh_')
        self.env = mock.patch.dict(os.environ, {'VOICEFORGE_INSTALL_STATE': os.path.join(self.tmp, 'state')})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_resolve(self):
        self.assertEqual(install._lh_resolve('eng/male')[2], '{227A0E41-A92A-11D1-B17B-0020AFED142E}')
        self.assertEqual(install._lh_resolve('{3a1fb760-a92b-11d1-b17b-0020afed142e}')[:2], ('ged', 'female'))
        self.assertEqual(install._lh_resolve('Adult Female #1 Spanish (L&H)')[:2], ('spe', 'female'))
        self.assertEqual(install._lh_resolve(None, r'C:\x\Frfvm160.dll')[:2], ('frf', 'male'))
        with self.assertRaises(InstallError):
            install._lh_resolve(None, r'C:\x\custom.dll')
        with self.assertRaises(InstallError):
            install._lh_resolve('klingon/male')

    @unittest.skipUnless(paths.extracted_root() and paths.lh_voice_dlls().get('eng'), 'needs the unpacked L&H English pack')
    def test_plan_replace_and_restore(self):
        orig = paths.lh_voice_dlls()['eng']['male']
        exp = install.pe_exports(orig)
        for n in install.LH_REQUIRED_EXPORTS:
            self.assertIn(n, exp)
        target = os.path.join(self.tmp, 'Voice', 'ENGVM160.DLL')       # stands in for %WINDIR%\Lhsp\Voice
        os.makedirs(os.path.dirname(target))
        shutil.copy(orig, target)
        new = os.path.join(self.tmp, 'Engvm160.dll')
        shutil.copy(orig, new)
        p = install.plan_install_lh(new, target=target)
        self.assertTrue(p.ok, p.errors)
        self.assertEqual(p.item_id, 'lh-eng-male')
        self.assertEqual([s.action for s in p.steps], ['backup', 'copy', 'write-manifest'])
        self.assertTrue(p.steps[0].only_if_missing)
        rev = install.reverse_plan(p)
        self.assertEqual([s.action for s in rev.steps], ['restore', 'delete-manifest'])
        ps = install.write_install_script(p, os.path.join(self.tmp, 'lh.ps1'))
        self.assertIn('keeping the existing backup', _read(ps))
        # a DLL without the voice-font exports is refused
        p2 = install.plan_install_lh(paths.msttssyn_dll() or orig, voice='eng/male', target=target)
        if paths.msttssyn_dll():
            self.assertTrue(any('lacks the voice-font exports' in e for e in p2.errors), p2.errors)
        junk = os.path.join(self.tmp, 'junk.dll')
        with open(junk, 'wb') as f:
            f.write(b'not a dll')
        self.assertTrue(any('not a usable 32-bit DLL' in e for e in install.plan_install_lh(junk, 'eng/male', target=target).errors))

    @unittest.skipUnless(paths.extracted_root() and paths.lh_voice_dlls().get('eng') and paths.lh_voice_dlls().get('ged'),
                         'needs the unpacked L&H English and German packs')
    def test_language_and_gender_must_match(self):
        """review: an English voice font installed as the German voice speaks garbled German."""
        dlls = paths.lh_voice_dlls()
        ident = install.lh_dll_identity(dlls['eng']['male'])
        self.assertEqual((ident['lang'], ident['gender'], ident['clsid']),
                         ('eng', 'male', '{227A0E41-A92A-11D1-B17B-0020AFED142E}'))
        new = os.path.join(self.tmp, 'Engvm160_v.dll')
        shutil.copy(dlls['eng']['male'], new)
        ged = os.path.join(self.tmp, 'Voice', 'GEDVM160.DLL')
        os.makedirs(os.path.dirname(ged))
        shutil.copy(dlls['ged']['male'], ged)
        p = install.plan_install_lh(new, voice='ged/male', target=ged)
        self.assertFalse(p.ok)
        self.assertTrue(any('British English male' in e and 'garbled' in e and 'force=True' in e for e in p.errors), p.errors)
        with self.assertRaises(InstallError):
            install.write_install_script(p, os.path.join(self.tmp, 'x.ps1'))
        forced = install.plan_install_lh(new, voice='ged/male', target=ged, force=True)
        self.assertTrue(forced.ok, forced.errors)
        self.assertTrue(any('force=True' in w for w in forced.warnings), forced.warnings)
        eng_f = os.path.join(self.tmp, 'Voice', 'ENGVF160.DLL')
        shutil.copy(dlls['eng']['female'], eng_f)
        pg = install.plan_install_lh(new, voice='eng/female', target=eng_f)
        self.assertTrue(any('female voice' in e for e in pg.errors), pg.errors)
        # the voice comes from the DLL's registration block, whatever the file is called
        renamed = os.path.join(self.tmp, 'my_voice.dll')
        shutil.copy(dlls['ged']['male'], renamed)
        self.assertEqual(install.plan_install_lh(renamed, target=ged).item_id, 'lh-ged-male')
        self.assertIsNone(install.lh_identity_mismatch(renamed, 'ged/male'))
        self.assertIsNone(install.lh_dll_identity(os.path.join(self.tmp, 'missing.dll')))

    def test_restore_without_backup(self):
        if not install.lh_installed_dll('eng/male'):
            self.skipTest('L&H British English male voice not installed')
        p = install.plan_restore_lh('eng/male')
        self.assertFalse(p.ok)
        self.assertTrue(any('no backup' in e for e in p.errors))


@dataclass
class _RegistryPlan(install.InstallPlan):
    """A plan that writes its own scripts and has registry entries (like a TruVoice extra engine)."""
    registry: list = field(default_factory=list)
    calls: list = field(default_factory=list)

    def write_script(self, path):
        self.calls.append(('install', path))
        return path

    def write_uninstall_script(self, path):
        self.calls.append(('uninstall', path))
        return path


def _tv_dll_ok() -> bool:
    try:
        from voiceforge.tv import installed_dll
        return bool(installed_dll())
    except Exception:
        return False


class TestPlansWithOwnScripts(unittest.TestCase):
    """Regression: the generic writers looked titles up by plan.kind (KeyError for a TruVoice
    'tv-engine-install' plan), and apply() would have copied its DLL without the registry entries."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='vf_ownplan_')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = mock.patch.dict(os.environ, {'VOICEFORGE_INSTALL_STATE': os.path.join(self.tmp, 'state')})
        self.env.start()
        self.addCleanup(self.env.stop)

    def _plan(self):
        src = os.path.join(self.tmp, 'x.dll')
        with open(src, 'wb') as f:
            f.write(b'MZ')
        p = _RegistryPlan(kind='tv-engine-install', item_id='tv-engine-x', target_dir=os.path.join(self.tmp, 'engine'),
                          registry=['CLSID entry'])
        p.steps = [install.InstallStep('copy', src=src, dst=os.path.join(self.tmp, 'engine', 'x.dll'))]
        return p

    def test_writers_delegate_and_reverse_explains(self):
        p = self._plan()
        a, b = os.path.join(self.tmp, 'i.ps1'), os.path.join(self.tmp, 'u.ps1')
        self.assertEqual(install.write_install_script(p, a), a)
        self.assertEqual(install.write_uninstall_script(p, b), b)
        self.assertEqual(p.calls, [('install', a), ('uninstall', b)])
        with self.assertRaisesRegex(InstallError, 'write_uninstall_script'):
            install.reverse_plan(p)

    def test_apply_refuses_registry_plans_and_unknown_kinds(self):
        p = self._plan()
        with mock.patch('shutil.copy2', side_effect=AssertionError('apply must not copy')), \
                mock.patch.object(install, 'is_elevated', return_value=True), \
                mock.patch.object(install, '_set_dirty', side_effect=AssertionError('must not touch the registry')):
            with self.assertRaisesRegex(InstallError, 'registry entries'):
                install.apply(p, confirm=True)
            odd = install.InstallPlan(kind='no-such-kind', item_id='x', target_dir=self.tmp)
            with self.assertRaisesRegex(InstallError, 'no-such-kind'):
                install.apply(odd, confirm=True)
        with self.assertRaisesRegex(InstallError, 'no-such-kind'):
            install.write_install_script(odd, os.path.join(self.tmp, 'odd.ps1'))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'engine')))

    def test_truvoice_replacement_titles(self):
        src = os.path.join(self.tmp, 'tv_enua.dll')
        with open(src, 'wb') as f:
            f.write(b'MZ')
        dst = os.path.join(self.tmp, 'engine', 'tv_enua.dll')
        p = install.InstallPlan(kind='lh-install', item_id='tv-enua', target_dir=os.path.dirname(dst))
        p.steps = [install.InstallStep('backup', src=dst, dst=os.path.join(self.tmp, 'state', 'backup', 'tv_enua.dll')),
                   install.InstallStep('copy', src=src, dst=dst, sha256=_sha(src))]
        a = install.write_install_script(p, os.path.join(self.tmp, 'i.ps1'))
        self.assertIn('# Replace the L&H TruVoice engine (tv_enua.dll)', _read(a))
        b = install.write_uninstall_script(p, os.path.join(self.tmp, 'u.ps1'))
        self.assertIn('# Restore the original L&H TruVoice engine (tv_enua.dll)', _read(b))

    @unittest.skipUnless(_tv_dll_ok(), 'needs an installed tv_enua.dll (read only; a copy is patched)')
    def test_real_truvoice_extra_engine_plan(self):
        from voiceforge.tv import engine as tve
        from voiceforge.tv import install as tvi
        dll = tve.TruVoiceDLL.load()
        dll.new_identity()
        src = dll.save(os.path.join(self.tmp, 'vf_copy.dll'))
        plan = tvi.plan_add_engine(src, target_dir=os.path.join(self.tmp, 'engine'))
        self.assertEqual(plan.kind, 'tv-engine-install')
        self.assertTrue(plan.ok, plan.errors)
        a = install.write_install_script(plan, os.path.join(self.tmp, 'i.ps1'))
        b = install.write_uninstall_script(plan, os.path.join(self.tmp, 'u.ps1'))
        self.assertIn(plan.clsid, _read(a))
        self.assertIn('InprocServer32', _read(a))
        self.assertIn(plan.clsid, _read(b))
        with mock.patch('shutil.copy2', side_effect=AssertionError('apply must not copy')), \
                mock.patch.object(install, 'is_elevated', return_value=True):
            with self.assertRaisesRegex(InstallError, 'registry entries'):
                install.apply(plan, confirm=True)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'engine')))


class TestMisc(unittest.TestCase):
    def test_ms_agent_snippet(self):
        g = '874889b5-203f-4883-9823-5ee533437b38'
        self.assertIn('ch.TTSModeID = "{874889B5-203F-4883-9823-5EE533437B38}"', install.ms_agent_snippet(g))
        self.assertIn('TTSModeID = "{874889B5-203F-4883-9823-5EE533437B38}";', install.ms_agent_snippet(g, 'jscript'))
        with self.assertRaises(ValueError):
            install.ms_agent_snippet(g, 'cobol')

    def test_ps_quoting(self):
        self.assertEqual(install._ps("C:\\it's $here"), "'C:\\it''s $here'")
        step = install.InstallStep('delete', dst="C:\\a$b\\c'd.vce")
        code = install._ps_step(step)
        self.assertIn("'C:\\a$b\\c''d.vce'", code)
        self.assertNotIn('"', code)
        # PowerShell's other single quotes (U+2018..U+201B) are doubled as well
        self.assertEqual(install._ps('Ann\u2019s'), "'Ann\u2019\u2019s'")
        self.assertEqual(install._ps('\u2018\u201a\u201b'), "'\u2018\u2018\u201a\u201a\u201b\u201b'")
        # control/format characters never reach a script line: base64
        self.assertNotIn('\n', install._ps('a\nb'))
        self.assertIn('FromBase64String', install._ps('x\u202ey'))
        self.assertEqual(install._ps_comment('a\r\nb\u2028c'), 'a\\u000D\\u000Ab\\u2028c')

    @unittest.skipUnless(_powershell(), 'needs PowerShell')
    def test_ps_literals_evaluate_to_the_text(self):
        """Every _ps() literal evaluates to exactly its text in PowerShell (only the string expressions
        are evaluated: the script prints their UTF-8 bytes in base64 and does nothing else)."""
        texts = ["plain", "it's", "Ann\u2019s Voice", "X\u2019; Write-Output INJECTED; \u2019", "\u2018\u2019\u201a\u201b'",
                 "trailing\u2019", "$env:TEMP `n \"dq\"", "line1\nline2\r\n'@\nend", "bidi\u202eevil", "tab\tnul-free \u00e9\u4e2d"]
        d = tempfile.mkdtemp(prefix='vf_ps_')
        try:
            script = os.path.join(d, 'lit.ps1')
            with open(script, 'w', encoding='utf-8-sig', newline='\r\n') as f:
                for t in texts:
                    f.write('[Console]::Out.WriteLine([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(%s)))\n'
                            % install._ps(t))
            errors, cmds = _ps_parse(script)
            self.assertEqual((errors, cmds), (0, set()))
            r = subprocess.run([_powershell(), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', script],
                               capture_output=True, text=True, timeout=120)
            got = [base64.b64decode(x).decode('utf-8') for x in r.stdout.split()]
            self.assertEqual(got, texts, r.stderr)
            # a manifest that would close the here-string is embedded base64-encoded instead
            step = install.InstallStep('write-manifest', dst=os.path.join(d, 'm.json'), data="{\n'@\nWrite-Output INJECTED\n}")
            s2 = os.path.join(d, 'manifest.ps1')
            with open(s2, 'w', encoding='utf-8-sig', newline='\r\n') as f:
                f.write(install._ps_step(step) + '\n')
            errors, cmds = _ps_parse(s2)
            self.assertEqual(errors, 0)
            self.assertNotIn('Write-Output', cmds)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_is_elevated_is_bool(self):
        self.assertIsInstance(install.is_elevated(), bool)


if __name__ == '__main__':
    unittest.main()
