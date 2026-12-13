"""Drive the installed Microsoft Agent 2.0 server ("Test in MS Agent").

Everything goes through ``tools/agentspeak/agentspeak.exe``, a 32-bit console helper that talks to
``AgentSvr.exe`` over COM (``IAgentEx`` / ``IAgentCharacterEx`` / ``IAgentNotifySinkEx``, vtables
from the type library inside AgentSvr.exe; see tools/agentspeak/README.md). It loads a character,
shows it, speaks text with any installed SAPI 4 TTS mode or plays a ``.wav`` / ``.lwv`` file,
waits for Agent's RequestComplete, optionally captures PNG frames of the character's own window
while it talks (no desktop pixels), then hides and unloads it.

Sound files are opened by ``AgentSvr.exe``, a separate process that COM starts outside this
program. Two things are handled for that: the path must survive the ANSI code page (the LWV
player uses ``mmioOpenA``), and when this program runs inside a packaged (MSIX) host, files it
writes under ``%LOCALAPPDATA%`` are redirected into the package's private ``LocalCache`` folder,
which AgentSvr.exe cannot see under the usual name; :func:`agent_path` resolves the real location.

Nothing here writes the registry (reading the Agent registration is fine). Starting the Agent
server lets it update its own per-user settings, which is normal Agent behaviour.

Typical use::

    from voiceforge.agent import msagent
    if msagent.available():
        msagent.speak('Merlin', 'Hello!', tts_mode_guid='{C5C35D60-DA44-11D1-B1F1-0000F803E456}')
        msagent.speak('Genie', audio='hello.lwv')                     # lip-synced sound file
        r = msagent.speak('Peedy', 'Hi', audio=(pcm, 22050), timeline=tl, capture_dir='shots')
        print(r.ok, r.speak_ms, msagent.mouth_activity(r))
"""
from __future__ import annotations

import functools
import glob
import itertools
import json
import logging
import os
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import zlib
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence, Union

import numpy as np

from .. import paths
from ..errors import EngineError

log = logging.getLogger('voiceforge.agent.msagent')

__all__ = ['SpeakResult', 'available', 'exe_path', 'server_path', 'chars_dir', 'characters',
           'character_info', 'version', 'speak', 'read_png', 'mouth_activity', 'PARAMS',
           'AGENT_SERVER_CLSID', 'agent_path', 'real_path', 'audio_seconds', 'speak_timeout']

PathLike = Union[str, os.PathLike]

#: CLSID of the MS Agent 2.0 server (ProgID Agent.Server.2, AgentSvr.exe).
AGENT_SERVER_CLSID = '{D45FD2FC-5C6E-11D1-9EC1-00C04FD7081F}'

#: Exit codes of agentspeak.exe.
EXIT_MEANING = {0: 'ok', 2: 'usage error', 3: 'Agent server unavailable', 4: 'character load failed',
                5: 'request failed', 6: 'timeout', 7: 'stopped'}

#: One performance at a time: a second :func:`speak` waits until the first has finished or stopped
#: (round 4, item 9: a Cancel gave the button back while the character went on, and a second press
#: queued a second performance behind it).
_PERFORMANCE = threading.Lock()
_stop_ids = itertools.count(1)
#: After Cancel, how long agentspeak may take to stop the character and hide it before it is killed.
STOP_GRACE_S = 20.0

#: HRESULTs with which Agent reports that it could not open a sound file.
_FILE_HRESULTS = {0x80070002: 'file not found', 0x80070003: 'path not found', 0x80070005: 'access denied',
                  0x80070020: 'file in use', 0x8007007B: 'bad file name'}

#: Speak timeout margin over the sound's length: Agent starts the sound about 0.1-0.2 s after
#: RequestStart, but a busy or freshly started server can take several seconds more.
TIMEOUT_MARGIN_S = 15.0
#: Speaking rate (words per minute) assumed when estimating how long a text takes; slower than any
#: stock Agent voice (about 150-180), so the estimate errs on the long side.
_EST_WPM = 100.0

#: Prefix of staged sound-file copies (see :func:`agent_path`); copies older than
#: ``_STALE_S`` seconds are removed when the next one is made.
_STAGE_PREFIX = 'vf_speak_'
_STALE_S = 3600.0
#: Longest path handed to the ANSI file API (MAX_PATH including the NUL).
_MAX_ANSI_PATH = 259

