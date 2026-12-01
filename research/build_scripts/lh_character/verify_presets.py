"""Build + render every TTS3000 preset in every language; report level/clipping/F0 stats."""
import json, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__)))
import numpy as np
import f0stat
from voiceforge import character as C
from voiceforge.lh import backend as B
DEMO = r'G:\MS Agent Beginner Pack V2\Voices\Decompiled\demo\L1'
be = C.get_backend('tts3000')
rows = []
langs = sys.argv[1:] or be.available()['languages']
for lang in langs:
    for p in be.presets(lang):
        cv = p['character']
        t = time.time()
        try:
            pcm, rate = C.preview(cv, C.default_text(cv))
            dll, rep = be.voice_dll(cv)
            st = dict(ok=True, secs=round(time.time() - t, 1), n=len(pcm),
                      rms=round(B._active_rms(pcm, rate)), clip=round(100 * float((np.abs(pcm) >= 32000).mean()), 3),
                      level_db=rep.get('level_match_db'), warnings=rep.get('warnings'))
            f = f0stat.f0track(pcm)
            if len(f):
                s = 12 * np.log2(f / np.median(f))
                st.update(f0=round(float(np.median(f))), iqr_st=round(float(np.percentile(s, 75) - np.percentile(s, 25)), 2))
            if lang in ('eng', 'ged', 'frf'):
                B.TTS3000Backend  # noqa
                from voiceforge.engines.lhharness import _write_wav
                _write_wav(os.path.join(DEMO, 'preset_%s_%s.wav' % (lang, p['id'].split('/')[1])), pcm, rate)
        except Exception as e:
            st = dict(ok=False, error='%s: %s' % (type(e).__name__, e))
        rows.append(dict(id=p['id'], voice=cv.voice, **st))
        print(json.dumps(rows[-1]), flush=True)
out = os.path.join(DEMO, 'preset_verification_%s.json' % '_'.join(langs))
json.dump(rows, open(out, 'w'), indent=1)
print('ok', sum(r['ok'] for r in rows), 'of', len(rows))
