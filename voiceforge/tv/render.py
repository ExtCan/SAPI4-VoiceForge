"""Speak text with the ORIGINAL TruVoice engine (installed, or any patched copy) - no install needed.

Every render loads the engine DLL straight into ``tools/sapi4render/sapi4render.exe``
(``--engine-dll``, ``DllGetClassObject``) in a fresh 32-bit process. Nothing is registered or
installed and the SAPI 4 runtime is not needed; the tool's registry guard blocks every registry
write (the engine only reads ``HKCU\\Software\\L&H\\TruVoice\\TextToSpeech\\*`` user settings and its
own ``InprocServer32`` path, to find an optional ``english.dic`` user dictionary). A copy with a fresh
identity (:meth:`TruVoiceDLL.new_identity`) is opened with ``--engine-clsid``.

    >>> from voiceforge.tv.render import render
    >>> pcm, rate = render('Hello, my name is Peter.', mode='Adult Male #1')       # installed engine
    >>> pcm, rate = render('Arr!', mode=1, dll=my_tv_dll, pitch=70, speed=120)     # a patched TruVoiceDLL

An unmodified copy renders bit-identically to the installed engine (tests/test_tv_render.py).
"""
from __future__ import annotations

import glob
import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from typing import Any, Optional, Union

import numpy as np

from .. import paths
from ..errors import EngineError
from .engine import ENGINE_CLSID, PHONE_SAMPLE_RATE, SAMPLE_RATE, TruVoiceDLL, TruVoiceMode, mode_guid

log = logging.getLogger('voiceforge.tv.render')

PathLike = Union[str, 'os.PathLike[str]']
DllArg = Union[None, PathLike, TruVoiceDLL]
ModeArg = Union[int, str, TruVoiceMode]

PITCH_RANGE = (50, 400)      # ITTSAttributes::PitchSet accepts 50..400 Hz (0x100760f0), else error
SPEED_RANGE = (50, 250)      # SpeedSet accepts 50..250 words/min (0x10076206)
FACTOR_MAX = 10.0            # a float pitch / speed up to this is a factor of the mode default, above it absolute
_CREATE_NO_WINDOW = 0x08000000
_CACHE_KEEP_S = 3600.0
_CACHE_MAX = 24                 # cached patched copies kept for repeated previews


@dataclass
class TruVoiceRender:
    """Result of :func:`render_result`: int16 ``pcm``, ``rate`` (11025, or 8000 for phone modes),
    the sapi4render ``summary`` dict and (with ``events=True``) the engine's ``events`` sidecar
    (word positions, phoneme/viseme events at TruVoice's chunk granularity, bookmarks)."""
    pcm: np.ndarray
    rate: int
    mode_guid: str
    summary: dict
    events: Optional[dict] = None

    @property
    def seconds(self) -> float:
        return len(self.pcm) / float(self.rate or 1)


# ---------------------------------------------------------------------------------------------
# locating things
# ---------------------------------------------------------------------------------------------
def _exe() -> str:
    if os.name != 'nt':
        raise EngineError('the TruVoice engine is a 32-bit Windows DLL; it runs on Windows only')
    from ..engines import sapi4
    exe = sapi4.exe_path()
    if not exe:
        raise EngineError('tools/sapi4render/sapi4render.exe is missing and could not be built '
                          '(needs MSVC x86: run tools/sapi4render/build.cmd)')
    return exe


def available() -> dict:
    """``{'ok': bool, 'why': str, 'dll': path|None}``."""
    from . import installed_dll
    if os.name != 'nt':
        return {'ok': False, 'why': 'TruVoice runs on Windows only', 'dll': None}
    dll = installed_dll()
    if not dll:
        return {'ok': False, 'why': 'TruVoice (tv_enua.dll) is not installed; install the L&H TruVoice American '
                                    'English engine (tv_enua.exe) or set VOICEFORGE_TRUVOICE to a copy of tv_enua.dll',
                'dll': None}
    try:
        _exe()
    except EngineError as e:
        return {'ok': False, 'why': str(e), 'dll': dll}
    try:
        TruVoiceDLL.load(dll)
    except Exception as e:            # FormatError / VoiceForgeError: unsupported build
        return {'ok': False, 'why': 'unsupported tv_enua.dll at %s: %s' % (dll, e), 'dll': dll}
    return {'ok': True, 'why': 'TruVoice found at %s' % dll, 'dll': dll}


