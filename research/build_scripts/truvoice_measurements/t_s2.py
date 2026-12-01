from h import *
import t_search as S
S.TEXTS = (SENT, T2, FRIC)
st = E.stock_params(7)
for a in (14, 17, 20, 24, 28, 32):
    print('M8 breath oq15 asp', a, '%.1f/C%d' % S.peak(7, dict(st, open_quotient=15, aspiration=a)), flush=True)
st = E.stock_params(5)
for a in (30, 31, 32, 33):
    print('M6 whisper asp', a, '%.1f/C%d' % S.peak(5, dict(st, voice_gain=0, jitter=0, shimmer=0, aspiration=a)), flush=True)
