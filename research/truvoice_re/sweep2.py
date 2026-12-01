import exp, numpy as np
ROW = lambda r, f: 0x100cc368 + 60 * r + 4 * f
SOA = lambda base, r: base + 4 * r
def vowel_metrics(p, text='ahhhhhhhhhhhhh'):
    dll = exp.patched(p) if p else None
    x, sr = exp.render(text, 0, dll)
    # voiced middle part
    env = np.array([np.sqrt(np.mean(x[i:i + 256] ** 2)) for i in range(0, len(x) - 256, 256)])
    act = np.where(env > 0.3 * env.max())[0]
    seg = x[act[0] * 256:(act[-1] + 1) * 256]
    st = exp.f0_stats(seg, sr, 85)
    js = exp.jitter_shimmer(seg, sr, st['f0'] or 70)
    return dict(len=len(x), f0=st['f0'], jit=js['jit'], shim=js['shim'], f0p=js.get('f0p', 0),
                h1h2=exp.h1h2(seg, sr, js.get('f0p') or st['f0'] or 80), tilt=exp.tilt(seg, sr), hf=exp.hf_noise(seg, sr), db=exp.rms_db(seg))
import sys
tests = [('base', [])] + eval(sys.argv[1])
for name, p in tests:
    m = vowel_metrics(p)
    print('%-8s ' % name + ' '.join('%s=%.3f' % (k, v) for k, v in m.items()))
