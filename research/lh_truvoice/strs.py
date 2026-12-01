import sys,re
d=open(sys.argv[1],'rb').read()
n=int(sys.argv[2]) if len(sys.argv)>2 else 4
for m in re.finditer(rb'[\x20-\x7e]{%d,}'%n,d):
    print('%08x %s'%(m.start(),m.group().decode()))
for m in re.finditer(rb'(?:[\x20-\x7e]\x00){%d,}'%n,d):
    print('%08x W %s'%(m.start(),m.group().decode('utf-16le')))