#: User-facing parameters of :func:`speak` (the GUI builds tooltips from ``help``).
PARAMS = {
    'character': {'label': 'Character', 'help': 'An MS Agent character: a name from the Agent chars folder (Merlin, Genie, Peedy...) or the path of an .acs file.'},
    'text': {'label': 'Text', 'help': 'What the character says; with a sound file it is the balloon text (leave empty to show the words stored in an LWV file).'},
    'audio': {'label': 'Sound file', 'help': 'A .wav or .lwv file to play instead of text-to-speech; LWV files carry phonemes for exact lip-sync (a plain WAV moves the mouth with the loudness only).'},
    'tts_mode_guid': {'label': 'TTS voice', 'help': 'SAPI 4 mode GUID of the voice to speak with; empty uses the character\'s own voice.'},
    'pitch': {'label': 'Pitch (Hz)', 'help': 'Baseline pitch sent as a \\Pit=\\ tag; empty keeps the voice default.', 'min': 25, 'max': 2000},
    'speed': {'label': 'Speed (words/min)', 'help': 'Speaking rate sent as a \\Spd=\\ tag; empty keeps the voice default.', 'min': 30, 'max': 500},
    'language': {'label': 'Language ID', 'help': 'Windows language ID for the character (1033 = US English); must match the TTS voice\'s language.'},
    'position': {'label': 'Screen position', 'help': 'Where the character appears (left, top in screen pixels); empty keeps Agent\'s last position.'},
    'capture_dir': {'label': 'Capture folder', 'help': 'Save PNG frames of the character while it talks (evidence of the mouth animation). The frames show only the character\'s own window on black, nothing from the desktop; only a padded screen capture (capture_pad) also grabs what is behind it.'},
    'capture_pad': {'label': 'Capture padding', 'help': 'Grab a screen rectangle around the character, grown by left, top, right, bottom pixels (e.g. to include the word balloon) instead of its window. Screen captures DO include whatever is on the desktop behind the character.'},
    'capture_ms': {'label': 'Capture interval (ms)', 'help': 'Milliseconds between captured frames.', 'min': 10, 'max': 1000, 'default': 50},
    'hold_ms': {'label': 'Hold (ms)', 'help': 'How long the character stays on screen after it finishes speaking.', 'min': 0, 'max': 10000, 'default': 300},
    'timeout': {'label': 'Timeout (s)', 'help': 'Give up when speaking takes longer than this. It is raised automatically to the length of the sound file (or an estimate for text) plus a margin, so long songs and effects are never cut off.', 'min': 5, 'max': 600, 'default': 60},
}


@dataclass
class SpeakResult:
    """What one :func:`speak` run reported. ``events`` are agentspeak's JSON lines (Agent
    notifications: RequestStart/Complete, VisibleState, BalloonVisibleState, BookMark, plus
    ``loaded``, ``character``, ``speak``); ``captures`` the saved frames
    (``{t_ms, phase: pre|speak|post, file, x, y, w, h, diff}``); ``timeout_s`` the speak timeout
    actually used (see :func:`speak_timeout`); ``audio_path`` the sound-file path handed to Agent
    (a staged copy is deleted again when :func:`speak` returns)."""
    ok: bool
    returncode: int
    summary: dict = field(default_factory=dict)
    events: list[dict] = field(default_factory=list)
    captures: list[dict] = field(default_factory=list)
    stderr: str = ''
    timeout_s: float = 0.0
    audio_path: str = ''

    @property
    def speak_ms(self) -> float:
        return float(self.summary.get('speak_ms') or 0.0)

    @property
    def character(self) -> dict:
        return self.summary.get('character') or {}

    @property
    def error(self) -> str:
        return self.summary.get('error') or ('' if self.ok else EXIT_MEANING.get(self.returncode, 'failed'))

    def speak_window(self) -> tuple[Optional[float], Optional[float]]:
        """(start, end) in agentspeak ms of the Speak request (RequestStart .. RequestComplete)."""
        req = self.summary.get('speak_req')
        t0 = t1 = None
        for e in self.events:
            if e.get('req') == req and e.get('event') == 'RequestStart':
                t0 = e.get('t_ms')
            elif e.get('req') == req and e.get('event') == 'RequestComplete':
                t1 = e.get('t_ms')
        return t0, t1


# =============================================================================================
# locating things
# =============================================================================================
def exe_path(build: bool = True) -> Optional[str]:
    """Path of agentspeak.exe: ``%VOICEFORGE_AGENTSPEAK%`` if set, else
    ``tools/agentspeak/agentspeak.exe`` (built with MSVC on demand when ``build``), or None."""
    env = os.environ.get('VOICEFORGE_AGENTSPEAK')
    if env and os.path.isfile(env):
        return env
    if os.name != 'nt':
        return None
    return paths.tool_exe('agentspeak', build=build)


def _reg_default(path: str) -> Optional[str]:
    if os.name != 'nt':
        return None
    import winreg
    for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, path, 0, winreg.KEY_READ | view) as k:
                v, _ = winreg.QueryValueEx(k, '')
                if v:
                    return str(v)
        except OSError:
            continue
    return None


