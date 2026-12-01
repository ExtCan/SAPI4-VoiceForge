import sys, time, numpy as np
from voiceforge.tv import TruVoiceDLL, PARAMS
from voiceforge.tv.render import render
TEXT = "She sells sixty-six sea shells; the quick brown fox jumps over 1234 lazy dogs! Isn't it Zoe's? Ahh, ooh, eee."
base = TruVoiceDLL.load()
fails = []
def run(label, edits, modes=(1,)):
    tv = base.copy()
    for slot in modes:
        tv.set_params(slot % 10, edits)
    tv.set_phone_modes(True)
    for m in modes:
        try:
            pcm, rate = render(TEXT, mode=m, dll=tv, timeout=60)
            peak = int(np.abs(pcm.astype(np.int32)).max())
            print('%-34s mode %2d ok  %.2fs peak %5d' % (label, m, len(pcm) / rate, peak)); sys.stdout.flush()
        except Exception as e:
            fails.append((label, m, str(e)[:120])); print('%-34s mode %2d FAIL %s' % (label, m, str(e)[:120])); sys.stdout.flush()
for p in PARAMS:
    for v in (p.lo, p.hi):
        run('%s=%d' % (p.key, v), {p.key: v}, modes=(0, 8, 18) if p.group == 'vocal tract' else (0, 8))
vt = [p for p in PARAMS if p.group == 'vocal tract']
run('all vocal tract max', {p.key: p.hi for p in vt}, modes=(0, 1, 8, 9, 10, 18, 19))
run('all vocal tract min', {p.key: p.lo for p in vt}, modes=(0, 1, 8, 9, 10, 18, 19))
run('all max', {p.key: p.hi for p in PARAMS}, modes=(0, 1, 8, 18))
run('all min', {p.key: p.lo for p in PARAMS}, modes=(0, 1, 8, 18))
print('FAILS', fails)
