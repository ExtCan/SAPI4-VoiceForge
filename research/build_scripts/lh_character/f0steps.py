"""Measure median F0 per tune pitch step (1..9) for every TTS3000 voice, direct route."""
import json, sys
import numpy as np
sys.path.insert(0, '.')
from texts import D
from voiceforge.engines import lhharness as H
from voiceforge.lh import backend as LB, runtime as R

TEXT = dict(LB._CALIBRATION)
TEXT.update({'jpj': D['jpj_cal'], 'kok': D['kok_cal'], 'rur': D['rur_cal']})


def f0s(pcm, rate, fmin=50, fmax=600):
    x = pcm.astype(float)
    n = int(0.03 * rate); hop = n // 2
    tmin, tmax = int(rate / fmax), int(rate / fmin)
    starts = np.arange(0, len(x) - n - tmax, hop)
    if not len(starts):
        return np.array([])
    idx = starts[:, None] + np.arange(n + tmax)[None, :]
    F = x[idx]
    keep = np.sqrt((F[:, :n] ** 2).mean(1)) >= 800
    F = F[keep]
    d = np.zeros((len(F), tmax + 1))
    for t in range(1, tmax + 1):
        d[:, t] = ((F[:, :n] - F[:, t:t + n]) ** 2).sum(1)
    cs = np.cumsum(d[:, 1:], 1)
    cm = np.ones_like(d)
    cm[:, 1:] = d[:, 1:] * np.arange(1, tmax + 1) / np.maximum(cs, 1e-9)
    out = []
    for row in cm:
        c = np.where(row[tmin:] < 0.15)[0]
        if not len(c):
            continue
        t = tmin + c[0]
        while t + 1 <= tmax and row[t + 1] < row[t]:
            t += 1
        out.append(rate / t)
    return np.array(out)


res = {}
langs = sys.argv[1:] or R.available_languages()
for code in langs:
    for g in ('female', 'male'):
        meds = {}
        for b in range(1, 10):
            r = H.render_text_direct(TEXT[code], code, g, pitch=b)
            f = f0s(r.pcm, r.rate)
            meds[b] = float(np.median(f))
        st = {b: round(12 * np.log2(meds[b] / meds[5]), 2) for b in meds}
        res['%s/%s' % (code, g)] = {'f0_5': round(meds[5], 1), 'st': st}
        per = [st[b] / (b - 5) for b in (3, 4, 6, 7)]
        print(code, g, 'F0@5 %.0f' % meds[5], ' '.join('%+.2f' % st[b] for b in range(1, 10)),
              ' per-step(3,4,6,7) %.2f' % np.mean(per))
json.dump(res, open('f0steps.json', 'w'), indent=1)
