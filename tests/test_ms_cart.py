"""Tests for voiceforge.ms.cart (PhoneFile, TreeImage, Senone, AltUnits, lookup, pipeline, builders).

The oracle tests replay outputs of the ORIGINAL msttssyn.dll recorded by research/ms_cart/oracle
(fixtures in tests/data/ms_cart): every (phone, left, right, word position) lookup of the three
voices and the engine's own segment pipeline on 3 x 415 phrases, plus 7 synthetic stream sets
written by the prototype builders and loaded by the real engine."""
import json
import os
import random
import struct
import unittest

import numpy as np

from voiceforge import cfb, paths
from voiceforge.errors import FormatError
from voiceforge.ms import cart as C

ORACLE_TAG = {'sam': 'sam', 'mary': 'female', 'mike': 'male'}
_CACHE = {}


def streams(v):
    if v not in _CACHE:
        try:
            _CACHE[v] = cfb.CompoundFile.open(paths.stock_ms_voice(v)).streams()
        except (FileNotFoundError, KeyError):
            raise unittest.SkipTest('stock MS voices not found (set VOICEFORGE_PACK)')
    return _CACHE[v]


def model(v):
    s = streams(v)
    pf = C.PhoneFile.parse(s['PhoneFile'])
    tree = C.TreeImage.parse(s['TreeImage'], pf.n_base)
    sen = C.SenoneTable.parse(s['Senone'])
    alt = C.AltUnits.parse(s['AltUnits'], pf.n_base) if 'AltUnits' in s else None
    return pf, tree, sen, alt


ORACLE_FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'ms_cart')


def oracle_dir():
    """Ground-truth dumps of the real engine's Tree_Lookup and segmenting pipeline
    (research/ms_cart/oracle/cart_oracle.c), shipped as test fixtures."""
    return ORACLE_FIXTURES if os.path.isdir(ORACLE_FIXTURES) else None


def errors(msgs):
    return [m for m in msgs if m.startswith('error')]


def compare_pipeline(pf, tree, sen, alt, phrases_path, oracle_path):
    """(bad, total, phrases) of phones_to_units() against the engine's pipeline output."""
    with open(phrases_path) as f:
        phrases = [line.split() for line in f if line.strip()]
    with open(oracle_path) as f:
        lines = [line.rstrip('\n') for line in f]
    blocks = []
    for line in lines[1:]:
        if line.startswith('PHRASE'):
            blocks.append((line.split()[1:], []))
        elif line.startswith('SEG'):
            _, _k, ph, s, forced, unit = line.split()
            blocks[-1][1].append((ph, int(s), int(forced), int(unit)))
    bad = tot = 0
    for toks, (final, segs_e) in zip(phrases, blocks):
        mine = C.phones_to_units(pf, tree, sen, alt, toks)
        fin = [x for x in final if x not in ('#', '\\')]
        if [s['phone'] for s in mine] != fin or len(mine) != len(segs_e):
            bad += max(len(mine), len(segs_e))
            tot += max(len(mine), len(segs_e))
            continue
        for s, (ph, sn, forced, unit) in zip(mine, segs_e):
            tot += 1
            mf = s['forced'] if s['forced'] < 0x8000 else s['forced'] - 0x10000
            mu = s['unit'] if s['unit'] is not None else -9999
            bad += (s['phone'], s['senone'], mf, mu) != (ph, sn, forced, unit)
    return bad, tot, len(blocks)


