"""The ``'truvoice'`` backend of :mod:`voiceforge.character` (L&H TruVoice American English).

A TruVoice character is one of the engine's ten speaker definitions with new numbers. The flow:

* base voice = a stock mode ('Adult Male #1' .. 'Adult Female #2');
* ``pitch_semitones`` / ``speed`` -> the mode's baseline pitch (Hz) and default speed (words/min),
  which are also the MS Agent ``Pitch`` / ``Speed`` values;
* ``formant_shift`` -> the F1..F4 scale fields (vocal-tract size), ``breathiness`` -> aspiration
  noise and open quotient (negative = tenser, pressed voice);
* ``effect`` -> ``'whisper'``, ``'robot'``, ``'hoarse'``, ``'monotone'`` or ``'telephone'`` (the
  engine's own 8 kHz "Phone Optimized" twin of the mode). Whisper switches the voicing off and patches the
  engine copy so that the breath noise follows the voicing track (:meth:`TruVoiceDLL.set_whisper`): the
  stock engine has almost no breath noise in vowels, so voicing 0 plus aspiration alone lost the vowels;
* ``params`` -> any raw speaker field of :data:`voiceforge.tv.engine.PARAMS` as an absolute value
  (overrides what the common sliders computed), plus ``slot``, ``install_as``, ``engine_modes``,
  ``mode_name``, ``speaker``, ``engine_clsid``.

Building writes a patched copy of the stock ``tv_enua.dll``. ``install_as='new-engine'`` (default)
gives that copy its own engine CLSID, derived from the character name so rebuilds keep the same
mode GUID, and installs it next to the stock engine (stock voices untouched). By default
(``engine_modes='single'``) such an engine lists only the character (slot 0, mode count 1), so each
installed character adds exactly one entry to the SAPI 4 voice lists; ``engine_modes='all'`` lists
ten modes (the character in ``slot``, nine renamed spare copies of the stock voices).
``install_as='replace'`` overwrites the installed engine (backup kept) and changes that mode slot
for every program.

Level management: the engine's noise and jitter can drive the output into clipping. Breathiness,
whisper and hoarse therefore use per-voice aspiration limits measured with the original engine
(:data:`WHISPER_ASPIRATION` is the whisper level, :data:`BREATH_ASPIRATION_MAX`,
:data:`BREATH_MAX_OPEN_QUOTIENT`); hoarse
keeps the open quotient at or below :data:`HOARSE_MAX_OPEN_QUOTIENT` (jitter with a lax glottis
produces clicks), and hoarse and robot lower the voicing level of the voices that need it
(:data:`HOARSE_VOICE_TRIM_DB`, :data:`ROBOT_VOICE_TRIM_DB`). Raw values beyond these limits still
build; ``settings()['notes']`` says why they may clip or click.
:meth:`TruVoiceBackend.level_report` measures a character on calibration sentences.

Extreme mode (ARCHITECTURE 16, :mod:`voiceforge.limits`): with ``extreme=True``, the switch on, or a
character saved with ``extreme`` set, every range widens to the measured extreme range of the raw
parameter (``'truvoice.<key>'`` limits): pitch 20..600 Hz, speed 46..1000 words/min, head size from the
F1..F4 extreme scales. Crash-tier values (F3 too far above F2, rule ``truvoice.f3_gap``: about +50 % F3 on
the stock voices, less with consonant noise or a lowered F2; F1 from +653 %; speeds above 250 words/min)
then build and preview (each render is its own process) but :meth:`TruVoiceBackend.install_plan`
refuses them unless ``confirm_crash=2``.
"""
from __future__ import annotations

import logging
import math
import os
import uuid
from typing import Any, Optional

import numpy as np

from .. import limits
from ..errors import EngineError, ValidationError, VoiceForgeError
from . import engine as E
from .engine import PARAMS, STOCK_MODES, TruVoiceDLL, mode_guid, param_spec, stock_params

log = logging.getLogger('voiceforge.tv.backend')

LANGUAGE = 'American English'
NEW_ENGINE_SUFFIX = ' (VoiceForge)'
_NS = uuid.UUID('5d0e3c8a-6f1b-4c55-9a43-7f2f3b7d1c00')     # VoiceForge TruVoice character namespace

# F2 is coded as 504 Hz + 8 Hz x value, so a true scale s of F2 around 1500 Hz needs a larger
# change of the coded value: (1500 s - 504) / (1500 - 504) - 1 = 1.506 (s - 1)
_F2_GAIN = 1500.0 / (1500.0 - 504.0)

