"""Plain voices over the head-size range (after the F5 fix)."""
from h import *  # noqa: F401,F403
from voiceforge.character import CharacterVoice
from voiceforge.tv.backend import BACKEND

bad = []
for v in BACKEND.voices():
    lo, hi = BACKEND._limits(v['slot'])['formant_shift']
    row = []
    for fs in sorted({lo, 0.84, 0.88, 0.92, 1.08, min(1.15, hi), hi}):
        if not lo <= fs <= hi:
            continue
        r = BACKEND.level_report(CharacterVoice(name='X', engine='truvoice', voice=v['id'], formant_shift=fs))
        row.append('%.2f:%s' % (fs, '%.1f' % r['peak_db'] if r['ok'] else 'C%d' % r['clipped']))
        if not r['ok']:
            bad.append((v['id'], fs, r['clipped']))
    print('%-16s' % v['id'], ' '.join(row), flush=True)
print('CLIPPING:', bad)
