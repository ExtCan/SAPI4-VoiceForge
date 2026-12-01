import sys, numpy as np
sys.path.insert(0, r'G:/MS Agent Beginner Pack V2/Voices/VoiceForge/research/ms_inventory')
import inventory as I
R = r'G:/MS Agent Beginner Pack V2/Voices/Decompiled'
for v in I.VOICES:
    inv = I.parse(R + '/streams/%s.vce/Inventory.bin' % v)
    us = [u for u in inv.units if u]
    L = np.concatenate([u.lsf_idx for u in us])
    lsf_used = [len(np.unique(L[:, k])) for k in range(L.shape[1])]
    A = np.array([e for u in us for f, e in enumerate(u.exc) if e is not None and u.exc_set(f) == 'A'])
    B = np.array([e for u in us for f, e in enumerate(u.exc) if e is not None and u.exc_set(f) == 'B'])
    print(v, 'LSF entries used', lsf_used, '| A used', [len(np.unique(A[:, k])) for k in range(A.shape[1])],
          '| B used', [len(np.unique(B[:, k])) for k in range(B.shape[1])])
    nfr = sum(u.n_frames for u in us); sec = sum(u.n_samples for u in us) / inv.sample_rate
    byt = sum(len(I.serialize_unit(u)) for u in us)
    print('   frames/s %.1f  bytes/s %.0f  kbit/s %.1f' % (nfr / sec, byt / sec, byt * 8 / sec / 1000))
