import exp, json, sys
ROW = lambda r, f: 0x100cc368 + 60 * r + 4 * f
SOA = lambda base, r: base + 4 * r
tests = [
 ('base', []),
 ('f0_F1pct+30', [(ROW(0,0),'<i',30)]),
 ('f1_B1pct+100', [(ROW(0,1),'<i',100)]),
 ('f2_F2pct+30', [(ROW(0,2),'<i',30)]),
 ('f3_B2pct+100', [(ROW(0,3),'<i',100)]),
 ('f4_F3pct+20', [(ROW(0,4),'<i',20)]),
 ('f5_B3pct+100', [(ROW(0,5),'<i',100)]),
 ('f6_F4pct+15', [(ROW(0,6),'<i',15)]),
 ('f7_B4=900', [(ROW(0,7),'<i',900)]),
 ('f8_F5=4800', [(ROW(0,8),'<i',4800)]),
 ('f9_B5=800', [(ROW(0,9),'<i',800)]),
 ('f10=8', [(ROW(0,10),'<i',8)]),
 ('f10=15', [(ROW(0,10),'<i',15)]),
 ('f11=8', [(ROW(0,11),'<i',8)]),
 ('f11=15', [(ROW(0,11),'<i',15)]),
 ('f12=15', [(ROW(0,12),'<i',15)]),
 ('f12=40', [(ROW(0,12),'<i',40)]),
 ('f13=4', [(ROW(0,13),'<i',4)]),
 ('f13=10', [(ROW(0,13),'<i',10)]),
 ('f13=25', [(ROW(0,13),'<i',25)]),
 ('f14=4', [(ROW(0,14),'<i',4)]),
 ('f14=15', [(ROW(0,14),'<i',15)]),
 ('pitch=150', [(SOA(0x100cc618,0),'<i',150)]),
 ('c640=5', [(SOA(0x100cc640,0),'<i',5)]),
 ('c640=25', [(SOA(0x100cc640,0),'<i',25)]),
 ('speed=100', [(SOA(0x100cc668,0),'<i',100)]),
 ('c690=1000', [(SOA(0x100cc690,0),'<i',1000)]),
 ('c6b8=30000', [(SOA(0x100cc6b8,0),'<i',30000)]),
 ('c6b8=8000', [(SOA(0x100cc6b8,0),'<i',8000)]),
 ('c6e0=16000', [(SOA(0x100cc6e0,0),'<i',16000)]),
 ('tilt=-80', [(SOA(0x100cc5c0,0),'<i',-80)]),
 ('tilt=+50', [(SOA(0x100cc5c0,0),'<i',50)]),
 ('b608=5', [(0x100cc608,'B',5)]),
 ('c87c8=500', [(SOA(0x101287c8,0),'<i',500)]),
 ('b87f0=3', [(0x101287f0,'B',3)]),
]
res = {}
for name, p in tests:
    dll = exp.patched(p) if p else None
    try:
        m, xs, xv = exp.full_measure(0, dll, base=85)
        same = None
        if p:
            bx, bv = base_x
            same = bool(len(xs) == len(bx) and (xs == bx).all() and len(xv) == len(bv) and (xv == bv).all())
        else:
            base_x = (xs, xv)
        m['identical_to_base'] = same
    except Exception as e:
        m = {'error': str(e)[:200]}
    res[name] = m
    b = res['base']
    keys = ['dur', 'db', 'f0', 'f0lo', 'f0hi', 'f0_vowel', 'tilt', 'hf', 'F1', 'B1', 'F2', 'B2', 'F3', 'B3', 'F4', 'B4', 'F5', 'B5']
    if name == 'base':
        print(name, ' '.join('%s=%.0f' % (k, m.get(k, 0)) for k in keys)); sys.stdout.flush(); continue
    if 'error' in m:
        print(name, m); continue
    print('%-12s same=%s ' % (name, m['identical_to_base']) + ' '.join('%s%+.0f' % (k, m.get(k, 0) - b.get(k, 0)) for k in keys if abs(m.get(k, 0) - b.get(k, 0)) > (0.02 if k == 'dur' else 0.5)))
    sys.stdout.flush()
json.dump(res, open('sweep1.json', 'w'), indent=1, default=float)
