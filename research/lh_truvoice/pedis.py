"""Shared x86 (32-bit PE) reverse-engineering helper built on capstone + lief.

Usage (run with `py -I dis.py ...`):
  dis.py info    <dll>                         sections, exports, imports (with IAT addresses)
  dis.py dis     <dll> <va|export> [maxinsn]   disassemble from address until ret/jmp-out (annotated)
  dis.py range   <dll> <va> <endva>            disassemble an address range linearly
  dis.py xstr    <dll> <substring>             find ASCII/UTF-16 strings and the code that references them
  dis.py ximp    <dll> <import-name>           find call sites of an imported function
  dis.py xva     <dll> <va>                    find instructions referencing a VA (imm or [disp])
  dis.py funcs   <dll>                         list call targets (function starts) with ref counts
  dis.py callers <dll> <va>                    list direct call sites of a function
  dis.py calls   <dll> <va> [maxinsn]          list calls made by the function at va
  dis.py hex     <dll> <va> [len]              hexdump of mapped memory at VA
  dis.py vtables <dll>                         find likely vtables (runs of pointers into .text in .rdata)

All addresses are virtual addresses (VA) including image base. Output annotates
IAT calls with import names and immediates that point at strings.
"""
import sys, struct, re, functools
import lief
from capstone import Cs, CS_ARCH_X86, CS_MODE_32
from capstone.x86 import X86_OP_IMM, X86_OP_MEM


