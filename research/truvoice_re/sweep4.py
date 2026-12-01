import exp, numpy as np, sys
SOA = lambda base, r: base + 4 * r
MODE = int(sys.argv[1])
def m(p):
    dll = exp.patched(p) if p else None
    x, sr = exp.render('Hello, my name is Peter. I am a text to speech voice.', MODE, dll)
    xv, _ = exp.render('ah', MODE, dll)
    F, B = exp.formants_bw(xv, sr)
    return dict(dur=len(x) / sr, db=exp.rms_db(x), F1=F[0], F2=F[1], F3=F[2], F4=F[3], hf=exp.hf_noise(x, sr)), np.concatenate([x, xv])
b, bx = m([])
print('base', {k: round(float(v), 2) for k, v in b.items()})
for name, p in eval(sys.argv[2]):
    r, x = m(p)
    same = len(x) == len(bx) and bool((x == bx).all())
    print('%-14s same=%d ' % (name, same) + ' '.join('%s=%.2f' % (k, v) for k, v in r.items()))
