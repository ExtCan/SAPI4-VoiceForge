import sys,re,collections
L=open(sys.argv[1],errors='replace').read().splitlines()
cnt=collections.Counter()
i=0
while i<len(L):
    l=L[i]
    m=re.match(r'\[\d+\] CALL KernelBase.dll!(RegOpenKeyExA|RegQueryValueExA|RegEnumValueA|RegEnumKeyExA|RegQueryInfoKeyA)\(([^)]*)\)',l)
    if m:
        args=m.group(2).split(',')
        # find dump of arg2 (subkey / value name)
        s=''
        j=i+1
        while j<len(L) and L[j].startswith('      *'):
            d=L[j]
            addr=d.split(':')[0].strip()[1:]
            if m.group(1) in('RegOpenKeyExA','RegQueryValueExA') and int(addr,16)==int(args[1],16):
                hx=''.join(d.split(':',1)[1].split('|')[0].split())
                b=bytes.fromhex(hx); s=b.split(b'\0')[0].decode('latin1')
            j+=1
        cnt[(m.group(1),args[0] if m.group(1)!='RegQueryValueExA' else 'h',s)]+=1
        i=j; continue
    i+=1
for k,v in sorted(cnt.items(), key=lambda x:-x[1])[:int(sys.argv[2]) if len(sys.argv)>2 else 80]:
    print(v,k)
