"""Install custom voices for real SAPI 4 clients (MS Agent, Double Agent, any SAPI 4 program).

Everything here is split into a side-effect-free **plan** and an explicit **execution**:

* ``plan_install_ms(vce)`` / ``plan_uninstall_ms(voice)`` for Microsoft voices (``.vce`` + ``.cfg``);
* ``plan_install_lh(dll, voice)`` / ``plan_restore_lh(voice)`` for replacing an L&H TTS3000 voice DLL;
* ``write_install_script(plan, path)`` writes a PowerShell script (``#Requires -RunAsAdministrator``)
  that performs the plan; ``write_uninstall_script(plan, path)`` writes the script that undoes it;
* ``apply(plan, confirm=True)`` performs the plan from Python. It refuses unless ``confirm=True``
  is passed **and** the process is elevated;
* ``list_custom_installed()`` reports what is installed (from the manifests and a scan).

How the Microsoft engine finds voices (notes/ms-header.md §6, notes/sapi4-oracle.md §8.1):

1. ``msttssyn.dll`` scans its **own folder** for ``*.vce`` then ``*.cfg`` (FindFirstFileA order) and
   publishes one TTS mode per voice and per CFG variant. The folder is the registered
   ``HKCR\\CLSID\\{E0725551-286F-11D0-8E73-00A0C9083363}\\InprocServer32`` path, normally
   ``C:\\Program Files (x86)\\Common Files\\microsoft shared\\SpeechEngines\\TTS``.
2. SAPI 4 (speech.dll) caches the engine's mode list under
   ``HKLM\\SOFTWARE\\[WOW6432Node\\]Voice\\TextToSpeech\\Engine\\{E0725551-...}`` (``Mode0..N``,
   ``Count``) and only re-asks the engine when ``Dirty`` is non-zero (or missing). So an install
   copies the files and sets ``Dirty = 1``; nothing else needs registering.
3. Constraints: mode GUIDs must be unique in the folder (the engine does not de-duplicate,
   ``Select`` takes the first); the path must be representable in the ANSI code page; a ``.cfg``
   variant only appears when its base voice GUID is enumerated; a voice whose ``preference`` beats
   the others takes the PREFERRED flag of its gender (it becomes the default voice).

L&H TTS3000 voices are registry-driven (``HKCR\\CLSID\\{voice}\\MiscInfo\\Name`` = voice DLL path,
notes/sapi4-oracle.md §8.2); a modified voice DLL replaces that file. The original is backed up once
(the first backup is never overwritten) and :func:`plan_restore_lh` puts it back. The new DLL must be
a voice of the same language and gender (its registration block is compared with the target).

What an install changed is recorded in ``%ProgramData%\\VoiceForge\\installed\\<id>.json``
(:func:`voiceforge.paths.install_state_dir`), backups go to ``...\\VoiceForge\\backup\\<id>\\``
(never into the engine folder: a backup named ``x.vcebak`` would still match ``*.vce`` through its
8.3 short name).

Re-installing a Microsoft voice (same mode GUID, so the same record id) follows the earlier record:
files VoiceForge installed are VoiceForge's own copies, never "originals" to back up; the backup of a
file the first install replaced is kept; files of the earlier install that the new one lacks (a
``.cfg`` dropped with ``cfg=False``) are removed (or their original restored). So an uninstall always
returns the engine folder to the state before the first install. Uninstalling a Microsoft voice
deletes the backups it restored.

This module never touches the registry or system folders except inside :func:`apply` with
``confirm=True`` in an elevated process. Tests only plan.

Values known to crash the original engine (the 'crash' tier of :mod:`voiceforge.limits`, ARCHITECTURE 16)
are allowed in extreme mode for previews and WAV export only. Every plan checks the files it would copy
(:func:`crash_findings`: TruVoice speaker parameters, L&H speaker pitch offsets, Microsoft reverb presets,
unit counts and Senone durations) and gets an error for such values unless ``confirm_crash=2`` was given
(the user confirmed twice); :func:`write_install_script` and :func:`apply` check again before anything is
written, also for plans made elsewhere (``voiceforge.tv.install``).
"""
from __future__ import annotations

import base64
import datetime
import hashlib
import inspect
import json
import logging
import os
import re
import shutil
import struct
import tempfile
import unicodedata
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Optional, Union

from . import limits, paths
from .errors import InstallError, VoiceForgeError

log = logging.getLogger('voiceforge.install')

PathLike = Union[str, os.PathLike]

MS_ENGINE_CLSID = '{E0725551-286F-11D0-8E73-00A0C9083363}'
# speech.dll's mode cache of the MS engine (32-bit registry view: WOW6432Node on 64-bit Windows)
MS_ENGINE_CACHE_KEY = r'SOFTWARE\Voice\TextToSpeech\Engine\{E0725551-286F-11d0-8E73-00A0C9083363}'

# Stock files of the engine family (installer [TTSFiles] + [TTSFiles2], ms-header.md §6.6): never
# overwritten or deleted by VoiceForge.
STOCK_MS_FILES = frozenset({
    'sam.vce', 'sam.cfg', 'female.vce', 'female.cfg', 'male.vce', 'male.cfg', 'freddy.vce', 'brutus.vce',
    'malew.vce', 'femalew.vce', 'female8.vce', 'male8.vce', 'female8.cfg', 'male8.cfg', 'msttssyn.dll'})

# L&H TTS3000 voices: language code -> (LANGID, language, female CLSID, male CLSID); the CLSID is
# also the SAPI 4 mode GUID (notes/sapi4-oracle.md §3.3). Voice DLL: <code>vf160.dll / <code>vm160.dll.
LH_VOICES = {
    'eng': (0x0809, 'British English', '{227A0E40-A92A-11D1-B17B-0020AFED142E}', '{227A0E41-A92A-11D1-B17B-0020AFED142E}'),
    'dun': (0x0413, 'Dutch', '{A0DDCA40-A92C-11D1-B17B-0020AFED142E}', '{A0DDCA41-A92C-11D1-B17B-0020AFED142E}'),
    'frf': (0x040C, 'French', '{0879A4E0-A92C-11D1-B17B-0020AFED142E}', '{0879A4E1-A92C-11D1-B17B-0020AFED142E}'),
    'ged': (0x0407, 'German', '{3A1FB760-A92B-11D1-B17B-0020AFED142E}', '{3A1FB761-A92B-11D1-B17B-0020AFED142E}'),
    'iti': (0x0410, 'Italian', '{7EF71700-A92D-11D1-B17B-0020AFED142E}', '{7EF71701-A92D-11D1-B17B-0020AFED142E}'),
    'jpj': (0x0411, 'Japanese', '{A778E060-A936-11D1-B17B-0020AFED142E}', '{A778E061-A936-11D1-B17B-0020AFED142E}'),
    'kok': (0x0412, 'Korean', '{12E0B720-A936-11D1-B17B-0020AFED142E}', '{12E0B721-A936-11D1-B17B-0020AFED142E}'),
    'ptb': (0x0416, 'Brazilian Portuguese', '{8AA08CA0-A1AE-11D3-9BC5-00A0C967A2D1}', '{8AA08CA1-A1AE-11D3-9BC5-00A0C967A2D1}'),
    'rur': (0x0419, 'Russian', '{06377F80-D48E-11D1-B17B-0020AFED142E}', '{06377F81-D48E-11D1-B17B-0020AFED142E}'),
    'spe': (0x040A, 'Spanish', '{2CE326E0-A935-11D1-B17B-0020AFED142E}', '{2CE326E1-A935-11D1-B17B-0020AFED142E}'),
}
# exports the TTS manager fetches from a voice DLL (by ordinal; lh-truvoice.md §1-2)
LH_REQUIRED_EXPORTS = ('vfOpen', 'vfClose', 'vfP2Tic', 'vfGenPcm', 'vfSetSegDb', 'vfSetSpkr', 'vfTuneSpkr')

MANIFEST_VERSION = 1


# =============================================================================================
# plan objects
# =============================================================================================
@dataclass
class InstallStep:
    """One action. ``action``: 'backup' (copy dst -> src location of the backup, ``only_if_missing``
    keeps an earlier backup), 'copy' (src -> dst, verified by ``sha256``), 'restore' (backup src ->
    dst), 'delete' (dst), 'set-dirty' (SAPI 4 mode cache of the MS engine), 'write-manifest'
    (``data`` -> dst), 'delete-manifest' (dst)."""
    action: str
    src: Optional[str] = None
    dst: Optional[str] = None
    sha256: Optional[str] = None
    only_if_missing: bool = False
    data: Optional[str] = None
    detail: str = ''

    def describe(self) -> str:
        a = self.action
        if a == 'copy':
            return 'copy %s -> %s' % (self.src, self.dst)
        if a == 'backup':
            return 'back up %s -> %s%s' % (self.src, self.dst, ' (unless a backup exists)' if self.only_if_missing else '')
        if a == 'restore':
            return 'restore %s -> %s' % (self.src, self.dst)
        if a == 'delete':
            return 'delete %s%s' % (self.dst, ' (%s)' % self.detail if self.detail else '')
        if a == 'set-dirty':
            return 'set HKLM\\%s\\Dirty = 1 (SAPI 4 re-reads the engine\'s voice list)' % _cache_key_display()
        if a == 'write-manifest':
            return 'record the install in %s' % self.dst
        if a == 'delete-manifest':
            return 'remove the install record %s' % self.dst
        return a


