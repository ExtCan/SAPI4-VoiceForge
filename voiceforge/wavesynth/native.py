"""ctypes bridge to the Wave Synth in C (``tools/fantasiax/fxdsp/ws_*.c``, in the 64-bit test DLL fxdsp64.dll).

The C Wave Synth is what Fantasia X runs live inside MS Agent: the reader's utterance (its synthesis segments)
in, the Wave Synth voice out at the stream's rate. This wrapper lets Python run the very same code, for the
parity tests (``tests/test_wavesynth_native.py``) and to hear exactly what the live engine will play. The DLL is
not needed to use the Wave Synth offline (:mod:`voiceforge.wavesynth`); the live engine's pitch rules here
(:func:`live_pitch`, :func:`tag_pitch`, :func:`line_pitch_ratio`) are plain Python, and
:func:`voiceforge.wavesynth.render` follows them, so the page sounds as MS Agent does.

    >>> from voiceforge import wavesynth
    >>> from voiceforge.wavesynth import native
    >>> if native.available():
    ...     with native.NativeVoice(wavesynth.to_engine(wavesynth.preset('Robot'))) as v:
    ...         pcm = v.render_line(line, 22050)          # == native.live_render(line, settings), within 1 LSB

:func:`live_render` is the reference: :func:`voiceforge.wavesynth.engine.render_settings` resampled to the
stream's rate as :func:`voiceforge.wavio.resample` does, rounded to 16 bits. The DLL is the one
:mod:`voiceforge.fx.native` loads (``%VOICEFORGE_FXDSP%`` or ``tools/fantasiax/fxdsp/fxdsp64.dll``).
"""
from __future__ import annotations

import ctypes
import json
import math
import re
import struct
from typing import Any, Dict, Optional, Sequence, Tuple, Union

import numpy as np

from ..errors import EngineError, ValidationError
from ..fx import native as fxnative
from .engine import render_settings
from .line import LinePhone, PhoneLine

__all__ = ['available', 'NativeVoice', 'live_render', 'live_pitch', 'segments_line', 'segment_record', 'np_sum',
           'np_interp', 'np_box', 'LIVE_RATE', 'SEGMENT_BYTES', 'READER_PITCH', 'PITCH_RANGE', 'tag_pitch',
           'line_pitch_ratio']

#: the rate of MS Agent's stream from a Microsoft voice (Sam, Mary, Mike)
LIVE_RATE = 22050
#: one synthesis segment record of msttssyn.dll (its structure S)
SEGMENT_BYTES = 80
SEED = 7                           # voiceforge.wavesynth.SEED (not imported: the package imports this module)
#: the readers' own pitch (ITTSAttributes::PitchGet of msttssyn.dll before anyone sets it)
READER_PITCH = {'sam': 100, 'mary': 169, 'mike': 113}
#: the Pitch range of the Wave Synth page (voiceforge.wavesynth.voice.PARAMS['pitch'])
PITCH_RANGE = (40.0, 400.0)

_ready: Dict[int, bool] = {}

_P_I16 = ctypes.POINTER(ctypes.c_int16)
_P_I32 = ctypes.POINTER(ctypes.c_int)
_P_I64 = ctypes.POINTER(ctypes.c_longlong)
_P_F64 = ctypes.POINTER(ctypes.c_double)


