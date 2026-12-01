"""Build voiceforge/ms/data/ (lexicon, LTS model, number/letter/abbreviation tables) from the
engine captures in corpus/. Prints sizes only."""
import gzip, json, os, sys, time
from voiceforge.ms import frontend as F

HERE = os.path.dirname(os.path.abspath(__file__))
C = os.path.join(HERE, 'corpus')
OUT = F.DATA_DIR
os.makedirs(OUT, exist_ok=True)
lex_raw = json.load(open(os.path.join(C, 'lex_raw.json'), encoding='utf-8'))
order = [l.split('\t')[0] for l in open(os.path.join(C, 'vocab.tsv'), encoding='utf-8')]
rank = {w: i for i, w in enumerate(order)}
words = sorted((w for w, p in lex_raw.items() if p), key=lambda w: (rank.get(w, 1 << 30), w))
with gzip.open(os.path.join(OUT, 'lexicon.tsv.gz'), 'wt', encoding='utf-8', newline='\n', compresslevel=9) as f:
    f.write('; voiceforge engine-derived lexicon: word<TAB>phones, most frequent first (sapi4render --dump-segments, stock Sam)\n')
    for w in words:
        f.write('%s\t%s\n' % (w, lex_raw[w]))
num = json.load(open(os.path.join(C, 'num_raw.json'), encoding='utf-8'))
num.update(json.load(open(os.path.join(C, 'num_carrier.json'), encoding='utf-8')))   # one render per token (reliable)
def strip_one(s):
    assert s.startswith('W AH1 N '), s
    return s[len('W AH1 N '):]
abbr = json.load(open(os.path.join(C, 'abbr_tokens.json'), encoding='utf-8'))
tables = {
    'format': 'voiceforge.frontend_tables/1',
    'source': 'msttssyn.dll 4.0.4.2512 front end, captured with sapi4render --dump-segments (stock Sam)',
    'cardinal': [num[str(n)] for n in range(1000)],
    'ordinal': [num['%d%s' % (n, 'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th'))] for n in range(1000)],
    'year': {str(y): num[str(y)] for y in range(1000, 2100)},
    'scale': {'thousand': strip_one(num['1,000']), 'million': strip_one(num['1,000,000']),
              'billion': strip_one(num['1,000,000,000']), 'trillion': strip_one(num['1,000,000,000,000'])},
    'letters': json.load(open(os.path.join(C, 'letters.json'), encoding='utf-8')),
    'abbrev': {k.lower(): v for k, v in abbr.items() if k.endswith('.')},
    'words': json.load(open(os.path.join(C, 'special_words.json'), encoding='utf-8')),
}
with gzip.open(os.path.join(OUT, 'frontend_tables.json.gz'), 'wt', encoding='utf-8', compresslevel=9) as f:
    json.dump(tables, f, separators=(',', ':'), sort_keys=True)
train = {w: p.split() for w, p in lex_raw.items() if p and '#' not in p}
extra = json.load(open(os.path.join(C, 'lex_extra.json'), encoding='utf-8'))
for w, p in extra.items():
    if p and '#' not in p:
        train.setdefault(w, p.split())
t0 = time.time()
model = F.train_lts(train)
with gzip.open(os.path.join(OUT, 'lts.json.gz'), 'wt', encoding='utf-8', compresslevel=9) as f:
    json.dump(model.to_json(), f, separators=(',', ':'))
for fn in sorted(os.listdir(OUT)):
    print(fn, os.path.getsize(os.path.join(OUT, fn)))
print('lexicon', len(words), 'lts train words', len(train), 'nodes', model.n_nodes(), 'classes', len(model.classes), '%.0fs' % (time.time() - t0))
