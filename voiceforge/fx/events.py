"""Engine events (word / phone / syllable timings) and the trigger schedules they steer.

Event types are shared with the C library (``fxdsp.h``) and Fantasia X (``fxchain.h``):

====  ==============  ===========================================================================
code  name            meaning (``pos`` = input sample position, ``text`` = UTF-8 payload)
====  ==============  ===========================================================================
0     ``mark``        an engine bookmark / unit boundary placed before the next samples
1     ``text``        the text being spoken (with SAPI tags); informational
2     ``word``        a word starts; text = the word
3     ``phone``       a phone starts; text = ARPAbet name ('EH1') or IPA
4     ``syllable``    a syllable (sung note) starts; text optional
5     ``sentence``    a sentence starts
====  ==============  ===========================================================================

Event-driven effects (sing, boing, deranged, hysterical, crying) use a :class:`TriggerCursor`:
matching events fire triggers; until the first matching event is seen, an internal clock fires
them instead (``interval`` with seeded jitter). The cursor only looks at events with
``pos <= t``, so the streaming C chain, which receives events in stream order, makes the same
decisions as the offline numpy chain, which knows them all up front (section 10).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable, Optional, Sequence

import numpy as np

from . import rng

EV_MARK, EV_TEXT, EV_WORD, EV_PHONE, EV_SYLLABLE, EV_SENTENCE = 0, 1, 2, 3, 4, 5
EVENT_TYPES = {'mark': EV_MARK, 'bookmark': EV_MARK, 'text': EV_TEXT, 'word': EV_WORD, 'phone': EV_PHONE,
               'phoneme': EV_PHONE, 'visual': EV_PHONE, 'syllable': EV_SYLLABLE, 'note': EV_SYLLABLE,
               'sentence': EV_SENTENCE}

#: trigger sources (``TriggerCursor.match``)
MATCH_WORD = 1        # word events
MATCH_SYLLABLE = 2    # syllable events and phone events whose phone is a vowel
MATCH_AUTO = 3        # syllable sources once any was seen, word events before that

_ARPA_VOWELS = frozenset('AA AE AH AO AW AX AXR AY EH ER EY IH IX IY OW OY UH UW UX'.split())
_IPA_VOWELS = frozenset('aeiouyæɑɐɒəɘɚɛɜɝɞɤɨ'
                        'ɪɯɵøœɶɔʉʊʌʏ')
_IPA_SKIP = frozenset('ˈˌː ')   # stress and length marks, space


@dataclass(frozen=True)
class Event:
    """One normalised event: input sample ``pos``, ``type`` code, ``text``."""
    pos: int
    type: int
    text: str = ''


def is_vowel(text: str) -> bool:
    """True for a vowel phone: ARPAbet ('AY1', 'eh0') or IPA (first letter after stress marks).
    Mirrors ``fx_is_vowel`` in the C library."""
    if not text:
        return False
    s = text.strip()
    core = s.rstrip('012').upper()
    if core in _ARPA_VOWELS:
        return True
    for ch in s:
        if ch in _IPA_SKIP:
            continue
        return ch in _IPA_VOWELS
    return False


def normalize_events(events: Optional[Iterable[Any]]) -> list[Event]:
    """Accept events as dicts (``type``/``kind``, ``pos``/``sample``/``start``, ``text``/``word``/
    ``name``/``phone``), tuples ``(pos, type, text)`` or :class:`Event`; return them sorted by
    position (stable). Unknown types are dropped."""
    out: list[Event] = []
    for e in events or ():
        if isinstance(e, Event):
            out.append(e)
            continue
        if isinstance(e, (tuple, list)):
            pos, typ = e[0], e[1]
            text = e[2] if len(e) > 2 else ''
        elif isinstance(e, dict):
            typ = e.get('type', e.get('kind'))
            pos = next((e[k] for k in ('pos', 'sample', 'start', 'sample_pos') if e.get(k) is not None), None)
            text = next((e[k] for k in ('text', 'word', 'name', 'phone', 'syllable') if e.get(k)), '')
        else:
            raise TypeError('an event must be a dict, a (pos, type, text) tuple or an Event')
        if isinstance(typ, str):
            typ = EVENT_TYPES.get(typ.strip().lower())
        if typ is None or pos is None:
            continue
        typ = int(typ)
        if not 0 <= typ <= 5:
            continue
        out.append(Event(int(pos), typ, str(text or '')))
    out.sort(key=lambda ev: ev.pos)
    return out


def _matches(match: int, ev: Event) -> int:
    """0 = no; 1 = syllable source; 2 = word source."""
    if ev.type == EV_SYLLABLE or (ev.type == EV_PHONE and is_vowel(ev.text)):
        return 1 if match in (MATCH_SYLLABLE, MATCH_AUTO) else 0
    if ev.type == EV_WORD and match in (MATCH_WORD, MATCH_AUTO):
        return 2
    return 0


class TriggerCursor:
    """Streaming trigger schedule (C: ``fx_sched``).

    * ``match``: which events fire (:data:`MATCH_WORD`, :data:`MATCH_SYLLABLE`, :data:`MATCH_AUTO`);
    * ``interval``: clock period in samples (<= 0: no clock), ``jitter`` 0..1 relative jitter of each
      clock period (``uniform(seed, stream(eff, P_SCHED), k)``);
    * ``min_gap``: an event closer than this (samples) to the previous trigger is ignored;
    * ``clock_start``: time of the first clock trigger.

    :meth:`advance` (t non-decreasing) fires every trigger with time <= t and returns the newest
    ``(time, index)`` or None. ``index`` counts all triggers (clock and events) from 0 and keys the
    random choices an effect makes per trigger."""

    def __init__(self, events: Sequence[Event], match: int, interval: float, jitter: float, seed: int,
                 strm: int, min_gap: float = 0.0, clock_start: float = 0.0):
        self.events = events
        self.match = match
        self.interval = float(interval)
        self.jitter = float(jitter)
        self.seed = seed
        self.stream = strm
        self.min_gap = float(min_gap)
        self.ev_i = 0
        self.seen_any = False      # a matching event was seen: the clock stops
        self.seen_syl = False      # MATCH_AUTO: a syllable source was seen: words are ignored
        self.next_clock = float(clock_start) if self.interval > 0 else math.inf
        self.clock_k = 0
        self.count = 0
        self.last_time = -math.inf
        self.last_index = -1

    def _fire(self, t: float) -> None:
        self.last_time = t
        self.last_index = self.count
        self.count += 1

    def advance(self, t: float) -> Optional[tuple[float, int]]:
        evs = self.events
        while True:
            ev = None
            while self.ev_i < len(evs):
                cand = evs[self.ev_i]
                kind = _matches(self.match, cand)
                if kind == 0 or (kind == 2 and self.seen_syl):
                    self.ev_i += 1
                    continue
                ev = cand
                break
            clock = self.next_clock if not self.seen_any else math.inf
            if ev is not None and ev.pos <= t and ev.pos <= clock:
                self.ev_i += 1
                self.seen_any = True
                if _matches(self.match, ev) == 1 and self.match == MATCH_AUTO:
                    self.seen_syl = True
                if self.count == 0 or ev.pos - self.last_time >= self.min_gap:
                    self._fire(float(ev.pos))
            elif clock <= t:
                self._fire(clock)
                u = rng.uniform(self.seed, self.stream, self.clock_k)
                self.clock_k += 1
                self.next_clock = clock + self.interval * (1.0 + self.jitter * (2.0 * u - 1.0))
            else:
                break
        if self.last_index < 0:
            return None
        return self.last_time, self.last_index


def trigger_list(events: Sequence[Event], match: int, interval: float, jitter: float, seed: int, strm: int,
                 min_gap: float, t_end: float, clock_start: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
    """All triggers with time <= ``t_end``: ``(times, indices)`` (vectorised use by sample stages)."""
    cur = TriggerCursor(events, match, interval, jitter, seed, strm, min_gap, clock_start)
    times, idx = [], []
    orig_fire = cur._fire

    def rec(t: float) -> None:
        times.append(t)
        idx.append(cur.count)
        orig_fire(t)
    cur._fire = rec  # type: ignore[assignment]
    cur.advance(t_end)
    return np.asarray(times, dtype=np.float64), np.asarray(idx, dtype=np.int64)


def last_trigger(times: np.ndarray, n: np.ndarray) -> np.ndarray:
    """For each sample time in ``n``, the index into ``times`` of the newest trigger <= n (-1: none)."""
    return np.searchsorted(times, n, side='right') - 1


# ---------------------------------------------------------------------------------------------
# events from engine renders
# ---------------------------------------------------------------------------------------------
def events_from_render(result: Any, phones: bool = True, words: bool = True) -> list[dict]:
    """Effect events from a render result: a :class:`voiceforge.engines.sapi4.RenderResult` or a
    :class:`voiceforge.tv.render.TruVoiceRender` rendered with ``events=True`` (MS renders with
    ``dump_segments=True`` give exact ARPAbet phone names), or a timeline dict/list with
    ``words``/``phones``/``syllables`` entries carrying ``start``/``sample`` positions."""
    out: list[dict] = []
    if isinstance(result, (list, tuple)):
        return [dict(e) for e in result]
    if isinstance(result, dict):
        for key, typ in (('words', 'word'), ('phones', 'phone'), ('syllables', 'syllable'), ('notes', 'syllable')):
            for e in result.get(key) or ():
                pos = next((e[k] for k in ('sample', 'start', 'pos') if e.get(k) is not None), None)
                if pos is not None:
                    out.append({'type': typ, 'pos': int(pos), 'text': e.get('text') or e.get('word') or e.get('name') or ''})
        return out
    from ..engines import sapi4
    if words:
        for w in sapi4.word_timings(result):
            out.append({'type': 'word', 'pos': int(w['sample']), 'text': w.get('word') or ''})
    if phones:
        if not hasattr(result, 'segments'):      # TruVoiceRender: events only
            from types import SimpleNamespace
            result = SimpleNamespace(events=result.events, segments=None, rate=result.rate)
        ph = sapi4.phone_timings(result) if getattr(result, 'events', None) else []
        for p in ph:
            name = p.get('name') or ''
            if name.upper().startswith('SIL'):
                continue
            # segment-dump phones are ARPAbet ('EH0'); Visual-event phones carry the engine's own
            # letter, so their IPA character is what is_vowel can classify
            text = name if 'unit' in p else (p.get('ipa') or name)
            if text.strip():
                out.append({'type': 'phone', 'pos': int(p['start']), 'text': text})
    out.sort(key=lambda e: e['pos'])
    return out
