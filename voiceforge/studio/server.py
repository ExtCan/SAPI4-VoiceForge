"""VoiceForge Studio server: stdlib ``http.server`` + a JSON API + the static single-page app.

Run ``python -m voiceforge studio [--port N] [--no-browser]``. The server binds 127.0.0.1 (a free
port by default) and works offline. Security for a local tool: every ``/api/`` call must carry the
per-run token (``X-VoiceForge-Token`` header, or ``?t=`` for downloads and audio) and a local Host
header, so other web pages cannot drive it.

State lives in memory in a :class:`Studio`: session voices (Microsoft :class:`MSVoice` objects and L&H
voice fonts) keyed by short ids, rendered audio, generated files and background tasks. Files are
written only where the user asks (project folders) and under the work dir
(``voiceforge.paths.work_dir()/studio``).

API (all JSON; POST bodies are JSON objects; ``{task}`` = a background task to poll):

=======================================  =========================================================
GET  /api/status                          version, engines, pack, work dir
GET  /api/library                         stock / session / project / L&H voices
GET  /api/library/installed               installed SAPI 4 modes + custom installs (slow-ish)
GET  /api/voices                          session voices
POST /api/voices/open {source}            open sam|mary|mike|.vce|project into the session
POST /api/voices/upload {name,vce,cfg}    open an uploaded .vce (+ .cfg), base64
GET  /api/voices/<id>                     details (describe, identity, variants)
DELETE /api/voices/<id>                   drop from the session
POST /api/voices/<id>/clone {name}        copy with fresh GUIDs
POST /api/voices/<id>/identity {...}      name, gender, age, speaker, style, pitch, rate, new_guid, retime
GET  /api/voices/<id>/validate            errors / warnings
POST /api/voices/<id>/project {dir}       save a project folder {task}; 409 unless overwrite=true when
                                          the folder holds another voice
GET  /api/voices/<id>/download/<what>     vce | cfg | zip | project
GET  /api/voices/<id>/units?q=&offset=&limit=   unit table (search by phone label)
GET  /api/voices/<id>/units/<uid>         one unit: track, waveform, spectrogram, audio
POST /api/voices/<id>/units/<uid>/replace {wav}  replace from a WAV (base64) {task}
POST /api/voices/<id>/adapt {recordings,strength,replace_units,name}  {task}
POST /api/voices/<id>/text_units {text}   the units a sentence uses (engine segments or python)
POST /api/voices/<id>/variants {...}      add a variant
DELETE /api/voices/<id>/variants/<n>      remove variant n (1-based)
POST /api/voices/<id>/install {cfg}       install plan + scripts + MS Agent snippet
GET  /api/presets, /api/design/schema, /api/effects
POST /api/design {base,design,text,engine,ab}   designed voice + A/B preview {task}
POST /api/speak {voice,text,engine,rate,pitch,volume,variant}   {task}
GET  /api/audio/<aid>                     WAV
GET  /api/files/<fid>                     generated file (scripts, DLLs)
GET  /api/lh/voices                       L&H voices of the pack
POST /api/lh/open {voice}                 open an L&H voice font
GET  /api/lh/<id>                         tables + design
POST /api/lh/<id>/design {design}         set the design (types, ranges and table edits validated)
POST /api/lh/<id>/build                   patched DLL {task}
POST /api/lh/<id>/preview {mode,phones,text,speaker,rate_step,pitch_step,effect,compare}  {task}
POST /api/lh/<id>/install                 L&H install plan + script
GET  /api/tasks/<tid>                     task status / progress / result
=======================================  =========================================================
"""
from __future__ import annotations

import base64
import collections
import copy
import http.server
import io
import json
import logging
import math
import mimetypes
import os
import re
import secrets
import shutil
import socketserver
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import webbrowser
import zipfile
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

from .. import __version__, cli, paths
from ..errors import EngineError, ValidationError, VoiceForgeError

log = logging.getLogger('voiceforge.studio')

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
MAX_BODY = 96 * 1024 * 1024
MAX_AUDIO = 300
MAX_TASKS = 200


class ApiError(Exception):
    def __init__(self, status: int, message: str, problems: Optional[List[str]] = None):
        super().__init__(message)
        self.status = status
        self.problems = list(problems or [])


def _new_id(prefix: str) -> str:
    return prefix + secrets.token_hex(4)


# =============================================================================================
# background tasks
# =============================================================================================
class Task:
    """A background job: ``status`` queued | running | done | error, ``progress`` 0..1."""

    def __init__(self, kind: str, label: str):
        self.id = _new_id('t')
        self.kind = kind
        self.label = label
        self.status = 'queued'
        self.progress = 0.0
        self.message = 'waiting'
        self.result: Any = None
        self.error: Optional[str] = None
        self.problems: List[str] = []
        self.created = time.time()
        self.finished: Optional[float] = None

    def update(self, progress: Optional[float] = None, message: Optional[str] = None) -> None:
        if progress is not None:
            self.progress = max(0.0, min(1.0, float(progress)))
        if message is not None:
            self.message = message

    def to_dict(self) -> dict:
        return {'id': self.id, 'kind': self.kind, 'label': self.label, 'status': self.status,
                'progress': round(self.progress, 3), 'message': self.message, 'result': self.result,
                'error': self.error, 'problems': self.problems,
                'elapsed': round((self.finished or time.time()) - self.created, 2)}


class TaskManager:
    def __init__(self):
        self._tasks: 'collections.OrderedDict[str, Task]' = collections.OrderedDict()
        self._lock = threading.Lock()

    def submit(self, kind: str, label: str, fn: Callable[[Task], Any]) -> Task:
        t = Task(kind, label)
        with self._lock:
            self._tasks[t.id] = t
            while len(self._tasks) > MAX_TASKS:
                old_id, old = next(iter(self._tasks.items()))
                if old.status in ('done', 'error'):
                    self._tasks.pop(old_id)
                else:
                    break

        def run():
            t.status = 'running'
            t.update(0.02, 'started')
            try:
                t.result = fn(t)
                t.update(1.0, 'done')
                t.status = 'done'
            except VoiceForgeError as e:
                t.error = str(e) or e.__class__.__name__
                t.problems = list(getattr(e, 'problems', []) or [])
                t.status = 'error'
                log.info('task %s (%s) failed: %s', t.id, kind, e)
            except (ValueError, KeyError, OSError) as e:
                t.error = cli._error_text(e)
                t.status = 'error'
                log.info('task %s (%s) failed: %s', t.id, kind, e)
            except Exception as e:                     # pragma: no cover - a bug; keep the server alive
                t.error = 'internal error: %s: %s' % (e.__class__.__name__, e)
                t.status = 'error'
                log.error('task %s (%s) crashed:\n%s', t.id, kind, traceback.format_exc())
            finally:
                t.finished = time.time()
        threading.Thread(target=run, name='vf-task-%s' % t.id, daemon=True).start()
        return t

    def get(self, tid: str) -> Task:
        with self._lock:
            t = self._tasks.get(tid)
        if t is None:
            raise ApiError(404, 'no task %s' % tid)
        return t

    def recent(self, n: int = 20) -> List[dict]:
        with self._lock:
            return [t.to_dict() for t in list(self._tasks.values())[-n:]]

    def wait(self, tid: str, timeout: float = 600) -> Task:
        t = self.get(tid)
        end = time.time() + timeout
        while t.status in ('queued', 'running') and time.time() < end:
            time.sleep(0.05)
        return t


# =============================================================================================
# session state
# =============================================================================================
class VoiceEntry:
    def __init__(self, voice, origin: str, label: Optional[str] = None, base: Optional[str] = None):
        self.id = _new_id('v')
        self.voice = voice
        self.origin = origin
        self.label = label or voice.name
        self.base = base
        self.created = time.time()
        self.modified = False
        self.project_path: Optional[str] = None
        self._rows: Optional[List[dict]] = None
        self.lock = threading.RLock()

    def rows(self) -> List[dict]:
        if self._rows is None:
            self._rows = cli.unit_rows(self.voice)
        return self._rows

    def replace_voice(self, voice, what: str) -> None:
        self.voice = voice
        self.modified = True
        self.label = voice.name
        self._rows = None
        log.info('voice %s: %s', self.id, what)

    def speak_source(self):
        """The .vce path for an unmodified file-backed voice (faster engine renders), else the object."""
        p = self.voice.source_path
        if not self.modified and p and os.path.isfile(p):
            return p
        return self.voice

    def summary(self) -> dict:
        v = self.voice
        return {'id': self.id, 'name': v.name, 'guid': v.guid, 'gender': v.gender, 'origin': self.origin,
                'base': self.base, 'modified': self.modified, 'stock_guid': cli.stock_guid_reused(v),
                'variants': len(v.variants) + len(v.embedded_variants), 'units': v.inventory.n_units,
                'base_pitch_hz': v.base_pitch_hz, 'project_path': self.project_path}


