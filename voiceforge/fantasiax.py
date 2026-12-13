"""Fantasia X: the live-effects SAPI 4 engine (ARCHITECTURE.md section 11).

``tools/fantasiax/FantasiaX.dll`` is a 32-bit SAPI 4 text-to-speech engine. Each of its modes runs
an ORIGINAL engine underneath (Microsoft Sam/Mary/Mike or any msttssyn voice, L&H TruVoice, L&H
TTS3000 or any other SAPI 4 engine) and processes that engine's audio with an effect chain from
:mod:`voiceforge.fx` (the C library ``tools/fantasiax/fxdsp``) while it plays. Word, lip-sync
(``Visual``) and bookmark notifications are passed through, with the chain's latency compensated,
so an MS Agent character's mouth stays in sync (docs/formats/fantasiax.md).

The DLL reads ``FantasiaX.json`` next to itself (``%FANTASIAX_CONFIG%`` overrides it)::

    {"version": 1,
     "modes": [{"mode_guid": "{...}", "name": "Sam (Fantasia X: Vibrato)", "gender": 2, "age": 30,
                "base": {"kind": "msttssyn", "mode_guid": "{C5C35D60-DA44-11D1-B1F1-0000F803E456}"},
                "chain": [{"effect": "vibrato", "depth": 50.0, "rate": 5.5}],
                "description": "..."}]}

This module edits that file and plans the installation:

* :class:`FantasiaXConfig` / :class:`FantasiaXMode` / :class:`BaseVoice` with CRUD and validation
  (unique GUIDs and names, chains checked against :data:`voiceforge.fx.EFFECTS`, live effects only);
  :func:`load_config` / :func:`save_config`;
* :func:`dll_path` (the built DLL, built with MSVC on demand), :func:`dll_info`;
* :func:`preview` / :func:`render`: speak through FantasiaX.dll with ``sapi4render --engine-dll``,
  no registry, nothing installed;
* syllable kits (:func:`ensure_kit`, :func:`mode_kit`): the emotion styles make their laughs,
  giggles and sobs from the base voice's own "hah", "hee", "huh", which VoiceForge renders through
  FantasiaX.dll the first time such a mode is previewed or installed and keeps in
  ``<work>/fantasiax/kits`` (a recording of the engine's voice: never in the repository); the
  install copies them into ``<install folder>\\kits``;
* :func:`plan_install` / :func:`plan_uninstall` and :func:`write_install_script` /
  :func:`write_uninstall_script`: elevated PowerShell scripts. VoiceForge never runs them. A
  private base engine (``base.dll``) outside the Windows and Program Files folders is copied into
  the install folder (``bases\\``) and SHA-256 checked, and base engines with values known to crash
  the original engine (:func:`crash_findings`) need ``confirm_crash=2`` (ROADMAP.md D.3);
* :func:`agent_snippet`: code that makes an MS Agent character use a mode; :func:`agent_problem`
  says why MS Agent cannot use a mode yet (not installed, mode not in the installed file);
* Wave Synth voices (:mod:`voiceforge.wavesynth`) live in MS Agent: :meth:`FantasiaXConfig.add_wavesynth`
  makes a mode whose chain is one ``wavesynth`` element (:func:`wavesynth_chain`). Its Microsoft reader
  (Sam, Mary or Mike) reads the text as usual; FantasiaX.dll takes the reader's phones of each line from
  the engine (it patches msttssyn.dll 4.0.4.2512 in memory, never on disk: tools/fantasiax/wshook.cpp)
  and speaks them with the Wave Synth in C, exactly as the Wave Synth page sounds;
  :func:`wavesynth_reader_problem` says when the installed reader cannot be heard;
* :data:`STARTER_SET` / :func:`starter_config`: twenty ready-made modes (fun presets on Sam, Mary
  and Mike, and on the TruVoice voices of Genie, Peedy, Merlin and Robby). They ship as
  ``tools/fantasiax/FantasiaX.json`` (:func:`bundled_config_path`) and :func:`load_config` starts
  from them until the user saves a list of their own;
* :func:`write_scripts` and ``python -m voiceforge.fantasiax starter|modes|add-wavesynth|say|install-script``.

How MS Agent finds a TTS engine (verified by disassembly of AgentSvr.exe 2.0 and speech.dll, see
docs/formats/fantasiax.md section 4): speech.dll's TTS enumerator lists the engines named by the
values of ``HKLM\\SOFTWARE\\[WOW6432Node\\]Voice\\TextToSpeech\\Engine`` and creates each one with
``CoCreateInstance(clsid, ITTSEnumW)`` every time, unless an ``Engine\\{clsid}`` cache key exists and
can be opened with KEY_ALL_ACCESS (then it serves ``Mode0..N`` while ``Dirty`` = 0). Fantasia X
therefore registers its COM class and an engine value and creates **no** cache key, so edits to
FantasiaX.json show up the next time a program starts speech. Agent picks a mode by the
character's ``TTSModeID`` (``Character.TTSModeID`` or the .acs voice setting), else by language,
gender, age and style through ``ITTSFind``; Fantasia X modes never carry TTSFEATURE_PREFERRED and
get a style of their own, so characters without a TTSModeID keep their original voice.

Nothing here writes the registry or a system folder.
"""
from __future__ import annotations

import copy
import datetime
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional, Tuple, Union

import numpy as np

from . import paths
from .errors import EngineError, InstallError, ValidationError, VoiceForgeError
from .install import InstallPlan, InstallStep, MANIFEST_VERSION, is_elevated

log = logging.getLogger('voiceforge.fantasiax')

PathLike = Union[str, os.PathLike]

#: Fantasia X's engine CLSID (also the gEngineID of every mode); tools/fantasiax/sapi4x.h.
CLSID = '{813483B3-15BB-4B55-8875-EC61C5BBED83}'
#: Value name of the engine under HKLM\SOFTWARE\[WOW6432Node\]Voice\TextToSpeech\Engine.
ENGINE_NAME = 'VoiceForgeFantasiaX'
#: COM class description written at install.
CLASS_DESCRIPTION = 'VoiceForge Fantasia X Text to Speech Engine'
DLL_NAME = 'FantasiaX.dll'
CONFIG_NAME = 'FantasiaX.json'
CONFIG_VERSION = 1
#: uuid5 namespace for deterministic mode GUIDs (same base + same name = same GUID on every machine).
MODE_NAMESPACE = uuid.UUID('14B87914-EF87-4054-876C-AFB4ADE7012A')
#: Install record id (``%ProgramData%\VoiceForge\installed\fantasiax.json``).
ITEM_ID = 'fantasiax'
#: Mode names are WCHAR[262] in TTSMODEINFOW.
MAX_NAME = 261

MS_ENGINE_CLSID = '{E0725551-286F-11D0-8E73-00A0C9083363}'
TRUVOICE_ENGINE_CLSID = '{CA141FD0-AC7F-11D1-97A3-0060082730FF}'
TTS3000_ENGINE_CLSID = '{5FB67320-BF4B-11D1-AF19-444553540000}'

#: base.kind -> engine CLSID asked from the DLL (None: base.clsid is required)
BASE_KINDS: dict[str, Optional[str]] = {'msttssyn': MS_ENGINE_CLSID, 'truvoice': TRUVOICE_ENGINE_CLSID, 'clsid': None}

#: Effects built into FantasiaX.dll itself (tools/fantasiax/fxchain.cpp) for tests and diagnostics.
#: ``params``: key -> (min, max, default, unit, help).
BUILTIN_EFFECTS: dict[str, dict] = {
    'passthrough': {'label': 'Pass-through', 'help': 'No change; runs the audio through the effect path (a test).',
                    'params': {}},
    'latency_test': {'label': 'Latency test', 'help': 'Delays the audio and reports that latency, which Fantasia X '
                     'removes again: the result must equal the input (a test of the lip-sync compensation).',
                     'params': {'samples': (0, 22050, 512, 'samples', 'Delay in samples (at most one second).')}},
    'gain': {'label': 'Gain', 'help': 'Makes the voice louder or quieter by a fixed number of decibels.',
             'params': {'db': (-96.0, 48.0, 0.0, 'dB', 'Volume change in decibels; -6 halves the amplitude.')}},
}

#: The chain element of a Wave Synth voice (:func:`wavesynth_chain`): the only element of its chain.
WAVESYNTH_EFFECT = 'wavesynth'
#: msttssyn.dll whose phones FantasiaX.dll can hear (tools/fantasiax/wshook.cpp: PE TimeDateStamp, image size)
WAVESYNTH_READER_BUILD = (0x369BD86F, 0xD2000)
_WAVESYNTH_KEYS = ('effect', 'voice', 'settings', 'seed', 'enabled', 'label')

#: Help texts of the per-mode settings (the GUI builds tooltips from them).
MODE_FIELDS_HELP = {
    'name': 'The voice name SAPI 4 programs show, e.g. "Sam (Fantasia X: Vibrato)".',
    'mode_guid': 'The TTS mode GUID; MS Agent programs select the voice with it (Character.TTSModeID).',
    'base': 'The original voice that speaks underneath the effects.',
    'chain': 'The effects applied live to the base voice, in order.',
    'gender': 'Gender reported to programs that pick a voice by gender (empty = the base voice\'s).',
    'age': 'Age reported to programs that pick a voice by age (empty = the base voice\'s).',
    'description': 'Free text for you; not shown by SAPI 4 programs.',
    'speaker': 'Speaker name reported to programs (empty = the base voice\'s).',
    'style': 'Style reported to programs (empty = the base voice\'s style plus "(Fantasia X)").',
    'seed': 'Random seed of the effects (the same seed gives the same random wobbles every time).',
    'kit': 'Syllable kit (.vfkit) for the laughing, giggling and sobbing styles: the base voice\'s own "hah", '
           '"hee" and "huh". Empty = the kit VoiceForge renders for the base voice the first time such a mode '
           'is previewed or installed.',
}

_GENDERS = {'neutral': 0, 'female': 1, 'male': 2}
_GUID_RE = re.compile(r'^\{?[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}?$')
_CREATE_NO_WINDOW = 0x08000000


# =============================================================================================
# stock base voices (notes/sapi4-oracle.md section 3)
# =============================================================================================
def _stock_bases() -> list[dict]:
    out = [
        {'key': 'sam', 'label': 'Sam', 'kind': 'msttssyn', 'mode_guid': '{C5C35D60-DA44-11D1-B1F1-0000F803E456}', 'gender': 2},
        {'key': 'mary', 'label': 'Mary', 'kind': 'msttssyn', 'mode_guid': '{C77C5170-2867-11D0-847B-444553540000}', 'gender': 1},
        {'key': 'mike', 'label': 'Mike', 'kind': 'msttssyn', 'mode_guid': '{C77C5160-2867-11D0-847B-444553540000}', 'gender': 2},
    ]
    tv_speakers = ['Peter', 'Sidney', 'Eddie', 'Douglas', 'Biff', 'Amos', 'Melvin', 'Alex', 'Wanda', 'Julia']
    for i, spk in enumerate(tv_speakers):
        female = i >= 8
        n = (i - 8 + 1) if female else i + 1
        out.append({'key': 'truvoice_%s%d' % ('f' if female else 'm', n),
                    'label': 'TruVoice %s #%d (%s)' % ('Female' if female else 'Male', n, spk),
                    'kind': 'truvoice', 'mode_guid': '{CA141FD0-AC7F-11D1-97A3-0060082730%02X}' % i,
                    'gender': 1 if female else 2})
    from .install import LH_VOICES
    for code, (langid, lang, f_clsid, m_clsid) in sorted(LH_VOICES.items()):
        for g, guid in ((1, f_clsid), (2, m_clsid)):
            out.append({'key': 'lh_%s_%s' % (code, 'f' if g == 1 else 'm'),
                        'label': 'L&H %s %s' % (lang, 'Female' if g == 1 else 'Male'),
                        'kind': 'clsid', 'clsid': TTS3000_ENGINE_CLSID, 'mode_guid': guid, 'gender': g})
    return out


STOCK_BASES: list[dict] = _stock_bases()


def stock_base(key: str) -> dict:
    """A stock base voice by key ('sam', 'truvoice_m1', 'lh_eng_f', ...), label or mode GUID."""
    k = str(key).strip().lower()
    for b in STOCK_BASES:
        if k in (b['key'], b['label'].lower(), b['mode_guid'].lower(), b['mode_guid'].lower().strip('{}')):
            return dict(b)
    raise ValidationError('unknown base voice %r' % (key,), ['unknown base voice %r (known: %s)'
                                                            % (key, ', '.join(b['key'] for b in STOCK_BASES))])


def _braced(g: str) -> str:
    return '{%s}' % str(uuid.UUID(str(g).strip().strip('{}'))).upper()


def _is_guid(g: Any) -> bool:
    return isinstance(g, str) and bool(_GUID_RE.match(g.strip()))


# =============================================================================================
# model
# =============================================================================================
@dataclass
class BaseVoice:
    """The original voice under a mode. ``kind``: 'msttssyn' (Microsoft engine, default DLL = the
    registered one; a private copy of msttssyn.dll makes it speak the .vce voices of that copy's
    folder), 'truvoice' (tv_enua.dll or a patched copy with ``clsid``) or 'clsid' (any registered
    SAPI 4 engine, e.g. L&H TTS3000; ``clsid`` required, ``dll`` optional). ``mode_guid`` selects the
    base mode."""
    kind: str
    mode_guid: str
    dll: Optional[str] = None
    clsid: Optional[str] = None

    def to_dict(self) -> dict:
        d: dict = {'kind': self.kind, 'mode_guid': self.mode_guid}
        if self.dll:
            d['dll'] = self.dll
        if self.clsid:
            d['clsid'] = self.clsid
        return d

    @classmethod
    def from_dict(cls, d: dict) -> 'BaseVoice':
        if not isinstance(d, dict):
            raise ValidationError('base must be an object', ['base must be an object, not %r' % (d,)])
        return cls(kind=str(d.get('kind', 'msttssyn')), mode_guid=str(d.get('mode_guid', '')),
                   dll=d.get('dll') or None, clsid=d.get('clsid') or None)

    def engine_clsid(self) -> Optional[str]:
        return self.clsid or BASE_KINDS.get(self.kind)

    def resolved_dll(self, rel_to: Optional[str] = None) -> Optional[str]:
        """``dll`` as FantasiaX.dll resolves it: environment variables expanded and a relative path
        taken from ``rel_to`` (the folder of the FantasiaX.json); None without ``dll``."""
        if not self.dll:
            return None
        p = os.path.expandvars(str(self.dll))
        if not os.path.isabs(p) and rel_to:
            p = os.path.join(rel_to, p)
        return os.path.abspath(p)

    def problems(self, check_files: bool = False, rel_to: Optional[str] = None) -> list[str]:
        p = []
        if self.kind not in BASE_KINDS:
            p.append('base.kind must be one of %s, not %r' % (', '.join(BASE_KINDS), self.kind))
        if not _is_guid(self.mode_guid):
            p.append('base.mode_guid %r is not a GUID' % self.mode_guid)
        if self.clsid is not None and not _is_guid(self.clsid):
            p.append('base.clsid %r is not a GUID' % self.clsid)
        if self.kind == 'clsid' and not self.clsid:
            p.append('base.kind "clsid" needs base.clsid')
        if self.clsid and _is_guid(self.clsid) and _braced(self.clsid) == CLSID:
            p.append('a Fantasia X mode cannot use Fantasia X as its base')
        if self.dll and check_files and not os.path.isfile(self.resolved_dll(rel_to) or ''):
            p.append('base.dll %s does not exist' % self.dll)
        if self.dll and os.path.basename(self.dll).lower() == DLL_NAME.lower():
            p.append('base.dll cannot be FantasiaX.dll')
        return p


