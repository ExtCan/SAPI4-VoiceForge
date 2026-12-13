"""Bit-exact Python port of the msttssyn.dll synthesis back end (Sam, Mary, Mike, custom voices).

Spec: ``docs/formats/ms-dsp.md``. Engine: msttssyn.dll 4.0.4.2512, image base 0x63670000. Every
routine below mirrors one routine of the engine; its VA is given in the docstring. Given the same
segment list, :class:`Synthesizer` produces the same float32 output buffer as the engine, bit for
bit (verified against the DLL's own routines and against real SAPI 4 renders, see
``tests/test_ms_synth.py`` and ``tests/test_ms_pipeline.py``).

The model (ms-dsp.md section 0) is pitch-synchronous residual-excited LPC::

    Segment (unit, dur, t[], f0[], amp[])            driver 0x63681cb2
      -> decode unit                                 0x636719fa  (LSF->LPC 0x63678470, IFFT 0x63684b60)
      -> new pitch-period train                      0x636710da
      -> excitation (copy / reverse / cross-fade)    0x63671429, 0x636713b8, 0x6367131b
      -> all-pole 1/A(z) per source frame            0x636712d5  (memory carried across units)
      -> CFG effects FIR / IIR / reverb              0x63671943, 0x636719a0, 0x63680189
      -> optional rate converter, clip, int16        0x636781cf..., 0x63681e9e, 0x63671ebc

Floating point: the engine runs the x87 with 53-bit precision, so each arithmetic step is an IEEE
double operation and values are rounded to float32 only where the code stores them to memory. The
port keeps those rounding points (``f32`` below, float32 array stores, or ``astype(np.float32)``).
The split-radix IFFT, the LSF->LPC cascade and the period cross-fade are vectorised with numpy
over frames / samples without changing any operation order (each element is still computed by the
same sequence of double operations), so the results stay bit-identical to the scalar original.

Only numpy and the standard library are used; the 'python' speaking path works on any platform.
The rate converters need the coefficient tables in the engine DLL's .rdata (read from the file
with :func:`voiceforge.paths.msttssyn_dll`, so the pack's extracted copy works everywhere).
"""
from __future__ import annotations

import functools
import logging
import math
import struct
from array import array
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

import numpy as np

from ..errors import EngineError, FormatError
from . import inventory as inv_mod

log = logging.getLogger('voiceforge.ms.synth')

__all__ = [
    'Segment', 'Synthesizer', 'DecodedUnit', 'Reverb', 'Resampler', 'MsvcrtRand',
    'render_unit', 'natural_segment', 'to_pcm16', 'irvfft', 'lsf_to_lpc', 'map_period',
    'pitch_marks', 'REVERB_PRESETS', 'RESAMPLERS',
]

F32 = np.float32
NOISE_GAIN = float(np.float32(0.02))            # .rdata 0x6369e2a0, used at 0x63671db4
_SQRT_HALF = float(np.float32(0.7071067690849304))   # .rdata 0x636a0288 (IFFT butterflies)
_TWO_PI = 6.283185307179586                     # .rdata 0x6369fea0 (LSF -> LPC)
_JITTER_SCALE = 0.000244140625                  # 2^-12, reverb delay jitter (0x636801ff..0x63680214)
ENGINE_IMAGE_BASE = 0x63670000
# map_period's weight for the one entry past the fade table. The engine reads whatever float follows
# its malloc'ed table there (heap metadata; different in every process, so the original engine's
# output is not reproducible for such periods: ms-dsp.md 6.4). 0.0 continues the raised cosine
# ((cos(pi) + 1) / 2) and matches the engine runs where that stray float is negligible.
FADE_PAST_END = 0.0


def f32(x: float) -> float:
    """Round a double to IEEE single like an x87 ``fstp dword`` (overflow gives +-inf)."""
    return array('f', (x,))[0]


def ftol(x: float) -> int:
    """MSVCRT ``_ftol``: truncation toward zero; NaN, inf and out-of-range values give the x87
    "integer indefinite" -2**31."""
    if not math.isfinite(x) or not -2147483648.0 <= x < 2147483648.0:
        return -2147483648
    return int(x)


def _i32(v: int) -> int:
    """Wrap a Python int to signed 32 bits (x86 integer arithmetic)."""
    return ((v + 0x80000000) & 0xFFFFFFFF) - 0x80000000


def _fdiv(a: float, b: float) -> float:
    """x87 division with IEEE semantics (inf / NaN instead of ZeroDivisionError)."""
    if b == 0.0:
        if a == 0.0 or a != a:
            return math.nan
        return math.copysign(math.inf, a) * math.copysign(1.0, b)
    return a / b


# ============================================================================================
# segments
# ============================================================================================
@dataclass
class Segment:
    """One synthesis request, the 0x50-byte record ``S`` the driver 0x63681cb2 consumes.

    ``S`` layout (ms-dsp.md 2.3): ``char name[16]`` @0, ``short unit`` @0x10 (Inventory unit,
    0 = silence), ``float dur`` @0x14 (seconds), ``int n`` @0x18, ``float t[5]`` @0x1c (fractions of
    ``dur``), ``short f0[5]`` @0x30 (Hz), ``float amp[5]`` @0x3c (linear amplitude multipliers).

    A non-silence segment needs at least two points (the engine reads past the arrays with fewer)
    and at most five. ``name`` is informative (the phone); the back end never reads it."""
    unit: int
    dur: float
    t: List[float] = field(default_factory=list)
    f0: List[int] = field(default_factory=list)
    amp: List[float] = field(default_factory=list)
    name: str = ''

    @classmethod
    def silence(cls, dur: float) -> 'Segment':
        """A ``\\Pau``-style silence (message 0x14: name SIL, unit 0, n 0, dur in seconds)."""
        return cls(0, float(dur), [], [], [], 'SIL')

    @property
    def n(self) -> int:
        return len(self.t)

    def to_dict(self) -> dict:
        return {'name': self.name, 'unit': int(self.unit), 'dur': float(self.dur), 't': [float(v) for v in self.t],
                'f0': [int(v) for v in self.f0], 'amp': [float(v) for v in self.amp]}

    @classmethod
    def from_dict(cls, d: dict) -> 'Segment':
        return cls(int(d['unit']), float(d['dur']), list(d.get('t', [])), [int(v) for v in d.get('f0', [])],
                   list(d.get('amp', [])), d.get('name', ''))

    def pack(self) -> bytes:
        """The exact 0x50-byte engine record."""
        n = len(self.t)
        if n > 5 or len(self.f0) != n or len(self.amp) != n:
            raise FormatError('segment %r: t/f0/amp must have the same length <= 5' % self.name)
        name = self.name.encode('latin-1', 'replace')[:15]
        return (name.ljust(16, b'\0') + struct.pack('<hxxfi', self.unit, self.dur, n)
                + struct.pack('<5f', *(list(self.t) + [0.0] * (5 - n)))
                + struct.pack('<5h', *(list(self.f0) + [0] * (5 - n))) + b'\0\0'
                + struct.pack('<5f', *(list(self.amp) + [0.0] * (5 - n))))

    @classmethod
    def unpack(cls, raw: bytes) -> 'Segment':
        """Inverse of :meth:`pack` (e.g. the ``raw`` field of a ``--dump-segments`` file)."""
        if len(raw) != 0x50:
            raise FormatError('a segment record is 80 bytes, got %d' % len(raw))
        n = max(0, min(5, struct.unpack_from('<i', raw, 0x18)[0]))
        return cls(struct.unpack_from('<h', raw, 0x10)[0], struct.unpack_from('<f', raw, 0x14)[0],
                   list(struct.unpack_from('<%df' % n, raw, 0x1c)), list(struct.unpack_from('<%dh' % n, raw, 0x30)),
                   list(struct.unpack_from('<%df' % n, raw, 0x3c)), raw[:16].split(b'\0', 1)[0].decode('latin-1'))


