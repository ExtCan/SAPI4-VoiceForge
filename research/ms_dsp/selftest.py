"""selftest.py - checks synth.py against the real voice files and (if built) against the original
engine code run in-process by oracle/dspprobe.exe (32-bit harness that LoadLibrary's a copy of
msttssyn.dll and calls the internal routines by address).

    py -I synth.py selftest [--quick]
    py -I selftest.py [--quick] [--write-golden]

Without the oracle the test falls back to golden SHA-1 digests (golden.json) that were recorded
while the oracle comparison passed bit-exactly.
"""
import hashlib
import json
import os
import random
import struct
import subprocess
import sys
import tempfile
from array import array

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import synth  # noqa: E402
import srfft  # noqa: E402

STREAMS = synth.DEFAULT_STREAMS
ORACLE = os.path.join(HERE, 'oracle', 'dspprobe.exe')
ORACLE_DLL = os.path.join(HERE, 'oracle', 'msttssyn_copy.dll')
GOLDEN = os.path.join(HERE, 'golden.json')
VOICE_DIRS = ['sam.vce', 'female.vce', 'male.vce']


class Ctx:
    def __init__(self, write_golden, use_oracle=True):
        self.fail = 0
        self.ok = 0
        self.have_oracle = use_oracle and os.path.exists(ORACLE) and os.path.exists(ORACLE_DLL)
        self.golden = json.load(open(GOLDEN)) if os.path.exists(GOLDEN) else {}
        self.write_golden = write_golden
        self.tmp = tempfile.mkdtemp(prefix='msdsp_')

    def check(self, name, cond, info=''):
        print('  [%s] %s %s' % ('PASS' if cond else 'FAIL', name, info))
        if cond:
            self.ok += 1
        else:
            self.fail += 1

    def oracle(self, *args):
        r = subprocess.run([ORACLE, ORACLE_DLL] + [str(a) for a in args], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError('oracle failed: %s %s' % (args, r.stderr))
        return r.stdout

    def p(self, name):
        return os.path.join(self.tmp, name)

    def compare(self, key, mine, ref_fn):
        """bit-exact compare with oracle output (ref_fn() -> array) or golden digest."""
        mine = np.ascontiguousarray(mine)
        dig = hashlib.sha1(mine.tobytes()).hexdigest()
        if self.have_oracle:
            ref = np.ascontiguousarray(ref_fn())
            same = ref.shape == mine.shape and np.array_equal(ref.view(np.uint8), mine.view(np.uint8))
            info = 'bit-exact vs engine' if same else 'maxdiff %g (n %d vs %d)' % (
                float(np.abs(ref[:len(mine)].astype(float) - mine[:len(ref)].astype(float)).max()) if len(ref) and len(mine) else -1, len(mine), len(ref))
            self.check(key, same, info)
            if same and self.write_golden:
                self.golden[key] = dig
        elif key in self.golden:
            self.check(key, self.golden[key] == dig, 'golden sha1 %s' % dig[:12])
        else:
            print('  [SKIP] %s (no oracle, no golden digest)' % key)


def inv_path(v):
    return os.path.join(STREAMS, v, 'Inventory.bin')


def read_dec(path):
    d = open(path, 'rb').read()
    n, total, order = struct.unpack_from('<3i', d, 0)
    o = 12
    per = np.frombuffer(d, '<f4', n, o); o += 4 * n
    lpc = np.frombuffer(d, '<f4', n * (order + 1), o).reshape(n, order + 1); o += 4 * n * (order + 1)
    g = np.frombuffer(d, '<f4', n, o); o += 4 * n
    exc = np.frombuffer(d, '<f4', total, o)
    return per, lpc, g, exc


def random_script(inv, rng, nseg):
    """random but realistic segment list: units, duration ratio 0.5..2, F0 50..330 Hz contours with
    2..5 points, amplitude 0.2..2, some silences."""
    segs = []
    for _ in range(nseg):
        if rng.random() < 0.12:
            segs.append(synth.Segment(0, round(rng.uniform(0.01, 0.12), 4)))
            continue
        u = rng.randrange(1, inv.n_units)
        if u >= 3334 and inv.n_units == 3365:          # Sam's AltUnits-only units are fine too
            pass
        st = synth.SynthState(inv)
        buf = inv.raw
        pos = int(inv.offsets[u])
        n = struct.unpack_from('<i', buf, pos)[0]
        per, _ = synth.varint_decode(buf, pos + 4, n)
        tot = float(np.abs(per).sum())
        dur = round(tot / inv.sr * rng.uniform(0.5, 2.0), 4)
        k = rng.randrange(2, 6)
        ts = sorted([0.0, 1.0] + [round(rng.random(), 3) for _ in range(k - 2)])
        f0s = [rng.randrange(50, 330) for _ in range(k)]
        am = [round(rng.uniform(0.2, 2.0), 3) for _ in range(k)]
        segs.append(synth.Segment(u, dur, ts, f0s, am))
    return segs


def write_script(path, segs):
    with open(path, 'w') as f:
        for s in segs:
            f.write('%d %r %d %s\n' % (s.unit, s.dur, len(s.t), ' '.join('%r %d %r' % (t, f0, a) for t, f0, a in zip(s.t, s.f0, s.amp))))


def run(quick=False, write_golden=False, use_oracle=True):
    c = Ctx(write_golden, use_oracle)
    rng = random.Random(1234)
    print('oracle harness:', 'FOUND (comparing against the original msttssyn.dll code)' if c.have_oracle else 'not found (golden digests)')

    # ---- primitives
    print('== primitives')
    nprng = np.random.default_rng(7)
    X = (nprng.standard_normal((20, 512)) * nprng.uniform(0.01, 3000, (20, 1))).astype(np.float32)
    mine = np.array([srfft.irvfft_np(x) for x in X])
    X.tofile(c.p('fft_in.f32'))
    c.compare('ifft_512_random', mine, lambda: (c.oracle('ifft', c.p('fft_in.f32'), c.p('fft_out.f32')), np.fromfile(c.p('fft_out.f32'), '<f4').reshape(20, 512))[1])
    np_ref = np.array([synth.halfcomplex_irfft(x) for x in X])
    c.check('ifft == numpy.irfft (fast path) within 1e-6 rel', np.abs(np_ref - mine).max() <= 1e-6 * np.abs(mine).max())

    L = np.sort(nprng.uniform(0.002, 0.49, (40, 20)), axis=1).astype(np.float32)
    L[::5] = L[::5][:, ::-1]                    # some unsorted vectors (engine qsorts them)
    L[1::7, 3], L[1::7, 4] = L[1::7, 4], L[1::7, 3]
    mine = np.array([synth.lsf_to_lpc(v) for v in L])
    L.tofile(c.p('lsf_in.f32'))
    c.compare('lsf_to_lpc_random', mine, lambda: (c.oracle('lsf', c.p('lsf_in.f32'), c.p('lsf_out.f32'), 20), np.fromfile(c.p('lsf_out.f32'), '<f4').reshape(40, 21))[1])

    fade = np.array([synth.f32((np.cos(np.pi / 512 * i) + 1.0) * 0.5) for i in range(512)], np.float32)
    for ls, lt in [(200, 260), (300, 151), (97, 97 * 2), (450, 230), (60, 31)]:
        src = (nprng.standard_normal(ls) * 1000).astype(np.float32)
        src.tofile(c.p('pm_in.f32'))
        mine = synth.map_period(src, ls, lt, fade)
        c.compare('map_period_%d_to_%d' % (ls, lt), mine, lambda: (c.oracle('pmap', c.p('pm_in.f32'), lt, c.p('pm_out.f32')), np.fromfile(c.p('pm_out.f32'), '<f4'))[1])

    # ---- per voice
    for v in VOICE_DIRS:
        print('== voice', v)
        inv = synth.Inventory(inv_path(v))
        c.compare('%s noise table (MSVCRT rand + Box-Muller)' % v, inv.noise, lambda: (c.oracle('noise', inv_path(v), c.p('noise.i8')), np.fromfile(c.p('noise.i8'), np.int8))[1])
        # layout of every unit
        bad = 0
        for u in range(1, inv.n_units):
            buf = inv.raw
            pos = int(inv.offsets[u])
            n = struct.unpack_from('<i', buf, pos)[0]
            per, pos = synth.varint_decode(buf, pos + 4, n)
            pos += n * len(inv.cb_lsf) + 4 * n
            for i in range(n):
                if per[i] > 0:
                    pos += len(inv.cb_delta) if (i > 0 and per[i - 1] >= 0 and inv.cb_delta) else len(inv.cb_abs)
            bad += pos != int(inv.offsets[u + 1]) if u + 1 <= inv.n_units else 0
        c.check('%s unit layout consumes exactly offset[u+1]-offset[u] for all %d units' % (v, inv.n_units - 1), bad == 0, '(%d mismatches)' % bad)
        # decoder vs engine decoder
        units = [1, 2, inv.n_units - 1] + rng.sample(range(1, inv.n_units), 4 if quick else 12)
        for u in units:
            for flags in ((0,) if quick else (0, 1)):
                d = synth.decode_unit(inv, u, synth.SynthState(inv, flags))
                mine = np.concatenate([d.periods, d.lpc.ravel(), d.gains, d.exc]).astype(np.float32)

                def ref(u=u, flags=flags):
                    c.oracle('decode', inv_path(v), u, c.p('dec.bin'), flags)
                    per, lpc, g, exc = read_dec(c.p('dec.bin'))
                    return np.concatenate([per, lpc.ravel(), g, exc]).astype(np.float32)
                c.compare('%s decode unit %d flags %d' % (v, u, flags), mine, ref)
        # full back-end on random prosody scripts
        for trial, flags in enumerate((0,) if quick else (0, 1, 0)):
            segs = random_script(inv, rng, 8 if quick else 25)
            write_script(c.p('segs.txt'), segs)
            st = synth.SynthState(inv, flags)
            mine = synth.render_segments(st, segs)
            c.compare('%s synth script %d (%d segs, flags %d, %d samples)' % (v, trial, len(segs), flags, len(mine)), mine,
                      lambda: (c.oracle('synth', inv_path(v), c.p('segs.txt'), c.p('syn.f32'), flags), np.fromfile(c.p('syn.f32'), '<f4'))[1])
        if v == 'sam.vce':
            sig = mine.copy()
        # fixed edge cases: duplicate time points (x87 inf/nan path), F0 40/400 Hz (period clamps
        # to [Ls/2, 2Ls]), amplitude 0..3, very short segment, silence between voiced units
        edge = [synth.Segment(5, 0.15, [0.0, 0.5, 0.5, 1.0], [120, 140, 90, 100], [1.0] * 4),
                synth.Segment(7, 0.02, [0.0, 1.0], [40, 40], [1.0, 1.0]),
                synth.Segment(0, 0.03),
                synth.Segment(9, 0.4, [0.0, 1.0], [400, 30], [1.0, 1.0]),
                synth.Segment(11, 0.6, [0.0, 0.5, 1.0], [100, 100, 100], [0.0, 3.0, 0.0])]
        write_script(c.p('edge.txt'), edge)
        mine = synth.render_segments(synth.SynthState(inv), edge)
        c.compare('%s synth edge cases' % v, mine, lambda: (c.oracle('synth', inv_path(v), c.p('edge.txt'), c.p('edge.f32')), np.fromfile(c.p('edge.f32'), '<f4'))[1])

    # ---- post-processing and rate converters
    print('== post-processing (CFG effects) and rate converters')
    sig.tofile(c.p('fx.f32'))
    for name, coef in [('fir', [0.25, -0.5, 0.25]), ('iir', [0.3, 0.9, -0.4])]:
        cf = np.array(coef, np.float32)
        cf.tofile(c.p('cf.f32'))
        fn = synth.fir_filter if name == 'fir' else synth.iir_filter
        mine = fn(sig, cf, array('f', [0.0] * len(cf)))
        c.compare('%s post filter' % name, mine, lambda: (c.oracle(name, c.p('fx.f32'), c.p('cf.f32'), c.p('fxo.f32')), np.fromfile(c.p('fxo.f32'), '<f4'))[1])
    for preset in ((2, 5) if quick else range(1, 8)):
        mine = synth.Reverb(preset).process(sig)
        c.compare('reverb preset %d' % preset, mine, lambda: (c.oracle('reverb', c.p('fx.f32'), preset, c.p('fxo.f32')), np.fromfile(c.p('fxo.f32'), '<f4'))[1])
    taps = np.array([0.5, 0.3, 0.15], np.float32)
    taps.tofile(c.p('taps.f32'))
    for preset in (3, 6):
        r = synth.Reverb(preset)
        r.set_taps(taps)
        mine = r.process(sig)
        c.compare('reverb preset %d + CFG type-6 taps' % preset, mine, lambda: (c.oracle('reverb', c.p('fx.f32'), preset, c.p('fxo.f32'), c.p('taps.f32')), np.fromfile(c.p('fxo.f32'), '<f4'))[1])
    for k, kind in enumerate(['22050->8000', '11025->8000', '8000->11025', '22050->16000']):
        r = synth.Resampler(kind)
        mine = np.concatenate([r.process(sig[o:o + 2500]) for o in range(0, len(sig), 2500)])
        c.compare('resampler %s' % kind, mine, lambda: (c.oracle('resample', k, c.p('fx.f32'), c.p('fxo.f32'), 2500), np.fromfile(c.p('fxo.f32'), '<f4'))[1])

    if write_golden and c.have_oracle:
        json.dump(c.golden, open(GOLDEN, 'w'), indent=1, sort_keys=True)
        print('golden digests written to', GOLDEN)
    print('RESULT: %d passed, %d failed' % (c.ok, c.fail))
    return 1 if c.fail else 0


if __name__ == '__main__':
    sys.exit(run(quick='--quick' in sys.argv, write_golden='--write-golden' in sys.argv, use_oracle='--no-oracle' not in sys.argv))