@dataclass
class FantasiaXMode:
    """One Fantasia X voice: a base voice plus an effect chain (docs/formats/fantasiax.md section 2)."""
    mode_guid: str
    name: str
    base: BaseVoice
    chain: list = field(default_factory=list)
    gender: Optional[int] = None
    age: Optional[int] = None
    description: str = ''
    speaker: Optional[str] = None
    style: Optional[str] = None
    seed: int = 1
    kit: Optional[str] = None

    def to_dict(self) -> dict:
        d: dict = {'mode_guid': self.mode_guid, 'name': self.name, 'base': self.base.to_dict(),
                   'chain': copy.deepcopy(self.chain)}
        for k in ('gender', 'age', 'speaker', 'style'):
            v = getattr(self, k)
            if v is not None:
                d[k] = v
        if self.seed != 1:
            d['seed'] = self.seed
        if self.kit:
            d['kit'] = self.kit
        if self.description:
            d['description'] = self.description
        return d

    def resolved_kit(self, rel_to: Optional[str] = None) -> Optional[str]:
        """``kit`` as FantasiaX.dll resolves it (environment variables expanded, a relative path taken
        from ``rel_to``, the folder of the FantasiaX.json); None without ``kit``."""
        if not self.kit:
            return None
        p = os.path.expandvars(str(self.kit))
        if not os.path.isabs(p) and rel_to:
            p = os.path.join(rel_to, p)
        return os.path.abspath(p)

    @classmethod
    def from_dict(cls, d: dict) -> 'FantasiaXMode':
        if not isinstance(d, dict):
            raise ValidationError('a mode must be an object', ['mode %r is not an object' % (d,)])
        g = d.get('gender')
        if isinstance(g, str):
            g = _GENDERS.get(g.strip().lower(), g)
        return cls(mode_guid=str(d.get('mode_guid', '')), name=str(d.get('name', '')),
                   base=BaseVoice.from_dict(d.get('base') or {}), chain=list(d.get('chain') or []),
                   gender=g, age=d.get('age'), description=str(d.get('description') or ''),
                   speaker=d.get('speaker'), style=d.get('style'), seed=int(d.get('seed', 1)),
                   kit=d.get('kit') or None)

    def chain_problems(self, extreme: bool = False) -> list[str]:
        """Problems of the effect chain: unknown effects, effects that cannot run live, parameters
        outside the recommended (or, with ``extreme``, the hard) range."""
        return chain_problems(self.chain, extreme=extreme)

    def problems(self, extreme: bool = False, check_files: bool = False, rel_to: Optional[str] = None) -> list[str]:
        p = []
        where = 'mode %r' % (self.name or self.mode_guid)
        if not _is_guid(self.mode_guid):
            p.append('%s: mode_guid %r is not a GUID' % (where, self.mode_guid))
        elif _braced(self.mode_guid) == '{00000000-0000-0000-0000-000000000000}':
            p.append('%s: mode_guid must not be the null GUID' % where)
        elif _braced(self.mode_guid) in _STOCK_GUIDS:
            p.append('%s: mode_guid %s belongs to an original voice; use a fresh GUID' % (where, self.mode_guid))
        if not self.name.strip():
            p.append('%s: the name is empty' % where)
        if len(self.name) > MAX_NAME:
            p.append('%s: the name is longer than %d characters' % (where, MAX_NAME))
        if any(ord(c) < 32 for c in self.name):
            p.append('%s: the name has control characters' % where)
        if self.gender is not None and self.gender not in (0, 1, 2):
            p.append('%s: gender must be 0 (neutral), 1 (female) or 2 (male), not %r' % (where, self.gender))
        if self.age is not None and (not isinstance(self.age, int) or not 0 <= self.age <= 200):
            p.append('%s: age must be 0..200' % where)
        if not isinstance(self.seed, int) or not 0 <= self.seed <= 0xFFFFFFFF:
            p.append('%s: seed must be 0..4294967295' % where)
        if self.kit is not None and (not isinstance(self.kit, str) or any(ord(c) < 32 for c in self.kit)):
            p.append('%s: kit must be the path of a .vfkit file' % where)
        p += ['%s: %s' % (where, x) for x in self.base.problems(check_files, rel_to)]
        if _is_guid(self.mode_guid) and _is_guid(self.base.mode_guid) and _braced(self.mode_guid) == _braced(self.base.mode_guid):
            p.append('%s: mode_guid equals the base mode GUID' % where)
        p += ['%s: %s' % (where, x) for x in self.chain_problems(extreme)]
        if is_wavesynth(self.chain) and self.base.kind != 'msttssyn':
            p.append('%s: the Wave Synth reads with a Microsoft voice (Sam, Mary, Mike or another msttssyn voice), '
                     'not with %s' % (where, self.base.kind))
        return p


_STOCK_GUIDS = frozenset(_braced(b['mode_guid']) for b in STOCK_BASES)


def _fx():
    """voiceforge.fx, or None when it cannot be imported (the effects package is optional for
    editing; chains are then only checked structurally)."""
    try:
        from . import fx
        return fx
    except Exception as e:          # noqa: BLE001 - any import problem means "not available"
        log.debug('voiceforge.fx unavailable: %s', e)
        return None


def _builtin_problems(entry: dict) -> list[str]:
    name = entry.get('effect')
    spec = BUILTIN_EFFECTS[name]
    params = dict(entry.get('params') or {}, **{k: v for k, v in entry.items() if k not in ('effect', 'params', 'enabled', 'label')})
    p = []
    for k, v in params.items():
        if k not in spec['params']:
            p.append('%s has no parameter %r' % (name, k))
            continue
        lo, hi = spec['params'][k][:2]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            p.append('%s.%s must be a number %g..%g' % (name, k, lo, hi))
    return p


#: Emotion styles (whole-utterance effects) one live chain may hold (MAX_UTT in fxdsp/fx_chain.c).
MAX_LIVE_STYLES = 16


def chain_problems(chain: Any, extreme: bool = False) -> list[str]:
    """Every problem of an effect chain for Fantasia X (empty list = fine). Built-in diagnostic
    effects (:data:`BUILTIN_EFFECTS`) may only be combined with each other (the DLL runs a chain
    either itself or entirely in the fxdsp library). The emotion styles run live on each whole
    utterance (Fantasia X holds the line until the engine has finished it), at most
    :data:`MAX_LIVE_STYLES` of them in one chain."""
    if chain is None:
        return []
    if not isinstance(chain, list):
        return ['the chain must be a list of effects']
    if is_wavesynth(chain):
        return _wavesynth_problems(chain)
    probs: list[str] = []
    builtin = [isinstance(e, dict) and e.get('effect') in BUILTIN_EFFECTS for e in chain]
    if any(builtin) and not all(builtin):
        probs.append('the built-in test effects (%s) cannot be mixed with other effects' % ', '.join(BUILTIN_EFFECTS))
    others = []
    for i, e in enumerate(chain):
        if not isinstance(e, dict) or not isinstance(e.get('effect'), str):
            probs.append('effect %d: needs an "effect" name' % (i + 1))
        elif e['effect'] in BUILTIN_EFFECTS:
            probs += ['effect %d: %s' % (i + 1, x) for x in _builtin_problems(e)]
        else:
            others.append((i, e))
    if not others:
        return probs
    fx = _fx()
    if fx is None:
        return probs + ['voiceforge.fx is not available: effect %r cannot be checked' % others[0][1]['effect']]
    styles = 0
    for i, e in others:
        try:
            name = fx.effect_name(e['effect'])
        except ValidationError as err:
            probs.append('effect %d: %s' % (i + 1, err))
            continue
        if not getattr(fx.EFFECTS[name], 'live', True):
            probs.append('effect %d: %s works in renders only, not live in Fantasia X' % (i + 1, name))
        elif fx.changes_length([e]):
            styles += 1                 # an emotion style: Fantasia X runs it on each whole utterance
    if styles > MAX_LIVE_STYLES:
        probs.append('the chain has %d emotion styles; Fantasia X runs at most %d in one chain' % (styles, MAX_LIVE_STYLES))
    try:
        fx.validate_chain([e for _, e in others], extreme=extreme)
    except ValidationError as err:
        probs += list(err.problems or [str(err)])
    return probs


def normalize_chain(chain: list) -> list:
    """The chain as FantasiaX.json stores it: every parameter explicit and melodies baked into
    notes (:func:`voiceforge.fx.chain_to_json`), so the C library needs nothing else. Built-in test
    chains are kept as they are."""
    if not chain or all(isinstance(e, dict) and e.get('effect') in BUILTIN_EFFECTS for e in chain):
        return copy.deepcopy(list(chain or []))
    if is_wavesynth(chain):             # the engine settings made again from the page's voice
        e = chain[0]
        if isinstance(e.get('voice'), dict):
            return wavesynth_chain(e['voice'], e.get('seed'))
        return json.loads(json.dumps(chain))
    fx = _fx()
    if fx is None:
        raise ValidationError('voiceforge.fx is not available to complete the chain', ['voiceforge.fx missing'])
    return json.loads(fx.chain_to_json(chain))


def chain_latency(chain: list, sample_rate: int) -> int:
    """Samples of look-ahead the live chain has at ``sample_rate`` (Fantasia X removes it again)."""
    if not chain or is_wavesynth(chain):     # the Wave Synth speaks whole lines: no look-ahead
        return 0
    if all(isinstance(e, dict) and e.get('effect') in BUILTIN_EFFECTS for e in chain):
        return int(sum(e.get('samples', (e.get('params') or {}).get('samples', 0)) for e in chain if e['effect'] == 'latency_test'))
    fx = _fx()
    return int(fx.latency(chain, sample_rate)) if fx is not None else 0


def is_wavesynth(chain: Any) -> bool:
    """True when ``chain`` holds a Wave Synth voice (a ``wavesynth`` element)."""
    return isinstance(chain, list) and any(isinstance(e, dict) and e.get('effect') == WAVESYNTH_EFFECT for e in chain)


def wavesynth_chain(voice: Optional[dict], seed: Any = None) -> list:
    """The chain of a Wave Synth voice live in Fantasia X: one ``wavesynth`` element holding the page's
    settings (``voice``, :func:`voiceforge.wavesynth.validate`), the engine settings FantasiaX.dll reads
    (``settings``, :func:`voiceforge.wavesynth.to_engine`) and the seed (``seed``,
    :data:`voiceforge.wavesynth.SEED`: the page's sound)."""
    from . import wavesynth as W
    v = W.validate(voice)
    sd = W.SEED if seed is None else seed
    if isinstance(sd, bool) or not isinstance(sd, int) or not 0 <= sd <= 0xFFFFFFFF:
        raise ValidationError('the Wave Synth seed must be a whole number 0..4294967295', ['bad seed %r' % (sd,)])
    return [{'effect': WAVESYNTH_EFFECT, 'voice': v, 'settings': json.loads(json.dumps(W.to_engine(v))), 'seed': sd}]


def _wavesynth_problems(chain: list) -> list[str]:
    from . import wavesynth as W
    if len(chain) != 1:
        return ['the Wave Synth must be the only effect of its chain']
    e = chain[0]
    probs = ['wavesynth has no parameter %r' % k for k in e if k not in _WAVESYNTH_KEYS]
    v, st, sd = e.get('voice'), e.get('settings'), e.get('seed', W.SEED)
    if v is None and st is None:
        probs.append('wavesynth needs the Wave Synth voice ("voice")')
    if v is not None:
        if not isinstance(v, dict):
            probs.append('wavesynth "voice" must be the settings of a Wave Synth voice')
        else:
            try:
                W.validate(v)
            except ValidationError as err:
                probs.append('wavesynth voice: %s' % err)
    if st is not None and not isinstance(st, dict):
        probs.append('wavesynth "settings" must be an object')
    if isinstance(sd, bool) or not isinstance(sd, int) or not 0 <= sd <= 0xFFFFFFFF:
        probs.append('wavesynth "seed" must be a whole number 0..4294967295')
    return probs


def _pe_build(path: str) -> Optional[tuple[int, int]]:
    """(TimeDateStamp, SizeOfImage) of a PE file, or None."""
    try:
        with open(path, 'rb') as f:
            head = f.read(4096)
        pe = int.from_bytes(head[0x3C:0x40], 'little')
        if head[:2] != b'MZ' or head[pe:pe + 4] != b'PE\0\0':
            return None
        return int.from_bytes(head[pe + 8:pe + 12], 'little'), int.from_bytes(head[pe + 24 + 56:pe + 24 + 60], 'little')
    except (OSError, ValueError, IndexError):
        return None


def wavesynth_voice(spec: str) -> Tuple[dict, str]:
    """(settings, name) of a Wave Synth voice given as a preset name (any case) or a ``.wsv`` voice file, for
    :meth:`FantasiaXConfig.add_wavesynth`. Raises ValidationError when it is neither."""
    from . import wavesynth as W
    if os.path.isfile(spec):
        v, name = W.load_voice(spec)
        return v, name or os.path.splitext(os.path.basename(spec))[0]
    name = W.find_preset(spec)
    if name is None:
        raise ValidationError('%r is neither a Wave Synth preset nor a voice file' % spec,
                              ['presets: %s' % ', '.join(W.preset_names())])
    return W.preset(name), name


def wavesynth_reader_problem(base: Optional[BaseVoice] = None, rel_to: Optional[str] = None) -> str:
    """Why FantasiaX.dll could not hear the phones of a Wave Synth mode's reader ('' when it can, or when
    it cannot be told): it knows Microsoft's msttssyn.dll 4.0.4.2512 (Sam, Mary and Mike of the SAPI 4
    runtime) only; with another build the reader speaks with its own voice."""
    if base is not None and base.kind != 'msttssyn':
        return 'the Wave Synth reads with a Microsoft voice (Sam, Mary or Mike)'
    dll = (base.resolved_dll(rel_to) if base is not None and base.dll else None) or _registered(MS_ENGINE_CLSID)
    if not dll:
        return ''
    if not os.path.isfile(dll):
        return 'the Microsoft voices\' engine (%s) is missing' % dll
    b = _pe_build(dll)
    if b is not None and b != WAVESYNTH_READER_BUILD:
        return ('%s is not the build of msttssyn.dll the Wave Synth knows (4.0.4.2512 of the SAPI 4 runtime), so '
                'the voice would speak with its reader\'s own voice' % dll)
    return ''


