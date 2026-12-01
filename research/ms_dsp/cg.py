"""call graph helper: list callers and callees for functions given; uses asm dump and call-target starts"""
import re,sys,bisect
lines=open(sys.argv[1]).read().splitlines()
recs=[];targets=set()
for l in lines:
    a=int(l[:8],16); m=l[35:].strip(); recs.append((a,m))
    mm=re.match(r'call 0x([0-9a-f]+)',m)
    if mm: targets.add(int(mm.group(1),16))
# add vtable entries
import struct
starts=sorted(targets)
def fof(a):
    i=bisect.bisect_right(starts,a)-1
    return starts[i] if i>=0 else 0
callers={};callees={}
for a,m in recs:
    mm=re.match(r'call 0x([0-9a-f]+)',m)
    if mm:
        t=int(mm.group(1),16); f=fof(a)
        callers.setdefault(t,[]).append((a,f)); callees.setdefault(f,[]).append((a,t))
for s in sys.argv[2:]:
    v=int(s,16)
    print('== %08x  callers: %s'%(v,' '.join('%08x(in %08x)'%x for x in callers.get(v,[]))))
    print('   callees: %s'%(' '.join('%08x'%t for a,t in callees.get(v,[]))))
