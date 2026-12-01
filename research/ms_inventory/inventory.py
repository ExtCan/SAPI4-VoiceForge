"""Microsoft TTS (msttssyn.dll, "Microsoft Speech Build 4.0.4.2512") .vce ``Inventory`` stream.

Parser, byte-exact serializer, unit decoder and a simple synthesizer for the
acoustic unit inventory used by the Sam / Mary / Mike SAPI4 voices.

Layout (all little-endian; see notes/ms-inventory.md for the full spec)::

    int32 sample_rate        22050
    int32 lpc_order          20
    int32 n_lsf_cb           6     split-VQ LSF codebooks (256 x dim each, dims sum to lpc_order)
    int32 n_exc_cb_a         11    "absolute" excitation-spectrum codebooks
    int32 n_exc_cb_b         13    "differential" excitation-spectrum codebooks
    int32 fft_size           512
    int32 fft_log2           9
    n_lsf_cb   x Codebook    {int32 n, int32 dim, float32 data[n*dim]}
    n_exc_cb_a x Codebook
    n_exc_cb_b x Codebook
    int32 n_units            N (highest valid unit index; unit 0 is a dummy of length 0)
    int32 table_bytes        4*(N+1) + len(unit data)
    int32 offset[N+1]        byte offset of unit i relative to the end of this table
    unit data ...

Unit i (1..N)::

    int32  n_frames
    period[n_frames]         escape-coded signed integers (see decode_period); >0 voiced
                             pitch period in samples, <=0 unvoiced frame of -v samples
    uint8  lsf_idx[n_frames][n_lsf_cb]
    float32 gain[n_frames]
    for each voiced frame: n_exc_cb_a bytes (set A) if it is the first frame or the
                           previous period is < 0, else n_exc_cb_b bytes (set B)

Engine evidence (msttssyn.dll, image base 0x63670000):
    0x636720f4  Inventory loader (stream "Inventory" opened at 0x63681722)
    0x63672010  header reader, 0x63671f8d codebook reader
    0x636719fa  unit decoder (frames -> LPC + excitation)
    0x63675c05  period decoder, 0x63678470 LSF->LPC, 0x6368874c/0x636887a7 spectrum fill/add,
    0x63684b60  inverse real split-radix FFT, 0x6368864b period wrap, 0x63675d45 noise table

Only numpy is required.  Run ``py -I inventory.py selftest`` for the self-test.
"""
from __future__ import annotations

import io
import json
import os
import struct
import sys
import wave
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Union

import numpy as np

__all__ = [
    'Codebook', 'Unit', 'Inventory', 'parse', 'serialize', 'serialize_unit', 'load_bytes',
    'read_vce_stream', 'decode_period', 'encode_period', 'unit_lsf', 'lsf_to_lpc', 'lpc_to_lsf',
    'unit_lpc', 'noise_table', 'halfcomplex_irfft', 'unit_excitation', 'lpc_filter', 'synth_unit',
    'synth_units', 'write_wav', 'summary', 'unit_track', 'quantize_lsf', 'encode_voiced_frame',
    'make_unit', 'lpc_analysis', 'analyze_unit', 'validate', 'kmeans', 'train_lsf_codebooks',
    'train_exc_codebooks', 'senone_labels', 'parse_altunits', 'read_oracle', 'compare_oracle',
    'selftest',
]

OLE_MAGIC = bytes.fromhex('d0cf11e0a1b11ae1')
HERE = os.path.dirname(os.path.abspath(__file__))
RESEARCH = os.path.dirname(HERE)
DEFAULT_ROOT = os.path.normpath(os.path.join(RESEARCH, '..', '..', 'Decompiled'))
VOICES = ('sam', 'female', 'male')


# --------------------------------------------------------------------------------------------
# object model
# --------------------------------------------------------------------------------------------
@dataclass
class Codebook:
    """{int32 n, int32 dim, float32 data[n*dim]} as read by 0x63671f8d."""
    data: np.ndarray  # float32, shape (n, dim)

    @property
    def n(self) -> int:
        return int(self.data.shape[0])

    @property
    def dim(self) -> int:
        return int(self.data.shape[1])


@dataclass
class Unit:
    """One inventory unit (one senone).  Arrays are per frame."""
    index: int
    period: np.ndarray            # int32 (nf,)  >0 voiced pitch period [samples], <=0 unvoiced length
    lsf_idx: np.ndarray           # uint8 (nf, n_lsf_cb)
    gain: np.ndarray              # float32 (nf,)
    exc: List[Optional[np.ndarray]]  # per frame: None (unvoiced) or uint8 (11 or 13) codebook indices
    extra: bytes = b''            # unparsed trailing bytes (always empty in the shipped voices)

    @property
    def n_frames(self) -> int:
        return int(len(self.period))

    @property
    def voiced(self) -> np.ndarray:
        return self.period > 0

    @property
    def n_samples(self) -> int:
        return int(np.abs(self.period).sum())

    def exc_set(self, f: int, n_b: int = 13) -> Optional[str]:
        """Which excitation codebook set the engine uses for frame f ('A', 'B' or None)."""
        if self.period[f] <= 0:
            return None
        if n_b == 0 or f == 0 or self.period[f - 1] < 0:
            return 'A'
        return 'B'


@dataclass
class Inventory:
    sample_rate: int = 22050
    lpc_order: int = 20
    fft_size: int = 512
    fft_log2: int = 9
    lsf_cb: List[Codebook] = field(default_factory=list)
    exc_cb_a: List[Codebook] = field(default_factory=list)
    exc_cb_b: List[Codebook] = field(default_factory=list)
    units: List[Optional[Unit]] = field(default_factory=list)   # index 0..N; None = zero-length

    @property
    def n_units(self) -> int:
        """The value stored in the file: highest unit index (len(units) - 1)."""
        return len(self.units) - 1

    def unit(self, i: int) -> Unit:
        u = self.units[i]
        if u is None:
            raise KeyError('unit %d is empty' % i)
        return u


# --------------------------------------------------------------------------------------------
# period (frame length) escape code - 0x63675c05
# --------------------------------------------------------------------------------------------
def _s8(b: int) -> int:
    return b - 256 if b > 127 else b


def decode_period(buf: bytes, pos: int, n: int):
    """Decode n escape-coded integers starting at buf[pos]; returns (list, new_pos).

    byte 0x7f: value = 127 + following bytes, continuing while the byte just consumed is 0x7f
    byte 0x80: value = -128 + following bytes, continuing while the byte just consumed is 0x80
    other    : value = signed byte
    (The engine passes base 0; bytes after an escape are added as signed int8.)
    """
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
    """Canonical encoder (reproduces every byte of the shipped voices)."""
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
def _import_cfb():
    """Import the shared compound-file reader research/cfb.py without writing __pycache__ there."""
    if RESEARCH not in sys.path:
        sys.path.insert(0, RESEARCH)
    old = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        import cfb
    finally:
        sys.dont_write_bytecode = old
    return cfb


