import os, sys, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import corpus_parse as C
from voiceforge.ms import MSVoice, prosody as P
res = {}
for vn in ('sam', 'mary', 'mike'):
    ds = C.load(vn)
    r = P.evaluate(MSVoice.stock(vn), ds[1000:])
    res[vn] = {k: (round(x, 4) if isinstance(x, float) else x) for k, x in r.items()}
    print(vn, res[vn])
json.dump(res, open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'eval_pros.json'), 'w'), indent=1)