class LHEntry:
    def __init__(self, vf, spec: str):
        self.id = _new_id('l')
        self.vf = vf
        self.spec = spec
        self.design: Dict[str, Any] = {}
        self.built_path: Optional[str] = None
        self.built_design: Optional[str] = None
        self.build_count = 0
        self.lock = threading.RLock()

    def summary(self) -> dict:
        s = cli.lh_summary(self.vf)
        return {'id': self.id, 'spec': self.spec, 'name': s.get('name'), 'language': s.get('language'),
                'lang': self.vf.lang, 'gender': s.get('gender'), 'file': s.get('file'), 'clsid': s.get('clsid'),
                'build': s.get('build'), 'codec': s.get('codec'), 'speakers': s.get('speakers'),
                'voice_quality': s.get('voice_quality'), 'volume_table': s.get('volume_table'),
                'default_f0_hz': s.get('default_f0_hz'), 'present_segments': s.get('present_segments'),
                'design': self.design, 'built': bool(self.built_path and self.built_design == _dkey(self.design)),
                'default_phones': cli.lh_default_phones(self.vf)}


def _dkey(d: dict) -> str:
    return json.dumps(d, sort_keys=True)


class Studio:
    """All server-side state of one Studio run."""

    def __init__(self, work_dir: Optional[str] = None):
        self.token = secrets.token_urlsafe(24)
        self.work = os.path.join(work_dir or paths.work_dir(), 'studio')
        os.makedirs(self.work, exist_ok=True)
        self.voices: 'collections.OrderedDict[str, VoiceEntry]' = collections.OrderedDict()
        self.lh: 'collections.OrderedDict[str, LHEntry]' = collections.OrderedDict()
        self.audio: 'collections.OrderedDict[str, Tuple[bytes, str]]' = collections.OrderedDict()
        self.files: Dict[str, Tuple[str, str, str]] = {}
        self.tasks = TaskManager()
        self.lock = threading.RLock()
        self._stock: Dict[str, Any] = {}
        self._installed_cache: Optional[dict] = None

    # ------------------------------------------------------------------ helpers
    def entry(self, vid: str) -> VoiceEntry:
        with self.lock:
            e = self.voices.get(vid)
        if e is None:
            raise ApiError(404, 'no voice %s in this session (it may have been closed)' % vid)
        return e

    def lh_entry(self, lid: str) -> LHEntry:
        with self.lock:
            e = self.lh.get(lid)
        if e is None:
            raise ApiError(404, 'no L&H voice %s in this session' % lid)
        return e

    def add_voice(self, voice, origin: str, base: Optional[str] = None) -> VoiceEntry:
        e = VoiceEntry(voice, origin, base=base)
        with self.lock:
            self.voices[e.id] = e
        return e

    def stock(self, name: str):
        key = cli.STOCK_ALIASES.get(name.lower(), name.lower())
        with self.lock:
            v = self._stock.get(key)
        if v is None:
            v = cli.load_ms_voice(key)
            with self.lock:
                self._stock[key] = v
        return v

    def resolve(self, ref: Any) -> Tuple[Any, Optional[VoiceEntry]]:
        """(voice or .vce path to speak with, entry) for a session id, stock name or path."""
        if not isinstance(ref, str) or not ref.strip():
            raise ApiError(400, 'no voice given')
        with self.lock:
            e = self.voices.get(ref)
        if e is not None:
            return e.speak_source(), e
        key = cli.STOCK_ALIASES.get(ref.lower(), ref.lower())
        if key in cli.STOCK_MS:
            v = self.stock(key)
            return (v.source_path or v), None
        return cli.load_ms_voice(ref), None

    def voice_obj(self, ref: str):
        src, e = self.resolve(ref)
        if e is not None:
            return e.voice
        return src if not isinstance(src, str) else cli.load_ms_voice(src)

    def put_audio(self, pcm, rate: int, name: str = 'audio.wav') -> str:
        from ..wavio import write_wav
        data = write_wav(None, np.asarray(pcm, np.int16), int(rate))
        aid = _new_id('a')
        with self.lock:
            self.audio[aid] = (data, cli.slug(name, 'audio') + ('' if name.lower().endswith('.wav') else '.wav'))
            while len(self.audio) > MAX_AUDIO:
                self.audio.popitem(last=False)
        return aid

    def put_file(self, path: str, name: Optional[str] = None, ctype: Optional[str] = None) -> str:
        fid = _new_id('f')
        with self.lock:
            self.files[fid] = (path, name or os.path.basename(path),
                               ctype or mimetypes.guess_type(name or path)[0] or 'application/octet-stream')
        return fid

    def scratch(self, *parts: str) -> str:
        d = os.path.join(self.work, *parts)
        os.makedirs(d, exist_ok=True)
        return d

    def detail(self, e: VoiceEntry) -> dict:
        v = e.voice
        d = v.describe()
        d.update(e.summary())
        d['variants_detail'] = cli._variant_rows(v)
        d['inherited'] = {k: (v.cfg_header or v.header).get(k) for k in ('base_pitch_hz', 'base_speed_wpm')}
        d['identity'] = {'name': v.name, 'gender': v.gender, 'age': v.age, 'speaker': v.speaker, 'style': v.style,
                         'base_pitch_hz': v.base_pitch_hz, 'base_speed_wpm': v.base_speed_wpm, 'guid': v.guid}
        return d

    def own_guid(self, e: VoiceEntry, name: Optional[str] = None) -> List[str]:
        """Clone a stock-GUID voice before it is edited (the session id stays)."""
        notes = []
        if cli.stock_guid_reused(e.voice):
            old = e.voice.name
            e.replace_voice(e.voice.clone(name=name or '%s Custom' % old, new_guid=True),
                            'cloned with fresh GUIDs before editing')
            notes.append('%s carries a stock GUID; edits go to a copy, %s %s' % (old, e.voice.name, e.voice.guid))
        return notes


# =============================================================================================
# API implementation
# =============================================================================================
def _num(body: dict, key: str, default=None, lo=None, hi=None, typ=float):
    v = body.get(key, default)
    if v is None or v == '':
        return default
    try:
        v = typ(v)
    except (TypeError, ValueError):
        raise ApiError(400, '%s must be a number' % key) from None
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        raise ApiError(400, '%s = %s outside %s..%s' % (key, v, lo, hi))
    return v


def _b64(body: dict, key: str, what: str) -> bytes:
    s = body.get(key)
    if not s or not isinstance(s, str):
        raise ApiError(400, 'missing %s (%s)' % (key, what))
    if s.startswith('data:'):
        s = s.split(',', 1)[-1]
    try:
        return base64.b64decode(s, validate=False)
    except (ValueError, TypeError):
        raise ApiError(400, '%s is not valid base64' % key) from None


def _read_wav_bytes(data: bytes, what: str = 'the recording') -> Tuple[np.ndarray, int]:
    from ..wavio import read_wav
    try:
        pcm, sr = read_wav(data, dtype=np.int16)
    except VoiceForgeError as e:
        raise ApiError(400, 'cannot read the WAV: %s' % e) from None
    if len(pcm) < int(0.02 * sr):
        raise ApiError(400, '%s is too short (%d ms)' % (what, int(1000 * len(pcm) / max(1, sr))))
    db = cli.silent_level(pcm)
    if db is not None:
        raise ApiError(400, cli.silent_message(what, db))
    return pcm, int(sr)


def _finite(o: Any) -> Any:
    """``o`` with every non-finite float (NaN, +-inf, also inside numpy values) replaced by None, so the
    JSON is standard (browsers' JSON.parse rejects the bare tokens NaN / Infinity)."""
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: _finite(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_finite(x) for x in o]
    if isinstance(o, np.ndarray):
        return _finite(o.tolist())
    if isinstance(o, np.generic):
        return _finite(o.item())
    return o


def json_bytes(obj: Any) -> bytes:
    """Standard JSON (non-finite floats become null) as UTF-8."""
    try:
        s = json.dumps(obj, default=cli._json_default, allow_nan=False)
    except ValueError:                      # a NaN / inf somewhere: walk and replace (rare, so only then)
        s = json.dumps(_finite(obj), default=lambda o: _finite(cli._json_default(o)), allow_nan=False)
    return s.encode('utf-8')


