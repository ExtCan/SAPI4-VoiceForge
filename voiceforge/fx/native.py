"""ctypes bridge to the streaming C effect library (``tools/fantasiax/fxdsp``, 64-bit test DLL).

The C library is what Fantasia X runs live inside MS Agent; this wrapper lets Python run the very
same code, for the parity tests (``tests/test_fx_parity.py``) and to preview exactly what the live
engine will do. Nothing here is needed for normal offline use (:func:`voiceforge.fx.apply`).

    >>> from voiceforge.fx import native
    >>> if native.available():
    ...     out = native.apply(pcm, 22050, chain, events)      # same as fx.apply, run by the C code
    ...     with native.NativeChain(22050, chain) as ch:          # or stream it yourself
    ...         y = ch.process(block)

The DLL is ``%VOICEFORGE_FXDSP%`` if set, else ``tools/fantasiax/fxdsp/fxdsp64.dll`` (build it with
``tools/fantasiax/fxdsp/build.cmd``; :func:`build` runs that).
"""
from __future__ import annotations

import ctypes
import logging
import os
import subprocess
from typing import Any, Iterable, Optional, Sequence

import numpy as np

from ..errors import EngineError, VoiceForgeError
from .events import normalize_events

log = logging.getLogger('voiceforge.fx.native')

_HERE = os.path.dirname(os.path.abspath(__file__))
FXDSP_DIR = os.path.abspath(os.path.join(_HERE, '..', '..', 'tools', 'fantasiax', 'fxdsp'))
_lib: Optional[ctypes.CDLL] = None
_lib_path: Optional[str] = None


def dll_path() -> Optional[str]:
    """Path of the 64-bit fxdsp DLL, or None when it is not built."""
    env = os.environ.get('VOICEFORGE_FXDSP')
    if env:
        return env if os.path.isfile(env) else None
    p = os.path.join(FXDSP_DIR, 'fxdsp64.dll')
    return p if os.path.isfile(p) else None


def build(name: str = 'fxdsp64', timeout: float = 300.0) -> str:
    """Build the DLL with MSVC (``build.cmd NAME``); returns its path. Windows only."""
    if os.name != 'nt':
        raise EngineError('building fxdsp needs Windows and MSVC')
    cmd = os.path.join(FXDSP_DIR, 'build.cmd')
    p = subprocess.run(['cmd', '/c', cmd, name], capture_output=True, text=True, timeout=timeout,
                       creationflags=0x08000000)
    out = os.path.join(FXDSP_DIR, name + '.dll')
    if p.returncode != 0 or not os.path.isfile(out):
        raise EngineError('fxdsp build failed: %s' % (p.stdout + p.stderr)[-800:])
    return out


def _load(path: Optional[str] = None) -> ctypes.CDLL:
    global _lib, _lib_path
    path = path or dll_path()
    if not path:
        raise EngineError('the fxdsp DLL is not built (run tools/fantasiax/fxdsp/build.cmd)')
    if _lib is not None and _lib_path == path:
        return _lib
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        raise EngineError('the fxdsp test DLL is 64-bit; this Python is 32-bit')
    lib = ctypes.CDLL(path)
    lib.fx_version.restype = ctypes.c_char_p
    lib.fx_last_error.restype = ctypes.c_char_p
    lib.fx_chain_create.restype = ctypes.c_void_p
    lib.fx_chain_create.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    lib.fx_chain_latency.restype = ctypes.c_int
    lib.fx_chain_latency.argtypes = [ctypes.c_void_p]
    lib.fx_chain_process.restype = ctypes.c_int
    lib.fx_chain_process.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int16), ctypes.c_int,
                                     ctypes.POINTER(ctypes.c_int16)]
    lib.fx_chain_event.restype = ctypes.c_int
    lib.fx_chain_event.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_longlong, ctypes.c_char_p]
    lib.fx_chain_flush.restype = ctypes.c_int
    lib.fx_chain_flush.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int16), ctypes.c_int]
    lib.fx_chain_reset.argtypes = [ctypes.c_void_p]
    lib.fx_chain_destroy.argtypes = [ctypes.c_void_p]
    lib.fx_chain_stage_count.restype = ctypes.c_int
    lib.fx_chain_stage_count.argtypes = [ctypes.c_void_p]
    lib.fx_chain_stage_name.restype = ctypes.c_char_p
    lib.fx_chain_stage_name.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.fx_chain_faults.restype = ctypes.c_int
    lib.fx_chain_faults.argtypes = [ctypes.c_void_p]
    if hasattr(lib, 'fx_chain_utterance'):          # 1.2.0: whole utterances (emotion styles)
        lib.fx_chain_is_utterance.restype = ctypes.c_int
        lib.fx_chain_is_utterance.argtypes = [ctypes.c_void_p]
        lib.fx_chain_set_kit.restype = ctypes.c_int
        lib.fx_chain_set_kit.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        lib.fx_chain_set_text.restype = ctypes.c_int
        lib.fx_chain_set_text.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        lib.fx_chain_utterance.restype = ctypes.c_longlong
        lib.fx_chain_utterance.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int16), ctypes.c_longlong]
        lib.fx_chain_utterance_read.restype = ctypes.c_longlong
        lib.fx_chain_utterance_read.argtypes = [ctypes.c_void_p, ctypes.c_longlong, ctypes.POINTER(ctypes.c_int16),
                                                ctypes.c_longlong]
        lib.fx_chain_map_pos.restype = ctypes.c_longlong
        lib.fx_chain_map_pos.argtypes = [ctypes.c_void_p, ctypes.c_longlong]
        lib.fx_chain_map_segments.restype = ctypes.c_int
        lib.fx_chain_map_segments.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_double), ctypes.c_int]
    _lib, _lib_path = lib, path
    return lib


