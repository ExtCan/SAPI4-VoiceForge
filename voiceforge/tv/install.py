"""Install plans for patched TruVoice DLLs (nothing here writes the registry or a system folder).

Two ways to make a patched ``tv_enua.dll`` available to SAPI 4 programs (MS Agent):

* **replace** (:func:`plan_replace`): the installed ``tv_enua.dll`` is backed up once (the pristine
  copy is kept in ``%ProgramData%\\VoiceForge\\backup\\tv-enua``) and overwritten. The patched DLL must
  keep the stock engine CLSID. Every program and character that uses a changed mode slot hears the
  change. The plan is a :class:`voiceforge.install.InstallPlan` of kind ``'lh-install'``, so
  :func:`voiceforge.install.write_install_script`, ``reverse_plan`` and ``apply`` handle it;
  :func:`plan_restore` puts the original back.
* **add engine** (:func:`plan_add_engine`): a copy with its own identity
  (:meth:`TruVoiceDLL.new_identity`: new engine CLSID, so new mode GUIDs; a character engine lists
  one mode by default) is copied next to the stock engine and registered as an additional SAPI 4
  engine. The stock voices stay untouched. Registering needs registry entries, which the generic
  install steps cannot express, so this plan is a :class:`TruVoiceEnginePlan` that writes its own
  scripts (:meth:`TruVoiceEnginePlan.write_script` / :meth:`~TruVoiceEnginePlan.write_uninstall_script`)
  and that the generic :func:`voiceforge.install.apply` cannot carry out (it stops at the plan's first
  step without changing anything). The plan names the character's mode as the MS Agent TTSModeID.
  The engine's own ``DllUnregisterServer`` must NOT be used to remove such a copy: it deletes the
  shared ``HKLM\\Software\\L&H\\TruVoice`` tree of the stock engine too.

Scripts are PowerShell, need an elevated prompt, verify SHA-256 hashes before and after copying and
use the 32-bit registry view (``WOW6432Node``) on 64-bit Windows, where SAPI 4 lives.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
from dataclasses import dataclass, field
from typing import Optional, Union

from .. import paths
from ..errors import InstallError
from ..install import InstallPlan, InstallStep, ansi_problem
from .engine import ENGINE_CLSID, NUM_SLOTS, STOCK_MODES, STOCK_SHA256, TruVoiceDLL, stock_params

PathLike = Union[str, 'os.PathLike[str]']

ITEM_ID = 'tv-enua'
MANIFEST_VERSION = 1
_CRLF = chr(13) + chr(10)            # scripts are written with Windows line ends


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest().upper()


def _state(item_id: str) -> tuple[str, str]:
    st = paths.install_state_dir()
    return os.path.join(st, 'installed', item_id + '.json'), os.path.join(st, 'backup', item_id)


def backup_path() -> str:
    """Where :func:`plan_replace` keeps the pristine installed tv_enua.dll."""
    return os.path.join(_state(ITEM_ID)[1], 'tv_enua.dll')


def _modes(tv: TruVoiceDLL) -> list[dict]:
    """The modes the engine lists (``{name, guid, speaker, slot, phone, listed}``), in enumeration order."""
    return [{'name': m['name'], 'guid': m['guid'], 'speaker': m['speaker'], 'slot': m['slot'], 'phone': m['phone'],
             'listed': True} for m in tv.listed_modes()]


def _changed_slots(tv: TruVoiceDLL) -> list[int]:
    """Slots whose speaker parameters or speaker name differ from the stock engine (a slot that was only
    given another mode name, such as a 'spare' of a character engine, does not count)."""
    return [m.index for m in tv.modes
            if m.speaker != STOCK_MODES[m.index][1] or m.params != stock_params(m.index)]


# ---------------------------------------------------------------------------------------------
# replace the installed engine
# ---------------------------------------------------------------------------------------------
def plan_replace(dll: PathLike, target: Optional[PathLike] = None, confirm_crash: int = 0) -> InstallPlan:
    """Plan replacing the installed tv_enua.dll with the patched ``dll`` (backup first, once).

    Errors (in ``plan.errors``) when ``dll`` is not a TruVoice 6.0.0.10 DLL, has another engine CLSID
    (use :func:`plan_add_engine`), when TruVoice is not installed, or the target path is not ANSI. A DLL
    whose listed modes hold values known to crash TruVoice (:meth:`TruVoiceDLL.crash_findings`) gets a
    plan error unless ``confirm_crash=2`` (the user confirmed twice)."""
    from . import registered_dll
    src = os.path.abspath(os.fspath(dll))
    if not os.path.isfile(src):
        raise InstallError('TruVoice DLL not found: %s' % src)
    tgt = os.path.abspath(os.fspath(target)) if target is not None else registered_dll()
    manifest_path, backup_dir = _state(ITEM_ID)
    plan = InstallPlan(kind='lh-install', item_id=ITEM_ID, target_dir=os.path.dirname(tgt) if tgt else None)
    try:
        tv = TruVoiceDLL.load(src)
    except Exception as e:
        plan.errors.append('%s is not a supported TruVoice DLL: %s' % (os.path.basename(src), e))
        return plan
    plan.modes = _modes(tv)
    if tv.engine_clsid.upper() != ENGINE_CLSID:
        plan.errors.append('%s has its own engine CLSID %s; it cannot replace the stock engine (whose CLSID is '
                           'registered) - install it with plan_add_engine() instead' % (os.path.basename(src), tv.engine_clsid))
    if tv.mode_count < NUM_SLOTS:
        plan.errors.append('%s lists only %d mode(s); a replacement of the stock engine must keep all ten (Genie, '
                           'Merlin, Peedy and Robby use them)' % (os.path.basename(src), tv.mode_count))
    if not tgt or not os.path.isfile(tgt):
        plan.errors.append('TruVoice is not installed (no registered tv_enua.dll); install the L&H TruVoice '
                           'American English engine (tv_enua.exe) first')
        return plan
    bad = ansi_problem(tgt)
    if bad:
        plan.errors.append('%s has characters outside the ANSI code page (%r)' % (tgt, bad))
    changed = tv.differs_from_stock()
    if not changed:
        plan.warnings.append('%s is identical to the stock engine in every speaker setting' % os.path.basename(src))
    else:
        slots = sorted({c.split()[1] for c in changed if c.startswith('slot ')})
        if slots:
            plan.warnings.append('every program and MS Agent character that uses TruVoice mode slot(s) %s will speak '
                                 'with the new settings (Genie, Merlin, Peedy and Robby use TruVoice modes)'
                                 % ', '.join(slots))
        # a whispering slot 0 holds its whisper level there and adds no breath to the other voices (measured)
        if not tv.modes[0].whisper and tv.modes[0].params['aspiration'] != stock_params(0)['aspiration']:
            plan.warnings.append('slot 0 (Adult Male #1) has a new breathiness (aspiration %d, stock %d): the engine '
                                 'also applies it to the first 0.1-0.2 s of every utterance of the other TruVoice '
                                 'voices, so all of them get a slightly different breath at the start'
                                 % (tv.modes[0].params['aspiration'], stock_params(0)['aspiration']))
    plan.warnings.append('close every program that speaks with TruVoice (MS Agent applications) first: a loaded '
                         'engine DLL cannot be replaced')
    bak = os.path.join(backup_dir, 'tv_enua.dll')
    plan.steps = [InstallStep('backup', src=tgt, dst=bak, only_if_missing=True),
                  InstallStep('copy', src=src, dst=tgt, sha256=_sha256(src))]
    orig = _sha256(bak) if os.path.isfile(bak) else _sha256(tgt)
    plan.manifest = {'voiceforge_install': MANIFEST_VERSION, 'id': ITEM_ID, 'kind': 'truvoice-engine',
                     'installed': datetime.datetime.now().isoformat(timespec='seconds'),
                     'target_dir': os.path.dirname(tgt), 'clsid': ENGINE_CLSID,
                     'files': [{'path': tgt, 'sha256': _sha256(src), 'backup': bak, 'original_sha256': orig}],
                     'modes': plan.modes, 'changes': changed}
    if orig.lower() != STOCK_SHA256:
        plan.warnings.append('the file that will be backed up is not the stock TruVoice 6.0.0.10 build (it may be an '
                             'earlier VoiceForge install); an existing backup is kept')
    plan.steps.append(InstallStep('write-manifest', dst=manifest_path, data=json.dumps(plan.manifest, indent=1)))
    _check_crash(plan, confirm_crash)
    return plan


def _check_crash(plan: InstallPlan, confirm_crash: int) -> None:
    """Crash-tier values in the plan's DLL: a plan error unless confirmed twice (then a warning)."""
    from ..install import check_crash
    check_crash(plan, confirm_crash)


