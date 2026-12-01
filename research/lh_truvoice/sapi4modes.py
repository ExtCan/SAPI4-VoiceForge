r"""List SAPI4 TTS modes registered under HKLMSOFTWAREWOW6432NodeVoiceTextToSpeech (read-only)."""
import winreg, struct, uuid, sys
def ws(b,o,n):
    s=b[o:o+2*n].decode('utf-16le',errors='replace'); return s.split('\0')[0]
def parse(b):
    g=lambda o: str(uuid.UUID(bytes_le=b[o:o+16]))
    d=dict(engine=g(0), mfg=ws(b,0x10,262), product=ws(b,0x21c,262), mode=g(0x428),
           modename=ws(b,0x438,262))
    o=0x438+524
    d['langid']=hex(struct.unpack_from('<H',b,o)[0]); d['dialect']=ws(b,o+2,64); o+=2+128
    d['speaker']=ws(b,o,262); o+=524
    d['style']=ws(b,o,262); o+=524
    d['gender'],d['age']=struct.unpack_from('<HH',b,o); o+=4
    d['features'],d['interfaces'],d['enginefeatures']=struct.unpack_from('<III',b,o); o+=12
    d['len']=len(b)
    return d
root=r'SOFTWARE\WOW6432Node\Voice\TextToSpeech\Engine'
k=winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,root,0,winreg.KEY_READ)
i=0
while True:
    try: sub=winreg.EnumKey(k,i)
    except OSError: break
    i+=1
    sk=winreg.OpenKey(k,sub)
    j=0
    while True:
        try: n,v,t=winreg.EnumValue(sk,j)
        except OSError: break
        j+=1
        if isinstance(v,bytes) and len(v)>0x438:
            d=parse(v); print(sub,n,d)
        else: print(sub,n,repr(v)[:100])
