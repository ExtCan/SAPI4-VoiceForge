"""Pitch tracking and TD-PSOLA (numpy reference of ``fx_pitch.c``; ARCHITECTURE.md section 10).

The algorithm is written so that a streaming implementation with a fixed look-ahead makes exactly
the same decisions (the C library is that implementation; ``tests/test_fx_parity.py`` checks it).

**Tracker** (normalised cross-correlation, NCCF; YIN missed too many voiced frames of these TTS voices):

* ``Pmax = ceil(sr/60)``, ``Pmin = max(2, floor(sr/600))``, hop ``H = round(sr*0.005)``;
* frame *k* is centred on sample ``k*H`` and reads ``x[kH-Pmax .. kH+Pmax-1]``: ``a`` = the first
  ``W = Pmax`` samples, ``b(tau)`` = W samples starting ``tau`` later,
  ``r(tau) = <a,b(tau)> / sqrt(|a|^2 |b(tau)|^2)`` (clamped to [-1, 1]; 0 for windows below 1e-9 of
  the frame energy);
* a lag is *valid* when ``r(tau)`` rises at least 0.2 above the lowest ``r`` at shorter lags
  (no short-lag pseudo-peaks in smooth low-frequency sounds); voiced when the best valid
  ``r >= 0.5`` and the frame RMS is above -45 dBFS; the period is the *shortest* valid local
  peak within 93 % of the best (no octave-low picks), refined by a parabola;
* a 3-frame median (frame -1 counts as unvoiced) removes single-frame octave and voicing slips;
* the period at sample *p* interpolates the two neighbouring frames.

**Analysis marks** (pitch epochs) are *fractional* sample positions. From mark ``a`` with period
``P`` (voiced) and anchor ``ai = round(a)``, the next mark is the integer candidate ``m`` in
``[ai+T-T//4, ai+T+T//4]`` (``T = round(P)``) whose neighbourhood best matches the anchor's
(normalised cross-correlation over ``[-T//2, T//2)``), refined to a fraction of a sample by a
parabola through the scores at ``m-1, m, m+1`` and moved by the anchor's own offset ``a - ai``
(clamped to ``[a+T-T//4, a+T+T//4]``). So marks keep the same phase in every cycle to a fraction
of a sample: with whole-sample marks the phase error was up to half a sample per cycle and, when
the period's fraction sat on one side of .5, it drifted the same way every cycle (at 11025 Hz:
cycle-to-cycle jitter of about 10 cents and a bias of up to 9 cents in the output pitch). The
first mark after an unvoiced stretch is the largest sample in ``[ai+1, ai+T]`` (a whole sample);
where the signal is numerically silent (RMS < 1e-5) the mark steps exactly one period; unvoiced
marks are ``Tu = round(sr*0.005)`` apart. Grain *i* is windowed by an asymmetric Hann window
rising over ``[a(i-1), a(i)]`` and falling over ``[a(i), a(i+1)]``: the windows of consecutive
marks sum to exactly 1. Grains are read at ``a + u`` with Catmull-Rom interpolation (exact when
that is a whole sample).

**Synthesis** (time-synchronous): each voice keeps a synthesis time ``s``. At each step it takes the
analysis grain nearest to ``s``; voiced grains are placed with spacing ``P/r`` where ``r`` is the
pitch ratio the modifiers ask for (clamped to 0.25..4) and gain ``sqrt(phi/r)``; unvoiced grains keep
their own spacing (identity). ``phi`` (formant factor) time-scales voiced grains (Catmull-Rom
interpolation). Ratio 1 reproduces the input exactly in unvoiced stretches and up to the
smoothing of the pulse spacing in voiced ones.

**Latency** (:func:`psola_latency`): ``ceil(A/min(phi,1)) + A + max(A + max(2, Pmax//2) - 1,
A+2, 2H+Pmax-1)`` samples, ``A = Pmax + Pmax//4`` (1563 samples = 71 ms at 22050 Hz with no
formant shift).
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Sequence, Union

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from . import rng
from .events import EV_WORD, MATCH_AUTO, MATCH_SYLLABLE, MATCH_WORD, Event, TriggerCursor
from .music import cents_to_hz, hz_to_cents, mean_pitch, nearest_in_scale

log = logging.getLogger('voiceforge.fx.pitch')

FMIN = 60.0
FMAX = 600.0
NCCF_VOICED = 0.5               # a frame is voiced when its best (valid) normalised correlation reaches this
NCCF_DIP = 0.2                  # a valid peak rises at least this much above the lowest correlation before it
NCCF_OCTAVE = 0.93              # the shortest peak within this fraction of the best wins (no octave-low picks)
NCCF_FLOOR = 1e-9               # windows with less than this fraction of the frame energy count as uncorrelated
MARK_FLOOR = 1e-9               # energy floor of the mark search, relative to the template's energy
MARK_SILENCE = 1e-5             # RMS below which the mark search just steps one period (below 1 LSB of int16)
SILENCE_RMS = 10.0 ** (-45.0 / 20.0)
RATIO_MIN, RATIO_MAX = 0.25, 4.0
AUTOTUNE_HYST = 15.0            # cents: keep the current note unless another is this much closer
SING_ONSET_GAP = 0.040          # s of unvoiced before a voiced onset counts as a new syllable
SING_MIN_GAP = 0.100            # s: syllable events closer than this to the last trigger are ignored
SING_MIN_GAP_WORD = 0.0         # s: word mode keeps every word (TruVoice reports some words at one position)
TWO_PI = 2.0 * math.pi


def iround(x: float) -> int:
    """Round half up (``floor(x + 0.5)``), as the C library does."""
    return int(math.floor(x + 0.5))


@dataclass(frozen=True)
class TrackerConfig:
    """Tracker and PSOLA geometry for one sample rate (all in samples)."""
    sr: int
    pmax: int
    pmin: int
    hop: int
    tu: int
    amax: int

    @classmethod
    def for_rate(cls, sr: int) -> 'TrackerConfig':
        pmax = int(math.ceil(sr / FMIN))
        pmin = max(2, int(math.floor(sr / FMAX)))
        hop = max(1, iround(sr * 0.005))
        tu = max(2, iround(sr * 0.005))
        return cls(sr, pmax, pmin, hop, tu, pmax + pmax // 4)


def psola_latency(sr: int, phi: float = 1.0) -> int:
    """Constant look-ahead of a PSOLA stage (samples), see the module docstring."""
    c = TrackerConfig.for_rate(sr)
    g = int(math.ceil(c.amax / min(phi, 1.0)))
    q = c.amax + max(2, c.pmax // 2) - 1          # furthest sample the next-mark search reads
    return g + c.amax + max(q, c.amax + 2, 2 * c.hop + c.pmax - 1)


# =============================================================================================
# tracker
# =============================================================================================
def _correlations(seg: np.ndarray, W: int, P: int) -> np.ndarray:
    """``r[k, tau] = sum_j seg[k, j] * seg[k, j + tau]`` for ``j < W``, ``tau <= P``: direct sums over a
    strided view (no copy). Exact whenever every product and partial sum is representable, e.g.
    for int16 or bitcrushed input, so it equals C's sequential sums there (an FFT does not)."""
    return np.einsum('kj,ktj->kt', seg[:, :W], sliding_window_view(seg, W, axis=1)[:, :P + 1, :])


