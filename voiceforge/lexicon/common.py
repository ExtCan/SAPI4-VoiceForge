"""Shared pieces of :mod:`voiceforge.lexicon`: entry and location types, the Windows "VirtualStore"
rules, backups and CSV (docs/formats/lexicons.md).

Where the three engines keep user words (verified on Windows 11, docs/formats/lexicons.md §1-§3):

* Microsoft (msttssyn.dll): ``<engine folder>\\Lex\\<user name>.lex``.
* L&H TruVoice (tv_enua.dll): ``english.dic`` (path in ``HKCU\\Software\\L&H\\TruVoice\\TextToSpeech\\
  Dictionary`` value ``ENGLISH``, else next to the registered tv_enua.dll).
* L&H TTS3000 (lhsapi30.dll): words added through the SAPI interface live only as long as the engine
  instance; VoiceForge keeps them in its own per-user list and applies them to its renders.

The first two folders are under ``C:\\Program Files (x86)`` and ``C:\\Windows``. The 1999-2001
programs that use these engines (MS Agent's AgentSvr.exe, sapi4render, delttsul.exe) are 32-bit
without a UAC manifest, so they run with UAC file virtualization (process token
TokenVirtualizationEnabled = 1, checked). Measured on Windows 11 (build 26200) with 32-bit probes:

* ``C:\\Windows\\lhsp\\tv`` IS virtualized: such a program's write without admin rights lands in
  ``%LOCALAPPDATA%\\VirtualStore\\Windows\\lhsp\\tv`` and it reads that copy back. A file that another
  program puts into the VirtualStore copy is seen too, whoever created the VirtualStore folder
  (measured: probe files in VirtualStore folders that Python had just created were seen for
  ``C:\\Windows\\lhsp\\tv``, ``C:\\Program Files (x86)\\Common Files`` and a ``Program Files (x86)``
  folder that does not exist);
* ``C:\\Program Files (x86)\\Common Files\\microsoft shared`` and everything below it, including the
  Microsoft engine's ``SpeechEngines\\TTS``, is NOT virtualized (neither is ``C:\\Windows\\msagent``):
  writes fail with ERROR_ACCESS_DENIED and reads ignore VirtualStore. MS Agent therefore cannot save
  Microsoft user words without admin rights at all (the engine's save at release fails silently).

Windows decides this per folder, so :func:`virtualization_active` asks a virtualized process
(``sapi4render stat``) whether it sees a probe file placed in the VirtualStore copy of a folder (the
probe is removed again). VoiceForge only READS VirtualStore copies (they are what MS Agent sees). It
does not write them: only virtualized programs of that one user see a VirtualStore copy (64-bit and
elevated programs see the real folder), and some engine folders are excluded altogether. For a
dictionary in a protected folder it keeps the edited dictionary as a *staged* copy in its own work
folder, and :func:`voiceforge.lexicon.install_script` writes the one step that makes the engine use it
(Microsoft: a .cmd an administrator runs to copy it into place; TruVoice: a per-user registry value
naming VoiceForge's file, no admin rights). VoiceForge never runs these scripts.
"""
from __future__ import annotations

import contextlib
import csv
import datetime as _dt
import io
import logging
import os
import shutil
from dataclasses import asdict, dataclass, field
from typing import Iterable, Optional, Union

from .. import paths
from ..errors import FormatError, ValidationError, VoiceForgeError

log = logging.getLogger('voiceforge.lexicon')

PathLike = Union[str, os.PathLike]

ENGINE_IDS = ('microsoft', 'truvoice', 'tts3000')
_ALIASES = {'ms': 'microsoft', 'msttssyn': 'microsoft', 'microsoft': 'microsoft', 'sam': 'microsoft',
            'tv': 'truvoice', 'truvoice': 'truvoice', 'lh-truvoice': 'truvoice',
            'lh': 'tts3000', 'tts3000': 'tts3000', 'l&h': 'tts3000', 'lhtts3000': 'tts3000'}

