import sys
lo=int(sys.argv[2],16); hi=int(sys.argv[3],16)
for l in open(sys.argv[1]):
    a=int(l[:8],16)
    if a>=hi: break
    if a>=lo: sys.stdout.write(l)
