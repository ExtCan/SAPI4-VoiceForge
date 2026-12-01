"""synth.py - numpy re-implementation of the msttssyn.dll (Microsoft Speech Build 4.0.4.2512,
SAPI4 "Sam/Mary/Mike") waveform-generation back-end.

Every routine below mirrors one routine of the original engine (image base 0x63670000);
the VA of the original is given in each docstring.  The model is:

    pitch-synchronous LPC (order 20) synthesis:
      * per source pitch period: 20 LSFs (6-way split VQ) -> direct-form LPC A(z)
      * voiced excitation: 512-point half-complex spectrum (bins 1..255) coded with an 11-way
        split VQ (first voiced period) or a 13-way split VQ *delta* (following voiced periods),
        inverse real FFT, x gain, time-folded into one pitch period (pulse at period start,
        negative-time part wrapped to the period end)
      * unvoiced excitation: 1-second table of int8 Gaussian noise (std 50) x gain x 0.02
      * prosody: new pitch periods are laid out on the output time axis (F0 contour, duration
        ratio); each new period re-uses ("maps") a source period: period repetition / deletion
        (TD-PSOLA style, no overlap) and length change by raised-cosine cross-fade
      * all-pole filter 1/A(z) of the mapped source period, memory carried across periods/units
      * optional CFG post-processing (FIR / IIR / Schroeder all-pass "reverb"), clip to int16.

Pure numpy + stdlib.  `py -I synth.py --help` for the CLI.
"""
import argparse
import math
import os
import struct
import sys
import wave
from array import array

import numpy as np

np.seterr(over='ignore', invalid='ignore')   # x87-like inf/nan propagation in edge cases

if os.path.dirname(os.path.abspath(__file__)) not in sys.path:   # `py -I` does not add the script dir
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import srfft  # noqa: E402

F32 = np.float32
EXACT_FFT = True              # False: numpy irfft (~1e-7 relative difference, faster)
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_STREAMS = r'G:\MS Agent Beginner Pack V2\Voices\Decompiled\streams'
DEFAULT_OUT = r'G:\MS Agent Beginner Pack V2\Voices\Decompiled\research_out\ms_dsp'
VOICES = {'sam': 'sam.vce', 'mary': 'female.vce', 'female': 'female.vce', 'mike': 'male.vce', 'male': 'male.vce'}

NOISE_GAIN = float(np.float32(0.02))      # .rdata 0x6369e2a0 (float 0.02) used at 0x63671db4
FADE_LEN = 512                            # Inventory header word 6 (inv+0x2c)


def f32(x):
    """round a python/numpy double to IEEE single (emulates an x87 `fstp dword`)."""
    return float(np.float32(x))


def ftol(x):
    """MSVCRT _ftol: truncation toward zero; NaN/inf/out-of-range give the x87 "integer
    indefinite" 0x80000000 (= -2147483648)."""
    if not math.isfinite(x) or not (-2147483648.0 <= x < 2147483648.0):
        return -2147483648
    return int(math.trunc(x))


def i32(v):
    """wrap a python int to signed 32-bit (x86 integer arithmetic)."""
    return ((v + 0x80000000) & 0xffffffff) - 0x80000000


def _fdiv(a, b):
    """x87 division with IEEE semantics (inf / nan instead of ZeroDivisionError)."""
    if b == 0.0:
        if a == 0.0 or a != a:
            return float('nan')
        return math.copysign(float('inf'), a) * math.copysign(1.0, b)
    return a / b


# ----------------------------------------------------------------------------------------------
# MSVCRT rand() and the noise table (0x63675c95 / 0x63675d45)
# ----------------------------------------------------------------------------------------------
class MsvcrtRand:
    """MSVCRT rand(): holdrand = holdrand*214013 + 2531011; return (holdrand>>16) & 0x7fff.
    The per-thread seed starts at 1 (msttssyn never calls srand)."""

    def __init__(self, seed=1):
        self.s = seed & 0xffffffff

    def rand(self):
        self.s = (self.s * 214013 + 2531011) & 0xffffffff
        return (self.s >> 16) & 0x7fff


def noise_table(n=22050, seed=1):
    """0x63675d45: n signed bytes of round(50 * N(0,1)); the Gaussian comes from the
    Box-Muller generator at 0x63675c95 (two rand() per pair, cos value first, sin value cached):
        u1 = rand()*(1/32768) ; u2 = rand()*(1/32768)
        r  = sqrt(-2*log(1-u1)) ; out = r*cos(2*pi*u2), next call returns r*sin(2*pi*u2)
    The value is multiplied by 50.0, rounded half away from zero (x +/- 0.5 then _ftol) and the
    low byte is stored (values beyond +-127 wrap, exactly as the original `mov [esi+edi], al`)."""
    r = MsvcrtRand(seed)
    out = np.zeros(n, np.int8)
    have = False
    spare = 0.0
    for i in range(n):
        if have:
            g = spare
            have = False
        else:
            u1 = r.rand() * 3.0517578125e-05
            u2 = r.rand() * 3.0517578125e-05
            rad = math.sqrt(math.log(1.0 - u1) * -2.0)
            th = u2 * 6.283185307179586
            g = f32(rad * math.cos(th))          # stored as float [esi]
            spare = f32(rad * math.sin(th))      # stored as float [eax]
            have = True
        v = g * 50.0
        v = v + 0.5 if v > 0.0 else v - 0.5
        out[i] = np.int8(((ftol(v) + 128) & 0xff) - 128)
    return out


