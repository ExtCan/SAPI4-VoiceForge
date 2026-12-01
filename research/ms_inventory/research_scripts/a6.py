import struct,sys,numpy as np
p=sys.argv[1]; us=[int(x) for x in sys.argv[2].split(',')]
d=open(p,'rb').read()
off=0x8490c
n,sz=struct.unpack_from('<2i',d,off); off+=8
o=np.frombuffer(d,'<i4',n,off)
blob=d[off+n*4:]
L=np.diff(np.append(o,len(blob)))
for u in us:
  s=blob[o[u]:o[u]+L[u]]
  print('unit',u,'len',L[u])
  for i in range(0,len(s),32): print('  %4d '%i+s[i:i+32].hex(' '))
