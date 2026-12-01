"""Fast RE helper for tv_enua.dll (scratch tool, T1).

Builds a cached linear-sweep index once (pickle) so cross-reference queries are instant.

  py -I tvre.py xref  <va> [<va> ...]        instructions referencing each VA (imm or disp)
  py -I tvre.py xrange <lo> <hi>             instructions referencing any VA in [lo,hi)
  py -I tvre.py func  <va> [max]             disassemble a function (follows branches)
  py -I tvre.py callers <va>
  py -I tvre.py start <va>                   guess function start
"""
import os, sys, pickle, struct, bisect
import importlib.util as _iu
_spec = _iu.spec_from_file_location('vf_dis', r'G:\MS Agent Beginner Pack V2\Voices\VoiceForge\research\dis.py')
D = _iu.module_from_spec(_spec)
_spec.loader.exec_module(D)
from capstone.x86 import X86_OP_IMM, X86_OP_MEM

HERE = os.path.dirname(os.path.abspath(__file__))
DLL = os.environ.get('TVRE_DLL', os.path.join(HERE, 'tv_enua.dll'))
CACHE = DLL + '.idx.pkl'


def build():
    pe = D.PE(DLL)
    rows = []
    for ins in pe.sweep():
        refs = []
        for op in ins.operands:
            if op.type == X86_OP_IMM:
                refs.append(op.imm & 0xffffffff)
            elif op.type == X86_OP_MEM:
                refs.append(op.mem.disp & 0xffffffff)
        rows.append((ins.address, ins.size, ins.mnemonic, ins.op_str, tuple(refs)))
    with open(CACHE, 'wb') as f:
        pickle.dump(rows, f)
    return rows


def index():
    if os.path.exists(CACHE):
        with open(CACHE, 'rb') as f:
            return pickle.load(f)
    return build()


_pe = None


def pe():
    global _pe
    if _pe is None:
        _pe = D.PE(DLL)
    return _pe


def func_starts(rows):
    st = set()
    for a, sz, m, o, refs in rows:
        if m == 'call' and refs:
            st.add(refs[0])
    return sorted(st)


def guess_start(rows, va):
    st = func_starts(rows)
    i = bisect.bisect_right(st, va) - 1
    return st[i] if i >= 0 else None


def main(argv):
    rows = index()
    cmd = argv[0]
    if cmd == 'xref':
        st = func_starts(rows)
        for t in argv[1:]:
            t = int(t, 16)
            print('== %08x' % t)
            for a, sz, m, o, refs in rows:
                if t in refs:
                    i = bisect.bisect_right(st, a) - 1
                    print('  %08x (f~%08x): %s %s' % (a, st[i] if i >= 0 else 0, m, o))
    elif cmd == 'xrange':
        lo, hi = int(argv[1], 16), int(argv[2], 16)
        st = func_starts(rows)
        for a, sz, m, o, refs in rows:
            for r in refs:
                if lo <= r < hi:
                    i = bisect.bisect_right(st, a) - 1
                    print('  %08x (f~%08x): %s %s   [%08x]' % (a, st[i] if i >= 0 else 0, m, o, r))
                    break
    elif cmd == 'func':
        mx = int(argv[2]) if len(argv) > 2 else 3000
        lines, _ = pe().dis_func(int(argv[1], 16), mx)
        print('\n'.join(lines))
    elif cmd == 'callers':
        t = int(argv[1], 16)
        st = func_starts(rows)
        for a, sz, m, o, refs in rows:
            if m == 'call' and refs and refs[0] == t:
                i = bisect.bisect_right(st, a) - 1
                print('  %08x (f~%08x)' % (a, st[i] if i >= 0 else 0))
    elif cmd == 'start':
        print('%08x' % guess_start(rows, int(argv[1], 16)))
    elif cmd == 'build':
        build()


if __name__ == '__main__':
    main(sys.argv[1:])
