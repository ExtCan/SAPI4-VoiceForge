"""Effects & Fantasia X: effect chains on any voice, A/B previews, MS Agent, and live-effect voices.

The page has two tabs:

1. **Effects & preview**, one column with the chain and its preview, so a change is heard without changing
   tabs; **▶ Preview**, **■ Stop** and **▶ A then B** stay in view in the page's action bar.

   *Effect chain*: the preset gallery (every :data:`voiceforge.fx.PRESETS`, Mac-style novelty voices
   included; hover a preset for its description), the chain itself (add, remove, move up/down, switch an
   entry off) and the parameters of the selected effect. Each parameter becomes a slider, a check box or
   a list from its :class:`voiceforge.fx.ParamSpec` (tooltip = its help, range, unit and default).
   Extreme values mode (View menu, :mod:`voiceforge.limits`) widens the sliders to the parameters'
   extreme ranges, the hard limits of the effect library.

   *Preview and MS Agent*: render a line with any voice (Sam, Mary, Mike and the voices open in this
   session, a TruVoice speaker, a TTS3000 voice), then run the chain over it. The effects run in
   VoiceForge (numpy), in the fxdsp C library (the code inside Fantasia X) or through the real
   FantasiaX.dll, exactly as MS Agent would hear it. A is the dry voice, B the voice with effects.
   **Speak in MS Agent** writes B as an LWV lip-sync file (word and phone timings from the engine) and
   lets an Agent character say it, so the effects work in Agent before Fantasia X is installed;
   **Export LWV** saves the file.
2. **Fantasia X voices**: the modes of FantasiaX.json (base voice + chain + name): add, change,
   remove, validate and save them; write the administrator install and uninstall scripts (never run
   here); the TTSModeID and an MS Agent script for each voice.

The module-level helpers (voice choices, rendering, timelines, labels) are shared with the Sing page and
work without a display.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import shutil
import tempfile
import tkinter as tk
from dataclasses import dataclass, field
from tkinter import ttk
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ... import limits
from ...errors import EngineError, ValidationError, VoiceForgeError
from .. import plots
from ..tooltip import tip, tip_tabs
from ..widgets import (ClipPlayer, FlowRow, ParamSlider, TextPanel, button, check, combo, copy_text, entry,
                       fit_notebook, fmt_num, is_crash_error, page_part, spin, wrap_label)
from .base import Page

log = logging.getLogger('voiceforge.gui.pages.effects')

__all__ = ['EffectsPage', 'HELP_TOPIC', 'fit_notebook_to_tab', 'param_kind', 'format_value', 'entry_summary', 'entry_label',
           'chain_problems', 'chain_label', 'active_chain', 'preset_tooltip', 'events_timeline', 'spoken_timeline',
           'render_timeline', 'fantasiax_lipsync',
           'voice_choices',
           'split_key', 'tv_base_key', 'lh_base_key', 'DryRender', 'render_dry', 'apply_route', 'agent_timeout',
           'agent_characters', 'ROUTES', 'EVENT_PRESETS', 'preview_base', 'render_fantasiax', 'preview_kit', 'apply_route_ex',
           'map_timeline', 'NO_KIT', 'KIT_PROGRESS']

#: manual topic of this page (voiceforge/gui/manual/15-effects-and-fantasia-x.md)
HELP_TOPIC = 'effects-and-fantasia-x'

DEFAULT_TEXT = 'Hello! This is my voice with a few effects. Listen closely.'

#: presets whose effects follow engine events (word / syllable timings: laughs, sobs, bounces, sung notes). The
#: fast route places them on the words of the render; live in MS Agent they run on their own clock
#: (tests/test_gui_effects.py checks this list against voiceforge.fx.PRESETS)
EVENT_PRESETS: Tuple[str, ...] = ('Laughing (1.0)', 'Hysterical (1.0)', 'Crying (1.0)', 'Spring', 'Deranged (1.0)',
                                  'Bell choir', 'Organ chant', 'Funeral singer', 'Victory singer', 'Cello song')

#: where the effects of a preview run: (key, label, tooltip)
ROUTES: Tuple[Tuple[str, str, str], ...] = (
    ('numpy', 'VoiceForge effects (fast)',
     'VoiceForge\'s own effects run on the voice the engine spoke. Fast (well under a second) and on any '
     'computer; for most presets they match the live effects closely. The laughing, crying and deranged styles '
     'match too: they use the voice\'s own syllables, recorded once per voice through FantasiaX.dll (about ten '
     'seconds the first time). The event-driven presets (%s) are different: here they follow the words of this '
     'render, while live in MS Agent they run on their own clock, so what Agent plays differs. For an exact '
     'preview of those, use "Fantasia X DLL (exactly as live)".' % ', '.join(EVENT_PRESETS)),
    ('native', 'fxdsp C library (the live code)',
     'The C effect library that is inside Fantasia X runs on the engine render (64-bit test build). It matches '
     'what MS Agent plays, except the event-driven presets, which follow the word timings of this render here.'),
    ('fantasiax', 'Fantasia X DLL (exactly as live)',
     'The real FantasiaX.dll speaks the line: the original engine runs underneath and the effects run live on '
     'its audio, exactly as MS Agent will hear it after the install. Nothing is installed for this. Takes about '
     'a second; event-driven effects (sing, boing and the 1.0 presets) use their own clocks live, as in Agent. '
     'With a laughing, crying or deranged style Fantasia X waits for the whole line, so it starts 0.1-0.5 s '
     'later.'),
)

#: one-line help shown under the Fantasia X tab
FANTASIAX_INTRO = ('Fantasia X is a SAPI 4 speech engine that runs an original voice underneath and applies an '
                   'effect chain to its sound live, so MS Agent characters can speak with effects. Each Fantasia '
                   'X voice (a "mode") is a base voice, a chain and a name. Wave Synth voices come here from the '
                   'Wave Synth page (Live in MS Agent…). Edit them here, save FantasiaX.json, then write the '
                   'install script and run it once as administrator. Previews never need the install.')

GENDERS = (('(as the base voice)', None), ('neutral', 0), ('female', 1), ('male', 2))

_ARPABET = re.compile(r'^[A-Z]{1,3}[0-2]?$')


# =============================================================================================
# effect and chain helpers (no display needed)
# =============================================================================================
def _fx():
    from ... import fx
    return fx


def param_kind(p: Any) -> str:
    """How a :class:`voiceforge.fx.ParamSpec` is edited: 'bool' (check box), 'choice' (list), 'note' (a
    slider of MIDI numbers with the note name), 'melody' (an editable list of tunes) or 'slider'."""
    if p.key == 'melody' or p.unit == 'name':
        return 'melody'
    if p.is_bool:
        return 'bool'
    if p.is_choice:
        return 'choice'
    if p.unit == 'midi':
        return 'note'
    return 'slider'


def _note_label(v: Any) -> str:
    from ...fx.music import note_label
    from ...fx.spec import note_number
    try:
        return note_label(note_number(v))
    except (ValueError, TypeError):
        return str(v)


def format_value(p: Any, v: Any) -> str:
    """A parameter value for people: '50 cents', 'on', 'A3', '60%'."""
    kind = param_kind(p)
    if kind == 'bool':
        try:
            return 'on' if float(v) >= 0.5 else 'off'
        except (TypeError, ValueError):
            return str(v)
    if kind in ('choice', 'melody'):
        return str(v)
    if kind == 'note':
        return _note_label(v)
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    num = fmt_num(x, p.step if p.step else 1.0)
    if p.unit == '%':
        return num + '%'
    if p.unit in ('', 'ratio'):
        return num + (':1' if p.unit == 'ratio' else '')
    return '%s %s' % (num, p.unit)


def _spec(entry: dict):
    fx = _fx()
    return fx.EFFECTS[fx.effect_name(entry.get('effect', ''))]


def entry_summary(entry: dict, n: int = 3) -> str:
    """The changed parameters of a chain entry, e.g. 'depth 120 cents, rate 7.5 Hz' ('defaults' when none)."""
    try:
        spec = _spec(entry)
    except (ValidationError, KeyError):
        return 'unknown effect'
    parts = []
    for p in spec.params:
        if p.key not in entry:
            continue
        v = entry[p.key]
        try:
            same = (str(v).lower() == str(p.default).lower() if param_kind(p) in ('choice', 'melody')
                    else abs(float(v) - float(p.default if param_kind(p) != 'note' else _fx().spec.note_number(p.default)))
                    < 1e-9)
        except (TypeError, ValueError):
            same = False
        if not same:
            parts.append('%s %s' % (p.label[:1].lower() + p.label[1:], format_value(p, v)))
    if not parts:
        return 'defaults'
    more = len(parts) - n
    return ', '.join(parts[:n]) + (' (+%d more)' % more if more > 0 else '')


def entry_label(i: int, entry: dict) -> str:
    """One line of the chain list: '2. ✓ Vibrato: depth 120 cents, rate 7.5 Hz'."""
    try:
        name = _spec(entry).label
    except (ValidationError, KeyError):
        name = str(entry.get('effect', '?'))
    on = entry.get('enabled', True) is not False
    return '%d. %s %s: %s' % (i + 1, '✓' if on else '✗ off', name, entry_summary(entry))


def active_chain(chain: Sequence[dict]) -> List[dict]:
    """The entries that are switched on (copies)."""
    return [copy.deepcopy(e) for e in chain if e.get('enabled', True) is not False]


def chain_problems(chain: Sequence[dict], extreme: bool = False) -> List[str]:
    """Every problem of a chain for :func:`voiceforge.fx.validate_chain` ([] = fine)."""
    try:
        _fx().validate_chain(list(chain), extreme=extreme)
    except ValidationError as e:
        return list(e.problems or [str(e)])
    return []


def chain_label(chain: Sequence[dict], preset: Optional[str] = None) -> str:
    """A short name for a chain: the preset's name, else the effect labels ('Vibrato, Echo')."""
    if preset:
        return preset
    from ...fantasiax import is_wavesynth
    if is_wavesynth(list(chain or [])):
        return 'Wave Synth voice'
    names = []
    for e in active_chain(chain):
        try:
            names.append(_spec(e).label)
        except (ValidationError, KeyError):
            names.append(str(e.get('effect', '?')))
    return ', '.join(names) or 'No effect'


def preset_tooltip(name: str) -> str:
    """Tooltip of a preset tile: description, the effects in order, what engine events help."""
    fx = _fx()
    p = fx.preset(name)
    labels = []
    for e in p['chain']:
        try:
            labels.append(_spec(e).label)
        except (ValidationError, KeyError):
            labels.append(str(e.get('effect')))
    text = '%s\nEffects: %s.' % (p['description'], ' → '.join(labels))
    if p.get('events'):
        text += '\nBest with engine timings: %s.' % p['events']
    return text + '\nClick to load it into the chain (it replaces the current chain).'


def latency_text(chain: Sequence[dict]) -> str:
    """'Live latency in Fantasia X: 71 ms at 22 kHz (MS voices), 71 ms at 11 kHz (TruVoice) ...'."""
    act = active_chain(chain)
    if not act:
        return 'No effect switched on: Fantasia X would pass the voice through unchanged.'
    fx = _fx()
    try:
        a = fx.latency(act, 22050) * 1000.0 / 22050
        b = fx.latency(act, 11025) * 1000.0 / 11025
    except (ValidationError, VoiceForgeError, ValueError):
        return ''
    if a < 0.5 and b < 0.5:
        return 'Live in Fantasia X this chain adds no delay.'
    return ('Live in Fantasia X this chain looks %.0f ms ahead (Microsoft voices, 22 kHz) or %.0f ms (TruVoice, '
            '11 kHz). Fantasia X compensates for it, so the mouth stays in sync.' % (a, b))


def describe_chain_text(chain: Sequence[dict]) -> str:
    try:
        return '\n'.join(_fx().describe_chain(active_chain(chain), 22050))
    except (ValidationError, VoiceForgeError, ValueError) as e:
        return str(e)


# =============================================================================================
# timelines for LWV lip-sync files
# =============================================================================================
def events_timeline(events: Optional[Sequence[dict]], frames: int, sr: int) -> Optional[dict]:
    """An LWV timeline ``{'phones': [...], 'words': [...]}`` (positions in samples) from effect events
    (:func:`voiceforge.fx.events_from_render`: dicts with ``type`` 'word'/'phone', ``pos`` and ``text``).
    Phone names in ARPAbet ('AA1', the Microsoft engine) are passed as ``phone``, others (TruVoice gives
    IPA) as ``ipa``. None when there are no word or phone events."""
    if not events:
        return None
    frames = int(frames)
    phones = sorted((e for e in events if e.get('type') == 'phone'), key=lambda e: int(e.get('pos', 0)))
    words = sorted((e for e in events if e.get('type') == 'word'), key=lambda e: int(e.get('pos', 0)))
    if not phones and not words:
        return None
    out: Dict[str, list] = {'phones': [], 'words': []}
    for i, e in enumerate(phones):
        start = max(0, min(frames, int(e.get('pos', 0))))
        end = int(phones[i + 1].get('pos', frames)) if i + 1 < len(phones) else frames
        end = max(start, min(frames, end))
        text = str(e.get('text') or '')
        d: Dict[str, Any] = {'start': start, 'end': end}
        if not text or text in ('_', 'SIL', 'sil', 'pau'):
            d['ipa'] = '_'
        elif _ARPABET.match(text):
            d['phone'] = text
        else:
            d['ipa'] = text
        out['phones'].append(d)
    for i, e in enumerate(words):
        start = max(0, min(frames, int(e.get('pos', 0))))
        end = int(words[i + 1].get('pos', frames)) if i + 1 < len(words) else frames
        out['words'].append({'text': str(e.get('text') or ''), 'start': start, 'end': max(start, min(frames, end))})
    return out


