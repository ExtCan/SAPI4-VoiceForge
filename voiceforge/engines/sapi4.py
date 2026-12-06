"""Bridge to the original SAPI 4 engines through ``tools/sapi4render/sapi4render.exe``.

``sapi4render`` is a 32-bit console program (C++, see ``tools/sapi4render/README.md`` and
``docs/formats/sapi4.md``). It drives the real engines through their SAPI 4 COM interfaces and
captures what they produce:

* the PCM, through its own in-memory audio destination (byte-identical to SAPI 4's
  ``AudioDestFile``);
* every notification (phoneme ``Visual`` with mouth shape, ``WordPosition``, ``BookMark``), with
  exact PCM byte offsets (``--events``);
* for the Microsoft engine (``msttssyn.dll``), every synthesis segment the engine's front end handed
  to its back end, ``{name, unit, dur, t[], f0[], amp[]}``, plus the front-end phone/word records
  and each segment's sample offset in the PCM (``--dump-segments``; detours on 0x63687974,
  0x636871a4, 0x63681cb2 and 0x636819e6, notes/ms-dsp.md §2.3/§3, notes/ms-cart.md §1).
  Re-rendering that list with the bit-exact back end (:mod:`voiceforge.ms.synth`) reproduces the
  engine's PCM sample for sample.

Engine selection:

* ``voice='Sam'`` (name, unique substring or ``{GUID}``) goes through the SAPI 4 enumerator
  (speech.dll), i.e. the voices installed on this machine;
* ``voice_file='x.vce'`` loads ``msttssyn.dll`` directly (``DllGetClassObject``) and points it at the
  folder of ``x.vce``; nothing is registered or installed. ``engine_dll`` picks the DLL (default:
  the registered one, else the copy inside the unpacked pack, :func:`voiceforge.paths.msttssyn_dll`);
* ``voice_dir`` is the same for a whole folder of ``.vce``/``.cfg`` files.

The Microsoft engine needs **no SAPI 4 runtime** in the ``voice_file``/``engine_dll`` modes: it
imports nothing from speech.dll, and the two speech.dll helpers it can ask COM for (the "Phoneme
Converter" of a ``BP=``/``EP=`` markup parser at 0x636837a4 and the "Lexicon Dialog" of
``ITTSDialogs``) are not used for rendering. Verified with ``isolated=True``, which makes such
requests fail and checks that speech.dll never gets loaded: text and IPA input with all tags render
identical PCM. When the runtime is missing, stock voice names (``'Sam'``, ``'Mary in Hall'``, ...)
are served from the pack's extracted installer folders.

The registry is never written: sapi4render blocks every engine registry write in-process.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import struct
import subprocess
import tempfile
import wave
from dataclasses import dataclass, field
from typing import Any, Optional, Union

import numpy as np

from .. import paths
from ..errors import EngineError, VoiceForgeError

log = logging.getLogger('voiceforge.engines.sapi4')

PathLike = Union[str, os.PathLike]
Number = Union[int, float, str]

MS_ENGINE_CLSID = '{E0725551-286F-11D0-8E73-00A0C9083363}'
TRUVOICE_ENGINE_CLSID = '{CA141FD0-AC7F-11D1-97A3-0060082730FF}'
TTS3000_ENGINE_CLSID = '{5FB67320-BF4B-11D1-AF19-444553540000}'
_ENGINE_KIND = {MS_ENGINE_CLSID: 'microsoft', TRUVOICE_ENGINE_CLSID: 'truvoice', TTS3000_ENGINE_CLSID: 'tts3000'}

# sapi4render exit codes (sapi4render.cpp wmain/CmdRender)
_RC_MEANING = {1: 'usage error', 2: 'error', 3: 'render did not complete (timeout or engine stopped early)',
               4: '--dump-segments: the Microsoft engine could not be instrumented',
               5: '--isolated: speech.dll was loaded'}
# Windows status codes a crashed sapi4render exits with
_CRASH_STATUS = {0xC0000005: 'access violation (engine crash)',
                 0xC00000FD: 'stack overflow (engine crash; see voiceforge.paths.ANSI_ONLY_TOOLS)',
                 0xC0000409: 'stack buffer overrun (engine crash)'}
_STOCK_ALIASES = {'sam': 'sam', 'mary': 'mary', 'female': 'mary', 'mike': 'mike', 'male': 'mike'}
_CREATE_NO_WINDOW = 0x08000000

_offline_modes_cache: dict[str, list[dict]] = {}


# =============================================================================================
# result types
# =============================================================================================
@dataclass
class EngineSegment:
    """One 0x50-byte synthesis segment ``S`` as the Microsoft engine rendered it.

    ``S`` layout (notes/ms-dsp.md §2.3): ``char name[16]`` @0, ``short unit`` @0x10 (Inventory
    unit, 0 = silence), ``float dur`` @0x14 (seconds), ``int n`` @0x18, ``float t[5]`` @0x1c
    (fractions of ``dur``), ``short f0[5]`` @0x30 (Hz), ``float amp[5]`` @0x3c (linear).
    ``dur``/``t``/``amp`` are the exact float32 values (decoded from ``raw``).

    ``offset``/``out_samples`` locate the segment's audio in the PCM. ``utt``/``word``/``pos`` link
    it to :attr:`SegmentDump.utterances` and the engine's per-word BuildSegments call (-1: not built
    by the front end, e.g. a ``\\Pau=\\`` silence). ``rec`` is the front-end record of that phone
    (``name``, duration factor ``d``, relative ``t``/``f0``/``amp`` targets), or None."""
    name: str
    unit: int
    dur: float
    t: list[float]
    f0: list[int]
    amp: list[float]
    offset: int
    out_samples: int
    utt: int = -1
    word: int = -1
    pos: int = -1
    rec: Optional[dict] = None
    raw: bytes = b''

    @property
    def end(self) -> int:
        return self.offset + self.out_samples


@dataclass
class CfgEvent:
    """The engine selected CFG variant ``index`` (0 = Normal) before segment ``before_segment``."""
    before_segment: int
    index: int


@dataclass
class SegmentDump:
    """Parsed ``sapi4render --dump-segments`` file (format ``voiceforge.segments/1``)."""
    segments: list[EngineSegment]
    utterances: list[list[dict]]
    cfg_events: list[CfgEvent]
    sample_rate: int
    consistent: bool
    mode: dict = field(default_factory=dict)
    text: str = ''
    raw: dict = field(default_factory=dict, repr=False)

    def synth_segments(self) -> list:
        """The segments as :class:`voiceforge.ms.synth.Segment` objects (exact float32 values)."""
        from ..ms.synth import Segment   # imported lazily: the bridge does not need the back end
        return [Segment(unit=s.unit, dur=s.dur, t=list(s.t), f0=list(s.f0), amp=list(s.amp), name=s.name)
                for s in self.segments]

    def phones(self) -> list[str]:
        return [s.name for s in self.segments]


@dataclass
class RenderResult:
    """What one render produced. ``pcm`` is int16 mono (the engines are mono), ``rate`` in Hz,
    ``events`` the parsed sidecar (``events=True``), ``segments`` the segment dump
    (``dump_segments=True``, Microsoft engine only)."""
    pcm: np.ndarray
    rate: int
    events: Optional[dict] = None
    segments: Optional[SegmentDump] = None
    summary: dict = field(default_factory=dict)
    wav_path: Optional[str] = None
    stderr: str = ''

    @property
    def seconds(self) -> float:
        return len(self.pcm) / float(self.rate) if self.rate else 0.0

    @property
    def voice(self) -> str:
        return self.summary.get('voice', '')


# =============================================================================================
# locating the tool / engines
# =============================================================================================
def exe_path(build: bool = True) -> Optional[str]:
    """Path of sapi4render.exe: ``%VOICEFORGE_SAPI4RENDER%`` if set (e.g. a development build),
    else ``tools/sapi4render/sapi4render.exe`` (built with MSVC on demand when ``build``), or None.

    sapi4render crashes when it is started from a path that the ANSI code page cannot represent
    (:data:`voiceforge.paths.ANSI_ONLY_TOOLS`), so such a path is replaced by its 8.3 short form or
    by a copy staged in the work folder (:func:`voiceforge.paths.ansi_exe`)."""
    env = os.environ.get('VOICEFORGE_SAPI4RENDER')
    if env:
        return paths.ansi_exe(env, 'sapi4render') if os.path.isfile(env) else None
    return paths.tool_exe('sapi4render', build=build)


def available() -> bool:
    """True when sapi4render.exe exists and at least one SAPI 4 engine can be driven: the SAPI 4
    runtime (installed voices) or an msttssyn.dll (registered or inside the unpacked pack)."""
    if os.name != 'nt':
        return False
    if not exe_path(build=False) and not exe_path(build=True):
        return False
    return bool(paths.sapi4_runtime_dll() or paths.msttssyn_dll())


def runtime_installed() -> bool:
    """True when the SAPI 4 runtime (speech.dll TTS enumerator) is registered on this machine."""
    return paths.sapi4_runtime_dll() is not None


def _require_exe() -> str:
    if os.name != 'nt':
        raise EngineError('the original SAPI 4 engines run on Windows only')
    exe = exe_path()
    if not exe:
        raise EngineError('tools/sapi4render/sapi4render.exe is missing and could not be built '
                          '(needs MSVC x86: run tools/sapi4render/build.cmd)')
    if not paths.ansi_ok(exe):
        raise EngineError('the engine bridge %s is in a folder whose path has characters that the Windows ANSI '
                          'code page (%s) cannot show, and no copy could be made in a folder without them '
                          '(it crashes when started from there). Move the VoiceForge folder to a path with only '
                          'such characters (for example C:\\VoiceForge), or set VOICEFORGE_WORK to one.'
                          % (exe, paths.ansi_codepage()))
    return exe


def _run(args: list[str], timeout: float) -> tuple[int, str, str]:
    exe = _require_exe()
    log.debug('sapi4render %s', subprocess.list2cmdline(args))
    try:
        p = subprocess.run([exe] + args, capture_output=True, timeout=timeout,
                           creationflags=_CREATE_NO_WINDOW if os.name == 'nt' else 0)
    except subprocess.TimeoutExpired as e:
        raise EngineError('sapi4render %s timed out after %.0f s' % (args[0], timeout)) from e
    except OSError as e:
        raise EngineError('cannot run %s: %s' % (exe, e)) from e
    return p.returncode, p.stdout.decode('utf-8', 'replace'), p.stderr.decode('utf-8', 'replace')


def _rc_meaning(rc: int) -> str:
    """What a sapi4render exit code means (its own codes, or a Windows crash status)."""
    if rc in _RC_MEANING:
        return _RC_MEANING[rc]
    return _CRASH_STATUS.get(rc & 0xFFFFFFFF, 'crash?')


def _fail(what: str, rc: int, out: str, err: str) -> EngineError:
    msg = err.strip().splitlines()
    detail = ' | '.join(m for m in msg if m.strip())[-600:] or out.strip()[-300:]
    return EngineError('sapi4render %s failed (exit %d: %s): %s' % (what, rc, _rc_meaning(rc), detail))


def _ansi_ok(path: str) -> bool:
    """msttssyn.dll is ANSI inside (FindFirstFileA / StgOpenStorage of an ANSI path), so a voice
    folder must be representable in the ANSI code page (notes/sapi4-oracle.md §8.1)."""
    return paths.ansi_ok(path)


def _short_path(path: str) -> str:
    return paths.short_path(path)


def _ansi_dir(path: str) -> str:
    """``path`` itself, or its 8.3 short form when only that is ANSI-representable."""
    form = paths.ansi_form(path)
    if form:
        return form
    raise EngineError('the voice folder %s has characters that the Windows ANSI code page (%s) cannot show and '
                      'no short 8.3 name, so the original engine cannot open it. Save the voice in a folder '
                      'whose path has only such characters (or, for voices VoiceForge stages itself, set '
                      'VOICEFORGE_WORK to such a folder, for example C:\\VoiceForgeWork).'
                      % (path, paths.ansi_codepage()))


def _scratch() -> str:
    """A fresh private folder for one render's text and output files (wide paths: any folder works)."""
    base = os.path.join(paths.work_dir(), 'sapi4')
    os.makedirs(base, exist_ok=True)
    return tempfile.mkdtemp(prefix='r', dir=base)


