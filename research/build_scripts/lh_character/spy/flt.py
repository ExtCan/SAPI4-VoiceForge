import sys
lines=open(sys.argv[1],errors='replace').read().splitlines()
out=[]; skip=False
drop=sys.argv[2].split(',') if len(sys.argv)>2 else []
for l in lines:
    if l.startswith('LOAD') or l.startswith('  trapped'): continue
    if 'CALL' in l or 'RET ' in l:
        skip = any(d in l for d in drop)
    if not skip: out.append(l[:250])
print('\n'.join(out))