@dataclass
class InstallPlan:
    """A complete, checked set of steps. ``errors`` block :func:`apply` and the scripts;
    ``warnings`` are informational. ``modes`` are the TTS modes the plan adds (install) or removes
    (uninstall): ``{name, guid, file, kind, preferred, listed}``."""
    kind: str                      # 'ms-install' | 'ms-uninstall' | 'lh-install' | 'lh-restore' (subclasses: their own)
    item_id: str
    target_dir: Optional[str]
    steps: list[InstallStep] = field(default_factory=list)
    modes: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    manifest: dict = field(default_factory=dict)
    #: 2 when the user confirmed twice that crash-tier values may be installed (see :func:`crash_findings`)
    confirm_crash: int = 0

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict:
        return asdict(self)

    def describe(self) -> str:
        lines = ['%s plan %s (target %s)' % (self.kind, self.item_id, self.target_dir)]
        for m in self.modes:
            lines.append('  mode %-32s %s%s%s' % (m.get('name'), m.get('guid'), '  [PREFERRED]' if m.get('preferred') else '',
                                                 '' if m.get('listed', True) else '  [hidden: tag-only variant]'))
        for i, s in enumerate(self.steps, 1):
            lines.append('  %2d. %s' % (i, s.describe()))
        lines += ['  ERROR: ' + e for e in self.errors]
        lines += ['  warning: ' + w for w in self.warnings]
        if self.kind == 'ms-install':
            listed = [m for m in self.modes if m.get('listed', True)]
            if listed:
                lines.append('  MS Agent: Character.TTSModeID = "%s"' % listed[0]['guid'])
        return '\n'.join(lines)


# =============================================================================================
# helpers
# =============================================================================================
def is_elevated() -> bool:
    """True when this process runs with administrator rights (Windows), or as root elsewhere."""
    if os.name != 'nt':
        return hasattr(os, 'geteuid') and os.geteuid() == 0
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (OSError, AttributeError):
        return False


