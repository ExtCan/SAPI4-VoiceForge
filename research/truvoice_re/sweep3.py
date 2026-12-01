import exp, numpy as np, sys
SOA = lambda base, r: base + 4 * r
TEXT = 'Hello, my name is Peter. I am a text to speech voice. Is this really the way it sounds?'
def m(p):
    dll = exp.patched(p) if p else None
    x, sr = exp.render(TEXT, 0, dll)
    t = exp.ac_track(x, sr, 38, 230); v = t[t > 0]
    return dict(dur=len(x) / sr, db=exp.rms_db(x), p10=np.percentile(v, 10), p50=np.median(v), p90=np.percentile(v, 90), hf=exp.hf_noise(x, sr)), x
b, bx = m([])
print('base', {k: round(float(v), 2) for k, v in b.items()})
for name, p in eval(sys.argv[1]):
    r, x = m(p)
    same = len(x) == len(bx) and bool((x == bx).all())
    print('%-14s same=%d ' % (name, same) + ' '.join('%s=%.2f' % (k, v) for k, v in r.items()))