def _voice_scratch() -> Optional[str]:
    """A fresh private folder whose path the ANSI engine can open (for staging a voice), or None."""
    root = paths.ansi_scratch_root('sapi4')
    return tempfile.mkdtemp(prefix='v', dir=root) if root else None


def windows_temp() -> str:
    """``%WINDIR%\\TEMP``, the system folder the L&H TTS3000 SAPI engine writes its temporary files to."""
    return os.path.join(os.environ.get('WINDIR') or os.environ.get('SystemRoot') or r'C:\WINDOWS', 'TEMP')


def windows_temp_overlay(work: str) -> list[str]:
    """sapi4render options that send the engine DLLs' file calls on ``%WINDIR%\\TEMP`` to a folder in
    ``work`` (``<work>\\wintemp``, created; an ANSI-representable form when ``work`` has other characters).

    The L&H TTS3000 engine (lhsapi30.dll) rewrites ``C:\\Windows\\Temp\\~LHSAPI.DCT`` whenever one of
    its voices starts. With this overlay, which every :func:`render`, :func:`attributes` and
    :func:`phonemes` call adds, that write lands in VoiceForge's scratch folder: nothing outside the
    work folders changes. Reads of a file that is not in the scratch copy still see the real folder.
    Other callers of sapi4render (Fantasia X previews, L&H renders with another voice DLL) add the
    same options."""
    d = os.path.join(work, 'wintemp')
    os.makedirs(d, exist_ok=True)
    d = paths.ansi_form(os.path.abspath(d)) or d
    return ['--overlay', '%s=%s' % (windows_temp(), d)]


