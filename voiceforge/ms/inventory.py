"""The ``Inventory`` stream of a Microsoft SAPI 4 voice: acoustic units, codebooks, unit decoder.

Spec: ``docs/formats/ms-inventory.md``. Engine: msttssyn.dll 4.0.4.2512 (image base 0x63670000);
loader 0x636720f4, header reader 0x63672010, codebook reader 0x63671f8d, unit decoder 0x636719fa.

Layout (little-endian, no padding anywhere)::

    int32 sample_rate, lpc_order, n_lsf_cb, n_exc_cb_a, n_exc_cb_b, fft_size, fft_log2
    (n_lsf_cb + n_exc_cb_a + n_exc_cb_b) x {int32 n; int32 dim; float32 data[n*dim]}
    int32 n_units N; int32 table_bytes = 4*(N+1) + len(unit data)
    int32 offset[N+1]            cumulative byte offsets relative to the end of this array
    unit data                    units 0..N back to back (unit 0 is empty = silence)

    unit:  int32 n_frames; escape-coded period[n_frames]; uint8 lsf_idx[n_frames][n_lsf_cb];
           float32 gain[n_frames]; per voiced frame n_exc_cb_a (set A) or n_exc_cb_b (set B) bytes

A frame with period v > 0 is voiced with pitch period v samples; v <= 0 is an unvoiced stretch of
-v samples. Set A (absolute spectrum) is used for the first frame, after an unvoiced frame (period
< 0) or when there is no set B; otherwise set B (added to the previous spectrum) (0x63671c1c).

The decoder helpers here (:func:`unit_lpc`, :func:`unit_excitation`, :func:`noise_table`) reproduce
the DLL's unit decoder: periods and gains bit-for-bit, LPC within 1.2e-7 and excitation within 2.5e-7
relative on all 10,031 units of the three stock voices (checked in-process against the DLL;
tests/test_ms_inventory.py replays the engine-decoded reference vectors).
"""
from __future__ import annotations

import functools
import logging
import struct
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from ..errors import FormatError

log = logging.getLogger('voiceforge.ms.inventory')

__all__ = [
    'Codebook', 'Unit', 'Inventory', 'parse', 'serialize', 'serialize_unit', 'validate',
    'decode_period', 'encode_period', 'unit_lsf', 'unit_lpc', 'lsf_to_lpc', 'lpc_to_lsf',
    'lpc_analysis', 'noise_table', 'halfcomplex_irfft', 'unit_excitation', 'lpc_filter',
    'synth_unit', 'quantize_lsf', 'encode_voiced_frame', 'make_unit', 'analyze_unit', 'kmeans',
    'train_lsf_codebooks', 'train_exc_codebooks', 'summary', 'unit_track', 'codebook_arrays',
    'unit_arrays', 'from_arrays', 'to_npz', 'from_npz', 'MAX_UNITS', 'MAX_FFT',
]

MAX_UNITS = 32767        # the synthesis request carries the unit as a signed int16 (segment+0x10)
MAX_FFT = 512            # decoder stack buffers hold 512 floats (0x63671a13)
MAX_LSF = 30             # LSF vector stack buffer [ebp-0x98]


# --------------------------------------------------------------------------------------------
# object model
# --------------------------------------------------------------------------------------------
@dataclass
class Codebook:
    """One codebook record ``{int32 n, int32 dim, float32 data[n*dim]}`` (reader 0x63671f8d).

    ``data`` is float32 of shape (n, dim); entry i is row i."""
    data: np.ndarray

    def __post_init__(self) -> None:
        self.data = np.ascontiguousarray(self.data, np.float32)
        if self.data.ndim != 2:
            raise FormatError('codebook data must be 2-D (n, dim)')

    @property
    def n(self) -> int:
        return int(self.data.shape[0])

    @property
    def dim(self) -> int:
        return int(self.data.shape[1])


@dataclass
class Unit:
    """One inventory unit (one senone). All arrays are per frame.

    period   int32 (nf,): > 0 voiced pitch period in samples, <= 0 unvoiced stretch of -period
    lsf_idx  uint8 (nf, n_lsf_cb): split-VQ LSF indices
    gain     float32 (nf,)
    exc      per frame: None (unvoiced) or uint8 codes, one per codebook of set A or B
    extra    bytes after the parsed fields inside the unit's slot (empty in the stock voices)
    """
    index: int
    period: np.ndarray
    lsf_idx: np.ndarray
    gain: np.ndarray
    exc: List[Optional[np.ndarray]]
    extra: bytes = b''

    @property
    def n_frames(self) -> int:
        return int(len(self.period))

    @property
    def voiced(self) -> np.ndarray:
        return self.period > 0

    @property
    def n_samples(self) -> int:
        return int(np.abs(self.period.astype(np.int64)).sum())

    def exc_set(self, f: int, n_b: int) -> Optional[str]:
        """Excitation codebook set of frame f ('A', 'B' or None) - the test at 0x63671c1c."""
        if self.period[f] <= 0:
            return None
        if n_b == 0 or f == 0 or self.period[f - 1] < 0:
            return 'A'
        return 'B'


@dataclass
class Inventory:
    """The whole stream. ``units[i]`` is unit i (None = zero-length; unit 0 is always None)."""
    sample_rate: int = 22050
    lpc_order: int = 20
    fft_size: int = 512
    fft_log2: int = 9
    lsf_cb: List[Codebook] = field(default_factory=list)
    exc_cb_a: List[Codebook] = field(default_factory=list)
    exc_cb_b: List[Codebook] = field(default_factory=list)
    units: List[Optional[Unit]] = field(default_factory=list)

    @property
    def n_units(self) -> int:
        """The value stored in the file: the highest unit index (len(units) - 1)."""
        return len(self.units) - 1

    def unit(self, i: int) -> Unit:
        if not 0 <= i < len(self.units):
            raise KeyError('unit %d does not exist (0..%d)' % (i, self.n_units))
        u = self.units[i]
        if u is None:
            raise KeyError('unit %d is empty' % i)
        return u