def _refuse_crash(plan: InstallPlan, confirm_crash: Optional[int]) -> None:
    """Raise InstallError when the plan's DLL holds crash-tier values that were not confirmed twice (when
    the plan was made or now): every way of writing an install script re-checks the file itself."""
    from .. import limits
    from ..install import crash_findings
    if limits.confirm_crash_ok(confirm_crash) or limits.confirm_crash_ok(getattr(plan, 'confirm_crash', 0)):
        return
    found = crash_findings(plan)
    if found:
        raise InstallError(limits.require_crash_confirmation(found, 0, 'this TruVoice engine')[0])


def plan_restore() -> InstallPlan:
    """Plan putting the backed-up original tv_enua.dll back."""
    from . import registered_dll
    manifest_path, backup_dir = _state(ITEM_ID)
    tgt = registered_dll()
    bak = os.path.join(backup_dir, 'tv_enua.dll')
    plan = InstallPlan(kind='lh-restore', item_id=ITEM_ID, target_dir=os.path.dirname(tgt) if tgt else None)
    if not tgt:
        plan.errors.append('TruVoice is not installed')
        return plan
    if not os.path.isfile(bak):
        plan.errors.append('no backup of the original tv_enua.dll (looked for %s)' % bak)
        return plan
    plan.steps = [InstallStep('restore', src=bak, dst=tgt, sha256=_sha256(bak)),
                  InstallStep('delete-manifest', dst=manifest_path)]
    plan.warnings.append('close every program that speaks with TruVoice first')
    return plan