EFFECTS: dict[str, dict] = {
    # whisper: + the whisper patch (settings()['whisper']), aspiration = whisper level WHISPER_ASPIRATION[voice]
    'whisper': {'voice_gain': 0, 'jitter': 0, 'shimmer': 0},
    'robot': {'intonation': 0, 'jitter': 0, 'shimmer': 0, 'pulse_shape': 28, 'open_quotient': 4},
    # hoarse: + HOARSE_EXTRA_ASPIRATION (up to the voice's breath limit), open quotient <= 10
    'hoarse': {'jitter': 9, 'shimmer': 8},
    'monotone': {'intonation': 0},
    'telephone': {},            # selects the 8 kHz "Phone Optimized" twin of the mode
}
EFFECT_HELP = {
    None: 'no effect',
    'whisper': 'whispered: breath noise that follows the voice instead of voicing',
    'robot': 'flat pitch, steady buzzy pulse',
    'hoarse': 'strong jitter, shimmer and extra breath',
    'monotone': 'no intonation (pitch stays on the baseline)',
    'telephone': "the engine's own 8 kHz 'Phone Optimized' variant of the mode",
}
# Per stock voice (slot 0..9), measured with the original engine on five calibration sentences
# (research/build_scripts/truvoice_measurements/t_scan.py): the noise rises about 1 dB per aspiration step near the top, and
# a few steps more clip. WHISPER_ASPIRATION is the whisper level (round 4: the patched engine's breath noise
# lies this many level steps above the voicing track, voicing off) with at least 3 dB of headroom and two more
# steps without clipping (research/build_scripts/truvoice_measurements/t_whisper.py); BREATH_ASPIRATION_MAX the
# highest aspiration that breathiness (with its +4 open quotient) may reach on that voice by the same rule.
# Male #8 is the exception: its voicing alone peaks at -0.4 dBFS, an open quotient of 14 or more clicks
# and aspiration 32 clips, so breathiness stops at open quotient 13 and aspiration 26 there.
WHISPER_ASPIRATION = (22, 24, 12, 27, 27, 25, 27, 23, 21, 20)
BREATH_ASPIRATION_MAX = (22, 31, 23, 27, 27, 28, 22, 26, 27, 27)
BREATH_MAX_OPEN_QUOTIENT = (16, 16, 16, 16, 16, 16, 16, 13, 16, 16)
HOARSE_EXTRA_ASPIRATION = 12
HOARSE_MAX_OPEN_QUOTIENT = 10        # jitter >= 7 with open quotient >= 13 produces clicks (measured)
# Shimmer and jitter (hoarse) and the hard pulse of robot raise the voicing peaks; these voices get
# their voicing level lowered by this many dB for the effect (measured: research/build_scripts/truvoice_measurements/t_trim2.py)
# (peak at or below -2 dBFS on the calibration sentences); hoarse also keeps its aspiration two steps
# under the voice's breath limit (Male #3 reached -0.1 dBFS at the limit)
HOARSE_VOICE_TRIM_DB = (0, 0, 4, 2, 0, 4, 0, 3, 4, 2)
ROBOT_VOICE_TRIM_DB = (0, 0, 3, 0, 0, 0, 0, 0, 0, 2)
HOARSE_ASPIRATION_MARGIN = 2
# A larger head size (formant_shift above 1) raises the resonator gains: the noise peak rose by about
# 2-6 dB at 1.08 and 4-9 dB at 1.15 (t_fs.py), the voicing peak by up to 5 dB at 1.15. The noise limits
# above therefore drop by FORMANT_NOISE_STEPS aspiration steps per unit of shift (about 1 dB per step),
# and the hoarse / robot / breathiness voicing trims grow by FORMANT_VOICE_TRIM_DB dB per unit.
# Head sizes above HEAD_SIZE_MAX clipped even without effects (Male #1 at 1.30 / 1.39).
FORMANT_NOISE_STEPS = 40
FORMANT_VOICE_TRIM_DB = 20
HEAD_SIZE_MAX = 1.25
HEAD_SIZE_EXTREME = (0.3, 2.0)       # outer head-size bounds in extreme mode (the raw F1..F4 limits narrow them)
F5_SAFE_MAX_HZ = 4300                # head size never moves F5 into the zone below Nyquist that boosts/clips
F5_BYPASS_VALUE = 6000               # an F5 above Nyquist: the engine bypasses the resonator
BREATH_MAX_ASPIRATION = 40           # absolute ceiling of the breathiness slider (older name, kept)
CLICK_RISK = {'jitter': 7, 'open_quotient': 13}
CALIBRATION_TEXTS = (
    'Hello, my name is Peter. I am a text to speech voice.',
    'Whoa, how much hay did the horses have here? Ha!',
    'She sells six fresh fish, says Sue, so sassy.',
    'Have a happy holiday, Harry, and hurry home before the heavy hail.',
    'Quick check of numbers: one, two, three, and forty five percent. Okay?',
)
"""Sentences :meth:`TruVoiceBackend.level_report` renders (rich in /h/, open vowels and hiss)."""
ENGINE_MODES = ('single', 'all')
_EXTRA_KEYS = ('slot', 'install_as', 'engine_modes', 'mode_name', 'speaker', 'engine_clsid')


def _stock_label(i: int) -> str:
    return STOCK_MODES[i][0].split(',')[0]


def _slot_of(voice: str) -> int:
    v = (voice or '').strip().lower()
    for i, (name, spk) in enumerate(STOCK_MODES):
        if v in (name.lower(), _stock_label(i).lower(), spk.lower(), mode_guid(E.ENGINE_CLSID, i).lower()):
            return i
    raise ValidationError('unknown TruVoice voice %r (voices: %s)' % (voice, ', '.join(_stock_label(i) for i in range(10))))


def _ascii(s: str, limit: int) -> str:
    out = ''.join(c if 32 <= ord(c) < 127 and c != '%' else '_' for c in (s or '')).strip()
    return out[:limit] or 'VoiceForge voice'


def _shifted_f5(stock_hz: int, shift: float) -> int:
    """F5 for a head-size factor. A narrow F5 resonator near the Nyquist frequency boosts the output
    (F5 5100..5500 Hz clipped Male #1/#2 by thousands of samples, 4600 Hz still added 5 dB), so: a
    stock F5 above Nyquist (bypassed: Male #2, Male #7, Female #1) stays bypassed, a lower F5 scales,
    and one that would rise above :data:`F5_SAFE_MAX_HZ` is bypassed instead (``F5_BYPASS_VALUE``;
    the engine's own F5 >= F4 + 400 Hz rule could otherwise still push it towards Nyquist)."""
    if stock_hz > E.F5_BYPASS_HZ:
        return stock_hz
    v = stock_hz * shift
    if shift > 1 and v > F5_SAFE_MAX_HZ:
        return F5_BYPASS_VALUE
    return int(round(max(2500, v)))


def _extreme(cv: Any, extreme: Optional[bool]) -> bool:
    """Extreme mode for ``cv``: ``extreme`` when given, else the switch, else the character's own record."""
    if extreme is not None:
        return bool(extreme)
    return limits.extreme() or bool(getattr(cv, 'extreme', False))


def _render_value(v: int, rng: tuple) -> Optional[int]:
    """``v`` when the SAPI attribute call accepts it (tv.render PITCH_RANGE / SPEED_RANGE), else None: an
    extreme default then comes from the DLL's own table, which holds the same value."""
    return int(v) if rng[0] <= v <= rng[1] else None


def _trimmed(voice_gain: int, db: float) -> int:
    """``voice_gain`` lowered by ``db`` decibels (the voicing level is linear, Q15)."""
    return int(round(voice_gain * 10 ** (-db / 20.0)))


