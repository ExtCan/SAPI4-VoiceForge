"""Add the engine's date-context month readings to voiceforge/ms/data/frontend_tables.json.gz ('month')."""
import gzip, json, os
from voiceforge.engines import sapi4
from voiceforge import paths
from voiceforge.ms import frontend as F

vce = paths.stock_ms_voice('sam')
months = {}
for m, name in enumerate(F._MONTHS, 1):
    r = sapi4.render('On %d/1/2000.' % m, voice_file=vce, dump_segments=True)
    words, cur = [], []
    for rec in r.segments.utterances[0]:
        n = rec['name']
        if n == '#':
            if cur:
                words.append(cur)
            cur = []
        elif n != 'SIL' and not n.startswith(chr(92)):
            cur.append(n)
    # words: ['AA1 N'], [month], ['F ER1 S T'], ['T UW1 TH AW1 Z AH0 N D']
    assert len(words) == 4 and words[0] == ['AA1', 'N'] and words[2] == ['F', 'ER1', 'S', 'T'], words
    months[name.lower()] = ' '.join(words[1])
p = os.path.join('voiceforge', 'ms', 'data', 'frontend_tables.json.gz')
d = json.loads(gzip.decompress(open(p, 'rb').read()).decode('utf-8'))
d['month'] = months
raw = json.dumps(d, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
with open(p, 'wb') as f:
    f.write(gzip.compress(raw, 9, mtime=0))
print(len(months), months)
