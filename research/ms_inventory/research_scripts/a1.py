import struct,sys,numpy as np
p=sys.argv[1]
d=open(p,'rb').read()
h=struct.unpack_from('<7i',d,0)
print('hdr',h,len(d))
off=28
for k in range(6):
    n,dim=struct.unpack_from('<2i',d,off); off+=8
    cb=np.frombuffer(d,'<f4',n*dim,off).reshape(n,dim); off+=n*dim*4
    print(k,n,dim,cb.min(),cb.max(), cb[:2])
print('after cb',off, hex(off))
print(d[off:off+256].hex(' '))
