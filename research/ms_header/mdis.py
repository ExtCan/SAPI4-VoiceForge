"""Batch front-end for the shared dis.py helper (loads the PE once, runs many commands).

Usage:  py -I mdis.py <dll> "<cmd> <args...>" ["<cmd> <args...>" ...]
Commands are the same as dis.py (info, dis, range, xstr, ximp, xva, funcs, callers,
calls, hex, vtables) plus:
  wstr <va>                 print UTF-16 string at va
  guid <va>                 print GUID at va
  dwords <va> <n>           print n dwords at va
  xref <va>                 like xva but with the enclosing instruction context (3 before/after)
  fn <va> [maxinsn]         dis_func with call-target annotations
The sweep (linear disassembly of .text) is cached per process only.
"""
import sys, os, io, struct, uuid, contextlib, importlib.util

_here = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location('shared_dis', os.path.join(os.path.dirname(_here), 'dis.py'))
D = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(D)


def run(pe, argv):
    cmd, args = argv[0], argv[1:]
    if cmd == 'wstr':
        va = int(args[0], 16)
        b = pe.read(va, 1024)
        s = b.decode('utf-16le', 'replace')
        print('%08x: %r' % (va, s.split('\0')[0]))
    elif cmd == 'guid':
        va = int(args[0], 16)
        print('%08x: {%s}' % (va, uuid.UUID(bytes_le=pe.read(va, 16))))
    elif cmd == 'dwords':
        va = int(args[0], 16); n = int(args[1])
        vals = struct.unpack('<%dI' % n, pe.read(va, 4 * n))
        for i in range(0, n, 8):
            print('%08x: %s' % (va + 4 * i, ' '.join('%08x' % v for v in vals[i:i + 8])))
    elif cmd == 'xref':
        va = int(args[0], 16)
        sw = pe.sweep()
        idx = {ins.address: i for i, ins in enumerate(sw)}
        for ins in pe.refs_to(va):
            i = idx[ins.address]
            print('--- %08x (func ~%08x)' % (ins.address, pe.find_func_start(ins.address)))
            for j in range(max(0, i - 4), min(len(sw), i + 4)):
                x = sw[j]
                print('   %08x: %s %s%s' % (x.address, x.mnemonic, x.op_str, pe.annotate(x)))
    elif cmd == 'fn':
        va = int(args[0], 16)
        n = int(args[1]) if len(args) > 1 else 3000
        lines, _ = pe.dis_func(va, n)
        print('\n'.join(lines))
    else:
        saved = sys.argv
        sys.argv = ['dis.py', cmd, pe.path] + args
        try:
            # reuse dis.main but with our already-built PE object
            orig = D.PE
            D.PE = lambda path: pe
            try:
                D.main()
            finally:
                D.PE = orig
        finally:
            sys.argv = saved


def main():
    path = sys.argv[1]
    pe = D.PE(path)
    for c in sys.argv[2:]:
        print('######## ' + c)
        run(pe, c.split())


if __name__ == '__main__':
    main()
