"""B5 scratch: --dump-segments on CFG variants (whisper/FIR, reverb, monotone) + --isolated equivalence."""
import json
import os
import subprocess
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import verify_dump as vd  # noqa: E402
synth = vd.synth

EXT, STREAMS, EXE, OUT = vd.EXT, vd.STREAMS, vd.EXE, vd.OUT
CASES = [('Female Whisper', 'vMaryVoiceInstaller', 'female'), ('Mary in Hall', 'vMaryVoiceInstaller', 'female'),
         ('RoboSoft Six', 'vMaryVoiceInstaller', 'female'), ('Male Whisper', 'vMikeVoiceInstaller', 'male'),
         ('Mike in Space', 'vMikeVoiceInstaller', 'male'), ('RoboSoft Three', 'vMikeVoiceInstaller', 'male')]
TEXT = 'Hello, this is a character variant. One, two, three.'


def render(args, wav, dump=None):
    cmd = [EXE, 'render', '--text', TEXT, '--out', wav] + args + (['--dump-segments', dump] if dump else [])
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise SystemExit('render failed %s %s %s' % (cmd, r.stdout, r.stderr))
    return json.loads(r.stdout.strip().splitlines()[-1])


ok = True
for name, stem, fs in CASES:
    wav = os.path.join(OUT, 'var_%s.wav' % name.replace(' ', '_'))
    dump = wav[:-4] + '_segs.json'
    render(['--engine-dll', os.path.join(EXT, stem, 'msttssyn.dll'), '--voice', name], wav, dump)
    d = json.load(open(dump, encoding='utf-8'))
    inv = synth.Inventory(os.path.join(STREAMS, fs + '.vce', 'Inventory.bin'))
    st = synth.SynthState(inv)
    segs = vd.segs_from_dump(d)
    ev = {e['before_segment']: e['index'] for e in d['cfg_events']}
    ys = []
    for i, s in enumerate(segs):
        if i in ev:
            st = synth.SynthState(inv) if False else st
            st.flags, st.fir, st.iir, st.reverb = 0, None, None, None
            if ev[i]:
                _, recs = synth.parse_cfg(os.path.join(STREAMS, fs + '.cfg', 'CFG%d.bin' % ev[i]))
                synth.configure_cfg(st, recs)
        ys.append(synth.render_segments(st, [s]))
    mine = synth.to_pcm16(np.concatenate(ys))
    rate, pcm = vd.read_wav(wav)
    same = mine.shape == pcm.shape and np.array_equal(mine, pcm)
    ok &= same
    print('%-15s %s cfg=%s samples=%d diff=%d' % (name, 'OK' if same else 'FAIL', d['cfg_events'], len(pcm),
                                                  int(np.sum(mine[:len(pcm)] != pcm[:len(mine)])) if len(mine) == len(pcm) else -1))

# --isolated: same PCM, speech.dll never loaded, sidecar module list
a = os.path.join(OUT, 'iso_a.wav')
b = os.path.join(OUT, 'iso_b.wav')
vf = os.path.join(EXT, 'vMikeVoiceInstaller', 'male.vce')
ra = render(['--voice-file', vf, '--events', a[:-4] + '.json'], a)
rb = render(['--voice-file', vf, '--isolated', '--events', b[:-4] + '.json'], b)
ev = json.load(open(b[:-4] + '.json', encoding='utf-8'))['process']
same = np.array_equal(vd.read_wav(a)[1], vd.read_wav(b)[1])
ok &= same and not rb['speech_dll_loaded'] and not ev['speech_dll_loaded']
print('isolated: same PCM=%s speech_dll_loaded=%s/%s blocked=%d modules=%s' % (
    same, ra['speech_dll_loaded'], rb['speech_dll_loaded'], ev['blocked_cocreate'],
    [os.path.basename(m) for m in ev['modules'] if not m.lower().startswith(r'c:\windows')]))
print('ALL OK' if ok else 'SOME FAILED')
