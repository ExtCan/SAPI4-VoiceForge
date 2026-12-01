import sys, numpy as np
sys.path.insert(0, r'G:/MS Agent Beginner Pack V2/Voices/VoiceForge/research/ms_inventory')
import inventory as I
R = r'G:/MS Agent Beginner Pack V2/Voices/Decompiled'
invs = {v: I.parse(R + '/streams/%s.vce/Inventory.bin' % v) for v in I.VOICES}
for a in I.VOICES:
    for b in I.VOICES:
        if a < b:
            same = [np.array_equal(x.data, y.data) for x, y in zip(invs[a].lsf_cb + invs[a].exc_cb_a + invs[a].exc_cb_b,
                                                                     invs[b].lsf_cb + invs[b].exc_cb_a + invs[b].exc_cb_b)]
            print(a, b, 'identical codebooks:', sum(same), 'of', len(same))
for v, inv in invs.items():
    us = [u for u in inv.units if u]
    allp = np.concatenate([u.period for u in us])
    uv = -allp[allp <= 0]
    vals, cnt = np.unique(uv, return_counts=True)
    top = np.argsort(-cnt)[:8]
    print(v, 'unvoiced length most common', list(zip(vals[top].tolist(), cnt[top].tolist())), 'median', np.median(uv))
    # runs: unvoiced frames inside unit; first frame voicing
    first_v = np.mean([u.period[0] > 0 for u in us])
    g = np.concatenate([u.gain for u in us]); vo = allp > 0
    print('   first frame voiced %.2f; gain voiced median %.1f unvoiced median %.1f' % (first_v, np.median(g[vo]), np.median(g[~vo])))
    # LSF ordering after concatenation
    bad = 0; mind = 1
    for u in us[::5]:
        l = I.unit_lsf(inv, u)
        d = np.diff(l, axis=1)
        bad += int(np.sum(np.any(d <= 0, axis=1))); mind = min(mind, d.min())
    print('   frames with non-increasing concatenated LSF (1/5 sample): %d, min gap %.5f' % (bad, mind))
    # unit byte sizes
    sz = [len(I.serialize_unit(u)) for u in us]
    print('   unit bytes min %d max %d mean %.1f; bytes/frame %.2f' % (min(sz), max(sz), np.mean(sz), sum(sz) / len(allp)))
