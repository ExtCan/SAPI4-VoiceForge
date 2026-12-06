r"""Drive an original (or patched / rebuilt) L&H TTS3000 voice DLL through ``tools/vfharness/vfharness.exe``.

The harness is a 32-bit console program that loads a voice DLL (``<Lang>vm160.dll``), fetches its vf* exports
by ordinal like ttsmgr32.dll does, and runs ``vfOpen -> vfSetSpkr -> vfTuneSpkr -> [vfSetVol/vfSetSil/
effects] -> vfP2Tic -> vfGenPcm`` on a phone string (the voice alphabet, e.g. ``#'mama#``).  No registry, no
SAPI, no TTS manager; registry writes from the loaded DLLs are refused by an IAT guard.  It is the exact
renderer for :mod:`voiceforge.lh`: a rebuilt DLL is accepted when it renders bit-identically to the original.

Phone strings are bytes in the voice's alphabet (``str`` is encoded as latin-1, so only U+0000..U+00FF are
allowed).  ``'`` / ``"`` are stress marks, ``#`` a pause, a space a word boundary; see
``docs/formats/lh-truvoice.md`` section 2.1.  At most :data:`MAX_PHONES` phones per job (the voices keep
0x500-entry arrays; longer input overruns them).  Bytes outside the voice's alphabet are rejected before the
DLL sees them (:func:`check_phones`): several of them crash the original code.  A crash that still happens
is caught by the harness and raised as :class:`~voiceforge.errors.EngineError`.

DLL paths may contain any character: the harness reads its jobs as UTF-8 and opens files with the wide
Windows APIs.

TEXT input needs the language front end (TTS manager, language core, G2P, text pre-processing).  Two routes:

* **direct** (:func:`render_text_direct`, the default of :func:`render_text`): ``tools/lhtext`` loads the TTS
  manager ``ttsmgr32.dll`` of the pack's *extracted* language folder and drives its own API exactly like the SAPI
  wrapper LHSAPI30 does, with a virtual registry file (:mod:`voiceforge.lh.runtime`) in place of the registry.
  No SAPI, no installed TTS3000, no registry access for the L&H keys; the PCM is bit-identical to the installed
  engine's SAPI output (``docs/formats/lh-truvoice.md`` section 13).  It also reports the exact input the core
  hands to the voice (:attr:`TextResult.p2tic`: phones, annotation tracks, durations).
* **sapi** (fallback): ``sapi4render render --lh-voice-dll {CLSID}=DLL`` makes the INSTALLED TTS3000 engine load
  an arbitrary voice DLL for one registered voice CLSID through a read-only registry overlay.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import wave
from dataclasses import dataclass, field

import numpy as np

from .. import paths
from ..errors import EngineError

log = logging.getLogger('voiceforge.engines.lhharness')

RATE = 11025
#: longest voice-DLL path the TTS3000 manager accepts (80-byte buffer); longer ones make the voice vanish
MAX_VOICE_PATH = 79
#: longest phone string (and annotation track) per job; mirrors MAX_INPUT_PHONES of vfharness.c.  The
#: voices' phone arrays hold 0x500 entries and vfP2Tic's normalised string can be twice as long as the input
#: (Ged: 600 bytes -> 1198 entries); plain strings from ~1274 phones on crash 14 of the 18 voices, and the
#: Korean voices corrupt their heap beyond ~320 words / pause groups (650 bytes of "a a a ...").
MAX_PHONES = 512
#: bytes every voice accepts besides its phone codes: printable ASCII and space (prosody marks such as
#: ``' " # . -``, length marks such as ``:``; symbols a voice does not know are ignored).  Measured with
#: ``#ma?ma#`` on all 18 voices: every byte that crashes, hangs or corrupts the heap is a control byte or
#: >= 0x80 outside the voice's phone map.
SYMBOL_BYTES = frozenset(range(0x20, 0x7f))

_EXCEPTIONS = {0xC0000005: 'access violation', 0xC0000094: 'integer division by zero',
               0xC00000FD: 'stack overflow', 0xC000001D: 'illegal instruction', 0xC0000096: 'privileged instruction',
               0xC0000409: 'stack buffer overrun', 0xC0000374: 'heap corruption'}


@dataclass
class HarnessResult:
    """Outcome of one harness job.  ``pcm`` is int16 at ``rate`` Hz.  With ``dump=True``: ``segments``
    holds the unit chosen for each phone {'id', 'nframes', 'phone'}, ``timing`` the frame-timing groups
    (end frame, samples per frame), ``pitch_targets`` (p, d samples, x) in pitch-table index units and
    ``spk_pitch_ofs`` the preset's pitch offset.  The dump layout is detected per voice (``raw['dump_layout']``
    'debug' / 'shifted-4'); the Japanese voices report 'unknown' and leave these fields empty."""
    pcm: np.ndarray
    rate: int
    total_tics: int | None
    phones: list[tuple[int, int]]                 # (phone byte, duration in tics) after normalisation
    module_base: int
    preferred_base: int
    relocated: bool
    code_info: str | None
    segments: list[dict] = field(default_factory=list)
    timing: list[tuple[int, int]] = field(default_factory=list)
    pitch_targets: list[tuple[int, int, int]] = field(default_factory=list)
    spk_pitch_ofs: int | None = None
    raw: dict = field(default_factory=dict)

    @property
    def pcm_hash(self) -> str:
        return self.raw.get('pcm_fnv1a', '')


def harness_exe(build: bool = True) -> str | None:
    """Path of vfharness.exe (built from tools/vfharness/build.cmd when missing and MSVC is present).
    ``VOICEFORGE_VFHARNESS`` may name another build of the harness (development / testing)."""
    env = os.environ.get('VOICEFORGE_VFHARNESS')
    if env and os.path.isfile(env):
        return env
    return paths.tool_exe('vfharness', build=build)


def available() -> bool:
    return harness_exe() is not None


def phone_bytes(phones: bytes | str) -> bytes:
    """``phones`` as the bytes the voice receives (a ``str`` is encoded as latin-1)."""
    if isinstance(phones, str):
        try:
            return phones.encode('latin1')
        except UnicodeEncodeError as e:
            ch = phones[e.start]
            raise EngineError('phone strings are bytes of the voice alphabet: %r (U+%04X) at position %d is not a '
                              'byte; use the voice\'s own symbols (\\xHH for bytes 0x80-0xFF)'
                              % (ch, ord(ch), e.start)) from None
    return bytes(phones)


def escape_phones(phones: bytes | str) -> str:
    r"""Harness argument encoding: printable ASCII verbatim, ``\\`` for a backslash, ``\xHH`` for the rest
    (also TAB / CR / LF, so the result is safe in a batch line)."""
    b = phone_bytes(phones)
    out = []
    for c in b:
        if c == 0x5c:
            out.append('\\\\')
        elif 0x20 <= c < 0x7f:
            out.append(chr(c))
        else:
            out.append('\\x%02x' % c)
    return ''.join(out)


_ALPHABETS: dict = {}


def voice_alphabet(dll) -> frozenset | None:
    """Bytes the voice DLL accepts in a phone string: its phone codes (the byte -> phone-class map of
    :class:`voiceforge.lh.VoiceFont`) plus :data:`SYMBOL_BYTES`.  None when the map is not located (then
    only the length is checked; the harness still catches a crash).  Cached per file (path, size, mtime)."""
    p = os.path.abspath(os.fspath(dll))
    try:
        st = os.stat(p)
    except OSError:
        return None
    key = (os.path.normcase(p), st.st_size, st.st_mtime_ns)
    if key not in _ALPHABETS:
        alpha = None
        try:
            from ..lh.voicefont import VoiceFont
            cls = VoiceFont.load(p)._class_of_byte
            if cls:
                alpha = frozenset(c for c in range(256) if cls[c]) | SYMBOL_BYTES
        except Exception as e:                        # an unparsable DLL: let the harness report it
            log.debug('no phone alphabet for %s: %s', p, e)
        if len(_ALPHABETS) > 64:
            _ALPHABETS.clear()
        _ALPHABETS[key] = alpha
    return _ALPHABETS[key]


def check_phones(dll, phones: bytes | str, what: str = 'phone string') -> bytes:
    """Validate a phone string for ``dll`` before it is rendered: at most :data:`MAX_PHONES` bytes, and
    only bytes of the voice's alphabet (:func:`voice_alphabet`); some foreign bytes crash the original
    code.  Returns the bytes; raises :class:`EngineError` naming the offending bytes."""
    b = phone_bytes(phones)
    if len(b) > MAX_PHONES:
        raise EngineError('%s has %d phones; the voice DLL accepts at most %d per utterance (split the input)'
                          % (what, len(b), MAX_PHONES))
    alpha = voice_alphabet(dll)
    if alpha is not None:
        bad = sorted({c for c in b if c not in alpha})
        if bad:
            shown = ', '.join('0x%02x %r' % (c, chr(c)) for c in bad[:8]) + (' ...' if len(bad) > 8 else '')
            raise EngineError('%s contains %d byte value(s) outside the phone alphabet of %s: %s'
                              % (what, len(bad), os.path.basename(os.fspath(dll)), shown))
    return b


def _job_args(dll, phones, speaker=1, rate=5, pitch=5, volume=None, silence=None, effect=None, loud=None,
              a1=None, a3=None, a4=None, a5=None, a6=None, a7=None, fill=(0x7e, 0x7e, 0x7e), synth_range=None,
              max_samples=None,
              dump=False, reserve_base=False, keep=False, pcm_path=None) -> list[str]:
    a = ['render', os.path.abspath(os.fspath(dll)), '--phones', escape_phones(phones),
         '--spk', str(int(speaker)), '--tune', '%d,%d' % (int(rate), int(pitch))]
    for flag, v in (('--a1', a1), ('--a3', a3), ('--a4', a4), ('--a5', a5), ('--a6', a6), ('--a7', a7)):
        if v is not None:
            if len(phone_bytes(v)) > MAX_PHONES:
                raise EngineError('annotation track %s is longer than %d entries' % (flag[2:], MAX_PHONES))
            a += [flag, escape_phones(v)]
    fill = tuple(int(x) & 0xff for x in fill)
    if len(fill) not in (3, 5):
        raise EngineError('fill needs 3 (a3, a4, a5) or 5 (a3..a7) bytes')
    if fill != (0x7e, 0x7e, 0x7e):
        a += ['--fill', ','.join('%x' % x for x in fill)]
    for flag, v in (('--vol', volume), ('--sil', silence), ('--effect', effect), ('--loud', loud),
                    ('--max-samples', max_samples)):
        if v is not None:
            a += [flag, str(int(v))]
    if synth_range is not None:
        a += ['--range', '%d,%d' % tuple(synth_range)]
    if dump:
        a.append('--dump')
    if reserve_base:
        a.append('--reserve-base')
    if keep:
        a.append('--keep')
    if pcm_path:
        a += ['--pcm', pcm_path]
    for x in a:
        if '\t' in x or '\n' in x or '\r' in x:
            raise EngineError('harness argument %r contains a TAB or line break' % x)
    return a


def _result(row: dict, pcm_path: str | None, synth_range=None) -> HarnessResult:
    if not row.get('ok'):
        raise EngineError('vfharness: %s (%s)' % (row.get('error', 'failed'), row.get('dll')))
    if row.get('cmd', 'render') == 'render':
        rc = row.get('p2tic_rc')
        if rc not in (None, 0):
            raise EngineError('vfharness: vfP2Tic rejected the phone string (rc %s, %d phone byte(s)): the voice '
                              'found nothing to speak in it (%s)' % (rc, row.get('nphones_in', 0), row.get('dll')))
    pcm = np.zeros(0, np.int16)
    if pcm_path and os.path.isfile(pcm_path):
        pcm = np.fromfile(pcm_path, '<i2').astype(np.int16)
    if row.get('cmd', 'render') == 'render' and not len(pcm) and synth_range is None:
        raise EngineError('vfharness: the voice produced no audio (vfGenPcm rc %s) (%s)'
                          % (row.get('genpcm_rc'), row.get('dll')))
    d = row.get('dump') or {}
    return HarnessResult(
        pcm=pcm, rate=int(row.get('rate', RATE)), total_tics=row.get('total_tics'),
        phones=[tuple(p) for p in row.get('phones', [])], module_base=int(row.get('module_base', '0'), 16),
        preferred_base=int(row.get('preferred_base', '0'), 16), relocated=bool(row.get('relocated')),
        code_info=row.get('code_info'),
        segments=[dict(id=s[0], nframes=s[1], phone=s[2]) for s in d.get('segs', [])],
        timing=[tuple(t) for t in d.get('timing', [])], pitch_targets=[tuple(p) for p in d.get('pitch', [])],
        spk_pitch_ofs=d.get('spk_pitch_ofs'), raw=row)


def _exit_meaning(rc: int) -> str:
    u = rc & 0xffffffff
    if u in _EXCEPTIONS or u >= 0xC0000000:
        return 'the voice DLL crashed the harness on this input: exception 0x%08x (%s)' % (
            u, _EXCEPTIONS.get(u, 'unknown exception'))
    return 'exit %d' % rc


def _run(args: list[str], timeout: float, stdin: str | None = None) -> list[dict]:
    """Run the harness and parse its JSON lines.  ``stdin`` (a batch) is passed as a UTF-8 job FILE: a
    subprocess whose stdin pipe is full blocks the writer before the timeout starts (a voice stuck in an
    endless loop on the first job then hung the caller forever)."""
    exe = harness_exe()
    if not exe:
        raise EngineError('vfharness.exe is not available (Windows + MSVC x86 needed to build tools/vfharness)')
    if stdin is not None:
        with tempfile.TemporaryDirectory(prefix='vfj_') as tmp:
            job = os.path.join(tmp, 'jobs.txt')
            with open(job, 'w', encoding='utf-8', newline='') as f:
                f.write(stdin)
            return _run([job if a == '-' else a for a in args], timeout)
    try:
        r = subprocess.run([exe] + args, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise EngineError('vfharness timed out after %g s: the voice DLL is probably stuck in an endless loop on '
                          'this input (e.g. an extreme pitch setting)' % timeout) from e
    except (OSError, subprocess.SubprocessError) as e:
        raise EngineError('vfharness failed to run: %s' % e) from e
    out = r.stdout.decode('utf-8', 'replace')
    err = r.stderr.decode('utf-8', 'replace')
    rows = []
    for line in out.splitlines():
        line = line.strip()
        if line.startswith('{'):
            try:
                rows.append(json.loads(line))
            except ValueError as e:
                raise EngineError('vfharness printed invalid JSON: %r' % line[:200]) from e
    if not rows:
        raise EngineError('vfharness produced no result (%s): %s' % (_exit_meaning(r.returncode), (err or out)[-500:]))
    if r.returncode and (r.returncode & 0xffffffff) >= 0xC0000000:
        rows.append({'ok': False, 'error': _exit_meaning(r.returncode), 'dll': None})
    return rows


def render_phones(dll, phones: bytes | str, *, speaker: int = 1, rate: int = 5, pitch: int = 5,
                  volume: int | None = None, silence: int | None = None, effect: int | None = None,
                  loud: int | None = None, a1=None, a3=None, a4=None, a5=None, a6=None, a7=None,
                  fill=(0x7e, 0x7e, 0x7e),
                  synth_range: tuple[int, int] | None = None, max_samples: int | None = None, dump: bool = False,
                  reserve_base: bool = False, timeout: float = 60, check: bool = True) -> HarnessResult:
    """Render a phone string with the voice DLL ``dll``.

    ``speaker`` = vfSetSpkr preset 1..9; ``rate`` / ``pitch`` = vfTuneSpkr steps 1..9 (5 = default; one
    pitch step = +8 table indices = 1/6 octave); ``volume`` / ``silence`` 0..9; ``effect`` 0..7 (normal,
    calm, flat, whisper, monotone, robot, excited, wide); ``loud`` 0/1; ``a1``/``a3``/``a4``/``a5`` per-phone
    annotation tracks (``a4`` = intonation labels, e.g. 'A' accent; default '~' unset); ``a6``/``a7`` are read
    by the Japanese voices only (``a7`` = their intonation labels; default blank); ``fill`` = the pad bytes of
    a3..a5 (or a3..a7); ``reserve_base``
    forces the loader to relocate the DLL.  ``check`` validates the phone string first (:func:`check_phones`).

    Raises :class:`EngineError` when the input is invalid, when the voice rejects it (vfP2Tic fails, e.g. a
    string of pauses only), produces no audio, or crashes."""
    results = render_many([dict(dll=dll, phones=phones, speaker=speaker, rate=rate, pitch=pitch, volume=volume,
                                silence=silence, effect=effect, loud=loud, a1=a1, a3=a3, a4=a4, a5=a5, a6=a6, a7=a7,
                                fill=fill,
                                synth_range=synth_range, max_samples=max_samples, dump=dump,
                                reserve_base=reserve_base)], timeout=timeout, check=check)
    return results[0]


def render_many(jobs: list[dict], timeout: float = 300, check: bool = True) -> list[HarnessResult]:
    """Run several render jobs (dicts of :func:`render_phones` keyword arguments plus ``dll`` and
    ``phones``) in ONE harness process (batch mode).  Every job maps its DLL fresh (the voices keep global
    state such as the noise generator between utterances, so this keeps every job deterministic).  A job
    with ``keep=True`` leaves its DLL loaded: a later job with another DLL of the same preferred base (e.g.
    the rebuild of that voice) is then loaded next to it and relocated.  Raises :class:`EngineError` for the
    first job that fails (see :func:`render_phones`)."""
    with tempfile.TemporaryDirectory(prefix='vfh_') as tmp:
        lines, pcms, ranges = [], [], []
        for i, j in enumerate(jobs):
            j = dict(j)
            j.pop('check', None)
            dll, ph = j.pop('dll'), j.pop('phones')
            if check:
                check_phones(dll, ph, 'phone string of job %d' % i if len(jobs) > 1 else 'phone string')
            pcm_path = os.path.join(tmp, 'job%04d.pcm' % i)
            args = _job_args(dll, ph, pcm_path=pcm_path, **j)
            lines.append('\t'.join(args))
            pcms.append(pcm_path)
            ranges.append(j.get('synth_range'))
        job_file = os.path.join(tmp, 'jobs.txt')
        with open(job_file, 'w', encoding='utf-8', newline='') as f:      # a file, not stdin: see _run()
            f.write('\n'.join(lines) + '\n')
        rows = _run(['batch', job_file], timeout)
        for row, job in zip(rows, jobs):
            if row.get('dll') is None:                   # the row _run() adds when the harness died
                row['dll'] = os.fspath(job['dll'])
        for row, p, rg in zip(rows, pcms, ranges):
            _result(row, p, rg)                          # raises for the first failed job, in order
        if len(rows) != len(jobs):
            bad = next((r for r in rows if not r.get('ok')), None)
            raise EngineError('vfharness returned %d results for %d jobs%s' % (
                len(rows), len(jobs), ': %s' % bad.get('error') if bad else ''))
        return [_result(r, p, rg) for r, p, rg in zip(rows, pcms, ranges)]


def info(dll, reserve_base: bool = False) -> dict:
    """Load the DLL and report code_info, version, native rate code, defaults and the load address."""
    args = ['info', os.path.abspath(os.fspath(dll))] + (['--reserve-base'] if reserve_base else [])
    row = _run(args, 60)[0]
    if not row.get('ok'):
        raise EngineError('vfharness: %s (%s)' % (row.get('error'), os.fspath(dll)))
    return row


def unit_phone_string(names: list[str]) -> bytes:
    r"""Phone string that makes the voice select each named unit once, in a pause context.

    ``'L-R'`` (diphone) -> ``#LR``, ``'L_-_R'`` (boundary diphone) -> ``#L R``, ``'L-R+xyz'`` (polyphone)
    -> ``#LRxyz``; units are separated by ``#`` pauses.  Names use the :mod:`voiceforge.lh.voicefont`
    notation (``\xHH`` for non-printable phone bytes)."""
    def unesc(s: str) -> bytes:
        return s.encode('latin1').decode('unicode_escape').encode('latin1')
    out = bytearray(b'#')
    for nm in names:
        if '_-_' in nm:
            a, b = nm.split('_-_', 1)
            body = unesc(a) + b' ' + unesc(b)
        else:
            a, _, rest = nm.partition('-')
            b, _, ext = rest.partition('+')
            body = unesc(a) + unesc(b) + unesc(ext)
        body = body.strip(b'#')
        if body:
            out += body + b'#'
    return bytes(out)


def render_units(dll, units: list, vf=None, **kw) -> HarnessResult:
    """Render a list of units (segment ids, or names like 'm-a') in pause context with the real DLL.

    Ids are translated to names through ``vf.segment_names`` (``vf`` = :class:`voiceforge.lh.VoiceFont`,
    loaded from ``dll`` when omitted).  Units without a known name are skipped (logged)."""
    names = []
    for u in units:
        if isinstance(u, str):
            names.append(u)
            continue
        if vf is None:
            from ..lh.voicefont import VoiceFont
            vf = VoiceFont.load(dll)
        nm = vf.segment_names.get(int(u))
        if nm:
            names.append(nm[0])
        else:
            log.warning('unit %s has no known name; skipped', u)
    return render_phones(dll, unit_phone_string(names), **kw)


# --------------------------------------------------------------------------------------- text route (SAPI 4)
def _engine_path_ok(path: str) -> bool:
    """Whether the TTS3000 manager can load ``path``: sapi4render serves the ``--lh-voice-dll`` path to the
    engine as UTF-8 bytes and the manager opens them with LoadLibraryA (ANSI), so only an ASCII path means
    the same file to both (measured: a path with 'é' or '€' fails with error 126, and the manager then
    falls back to another voice)."""
    return path.isascii()


def _short_path(path: str) -> str:
    if os.name != 'nt':
        return path
    import ctypes
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetShortPathNameW(path, buf, len(buf))
    return buf.value if 0 < n < len(buf) else path


def _engine_voice_path(dll: str, tmp: str) -> str:
    """A path of ``dll`` the TTS3000 manager can load: at most :data:`MAX_VOICE_PATH` characters and
    ASCII (:func:`_engine_path_ok`).  The DLL's own path (or its 8.3 form) when that qualifies, otherwise a
    copy in ``tmp`` (addressed through the 8.3 form of ``tmp`` when needed)."""
    def fits(p: str) -> bool:
        return len(p) <= MAX_VOICE_PATH and _engine_path_ok(p)
    if fits(dll):
        return dll
    sp = _short_path(dll)
    if sp != dll and fits(sp):
        return sp
    for base in dict.fromkeys((tmp, _short_path(tmp))):
        for name in (os.path.basename(dll), 'voice.dll'):
            cand = os.path.join(base, name)
            if fits(cand):
                shutil.copyfile(dll, os.path.join(tmp, name))
                return cand
    raise EngineError('cannot give the L&H engine a usable path for %s: it needs an ASCII path of at most %d '
                      'characters, and the temporary folder %s does not provide one (set TEMP to a short ASCII '
                      'folder)' % (dll, MAX_VOICE_PATH, tmp))


_LOADLIB_RE = re.compile(r'LoadLibrary(?:Ex)?A\((.*)\) = ([0-9A-Fa-f]+)(?: err=(\d+))?')


def _check_voice_loaded(trace: str, voice_path: str, dll: str, clsid: str) -> None:
    """Make sure the engine really loaded ``voice_path`` (sapi4render --apitrace lines); otherwise the
    TTS3000 manager silently speaks with another installed voice of the language."""
    want = os.path.normcase(os.path.normpath(voice_path))
    seen = [(m.group(2), m.group(3)) for m in _LOADLIB_RE.finditer(trace)
            if os.path.normcase(os.path.normpath(m.group(1).strip())) == want]
    if not seen:
        raise EngineError('the L&H engine never loaded %s for voice %s (is that CLSID an installed TTS3000 voice '
                          'of the DLL\'s language?); nothing was rendered with it' % (dll, clsid))
    if not any(int(h, 16) for h, _ in seen):
        err = next((e for _, e in seen if e), None)
        raise EngineError('the L&H engine could not load %s (LoadLibrary error %s%s); sapi4render would have spoken '
                          'with another installed voice instead' % (
                              dll, err or '?', ', not a valid 32-bit DLL' if err == '193' else ''))


#: a description of each text route, for user messages (see :func:`text_route`)
ROUTE_LABELS = {'direct': 'L&H TTS3000 (pack runtime via tools/lhtext)',
                'sapi': 'L&H TTS3000 via SAPI 4 (installed engine)'}


def text_route(dll=None, clsid: str | None = None, route: str = 'auto') -> str:
    """The route :func:`render_text` takes: 'direct' or 'sapi' (``route`` 'auto' resolved as there).  Callers use
    it to say which engine spoke (:data:`ROUTE_LABELS`)."""
    if route not in ('auto', 'direct', 'sapi'):
        raise EngineError("route must be 'auto', 'direct' or 'sapi'")
    if route == 'auto':
        route = 'direct' if clsid is None and direct_available(dll) else 'sapi'
    return route


def render_text(dll, text: str, clsid: str | None = None, out_wav: str | None = None,
                timeout: float = 120, route: str = 'auto') -> tuple[np.ndarray, int]:
    r"""TEXT -> speech with an arbitrary voice DLL; returns (int16 PCM, rate).

    ``route`` 'direct' = :func:`render_text_direct` (pack runtime, no registry, no installed engine), 'sapi' =
    the installed TTS3000 through SAPI 4 (below), 'auto' (default) = direct when ``tools/lhtext`` and the pack's
    runtime of the DLL's language are available, else sapi.  ``clsid`` forces the sapi route (it names an
    installed voice).  Both routes give the same PCM for the same DLL and text.  :func:`text_route` tells which
    route a call takes."""
    route = text_route(dll, clsid, route)
    if route == 'direct':
        r = render_text_direct(text, dll=dll, out_wav=out_wav, timeout=timeout)
        return r.pcm, r.rate
    return render_text_sapi(dll, text, clsid=clsid, out_wav=out_wav, timeout=timeout)


def render_text_sapi(dll, text: str, clsid: str | None = None, out_wav: str | None = None,
                     timeout: float = 120) -> tuple[np.ndarray, int]:
    r"""TEXT -> speech with an arbitrary voice DLL through the installed L&H TTS3000 SAPI 4 engine.

    ``sapi4render render --lh-voice-dll {CLSID}=DLL --voice {CLSID}`` serves ``DLL`` as the
    ``HKCR\CLSID\{CLSID}\MiscInfo\Name`` of a registered TTS3000 voice through a read-only registry overlay
    (nothing is written).  ``clsid`` defaults to the CLSID in the DLL's own registration block; the language
    pack of that voice must be installed (its core / G2P / text pre-processing do the front end).

    The TTS3000 manager loads the DLL with LoadLibraryA from an 80-byte buffer: a path longer than
    :data:`MAX_VOICE_PATH` (79) characters or with non-ASCII characters is served from a short temporary
    copy.  When the manager cannot load the DLL it silently falls back to another installed voice; this is
    detected (a ``vfharness info`` pre-flight and the loader trace of the render) and raised as
    :class:`EngineError`.  The text goes through a UTF-8 file (no command-line length limit); ``timeout``
    (seconds) grows with the length of the text."""
    exe = paths.tool_exe('sapi4render')
    if not exe:
        raise EngineError('sapi4render.exe is not available')
    if not isinstance(text, str) or not text.strip():
        raise EngineError('render_text needs a non-empty text')
    dll = os.path.abspath(os.fspath(dll))
    if not os.path.isfile(dll):
        raise EngineError('voice DLL not found: %s' % dll)
    if harness_exe(build=False):
        info(dll)                                     # a real LoadLibrary + vfOpen: clear error for a broken DLL
    if clsid is None:
        from ..lh.voicefont import VoiceFont
        clsid = VoiceFont.load(dll).clsid
        if not clsid:
            raise EngineError('no voice CLSID in %s; pass clsid=' % dll)
    timeout = max(float(timeout), 60.0 + len(text) / 100.0)     # measured ~3000 characters/s
    with tempfile.TemporaryDirectory(prefix='vfs_') as tmp:
        wav_path = os.path.abspath(os.fspath(out_wav)) if out_wav else os.path.join(tmp, 'out.wav')
        voice_path = _engine_voice_path(dll, tmp)
        text_path = os.path.join(tmp, 'text.txt')
        with open(text_path, 'w', encoding='utf-8', newline='') as f:
            f.write(text)
        from .sapi4 import windows_temp_overlay       # ~LHSAPI.DCT goes to tmp, not C:\Windows\Temp
        cmd = [exe, 'render', '--lh-voice-dll', '%s=%s' % (clsid, voice_path), '--voice', clsid,
               '--text-file', text_path, '--out', wav_path, '--timeout', '%g' % max(1.0, timeout - 10.0),
               '--apitrace'] + windows_temp_overlay(tmp)
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            raise EngineError('sapi4render timed out after %g s' % timeout) from e
        except (OSError, subprocess.SubprocessError) as e:
            raise EngineError('sapi4render failed to run: %s' % e) from e
        out = r.stdout.decode('utf-8', 'replace')
        err = r.stderr.decode('utf-8', 'replace')
        if r.returncode != 0 or not os.path.isfile(wav_path):
            msg = [m for m in err.splitlines() if m.strip() and not m.startswith('[api ')]
            raise EngineError('sapi4render failed (exit %s): %s' % (r.returncode, ('\n'.join(msg) or out)[-800:]))
        _check_voice_loaded(err, voice_path, dll, clsid)
        with wave.open(wav_path, 'rb') as w:
            rate = w.getframerate()
            pcm = np.frombuffer(w.readframes(w.getnframes()), '<i2').astype(np.int16)
    return pcm, rate


# ------------------------------------------------------------------------------- text route (direct, no SAPI)
#: vfTuneSpkr / TtsSetSpeechMode steps: 1..9, 5 = the voice's default
TUNE_RANGE = (1, 9)


@dataclass
class TextResult:
    """Outcome of :func:`render_text_direct`.  ``pcm`` int16 at ``rate`` (11025) Hz.  ``mode`` = the speech mode
    the manager reports after setting it (volume, speaker, speed, pitch, silence).  ``p2tic`` (with
    ``dump_p2tic=True``) lists every vfP2Tic call the language core made: its input tracks ``a1``..``a5`` (``a2``
    = the phone string, ``a3`` the orthography, ``a4`` intonation labels; latin-1 strings of the voice's bytes),
    and the voice's result ``phones`` / ``dur`` (tics) / ``total_tics``.  ``truncated`` is True when the audio
    stopped at ``max_seconds`` (only with ``allow_truncated=True``)."""
    pcm: np.ndarray
    rate: int
    language: str
    gender: str
    dll: str
    mode: dict = field(default_factory=dict)
    p2tic: list = field(default_factory=list)
    raw: dict = field(default_factory=dict)
    truncated: bool = False


#: default and largest audio length of one :func:`render_text_direct` call (seconds; lhtext's own limits)
MAX_SECONDS = (600, 3600)


def lhtext_exe(build: bool = True) -> str | None:
    """Path of tools/lhtext/lhtext.exe (built with MSVC when missing); ``VOICEFORGE_LHTEXT`` overrides."""
    env = os.environ.get('VOICEFORGE_LHTEXT')
    if env and os.path.isfile(env):
        return env
    return paths.tool_exe('lhtext', build=build)


def direct_available(dll=None, language: str | None = None) -> bool:
    """Whether :func:`render_text_direct` can run: Windows, tools/lhtext, and the pack's runtime of the
    language (of ``dll`` when given)."""
    if os.name != 'nt' or not lhtext_exe(build=False):
        return False
    from ..lh import runtime
    try:
        if language is None and dll is not None:
            from ..lh.voicefont import VoiceFont
            language = VoiceFont.load(dll).lang
        runtime.LanguageRuntime.find(language or 'eng')
    except Exception as e:                       # noqa: BLE001 - any failure means "not available"
        log.debug('direct L&H text route unavailable: %s', e)
        return False
    return True


def _check_step(name: str, v, lo: int, hi: int) -> int:
    from ..errors import ValidationError
    try:
        iv = int(v)
    except (TypeError, ValueError):
        raise ValidationError('%s must be an integer %d..%d, not %r' % (name, lo, hi, v)) from None
    if not lo <= iv <= hi or iv != v:
        raise ValidationError('%s %r outside %d..%d' % (name, v, lo, hi))
    return iv


def render_text_direct(text: str, language: str | None = None, gender: str | None = None, *, dll=None,
                       speaker: int = 1, speed: int = 5, pitch: int = 5, volume: int = 9,
                       silence: int | None = None, dump_p2tic: bool = False, out_wav: str | None = None,
                       timeout: float = 120, folder: str | None = None, preflight: bool = True,
                       max_seconds: int = MAX_SECONDS[0], allow_truncated: bool = False) -> TextResult:
    r"""TEXT -> speech with the original L&H TTS3000 front end and a stock or custom voice DLL, WITHOUT SAPI,
    the registry or an installed TTS3000 (``tools/lhtext`` + :mod:`voiceforge.lh.runtime`).

    ``language`` 'eng', 'ged', 'German', 'de', ... (default: the language of ``dll``); ``gender`` 'male' /
    'female' (default: that of ``dll``, else 'male'); ``dll`` a voice DLL to use instead of the stock voice of
    that gender (e.g. a :meth:`VoiceFont.save` result); ``speaker`` the vfSetSpkr preset 1..9 (SAPI and MS
    Agent always use 1); ``speed`` / ``pitch`` the tune steps 1..9 (5 = default; one pitch step = 2 semitones,
    3 for Japanese; speed step: durations x (13 - speed) / 8); ``volume`` 0..9 (9 = what the SAPI wrapper
    sets); ``silence`` trailing silence 0..9 x 200 ms (default: the voice's 2).  L&H inline commands such as
    ``\x1bI7`` (pitch step 7 from here on) or ``\x1bR3`` (speed step 3) may appear in ``text``.

    ``max_seconds`` (1..3600 whole seconds, default 600) caps the audio.  A text that would speak longer raises
    :class:`EngineError` (split it, or raise ``max_seconds``); with ``allow_truncated=True`` the first
    ``max_seconds`` are returned instead, with a logged warning and ``TextResult.truncated`` set.

    Raises :class:`EngineError` when the runtime or the voice cannot be loaded (also when the manager would
    silently speak with another voice) and :class:`~voiceforge.errors.ValidationError` for bad settings."""
    from ..lh import runtime
    if not isinstance(text, str) or not text.strip():
        raise EngineError('render_text_direct needs a non-empty text')
    exe = lhtext_exe()
    if not exe:
        raise EngineError('lhtext.exe is not available (Windows + MSVC x86 needed to build tools/lhtext)')
    speaker = _check_step('speaker', speaker, 1, 9)
    speed = _check_step('speed', speed, *TUNE_RANGE)
    pitch = _check_step('pitch', pitch, *TUNE_RANGE)
    volume = _check_step('volume', volume, 0, 9)
    if silence is not None:
        silence = _check_step('silence', silence, 0, 9)
    max_seconds = _check_step('max_seconds', max_seconds, 1, MAX_SECONDS[1])
    vf_lang = vf_gender = None
    if dll is not None:
        dll = os.path.abspath(os.fspath(dll))
        if not os.path.isfile(dll):
            raise EngineError('voice DLL not found: %s' % dll)
        from ..lh.voicefont import VoiceFont
        try:
            vf = VoiceFont.load(dll)
        except Exception as e:                   # noqa: BLE001 - reported as an engine error
            raise EngineError('%s is not a usable L&H TTS3000 voice DLL: %s' % (dll, e)) from e
        vf_lang, vf_gender = vf.lang, vf.gender
    li = runtime.language(language or vf_lang or 'eng')
    if vf_lang and vf_lang != li.code:
        raise EngineError('%s is a %s voice; it cannot speak through the %s front end' % (
            os.path.basename(dll), runtime.language(vf_lang).name, li.name))
    gender = (gender or vf_gender or 'male').lower()
    if gender not in ('male', 'female'):
        raise EngineError("gender must be 'male' or 'female'")
    if dll is not None and preflight and harness_exe(build=False):
        info(dll)                                    # a real LoadLibrary + vfOpen: a clear error for a broken DLL
    try:
        text.encode('cp%d' % li.codepage)
    except UnicodeEncodeError as e:
        log.warning('%s text: %r is not in code page %d and is replaced by "?"', li.name, text[e.start:e.end],
                    li.codepage)
    rt = runtime.LanguageRuntime.find(li.code, folder).staged()
    timeout = max(float(timeout), 60.0 + len(text) / 100.0)
    with tempfile.TemporaryDirectory(prefix='vft_') as tmp:
        voice_path = runtime.stage_voice(dll, rt, tmp) if dll is not None else rt.files[gender]
        reg = os.path.join(tmp, 'reg.txt')
        with open(reg, 'w', encoding='utf-8', newline='\n') as f:
            f.write(rt.registry_text(voices={gender: voice_path}, only=gender))
        text_path = os.path.join(tmp, 'text.txt')
        with open(text_path, 'w', encoding='utf-8', newline='') as f:
            f.write(text)
        pcm_path = os.path.join(tmp, 'out.pcm')
        cmd = [exe, 'render', '--reg', reg, '--mgr', rt.files['manager'], '--text-file', text_path,
               '--pcm', pcm_path, '--engine', '1', '--voice', '1', '--volume', str(volume),
               '--speaker', str(speaker), '--speed', str(speed), '--pitch', str(pitch),
               '--codepage', str(li.codepage), '--dll-dir', rt.folder, '--max-seconds', str(max_seconds)]
        if silence is not None:
            cmd += ['--silence', str(silence)]
        if dump_p2tic:
            cmd += ['--dump-p2tic', '--tracks', '7' if li.code == 'jpj' else '5']
        try:
            r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            raise EngineError('lhtext timed out after %g s' % timeout) from e
        except (OSError, subprocess.SubprocessError) as e:
            raise EngineError('lhtext failed to run: %s' % e) from e
        lines = r.stdout.decode('utf-8', 'replace').strip().splitlines()
        row = None
        for line in reversed(lines):
            if line.startswith('{'):
                try:
                    row = json.loads(line)
                except ValueError:
                    row = None
                break
        if row is None:
            raise EngineError('lhtext produced no result (%s): %s' % (
                _exit_meaning(r.returncode), (r.stderr.decode('utf-8', 'replace') or '\n'.join(lines))[-500:]))
        if not row.get('ok'):
            raise EngineError('L&H %s engine: %s' % (li.name, row.get('error', 'failed')))
        if not _module_loaded(row.get('modules', []), voice_path):
            raise EngineError('the L&H manager did not load %s; nothing was rendered with it' % (dll or voice_path))
        truncated = bool(row.get('truncated'))
        if truncated and not allow_truncated:
            raise EngineError('the text is longer than %d s of speech (%d characters); split it into shorter parts '
                              'or raise max_seconds (up to %d)' % (max_seconds, len(text), MAX_SECONDS[1]))
        pcm = np.fromfile(pcm_path, '<i2').astype(np.int16) if os.path.isfile(pcm_path) else np.zeros(0, np.int16)
    rate = int(row.get('rate', RATE))
    if truncated:
        log.warning('L&H %s text cut after %d s of audio (%d characters of text)', li.name, max_seconds, len(text))
    if out_wav:
        _write_wav(out_wav, pcm, rate)
    p2 = [dict(c) for c in (row.get('p2tic') or [])]
    return TextResult(pcm=pcm, rate=rate, language=li.code, gender=gender, dll=dll or voice_path,
                      mode=row.get('mode', {}), p2tic=p2, raw=row, truncated=truncated)


def _write_wav(path, pcm: np.ndarray, rate: int) -> None:
    with wave.open(os.fspath(path), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(rate))
        w.writeframes(np.asarray(pcm, '<i2').tobytes())


def _module_loaded(modules: list, path: str) -> bool:
    """Whether the loader notification list of lhtext contains ``path`` (compared as files)."""
    for m in modules:
        p = m[4:] if m.startswith('\\\\?\\') else m
        try:
            if os.path.isfile(p) and os.path.samefile(p, path):
                return True
        except OSError:
            continue
    return False


def text_to_phones(text: str, language: str = 'eng', gender: str = 'male', dll=None, **kw) -> list[dict]:
    """The exact phone strings and annotation tracks the language core hands to the voice for ``text`` (one
    dict per vfP2Tic call, see :attr:`TextResult.p2tic`).  Renders the text once (direct route)."""
    return render_text_direct(text, language, gender, dll=dll, dump_p2tic=True, **kw).p2tic
