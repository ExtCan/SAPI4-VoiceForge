r"""Character voices: one streamlined workflow for "make an MS Agent character voice" (ARCHITECTURE.md section 8).

1. pick an engine and a base voice (:func:`backends`, ``Backend.voices()``);
2. adjust pitch, speed, vocal-tract size, breathiness, voice quality and effects (:class:`CharacterVoice`,
   ``Backend.parameters()``);
3. type a line and preview it (``Backend.preview(cv, text)`` or :func:`preview`);
4. save it as a named character (:func:`save_character`, a ``.vfchar`` JSON file);
5. build it (:func:`build`): a patched voice DLL when the timbre changed, plus the MS Agent settings;
6. install it (``Backend.install_plan()`` -> :mod:`voiceforge.install`, an admin script) or just export the
   settings (:func:`agent_settings`).

Engines plug in as *backends* (:class:`Backend`): ``'tts3000'`` (L&H TTS3000, :mod:`voiceforge.lh.backend`) and
``'truvoice'`` (L&H TruVoice, :mod:`voiceforge.tv.backend`, when present).  :func:`backends` imports them
lazily; a backend module that is missing or fails to import is skipped (and logged), never fatal.

Example::

    from voiceforge import character as C
    cv = C.CharacterVoice('Grumpy wizard', 'tts3000', 'eng/male', pitch_semitones=-3, speed=0.9,
                          formant_shift=0.9, text_sample='You shall not pass!')
    pcm, rate = C.preview(cv, 'Hello there.')
    C.save_character(cv, 'wizard.vfchar')
    built = C.build(cv, 'out/wizard')          # {'files': [...], 'mode_guid': ..., 'agent': {...}, 'notes': [...]}

Extreme values (ARCHITECTURE 16, :mod:`voiceforge.limits`): with extreme mode on (or ``extreme=True`` passed to
the checks), the common fields accept the 'character.*' extreme ranges and the backends their engines' measured
extreme ranges. A character that uses such values records ``extreme: true`` when saved, and is checked with
the extreme ranges from then on. Values known to crash an engine build and preview (each render runs in its own
process) but :func:`install_plan` refuses them unless ``confirm_crash=2``.
"""
from __future__ import annotations

import copy
import datetime
import importlib
import json
import logging
import math
import os
import re
import threading
from dataclasses import asdict, dataclass, field, fields
from typing import Any, Protocol, runtime_checkable

import inspect

import numpy as np

from . import limits
from .errors import FormatError, ValidationError, VoiceForgeError

log = logging.getLogger('voiceforge.character')

#: ``format`` tag of a .vfchar file
FORMAT = 'voiceforge.character'
#: current .vfchar format version (files with a higher version are rejected)
FORMAT_VERSION = 1
#: file extension of saved characters
EXTENSION = '.vfchar'
#: the build result :func:`build` writes into the build folder
BUILD_FILE = 'build.json'
#: engines the contract knows (a backend may register others)
ENGINES = ('tts3000', 'truvoice')

#: validated ranges of the common fields with extreme mode off (a backend may narrow them further in
#: ``parameters()``); the extreme ranges are the 'character.<field>' limits of :mod:`voiceforge.limits`
RANGES = {
    'pitch_semitones': (-24.0, 24.0),
    'speed': (0.25, 4.0),
    'formant_shift': (0.5, 2.0),
    'breathiness': (-1.0, 1.0),
}

#: modules that register the built-in backends when imported (lazy, see :func:`backends`)
BACKEND_MODULES = {'tts3000': 'voiceforge.lh.backend', 'truvoice': 'voiceforge.tv.backend'}