def _lib(dll: Optional[str] = None) -> ctypes.CDLL:
    lib = fxnative._load(dll)
    if not all(hasattr(lib, f) for f in ('ws_create', 'ws_render_segments', 'ws_np_box', 'ws_set_pitch')):
        raise EngineError('this fxdsp DLL has no Wave Synth or an older one (rebuild tools/fantasiax/fxdsp/build.cmd)')
    if not _ready.get(id(lib)):
        lib.ws_create.restype = ctypes.c_void_p
        lib.ws_create.argtypes = [ctypes.c_char_p, ctypes.c_uint]
        lib.ws_destroy.restype = None
        lib.ws_destroy.argtypes = [ctypes.c_void_p]
        lib.ws_voice_rate.restype = ctypes.c_int
        lib.ws_voice_rate.argtypes = [ctypes.c_void_p]
        lib.ws_voice_speed.restype = ctypes.c_double
        lib.ws_voice_speed.argtypes = [ctypes.c_void_p]
        lib.ws_voice_pitch.restype = ctypes.c_double
        lib.ws_voice_pitch.argtypes = [ctypes.c_void_p]
        lib.ws_set_pitch.restype = ctypes.c_int
        lib.ws_set_pitch.argtypes = [ctypes.c_void_p, ctypes.c_double]
        lib.ws_render_line.restype = ctypes.c_longlong
        lib.ws_render_line.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_char_p),
                                       _P_I64, _P_I64, _P_F64, ctypes.c_int, _P_F64, _P_F64, ctypes.c_int]
        lib.ws_render_segments.restype = ctypes.c_longlong
        lib.ws_render_segments.argtypes = [ctypes.c_void_p, ctypes.c_char_p, _P_I32, ctypes.c_int, ctypes.c_int,
                                           ctypes.c_int]
        lib.ws_read.restype = ctypes.c_longlong
        lib.ws_read.argtypes = [ctypes.c_void_p, ctypes.c_longlong, _P_I16, ctypes.c_longlong]
        lib.ws_map_pos.restype = ctypes.c_longlong
        lib.ws_map_pos.argtypes = [ctypes.c_void_p, ctypes.c_longlong]
        lib.ws_segments_line.restype = ctypes.c_int
        lib.ws_segments_line.argtypes = [ctypes.c_char_p, _P_I32, ctypes.c_int, ctypes.c_int, ctypes.c_char_p,
                                         _P_I64, _P_I64, _P_F64, ctypes.c_int, _P_F64, _P_F64, _P_I32]
        lib.ws_np_sum.restype = ctypes.c_double
        lib.ws_np_sum.argtypes = [_P_F64, ctypes.c_longlong]
        lib.ws_np_interp.restype = None
        lib.ws_np_interp.argtypes = [_P_F64, ctypes.c_longlong, _P_F64, _P_F64, ctypes.c_longlong, _P_F64]
        lib.ws_np_box.restype = ctypes.c_int
        lib.ws_np_box.argtypes = [_P_F64, ctypes.c_longlong, ctypes.c_longlong]
        _ready[id(lib)] = True
    return lib


def available() -> bool:
    """True when the 64-bit DLL exists, loads and has the Wave Synth."""
    try:
        _lib()
        return True
    except (EngineError, OSError):
        return False


def _error(lib: ctypes.CDLL, what: str) -> str:
    e = lib.fx_last_error()
    return '%s: %s' % (what, e.decode('utf-8', 'replace') if e else 'failed')


def _f64(a: Any) -> np.ndarray:
    return np.ascontiguousarray(np.asarray(a, np.float64))


def _ptr(a: np.ndarray, kind: Any) -> Any:
    return a.ctypes.data_as(kind)