class TestRoundTrip(unittest.TestCase):
    def test_binary_and_json(self):
        for v in ORACLE_TAG:
            s = streams(v)
            pf, tree, sen, alt = model(v)
            self.assertEqual(pf.to_bytes(), s['PhoneFile'])
            self.assertTrue(all(e.raw is None and e.layout is None for e in pf.entries),
                            'every PhoneFile line must be regenerated from the column layout')
            self.assertEqual(tree.to_bytes(), s['TreeImage'])
            self.assertEqual(sen.to_bytes(), s['Senone'])
            j = json.loads(json.dumps(tree.to_json(pf)))
            self.assertEqual(C.TreeImage.from_json(j, pf).to_bytes(), s['TreeImage'])
            self.assertEqual(C.PhoneFile.from_json(json.loads(json.dumps(pf.to_json()))).to_bytes(), s['PhoneFile'])
            self.assertEqual(C.SenoneTable.from_json(json.loads(json.dumps(sen.to_json()))).to_bytes(), s['Senone'])
            if alt is not None:
                self.assertEqual(alt.to_bytes(), s['AltUnits'])
                self.assertEqual(C.AltUnits.from_json(json.loads(json.dumps(alt.to_json(pf))), pf).to_bytes(),
                                 s['AltUnits'])
            self.assertEqual(pf.validate() + tree.validate(pf), [])

    def test_shipped_facts(self):
        expect = {'sam': (52, 3324, 6616, 9386), 'mary': (58, 3288, 6612, 9479), 'mike': (58, 3288, 6612, 9479)}
        for v, (nbase, rows, nodes, shorts) in expect.items():
            pf, tree, sen, alt = model(v)
            self.assertEqual((pf.n_base, len(tree.rows), tree.total_nodes(), tree.total_shorts()),
                             (nbase, rows, nodes, shorts), v)
            self.assertEqual(tree.n_units, 3333)
            self.assertEqual(len(sen.records), 3333)
            self.assertEqual(tree.sil_index, pf.index('SIL'))
            self.assertEqual(alt is not None, v == 'sam')

    def test_frontend_phones_are_sams_phone_set(self):
        pf, _, _, _ = model('sam')
        self.assertEqual(sorted(C.FRONTEND_PHONES), sorted(n for n in pf.names if n != '+NOISE+'))

    def test_dump_text(self):
        pf, tree, sen, _ = model('mike')
        txt = tree.dump_text(pf, sen)
        self.assertIn('## TREE AA1', txt)
        self.assertIn('(no tree: lookup returns -1)', txt)


class TestLookup(unittest.TestCase):
    def test_spot_checks(self):
        pf, tree, sen, alt = model('sam')
        self.assertEqual(tree.lookup(pf, 'SIL', 'B', 'D'), -1)
        self.assertEqual(tree.lookup(pf, 999, 1, 1), -2)
        self.assertEqual(tree.lookup(pf, 'B', 'SIL', 'AA1', 'x'), -2)
        r = tree.lookup(pf, 'B', 'SIL', 'AA1', 'b')
        self.assertTrue(0 <= r < tree.n_senones(pf.index('B')))
        tr = []
        self.assertEqual(tree.lookup(pf, 'B', 'SIL', 'AA1', 'b', trace=tr), r)
        self.assertEqual(tr[-1][1], 'leaf')
        self.assertEqual(C.unit_id(pf, tree, 'SIL', 'B', 'D'), 0)
        self.assertEqual(C.unit_id(pf, tree, 'B', 'SIL', 'AA1', 'b'), C.unit_number(pf, tree, 'B', r))
        um = C.unit_map(pf, tree)
        self.assertEqual([u for u, _, _ in um], list(range(1, 3334)))
        self.assertEqual(C.lookup(pf, tree, 'B', 'SIL', 'AA1', 'b'), r)

    def test_treeless_quirk(self):
        pf, tree, _, _ = model('mary')
        # SILb has no tree: senone -1 -> unit offsets[p] - nBase (= 3333), SIL itself is unit 0
        self.assertEqual(C.unit_id(pf, tree, 'SILb', 'AA1', 'B'), 3333)

    def test_exhaustive_engine_oracle(self):
        d = oracle_dir()
        if d is None:
            self.skipTest('tests/data/ms_cart oracle fixtures not found')
        total = 0
        for v, tag in ORACLE_TAG.items():
            p = os.path.join(d, '%s_oracle.bin' % tag)
            if not os.path.isfile(p):
                self.skipTest('oracle dump missing: %s' % p)
            pf, tree, _, _ = model(v)
            with open(p, 'rb') as f:
                n = struct.unpack('<i', f.read(4))[0]
                eng = np.frombuffer(f.read(), '<i2').reshape(n, n, n, 4)
            for ph in range(n):
                mismatches = int((tree.lookup_table(pf, ph) != eng[ph]).sum())
                self.assertEqual(mismatches, 0, '%s phone %d' % (v, ph))
            rnd = random.Random(1)
            for _ in range(2000):
                ph, lf, rt, w = rnd.randrange(n), rnd.randrange(n), rnd.randrange(n), rnd.randrange(4)
                self.assertEqual(tree.lookup(pf, ph, lf, rt, [0, 'b', 'e', 's'][w]), eng[ph, lf, rt, w])
            total += n ** 3 * 4
        self.assertEqual(total, 562432 + 2 * 780448)

    def test_pipeline_engine_oracle(self):
        d = oracle_dir()
        if d is None:
            self.skipTest('tests/data/ms_cart oracle fixtures not found')
        segs = 0
        for v, tag in ORACLE_TAG.items():
            pp = os.path.join(d, '%s_pipeline_phrases.txt' % tag)
            po = os.path.join(d, '%s_pipeline_oracle.txt' % tag)
            if not (os.path.isfile(pp) and os.path.isfile(po)):
                self.skipTest('pipeline oracle missing')
            bad, tot, nph = compare_pipeline(*model(v), pp, po)
            self.assertEqual(bad, 0, v)
            self.assertEqual(nph, 415)
            segs += tot
        self.assertEqual(segs, 17752)

    def test_synthetic_engine_oracle(self):
        """Stream sets authored by the builders (flags 2/3, STATEID, every AltUnits opcode, ...)."""
        d = oracle_dir()
        sd = os.path.join(d, 'synthetic') if d else None
        if not sd or not os.path.isdir(sd):
            self.skipTest('synthetic oracle data missing')
        sam_senone = streams('sam')['Senone']
        cases = 0
        for name in ('trivial', 'symbolic', 'flags2', 'flags3', 'stateid', 'altops', 'authored'):
            cd = os.path.join(sd, name)
            if not os.path.isdir(cd):
                continue

            def rd(stream):
                p = os.path.join(cd, stream + '.bin')
                if not os.path.isfile(p):
                    return None
                with open(p, 'rb') as f:
                    return f.read()
            pf = C.PhoneFile.parse(rd('PhoneFile'))
            tree = C.TreeImage.parse(rd('TreeImage'), pf.n_base)
            self.assertEqual(tree.to_bytes(), rd('TreeImage'), name)
            sen = C.SenoneTable.parse(rd('Senone') or sam_senone)
            alt = C.AltUnits.parse(rd('AltUnits'), pf.n_base) if rd('AltUnits') else None
            if alt is not None:
                self.assertEqual(alt.to_bytes(), rd('AltUnits'), name)
            self.assertEqual(errors(tree.validate(pf) + pf.validate()), [], name)
            ob = os.path.join(cd, 'oracle.bin')
            with open(ob, 'rb') as f:
                n, ns = struct.unpack('<ii', f.read(8))
                eng = np.frombuffer(f.read(), '<i2').reshape(ns, n, n, n, 4)
            for st in range(ns):
                for ph in range(n):
                    self.assertEqual(int((tree.lookup_table(pf, ph, st) != eng[st, ph]).sum()), 0, (name, st, ph))
            po = os.path.join(cd, 'pipeline_oracle.txt')
            if os.path.isfile(po):
                bad, tot, _ = compare_pipeline(pf, tree, sen, alt, os.path.join(cd, 'phrases.txt'), po)
                self.assertEqual(bad, 0, name)
            cases += 1
        self.assertEqual(cases, 7)