# --------------------------------------------------------------------------------------------
# period escape code (0x63675c05, called with base 0)
# --------------------------------------------------------------------------------------------
def _s8(b: int) -> int:
    return b - 256 if b > 127 else b


def decode_period(buf: bytes, pos: int, n: int) -> Tuple[List[int], int]:
    """Decode n escape-coded integers at buf[pos]; returns (values, new_pos).

    0x7F starts 127 + following signed bytes, 0x80 starts -128 + following signed bytes; the loop
    continues while the byte just consumed equals the escape byte. Any other byte is a signed
    int8."""
    out = []
    for _ in range(n):
        c = buf[pos]
        if c == 0x7F or c == 0x80:
            v = 127 if c == 0x7F else -128
            while buf[pos] == c:
                pos += 1
                v += _s8(buf[pos])
            pos += 1
        else:
            v = _s8(c)
            pos += 1
        out.append(v)
    return out, pos


def encode_period(v: int) -> bytes:
    """Canonical escape encoding (reproduces every byte of the stock voices)."""
    v = int(v)
    out = bytearray()
    if v >= 127:
        out.append(0x7F)
        r = v - 127
        while r >= 127:
            out.append(0x7F)
            r -= 127
        out.append(r)
    elif v <= -128:
        out.append(0x80)
        r = v + 128
        while r <= -128:
            out.append(0x80)
            r += 128
        out.append(r & 0xFF)
    else:
        out.append(v & 0xFF)
    return bytes(out)


# --------------------------------------------------------------------------------------------
# parse / serialize
# --------------------------------------------------------------------------------------------
def _read_cb(d: bytes, off: int) -> Tuple[Codebook, int]:
    if off + 8 > len(d):
        raise FormatError('Inventory truncated in a codebook header at 0x%x' % off)
    n, dim = struct.unpack_from('<2i', d, off)
    if not (0 < n <= 1 << 20 and 0 < dim <= 4096) or off + 8 + 4 * n * dim > len(d):
        raise FormatError('Inventory: bad codebook header n=%d dim=%d at 0x%x' % (n, dim, off))
    arr = np.frombuffer(d, '<f4', n * dim, off + 8).reshape(n, dim).copy()
    return Codebook(arr), off + 8 + n * dim * 4


def _parse_unit(blob: bytes, start: int, end: int, idx: int, n_lsf: int, n_a: int, n_b: int) -> Unit:
    try:
        pos = start
        nf = struct.unpack_from('<i', blob, pos)[0]
        if not 0 <= nf <= (end - start):
            raise FormatError('Inventory unit %d: bad frame count %d' % (idx, nf))
        pos += 4
        per, pos = decode_period(blob, pos, nf)
        lsf = np.frombuffer(blob, 'u1', nf * n_lsf, pos).reshape(nf, n_lsf).copy()
        pos += nf * n_lsf
        gain = np.frombuffer(blob, '<f4', nf, pos).copy()
        pos += 4 * nf
        exc: List[Optional[np.ndarray]] = []
        for f in range(nf):
            if per[f] > 0:
                k = n_a if (n_b == 0 or f == 0 or per[f - 1] < 0) else n_b
                exc.append(np.frombuffer(blob, 'u1', k, pos).copy())
                pos += k
            else:
                exc.append(None)
    except (IndexError, ValueError, struct.error) as ex:
        raise FormatError('Inventory unit %d is truncated or corrupt: %s' % (idx, ex)) from None
    if pos > end:
        raise FormatError('Inventory unit %d overruns its slot (%d > %d bytes)' % (idx, pos - start, end - start))
    return Unit(idx, np.array(per, np.int32), lsf, gain, exc, bytes(blob[pos:end]))


def parse(data: bytes) -> Inventory:
    """Parse an Inventory stream (bytes). Raises FormatError on any layout violation."""
    d = bytes(data)
    if len(d) < 28:
        raise FormatError('Inventory stream too short (%d bytes)' % len(d))
    rate, order, n_lsf, n_a, n_b, nfft, lg = struct.unpack_from('<7i', d, 0)
    if not (0 <= n_lsf <= 64 and 0 <= n_a <= 64 and 0 <= n_b <= 64):
        raise FormatError('Inventory: implausible codebook counts %d/%d/%d' % (n_lsf, n_a, n_b))
    off = 28
    inv = Inventory(rate, order, nfft, lg)
    for lst, cnt in ((inv.lsf_cb, n_lsf), (inv.exc_cb_a, n_a), (inv.exc_cb_b, n_b)):
        for _ in range(cnt):
            cb, off = _read_cb(d, off)
            lst.append(cb)
    if off + 8 > len(d):
        raise FormatError('Inventory truncated before the unit table')
    n, size = struct.unpack_from('<2i', d, off)
    off += 8
    if n < 0 or off + size != len(d) or size < 4 * (n + 1):
        raise FormatError('Inventory: unit table (%d units, %d bytes) does not end the stream (%d bytes left)'
                          % (n, size, len(d) - off))
    offs = np.frombuffer(d, '<i4', n + 1, off).astype(np.int64)
    blob = d[off + 4 * (n + 1):]
    if offs[0] != 0 or np.any(np.diff(offs) < 0) or offs[-1] > len(blob):
        raise FormatError('Inventory: unit offsets are not cumulative from 0')
    ends = list(offs[1:]) + [len(blob)]
    for i in range(n + 1):
        s, e = int(offs[i]), int(ends[i])
        inv.units.append(None if e == s else _parse_unit(blob, s, e, i, n_lsf, n_a, n_b))
    return inv


def serialize_unit(u: Unit, n_b: int) -> bytes:
    """Bytes of one unit record (n_b = number of set-B codebooks of the inventory)."""
    out = bytearray(struct.pack('<i', u.n_frames))
    for v in u.period:
        out += encode_period(int(v))
    out += np.ascontiguousarray(u.lsf_idx, np.uint8).tobytes()
    out += np.ascontiguousarray(u.gain, '<f4').tobytes()
    for f in range(u.n_frames):
        if u.period[f] > 0:
            e = u.exc[f]
            if e is None:
                raise FormatError('unit %d frame %d is voiced but has no excitation codes' % (u.index, f))
            out += np.ascontiguousarray(e, np.uint8).tobytes()
    out += u.extra
    return bytes(out)