def _sha256(path: PathLike) -> str:
    h = hashlib.sha256()
    with open(os.fspath(path), 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest().upper()


def ansi_problem(path: str) -> Optional[str]:
    """None if ``path`` is representable in the ANSI code page (msttssyn.dll uses FindFirstFileA
    and an ANSI copy of the path), else the offending characters."""
    enc = 'mbcs' if os.name == 'nt' else 'cp1252'
    bad = []
    for c in path:
        try:
            c.encode(enc, 'strict')
        except UnicodeEncodeError:
            bad.append(c)
    return ''.join(sorted(set(bad))) or None


# ---------------------------------------------------------------------------------------------
# crash-tier values (voiceforge.limits, ARCHITECTURE 16)
# ---------------------------------------------------------------------------------------------
def _ms_crash_findings(path: str) -> list[str]:
    """Crash-tier values in a Microsoft .vce / .cfg: reverb presets outside 1..7, more than 32767 units,
    negative or huge Senone durations (the cheap checks; the writer refuses the per-frame ones)."""
    from .ms.voice import MSVoice
    out: list[str] = []
    name = os.path.basename(path)
    vce = path
    if path.lower().endswith('.cfg'):
        stem = os.path.splitext(path)[0] + '.vce'
        if not os.path.isfile(stem):
            return out
        vce = stem
    try:
        v = MSVoice.load(vce)
    except Exception as e:                           # noqa: BLE001 - the plan reports unreadable voices itself
        log.info('crash check of %s skipped: %s', name, e)
        return out
    if path.lower().endswith('.cfg') or not os.path.isfile(os.path.splitext(vce)[0] + '.cfg'):
        lim = limits.get('ms.reverb_preset')
        for var in list(getattr(v, 'variants', []) or []) + list(getattr(v, 'embedded_variants', []) or []):
            for e in var.get('effects') or []:
                if e.get('kind') == 'reverb' and e.get('preset') is not None and lim.tier(e['preset']) == 'crash':
                    out.append('%s: variant %r: %s' % (name, var.get('mode_name'), lim.problem(e['preset'], True)))
    if path.lower().endswith('.vce'):
        try:
            n = int(v.inventory.n_units)
            if limits.tier('ms.unit_count', n) == 'crash':
                out.append('%s: %d units: %s' % (name, n, limits.get('ms.unit_count').band(n).why))
            durs = [float(r.dur_mean) for r in v.senones.records]
            lim = limits.get('ms.dur_mean')
            bad = [d for d in durs if lim.tier(d) == 'crash']
            if bad:
                out.append('%s: %d Senone duration(s) such as %g ms: %s' % (name, len(bad), bad[0], lim.band(bad[0]).why))
        except Exception as e:                       # noqa: BLE001
            log.info('crash check of %s incomplete: %s', name, e)
    return out


def _dll_crash_findings(path: str) -> list[str]:
    """Crash-tier values in a TruVoice engine copy (its listed modes) or an L&H TTS3000 voice DLL (speaker
    pitch offsets that crash or hang the engine, lh-truvoice 5.2)."""
    from .errors import FormatError
    name = os.path.basename(path)
    try:
        from .tv.engine import TruVoiceDLL
        return ['%s: %s' % (name, m) for m in TruVoiceDLL.load(path).crash_findings()]
    except (FormatError, VoiceForgeError, OSError, ValueError):
        pass
    try:
        from .lh.voicefont import VoiceFont
        vf = VoiceFont.load(path)
    except Exception as e:                           # noqa: BLE001 - not a voice DLL: the plan says so
        log.info('crash check of %s skipped: %s', name, e)
        return []
    lim = limits.get('tts3000.speaker_pitch')
    out = []
    for i, spk in enumerate(getattr(vf, 'speakers', []) or [], 1):
        try:
            pv = int(spk['pitch'])
        except (KeyError, TypeError, ValueError):
            continue
        b = lim.band(pv)
        if b is not None and b.tier == 'crash':
            out.append('%s: speaker preset %d pitch offset %d: %s' % (name, i, pv, b.why))
    return out


_CRASH_CACHE: dict = {}
_CRASH_CACHE_MAX = 64


def _file_crash_findings(f: str) -> list[str]:
    """:func:`crash_findings` of one file, cached by (path, size, mtime): a plan and its script check the same
    files."""
    try:
        st = os.stat(f)
        key = (os.path.normcase(os.path.abspath(f)), st.st_size, st.st_mtime_ns)
    except OSError:
        return []
    if key in _CRASH_CACHE:
        return list(_CRASH_CACHE[key])
    low = f.lower()
    if low.endswith(('.vce', '.cfg')):
        out = _ms_crash_findings(f)
    elif low.endswith('.dll'):
        out = _dll_crash_findings(f)
    else:
        out = []
    if len(_CRASH_CACHE) >= _CRASH_CACHE_MAX:
        _CRASH_CACHE.clear()
    _CRASH_CACHE[key] = list(out)
    return out


def crash_findings(paths_or_plan: Any) -> list[str]:
    """Messages for values known to crash the original engine (the 'crash' tier of :mod:`voiceforge.limits`)
    in the voice files of a plan (its 'copy' sources) or in a list of paths; ``[]`` when there are none."""
    if isinstance(paths_or_plan, InstallPlan):
        files = [st.src for st in paths_or_plan.steps if st.action == 'copy' and st.src]
    elif isinstance(paths_or_plan, (str, os.PathLike)):
        files = [os.fspath(paths_or_plan)]
    else:
        files = [os.fspath(f) for f in paths_or_plan]
    out: list[str] = []
    seen = set()
    for f in files:
        k = os.path.normcase(os.path.abspath(f))
        if k in seen or not os.path.isfile(f):
            continue
        seen.add(k)
        out += _file_crash_findings(f)
    return out


def check_crash(plan: InstallPlan, confirm_crash: int = 0) -> list[str]:
    """Add the crash-tier findings of ``plan`` to its errors (or, with ``confirm_crash=2``, to its warnings)
    and remember the confirmation in ``plan.confirm_crash``. Returns the findings."""
    if limits.confirm_crash_ok(confirm_crash):
        plan.confirm_crash = int(confirm_crash)
    found = crash_findings(plan)
    if not found:
        return found
    errs = limits.require_crash_confirmation(found, plan.confirm_crash, 'this voice')
    for e in errs:
        if e not in plan.errors:
            plan.errors.append(e)
    if not errs:
        w = 'installing values known to crash the original engine (confirmed twice): ' + '; '.join(found)
        if w not in plan.warnings:
            plan.warnings.append(w)
    return found


def _installs(plan: InstallPlan) -> bool:
    """True for a plan that puts voice files in place ('ms-install', 'lh-install', 'tv-engine-install', ...)."""
    k = plan.kind or ''
    return k.endswith('install') and not k.endswith('uninstall')


def _refuse_crash(plan: InstallPlan, confirm_crash: Optional[int]) -> None:
    """Raise InstallError when the plan's files hold crash-tier values that were not confirmed twice (at
    plan time or now)."""
    if confirm_crash is not None and limits.confirm_crash_ok(confirm_crash):
        return
    if limits.confirm_crash_ok(getattr(plan, 'confirm_crash', 0)):
        return
    found = crash_findings(plan)
    if found:
        raise InstallError(limits.require_crash_confirmation(found, 0, 'this voice')[0])


def _braced(g: str) -> str:
    return '{%s}' % str(uuid.UUID(g.strip('{}'))).upper()


def _cache_key_display() -> str:
    return MS_ENGINE_CACHE_KEY.replace('SOFTWARE\\', 'SOFTWARE\\WOW6432Node\\', 1) if _is_64bit_windows() else MS_ENGINE_CACHE_KEY


def _is_64bit_windows() -> bool:
    return os.name == 'nt' and (os.environ.get('PROCESSOR_ARCHITEW6432') or os.environ.get('PROCESSOR_ARCHITECTURE', '')).upper() in ('AMD64', 'ARM64', 'IA64')


def _state_paths(item_id: str) -> tuple[str, str]:
    """(manifest path, backup folder) of an install item."""
    st = paths.install_state_dir()
    return os.path.join(st, 'installed', item_id + '.json'), os.path.join(st, 'backup', item_id)


def _slug(name: str) -> str:
    s = re.sub(r'[^A-Za-z0-9_-]+', '_', name).strip('_').lower()
    return s or 'voice'


def _stream_names(path: str) -> list[str]:
    from .cfb import CompoundFile
    return CompoundFile.open(path).names()


def _simulate(files: list[str]) -> list[dict]:
    """Modes msttssyn.dll would publish for these files in this scan order (voiceforge.ms.header)."""
    from .ms import header
    return header.simulate_enumeration(files)


def _mode_rows(sim: list[dict]) -> list[dict]:
    out = []
    for m in sim:
        info = m['info']
        out.append({'name': info['mode_name'], 'guid': _braced(info['mode_id']) if info['mode_id'].strip('0-') else None,
                    'file': m['file'], 'kind': m['kind'], 'cfg_index': m['cfg_index'],
                    'preferred': bool(info['features'] & 0x4000), 'listed': bool(m['listed']),
                    'gender': info['gender']})
    return out


def _scan_order(dirpath: str, names: list[str]) -> list[str]:
    """FindFirstFile order of ``names`` once they are in ``dirpath``: NTFS returns names sorted by
    their upper-case form; other file systems (FAT/exFAT) return creation order, i.e. the files
    already there in ``os.listdir`` order followed by the new ones."""
    existing = os.listdir(dirpath) if os.path.isdir(dirpath) else []
    have = {n.lower() for n in existing}
    fresh = [n for n in names if n.lower() not in have]
    if _filesystem(dirpath) == 'NTFS':
        return sorted(existing + fresh, key=lambda n: n.upper())
    return existing + fresh          # overwritten files keep their directory slot


def _filesystem(dirpath: str) -> str:
    if os.name != 'nt':
        return 'posix'
    try:
        import ctypes
        root = os.path.splitdrive(os.path.abspath(dirpath))[0] + '\\'
        buf = ctypes.create_unicode_buffer(64)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(root, None, 0, None, None, None, buf, 64)
        return buf.value if ok else 'unknown'
    except (OSError, AttributeError):
        return 'unknown'


def _read_manifests() -> list[dict]:
    d = os.path.join(paths.install_state_dir(), 'installed')
    out = []
    if not os.path.isdir(d):
        return out
    for n in sorted(os.listdir(d)):
        if not n.lower().endswith('.json'):
            continue
        p = os.path.join(d, n)
        try:
            with open(p, encoding='utf-8-sig') as f:
                m = json.load(f)
        except (OSError, ValueError) as e:
            log.warning('unreadable install record %s: %s', p, e)
            continue
        m['manifest_path'] = p
        out.append(m)
    return out


def _pkey(path: str) -> str:
    """Comparison key of a path: Windows file names are case-insensitive (so are this module's checks
    on every platform: an install target is a Windows folder)."""
    return os.path.normcase(os.path.abspath(path)).lower()


def _ms_record(item_id: str, target: str) -> tuple[Optional[dict], Optional[dict]]:
    """(install record of ``item_id`` in ``target``, record of ``item_id`` for another folder)."""
    here = other = None
    for m in _read_manifests():
        if m.get('id') != item_id or m.get('kind') != 'ms-voice':
            continue
        if _pkey(m.get('target_dir') or '') == _pkey(target):
            here = m
        else:
            other = m
    return here, other


def _undo_file_steps(f: dict, plan: InstallPlan, drop_backup: bool) -> list[InstallStep]:
    """Steps that take one recorded file ``{path, backup}`` out again: put the original back from
    its backup (then, with ``drop_backup``, delete the backup, which is no longer needed), or delete
    the file VoiceForge created. A recorded backup that has gone missing is reported and the file is
    deleted instead (the original is lost either way; an uninstall that stops on it would be worse)."""
    bak = f.get('backup')
    if bak and not os.path.isfile(bak):
        plan.warnings.append('the backup %s of the original %s is missing; the file is deleted instead of restored'
                             % (bak, os.path.basename(f['path'])))
        bak = None
    if not bak:
        return [InstallStep('delete', dst=f['path'])]
    steps = [InstallStep('restore', src=bak, dst=f['path'], sha256=_sha256(bak))]
    if drop_backup:
        steps.append(InstallStep('delete', dst=bak, detail='the backup, now restored'))
    return steps


# =============================================================================================
# Microsoft voices
# =============================================================================================
def plan_install_ms(vce: Any, cfg: Union[PathLike, None, bool] = None, target_dir: Optional[PathLike] = None,
                    replace: bool = False, confirm_crash: int = 0) -> InstallPlan:
    """Plan installing a Microsoft voice so that SAPI 4 clients list it.

    * ``vce``: a ``.vce`` path or an :class:`voiceforge.ms.voice.MSVoice` (saved to a staging
      folder in the work dir first, as ``<name>.vce`` + ``.cfg``);
    * ``cfg``: None = the same-stem ``.cfg`` next to the ``.vce`` if there is one, False = none,
      or a path;
    * ``target_dir``: default = the folder of the registered msttssyn.dll;
    * ``replace``: allow overwriting a non-stock file of the same name that holds another voice.

    Checks: readable voice header and fresh, non-null, unique mode GUIDs (against every voice already
    in the folder); stock files are never overwritten; ANSI-representable paths; variants whose base
    voice is missing; PREFERRED changes; display-name collisions; values known to crash the engine
    (an error unless ``confirm_crash=2``, see :func:`crash_findings`). The predicted mode list after the
    install comes from the engine's scan rules (``voiceforge.ms.header.simulate_enumeration``)."""
    files, staged = _source_files(vce, cfg)
    target = os.fspath(target_dir) if target_dir is not None else paths.installed_ms_engine_dir()
    base_id = 'ms-pending'
    plan = InstallPlan(kind='ms-install', item_id=base_id, target_dir=target)
    if staged:
        plan.warnings.append('voice staged to %s' % os.path.dirname(files[0]))
    if not target:
        plan.errors.append('the Microsoft TTS engine (msttssyn.dll) is not registered on this machine: run '
                           'vSamVoiceInstaller.exe (or the Mary/Mike installer) from the pack first')
        return plan
    if not os.path.isdir(target):
        plan.errors.append('target folder %s does not exist' % target)
        return plan

    # --- the new files on their own
    new_sim = _simulate(files)
    new_rows = _mode_rows(new_sim)
    vce_rows = [r for r in new_rows if r['kind'] == 'vce']
    if not vce_rows:
        plan.errors.append('%s: the engine would reject this .vce (unreadable compound file, missing VcHeader '
                           'or unknown format GUID)' % files[0])
        return plan
    base_guid = vce_rows[0]['guid']
    if not base_guid:
        plan.errors.append('%s: the voice has a NULL mode GUID' % files[0])
        return plan
    plan.item_id = 'ms-' + base_guid.strip('{}').lower()
    manifest_path, backup_dir = _state_paths(plan.item_id)
    # an earlier install of this voice (same record id): its files are VoiceForge's own copies
    prior, elsewhere = _ms_record(plan.item_id, target)
    if elsewhere is not None and prior is None:
        plan.warnings.append('the install record %s describes this voice in another folder (%s); this install '
                             'replaces that record, so that copy will no longer be tracked (uninstall it first)'
                             % (elsewhere['manifest_path'], elsewhere.get('target_dir')))
    prior_files = {_pkey(f['path']): f for f in (prior or {}).get('files', []) if f.get('path')}
    for p in files[1:]:
        n_cfg = sum(1 for s in _stream_names(p) if re.fullmatch(r'CFG\d+', s, re.I))
        got = sum(1 for r in new_rows if r['file'] == os.path.basename(p))
        if got < n_cfg:
            plan.warnings.append('%s: %d of %d CFG variants will not appear (base voice GUID not found, '
                                 'version != 1 or missing streams)' % (os.path.basename(p), n_cfg - got, n_cfg))

    # --- file-level checks
    names = [os.path.basename(p) for p in files]
    existing = {n.lower(): n for n in os.listdir(target)}
    # the destination keeps the spelling of a file that is already there (Windows names are
    # case-insensitive: 'casevoice.vce' replaces 'CaseVoice.vce', and backup/restore must agree)
    dsts = [os.path.join(target, existing.get(n.lower(), n)) for n in names]
    new_keys = {_pkey(d) for d in dsts}
    # files of the earlier install that this one does not bring: removed (or their original restored)
    dropped = [f for k, f in prior_files.items() if k not in new_keys]
    dropped_names = {os.path.basename(f['path']).lower() for f in dropped
                     if _pkey(os.path.dirname(f['path'])) == _pkey(target)}
    replaced = []
    for src, n, dst in zip(files, names, dsts):
        if n.lower() in STOCK_MS_FILES:
            plan.errors.append('%s is a stock file of the Microsoft engine; rename your voice file' % n)
        bad = ansi_problem(dst)
        if bad:
            plan.errors.append('%s contains characters outside the ANSI code page (%r); the engine could not '
                               'open it' % (dst, bad))
        if not n.lower().endswith(('.vce', '.cfg')):
            plan.errors.append('%s: only .vce and .cfg files can be installed' % n)
        if n.lower() in existing:
            replaced.append(existing[n.lower()])

    # --- what the engine will list before and after
    before_files = [os.path.join(target, n) for n in os.listdir(target) if n.lower().endswith(('.vce', '.cfg'))]
    before = _mode_rows(_simulate(before_files))
    order = [n for n in _scan_order(target, names) if n.lower() not in dropped_names]
    src_of = {n.lower(): p for p, n in zip(files, names)}
    after_files = [src_of.get(n.lower(), os.path.join(target, n)) for n in order if n.lower().endswith(('.vce', '.cfg'))]
    after = _mode_rows(_simulate(after_files))
    new_set = {n.lower() for n in names}
    added = [r for r in after if r['file'].lower() in new_set]
    kept = [r for r in after if r['file'].lower() not in new_set]
    plan.modes = added

    # duplicate GUIDs
    seen: dict[str, dict] = {}
    for r in added:
        if r['guid'] and r['guid'] in seen:
            plan.errors.append('mode GUID %s is used twice in the new files (%s and %s)' % (r['guid'], seen[r['guid']]['name'], r['name']))
        if r['guid']:
            seen[r['guid']] = r
    for r in kept:
        if r['guid'] and r['guid'] in seen:
            plan.errors.append('mode GUID %s of %r is already used by installed voice %r (%s); give the new voice '
                               'and its variants fresh GUIDs (command line: voiceforge compile PROJECT --new-guid; '
                               'VoiceForge Studio: Identity, "give the voice a new GUID"; Python: '
                               'MSVoice.clone(new_guid=True))'
                               % (r['guid'], seen[r['guid']]['name'], r['name'], r['file']))
    for n, dst in zip(names, dsts):
        if n.lower() not in existing:
            continue
        on_disk = existing[n.lower()]
        if _pkey(dst) in prior_files:
            plan.warnings.append('%s (installed earlier by VoiceForge for this voice) will be replaced' % on_disk)
            continue
        # a replaced file belongs to the same voice when the installed .vce of that stem has its GUID
        stem_vce = os.path.splitext(on_disk)[0].lower() + '.vce'
        same_voice = any(r['guid'] == base_guid for r in before if r['kind'] == 'vce' and r['file'].lower() == stem_vce)
        old = [r for r in before if r['file'].lower() == on_disk.lower()]
        if not same_voice and not replace:
            plan.errors.append('%s already exists in %s and holds another voice (%s); pass replace=True or rename '
                               'the file' % (on_disk, target, ', '.join(r['name'] for r in old) or 'unreadable'))
        else:
            plan.warnings.append('%s already exists and will be replaced (backed up to %s)' % (on_disk, backup_dir))
    for f in dropped:
        plan.warnings.append('%s (from the earlier install of this voice) is not part of this install: it is %s'
                             % (os.path.basename(f['path']), 'replaced by the original it had replaced'
                                if f.get('backup') else 'removed'))
    # display names
    kept_names = {r['name'].lower(): r for r in kept if r['listed']}
    for r in added:
        if r['listed'] and r['name'].lower() in kept_names:
            plan.warnings.append('another installed mode is also called %r (%s); clients that select by name may '
                                 'pick either one, MS Agent selects by GUID' % (r['name'], kept_names[r['name'].lower()]['guid']))
    # PREFERRED changes
    was_pref = {r['guid'] for r in before if r['preferred']}
    for r in kept:
        if r['guid'] in was_pref and not r['preferred']:
            plan.warnings.append('%r loses the PREFERRED flag (a new voice has a higher preference rank and becomes '
                                 'the default %s voice)' % (r['name'], {1: 'female', 2: 'male'}.get(r['gender'], '')))

    # --- steps
    entries = []
    for src, n, dst in zip(files, names, dsts):
        sha = _sha256(src)
        entry = {'path': dst, 'sha256': sha, 'backup': None}
        rec = prior_files.get(_pkey(dst))
        if rec is not None:
            # installed by the earlier install of this voice: the file there now is VoiceForge's own copy,
            # not an original. Keep the backup of the original that install made (if it made one).
            if rec.get('backup'):
                if os.path.isfile(rec['backup']):
                    entry['backup'] = rec['backup']
                else:
                    plan.warnings.append('the backup %s of the original %s, made by the earlier install, is missing; '
                                         'uninstall will delete the file' % (rec['backup'], os.path.basename(dst)))
            if os.path.isfile(dst) and rec.get('sha256') and _sha256(dst) != rec['sha256']:
                plan.warnings.append('%s changed since VoiceForge installed it; it is replaced without a backup' % dst)
        elif os.path.isfile(dst):
            # an original (copied by hand or another voice's file with replace=True). only_if_missing: a
            # backup already there is the older original (an install that stopped before its record was
            # written, or a second script planned before the first ran) and must survive.
            bak = os.path.join(backup_dir, os.path.basename(dst))
            if os.path.exists(bak):
                plan.warnings.append('an earlier backup %s exists that no install record refers to (an install that '
                                     'stopped half-way?); it is kept as the original that uninstall restores' % bak)
            plan.steps.append(InstallStep('backup', src=dst, dst=bak, only_if_missing=True))
            entry['backup'] = bak
        plan.steps.append(InstallStep('copy', src=os.path.abspath(src), dst=dst, sha256=sha))
        entries.append(entry)
    for f in dropped:
        plan.steps += _undo_file_steps(f, plan, drop_backup=True)
    plan.steps.append(InstallStep('set-dirty'))
    plan.manifest = {
        'voiceforge_install': MANIFEST_VERSION, 'id': plan.item_id, 'kind': 'ms-voice',
        'installed': datetime.datetime.now().isoformat(timespec='seconds'), 'target_dir': target,
        'files': entries,
        'modes': [{'name': r['name'], 'guid': r['guid'], 'listed': r['listed']} for r in added],
        'registry': ['HKLM\\%s\\Dirty' % _cache_key_display()]}
    plan.steps.append(InstallStep('write-manifest', dst=manifest_path, data=json.dumps(plan.manifest, indent=1)))
    check_crash(plan, confirm_crash)
    return plan


def _source_files(vce: Any, cfg: Union[PathLike, None, bool]) -> tuple[list[str], bool]:
    """([vce, cfg?] absolute paths, staged?) for a path or an in-memory MSVoice."""
    if isinstance(vce, (str, os.PathLike)):
        v = os.path.abspath(os.fspath(vce))
        if not os.path.isfile(v):
            raise InstallError('voice file not found: %s' % v)
        out = [v]
        if cfg is None:
            c = os.path.splitext(v)[0] + '.cfg'
            if os.path.isfile(c):
                out.append(c)
        elif cfg is not False and cfg is not True:
            c = os.path.abspath(os.fspath(cfg))
            if not os.path.isfile(c):
                raise InstallError('cfg file not found: %s' % c)
            out.append(c)
        return out, False
    if not hasattr(vce, 'save') or not hasattr(vce, 'name'):
        raise InstallError('plan_install_ms needs a .vce path or an MSVoice, not %r' % type(vce).__name__)
    stage = os.path.join(paths.work_dir(), 'install-staging', _slug(vce.name) + '-' + _slug(str(getattr(vce, 'guid', '')))[:8])
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage)
    written = vce.save(os.path.join(stage, _slug(vce.name) + '.vce'), cfg_path=(cfg is not False))
    return [os.path.abspath(p) for p in written], True


