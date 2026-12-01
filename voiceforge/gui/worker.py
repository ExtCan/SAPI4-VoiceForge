"""Background jobs for the desktop program.

Long operations (designing a voice, rendering through the original engine, encoding units,
adaptation, writing install scripts) run in worker threads. The Tk thread never blocks: workers
put events on a queue, and :class:`JobRunner` drains it with ``root.after`` polling and calls the
``on_done`` / ``on_error`` callbacks on the Tk thread.

A job function receives its :class:`Job` and reports through ``job.progress(fraction, message)``.
Cancelling is cooperative: ``job.check()`` raises :class:`JobCancelled` once the user pressed
Cancel. A library call that cannot be interrupted keeps running in its thread, but its result is
thrown away, so the program is free again at once.
"""
from __future__ import annotations

import itertools
import logging
import queue
import threading
import time
import traceback
import tkinter as tk
from typing import Any, Callable, Dict, List, Optional

log = logging.getLogger('voiceforge.gui.worker')

__all__ = ['Job', 'JobCancelled', 'JobRunner']

POLL_MS = 40
_ids = itertools.count(1)


class JobCancelled(Exception):
    """Raised inside a job function by :meth:`Job.check` after the user cancelled it."""


class Job:
    """One background operation. ``status``: 'running' | 'done' | 'error' | 'cancelled'."""

    def __init__(self, label: str, fn: Callable[['Job'], Any], cancellable: bool = True):
        self.id = next(_ids)
        self.label = label
        self.fn = fn
        self.cancellable = cancellable
        self.status = 'running'
        self.fraction: Optional[float] = None      # None = indeterminate
        self.message = 'starting'
        self.result: Any = None
        self.error: Optional[BaseException] = None
        self.traceback = ''
        self.started = time.time()
        self.finished: Optional[float] = None
        self._cancel = threading.Event()
        self._queue: Optional['queue.Queue'] = None

    # --------------------------------------------------------------- called from the worker
    def progress(self, fraction: Optional[float] = None, message: Optional[str] = None) -> None:
        """Report progress (0..1, None = unknown) and/or a status message; also checks for cancel."""
        if fraction is not None:
            self.fraction = max(0.0, min(1.0, float(fraction)))
        if message is not None:
            self.message = str(message)
        if self._queue is not None:
            self._queue.put(('progress', self))
        self.check()

    def check(self) -> None:
        """Raise :class:`JobCancelled` when the user cancelled this job."""
        if self._cancel.is_set():
            raise JobCancelled(self.label)

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    # --------------------------------------------------------------- called from Tk
    def cancel(self) -> None:
        if self.cancellable and self.status == 'running':
            self._cancel.set()

    @property
    def elapsed(self) -> float:
        return (self.finished or time.time()) - self.started


