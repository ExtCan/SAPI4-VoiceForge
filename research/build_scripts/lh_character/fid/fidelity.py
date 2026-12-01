"""Fidelity check: lhtext direct route vs the installed TTS3000 through SAPI 4 (sapi4render)."""
import json, os, sys, subprocess, tempfile, wave
import numpy as np
from voiceforge import paths
from voiceforge.engines import lhharness as H
from voiceforge.lh import runtime as R

SENT = {
 'eng': ['Hello world.', 'This is a short test of the new voice.', 'It costs 42 pounds, on the 3rd of May.'],
 'ged': ['Guten Tag, wie geht es Ihnen?', 'Das ist ein kurzer Test der Stimme.', 'Es kostet 42 Euro.'],
 'frf': ['Bonjour, comment allez-vous?', 'Ceci est un petit essai de la voix.', 'Il y a 42 chats.'],
 'spe': ['Hola, buenos dias.', 'Esta es una prueba corta de la voz.', 'Tengo 42 libros.'],
 'iti': ['Buongiorno a tutti.', 'Questa e una breve prova della voce.', 'Ho 42 anni.'],
 'dun': ['Goedemorgen allemaal.', 'Dit is een korte test van de stem.', 'Ik heb 42 boeken.'],
 'rur': ['\u041f\u0440\u0438\u0432\u0435\u0442.', 'Hello.'],
 'kok': ['\uc548\ub155\ud558\uc138\uc694.'],
 'jpj': ['\u3053\u3093\u306b\u3061\u306f\u3002'],
}
S = paths.tool_exe('sapi4render', build=False)
def sapi(clsid, text):
    with tempfile.TemporaryDirectory() as t:
        tf = os.path.join(t, 't.txt'); open(tf, 'w', encoding='utf-8').write(text)
        out = os.path.join(t, 'o.wav')
        r = subprocess.run([S, 'render', '--voice', clsid, '--text-file', tf, '--out', out], capture_output=True, timeout=120)
        if r.returncode: return None, r.stderr.decode('utf-8','replace')[-200:]
        with wave.open(out) as w: return np.frombuffer(w.readframes(w.getnframes()), '<i2').copy(), w.getframerate()
langs = sys.argv[1:] or list(SENT)
res = []
for code in langs:
    li = R.LANGUAGES[code]
    for g in ('male', 'female'):
        for text in SENT[code]:
            d = H.render_text_direct(text, code, g)
            s, sr = sapi(li.clsid(1 if g == 'male' else 0), text)
            if s is None:
                res.append((code, g, text, 'sapi-failed', sr)); continue
            n = min(len(s), len(d.pcm))
            same = len(s) == len(d.pcm) and (s == d.pcm).all()
            diff = int(np.abs(s[:n].astype(int) - d.pcm[:n]).max()) if n else -1
            res.append((code, g, text.encode('ascii','replace').decode(), 'IDENTICAL' if same else 'differ', '%d/%d maxdiff %d' % (len(d.pcm), len(s), diff)))
for r in res: print(*r)
print('identical', sum(r[3] == 'IDENTICAL' for r in res), 'of', len(res))
json.dump([dict(lang=r[0], gender=r[1], text=r[2], result=r[3], detail=r[4]) for r in res],
          open(r'G:\MS Agent Beginner Pack V2\Voices\Decompiled\demo\L1	ext_route_fidelity.json', 'w'), indent=1)
