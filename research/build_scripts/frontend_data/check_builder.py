import json, os, sys, collections
from array import array
from voiceforge.ms import MSVoice
from voiceforge.ms import prosody as P
HERE = os.path.dirname(os.path.abspath(__file__))
f32 = lambda x: array('f', (x,))[0]
for vn in sys.argv[1:] or ['sam']:
    v = MSVoice.stock(vn)
    data = json.load(open(os.path.join(HERE, 'corpus', 'pros_%s.json' % vn), encoding='utf-8'))
    bad = collections.Counter(); nseg = 0; nutt_ok = 0
    for e in data:
        recs = [{'name': n, 'd': d, 'f0': f} for n, d, f, _ in e['recs'][0]]
        mine = P.segments_from_records(v, recs)
        eng = e['segs'][0]
        ok = len(mine) == len(eng)
        for a, b in zip(eng, mine):
            nseg += 1
            if a[1] != b.unit: bad['unit'] += 1; ok = False
            if f32(a[2]) != b.dur: bad['dur'] += 1; ok = False
            if a[1] and list(a[4]) != list(b.f0): bad['f0'] += 1; ok = False
            if a[1] and [f32(x) for x in a[5]] != list(b.amp): bad['amp'] += 1; ok = False
        if len(mine) != len(eng): bad['len'] += 1
        nutt_ok += ok
    print(vn, 'utterances exact %d/%d' % (nutt_ok, len(data)), 'segments', nseg, dict(bad))
