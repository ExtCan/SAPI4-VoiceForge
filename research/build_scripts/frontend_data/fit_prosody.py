"""Fit the prosody model on engine dumps (train: first 1000 sentences), report on held-out (last 200)."""
import gzip, json, os, sys, time, math
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import corpus_parse as C
from voiceforge.ms import MSVoice, prosody as P
from voiceforge.ms.frontend import DATA_DIR

args = dict(a.split('=') for a in sys.argv[1:] if '=' in a)
ds = C.load('sam')
train, test = ds[:1000], ds[1000:]
t0 = time.time()
kw = dict(n_trees_f0=int(args.get('nt', 150)), max_depth_f0=int(args.get('df0', 6)), min_leaf_f0=int(args.get('lf0', 20)),
          max_depth_break=int(args.get('db', 10)), min_leaf_break=int(args.get('lb', 10)), f0_on_predicted_breaks=bool(int(args.get('pb', 0))))
mdl = P.fit(train, **kw)
mdl['fit'] = dict(kw, train_utterances=len(train), test_utterances=len(test))
print('fit %.0fs' % (time.time() - t0), 'f0 trees', len(mdl['f0_model']['trees']),
      'break leaves', sum(1 for f in mdl['break_tree']['feat'] if f < 0))
v = MSVoice.stock('sam')
for name, items in (('train', train[:200]), ('test', test)):
    r = P.evaluate(v, items, mdl)
    print(name, {k: (round(x, 4) if isinstance(x, float) else x) for k, x in r.items()})
if 'save' in sys.argv:
    with gzip.open(os.path.join(DATA_DIR, 'prosody_model.json.gz'), 'wt', encoding='utf-8', compresslevel=9) as f:
        json.dump(mdl, f, separators=(',', ':'))
    print('saved', os.path.getsize(os.path.join(DATA_DIR, 'prosody_model.json.gz')))