def server_path() -> Optional[str]:
    """AgentSvr.exe as registered (``CLSID\\{D45FD2FC-...}\\LocalServer32``, read only), if present."""
    v = _reg_default('CLSID\\%s\\LocalServer32' % AGENT_SERVER_CLSID)
    if not v:
        return None
    exe = v.strip().strip('"')
    low = exe.lower()
    if '.exe' in low:
        exe = exe[:low.index('.exe') + 4]
    exe = os.path.expandvars(exe)
    return exe if os.path.isfile(exe) else None


def chars_dir() -> Optional[str]:
    """The Agent characters folder (``%WINDIR%\\msagent\\chars``), if it exists."""
    d = os.path.join(os.environ.get('WINDIR', r'C:\Windows'), 'msagent', 'chars')
    return d if os.path.isdir(d) else None


def available(build: bool = False) -> bool:
    """True when the MS Agent server is registered and agentspeak.exe exists (or can be built
    when ``build``). Cheap: starts nothing."""
    return bool(os.name == 'nt' and server_path() and exe_path(build=build))


def characters(folder: Optional[PathLike] = None) -> list[dict]:
    """The installed characters: ``[{name, path, size}]`` from the Agent chars folder (or
    ``folder``), sorted by name. Use :func:`character_info` for details (loads the character)."""
    d = os.fspath(folder) if folder is not None else chars_dir()
    if not d or not os.path.isdir(d):
        return []
    out = []
    for fn in os.listdir(d):
        p = os.path.join(d, fn)
        if fn.lower().endswith('.acs') and os.path.isfile(p) and os.path.getsize(p) > 64:
            out.append({'name': os.path.splitext(fn)[0], 'path': p, 'size': os.path.getsize(p)})
    return sorted(out, key=lambda c: c['name'].lower())


# =============================================================================================
# running the helper
# =============================================================================================
def _require_exe() -> str:
    exe = exe_path(build=True)
    if not exe:
        raise EngineError('agentspeak.exe is not available (build tools/agentspeak/build.cmd with MSVC)')
    if not server_path():
        raise EngineError('the Microsoft Agent server (AgentSvr.exe) is not registered on this PC')
    return exe


# ---------------------------------------------------------------------------------------------
# sound-file paths for AgentSvr.exe
# ---------------------------------------------------------------------------------------------
def _kernel32():
    """A private kernel32 handle (so the argtypes set here do not leak into other modules)."""
    import ctypes
    return ctypes.WinDLL('kernel32', use_last_error=True)


def _final_path(path: str) -> Optional[str]:
    """``GetFinalPathNameByHandleW`` of the existing file or folder ``path`` (the location the file
    system really uses, after any redirection), without the ``\\\\?\\`` prefix; None on failure."""
    import ctypes
    from ctypes import wintypes
    k = _kernel32()
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                              wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    k.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    # no access rights needed; share everything; OPEN_EXISTING; FILE_FLAG_BACKUP_SEMANTICS (folders too)
    h = k.CreateFileW(path, 0, 7, None, 3, 0x02000000, None)
    if not h or h == wintypes.HANDLE(-1).value:
        return None
    try:
        buf = ctypes.create_unicode_buffer(32768)
        n = k.GetFinalPathNameByHandleW(h, buf, len(buf), 0)     # FILE_NAME_NORMALIZED | VOLUME_NAME_DOS
        if not 0 < n < len(buf):
            return None
        s = buf.value
    finally:
        k.CloseHandle(h)
    if s.startswith('\\\\?\\UNC\\'):
        return '\\\\' + s[8:]
    return s[4:] if s.startswith('\\\\?\\') else s


def _long_path(path: str) -> str:
    import ctypes
    from ctypes import wintypes
    k = _kernel32()
    k.GetLongPathNameW.restype = wintypes.DWORD
    k.GetLongPathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    buf = ctypes.create_unicode_buffer(32768)
    n = k.GetLongPathNameW(path, buf, len(buf))
    return buf.value if 0 < n < len(buf) else path


def real_path(path: PathLike) -> str:
    """Where the existing file ``path`` really is on disk, as processes outside this program see it.

    A packaged (MSIX) host, for example an app installed from the Store, redirects files that its
    processes write under ``%LOCALAPPDATA%`` into ``%LOCALAPPDATA%\\Packages\\<app>\\LocalCache``.
    Inside the package the usual name keeps working, but AgentSvr.exe (started by COM outside the
    package) finds the file only under its real name: with the usual name Agent reports
    0x80070003. Returns ``path`` (made absolute) when it is not redirected, when it is a mapped
    network drive, off Windows, or when the lookup fails."""
    p = os.path.abspath(os.fspath(path))
    if os.name != 'nt':
        return p
    try:
        final = _final_path(p)
        if not final or os.path.normcase(final) == os.path.normcase(_long_path(p)):
            return p
    except (OSError, AttributeError, ValueError) as e:      # no ctypes / API: keep the path
        log.debug('real_path(%s): %s', p, e)
        return p
    if final.startswith('\\\\') and not p.startswith('\\\\'):
        return p                    # a mapped network drive: AgentSvr runs as the same user and sees it
    log.info('%s is redirected to %s (packaged host); handing Agent the real path', p, final)
    return final


