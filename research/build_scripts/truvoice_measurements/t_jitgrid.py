"""Grid: jitter x open quotient -> clipped samples (2 sentences)."""
import sys

from h import *  # noqa: F401,F403
from t_jit import run

slots = [int(a) for a in sys.argv[1:]] or [9, 8, 2]
for slot in slots:
    print('slot', slot, 'pitch', E.stock_params(slot)['base_pitch'])
    for oq in (10, 12, 13, 14, 16):
        row = []
        for j in (4, 6, 7, 8, 10, 15):
            c, pk = run(slot, {'jitter': j, 'open_quotient': oq})
            row.append('j%d:%s' % (j, 'C%d' % c if c else '%.1f' % pk))
        print('  oq %2d' % oq, ' '.join(row), flush=True)
