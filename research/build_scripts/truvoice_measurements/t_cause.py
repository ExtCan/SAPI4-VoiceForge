"""Which ingredient makes the hoarse / whisper renders clip?"""
from h import *  # noqa: F401,F403


def run(slot, edits, label):
    d = BASE.copy()
    p = dict(E.stock_params(slot))
    p.update(edits)
    d.set_params(slot, p)
    tot = 0
    pos = []
    pk = -99
    for t in (SENT, T2):
        pcm, r = render(t, mode=slot, dll=d)
        c = np.nonzero(np.abs(pcm.astype(np.int32)) >= 32767)[0]
        tot += len(c)
        pk = max(pk, peak_db(pcm))
        if len(c):
            pos.append('%s:%.2f-%.2f' % (t[:5], c[0] / r, c[-1] / r))
    print('slot %d %-34s clipped %5d peak %.1f %s' % (slot, label, tot, pk, ' '.join(pos)), flush=True)


for slot in (9, 8):
    st = E.stock_params(slot)
    run(slot, {}, 'stock')
    run(slot, {'jitter': 9}, 'jitter 9')
    run(slot, {'shimmer': 8}, 'shimmer 8')
    run(slot, {'aspiration': st['aspiration'] + 12}, 'asp +12')
    run(slot, {'jitter': 9, 'shimmer': 8}, 'jit+shim')
    run(slot, {'jitter': 9, 'shimmer': 8, 'voice_gain': st['voice_gain'] // 2}, 'jit+shim vg/2')
for slot in (2,):
    st = E.stock_params(slot)
    for a in (35, 29, 24, 18):
        run(slot, {'voice_gain': 0, 'aspiration': a}, 'whisper asp %d' % a)
    run(slot, {'voice_gain': 0, 'aspiration': 29, 'tilt': -40}, 'whisper asp 29 tilt -40')
    run(slot, {'voice_gain': 0, 'aspiration': 35, 'tilt': 0}, 'whisper asp 35 tilt 0')
