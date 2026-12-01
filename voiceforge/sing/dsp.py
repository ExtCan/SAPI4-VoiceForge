"""Signal helpers for singing: pitch tracking, F0 measurement, TD-PSOLA pitch + time modification
and the bridge to :mod:`voiceforge.fx` (ARCHITECTURE.md sections 10 and 13).

* :func:`f0_track`: YIN (de Cheveigne & Kawahara 2002): difference function by FFT correlation,
  cumulative-mean normalisation, absolute threshold, parabolic refinement.
* :func:`measure_f0`: the median YIN F0 of a stretch of audio (used to verify sung notes).
* :func:`pitch_marks`: one analysis mark per pitch period (waveform peak search guided by the F0
  track) in voiced stretches, a mark every ``uv_hop`` seconds elsewhere.
* :func:`psola`: time-domain pitch-synchronous overlap-add with a piecewise-linear time map (output
  time -> input time) and a target F0 curve: Hann grains two analysis periods long, taken at the
  analysis mark nearest the mapped time and laid out at the target period; overlapping windows are
  normalised so raising the pitch does not raise the level. Unvoiced stretches keep their hop.
* :func:`fx_psola`: :func:`voiceforge.fx.psola` when the effects package is installed (imported
  lazily; None when it is missing or refuses the call), so a caller can fall back to
  :func:`psola`.

numpy only. Arrays are float64 on the int16 scale unless stated otherwise.
"""
from __future__ import annotations

import logging
import math
from typing import Callable, List, Optional, Sequence, Tuple

import numpy as np

log = logging.getLogger('voiceforge.sing.dsp')

__all__ = ['f0_track', 'measure_f0', 'f0_frames', 'pitch_crossing', 'voicing_onset', 'pitch_marks', 'psola',
           'fx_psola', 'fx_available', 'frame_energy_db', 'split_on_silence', 'trim_silence', 'quiet_threshold_db',
           'fade']


# =============================================================================================
# pitch
# =============================================================================================
def _frames(x: np.ndarray, win: int, hop: int) -> np.ndarray:
    n = max(1, int(np.ceil(max(len(x) - win, 0) / hop)) + 1)
    pad = np.concatenate([x, np.zeros(max(0, (n - 1) * hop + win - len(x)))])
    idx = np.arange(win)[None, :] + hop * np.arange(n)[:, None]
    return pad[idx]


def f0_track(x: np.ndarray, sr: int, fmin: float = 50.0, fmax: float = 1000.0, hop_s: float = 0.005,
             win_s: float = 0.03, threshold: float = 0.15, silence_db: float = -40.0
             ) -> Tuple[np.ndarray, np.ndarray]:
    """YIN F0 track: (frame centre times in s, F0 in Hz; 0 = unvoiced or silent).

    ``win_s`` integration window, ``hop_s`` frame step, ``threshold`` the CMNDF dip that counts as
    periodic, ``silence_db`` frames this far below the loudest one are unvoiced."""
    x = np.asarray(x, np.float64).ravel()
    W = max(8, int(round(win_s * sr)))
    hop = max(1, int(round(hop_s * sr)))
    tmin = max(2, int(sr / fmax))
    tmax = int(np.ceil(sr / fmin))
    if len(x) < 2:
        return np.zeros(0), np.zeros(0)
    F = _frames(x, W + tmax + 1, hop)
    nfft = 1 << int(np.ceil(np.log2(2 * (W + tmax + 1))))
    head = F[:, :W]
    r = np.fft.irfft(np.conj(np.fft.rfft(head, nfft)) * np.fft.rfft(F, nfft), nfft)[:, :tmax + 1]
    e0 = np.sum(head ** 2, axis=1)
    cs = np.concatenate([np.zeros((len(F), 1)), np.cumsum(F ** 2, axis=1)], axis=1)
    lag = np.arange(tmax + 1)
    d = e0[:, None] + (cs[:, lag + W] - cs[:, lag]) - 2.0 * r
    d[:, 0] = 0.0
    cm = np.cumsum(d[:, 1:], axis=1) / np.arange(1, tmax + 1)[None, :]
    cmndf = np.ones_like(d)
    with np.errstate(divide='ignore', invalid='ignore'):
        cmndf[:, 1:] = np.where(cm > 0, d[:, 1:] / cm, 1.0)
    edb = 10 * np.log10(e0 / W + 1e-9)
    loud = edb > edb.max() + silence_db
    f0 = np.zeros(len(F))
    for i in np.nonzero(loud)[0]:
        c = cmndf[i]
        below = np.nonzero(c[tmin:tmax] < threshold)[0]
        if not len(below):
            continue
        t = tmin + int(below[0])
        while t + 1 < tmax and c[t + 1] < c[t]:
            t += 1
        a, b, cc = c[t - 1], c[t], c[t + 1]
        den = a - 2 * b + cc
        dt = 0.5 * (a - cc) / den if den > 0 else 0.0
        f0[i] = sr / (t + float(np.clip(dt, -1, 1)))
    times = (np.arange(len(F)) * hop + W / 2.0) / sr
    return times, f0


