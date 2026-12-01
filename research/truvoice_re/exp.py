"""Scratch experiment helpers for TruVoice RE (T1)."""
import os, sys, struct, hashlib, tempfile
import numpy as np
sys.path.insert(0, r'G:\MS Agent Beginner Pack V2\Voices\VoiceForge')
from voiceforge.engines import sapi4

HERE = os.path.dirname(os.path.abspath(__file__))
ORIG = os.path.join(HERE, 'tv_enua.dll')
RAW_DATA, VA_DATA = 0x85a00, 0x10087000
RAW_TEXT, VA_TEXT = 0x400, 0x10001000
GUID = '{CA141FD0-AC7F-11D1-97A3-00600827300%d}'

_orig = open(ORIG, 'rb').read()


def off(va):
    if va >= VA_DATA:
        return va - VA_DATA + RAW_DATA
    if va >= 0x10084000:
        return va - 0x10084000 + 0x83200
    return va - VA_TEXT + RAW_TEXT


def i32(va, data=None):
    return struct.unpack_from('<i', data or _orig, off(va))[0]


def patched(patches, name=None):
    """patches: list of (va, fmt, value). Returns path of patched copy (cached by content)."""
    b = bytearray(_orig)
    for va, fmt, v in patches:
        struct.pack_into(fmt, b, off(va), v)
    h = hashlib.md5(bytes(b)).hexdigest()[:10]
    d = os.path.join(HERE, 'p')
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, 'tv_%s.dll' % h)
    if not os.path.exists(p):
        with open(p, 'wb') as f:
            f.write(b)
    return p


def render(text, mode=0, dll=None, **kw):
    r = sapi4.render(text, voice=GUID % mode if isinstance(mode, int) else mode, engine_dll=dll or ORIG, **kw)
    return r.pcm.astype(np.float64), r.rate


def f0_track(x, sr, fmin=40, fmax=500, hop=0.01, win=0.04):
    n = int(win * sr); h = int(hop * sr)
    out = []
    for s in range(0, len(x) - n, h):
        fr = x[s:s + n] - np.mean(x[s:s + n])
        if np.sqrt(np.mean(fr ** 2)) < 300:
            out.append(0.0); continue
        ac = np.correlate(fr, fr, 'full')[n - 1:]
        ac /= ac[0] + 1e-9
        lo, hi = int(sr / fmax), min(int(sr / fmin), n - 1)
        k = lo + int(np.argmax(ac[lo:hi]))
        out.append(sr / k if ac[k] > 0.4 else 0.0)
    return np.array(out)


def f0_median(x, sr):
    t = f0_track(x, sr)
    t = t[t > 0]
    return float(np.median(t)) if len(t) else 0.0


def lpc(fr, order):
    r = np.correlate(fr, fr, 'full')[len(fr) - 1:len(fr) + order]
    a = np.zeros(order + 1); a[0] = 1; e = r[0] + 1e-9
    for i in range(1, order + 1):
        k = -(r[i] + np.dot(a[1:i], r[i - 1:0:-1])) / e
        a[1:i + 1] = a[1:i + 1] + k * a[i - 1::-1][:i]
        e *= (1 - k * k)
    return a


def formants(x, sr, order=12, nmax=4):
    """Median formant frequencies over voiced high-energy frames."""
    n = int(0.03 * sr); h = int(0.01 * sr)
    w = np.hamming(n)
    rms = np.array([np.sqrt(np.mean(x[s:s + n] ** 2)) for s in range(0, len(x) - n, h)])
    thr = 0.5 * rms.max()
    fs = []
    for i, s in enumerate(range(0, len(x) - n, h)):
        if rms[i] < thr: continue
        fr = np.append(x[s], x[s + 1:s + n] - 0.94 * x[s:s + n - 1]) * w
        a = lpc(fr, order)
        rts = np.roots(a)
        rts = rts[np.imag(rts) > 0]
        ang = np.angle(rts) * sr / (2 * np.pi)
        bw = -np.log(np.abs(rts)) * sr / np.pi
        f = sorted(ang[(bw < 500) & (ang > 150)])
        if len(f) >= nmax:
            fs.append(f[:nmax])
    return np.median(np.array(fs), axis=0) if fs else None


def rms_db(x):
    return 20 * np.log10(np.sqrt(np.mean(x ** 2)) + 1e-9)


def tilt(x, sr):
    X = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
    f = np.fft.rfftfreq(len(x), 1 / sr)
    lo = X[(f > 100) & (f < 1000)].sum(); hi = X[(f > 2000) & (f < 5000)].sum()
    return 10 * np.log10(hi / lo)