class PE:
    def __init__(self, path):
        self.path = path
        self.raw = open(path, 'rb').read()
        self.b = lief.parse(path)
        self.base = self.b.optional_header.imagebase
        self.secs = []
        for s in self.b.sections:
            va = self.base + s.virtual_address
            data = bytes(s.content)
            vsize = max(s.virtual_size, len(data))
            data = data + b'\0' * (vsize - len(data))
            self.secs.append((s.name, va, va + vsize, data))
        self.imports = {}   # iat va -> "dll!name"
        for imp in self.b.imports:
            for e in imp.entries:
                nm = e.name if e.name else ('ord%d' % e.ordinal if e.is_ordinal else '?')
                self.imports[self.base + e.iat_address if e.iat_address < self.base else e.iat_address] = imp.name + '!' + nm
        self.exports = {}
        if self.b.has_exports:
            for e in self.b.get_export().entries:
                self.exports[e.name or ('ord%d' % e.ordinal)] = self.base + e.address
        self.md = Cs(CS_ARCH_X86, CS_MODE_32)
        self.md.detail = True
        self._sweep = None

    def sec_of(self, va):
        for n, a, b, d in self.secs:
            if a <= va < b:
                return n, a, b, d
        return None

    def read(self, va, n):
        s = self.sec_of(va)
        if not s:
            return b''
        _, a, b, d = s
        return d[va - a: va - a + n]

    def u32(self, va):
        b = self.read(va, 4)
        return struct.unpack('<I', b)[0] if len(b) == 4 else None

    def cstr(self, va, maxlen=200):
        b = self.read(va, maxlen)
        if not b:
            return None
        i = b.find(b'\0')
        s = b[:i if i >= 0 else maxlen]
        if len(s) >= 3 and all(32 <= c < 127 or c in (9, 10, 13) for c in s):
            return s.decode('latin1')
        # utf-16?
        b2 = self.read(va, maxlen * 2)
        try:
            j = 0
            out = []
            while j + 1 < len(b2):
                ch = b2[j] | (b2[j + 1] << 8)
                if ch == 0:
                    break
                if not (32 <= ch < 127):
                    return None
                out.append(chr(ch)); j += 2
            if len(out) >= 3:
                return 'L"' + ''.join(out) + '"'
        except Exception:
            pass
        return None

    def text(self):
        for n, a, b, d in self.secs:
            if n == '.text':
                return a, b, d
        n, a, b, d = self.secs[0]
        return a, b, d

    def annotate(self, ins):
        notes = []
        for op in ins.operands:
            if op.type == X86_OP_IMM:
                v = op.imm & 0xffffffff
                if v in self.imports:
                    notes.append(self.imports[v])
                s = self.cstr(v) if self.sec_of(v) else None
                if s:
                    notes.append(repr(s[:80]))
                for k, ev in self.exports.items():
                    if ev == v:
                        notes.append('export:' + k)
            elif op.type == X86_OP_MEM and op.mem.base == 0 and op.mem.index == 0:
                v = op.mem.disp & 0xffffffff
                if v in self.imports:
                    notes.append(self.imports[v])
                elif self.sec_of(v):
                    sec = self.sec_of(v)[0]
                    notes.append('%s:%08x' % (sec, v))
                    if sec in ('.rdata', '.data') and ins.mnemonic.startswith('f'):
                        raw = self.read(v, 8)
                        if 'qword' in ins.op_str and len(raw) == 8:
                            notes.append('=%r' % struct.unpack('<d', raw)[0])
                        elif 'dword' in ins.op_str and len(raw) >= 4:
                            notes.append('=%r' % struct.unpack('<f', raw[:4])[0])
        return ('   ; ' + ' | '.join(notes)) if notes else ''

    def dis(self, va, maxn=400, stop_at_ret=True):
        out = []
        data = self.read(va, 0x10000)
        n = 0
        for ins in self.md.disasm(data, va):
            out.append('%08x: %-24s %s %s%s' % (ins.address, ins.bytes.hex(), ins.mnemonic, ins.op_str, self.annotate(ins)))
            n += 1
            if n >= maxn:
                break
            if stop_at_ret and ins.mnemonic in ('ret', 'retn') :
                # continue if there's a later branch target inside this function
                pass
        return out

    def dis_func(self, va, maxn=3000):
        """Disassemble a function following intra-function branches; stops at ret when no pending targets."""
        seen = {}
        todo = [va]
        while todo and len(seen) < maxn:
            a = todo.pop()
            if a in seen:
                continue
            data = self.read(a, 0x4000)
            for ins in self.md.disasm(data, a):
                if ins.address in seen:
                    break
                seen[ins.address] = ins
                m = ins.mnemonic
                if m.startswith('j') and ins.operands and ins.operands[0].type == X86_OP_IMM:
                    t = ins.operands[0].imm & 0xffffffff
                    if abs(t - va) < 0x8000:
                        todo.append(t)
                    if m == 'jmp':
                        break
                elif m == 'jmp':
                    break
                if m in ('ret', 'retn', 'int3'):
                    break
        lines = []
        for a in sorted(seen):
            ins = seen[a]
            lines.append('%08x: %-24s %s %s%s' % (ins.address, ins.bytes.hex(), ins.mnemonic, ins.op_str, self.annotate(ins)))
        return lines, seen

    def sweep(self):
        if self._sweep is None:
            a, b, d = self.text()
            res = []
            off = 0
            while off < len(d):
                got = False
                for ins in self.md.disasm(d[off:], a + off):
                    res.append(ins)
                    off = ins.address - a + ins.size
                    got = True
                if not got or off < len(d):
                    off += 1
            self._sweep = res
        return self._sweep

    def refs_to(self, target):
        hits = []
        for ins in self.sweep():
            for op in ins.operands:
                if op.type == X86_OP_IMM and (op.imm & 0xffffffff) == target:
                    hits.append(ins)
                elif op.type == X86_OP_MEM and (op.mem.disp & 0xffffffff) == target:
                    hits.append(ins)
        return hits

    def find_func_start(self, va):
        """Heuristic: scan back for common prologues or int3/nop padding."""
        a, b, d = self.text()
        p = va
        while p > a and va - p < 0x4000:
            p -= 1
            bb = self.read(p, 3)
            prev = self.read(p - 1, 1)
            if bb[:3] == b'\x55\x8b\xec' or (prev in (b'\xcc', b'\x90', b'\xc3') and bb[:1] in (b'\x55', b'\x53', b'\x56', b'\x57', b'\x83', b'\x81', b'\x8b', b'\x6a', b'\x64', b'\xb8', b'\x51', b'\xa1', b'\xd9', b'\xdd')):
                if p in self.call_targets():
                    return p
        # fallback: nearest call target below
        cands = [t for t in self.call_targets() if t <= va]
        return max(cands) if cands else va

    @functools.lru_cache(None)
    def call_targets(self):
        t = {}
        for ins in self.sweep():
            if ins.mnemonic == 'call' and ins.operands and ins.operands[0].type == X86_OP_IMM:
                x = ins.operands[0].imm & 0xffffffff
                t[x] = t.get(x, 0) + 1
        return t


def parse_va(pe, s):
    if s in pe.exports:
        return pe.exports[s]
    return int(s, 16)