# ---------------------------------------------------------------------------------------------
# add as an additional engine
# ---------------------------------------------------------------------------------------------
@dataclass
class RegistryValue:
    """One REG_SZ value in the 32-bit registry view. ``hive`` 'HKLM'; ``key`` relative to SOFTWARE (the
    script inserts WOW6432Node on 64-bit Windows); ``name`` '' = (Default)."""
    key: str
    name: str
    value: str

    def describe(self) -> str:
        return 'set HKLM\\SOFTWARE\\[WOW6432Node\\]%s [%s] = %s' % (self.key, self.name or '(Default)', self.value)


CHECK_STEP = 'check-registry'
"""Action of the first step of a :class:`TruVoiceEnginePlan`: the script checks (read only) that the
engine CLSID and engine name are not registered for another DLL. The generic
:func:`voiceforge.install.apply` does not know this action, so it stops at this step, before it has
changed anything, instead of copying the DLL without registering it."""
REGISTRY_STEP = 'set-registry'


@dataclass
class TruVoiceEnginePlan(InstallPlan):
    """Plan to register a patched TruVoice copy as an additional SAPI 4 engine.

    ``steps`` in order: a read-only registry check (:data:`CHECK_STEP`), the file copy, one
    ``'set-registry'`` step per value (``dst`` = key below ``HKLM\\SOFTWARE``, ``detail`` = value name,
    ``data`` = value) and the install record. ``registry`` holds the same values as
    :class:`RegistryValue` s and ``registry_keys`` the keys the uninstall removes. ``mode_guid`` /
    ``mode_name`` name the character's mode (the TTSModeID for MS Agent; empty when unknown).

    Only :meth:`write_script` can carry such a plan out. The generic
    :func:`voiceforge.install.write_install_script` refuses its kind, and the generic
    :func:`voiceforge.install.apply` stops at the first step (an unknown action) without changing
    anything, because it cannot write the registry."""
    registry: list = field(default_factory=list)
    registry_keys: list = field(default_factory=list)
    engine_key: str = ''
    clsid: str = ''
    mode_guid: str = ''
    mode_name: str = ''

    def describe(self) -> str:
        lines = ['TruVoice engine plan %s (target %s)' % (self.item_id, self.target_dir)]
        for m in self.modes:
            lines.append('  mode %-48s %s' % (m.get('name'), m.get('guid')))
        for n, s in enumerate(self.steps, 1):
            if s.action == REGISTRY_STEP:
                text = RegistryValue(s.dst or '', s.detail or '', s.data or '').describe()
            elif s.action == CHECK_STEP:
                text = 'check that CLSID %s and engine name %s are not registered for another DLL' % (
                    self.clsid, self.engine_key)
            else:
                text = s.describe()
            lines.append('  %2d. %s' % (n, text))
        lines += ['  ERROR: ' + e for e in self.errors]
        lines += ['  warning: ' + w for w in self.warnings]
        if self.mode_guid:
            lines.append('  MS Agent: Character.TTSModeID = "%s"%s'
                         % (self.mode_guid, '  (%s)' % self.mode_name if self.mode_name else ''))
        else:
            changed = [m for m in self.modes if m.get('changed')]
            if changed:
                lines.append('  MS Agent: Character.TTSModeID = the GUID of the mode you made: '
                             + ', '.join('%s = "%s"' % (m['name'], m['guid']) for m in changed))
        return '\n'.join(lines)

    def write_script(self, path: PathLike, confirm_crash: Optional[int] = None) -> str:
        """Write the elevated PowerShell install script; returns its path. A DLL with values known to crash
        TruVoice is refused (InstallError) unless the plan was made with ``confirm_crash=2`` or
        ``confirm_crash=2`` is given here."""
        _refuse_crash(self, confirm_crash)
        return _write_engine_script(self, path, uninstall=False)

    def write_uninstall_script(self, path: PathLike) -> str:
        """Write the PowerShell script that removes this engine again (registry entries, DLL, record)."""
        return _write_engine_script(self, path, uninstall=True)


