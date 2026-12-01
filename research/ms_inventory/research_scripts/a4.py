import struct,sys,numpy as np
p=sys.argv[1]
d=open(p,'rb').read()
off=20556
k=0
while True:
  n,dim=struct.unpack_from('<2i',d,off)
  if not (0<n<100000 and 0<dim<1000): break
  cb=np.frombuffer(d,'<f4',n*dim,off+8).reshape(n,dim)
  print(k,hex(off),'n,dim',n,dim, '%.3f %.3f rms %.3f'%(cb.min(),cb.max(),np.sqrt((cb**2).mean())))
  off+=8+n*dim*4; k+=1
print('after',off,hex(off), len(d)-off)
print(d[off:off+256].hex(' '))
a=np.frombuffer(d[off:off+400],'<i4'); print(a[:60])
a=np.frombuffer(d[off:off+200],'<u2'); print(a[:100])