def available() -> bool:
    """True when the 64-bit DLL exists and loads."""
    try:
        _load()
        return True
    except (EngineError, OSError):
        return False


def version() -> str:
    return _load().fx_version().decode()


def _json(chain: Any) -> str:
    if isinstance(chain, str):
        return chain
    from . import chain_to_json
    return chain_to_json(chain)


class NativeChain:
    """One streaming C chain (``fx_chain``). ``process`` takes int16 blocks and returns the same
    number of samples, delayed by :attr:`latency`; ``flush`` returns the tail and resets."""

    def __init__(self, sr: int, chain: Any, seed: int = 1, dll: Optional[str] = None):
        self._lib = _load(dll)
        self._h = self._lib.fx_chain_create(int(sr), _json(chain).encode('utf-8'), int(seed) & 0xFFFFFFFF)
        if not self._h:
            raise VoiceForgeError('fxdsp rejected the chain: %s' % (self._lib.fx_last_error() or b'').decode('utf-8', 'replace'))
        self.sr = int(sr)
        self.latency = int(self._lib.fx_chain_latency(self._h))

    def process(self, pcm: np.ndarray) -> np.ndarray:
        x = np.ascontiguousarray(pcm, dtype=np.int16)
        y = np.empty_like(x)
        if len(x):
            self._lib.fx_chain_process(self._h, x.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)), len(x),
                                       y.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)))
        return y

    def event(self, type_: int, pos: int, text: str = '') -> None:
        self._lib.fx_chain_event(self._h, int(type_), int(pos), (text or '').encode('utf-8'))

    def flush(self) -> np.ndarray:
        y = np.zeros(max(1, self.latency), dtype=np.int16)
        n = self._lib.fx_chain_flush(self._h, y.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)), len(y))
        return y[:n]

    def reset(self) -> None:
        self._lib.fx_chain_reset(self._h)

    def stages(self) -> list[str]:
        return [self._lib.fx_chain_stage_name(self._h, i).decode() for i in range(self._lib.fx_chain_stage_count(self._h))]

    def faults(self) -> int:
        return int(self._lib.fx_chain_faults(self._h))

    # ---- whole utterances (fxdsp 1.2.0) ----------------------------------------------------------
    def _need_utterance_api(self) -> None:
        if not hasattr(self._lib, 'fx_chain_utterance'):
            raise EngineError('this fxdsp DLL is older than 1.2.0 (no whole-utterance engine); rebuild it')

    @property
    def is_utterance(self) -> bool:
        """True when the chain has an emotion style (it does not stream; use :meth:`utterance`)."""
        return hasattr(self._lib, 'fx_chain_is_utterance') and bool(self._lib.fx_chain_is_utterance(self._h))

    def set_kit(self, path: Optional[str]) -> None:
        """Use the .vfkit file at ``path`` for the emotion styles (None: the line's own vowel)."""
        self._need_utterance_api()
        if self._lib.fx_chain_set_kit(self._h, os.fsencode(path) if path else None) != 0:
            raise VoiceForgeError('fxdsp cannot use the kit: %s' % (self._lib.fx_last_error() or b'').decode('utf-8', 'replace'))

    def set_text(self, text: Optional[str]) -> None:
        """The next utterance's text, in place of the EV_TEXT events (None: the events)."""
        self._need_utterance_api()
        self._lib.fx_chain_set_text(self._h, None if text is None else text.encode('utf-8'))

    def utterance(self, pcm: np.ndarray) -> np.ndarray:
        """Process a whole utterance (events first): returns the output, longer with an emotion
        style; :meth:`map_pos` / :meth:`posmap` move positions. Clears the events and the text."""
        self._need_utterance_api()
        x = np.ascontiguousarray(pcm, dtype=np.int16)
        m = int(self._lib.fx_chain_utterance(self._h, x.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)), len(x)))
        if m < 0:
            raise EngineError('fxdsp could not process the utterance')
        y = np.zeros(m, dtype=np.int16)
        if m:
            self._lib.fx_chain_utterance_read(self._h, 0, y.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)), m)
        self._n_in, self._n_out = len(x), m
        return y

    def map_pos(self, pos: int) -> int:
        """Output position of input sample ``pos`` of the last utterance."""
        self._need_utterance_api()
        return int(self._lib.fx_chain_map_pos(self._h, int(pos)))

    def posmap(self) -> Any:
        """The last utterance's position map as a :class:`voiceforge.fx.emotion.PosMap`."""
        self._need_utterance_api()
        from .emotion import PosMap
        k = int(self._lib.fx_chain_map_segments(self._h, None, 0))
        buf = (ctypes.c_double * max(1, 4 * k))()
        self._lib.fx_chain_map_segments(self._h, buf, k)
        segs = [tuple(buf[4 * i:4 * i + 4]) for i in range(k)]
        return PosMap(segs, getattr(self, '_n_in', 0), getattr(self, '_n_out', 0))

    def close(self) -> None:
        if getattr(self, '_h', None):
            self._lib.fx_chain_destroy(self._h)
            self._h = None

    def __enter__(self) -> 'NativeChain':
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def __del__(self) -> None:          # pragma: no cover - finaliser
        try:
            self.close()
        except Exception:
            pass


