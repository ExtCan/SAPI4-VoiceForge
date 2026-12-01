"""Male #8 (slot 7) and others: which open quotient can breathiness use without clicks?"""
import sys

from h import *  # noqa: F401,F403
from t_scan import peak

slots = [int(a) for a in sys.argv[1:]] or [7]
for slot in slots:
    st = E.stock_params(slot)
    row = []
    for oq in range(st['open_quotient'], min(16, st['open_quotient'] + 4) + 1):
        for a in (st['aspiration'], min(40, st['aspiration'] + 22)):
            pk, cl = peak(slot, dict(st, open_quotient=oq, aspiration=a))
            row.append('oq%d a%d:%s' % (oq, a, ('%.1f' % pk) if not cl else 'C%d' % cl))
    print(slot, ' '.join(row), flush=True)
