import sys
sys.path.insert(0, 'build_tmp/fix_character_lh')
BS = chr(92)
for p in ('voiceforge/lh/backend.py', 'voiceforge/character.py'):
    raw = open(p, 'rb').read()
    text = raw.decode('utf-8')
    assert all(ord(c) < 0x10000 for c in text)
    out = ''.join(c if ord(c) < 128 else BS + 'u%04x' % ord(c) for c in text)
    open(p, 'wb').write(out.encode('ascii'))
    print(p, 'crlf' if b'\r\n' in raw else 'lf', 'ascii now')
from texts import D
import voiceforge.lh.backend as B, voiceforge.character as C
assert B._CALIBRATION['jpj'] == D['jpj_cal'] and B._CALIBRATION['kok'] == D['kok_cal'] and B._CALIBRATION['rur'] == D['rur_cal']
assert C.DEFAULT_TEXTS['jpj'] == D['jpj_default'] and C.DEFAULT_TEXTS['kok'] == D['kok_default'] and C.DEFAULT_TEXTS['rur'] == D['rur_default']
print('texts identical')
