"""Playback and recording for the desktop program (Windows audio through the standard library).

* :class:`Player` plays int16 PCM: it writes a temporary WAV and hands it to
  ``winsound.PlaySound(path, SND_FILENAME | SND_ASYNC)``; :meth:`Player.stop` is
  ``PlaySound(None, 0)``. On other systems it falls back to ``afplay`` / ``aplay`` / ``paplay`` when
  one is installed.
* :class:`Recorder` records from the default microphone through the winmm ``waveIn*`` functions
  (ctypes), 22050 Hz mono 16-bit by default, and keeps a running peak level for a meter.

Both fail gracefully: :func:`playback_available` / :func:`recording_available` say whether there is
a way to play or a capture device, and the errors are :class:`AudioError` with a readable message.
"""
from __future__ import annotations

import ctypes
import logging
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import List, Optional

import numpy as np

from ..errors import VoiceForgeError
from ..wavio import write_wav

log = logging.getLogger('voiceforge.gui.audio')

__all__ = ['AudioError', 'Player', 'Recorder', 'playback_available', 'recording_available', 'input_devices',
           'level_dbfs', 'RECORD_RATE']

RECORD_RATE = 22050


class AudioError(VoiceForgeError):
    """Playback or recording is not possible (no device, device busy, unsupported system)."""


def level_dbfs(pcm: np.ndarray) -> float:
    """Peak level of int16 samples in dBFS (-inf for silence)."""
    x = np.asarray(pcm)
    if not x.size:
        return float('-inf')
    peak = float(np.max(np.abs(x.astype(np.int32))))
    return 20.0 * math.log10(peak / 32768.0) if peak > 0 else float('-inf')


# =============================================================================================
# playback
# =============================================================================================
def _fallback_player() -> Optional[List[str]]:
    for exe in ('afplay', 'paplay', 'aplay'):
        p = shutil.which(exe)
        if p:
            return [p] + (['-q'] if exe == 'aplay' else [])
    return None


def playback_available() -> bool:
    """True when :class:`Player` can make a sound here."""
    if sys.platform == 'win32':
        try:
            import winsound  # noqa: F401
            return True
        except ImportError:                     # pragma: no cover
            return False
    return _fallback_player() is not None


