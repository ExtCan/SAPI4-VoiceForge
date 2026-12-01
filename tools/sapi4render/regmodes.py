"""Read-only decoder for the SAPI4 TTS mode cache in the registry.

SAPI4's TTS enumerator (speech.dll, CLSID_TTSEnumerator) caches every engine's
TTSMODEINFOW records under
    HKLM\\SOFTWARE\\(WOW6432Node\\)Voice\\TextToSpeech\\Engine\\{engine-clsid}\\ModeN
(REG_BINARY, 2800 bytes each).  This script only READS those values.

Usage:  py -I regmodes.py [--json]
"""
import sys, struct, uuid, json, winreg

TTSI_NAMELEN = 262
LANG_LEN = 64
SIZEOF_TTSMODEINFOW = 0xAF0  # 2800


def wstr(b):
    s = b.decode('utf-16-le', 'replace')
    return s.split('\0', 1)[0]


def guid(b):
    return '{' + str(uuid.UUID(bytes_le=bytes(b))).upper() + '}'


def parse_ttsmodeinfow(b):
    assert len(b) >= SIZEOF_TTSMODEINFOW, len(b)
    o = 0
    r = {}
    r['gEngineID'] = guid(b[0:16]); o = 16
    r['szMfgName'] = wstr(b[o:o + 524]); o += 524
    r['szProductName'] = wstr(b[o:o + 524]); o += 524
    r['gModeID'] = guid(b[o:o + 16]); o += 16
    r['szModeName'] = wstr(b[o:o + 524]); o += 524
    r['LanguageID'] = struct.unpack_from('<H', b, o)[0]; o += 2
    r['szDialect'] = wstr(b[o:o + 128]); o += 128
    r['szSpeaker'] = wstr(b[o:o + 524]); o += 524
    r['szStyle'] = wstr(b[o:o + 524]); o += 524
    r['wGender'], r['wAge'] = struct.unpack_from('<HH', b, o); o += 4
    o = (o + 3) & ~3
    r['dwFeatures'], r['dwInterfaces'], r['dwEngineFeatures'] = struct.unpack_from('<III', b, o)
    o += 12
    assert o == SIZEOF_TTSMODEINFOW, hex(o)
    return r


def read_modes(view=winreg.KEY_WOW64_32KEY):
    out = []
    base = r'SOFTWARE\Voice\TextToSpeech\Engine'
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base, 0, winreg.KEY_READ | view) as k:
        engines = {}
        i = 0
        while True:
            try:
                n, v, t = winreg.EnumValue(k, i)
            except OSError:
                break
            engines[v.upper()] = n
            i += 1
        i = 0
        subs = []
        while True:
            try:
                subs.append(winreg.EnumKey(k, i))
            except OSError:
                break
            i += 1
        for s in subs:
            with winreg.OpenKey(k, s) as sk:
                j = 0
                while True:
                    try:
                        n, v, t = winreg.EnumValue(sk, j)
                    except OSError:
                        break
                    j += 1
                    if n.startswith('Mode') and t == winreg.REG_BINARY:
                        m = parse_ttsmodeinfow(v)
                        m['_regkey'] = s
                        m['_regvalue'] = n
                        m['_bloblen'] = len(v)
                        m['_engine_name'] = engines.get(s.upper(), '')
                        out.append(m)
    return engines, out


if __name__ == '__main__':
    engines, modes = read_modes()
    if '--json' in sys.argv:
        print(json.dumps({'engines': engines, 'modes': modes}, indent=1))
    else:
        print('Registered engines:', engines)
        for m in modes:
            print('%-8s %s %s | %-28s | spk=%-24s sty=%-12s lang=%04x %-12s g=%d age=%d F=%08x I=%08x E=%08x len=%d'
                  % (m['_regvalue'], m['gEngineID'], m['gModeID'], m['szModeName'], m['szSpeaker'],
                     m['szStyle'], m['LanguageID'], m['szDialect'], m['wGender'], m['wAge'],
                     m['dwFeatures'], m['dwInterfaces'], m['dwEngineFeatures'], m['_bloblen']))
