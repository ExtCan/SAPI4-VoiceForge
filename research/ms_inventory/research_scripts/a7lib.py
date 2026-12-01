import struct,numpy as np
def dec_pitch(b,pos,n):
    out=[]
    for _ in range(n):
        c=b[pos]
        if c==0x7f:
            v=127
            while b[pos]==0x7f:
                pos+=1; s=b[pos]; s=s-256 if s>127 else s; v+=s
            pos+=1
        elif c==0x80:
            v=-128
            while b[pos]==0x80:
                pos+=1; s=b[pos]; s=s-256 if s>127 else s; v+=s
            pos+=1
        else:
            v=c-256 if c>127 else c; pos+=1
        out.append(v)
    return out,pos
def parse_units(d):
    off=0x8490c
    n,sz=struct.unpack_from('<2i',d,off); off+=8
    o=np.frombuffer(d,'<i4',n+1,off).astype(np.int64)
    base=off+(n+1)*4
    blob=d[base:]
    ends=list(o[1:])+[len(blob)]
    units=[None]
    for u in range(1,n+1):
        pos=o[u]
        nf=struct.unpack_from('<i',blob,pos)[0]; pos+=4
        pt,pos=dec_pitch(blob,pos,nf)
        lsf=np.frombuffer(blob,'u1',6*nf,pos).reshape(nf,6); pos+=6*nf
        g=np.frombuffer(blob,'<f4',nf,pos); pos+=4*nf
        units.append(dict(nf=nf,pitch=np.array(pt),lsf=lsf,gain=g))
    return units
