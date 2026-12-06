"""VoiceForge effects: one effect model, two implementations (ARCHITECTURE.md section 10).

This package is the numpy reference, used for offline renders, previews and on any OS. The same
effects run live inside Fantasia X through the streaming C99 library
``tools/fantasiax/fxdsp`` (same JSON chains, same seeds, a constant reported latency); the parity
tests feed both the same input and require matching output.

    >>> from voiceforge import fx
    >>> out = fx.apply(pcm, 22050, [{'effect': 'vibrato', 'depth': 50, 'rate': 5.5}])
    >>> out = fx.apply(pcm, 22050, fx.preset_chain('Robot monotone in A'))
    >>> out = fx.apply(pcm, 22050, fx.preset_chain('Funeral singer'), events=fx.events_from_render(result))

* :data:`EFFECTS` - ``name -> EffectSpec`` (params with ``key, label, min, max, default, unit, help,
  extreme_min, extreme_max``, ``live`` flag); :data:`PRESETS` - ``name -> {chain, description, events}``;
* :func:`apply` - int16 in, int16 out; the same length unless the chain has an emotion style
  (Laughter, and the non-classic styles of Hysterical, Crying and Deranged make the line longer:
  :func:`apply_ex` also returns the position map that moves events and bookmarks);
* :func:`pitch_track`, :func:`psola`, :func:`time_stretch` - the tracker and PSOLA, also for
  singing (voiceforge.sing) and other modules;
* :func:`chain_to_json` / :func:`chain_from_json` - the JSON the C library and FantasiaX.json use;
* :func:`latency` - the constant look-ahead of the streaming C chain;
* :func:`events_from_render` - word/phone events from an engine render (steer sing, boing,
  deranged, hysterical, crying).
"""
from __future__ import annotations

import json
import logging
from typing import Any, Iterable, Optional, Sequence

import numpy as np

from .compiler import chain_latency, compile_chain
from .events import (EV_MARK, EV_PHONE, EV_SENTENCE, EV_SYLLABLE, EV_TEXT, EV_WORD, Event, events_from_render, is_vowel,
                     normalize_events)
from .music import bake_notes, melody_names, resolve_melody
from .pitch import pitch_track, psola, psola_latency, time_stretch
from .presets import PRESETS, preset, preset_chain, preset_names
from .spec import EFFECTS, NOTE_NAMES, SCALES, EffectSpec, ParamSpec, effect_name, validate_chain, validate_effect
from .stages import Ctx
from . import emotion
from .emotion import EmotionStage, Kit, PosMap

log = logging.getLogger('voiceforge.fx')

__all__ = ['EFFECTS', 'PRESETS', 'EffectSpec', 'ParamSpec', 'apply', 'apply_ex', 'apply_float', 'pitch_track', 'psola',
           'emotion', 'Kit', 'PosMap', 'changes_length', 'text_of_events',
           'time_stretch', 'chain_to_json', 'chain_from_json', 'validate_chain', 'validate_effect', 'latency',
           'events_from_render', 'normalize_events', 'preset', 'preset_chain', 'preset_names', 'describe_chain',
           'melody_names', 'resolve_melody', 'EV_MARK', 'EV_TEXT', 'EV_WORD', 'EV_PHONE', 'EV_SYLLABLE',
           'EV_SENTENCE', 'NOTE_NAMES', 'SCALES', 'JSON_VERSION']

JSON_VERSION = 1


def _to_float(pcm: np.ndarray) -> np.ndarray:
    a = np.asarray(pcm)
    if a.ndim != 1:
        raise ValueError('effects need mono audio (a 1-D array)')
    if a.dtype == np.int16:
        return a.astype(np.float64) / 32768.0
    if np.issubdtype(a.dtype, np.integer):
        return np.clip(a, -32768, 32767).astype(np.float64) / 32768.0
    return a.astype(np.float64)


def to_int16(y: np.ndarray) -> np.ndarray:
    """Float (full scale 1.0) -> int16 exactly as the C library: ``floor(y*32768 + 0.5)``, clipped."""
    return np.clip(np.floor(np.asarray(y, dtype=np.float64) * 32768.0 + 0.5), -32768, 32767).astype(np.int16)


def _is_utterance(entry: Any) -> bool:
    try:
        e = validate_effect(entry, extreme=True)
    except Exception:
        return False
    return e.get('enabled') is not False and e['effect'] in emotion.STYLES and \
        emotion.is_utterance_style(e['effect'], e['style'])


def changes_length(chain: Sequence[dict]) -> bool:
    """True when ``chain`` has an emotion style (the output is longer than the input)."""
    return any(_is_utterance(e) for e in (chain or []))


def text_of_events(events: Iterable[Any]) -> str:
    """The text of the EV_TEXT events (what Fantasia X gets from the engine), joined."""
    return ' '.join(e.text for e in normalize_events(events) if e.type == EV_TEXT and e.text)