def main():
    cmd, path = sys.argv[1], sys.argv[2]
    pe = PE(path)
    args = sys.argv[3:]
    if cmd == 'info':
        print('base %08x' % pe.base)
        for n, a, b, d in pe.secs:
            print('section %-8s %08x-%08x' % (n, a, b))
        for k, v in sorted(pe.exports.items(), key=lambda x: x[1]):
            print('export %08x %s' % (v, k))
        for k, v in sorted(pe.imports.items()):
            print('import %08x %s' % (k, v))
    elif cmd == 'dis':
        va = parse_va(pe, args[0])
        n = int(args[1]) if len(args) > 1 else 3000
        lines, _ = pe.dis_func(va, n)
        print('\n'.join(lines))
    elif cmd == 'range':
        va, end = int(args[0], 16), int(args[1], 16)
        for l in pe.dis(va, 100000, False):
            if int(l[:8], 16) >= end:
                break
            print(l)
    elif cmd == 'xstr':
        needle = args[0]
        found = []
        for n, a, b, d in pe.secs:
            for wide in (False, True):
                enc = needle.encode('utf-16le') if wide else needle.encode('latin1')
                for m in re.finditer(re.escape(enc), d):
                    # walk back to string start
                    st = m.start()
                    if wide:
                        while st - 2 >= 0 and 32 <= d[st - 2] < 127 and d[st - 1] == 0:
                            st -= 2
                    else:
                        while st - 1 >= 0 and 32 <= d[st - 1] < 127:
                            st -= 1
                    found.append(a + st)
        for sva in sorted(set(found)):
            print('string @%08x %r' % (sva, pe.cstr(sva)))
            for ins in pe.refs_to(sva):
                fs = pe.find_func_start(ins.address)
                print('   ref %08x (func ~%08x): %s %s' % (ins.address, fs, ins.mnemonic, ins.op_str))
    elif cmd == 'ximp':
        name = args[0].lower()
        for iat, nm in pe.imports.items():
            if nm.lower().endswith('!' + name) or nm.lower() == name:
                print('import %s iat %08x' % (nm, iat))
                for ins in pe.refs_to(iat):
                    fs = pe.find_func_start(ins.address)
                    print('   site %08x (func ~%08x): %s %s' % (ins.address, fs, ins.mnemonic, ins.op_str))
    elif cmd == 'xva':
        va = int(args[0], 16)
        for ins in pe.refs_to(va):
            fs = pe.find_func_start(ins.address)
            print('%08x (func ~%08x): %s %s' % (ins.address, fs, ins.mnemonic, ins.op_str))
    elif cmd == 'funcs':
        for t, c in sorted(pe.call_targets().items()):
            print('%08x refs=%d' % (t, c))
    elif cmd == 'callers':
        va = parse_va(pe, args[0])
        for ins in pe.sweep():
            if ins.mnemonic == 'call' and ins.operands and ins.operands[0].type == X86_OP_IMM and (ins.operands[0].imm & 0xffffffff) == va:
                print('%08x (func ~%08x)' % (ins.address, pe.find_func_start(ins.address)))
    elif cmd == 'calls':
        va = parse_va(pe, args[0])
        n = int(args[1]) if len(args) > 1 else 3000
        _, seen = pe.dis_func(va, n)
        for a in sorted(seen):
            ins = seen[a]
            if ins.mnemonic == 'call':
                print('%08x: call %s%s' % (a, ins.op_str, pe.annotate(ins)))
    elif cmd == 'hex':
        va = int(args[0], 16)
        n = int(args[1], 0) if len(args) > 1 else 256
        b = pe.read(va, n)
        for i in range(0, len(b), 16):
            row = b[i:i + 16]
            print('%08x: %-48s %s' % (va + i, ' '.join('%02x' % x for x in row), ''.join(chr(x) if 32 <= x < 127 else '.' for x in row)))
    elif cmd == 'vtables':
        ta, tb, _ = pe.text()
        for n, a, b, d in pe.secs:
            if n not in ('.rdata', '.data'):
                continue
            i = 0
            while i + 4 <= len(d):
                run = 0
                while i + 4 * (run + 1) <= len(d):
                    v = struct.unpack_from('<I', d, i + 4 * run)[0]
                    if ta <= v < tb:
                        run += 1
                    else:
                        break
                if run >= 3:
                    print('vtable? %08x len=%d first=%s' % (a + i, run, ' '.join('%08x' % struct.unpack_from('<I', d, i + 4 * k)[0] for k in range(min(run, 8)))))
                    i += 4 * run
                else:
                    i += 4
    else:
        print(__doc__)


if __name__ == '__main__':
    main()
