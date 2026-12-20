"""The plugin's part, in Python: drives a real singer over :mod:`.protocol` (the C++ plugin does the same).

:class:`PluginClient` starts ``python -m voiceforge.singer serve`` (or a :class:`voiceforge.singer.server.Server`
in a thread of this process), sends it blocks and plays its edits, either in real time (a block every block's
worth of time, edits used from the block after they arrive) or as an export (each block waits for its ``ack``).
:meth:`PluginClient.play` plays a song through it, like FL Studio would.
"""
from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .host import SongNote, _events
from .protocol import VERSION, edit_from, encode, read_message
from .schedule import Edit, Schedule
from .session import STOP_FADE

__all__ = ['PluginClient']

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class PluginClient:
    """A plugin talking to a singer. ``inproc``: run the server in a thread of this process (no second Python:
    tests); else start ``python -m voiceforge.singer serve`` (``python``: the interpreter, default this one).
    ``worker`` and ``log_path`` are passed to the server."""

    def __init__(self, rate: int = 48000, settings: Optional[dict] = None, state: Optional[dict] = None,
                 inproc: bool = False, worker: str = 'process', log_path: Optional[str] = None,
                 python: Optional[str] = None, warm: bool = True, timeout: float = 120.0):
        self.rate = int(rate)
        self.sched = Schedule()
        self.T = 0
        self.inbox: 'queue.Queue[Tuple[dict, bytes]]' = queue.Queue()
        self.acks: 'queue.Queue[int]' = queue.Queue()
        self.status: Dict[str, Any] = {}
        self.state: Optional[dict] = None
        self.voices: Optional[List[dict]] = None
        self.errors: List[str] = []
        self.latency = 0.0
        self.edits = 0
        self.proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._srv_in: Any = None
        self._reader_thread: Optional[threading.Thread] = None
        self._playing = False
        if inproc:
            from .server import Server
            r1, w1 = os.pipe()
            r2, w2 = os.pipe()
            srv_in, srv_out = os.fdopen(r1, 'rb', buffering=0), os.fdopen(w2, 'wb', buffering=0)
            self._srv_in = srv_in
            self._to = os.fdopen(w1, 'wb', buffering=0)
            self._from = os.fdopen(r2, 'rb', buffering=0)
            self.server = Server(srv_in, srv_out, worker=worker, warm=warm, log_path=log_path)

            def run() -> None:
                try:
                    self.server.run()
                finally:
                    srv_out.close()
            self._thread = threading.Thread(target=run, name='voiceforge-singer-inproc', daemon=True)
            self._thread.start()
        else:
            cmd = [python or sys.executable, '-m', 'voiceforge.singer', 'serve', '--worker', worker]
            if log_path:
                cmd += ['--log', log_path]
            flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, cwd=_ROOT, creationflags=flags)
            self._to, self._from = self.proc.stdin, self.proc.stdout
        self._reader_thread = threading.Thread(target=self._reader, name='voiceforge-plugin-reader', daemon=True)
        self._reader_thread.start()
        self.send({'type': 'hello', 'v': VERSION, 'rate': self.rate, 'settings': settings or {},
                   'state': state or {}})
        h = self._wait('ready', timeout)
        self.latency = float(h['latency'])
        self.status = dict(h.get('status') or {})

    # ------------------------------------------------------------------ io
    def send(self, header: dict) -> None:
        self._to.write(encode(header))
        self._to.flush()

    def _reader(self) -> None:
        while True:
            try:
                m = read_message(self._from)
            except (OSError, ValueError):
                m = None
            if m is None:
                self.inbox.put(({'type': '_closed'}, b''))
                self.acks.put(-1)
                return
            h, p = m
            kind = h['type']
            if kind == 'ack':
                self.acks.put(int(h['t']))
            elif kind == 'status':
                self.status = h
            elif kind == 'state':
                self.state = h['state']
            elif kind == 'voices':
                self.voices = h['voices']
            elif kind == 'error':
                self.errors.append(h.get('text', ''))
            self.inbox.put((h, p))

    def _wait(self, kind: str, timeout: float) -> dict:
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise TimeoutError('no %s from the singer' % kind)
            try:
                h, p = self.inbox.get(timeout=left)
            except queue.Empty:
                continue
            if h['type'] == kind:
                return h
            if h['type'] == '_closed':
                raise ConnectionError('the singer stopped')
            if h['type'] == 'edit':
                self._apply(h, p)

    def _apply(self, h: dict, p: bytes) -> None:
        self.sched.apply(edit_from(h, p), self.T)
        self.edits += 1

    def _take_edits(self) -> None:
        keep = []
        while True:
            try:
                h, p = self.inbox.get_nowait()
            except queue.Empty:
                break
            if h['type'] == 'edit':
                self._apply(h, p)
            elif h['type'] != 'ready':
                keep.append((h, p))

    # ------------------------------------------------------------------ the plugin's part
    def settings(self, settings: dict) -> None:
        self.send({'type': 'settings', 'settings': settings})

    def block(self, n: int, playing: bool, ppq: Optional[float] = None, tempo: float = 120.0,
              events: Sequence[Any] = (), offline: bool = False, timeout: float = 60.0) -> np.ndarray:
        """One audio block: tell the singer, play what is planned."""
        evs = [[e.kind, int(e.offset), int(e.pitch), int(e.velocity)] if hasattr(e, 'kind') else list(e)
               for e in events]
        self.send({'type': 'block', 't': self.T, 'n': int(n), 'playing': bool(playing), 'ppq': ppq,
                   'tempo': float(tempo), 'offline': bool(offline), 'events': evs})
        if offline:
            end = time.monotonic() + timeout
            while True:
                left = end - time.monotonic()
                try:
                    t = self.acks.get(timeout=max(0.001, left))
                except queue.Empty:
                    raise TimeoutError('no ack from the singer') from None
                if t < 0:
                    raise ConnectionError('the singer stopped')
                if t == self.T:
                    break
            # the ack came after the block's edits: take them all
            while not self.inbox.empty():
                self._take_edits()
        else:
            self._take_edits()
        if self._playing and not playing:
            self.sched.apply(Edit(self.T, int(STOP_FADE * self.rate), np.zeros(0, np.float32), 'stop'))
            self.sched.clear(self.T + int(STOP_FADE * self.rate))
        self._playing = playing
        out = self.sched.read(self.T, n)
        self.sched.forget(self.T + n - 10 * self.rate)
        self.T += n
        return out

    def play(self, notes: Sequence[SongNote], tempo: float, passes: int = 1, offline: bool = False,
             block: int = 512, start: float = 0.0, end: Optional[float] = None, between: float = 1.0,
             preroll: float = 0.3) -> List[np.ndarray]:
        """Play a song ``passes`` times, as FL Studio would (stopped for ``between`` seconds before each pass).
        Each pass's audio starts ``preroll`` seconds before beat ``start``, the lookahead taken off."""
        beat_s = 60.0 / float(tempo)
        if end is None:
            end = max((x.start + x.length for x in notes), default=start + 1.0)
        outs = []
        t0 = time.monotonic()
        sent = 0

        def pace() -> None:
            nonlocal sent
            sent += block
            if not offline:
                ahead = t0 + sent / self.rate - time.monotonic()
                if ahead > 0:
                    time.sleep(ahead)
        for _ in range(passes):
            for _ in range(max(1, int(between * self.rate / block))):
                self.block(block, False)
                pace()
            L = int(round(float(self.status.get('latency', self.latency)) * self.rate))
            chunks = []
            ppq = start
            stop_at = end + (L / self.rate + 1.0) / beat_s
            while ppq < stop_at:
                nxt = ppq + block / self.rate / beat_s
                evs = _events(notes, ppq, nxt, beat_s, self.rate, block)
                chunks.append(self.block(block, True, ppq, tempo, evs, offline))
                pace()
                ppq = nxt
            self.block(block, False)
            pace()
            outs.append(np.concatenate(chunks)[max(0, L - int(preroll * self.rate)):])
        return outs

    def close(self) -> None:
        try:
            self.send({'type': 'bye'})
        except (OSError, ValueError):
            pass
        if self.proc is not None:
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self._thread is not None:
            self._thread.join(timeout=10)
        try:
            self._to.close()
        except OSError:
            pass
        if self._reader_thread is not None:
            self._reader_thread.join(timeout=10)
        for f in (self._from, self._srv_in):
            if f is not None:
                try:
                    f.close()
                except OSError:
                    pass