#: One-line help for every user-facing parameter (the GUI builds its tooltips from these).
PARAM_HELP = {
    'engine': "Which speech engine's dictionary: microsoft (Sam, Mary, Mike and your MS voices), "
              "truvoice (L&H TruVoice) or tts3000 (L&H TTS3000).",
    'word': 'The word as it is written in text (letters only; the Microsoft engine also allows - \' .).',
    'pron': "How to say it, in the engine's own phoneme codes (see the notation help) or in IPA when the IPA "
            "option is on.",
    'ipa': 'Treat the pronunciation as IPA (e.g. təˈmɑːtoʊ) and convert it to the engine notation.',
    'pos': 'Part of speech (noun, verb, ...). Only TTS3000 takes it; the Microsoft and TruVoice files have no such field.',
    'location': 'Use this dictionary file instead of the one the engine reads (for editing copies and tests).',
    'backup': 'Copy the dictionary file to VoiceForge\\lexicon\\backups before changing it (the newest 30 are '
              'kept, plus the state before VoiceForge first changed it, which is never deleted).',
    'voice': 'Voice (mode name or {GUID}) used to test or look up a word; default: a stock voice of that engine.',
    'text': 'Sentence to speak when testing (default: the word itself).',
    'replace': 'Import: replace the whole dictionary instead of adding to it. Refused when no row is usable, '
               'and asks first when some rows would be skipped.',
    'confirm': 'Import with replace: go ahead although some rows were skipped (those words are lost from the '
               'dictionary; a backup is made first).',
    'dry_run': 'Import: only report what would be added, replaced, skipped and removed; change nothing.',
    'repair': 'Restore: if the backup holds entries the engine cannot read, restore only the readable ones '
              '(otherwise the restore is refused).',
    'language': 'TTS3000 language of the word list (e.g. British English).',
}

#: Environment variable: keep every engine's lexicon in this folder instead of the real locations
#: (tests and CI use it so the real user dictionaries are never touched).
ENV_ROOT = 'VOICEFORGE_LEXICON_DIR'


class LexiconError(VoiceForgeError):
    """A dictionary operation failed (unknown engine, missing file, engine refused a word...)."""


class ConfirmationRequired(LexiconError):
    """The change would lose words and needs the caller's explicit go-ahead (nothing was changed).

    ``report`` is what the change would do (for :func:`voiceforge.lexicon.import_csv`: the import
    report with ``added``, ``replaced``, ``skipped``, ``removed`` and ``total``). Call again with
    ``confirm=True`` after the user agreed."""

    def __init__(self, message: str, report: Optional[dict] = None):
        super().__init__(message)
        self.report = dict(report or {})


@dataclass
class LexEntry:
    """One user pronunciation.

    ``pron`` is in the engine's own notation (Microsoft: ARPAbet phones with 0/1 stress digits;
    TruVoice: its one-letter phoneme codes; TTS3000: L&H SAMPA-style codes). ``ipa`` is a display
    conversion (approximate for TTS3000, empty when unknown)."""
    word: str
    pron: str
    ipa: str = ''
    pos: str = ''
    notation: str = ''

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class LexiconLocation:
    """Where an engine keeps its user words on this PC, and what a user has to know about it.

    * ``path``: the file VoiceForge reads (the effective one; may not exist yet = empty dictionary).
    * ``write_path``: the file VoiceForge writes (the VirtualStore copy for protected folders).
    * ``real_path``: the location the engine itself names (before UAC virtualization).
    * ``virtual_path``: the per-user VirtualStore copy of ``real_path`` ('' when not virtualized).
    * ``scope``: 'per-user', 'per-machine', 'session' or 'file'.
    * ``needs_admin``: True when changing what *all* programs see needs administrator rights.
    * ``writable``: VoiceForge can write ``write_path`` now (False: edits go to ``staged_path`` and
      :func:`voiceforge.lexicon.install_script` makes the admin step).
    * ``staged_path``: VoiceForge's pending copy when ``writable`` is False ('' otherwise).
    * ``virtualized``: Windows virtualizes the folder for the engines' programs (True/False, None =
      could not be checked here).
    * ``registry``: registry values the engine reads for this (read-only here), {path: value}.
    """
    engine: str
    path: str
    write_path: str
    real_path: str
    virtual_path: str = ''
    scope: str = 'per-user'
    needs_admin: bool = False
    exists: bool = False
    writable: bool = True
    staged_path: str = ''
    virtualized: Optional[bool] = None
    registry: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)
    override: bool = False

    @property
    def edit_path(self) -> str:
        """The file VoiceForge changes: ``write_path``, or ``staged_path`` when that is not writable."""
        return self.write_path if self.writable else self.staged_path

    @property
    def read_path(self) -> str:
        """The file VoiceForge lists: pending staged edits first, else the effective file."""
        if self.staged_path and os.path.isfile(self.staged_path):
            return self.staged_path
        return self.path

    def to_dict(self) -> dict:
        return asdict(self)


