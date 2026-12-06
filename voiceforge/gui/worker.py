"""Background jobs for the desktop program.

Long operations (designing a voice, rendering through the original engine, encoding units,
adaptation, writing install scripts) run in worker threads. The Tk thread never blocks: workers
put events on a queue, and :class:`JobRunner` drains it with ``root.after`` polling and calls the
``on_done`` / ``on_error`` callbacks on the Tk thread.

A job function receives its :class:`Job` and reports through ``job.progress(fraction, message)``.
Cancelling is cooperative: ``job.check()`` raises :class:`JobCancelled` once the user pressed
Cancel. A library call that cannot be interrupted keeps running in its thread, but its result is
thrown away, so the program is free again at once.

Tk objects and threads
----------------------
Tkinter objects (``Variable``, ``PhotoImage``, widgets and the Tcl interpreter itself) may only be
freed on the Tk thread. Freed in a worker, a ``Variable`` prints "RuntimeError: main thread is not
in main loop" and a Tcl interpreter aborts the whole process ("Tcl_AsyncDelete: async handler deleted
by the wrong thread"). A Tk object is freed wherever its last reference goes, so:

* A job function must not capture Tk objects (a page's ``self``, its variables or widgets): read
  what it needs on the Tk thread first and capture plain values (tests/test_gui_threads.py checks
  every job function in the program).
* The worker thread holds nothing but its :class:`Job`. The runner keeps the job, and so its
  function, result and error, until the thread has ended, and then lets go of them on the Tk thread
  (:meth:`Job._retire`); a job still running when its runner closes is parked until it ends.
* Python's cyclic garbage collector runs in whichever thread happens to allocate. Tk objects in
  reference cycles (tooltips, callbacks, closed windows and pages) wait for it, and a worker doing
  numpy work would be the one to free them. While any background thread of the program runs,
  :data:`tk_gc` therefore switches automatic collection off and the Tk thread collects instead
  (every poll, the same collections the interpreter would have made).
"""
from __future__ import annotations

import gc
import itertools
import logging
import queue
import threading
import time
import traceback
import tkinter as tk
from typing import Any, Callable, Dict, List, Optional, Tuple

log = logging.getLogger('voiceforge.gui.worker')

__all__ = ['Job', 'JobCancelled', 'JobRunner', 'TkThreadGC', 'tk_gc', 'reap_orphans', 'wait_for_workers',
           'worker_threads']

POLL_MS = 40
THREAD_PREFIX = 'vf-job-'
_ids = itertools.count(1)


class JobCancelled(Exception):
    """Raised inside a job function by :meth:`Job.check` after the user cancelled it."""