class NativeVoice:
    """A Wave Synth voice in C: engine settings (:func:`voiceforge.wavesynth.to_engine`, a dict or its JSON) and
    the seed. :meth:`render_line` and :meth:`render_segments` return int16 at the rate asked for."""

    def __init__(self, settings: Union[dict, str], seed: int = SEED, dll: Optional[str] = None):
        self._lib = _lib(dll)
        js = settings if isinstance(settings, str) else json.dumps(settings)
        self._h = self._lib.ws_create(js.encode('utf-8'), int(seed) & 0xFFFFFFFF)
        if not self._h:
            raise ValidationError(_error(self._lib, 'the C Wave Synth refused the settings'))

    @property
    def rate(self) -> int:
        """The voice's own sample rate."""
        return int(self._lib.ws_voice_rate(self._handle()))

    @property
    def speed(self) -> float:
        return float(self._lib.ws_voice_speed(self._handle()))

    @property
    def pitch(self) -> float:
        """The voice's pitch (its 'pitch' setting, Hz); setting it changes the lines spoken after it, as a
        voice made with that setting would speak them (Fantasia X follows MS Agent's pitch so)."""
        return float(self._lib.ws_voice_pitch(self._handle()))

    @pitch.setter
    def pitch(self, hz: float) -> None:
        if self._lib.ws_set_pitch(self._handle(), float(hz)) != 0:
            raise ValidationError(_error(self._lib, 'bad pitch'))

    def _handle(self) -> int:
        if not self._h:
            raise EngineError('the voice is closed')
        return self._h

    def _read(self, n: int) -> np.ndarray:
        out = np.zeros(max(0, n), np.int16)
        if n > 0:
            got = self._lib.ws_read(self._handle(), 0, _ptr(out, _P_I16), n)
            if got != n:
                raise EngineError('ws_read returned %d of %d samples' % (got, n))
        return out

    def render_line(self, line: PhoneLine, out_rate: Optional[int] = None) -> np.ndarray:
        """``line`` spoken by the voice: int16 at ``out_rate`` (None: the voice's own rate)."""
        lib, h = self._lib, self._handle()
        ph = list(line.phones)
        n = len(ph)
        names = (ctypes.c_char_p * max(1, n))(*[p.name.encode('ascii', 'replace') for p in ph])
        starts = np.ascontiguousarray([p.start for p in ph], np.int64)
        ends = np.ascontiguousarray([p.end for p in ph], np.int64)
        amps = _f64([p.amp for p in ph])
        t, hz = _f64(line.f0_times), _f64(line.f0_hz)
        if len(t) != len(hz):
            raise ValidationError('the pitch curve has %d times and %d values' % (len(t), len(hz)))
        r = lib.ws_render_line(h, int(line.rate), n, names, _ptr(starts, _P_I64), _ptr(ends, _P_I64),
                               _ptr(amps, _P_F64), len(t), _ptr(t, _P_F64), _ptr(hz, _P_F64),
                               int(out_rate or self.rate))
        if r < 0:
            raise EngineError(_error(lib, 'the C Wave Synth could not speak the line'))
        return self._read(int(r))

    def render_segments(self, records: bytes, nout: Sequence[int], line_rate: int = LIVE_RATE,
                        out_rate: Optional[int] = None) -> np.ndarray:
        """The line of a Microsoft engine utterance, from its segment records (:data:`SEGMENT_BYTES` each) and
        the samples each became, as Fantasia X gets them live: int16 at ``out_rate`` (None: ``line_rate``)."""
        lib, h = self._lib, self._handle()
        count = len(nout)
        if len(records) != count * SEGMENT_BYTES:
            raise ValidationError('%d segment counts but %d bytes of records' % (count, len(records)))
        no = np.ascontiguousarray(nout, np.int32)
        r = lib.ws_render_segments(h, bytes(records), _ptr(no, _P_I32), count, int(line_rate),
                                   int(out_rate or line_rate))
        if r < 0:
            raise EngineError(_error(lib, 'the C Wave Synth could not speak the utterance'))
        return self._read(int(r))

    def map_pos(self, pos: int) -> int:
        """Where input sample ``pos`` of the last line is in the last output."""
        return int(self._lib.ws_map_pos(self._handle(), int(pos)))

    def close(self) -> None:
        if self._h:
            self._lib.ws_destroy(self._h)
            self._h = None

    def __enter__(self) -> 'NativeVoice':
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def __del__(self) -> None:          # pragma: no cover - finaliser
        try:
            self.close()
        except Exception:
            pass