class TestAltUnits(unittest.TestCase):
    def test_sam_phrases(self):
        pf, tree, sen, alt = model('sam')
        toks = ('# HH EH0 L OW1 # SIL # AY1 # AE1 M # M ER1 L IH0 N # SIL # Y AO1 R # W IH1 N D OW0 Z # '
                'AH0 S IH1 S T AH0 N T # SIL').split()
        segs = C.phones_to_units(pf, tree, sen, alt, toks)
        self.assertEqual([s['unit'] for s in segs[:4]], [3334, 3335, 3336, 3337])
        self.assertEqual(segs[1]['phone'], 'AW1')                       # 0xC000 substitution
        self.assertEqual(segs[1]['altunits'], 1)
        segs2 = C.phones_to_units(pf, tree, sen, alt, '# SIL # M ER1 L IH0 N # SIL'.split())
        self.assertEqual([s['unit'] for s in segs2][2:5], [3363, 3364, 3365])
        plain = C.phones_to_units(pf, tree, sen, alt, toks, use_altunits=False)
        self.assertTrue(all(s['unit'] <= 3333 for s in plain))
        self.assertEqual(sorted(set(alt.forced_units()) - {0}), list(range(3334, 3366)))
        self.assertEqual(alt.validate(pf, tree.n_units), [])

    def test_validate(self):
        pf, tree, _, alt = model('sam')
        e = next(e for _, _, e in alt.entries())
        e.repl = b''
        self.assertTrue(errors(alt.validate(pf, tree.n_units)))