def _nccf_raw(xp: np.ndarray, off: int, k0: int, k1: int, c: TrackerConfig) -> np.ndarray:
    """Raw NCCF periods (0 = unvoiced) of frames k0..k1-1; ``xp[off + n] = x[n]`` with zero padding.

    Frame k: ``s = kH - Pmax``, ``a = x[s .. s+W)``, ``b(tau) = x[s+tau .. s+tau+W)`` (W = Pmax),
    ``r(tau) = <a, b(tau)> / sqrt(|a|^2 |b(tau)|^2)`` clamped to [-1, 1], and 0 when either window holds
    less than ``NCCF_FLOOR`` of the frame energy (near-silent windows are uncorrelated; this also
    keeps rounding noise from deciding anything) (C: ``track_frame``).

    The correlations are direct sums, like C's (an FFT would be as fast but rounds differently:
    on quantised input, e.g. after ``bitcrush``, exact ties between neighbouring lags are common,
    and only exact arithmetic breaks them the same way in both implementations)."""
    W, P = c.pmax, c.pmax
    out = np.zeros(max(0, k1 - k0))
    span = np.arange(W + P)
    taus = np.arange(P + 1)
    lo, hi = c.pmin, c.pmax - 1
    for b0 in range(k0, k1, 256):
        b1 = min(k1, b0 + 256)
        ks = np.arange(b0, b1)
        seg = xp[(off + ks * c.hop - P)[:, None] + span[None, :]]
        r = _correlations(seg, W, P)
        c2 = np.concatenate([np.zeros((len(ks), 1)), np.cumsum(seg * seg, axis=1)], axis=1)
        ea = c2[:, W]
        eb = np.maximum(c2[:, taus + W] - c2[:, taus], 0.0)
        etot = np.maximum(c2[:, 2 * P], 0.0)
        floor = (NCCF_FLOOR * etot)[:, None]
        ok = (ea[:, None] >= floor) & (eb >= floor) & (etot[:, None] > 0.0)
        with np.errstate(divide='ignore', invalid='ignore'):
            nc = np.where(ok, r / np.sqrt(np.where(ok, ea[:, None] * eb, 1.0)), 0.0)
        nc = np.clip(nc, -1.0, 1.0)
        rms = np.sqrt(etot / (2 * P))
        runmin = np.minimum.accumulate(nc[:, 1:], axis=1)          # runmin[:, t-1] = min r(1..t)
        valid = (nc[:, lo:hi + 1] - runmin[:, lo - 1:hi]) >= NCCF_DIP
        cand = np.where(valid, nc[:, lo:hi + 1], -2.0)
        rmax = cand.max(axis=1)
        for i in range(len(ks)):
            if rms[i] < SILENCE_RMS or rmax[i] < NCCF_VOICED:
                continue
            row = nc[i]
            thr = NCCF_OCTAVE * rmax[i]
            t = -1
            for tt in np.nonzero(valid[i] & (row[lo:hi + 1] >= thr))[0] + lo:
                if row[tt] > row[tt - 1] and row[tt] >= row[tt + 1]:
                    t = int(tt)
                    break
            if t < 0:
                continue
            a, bb, cc = row[t - 1], row[t], row[t + 1]
            den = a - 2.0 * bb + cc
            per = float(t)
            if den < 0.0:
                per += min(0.5, max(-0.5, 0.5 * (a - cc) / den))
            out[b0 + i - k0] = per
    return out


def _median3(p: np.ndarray) -> np.ndarray:
    prev = np.concatenate([[0.0], p[:-1]])
    nxt = np.concatenate([p[1:], [0.0]])
    return np.median(np.stack([prev, p, nxt]), axis=0)


class Track:
    """Smoothed per-frame periods ``ps`` (samples, 0 = unvoiced) and :meth:`period_at`."""

    def __init__(self, ps: np.ndarray, c: TrackerConfig):
        self.ps = ps
        self.c = c

    def period_at(self, p: float) -> tuple[bool, float]:
        u = p / self.c.hop
        k = int(math.floor(u))
        fr = u - k
        ps = self.ps
        pa = ps[k] if 0 <= k < len(ps) else 0.0
        pb = ps[k + 1] if 0 <= k + 1 < len(ps) else 0.0
        if pa > 0.0 and pb > 0.0:
            return True, pa + fr * (pb - pa)
        if pa > 0.0 and fr < 0.5:
            return True, float(pa)
        if pb > 0.0 and fr >= 0.5:
            return True, float(pb)
        return False, 0.0


def _track(xp: np.ndarray, off: int, n_frames: int, c: TrackerConfig) -> Track:
    raw = _nccf_raw(xp, off, 0, n_frames + 1, c)
    sm = _median3(raw)[:n_frames]
    return Track(sm, c)


