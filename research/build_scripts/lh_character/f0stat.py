import sys, wave, numpy as np
def f0track(x, sr=11025):
    x = x.astype(float); n = int(0.04*sr); hop = int(0.01*sr); out=[]
    for s in range(0, len(x)-n, hop):
        fr = x[s:s+n] - x[s:s+n].mean()
        e = (fr**2).mean()
        if e < 1e5: continue
        ac = np.correlate(fr, fr, 'full')[n-1:]
        lo, hi = int(sr/500), int(sr/50)
        k = lo + np.argmax(ac[lo:hi]); 
        if ac[k] > 0.4*ac[0]: out.append(sr/k)
    return np.array(out)
def stats(path):
    w = wave.open(path); x = np.frombuffer(w.readframes(w.getnframes()), '<i2')
    f = f0track(x)
    sem = 12*np.log2(f/np.median(f)) if len(f) else f
    rms = np.sqrt((x.astype(float)**2).mean())
    return 'F0 med %.0f Hz, spread %.1f st, voiced %d, rms %.0f, clip %.2f%%, dur %.2fs' % (np.median(f) if len(f) else 0, sem.std() if len(f) else 0, len(f), rms, 100*(np.abs(x)>=32000).mean(), len(x)/11025)
if __name__ == '__main__':
    for p in sys.argv[1:]: print(p.split('/')[-1], stats(p))
