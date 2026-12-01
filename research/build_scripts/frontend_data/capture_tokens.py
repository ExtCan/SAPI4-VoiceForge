"""Capture the engine's phones for arbitrary tokens (numbers, ordinals, years, letters,
abbreviations). Usage: capture_tokens.py OUT.json TOKENFILE. Tokens are rendered space-separated
in batches; each token's phones are recovered from its Wrd tag; '#' marks engine word splits."""
import json, os, sys, time
from concurrent.futures import ThreadPoolExecutor
from voiceforge.engines import sapi4
from voiceforge import paths
BS = chr(92)
out_path, src = sys.argv[1], sys.argv[2]
sep = sys.argv[3] if len(sys.argv) > 3 else ' '
toks = [t for t in open(src, encoding='utf-8').read().split('\n') if t]
vf = paths.stock_ms_voice('sam')


def run(batch):
    text = ''
    starts = {}
    for w in batch:
        if text:
            text += sep
        starts[2 * len(text)] = w
        text += w
    text += ' .'
    r = sapi4.render(text, voice_file=vf, dump_segments=True)
    res = {}
    cur = None
    for utt in r.segments.utterances:
        for rec in utt:
            nm = rec['name']
            if nm.startswith(BS + 'Wrd='):
                cur = starts.get(int(nm[5:-1]))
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
out = {}
B = 60
with ThreadPoolExecutor(4) as ex:
    for res in ex.map(run, [toks[i:i + B] for i in range(0, len(toks), B)]):
        out.update(res)
json.dump(out, open(out_path, 'w', encoding='utf-8'), indent=0, sort_keys=True)
print('tokens', len(toks), 'captured', len(out), '%.0fs' % (time.time() - t0))
