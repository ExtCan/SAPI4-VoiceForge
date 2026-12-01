"""How much level trim (aspiration -T, voice_gain -T dB) does each voice/effect need to stop clipping?"""
import sys

from h import *  # noqa: F401,F403
from voiceforge.character import CharacterVoice
from voiceforge.tv.backend import BACKEND, STOCK_MODES

labels = [n.split(',')[0] for n, _ in STOCK_MODES]
CONFIGS = [('whisper', 0.0), ('hoarse', 0.0), ('hoarse', 1.0), (None, 1.0)]
TEXTS = (SENT, T2)
mode = sys.argv[1] if len(sys.argv) > 1 else 'both'      # both | asp | vg


def peak(params, slot):
    d = BASE.copy()
    d.set_params(slot, params)
    pk, cl = -99.0, 0
    for t in TEXTS:
        pcm, r = render(t, mode=slot, dll=d, pitch=params['base_pitch'], speed=params['base_speed'])
        pk = max(pk, peak_db(pcm))
        cl += clipped(pcm)
    return pk, cl


for i, lab in enumerate(labels):
    row = []
    for eff, b in CONFIGS:
        cv = CharacterVoice(name='R', engine='truvoice', voice=lab, effect=eff, breathiness=b,
                            params={'install_as': 'replace'})
        p0 = BACKEND.settings(cv)['params']
        res = []
        for T in (0, 3, 6):
            p = dict(p0)
            if mode in ('both', 'asp'):
                p['aspiration'] = max(0, p['aspiration'] - T)
            if mode in ('both', 'vg'):
                p['voice_gain'] = int(round(p['voice_gain'] * 10 ** (-T / 20.0)))
            pk, cl = peak(p, i)
            res.append('%d:%s' % (T, ('%.1f' % pk) if not cl else 'C%d' % cl))
        row.append('%s/%g %s' % (eff, b, ' '.join(res)))
    print('%-16s' % lab, ' | '.join(row), flush=True)
