"""Encoder prototype test: decode unit -> waveform -> analyze_unit -> decode again; report SNR.
Also writes a modified Inventory (units replaced by re-encoded ones) for the engine oracle."""
import sys, os, numpy as np
sys.path.insert(0, r'G:/MS Agent Beginner Pack V2/Voices/VoiceForge/research/ms_inventory')
import inventory as I
R = r'G:/MS Agent Beginner Pack V2/Voices/Decompiled'
v = sys.argv[1] if len(sys.argv) > 1 else 'sam'
ids = [int(x) for x in sys.argv[2].split(',')] if len(sys.argv) > 2 else [1, 3, 5, 6, 100, 600, 1600, 2000, 2500, 3000]
out = sys.argv[3] if len(sys.argv) > 3 else ''
inv = I.parse(R + '/streams/%s.vce/Inventory.bin' % v)
noise = I.noise_table()


def snr(a, b):
    return 10 * np.log10(np.sum(a ** 2) / max(np.sum((a - b) ** 2), 1e-9))


def segsnr_spec(a, b, n=512):
    d = []
    for s in range(0, len(a) - n, n // 2):
        A = np.abs(np.fft.rfft(a[s:s + n] * np.hanning(n))) + 1e-3
        B = np.abs(np.fft.rfft(b[s:s + n] * np.hanning(n))) + 1e-3
        d.append(np.sqrt(np.mean((20 * np.log10(A / B)) ** 2)))
    return float(np.mean(d)) if d else float('nan')


new = []
for i in ids:
    u = inv.unit(i)
    y, _ = I.synth_unit(inv, u, noise, 0)
    u2 = I.analyze_unit(inv, y, u.period, i)
    y2, _ = I.synth_unit(inv, u2, noise, 0)
    same_lsf = np.mean(u2.lsf_idx == u.lsf_idx)
    print('unit %4d nf %3d  waveform SNR %6.2f dB  log-spectral dist %5.2f dB  LSF idx agree %.2f  gain ratio med %.3f'
          % (i, u.n_frames, snr(y, y2), segsnr_spec(y, y2), same_lsf, float(np.median(u2.gain / u.gain))))
    new.append(u2)
    if out:
        I.write_wav(os.path.join(out, '%s_unit%04d_orig.wav' % (v, i)), y)
        I.write_wav(os.path.join(out, '%s_unit%04d_reenc.wav' % (v, i)), y2)
if out:
    inv2 = I.parse(R + '/streams/%s.vce/Inventory.bin' % v)
    for u2 in new:
        inv2.units[u2.index] = u2
    errs = I.validate(inv2)
    print('validate:', errs[:5] if errs else 'OK')
    b = I.serialize(inv2)
    fn = os.path.join(out, '%s_reencoded_Inventory.bin' % v)
    open(fn, 'wb').write(b)
    assert I.serialize(I.parse(b)) == b
    print('wrote', fn, len(b))