def engine_id(engine: str) -> str:
    """Canonical engine id ('microsoft' | 'truvoice' | 'tts3000') for an id or alias."""
    e = _ALIASES.get(str(engine).strip().lower())
    if not e:
        raise LexiconError('unknown engine %r (use one of: %s)' % (engine, ', '.join(ENGINE_IDS)))
    return e


# ---------------------------------------------------------------------------------------------
# UAC file virtualization
# ---------------------------------------------------------------------------------------------
def _protected_roots() -> list[str]:
    roots = []
    for var in ('ProgramFiles', 'ProgramFiles(x86)', 'ProgramW6432', 'SystemRoot', 'WINDIR'):
        v = os.environ.get(var)
        if v:
            roots.append(os.path.normcase(os.path.abspath(v)))
    return roots


def is_virtualized_location(path: PathLike) -> bool:
    """True when ``path`` is in a folder Windows virtualizes for legacy 32-bit programs without
    admin rights (Program Files, Windows; per Windows' UAC file virtualization rules)."""
    if os.name != 'nt':
        return False
    p = os.path.normcase(os.path.abspath(os.fspath(path)))
    for r in _protected_roots():
        if p == r or p.startswith(r.rstrip('\\/') + os.sep):
            return True
    return False


def _never_virtualized_roots() -> list[str]:
    """Folders Windows never virtualizes (measured, module docstring): ``...\\Common Files\\microsoft
    shared`` (both Program Files trees) and ``%WINDIR%\\msagent``. No probe is needed for them."""
    roots = []
    for var in ('CommonProgramFiles', 'CommonProgramFiles(x86)', 'CommonProgramW6432'):
        v = os.environ.get(var)
        if v:
            roots.append(os.path.join(v, 'microsoft shared'))
    for var in ('ProgramFiles', 'ProgramFiles(x86)', 'ProgramW6432'):
        v = os.environ.get(var)
        if v:
            roots.append(os.path.join(v, 'Common Files', 'microsoft shared'))
    for var in ('SystemRoot', 'WINDIR'):
        v = os.environ.get(var)
        if v:
            roots.append(os.path.join(v, 'msagent'))
    out = []
    for r in roots:
        r = os.path.normcase(os.path.abspath(r))
        if r not in out:
            out.append(r)
    return out


def never_virtualized(path: PathLike) -> bool:
    """True for a path in a folder Windows never virtualizes (see :func:`_never_virtualized_roots`)."""
    if os.name != 'nt':
        return False
    p = os.path.normcase(os.path.abspath(os.fspath(path)))
    return any(p == r or p.startswith(r.rstrip('\\/') + os.sep) for r in _never_virtualized_roots())


def virtual_store_path(path: PathLike) -> str:
    """The per-user VirtualStore copy of ``path``: ``%LOCALAPPDATA%\\VirtualStore\\<path without drive>``."""
    p = os.path.abspath(os.fspath(path))
    drive, rest = os.path.splitdrive(p)
    base = os.environ.get('LOCALAPPDATA') or os.path.join(os.path.expanduser('~'), 'AppData', 'Local')
    return os.path.join(base, 'VirtualStore', rest.lstrip('\\/'))


