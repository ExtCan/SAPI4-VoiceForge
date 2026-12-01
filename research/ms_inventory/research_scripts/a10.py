import struct,sys,numpy as np
sys.path.insert(0,r'G:/MS Agent Beginner Pack V2/Voices/VoiceForge/research/ms_inventory/research_scripts')
from a7lib import dec_pitch
S=r'G:/MS Agent Beginner Pack V2/Voices/Decompiled/streams'

def enc_pitch(v):
    out=bytearray()
    if v>=127:
        out.append(0x7f); r=v-127
        while r>=127: out.append(0x7f); r-=127
        out.append(r & 0xff)
    elif v<=-128:
        out.append(0x80); r=v+128
        while r<=-128: out.append(0x80); r+=128
        out.append(r & 0xff)
    else:
        out.append(v & 0xff)
    return bytes(out)

for v in ('sam','female','male'):
    d=open(S+'/'+v+'.vce/Inventory.bin','rb').read()
    off=0x8490c
    n,sz=struct.unpack_from('<2i',d,off); off+=8
    o=np.frombuffer(d,'<i4',n+1,off).astype(np.int64)
    base=off+(n+1)*4
    blob=d[base:]
    ends=list(o[1:])+[len(blob)]
    noncanon=0; allp=[]; excmax=0; lsfmax=0; zero=0; seqA=0; seqB=0; vfr=0; ufr=0; gmin=1e9; gmax=0
    firstvoiced=0
    for u in range(1,n+1):
        pos=o[u]
        nf=struct.unpack_from('<i',blob,pos)[0]; pos+=4
        p0=pos
        pt,pos=dec_pitch(blob,pos,nf)
        enc=b''.join(enc_pitch(x) for x in pt)
        if enc!=blob[p0:pos]: noncanon+=1
        allp+=pt
        l=np.frombuffer(blob,'u1',6*nf,pos); pos+=6*nf; lsfmax=max(lsfmax,l.max())
        g=np.frombuffer(blob,'<f4',nf,pos); pos+=4*nf; gmin=min(gmin,g.min()); gmax=max(gmax,g.max())
        for f in range(nf):
            if pt[f]==0: zero+=1
            if pt[f]>0:
                vfr+=1
                k=11 if (f==0 or pt[f-1]<0) else 13
                if k==11: seqA+=1
                else: seqB+=1
                e=np.frombuffer(blob,'u1',k,pos); pos+=k; excmax=max(excmax,e.max())
            else: ufr+=1
        assert pos==ends[u]
    allp=np.array(allp)
    print(v,'units',n,'noncanon',noncanon,'zero',zero,'voiced',vfr,'unv',ufr,'A',seqA,'B',seqB,'excmax',excmax,'lsfmax',lsfmax,'gain',gmin,gmax)
    print('  pitch>0 range',allp[allp>0].min(),allp[allp>0].max(),' <=0 range',allp[allp<=0].min(),allp[allp<=0].max(), 'unvoiced values', np.unique(allp[allp<=0])[:20], len(np.unique(allp[allp<=0])))
