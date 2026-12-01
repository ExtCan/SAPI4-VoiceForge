"""After the fix: level_report of every voice x effect / breathiness on the calibration sentences."""
from h import *  # noqa: F401,F403
from voiceforge.character import CharacterVoice
from voiceforge.tv.backend import BACKEND

CONFIGS = [('whisper', 0.0), ('hoarse', 0.0), ('hoarse', 0.5), ('hoarse', 1.0), (None, 0.5), (None, 1.0),
           ('robot', 0.0), ('whisper', 1.0)]
worst = []
for v in BACKEND.voices():
    row = []
    for eff, b in CONFIGS:
        cv = CharacterVoice(name='V', engine='truvoice', voice=v['id'], effect=eff, breathiness=b)
        r = BACKEND.level_report(cv)
        row.append('%s/%g:%s' % (eff, b, '%.1f' % r['peak_db'] if r['ok'] else 'C%d' % r['clipped']))
        if not r['ok']:
            worst.append((v['id'], eff, b, r['clipped']))
    print('%-16s' % v['id'], ' '.join(row), flush=True)
print('CLIPPING:', worst)