# ============================================================================================
# MSVCRT rand() (noise table, reverb jitter)
# ============================================================================================
class MsvcrtRand:
    """MSVCRT ``rand()``: ``state = state*214013 + 2531011``, returns ``(state >> 16) & 0x7fff``.

    The generator is per thread and starts at seed 1; msttssyn never calls ``srand``. The noise
    table is built on the thread that opens the voice; the reverb jitter draws from the synthesis
    thread's generator (a fresh thread, so seed 1 again)."""

    def __init__(self, seed: int = 1):
        self.state = seed & 0xFFFFFFFF

    def rand(self) -> int:
        self.state = (self.state * 214013 + 2531011) & 0xFFFFFFFF
        return (self.state >> 16) & 0x7FFF


@functools.lru_cache(maxsize=8)
def _noise(n: int, seed: int) -> np.ndarray:
    """0x63675d45: ``n`` int8 values round_half_away(50 * N(0,1)) from the Box-Muller generator
    0x63675c95 (two ``rand()`` per pair; cos value returned first, sin value cached)."""
    r = MsvcrtRand(seed)
    out = np.zeros(n, np.int8)
    spare: Optional[float] = None
    for i in range(n):
        if spare is not None:
            g, spare = spare, None
        else:
            u1 = r.rand() * 3.0517578125e-05
            u2 = r.rand() * 3.0517578125e-05
            rad = math.sqrt(math.log(1.0 - u1) * -2.0)
            th = u2 * 6.283185307179586
            g = f32(rad * math.cos(th))
            spare = f32(rad * math.sin(th))
        v = g * 50.0
        v = v + 0.5 if v > 0.0 else v - 0.5
        out[i] = ((ftol(v) + 128) & 0xFF) - 128          # low byte only (mov [esi+edi], al)
    out.setflags(write=False)
    return out


def noise_table(n: int = 22050, seed: int = 1) -> np.ndarray:
    """The engine's 1-second int8 Gaussian noise table (read-only array, cached)."""
    return _noise(int(n), int(seed))


@functools.lru_cache(maxsize=4)
def _fade(n: int) -> np.ndarray:
    """0x63685172: raised-cosine table ``f32((cos(pi*k/n) - -1.0) * 0.5)``, k < n (inv+0x38)."""
    t = np.array([f32((math.cos(math.pi / n * k) - -1.0) * 0.5) for k in range(n)], np.float64)
    t.setflags(write=False)
    return t


# ============================================================================================
# inverse real FFT (0x63684b60): Sorensen split-radix IRVFFT, vectorised over frames
# ============================================================================================
def _butterfly_bases(idd: int, n: int, n2: int) -> np.ndarray:
    """Start indices of one split-radix butterfly pass (the ``is``/``id`` loop of IRVFFT)."""
    out: List[int] = []
    is_ = 0
    while True:
        out.extend(range(is_, n, idd))
        is_ = 2 * idd - n2
        idd = 4 * idd
        if not is_ < n - 1:
            break
    return np.array(out, np.int64)