def _unchanged_source(voice: Any) -> Optional[str]:
    """The ``.vce`` an in-memory voice was loaded from, as a path the engine can open, when that
    file (and its same-stem ``.cfg``) still hold exactly the streams the voice would save and no
    other voice shares its folder (the engine scans the whole folder); else None."""
    src = getattr(voice, 'source_path', None)
    if not src or not hasattr(voice, 'streams') or not hasattr(voice, 'cfg_streams'):
        return None
    src = os.path.abspath(os.fspath(src))
    folder, base = os.path.split(src)
    stem = os.path.splitext(base)[0].lower()
    try:
        if not os.path.isfile(src):
            return None
        names = os.listdir(folder)
        if any(os.path.splitext(n)[1].lower() in ('.vce', '.cfg') and os.path.splitext(n)[0].lower() != stem
               for n in names):
            return None
        from .. import cfb
        if cfb.CompoundFile.open(src).streams() != voice.streams():
            return None
        cfg = os.path.splitext(src)[0] + '.cfg'
        have = cfb.CompoundFile.open(cfg).streams() if os.path.isfile(cfg) else None
        if have != voice.cfg_streams():
            return None
    except (OSError, ValueError, VoiceForgeError) as e:
        log.debug('cannot compare %s with its source file: %s', getattr(voice, 'name', 'voice'), e)
        return None
    form = paths.ansi_form(folder)
    return os.path.join(form, base) if form else None