def _cache_dir() -> str:
    d = os.path.join(paths.work_dir(), 'truvoice')
    os.makedirs(d, exist_ok=True)
    return d


def _prune_cache(d: str) -> None:
    """Delete cached render copies older than an hour, and the oldest beyond :data:`_CACHE_MAX` (each is
    1.2 MB). Copies touched in the last minute are kept: another render may be using them."""
    now = time.time()
    items = []
    for p in glob.glob(os.path.join(d, 'tv_*.dll')) + glob.glob(os.path.join(d, 'tv_*.tmp')):
        try:
            items.append((os.path.getmtime(p), p))
        except OSError:
            pass
    items.sort(reverse=True)
    for i, (mt, p) in enumerate(items):
        age = now - mt
        if age > _CACHE_KEEP_S or (i >= _CACHE_MAX and age > 60.0):
            try:
                os.remove(p)
            except OSError:
                pass                      # in use by a running render: keep it


def resolve(dll: DllArg = None) -> tuple[str, TruVoiceDLL]:
    """``(path on disk, TruVoiceDLL)`` for a ``dll`` argument: None = the installed engine, a path, or a
    :class:`TruVoiceDLL` (its current edits are written to a cached temporary copy in the work folder)."""
    if dll is None:
        from . import installed_dll
        p = installed_dll()
        if not p:
            raise EngineError(available()['why'])
        return p, TruVoiceDLL.load(p)
    if isinstance(dll, TruVoiceDLL):
        if not dll.modified and dll.source_path and os.path.isfile(dll.source_path):
            return dll.source_path, dll
        import hashlib
        data = dll.to_bytes()
        d = _cache_dir()
        p = os.path.join(d, 'tv_%s.dll' % hashlib.sha256(data).hexdigest()[:16])
        if not os.path.isfile(p):
            _prune_cache(d)
            tmp = p + '.%d.tmp' % os.getpid()
            with open(tmp, 'wb') as f:
                f.write(data)
            os.replace(tmp, p)
        else:
            os.utime(p, None)
        return p, TruVoiceDLL(data, p)
    p = os.path.abspath(os.fspath(dll))
    if not os.path.isfile(p):
        raise EngineError('TruVoice DLL not found: %s' % p)
    return p, TruVoiceDLL.load(p)


def _mode_guid(tv: TruVoiceDLL, mode: ModeArg) -> tuple[str, int]:
    """(mode GUID, slot index incl. +10 for a phone mode)."""
    if isinstance(mode, (int, np.integer)) and not isinstance(mode, bool):
        idx = int(mode)
        if not tv.listed(idx):
            raise ValueError('mode index %d out of range: this engine lists %d mode(s) (0..%d)'
                             % (idx, tv.mode_count, tv.mode_count - 1))
        return mode_guid(tv.engine_clsid, idx), idx
    if isinstance(mode, str) and 'phone optimized' in mode.lower():
        base = tv.mode(mode.lower().replace('(phone optimized)', '').strip())
        if not tv.listed(base.index + 10):
            raise ValueError('this DLL does not list the phone-optimized twin of slot %d '
                             '(TruVoiceDLL.set_phone_modes / set_mode_count)' % base.index)
        return mode_guid(tv.engine_clsid, base.index + 10), base.index + 10
    if isinstance(mode, str) and mode.strip().startswith('{'):
        g = mode.strip().upper()
        if g in (x.upper() for x in tv.mode_guids()):
            return g, tv.mode_guids().index(g)
    m = tv.mode(mode)
    if not tv.listed(m.index):
        raise ValueError('slot %d (%s) is not listed by this engine (it lists %d mode(s)), so it cannot be selected'
                         % (m.index, m.label, tv.mode_count))
    return m.guid, m.index