@functools.lru_cache(maxsize=4)
def _fft_plan(n: int, m: int) -> tuple:
    """Index sets, twiddles and bit-reversal permutation of the IRVFFT for size n = 2^m.

    Twiddles come from the float32 sine table of 0x636850c0, ``tab[k] = f32(sin(pi*k/n))``,
    k < 2n, with ``cos(x) = tab[k + n/2]``; stage s uses step 2^(s+1) and the j-th twiddle pair
    ``tab[j*step]``, ``tab[3*j*step]``. Within one stage every butterfly touches its own indices
    (checked here), so a stage can be evaluated for all butterflies at once."""
    tab = [0.0] * (2 * n)
    for k in range(1, n // 2):
        s = f32(math.sin(k * (math.pi / n)))
        tab[k] = tab[n - k] = s
        tab[n + k] = tab[2 * n - k] = -s
    tab[n // 2], tab[3 * n // 2] = 1.0, -1.0
    tabv = np.array(tab, np.float64)
    stages = []
    step, n2 = 1, 2 * n
    for _ in range(m - 1):
        idd = n2
        n2 //= 2
        n4, n8 = n2 // 4, n2 // 8
        step *= 2
        b = _butterfly_bases(idd, n, n2)
        lsh = (b, b + n4, b + 2 * n4, b + 3 * n4)
        jsh = tuple(x + n8 for x in lsh) if n4 > 1 else None
        gen = None
        if n8 > 1:
            bb, jj = np.meshgrid(_butterfly_bases(2 * n2, n, n2), np.arange(1, n8), indexing='ij')
            bb, jj = bb.ravel(), jj.ravel()
            g1 = bb + jj
            g5 = bb + n4 - jj
            gen = (g1, g1 + n4, g1 + 2 * n4, g1 + 3 * n4, g5, g5 + n4, g5 + 2 * n4, g5 + 3 * n4,
                   tabv[step * jj], tabv[step * jj + n // 2], tabv[3 * step * jj], tabv[3 * step * jj + n // 2])
        touched = np.concatenate(list(lsh) + list(jsh or ()) + list(gen[:8] if gen else ()))
        if len(np.unique(touched)) != len(touched):        # pragma: no cover - structural invariant
            raise AssertionError('IRVFFT butterflies overlap within a stage')
        stages.append((lsh, jsh, gen))
    perm = np.arange(n)
    j = 0
    for i in range(n - 1):                               # bit reversal (0x6368505c)
        if i < j:
            perm[i], perm[j] = perm[j], perm[i]
        k = n // 2
        while k <= j:
            j -= k
            k //= 2
        j += k
    return stages, _butterfly_bases(4, n, 2), perm


def irvfft(spec: np.ndarray, log2n: int = 9) -> np.ndarray:
    """Inverse real FFT of half-complex spectra, bit-exact port of 0x63684b60 (ms-dsp.md 5.3).

    ``spec`` has shape (n,) or (frames, n) with ``spec[0] = Re X_0``, ``spec[k] = Re X_k``,
    ``spec[n-k] = Im X_k`` and ``spec[n/2] = Re X_{n/2}``. Returns float32
    ``x[t] = (1/n) * sum_k X_k exp(+2j*pi*k*t/n)`` (equal to ``numpy.fft.irfft`` within ~1e-7).

    The original works in place on float32 data with double temporaries; which temporaries the
    compiler spilled to float32 stack slots is reproduced exactly (``r(...)`` below)."""
    x = np.array(spec, np.float32, ndmin=2, copy=True)
    n = x.shape[1]
    if n != 1 << log2n:
        raise FormatError('IFFT size %d is not 2^%d' % (n, log2n))
    stages, b2, perm = _fft_plan(n, log2n)

    def r(v: np.ndarray) -> np.ndarray:                 # x87 fstp dword (then reload as double)
        return v.astype(F32).astype(np.float64)

    def ld(i: np.ndarray) -> np.ndarray:
        return x[:, i].astype(np.float64)

    for lsh, jsh, gen in stages:
        i1, i2, i3, i4 = lsh                              # L-shaped butterflies (0x63684be2..)
        x1, x2, x3, x4 = ld(i1), ld(i2), ld(i3), ld(i4)
        t1 = x1 - x3
        x[:, i1] = x3 + x1
        x[:, i2] = x2 + x2
        x[:, i3] = t1 - (x4 + x4)
        x[:, i4] = t1 - x4 * -2.0
        if jsh is not None:
            j1, j2, j3, j4 = jsh
            y1, y2, y3, y4 = ld(j1), ld(j2), ld(j3), ld(j4)
            t2 = (y4 + y3) * _SQRT_HALF
            t1 = (y2 - y1) * _SQRT_HALF
            x[:, j1] = y1 + y2
            x[:, j2] = y4 - y3
            x[:, j3] = (t2 + t1) * -2.0
            b = t1 - r(t2)
            x[:, j4] = b + b
        if gen is not None:                               # general butterflies (0x63684d89..)
            g1, g2, g3, g4, g5, g6, g7, g8, ss1, cc1, ss3, cc3 = gen
            x1, x2, x3, x4 = ld(g1), ld(g2), ld(g3), ld(g4)
            x5, x6, x7, x8 = ld(g5), ld(g6), ld(g7), ld(g8)
            t1f = r(x1 - x6)
            t2d = x5 - x2
            t3d = x3 + x8
            t4f = r(x4 + x7)
            t5f = r(t1f - t4f)
            t1p = r(t4f + t1f)
            t2p = r(t3d + r(t2d))
            t4pf = r(t2d - t3d)
            x[:, g1] = x1 + x6
            x[:, g5] = x2 + x5
            x[:, g6] = x8 - x3
            x[:, g2] = x4 - x7
            x[:, g3] = ss1 * t4pf + cc1 * t5f
            x[:, g7] = ss1 * t5f - cc1 * t4pf
            x[:, g4] = cc3 * t1p - ss3 * t2p
            x[:, g8] = ss3 * t1p + cc3 * t2p
    a, b = ld(b2), ld(b2 + 1)                            # length-2 butterflies (0x6368501b)
    x[:, b2] = b + a
    x[:, b2 + 1] = a - b
    out = (x[:, perm].astype(np.float64) / float(n)).astype(F32)
    return out[0] if np.ndim(spec) == 1 else out


# ============================================================================================
# LSF -> A(z) (0x63678470), vectorised over frames
# ============================================================================================
def lsf_to_lpc(lsf: np.ndarray) -> np.ndarray:
    """LSF rows (cycles/sample) -> float32 A(z) rows ``[1, a1..ap]``, bit-exact (ms-dsp.md 5.1).

    A row that is not strictly increasing is sorted first (0x63688708 + qsort). Then, in double
    precision, an impulse is pushed through the two cascades ``P = (1+z^-1) prod(1 + A_i z^-1 +
    z^-2)`` (even LSFs, ``A_i = -2cos(2 pi lsf)``) and ``Q = (1-z^-1) prod(...)`` (odd LSFs);
    ``a[k] = f32((P_k + Q_k) * 0.5)``. ``math.cos`` is used per value, as in the verified port."""
    w = np.array(lsf, np.float64, ndmin=2, copy=True)
    nf, p = w.shape
    unsorted = np.any(w[:, 1:] <= w[:, :-1], axis=1)
    if unsorted.any():
        w[unsorted] = np.sort(w[unsorted], axis=1)
    half = p // 2
    ca = np.array([[-2.0 * math.cos(v * _TWO_PI) for v in row] for row in w[:, 0:2 * half:2]]).reshape(nf, half)
    cb = np.array([[-2.0 * math.cos(v * _TWO_PI) for v in row] for row in w[:, 1:2 * half:2]]).reshape(nf, half)
    s1 = np.zeros((nf, half)); s2 = np.zeros((nf, half))
    t1 = np.zeros((nf, half)); t2 = np.zeros((nf, half))
    out = np.zeros((nf, p + 1), np.float64)
    z = 0.0
    for k in range(p + 1):
        xk = 1.0 if k == 0 else 0.0
        P = np.full(nf, xk + z)
        Q = np.full(nf, xk - z)
        z = xk
        for j in range(half):
            nP = ca[:, j] * s1[:, j] + s2[:, j] + P
            s2[:, j] = s1[:, j]
            s1[:, j] = P
            P = nP
            nQ = cb[:, j] * t1[:, j] + t2[:, j] + Q
            t2[:, j] = t1[:, j]
            t1[:, j] = Q
            Q = nQ
        if k:
            out[:, k] = (P + Q) * 0.5
    out[:, 0] = 1.0
    res = out.astype(F32)
    return res[0] if np.ndim(lsf) == 1 else res


# ============================================================================================
# unit decoder (0x636719fa)
# ============================================================================================
@dataclass
class DecodedUnit:
    """The 0x20-byte ``DecUnit`` of 0x636719fa: ``periods`` (signed lengths; < 0 unvoiced, voiced
    frames are negated in whisper mode), ``lpc`` (n, order+1) float32, ``gains`` float32,
    ``exc`` float32 excitation of ``total = sum |period|`` samples."""
    periods: List[int]
    lpc: np.ndarray
    gains: np.ndarray
    exc: np.ndarray

    @property
    def n(self) -> int:
        return len(self.periods)

    @property
    def total(self) -> int:
        return int(sum(abs(p) for p in self.periods))


class _UnitCache:
    """Noise-independent part of a decoded unit: periods, A(z) rows, gains, folded voiced pulses."""
    __slots__ = ('periods', 'lpc', 'gains', 'pulses')

    def __init__(self, periods: List[int], lpc: np.ndarray, gains: np.ndarray, pulses: Dict[int, np.ndarray]):
        self.periods, self.lpc, self.gains, self.pulses = periods, lpc, gains, pulses


def _fill_spectrum(spec: np.ndarray, vec: np.ndarray, k: int, add: bool) -> int:
    """0x6368874c (set A: assign) / 0x636887a7 (set B: add, float32 store): a vector of 2h values
    covers bins k..k+h-1, real parts ``spec[k:k+h] = vec[:h]``, imaginary parts
    ``spec[N-k-h+1 : N-k+1] = vec[h:]`` (bins k+h-1 down to k). Returns k + h."""
    n = len(spec)
    h = len(vec) // 2
    lo = n - k - h + 1
    if add:
        spec[k:k + h] = (spec[k:k + h].astype(np.float64) + vec[:h]).astype(F32)
        spec[lo:lo + h] = (spec[lo:lo + h].astype(np.float64) + vec[h:2 * h]).astype(F32)
    else:
        spec[k:k + h] = vec[:h]
        spec[lo:lo + h] = vec[h:2 * h]
    return k + h


def _fold(t: np.ndarray, L: int) -> np.ndarray:
    """0x6368864b: fold an N-sample pulse into one period of length L (ms-dsp.md 5.4):
    ``m = min(N/2, L); y[0:m] = t[0:m]; y[m:L] = 0; y[j] = f32(y[j] + t[N-L+j])`` for j >= L-m."""
    n = len(t)
    m = min(n // 2, L)
    y = np.zeros(L, np.float64)
    y[:m] = t[:m]
    c = L - m
    y[c:L] = y[c:L].astype(F32).astype(np.float64) + t[n - L + c:n]
    return y.astype(F32)


def _decode_static(inv: inv_mod.Inventory, unit: int) -> _UnitCache:
    """Periods, A(z), gains and the folded voiced pulses of one unit (everything but the noise)."""
    if not 0 < unit < len(inv.units) or inv.units[unit] is None:
        raise FormatError('unit %d does not exist in this Inventory (1..%d, non-empty)' % (unit, inv.n_units))
    u = inv.units[unit]
    periods = [int(v) for v in u.period]
    lpc = lsf_to_lpc(inv_mod.unit_lsf(inv, u)) if u.n_frames else np.zeros((0, inv.lpc_order + 1), F32)
    gains = np.asarray(u.gain, F32)
    n = inv.fft_size
    n_b = len(inv.exc_cb_b)
    spec = np.zeros(n, F32)
    spectra, frames = [], []
    for i, per in enumerate(periods):
        if per <= 0:
            continue
        if n_b and i != 0 and periods[i - 1] >= 0:       # set B: add to the previous spectrum
            k = 1
            for cb, j in zip(inv.exc_cb_b, u.exc[i]):
                k = _fill_spectrum(spec, cb.data[int(j)], k, True)
        else:                                            # set A: absolute
            spec[:] = 0.0
            k = 1
            for cb, j in zip(inv.exc_cb_a, u.exc[i]):
                k = _fill_spectrum(spec, cb.data[int(j)], k, False)
        spectra.append(spec.copy())
        frames.append(i)
    pulses: Dict[int, np.ndarray] = {}
    if spectra:
        pulse = irvfft(np.stack(spectra), inv.fft_log2).astype(np.float64)
        for row, i in zip(pulse, frames):
            t = (float(gains[i]) * row).astype(F32).astype(np.float64)    # 0x636886c6
            pulses[i] = _fold(t, periods[i])
    return _UnitCache(periods, lpc, gains, pulses)


# ============================================================================================
# prosody modification (0x636710da, 0x63671429, 0x636713b8, 0x6367131b)
# ============================================================================================
def _interp(pos: float, times: Sequence[float], vals: Sequence[float], npts: int) -> float:
    """Contour interpolation of 0x636710da / 0x63671429 (ms-dsp.md 6.1): search ``j = 1;
    while j < n-1 and pos > times[j]: j++``, then the line through points j-1 and j (extrapolated
    outside the first/last point; equal times divide by zero like the x87)."""
    j = 1
    if npts - 1 > 1:
        while j < npts - 1 and pos > times[j]:
            j += 1
    t0, t1 = times[j - 1], times[j]
    v0, v1 = vals[j - 1], vals[j]
    return _fdiv((v1 - v0) * (pos - t0), (t1 - t0)) + v0


def pitch_marks(periods: Sequence[int], ratio: float, sr: float, times: Sequence[float],
                f0: Sequence[float], npts: int) -> Tuple[List[int], List[int], List[float]]:
    """0x636710da: lay out the new pitch periods (ms-dsp.md 6.2; the driver always sets pitch
    mode 1, so F0 is in Hz).

    ``periods``: signed source lengths; ``ratio = f32(target / source length)``; ``times``: point
    positions in output samples; ``f0`` in Hz. Returns (lengths, source frame index, sign); sign
    -1 marks the second (time-reversed) use of an unvoiced frame. Voiced frames are used at most 3
    times and follow ``sr/F0`` within [Ls/2, 2 Ls]; unvoiced frames keep their length."""
    A = 0.0
    acc = 0.0
    i = pos = rep = flag = 0
    n = len(periods)
    out_len: List[int] = []
    out_map: List[int] = []
    out_sign: List[float] = []
    while i < n:
        s = float(periods[i])
        if s < 0.0:
            Ls = ftol(-s + 0.5)
            Lt = Ls
            unv = 1
        else:
            F = _interp(pos, times, f0, npts)
            Ls = ftol(s + 0.5)
            Lt = ftol(_fdiv(sr, F))
            if Lt > _i32(2 * Ls):
                Lt = _i32(2 * Ls)
            if Ls > _i32(2 * Lt):
                Lt = int(Ls / 2)
            unv = 0
        te0_d = _fdiv(Lt * -0.5, ratio)
        te0 = f32(te0_d)
        thr = f32(Ls + acc)
        skip = A - te0_d > thr
        if not skip:
            flag = 1 if (unv and rep & 1) else 0
            pos += Lt
            rep += 1
            A = A + _fdiv(Lt, ratio)
            out_len.append(Lt)
            out_map.append(i)
            out_sign.append(-1.0 if flag else 1.0)
        if A - te0 > thr or rep >= 3 or flag == 1 or skip:
            acc = thr
            i += 1
            rep = 0
    return out_len, out_map, out_sign


def map_period(src: np.ndarray, Ls: int, Lt: int, fade: np.ndarray) -> np.ndarray:
    """0x6367131b: change one period's length from Ls to Lt (ms-dsp.md 6.4).

    The engine loops ``for k in 1..m-1`` (m = min(Ls, Lt), ``p += 512/m``, ``w = fade[ftol(p)]``)
    adding a head-aligned copy ``y[k] += w*x[k]`` and then a tail-aligned copy
    ``y[Lt-k] += w*x[Ls-k]``, storing float32 after each addition; ``y[0] = x[0]``. Vectorised: an
    index that gets both copies receives the head copy first exactly when j <= Lt - j (the step
    order of the loop), so ``y = f32(second + f32(first))``.

    For ``m >= 2*len(fade)`` (periods of 1024+ samples, F0 below 21.5 Hz) the last step(s) reach
    ``ftol(p) == len(fade)``: the engine then reads the float *after* its malloc'ed table (heap
    metadata, a different value in every process; ms-dsp.md 6.4). The port uses
    :data:`FADE_PAST_END` (0.0, the raised cosine's own value there) for that entry."""
    n = len(fade)
    x = np.asarray(src, np.float64)
    y = np.zeros(Lt, np.float64)
    y[0] = x[0]
    m = min(Ls, Lt)
    if m > 1:
        p = np.add.accumulate(np.concatenate(([0.5], np.full(m - 1, n / m))))[1:]   # sequential sums
        idx = p.astype(np.int64)                     # 0 < p < n + 0.5, so idx <= n
        w = np.where(idx < n, np.asarray(fade, np.float64)[np.minimum(idx, n - 1)], FADE_PAST_END)
        k = np.arange(1, m)
        head = np.zeros(Lt); has_h = np.zeros(Lt, bool)
        tail = np.zeros(Lt); has_t = np.zeros(Lt, bool)
        head[k] = x[k] * w
        has_h[k] = True
        tail[Lt - k] = w * x[Ls - k]
        has_t[Lt - k] = True
        j = np.arange(Lt)
        both = has_h & has_t
        head_first = j <= Lt - j
        first = np.where(head_first, head, tail)
        second = np.where(head_first, tail, head)
        one = (has_h | has_t) & ~both
        y[one] = (head[one] + tail[one]).astype(F32)                       # x + 0.0
        y[both] = second[both] + first[both].astype(F32).astype(np.float64)
    return y.astype(F32)


def _place_period(src: np.ndarray, Ls: int, Lt: int, g: float, rev: bool, fade: np.ndarray) -> np.ndarray:
    """0x636713b8: reversed copy (2nd use of an unvoiced frame, 0x63671e96), plain copy (Ls == Lt)
    or length change (0x6367131b); then ``f32(g * y)`` when g != 1 (0x63671e79)."""
    if rev:
        y = np.asarray(src[:Lt], F32)[::-1].copy()
    elif Ls == Lt:
        y = np.asarray(src[:Lt], F32).copy()
    else:
        y = map_period(src, Ls, Lt, fade)
    if g != 1.0:
        y = (g * y.astype(np.float64)).astype(F32)
    return y


# ============================================================================================
# CFG post-processing: FIR / IIR (0x63671943 / 0x636719a0) and reverb (0x6367fee8..0x63680189)
# ============================================================================================
def _fir(x: np.ndarray, coef: Sequence[float], mem: array) -> np.ndarray:
    """0x63671943 (CFG kind 2): ``y[n] = sum_k c[k] x[n-k]``, double accumulation in the order
    k = 0, len-1 .. 1, float32 result; ``mem`` (float32) holds the last len inputs."""
    c = [float(v) for v in coef]
    L = len(c)
    y = array('f', bytes(4 * len(x)))
    for i, xi in enumerate(np.asarray(x, F32).tolist()):
        mem[0] = xi
        acc = mem[0] * c[0]
        for k in range(L - 1, 0, -1):
            acc += c[k] * mem[k]
            mem[k] = mem[k - 1]
        y[i] = acc
    return np.frombuffer(y, F32).copy()


def _iir(x: np.ndarray, coef: Sequence[float], mem: array) -> np.ndarray:
    """0x636719a0 (CFG kind 3): ``y[n] = c[0] x[n] + sum_{k>=1} c[k] y[n-k]`` (note the plus);
    ``mem`` (float32) holds past outputs."""
    c = [float(v) for v in coef]
    L = len(c)
    y = array('f', bytes(4 * len(x)))
    for i, xi in enumerate(np.asarray(x, F32).tolist()):
        acc = c[0] * xi
        for k in range(L - 1, 0, -1):
            mem[k] = mem[k - 1]
            acc += c[k] * mem[k]
        y[i] = acc
        mem[0] = acc
    return np.frombuffer(y, F32).copy()


# (send dB, dry dB, delays ms, line gains dB, damp): .rdata structs selected by 0x6367fda2
REVERB_PRESETS: Dict[int, Tuple[float, float, Tuple[float, ...], Tuple[float, ...], float]] = {
    1: (7.0, 9.0, (10.0,), (-0.5,), 0.0),                                   # 0x6371f0a8 RoboSoft Five/Two
    2: (0.0, 0.0, (10.6,), (-10.498,), 0.0),                                # 0x6371f0c8 RoboSoft Four/Three
    3: (-11.0, -4.0, (30.6, 20.83, 14.85, 10.98), (-2.498, -2.2533, -2.7551, -2.5828), 0.0),   # Hall
    4: (-5.0, -5.0, (81.2, 55.3, 35.7, 21.96), (-2.498, -2.2533, -2.7551, -2.5828), 0.0),      # unused
    5: (-3.0, -5.0, (162.4, 110.6, 71.4, 43.92), (-2.498, -2.2533, -2.7551, -2.5828), 0.0),    # Stadium
    6: (-10.0, 0.0, (400.6,), (-10.498,), 0.0),                             # 0x6371f0e8 Space
    7: (6.5, 9.0, (10.0,), (-0.5,), 0.05),                                  # 0x6371f108 RoboSoft Six/One
}


def _db2lin(db: float) -> float:
    """0x6367fbfe: 10^(dB*0.05); below -110 dB gives 0."""
    return 0.0 if db < -110.0 else 10.0 ** (db * 0.05)


class _Line:
    __slots__ = ('g', 'D', 'buf', 'p', 'hist')

    def __init__(self, g: float, D: int):
        self.g, self.D, self.buf, self.p, self.hist = g, D, array('f', bytes(4 * D)), 0, None


class Reverb:
    """CFG kind 4 (preset 1..7): series Schroeder all-pass "reverb", object 0x6367fee8 /
    init 0x6367fdf5 / process 0x63680189 (ms-dsp.md 8.3, docs/formats/ms-dsp.md 8.3).

    ``process`` works in blocks of up to 1024 samples::

        send = g_send * x                          (0x6367ff1d: g_send <= 0 -> 0, == 1 -> copy)
        for each line (in series):  d = buf[p]; v = f32(d*g + send); |v| < 0.001 -> 0
                                    buf[p] = v (or the type-6 tap FIR of the v history)
                                    send = f32(d - v*g); p += 1; p >= end -> 0
        x = clip(g_dry * x + send, -32768, 32767)  (0x6367ff87, skipped when g_dry <= 0)

    with ``D = max(2, ftol(f32(delay_ms) * f32(sr*0.001)))`` and ``end = ftol(D * scale)``.

    Delay jitter (correction to notes/ms-dsp.md, found by the review / B5): at the end of every
    call (also n = 0) the object stores ``r = f32(rand() * 2^-12)`` (MSVCRT rand of the
    synthesis thread, 0x636801ff..0x63680214); the next call starts with
    ``scale = f32(1 - f32(damp) * r)`` (0x63680195..0x636801a8). Only preset 7 has damp != 0
    (0.05), so RoboSoft One / Six get a comb delay that jumps between D and ~0.6 D per segment.
    ``rng`` is that thread generator; it must be shared by every reverb object of a synthesizer."""

    def __init__(self, preset: int, sr: int = 22050, rng: Optional[MsvcrtRand] = None):
        if preset not in REVERB_PRESETS:
            raise FormatError('reverb preset %r outside 1..7 (the engine dereferences it as a pointer)' % (preset,))
        snd, dry, delays, gains, damp = REVERB_PRESETS[preset]
        self.preset = preset
        self.damp = f32(damp)
        self.g_send = f32(_db2lin(f32(snd)))
        self.g_dry = f32(_db2lin(f32(dry)))
        sr_ms = f32(sr * f32(0.001))
        self.lines = [_Line(f32(_db2lin(f32(g))), max(2, ftol(f32(d) * sr_ms))) for d, g in zip(delays, gains)]
        self.taps: Optional[List[float]] = None
        self.rng = rng if rng is not None else MsvcrtRand(1)
        self.jitter = 0.0        # obj+0x2c
        self.scale = 1.0         # obj+0x30

    def set_taps(self, coef: Optional[Sequence[float]]) -> None:
        """CFG kind 6 (0x6367fe99): FIR applied to the value written into every delay line;
        None removes them (CFG 0 sets the tap count to 0)."""
        if coef is None or not len(coef):
            self.taps = None
            for ln in self.lines:
                ln.hist = None
            return
        self.taps = [f32(c) for c in coef]
        for ln in self.lines:
            ln.hist = array('f', bytes(4 * len(self.taps)))

    def process(self, x: np.ndarray) -> np.ndarray:
        x = np.array(x, F32, copy=True)
        if self.lines:
            self.scale = f32(1.0 - self.damp * self.jitter)
        n = len(x)
        o = 0
        while self.lines and o < n:
            b = min(1024, n - o)
            seg = x[o:o + b].astype(np.float64)
            if self.g_send <= 0.0:
                tmp = array('f', bytes(4 * b))
            elif self.g_send == 1.0:
                tmp = array('f', x[o:o + b].tobytes())
            else:
                tmp = array('f', (seg * self.g_send).astype(F32).tobytes())
            for ln in self.lines:
                end = ftol(ln.D * self.scale)
                buf, g, p, hist, taps = ln.buf, ln.g, ln.p, ln.hist, self.taps
                for i in range(b):
                    d = buf[p]
                    v = f32(d * g + tmp[i])
                    if (0.0 < v < 0.001) or (-0.001 < v <= 0.0):
                        v = 0.0
                    if hist is not None:
                        hist[1:] = hist[:-1]
                        hist[0] = v
                        acc = 0.0
                        for j, c in enumerate(taps):
                            acc = f32(hist[j] * c + acc)
                        buf[p] = acc
                    else:
                        buf[p] = v
                    tmp[i] = d - v * g
                    p += 1
                    if p >= end:
                        p = 0
                ln.p = p
            if self.g_dry > 0.0:
                t = np.frombuffer(tmp, F32).astype(np.float64)
                y = (seg if self.g_dry == 1.0 else self.g_dry * seg) + t
                x[o:o + b] = np.clip(y, -32768.0, 32767.0).astype(F32)
            o += b
        self.jitter = f32(self.rng.rand() * _JITTER_SCALE)
        return x


# ============================================================================================
# output rate converters (chosen at voice init 0x63681797)
# ============================================================================================
# name: (L up, M down, table VA, taps, history H)
RESAMPLERS: Dict[str, Tuple[int, int, int, int, int]] = {
    '22050->8000': (4, 11, 0x6369f210, 401, 100),       # run 0x636781cf (-> 8018.2 Hz)
    '11025->8000': (8, 11, 0x6371da38, 601, 75),        # run 0x63677f07
    '8000->11025': (11, 8, 0x6369f858, 401, 37),        # run 0x63678333
    '22050->16000': (8, 11, 0x6371e3a0, 601, 75),       # run 0x6367806b (-> 16036 Hz)
}


@functools.lru_cache(maxsize=8)
def _dll_floats(dll: str, va: int, n: int) -> np.ndarray:
    """n float32 values at virtual address ``va`` of a PE file (minimal section-table reader)."""
    with open(dll, 'rb') as f:
        d = f.read()
    pe = struct.unpack_from('<I', d, 0x3C)[0]
    if d[pe:pe + 4] != b'PE\0\0':
        raise FormatError('%s is not a PE file' % dll)
    nsec = struct.unpack_from('<H', d, pe + 6)[0]
    opt = struct.unpack_from('<H', d, pe + 20)[0]
    base = struct.unpack_from('<I', d, pe + 24 + 28)[0]
    rva = va - ENGINE_IMAGE_BASE
    if base != ENGINE_IMAGE_BASE:
        raise FormatError('%s has image base 0x%x, not the expected msttssyn.dll 0x%x' % (dll, base, ENGINE_IMAGE_BASE))
    sh = pe + 24 + opt
    for i in range(nsec):
        vsz, vad, rsz, rptr = struct.unpack_from('<4I', d, sh + 40 * i + 8)
        if vad <= rva < vad + max(vsz, rsz) and rptr + rva - vad + 4 * n <= len(d):
            t = np.frombuffer(d, '<f4', n, rptr + rva - vad).astype(F32)
            t.setflags(write=False)
            return t
    raise FormatError('VA 0x%x is not in the file data of %s' % (va, dll))


class Resampler:
    """Streaming polyphase L/M converter of the engine (ms-dsp.md 9.3)::

        for each input index i (from H after a reset): ph += L
            while ph >= 0: y = sum_j work[i+j] * h[ph + j*L]  (while index < len(h)); ph -= M

    ``work`` = H samples of history + the new block; the last H samples are kept. A reset
    (message 8, end of utterance) sets ph = -1 and skips the first H (zero) samples. The rates are
    those of the engine (22050*4/11 = 8018 Hz, 22050*8/11 = 16036 Hz). The coefficient tables are
    read from msttssyn.dll (``dll`` or :func:`voiceforge.paths.msttssyn_dll`)."""

    def __init__(self, kind: str, dll: Optional[str] = None):
        if kind not in RESAMPLERS:
            raise ValueError('unknown converter %r (choose %s)' % (kind, ', '.join(RESAMPLERS)))
        self.kind = kind
        self.L, self.M, va, n, self.H = RESAMPLERS[kind]
        if dll is None:
            from .. import paths
            dll = paths.msttssyn_dll(prefer='extracted')
            if dll is None:
                raise EngineError('the %s converter needs the coefficient table inside msttssyn.dll '
                                  '(unpack the pack or set VOICEFORGE_EXTRACTED)' % kind)
        self.h = [float(v) for v in _dll_floats(dll, va, n)]
        self.reset()

    def reset(self) -> None:
        self.hist = [0.0] * self.H
        self.ph = -1
        self.start = self.H

    def process(self, x: np.ndarray) -> np.ndarray:
        L, M, H, h = self.L, self.M, self.H, self.h
        nt = len(h)
        work = self.hist + np.asarray(x, F32).astype(np.float64).tolist()
        n = len(x)
        out: List[float] = []
        ph = self.ph
        for i in range(self.start, n):
            ph += L
            if ph < 0:
                continue
            for _ in range((ph + M) // M):
                acc = 0.0
                t, e = ph, i
                while t < nt:
                    acc += work[e] * h[t]
                    t += L
                    e += 1
                out.append(acc)
                ph -= M
        self.ph = ph
        self.start = 0
        self.hist = work[n:n + H]
        return np.array(out, F32)


# ============================================================================================
# the synthesizer
# ============================================================================================
VariantSpec = Union[None, int, str, dict]


def _effect_params(e: dict) -> Tuple[Optional[int], Optional[List[float]]]:
    """(preset, coefficients) of an effect dict, decoding ``data_hex`` the way the engine reads
    it (int32 count/preset first) when the record is not in canonical form."""
    if 'preset' in e or 'coefs' in e:
        return e.get('preset'), e.get('coefs')
    raw = bytes.fromhex(e.get('data_hex') or '')
    if len(raw) < 4:
        return None, None
    v = struct.unpack_from('<i', raw, 0)[0]
    nc = max(0, min(v, (len(raw) - 4) // 4))
    return v, list(struct.unpack_from('<%df' % nc, raw, 4))


class Synthesizer:
    """The engine's back end for one voice: decode, prosody modification, filter, CFG effects.

    ``voice``: an :class:`~voiceforge.ms.voice.MSVoice` (or a bare :class:`Inventory`).
    ``variant``: None (the voice itself, CFG 0 "Normal"), a variant name / ``{GUID}`` / ``\\Chr``
    tag, a 1-based CFG index, or a variant dict (``voice.variants[i]``); its effects are applied
    the way CFG selection 0x636819e6 applies them (see :meth:`set_variant`).
    ``out_rate``: None or the native rate (22050 for the stock voices), or 8000 / 16000 through the
    engine's converters (see :class:`Resampler`). ``seed``: MSVCRT seed of the noise table (the engine: 1). ``rand_seed``:
    seed of the synthesis thread's rand() used by the reverb jitter (the engine: 1).

    State persists across :meth:`render` calls exactly as in one engine instance (filter memory,
    noise position, FIR/IIR/reverb state, rand). :meth:`reset` returns to a fresh engine process
    with the configured variant applied. Decoded units are cached; build a new Synthesizer after
    editing ``voice.inventory``."""

    def __init__(self, voice: Any, variant: VariantSpec = None, out_rate: Optional[int] = None,
                 seed: int = 1, rand_seed: int = 1):
        inv = getattr(voice, 'inventory', voice)
        if not isinstance(inv, inv_mod.Inventory):
            raise TypeError('Synthesizer needs an MSVoice or an Inventory, not %r' % type(voice).__name__)
        self.voice = voice if inv is not voice else None
        self.inventory = inv
        self.sample_rate = int(inv.sample_rate)
        self.sr = f32(inv.sample_rate)                   # synth+0x04
        self.order = int(inv.lpc_order)
        self._noise = noise_table(inv.sample_rate, seed)
        self._fade = _fade(inv.fft_size)
        self._cache: Dict[int, _UnitCache] = {}
        self._rand_seed = rand_seed
        self.out_rate = int(out_rate or self.sample_rate)
        self._resampler: Optional[Resampler] = None
        if self.out_rate != self.sample_rate:
            kind = '%d->%d' % (self.sample_rate, self.out_rate)
            if kind not in RESAMPLERS:
                raise ValueError('the engine has no %s converter (available: %s)' % (kind, ', '.join(RESAMPLERS)))
            self._resampler = Resampler(kind)
        self._variant_spec = variant
        self.reset()

    # ------------------------------------------------------------------ state and variants
    def reset(self) -> None:
        """Fresh engine state (noise position 0, filter memory 0, new rand generator, no reverb
        object) and the configured variant applied, as when the engine opens the mode."""
        self.noise_pos = 0                               # synth+0x20
        self._hist: List[float] = [0.0] * self.order     # synth+0x14 (past outputs)
        self.flags = 0                                   # synth+0x24
        self._filt: Optional[Tuple[str, List[float], array]] = None   # +0x28/+0x2c/+0x30
        self.reverb: Optional[Reverb] = None             # +0x34
        self.rand = MsvcrtRand(self._rand_seed)
        self.monotone = False
        self.variant: Optional[dict] = None
        if self._resampler is not None:
            self._resampler.reset()
        self.set_variant(self._variant_spec)

    def end_utterance(self) -> None:
        """Message 8 (end of utterance): resets the output rate converter."""
        if self._resampler is not None:
            self._resampler.reset()

    def cfg_list(self) -> List[dict]:
        """The voice's CFG records in engine index order (1-based index = position + 1): the
        companion .cfg variants, then variants embedded in the .vce (order of mixed files [H])."""
        if self.voice is None:
            return []
        return list(getattr(self.voice, 'variants', [])) + list(getattr(self.voice, 'embedded_variants', []))

    def resolve_variant(self, variant: VariantSpec) -> Optional[dict]:
        """A variant dict for a name, GUID, ``\\Chr`` tag value, 1-based index or dict (None or
        0 or 'Normal' = no variant)."""
        if variant is None or isinstance(variant, dict):
            return variant
        lst = self.cfg_list()
        if isinstance(variant, int):
            if variant == 0:
                return None
            if not 1 <= variant <= len(lst):
                raise KeyError('CFG index %d out of range 1..%d' % (variant, len(lst)))
            return lst[variant - 1]
        key = str(variant).strip()
        if key.lower() == 'normal':
            return None
        if self.voice is not None and key in (self.voice.name, self.voice.guid, self.voice.guid.strip('{}')):
            return None
        if self.voice is not None and hasattr(self.voice, 'variant'):
            try:
                return self.voice.variant(key)
            except KeyError:
                pass
        tag = key.lower().strip('\\')
        for v in lst:
            ct = (v.get('chr_tag') or '').lower().strip('\\')
            if ct and (ct == tag or ct == 'chr="%s"' % tag or ct.split('=', 1)[-1].strip('"') == tag):
                return v
        raise KeyError('no variant %r (names: %s)' % (variant, ', '.join(v.get('mode_name', '?') for v in lst) or 'none'))

    def set_variant(self, variant: VariantSpec) -> None:
        """Apply a CFG record like 0x636819e6 (docs/formats/ms-dsp.md 8.1).

        CFG 0 / None ("Normal") clears the flags and the FIR/IIR slot and removes the reverb taps,
        but keeps the reverb object. Any other record ORs its effects into the current state:
        whisper sets flag 1; fir / iir share one slot (the last wins, memory zeroed); reverb
        creates the reverb object only if none exists yet (an existing object keeps its preset
        and its delay-line state) and sets flag 8; taps install the type-6 filter if a reverb
        exists; monotone is a front-end flag (``self.monotone``); unknown kinds are ignored."""
        v = self.resolve_variant(variant)
        if v is None:
            self.flags = 0
            self._filt = None
            if self.reverb is not None:
                self.reverb.set_taps(None)
            self.monotone = False
            self.variant = None
            return
        for e in v.get('effects') or []:
            kind = e.get('kind')
            preset, coefs = _effect_params(e)
            if kind == 'whisper':
                self.flags |= 1
            elif kind in ('fir', 'iir') and coefs is not None:
                self.flags = (self.flags & ~4) | 2 if kind == 'fir' else (self.flags & ~2) | 4
                c = [f32(x) for x in coefs]
                self._filt = (kind, c, array('f', bytes(4 * len(c))))
            elif kind == 'reverb' and preset is not None:
                if self.reverb is None:
                    self.reverb = Reverb(int(preset), self.sample_rate, self.rand)
                self.flags |= 8
            elif kind == 'taps' and coefs is not None and self.reverb is not None:
                self.reverb.set_taps(coefs)
            elif kind == 'monotone':
                self.monotone = True
        self.variant = v

    # ------------------------------------------------------------------ decoding
    def unit_cache(self, unit: int) -> _UnitCache:
        """The decoded, noise-independent part of ``unit`` (decoded once, then cached)."""
        c = self._cache.get(unit)
        if c is None:
            c = self._cache[unit] = _decode_static(self.inventory, unit)
        return c

    def add_unit(self, cache: _UnitCache, uid: Optional[int] = None) -> int:
        """Register a unit that is not in the Inventory (a smooth-loop walk, :mod:`voiceforge.ms.smoothloop`) and
        return its id: ``uid``, or the next free one from :data:`voiceforge.ms.smoothloop.VIRTUAL_BASE`, above
        every Inventory unit. Segments with that id render it like any other unit."""
        from .smoothloop import VIRTUAL_BASE
        if uid is None:
            uid = VIRTUAL_BASE + sum(1 for k in self._cache if k >= VIRTUAL_BASE)
        elif uid < VIRTUAL_BASE:
            raise ValueError('virtual unit ids start at %d' % VIRTUAL_BASE)
        self._cache[uid] = cache
        return uid

    def decode_unit(self, unit: int) -> DecodedUnit:
        """0x636719fa for the current state: whisper flag, noise table position (advanced)."""
        c = self.unit_cache(unit)
        whisper = bool(self.flags & 1)
        sr = self.sample_rate
        exc = np.zeros(sum(abs(p) for p in c.periods), F32)
        periods = list(c.periods)
        off = 0
        for i, per in enumerate(c.periods):
            L = abs(per)
            if per > 0 and not whisper:
                exc[off:off + L] = c.pulses[i]
            else:
                g = float(c.gains[i]) * NOISE_GAIN
                if self.noise_pos + L >= sr:
                    self.noise_pos = 0
                if L >= sr:
                    raise FormatError('unit %d frame %d: unvoiced length %d >= the noise table (%d)' % (unit, i, L, sr))
                exc[off:off + L] = self._noise[self.noise_pos:self.noise_pos + L].astype(np.float64) * g
                self.noise_pos += L
                if per > 0:
                    periods[i] = -per
            off += L
        return DecodedUnit(periods, c.lpc, c.gains, exc)

    # ------------------------------------------------------------------ one request (0x636715e2)
    def _excitation(self, dec: DecodedUnit, out_len: List[int], out_map: List[int], out_sign: List[float],
                    times: List[float], amps: List[float]) -> np.ndarray:
        """0x63671429: concatenate the mapped source periods (no overlap-add) with the amplitude
        contour evaluated at the start of each new period."""
        starts = [0]
        for p in dec.periods:
            starts.append(starts[-1] + abs(p))
        out = np.zeros(sum(out_len), F32)
        npts = len(times)
        o = 0
        for Lt, j, sg in zip(out_len, out_map, out_sign):
            Ls = abs(dec.periods[j])
            g = f32(_interp(o, times, amps, npts))
            out[o:o + Lt] = _place_period(dec.exc[starts[j]:starts[j] + Ls], Ls, Lt, g, sg == -1.0, self._fade)
            o += Lt
        return out

    def _allpole(self, lpc: np.ndarray, out_len: List[int], out_map: List[int], exc: np.ndarray) -> np.ndarray:
        """0x636712d5: ``y[n] = x[n] - sum_{k=order..1} a_k y[n-k]`` with a float32 store after every
        tap; A(z) switches per new period (that of its source frame); memory persists."""
        h = self._hist
        base = len(h)
        r = array('f', (0.0,))
        xs = exc.tolist()
        o = 0
        order = self.order
        for Lt, j in zip(out_len, out_map):
            row = lpc[j].tolist()
            taps = [(row[k], k) for k in range(order, 0, -1)]
            for xi in xs[o:o + Lt]:
                acc = xi
                nh = len(h)
                for c, k in taps:
                    r[0] = acc - c * h[nh - k]
                    acc = r[0]
                h.append(acc)
            o += Lt
        y = np.array(h[base:], F32)
        self._hist = h[-order:] if order else []
        return y

    def _request(self, seg: Segment, times: List[float], f0: List[float], amps: List[float],
                 capacity: int) -> Optional[np.ndarray]:
        """0x636715e2. Returns None when the new period train needs more than ``capacity``
        samples (after decoding, so the noise position has advanced, as in the engine)."""
        if seg.unit == 0:
            n = max(0, ftol(f32(seg.dur) * self.sr))
            if n > capacity:
                return None
            self._hist = [0.0] * self.order              # filter reset (0x63671639)
            y = np.zeros(n, F32)
            if self.flags & 8 and self.reverb is not None:
                y = self.reverb.process(y)               # the tail rings into the silence
            return y
        if len(times) < 2:
            raise FormatError('segment %r (unit %d) has %d prosody points; the engine needs 2..5'
                              % (seg.name, seg.unit, len(times)))
        dec = self.decode_unit(seg.unit)
        ratio = f32(_fdiv(self.sr * f32(seg.dur), float(dec.total)))
        out_len, out_map, out_sign = pitch_marks(dec.periods, ratio, self.sr, times, f0, len(times))
        if sum(out_len) > capacity:
            return None
        exc = self._excitation(dec, out_len, out_map, out_sign, times, amps)
        y = self._allpole(dec.lpc, out_len, out_map, exc)
        if self._filt is not None and self.flags & 6:
            kind, coef, mem = self._filt
            if kind == 'fir' and self.flags & 2:
                y = _fir(y, coef, mem)
            elif kind == 'iir' and self.flags & 4:
                y = _iir(y, coef, mem)
        if self.flags & 8 and self.reverb is not None:
            y = self.reverb.process(y)
        return y

    # ------------------------------------------------------------------ the driver (0x63681cb2)
    def render_segment(self, seg: Segment) -> np.ndarray:
        """One segment through the driver: point times ``f32(t*dur*sr)``, F0 as short, the
        buffer-size retry (``bytes = ftol(ceil(sr*dur*1.5)*4)``, doubled while the period train
        does not fit, re-decoding each time), then the rate converter. float32, not clipped."""
        if len(seg.t) > 5 or len(seg.f0) != len(seg.t) or len(seg.amp) != len(seg.t):
            raise FormatError('segment %r: t/f0/amp need the same length <= 5' % seg.name)
        if not math.isfinite(float(seg.dur)) or float(seg.dur) < 0.0:
            # The engine's buffer-retry loop below never terminates for these (the buffer size
            # stays <= 0 however often it is doubled), so refuse them up front.
            raise FormatError('segment %r: duration must be a finite number >= 0, got %r'
                              % (seg.name, seg.dur))
        with np.errstate(over='ignore', invalid='ignore', divide='ignore'):
            dur = f32(seg.dur)
            times = [f32(f32(t) * dur * self.sr) for t in seg.t]
            f0 = [float(_i16(v)) for v in seg.f0]
            amps = [f32(a) for a in seg.amp]
            # A zero-length request still has to grow, so start from at least one sample.
            nbytes = max(4, ftol(math.ceil(self.sr * dur * 1.5) * 4.0))
            for _ in range(64):
                y = self._request(seg, times, f0, amps, nbytes >> 2)
                if y is not None:
                    break
                nbytes *= 2
            else:
                raise FormatError('segment %r: period layout does not fit any output buffer'
                                  % seg.name)
            if self._resampler is not None:
                y = self._resampler.process(y)
        return y

    def render(self, segs: Iterable[Segment], return_lengths: bool = False):
        """float32 output of a segment list on the int16 scale, before the final clip (the reverb
        mix clips internally like the engine). ``return_lengths``: also the per-segment sample
        counts (the engine's ``*nout``, after rate conversion)."""
        outs = [self.render_segment(s) for s in segs]
        y = np.concatenate(outs) if outs else np.zeros(0, F32)
        if return_lengths:
            return y, [len(o) for o in outs]
        return y

    def render_pcm(self, segs: Iterable[Segment]) -> np.ndarray:
        """int16 PCM after the engine's clip (0x63681e9e) and round-half-even (0x63671ebc)."""
        return to_pcm16(self.render(segs))

    def render_engine_dump(self, dump: Any, reset: bool = True) -> np.ndarray:
        """Re-render a ``sapi4render --dump-segments`` result (:class:`voiceforge.engines.sapi4.
        SegmentDump`, or anything with ``segments`` and ``cfg_events``) to int16 PCM.

        With ``reset`` the state starts fresh with no variant (as the new process the dump came
        from); each CFG selection of the dump (``index``: 0 = Normal, n = CFGn, which includes the
        mode's own CFG applied when the engine opened it) is applied before its segment. The
        configured variant of this synthesizer is kept for later :meth:`reset` calls."""
        if reset:
            spec, self._variant_spec = self._variant_spec, None
            self.reset()
            self._variant_spec = spec
        events: Dict[int, List[int]] = {}
        for e in getattr(dump, 'cfg_events', None) or []:
            if isinstance(e, dict):
                before, idx = e['before_segment'], e['index']
            else:
                before, idx = e.before_segment, e.index
            events.setdefault(int(before), []).append(int(idx))
        outs = []
        for i, s in enumerate(getattr(dump, 'segments', dump)):
            for idx in events.get(i, []):
                self.set_variant(idx)
            seg = s if isinstance(s, Segment) else Segment(s.unit, s.dur, list(s.t), list(s.f0), list(s.amp), s.name)
            outs.append(self.render_segment(seg))
        return to_pcm16(np.concatenate(outs) if outs else np.zeros(0, F32))


def _i16(v: Any) -> int:
    """The engine stores F0 as a signed short."""
    return ((int(v) + 0x8000) & 0xFFFF) - 0x8000


def to_pcm16(y: np.ndarray) -> np.ndarray:
    """0x63681e9e clip to [-32768, 32767] then 0x63671ebc ``fistp`` (round half to even)."""
    with np.errstate(invalid='ignore'):
        z = np.clip(np.nan_to_num(np.asarray(y, np.float64), nan=-32768.0), -32768.0, 32767.0)
    return np.rint(z).astype(np.int16)


def natural_segment(inventory: inv_mod.Inventory, unit: int, f0: Optional[float] = None, rate: float = 1.0,
                    amp: float = 1.0, pitch: float = 1.0) -> Segment:
    """A segment that plays ``unit`` at its stored length (times ``rate``) with the F0 of its first
    and last voiced frame (times ``pitch``), or a flat ``f0`` in Hz, at amplitude ``amp``."""
    u = inventory.units[unit] if 0 < unit < len(inventory.units) else None
    if u is None:
        raise FormatError('unit %d does not exist in this Inventory' % unit)
    voiced = [int(p) for p in u.period if p > 0]
    if f0 is not None:
        fa = fb = float(f0)
    elif voiced:
        fa = inventory.sample_rate / voiced[0] * pitch
        fb = inventory.sample_rate / voiced[-1] * pitch
    else:
        fa = fb = 100.0 * pitch
    dur = u.n_samples / inventory.sample_rate * rate
    return Segment(unit, dur, [0.0, 1.0], [int(round(fa)), int(round(fb))], [amp, amp])


def render_unit(voice: Any, unit_id: int, natural: bool = True, variant: VariantSpec = None) -> np.ndarray:
    """int16 PCM of one unit from a fresh engine state.

    ``natural=True``: stored length and stored F0, amplitude 1. ``natural=False``: the engine's
    defaults for an isolated segment of that unit, i.e. the Senone mean duration, the default
    amplitude ``sqrt(exp(e1 - e2))`` and a flat F0 at the voice's base pitch."""
    syn = Synthesizer(voice, variant)
    inv = syn.inventory
    if natural or syn.voice is None:
        seg = natural_segment(inv, unit_id)
    else:
        rec = syn.voice.senone_of(unit_id)
        if rec is None:
            seg = natural_segment(inv, unit_id, f0=float(syn.voice.base_pitch_hz or 100))
        else:
            f0 = int(syn.voice.base_pitch_hz or 100)
            a = f32(math.sqrt(f32(math.exp(rec.e1 - rec.e2))))
            seg = Segment(unit_id, f32(f32(rec.dur_mean) * f32(0.001)), [0.0, 1.0], [f0, f0], [a, a], rec.phone)
    return syn.render_pcm([seg])
