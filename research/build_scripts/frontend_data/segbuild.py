import sys, json, math
from voiceforge.engines import sapi4
from voiceforge import paths
from voiceforge.ms import MSVoice
vn = sys.argv[1]; text = sys.argv[2]
kw = {}
if len(sys.argv) > 3: kw['speed'] = int(sys.argv[3])
v = MSVoice.stock(vn)
r = sapi4.render(text, voice_file=paths.stock_ms_voice(vn), dump_segments=True, **kw)
print('base pitch', v.base_pitch_hz, 'speed', v.base_speed_wpm)
for s in r.segments.segments:
    rec = s.rec or {}
    sen = v.senone_of(s.unit) if s.unit else None
    dm = sen.dur_mean if sen else float('nan')
    da = math.sqrt(math.exp(sen.e1 - sen.e2)) if sen else float('nan')
    print('%-4s u%-5d dur=%.6f d=%-6s dm=%7.2f ratio=%.5f t=%s f0=%s amp=%s defamp=%.4f recf0=%s w%d p%d' % (
        s.name, s.unit, s.dur, rec.get('d'), dm, s.dur / (dm * 0.001 * (rec.get('d') or 1)) if sen else 0, [round(x, 3) for x in s.t], s.f0,
        [round(a, 4) for a in s.amp], da, [round(x, 2) for x in rec.get('f0', [])], s.word, s.pos))
