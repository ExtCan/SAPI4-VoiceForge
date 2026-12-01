import re,sys,bisect
lines=open(sys.argv[1]).read().splitlines()
calls={}
recs=[]
for l in lines:
    a=int(l[:8],16); parts=l[35:].split(' ',1) if len(l)>35 else ['']
    m=l[35:].strip()
    recs.append((a,m))
    mm=re.match(r'call 0x([0-9a-f]+)',m)
    if mm: calls[int(mm.group(1),16)]=calls.get(int(mm.group(1),16),0)+1
starts=sorted(calls)
cnt={}
for a,m in recs:
    i=bisect.bisect_right(starts,a)-1
    if i<0: continue
    s=starts[i]
    c=cnt.setdefault(s,[0,0,0])
    c[0]+=1
    if m.startswith('f'): c[1]+=1
    if 'call 0x6369d830' in m: c[2]+=1
res=[(v[1],s,v[0],v[2]) for s,v in cnt.items() if v[1]>=int(sys.argv[2])]
for fp,s,n,ft in sorted(res,key=lambda x:x[1]):
    print('%08x ninsn=%5d fp=%4d ftol=%3d refs=%d'%(s,n,fp,ft,calls[s]))