def spoken_timeline(spoken: Any) -> Optional[dict]:
    """An LWV timeline from an engine recording with its sounds placed on the audio
    (:class:`voiceforge.perform.source.Spoken`, :func:`voiceforge.perform.source.truvoice_spoken`): every
    sound, with the pauses as ``'_'`` (the mouth closes in them), and the words, each ending where its
    next pause or the next word starts. None when there are no sounds."""
    phones = list(getattr(spoken, 'phones', None) or [])
    if not phones:
        return None
    n = len(spoken.pcm)
    out: Dict[str, list] = {'phones': [], 'words': []}
    for name, a, b, pause in phones:
        out['phones'].append({'start': int(a), 'end': int(b), 'ipa': '_' if (pause or not name) else name})
    pauses = [int(a) for name, a, _b, pause in phones if pause or not name]
    words = sorted(spoken.words or [], key=lambda w: int(w[2]))
    for i, (text, _off, a) in enumerate(words):
        a = int(a)
        nxt = int(words[i + 1][2]) if i + 1 < len(words) else n
        end = min([p for p in pauses if a < p < nxt] + [nxt])
        out['words'].append({'text': str(text), 'start': a, 'end': max(a, min(n, end))})
    return out


def agent_timeout(seconds: float) -> float:
    """agentspeak stops speech at its timeout: give long renders enough time (at least 60 s)."""
    return max(60.0, float(seconds) + 30.0)


def agent_characters() -> List[str]:
    """Names of the installed MS Agent characters ([] without MS Agent)."""
    try:
        from ...agent import msagent
        return [c['name'] for c in msagent.characters()]
    except Exception as e:                               # noqa: BLE001 - MS Agent is optional
        log.debug('no MS Agent characters: %s', e)
        return []


def agent_available() -> Tuple[bool, str]:
    """(ok, why) for the "Speak in MS Agent" buttons; cheap (starts nothing)."""
    try:
        from ...agent import msagent
    except Exception as e:                               # noqa: BLE001
        return False, 'the MS Agent driver cannot be loaded: %s' % e
    if os.name != 'nt':
        return False, 'MS Agent runs on Windows only'
    if not msagent.server_path():
        return False, 'Microsoft Agent 2.0 is not installed (AgentSvr.exe is not registered)'
    if not msagent.exe_path(build=False):
        return True, 'the helper tools/agentspeak/agentspeak.exe is built on first use (needs MSVC)'
    return True, ''


def FX_installed() -> Optional[dict]:
    """:func:`voiceforge.fantasiax.installed` (read-only registry check): None when Fantasia X is not installed."""
    from ... import fantasiax
    return fantasiax.installed()


def agent_mode_failure(mode_name: str, error: Optional[str], installed: Optional[dict]) -> str:
    """The message when MS Agent cannot speak with a Fantasia X voice: name the likely cause (round-3 review:
    the hint asked about the installed FantasiaX.json although nothing was installed)."""
    if installed is None:
        return ('Fantasia X is not installed on this computer, so MS Agent cannot speak with %s yet. Previews work '
                'without it. To use the voice in MS Agent, press "Save FantasiaX.json", then "Write install '
                'scripts…" and run Install-FantasiaX.ps1 once as administrator.' % mode_name)
    return ('MS Agent could not speak with %s: %s. Fantasia X is installed (%s), but this voice may be missing from '
            'its FantasiaX.json: press "Save FantasiaX.json", write the install scripts again and run the install '
            'once more.' % (mode_name, error or 'unknown error', installed.get('config') or installed.get('dll')))


def default_character(names: Sequence[str]) -> str:
    for want in ('Merlin', 'Genie', 'Peedy', 'Robby'):
        if want in names:
            return want
    return names[0] if names else 'Merlin'


# =============================================================================================
# voices (Microsoft voices of the session, TruVoice speakers, TTS3000 voices)
# =============================================================================================
def tv_base_key(name: str) -> Optional[str]:
    """Fantasia X stock base of a TruVoice mode: 'Adult Male #3' -> 'truvoice_m3'."""
    m = re.search(r'(male|female)\s*#\s*(\d+)', str(name), re.IGNORECASE)
    if not m:
        return None
    return 'truvoice_%s%d' % ('f' if m.group(1).lower() == 'female' else 'm', int(m.group(2)))


def lh_base_key(voice_id: str) -> Optional[str]:
    """Fantasia X stock base of a TTS3000 voice: 'eng/male' -> 'lh_eng_m'."""
    m = re.match(r'^([a-z]{3})/(male|female)$', str(voice_id).strip().lower())
    if not m:
        return None
    return 'lh_%s_%s' % (m.group(1), m.group(2)[0])


def voice_choices(session: Any, tv_voices: Sequence[dict] = (), lh_voices: Sequence[dict] = ()) -> List[Tuple[str, str]]:
    """[(label, key)] of every voice a preview can use. Keys: 'ms:<session ref>' (stock 'ms:stock:sam' or an
    open voice), 'truvoice:<mode>' and 'tts3000:<lang/gender>'."""
    out: List[Tuple[str, str]] = []
    if session is not None:
        out += [(label, 'ms:' + ref) for label, ref in session.choices(stock_refs=True)]
    out += [('TruVoice: %s' % (v.get('label') or v['id']), 'truvoice:' + str(v['id'])) for v in tv_voices]
    out += [('TTS3000: %s' % (v.get('label') or v['id']), 'tts3000:' + str(v['id'])) for v in lh_voices]
    return out


def split_key(key: str) -> Tuple[str, str]:
    """('ms' | 'truvoice' | 'tts3000', value) of a voice key from :func:`voice_choices`."""
    kind, _, value = str(key).partition(':')
    if kind not in ('ms', 'truvoice', 'tts3000') or not value:
        raise ValueError('not a voice key: %r' % key)
    return kind, value


def stock_key_of(session: Any, ref: str) -> Optional[str]:
    """'sam' / 'mary' / 'mike' when a session ref is an unchanged stock voice, else None."""
    if ref.startswith('stock:'):
        return ref.split(':', 1)[1].lower()
    try:
        e = session.get(ref)
    except Exception:                                   # noqa: BLE001 - closed meanwhile
        return None
    if getattr(e, 'is_stock', False) and str(e.origin).startswith('stock:'):
        return str(e.origin).split(':', 1)[1].lower()
    return None


_VOICE_LISTS: Dict[str, Any] = {}


def load_voice_lists(refresh: bool = False) -> Dict[str, Any]:
    """TruVoice and TTS3000 voices (from the character backends) plus the MS Agent characters. Slow-ish
    (backends load on first use): call it in a worker. The result is kept for the next page (``refresh``
    asks again)."""
    if _VOICE_LISTS and not refresh:
        return copy.deepcopy(_VOICE_LISTS)
    out = _query_voice_lists()
    _VOICE_LISTS.clear()
    _VOICE_LISTS.update(copy.deepcopy(out))
    return out


def _query_voice_lists() -> Dict[str, Any]:
    out: Dict[str, Any] = {'truvoice': [], 'tts3000': [], 'why': {}, 'characters': agent_characters()}
    try:
        from ... import character as C
        bks = C.backends()
    except Exception as e:                               # noqa: BLE001
        out['why'] = {'truvoice': str(e), 'tts3000': str(e)}
        return out
    for name in ('truvoice', 'tts3000'):
        b = bks.get(name)
        if b is None:
            out['why'][name] = 'not available'
            continue
        try:
            av = b.available()
            if not av.get('ok'):
                out['why'][name] = av.get('why') or 'not available'
                continue
            out[name] = [{'id': v['id'], 'label': v.get('label') or v['id']} for v in b.voices()]
        except Exception as e:                           # noqa: BLE001 - an engine missing is normal
            out['why'][name] = str(e)
    return out


@dataclass
class DryRender:
    """The voice without effects: ``pcm``, ``rate``, effect ``events`` (word/phone timings of the engine,
    [] when unknown), the LWV ``timeline`` (None = the mouth follows loudness), ``route`` (how it was
    made) and ``notes``."""
    pcm: np.ndarray
    rate: int
    events: List[dict] = field(default_factory=list)
    timeline: Optional[dict] = None
    route: str = ''
    notes: List[str] = field(default_factory=list)

    @property
    def seconds(self) -> float:
        return len(self.pcm) / float(self.rate or 1)


def render_timeline(kind: str, r: Any, text: str, evs: Optional[Sequence[dict]] = None) -> Optional[dict]:
    """The LWV timeline of an engine render made with events (a ``RenderResult``): the engine's phones and
    words on its audio. ``kind`` 'ms' or 'truvoice' (TTS3000 renders carry no timings: None). For the dry
    line, and for Fantasia X's own render of B, whose events Fantasia X moves with the words, so a line an
    emotion style made longer keeps its lip-sync (round 4, item 9). ``evs``: the render's effect events
    when already known."""
    if kind not in ('ms', 'truvoice'):
        return None
    if evs is None:
        try:
            evs = list(_fx().events_from_render(r))
        except Exception as e:                           # noqa: BLE001 - timings are optional
            log.debug('events_from_render failed: %s', e)
            evs = []
    tl = None
    try:
        if kind == 'ms':
            from ...agent import lwv
            tl = lwv.timeline_from_render(r)
        else:
            # the sounds go on the audio (TruVoice's events lead it by its leading silence) and the pauses are
            # kept, so the mouth closes in them
            from ...perform import source
            tl = spoken_timeline(source.truvoice_spoken(r, text))
    except Exception as e:                               # noqa: BLE001 - timings are optional
        log.debug('the %s timeline of the render failed: %s', kind, e)
    if tl is None:
        tl = events_timeline(evs, len(r.pcm), r.rate)
    return tl


def render_dry(kind: str, value: str, source: Any, text: str) -> DryRender:
    """Speak ``text`` with a voice and no effects. ``source``: for 'ms' the voice object or .vce path
    (``session.voice_for(ref)``), otherwise ignored. Runs the original engines (call it in a worker)."""
    fx = _fx()
    notes: List[str] = []
    if kind == 'ms':
        from ...engines import sapi4
        if sapi4.available():
            try:
                r = sapi4.render_voice_file(source, text, events=True, dump_segments=True)
                evs: List[dict] = []
                try:
                    evs = list(fx.events_from_render(r))
                except Exception as e:                   # noqa: BLE001 - timings are optional
                    notes.append('no word timings: %s' % e)
                tl = render_timeline('ms', r, text, evs)
                return DryRender(np.asarray(r.pcm, np.int16), int(r.rate), evs, tl,
                                 'the original Microsoft engine (exact, with word and phone timings)', notes)
            except EngineError as e:
                notes.append('the engine could not render it (%s); the offline python path was used'
                             % (str(e).splitlines()[0] if str(e) else e))
        from ...ms.pipeline import synthesize
        res = synthesize(source, text, engine='python')
        notes += list(res.notes or [])
        return DryRender(np.asarray(res.pcm, np.int16), int(res.rate), [], None,
                         'the offline python path (no engine timings: event effects use their own clocks and an '
                         'LWV mouth follows the loudness)', notes)
    if kind == 'truvoice':
        from ...tv import render as tvr
        r = tvr.render_result(text, mode=value, events=True)
        evs = []
        try:
            evs = list(fx.events_from_render(r))
        except Exception as e:                           # noqa: BLE001
            notes.append('no word timings: %s' % e)
        # The effects keep the engine's own event times (as Fantasia X gets them live); the lip-sync
        # timeline puts the sounds on the audio (render_timeline)
        tl = render_timeline('truvoice', r, text, evs)
        return DryRender(np.asarray(r.pcm, np.int16), int(r.rate), evs, tl,
                         'L&H TruVoice %s (with word and phone timings)' % value, notes)
    if kind == 'tts3000':
        from ... import character as C
        cv = C.CharacterVoice('Effects preview', 'tts3000', value)
        pcm, sr = C.preview(cv, text)
        return DryRender(np.asarray(pcm, np.int16), int(sr), [], None,
                         'L&H TTS3000 %s (no word timings: event effects use their own clocks and an LWV mouth '
                         'follows the loudness)' % value, notes)
    raise ValueError('unknown voice kind %r' % kind)


def apply_route(route: str, dry: DryRender, chain: Sequence[dict], seed: int = 1) -> np.ndarray:
    """Run ``chain`` over ``dry`` with VoiceForge's effects ('numpy') or the fxdsp C library ('native')."""
    act = active_chain(chain)
    if not act:
        return np.asarray(dry.pcm, np.int16).copy()
    if route == 'native':
        from ...fx import native
        if not native.available():
            raise EngineError('the fxdsp C library (tools/fantasiax/fxdsp/fxdsp64.dll) is not built; choose '
                              '"VoiceForge effects" or build it (needs MSVC)')
        return np.asarray(native.apply(dry.pcm, dry.rate, act, events=dry.events or None, seed=seed), np.int16)
    return np.asarray(_fx().apply(dry.pcm, dry.rate, act, events=dry.events or None, seed=seed), np.int16)


def apply_route_ex(route: str, dry: DryRender, chain: Sequence[dict], seed: int = 1,
                   kit: Optional[str] = None) -> Tuple[np.ndarray, Any]:
    """:func:`apply_route` that also returns the position map of B (dry sample -> B sample) when an
    emotion style makes the line longer, else None. ``kit``: the voice's syllable kit for the styles
    (:func:`preview_kit`)."""
    act = active_chain(chain)
    fx = _fx()
    if not act or not fx.changes_length(act):
        return apply_route(route, dry, act, seed), None
    if route == 'native':
        from ...fx import native
        if not native.available():
            raise EngineError('the fxdsp C library (tools/fantasiax/fxdsp/fxdsp64.dll) is not built; choose '
                              '"VoiceForge effects" or build it (needs MSVC)')
        y, pm = native.apply_ex(np.asarray(dry.pcm, np.int16), dry.rate, act, dry.events or None, seed=seed, kit=kit)
        return np.asarray(y, np.int16), pm
    y, pm = fx.apply_ex(np.asarray(dry.pcm, np.float64) / 32768.0, dry.rate, act, dry.events or None, seed=seed, kit=kit)
    return np.asarray(fx.to_int16(y), np.int16), pm