# =============================================================================================
# the cyclic garbage collector stays on the Tk thread while background threads run
# =============================================================================================
class TkThreadGC:
    """Keeps automatic cyclic garbage collection off background threads while they run.

    :meth:`hold` (on the Tk thread, when a background thread starts) switches the collector off;
    :meth:`release` (on the Tk thread, after that thread has ended) switches it back on when no
    other thread holds it. Meanwhile :meth:`collect_due`, called by the Tk thread every poll, runs
    the young-generation collections the interpreter would have run, so memory stays in check and
    every Tk object in a reference cycle is freed on the Tk thread. A program (or test) that had
    the collector switched off itself keeps it off."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._holds = 0
        self._restore = False
        self.owner: Optional[threading.Thread] = None
        self.collections = 0

    @property
    def held(self) -> bool:
        return self._holds > 0

    def hold(self) -> None:
        with self._lock:
            if self._holds == 0:
                self._restore = gc.isenabled()
                gc.disable()
                self.owner = threading.current_thread()
            self._holds += 1

    def release(self) -> None:
        with self._lock:
            if self._holds <= 0:
                return
            self._holds -= 1
            if self._holds == 0:
                self.owner = None
                if self._restore:
                    gc.enable()

    def collect_due(self) -> int:
        """On the Tk thread, while held: the collection automatic GC would have made by now (none
        elsewhere). Python 3.14's incremental collector gets an increment, older ones a young or
        middle generation; the full collection waits until the collector is switched on again."""
        if not self._holds or not self._restore or threading.current_thread() is not self.owner:
            return 0
        t0, t1, t2 = gc.get_threshold()
        c0, c1, _ = gc.get_count()
        if t0 <= 0 or c0 < t0:
            return 0
        gen = 1 if (t2 == 0 or c1 >= t1) else 0
        self.collections += 1
        return gc.collect(gen)


#: the one instance (the collector is process-wide)
tk_gc = TkThreadGC()


def worker_threads() -> List[threading.Thread]:
    """The job threads still alive (any runner, parked ones included)."""
    return [t for t in threading.enumerate() if t.name.startswith(THREAD_PREFIX) and t.is_alive()]


# =============================================================================================
# jobs
# =============================================================================================
class Job:
    """One background operation. ``status``: 'running' | 'done' | 'error' | 'cancelled'."""

    def __init__(self, label: str, fn: Callable[['Job'], Any], cancellable: bool = True):
        self.id = next(_ids)
        self.label = label
        self.fn: Optional[Callable[['Job'], Any]] = fn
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
        q = self._queue
        if q is not None:
            q.put(('progress', self))
        tk_gc.collect_due()                          # a synchronous job runs on the Tk thread: collect there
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

    def _retire(self) -> None:
        """On the Tk thread, after the worker thread has ended and the callbacks ran: let go of the
        function (and whatever it captured) and the result here, never in the worker."""
        self.fn = None
        self.result = None
        self._queue = None


def _strip_frames(exc: BaseException) -> None:
    """Drop the frames of ``exc`` and its causes (the text is in ``Job.traceback``): they would keep
    the job function's locals, and the job itself, in a reference cycle."""
    seen = set()
    e: Optional[BaseException] = exc
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        e.__traceback__ = None
        e = e.__cause__ or e.__context__


def _work(job: Job) -> None:
    """The body of a job thread (also run in place for synchronous runners). It references nothing
    but ``job``: the runner keeps the job alive until this has returned and the thread has ended."""
    kind = 'done'
    try:
        job.result = job.fn(job) if job.fn is not None else None
        if job.cancelled:
            kind = 'cancelled'
    except JobCancelled:
        kind = 'cancelled'
    except BaseException as e:                           # reported in the error dialog
        job.error = e
        job.traceback = traceback.format_exc()
        _strip_frames(e)
        log.info('job %r failed: %s', job.label, e)
        kind = 'error'
    q = job._queue
    if q is not None:
        q.put((kind, job))


#: jobs of closed runners whose threads were still running: released on the Tk thread once they end
_orphans: List[Tuple[threading.Thread, Job]] = []


def reap_orphans() -> int:
    """On the Tk thread: let go of parked jobs whose threads have ended. Returns how many still run."""
    for item in list(_orphans):
        t, job = item
        if not t.is_alive():
            _orphans.remove(item)
            job._retire()
            tk_gc.release()
    return len(_orphans)


