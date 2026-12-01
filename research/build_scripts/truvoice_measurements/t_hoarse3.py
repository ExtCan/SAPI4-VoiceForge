"""Hoarse on loud voices: is it jitter, shimmer or level? (5 calibration sentences)"""
import sys

from h import *  # noqa: F401,F403
from voiceforge.character import CharacterVoice
from voiceforge.tv.backend import BACKEND

voices = sys.argv[1:] or ['Adult Male #3']
for voice in voices:
    st = E.stock_params(BACKEND.voices()[[v['id'] for v in BACKEND.voices()].index(voice)]['slot'])
    row = []
    for label, extra in (('j9 s0', {'shimmer': 0}), ('j0 s8', {'jitter': 0}), ('j9 s4', {'shimmer': 4}),
                         ('vg-3', {'voice_gain': int(st['voice_gain'] * 0.708)}),
                         ('vg-6', {'voice_gain': int(st['voice_gain'] * 0.5)}),
                         ('j6 s5 vg-3', {'jitter': 6, 'shimmer': 5, 'voice_gain': int(st['voice_gain'] * 0.708)})):
        cv = CharacterVoice(name='H', engine='truvoice', voice=voice, effect='hoarse', params=extra)
        r = BACKEND.level_report(cv)
        row.append('%s:%s' % (label, '%.1f' % r['peak_db'] if r['ok'] else 'C%d' % r['clipped']))
    print(voice, ' | '.join(row), flush=True)
