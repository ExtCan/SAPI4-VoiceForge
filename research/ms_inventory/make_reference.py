"""Write small engine-decoded test vectors (from the inv_oracle.exe dumps) to Decompiled/reference/ms_inventory/.

Each JSON holds, for a few units, what the ORIGINAL msttssyn.dll unit decoder produced:
period[], gain[], coef[nf][21], exc[] - plus the raw unit bytes (hex) so a decoder can be tested
without the full voice.  Usage: py -I make_reference.py [root]
"""
import json, os, sys, hashlib
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import inventory as I

root = sys.argv[1] if len(sys.argv) > 1 else I.DEFAULT_ROOT
out = os.path.join(root, 'reference', 'ms_inventory')
os.makedirs(out, exist_ok=True)
UNITS = [1, 5, 6, 600, 1600]
for v in I.VOICES:
    stream, vce, senone, orc = I._voice_paths(root, v)
    raw = I.load_bytes(stream)
    inv = I.parse(raw)
    o = I.read_oracle(orc)
    lab = I.senone_labels(open(senone, 'rb').read())
    d = {'voice': v, 'source': 'msttssyn.dll 4.0.4.2512 unit decoder RVA 0x19fa via oracle/inv_oracle.exe',
         'inventory_sha1': hashlib.sha1(raw).hexdigest(), 'noise_table_first64': o['noise'][:64].tolist(),
         'units': []}
    for i in UNITS:
        r = o['units'][i]
        d['units'].append({
            'unit': i, 'senone': list(lab[i - 1][:2]),
            'unit_bytes_hex': I.serialize_unit(inv.unit(i)).hex(),
            'period': r['period'].astype(int).tolist(),
            'gain': [float(x) for x in r['gain']],
            'coef': [[float(x) for x in row] for row in r['coef']],
            'exc': [float(x) for x in r['exc']],
        })
    fn = os.path.join(out, '%s_unit_decode_vectors.json' % v)
    with open(fn, 'w') as f:
        json.dump(d, f)
    print('wrote', fn, os.path.getsize(fn))