def fantasiax_lipsync(kind: str, dry: DryRender, r: Any, chain: Sequence[dict], seed: int, kit: Optional[str],
                      text: str) -> Tuple[Any, Optional[dict]]:
    """The lip-sync of Fantasia X's own render ``r`` of B when an emotion style made the line longer (round 4,
    item 9: its LWV used the loudness mouth). Returns ``(position map, None)`` when the style's map, worked out
    again on a fast route (a fraction of a second), puts every engine event where Fantasia X put it: the dry
    line's phones are then moved through it, as on the fast routes. Otherwise ``(None, B's own timeline)``
    from the events Fantasia X moved; TruVoice's events lead its sound, so where a laugh falls between an
    event and its sound that one is off. Runs the effects: call it in a worker."""
    try:
        from ...fx import native
        y, pm = apply_route_ex('native' if native.available() else 'numpy', dry, chain, seed, kit=kit)
        if pm is not None and len(y) == len(r.pcm) and int(r.rate) == int(dry.rate):
            want = [int(pm.map_pos(int(e['pos']))) for e in dry.events if e.get('pos') is not None]
            got = [int(e['pos']) for e in _fx().events_from_render(r) if e.get('pos') is not None]
            if want and len(want) == len(got) and all(abs(a - b) <= 2 for a, b in zip(want, got)):
                return pm, None
            log.debug('the style map does not match Fantasia X (%d and %d events)', len(want), len(got))
    except Exception as e:                               # noqa: BLE001 - the lip-sync is optional
        log.debug('no style map for the Fantasia X render: %s', e)
    return None, render_timeline(kind, r, text)


def _stage_ms_voice(voice: Any) -> Tuple[Any, str]:
    """Save an MS voice next to a private copy of msttssyn.dll (that copy speaks the voices of its own
    folder) for a Fantasia X preview; returns (BaseVoice, folder to delete afterwards)."""
    from ... import fantasiax as FX
    from ... import paths
    dll = paths.extracted_msttssyn_dll() or paths.msttssyn_dll()
    if not dll:
        raise EngineError('no msttssyn.dll to run this voice under Fantasia X (the Microsoft engine is neither '
                          'installed nor in the unpacked pack)')
    root = paths.ansi_scratch_root('fantasiax-preview')
    if not root:
        raise EngineError('no folder with a plain (ANSI) path for the preview; set VOICEFORGE_WORK to one')
    d = tempfile.mkdtemp(prefix='fxv', dir=root)
    try:
        if isinstance(voice, (str, os.PathLike)):
            from ...ms.pipeline import resolve_voice
            voice, _ = resolve_voice(voice)
        kept = {a: getattr(voice, a) for a in ('source_path', 'removed_paths') if hasattr(voice, a)}
        try:
            voice.save(os.path.join(d, 'voice.vce'), cfg_path=True)
        finally:
            for a, v in kept.items():
                setattr(voice, a, v)
        shutil.copyfile(dll, os.path.join(d, 'msttssyn.dll'))
        return FX.BaseVoice('msttssyn', voice.guid, dll=os.path.join(d, 'msttssyn.dll')), d
    except BaseException:
        shutil.rmtree(d, ignore_errors=True)
        raise


def preview_base(kind: str, value: str, source: Any, stock: Optional[str]) -> Tuple[Any, Optional[str]]:
    """The Fantasia X base voice of a previewed voice: (BaseVoice, folder to delete afterwards or None).
    A Microsoft voice of your own is staged next to a private msttssyn.dll (:func:`_stage_ms_voice`)."""
    from ... import fantasiax as FX
    if kind == 'ms':
        if not stock:
            return _stage_ms_voice(source)
        k: Optional[str] = stock
    elif kind == 'truvoice':
        k = tv_base_key(value)
        if not k:
            raise EngineError('TruVoice mode %r has no Fantasia X base' % value)
    else:
        k = lh_base_key(value)
        if not k:
            raise EngineError('TTS3000 voice %r has no Fantasia X base' % value)
    base = FX.stock_base(k)
    return FX.BaseVoice(base['kind'], base['mode_guid'], clsid=base.get('clsid')), None


def render_fantasiax(kind: str, value: str, source: Any, stock: Optional[str], text: str, chain: Sequence[dict],
                     seed: int = 1, progress: Optional[Callable[[int, int], None]] = None):
    """Speak ``text`` through the real FantasiaX.dll with a temporary mode (base voice + ``chain``);
    returns the :class:`voiceforge.engines.sapi4.RenderResult`. Nothing is installed. An emotion style
    renders the voice's syllable kit first when it has none (once per voice, ``progress(done, total)``)."""
    from ... import fantasiax as FX
    bv, staged = preview_base(kind, value, source, stock)
    try:
        name = 'VoiceForge preview (Fantasia X)'
        mode = FX.FantasiaXMode(mode_guid=FX.mode_guid_for(bv.mode_guid, name), name=name, base=bv,
                                chain=active_chain(chain), seed=int(seed) & 0xFFFFFFFF)
        return FX.render(mode, text, events=True, kit_progress=progress)
    finally:
        if staged:
            shutil.rmtree(staged, ignore_errors=True)


#: what the emotion styles do without the voice's syllable kit
NO_KIT = 'the laughs and sobs use the line\'s own vowels, so they sound different from Fantasia X'
#: progress line while a voice's syllable kit is rendered (done, total)
KIT_PROGRESS = 'recording the voice\'s syllables for the laughs and sobs (once per voice): %d of %d'


def preview_kit(kind: str, value: str, source: Any, stock: Optional[str],
                progress: Optional[Callable[[int, int], None]] = None) -> Tuple[Optional[str], str]:
    """The syllable kit of a previewed voice, so the emotion styles of the fast and C routes sound as
    Fantasia X plays them: the kit VoiceForge rendered for the voice, else rendered now through
    FantasiaX.dll (once per voice, about ten seconds; ``progress(done, total)``). Returns (path, '');
    (None, why) when the voice has no Fantasia X base or FantasiaX.dll is not built (it is not built for
    this). Runs the engines: call it in a worker."""
    from ... import fantasiax as FX
    try:
        bv, staged = preview_base(kind, value, source, stock)
    except (VoiceForgeError, OSError) as e:
        return None, 'no syllable kit for this voice (%s): %s.' % (e, NO_KIT)
    try:
        kit = FX.base_kit(bv)
        if kit:
            return kit, ''
        if not FX.dll_path(build=False):
            return None, ('the voice\'s syllables are recorded through FantasiaX.dll, which is not built yet: %s. '
                          'Preview once with "Fantasia X DLL" to build it.' % NO_KIT)
        return FX.ensure_kit(bv, progress=progress), ''
    except (VoiceForgeError, OSError) as e:
        return None, 'no syllable kit (%s): %s.' % (e, NO_KIT)
    finally:
        if staged:
            shutil.rmtree(staged, ignore_errors=True)


def map_timeline(timeline: dict, posmap: Any, frames: int) -> dict:
    """An LWV timeline (positions in samples of the dry line) moved through the position map of an
    emotion style, as Fantasia X moves the mouth events live: each phone and word starts where its
    sound landed in the longer line, and inserted laughs and sobs keep the mouth of the phone before
    them."""
    out = dict(timeline)
    frames = int(frames)
    for k in ('phones', 'words'):
        items = []
        for d in timeline.get(k) or []:
            e = dict(d)
            e['start'] = max(0, min(frames, int(posmap.map_pos(int(d['start'])))))
            if 'end' in d:          # the Microsoft engine's words have a start only (lwv.timeline_from_render)
                e['end'] = max(e['start'], min(frames, int(posmap.map_pos(int(d['end'])))))
            items.append(e)
        out[k] = items
    return out


def fit_notebook_to_tab(nb: ttk.Notebook) -> Callable[[], None]:
    """Make ``nb`` as tall as its *selected* tab (a ttk.Notebook asks for the height of its tallest tab, so a
    short tab would leave a long empty area to scroll through); the shown tab's content can grow. Returns
    the fit function. Now :func:`voiceforge.gui.widgets.fit_notebook`, which needs no polling."""
    return fit_notebook(nb)


def _same_guid(a: Any, b: Any) -> bool:
    return str(a).upper().strip('{}') == str(b).upper().strip('{}')


def strip_tags(text: str) -> str:
    try:
        from ...ms.pipeline import strip_tags as st
        return ' '.join(st(text).split())
    except Exception:                                    # noqa: BLE001
        return ' '.join(re.sub(r'\\[^\\]*\\', ' ', text).split())


# =============================================================================================
# the page
# =============================================================================================
class _Control:
    """One parameter control of the selected effect: ``get()`` / ``set(v)``."""

    def __init__(self, p: Any, kind: str, get: Callable[[], Any], set_: Callable[[Any], None], widget: tk.Misc,
                 slider: Optional[ParamSlider] = None):
        self.p, self.kind, self.get, self.set, self.widget, self.slider = p, kind, get, set_, widget, slider