def apply_ex(x: np.ndarray, sr: int, chain: Sequence[dict], events: Optional[Iterable[Any]] = None, seed: int = 1,
             text: Optional[str] = None, kit: Any = None) -> tuple[np.ndarray, PosMap]:
    """:func:`apply_float` that also returns the position map (input sample -> output sample).

    The chain runs in parts: the streaming stages before an emotion style, the style itself (the
    whole utterance, longer output), then the rest of the chain on the longer signal with the
    events moved through the map. ``text`` (default: the EV_TEXT events) lets the styles find the
    phrase breaks; ``kit`` (a :class:`Kit` or the path of a .vfkit file) gives them the base voice's
    own syllables (without it they use the line's longest vowel)."""
    sr = int(sr)
    seed &= 0xFFFFFFFF
    chain = list(chain or [])
    evs = normalize_events(events)
    txt = text if text is not None else (text_of_events(evs) or None)
    y = np.asarray(x, dtype=np.float64)
    pmap = PosMap.identity(len(y))
    start = 0
    for i in range(len(chain) + 1):
        if i < len(chain) and not _is_utterance(chain[i]):
            continue
        part = chain[start:i]
        if part:
            n = len(y)
            for st in compile_chain(part, sr, seed, evs, eff_base=start):
                y = st.run(y, Ctx(sr, seed, evs, txt, kit))
                if len(y) != n:                 # pragma: no cover - a stage broke the contract
                    raise AssertionError('stage %s changed the length' % st.describe())
        if i < len(chain):
            for st in compile_chain([chain[i]], sr, seed, evs, eff_base=i):
                y, m = st.perform(y, Ctx(sr, seed, evs, txt, kit))
                pmap = pmap.then(m)
                evs = normalize_events(m.move_events(evs))
        start = i + 1
    return y, pmap


def apply_float(x: np.ndarray, sr: int, chain: Sequence[dict], events: Optional[Iterable[Any]] = None,
                seed: int = 1, text: Optional[str] = None, kit: Any = None) -> np.ndarray:
    """Like :func:`apply` on a float signal (full scale 1.0); returns float (unclipped)."""
    return apply_ex(x, sr, chain, events, seed, text, kit)[0]


def apply(pcm: np.ndarray, sr: int, chain: Sequence[dict], events: Optional[Iterable[Any]] = None,
          seed: int = 1, text: Optional[str] = None, kit: Any = None) -> np.ndarray:
    """Run an effect ``chain`` over mono ``pcm`` (int16, or float in [-1, 1]); returns int16 of
    the same length (longer with an emotion style: see :func:`apply_ex` for the position map).

    * ``chain``: list of ``{'effect': name, param: value, ...}`` (missing params take their
      defaults; ``'enabled': False`` skips an entry). Values may use the extreme range; outside it
      :class:`voiceforge.errors.ValidationError` is raised.
    * ``events``: engine events (see :func:`events_from_render`; dicts with ``type`` word/phone/
      syllable/mark, ``pos`` in samples and ``text``) that steer sing, boing, deranged, hysterical
      and crying; without them those effects use voiced onsets or an internal clock.
    * ``seed``: every random choice (noise, jitter, jumps, bubbles) derives from it; same seed,
      same output - also in the C library."""
    if len(np.asarray(pcm)) == 0:
        return np.zeros(0, dtype=np.int16)
    return to_int16(apply_float(_to_float(pcm), sr, chain, events, seed, text, kit))


def latency(chain: Sequence[dict], sr: int) -> int:
    """Samples of look-ahead the streaming C chain adds (Fantasia X shifts bookmarks by this)."""
    return chain_latency(list(chain or []), int(sr))


def describe_chain(chain: Sequence[dict], sr: int = 22050) -> list[str]:
    """Human-readable stage list (for logs and the GUI's details view)."""
    return ['%s (latency %d)' % (s.describe(), s.latency) for s in compile_chain(list(chain or []), int(sr))]


def chain_to_json(chain: Sequence[dict], indent: Optional[int] = None) -> str:
    """Serialise a chain for the C library / FantasiaX.json: every parameter written explicitly,
    melodies baked into ``notes``/``bpm`` (so the C side needs no melody library)."""
    full = [bake_notes(e) for e in validate_chain(list(chain or []), extreme=True)]
    return json.dumps(full, indent=indent, separators=None if indent else (',', ':'))


def chain_from_json(s: str, extreme: bool = True) -> list[dict]:
    """Parse and validate a chain from JSON (an array, or ``{"chain": [...]}``)."""
    data = json.loads(s)
    if isinstance(data, dict):
        data = data.get('chain', [])
    if not isinstance(data, list):
        raise ValueError('effect chain JSON must be an array')
    return validate_chain(data, extreme=extreme)
