"""Hoarse with full breathiness: aspiration below the breath cap needed? (voicing trim 3 dB)"""
from h import *  # noqa: F401,F403
from voiceforge.character import CharacterVoice
from voiceforge.tv.backend import BACKEND, BREATH_ASPIRATION_MAX

for slot in (2, 5, 7, 8, 3, 9):
    v = BACKEND.voices()[slot]
    st = E.stock_params(slot)
    vg = int(round(st['voice_gain'] * 10 ** (-3 / 20.0)))
    row = []
    for a in (BREATH_ASPIRATION_MAX[slot], BREATH_ASPIRATION_MAX[slot] - 2, BREATH_ASPIRATION_MAX[slot] - 4):
        cv = CharacterVoice(name='T', engine='truvoice', voice=v['id'], effect='hoarse', breathiness=1.0,
                            params={'voice_gain': vg, 'aspiration': a})
        r = BACKEND.level_report(cv)
        row.append('a%d:%s' % (a, '%.1f' % r['peak_db'] if r['ok'] else 'C%d' % r['clipped']))
    print('%-16s' % v['id'], ' '.join(row), flush=True)
print('DONE')
