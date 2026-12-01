"""Jitter spikes: which jitter level clips on which voice, and does open quotient matter?"""
import sys

from h import *  # noqa: F401,F403


def run(slot, edits):
    d = BASE.copy()
    d.set_params(slot, edits)
    tot, pk = 0, -99.0
    for t in (SENT, T2):
        pcm, r = render(t, mode=slot, dll=d)
        tot += clipped(pcm)
        pk = max(pk, peak_db(pcm))
    return tot, pk


slots = []
for slot in (slots if __name__ == "__main__" else []):
    st = E.stock_params(slot)
    row = []
    for j in (5, 6, 7, 8, 9):
        c, pk = run(slot, {'jitter': j})
        row.append('j%d:%s' % (j, 'C%d' % c if c else '%.1f' % pk))
    for oq in (8, 11):
        c, pk = run(slot, {'jitter': 9, 'open_quotient': oq})
        row.append('j9oq%d:%s' % (oq, 'C%d' % c if c else '%.1f' % pk))
    print('slot %d (oq %d, pitch %d):' % (slot, st['open_quotient'], st['base_pitch']), ' '.join(row), flush=True)