def measure_f0(pcm: np.ndarray, sr: int, start: float = 0.0, end: Optional[float] = None,
               fmin: float = 50.0, fmax: float = 1000.0, trim: float = 0.2, refine: bool = True) -> float:
    """F0 (Hz) of ``pcm[start:end]`` (seconds), ignoring ``trim`` (fraction) at both ends of the
    stretch; 0.0 when nothing voiced is found. Expected F0 range ``fmin``..``fmax``.

    The median YIN F0 of the voiced frames is refined (``refine``) by the peak of the normalised
    autocorrelation of the voiced part of the stretch within +-15 % of that period, with parabolic
    interpolation: on a short vowel whose formants move, single YIN frames are biased by up to
    about 1 %, while the whole-stretch correlation peak sits at the true mean period."""
    x = np.asarray(pcm, np.float64).ravel()
    a = int(round(start * sr))
    b = len(x) if end is None else int(round(end * sr))
    span = b - a
    a2, b2 = a + int(span * trim), b - int(span * trim)
    seg = x[max(0, a2):max(a2, b2)]
    if len(seg) < int(0.02 * sr):
        seg = x[max(0, a):max(a, b)]
    if len(seg) < 8:
        return 0.0
    win = min(0.03, max(0.012, 0.5 * len(seg) / sr, 2.2 / max(fmin, 1.0)))
    hop = 0.002
    t, f = f0_track(seg, sr, fmin=fmin, fmax=fmax, win_s=win, hop_s=hop)
    v = f[f > 0]
    if not len(v):
        return 0.0
    coarse = float(np.median(v))
    if not refine:
        return coarse
    # voiced part of the stretch: from the first to the last voiced frame's window; correlate its
    # LPC residual (the pulse train repeats even when the formants move from period to period)
    vi = np.nonzero(f > 0)[0]
    W = int(round(win * sr))
    h = int(round(hop * sr))
    voiced = seg[vi[0] * h:min(len(seg), vi[-1] * h + W)]
    P0 = sr / coarse
    for y, min_r in ((_lpc_residual(voiced, order=min(20, max(8, sr // 1100))), 0.2), (voiced, 0.5)):
        f = _ac_peak(y, sr, P0, min_r)
        # a refinement moves YIN by its bias (~1 %), not by a semitone: a larger move means the
        # correlation locked onto something else (e.g. a repeated noise frame of an aspiration)
        if f is not None and abs(1200.0 * np.log2(f / coarse)) < 50.0:
            return f
    return coarse


def f0_frames(pcm: np.ndarray, sr: int, start: float, end: float, fmin: float, fmax: float,
              trim: float = 0.1) -> np.ndarray:
    """F0 (Hz) of every voiced YIN frame (2 ms hop) in ``pcm[start:end]`` (seconds) without
    ``trim`` (fraction) at both ends: the raw material for spread statistics."""
    x = np.asarray(pcm, np.float64).ravel()
    a = int(round(start * sr))
    b = int(round(end * sr))
    span = b - a
    seg = x[max(0, a + int(span * trim)):max(0, b - int(span * trim))]
    if len(seg) < int(0.015 * sr):
        return np.zeros(0)
    win = min(0.03, max(0.012, 0.5 * len(seg) / sr, 2.2 / max(fmin, 1.0)))
    _, f = f0_track(seg, sr, fmin=fmin, fmax=fmax, win_s=win, hop_s=0.002)
    return f[f > 0]


def _fine_track(x: np.ndarray, sr: int, a: int, b: int, f_lo: float, f_hi: float, hop_s: float = 0.001
                ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, int]:
    """YIN at 1 ms steps over samples a..b with a short window (1.3 of the longest period):
    (frame start times in s, F0, frame energy in dB, window length)."""
    a = max(0, a)
    b = min(len(x), b)
    seg = x[a:b]
    W = max(int(0.004 * sr), int(round(1.3 * sr / f_lo)))
    if len(seg) < W + int(sr / f_lo) + 4:
        return np.zeros(0), np.zeros(0), np.zeros(0), W
    t, f = f0_track(seg, sr, fmin=f_lo, fmax=f_hi, hop_s=hop_s, win_s=W / float(sr), threshold=0.2,
                    silence_db=-60.0)
    hop = max(1, int(round(hop_s * sr)))
    starts = np.arange(len(t)) * hop
    e = np.array([np.mean(seg[s:s + W] ** 2) if s < len(seg) else 0.0 for s in starts])
    edb = 10 * np.log10(e + 1e-9)
    return (a + starts) / float(sr), f, edb, W


def local_period_track(pcm: np.ndarray, sr: int, t_lo: float, t_hi: float, f_lo: float, f_hi: float,
                       hop_s: float = 0.0005, min_r: float = 0.6, max_zcr: float = 0.2
                       ) -> Tuple[np.ndarray, np.ndarray]:
    """Symmetric instantaneous pitch: at each time ``t`` (``hop_s`` steps in ``t_lo``..``t_hi``)
    the lag ``tau`` in ``sr/f_hi``..``sr/f_lo`` that best correlates the one period *before* ``t``
    with the one period *after* it (normalised; the highest local peak, or the peak at half its
    lag when that is within 5 % as high, against octave errors; parabolic refinement). Being
    symmetric about ``t``, it has no lag in either direction: across a pitch step it changes where
    the step is, to within the pulse spacing. Returns (times, F0 Hz; 0 where the peak is below
    ``min_r``, lies on the edge of the lag range (the true period is outside it), or the
    zero-crossing rate around ``t`` is above ``max_zcr`` per sample, i.e. noise)."""
    full = np.asarray(pcm).ravel()
    p_min = max(2, int(math.floor(sr / f_hi)))
    p_max = int(math.ceil(sr / f_lo))
    a = max(p_max + 1, int(round(t_lo * sr)))
    b = min(len(full) - p_max - 2, int(round(t_hi * sr)))
    if b <= a:
        return np.zeros(0), np.zeros(0)
    base = a - p_max - 1                                                 # work on the stretch only
    x = np.asarray(full[base:b + p_max + 3], np.float64)
    hop = max(1, int(round(hop_s * sr)))
    tt_abs = np.arange(a, b, hop)
    tt = tt_abs - base
    S = np.concatenate([[0.0], np.cumsum(x * x)])
    taus = np.arange(p_min - 1, p_max + 2)
    R = np.zeros((len(taus), len(tt)))
    for k, tau in enumerate(taus):
        C = np.concatenate([[0.0], np.cumsum(x[:-tau] * x[tau:])])      # C[m] = sum_{i<m} x[i] x[i+tau]
        corr = C[tt] - C[tt - tau]                                       # sum_{m=t-tau}^{t-1} x[m] x[m+tau]
        e1 = S[tt] - S[tt - tau]
        e2 = S[tt + tau] - S[tt]
        den = np.sqrt(np.maximum(e1 * e2, 1e-12))
        R[k] = corr / den
    # fricatives and aspiration: many zero crossings (an engine that re-uses noise frames can
    # still correlate at a multiple of the frame length)
    zc = np.concatenate([[0], np.cumsum(np.abs(np.diff(np.signbit(x).astype(np.int8))))])
    lo_i, hi_i = np.maximum(tt - p_max, 0), np.minimum(tt + p_max, len(x) - 1)
    zcr = (zc[hi_i] - zc[lo_i]) / np.maximum(1, hi_i - lo_i)
    f = np.zeros(len(tt))
    for j in range(len(tt)):
        if zcr[j] > max_zcr:
            continue
        r = R[:, j]
        inner = r[1:-1]
        best = int(np.argmax(inner))
        pk = inner[best]
        if pk < min_r or best == 0 or best == len(inner) - 1:      # weak, or the true peak is outside
            continue
        half = (taus[best + 1]) / 2.0                                    # octave guard: a true sub-multiple only
        for q in range(len(inner)):
            if abs(taus[q + 1] - half) <= 0.06 * half and inner[q] >= 0.95 * pk and r[q] <= inner[q] >= r[q + 2]:
                best = q
                break
        r0, r1, r2 = r[best], r[best + 1], r[best + 2]
        den = r0 - 2 * r1 + r2
        dt = 0.5 * (r0 - r2) / den if den < 0 else 0.0
        f[j] = sr / (taus[best + 1] + float(np.clip(dt, -0.5, 0.5)))
    return tt_abs / float(sr), f


#: pitch_crossing(): seconds after a crossing in which the pitch may not return to the old side
CROSSING_STAY = 0.03


def pitch_crossing(pcm: np.ndarray, sr: int, t_lo: float, t_hi: float, f_from: float, f_to: float
                   ) -> Optional[float]:
    """When (seconds) the pitch of ``pcm`` crosses the middle (geometric mean) of ``f_from`` and
    ``f_to`` on its way from one to the other, searched in ``t_lo``..``t_hi``, from
    :func:`local_period_track` (5 ms running median): the first time on the new side from which
    the next ``hold`` seconds have at least 75 % voiced frames on the new side, whose next
    ``CROSSING_STAY`` (30 ms; chosen against the 'exact' path's ground truth) have no frame on
    the old side, and whose next 30 ms reach the new note (median within 40 % of the interval):
    a voicing offset or a consonant transition gives short blips. Interpolated in log frequency
    with the last time on the old side when that is at most 5 ms earlier; after an unvoiced
    stretch (a consonant) it is the time the new pitch becomes audible. Frames that are noisy
    (zero-crossing rate over 0.08 per sample) and more than 12 dB below the loudest frame do not count. None when no
    such time is found or the pitch never was on the old side in the stretch."""
    hold = 0.012
    lo_f, hi_f = min(f_from, f_to) / 1.12, max(f_from, f_to) * 1.12
    ts, f_raw = local_period_track(pcm, sr, t_lo, t_hi, lo_f, hi_f)
    if len(ts) < 2:
        return None
    # 5 ms running median of the voiced values: the period estimate flickers around the middle
    # by a pulse spacing while the pitch passes it
    # aspiration and breath (an engine's re-used noise frames can still correlate) are both
    # quieter than the vowels and noisier: a frame counts when it is clearly voiced (at most
    # 0.08 zero crossings per sample) or within 12 dB of the loudest frame in the stretch
    x = np.asarray(pcm, np.float64).ravel()
    half = int(round(sr / lo_f))
    cs = np.concatenate([[0.0], np.cumsum(x * x)])
    zc = np.concatenate([[0], np.cumsum(np.abs(np.diff(np.signbit(x).astype(np.int8))))])
    ii = np.clip((ts * sr).astype(np.int64), 0, len(x))
    i0, i1 = np.maximum(ii - half, 0), np.minimum(ii + half, len(x) - 1)
    edb = 10.0 * np.log10((cs[i1] - cs[i0]) / np.maximum(1, i1 - i0) + 1e-9)
    zcr = (zc[i1] - zc[i0]) / np.maximum(1, i1 - i0)
    f_raw = np.where((zcr <= 0.08) | (edb >= edb.max() - 12.0), f_raw, 0.0)
    w = max(1, int(round(0.0025 / (ts[1] - ts[0]))))
    f = np.zeros_like(f_raw)
    for i in range(len(f_raw)):
        v = f_raw[max(0, i - w):i + w + 1]
        v = v[v > 0]
        if f_raw[i] > 0 and len(v):
            f[i] = float(np.median(v))
    mid = math.sqrt(f_from * f_to)
    up = f_to > f_from
    ok = f > 0
    new = ok & ((f > mid) if up else (f < mid))
    old = ok & ~new
    run = max(2, int(round(hold / (ts[1] - ts[0]))))
    seen_old = False
    arrive = max(run, int(round(0.03 / (ts[1] - ts[0]))))
    stay = max(run, int(round(CROSSING_STAY / (ts[1] - ts[0]))))
    span_c = abs(1200.0 * math.log2(f_to / f_from))

    def arrives(i: int) -> bool:
        """The pitch really reaches the new note within 30 ms (not a blip of a transition)."""
        v = f[i:i + arrive]
        v = v[v > 0]
        return bool(len(v)) and abs(1200.0 * math.log2(float(np.median(v)) / f_to)) <= 0.4 * span_c
    for i in range(len(f)):
        if old[i]:
            seen_old = True
        if (seen_old and new[i] and i + run <= len(f) and not np.any(old[i:i + stay])
                and np.mean(new[i:i + run]) >= 0.75 and arrives(i)):
            j = i - 1
            while j >= 0 and not ok[j]:
                j -= 1
            if j >= 0 and old[j] and ts[i] - ts[j] <= 0.005:
                l1, l2, lm = math.log(f[j]), math.log(f[i]), math.log(mid)
                r = (lm - l1) / (l2 - l1) if l2 != l1 else 0.0
                return float(ts[j] + min(1.0, max(0.0, r)) * (ts[i] - ts[j]))
            # across an unvoiced stretch (a consonant): when the new pitch becomes audible
            return float(ts[i])
    return None


def voicing_onset(pcm: np.ndarray, sr: int, t_lo: float, t_hi: float, f_ref: float, rel_db: float = -25.0,
                  f_prev: Optional[float] = None) -> Optional[float]:
    """When (seconds) periodic sound near ``f_ref`` (within a fifth) starts in ``t_lo``..``t_hi``:
    the first YIN frame (1 ms steps) that begins five voiced frames in a row and is within
    ``rel_db`` of the loudest voiced frame, timed at the middle of its energy window. A frame
    with more than 0.08 zero crossings per sample counts only within 12 dB of the loudest one
    (aspiration). ``f_prev``: the pitch of the note before, in a join: frames nearer to it than
    to ``f_ref`` do not count. None when nothing voiced is found."""
    x = np.asarray(pcm, np.float64).ravel()
    lo_f, hi_f = f_ref / 1.5, f_ref * 1.5
    ts, f, edb, W = _fine_track(x, sr, int(t_lo * sr), int(t_hi * sr), lo_f, hi_f)
    if not len(ts):
        return None
    # aspiration and breath (an engine's re-used noise frames can still look periodic): a frame
    # is voiced when it has few zero crossings, or is within 12 dB of the loudest voiced frame
    zc = np.concatenate([[0], np.cumsum(np.abs(np.diff(np.signbit(x).astype(np.int8))))])
    i0 = np.clip((ts * sr).astype(np.int64), 0, len(x) - 1)
    i1 = np.minimum(i0 + W, len(x) - 1)
    zcr = (zc[i1] - zc[i0]) / np.maximum(1, i1 - i0)
    ok = (f > 0)
    if not np.any(ok):
        return None
    ref = float(np.max(edb[ok]))
    ok &= (zcr <= 0.08) | (edb >= ref - 12.0)
    if f_prev and abs(math.log(f_ref / f_prev)) > 1e-3:
        # through a join: the previous note's pitch (its fading tail) is not the new onset
        with np.errstate(divide='ignore'):
            ok &= np.abs(np.log(np.maximum(f, 1e-3) / f_ref)) < np.abs(np.log(np.maximum(f, 1e-3) / f_prev))
    good = ok & (edb >= ref + rel_db)
    for i in range(len(f) - 4):
        if np.all(good[i:i + 5]):
            return float(ts[i] + W / 2.0 / sr)
    return None


def residual_stretch(pcm: np.ndarray, sr: int, start: float, end: float, block: float = 0.03,
                     pad: float = 0.05) -> np.ndarray:
    """``pcm`` as LPC residual over ``start - pad`` .. ``end + pad`` seconds (zero elsewhere): one
    LPC fit per ``block`` seconds, so moving formants are followed. Its periods are pulses, so a
    period-to-period correlation is not pulled by formant transitions."""
    x = np.asarray(pcm, np.float64).ravel()
    i0, i1 = max(0, int((start - pad) * sr)), min(len(x), int((end + pad) * sr))
    y = np.zeros(len(x))
    blk = max(16, int(block * sr))
    order = min(20, max(8, sr // 1100))
    for q in range(i0, i1, blk):
        s0 = max(i0, q - 4 * order)
        e = _lpc_residual(x[s0:min(i1, q + blk)], order=order)
        y[q:q + len(e) - (q - s0)] = e[q - s0:]
    return y


def _ac_peak(y: np.ndarray, sr: int, P0: float, min_r: float) -> Optional[float]:
    """F0 from the normalised autocorrelation peak of ``y`` within +-15 % of period ``P0``
    (parabolic interpolation); None when the peak is weaker than ``min_r`` or on the range edge."""
    lo, hi = int(np.floor(P0 * 0.85)), int(np.ceil(P0 * 1.15))
    if len(y) < hi + max(8, int(P0)):
        return None
    rs = {}
    for tau in range(max(2, lo - 1), hi + 2):
        p, q = y[:-tau], y[tau:]
        den = np.sqrt(np.dot(p, p) * np.dot(q, q))
        rs[tau] = float(np.dot(p, q) / den) if den > 0 else 0.0
    best = max(range(max(2, lo), hi + 1), key=lambda t: rs[t])
    if rs[best] < min_r or best in (max(2, lo), hi):
        return None
    r0, r1, r2 = rs[best - 1], rs[best], rs[best + 1]
    den = r0 - 2 * r1 + r2
    dt = 0.5 * (r0 - r2) / den if den < 0 else 0.0
    return float(sr / (best + float(np.clip(dt, -0.5, 0.5))))


def _lpc_residual(x: np.ndarray, order: int = 16) -> np.ndarray:
    """Prediction residual of ``x`` through one autocorrelation-method LPC fit (Levinson-Durbin,
    Hann-windowed analysis, slight lag window), returned as e[n] = x[n] + sum a_k x[n-k]."""
    x = np.asarray(x, np.float64)
    n = len(x)
    if n <= order + 2:
        return x
    w = x * np.hanning(n)
    r = np.array([np.dot(w[:n - k], w[k:]) for k in range(order + 1)])
    if r[0] <= 0:
        return x
    r[0] *= 1.0 + 1e-6
    r[1:] *= np.exp(-0.5 * (2 * np.pi * 60.0 / 22050.0 * np.arange(1, order + 1)) ** 2)
    a = np.zeros(order + 1)
    a[0] = 1.0
    err = r[0]
    for i in range(1, order + 1):
        acc = r[i] + np.dot(a[1:i], r[i - 1:0:-1])
        k = -acc / err
        a[1:i + 1] = a[1:i + 1] + k * np.concatenate((a[i - 1:0:-1], [1.0]))
        err *= 1.0 - k * k
        if err <= 0:
            break
    return np.convolve(x, a)[:n]


def frame_energy_db(x: np.ndarray, sr: int, win_s: float = 0.01) -> np.ndarray:
    """Energy in dB re full scale (int16) of consecutive ``win_s`` frames."""
    x = np.asarray(x, np.float64).ravel()
    n = max(1, int(round(win_s * sr)))
    m = len(x) // n
    if m == 0:
        return np.full(1, -120.0)
    e = np.mean(x[:m * n].reshape(m, n) ** 2, axis=1)
    return 10 * np.log10(e / 32768.0 ** 2 + 1e-12)


def quiet_threshold_db(e: np.ndarray, floor_db: float = -45.0) -> float:
    """Energy (dB) below which a frame counts as silence: ``floor_db`` under the loudest frame, or
    6 dB over the noise floor (10th percentile of the frames) when that is higher."""
    if not len(e):
        return -120.0
    return max(float(e.max()) + floor_db, min(float(np.percentile(e, 10)) + 6.0, float(e.max()) - 15.0))


def trim_silence(x: np.ndarray, sr: int, floor_db: float = -45.0) -> np.ndarray:
    """``x`` without the quiet frames (10 ms, :func:`quiet_threshold_db`) at both ends."""
    x = np.asarray(x)
    e = frame_energy_db(x, sr, 0.01)
    hop = max(1, int(round(0.01 * sr)))
    loud = np.nonzero(e >= quiet_threshold_db(e, floor_db))[0]
    if not len(loud):
        return x
    return x[loud[0] * hop:min(len(x), (loud[-1] + 1) * hop)]


def split_on_silence(x: np.ndarray, sr: int, n: int, min_gap: float = 0.12, floor_db: float = -45.0
                     ) -> Optional[List[Tuple[int, int]]]:
    """``n`` (start, end) sample ranges of sound separated by the ``n - 1`` longest silent gaps
    (frames below ``floor_db`` re the loudest frame, or below the noise floor (10th percentile)
    + 6 dB when that is higher, for at least ``min_gap`` seconds), each trimmed of silence; None
    when fewer such gaps exist."""
    e = frame_energy_db(x, sr, 0.01)
    hop = max(1, int(round(0.01 * sr)))
    quiet = e < quiet_threshold_db(e, floor_db)
    runs: List[Tuple[int, int]] = []
    i = 0
    while i < len(quiet):
        if quiet[i]:
            j = i
            while j < len(quiet) and quiet[j]:
                j += 1
            runs.append((i, j))
            i = j
        else:
            i += 1
    loud = np.nonzero(~quiet)[0]
    if not len(loud):
        return None
    first, last = loud[0], loud[-1] + 1
    inner = [(a, b) for a, b in runs if a > first and b < last and (b - a) * 0.01 >= min_gap]
    if len(inner) < n - 1:
        return None
    gaps = sorted(sorted(inner, key=lambda r: r[1] - r[0], reverse=True)[:n - 1])
    bounds = [first] + [g for ab in gaps for g in ab] + [last]
    out = []
    for k in range(n):
        a, b = bounds[2 * k], bounds[2 * k + 1]
        out.append((a * hop, min(len(x), b * hop)))
    return out


def fade(x: np.ndarray, n_in: int, n_out: int) -> np.ndarray:
    """Raised-cosine fade in / out of ``n_in`` / ``n_out`` samples (copy)."""
    y = np.array(x, np.float64)
    if n_in > 0 and len(y):
        k = min(n_in, len(y))
        y[:k] *= 0.5 - 0.5 * np.cos(np.pi * (np.arange(k) + 0.5) / k)
    if n_out > 0 and len(y):
        k = min(n_out, len(y))
        y[len(y) - k:] *= 0.5 + 0.5 * np.cos(np.pi * (np.arange(k) + 0.5) / k)
    return y


# =============================================================================================
# PSOLA
# =============================================================================================
def pitch_marks(x: np.ndarray, sr: int, times: np.ndarray, f0: np.ndarray, uv_hop: float = 0.005
                ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Analysis marks (sample positions), their local period in samples and a voiced flag.

    In voiced stretches (F0 track > 0) marks are one period apart, each moved to the strongest
    peak (of the sign that dominates the stretch) within a quarter period of its prediction. Unvoiced
    stretches get a mark every ``uv_hop`` seconds with that hop as their period."""
    x = np.asarray(x, np.float64).ravel()
    n = len(x)
    hop_uv = max(2, int(round(uv_hop * sr)))
    if n == 0:
        return np.zeros(0, np.int64), np.zeros(0), np.zeros(0, bool)

    def f0_at(pos: float) -> float:
        if not len(times):
            return 0.0
        k = int(np.clip(np.searchsorted(times * sr, pos), 0, len(times) - 1))
        return float(f0[k])
    marks: List[int] = []
    per: List[float] = []
    voiced: List[bool] = []
    pos = 0.0
    sign = 1.0
    while pos < n:
        f = f0_at(pos)
        if f > 0:
            P = sr / f
            # locate the stretch's dominant polarity once per entry into a voiced region
            if not voiced or not voiced[-1]:
                w = x[int(pos):int(pos + 3 * P)]
                sign = 1.0 if len(w) == 0 or w.max() >= -w.min() else -1.0
                a, b = int(pos), int(min(n, pos + P))
            else:
                c = pos
                a, b = int(max(0, c - P / 4)), int(min(n, c + P / 4 + 1))
            if b <= a:
                break
            k = a + int(np.argmax(sign * x[a:b]))
            if marks and k <= marks[-1]:
                k = marks[-1] + max(1, int(P * 0.5))
            if k >= n:
                break
            marks.append(k)
            per.append(P)
            voiced.append(True)
            pos = k + P
        else:
            k = int(pos)
            marks.append(k)
            per.append(float(hop_uv))
            voiced.append(False)
            pos = k + hop_uv
    return np.asarray(marks, np.int64), np.asarray(per, np.float64), np.asarray(voiced, bool)


def psola(x: np.ndarray, sr: int, out_len: int, map_out: Sequence[float], map_in: Sequence[float],
          target_f0: Optional[Callable[[float], float]] = None, marks: Optional[Tuple] = None,
          f0_track_result: Optional[Tuple[np.ndarray, np.ndarray]] = None) -> np.ndarray:
    """TD-PSOLA pitch and time modification of ``x`` (module docstring).

    ``out_len``: output length in samples. ``map_out`` / ``map_in``: increasing knots of the
    piecewise-linear time map in samples (output position -> input position). ``target_f0``: output
    sample position -> Hz (None or a value <= 0 keeps the analysis pitch). ``marks``: precomputed
    :func:`pitch_marks` result; ``f0_track_result``: a precomputed :func:`f0_track` of ``x``."""
    x = np.asarray(x, np.float64).ravel()
    y = np.zeros(out_len + 4 * sr // 50 + 2)
    wsum = np.zeros_like(y)
    if len(x) == 0 or out_len <= 0:
        return np.zeros(max(0, out_len))
    if marks is None:
        t, f = f0_track_result if f0_track_result is not None else f0_track(x, sr)
        marks = pitch_marks(x, sr, t, f)
    mk, per, vo = marks
    if not len(mk):
        return np.zeros(out_len)
    mo = np.asarray(map_out, np.float64)
    mi = np.asarray(map_in, np.float64)
    t_out = 0.0
    while t_out < out_len:
        t_in = float(np.interp(t_out, mo, mi))
        k = int(np.searchsorted(mk, t_in))
        if k >= len(mk):
            k = len(mk) - 1
        elif k > 0 and abs(mk[k - 1] - t_in) <= abs(mk[k] - t_in):
            k -= 1
        Pa = max(2.0, per[k])
        if vo[k] and target_f0 is not None:
            ft = float(target_f0(t_out))
            Ps = sr / ft if ft > 0 else Pa
        else:
            Ps = Pa
        L = int(round(Pa))
        c = int(mk[k])
        a, b = c - L, c + L + 1
        seg = np.zeros(2 * L + 1)
        sa, sb = max(0, a), min(len(x), b)
        seg[sa - a:sb - a] = x[sa:sb]
        win = np.hanning(2 * L + 3)[1:-1]
        pos = int(round(t_out)) - L
        oa, ob = max(0, pos), min(len(y), pos + 2 * L + 1)
        if ob > oa:
            y[oa:ob] += (seg * win)[oa - pos:ob - pos]
            wsum[oa:ob] += win[oa - pos:ob - pos]
        t_out += max(1.0, Ps)
    y = y / np.maximum(wsum, 1.0)
    return y[:out_len]


# =============================================================================================
# voiceforge.fx bridge (builder D1)
# =============================================================================================
def fx_available() -> bool:
    """True when :mod:`voiceforge.fx` with ``psola`` and ``pitch_track`` can be imported."""
    try:
        from .. import fx  # noqa: F401  (lazy: written concurrently by another builder)
    except Exception as e:                  # ImportError, or an fx module that fails while importing
        log.debug('voiceforge.fx unavailable: %s', e)
        return False
    return callable(getattr(fx, 'psola', None)) and callable(getattr(fx, 'pitch_track', None))


def fx_psola(x: np.ndarray, sr: int, target_hz: Callable[[float], float],
             f0_in: Optional[Tuple[np.ndarray, np.ndarray]] = None) -> Optional[np.ndarray]:
    """Pitch-shift ``x`` (same length) so its voiced parts follow ``target_hz(sample position)``,
    with :func:`voiceforge.fx.psola` (contract: ``psola(pcm, sr, f0_in, ratio_or_target_curve) ->
    pcm``, int16 in/out). ``f0_in``: (times s, F0 Hz) of ``x`` from the caller's own analysis
    (else voiceforge.fx tracks ``x``; frames it calls unvoiced keep their pitch). Returns float64,
    or None when voiceforge.fx is missing or refuses the call (the caller then uses :func:`psola`)."""
    if not fx_available():
        return None
    from .. import fx
    xf = np.asarray(x, np.float64) / 32768.0            # fx: float in (full scale 1.0) -> float out
    try:
        if f0_in is not None:
            times, f0 = f0_in
        else:
            times, f0 = fx.pitch_track(xf, sr)
        times = np.asarray(times, np.float64)
        f0 = np.asarray(f0, np.float64)
        target = np.array([target_hz(t * sr) for t in times], np.float64)
        target = np.where(f0 > 0, target, 0.0)
        # documented form first: f0_in = (times_s, f0_hz), target = (times_s, target_hz)
        attempts = (lambda: fx.psola(xf, sr, (times, f0), (times, target)),
                    lambda: fx.psola(xf, sr, f0, target))
        for call in attempts:
            try:
                out = call()
            except (TypeError, ValueError) as e:
                log.debug('fx.psola call form refused: %s', e)
                continue
            out = np.asarray(out, np.float64).ravel()
            if len(out) == len(xf) and np.all(np.isfinite(out)):
                return out * 32768.0
            log.debug('fx.psola returned %d samples for %d; not used', len(out), len(xf))
    except Exception as e:                  # the fx package is concurrent work; never let it break singing
        log.info('voiceforge.fx.psola failed (%s); using the built-in PSOLA', e)
    return None
