"""Build synthetic stream folders that exercise TreeImage/AltUnits features the shipped voices do
not use, so the real engine (oracle\\build\\cart_oracle.exe, in-memory docfile mode) can confirm the
encoder + lookup for them.

usage:  py -I synth_tests.py build [outroot]     -> <outroot>\\<case>\\{PhoneFile,TreeImage,AltUnits}.bin
        py -I synth_tests.py check [outroot]     -> compares the oracle outputs with cart.py

Cases (all derived from Sam):
  trivial     build_trivial_tree(): one leaf (unit) per phone, no questions
  symbolic    Sam's JSON with a symbolic question row ({"wp","left","right"}) compiled by from_json
  flags2      flags=2: own phone list + phone map + a 3rd (centre-phone) mask per row
  flags3      flags=3: as flags2 plus the 2 extra masks of flags bit0 (ignored by the lookup)
  stateid     STATEID features: 2 states per phone, one shared tree, state bits in word 0
  altops      Sam's tree + crafted AltUnits entries using insert/drop/merge3/substitute/context lists
"""
import copy
import importlib.util
import json
import os
import random
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location('cart', os.path.join(HERE, '..', 'cart.py'))
cart = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cart)

DEFAULT_ROOT = os.path.join(cart.OUT_DIR, 'synthetic')
BS = chr(92)


def write_case(root, name, pf_bytes, tree, alt=None):
    d = os.path.join(root, name)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, 'PhoneFile.bin'), 'wb') as f:
        f.write(pf_bytes)
    with open(os.path.join(d, 'TreeImage.bin'), 'wb') as f:
        f.write(tree.to_bytes(keep_declared=False))
    ap = os.path.join(d, 'AltUnits.bin')
    if alt is not None:
        with open(ap, 'wb') as f:
            f.write(alt.to_bytes())
    elif os.path.exists(ap):
        os.remove(ap)
    return d


def shift_row_phone_bits(row, nw, shift, nblocks):
    """move phone bits (bit>=4) of each nw-word block up by `shift` bits."""
    out = []
    for b in range(nblocks):
        words = row[b * nw:(b + 1) * nw]
        v = 0
        for i, w in enumerate(words):
            v |= w << (32 * i)
        low = v & 0xF
        hi = (v >> 4) << (4 + shift)
        v = low | hi
        v &= (1 << (32 * nw)) - 1
        out += [(v >> (32 * i)) & 0xFFFFFFFF for i in range(nw)]
    return out