def wait_for_workers(timeout: float = 30.0) -> bool:
    """On the Tk thread (tests, shutdown): wait up to ``timeout`` s for the threads of closed runners
    and let go of their jobs here. True when none is left."""
    end = time.time() + timeout
    for t, _ in list(_orphans):
        t.join(max(0.0, end - time.time()))
    return reap_orphans() == 0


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
        self._threads: Dict[int, Tuple[threading.Thread, Job]] = {}
        self._queue: 'queue.Queue' = queue.Queue()
        self._polling = False
        self._after: Optional[str] = None
        self._closed = False
        self.history: List[Job] = []
        reap_orphans()

    @property
    def active(self) -> List[Job]:
        return [j for j in self.jobs.values() if j.status == 'running']

    def busy(self) -> bool:
        return bool(self.active)

    @property
    def threads(self) -> List[threading.Thread]:
        """This runner's job threads that have not been let go of yet (cancelled ones included)."""
        return [t for t, _ in self._threads.values()]

    def submit(self, label: str, fn: Callable[[Job], Any], on_done: Optional[Callable[[Any], None]] = None,
               on_error: Optional[Callable[[Job], None]] = None, cancellable: bool = True,
               on_cancel: Optional[Callable[[Job], None]] = None) -> Job:
        """Start ``fn(job)`` in a thread. ``on_done(result)`` / ``on_error(job)`` / ``on_cancel(job)``
        run on the Tk thread afterwards. ``fn`` must not capture Tk objects (see the module doc)."""
        job = Job(label, fn, cancellable)
        job._queue = self._queue
        self.jobs[job.id] = job
        self._callbacks[job.id] = (on_done, on_error, on_cancel)
        self._notify()
        if self.synchronous:
            tk_gc.hold()                                 # thread pools inside the library call collect nothing
            try:
                _work(job)
            finally:
                tk_gc.release()
            self._drain()
            job._retire()
            return job
        thread = threading.Thread(target=_work, args=(job,), name='%s%d' % (THREAD_PREFIX, job.id), daemon=True)
        tk_gc.hold()
        self._threads[job.id] = (thread, job)
        try:
            thread.start()
        except BaseException:
            self._threads.pop(job.id, None)
            tk_gc.release()
            self.jobs.pop(job.id, None)
            self._callbacks.pop(job.id, None)
            raise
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
        """Block (pumping Tk events) until no job runs and every job thread has ended (a cancelled
        library call too); True when idle. For tests and shutdown."""
        end = time.time() + timeout
        while time.time() < end:
            self._drain()
            self._reap()
            tk_gc.collect_due()
            if not self.active and not self._threads and self._queue.empty():
                return True
            try:
                (pump or self.root.update)()
            except tk.TclError:
                return not self.active
            time.sleep(0.01)
        return False

    def close(self, join_timeout: float = 5.0) -> None:
        """Cancel every job, stop polling and wait up to ``join_timeout`` s for the job threads to end
        (call on the Tk thread before the root is destroyed). No callback runs any more. A thread that
        is still busy after that (a library call that cannot be interrupted) is parked: its job is let
        go of on the Tk thread once it ends (:func:`reap_orphans`, :func:`wait_for_workers`)."""
        self.cancel()
        self._closed = True
        if self._after is not None:
            try:
                self.root.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None
        self._polling = False
        end = time.time() + max(0.0, join_timeout)
        for t, _ in list(self._threads.values()):
            t.join(max(0.0, end - time.time()))
        while True:                                      # nothing is delivered any more
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        now = time.time()
        for job in list(self.jobs.values()):
            if job.status == 'running':
                job.status = 'cancelled'
                job.finished = now
        parked = set()
        for jid, (t, job) in list(self._threads.items()):
            del self._threads[jid]
            if t.is_alive():
                _orphans.append((t, job))                # still running: its function stays referenced
                parked.add(jid)
            else:
                job._retire()
                tk_gc.release()
        for job in list(self.jobs.values()) + self.history:
            if job.id not in parked:
                job._retire()
        self.jobs.clear()
        self._callbacks.clear()
        reap_orphans()

    # ------------------------------------------------------------------ internals
    def _reap(self) -> None:
        """On the Tk thread: let go of the jobs whose threads have ended and whose end was delivered."""
        for jid, (t, job) in list(self._threads.items()):
            if t.is_alive() or job.status == 'running':
                continue
            del self._threads[jid]
            job._retire()
            tk_gc.release()
        if _orphans:
            reap_orphans()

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
        self._reap()
        tk_gc.collect_due()
        if self.active or self._threads or not self._queue.empty():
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
            _strip_frames(e)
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