class EffectsPage(Page):
    key = 'effects'
    title = 'Effects & Fantasia X'
    subtitle = ('Put effects on any voice and hear them, let an MS Agent character speak with them, and make '
                'live-effect voices for MS Agent with Fantasia X.')
    help_topic = HELP_TOPIC
    nav_tip = ('Effects: vibrato, autotune, chorus, robot, laughing, singing and more on Sam, Mary, Mike, '
               'TruVoice and TTS3000; A/B previews; MS Agent lip-sync files; Fantasia X live-effect voices.')

    # ------------------------------------------------------------------ construction
    def build(self, body: ttk.Frame) -> None:
        self.chain: List[dict] = []
        self.sel: Optional[int] = None
        self.preset_name: Optional[str] = None
        self.controls: Dict[str, _Control] = {}
        self.voice_lists: Dict[str, Any] = {'truvoice': [], 'tts3000': [], 'why': {}, 'characters': []}
        self._voice_items: List[Tuple[str, str]] = []
        self.dry: Optional[DryRender] = None
        self.wet: Optional[np.ndarray] = None
        self.wet_rate = 22050
        self.wet_key: Optional[str] = None
        self.wet_map: Any = None                        # position map of B when an emotion style made it longer
        self.wet_timeline: Optional[dict] = None        # B's own lip-sync timeline (the Fantasia X route)
        self.wet_info: List[str] = []
        self._b_stale = False                           # B shown greyed out: the settings changed since
        self._dry_cache: Dict[str, DryRender] = {}
        self.cfg = None
        self.cfg_dirty = False
        self.mode_sel: Optional[str] = None
        self._base_items: List[Tuple[str, Any]] = []
        self.plan_text = ''
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        nb = ttk.Notebook(body)
        nb.grid(row=0, column=0, sticky='nsew')
        self.notebook = nb
        # the chain and its preview share the first tab (round 4), so a change is one click away from being heard
        main = ttk.Frame(nb, padding=8)
        nb.add(main, text='1  Effects & preview')
        main.columnconfigure(0, weight=1)
        self.tab_chain = self.tab_preview = main
        self._build_chain_part(page_part(main, 0, 'Effect chain', 'Choose a preset or build your own chain of effects '
                                         'and set each effect\'s parameters.', first=True))
        self._build_preview_part(page_part(main, 1, 'Preview and MS Agent', 'Hear the chain on any voice (A = dry, B = '
                                           'with effects), let an MS Agent character speak it, or save it as an LWV '
                                           'lip-sync file. ▶ Preview stays in view at the bottom of the page.'))
        self._build_modes_tab(nb)
        tip_tabs(nb, {main: 'Step 1: build a chain of effects (or load a preset) and hear it on any voice (A = dry, B = '
                            'with effects); let an MS Agent character speak it or save it as an LWV lip-sync file.',
                      self.tab_modes: 'Step 2: Fantasia X voices: live effects inside MS Agent. Edit the voices, '
                                      'save FantasiaX.json and write the install script.'},
                 general='The two steps of the Effects page.')
        self.fit_tabs = fit_notebook_to_tab(nb)
        # the preview buttons under the page belong to tab 1; the Fantasia X voices tab has its own
        nb.bind('<<NotebookTabChanged>>', lambda e: self.show_action_bar(str(nb.select()) != str(self.tab_modes)),
                add='+')
        self._chain_changed(edited=False)
        self._load_voices()
        self._load_config()

    # ================================================================== tab 1, upper part: the chain
    def _build_chain_part(self, f: ttk.Frame) -> None:
        fx = _fx()
        ttk.Label(f, text='Presets', style='Section.TLabel').grid(row=0, column=0, sticky='w')
        wrap_label(ttk.Label(f, text='Ready-made chains, including old-Macintosh-style novelty voices. Hover a preset '
                                     'to read what it does; click it to load its chain, then change anything.',
                             style='Small.TLabel', justify='left')).grid(row=1, column=0, sticky='ew', pady=(0, 4))
        self.preset_row = FlowRow(f, gap=4)
        self.preset_row.grid(row=2, column=0, sticky='ew')
        self.preset_buttons: Dict[str, ttk.Button] = {}
        for name in fx.preset_names():
            b = button(self.preset_row, name, lambda n=name: self.load_preset(n), preset_tooltip(name),
                       style='Small.TButton')
            self.preset_row.add(b)
            self.preset_buttons[name] = b
        ttk.Label(f, text='Chain (the effects run from top to bottom)', style='Section.TLabel').grid(
            row=3, column=0, sticky='w', pady=(12, 2))
        mid = ttk.Frame(f)
        mid.grid(row=4, column=0, sticky='ew')
        mid.columnconfigure(0, weight=1)
        self.chain_list = tk.Listbox(mid, height=7, width=36, activestyle='none', exportselection=False,
                                     relief='flat', borderwidth=0, highlightthickness=1, font='VFBody')
        self.chain_list.grid(row=0, column=0, sticky='nsew')
        tip(self.chain_list, 'The effect chain, in order: the voice goes through the first effect, then the next. '
                             'Click an effect to edit its parameters below. ✗ off = switched off (kept but '
                             'skipped). Pitch effects work best first; whisper before a pitch effect leaves it '
                             'nothing to change.')
        self.chain_list.bind('<<ListboxSelect>>', self._list_selected)
        self.chain_list.bind('<Delete>', lambda e: self.remove_selected())
        side = ttk.Frame(mid)
        side.grid(row=0, column=1, sticky='n', padx=(6, 0))
        self.up_btn = button(side, '▲ Up', lambda: self.move(-1), 'Move the selected effect one place earlier in '
                             'the chain.', width=9)
        self.up_btn.pack(fill='x', pady=1)
        self.down_btn = button(side, '▼ Down', lambda: self.move(1), 'Move the selected effect one place later in '
                               'the chain.', width=9)
        self.down_btn.pack(fill='x', pady=1)
        self.toggle_btn = button(side, 'On / off', self.toggle_selected, 'Switch the selected effect off (it stays in '
                                 'the chain but is skipped) or on again: a quick way to hear what it adds.', width=9)
        self.toggle_btn.pack(fill='x', pady=1)
        self.remove_btn = button(side, 'Remove', self.remove_selected, 'Remove the selected effect from the chain '
                                 '(Delete key).', width=9)
        self.remove_btn.pack(fill='x', pady=1)
        self.clear_btn = button(side, 'Clear', self.clear_chain, 'Remove every effect: start an empty chain.', width=9)
        self.clear_btn.pack(fill='x', pady=1)
        add = FlowRow(f, gap=6)
        add.grid(row=5, column=0, sticky='ew', pady=(6, 0))
        add.add(ttk.Label(add, text='Add effect'))
        self._effect_items = [('%s (%s)' % (s.label, s.category), s.name) for s in fx.EFFECTS.values()]
        self.add_var = tk.StringVar(value=self._effect_items[0][0])
        self.add_box = add.add(combo(add, self.add_var, [x[0] for x in self._effect_items], self._add_tip, width=26))
        self.add_btn = add.add(button(add, '+ Add', self.add_effect, 'Add the chosen effect after the selected one '
                                      '(or at the end), with its default settings.', style='Accent.TButton'))
        add.add(button(add, 'Open chain…', self.open_chain, 'Load a chain saved as JSON (also the chain of a mode '
                       'copied from FantasiaX.json).'), gap=18)
        add.add(button(add, 'Save chain…', self.save_chain, 'Save the chain as JSON, with every parameter written out '
                       'and melodies baked in: the format Fantasia X and the C library read.'))
        add.add(button(add, 'Copy JSON', self.copy_chain, 'Copy the chain as JSON to the clipboard.'))
        sep = ttk.Separator(f, orient='horizontal')
        sep.grid(row=6, column=0, sticky='ew', pady=(10, 6))
        self.effect_head = ttk.Label(f, text='', style='Section.TLabel')
        self.effect_head.grid(row=7, column=0, sticky='w')
        self.effect_help = wrap_label(ttk.Label(f, text='', style='Sub.TLabel', justify='left'), margin=12)
        self.effect_help.grid(row=8, column=0, sticky='ew')
        self.params_frame = ttk.Frame(f)
        self.params_frame.grid(row=9, column=0, sticky='ew', pady=(4, 0))
        self.params_frame.columnconfigure(0, weight=1)
        self.problems_label = wrap_label(ttk.Label(f, text='', style='Err.TLabel', justify='left'), margin=12)
        self.problems_label.grid(row=10, column=0, sticky='ew', pady=(8, 0))
        self.latency_label = wrap_label(ttk.Label(f, text='', style='Small.TLabel', justify='left'), margin=12)
        self.latency_label.grid(row=11, column=0, sticky='ew', pady=(4, 0))
        tip(self.latency_label, lambda: 'Processing stages of the chain:\n' + describe_chain_text(self.chain))

    def _add_tip(self) -> str:
        name = self._add_name()
        try:
            spec = _fx().EFFECTS[name]
        except KeyError:
            return 'Choose an effect to add.'
        text = 'Effect to add: %s. %s' % (spec.label, spec.help)
        if spec.events:
            text += '\nUses %s.' % spec.events
        return text

    def _add_name(self) -> str:
        label = self.add_var.get()
        return next((n for l, n in self._effect_items if l == label), self._effect_items[0][1])

    # ------------------------------------------------------------------ chain edits
    def set_chain(self, chain: Sequence[dict], preset: Optional[str] = None, select: Optional[int] = 0) -> None:
        """Replace the chain (copies of the entries; missing parameters get their defaults)."""
        fx = _fx()
        new = []
        for e in chain:
            e = copy.deepcopy(dict(e))
            if isinstance(e.get('params'), dict):                # {'effect': .., 'params': {..}} -> flat
                e = dict(e.pop('params'), **e)
            try:
                name = fx.effect_name(e.get('effect', ''))
                full = dict(fx.EFFECTS[name].defaults(), **{k: v for k, v in e.items() if k not in ('notes', 'bpm')})
                full['effect'] = name
                new.append(full)
            except ValidationError:
                new.append(e)
        self.chain = new
        self.preset_name = preset
        self.sel = None if not new or select is None else max(0, min(select, len(new) - 1))
        self._chain_changed(edited=False)

    def load_preset(self, name: str) -> None:
        fx = _fx()
        self.set_chain(fx.preset_chain(name), preset=name, select=0)
        self.app.set_status('Loaded the preset %s: %s' % (name, fx.preset(name)['description']))

    def add_effect(self, name: Optional[str] = None) -> None:
        fx = _fx()
        name = fx.effect_name(name or self._add_name())
        entry = dict(fx.EFFECTS[name].defaults(), effect=name)
        at = len(self.chain) if self.sel is None else self.sel + 1
        self.chain.insert(at, entry)
        self.sel = at
        self.preset_name = None
        self._chain_changed()

    def remove_selected(self) -> None:
        if self.sel is None or not self.chain:
            return
        del self.chain[self.sel]
        self.sel = None if not self.chain else min(self.sel, len(self.chain) - 1)
        self.preset_name = None
        self._chain_changed()

    def clear_chain(self) -> None:
        if self.chain and not self.app.ask_yes_no('Clear the chain', 'Remove every effect from the chain?'):
            return
        self.chain = []
        self.sel = None
        self.preset_name = None
        self._chain_changed()

    def move(self, step: int) -> None:
        i = self.sel
        if i is None:
            return
        j = i + step
        if not 0 <= j < len(self.chain):
            return
        self.chain[i], self.chain[j] = self.chain[j], self.chain[i]
        self.sel = j
        self.preset_name = None
        self._chain_changed()

    def toggle_selected(self) -> None:
        if self.sel is None:
            return
        e = self.chain[self.sel]
        if e.get('enabled', True) is False:
            e.pop('enabled', None)
        else:
            e['enabled'] = False
        self._chain_changed(rebuild_params=False)

    def select(self, i: Optional[int]) -> None:
        self.sel = i if i is not None and 0 <= i < len(self.chain) else None
        self._refresh_list()
        self._build_params()

    def _list_selected(self, _e=None) -> None:
        cur = self.chain_list.curselection()
        if cur and int(cur[0]) != self.sel:
            self.select(int(cur[0]))

    def set_param(self, key: str, value: Any) -> None:
        """Set a parameter of the selected effect (from its control)."""
        if self.sel is None:
            return
        e = self.chain[self.sel]
        if e.get(key) == value:
            return
        e[key] = value
        self.preset_name = None
        self._chain_changed(rebuild_params=False)

    def _chain_changed(self, edited: bool = True, rebuild_params: bool = True) -> None:
        self._refresh_list()
        if rebuild_params:
            self._build_params()
        self._validate()
        n = len(active_chain(self.chain))
        for b in (self.up_btn, self.down_btn, self.toggle_btn, self.remove_btn):
            b.state(['!disabled'] if self.sel is not None else ['disabled'])
        self.clear_btn.state(['!disabled'] if self.chain else ['disabled'])
        if hasattr(self, 'chain_state'):
            self.chain_state.configure(text='Chain: %s (%d effect%s on).' % (chain_label(self.chain, self.preset_name),
                                                                            n, '' if n == 1 else 's'))
            self._update_preview_state()
        if hasattr(self, 'fit_tabs'):
            self.fit_tabs()

    def _refresh_list(self) -> None:
        lb = self.chain_list
        lb.delete(0, 'end')
        for i, e in enumerate(self.chain):
            lb.insert('end', entry_label(i, e))
            if e.get('enabled', True) is False:
                try:
                    lb.itemconfigure(i, foreground=self.colors['muted'])
                except tk.TclError:
                    pass
        if not self.chain:
            lb.insert('end', '(empty: choose a preset or add an effect)')
            try:
                lb.itemconfigure(0, foreground=self.colors['muted'])
            except tk.TclError:
                pass
        lb.selection_clear(0, 'end')
        if self.sel is not None:
            lb.selection_set(self.sel)
            lb.see(self.sel)

    def _validate(self) -> List[str]:
        probs = chain_problems(self.chain, extreme=limits.extreme())
        if probs:
            extra = ''
            if not limits.extreme() and not chain_problems(self.chain, extreme=True):
                extra = ' These values need extreme values mode (View > Extreme values); previews play them anyway.'
            self.problems_label.configure(text='• ' + '\n• '.join(probs[:6]) + ('\n… %d more' % (len(probs) - 6)
                                                                              if len(probs) > 6 else '') + extra,
                                          style='Err.TLabel')
        else:
            self.problems_label.configure(text='The chain is valid%s.' % (
                ' (it uses extreme values)' if limits.extreme() and chain_problems(self.chain, extreme=False) else ''),
                style='Ok.TLabel')
        self.latency_label.configure(text=latency_text(self.chain))
        return probs

    def on_extreme(self, on: bool) -> None:
        self._validate()
        self._mode_problems()

    # ------------------------------------------------------------------ parameter controls
    def _build_params(self) -> None:
        for w in self.params_frame.winfo_children():
            w.destroy()
        self.controls = {}
        if self.sel is None or self.sel >= len(self.chain):
            self.effect_head.configure(text='No effect selected')
            self.effect_help.configure(text='Select an effect in the chain to change its settings.')
            return
        entry = self.chain[self.sel]
        try:
            spec = _spec(entry)
        except (ValidationError, KeyError):
            self.effect_head.configure(text='Unknown effect %r' % entry.get('effect'))
            self.effect_help.configure(text='This entry cannot be edited; remove it.')
            return
        self.effect_head.configure(text='%d. %s' % (self.sel + 1, spec.label))
        help_ = spec.help
        if spec.events:
            help_ += ' Uses %s.' % spec.events
        if entry.get('enabled', True) is False:
            help_ += ' (Switched off: press On / off to hear it.)'
        self.effect_help.configure(text=help_)
        for r, p in enumerate(spec.params):
            self._make_control(r, p, entry.get(p.key, p.default))

    def _range_tip(self, p: Any) -> str:
        kind = param_kind(p)
        base = p.help.strip().rstrip('.') + '.'
        if kind == 'bool':
            return base + ' Default: %s.' % ('on' if float(p.default) >= 0.5 else 'off')
        if kind == 'choice':
            return base + ' Choices: %s. Default: %s.' % (', '.join(p.choices), p.default)
        if kind == 'melody':
            return (base + ' Pick a tune or type several names separated by "|" (the first one found is used). '
                    'Fantasia X stores the notes themselves, so the live voice needs no melody library. Default: %s.'
                    % p.default)
        return base

    def _make_control(self, row: int, p: Any, value: Any) -> None:
        kind = param_kind(p)
        frame = self.params_frame
        key = p.key
        if kind == 'bool':
            var = tk.IntVar(value=1 if float(value) >= 0.5 else 0)
            w = check(frame, p.label, var, self._range_tip(p),
                      command=lambda k=key, v=var: self.set_param(k, int(v.get())))
            w.grid(row=row, column=0, sticky='w', pady=2)
            self.controls[key] = _Control(p, kind, lambda v=var: int(v.get()), lambda x, v=var: v.set(int(float(x) >= 0.5)), w)
            return
        if kind in ('choice', 'melody'):
            rowf = ttk.Frame(frame)
            rowf.grid(row=row, column=0, sticky='ew', pady=2)
            ttk.Label(rowf, text=p.label, width=16, anchor='w').grid(row=0, column=0, sticky='w')
            var = tk.StringVar(value=str(value))
            if kind == 'choice':
                values = list(p.choices)
            else:
                values = list(_fx().melody_names())
                if str(value) not in values:
                    values.insert(0, str(value))
            w = combo(rowf, var, values, self._range_tip(p), width=24, readonly=(kind == 'choice'))
            w.grid(row=0, column=1, sticky='w', padx=(4, 0))
            commit = lambda _e=None, k=key, v=var: self.set_param(k, v.get().strip() or p.default)  # noqa: E731
            w.bind('<<ComboboxSelected>>', commit)
            if kind == 'melody':
                w.bind('<Return>', commit)
                w.bind('<FocusOut>', commit)
            self.controls[key] = _Control(p, kind, lambda v=var: v.get(), lambda x, v=var: v.set(str(x)), w)
            return
        lo, hi = float(p.min), float(p.max)
        ext = (float(p.extreme_min), float(p.extreme_max))
        try:
            x = float(_fx().spec.note_number(value)) if kind == 'note' else float(value)
        except (TypeError, ValueError):
            x = float(p.default) if kind != 'note' else 57.0
        default = float(_fx().spec.note_number(p.default)) if kind == 'note' else float(p.default)
        unit = p.unit if kind != 'note' else _note_label(x)
        example = ''
        if kind == 'note':
            example = '57 = A3 (220 Hz), 60 = C4 (middle C), 69 = A4 (440 Hz); the name of the note shows on the right.'
        holder: Dict[str, ParamSlider] = {}

        def changed(v: float, k: str = key, kd: str = kind) -> None:
            val = int(round(v)) if p.is_int else round(float(v), 6)
            if kd == 'note' and 'w' in holder:
                holder['w'].unit.configure(text=_note_label(val))
            self.set_param(k, val)
        s = ParamSlider(frame, p.label, lo, hi, default, float(p.step or 1.0), unit=unit, help=p.help,
                        example=example, on_change=changed, ext=ext if ext != (lo, hi) else None)
        holder['w'] = s
        s.set(x)                                         # never notifies: an out-of-range value stays in the chain
        s.grid(row=row, column=0, sticky='ew', pady=1)
        self.controls[key] = _Control(p, kind, lambda sl=s: sl.value, lambda v, sl=s: sl.set(float(v)), s.scale, s)

    # ------------------------------------------------------------------ chain files
    def chain_json(self, indent: Optional[int] = 1) -> str:
        return _fx().chain_to_json(self.chain, indent=indent)

    def save_chain(self) -> None:
        probs = chain_problems(self.chain, extreme=True)
        if probs:
            self.app.show_error('The chain has problems and was not saved.', problems=probs)
            return
        from ... import cli
        path = self.app.ask_save_file(title='Save the effect chain', defaultextension='.json',
                                      filetypes=[('Effect chain (JSON)', '*.json')],
                                      initialfile=cli.slug(chain_label(self.chain, self.preset_name)) + '.json')
        if not path:
            return
        with open(path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(json.dumps({'chain': json.loads(self.chain_json(None)),
                                'label': chain_label(self.chain, self.preset_name)}, indent=1) + '\n')
        self.app.set_status('saved the chain to %s' % path)

    def open_chain(self) -> None:
        path = self.app.ask_open_file(title='Open an effect chain', filetypes=[('Effect chain (JSON)', '*.json'),
                                                                               ('All files', '*.*')])
        if not path:
            return
        try:
            with open(path, encoding='utf-8-sig') as f:
                data = json.load(f)
            chain = data.get('chain', data) if isinstance(data, dict) else data
            if isinstance(data, dict) and 'modes' in data:
                raise ValidationError('this is a whole FantasiaX.json; open it on the Fantasia X voices tab',
                                      ['a FantasiaX.json file, not a chain'])
            chain = _fx().chain_from_json(json.dumps(chain), extreme=True)
        except (OSError, ValueError, ValidationError) as e:
            self.app.show_exception(e, 'opening the chain')
            return
        self.set_chain(chain, preset=None)
        self.app.set_status('opened the chain %s' % path)

    def copy_chain(self) -> None:
        try:
            copy_text(self, self.chain_json(None))
            self.app.set_status('copied the chain as JSON')
        except ValidationError as e:
            self.app.show_exception(e, 'copying the chain')

    # ================================================================== tab 1, lower part: the preview
    def _build_preview_part(self, f: ttk.Frame) -> None:
        self.chain_state = wrap_label(ttk.Label(f, text='', style='Sub.TLabel', justify='left'))
        self.chain_state.grid(row=0, column=0, sticky='ew')
        vr = FlowRow(f, gap=6)
        vr.grid(row=1, column=0, sticky='ew', pady=(6, 0))
        vr.add(ttk.Label(vr, text='Voice'))
        self.voice_var = tk.StringVar()
        self.voice_box = vr.add(combo(vr, self.voice_var, [], self._voice_tip, width=36))
        self.voice_box.bind('<<ComboboxSelected>>', lambda e: self._update_preview_state())
        vr.add(button(vr, 'Open .vce…', self.open_vce, 'Open a Microsoft voice file (.vce), for example one you '
                      'designed and saved, and use it here. It is also opened for the other pages.'))
        ttk.Label(f, text='What the voice says:').grid(row=2, column=0, sticky='w', pady=(8, 0))
        self.text_panel = TextPanel(f, self.app, height=3, readonly=False, wrap='word', width=30,
                                    tooltip='The line the preview speaks. SAPI 4 tags such as \\Pau=300\\ (a pause) '
                                            'work with the Microsoft and TruVoice engines. Event-driven effects (sing, '
                                            'laugh, boing, deranged, crying) follow its words.')
        self.text_panel.grid(row=3, column=0, sticky='ew', pady=(2, 6))
        self.text_panel.set(DEFAULT_TEXT)
        self.text_panel.text.bind('<<Modified>>', self._text_modified)
        opt = FlowRow(f, gap=6)
        opt.grid(row=4, column=0, sticky='ew')
        opt.add(ttk.Label(opt, text='Effects run in'))
        self.route_var = tk.StringVar(value=ROUTES[0][1])
        self.route_box = opt.add(combo(opt, self.route_var, [r[1] for r in ROUTES], self._route_tip, width=30))
        self.route_box.bind('<<ComboboxSelected>>', lambda e: self._update_preview_state())
        opt.add(ttk.Label(opt, text='Variation'), gap=14)
        self.seed_var = tk.StringVar(value='1')
        self.seed_box = opt.add(spin(opt, self.seed_var, 0, 4294967295, 1,
                                     'Random variation (seed) of the effects: laughs, rasp, deranged jumps and bubbles '
                                     'follow it. The same number gives the same result every time, also live in '
                                     'Fantasia X.', width=10))
        self.seed_var.trace_add('write', lambda *a: self._update_preview_state())
        # Preview, Stop and A then B stay in view under the page while the chain above is edited
        acts = FlowRow(self.action_bar(), gap=6)
        acts.grid(row=0, column=0, sticky='ew')
        self.preview_btn = acts.add(button(acts, '▶ Preview', self.preview, 'Speak the line with the voice (A, dry), '
                                           'run the chain over it (B) and play B. The dry render is reused while the '
                                           'voice and the text stay the same.', style='Accent.TButton'))
        acts.add(button(acts, '■ Stop', self.app.stop_audio, 'Stop playback.'))
        self.ab_btn = acts.add(button(acts, '▶ A then B', self.play_ab, 'Play the dry voice (A), a short pause, then '
                                      'the voice with effects (B), to compare them.'))
        self.player_a = ClipPlayer(f, self.app, 'A  dry', 'the dry voice (no effects)')
        self.player_a.grid(row=6, column=0, sticky='ew', pady=(10, 2))
        self.canvas_a = tk.Canvas(f, height=70, width=240, highlightthickness=1, borderwidth=0)
        self.canvas_a._vf_role = 'plot'
        self.canvas_a.grid(row=7, column=0, sticky='ew')
        tip(self.canvas_a, 'Spectrogram of A, the voice without effects (time left to right, pitch and formants '
                           'bottom to top).')
        self.player_b = ClipPlayer(f, self.app, 'B  effects', 'the voice with effects', style='Accent.TButton')
        self.player_b.grid(row=8, column=0, sticky='ew', pady=(8, 2))
        self.canvas_b = tk.Canvas(f, height=70, width=240, highlightthickness=1, borderwidth=0)
        self.canvas_b._vf_role = 'plot'
        self.canvas_b.grid(row=9, column=0, sticky='ew')
        tip(self.canvas_b, 'Spectrogram of B, the voice with effects. Vibrato shows as wavy bands, a monotone as '
                           'flat ones, reverb and echo as smearing.')
        self.preview_info = TextPanel(f, self.app, height=4, width=30,
                                      tooltip='How the preview was made: the engine, where the effects ran, timings '
                                              'and levels.')
        self.preview_info.grid(row=10, column=0, sticky='ew', pady=(8, 0))
        ag = ttk.LabelFrame(f, text='MS Agent and lip-sync files', padding=8)
        ag.grid(row=11, column=0, sticky='ew', pady=(10, 0))
        ag.columnconfigure(0, weight=1)
        wrap_label(ttk.Label(ag, text='B becomes an LWV file: the sound plus the word and mouth timings of the engine, '
                                      'so a character\'s mouth moves with it. This works without installing Fantasia '
                                      'X.', style='Small.TLabel', justify='left')).grid(row=0, column=0, sticky='ew')
        row = FlowRow(ag, gap=6)
        row.grid(row=1, column=0, sticky='ew', pady=(6, 0))
        row.add(ttk.Label(row, text='Character'))
        self.char_var = tk.StringVar(value='Merlin')
        self.char_box = row.add(combo(row, self.char_var, [], 'The MS Agent character that speaks (from '
                                      'C:\\Windows\\msagent\\chars). Merlin, Genie, Peedy and Robby use TruVoice '
                                      'voices themselves.', width=16))
        self.agent_btn = row.add(button(row, '🗨 Speak in MS Agent', self.speak_in_agent, self._agent_tip,
                                        style='Accent.TButton'))
        self.lwv_btn = row.add(button(row, 'Export LWV…', self.export_lwv, 'Save B as an LWV lip-sync file for your '
                                      'own MS Agent programs: Character.Speak "text", "file.lwv". Renders first when '
                                      'needed.'))
        self.agent_state = wrap_label(ttk.Label(ag, text='', style='Small.TLabel', justify='left'))
        self.agent_state.grid(row=2, column=0, sticky='ew', pady=(4, 0))
        self._draw_clips()

    def _route_key(self) -> str:
        label = self.route_var.get()
        return next((k for k, l, _ in ROUTES if l == label), 'numpy')

    def set_route(self, key: str) -> None:
        self.route_var.set(next(l for k, l, _ in ROUTES if k == key))
        self._update_preview_state()

    def _route_tip(self) -> str:
        return 'Where the effects run:\n' + '\n'.join('• %s: %s' % (l, t) for _, l, t in ROUTES)

    def _voice_tip(self) -> str:
        why = self.voice_lists.get('why') or {}
        lines = ['The voice of the preview: Sam, Mary and Mike (stock), the Microsoft voices open in VoiceForge, '
                 'the TruVoice speakers (the voices of Merlin, Genie, Peedy and Robby) and the TTS3000 voices.']
        for name, label in (('truvoice', 'TruVoice'), ('tts3000', 'TTS3000')):
            if why.get(name):
                lines.append('%s is not listed: %s.' % (label, str(why[name]).rstrip('.')))
        return '\n'.join(lines)

    def agent_state_now(self) -> Tuple[bool, str]:
        """agent_available(), checked once per page (it reads the registry)."""
        if getattr(self, '_agent_cache', None) is None:
            self._agent_cache = agent_available()
        return self._agent_cache

    def _agent_tip(self) -> str:
        ok, why = self.agent_state_now()
        base = ('Render B when needed, write it as a temporary LWV file and let the character say it with lip-sync '
                '(about the length of the audio plus 3 s; the character appears on the desktop).')
        if not ok:
            return base + '\nNot available: %s.' % why
        return base + ('\n' + why[0].upper() + why[1:] + '.' if why else '')

    def _text(self) -> str:
        return ' '.join(self.text_panel.get().split()) or DEFAULT_TEXT

    def _text_modified(self, _e=None) -> None:
        try:
            self.text_panel.text.edit_modified(False)
        except tk.TclError:
            pass
        self._update_preview_state()

    def _seed(self) -> int:
        try:
            return int(float(self.seed_var.get())) & 0xFFFFFFFF
        except (TypeError, ValueError):
            self.seed_var.set('1')
            return 1

    # ------------------------------------------------------------------ voices
    def _load_voices(self) -> None:
        def done(res: Dict[str, Any]) -> None:
            self.voice_lists = res
            self._refresh_voices()
            chars = res.get('characters') or []
            self.char_box.configure(values=chars)
            self.mode_char_box.configure(values=chars or list(self._fx_mod().AGENT_CHARACTER_BASES))
            if chars and self.char_var.get() not in chars:
                self.char_var.set(default_character(chars))
            self._update_preview_state()
        self.app.run_job('listing the voices for effects', lambda job: load_voice_lists(), done, cancellable=False)

    def _refresh_voices(self) -> None:
        cur = self.voice_key()
        self._voice_items = voice_choices(self.app.session, self.voice_lists.get('truvoice') or [],
                                          self.voice_lists.get('tts3000') or [])
        self.voice_box.configure(values=[l for l, _ in self._voice_items])
        keys = [k for _, k in self._voice_items]
        if cur not in keys:
            cur = 'ms:stock:sam' if 'ms:stock:sam' in keys else (keys[0] if keys else None)
        self.voice_var.set(next((l for l, k in self._voice_items if k == cur), ''))
        self._refresh_bases()

    def voice_key(self) -> Optional[str]:
        label = self.voice_var.get()
        return next((k for l, k in self._voice_items if l == label), None)

    def set_voice(self, key: str) -> None:
        """Select a voice by key ('ms:stock:mary', 'truvoice:Adult Male #3', 'tts3000:eng/female')."""
        if key not in [k for _, k in self._voice_items]:
            raise KeyError('voice %r is not available here' % key)
        self.voice_var.set(next(l for l, k in self._voice_items if k == key))
        self._update_preview_state()

    def open_vce(self) -> None:
        path = self.app.ask_open_file(title='Open a Microsoft voice', filetypes=[('Microsoft SAPI 4 voice', '*.vce'),
                                                                                 ('All files', '*.*')])
        if not path:
            return

        def done(e) -> None:
            self._refresh_voices()
            try:
                self.set_voice('ms:' + e.id)
            except KeyError:
                pass
        self.app.open_path(path, make_current=False, on_done=done)

    def on_show(self) -> None:
        self.update_idletasks()
        self.fit_tabs()

    def on_session(self, event: str) -> None:
        self._refresh_voices()

    # ------------------------------------------------------------------ preview
    def _preview_key(self) -> str:
        return json.dumps([self.voice_key(), self._text(), active_chain(self.chain), self._seed(), self._route_key()],
                          sort_keys=True, default=str)

    def is_stale(self) -> bool:
        return self.wet is None or self.wet_key != self._preview_key()

    def _update_preview_state(self) -> None:
        if not hasattr(self, 'agent_state'):
            return
        self._mark_b()
        ok, why = self.agent_state_now()
        if not ok:
            self.agent_btn.state(['disabled'])
            self.agent_state.configure(text='Speak in MS Agent is not available: %s. Export LWV still works.' % why)
        else:
            self.agent_btn.state(['!disabled'])
            if self.wet is not None and not self.is_stale():
                self.agent_state.configure(text='Ready: B is %.1f s. %s' % (
                    len(self.wet) / float(self.wet_rate),
                    'The mouth follows the engine\'s phone timings.' if self.lwv_timeline() else
                    'This voice gives no phone timings, so the mouth follows the loudness (approximate).'))
            else:
                self.agent_state.configure(text='B is rendered first when the voice, text or chain changed.')

    def preview(self, then: Optional[Callable[[], None]] = None, play: bool = True) -> None:
        """Render A (dry, cached) and B (with the chain) in a worker; play B; then call ``then``."""
        key = self.voice_key()
        if not key:
            self.app.show_error('Choose a voice first.')
            return
        probs = chain_problems(self.chain, extreme=True)              # previews allow extreme values
        if probs:
            self.app.show_error('The chain has problems; fix them in the effect chain (tab 1).', problems=probs)
            return
        kind, value = split_key(key)
        text = self._text()
        try:
            source = self.app.session.voice_for(value) if kind == 'ms' else value
        except Exception as e:                           # noqa: BLE001 - e.g. the pack is missing
            self.app.show_exception(e, 'loading the voice')
            return
        stock = stock_key_of(self.app.session, value) if kind == 'ms' else None
        chain = active_chain(self.chain)
        seed, route = self._seed(), self._route_key()
        dkey = json.dumps([key, text, id(source) if kind == 'ms' and not isinstance(source, str) else source])
        cached = self._dry_cache.get(dkey)
        pkey = self._preview_key()
        longer = bool(chain) and _fx().changes_length(chain)     # an emotion style: laughs and sobs added

        def work(job):
            def kit_progress(done: int, total: int) -> None:
                job.progress(done / float(total or 1), KIT_PROGRESS % (done, total))
            job.progress(None, 'speaking the line (A)')
            dry = cached or render_dry(kind, value, source, text)
            job.check()
            notes: List[str] = []
            pm = wtl = None
            if route == 'fantasiax':
                job.progress(None, 'speaking through Fantasia X (B)')
                r = render_fantasiax(kind, value, source, stock, text, chain, seed, progress=kit_progress)
                wet, rate = np.asarray(r.pcm, np.int16), int(r.rate)
                if longer and dry.timeline is not None:
                    job.check()
                    job.progress(None, 'moving the lip-sync with the laughs and sobs')
                    # the kit the render above used (made by it when the voice had none)
                    kit, _why = preview_kit(kind, value, source, stock, progress=kit_progress)
                    pm, wtl = fantasiax_lipsync(kind, dry, r, chain, seed, kit, text)
                if rate != dry.rate or (abs(len(wet) - len(dry.pcm)) > rate // 10 and not longer):
                    notes.append('Fantasia X gave %.2f s at %d Hz (A: %.2f s at %d Hz)'
                                 % (len(wet) / float(rate), rate, dry.seconds, dry.rate))
            else:
                kit = None
                if longer:
                    job.progress(None, 'finding the voice\'s syllables for the laughs and sobs')
                    kit, why = preview_kit(kind, value, source, stock, progress=kit_progress)
                    if why:
                        notes.append(why)
                    job.check()
                job.progress(None, 'applying the effects (B)')
                wet, pm = apply_route_ex(route, dry, chain, seed, kit=kit)
                rate = dry.rate
            return dry, wet, rate, notes, pm, wtl

        def done(res) -> None:
            dry, wet, rate, notes, pm, wtl = res
            if len(self._dry_cache) > 8:
                self._dry_cache.clear()
            self._dry_cache[dkey] = dry
            self.dry, self.wet, self.wet_rate, self.wet_key = dry, wet, rate, pkey
            self.wet_map = pm
            self.wet_timeline = wtl
            self.wet_info = notes
            self._show_preview(route)
            if play:
                self.app.play(wet, rate)
            if then is not None:
                then()
        self.app.run_job('previewing the effects', work, done, busy=[self.preview_btn, self.agent_btn, self.lwv_btn])

    def _mark_b(self) -> None:
        """Grey B out while it no longer matches the voice, text, chain, variation or route (Play, Save and A
        then B would otherwise use the previous chain's render); bring it back when the settings match again."""
        stale = self.wet is not None and self.is_stale()
        if stale == self._b_stale:
            return
        self._b_stale = stale
        if stale:
            self.player_b.set_clip(None, info='out of date: press Preview')
            plots.draw_message(self.canvas_b, 'B is out of date: press Preview', self.colors)
            self.preview_info.append('\nB is out of date (the voice, text or chain changed): press Preview.', 'warn')
        else:
            self._show_preview(self._route_key())

    def _show_preview(self, route: str) -> None:
        from ..audio import level_dbfs
        dry, wet = self.dry, self.wet
        if dry is None or wet is None:
            return
        self._b_stale = False
        self.player_a.set_clip(dry.pcm, dry.rate, name='dry')
        self.player_b.set_clip(wet, self.wet_rate, name='%s effects' % chain_label(self.chain, self.preset_name))
        self._draw_clips()
        rl = next(l for k, l, _ in ROUTES if k == route)
        lines = ['A: %s, %.2f s, peak %.1f dBFS.' % (dry.route, dry.seconds, level_dbfs(dry.pcm)),
                 'B: %s; %s, peak %.1f dBFS%s.' % (chain_label(self.chain, self.preset_name), rl, level_dbfs(wet),
                                                   ', clipped' if len(wet) and int(np.max(np.abs(wet.astype(np.int32))))
                                                   >= 32767 else '')]
        if dry.events:
            nw = sum(1 for e in dry.events if e.get('type') == 'word')
            lines.append('Engine timings: %d words, %d phones (they steer sing, laugh, boing, deranged and crying).'
                         % (nw, sum(1 for e in dry.events if e.get('type') == 'phone')))
        lines += dry.notes + self.wet_info
        self.preview_info.set('\n'.join(lines))
        self._update_preview_state()

    def _draw_clips(self) -> None:
        c, dark = self.colors, self.app.theme.dark
        for canvas, pcm, rate in ((self.canvas_a, self.dry.pcm if self.dry else None, self.dry.rate if self.dry else 1),
                                  (self.canvas_b, self.wet, self.wet_rate)):
            if canvas is self.canvas_b and self._b_stale:
                plots.draw_message(canvas, 'B is out of date: press Preview', c)
            elif pcm is None or not len(pcm):
                plots.draw_message(canvas, 'press Preview', c)
            else:
                plots.draw_spectrogram(canvas, pcm, rate, c, dark, max_hz=min(5500.0, rate / 2.0))

    def on_theme(self) -> None:
        self._draw_clips()
        self._refresh_list()

    def play_ab(self) -> None:
        if self.dry is None or self.is_stale():         # B must match the chain shown (round-3 review)
            self.preview(then=self.play_ab, play=False)
            return
        a = self.dry.pcm
        b = self.wet
        if self.wet_rate != self.dry.rate:                 # Fantasia X rendered at another rate: play B alone
            self.app.play(b, self.wet_rate)
            return
        gap = np.zeros(int(0.4 * self.dry.rate), np.int16)
        self.app.play(np.concatenate([a, gap, b]), self.dry.rate)

    # ------------------------------------------------------------------ MS Agent and LWV
    def lwv_timeline(self) -> Optional[dict]:
        """The lip-sync timeline of B: the engine's phones and words (effects keep the timing; an emotion
        style's longer line moves them through its position map; Fantasia X's own render of B carries them
        moved), else None."""
        if self.wet is not None and self.wet_timeline is not None:
            return self.wet_timeline
        if self.dry is None or self.dry.timeline is None or self.wet is None:
            return None
        if self.wet_map is not None and self.wet_rate == self.dry.rate:
            return map_timeline(self.dry.timeline, self.wet_map, len(self.wet))
        if self.wet_rate != self.dry.rate or abs(len(self.wet) - len(self.dry.pcm)) > self.dry.rate // 4:
            return None
        return self.dry.timeline

    def speak_in_agent(self) -> None:
        ok, why = self.agent_state_now()
        if not ok:
            self.app.show_error('MS Agent is not available: %s.' % why)
            return
        if self.is_stale():
            self.preview(then=self.speak_in_agent, play=False)
            return
        from ...agent import msagent
        char = self.char_var.get().strip() or 'Merlin'
        pcm, rate, tl, text = self.wet, self.wet_rate, self.lwv_timeline(), strip_tags(self._text())
        secs = len(pcm) / float(rate)

        def work(job):
            job.progress(None, '%s is speaking' % char)
            return msagent.speak(char, text=text, audio=(pcm, rate), timeline=tl, timeout=agent_timeout(secs),
                                 cancel=lambda: job.cancelled)

        def done(r) -> None:
            if r.ok:
                self.app.set_status('%s spoke B (%.1f s) with lip-sync.' % (char, secs))
                self.agent_state.configure(text='%s spoke B (%.1f s).' % (char, secs))
            else:
                self.app.show_error('MS Agent could not speak: %s' % (r.error or 'unknown error'),
                                    details=r.stderr or '')
        self.app.run_job('speaking in MS Agent', work, done, busy=[self.agent_btn, self.preview_btn])

    def export_lwv(self) -> None:
        if self.is_stale():
            self.preview(then=self.export_lwv, play=False)
            return
        from ... import cli
        path = self.app.ask_save_file(title='Save B as an LWV lip-sync file', defaultextension='.lwv',
                                      filetypes=[('MS Agent lip-sync wave', '*.lwv'), ('All files', '*.*')],
                                      initialfile=cli.slug(chain_label(self.chain, self.preset_name)) + '.lwv')
        if not path:
            return
        from ...agent import lwv
        try:
            lwv.write_lwv(path, self.wet, self.wet_rate, strip_tags(self._text()), self.lwv_timeline())
        except (OSError, VoiceForgeError, ValueError) as e:
            self.app.show_exception(e, 'writing the LWV file')
            return
        self.app.set_status('saved %s (%s)' % (path, 'engine phone timings' if self.lwv_timeline() else
                                               'mouth from loudness'))

    # ================================================================== tab 2: Fantasia X voices
    def _fx_mod(self):
        from ... import fantasiax as FX
        return FX

    def _build_modes_tab(self, nb: ttk.Notebook) -> None:
        FX = self._fx_mod()
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text='2  Fantasia X voices')
        self.tab_modes = f
        f.columnconfigure(0, weight=1)
        wrap_label(ttk.Label(f, text=FANTASIAX_INTRO, style='Sub.TLabel', justify='left')).grid(row=0, column=0,
                                                                                              sticky='ew')
        self.engine_label = wrap_label(ttk.Label(f, text='', style='Small.TLabel', justify='left'))
        self.engine_label.grid(row=1, column=0, sticky='ew', pady=(4, 6))
        tip(self.engine_label, 'Fantasia X on this computer: the DLL VoiceForge previews and installs, and whether it '
                               'is installed (read from the registry, never written).')
        tf = ttk.Frame(f)
        tf.grid(row=2, column=0, sticky='ew')
        tf.columnconfigure(0, weight=1)
        self.mode_tree = ttk.Treeview(tf, columns=('name', 'base', 'effects'), show='headings', height=7,
                                      selectmode='browse')
        for col, text, w in (('name', 'Voice name (what SAPI 4 programs list)', 230), ('base', 'Base voice', 120),
                             ('effects', 'Effects', 160)):
            self.mode_tree.heading(col, text=text)
            self.mode_tree.column(col, width=w, minwidth=60, stretch=True)
        self.mode_tree.grid(row=0, column=0, sticky='ew')
        sb = ttk.Scrollbar(tf, orient='vertical', command=self.mode_tree.yview)
        sb.grid(row=0, column=1, sticky='ns')
        self.mode_tree.configure(yscrollcommand=sb.set)
        tip(self.mode_tree, lambda: 'The Fantasia X voices of FantasiaX.json (%s). Select one to edit it; its '
                                    'description: %s' % (getattr(self.cfg, 'path', '') or 'not saved yet',
                                                         self._sel_mode_desc()))
        self.mode_tree.bind('<<TreeviewSelect>>', self._mode_selected)
        b1 = FlowRow(f, gap=4)
        b1.grid(row=3, column=0, sticky='ew', pady=(6, 0))
        b1.add(button(b1, '+ New from chain', self.new_mode, 'Add a voice: the base voice chosen below with the chain '
                      'of tab 1. Its name and TTSModeID are made from the base and the chain.',
                      style='Accent.TButton'))
        self.edit_chain_btn = b1.add(button(b1, 'Edit its chain', self.edit_mode_chain, 'Load the selected voice\'s '
                                            'chain into tab 1 to change and hear it; then come back and press Use '
                                            'chain from tab 1. A Wave Synth voice opens on the Wave Synth page '
                                            'instead; its Live in MS Agent… button stores the changes here.'))
        self.use_chain_btn = b1.add(button(b1, 'Use chain from tab 1', self.use_editor_chain, 'Replace the selected '
                                           'voice\'s effects with the chain of tab 1.'))
        self.mode_preview_btn = b1.add(button(b1, '▶ Preview voice', self.preview_mode, 'Speak the line of tab 1 '
                                              'with the selected voice through the real FantasiaX.dll (no install '
                                              'needed).'))
        self.remove_mode_btn = b1.add(button(b1, 'Remove', self.remove_mode, 'Delete the selected voice from the '
                                             'list (saved when you press Save).'))
        fields = ttk.LabelFrame(f, text='Selected voice', padding=8)
        fields.grid(row=4, column=0, sticky='ew', pady=(8, 0))
        fields.columnconfigure(1, weight=1)
        ttk.Label(fields, text='Name').grid(row=0, column=0, sticky='w')
        self.mode_name_var = tk.StringVar()
        entry(fields, self.mode_name_var, FX.MODE_FIELDS_HELP['name'] + ' Renaming keeps the TTSModeID, so MS Agent '
              'programs that use this voice keep working.', width=30).grid(row=0, column=1, sticky='ew', pady=2)
        ttk.Label(fields, text='Base voice').grid(row=1, column=0, sticky='w')
        self.base_var = tk.StringVar()
        self.base_box = combo(fields, self.base_var, [], FX.MODE_FIELDS_HELP['base'] + ' Sam, Mary, Mike, the 10 '
                              'TruVoice speakers (Merlin, Genie, Peedy and Robby use them), the L&H TTS3000 voices '
                              '(when that engine is installed), and the Microsoft voices open in VoiceForge (install '
                              'them first on Build & Install so the engine finds them).', width=30)
        self.base_box.grid(row=1, column=1, sticky='w', pady=2)
        ttk.Label(fields, text='Gender').grid(row=2, column=0, sticky='w')
        self.gender_var = tk.StringVar(value=GENDERS[0][0])
        combo(fields, self.gender_var, [g[0] for g in GENDERS], FX.MODE_FIELDS_HELP['gender'],
              width=18).grid(row=2, column=1, sticky='w', pady=2)
        ttk.Label(fields, text='Description').grid(row=3, column=0, sticky='w')
        self.desc_var = tk.StringVar()
        entry(fields, self.desc_var, FX.MODE_FIELDS_HELP['description'], width=30).grid(row=3, column=1, sticky='ew',
                                                                                       pady=2)
        ttk.Label(fields, text='Variation').grid(row=4, column=0, sticky='w')
        self.mode_seed_var = tk.StringVar(value='1')
        spin(fields, self.mode_seed_var, 0, 4294967295, 1, FX.MODE_FIELDS_HELP['seed'], width=12).grid(
            row=4, column=1, sticky='w', pady=2)
        ttk.Label(fields, text='TTSModeID').grid(row=5, column=0, sticky='w')
        gr = ttk.Frame(fields)
        gr.grid(row=5, column=1, sticky='ew', pady=2)
        self.guid_var = tk.StringVar()
        ge = entry(gr, self.guid_var, FX.MODE_FIELDS_HELP['mode_guid'] + ' It is made from the base voice and the '
                   'first name, so it is the same on every computer.', width=40, state='readonly')
        ge.pack(side='left')
        button(gr, 'Copy', lambda: self._copy(self.guid_var.get(), 'TTSModeID'), 'Copy the TTSModeID to the '
               'clipboard.', style='Small.TButton').pack(side='left', padx=(4, 0))
        self.apply_mode_btn = button(fields, 'Apply changes', self.apply_mode_fields, 'Store the name, base voice, '
                                     'gender, description and variation in the selected voice.',
                                     style='Accent.TButton')
        self.apply_mode_btn.grid(row=6, column=1, sticky='w', pady=(6, 0))
        self.mode_problems = wrap_label(ttk.Label(f, text='', style='Err.TLabel', justify='left'))
        self.mode_problems.grid(row=5, column=0, sticky='ew', pady=(6, 0))
        b2 = FlowRow(f, gap=4)
        b2.grid(row=6, column=0, sticky='ew', pady=(6, 0))
        self.save_cfg_btn = b2.add(button(b2, 'Save FantasiaX.json', self.save_config, 'Check and save the voices to '
                                          'the working FantasiaX.json (Ctrl+S on this tab). The installed copy only '
                                          'changes when you run a new install script.', style='Accent.TButton'))
        b2.add(button(b2, 'Revert', self.revert_config, 'Throw away the changes since the last save.'))
        b2.add(button(b2, 'Add starter voices', self.restore_starter, 'Add the 20 starter voices (Sam, Mary, Mike and '
                      'the Agent characters\' TruVoice voices with playful presets) that are missing from the list.'))
        b2.add(button(b2, 'Start empty', self.start_empty, 'Remove every voice from the list, to build your own set.'))
        b2.add(button(b2, 'Write install scripts…', self.write_scripts, 'Write Install-FantasiaX.ps1 and '
                      'Uninstall-FantasiaX.ps1 for these voices into a folder. VoiceForge never runs them: run the '
                      'install script in PowerShell as administrator, then restart MS Agent programs.'), gap=14)
        self.plan_panel = TextPanel(f, self.app, height=6, mono=True, wrap='none', width=40,
                                    tooltip='The install plan: files copied, registry values set, the voices and '
                                            'their TTSModeIDs, and how to run the script.')
        self.plan_panel.grid(row=7, column=0, sticky='ew', pady=(6, 0))
        ag = ttk.LabelFrame(f, text='Use in MS Agent (after the install)', padding=8)
        ag.grid(row=8, column=0, sticky='ew', pady=(10, 0))
        ag.columnconfigure(0, weight=1)
        r = FlowRow(ag, gap=6)
        r.grid(row=0, column=0, sticky='ew')
        r.add(ttk.Label(r, text='Character'))
        self.mode_char_var = tk.StringVar(value='Merlin')
        self.mode_char_box = r.add(combo(r, self.mode_char_var, list(FX.AGENT_CHARACTER_BASES),
                                         'The character in the example script. For a TruVoice voice the character '
                                         'that uses that base voice is chosen for you.', width=14))
        self.mode_char_box.bind('<<ComboboxSelected>>', lambda e: self._show_snippet())
        r.add(ttk.Label(r, text='Script'), gap=12)
        self.lang_var = tk.StringVar(value='VBScript')
        lb = r.add(combo(r, self.lang_var, ['VBScript', 'JScript'], 'Language of the example script.', width=9))
        lb.bind('<<ComboboxSelected>>', lambda e: self._show_snippet())
        r.add(button(r, 'Copy script', lambda: self._copy(self.snippet_panel.get(), 'the script'), 'Copy the example '
                     'script. Save it as .vbs or .js and run it with the 32-bit script host '
                     '(C:\\Windows\\SysWOW64\\cscript.exe).'))
        self.test_mode_btn = r.add(button(r, 'Test in MS Agent', self.test_mode_in_agent, self._test_mode_tip))
        self.snippet_panel = TextPanel(ag, self.app, height=8, mono=True, wrap='none', width=40,
                                       tooltip='An MS Agent script that uses the selected voice: Character.TTSModeID = '
                                               'the voice\'s GUID. It works once Fantasia X is installed.')
        self.snippet_panel.grid(row=1, column=0, sticky='ew', pady=(6, 0))

    # ------------------------------------------------------------------ config
    def _engine_status(self) -> None:
        FX = self._fx_mod()
        parts = []
        try:
            dll = FX.dll_path(build=False)
            if dll:
                info = FX.dll_info(dll)
                parts.append('FantasiaX.dll: %s (%s).' % (dll, 'with the effect library' if info['fxdsp'] else
                                                          'WITHOUT the effect library: rebuild it'))
            else:
                parts.append('FantasiaX.dll is not built yet: the first preview or install script builds it '
                             '(needs Visual Studio\'s C++ tools, about a minute).')
        except (OSError, VoiceForgeError) as e:
            parts.append('FantasiaX.dll: %s' % e)
        try:
            inst = FX.installed()
        except OSError:
            inst = None
        self.installed_info = inst
        if inst:
            parts.append('Installed: %s (its voices: %s).' % (inst['dll'], inst['config']))
        else:
            parts.append('Not installed on this computer: previews work anyway; MS Agent needs the install script.')
        self.engine_label.configure(text=' '.join(parts))
        self.test_mode_btn.state(['!disabled'] if inst else ['disabled'])

    def _test_mode_tip(self) -> str:
        if getattr(self, 'installed_info', None):
            return ('Let the character speak tab 1\'s line with the selected voice as its TTS voice. Works '
                    'for voices that are in the installed FantasiaX.json (run the install script again after saving '
                    'changes).')
        return 'Available after Fantasia X is installed. Before that, use Speak in MS Agent on tab 1.'

    def _load_config(self, cfg=None) -> None:
        FX = self._fx_mod()
        if cfg is None:
            try:
                cfg = FX.load_config()
            except (ValidationError, OSError) as e:
                self.app.show_exception(e, 'reading FantasiaX.json')
                cfg = FX.FantasiaXConfig()
                cfg.path = FX.default_config_path()
        self.cfg = cfg
        self.cfg_dirty = False
        self.mode_sel = None
        self._engine_status()
        self._refresh_bases()
        self._refresh_modes()

    def _refresh_bases(self) -> None:
        if not hasattr(self, 'base_box'):
            return
        FX = self._fx_mod()
        items: List[Tuple[str, Any]] = []
        for b in FX.STOCK_BASES:
            items.append((b['label'], FX.BaseVoice(b['kind'], b['mode_guid'], clsid=b.get('clsid'))))
        s = self.app.session
        for e in list(s.entries.values()):
            if e.is_stock:
                continue
            try:
                items.append(('Open voice: %s' % e.voice.name, FX.BaseVoice('msttssyn', e.voice.guid)))
            except Exception:                            # noqa: BLE001
                continue
        m = self._mode()
        if m is not None and not any(self._same_base(m.base, bv) for _, bv in items):
            items.append((self._base_label(m.base), copy.deepcopy(m.base)))
        self._base_items = items
        self.base_box.configure(values=[l for l, _ in items])
        if not self.base_var.get() and items:
            self.base_var.set(items[0][0])

    @staticmethod
    def _same_base(a: Any, b: Any) -> bool:
        return (a.kind == b.kind and str(a.mode_guid).upper().strip('{}') == str(b.mode_guid).upper().strip('{}')
                and (a.dll or None) == (b.dll or None))

    def _base_label(self, bv: Any) -> str:
        FX = self._fx_mod()
        for b in FX.STOCK_BASES:
            if str(b['mode_guid']).upper() == ('{%s}' % str(bv.mode_guid).upper().strip('{}')) and not bv.dll:
                return b['label']
        for e in self.app.session.entries.values():
            try:
                if str(e.voice.guid).upper().strip('{}') == str(bv.mode_guid).upper().strip('{}'):
                    return 'Open voice: %s' % e.voice.name
            except Exception:                            # noqa: BLE001
                continue
        return 'Custom %s %s%s' % (bv.kind, bv.mode_guid, ' (%s)' % os.path.basename(bv.dll) if bv.dll else '')

    def _short_base(self, bv: Any) -> str:
        return re.sub(r'\s*\([^)]*\)$', '', self._base_label(bv)).replace('Open voice: ', '')

    def _chosen_base(self):
        label = self.base_var.get()
        for l, bv in self._base_items:
            if l == label:
                return copy.deepcopy(bv)
        raise ValidationError('choose a base voice', ['choose a base voice'])

    def _refresh_modes(self) -> None:
        t = self.mode_tree
        t.delete(*t.get_children())
        self._tree_guids: Dict[str, str] = {}
        want = None
        for i, m in enumerate(self.cfg.modes):
            iid = 'm%d' % i
            self._tree_guids[iid] = m.mode_guid
            t.insert('', 'end', iid=iid, values=(m.name, self._short_base(m.base), chain_label(m.chain)))
            if want is None and self.mode_sel and _same_guid(m.mode_guid, self.mode_sel):
                want = iid
        if want is not None:
            t.selection_set(want)
            t.see(want)
        else:
            self.mode_sel = None
        self._show_mode()
        self._mode_problems()

    def _mode(self):
        if self.mode_sel is None or self.cfg is None:
            return None
        try:
            return self.cfg.mode(self.mode_sel)
        except KeyError:
            return None

    def _sel_mode_desc(self) -> str:
        m = self._mode()
        return (m.description or '(none)') if m else 'no voice selected'

    def _mode_selected(self, _e=None) -> None:
        sel = self.mode_tree.selection()
        self.mode_sel = self._tree_guids.get(sel[0]) if sel else None
        self._show_mode()

    def select_mode(self, key: str) -> None:
        m = self.cfg.mode(key)
        self.mode_sel = m.mode_guid
        self._refresh_modes()

    def _show_mode(self) -> None:
        m = self._mode()
        state = ['!disabled'] if m is not None else ['disabled']
        for b in (self.edit_chain_btn, self.use_chain_btn, self.mode_preview_btn, self.remove_mode_btn,
                  self.apply_mode_btn):
            b.state(state)
        if m is None:
            self.guid_var.set('')
            self.snippet_panel.set('Select a voice to see its MS Agent script.')
            return
        self._refresh_bases()
        self.mode_name_var.set(m.name)
        self.base_var.set(self._base_label(m.base))
        self.gender_var.set(next((g for g, v in GENDERS if v == m.gender), GENDERS[0][0]))
        self.desc_var.set(m.description or '')
        self.mode_seed_var.set(str(m.seed))
        self.guid_var.set(m.mode_guid)
        FX = self._fx_mod()
        who = {FX.stock_base(k)['mode_guid'].upper(): c for c, k in FX.AGENT_CHARACTER_BASES.items()}
        c = who.get('{%s}' % str(m.base.mode_guid).upper().strip('{}'))
        if c:
            self.mode_char_var.set(c)
        self._show_snippet()

    def _show_snippet(self) -> None:
        m = self._mode()
        if m is None:
            return
        char = self.mode_char_var.get().strip() or 'Merlin'
        try:
            text = self._fx_mod().agent_snippet(m, 'jscript' if self.lang_var.get() == 'JScript' else 'vbscript',
                                                character=char)
        except ValueError as e:
            text = str(e)
        self.snippet_panel.set(text)

    def _mode_problems(self) -> List[str]:
        if self.cfg is None or not hasattr(self, 'mode_problems'):
            return []
        probs = self.cfg.problems(extreme=limits.extreme())
        if probs:
            more = ''
            if not limits.extreme() and not self.cfg.problems(extreme=True):
                more = ' (these values need extreme values mode)'
            self.mode_problems.configure(text='Problems%s:\n• %s' % (more, '\n• '.join(probs[:6])), style='Err.TLabel')
        else:
            n = len(self.cfg.modes)
            self.mode_problems.configure(text='%d voice%s, no problems.%s' % (
                n, '' if n == 1 else 's', ' Unsaved changes: press Save FantasiaX.json.' if self.cfg_dirty else ''),
                style='Warn.TLabel' if self.cfg_dirty else 'Ok.TLabel')
        return probs

    def _dirty(self) -> None:
        self.cfg_dirty = True
        self._refresh_modes()
        self.app.update_title()

    def unsaved_names(self) -> List[str]:
        return ['Fantasia X voices (FantasiaX.json)'] if self.cfg_dirty else []

    def _unique_name(self, name: str) -> str:
        names = {m.name.lower() for m in self.cfg.modes}
        if name.lower() not in names:
            return name
        i = 2
        while ('%s %d' % (name, i)).lower() in names:
            i += 1
        return '%s %d' % (name, i)

    def new_mode(self) -> None:
        FX = self._fx_mod()
        try:
            bv = self._chosen_base()
            chain = active_chain(self.chain)
            name = self._unique_name(FX.default_mode_name(self._short_base(bv), chain_label(chain, self.preset_name)))
            desc = ''
            if self.preset_name:
                desc = _fx().preset(self.preset_name)['description']
            # the gender of the base voice (the Gender box belongs to the selected voice; change it afterwards)
            gender = next((b['gender'] for b in FX.STOCK_BASES if self._same_base(
                FX.BaseVoice(b['kind'], b['mode_guid'], clsid=b.get('clsid')), bv)), None)
            m = self.cfg.add_mode(bv, chain=chain, name=name, gender=gender, description=desc, seed=self._seed(),
                                  extreme=True)
        except ValidationError as e:
            self.app.show_exception(e, 'adding the voice')
            return
        self.mode_sel = m.mode_guid
        self._dirty()
        self.app.set_status('added %s (TTSModeID %s)' % (m.name, m.mode_guid))

    def apply_mode_fields(self) -> None:
        m = self._mode()
        if m is None:
            return
        try:
            seed = int(float(self.mode_seed_var.get()))
        except ValueError:
            self.app.show_error('Variation must be a whole number from 0 to 4294967295.')
            return
        try:
            changes = dict(name=' '.join(self.mode_name_var.get().split()), base=self._chosen_base(),
                           gender=next((v for g, v in GENDERS if g == self.gender_var.get()), None),
                           description=self.desc_var.get().strip(), seed=seed)
            new = self.cfg.update_mode(m.mode_guid, extreme=True, **changes)
        except ValidationError as e:
            self.app.show_exception(e, 'changing the voice')
            return
        self.mode_sel = new.mode_guid
        self._dirty()

    def edit_mode_chain(self) -> None:
        m = self._mode()
        if m is None:
            return
        FX = self._fx_mod()
        if FX.is_wavesynth(m.chain):                # a Wave Synth voice is edited on its own page
            page = self.app.show_page('wavesynth')
            page.open_live_voice(m)
            return
        self.set_chain(m.chain, preset=None)
        self.notebook.select(self.tab_chain)
        self.app.set_status('Editing the chain of %s: press "Use chain from tab 1" on the Fantasia X voices tab to '
                            'store it.' % m.name)

    def use_editor_chain(self) -> None:
        m = self._mode()
        if m is None:
            return
        try:
            self.cfg.update_mode(m.mode_guid, extreme=True, chain=active_chain(self.chain))
        except ValidationError as e:
            self.app.show_exception(e, 'storing the chain')
            return
        self._dirty()
        self.app.set_status('%s now uses: %s' % (m.name, chain_label(self.chain)))

    def add_wavesynth_voice(self, voice: Dict[str, Any], voice_name: str = '', mode_guid: Optional[str] = None):
        """A Wave Synth voice as a Fantasia X voice (the Wave Synth page's Live in MS Agent…): the voice of
        ``mode_guid`` gets the new settings (its name and TTSModeID stay, so MS Agent characters keep it), else
        a new one is added. Shows it on the Fantasia X voices tab; returns the mode (None on a problem)."""
        FX = self._fx_mod()
        try:
            old = None
            if mode_guid:
                try:
                    old = self.cfg.mode(mode_guid)
                except KeyError:
                    old = None
            if old is not None:
                m = self.cfg.update_mode(old.mode_guid, extreme=True, **self._wavesynth_changes(old, voice))
            else:
                from ... import wavesynth as W
                reader = dict(W.READERS)[W.validate(voice)['reader']]
                vn = (voice_name or '').strip() or 'My voice'
                # a voice once made live (and removed from the list since) keeps its name
                name = self._unique_name(vn if vn.lower().startswith('wave synth:') else
                                         'Wave Synth: %s (%s)' % (vn, reader))
                m = self.cfg.add_wavesynth(voice, voice_name, name=name)
        except (ValidationError, KeyError) as e:
            self.app.show_exception(e, 'adding the Wave Synth voice')
            return None
        self.mode_sel = m.mode_guid
        self._dirty()
        self.notebook.select(self.tab_modes)
        return m

    def _wavesynth_changes(self, old: Any, voice: Dict[str, Any]) -> Dict[str, Any]:
        """What a Fantasia X voice made from a Wave Synth voice gets when its settings change: the chain, the
        description made from them (unless written by hand) and, with another reader, that reader and the parts
        of the name and the gender that came from the old one. The TTSModeID stays."""
        FX = self._fx_mod()
        from ... import wavesynth as W
        v = W.validate(voice)
        new = FX.stock_base(v['reader'])
        ch: Dict[str, Any] = {'chain': FX.wavesynth_chain(v)}
        if (old.description or '').startswith('Wave Synth voice, read by') or not old.description:
            ch['description'] = 'Wave Synth voice, read by %s: %s' % (new['label'], W.describe(v))
        was = next((FX.stock_base(k) for k, _ in W.READERS
                    if FX.stock_base(k)['mode_guid'].upper() == (old.base.mode_guid or '').upper()), None)
        if was is None or was['key'] != new['key']:
            ch['base'] = FX.BaseVoice(new['kind'], new['mode_guid'])
            if was is not None and old.name.endswith(' (%s)' % was['label']):
                name = old.name[:-len(' (%s)' % was['label'])] + ' (%s)' % new['label']
                taken = {m.name.lower() for m in self.cfg.modes if m.mode_guid != old.mode_guid}
                if name.lower() not in taken:
                    ch['name'] = name
            if was is None or old.gender == was['gender']:
                ch['gender'] = new['gender']
        return ch

    def remove_mode(self) -> None:
        m = self._mode()
        if m is None:
            return
        if not self.app.ask_yes_no('Remove voice', 'Remove %s from the list?\n\nMS Agent programs that use its '
                                                   'TTSModeID will lose it after the next install.' % m.name):
            return
        self.cfg.remove_mode(m.mode_guid)
        self.mode_sel = None
        self._dirty()

    def restore_starter(self) -> None:
        FX = self._fx_mod()
        try:
            starter = FX.starter_config()
        except ValidationError as e:
            self.app.show_exception(e, 'making the starter voices')
            return
        added = 0
        for m in starter.modes:
            names = {x.name.lower() for x in self.cfg.modes}
            if m.name.lower() in names or any(_same_guid(x.mode_guid, m.mode_guid) for x in self.cfg.modes):
                continue
            self.cfg.modes.append(m)
            added += 1
        if added:
            self._dirty()
        self.app.set_status('added %d starter voice%s' % (added, '' if added == 1 else 's'))

    def start_empty(self) -> None:
        if self.cfg.modes and not self.app.ask_yes_no('Start empty', 'Remove all %d voices from the list? (Nothing '
                                                                     'is saved until you press Save.)'
                                                      % len(self.cfg.modes)):
            return
        self.cfg.modes = []
        self.mode_sel = None
        self._dirty()

    def revert_config(self) -> None:
        if self.cfg_dirty and not self.app.ask_yes_no('Revert', 'Throw away the unsaved changes of the Fantasia X '
                                                                'voices?'):
            return
        path = self.cfg.path if self.cfg is not None else None
        FX = self._fx_mod()
        try:
            cfg = FX.load_config(path) if path and os.path.isfile(path) else FX.load_config()
        except (ValidationError, OSError) as e:
            self.app.show_exception(e, 'reading FantasiaX.json')
            return
        self._load_config(cfg)
        self.app.update_title()

    def _needs_extreme_ok(self, what: str) -> bool:
        """True when the voices can be saved/installed: values past the recommended ranges need extreme mode
        and one confirmation (effect values never crash an engine: the C library clamps them)."""
        if not self.cfg.problems(extreme=False):
            return True
        if self.cfg.problems(extreme=True):
            return True                                  # real problems: the library call reports them
        if not limits.extreme():
            self.app.show_error('Some effect values are outside the recommended ranges. Turn on View > Extreme values '
                                'to %s them, or bring them back into range.' % what,
                                problems=self.cfg.problems(extreme=False))
            return False
        return self.app.ask_yes_no('Extreme values', 'Some voices use effect values outside the recommended ranges '
                                                     '(they may clip or sound broken in MS Agent). %s anyway?'
                                   % what.capitalize())

    def save_config(self) -> bool:
        if not self._needs_extreme_ok('save'):
            return False
        FX = self._fx_mod()
        try:
            path = FX.save_config(self.cfg, extreme=limits.extreme())
        except (ValidationError, OSError) as e:
            self.app.show_exception(e, 'saving FantasiaX.json')
            return False
        self.cfg_dirty = False
        self._refresh_modes()
        self.app.update_title()
        self.app.set_status('saved %d Fantasia X voices to %s' % (len(self.cfg.modes), path))
        return True

    def write_scripts(self) -> None:
        FX = self._fx_mod()
        if not self.cfg.modes:
            self.app.show_error('There are no voices to install: add one first.')
            return
        if self.cfg_dirty and not self.save_config():
            return
        if not self._needs_extreme_ok('install'):
            return
        from ... import paths
        try:
            default = os.path.join(paths.work_dir(), 'fantasiax')
        except OSError:
            default = None
        out = self.app.ask_directory(title='Folder for Install-FantasiaX.ps1 and Uninstall-FantasiaX.ps1',
                                     initialdir=default)
        if not out:
            return
        self._write_fx_scripts(FX, self.cfg, out, limits.extreme(), 0)

    def _write_fx_scripts(self, FX: Any, cfg: Any, out: str, ext: bool, confirm_crash: int) -> None:
        """Plan the install and write the scripts in a worker. A plan refused only because a base engine holds
        values known to crash it is made again after two explicit confirmations (ROADMAP D.3, as on Character
        Voices and Build & Install)."""

        def work(job):
            job.progress(None, 'checking FantasiaX.dll (built on first use)')
            FX.dll_path(build=True)
            # the laughing / crying styles need their voice's syllable kit: rendered once per voice
            # (about ten seconds), then copied by the install
            try:
                FX.ensure_kits(cfg, progress=lambda d, t: job.progress(
                    d / float(t or 1), 'recording the voices\' syllables for the laughs and sobs (once per voice): '
                                       '%d of %d' % (d, t)))
            except (VoiceForgeError, OSError) as e:      # the plan then warns about each voice without a kit
                job.progress(None, 'no syllable kits: %s' % e)
            job.progress(None, 'planning the install')
            plan = FX.plan_install(cfg, extreme=ext, confirm_crash=confirm_crash)
            if not plan.ok:
                crash = [m for m in plan.errors if is_crash_error(m)]
                return {'plan': plan, 'crash': crash, 'findings': FX.crash_findings(cfg) if crash else []}
            job.progress(None, 'writing the scripts')
            inst, uninst, plan = FX.write_scripts(cfg, out_dir=out, extreme=ext, confirm_crash=confirm_crash, kits=False)
            return {'plan': plan, 'inst': inst, 'uninst': uninst}

        def done(res) -> None:
            plan = res['plan']
            if 'inst' not in res:
                crash = res['crash']
                if crash and len(crash) == len(plan.errors) and not confirm_crash:
                    if self.app.confirm_crash('This set of Fantasia X voices', res['findings'] or crash):
                        self._write_fx_scripts(FX, cfg, out, ext, limits.CRASH_CONFIRMATIONS)
                        return
                    self.plan_panel.set('No script was written: a base voice uses values known to crash the original '
                                        'engine, and installing it was not confirmed twice.\n\n%s'
                                        % '\n'.join('• ' + f for f in (res['findings'] or crash)))
                    return
                self.plan_panel.set('The install cannot be planned, so no script was written:\n\n%s'
                                    % '\n'.join('• ' + e for e in plan.errors))
                self.app.show_error('The Fantasia X install cannot be planned: %s' % plan.errors[0],
                                    problems=plan.errors)
                return
            inst, uninst = res['inst'], res['uninst']
            lines = ['Written (not run):', '  ' + inst, '  ' + uninst, '',
                     'To install: open PowerShell as administrator and run', '  powershell -NoProfile -ExecutionPolicy '
                     'Bypass -File "%s"' % inst, 'then restart the programs that use MS Agent.', '',
                     plan.describe()]
            if confirm_crash:
                lines.insert(3, '  (you confirmed twice: a base voice uses values known to crash the original engine)')
            self.plan_panel.set('\n'.join(lines))
            self._engine_status()
            self.app.set_status('wrote %s and %s' % (os.path.basename(inst), os.path.basename(uninst)))
        self.app.run_job('writing the Fantasia X install scripts', work, done)

    def preview_mode(self) -> None:
        m = self._mode()
        if m is None:
            return
        FX = self._fx_mod()
        mode = copy.deepcopy(m)
        text = self._text()

        def work(job):
            job.progress(None, 'speaking through Fantasia X')
            return FX.preview(mode, text)

        def done(res) -> None:
            pcm, rate = res
            self.app.play(pcm, rate)
            self.app.set_status('%s: %.1f s through FantasiaX.dll' % (mode.name, len(pcm) / float(rate)))
        self.app.run_job('previewing %s' % m.name, work, done, busy=[self.mode_preview_btn])

    def test_mode_in_agent(self) -> None:
        m = self._mode()
        if m is None:
            return
        ok, why = self.agent_state_now()
        if not ok:
            self.app.show_error('MS Agent is not available: %s.' % why)
            return
        from ...agent import msagent
        from ...install import LH_VOICES
        char = self.mode_char_var.get().strip() or 'Merlin'
        lang = 1033
        for code, (langid, _l, f_clsid, m_clsid) in LH_VOICES.items():
            if str(m.base.mode_guid).upper() in (f_clsid.upper(), m_clsid.upper()):
                lang = langid
        text, guid = strip_tags(self._text()), m.mode_guid
        try:
            fx_installed = FX_installed()
        except Exception:                               # noqa: BLE001 - a registry read that failed
            fx_installed = None
        if fx_installed is None:
            # MS Agent only knows modes of an installed Fantasia X; say so instead of starting it to fail
            self.app.show_error(agent_mode_failure(m.name, None, None))
            return

        def work(job):
            job.progress(None, '%s is speaking with %s' % (char, m.name))
            return msagent.speak(char, text=text, tts_mode_guid=guid, language=lang, timeout=agent_timeout(10),
                                 cancel=lambda: job.cancelled)

        def done(r) -> None:
            if not r.ok:
                self.app.show_error(agent_mode_failure(m.name, r.error, fx_installed), details=r.stderr or '')
                return
            self.app.set_status('%s spoke with %s' % (char, m.name))
            why = self._wavesynth_live_problem(m)
            if why:
                self.app.show_error('%s spoke, but %s' % (char, why))
        self.app.run_job('testing %s in MS Agent' % m.name, work, done, busy=[self.test_mode_btn])

    def _wavesynth_live_problem(self, m: Any) -> str:
        """Why MS Agent speaks the Wave Synth voice ``m`` with its reader's own voice (or older settings): the
        installed Fantasia X, its FantasiaX.json, the reader's build; '' when nothing is known to be wrong."""
        FX = self._fx_mod()
        if not FX.is_wavesynth(m.chain):
            return ''
        try:
            why = FX.agent_problem(m) or FX.wavesynth_reader_problem(m.base, self.cfg.base_dir() if self.cfg else None)
        except (VoiceForgeError, OSError, ValueError):
            return ''
        return why

    def _copy(self, text: str, what: str) -> None:
        if text:
            copy_text(self, text)
            self.app.set_status('copied %s' % what)

    # ------------------------------------------------------------------ shortcuts
    def save_shortcut(self) -> None:
        if str(self.notebook.select()) == str(self.tab_modes):
            self.save_config()
        else:
            self.save_chain()

    def open_shortcut(self) -> None:
        self.open_chain()                              # the voice has its own Open .vce… button