# ----------------------------------------------------------------------------------------------
# Inventory stream reader (minimal; layout from the parser at 0x63672010 / 0x636720f4)
# ----------------------------------------------------------------------------------------------
class Inventory:
    """Inventory stream of a .vce file.

    header (7 x int32): sample_rate(22050), lpc_order(20), nA(6), nB(11), nC(13),
                        fft_size(512), log2_fft(9)
    then nA+nB+nC codebooks {int32 n, int32 dim, float32 data[n*dim]}: LSF, set A (absolute
    excitation spectrum), set B (differential excitation spectrum)
    then int32 n_units, int32 size, and `size` bytes: (n_units+1) int32 offsets (relative to the
    end of the offset table) followed by the unit records.
    """

    def __init__(self, data, noise_seed=1):
        if isinstance(data, (str, os.PathLike)):
            data = open(data, 'rb').read()
        self.raw = data
        (self.sr, self.order, nA, nB, nC, self.nfft, self.log2nfft) = struct.unpack_from('<7i', data, 0)
        p = 28
        # terminology aligned with notes/ms-inventory.md: LSF codebooks, excitation set A
        # (absolute, 11 books) and set B (differential, 13 books)
        self.cb_lsf, self.cb_abs, self.cb_delta = [], [], []
        for grp, cnt in ((self.cb_lsf, nA), (self.cb_abs, nB), (self.cb_delta, nC)):
            for _ in range(cnt):
                n, dim = struct.unpack_from('<2i', data, p)
                p += 8
                grp.append(np.frombuffer(data, '<f4', n * dim, p).reshape(n, dim).copy())
                p += 4 * n * dim
        self.n_units, size = struct.unpack_from('<2i', data, p)
        p += 8
        self.blob_off = p
        offs = np.frombuffer(data, '<i4', self.n_units + 1, p).astype(np.int64)
        self.unit_base = p + 4 * (self.n_units + 1)
        self.offsets = offs + self.unit_base
        self.blob_end = p + size
        # tables built by the loader
        self.noise = noise_table(self.sr, noise_seed)                        # inv+0x3c
        k = np.arange(self.nfft)
        self.fade = np.array([f32((math.cos(math.pi / self.nfft * i) - -1.0) * 0.5) for i in k], F32)  # inv+0x38 (0x63685172)

    def unit_bytes(self, u):
        """raw record of unit u (offsets[u] .. offsets[u+1]; unit 0 is empty = silence)."""
        return self.raw[int(self.offsets[u]):int(self.offsets[u + 1])]


# ----------------------------------------------------------------------------------------------
# Primitive DSP routines
# ----------------------------------------------------------------------------------------------
def varint_decode(buf, pos, n, bias=0):
    """0x63675c05: n signed-byte values; 0x7f / 0x80 (=-128) are escapes meaning
    "+127 / -128 and add the next byte (which may itself be an escape)".  Non-escape byte d:
    value = bias + d if d > 0 else d - bias.  (The engine always uses bias 0.)
    Returns (float32 array, new position)."""
    out = np.zeros(n, F32)
    for i in range(n):
        d = buf[pos] - 256 if buf[pos] > 127 else buf[pos]
        if d == 127 or d == -128:
            v = (bias + 127.0) if d == 127 else (-128.0 - bias)
            esc = d
            while (buf[pos] - 256 if buf[pos] > 127 else buf[pos]) == esc:
                pos += 1
                nd = buf[pos] - 256 if buf[pos] > 127 else buf[pos]
                v = f32(v + nd)
            out[i] = v
        elif d > 0:
            out[i] = bias + d
        else:
            out[i] = d - bias
        pos += 1
    return out, pos


def lsf_to_lpc(lsf, order=None):
    """0x63678470: LSF (normalized frequency, cycles/sample, 0..0.5) -> A(z) = 1 + sum a_k z^-k.
    If the LSFs are not strictly increasing they are first sorted (0x63688708 / qsort).
    P(z) = (1 + z^-1) prod_i (1 - 2cos(2 pi lsf[2i])   z^-1 + z^-2)
    Q(z) = (1 - z^-1) prod_i (1 - 2cos(2 pi lsf[2i+1]) z^-1 + z^-2)
    A(z) = (P(z) + Q(z)) / 2, evaluated by pushing an impulse through the two FIR cascades
    (double precision), result stored as float32.  Returns order+1 coefficients, a[0] = 1."""
    lsf = np.asarray(lsf, np.float64)
    p = len(lsf) if order is None else order
    lsf = lsf[:p]
    if np.any(lsf[1:] <= lsf[:-1]):
        lsf = np.sort(lsf)
    half = p // 2
    A = [-2.0 * math.cos(lsf[2 * i] * 6.283185307179586) for i in range(half)]       # esp+0x210
    B = [-2.0 * math.cos(lsf[2 * i + 1] * 6.283185307179586) for i in range(half)]   # esp+0x170
    s1 = [0.0] * half; s2 = [0.0] * half; t1 = [0.0] * half; t2 = [0.0] * half
    z = 0.0
    out = [0.0] * (p + 1)
    for k in range(p + 1):
        x = 1.0 if k == 0 else 0.0
        P = x + z
        Q = x - z
        z = x
        for j in range(half):
            np_ = A[j] * s1[j] + s2[j] + P
            s2[j] = s1[j]; s1[j] = P; P = np_
            nq = B[j] * t1[j] + t2[j] + Q
            t2[j] = t1[j]; t1[j] = Q; Q = nq
        if k:
            out[k] = f32((P + Q) * 0.5)
    out[0] = 1.0
    return np.array(out, F32)