def _need_audio(pcm, what: str, phones: bool = True) -> None:
    if not len(pcm):
        raise EngineError('%s produced no audio%s' % (what, ' (a phone string needs at least one sound between the "#" '
                                                              'pauses)' if phones else ''))


def spectrogram(pcm, rate: int, n: int = 256, hop: int = 32, floor_db: float = 70.0) -> dict:
    """Magnitude spectrogram as base64 uint8 (frames x bins, row-major), 0 = floor, 255 = peak."""
    x = np.asarray(pcm, np.float64)
    if len(x) < n:
        x = np.concatenate([x, np.zeros(n - len(x))])
    frames = 1 + (len(x) - n) // hop
    idx = np.arange(n)[None, :] + hop * np.arange(frames)[:, None]
    w = np.hanning(n)
    mag = np.abs(np.fft.rfft(x[idx] * w, axis=1))[:, :n // 2]
    db = 20 * np.log10(mag + 1e-3)
    top = float(db.max()) if db.size else 0.0
    q = np.clip((db - (top - floor_db)) / floor_db * 255.0, 0, 255).astype(np.uint8)
    return {'data': base64.b64encode(q.tobytes()).decode('ascii'), 'frames': int(frames), 'bins': int(n // 2),
            'hop': hop, 'n': n, 'rate': int(rate), 'max_hz': rate / 2.0}


def design_schema() -> dict:
    from ..ms import presets, transform
    R = transform.RANGES
    steps = {'pitch_scale': 0.01, 'period_scale': 0.01, 'speed_scale': 0.01, 'formant_shift': 0.01,
             'bandwidth_scale': 0.01, 'tilt_db_per_oct': 0.1, 'breathiness': 0.01, 'roughness': 0.01, 'loudness_db': 0.5}
    labels = {
        'pitch_scale': ('Pitch', 'x', 'Multiplies the base pitch; the whole intonation contour follows.'),
        'speed_scale': ('Duration', 'x', 'Multiplies every phone duration: 2 = half as fast, 0.8 = faster.'),
        'formant_shift': ('Vocal tract', 'x', 'Formant frequency scale: >1 = smaller/younger, <1 = bigger/deeper.'),
        'bandwidth_scale': ('Formant bandwidth', 'x', '<1 sharper, more resonant; >1 softer, muffled.'),
        'tilt_db_per_oct': ('Brightness (tilt)', 'dB/oct', 'Voiced excitation tilt around 1 kHz; >0 brighter.'),
        'breathiness': ('Breathiness', '', 'Breath noise mixed into voiced sounds (0..1).'),
        'roughness': ('Roughness', '', 'Shimmer and creak (0..1).'),
        'loudness_db': ('Loudness', 'dB', 'Overall level change.'),
        'period_scale': ('Stored periods', 'x', 'Rescales the stored pitch periods; empty = automatic (needed beyond about +-1/3 octave).'),
    }
    sliders = []
    for k in ('pitch_scale', 'speed_scale', 'formant_shift', 'bandwidth_scale', 'tilt_db_per_oct', 'breathiness',
              'roughness', 'loudness_db'):
        lo, hi, rlo, rhi = R[k]
        lab, unit, hlp = labels[k]
        sliders.append({'key': k, 'label': lab, 'unit': unit, 'help': hlp, 'min': lo, 'max': hi, 'rec_min': rlo,
                        'rec_max': rhi, 'step': steps[k], 'default': getattr(transform.VoiceDesign(), k)})
    classes = ['vowel', 'consonant', 'stop', 'fricative', 'affricate', 'nasal', 'liquid', 'glide']
    return {'sliders': sliders,
            'optional': [{'key': 'base_pitch_hz', 'label': 'Base pitch', 'unit': 'Hz', 'min': 30, 'max': 1000,
                          'help': 'Absolute base pitch before the pitch factor (empty = keep the base voice\'s).'},
                         {'key': 'period_scale', 'label': labels['period_scale'][0], 'unit': 'x', 'min': R['period_scale'][0],
                          'max': R['period_scale'][1], 'help': labels['period_scale'][2]}],
            'duration_classes': classes,
            'formant_methods': ['envelope', 'lsf'],
            'genders': ['male', 'female', 'neutral'],
            'ages': [{'value': v, 'label': k} for k, v in presets.TTSAGE.items()],
            'defaults': transform.design_to_dict(transform.VoiceDesign())}


def effects_info() -> dict:
    from ..ms import header as hdr, transform
    return {'named': [{'name': n, 'description': d} for n, (d, _) in transform.NAMED_EFFECTS.items()],
            'reverb_presets': [{'preset': k, 'description': v} for k, v in hdr.REVERB_PRESETS.items()],
            'parametric': [{'form': 'reverb:N', 'description': 'reverb preset N = 1..7'},
                           {'form': 'bandpass:LO:HI', 'description': 'band-pass FIR (Hz)'},
                           {'form': 'lowpass:HZ', 'description': 'low-pass FIR'},
                           {'form': 'highpass:HZ', 'description': 'high-pass FIR'},
                           {'form': 'resonator:HZ:BW', 'description': 'two-pole resonance (IIR)'},
                           {'form': 'gain:DB', 'description': 'make-up gain'}]}


class Api:
    """Route handlers. Each returns a JSON-able object or raises ApiError / VoiceForgeError; file
    handlers return (bytes | path, filename, content type)."""

    def __init__(self, studio: Studio):
        self.s = studio
        R = []

        def route(method: str, pattern: str, fn):
            R.append((method, re.compile('^' + pattern + '$'), fn))
        route('GET', r'/api/status', self.status)
        route('GET', r'/api/library', self.library)
        route('GET', r'/api/library/installed', self.library_installed)
        route('GET', r'/api/voices', self.voices_list)
        route('POST', r'/api/voices/open', self.voices_open)
        route('POST', r'/api/voices/upload', self.voices_upload)
        route('GET', r'/api/voices/(v[0-9a-f]+)', self.voice_get)
        route('DELETE', r'/api/voices/(v[0-9a-f]+)', self.voice_delete)
        route('POST', r'/api/voices/(v[0-9a-f]+)/clone', self.voice_clone)
        route('POST', r'/api/voices/(v[0-9a-f]+)/identity', self.voice_identity)
        route('GET', r'/api/voices/(v[0-9a-f]+)/validate', self.voice_validate)
        route('POST', r'/api/voices/(v[0-9a-f]+)/project', self.voice_project)
        route('GET', r'/api/voices/(v[0-9a-f]+)/download/(vce|cfg|zip|project)', self.voice_download)
        route('GET', r'/api/voices/(v[0-9a-f]+)/units', self.units_list)
        route('GET', r'/api/voices/(v[0-9a-f]+)/units/(\d+)', self.unit_get)
        route('POST', r'/api/voices/(v[0-9a-f]+)/units/(\d+)/replace', self.unit_replace)
        route('POST', r'/api/voices/(v[0-9a-f]+)/adapt', self.voice_adapt)
        route('POST', r'/api/voices/(v[0-9a-f]+)/text_units', self.text_units)
        route('POST', r'/api/voices/(v[0-9a-f]+)/variants', self.variant_add)
        route('DELETE', r'/api/voices/(v[0-9a-f]+)/variants/(\d+)', self.variant_delete)
        route('POST', r'/api/voices/(v[0-9a-f]+)/install', self.voice_install)
        route('GET', r'/api/presets', self.presets)
        route('GET', r'/api/design/schema', lambda q: design_schema())
        route('GET', r'/api/effects', lambda q: effects_info())
        route('POST', r'/api/design', self.design)
        route('POST', r'/api/speak', self.speak)
        route('GET', r'/api/audio/(a[0-9a-f]+)', self.audio)
        route('GET', r'/api/files/(f[0-9a-f]+)', self.file)
        route('GET', r'/api/lh/voices', self.lh_voices)
        route('POST', r'/api/lh/open', self.lh_open)
        route('GET', r'/api/lh/(l[0-9a-f]+)', self.lh_get)
        route('DELETE', r'/api/lh/(l[0-9a-f]+)', self.lh_delete)
        route('POST', r'/api/lh/(l[0-9a-f]+)/design', self.lh_design)
        route('POST', r'/api/lh/(l[0-9a-f]+)/build', self.lh_build)
        route('POST', r'/api/lh/(l[0-9a-f]+)/preview', self.lh_preview)
        route('POST', r'/api/lh/(l[0-9a-f]+)/install', self.lh_install)
        route('GET', r'/api/tasks', lambda q: {'tasks': self.s.tasks.recent()})
        route('GET', r'/api/tasks/(t[0-9a-f]+)', lambda q, tid: self.s.tasks.get(tid).to_dict())
        self.routes = R

    def dispatch(self, method: str, path: str, query: dict, body: Optional[dict]):
        allowed = []
        for m, rx, fn in self.routes:
            mt = rx.match(path)
            if mt:
                if m != method:
                    allowed.append(m)
                    continue
                return fn(body if method == 'POST' else query, *mt.groups())
        if allowed:
            raise ApiError(405, '%s not allowed on %s (use %s)' % (method, path, ', '.join(allowed)))
        raise ApiError(404, 'no API route %s %s' % (method, path))

    # ------------------------------------------------------------------ status / library
    def status(self, q) -> dict:
        from ..engines import lhharness, sapi4
        from ..ms.pipeline import available_engines
        eng = available_engines()
        return {'version': __version__, 'engines': {'ms_engine': eng['engine'], 'hybrid': eng['hybrid'], 'python': True,
                                                    'sapi4_runtime': sapi4.runtime_installed() if eng['engine'] else False,
                                                    'lh_harness': lhharness.available(),
                                                    'lh_text': bool(paths.installed_lh_dir()) and eng['engine']},
                'pack_root': paths.pack_root(), 'work_dir': self.s.work, 'platform': sys.platform,
                'voices': len(self.s.voices), 'lh_voices': len(self.s.lh)}

    def library(self, q) -> dict:
        stock = []
        for key in cli.STOCK_MS:
            try:
                v = self.s.stock(key)
                stock.append({'id': key, 'name': v.name, 'guid': v.guid, 'gender': v.gender, 'base_pitch_hz': v.base_pitch_hz,
                              'variants': [x.get('mode_name') for x in v.variants], 'speaker': v.speaker})
            except VoiceForgeError as e:
                stock.append({'id': key, 'error': str(e)})
        projects = []
        for p in cli.find_projects():
            try:
                with open(os.path.join(p, 'voice.json'), encoding='utf-8') as f:
                    ident = json.load(f).get('identity') or {}
            except (OSError, ValueError):
                ident = {}
            projects.append({'path': p, 'name': ident.get('name') or os.path.basename(p), 'guid': ident.get('guid'),
                             'gender': ident.get('gender')})
        lh = [{'id': 'lh:%s:%s' % (c, g), 'language': ent['lang'], 'gender': g, 'file': os.path.basename(ent[g])}
              for c, ent in sorted(cli.lh_voices().items()) for g in ('male', 'female') if ent.get(g)]
        with self.s.lock:
            session = [e.summary() for e in self.s.voices.values()]
            lhs = [{'id': e.id, 'spec': e.spec, 'design': e.design} for e in self.s.lh.values()]
        return {'stock': stock, 'session': session, 'projects': projects, 'lh': lh, 'lh_session': lhs}

    def library_installed(self, q) -> dict:
        if self.s._installed_cache is not None and not q.get('refresh'):
            return self.s._installed_cache
        out: Dict[str, Any] = {'modes': [], 'custom': [], 'errors': []}
        try:
            from ..engines import sapi4
            if sapi4.available():
                out['modes'] = [{'name': m['name'], 'guid': m['guid'], 'engine': m['engine']} for m in sapi4.list_modes()]
                out['runtime'] = sapi4.runtime_installed()
            else:
                out['errors'].append('the original engine bridge (tools/sapi4render) is not available')
        except VoiceForgeError as e:
            out['errors'].append(str(e).splitlines()[0])
        try:
            from .. import install
            out['custom'] = [{'id': c['id'], 'kind': c['kind'], 'status': c['status'], 'managed': c['managed'],
                              'modes': c.get('modes') or [], 'files': [f['path'] for f in c.get('files', [])]}
                             for c in install.list_custom_installed()]
        except (VoiceForgeError, OSError) as e:
            out['errors'].append(str(e))
        self.s._installed_cache = out
        return out

    # ------------------------------------------------------------------ voices
    def voices_list(self, q) -> dict:
        with self.s.lock:
            return {'voices': [e.summary() for e in self.s.voices.values()]}

    def voices_open(self, body) -> dict:
        src = (body or {}).get('source')
        if not src or not isinstance(src, str):
            raise ApiError(400, 'give "source": sam, mary, mike, a .vce path or a project folder')
        key = cli.STOCK_ALIASES.get(src.lower(), src.lower())
        if key in cli.STOCK_MS:
            v = copy.deepcopy(self.s.stock(key))
            origin = 'stock:%s' % key
        else:
            v = cli.load_ms_voice(src)
            from ..ms import project
            origin = 'project' if os.path.isdir(src) and project.is_project(src) else 'file'
        e = self.s.add_voice(v, origin)
        if origin == 'project':
            e.project_path = os.path.abspath(src)
        return self.s.detail(e)

    def voices_upload(self, body) -> dict:
        from .. import cfb
        from ..ms.voice import MSVoice
        vce = _b64(body, 'vce', 'the .vce file')
        cfg = _b64(body, 'cfg', 'the .cfg file') if body.get('cfg') else None
        try:
            streams = cfb.CompoundFile.open(vce).streams()
            cstreams = cfb.CompoundFile.open(cfg).streams() if cfg else None
            v = MSVoice.from_streams(streams, cstreams, source_path=None)
        except VoiceForgeError as ex:
            raise ApiError(400, 'not a Microsoft voice file: %s' % ex) from None
        e = self.s.add_voice(v, 'upload:%s' % (body.get('name') or 'voice.vce'))
        e.modified = True
        return self.s.detail(e)

    def voice_get(self, q, vid) -> dict:
        return self.s.detail(self.s.entry(vid))

    def voice_delete(self, q, vid) -> dict:
        with self.s.lock:
            if self.s.voices.pop(vid, None) is None:
                raise ApiError(404, 'no voice %s' % vid)
        return {'deleted': vid}

    def voice_clone(self, body, vid) -> dict:
        e = self.s.entry(vid)
        name = (body.get('name') or '').strip() or '%s Copy' % e.voice.name
        with e.lock:
            v = e.voice.clone(name=name, new_guid=True)
        ne = self.s.add_voice(v, 'clone', base=vid)
        ne.modified = True
        return self.s.detail(ne)

    def voice_identity(self, body, vid) -> dict:
        """Edit the identity. Every value is checked and the edit is made on a copy that must
        validate (no new errors) before it replaces the session voice, so a refused edit leaves the
        voice exactly as it was."""
        e = self.s.entry(vid)
        kw: Dict[str, Any] = {}
        for k in ('name', 'gender', 'speaker', 'style'):
            v = body.get(k)
            if v is None or (v == '' and k in ('name', 'gender')):
                continue                               # '' clears speaker / style; name and gender are kept
            if not isinstance(v, str):
                raise ApiError(400, '%s must be text' % k)
            kw[k] = v
        if body.get('age') not in (None, ''):
            kw['age'] = _num(body, 'age', lo=0, hi=200, typ=int)
        for k, lo, hi in (('base_pitch_hz', 30, 1000), ('base_speed_wpm', 30, 0xFFFE)):
            if body.get(k) not in (None, ''):
                kw[k] = _num(body, k, lo=lo, hi=hi)
        for k in ('name', 'speaker', 'style'):
            why = cli.identity_problem(k, kw[k]) if k in kw else None
            if why:
                raise ApiError(400, why)
        new_guid, retime = bool(body.get('new_guid')), bool(body.get('retime'))
        with e.lock:
            old = e.voice
            notes: List[str] = []
            if cli.stock_guid_reused(old):             # edits of a stock voice go to a copy with fresh GUIDs
                cand = old.clone(name=(kw.get('name') or '').strip() or '%s Custom' % old.name, new_guid=True)
                notes.append('%s carries a stock GUID; edits go to a copy, %s %s' % (old.name, cand.name, cand.guid))
                new_guid = False                       # already re-GUIDed by the clone
            else:
                cand = copy.deepcopy(old)
            try:
                notes += cli.set_identity(cand, new_guid=new_guid, retime=retime, **kw)
            except cli.CLIError as ex:
                raise ApiError(400, str(ex)) from None
            before = set(old.validate(strict=False))
            after = cand.validate(strict=False)
            added = [m for m in after if m not in before]
            if added:
                raise ApiError(400, 'not saved: the identity would make the voice invalid: %s' % added[0], added)
            e.replace_voice(cand, 'identity edited')
        d = self.s.detail(e)
        d['notes'] = notes
        return d

    def voice_validate(self, q, vid) -> dict:
        e = self.s.entry(vid)
        msgs = e.voice.validate()
        return {'ok': not any(m.startswith('error') for m in msgs),
                'errors': [m for m in msgs if m.startswith('error')],
                'warnings': [m for m in msgs if not m.startswith('error')], 'name': e.voice.name, 'guid': e.voice.guid}

    @staticmethod
    def project_conflict(dest: str, e: VoiceEntry) -> Optional[str]:
        """Why saving ``e`` into ``dest`` would overwrite something else, or None (missing or empty
        folder, the folder the voice came from / was saved to, or a project of the same voice GUID)."""
        from ..ms import project
        if not os.path.exists(dest):
            return None
        if os.path.isfile(dest):
            return '%s is a file' % dest
        if not os.listdir(dest):
            return None
        if e.project_path and os.path.normcase(os.path.abspath(e.project_path)) == os.path.normcase(os.path.abspath(dest)):
            return None
        if not project.is_project(dest):
            return '%s already exists and is not a VoiceForge project folder' % dest
        try:
            with open(os.path.join(dest, 'voice.json'), encoding='utf-8-sig') as f:
                ident = json.load(f).get('identity') or {}
        except (OSError, ValueError, AttributeError):
            ident = {}
        g = str(ident.get('guid') or '').strip('{}').lower()
        if g and g == e.voice.guid.strip('{}').lower():
            return None
        return '%s already holds the project of another voice, %s %s' % (dest, ident.get('name') or '?', ident.get('guid') or '')

    def voice_project(self, body, vid) -> dict:
        """Save a project folder {task}. An existing folder that holds another voice (a different
        GUID) or other files is refused with 409 unless ``overwrite`` is true; without ``dir`` the
        work folder gets a free name (Name.vfvoice, Name_2.vfvoice, ...)."""
        from ..ms.project import save_project
        e = self.s.entry(vid)
        d = (body.get('dir') or '').strip()
        overwrite = bool(body.get('overwrite'))
        with e.lock:
            name = e.voice.name
            if d:
                dest = os.path.abspath(cli.project_dir_for(e.voice, d))
                why = self.project_conflict(dest, e)
                if why and not overwrite:
                    raise ApiError(409, '%s; choose another folder, or confirm to overwrite it' % why)
            else:
                root = os.path.join(paths.work_dir(), 'projects')
                stem, n = cli.slug(name), 1
                while True:
                    dest = os.path.join(root, '%s%s.vfvoice' % (stem, '' if n == 1 else '_%d' % n))
                    if not self.project_conflict(dest, e):
                        break
                    n += 1

        def run(t: Task):
            t.update(0.1, 'writing the project folder')
            with e.lock:
                p = save_project(e.voice, dest)
            e.project_path = p
            return {'path': p}
        return {'task': self.s.tasks.submit('project', 'save project %s' % name, run).id}

    def voice_download(self, q, vid, what):
        e = self.s.entry(vid)
        v = e.voice
        stem = cli.slug(v.name)
        errs = v.validate(strict=False)
        if errs and what != 'project':
            raise ApiError(400, 'the voice has validation errors: %s' % errs[0], errs)
        if what == 'vce':
            return v.to_vce_bytes(), stem + '.vce', 'application/octet-stream'
        if what == 'cfg':
            b = v.to_cfg_bytes()
            if b is None:
                raise ApiError(404, '%s has no variants, so there is no .cfg' % v.name)
            return b, stem + '.cfg', 'application/octet-stream'
        bio = io.BytesIO()
        with zipfile.ZipFile(bio, 'w', zipfile.ZIP_DEFLATED) as z:
            if what == 'zip':
                z.writestr(stem + '.vce', v.to_vce_bytes())
                c = v.to_cfg_bytes()
                if c is not None:
                    z.writestr(stem + '.cfg', c)
                z.writestr('README.txt', 'VoiceForge voice "%s" %s\r\nInstall with: python -m voiceforge install %s.vce\r\n'
                                         'MS Agent: Character.TTSModeID = "%s"\r\n' % (v.name, v.guid, stem, v.guid))
            else:
                from ..ms.project import save_project
                tmp = tempfile.mkdtemp(prefix='vfproj_', dir=self.s.scratch('tmp'))
                try:
                    p = save_project(v, os.path.join(tmp, stem + '.vfvoice'))
                    for root, _, files in os.walk(p):
                        for fn in files:
                            full = os.path.join(root, fn)
                            z.write(full, os.path.relpath(full, tmp))
                finally:
                    shutil.rmtree(tmp, ignore_errors=True)
        return bio.getvalue(), stem + ('.zip' if what == 'zip' else '.vfvoice.zip'), 'application/zip'

    # ------------------------------------------------------------------ units
    def units_list(self, q, vid) -> dict:
        e = self.s.entry(vid)
        with e.lock:
            rows = e.rows()
        hits = cli.find_units(rows, q.get('q', ''))
        off = int(_num(q, 'offset', 0, 0, None, int))
        lim = int(_num(q, 'limit', 300, 1, 5000, int))
        phones = sorted({r['phone'] for r in rows if r['phone']})
        return {'voice': vid, 'total': len(hits), 'offset': off, 'units': hits[off:off + lim], 'phones': phones}

    def unit_get(self, q, vid, uid) -> dict:
        from ..ms import inventory as inv_mod, synth
        e = self.s.entry(vid)
        uid = int(uid)
        v = e.voice
        if not 1 <= uid <= v.inventory.n_units or v.inventory.units[uid] is None:
            raise ApiError(404, 'unit %d does not exist or is empty' % uid)
        with e.lock:
            u = v.inventory.units[uid]
            tr = inv_mod.unit_track(v.inventory, u)
            pcm = synth.render_unit(v, uid, natural=True)
            rec = v.senone_of(uid)
            label = v.unit_label(uid)
        sr = v.inventory.sample_rate
        aid = self.s.put_audio(pcm, sr, '%s_unit%d_%s.wav' % (cli.slug(v.name), uid, cli.slug(label)))
        return {'unit': uid, 'label': label, 'rate': sr, 'n_frames': tr['n_frames'], 'n_samples': tr['n_samples'],
                'senone': None if rec is None else {'phone': rec.phone, 'index': rec.index, 'dur_mean_ms': rec.dur_mean,
                                                    'dur_sd': rec.dur_sd, 'e1': rec.e1, 'e2': rec.e2, 'gain': rec.gain},
                'track': {k: tr[k] for k in ('frame_start', 'period', 'voiced', 'f0_hz', 'gain', 'lsf_hz')},
                'pcm': [int(x) for x in pcm], 'spectrogram': spectrogram(pcm, sr), 'audio': aid}

    def unit_replace(self, body, vid, uid) -> dict:
        from ..ms import encoder, synth
        e = self.s.entry(vid)
        uid = int(uid)
        pcm, sr = _read_wav_bytes(_b64(body, 'wav', 'the recording as WAV'))
        if not 1 <= uid <= e.voice.inventory.n_units:
            raise ApiError(404, 'unit %d does not exist' % uid)

        def run(t: Task):
            t.update(0.1, 'encoding the recording into unit %d' % uid)
            with e.lock:
                label = e.voice.unit_label(uid)
                new, rep = encoder.replace_units(e.voice, {uid: (pcm, sr)}, name=body.get('name') or None,
                                                 update_senone=not body.get('keep_senone'))
                e.replace_voice(new, 'unit %d replaced' % uid)
            t.update(0.8, 'rendering the new unit')
            out = synth.render_unit(new, uid, natural=True)
            aid = self.s.put_audio(out, new.inventory.sample_rate, 'unit%d_new.wav' % uid)
            r = {k: (float(x) if isinstance(x, (np.floating, float)) else x) for k, x in rep[uid].items()}
            return {'voice': e.summary(), 'unit': uid, 'label': label, 'report': r, 'audio': aid}
        return {'task': self.s.tasks.submit('replace', 'replace unit %d' % uid, run).id}

    def text_units(self, body, vid) -> dict:
        from ..ms.pipeline import available_engines, synthesize
        e = self.s.entry(vid)
        text = ' '.join(str(body.get('text') or '').split())
        if not text:
            raise ApiError(400, 'type a sentence')
        eng = 'hybrid' if available_engines()['hybrid'] and body.get('engine', 'auto') != 'python' else 'python'
        r = synthesize(e.speak_source(), text, engine=eng)
        segs = []
        for sg in r.segments:
            try:
                lab = e.voice.unit_label(int(sg.unit))
            except KeyError:
                lab = 'unit%d' % sg.unit
            segs.append({'phone': sg.name, 'unit': int(sg.unit), 'label': lab, 'dur_ms': round(float(sg.dur) * 1000.0, 1)})
        return {'text': text, 'engine': r.engine, 'segments': segs}

    # ------------------------------------------------------------------ adapt
    def voice_adapt(self, body, vid) -> dict:
        from ..ms import encoder
        from ..ms.pipeline import available_engines
        e = self.s.entry(vid)
        if not available_engines()['engine']:
            raise ApiError(400, 'adaptation needs the original engine (Windows + tools/sapi4render)')
        recs = []
        for i, r in enumerate(body.get('recordings') or [], 1):
            text = ' '.join(str(r.get('text') or '').split())
            if not text:
                raise ApiError(400, 'recording %d has no transcript' % i)
            pcm, sr = _read_wav_bytes(_b64(r, 'wav', 'recording %d' % i), 'recording %d' % i)
            label = ' '.join(str(r.get('name') or '').split()) or 'recording %d' % i
            recs.append((pcm, sr, text, label))
        if not recs:
            raise ApiError(400, 'add at least one recording with its transcript')
        strength = _num(body, 'strength', 1.0, 0.05, 2.0)
        replace = bool(body.get('replace_units'))
        name = (body.get('name') or '').strip() or '%s Adapted' % e.voice.name

        def run(t: Task):
            t.update(0.05, 'rendering the base voice and measuring %d recording(s); about a minute' % len(recs))
            stop = threading.Event()

            def tick():
                p = 0.05
                while not stop.wait(1.0):
                    p = min(0.9, p + (0.9 - p) * 0.02)
                    t.update(p)
            threading.Thread(target=tick, daemon=True).start()
            try:
                v, rep = encoder.adapt_voice(e.voice, recs, strength=strength, replace_units=replace, name=name)
            finally:
                stop.set()
            ne = self.s.add_voice(v, 'adapt', base=vid)
            ne.modified = True
            t.update(0.95, 'rendering a preview')
            prev = []
            for (pcm, sr, text, _label) in recs[:3]:
                try:
                    from ..ms.pipeline import synthesize
                    r = synthesize(v, text, engine='auto')
                    prev.append({'text': text, 'audio': self.s.put_audio(r.pcm, r.rate, 'adapted.wav'),
                                 'original': self.s.put_audio(pcm, sr, 'recording.wav')})
                except VoiceForgeError as ex:
                    prev.append({'text': text, 'error': str(ex)})
            return {'voice': ne.summary(), 'report': json.loads(json.dumps(rep, default=cli._json_default)),
                    'previews': prev}
        return {'task': self.s.tasks.submit('adapt', 'adapt %s' % e.voice.name, run).id}

    # ------------------------------------------------------------------ variants
    def variant_add(self, body, vid) -> dict:
        e = self.s.entry(vid)
        effects = body.get('effects') or []
        if isinstance(effects, str):
            effects = [x.strip() for x in effects.split(',') if x.strip()]
        with e.lock:
            notes = self.s.own_guid(e)
            d, n2 = cli.add_variant_to(e.voice, body.get('name') or '{name} Variant', effects,
                                       chr_tag=body.get('chr_tag') or '', hidden=bool(body.get('hidden')),
                                       pitch_scale=_num(body, 'pitch_scale', None, 0.25, 4.0),
                                       base_pitch_hz=_num(body, 'base_pitch_hz', None, 30, 1000),
                                       base_speed_wpm=_num(body, 'base_speed_wpm', None, 30, 0xFFFE, int))
            errs = e.voice.validate(strict=False)
            if errs:
                for lst in (e.voice.variants, e.voice.embedded_variants):
                    if any(x is d for x in lst):
                        lst.remove(d)
                raise ValidationError('the variant makes the voice invalid: %s' % errs[0], errs)
            e.modified = True
        out = self.s.detail(e)
        out['notes'] = notes + n2
        return out

    def variant_delete(self, q, vid, n) -> dict:
        e = self.s.entry(vid)
        with e.lock:
            notes = self.s.own_guid(e)
            where, pos = cli.find_variant(e.voice, n)
            (e.voice.variants if where == '.cfg' else e.voice.embedded_variants).pop(pos)
            e.modified = True
        out = self.s.detail(e)
        out['notes'] = notes
        return out

    # ------------------------------------------------------------------ install
    def voice_install(self, body, vid) -> dict:
        from .. import install
        e = self.s.entry(vid)
        v = e.voice
        if cli.stock_guid_reused(v):
            raise ApiError(400, '%s carries a stock GUID; give it a new GUID (Identity) or design a new voice first' % v.name)
        errs = v.validate(strict=False)
        if errs:
            raise ApiError(400, 'the voice has validation errors: %s' % errs[0], errs)
        plan = install.plan_install_ms(v, cfg=None if body.get('cfg', True) else False)
        res: Dict[str, Any] = {'plan': plan.describe(), 'ok': plan.ok, 'errors': plan.errors, 'warnings': plan.warnings,
                               'modes': plan.modes, 'guid': v.guid}
        if plan.ok:
            d = self.s.scratch('scripts', e.id)
            stem = cli.slug(v.name)
            sp = install.write_install_script(plan, os.path.join(d, 'install_%s.ps1' % stem))
            up = install.write_uninstall_script(plan, os.path.join(d, 'uninstall_%s.ps1' % stem))
            res['script'] = self.s.put_file(sp, ctype='text/plain')
            res['uninstall_script'] = self.s.put_file(up, ctype='text/plain')
            res['script_path'] = sp
        listed = [m for m in plan.modes if m.get('listed', True)] or [{'guid': v.guid, 'name': v.name}]
        res['snippets'] = {lang: install.ms_agent_snippet(listed[0]['guid'], lang) for lang in ('vbscript', 'jscript')}
        res['variant_modes'] = [{'name': m.get('name'), 'guid': m.get('guid')} for m in plan.modes[1:] if m.get('listed', True)]
        return res

    # ------------------------------------------------------------------ design / speak
    def presets(self, q) -> dict:
        from ..ms import presets
        return {'presets': [presets.describe(n) for n in presets.names()]}

    def design(self, body) -> dict:
        from ..ms import transform
        from ..ms.pipeline import synthesize
        base_ref = body.get('base') or 'sam'
        base = self.s.voice_obj(base_ref)
        d = {k: v for k, v in dict(body.get('design') or {}).items() if v is not None and v != ''}
        try:
            design = transform.design_from_dict(d)
        except (TypeError, ValueError) as ex:
            raise ApiError(400, 'bad design: %s' % ex) from None
        msgs = cli.check_design(design, base.inventory.sample_rate)
        errs = [m for m in msgs if m.startswith('error')]
        if errs:
            raise ApiError(400, errs[0], msgs)
        text = (body.get('text') or '').strip() or cli.DEFAULT_TEXT
        engine = body.get('engine') or 'auto'
        ab = body.get('ab', True)
        base_src, _ = self.s.resolve(base_ref)
        preset_mode = None
        if body.get('preset'):
            from ..ms import presets
            key = cli.preset_key(body['preset'])
            if key in presets.PRESET_INFO:
                preset_mode = presets.PRESET_INFO[key].get('mode')
                if design.name is None:
                    design.name = '%s %s' % (base.name, key.replace('-', ' ').title())

        def run(t: Task):
            heavy = design.formant_shift != 1.0 or design.formant_warp or design.breathiness > 0
            t.update(0.05, 'applying the design%s' % (' (formant / breath edits take 5-25 s)' if heavy else ''))
            v, rep = transform.apply_design(base, design, return_report=True)
            ne = self.s.add_voice(v, 'design', base=base_ref if isinstance(base_ref, str) else None)
            ne.modified = True
            res = {'voice': ne.summary(), 'report': json.loads(json.dumps(rep, default=cli._json_default)),
                   'warnings': [m for m in msgs if not m.startswith('error')] + list(rep.get('warnings', []))}
            if body.get('preview', True):
                t.update(0.6, 'rendering the new voice')
                variant = body.get('variant') or None
                if variant is None and preset_mode and preset_mode != 'voice':
                    cand = preset_mode.replace('{name}', v.name)
                    if any(x.get('mode_name') == cand for x in v.variants + v.embedded_variants):
                        variant = cand
                r = synthesize(v, text, engine=engine, variant=variant)
                res['preview'] = {'audio': self.s.put_audio(r.pcm, r.rate, cli.slug(v.name) + '.wav'), 'engine': r.engine,
                                  'seconds': round(r.seconds, 2), 'notes': r.notes, 'variant': variant}
                if ab:
                    t.update(0.85, 'rendering the base voice for A/B')
                    rb = synthesize(base_src, text, engine=engine)
                    res['base_preview'] = {'audio': self.s.put_audio(rb.pcm, rb.rate, cli.slug(base.name) + '.wav'),
                                           'engine': rb.engine, 'seconds': round(rb.seconds, 2)}
            return res
        return {'task': self.s.tasks.submit('design', 'design from %s' % base.name, run).id}

    def speak(self, body) -> dict:
        from ..ms.pipeline import ENGINES, synthesize
        src, e = self.s.resolve(body.get('voice') or 'sam')
        text = (body.get('text') or '').strip()
        if not text:
            raise ApiError(400, 'type some text to speak')
        engine = body.get('engine') or 'auto'
        if engine not in ENGINES:
            raise ApiError(400, 'engine must be one of %s' % ', '.join(ENGINES))
        kw = dict(rate=_num(body, 'rate', 1.0, 0.25, 4.0), pitch=_num(body, 'pitch', 1.0, 0.25, 4.0),
                  volume=_num(body, 'volume', 1.0, 0.0, 2.0), variant=body.get('variant') or None)
        name = e.voice.name if e else os.path.basename(str(src))

        def run(t: Task):
            t.update(0.1, 'rendering (%s path)' % engine)
            r = synthesize(src, text, engine=engine, **kw)
            return {'audio': self.s.put_audio(r.pcm, r.rate, cli.slug(name) + '.wav'), 'engine': r.engine,
                    'seconds': round(r.seconds, 2), 'rate': r.rate, 'notes': r.notes}
        return {'task': self.s.tasks.submit('speak', 'speak with %s' % name, run).id}

    def audio(self, q, aid):
        with self.s.lock:
            a = self.s.audio.get(aid)
        if a is None:
            raise ApiError(404, 'audio %s expired' % aid)
        return a[0], a[1], 'audio/wav'

    def file(self, q, fid):
        with self.s.lock:
            f = self.s.files.get(fid)
        if f is None or not os.path.isfile(f[0]):
            raise ApiError(404, 'file %s not found' % fid)
        return f[0], f[1], f[2]

    # ------------------------------------------------------------------ L&H
    def lh_voices(self, q) -> dict:
        voices = []
        for code, ent in sorted(cli.lh_voices().items()):
            voices.append({'code': code, 'language': ent['lang'],
                           'genders': [g for g in ('male', 'female') if ent.get(g)]})
        from ..lh.voicefont import VQ_FIELDS
        return {'voices': voices, 'effects': list(cli.LH_EFFECTS), 'vq_fields': list(VQ_FIELDS)}

    def lh_open(self, body) -> dict:
        spec = (body.get('voice') or '').strip()
        if not spec:
            raise ApiError(400, 'give "voice", e.g. lh:eng:male')
        if not cli.is_lh_spec(spec):
            spec = 'lh:' + spec
        vf = cli.load_lh(spec)
        e = LHEntry(vf, cli.lh_spec_name(vf.path))
        with self.s.lock:
            self.s.lh[e.id] = e
        return e.summary()

    def lh_get(self, q, lid) -> dict:
        return self.s.lh_entry(lid).summary()

    def lh_delete(self, q, lid) -> dict:
        with self.s.lock:
            if self.s.lh.pop(lid, None) is None:
                raise ApiError(404, 'no L&H voice %s' % lid)
        return {'deleted': lid}

    def lh_design(self, body, lid) -> dict:
        e = self.s.lh_entry(lid)
        d = body.get('design') or {}
        if not isinstance(d, dict):
            raise ApiError(400, '"design" must be an object')
        clean: Dict[str, Any] = {}
        for k, v in d.items():
            if k not in cli.LH_DESIGN_KEYS:
                raise ApiError(400, 'unknown L&H design field %r' % k)
            if v is None or (isinstance(v, (str, list)) and not v):
                continue
            clean[k] = v
        clean = cli.lh_check_design(clean)               # types and ranges of every field (cheap)
        test = e.vf.copy()
        light = {k: v for k, v in clean.items() if k not in ('formant_shift', 'formant_method', 'breathiness', 'gain_db')}
        cli.lh_apply_design(test, light)                 # validates the table edits against this voice right away
        if clean.get('breathiness') and not e.vf.codec_tables.enabled[4]:
            raise ApiError(400, '%s codes no aspiration (p4) parameter, so breathiness cannot be changed'
                           % os.path.basename(e.vf.path))
        with e.lock:
            e.design = clean
        return e.summary()

    def _lh_built(self, e: LHEntry, t: Task) -> Tuple[str, List[str]]:
        with e.lock:
            key = _dkey(e.design)
            if e.built_path and e.built_design == key and os.path.isfile(e.built_path):
                return e.built_path, []
            t.update(0.1, 'applying the design (a formant shift takes a few seconds)')
            vf = e.vf.copy()
            done = cli.lh_apply_design(vf, dict(e.design))
            t.update(0.5, 'writing the patched DLL')
            e.build_count += 1
            d = self.s.scratch('lh', e.id)
            stem = os.path.splitext(os.path.basename(e.vf.path))[0]
            p = vf.save(os.path.join(d, '%s_vf%d.dll' % (stem, e.build_count)))
            e.built_path, e.built_design = p, key
            return p, done

    def lh_build(self, body, lid) -> dict:
        e = self.s.lh_entry(lid)

        def run(t: Task):
            p, done = self._lh_built(e, t)
            return {'path': p, 'file': self.s.put_file(p, os.path.basename(e.vf.path), 'application/octet-stream'),
                    'changes': done, 'size': os.path.getsize(p)}
        return {'task': self.s.tasks.submit('lh-build', 'build %s' % e.spec, run).id}

    def lh_preview(self, body, lid) -> dict:
        from ..engines import lhharness
        e = self.s.lh_entry(lid)
        mode = body.get('mode') or 'phones'
        if mode not in ('phones', 'text', 'python'):
            raise ApiError(400, "mode must be phones, text or python")
        phones = (body.get('phones') or '').strip() or cli.lh_default_phones(e.vf)
        text = (body.get('text') or '').strip()
        if mode == 'text' and not text:
            raise ApiError(400, 'type some text')
        speaker = int(_num(body, 'speaker', 1, 1, 9, int))
        rate_step = int(_num(body, 'rate_step', 5, 1, 9, int))
        pitch_step = int(_num(body, 'pitch_step', 5, 1, 9, int))
        effect = cli.lh_effect_code(body.get('effect'))
        compare = bool(body.get('compare', True))

        def run(t: Task):
            res: Dict[str, Any] = {'mode': mode}
            if mode == 'python':
                from ..lh import synth as lsynth
                with e.lock:
                    vf = e.vf.copy()
                    cli.lh_apply_design(vf, dict(e.design))
                t.update(0.6, 'approximate python preview')
                pcm = lsynth.preview_phones(vf, phones, speaker=speaker)
                _need_audio(pcm, 'the python preview of %r' % phones)
                res['audio'] = self.s.put_audio(pcm, lsynth.SR, 'lh_preview.wav')
                if compare:
                    res['original'] = self.s.put_audio(lsynth.preview_phones(e.vf, phones, speaker=speaker), lsynth.SR,
                                                       'lh_original.wav')
                res['engine'] = 'python (approximate)'
                return res
            p, done = self._lh_built(e, t)
            res['changes'] = done
            t.update(0.7, 'rendering with the original DLL')
            if mode == 'phones':
                r = lhharness.render_phones(p, phones, speaker=speaker, rate=rate_step, pitch=pitch_step, effect=effect)
                _need_audio(r.pcm, 'the voice DLL, for the phones %r,' % phones)
                res['audio'] = self.s.put_audio(r.pcm, r.rate, 'lh_preview.wav')
                if compare:
                    r0 = lhharness.render_phones(e.vf.path, phones, speaker=speaker, rate=rate_step, pitch=pitch_step,
                                                 effect=effect)
                    res['original'] = self.s.put_audio(r0.pcm, r0.rate, 'lh_original.wav')
                res['engine'] = 'vfharness (original DLL)'
            else:
                pcm, rate = lhharness.render_text(p, text)
                _need_audio(pcm, 'the L&H engine, for %r,' % text, phones=False)
                res['audio'] = self.s.put_audio(pcm, rate, 'lh_preview.wav')
                if compare:
                    pcm0, rate0 = lhharness.render_text(e.vf.path, text)
                    res['original'] = self.s.put_audio(pcm0, rate0, 'lh_original.wav')
                res['engine'] = 'L&H TTS3000 via SAPI 4'
            return res
        return {'task': self.s.tasks.submit('lh-preview', 'preview %s' % e.spec, run).id}

    def lh_install(self, body, lid) -> dict:
        from .. import install
        e = self.s.lh_entry(lid)
        if not e.built_path or e.built_design != _dkey(e.design):
            raise ApiError(400, 'build the patched DLL first')
        plan = install.plan_install_lh(e.built_path, voice='%s/%s' % (e.vf.lang, e.vf.gender))
        res: Dict[str, Any] = {'plan': plan.describe(), 'ok': plan.ok, 'errors': plan.errors, 'warnings': plan.warnings}
        if plan.ok:
            d = self.s.scratch('scripts', e.id)
            stem = cli.slug(os.path.splitext(os.path.basename(e.vf.path))[0])
            sp = install.write_install_script(plan, os.path.join(d, 'install_%s.ps1' % stem))
            up = install.write_uninstall_script(plan, os.path.join(d, 'restore_%s.ps1' % stem))
            res['script'] = self.s.put_file(sp, ctype='text/plain')
            res['uninstall_script'] = self.s.put_file(up, ctype='text/plain')
            res['script_path'] = sp
        return res


# =============================================================================================
# HTTP plumbing
# =============================================================================================
class Handler(http.server.BaseHTTPRequestHandler):
    server_version = 'VoiceForgeStudio/' + __version__
    protocol_version = 'HTTP/1.1'
    api: Api = None            # type: ignore[assignment]   (set by make_server)
    studio: Studio = None      # type: ignore[assignment]

    def log_message(self, fmt, *args):            # route the access log through logging
        log.debug('%s %s', self.address_string(), fmt % args)

    # ---------------------------------------------------------------- responses
    def _send(self, status: int, body: bytes, ctype: str, extra: Optional[Dict[str, str]] = None) -> None:
        self.send_response(status)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def _json(self, status: int, obj: Any) -> None:
        self._send(status, json_bytes(obj), 'application/json; charset=utf-8')

    def _error(self, status: int, msg: str, problems: Optional[List[str]] = None) -> None:
        self._json(status, {'error': msg, 'problems': list(problems or [])})

    # ---------------------------------------------------------------- checks
    def _host_ok(self) -> bool:
        host = (self.headers.get('Host') or '').strip().lower()
        name = host.rsplit(':', 1)[0] if not host.startswith('[') else host.split(']')[0] + ']'
        return name in ('127.0.0.1', 'localhost', '[::1]', '') or name == self.server.server_address[0]

    def _token_ok(self, query: dict) -> bool:
        tok = self.headers.get('X-VoiceForge-Token') or query.get('t') or ''
        return secrets.compare_digest(str(tok), self.studio.token)

    # ---------------------------------------------------------------- dispatch
    def do_GET(self):
        self._handle('GET')

    def do_HEAD(self):
        self._handle('GET')

    def do_POST(self):
        self._handle('POST')

    def do_DELETE(self):
        self._handle('DELETE')

    def _handle(self, method: str) -> None:
        try:
            u = urllib.parse.urlsplit(self.path)
            path = urllib.parse.unquote(u.path)
            query = {k: v[-1] for k, v in urllib.parse.parse_qs(u.query).items()}
            if not self._host_ok():
                return self._error(403, 'requests must come from this computer (Host header)')
            if not path.startswith('/api/'):
                if method != 'GET':
                    return self._error(405, 'method not allowed')
                return self._static(path)
            if not self._token_ok(query):
                return self._error(403, 'missing or wrong Studio token (reload the page)')
            body = None
            if method == 'POST':
                n = int(self.headers.get('Content-Length') or 0)
                if n > MAX_BODY:
                    return self._error(413, 'request too large (%d MB max)' % (MAX_BODY // 2 ** 20))
                raw = self.rfile.read(n) if n else b''
                try:
                    body = json.loads(raw.decode('utf-8')) if raw else {}
                except ValueError:
                    return self._error(400, 'the request body is not JSON')
                if not isinstance(body, dict):
                    return self._error(400, 'the request body must be a JSON object')
            res = self.api.dispatch(method, path, query, body)
            if isinstance(res, tuple):
                data, name, ctype = res
                if isinstance(data, str):
                    with open(data, 'rb') as f:
                        data = f.read()
                disp = 'inline' if ctype.startswith('audio/') else 'attachment'
                return self._send(200, data, ctype, {'Content-Disposition': '%s; filename="%s"' % (disp, name.replace('"', ''))})
            return self._json(200, res)
        except ApiError as e:
            return self._error(e.status, str(e), e.problems)
        except VoiceForgeError as e:
            return self._error(400, str(e) or e.__class__.__name__, getattr(e, 'problems', None))
        except (ValueError, KeyError, OSError) as e:
            return self._error(400, cli._error_text(e))
        except (BrokenPipeError, ConnectionResetError):           # pragma: no cover - client went away
            return None
        except Exception as e:                                      # pragma: no cover - a bug
            log.error('request %s %s crashed:\n%s', method, self.path, traceback.format_exc())
            return self._error(500, 'internal error: %s: %s' % (e.__class__.__name__, e))

    def _static(self, path: str) -> None:
        if path in ('', '/', '/index.html'):
            p = os.path.join(STATIC_DIR, 'index.html')
            with open(p, encoding='utf-8') as f:
                html = f.read().replace('{{TOKEN}}', self.studio.token).replace('{{VERSION}}', __version__)
            return self._send(200, html.encode('utf-8'), 'text/html; charset=utf-8',
                              {'Content-Security-Policy': "default-src 'self'; img-src 'self' data: blob:; "
                                                          "media-src 'self' blob: data:; style-src 'self'; "
                                                          "script-src 'self'; connect-src 'self'"})
        if path == '/favicon.ico':
            return self._send(200, _FAVICON, 'image/svg+xml')
        if not path.startswith('/static/'):
            return self._error(404, 'not found')
        name = path[len('/static/'):]
        if not re.fullmatch(r'[A-Za-z0-9_.-]+', name):
            return self._error(404, 'not found')
        p = os.path.join(STATIC_DIR, name)
        if not os.path.isfile(p):
            return self._error(404, 'not found')
        with open(p, 'rb') as f:
            data = f.read()
        ctype = {'.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8',
                 '.html': 'text/html; charset=utf-8', '.svg': 'image/svg+xml'}.get(os.path.splitext(p)[1],
                                                                                    'application/octet-stream')
        return self._send(200, data, ctype)


_FAVICON = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="7" '
            b'fill="#3b5bdb"/><path d="M6 17h3l2-7 4 14 3-10 2 5h6" fill="none" stroke="#fff" stroke-width="2.4" '
            b'stroke-linecap="round" stroke-linejoin="round"/></svg>')


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = False


def make_server(host: str = '127.0.0.1', port: int = 0, work_dir: Optional[str] = None):
    """(httpd, studio) bound to host:port (0 = a free port); call ``httpd.serve_forever()``."""
    studio = Studio(work_dir)
    handler = type('StudioHandler', (Handler,), {'api': Api(studio), 'studio': studio})
    httpd = _Server((host, port), handler)
    return httpd, studio


def serve(host: str = '127.0.0.1', port: int = 0, open_browser: bool = True, work_dir: Optional[str] = None) -> None:
    """Run the Studio until Ctrl+C."""
    if host not in ('127.0.0.1', 'localhost', '::1'):
        log.warning('binding %s exposes the Studio beyond this computer; it is meant to stay local', host)
    httpd, studio = make_server(host, port, work_dir)
    url = 'http://%s:%d/' % ('127.0.0.1' if host in ('127.0.0.1', '0.0.0.0', 'localhost') else host, httpd.server_address[1])
    print('VoiceForge Studio %s running at %s  (Ctrl+C stops it)' % (__version__, url), flush=True)
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print('stopping VoiceForge Studio', flush=True)
    finally:
        httpd.server_close()
