import struct,sys,numpy as np
p=sys.argv[1]
d=open(p,'rb').read()
off=25684
for k in range(6):
  n,dim=struct.unpack_from('<2i',d,off)
  print(hex(off),'n,dim',n,dim)
  if not (0<n<100000 and 0<dim<1000): break
  off+=8
  cb=np.frombuffer(d,'<f4',n*dim,off).reshape(n,dim); off+=n*dim*4
  print(cb.min(),cb.max())
print('after',off,hex(off))
print(d[off:off+256].hex(' '))
a=np.frombuffer(d[off:off+400],'<i4'); print(a[:100])
a=np.frombuffer(d[off:off+200],'<u2'); print(a[:100])