@dataclass
class CharacterVoice:
    """A named character voice.  Engine-independent fields first; ``params`` holds engine-specific settings
    (see ``Backend.parameters(voice)`` for the keys, ranges and help texts).

    * ``engine`` 'tts3000' | 'truvoice';
    * ``voice`` the base voice id: tts3000 'eng/male', 'ged/female', ...; truvoice 'Adult Male #1' ..
      'Adult Female #2';
    * ``pitch_semitones`` relative to the base voice; ``speed`` a factor (1.2 = 20 % faster);
    * ``formant_shift`` vocal-tract scaling (>1 = smaller head / younger, <1 = bigger / deeper), when the
      engine supports it; ``breathiness`` 0..1;
    * ``effect`` an engine effect name or None; ``text_sample`` the line used for previews;
    * ``description`` free text (shown in lists and the GUI);
    * ``extreme`` True when the character uses values past the normal ranges (extreme mode, ARCHITECTURE 16):
      set when it is saved with such values; it is then checked with the extreme ranges."""
    name: str
    engine: str
    voice: str
    pitch_semitones: float = 0.0
    speed: float = 1.0
    formant_shift: float = 1.0
    breathiness: float = 0.0
    params: dict = field(default_factory=dict)
    effect: str | None = None
    text_sample: str = ''
    description: str = ''
    extreme: bool = False

    # -- validation / conversion ------------------------------------------------------------------------------
    def problems(self, extreme: bool | None = None) -> list[str]:
        """Engine-independent checks (types and ranges); ``[]`` when fine.  :func:`validate` adds the backend's
        own checks.  ``extreme`` (None = the switch of :mod:`voiceforge.limits`, else this character's own
        ``extreme`` record) widens the ranges to the 'character.*' extreme ranges."""
        ext = _extreme(self, extreme)
        p = []
        if not isinstance(self.name, str) or not self.name.strip():
            p.append('name must be a non-empty string')
        elif len(self.name) > 80 or any(ord(c) < 32 for c in self.name):
            p.append('name must be at most 80 printable characters')
        if not isinstance(self.engine, str) or not self.engine:
            p.append('engine must be a non-empty string (%s)' % ', '.join(ENGINES))
        if not isinstance(self.voice, str) or not self.voice:
            p.append('voice must be a non-empty string')
        for k, (lo, hi) in RANGES.items():
            v = getattr(self, k)
            if ext:
                lo, hi = limits.bounds('character.' + k, True)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                p.append('%s must be a number' % k)
            elif not lo <= v <= hi:
                p.append('%s %g outside %g..%g' % (k, v, lo, hi))
        if not isinstance(self.extreme, bool):
            p.append('extreme must be true or false')
        if not isinstance(self.params, dict):
            p.append('params must be a dict')
        else:
            try:
                json.dumps(self.params)
            except (TypeError, ValueError):
                p.append('params must be JSON-serialisable')
        if self.effect is not None and not isinstance(self.effect, str):
            p.append('effect must be a string or None')
        for k in ('text_sample', 'description'):
            if not isinstance(getattr(self, k), str):
                p.append('%s must be a string' % k)
        return p

    def to_dict(self) -> dict:
        d = asdict(self)
        d['params'] = copy.deepcopy(self.params)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> 'CharacterVoice':
        """Build from a dict (unknown keys are ignored with a log message; missing optional keys take their
        defaults).  Raises :class:`ValidationError` for missing required keys or invalid values."""
        if not isinstance(d, dict):
            raise ValidationError('a character must be a JSON object')
        names = {f.name for f in fields(cls)}
        missing = [k for k in ('name', 'engine', 'voice') if k not in d]
        if missing:
            raise ValidationError('character lacks %s' % ', '.join(missing))
        extra = sorted(set(d) - names - {'format', 'version', 'created', 'voiceforge'})
        if extra:
            log.info('ignoring unknown character keys: %s', ', '.join(extra))
        kw = {k: copy.deepcopy(v) for k, v in d.items() if k in names}
        for k in RANGES:
            if k in kw and isinstance(kw[k], int) and not isinstance(kw[k], bool):
                kw[k] = float(kw[k])
        if kw.get('params') is None:
            kw['params'] = {}
        cv = cls(**kw)
        prob = cv.problems()
        if prob:
            raise ValidationError('invalid character: ' + '; '.join(prob), prob)
        return cv

    def copy(self, **changes) -> 'CharacterVoice':
        """A deep copy with some fields replaced."""
        d = self.to_dict()
        d.update(changes)
        return CharacterVoice(**d)

    def param(self, key: str, default: Any = None) -> Any:
        return self.params.get(key, default)

    def uses_extreme(self) -> bool:
        """True when the character is accepted only in extreme mode, so a saved file must record ``extreme``:
        a common field past its normal range (:func:`voiceforge.limits.uses_extreme`), or backend settings that
        the backend refuses with extreme mode off and accepts in extreme mode (raw parameters such as a
        TruVoice F1 scale of +900 %, or a combination that crashes the engine). See :func:`backend_uses_extreme`."""
        vals = {k: getattr(self, k) for k in RANGES}
        try:
            if limits.uses_extreme('character', vals):
                return True
        except (TypeError, ValueError):
            pass
        return backend_uses_extreme(self)

    def is_neutral(self) -> bool:
        """True when nothing differs from the base voice (pitch, speed, timbre, params, effect)."""
        return (self.pitch_semitones == 0 and self.speed == 1 and self.formant_shift == 1 and self.breathiness == 0
                and not self.params and not self.effect)