#: live (32-bit FantasiaX.dll) vs numpy reference: at most this share of the samples may differ
LIVE_MAX_DIFF_FRACTION = 0.001


def live_parity_problem(wet: Any, ref: Any, chain: Optional[list] = None, sample_rate: Optional[int] = None) -> str:
    """'' when live Fantasia X output ``wet`` matches the numpy reference ``ref`` (``fx.apply`` of
    the dry render) within the live tolerance, else what is wrong.

    The 32-bit DLL is built from the same C as the 64-bit test library, which matches numpy
    exactly (tests/test_fx_parity.py). Live, the 32-bit CRT's sin/cos/exp/pow differ from the
    64-bit ones in the last bit for some arguments, so a value that sits exactly on a rounding
    boundary can round the other way (a "near-tie"). The tolerance:

    * at most :data:`LIVE_MAX_DIFF_FRACTION` (0.1 %) of the samples differ, however long the text;
    * a differing sample differs by 1 LSB (the final rounding to 16 bits), or
    * it is a flipped step of a bitcrush quantizer in ``chain``: at most one quantizer step
      (``2**(16 - bits) * mix``, +1 LSB) in a run no longer than the crusher's hold
      (``ceil(sample_rate / rate)``; 1 sample without ``sample_rate``). Without ``chain`` any
      magnitude is accepted for runs of one sample.

    Measured on the starter set and every effect (fx_matrix): at most about 0.02 % of the samples,
    1 LSB, plus single bitcrush steps of 'Robot monotone in A' (128 LSB)."""
    wet = np.asarray(wet)
    ref = np.asarray(ref)
    if len(wet) != len(ref):
        return 'length %d != %d' % (len(wet), len(ref))
    d = np.abs(wet.astype(np.int64) - ref.astype(np.int64))
    idx = np.nonzero(d)[0]
    if not len(idx):
        return ''
    if len(idx) > LIVE_MAX_DIFF_FRACTION * len(d):
        return '%d of %d samples differ (more than %.2g %%), max %d' % (
            len(idx), len(d), 100.0 * LIVE_MAX_DIFF_FRACTION, int(d.max()))
    big = idx[d[idx] > 1]
    if not len(big):
        return ''
    step, hold = None, 1
    if chain is not None:
        step = 1
        try:
            entries = normalize_chain(chain)
        except Exception:                       # noqa: BLE001  (an invalid chain: no quantizer allowance)
            entries = []
        for e in entries:
            if isinstance(e, dict) and e.get('effect') == 'bitcrush' and e.get('enabled', True):
                step = max(step, int(math.ceil(2.0 ** (16.0 - float(e['bits'])) * float(e['mix']) / 100.0)) + 1)
                if sample_rate:
                    hold = max(hold, int(math.ceil(float(sample_rate) / max(1.0, float(e['rate'])))))
    if step is not None and int(d[big].max()) > step:
        return '%d of %d samples differ, max %d (more than one quantizer step, %d)' % (len(idx), len(d), int(d.max()), step)
    runs = np.split(big, np.nonzero(np.diff(big) > 1)[0] + 1)
    longest = max(len(r) for r in runs)
    if longest > hold:
        return '%d of %d samples differ, max %d, in runs of up to %d samples (allowed %d)' % (
            len(idx), len(d), int(d.max()), longest, hold)
    return ''


def mode_guid_for(base_guid: str, name: str) -> str:
    """The deterministic mode GUID of (base, name): uuid5 in :data:`MODE_NAMESPACE`. The same voice
    built on another machine gets the same TTSModeID."""
    return '{%s}' % str(uuid.uuid5(MODE_NAMESPACE, _braced(base_guid) + '|' + name)).upper()


def default_mode_name(base_label: str, chain_label: str) -> str:
    """'Sam (Fantasia X: Vibrato)' (ROADMAP.md section D.2)."""
    return '%s (Fantasia X: %s)' % (base_label, chain_label)


class FantasiaXConfig:
    """The modes of one FantasiaX.json, with CRUD and validation."""

    def __init__(self, modes: Optional[Iterable[FantasiaXMode]] = None, version: int = CONFIG_VERSION):
        self.modes: list[FantasiaXMode] = list(modes or [])
        self.version = version
        self.path: Optional[str] = None

    # ---- lookup / CRUD
    def __len__(self) -> int:
        return len(self.modes)

    def __iter__(self):
        return iter(self.modes)

    def mode(self, key: str) -> FantasiaXMode:
        """A mode by GUID (with or without braces) or by name (case-insensitive)."""
        k = str(key).strip()
        for m in self.modes:
            if _is_guid(k) and _is_guid(m.mode_guid) and _braced(m.mode_guid) == _braced(k):
                return m
        for m in self.modes:
            if m.name.lower() == k.lower():
                return m
        raise KeyError('no Fantasia X mode %r' % key)

    def add_mode(self, base: Union[str, dict, BaseVoice], chain: Optional[list] = None, name: Optional[str] = None,
                 preset: Optional[str] = None, mode_guid: Optional[str] = None, gender: Optional[int] = None,
                 age: Optional[int] = None, description: str = '', seed: int = 1, extreme: bool = False) -> FantasiaXMode:
        """Add a mode. ``base``: a stock key/label/GUID ('sam', 'truvoice_m1', 'lh_eng_f'), a
        :class:`BaseVoice` or its dict. ``chain`` or ``preset`` (a :data:`voiceforge.fx.PRESETS`
        name) gives the effects. ``name`` defaults to 'Sam (Fantasia X: <preset or effects>)'; the
        GUID defaults to :func:`mode_guid_for` (base, name). Raises ValidationError on problems."""
        label = None
        if isinstance(base, BaseVoice):
            bv = copy.deepcopy(base)
        elif isinstance(base, dict) and 'kind' in base:
            bv = BaseVoice.from_dict(base)
        else:
            sb = stock_base(base if isinstance(base, str) else base.get('key', ''))
            bv = BaseVoice(kind=sb['kind'], mode_guid=sb['mode_guid'], clsid=sb.get('clsid'))
            label = sb['label']
            if gender is None:
                gender = sb['gender']
        if preset is not None:
            fx = _fx()
            if fx is None:
                raise ValidationError('presets need voiceforge.fx', ['voiceforge.fx missing'])
            chain = fx.preset_chain(preset)
        chain = list(chain or [])
        if name is None:
            what = preset or (', '.join(str(e.get('effect', '?')).replace('_', ' ').capitalize() for e in chain) or 'No effect')
            name = default_mode_name(label or bv.mode_guid, what)
        m = FantasiaXMode(mode_guid=_braced(mode_guid) if mode_guid else mode_guid_for(bv.mode_guid, name), name=name,
                          base=bv, chain=chain, gender=gender, age=age, description=description, seed=seed)
        probs = m.problems(extreme=extreme) + self._clash(m)
        if probs:
            raise ValidationError('cannot add mode %r: %s' % (name, '; '.join(probs)), probs)
        self.modes.append(m)
        return m

    def add_wavesynth(self, voice: Optional[dict], voice_name: str = '', name: Optional[str] = None,
                      mode_guid: Optional[str] = None, seed: Any = None, gender: Optional[int] = None,
                      age: Optional[int] = None, description: str = '') -> FantasiaXMode:
        """Add a Wave Synth voice (:mod:`voiceforge.wavesynth` settings) as a mode, read by its reader
        (Sam, Mary or Mike). ``name`` defaults to 'Wave Synth: <voice_name> (<Reader>)'; the GUID to
        :func:`mode_guid_for` (reader, name). Raises ValidationError on problems."""
        from . import wavesynth as W
        v = W.validate(voice)
        reader = dict(W.READERS)[v['reader']]
        if name is None:
            name = 'Wave Synth: %s (%s)' % ((voice_name or '').strip() or 'My voice', reader)
        if not description:
            description = 'Wave Synth voice, read by %s: %s' % (reader, W.describe(v))
        return self.add_mode(v['reader'], chain=wavesynth_chain(v, seed), name=name, mode_guid=mode_guid,
                             gender=gender, age=age, description=description)

    def remove_mode(self, key: str) -> FantasiaXMode:
        m = self.mode(key)
        self.modes.remove(m)
        return m

    def update_mode(self, key: str, extreme: bool = False, **changes: Any) -> FantasiaXMode:
        """Change fields of a mode (``name``, ``chain``, ``gender``, ``age``, ``description``,
        ``speaker``, ``style``, ``seed``, ``kit``, ``base``, ``mode_guid``); validated before it is applied."""
        m = self.mode(key)
        new = copy.deepcopy(m)
        for k, v in changes.items():
            if not hasattr(new, k):
                raise ValidationError('unknown mode field %r' % k, ['unknown mode field %r' % k])
            if k == 'base' and not isinstance(v, BaseVoice):
                v = BaseVoice.from_dict(v)
            setattr(new, k, v)
        probs = new.problems(extreme=extreme) + self._clash(new, ignore=m)
        if probs:
            raise ValidationError('cannot update mode %r: %s' % (m.name, '; '.join(probs)), probs)
        self.modes[self.modes.index(m)] = new
        return new

    def _clash(self, m: FantasiaXMode, ignore: Optional[FantasiaXMode] = None) -> list[str]:
        p = []
        for o in self.modes:
            if o is ignore:
                continue
            if _is_guid(o.mode_guid) and _is_guid(m.mode_guid) and _braced(o.mode_guid) == _braced(m.mode_guid):
                p.append('mode GUID %s is already used by %r' % (m.mode_guid, o.name))
            if o.name.lower() == m.name.lower():
                p.append('the name %r is already used' % m.name)
        return p

    def base_dir(self) -> Optional[str]:
        """The folder relative ``base.dll`` paths are taken from (FantasiaX.dll does the same): the
        folder of :attr:`path`, or None when the configuration has no file yet."""
        return os.path.dirname(self.path) if self.path else None

    # ---- validation
    def problems(self, extreme: bool = False, check_files: bool = False) -> list[str]:
        p: list[str] = []
        if self.version != CONFIG_VERSION:
            p.append('unsupported FantasiaX.json version %r (this VoiceForge writes %d)' % (self.version, CONFIG_VERSION))
        seen_g: dict[str, str] = {}
        seen_n: dict[str, str] = {}
        for m in self.modes:
            p += m.problems(extreme=extreme, check_files=check_files, rel_to=self.base_dir())
            if _is_guid(m.mode_guid):
                g = _braced(m.mode_guid)
                if g in seen_g:
                    p.append('mode GUID %s is used twice (%r and %r)' % (g, seen_g[g], m.name))
                seen_g[g] = m.name
            n = m.name.lower()
            if n in seen_n:
                p.append('the name %r is used twice' % m.name)
            seen_n[n] = m.name
        return p

    def validate(self, extreme: bool = False, check_files: bool = False) -> None:
        """Raise :class:`ValidationError` listing every problem (see :meth:`problems`)."""
        p = self.problems(extreme=extreme, check_files=check_files)
        if p:
            raise ValidationError('FantasiaX.json has %d problem(s): %s' % (len(p), '; '.join(p[:5])), p)

    # ---- (de)serialisation
    def to_dict(self, normalize: bool = True) -> dict:
        modes = []
        for m in self.modes:
            d = m.to_dict()
            if normalize:
                d['chain'] = normalize_chain(m.chain)
            modes.append(d)
        return {'version': self.version, 'generator': 'VoiceForge', 'modes': modes}

    def to_json(self, normalize: bool = True) -> str:
        return json.dumps(self.to_dict(normalize=normalize), indent=1, ensure_ascii=False) + '\n'

    @classmethod
    def from_dict(cls, d: dict) -> 'FantasiaXConfig':
        if not isinstance(d, dict) or not isinstance(d.get('modes', []), list):
            raise ValidationError('not a FantasiaX.json document', ['expected {"version": 1, "modes": [...]}'])
        return cls([FantasiaXMode.from_dict(m) for m in d.get('modes', [])], version=int(d.get('version', CONFIG_VERSION)))


def default_config_path() -> str:
    """The working FantasiaX.json VoiceForge edits: ``<work folder>/fantasiax/FantasiaX.json``."""
    return os.path.join(paths.work_dir(), 'fantasiax', CONFIG_NAME)


# =============================================================================================
# the starter set: the default FantasiaX.json
# =============================================================================================
#: The MS Agent 2.0 characters whose .acs files name a TruVoice mode as their voice (read from the
#: installed C:\Windows\msagent\chars: Genie -> Adult Male #1, Peedy -> #2, Merlin -> #3,
#: Robby -> #7), so a Fantasia X mode on that base sounds like the character with effects.
AGENT_CHARACTER_BASES: dict[str, str] = {'Genie': 'truvoice_m1', 'Peedy': 'truvoice_m2', 'Merlin': 'truvoice_m3',
                                         'Robby': 'truvoice_m7'}

#: The starter set, ``(stock base key, voiceforge.fx preset)``: the most playful presets on Sam,
#: Mary and Mike, and one or two for each MS Agent character's own TruVoice voice. Every preset of
#: voiceforge.fx was verified live through FantasiaX.dll on Sam, Mary, Mike and TruVoice
#: (docs/FANTASIA_X.md, "Verified"). Names follow ROADMAP.md D.2 ("Sam (Fantasia X: Vibrato)") and
#: the mode GUIDs are :func:`mode_guid_for` (base, name): the same on every machine.
STARTER_SET: tuple = (
    ('sam', 'Robot monotone in A'), ('sam', 'Ring-mod robot'), ('sam', '8-bit'), ('sam', 'Alien trio'),
    ('sam', 'Funeral singer'),
    ('mary', 'Autotune pop'), ('mary', 'Chipmunk chorus'), ('mary', 'Whisper'), ('mary', 'Underwater'),
    ('mary', 'Laughing'),
    ('mike', 'Raspy old man'), ('mike', 'Shouting'), ('mike', 'Deranged'), ('mike', 'Spring'),
    ('mike', 'Victory singer'),
    ('truvoice_m1', 'Hysterical'),                  # Genie
    ('truvoice_m2', 'Chipmunk chorus'),             # Peedy
    ('truvoice_m3', 'Raspy old man'), ('truvoice_m3', 'Organ chant'),   # Merlin
    ('truvoice_m7', 'Ring-mod robot'),              # Robby
)


def _short_label(base_key: str) -> str:
    """'TruVoice Male #1' for 'TruVoice Male #1 (Peter)'; stock labels without a speaker unchanged."""
    return re.sub(r'\s*\([^)]*\)$', '', stock_base(base_key)['label'])


