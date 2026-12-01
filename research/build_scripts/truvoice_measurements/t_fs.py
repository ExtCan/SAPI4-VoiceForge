"""Peak level vs formant shift: noise (whisper at aspiration 18) and voicing (plain voice)."""
from h import *  # noqa: F401,F403
from voiceforge.character import CharacterVoice
from voiceforge.tv.backend import BACKEND, CALIBRATION_TEXTS

TX = CALIBRATION_TEXTS[:3]
for voice in ('Adult Male #1', 'Adult Male #3', 'Adult Male #5', 'Adult Male #8', 'Adult Female #1'):
    row = []
    for kind in ('noise', 'voice'):
        base = None
        vals = []
        for fs in (0.88, 1.0, 1.08, 1.15):
            lim = BACKEND._limits([v['id'] for v in BACKEND.voices()].index(voice))['formant_shift']
            if not lim[0] <= fs <= lim[1]:
                vals.append('fs%.2f:-' % fs)
                continue
            params = {'aspiration': 18} if kind == 'noise' else {}
            cv = CharacterVoice(name='X', engine='truvoice', voice=voice, formant_shift=fs,
                                effect='whisper' if kind == 'noise' else None, params=params)
            r = BACKEND.level_report(cv, TX)
            vals.append('fs%.2f:%.1f%s' % (fs, r['peak_db'], '' if r['ok'] else 'C'))
        row.append(kind + ' ' + ' '.join(vals))
    print('%-16s' % voice, ' | '.join(row), flush=True)