@runtime_checkable
class Backend(Protocol):
    """An engine that can preview, build and install :class:`CharacterVoice` s (register with
    :func:`register_backend`)."""
    name: str

    def available(self) -> dict:
        """``{'ok': bool, 'why': str}`` (+ any details) -- whether previews / builds can run here."""
        ...

    def voices(self) -> list[dict]:
        """Base voices: ``[{id, label, language, gender, default_pitch_hz, ...}]``."""
        ...

    def parameters(self, voice: str) -> list[dict]:
        """Editable parameters for a base voice: ``[{key, label, min, max, default, unit, help, ...}]``.  A key
        that names a :class:`CharacterVoice` field ('pitch_semitones', 'speed', 'formant_shift', 'breathiness',
        'effect') edits that field, any other key lives in ``params``."""
        ...

    def preview(self, cv: CharacterVoice, text: str) -> tuple[np.ndarray, int]:
        """Render ``text`` as the character would sound when built and installed: (int16 PCM, rate)."""
        ...

    def build(self, cv: CharacterVoice, out_dir: str) -> dict:
        """Build into ``out_dir``: ``{'files': [...], 'mode_guid': '{...}', 'agent': {...}, 'notes': [...]}``."""
        ...

    def install_plan(self, cv: CharacterVoice, built: dict):
        """A :class:`voiceforge.install.InstallPlan` for a :meth:`build` result (None when nothing has to be
        installed)."""
        ...


_BACKENDS: dict[str, Backend] = {}
_TRIED: set[str] = set()
_IMPORT_ERRORS: dict[str, str] = {}
_LOAD_LOCK = threading.RLock()


def register_backend(name: str, backend: Backend, replace: bool = True) -> None:
    """Make ``backend`` available as engine ``name``.  ``replace=False`` keeps an already registered one."""
    if not isinstance(name, str) or not re.fullmatch(r'[a-z][a-z0-9_]*', name):
        raise ValidationError('backend name must be lower-case letters, digits and _: %r' % name)
    for attr in ('available', 'voices', 'parameters', 'preview', 'build', 'install_plan'):
        if not callable(getattr(backend, attr, None)):
            raise ValidationError('backend %r lacks the method %s()' % (name, attr))
    if not replace and name in _BACKENDS:
        return
    _BACKENDS[name] = backend


def unregister_backend(name: str) -> None:
    _BACKENDS.pop(name, None)