def starter_config() -> FantasiaXConfig:
    """The starter set (:data:`STARTER_SET`) as a configuration (not saved). Needs voiceforge.fx
    (the presets); chains are completed by :func:`normalize_chain` when saved."""
    fx = _fx()
    if fx is None:
        raise ValidationError('the starter set needs voiceforge.fx', ['voiceforge.fx missing'])
    who = {v: k for k, v in AGENT_CHARACTER_BASES.items()}
    cfg = FantasiaXConfig()
    for base_key, preset_name in STARTER_SET:
        desc = fx.preset(preset_name)['description']
        if base_key in who:
            desc += ' Base: %s, the voice MS Agent\'s %s uses.' % (_short_label(base_key), who[base_key])
        cfg.add_mode(base_key, preset=preset_name, name=default_mode_name(_short_label(base_key), preset_name),
                     description=desc)
    return cfg


def bundled_config_path() -> str:
    """``tools/fantasiax/FantasiaX.json``: the starter set shipped next to FantasiaX.dll, which the
    DLL reads when ``%FANTASIAX_CONFIG%`` is not set (``sapi4render --engine-dll`` then lists it)."""
    return os.path.join(paths.TOOLS_DIR, 'fantasiax', CONFIG_NAME)


def write_starter_config(path: Optional[PathLike] = None) -> str:
    """Write :func:`starter_config` (default :func:`bundled_config_path`); returns the path."""
    return save_config(starter_config(), path if path is not None else bundled_config_path())


def load_config(path: Optional[PathLike] = None, starter: bool = True) -> FantasiaXConfig:
    """Read a FantasiaX.json. A missing file named by ``path`` is an empty configuration. Without
    ``path`` the working file (:func:`default_config_path`) is read; while it does not exist yet the
    starter set (:func:`starter_config`, not saved, ``path`` = the working file) is returned, or an
    empty configuration with ``starter=False`` or without voiceforge.fx. Raises
    :class:`ValidationError` for a file that is not valid JSON."""
    p = os.path.abspath(os.fspath(path)) if path is not None else default_config_path()
    if not os.path.isfile(p):
        cfg = FantasiaXConfig()
        if path is None and starter and _fx() is not None:
            try:
                cfg = starter_config()
            except ValidationError as e:        # a preset changed incompatibly: start empty, say why
                log.warning('starter set unavailable: %s', e)
        cfg.path = p
        return cfg
    try:
        with open(p, encoding='utf-8-sig') as f:
            data = json.load(f)
    except ValueError as e:
        raise ValidationError('%s is not valid JSON: %s' % (p, e), [str(e)]) from e
    cfg = FantasiaXConfig.from_dict(data)
    cfg.path = p
    return cfg


def save_config(config: FantasiaXConfig, path: Optional[PathLike] = None, extreme: bool = False) -> str:
    """Validate and write ``config`` as UTF-8 JSON (chains completed by :func:`normalize_chain`).
    Returns the path."""
    config.validate(extreme=extreme)
    p = os.path.abspath(os.fspath(path)) if path is not None else (config.path or default_config_path())
    os.makedirs(os.path.dirname(p), exist_ok=True)
    text = config.to_json()
    tmp = p + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)
    os.replace(tmp, p)
    config.path = p
    return p


# =============================================================================================
# the DLL
# =============================================================================================
def dll_path(build: bool = True) -> Optional[str]:
    """The FantasiaX.dll to preview and install: ``%FANTASIAX_DLL%`` if set, else
    ``tools/fantasiax/FantasiaX.dll`` (built with MSVC x86 on demand when ``build``), or None."""
    env = os.environ.get('FANTASIAX_DLL')
    if env:
        return env if os.path.isfile(env) else None
    d = os.path.join(paths.TOOLS_DIR, 'fantasiax')
    dll = os.path.join(d, DLL_NAME)
    if os.path.isfile(dll) or not build or os.name != 'nt':
        return dll if os.path.isfile(dll) else None
    script = os.path.join(d, 'build.cmd')
    if os.path.isfile(script) and paths.vcvars32():
        log.info('building %s', dll)
        try:
            subprocess.run(['cmd', '/c', script], cwd=d, capture_output=True, text=True, timeout=600,
                           creationflags=_CREATE_NO_WINDOW)
        except (OSError, subprocess.SubprocessError) as e:
            log.warning('build of FantasiaX.dll failed: %s', e)
    return dll if os.path.isfile(dll) else None


def dll_info(path: Optional[PathLike] = None) -> dict:
    """``{path, size, sha256, fxdsp, wavesynth}`` of a FantasiaX.dll; ``fxdsp`` tells whether the effect
    library is compiled in (otherwise only the built-in test effects run live), ``wavesynth`` whether it
    speaks Wave Synth voices (FantasiaX 1.3.0 and later)."""
    p = os.fspath(path) if path is not None else dll_path(build=False)
    if not p or not os.path.isfile(p):
        raise EngineError('FantasiaX.dll not found (build it with tools/fantasiax/build.cmd)')
    with open(p, 'rb') as f:
        data = f.read()
    return {'path': os.path.abspath(p), 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest().upper(),
            'fxdsp': b'FantasiaX-backends: builtin+fxdsp' in data,
            'wavesynth': b'FantasiaX-backends: builtin+fxdsp+wavesynth' in data}


# =============================================================================================
# preview through sapi4render (no registry)
# =============================================================================================
def _resolve_mode(config_or_mode: Union[FantasiaXConfig, FantasiaXMode, dict], mode: Optional[str]) -> tuple[FantasiaXConfig, FantasiaXMode]:
    if isinstance(config_or_mode, FantasiaXMode):
        return FantasiaXConfig([config_or_mode]), config_or_mode
    if isinstance(config_or_mode, dict):
        m = FantasiaXMode.from_dict(config_or_mode)
        return FantasiaXConfig([m]), m
    cfg = config_or_mode
    if mode is None:
        if len(cfg.modes) != 1:
            raise ValueError('the configuration has %d modes: pass mode= (name or GUID)' % len(cfg.modes))
        return cfg, cfg.modes[0]
    return cfg, cfg.mode(mode)


def _offline_base_dll(base: BaseVoice) -> Optional[str]:
    """For previews without the SAPI 4 runtime: the msttssyn.dll of the pack's extracted installer
    folder that holds the base voice (that copy scans its own folder)."""
    if base.kind != 'msttssyn' or base.dll:
        return None
    try:
        from .engines import sapi4
        for m in sapi4._offline_modes():                # noqa: SLF001 - same package, read-only use
            if m['guid'].upper() == _braced(base.mode_guid):
                cand = os.path.join(m['voice_dir'], 'msttssyn.dll')
                return cand if os.path.isfile(cand) else None
    except (VoiceForgeError, OSError, KeyError) as e:
        log.debug('no offline base for %s: %s', base.mode_guid, e)
    return None


def _registered(clsid: str) -> Optional[str]:
    """InprocServer32 of a COM class in the 32-bit view (read only), or None."""
    if os.name != 'nt':
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r'CLSID\%s\InprocServer32' % clsid, 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_32KEY) as k:
            return os.path.expandvars(winreg.QueryValueEx(k, '')[0])
    except OSError:
        return None


def _uses_fxdsp(chain: list) -> bool:
    return bool(chain) and not all(isinstance(e, dict) and e.get('effect') in BUILTIN_EFFECTS for e in chain)


