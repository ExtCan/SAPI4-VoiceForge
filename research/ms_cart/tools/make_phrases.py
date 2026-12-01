"""Generate deterministic test phrases (phone tokens, '#' word boundaries, '\\' control records)
for the engine pipeline oracle.   usage: py -I make_phrases.py <voice> <out.txt> [n]"""
import os
import random
import sys
import importlib.util

spec = importlib.util.spec_from_file_location(
    'cart', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'cart.py'))
cart = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cart)

BS = chr(92)   # backslash control record


def main():
    v = cart.CartVoice.load(sys.argv[1])
    n = int(sys.argv[3]) if len(sys.argv) > 3 else 300
    names = [x for x in v.pf.names if x != '+NOISE+'] + ['DX', 'AW0', 'AY0', 'EY0', 'OY0']
    rnd = random.Random(1234)
    fixed = [
        '# HH EH0 L OW1 # SIL # AY1 # AE1 M # M ER1 L IH0 N # SIL # Y AO1 R # W IH1 N D OW0 Z # AH0 S IH1 S T AH0 N T # SIL',
        'HH EH0 L OW1 SIL AY1 AE1 M M ER1 L IH0 N SIL Y AO1 R W IH1 N D OW0 Z AH0 S IH1 S T AH0 N T SIL',
        '# SIL # M ER1 L IH0 N # SIL', '# SIL # AY1 # AE1 M # M ER1 L IH0 N # SIL', 'M ER1 L IH0 N',
        '# SIL # HH EH0 L OW1 # SIL # AY1 # AE1 M # M ER1 L IH0 N # SIL # Y AO1 R # W IH1 N D OW0 Z # AH0 S IH1 S T AH0 N T # SIL',
        '# SIL # B AA1 DX ER0 # SIL', '# SIL # AW0 # AY0 EY0 OY0 # SIL',
        BS + ' # SIL # K AE1 T # ' + BS + ' # D AO1 G # SIL',
        '# # SIL # # T # # SIL', 'SIL', '# SIL #', 'T', '# T #', '# SIL # +NOISE+ # SIL']
    out = list(fixed)
    for _ in range(n):
        toks = ['#', 'SIL', '#'] if rnd.random() < 0.8 else []
        for _w in range(rnd.randint(1, 6)):
            toks += [rnd.choice(names) for _ in range(rnd.randint(1, 6))]
            toks.append('#' if rnd.random() < 0.9 else BS)
            if rnd.random() < 0.15:
                toks += ['SIL', '#']
        if rnd.random() < 0.8:
            toks += ['SIL']
        out.append(' '.join(toks))
    with open(sys.argv[2], 'w', newline='\n') as f:
        f.write('\n'.join(out) + '\n')
    print('wrote', len(out), 'phrases')


if __name__ == '__main__':
    main()