def apply_ex(pcm: np.ndarray, sr: int, chain: Any, events: Optional[Iterable[Any]] = None, seed: int = 1,
             text: Optional[str] = None, kit: Any = None, check_faults: bool = True) -> tuple[np.ndarray, Any]:
    """Run ``chain`` over a whole utterance in the C library like :func:`voiceforge.fx.apply_ex`
    (``fx_chain_utterance``): returns ``(int16 output, PosMap)``. ``kit``: a .vfkit path or a
    :class:`voiceforge.fx.emotion.Kit` (saved to a temporary file for the DLL)."""
    import tempfile
    x = np.asarray(pcm)
    if x.dtype != np.int16:
        x = np.clip(np.floor(np.asarray(x, dtype=np.float64) * 32768.0 + 0.5), -32768, 32767).astype(np.int16)
    tmp = None
    try:
        with NativeChain(sr, chain, seed) as ch:
            if kit is not None and not isinstance(kit, (str, bytes, os.PathLike)):
                fd, tmp = tempfile.mkstemp(suffix='.vfkit')
                os.close(fd)
                kit.save(tmp)
                kit = tmp
            if kit is not None:
                try:
                    ch.set_kit(os.fspath(kit))
                except VoiceForgeError:
                    pass                    # like emotion.resolve_kit: an unusable kit -> the line's own vowel
            if text is not None:
                ch.set_text(text)
            for e in normalize_events(events):
                ch.event(e.type, e.pos, e.text)
            y = ch.utterance(x)
            if check_faults and ch.faults():
                raise EngineError('fxdsp stage fault in the utterance run: %s' % ch.stages())
            return y, ch.posmap()
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass


def apply(pcm: np.ndarray, sr: int, chain: Any, events: Optional[Iterable[Any]] = None, seed: int = 1,
          block: Any = 512, check_faults: bool = True) -> np.ndarray:
    """Run ``chain`` through the C library like :func:`voiceforge.fx.apply`: same length, latency
    removed. ``block``: block size, or a sequence of sizes cycled through (to exercise streaming).
    Events are delivered just before the block that contains their position."""
    x = np.asarray(pcm)
    if x.dtype != np.int16:
        x = np.clip(np.floor(np.asarray(x, dtype=np.float64) * 32768.0 + 0.5), -32768, 32767).astype(np.int16)
    evs = normalize_events(events)
    sizes: Sequence[int] = list(block) if isinstance(block, (list, tuple)) else [int(block)]
    out = []
    with NativeChain(sr, chain, seed) as ch:
        pos, ei, bi = 0, 0, 0
        while pos < len(x):
            n = max(1, int(sizes[bi % len(sizes)]))
            bi += 1
            end = min(len(x), pos + n)
            while ei < len(evs) and evs[ei].pos < end:
                ch.event(evs[ei].type, evs[ei].pos, evs[ei].text)
                ei += 1
            out.append(ch.process(x[pos:end]))
            pos = end
        while ei < len(evs):
            ch.event(evs[ei].type, evs[ei].pos, evs[ei].text)
            ei += 1
        out.append(ch.flush())
        if check_faults and ch.faults():
            raise EngineError('fxdsp stage fault (input beyond the declared look-ahead): %s' % ch.stages())
        lat = ch.latency
    y = np.concatenate(out) if out else np.zeros(0, dtype=np.int16)
    return y[lat:lat + len(x)]