def render(config_or_mode: Union[FantasiaXConfig, FantasiaXMode, dict], text: str, mode: Optional[str] = None,
           out_wav: Optional[PathLike] = None, pitch: Any = None, speed: Any = None, volume: Any = None,
           events: bool = True, tags: bool = True, dll: Optional[PathLike] = None, timeout: float = 120.0,
           allow_dry: bool = False, kit: Any = True, kit_progress: Optional[Callable[[int, int], None]] = None):
    """Speak ``text`` with a Fantasia X mode through ``sapi4render --engine-dll FantasiaX.dll``
    (no registry, nothing installed); returns a :class:`voiceforge.engines.sapi4.RenderResult`
    (``pcm``, ``rate``, ``events`` with Visual/WordPosition/BookMark at their exact positions).

    ``pitch``/``speed``/``volume`` go to the base engine exactly as in
    :func:`voiceforge.engines.sapi4.render` (int = engine units, float or 'x1.2' = factor). A base
    voice the machine has not registered is taken from the unpacked pack when it is a Microsoft
    voice. ``kit`` matters only for the emotion styles (:func:`needs_kit`): True = the mode's own
    ``kit``, else the base voice's kit, rendered first when it does not exist yet (about ten seconds,
    once per base voice; ``kit_progress(done, total)``, :func:`ensure_kit`); a path = that .vfkit
    file; False = none (the styles then use the line's own vowels). Raises :class:`EngineError` when
    the DLL, sapi4render or the base engine is missing, and when the chain needs the fxdsp library
    but the DLL was built without it (it would speak dry; ``allow_dry=True`` renders anyway)."""
    from .engines import sapi4
    if not isinstance(text, str) or not text:
        raise ValueError('render() needs a non-empty text')
    if os.name != 'nt':
        raise EngineError('Fantasia X runs on Windows only (it hosts the original 32-bit engines)')
    cfg, m = _resolve_mode(config_or_mode, mode)
    probs = m.problems(extreme=True)  # previews allow extreme values (ROADMAP.md section D.3)
    if probs:
        raise ValidationError('mode %r cannot be previewed: %s' % (m.name, '; '.join(probs)), probs)
    fxdll = os.fspath(dll) if dll is not None else dll_path()
    if not fxdll or not os.path.isfile(fxdll):
        raise EngineError('FantasiaX.dll is missing and could not be built (needs MSVC x86: tools/fantasiax/build.cmd)')
    info = dll_info(fxdll)
    if _uses_fxdsp(m.chain) and not info['fxdsp']:
        msg = ('%s was built without the fxdsp effect library, so %r would speak without its effects; rebuild it '
               'with tools/fantasiax/build.cmd while the effect library tools/fantasiax/fxdsp is present' % (fxdll, m.name))
        if not allow_dry:
            raise EngineError(msg)
        log.warning('%s', msg)
    elif is_wavesynth(m.chain) and not info['wavesynth']:
        msg = ('%s is older than the Wave Synth, so %r would speak with its reader\'s own voice; rebuild it with '
               'tools/fantasiax/build.cmd' % (fxdll, m.name))
        if not allow_dry:
            raise EngineError(msg)
        log.warning('%s', msg)
    exe = sapi4.exe_path()
    if not exe:
        raise EngineError('sapi4render.exe is missing (tools/sapi4render/build.cmd)')
    one = copy.deepcopy(m)
    if one.base.dll:        # the preview's FantasiaX.json lives in a temporary folder: no relative paths
        one.base.dll = one.base.resolved_dll(cfg.base_dir())
    if one.base.kind != 'clsid' and not one.base.dll and not _registered(one.base.engine_clsid() or ''):
        off = _offline_base_dll(one.base)
        if off:
            one.base.dll = off
        else:
            raise EngineError('the base engine of %r is not installed on this machine' % m.name)
    one.kit = None                     # the temporary FantasiaX.json names the kit with an absolute path
    if kit is not None and kit is not False and needs_kit(m.chain):
        if kit is True:
            try:
                one.kit = mode_kit(m, cfg.base_dir()) or ensure_kit(m, cfg.base_dir(), progress=kit_progress, dll=fxdll)
            except (VoiceForgeError, OSError) as e:      # a preview without the kit still works
                log.warning('no syllable kit for %r (its styles use the line\'s own vowels): %s', m.name, e)
        else:
            one.kit = os.path.abspath(os.fspath(kit))
    work = tempfile.mkdtemp(prefix='fxprev', dir=os.path.join(paths.work_dir()))
    try:
        cfg_path = os.path.join(work, CONFIG_NAME)
        with open(cfg_path, 'w', encoding='utf-8') as f:
            json.dump({'version': CONFIG_VERSION, 'modes': [dict(one.to_dict(), chain=normalize_chain(one.chain))]}, f)
        tf = os.path.join(work, 'text.txt')
        with open(tf, 'w', encoding='utf-8', newline='') as f:
            f.write(text)
        wav = os.path.abspath(os.fspath(out_wav)) if out_wav is not None else os.path.join(work, 'out.wav')
        ev = os.path.join(work, 'events.json')
        args = [exe, 'render', '--engine-dll', os.path.abspath(fxdll), '--engine-clsid', CLSID, '--voice', _braced(m.mode_guid),
                '--text-file', tf, '--out', wav, '--timeout', '%g' % timeout]
        args += sapi4.windows_temp_overlay(work)     # an L&H TTS3000 base: ~LHSAPI.DCT never in C:\Windows\Temp
        if events:
            args += ['--events', ev]
        if not tags:
            args.append('--no-tags')
        for opt, v, isvol in (('--pitch', pitch, False), ('--speed', speed, False), ('--volume', volume, True)):
            if v is not None:
                args += [opt, sapi4._attr_arg(v, isvol)]       # noqa: SLF001 - same conventions as sapi4.render
        env = dict(os.environ, FANTASIAX_CONFIG=cfg_path)
        log.debug('fantasiax preview: %s', subprocess.list2cmdline(args))
        try:
            p = subprocess.run(args, capture_output=True, timeout=timeout + 60, env=env, creationflags=_CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired as e:
            raise EngineError('Fantasia X preview timed out after %.0f s' % timeout) from e
        out, err = p.stdout.decode('utf-8', 'replace'), p.stderr.decode('utf-8', 'replace')
        lines = out.strip().splitlines()
        summary = {}
        if lines:
            try:
                summary = json.loads(lines[-1])
            except ValueError:
                summary = {}
        if p.returncode != 0 or not summary:
            raise sapi4._fail('render (Fantasia X %s)' % m.name, p.returncode, out, err)   # noqa: SLF001
        rate, pcm = sapi4.read_wav(wav)
        evd = sapi4.load_events(ev) if events else None
        return sapi4.RenderResult(pcm=pcm, rate=rate, events=evd, summary=summary,
                                  wav_path=wav if out_wav is not None else None, stderr=err)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def preview(config_or_mode: Union[FantasiaXConfig, FantasiaXMode, dict], text: str, mode: Optional[str] = None,
            **kw: Any) -> tuple[np.ndarray, int]:
    """``(pcm int16, sample rate)`` of ``text`` spoken by a Fantasia X mode (see :func:`render`)."""
    r = render(config_or_mode, text, mode=mode, events=False, **kw)
    return r.pcm, r.rate


# =============================================================================================
# syllable kits: the base voice's own "hah", "hee", "huh" for the emotion styles
# =============================================================================================
#: Folder of the kits, next to the FantasiaX.json: ``<work folder>/fantasiax/kits`` for the ones
#: VoiceForge renders, ``<install folder>\kits`` for the installed copies.
KITS_DIR = 'kits'
#: Kit syllables rendered at the same time (each one is a short sapi4render run, about 0.75 s).
KIT_WORKERS = 4
_KIT_LOCK = threading.Lock()


def needs_kit(chain: Any) -> bool:
    """True when ``chain`` holds an emotion style (the new styles of Laughter, Hysterical, Crying and
    Deranged), which makes its laughs, giggles and sobs from the base voice's own syllables."""
    fx = _fx()
    if fx is None or not isinstance(chain, list) or is_wavesynth(chain):
        return False
    try:
        return any(isinstance(e, dict) and e.get('effect') not in BUILTIN_EFFECTS and fx.changes_length([e])
                   for e in chain)
    except (VoiceForgeError, KeyError, TypeError, ValueError):
        return False


def kit_dir() -> str:
    """Where VoiceForge keeps the kits it renders: ``<work folder>/fantasiax/kits``. A kit is a
    recording of the engine's voice, so it stays in the user's folders (never in the repository)."""
    return os.path.join(paths.work_dir(), 'fantasiax', KITS_DIR)


_FILE_SHA: dict = {}


def _file_sha(path: str) -> str:
    """:func:`_sha256` of a file, remembered by path, size and time (a kit lookup hashes the engine
    files of a private base voice on every render)."""
    st = os.stat(path)
    key = (os.path.normcase(os.path.abspath(path)), st.st_size, st.st_mtime_ns)
    h = _FILE_SHA.get(key)
    if h is None:
        if len(_FILE_SHA) > 256:
            _FILE_SHA.clear()
        h = _FILE_SHA[key] = _sha256(path)
    return h


def kit_name(base: BaseVoice, rel_to: Optional[str] = None) -> str:
    """File name of the kit of a base voice: ``<voice>-<hash>.vfkit``. The hash covers the engine
    kind and CLSID, the mode GUID and the content of a private base engine (:func:`base_files`:
    ``base.dll`` and, for msttssyn, the .vce/.cfg voices of its folder). So another voice, an edited
    voice or a changed engine copy gets a kit of its own, and the same voice in another folder (a
    preview stages a voice of your own in a new folder each time) finds its kit again."""
    clsid = base.engine_clsid()
    parts = [base.kind, _braced(base.mode_guid) if _is_guid(base.mode_guid) else str(base.mode_guid),
             _braced(clsid) if _is_guid(clsid) else '']
    for f in base_files(base, rel_to):
        try:
            parts.append('%s %s' % (os.path.basename(f).lower(), _file_sha(f)))
        except OSError:                                  # a missing engine copy: its path
            parts.append(os.path.normcase(f))
    label = 'voice'
    if _is_guid(base.mode_guid):
        label = next((b['key'] for b in STOCK_BASES if _braced(b['mode_guid']) == _braced(base.mode_guid)), label)
    return '%s-%s.vfkit' % (label, hashlib.sha256('|'.join(parts).encode('utf-8')).hexdigest()[:12].upper())


def kit_path(base: BaseVoice, rel_to: Optional[str] = None) -> str:
    """The rendered kit of a base voice: ``<kit_dir()>/<kit_name()>`` (it may not exist yet)."""
    return os.path.join(kit_dir(), kit_name(base, rel_to))


def _kit_usable(path: Optional[str]) -> bool:
    if not path or not os.path.isfile(path):
        return False
    fx = _fx()
    if fx is None:
        return True
    try:
        return len(fx.Kit.load(path)) > 0
    except (OSError, ValueError):
        return False


def base_kit(base: BaseVoice, rel_to: Optional[str] = None) -> Optional[str]:
    """The rendered kit of a base voice (:func:`kit_path`) when it exists and loads, else None.
    Renders nothing."""
    p = kit_path(base, rel_to)
    return p if _kit_usable(p) else None


def mode_kit(mode: FantasiaXMode, rel_to: Optional[str] = None) -> Optional[str]:
    """The kit file a mode uses when it exists: its own ``kit`` (relative paths from ``rel_to``, the
    folder of its FantasiaX.json), else the rendered kit of its base voice (:func:`base_kit`); None
    when there is none yet. Renders nothing."""
    own = mode.resolved_kit(rel_to)
    if own:
        if _kit_usable(own):
            return own
        log.warning('mode %r: its kit %s is missing or damaged; using the base voice\'s kit', mode.name, own)
    return base_kit(mode.base, rel_to)


def ensure_kit(mode_or_base: Union[FantasiaXMode, BaseVoice], rel_to: Optional[str] = None,
               progress: Optional[Callable[[int, int], None]] = None, force: bool = False,
               dll: Optional[PathLike] = None, workers: int = KIT_WORKERS) -> str:
    """The kit of a mode or base voice, rendered first when it is missing or damaged (or ``force``):
    the kit syllables ("hah", "heh", "hee", "huh" ...) at four engine pitches, each spoken alone by
    the base voice through FantasiaX.dll without effects (``dll``), so the kit is exactly the voice
    Fantasia X runs. 40 short renders, ``workers`` at a time: about ten seconds, once per base voice;
    ``progress(done, total)`` after each. Saved in :func:`kit_dir`; returns its path. A mode whose
    own ``kit`` exists returns that file. Raises :class:`EngineError` when the base voice cannot
    speak."""
    if isinstance(mode_or_base, FantasiaXMode):
        if not force:
            own = mode_or_base.resolved_kit(rel_to)
            if own and _kit_usable(own):
                return own
        base = mode_or_base.base
    else:
        base = mode_or_base
    fx = _fx()
    if fx is None:
        raise EngineError('syllable kits need voiceforge.fx')
    path = kit_path(base, rel_to)
    with _KIT_LOCK:                     # one kit at a time; a second caller then finds it done
        if not force and _kit_usable(path):
            return path
        one = copy.deepcopy(base)
        if one.dll:
            one.dll = one.resolved_dll(rel_to)
        name = 'VoiceForge syllable kit'
        m = FantasiaXMode(mode_guid=mode_guid_for(one.mode_guid, name), name=name, base=one, chain=[])
        jobs = [(text, p) for p in fx.emotion.KIT_PITCHES for _, text in fx.emotion.KIT_SYLLABLES]
        got: dict = {}

        def say(job):
            r = render(m, job[0], pitch=int(job[1]), events=False, dll=dll, kit=False)
            return np.asarray(r.pcm, dtype=np.int16), int(r.rate)
        import concurrent.futures as cf
        log.info('rendering the syllable kit of %s (%d short renders)', kit_name(base, rel_to), len(jobs))
        with cf.ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
            futs = {ex.submit(say, j): j for j in jobs}
            try:
                for f in cf.as_completed(futs):
                    got[futs[f]] = f.result()
                    if progress:
                        progress(len(got), len(jobs))
            except BaseException:
                for f in futs:
                    f.cancel()
                raise
        try:
            kit = fx.Kit.render(lambda text, p: got[(text, p)])
        except RuntimeError as e:
            raise EngineError('the base voice gave no usable kit syllables: %s' % e) from e
        os.makedirs(os.path.dirname(path), exist_ok=True)
        kit.save(path)
        return path


def ensure_kits(config: FantasiaXConfig, progress: Optional[Callable[[int, int], None]] = None,
                dll: Optional[PathLike] = None) -> dict:
    """Render the missing kits of every mode with an emotion style (:func:`ensure_kit`; base voices
    shared by several modes once). Returns ``{mode name: kit path}``; ``progress(done, total)`` counts
    the renders of all the kits."""
    rel = config.base_dir()
    out: dict = {}
    todo: list = []
    for m in config.modes:
        if needs_kit(m.chain):
            p = mode_kit(m, rel)
            if p:
                out[m.name] = p
            else:
                todo.append(m)
    names = sorted({kit_name(m.base, rel) for m in todo})
    per = 0
    if todo:
        fx = _fx()
        per = len(fx.emotion.KIT_PITCHES) * len(fx.emotion.KIT_SYLLABLES) if fx is not None else 0
    for m in todo:
        i = names.index(kit_name(m.base, rel))
        cb = (lambda d, t, i=i: progress(i * per + d, len(names) * per)) if progress else None
        out[m.name] = ensure_kit(m.base, rel, progress=cb, dll=dll)
    return out


# =============================================================================================
# install / uninstall plans (scripts only; never applied by VoiceForge)
# =============================================================================================
def default_target_dir() -> Optional[str]:
    """``%ProgramFiles(x86)%\\VoiceForge\\FantasiaX`` (``%ProgramFiles%`` on 32-bit Windows)."""
    pf = os.environ.get('ProgramFiles(x86)') or os.environ.get('ProgramFiles')
    return os.path.join(pf, 'VoiceForge', 'FantasiaX') if pf else None


def _install_record_path() -> str:
    return os.path.join(paths.install_state_dir(), 'installed', ITEM_ID + '.json')


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest().upper()


@dataclass
class RegistryValue:
    """One REG_SZ value in the 32-bit registry view; ``key`` relative to HKLM\\SOFTWARE (the script
    inserts WOW6432Node on 64-bit Windows); ``name`` '' = (Default)."""
    key: str
    name: str
    value: str

    def describe(self) -> str:
        return 'set HKLM\\SOFTWARE\\[WOW6432Node\\]%s [%s] = %s' % (self.key, self.name or '(Default)', self.value)


CHECK_STEP = 'check-registry'
REGISTRY_STEP = 'set-registry'
CONFIG_STEP = 'write-config'
#: install: a base-engine file used where it is (in a protected folder), SHA-256 checked by the script
VERIFY_STEP = 'verify'
#: uninstall: remove a folder Fantasia X made (the base-engine copies) with everything in it
TREE_STEP = 'delete-tree'
#: uninstall: remove the engine value ``Voice\\TextToSpeech\\Engine [VoiceForgeFantasiaX]`` if it exists
ENGINE_VALUE_STEP = 'remove-engine-value'
#: uninstall: remove a registry key (and its subkeys) if it exists
KEY_STEP = 'remove-key'
#: uninstall: remove a folder when it is empty (the install folder, ``VoiceForge`` parents, the record folder)
EMPTY_DIR_STEP = 'remove-empty-folder'
#: Sub-folder of the install folder for the copies of private base engines (``base.dll``)
BASES_DIR = 'bases'


@dataclass
class FantasiaXPlan(InstallPlan):
    """Install or uninstall plan of Fantasia X. Only :meth:`write_script` carries it out (an
    elevated PowerShell script); :func:`voiceforge.install.apply` refuses it because it needs
    registry entries. ``registry`` = values the install sets, ``registry_keys`` = keys the uninstall
    removes, ``config`` = the FantasiaX.json text installed next to the DLL, ``bases`` = the private
    base engines (``base.dll``) the install copies or uses in place:
    ``[{dll, installed, copied, modes}]``, ``kits`` = the syllable kits it copies:
    ``[{kit, installed, modes}]``."""
    registry: list = field(default_factory=list)
    registry_keys: list = field(default_factory=list)
    config_text: str = ''
    dll_has_fxdsp: Optional[bool] = None
    bases: list = field(default_factory=list)
    kits: list = field(default_factory=list)

    def describe(self) -> str:
        lines = ['Fantasia X %s plan (target %s)' % ('install' if self.kind == 'fantasiax-install' else 'uninstall', self.target_dir)]
        for m in self.modes:
            via = ' from %s' % m['base_dll'] if m.get('base_dll') else ''
            lines.append('  mode %-44s %s  (base %s%s)' % (m.get('name'), m.get('guid'), m.get('base'), via))
        for n, s in enumerate(self.steps, 1):
            if s.action == REGISTRY_STEP:
                text = RegistryValue(s.dst or '', s.detail or '', s.data or '').describe()
            elif s.action == CHECK_STEP:
                text = 'check that CLSID %s and the engine name %s are free or already Fantasia X' % (CLSID, ENGINE_NAME)
            elif s.action == CONFIG_STEP:
                text = 'write %s (%d mode(s))' % (s.dst, len(self.modes))
            elif s.action == 'copy' and s.detail:
                text = '%s (%s)' % (s.describe(), s.detail)
            elif s.action == VERIFY_STEP:
                text = 'use %s where it is (%s; SHA-256 checked)' % (s.src, s.detail or 'a protected folder')
            elif s.action == TREE_STEP:
                text = 'delete the folder %s and everything in it (%s)' % (s.dst, s.detail or 'made by Fantasia X')
            elif s.action == ENGINE_VALUE_STEP:
                text = 'remove HKLM\\SOFTWARE\\[WOW6432Node\\]%s [%s] if it exists' % (s.dst, s.detail)
            elif s.action == KEY_STEP:
                text = 'remove HKLM\\SOFTWARE\\[WOW6432Node\\]%s if it exists' % s.dst
            elif s.action == EMPTY_DIR_STEP:
                text = 'remove the folder %s if it is empty' % s.dst
            else:
                text = s.describe()
            lines.append('  %2d. %s' % (n, text))
        lines += ['  ERROR: ' + e for e in self.errors]
        lines += ['  warning: ' + w for w in self.warnings]
        if self.kind == 'fantasiax-install' and self.modes:
            lines.append('  MS Agent: Character.TTSModeID = "%s"  (%s)' % (self.modes[0]['guid'], self.modes[0]['name']))
        return '\n'.join(lines)

    def write_script(self, path: PathLike, confirm_crash: Optional[int] = None) -> str:
        """Write the elevated PowerShell script of this plan (never runs it). An install whose base
        engines hold values known to crash the engine is refused (InstallError) unless the plan was
        made with ``confirm_crash=2`` or ``confirm_crash=2`` is given here: the files are checked again."""
        if self.kind == 'fantasiax-install':
            _refuse_crash(self, confirm_crash)
        return _write_script(self, path)

    def write_uninstall_script(self, path: PathLike) -> str:
        return _write_script(plan_uninstall(self.target_dir, _from_plan=self), path)


def _registry_values(dll: str) -> list[RegistryValue]:
    ck = 'Classes\\CLSID\\%s' % CLSID
    return [RegistryValue(ck, '', CLASS_DESCRIPTION),
            RegistryValue(ck + '\\InprocServer32', '', dll),
            RegistryValue(ck + '\\InprocServer32', 'ThreadingModel', 'Apartment'),
            RegistryValue('Voice\\TextToSpeech\\Engine', ENGINE_NAME, CLSID)]


def _mode_rows(config: FantasiaXConfig) -> list[dict]:
    return [{'name': m.name, 'guid': _braced(m.mode_guid) if _is_guid(m.mode_guid) else m.mode_guid,
             'base': m.base.mode_guid, 'effects': [e.get('effect') for e in m.chain if isinstance(e, dict)]}
            for m in config.modes]


# ---- private base engines (base.dll) and the crash tier (ROADMAP.md section D.3)
def _norm(path: str) -> str:
    return os.path.normcase(os.path.realpath(path)).rstrip('\\/')


def _within(path: str, root: str) -> bool:
    """True when ``path`` is ``root`` or inside it (real paths, case-insensitive on Windows)."""
    p, r = _norm(path), _norm(root)
    return p == r or p.startswith(r + os.sep)


def protected_roots() -> list[str]:
    """The folders only administrators can change: the Windows folder and the Program Files folders
    (from the environment; empty off Windows)."""
    if os.name != 'nt':
        return []
    out: list[str] = []
    for k in ('SystemRoot', 'windir', 'ProgramFiles', 'ProgramFiles(x86)', 'ProgramW6432'):
        r = os.environ.get(k)
        if r and os.path.isabs(r) and _norm(r) not in [_norm(x) for x in out]:
            out.append(os.path.abspath(r))
    return out


def in_protected_folder(path: PathLike) -> bool:
    """True when ``path`` is inside the Windows or a Program Files folder (:func:`protected_roots`)."""
    return any(_within(os.fspath(path), r) for r in protected_roots())


def base_files(base: BaseVoice, rel_to: Optional[str] = None) -> list[str]:
    """The files a private base engine (``base.dll``) needs, DLL first; ``[]`` without ``base.dll``.
    A private msttssyn.dll speaks the ``*.vce`` voices (with their ``*.cfg``) of its own folder, so
    those come with it. Paths that do not exist are left out after the DLL."""
    p = base.resolved_dll(rel_to)
    if not p:
        return []
    out = [p]
    if base.kind == 'msttssyn':
        d = os.path.dirname(p)
        try:
            names = sorted(os.listdir(d), key=str.lower)
        except OSError:
            names = []
        out += [os.path.join(d, n) for n in names
                if os.path.splitext(n)[1].lower() in ('.vce', '.cfg') and os.path.isfile(os.path.join(d, n))]
    return out


def crash_findings(config: Union[FantasiaXConfig, FantasiaXMode]) -> list[str]:
    """Values known to crash the original engine in the private base engines of ``config`` (a mode
    or a whole configuration): the modes of a TruVoice engine copy, the .vce/.cfg voices next to a
    private msttssyn.dll, the speaker presets of an L&H voice DLL (:func:`voiceforge.install.crash_findings`).
    Bases without ``base.dll`` use the installed engines and effect chains never crash an engine, so
    they add nothing. Previews and WAV export allow these values; an install needs ``confirm_crash=2``."""
    from . import install as _install
    if isinstance(config, FantasiaXMode):
        modes, rel = [config], None
    else:
        modes, rel = list(config.modes), config.base_dir()
    files: list[str] = []
    for m in modes:
        files += base_files(m.base, rel)
    return _install.crash_findings(files) if files else []


def _plan_files(plan: InstallPlan) -> list[str]:
    """The base-engine files an install plan copies or uses in place (what the crash check reads):
    every copied or verified source except FantasiaX.dll itself and the syllable kits."""
    own = os.path.normcase(os.path.join(plan.target_dir or '', DLL_NAME))
    kits = os.path.normcase(os.path.join(plan.target_dir or '', KITS_DIR)) + os.sep
    return [s.src for s in plan.steps if s.src and (s.action == VERIFY_STEP or
            (s.action == 'copy' and os.path.normcase(s.dst or '') != own
             and not os.path.normcase(s.dst or '').startswith(kits)))]


def _check_crash(plan: FantasiaXPlan, confirm_crash: Any) -> list[str]:
    """Crash-tier values in the plan's base engines: a plan error unless confirmed twice (then a warning)."""
    from . import install as _install, limits
    if limits.confirm_crash_ok(confirm_crash):
        plan.confirm_crash = int(confirm_crash)
    found = _install.crash_findings(_plan_files(plan))
    if not found:
        return found
    errs = limits.require_crash_confirmation(found, plan.confirm_crash, 'this Fantasia X voice')
    for e in errs:
        if e not in plan.errors:
            plan.errors.append(e)
    if not errs:
        w = 'installing a base voice with values known to crash the original engine (confirmed twice): ' + '; '.join(found)
        if w not in plan.warnings:
            plan.warnings.append(w)
    return found


def _refuse_crash(plan: FantasiaXPlan, confirm_crash: Optional[int]) -> None:
    """Raise InstallError when the plan's base engines hold crash-tier values that were not confirmed
    twice (when the plan was made or now): every way of writing the install script reads the files again,
    so a plan whose errors were cleared cannot get past the check."""
    from . import install as _install, limits
    if limits.confirm_crash_ok(confirm_crash) or limits.confirm_crash_ok(getattr(plan, 'confirm_crash', 0)):
        return
    found = _install.crash_findings(_plan_files(plan))
    if found:
        raise InstallError(limits.require_crash_confirmation(found, 0, 'this Fantasia X voice')[0])


def _plan_bases(config: FantasiaXConfig, tdir: str, plan: FantasiaXPlan) -> tuple[list, dict]:
    """Steps that put the private base engines (``base.dll``) in place, and ``{normcase(dll): installed
    path}``. A base engine outside the Windows and Program Files folders is copied into
    ``<target>\\bases\\<hash>\\`` (with the voices of an msttssyn copy), because every SAPI 4 program on
    the machine, elevated ones included, will load it: a file in a user folder could be changed or
    deleted later. One already in a protected folder (or in the install folder) is used in place. The
    script checks the SHA-256 of every file either way."""
    rel = config.base_dir()
    steps: list = []
    where: dict = {}
    for m in config.modes:
        files = base_files(m.base, rel)
        if not files:
            continue
        src = files[0]
        key = os.path.normcase(src)
        if key in where:
            for b in plan.bases:
                if os.path.normcase(b['dll']) == key:
                    b['modes'].append(m.name)
            continue
        if not os.path.isfile(src):
            continue                                    # config.problems() reported it
        sums = [(f, _sha256(f)) for f in files]
        if in_protected_folder(src) or _within(src, tdir):
            why = 'in the install folder' if _within(src, tdir) else 'in a protected folder'
            steps += [InstallStep(VERIFY_STEP, src=f, sha256=h, detail='base voice of %r, %s' % (m.name, why)) for f, h in sums]
            where[key] = src
            plan.bases.append({'dll': src, 'installed': src, 'copied': False, 'modes': [m.name]})
            continue
        if m.base.kind == 'clsid':
            plan.errors.append('mode %r: base.dll %s is in a folder that programs without administrator rights can change, '
                               'and every SAPI 4 program would load it from there. Install that engine first (into Program '
                               'Files or Windows) and point base.dll there, or use base.kind "truvoice" or "msttssyn", '
                               'whose files Fantasia X copies into its own folder' % (m.name, src))
            continue
        tag = hashlib.sha256('\n'.join('%s %s' % (os.path.basename(f).lower(), h) for f, h in sums).encode('utf-8'))
        d = os.path.join(tdir, BASES_DIR, tag.hexdigest()[:16].upper())
        if not paths.ansi_ok(d):
            plan.errors.append('mode %r: the folder %s has characters outside the ANSI code page; the original engines '
                               'cannot load voices from there' % (m.name, d))
            continue
        for f, h in sums:
            steps.append(InstallStep('copy', src=os.path.abspath(f), dst=os.path.join(d, os.path.basename(f)), sha256=h,
                                     detail='base voice of %r' % m.name))
        where[key] = os.path.join(d, os.path.basename(src))
        plan.bases.append({'dll': src, 'installed': where[key], 'copied': True, 'modes': [m.name],
                           'files': [os.path.join(d, os.path.basename(f)) for f, _ in sums]})
    return steps, where


def _plan_kits(config: FantasiaXConfig, tdir: str, plan: FantasiaXPlan, rows: list) -> list:
    """Steps that copy the syllable kits of the modes with an emotion style into ``<target>\\kits\\``
    (SHA-256 checked); ``rows`` (the modes of the FantasiaX.json to install) then name each kit
    relative to the installed file (``kits\\<file>``). Modes without an emotion style lose ``kit``.
    A mode whose kit has not been rendered yet gets a warning: it speaks with the line's own vowels
    until the scripts are written again after a preview (or :func:`ensure_kits`)."""
    rel = config.base_dir()
    d = os.path.join(tdir, KITS_DIR)
    steps: list = []
    names: dict = {}                    # normcase(source) -> file name in <target>\kits
    for m, row in zip(config.modes, rows):
        row.pop('kit', None)
        if not needs_kit(m.chain):
            continue
        src = mode_kit(m, rel)
        if not src:
            plan.warnings.append('mode %r: its syllable kit has not been rendered yet, so its laughs and sobs will use '
                                 'the line\'s own vowels; preview the mode once (VoiceForge then renders the kit) and '
                                 'write the scripts again' % m.name)
            continue
        src = os.path.abspath(src)
        key = os.path.normcase(src)
        if key in names:
            next(k for k in plan.kits if os.path.normcase(k['kit']) == key)['modes'].append(m.name)
        else:
            h = _sha256(src)
            name = os.path.basename(src)
            if name.lower() in [n.lower() for n in names.values()]:      # two kits of the same name
                stem, ext = os.path.splitext(name)
                name = '%s-%s%s' % (stem, h[:8], ext)
            names[key] = name
            steps.append(InstallStep('copy', src=src, dst=os.path.join(d, name), sha256=h,
                                     detail='syllable kit of %r' % m.name))
            plan.kits.append({'kit': src, 'installed': os.path.join(d, name), 'modes': [m.name]})
        row['kit'] = KITS_DIR + '\\' + names[key]
    return steps


def plan_install(config: FantasiaXConfig, target_dir: Optional[PathLike] = None, dll: Optional[PathLike] = None,
                 extreme: bool = False, confirm_crash: int = 0) -> FantasiaXPlan:
    """Plan installing FantasiaX.dll + FantasiaX.json into ``target_dir`` (default
    :func:`default_target_dir`) and registering the engine for every SAPI 4 program:

    1. a read-only check that the CLSID and the engine name are free (or already Fantasia X's);
    2. copy FantasiaX.dll (SHA-256 checked); copy every private base engine (``base.dll``) that is
       not in a protected folder into ``<target>\\bases\\<hash>\\`` (an msttssyn copy with the
       .vce/.cfg voices of its folder), SHA-256 checked, and check the SHA-256 of the ones used in
       place; copy the syllable kits of the modes with an emotion style into ``<target>\\kits\\``
       (:func:`mode_kit`; a mode without one gets a warning); write FantasiaX.json, whose
       ``base.dll`` and ``kit`` paths name the installed copies;
    3. ``HKLM\\SOFTWARE\\[WOW6432Node\\]Classes\\CLSID\\{CLSID}`` with ``InprocServer32`` = the DLL,
       Apartment threading; the value ``Voice\\TextToSpeech\\Engine\\VoiceForgeFantasiaX`` = CLSID;
       a stale ``Engine\\{CLSID}`` mode-cache key is removed (speech.dll then asks the engine live);
    4. the install record.

    The plan's ``errors`` block the script: configuration problems, a missing DLL, no modes, a
    ``base.kind`` "clsid" engine outside a protected folder, and base engines with values known to
    crash the original engine unless ``confirm_crash=2`` (the user confirmed twice; ROADMAP.md D.3:
    a crash inside MS Agent closes the whole program)."""
    tdir = os.path.abspath(os.fspath(target_dir)) if target_dir is not None else default_target_dir()
    plan = FantasiaXPlan(kind='fantasiax-install', item_id=ITEM_ID, target_dir=tdir)
    plan.modes = _mode_rows(config)
    plan.errors += config.problems(extreme=extreme, check_files=True)
    if not config.modes:
        plan.errors.append('the configuration has no modes')
    src = os.fspath(dll) if dll is not None else dll_path()
    if not src or not os.path.isfile(src):
        plan.errors.append('FantasiaX.dll is missing (build it with tools/fantasiax/build.cmd)')
    if not tdir:
        plan.errors.append('no target folder (Program Files unknown); pass target_dir')
    if plan.errors:
        return plan
    try:
        data = config.to_dict()
    except ValidationError as e:
        plan.errors += list(e.problems or [str(e)])
        return plan
    base_steps, where = _plan_bases(config, tdir, plan)
    rel = config.base_dir()
    for m, row, d in zip(config.modes, plan.modes, data['modes']):
        p = m.base.resolved_dll(rel)
        if p and os.path.normcase(p) in where:
            d['base']['dll'] = row['base_dll'] = where[os.path.normcase(p)]
    base_steps += _plan_kits(config, tdir, plan, data['modes'])
    plan.config_text = json.dumps(data, indent=1, ensure_ascii=False) + '\n'
    info = dll_info(src)
    plan.dll_has_fxdsp = info['fxdsp']
    uses_fx = any(m.chain and not all(isinstance(e, dict) and e.get('effect') in BUILTIN_EFFECTS for e in m.chain)
                  for m in config.modes)
    if uses_fx and not info['fxdsp']:
        plan.warnings.append('this FantasiaX.dll was built without the fxdsp effect library: modes with effects '
                             'will speak without them until it is rebuilt with tools/fantasiax/fxdsp present')
    ws = [m for m in config.modes if is_wavesynth(m.chain)]
    if ws and info['fxdsp'] and not info['wavesynth']:
        plan.warnings.append('this FantasiaX.dll is older than the Wave Synth: its Wave Synth voices will speak with '
                             'their reader\'s own voice until it is rebuilt (tools/fantasiax/build.cmd)')
    for why in sorted({wavesynth_reader_problem(m.base, rel) for m in ws} - {''}):
        plan.warnings.append(why)
    tgt_dll = os.path.join(tdir, DLL_NAME)
    tgt_cfg = os.path.join(tdir, CONFIG_NAME)
    for p in [tgt_dll, tgt_cfg] + [s.dst for s in base_steps if s.dst]:
        if any(ord(c) < 32 for c in p):
            plan.errors.append('control character in %r' % p)
    plan.registry = _registry_values(tgt_dll)
    plan.registry_keys = ['Classes\\CLSID\\%s' % CLSID, 'Voice\\TextToSpeech\\Engine\\%s' % CLSID]
    plan.steps = [InstallStep(CHECK_STEP, dst=tgt_dll),
                  InstallStep('copy', src=os.path.abspath(src), dst=tgt_dll, sha256=info['sha256'])]
    plan.steps += base_steps
    plan.steps.append(InstallStep(CONFIG_STEP, dst=tgt_cfg, data=plan.config_text))
    plan.steps += [InstallStep(REGISTRY_STEP, dst=r.key, detail=r.name, data=r.value) for r in plan.registry]
    copies = [{'path': s.dst, 'sha256': s.sha256, 'backup': None} for s in base_steps if s.action == 'copy']
    plan.manifest = {'voiceforge_install': MANIFEST_VERSION, 'id': ITEM_ID, 'kind': 'fantasiax',
                     'installed': datetime.datetime.now().isoformat(timespec='seconds'), 'target_dir': tdir,
                     'clsid': CLSID, 'engine_name': ENGINE_NAME,
                     'files': [{'path': tgt_dll, 'sha256': info['sha256'], 'backup': None}, {'path': tgt_cfg, 'backup': None}] + copies,
                     'bases': plan.bases, 'registry': [r.__dict__ for r in plan.registry], 'modes': plan.modes}
    plan.steps.append(InstallStep('write-manifest', dst=_install_record_path(), data=json.dumps(plan.manifest, indent=1)))
    plan.warnings.append('restart programs that use SAPI 4 voices (MS Agent applications) to see the new voices')
    _check_crash(plan, confirm_crash)
    return plan


def plan_uninstall(target_dir: Optional[PathLike] = None, _from_plan: Optional[FantasiaXPlan] = None) -> FantasiaXPlan:
    """Plan removing Fantasia X, files first and the registry afterwards (a program that still has
    FantasiaX.dll loaded stops the script before anything is changed): FantasiaX.dll, FantasiaX.json,
    the base-engine copies (``bases``) and the syllable kits (``kits``) from ``target_dir`` (default: the recorded install folder,
    else :func:`default_target_dir`); then the engine value, the COM class and a mode-cache key if one
    exists; the install record; and the folders the install made when they are empty. Only files
    inside the install folder are deleted. The original engines are not touched."""
    rec = None
    try:
        with open(_install_record_path(), encoding='utf-8-sig') as f:
            rec = json.load(f)
    except (OSError, ValueError):
        rec = None
    if target_dir is not None:
        tdir = os.path.abspath(os.fspath(target_dir))
    elif _from_plan is not None and _from_plan.target_dir:
        tdir = _from_plan.target_dir
    elif rec and rec.get('target_dir'):
        tdir = rec['target_dir']
    else:
        tdir = default_target_dir()
    plan = FantasiaXPlan(kind='fantasiax-uninstall', item_id=ITEM_ID, target_dir=tdir)
    if not tdir:
        plan.errors.append('no target folder; pass target_dir')
        return plan
    plan.modes = list((_from_plan.modes if _from_plan else None) or (rec or {}).get('modes') or [])
    plan.registry = _registry_values(os.path.join(tdir, DLL_NAME))
    plan.registry_keys = ['Classes\\CLSID\\%s' % CLSID, 'Voice\\TextToSpeech\\Engine\\%s' % CLSID]
    files = [os.path.join(tdir, DLL_NAME), os.path.join(tdir, CONFIG_NAME)]
    recorded = ((_from_plan.manifest if _from_plan is not None else None) or rec or {}).get('files') or []
    for r in recorded:
        p = r.get('path') if isinstance(r, dict) else None
        # only files inside the install folder: a damaged or edited record cannot delete anything else
        if isinstance(p, str) and os.path.isabs(p) and _within(p, tdir) and _norm(p) != _norm(tdir) \
                and os.path.normcase(p) not in [os.path.normcase(x) for x in files]:
            files.append(p)
    plan.steps = [InstallStep('delete', dst=f) for f in files]
    plan.steps.append(InstallStep(TREE_STEP, dst=os.path.join(tdir, BASES_DIR), detail='the base-engine copies'))
    plan.steps.append(InstallStep(TREE_STEP, dst=os.path.join(tdir, KITS_DIR), detail='the syllable kits'))
    plan.steps.append(InstallStep(ENGINE_VALUE_STEP, dst='Voice\\TextToSpeech\\Engine', detail=ENGINE_NAME))
    plan.steps += [InstallStep(KEY_STEP, dst=k) for k in plan.registry_keys]
    rec_path = _install_record_path()
    plan.steps.append(InstallStep('delete-manifest', dst=rec_path))
    for d in (tdir, os.path.dirname(rec_path)):
        plan.steps.append(InstallStep(EMPTY_DIR_STEP, dst=d))
        parent = os.path.dirname(d)
        if os.path.basename(parent).lower() == 'voiceforge':          # %ProgramFiles(x86)%\VoiceForge, %ProgramData%\VoiceForge
            plan.steps.append(InstallStep(EMPTY_DIR_STEP, dst=parent))
    plan.warnings.append('if a program still has FantasiaX.dll loaded, close it first (the script then stops before '
                         'it changes anything)')
    return plan


def _q(s: str) -> str:
    """A single-quoted PowerShell literal (every PowerShell single-quote character doubled)."""
    if any(ord(c) < 32 for c in s):
        raise InstallError('control character in %r' % s)
    return "'" + ''.join(c + c if c in "'‘’‚‛" else c for c in s) + "'"


def _here(data: str) -> Optional[str]:
    """A single-quoted here-string of ``data`` when that is safe, else None."""
    lines = data.split('\n')
    if any(l.lstrip()[:1] in "'‘’‚‛" and l.lstrip()[1:2] == '@' for l in lines):
        return None
    if any(ord(c) < 32 and c not in '\n\t' for c in data):
        return None
    return "@'\n" + data.rstrip('\n') + "\n'@"


_HEADER = r'''#Requires -RunAsAdministrator
# {title}
# Generated by VoiceForge on {when}. Run from an elevated PowerShell:
#     powershell -NoProfile -ExecutionPolicy Bypass -File "{script}"
# VoiceForge never runs this script itself.
{plan_lines}
Set-StrictMode -Version 2
$ErrorActionPreference = 'Stop'
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {{
    throw 'This script changes Program Files and the registry: run it as administrator.'
}}
function Assert-Sha256([string]$Path, [string]$Expected) {{
    $h = (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash
    if ($h -ne $Expected) {{ throw "SHA-256 of $Path is $h, expected $Expected (file changed since the plan was made)" }}
}}
# SAPI 4 and its engines are 32-bit: on 64-bit Windows their registry lives under WOW6432Node
if ([Environment]::Is64BitOperatingSystem) {{ $sw = 'HKLM:\SOFTWARE\WOW6432Node' }} else {{ $sw = 'HKLM:\SOFTWARE' }}
function Set-Value([string]$Key, [string]$Name, [string]$Value) {{
    $k = Join-Path $sw $Key
    if (-not (Test-Path -LiteralPath $k)) {{ New-Item -Path $k -Force | Out-Null }}
    if ($Name -eq '') {{ Set-Item -LiteralPath $k -Value $Value }}
    else {{ New-ItemProperty -LiteralPath $k -Name $Name -PropertyType String -Value $Value -Force | Out-Null }}
    Write-Host "set $k [$Name] = $Value"
}}
function Remove-Key([string]$Key) {{
    $k = Join-Path $sw $Key
    if (Test-Path -LiteralPath $k) {{ Remove-Item -LiteralPath $k -Recurse -Force; Write-Host "removed $k" }}
}}
'''


def _write_script(plan: FantasiaXPlan, path: PathLike) -> str:
    if not plan.ok:
        raise InstallError('plan has errors:\n  ' + '\n  '.join(plan.errors))
    path = os.path.abspath(os.fspath(path))
    install = plan.kind == 'fantasiax-install'
    title = 'Install VoiceForge Fantasia X (SAPI 4 live-effects engine)' if install else 'Uninstall VoiceForge Fantasia X'
    plan_lines = '\n'.join('#   ' + ''.join(c if 32 <= ord(c) < 127 else '?' for c in line) for line in plan.describe().split('\n'))
    text = _HEADER.format(title=title, when=datetime.datetime.now().isoformat(timespec='seconds'),
                          script=''.join(c if 32 <= ord(c) < 127 else '?' for c in path), plan_lines=plan_lines)
    body: list[str] = []
    if install:
        dll = os.path.join(plan.target_dir, DLL_NAME)
        for s in plan.steps:
            if s.action == CHECK_STEP:
                body += [
                    '$k = Join-Path $sw %s' % _q('Classes\\CLSID\\%s\\InprocServer32' % CLSID),
                    "if (Test-Path -LiteralPath $k) { $cur = (Get-Item -LiteralPath $k).GetValue(''); "
                    "if ($cur -and ($cur -ne %s)) { throw (%s + $cur + %s) } }"
                    % (_q(dll), _q('CLSID %s is registered for ' % CLSID), _q('; uninstall that copy of Fantasia X first')),
                    '$k = Join-Path $sw %s' % _q('Voice\\TextToSpeech\\Engine'),
                    'if (Test-Path -LiteralPath $k) { $cur = (Get-Item -LiteralPath $k).GetValue(%s); '
                    'if ($cur -and ($cur -ne %s)) { throw (%s + $cur) } }'
                    % (_q(ENGINE_NAME), _q(CLSID), _q('the engine name %s is used by ' % ENGINE_NAME)),
                    'Write-Host %s' % _q('registry check passed'),
                ]
            elif s.action == 'copy':
                body += ['Assert-Sha256 %s %s' % (_q(s.src), _q(s.sha256)),
                         'New-Item -ItemType Directory -Force -Path %s | Out-Null' % _q(os.path.dirname(s.dst)),
                         'Copy-Item -LiteralPath %s -Destination %s -Force' % (_q(s.src), _q(s.dst)),
                         'Assert-Sha256 %s %s' % (_q(s.dst), _q(s.sha256)),
                         'Write-Host %s' % _q('installed ' + s.dst)]
            elif s.action == VERIFY_STEP:
                body += ['Assert-Sha256 %s %s' % (_q(s.src), _q(s.sha256)),
                         'Write-Host %s' % _q('checked ' + s.src)]
            elif s.action == CONFIG_STEP:
                here = _here(s.data or '')
                if here is None:
                    import base64
                    here = "[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('%s'))" % base64.b64encode(
                        (s.data or '').encode('utf-8')).decode('ascii')
                body += ['$config = %s' % here,
                         '[IO.File]::WriteAllText(%s, $config, (New-Object Text.UTF8Encoding($false)))' % _q(s.dst),
                         'Write-Host %s' % _q('wrote ' + s.dst)]
            elif s.action == REGISTRY_STEP:
                body.append('Set-Value %s %s %s' % (_q(s.dst or ''), _q(s.detail or ''), _q(s.data or '')))
            elif s.action == 'write-manifest':
                body += ['New-Item -ItemType Directory -Force -Path %s | Out-Null' % _q(os.path.dirname(s.dst)),
                         'Set-Content -LiteralPath %s -Value %s -Encoding UTF8' % (_q(s.dst), _q(json.dumps(json.loads(s.data or '{}')))),
                         'Write-Host %s' % _q('recorded ' + s.dst)]
            else:
                raise InstallError('unknown step %r in a Fantasia X plan' % s.action)
        # speech.dll asks an engine for its modes on every start unless an Engine\{clsid} cache key
        # exists (docs/formats/fantasiax.md section 4): make sure none is left from an older install
        body.append('Remove-Key %s' % _q('Voice\\TextToSpeech\\Engine\\%s' % CLSID))
        names = ', '.join(m['name'] for m in plan.modes)
        body.append('Write-Host %s' % _q('Done. Restart programs that use SAPI 4 voices. New voices: ' + names))
        if plan.modes:
            body.append('Write-Host %s' % _q('MS Agent: Character.TTSModeID = "%s" (%s)' % (plan.modes[0]['guid'], plan.modes[0]['name'])))
    else:
        body += _uninstall_body(plan)
    text += '\n'.join(body) + '\n'
    with open(path, 'w', encoding='utf-8-sig', newline='\r\n') as f:
        f.write(text)
    return path


def _uninstall_body(plan: FantasiaXPlan) -> list[str]:
    """The uninstall script after the header: a check that no file is in use, then the plan's steps in
    order (files first, then the registry, the record and the empty folders). Each message is printed
    only for something that was there."""
    files = [s.dst for s in plan.steps if s.action == 'delete' and s.dst]
    trees = [s.dst for s in plan.steps if s.action == TREE_STEP and s.dst]
    body = ['function Remove-EmptyDir([string]$Dir) {',
            '    if ((Test-Path -LiteralPath $Dir -PathType Container) -and -not (Get-ChildItem -LiteralPath $Dir -Force)) {',
            '        Remove-Item -LiteralPath $Dir -Force; Write-Host "removed the empty folder $Dir"',
            '    }',
            '}',
            '# 1. stop before changing anything while a program has one of the files loaded (a loaded DLL cannot',
            '#    be opened for writing); read-only files are left to Remove-Item -Force',
            '$files = @(%s)' % ', '.join(_q(f) for f in files)]
    for t in trees:
        body.append('if (Test-Path -LiteralPath %s) { $files += @(Get-ChildItem -LiteralPath %s -Recurse -File -Force '
                    '| ForEach-Object { $_.FullName }) }' % (_q(t), _q(t)))
    body += ['$busy = @()',
             'foreach ($f in $files) {',
             '    if ((Test-Path -LiteralPath $f -PathType Leaf) -and -not (Get-Item -LiteralPath $f -Force).IsReadOnly) {',
             "        try { ([IO.File]::Open($f, 'Open', 'ReadWrite', 'None')).Close() } catch { $busy += $f }",
             '    }',
             '}',
             'if ($busy.Count -gt 0) { throw (%s + ($busy -join %s) + %s) }'
             % (_q('In use: '), _q(', '), _q('. Close the programs that use SAPI 4 voices (MS Agent applications) and run '
                                             'this script again; nothing was changed.')),
             '# 2. the files first, then the registry: if a file cannot be deleted, Fantasia X stays registered']
    for s in plan.steps:
        if s.action in ('delete', 'delete-manifest'):
            body.append('if (Test-Path -LiteralPath %s) { Remove-Item -LiteralPath %s -Force; Write-Host %s }'
                        % (_q(s.dst), _q(s.dst), _q('removed ' + s.dst)))
        elif s.action == TREE_STEP:
            body.append('if (Test-Path -LiteralPath %s) { Remove-Item -LiteralPath %s -Recurse -Force; Write-Host %s }'
                        % (_q(s.dst), _q(s.dst), _q('removed ' + s.dst)))
        elif s.action == ENGINE_VALUE_STEP:
            body.append('$k = Join-Path $sw %s; if ((Test-Path -LiteralPath $k) -and ($null -ne (Get-Item -LiteralPath $k).GetValue(%s))) '
                        '{ Remove-ItemProperty -LiteralPath $k -Name %s; Write-Host %s }'
                        % (_q(s.dst or ''), _q(s.detail), _q(s.detail), _q('removed the engine entry ' + s.detail)))
        elif s.action == KEY_STEP:
            body.append('Remove-Key %s' % _q(s.dst or ''))
        elif s.action == EMPTY_DIR_STEP:
            body.append('Remove-EmptyDir %s' % _q(s.dst or ''))
        else:
            raise InstallError('unknown step %r in a Fantasia X uninstall plan' % s.action)
    body.append('Write-Host %s' % _q('Done. The original engines were not touched.'))
    return body


def write_install_script(plan: FantasiaXPlan, path: PathLike, confirm_crash: Optional[int] = None) -> str:
    """Write the elevated PowerShell script of an install plan; returns its path (never runs it).
    Base engines with values known to crash the original engine are refused (InstallError) unless the
    plan was made with ``confirm_crash=2`` or ``confirm_crash=2`` is given here."""
    if not isinstance(plan, FantasiaXPlan):
        raise InstallError('not a Fantasia X plan')
    return plan.write_script(path, confirm_crash=confirm_crash)


def write_uninstall_script(plan: Optional[FantasiaXPlan], path: PathLike) -> str:
    """Write the script that removes Fantasia X (from an install plan, or ``None`` = the recorded install)."""
    if plan is None:
        return _write_script(plan_uninstall(), path)
    if plan.kind == 'fantasiax-uninstall':
        return _write_script(plan, path)
    return plan.write_uninstall_script(path)


def installed() -> Optional[dict]:
    """Read-only: ``{dll, config, engine_value}`` when Fantasia X is registered on this machine, else None."""
    dll = _registered(CLSID)
    if not dll:
        return None
    val = None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Voice\TextToSpeech\Engine', 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_32KEY) as k:
            val = winreg.QueryValueEx(k, ENGINE_NAME)[0]
    except OSError:
        val = None
    return {'dll': dll, 'config': os.path.join(os.path.dirname(dll), CONFIG_NAME), 'engine_value': val}


def agent_problem(mode: Union[FantasiaXMode, str]) -> str:
    """Read-only: ``''`` when MS Agent can speak with ``mode`` (a mode or its GUID) on this machine,
    i.e. Fantasia X is installed and its installed FantasiaX.json lists the mode; otherwise one
    sentence for the user that says what is missing and what to do (e.g. for a failed "Test in MS
    Agent"). Never says that a mode is missing from the installed file when nothing is installed."""
    if isinstance(mode, FantasiaXMode):
        guid, name = mode.mode_guid, mode.name
    else:
        guid, name = str(mode), str(mode)
    inst = installed()
    if not inst:
        return ('Fantasia X is not installed on this computer, so MS Agent cannot speak with %s yet. Use "Write install '
                'scripts", run Install-FantasiaX.ps1 in PowerShell as administrator, then restart the MS Agent program. '
                'Preview works without installing.' % name)
    if inst.get('engine_value') is None:
        return ('Fantasia X is only partly installed: its engine entry %s is missing. Run Install-FantasiaX.ps1 again as '
                'administrator.' % ENGINE_NAME)
    if not os.path.isfile(inst['config']):
        return ('the installed Fantasia X has no %s next to %s. Run Install-FantasiaX.ps1 again as administrator.'
                % (CONFIG_NAME, inst['dll']))
    try:
        cfg = load_config(inst['config'], starter=False)
    except (ValidationError, OSError, ValueError) as e:
        return 'the installed %s cannot be read (%s). Run Install-FantasiaX.ps1 again as administrator.' % (inst['config'], e)
    try:
        there = cfg.mode(guid if _is_guid(guid) else name)
    except KeyError:
        return ('%s is not in the installed %s: it was added or changed after the last install. Write the install scripts '
                'again and run Install-FantasiaX.ps1 as administrator.' % (name, inst['config']))
    if is_wavesynth(there.chain):
        try:
            old_dll = not dll_info(inst['dll'])['wavesynth']
        except (EngineError, OSError):
            old_dll = False
        if old_dll:
            return ('the installed Fantasia X (%s) is older than the Wave Synth, so %s speaks with its reader\'s own voice. '
                    'Write the install scripts again and run Install-FantasiaX.ps1 as administrator.' % (inst['dll'], name))
        if isinstance(mode, FantasiaXMode) and is_wavesynth(mode.chain):
            try:
                same = (json.dumps(normalize_chain(mode.chain), sort_keys=True) ==
                        json.dumps(normalize_chain(there.chain), sort_keys=True))
            except (ValidationError, TypeError, ValueError):
                same = True
            if not same:
                return ('the installed %s has older settings of %s: it was changed after the last install. Write the '
                        'install scripts again and run Install-FantasiaX.ps1 as administrator.' % (inst['config'], name))
    return ''


# =============================================================================================
# MS Agent
# =============================================================================================
def agent_snippet(mode: Union[FantasiaXMode, str], language: str = 'vbscript', character: str = 'Merlin') -> str:
    """Code that makes an MS Agent character speak with a Fantasia X mode (after the install):
    ``Character.TTSModeID`` = the mode GUID. ``language``: 'vbscript' or 'jscript'."""
    if isinstance(mode, FantasiaXMode):
        guid, name = _braced(mode.mode_guid), mode.name
    else:
        guid, name = _braced(mode), ''
    if not re.match(r'^[A-Za-z][A-Za-z0-9_ ]*$', character):
        raise ValueError('character must be a plain name like Merlin')
    acs = character.lower().replace(' ', '') + '.acs'
    line = 'Hello! I am speaking with Fantasia X%s.' % ((' as ' + name.replace('"', "'")) if name else '')
    if language == 'vbscript':
        return ('\' %s\n' % (name or guid) +
                'Set agent = CreateObject("Agent.Control.2")\n'
                'agent.Connected = True\n'
                'agent.Characters.Load "%s", "%s"\n' % (character, acs) +
                'Set ch = agent.Characters("%s")\n' % character +
                'ch.TTSModeID = "%s"\n' % guid +
                'ch.Show\n'
                'ch.Speak "%s"\n' % line)
    if language == 'jscript':
        return ('// %s\n' % (name or guid) +
                'var agent = new ActiveXObject("Agent.Control.2");\n'
                'agent.Connected = true;\n'
                'agent.Characters.Load("%s", "%s");\n' % (character, acs) +
                'var ch = agent.Characters("%s");\n' % character +
                'ch.TTSModeID = "%s";\n' % guid +
                'ch.Show();\n'
                'ch.Speak("%s");\n' % line)
    raise ValueError('language must be vbscript or jscript')


def live_effects() -> list[dict]:
    """The effects a Fantasia X chain can use: ``[{name, label, help, params: [ParamSpec dicts], builtin}]``
    (voiceforge.fx effects with ``live`` set, then the built-in test effects)."""
    out = []
    fx = _fx()
    if fx is not None:
        for name, spec in fx.EFFECTS.items():
            if getattr(spec, 'live', True):
                d = spec.as_dict()
                d['builtin'] = False
                out.append(d)
    for name, spec in BUILTIN_EFFECTS.items():
        out.append({'name': name, 'label': spec['label'], 'help': spec['help'], 'builtin': True,
                    'params': [{'key': k, 'min': v[0], 'max': v[1], 'default': v[2], 'unit': v[3], 'help': v[4],
                                'extreme_min': v[0], 'extreme_max': v[1]} for k, v in spec['params'].items()]})
    return out


def write_scripts(config: FantasiaXConfig, out_dir: Optional[PathLike] = None, target_dir: Optional[PathLike] = None,
                  dll: Optional[PathLike] = None, extreme: bool = False, confirm_crash: int = 0, kits: bool = True,
                  kit_progress: Optional[Callable[[int, int], None]] = None) -> tuple[str, str, FantasiaXPlan]:
    """Plan the install of ``config`` and write ``Install-FantasiaX.ps1`` + ``Uninstall-FantasiaX.ps1``
    into ``out_dir`` (default ``<work folder>/fantasiax``). Returns ``(install, uninstall, plan)``.
    With ``kits`` the syllable kits the emotion styles need are rendered first when they do not exist
    yet (:func:`ensure_kits`, about ten seconds per base voice; ``kit_progress(done, total)``); the
    install copies them. The scripts are only written, never run. Raises :class:`InstallError` when
    the plan has errors, among them base engines with values known to crash the original engine
    unless ``confirm_crash=2`` (asked twice, :func:`plan_install`). Rebuilding FantasiaX.dll or
    changing a base engine afterwards changes its SHA-256: write the scripts again then."""
    if kits:
        try:
            ensure_kits(config, progress=kit_progress, dll=dll)
        except (VoiceForgeError, OSError) as e:     # the plan warns about each mode without a kit
            log.warning('syllable kits not rendered: %s', e)
    plan = plan_install(config, target_dir=target_dir, dll=dll, extreme=extreme, confirm_crash=confirm_crash)
    if not plan.ok:
        raise InstallError('cannot plan the Fantasia X install:\n  ' + '\n  '.join(plan.errors))
    d = os.path.abspath(os.fspath(out_dir)) if out_dir is not None else os.path.join(paths.work_dir(), 'fantasiax')
    os.makedirs(d, exist_ok=True)
    inst = write_install_script(plan, os.path.join(d, 'Install-FantasiaX.ps1'))
    uninst = write_uninstall_script(plan, os.path.join(d, 'Uninstall-FantasiaX.ps1'))
    return inst, uninst, plan


# =============================================================================================
# command line: py -m voiceforge.fantasiax ...
# =============================================================================================
def main(argv: Optional[list] = None) -> int:
    """``py -m voiceforge.fantasiax starter|modes|add-wavesynth|say|install-script`` (see ``--help``)."""
    import argparse
    ap = argparse.ArgumentParser(prog='python -m voiceforge.fantasiax',
                                 description='Fantasia X, the live-effects SAPI 4 engine: modes, previews and install scripts.')
    ap.add_argument('-v', '--verbose', action='store_true', help='Log details (debug level).')
    sub = ap.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('starter', help='Write the starter set of modes as a FantasiaX.json.')
    s.add_argument('--out', help='File to write (default: tools/fantasiax/FantasiaX.json, next to the DLL).')
    s = sub.add_parser('modes', help='List the modes of a FantasiaX.json.')
    s.add_argument('--config', help='FantasiaX.json to read (default: the working file, else the starter set).')
    s = sub.add_parser('add-wavesynth', help='Add a Wave Synth voice (a preset or a .wsv voice file) to a FantasiaX.json, '
                                             'so MS Agent speaks with it live once installed.')
    s.add_argument('voice', help='A Wave Synth preset (e.g. Robot; py -m voiceforge.wavesynth presets) or a .wsv file.')
    s.add_argument('--name', help='The voice name SAPI 4 programs list (default: "Wave Synth: <voice> (<reader>)").')
    s.add_argument('--config', help='FantasiaX.json to change (default: the working file, else the starter set).')
    s = sub.add_parser('say', help='Speak text with a mode through FantasiaX.dll (no install, no registry) into a WAV.')
    s.add_argument('mode', help='Mode name or GUID.')
    s.add_argument('text', help='Text to speak (SAPI 4 tags such as \\Pau=300\\ allowed).')
    s.add_argument('--out', required=True, help='WAV file to write.')
    s.add_argument('--config', help='FantasiaX.json to read (default: the working file, else the starter set).')
    s = sub.add_parser('install-script', help='Write the elevated install and uninstall PowerShell scripts (never runs them).')
    s.add_argument('--config', help='FantasiaX.json to install (default: the working file, else the starter set).')
    s.add_argument('--out-dir', help='Folder for Install-FantasiaX.ps1 / Uninstall-FantasiaX.ps1 (default: <work>/fantasiax).')
    s.add_argument('--target', help='Install folder (default: %%ProgramFiles(x86)%%\\VoiceForge\\FantasiaX).')
    from .cli import add_confirm_crash_option, cli_wording, crash_confirmed_warning, expand_confirm_crash
    add_confirm_crash_option(s)                   # counted: twice = confirm_crash=2 (also the older --confirm-crash 2)
    a = ap.parse_args(expand_confirm_crash(sys.argv[1:] if argv is None else argv))
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format='%(levelname)s %(name)s: %(message)s')
    def kit_cb(done: int, total: int) -> None:
        if done == 1 or done == total or done % 10 == 0:
            log.info("recording the voice's syllables for the laughs and sobs (once per voice): %d of %d", done, total)
    try:
        if a.cmd == 'starter':
            p = write_starter_config(a.out)
            log.info('wrote %d starter modes to %s', len(STARTER_SET), p)
        elif a.cmd == 'modes':
            for m in load_config(a.config):
                sys.stdout.write('%s  %-48s %s\n' % (m.mode_guid, m.name, ', '.join(str(e.get('effect')) for e in m.chain)))
        elif a.cmd == 'add-wavesynth':
            v, vname = wavesynth_voice(a.voice)
            cfg = load_config(a.config)
            m = cfg.add_wavesynth(v, vname, name=a.name)
            p = save_config(cfg, a.config)
            sys.stdout.write('%s  %s\n' % (m.mode_guid, m.name))
            log.info('added %s to %s; write the install scripts and run Install-FantasiaX.ps1 as administrator to use it in '
                     'MS Agent (TTSModeID %s)', m.name, p, m.mode_guid)
            why = wavesynth_reader_problem(m.base, cfg.base_dir())
            if why:
                log.warning('%s', why)
        elif a.cmd == 'say':
            r = render(load_config(a.config), a.text, mode=a.mode, out_wav=a.out, events=False, kit_progress=kit_cb)
            log.info('wrote %s (%.2f s at %d Hz)', a.out, len(r.pcm) / float(r.rate), r.rate)
        elif a.cmd == 'install-script':
            inst, uninst, plan = write_scripts(load_config(a.config), out_dir=a.out_dir, target_dir=a.target,
                                               confirm_crash=a.confirm_crash, kit_progress=kit_cb)
            warn = crash_confirmed_warning(a, plan, uninst)
            if warn:
                sys.stderr.write(warn + '\n')
            sys.stdout.write(cli_wording(plan.describe(), a) + '\n')
            log.info('wrote %s and %s; run the install script from an elevated PowerShell (VoiceForge never runs it)', inst, uninst)
    except (VoiceForgeError, KeyError, ValueError, OSError) as e:
        log.error('%s', cli_wording(e, a))
        return 1
    return 0


