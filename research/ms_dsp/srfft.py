"""srfft.py - bit-faithful port of msttssyn.dll's inverse real split-radix FFT (VA 0x63684b60).

The original is Sorensen et al.'s IRVFFT (IEEE TASSP 1987) operating in place on float32 data
in half-complex order, with twiddles read from the float32 sine table built by 0x636850c0
(tab[k] = sin(pi*k/N), k = 0..2N-1; cos(x) taken as tab[k + N/2]).  The x87 runs with 53-bit
precision, so every arithmetic step is an IEEE double operation and every `fstp dword` is a
rounding to float32.  The compiler spills some temporaries to float32 stack slots, and the
port reproduces exactly which temporaries are rounded (see comments: `f` = float32 copy,
`d` = double kept on the FPU stack).  Result: identical bits to the original for any input.
"""
import math
import struct

import numpy as np

_R2 = struct.unpack('<f', struct.pack('<f', 0.7071067690849304))[0]   # .rdata 0x636a0288


def _f(x):
    return struct.unpack('<f', struct.pack('<f', x))[0]


def sine_table(n=512):
    """0x636850c0: 2n floats, tab[k] = sin(k*pi/n); tab[0]=tab[n]=0, tab[n/2]=1, tab[3n/2]=-1."""
    tab = [0.0] * (2 * n)
    step = math.pi / n
    for k in range(1, n // 2):
        s = _f(math.sin(k * step))
        tab[k] = s
        tab[n - k] = s
        tab[n + k] = -s
        tab[2 * n - k] = -s
    tab[n // 2] = 1.0
    tab[3 * n // 2] = -1.0
    return tab


_TAB = {}


def irvfft(x, n=512, m=9, tab=None):
    """in-place inverse real FFT on a python list (or array('f')) of n float32 values.
    Returns the list (values are float32-representable python floats)."""
    if tab is None:
        tab = _TAB.get(n)
        if tab is None:
            tab = _TAB[n] = sine_table(n)
    f = _f
    x = [float(v) for v in x]
    step = 1
    n2 = 2 * n
    for _stage in range(m - 1):
        idd = n2
        n2 = n2 // 2
        n4 = n2 // 4
        n8 = n4 // 2
        step *= 2
        # --- L-shaped butterflies, j = 0 and j = n8 parts (0x63684be2..0x63684d7f)
        is_ = 0
        while True:
            i = is_
            while i < n:
                i1 = i; i2 = i1 + n4; i3 = i2 + n4; i4 = i3 + n4
                x1 = x[i1]; x3 = x[i3]
                t1 = x1 - x3                                   # d
                x[i1] = f(x3 + x1)
                x[i2] = f(x[i2] + x[i2])
                x4 = x[i4]
                x[i3] = f(t1 - (x4 + x4))
                x[i4] = f(t1 - x4 * -2.0)
                if n4 > 1:
                    j1 = i1 + n8; j2 = i2 + n8; j3 = i3 + n8; j4 = i4 + n8
                    y1 = x[j1]; y2 = x[j2]; y3 = x[j3]; y4 = x[j4]
                    t2 = (y4 + y3) * _R2                       # d
                    t1 = (y2 - y1) * _R2                       # d
                    t2f = f(t2)
                    x[j1] = f(y1 + y2)
                    a = (t2 + t1) * -2.0
                    b = t1 - t2f
                    x[j2] = f(y4 - y3)
                    x[j3] = f(a)
                    x[j4] = f(b + b)
                i += idd
            is_ = 2 * idd - n2
            idd = 4 * idd
            if not (is_ < n - 1):
                break
        # --- general butterflies with twiddles (0x63684d89..0x63685002)
        for jj in range(1, n8):
            ss1 = tab[step * jj]; cc1 = tab[step * jj + n // 2]
            ss3 = tab[3 * step * jj]; cc3 = tab[3 * step * jj + n // 2]
            is_ = 0
            idd = 2 * n2
            while True:
                i = is_
                while i < n:
                    i1 = i + jj; i2 = i1 + n4; i3 = i2 + n4; i4 = i3 + n4
                    i5 = i + n4 - jj; i6 = i5 + n4; i7 = i6 + n4; i8 = i7 + n4
                    x1 = x[i1]; x6 = x[i6]
                    t1f = f(x1 - x6)
                    x[i1] = f(x1 + x6)
                    x2 = x[i2]; x5 = x[i5]
                    t2d = x5 - x2
                    x[i5] = f(x2 + x5)
                    x8 = x[i8]; x3 = x[i3]
                    t3d = x3 + x8
                    x[i6] = f(x8 - x3)
                    x4 = x[i4]; x7 = x[i7]
                    t4f = f(x4 + x7)
                    t2f = f(t2d)
                    t4p = t2d - t3d                            # t4' (d)
                    t5f = f(t1f - t4f)
                    t1p = f(t4f + t1f)                         # t1' (f)
                    t2p = f(t3d + t2f)                         # t2' (f)
                    x[i2] = f(x4 - x7)
                    t4pf = f(t4p)
                    x[i3] = f(ss1 * t4pf + cc1 * t5f)
                    x[i7] = f(ss1 * t5f - cc1 * t4pf)
                    x[i4] = f(cc3 * t1p - ss3 * t2p)
                    x[i8] = f(ss3 * t1p + cc3 * t2p)
                    i += idd
                is_ = 2 * idd - n2
                idd = 4 * idd
                if not (is_ < n - 1):
                    break
    # --- length-2 butterflies (0x6368501b)
    is_ = 0
    idd = 4
    while True:
        i = is_
        while i < n:
            a = x[i]; b = x[i + 1]
            x[i] = f(b + a)
            x[i + 1] = f(a - b)
            i += idd
        is_ = 2 * idd - 2
        idd = 4 * idd
        if not (is_ < n - 1):
            break
    # --- bit reversal (0x6368505c)
    j = 0
    half = n // 2
    for i in range(n - 1):
        if i < j:
            x[i], x[j] = x[j], x[i]
        k = half
        while k <= j:
            j -= k
            k //= 2
        j += k
    inv = float(n)
    return [f(v / inv) for v in x]


def irvfft_np(spec):
    return np.array(irvfft(list(map(float, spec)), len(spec), int(round(math.log2(len(spec))))), np.float32)
