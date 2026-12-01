import json, os, sys, subprocess
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import verify_dump as vd
synth = vd.synth
F32 = np.float32
class JitterReverb(synth.Reverb):
    """research Reverb + the per-call delay jitter of 0x63680189 (obj+0x2c = rand()*2^-12 after each call)."""
    def __init__(self, preset, sr, rng):
        super().__init__(preset, sr)
        self.rng = rng; self.r = 0.0
    def process(self, x):
        self.scale = synth.f32(1.0 - synth.f32(self.damp) * self.r)
        y = super().process(x) if len(x) and self.lines else np.asarray(x, F32)
        self.r = synth.f32(self.rng.rand() * 0.000244140625)
        return y
ok = True
for name, stem, fs, k in [('RoboSoft Six','vMaryVoiceInstaller','female',5),('RoboSoft One','vMikeVoiceInstaller','male',2),('RoboSoft Five','vMaryVoiceInstaller','female',6),('Mary in Stadium','vMaryVoiceInstaller','female',4)]:
    for text in ['Hello there.', 'The quick brown fox jumps over the lazy dog. \Pau=200\ Again!']:
        wav = os.path.join(vd.OUT, 'dbg2.wav'); dump = wav[:-4]+'.json'
        subprocess.run([vd.EXE,'render','--engine-dll',os.path.join(vd.EXT,stem,'msttssyn.dll'),'--voice',name,'--text',text,'--out',wav,'--dump-segments',dump],capture_output=True,text=True, check=True)
        d = json.load(open(dump,encoding='utf-8'))
        inv = synth.Inventory(os.path.join(vd.STREAMS, fs+'.vce','Inventory.bin'))
        st = synth.SynthState(inv)
        nm, recs = synth.parse_cfg(os.path.join(vd.STREAMS, fs+'.cfg','CFG%d.bin'%k))
        synth.configure_cfg(st, recs)
        st.reverb = JitterReverb(struct_preset := [__import__('struct').unpack_from('<i', b, 0)[0] for t, b in recs if t & 0xffffff == 4][0], inv.sr, synth.MsvcrtRand(1))
        mine = synth.to_pcm16(synth.render_segments(st, vd.segs_from_dump(d)))
        rate, pcm = vd.read_wav(wav)
        same = np.array_equal(mine, pcm); ok &= same
        print(name, repr(text[:20]), 'OK' if same else 'FAIL', len(pcm), int(np.sum(mine != pcm)) if len(mine)==len(pcm) else 'len')
print('ALL OK' if ok else 'FAIL')