def _engine_args(engine_dll: Optional[PathLike], voice_dir: Optional[PathLike],
                 voice_file: Optional[PathLike], isolated: bool) -> list[str]:
    a: list[str] = []
    if voice_file is not None:
        vf = os.path.abspath(os.fspath(voice_file))
        if not os.path.isfile(vf):
            raise EngineError('voice file not found: %s' % vf)
        a += ['--voice-file', os.path.join(_ansi_dir(os.path.dirname(vf)), os.path.basename(vf))]
    if voice_dir is not None:
        vd = os.path.abspath(os.fspath(voice_dir))
        if not os.path.isdir(vd):
            raise EngineError('voice folder not found: %s' % vd)
        a += ['--voice-dir', _ansi_dir(vd)]
    if engine_dll is None and (voice_file is not None or voice_dir is not None):
        engine_dll = paths.msttssyn_dll()
        if engine_dll is None:
            raise EngineError('no msttssyn.dll: the Microsoft engine is neither registered nor in the '
                              'unpacked pack (run `voiceforge unpack`)')
    if engine_dll is not None:
        a += ['--engine-dll', os.path.abspath(os.fspath(engine_dll))]
    if isolated:
        if engine_dll is None:
            raise ValueError('isolated=True needs engine_dll, voice_file or voice_dir')
        a.append('--isolated')
    return a


# =============================================================================================
# modes
# =============================================================================================
def _normalise_mode(m: dict, **extra: Any) -> dict:
    m = dict(m)
    m['name'] = m.get('szModeName', '')
    m['guid'] = (m.get('gModeID') or '').upper()
    m['engine'] = _ENGINE_KIND.get((m.get('gEngineID') or '').upper(), 'other')
    m.update(extra)
    return m


def list_modes(engine_dll: Optional[PathLike] = None, voice_dir: Optional[PathLike] = None,
               voice_file: Optional[PathLike] = None, isolated: bool = False, timeout: float = 120.0) -> list[dict]:
    """TTS modes (``TTSMODEINFOW`` as dicts, plus ``name``, ``guid``, ``engine`` =
    'microsoft' | 'truvoice' | 'tts3000' | 'other').

    Without arguments: every mode the SAPI 4 enumerator lists (all installed engines). When the
    SAPI 4 runtime is not installed, the Microsoft modes of the unpacked pack instead (each with
    ``voice_dir`` and ``engine_dll`` keys that :func:`render` accepts)."""
    if engine_dll is None and voice_dir is None and voice_file is None and not runtime_installed():
        return _offline_modes()
    rc, out, err = _run(['list', '--json'] + _engine_args(engine_dll, voice_dir, voice_file, isolated), timeout)
    if rc != 0:
        raise _fail('list', rc, out, err)
    try:
        modes = json.loads(out)['modes']
    except (ValueError, KeyError) as e:
        raise EngineError('sapi4render list printed no JSON: %s' % out[:300]) from e
    return [_normalise_mode(m) for m in modes]


def _offline_modes() -> list[dict]:
    """Modes of the pack's three extracted MS installer folders (no SAPI 4 runtime needed)."""
    out: list[dict] = []
    for key, d in sorted(paths.stock_ms_voice_dirs().items()):
        if d not in _offline_modes_cache:
            dll = os.path.join(d, 'msttssyn.dll')
            if not os.path.isfile(dll):
                dll = paths.msttssyn_dll()
            _offline_modes_cache[d] = [_normalise_mode(m, voice_dir=d, engine_dll=dll)
                                       for m in list_modes(engine_dll=dll, voice_dir=d)]
        out += _offline_modes_cache[d]
    return out