def plan_uninstall_ms(voice: str, target_dir: Optional[PathLike] = None) -> InstallPlan:
    """Plan removing a custom Microsoft voice: ``voice`` = manifest id, mode GUID, mode name or
    file name. With an install record the installed files are deleted and backed-up originals
    restored; without one (a voice copied by hand) the matching non-stock files are deleted.
    ``Dirty`` is set so SAPI 4 forgets the modes."""
    target = os.fspath(target_dir) if target_dir is not None else paths.installed_ms_engine_dir()
    key = voice.strip().lower()
    plan = InstallPlan(kind='ms-uninstall', item_id='', target_dir=target)
    for item in list_custom_installed(target_dir=target):
        if item['kind'] != 'ms-voice':
            continue
        keys = {item['id'].lower()} | {(m.get('guid') or '').lower() for m in item['modes']} | \
               {(m.get('guid') or '').lower().strip('{}') for m in item['modes']} | \
               {m.get('name', '').lower() for m in item['modes']} | \
               {os.path.basename(f['path']).lower() for f in item['files']} | \
               {os.path.splitext(os.path.basename(f['path']))[0].lower() for f in item['files']}
        if key not in keys:
            continue
        plan.item_id = item['id']
        plan.modes = item['modes']
        for f in item['files']:
            if os.path.basename(f['path']).lower() in STOCK_MS_FILES and not (f.get('backup') and os.path.isfile(f['backup'])):
                plan.errors.append('refusing to delete stock file %s' % f['path'])
                continue
            if f.get('sha256') and os.path.isfile(f['path']) and _sha256(f['path']) != f['sha256']:
                plan.warnings.append('%s changed since it was installed; it is removed anyway' % f['path'])
            plan.steps += _undo_file_steps(f, plan, drop_backup=bool(item.get('manifest_path')))
        plan.steps.append(InstallStep('set-dirty'))
        if item.get('manifest_path'):
            plan.steps.append(InstallStep('delete-manifest', dst=item['manifest_path']))
        else:
            plan.warnings.append('no install record: removing the files found in %s' % target)
        return plan
    plan.errors.append('no custom voice %r is installed%s' % (voice, (' in %s' % target) if target else ''))
    return plan