def _ansi_for_agent(path: str) -> Optional[str]:
    """``path`` or its 8.3 form when the ANSI code page can hold it and it fits MAX_PATH."""
    form = paths.ansi_form(path)
    if form and len(form) > _MAX_ANSI_PATH:
        sp = paths.short_path(path)
        form = sp if paths.ansi_ok(sp) and len(sp) <= _MAX_ANSI_PATH else None
    return form


def _staging_roots() -> list[str]:
    """Folders tried, in order, for a staged copy: ``%TEMP%\\VoiceForge\\agent`` (cleaned by Windows,
    not redirected by packaged hosts), then ``<work dir>\\agent`` (VOICEFORGE_WORK)."""
    roots = [os.path.join(tempfile.gettempdir(), 'VoiceForge', 'agent')]
    try:
        roots.append(os.path.join(paths.work_dir(), 'agent'))
    except OSError as e:                    # paths.WorkDirError is an OSError
        log.debug('work folder unusable for staging: %s', e)
    out: list[str] = []
    for r in roots:
        if os.path.normcase(os.path.abspath(r)) not in [os.path.normcase(os.path.abspath(x)) for x in out]:
            out.append(r)
    return out


def _remove(path: Optional[str]) -> bool:
    if not path:
        return True
    try:
        os.remove(path)
        return True
    except FileNotFoundError:
        return True
    except OSError as e:
        log.debug('cannot remove %s yet: %s', path, e)
        return False


def _sweep_stale(root: str, max_age_s: float = _STALE_S) -> int:
    """Remove staged copies in ``root`` older than ``max_age_s`` (left behind when Agent still had
    a file open, or by a crash), and the fixed-name ``speech.*`` copies older versions left there."""
    now = time.time()
    n = 0
    names = glob.glob(os.path.join(root, _STAGE_PREFIX + '*'))
    names += [os.path.join(root, 'speech' + e) for e in ('.lwv', '.wav')]
    for f in names:
        try:
            if os.path.isfile(f) and now - os.path.getmtime(f) > max_age_s and _remove(f):
                n += 1
        except OSError:
            pass
    return n


def agent_path(path: PathLike) -> tuple[str, Optional[str]]:
    """The path to hand MS Agent for the existing sound file ``path``, and the staged copy to
    remove afterwards (None when no copy was made).

    The LWV player opens sound files with ``mmioOpenA`` after ``WideCharToMultiByte(CP_ACP)``
    (0x67f728d8), inside AgentSvr.exe. So the path is first resolved to the file's real location
    (:func:`real_path`, for packaged hosts), then used as is or in its 8.3 form when the ANSI code
    page can hold it. Otherwise a copy with a unique name is made in the first folder of
    ``%TEMP%\\VoiceForge\\agent`` / ``<work dir>\\agent`` whose real path is ANSI-safe; copies older
    than an hour are swept there. Raises :class:`EngineError` saying what to do when no folder
    works."""
    src = os.path.abspath(os.fspath(path))
    form = _ansi_for_agent(real_path(src))
    if form:
        return form, None
    ext = os.path.splitext(src)[1].lower()
    if not (ext.isascii() and ext[1:].isalnum() and len(ext) <= 5):
        ext = '.wav'
    tried: list[str] = []
    for root in _staging_roots():
        try:
            os.makedirs(root, exist_ok=True)
        except OSError as e:
            tried.append('%s: %s' % (root, e.strerror or e))
            continue
        _sweep_stale(root)
        dst = None
        try:
            fd, dst = tempfile.mkstemp(prefix=_STAGE_PREFIX, suffix=ext, dir=root)
            os.close(fd)
            shutil.copyfile(src, dst)
        except OSError as e:
            _remove(dst)
            tried.append('%s: %s' % (root, e.strerror or e))
            continue
        form = _ansi_for_agent(real_path(dst))
        if form:
            log.info('staged %s as %s (MS Agent needs a path in the ANSI code page)', src, form)
            return form, dst
        _remove(dst)
        tried.append('%s: its real path does not fit the ANSI code page' % root)
    raise EngineError(
        'MS Agent cannot open the sound file %s: Agent\'s player only accepts paths the ANSI code page '
        '(%s) can hold, and no copy could be made in a folder whose path it can hold (tried %s). Move the '
        'file to a folder with a plain name (letters A-Z, digits), or set VOICEFORGE_WORK to such a folder.'
        % (src, paths.ansi_codepage(), '; '.join(tried) or 'no folder'))


