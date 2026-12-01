import struct,sys,numpy as np
p=sys.argv[1]
d=open(p,'rb').read()
off=20556
n,dim=struct.unpack_from('<2i',d,off); off+=8
cb=np.frombuffer(d,'<f4',n*dim,off).reshape(n,dim); off+=n*dim*4
print(n,dim,cb.min(),cb.max(),np.abs(cb).mean())
print('after',off,hex(off))
print(d[off:off+512].hex(' '))
a=np.frombuffer(d[off:off+400],'<i4'); print(a[:100])
