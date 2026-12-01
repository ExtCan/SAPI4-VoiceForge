import struct,sys,numpy as np
sys.path.insert(0,r'G:/MS Agent Beginner Pack V2/Voices/VoiceForge/research/ms_inventory/research_scripts')
from a7lib import parse_units
v=sys.argv[1]
S=r'G:/MS Agent Beginner Pack V2/Voices/Decompiled/streams'
d=open(S+'/'+v+'.vce/Inventory.bin','rb').read()
U=parse_units(d)
s=open(S+'/'+v+'.vce/Senone.bin','rb').read()
n=struct.unpack_from('<i',s,0)[0]
recs=[]
for i in range(n):
    r=s[4+28*i:4+28*i+28]
    name=r[:8].split(b'\0')[0].decode()
    idx=struct.unpack_from('<i',r,8)[0]
    f=struct.unpack_from('<4f',r,12)
    recs.append((name,idx,f))
print(recs[:3], recs[-3:])
F=np.array([r[2] for r in recs])
dur=np.array([np.abs(u['pitch']).sum()/22.05 for u in U[1:n+1]])
lg=np.array([np.log(np.maximum(u['gain'],1e-3)).mean() for u in U[1:n+1]])
vo=np.array([np.mean(u['pitch']>0) for u in U[1:n+1]])
f0=np.array([ (22050/u['pitch'][u['pitch']>0]).mean() if (u['pitch']>0).any() else 0 for u in U[1:n+1]])
for j in range(4):
    print('field',j, 'corr dur %.3f loggain %.3f voiced %.3f f0 %.3f'%tuple(np.corrcoef(F[:,j],x)[0,1] for x in (dur,lg,vo,f0)))
for i in range(0,n,400): print(i+1, recs[i][0],recs[i][1], ['%.1f'%x for x in recs[i][2]], 'dur %.1f f0 %.1f vo %.2f lg %.2f'%(dur[i],f0[i],vo[i],lg[i]))