def pitch_track(pcm: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray]:
    """F0 track of ``pcm`` (int16 or float): ``(times_s, f0_hz)`` every 5 ms, 0 Hz = unvoiced.
    The exact tracker the PSOLA effects use (frame k is centred on ``k*H``)."""
    x = _as_float(pcm)
    c = TrackerConfig.for_rate(int(sr))
    off = c.pmax + 8
    nf = len(x) // c.hop + 1
    xp = np.concatenate([np.zeros(off), x, np.zeros(c.pmax + 3 * c.hop + 8)])
    tr = _track(xp, off, nf, c)
    with np.errstate(divide='ignore'):
        f0 = np.where(tr.ps > 0.0, sr / np.where(tr.ps > 0.0, tr.ps, 1.0), 0.0)
    return np.arange(nf) * c.hop / float(sr), f0


def _as_float(pcm: np.ndarray) -> np.ndarray:
    a = np.asarray(pcm)
    if a.dtype == np.int16:
        return a.astype(np.float64) / 32768.0
    return a.astype(np.float64)


# =============================================================================================
# analysis marks
# =============================================================================================
class Marks:
    """Analysis marks ``pos`` (fractional samples) with ``voiced``/``period`` (as found at the mark)."""

    def __init__(self) -> None:
        self.pos: list[float] = []
        self.voiced: list[bool] = []
        self.period: list[float] = []


def _parabola(s0: float, s1: float, s2: float) -> float:
    """Offset (-0.5..0.5) of the vertex of the parabola through (-1, s0), (0, s1), (1, s2); 0 when
    the middle point is not a strict maximum of a downward parabola (C: ``parabola``)."""
    den = s0 - 2.0 * s1 + s2
    if den < 0.0:
        return min(0.5, max(-0.5, 0.5 * (s0 - s2) / den))
    return 0.0


