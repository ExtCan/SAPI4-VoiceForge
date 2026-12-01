"""Parse the engine dumps (corpus/pros_<voice>.json) into Word lists + prosody targets."""
import json, os, re, collections
from voiceforge.ms.frontend import Word

HERE = os.path.dirname(os.path.abspath(__file__))
BS = chr(92)
PUN = set('.,;:!?')


def token_info(text):
    """char offset -> (core text, trailing punct) for every whitespace token."""
    out = {}
    for m in re.finditer(r'\S+', text):
        tok = m.group()
        core = tok.strip("'\"()[]{}")
        tail = ''
        while core and core[-1] in PUN:
            tail = core[-1] + tail if not tail else tail
            core = core[:-1]
        p = ''
        for c in tail:
            p = c if not p else p
        # strongest punctuation of the tail
        rank = {'?': 0, '!': 1, '.': 2, ';': 3, ':': 4, ',': 5}
        p = min(tail, key=lambda c: rank.get(c, 9)) if tail else ''
        out[m.start()] = (core.strip("'\"").lower(), p)
    return out


def parse(entry):
    """-> dict(words=[Word], junc=[tuple of SIL durations] (len(words)+1: before word 0 ... after
    last), d=[[d per phone]], f0=[[f0 per phone]], tok=[token start offset per word])."""
    ti = token_info(entry['text'])
    recs = entry['recs'][0]
    words, d, f0, tok = [], [], [], []
    junc = [[]]
    cur_tok = None
    cur = None
    for nm, dd, ff, _ in recs:
        if nm.startswith(BS + 'Wrd='):
            cur_tok = int(nm[5:-1]) // 2
            continue
        if nm.startswith(BS):
            continue
        if nm == '#':
            cur = None
            continue
        if nm == 'SIL':
            junc[-1].append(round(dd, 4))
            cur = None
            continue
        if cur is None:
            core, p = ti.get(cur_tok, ('', ''))
            cur = Word([], core, '', 'engine', cur_tok if cur_tok is not None else -1)
            words.append(cur); d.append([]); f0.append([]); tok.append(cur_tok)
            junc.append([])
        cur.phones.append(nm); d[-1].append(dd); f0[-1].append(ff)
    # punctuation on the last engine word of each token
    for i, w in enumerate(words):
        last = i + 1 == len(words) or tok[i + 1] != tok[i]
        if last:
            w.punct = ti.get(tok[i], ('', ''))[1]
    return dict(words=words, junc=[tuple(j) for j in junc], d=d, f0=f0, tok=tok)


def load(voice='sam'):
    data = json.load(open(os.path.join(HERE, 'corpus', 'pros_%s.json' % voice), encoding='utf-8'))
    return [dict(parse(e), text=e['text'], segs=e['segs'][0]) for e in data]


if __name__ == '__main__':
    ds = load()
    lab = collections.Counter()
    bypunct = collections.defaultdict(collections.Counter)
    for s in ds:
        for i, j in enumerate(s['junc']):
            if i == 0:
                bypunct['<start>'][j] += 1
            elif i == len(s['words']):
                bypunct['<end>' + s['words'][-1].punct][j] += 1
            else:
                bypunct[s['words'][i - 1].punct or '-none-'][j] += 1
    for k, v in bypunct.items():
        print(repr(k), v.most_common(8))
    # d rule check: final rhyme lengthening
    dc = collections.Counter()
    for s in ds:
        for i, w in enumerate(s['words']):
            after = s['junc'][i + 1]
            vs = [k for k, p in enumerate(w.phones) if p[-1] in '01']
            lastv = vs[-1] if vs else 0
            for k, dd in enumerate(s['d'][i]):
                dc[(after, k >= lastv, round(dd, 2))] += 1
    for k, v in sorted(dc.items(), key=lambda x: -x[1])[:25]:
        print(k, v)