def _resolve_offline(voice: str) -> tuple[str, str, str]:
    """(engine_dll, voice_dir, mode GUID) for a stock voice/variant name or GUID from the pack."""
    want = voice.strip().lower()
    want = {'female': 'mary', 'male': 'mike'}.get(want, want)
    modes = _offline_modes()
    hits = [m for m in modes if m['guid'].lower() == want or m['guid'].lower() == '{%s}' % want.strip('{}')
            or m['name'].lower() == want]
    if not hits:
        hits = [m for m in modes if want in m['name'].lower()]
    if len(hits) != 1:
        names = ', '.join(sorted(m['name'] for m in (hits or modes)))
        raise EngineError('voice %r %s (SAPI 4 runtime not installed; pack voices: %s)'
                          % (voice, 'is ambiguous' if hits else 'not found', names))
    m = hits[0]
    return m['engine_dll'], m['voice_dir'], m['guid']


def attributes(voice: str, engine_dll: Optional[PathLike] = None, voice_dir: Optional[PathLike] = None,
               voice_file: Optional[PathLike] = None, timeout: float = 60.0) -> dict:
    """``ITTSAttributes`` defaults and the clamped pitch/speed/volume ranges of a mode."""
    work = _scratch()
    try:
        args = (['attrs', '--voice', voice] + _engine_args(engine_dll, voice_dir, voice_file, False)
                + windows_temp_overlay(work))
        rc, out, err = _run(args, timeout)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if rc != 0:
        raise _fail('attrs', rc, out, err)
    return json.loads(out)


def phonemes(voice: str, text: str, timeout: float = 60.0) -> dict:
    """``ITTSCentral::Phoneme`` (text -> IPA and engine phoneme strings). The L&H engines implement
    it; the Microsoft engine returns E_NOTIMPL (use ``render(..., dump_segments=True)`` there)."""
    work = _scratch()
    try:
        rc, out, err = _run(['phonemes', '--voice', voice, '--text', text] + windows_temp_overlay(work), timeout)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if rc != 0:
        raise _fail('phonemes', rc, out, err)
    return json.loads(out)


# =============================================================================================
# rendering
# =============================================================================================
def _attr_arg(v: Number, volume: bool = False) -> str:
    """int/str: absolute engine units (str may be 'xF'); float: factor of the engine default.

    A volume factor is applied to both 16-bit channel words (0xFFFF = full scale)."""
    if isinstance(v, bool):
        raise ValueError('bad attribute value %r' % (v,))
    if isinstance(v, float):
        if volume:
            w = max(0, min(0xFFFF, int(round(0xFFFF * v))))
            return str(w | (w << 16))
        return 'x%r' % v
    return str(v)


def _warn_lh_overlay_mismatch(clsid: str, dll: PathLike) -> None:
    """Log a warning when an ``lh_voice_dll`` overlay maps a voice CLSID to a voice DLL of another
    language or gender (the render then 'works' but the front end drives foreign units: garbled)."""
    try:
        from .. import install
        why = install.lh_identity_mismatch(dll, clsid)
    except Exception as e:                       # an unknown CLSID or unreadable DLL: nothing to compare
        log.debug('no identity check for %s=%s: %s', clsid, dll, e)
        return
    if why:
        log.warning('lh_voice_dll overlay: %s', why)