def serialize(inv: Inventory) -> bytes:
    """Inverse of :func:`parse`; byte-identical for the stock voices."""
    out = bytearray(struct.pack('<7i', inv.sample_rate, inv.lpc_order, len(inv.lsf_cb),
                                len(inv.exc_cb_a), len(inv.exc_cb_b), inv.fft_size, inv.fft_log2))
    for lst in (inv.lsf_cb, inv.exc_cb_a, inv.exc_cb_b):
        for cb in lst:
            out += struct.pack('<2i', cb.n, cb.dim)
            out += np.ascontiguousarray(cb.data, '<f4').tobytes()
    n_b = len(inv.exc_cb_b)
    chunks, offs, pos = [], [], 0
    for u in inv.units:
        offs.append(pos)
        if u is not None:
            b = serialize_unit(u, n_b)
            chunks.append(b)
            pos += len(b)
    n = inv.n_units
    out += struct.pack('<2i', n, 4 * (n + 1) + pos)
    out += np.array(offs, '<i4').tobytes()
    out += b''.join(chunks)
    return bytes(out)


# --------------------------------------------------------------------------------------------
# validation
# --------------------------------------------------------------------------------------------
def validate(inv: Inventory) -> List[str]:
    """Constraints the engine relies on (it checks almost nothing itself).

    Messages start with 'error:' (the engine would misbehave or crash) or 'warning:'."""
    E: List[str] = []

    def err(m: str) -> None:
        E.append('error: Inventory: ' + m)

    def warn(m: str) -> None:
        E.append('warning: Inventory: ' + m)

    if inv.sample_rate <= 0:
        err('sample rate %d must be positive' % inv.sample_rate)
    if inv.fft_size > MAX_FFT:
        err('fft_size %d > %d: the unit decoder refuses it (0x63671a13)' % (inv.fft_size, MAX_FFT))
    if inv.fft_log2 < 0 or 1 << inv.fft_log2 != inv.fft_size:
        err('fft_log2 %d does not match fft_size %d' % (inv.fft_log2, inv.fft_size))
    dims = sum(cb.dim for cb in inv.lsf_cb)
    if dims != inv.lpc_order:
        err('LSF codebook dims sum to %d, lpc_order is %d' % (dims, inv.lpc_order))
    if dims > MAX_LSF:
        err('LSF vector of %d floats overflows the decoder stack buffer (max %d)' % (dims, MAX_LSF))
    if inv.lpc_order % 2:
        warn('odd LPC order %d: the engine LSF->LPC routine assumes an even order' % inv.lpc_order)
    for nm, cbs in (('A', inv.exc_cb_a), ('B', inv.exc_cb_b)):
        if cbs and sum(cb.dim // 2 for cb in cbs) > inv.fft_size // 2 - 1:
            err('excitation set %s covers more than bins 1..N/2-1 (real and imaginary halves collide)' % nm)
        for k, cb in enumerate(cbs):
            if cb.dim % 2:
                err('excitation codebook %s%d has odd dim %d' % (nm, k, cb.dim))
    if not inv.exc_cb_a:
        err('no set-A excitation codebooks')
    for nm, cbs in (('LSF', inv.lsf_cb), ('A', inv.exc_cb_a), ('B', inv.exc_cb_b)):
        for k, cb in enumerate(cbs):
            if cb.n > 256:
                err('codebook %s%d has %d entries; one index byte addresses 256' % (nm, k, cb.n))
            if not np.all(np.isfinite(cb.data)):
                err('codebook %s%d contains NaN/inf' % (nm, k))
    for k, cb in enumerate(inv.lsf_cb):
        bad = int(np.sum((cb.data <= 0.0) | (cb.data >= 0.5)))
        if bad:
            err('LSF codebook %d has %d values outside the open interval (0, 0.5) cycles/sample' % (k, bad))
        if cb.dim > 1:
            close = int(np.sum(np.diff(cb.data, axis=1) < 1e-3))
            if close:
                warn('LSF codebook %d has %d adjacent entries closer than 1e-3 (near-unstable filters)'
                     % (k, close))
    n = inv.n_units
    if n < 0:
        err('no units at all (unit 0 must exist)')
        return E
    if n > MAX_UNITS:
        err('%d units: unit numbers are signed 16-bit, at most %d' % (n, MAX_UNITS))
    if inv.units[0] is not None:
        err('unit 0 must be empty (it means silence and is never decoded)')
    n_b = len(inv.exc_cb_b)
    dup_frames = 0
    for i, u in enumerate(inv.units):
        if i == 0:
            continue
        if u is None:
            err('unit %d is empty: the decoder would read the next unit\'s bytes' % i)
            continue
        if u.index != i:
            warn('unit %d carries index %d' % (i, u.index))
        nf = u.n_frames
        if nf < 1:
            err('unit %d has no frames' % i)
            continue
        if u.lsf_idx.shape != (nf, len(inv.lsf_cb)) or len(u.gain) != nf or len(u.exc) != nf:
            err('unit %d arrays do not match its %d frames' % (i, nf))
            continue
        for k, cb in enumerate(inv.lsf_cb):
            if int(u.lsf_idx[:, k].max(initial=0)) >= cb.n:
                err('unit %d LSF index out of range for codebook %d' % (i, k))
        if not np.all(np.isfinite(u.gain)):
            err('unit %d has a NaN/inf gain' % i)
        per = u.period
        if np.any(per == 0):
            err('unit %d has a zero-length frame (period 0): the next voiced frame would use set B '
                'on a stale spectrum' % i)
        plen = np.abs(per.astype(np.int64))
        if np.any((per < 0) & (plen >= inv.sample_rate)):
            err('unit %d has an unvoiced frame >= the sample rate (%d): it overruns the noise table'
                % (i, inv.sample_rate))
        elif np.any(plen >= inv.sample_rate):
            # whisper variants (effect 1) excite every frame from the sample_rate-long noise table
            err('unit %d has a voiced period >= the sample rate (%d): a whisper variant reads it from the '
                'noise table and overruns it' % (i, inv.sample_rate))
        for f in range(nf):
            if per[f] > 0:
                s = u.exc_set(f, n_b)
                cbs = inv.exc_cb_a if s == 'A' else inv.exc_cb_b
                e = u.exc[f]
                if e is None or len(e) != len(cbs):
                    err('unit %d frame %d needs %d set-%s excitation codes' % (i, f, len(cbs), s))
                elif any(int(e[k]) >= cbs[k].n for k in range(len(cbs))):
                    err('unit %d frame %d excitation index out of range' % (i, f))
        if inv.lsf_cb and u.lsf_idx.size:
            lsf = np.sort(unit_lsf(inv, u), axis=1)
            dup_frames += int(np.sum(np.any(np.diff(lsf, axis=1) <= 0, axis=1)))
    if dup_frames:
        warn('%d frames have two identical LSFs (a pole pair on the unit circle)' % dup_frames)
    return E


# --------------------------------------------------------------------------------------------
# decoding: LSF -> LPC (0x63678470)
# --------------------------------------------------------------------------------------------
def unit_lsf(inv: Inventory, u: Unit) -> np.ndarray:
    """(nf, lpc_order) float32 LSFs in cycles/sample: the concatenated split-VQ entries."""
    parts = [inv.lsf_cb[k].data[u.lsf_idx[:, k]] for k in range(len(inv.lsf_cb))]
    return np.concatenate(parts, axis=1)


def lsf_to_lpc(lsf: np.ndarray) -> np.ndarray:
    """LSFs (cycles/sample) -> A(z) = [1, a1..ap] (float64); synthesis is y = x - sum a_k y[n-k].

    The engine (0x63678470) qsorts the vector when it is not strictly increasing (0x63688708) and
    builds A(z) by the impulse-response method in double precision; that equals A = (P+Q)/2 with
    P = (1+z^-1) prod_{i even}(1 - 2cos(2 pi w_i) z^-1 + z^-2), Q = (1-z^-1) prod_{i odd}(...)."""
    w = np.asarray(lsf, np.float64)
    if np.any(np.diff(w) <= 0):
        w = np.sort(w)
    p = len(w)
    P = np.array([1.0])
    Q = np.array([1.0])
    for i, o in enumerate(2 * np.pi * w):
        sec = np.array([1.0, -2.0 * np.cos(o), 1.0])
        if i % 2 == 0:
            P = np.convolve(P, sec)
        else:
            Q = np.convolve(Q, sec)
    if p % 2 == 0:
        P = np.convolve(P, [1.0, 1.0])
        Q = np.convolve(Q, [1.0, -1.0])
    else:
        Q = np.convolve(Q, [1.0, 0.0, -1.0])
    return (0.5 * (P + Q))[:p + 1]


def lpc_to_lsf(a: np.ndarray) -> np.ndarray:
    """A(z) -> ascending LSFs in cycles/sample (inverse of :func:`lsf_to_lpc`, even order)."""
    a = np.asarray(a, np.float64)
    p = len(a) - 1
    ar = np.concatenate([a, [0.0]])
    P = np.polydiv(ar + ar[::-1], [1.0, 1.0])[0]
    Q = np.polydiv(ar - ar[::-1], [1.0, -1.0])[0]
    ang: List[float] = []
    for poly in (P, Q):
        t = np.angle(np.roots(poly))
        ang += sorted(t[t > 1e-9].tolist())
    lsf = np.sort(np.array(ang)) / (2 * np.pi)
    if len(lsf) != p:
        raise ValueError('LSF root finding failed (%d roots for order %d)' % (len(lsf), p))
    return lsf


def unit_lpc(inv: Inventory, u: Unit) -> np.ndarray:
    """(nf, order+1) float32 A(z) coefficients per frame, as the decoder stores them."""
    return np.stack([lsf_to_lpc(x) for x in unit_lsf(inv, u)]).astype(np.float32)


# --------------------------------------------------------------------------------------------
# excitation (0x636719fa body; 0x6368874c / 0x636887a7 fill/add, 0x63684b60 IFFT, 0x6368864b wrap)
# --------------------------------------------------------------------------------------------
def _msvc_rand(seed: int):
    state = seed & 0xFFFFFFFF
    while True:
        state = (state * 214013 + 2531011) & 0xFFFFFFFF
        yield (state >> 16) & 0x7FFF


@functools.lru_cache(maxsize=4)
def _noise_table(n: int, seed: int) -> bytes:
    r = _msvc_rand(seed)
    out = np.empty(n, np.int8)
    cached = None
    for i in range(n):
        if cached is not None:
            v, cached = cached, None
        else:
            u1 = next(r) * 3.0517578125e-05
            u2 = next(r) * 3.0517578125e-05
            rad = np.sqrt(-2.0 * np.log(1.0 - u1))
            th = u2 * 6.283185307179586
            v = float(np.float32(rad * np.cos(th)))
            cached = float(np.float32(rad * np.sin(th)))
        x = v * 50.0
        x = x + 0.5 if x > 0.0 else x - 0.5
        out[i] = np.int8(((int(x) + 128) & 0xFF) - 128)
    return out.tobytes()


def noise_table(n: int = 22050, seed: int = 1) -> np.ndarray:
    """int8 Gaussian noise table built at load time (0x63675d45 / 0x63675c95).

    Box-Muller on MSVCRT rand() (LCG x = x*214013 + 2531011, output (x>>16) & 0x7fff, seed 1):
    float32(r cos) and float32(r sin) alternately, times 50, rounded half away from zero and stored
    as the low byte (so about 1% of the values wrap around, exactly like the engine)."""
    return np.frombuffer(_noise_table(int(n), int(seed)), np.int8).copy()


def _fill(buf: np.ndarray, vec: np.ndarray, pos: int, half: int, n: int, add: bool) -> None:
    j0 = n - pos - half + 1
    if add:
        buf[pos:pos + half] += vec[:half]
        buf[j0:j0 + half] += vec[half:2 * half]
    else:
        buf[pos:pos + half] = vec[:half]
        buf[j0:j0 + half] = vec[half:2 * half]


def halfcomplex_irfft(buf: np.ndarray) -> np.ndarray:
    """Inverse of the engine's packed real spectrum: buf[k] = Re X_k (k <= N/2), buf[N-k] = Im X_k.

    Equivalent to the split-radix inverse real FFT at 0x63684b60 (which divides by N)."""
    n = len(buf)
    X = np.zeros(n // 2 + 1, np.complex128)
    X.real = buf[:n // 2 + 1]
    X.imag[1:n // 2] = buf[n - 1:n // 2:-1]
    return np.fft.irfft(X, n)


def _wrap(src: np.ndarray, length: int) -> np.ndarray:
    """0x6368864b: the first half of the IFFT starts the period, the second half ends it."""
    n = len(src)
    m = min(n // 2, length)
    dst = np.zeros(length, np.float64)
    dst[:m] = src[:m]
    dst[length - m:length] += src[n - m:n]
    return dst


def unit_excitation(inv: Inventory, u: Unit, noise: Optional[np.ndarray] = None, noise_pos: int = 0,
                    whisper: bool = False, return_spectra: bool = False):
    """Rebuild the unit's excitation exactly as the engine's decoder does.

    Returns (exc float32 [n_samples], frame_starts int64 [nf+1], new_noise_pos) and, with
    ``return_spectra``, a 4th element: the packed spectrum per voiced frame (None if unvoiced).
    ``whisper`` replaces voiced pulses by noise (the BackEnd whisper flag, ms-header 3.3)."""
    if noise is None:
        noise = noise_table(inv.sample_rate)
    N = inv.fft_size
    n_b = len(inv.exc_cb_b)
    buf = np.zeros(N, np.float64)
    out = np.zeros(u.n_samples, np.float32)
    starts = np.zeros(u.n_frames + 1, np.int64)
    spectra: List[Optional[np.ndarray]] = []
    t = 0
    for f in range(u.n_frames):
        v = int(u.period[f])
        L = abs(v)
        if v > 0 and not whisper:
            s = u.exc_set(f, n_b)
            cbs = inv.exc_cb_a if s == 'A' else inv.exc_cb_b
            if s == 'A':
                buf[:] = 0.0
            pos = 1
            codes = u.exc[f]
            for k, cb in enumerate(cbs):
                half = cb.dim // 2
                _fill(buf, cb.data[int(codes[k])].astype(np.float64), pos, half, N, s == 'B')
                pos += half
            if return_spectra:
                spectra.append(buf.copy())
            seg = _wrap(halfcomplex_irfft(buf) * float(u.gain[f]), L)
        else:
            g = float(np.float32(u.gain[f]) * np.float32(0.02))
            if noise_pos + L >= inv.sample_rate:
                noise_pos = 0
            seg = noise[noise_pos:noise_pos + L].astype(np.float64) * g
            noise_pos += L
            if return_spectra:
                spectra.append(None)
        out[t:t + L] = seg
        starts[f] = t
        t += L
    starts[-1] = t
    if return_spectra:
        return out, starts, noise_pos, spectra
    return out, starts, noise_pos


def lpc_filter(exc: np.ndarray, starts: np.ndarray, lpc: np.ndarray,
               mem: Optional[np.ndarray] = None) -> Tuple[np.ndarray, np.ndarray]:
    """All-pole filter 1/A(z), switched per frame, memory carried across frames (filter 0x636712d5:
    y[n] = x[n] - sum_k a_k y[n-k]). ``mem[k-1]`` = y[n-k]. float64 reference implementation."""
    p = lpc.shape[1] - 1
    hl = [0.0] * p if mem is None else [float(v) for v in mem]
    y = np.zeros(len(exc))
    xs = np.asarray(exc, np.float64).tolist()
    for f in range(len(starts) - 1):
        a = lpc[f, 1:].astype(np.float64).tolist()
        for n in range(int(starts[f]), int(starts[f + 1])):
            acc = xs[n]
            for k in range(p):
                acc -= a[k] * hl[k]
            hl.pop()
            hl.insert(0, acc)
            y[n] = acc
    return y, np.array(hl)


def synth_unit(inv: Inventory, u: Unit, noise: Optional[np.ndarray] = None, noise_pos: int = 0,
               whisper: bool = False, mem: Optional[np.ndarray] = None):
    """Natural-prosody resynthesis of one unit (no re-timing or re-pitching).

    Returns (y float64 on the int16 scale, new_noise_pos, filter_memory). This is the float64
    decoder reference; the engine's float32 prosody pipeline lives in ``voiceforge.ms.synth``."""
    exc, starts, npos = unit_excitation(inv, u, noise, noise_pos, whisper)
    y, mem = lpc_filter(exc, starts, unit_lpc(inv, u), mem)
    return y, npos, mem


# --------------------------------------------------------------------------------------------
# summaries
# --------------------------------------------------------------------------------------------
def summary(inv: Inventory) -> dict:
    """JSON-able statistics of the inventory (codebook shapes, frames, voicing, durations)."""
    us = [u for u in inv.units if u is not None]
    out = {
        'sample_rate': inv.sample_rate, 'lpc_order': inv.lpc_order,
        'fft_size': inv.fft_size, 'fft_log2': inv.fft_log2,
        'lsf_codebooks': [[cb.n, cb.dim] for cb in inv.lsf_cb],
        'exc_codebooks_a': [[cb.n, cb.dim] for cb in inv.exc_cb_a],
        'exc_codebooks_b': [[cb.n, cb.dim] for cb in inv.exc_cb_b],
        'n_units': inv.n_units,
        'empty_units': [i for i, u in enumerate(inv.units) if u is None],
    }
    if not us:
        return out
    nf = np.array([u.n_frames for u in us])
    allp = np.concatenate([u.period for u in us]).astype(np.int64)
    voiced = allp > 0
    n_b = len(inv.exc_cb_b)
    seta = sum(1 for u in us for f in range(u.n_frames) if u.exc_set(f, n_b) == 'A')
    out.update({
        'frames': {'total': int(nf.sum()), 'min': int(nf.min()), 'max': int(nf.max()),
                   'mean': float(nf.mean())},
        'voiced_frames': int(voiced.sum()), 'unvoiced_frames': int((~voiced).sum()),
        'set_a_frames': seta, 'set_b_frames': int(voiced.sum()) - seta,
        'voiced_period_range': [int(allp[voiced].min()), int(allp[voiced].max())] if voiced.any() else None,
        'unvoiced_len_range': [int(-allp[~voiced].max()), int(-allp[~voiced].min())] if (~voiced).any() else None,
        'total_seconds': float(np.abs(allp).sum() / inv.sample_rate),
    })
    return out


def unit_track(inv: Inventory, u: Unit) -> dict:
    """Per-frame parameter track of one unit (JSON-able): periods, F0, gains, LSFs, codes."""
    lsf = unit_lsf(inv, u)
    starts = np.concatenate([[0], np.cumsum(np.abs(u.period.astype(np.int64)))])
    n_b = len(inv.exc_cb_b)
    return {
        'unit': u.index, 'n_frames': u.n_frames, 'n_samples': u.n_samples,
        'frame_start': [int(x) for x in starts[:-1]],
        'period': [int(x) for x in u.period],
        'voiced': [bool(x) for x in u.voiced],
        'f0_hz': [float(inv.sample_rate / x) if x > 0 else 0.0 for x in u.period],
        'gain': [float(g) for g in u.gain],
        'lsf_idx': u.lsf_idx.tolist(),
        'lsf_hz': (lsf.astype(np.float64) * inv.sample_rate).round(2).tolist(),
        'exc_set': [u.exc_set(f, n_b) for f in range(u.n_frames)],
        'exc_idx': [None if e is None else [int(x) for x in e] for e in u.exc],
    }


# --------------------------------------------------------------------------------------------
# writers / voice creation helpers
# --------------------------------------------------------------------------------------------
def make_unit(index: int, period: Sequence[int], lsf_idx, gain, exc) -> Unit:
    """Build a Unit with the right dtypes."""
    return Unit(index, np.asarray(period, np.int32), np.asarray(lsf_idx, np.uint8),
                np.asarray(gain, np.float32), [None if e is None else np.asarray(e, np.uint8) for e in exc])


def quantize_lsf(inv: Inventory, lsf: np.ndarray) -> np.ndarray:
    """Nearest-neighbour split VQ of one (lpc_order,) LSF vector -> uint8 indices."""
    lsf = np.asarray(lsf, np.float64)
    out, pos = [], 0
    for cb in inv.lsf_cb:
        seg = lsf[pos:pos + cb.dim]
        out.append(int(np.argmin(((cb.data - seg) ** 2).sum(1))))
        pos += cb.dim
    return np.array(out, np.uint8)


def encode_voiced_frame(inv: Inventory, target: np.ndarray, prev: Optional[np.ndarray]):
    """Greedy closed-loop coding of one voiced frame's packed excitation spectrum.

    target: packed spectrum (fft_size,) in the engine layout (see :func:`halfcomplex_irfft`),
            scaled so that gain 1 gives the wanted pulse.
    prev:   the decoder's spectrum after the previous voiced frame (set B is coded against it),
            or None to force set A.
    Returns (codes uint8, reconstructed spectrum, 'A' | 'B')."""
    N = inv.fft_size
    use_b = prev is not None and len(inv.exc_cb_b) > 0
    cbs = inv.exc_cb_b if use_b else inv.exc_cb_a
    buf = prev.astype(np.float64).copy() if use_b else np.zeros(N)
    codes, pos = [], 1
    for cb in cbs:
        half = cb.dim // 2
        j0 = N - pos - half + 1
        want = np.concatenate([target[pos:pos + half], target[j0:j0 + half]])
        have = np.concatenate([buf[pos:pos + half], buf[j0:j0 + half]]) if use_b else 0.0
        k = int(np.argmin(((cb.data - (want - have)) ** 2).sum(1)))
        codes.append(k)
        _fill(buf, cb.data[k].astype(np.float64), pos, half, N, use_b)
        pos += half
    return np.array(codes, np.uint8), buf, ('B' if use_b else 'A')


def lpc_analysis(x: np.ndarray, order: int, sample_rate: int = 22050) -> np.ndarray:
    """Autocorrelation LPC (Hamming window, 60 Hz Gaussian lag window, 1e-4 white-noise
    correction, Levinson-Durbin). Returns A(z) = [1, a1..ap]."""
    x = np.asarray(x, np.float64)
    w = x * np.hamming(len(x))
    r = np.correlate(w, w, 'full')[len(w) - 1:len(w) + order]
    a = np.zeros(order + 1)
    a[0] = 1.0
    if len(r) < order + 1 or r[0] <= 0:
        return a
    r = r * np.exp(-0.5 * (2 * np.pi * 60.0 / sample_rate * np.arange(order + 1)) ** 2)
    r[0] *= 1.0001
    err = r[0]
    for i in range(1, order + 1):
        k = -(r[i] + np.dot(a[1:i], r[i - 1:0:-1])) / err
        a[1:i] = a[1:i] + k * a[i - 1:0:-1]
        a[i] = k
        err *= (1 - k * k)
    return a


def _period_to_src(seg: np.ndarray, n: int) -> np.ndarray:
    """Inverse of :func:`_wrap`: place one period circularly around t = 0 in n points."""
    L = len(seg)
    h1 = min(n // 2, (L + 1) // 2)
    h2 = min(n // 2, L - h1)
    src = np.zeros(n)
    src[:h1] = seg[:h1]
    if h2:
        src[n - h2:] = seg[L - h2:]
    return src


def _packed(X: np.ndarray, n: int) -> np.ndarray:
    buf = np.zeros(n)
    buf[1:n // 2] = X.real[1:n // 2]
    buf[n - 1:n // 2:-1] = X.imag[1:n // 2]
    return buf


def analyze_unit(inv: Inventory, x: np.ndarray, period: Sequence[int], index: int = 0,
                 spec_energy: float = 450.0) -> Unit:
    """Baseline encoder: waveform x (int16 scale) with frames given by signed lengths ``period``
    -> Unit coded with the inventory's codebooks.

    Per frame: LPC (window ~2.5 periods centred on the frame) -> LSF -> split VQ; residual through
    the quantised A(z); voiced periods -> 512-point packed spectrum normalised to
    ``spec_energy`` -> closed-loop set A/B VQ -> least-squares gain; unvoiced gain = residual RMS
    / (noise RMS * 0.02). Re-encoding stock units gives about 4-13 dB waveform SNR; the
    analysis-by-synthesis encoder is ``voiceforge.ms.encoder``."""
    x = np.asarray(x, np.float64)
    per = np.asarray(period, np.int32)
    N, p = inv.fft_size, inv.lpc_order
    starts = np.concatenate([[0], np.cumsum(np.abs(per.astype(np.int64)))])
    nf = len(per)
    lsf_idx = np.zeros((nf, len(inv.lsf_cb)), np.uint8)
    lpcq = np.zeros((nf, p + 1))
    for f in range(nf):
        L = abs(int(per[f]))
        c = (starts[f] + starts[f + 1]) / 2.0
        W = int(np.clip(2.5 * L, 320, 1024))
        a0 = int(c - W / 2)
        seg = np.zeros(W)
        lo, hi = max(a0, 0), min(a0 + W, len(x))
        if hi > lo:
            seg[lo - a0:hi - a0] = x[lo:hi]
        a = lpc_analysis(seg, p, inv.sample_rate)
        try:
            lsf = lpc_to_lsf(a)
        except ValueError:
            lsf = np.linspace(0.02, 0.48, p)
        lsf_idx[f] = quantize_lsf(inv, lsf)
        q = np.concatenate([inv.lsf_cb[k].data[lsf_idx[f, k]] for k in range(len(inv.lsf_cb))])
        lpcq[f] = lsf_to_lpc(q)
    e = np.zeros(len(x))
    xp = np.concatenate([np.zeros(p), x])
    for f in range(nf):
        a = lpcq[f]
        for n in range(int(starts[f]), int(min(starts[f + 1], len(x)))):
            e[n] = np.dot(a, xp[n + p::-1][:p + 1])
    noise_rms = float(np.sqrt(np.mean(noise_table(inv.sample_rate).astype(np.float64) ** 2))) * 0.02
    gains = np.zeros(nf, np.float32)
    exc: List[Optional[np.ndarray]] = []
    prev = None
    for f in range(nf):
        L = abs(int(per[f]))
        seg = e[int(starts[f]):int(starts[f + 1])]
        if per[f] > 0:
            X = np.fft.rfft(_period_to_src(seg, N))
            en = float(np.sum(np.abs(X[1:N // 2]) ** 2))
            g = np.sqrt(en / spec_energy) if en > 0 else 1.0
            use_prev = prev if (f > 0 and per[f - 1] >= 0) else None
            codes, buf, _ = encode_voiced_frame(inv, _packed(X, N) / g, use_prev)
            y1 = _wrap(halfcomplex_irfft(buf), L)
            den = float(np.dot(y1, y1))
            gfit = float(np.dot(seg, y1) / den) if den > 0 else g
            gains[f] = max(gfit, 1e-3)
            exc.append(codes)
            prev = buf
        else:
            gains[f] = max(float(np.sqrt(np.mean(seg ** 2))) / noise_rms, 1e-3) if L else 1e-3
            exc.append(None)
            if per[f] < 0:
                prev = None
    return Unit(index, per.copy(), lsf_idx, gains, exc)


def kmeans(X: np.ndarray, k: int, iters: int = 25, seed: int = 0) -> np.ndarray:
    """k-means (k-means++ seeding, chunked distances, empty clusters re-seeded at the farthest
    points). Returns float32 (k, dim)."""
    X = np.asarray(X, np.float64)
    rng = np.random.default_rng(seed)
    if len(X) < k:
        pad = X[rng.integers(0, len(X), k - len(X))] + 1e-6 * rng.standard_normal((k - len(X), X.shape[1]))
        X = np.concatenate([X, pad])
    C = [X[rng.integers(len(X))]]
    d2 = ((X - C[0]) ** 2).sum(1)
    for _ in range(1, k):
        C.append(X[rng.choice(len(X), p=d2 / d2.sum())] if d2.sum() > 0 else X[rng.integers(len(X))])
        d2 = np.minimum(d2, ((X - C[-1]) ** 2).sum(1))
    Cm = np.array(C)

    def assign(C: np.ndarray):
        lab = np.empty(len(X), np.int64)
        dist = np.empty(len(X))
        cc = (C ** 2).sum(1)
        for s in range(0, len(X), 8192):
            xb = X[s:s + 8192]
            d = (xb ** 2).sum(1)[:, None] - 2 * xb @ C.T + cc[None]
            lab[s:s + 8192] = d.argmin(1)
            dist[s:s + 8192] = d.min(1)
        return lab, dist

    for _ in range(iters):
        lab, dist = assign(Cm)
        cnt = np.bincount(lab, minlength=k)
        newC = np.zeros_like(Cm)
        np.add.at(newC, lab, X)
        nz = cnt > 0
        newC[nz] /= cnt[nz][:, None]
        newC[~nz] = X[np.argsort(-dist)[:int((~nz).sum())]]
        done = np.allclose(newC, Cm)
        Cm = newC
        if done:
            break
    return Cm.astype(np.float32)


def train_lsf_codebooks(lsf: np.ndarray, dims: Sequence[int] = (3, 3, 3, 3, 4, 4), n: int = 256,
                        **kw) -> List[Codebook]:
    """Split-VQ LSF codebooks from (M, order) LSF vectors in cycles/sample."""
    out, pos = [], 0
    for d in dims:
        out.append(Codebook(kmeans(lsf[:, pos:pos + d], n, **kw)))
        pos += d
    return out


def _split_vectors(S: np.ndarray, dims: Sequence[int], N: int):
    pos = 1
    for d in dims:
        h = d // 2
        j0 = N - pos - h + 1
        yield np.concatenate([S[:, pos:pos + h], S[:, j0:j0 + h]], axis=1)
        pos += h


def train_exc_codebooks(spec_a: np.ndarray, spec_b_delta: np.ndarray,
                        dims_a: Sequence[int] = (10, 10, 16, 22, 28, 32, 36, 40, 60, 100, 156),
                        dims_b: Sequence[int] = (10, 10, 10, 12, 12, 14, 18, 32, 36, 40, 60, 100, 156),
                        n: int = 128, fft_size: int = 512, **kw):
    """Excitation codebooks from packed, gain-normalised period spectra (rows of fft_size):
    ``spec_a`` = spectra of frames that start a voiced run, ``spec_b_delta`` = S_f - S_(f-1) of
    the others. Open loop; re-encode with :func:`encode_voiced_frame` afterwards."""
    A = [Codebook(kmeans(v, n, **kw)) for v in _split_vectors(np.asarray(spec_a), dims_a, fft_size)]
    B = [Codebook(kmeans(v, n, **kw)) for v in _split_vectors(np.asarray(spec_b_delta), dims_b, fft_size)]
    return A, B


# --------------------------------------------------------------------------------------------
# numpy archives (lossless)
# --------------------------------------------------------------------------------------------
def codebook_arrays(inv: Inventory) -> Dict[str, np.ndarray]:
    """{'header': [rate, order, fft, log2], 'n_cb': [L, A, B], 'cb_lsf_00': ..., 'cb_exca_00': ...,
    'cb_excb_00': ...} - everything but the units."""
    arrs = {'header': np.array([inv.sample_rate, inv.lpc_order, inv.fft_size, inv.fft_log2], np.int32),
            'n_cb': np.array([len(inv.lsf_cb), len(inv.exc_cb_a), len(inv.exc_cb_b)], np.int32)}
    for nm, lst in (('lsf', inv.lsf_cb), ('exca', inv.exc_cb_a), ('excb', inv.exc_cb_b)):
        for k, cb in enumerate(lst):
            arrs['cb_%s_%02d' % (nm, k)] = cb.data.astype(np.float32)
    return arrs


def unit_arrays(inv: Inventory) -> Dict[str, np.ndarray]:
    """All unit parameters as flat arrays: unit_nframes (-1 = empty unit), period, lsf_idx, gain,
    exc_codes (voiced frames in order), extra + extra_len."""
    us = [u for u in inv.units if u is not None]
    codes = [e for u in us for e in u.exc if e is not None]
    extra = [u.extra for u in us]
    nl = len(inv.lsf_cb)
    return {
        'unit_nframes': np.array([-1 if u is None else u.n_frames for u in inv.units], np.int32),
        'period': np.concatenate([u.period for u in us]).astype(np.int32) if us else np.zeros(0, np.int32),
        'lsf_idx': (np.concatenate([u.lsf_idx for u in us]).astype(np.uint8) if us
                    else np.zeros((0, nl), np.uint8)),
        'gain': np.concatenate([u.gain for u in us]).astype(np.float32) if us else np.zeros(0, np.float32),
        'exc_codes': np.concatenate(codes).astype(np.uint8) if codes else np.zeros(0, np.uint8),
        'extra': np.frombuffer(b''.join(extra), np.uint8),
        'extra_len': np.array([len(x) for x in extra], np.int32),
    }


def from_arrays(cb: Dict[str, np.ndarray], un: Dict[str, np.ndarray]) -> Inventory:
    """Inverse of :func:`codebook_arrays` + :func:`unit_arrays`."""
    try:
        rate, order, nfft, lg = (int(x) for x in cb['header'])
        n_l, n_a, n_b = (int(x) for x in cb['n_cb'])
        inv = Inventory(rate, order, nfft, lg,
                        [Codebook(cb['cb_lsf_%02d' % k]) for k in range(n_l)],
                        [Codebook(cb['cb_exca_%02d' % k]) for k in range(n_a)],
                        [Codebook(cb['cb_excb_%02d' % k]) for k in range(n_b)], [])
        per_all, lsf_all, g_all = un['period'], un['lsf_idx'], un['gain']
        codes, extra, elen = un['exc_codes'], np.asarray(un['extra'], np.uint8).tobytes(), un['extra_len']
    except KeyError as ex:
        raise FormatError('inventory archive lacks array %s' % ex) from None
    fp = cp = xp = j = 0
    for i, nf in enumerate(int(x) for x in un['unit_nframes']):
        if nf < 0:
            inv.units.append(None)
            continue
        per = np.asarray(per_all[fp:fp + nf], np.int32)
        u = Unit(i, per.copy(), np.asarray(lsf_all[fp:fp + nf], np.uint8).copy(),
                 np.asarray(g_all[fp:fp + nf], np.float32).copy(), [], b'')
        for f in range(nf):
            if per[f] > 0:
                k = n_a if u.exc_set(f, n_b) == 'A' else n_b
                u.exc.append(np.asarray(codes[cp:cp + k], np.uint8).copy())
                cp += k
            else:
                u.exc.append(None)
        u.extra = extra[xp:xp + int(elen[j])]
        xp += int(elen[j])
        j += 1
        fp += nf
        inv.units.append(u)
    if fp != len(per_all) or cp != len(codes):
        raise FormatError('inventory archive: frame/code arrays do not match unit_nframes')
    return inv


def to_npz(inv: Inventory, path) -> None:
    """One editable numpy archive of the whole Inventory (:func:`from_npz` rebuilds it exactly)."""
    np.savez(path, **codebook_arrays(inv), **unit_arrays(inv))


def from_npz(path) -> Inventory:
    with np.load(path) as z:
        arrs = {k: z[k] for k in z.files}
    return from_arrays(arrs, arrs)
