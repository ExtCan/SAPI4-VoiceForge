"""Sweep-disassemble a PE (via the shared dis.py PE class) and print instructions whose
operand text matches a regex. Usage: py -I sweep_regex.py <dll> <regex> [lo_va hi_va]"""
import sys, re, os
import importlib.util
_p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'dis.py')
_spec = importlib.util.spec_from_file_location('re_dis', _p); _m = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(_m)
PE = _m.PE  # shared helper (research/dis.py), loaded under another name to avoid clashing with stdlib 'dis'
pe = PE(sys.argv[1]); rx = re.compile(sys.argv[2])
lo = int(sys.argv[3], 16) if len(sys.argv) > 3 else 0
hi = int(sys.argv[4], 16) if len(sys.argv) > 4 else 1 << 32
for ins in pe.sweep():
    if lo <= ins.address < hi and rx.search(ins.mnemonic + ' ' + ins.op_str):
        print('%08x (func ~%08x): %s %s' % (ins.address, pe.find_func_start(ins.address), ins.mnemonic, ins.op_str))
