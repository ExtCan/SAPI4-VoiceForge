"""Capture engine pronunciations for the harvested vocabulary (Sam's front end; the records are
voice-independent). Writes corpus/lex_raw.json {word: 'PH PH # PH ...'}. Prints counts only."""
import json, os, re, sys, time
from concurrent.futures import ThreadPoolExecutor
from voiceforge.engines import sapi4
from voiceforge import paths

HERE = os.path.dirname(os.path.abspath(__file__))
BS = chr(92)
N = int(sys.argv[1]) if len(sys.argv) > 1 else 9000
SRC = sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, 'corpus', 'vocab.tsv')
OUTN = sys.argv[3] if len(sys.argv) > 3 else 'lex_raw.json'
BATCH = 120
vocab = []
for line in open(SRC, encoding='utf-8'):
    w = line.strip().split()[0] if line.strip() else ''
    if re.fullmatch(r"[a-z]+(?:'[a-z]+)?", w) and re.search('[aeiouy]', w):
        vocab.append(w)
    elif w in ('a', 'i'):
        vocab.append(w)
vocab = vocab[:N]
out_path = os.path.join(HERE, 'corpus', OUTN)
lex = json.load(open(out_path, encoding='utf-8')) if os.path.exists(out_path) else {}
todo = [w for w in vocab if w not in lex]
vf = paths.stock_ms_voice('sam')


def run(batch):
    text = ''
    starts = {}
    for w in batch:
        if text:
            text += ' '
        starts[2 * len(text)] = w
        text += w
    text += '.'
    r = sapi4.render(text, voice_file=vf, dump_segments=True)
    res = {}
    cur = None
    for utt in r.segments.utterances:
        for rec in utt:
            nm = rec['name']
            if nm.startswith(BS + 'Wrd='):
                off = int(nm[5:-1])
                cur = starts.get(off)
                if cur is not None:
                    res.setdefault(cur, [])
            elif nm.startswith(BS) or nm == 'SIL':
                continue
            elif nm == '#':
                if cur is not None and res[cur] and res[cur][-1] != '#':
                    res[cur].append('#')
            elif cur is not None:
                res[cur].append(nm)
    return {w: ' '.join(p).strip(' #') for w, p in res.items()}


t0 = time.time()
batches = [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)]
with ThreadPoolExecutor(4) as ex:
    for i, res in enumerate(ex.map(run, batches)):
        lex.update(res)
missing = [w for w in vocab if w not in lex]
json.dump(lex, open(out_path, 'w', encoding='utf-8'), indent=0, sort_keys=True)
print('words', len(vocab), 'captured', len(lex), 'missing', len(missing), 'renders', len(batches), '%.0fs' % (time.time() - t0))