_VCACHE: dict = {}


def is_elevated() -> bool:
    """True when this process runs with administrator rights."""
    if os.name != 'nt':
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (OSError, AttributeError):                  # pragma: no cover
        return False


#: name of the lock that lets one UAC probe run at a time on this desktop
PROBE_LOCK = 'Local\\VoiceForge-UAC-probe'


@contextlib.contextmanager
def _probe_lock(timeout_s: float = 60.0):
    """Hold :data:`PROBE_LOCK` (a named mutex: other VoiceForge processes and threads wait for it). Two
    probes of one folder at once could leave an empty folder in VirtualStore, as each removes only the
    folders it made itself (round 4, item 9). After ``timeout_s`` the probe runs anyway."""
    k = h = None
    if os.name == 'nt':
        try:
            import ctypes
            from ctypes import wintypes
            k = ctypes.WinDLL('kernel32', use_last_error=True)
            k.CreateMutexW.restype = wintypes.HANDLE
            k.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
            k.WaitForSingleObject.restype = wintypes.DWORD
            k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            k.ReleaseMutex.argtypes = [wintypes.HANDLE]
            k.CloseHandle.argtypes = [wintypes.HANDLE]
            h = k.CreateMutexW(None, False, PROBE_LOCK)
            if h and k.WaitForSingleObject(h, int(timeout_s * 1000)) not in (0, 0x80):   # ours, or abandoned
                log.debug('the UAC probe lock was not free within %g s; probing anyway', timeout_s)
                k.CloseHandle(h)
                h = None
        except (OSError, AttributeError) as e:          # pragma: no cover
            log.debug('no UAC probe lock: %s', e)
            h = None
    try:
        yield
    finally:
        if h:
            k.ReleaseMutex(h)
            k.CloseHandle(h)


def virtualization_active(folder: PathLike) -> Optional[bool]:
    """Does Windows virtualize ``folder`` for the engines' programs (32-bit, no manifest, no admin)?

    Puts a probe file in the VirtualStore copy of ``folder`` (the user's own AppData), asks
    ``sapi4render stat`` (such a program) whether it sees it at the real path, then deletes the probe
    and any folder it had to create. Result cached per process. False for folders Windows never
    virtualizes (outside Program Files and Windows, and the measured exceptions of
    :func:`never_virtualized`: no probe, nothing is created there); None when it cannot be checked
    (no sapi4render). One probe runs at a time (:func:`_probe_lock`)."""
    if os.name != 'nt' or not is_virtualized_location(folder) or never_virtualized(folder):
        return False
    key = os.path.normcase(os.path.abspath(os.fspath(folder)))
    if key in _VCACHE:
        return _VCACHE[key]
    try:
        from ..engines import sapi4
        exe = sapi4.exe_path(build=False)
    except Exception:                                  # pragma: no cover
        exe = None
    if not exe:
        _VCACHE[key] = None
        return None
    with _probe_lock():
        if key in _VCACHE:                             # a thread of this process probed while we waited
            return _VCACHE[key]
        result = _probe(folder, exe)
        _VCACHE[key] = result
    log.info('UAC virtualization of %s: %s', folder, result)
    return result


def _probe(folder: PathLike, exe: str) -> Optional[bool]:
    import json
    import subprocess
    import uuid
    vdir = virtual_store_path(folder)
    created = []
    d = vdir
    while d and not os.path.isdir(d) and os.path.dirname(d) != d:
        created.append(d)
        d = os.path.dirname(d)
    name = 'vfprobe-%d-%s.tmp' % (os.getpid(), uuid.uuid4().hex[:8])
    probe = os.path.join(vdir, name)
    result: Optional[bool] = None
    try:
        os.makedirs(vdir, exist_ok=True)
        with open(probe, 'wb') as f:
            f.write(b'VoiceForge virtualization probe\r\n')
        p = subprocess.run([exe, 'stat', os.path.join(os.path.abspath(os.fspath(folder)), name)], capture_output=True,
                           timeout=30, creationflags=0x08000000)
        j = json.loads(p.stdout.decode('utf-8', 'replace'))
        if j.get('virtualization') is False:
            result = None                             # this process is not virtualized: cannot tell
        else:
            result = bool(j['paths'][0]['exists'])
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as e:
        log.debug('virtualization probe of %s failed: %s', folder, e)
        result = None
    finally:
        try:
            if os.path.isfile(probe):
                os.remove(probe)
        except OSError as e:                           # pragma: no cover
            log.warning('could not remove the probe file %s: %s', probe, e)
        for dd in created:                             # deepest first
            try:
                os.rmdir(dd)
            except OSError:
                break
    return result


