import sys, struct, numpy as np
sys.path.insert(0, r'G:/MS Agent Beginner Pack V2/Voices/VoiceForge/research/ms_inventory')
import inventory as I
R = r'G:/MS Agent Beginner Pack V2/Voices/Decompiled'
for v in I.VOICES:
    inv = I.parse(R + '/streams/%s.vce/Inventory.bin' % v)
    sd = open(R + '/streams/%s.vce/Senone.bin' % v, 'rb').read()
    n = struct.unpack_from('<i', sd, 0)[0]
    names = [sd[4 + 28 * i:12 + 28 * i].split(b'\0')[0].decode() for i in range(n)]
    noise = I.noise_table()
    acc = {}
    for ph in ('AA1', 'IY1', 'S', 'M'):
        ids = [i + 1 for i in range(n) if names[i] == ph][:30]
        spec = np.zeros(257)
        for i in ids:
            y, _ = I.synth_unit(inv, inv.unit(i), noise, 0)
            for s in range(0, len(y) - 512, 256):
                spec += np.abs(np.fft.rfft(y[s:s + 512] * np.hanning(512))) ** 2
        db = 10 * np.log10(spec + 1e-9)
        f = np.arange(257) * inv.sample_rate / 512
        bands = [(100, 500), (500, 1000), (1000, 2000), (2000, 4000), (4000, 8000), (8000, 11000)]
        acc[ph] = ['%5.1f' % (db[(f >= a) & (f < b)].mean() - db[(f >= 500) & (f < 1000)].mean()) for a, b in bands]
    print(v, 'band dB rel 500-1k  [100-500,500-1k,1-2k,2-4k,4-8k,8-11k]')
    for k, x in acc.items():
        print('   ', k, x)