def live_pitch(pitch: float, ratio: float) -> float:
    """The Wave Synth's pitch live in MS Agent when the reader's pitch is ``ratio`` times its own (MS Agent's pitch
    for the character, or ITTSAttributes::PitchSet, over :data:`READER_PITCH`): ``pitch`` times ``ratio``, kept
    within the page's Pitch range (or at ``pitch``, if that lies outside it). Fantasia X does the same
    (tools/fantasiax/fxchain.cpp, WsChain::SetPitchScale)."""
    if not ratio > 0:
        return pitch
    lo, hi = min(PITCH_RANGE[0], pitch), max(PITCH_RANGE[1], pitch)
    return min(hi, max(lo, pitch * ratio))


def tag_pitch(text: str, own: float, now: Optional[float] = None) -> Tuple[float, float]:
    """(the line's pitch, the pitch after it): the pitch tags of ``text`` as Microsoft's readers keep them.
    ``\\Pit=N\\`` asks for pitch N until the next tag (also in later texts), ``\\Rst\\`` for the reader's own
    pitch ``own`` again; ``now`` is the pitch asked for before the text (default: ``own``). The line's pitch is
    the pitch asked for at each spoken character (not a space, not in a tag) averaged on a log scale, to 1/1000
    Hz: just that pitch when it does not change after the first word. Fantasia X does the same (tools/fantasiax/FantasiaX.cpp,
    TagPitch); the Wave Synth sets the middle of each line's intonation from it (:func:`line_pitch_ratio`)."""
    now = float(own if now is None else now)
    runs: list = []                                    # [pitch, spoken characters], in the text's order

    def spoken(c: str) -> None:
        if c.isspace():
            return
        if not runs or runs[-1][0] != now:
            runs.append([now, 0])
        runs[-1][1] += 1

    i, n = 0, len(text)
    while i < n:
        if text[i] != '\\':
            spoken(text[i])
            i += 1
            continue
        j = text.find('\\', i + 1)
        if j < 0:                                      # no closing backslash: not a tag, spoken
            for c in text[i:]:
                spoken(c)
            break
        t = ''.join(c for c in text[i + 1:j] if not c.isspace()).lower()
        if t.startswith('pit=') and len(t) > 4:
            v = _wtof(t[4:])
            if 0 < v < 65536:
                now = v
        elif t == 'rst':
            now = float(own)
        i = j + 1
    line = runs[0][0] if runs else now
    if any(r[0] != line for r in runs):
        total = 0.0
        count = 0
        for v, k in runs:
            total += float(k) * math.log(v)
            count += k
        # to 1/1000 Hz: the same number as in Fantasia X, whose log and exp may differ in the last bit
        line = math.floor(math.exp(total / float(count)) * 1000.0 + 0.5) / 1000.0
    return line, now


def _wtof(s: str) -> float:
    """The number at the start of ``s`` as the C library's _wtof reads it (0 when there is none)."""
    m = re.match(r'[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?', s)
    return float(m.group(0)) if m else 0.0


def line_pitch_ratio(text: str, reader: str) -> float:
    """How far the pitch tags of ``text`` move the line's pitch from the reader's own (:func:`tag_pitch` over
    :data:`READER_PITCH`): 1.0 without tags, or for a reader that is not Sam, Mary or Mike."""
    own = READER_PITCH.get(str(reader or '').lower())
    if not own or '\\' not in (text or ''):
        return 1.0
    return tag_pitch(text, own)[0] / float(own)


def live_render(line: PhoneLine, settings: dict, seed: int = SEED, out_rate: int = LIVE_RATE) -> np.ndarray:
    """What the live engine plays for ``line``, made in numpy: the Wave Synth's sound resampled to ``out_rate``
    and rounded to 16 bits (the reference of the C engine)."""
    from ..wavio import resample
    pcm, rate = render_settings(line, settings, seed)
    if rate == out_rate:
        return pcm
    y = resample(pcm.astype(np.float64), rate, out_rate)
    return np.clip(np.rint(y), -32768, 32767).astype(np.int16)


