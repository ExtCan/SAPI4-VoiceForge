"""Morph between two Microsoft voices that share one decision tree (Mary <-> Mike).

ARCHITECTURE.md section 14 / ROADMAP.md B2. Mary and Mike have byte-identical ``TreeImage`` and
``PhoneFile`` streams, so unit *k* of one voice is the same senone (same phone in the same context)
as unit *k* of the other (docs/formats/ms-cart.md: the tree leaf numbers are the Inventory unit
numbers). A morph therefore works unit by unit, and the morphed voice keeps that tree: the
original engine (msttssyn.dll) loads and speaks it like any other ``.vce``.

Per unit k (docs/formats/ms-inventory.md for the frame model, docs/formats/ms-dsp.md for the decoder):

1. **Decode** both units into per-frame parameters: signed period (voiced pitch period or unvoiced
   noise length), the 20 LSFs (sorted as the decoder does, 0x63678470), the gain, and for voiced
   frames the 255-bin excitation spectrum (set A absolute / set B running sum, 0x636719fa; bins
   1..255 of the 512-point half-complex spectrum, ms-dsp.md 5.3).
2. **Align** the frames with DTW (per-unit mean-removed LSFs in kHz, log frame power, voicing and
   relative position in the unit).
3. **Interpolate** along the alignment, laying out new frames pitch-synchronously:
   voiced periods geometrically (log domain), unvoiced lengths linearly, LSFs linearly in the LSF
   domain (an interpolation of two increasing vectors stays increasing), the frame power
   geometrically, the excitation spectra as geometric magnitude + circular phase interpolation.
   The voicing of a frame follows the majority weight (the voiced side wins a tie).
4. **Retrain the codebooks** on the morphed frames: the split-VQ LSF codebooks (Lloyd from the
   nearer voice's codebook) and the set-A / set-B excitation codebooks (Lloyd from the union of
   both voices' entries, at most 255 entries so that :func:`voiceforge.ms.transform.rescale_periods`
   keeps room for its zero entry); then **re-encode** every frame: LSFs by split nearest neighbour,
   the excitation closed-loop (set B codes the difference to the decoder's running spectrum, so the
   error does not accumulate), and the **gain** solved so that the coded frame has the
   interpolated power (power model: Parseval of the gained pulse through 1/A(z) per period; noise
   power times the filter's power gain for unvoiced frames).
5. **Senone** records: duration mean / sd and e1 interpolated linearly; e2 (which the engine
   subtracts from e1 for the default amplitude sqrt(exp(e1 - e2)), cart.SenoneRecord) gets the
   correction that makes the unit's played level the geometric interpolation of the two voices'.
6. **Header**: the base pitch interpolates geometrically, the speed and age linearly, the gender
   follows the nearer voice. The CFG variants are dropped unless asked for.

At ``t = 0`` / ``t = 1`` the result is an exact copy of that voice when ``exact_endpoints`` (the
default); the general path at ``t = 0`` reproduces the first voice's units with the same LSFs and
spectra and float32-rounded gains (near-identical; ``tests/test_ms_morph.py``). The engine
verification (F0 and formant envelope moving monotonically from Mary to Mike) is in
``docs/PERFORMANCE.md``. The total duration is not strictly monotonic in t (phones are realised
in whole pitch periods; neighbouring blends can swap by a few ms).

Extreme blends (``extreme=True``, t from -0.5 to 1.5) do not extrapolate frame pairs; they keep
the nearer voice's frames and push only smooth per-unit differences further, with caps
(:func:`_extrapolate_unit`, :func:`_extreme_levels`).

Sam has his own tree (3365 units, AltUnits), so Sam <-> Mary morphs are refused here; the
adapt-style conversion (:func:`voiceforge.ms.encoder.adapt_voice`) is the route for him.
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ..errors import ValidationError, VoiceForgeError
from . import inventory as inv_mod
from .inventory import Codebook, Inventory, Unit

log = logging.getLogger('voiceforge.ms.morph')

__all__ = ['compatible', 'compatibility_problems', 'morph', 'morph_name', 'MorphCancelled', 'MorphReport',
           'PARAMS', 'NOISE_GAIN']

ProgressFn = Callable[[float, str], None]
CancelFn = Callable[[], bool]

NOISE_GAIN = 0.02            # unvoiced excitation = gain * 0.02 * noise table (0x63671db4, ms-dsp.md 4.2)
MAX_EXC_ENTRIES = 255        # one index byte; one value stays free for transform.rescale_periods' zero entry
MIN_LSF_GAP = 1.2e-3         # cycles/sample; stock entries are >= 2e-3 apart (ms-inventory.md 8)
MAX_VOICED_PERIOD = 1023     # 1024+ reads past the fade table: non-deterministic engine output (ms-dsp.md 6.4)
MIN_VOICED_PERIOD = 2           # stock voices hold voiced frames of 2..7 samples
MAX_EXTREME_LEVEL_DB = 3.0      # extreme blends: a unit gets at most this much quieter than its anchor, never louder
GAP_RATIO = (0.8, 1.5)          # extreme blends: LSF neighbour gaps stay within these times the anchor's
MAX_LSF_SHIFT = 1.25            # extreme blends: an LSF moves by at most this factor from the anchor's
_EPS = 1e-12

#: Parameter descriptions for the GUI / CLI (one-line help each; ``extreme_*`` = range with extreme mode on).
PARAMS: Dict[str, Dict[str, Any]] = {
    't': dict(label='Blend', min=0.0, max=1.0, default=0.5, unit='', extreme_min=-0.5, extreme_max=1.5,
              help='0 = the first voice, 1 = the second voice; in between, every sound is blended frame by frame. '
                   'Beyond 0..1 (extreme mode) the nearer voice is exaggerated away from the other.'),
    'name': dict(label='Name', default=None,
                 help='Name of the new voice (default: "<first>-<second> NN%").'),
    'iters': dict(label='Training passes', min=1, max=40, default=8, unit='',
                  help='Codebook training passes on the blended frames: more is slightly cleaner and slower.'),
    'exact_endpoints': dict(label='Exact at 0 and 1', default=True,
                            help='At blend 0 or 1 return an exact copy of that voice instead of re-coding it.'),
    'keep_variants': dict(label='Keep effect variants', default=False,
                          help='Copy the nearer voice\'s CFG effect variants (Whisper, Hall, RoboSoft...) to the blend.'),
    'exc_entries': dict(label='Excitation codebook size', min=16, max=MAX_EXC_ENTRIES, default=MAX_EXC_ENTRIES,
                        unit='entries', help='Entries per excitation codebook (stock voices use 128; more = closer to the blend).'),
}


class MorphCancelled(VoiceForgeError):
    """The ``cancel`` callback asked :func:`morph` to stop."""


@dataclass
class MorphReport:
    """What :func:`morph` did (``morph(..., return_report=True)``); JSON-able via :meth:`to_dict`."""
    t: float
    a: str
    b: str
    shortcut: bool = False
    units: int = 0
    frames_a: int = 0
    frames_b: int = 0
    frames_out: int = 0
    voiced_out: int = 0
    lsf_rms_hz: float = 0.0             # RMS quantisation error of the morphed LSFs
    exc_snr_db: float = 0.0             # excitation spectrum quantisation SNR (voiced frames)
    seconds: float = 0.0
    base_pitch_hz: int = 0
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return dict(self.__dict__)


# =============================================================================================
# compatibility
# =============================================================================================
def compatibility_problems(a: Any, b: Any) -> List[str]:
    """Why two voices cannot be morphed unit by unit (empty list = compatible).

    Required: identical ``TreeImage`` and ``PhoneFile`` (unit k = the same senone in both),
    identical AltUnits (or none), the same unit count, sample rate, LPC order and FFT size."""
    out: List[str] = []
    try:
        if a.trees.to_bytes() != b.trees.to_bytes():
            out.append('the decision trees (TreeImage) differ, so unit numbers mean different sounds '
                       '(Sam has his own tree; Mary, Mike and voices designed from them share one)')
        if a.phones.to_bytes() != b.phones.to_bytes():
            out.append('the phone sets (PhoneFile) differ')
    except AttributeError as e:
        return ['not a Microsoft voice (%s)' % e]
    alt_a = a.altunits.to_bytes() if getattr(a, 'altunits', None) is not None else b''
    alt_b = b.altunits.to_bytes() if getattr(b, 'altunits', None) is not None else b''
    if alt_a != alt_b:
        out.append('the AltUnits streams differ')
    ia, ib = a.inventory, b.inventory
    if len(ia.units) != len(ib.units):
        out.append('unit counts differ (%d vs %d)' % (ia.n_units, ib.n_units))
    for attr in ('sample_rate', 'lpc_order', 'fft_size'):
        if getattr(ia, attr) != getattr(ib, attr):
            out.append('%s differs (%s vs %s)' % (attr, getattr(ia, attr), getattr(ib, attr)))
    if len(a.senones.records) != len(b.senones.records) or any(
            (x.phone, x.index) != (y.phone, y.index) for x, y in zip(a.senones.records, b.senones.records)):
        out.append('the Senone tables list different records')
    return out


def compatible(a: Any, b: Any) -> bool:
    """True when :func:`morph` can blend ``a`` and ``b`` (same tree, phones, units; see
    :func:`compatibility_problems`). Holds for Mary/Mike and voices designed from either."""
    return not compatibility_problems(a, b)


def morph_name(a: Any, b: Any, t: float) -> str:
    """Default name of a morph: ``'Mary-Mike 50%'`` (the second voice's share)."""
    return '%s-%s %d%%' % (a.name, b.name, int(round(100.0 * t)))


# =============================================================================================
# frame decoding (float64 reference of the decoder 0x636719fa)
# =============================================================================================
class _Layout:
    """Bins of each excitation codebook inside a flat spectrum vector ``R`` of 2*nbins values:
    ``R[k-1] = Re X_k``, ``R[nbins+k-1] = Im X_k`` (k = 1..nbins). A codebook entry of dim 2h at
    start bin k holds ``Re X_k..X_{k+h-1}`` then ``Im X_{k+h-1}..X_k`` (0x6368874c / 0x636887a7)."""

    def __init__(self, cbs: Sequence[Codebook], nbins: int):
        self.idx: List[np.ndarray] = []
        self.dims = [cb.dim for cb in cbs]
        k = 1
        for cb in cbs:
            h = cb.dim // 2
            re = np.arange(k - 1, k - 1 + h)
            im = nbins + np.arange(k + h - 2, k - 2, -1)
            self.idx.append(np.concatenate([re, im]).astype(np.int64))
            k += h
        if k - 1 > nbins:
            raise ValidationError('excitation codebooks cover %d bins, more than %d' % (k - 1, nbins))


@dataclass
class _Frames:
    """Decoded parameters of one unit (one row per frame)."""
    per: np.ndarray          # int64 signed lengths (> 0 voiced period, < 0 unvoiced)
    lsf: np.ndarray          # (nf, p) float64: the concatenated split-VQ vectors the decoder gets (it
                             # sorts the rare unsorted ones itself, 0x63688708; 58 Mary / 152 Mike frames)
    gain: np.ndarray         # float64
    spec: np.ndarray         # (nf, 2*nbins) float64 flat spectra (zero rows for unvoiced frames)
    power: np.ndarray        # per-sample output power (model, see _frame_power)

    @property
    def n(self) -> int:
        return len(self.per)


def _polymul_rows(X: np.ndarray, Y: np.ndarray) -> np.ndarray:
    """Row-wise polynomial products of X (n, a) and Y (n, b) -> (n, a + b - 1)."""
    n, a = X.shape
    b = Y.shape[1]
    out = np.zeros((n, a + b - 1))
    for j in range(b):
        out[:, j:j + a] += X * Y[:, j:j + 1]
    return out


def lsf_to_lpc_rows(lsf: np.ndarray) -> np.ndarray:
    """A(z) = [1, a1..ap] per row of sorted LSFs (cycles/sample), float64; the same polynomial as
    :func:`voiceforge.ms.inventory.lsf_to_lpc` (P/Q product form of 0x63678470), vectorised."""
    lsf = np.atleast_2d(np.asarray(lsf, np.float64))
    n, p = lsf.shape
    c = -2.0 * np.cos(2.0 * np.pi * lsf)
    P = np.ones((n, 1))
    Q = np.ones((n, 1))
    one = np.ones(n)
    for i in range(p):
        sec = np.stack([one, c[:, i], one], axis=1)
        if i % 2 == 0:
            P = _polymul_rows(P, sec)
        else:
            Q = _polymul_rows(Q, sec)
    if p % 2 == 0:
        P = _polymul_rows(P, np.tile([1.0, 1.0], (n, 1)))
        Q = _polymul_rows(Q, np.tile([1.0, -1.0], (n, 1)))
    else:
        Q = _polymul_rows(Q, np.tile([1.0, 0.0, -1.0], (n, 1)))
    return (0.5 * (P + Q))[:, :p + 1]


def _filter_power(lsf: np.ndarray, nfft: int) -> np.ndarray:
    """|1/A(e^jw)|^2 on the nfft/2+1 bins of an nfft-point grid, per row of LSFs (sorted first,
    as the decoder does)."""
    A = lsf_to_lpc_rows(np.sort(lsf, axis=1))
    H = np.abs(np.fft.rfft(A, nfft, axis=1)) ** 2
    return 1.0 / np.maximum(H, _EPS)


def _frame_power(per: np.ndarray, gain: np.ndarray, spec: np.ndarray, lsf: np.ndarray, nfft: int,
                 nbins: int, noise_var: float) -> np.ndarray:
    """Per-sample output power of each frame through 1/A(z) (model used only for ratios).

    Voiced: the gained pulse's energy through the filter (Parseval on the nfft grid,
    ``(2/N) sum_k |g X_k|^2 |H_k|^2``) spread over one period. Unvoiced: ``(0.02 g)^2`` times the
    noise table's mean square times the filter's power gain (mean of |H|^2 over the circle)."""
    Hp = _filter_power(lsf, nfft)
    L = np.abs(per).astype(np.float64)
    voiced = per > 0
    out = np.zeros(len(per))
    if voiced.any():
        X2 = spec[voiced, :nbins] ** 2 + spec[voiced, nbins:] ** 2
        e = (2.0 / nfft) * np.sum(X2 * Hp[voiced, 1:nbins + 1], axis=1)
        out[voiced] = gain[voiced] ** 2 * e / L[voiced]
    uv = ~voiced
    if uv.any():
        h = Hp[uv]
        mean = (h[:, 0] + h[:, -1] + 2.0 * np.sum(h[:, 1:-1], axis=1)) / nfft
        out[uv] = (NOISE_GAIN * gain[uv]) ** 2 * noise_var * mean
    return np.maximum(out, 1e-20)


def _run_starts(per: np.ndarray, has_b: bool) -> np.ndarray:
    """Voiced frames that use set A (start a voiced run): f == 0, period[f-1] < 0, or no set B
    (the test at 0x63671c1c)."""
    voiced = per > 0
    prev_unv = np.concatenate([[True], per[:-1] < 0])
    return voiced & (prev_unv | (not has_b))


def _decode_unit(inv: Inventory, u: Unit, la: _Layout, lb: _Layout, nbins: int, noise_var: float) -> _Frames:
    """Per-frame parameters of one stored unit (spectra as the decoder builds them, float64)."""
    per = u.period.astype(np.int64)
    nf = len(per)
    lsf = inv_mod.unit_lsf(inv, u).astype(np.float64)
    gain = u.gain.astype(np.float64)
    has_b = bool(inv.exc_cb_b)
    isA = _run_starts(per, has_b)
    isB = (per > 0) & ~isA
    C = np.zeros((nf, 2 * nbins))
    for rows, cbs, lay in ((np.nonzero(isA)[0], inv.exc_cb_a, la), (np.nonzero(isB)[0], inv.exc_cb_b, lb)):
        if not len(rows):
            continue
        codes = np.stack([np.asarray(u.exc[f], np.int64) for f in rows])
        for b, (cb, idx) in enumerate(zip(cbs, lay.idx)):
            C[np.ix_(rows, idx)] = cb.data[codes[:, b]].astype(np.float64)
    cs = np.cumsum(C, axis=0)
    start = np.maximum.accumulate(np.where(isA, np.arange(nf), -1))
    base = np.where((start > 0)[:, None], cs[np.maximum(start - 1, 0)], 0.0)
    spec = np.where((per > 0)[:, None], cs - base, 0.0)
    power = _frame_power(per, gain, spec, lsf, inv.fft_size, nbins, noise_var)
    return _Frames(per, lsf, gain, spec, power)


# =============================================================================================
# alignment and interpolation of one unit
# =============================================================================================
def _dtw_path(C: np.ndarray) -> List[Tuple[int, int]]:
    """Minimum-cost monotone path from (0, 0) to (n-1, m-1) with steps (1,0), (0,1), (1,1)."""
    n, m = C.shape
    c = C.tolist()
    inf = float('inf')
    D = [[inf] * (m + 1) for _ in range(n + 1)]
    D[0][0] = 0.0
    for i in range(1, n + 1):
        Di, Dp, ci = D[i], D[i - 1], c[i - 1]
        for j in range(1, m + 1):
            a, b_, d = Dp[j - 1], Dp[j], Di[j - 1]
            best = a if a <= b_ and a <= d else (b_ if b_ <= d else d)
            Di[j] = ci[j - 1] + best
    i, j = n, m
    path = [(n - 1, m - 1)]
    while i > 1 or j > 1:
        cand = [(D[i - 1][j - 1], i - 1, j - 1), (D[i - 1][j], i - 1, j), (D[i][j - 1], i, j - 1)]
        _, i, j = min(cand, key=lambda x: x[0])
        if i < 1 or j < 1:
            break
        path.append((i - 1, j - 1))
    return path[::-1]


def _align(fa: _Frames, fb: _Frames, sr: int) -> np.ndarray:
    """DTW frame alignment of two versions of one unit -> path (k, 2) of (frame a, frame b).

    Local cost: |mean-removed LSFs| in kHz + 0.15 |mean-removed ln power| + 0.5 [voicing differs]
    + 1.5 |relative position difference|."""
    def feats(f: _Frames):
        L = np.abs(f.per).astype(np.float64)
        pos = (np.cumsum(L) - L / 2) / max(L.sum(), 1.0)
        ls = np.sort(f.lsf, axis=1)
        lsf = (ls - ls.mean(0)) * (sr / 1000.0)
        le = np.log(f.power)
        return lsf, le - le.mean(), f.per > 0, pos
    if fa.n == 1 or fb.n == 1:                    # one frame on a side pairs with every frame of the other
        return np.array([(i, 0) for i in range(fa.n)] if fb.n == 1 else [(0, j) for j in range(fb.n)])
    la, ea, va, pa = feats(fa)
    lb, eb, vb, pb = feats(fb)
    d = np.sqrt(np.maximum((la ** 2).sum(1)[:, None] + (lb ** 2).sum(1)[None, :] - 2 * la @ lb.T, 0.0))
    C = d + 0.15 * np.abs(ea[:, None] - eb[None, :]) + 0.5 * (va[:, None] != vb[None, :]) \
        + 1.5 * np.abs(pa[:, None] - pb[None, :])
    return np.array(_dtw_path(C))


@dataclass
class _MorphUnit:
    per: np.ndarray            # int64 signed
    lsf: np.ndarray            # (nf, p)
    power: np.ndarray          # target per-sample power
    spec: np.ndarray           # (nv, 2*nbins) target spectra of the voiced frames (float32)


def _interp_spectra(Sa: np.ndarray, Sb: np.ndarray, t: float, nbins: int) -> np.ndarray:
    """Geometric magnitude + circular phase interpolation of flat spectra (rows)."""
    Xa = Sa[..., :nbins] + 1j * Sa[..., nbins:]
    Xb = Sb[..., :nbins] + 1j * Sb[..., nbins:]
    ma, mb = np.abs(Xa), np.abs(Xb)
    with np.errstate(divide='ignore', invalid='ignore'):
        mag = np.exp((1.0 - t) * np.log(np.maximum(ma, _EPS)) + t * np.log(np.maximum(mb, _EPS)))
        ua = np.where(ma > 0, Xa / np.maximum(ma, _EPS), 1.0)
        ub = np.where(mb > 0, Xb / np.maximum(mb, _EPS), 1.0)
    w = (1.0 - t) * ua + t * ub
    ph = np.where(np.abs(w) > 1e-9, w / np.maximum(np.abs(w), _EPS), ua if t < 0.5 else ub)
    X = mag * ph
    X = np.where((ma <= _EPS) & (mb <= _EPS), 0.0, X)
    return np.concatenate([X.real, X.imag], axis=-1)


def _smooth_bins(x: np.ndarray, width: int) -> np.ndarray:
    """Moving average over the last axis (edge-padded, same length)."""
    if width <= 1 or x.shape[-1] < 2:
        return x
    h = width // 2
    xp = np.concatenate([np.repeat(x[..., :1], h, axis=-1), x, np.repeat(x[..., -1:], h, axis=-1)], axis=-1)
    c = np.cumsum(np.concatenate([np.zeros(x.shape[:-1] + (1,)), xp], axis=-1), axis=-1)
    return (c[..., width:] - c[..., :-width])[..., :x.shape[-1]] / float(width)


def _keep_gaps(x: np.ndarray, xa: np.ndarray, lo: float = GAP_RATIO[0], hi: float = GAP_RATIO[1]) -> np.ndarray:
    """Shifted LSF rows ``x`` with every gap between neighbours kept within lo..hi times the
    anchor's gap (rows of ``xa``), placed as close to ``x`` as possible (same mean position).
    Neighbouring LSFs shifted by different amounts otherwise squeeze together, and a squeezed
    pair is a very sharp resonance: before this rule the median smallest gap fell from 113 Hz
    (Mike) to 51 Hz at t = 1.5, and the engine render turned whistly and much less periodic."""
    ga = np.diff(xa, axis=1)
    y = np.array(x, np.float64, copy=True)
    for _ in range(6):                       # local relaxation: fix each gap around its own centre
        moved = False
        for k in range(y.shape[1] - 1):
            g = y[:, k + 1] - y[:, k]
            tgt = np.clip(g, lo * ga[:, k], hi * ga[:, k])
            bad = np.abs(tgt - g) > 1e-12
            if bad.any():
                c = 0.5 * (y[bad, k] + y[bad, k + 1])
                y[bad, k] = c - 0.5 * tgt[bad]
                y[bad, k + 1] = c + 0.5 * tgt[bad]
                moved = True
        if not moved:
            break
    return y


def _extrapolate_unit(fa: _Frames, fb: _Frames, t: float, sr: int, nbins: int) -> _MorphUnit:
    """An extreme blend (t < 0 or t > 1) of one unit as an ANCHORED CARICATURE: the frames of the
    nearer voice (the anchor: ``a`` for t < 0, ``b`` for t > 1) are kept as they are (count,
    voicing, pulse shapes and phases), and only smooth unit-level differences between the two
    voices are pushed further by ``e = t - clip(t, 0, 1)``:

    * LSFs: + e times the mean LSF difference over the DTW-aligned pairs (voiced and unvoiced
      frames separately), then repaired (sorted, spaced, inside 0..0.5);
    * voiced periods: x exp(e times the mean log period ratio), the ratio capped at 2;
    * excitation magnitudes: x exp(e times the bin-smoothed mean log magnitude ratio), capped at
      +-6 dB before scaling (so at most +-3 dB at e = 0.5); phases stay the anchor's;
    * frame powers stay the anchor's; the unit level is set through the Senone record
      (:func:`morph`), never above the anchor's.

    Extrapolating every aligned frame pair instead (the in-range formulas with t outside 0..1)
    amplifies the pairing noise: the phases of two pulses do not extrapolate, and magnitudes of
    near-zero bins blow up. The engine then rendered t = 1.5 largely aperiodic (29 % periodic
    loud frames against Mike's 69 %), with octave jumps and clipping (docs/PERFORMANCE.md 1)."""
    path = _align(fa, fb, sr)
    anc = fa if t < 0.0 else fb
    e = t - min(1.0, max(0.0, t))
    I, J = path[:, 0], path[:, 1]
    va, vb = fa.per[I] > 0, fb.per[J] > 0
    both, neither = va & vb, ~va & ~vb
    # LSF shift: log-frequency differences (a low LSF cannot be pushed through 0 Hz), each capped
    # at +-MAX_LSF_SHIFT after scaling, then the anchor's gaps are kept (_keep_gaps)
    sa, sb = np.log(np.sort(fa.lsf, axis=1)), np.log(np.sort(fb.lsf, axis=1))
    d = sb[J] - sa[I]
    d_all = d.mean(0)
    d_v = d[both].mean(0) if both.any() else d_all
    d_u = d[neither].mean(0) if neither.any() else d_all
    vm = anc.per > 0
    xa = np.sort(anc.lsf, axis=1)
    cap = math.log(MAX_LSF_SHIFT)
    shift = np.clip(e * np.where(vm[:, None], d_v[None, :], d_u[None, :]), -cap, cap)
    lsf = _repair_lsf(_keep_gaps(xa * np.exp(shift), xa))
    per = anc.per.copy()
    if both.any() and vm.any():
        dl = float(np.mean(np.log(fb.per[J[both]].astype(np.float64)) - np.log(fa.per[I[both]].astype(np.float64))))
        dl = min(math.log(2.0), max(-math.log(2.0), dl))
        scaled = np.round(per[vm].astype(np.float64) * math.exp(e * dl))
        per[vm] = np.clip(scaled, MIN_VOICED_PERIOD, MAX_VOICED_PERIOD).astype(np.int64)
    spec = anc.spec[vm].astype(np.float64)
    if both.any() and len(spec):
        def logmag(S: np.ndarray) -> np.ndarray:
            m = np.hypot(S[:, :nbins], S[:, nbins:])
            floor = 1e-3 * np.maximum(m.max(axis=1, keepdims=True), _EPS)
            return np.log(np.maximum(m, floor))
        dm = (logmag(fb.spec[J[both]]) - logmag(fa.spec[I[both]])).mean(0)
        dm = np.clip(_smooth_bins(dm, 9), -math.log(2.0), math.log(2.0))
        g = np.exp(e * dm)
        spec = spec * np.concatenate([g, g])[None, :]
    return _MorphUnit(per.astype(np.int64), lsf, anc.power.copy(), spec.astype(np.float32))


def _morph_unit(fa: _Frames, fb: _Frames, t: float, sr: int, nbins: int) -> _MorphUnit:
    """Lay out the morphed unit's frames along the DTW alignment (module doc, step 3). Extreme
    blends (t outside 0..1) go to :func:`_extrapolate_unit`."""
    if t < 0.0 or t > 1.0:
        return _extrapolate_unit(fa, fb, t, sr, nbins)
    path = _align(fa, fb, sr)
    la = np.abs(fa.per).astype(np.float64)
    lb = np.abs(fb.per).astype(np.float64)
    sa = np.concatenate([[0.0], np.cumsum(la)])
    sb = np.concatenate([[0.0], np.cumsum(lb)])
    ca = sa[:-1] + la / 2
    cb = sb[:-1] + lb / 2
    tc = min(1.0, max(0.0, t))                              # discrete decisions use the clipped weight
    M = max(1.0, (1.0 - t) * sa[-1] + t * sb[-1])
    m = (1.0 - t) * ca[path[:, 0]] + t * cb[path[:, 1]]
    xs = np.concatenate([[0.0], m, [M]])
    xs = xs + np.arange(len(xs)) * 1e-7                     # strictly increasing for np.interp
    ya = np.concatenate([[0.0], ca[path[:, 0]], [sa[-1]]])
    yb = np.concatenate([[0.0], cb[path[:, 1]], [sb[-1]]])

    def frames_at(u: float) -> Tuple[int, int]:
        ta = float(np.interp(u, xs, ya))
        tb = float(np.interp(u, xs, yb))
        i = int(np.clip(np.searchsorted(sa, ta, side='right') - 1, 0, fa.n - 1))
        j = int(np.clip(np.searchsorted(sb, tb, side='right') - 1, 0, fb.n - 1))
        return i, j

    def length(i: int, j: int) -> Tuple[bool, int]:
        va, vb = fa.per[i] > 0, fb.per[j] > 0
        voiced = (1.0 - tc) * va + tc * vb >= 0.5
        if voiced:
            if va and vb:
                L = math.exp((1.0 - t) * math.log(la[i]) + t * math.log(lb[j]))
            else:
                L = la[i] if va else lb[j]
            return True, int(min(MAX_VOICED_PERIOD, max(MIN_VOICED_PERIOD, round(L))))
        if not va and not vb:
            L = (1.0 - t) * la[i] + t * lb[j]
        else:
            L = la[i] if not va else lb[j]
        return False, int(min(sr - 1, max(1, round(L))))

    per: List[int] = []
    rows: List[Tuple[int, int, bool]] = []
    pos = 0.0
    while pos < M - 0.5:
        i, j = frames_at(pos + 1.0)
        _, L0 = length(i, j)
        i, j = frames_at(pos + L0 / 2.0)
        v, L = length(i, j)
        if per and M - pos < L / 2.0:
            break
        per.append(L if v else -L)
        rows.append((i, j, v))
        pos += L
    I = np.array([r[0] for r in rows])
    J = np.array([r[1] for r in rows])
    V = np.array([r[2] for r in rows])
    lsf = (1.0 - t) * fa.lsf[I] + t * fb.lsf[J]
    power = np.exp((1.0 - t) * np.log(fa.power[I]) + t * np.log(fb.power[J]))
    vi = np.nonzero(V)[0]
    spec = np.zeros((len(vi), 2 * nbins), np.float32)
    if len(vi):
        Ii, Jj = I[vi], J[vi]
        both = (fa.per[Ii] > 0) & (fb.per[Jj] > 0)
        only_a = (fa.per[Ii] > 0) & ~both
        only_b = ~both & ~only_a
        if both.any():
            spec[both] = _interp_spectra(fa.spec[Ii[both]], fb.spec[Jj[both]], t, nbins)
        if only_a.any():
            spec[only_a] = fa.spec[Ii[only_a]]
        if only_b.any():
            spec[only_b] = fb.spec[Jj[only_b]]
    return _MorphUnit(np.array(per, np.int64), lsf, power, spec)


def _repair_lsf(lsf: np.ndarray, lo: float = 2e-3, hi: float = 0.498, gap: float = MIN_LSF_GAP) -> np.ndarray:
    """Sort, clip to (lo, hi) and enforce a minimum spacing (for extrapolated LSFs)."""
    x = np.clip(np.sort(lsf, axis=1), lo, hi)
    p = x.shape[1]
    for k in range(1, p):                         # push up from the bottom ...
        x[:, k] = np.maximum(x[:, k], x[:, k - 1] + gap)
    x[:, -1] = np.minimum(x[:, -1], hi)
    for k in range(p - 2, -1, -1):                # ... and down from the top
        x[:, k] = np.minimum(x[:, k], x[:, k + 1] - gap)
    bad = x[:, 0] < lo                            # cannot fit: spread evenly
    if bad.any():
        x[bad] = np.linspace(lo, hi, p)[None, :]
    return x


# =============================================================================================
# codebook training and quantisation
# =============================================================================================
def _nearest(X: np.ndarray, C: np.ndarray, exact: bool = False) -> Tuple[np.ndarray, np.ndarray]:
    """Index of the nearest codebook row for every row of X, and the squared distance.
    ``exact``: float64 distances (used for the final coding), else float32 matmuls."""
    dt = np.float64 if exact else np.float32
    Xc = np.asarray(X, dt)
    Cc = np.asarray(C, dt)
    cc = (Cc.astype(np.float64) ** 2).sum(1)
    lab = np.empty(len(Xc), np.int64)
    dist = np.empty(len(Xc))
    for s in range(0, len(Xc), 8192):
        xb = Xc[s:s + 8192]
        d = (xb.astype(np.float64) ** 2).sum(1)[:, None] - 2.0 * (xb @ Cc.T).astype(np.float64) + cc[None, :]
        lab[s:s + 8192] = d.argmin(1)
        dist[s:s + 8192] = np.maximum(d[np.arange(len(xb)), lab[s:s + 8192]], 0.0)
    return lab, dist


def _lloyd(X: np.ndarray, C0: np.ndarray, iters: int, tick: Optional[Callable[[int], None]] = None) -> np.ndarray:
    """k-means refinement of C0 on the rows of X; empty cells are re-seeded with the worst-coded
    rows. A codebook whose entries equal the data (t = 0) is a fixed point. ``tick(i)`` is called
    before pass i (progress / cancel checks)."""
    C = np.asarray(C0, np.float64).copy()
    if not len(X):
        return C
    X = np.asarray(X, np.float32)
    for it in range(iters):
        if tick is not None:
            tick(it)
        lab, dist = _nearest(X, C)
        cnt = np.bincount(lab, minlength=len(C))
        order = np.argsort(lab, kind='stable')
        nz = cnt > 0
        firsts = np.concatenate([[0], np.cumsum(cnt)[:-1]])[nz]
        sums = np.add.reduceat(X[order].astype(np.float64), firsts, axis=0)
        C[nz] = sums / cnt[nz][:, None]
        empty = np.nonzero(~nz)[0]
        if len(empty):
            worst = np.argsort(-dist)[:len(empty)]
            C[empty[:len(worst)]] = X[worst].astype(np.float64)
    return C


def _init_union(dom: Codebook, other: Optional[Codebook], n: int) -> np.ndarray:
    """Start codebook: the nearer voice's entries, filled up to ``n`` with the other voice's."""
    C = dom.data.astype(np.float64)[:n]
    if other is not None and other.dim == dom.dim and len(C) < n:
        C = np.concatenate([C, other.data.astype(np.float64)[:n - len(C)]])
    return C


def _encode_lsf(lsf: np.ndarray, cbs: Sequence[Codebook]) -> Tuple[np.ndarray, np.ndarray]:
    """Split-VQ indices (nf, n_cb) uint8 of the (concatenated, unsorted) vectors and the decoded
    vectors as the decoder uses them (sorted)."""
    idx, parts, pos = [], [], 0
    for cb in cbs:
        lab, _ = _nearest(lsf[:, pos:pos + cb.dim], cb.data.astype(np.float64), exact=True)
        idx.append(lab)
        parts.append(cb.data[lab].astype(np.float64))
        pos += cb.dim
    return np.stack(idx, 1).astype(np.uint8), np.sort(np.concatenate(parts, 1), axis=1)


# =============================================================================================
# helpers
# =============================================================================================
def _check_t(t: float, extreme: bool) -> float:
    t = float(t)
    if not math.isfinite(t):
        raise ValidationError('blend t must be a finite number')
    lo, hi = (PARAMS['t']['extreme_min'], PARAMS['t']['extreme_max']) if extreme else (0.0, 1.0)
    if not lo <= t <= hi:
        raise ValidationError('blend t=%g is outside %g..%g%s' % (t, lo, hi, '' if extreme else
                                                                     ' (extreme mode allows -0.5..1.5)'))
    return t


class _Progress:
    def __init__(self, progress: Optional[ProgressFn], cancel: Optional[CancelFn]):
        self.progress, self.cancel = progress, cancel

    def __call__(self, frac: Optional[float], msg: str) -> None:
        """Check ``cancel``; report ``frac`` unless it is None (a cancel check only)."""
        if self.cancel is not None and self.cancel():
            raise MorphCancelled('morph cancelled')
        if self.progress is not None and frac is not None:
            self.progress(float(min(1.0, max(0.0, frac))), msg)


def _finish_voice(v: Any, a: Any, b: Any, t: float, name: Optional[str], keep_variants: bool) -> Any:
    """Identity fields of the morph (header): name, pitch, speed, age, gender, speaker, variants."""
    tc = min(1.0, max(0.0, t))
    pa = float(a.base_pitch_hz or 100)
    pb = float(b.base_pitch_hz or 100)
    v.base_pitch_hz = int(round(min(1000.0, max(25.0, math.exp((1 - t) * math.log(pa) + t * math.log(pb))))))
    sa_, sb_ = float(a.base_speed_wpm or 150), float(b.base_speed_wpm or 150)
    v.base_speed_wpm = int(round(min(1000.0, max(30.0, (1 - t) * sa_ + t * sb_))))
    try:
        v.age = int(round(min(200, max(0, (1 - tc) * float(a.age or 0) + tc * float(b.age or 0)))))
    except (TypeError, ValueError):
        pass
    v.gender = (a if tc < 0.5 else b).gender
    try:
        v.speaker = ('%s / %s %d%%' % (a.speaker or a.name, b.speaker or b.name, int(round(100 * t))))[:63]
    except (AttributeError, ValueError):
        pass
    if not keep_variants:
        v.variants = []
        v.embedded_variants = []
    return v


# =============================================================================================
# the morph
# =============================================================================================
def morph(a: Any, b: Any, t: float, name: Optional[str] = None, *, iters: int = 8,
          exact_endpoints: bool = True, keep_variants: bool = False, exc_entries: int = MAX_EXC_ENTRIES,
          extreme: bool = False, units: Optional[Sequence[int]] = None, progress: Optional[ProgressFn] = None,
          cancel: Optional[CancelFn] = None, return_report: bool = False):
    """Blend two compatible Microsoft voices: ``t = 0`` is ``a``, ``t = 1`` is ``b``.

    Returns a new :class:`~voiceforge.ms.voice.MSVoice` (fresh mode GUID) that the original engine
    loads, or ``(voice, MorphReport)`` with ``return_report``. Steps: module docstring.

    * ``name``: mode name (default :func:`morph_name`).
    * ``iters``: Lloyd passes of the codebook training (:data:`PARAMS`).
    * ``exact_endpoints``: at t == 0 / 1 return an exact copy of that voice (renamed, new GUID).
    * ``keep_variants``: keep the nearer voice's CFG variants (renamed after the morph).
    * ``exc_entries``: entries per excitation codebook (<= 255).
    * ``extreme``: allow -0.5 <= t <= 1.5: an anchored caricature of the nearer voice
      (:func:`_extrapolate_unit`; docs/PERFORMANCE.md section 1, "Extreme blends").
    * ``units``: morph only these unit numbers; the others are re-coded from the nearer voice
      (for quick previews; the codebooks are still retrained on all coded frames).
    * ``progress(fraction, message)`` is called along the way; ``cancel()`` returning True raises
      :class:`MorphCancelled`. A whole Mary/Mike morph takes about 45-60 s.

    Raises :class:`voiceforge.errors.ValidationError` when the voices are not
    :func:`compatible`."""
    t = _check_t(t, extreme)
    probs = compatibility_problems(a, b)
    if probs:
        raise ValidationError('these voices cannot be morphed unit by unit: ' + '; '.join(probs), probs)
    if not 16 <= int(exc_entries) <= MAX_EXC_ENTRIES:
        raise ValidationError('exc_entries must be 16..%d' % MAX_EXC_ENTRIES)
    if not 1 <= int(iters) <= 100:
        raise ValidationError('iters must be 1..100')
    t0 = time.time()
    step = _Progress(progress, cancel)
    name = name or morph_name(a, b, t)
    dom, oth = (a, b) if t < 0.5 else (b, a)
    rep = MorphReport(t=t, a=a.name, b=b.name)
    if exact_endpoints and t in (0.0, 1.0):
        step(0.0, 'copying %s' % dom.name)
        v = _finish_voice(dom.clone(name), a, b, t, name, keep_variants)
        v.name = name
        rep.shortcut = True
        rep.units = dom.inventory.n_units
        rep.base_pitch_hz = int(v.base_pitch_hz)
        rep.seconds = time.time() - t0
        step(1.0, 'done')
        return (v, rep) if return_report else v

    ia, ib = a.inventory, b.inventory
    sr, nfft = int(ia.sample_rate), int(ia.fft_size)
    nbins = nfft // 2 - 1
    noise_var = float(np.mean(inv_mod.noise_table(sr).astype(np.float64) ** 2))
    lay = {('a', 'A'): _Layout(ia.exc_cb_a, nbins), ('a', 'B'): _Layout(ia.exc_cb_b, nbins),
           ('b', 'A'): _Layout(ib.exc_cb_a, nbins), ('b', 'B'): _Layout(ib.exc_cb_b, nbins)}
    di = dom.inventory
    out_la, out_lb = _Layout(di.exc_cb_a, nbins), _Layout(di.exc_cb_b, nbins)
    todo = set(range(1, len(ia.units))) if units is None else {int(k) for k in units}

    # ---------------------------------------------------------------- 1-3: decode, align, interpolate
    morphed: Dict[int, _MorphUnit] = {}
    ms_model: Dict[int, Tuple[float, float]] = {}       # unit -> (ln MS a, ln MS b)
    n_units = len(ia.units)
    for k in range(1, n_units):
        ua, ub = ia.units[k], ib.units[k]
        if ua is None or ub is None:
            continue
        if k % 200 == 0:
            step(0.55 * k / n_units, 'blending unit %d of %d' % (k, n_units - 1))
        fa = _decode_unit(ia, ua, lay['a', 'A'], lay['a', 'B'], nbins, noise_var)
        fb = _decode_unit(ib, ub, lay['b', 'A'], lay['b', 'B'], nbins, noise_var)
        rep.frames_a += fa.n
        rep.frames_b += fb.n
        ms_model[k] = (_log_ms(fa.per, fa.power), _log_ms(fb.per, fb.power))
        if k in todo:
            morphed[k] = _morph_unit(fa, fb, t, sr, nbins)
        else:
            f = fa if dom is a else fb
            V = f.per > 0
            morphed[k] = _MorphUnit(f.per.copy(), f.lsf.copy(), f.power.copy(), f.spec[V].astype(np.float32))
    rep.units = len(morphed)

    # ---------------------------------------------------------------- 4: codebooks
    keys = sorted(morphed)
    lsf_all = np.concatenate([morphed[k].lsf for k in keys])
    step(0.55, 'training the LSF codebooks')
    new_lsf: List[Codebook] = []
    pos = 0
    n_lsf = max(1, len(di.lsf_cb))
    for ci, cb in enumerate(di.lsf_cb):
        def tick(it: int, ci: int = ci) -> None:
            step(0.55 + 0.05 * (ci + it / float(iters)) / n_lsf, 'training LSF codebook %d of %d' % (ci + 1, n_lsf))
        C = _lloyd(lsf_all[:, pos:pos + cb.dim], cb.data, iters, tick)
        C = np.sort(np.clip(C, 1e-4, 0.5 - 1e-4), axis=1)
        new_lsf.append(Codebook(C.astype(np.float32)))
        pos += cb.dim
    has_b = bool(di.exc_cb_b)
    A_rows: List[np.ndarray] = []
    B_rows: List[np.ndarray] = []
    for k in keys:
        mu = morphed[k]
        if not len(mu.spec):
            continue
        vrows = np.nonzero(mu.per > 0)[0]
        starts = _run_starts(mu.per, has_b)[vrows]
        A_rows.append(mu.spec[starts])
        if has_b:
            cont = np.nonzero(~starts)[0]
            if len(cont):
                B_rows.append(mu.spec[cont] - mu.spec[cont - 1])
    XA = np.concatenate(A_rows) if A_rows else np.zeros((0, 2 * nbins), np.float32)
    XB = np.concatenate(B_rows) if B_rows else np.zeros((0, 2 * nbins), np.float32)
    oth_inv = oth.inventory
    n_exc = int(exc_entries)
    new_a: List[Codebook] = []
    new_b: List[Codebook] = []
    n_cbs = max(1, len(di.exc_cb_a) + len(di.exc_cb_b))
    done = 0
    for key, cbs, ocbs, lay_o, X, out in (('A', di.exc_cb_a, oth_inv.exc_cb_a, out_la, XA, new_a),
                                          ('B', di.exc_cb_b, oth_inv.exc_cb_b, out_lb, XB, new_b)):
        for bi, cb in enumerate(cbs):
            step(0.6 + 0.25 * done / n_cbs, 'training excitation codebook %s%d' % (key, bi))
            done += 1
            other = ocbs[bi] if bi < len(ocbs) else None
            C0 = _init_union(cb, other, n_exc)
            C = _lloyd(X[:, lay_o.idx[bi]], C0, iters, lambda it: step(None, '')) if len(X) else C0
            out.append(Codebook(C.astype(np.float32)))

    # ---------------------------------------------------------------- 4b: re-encode
    step(0.9, 're-encoding the blended frames')
    new_inv = Inventory(ia.sample_rate, ia.lpc_order, ia.fft_size, ia.fft_log2, new_lsf, new_a, new_b,
                        [None] * n_units)
    out_ms = _encode_all(morphed, keys, new_inv, out_la, out_lb, nbins, noise_var, rep,
                         tick=lambda: step(None, ''))

    # ---------------------------------------------------------------- 5-6: senones, header
    step(0.97, 'building the voice')
    v = dom.clone(name)
    v.inventory = new_inv
    extra = not 0.0 <= t <= 1.0
    for ra, rb, rv in zip(a.senones.records, b.senones.records, v.senones.records):
        dm = (1 - t) * ra.dur_mean + t * rb.dur_mean
        if extra:                                   # caricature of the timing, within 0.5x..2x the anchor's
            rx = ra if t < 0 else rb
            dm = min(2.0 * rx.dur_mean, max(0.5 * rx.dur_mean, dm))
        rv.dur_mean = float(max(1.0, dm))
        rv.dur_sd = float(max(0.0, (1 - t) * ra.dur_sd + t * rb.dur_sd))
        rv.e1 = float((1 - t) * ra.e1 + t * rb.e1)
        rv.e2 = float((1 - t) * ra.e2 + t * rb.e2)
    by_unit = _senone_index(v)
    if extra:
        _extreme_levels(v, a, b, t, by_unit, ms_model, out_ms, rep)
    else:
        for k, (lma, lmb) in ms_model.items():
            rv = by_unit.get(k)
            if rv is not None and k in out_ms:
                rv.e2 = float(rv.e2 + out_ms[k] - ((1 - t) * lma + t * lmb))
    _finish_voice(v, a, b, t, name, keep_variants)
    v.name = name
    problems = [p for p in v.validate() if p.startswith('error')]
    if problems:
        raise ValidationError('the morphed voice is invalid: %s' % '; '.join(problems[:5]), problems)
    rep.base_pitch_hz = int(v.base_pitch_hz)
    rep.seconds = time.time() - t0
    log.info('morph %s -> %s t=%.3g: %d units, %d frames, LSF rms %.1f Hz, excitation SNR %.1f dB, %.1f s',
             a.name, b.name, t, rep.units, rep.frames_out, rep.lsf_rms_hz, rep.exc_snr_db, rep.seconds)
    step(1.0, 'done')
    return (v, rep) if return_report else v


def _extreme_levels(v: Any, a: Any, b: Any, t: float, by_unit: Dict[int, Any], ms_model: Dict[int, Tuple[float, float]],
                    out_ms: Dict[int, float], rep: 'MorphReport') -> None:
    """Senone amplitudes of an extreme blend (t outside 0..1). The played ln level of a unit is
    ln MS(coded unit) + (e1 - e2). Each unit gets its anchor's played level moved by
    ``e = t - clip(t)`` times the difference between the two voices, but only DOWNWARDS and by at
    most :data:`MAX_EXTREME_LEVEL_DB`: the stock voices already peak near full scale, and an
    extrapolated louder unit clipped in the engine (265 samples at t = -0.5 before this rule)."""
    rec_i = {id(r): i for i, r in enumerate(v.senones.records)}
    e = t - min(1.0, max(0.0, t))
    cap = MAX_EXTREME_LEVEL_DB / 10.0 * math.log(10.0)
    lower = 0
    for k, (lma, lmb) in ms_model.items():
        rv = by_unit.get(k)
        if rv is None or k not in out_ms or id(rv) not in rec_i:
            continue
        i = rec_i[id(rv)]
        ra, rb = a.senones.records[i], b.senones.records[i]
        pa, pb = lma + (ra.e1 - ra.e2), lmb + (rb.e1 - rb.e2)
        px = pa if t < 0 else pb
        dp = max(-cap, min(0.0, e * (pb - pa)))
        lower += dp < 0
        rx = ra if t < 0 else rb
        rv.e1 = float(rx.e1)
        rv.e2 = float(rx.e1 + out_ms[k] - (px + dp))
    rep.notes.append('extreme blend t=%g: anchored on %s; %d units made quieter (at most %.0f dB), none louder'
                     % (t, a.name if t < 0 else b.name, lower, MAX_EXTREME_LEVEL_DB))


def _log_ms(per: np.ndarray, power: np.ndarray) -> float:
    """ln of the unit's mean square under the power model (frame powers weighted by length)."""
    L = np.abs(per).astype(np.float64)
    return float(math.log(max(np.sum(power * L) / max(L.sum(), 1.0), 1e-20)))


def _senone_index(v: Any) -> Dict[int, Any]:
    """{unit number: SenoneRecord} for the tree units of a voice."""
    out: Dict[int, Any] = {}
    for k in range(1, len(v.inventory.units)):
        rec = v.senone_of(k)
        if rec is not None:
            out[k] = rec
    return out


def _encode_excitation(TS: np.ndarray, starts: np.ndarray, inv: Inventory, la: _Layout,
                       lb: _Layout, tick: Optional[Callable[[], None]] = None) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Closed-loop coding of all voiced target spectra ``TS`` (rows in frame order; ``starts``
    marks the rows that begin a voiced run). Set A codes a run's first frame absolutely; set B
    codes each further frame's difference to the decoder's running spectrum (so coding errors do
    not accumulate). All runs advance in lockstep, one frame position per step (vectorised).
    Returns (set-A codes, set-B codes, decoded spectra float32)."""
    nv = len(TS)
    Q = np.zeros(TS.shape, np.float32)
    codes_a = np.zeros((nv, len(inv.exc_cb_a)), np.uint8)
    codes_b = np.zeros((nv, len(inv.exc_cb_b)), np.uint8)
    if not nv:
        return codes_a, codes_b, Q
    rid = np.cumsum(starts) - 1
    first = np.nonzero(starts)[0]
    pos = np.arange(nv) - first[rid]
    order = np.argsort(pos, kind='stable')
    bounds = np.searchsorted(pos[order], np.arange(int(pos.max()) + 2))
    for s in range(int(pos.max()) + 1):
        if tick is not None:
            tick()
        rows = order[bounds[s]:bounds[s + 1]]
        if not len(rows):
            continue
        T = TS[rows].astype(np.float64)
        if s == 0:
            for b, (cb, idx) in enumerate(zip(inv.exc_cb_a, la.idx)):
                lab, _ = _nearest(T[:, idx], cb.data, exact=True)
                codes_a[rows, b] = lab
                Q[np.ix_(rows, idx)] = cb.data[lab]
        else:
            P = Q[rows - 1].astype(np.float64)
            for b, (cb, idx) in enumerate(zip(inv.exc_cb_b, lb.idx)):
                lab, _ = _nearest(T[:, idx] - P[:, idx], cb.data, exact=True)
                codes_b[rows, b] = lab
                P[:, idx] = P[:, idx] + cb.data[lab].astype(np.float64)
            Q[rows] = P
    return codes_a, codes_b, Q


def _encode_all(morphed: Dict[int, '_MorphUnit'], keys: List[int], inv: Inventory, la: _Layout, lb: _Layout,
                nbins: int, noise_var: float, rep: 'MorphReport',
                tick: Optional[Callable[[], None]] = None) -> Dict[int, float]:
    """Code every morphed unit into ``inv.units`` with the new codebooks: LSFs (split VQ),
    excitation (:func:`_encode_excitation`) and the gain solved for each frame's target power.
    Fills the report's error figures; returns {unit: ln MS of the coded unit (power model)}."""
    has_b = bool(inv.exc_cb_b)
    lsf_all = np.concatenate([morphed[k].lsf for k in keys])
    idx_all, lsfq_all = _encode_lsf(lsf_all, inv.lsf_cb)
    d = np.sort(lsf_all, axis=1) - lsfq_all
    rep.lsf_rms_hz = float(math.sqrt(np.mean(d ** 2)) * inv.sample_rate) if len(d) else 0.0
    TS = np.concatenate([morphed[k].spec for k in keys]) if keys else np.zeros((0, 2 * nbins), np.float32)
    starts = np.concatenate([_run_starts(morphed[k].per, has_b)[morphed[k].per > 0] for k in keys]) \
        if keys else np.zeros(0, bool)
    ca, cbb, Q = _encode_excitation(TS, starts, inv, la, lb, tick)
    se = float(np.sum(TS.astype(np.float64) ** 2))
    ne = float(np.sum((TS.astype(np.float64) - Q) ** 2))
    rep.exc_snr_db = float(10 * math.log10(se / max(ne, _EPS))) if se > 0 else 0.0
    out_ms: Dict[int, float] = {}
    fo = vo = 0
    for k in keys:
        mu = morphed[k]
        per = mu.per
        nf = len(per)
        voiced = per > 0
        nvk = int(voiced.sum())
        spec_q = np.zeros((nf, 2 * nbins))
        spec_q[voiced] = Q[vo:vo + nvk]
        lsf_q = lsfq_all[fo:fo + nf]
        unit_power = _frame_power(per, np.ones(nf), spec_q, lsf_q, inv.fft_size, nbins, noise_var)
        gain = np.sqrt(np.maximum(mu.power, 1e-20) / np.maximum(unit_power, 1e-20))
        gain = np.clip(gain, 1e-3, 1e7).astype(np.float32)
        exc: List[Optional[np.ndarray]] = [None] * nf
        st = _run_starts(per, has_b)
        for r, f in enumerate(np.nonzero(voiced)[0]):
            exc[f] = (ca[vo + r] if st[f] else cbb[vo + r]).copy()
        inv.units[k] = Unit(k, per.astype(np.int32), idx_all[fo:fo + nf].copy(), gain, exc)
        out_ms[k] = _log_ms(per, unit_power * gain.astype(np.float64) ** 2)
        rep.frames_out += nf
        rep.voiced_out += nvk
        fo += nf
        vo += nvk
    return out_ms
