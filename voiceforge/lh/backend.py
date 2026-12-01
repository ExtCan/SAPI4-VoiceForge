r"""The ``'tts3000'`` character backend (:mod:`voiceforge.character`): L&H TTS3000 character voices.

How a :class:`~voiceforge.character.CharacterVoice` maps onto the engine:

* **settings-only characters** (``params['mode']`` 'settings', or 'auto' when only pitch / speed change and they
  fit the engine's steps): the stock voice is used unchanged and MS Agent gets SAPI pitch / speed values.  The
  TTS3000 SAPI wrapper turns those into 9 steps per voice (pitch: 2 semitones per step, 3 for Japanese
  (:func:`step_semitones`); speed: durations x (13 - step) / 8, i.e. 0.67x .. 2x), using LHSAPI30's own tables
  (:data:`SAPI_STEP_TABLES`).  Nothing to install.
* **DLL characters** (any timbre change, or ``mode`` 'dll'): :mod:`voiceforge.lh.design` builds a patched copy of
  the voice DLL with everything baked into speaker preset 1 -- pitch (quarter-semitone resolution), speed, the
  chosen speaker preset, voice quality, intonation range, formant shift, breathiness, level.  It replaces the
  stock voice of that language and gender when installed (an admin script, :func:`voiceforge.install.
  plan_install_lh`), so MS Agent's default pitch / speed give exactly the designed voice.  The level is matched
  to the stock voice automatically (``params['level_match']``), then ``params['loudness_db']`` applies.

Previews render through the original engine: ``tools/lhtext`` (the pack's TTS3000 runtime, no registry, no
installation; bit-identical to the installed engine), else the installed engine through SAPI 4.  Patched DLLs
are cached in ``<work_dir>/lhcache``.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import shutil
import threading

import numpy as np

from .. import paths
from ..errors import EngineError, ValidationError, VoiceForgeError
from . import design as D
from . import presets as P
from . import runtime as R
from .voicefont import VoiceFont

log = logging.getLogger('voiceforge.lh.backend')

ENGINE = 'tts3000'
#: SAPI 4 pitch / speed tables of the TTS3000 SAPI wrapper (generated from the pack's Lhsapi30.dll, tables at
#: VA 0x1003b858 / 0x1003ba08 (pitch, female / male) and 0x1003bd68 / 0x1003bbb8 (speed); see
#: docs/formats/lh-truvoice.md section 13.4).  SAPI value v -> step = 1 + the first index i with table[i] >= v
#: (9 when none); table[4] is the engine default.  {lang: {gender: (pitch[9], speed[9])}}
SAPI_STEP_TABLES = {
    'eng': {'female': ((130, 140, 150, 160, 170, 180, 190, 200, 210), (120, 130, 145, 160, 180, 200, 230, 275, 330)), 'male': ((65, 70, 75, 80, 85, 90, 95, 100, 105), (120, 130, 145, 160, 180, 200, 230, 275, 330))},
    'ged': {'female': ((130, 135, 140, 150, 160, 170, 180, 190, 200), (92, 100, 108, 118, 131, 152, 173, 200, 237)), 'male': ((65, 70, 75, 80, 85, 90, 95, 100, 110), (86, 93, 101, 110, 122, 141, 160, 186, 220))},
    'frf': {'female': ((126, 133, 141, 150, 159, 168, 178, 189, 200), (106, 116, 127, 141, 156, 178, 206, 246, 298)), 'male': ((63, 67, 71, 75, 79, 84, 89, 94, 100), (106, 116, 127, 141, 156, 178, 206, 246, 298))},
    'iti': {'female': ((131, 140, 148, 157, 165, 176, 186, 196, 206), (130, 140, 150, 160, 170, 180, 190, 200, 210)), 'male': ((70, 73, 76, 81, 85, 91, 97, 103, 108), (130, 140, 150, 160, 170, 180, 190, 200, 210))},
    'dun': {'female': ((130, 139, 148, 157, 165, 174, 185, 196, 206), (81, 87, 94, 103, 114, 132, 150, 173, 204)), 'male': ((68, 72, 76, 81, 86, 91, 96, 102, 109), (81, 87, 94, 103, 114, 132, 150, 173, 204))},
    'spe': {'female': ((141, 149, 158, 168, 178, 188, 200, 211, 223), (95, 104, 112, 123, 136, 150, 172, 199, 225)), 'male': ((79, 84, 89, 94, 100, 105, 112, 118, 125), (95, 104, 112, 123, 136, 150, 172, 199, 225))},
    'kok': {'female': ((160, 170, 180, 190, 200, 210, 220, 230, 250), (67, 73, 80, 89, 100, 114, 133, 160, 200)), 'male': ((80, 85, 90, 100, 105, 110, 115, 120, 130), (67, 73, 80, 89, 100, 114, 133, 160, 200))},
    'jpj': {'female': ((130, 140, 150, 160, 170, 180, 190, 200, 210), (95, 105, 115, 125, 140, 165, 190, 225, 270)), 'male': ((75, 81, 87, 93, 100, 102, 109, 115, 123), (95, 105, 115, 125, 140, 165, 190, 225, 270))},
    'rur': {'female': ((125, 133, 141, 149, 158, 168, 178, 188, 200), (80, 91, 102, 113, 128, 146, 167, 191, 218)), 'male': ((68, 70, 74, 79, 84, 89, 94, 100, 105), (80, 91, 102, 113, 128, 146, 167, 191, 218))},
}
#: speed factor of each tune step (durations x (13 - step) / 8): 0.67 .. 2.0
STEP_SPEED = {a: 8.0 / (13 - a) for a in range(1, 10)}
#: pitch-table indices (48 per octave) that one tune pitch step moves the voice.  Every voice adds 8 x (step - 5)
#: to its period-table index (spec 5.2).  The Japanese voices also hand the step to their intonation model, which
#: adds 4 x (step - 5) more to every intonation target (Jpjvm160.dll, VA 0x64a68bad), so a Japanese step is 12
#: indices = 3 semitones.  Measured F0 per step (all 18 voices, docs/formats/lh-truvoice.md 13.4): 1.85-2.18
#: semitones, Japanese 2.85-3.03.
STEP_INDICES = {'jpj': 12}
_STEP_INDICES_DEFAULT = 8
#: pitch of each tune step, semitones relative to step 5, for every language except Japanese (see
#: :func:`step_semitones`, which knows the language)
STEP_SEMITONES = {b: 2.0 * (b - 5) for b in range(1, 10)}
#: how close pitch / speed must be to a step for a settings-only character (semitones / relative speed)
SETTINGS_TOLERANCE = (0.5, 0.03)
#: the fastest speed a patched voice DLL takes (rate offset 3 of the voice: with a larger offset MS Agent's speed
#: step 9 would give zero-length phones, spec 5.1); settings-only characters reach engine step 9 = 2.0
DLL_MAX_SPEED = D.RANGES['speed'][1]
#: speed range of TTS3000 characters (settings only above :data:`DLL_MAX_SPEED`)
SPEED_RANGE = (0.5, STEP_SPEED[9])
#: the params keys of this backend and their (min, max, default)
PARAMS = {
    'mode': None, 'speaker': (1, 9, 1), 'intonation': (0.0, 2.0, 1.0), 'gain_db': (-12.0, 12.0, 0.0),
    'loudness_db': (-12.0, 12.0, 0.0), 'level_match': None, 'preset': None,
}
VQ_PARAMS = {'vq_' + k: v for k, v in D.VQ_RANGES.items()}
MODES = ('auto', 'settings', 'dll')
_CACHE_MAX = 48


def _voice_id(code: str, gender: str) -> str:
    return '%s/%s' % (code, gender)


def parse_voice(voice: str) -> tuple[str, str]:
    """('eng', 'male') from 'eng/male' (also 'eng-male', 'German female', 'de/female', 'en-GB/male', 'British
    English/female')."""
    v = str(voice).strip().replace('\\', '/')
    m = re.match(r'^(.*?)[/\s-]+(male|female)$', v, re.IGNORECASE)
    if not m or not m.group(1).strip():
        if m or not re.search(r'[/\s-]', v):
            raise ValidationError("TTS3000 voices are 'language/gender', e.g. 'eng/male' (not %r)" % voice)
        raise ValidationError("TTS3000 voice gender must be 'male' or 'female' (in %r)" % voice)
    try:
        code = R.language(m.group(1).strip()).code
    except EngineError as e:
        raise ValidationError(str(e)) from None
    return code, m.group(2).lower()


def sapi_value(lang: str, gender: str, kind: str, step: int) -> int:
    """The SAPI 4 pitch ('pitch') or speed ('speed') value that the TTS3000 wrapper maps to ``step`` 1..9."""
    t = SAPI_STEP_TABLES[lang][gender][0 if kind == 'pitch' else 1]
    return int(t[int(step) - 1])


def sapi_step(lang: str, gender: str, kind: str, value: float) -> int:
    """The step 1..9 the wrapper uses for SAPI ``value`` (LHSAPI30 sub_10023d5f)."""
    t = SAPI_STEP_TABLES[lang][gender][0 if kind == 'pitch' else 1]
    for i, v in enumerate(t):
        if v >= value:
            return i + 1
    return 9


def sapi_tags(pitch: int | None, speed: int | None) -> str:
    """SAPI 4 control tags for a Speak text, separated by spaces (the L&H SAPI wrapper misreads a ``\\\\`` between
    two tags: ``\\Pit=180\\\\Spd=152\\`` speaks "Spd=152" instead of setting the speed)."""
    t = ''
    if pitch:
        t += '\\Pit=%d\\ ' % int(pitch)
    if speed:
        t += '\\Spd=%d\\ ' % int(speed)
    return t


def semitones_per_step(lang: str) -> float:
    """Semitones one tune pitch step moves a voice of language ``lang`` (2.0; Japanese 3.0, see
    :data:`STEP_INDICES`)."""
    return STEP_INDICES.get(lang, _STEP_INDICES_DEFAULT) / 4.0


def step_semitones(lang: str, step: int) -> float:
    """Pitch of tune step ``step`` 1..9 relative to step 5, in semitones, for language ``lang``."""
    return semitones_per_step(lang) * (int(step) - 5)


def nearest_steps(pitch_semitones: float, speed: float, lang: str = 'eng') -> tuple[int, int, float, float]:
    """(speed step, pitch step, pitch error in semitones, relative speed error) for the nearest tune steps of a
    voice of language ``lang``."""
    b = int(max(1, min(9, round(5 + pitch_semitones / semitones_per_step(lang)))))
    a = min(STEP_SPEED, key=lambda k: abs(math.log(STEP_SPEED[k] / speed)))
    return a, b, pitch_semitones - step_semitones(lang, b), STEP_SPEED[a] / speed - 1.0


def _active_rms(pcm: np.ndarray, rate: int) -> float:
    """RMS over the 20 ms frames within 35 dB of the loudest one (speech level without the pauses)."""
    x = np.asarray(pcm, float)
    n = max(1, int(0.02 * rate))
    m = len(x) // n
    if m == 0:
        return float(np.sqrt((x ** 2).mean())) if len(x) else 0.0
    e = (x[:m * n].reshape(m, n) ** 2).mean(axis=1)
    keep = e >= e.max() * 10 ** (-35 / 10.0)
    return float(np.sqrt(e[keep].mean())) if keep.any() else 0.0


class TTS3000Backend:
    """L&H TTS3000 character voices (see the module doc).  Thread-safe for concurrent previews."""
    name = ENGINE

    def __init__(self, cache_dir: str | None = None):
        self._cache_dir = cache_dir
        self._lock = threading.RLock()
        self._voices: list[dict] | None = None
        self._stock_level: dict = {}
        self._vf_cache: dict = {}

    # ------------------------------------------------------------------------------------------ discovery
    def available(self) -> dict:
        from ..engines import lhharness as H
        langs = R.available_languages()
        if not langs:
            return {'ok': False, 'why': 'the extracted pack has no L&H TTS3000 language folders (lhtts*); set '
                                        'VOICEFORGE_PACK', 'languages': [], 'route': None}
        direct = H.direct_available(language=langs[0])
        sapi = bool(paths.tool_exe('sapi4render', build=False) and paths.installed_lh_dir())
        route = 'direct' if direct else 'sapi' if sapi else None
        why = {'direct': 'L&H TTS3000 runtime of the pack (tools/lhtext, no installation needed)',
               'sapi': 'the installed L&H TTS3000 engine through SAPI 4 (tools/lhtext missing)',
               None: 'no renderer: build tools/lhtext (Windows + MSVC x86) or install the L&H TTS3000 engine'}[route]
        return {'ok': route is not None, 'why': why, 'languages': langs, 'route': route}

    def voices(self) -> list[dict]:
        with self._lock:
            if self._voices is None:
                out = []
                for code in R.available_languages():
                    li = R.LANGUAGES[code]
                    rt = R.LanguageRuntime.find(code)
                    for i, g in enumerate(('female', 'male')):
                        f0 = None
                        try:
                            vf = self._stock_vf(rt.files[g])
                            f0 = round(vf.default_f0(1), 1)
                            vq = vf.voice_quality is not None
                        except VoiceForgeError as e:
                            log.warning('voice %s/%s: %s', code, g, e)
                            vq = False
                        pt, sp = SAPI_STEP_TABLES[code][g]
                        out.append({
                            'id': _voice_id(code, g), 'engine': ENGINE,
                            'label': '%s - %s (%s)' % (R.VOICE_NAMES[code][i], li.name, g),
                            'name': R.VOICE_NAMES[code][i], 'language': li.name, 'lang': code, 'iso': li.iso,
                            'gender': g, 'default_pitch_hz': f0, 'mode_guid': li.clsid(i),
                            'mode_name': 'Adult %s #1 %s (L&H)' % (g.capitalize(), li.sapi_language),
                            'sapi_pitch': {'default': pt[4], 'min': pt[0], 'max': pt[8]},
                            'sapi_speed': {'default': sp[4], 'min': sp[0], 'max': sp[8]},
                            'voice_quality': vq, 'dll': rt.files[g]})
                self._voices = out
            return [dict(v) for v in self._voices]

    def _voice_info(self, voice: str) -> dict:
        code, g = parse_voice(voice)
        for v in self.voices():
            if v['id'] == _voice_id(code, g):
                return v
        raise ValidationError('TTS3000 voice %s is not in the extracted pack (available: %s)' % (
            voice, ', '.join(v['id'] for v in self.voices()) or 'none'))

    def _stock_vf(self, path: str) -> VoiceFont:
        with self._lock:
            st = os.stat(path)
            key = (os.path.normcase(path), st.st_size, st.st_mtime_ns)
            vf = self._vf_cache.get(key)
            if vf is None:
                vf = VoiceFont.load(path)
                self._vf_cache[key] = vf
            return vf

    def parameters(self, voice: str) -> list[dict]:
        info = self._voice_info(voice)
        code, g = info['lang'], info['gender']
        vf = self._stock_vf(info['dll'])
        spk_labels = []
        for i, s in enumerate(vf.speakers, 1):
            semis = (s['pitch'] - vf.speakers[0]['pitch']) / 4.0
            spk_labels.append({'value': i, 'label': '%d: pitch %+.1f st, %s' % (
                i, semis, 'normal tempo' if s['rate'] == vf.speakers[0]['rate'] else
                ('slower' if s['rate'] < vf.speakers[0]['rate'] else 'faster'))})
        per = semitones_per_step(code)
        out = [
            {'key': 'pitch_semitones', 'label': 'Pitch', 'min': -12.0, 'max': 12.0, 'default': 0.0, 'step': 0.25,
             'unit': 'semitones', 'kind': 'float',
             'help': 'Voice pitch relative to the base voice, in semitones (12 = one octave). Settings-only '
                     'characters move in %g-semitone steps (%+g..%+g); a built voice DLL takes quarter '
                     'semitones.' % (per, -4 * per, 4 * per)},
            {'key': 'speed', 'label': 'Speed', 'min': SPEED_RANGE[0], 'max': SPEED_RANGE[1], 'default': 1.0,
             'step': 0.01, 'unit': 'x', 'kind': 'float',
             'help': 'Speaking rate factor (1.2 = 20 %% faster). Settings-only characters use the engine\'s 9 '
                     'speed steps: %s. A built voice DLL takes any value from %g to %g (faster DLL voices would '
                     'break when MS Agent raises the speed further).'
                     % (', '.join('%g' % round(STEP_SPEED[a], 2) for a in range(1, 10)), SPEED_RANGE[0],
                        DLL_MAX_SPEED)},
            {'key': 'formant_shift', 'label': 'Head size (formants)', 'min': 0.75, 'max': 1.4, 'default': 1.0,
             'step': 0.01, 'unit': 'x', 'kind': 'float',
             'help': 'Scales the vocal-tract resonances. 1.2 = smaller head (child, cartoon); 0.85 = bigger, '
                     'deeper (giant). Needs a built voice DLL.'},
            {'key': 'breathiness', 'label': 'Breathiness', 'min': -1.0, 'max': 1.0, 'default': 0.0, 'step': 0.05,
             'unit': '', 'kind': 'float',
             'help': 'Breath noise in the voice. 1 = whispery; -1 = removes the stock aspiration (cleaner, '
                     'buzzier). Needs a built voice DLL.'},
            {'key': 'speaker', 'label': 'Speaker preset', 'min': 1, 'max': 9, 'default': 1, 'step': 1,
             'unit': '', 'kind': 'choice', 'choices': spk_labels,
             'help': 'Start from one of the voice\'s 9 built-in speaker variants. SAPI and MS Agent only ever '
                     'use preset 1, so another preset is copied into preset 1 of the built DLL.'},
            {'key': 'intonation', 'label': 'Intonation range', 'min': 0.0, 'max': 2.0, 'default': 1.0,
             'step': 0.05, 'unit': 'x', 'kind': 'float',
             'help': 'How much the pitch moves within a sentence. 0 = monotone (robot), 1 = natural, '
                     '1.5-2 = cartoon-like. Also narrows / widens the effect of MS Agent pitch changes.'},
            {'key': 'gain_db', 'label': 'Source level', 'min': -12.0, 'max': 12.0, 'default': 0.0, 'step': 0.5,
             'unit': 'dB', 'kind': 'float',
             'help': 'Excitation level inside the voice data (before level matching). Rarely needed.'},
            {'key': 'loudness_db', 'label': 'Loudness', 'min': -12.0, 'max': 12.0, 'default': 0.0, 'step': 0.5,
             'unit': 'dB', 'kind': 'float',
             'help': 'Output level after automatic level matching to the stock voice. +6 dB = twice as loud.'},
            {'key': 'level_match', 'label': 'Match stock loudness', 'default': True, 'kind': 'bool',
             'help': 'Measure the designed voice and adjust its volume table to the loudness of the stock voice '
                     '(prevents clipping of bright or breathy designs).'},
            {'key': 'mode', 'label': 'Build as', 'default': 'auto', 'kind': 'choice',
             'choices': [{'value': 'auto', 'label': 'automatic'},
                         {'value': 'settings', 'label': 'settings only (no install)'},
                         {'value': 'dll', 'label': 'patched voice DLL'}],
             'help': 'Settings only: the stock voice with MS Agent pitch / speed values, nothing to install '
                     '(pitch and speed only). Patched DLL: everything baked into a copy of the voice that '
                     'replaces the stock voice when installed. Automatic picks settings when possible.'},
        ]
        if vf.voice_quality is not None:
            vq0 = vf.voice_quality[0]
            helps = {
                'tilt': 'Voice-source tilt filter. Higher = brighter and thinner (and quieter); lower = darker, '
                        'fuller.',
                'p4_scale': 'How strongly the breath noise acts on the voice (aspiration scale).',
                'return_decay': 'Glottal closing speed. Low = abrupt closure, buzzy; high = soft, smooth.',
                'shimmer': 'Random loudness variation per pitch period (rough, old voice).',
                'oq_jitter': 'Random variation of the open phase per period (unsteady, shaky voice).',
                'oq_long_period': 'Open quotient at low pitch (share of each period the glottis is open).',
                'oq_short_period': 'Open quotient at high pitch.',
            }
            for k, (lo, hi) in D.VQ_RANGES.items():
                out.append({'key': 'vq_' + k, 'label': 'Voice quality: ' + k.replace('_', ' '), 'min': lo, 'max': hi,
                            'default': round(float(vq0[k]), 3), 'step': 0.01, 'unit': '', 'kind': 'float',
                            'group': 'voice quality (English voices only)', 'help': helps[k]})
        return out

    # ------------------------------------------------------------------------------------------ validation / plan
    def validate(self, cv) -> list[str]:
        p = []
        try:
            info = self._voice_info(cv.voice)
        except ValidationError as e:
            return [str(e)]
        params = cv.params or {}
        known = set(PARAMS) | set(VQ_PARAMS)
        bad = sorted(set(params) - known)
        if bad:
            p.append('unknown tts3000 params: %s (valid: %s)' % (', '.join(bad), ', '.join(sorted(known))))
        for k, rng in PARAMS.items():
            if rng is None or k not in params:
                continue
            v = params[k]
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                p.append('params.%s must be a number %g..%g (not %r)' % (k, rng[0], rng[1], v))
            elif not rng[0] <= v <= rng[1]:
                p.append('params.%s %r outside %g..%g' % (k, v, rng[0], rng[1]))
            elif k == 'speaker' and not float(v).is_integer():
                p.append('params.speaker must be an integer 1..9 (not %r)' % v)
        if params.get('mode', 'auto') not in MODES:
            p.append('params.mode must be one of %s' % ', '.join(MODES))
        if 'level_match' in params and not isinstance(params['level_match'], bool):
            p.append('params.level_match must be true or false')
        vq = {k: v for k, v in params.items() if k in VQ_PARAMS}
        if vq and not info['voice_quality']:
            p.append('voice-quality params (%s) need an English voice (only those have a voice-quality table)'
                     % ', '.join(sorted(vq)))
        for k, v in vq.items():
            lo, hi = VQ_PARAMS[k]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                p.append('params.%s %r outside %g..%g' % (k, v, lo, hi))
        for k, (lo, hi) in (('pitch_semitones', (-24.0, 24.0)), ('speed', SPEED_RANGE),
                            ('formant_shift', D.RANGES['formant_shift']), ('breathiness', D.RANGES['breathiness'])):
            v = getattr(cv, k)
            if not lo <= v <= hi:
                p.append('%s %g outside %g..%g for TTS3000' % (k, v, lo, hi))
        if cv.effect:
            p.append('TTS3000 has no effects through SAPI / MS Agent; use the presets or the intonation, '
                     'breathiness and voice-quality settings instead (effect must be empty)')
        if p:
            return p                    # the checks below need well-formed values
        mode = params.get('mode', 'auto')
        if mode == 'settings' and self._timbre_changed(cv):
            p.append("params.mode 'settings' can only change pitch and speed; formant shift, breathiness, speaker "
                     "preset, intonation, level and voice quality need mode 'dll' (or 'auto')")
        elif cv.speed > DLL_MAX_SPEED and self._resolve_mode(cv, info['lang'], mode) == 'dll':
            p.append('speed %g: a built voice DLL goes up to %g; faster voices are settings-only characters at '
                     'exactly %g (engine speed step 9, pitch in whole steps, no other changes)'
                     % (cv.speed, DLL_MAX_SPEED, STEP_SPEED[9]))
        return p

    @staticmethod
    def _timbre_changed(cv) -> bool:
        """Whether anything besides pitch and speed differs from the stock voice (a malformed value counts as a
        change; :meth:`validate` reports it)."""
        pr = cv.params or {}

        def differs(key: str, default: float) -> bool:
            v = pr.get(key, default)
            try:
                return float(v) != default
            except (TypeError, ValueError):
                return True
        return (cv.formant_shift != 1.0 or cv.breathiness != 0.0 or differs('speaker', 1.0)
                or differs('intonation', 1.0) or differs('gain_db', 0.0) or differs('loudness_db', 0.0)
                or any(k in pr for k in VQ_PARAMS))

    def _resolve_mode(self, cv, lang: str, mode: str) -> str:
        """'settings' or 'dll' for a requested mode ('auto' picks settings when pitch and speed sit on engine steps
        and nothing else changed)."""
        if mode != 'auto':
            return mode
        _, _, perr, serr = nearest_steps(cv.pitch_semitones, cv.speed, lang)
        fits = abs(perr) <= SETTINGS_TOLERANCE[0] and abs(serr) <= SETTINGS_TOLERANCE[1]
        return 'settings' if fits and not self._timbre_changed(cv) else 'dll'

    def design(self, cv) -> D.LHDesign:
        """The :class:`~voiceforge.lh.design.LHDesign` of a character (for DLL mode)."""
        pr = cv.params or {}
        vq = {k[3:]: float(v) for k, v in pr.items() if k in VQ_PARAMS}
        return D.design_from_dict({
            'speaker': int(pr.get('speaker', 1)), 'pitch_semitones': float(cv.pitch_semitones),
            'speed': float(cv.speed), 'intonation': float(pr.get('intonation', 1.0)),
            'formant_shift': float(cv.formant_shift), 'breathiness': float(cv.breathiness),
            'gain_db': float(pr.get('gain_db', 0.0)), 'voice_quality': vq})

    def plan(self, cv) -> dict:
        """How the character is realised: ``{'mode': 'settings'|'dll', 'lang', 'gender', 'info', 'steps':
        (speed step, pitch step), 'notes': [...]}``."""
        prob = self.validate(cv)
        if prob:
            raise ValidationError('invalid TTS3000 character: ' + '; '.join(prob), prob)
        info = self._voice_info(cv.voice)
        lang = info['lang']
        mode = self._resolve_mode(cv, lang, (cv.params or {}).get('mode', 'auto'))
        a, b, perr, serr = nearest_steps(cv.pitch_semitones, cv.speed, lang)
        fits = abs(perr) <= SETTINGS_TOLERANCE[0] and abs(serr) <= SETTINGS_TOLERANCE[1]
        notes = []
        if mode == 'settings':
            if not fits:
                why = ('%s pitch steps are %g semitones; ' % (R.LANGUAGES[lang].name, semitones_per_step(lang))
                       if abs(perr) > SETTINGS_TOLERANCE[0] else '')
                notes.append('pitch %+.2f st / speed %.2f rounded to engine steps %+g st / %.3f (%suse mode "dll" '
                             'for finer values)' % (cv.pitch_semitones, cv.speed, step_semitones(lang, b),
                                                    STEP_SPEED[a], why))
        else:
            a, b = 5, 5
        return {'mode': mode, 'lang': info['lang'], 'gender': info['gender'], 'info': info, 'steps': (a, b),
                'notes': notes}

    # ------------------------------------------------------------------------------------------ the patched DLL
    def cache_dir(self) -> str:
        d = self._cache_dir or os.path.join(paths.work_dir(), 'lhcache')
        os.makedirs(d, exist_ok=True)
        return d

    @staticmethod
    def _file_key(path: str) -> str:
        st = os.stat(path)
        return '%s|%d|%d' % (os.path.normcase(os.path.abspath(path)), st.st_size, st.st_mtime_ns)

    def voice_dll(self, cv) -> tuple[str, dict]:
        """The patched voice DLL of a DLL-mode character (built once, cached).  Returns (path, report)."""
        info = self._voice_info(cv.voice)
        des = self.design(cv)
        pr = cv.params or {}
        level = bool(pr.get('level_match', True))
        loud = float(pr.get('loudness_db', 0.0))
        src = info['dll']
        full_key = json.dumps([self._file_key(src), D.design_to_dict(des, sparse=False), level, loud, 2,
                               calibration_text(info['lang']) if level else None], sort_keys=True)
        h = hashlib.sha1(full_key.encode()).hexdigest()[:16]
        out = os.path.join(self.cache_dir(), 'c%s.dll' % h)
        rep_path = out[:-4] + '.json'
        with self._lock:
            if os.path.isfile(out) and os.path.isfile(rep_path):
                try:
                    with open(rep_path, 'r', encoding='utf-8') as f:
                        return out, json.load(f)
                except (OSError, ValueError):
                    pass
            # stage 1: segment edits on the stock DLL (slow; cached separately so that table-only changes are fast)
            base_path = src
            if des.touches_segments():
                seg_key = json.dumps([self._file_key(src), des.segment_part(), 2], sort_keys=True)
                sh = hashlib.sha1(seg_key.encode()).hexdigest()[:16]
                base_path = os.path.join(self.cache_dir(), 's%s.dll' % sh)
                if not os.path.isfile(base_path):
                    seg_des = D.LHDesign(**des.segment_part())
                    vf1, _ = D.apply_design(self._stock_vf(src), seg_des)
                    tmp = base_path + '.tmp'
                    vf1.save(tmp, repack=True, verify=False)
                    os.replace(tmp, base_path)
            # stage 2: table edits (fast) on stage 1
            table_des = D.design_from_dict({k: v for k, v in D.design_to_dict(des, sparse=False).items()
                                            if k not in des.segment_part()})
            vf2, rep = D.apply_design(VoiceFont.load(base_path), table_des)
            rep['segments'] = des.segment_part()
            tmp = out + '.tmp'
            vf2.save(tmp, repack=False, verify=False)
            factor = 10 ** (loud / 20.0)
            if level:
                ratio = self._level_ratio(info, tmp)
                rep['level_match_db'] = round(20 * math.log10(ratio), 2) if ratio > 0 else None
                factor *= ratio
            if abs(factor - 1.0) > 1e-3:
                from . import transform as T
                vf3 = VoiceFont.load(tmp)
                T.scale_volume_table(vf3, max(0.05, min(20.0, factor)))
                vf3.save(out + '.tmp2', repack=False, verify=False)
                os.replace(out + '.tmp2', tmp)
                rep['volume_factor'] = round(factor, 4)
            os.replace(tmp, out)
            with open(rep_path, 'w', encoding='utf-8') as f:
                json.dump(rep, f, indent=1)
            self._trim_cache()
            return out, rep

    def _trim_cache(self) -> None:
        d = self.cache_dir()
        files = [os.path.join(d, f) for f in os.listdir(d) if f.endswith('.dll')]
        if len(files) <= _CACHE_MAX:
            return
        files.sort(key=lambda p: os.path.getmtime(p))
        for p in files[:len(files) - _CACHE_MAX]:
            for q in (p, p[:-4] + '.json'):
                try:
                    os.remove(q)
                except OSError:
                    pass

    def _level_ratio(self, info: dict, dll: str) -> float:
        """Stock level / designed level (active RMS of a calibration sentence; one correction pass when the
        designed voice clips)."""
        text = calibration_text(info['lang'])
        key = (info['lang'], info['gender'])
        if key not in self._stock_level:
            pcm, rate = self._render(text, info, None, (5, 5))
            self._stock_level[key] = _active_rms(pcm, rate)
        ref = self._stock_level[key]
        pcm, rate = self._render(text, info, dll, (5, 5))
        new = _active_rms(pcm, rate)
        if ref <= 0 or new <= 0:
            return 1.0
        ratio = ref / new
        clipped = float((np.abs(pcm) >= 32000).mean())
        if clipped > 0.001 and ratio < 1.0:
            # clipping hides part of the level: measure again after a provisional correction
            ratio2 = ratio
            try:
                from . import transform as T
                vf = VoiceFont.load(dll)
                T.scale_volume_table(vf, ratio)
                probe = dll + '.probe.dll'
                vf.save(probe, repack=False, verify=False)
                pcm2, _ = self._render(text, info, probe, (5, 5))
                os.remove(probe)
                lv = _active_rms(pcm2, rate)
                if lv > 0:
                    ratio2 = ratio * ref / lv
            except VoiceForgeError as e:
                log.debug('level probe failed: %s', e)
            ratio = ratio2
        return float(min(20.0, max(0.05, ratio)))

    # ------------------------------------------------------------------------------------------ rendering
    def _render(self, text: str, info: dict, dll: str | None, steps: tuple[int, int]) -> tuple[np.ndarray, int]:
        from ..engines import lhharness as H
        a, b = steps
        if H.direct_available(language=info['lang']):
            r = H.render_text_direct(text, info['lang'], info['gender'], dll=dll, speed=a, pitch=b)
            return r.pcm, r.rate
        if not (paths.tool_exe('sapi4render', build=False) and paths.installed_lh_dir()):
            raise EngineError('no TTS3000 renderer: build tools/lhtext (needs MSVC x86) or install the L&H TTS3000 '
                              'engine')
        tags = ''
        if (a, b) != (5, 5):
            tags = sapi_tags(sapi_value(info['lang'], info['gender'], 'pitch', b),
                             sapi_value(info['lang'], info['gender'], 'speed', a))
        return H.render_text_sapi(dll or info['dll'], tags + text, clsid=info['mode_guid'] if dll is None else None)

    def preview(self, cv, text: str) -> tuple[np.ndarray, int]:
        """What the built and installed character says (exactly, through the original engine)."""
        if not isinstance(text, str) or not text.strip():
            raise ValidationError('preview needs a non-empty text')
        pl = self.plan(cv)
        if pl['mode'] == 'settings':
            return self._render(text, pl['info'], None, pl['steps'])
        dll, _ = self.voice_dll(cv)
        return self._render(text, pl['info'], dll, (5, 5))

    # ------------------------------------------------------------------------------------------ build / install
    def check_out_dir(self, out_dir: str, info: dict) -> None:
        """Refuse build folders that would overwrite engine files: Windows / Program Files folders, a TTS3000
        language runtime (of the pack, a staged copy or any folder holding the language's core DLL) and the stock
        voice DLL itself, which every later preview and build reads.  Raises :class:`ValidationError`."""
        from ..character import check_output_dir
        check_output_dir(out_dir)
        out_dir = os.path.abspath(out_dir)
        stock = info['dll']
        dst = os.path.join(out_dir, os.path.basename(stock))
        try:
            same = os.path.exists(dst) and os.path.samefile(dst, stock)
        except OSError:
            same = False
        if same:
            raise ValidationError('refusing to build into %s: it would overwrite the stock voice %s, which every '
                                  'preview and build uses; choose another folder' % (out_dir, stock))
        folders = []
        markers = [R.MANAGER_FILE]                             # every language runtime holds the TTS manager
        try:
            rt = R.LanguageRuntime.find(info['lang'])
            folders.append(rt.folder)
            markers.append(os.path.basename(rt.files.get('core', '')))
        except EngineError:
            pass
        folders.append(os.path.join(paths.work_dir(), 'lhrt', info['lang']))
        is_runtime = any(m and os.path.isfile(os.path.join(out_dir, m)) for m in markers)
        for f in folders:
            try:
                is_runtime = is_runtime or (os.path.isdir(out_dir) and os.path.isdir(f) and os.path.samefile(out_dir, f))
            except OSError:
                pass
        if is_runtime:
            raise ValidationError('refusing to build into %s: it is an L&H TTS3000 language runtime folder (its '
                                  'voice DLLs are the stock voices); choose another folder' % out_dir)

    def build(self, cv, out_dir: str) -> dict:
        pl = self.plan(cv)
        info = pl['info']
        out_dir = os.path.abspath(os.fspath(out_dir))
        self.check_out_dir(out_dir, info)
        os.makedirs(out_dir, exist_ok=True)
        files, notes = [], list(pl['notes'])
        res = {'engine': ENGINE, 'mode': pl['mode'], 'voice': info['id'], 'mode_guid': info['mode_guid'],
               'mode_name': info['mode_name'], 'files': files, 'notes': notes, 'steps': list(pl['steps'])}
        if pl['mode'] == 'dll':
            dll, rep = self.voice_dll(cv)
            dst = os.path.join(out_dir, os.path.basename(info['dll']))
            shutil.copyfile(dll, dst)
            files.append(dst)
            res.update(dll=dst, design=D.design_to_dict(self.design(cv)), report=rep)
            notes.append('%s is a patched copy of the %s voice (%s). Installing it REPLACES that voice for every '
                         'program on this PC (the original is backed up and can be restored).'
                         % (os.path.basename(dst), info['label'], info['mode_name']))
            notes += rep.get('warnings', [])
        else:
            notes.append('Settings-only character: no files to install. MS Agent uses the stock %s voice with '
                         'the Pitch / Speed values below.' % info['mode_name'])
        if cv.text_sample.strip():
            try:
                from ..engines.lhharness import _write_wav
                pcm, rate = self.preview(cv, cv.text_sample)
                wav = os.path.join(out_dir, 'preview.wav')
                _write_wav(wav, pcm, rate)
                files.append(wav)
            except VoiceForgeError as e:
                notes.append('preview.wav not rendered: %s' % e)
        return res

    def install_plan(self, cv, built: dict):
        if not built or built.get('mode') != 'dll' or not built.get('dll'):
            return None
        from .. import install
        return install.plan_install_lh(built['dll'], voice=built.get('voice') or cv.voice)

    def agent_settings(self, cv, built: dict | None = None) -> dict:
        pl = self.plan(cv)
        info = pl['info']
        a, b = pl['steps'] if built is None else tuple(built.get('steps', pl['steps']))
        mode = pl['mode'] if built is None else built.get('mode', pl['mode'])
        pitch = sapi_value(info['lang'], info['gender'], 'pitch', b)
        speed = sapi_value(info['lang'], info['gender'], 'speed', a)
        notes = []
        if mode == 'dll':
            notes.append('Pitch and speed are built into the voice DLL: after installing it, MS Agent must use the '
                         'engine defaults. Set the character (.acs) to Pitch %d and Speed %d (Agent Character '
                         'Editor), or start each Speak text with the tags.' % (pitch, speed))
        else:
            notes.append('Set the character\'s TTS voice to "%s" with Pitch %d and Speed %d (Agent Character '
                         'Editor), or start each Speak text with the tags.' % (info['mode_name'], pitch, speed))
        # always give the tags, also at the engine defaults: an .acs stores its own Pitch / Speed, which MS Agent
        # hands to the engine (sent as PitchSet / SpeedSet, the stock Merlin, Genie and Robby values give English
        # speed step 4, Peedy's also English female pitch step 1; MS Agent itself was not run)
        notes.append('A character file (.acs) keeps its own Pitch and Speed (the stock Merlin, Genie, Peedy and '
                     'Robby store values of their own), so without the .acs change or the tags the voice will not '
                     'sound like the preview.')
        return {'TTSModeID': info['mode_guid'], 'mode_name': info['mode_name'], 'Pitch': pitch, 'Speed': speed,
                'tags': sapi_tags(pitch, speed), 'notes': notes}

    # ------------------------------------------------------------------------------------------ presets
    def presets(self, voice: str | None = None) -> list[dict]:
        """Ready-made characters: ``[{id, label, description, character}]`` for the language of ``voice`` (default:
        every available language)."""
        from ..character import CharacterVoice
        if voice:
            if re.search(r'(male|female)\s*$', str(voice), re.IGNORECASE):
                code, gender = parse_voice(voice)
                langs = [code]
            else:
                langs, gender = [R.language(voice).code], None
        else:
            langs, gender = R.available_languages(), None
        out = []
        for code in langs:
            for p in P.for_language(code, gender):
                d = p['design']
                params = {'preset': p['name']}
                for k in ('speaker', 'intonation', 'gain_db'):
                    if k in d:
                        params[k] = d[k]
                for k, v in (d.get('voice_quality') or {}).items():
                    params['vq_' + k] = v
                cv = CharacterVoice(
                    name=p['label'], engine=ENGINE, voice=p['voice'],
                    pitch_semitones=float(d.get('pitch_semitones', 0.0)), speed=float(d.get('speed', 1.0)),
                    formant_shift=float(d.get('formant_shift', 1.0)), breathiness=float(d.get('breathiness', 0.0)),
                    params=params, text_sample=p['text'] if code == 'eng' else '', description=p['description'])
                out.append({'id': p['id'], 'label': p['label'], 'description': p['description'], 'character': cv})
        return out


#: calibration sentences for the level match (short, phonetically varied, original; one per language of the pack)
_CALIBRATION = {
    'eng': 'The quick brown fox sees seven shiny boats.', 'ged': 'Heute scheint die Sonne auf das alte Haus.',
    'frf': 'Le petit chat voit sept bateaux sur la mer.', 'spe': 'El perro corre por la playa con su amigo.',
    'iti': 'Il gatto guarda sette barche sul mare.', 'dun': 'De kleine hond ziet zeven boten op zee.',
    # "Today I walk through a quiet park under a blue sky."
    'jpj': '\u4eca\u65e5\u306f\u9752\u3044\u7a7a\u306e\u4e0b\u3067\u9759\u304b\u306a\u516c\u5712\u3092\u6b69\u304d'
           '\u307e\u3059\u3002',
    # "Today I walk through a quiet park under a blue sky."
    'kok': '\uc624\ub298\uc740 \ud30c\ub780 \ud558\ub298 \uc544\ub798 \uc870\uc6a9\ud55c \uacf5\uc6d0\uc744 '
           '\uac77\uc2b5\ub2c8\ub2e4.',
    # "Today we walk through a quiet green park."
    'rur': '\u0421\u0435\u0433\u043e\u0434\u043d\u044f \u043c\u044b \u0433\u0443\u043b\u044f\u0435\u043c \u043f\u043e '
           '\u0442\u0438\u0445\u043e\u043c\u0443 \u0437\u0435\u043b\u0451\u043d\u043e\u043c\u0443 '
           '\u043f\u0430\u0440\u043a\u0443.',
}


def calibration_text(lang: str) -> str:
    """The level-match sentence of language ``lang`` (English for an unknown code)."""
    return _CALIBRATION.get(lang, _CALIBRATION['eng'])

BACKEND = TTS3000Backend()


def get_backend() -> TTS3000Backend:
    return BACKEND


def _register() -> None:
    try:
        from ..character import register_backend
    except ImportError:                                       # pragma: no cover - character module missing
        return
    register_backend(ENGINE, BACKEND, replace=False)


_register()