__all__ = ['CLSID', 'ENGINE_NAME', 'DLL_NAME', 'CONFIG_NAME', 'MODE_NAMESPACE', 'BUILTIN_EFFECTS', 'STOCK_BASES',
           'MODE_FIELDS_HELP', 'BaseVoice', 'FantasiaXMode', 'FantasiaXConfig', 'FantasiaXPlan', 'stock_base',
           'chain_problems', 'normalize_chain', 'chain_latency', 'LIVE_MAX_DIFF_FRACTION', 'live_parity_problem',
           'WAVESYNTH_EFFECT', 'is_wavesynth', 'wavesynth_chain', 'wavesynth_voice', 'wavesynth_reader_problem',
           'mode_guid_for', 'default_mode_name',
           'default_config_path', 'load_config', 'save_config', 'dll_path', 'dll_info', 'render', 'preview',
           'default_target_dir', 'plan_install', 'plan_uninstall', 'write_install_script', 'write_uninstall_script',
           'BASES_DIR', 'protected_roots', 'in_protected_folder', 'base_files', 'crash_findings', 'agent_problem',
           'installed', 'agent_snippet', 'live_effects', 'AGENT_CHARACTER_BASES', 'STARTER_SET', 'starter_config',
           'bundled_config_path', 'write_starter_config', 'write_scripts', 'KITS_DIR', 'needs_kit', 'kit_dir', 'kit_name',
           'kit_path', 'base_kit', 'mode_kit', 'ensure_kit', 'ensure_kits', 'MAX_LIVE_STYLES', 'main']

if __name__ == '__main__':
    sys.exit(main())
