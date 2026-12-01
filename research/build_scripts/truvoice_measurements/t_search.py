"""Per voice: the largest whisper / breathiness aspiration whose peak stays below TARGET dBFS."""
import json
import sys

from h import *  # noqa: F401,F403

TARGET = -2.0
TEXTS = (SENT, T2, FRIC)


def peak(slot, params):
    d = BASE.copy()
    d.set_params(slot, params)
    pk, cl = -99.0, 0
    for t in TEXTS:
        pcm, r = render(t, mode=slot, dll=d)
        pk = max(pk, peak_db(pcm))
        cl += clipped(pcm)
    return pk, cl


def search(slot, base, start, lo):
    a = start
    while a >= lo:
        p = dict(base)
        p['aspiration'] = a
        pk, cl = peak(slot, p)
        if not cl and pk <= TARGET:
            return a, pk
        # noise scales about 1 dB per step: jump by the excess (at least 1)
        a -= max(1, int(round(pk - TARGET)) if not cl else 3)
    return lo, None


res = {}
slots = ([int(x) for x in sys.argv[1:]] or list(range(10))) if __name__ == "__main__" else []
for slot in slots:
    st = E.stock_params(slot)
    w = dict(st, voice_gain=0, jitter=0, shimmer=0)
    wa, wpk = search(slot, w, 35, 10)
    b = dict(st, open_quotient=min(16, st['open_quotient'] + 4))
    ba, bpk = search(slot, b, min(40, st['aspiration'] + 22), st['aspiration'])
    res[slot] = {'whisper': wa, 'whisper_peak': wpk, 'breath': ba, 'breath_peak': bpk}
    print(slot, res[slot], flush=True)
print(json.dumps(res))
