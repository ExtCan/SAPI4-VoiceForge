"""Per-voice pitch-table spacing around the median index: semitones per 8 indices."""
import math
from voiceforge.lh import runtime as R
from voiceforge.lh.voicefont import VoiceFont
for code in R.available_languages():
    rt = R.LanguageRuntime.find(code)
    for g in ('female', 'male'):
        vf = VoiceFont.load(rt.files[g])
        pt = vf.pitch_table
        off = vf.speakers[0]['pitch']
        c = max(50, min(len(pt) - 1, 146 + off))
        vals = []
        for b in (1, 3, 7, 9):
            j = max(50, min(len(pt) - 1, c + 8 * (b - 5)))
            vals.append(12 * math.log2(pt[c] / pt[j]))
        # local spacing per index at several points
        sp = [12 * math.log2(pt[i] / pt[i + 1]) for i in (c - 32, c, c + 24)]
        print(code, g, 'off', off, 'c', c, 'len', len(pt), 'steps1/3/7/9 st', ['%+.2f' % v for v in vals],
              'per-index', ['%.3f' % s for s in sp])