def default_engine_dir() -> Optional[str]:
    """Folder for additional engines: next to the stock one (``%WINDIR%\\lhsp\\tv``)."""
    from . import registered_dll
    reg = registered_dll()
    if reg:
        return os.path.dirname(reg)
    win = os.environ.get('WINDIR') or os.environ.get('SystemRoot')
    return os.path.join(win, 'lhsp', 'tv') if win else None


def plan_add_engine(dll: PathLike, target_dir: Optional[PathLike] = None, file_name: Optional[str] = None,
                    description: Optional[str] = None, mode_guid: Optional[str] = None,
                    confirm_crash: int = 0) -> TruVoiceEnginePlan:
    """Plan registering the patched ``dll`` (which must have its own identity, see
    :meth:`TruVoiceDLL.new_identity`) as an additional SAPI 4 engine. The DLL is copied to
    ``target_dir`` (default ``%WINDIR%\\lhsp\\tv``) as ``file_name`` (default ``vf_<engine key>.dll``).

    ``mode_guid`` is the character's mode (its TTSModeID, e.g. ``built['mode_guid']``); it must be
    one of the modes the DLL lists. Without it the plan names the mode itself when the DLL lists a
    single mode or exactly one listed mode differs from the stock engine.

    A DLL whose listed modes hold values known to crash TruVoice gets a plan error unless
    ``confirm_crash=2`` (asked twice): a crash inside MS Agent closes the whole program."""
    src = os.path.abspath(os.fspath(dll))
    if not os.path.isfile(src):
        raise InstallError('TruVoice DLL not found: %s' % src)
    tv = TruVoiceDLL.load(src)
    item_id = 'tv-engine-%s' % tv.engine_clsid.strip('{}').lower()
    manifest_path, _ = _state(item_id)
    tdir = os.path.abspath(os.fspath(target_dir)) if target_dir is not None else default_engine_dir()
    plan = TruVoiceEnginePlan(kind='tv-engine-install', item_id=item_id, target_dir=tdir,
                              engine_key=tv.engine_key, clsid=tv.engine_clsid)
    plan.modes = _modes(tv)
    changed = set(_changed_slots(tv))
    for m in plan.modes:
        m['changed'] = m['slot'] in changed
    if mode_guid:
        hit = [m for m in plan.modes if m['guid'].upper() == str(mode_guid).strip().upper()]
        if hit:
            plan.mode_guid, plan.mode_name = hit[0]['guid'], hit[0]['name']
        else:
            plan.errors.append('mode %s is not listed by %s (it lists %s)' % (
                mode_guid, os.path.basename(src), ', '.join(m['guid'] for m in plan.modes)))
    else:
        cand = plan.modes if len(plan.modes) == 1 else [m for m in plan.modes if m['changed'] and not m['phone']]
        if len(cand) == 1:
            plan.mode_guid, plan.mode_name = cand[0]['guid'], cand[0]['name']
    if tv.engine_clsid.upper() == ENGINE_CLSID:
        plan.errors.append('%s still has the stock engine CLSID; give it its own identity '
                           '(TruVoiceDLL.new_identity()) or use plan_replace()' % os.path.basename(src))
    if not tdir:
        plan.errors.append('no target folder (Windows folder unknown); pass target_dir')
        return plan
    name = file_name or 'vf_%s.dll' % ''.join(c if c.isalnum() else '_' for c in tv.engine_key).lower()
    tgt = os.path.join(tdir, name)
    bad = ansi_problem(tgt)
    if bad:
        plan.errors.append('%s has characters outside the ANSI code page (%r)' % (tgt, bad))
    if os.path.normcase(os.path.basename(tgt)) == 'tv_enua.dll':
        plan.errors.append('the additional engine may not be called tv_enua.dll')
    desc = description or 'VoiceForge TruVoice engine %s' % tv.engine_key
    clsid_key = 'Classes\\CLSID\\%s' % tv.engine_clsid
    plan.registry = [RegistryValue(clsid_key, '', desc),
                     RegistryValue(clsid_key + '\\InprocServer32', '', tgt),
                     RegistryValue(clsid_key + '\\InprocServer32', 'ThreadingModel', 'Apartment'),
                     RegistryValue('Voice\\TextToSpeech\\Engine', tv.engine_key, tv.engine_clsid)]
    plan.registry_keys = [clsid_key]
    plan.steps = [InstallStep(CHECK_STEP, dst=tgt, detail='CLSID %s, engine name %s' % (tv.engine_clsid, tv.engine_key)),
                  InstallStep('copy', src=src, dst=tgt, sha256=_sha256(src))]
    plan.steps += [InstallStep(REGISTRY_STEP, dst=r.key, detail=r.name, data=r.value) for r in plan.registry]
    plan.manifest = {'voiceforge_install': MANIFEST_VERSION, 'id': item_id, 'kind': 'truvoice-extra-engine',
                     'installed': datetime.datetime.now().isoformat(timespec='seconds'), 'target_dir': tdir,
                     'clsid': tv.engine_clsid, 'engine_key': tv.engine_key,
                     'files': [{'path': tgt, 'sha256': _sha256(src), 'backup': None}],
                     'registry': [r.__dict__ for r in plan.registry], 'modes': plan.modes,
                     'mode_guid': plan.mode_guid or None}
    plan.steps.append(InstallStep('write-manifest', dst=manifest_path, data=json.dumps(plan.manifest, indent=1)))
    plan.warnings.append('restart programs that use SAPI 4 voices (MS Agent applications) to see the new modes')
    _check_crash(plan, confirm_crash)
    return plan


