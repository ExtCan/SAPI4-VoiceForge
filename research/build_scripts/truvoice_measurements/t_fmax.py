"""Reproduce: fric_fmax is (almost) ignored in slot 0; aspiration of slot 0 leaks into other slots."""
from h import *  # noqa: F401,F403

for slot in (0, 1):
    a, r = render(FRIC, mode=slot, dll=BASE)
    d = BASE.copy()
    d.set_param(slot, 'fric_fmax', 2500)
    b, _ = render(FRIC, mode=slot, dll=d)
    print('slot %d fric_fmax 4090->2500: HF %.1f dB -> %.1f dB (%+.1f)' % (slot, hf_db(a, r), hf_db(b, r), hf_db(b, r) - hf_db(a, r)))

# leak
for asp in (40, 15):
    d = BASE.copy()
    d.set_param(0, 'aspiration', asp)
    for m in (3, 8, 1):
        a, r = render(SENT, mode=m, dll=BASE)
        b, _ = render(SENT, mode=m, dll=d)
        if len(a) != len(b):
            print('asp %d mode %d length differs' % (asp, m))
            continue
        nz = np.nonzero(a.astype(int) - b.astype(int))[0]
        print('slot0 aspiration %d -> mode %d: %d samples differ, %.3f..%.3f s' % (
            asp, m, len(nz), nz[0] / r if len(nz) else 0, nz[-1] / r if len(nz) else 0))
