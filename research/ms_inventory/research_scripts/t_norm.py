import sys, numpy as np
sys.path.insert(0, r'G:/MS Agent Beginner Pack V2/Voices/VoiceForge/research/ms_inventory')
import inventory as I
R = r'G:/MS Agent Beginner Pack V2/Voices/Decompiled'
for v in I.VOICES:
    inv = I.parse(R + '/streams/%s.vce/Inventory.bin' % v)
    noise = I.noise_table()
    print(v, 'noise rms', np.sqrt(np.mean(noise.astype(float) ** 2)))
    rA, rB, ratio, mags, uv = [], [], [], [], []
    for i in range(1, inv.n_units + 1, 7):
        u = inv.unit(i)
        exc, st, _, sp = I.unit_excitation(inv, u, noise, 0, return_spectra=True)
        for f in range(u.n_frames):
            if sp[f] is None:
                L = abs(u.period[f]); seg = exc[st[f]:st[f + 1]]
                uv.append(np.sqrt(np.mean(seg.astype(float) ** 2)) / u.gain[f])
                continue
            b = sp[f]
            coded = np.concatenate([b[1:256], b[257:512]])
            r = np.sqrt(np.mean(coded ** 2))
            (rA if u.exc_set(f) == 'A' else rB).append(r)
            X = b[1:256] + 1j * b[511:256:-1]
            mags.append(np.abs(X))
            seg = exc[st[f]:st[f + 1]]
            ratio.append(np.sqrt(np.mean(seg.astype(float) ** 2)) / u.gain[f])
    mags = np.array(mags)
    print('  set A buffer rms  mean %.3f sd %.3f' % (np.mean(rA), np.std(rA)))
    print('  set B buffer rms  mean %.3f sd %.3f' % (np.mean(rB), np.std(rB)))
    print('  voiced exc rms / gain  mean %.4f sd %.4f' % (np.mean(ratio), np.std(ratio)))
    print('  unvoiced exc rms / gain mean %.3f sd %.3f' % (np.mean(uv), np.std(uv)))
    print('  mean |X_k| by bin group', [round(float(mags[:, a:b].mean()), 3) for a, b in ((0, 10), (10, 50), (50, 100), (100, 200), (200, 255))])
    pw = (mags ** 2).sum(1)
    print('  sum |X|^2 per frame mean %.1f sd %.1f' % (pw.mean(), pw.std()))
