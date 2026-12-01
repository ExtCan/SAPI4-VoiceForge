"""End-to-end evaluation of the offline front end + prosody against the real engine.
Sets: A = held-out corpus sentences (1000..1199, Python docs, words mostly in the lexicon);
B = numpy docstring sentences (a text source NOT used for the lexicon harvest);
C = generated normalisation cases (numbers, ordinals, years, money, times, percent, decimals).
Writes eval_full.json; prints summaries only."""
import ast, json, os, random, re, sys, difflib, math
from concurrent.futures import ThreadPoolExecutor
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from voiceforge.engines import sapi4
from voiceforge import paths
from voiceforge.ms import MSVoice, frontend as F, prosody as P
from voiceforge.ms.cart import rewrite_names
HERE = os.path.dirname(os.path.abspath(__file__))
BS = chr(92)


def lev(a, b):
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[-1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def numpy_sentences(n=200):
    import numpy as _np
    root = os.path.dirname(_np.__file__)
    out = []
    for dp, dn, fn in os.walk(root):
        for f in fn:
            if not f.endswith('.py') or 'test' in dp:
                continue
            try:
                tree = ast.parse(open(os.path.join(dp, f), encoding='utf-8').read())
            except Exception:
                continue
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.Module)):
                    d = ast.get_docstring(node)
                    if not d:
                        continue
                    d = re.sub(r'\s+', ' ', d)
                    for s in re.split(r'(?<=[.?!])\s+', d):
                        if 5 <= len(s.split()) <= 20 and re.fullmatch(r"[A-Z][A-Za-z ,;:'\-]*[a-z][.?!]", s):
                            out.append(s)
    out = sorted(set(out))
    random.Random(3).shuffle(out)
    return out[:n]


def norm_cases(n=150):
    rng = random.Random(9)
    toks = []
    for _ in range(n):
        k = rng.randrange(9)
        if k == 0: toks.append(str(rng.randrange(0, 1000)))
        elif k == 1: toks.append('{:,}'.format(rng.randrange(1000, 10 ** 9)))
        elif k == 2: toks.append(str(rng.randrange(1000, 2100)))
        elif k == 3:
            x = rng.randrange(1, 300); toks.append('%d%s' % (x, 'th' if 10 <= x % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(x % 10, 'th')))
        elif k == 4: toks.append('$%d.%02d' % (rng.randrange(0, 500), rng.randrange(0, 100)))
        elif k == 5: toks.append('%d:%02d' % (rng.randrange(1, 13), rng.randrange(0, 60)))
        elif k == 6: toks.append('%d%%' % rng.randrange(0, 101))
        elif k == 7: toks.append('%d.%d' % (rng.randrange(0, 100), rng.randrange(0, 1000)))
        else: toks.append('-%d' % rng.randrange(1, 100))
    return ['The value is %s today.' % t for t in toks]


def engine_utts(text):
    r = sapi4.render(text, voice_file=paths.stock_ms_voice('sam'), dump_segments=True)
    recs = [x for u in r.segments.utterances for x in u]
    return recs, r.segments.segments


def phones_of(recs):
    return [x['name'] for x in recs if x['name'] not in ('#', 'SIL') and not x['name'].startswith(BS)]


def run_set(name, sents, voices):
    with ThreadPoolExecutor(6) as ex:
        eng = list(ex.map(engine_utts, sents))
    tot_err = tot_n = exact = 0
    src = {}
    oov = 0; nwords = 0
    per_voice = {vn: dict(dur=[], f0=[], unit_ok=0, unit_n=0, total=[]) for vn in voices}
    vo = {vn: MSVoice.stock(vn) for vn in voices}
    for s, (recs, esegs) in zip(sents, eng):
        ws = F.text_to_phones(s)
        for w in ws:
            src[w.source] = src.get(w.source, 0) + 1
        mine = rewrite_names([p for w in ws for p in w.phones])
        ref = rewrite_names(phones_of(recs))
        e = lev(mine, ref)
        tot_err += e; tot_n += len(ref); exact += e == 0
        for vn in voices:
            v = vo[vn]
            segs = P.plan(v, ws)
            # engine segments of this voice: rebuild exactly from the (voice-independent) records
            fac = P.pitch_factor(v.base_pitch_hz)
            erecs = [dict(x, f0=[x['f0'][0] * fac]) if x.get('f0') else x for x in recs]
            utts = []
            cur = []
            # records per utterance were concatenated; rebuild per engine utterance via SIL END_PAUSE marks
            es = P.segments_from_records(v, erecs) if vn != 'sam' else None
            if vn == 'sam':
                es = [__import__('voiceforge.ms.synth', fromlist=['Segment']).Segment(x.unit, x.dur, x.t, x.f0, x.amp, x.name) for x in esegs]
            a = [x for x in es if x.unit]
            b = [x for x in segs if x.unit]
            sm = difflib.SequenceMatcher(None, [x.name for x in a], [x.name for x in b], autojunk=False)
            pv = per_voice[vn]
            for tag, i1, i2, j1, j2 in sm.get_opcodes():
                if tag != 'equal':
                    continue
                for x, y in zip(a[i1:i2], b[j1:j2]):
                    pv['dur'].append(abs(x.dur - y.dur) * 1000)
                    pv['f0'].append(12 * math.log2(max(1, y.f0[-1]) / max(1, x.f0[-1])))
                    pv['unit_n'] += 1; pv['unit_ok'] += x.unit == y.unit
            pv['total'].append(sum(y.dur for y in segs) / max(1e-6, sum(x.dur for x in es)))
    res = {'sentences': len(sents), 'phone_error_rate': tot_err / max(1, tot_n), 'sentence_exact': exact / len(sents),
           'word_sources': src}
    for vn, pv in per_voice.items():
        res[vn] = {'matched_segments': pv['unit_n'], 'unit_agreement': pv['unit_ok'] / max(1, pv['unit_n']),
                   'duration_mae_ms': float(np.mean(pv['dur'])), 'f0_rmse_semitones': float(np.sqrt(np.mean(np.square(pv['f0'])))),
                   'total_duration_ratio_mean': float(np.mean(pv['total'])), 'total_duration_ratio_sd': float(np.std(pv['total']))}
    print(name, json.dumps({k: (round(v, 4) if isinstance(v, float) else v) for k, v in res.items() if not isinstance(v, dict)}))
    for vn in voices:
        print('  ', vn, {k: round(v, 4) if isinstance(v, float) else v for k, v in res[vn].items()})
    return res


corpus = [l for l in open(os.path.join(HERE, 'corpus', 'sentences.txt'), encoding='utf-8').read().splitlines() if l]
# the capture applied the same '?'/'!' substitution; recompute it
rng = random.Random(11)
held = []
for i, s in enumerate(corpus[:1200]):
    x = rng.random()
    s2 = s[:-1] + '?' if x < 0.15 else (s[:-1] + '!' if x < 0.22 else s)
    if i >= 1000:
        held.append(s2)
sel = sys.argv[1] if len(sys.argv) > 1 else 'ABC'
fn = os.path.join(HERE, 'eval_full.json')
out = json.load(open(fn)) if os.path.exists(fn) else {}
if 'A' in sel: out['A_corpus_heldout'] = run_set('A', held, ('sam', 'mary', 'mike'))
if 'B' in sel: out['B_numpy_docs'] = run_set('B', numpy_sentences(), ('sam',))
if 'C' in sel: out['C_normalisation'] = run_set('C', norm_cases(), ('sam',))
json.dump(out, open(fn, 'w'), indent=1)
