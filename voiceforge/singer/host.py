"""A stand-in for FL Studio: plays a melody through the singer the way the plugin would, block by block.

:func:`simulate` feeds a :class:`voiceforge.singer.session.Session` the blocks FL Studio would send (note
events, song position, play and stop) and plays its edits like the plugin, into a WAV-ready buffer.

* ``mode='realtime'``: as while FL Studio plays. The session's renders take the time they really take on this
  PC, and the plugin keeps playing meanwhile: an edit counts from the block after it is ready (a discrete-event
  simulation, so it runs faster than real time but hears what real time would). Learned phrases are rendered
  "in a second process": their render time does not hold up the session, their results arrive when they would.
* ``mode='offline'``: as when FL Studio exports: the plugin waits for the singer at every block.

Several passes in a row are the first and later times through the song.
"""
from __future__ import annotations

import collections
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .schedule import Edit, Schedule
from .session import STOP_FADE, Event, Session
from .worker import render_job

log = logging.getLogger('voiceforge.singer.host')

__all__ = ['SongNote', 'simulate', 'song_from_melody', 'PassResult']


@dataclass
class SongNote:
    """A piano-roll note: ``start`` and ``length`` in beats, ``pitch``, ``velocity`` (1..127)."""
    start: float
    length: float
    pitch: int
    velocity: int = 100


def song_from_melody(melody: Any) -> Tuple[List[SongNote], float]:
    """(notes, tempo) of a :class:`voiceforge.sing.Melody` (its own tempo; rests dropped)."""
    notes = [SongNote(float(n.start), float(n.length), int(n.pitch), int(getattr(n, 'velocity', 100) or 100))
             for n in melody.notes if n.pitch is not None]
    return notes, float(melody.tempo)


@dataclass
class PassResult:
    """One time through: ``audio`` (float32, from the song's first beat), and what the session did."""
    audio: np.ndarray
    stats: Dict[str, Any] = field(default_factory=dict)


class _SimWorker:
    """A worker "in another process": renders at once but hands results over when they would be ready."""

    def __init__(self, clock: Callable[[], float], rate: int):
        self.clock = clock
        self.rate = rate
        self.free_at = 0.0
        self.pending: List[Tuple[float, str, Any]] = []
        self.cancelled: set = set()
        self.seconds = 0.0

    def submit(self, key: str, job: dict) -> None:
        self.cancelled.discard(key)
        t = time.perf_counter()
        res = render_job(job)
        w = time.perf_counter() - t
        self.seconds += w
        start = max(self.free_at, self.clock())
        self.free_at = start + w * self.rate
        self.pending.append((self.free_at, key, res))

    def cancel(self, key: str) -> None:
        self.cancelled.add(key)

    def results(self) -> List[Tuple[str, Any]]:
        now = self.clock()
        out = [(k, r) for t, k, r in self.pending if t <= now and k not in self.cancelled]
        self.pending = [(t, k, r) for t, k, r in self.pending if t > now and k not in self.cancelled]
        return out

    def close(self) -> None:
        pass


class _Plugin:
    """The plugin's side: the schedule it plays, with edits applied when they arrive."""

    def __init__(self, rate: int):
        self.rate = rate
        self.sched = Schedule()

    def apply(self, edits: Sequence[Edit], now: Optional[int]) -> None:
        for e in edits:
            self.sched.apply(e, now)

    def stop(self, t: int) -> None:
        self.sched.apply(Edit(t, int(STOP_FADE * self.rate), np.zeros(0, np.float32), 'stop'))
        self.sched.clear(t + int(STOP_FADE * self.rate))

    def play(self, t: int, n: int) -> np.ndarray:
        out = self.sched.read(t, n)
        self.sched.forget(t + n - 10 * self.rate)
        return out