def _load_builtin(name: str) -> None:
    mod = BACKEND_MODULES.get(name)
    if not mod or name in _TRIED:
        return
    _TRIED.add(name)
    try:
        m = importlib.import_module(mod)
    except ImportError as e:
        missing = getattr(e, 'name', None)
        if isinstance(e, ModuleNotFoundError) and missing and mod.startswith(missing):
            log.debug('backend %s: module %s not present', name, mod)
        else:
            log.warning('backend %s: importing %s failed: %s', name, mod, e)
        _IMPORT_ERRORS[name] = str(e)
        return
    except Exception as e:                          # noqa: BLE001 - a broken plug-in must not break the rest
        log.warning('backend %s: importing %s failed: %s', name, mod, e)
        _IMPORT_ERRORS[name] = '%s: %s' % (type(e).__name__, e)
        return
    if name not in _BACKENDS:
        # the module may expose BACKEND / get_backend() instead of registering itself
        b = getattr(m, 'BACKEND', None)
        if b is None and callable(getattr(m, 'get_backend', None)):
            try:
                b = m.get_backend()
            except Exception as e:                  # noqa: BLE001
                log.warning('backend %s: get_backend() failed: %s', name, e)
                _IMPORT_ERRORS[name] = str(e)
                return
        if b is not None:
            try:
                register_backend(name, b, replace=False)
            except ValidationError as e:
                log.warning('backend %s: %s', name, e)
                _IMPORT_ERRORS[name] = str(e)


def backends() -> dict[str, Backend]:
    """All registered backends by engine name (imports the built-in ones on first use)."""
    with _LOAD_LOCK:
        for name in list(BACKEND_MODULES):
            _load_builtin(name)
        return dict(_BACKENDS)


def backend_errors() -> dict[str, str]:
    """Why a built-in backend is missing: ``{engine: message}`` (after :func:`backends`)."""
    backends()
    return {k: v for k, v in _IMPORT_ERRORS.items() if k not in _BACKENDS}


def get_backend(engine: str) -> Backend:
    """The backend of ``engine``; raises :class:`ValidationError` naming the known engines."""
    b = backends().get(engine)
    if b is None:
        why = _IMPORT_ERRORS.get(engine)
        raise ValidationError('no character backend for engine %r%s (available: %s)' % (
            engine, ' (%s)' % why if why else '', ', '.join(sorted(_BACKENDS)) or 'none'))
    return b


def _extreme(cv: Any, extreme: bool | None) -> bool:
    """Extreme mode for ``cv``: ``extreme`` when given, else the switch, else the character's own record."""
    if extreme is not None:
        return bool(extreme)
    return limits.extreme() or getattr(cv, 'extreme', False) is True


def backend_uses_extreme(cv: CharacterVoice) -> bool:
    """True when ``cv``'s engine settings need extreme mode. Asks the backend: its own ``uses_extreme(cv)``
    when it has one, else whether its ``validate(cv, extreme=False)`` reports problems that
    ``validate(cv, extreme=True)`` does not. Without a backend (engine not available here) the raw ``params``
    are judged by their ``'<engine>.<param>'`` limits (:func:`voiceforge.limits.uses_extreme`)."""
    try:
        b = get_backend(cv.engine)
    except (VoiceForgeError, ImportError):
        b = None
    if b is not None:
        own = getattr(b, 'uses_extreme', None)
        if callable(own):
            try:
                return bool(own(cv))
            except (VoiceForgeError, TypeError, ValueError, KeyError) as e:
                log.info('%s backend could not tell whether %r needs extreme mode: %s', cv.engine, cv.name, e)
        check = getattr(b, 'validate', None)
        try:
            takes = callable(check) and 'extreme' in inspect.signature(check).parameters
        except (TypeError, ValueError):
            takes = False
        if takes:
            try:
                normal = list(check(cv, extreme=False))
                return bool(normal) and len(list(check(cv, extreme=True))) < len(normal)
            except (VoiceForgeError, TypeError, ValueError, KeyError) as e:
                log.info('%s backend could not validate %r: %s', cv.engine, cv.name, e)
    raw = {k: v for k, v in (cv.params or {}).items()
           if isinstance(k, str) and isinstance(cv.engine, str) and limits.has('%s.%s' % (cv.engine, k))}
    try:
        return bool(raw) and limits.uses_extreme(cv.engine, raw)
    except (TypeError, ValueError):
        return False


