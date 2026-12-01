"""Hoarse and robot: voicing trim (dB) each voice needs to stay below -2 dBFS without clipping."""
import json
import os

from h import *  # noqa: F401,F403
from voiceforge.character import CharacterVoice
from voiceforge.tv.backend import BACKEND

TRIMS = (0, 2, 3, 4, 6, 8)
out = {}
for v in BACKEND.voices():
    st = E.stock_params(v['slot'])
    res = {}
    for eff, bs in (('hoarse', (0.0, 1.0)), ('robot', (0.0,))):
        rows = []
        for t in TRIMS:
            worst, ok = -99.0, True
            for b in bs:
                cv = CharacterVoice(name='T', engine='truvoice', voice=v['id'], effect=eff, breathiness=b,
                                    params={'voice_gain': int(round(st['voice_gain'] * 10 ** (-t / 20.0)))})
                r = BACKEND.level_report(cv)
                ok = ok and r['ok']
                worst = max(worst, r['peak_db'])
            rows.append((t, worst, ok))
            if ok and worst <= -2.5:
                break
        res[eff] = rows
    out[v['slot']] = res
    print('%-16s' % v['id'], ' | '.join('%s %s' % (e, ' '.join('t%d:%s' % (t, '%.1f' % w if ok else 'C')
                                                                 for t, w, ok in rows)) for e, rows in res.items()),
          flush=True)
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'trim2.json'), 'w') as f:
    json.dump(out, f)
print('DONE')