def read_vce_stream(vce_path: str, name: str) -> bytes:
    """Read any stream (e.g. 'Senone', 'AltUnits') from a .vce compound file."""
    return _import_cfb().CFB(vce_path).read(name)


def load_bytes(src: Union[str, bytes, bytearray, os.PathLike]) -> bytes:
    """Accept raw Inventory bytes, a dumped Inventory stream, or a .vce compound file."""
    if isinstance(src, (bytes, bytearray, memoryview)):
        data = bytes(src)
    else:
        with open(src, 'rb') as f:
            data = f.read()
    if data[:8] == OLE_MAGIC:
        cfb = _import_cfb()
        # CFB() wants a path
        if isinstance(src, (bytes, bytearray, memoryview)):
            import tempfile
            with tempfile.NamedTemporaryFile(delete=False, suffix='.vce') as t:
                t.write(data)
                tmp = t.name
            try:
                c = cfb.CFB(tmp)
            finally:
                os.unlink(tmp)
        else:
            c = cfb.CFB(os.fspath(src))
        data = c.read('Inventory')
    return data


def _read_cb(d: bytes, off: int):
    n, dim = struct.unpack_from('<2i', d, off)
    if not (0 < n <= 1 << 20 and 0 < dim <= 4096):
        raise ValueError('bad codebook header n=%d dim=%d at 0x%x' % (n, dim, off))
    arr = np.frombuffer(d, '<f4', n * dim, off + 8).reshape(n, dim).copy()
    return Codebook(arr), off + 8 + n * dim * 4


def _parse_unit(blob: bytes, start: int, end: int, idx: int, n_lsf: int, n_a: int, n_b: int,
                strict: bool = True) -> Unit:
    pos = start
    nf = struct.unpack_from('<i', blob, pos)[0]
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
    if pos > end:
        raise ValueError('unit %d overruns its slot (%d > %d)' % (idx, pos - start, end - start))
    extra = blob[pos:end]
    if extra and strict:
        raise ValueError('unit %d has %d unparsed bytes' % (idx, len(extra)))
    return Unit(idx, np.array(per, np.int32), lsf, gain, exc, bytes(extra))


def parse(src, strict: bool = True) -> Inventory:
    """Parse an Inventory stream (bytes, dumped .bin, or .vce compound file)."""
    d = load_bytes(src)
    rate, order, n_lsf, n_a, n_b, nfft, lg = struct.unpack_from('<7i', d, 0)
    off = 28
    inv = Inventory(rate, order, nfft, lg)
    for lst, cnt in ((inv.lsf_cb, n_lsf), (inv.exc_cb_a, n_a), (inv.exc_cb_b, n_b)):
        for _ in range(cnt):
            cb, off = _read_cb(d, off)
            lst.append(cb)
    n, size = struct.unpack_from('<2i', d, off)
    off += 8
    if off + size != len(d):
        raise ValueError('unit table size %d does not reach end of stream (%d)' % (size, len(d) - off))
    offs = np.frombuffer(d, '<i4', n + 1, off).astype(np.int64)
    blob = d[off + 4 * (n + 1):]
    ends = list(offs[1:]) + [len(blob)]
    if np.any(np.diff(offs) < 0) or offs[0] != 0:
        raise ValueError('unit offsets are not monotonic from 0 (layout not supported)')
    for i in range(n + 1):
        s, e = int(offs[i]), int(ends[i])
        if e == s:
            inv.units.append(None)
        else:
            inv.units.append(_parse_unit(blob, s, e, i, n_lsf, n_a, n_b, strict))
    return inv


def serialize_unit(u: Unit, n_b: int = 13) -> bytes:
    out = bytearray()
    nf = u.n_frames
    out += struct.pack('<i', nf)
    for v in u.period:
        out += encode_period(int(v))
    out += np.ascontiguousarray(u.lsf_idx, np.uint8).tobytes()
    out += np.ascontiguousarray(u.gain, '<f4').tobytes()
    for f in range(nf):
        if u.period[f] > 0:
            e = u.exc[f]
            if e is None:
                raise ValueError('unit %d frame %d is voiced but has no excitation codes' % (u.index, f))
            out += np.ascontiguousarray(e, np.uint8).tobytes()
    out += u.extra
    return bytes(out)


def serialize(inv: Inventory) -> bytes:
    """Inverse of parse(); byte-identical for the shipped voices."""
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
    for c in chunks:
        out += c
    return bytes(out)


# --------------------------------------------------------------------------------------------
# decoding: LSF -> LPC  (0x63678470)
# --------------------------------------------------------------------------------------------
def unit_lsf(inv: Inventory, u: Unit) -> np.ndarray:
    """(nf, lpc_order) float32 LSFs in cycles/sample (0..0.5), concatenated split-VQ entries."""
    parts = [inv.lsf_cb[k].data[u.lsf_idx[:, k]] for k in range(len(inv.lsf_cb))]
    return np.concatenate(parts, axis=1)


def lsf_to_lpc(lsf: np.ndarray) -> np.ndarray:
    """LSF (cycles/sample, ascending) -> A(z) = [1, a1..ap]; synthesis is y = x - sum a_k y[n-k].

    Same maths as the engine's impulse-response LSP->LPC routine 0x63678470 (which sorts the
    vector with qsort first if it is not strictly increasing, 0x63688708).
    """
    w = np.asarray(lsf, np.float64)
    if np.any(np.diff(w) <= 0):
        w = np.sort(w)
    p = len(w)
    om = 2 * np.pi * w
    P = np.array([1.0])
    Q = np.array([1.0])
    for i, o in enumerate(om):
        sec = np.array([1.0, -2.0 * np.cos(o), 1.0])
        if i % 2 == 0:
            P = np.convolve(P, sec)
        else:
            Q = np.convolve(Q, sec)
    if p % 2 == 0:
        P = np.convolve(P, [1.0, 1.0])
        Q = np.convolve(Q, [1.0, -1.0])
    else:  # odd order (textbook form; the engine routine assumes even order, shipped voices use 20)
        Q = np.convolve(Q, [1.0, 0.0, -1.0])
    a = 0.5 * (P + Q)
    return a[:p + 1]


def unit_lpc(inv: Inventory, u: Unit) -> np.ndarray:
    lsf = unit_lsf(inv, u)
    return np.stack([lsf_to_lpc(x) for x in lsf]).astype(np.float32)


# --------------------------------------------------------------------------------------------
# excitation  (0x636719fa body, 0x6368874c, 0x636887a7, 0x63684b60, 0x6368864b, 0x63675d45)
# --------------------------------------------------------------------------------------------
def _msvc_rand(seed: int):
    state = seed & 0xFFFFFFFF
    while True:
        state = (state * 214013 + 2531011) & 0xFFFFFFFF
        yield (state >> 16) & 0x7FFF


