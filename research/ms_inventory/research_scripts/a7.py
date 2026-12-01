import struct,sys,numpy as np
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
p=sys.argv[1]
d=open(p,'rb').read()
off=0x8490c
n,sz=struct.unpack_from('<2i',d,off); off+=8
o=np.frombuffer(d,'<i4',n+1,off).astype(np.int64)
base=off+(n+1)*4
blob=d[base:]
print('n',n,'blob',len(blob),'o[n]',o[n],'tail',len(blob)-o[n])
ends=list(o[1:])+[len(blob)]
bad=0; stats=[]
for u in range(n+1):
    s=o[u]; e=ends[u]
    if e==s: print('empty unit',u); continue
    pos=s
    nf=struct.unpack_from('<i',blob,pos)[0]; pos+=4
    pt,pos=dec_pitch(blob,pos,nf)
    pos+=6*nf
    g=np.frombuffer(blob,'<f4',nf,pos); pos+=4*nf
    for f in range(nf):
        if pt[f]>0:
            if f==0 or pt[f-1]<0: pos+=11
            else: pos+=13
    if pos!=e:
        bad+=1
        if bad<5: print('mismatch unit',u,'nf',nf,pt,pos-s,e-s)
    stats.append((nf,sum(abs(x) for x in pt)))
print('bad',bad,'units',len(stats))
st=np.array(stats); print('frames min/max/mean',st[:,0].min(),st[:,0].max(),st[:,0].mean(),'samples',st[:,1].min(),st[:,1].max())