def list_custom_installed(target_dir: Optional[PathLike] = None, include_lh: bool = True) -> list[dict]:
    """Custom voices installed for real SAPI 4 clients.

    Each entry: ``{id, kind ('ms-voice'|'lh-voice'), managed (has an install record), files
    [{path, sha256, backup}], modes [{name, guid, listed}], status ('ok'|'modified'|'missing')}``.
    Microsoft voices are found from the install records plus a scan of the engine folder for
    non-stock ``.vce``/``.cfg`` files; L&H voices from the records plus a hash comparison of the
    installed voice DLLs with the pack's originals."""
    target = os.fspath(target_dir) if target_dir is not None else paths.installed_ms_engine_dir()
    out = []
    claimed = set()
    for m in _read_manifests():
        kind = m.get('kind')
        if kind == 'ms-voice' and target and os.path.normcase(m.get('target_dir', '')) != os.path.normcase(target):
            continue
        if kind == 'lh-voice' and not include_lh:
            continue
        status = 'ok'
        for f in m.get('files', []):
            claimed.add(os.path.normcase(f['path']))
            if not os.path.isfile(f['path']):
                status = 'missing'
            elif f.get('sha256') and _sha256(f['path']) != f['sha256'] and status == 'ok':
                status = 'modified'
        out.append({'id': m.get('id'), 'kind': kind, 'managed': True, 'files': m.get('files', []),
                    'modes': m.get('modes', []), 'status': status, 'manifest_path': m['manifest_path'],
                    'installed': m.get('installed')})
    if target and os.path.isdir(target):
        voice_files = [os.path.join(target, n) for n in os.listdir(target) if n.lower().endswith(('.vce', '.cfg'))]
        loose = [p for p in voice_files if os.path.basename(p).lower() not in STOCK_MS_FILES
                 and os.path.normcase(p) not in claimed]
        if loose:
            rows = _mode_rows(_simulate(voice_files))      # the whole folder, as the engine scans it
            by_file: dict[str, list] = {}
            for r in rows:
                by_file.setdefault(r['file'].lower(), []).append(r)
            for p in loose:
                ms = by_file.get(os.path.basename(p).lower(), [])
                gid = next((r['guid'] for r in ms if r['kind'] == 'vce' and r['guid']), None)
                out.append({'id': 'ms-' + (gid.strip('{}').lower() if gid else _slug(os.path.basename(p))), 'kind': 'ms-voice',
                            'managed': False, 'files': [{'path': p, 'sha256': None, 'backup': None}],
                            'modes': [{'name': r['name'], 'guid': r['guid'], 'listed': r['listed']} for r in ms],
                            'status': 'ok' if ms else 'not-listed', 'manifest_path': None, 'installed': None})
    if include_lh:
        out += _unmanaged_lh(claimed)
    return out


# =============================================================================================
# L&H TTS3000 voice DLLs
# =============================================================================================
def _lh_resolve(voice: Optional[str], dll: Optional[str] = None) -> tuple[str, str, str]:
    """(language code, 'male'|'female', CLSID) from a CLSID, 'eng/male', 'eng-female', a mode name
    'Adult Male #1 British English (L&H)', or (voice None) the DLL's file name <code>v{m,f}160.dll."""
    if voice is None and dll is not None:
        m = re.fullmatch(r'([a-z]{3})v([mf])160\.dll', os.path.basename(dll).lower())
        if not m:
            raise InstallError('cannot tell which L&H voice %s replaces; pass voice= (e.g. "eng/male" or the '
                               'voice CLSID)' % os.path.basename(dll))
        voice = '%s/%s' % (m.group(1), 'male' if m.group(2) == 'm' else 'female')
    v = (voice or '').strip()
    for code, (_, lang, fem, male) in LH_VOICES.items():
        for gender, clsid in (('female', fem), ('male', male)):
            if v.upper() in (clsid, clsid.strip('{}')):
                return code, gender, clsid
            if v.lower() in ('%s/%s' % (code, gender), '%s-%s' % (code, gender), '%s %s' % (code, gender)):
                return code, gender, clsid
            if v.lower() == ('adult %s #1 %s (l&h)' % (gender, lang)).lower():
                return code, gender, clsid
    raise InstallError('unknown L&H voice %r (use e.g. "eng/male", "ged/female" or a voice CLSID)' % voice)


def lh_dll_identity(dll: PathLike) -> Optional[dict]:
    """What an L&H voice DLL says it is, from its DllRegisterServer block (lh-truvoice.md §7):
    ``{clsid, lang, gender, language, name, lang_key}`` (each None when absent). ``lang``/``gender``
    come from the CLSID when it is one of the pack's voices, else from the language key and 'Voice
    Type'. None when the file cannot be read as a 32-bit PE image."""
    try:
        from .lh.pe import PEImage
        from .lh.voicefont import LANGUAGES, Locator
        reg = Locator(PEImage.from_file(os.fspath(dll))).registration()
    except (ImportError, OSError, ValueError, IndexError, struct.error, VoiceForgeError) as e:
        log.debug('no voice registration block in %s: %s', dll, e)
        return None
    clsid = ('{%s}' % reg['clsid'].strip('{}').upper()) if reg.get('clsid') else None
    code = gender = None
    for c, (_, _, fem, male) in LH_VOICES.items():
        if clsid in (fem, male):
            code, gender = c, 'female' if clsid == fem else 'male'
    if code is None:
        code = LANGUAGES.get(reg.get('lang_key', ''), (None, None))[0]
        vt = (reg.get('Voice Type') or '').lower()
        gender = 'female' if vt.startswith('f') else 'male' if vt.startswith('m') else None
    return {'clsid': clsid, 'lang': code, 'gender': gender, 'lang_key': reg.get('lang_key'),
            'language': LH_VOICES[code][1] if code in LH_VOICES else None, 'name': reg.get('name')}


def lh_identity_mismatch(dll: PathLike, voice: str) -> Optional[str]:
    """None when the voice DLL ``dll`` is a voice of the language and gender of the L&H voice
    ``voice`` (as in :func:`plan_install_lh`), else why not. A DLL without a readable registration
    block passes (nothing to compare)."""
    return _lh_mismatch(dll, lh_dll_identity(dll), voice)


def _lh_mismatch(dll: PathLike, ident: Optional[dict], voice: str) -> Optional[str]:
    code, gender, clsid = _lh_resolve(voice)
    if not ident:
        return None
    lang_bad = bool(ident['lang']) and ident['lang'] != code
    gender_bad = bool(ident['gender']) and ident['gender'] != gender
    if not (lang_bad or gender_bad):
        return None
    what = ' '.join(x for x in (ident['language'] or ident['lang_key'], ident['gender']) if x)
    msg = '%s is a %s voice%s, not the %s %s voice %s' % (
        os.path.basename(os.fspath(dll)), what, ' (registration CLSID %s)' % ident['clsid'] if ident['clsid'] else '',
        LH_VOICES[code][1], gender, clsid)
    if lang_bad:
        return msg + ': the %s front end would drive it with %s phones and units, so it would speak garbled' % (
            LH_VOICES[code][1], LH_VOICES[code][1])
    return msg + ': the mode keeps its name and gender, so programs asking for a %s voice would get it' % gender


def lh_installed_dll(voice: str) -> Optional[str]:
    """The voice DLL the installed TTS3000 engine loads for ``voice`` (registry MiscInfo\\Name, else
    %WINDIR%\\Lhsp\\Voice\\<code>v?160.dll), or None when that voice is not installed."""
    code, gender, clsid = _lh_resolve(voice)
    p = paths._reg_read('HKCR', r'CLSID\%s\MiscInfo' % clsid, 'Name')
    if p and os.path.isfile(p):
        return p
    d = paths.installed_lh_dir()
    if d:
        cand = os.path.join(d, 'Voice', '%s%s160.dll' % (code, 'vm' if gender == 'male' else 'vf'))
        for n in os.listdir(os.path.dirname(cand)) if os.path.isdir(os.path.dirname(cand)) else []:
            if n.lower() == os.path.basename(cand).lower():
                return os.path.join(os.path.dirname(cand), n)
    return None


def pe_exports(path: PathLike) -> dict[str, int]:
    """{export name: ordinal} of a 32-bit PE DLL (raises InstallError if it is not one)."""
    with open(os.fspath(path), 'rb') as f:
        b = f.read()
    try:
        if b[:2] != b'MZ':
            raise ValueError('no MZ header')
        pe = struct.unpack_from('<I', b, 0x3C)[0]
        if b[pe:pe + 4] != b'PE\0\0':
            raise ValueError('no PE header')
        machine, nsec = struct.unpack_from('<HH', b, pe + 4)
        opt_size = struct.unpack_from('<H', b, pe + 20)[0]
        chars = struct.unpack_from('<H', b, pe + 22)[0]
        opt = pe + 24
        if machine != 0x14C or struct.unpack_from('<H', b, opt)[0] != 0x10B:
            raise ValueError('not a 32-bit x86 image')
        if not chars & 0x2000:
            raise ValueError('not a DLL')
        exp_rva = struct.unpack_from('<I', b, opt + 96)[0]
        secs = [struct.unpack_from('<IIII', b, opt + opt_size + 40 * i + 8) for i in range(nsec)]

        def off(rva: int) -> int:
            for vsize, va, rsize, raw in secs:
                if va <= rva < va + max(vsize, rsize):
                    return rva - va + raw
            raise ValueError('RVA 0x%x outside the sections' % rva)
        if not exp_rva:
            return {}
        e = off(exp_rva)
        base, nfun, nnames, _, names_rva, ords_rva = struct.unpack_from('<IIIIII', b, e + 16)
        out = {}
        for i in range(nnames):
            nrva = struct.unpack_from('<I', b, off(names_rva) + 4 * i)[0]
            o = off(nrva)
            name = b[o:b.index(b'\0', o)].decode('ascii', 'replace')
            out[name] = base + struct.unpack_from('<H', b, off(ords_rva) + 2 * i)[0]
        return out
    except (ValueError, struct.error, IndexError) as ex:
        raise InstallError('%s is not a usable 32-bit DLL: %s' % (path, ex)) from ex