def noise_table(n: int = 22050, seed: int = 1) -> np.ndarray:
    """int8 Gaussian noise table built at load time (0x63675d45 / 0x63675c95).

    Box-Muller on MSVCRT rand() (seed 1 unless the host already consumed rand values),
    x = float32(r*cos) then float32(r*sin) alternately, *50, rounded half away from zero,
    stored as the low byte (values beyond +-127 wrap, exactly like the engine).
    """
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
    return out


def _fill(buf, vec, pos, half, n, add):
    j0 = n - pos - half + 1
    if add:
        buf[pos:pos + half] += vec[:half]
        buf[j0:j0 + half] += vec[half:2 * half]
    else:
        buf[pos:pos + half] = vec[:half]
        buf[j0:j0 + half] = vec[half:2 * half]


def halfcomplex_irfft(buf: np.ndarray) -> np.ndarray:
    """Inverse of the engine's packed real spectrum: buf[k]=Re X_k (k<=N/2), buf[N-k]=Im X_k.

    Equivalent to Sorensen's split-radix inverse real FFT at 0x63684b60 (which divides by N).
    """
    n = len(buf)
    X = np.zeros(n // 2 + 1, np.complex128)
    X.real = buf[:n // 2 + 1]
    X.imag[1:n // 2] = buf[n - 1:n // 2:-1]
    return np.fft.irfft(X, n)


def _wrap(src: np.ndarray, length: int) -> np.ndarray:
    """0x6368864b: first half of the IFFT -> start of period, second half -> end (circular)."""
    n = len(src)
    m = min(n // 2, length)
    dst = np.zeros(length, np.float64)
    dst[:m] = src[:m]
    dst[length - m:length] += src[n - m:n]
    return dst


def unit_excitation(inv: Inventory, u: Unit, noise: Optional[np.ndarray] = None,
                    noise_pos: int = 0, whisper: bool = False, return_spectra: bool = False):
    """Reconstruct the unit's excitation exactly as the engine's unit decoder does.

    Returns (exc float32 [n_samples], frame_starts int[nf+1], new_noise_pos[, spectra]).
    """
    if noise is None:
        noise = noise_table(inv.sample_rate)
    N = inv.fft_size
    n_b = len(inv.exc_cb_b)
    buf = np.zeros(N, np.float64)
    out = np.zeros(u.n_samples, np.float32)
    starts = np.zeros(u.n_frames + 1, np.int64)
    spectra = []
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
            x = halfcomplex_irfft(buf) * float(u.gain[f])
            seg = _wrap(x, L)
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


def lpc_filter(exc: np.ndarray, starts: np.ndarray, lpc: np.ndarray, mem: Optional[np.ndarray] = None):
    """All-pole filter 1/A(z) switched per frame (engine filter 0x636712d5:
    y[n] = x[n] - sum_k a_k y[n-k], memory carried across frames).  mem[k-1] = y[n-k]."""
    p = lpc.shape[1] - 1
    h = np.zeros(p) if mem is None else np.asarray(mem, np.float64).copy()
    y = np.zeros(len(exc))
    for f in range(len(starts) - 1):
        a = lpc[f, 1:].astype(np.float64).tolist()
        hl = h.tolist()
        for n in range(int(starts[f]), int(starts[f + 1])):
            acc = float(exc[n])
            for k in range(p):
                acc -= a[k] * hl[k]
            hl.pop()
            hl.insert(0, acc)
            y[n] = acc
        h = np.array(hl)
    return y, h


def synth_unit(inv: Inventory, u: Unit, noise=None, noise_pos=0, whisper=False, mem=None,
               return_mem=False):
    """Natural-prosody resynthesis of one unit (no pitch/duration modification)."""
    exc, starts, npos = unit_excitation(inv, u, noise, noise_pos, whisper)
    lpc = unit_lpc(inv, u)
    y, mem = lpc_filter(exc, starts, lpc, mem)
    if return_mem:
        return y, npos, mem
    return y, npos


def synth_units(inv: Inventory, ids: Sequence[int], whisper=False, gap_ms: float = 0.0):
    """Concatenate units with continuous filter memory / noise position (simple sanity-check
    concatenation; the real engine additionally re-times and re-pitches every period)."""
    noise = noise_table(inv.sample_rate)
    out, npos, mem = [], 0, None
    gap = np.zeros(int(inv.sample_rate * gap_ms / 1000.0))
    for i in ids:
        y, npos, mem = synth_unit(inv, inv.unit(i), noise, npos, whisper, mem, True)
        out.append(y)
        if len(gap):
            out.append(gap)
            mem = None
    return np.concatenate(out) if out else np.zeros(0)


# --------------------------------------------------------------------------------------------
# companion streams that index the inventory (Senone, AltUnits) - light readers for labelling
# --------------------------------------------------------------------------------------------
def senone_labels(data: bytes):
    """Senone stream: int32 n, then n x 28-byte records {char phone[8], int32 local_index,
    float mean_dur_ms, float sd_dur_ms, float f2, float f3}.  Record k describes unit k+1."""
    n = struct.unpack_from('<i', data, 0)[0]
    out = []
    for i in range(n):
        r = data[4 + 28 * i:4 + 28 * i + 28]
        out.append((r[:8].split(b'\0')[0].decode('latin1'), struct.unpack_from('<i', r, 8)[0])
                   + struct.unpack_from('<4f', r, 12))
    return out


def parse_altunits(data: bytes):
    """AltUnits stream (Sam only): int32 size, then per phone (PhoneFile order) int32 count and
    count records {char ctx[] (phone ids, NUL), u8 flags, [flags&4: u8 c + c*int16],
    [flags&8: u8 c + c*int16], int16 n, int16 unit[n], char tail[] (NUL)}  (reader 0x6368587f)."""
    size = struct.unpack_from('<i', data, 0)[0]
    d = data[4:4 + size]
    pos, phone, recs = 0, 0, []
    while pos < len(d):
        cnt = struct.unpack_from('<i', d, pos)[0]
        pos += 4
        for _ in range(cnt):
            e = d.index(b'\0', pos); ctx = list(d[pos:e]); pos = e + 1
            flags = d[pos]; pos += 1
            opt = {}
            for bit in (4, 8):
                if flags & bit:
                    c = d[pos]; pos += 1
                    opt[bit] = list(struct.unpack_from('<%dh' % c, d, pos)); pos += 2 * c
            n = struct.unpack_from('<h', d, pos)[0]; pos += 2
            units = list(struct.unpack_from('<%dh' % n, d, pos)); pos += 2 * n
            e = d.index(b'\0', pos); tail = list(d[pos:e]); pos = e + 1
            recs.append(dict(phone=phone, ctx=ctx, flags=flags, opt=opt, units=units, tail=tail))
        phone += 1
    return recs


def write_wav(path: str, x: np.ndarray, rate: int = 22050, normalize: Optional[float] = 0.9):
    x = np.asarray(x, np.float64)
    if normalize:
        peak = np.max(np.abs(x)) or 1.0
        x = x * (normalize * 32767.0 / peak)
    x = np.clip(np.round(x), -32768, 32767).astype('<i2')
    with wave.open(path, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(x.tobytes())


# --------------------------------------------------------------------------------------------
# summaries / parameter tracks
# --------------------------------------------------------------------------------------------
def summary(inv: Inventory) -> dict:
    us = [u for u in inv.units if u is not None]
    nf = np.array([u.n_frames for u in us])
    allp = np.concatenate([u.period for u in us])
    voiced = allp > 0
    n_b = len(inv.exc_cb_b)
    seta = sum(1 for u in us for f in range(u.n_frames) if u.exc_set(f, n_b) == 'A')
    return {
        'sample_rate': inv.sample_rate, 'lpc_order': inv.lpc_order,
        'fft_size': inv.fft_size, 'fft_log2': inv.fft_log2,
        'lsf_codebooks': [[cb.n, cb.dim] for cb in inv.lsf_cb],
        'exc_codebooks_a': [[cb.n, cb.dim] for cb in inv.exc_cb_a],
        'exc_codebooks_b': [[cb.n, cb.dim] for cb in inv.exc_cb_b],
        'n_units': inv.n_units,
        'empty_units': [i for i, u in enumerate(inv.units) if u is None],
        'frames': {'total': int(nf.sum()), 'min': int(nf.min()), 'max': int(nf.max()), 'mean': float(nf.mean())},
        'voiced_frames': int(voiced.sum()), 'unvoiced_frames': int((~voiced).sum()),
        'set_a_frames': seta, 'set_b_frames': int(voiced.sum()) - seta,
        'voiced_period_range': [int(allp[voiced].min()), int(allp[voiced].max())],
        'unvoiced_len_range': [int(-allp[~voiced].max()), int(-allp[~voiced].min())],
        'total_seconds': float(np.abs(allp).sum() / inv.sample_rate),
    }


def unit_track(inv: Inventory, u: Unit) -> dict:
    lsf = unit_lsf(inv, u)
    starts = np.concatenate([[0], np.cumsum(np.abs(u.period))])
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
# helpers for writers / voice creation
# --------------------------------------------------------------------------------------------
def quantize_lsf(inv: Inventory, lsf: np.ndarray) -> np.ndarray:
    """Nearest-neighbour split-VQ of an (lpc_order,) LSF vector (cycles/sample) -> uint8 indices."""
    lsf = np.asarray(lsf, np.float64)
    out, pos = [], 0
    for cb in inv.lsf_cb:
        seg = lsf[pos:pos + cb.dim]
        out.append(int(np.argmin(((cb.data - seg) ** 2).sum(1))))
        pos += cb.dim
    return np.array(out, np.uint8)


def encode_voiced_frame(inv: Inventory, target: np.ndarray, prev: Optional[np.ndarray]):
    """Greedy closed-loop encoder for one voiced frame's excitation spectrum.

    target: packed real spectrum (fft_size,) in the engine's layout (see halfcomplex_irfft),
            normalised so that gain=1 gives the desired pulse.
    prev:   the decoder's spectrum buffer after the previous voiced frame, or None to force set A.
    Returns (codes uint8, reconstructed_buffer, set_name).
    """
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


def make_unit(index: int, period: Sequence[int], lsf_idx, gain, exc) -> Unit:
    return Unit(index, np.asarray(period, np.int32), np.asarray(lsf_idx, np.uint8),
                np.asarray(gain, np.float32), [None if e is None else np.asarray(e, np.uint8) for e in exc])


# ---- prototype analysis-by-synthesis ENCODER (waveform + frame lengths -> Unit) -------------
def lpc_analysis(x: np.ndarray, order: int) -> np.ndarray:
    """Autocorrelation LPC with Hamming window, 1e-4 white-noise correction and a mild lag window."""
    x = np.asarray(x, np.float64)
    w = x * np.hamming(len(x))
    r = np.correlate(w, w, 'full')[len(w) - 1:len(w) + order]
    if r[0] <= 0:
        a = np.zeros(order + 1); a[0] = 1.0
        return a
    lag = np.exp(-0.5 * (2 * np.pi * 60.0 / 22050 * np.arange(order + 1)) ** 2)
    r = r * lag
    r[0] *= 1.0001
    a = np.zeros(order + 1); a[0] = 1.0
    err = r[0]
    for i in range(1, order + 1):
        k = -(r[i] + np.dot(a[1:i], r[i - 1:0:-1])) / err
        a[1:i] = a[1:i] + k * a[i - 1:0:-1]
        a[i] = k
        err *= (1 - k * k)
    return a


def lpc_to_lsf(a: np.ndarray) -> np.ndarray:
    """A(z) -> ascending LSFs in cycles/sample (inverse of lsf_to_lpc, even order)."""
    a = np.asarray(a, np.float64)
    p = len(a) - 1
    ar = np.concatenate([a, [0.0]])
    P = ar + ar[::-1]
    Q = ar - ar[::-1]
    P = np.polydiv(P, [1.0, 1.0])[0]
    Q = np.polydiv(Q, [1.0, -1.0])[0]
    ang = []
    for poly in (P, Q):
        rts = np.roots(poly)
        t = np.angle(rts)
        ang += sorted(t[t > 1e-9].tolist())
    lsf = np.sort(np.array(ang)) / (2 * np.pi)
    if len(lsf) != p:
        raise ValueError('LSF root finding failed (%d roots for order %d)' % (len(lsf), p))
    return lsf


def _period_to_src(seg: np.ndarray, n: int) -> np.ndarray:
    """Inverse of _wrap(): place one period circularly around t=0 in an n-point buffer."""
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
    """Encode waveform x (float, engine scale ~int16) whose frames are given by signed lengths
    `period` (>0 voiced pitch period starting at a pitch mark, <=0 unvoiced) into a Unit.

    LPC per frame (window ~2.5 periods centred on the frame) -> LSF -> split-VQ; residual through
    the *quantised* A(z); voiced periods -> 512-point packed spectrum -> closed-loop set A/B VQ;
    gain fitted by least squares after quantisation; unvoiced gain = residual RMS / noise RMS.
    """
    x = np.asarray(x, np.float64)
    per = np.asarray(period, np.int32)
    N, p = inv.fft_size, inv.lpc_order
    starts = np.concatenate([[0], np.cumsum(np.abs(per))])
    nf = len(per)
    lsf_idx = np.zeros((nf, len(inv.lsf_cb)), np.uint8)
    lpcq = np.zeros((nf, p + 1))
    for f in range(nf):
        L = abs(int(per[f]))
        c = (starts[f] + starts[f + 1]) / 2.0
        W = int(np.clip(2.5 * L, 320, 1024))
        a0, a1 = int(c - W / 2), int(c + W / 2)
        seg = np.zeros(W)
        lo, hi = max(a0, 0), min(a1, len(x))
        if hi > lo:
            seg[lo - a0:hi - a0] = x[lo:hi]
        a = lpc_analysis(seg, p)
        try:
            lsf = lpc_to_lsf(a)
        except ValueError:
            lsf = np.linspace(0.02, 0.48, p)
        lsf_idx[f] = quantize_lsf(inv, lsf)
        q = np.concatenate([inv.lsf_cb[k].data[lsf_idx[f, k]] for k in range(len(inv.lsf_cb))])
        lpcq[f] = lsf_to_lpc(q)
    # residual e = A_q(z) x  (per-frame filters, true signal history)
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
            tgt = _packed(X, N)
            en = float(np.sum(np.abs(X[1:N // 2]) ** 2))
            g = np.sqrt(en / spec_energy) if en > 0 else 1.0
            use_prev = prev if (f > 0 and per[f - 1] >= 0) else None
            codes, buf, _ = encode_voiced_frame(inv, tgt / g, use_prev)
            y1 = _wrap(halfcomplex_irfft(buf), L)
            den = float(np.dot(y1, y1))
            gfit = float(np.dot(seg, y1) / den) if den > 0 else g
            gains[f] = max(gfit, 1e-3)
            exc.append(codes)
            prev = buf
        else:
            gains[f] = max(float(np.sqrt(np.mean(seg ** 2))) / noise_rms, 1e-3) if L else 1e-3
            exc.append(None)
            if per[f] < 0:     # period 0 keeps the decoder on set B (see validate())
                prev = None
    return Unit(index, per.copy(), lsf_idx, gains, exc)


def to_npz(inv: Inventory, path: str):
    """Editable numpy archive of the whole Inventory (from_npz() rebuilds it byte-identically)."""
    nf = np.array([-1 if u is None else u.n_frames for u in inv.units], np.int32)
    us = [u for u in inv.units if u is not None]
    codes = [e for u in us for e in u.exc if e is not None]
    extra = [u.extra for u in us]
    arrs = dict(
        header=np.array([inv.sample_rate, inv.lpc_order, inv.fft_size, inv.fft_log2], np.int32),
        n_cb=np.array([len(inv.lsf_cb), len(inv.exc_cb_a), len(inv.exc_cb_b)], np.int32),
        unit_nframes=nf,
        period=np.concatenate([u.period for u in us]).astype(np.int32),
        lsf_idx=np.concatenate([u.lsf_idx for u in us]).astype(np.uint8),
        gain=np.concatenate([u.gain for u in us]).astype(np.float32),
        exc_codes=np.concatenate(codes).astype(np.uint8) if codes else np.zeros(0, np.uint8),
        extra=np.frombuffer(b''.join(extra), np.uint8),
        extra_len=np.array([len(x) for x in extra], np.int32),
    )
    for nm, lst in (('lsf', inv.lsf_cb), ('exca', inv.exc_cb_a), ('excb', inv.exc_cb_b)):
        for k, cb in enumerate(lst):
            arrs['cb_%s_%02d' % (nm, k)] = cb.data.astype(np.float32)
    np.savez(path, **arrs)


def from_npz(path: str) -> Inventory:
    z = np.load(path)
    rate, order, nfft, lg = (int(x) for x in z['header'])
    n_l, n_a, n_b = (int(x) for x in z['n_cb'])
    inv = Inventory(rate, order, nfft, lg,
                    [Codebook(z['cb_lsf_%02d' % k]) for k in range(n_l)],
                    [Codebook(z['cb_exca_%02d' % k]) for k in range(n_a)],
                    [Codebook(z['cb_excb_%02d' % k]) for k in range(n_b)], [])
    fp = cp = xp = j = 0
    per_all, lsf_all, g_all, codes, extra, elen = (z['period'], z['lsf_idx'], z['gain'], z['exc_codes'],
                                                   z['extra'].tobytes(), z['extra_len'])
    for i, nf in enumerate(z['unit_nframes']):
        if nf < 0:
            inv.units.append(None)
            continue
        per = per_all[fp:fp + nf]
        u = Unit(i, per.copy(), lsf_all[fp:fp + nf].copy(), g_all[fp:fp + nf].copy(), [], b'')
        for f in range(nf):
            if per[f] > 0:
                k = n_a if u.exc_set(f, n_b) == 'A' else n_b
                u.exc.append(codes[cp:cp + k].copy())
                cp += k
            else:
                u.exc.append(None)
        u.extra = extra[xp:xp + int(elen[j])]
        xp += int(elen[j])
        j += 1
        fp += nf
        inv.units.append(u)
    return inv


def kmeans(X: np.ndarray, k: int, iters: int = 25, seed: int = 0) -> np.ndarray:
    """Plain k-means (k-means++ seeding, chunked distances, empty-cluster re-seeding) -> float32 (k, dim)."""
    X = np.asarray(X, np.float64)
    rng = np.random.default_rng(seed)
    if len(X) < k:
        X = np.concatenate([X, X[rng.integers(0, len(X), k - len(X))] + 1e-6 * rng.standard_normal((k - len(X), X.shape[1]))])
    C = [X[rng.integers(len(X))]]
    d2 = ((X - C[0]) ** 2).sum(1)
    for _ in range(1, k):
        C.append(X[rng.choice(len(X), p=d2 / d2.sum()) if d2.sum() > 0 else rng.integers(len(X))])
        d2 = np.minimum(d2, ((X - C[-1]) ** 2).sum(1))
    C = np.array(C)

    def assign(C):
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
        lab, dist = assign(C)
        cnt = np.bincount(lab, minlength=k)
        newC = np.zeros_like(C)
        np.add.at(newC, lab, X)
        nz = cnt > 0
        newC[nz] /= cnt[nz][:, None]
        far = np.argsort(-dist)
        newC[~nz] = X[far[:int((~nz).sum())]]
        if np.allclose(newC, C):
            C = newC
            break
        C = newC
    return C.astype(np.float32)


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
    """Excitation codebooks from packed, gain-normalised period spectra (rows of length fft_size):
    spec_a = spectra of frames that start a voiced run, spec_b_delta = S_f - S_(f-1) for the others
    (open-loop; re-encode afterwards with encode_voiced_frame for closed-loop codes)."""
    A = [Codebook(kmeans(v, n, **kw)) for v in _split_vectors(np.asarray(spec_a), dims_a, fft_size)]
    B = [Codebook(kmeans(v, n, **kw)) for v in _split_vectors(np.asarray(spec_b_delta), dims_b, fft_size)]
    return A, B


def validate(inv: Inventory) -> List[str]:
    """Check the constraints the engine relies on (it performs almost no checking itself)."""
    errs = []
    if inv.fft_size > 512:
        errs.append('fft_size %d > 512: unit decoder refuses (0x63671a13)' % inv.fft_size)
    if 1 << inv.fft_log2 != inv.fft_size:
        errs.append('fft_log2 does not match fft_size')
    if sum(cb.dim for cb in inv.lsf_cb) != inv.lpc_order:
        errs.append('LSF codebook dims must sum to lpc_order (decoder copies them into one vector)')
    if sum(cb.dim for cb in inv.lsf_cb) > 30:
        errs.append('LSF vector > 30 floats overflows the decoder stack buffer at [ebp-0x98]')
    for nm, cbs in (('A', inv.exc_cb_a), ('B', inv.exc_cb_b)):
        if cbs and sum(cb.dim // 2 for cb in cbs) > inv.fft_size // 2 - 1:
            errs.append('excitation set %s covers more than bins 1..N/2-1 (real/imag halves would collide)' % nm)
        for cb in cbs:
            if cb.dim % 2:
                errs.append('excitation codebook dim %d is odd (decoder uses dim/2 for both halves)' % cb.dim)
    for cb in inv.lsf_cb + inv.exc_cb_a + inv.exc_cb_b:
        if cb.n > 256:
            errs.append('codebook with %d entries cannot be indexed by one byte' % cb.n)
    if inv.units and inv.units[0] is not None:
        errs.append('unit 0 should be empty (index 0 is never a valid senone)')
    for u in inv.units:
        if u is None:
            continue
        if u.n_frames < 1:
            errs.append('unit %d has no frames' % u.index)
        for k, cb in enumerate(inv.lsf_cb):
            if u.lsf_idx[:, k].max(initial=0) >= cb.n:
                errs.append('unit %d LSF index out of range for codebook %d' % (u.index, k))
        for f in range(u.n_frames):
            v = int(u.period[f])
            if v == 0:
                errs.append('unit %d frame %d has period 0 (zero-length frame; next voiced frame would use '
                            'set B on a stale/uninitialised spectrum)' % (u.index, f))
            if v < 0 and -v >= inv.sample_rate:
                errs.append('unit %d frame %d unvoiced length >= noise table size' % (u.index, f))
            if v > 0:
                s = u.exc_set(f, len(inv.exc_cb_b))
                cbs = inv.exc_cb_a if s == 'A' else inv.exc_cb_b
                e = u.exc[f]
                if e is None or len(e) != len(cbs):
                    errs.append('unit %d frame %d needs %d set-%s codes' % (u.index, f, len(cbs), s))
                elif any(int(e[k]) >= cbs[k].n for k in range(len(cbs))):
                    errs.append('unit %d frame %d excitation index out of range' % (u.index, f))
    return errs


# --------------------------------------------------------------------------------------------
# oracle comparison (output of oracle/inv_oracle.exe, which runs the original DLL)
# --------------------------------------------------------------------------------------------
def read_oracle(path: str):
    with open(path, 'rb') as f:
        d = f.read()
    assert d[:4] == b'INVO'
    rate, order, nunits = struct.unpack_from('<3i', d, 8)
    off = 20
    noise = np.frombuffer(d, np.int8, rate, off).copy()
    off += rate
    cnt = struct.unpack_from('<i', d, off)[0]
    off += 4
    recs = {}
    for _ in range(cnt):
        u, nf, tot, od = struct.unpack_from('<4i', d, off)
        off += 16
        per = np.frombuffer(d, '<f4', nf, off); off += 4 * nf
        coef = np.frombuffer(d, '<f4', nf * (od + 1), off).reshape(nf, od + 1); off += 4 * nf * (od + 1)
        gain = np.frombuffer(d, '<f4', nf, off); off += 4 * nf
        exc = np.frombuffer(d, '<f4', tot, off); off += 4 * tot
        recs[u] = dict(period=per, coef=coef, gain=gain, exc=exc)
    return dict(rate=rate, order=order, n_units=nunits, noise=noise, units=recs)


def compare_oracle(inv: Inventory, oracle: dict, units: Optional[Sequence[int]] = None, log=print):
    """Compare our decoder with the engine's decoded units.  Returns dict of worst errors."""
    noise = noise_table(inv.sample_rate)
    res = {'noise_mismatch': int(np.sum(noise != oracle['noise']))}
    worst = dict(period=0.0, gain=0.0, lpc=0.0, exc=0.0)
    ids = units if units is not None else sorted(oracle['units'])
    for i in ids:
        o = oracle['units'][i]
        u = inv.unit(i)
        worst['period'] = max(worst['period'], float(np.max(np.abs(o['period'] - u.period))))
        worst['gain'] = max(worst['gain'], float(np.max(np.abs(o['gain'] - u.gain))))
        lpc = unit_lpc(inv, u)
        worst['lpc'] = max(worst['lpc'], float(np.max(np.abs(o['coef'][:, 1:] - lpc[:, 1:]))))
        exc, _, _ = unit_excitation(inv, u, oracle['noise'], 0)
        scale = max(1e-9, float(np.max(np.abs(o['exc']))))
        worst['exc'] = max(worst['exc'], float(np.max(np.abs(o['exc'] - exc))) / scale)
    res.update({'max_abs_period_err': worst['period'], 'max_abs_gain_err': worst['gain'],
                'max_abs_lpc_err': worst['lpc'], 'max_rel_exc_err': worst['exc'], 'units': len(ids)})
    return res


# --------------------------------------------------------------------------------------------
# self-test & CLI
# --------------------------------------------------------------------------------------------
def _voice_paths(root: str, v: str):
    return (os.path.join(root, 'streams', v + '.vce', 'Inventory.bin'),
            os.path.join(root, 'extracted', {'sam': 'vSamVoiceInstaller', 'female': 'vMaryVoiceInstaller',
                                             'male': 'vMikeVoiceInstaller'}[v], v + '.vce'),
            os.path.join(root, 'streams', v + '.vce', 'Senone.bin'),
            os.path.join(root, 'research_out', 'ms_inventory', 'oracle', v + '.oracle.bin'))


def selftest(root: str = DEFAULT_ROOT, oracle_units: int = 0, engine: bool = False) -> bool:
    import hashlib
    ok_all = True

    def check(cond, msg):
        nonlocal ok_all
        print(('PASS ' if cond else 'FAIL ') + msg)
        ok_all &= bool(cond)

    # period codec unit test
    vals = list(range(-1000, 1001))
    enc = b''.join(encode_period(v) for v in vals)
    dec, p = decode_period(enc, 0, len(vals))
    check(dec == vals and p == len(enc), 'period escape codec round-trips -1000..1000')

    for v in VOICES:
        stream, vce, senone, orc = _voice_paths(root, v)
        if not os.path.exists(stream) and not os.path.exists(vce):
            print('SKIP %s (no data)' % v)
            continue
        raw = load_bytes(stream if os.path.exists(stream) else vce)
        if os.path.exists(vce):
            check(load_bytes(vce) == raw, '%s: Inventory read from .vce compound file == dumped stream' % v)
        inv = parse(raw)
        out = serialize(inv)
        check(out == raw, '%s: serialize(parse(x)) is byte-identical (%d bytes, sha1 %s)'
              % (v, len(raw), hashlib.sha1(raw).hexdigest()[:12]))
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            fn = os.path.join(td, v + '.npz')
            to_npz(inv, fn)
            check(serialize(from_npz(fn)) == raw, '%s: editable npz dump -> rebuild is byte-identical' % v)
        check(not validate(inv), '%s: validate() reports no constraint violations' % v)
        s = summary(inv)
        check(sum(cb.dim for cb in inv.lsf_cb) == inv.lpc_order, '%s: LSF split dims %s sum to order %d'
              % (v, [cb.dim for cb in inv.lsf_cb], inv.lpc_order))
        check(sum(cb.dim // 2 for cb in inv.exc_cb_a) == inv.fft_size // 2 - 1 and
              sum(cb.dim // 2 for cb in inv.exc_cb_b) == inv.fft_size // 2 - 1,
              '%s: excitation half-dims cover bins 1..%d (A %s, B %s)'
              % (v, inv.fft_size // 2 - 1, [c.dim for c in inv.exc_cb_a], [c.dim for c in inv.exc_cb_b]))
        check(1 << inv.fft_log2 == inv.fft_size, '%s: fft_size == 2**fft_log2' % v)
        print('     %s: %d units, %d frames (%d voiced: %d set A / %d set B), %.1f s of speech'
              % (v, s['n_units'], s['frames']['total'], s['voiced_frames'], s['set_a_frames'],
                 s['set_b_frames'], s['total_seconds']))
        if os.path.exists(senone):
            with open(senone, 'rb') as f:
                sd = f.read()
            nsen = struct.unpack_from('<i', sd, 0)[0]
            dur = np.array([struct.unpack_from('<f', sd, 4 + 28 * i + 12)[0] for i in range(nsen)])
            udur = np.array([inv.unit(i + 1).n_samples * 1000.0 / inv.sample_rate for i in range(nsen)])
            c = np.corrcoef(dur, udur)[0, 1]
            check(nsen <= inv.n_units and c > 0.9,
                  '%s: Senone record k <-> unit k+1 (n_senone=%d, n_units=%d, corr(mean dur ms, unit dur)=%.3f)'
                  % (v, nsen, inv.n_units, c))
        if os.path.exists(orc):
            o = read_oracle(orc)
            ids = sorted(o['units'])
            if oracle_units:
                step = max(1, len(ids) // oracle_units)
                ids = ids[::step]
            r = compare_oracle(inv, o, ids)
            check(r['noise_mismatch'] == 0, '%s: noise table == engine (MSVC rand seed 1 Box-Muller), %d mismatches'
                  % (v, r['noise_mismatch']))
            check(r['max_abs_period_err'] == 0 and r['max_abs_gain_err'] == 0,
                  '%s: periods & gains identical to engine decode (%d units)' % (v, r['units']))
            check(r['max_abs_lpc_err'] < 2e-3, '%s: LPC from LSF matches engine, max |err| %.2e'
                  % (v, r['max_abs_lpc_err']))
            check(r['max_rel_exc_err'] < 1e-4, '%s: excitation matches engine, max rel err %.2e'
                  % (v, r['max_rel_exc_err']))
        else:
            print('     (no oracle dump %s; run oracle/inv_oracle.exe to enable engine comparison)' % orc)
        # writer / encoder prototype: re-encode a few units from their own resynthesis
        ids = [1, 3, 100, 600, 1600, 2500]
        noise = noise_table(inv.sample_rate)
        snrs = []
        inv2 = parse(raw)
        for i in ids:
            u = inv.unit(i)
            y, _ = synth_unit(inv, u, noise, 0)
            u2 = analyze_unit(inv, y, u.period, i)
            y2, _ = synth_unit(inv, u2, noise, 0)
            snrs.append(10 * np.log10(np.sum(y ** 2) / max(np.sum((y - y2) ** 2), 1e-9)))
            inv2.units[i] = u2
        b2 = serialize(inv2)
        errs = validate(inv2)
        check(not errs and serialize(parse(b2)) == b2 and np.median(snrs) > 3.0,
              '%s: encoder prototype -> validate OK, re-parse identical, median resynthesis SNR %.1f dB (%s)'
              % (v, float(np.median(snrs)), ' '.join('%.1f' % s for s in snrs)))
        if engine:
            exe = os.path.join(HERE, 'oracle', 'inv_oracle.exe')
            dll = r'C:\Program Files (x86)\Common Files\microsoft shared\SpeechEngines\TTS\msttssyn.dll'
            od = os.path.join(root, 'research_out', 'ms_inventory', 'encoder_test')
            os.makedirs(od, exist_ok=True)
            fin = os.path.join(od, v + '_selftest_Inventory.bin')
            fout = os.path.join(od, v + '_selftest.oracle.bin')
            with open(fin, 'wb') as f:
                f.write(b2)
            import subprocess
            r = subprocess.run([exe, dll, fin, fout, str(min(ids)), str(max(ids)), '0', ','.join(map(str, ids))],
                               capture_output=True, text=True)
            if r.returncode == 0:
                res = compare_oracle(inv2, read_oracle(fout), ids)
                check(res['max_abs_period_err'] == 0 and res['max_abs_gain_err'] == 0 and
                      res['max_abs_lpc_err'] < 2e-3 and res['max_rel_exc_err'] < 1e-4,
                      '%s: ENGINE decodes our written units identically (lpc %.1e, exc %.1e)'
                      % (v, res['max_abs_lpc_err'], res['max_rel_exc_err']))
            else:
                check(False, '%s: engine oracle run failed: %s' % (v, r.stderr.strip()))
    print('SELFTEST', 'PASSED' if ok_all else 'FAILED')
    return ok_all


def _units_arg(inv, spec: str):
    if spec == 'all':
        return [i for i, u in enumerate(inv.units) if u is not None]
    out = []
    for part in spec.split(','):
        if '-' in part:
            a, b = part.split('-')
            out += list(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return out


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description='MS TTS .vce Inventory tool')
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('info'); p.add_argument('src')
    p = sub.add_parser('json', help='summary + optional per-unit tracks to JSON'); p.add_argument('src'); p.add_argument('out')
    p.add_argument('--units', default='', help='e.g. 1-20,500 or all')
    p = sub.add_parser('tracks', help='one JSON parameter track per unit'); p.add_argument('src'); p.add_argument('outdir')
    p.add_argument('units')
    p = sub.add_parser('wav', help='resynthesize units to WAV'); p.add_argument('src'); p.add_argument('outdir')
    p.add_argument('units'); p.add_argument('--concat', action='store_true', help='also write all units in one file')
    p.add_argument('--whisper', action='store_true'); p.add_argument('--prefix', default='')
    p.add_argument('--raw', action='store_true', help='write engine scale (no normalisation)')
    p.add_argument('--senone', default='', help='Senone stream (.bin) or .vce for phone labels in file names')
    p = sub.add_parser('phrase', help='concatenate units into one WAV'); p.add_argument('src'); p.add_argument('out')
    p.add_argument('units'); p.add_argument('--raw', action='store_true')
    p = sub.add_parser('say', help='crude context-free phone concatenation (median-duration unit per phone)')
    p.add_argument('vce', help='.vce compound file'); p.add_argument('out'); p.add_argument('phones', help='e.g. "HH AH0 L OW1"')
    p = sub.add_parser('alt', help='list AltUnits records of a .vce and render each as WAV')
    p.add_argument('vce'); p.add_argument('outdir'); p.add_argument('--fix-cd', action='store_true',
                                                                    help='repair 0xCDxx-corrupted unit ids')
    p = sub.add_parser('roundtrip'); p.add_argument('src', nargs='+')
    p = sub.add_parser('dump', help='editable .npz of header, codebooks and all unit parameters')
    p.add_argument('src'); p.add_argument('out')
    p = sub.add_parser('build', help='rebuild an Inventory stream (.bin) from a .npz dump')
    p.add_argument('npz'); p.add_argument('out')
    p = sub.add_parser('oracle', help='compare with an inv_oracle.exe dump'); p.add_argument('src'); p.add_argument('dump')
    p = sub.add_parser('selftest'); p.add_argument('--root', default=DEFAULT_ROOT)
    p.add_argument('--oracle-units', type=int, default=0, help='subsample oracle comparison (0 = all units)')
    p.add_argument('--engine', action='store_true',
                   help='also run oracle/inv_oracle.exe (original DLL) on an Inventory written by us')
    a = ap.parse_args(argv)

    if a.cmd == 'selftest':
        return 0 if selftest(a.root, a.oracle_units, a.engine) else 1
    if a.cmd == 'roundtrip':
        bad = 0
        for s in a.src:
            raw = load_bytes(s)
            ok = serialize(parse(raw)) == raw
            bad += not ok
            print('%s %s' % ('OK  ' if ok else 'DIFF', s))
        return 1 if bad else 0
    if a.cmd == 'build':
        inv = from_npz(a.npz)
        errs = validate(inv)
        for e in errs[:20]:
            print('WARNING', e)
        b = serialize(inv)
        with open(a.out, 'wb') as f:
            f.write(b)
        print('wrote %s (%d bytes, %d units)' % (a.out, len(b), inv.n_units))
        return 0
    if a.cmd == 'dump':
        to_npz(parse(a.src), a.out)
        print('wrote', a.out)
        return 0
    inv = parse(a.vce if a.cmd in ('alt', 'say') else a.src)
    if a.cmd == 'say':
        lab = senone_labels(read_vce_stream(a.vce, 'Senone'))
        ids = []
        for ph in a.phones.split():
            if ph in ('SIL', '_', '|'):
                ids.append(-1)
                continue
            cand = [k + 1 for k, r in enumerate(lab) if r[0] == ph]
            if not cand:
                raise SystemExit('unknown phone %s' % ph)
            med = np.median([lab[k - 1][2] for k in cand])
            ids.append(min(cand, key=lambda k: abs(lab[k - 1][2] - med)))
        noise = noise_table(inv.sample_rate)
        parts, npos, mem = [], 0, None
        for i in ids:
            if i < 0:
                parts.append(np.zeros(inv.sample_rate // 8)); mem = None
                continue
            y, npos, mem = synth_unit(inv, inv.unit(i), noise, npos, False, mem, True)
            parts.append(y)
        write_wav(a.out, np.concatenate(parts), inv.sample_rate)
        print('wrote %s from units %s' % (a.out, ids))
        return 0
    if a.cmd == 'info':
        print(json.dumps(summary(inv), indent=1))
    elif a.cmd == 'json':
        d = summary(inv)
        if a.units:
            d['units'] = [unit_track(inv, inv.unit(i)) for i in _units_arg(inv, a.units)]
        with open(a.out, 'w') as f:
            json.dump(d, f, indent=1 if not a.units else None)
        print('wrote', a.out)
    elif a.cmd == 'tracks':
        os.makedirs(a.outdir, exist_ok=True)
        for i in _units_arg(inv, a.units):
            with open(os.path.join(a.outdir, 'unit%04d.json' % i), 'w') as f:
                json.dump(unit_track(inv, inv.unit(i)), f)
        print('wrote tracks to', a.outdir)
    elif a.cmd == 'wav':
        os.makedirs(a.outdir, exist_ok=True)
        labels = None
        sen = a.senone
        if not sen:
            cand = os.path.join(os.path.dirname(os.path.abspath(a.src)), 'Senone.bin')
            if os.path.exists(cand):
                sen = cand
            elif open(a.src, 'rb').read(8) == OLE_MAGIC:
                sen = a.src
        if sen:
            raw = read_vce_stream(sen, 'Senone') if open(sen, 'rb').read(8) == OLE_MAGIC else open(sen, 'rb').read()
            labels = senone_labels(raw)
        noise = noise_table(inv.sample_rate)
        allx, npos = [], 0
        for i in _units_arg(inv, a.units):
            y, npos = synth_unit(inv, inv.unit(i), noise, npos, a.whisper)
            lab = ''
            if labels and 1 <= i <= len(labels):
                lab = '_%s_%d' % (labels[i - 1][0], labels[i - 1][1])
            fn = os.path.join(a.outdir, '%sunit%04d%s.wav' % (a.prefix, i, lab))
            write_wav(fn, y, inv.sample_rate, None if a.raw else 0.9)
            allx.append(y)
            allx.append(np.zeros(inv.sample_rate // 10))
            print('wrote %s (%d frames, %.0f ms, peak %.0f)' % (fn, inv.unit(i).n_frames,
                                                                  1000 * len(y) / inv.sample_rate, np.abs(y).max()))
        if a.concat and allx:
            fn = os.path.join(a.outdir, '%sunits_concat.wav' % a.prefix)
            write_wav(fn, np.concatenate(allx), inv.sample_rate, None if a.raw else 0.9)
            print('wrote', fn)
    elif a.cmd == 'phrase':
        y = synth_units(inv, _units_arg(inv, a.units))
        write_wav(a.out, y, inv.sample_rate, None if a.raw else 0.9)
        print('wrote %s (%.2f s)' % (a.out, len(y) / inv.sample_rate))
    elif a.cmd == 'alt':
        os.makedirs(a.outdir, exist_ok=True)
        recs = parse_altunits(read_vce_stream(a.vce, 'AltUnits'))
        for j, r in enumerate(recs):
            ids = []
            for x in r['units']:
                if a.fix_cd and ((x & 0xFFFF) & 0xFF00) == 0xCD00:
                    x = 0x0D00 | (x & 0xFF)
                if 1 <= x <= inv.n_units and inv.units[x] is not None:
                    ids.append(x)
            print('record %d phone %d ctx %s flags %d units %s' % (j, r['phone'], r['ctx'], r['flags'], r['units']))
            if ids:
                fn = os.path.join(a.outdir, 'altunits_rec%d.wav' % j)
                write_wav(fn, synth_units(inv, ids), inv.sample_rate)
                print('  wrote %s from %d units' % (fn, len(ids)))
    elif a.cmd == 'oracle':
        r = compare_oracle(inv, read_oracle(a.dump))
        print(json.dumps(r, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