def _call(fn: Any, *args: Any, **kw: Any) -> Any:
    """``fn(*args, **kw)`` without the keywords ``fn`` does not take (backends of round 2 know no ``extreme``
    or ``confirm_crash``)."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        params = {}
    if not any(x.kind == inspect.Parameter.VAR_KEYWORD for x in params.values()):
        kw = {k: v for k, v in kw.items() if k in params}
    return fn(*args, **kw)


def validate(cv: CharacterVoice, extreme: bool | None = None) -> list[str]:
    """All problems of ``cv``: the common checks plus the backend's (``Backend.validate(cv)`` when it has one,
    and the base voice must be one of ``Backend.voices()``).  ``extreme`` as in :meth:`CharacterVoice.problems`
    (passed on to backends that take it; the others follow the switch)."""
    p = cv.problems(extreme)
    if p:
        return p
    try:
        b = get_backend(cv.engine)
    except ValidationError as e:
        return [str(e)]
    if callable(getattr(b, 'validate', None)):
        p += list(_call(b.validate, cv, extreme=extreme))
    else:
        ids = {v.get('id') for v in b.voices()}
        if ids and cv.voice not in ids:
            p.append('unknown %s voice %r' % (cv.engine, cv.voice))
    return p


def _require_valid(cv: CharacterVoice, extreme: bool | None = None) -> Backend:
    p = validate(cv, extreme)
    if p:
        raise ValidationError('invalid character %r: %s' % (getattr(cv, 'name', '?'), '; '.join(p)), p)
    return get_backend(cv.engine)


def preview(cv: CharacterVoice, text: str | None = None, extreme: bool | None = None) -> tuple[np.ndarray, int]:
    """Render ``text`` (default: ``cv.text_sample``, else a stock line) with the character's backend.  Crash-tier
    values are allowed in extreme mode: the render runs in its own process, so a crash only fails it."""
    b = _require_valid(cv, extreme)
    text = text if text is not None and text.strip() else (cv.text_sample or default_text(cv))
    return _call(b.preview, cv, text, extreme=extreme)


def build(cv: CharacterVoice, out_dir: str, extreme: bool | None = None) -> dict:
    """Build the character into ``out_dir`` (created) and also save the character there (``<name>.vfchar``),
    the MS Agent settings (``agent.json``) and the build result (``build.json``, read back by the CLI's
    ``character install``).  Returns the backend's result with ``agent`` and ``character_file`` filled in (and
    ``extreme`` / ``tier`` when the backend reports them; crash-tier characters build for WAV export and testing,
    :func:`install_plan` refuses them unless confirmed twice)."""
    b = _require_valid(cv, extreme)
    # absolute, so that build.json and every path in the result work from any current folder
    out_dir = os.path.abspath(os.fspath(out_dir))
    check_output_dir(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    built = dict(_call(b.build, cv, out_dir, extreme=extreme))
    if _extreme(cv, extreme) and (cv.uses_extreme() or
                                  limits.rank(built.get('tier', 'ok')) >= limits.rank('extreme')):
        cv = cv.copy(extreme=True)            # the saved character records that it needs extreme mode
    built.setdefault('files', [])
    built.setdefault('notes', [])
    built['agent'] = agent_settings(cv, built)
    char_path = os.path.join(out_dir, slug(cv.name) + EXTENSION)
    save_character(cv, char_path)
    agent_path = os.path.join(out_dir, 'agent.json')
    with open(agent_path, 'w', encoding='utf-8') as f:
        json.dump(built['agent'], f, indent=1, ensure_ascii=False)
    for p in (char_path, agent_path):
        if p not in built['files']:
            built['files'].append(p)
    built['character_file'] = os.path.basename(char_path)
    built['engine'] = cv.engine
    with open(os.path.join(out_dir, BUILD_FILE), 'w', encoding='utf-8') as f:
        json.dump(built, f, indent=1, ensure_ascii=False, default=str)
    return built


def check_output_dir(out_dir) -> None:
    """Refuse to write build results into Windows or Program Files folders (only install scripts, run by the
    user as administrator, put files there).  Raises :class:`ValidationError`."""
    if os.name != 'nt':
        return
    p = os.path.normcase(os.path.abspath(os.fspath(out_dir)))
    for k in ('SystemRoot', 'windir', 'ProgramFiles', 'ProgramFiles(x86)', 'ProgramW6432'):
        r = os.environ.get(k)
        if r and (p + os.sep).startswith(os.path.normcase(os.path.abspath(r)).rstrip(os.sep) + os.sep):
            raise ValidationError('refusing to build into the system folder %s; build into a folder of your own '
                                  'and install with the generated script' % r)


def install_plan(cv: CharacterVoice, built: dict, confirm_crash: int = 0):
    """The backend's install plan for a :func:`build` result (None when nothing needs installing).

    A build with crash-tier values (``built['tier'] == 'crash'``, or the backend's own check) gets a plan error,
    so no install script is written, unless ``confirm_crash=2``: the user confirmed twice (ARCHITECTURE 16)."""
    plan = _call(get_backend(cv.engine).install_plan, cv, built, confirm_crash=confirm_crash)
    if plan is not None and built.get('tier') == 'crash' and hasattr(plan, 'errors'):
        crash = list(built.get('crash') or ['the build reports crash-tier values'])
        errs = limits.require_crash_confirmation(crash, confirm_crash, 'the character %r' % cv.name)
        # the backend's planner usually reported the same values already (its own crash check of the file)
        already = any('confirm_crash=%d' % limits.CRASH_CONFIRMATIONS in e for e in plan.errors)
        for e in errs:
            if not already and e not in plan.errors:
                plan.errors.append(e)
    return plan


#: preview lines per TTS3000 language code (original; Japanese, Korean and Russian as escapes)
DEFAULT_TEXTS = {
    'eng': 'Hello! I am your new character voice.',
    'ged': 'Hallo! Ich bin deine neue Stimme.', 'frf': 'Bonjour! Je suis ta nouvelle voix.',
    'spe': 'Hola! Soy tu nueva voz.', 'iti': 'Ciao! Sono la tua nuova voce.',
    'dun': 'Hallo! Ik ben je nieuwe stem.',
    # "Hello! I am your new voice."
    'jpj': '\u3053\u3093\u306b\u3061\u306f\uff01\u79c1\u306f\u3042\u306a\u305f\u306e\u65b0\u3057\u3044\u58f0\u3067'
           '\u3059\u3002',
    'kok': '\uc548\ub155\ud558\uc138\uc694! \uc800\ub294 \ub2f9\uc2e0\uc758 \uc0c8 \ubaa9\uc18c\ub9ac\uc785\ub2c8\ub2e4.',
    'rur': '\u041f\u0440\u0438\u0432\u0435\u0442! \u042f \u0442\u0432\u043e\u0439 \u043d\u043e\u0432\u044b\u0439 '
           '\u0433\u043e\u043b\u043e\u0441.',
}


def default_text(cv: CharacterVoice | None = None, lang: str | None = None) -> str:
    """A short line in the character's language for previews (``lang`` a TTS3000 language code or name overrides
    the character's).  English for TruVoice and unknown languages."""
    if lang is None and cv is not None and cv.engine == 'tts3000' and isinstance(cv.voice, str):
        lang = cv.voice.replace('\\', '/').replace('-', '/').split('/')[0].strip()
    code = (lang or '').lower()
    if code and code not in DEFAULT_TEXTS:
        try:
            from .lh import runtime
            code = runtime.language(code).code
        except (ImportError, VoiceForgeError):
            code = ''
    return DEFAULT_TEXTS.get(code, DEFAULT_TEXTS['eng'])


def slug(name: str) -> str:
    """A file-name-safe version of a character name."""
    s = re.sub(r'[^A-Za-z0-9._-]+', '_', name.strip()).strip('._')
    return s[:60] or 'character'


# ------------------------------------------------------------------------------------------- MS Agent settings
def agent_settings(cv: CharacterVoice, built: dict | None = None) -> dict:
    """How to use the character in MS Agent.

    Returns ``{'TTSModeID', 'mode_name', 'Pitch', 'Speed', 'tags', 'vbscript', 'jscript', 'acs', 'notes'}``:

    * ``TTSModeID`` the SAPI 4 mode GUID to put in the character (``Character.TTSModeID`` at run time, or the
      character's TTS mode in the Agent Character Editor);
    * ``Pitch`` / ``Speed`` the SAPI values for the .acs voice settings (``None`` = leave the engine default);
    * ``tags`` a prefix of SAPI control tags (``\\Pit=..\\ \\Spd=..\\ ``, separated by spaces) that gives the
      same pitch / speed steps when the .acs cannot be edited (put it at the start of each ``Speak`` text).  It
      is given at the engine defaults too, because a stock .acs (Merlin, Peedy, ...) stores Pitch / Speed values
      of its own.  The .acs values are exact; with the tags the L&H engines can time the sentence slightly
      differently;
    * ``vbscript`` / ``jscript`` ready-to-run snippets.

    The backend computes the engine-specific part (``Backend.agent_settings(cv, built)`` when it has one;
    otherwise ``built['agent']`` or ``built['mode_guid']``)."""
    b = None
    try:
        b = get_backend(cv.engine)
    except ValidationError:
        pass
    base: dict = {}
    if b is not None and callable(getattr(b, 'agent_settings', None)):
        base = dict(b.agent_settings(cv, built))
    elif built and isinstance(built.get('agent'), dict):
        base = dict(built['agent'])
    if built and built.get('mode_guid') and not base.get('TTSModeID'):
        base['TTSModeID'] = built['mode_guid']
    guid = base.get('TTSModeID')
    pitch, speed = base.get('Pitch'), base.get('Speed')
    tags = base.get('tags')
    if tags is None:
        tags = ''.join(t for t in ('\\Pit=%d\\ ' % pitch if pitch else '', '\\Spd=%d\\ ' % speed if speed else ''))
    out = {
        'character': cv.name, 'engine': cv.engine, 'voice': cv.voice,
        'TTSModeID': guid, 'mode_name': base.get('mode_name'),
        'Pitch': pitch, 'Speed': speed, 'tags': tags,
        'acs': {'tts_mode_id': guid, 'pitch': pitch, 'speed': speed},
        'notes': list(base.get('notes', [])),
    }
    if guid:
        out['vbscript'] = _snippet(guid, tags, 'vbscript')
        out['jscript'] = _snippet(guid, tags, 'jscript')
    else:
        out['notes'].append('no TTS mode GUID yet: build the character first')
    return out


def _snippet(guid: str, tags: str, language: str) -> str:
    """MS Agent example code using ``guid`` and the tag prefix."""
    line = (tags + 'Hello! This is my new voice.').replace('"', "'")
    if language == 'vbscript':
        return ('Set agent = CreateObject("Agent.Control.2")\n'
                'agent.Connected = True\n'
                'agent.Characters.Load "Merlin", "merlin.acs"\n'
                'Set ch = agent.Characters("Merlin")\n'
                'ch.TTSModeID = "%s"\n'
                'ch.Show\n'
                'ch.Speak "%s"\n') % (guid, line)
    line_js = line.replace('\\', '\\\\')
    return ('var agent = new ActiveXObject("Agent.Control.2");\n'
            'agent.Connected = true;\n'
            'agent.Characters.Load("Merlin", "merlin.acs");\n'
            'var ch = agent.Characters("Merlin");\n'
            'ch.TTSModeID = "%s";\n'
            'ch.Show();\n'
            'ch.Speak("%s");\n') % (guid, line_js)


# ------------------------------------------------------------------------------------------------ .vfchar files
def character_to_json(cv: CharacterVoice) -> dict:
    """The JSON document of a .vfchar file (format tag + version + the character)."""
    from . import __version__ as vf_version
    d = {'format': FORMAT, 'version': FORMAT_VERSION, 'voiceforge': vf_version,
         'created': datetime.datetime.now().isoformat(timespec='seconds')}
    d.update(cv.to_dict())
    return d


def save_character(cv: CharacterVoice, path) -> str:
    """Write ``cv`` as a ``.vfchar`` JSON file (UTF-8; the extension is added when missing).  Returns the path.
    Raises :class:`ValidationError` when the character is invalid (common checks only, so a character of an
    engine that is not available here can still be saved)."""
    prob = cv.problems()
    if prob:
        raise ValidationError('invalid character: ' + '; '.join(prob), prob)
    if not cv.extreme and cv.uses_extreme():
        cv = cv.copy(extreme=True)           # record it: the file needs extreme mode to load again
    path = os.fspath(path)
    if not os.path.splitext(path)[1]:
        path += EXTENSION
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(character_to_json(cv), f, indent=1, ensure_ascii=False)
        f.write('\n')
    os.replace(tmp, path)
    return path


def character_from_json(doc: dict) -> CharacterVoice:
    """Parse a .vfchar document (see :func:`character_to_json`)."""
    if not isinstance(doc, dict):
        raise FormatError('a .vfchar file holds a JSON object')
    fmt = doc.get('format', FORMAT)
    if fmt != FORMAT:
        raise FormatError('not a VoiceForge character file (format %r)' % fmt)
    ver = doc.get('version', 1)
    if not isinstance(ver, int) or ver < 1:
        raise FormatError('invalid .vfchar version %r' % ver)
    if ver > FORMAT_VERSION:
        raise FormatError('.vfchar version %d is newer than this VoiceForge understands (%d); update VoiceForge'
                          % (ver, FORMAT_VERSION))
    return CharacterVoice.from_dict(doc)


def load_character(path) -> CharacterVoice:
    """Read a ``.vfchar`` file.  Raises :class:`FormatError` for files that are not characters or too new,
    :class:`ValidationError` for invalid content."""
    path = os.fspath(path)
    try:
        with open(path, 'r', encoding='utf-8-sig') as f:
            doc = json.load(f)
    except OSError as e:
        raise VoiceForgeError('cannot read %s: %s' % (path, e)) from e
    except ValueError as e:
        raise FormatError('%s is not valid JSON: %s' % (path, e)) from e
    return character_from_json(doc)


def list_characters(folder) -> list[dict]:
    """``[{path, name, engine, voice, description, error?}]`` for every .vfchar in ``folder``."""
    out = []
    folder = os.fspath(folder)
    if not os.path.isdir(folder):
        return out
    for fn in sorted(os.listdir(folder)):
        if not fn.lower().endswith(EXTENSION):
            continue
        p = os.path.join(folder, fn)
        try:
            cv = load_character(p)
            out.append({'path': p, 'name': cv.name, 'engine': cv.engine, 'voice': cv.voice,
                        'description': cv.description})
        except VoiceForgeError as e:
            out.append({'path': p, 'name': os.path.splitext(fn)[0], 'error': str(e)})
    return out


def presets(engine: str | None = None, voice: str | None = None, strict: bool = False) -> list[dict]:
    """Ready-made characters of the backends that provide ``presets(voice)``: ``[{id, label, description,
    character: CharacterVoice}]``.  ``voice`` filters by base voice or language (e.g. 'ged/male', 'ged').

    A backend that fails (e.g. it does not know ``voice``) is skipped with a log message.  With ``strict`` a
    :class:`ValidationError` naming the reasons is raised instead when no backend returned a preset but some
    failed (an unknown language or voice), and when ``engine`` names no backend."""
    out = []
    errors = []
    found = False
    for name, b in sorted(backends().items()):
        if engine and name != engine:
            continue
        found = True
        fn = getattr(b, 'presets', None)
        if callable(fn):
            try:
                out += list(fn(voice))
            except VoiceForgeError as e:
                (log.debug if strict else log.warning)('presets of %s: %s', name, e)
                errors.append('%s: %s' % (name, e))
    if strict and engine and not found:
        get_backend(engine)                                   # raises, naming the known engines
    if strict and not out and errors:
        raise ValidationError('no presets%s (%s)' % (' for %r' % voice if voice else '', '; '.join(errors)), errors)
    return out