def engine_value(name: str, value: Any, default: int, rng: tuple[int, int], unit: str) -> int:
    """The absolute engine value (Hz or words/min) for a ``pitch`` / ``speed`` argument.

    An int (also a numpy integer), or a float above :data:`FACTOR_MAX`, is the absolute value; a float
    up to :data:`FACTOR_MAX` is a factor of the mode's ``default`` (1.25 = 25 % above it). The split is
    unambiguous because the engine accepts no absolute value below 50 and no factor above 5 fits its
    range. Raises ValueError (naming the rule) outside ``rng``."""
    if isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating)):
        raise ValueError('%s must be a number, not %r' % (name, value))
    factor = isinstance(value, (float, np.floating)) and float(value) <= FACTOR_MAX
    v = default * float(value) if factor else float(value)
    iv = int(round(v))
    if not rng[0] <= iv <= rng[1]:
        how = ('factor %g x the mode default %d %s = %d %s' % (value, default, unit, iv, unit) if factor
               else '%g %s' % (value, unit))
        raise ValueError('%s %s is outside the engine range %d..%d %s (an int or a float above %g is %s; a float '
                         'up to %g is a factor of the mode default)'
                         % (name, how, rng[0], rng[1], unit, FACTOR_MAX, unit, FACTOR_MAX))
    return iv


