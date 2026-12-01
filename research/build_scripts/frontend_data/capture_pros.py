"""Render the sentence corpus with the real engine and keep the front-end records + segments.
Writes corpus/pros_<voice>.json: list of {text, utts: [[rec...]], segs: [[seg...]]}.
rec = [name, d, f0 or None, word_index or -1]; seg = [name, unit, dur, t, f0, amp, rec_index]."""
import json, os, random, re, sys, time
from concurrent.futures import ThreadPoolExecutor
from voiceforge.engines import sapi4
from voiceforge import paths

HERE = os.path.dirname(os.path.abspath(__file__))
BS = chr(92)
voice = sys.argv[1] if len(sys.argv) > 1 else 'sam'
N = int(sys.argv[2]) if len(sys.argv) > 2 else 1000
sents = [s for s in open(os.path.join(HERE, 'corpus', 'sentences.txt'), encoding='utf-8').read().splitlines() if s][:N]
rng = random.Random(11)
for i, s in enumerate(sents):
    x = rng.random()
    if x < 0.15:
        sents[i] = s[:-1] + '?'
    elif x < 0.22:
        sents[i] = s[:-1] + '!'
extra = os.path.join(HERE, 'corpus', 'extra_sentences.txt')
if os.path.exists(extra):
    sents += [s for s in open(extra, encoding='utf-8').read().splitlines() if s.strip()]
vf = paths.stock_ms_voice(voice)


def run(batch):
    text = ''
    owner = {}             # utf-16 byte offset -> (sentence idx, word idx)
    for si, s in batch:
        if text:
            text += ' '
        pos = len(text)
        for wi, m in enumerate(re.finditer(r'\S+', s)):
            owner[2 * (pos + m.start())] = (si, wi)
        text += s
    r = sapi4.render(text, voice_file=vf, dump_segments=True)
    out = {si: {'text': s, 'recs': [], 'segs': []} for si, s in batch}
    # assign each utterance to the sentence of its first word tag
    seg_by_utt = {}
    for s in r.segments.segments:
        seg_by_utt.setdefault(s.utt, []).append(s)
    for ui, utt in enumerate(r.segments.utterances):
        si = None
        cur_w = -1
        recs = []
        for rec in utt:
            nm = rec['name']
            if nm.startswith(BS + 'Wrd='):
                o = owner.get(int(nm[5:-1]))
                if o is not None:
                    if si is None:
                        si = o[0]
                    cur_w = o[1] if o[0] == si else cur_w
            f0 = rec.get('f0') or None
            recs.append([nm, rec.get('d'), f0[0] if f0 else None, cur_w])
        if si is None:
            si = batch[0][0] if not out[batch[0][0]]['recs'] else max(k for k in out if out[k]['recs'])
        segs = [[s.name, s.unit, s.dur, list(s.t), list(s.f0), list(s.amp), s.pos, s.word] for s in seg_by_utt.get(ui, [])]
        out[si]['recs'].append(recs)
        out[si]['segs'].append(segs)
    return list(out.values())


t0 = time.time()
idx = list(enumerate(sents))
batches = [idx[i:i + 1] for i in range(0, len(idx), 1)]
res = []
with ThreadPoolExecutor(6) as ex:
    for part in ex.map(run, batches):
        res.extend(part)
json.dump(res, open(os.path.join(HERE, 'corpus', 'pros_%s.json' % voice), 'w', encoding='utf-8'))
nrec = sum(len(u) for r in res for u in r['recs'])
print(voice, 'sentences', len(res), 'utterances', sum(len(r['recs']) for r in res), 'records', nrec, '%.0fs' % (time.time() - t0))