def render(text: str, out_wav: Optional[PathLike] = None, voice: Optional[str] = None,
           voice_file: Optional[PathLike] = None, voice_dir: Optional[PathLike] = None,
           engine_dll: Optional[PathLike] = None, pitch: Optional[Number] = None,
           speed: Optional[Number] = None, volume: Optional[Number] = None, tags: bool = True,
           events: Union[bool, PathLike] = False, dump_segments: Union[bool, PathLike] = False,
           charset: str = 'text', sink: str = 'custom', isolated: bool = False,
           lh_voice_dll: Optional[dict] = None, timeout: float = 120.0) -> RenderResult:
    """Render ``text`` with an original engine.

    * ``voice``: mode name (exact, or unique case-insensitive substring) or ``{GUID}``; default
      'Sam', or the mode of ``voice_file``. With ``voice_file``/``voice_dir`` it selects among the
      modes of that folder (e.g. a CFG variant).
    * ``pitch``/``speed``/``volume``: int (or str) = absolute engine units (Hz, words/min,
      0xRRRRLLLL), float = factor of the voice's default, str 'x1.2' = factor too.
    * ``tags``: send the text as SAPI 4 tagged text (``\\Pit=\\ \\Spd=\\ \\Pau=\\ \\Mrk=\\ ...``).
    * ``events``: True (parse into ``result.events``) or a path to keep the sidecar JSON.
    * ``dump_segments``: True or a path; Microsoft engine only (see :class:`SegmentDump`).
    * ``charset``: 'text', 'ipa' (IPA phonetic input, Microsoft engine only; notes/sapi4-oracle.md
      §6.1 lists the accepted symbols) or 'engine' (rejected by the Microsoft engine, 0x80040208).
    * ``isolated``: behave as if SAPI 4 were not installed (engine_dll/voice_file modes only).
    * ``lh_voice_dll``: ``{voice CLSID: dll path}`` makes an L&H TTS3000 voice load another voice
      DLL (read-only registry overlay), e.g. a modified ``Engvm160.dll``.
    * ``timeout``: seconds for the render to complete.

    Raises :class:`voiceforge.errors.EngineError` with sapi4render's message on any failure."""
    if not isinstance(text, str) or not text:
        raise ValueError('render() needs a non-empty text')
    if charset not in ('text', 'ipa', 'engine'):
        raise ValueError('charset must be text, ipa or engine')
    if sink not in ('custom', 'file', 'proxy'):
        raise ValueError('sink must be custom, file or proxy')
    if (voice_file is None and voice_dir is None and engine_dll is None and not runtime_installed()):
        engine_dll, voice_dir, voice = _resolve_offline(voice or 'Sam')
        log.info('SAPI 4 runtime not installed: using %s from %s', voice, voice_dir)
    if voice is None and voice_file is None:
        if voice_dir is not None:
            raise ValueError('voice_dir needs voice= (a mode name or GUID in that folder)')
        voice = 'Sam'
    work = _scratch()
    try:
        wav = os.path.abspath(os.fspath(out_wav)) if out_wav is not None else os.path.join(work, 'out.wav')
        args = ['render', '--out', wav, '--timeout', '%g' % timeout, '--sink', sink, '--charset', charset]
        tf = os.path.join(work, 'text.txt')
        with open(tf, 'w', encoding='utf-8', newline='') as f:
            f.write(text)
        args += ['--text-file', tf]
        if voice is not None:
            args += ['--voice', voice]
        for name, v, isvol in (('--pitch', pitch, False), ('--speed', speed, False), ('--volume', volume, True)):
            if v is not None:
                args += [name, _attr_arg(v, isvol)]
        if not tags:
            args.append('--no-tags')
        ev_path = None
        if events:
            ev_path = os.path.join(work, 'events.json') if events is True else os.path.abspath(os.fspath(events))
            args += ['--events', ev_path]
        seg_path = None
        if dump_segments:
            seg_path = os.path.join(work, 'segs.json') if dump_segments is True else os.path.abspath(os.fspath(dump_segments))
            args += ['--dump-segments', seg_path]
        for clsid, dll in (lh_voice_dll or {}).items():
            _warn_lh_overlay_mismatch(clsid, dll)
            args += ['--lh-voice-dll', '%s=%s' % (clsid, os.path.abspath(os.fspath(dll)))]
        args += _engine_args(engine_dll, voice_dir, voice_file, isolated)
        args += windows_temp_overlay(work)           # TTS3000's ~LHSAPI.DCT: never in C:\Windows\Temp
        rc, out, err = _run(args, timeout + 60.0)
        summary: dict = {}
        lines = out.strip().splitlines()
        if lines:
            try:
                summary = json.loads(lines[-1])
            except ValueError:
                summary = {}
        if rc != 0 or not summary:
            raise _fail('render', rc, out, err)
        rate, pcm = read_wav(wav)
        ev = load_events(ev_path) if ev_path else None
        sd = load_segment_dump(seg_path) if seg_path else None
        if sd is not None and not sd.consistent:
            log.warning('segment dump does not add up to the PCM length (%s)', seg_path)
        return RenderResult(pcm=pcm, rate=rate, events=ev, segments=sd, summary=summary,
                            wav_path=wav if out_wav is not None else None, stderr=err)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def render_voice_file(voice: Any, text: str, variant: Optional[str] = None, **kw: Any) -> RenderResult:
    """Render ``text`` with a voice that is not installed.

    ``voice`` is a ``.vce`` path or an in-memory :class:`voiceforge.ms.voice.MSVoice` (anything
    with ``save(vce_path, cfg_path=True)``). An in-memory voice is saved to a private temporary
    folder (with its ``.cfg`` when it has variants), rendered there and the folder is deleted.
    ``variant`` selects a CFG variant by name or GUID; other keywords go to :func:`render`.

    The engine opens voice folders through the ANSI API, so the temporary folder is taken from
    :func:`voiceforge.paths.ansi_scratch_root` (the work folder, else the temp folder, as is or in
    8.3 form). When neither has such a path, a voice that is unchanged from the file it was loaded
    from (for example a stock voice) is rendered from that file; anything else raises
    :class:`EngineError` with the advice to set VOICEFORGE_WORK."""
    if isinstance(voice, (str, os.PathLike)):
        return render(text, voice=variant, voice_file=voice, **kw)
    if not hasattr(voice, 'save'):
        raise TypeError('render_voice_file needs a .vce path or an MSVoice, not %r' % type(voice).__name__)
    work = _voice_scratch()
    if work is None:
        src = _unchanged_source(voice)
        if src:
            log.info('no ANSI work folder: rendering %s straight from %s', getattr(voice, 'name', 'the voice'), src)
            return render(text, voice=variant, voice_file=src, **kw)
        try:
            wd = paths.work_dir()
        except OSError:
            wd = os.environ.get('VOICEFORGE_WORK', 'the work folder')
        raise EngineError('the original engine cannot load this voice: the work folder %s (and the temp folder) '
                          'has characters that the Windows ANSI code page (%s) cannot show and no short 8.3 name. '
                          'Set VOICEFORGE_WORK to a folder whose path has only such characters (for example '
                          'C:\\VoiceForgeWork).' % (wd, paths.ansi_codepage()))
    # MSVoice.save() records where it wrote (source_path, removed_paths); the staged copy is deleted
    # below, so the voice keeps pointing at its own file
    kept = {a: getattr(voice, a) for a in ('source_path', 'removed_paths') if hasattr(voice, a)}
    try:
        vce = os.path.join(work, 'voice.vce')
        try:
            voice.save(vce, cfg_path=True)
        finally:
            for a, val in kept.items():
                setattr(voice, a, val)
        return render(text, voice=variant, voice_file=vce, **kw)
    finally:
        shutil.rmtree(work, ignore_errors=True)


