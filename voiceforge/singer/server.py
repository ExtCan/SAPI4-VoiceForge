"""The singer the FL Studio plugin starts: ``python -m voiceforge.singer serve``.

It talks :mod:`.protocol` over its standard input and output. A reader thread takes the plugin's messages as
they come (and keeps the newest plugin time, so a render that takes a while still knows where FL Studio is);
the main loop hands them to the :class:`voiceforge.singer.session.Session` and sends back its edits. Learned
phrases are rendered by a second process (:class:`voiceforge.singer.worker.ProcessWorker`).

Nothing but protocol frames may reach the plugin's pipe: :func:`protocol_streams` moves the pipes off the
standard file descriptors and points standard output at standard error.

The singer asks Windows to run it at full speed (:func:`full_speed`): a process without a window counts as
background work, which Windows may slow down to save power.

The main loop never does anything that takes long besides singing: FL Studio may start playing at any moment.
The voice list is sent at once without the TruVoice and TTS3000 voices; a separate process lists those (it starts
their engines, which takes seconds) and the whole list follows when it is done.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
from typing import Any, BinaryIO, List, Optional, Tuple

from .protocol import VERSION, ProtocolError, edit_message, read_message, write_message

log = logging.getLogger('voiceforge.singer.server')

__all__ = ['Server', 'protocol_streams', 'serve', 'list_voices_elsewhere', 'full_speed']

#: status messages at most this often while something changes (s)
STATUS_EVERY = 0.25
#: the learned notes are sent to the plugin (to save in the project) at most this often while they change (s)
STATE_EVERY = 1.0
#: the main loop wakes up at least this often (s): background renders, status
TICK = 0.02
#: the process that lists the TruVoice and TTS3000 voices is given this long (s)
VOICES_TIMEOUT = 120.0
#: VoiceForge's folder (where ``python -m voiceforge.singer`` runs)
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class Server:
    """Serves one plugin over ``inp`` / ``out`` (binary streams). ``worker``: 'process' (a second process renders
    learned phrases), 'inline' (this process does, between messages: tests) or 'none'. ``warm``: get each voice
    ready (and time it) before it sings."""

    def __init__(self, inp: BinaryIO, out: BinaryIO, worker: str = 'process', warm: bool = True,
                 log_path: Optional[str] = None):
        self.inp, self.out = inp, out
        self.worker_kind = worker
        self.warm = warm
        self.log_path = log_path
        self.q: 'queue.Queue[Any]' = queue.Queue()
        self.clock_t = 0
        self.rate = 48000
        self.session: Any = None
        self.worker: Any = None
        self._wlock = threading.Lock()
        self._status: Optional[dict] = None
        self._status_t = 0.0
        self._state_v = (-1, -1)
        self._state_t = 0.0
        self.sent_edits = 0
        self._voices_wanted: Optional[bool] = None
        self._voices_thread: Optional[threading.Thread] = None
        self._warm_later = False
        #: the plugin's number for its newest hello (the C++ plugin numbers them; None: it does not). Blocks of an
        #: older number come from before that hello and are ignored, so the two never mix up their sample counts.
        self.session_no: Optional[int] = None
        self._reader_session: Optional[int] = None

    # ------------------------------------------------------------------ io
    def send(self, header: dict, payload: bytes = b'') -> None:
        with self._wlock:
            write_message(self.out, header, payload)

    def _reader(self) -> None:
        try:
            while True:
                m = read_message(self.inp)
                if m is None:
                    break
                h = m[0]
                kind = h.get('type')
                if kind == 'hello' and h.get('session') is not None:
                    self._reader_session = h.get('session')
                    self.clock_t = 0                 # a new session counts its samples from 0
                elif kind == 'block' and _same_session(h.get('session'), self._reader_session):
                    try:
                        t = int(h.get('t', 0)) + (0 if h.get('offline') else int(h.get('n', 0)))
                    except (TypeError, ValueError):
                        t = self.clock_t
                    if t > self.clock_t or t < self.clock_t - self.rate:
                        self.clock_t = t
                self.q.put(m)
        except (OSError, ValueError, ProtocolError) as e:
            log.error('reading from the plugin: %s', e)
        finally:
            self.q.put(None)

    # ------------------------------------------------------------------ the loop
    def run(self) -> int:
        """Serve until the plugin says bye or closes the pipe. Returns the exit code."""
        threading.Thread(target=self._reader, name='voiceforge-singer-reader', daemon=True).start()
        try:
            while True:
                try:
                    batch = [self.q.get(timeout=TICK)]
                except queue.Empty:
                    batch = []
                while True:
                    try:
                        batch.append(self.q.get_nowait())
                    except queue.Empty:
                        break
                for m in batch:
                    if m is None or not self._handle(*m):
                        return 0
                self._step()
        finally:
            self.close()

    def _step(self) -> None:
        """The session's work (re-plans, learned phrases) and what the plugin should hear of it."""
        if self._voices_wanted is not None and (self.session is None or not self.session.playing):
            engines, self._voices_wanted = self._voices_wanted, None
            self._voices(engines)
        if self.session is None:
            return
        if self._warm_later and not self.session.playing:
            self._warm_later = False
            self.session.warm()
            self._maybe_status(force=True)
        if self.worker_kind == 'inline' and self.worker is not None:
            self.worker.run(limit=1)
        try:
            self._send_edits(self.session.work())
        except Exception:                        # noqa: BLE001 - one bad step must not end the singing
            self._error('singing', traceback.format_exc())
        self._maybe_status()
        self._maybe_state()

    def _send_edits(self, edits: List[Any]) -> None:
        for e in edits:
            h, p = edit_message(e)
            self.send(h, p)
            self.sent_edits += 1

    def _handle(self, h: dict, payload: bytes) -> bool:
        kind = h.get('type')
        try:
            if kind == 'block':
                if self.session is None or not _same_session(h.get('session'), self.session_no):
                    if h.get('offline'):         # (sent before the newest hello: nothing waits for it)
                        self._ack(h)
                    return True
                was = self.session.playing
                self.session.block(h)
                # a play has ended: the notes it taught go to the plugin at once (a project saved now has them;
                # in an export before the block's ack, which the plugin waits for)
                ended = was and not self.session.playing
                if h.get('offline'):             # an export: the plugin waits for this block's edits
                    self._send_edits(self.session.work())
                    if ended:
                        self._maybe_state(force=True)
                    self._ack(h)
                elif ended:
                    self._maybe_state(force=True)
            elif kind == 'hello':
                self._hello(h)
            elif kind == 'settings':
                self._settings(h.get('settings') or {})
            elif kind == 'forget':
                if self.session is not None:
                    self.session.forget()
                    self._maybe_state(force=True)
                    self._maybe_status(force=True)
            elif kind == 'get_state':
                self._maybe_state(force=True)
            elif kind == 'voices':
                # (asking TruVoice / TTS3000 for their voices uses the engines the singing uses: not while it sings)
                self._voices_wanted = bool(h.get('engines', True))
            elif kind == 'bye':
                return False
            else:
                self._error('message', 'unknown message type %r' % kind)
        except Exception:                        # noqa: BLE001
            self._error(str(kind), traceback.format_exc())
            if kind == 'block' and h.get('offline'):
                self._ack(h)
        return True

    def _ack(self, block: dict) -> None:
        a = {'type': 'ack', 't': int(block.get('t') or 0)}
        if block.get('session') is not None:
            a['session'] = block['session']
        self.send(a)

    def _hello(self, h: dict) -> None:
        from .session import Session
        self.rate = int(h.get('rate') or 48000)
        self.session_no = h.get('session')
        if self.worker is None:
            self.worker = self._make_worker()
        self.session = Session(self.rate, h.get('settings') or {}, h.get('state') or {}, worker=self.worker,
                               clock=lambda: self.clock_t)
        if self.warm:
            self.session.warm()
        st = self.session.status()
        ready = {'type': 'ready', 'v': VERSION, 'latency': st['latency'], 'status': st}
        if self.session_no is not None:
            ready['session'] = self.session_no
        self.send(ready)
        self._status, self._status_t = st, time.monotonic()

    def _settings(self, settings: dict) -> None:
        if self.session is None:
            return
        old = (self.session.voice_key, self.session.lyrics.text, self.session.settings.get('latency'))
        self.session.configure(settings)
        new = (self.session.voice_key, self.session.lyrics.text, self.session.settings.get('latency'))
        if self.warm and new != old:
            if self.session.playing:
                # the measuring takes seconds and the lookahead cannot change while FL Studio plays: after it stops
                self.session.warm(measure=False)
                self._warm_later = True
            else:
                self.session.warm()
        self._maybe_status(force=True)

    def _make_worker(self) -> Any:
        from .worker import InlineWorker, ProcessWorker
        if self.worker_kind == 'process':
            try:
                return ProcessWorker(log_path=self.log_path)
            except Exception as e:               # noqa: BLE001 - sing without learned phrases rather than not at all
                log.error('cannot start the background renderer: %s', e)
                return None
        if self.worker_kind == 'inline':
            return InlineWorker()
        return None

    def _voices(self, engines: bool) -> None:
        """The voices the plugin offers: at once without TruVoice and TTS3000; with ``engines``, the whole list
        when a separate process has listed it (that starts their engines: seconds the singing must not wait)."""
        from .voices import list_voices
        try:
            self.send({'type': 'voices', 'voices': list_voices(include_engines=False)})
        except Exception:                        # noqa: BLE001
            self._error('voices', traceback.format_exc())
            return
        if engines and (self._voices_thread is None or not self._voices_thread.is_alive()):
            self._voices_thread = threading.Thread(target=self._all_voices, name='voiceforge-singer-voices',
                                                   daemon=True)
            self._voices_thread.start()

    def _all_voices(self) -> None:
        """(A thread, which only waits for the other process) the whole voice list, to the plugin."""
        vs = list_voices_elsewhere()
        if vs is None:
            return
        try:
            self.send({'type': 'voices', 'voices': vs})
        except (OSError, ValueError):
            pass                                 # the plugin has gone meanwhile

    def _maybe_status(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._status_t < STATUS_EVERY:
            return
        st = self.session.status()
        if force or st != self._status:
            self.send(dict(st, type='status'))
            self._status = st
        self._status_t = now

    def _maybe_state(self, force: bool = False) -> None:
        s = self.session
        if s is None:
            return
        v = (s.score.version, s.score.ranges_version)
        now = time.monotonic()
        if force or (v != self._state_v and now - self._state_t >= STATE_EVERY and not s.playing):
            self.send({'type': 'state', 'state': s.state()})
            self._state_v, self._state_t = v, now

    def _error(self, where: str, text: str) -> None:
        log.error('%s: %s', where, text)
        try:
            self.send({'type': 'error', 'text': '%s: %s' % (where, text.strip().splitlines()[-1] if text else '')})
        except OSError:
            pass

    def close(self) -> None:
        if self.worker is not None and hasattr(self.worker, 'close'):
            self.worker.close()
            self.worker = None


def full_speed() -> bool:
    """Windows: take this process out of power throttling ("EcoQoS"). Windows counts a process without a window as
    background work and may run it at a low clock or on a slow core, which made the singer render twice as slowly
    as it can; it must keep up with FL Studio. True when Windows took it (False elsewhere, and on Windows before
    10, version 1709)."""
    if os.name != 'nt':
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class _State(ctypes.Structure):          # PROCESS_POWER_THROTTLING_STATE
            _fields_ = [('Version', wintypes.ULONG), ('ControlMask', wintypes.ULONG), ('StateMask', wintypes.ULONG)]
        k = ctypes.WinDLL('kernel32', use_last_error=True)
        k.GetCurrentProcess.restype = wintypes.HANDLE
        k.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k.SetProcessInformation.restype = wintypes.BOOL
        # version 1; the execution speed is ours to set (PROCESS_POWER_THROTTLING_EXECUTION_SPEED), and it is: not
        # throttled. 4 = ProcessPowerThrottling.
        st = _State(1, 1, 0)
        return bool(k.SetProcessInformation(k.GetCurrentProcess(), 4, ctypes.byref(st), ctypes.sizeof(st)))
    except (OSError, AttributeError):
        return False


def list_voices_elsewhere(timeout: float = VOICES_TIMEOUT) -> Optional[List[dict]]:
    """Every voice that can sing (:func:`voiceforge.singer.voices.list_voices`), listed by another Python process
    (``python -m voiceforge.singer voices --json``); None when that fails (the reason is logged)."""
    cmd = [sys.executable, '-X', 'utf8', '-m', 'voiceforge.singer', 'voices', '--json']
    try:
        r = subprocess.run(cmd, cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.SubprocessError) as e:
        log.warning('listing the voices: %s', e)
        return None
    if r.returncode != 0:
        why = r.stderr.decode('utf-8', 'replace').strip().splitlines()
        log.warning('listing the voices: it ended with %d%s', r.returncode, (': ' + why[-1]) if why else '')
        return None
    try:
        vs = json.loads(r.stdout.decode('utf-8'))
    except ValueError as e:
        log.warning('listing the voices: %s', e)
        return None
    return vs if isinstance(vs, list) else None


def _same_session(a: Any, b: Any) -> bool:
    """Do a block's session number and the hello's match (either missing: yes)?"""
    return a is None or b is None or a == b


def protocol_streams() -> Tuple[BinaryIO, BinaryIO]:
    """The plugin's pipes, taken off file descriptors 0 and 1: from now on standard input reads nothing and
    standard output (anything printed, by this process or a helper it starts) goes to standard error."""
    fin, fout = os.dup(0), os.dup(1)
    if os.name == 'nt':
        import msvcrt
        msvcrt.setmode(fin, os.O_BINARY)
        msvcrt.setmode(fout, os.O_BINARY)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    os.dup2(2, 1)
    sys.stdin = open(os.devnull, 'r')
    sys.stdout = sys.stderr
    return os.fdopen(fin, 'rb', buffering=0), os.fdopen(fout, 'wb', buffering=0)


def _log_to(path: Optional[str]) -> None:
    """Standard error (this process's log, and anything its helpers print) into ``path``, when given."""
    if path:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        os.dup2(fd, 2)
        os.close(fd)
        sys.stderr = os.fdopen(2, 'w', encoding='utf-8', errors='replace', buffering=1, closefd=False)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format='%(asctime)s singer %(process)d %(levelname)s %(name)s: %(message)s')


def serve(log_path: Optional[str] = None, worker: str = 'process') -> int:
    """``python -m voiceforge.singer serve``: serve the plugin on standard input / output."""
    _log_to(log_path)
    inp, out = protocol_streams()
    fast = full_speed()
    log.info('singer started (python %s)%s', sys.version.split()[0],
             '' if fast or os.name != 'nt' else ': Windows may slow it down (power throttling stays on)')
    try:
        return Server(inp, out, worker=worker, log_path=log_path).run()
    finally:
        log.info('singer stopped')