def _q(s: str) -> str:
    """Single-quoted PowerShell literal (inputs are ASCII/ANSI-checked; quotes doubled)."""
    if any(ord(c) < 32 for c in s):
        raise InstallError('control character in %r' % s)
    return "'" + s.replace("'", "''").replace('‘', '‘‘').replace('’', '’’') + "'"


_HEADER = r'''#Requires -RunAsAdministrator
# {title}
# Generated by VoiceForge on {when}. Run from an elevated PowerShell:
#     powershell -NoProfile -ExecutionPolicy Bypass -File "{script}"
{plan_lines}
Set-StrictMode -Version 2
$ErrorActionPreference = 'Stop'
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {{
    throw 'This script changes system folders and the registry: run it as administrator.'
}}
function Assert-Sha256([string]$Path, [string]$Expected) {{
    $h = (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash
    if ($h -ne $Expected) {{ throw "SHA-256 of $Path is $h, expected $Expected (file changed since the plan was made)" }}
}}
# SAPI 4 is 32-bit: on 64-bit Windows its registry lives under WOW6432Node
if ([Environment]::Is64BitOperatingSystem) {{ $sw = 'HKLM:\SOFTWARE\WOW6432Node' }} else {{ $sw = 'HKLM:\SOFTWARE' }}
function Set-Value([string]$Key, [string]$Name, [string]$Value) {{
    $k = Join-Path $sw $Key
    if (-not (Test-Path -LiteralPath $k)) {{ New-Item -Path $k -Force | Out-Null }}
    if ($Name -eq '') {{ Set-Item -LiteralPath $k -Value $Value }}
    else {{ New-ItemProperty -LiteralPath $k -Name $Name -PropertyType String -Value $Value -Force | Out-Null }}
    Write-Host "set $k [$Name] = $Value"
}}
'''