def build(root=DEFAULT_ROOT):
    v = cart.CartVoice.load('sam')
    pf, pfb = v.pf, v.raw['PhoneFile']
    cases = []
    # 1 trivial
    t = cart.build_trivial_tree(pf, {}, template=v.tree)
    cases.append(write_case(root, 'trivial', pfb, t))
    # 2 symbolic question compiled from JSON
    j = v.tree.to_json(pf)
    j['questions'].append(dict(wp=['B', 'S'], left=['VOWEL'], right=['!NASAL']))
    j['questions'].append(dict(left=['SIL', 'T', 'D'], right=None))
    qa, qb = len(j['questions']) - 2, len(j['questions']) - 1
    for tj in j['trees']:
        if tj['phone'] in ('B', 'K', 'AA1') and tj['nodes']:
            tj['nodes'][0][3] = [qa, qb] + tj['nodes'][0][3]
    j['declared_nshorts'] = None
    t = cart.TreeImage.from_json(j, pf)
    cases.append(write_case(root, 'symbolic', pfb, t))
    # 3/4 flags2 / flags3 (own phone list, map, centre mask[, 2 ignored masks])
    for fl in (2, 3):
        t = copy.deepcopy(v.tree)
        t.flags = fl
        t.img_phones = list(pf.names)
        t.phone_map = list(range(pf.n_base))
        rnd = random.Random(fl)
        nw = t.fea.nwords
        rows = []
        for row in v.tree.rows:
            centre = [0xFFFFFFFF] * nw
            if rnd.random() < 0.3:                 # exclude a few centre phones from some rows
                for _ in range(3):
                    p = rnd.randrange(pf.n_base) + 4
                    centre[p >> 5] &= ~(1 << (p & 31)) & 0xFFFFFFFF
            extra = [rnd.getrandbits(32) for _ in range(2 * nw)] if fl & 1 else []
            rows.append(list(row) + centre + extra)
        t.rows = rows
        cases.append(write_case(root, 'flags%d' % fl, pfb, t))
    # 5 STATEID: 2 states per phone sharing one tree, state bits 4..5, phones shifted by 2
    t = copy.deepcopy(v.tree)
    nw = t.fea.nwords
    shift = 2
    t.fea.features = [cart.Feature(f.name, shift_row_phone_bits(f.mask, nw, shift, 1)) for f in t.fea.features]
    t.fea.features.append(cart.Feature('STATEID0', [1 << 4] + [0] * (nw - 1)))
    t.fea.features.append(cart.Feature('STATEID1', [1 << 5] + [0] * (nw - 1)))
    t.ntrees = [2] * t.nph
    newrows = []
    for row in v.tree.rows:
        r2 = shift_row_phone_bits(row, nw, shift, 2)
        r2[0] |= 0x30                               # both states allowed
        newrows.append(r2)
    # one state-discriminating row put in front of every root question list
    srow = [0xF | (1 << 4)] + [0] * (nw - 1)        # state 0 only, any WP ...
    srow = [srow[0] | 0xFFFFFFC0] + [0xFFFFFFFF] * (nw - 1) + [0xFFFFFFFF] * nw   # ... any phone
    newrows.append(srow)
    t.rows = newrows
    sq = len(newrows) - 1
    for ts in t.trees:
        for tr in ts:
            if tr.nodes and not tr.nodes[0].is_leaf:
                tr.nodes[0].questions = [sq] + tr.nodes[0].questions
    t.trees = [ts[:1] for ts in t.trees]
    t.declared_nshorts = None
    t.fea.declared_size = None
    cases.append(write_case(root, 'stateid', pfb, t))
    # 6 AltUnits operations
    P = lambda s: bytes(pf.index(x) for x in s.split())
    blocks = [[] for _ in range(pf.n_base)]

    def add(pattern, flags, units, repl='', left=None, right=None):
        pat = P(pattern)
        blocks[pat[0]].append(cart.AltEntry(pat, flags, left, right, units, P(repl) if repl else b''))
    add('K AE1 T', 3, [3334, 0xC000 | 3335, 3336], 'EH1')            # substitute
    add('D AO1 G', 3, [0x4000 | 3337, 3338])                         # drop D, AO1 takes the unit
    add('B IY1 T', 3, [0x2000 | 3339])                               # 3 phones -> 1 segment
    add('S IY1', 3, [3340, 0x8000 | 3341, 3342], 'T')                # insert T before IY1
    add('M AA1 M', 0, [0xC000 | 3343], 'AE1')                        # inner-only substitute
    add('AE1 T S', 3, [3344, 3345, 3346])                            # overlaps 'K AE1 T'
    add('N OW1', 3 | 4, [3347, 3348], left=list(range(0, 255)))      # left-context list
    add('F AY1 V', 3 | 8, [3349, 3350, 3351], right=[9999])          # right list never matches
    add('HH EH1 L P', 1, [3352, 3353, 3354])                         # first phone included, not last
    alt = cart.AltUnits(blocks)
    cases.append(write_case(root, 'altops', pfb, v.tree, alt))
    rnd = random.Random(99)
    words = ['K AE1 T', 'D AO1 G', 'B IY1 T', 'S IY1', 'M AA1 M', 'K AE1 T S', 'N OW1', 'F AY1 V',
             'HH EH1 L P', 'AE1 T S', 'B AA1 D', 'S IY1 K', 'G OW1', 'T AH0']
    phr = []
    for w in words:
        phr.append('# SIL # %s # SIL' % w)
        phr.append('# SIL # AH0 # %s # T UW1 # SIL' % w)
        phr.append('# SIL # %s %s # SIL' % (w, w))
    for _ in range(200):
        toks = ['#', 'SIL', '#']
        for _w in range(rnd.randint(1, 5)):
            toks += rnd.choice(words).split() if rnd.random() < 0.7 else [rnd.choice(pf.names[1:]) for _ in range(rnd.randint(1, 4))]
            toks.append('#' if rnd.random() < 0.8 else BS)
            if rnd.random() < 0.3:
                toks.pop()
        toks += ['#', 'SIL']
        phr.append(' '.join(toks))
    with open(os.path.join(root, 'altops', 'phrases.txt'), 'w', newline='\n') as f:
        f.write('\n'.join(phr) + '\n')
    # 7 authored: a brand-new voice slice built only from tool APIs (58-phone ARPABET PhoneFile,
    #   decision-list trees from readable context rules, Senone table, one AltUnits phrase)
    npf = cart.build_phonefile()
    rules = {
        'T': [dict(wp=['E', 'S'], right=['SIL']), dict(left=['VOWEL'], right=['VOWEL']),
              dict(any_of=[dict(left=['S']), dict(left=['F', 'TH'])]), {}],
        'AA1': [dict(left=['NASAL']), dict(right=['R']), dict(wp=['B'], left=['SIL']), {}],
        'S': [dict(wp=['B', 'S']), dict(right=['!VOWEL']), {}],
        'IY1': [dict(left=['Y'], right=['SIL']), {}],
    }
    nt = cart.build_decision_list_tree(npf, rules, template=v)
    nsen = cart.build_senones(npf, nt, dur_ms={'T': [40, 55, 60, 65]}, dur_sd={'T': 10})
    nb = [[] for _ in range(npf.n_base)]
    pat = bytes(npf.index(x) for x in 'HH AH0 L OW1'.split())
    nb[pat[0]].append(cart.AltEntry(pat, 3, None, None,
                                    [nt.n_units + 1, 0xC000 | (nt.n_units + 2), nt.n_units + 3, nt.n_units + 4],
                                    bytes([npf.index('EH0')])))
    nalt = cart.AltUnits(nb)
    d = write_case(root, 'authored', npf.to_bytes(), nt, nalt)
    with open(os.path.join(d, 'Senone.bin'), 'wb') as f:
        f.write(nsen.to_bytes())
    with open(os.path.join(d, 'rules.json'), 'w') as f:
        json.dump(rules, f, indent=1)
    rnd = random.Random(5)
    phr = ['# SIL # HH AH0 L OW1 # SIL', '# SIL # S T AA1 R T # SIL', '# SIL # M AA1 T AA1 # SIL',
           '# SIL # IY1 T # Y IY1 # SIL', '# SIL # S # T # SIL']
    names = [x for x in npf.names if x != '+NOISE+']
    for _ in range(150):
        toks = ['#', 'SIL', '#']
        for _w in range(rnd.randint(1, 5)):
            toks += [rnd.choice(names) for _ in range(rnd.randint(1, 5))] + ['#']
        phr.append(' '.join(toks + ['SIL']))
    with open(os.path.join(d, 'phrases.txt'), 'w', newline='\n') as f:
        f.write('\n'.join(phr) + '\n')
    cases.append(d)
    return cases


def check(root=DEFAULT_ROOT):
    return cart.check_synthetic(root)


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'build'
    root = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_ROOT
    if cmd == 'build':
        for c in build(root):
            print(c)
    else:
        sys.exit(0 if check(root) else 1)
