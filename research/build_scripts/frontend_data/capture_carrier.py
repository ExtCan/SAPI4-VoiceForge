"""Capture each token in its own render inside a carrier sentence 'The value is TOKEN today.'
Usage: capture_carrier.py OUT.json TOKENFILE"""
import json, sys, time
from concurrent.futures import ThreadPoolExecutor
from voiceforge.engines import sapi4
from voiceforge import paths
BS = chr(92)
out_path, src = sys.argv[1], sys.argv[2]
toks = [t for t in open(src, encoding='utf-8').read().split('\n') if t]
vf = paths.stock_ms_voice('sam')
PRE = 'The value is '


def run(tok):
    text = PRE + tok + ' today.'
    r = sapi4.render(text, voice_file=vf, dump_segments=True)
    start = 2 * len(PRE)
    end = 2 * (len(PRE) + len(tok) + 1)
    res, on = [], False
    for utt in r.segments.utterances:
        for rec in utt:
            nm = rec['name']
            if nm.startswith(BS + 'Wrd='):
                off = int(nm[5:-1])
                on = start <= off < end
            elif nm.startswith(BS) or nm == 'SIL':
                continue
            elif nm == '#':
                if on and res and res[-1] != '#':
                    res.append('#')
            elif on:
                res.append(nm)
    return tok, ' '.join(res).strip(' #')


t0 = time.time()
with ThreadPoolExecutor(6) as ex:
    out = dict(ex.map(run, toks))
json.dump(out, open(out_path, 'w', encoding='utf-8'), indent=0, sort_keys=True)
print('tokens', len(toks), 'captured', len(out), '%.0fs' % (time.time() - t0))