def _write_engine_script(plan: TruVoiceEnginePlan, path: PathLike, uninstall: bool) -> str:
    if not plan.ok:
        raise InstallError('plan has errors:\n  ' + '\n  '.join(plan.errors))
    path = os.path.abspath(os.fspath(path))
    title = ('Remove VoiceForge TruVoice engine %s' if uninstall else 'Install VoiceForge TruVoice engine %s') % plan.engine_key
    plan_lines = '\n'.join('#   ' + ''.join(c if 32 <= ord(c) < 127 else '?' for c in line)
                           for line in plan.describe().split('\n'))
    text = _HEADER.format(title=title, when=datetime.datetime.now().isoformat(timespec='seconds'), script=path,
                          plan_lines=plan_lines)
    body = []
    copies = [s for s in plan.steps if s.action == 'copy']
    manifests = [s for s in plan.steps if s.action == 'write-manifest']
    if not uninstall:
        for s in plan.steps:                      # in plan order: check, copy, registry, record
            if s.action == CHECK_STEP:
                body += _check_lines(plan, s.dst or '')
            elif s.action == 'copy':
                body += ['Assert-Sha256 %s %s' % (_q(s.src), _q(s.sha256)),
                         'New-Item -ItemType Directory -Force -Path %s | Out-Null' % _q(os.path.dirname(s.dst)),
                         'Copy-Item -LiteralPath %s -Destination %s -Force' % (_q(s.src), _q(s.dst)),
                         'Assert-Sha256 %s %s' % (_q(s.dst), _q(s.sha256)),
                         'Write-Host %s' % _q('installed ' + s.dst)]
            elif s.action == REGISTRY_STEP:
                body.append('Set-Value %s %s %s' % (_q(s.dst or ''), _q(s.detail or ''), _q(s.data or '')))
            elif s.action == 'write-manifest':
                body += ['New-Item -ItemType Directory -Force -Path %s | Out-Null' % _q(os.path.dirname(s.dst)),
                         'Set-Content -LiteralPath %s -Value %s -Encoding UTF8'
                         % (_q(s.dst), _q(json.dumps(json.loads(s.data or '{}')))),
                         'Write-Host %s' % _q('recorded ' + s.dst)]
            else:
                raise InstallError('unknown step %r in a TruVoice engine plan' % s.action)
        done = 'Done. Restart programs that use SAPI 4 voices. New modes: ' + ', '.join(m['name'] for m in plan.modes)
        if plan.mode_guid:
            done += '. MS Agent TTSModeID: ' + plan.mode_guid
        body.append('Write-Host %s' % _q(done))
    else:
        eng = [r for r in plan.registry if r.key == 'Voice\\TextToSpeech\\Engine']
        for r in eng:
            body.append('$k = Join-Path $sw %s; if (Test-Path -LiteralPath $k) { Remove-ItemProperty -LiteralPath $k '
                        '-Name %s -ErrorAction SilentlyContinue }' % (_q(r.key), _q(r.name)))
        for k in plan.registry_keys:
            body.append('$k = Join-Path $sw %s; if (Test-Path -LiteralPath $k) { Remove-Item -LiteralPath $k -Recurse '
                        '-Force; Write-Host "removed $k" }' % _q(k))
        for s in copies:
            body.append('if (Test-Path -LiteralPath %s) { Remove-Item -LiteralPath %s -Force; Write-Host %s }'
                        % (_q(s.dst), _q(s.dst), _q('removed ' + s.dst)))
        for s in manifests:
            body.append('if (Test-Path -LiteralPath %s) { Remove-Item -LiteralPath %s -Force }' % (_q(s.dst), _q(s.dst)))
        body.append('Write-Host %s' % _q('Done. The stock TruVoice engine was not touched.'))
    text += '\n'.join(body) + '\n'
    with open(path, 'w', encoding='utf-8-sig', newline=_CRLF) as f:
        f.write(text)
    return path


