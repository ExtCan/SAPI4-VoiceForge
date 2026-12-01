"""Scan whisper and breathiness aspiration per voice on five texts; writes scan.json."""
import json
import os

from h import *  # noqa: F401,F403

TEXTS = (SENT, T2, FRIC, 'Have a happy holiday, Harry, and hurry home before the heavy hail.',
         'Quick check of numbers: one, two, three, and forty five percent. Okay?')


def peak(slot, params):
    d = BASE.copy()
    d.set_params(slot, params)
    pk, cl = -99.0, 0
    for t in TEXTS:
        pcm, r = render(t, mode=slot, dll=d)
        pk = max(pk, peak_db(pcm))
        cl += clipped(pcm)
    return round(float(pk), 2), cl



if __name__ == '__main__':
    out = {}
    for slot in range(10):
        st = E.stock_params(slot)
        w = {}
        for a in range(20, 37):
            w[a] = peak(slot, dict(st, voice_gain=0, jitter=0, shimmer=0, aspiration=a))
        b = {}
        oq = min(16, st['open_quotient'] + 4)
        for a in range(st['aspiration'], min(40, st['aspiration'] + 22) + 1, 2):
            b[a] = peak(slot, dict(st, open_quotient=oq, aspiration=a))
        out[slot] = {'whisper': w, 'breath': b}
        print(slot, 'w', ' '.join('%d:%s' % (a, ('%.1f' % p) if not c else 'C') for a, (p, c) in w.items()), flush=True)
        print(slot, 'b', ' '.join('%d:%s' % (a, ('%.1f' % p) if not c else 'C') for a, (p, c) in b.items()), flush=True)
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'scan.json'), 'w') as f:
            json.dump(out, f)
