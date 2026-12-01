"""Train a letter-to-sound model (EM alignment + IGTree) on the engine-derived lexicon.
Usage: lts_train.py [eval|build]. Prints accuracy figures and sizes only."""
import json, math, os, sys, collections, zlib, time

HERE = os.path.dirname(os.path.abspath(__file__))
VOW = set('AA AE AH AO AW AY EH ER EY IH IY OW OY UH UW'.split())


def load():
    d = json.load(open(os.path.join(HERE, 'corpus', 'lex_raw.json'), encoding='utf-8'))
    out = {}
    for w, p in d.items():
        if not p or '#' in p:
            continue
        out[w] = p.split()
    return out


def align_all(lex, iters=6):
    """Viterbi EM: each letter emits 0, 1 or 2 phones."""
    cnt = collections.Counter()
    for w, ph in lex.items():
        for c in set(w):
            for p in set(ph):
                cnt[(c, p)] += 1
        for c in set(w):
            cnt[(c, '')] += 1
    def norm(cnt):
        tot = collections.Counter()
        for (c, ch), v in cnt.items():
            tot[c] += v
        return {k: math.log(v / tot[k[0]]) for k, v in cnt.items()}
    lp = norm(cnt)
    pen2 = math.log(0.02)
    res = {}
    for it in range(iters):
        new = collections.Counter()
        res = {}
        for w, ph in lex.items():
            n, m = len(w), len(ph)
            if m > 2 * n:
                continue
            NEG = -1e18
            sc = [[NEG] * (m + 1) for _ in range(n + 1)]
            bk = [[0] * (m + 1) for _ in range(n + 1)]
            sc[0][0] = 0.0
            for i in range(n):
                c = w[i]
                row, nrow, nbk = sc[i], sc[i + 1], bk[i + 1]
                for j in range(m + 1):
                    s = row[j]
                    if s <= NEG:
                        continue
                    v = s + lp.get((c, ''), -20.0)
                    if v > nrow[j]:
                        nrow[j] = v; nbk[j] = 0
                    if j < m:
                        v = s + lp.get((c, ph[j]), -20.0)
                        if v > nrow[j + 1]:
                            nrow[j + 1] = v; nbk[j + 1] = 1
                    if j + 1 < m:
                        v = s + lp.get((c, ph[j] + ' ' + ph[j + 1]), pen2 - 20.0 if it == 0 else -30.0)
                        if it == 0:
                            v = s + lp.get((c, ph[j]), -20.0) + lp.get((c, ph[j + 1]), -20.0) + pen2
                        if v > nrow[j + 2]:
                            nrow[j + 2] = v; nbk[j + 2] = 2
            if sc[n][m] <= NEG / 2:
                continue
            chunks = []
            j = m
            for i in range(n, 0, -1):
                k = bk[i][j]
                chunks.append(' '.join(ph[j - k:j]))
                j -= k
            chunks.reverse()
            res[w] = chunks
            for c, ch in zip(w, chunks):
                new[(c, ch)] += 1
        for k in list(new):
            new[k] += 0.1
        lp = norm(new)
    return res


PAD = '_'
OFFS = [0, 1, -1, 2, -2, 3, -3, 4, -4, 5, -5]


def feats(w, i):
    s = PAD * 6 + w + PAD * 6
    return [s[i + 6 + o] for o in OFFS]


def build_igtree(insts, order):
    """insts: list of (feature list, class). Returns nested node [default, {val: node}]."""
    def default(cls):
        return cls.most_common(1)[0][0]
    root_cls = collections.Counter(c for _, c in insts)
    def grow(items, depth, parent_def):
        cls = collections.Counter(c for _, c in items)
        d = default(cls)
        node = [d, {}]
        if len(cls) == 1 or depth >= len(order):
            return node
        f = order[depth]
        groups = collections.defaultdict(list)
        for x in items:
            groups[x[0][f]].append(x)
        for v, g in groups.items():
            ch = grow(g, depth + 1, d)
            if ch[1] or ch[0] != d:
                node[1][v] = ch
        return node
    return grow(insts, 0, None)


def predict_tree(tree, fv, order):
    node = tree
    for f in order:
        nxt = node[1].get(fv[f])
        if nxt is None:
            break
        node = nxt
    return node[0]


def gain_order(insts):
    """Order features by information gain ratio (IGTree)."""
    def ent(cnt):
        t = sum(cnt.values())
        return -sum(v / t * math.log(v / t) for v in cnt.values())
    base = ent(collections.Counter(c for _, c in insts))
    gains = []
    nf = len(insts[0][0])
    for f in range(nf):
        by = collections.defaultdict(collections.Counter)
        for fv, c in insts:
            by[fv[f]][c] += 1
        tot = len(insts)
        h = sum(sum(cn.values()) / tot * ent(cn) for cn in by.values())
        si = ent(collections.Counter({k: sum(v.values()) for k, v in by.items()}))
        gains.append(((base - h) / (si or 1), f))
    return [f for g, f in sorted(gains, reverse=True)]


def instances(al):
    out = []
    for w, chunks in al.items():
        for i, ch in enumerate(chunks):
            out.append((feats(w, i), ch))
    return out


def lts(tree, order, w):
    ph = []
    for i in range(len(w)):
        ch = predict_tree(tree, feats(w, i), order)
        if ch:
            ph.extend(ch.split())
    return ph


def lev(a, b):
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[-1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def held_out(w):
    return zlib.crc32(w.encode()) % 10 == 0


if __name__ == '__main__':
    mode = sys.argv[1] if len(sys.argv) > 1 else 'eval'
    lex = load()
    t0 = time.time()
    al = align_all(lex)
    print('aligned %d/%d words in %.0fs' % (len(al), len(lex), time.time() - t0))
    train = {w: c for w, c in al.items() if not held_out(w)}
    test = [w for w in lex if held_out(w)]
    insts = instances(train)
    order = gain_order(insts)
    print('feature order (offsets)', [OFFS[f] for f in order], 'instances', len(insts))
    tree = build_igtree(insts, order)
    def count(n):
        return 1 + sum(count(c) for c in n[1].values())
    print('tree nodes', count(tree))
    ok = 0; perr = 0; ptot = 0; ok_nostress = 0
    for w in test:
        p = lts(tree, order, w)
        r = lex[w]
        ok += p == r
        strip = lambda q: [x.rstrip('01') for x in q]
        ok_nostress += strip(p) == strip(r)
        perr += lev(p, r); ptot += len(r)
    print('held-out words %d: word acc %.1f%%, word acc ignoring stress %.1f%%, phone error rate %.1f%%' % (
        len(test), 100.0 * ok / len(test), 100.0 * ok_nostress / len(test), 100.0 * perr / ptot))
