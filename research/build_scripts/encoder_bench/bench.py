import json, time, sys
from voiceforge.ms import MSVoice, encoder as E
out = {}
n = int(sys.argv[1])
for nm in ('sam', 'mary', 'mike'):
    v = MSVoice.stock(nm)
    for mode in ('estimated', 'oracle_periods'):
        t = time.time()
        r = E.benchmark(v, n_units=n, seed=2026, refine_lsf=True, use_periods=(mode == 'oracle_periods'))
        r['seconds'] = time.time() - t
        out['%s/%s' % (nm, mode)] = r
        print(nm, mode, '%.0fs' % r['seconds'], {k: {a: round(b, 2) for a, b in r[k].items()} for k in ('segsnr_voiced_db', 'segsnr_all_db', 'snr_db')}, flush=True)
        json.dump(out, open(r'G:\MS Agent Beginner Pack V2\Voices\Decompiled\demo\B3\encoder_benchmark.json', 'w'), indent=1)