# =============================================================================================
# reading sapi4render outputs
# =============================================================================================
def read_wav(path: PathLike) -> tuple[int, np.ndarray]:
    """(rate, int16 mono samples) of a WAV written by sapi4render (8- or 16-bit PCM)."""
    try:
        with wave.open(os.fspath(path), 'rb') as w:
            rate, ch, sw, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
            raw = w.readframes(n)
    except (OSError, wave.Error, EOFError) as e:
        raise EngineError('cannot read render output %s: %s' % (path, e)) from e
    if sw == 2:
        a = np.frombuffer(raw, dtype='<i2').astype(np.int16)
    elif sw == 1:
        a = ((np.frombuffer(raw, dtype=np.uint8).astype(np.int16) - 128) * 256).astype(np.int16)
    else:
        raise EngineError('%s: unsupported sample width %d' % (path, sw))
    if ch > 1:
        a = a.reshape(-1, ch)[:, 0].copy()
    return rate, a


def load_events(path: PathLike) -> dict:
    """The ``--events`` sidecar (UTF-8 JSON): mode, attributes, wave format and the event list."""
    with open(os.fspath(path), 'rb') as f:
        return json.loads(f.read().decode('utf-8'))


def _floats(raw: bytes, off: int, n: int) -> list[float]:
    return [float(v) for v in struct.unpack_from('<%df' % n, raw, off)]


def _segment_from_json(s: dict) -> EngineSegment:
    raw = bytes.fromhex(s['raw'])
    if len(raw) != 0x50:
        raise EngineError('segment %s: raw record is %d bytes, expected 80' % (s.get('i'), len(raw)))
    n = max(0, min(5, struct.unpack_from('<i', raw, 0x18)[0]))
    return EngineSegment(
        name=raw[:16].split(b'\0', 1)[0].decode('mbcs' if os.name == 'nt' else 'latin-1', 'replace'),
        unit=struct.unpack_from('<h', raw, 0x10)[0], dur=float(struct.unpack_from('<f', raw, 0x14)[0]),
        t=_floats(raw, 0x1c, n), f0=list(struct.unpack_from('<%dh' % n, raw, 0x30)), amp=_floats(raw, 0x3c, n),
        offset=int(s['offset']), out_samples=int(s['out_samples']), utt=int(s.get('utt', -1)),
        word=int(s.get('word', -1)), pos=int(s.get('pos', -1)), rec=s.get('rec'), raw=raw)


