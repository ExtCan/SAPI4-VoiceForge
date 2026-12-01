"""Worst-case slider combos per voice: large head size (+ higher pitch) with each noise effect."""
from h import *  # noqa: F401,F403
from voiceforge.character import CharacterVoice
from voiceforge.tv.backend import BACKEND

bad = []
for v in BACKEND.voices():
    lim = BACKEND._limits(v['slot'])
    fs = min(1.15, lim['formant_shift'][1])
    pt = min(4.0, lim['pitch_semitones'][1])
    row = []
    for kw in (dict(effect='whisper'), dict(effect='hoarse', breathiness=1.0), dict(breathiness=1.0),
               dict(effect='robot'), dict(effect='hoarse', breathiness=0.5, formant_shift=0.88)):
        k = dict(formant_shift=fs, pitch_semitones=pt)
        k.update(kw)
        if not lim['formant_shift'][0] <= k['formant_shift'] <= lim['formant_shift'][1]:
            continue
        r = BACKEND.level_report(CharacterVoice(name='X', engine='truvoice', voice=v['id'], **k))
        lab = '%s/%g' % (kw.get('effect'), kw.get('breathiness', 0))
        row.append('%s:%s' % (lab, '%.1f' % r['peak_db'] if r['ok'] else 'C%d' % r['clipped']))
        if not r['ok']:
            bad.append((v['id'], k, r['clipped']))
    print('%-16s fs %.2f pt %.1f' % (v['id'], fs, pt), ' '.join(row), flush=True)
print('CLIPPING:', bad)