def _events(notes: Sequence[SongNote], a: float, b: float, beat_s: float, rate: int, n: int) -> List[Event]:
    """Note events with beats in [a, b) as offsets into a block of ``n`` samples starting at beat ``a``."""
    out: List[Event] = []
    for x in notes:
        for beat, kind in ((x.start, 'on'), (x.start + x.length, 'off')):
            if a <= beat < b:
                off = int(round((beat - a) * beat_s * rate))
                out.append(Event(kind, min(max(off, 0), n - 1), x.pitch, x.velocity))
    return out


def simulate(notes: Sequence[SongNote], tempo: float, settings: dict, passes: int = 2, rate: int = 48000,
             block: int = 512, mode: str = 'realtime', start: float = 0.0, end: Optional[float] = None,
             state: Optional[dict] = None, warm: bool = True, between: float = 1.0,
             session: Optional[Session] = None, preroll: float = 0.3,
             edit: Optional[Callable[[int, List[SongNote]], List[SongNote]]] = None,
             loop: int = 1, loop_wrap: bool = False) -> Tuple[List[PassResult], Session]:
    """Play ``notes`` (beats, at ``tempo`` bpm) ``passes`` times from beat ``start`` to ``end`` (default: the last
    note's end), with the plugin ``settings`` (voice, lyrics, params, latency...). Returns each pass's audio
    (from ``preroll`` seconds before beat ``start``, the lookahead taken off) and the session (its learned score
    and stats). ``edit(pass_index, notes)`` may change the notes before a pass (you editing the piano roll);
    ``loop`` > 1 plays start..end that many times in one pass, jumping back like FL Studio's loop: between two
    blocks, or (``loop_wrap``) inside one, the block saying where the loop is."""
    if mode not in ('realtime', 'offline'):
        raise ValueError("mode must be 'realtime' or 'offline'")
    offline = mode == 'offline'
    beat_s = 60.0 / float(tempo)
    if end is None:
        end = max((x.start + x.length for x in notes), default=start + 1.0)
    clock = {'t': 0.0}
    sim_worker = _SimWorker(lambda: clock['t'], rate)

    if session is None:
        session = Session(rate, settings, state=state, worker=sim_worker, clock=lambda: int(clock['t']))
    else:
        session.worker, session.clock_fn = sim_worker, (lambda: int(clock['t']))
    if warm:
        session.warm()
    plugin = _Plugin(rate)
    L = session.L
    results: List[PassResult] = []
    T = -(-int(session.now) // block) * block      # a session played before: its plugin time goes on
    plugin.sched.base = T
    S = float(T)                                    # the server's time (plugin samples): busy until then
    clock['t'] = float(T)
    queue: Deque[Tuple[int, dict]] = collections.deque()
    deliveries: List[Tuple[float, List[Edit]]] = []

    def do_work() -> None:
        """The session's step at server time S; the server is busy for as long as it takes (renders in the
        worker excepted: that is another process)."""
        nonlocal S
        base, w0, bg0 = S, time.perf_counter(), sim_worker.seconds

        def tick() -> int:
            return int(base + (time.perf_counter() - w0 - (sim_worker.seconds - bg0)) * rate)
        session.clock_fn = tick
        sim_worker.clock = lambda: float(tick())
        edits = session.work()
        S = float(tick())
        clock['t'] = S
        session.clock_fn = lambda: int(clock['t'])
        sim_worker.clock = lambda: clock['t']
        if edits:
            deliveries.append((S, edits))

    def serve(now_t: int) -> None:
        """Advance the server up to plugin time ``now_t`` (discrete events)."""
        nonlocal S
        while True:
            if queue and queue[0][0] <= S:
                while queue and queue[0][0] <= S:
                    _, m = queue.popleft()
                    clock['t'] = S
                    session.block(m)
                do_work()
                continue
            if queue and queue[0][0] <= now_t:
                S = max(S, float(queue[0][0]))
                continue
            # nothing to read: the server polls its worker now and then
            ready = [t for t, _, _ in sim_worker.pending]
            if S <= now_t and ready and min(ready) <= now_t:
                S = max(S, min(ready))
                clock['t'] = S
                do_work()
                continue
            break

    def run_block(playing: bool, ppq: Optional[float], evs: List[Event], n: int,
                  loop_at: Optional[List[float]] = None) -> np.ndarray:
        nonlocal T
        msg = {'type': 'block', 't': T, 'n': n, 'playing': playing, 'ppq': ppq, 'tempo': tempo,
               'offline': offline, 'events': evs}
        if loop_at:
            msg['loop'] = loop_at
        if offline:
            clock['t'] = T
            session.block(msg)
            edits = session.work()
            plugin.apply(edits, None)
        else:
            due = [d for d in deliveries if d[0] <= T]
            for d in due:
                plugin.apply(d[1], T)
                deliveries.remove(d)
        if not playing and was_playing[0]:
            plugin.stop(T)
        out = plugin.play(T, n)
        if not offline:
            queue.append((T + n, msg))
            serve(T + n)
        was_playing[0] = playing
        T += n
        return out

    was_playing = [False]
    notes = list(notes)
    for k in range(passes):
        L = session.L                               # ('auto' may have grown after a pass with late notes)
        if edit is not None:
            notes = list(edit(k, list(notes)))
        # a moment stopped, then play from `start` to the end and a bit (the last note's release)
        for _ in range(max(1, int(between * rate / block))):
            run_block(False, None, [], block)
        if offline:
            sim_worker.clock = lambda: float('inf')      # an export waits for every learned phrase
        stats0 = {key: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v)
                  for key, v in session.stats.items()}
        chunks = []
        rounds = max(1, loop)
        spb = beat_s * rate                         # samples per beat
        span_s = int(round((end - start) * spb))    # samples per time round the loop
        flat: List[Tuple[int, int, str, int, int]] = []   # (elapsed sample, order, kind, pitch, velocity)
        for r in range(rounds):
            base = r * span_s
            for x in notes:
                if not start <= x.start < end:
                    continue
                on = base + int(round((x.start - start) * spb))
                off = base + int(round((x.start + x.length - start) * spb))
                if r < rounds - 1:
                    off = min(off, base + span_s - 1)   # FL Studio ends the notes sounding at the loop's end
                flat.append((on, 1, 'on', x.pitch, x.velocity))
                flat.append((off, 0, 'off', x.pitch, 0))
        flat.sort()
        total = rounds * span_s + int(L + rate)
        es, fi = 0, 0
        while es < total:
            r = min(es // span_s, rounds - 1) if span_s > 0 else 0
            looping = r < rounds - 1
            n = block
            if looping and not loop_wrap:
                n = min(n, (r + 1) * span_s - es)    # the block ends at the loop's end
            ppq = start + (es - r * span_s) / spb
            evs = []
            while fi < len(flat) and flat[fi][0] < es + n:
                te, _, kind, pitch, vel = flat[fi]
                evs.append(Event(kind, min(max(te - es, 0), n - 1), pitch, vel if kind == 'on' else 100))
                fi += 1
            chunks.append(run_block(True, ppq, evs, n, [start, end] if (looping and loop_wrap) else None))
            es += n
        run_block(False, None, [], block)
        cut = max(0, L - int(preroll * rate))
        audio = np.concatenate(chunks)[cut:]
        if offline:
            sim_worker.clock = lambda: clock['t']
        st = {key: (v - stats0.get(key, 0) if isinstance(v, (int, float)) else v)
              for key, v in session.stats.items() if not isinstance(v, (dict, list))}
        st['splices'] = {h: c - stats0['splices'].get(h, 0) for h, c in session.stats['splices'].items()}
        rs = session.stats['render_s'][len(stats0['render_s']):]
        lm = session.stats.get('late_ms', [])[len(stats0.get('late_ms', [])):]
        st['late_ms_max'] = max(lm) if lm else 0
        st['late_ms_mean'] = int(np.mean(lm)) if lm else 0
        st['render_max'] = max(rs) if rs else 0.0
        st['render_mean'] = float(np.mean(rs)) if rs else 0.0
        st['notes_learned'] = len(session.score)
        st['phrases_ready'] = session.status()['ready']
        results.append(PassResult(audio.astype(np.float32), st))
    return results, session
