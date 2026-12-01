"""Dump a full annotated linear disassembly of a PE's .text to a file (for grep)."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from msdis import PE
pe = PE(sys.argv[1])
out = open(sys.argv[2], 'w')
for ins in pe.sweep():
    out.write('%08x: %-24s %s %s%s\n' % (ins.address, ins.bytes.hex(), ins.mnemonic, ins.op_str, pe.annotate(ins)))
out.close()
