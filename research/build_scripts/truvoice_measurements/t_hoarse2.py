"""Hoarse: the largest jitter without clicks per voice (OQ <= 10, shimmer 8, + breath); robot on Male #3."""
from h import *  # noqa: F401,F403
from voiceforge.character import CharacterVoice
from voiceforge.tv.backend import BACKEND

for v in BACKEND.voices():
    row = []
    for j in (9, 8, 7, 6, 5, 4):
        for b in (0.0, 1.0):
            cv = CharacterVoice(name='H', engine='truvoice', voice=v['id'], effect='hoarse', breathiness=b,
                                params={'jitter': j})
            r = BACKEND.level_report(cv)
            row.append('j%d/b%g:%s' % (j, b, '%.1f' % r['peak_db'] if r['ok'] else 'C%d' % r['clipped']))
    print('%-16s' % v['id'], ' '.join(row), flush=True)
for ps in (28, 26, 24, 22):
    for oq in (4, 6):
        cv = CharacterVoice(name='R', engine='truvoice', voice='Adult Male #3', effect='robot',
                            params={'pulse_shape': ps, 'open_quotient': oq})
        r = BACKEND.level_report(cv)
        print('robot M3 pulse %d oq %d: %s' % (ps, oq, '%.1f' % r['peak_db'] if r['ok'] else 'C%d' % r['clipped']), flush=True)
print('DONE')
