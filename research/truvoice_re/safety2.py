import sys, numpy as np
from voiceforge.tv import TruVoiceDLL, PARAMS
from voiceforge.tv.render import render
TEXT = "She sells sixty-six sea shells; the quick brown fox jumps over 1234 lazy dogs! Isn't it Zoe's? Ahh, ooh, eee."
base = TruVoiceDLL.load()
allmax = {p.key: p.hi for p in PARAMS}
def run(label, edits, mode):
    tv = base.copy(); tv.set_phone_modes(True); tv.set_params(mode % 10, edits)
    try:
        pcm, rate = render(TEXT, mode=mode, dll=tv, timeout=60); r = 'ok'
    except Exception as e:
        r = 'FAIL'
    print('%-40s mode %2d %s' % (label, mode, r)); sys.stdout.flush()
for args in sys.argv[1:]:
    label, mode = args.rsplit('@', 1)
    run(label, eval(label), int(mode))