def plan_install_lh(dll: PathLike, voice: Optional[str] = None, target: Optional[PathLike] = None,
                    force: bool = False, confirm_crash: int = 0) -> InstallPlan:
    """Plan replacing an installed L&H TTS3000 voice DLL with ``dll`` (e.g. a VoiceFont.save()).

    ``voice``: 'eng/male', a voice CLSID or the mode name (default: the voice the DLL's registration
    block names, else its file name). The new DLL must be a voice of that language and gender (its
    registration block is compared; ``force=True`` turns a mismatch into a warning: another
    language's voice font driven by this language's front end speaks garbled). The original DLL is
    backed up once (an existing backup is kept, so it stays the pristine original). The new DLL must
    be a 32-bit DLL with the same exported names and ordinals as the original (the TTS manager
    fetches the vf* functions by ordinal). Speaker pitch offsets known to crash or hang the engine
    are an error unless ``confirm_crash=2`` (:func:`crash_findings`)."""
    src = os.path.abspath(os.fspath(dll))
    if not os.path.isfile(src):
        raise InstallError('voice DLL not found: %s' % src)
    ident = lh_dll_identity(src)
    if voice is None and ident and ident['lang'] in LH_VOICES and ident['gender']:
        voice = '%s/%s' % (ident['lang'], ident['gender'])
    code, gender, clsid = _lh_resolve(voice, src)
    item_id = 'lh-%s-%s' % (code, gender)
    manifest_path, backup_dir = _state_paths(item_id)
    tgt = os.fspath(target) if target is not None else lh_installed_dll(clsid)
    plan = InstallPlan(kind='lh-install', item_id=item_id, target_dir=os.path.dirname(tgt) if tgt else None)
    plan.modes = [{'name': 'Adult %s #1 %s (L&H)' % (gender.capitalize(), LH_VOICES[code][1]), 'guid': clsid, 'listed': True}]
    mismatch = _lh_mismatch(src, ident, clsid)
    if mismatch and force:
        plan.warnings.append(mismatch + ' (installed anyway: force=True)')
    elif mismatch:
        plan.errors.append(mismatch + '; pick the matching voice, or pass force=True to install it anyway')
    elif not ident or not (ident['lang'] or ident['gender']):
        plan.warnings.append('%s has no readable voice registration block; make sure it is a %s %s voice'
                             % (os.path.basename(src), LH_VOICES[code][1], gender))
    if not tgt or not os.path.isfile(tgt):
        plan.errors.append('L&H voice %s/%s is not installed (no %s); run lhtts%s.exe from the pack first'
                           % (code, gender, tgt or 'MiscInfo\\Name registry value', code))
        return plan
    try:
        new_exp = pe_exports(src)
        old_exp = pe_exports(tgt)
    except InstallError as e:
        plan.errors.append(str(e))
        return plan
    missing = [n for n in LH_REQUIRED_EXPORTS if n not in new_exp]
    if missing:
        plan.errors.append('%s lacks the voice-font exports %s' % (os.path.basename(src), ', '.join(missing)))
    changed = sorted(n for n in old_exp if new_exp.get(n) != old_exp[n])
    if changed and not missing:
        plan.errors.append('%s exports %s with other ordinals than the installed DLL (the TTS manager imports '
                           'by ordinal)' % (os.path.basename(src), ', '.join(changed[:6])))
    if target is not None:
        tgt_mismatch = _lh_mismatch(tgt, lh_dll_identity(tgt), clsid)
        if tgt_mismatch:
            plan.warnings.append('target= may be the wrong file: ' + tgt_mismatch.split(': ')[0])
    bad = ansi_problem(tgt)
    if bad:
        plan.errors.append('%s has characters outside the ANSI code page (%r)' % (tgt, bad))
    if os.path.basename(src).lower() != os.path.basename(tgt).lower():
        plan.warnings.append('%s will be installed under the name %s' % (os.path.basename(src), os.path.basename(tgt)))
    plan.warnings.append('close every program that speaks with L&H voices (MS Agent applications) first: a loaded '
                         'voice DLL cannot be replaced')
    bak = os.path.join(backup_dir, os.path.basename(tgt))
    plan.steps = [InstallStep('backup', src=tgt, dst=bak, only_if_missing=True),
                  InstallStep('copy', src=src, dst=tgt, sha256=_sha256(src))]
    plan.manifest = {'voiceforge_install': MANIFEST_VERSION, 'id': item_id, 'kind': 'lh-voice',
                     'installed': datetime.datetime.now().isoformat(timespec='seconds'),
                     'target_dir': os.path.dirname(tgt), 'clsid': clsid,
                     'files': [{'path': tgt, 'sha256': _sha256(src), 'backup': bak, 'original_sha256': _sha256(tgt)}],
                     'modes': plan.modes}
    if os.path.isfile(bak):
        plan.manifest['files'][0]['original_sha256'] = _sha256(bak)
    plan.steps.append(InstallStep('write-manifest', dst=manifest_path, data=json.dumps(plan.manifest, indent=1)))
    check_crash(plan, confirm_crash)
    return plan


def plan_restore_lh(voice: str) -> InstallPlan:
    """Plan putting the backed-up original L&H voice DLL back (``voice`` as in plan_install_lh)."""
    code, gender, clsid = _lh_resolve(voice)
    item_id = 'lh-%s-%s' % (code, gender)
    manifest_path, backup_dir = _state_paths(item_id)
    tgt = lh_installed_dll(clsid)
    plan = InstallPlan(kind='lh-restore', item_id=item_id, target_dir=os.path.dirname(tgt) if tgt else None)
    rec = next((m for m in _read_manifests() if m.get('id') == item_id), None)
    if rec:
        f = rec['files'][0]
        tgt, bak = f['path'], f['backup']
    else:
        bak = os.path.join(backup_dir, os.path.basename(tgt)) if tgt else None
    if not tgt:
        plan.errors.append('L&H voice %s/%s is not installed' % (code, gender))
        return plan
    if not bak or not os.path.isfile(bak):
        plan.errors.append('no backup of the original %s (looked for %s)' % (os.path.basename(tgt), bak))
        return plan
    if rec and rec['files'][0].get('original_sha256') and _sha256(bak) != rec['files'][0]['original_sha256']:
        plan.warnings.append('the backup %s differs from the recorded original hash' % bak)
    plan.steps = [InstallStep('restore', src=bak, dst=tgt, sha256=_sha256(bak))]
    if rec:
        plan.steps.append(InstallStep('delete-manifest', dst=rec['manifest_path']))
    plan.warnings.append('close every program that speaks with L&H voices first')
    return plan


def _unmanaged_lh(claimed: set) -> list[dict]:
    """Installed L&H voice DLLs that differ from the pack's originals and have no install record."""
    out: list[dict] = []
    if not paths.extracted_root() or not paths.installed_lh_dir():
        return out                          # nothing to compare (never unpacks the pack for a listing)
    try:
        originals = paths.lh_voice_dlls()
    except (OSError, ValueError) as e:
        log.debug('no L&H originals to compare with: %s', e)
        return out
    for code, ent in originals.items():
        for gender in ('male', 'female'):
            if gender not in ent or code not in LH_VOICES:
                continue
            clsid = LH_VOICES[code][2 if gender == 'female' else 3]
            inst = lh_installed_dll(clsid)
            if not inst or os.path.normcase(inst) in claimed:
                continue
            if os.path.getsize(inst) != os.path.getsize(ent[gender]) or _sha256(inst) != _sha256(ent[gender]):
                out.append({'id': 'lh-%s-%s' % (code, gender), 'kind': 'lh-voice', 'managed': False,
                            'files': [{'path': inst, 'sha256': None, 'backup': None}],
                            'modes': [{'name': 'Adult %s #1 %s (L&H)' % (gender.capitalize(), LH_VOICES[code][1]),
                                       'guid': clsid, 'listed': True}],
                            'status': 'modified', 'manifest_path': None, 'installed': None})
    return out