def _ansi_audio_path(path: str) -> str:
    """Back-compat wrapper of :func:`agent_path` (the staged copy, if any, is left in place)."""
    return agent_path(path)[0]


def audio_seconds(path: PathLike) -> Optional[float]:
    """Length in seconds of a .wav/.lwv file from its RIFF header (``data`` size / bytes per
    second, clamped to the file size), or None when it is not a readable RIFF WAVE."""
    try:
        size = os.path.getsize(path)
        with open(os.fspath(path), 'rb') as f:
            hdr = f.read(12)
            if len(hdr) < 12 or hdr[:4] != b'RIFF' or hdr[8:12] != b'WAVE':
                return None
            end = min(size, 8 + struct.unpack_from('<I', hdr, 4)[0])
            pos, avg, data = 12, None, None
            while pos + 8 <= end and (avg is None or data is None):
                f.seek(pos)
                ck = f.read(8)
                if len(ck) < 8:
                    break
                cid, n = ck[:4], struct.unpack_from('<I', ck, 4)[0]
                if cid == b'fmt ' and avg is None:
                    fmt = f.read(min(n, 16))
                    if len(fmt) >= 12:
                        avg = struct.unpack_from('<I', fmt, 8)[0]
                elif cid == b'data' and data is None:
                    data = min(n, size - pos - 8)
                pos += 8 + n + (n & 1)
    except (OSError, struct.error):
        return None
    if not avg or data is None:
        return None
    return max(0, data) / float(avg)


def speak_timeout(timeout: float, audio_s: Optional[float] = None, text: Optional[str] = None,
                  speed: Optional[int] = None) -> float:
    """The speak timeout :func:`speak` really uses: ``timeout``, raised to the sound's length
    + 10 % + :data:`TIMEOUT_MARGIN_S` when a sound file plays, or for text alone to an estimate at
    ``speed`` words/min (default 100, slower than the stock voices) + the margin. Agent stops a
    request that reaches the timeout (agentspeak calls StopAll), so a long song or effect must
    not be cut off by the 60 s default."""
    t = float(timeout)
    if audio_s:
        return max(t, audio_s * 1.1 + TIMEOUT_MARGIN_S)
    if text:
        wpm = max(10.0, float(speed)) if speed else _EST_WPM
        words = max(len(text.split()), len(text) / 6.0)
        return max(t, words * 60.0 / wpm + TIMEOUT_MARGIN_S)
    return t


def _file_error(summary: dict, audio_path: str) -> None:
    """Replace agentspeak's generic 'speak request failed' with a message that names the sound
    file when Agent's HRESULT says it could not open it."""
    try:
        hr = int(str(summary.get('hr') or '0'), 16) & 0xFFFFFFFF
    except ValueError:
        return
    why = _FILE_HRESULTS.get(hr)
    if why:
        summary['agent_error'] = summary.get('error')
        summary['error'] = 'MS Agent could not open the sound file %s (%s, hr 0x%08X)' % (audio_path, why, hr)


