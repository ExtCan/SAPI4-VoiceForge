import struct,sys,numpy as np
p=sys.argv[1]
d=open(p,'rb').read()
off=0x8490c
n,sz=struct.unpack_from('<2i',d,off); off+=8
print('n',n,'sz',sz,'end',off+sz,len(d))
for cnt in (n,n+1):
  o=np.frombuffer(d,'<i4',cnt,off)
  print(cnt,o[:5],o[-5:], 'mono',np.all(np.diff(o)>=0))
o=np.frombuffer(d,'<i4',n,off)
blob_off=off+n*4
blob=d[blob_off:]
print('blob len',len(blob),'last off',o[-1], 'diffs min/max', np.diff(o).min(), np.diff(o).max())
L=np.diff(np.append(o,len(blob)))
print('lens', L[:20], 'hist', np.bincount(L)[:5])
for u in range(1,6):
  s=blob[o[u]:o[u]+L[u]] if u<n else b''
  print(u,L[u],s[:80].hex(' '))
