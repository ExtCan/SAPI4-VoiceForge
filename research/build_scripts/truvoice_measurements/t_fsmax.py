"""After the F5 bypass rule: plain voices at large head sizes, and the combos that clipped."""
from h import *  # noqa: F401,F403
from voiceforge.character import CharacterVoice
from voiceforge.tv.backend import BACKEND, CALIBRATION_TEXTS

TX = CALIBRATION_TEXTS
for v in BACKEND.voices():
    lo, hi = BACKEND._limits(v['slot'])['formant_shift']
    row = []
    for fs in (1.1, 1.2, 1.25, 1.3, hi):
        if fs > hi:
            continue
        r = BACKEND.level_report(CharacterVoice(name='X', engine='truvoice', voice=v['id'], formant_shift=fs), TX[:3])
        row.append('%.2f:%s' % (fs, '%.1f' % r['peak_db'] if r['ok'] else 'C%d' % r['clipped']))
    print('%-16s' % v['id'], ' '.join(row), flush=True)
for v, kw in (('Adult Male #3', dict(effect='whisper')), ('Adult Male #3', dict(breathiness=1.0)),
              ('Adult Male #3', dict(effect='robot')), ('Adult Male #8', dict(breathiness=1.0)),
              ('Adult Female #2', dict(effect='whisper')), ('Adult Female #2', dict(effect='hoarse', breathiness=1.0)),
              ('Adult Female #2', dict(breathiness=1.0)), ('Adult Female #2', dict(effect='robot'))):
    k = dict(formant_shift=1.15, pitch_semitones=4.0)
    k.update(kw)
    r = BACKEND.level_report(CharacterVoice(name='X', engine='truvoice', voice=v, **k))
    print(v, kw, '%.1f' % r['peak_db'] if r['ok'] else 'C%d' % r['clipped'], flush=True)
print('DONE')