def staged_file(engine: str, name: str) -> str:
    """VoiceForge's own copy of a dictionary it cannot write in place (``<work>\\lexicon\\staged\\<engine>``)."""
    root = override_root()
    base = os.path.join(root, 'staged') if root else os.path.join(paths.work_dir(), 'lexicon', 'staged')
    return os.path.join(base, engine, name)


def resolve_location(engine: str, real_path: str, scope: str, needs_admin: bool,
                     registry: Optional[dict] = None, notes: Optional[list] = None,
                     staged: Optional[str] = None, install_note: Optional[str] = None) -> LexiconLocation:
    """Build a :class:`LexiconLocation` for ``real_path`` (see the module docstring).

    Reading: the VirtualStore copy when Windows virtualizes the folder and the copy exists (that is
    what MS Agent reads), else the real file. Writing: the real file when it is in an ordinary folder;
    for a protected folder (Program Files, Windows) the edits go to ``staged`` (default
    :func:`staged_file`) and ``install_note`` explains the step that makes the engine use them."""
    notes = list(notes or [])
    protected = is_virtualized_location(real_path)
    virt_on: Optional[bool] = False
    if protected:
        probe_dir = os.path.dirname(real_path)
        while probe_dir and not os.path.isdir(probe_dir) and os.path.dirname(probe_dir) != probe_dir:
            probe_dir = os.path.dirname(probe_dir)      # nearest folder that exists (e.g. TTS for TTS/Lex)
        virt_on = virtualization_active(probe_dir)
        if virt_on is None:
            notes.append('Could not check whether Windows virtualizes %s here (no sapi4render).' % probe_dir)
    virt = virtual_store_path(real_path) if virt_on else ''
    path = virt if virt and os.path.isfile(virt) else real_path
    stg = ''
    if protected:
        stg = staged or staged_file(engine, os.path.basename(real_path))
        notes.insert(0, install_note or (
            'Only an administrator can change %s, so VoiceForge keeps your edits in %s; install_script() writes a '
            '.cmd that copies them into place (run it as administrator after editing).' % (real_path, stg)))
    return LexiconLocation(engine=engine, path=path, write_path=real_path, real_path=real_path,
                           virtual_path=virt, scope=scope, needs_admin=needs_admin, exists=os.path.isfile(path),
                           writable=not protected, staged_path=stg, virtualized=virt_on if protected else False,
                           registry=dict(registry or {}), notes=notes)


def override_root() -> Optional[str]:
    """``%VOICEFORGE_LEXICON_DIR%`` when set (all lexicons are kept there instead), else None."""
    v = os.environ.get(ENV_ROOT)
    return os.path.abspath(v) if v else None


def explicit_location(engine: str, path: PathLike) -> LexiconLocation:
    """A location for a file the caller names (``location=`` argument or the override folder)."""
    p = os.path.abspath(os.fspath(path))
    return LexiconLocation(engine=engine, path=p, write_path=p, real_path=p, scope='file', needs_admin=False,
                           exists=os.path.isfile(p), override=True,
                           notes=['Explicit file: the engine only uses it if it is its real dictionary location.'])