def _check_lines(plan: TruVoiceEnginePlan, target: str) -> list[str]:
    """PowerShell that stops the script (read only) when the CLSID or the engine name is already
    registered for another DLL / another engine. A reinstall over the same file passes."""
    clsid_key = 'Classes\\CLSID\\%s\\InprocServer32' % plan.clsid
    return [
        '$k = Join-Path $sw %s' % _q(clsid_key),
        "if (Test-Path -LiteralPath $k) { $cur = (Get-Item -LiteralPath $k).GetValue(''); "
        'if ($cur -and ($cur -ne %s)) { throw (%s + $cur + %s) } }'
        % (_q(target), _q('CLSID %s is already registered for ' % plan.clsid), _q('; uninstall that engine first')),
        '$k = Join-Path $sw %s' % _q('Voice\\TextToSpeech\\Engine'),
        'if (Test-Path -LiteralPath $k) { $cur = (Get-Item -LiteralPath $k).GetValue(%s); '
        'if ($cur -and ($cur -ne %s)) { throw (%s + $cur) } }'
        % (_q(plan.engine_key), _q(plan.clsid), _q('the engine name %s is already used by ' % plan.engine_key)),
        'Write-Host %s' % _q('registry check passed: CLSID and engine name are free'),
    ]


def write_install_script(plan: InstallPlan, path: PathLike, confirm_crash: Optional[int] = None) -> str:
    """Write the install script for either kind of TruVoice plan. A DLL with values known to crash TruVoice
    is refused (InstallError) unless confirmed twice (``confirm_crash=2`` here or when planning)."""
    if isinstance(plan, TruVoiceEnginePlan):
        return plan.write_script(path, confirm_crash=confirm_crash)
    from ..install import write_install_script as _generic
    return _retitle(_generic(plan, path, confirm_crash=confirm_crash), plan)


def _retitle(path: str, plan: InstallPlan) -> str:
    """The generic writer titles 'lh-install' plans as TTS3000 voice replacements; name TruVoice instead."""
    if plan.item_id != ITEM_ID:
        return path
    with open(path, encoding='utf-8-sig') as f:
        text = f.read()
    text = text.replace('# Replace L&H TTS3000 voice DLL', '# Replace the L&H TruVoice engine (tv_enua.dll)', 1)
    text = text.replace('# Restore original L&H TTS3000 voice DLL', '# Restore the original L&H TruVoice engine (tv_enua.dll)', 1)
    with open(path, 'w', encoding='utf-8-sig', newline=_CRLF) as f:
        f.write(text)
    return path


def write_uninstall_script(plan: InstallPlan, path: PathLike) -> str:
    """Write the script that undoes the install ``plan`` (restores the backup for a replacement)."""
    if isinstance(plan, TruVoiceEnginePlan):
        return plan.write_uninstall_script(path)
    from ..install import write_uninstall_script as _generic
    return _retitle(_generic(plan, path), plan)


def installed_engines() -> list[dict]:
    """VoiceForge TruVoice installs recorded on this machine (read from the install records)."""
    st = os.path.join(paths.install_state_dir(), 'installed')
    out = []
    if not os.path.isdir(st):
        return out
    for n in sorted(os.listdir(st)):
        if n.startswith('tv-') and n.endswith('.json'):
            try:
                with open(os.path.join(st, n), encoding='utf-8') as f:
                    rec = json.load(f)
            except (OSError, ValueError):
                continue
            rec['manifest_path'] = os.path.join(st, n)
            out.append(rec)
    return out