class JobRunner:
    """Runs :class:`Job` s in threads and delivers their results on the Tk thread.

    ``on_change(jobs)`` is called on the Tk thread whenever a job starts, reports progress or ends
    (the status bar uses it). ``synchronous=True`` runs every job in the calling thread (tests)."""

    def __init__(self, root: tk.Misc, on_change: Optional[Callable[[List[Job]], None]] = None,
                 synchronous: bool = False):
        self.root = root
        self.on_change = on_change
        self.synchronous = synchronous
        self.jobs: Dict[int, Job] = {}
        self._callbacks: Dict[int, tuple] = {}
        self._queue: 'queue.Queue' = queue.Queue()
        self._polling = False
        self._after: Optional[str] = None
        self._closed = False
        self.history: List[Job] = []

    @property
    def active(self) -> List[Job]:
        return [j for j in self.jobs.values() if j.status == 'running']

    def busy(self) -> bool:
        return bool(self.active)

    def submit(self, label: str, fn: Callable[[Job], Any], on_done: Optional[Callable[[Any], None]] = None,
               on_error: Optional[Callable[[Job], None]] = None, cancellable: bool = True,
               on_cancel: Optional[Callable[[Job], None]] = None) -> Job:
        """Start ``fn(job)`` in a thread. ``on_done(result)`` / ``on_error(job)`` / ``on_cancel(job)``
        run on the Tk thread afterwards."""
        job = Job(label, fn, cancellable)
        job._queue = self._queue
        self.jobs[job.id] = job
        self._callbacks[job.id] = (on_done, on_error, on_cancel)
        self._notify()
        if self.synchronous:
            self._run(job)
            self._drain()
            return job
        threading.Thread(target=self._run, args=(job,), name='vf-job-%d' % job.id, daemon=True).start()
        self._ensure_polling()
        return job

    def cancel(self, job: Optional[Job] = None) -> None:
        """Cancel ``job`` (default: every running job). The callbacks get ``on_cancel``."""
        for j in ([job] if job else self.active):
            if j is not None and j.cancellable and j.status == 'running':
                j.cancel()
                self._queue.put(('cancelled', j))
        self._ensure_polling()

    def wait(self, timeout: float = 120.0, pump: Optional[Callable[[], None]] = None) -> bool:
        """Block (pumping Tk events) until no job runs; True when idle. For tests and shutdown."""
        end = time.time() + timeout
        while time.time() < end:
            self._drain()
            if not self.active and self._queue.empty():
                return True
            try:
                (pump or self.root.update)()
            except tk.TclError:
                return not self.active
            time.sleep(0.01)
        return False

    # ------------------------------------------------------------------ internals
    def _run(self, job: Job) -> None:
        try:
            job.result = job.fn(job)
            if job.cancelled:
                return
            self._queue.put(('done', job))
        except JobCancelled:
            self._queue.put(('cancelled', job))
        except BaseException as e:                       # reported in the error dialog
            job.error = e
            job.traceback = traceback.format_exc()
            log.info('job %r failed: %s', job.label, e)
            self._queue.put(('error', job))

    def close(self) -> None:
        """Cancel every job and stop polling (call before the Tk root is destroyed)."""
        self.cancel()
        self._closed = True
        if self._after is not None:
            try:
                self.root.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None
        self._polling = False

    def _ensure_polling(self) -> None:
        if not self._polling and not self._closed:
            self._polling = True
            try:
                self._after = self.root.after(POLL_MS, self._poll)
            except tk.TclError:
                self._polling = False

    def _poll(self) -> None:
        self._polling = False
        self._after = None
        self._drain()
        if self.active or not self._queue.empty():
            self._ensure_polling()

    def _drain(self) -> None:
        changed = False
        while True:
            try:
                kind, job = self._queue.get_nowait()
            except queue.Empty:
                break
            changed = True
            if kind == 'progress':
                continue
            if job.status != 'running':                  # e.g. finished after being cancelled
                continue
            job.finished = time.time()
            on_done, on_error, on_cancel = self._callbacks.pop(job.id, (None, None, None))
            self.jobs.pop(job.id, None)
            self.history.append(job)
            del self.history[:-50]
            if kind == 'done':
                job.status = 'done'
                self._call(on_done, job.result, job)
            elif kind == 'cancelled':
                job.status = 'cancelled'
                self._call(on_cancel, job, job)
            else:
                job.status = 'error'
                self._call(on_error, job, job)
        if changed:
            self._notify()

    def _call(self, fn: Optional[Callable], arg: Any, job: Job) -> None:
        if fn is None:
            return
        try:
            fn(arg)
        except Exception as e:                           # a bug in a callback: report, keep running
            job.error = e
            job.traceback = traceback.format_exc()
            log.error('callback of job %r failed:\n%s', job.label, job.traceback)
            handler = getattr(self.root, '_vf_report_callback_error', None)
            if callable(handler):
                handler(job)

    def _notify(self) -> None:
        if self.on_change is not None:
            try:
                self.on_change(self.active)
            except tk.TclError:
                pass