# =============================================================================================
# reverse plans and scripts
# =============================================================================================
def reverse_plan(plan: InstallPlan) -> InstallPlan:
    """The plan that undoes an install plan (used for the uninstall script written next to the
    install script, so an install can be undone even without the install record)."""
    if _has_own_scripts(plan):
        raise InstallError('a %s plan cannot be reversed into generic steps (it also has registry entries); '
                           'write its uninstall script with write_uninstall_script(plan, path)' % plan.kind)
    if plan.kind not in ('ms-install', 'lh-install'):
        raise InstallError('only install plans can be reversed (got %s)' % plan.kind)
    ms = plan.kind == 'ms-install'
    rev = InstallPlan(kind='ms-uninstall' if ms else 'lh-restore', item_id=plan.item_id,
                      target_dir=plan.target_dir, modes=list(plan.manifest.get('modes') or plan.modes),
                      errors=list(plan.errors))
    # the install record says what the voice consists of after the install (on a re-install: the
    # backups the first install made, no backup of VoiceForge's own earlier copies); the backups do
    # not exist yet when the install plan is made, so they are not checked here
    files = plan.manifest.get('files')
    if files is None:                    # a hand-made plan: from its steps (Windows paths: case-insensitive)
        backups = {_pkey(s.src): s.dst for s in plan.steps if s.action == 'backup'}
        files = [{'path': s.dst, 'backup': backups.get(_pkey(s.dst))} for s in plan.steps if s.action == 'copy']
    for f in files:
        if f.get('backup'):
            rev.steps.append(InstallStep('restore', src=f['backup'], dst=f['path']))
            if ms:                       # the L&H backup stays: it is the pristine original for later installs
                rev.steps.append(InstallStep('delete', dst=f['backup'], detail='the backup, now restored'))
        else:
            rev.steps.append(InstallStep('delete', dst=f['path']))
    if ms:
        rev.steps.append(InstallStep('set-dirty'))
    rev.steps += [InstallStep('delete-manifest', dst=s.dst) for s in plan.steps if s.action == 'write-manifest']
    return rev


# Characters the PowerShell tokenizer reads as a single quote: ASCII ' and the typographic U+2018,
# U+2019, U+201A, U+201B (cp1252 0x91/0x92/0x82, so they can be in a voice name or an ANSI path).
# Inside a single-quoted literal any of them followed by another one is an escaped quote, so each
# is escaped by doubling it.
_PS_SQUOTES = frozenset("'‘’‚‛")


def _ps_plain(c: str) -> bool:
    """True for a character that may stand as is in a script line: not a control or format character
    (bidi overrides, CR/LF that end a comment), separator, surrogate, private-use or unassigned."""
    return unicodedata.category(c) not in ('Cc', 'Cf', 'Cs', 'Co', 'Cn', 'Zl', 'Zp')


def _ps(s: Optional[str]) -> str:
    """A PowerShell expression for the literal string ``s``: a single-quoted literal (no $ or
    backtick expansion; every PowerShell single-quote character doubled), or, when ``s`` holds
    control/format characters, ``([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('...')))``
    so that no such character reaches an executable line. Both forms work as a command argument."""
    s = s or ''
    if not all(_ps_plain(c) for c in s):
        b64 = base64.b64encode(s.encode('utf-8', 'surrogatepass')).decode('ascii')
        return "([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('%s')))" % b64
    return "'" + ''.join(c + c if c in _PS_SQUOTES else c for c in s) + "'"


def _ps_comment(s: str) -> str:
    """``s`` for a '#' comment line: characters that could end the comment or hide text (CR, LF,
    bidi controls, ...) are shown as \\uXXXX."""
    return ''.join(c if _ps_plain(c) else '\\u%04X' % ord(c) for c in s)


def _ps_here_ok(data: str) -> bool:
    """True when ``data`` can be embedded verbatim in a single-quoted here-string: plain characters
    plus LF/tab only, and no line that would close it (a single-quote character then '@')."""
    if not all(_ps_plain(c) or c in '\n\t' for c in data):
        return False
    return not any(line.lstrip()[:1] in _PS_SQUOTES and line.lstrip()[1:2] == '@' for line in data.split('\n'))


_PS_HEADER = r'''#Requires -RunAsAdministrator
# {title}
# Generated by VoiceForge on {when}. Run from an elevated PowerShell:
#     powershell -NoProfile -ExecutionPolicy Bypass -File "{script}"
# Plan: {kind} {item}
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
function Set-MsTtsDirty {{
    # speech.dll re-reads the Microsoft engine's mode list when Dirty is non-zero (32-bit registry view)
    if ([Environment]::Is64BitOperatingSystem) {{ $k = 'HKLM:\SOFTWARE\WOW6432Node\Voice\TextToSpeech\Engine\{{E0725551-286F-11d0-8E73-00A0C9083363}}' }}
    else {{ $k = 'HKLM:\SOFTWARE\Voice\TextToSpeech\Engine\{{E0725551-286F-11d0-8E73-00A0C9083363}}' }}
    if (-not (Test-Path -LiteralPath $k)) {{ New-Item -Path $k -Force | Out-Null }}
    New-ItemProperty -LiteralPath $k -Name 'Dirty' -PropertyType DWord -Value 1 -Force | Out-Null
    Write-Host "set $k\Dirty = 1"
}}
'''


def _say(msg: str) -> str:
    """Write-Host of a literal message (single-quoted: no $ or backtick expansion of paths)."""
    return 'Write-Host %s' % _ps(msg)


def _ps_step(s: InstallStep) -> str:
    """PowerShell for one step (all paths as single-quoted literals, -LiteralPath everywhere)."""
    a = s.action
    if a == 'backup':
        copy = ('New-Item -ItemType Directory -Force -Path %s | Out-Null\n'
                '    Copy-Item -LiteralPath %s -Destination %s -Force\n    %s') % (
            _ps(os.path.dirname(s.dst)), _ps(s.src), _ps(s.dst), _say('backed up ' + s.src + ' to ' + s.dst))
        if s.only_if_missing:
            return ('if (Test-Path -LiteralPath %s) { %s }\nelseif (Test-Path -LiteralPath %s) {\n    %s\n}') % (
                _ps(s.dst), _say('keeping the existing backup ' + s.dst), _ps(s.src), copy)
        return 'if (Test-Path -LiteralPath %s) {\n    %s\n}' % (_ps(s.src), copy)
    if a in ('copy', 'restore'):
        lines = []
        if a == 'restore':
            lines.append('if (-not (Test-Path -LiteralPath %s)) { throw %s }' % (_ps(s.src), _ps('backup ' + s.src + ' is missing')))
        if s.sha256:
            lines.append('Assert-Sha256 %s %s' % (_ps(s.src), _ps(s.sha256)))
        lines.append('Copy-Item -LiteralPath %s -Destination %s -Force' % (_ps(s.src), _ps(s.dst)))
        if s.sha256:
            lines.append('Assert-Sha256 %s %s' % (_ps(s.dst), _ps(s.sha256)))
        lines.append(_say(('installed ' if a == 'copy' else 'restored ') + s.dst))
        return '\n'.join(lines)
    if a == 'delete':
        return 'if (Test-Path -LiteralPath %s) {\n    Remove-Item -LiteralPath %s -Force\n    %s\n}' % (
            _ps(s.dst), _ps(s.dst), _say('removed ' + s.dst))
    if a == 'set-dirty':
        return 'Set-MsTtsDirty'
    if a == 'write-manifest':
        data = s.data or ''
        # readable JSON in a here-string; anything that could close it or hide text goes base64-encoded
        value = ("@'\n%s\n'@" % data) if _ps_here_ok(data) else _ps(data)
        return ('New-Item -ItemType Directory -Force -Path %s | Out-Null\n'
                '$manifest = %s\n'
                'Set-Content -LiteralPath %s -Value $manifest -Encoding UTF8\n%s') % (
            _ps(os.path.dirname(s.dst)), value, _ps(s.dst), _say('recorded ' + s.dst))
    if a == 'delete-manifest':
        return 'if (Test-Path -LiteralPath %s) { Remove-Item -LiteralPath %s -Force }' % (_ps(s.dst), _ps(s.dst))
    raise InstallError('unknown install step %r' % a)


def write_install_script(plan: InstallPlan, path: PathLike, confirm_crash: Optional[int] = None) -> str:
    """Write a PowerShell script that performs ``plan`` (refuses plans with errors). Returns the path.

    The script starts with ``#Requires -RunAsAdministrator`` plus an explicit administrator check
    (``#Requires`` is ignored when the text is pasted into a console), verifies every source
    file's SHA-256 against the plan before and after copying, and stops at the first error
    (``$ErrorActionPreference = 'Stop'``). It is written as UTF-8 with BOM so that Windows
    PowerShell 5.1 reads non-ASCII paths correctly.

    A plan that writes its own scripts (it has a ``write_script`` method, e.g.
    :class:`voiceforge.tv.install.TruVoiceEnginePlan`, whose registry entries the generic steps
    cannot express) is handed to that method.

    Install plans whose files hold values known to crash the engine are refused (InstallError) unless
    the plan was made with ``confirm_crash=2`` or ``confirm_crash=2`` is given here."""
    if _installs(plan):
        _refuse_crash(plan, confirm_crash)
    own = _own_method(plan, 'write_script')
    if own is not None:
        try:
            takes = 'confirm_crash' in inspect.signature(own).parameters
        except (TypeError, ValueError):
            takes = False
        # a plan's own writer re-checks the crash tier itself; hand it the confirmation given here
        return own(path, confirm_crash=confirm_crash) if takes else own(path)
    if plan.kind not in _TITLES:
        raise InstallError('cannot write a script for a plan of kind %r (known kinds: %s)'
                           % (plan.kind, ', '.join(sorted(_TITLES))))
    if not plan.ok:
        raise InstallError('plan has errors:\n  ' + '\n  '.join(plan.errors))
    path = os.path.abspath(os.fspath(path))
    title = _TITLES[plan.kind]
    if plan.item_id == _TV_ITEM_ID and plan.kind in _TV_TITLES:
        title = _TV_TITLES[plan.kind]
    # comments carry names and paths verbatim except characters that could end a comment line
    plan_lines = '\n'.join('#   ' + _ps_comment(line) for line in plan.describe().split('\n'))
    text = _PS_HEADER.format(title=title, when=datetime.datetime.now().isoformat(timespec='seconds'),
                             script=_ps_comment(path), kind=plan.kind, item=_ps_comment(plan.item_id),
                             plan_lines=plan_lines)
    text += '\n'.join(_ps_step(s) for s in plan.steps) + '\n'
    if plan.kind in ('ms-install', 'ms-uninstall'):
        names = ', '.join(m['name'] for m in plan.modes if m.get('listed', True))
        text += _say('Done. Restart programs that use SAPI 4 voices (MS Agent applications); modes: ' + names) + '\n'
    else:
        text += _say('Done. Restart programs that use L&H voices.') + '\n'
    with open(path, 'w', encoding='utf-8-sig', newline='\r\n') as f:
        f.write(text)
    return path