def _run(args: list[str], timeout: float, cancel: Optional[Any] = None) -> tuple[int, list[dict], str]:
    """Run agentspeak with ``args`` and read its JSON lines. ``cancel``: a callable polled while it runs;
    once it returns True, agentspeak is told to stop the character (its ``--stop-event``) and, if it
    has not finished :data:`STOP_GRACE_S` later, killed. An agentspeak built before 1.1 has no stop
    event: it is left to finish (killing it would leave the character on screen)."""
    exe = _require_exe()
    stop = None
    if cancel is not None:
        if _supports_stop(exe):
            stop = _StopEvent()
            if stop.handle:
                args = args + ['--stop-event', stop.name]
            else:
                stop = None
        else:
            log.info('%s predates --stop-event (rebuild tools/agentspeak); Cancel cannot stop the character', exe)
    log.debug('agentspeak %s', ' '.join(args))
    try:
        if stop is None:
            p = subprocess.run([exe] + args, capture_output=True, text=True, encoding='utf-8',
                               errors='replace', timeout=timeout,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            rc, out, err = p.returncode, p.stdout, p.stderr
        else:
            rc, out, err = _run_cancellable([exe] + args, timeout, cancel, stop)
    except subprocess.TimeoutExpired as e:
        raise EngineError('agentspeak did not finish within %.0f s' % timeout) from e
    except OSError as e:
        raise EngineError('cannot run agentspeak: %s' % e) from e
    finally:
        if stop is not None:
            stop.close()
    lines = []
    for ln in out.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            lines.append(json.loads(ln))
        except ValueError:
            log.debug('agentspeak: %s', ln)
    return rc, lines, err.strip()


def _run_cancellable(cmd: list[str], timeout: float, cancel: Any, stop: '_StopEvent') -> tuple[int, str, str]:
    """``subprocess.run`` for a process that watches ``stop``: set it once ``cancel()`` is True."""
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8',
                         errors='replace', creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    deadline = time.monotonic() + timeout
    asked: Optional[float] = None
    while True:
        try:
            out, err = p.communicate(timeout=0.1)
            return p.returncode, out or '', err or ''
        except subprocess.TimeoutExpired:
            pass
        now = time.monotonic()
        if asked is None and cancel():
            asked = now
            stop.set()
        if (asked is not None and now - asked > STOP_GRACE_S) or now > deadline:
            p.kill()
            out, err = p.communicate()
            if asked is None:
                raise subprocess.TimeoutExpired(cmd, timeout)
            return p.returncode, out or '', err or ''


def _supports_stop(exe: str) -> bool:
    """True when ``exe`` is an agentspeak that knows ``--stop-event`` (1.1 and later)."""
    try:
        st = os.stat(exe)
    except OSError:
        return False
    return _has_marker(exe, st.st_mtime_ns, st.st_size)


@functools.lru_cache(maxsize=8)
def _has_marker(exe: str, mtime_ns: int, size: int) -> bool:
    try:
        with open(exe, 'rb') as f:
            return b'--stop-event' in f.read()
    except OSError:
        return False


class _StopEvent:
    """A named, manual-reset Windows event that tells agentspeak to stop (``SetEvent``)."""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes
        self.name = 'Local\\VoiceForge-agentspeak-%d-%d' % (os.getpid(), next(_stop_ids))
        k = self._k = _kernel32()
        k.CreateEventW.restype = wintypes.HANDLE
        k.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        k.SetEvent.argtypes = [wintypes.HANDLE]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = k.CreateEventW(None, True, False, self.name)

    def set(self) -> None:
        if self.handle:
            self._k.SetEvent(self.handle)

    def close(self) -> None:
        if self.handle:
            self._k.CloseHandle(self.handle)
            self.handle = None


def version(timeout: float = 60.0) -> dict:
    """``{'agent_version': '2.0', 'version': <agentspeak>}`` (starts the Agent server)."""
    rc, lines, err = _run(['version'], timeout)
    if rc != 0 or not lines:
        raise EngineError('Agent server unavailable: %s' % (err or EXIT_MEANING.get(rc, rc)))
    return lines[-1]


def character_info(character: str, timeout: float = 60.0) -> dict:
    """Load ``character`` (name or .acs path) without showing it and return its details:
    name, description, guid, tts_mode, tts_speed, tts_pitch, width, height, language,
    animations."""
    rc, lines, err = _run(['info', '--char', os.fspath(character)], timeout)
    last = lines[-1] if lines else {}
    if rc != 0 or not last.get('ok'):
        raise EngineError('cannot load character %r: %s' % (character, last.get('error') or err or EXIT_MEANING.get(rc, rc)))
    return last['info']


def speak(character: str, text: Optional[str] = None, audio: Any = None,
          tts_mode_guid: Optional[str] = None, pitch: Optional[int] = None,
          speed: Optional[int] = None, *, timeline: Any = None, language: Optional[int] = None,
          position: Optional[Sequence[int]] = None, capture_dir: Optional[PathLike] = None,
          capture_ms: int = 50, capture_max: int = 400, capture_pad: Optional[Sequence[int]] = None,
          pre_ms: int = 300, hold_ms: int = 300, fast_show: bool = False, animation: Optional[str] = None,
          keep: bool = False, sound_effects: bool = True, balloon: bool = True,
          timeout: float = 60.0, check: bool = False, cancel: Optional[Any] = None) -> SpeakResult:
    """Make an MS Agent character speak and wait until it is done.

    * ``character``: name in the chars folder (``'Merlin'``) or an ``.acs`` path.
    * ``text``: words to say (TTS) or, with ``audio``, the balloon text. With an LWV file and no
      text, Agent shows the words stored in the file, revealed in step with the sound; with text
      that matches those words the balloon is also kept in step, other text is shown at once.
    * ``audio``: a ``.wav`` / ``.lwv`` path, or ``(pcm, sample_rate)``, which is written to a
      temporary LWV with :func:`voiceforge.agent.lwv.write_lwv` (``timeline`` = its phones and
      words; without one the mouth follows loudness).
    * ``tts_mode_guid``: SAPI 4 TTS mode for text (default: the character's own); set ``language``
      too when the mode's language differs from the character's.
    * ``pitch`` / ``speed``: sent as ``\\Pit=\\`` / ``\\Spd=\\`` tags in front of the text (TTS only).
    * ``capture_dir``: save PNG frames every ``capture_ms`` (pre, speak and post phases) of the
      character's own window (no desktop pixels); ``capture_pad`` grabs a padded screen rectangle
      instead (that one does include the desktop behind the character).
    * ``timeout``: seconds Agent may take to speak; raised automatically to the sound's length plus
      a margin (:func:`speak_timeout`), so long audio is never cut off.
    * ``check``: raise :class:`voiceforge.errors.EngineError` when Agent reports a failure.
    * ``cancel``: a callable polled while Agent performs; once it returns True the character stops and
      hides (the result's ``error`` is 'stopped'). Only one performance runs at a time: a second call
      waits for the first (and gives up when its own ``cancel`` returns True meanwhile).

    Sound files are handed to Agent by their real, ANSI-safe path (:func:`agent_path`); a copy
    staged for that is deleted again before this returns.
    """
    if not text and audio is None:
        raise ValueError('speak() needs text, audio or both')
    tmpdir = None
    staged = None
    agent_audio = ''
    try:
        args = ['speak', '--char', os.fspath(character),
                '--pre-ms', str(int(pre_ms)), '--hold-ms', str(int(hold_ms))]
        if text:
            tmpdir = tmpdir or tempfile.mkdtemp(prefix='vf_agent_')
            tf = os.path.join(tmpdir, 'text.txt')
            with open(tf, 'w', encoding='utf-8', newline='') as f:
                f.write(text)
            args += ['--text-file', tf]
        seconds = None
        if audio is not None:
            if isinstance(audio, (tuple, list)) and len(audio) == 2 and not isinstance(audio[0], (str, os.PathLike)):
                from . import lwv
                tmpdir = tmpdir or tempfile.mkdtemp(prefix='vf_agent_')
                path = os.path.join(tmpdir, 'speech.lwv')
                seconds = lwv.write_lwv(path, audio[0], int(audio[1]), text, timeline).seconds
            else:
                path = os.path.abspath(os.fspath(audio))
                if not os.path.isfile(path):
                    raise FileNotFoundError(path)
                seconds = audio_seconds(path)
            agent_audio, staged = agent_path(path)
            args += ['--audio', agent_audio]
        eff_timeout = speak_timeout(timeout, seconds, None if audio is not None else text, speed)
        if eff_timeout > timeout:
            log.info('speak timeout raised from %g s to %.0f s for %s', timeout, eff_timeout,
                     '%.1f s of audio' % seconds if seconds else 'the text')
        args[3:3] = ['--timeout', '%g' % eff_timeout]
        if tts_mode_guid:
            args += ['--tts-mode', str(tts_mode_guid)]
        if language is not None:
            args += ['--language', str(int(language))]
        if pitch is not None:
            args += ['--pitch', str(int(pitch))]
        if speed is not None:
            args += ['--speed', str(int(speed))]
        if position is not None:
            args += ['--x', str(int(position[0])), '--y', str(int(position[1]))]
        if capture_dir is not None:
            cd = os.path.abspath(os.fspath(capture_dir))
            os.makedirs(cd, exist_ok=True)
            args += ['--capture', cd, '--capture-ms', str(int(capture_ms)), '--capture-max', str(int(capture_max))]
            if capture_pad is not None:
                args += ['--capture-pad', ','.join(str(int(v)) for v in capture_pad)]
        if fast_show:
            args.append('--fast-show')
        if animation:
            args += ['--anim', animation]
        if keep:
            args.append('--keep')
        if not sound_effects:
            args.append('--no-sound-fx')
        if not balloon:
            args.append('--balloon-off')
        # agentspeak's timeout covers the Speak request only; Show, an animation and Hide can each
        # take up to 15 s and connecting to a cold server a few more
        outer = eff_timeout + (max(0, int(pre_ms)) + max(0, int(hold_ms))) / 1000.0 + 60.0
        while not _PERFORMANCE.acquire(timeout=0.1):
            if cancel is not None and cancel():
                return SpeakResult(ok=False, returncode=7, summary={'ok': False, 'error': 'stopped'},
                                   events=[], captures=[], stderr='', timeout_s=eff_timeout, audio_path=agent_audio)
        try:
            rc, lines, err = _run(args, outer, cancel)
        finally:
            _PERFORMANCE.release()
        summary = lines[-1] if lines and 'ok' in lines[-1] else {}
        events = [ln for ln in lines if 'event' in ln and ln.get('event') != 'capture']
        caps = [ln for ln in lines if ln.get('event') == 'capture']
        res = SpeakResult(ok=(rc == 0 and bool(summary.get('ok'))), returncode=rc, summary=summary,
                          events=events, captures=caps, stderr=err, timeout_s=eff_timeout,
                          audio_path=agent_audio)
        if agent_audio and not res.ok:
            _file_error(summary, agent_audio)
        if check and not res.ok:
            raise EngineError('MS Agent speak failed (%s): %s' % (res.error, err))
        return res
    finally:
        if staged and not _remove(staged):
            log.debug('staged copy %s is still in use; it is swept later', staged)
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)


