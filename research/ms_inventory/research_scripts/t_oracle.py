import sys, numpy as np
sys.path.insert(0, r'G:/MS Agent Beginner Pack V2/Voices/VoiceForge/research/ms_inventory')
import inventory as I
R = r'G:/MS Agent Beginner Pack V2/Voices/Decompiled'
v = sys.argv[1] if len(sys.argv) > 1 else 'sam'
inv = I.parse(R + '/streams/%s.vce/Inventory.bin' % v)
o = I.read_oracle(R + '/research_out/ms_inventory/oracle/%s.oracle.bin' % v)
nt = I.noise_table(inv.sample_rate)
print('noise mismatches', np.sum(nt != o['noise']), nt[:10], o['noise'][:10])
for i in (1, 3, 5, 6, 100, 2000):
    u = inv.unit(i); r = o['units'][i]
    lpc = I.unit_lpc(inv, u)
    print(i, 'coef0', r['coef'][0, :4], 'mine', lpc[0, :4])
    exc, st, _ = I.unit_excitation(inv, u, o['noise'], 0)
    d = np.abs(exc - r['exc']).max(); print('  exc maxdiff', d, 'scale', np.abs(r['exc']).max())
    # try time reversed variant
    if d > 1e-3 * np.abs(r['exc']).max():
        f = int(np.argmax(u.period > 0))
        print('  first voiced frame', f, u.period[:f + 1])
        s0, s1 = st[f], st[f + 1]
        print('  oracle', r['exc'][s0:s0 + 6], '\n  mine  ', exc[s0:s0 + 6])
