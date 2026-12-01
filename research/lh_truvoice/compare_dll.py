"""Ground-truth comparison: re-synthesise the exact unit sequence / frame timing / pitch contour that the real
voice DLL used (dumped by harness/vfharness.exe ... dump) with truvoice.synth_frames, and compare to the DLL PCM.
usage: py -I compare_dll.py <voice.dll> <phonestring> <outdir>"""
import sys, os, re, subprocess, wave, json
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import truvoice as T

def readwav(p):
    w = wave.open(p); return np.frombuffer(w.readframes(w.getnframes()), '<i2').astype(float)

def spec_env(x, n=512, hop=220, order=16):
    """log LPC envelope per hop (dB) for frames with energy."""
    out = []
    win = np.hanning(n)
    for i in range(0, len(x) - n, hop):
        s = x[i:i + n] * win
        if np.sqrt((s * s).mean()) < 100:
            out.append(None); continue
        r = np.correlate(s, s, 'full')[n - 1:n + order]
        r[0] *= 1.0001
        a = np.zeros(order + 1); a[0] = 1; e = r[0]
        for k in range(1, order + 1):
            acc = r[k] + np.dot(a[1:k], r[k - 1:0:-1])
            kk = -acc / e
            a[1:k] = a[1:k] + kk * a[k - 1:0:-1]; a[k] = kk; e *= (1 - kk * kk)
        H = 1.0 / np.abs(np.fft.rfft(a, 256))
        out.append(20 * np.log10(H / H.max()))
    return out

def main():
    dll, ph, out = sys.argv[1], sys.argv[2], sys.argv[3]
    os.makedirs(out, exist_ok=True)
    base = os.path.splitext(os.path.basename(dll))[0]
    ref = os.path.join(out, base + '_dll.wav')
    r = subprocess.run([os.path.join(HERE, 'harness', 'vfharness.exe'), dll, ref, ph, '1', '5', '5', '-1', '7e,7e,7e',
                        '400000', 'dump'], capture_output=True, text=True)
    txt = r.stdout
    segs = [int(x) for x in re.findall(r'SEG \d+ id=(\d+)', txt) if int(x) > 0]
    tims = [(int(a), int(b)) for a, b in re.findall(r'TIM \d+ end=(-?\d+) len=(-?\d+)', txt)]
    pits = [(int(a), int(b)) for a, b in re.findall(r'PIT \d+ p=(-?\d+) d=(-?\d+)', txt)]
    vf = T.VoiceFont(dll)
    tab = vf.tables()
    P = tab['pitch_period_table']
    frames = []
    for s in segs:
        frames += vf.segment(s)['frames']
    # frame lengths from the timing records: frames (prev_end, end] have length len
    fl = []
    prev = 0
    for end, ln in tims:
        for _ in range(max(0, end - prev)):
            fl.append(ln)
        prev = max(prev, end)
    fl = (fl + [44] * len(frames))[:len(frames)]
    # pitch contour: piecewise linear in table-index domain over sample time; idx = p + 50 (+ (tuneB-5)*8)
    tpos = np.concatenate([[0], np.cumsum(fl)])
    knots_t, knots_p = [0], [pits[0][0]]
    t = 0
    for (p, d), nxt in zip(pits, pits[1:] + [pits[-1]]):
        t += d; knots_t.append(t); knots_p.append(nxt[0])
    f0 = []
    for i in range(len(frames)):
        pi = np.interp(tpos[i] + fl[i] / 2, knots_t, knots_p)
        idx = int(np.clip(round(pi + 50), 50, 356))
        f0.append(T.SR / P[idx])
    sp = tab['speakers'][0].get('voice_quality', {})
    pcm = T.synth_frames(frames, frame_lens=fl, f0_track=f0, speaker=sp)
    mine = os.path.join(out, base + '_truvoice.wav')
    T.write_wav(mine, pcm)
    x = readwav(ref); y = pcm.astype(float)
    n = min(len(x), len(y))
    # metrics
    def env(z):
        h = 220; return np.array([np.sqrt((z[i:i + h] ** 2).mean()) for i in range(0, n - h, h)])
    ex, ey = env(x[:n]), env(y[:n])
    m = (ex > 50) & (ey > 50)
    corr_env = float(np.corrcoef(np.log(ex[m]), np.log(ey[m]))[0, 1]) if m.sum() > 3 else None
    sx, sy = spec_env(x[:n]), spec_env(y[:n])
    lsd = [float(np.sqrt(np.mean((a - b) ** 2))) for a, b in zip(sx, sy) if a is not None and b is not None]
    res = dict(phones=ph, segments=segs, n_frames=len(frames), dll_samples=len(x), truvoice_samples=len(y),
               sum_frame_lens=int(sum(fl)), rms_env_log_corr=corr_env, mean_log_spectral_distance_dB=float(np.mean(lsd)) if lsd else None,
               lsd_per_hop=[round(v, 1) for v in lsd], dll_rms=float(np.sqrt((x ** 2).mean())), truvoice_rms=float(np.sqrt((y ** 2).mean())))
    with open(os.path.join(out, base + '_compare.json'), 'w') as f:
        json.dump(res, f, indent=1)
    print(json.dumps({k: v for k, v in res.items() if k != 'lsd_per_hop'}, indent=1))

if __name__ == '__main__':
    main()
