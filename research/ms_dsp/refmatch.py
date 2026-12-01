"""refmatch.py - recover, period by period, what the REAL engine did in a SAPI4 reference render
(Decompiled/reference/sapi4oracle/...), and so check synth.py against actual engine output.

Because the back-end is deterministic, every new pitch period in the real output is
    y = ring(filter memory) + amp * allpole(A_j, place_period(exc_j, Ls_j, Lt))
for some source frame j of the current unit, a new length Lt and an amplitude.  Starting from a
known state (filter memory zero right after a silence; noise read position 0 at the start of a
fresh process) the tool searches, for each successive period: the unit (only when the current
unit is exhausted), the source frame, reversal, Lt, and the least-squares amp.  The recovered Lt
gives the engine's F0 for that period (F0 in (sr/(Lt+1), sr/Lt]) and amp the amplitude target.
An RMS error at int16-rounding level (~0.3) with all samples int16-identical means that
synth.py reproduces the engine's output for that period.

    py -I refmatch.py <ref.wav> <voice> <start_sample> <n_periods> --phones HH,EH0,L,OW1
"""
import argparse
import os
import sys
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import synth  # noqa: E402


def read_wav(p):
    w = wave.open(p)
    return np.frombuffer(w.readframes(w.getnframes()), '<i2').astype(np.float64)


def filt(a, x, mem):
    """all-pole filter in double; mem = list of order+1 (mem[1..] = past outputs)."""
    m = list(mem)
    out = np.zeros(len(x))
    p = len(a) - 1
    for i in range(len(x)):
        v = x[i]
        for k in range(p, 0, -1):
            v -= a[k] * m[k]
        for k in range(p, 1, -1):
            m[k] = m[k - 1]
        m[1] = v
        out[i] = v
    return out, m


def impulse_response(a, n):
    h, _ = filt(a, np.r_[1.0, np.zeros(n - 1)], [0.0] * len(a))
    return h


class Tracker:
    def __init__(self, inv, ref, start):
        self.inv, self.ref, self.pos = inv, ref, start
        self.mem = [0.0] * (inv.order + 1)
        self.noise_pos = 0
        self.rows = []
        self._dec = {}

    def decode(self, u, noise_pos):
        key = (u, noise_pos)
        if key not in self._dec:
            st = synth.SynthState(self.inv)
            st.noise_pos = noise_pos
            d = synth.decode_unit(self.inv, u, st)
            d.noise_after = st.noise_pos
            d.starts = np.concatenate([[0], np.cumsum([abs(int(v)) for v in d.periods])]).astype(int)
            d.h = {}
            self._dec[key] = d
        return self._dec[key]

    def best_for_frame(self, dec, j):
        Ls = abs(int(dec.periods[j]))
        a = dec.lpc[j].astype(np.float64)
        if j not in dec.h:
            dec.h[j] = impulse_response(a, 2 * Ls + 2)
        h = dec.h[j]
        seg = dec.exc[dec.starts[j]:dec.starts[j] + Ls]
        opts = [(Ls, False), (Ls, True)] if dec.periods[j] < 0 else [(Lt, False) for Lt in range(max(2, Ls // 2), 2 * Ls + 1)]
        ring_full, _ = filt(a, np.zeros(2 * Ls + 1), self.mem)
        best = None
        for Lt, rev in opts:
            r = self.ref[self.pos:self.pos + Lt]
            if len(r) < Lt:
                continue
            x = synth.place_period(seg, Ls, Lt, 1.0, rev, self.inv.fade).astype(np.float64)
            yz = np.convolve(x, h[:Lt])[:Lt]
            ring = ring_full[:Lt]
            den = float(np.dot(yz, yz))
            g = float(np.dot(yz, r - ring) / den) if den > 0 else 0.0
            err = float(np.sqrt(np.mean((ring + g * yz - r) ** 2)))     # RMS in int16 units (0.29 = pure rounding)
            if best is None or err < best[0]:
                best = (err, Lt, rev, g, x)
        return best

    def commit(self, dec, j, Lt, g, x):
        a = dec.lpc[j].astype(np.float64)
        y, self.mem = filt(a, synth.f32(g) * x, self.mem)
        exact = int((synth.to_pcm16(y) == self.ref[self.pos:self.pos + Lt].astype(np.int16)).sum())
        self.pos += Lt
        return exact


def run(ref, inv, start, nper, pool, labels=None, verbose=True):
    tr = Tracker(inv, ref, start)
    cur_u, cur_dec, cur_j = None, None, -1
    total_exact = total = 0
    for _ in range(nper):
        cands = []
        if cur_dec is not None:
            cands += [(cur_u, cur_dec, jj) for jj in range(cur_j, min(cur_dec.n, cur_j + 4))]
        if cur_dec is None or cur_j >= cur_dec.n - 2:
            npos = cur_dec.noise_after if cur_dec is not None else tr.noise_pos
            cands += [(u, tr.decode(u, npos), 0) for u in pool if u != cur_u]
        best = None
        for u, dec, jj in cands:
            b = tr.best_for_frame(dec, jj)
            if b and (best is None or b[0] < best[0]):
                best = (b[0], u, dec, jj) + b[1:]
        if best is None or best[0] > 1.5:
            if verbose:
                print('  stop at sample %d (best err %s)' % (tr.pos, '%.4f' % best[0] if best else '-'))
            break
        err, u, dec, jj, Lt, rev, g, x = best
        if u != cur_u:
            lab = labels[u - 1][0] if labels and u - 1 < len(labels) else '?'
            dflt = labels[u - 1][3] if labels and u - 1 < len(labels) else float('nan')
            if verbose:
                print('unit %d (%s, default amp %.5f, senone mean dur %.2f ms) starts at sample %d' % (
                    u, lab, dflt, labels[u - 1][2] if labels and u - 1 < len(labels) else 0, tr.pos))
            cur_u, cur_dec = u, dec
        cur_j = jj
        exact = tr.commit(dec, jj, Lt, g, x)
        total_exact += exact
        total += Lt
        f0 = '%.1f-%.1f Hz' % (inv.sr / (Lt + 1), inv.sr / Lt) if dec.periods[jj] > 0 else 'unvoiced'
        if verbose:
            print('  @%6d frame %2d (Ls %+4d) -> Lt %3d %-3s amp %.5f rms %.3f int16-exact %3d/%3d  F0 %s' % (
                tr.pos - Lt, jj, int(dec.periods[jj]), Lt, 'rev' if rev else '', g, err, exact, Lt, f0))
    if verbose:
        print('TOTAL int16-identical samples: %d / %d' % (total_exact, total))
    return tr, total_exact, total


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('wav'); ap.add_argument('voice'); ap.add_argument('start', type=int); ap.add_argument('nper', type=int)
    ap.add_argument('--phones', default=None, help='comma list of phones whose units are candidates')
    ap.add_argument('--units', default=None, help='comma list of candidate units')
    a = ap.parse_args()
    inv = synth.load_voice(a.voice)
    labels = synth.senone_labels(os.path.join(os.path.dirname(synth.inv_path_of(a.voice)), 'Senone.bin'))
    if a.units:
        pool = [int(v) for v in a.units.split(',')]
    elif a.phones:
        ph = set(a.phones.split(','))
        pool = [k + 1 for k, l in enumerate(labels) if l[0] in ph]
    else:
        pool = list(range(1, inv.n_units))
    run(read_wav(a.wav), inv, a.start, a.nper, pool, labels)
