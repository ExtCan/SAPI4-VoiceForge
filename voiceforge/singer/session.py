"""The singing: what the singer does with each note FL Studio sends.

Times are plugin samples. The plugin reports a **lookahead** ``L`` (latency) to FL Studio, so a note whose
note-on comes at sample ``t`` must sound (its vowel, on the beat) at ``t + L``; its consonants start a little
before. While FL Studio is stopped, notes you play sound a shorter, fixed time later (``live_lead``).

For each note-on the session either

* finds it already planned (a learned phrase is playing and the note came as expected: nothing to do), or
* starts the learned phrase it belongs to, rendered whole in the background (from the second time through), or
* sings it the first-time way: it renders the note with the one before it (a **window**), the new note as long
  as the score says or as long as a first guess, and splices that into what is planned (:mod:`.schedule`).

When a note ends differently than planned (sooner, later, or a planned note never comes) the same window
rendering puts it right. Every note heard while FL Studio plays is learned (:mod:`.score`); each complete
learned phrase is rendered whole in the background (a worker, :mod:`.worker`) for the next time.

A loop (FL Studio jumping back, between two blocks or inside one) does not stop the singing: the note after the
jump is sung on from the one before it, and the phrase that ends at the loop's end is learned. Notes are keyed
by (tick, play), so the same notes coming round again are new notes.

The lookahead is 'auto' by default: :meth:`Session.warm` measures what the voice needs on this computer (the
lyrics' longest run of consonants between two vowels, and how long a first-time note takes to render); after a
play with a late note it grows one step.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ..errors import VoiceForgeError
from .lyrics import Item, Lyrics
from .schedule import END_GUARD, Edit, Schedule, crossfade_weights, edit_for, merged_notes, plan_splice
from .score import TICKS, Phrase, Score, tick_of
from .takes import Spec, Take, TakeNote, render_take, warm_words
from . import voices as V

log = logging.getLogger('voiceforge.singer.session')

__all__ = ['Session', 'Event', 'Heard', 'Edit', 'DEFAULTS', 'LATENCIES']

#: plugin settings (besides voice, lyrics and the singing parameters of :data:`voiceforge.sing.render.PARAMS`)
DEFAULTS: Dict[str, Any] = {
    'latency': 'auto',       # lookahead (s), or 'auto': as short as the voice allows on this PC
    'phrase_gap': 0.3,       # s of silence that ends a phrase
    'run_out': 'repeat',     # when the notes outnumber the syllables: 'repeat' | 'vowel' | 'silent'
    'live_lead': 0.25,       # s from a note-on to its beat while FL Studio is stopped
}
#: lookahead choices offered by the plugin (s)
LATENCIES = (0.25, 0.5, 0.75, 1.0, 1.5)
#: 'auto' lookahead: the shortest of LATENCIES (from 0.5 s) that leaves time for the longest run of consonants
#: between two of the lyrics' vowels (the singer must know a note ends before the consonants that end it), the
#: render of a first-time note (x AUTO_FACTOR: other programs and FL Studio itself take the processor too) and
#: AUTO_SPARE; one step longer after a play with a note sung AUTO_LATE_MS or more late
AUTO_FACTOR, AUTO_SPARE, AUTO_LATE_MS = 2.5, 0.10, 20
#: the warm-up sings every word of the lyrics once (up to WARM_SYLLABLES syllables), each syllable a note of
#: WARM_NOTE s with WARM_REST s of silence after it, to measure its consonants as long as they can be (a note
#: twice as long as its consonants does not squeeze them; the silence leaves room for the next one's onset)
WARM_NOTE, WARM_REST, WARM_SYLLABLES = 0.7, 0.8, 40
#: singing parameters the plugin passes on (all of :data:`voiceforge.sing.render.PARAMS` but these)
_NOT_PARAMS = ('lead_in', 'tail')
#: a planned note-on or note-off counts as on time within this (s)
TOL = 0.015
#: margin (s) between the newest time the singer knows of and the first sample an edit may change
MARGIN = 0.04
#: notes starting this close together (s) are a chord
CHORD = 0.010
#: live notes: the syllables start again after this long without a note (s)
LIVE_RESET = 3.0
#: a held note's first guess: this many beats, within these seconds (short: a long one takes longer to render;
#: a note held longer is extended as it goes)
GUESS_BEATS = 1.5
GUESS_RANGE = (0.4, 1.2)
#: each extension of a held note: this many beats, within these seconds
EXTEND_BEATS = 3.0
EXTEND_RANGE = (0.8, 2.0)
#: cross-fade when the transport stops (s): the plugin does the same
STOP_FADE = 0.01


@dataclass
class Event:
    """A note event of a block: ``kind`` 'on' | 'off', ``offset`` (samples into the block), ``pitch``, ``velocity``
    (1..127; a note-on with 0 is a note-off)."""
    kind: str
    offset: int
    pitch: int
    velocity: int = 100


@dataclass
class Heard:
    """A note that came: ``key`` ((its tick, the play it came in) while FL Studio plays: a loop sings the same
    tick again; else ('live', n)), ``onset`` and ``end`` (output samples; ``end`` None while held), ``rank`` (its
    syllable number), ``item`` (what it sings), ``guess`` (its length in samples from the learned score, when
    known)."""
    key: Any
    tick: Optional[int]
    pitch: int
    velocity: int
    onset: int
    end: Optional[int]
    rank: int
    item: Item
    live: bool
    guess: Optional[int] = None


def _params_of(d: Optional[dict]) -> Dict[str, Any]:
    from ..sing.render import PARAMS
    out: Dict[str, Any] = {}
    for p in PARAMS:
        k = p['key']
        if k in _NOT_PARAMS:
            continue
        v = (d or {}).get(k, p['default'])
        if k == 'transpose':
            try:
                v = int(round(float(v)))
            except (TypeError, ValueError):
                v = 0
        out[k] = v
    return out


class Session:
    """The singer of one plugin (module docstring).

    ``rate``: the plugin's sample rate. ``settings``: ``voice`` (a key of :mod:`.voices`), ``lyrics``, ``params``
    (singing parameters) and the keys of :data:`DEFAULTS`. ``state``: the plugin's saved state (the learned
    score). ``worker``: renders learned phrases (:mod:`.worker`; None = nobody does, every pass sings the
    first-time way). ``clock``: returns the newest plugin sample known (the server's reader updates it while a
    render runs)."""

    def __init__(self, rate: int, settings: Optional[dict] = None, state: Optional[dict] = None,
                 worker: Any = None, clock: Optional[Callable[[], int]] = None):
        self.rate = int(rate)
        self.worker = worker
        self.clock_fn = clock
        self.score = Score.from_dict((state or {}).get('score'))
        self.sched = Schedule()
        self.notes: List[TakeNote] = []
        self.now = 0
        self.playing = False
        self.offline = False
        self.tempo = 120.0
        self._ppq_end: Optional[float] = None
        self.span_tick = 0
        self.span_id = 0                   # grows at every start and jump (keys of notes: (tick, span_id))
        self._came_from: Optional[int] = None   # the song position (tick) the last jump came from
        self.heard_ticks: set = set()
        self.cur: Optional[Heard] = None
        self.cur_t = 0
        self.held: Dict[int, Heard] = {}
        self.phrase: List[Heard] = []
        self.live_n = 0
        self.live_count = 0
        self.live_last = -10 ** 12
        self.recent_lens: List[float] = []      # seconds of the last notes heard (guesses follow the song)
        self.need: set = set()
        self.out: List[Edit] = []
        self.cache: Dict[str, Take] = {}
        self.queued: Dict[str, int] = {}
        self._wanted: Dict[str, Tuple[Phrase, List[Spec]]] = {}
        self._wanted_version = -1
        self._wanted_rv = -1
        self._wanted_t = 0
        self._incomplete = False
        self.r_rate = 0.25                 # render seconds per second of sung window (learned)
        self._r_peak = 0.0                 # the slowest recent window render (s; it decays)
        self.auto_s = 0.5                  # the 'auto' lookahead (s): measured by warm(), raised after late notes
        self._lat_cur = 0.5                # the lookahead in use (s)
        self.window_s = 0.0                # what a first-time note took to render in warm() (s)
        self.lead_s = 0.0                  # the longest consonants-between-vowels of the lyrics (s, warm())
        self._late_play = 0                # late notes (>= AUTO_LATE_MS) since FL Studio started playing
        self._voice_problem = ''
        self._render_problem = ''
        self.stats: Dict[str, Any] = {'windows': 0, 'phrases_used': 0, 'late': 0, 'splices': {}, 'render_s': [],
                                      'errors': 0, 'phrase_renders': 0}
        self.settings: Dict[str, Any] = dict(DEFAULTS)
        self.voice_key = V.DEFAULT_VOICE
        self.lyrics = Lyrics('')
        self.params = _params_of(None)
        self.singer: Any = None
        self.source_hz: Optional[float] = None
        self._settings_key = ''
        self._range = ('', '')                  # (voice key, "C3 to G4")
        self.configure(settings or {})

    # ------------------------------------------------------------------ settings
    @property
    def latency_s(self) -> float:
        """The lookahead (s) the plugin reports to FL Studio. It changes only while FL Studio is stopped."""
        return self._lat_cur

    def _refresh_latency(self) -> None:
        if not self.playing:
            v = self.settings['latency']
            self._lat_cur = self.auto_s if v == 'auto' else float(v)

    @property
    def L(self) -> int:
        return int(round(self.latency_s * self.rate))

    @property
    def gap(self) -> float:
        return float(self.settings['phrase_gap'])

    def configure(self, settings: dict) -> None:
        """Change any of: voice, lyrics, params, latency, phrase_gap, run_out, live_lead. Learned phrases are
        rendered again in the background; the change is heard from the next note."""
        s = dict(settings or {})
        for k in DEFAULTS:
            if k in s and s[k] is not None:
                if k == 'latency':
                    v = s[k]
                    self.settings[k] = 'auto' if str(v).strip().lower() == 'auto' else \
                        min(max(float(v), LATENCIES[0]), LATENCIES[-1])
                else:
                    self.settings[k] = type(DEFAULTS[k])(s[k])
        if 'params' in s:
            self.params = _params_of(s.get('params'))
        if 'voice' in s and s['voice']:
            self.voice_key = str(s['voice'])
            self.singer = None
        if 'lyrics' in s or 'run_out' in s:
            text = s['lyrics'] if 'lyrics' in s else self.lyrics.text
            self.lyrics = Lyrics(text or '', run_out=self.settings['run_out'])
        self._load_voice()
        self._refresh_latency()
        key = json.dumps([self.voice_key, self.params, self.lyrics.text, self.settings['run_out'], self.rate,
                          self.source_hz], sort_keys=True, default=str)
        if key != self._settings_key:
            self._settings_key = key
            self._wanted_version = -1
            self._render_problem = ''

    @property
    def problems(self) -> List[str]:
        """What is wrong, for the plugin's status line (lyrics, voice, the last render)."""
        return [p for p in (self.lyrics.problem, self._voice_problem, self._render_problem) if p]

    def _load_voice(self) -> None:
        if self.singer is not None:
            return
        try:
            self.singer = V.resolve_voice(self.voice_key)
            self.source_hz = V.source_hz(self.voice_key)
            self._voice_problem = ''
        except (VoiceForgeError, OSError, ValueError) as e:
            log.warning('voice %s: %s', self.voice_key, e)
            self._voice_problem = 'voice %s: %s' % (self.voice_key, e)
            self.singer = None

    def warm(self, measure: bool = True) -> None:
        """Get the voice ready: TruVoice / TTS3000 speak the lyrics' words once (so the first notes are on time).
        With ``measure``, also what the 'auto' lookahead needs: every word is sung once (:meth:`_measure_lead`)
        and a first-time note is sung twice (it loads what the renderer keeps) and timed. That takes one to a
        few seconds: not while FL Studio plays."""
        if self.singer is None:
            return
        words = [it.word for it in self.lyrics.items if it.kind == 'syl' and it.word]
        try:
            warm_words(self.singer, words, self.source_hz)
            if not measure:
                return
            lead = self._measure_lead()
            specs = self._warm_specs(2, 0.5, held=1.2)
            params = dict(self.params, tail=0.1)
            render_take(self.singer, specs, params, self.rate, self.source_hz)
            take = render_take(self.singer, specs, params, self.rate, self.source_hz)
        except (VoiceForgeError, OSError, ValueError) as e:
            log.warning('warm-up: %s', e)
            return
        self.window_s = take.seconds
        self._r_peak = max(self._r_peak, take.seconds)
        self.lead_s = lead
        self.r_rate = max(0.05, take.seconds / ((specs[-1].end - specs[0].onset) / self.rate))
        need = lead + AUTO_FACTOR * take.seconds + MARGIN + AUTO_SPARE
        self.auto_s = next((x for x in LATENCIES if x >= 0.5 and x >= need - 1e-9), LATENCIES[-1])
        self._refresh_latency()

    def _sweet(self) -> int:
        try:
            info = V.voice_info(self.voice_key) or {}
        except (VoiceForgeError, OSError, ValueError, KeyError):
            info = {}
        return int(info.get('sweet') or 57)

    def _syllable_keys(self) -> List[Optional[Tuple[str, Tuple, int]]]:
        """For each item of the lyrics: (word, the phones of its syllables, which syllable) for a syllable, else
        None. A word sung twice has the same key both times."""
        items = self.lyrics.items
        keys: List[Optional[Tuple[str, Tuple, int]]] = [None] * len(items)
        i = 0
        while i < len(items):
            it = items[i]
            if it.kind != 'syl':
                i += 1
                continue
            j = i + 1
            while j < len(items) and items[j].kind == 'syl' and items[j].word is None \
                    and items[j].word_index == it.word_index:
                j += 1
            word = str(it.word or '').lower()
            phones = tuple(items[k].phones for k in range(i, j))
            for k in range(i, j):
                keys[k] = (word, phones, k - i)
            i = j
        return keys

    def _measure_lead(self) -> float:
        """The longest time (s) from the end of one of the lyrics' vowels to the next note's beat: the end of
        a syllable and the start of the next, sung between the two (plus the guard before a vowel's end). The
        singer must know a note ends that long before the next one sounds. Every word is sung once, each
        syllable on its own (WARM_NOTE, WARM_REST), and the pairs of the lyrics are added up from those."""
        items = self.lyrics.items
        keys = self._syllable_keys()
        if not any(keys):
            items = [Item('syl', ('L', 'AA1'), 'la', 'la', 0)]
            keys = [('la', (('L', 'AA1'),), 0)]
        pitch = self._sweet()
        specs: List[Spec] = []
        where: Dict[Tuple, int] = {}
        seen: set = set()
        t = 0.0
        i = 0
        while i < len(items):
            k = keys[i]
            if k is None or k[2] != 0 or (k[0], k[1]) in seen:
                i += 1
                continue
            n = len(k[1])
            if len(specs) + n > WARM_SYLLABLES:
                break
            seen.add((k[0], k[1]))
            for s in range(n):
                it = items[i + s]
                on = int(round(t * self.rate))
                where[(k[0], k[1], s)] = len(specs)
                specs.append(Spec(('lead', len(specs)), on, on + int(round(WARM_NOTE * self.rate)), pitch, 100,
                                  tuple(it.phones), it.label, it.word, it.word_index, False, True, True))
                t += WARM_NOTE + WARM_REST
            i += n
        take = render_take(self.singer, specs, self.params, self.rate, self.source_hz)
        g0 = int(END_GUARD * self.rate)
        ons: Dict[int, int] = {}
        coda: Dict[int, int] = {}
        for tn in take.notes:
            j = tn.key[1]
            ons[j] = max(0, tn.onset - tn.first)
            coda[j] = max(0, tn.end - tn.steady1) + max(int(tn.guard or 0), g0)
        on_max = max(ons.values(), default=0)
        coda_max = max(coda.values(), default=g0)

        def part(table: Dict[int, int], key: Optional[Tuple], default: int) -> int:
            j = where.get(key) if key is not None else None
            return table.get(j, default) if j is not None else default
        lead = 0
        prev: Optional[Tuple] = None
        for k, it in zip(keys, items):
            if it.kind == 'syl':
                if prev is not None:
                    lead = max(lead, part(coda, prev, coda_max) + part(ons, k, on_max))
                prev = k
            elif it.kind == 'skip':
                prev = None                      # a silent note: the next one starts after a rest
        if self.lyrics.run_out == 'repeat' and prev is not None:
            first = next((k for k in keys if k is not None), None)
            lead = max(lead, part(coda, prev, coda_max) + part(ons, first, on_max))
        if lead == 0:                            # one syllable: its own consonants
            lead = max(coda_max, on_max)
        return lead / self.rate

    def _warm_specs(self, count: int, each: float, held: Optional[float] = None) -> List[Spec]:
        """The lyrics' first ``count`` syllables (or 'la's), ``each`` seconds long; with ``held``, the last one
        is held on, its end not known (a first-time note as the singer meets it)."""
        pitch = self._sweet()
        out = []
        k = 0
        for r in range(4 * count):
            if len(out) >= count:
                break
            it = self.lyrics.item(r)
            if it.kind not in ('syl',) or not it.phones:
                if self.lyrics.syllables:
                    continue
                it = Item('syl', ('L', 'AA1'), 'la', 'la', r)
            on = int(round(k * each * self.rate))
            last = len(out) == count - 1
            end = on + int(round(((held if (held and last) else each)) * self.rate))
            out.append(Spec(('warm', k), on, end, pitch + (2 if k % 2 else 0), 100, tuple(it.phones), it.label,
                            it.word, it.word_index, False, not (held and last), True))
            k += 1
        return out

    # ------------------------------------------------------------------ messages
    def clock(self) -> int:
        t = self.now
        if self.clock_fn is not None:
            try:
                t = max(t, int(self.clock_fn()))
            except Exception:                    # noqa: BLE001 - a clock that fails is no clock
                pass
        return t

    def block(self, b: dict) -> None:
        """One block of the plugin: ``t`` (first sample), ``n`` (length), ``playing``, ``ppq`` (song position at
        ``t``, quarter notes), ``tempo``, ``offline`` and ``events`` (:class:`Event` or [kind, offset, pitch,
        velocity])."""
        t, n = int(b['t']), int(b.get('n') or 0)
        if t < self.now - self.rate:
            self._reset_time(t)                  # the plugin started counting again (it was reset)
        playing = bool(b.get('playing'))
        ppq = b.get('ppq')
        ppq = None if ppq is None else float(ppq)
        tempo = float(b.get('tempo') or self.tempo)
        self.offline = bool(b.get('offline'))
        if playing and not self.playing:
            self._start(t, ppq)
        elif not playing and self.playing:
            self._stop(t)
        elif playing and ppq is not None and self._ppq_end is not None:
            if abs(ppq - self._ppq_end) * 60.0 / max(tempo, 1e-3) > 0.02:
                self._jump(t, ppq, self._ppq_end)
        self.playing = playing
        self.tempo = tempo
        evs = [e if isinstance(e, Event) else Event(str(e[0]), int(e[1]), int(e[2]), int(e[3]) if len(e) > 3 else 100)
               for e in b.get('events') or []]
        evs.sort(key=lambda e: (e.offset, 0 if (e.kind == 'off' or e.velocity <= 0) else 1, -e.pitch))
        per = tempo / 60.0 / self.rate                    # quarter notes per sample
        # the block in pieces of steady song position: two when FL Studio's loop wraps inside it
        segs: List[Tuple[int, Optional[float]]] = [(0, ppq if playing else None)]
        loop = b.get('loop')
        if playing and ppq is not None and loop and n > 1:
            ls, le = float(loop[0]), float(loop[1])
            if le > ls and ppq < le - 1e-6 and ppq + n * per > le + 1e-6:
                w = min(max(int(round((le - ppq) / per)), 1), n - 1)
                segs = [(0, ppq), (w, ls)]
        for k, (a, p0) in enumerate(segs):
            z = segs[k + 1][0] if k + 1 < len(segs) else n + 1
            if k > 0:                                     # the loop wraps here
                cut = float(loop[1])
                self._passed(tick_of(cut))
                self._jump(t + a, p0, cut)
            for e in evs:
                if not a <= e.offset < z:
                    continue
                te = t + e.offset
                pe = p0 + (e.offset - a) * per if p0 is not None else None
                if e.kind == 'on' and e.velocity > 0:
                    self._note_on(te, e.pitch, e.velocity, pe)
                else:
                    self._note_off(te, e.pitch, pe)
        self.now = max(self.now, t if self.offline else t + n)
        if playing and ppq is not None:
            a, p0 = segs[-1]
            self._ppq_end = p0 + (n - a) * per
            self._passed(tick_of(self._ppq_end))
        else:
            self._ppq_end = None
        self._check()

    def _reset_time(self, t: int) -> None:
        self.sched = Schedule()
        self.sched.base = int(t)
        self.notes = []
        self.now = int(t)
        self.phrase, self.cur, self.held = [], None, {}
        self.need.clear()
        self.playing = False
        self._ppq_end = None
        self.live_last = -10 ** 12

    def forget(self) -> None:
        """Forget the learned notes."""
        self.score.clear()
        self.cache.clear()
        self._wanted_version = -1

    # ------------------------------------------------------------------ transport
    def _start(self, t: int, ppq: Optional[float]) -> None:
        self._late_play = 0
        self.phrase, self.cur, self.held = [], None, {}
        self.heard_ticks = set()
        self.span_tick = tick_of(ppq) if ppq is not None else 0
        self.span_id += 1

    def _stop(self, t: int) -> None:
        """FL Studio stopped: the plugin fades out and forgets what was planned; so does the singer."""
        self.sched.apply(Edit(t, int(STOP_FADE * self.rate), np.zeros(0, np.float32), 'stop'))
        self.sched.clear(t + int(STOP_FADE * self.rate))
        self.notes = []
        self.phrase, self.cur, self.held = [], None, {}
        self.heard_ticks = set()
        self.need.clear()
        self.live_count = 0
        if self._late_play and self.settings['latency'] == 'auto' and self.auto_s < LATENCIES[-1]:
            self.auto_s = next(x for x in LATENCIES if x > max(self.auto_s, self._lat_cur) + 1e-9)
            log.info('notes came late: lookahead %.2f s from now on', self.auto_s)
        self._late_play = 0
        self.playing = False
        self._refresh_latency()

    def _jump(self, t: int, ppq: float, came_from: Optional[float]) -> None:
        """The song position jumped (a loop, or you moved the playhead) at plugin sample ``t``, from song position
        ``came_from``: notes planned past the jump do not come and are taken out as they are missed; a jump back
        is remembered as a loop end (the phrase that ends there can be learned). The singing goes on as one phrase
        when the next note comes soon (a loop that sings on)."""
        if came_from is not None and ppq < came_from:
            self.score.add_cut(tick_of(came_from))
        self._came_from = tick_of(came_from) if came_from is not None else None
        self.heard_ticks = set()
        self.span_tick = tick_of(ppq)
        self.span_id += 1

    # ------------------------------------------------------------------ notes
    def _item(self, rank: int) -> Item:
        it = self.lyrics.item(rank)
        if it.kind != 'melisma':
            return it
        from ..sing.lyrics import split_syllable
        r = rank - 1
        while r >= 0:
            p = self.lyrics.item(r)
            if p.kind == 'syl':
                s = split_syllable(list(p.phones))
                v = s.nucleus[0] if s.nucleus else str(self.params.get('vowel') or 'AA1')
                return Item('melisma', (v,), '_', None, p.word_index)
            if p.kind != 'melisma':
                break
            r -= 1
        return Item('vowel')

    def _note_on(self, te: int, pitch: int, vel: int, pe: Optional[float]) -> None:
        if self.cur is not None and te - self.cur_t <= CHORD * self.rate:
            if pitch <= self.cur.pitch:
                return                           # a lower note of a chord: the top note sings
            self.cur.pitch = pitch               # a higher one: it takes over
            if self.cur.tick is not None and self.playing:
                self.score.note_on(self.cur.tick, pitch, vel, self.tempo)
            self.held = {k: h for k, h in self.held.items() if h is not self.cur}
            self.held[pitch] = self.cur
            self.need.add('on')
            return
        lead = self.L if self.playing else int(float(self.settings['live_lead']) * self.rate)
        onset = te + lead
        guess = None
        if self.playing and pe is not None:
            tick = tick_of(pe)
            i, changed = self.score.note_on(tick, pitch, vel, self.tempo)
            sc = self.score.notes[i]
            self.heard_ticks.add(sc.tick)
            key, tick, rank = (sc.tick, self.span_id), sc.tick, i
            end = self.score.sung_end(i)
            if not changed and sc.length is not None and end is not None:
                guess = int(round(sc.seconds(end - sc.tick) * self.rate))
            live = False
        else:
            if te - self.live_last > LIVE_RESET * self.rate:
                self.live_count = 0
            self.live_n += 1
            key, tick, rank, live = ('live', self.live_n), None, self.live_count, True
            self.live_count += 1
        h = Heard(key, tick, int(pitch), int(vel), onset, None, rank, self._item(rank), live, guess)
        if self.cur is not None:
            self._end(self.cur, te, by_next=True)
        last = self.phrase[-1] if self.phrase else None
        if last is None or last.live != live or onset - (last.end if last.end is not None else onset) \
                >= self.gap * self.rate:
            self.phrase = []
        self.phrase = self.phrase[-16:] + [h]
        self.cur, self.cur_t = h, te
        self.held[int(pitch)] = h
        if live:
            self.live_last = te
        if self._match_on(h) or self._match_skip(h):
            return
        if not live and self._start_phrase(h):
            return
        self.need.add('on')

    def _note_off(self, te: int, pitch: int, pe: Optional[float]) -> None:
        h = self.held.pop(int(pitch), None)
        if h is None:
            return
        if self.playing and pe is not None and h.tick is not None:
            off = tick_of(pe)
            if isinstance(h.key, tuple) and h.key[1] != self.span_id:
                off = self._came_from            # it ended where the song jumped (a loop's end)
            if off is not None and off > h.tick:
                self.score.note_off(h.tick, off)
        if h is self.cur:
            self._end(h, te, by_next=False)
            self.cur = None
            if h.live:
                self.live_last = te

    def _end(self, h: Heard, te: int, by_next: bool) -> None:
        """``h`` stops sounding at ``te`` (its note-off, or the next note): fine if planned so, else re-plan."""
        lead = self.L if not h.live else int(float(self.settings['live_lead']) * self.rate)
        h.end = te + lead
        if h.item.kind == 'skip':
            return                               # a silent note: its end changes nothing
        self.recent_lens = (self.recent_lens + [(h.end - h.onset) / self.rate])[-8:]
        tn = self._planned(h.key)
        if tn is not None and tn.known and abs(tn.end - h.end) <= TOL * self.rate:
            tn.off_ok = True
            return
        if not by_next:
            self.need.add('off')
        # (a next note re-plans anyway, unless it was planned: then this end was planned too)

    def _planned(self, key: Any) -> Optional[TakeNote]:
        for tn in reversed(self.notes):
            if tn.key == key:
                return tn
        return None

    def _match_on(self, h: Heard) -> bool:
        """A note of a learned phrase that came as planned."""
        phones = tuple(h.item.phones or ()) if h.item.kind in ('syl', 'melisma') else ()
        for tn in self.notes:
            if tn.key == h.key and not tn.heard and not tn.missed and tn.pitch == h.pitch \
                    and tn.ident[2] == phones and abs(tn.onset - h.onset) <= TOL * self.rate:
                tn.heard = True
                return True
        return False

    def _match_skip(self, h: Heard) -> bool:
        """A silent note (%) where the plan already has the note before it end."""
        if h.item.kind != 'skip' or len(self.phrase) < 2:
            return False
        tn = self._planned(self.phrase[-2].key)
        if tn is None or not tn.known or abs(tn.end - h.onset) > TOL * self.rate:
            return False
        return not any(x.onset >= h.onset - TOL * self.rate and x.onset < h.onset + TOL * self.rate
                       for x in self.notes)

    def _passed(self, tick_end: int) -> None:
        b = tick_end - 6
        if b > self.span_tick:
            self.score.passed(self.span_tick, b, self.heard_ticks)
            self.span_tick = b
            if len(self.heard_ticks) > 512:
                self.heard_ticks = {x for x in self.heard_ticks if x >= b - TICKS}

    def _check(self) -> None:
        """Planned notes that did not come, notes held longer than planned, guesses running out."""
        now = self.clock()
        L = self.L
        for tn in self.notes:
            if not tn.heard and not tn.missed and tn.onset - L + TOL * self.rate < now:
                tn.missed = True
                self.need.add('missing')
        h = self.cur
        if h is None:
            return
        tn = self._planned(h.key)
        if tn is None:
            return
        lead = L if not h.live else int(float(self.settings['live_lead']) * self.rate)
        if tn.known and not tn.off_ok and tn.end - lead + TOL * self.rate < now:
            h.guess = None                       # held longer than the score said
            tn.known = False
            self.need.add('longer')
        elif not tn.known:
            # a longer take must be in before the planned vowel starts to end (its guard)
            render = 0 if self.offline else max(self._r_est(1.5), int(1.25 * self._r_peak * self.rate))
            spare = int((0.10 + 0.04 + MARGIN + 0.05) * self.rate) + render + max(int(tn.guard or 0),
                                                                                  int(END_GUARD * self.rate))
            if now >= tn.steady1 - spare:
                self.need.add('extend')

    # ------------------------------------------------------------------ planning
    def _r_est(self, seconds: float) -> int:
        """How long rendering ``seconds`` of singing will take, in samples. None in an export: the plugin waits for
        every render there, so the plan must not depend on how busy this computer is (an export sings the same
        every time)."""
        if self.offline:
            return 0
        return int((0.02 + self.r_rate * seconds) * self.rate)

    def _guess_len(self, extend: bool = False) -> int:
        """How long to sing a held note for now: the song's usual note length and a bit (a first guess), or a
        few beats more (an extension)."""
        if not extend and self.recent_lens:
            sec = float(np.median(self.recent_lens)) + 0.25
            return int(min(max(sec, GUESS_RANGE[0]), GUESS_RANGE[1]) * self.rate)
        nb, lo_hi = (EXTEND_BEATS, EXTEND_RANGE) if extend else (GUESS_BEATS, GUESS_RANGE)
        beats = nb * 60.0 / max(self.tempo, 1e-3)
        return int(min(max(beats, lo_hi[0]), lo_hi[1]) * self.rate)

    def _spec(self, h: Heard, end: int, known: bool) -> Spec:
        it = h.item
        if it.kind == 'syl':
            return Spec(h.key, h.onset, end, h.pitch, h.velocity, tuple(it.phones), it.label, it.word, it.word_index,
                        False, known, True)
        if it.kind == 'melisma':
            return Spec(h.key, h.onset, end, h.pitch, h.velocity, tuple(it.phones), '_', None, it.word_index, True,
                        known, True)
        return Spec(h.key, h.onset, end, h.pitch, h.velocity, None, '', None, -1, False, known, True)

    def _window(self) -> List[Spec]:
        """The notes to render now: the last note of the phrase, the one before it (and, for TruVoice / TTS3000,
        back to the start of that one's word; for a held syllable, back to the syllable)."""
        ph = self.phrase
        if not ph:
            return []
        i = max(0, len(ph) - 2)
        # the last note already sounds: the one before it is over and need not be sung again
        t_est = self.clock() + int(MARGIN * self.rate) + self._r_est(1.0)
        if ph[-1].onset + int(0.05 * self.rate) < t_est:
            i = len(ph) - 1
        lh = getattr(self.singer, 'kind', '') in ('truvoice', 'tts3000')
        while i > 0 and (ph[i].item.kind == 'melisma' or
                         (lh and ph[i].item.kind == 'syl' and ph[i].item.word is None
                          and ph[i - 1].item.word_index == ph[i].item.word_index)):
            i -= 1
        now = self.clock()
        specs: List[Spec] = []
        for j in range(i, len(ph)):
            h = ph[j]
            if h.item.kind == 'skip':
                continue                         # a silent note (the one before it ends where it starts)
            if h.end is not None:
                end, known = h.end, True
            elif h.guess is not None:
                end, known = h.onset + h.guess, True
            elif self._planned(h.key) is None:
                end, known = h.onset + self._guess_len(), False      # a first guess
            else:
                lead = self.L if not h.live else int(float(self.settings['live_lead']) * self.rate)
                base = max(h.onset, now + lead)                     # held on: sung on from where FL Studio is
                end, known = base + self._guess_len(extend=True), False
            if j + 1 < len(ph):
                end, known = min(end, ph[j + 1].onset), True
            specs.append(self._spec(h, end, known))
        self._shorten(specs)
        return specs

    def _shorten(self, specs: List[Spec]) -> None:
        """Start the first note later, by whole vibrato cycles, when its start is long past (less to render; the
        vibrato stays in step with what is planned)."""
        if not specs:
            return
        s0 = specs[0]
        seconds = (specs[-1].end - s0.onset) / self.rate
        t_est = self.clock() + int(MARGIN * self.rate) + self._r_est(min(seconds, 3.0))
        from ..sing.curve import VIBRATO_FADE_IN
        vib = float(self.params.get('vibrato_cents') or 0) > 0
        need = int(((float(self.params.get('vibrato_delay') or 0) + VIBRATO_FADE_IN + 0.03) if vib else 0.06)
                   * self.rate)
        cycle = self.rate / max(1e-3, float(self.params.get('vibrato_rate') or 5.5)) if vib else 0.05 * self.rate
        room = t_est - need - s0.onset
        if room <= cycle:
            return
        m = int(room // cycle)
        new_on = s0.onset + int(round(m * cycle))
        if s0.end - new_on < int(0.25 * self.rate):
            return
        specs[0] = replace(s0, onset=new_on, trust=new_on + need)

    def _plan(self, reasons: set) -> None:
        if self.singer is None:
            return
        specs = self._window()
        if not specs:
            first = min((tn.first for tn in self.notes if tn.missed), default=None)
            if first is not None:
                self._put(Take(np.zeros(0, np.float32), int(first)), 'cut')
            return
        params = self.params
        if not specs[-1].known:
            params = dict(params, tail=0.1)       # its release is only a guess: little silence after it
        try:
            take = render_take(self.singer, specs, params, self.rate, self.source_hz)
        except (VoiceForgeError, OSError, ValueError) as e:
            self.stats['errors'] += 1
            log.warning('render: %s', e)
            self._render_problem = 'cannot sing: %s' % e
            return
        self._render_problem = ''
        seconds = max(0.2, (specs[-1].end - specs[0].onset) / self.rate)
        self.r_rate = 0.7 * self.r_rate + 0.3 * (take.seconds / seconds)
        self._r_peak = max(take.seconds, 0.95 * self._r_peak)
        self.stats['windows'] += 1
        self.stats['render_s'] = (self.stats['render_s'] + [round(take.seconds, 3)])[-500:]
        self._put(take, 'window')

    def _put(self, take: Take, what: str) -> bool:
        """Splice a take into the plan and queue the edit for the plugin."""
        margin = 0 if self.offline else int(MARGIN * self.rate)
        t_min = self.clock() + margin
        s = plan_splice(self.sched, self.notes, take, t_min, self.rate)
        if s is None:
            return False
        e = edit_for(take, s)
        self.sched.apply(e)
        self.notes = merged_notes(self.notes, take, s)
        self.out.append(e)
        self.stats['splices'][s.how] = self.stats['splices'].get(s.how, 0) + 1
        if s.how == 'late':
            self.stats['late'] += 1
            ms = int(1000 * (t_min - s.d) / self.rate)
            self.stats.setdefault('late_ms', []).append(ms)
            if ms >= AUTO_LATE_MS and not self.offline and self.playing:
                self._late_play += 1
        log.debug('%s: splice %s at %d (fade %d, shift %d, d %d, q %.2f)', what, s.how, s.t0, s.fade, s.shift, s.d,
                  s.quality)
        return True

    # ------------------------------------------------------------------ learned phrases
    def _phrase_specs(self, p: Phrase) -> Tuple[str, List[Spec]]:
        """The cache key and the notes of a learned phrase (onsets from 0 at its first note)."""
        sc = self.score
        specs: List[Spec] = []
        pos = 0.0
        sig = []
        for i in range(p.first, p.end):
            n = sc.notes[i]
            if i > p.first:
                prev = sc.notes[i - 1]
                pos += prev.seconds(n.tick - prev.tick)
            end_t = sc.sung_end(i)
            length = n.seconds((end_t if end_t is not None else n.tick + TICKS) - n.tick)
            it = self._item(i)
            sig.append([n.tick, n.pitch, n.velocity, n.length, round(n.tempo, 4), list(it.key())])
            if it.kind == 'skip':
                continue
            onset = int(round(pos * self.rate))
            end = int(round((pos + length) * self.rate))
            h = Heard(n.tick, n.tick, n.pitch, n.velocity, onset, end, i, it, False)
            sp = self._spec(h, end, True)
            specs.append(replace(sp, heard=False))
        key = hashlib.sha1(json.dumps([self._settings_key, sig], sort_keys=True, default=str).encode()).hexdigest()
        return key, specs

    def _start_phrase(self, h: Heard) -> bool:
        """Play the learned phrase ``h`` starts or continues, when it is rendered."""
        i = self.score.find(h.tick) if h.tick is not None else None
        if i is None:
            return False
        p = self.score.phrase_of(i, self.gap)
        if p is None or not p.complete:
            return False
        key, specs = self._phrase_specs(p)
        take = self.cache.get(key)
        if take is None and self.offline and self.singer is not None and specs:
            try:
                take = render_take(self.singer, specs, self.params, self.rate, self.source_hz)
                self.cache[key] = take
                self.stats['phrase_renders'] += 1
            except (VoiceForgeError, OSError, ValueError) as e:
                log.warning('phrase render: %s', e)
                return False
        if take is None:
            return False
        me = [tn for tn in take.notes if tn.key == h.tick]
        if not me or me[0].pitch != h.pitch:
            return False
        placed = take.shifted(h.onset - me[0].onset)
        for tn in placed.notes:                  # (copies) this play's notes: keyed (tick, play)
            tn.key = (tn.key, self.span_id)
            tn.ident = (tn.key,) + tuple(tn.ident[1:])
        # notes of this phrase heard before h, this time through, still sounding: the take may splice in
        # where they hold
        now = self.clock()
        heard = [x.key for x in self.phrase if x is not h and (x.end is None or x.end > now)]
        keep = [tn for tn in placed.notes if tn.key in heard or tn.key == h.key]
        start = min((tn.first for tn in keep), default=me[0].first + (h.onset - me[0].onset))
        placed = placed.cropped(start - int(0.005 * self.rate), int(0.005 * self.rate))
        for tn in placed.notes:
            if tn.key in heard:
                tn.heard, tn.off_ok = True, True
            elif tn.key == h.key:
                tn.heard = True
        if self._put(placed, 'phrase'):
            self.stats['phrases_used'] += 1
            return True
        return False

    def _want(self) -> Dict[str, Tuple[Phrase, List[Spec]]]:
        """The learned phrases that should be rendered (complete ones), by cache key."""
        stale = self._wanted_version != self.score.version
        if not stale and self._wanted_rv != self.score.ranges_version and self._incomplete \
                and self.clock() - self._wanted_t >= 0.25 * self.rate:
            stale = True                         # the playhead went on: a phrase may be complete now
        if stale:
            out: Dict[str, Tuple[Phrase, List[Spec]]] = {}
            incomplete = False
            for p in self.score.phrases(self.gap):
                if p.complete:
                    k, specs = self._phrase_specs(p)
                    if specs:
                        out[k] = (p, specs)
                else:
                    incomplete = True
            self._wanted = out
            self._wanted_version = self.score.version
            self._wanted_rv = self.score.ranges_version
            self._wanted_t = self.clock()
            self._incomplete = incomplete
            for k in list(self.cache):
                if k not in out:
                    del self.cache[k]
        return self._wanted

    def _background(self) -> None:
        if self.worker is None:
            return
        for key, res in self.worker.results():
            self.queued.pop(key, None)
            if isinstance(res, Take):
                if key in self._want():
                    self.cache[key] = res
                    self.stats['phrase_renders'] += 1
            else:
                log.warning('phrase render: %s', res)
        want = self._want()
        for k in [k for k in self.queued if k not in want]:
            self.worker.cancel(k)
            self.queued.pop(k, None)
        here = self.span_tick
        todo = [k for k in want if k not in self.cache and k not in self.queued]
        todo.sort(key=lambda k: (self.score.notes[want[k][0].first].tick < here,
                                 abs(self.score.notes[want[k][0].first].tick - here)))
        for k in todo[:max(0, 2 - len(self.queued))]:
            self.queued[k] = 1
            self.worker.submit(k, {'voice': self.voice_key, 'params': self.params, 'specs': want[k][1],
                                   'rate': self.rate, 'source_hz': self.source_hz})

    # ------------------------------------------------------------------ the loop's step
    def work(self) -> List[Edit]:
        """Do what the last messages asked for (re-plans, learned phrases); returns the edits for the plugin."""
        if self.need:
            reasons, self.need = set(self.need), set()
            self._plan(reasons)
        self._background()
        if self.now - self.sched.base > 4 * self.rate:
            keep = self.now - 2 * self.rate
            self.sched.forget(keep)
            self.notes = [tn for tn in self.notes if tn.end > keep - self.rate]
        out, self.out = self.out, []
        return out

    def state(self) -> dict:
        """What the plugin saves in the project."""
        return {'score': self.score.to_dict()}

    def status(self) -> dict:
        want = self._want()
        ready = sum(1 for k in want if k in self.cache)
        return {'voice': getattr(self.singer, 'label', self.voice_key), 'notes': len(self.score),
                'phrases': len(want), 'ready': ready, 'syllables': self.lyrics.syllables,
                'late': self.stats['late'], 'problems': list(self.problems), 'latency': self.latency_s,
                'auto': self.settings['latency'] == 'auto', 'range': self._range_text(),
                'render_ms': int(1000 * (self.stats['render_s'][-1] if self.stats['render_s'] else 0))}

    def _range_text(self) -> str:
        """Where the voice sings best ("C3 to G4"), for the plugin's window; '' when it is not known."""
        if self.singer is None:
            return ''
        if self._range[0] != self.voice_key:
            try:
                info = V.voice_info(self.voice_key) or {}
                text = '%s to %s' % (info['low_name'], info['high_name'])
            except (VoiceForgeError, OSError, ValueError, KeyError):
                text = ''
            self._range = (self.voice_key, text)
        return self._range[1]
