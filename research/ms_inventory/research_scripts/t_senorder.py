import sys, numpy as np
sys.path.insert(0, r'G:/MS Agent Beginner Pack V2/Voices/VoiceForge/research/ms_inventory')
import inventory as I
R = r'G:/MS Agent Beginner Pack V2/Voices/Decompiled'
for v in I.VOICES:
    lab = I.senone_labels(open(R + '/streams/%s.vce/Senone.bin' % v, 'rb').read())
    phones = [l.split()[0] for l in open(R + '/streams/%s.vce/PhoneFile.bin' % v).read().splitlines() if l.strip()]
    order, cnt, ok = [], {}, True
    for k, r in enumerate(lab):
        ph, j = r[0], r[1]
        if not order or order[-1] != ph:
            order.append(ph)
            if j != 1: ok = False
        else:
            if j != cnt[ph] + 1: ok = False
        cnt[ph] = j
    pidx = [phones.index(p) for p in order]
    print(v, 'contiguous 1..K per phone:', ok, '| phone order monotonic in PhoneFile:', pidx == sorted(pidx),
          '| phones with senones', len(order), 'of', len(phones), '| missing', [p for p in phones if p not in cnt])
    base, b = {}, 0
    for p in order:
        base[p] = b; b += cnt[p]
    print('   e.g. base offsets', [(p, base[p]) for p in order[:6]], '... total', b)
