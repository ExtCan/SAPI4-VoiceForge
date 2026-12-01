import sys, time
sys.path.insert(0, r'G:\MS Agent Beginner Pack V2\Voices\VoiceForge')
import numpy as np
from voiceforge.ms import synth as S, MSVoice
from voiceforge.engines import sapi4
from voiceforge import paths
texts = ['Hello world. Is it 3:45 PM? The quick brown fox, jumped.',
         r'\Pit=150\ Hello there. \Spd=220\ This is faster. \Pau=300\ \Rst\ And back to normal.',
         r'Whisper test \Chr="Whisper"\ now whispering \Chr="Normal"\ and normal again.']
cases = [('sam', None), ('mary', None), ('mike', None), ('mary', 'Mary in Hall'), ('mary', 'RoboSoft Six'),
         ('mike', 'RoboSoft One'), ('mike', 'Male Whisper'), ('mary', 'Mary in Stadium'), ('mike', 'Mike in Space'),
         ('mary', 'RoboSoft Five'), ('mike', 'RoboSoft Three'), ('mary', 'Female Whisper')]
allok = True
for vn, var in cases:
    v = MSVoice.stock(vn)
    syn = S.Synthesizer(v)
    for text in texts:
        r = sapi4.render(text, voice=var, voice_file=paths.stock_ms_voice(vn), dump_segments=True)
        t = time.perf_counter()
        mine = syn.render_engine_dump(r.segments)
        dt = time.perf_counter() - t
        same = np.array_equal(mine, r.pcm)
        allok &= same
        print('%-5s %-16s %-6s n=%d cfg=%s %.2fs' % (vn, var, 'OK' if same else 'DIFF', len(r.pcm), [(e.before_segment, e.index) for e in r.segments.cfg_events], dt),
              '' if same else (len(mine), int(np.sum(mine[:len(r.pcm)] != r.pcm[:len(mine)]))))
print('ALL OK' if allok else 'FAIL')