def _analysis_marks(xp: np.ndarray, off: int, tr: Track, c: TrackerConfig, limit: float) -> Marks:
    """Pitch epochs (C: ``marks_step``), fractional. Inside a voiced run the next mark is the
    integer candidate in ``[ai+T-T//4, ai+T+T//4]`` (``ai = round(a)``) whose neighbourhood best
    matches the anchor's (normalised cross-correlation over ``[-T//2, T//2)``), refined by a parabola
    through the neighbouring scores and moved by ``a - ai``, so consecutive marks sit at the same
    phase of each cycle to a fraction of a sample; the first mark of a run is the largest sample in
    ``[ai+1, ai+T]``."""
    m = Marks()
    a, prev_v = 0.0, False
    while True:
        v, per = tr.period_at(a)
        m.pos.append(a)
        m.voiced.append(v)
        m.period.append(per)
        if a > limit:
            break
        if v:
            t = max(2, iround(per))
            ai = iround(a)
            if prev_v:
                lo, hi = ai + t - t // 4, ai + t + t // 4
                w = max(2, t // 2)
                tmpl = xp[off + ai - w:off + ai + w]
                seg = xp[off + lo - w:off + hi + w]
                num = np.correlate(seg, tmpl, mode='valid')
                sq = np.concatenate([[0.0], np.cumsum(seg * seg)])
                en = sq[2 * w:] - sq[:-2 * w]
                et = float(np.dot(tmpl, tmpl))
                if et < 2 * w * MARK_SILENCE * MARK_SILENCE:
                    nxt = a + t                     # numerically silent: no epoch to find
                else:
                    score = num / np.sqrt(np.maximum(en, 0.0) + MARK_FLOOR * et + 1e-20)
                    b = int(np.argmax(score))
                    d = _parabola(float(score[b - 1]), float(score[b]), float(score[b + 1])) \
                        if 0 < b < len(score) - 1 else 0.0
                    nxt = (float(lo + b) + d) + (a - ai)
                    nxt = min(a + float(t + t // 4), max(a + float(t - t // 4), nxt))
            else:
                lo, hi = ai + 1, ai + t
                seg = xp[off + lo:off + hi + 1]
                if float(np.dot(seg, seg)) < t * MARK_SILENCE * MARK_SILENCE:
                    nxt = a + t
                else:
                    nxt = float(lo + int(np.argmax(seg)))
        else:
            nxt = a + c.tu
        prev_v = v
        a = nxt
    return m


def _cubic(xp: np.ndarray, pos: np.ndarray, off: int = 0) -> np.ndarray:
    """Catmull-Rom interpolation of ``x`` (``xp[off + n] = x[n]``) at fractional positions ``pos``
    (same formula and rounding as C's ``fx_cubic_ring``; exactly ``x[pos]`` at whole samples)."""
    kf = np.floor(pos)
    t = pos - kf
    k = kf.astype(np.int64) + off
    y0, y1, y2, y3 = xp[k - 1], xp[k], xp[k + 1], xp[k + 2]
    return y1 + 0.5 * t * (y2 - y0 + t * (2.0 * y0 - 5.0 * y1 + 4.0 * y2 - y3 + t * (3.0 * (y1 - y2) + y3 - y0)))


def _add_grain(out: np.ndarray, oo: int, xp: np.ndarray, off: int, a: float, lw: float, rw: float, s: float,
               phi: float, gain: float) -> None:
    """out[oo + n] += gain * w(u) * x(a + u), u = (n - s) * phi, for the grain's support."""
    n0 = int(math.ceil(s - lw / phi))
    n1 = int(math.floor(s + rw / phi))
    if n1 < n0:
        return
    n = np.arange(n0, n1 + 1, dtype=np.float64)
    u = (n - s) * phi
    w = np.where(u <= 0.0, 0.5 * (1.0 + np.cos(math.pi * u / lw)), 0.5 * (1.0 + np.cos(math.pi * u / rw)))
    pos = a + u
    kf = np.floor(pos)
    if np.array_equal(kf, pos):
        val = xp[kf.astype(np.int64) + off]            # whole samples: what the cubic gives exactly
    else:
        val = _cubic(xp, pos, off)
    out[oo + n0:oo + n1 + 1] += gain * w * val


# =============================================================================================
# pitch modifiers (state per voice; C: fx_mod_*)
# =============================================================================================
class Modifier:
    """Maps the current pitch ``f`` (Hz) at synthesis time ``t`` (samples) to a new pitch.
    ``dt``: samples since this voice's previous mark; ``j``: the voice's mark counter."""

    def voiced(self, t: float, dt: float, j: int, f: float) -> float:
        return f

    def unvoiced(self, t: float, dt: float, j: int) -> None:
        return None


class ShiftMod(Modifier):
    def __init__(self, cents: float):
        self.k = 2.0 ** (cents / 1200.0)

    def voiced(self, t, dt, j, f):
        return f * self.k


class VibratoMod(Modifier):
    def __init__(self, depth: float, rate: float, sr: int):
        self.depth, self.rate, self.sr = depth, rate, sr

    def voiced(self, t, dt, j, f):
        return f * 2.0 ** (self.depth / 1200.0 * math.sin(TWO_PI * self.rate * t / self.sr))


class AutotuneMod(Modifier):
    def __init__(self, mask: int, speed_ms: float, amount: float, sr: int):
        self.mask, self.amount, self.sr = mask, amount / 100.0, sr
        self.tau = speed_ms * sr / 1000.0
        self.cur: Optional[int] = None
        self.corr = 0.0
        self.active = False

    def voiced(self, t, dt, j, f):
        c = hz_to_cents(f)
        n = nearest_in_scale(c, self.mask)
        if self.active and self.cur is not None and n != self.cur:
            if abs(c - 100.0 * self.cur) - abs(c - 100.0 * n) < AUTOTUNE_HYST:
                n = self.cur
        self.cur = n
        target = 100.0 * n - c
        if not self.active or self.tau <= 0.0:
            self.corr = target
        else:
            self.corr += (1.0 - math.exp(-dt / self.tau)) * (target - self.corr)
        self.active = True
        return cents_to_hz(c + self.amount * self.corr)

    def unvoiced(self, t, dt, j):
        self.active = False
        self.cur = None


class OctaveFit:
    """Octave (relative to ``ref`` cents) of the note nearest the voice's register
    (C: ``octfit_*``).

    The register is the time-weighted median of the voice's pitch: every voiced call adds its
    pitch with weight ``dt`` (synthesis samples since the previous grain) to a histogram of
    ``BIN``-cent bins spanning ``ref +- SPAN`` (values beyond go to the edge bins). A voiced run
    counts only once it has lasted ``MIN_RUN_S``; shorter runs are dropped when they end (the
    tracker finds short spurious "voiced" blips at fricative and affricate onsets, e.g. 434 Hz at
    the 'Ch' of "Check" before a 110 Hz voice). Once ``LOCK_S`` of counted voicing has been seen,
    the octave of the median locks for the rest of the stream. Before that, the octave follows
    the median of what has been seen so far (including the current run), and the very first
    voiced call uses its own pitch. Once ``HYST_AFTER_S`` of voicing has been counted, both keep
    the current octave until the median is more than ``HYST`` cents past the half-octave boundary,
    so a voice that sits near the boundary does not flip between octaves (or flip at the lock);
    before that the octave follows the median freely, so a spurious first run cannot hold it.
    The fitted note itself stays within the tracker's range ``FMIN..FMAX`` (60..600 Hz): a 73 Hz
    voice gets A2 (110 Hz), not A1 (55 Hz).

    The old rule (lock on the median of the first 5 marks that agree within 300 cents) locked
    within about 11 ms of a 434 Hz blip and put whole utterances one or two octaves too high."""
    LOCK_S = 0.3          # s of counted voicing before the octave locks
    MIN_RUN_S = 0.03      # s: voiced runs shorter than this are ignored
    BIN = 25.0            # cents per histogram bin
    SPAN = 4800.0         # cents covered on each side of the reference
    HYST = 100.0          # cents past the half-octave boundary before the octave changes ...
    HYST_AFTER_S = 0.1    # ... once this much voicing has been counted

    def __init__(self, ref: float, enabled: bool, sr: int = 22050):
        self.ref, self.enabled = float(ref), bool(enabled)
        self.locked: Optional[int] = None
        self.lock_w = self.LOCK_S * sr
        self.min_run = self.MIN_RUN_S * sr
        self.hyst_w = self.HYST_AFTER_S * sr
        self.lo = self.ref - self.SPAN
        self.nb = int(round(2.0 * self.SPAN / self.BIN))
        self.hist = np.zeros(self.nb) if self.enabled else None     # counted runs
        self.pend = np.zeros(self.nb) if self.enabled else None     # the current run, not counted yet
        self.wc = 0.0                    # counted weight
        self.wp = 0.0                    # pending weight
        self.run = 0.0                   # length of the current voiced run (samples)
        self.cur: Optional[int] = None   # the octave in use before the lock
        self.omin = int(math.ceil((hz_to_cents(FMIN) - self.ref) / 1200.0))
        self.omax = int(math.floor((hz_to_cents(FMAX) - self.ref) / 1200.0))

    def _bin(self, c: float) -> int:
        b = int(math.floor((c - self.lo) / self.BIN))
        return 0 if b < 0 else self.nb - 1 if b >= self.nb else b

    def _median(self, with_pending: bool) -> float:
        h = np.add(self.hist, self.pend) if with_pending else self.hist
        tot = self.wc + self.wp if with_pending else self.wc
        cum = np.cumsum(h)                       # sequential sums, as C's loop
        b = int(np.searchsorted(cum, 0.5 * tot, side='left'))
        return self.lo + (min(b, self.nb - 1) + 0.5) * self.BIN

    def _choose(self, c: float) -> int:
        """Octave for the register estimate ``c``, keeping the current one within the hysteresis."""
        o = iround((c - self.ref) / 1200.0)
        if (self.cur is not None and o != self.cur and self.wc >= self.hyst_w
                and abs(c - (self.ref + 1200.0 * self.cur)) <= 600.0 + self.HYST):
            o = self.cur
        o = min(self.omax, max(self.omin, o))
        self.cur = o
        return o

    def _commit(self) -> None:
        self.hist += self.pend
        self.pend[:] = 0.0
        self.wc += self.wp
        self.wp = 0.0

    def octave(self, c: float, dt: float = 0.0) -> int:
        if not self.enabled:
            return 0
        if self.locked is not None:
            return self.locked
        w = max(0.0, float(dt))
        b = self._bin(c)
        self.run += w
        if self.run >= self.min_run:
            if self.wp > 0.0:
                self._commit()
            self.hist[b] += w
            self.wc += w
            if self.wc >= self.lock_w:
                self.locked = self._choose(self._median(False))
                return self.locked
        else:
            self.pend[b] += w
            self.wp += w
        return self._choose(self._median(True) if self.wc + self.wp > 0.0 else c)

    def unvoiced(self) -> None:
        """End of a voiced run: a run shorter than ``MIN_RUN_S`` is dropped."""
        if not self.enabled or self.locked is not None:
            return
        if self.run < self.min_run and self.wp > 0.0:
            self.pend[:] = 0.0
            self.wp = 0.0
        self.run = 0.0


class MonotoneMod(Modifier):
    def __init__(self, note: float, fit: bool, amount: float, sr: int = 22050):
        self.note, self.amount = note, amount / 100.0
        self.fit = OctaveFit(100.0 * note, fit, sr)

    def voiced(self, t, dt, j, f):
        c = hz_to_cents(f)
        target = 100.0 * (self.note + 12.0 * self.fit.octave(c, dt))
        return cents_to_hz(c + self.amount * (target - c))

    def unvoiced(self, t, dt, j):
        self.fit.unvoiced()


class SingMod(Modifier):
    """One note per syllable/word event (or voiced onset, or the tune's own timing)."""

    def __init__(self, notes: Sequence[Sequence[float]], bpm: float, unit: str, transpose: float, fit: bool,
                 glide_ms: float, amount: float, vib_depth: float, vib_rate: float, tempo_pct: float, loop: bool,
                 events: Sequence[Event], sr: int, seed: int, eff: int):
        self.notes = [list(n) for n in notes]
        self.starts = [n[1] for n in self.notes]
        self.total = max(n[1] + n[2] for n in self.notes)
        self.bpm, self.unit, self.transpose, self.fit = bpm, unit, transpose, fit
        self.glide = glide_ms * sr / 1000.0
        self.amount = amount / 100.0
        self.vib_depth, self.vib_rate = vib_depth, vib_rate
        self.tempo = tempo_pct / 100.0
        self.loop, self.sr = loop, sr
        self.mid = mean_pitch(self.notes)
        match = {'auto': MATCH_AUTO, 'syllable': MATCH_SYLLABLE, 'word': MATCH_WORD}.get(unit, 0)
        min_gap = (SING_MIN_GAP_WORD if unit == 'word' else SING_MIN_GAP) * sr
        self.cursor = TriggerCursor(events, match, 0.0, 0.0, seed, rng.stream(eff, rng.P_SCHED), min_gap) if match else None
        self.seen_trigger = -1
        self.idx = -1
        self.implicit = False
        self.oct = 0
        self.have_oct = False
        self.octfit = OctaveFit(100.0 * (self.mid + transpose), fit, sr)
        self.t_switch = 0.0
        self.prev: Optional[float] = None
        self.unv = 0.0             # samples of unvoiced marks since the last voiced one
        self.note_start = 0.0

    def _sec_per_beat(self) -> float:
        return 60.0 / (self.bpm * self.tempo)

    def _target(self) -> float:
        return 100.0 * (self.notes[self.idx][0] + self.transpose + 12.0 * self.oct)

    def _eff(self, t: float) -> float:
        tgt = self._target()
        if self.prev is None or self.glide <= 0.0:
            return tgt
        g = (t - self.t_switch) / self.glide
        return tgt if g >= 1.0 else self.prev + (tgt - self.prev) * g

    def _goto(self, t: float, idx: int) -> None:
        if self.idx >= 0 and self.have_oct:
            self.prev = self._eff(t)
        self.idx = idx
        self.t_switch = t
        self.note_start = t

    def _advance(self, t: float) -> None:
        if self.idx < 0:
            self._goto(t, 0)
            return
        if self.implicit:
            self.implicit = False
            return
        nxt = self.idx + 1
        if nxt >= len(self.notes):
            nxt = 0 if self.loop else len(self.notes) - 1
        self._goto(t, nxt)

    def _events_mode(self) -> bool:
        return self.cursor is not None and self.cursor.seen_any

    def _step(self, t: float, voiced: bool, dt: float) -> None:
        if self.unit == 'tempo':
            beat = t / self.sr / self._sec_per_beat()
            if self.loop and self.total > 0:
                beat = beat - self.total * math.floor(beat / self.total)
            i = max(0, _bisect_right(self.starts, beat) - 1)
            if i != self.idx:
                self._goto(t, i)
            return
        if self.cursor is not None:
            tr = self.cursor.advance(t)
            if tr is not None and tr[1] != self.seen_trigger:
                n_new = tr[1] - self.seen_trigger           # one note per trigger, even coinciding ones
                self.seen_trigger = tr[1]
                for _ in range(n_new):
                    self._advance(t)
        if not voiced:
            self.unv += dt
            return
        onset_mode = self.unit == 'onset' or not self._events_mode()
        if onset_mode:
            if self.idx < 0:
                self._goto(t, 0)
            elif self.unv >= SING_ONSET_GAP * self.sr:
                self.implicit = False
                self._advance(t)
            else:
                held = (t - self.note_start) / self.sr
                if held > self.notes[self.idx][2] * self._sec_per_beat():
                    self.implicit = False
                    self._advance(t)
        elif self.idx < 0:
            self._goto(t, 0)
            self.implicit = True
        self.unv = 0.0

    def voiced(self, t, dt, j, f):
        self._step(t, True, dt)
        c = hz_to_cents(f)
        self.oct = self.octfit.octave(c, dt)
        self.have_oct = True
        tgt = self._eff(t)
        since = t - self.t_switch
        ramp = min(1.0, since / (0.25 * self.sr))
        vib = self.vib_depth * ramp * math.sin(TWO_PI * self.vib_rate * since / self.sr)
        return cents_to_hz(c + self.amount * (tgt + vib - c))

    def unvoiced(self, t, dt, j):
        self._step(t, False, dt)
        self.octfit.unvoiced()


def _bisect_right(a: Sequence[float], x: float) -> int:
    lo, hi = 0, len(a)
    while lo < hi:
        mid = (lo + hi) // 2
        if x < a[mid]:
            hi = mid
        else:
            lo = mid + 1
    return lo


class BoingMod(Modifier):
    def __init__(self, depth: float, freq: float, decay_ms: float, interval_ms: float, events: Sequence[Event],
                 sr: int, seed: int, eff: int):
        self.depth, self.freq, self.sr = depth, freq, sr
        self.tau = decay_ms * sr / 1000.0
        self.cursor = TriggerCursor(events, MATCH_WORD, interval_ms * sr / 1000.0, 0.2, seed,
                                    rng.stream(eff, rng.P_SCHED), 0.08 * sr)

    def _offset(self, t: float) -> float:
        tr = self.cursor.advance(t)
        if tr is None:
            return 0.0
        tau = t - tr[0]
        return self.depth * math.exp(-tau / self.tau) * math.sin(TWO_PI * self.freq * tau / self.sr)

    def voiced(self, t, dt, j, f):
        return f * 2.0 ** (self._offset(t) / 12.0)

    def unvoiced(self, t, dt, j):
        self.cursor.advance(t)


class DerangedMod(Modifier):
    def __init__(self, range_st: float, glide_ms: float, wobble: float, interval_ms: float, events: Sequence[Event],
                 sr: int, seed: int, eff: int):
        self.range, self.wobble, self.sr, self.seed = range_st, wobble, sr, seed
        self.glide = glide_ms * sr / 1000.0
        self.jstream = rng.stream(eff, rng.P_JUMP)
        self.cursor = TriggerCursor(events, MATCH_WORD, interval_ms * sr / 1000.0, 0.35, seed,
                                    rng.stream(eff, rng.P_SCHED), 0.06 * sr)
        self.k = -1
        self.t0 = 0.0
        self.prev = 0.0
        self.target = 0.0
        self.ph1 = self.ph2 = 0.0

    def _base(self, t: float) -> float:
        if self.k < 0:
            return 0.0
        g = 1.0 if self.glide <= 0.0 else min(1.0, (t - self.t0) / self.glide)
        g = g * g * (3.0 - 2.0 * g)
        return self.prev + (self.target - self.prev) * g

    def _update(self, t: float) -> None:
        tr = self.cursor.advance(t)
        if tr is not None and tr[1] != self.k:
            self.prev = self._base(t)
            self.k = tr[1]
            self.t0 = t
            self.target = self.range * (2.0 * rng.uniform(self.seed, self.jstream, 3 * self.k) - 1.0)
            self.ph1 = TWO_PI * rng.uniform(self.seed, self.jstream, 3 * self.k + 1)
            self.ph2 = TWO_PI * rng.uniform(self.seed, self.jstream, 3 * self.k + 2)

    def voiced(self, t, dt, j, f):
        self._update(t)
        st = self._base(t)
        if self.k >= 0:
            tau = (t - self.t0) / self.sr
            st += self.wobble * (0.6 * math.sin(TWO_PI * 3.1 * tau + self.ph1) + 0.4 * math.sin(TWO_PI * 7.3 * tau + self.ph2))
        return f * 2.0 ** (st / 12.0)

    def unvoiced(self, t, dt, j):
        self._update(t)


# ---- laughing / crying: burst schedules shared with the amplitude and noise stages ---------
def hyst_cursor(events: Sequence[Event], sr: int, seed: int, eff: int) -> TriggerCursor:
    """Trigger schedule of ``hysterical`` (word events, else a 0.9 s clock with 30 % jitter)."""
    return TriggerCursor(events, MATCH_WORD, 0.9 * sr, 0.3, seed, rng.stream(eff, rng.P_SCHED), 0.15 * sr)


def hyst_burst(seed: int, eff: int, k: int, intensity: float, sr: int) -> float:
    """Burst length (samples) started by trigger ``k``; 0 = this trigger starts no burst."""
    s = rng.stream(eff, rng.P_JUMP)
    if rng.uniform(seed, s, 3 * k) >= 0.3 + 0.7 * intensity:
        return 0.0
    return (0.35 + 0.45 * rng.uniform(seed, s, 3 * k + 1)) * (0.5 + intensity) * sr


def cry_cursor(events: Sequence[Event], sr: int, seed: int, eff: int, sob_rate: float) -> TriggerCursor:
    """Trigger schedule of ``crying`` (word events, else a 1/sob_rate clock with 35 % jitter)."""
    return TriggerCursor(events, MATCH_WORD, sr / sob_rate, 0.35, seed, rng.stream(eff, rng.P_SCHED), 0.25 * sr)


def cry_sob(seed: int, eff: int, k: int, intensity: float) -> bool:
    """Whether trigger ``k`` starts a sob."""
    return rng.uniform(seed, rng.stream(eff, rng.P_JUMP), 3 * k) < 0.35 + 0.5 * intensity


CRY_SOB_S = 0.6       # sob window (s)


class HystericalMod(Modifier):
    def __init__(self, intensity: float, rate: float, events: Sequence[Event], sr: int, seed: int, eff: int):
        self.i, self.rate, self.sr, self.seed, self.eff = intensity / 100.0, rate, sr, seed, eff
        self.cursor = hyst_cursor(events, sr, seed, eff)
        self.k = -1
        self.t0 = 0.0
        self.blen = 0.0

    def _upd(self, t: float) -> None:
        tr = self.cursor.advance(t)
        if tr is not None and tr[1] != self.k:
            self.k, self.t0 = tr[1], tr[0]
            self.blen = hyst_burst(self.seed, self.eff, self.k, self.i, self.sr)

    def voiced(self, t, dt, j, f):
        self._upd(t)
        i = self.i
        st = 1.0 * i
        tau = t - self.t0
        if self.k >= 0 and tau < self.blen:
            ph = self.rate * tau / self.sr
            fr = ph - math.floor(ph)
            st += 3.0 * i * math.exp(-4.0 * fr) + 3.0 * i * (tau / self.blen) - 1.5 * i
        else:
            st += 0.2 * i * math.sin(TWO_PI * 7.0 * t / self.sr)
        return f * 2.0 ** (st / 12.0)

    def unvoiced(self, t, dt, j):
        self._upd(t)


class CryingMod(Modifier):
    def __init__(self, intensity: float, sob_rate: float, events: Sequence[Event], sr: int, seed: int, eff: int):
        self.i, self.sr, self.seed, self.eff = intensity / 100.0, sr, seed, eff
        self.cursor = cry_cursor(events, sr, seed, eff, sob_rate)
        self.jstream = rng.stream(eff, rng.P_JITTER)
        self.k = -1
        self.t0 = 0.0
        self.sob = False

    def _upd(self, t: float) -> None:
        tr = self.cursor.advance(t)
        if tr is not None and tr[1] != self.k:
            self.k, self.t0 = tr[1], tr[0]
            self.sob = cry_sob(self.seed, self.eff, self.k, self.i)

    def voiced(self, t, dt, j, f):
        self._upd(t)
        i, sr = self.i, self.sr
        st = 1.5 * i + 0.45 * i * (0.6 * math.sin(TWO_PI * 5.3 * t / sr) + 0.4 * math.sin(TWO_PI * 8.1 * t / sr + 1.3))
        if self.k >= 0 and self.sob:
            tau = t - self.t0
            S = CRY_SOB_S * sr
            if tau < S:
                st += i * (4.0 * math.exp(-tau / (0.07 * sr)) - 2.5 * tau / S)
            elif tau < S + 0.3 * sr:
                st += i * (-2.5 * (1.0 - (tau - S) / (0.3 * sr)))
        g = max(-2.5, min(2.5, rng.gauss(self.seed, self.jstream, j)))
        return f * 2.0 ** (st / 12.0) * (1.0 + 0.015 * i * g)

    def unvoiced(self, t, dt, j):
        self._upd(t)


class FuncMod(Modifier):
    """Offline helper for :func:`psola`: ``fn(t_seconds, f_hz) -> f_out_hz``."""

    def __init__(self, fn: Callable[[float, float], float], sr: int):
        self.fn, self.sr = fn, sr

    def voiced(self, t, dt, j, f):
        r = self.fn(t / self.sr, f)
        return f if r is None or not r > 0.0 else float(r)


# =============================================================================================
# the PSOLA stage
# =============================================================================================
@dataclass
class GrainMods:
    """Per-pulse rasp parameters: ``jitter`` (fraction), ``shimmer`` (dB), ``creak`` (0..1)."""
    jitter: float = 0.0
    shimmer: float = 0.0
    creak: float = 0.0
    eff: int = 0


@dataclass
class PsolaConfig:
    """A compiled PSOLA stage: modifier factories (one fresh set per voice), harmony voices
    ``[(cents, gain)]``, formant factor ``phi`` and optional rasp grain modifiers."""
    mods: list[Callable[[], Modifier]] = field(default_factory=list)
    voices: list[tuple[float, float]] = field(default_factory=lambda: [(0.0, 1.0)])
    phi: float = 1.0
    rasp: Optional[GrainMods] = None


def run_psola(x: np.ndarray, sr: int, cfg: PsolaConfig, seed: int = 1, track: Optional[Track] = None,
              time_map: Optional[Callable[[float], float]] = None, out_len: Optional[int] = None) -> np.ndarray:
    """Run one PSOLA stage over float signal ``x``; returns ``out_len`` (default ``len(x)``) samples.

    ``time_map`` (offline only) maps output time to input time (samples) for time-stretching."""
    c = TrackerConfig.for_rate(sr)
    N = len(x)
    M = N if out_len is None else int(out_len)
    phi = float(cfg.phi)
    lat = psola_latency(sr, phi)
    off = c.pmax + 8
    tail = lat + 6 * c.amax + 2 * c.pmax + 4 * c.hop + 16
    if time_map is not None:
        tail += c.amax
    xp = np.concatenate([np.zeros(off), np.asarray(x, dtype=np.float64), np.zeros(tail)])
    span_in = N + lat + 3 * c.amax if time_map is None else max(N, int(math.ceil(time_map(M + 2 * c.amax)))) + lat + 3 * c.amax
    n_frames = span_in // c.hop + 4
    tr = track if track is not None else _track(xp, off, n_frames, c)
    marks = _analysis_marks(xp, off, tr, c, span_in)
    pos = marks.pos
    gmax = int(math.ceil(c.amax / min(phi, 1.0)))
    oo = gmax + 4
    out = np.zeros(oo + M + gmax + c.amax + 8)
    nvoices = len(cfg.voices)
    norm = 1.0 / math.sqrt(sum(g * g for _, g in cfg.voices)) if nvoices > 1 else 1.0
    limit = (M - 1) + c.amax / min(phi, 1.0)
    for vi, (vcents, vgain) in enumerate(cfg.voices):
        mods = [mk() for mk in cfg.mods]
        vfac = 2.0 ** (vcents / 1200.0)
        rs = cfg.rasp
        s, prev_s, j, k = 0.0, None, 0, 0
        while s <= limit:
            ta = s if time_map is None else time_map(s)
            while k < len(pos) - 1 and pos[k] < ta:
                k += 1
            i = k
            if k > 0 and (pos[k] - ta) >= (ta - pos[k - 1]):
                i = k - 1
            if i >= len(pos) - 1:
                break
            a = pos[i]
            lw = a - pos[i - 1] if i > 0 else c.tu
            rw = pos[i + 1] - a
            dt = 0.0 if prev_s is None else s - prev_s
            gain = vgain * norm
            if marks.voiced[i]:
                per = marks.period[i]
                f_in = sr / per
                f = f_in
                for md in mods:
                    f = md.voiced(s, dt, j, f)
                f *= vfac
                r = min(RATIO_MAX, max(RATIO_MIN, f / f_in))
                if rs is not None:
                    if rs.jitter > 0.0:
                        g = max(-2.5, min(2.5, rng.gauss(seed, rng.stream(rs.eff, rng.P_JITTER, vi), j)))
                        r = min(RATIO_MAX, max(RATIO_MIN, r * (1.0 + rs.jitter * g)))
                    if rs.shimmer > 0.0:
                        g = max(-2.5, min(2.5, rng.gauss(seed, rng.stream(rs.eff, rng.P_SHIMMER, vi), j)))
                        gain *= 10.0 ** (rs.shimmer * g / 20.0)
                    if rs.creak > 0.0 and (j & 1):
                        gain *= 1.0 - 0.75 * rs.creak
                step = per / r
                gphi = phi
                gain *= math.sqrt(phi / r)
            else:
                for md in mods:
                    md.unvoiced(s, dt, j)
                step = float(rw)
                gphi = 1.0
            _add_grain(out, oo, xp, off, a, lw, rw, s, gphi, gain)
            prev_s = s
            s += step
            j += 1
    return out[oo:oo + M]


# =============================================================================================
# public offline helper
# =============================================================================================
def psola(pcm: np.ndarray, sr: int, f0_in: Any = None, ratio_or_target_curve: Any = 1.0, *, formant: float = 0.0,
          stretch: float = 1.0, out_len: Optional[int] = None) -> np.ndarray:
    """Formant-preserving TD-PSOLA pitch change (and optional time-stretch) of ``pcm``.

    * ``f0_in``: None (track with :func:`pitch_track`), or ``(times_s, f0_hz)`` from any tracker
      (0 Hz = unvoiced), resampled onto the tracker's 5 ms frames;
    * ``ratio_or_target_curve``:
        - a number: constant pitch ratio (2.0 = one octave up);
        - ``(times_s, target_hz)``: a target pitch curve (Hz, interpolated; <= 0 keeps the input);
        - a 1-D array as long as ``f0_in``'s times (or the tracker's frames): per-frame ratios;
        - a callable ``fn(t_s, f_in_hz) -> f_out_hz``;
    * ``formant``: formant shift in semitones (0 = preserved);
    * ``stretch`` / ``out_len``: time-stretch factor (2.0 = twice as long) or exact output length.

    int16 in -> int16 out; float in -> float out. Without stretch the output has the input's length."""
    x = _as_float(pcm)
    sr = int(sr)
    c = TrackerConfig.for_rate(sr)
    track = None
    if f0_in is not None:
        times, f0 = (np.asarray(f0_in[0], dtype=np.float64), np.asarray(f0_in[1], dtype=np.float64))
        nf = (int(len(x) * max(1.0, stretch)) + psola_latency(sr) * 4) // c.hop + 8
        ft = np.arange(nf) * c.hop / sr
        voiced = np.interp(ft, times, (f0 > 0).astype(np.float64)) >= 0.5
        fz = np.interp(ft, times[f0 > 0], f0[f0 > 0]) if np.any(f0 > 0) else np.zeros(nf)
        ps = np.where(voiced & (fz > 0), sr / np.where(fz > 0, fz, 1.0), 0.0)
        ps = np.minimum(ps, c.pmax - 0.5)
        ps[(ps > 0) & (ps < c.pmin)] = c.pmin
        track = Track(ps, c)
    r = ratio_or_target_curve
    cfg = PsolaConfig()
    if callable(r):
        cfg.mods = [lambda: FuncMod(r, sr)]
    elif isinstance(r, tuple) and len(r) == 2:
        tt, hz = np.asarray(r[0], dtype=np.float64), np.asarray(r[1], dtype=np.float64)

        def fn(ts: float, f: float, tt=tt, hz=hz) -> float:
            v = float(np.interp(ts, tt, hz))
            return v if v > 0.0 else f
        cfg.mods = [lambda: FuncMod(fn, sr)]
    elif isinstance(r, np.ndarray) and r.ndim == 1 and r.size > 1:
        tt = (np.asarray(f0_in[0], dtype=np.float64) if f0_in is not None else np.arange(r.size) * c.hop / sr)
        rr = r.astype(np.float64)

        def fn2(ts: float, f: float, tt=tt, rr=rr) -> float:
            return f * float(np.interp(ts, tt, rr))
        cfg.mods = [lambda: FuncMod(fn2, sr)]
    else:
        ratio = float(r)
        if ratio <= 0.0:
            raise ValueError('pitch ratio must be positive')
        if ratio != 1.0:
            cfg.mods = [lambda: ShiftMod(1200.0 * math.log2(ratio))]
    cfg.phi = 2.0 ** (float(formant) / 12.0)
    M = len(x) if out_len is None else int(out_len)
    tmap = None
    if out_len is not None or stretch != 1.0:
        if out_len is None:
            M = int(round(len(x) * float(stretch)))
        scale = len(x) / float(max(1, M))
        tmap = (lambda s, scale=scale: s * scale)
    y = run_psola(x, sr, cfg, track=track, time_map=tmap, out_len=M)
    if np.asarray(pcm).dtype == np.int16:
        return np.clip(np.floor(y * 32768.0 + 0.5), -32768, 32767).astype(np.int16)
    return y


def time_stretch(pcm: np.ndarray, sr: int, factor: float) -> np.ndarray:
    """Change the duration by ``factor`` (2.0 = twice as long) keeping pitch and formants."""
    return psola(pcm, sr, None, 1.0, stretch=factor)