class TestBuilders(unittest.TestCase):
    def test_decision_list_tree(self):
        spf, stree, _, _ = model('sam')
        names = ['+NOISE+', 'SIL', '#', 'AA1', 'IY1', 'UW1', 'AH0', 'IH0', 'ER1', 'EH1', 'AE1', 'OW1', 'AY1',
                 'P', 'T', 'K', 'B', 'D', 'G', 'M', 'N', 'NG', 'S', 'Z', 'SH', 'F', 'V', 'TH', 'DH', 'HH',
                 'L', 'R', 'W', 'Y', 'CH', 'JH', 'ZH', 'AO1', 'UH1', 'EY1', 'OY1']
        rules = {'T': [{'wp': ['E', 'S'], 'right': ['SIL']}, {'left': ['VOWEL'], 'right': ['VOWEL']}, {}],
                 'AA1': [{'left': ['NASAL']}, {'right': ['!VOWEL'], 'wp': ['B']}, {'right': ['#']}, {}],
                 'IY1': [{'any_of': [{'wp': ['S']}, {'left': ['SIL'], 'right': ['T', 'D']}]}, {}]}
        pf = C.build_phonefile(names)
        tree = C.build_decision_list_tree(pf, rules, template=stree, template_pf=spf)
        self.assertEqual(tree.validate(pf), [])
        self.assertEqual(pf.validate(), [])
        self.assertEqual(C.TreeImage.parse(tree.to_bytes(), pf.n_base).to_bytes(), tree.to_bytes())
        self.assertEqual(C.PhoneFile.parse(pf.to_bytes()).to_bytes(), pf.to_bytes())
        self.assertEqual(tree.lookup(pf, 'T', 'AA1', 'SIL', 'e'), 0)
        self.assertEqual(tree.lookup(pf, 'T', 'AA1', 'IY1', 0), 1)
        self.assertEqual(tree.lookup(pf, 'T', 'S', 'K', 0), 2)
        self.assertEqual(tree.lookup(pf, 'AA1', 'M', 'T', 0), 0)
        self.assertEqual(tree.lookup(pf, 'AA1', 'T', 'K', 'b'), 1)
        self.assertEqual(tree.lookup(pf, 'AA1', 'T', 'IY1', 'e'), 2)       # '#' phone: word-final right
        self.assertEqual(tree.lookup(pf, 'IY1', 'K', 'K', 's'), 0)
        self.assertEqual(tree.lookup(pf, 'IY1', 'SIL', 'D', 0), 0)
        self.assertEqual(tree.lookup(pf, 'IY1', 'K', 'D', 0), 1)
        self.assertEqual(tree.lookup(pf, 'SIL', 'K', 'D', 0), -1)
        self.assertEqual(tree.n_units, sum(len(rules.get(n, [{}])) for n in names
                                           if n not in ('SIL', '+NOISE+', '#')) + 1)  # '#' gets one unit
        sen = C.build_senones(pf, tree, dur_ms={'T': [50, 60, 70]})
        self.assertEqual(len(sen.records), tree.n_units)
        self.assertEqual(sen.get('T', 2).dur_mean, 70.0)
        self.assertAlmostEqual(sen.records[0].gain, 1.0)
        segs = C.phones_to_units(pf, tree, sen, None, '# K AA1 T # SIL'.split())
        self.assertEqual(segs[2]['unit'], C.unit_number(pf, tree, 'T', 0))
        self.assertEqual(segs[2]['dur_mean_ms'], 50.0)

    def test_trivial_tree_and_wide_masks(self):
        names = list(C.ARPABET_SET) + ['X%d' % i for i in range(70 - len(C.ARPABET_SET))]
        pf = C.build_phonefile(names)
        tree = C.build_trivial_tree(pf)
        self.assertEqual(tree.nwords, 3)
        self.assertEqual(tree.validate(pf), [])
        self.assertEqual(tree.lookup(pf, 'X5', 'B', 'X9'), 0)
        j = json.loads(json.dumps(tree.to_json(pf)))
        self.assertEqual(C.TreeImage.from_json(j, pf).to_bytes(), tree.to_bytes())


