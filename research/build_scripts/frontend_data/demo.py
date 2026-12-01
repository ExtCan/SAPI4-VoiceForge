"""Demo WAVs for B2: engine / hybrid / python renders of the same text per voice and variant."""
import os, json
import numpy as np
from voiceforge import wavio
from voiceforge.ms import MSVoice, pipeline as PL
OUT = r'G:\MS Agent Beginner Pack V2\Voices\Decompiled\demo\B2'
os.makedirs(OUT, exist_ok=True)
text = ('Hello! I am speaking with a voice from 1999. Today is March 3rd, and it costs $4.99 at 3:45 PM. '
        'Can you tell which version is the original engine?')
log = []
for vn, var in (('sam', None), ('mary', None), ('mike', None), ('mary', 'Mary in Hall'), ('mike', 'RoboSoft One'), ('sam', 'Sam Whisper')):
    v = MSVoice.stock(vn)
    tag = vn + ('' if var is None else '_' + var.replace(' ', '_').lower())
    res = {}
    for eng in ('engine', 'hybrid', 'python'):
        r = PL.synthesize(v, text, engine=eng, variant=var)
        wavio.write_wav(os.path.join(OUT, '%s_%s.wav' % (tag, eng)), r.pcm, r.rate)
        res[eng] = r
    log.append({'voice': vn, 'variant': var, 'samples': {k: len(r.pcm) for k, r in res.items()},
                'hybrid_equals_engine': bool(np.array_equal(res['engine'].pcm, res['hybrid'].pcm))})
for rate, pitch in ((1.5, 1.0), (0.7, 1.0), (1.0, 1.4), (1.0, 0.7)):
    r = PL.synthesize('mike', text, engine='python', rate=rate, pitch=pitch)
    wavio.write_wav(os.path.join(OUT, 'mike_python_rate%.1f_pitch%.1f.wav' % (rate, pitch)), r.pcm, r.rate)
json.dump({'text': text, 'renders': log}, open(os.path.join(OUT, 'README_B2.json'), 'w'), indent=1)
tot = sum(os.path.getsize(os.path.join(OUT, f)) for f in os.listdir(OUT))
print(json.dumps(log), 'MB %.1f' % (tot / 1e6))