def halfcomplex_irfft(spec):
    """0x63684b60: Sorensen split-radix inverse real FFT, N = 512, input in half-complex order
    spec[0]=Re0, spec[k]=Re_k (1<=k<N/2), spec[N/2]=Re_{N/2}, spec[N-k]=Im_k, output scaled 1/N:
        x[n] = (1/N) * sum_k X_k exp(+j 2 pi k n / N)   (X_k = Re_k + j Im_k)
    == numpy.fft.irfft.  (Original stores float32 after every butterfly; numpy is exact to ~1e-7.)"""
    N = len(spec)
    X = np.zeros(N // 2 + 1, np.complex128)
    X.real = spec[:N // 2 + 1]
    X.imag[1:N // 2] = spec[N - 1:N // 2:-1]
    return np.fft.irfft(X, N)


def fill_spectrum(spec, vec, k, absolute):
    """0x6368874c (set A, absolute: assign) / 0x636887a7 (set B, differential: add): a vector of
    dim = 2*h covers bins k..k+h-1:  vec[:h] -> spec[k:k+h] (real parts),
    vec[h:] -> spec[N-k-h+1 : N-k+1] (imaginary parts of bins k+h-1 down to k)."""
    N = len(spec)
    h = len(vec) // 2
    lo = N - k - h + 1
    if absolute:
        spec[k:k + h] = vec[:h]
        spec[lo:lo + h] = vec[h:]
    else:
        spec[k:k + h] = (spec[k:k + h].astype(np.float64) + vec[:h]).astype(F32)
        spec[lo:lo + h] = (spec[lo:lo + h].astype(np.float64) + vec[h:]).astype(F32)
    return k + h


def fold_period(x, L):
    """0x6368864b: fold an N-sample (N=512) pulse into one period of length L:
        m = min(N/2, L); y[0:m] = x[0:m]; y[m:L] = 0; y[j] += x[N-L+j] for j >= L-m
    (positive-time half at the start of the period, negative-time half wrapped to its end)."""
    N = len(x)
    m = min(N // 2, L)
    y = np.zeros(L, np.float64)
    y[:m] = x[:m]
    c = L - m
    y[c:L] = (y[c:L].astype(F32).astype(np.float64) + x[N - L + c:N]).astype(F32)
    return y.astype(F32)


# ----------------------------------------------------------------------------------------------
# Unit decoder (0x636719fa)
# ----------------------------------------------------------------------------------------------
class DecodedUnit:
    """the 0x20-byte struct returned by 0x636719fa:
    +0 n periods, +4 total samples, +8 order, +0xc periods (float, <0 = unvoiced),
    +0x10 lpc (n x (order+1)), +0x14 excitation (total), +0x18 gains (n)"""

    def __init__(self, periods, lpc, gains, exc, codes):
        self.periods = periods
        self.lpc = lpc
        self.gains = gains
        self.exc = exc
        self.codes = codes          # per period: dict(lsf=[6], cb=[11 or 13], kind='abs'|'delta'|'noise')
        self.n = len(periods)
        self.total = int(sum(ftol(abs(float(v))) for v in periods))
        self.lsf = None


class SynthState:
    """the per-voice synthesis object (voice+0x24) fields that persist across calls."""

    def __init__(self, inv, flags=0):
        self.inv = inv
        self.sr = float(F32(inv.sr))
        self.order = inv.order
        self.pitch_mode = 1                       # +0x0c, forced to 1 by the driver 0x63681dbe
        self.mem = array('f', [0.0] * (inv.order + 1))   # +0x14 all-pole filter memory
        self.noise_pos = 0                        # +0x20
        self.flags = flags                        # +0x24 bit0 whisper, bit1 FIR, bit2 IIR, bit3 reverb
        self.fir = None                           # (+0x2c coef, +0x28 mem)
        self.iir = None
        self.reverb = None                        # +0x34
        self.last_lpc = np.zeros(inv.order + 1, F32)  # +0x38


def decode_unit(inv, u, state=None, keep_lsf=False):
    """0x636719fa.  Unit record layout:
        int32 n
        n signed varint period lengths (0x63675c05, bias 0); >0 voiced, <0 unvoiced
        n x nA bytes: LSF split-VQ indices (dims 3,3,3,3,4,4)
        n float32 gains
        for each period: voiced -> nB bytes (set A: first voiced period, or after an unvoiced one) or
                         nC bytes (set B: continuing voiced period, delta) of excitation indices;
                         unvoiced -> nothing.
    """
    if state is None:
        state = SynthState(inv)
    buf = inv.raw
    pos = int(inv.offsets[u])
    n = struct.unpack_from('<i', buf, pos)[0]
    pos += 4
    periods, pos = varint_decode(buf, pos, n, 0)
    order = inv.order
    lpc = np.zeros((n, order + 1), F32)
    codes = [dict() for _ in range(n)]
    lsfs = np.zeros((n, order), F32)
    for i in range(n):
        vec = []
        idx = []
        for cb in inv.cb_lsf:
            j = buf[pos]; pos += 1
            idx.append(j)
            vec.append(cb[j])
        lsf = np.concatenate(vec).astype(F32)
        lsfs[i] = lsf
        codes[i]['lsf'] = idx
        lpc[i] = lsf_to_lpc(lsf, order)
    gains = np.frombuffer(buf, '<f4', n, pos).astype(F32)
    pos += 4 * n
    total = int(sum(ftol(abs(float(v))) for v in periods))
    exc = np.zeros(total, F32)
    N = inv.nfft
    spec = np.zeros(N, F32)
    off = 0
    whisper = bool(state.flags & 1)
    for i in range(n):
        L = ftol(abs(float(periods[i])))
        if periods[i] > 0 and not whisper:
            if inv.cb_delta and i != 0 and periods[i - 1] >= 0:
                k = 1
                idx = []
                for cb in inv.cb_delta:
                    j = buf[pos]; pos += 1
                    idx.append(j)
                    k = fill_spectrum(spec, cb[j], k, False)
                codes[i]['kind'] = 'delta'
            else:
                spec[:] = 0
                k = 1
                idx = []
                for cb in inv.cb_abs:
                    j = buf[pos]; pos += 1
                    idx.append(j)
                    k = fill_spectrum(spec, cb[j], k, True)
                codes[i]['kind'] = 'abs'
            codes[i]['cb'] = idx
            if EXACT_FFT:
                t = np.array(srfft.irvfft(spec.tolist(), N, inv.log2nfft), F32)   # bit-exact port
            else:
                t = halfcomplex_irfft(spec).astype(F32)
            t = (np.float64(gains[i]) * t.astype(np.float64)).astype(F32)     # 0x636886c6
            exc[off:off + L] = fold_period(t.astype(np.float64), L)
        else:
            g = float(gains[i]) * NOISE_GAIN
            if state.noise_pos + L >= inv.sr:
                state.noise_pos = 0
            seg = inv.noise[state.noise_pos:state.noise_pos + L].astype(np.float64)
            exc[off:off + L] = (seg * g).astype(F32)
            state.noise_pos += L
            codes[i]['kind'] = 'noise'
        if periods[i] > 0 and whisper:
            periods[i] = -periods[i]
        off += L
    d = DecodedUnit(periods, lpc, gains, exc, codes)
    d.end = pos
    if keep_lsf:
        d.lsf = lsfs
    return d


# ----------------------------------------------------------------------------------------------
# Prosody modification
# ----------------------------------------------------------------------------------------------
def _interp(pos, times, vals, npts):
    """segment search + linear interpolation used by 0x636710da (F0) and 0x63671429 (amplitude):
    j = 1; while j < npts-1 and pos > times[j]: j += 1 ; then line through points j-1, j
    (extrapolates outside [times[0], times[-1]])."""
    j = 1
    if npts - 1 > 1:
        while j < npts - 1 and pos > times[j]:
            j += 1
    t0, t1 = float(times[j - 1]), float(times[j])
    v0, v1 = float(vals[j - 1]), float(vals[j])
    return _fdiv((v1 - v0) * (pos - t0), (t1 - t0)) + v0


def pitch_marks(src_periods, ratio, sr, times, f0, npts, pitch_mode=1):
    """0x636710da: lay out the new pitch periods.
    src_periods: signed source period lengths; ratio = target_len/source_len (float32);
    times: prosody points in output samples; f0: Hz.  Returns (lengths, src_index, sign) where
    sign = -1 marks an unvoiced period that must be copied time-reversed."""
    ratio = float(ratio)
    B = -0.5
    A = 0.0
    acc = 0.0
    i = 0
    pos = 0
    rep = 0
    flag = 0
    n = len(src_periods)
    out_len, out_map, out_sign = [], [], []
    if n <= 0:
        return out_len, out_map, out_sign
    while True:
        s = float(src_periods[i])
        if s < 0.0:
            Ls = ftol(-s - B)
            Lt = Ls
            unv = 1
        else:
            F = _interp(pos, times, f0, npts)
            Ls = ftol(s - B)
            Lt = ftol(_fdiv(Ls, F) - B)
            if pitch_mode:
                Lt = ftol(_fdiv(sr, F))
                if Lt > i32(2 * Ls):
                    Lt = i32(2 * Ls)
                if Ls > i32(2 * Lt):
                    Lt = int(Ls / 2)
            unv = 0
        skip = 0
        te0_d = _fdiv(Lt * B, ratio)
        te0 = f32(te0_d)
        thr = f32(Ls + acc)
        if not (A - te0_d > thr):
            flag = 1 if (unv and (rep & 1)) else 0
            pos += Lt
            rep += 1
            A = A + _fdiv(Lt, ratio)
            out_len.append(Lt)
            out_map.append(i)
            out_sign.append(-1.0 if flag else 1.0)
        else:
            skip = 1
        if (A - te0 > thr) or rep >= 3 or flag == 1 or skip:
            acc = thr
            i += 1
            rep = 0
        if i >= n:
            break
    return out_len, out_map, out_sign


def map_period(src, Ls, Lt, fade, fadelen=FADE_LEN):
    """0x6367131b: change one period's length from Ls to Lt by cross-fading a head-aligned and a
    tail-aligned copy with the raised-cosine table fade[n] = (1+cos(pi n/512))/2:
        m = min(Ls, Lt); step = 512/m; y[0] = x[0]
        for k = 1..m-1: w = fade[int(0.5 + k*step)]
            y[k]    += w * x[k]          (head copy, fading out)
            y[Lt-k] += w * x[Ls-k]       (tail copy, fading in towards the period end)"""
    y = array('f', [0.0] * Lt)
    m = min(Ls, Lt)
    step = fadelen / m
    y[0] = float(src[0])
    p = 0.5
    for k in range(1, m):
        p = p + step
        w = float(fade[ftol(p)])
        y[k] = float(src[k]) * w + y[k]
        y[Lt - k] = w * float(src[Ls - k]) + y[Lt - k]
    return np.frombuffer(y, F32).copy()


def place_period(src, Ls, Lt, g, rev, fade):
    """0x636713b8: reversed copy (unvoiced repeat), plain copy (Ls == Lt) or map_period, then
    multiply by the amplitude g if g != 1."""
    if rev:
        y = np.asarray(src[:Lt], F32)[::-1].copy()
    elif Ls == Lt:
        y = np.asarray(src[:Lt], F32).copy()
    else:
        y = map_period(src, Ls, Lt, fade)
    if g != 1.0:
        y = (np.float64(g) * y.astype(np.float64)).astype(F32)
    return y


def build_excitation(dec, out_len, out_map, out_sign, times, amps, npts, fade):
    """0x63671429: concatenate the mapped source periods (no overlap-add) and apply the
    linearly interpolated amplitude contour (evaluated at the start of each new period)."""
    starts = np.concatenate([[0], np.cumsum([ftol(abs(float(v))) for v in dec.periods])]).astype(np.int64)
    total = int(sum(out_len))
    out = np.zeros(total, F32)
    o = 0
    for k in range(len(out_len)):
        j = out_map[k]
        p = int(starts[j])
        Ls = ftol(abs(float(dec.periods[j])))
        Lt = ftol(float(out_len[k]))
        g = f32(_interp(o, times, amps, npts))
        out[o:o + Lt] = place_period(dec.exc[p:p + Ls], Ls, Lt, g, out_sign[k] == -1.0, fade)
        o += Lt
    return out


def allpole(a, x, mem):
    """0x636712d5: y[n] = x[n] - sum_{k=order..1} a[k] y[n-k], float32 rounding after every tap
    (mem is an array('f') of order+1 values, mem[1..order] = past outputs, carried over)."""
    order = len(a) - 1
    ak = [float(v) for v in a]
    y = array('f', [0.0] * len(x))
    for i in range(len(x)):
        mem[0] = float(x[i])
        for k in range(order, 0, -1):
            mem[0] = mem[0] - ak[k] * mem[k]
            mem[k] = mem[k - 1]
        y[i] = mem[0]
    return np.frombuffer(y, F32).copy()


def fir_filter(x, coef, mem):
    """0x63671943 (CFG record type 2): y[n] = sum_k coef[k] x[n-k] (double accumulation),
    mem = array('f') of len(coef) past inputs."""
    L = len(coef)
    c = [float(v) for v in coef]
    y = np.zeros(len(x), F32)
    for i in range(len(x)):
        mem[0] = float(x[i])
        acc = mem[0] * c[0]
        for k in range(L - 1, 0, -1):
            acc += c[k] * mem[k]
            mem[k] = mem[k - 1]
        y[i] = acc
    return y


def iir_filter(x, coef, mem):
    """0x636719a0 (CFG record type 3): y[n] = coef[0] x[n] + sum_{k>=1} coef[k] y[n-k]."""
    L = len(coef)
    c = [float(v) for v in coef]
    y = np.zeros(len(x), F32)
    for i in range(len(x)):
        acc = c[0] * float(x[i])
        for k in range(L - 1, 0, -1):
            mem[k] = mem[k - 1]
            acc += c[k] * mem[k]
        y[i] = acc
        mem[0] = acc
    return y


# ----------------------------------------------------------------------------------------------
# CFG type-4 effect: series Schroeder all-pass reverb (0x6367fee8 .. 0x63680189)
# ----------------------------------------------------------------------------------------------
REVERB_PRESETS = {  # .rdata, selected by 0x6367fda2: (send_dB, dry_dB, delays_ms, gains_dB, damp)
    # shipped use: 1 RoboSoft Five/Two, 2 RoboSoft Four/Three, 3 '.. in Hall', 5 '.. in Stadium',
    # 6 '.. in Space', 7 RoboSoft Six/One (with CFG type 5 = monotone), 4 unused
    1: (7.0, 9.0, [10.0], [-0.5], 0.0),
    2: (0.0, 0.0, [10.6], [-10.498], 0.0),
    3: (-11.0, -4.0, [30.6, 20.83, 14.85, 10.98], [-2.498, -2.2533, -2.7551, -2.5828], 0.0),
    4: (-5.0, -5.0, [81.2, 55.3, 35.7, 21.96], [-2.498, -2.2533, -2.7551, -2.5828], 0.0),
    5: (-3.0, -5.0, [162.4, 110.6, 71.4, 43.92], [-2.498, -2.2533, -2.7551, -2.5828], 0.0),
    6: (-10.0, 0.0, [400.6], [-10.498], 0.0),
    7: (6.5, 9.0, [10.0], [-0.5], 0.05),
}


def db2lin(db):
    """0x6367fbfe: 10^(dB/20); <= -110 dB -> 0."""
    return 0.0 if db < -110.0 else 10.0 ** (db * 0.05)


class Reverb:
    """CFG record type 4 (preset id = data[0]); object built by 0x6367fee8/0x6367fdf5, run by
    0x63680189 in blocks of 1024 samples:
        send = g_send * x                                  (0x6367ff1d; preset float +0)
        for each line (series, 0x63680155 -> 0x63680036):  Schroeder all-pass, delay D samples
            d = buf[ptr]; v = d*g + send ; |v| < 0.001 -> 0 ; buf[ptr] = v (or FIR(v history) if
            a type-6 record set taps); send = d - v*g ; ptr = (ptr+1) mod D
        x = clip(g_dry * x + send, -32768, 32767)          (0x6367ff87; preset float +4)
    D = max(2, int(delay_ms * sr*0.001)), g = 10^(dB/20) (0x6367fbfe)."""

    def __init__(self, preset, sr=22050):
        snd, dry, dl, gl, self.damp = REVERB_PRESETS[preset]
        self.gin = f32(db2lin(float(F32(snd))))
        self.gdry = f32(db2lin(float(F32(dry))))
        sr_ms = f32(sr * float(F32(0.001)))
        self.lines = []
        for d_ms, g_db in zip(dl, gl):
            D = max(2, ftol(float(F32(d_ms)) * sr_ms))
            self.lines.append({'g': f32(db2lin(float(F32(g_db)))), 'D': D, 'buf': array('f', [0.0] * D), 'p': 0, 'hist': None})
        self.taps = None
        self.scale = 1.0          # obj+0x30 = 1 - preset.damp * obj+0x2c ; obj+0x2c stays 0.0

    def set_taps(self, coef):
        """CFG record type 6 (0x6367fe99): FIR applied to the value written into every delay line."""
        self.taps = [float(F32(c)) for c in coef]
        for L in self.lines:
            L['hist'] = array('f', [0.0] * len(self.taps))

    def process(self, x):
        x = np.asarray(x, F32).copy()
        n = len(x)
        o = 0
        while o < n:
            b = min(1024, n - o)
            seg = x[o:o + b].astype(np.float64)
            if self.gin <= 0.0:
                tmp = array('f', [0.0] * b)
            elif self.gin == 1.0:
                tmp = array('f', x[o:o + b].tolist())
            else:
                tmp = array('f', (seg * self.gin).tolist())
            for L in self.lines:
                end = ftol(L['D'] * self.scale)
                buf, g, p, hist = L['buf'], L['g'], L['p'], L['hist']
                for i in range(b):
                    d = buf[p]
                    v = f32(d * g + tmp[i])
                    if (v > 0.0 and v < 0.001) or (v <= 0.0 and v > -0.001):
                        v = 0.0
                    if hist is not None:
                        hist[1:] = hist[:-1]
                        hist[0] = v
                        acc = array('f', [0.0])
                        for j, c in enumerate(self.taps):
                            acc[0] = hist[j] * c + acc[0]
                        buf[p] = acc[0]
                    else:
                        buf[p] = v
                    tmp[i] = d - v * g
                    p += 1
                    if p >= end:
                        p = 0
                L['p'] = p
            if self.gdry > 0.0:
                t = np.frombuffer(tmp, F32).astype(np.float64)
                y = (seg if self.gdry == 1.0 else self.gdry * seg) + t
                x[o:o + b] = np.clip(y, -32768.0, 32767.0).astype(F32)
            o += b
        return x


# ----------------------------------------------------------------------------------------------
# Output sample-rate converters (selected in 0x63681688 when the requested format differs)
# ----------------------------------------------------------------------------------------------
DEFAULT_DLL = r'G:\MS Agent Beginner Pack V2\Voices\Decompiled\extracted\vSamVoiceInstaller\msttssyn.dll'
RESAMPLERS = {  # name: (L up, M down, table VA, table len, history, voice field, ctor, reset, run)
    '22050->8000': (4, 11, 0x6369f210, 401, 100, 0x94, 0x63678180, 0x636781b6, 0x636781cf),
    '11025->8000': (8, 11, 0x6371da38, 601, 75, 0x9c, 0x63677eb8, 0x63677eee, 0x63677f07),
    '8000->11025': (11, 8, 0x6369f858, 401, 37, 0xa0, 0x636782e4, 0x6367831a, 0x63678333),
    '22050->16000': (8, 11, 0x6371e3a0, 601, 75, 0x98, 0x6367801c, 0x63678052, 0x6367806b),
}


def read_dll_floats(dll, va, n, base=0x63670000):
    """read n float32 at virtual address va from a PE file (minimal section-table parser)."""
    d = open(dll, 'rb').read()
    pe = struct.unpack_from('<I', d, 0x3c)[0]
    nsec = struct.unpack_from('<H', d, pe + 6)[0]
    opt = struct.unpack_from('<H', d, pe + 20)[0]
    sh = pe + 24 + opt
    rva = va - base
    for i in range(nsec):
        vsz, vad, rsz, rptr = struct.unpack_from('<4I', d, sh + 40 * i + 8)
        if vad <= rva < vad + max(vsz, rsz):
            return np.frombuffer(d, '<f4', n, rptr + rva - vad).astype(F32)
    raise ValueError('va not in file')


class Resampler:
    """polyphase L/M converter (e.g. 0x6367806b): streaming, H samples of history/look-ahead.
    For every input index i: ph += L; while ph >= 0: y = sum_j x[i+j]*h[ph + j*L] (while index <
    len(h)); ph -= M.  Starts after reset with ph = -1 and the first H (zero) samples skipped.
    Note the rates are approximate: 22050*4/11 = 8018 Hz, 22050*8/11 = 16036 Hz."""

    def __init__(self, kind, dll=DEFAULT_DLL):
        self.L, self.M, va, n, self.H = RESAMPLERS[kind][:5]
        self.h = read_dll_floats(dll, va, n)
        self.hist = np.zeros(self.H, F32)
        self.ph = -1
        self.start = self.H

    def process(self, x):
        L, M, H, h = self.L, self.M, self.H, [float(v) for v in self.h]
        nt = len(h)
        work = [float(v) for v in self.hist] + [float(v) for v in np.asarray(x, F32)]
        n = len(x)
        out = []
        ph = self.ph
        for i in range(self.start, n):
            ph += L
            if ph < 0:
                continue
            for _ in range((ph + M) // M):
                acc = 0.0
                t = ph
                e = i
                while t < nt:
                    acc += work[e] * h[t]
                    t += L
                    e += 1
                out.append(acc)
                ph -= M
        self.ph = ph
        self.start = 0
        self.hist = np.array(work[n:n + H], F32)
        return np.array(out, F32)


# ----------------------------------------------------------------------------------------------
# Per-segment synthesis (0x636715e2) and the driver (0x63681cb2)
# ----------------------------------------------------------------------------------------------
class Segment:
    """the 0x50-byte record S consumed by 0x63681cb2:
       +0x00 char name[16]  +0x10 int16 unit (0 = silence)  +0x14 float dur (s)  +0x18 int npts
       +0x1c float t[5] (fraction of dur)  +0x30 int16 f0[5] (Hz)  +0x3c float amp[5]"""

    def __init__(self, unit, dur, t=(), f0=(), amp=(), name='X'):
        self.unit, self.dur, self.t, self.f0, self.amp, self.name = int(unit), float(dur), list(t), list(f0), list(amp), name


def synth_request(state, unit, dur, times, f0, amps, capacity=None):
    """0x636715e2.  times are in output samples (float32), f0 in Hz, amps linear.
    capacity = size of the caller's float buffer: if the new period layout needs more samples the
    original returns 0 (before filtering, but after the unit was decoded, so the noise position
    has already advanced) and the driver doubles the buffer and calls again; we return None."""
    inv = state.inv
    npts = len(times)
    if unit == 0:
        n = ftol(f32(dur) * state.sr)
        if capacity is not None and n > capacity:
            return None
        for k in range(len(state.mem)):
            state.mem[k] = 0.0
        y = np.zeros(n, F32)
        if state.flags & 8 and state.reverb is not None:
            y = state.reverb.process(y)
        return y
    dec = decode_unit(inv, unit, state)
    ratio = f32(_fdiv(state.sr * f32(dur), float(dec.total)))
    if not state.pitch_mode:
        ratio = f32(dur)
    out_len, out_map, out_sign = pitch_marks(dec.periods, ratio, state.sr, times, f0, npts, state.pitch_mode)
    if capacity is not None and sum(out_len) > capacity:
        return None
    exc = build_excitation(dec, out_len, out_map, out_sign, times, amps, npts, inv.fade)
    y = np.zeros(len(exc), F32)
    o = 0
    a = None
    for k in range(len(out_len)):
        a = dec.lpc[out_map[k]].copy()
        a[0] = 1.0
        L = out_len[k]
        y[o:o + L] = allpole(a, exc[o:o + L], state.mem)
        o += L
    if a is not None:
        state.last_lpc = a
    if state.flags & 2 and state.fir is not None:
        y = fir_filter(y, state.fir[0], state.fir[1])
    if state.flags & 4 and state.iir is not None:
        y = iir_filter(y, state.iir[0], state.iir[1])
    if state.flags & 8 and state.reverb is not None:
        y = state.reverb.process(y)
    return y


def render_segments(state, segs, emulate_buffer=True, resampler=None):
    """0x63681cb2 for a list of Segment: times = t*dur*sr, f0 = int16, synth (with the
    engine's buffer-size retry: bytes = ftol(ceil(sr*dur*1.5)*4), doubled until the segment fits),
    optional output rate conversion.  Returns float samples (clip/convert with to_pcm16)."""
    outs = []
    for s in segs:
        times = [f32(f32(t) * f32(s.dur) * state.sr) for t in s.t]
        f0 = [float(int(v)) for v in s.f0]
        amps = [f32(v) for v in s.amp]
        nbytes = ftol(math.ceil(state.sr * f32(s.dur) * 1.5) * 4.0) if emulate_buffer else None
        while True:
            y = synth_request(state, s.unit, s.dur, times, f0, amps, None if nbytes is None else nbytes >> 2)
            if y is not None:
                break
            nbytes *= 2
        if resampler is not None:
            y = resampler.process(y)
        outs.append(y)
    y = np.concatenate(outs) if outs else np.zeros(0, F32)
    return y


def to_pcm16(y):
    """0x63681e9e clip (>32767 -> 32767, <-32768 -> -32768) + 0x63671ebc fistp (round half even)."""
    y = np.clip(np.asarray(y, np.float64), -32768.0, 32767.0)
    return np.rint(y).astype(np.int16)


def write_wav(path, pcm, sr=22050):
    with wave.open(path, 'wb') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes(np.asarray(pcm, '<i2').tobytes())


def configure_cfg(state, records):
    """apply CFG records [(type, data_bytes)] the way 0x636819e6 does."""
    for typ, data in records:
        t = typ & 0xffffff
        if t == 1:
            state.flags |= 1
        elif t in (2, 3):
            n = struct.unpack_from('<i', data, 0)[0]
            coef = np.frombuffer(data, '<f4', n, 4).astype(F32)
            if t == 2:
                state.flags = (state.flags & ~4) | 2
                state.fir = (coef, array('f', [0.0] * n))
            else:
                state.flags = (state.flags & ~2) | 4
                state.iir = (coef, array('f', [0.0] * n))
        elif t == 4:
            state.reverb = Reverb(struct.unpack_from('<i', data, 0)[0], state.inv.sr)
            state.flags |= 8
        elif t == 6 and state.reverb is not None:
            n = struct.unpack_from('<i', data, 0)[0]
            state.reverb.set_taps(np.frombuffer(data, '<f4', n, 4))
        # t == 5: no-op in 0x636819e6


def parse_cfg(data):
    """a CFGn stream of a .cfg compound file: TTSMODEINFO-like header (character name = UTF-16 at
    0x21C), int32 count at 0xB18, then records {uint32 type, uint32 size, byte data[size]}.
    Returns (name, [(type, data)]).  Type 5 (monotone F0) is a front-end flag (0x63683883)."""
    if isinstance(data, (str, os.PathLike)):
        data = open(data, 'rb').read()
    name = data[0x21c:0x21c + 524].decode('utf-16le', 'replace').split(chr(0))[0]
    cnt = struct.unpack_from('<i', data, 0xb18)[0]
    o = 0xb1c
    recs = []
    for _ in range(cnt):
        t, sz = struct.unpack_from('<2I', data, o)
        recs.append((t, data[o + 8:o + 8 + sz]))
        o += 8 + sz
    return name, recs


# ----------------------------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------------------------
def inv_path_of(name_or_path, streams=DEFAULT_STREAMS):
    if os.path.exists(name_or_path):
        return name_or_path
    return os.path.join(streams, VOICES.get(name_or_path.lower(), name_or_path), 'Inventory.bin')


def load_voice(name_or_path, streams=DEFAULT_STREAMS):
    return Inventory(inv_path_of(name_or_path, streams))


def natural_segment(inv, unit, f0=None, rate=1.0, amp=1.0, pitch=1.0):
    """a Segment that reproduces unit `unit` at its natural length and approximately natural F0
    (start/end F0 taken from the first/last voiced period), optionally scaled by `pitch` and
    `rate` (duration factor), or with a flat `f0` in Hz."""
    buf = inv.raw
    pos = int(inv.offsets[unit])
    n = struct.unpack_from('<i', buf, pos)[0]
    per, _ = varint_decode(buf, pos + 4, n)
    v = [float(p) for p in per if p > 0]
    total = sum(abs(float(p)) for p in per)
    if f0 is not None:
        f_a = f_b = f0
    elif v:
        f_a, f_b = inv.sr / v[0] * pitch, inv.sr / v[-1] * pitch
    else:
        f_a = f_b = 100.0
    dur = total / inv.sr * rate
    return Segment(unit, dur, [0.0, 1.0], [int(round(f_a)), int(round(f_b))], [amp, amp])


def senone_labels(senone_path):
    """Senone stream: int32 n, n x {char phone[8], int32 leaf, float dur_mean_ms, float dur_sd_ms,
    float e1, float e2}.  Record k <-> unit k+1 (see notes/ms-inventory.md).  Returns list of
    (phone, leaf, dur_ms, amp) with amp = sqrt(exp(e1-e2)), the default amplitude target the
    engine puts into segment+0x3c (0x63687341 .. 0x6368738a)."""
    d = open(senone_path, 'rb').read()
    n = struct.unpack_from('<i', d, 0)[0]
    out = []
    for k in range(n):
        o = 4 + 28 * k
        ph = d[o:o + 8].split(bytes(1))[0].decode('latin1')
        leaf, dm, ds, e1, e2 = struct.unpack_from('<i4f', d, o + 8)
        out.append((ph, leaf, dm, math.sqrt(math.exp(e1 - e2))))
    return out


def say_segments(inv, labels, phones, f0_start=120.0, f0_end=90.0, rate=1.0):
    """crude context-free phone string -> segments (one representative unit per phone: the leaf
    whose mean duration is the phone's median).  Only for listening tests of the back-end: the
    real unit choice is made by the CART trees (ms-cart slice)."""
    byph = {}
    for k, (ph, leaf, dm, am) in enumerate(labels):
        byph.setdefault(ph, []).append((dm, k + 1, am))
    segs = []
    ph_list = phones.split()
    tot = len(ph_list)
    for i, ph in enumerate(ph_list):
        if ph in ('SIL', '_', '|'):
            segs.append(Segment(0, 0.12 * rate))
            continue
        c = sorted(byph[ph])
        dm, u, am = c[len(c) // 2]
        fa = f0_start + (f0_end - f0_start) * i / max(1, tot)
        fb = f0_start + (f0_end - f0_start) * (i + 1) / max(1, tot)
        segs.append(Segment(u, dm * 0.001 * rate, [0.0, 1.0], [int(fa), int(fb)], [am, am]))
    return segs


def demo(outdir=DEFAULT_OUT, streams=DEFAULT_STREAMS):
    """render demonstration WAVs of every back-end feature for the three voices."""
    os.makedirs(outdir, exist_ok=True)
    made = []

    def save(name, inv, y):
        pth = os.path.join(outdir, name)
        pcm = to_pcm16(y)
        write_wav(pth, pcm, inv.sr)
        made.append(pth)
        print('  %-44s %6.2f s  peak %6d' % (name, len(y) / inv.sr, int(np.abs(pcm.astype(np.int32)).max()) if len(y) else 0))

    voices = [('sam', 'sam.vce', 110.0, 85.0), ('mary', 'female.vce', 220.0, 170.0), ('mike', 'male.vce', 125.0, 95.0)]
    phr = 'HH AH0 L OW1 SIL DH IH1 S IH1 Z DH AH0 M AY1 K R OW0 S AA1 F T SIL V OY1 S'
    for name, vdir, fa, fb in voices:
        inv = Inventory(os.path.join(streams, vdir, 'Inventory.bin'))
        labels = senone_labels(os.path.join(streams, vdir, 'Senone.bin'))
        segs = say_segments(inv, labels, phr, fa, fb)
        save('%s_say_natural.wav' % name, inv, render_segments(SynthState(inv), segs))
        for tag, pf, rf in [('pitch_x0.7', 0.7, 1.0), ('pitch_x1.5', 1.5, 1.0), ('rate_slow_x1.8', 1.0, 1.8), ('rate_fast_x0.55', 1.0, 0.55)]:
            s2 = say_segments(inv, labels, phr, fa * pf, fb * pf, rf)
            save('%s_say_%s.wav' % (name, tag), inv, render_segments(SynthState(inv), s2))
        save('%s_say_whisper.wav' % name, inv, render_segments(SynthState(inv, 1), segs))
        for preset in (2, 4, 6):
            st = SynthState(inv)
            configure_cfg(st, [(4, struct.pack('<i', preset))])
            save('%s_say_reverb%d.wav' % (name, preset), inv, render_segments(st, segs))
        cdir = os.path.join(streams, vdir.replace('.vce', '.cfg'))
        for k in range(1, 8):
            cp = os.path.join(cdir, 'CFG%d.bin' % k)
            if not os.path.exists(cp):
                continue
            cname, recs = parse_cfg(cp)
            st = SynthState(inv)
            configure_cfg(st, recs)
            sg = segs
            if any((t & 0xffffff) == 5 for t, _ in recs):          # RoboSoft: monotone F0
                sg = say_segments(inv, labels, phr, fb, fb)
            save('%s_cfg%d_%s.wav' % (name, k, cname.replace(' ', '_')), inv, render_segments(st, sg))
        s3 = []
        for u in range(1, 41):
            s3 += [natural_segment(inv, u), Segment(0, 0.06)]
        save('%s_units_1-40_natural.wav' % name, inv, render_segments(SynthState(inv), s3))
        if inv.n_units == 3365:   # Sam AltUnits greeting "Hello, I am Merlin, your Windows assistant"
            # AltUnits record 0: HH EH0 L OW1 | SIL | AY1 AE1 M M ER1 L IH0 N | SIL | Y AO1 R ... N T
            alt = list(range(3334, 3338)) + [0] + list(range(3338, 3346)) + [0] + list(range(3346, 3363))
            g = [Segment(0, 0.1) if u == 0 else natural_segment(inv, u) for u in alt]
            save('sam_altunits_greeting_natural.wav', inv, render_segments(SynthState(inv), g))
            g2 = [Segment(0, 0.1) if u == 0 else natural_segment(inv, u, pitch=1.6, rate=0.8) for u in alt]
            save('sam_altunits_greeting_pitch1.6_rate0.8.wav', inv, render_segments(SynthState(inv), g2))
    return made


def main(argv=None):
    ap = argparse.ArgumentParser(description='msttssyn.dll back-end re-implementation')
    sub = ap.add_subparsers(dest='cmd')
    a = sub.add_parser('info', help='inventory summary'); a.add_argument('voice')
    a = sub.add_parser('unit', help='decode one unit and print its periods')
    a.add_argument('voice'); a.add_argument('unit', type=int)
    a = sub.add_parser('render', help='render units to a WAV')
    a.add_argument('voice'); a.add_argument('units', help='comma list of units, e.g. 10,11,12 or 100-140')
    a.add_argument('--f0', type=float, default=None, help='flat F0 in Hz (default: natural)')
    a.add_argument('--rate', type=float, default=1.0, help='duration factor (1 = natural)')
    a.add_argument('--gap', type=float, default=0.0, help='silence (s) between units')
    a.add_argument('--whisper', action='store_true')
    a.add_argument('--reverb', type=int, default=0, help='CFG effect preset 1..7')
    a.add_argument('-o', '--out', default=None)
    a = sub.add_parser('segs', help='render a segment file: lines "unit dur npts t f0 amp ..."')
    a.add_argument('voice'); a.add_argument('segfile'); a.add_argument('-o', '--out', required=True)
    a.add_argument('--flags', type=int, default=0)
    a = sub.add_parser('selftest', help='run self-test against the real voices (+ oracle if built)')
    a.add_argument('--quick', action='store_true')
    a = sub.add_parser('demo', help='render demonstration WAVs for all voices')
    a.add_argument('-o', '--outdir', default=DEFAULT_OUT)
    a = sub.add_parser('say', help='crude phone-string rendering (context-free unit choice)')
    a.add_argument('voice'); a.add_argument('phones'); a.add_argument('-o', '--out', required=True)
    a.add_argument('--f0', type=float, nargs=2, default=(120.0, 90.0)); a.add_argument('--rate', type=float, default=1.0)
    a.add_argument('--flags', type=int, default=0)
    args = ap.parse_args(argv)
    if args.cmd == 'info':
        inv = load_voice(args.voice)
        print('sr', inv.sr, 'order', inv.order, 'fft', inv.nfft, 'units', inv.n_units)
        print('LSF books', [c.shape for c in inv.cb_lsf]); print('set A (abs)', [c.shape for c in inv.cb_abs]); print('set B (delta)', [c.shape for c in inv.cb_delta])
    elif args.cmd == 'unit':
        inv = load_voice(args.voice)
        d = decode_unit(inv, args.unit)
        print('unit', args.unit, 'periods', d.n, 'samples', d.total, 'bytes', d.end - int(inv.offsets[args.unit]))
        for i in range(d.n):
            print(' %3d len %+5d gain %10.4f %-5s lsf %s cb %s' % (i, int(d.periods[i]), d.gains[i], d.codes[i]['kind'], d.codes[i]['lsf'], d.codes[i].get('cb', '')))
    elif args.cmd == 'render':
        inv = load_voice(args.voice)
        units = []
        for part in args.units.split(','):
            if '-' in part:
                lo, hi = part.split('-'); units += list(range(int(lo), int(hi) + 1))
            else:
                units.append(int(part))
        st = SynthState(inv, 1 if args.whisper else 0)
        if args.reverb:
            configure_cfg(st, [(4, struct.pack('<i', args.reverb))])
        segs = []
        for u in units:
            segs.append(natural_segment(inv, u, args.f0, args.rate))
            if args.gap > 0:
                segs.append(Segment(0, args.gap))
        y = render_segments(st, segs)
        out = args.out or os.path.join(DEFAULT_OUT, '%s_units_%s.wav' % (args.voice, args.units.replace(',', '_')[:40]))
        os.makedirs(os.path.dirname(out), exist_ok=True)
        write_wav(out, to_pcm16(y), inv.sr)
        print('wrote', out, len(y), 'samples, peak', float(np.abs(y).max()) if len(y) else 0)
    elif args.cmd == 'segs':
        inv = load_voice(args.voice)
        st = SynthState(inv, args.flags)
        segs = []
        for line in open(args.segfile):
            if not line.strip() or line.startswith('#'):
                continue
            v = line.split()
            u, dur, n = int(v[0]), float(v[1]), int(v[2])
            t = [float(v[3 + 3 * i]) for i in range(n)]; f = [int(v[4 + 3 * i]) for i in range(n)]; am = [float(v[5 + 3 * i]) for i in range(n)]
            segs.append(Segment(u, dur, t, f, am))
        y = render_segments(st, segs)
        if args.out.endswith('.f32'):
            y.astype('<f4').tofile(args.out)
        else:
            write_wav(args.out, to_pcm16(y), inv.sr)
        print('wrote', args.out, len(y))
    elif args.cmd == 'selftest':
        import selftest
        return selftest.run(quick=args.quick)
    elif args.cmd == 'demo':
        demo(args.outdir)
    elif args.cmd == 'say':
        inv = load_voice(args.voice)
        vdir = os.path.dirname(inv_path_of(args.voice))
        segs = say_segments(inv, senone_labels(os.path.join(vdir, 'Senone.bin')), args.phones, args.f0[0], args.f0[1], args.rate)
        y = render_segments(SynthState(inv, args.flags), segs)
        write_wav(args.out, to_pcm16(y), inv.sr)
        print('wrote', args.out, len(y))
    else:
        ap.print_help()
    return 0


if __name__ == '__main__':
    sys.exit(main())