def segment_record(name: str, unit: int, dur: float, t: Sequence[float] = (), f0: Sequence[int] = (),
                   amp: Sequence[float] = ()) -> bytes:
    """One synthesis segment record (msttssyn.dll's structure S, :data:`SEGMENT_BYTES`), for tests."""
    n = len(t)
    if not (len(f0) == len(amp) == n and n <= 5):
        raise ValidationError('a segment has up to 5 points, each with a time, a pitch and an amplitude')
    raw = bytearray(SEGMENT_BYTES)
    nm = name.encode('ascii')[:15]
    raw[:len(nm)] = nm
    struct.pack_into('<h', raw, 0x10, int(unit))
    struct.pack_into('<f', raw, 0x14, float(dur))
    struct.pack_into('<i', raw, 0x18, n)
    for i in range(n):
        struct.pack_into('<f', raw, 0x1c + 4 * i, float(t[i]))
        struct.pack_into('<h', raw, 0x30 + 2 * i, int(f0[i]))
        struct.pack_into('<f', raw, 0x3c + 4 * i, float(amp[i]))
    return bytes(raw)


def segments_line(records: bytes, nout: Sequence[int], line_rate: int = LIVE_RATE,
                  dll: Optional[str] = None) -> PhoneLine:
    """The line the C engine builds from segment records (for the tests: it must equal
    PhoneLine.from_timeline of the Timeline the engine's dump gives)."""
    lib = _lib(dll)
    count = len(nout)
    if len(records) != count * SEGMENT_BYTES:
        raise ValidationError('%d segment counts but %d bytes of records' % (count, len(records)))
    no = np.ascontiguousarray(nout, np.int32)
    total = int(no.sum()) if count else 0
    max_f0 = int(np.ceil(total / float(line_rate) / 0.005)) + 8
    names = ctypes.create_string_buffer(16 * max(1, count))
    starts = np.zeros(max(1, count), np.int64)
    ends = np.zeros(max(1, count), np.int64)
    amps = np.zeros(max(1, count), np.float64)
    t = np.zeros(max_f0, np.float64)
    hz = np.zeros(max_f0, np.float64)
    nf0 = ctypes.c_int(0)
    r = lib.ws_segments_line(bytes(records), _ptr(no, _P_I32), count, int(line_rate), names, _ptr(starts, _P_I64),
                             _ptr(ends, _P_I64), _ptr(amps, _P_F64), max_f0, _ptr(t, _P_F64), _ptr(hz, _P_F64),
                             ctypes.byref(nf0))
    if r < 0:
        raise EngineError(_error(lib, 'ws_segments_line'))
    raw = names.raw
    phones = [LinePhone(raw[16 * i:16 * i + 16].split(b'\0', 1)[0].decode('ascii', 'replace'), int(starts[i]),
                        int(ends[i]), float(amps[i])) for i in range(count)]
    k = min(int(nf0.value), max_f0)
    return PhoneLine(int(line_rate), phones, t[:k].copy(), hz[:k].copy())


def np_sum(a: Any, dll: Optional[str] = None) -> float:
    """numpy's pairwise sum, computed by the C code (a test of its numpy twin)."""
    x = _f64(a)
    return float(_lib(dll).ws_np_sum(_ptr(x, _P_F64), len(x)))


def np_interp(x: Any, xp: Any, fp: Any, dll: Optional[str] = None) -> np.ndarray:
    """np.interp(x, xp, fp), computed by the C code."""
    x, xp, fp = _f64(x), _f64(xp), _f64(fp)
    out = np.zeros(len(x), np.float64)
    _lib(dll).ws_np_interp(_ptr(x, _P_F64), len(x), _ptr(xp, _P_F64), _ptr(fp, _P_F64), len(xp), _ptr(out, _P_F64))
    return out


def np_box(x: Any, w: int, dll: Optional[str] = None) -> np.ndarray:
    """The Wave Synth's moving average (:func:`voiceforge.wavesynth.dsp.box`), computed by the C code."""
    y = _f64(x).copy()
    if _lib(dll).ws_np_box(_ptr(y, _P_F64), len(y), int(w)) != 0:
        raise EngineError(_error(_lib(dll), 'ws_np_box'))
    return y
