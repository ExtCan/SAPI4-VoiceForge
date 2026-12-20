"""Renders learned phrases in the background, so the notes being sung now are never kept waiting.

:class:`ProcessWorker` renders in a second Python process (its own copy of the voice: the first process keeps
the CPU for the notes that must sound in the next half second). :class:`InlineWorker` renders in this process
when asked (:meth:`InlineWorker.run`): for tests and the simulated host.
"""
from __future__ import annotations

import logging
import multiprocessing as mp
import os
import queue
import sys
import threading
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger('voiceforge.singer.worker')

__all__ = ['InlineWorker', 'ProcessWorker', 'render_job']


def render_job(job: Dict[str, Any]) -> Any:
    """Render one job (``voice``, ``params``, ``specs``, ``rate``, ``source_hz``): a Take, or the error text."""
    from ..errors import VoiceForgeError
    from .takes import render_take
    from .voices import resolve_voice
    try:
        singer = resolve_voice(job['voice'])
        return render_take(singer, job['specs'], job['params'], int(job['rate']), job.get('source_hz'))
    except (VoiceForgeError, OSError, ValueError, KeyError) as e:
        return '%s: %s' % (type(e).__name__, e)


class InlineWorker:
    """Renders when :meth:`run` is called (in this process)."""

    def __init__(self) -> None:
        self.jobs: Dict[str, dict] = {}
        self.done: List[Tuple[str, Any]] = []

    def submit(self, key: str, job: dict) -> None:
        self.jobs[key] = job

    def cancel(self, key: str) -> None:
        self.jobs.pop(key, None)

    def run(self, limit: Optional[int] = None) -> int:
        """Render queued jobs (all, or ``limit``); returns how many."""
        n = 0
        while self.jobs and (limit is None or n < limit):
            key = next(iter(self.jobs))
            job = self.jobs.pop(key)
            self.done.append((key, render_job(job)))
            n += 1
        return n

    def results(self) -> List[Tuple[str, Any]]:
        out, self.done = self.done, []
        return out

    def close(self) -> None:
        self.jobs.clear()


def _std_files(log_path: Optional[str]) -> None:
    """Give this process working standard files (a process started this way may have none, and the engines'
    helpers it starts need them): input reads nothing, output and errors go to the log (or nowhere)."""
    null = os.open(os.devnull, os.O_RDWR)
    out = null
    if log_path:
        try:
            out = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        except OSError:
            out = null
    os.dup2(null, 0)
    os.dup2(out, 1)
    os.dup2(out, 2)
    sys.stdin = open(os.devnull, 'r')
    sys.stderr = os.fdopen(2, 'w', encoding='utf-8', errors='replace', buffering=1, closefd=False)
    sys.stdout = sys.stderr


def _serve(jobs: Any, results: Any, log_path: Optional[str] = None) -> None:
    """The worker process: render jobs until None comes."""
    try:
        _std_files(log_path)
    except OSError:
        pass
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format='%(asctime)s worker %(process)d %(levelname)s %(name)s: %(message)s')
    from .server import full_speed
    full_speed()                                 # (learned phrases ready sooner: see full_speed)
    while True:
        item = jobs.get()
        if item is None:
            break
        key, job = item
        results.put((key, render_job(job)))


class ProcessWorker:
    """Renders in a second Python process (module docstring). Jobs run one at a time, newest wanted first."""

    def __init__(self, log_path: Optional[str] = None) -> None:
        ctx = mp.get_context('spawn')
        self._jobs = ctx.Queue()
        self._results = ctx.Queue()
        self._proc = ctx.Process(target=_serve, args=(self._jobs, self._results, log_path), daemon=True,
                                 name='voiceforge-singer-worker')
        self._proc.start()
        self._sent: Dict[str, int] = {}
        self._cancelled: set = set()

    def submit(self, key: str, job: dict) -> None:
        self._cancelled.discard(key)
        self._sent[key] = 1
        self._jobs.put((key, job))

    def cancel(self, key: str) -> None:
        # a job already sent still runs; its result is dropped
        if key in self._sent:
            self._cancelled.add(key)

    def results(self) -> List[Tuple[str, Any]]:
        out = []
        while True:
            try:
                key, res = self._results.get_nowait()
            except queue.Empty:
                break
            self._sent.pop(key, None)
            if key in self._cancelled:
                self._cancelled.discard(key)
                continue
            out.append((key, res))
        return out

    def alive(self) -> bool:
        return self._proc.is_alive()

    def close(self) -> None:
        """Stop the second process. It may be in the middle of a render whose result nobody wants any more (the
        singer is closing, often because FL Studio is): it gets half a second to stop by itself, then it is ended."""
        try:
            self._jobs.put(None)
            self._proc.join(timeout=0.5)
        except Exception:                         # noqa: BLE001
            pass
        if self._proc.is_alive():
            self._proc.terminate()
            self._proc.join(timeout=1.0)
        for q in (self._jobs, self._results):
            try:
                q.cancel_join_thread()            # (exiting must not wait for a queue nobody reads)
                q.close()
            except Exception:                     # noqa: BLE001
                pass