# =============================================================================================
# capture analysis
# =============================================================================================
def read_png(path: PathLike) -> np.ndarray:
    """Decode an 8-bit RGB/RGBA/gray PNG (as agentspeak writes) to an (h, w, 3) uint8 array.
    Stdlib zlib only; interlaced and palette images are not supported."""
    with open(os.fspath(path), 'rb') as f:
        data = f.read()
    if data[:8] != b'\x89PNG\r\n\x1a\n':
        raise ValueError('not a PNG: %s' % path)
    pos, idat = 8, b''
    w = h = depth = ctype = interlace = 0
    while pos + 8 <= len(data):
        n, typ = struct.unpack('>I4s', data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        if typ == b'IHDR':
            w, h, depth, ctype, _, _, interlace = struct.unpack('>IIBBBBB', body)
        elif typ == b'IDAT':
            idat += body
        elif typ == b'IEND':
            break
        pos += 12 + n
    chans = {0: 1, 2: 3, 4: 2, 6: 4}.get(ctype)
    if depth != 8 or chans is None or interlace:
        raise ValueError('unsupported PNG (depth %d, colour type %d, interlace %d)' % (depth, ctype, interlace))
    raw = zlib.decompress(idat)
    stride = w * chans
    img = np.zeros((h, stride), np.uint8)
    prev = np.zeros(stride, np.int32)
    for y in range(h):
        ft = raw[y * (stride + 1)]
        line = np.frombuffer(raw, np.uint8, stride, y * (stride + 1) + 1).astype(np.int32)
        if ft == 0:
            cur = line
        elif ft == 2:
            cur = (line + prev) & 0xFF
        else:   # sub / average / paeth need the running left neighbour
            cur = np.zeros(stride, np.int32)
            for x in range(stride):
                a = cur[x - chans] if x >= chans else 0
                b = prev[x]
                c = prev[x - chans] if x >= chans else 0
                if ft == 1:
                    pr = a
                elif ft == 3:
                    pr = (a + b) // 2
                else:
                    p = a + b - c
                    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                    pr = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                cur[x] = (line[x] + pr) & 0xFF
        img[y] = cur
        prev = cur
    img = img.reshape(h, w, chans)
    if chans == 1:
        img = np.repeat(img, 3, axis=2)
    elif chans == 2:
        img = np.repeat(img[:, :, :1], 3, axis=2)
    return np.ascontiguousarray(img[:, :, :3])


def mouth_activity(result: SpeakResult, region: Optional[Sequence[int]] = None,
                   threshold: float = 8.0) -> dict:
    """Measure how much the character changed while speaking, from the captured frames.

    Without ``region`` (left, top, right, bottom in frame pixels) the region is found
    automatically: the pixels that change between the rest frame (last 'pre' capture) and the
    'speak' frames. Returns ``{frames, changed_frames, distinct, region, changes}``: the number of
    speak-phase frames, how many differ from the rest frame inside the region, how many distinct
    images the region showed, and per-frame (t_ms, mean abs difference). A lip-synced character
    shows several distinct mouth images; a still one shows 1."""
    caps = result.captures
    pre = [c for c in caps if c.get('phase') == 'pre']
    spk = [c for c in caps if c.get('phase') == 'speak']
    if not pre or not spk:
        return {'frames': len(spk), 'changed_frames': 0, 'distinct': 0, 'region': None, 'changes': []}
    rest = read_png(pre[-1]['file']).astype(np.int16)
    frames = [read_png(c['file']).astype(np.int16) for c in spk]
    frames = [f for f in frames if f.shape == rest.shape]
    if region is None:
        diff = np.zeros(rest.shape[:2], np.int32)
        for f in frames:
            diff += (np.abs(f - rest).sum(axis=2) > 3 * threshold)
        ys, xs = np.nonzero(diff >= max(1, len(frames) // 20))
        if len(ys):
            region = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)
        else:
            region = (0, 0, rest.shape[1], rest.shape[0])
    l, t, r, b = region
    rr = rest[t:b, l:r]
    changes, seen, changed = [], set(), 0
    for c, f in zip(spk, frames):
        roi = f[t:b, l:r]
        d = float(np.abs(roi - rr).mean()) if roi.size else 0.0
        changes.append((c.get('t_ms'), round(d, 3)))
        if d > threshold / 4:
            changed += 1
        seen.add(((roi // 16).astype(np.uint8)).tobytes())
    return {'frames': len(frames), 'changed_frames': changed, 'distinct': len(seen),
            'region': region, 'changes': changes}
