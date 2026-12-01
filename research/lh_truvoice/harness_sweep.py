"""Run vfharness.exe (real L&H voice DLL) over speaker presets / tune values / effects and measure the output.
usage: py -I harness_sweep.py <voice.dll> <outdir> [phonestring]
Writes <outdir>/<voice>_sweep.json and WAVs.  Requires harness/vfharness.exe (32-bit)."""
import sys, os, subprocess, json, re, wave
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__))
EXE = os.path.join(HERE, 'harness', 'vfharness.exe')

def f0_track(x, fs=11025):
    hop = 220; out = []
    for i in range(0, len(x) - 512, hop):
        s = x[i:i + 512].astype(float); s -= s.mean()
        if np.sqrt((s * s).mean()) < 200: continue
        ac = np.correlate(s, s, 'full')[511:]
        lo, hi = int(fs / 500), int(fs / 50)
        k = lo + int(np.argmax(ac[lo:hi]))
        if ac[k] > 0.35 * ac[0]: out.append(fs / k)
    return out

def run(dll, wavp, ph, spk=1, ta=5, tb=5, eff=-1):
    r = subprocess.run([EXE, dll, wavp, ph, str(spk), str(ta), str(tb), str(eff), '7e,7e,7e', '400000', 'dump'],
                       capture_output=True, text=True, timeout=60)
    info = dict(rc=r.returncode)
    m = re.search(r'total_tics=(\d+)', r.stdout); info['tics'] = int(m.group(1)) if m else None
    m = re.search(r'total samples=(\d+)', r.stdout); info['samples'] = int(m.group(1)) if m else None
    info['durs'] = [int(x) for x in re.findall(r'dur=(-?\d+)', r.stdout)]
    info['segs'] = [int(x) for x in re.findall(r'SEG \d+ id=(\d+)', r.stdout)]
    info['pitch_targets'] = [(int(a), int(b)) for a, b in re.findall(r'PIT \d+ p=(-?\d+) d=(-?\d+)', r.stdout)]
    m = re.search(r'SPKPITCHOFS (-?\d+)', r.stdout); info['spk_pitch_ofs'] = int(m.group(1)) if m else None
    info['frame_lens'] = [int(x) for x in re.findall(r'TIM \d+ end=-?\d+ len=(-?\d+)', r.stdout)]
    if os.path.exists(wavp):
        w = wave.open(wavp); x = np.frombuffer(w.readframes(w.getnframes()), '<i2')
        f = f0_track(x)
        info['f0_median'] = round(float(np.median(f)), 1) if f else None
        info['f0_range'] = [round(min(f), 1), round(max(f), 1)] if f else None
        nz = np.nonzero(np.abs(x) > 50)[0]
        info['voiced_ms'] = round((nz[-1] - nz[0]) / 11.025, 1) if len(nz) else 0
        info['rms'] = round(float(np.sqrt((x.astype(float) ** 2).mean())), 1)
    return info

def main():
    dll, out = sys.argv[1], sys.argv[2]
    ph = sys.argv[3] if len(sys.argv) > 3 else "#'mama#"
    os.makedirs(out, exist_ok=True)
    base = os.path.splitext(os.path.basename(dll))[0]
    res = dict(dll=dll, phones=ph, speakers={}, tuneA={}, tuneB={}, effects={})
    for s in range(1, 10):
        res['speakers'][s] = run(dll, os.path.join(out, '%s_spk%d.wav' % (base, s)), ph, spk=s)
    for v in range(1, 10):
        res['tuneA'][v] = run(dll, os.path.join(out, '%s_tuneA%d.wav' % (base, v)), ph, ta=v)
        res['tuneB'][v] = run(dll, os.path.join(out, '%s_tuneB%d.wav' % (base, v)), ph, tb=v)
    for e in range(0, 8):
        res['effects'][e] = run(dll, os.path.join(out, '%s_eff%d.wav' % (base, e)), ph, eff=e)
    with open(os.path.join(out, base + '_sweep.json'), 'w') as f:
        json.dump(res, f, indent=1)
    for k in ('speakers', 'tuneA', 'tuneB', 'effects'):
        print('==', k)
        for v, i in res[k].items():
            print('  %s: tics=%s samples=%s f0=%s range=%s rms=%s spkofs=%s pit0=%s' % (
                v, i['tics'], i['samples'], i.get('f0_median'), i.get('f0_range'), i.get('rms'), i['spk_pitch_ofs'],
                i['pitch_targets'][:1]))

if __name__ == '__main__':
    main()