class TestValidation(unittest.TestCase):
    def test_declared_totals(self):
        pf, tree, _, _ = model('sam')
        tree.declared_nnodes += 100                     # larger is fine (reviewer test in the engine)
        tree.declared_nshorts += 100
        self.assertEqual(errors(tree.validate(pf)), [])
        tree.declared_nnodes = tree.total_nodes() - 1
        self.assertTrue(any('node count' in e for e in errors(tree.validate(pf))))

    def test_phonefile_rules(self):
        pf = C.build_phonefile(['+NOISE+', 'SIL', 'AA1'])
        pf.entries[2].type = -2
        self.assertTrue(any('type -2' in e for e in pf.validate()))
        pf = C.build_phonefile(['+NOISE+', 'AA1'])
        self.assertTrue(any('no SIL' in e for e in pf.validate()))
        pf = C.build_phonefile(['SIL', 'TOOLONGNAME'])
        self.assertTrue(any('1..7' in e for e in pf.validate()))
        with self.assertRaises(FormatError):
            C.PhoneFile.parse(b'AA 0 1\r\n')

    def test_tree_rules(self):
        pf, tree, _, _ = model('mike')
        p = pf.index('T')
        leaf = next(n for n in tree.trees[p][0].nodes if n.is_leaf)
        leaf.no = tree.n_senones(p)
        self.assertTrue(any('outside' in e for e in errors(tree.validate(pf))))
        pf, tree, _, _ = model('mike')
        tree.sil_index = 3
        self.assertTrue(any('sil_index' in e for e in errors(tree.validate(pf))))
        pf, tree, _, _ = model('mike')
        tree.n_units += 1
        self.assertTrue(any('n_units' in e for e in errors(tree.validate(pf))))
        with self.assertRaises(FormatError):
            C.TreeImage.parse(streams('mike')['TreeImage'][:-3], pf.n_base)

    def test_cycle_is_an_error_and_lookups_stop(self):
        """Review: a node loop passed validate() and hung the engine and our lookups."""
        pf, tree, _, _ = model('sam')
        self.assertEqual(errors(tree.validate(pf)), [])
        for ts in tree.trees:                               # the stock trees are loop-free
            for tr in ts:
                self.assertIsNone(tree.find_cycle(tr))
        p = pf.index('AA1')
        root = tree.trees[p][0].nodes[0]
        root.yes = root.no = 0                              # root -> root
        self.assertTrue(any('cycle' in e for e in errors(tree.validate(pf))))
        with self.assertRaises(FormatError):
            tree.lookup(pf, 'AA1', 'K', 'R')
        with self.assertRaises(FormatError):
            tree.lookup_table(pf, p)
        pf, tree, _, _ = model('sam')                       # a deeper loop: some internal node -> root
        nodes = tree.trees[p][0].nodes
        deep = max((i for i, n in enumerate(nodes) if not n.is_leaf), key=lambda i: i)
        nodes[deep].no = 0
        nodes[deep].yes = 0
        cyc = tree.find_cycle(tree.trees[p][0])
        self.assertIsNotNone(cyc)
        self.assertEqual(cyc[0], cyc[-1])
        self.assertTrue(any('cycle' in e for e in errors(tree.validate(pf))))
        with self.assertRaises(FormatError):
            tree.lookup_table(pf, p)

    def test_offsets_shift_below_unit_one(self):
        pf, tree, _, _ = model('mike')
        ranges = [r for r in (tree.unit_range(p, pf.n_base) for p in range(tree.nph)) if r]
        self.assertEqual((min(r[0] for r in ranges), max(r[1] for r in ranges)), (1, tree.n_units))
        tree.offsets = [o - 20 for o in tree.offsets]
        self.assertTrue(any('units start at 1' in e for e in errors(tree.validate(pf))))

    def test_n_senones_bounds_safe(self):
        pf, tree, _, _ = model('mike')
        self.assertEqual(tree.n_senones(tree.nph), 0)
        self.assertEqual(tree.n_senones(-1), 0)
        tree.offsets.pop()
        self.assertEqual(tree.n_senones(tree.nph - 1), 0)
        self.assertTrue(errors(tree.validate(pf)))


class TestAltUnitsZeroPhone(unittest.TestCase):
    def test_phone_zero_rejected(self):
        """Review: phone id 0 terminates the NUL-terminated lists and corrupted the stream."""
        pf, tree, _, alt = model('sam')
        e = next(e for _, _, e in alt.entries())
        e.repl = bytes([0]) + e.repl[1:]
        self.assertTrue(any('phone id 0' in m for m in errors(alt.validate(pf, tree.n_units))))
        with self.assertRaises(FormatError):
            alt.to_bytes()
        pf, tree, _, alt = model('sam')
        e = next(e for _, _, e in alt.entries())
        e.pattern = e.pattern[:2] + bytes([0]) + e.pattern[3:]
        self.assertTrue(any('phone id 0' in m and 'pattern' in m for m in errors(alt.validate(pf, tree.n_units))))
        with self.assertRaises(FormatError):
            alt.to_bytes()


if __name__ == '__main__':
    unittest.main()