def _spare_name(character: str, slot: int) -> str:
    """Mode name of a listed but unused slot of a character engine, e.g. 'Kiddo spare 3 - Adult Male #4'."""
    return '%s spare %d - %s' % (_ascii(character, 60), slot, _stock_label(slot))


def character_clsid(name: str) -> str:
    """The engine CLSID a character gets with ``install_as='new-engine'``: derived from its name (so
    a rebuild keeps the same mode GUID), last byte 0xFF."""
    b = bytearray(uuid.uuid5(_NS, name.strip().lower()).bytes_le)
    b[15] = 0xff
    return '{%s}' % str(uuid.UUID(bytes_le=bytes(b))).upper()


class TruVoiceBackend:
    """Implements the :class:`voiceforge.character.Backend` protocol for TruVoice."""
    name = 'truvoice'

    def __init__(self, base_dll: Optional[str] = None):
        self._base_path = base_dll
        self._base: Optional[TruVoiceDLL] = None

    # -- base engine ----------------------------------------------------------------------------
    def base_dll(self) -> TruVoiceDLL:
        """The pristine engine the characters are built from (stock 6.0.0.10 when available)."""
        if self._base is None:
            from . import installed_dll, stock_dll
            p = self._base_path or stock_dll() or installed_dll()
            if not p:
                raise EngineError('TruVoice (tv_enua.dll) is not installed; install the L&H TruVoice American English '
                                  'engine (tv_enua.exe) or set VOICEFORGE_TRUVOICE to a copy of tv_enua.dll')
            tv = TruVoiceDLL.load(p)
            if not tv.stock:
                log.warning('base %s is not the stock TruVoice build; characters are built on top of its settings', p)
            self._base = tv
        return self._base

    def available(self) -> dict:
        from .render import available
        a = dict(available())
        if a.get('ok'):
            try:
                a['stock'] = self.base_dll().stock
                if not a['stock']:
                    a['why'] += ' (not the stock build: the installed engine was modified and no backup was found)'
            except VoiceForgeError as e:
                return {'ok': False, 'why': str(e), 'dll': a.get('dll')}
        return a

    # -- voices and parameters ------------------------------------------------------------------
    def voices(self) -> list[dict]:
        out = []
        for i, (name, spk) in enumerate(STOCK_MODES):
            st = stock_params(i)
            out.append({'id': _stock_label(i), 'label': '%s (%s)' % (_stock_label(i), spk), 'language': LANGUAGE,
                        'gender': 'female' if i >= 8 else 'male', 'default_pitch_hz': st['base_pitch'],
                        'default_speed_wpm': st['base_speed'], 'speaker': spk, 'slot': i,
                        'mode_name': name + E.STOCK_SUFFIX, 'guid': mode_guid(E.ENGINE_CLSID, i),
                        'sample_rate': E.SAMPLE_RATE})
        return out

    def _limits(self, slot: int, extreme: bool = False) -> dict:
        """Slider ranges of the common fields for base slot ``slot`` (the extreme ranges with ``extreme``)."""
        st = stock_params(slot)
        p_lo, p_hi = E.param_spec('base_pitch').bounds(extreme)
        s_lo, s_hi = E.param_spec('base_speed').bounds(extreme)
        st_lo = 12 * math.log2(p_lo / st['base_pitch'])
        st_hi = 12 * math.log2(p_hi / st['base_pitch'])
        sp_lo, sp_hi = s_lo / st['base_speed'], s_hi / st['base_speed']
        f_lo, f_hi = HEAD_SIZE_EXTREME if extreme else (0.5, HEAD_SIZE_MAX)
        for k in ('f1_scale', 'f3_scale', 'f4_scale'):
            lo, hi = param_spec(k).bounds(extreme)
            f_lo = max(f_lo, (1 + lo / 100.0) / (1 + st[k] / 100.0))
            f_hi = min(f_hi, (1 + hi / 100.0) / (1 + st[k] / 100.0))
        lo, hi = param_spec('f2_scale').bounds(extreme)
        f_lo = max(f_lo, 1 + ((1 + lo / 100.0) / (1 + st['f2_scale'] / 100.0) - 1) / _F2_GAIN)
        f_hi = min(f_hi, 1 + ((1 + hi / 100.0) / (1 + st['f2_scale'] / 100.0) - 1) / _F2_GAIN)
        return {'pitch_semitones': (math.ceil(st_lo * 10) / 10, math.floor(st_hi * 10) / 10),
                'speed': (math.ceil(sp_lo * 100) / 100, math.floor(sp_hi * 100) / 100),
                'formant_shift': (math.ceil(f_lo * 100) / 100, math.floor(f_hi * 100) / 100),
                'breathiness': (-1.0, 1.0)}

    def parameters(self, voice: str, extreme: Optional[bool] = None) -> list[dict]:
        """Slider descriptions for base voice ``voice``; ``min``/``max`` follow extreme mode (``extreme``
        None = the switch), ``rec_min``..``ext_max`` give every range of the raw parameters."""
        slot = _slot_of(voice)
        st = stock_params(slot)
        ext = limits.resolve(extreme)
        lim = self._limits(slot, ext)
        out = [
            {'key': 'pitch_semitones', 'label': 'Pitch', 'type': 'float', 'min': lim['pitch_semitones'][0], 'max': lim['pitch_semitones'][1],
             'default': 0.0, 'step': 0.5, 'unit': 'semitones', 'group': 'basics',
             'help': 'Baseline pitch relative to %s (%d Hz); 12 = one octave up. TruVoice accepts 50..400 Hz '
                     '(extreme mode: 20..600 Hz).' % (_stock_label(slot), st['base_pitch'])},
            {'key': 'speed', 'label': 'Speed', 'type': 'float', 'min': lim['speed'][0], 'max': lim['speed'][1], 'default': 1.0,
             'step': 0.05, 'unit': 'x', 'group': 'basics',
             'help': 'Speaking rate as a factor of %d words/min (TruVoice accepts 50..250; extreme mode '
                     '46..1000, where above 250 the tempo goes haywire).' % st['base_speed']},
            {'key': 'formant_shift', 'label': 'Head size (formants)', 'type': 'float', 'min': lim['formant_shift'][0],
             'max': lim['formant_shift'][1], 'default': 1.0, 'step': 0.01, 'unit': 'x', 'group': 'basics',
             'help': 'Scales formants F1-F4: 1.2 = smaller head / younger / more female, 0.85 = bigger / deeper.'},
            {'key': 'breathiness', 'label': 'Breathiness', 'type': 'float', 'min': -1.0, 'max': 1.0, 'default': 0.0, 'step': 0.05,
             'unit': '', 'group': 'basics',
             'help': '0..1 adds aspiration noise and a more open glottis (1 = very breathy); below 0 = tenser, '
                     'pressed voice. The noise stops at aspiration %d for %s, where louder breath would clip.'
                     % (BREATH_ASPIRATION_MAX[slot], _stock_label(slot))},
            {'key': 'effect', 'label': 'Effect', 'type': 'choice', 'choices': [None] + list(EFFECTS), 'default': None,
             'min': None, 'max': None, 'unit': '', 'group': 'basics', 'help': '; '.join('%s: %s' % (k or 'none', v) for k, v in EFFECT_HELP.items())},
        ]
        # every range of the common fields, so a page can widen its sliders when extreme mode changes
        lim_n, lim_x = self._limits(slot, False), self._limits(slot, True)
        for d in out:
            if d['key'] in lim_n:
                d.update(normal_min=lim_n[d['key']][0], normal_max=lim_n[d['key']][1],
                         ext_min=lim_x[d['key']][0], ext_max=lim_x[d['key']][1])
        for p in PARAMS:
            if p.key in ('base_pitch', 'base_speed'):
                continue                      # controlled by pitch_semitones / speed
            d = p.to_dict(ext)
            d['default'] = st[p.key]
            d['help'] = p.help + ' Setting it overrides the sliders above for this value.'
            if p.key in E.SLOT0_IGNORED:
                d['help'] += (' A one-mode new engine (Engine modes = single) puts the character in slot 0, where '
                              'the engine ignores it; use Engine modes = all or Install as = replace for it.')
            if p.key == 'aspiration':
                d['help'] += (' Above %d (%s) loud passages may clip. With the whisper effect it is the whisper '
                              'level instead: how many steps (about 1 dB each) the breath noise lies above the '
                              'voice, %d by default for this voice.'
                              % (BREATH_ASPIRATION_MAX[slot], _stock_label(slot), WHISPER_ASPIRATION[slot]))
            if p.key in ('jitter', 'open_quotient'):
                d['help'] += (' Jitter %d or more together with an open quotient of %d or more produces clicks.'
                              % (CLICK_RISK['jitter'], CLICK_RISK['open_quotient']))
            out.append(d)
        out += [
            {'key': 'install_as', 'label': 'Install as', 'type': 'choice', 'choices': ['new-engine', 'replace'],
             'default': 'new-engine', 'min': None, 'max': None, 'unit': '', 'group': 'build',
             'help': "new-engine: an extra TruVoice engine with its own mode GUID, stock voices untouched (recommended). "
                     "replace: overwrite the installed tv_enua.dll (backup kept); every program using that mode slot "
                     "hears the change."},
            {'key': 'engine_modes', 'label': 'Engine modes', 'type': 'choice', 'choices': list(ENGINE_MODES),
             'default': 'single', 'min': None, 'max': None, 'unit': '', 'group': 'build',
             'help': 'New engine only. single (recommended): the engine lists just this character, so it adds one '
                     'entry to every voice list; the character sits in slot 0, where the engine ignores the '
                     'consonant-noise settings. all: the engine lists ten modes, the character in Mode slot and nine '
                     'renamed spare copies of the stock voices.'},
            {'key': 'slot', 'label': 'Mode slot', 'type': 'choice', 'choices': list(range(10)), 'default': slot,
             'min': 0, 'max': 9, 'unit': '', 'group': 'build',
             'help': "Replace: which stock voice the character replaces (default: the base voice's slot). New engine "
                     'with Engine modes = all: which of the ten modes holds the character; slots 8-9 are reported as '
                     'female, 0-7 as male. A one-mode engine always uses slot 0.'},
            {'key': 'mode_name', 'label': 'Mode name', 'type': 'text', 'default': '', 'max_length': E.MAX_MODE_NAME,
             'min': None, 'max': None, 'unit': '', 'group': 'build', 'help': 'SAPI mode name (ASCII; default: the character name). The engine appends '
                                       '" (VoiceForge)" for a new engine, " (TruVoice)" when replacing.'},
            {'key': 'speaker', 'label': 'Speaker name', 'type': 'text', 'default': '', 'max_length': E.MAX_SPEAKER,
             'min': None, 'max': None, 'unit': '', 'group': 'build', 'help': 'SAPI speaker name (ASCII; default: the character name).'},
        ]
        return out

    # -- character -> engine settings -----------------------------------------------------------
    def settings(self, cv: Any, extreme: Optional[bool] = None) -> dict:
        """Resolve a CharacterVoice into ``{slot, engine_slot, base_slot, params, install_as, engine_modes,
        mode_count, female_from, mode_name, speaker, engine_clsid, phone, mode_index, notes, problems}``.

        ``params`` is the full raw parameter set of the character; ``slot`` the chosen mode slot (the
        ``slot`` option, default the base voice's); ``engine_slot`` the slot the built DLL actually
        holds the character in (0 for a one-mode engine); ``mode_index`` its SAPI mode index (+10 for
        the telephone twin); ``notes`` are hints that do not block a build. ``extreme`` (None = the switch or
        the character's own record) accepts the measured extreme ranges; ``tier`` is the worst tier of the
        parameters (:mod:`voiceforge.limits`) and ``crash`` lists crash-tier values (allowed in extreme mode
        for previews and export only)."""
        ext = _extreme(cv, extreme)
        probs: list[str] = []
        notes: list[str] = []
        try:
            base_slot = _slot_of(cv.voice)
        except ValidationError as e:
            return {'problems': [str(e)]}
        extra = cv.params or {}
        slot = extra.get('slot', base_slot)
        if not isinstance(slot, int) or isinstance(slot, bool) or not 0 <= slot <= 9:
            probs.append('slot must be 0..9')
            slot = base_slot
        install_as = extra.get('install_as', 'new-engine')
        if install_as not in ('new-engine', 'replace'):
            probs.append("install_as must be 'new-engine' or 'replace'")
            install_as = 'new-engine'
        engine_modes = extra.get('engine_modes', 'single')
        if engine_modes not in ENGINE_MODES:
            probs.append("engine_modes must be 'single' or 'all'")
            engine_modes = 'single'
        st = stock_params(base_slot)
        p = dict(st)
        lim = self._limits(base_slot, ext)
        for k in ('pitch_semitones', 'speed', 'formant_shift', 'breathiness'):
            v = getattr(cv, k)
            lo, hi = lim[k]
            if not lo - 1e-9 <= v <= hi + 1e-9:
                probs.append('%s %g outside %g..%g for %s' % (k, v, lo, hi, cv.voice))
        p['base_pitch'] = int(round(st['base_pitch'] * 2 ** (cv.pitch_semitones / 12.0)))
        p['base_speed'] = int(round(st['base_speed'] * cv.speed))
        s = cv.formant_shift
        if s != 1:
            for k in ('f1_scale', 'f3_scale', 'f4_scale'):
                p[k] = int(round(((1 + st[k] / 100.0) * s - 1) * 100))
            p['f2_scale'] = int(round(((1 + st['f2_scale'] / 100.0) * (1 + _F2_GAIN * (s - 1)) - 1) * 100))
            p['f5_hz'] = _shifted_f5(st['f5_hz'], s)
        b = cv.breathiness
        up = max(0.0, s - 1.0)                    # larger head: louder resonances, lower noise limits
        noise_comp = int(round(FORMANT_NOISE_STEPS * up))
        voice_trim = FORMANT_VOICE_TRIM_DB * up
        breath_cap = min(BREATH_MAX_ASPIRATION, BREATH_ASPIRATION_MAX[base_slot]) - noise_comp
        if b > 0:
            # louder breath clips on this voice (measured), so the slider stops at the voice's limit
            p['aspiration'] = int(round(max(st['aspiration'], min(breath_cap, st['aspiration'] + 22 * b))))
            p['open_quotient'] = int(max(st['open_quotient'], min(BREATH_MAX_OPEN_QUOTIENT[base_slot],
                                                                  st['open_quotient'] + round(4 * b))))
            if voice_trim:                        # louder resonances plus breath: keep the voicing in range
                p['voice_gain'] = _trimmed(p['voice_gain'], voice_trim * b)
        elif b < 0:
            p['aspiration'] = int(round(st['aspiration'] * (1 + b)))
            p['open_quotient'] = int(max(1, st['open_quotient'] + round(4 * b)))
        eff = cv.effect
        if eff is not None and eff not in EFFECTS:
            probs.append('unknown TruVoice effect %r (effects: %s)' % (eff, ', '.join(EFFECTS)))
        elif eff:
            p.update(EFFECTS[eff])
            if eff == 'whisper':
                p['aspiration'] = max(1, WHISPER_ASPIRATION[base_slot] - noise_comp)
            elif eff == 'hoarse':
                hoarse_cap = max(st['aspiration'], breath_cap - HOARSE_ASPIRATION_MARGIN)
                p['aspiration'] = min(hoarse_cap, p['aspiration'] + HOARSE_EXTRA_ASPIRATION)
                p['open_quotient'] = min(p['open_quotient'], HOARSE_MAX_OPEN_QUOTIENT)
                p['voice_gain'] = _trimmed(st['voice_gain'], HOARSE_VOICE_TRIM_DB[base_slot] + voice_trim)
            elif eff == 'robot':
                p['voice_gain'] = _trimmed(st['voice_gain'], ROBOT_VOICE_TRIM_DB[base_slot] + voice_trim)
        for k, v in extra.items():
            if k in _EXTRA_KEYS:
                continue
            if k not in E.PARAM_KEYS:
                probs.append('unknown TruVoice parameter %r' % k)
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                probs.append('%s must be a number' % k)
                continue
            p[k] = int(round(v))
        for k, v in p.items():
            spec = param_spec(k)
            lo, hi = spec.bounds(ext)
            if not lo <= v <= hi:
                probs.append('%s = %d outside %d..%d %s' % (k, v, lo, hi, spec.unit))
        explicit = bool(extra.get('mode_name') or extra.get('speaker'))
        if install_as == 'new-engine' or explicit:
            name = _ascii(extra.get('mode_name') or cv.name, E.MAX_MODE_NAME)
            speaker = _ascii(extra.get('speaker') or cv.name, E.MAX_SPEAKER)
        else:                                 # replace without new names: the slot keeps its stock names
            name, speaker = None, None
        for k in ('mode_name', 'speaker'):
            v = extra.get(k)
            if v and _ascii(v, 1000) != v.strip():
                probs.append('%s must be printable ASCII without %%' % k)
        clsid = extra.get('engine_clsid') or character_clsid(cv.name)
        if install_as == 'new-engine':
            try:
                b16 = uuid.UUID(str(clsid).strip('{}')).bytes_le
                if b16[15] < 20 or b16[:15] == uuid.UUID(E.ENGINE_CLSID.strip('{}')).bytes_le[:15]:
                    probs.append('engine_clsid must differ from the stock engine and end in a byte >= 0x14')
            except ValueError:
                probs.append('engine_clsid is not a GUID')
        phone = eff == 'telephone'
        single = install_as == 'new-engine' and engine_modes == 'single'
        engine_slot = 0 if single else slot
        if single:
            # one listed mode; the telephone twin (index 10) needs the ten normal slots listed before it
            mode_count = E.NUM_SLOTS + 1 if phone else 1
            female_from = 0 if base_slot >= 8 else 8
            if 'slot' in extra and slot != 0:
                notes.append('slot %d is not used: a one-mode engine holds the character in slot 0 (set Engine '
                             'modes to all to choose the slot)' % slot)
        else:
            mode_count = E.MAX_MODE_COUNT if phone else E.NUM_SLOTS
            female_from = 8
        whisper = eff == 'whisper'
        if whisper and p['aspiration'] < 1:
            probs.append('the whisper effect needs a whisper level (aspiration) of at least 1')
        notes += self._param_notes(p, engine_slot, base_slot, whisper)
        vals = dict(p)
        if engine_slot == 0:                       # the engine skips the frication scale for slot 0
            vals.pop('fric_scale', None)
        found = limits.assess('truvoice', vals, extreme=True)
        crash = [f.message for f in found if f.tier == 'crash']
        if not ext and not crash and engine_slot == 0:
            # slot 0 rendered such combinations (it ignores fric_scale), but the same numbers crash every other
            # slot: with extreme mode off they stay refused, as before round 3
            crash_elsewhere = [f.message for f in limits.crash_findings('truvoice', p)]
            probs += ['%s (crashes the engine in slots 1-9)' % m for m in crash_elsewhere]
        if crash and not ext:
            probs += ['%s (crashes the engine)' % m for m in crash]
        elif crash:
            notes.append('crash-tier values (previews and WAV export only; installing needs a double confirmation): '
                         + '; '.join(crash))
        tier = limits.worst(found)
        return {'tier': tier, 'crash': crash, 'extreme': ext,
                'slot': slot, 'engine_slot': engine_slot, 'base_slot': base_slot, 'params': p,
                'install_as': install_as, 'engine_modes': engine_modes if install_as == 'new-engine' else None,
                'mode_count': mode_count, 'female_from': female_from, 'mode_name': name, 'speaker': speaker,
                'engine_clsid': clsid if install_as == 'new-engine' else E.ENGINE_CLSID, 'phone': phone,
                'mode_index': engine_slot + (E.NUM_SLOTS if phone else 0), 'whisper': whisper, 'notes': notes,
                'problems': probs}

    @staticmethod
    def _param_notes(p: dict, engine_slot: int, base_slot: int, whisper: bool = False) -> list[str]:
        """Hints about raw values that build fine but do not do what one may expect (``whisper``: the whisper
        effect is on, so ``aspiration`` is the whisper level)."""
        out = []
        if engine_slot == 0:
            ignored = [k for k in E.SLOT0_IGNORED if p[k] != stock_params(0)[k]]
            if ignored:
                out.append('%s has (almost) no effect in slot 0, which holds this character; set Engine modes to '
                           'all (and another slot) or install as replace to use it' % ' and '.join(ignored))
        cap = BREATH_ASPIRATION_MAX[base_slot]
        if whisper:
            if p['aspiration'] > WHISPER_ASPIRATION[base_slot]:
                out.append('whisper level (aspiration) %d is above %d, where loud passages of %s may clip'
                           % (p['aspiration'], WHISPER_ASPIRATION[base_slot], _stock_label(base_slot)))
            if p['voice_gain'] > 0:
                out.append('whisper with voicing level %d: a breathy stage whisper; the voicing adds to the '
                           'level, so loud passages may clip' % p['voice_gain'])
        elif p['voice_gain'] > 0 and p['aspiration'] > max(cap, stock_params(base_slot)['aspiration']):
            out.append('aspiration %d is above %d, the level where loud passages of %s start to clip'
                       % (p['aspiration'], cap, _stock_label(base_slot)))
        elif p['voice_gain'] == 0:
            out.append('voicing level 0 without the whisper effect: the engine has almost no breath noise in '
                       'vowels, so the vowels nearly vanish; use the whisper effect instead')
        if F5_SAFE_MAX_HZ < p['f5_hz'] <= E.F5_BYPASS_HZ and p['b5_hz'] < 400:
            out.append('F5 %d Hz with B5 %d Hz sits just below the Nyquist frequency (5512 Hz): the output gets much '
                       'louder and clips from about %d Hz; use %d or less, above 5512 (bypassed), or a wider B5'
                       % (p['f5_hz'], p['b5_hz'], E.F5_CLIP_ZONE[0], F5_SAFE_MAX_HZ))
        oq_cap = BREATH_MAX_OPEN_QUOTIENT[base_slot]
        if p['open_quotient'] > max(oq_cap, stock_params(base_slot)['open_quotient']):
            out.append('open quotient %d is above %d, where %s starts to click'
                       % (p['open_quotient'], oq_cap, _stock_label(base_slot)))
        if p['jitter'] >= CLICK_RISK['jitter'] and p['open_quotient'] >= CLICK_RISK['open_quotient']:
            out.append('jitter %d with open quotient %d can produce clicks; keep the open quotient at %d or lower '
                       'for strong jitter' % (p['jitter'], p['open_quotient'], CLICK_RISK['open_quotient'] - 1))
        return out

    def validate(self, cv: Any, extreme: Optional[bool] = None) -> list[str]:
        """Problems of ``cv`` for this backend (``[]`` = fine)."""
        return list(self.settings(cv, extreme).get('problems', []))

    def tier_context(self, cv: Any) -> dict:
        """Context for :func:`voiceforge.limits.tier` / ``badge`` of the raw 'truvoice.*' sliders: the character's
        full resolved parameters (the base voice's stock values included; the consonant-noise scale left out in
        slot 0, which ignores it), so a badge says what :meth:`settings` reports in ``crash``. ``{}`` when the
        character cannot be resolved."""
        s = self.settings(cv, extreme=True)
        if 'params' not in s:
            return {}
        vals = dict(s['params'])
        if s.get('engine_slot') == 0:
            vals.pop('fric_scale', None)
        return vals

    def uses_extreme(self, cv: Any) -> bool:
        """True when ``cv`` is accepted only in extreme mode: :meth:`settings` with extreme mode off reports
        problems that the extreme ranges remove (a raw value or a common slider past its normal range, or a
        combination known to crash the engine, which normal mode refuses). Saved characters record this."""
        normal = self.settings(cv, extreme=False).get('problems') or []
        if not normal:
            return False
        return len(self.settings(cv, extreme=True).get('problems') or []) < len(normal)

    def make_dll(self, cv: Any, extreme: Optional[bool] = None) -> tuple[TruVoiceDLL, dict]:
        """The patched engine for ``cv`` (in memory) and its resolved settings. In extreme mode the DLL
        object remembers it (``TruVoiceDLL.extreme``), so rendering and saving it accept extreme values."""
        s = self.settings(cv, extreme)
        if s.get('problems'):
            raise ValidationError('invalid TruVoice character %r: %s' % (cv.name, '; '.join(s['problems'])), s['problems'])
        tv = self.base_dll().copy()
        tv.extreme = True if s.get('extreme') else None
        es = s['engine_slot']
        tv.set_params(es, s['params'])
        tv.set_whisper(es, s['whisper'])
        if s['install_as'] == 'new-engine':
            key = 'VFTV_' + s['engine_clsid'][1:9]
            tv.new_identity(s['engine_clsid'], key)
            tv.set_suffix(NEW_ENGINE_SUFFIX)
            tv.rename_mode(es, name=s['mode_name'], speaker=s['speaker'])
            for i in range(min(s['mode_count'], E.NUM_SLOTS)):
                if i != es:            # listed copies of stock voices: unambiguous names per character
                    tv.rename_mode(i, name=_spare_name(cv.name, i))
            tv.set_female_from(s['female_from'])
        elif s['mode_name']:
            tv.rename_mode(es, name=s['mode_name'], speaker=s['speaker'])
        tv.set_mode_count(s['mode_count'])
        return tv, s

    def preview(self, cv: Any, text: str, extreme: Optional[bool] = None) -> tuple[np.ndarray, int]:
        """Render ``text`` with the character's engine (in its own process: a crash-tier value only fails
        this render, with :class:`EngineError`)."""
        from .render import PITCH_RANGE, SPEED_RANGE, render
        tv, s = self.make_dll(cv, extreme)
        pcm, rate = render(text, mode=s['mode_index'], dll=tv, pitch=_render_value(s['params']['base_pitch'], PITCH_RANGE),
                           speed=_render_value(s['params']['base_speed'], SPEED_RANGE))
        n = int(np.count_nonzero(np.abs(pcm.astype(np.int32)) >= 32767))
        if n:
            log.warning('the preview of %s clips (%d samples at full scale): lower breathiness, head size, '
                        'aspiration, jitter or the voicing level', cv.name, n)
        return pcm, rate

    def level_report(self, cv: Any, texts: Optional[tuple] = None) -> dict:
        """Render ``texts`` (default :data:`CALIBRATION_TEXTS`) with the character's engine and report
        ``{'peak_db', 'clipped', 'samples', 'clipped_ratio', 'ok'}`` (``ok``: no sample at full scale).
        Needs the renderer (Windows, sapi4render); a guide, not a guarantee for every text."""
        from .render import PITCH_RANGE, SPEED_RANGE, render
        tv, s = self.make_dll(cv)
        peak, clipped, total = 0, 0, 0
        for t in texts or CALIBRATION_TEXTS:
            pcm, _ = render(t, mode=s['mode_index'], dll=tv, pitch=_render_value(s['params']['base_pitch'], PITCH_RANGE),
                            speed=_render_value(s['params']['base_speed'], SPEED_RANGE))
            a = np.abs(pcm.astype(np.int32))
            peak = max(peak, int(a.max()) if len(a) else 0)
            clipped += int(np.count_nonzero(a >= 32767))
            total += len(a)
        return {'peak_db': round(20 * math.log10(max(peak, 1) / 32767.0), 2), 'clipped': clipped, 'samples': total,
                'clipped_ratio': clipped / float(total or 1), 'ok': clipped == 0}

    # -- build / install ------------------------------------------------------------------------
    def build(self, cv: Any, out_dir: str, extreme: Optional[bool] = None) -> dict:
        """Write the character's DLL into ``out_dir``. Crash-tier values build in extreme mode (for WAV
        export and testing); the result's ``tier`` / ``crash`` say so and :meth:`install_plan` refuses them
        unless confirmed twice."""
        from ..character import slug
        tv, s = self.make_dll(cv, extreme)
        os.makedirs(out_dir, exist_ok=True)
        dll_path = os.path.join(out_dir, '%s_tv_enua.dll' % slug(cv.name))
        tv.save(dll_path, extreme=bool(s.get('extreme')))
        idx = s['mode_index']
        guid = tv.mode_guids()[idx]
        m = tv.modes[s['engine_slot']]
        mode_name = m.name + (' (Phone Optimized)' if s['phone'] else tv.suffix)
        notes = []
        if s['install_as'] == 'new-engine':
            listed = len(tv.mode_guids())
            notes.append('Installs as an additional TruVoice engine (%s, CLSID %s) next to the stock one; the stock '
                         'voices are not changed. The engine lists %s.'
                         % (tv.engine_key, tv.engine_clsid,
                            'only "%s"' % mode_name if listed == 1 else
                            '%d modes: "%s" and spare copies of stock voices' % (listed, mode_name)))
        else:
            notes.append('Replaces the installed tv_enua.dll (a backup of the original is kept): every program and '
                         'character that uses "%s" hears this voice.' % (_stock_label(s['engine_slot'])))
            if (s['engine_slot'] == 0 and not s['whisper']
                    and s['params']['aspiration'] != E.stock_params(0)['aspiration']):
                notes.append('Slot 0 breathiness (aspiration) is also applied to the first 0.1-0.2 s of every '
                             'utterance of the other TruVoice voices.')
        notes += s.get('notes', [])
        if s['phone']:
            notes.append('telephone effect: the mode is the 8 kHz "Phone Optimized" twin.')
        return {'tier': s.get('tier', 'ok'), 'crash': list(s.get('crash', [])),
                'extreme': limits.rank(s.get('tier', 'ok')) >= limits.rank('extreme'),
                'files': [dll_path], 'dll': dll_path, 'mode_guid': guid, 'mode_name': mode_name,
                'engine_clsid': tv.engine_clsid, 'engine_key': tv.engine_key, 'install_as': s['install_as'],
                'engine_modes': s['engine_modes'], 'mode_count': tv.mode_count, 'slot': s['engine_slot'],
                'base_slot': s['base_slot'], 'params': s['params'], 'notes': notes,
                'agent': self.agent_settings(cv, {'mode_guid': guid, 'mode_name': mode_name, 'params': s['params']})}

    def install_plan(self, cv: Any, built: dict, confirm_crash: int = 0):
        """:class:`voiceforge.install.InstallPlan` (replace) or :class:`voiceforge.tv.install.TruVoiceEnginePlan`
        (new engine; write it with ``plan.write_script(path)`` or :func:`voiceforge.tv.install.write_install_script`).
        The engine plan names the character's mode (``built['mode_guid']``) as its TTSModeID.

        A DLL with crash-tier values (read back from the built file, :meth:`TruVoiceDLL.crash_findings`) gets
        a plan error, so no script is written, unless ``confirm_crash=2`` (asked twice): a crash inside MS
        Agent closes the whole program."""
        from . import install as tvi
        dll = built.get('dll') or next((f for f in built.get('files', []) if f.lower().endswith('.dll')), None)
        if not dll:
            raise VoiceForgeError('the build result has no DLL; build the character first')
        # the planners re-read the DLL and add the crash check themselves (voiceforge.install.check_crash)
        if built.get('install_as', 'new-engine') == 'replace':
            plan = tvi.plan_replace(dll, confirm_crash=confirm_crash)
        else:
            plan = tvi.plan_add_engine(dll, description='VoiceForge character %s' % _ascii(cv.name, 60),
                                       mode_guid=built.get('mode_guid'), confirm_crash=confirm_crash)
        try:
            TruVoiceDLL.load(dll)
        except (VoiceForgeError, OSError) as e:      # unreadable: fall back to what the build reported
            log.info('crash check of %s skipped: %s', dll, e)
            errs = limits.require_crash_confirmation(list(built.get('crash') or []), confirm_crash,
                                                     'the TruVoice character %r' % cv.name)
            plan.errors += [e2 for e2 in errs if e2 not in plan.errors]
        return plan

    def agent_settings(self, cv: Any, built: Optional[dict] = None) -> dict:
        """TTSModeID / Pitch / Speed for MS Agent (computed without building when ``built`` is None)."""
        if built and built.get('mode_guid') and built.get('params'):
            guid, mode_name, p = built['mode_guid'], built.get('mode_name'), built['params']
        else:
            s = self.settings(cv)
            if s.get('problems'):
                return {'TTSModeID': None, 'Pitch': None, 'Speed': None, 'notes': s['problems']}
            p = s['params']
            guid = mode_guid(s['engine_clsid'], s['mode_index'])
            if s['phone']:
                mode_name = (s['mode_name'] or STOCK_MODES[s['engine_slot']][0]) + ' (Phone Optimized)'
            elif s['install_as'] == 'new-engine':
                mode_name = s['mode_name'] + NEW_ENGINE_SUFFIX
            else:
                mode_name = (s['mode_name'] or STOCK_MODES[s['engine_slot']][0]) + E.STOCK_SUFFIX
        from .render import PITCH_RANGE, SPEED_RANGE
        pitch, speed = _render_value(p['base_pitch'], PITCH_RANGE), _render_value(p['base_speed'], SPEED_RANGE)
        notes = ['TruVoice pitch is in Hz (50..400) and speed in words/min (50..250). Put Pitch and Speed '
                 'in the character (.acs): they reproduce the preview exactly. The tags give nearly the same '
                 'voice (the intonation differs slightly, about 3 Hz on average).']
        if pitch is None or speed is None:
            notes.append('extreme %s: TruVoice refuses it as a Pitch/Speed setting, so leave it unset in the character; '
                         'the mode speaks with it by default' % ' and '.join(
                             x for x, v in (('pitch %d Hz' % p['base_pitch'], pitch),
                                            ('speed %d words/min' % p['base_speed'], speed)) if v is None))
        tags = ''.join(t % v for t, v in (('\\Pit=%d\\ ', pitch), ('\\Spd=%d\\ ', speed)) if v is not None)
        return {'TTSModeID': guid, 'mode_name': mode_name, 'Pitch': pitch, 'Speed': speed, 'tags': tags,
                'notes': notes}

    def presets(self, voice: Optional[str] = None) -> list[dict]:
        """Ready-made TruVoice characters (each validated against this backend)."""
        from ..character import CharacterVoice
        defs = [
            ('robot', 'Robot', 'Adult Male #1', dict(pitch_semitones=-2, speed=0.9, effect='robot'),
             'Flat, buzzy machine voice.'),
            ('wizard', 'Old wizard', 'Adult Male #4', dict(pitch_semitones=-1, speed=0.8, breathiness=0.5,
                                                          params={'jitter': 6, 'shimmer': 5}),
             'Slow, breathy and a little shaky.'),
            ('kid', 'Kid', 'Adult Female #2', dict(pitch_semitones=5, speed=1.1, formant_shift=1.15),
             'Small head, high voice.'),
            ('giant', 'Giant', 'Adult Male #5', dict(pitch_semitones=-6, speed=0.8, formant_shift=0.88,
                                                     params={'tilt': -60}),
             'Huge, slow and dark.'),
            ('parrot', 'Parrot', 'Adult Female #1', dict(pitch_semitones=4, speed=1.25, formant_shift=1.08,
                                                         params={'pulse_shape': 24, 'intonation': 60000}),
             'Squawky, fast and very sing-song.'),
            ('ghost', 'Ghost', 'Adult Female #2', dict(speed=0.75, effect='whisper'), 'A slow whisper.'),
            ('chipmunk', 'Chipmunk', 'Adult Male #8', dict(pitch_semitones=9, speed=1.35, formant_shift=1.2),
             'Tiny, fast and squeaky.'),
            ('announcer', 'Radio announcer', 'Adult Male #4', dict(pitch_semitones=-1, speed=1.05,
                                                                  params={'intonation': 45000, 'pulse_shape': 20}),
             'Deep, bright and lively.'),
        ]
        out = []
        for pid, label, base, kw, desc in defs:
            if voice and voice != base:
                continue
            cv = CharacterVoice(name=label, engine='truvoice', voice=base, description=desc, **kw)
            probs = self.validate(cv)
            if probs:
                log.warning('preset %s invalid: %s', pid, probs)
                continue
            out.append({'id': 'truvoice/' + pid, 'label': label, 'description': desc, 'character': cv})
        return out


BACKEND = TruVoiceBackend()


def get_backend() -> TruVoiceBackend:
    return BACKEND


def _register() -> None:
    try:
        from ..character import register_backend
    except ImportError:                          # character module not present (older tree)
        return
    register_backend('truvoice', BACKEND, replace=False)


_register()
