"""Function-aware disassembly listing for the L&H DLLs (built on pedis.py, a copy of ../dis.py).
Follows conditional/unconditional branches AND switch jump tables (jmp [reg*4+table]).
usage: py -I lhdis.py <dll> full            -> whole .text, function by function
       py -I lhdis.py <dll> func <va|export>
"""
import sys, os, re, struct
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pedis as D
from capstone.x86 import X86_OP_IMM, X86_OP_MEM

def dis_func(pe, va, maxn=20000):
    ta, tb, _ = pe.text()
    seen = {}
    todo = [va]
    tables = []
    while todo and len(seen) < maxn:
        a = todo.pop()
        if a in seen or not (ta <= a < tb):
            continue
        data = pe.read(a, 0x4000)
        for ins in pe.md.disasm(data, a):
            if ins.address in seen:
                break
            seen[ins.address] = ins
            m = ins.mnemonic
            if m.startswith('j') and ins.operands and ins.operands[0].type == X86_OP_IMM:
                t = ins.operands[0].imm & 0xffffffff
                if abs(t - va) < 0x10000:
                    todo.append(t)
                if m == 'jmp':
                    break
            elif m == 'jmp':
                op = ins.operands[0]
                if op.type == X86_OP_MEM and op.mem.index != 0 and op.mem.scale == 4:
                    tbl = op.mem.disp & 0xffffffff
                    k = 0
                    while k < 512:
                        t = pe.u32(tbl + 4 * k)
                        if t is None or not (ta <= t < tb) or abs(t - va) > 0x10000:
                            break
                        todo.append(t); k += 1
                    tables.append((tbl, k))
                break
            if m in ('ret', 'retn', 'int3'):
                break
    return seen, tables

def func_starts(pe):
    a, b, d = pe.text()
    st = set(v for v in pe.exports.values() if a <= v < b)
    st |= set(t for t in pe.call_targets() if a <= t < b)
    for m in re.finditer(rb'\x55\x8b\xec', d):
        p = a + m.start()
        if m.start() == 0 or d[m.start() - 1] in (0xc3, 0xcc, 0x90) or (m.start() >= 3 and d[m.start()-3] == 0xc2):
            st.add(p)
    return sorted(st)

def listing(pe, va, names):
    seen, tables = dis_func(pe, va)
    out = []
    for a in sorted(seen):
        ins = seen[a]
        l = '%08x: %-24s %s %s%s' % (ins.address, ins.bytes.hex(), ins.mnemonic, ins.op_str, pe.annotate(ins))
        m = re.search(r'call 0x([0-9a-f]+)', l)
        if m and int(m.group(1), 16) in names:
            l += '   ; -> ' + names[int(m.group(1), 16)]
        out.append(l)
    for t, k in tables:
        out.append(';   jumptable %08x n=%d: %s' % (t, k, ' '.join('%x' % pe.u32(t + 4 * i) for i in range(k))))
    return out

def main():
    p = sys.argv[1]; cmd = sys.argv[2]
    pe = D.PE(p)
    names = {v: k for k, v in pe.exports.items()}
    sys.stdout.reconfigure(errors='replace')
    if cmd == 'full':
        for s in func_starts(pe):
            nm = names.get(s, 'sub_%08x' % s)
            print('\n;================ %s (%08x) callers=%d' % (nm, s, pe.call_targets().get(s, 0)))
            print('\n'.join(listing(pe, s, names)))
    elif cmd == 'func':
        va = D.parse_va(pe, sys.argv[3])
        print('\n'.join(listing(pe, va, names)))
if __name__ == '__main__':
    main()