# ---------------------------------------------------------------------------------------------
# rendering
# ---------------------------------------------------------------------------------------------
def render_result(text: str, mode: ModeArg = 0, pitch: Optional[Union[int, float]] = None,
                  speed: Optional[Union[int, float]] = None, volume: Optional[int] = None, dll: DllArg = None,
                  tags: bool = True, events: bool = False, out_wav: Optional[PathLike] = None,
                  timeout: float = 120.0, rebase: bool = False) -> TruVoiceRender:
    """Render ``text`` and return a :class:`TruVoiceRender`.

    * ``mode``: slot index (0..9, 10..19 = phone-optimized twins when enabled), mode GUID, name
      ('Adult Male #1', the full SAPI name, or the speaker 'Peter');
    * ``pitch``: Hz (50..400) as an int or a float above 10 (``150`` and ``150.0`` are both 150 Hz); a
      float up to 10 is a factor of the mode's baseline pitch (``1.25``), see :func:`engine_value`;
    * ``speed``: words/min (50..250) the same way; a float up to 10 is a factor of the mode's default speed;
    * ``volume``: 0..65535 (applied to both channels; TruVoice scales roughly by its square root);
    * ``tags``: send the text as SAPI 4 tagged text (``\\Pit=120\\``, ``\\Spd=180\\``, ``\\Vol=\\``,
      ``\\Pau=500\\``, ``\\Emp\\``, ``\\RmS=1\\``, ``\\Vce=Gender=Female\\``, ``\\Mrk=n\\``, ``\\Rst\\``);
    * ``dll``: None (installed engine), a path, or a :class:`TruVoiceDLL` with edits;
    * ``rebase``: load the DLL away from its preferred base (sapi4render ``--rebase``), to check that a
      patched copy also works when Windows relocates it (as can happen inside an MS Agent process).

    Raises :class:`voiceforge.errors.EngineError` when the engine cannot be run, ValueError for bad
    arguments."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError('render() needs a non-empty text')
    path, tv = resolve(dll)
    guid, idx = _mode_guid(tv, mode)
    slot = tv.modes[idx % 10]
    args = ['render', '--engine-dll', path, '--voice', guid, '--timeout', '%g' % timeout]
    if tv.engine_clsid.upper() != ENGINE_CLSID:
        args += ['--engine-clsid', tv.engine_clsid]
    if pitch is not None:
        args += ['--pitch', str(engine_value('pitch', pitch, slot.params['base_pitch'], PITCH_RANGE, 'Hz'))]
    if speed is not None:
        args += ['--speed', str(engine_value('speed', speed, slot.params['base_speed'], SPEED_RANGE, 'words/min'))]
    if volume is not None:
        v = int(volume)
        if not 0 <= v <= 0xffff:
            raise ValueError('volume must be 0..65535')
        args += ['--volume', str(v | (v << 16))]
    if not tags:
        args.append('--no-tags')
    if rebase:
        args.append('--rebase')
    work = tempfile.mkdtemp(prefix='tvr', dir=_cache_dir())
    try:
        wav = os.path.abspath(os.fspath(out_wav)) if out_wav is not None else os.path.join(work, 'out.wav')
        tf = os.path.join(work, 'text.txt')
        with open(tf, 'w', encoding='utf-8', newline='') as f:
            f.write(text)
        args += ['--text-file', tf, '--out', wav]
        ev_path = None
        if events:
            ev_path = os.path.join(work, 'events.json')
            args += ['--events', ev_path]
        rc, out, err = _run(args, timeout + 60.0)
        summary: dict = {}
        lines = out.strip().splitlines()
        if lines:
            try:
                summary = json.loads(lines[-1])
            except ValueError:
                summary = {}
        if rc != 0 or summary.get('status') != 'done':
            detail = ' | '.join(x for x in err.strip().splitlines() if x.strip())[-500:] or out.strip()[-300:]
            raise EngineError('TruVoice render failed (sapi4render exit %d%s): %s'
                              % (rc, ', engine crash' if rc < 0 or rc > 255 else '', detail))
        from ..engines.sapi4 import load_events, read_wav
        rate, pcm = read_wav(wav)
        ev = load_events(ev_path) if ev_path else None
        return TruVoiceRender(pcm=np.asarray(pcm, dtype=np.int16), rate=int(rate), mode_guid=guid, summary=summary,
                              events=ev)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def render(text: str, mode: ModeArg = 0, pitch: Optional[Union[int, float]] = None,
           speed: Optional[Union[int, float]] = None, volume: Optional[int] = None, dll: DllArg = None,
           tags: bool = True, timeout: float = 120.0) -> tuple[np.ndarray, int]:
    """Render ``text`` with TruVoice; returns ``(int16 pcm, sample rate)``. Arguments as
    :func:`render_result`."""
    r = render_result(text, mode=mode, pitch=pitch, speed=speed, volume=volume, dll=dll, tags=tags, timeout=timeout)
    return r.pcm, r.rate


def list_modes(dll: DllArg = None, timeout: float = 60.0) -> list[dict]:
    """The modes the engine itself enumerates (``TTSMODEINFOW`` dicts from sapi4render), e.g. to
    check that a patched copy lists its new names and GUIDs."""
    path, tv = resolve(dll)
    args = ['list', '--json', '--engine-dll', path]
    if tv.engine_clsid.upper() != ENGINE_CLSID:
        args += ['--engine-clsid', tv.engine_clsid]
    rc, out, err = _run(args, timeout)
    if rc != 0:
        raise EngineError('sapi4render list failed (exit %d): %s' % (rc, err.strip()[-400:]))
    try:
        start = out.index('{')
        data = json.loads(out[start:])
    except ValueError as e:
        raise EngineError('cannot parse the mode list from sapi4render: %s' % e) from e
    modes = data.get('modes', [])
    for m in modes:
        m['name'] = m.get('szModeName', '')
        m['guid'] = (m.get('gModeID') or '').upper()
    return modes


def _run(args: list[str], timeout: float) -> tuple[int, str, str]:
    exe = _exe()
    log.debug('sapi4render %s', subprocess.list2cmdline(args))
    try:
        p = subprocess.run([exe] + args, capture_output=True, timeout=timeout,
                           creationflags=_CREATE_NO_WINDOW if os.name == 'nt' else 0)
    except subprocess.TimeoutExpired as e:
        raise EngineError('sapi4render %s timed out after %.0f s' % (args[0], timeout)) from e
    except OSError as e:
        raise EngineError('cannot run %s: %s' % (exe, e)) from e
    return p.returncode, p.stdout.decode('utf-8', 'replace'), p.stderr.decode('utf-8', 'replace')


def expected_rate(mode_index: int) -> int:
    """Sample rate of a mode index (8000 for the phone-optimized twins 10..19)."""
    return PHONE_SAMPLE_RATE if mode_index >= 10 else SAMPLE_RATE
