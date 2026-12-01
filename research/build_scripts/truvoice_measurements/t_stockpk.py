from h import *
from t_search import peak
import sys
for slot in range(10):
    st = E.stock_params(slot)
    r = [peak(slot, st)]
    for oq in (min(16, st['open_quotient'] + 2), min(16, st['open_quotient'] + 4)):
        r.append(peak(slot, dict(st, open_quotient=oq)))
    print(slot, 'oq', st['open_quotient'], ' '.join('%.1f/C%d' % x for x in r), flush=True)