def write_uninstall_script(plan: InstallPlan, path: PathLike) -> str:
    """Write the PowerShell script that undoes the install ``plan`` (see :func:`reverse_plan`).
    A plan with its own ``write_uninstall_script`` method writes its own."""
    own = _own_method(plan, 'write_uninstall_script')
    if own is not None:
        return own(path)
    return write_install_script(reverse_plan(plan), path)


_TITLES = {'ms-install': 'Install Microsoft SAPI 4 voice', 'ms-uninstall': 'Uninstall Microsoft SAPI 4 voice',
           'lh-install': 'Replace L&H TTS3000 voice DLL', 'lh-restore': 'Restore original L&H TTS3000 voice DLL'}
# the TruVoice replacement (voiceforge.tv.install.plan_replace) is an 'lh-install' plan of this item
_TV_ITEM_ID = 'tv-enua'
_TV_TITLES = {'lh-install': 'Replace the L&H TruVoice engine (tv_enua.dll)',
              'lh-restore': 'Restore the original L&H TruVoice engine (tv_enua.dll)'}


def _own_method(plan: InstallPlan, name: str) -> Optional[Callable[[PathLike], str]]:
    """``plan.<name>`` when ``plan`` is a subclass of :class:`InstallPlan` that defines it (a plan
    that writes its own scripts), else None."""
    if type(plan) is InstallPlan:
        return None
    fn = getattr(plan, name, None)
    return fn if callable(fn) else None


def _has_own_scripts(plan: InstallPlan) -> bool:
    """True for a plan that the generic steps cannot carry out completely: it writes its own scripts
    or lists registry entries (e.g. a TruVoice additional-engine plan)."""
    return (_own_method(plan, 'write_script') is not None or bool(getattr(plan, 'registry', None))
            or bool(getattr(plan, 'registry_keys', None)))


# =============================================================================================
# execution (explicit only)
# =============================================================================================
def _set_dirty() -> None:
    import winreg
    access = winreg.KEY_SET_VALUE | winreg.KEY_WOW64_32KEY
    with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, MS_ENGINE_CACHE_KEY, 0, access) as k:
        winreg.SetValueEx(k, 'Dirty', 0, winreg.REG_DWORD, 1)


def apply(plan: InstallPlan, confirm: bool = False, confirm_crash: Optional[int] = None) -> list[str]:
    """Perform ``plan`` from this process. Refuses unless ``confirm=True`` and the process is
    elevated; refuses plans with errors. Returns the log of what was done. On failure every file the
    plan had changed so far is put back as it was (see :func:`_execute`) before the error is raised.

    Plans whose work the generic steps cannot express (registry entries, own scripts, an unknown
    kind; e.g. a TruVoice additional engine) are refused: carrying out only their file steps would
    leave a DLL that nothing registers. Write their script and run it instead.

    Values known to crash the engine are refused unless confirmed twice (``confirm_crash=2`` here or
    when the plan was made)."""
    if _has_own_scripts(plan):
        raise InstallError('a %s plan cannot be carried out from here: it also needs registry entries that only '
                           'its script writes. Write the script (write_install_script(plan, path)) and run it in '
                           'an elevated PowerShell.' % plan.kind)
    if plan.kind not in _TITLES:
        raise InstallError('cannot carry out a plan of kind %r (known kinds: %s)'
                           % (plan.kind, ', '.join(sorted(_TITLES))))
    if not confirm:
        raise InstallError('apply() changes system folders and the registry; call it with confirm=True '
                           '(or run the script from write_install_script() as administrator)')
    if not plan.ok:
        raise InstallError('plan has errors:\n  ' + '\n  '.join(plan.errors))
    if _installs(plan):
        _refuse_crash(plan, confirm_crash)
    if os.name != 'nt':
        raise InstallError('installing voices for SAPI 4 needs Windows')
    if not is_elevated():
        raise InstallError('apply() needs an elevated (administrator) process; run the generated script instead')
    return _execute(plan, _set_dirty)


def _execute(plan: InstallPlan, set_dirty: Callable[[], None]) -> list[str]:
    """Carry out the steps of ``plan`` (no checks: :func:`apply` makes them; ``set_dirty`` performs
    the registry step). Before a step overwrites or deletes a file, that file is copied to a
    rollback folder; if a step fails, every file touched so far is put back from there (or deleted
    when the plan created it), in reverse order, so the folders end as they were."""
    done: list[str] = []
    undo: list[tuple[str, Optional[str]]] = []      # (path, snapshot of the earlier file or None = did not exist)
    snap_dir: list[str] = []

    def touch(path: str) -> None:
        if os.path.isfile(path):
            if not snap_dir:
                snap_dir.append(tempfile.mkdtemp(prefix='voiceforge-rollback-'))
            snap = os.path.join(snap_dir[0], '%03d_%s' % (len(undo), os.path.basename(path)))
            shutil.copy2(path, snap)
            undo.append((path, snap))
        else:
            undo.append((path, None))

    try:
        for s in plan.steps:
            if s.action == 'backup':
                if os.path.isfile(s.src) and not (s.only_if_missing and os.path.isfile(s.dst)):
                    os.makedirs(os.path.dirname(s.dst), exist_ok=True)
                    touch(s.dst)
                    shutil.copy2(s.src, s.dst)
            elif s.action in ('copy', 'restore'):
                if s.sha256 and _sha256(s.src) != s.sha256:
                    raise InstallError('%s changed since the plan was made' % s.src)
                touch(s.dst)
                shutil.copy2(s.src, s.dst)
                if s.sha256 and _sha256(s.dst) != s.sha256:
                    raise InstallError('copy to %s is corrupt' % s.dst)
            elif s.action in ('delete', 'delete-manifest'):
                if os.path.isfile(s.dst):
                    touch(s.dst)
                    os.remove(s.dst)
            elif s.action == 'set-dirty':
                set_dirty()
            elif s.action == 'write-manifest':
                os.makedirs(os.path.dirname(s.dst), exist_ok=True)
                touch(s.dst)
                with open(s.dst, 'w', encoding='utf-8') as f:
                    f.write(s.data or '')
            else:
                raise InstallError('unknown install step %r' % s.action)
            done.append(s.describe())
            log.info('%s', s.describe())
    except (OSError, InstallError) as e:
        for path, snap in reversed(undo):
            try:
                if snap:
                    shutil.copy2(snap, path)
                elif os.path.isfile(path):
                    os.remove(path)
            except OSError as e2:
                log.error('rollback of %s failed: %s (its earlier content: %s)', path, e2, snap)
                snap_dir.clear()                    # keep the snapshots for a manual repair
        raise InstallError('install step failed after %d step(s) (%s); the changed files were rolled back'
                           % (len(done), e)) from e
    finally:
        if snap_dir:
            shutil.rmtree(snap_dir[0], ignore_errors=True)
    return done


def uninstall(voice: str, confirm: bool = False, target_dir: Optional[PathLike] = None) -> list[str]:
    """``apply(plan_uninstall_ms(voice), confirm)`` (Microsoft voices) or the L&H restore."""
    try:
        _lh_resolve(voice)
        plan = plan_restore_lh(voice)
    except InstallError:
        plan = plan_uninstall_ms(voice, target_dir=target_dir)
    return apply(plan, confirm=confirm)


# =============================================================================================
# MS Agent
# =============================================================================================
def ms_agent_snippet(mode_guid: str, language: str = 'vbscript') -> str:
    """Example code that makes an MS Agent character speak with the voice whose TTS mode GUID is
    ``mode_guid`` (``Character.TTSModeID``, a string with braces)."""
    g = _braced(mode_guid)
    if language == 'vbscript':
        return ('Set agent = CreateObject("Agent.Control.2")\n'
                'agent.Connected = True\n'
                'agent.Characters.Load "Merlin", "merlin.acs"\n'
                'Set ch = agent.Characters("Merlin")\n'
                'ch.TTSModeID = "%s"\n'
                'ch.Show\n'
                'ch.Speak "Hello! I am speaking with a VoiceForge voice."\n') % g
    if language == 'jscript':
        return ('var agent = new ActiveXObject("Agent.Control.2");\n'
                'agent.Connected = true;\n'
                'agent.Characters.Load("Merlin", "merlin.acs");\n'
                'var ch = agent.Characters("Merlin");\n'
                'ch.TTSModeID = "%s";\n'
                'ch.Show();\n'
                'ch.Speak("Hello! I am speaking with a VoiceForge voice.");\n') % g
    raise ValueError('language must be vbscript or jscript')