def hf_noise(x, sr):
    """energy ratio above 3 kHz (dB) - crude breathiness proxy"""
    X = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
    f = np.fft.rfftfreq(len(x), 1 / sr)
    return 10 * np.log10(X[f > 3000].sum() / X.sum())


def summary(x, sr):
    return dict(dur=len(x) / sr, f0=f0_median(x, sr), db=rms_db(x), tilt=tilt(x, sr))


def yin_track(x, sr, fmin=45, fmax=450, hop=0.005, win=0.04, thr=0.15):
    """YIN F0 track (Hz, 0 = unvoiced)."""
    n = int(win * sr); h = int(hop * sr)
    tmax = int(sr / fmin); tmin = int(sr / fmax)
    out = []
    for s in range(0, len(x) - n - tmax, h):
        fr = x[s:s + n + tmax]
        if np.sqrt(np.mean(fr[:n] ** 2)) < 200:
            out.append(0.0); continue
        d = np.array([np.sum((fr[:n] - fr[t:t + n]) ** 2) for t in range(tmax + 1)])
        cm = d[1:] * np.arange(1, tmax + 1) / (np.cumsum(d[1:]) + 1e-9)
        cm = np.concatenate([[1.0], cm])
        cand = np.where(cm[tmin:] < thr)[0]
        if len(cand) == 0:
            out.append(0.0); continue
        t = tmin + cand[0]
        while t + 1 <= tmax and cm[t + 1] < cm[t]:
            t += 1
        if 1 <= t < tmax:
            a, b, c = cm[t - 1], cm[t], cm[t + 1]
            den = a - 2 * b + c
            t = t + (0.5 * (a - c) / den if den != 0 else 0)
        out.append(sr / t)
    return np.array(out)


def f0_stats(x, sr):
    t = yin_track(x, sr)
    v = t[t > 0]
    if len(v) < 5:
        return dict(f0=0, f0lo=0, f0hi=0, jit=0, voiced=0)
    # jitter proxy: median abs relative diff between consecutive voiced frames
    vv = t[1:][(t[1:] > 0) & (t[:-1] > 0)]; pp = t[:-1][(t[1:] > 0) & (t[:-1] > 0)]
    jit = float(np.median(np.abs(vv - pp) / pp)) if len(vv) else 0.0
    return dict(f0=float(np.median(v)), f0lo=float(np.percentile(v, 5)), f0hi=float(np.percentile(v, 95)),
                jit=jit, voiced=len(v) / len(t))


def measure(text, mode=0, dll=None, **kw):
    x, sr = render(text, mode, dll, **kw)
    m = dict(dur=len(x) / sr, db=rms_db(x), tilt=tilt(x, sr), hf=hf_noise(x, sr))
    m.update(f0_stats(x, sr))
    fm = formants(x, sr)
    if fm is not None:
        for i, v in enumerate(fm):
            m['F%d' % (i + 1)] = float(v)
    return m, x


def formants_bw(x, sr, order=14, nmax=5):
    """Median (freqs, bandwidths) of LPC poles over the loudest frames (no pre-emphasis)."""
    n = int(0.03 * sr); h = int(0.005 * sr)
    w = np.hamming(n)
    starts = list(range(0, len(x) - n, h))
    rms = np.array([np.sqrt(np.mean(x[s:s + n] ** 2)) for s in starts])
    thr = 0.6 * rms.max()
    F, B = [], []
    for i, s in enumerate(starts):
        if rms[i] < thr: continue
        fr = x[s:s + n] * w
        a = lpc(fr, order)
        rts = np.roots(a); rts = rts[np.imag(rts) > 0.01]
        ang = np.angle(rts) * sr / (2 * np.pi); bw = -np.log(np.abs(rts)) * sr / np.pi
        idx = np.argsort(ang); ang, bw = ang[idx], bw[idx]
        keep = (bw < 700) & (ang > 120) & (ang < sr / 2 - 150)
        ang, bw = ang[keep], bw[keep]
        if len(ang) >= nmax:
            F.append(ang[:nmax]); B.append(bw[:nmax])
    if not F:
        return None, None
    return np.median(F, axis=0), np.median(B, axis=0)


VOWEL = 'ah'
SENT = 'Hello, my name is Peter. I am a text to speech voice.'


