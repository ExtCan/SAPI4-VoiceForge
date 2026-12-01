"""Tag prefix vs SAPI pitch/speed attributes: same length? how close is the F0?"""
from h import *  # noqa: F401,F403

sys.path.insert(0, os.path.join(ROOT, 'tests'))
from test_tv_render import f0_track  # noqa: E402

BS = chr(92)
T = 'Hello there, this is a short check of the speaking engine. Seven boxes sat on the shelf.'
for m, p, s in ((1, 85, 100), (8, 230, 160)):
    a, r = render(T, mode=m, pitch=p, speed=s)
    spaced = BS + 'Pit=%d' % p + BS + ' ' + BS + 'Spd=%d' % s + BS + ' '
    joined = BS + 'Pit=%d' % p + BS + BS + 'Spd=%d' % s + BS
    b, _ = render(spaced + T, mode=m)
    c, _ = render(joined + T, mode=m)
    fa = np.array(f0_track(a.astype(float), r, 50, 450))
    fb = np.array(f0_track(b.astype(float), r, 50, 450))
    n = min(len(fa), len(fb))
    both = (fa[:n] > 0) & (fb[:n] > 0)
    k = min(len(a), len(b))
    nz = np.nonzero(a[:k].astype(int) - b[:k].astype(int))[0]
    print('mode', m, 'len', len(a), len(b), 'spaced==joined', np.array_equal(b, c),
          'first diff %.3f s' % (nz[0] / r if len(nz) else -1),
          'mean |dF0| %.1f Hz' % np.mean(np.abs(fa[:n][both] - fb[:n][both])))
