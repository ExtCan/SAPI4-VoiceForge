"""Round 4: whisper levels for the patched engine (TruVoiceDLL.set_whisper); prints one JSON line per voice.

Per stock voice: the highest whisper level (aspiration of a whispering mode, voicing 0, jitter and shimmer 0)
whose peak on the five calibration sentences stays at or below -3 dBFS while the level two steps higher
still does not clip (the rule of WHISPER_ASPIRATION in voiceforge/tv/backend.py). The peak is not monotonic
in the level (the noise is fixed per render), so the search walks one step at a time. Then the vowels of
two sentences are compared with the plain voice: level (dB), periodicity (plain about 0.7, noise about
0.3) and the vowel-to-consonant balance.
"""
import json

from h import *  # noqa: F401,F403

from voiceforge.tv.backend import CALIBRATION_TEXTS  # noqa: E402

_cache = {}


def whisper_dll(slot, level):
    d = BASE.copy()
    d.set_params(slot, dict(E.stock_params(slot), voice_gain=0, jitter=0, shimmer=0, aspiration=level))
    d.set_whisper(slot)
    return d


def peak(slot, level):
    if (slot, level) not in _cache:
        d = whisper_dll(slot, level)
        pk, cl = -99.0, 0
        for t in CALIBRATION_TEXTS:
            pcm, _ = render(t, mode=slot, dll=d)
            pk = max(pk, peak_db(pcm))
            cl += clipped(pcm)
        _cache[slot, level] = (round(float(pk), 2), cl)
    return _cache[slot, level]


def best(slot, start=20):
    c = start + int(np.floor(-3 - peak(slot, start)[0]))
    while peak(slot, c)[0] > -3:
        c -= 1
    while peak(slot, c + 1)[0] <= -3:
        c += 1
    while peak(slot, c + 2)[1] > 0:
        c -= 1
    return c


def frame_stats(x, rate, ms=20):
    X = np.fft.rfft(np.asarray(x, float))
    X[np.fft.rfftfreq(len(x), 1.0 / rate) < 150] = 0
    y = np.fft.irfft(X, len(x))
    h = int(rate * ms / 1000)
    fr = y[:len(y) // h * h].reshape(-1, h)
    e = 10 * np.log10((fr ** 2).mean(axis=1) + 1e-9)
    lo, hi = int(rate / 400), int(rate / 60)
    per = []
    for f in fr:
        f = f - f.mean()
        ac = np.correlate(f, f, 'full')[len(f) - 1:]
        per.append(ac[lo:hi].max() / ac[0] if ac[0] > 1e-9 else 0.0)
    return e, np.array(per)


def vowels(slot, level):
    out = []
    for t in (SENT, T2):
        x0, r = render(t, mode=slot, dll=BASE)
        x1, _ = render(t, mode=slot, dll=whisper_dll(slot, level))
        e0, p0 = frame_stats(x0, r)
        e1, p1 = frame_stats(x1, r)
        n = min(len(e0), len(e1))
        e0, p0, e1, p1 = e0[:n], p0[:n], e1[:n], p1[:n]
        v = (p0 > 0.6) & (e0 > e0.max() - 25)
        cons = ~v & (e0 > e0.max() - 35)
        out.append((np.median(e1[v] - e0[v]), np.median(p1[v]), np.median(e1[v]) - np.median(e1[cons])))
    m = np.mean(out, axis=0)
    return {'vowel_vs_plain_db': round(float(m[0]), 1), 'vowel_periodicity': round(float(m[1]), 2),
            'vowel_minus_consonants_db': round(float(m[2]), 1)}


if __name__ == '__main__':
    for slot in range(10):
        c = best(slot)
        print(json.dumps({'slot': slot, 'level': c, 'peak_db': peak(slot, c)[0], 'clipped_at_level_plus_2':
                          peak(slot, c + 2)[1], **vowels(slot, c)}), flush=True)