# ---------------------------------------------------------------------------------------------
# files: atomic write + backups
# ---------------------------------------------------------------------------------------------
def write_atomic(path: PathLike, data: bytes) -> None:
    """Write ``data`` to ``path`` through a temporary file in the same folder (no half-written file
    if VoiceForge is interrupted; an engine that reads it meanwhile sees the old or the new one)."""
    path = os.fspath(path)
    os.makedirs(os.path.dirname(os.path.abspath(path)) or '.', exist_ok=True)
    tmp = path + '.vftmp'
    with open(tmp, 'wb') as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def backup_dir(engine: str) -> str:
    """``<work dir>\\lexicon\\backups\\<engine>`` (created)."""
    root = override_root()
    base = os.path.join(root, 'backups') if root else os.path.join(paths.work_dir(), 'lexicon', 'backups')
    d = os.path.join(base, engine)
    os.makedirs(d, exist_ok=True)
    return d


#: Number of rolling backups kept per engine (the pinned original comes on top).
KEEP_BACKUPS = 30
#: Sub-folder of an engine's backup folder holding the pinned original (never pruned).
ORIGINAL_DIR = 'original'
#: Marker written into :data:`ORIGINAL_DIR` when there was no dictionary before VoiceForge's first change.
NO_ORIGINAL_MARKER = 'no-dictionary-before-voiceforge.txt'


def _stamp() -> str:
    return _dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f')


def _files(d: str) -> list[str]:
    """Names of the plain files in ``d``, sorted (backup names start with a time stamp: oldest first)."""
    try:
        return sorted(n for n in os.listdir(d) if os.path.isfile(os.path.join(d, n)))
    except OSError:
        return []


def make_backup(engine: str, path: PathLike, keep: int = KEEP_BACKUPS) -> Optional[str]:
    """Copy ``path`` (if it exists) to the engine's backup folder with a time stamp; keep the newest
    ``keep`` of these rolling backups (the pinned original in :data:`ORIGINAL_DIR` is never pruned).
    Returns the backup path or None."""
    path = os.fspath(path)
    if not os.path.isfile(path):
        return None
    d = backup_dir(engine)
    dst = os.path.join(d, '%s-%s' % (_stamp(), os.path.basename(path)))
    shutil.copy2(path, dst)
    old = _files(d)
    for name in old[:-keep] if keep > 0 else []:
        try:
            os.remove(os.path.join(d, name))
        except OSError as e:                         # pragma: no cover - locked file
            log.debug('cannot prune backup %s: %s', name, e)
    log.info('backed up %s to %s', path, dst)
    return dst


def original_dir(engine: str) -> str:
    """``<backups>\\<engine>\\original``: the pinned copy of the dictionary as it was before
    VoiceForge first changed it (not created here)."""
    return os.path.join(backup_dir(engine_id(engine)), ORIGINAL_DIR)


def original_recorded(engine: str) -> bool:
    """True when the state before VoiceForge's first change is on record (a pinned copy, or the
    marker saying there was no dictionary)."""
    return bool(_files(original_dir(engine)))


def original_backup(engine: str) -> Optional[str]:
    """The pinned copy of the dictionary from before VoiceForge first changed it (kept forever), or
    None (not recorded yet, or there was no dictionary then)."""
    od = original_dir(engine)
    names = [n for n in _files(od) if n != NO_ORIGINAL_MARKER]
    return os.path.join(od, names[0]) if names else None


def pin_original(engine: str, sources: Iterable[PathLike]) -> Optional[str]:
    """Record, once per engine, the dictionary as it was before VoiceForge's first change.

    Call it before every write with the files the write replaces (the first existing one is copied
    into :func:`original_dir`, which pruning never touches). When none exists, a marker notes that
    there was no dictionary. When rolling backups exist from before this rule, the oldest of them is
    moved there instead (the oldest state still known). Returns the source file that was copied (so
    the caller can skip its rolling backup), or None when nothing new was copied."""
    e = engine_id(engine)
    od = original_dir(e)
    if _files(od):
        return None
    os.makedirs(od, exist_ok=True)
    d = backup_dir(e)
    rolling = _files(d)
    if rolling:
        os.replace(os.path.join(d, rolling[0]), os.path.join(od, rolling[0]))
        log.info('kept the oldest backup %s for good (%s)', rolling[0], od)
        return None
    for p in sources:
        p = os.fspath(p) if p else ''
        if p and os.path.isfile(p):
            dst = os.path.join(od, '%s-%s' % (_stamp(), os.path.basename(p)))
            shutil.copy2(p, dst)
            log.info('kept the dictionary from before VoiceForge\'s first change: %s', dst)
            return p
    with open(os.path.join(od, NO_ORIGINAL_MARKER), 'w', encoding='utf-8') as f:
        f.write('There was no %s dictionary before VoiceForge first changed it (%s).\n'
                % (e, _dt.datetime.now().isoformat(timespec='seconds')))
    return None


