"""Reproduce: whisper / hoarse / breathiness clipping per stock voice (BACKEND.preview)."""
import sys

from h import *  # noqa: F401,F403
from voiceforge.character import CharacterVoice
from voiceforge.tv.backend import BACKEND, STOCK_MODES

labels = [n.split(',')[0] for n, _ in STOCK_MODES]
CONFIGS = [('whisper', 0.0), ('hoarse', 0.0), ('hoarse', 0.5), ('hoarse', 1.0), (None, 1.0)]
if len(sys.argv) > 1:
    CONFIGS = [(None if a.split('/')[0] == 'none' else a.split('/')[0], float(a.split('/')[1])) for a in sys.argv[1:]]
worst = 0.0
for i, lab in enumerate(labels):
    out = []
    for eff, b in CONFIGS:
        cv = CharacterVoice(name='R', engine='truvoice', voice=lab, effect=eff, breathiness=b,
                            params={'install_as': 'replace'})
        s = BACKEND.settings(cv)
        tot = n = 0
        pk = -99.0
        for t in (SENT, T2):
            pcm, rate = BACKEND.preview(cv, t)
            tot += clipped(pcm)
            n += len(pcm)
            pk = max(pk, peak_db(pcm))
        worst = max(worst, 100.0 * tot / n)
        out.append('%s/%g a%d v%d: %d %.1fdB' % (eff, b, s['params']['aspiration'], s['params']['voice_gain'], tot, pk))
    print('%-16s' % lab, ' | '.join(out))
print('worst %.2f%%' % worst)