def full_measure(mode=0, dll=None, base=None, **kw):
    xs, sr = render(SENT, mode, dll, **kw)
    xv, _ = render(VOWEL, mode, dll, **kw)
    m = dict(dur=len(xs) / sr, db=rms_db(xs), tilt=tilt(xv, sr), hf=hf_noise(xv, sr))
    m.update(f0_stats(xs, sr, base))
    fv = f0_stats(xv, sr, base)
    m['f0_vowel'] = fv['f0']; m['jit_vowel'] = fv['jit']
    F, B = formants_bw(xv, sr)
    if F is not None:
        for i in range(len(F)):
            m['F%d' % (i + 1)] = float(F[i]); m['B%d' % (i + 1)] = float(B[i])
    return m, xs, xv


def ac_track(x, sr, fmin=45, fmax=500, hop=0.005, win=0.035, vthr=0.5):
    """Normalised-autocorrelation F0 track on a 1 kHz low-passed signal."""
    X = np.fft.rfft(x); f = np.fft.rfftfreq(len(x), 1 / sr)
    X[f > 1000] = 0
    y = np.fft.irfft(X, len(x))
    n = int(win * sr); h = int(hop * sr)
    lo, hi = int(sr / fmax), int(sr / fmin)
    out = []
    for s in range(0, len(y) - n - hi, h):
        a = y[s:s + n]
        if np.sqrt(np.mean(x[s:s + n] ** 2)) < 150:
            out.append(0.0); continue
        r = np.array([np.dot(a, y[s + k:s + k + n]) / (np.sqrt(np.dot(a, a) * np.dot(y[s + k:s + k + n], y[s + k:s + k + n])) + 1e-9)
                      for k in range(lo, hi + 1)])
        k = int(np.argmax(r))
        if r[k] < vthr:
            out.append(0.0); continue
        if 0 < k < len(r) - 1:
            aa, bb, cc = r[k - 1], r[k], r[k + 1]; den = aa - 2 * bb + cc
            kf = k + (0.5 * (aa - cc) / den if den != 0 else 0)
        else:
            kf = k
        out.append(sr / (kf + lo))
    return np.array(out)


def f0_stats(x, sr, base=None):
    t = ac_track(x, sr, *( (max(40, base * 0.45), min(600, base * 2.6)) if base else (45, 500)))
    v = t[t > 0]
    if len(v) < 5:
        return dict(f0=0, f0lo=0, f0hi=0, jit=0, voiced=0)
    ok = (t[1:] > 0) & (t[:-1] > 0)
    vv, pp = t[1:][ok], t[:-1][ok]
    jit = float(np.mean(np.abs(vv - pp) / pp)) if len(vv) else 0.0
    return dict(f0=float(np.median(v)), f0lo=float(np.percentile(v, 5)), f0hi=float(np.percentile(v, 95)),
                jit=jit, voiced=len(v) / len(t))


def periods(x, sr, f0_guess):
    """Pitch-period marks via peak picking on a low-passed signal (voiced region only)."""
    X = np.fft.rfft(x); f = np.fft.rfftfreq(len(x), 1 / sr)
    X[f > 1.8 * f0_guess] = 0
    y = np.fft.irfft(X, len(x))
    T = sr / f0_guess
    env = np.abs(y)
    thr = 0.25 * env.max()
    marks = []
    i = 1
    while i < len(y) - 1:
        if y[i] > thr and y[i] >= y[i - 1] and y[i] >= y[i + 1]:
            j = min(len(y), i + int(0.5 * T))
            k = i + int(np.argmax(y[i:j]))
            marks.append(k); i = k + int(0.6 * T)
        else:
            i += 1
    return np.array(marks)


def jitter_shimmer(x, sr, f0_guess):
    m = periods(x, sr, f0_guess)
    if len(m) < 6:
        return dict(jit=0, shim=0, nper=len(m))
    T = np.diff(m).astype(float)
    T = T[(T > 0.5 * np.median(T)) & (T < 1.5 * np.median(T))]
    A = np.array([np.max(np.abs(x[a:b])) for a, b in zip(m[:-1], m[1:])])
    jit = float(np.mean(np.abs(np.diff(T))) / np.mean(T))
    shim = float(np.mean(np.abs(np.diff(A))) / np.mean(A))
    return dict(jit=jit, shim=shim, nper=len(m), f0p=float(sr / np.median(T)))


def h1h2(x, sr, f0):
    n = len(x)
    X = 20 * np.log10(np.abs(np.fft.rfft(x * np.hanning(n))) + 1e-9)
    f = np.fft.rfftfreq(n, 1 / sr)
    def pk(fc):
        sel = (f > fc * 0.8) & (f < fc * 1.2)
        return X[sel].max()
    return float(pk(f0) - pk(2 * f0))