def list_backups(engine: str) -> list[str]:
    """Backups of an engine's dictionary, newest first; the pinned original (the state before
    VoiceForge's first change, never pruned) is last."""
    d = backup_dir(engine_id(engine))
    out = [os.path.join(d, n) for n in reversed(_files(d))]
    orig = original_backup(engine)
    if orig:
        out.append(orig)
    return out


# ---------------------------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------------------------
CSV_COLUMNS = ('word', 'pron', 'ipa', 'notation', 'pos')
#: Other header names a spreadsheet might use for the columns (lower case).
CSV_ALIASES = {'name': 'word', 'spelling': 'word', 'pronunciation': 'pron', 'phonemes': 'pron', 'phones': 'pron',
               'phonetic': 'pron', 'part of speech': 'pos'}


def entries_to_csv(entries: Iterable[LexEntry]) -> str:
    """CSV text with a header row (columns :data:`CSV_COLUMNS`)."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator='\n')
    w.writerow(CSV_COLUMNS)
    for e in entries:
        w.writerow([e.word, e.pron, e.ipa, e.notation, e.pos])
    return buf.getvalue()


def csv_rows(text: str) -> list[dict]:
    """Rows of a pronunciation CSV as dicts with keys word/pron/ipa/notation/pos (missing = '').

    A header row is recognised by a 'word' column, or by a word-column name from
    :data:`CSV_ALIASES` ('name', 'spelling') next to a pronunciation-column name ('pronunciation',
    'phonemes', 'ipa'...); without one the columns are word, pron. Lines starting with # are comments."""
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith('#')]
    if not lines:
        return []
    sample = '\n'.join(lines[:5])
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=',;\t')
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(lines, dialect))
    raw_head = [c.strip().lower() for c in rows[0]]
    head = [CSV_ALIASES.get(c, c) for c in raw_head]
    aliased = 'word' in head and any(c in ('pron', 'ipa') for c in head)
    if 'word' in raw_head or aliased:
        cols, rows = head, rows[1:]
    else:
        cols = ['word', 'pron', 'ipa', 'notation', 'pos'][:max(len(r) for r in rows)]
    out = []
    for r in rows:
        d = {c: '' for c in CSV_COLUMNS}
        for c, v in zip(cols, r):
            if c in d:
                d[c] = v.strip()
        if d['word']:
            out.append(d)
    return out


def check_or_raise(problems: list[str], what: str) -> None:
    if problems:
        raise ValidationError('%s: %s' % (what, '; '.join(problems)), problems)


__all__ = ['LexEntry', 'LexiconLocation', 'LexiconError', 'ConfirmationRequired', 'ENGINE_IDS', 'PARAM_HELP',
           'ENV_ROOT', 'engine_id', 'is_virtualized_location', 'virtual_store_path', 'virtualization_active',
           'is_elevated', 'staged_file', 'resolve_location', 'override_root',
           'explicit_location', 'write_atomic', 'make_backup', 'list_backups', 'backup_dir', 'KEEP_BACKUPS',
           'ORIGINAL_DIR', 'NO_ORIGINAL_MARKER', 'original_dir', 'original_recorded', 'original_backup',
           'pin_original', 'entries_to_csv', 'csv_rows', 'CSV_COLUMNS', 'CSV_ALIASES', 'FormatError',
           'ValidationError', 'check_or_raise']
