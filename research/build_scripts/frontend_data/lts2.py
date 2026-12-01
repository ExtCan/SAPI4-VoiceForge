"""ID3 letter-to-sound with extended features and left-to-right decoding."""
import collections, math, sys, os, time, random
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lts_train as L

VL = set('aeiouy')
OFFS = [0, 1, -1, 2, -2, 3, -3, 4, -4]


def groups(w):
    """vowel-group index per letter position (count of vowel groups starting before i)."""
    out = []; g = 0; prev = False
    for c in w:
        v = c in VL
        if v and not prev:
            g += 1
        out.append(g); prev = v
    return out, g


def feats(w, i, prev_ch, stressed, gi=None):
    s = '_' * 5 + w + '_' * 5
    gr, ng = gi if gi else groups(w)
    before = gr[i] - (1 if w[i] in VL else 0)
    after = ng - gr[i]
    return [s[i + 5 + o] for o in OFFS] + [min(before, 4), min(after, 4), prev_ch, stressed, w[-2:], min(ng, 5)]


NF = len(OFFS) + 6


def instances(al):
    out = []
    for w, chunks in al.items():
        gi = groups(w)
        prev = '^'; st = 0
        for i, ch in enumerate(chunks):
            out.append((feats(w, i, prev, st, gi), ch))
            prev = ch or '-'
            if '1' in ch:
                st = 1
    return out


def ent(cnt, tot):
    return -sum(v / tot * math.log(v / tot) for v in cnt.values() if v)


def build(insts, min_n=2):
    def grow(items, used):
        cls = collections.Counter(c for _, c in items)
        d = cls.most_common(1)[0][0]
        n = len(items)
        if len(cls) == 1 or n < min_n:
            return [d, None, {}]
        h0 = ent(cls, n)
        best = None
        for f in range(NF):
            if f in used:
                continue
            by = collections.defaultdict(collections.Counter)
            for fv, c in items:
                by[fv[f]][c] += 1
            if len(by) < 2:
                continue
            h = sum(sum(cn.values()) / n * ent(cn, sum(cn.values())) for cn in by.values())
            si = ent(collections.Counter({k: sum(v.values()) for k, v in by.items()}), n)
            g = (h0 - h) / si if si > 0 else 0
            if best is None or g > best[0]:
                best = (g, f)
        if best is None or best[0] <= 1e-9:
            return [d, None, {}]
        f = best[1]
        sub = collections.defaultdict(list)
        for x in items:
            sub[x[0][f]].append(x)
        node = [d, f, {}]
        for v, g in sub.items():
            ch = grow(g, used | {f})
            if ch[2] or ch[0] != d:
                node[2][v] = ch
        if not node[2]:
            node[1] = None
        return node
    return grow(insts, frozenset())


def predict(node, fv):
    while node[1] is not None:
        nxt = node[2].get(fv[node[1]])
        if nxt is None:
            break
        node = nxt
    return node[0]


def lts(tree, w):
    gi = groups(w)
    prev = '^'; st = 0; ph = []
    for i in range(len(w)):
        ch = predict(tree, feats(w, i, prev, st, gi))
        if ch:
            ph.extend(ch.split())
        prev = ch or '-'
        if '1' in ch:
            st = 1
    return ph


def count(n):
    return 1 + sum(count(c) for c in n[2].values())


if __name__ == '__main__':
    lex = L.load()
    al = L.align_all(lex)
    train = {w: c for w, c in al.items() if not L.held_out(w)}
    test = [w for w in lex if L.held_out(w)]
    t0 = time.time()
    tree = build(instances(train))
    print('built in %.0fs, nodes %d' % (time.time() - t0, count(tree)))
    ok = ok2 = perr = ptot = 0
    strip = lambda q: [x.rstrip('01') for x in q]
    for w in test:
        p = lts(tree, w); r = lex[w]
        ok += p == r; ok2 += strip(p) == strip(r)
        perr += L.lev(p, r); ptot += len(r)
    print('held-out %d: word acc %.1f%%, ignoring stress %.1f%%, PER %.1f%%' % (len(test), 100. * ok / len(test), 100. * ok2 / len(test), 100. * perr / ptot))
