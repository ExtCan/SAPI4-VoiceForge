import sys
sys.path.insert(0, '.')
from texts import D
from voiceforge.engines import lhharness as H
for lang, t in (('jpj', D['jpj_cal']), ('eng', 'The quick brown fox sees seven shiny boats.')):
    a = H.text_to_phones(t, lang, 'male', pitch=5)
    b = H.text_to_phones(t, lang, 'male', pitch=7)
    for ca, cb in zip(a, b):
        diff = [k for k in ca if ca[k] != cb[k]]
        print(lang, 'call keys', sorted(ca), 'differ:', diff)
        for k in diff[:3]:
            print('  ', k, repr(ca[k])[:120]); print('  ', k, repr(cb[k])[:120])
