"""Smoke test: retrain LSF + excitation codebooks from Sam's own decoded parameters, re-quantise,
compare distortion with the shipped codebooks, and build/serialize/validate a fresh Inventory."""
import sys, time, numpy as np
sys.path.insert(0, r'G:/MS Agent Beginner Pack V2/Voices/VoiceForge/research/ms_inventory')
import inventory as I
R = r'G:/MS Agent Beginner Pack V2/Voices/Decompiled'
inv = I.parse(R + '/streams/sam.vce/Inventory.bin')
us = [u for u in inv.units if u]
rng = np.random.default_rng(1)
sel = rng.choice(len(us), 600, replace=False)
lsf = np.concatenate([I.unit_lsf(inv, us[i]) for i in sel]).astype(np.float64)
t = time.time()
cbs = I.train_lsf_codebooks(lsf, n=256, iters=15)
print('LSF train %.1fs on %d vectors' % (time.time() - t, len(lsf)))
inv2 = I.Inventory(inv.sample_rate, inv.lpc_order, inv.fft_size, inv.fft_log2, cbs, inv.exc_cb_a, inv.exc_cb_b, [None])


def lsf_err(iv):
    e = []
    for x in lsf[::7]:
        q = np.concatenate([iv.lsf_cb[k].data[c] for k, c in enumerate(I.quantize_lsf(iv, x))])
        e.append(np.sqrt(np.mean((q - x) ** 2)) * inv.sample_rate)
    return float(np.mean(e))


print('LSF rms quantisation error (Hz): shipped %.1f  retrained %.1f' % (lsf_err(inv), lsf_err(inv2)))
# excitation spectra
SA, SB = [], []
for i in sel[:300]:
    u = us[i]
    _, _, _, sp = I.unit_excitation(inv, u, return_spectra=True)
    prev = None
    for f in range(u.n_frames):
        if sp[f] is None:
            prev = None if u.period[f] < 0 else prev
            continue
        if u.exc_set(f) == 'A':
            SA.append(sp[f])
        else:
            SB.append(sp[f] - prev)
        prev = sp[f]
t = time.time()
A, B = I.train_exc_codebooks(np.array(SA), np.array(SB), n=128, iters=10)
print('exc train %.1fs (A %d frames, B %d frames)' % (time.time() - t, len(SA), len(SB)))
inv3 = I.Inventory(inv.sample_rate, inv.lpc_order, inv.fft_size, inv.fft_log2, cbs, A, B, [None])
# encode a few units with the retrained codebooks from the original resynthesis
noise = I.noise_table()
for idx in (600, 1600, 2500):
    u = inv.unit(idx)
    y, _ = I.synth_unit(inv, u, noise, 0)
    u3 = I.analyze_unit(inv3, y, u.period, len(inv3.units))
    inv3.units.append(u3)
    y3, _ = I.synth_unit(inv3, u3, noise, 0)
    print('unit %d re-encoded with retrained codebooks: SNR %.1f dB' % (idx, 10 * np.log10(np.sum(y ** 2) / np.sum((y - y3) ** 2))))
print('validate fresh inventory:', I.validate(inv3) or 'OK')
b = I.serialize(inv3)
print('fresh inventory bytes', len(b), 'reparse identical', I.serialize(I.parse(b)) == b)