def parse_segment_dump(d: dict) -> SegmentDump:
    """A :class:`SegmentDump` from the parsed JSON of ``--dump-segments``."""
    if d.get('format') != 'voiceforge.segments/1':
        raise EngineError('not a voiceforge.segments/1 dump (format=%r)' % d.get('format'))
    if not d.get('instrumented', False):
        raise EngineError('segment dump is empty: %s' % (d.get('error') or 'engine not instrumented'))
    return SegmentDump(segments=[_segment_from_json(s) for s in d.get('segments', [])],
                       utterances=[u.get('records', []) for u in d.get('utterances', [])],
                       cfg_events=[CfgEvent(int(e['before_segment']), int(e['index'])) for e in d.get('cfg_events', [])],
                       sample_rate=int(d.get('sample_rate', 22050)), consistent=bool(d.get('consistent')),
                       mode=d.get('mode', {}), text=d.get('text', ''), raw=d)


def load_segment_dump(path: PathLike) -> SegmentDump:
    with open(os.fspath(path), 'rb') as f:
        return parse_segment_dump(json.loads(f.read().decode('utf-8')))


def _wave_fmt(ev: dict) -> tuple[int, int, int]:
    fmt = (ev.get('wave') or {}).get('format') or {}
    blk = fmt.get('nBlockAlign') or 2
    rate = fmt.get('nSamplesPerSec') or 22050
    total = ((ev.get('wave') or {}).get('data_bytes') or 0) // blk
    return blk, rate, total


def _visual_spans(ev: dict) -> list[dict]:
    blk, rate, total = _wave_fmt(ev)
    vis = sorted((e for e in ev.get('events', []) if e.get('type') == 'Visual'),
                 key=lambda e: (e.get('stream_pos', 0), e.get('seq', 0)))
    out = []
    for i, e in enumerate(vis):
        start = e.get('stream_pos', 0) // blk
        end = vis[i + 1].get('stream_pos', 0) // blk if i + 1 < len(vis) else total
        out.append({'start': start, 'end': max(start, end), 'ipa': (e.get('ipa') or {}).get('ch', ''),
                    'engine_char': (e.get('engine') or {}).get('ch', ''), 'mouth': e.get('mouth')})
    return out


def phone_timings(result: RenderResult) -> list[dict]:
    """Phone spans of a render: ``[{name, start, end, start_s, end_s, dur_s, ...}]`` (samples).

    With a segment dump (Microsoft engine): one entry per synthesis segment, ``name`` = PhoneFile
    phone ('HH', 'EH0', 'SIL', ...), plus ``unit``, ``utt``, ``word`` and, when events were
    recorded, the matching ``Visual`` notification's ``ipa``, ``engine_char`` and ``mouth``
    (the engine places one bookmark per segment, so the positions coincide exactly).
    Without a dump: one entry per ``Visual`` event, ``name`` = the engine's phoneme character
    (TruVoice reports them at synthesis-chunk granularity, notes/sapi4-oracle.md §5)."""
    rate = result.rate or 22050
    vis = _visual_spans(result.events) if result.events else []
    out = []
    if result.segments is not None:
        by_start = {}
        for v in vis:
            by_start.setdefault(v['start'], v)
        for s in result.segments.segments:
            e = {'name': s.name, 'unit': s.unit, 'start': s.offset, 'end': s.end, 'utt': s.utt, 'word': s.word}
            v = by_start.get(s.offset)
            if v is not None:
                e.update(ipa=v['ipa'], engine_char=v['engine_char'], mouth=v['mouth'])
            out.append(e)
    else:
        for v in vis:
            out.append(dict(v, name=v['engine_char']))
    for e in out:
        e['start_s'] = e['start'] / rate
        e['end_s'] = e['end'] / rate
        e['dur_s'] = (e['end'] - e['start']) / rate
    return out


def word_timings(result: RenderResult) -> list[dict]:
    """``WordPosition`` events: ``[{word, char_offset, sample, time_s}]`` (needs ``events=True``)."""
    if not result.events:
        return []
    blk, rate, _ = _wave_fmt(result.events)
    return [{'word': e.get('word', ''), 'char_offset': e.get('char_offset'),
             'sample': e.get('stream_pos', 0) // blk, 'time_s': e.get('stream_pos', 0) / blk / rate}
            for e in result.events.get('events', []) if e.get('type') == 'WordPosition']


def bookmarks(result: RenderResult) -> list[dict]:
    """``\\Mrk=n\\`` bookmarks: ``[{mark, sample}]`` (needs ``events=True``)."""
    if not result.events:
        return []
    blk, _, _ = _wave_fmt(result.events)
    return [{'mark': e['mark'], 'sample': e.get('stream_pos', 0) // blk}
            for e in result.events.get('events', []) if e.get('type') == 'BookMark' and e.get('src') == 'buf']


def speech_dll_loaded(result: RenderResult) -> Optional[bool]:
    """Whether the SAPI 4 runtime (speech.dll) ended up in the rendering process."""
    v = result.summary.get('speech_dll_loaded')
    return None if v is None else bool(v)
