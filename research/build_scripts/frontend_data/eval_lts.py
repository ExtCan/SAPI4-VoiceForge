"""Held-out evaluation of the letter-to-sound rules (package train_lts) against the engine."""
import json, os, sys, zlib, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from voiceforge.ms import frontend as F
from lts_train import lev
HERE = os.path.dirname(os.path.abspath(__file__))
raw = json.load(open(os.path.join(HERE, 'corpus', 'lex_raw.json'), encoding='utf-8'))
ext = json.load(open(os.path.join(HERE, 'corpus', 'lex_extra.json'), encoding='utf-8'))
allw = {w: p.split() for d in (raw, ext) for w, p in d.items() if p and '#' not in p}
held = lambda w: zlib.crc32(w.encode()) % 10 == 0
train = {w: p for w, p in allw.items() if not held(w)}
t0 = time.time()
m = F.train_lts(train)
res = {'train_words': len(train), 'nodes': m.n_nodes(), 'train_s': round(time.time() - t0, 1)}
lx_full = F.lexicon()
for name, words in (('corpus_vocab_heldout', [w for w in raw if held(w) and w in allw]),
                    ('dictionary_stems_heldout', [w for w in ext if held(w) and w in allw])):
    ok = ok_ns = err = n = 0
    strip = lambda q: [x.rstrip('01') for x in q]
    for w in words:
        p = m.predict(w); r = allw[w]
        ok += p == r; ok_ns += strip(p) == strip(r); err += lev(p, r); n += len(r)
    res[name] = {'words': len(words), 'word_acc': round(ok / len(words), 4), 'word_acc_ignoring_stress': round(ok_ns / len(words), 4),
                 'phone_error_rate': round(err / n, 4)}
# the shipped model (trained on everything) reproduces its training data?
full = F.lts_model()
words = sorted(allw)[::20]
res['shipped_model_on_training_words_acc'] = round(sum(full.predict(w) == allw[w] for w in words) / len(words), 4)
res['shipped_lexicon_entries'] = len(lx_full)
print(json.dumps(res, indent=1))
json.dump(res, open(os.path.join(HERE, 'eval_lts.json'), 'w'), indent=1)
