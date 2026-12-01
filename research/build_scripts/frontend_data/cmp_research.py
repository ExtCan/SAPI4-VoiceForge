import sys, time, json, struct, random
sys.path.insert(0, r'G:\MS Agent Beginner Pack V2\Voices\VoiceForge')
sys.path.insert(0, r'G:\MS Agent Beginner Pack V2\Voices\VoiceForge\research\ms_dsp')
import numpy as np, wave
import synth as rs, selftest as rst, srfft
from voiceforge.ms import synth as S, MSVoice
from voiceforge.engines import sapi4

# primitives
rng = np.random.default_rng(3)
X = (rng.standard_normal((50, 512)) * rng.uniform(0.01, 3000, (50, 1))).astype(np.float32)
ok = np.array_equal(S.irvfft(X).view(np.uint32), np.array([srfft.irvfft_np(x) for x in X]).view(np.uint32))
print('ifft', ok)
L = np.sort(rng.uniform(0.002, 0.49, (40, 20)), axis=1).astype(np.float32); L[::5] = L[::5][:, ::-1]
print('lsf', np.array_equal(S.lsf_to_lpc(L).view(np.uint32), np.array([rs.lsf_to_lpc(v) for v in L]).view(np.uint32)))
fade = S._fade(512)
bad = 0
for ls in list(range(2, 40)) + [97, 150, 200, 255, 300, 450, 600]:
    for lt in set([2, 3, ls - 1, ls + 1, ls * 2, ls * 2 - 1, ls * 2 + 1, ls // 2, ls // 2 + 1, int(ls * 0.7), int(ls * 1.3), 1]):
        if lt < 1: continue
        src = (rng.standard_normal(ls) * 1000).astype(np.float32)
        a = S.map_period(src, ls, lt, fade); b = rs.map_period(src, ls, lt, rs.Inventory.__init__ and fade.astype(np.float32))
        if not np.array_equal(a.view(np.uint32), b.view(np.uint32)): bad += 1; print('map diff', ls, lt)
print('map_period mismatches', bad)

for vname, d in (('sam', 'sam.vce'), ('mary', 'female.vce'), ('mike', 'male.vce')):
    v = MSVoice.stock(vname)
    rinv = rs.Inventory(S.inv_mod.serialize(v.inventory))
    for trial, flags in enumerate((0, 1, 0)):
        segs = rst.random_script(rinv, random.Random(100 + trial), 25)
        t = time.perf_counter(); ref = rs.render_segments(rs.SynthState(rinv, flags), segs); t1 = time.perf_counter() - t
        syn = S.Synthesizer(v)
        syn.flags = flags
        mine_segs = [S.Segment(s.unit, s.dur, s.t, s.f0, s.amp, s.name) for s in segs]
        t = time.perf_counter(); mine = syn.render(mine_segs); t2 = time.perf_counter() - t
        print(vname, trial, flags, 'bit-exact' if np.array_equal(ref.view(np.uint32), mine.view(np.uint32)) else 'DIFF', len(ref), len(mine), '%.2fs vs %.2fs' % (t1, t2))