class Player:
    """Plays int16 PCM asynchronously; one sound at a time (a new one stops the old one)."""

    def __init__(self):
        self._dir: Optional[str] = None
        self._n = 0
        self._ends_at = 0.0
        self._proc: Optional[subprocess.Popen] = None
        self.last_path: Optional[str] = None
        self.muted = False                      # tests set this: everything works except the sound

    def _tmp(self) -> str:
        if self._dir is None or not os.path.isdir(self._dir):
            self._dir = tempfile.mkdtemp(prefix='vfgui_audio_')
        return self._dir

    def play(self, pcm: np.ndarray, rate: int) -> float:
        """Start playing; returns the duration in seconds. Raises :class:`AudioError`."""
        pcm = np.asarray(pcm)
        if pcm.dtype != np.int16:
            pcm = np.clip(np.round(pcm.astype(np.float64)), -32768, 32767).astype(np.int16)
        if not pcm.size:
            raise AudioError('there is no audio to play (the result is empty)')
        self.stop()
        self._n += 1
        path = os.path.join(self._tmp(), 'play_%d.wav' % self._n)
        write_wav(path, pcm, int(rate))
        self._cleanup_old(keep=path)
        return self.play_file(path, duration=len(pcm) / float(rate))

    def play_file(self, path: str, duration: Optional[float] = None) -> float:
        """Play a WAV file asynchronously; returns its duration (s) when known."""
        if duration is None:
            try:
                from ..wavio import wav_info
                duration = wav_info(path).seconds
            except (VoiceForgeError, OSError, ValueError):
                duration = 0.0
        self.last_path = path
        if not self.muted:
            if sys.platform == 'win32':
                import winsound
                try:
                    winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
                except RuntimeError as e:
                    raise AudioError('Windows could not play the sound (%s). Is an output device enabled?' % e) from None
            else:
                cmd = _fallback_player()
                if not cmd:
                    raise AudioError('no audio player found (install aplay, paplay or afplay), or save the WAV '
                                     'and open it in a player')
                self._proc = subprocess.Popen(cmd + [path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._ends_at = time.time() + float(duration or 0.0)
        return float(duration or 0.0)

    def stop(self) -> None:
        """Stop the current sound (no error when nothing plays)."""
        self._ends_at = 0.0
        if self.muted:
            return
        if sys.platform == 'win32':
            try:
                import winsound
                winsound.PlaySound(None, 0)
            except (ImportError, RuntimeError):
                pass
        elif self._proc is not None:
            try:
                self._proc.terminate()
            except OSError:
                pass
            self._proc = None

    def is_playing(self) -> bool:
        """True until the expected end of the current sound."""
        return time.time() < self._ends_at

    def remaining(self) -> float:
        return max(0.0, self._ends_at - time.time())

    def _cleanup_old(self, keep: str) -> None:
        d = self._dir
        if not d:
            return
        for fn in os.listdir(d):
            p = os.path.join(d, fn)
            if p != keep:
                try:
                    os.remove(p)
                except OSError:                 # still open by the sound system; next time
                    pass

    def close(self) -> None:
        self.stop()
        if self._dir:
            shutil.rmtree(self._dir, ignore_errors=True)
            self._dir = None


# =============================================================================================
# recording (winmm waveIn through ctypes)
# =============================================================================================
WAVE_MAPPER = 0xFFFFFFFF
WAVE_FORMAT_PCM = 1
CALLBACK_NULL = 0
WHDR_DONE = 0x1
WHDR_PREPARED = 0x2
MMSYSERR_NOERROR = 0


class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [('wFormatTag', ctypes.c_ushort), ('nChannels', ctypes.c_ushort), ('nSamplesPerSec', ctypes.c_uint32),
                ('nAvgBytesPerSec', ctypes.c_uint32), ('nBlockAlign', ctypes.c_ushort),
                ('wBitsPerSample', ctypes.c_ushort), ('cbSize', ctypes.c_ushort)]


class WAVEHDR(ctypes.Structure):
    pass


WAVEHDR._fields_ = [('lpData', ctypes.c_void_p), ('dwBufferLength', ctypes.c_uint32),
                    ('dwBytesRecorded', ctypes.c_uint32), ('dwUser', ctypes.c_size_t), ('dwFlags', ctypes.c_uint32),
                    ('dwLoops', ctypes.c_uint32), ('lpNext', ctypes.POINTER(WAVEHDR)), ('reserved', ctypes.c_size_t)]


class WAVEINCAPSW(ctypes.Structure):
    _fields_ = [('wMid', ctypes.c_ushort), ('wPid', ctypes.c_ushort), ('vDriverVersion', ctypes.c_uint32),
                ('szPname', ctypes.c_wchar * 32), ('dwFormats', ctypes.c_uint32), ('wChannels', ctypes.c_ushort),
                ('wReserved1', ctypes.c_ushort)]


def _winmm():
    if sys.platform != 'win32':
        raise AudioError('recording from a microphone is available on Windows only; record a WAV with another '
                         'program and load it instead')
    try:
        return ctypes.windll.winmm
    except (OSError, AttributeError) as e:      # pragma: no cover
        raise AudioError('winmm.dll is not available: %s' % e) from None


def _mm_error(winmm, code: int, what: str) -> AudioError:
    buf = ctypes.create_unicode_buffer(256)
    try:
        winmm.waveInGetErrorTextW(code, buf, 256)
        text = buf.value
    except (OSError, AttributeError):
        text = ''
    return AudioError('%s failed (MMSYSERR %d%s)' % (what, code, ': ' + text if text else ''))


def input_devices() -> List[str]:
    """Names of the capture devices (empty when there are none or on other systems)."""
    if sys.platform != 'win32':
        return []
    try:
        winmm = _winmm()
        n = int(winmm.waveInGetNumDevs())
    except (AudioError, OSError):
        return []
    out = []
    for i in range(n):
        caps = WAVEINCAPSW()
        if winmm.waveInGetDevCapsW(ctypes.c_size_t(i), ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
            out.append(caps.szPname)
        else:
            out.append('device %d' % i)
    return out


def recording_available() -> bool:
    """True when a capture device exists (Windows)."""
    return bool(input_devices())


class Recorder:
    """Record mono 16-bit PCM from the default (or a numbered) capture device.

        rec = Recorder()
        rec.start()
        ... rec.level_db, rec.seconds while it runs ...
        pcm = rec.stop()          # int16 numpy array at rec.rate

    ``max_seconds`` stops the recording automatically (the data is kept)."""

    def __init__(self, rate: int = RECORD_RATE, device: Optional[int] = None, block_ms: int = 50, n_buffers: int = 8,
                 max_seconds: float = 120.0):
        self.rate = int(rate)
        self.device = WAVE_MAPPER if device is None else int(device)
        self.block = max(256, int(self.rate * block_ms / 1000))
        self.n_buffers = max(2, int(n_buffers))
        self.max_seconds = float(max_seconds)
        self._handle = ctypes.c_void_p()
        self._headers: List[WAVEHDR] = []
        self._buffers: List[ctypes.Array] = []
        self._chunks: List[np.ndarray] = []
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._lock = threading.Lock()
        self.level_db = float('-inf')
        self.error: Optional[str] = None
        self._samples = 0

    # ------------------------------------------------------------------ state
    @property
    def recording(self) -> bool:
        return self._running

    @property
    def seconds(self) -> float:
        return self._samples / float(self.rate)

    def pcm(self) -> np.ndarray:
        """The samples recorded so far (int16)."""
        with self._lock:
            return np.concatenate(self._chunks) if self._chunks else np.zeros(0, np.int16)

    # ------------------------------------------------------------------ control
    def start(self) -> None:
        """Open the device and start capturing. Raises :class:`AudioError` (no device, busy...)."""
        if self._running:
            return
        winmm = _winmm()
        if int(winmm.waveInGetNumDevs()) == 0:
            raise AudioError('no microphone or other recording device was found; plug one in, or load a WAV file')
        fmt = WAVEFORMATEX(WAVE_FORMAT_PCM, 1, self.rate, self.rate * 2, 2, 16, 0)
        self._handle = ctypes.c_void_p()
        rc = winmm.waveInOpen(ctypes.byref(self._handle), ctypes.c_uint(self.device), ctypes.byref(fmt),
                              ctypes.c_size_t(0), ctypes.c_size_t(0), ctypes.c_uint32(CALLBACK_NULL))
        if rc != MMSYSERR_NOERROR:
            raise _mm_error(winmm, rc, 'opening the recording device')
        self._headers, self._buffers, self._chunks = [], [], []
        self._samples = 0
        self.level_db = float('-inf')
        self.error = None
        try:
            for _ in range(self.n_buffers):
                buf = ctypes.create_string_buffer(self.block * 2)
                hdr = WAVEHDR()
                hdr.lpData = ctypes.cast(buf, ctypes.c_void_p)
                hdr.dwBufferLength = self.block * 2
                rc = winmm.waveInPrepareHeader(self._handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
                if rc != MMSYSERR_NOERROR:
                    raise _mm_error(winmm, rc, 'preparing a recording buffer')
                self._buffers.append(buf)
                self._headers.append(hdr)
                rc = winmm.waveInAddBuffer(self._handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
                if rc != MMSYSERR_NOERROR:
                    raise _mm_error(winmm, rc, 'queueing a recording buffer')
            rc = winmm.waveInStart(self._handle)
            if rc != MMSYSERR_NOERROR:
                raise _mm_error(winmm, rc, 'starting the recording')
        except AudioError:
            self._close(winmm)
            raise
        self._running = True
        self._thread = threading.Thread(target=self._pump, name='vf-recorder', daemon=True)
        self._thread.start()

    def stop(self) -> np.ndarray:
        """Stop and close the device; returns everything recorded (int16)."""
        if self._thread is not None:
            self._running = False
            self._thread.join(timeout=2.0)
            self._thread = None
        if self._handle:
            winmm = _winmm()
            winmm.waveInStop(self._handle)
            winmm.waveInReset(self._handle)             # returns the partly filled buffers
            for i in range(len(self._headers)):
                self._take(i, requeue=False, winmm=winmm)
            self._close(winmm)
        self._running = False
        return self.pcm()

    # ------------------------------------------------------------------ internals
    def _pump(self) -> None:
        winmm = _winmm()
        i = 0
        while self._running:
            if self._headers[i].dwFlags & WHDR_DONE:
                self._take(i, requeue=True, winmm=winmm)
                i = (i + 1) % len(self._headers)
                if self.seconds >= self.max_seconds:
                    self._running = False
                    break
            else:
                time.sleep(0.01)

    def _take(self, i: int, requeue: bool, winmm) -> None:
        hdr = self._headers[i]
        if not hdr.dwFlags & WHDR_DONE:
            return
        n = int(hdr.dwBytesRecorded) // 2
        if n:
            data = np.frombuffer(ctypes.string_at(hdr.lpData, n * 2), dtype='<i2').copy()
            with self._lock:
                self._chunks.append(data)
                self._samples += n
            self.level_db = level_dbfs(data)
        hdr.dwBytesRecorded = 0
        hdr.dwFlags = WHDR_PREPARED
        if requeue and self._running:
            rc = winmm.waveInAddBuffer(self._handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
            if rc != MMSYSERR_NOERROR:
                self.error = str(_mm_error(winmm, rc, 'requeueing a recording buffer'))
                self._running = False

    def _close(self, winmm) -> None:
        for hdr in self._headers:
            try:
                winmm.waveInUnprepareHeader(self._handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
            except OSError:
                pass
        try:
            winmm.waveInClose(self._handle)
        except OSError:
            pass
        self._handle = ctypes.c_void_p()
        self._headers = []
        self._buffers = []
