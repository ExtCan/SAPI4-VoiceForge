"""Acoustic measurements used to verify voice designs, encoders and adaptation (numpy only).

These are the measuring instruments behind ``tests/test_ms_transform.py``, ``tests/test_ms_encoder.py``
and ``docs/VOICE_DESIGN.md``. They work on any mono signal (float or int16 scale; levels are reported
relative to int16 full scale 32768) and make no assumption about the voice that produced it.

* :func:`f0_track` / :func:`f0_stats` - YIN pitch tracker (cumulative mean normalised difference,
  de Cheveigne & Kawahara 2002) with parabolic refinement; F0 median, percentiles, voicing rate.
* :func:`formants` - per-frame LPC root formants (F1..F4 and their bandwidths), medians over voiced
  frames.
* :func:`envelope_warp_factor` - the frequency scale factor alpha that best maps the average LPC
  envelope of one signal onto another's (VTLN-style grid search). It measures a formant shift
  without having to identify individual formants.
* :func:`ltas` / :func:`spectral_tilt` / :func:`spectral_centroid` / :func:`band_level_db` -
  long-term average spectrum over voiced frames, its regression slope in dB per octave, centroid
  and band levels.
* :func:`active_level_db` / :func:`active_duration` - speech level (RMS of the frames within
  ``threshold_db`` of the loudest one) and the active speech time (frames also above the
  background noise, :func:`noise_floor_db` / :func:`speech_threshold_db`).
* :func:`hnr_db` - harmonics-to-noise ratio from the normalised autocorrelation at the pitch lag,
  optionally above a cut-off frequency (breathiness).
* :func:`period_perturbation` - jitter and shimmer from waveform peaks tracked period by period.
* :func:`seg_snr` / :func:`snr_db` / :func:`log_spectral_distance` - waveform fidelity.
* :func:`cepstra` / :func:`mfcc` / :func:`dtw` - LPC cepstra, mel cepstra and dynamic time warping
  (alignment for adaptation); all vectorised over frames (:func:`lpc_batch`).
* :func:`zff_epochs` - glottal closure instants by zero-frequency filtering (pitch marks for the
  encoder); :func:`noise_gate` - a light spectral gate for room noise; :func:`join_distances` -
  level and spectral-shape discontinuity at unit joins.
"""
from __future__ import annotations

import hashlib
import logging
import threading
from collections import OrderedDict
from typing import Dict, List, Optional, Tuple

import numpy as np

log = logging.getLogger('voiceforge.ms.analysis')

__all__ = [
    'frames', 'f0_track', 'f0_stats', 'lpc', 'lpc_envelope_db', 'formants', 'envelope_warp_factor',
    'ltas', 'spectral_tilt', 'spectral_centroid', 'band_level_db', 'active_level_db', 'active_mask',
    'active_duration', 'frame_energy_db', 'noise_floor_db', 'speech_threshold_db', 'hnr_db',
    'period_perturbation', 'seg_snr', 'snr_db', 'log_spectral_distance', 'cepstra', 'dtw', 'FULL_SCALE',
    'lpc_batch', 'mel_filterbank', 'mfcc', 'typical_period_s', 'zff_signal', 'zff_epochs', 'noise_gate',
    'join_distances',
]

FULL_SCALE = 32768.0


def _f64(x) -> np.ndarray:
    return np.asarray(x, np.float64).ravel()


def frames(x: np.ndarray, win: int, hop: int, pad: bool = True) -> np.ndarray:
    """(n_frames, win) view-copy of ``x`` cut every ``hop`` samples (zero padded at the end)."""
    x = _f64(x)
    if pad:
        n = max(1, int(np.ceil(max(len(x) - win, 0) / hop)) + 1)
        x = np.concatenate([x, np.zeros(max(0, (n - 1) * hop + win - len(x)))])
    else:
        n = max(0, (len(x) - win) // hop + 1)
    if n == 0:
        return np.zeros((0, win))
    idx = np.arange(win)[None, :] + hop * np.arange(n)[:, None]
    return x[idx]


class _Cache:
    """A small least-recently-used cache (measurements repeat on the same signals: every design
    and adaptation step measures the recording, the base render and the result)."""

    def __init__(self, n: int):
        self.n = n
        self.d: 'OrderedDict' = OrderedDict()
        self.lock = threading.Lock()

    def get(self, k):
        with self.lock:
            v = self.d.get(k)
            if v is not None:
                self.d.move_to_end(k)
            return v

    def put(self, k, v) -> None:
        with self.lock:
            self.d[k] = v
            self.d.move_to_end(k)
            while len(self.d) > self.n:
                self.d.popitem(last=False)


_F0_CACHE = _Cache(48)


def _digest(x: np.ndarray) -> str:
    return hashlib.sha1(np.ascontiguousarray(x).view(np.uint8)).hexdigest() + str(len(x))


# =============================================================================================
# pitch
# =============================================================================================
def f0_track(x: np.ndarray, sr: int, fmin: float = 50.0, fmax: float = 600.0, hop_s: float = 0.005,
             win_s: float = 0.03, threshold: float = 0.2, silence_db: float = -40.0
             ) -> Tuple[np.ndarray, np.ndarray]:
    """YIN F0 track: returns (times_s, f0_hz) with 0 for unvoiced frames.

    Per frame (``win_s`` window every ``hop_s``) the difference function
    d(tau) = sum_j (x_j - x_{j+tau})^2 is computed with FFT correlations, normalised by its
    cumulative mean (CMNDF), and the first dip below ``threshold`` (else the global minimum) gives
    the period, refined by parabolic interpolation. A frame is voiced when that CMNDF value is
    below ``threshold`` and its energy is within ``silence_db`` of the loudest frame."""
    x = _f64(x)
    key = (_digest(x), sr, fmin, fmax, hop_s, win_s, threshold, silence_db)
    hit = _F0_CACHE.get(key)
    if hit is not None:
        return hit[0].copy(), hit[1].copy()
    times, f0 = _f0_track(x, sr, fmin, fmax, hop_s, win_s, threshold, silence_db)
    _F0_CACHE.put(key, (times.copy(), f0.copy()))
    return times, f0


def _f0_track(x: np.ndarray, sr: int, fmin: float, fmax: float, hop_s: float, win_s: float, threshold: float,
              silence_db: float) -> Tuple[np.ndarray, np.ndarray]:
    W = int(round(win_s * sr))
    hop = max(1, int(round(hop_s * sr)))
    tmin = max(2, int(sr / fmax))
    tmax = int(np.ceil(sr / fmin))
    F = frames(x, W + tmax + 1, hop)
    if len(F) == 0:
        return np.zeros(0), np.zeros(0)
    nfft = 1 << int(np.ceil(np.log2(2 * (W + tmax + 1))))
    head = F[:, :W]
    # r_t(tau) = sum_{j<W} x_j x_{j+tau}
    Xa = np.fft.rfft(head, nfft)
    Xb = np.fft.rfft(F, nfft)
    r = np.fft.irfft(np.conj(Xa) * Xb, nfft)[:, :tmax + 1]
    e0 = np.sum(head ** 2, axis=1)
    sq = F ** 2
    cs = np.concatenate([np.zeros((len(F), 1)), np.cumsum(sq, axis=1)], axis=1)
    lag = np.arange(tmax + 1)
    etau = cs[:, lag + W] - cs[:, lag]                    # energy of x[tau : tau+W]
    d = e0[:, None] + etau - 2.0 * r
    d[:, 0] = 0.0
    cm = np.cumsum(d[:, 1:], axis=1) / np.arange(1, tmax + 1)[None, :]
    cmndf = np.ones_like(d)
    with np.errstate(divide='ignore', invalid='ignore'):
        cmndf[:, 1:] = np.where(cm > 0, d[:, 1:] / cm, 1.0)
    f0 = np.zeros(len(F))
    energy_db = 10 * np.log10(e0 / max(W, 1) + 1e-9)
    loud = energy_db > energy_db.max() + silence_db
    below = cmndf[:, tmin:tmax] < threshold
    rows = np.nonzero(loud & below.any(axis=1))[0]
    if len(rows):
        # first dip below the threshold, then down to the bottom of that dip (all frames at once)
        t = tmin + np.argmax(below[rows], axis=1)
        for _ in range(tmax):
            nxt = np.minimum(t + 1, tmax)
            mv = (t + 1 < tmax) & (cmndf[rows, nxt] < cmndf[rows, t])
            if not mv.any():
                break
            t = t + mv
        ok = cmndf[rows, t] < threshold
        rows, t = rows[ok], t[ok]
        a, b, cc = cmndf[rows, t - 1], cmndf[rows, t], cmndf[rows, np.minimum(t + 1, tmax)]
        den = a - 2 * b + cc
        dt = np.where((den > 0) & (t < tmax), 0.5 * (a - cc) / np.where(den > 0, den, 1.0), 0.0)
        f0[rows] = sr / (t + np.clip(dt, -1, 1))
    times = (np.arange(len(F)) * hop + W / 2) / sr
    return times, f0


def f0_stats(x: np.ndarray, sr: int, **kw) -> Dict[str, float]:
    """F0 summary: median, mean, p5, p95 (Hz), sd in semitones, voiced fraction of loud frames."""
    _, f0 = f0_track(x, sr, **kw)
    v = f0[f0 > 0]
    if len(v) == 0:
        return {'median': 0.0, 'mean': 0.0, 'p5': 0.0, 'p95': 0.0, 'sd_semitones': 0.0, 'voiced_frac': 0.0, 'n': 0}
    st = 12 * np.log2(v / np.median(v))
    return {'median': float(np.median(v)), 'mean': float(np.mean(v)), 'p5': float(np.percentile(v, 5)),
            'p95': float(np.percentile(v, 95)), 'sd_semitones': float(np.std(st)),
            'voiced_frac': float(len(v) / max(1, np.count_nonzero(f0 >= 0))), 'n': int(len(v))}


# =============================================================================================
# LPC, formants, envelopes
# =============================================================================================
def lpc(x: np.ndarray, order: int) -> Tuple[np.ndarray, float]:
    """Autocorrelation LPC with a Hamming window: (A(z) = [1, a1..ap], prediction error power)."""
    x = _f64(x)
    w = x * np.hamming(len(x))
    r = np.correlate(w, w, 'full')[len(w) - 1:len(w) + order]
    a = np.zeros(order + 1)
    a[0] = 1.0
    if len(r) < order + 1 or r[0] <= 0:
        return a, 0.0
    r = r.copy()
    r[0] *= 1.0 + 1e-6
    err = r[0]
    for i in range(1, order + 1):
        k = -(r[i] + np.dot(a[1:i], r[i - 1:0:-1])) / err
        a[1:i] = a[1:i] + k * a[i - 1:0:-1]
        a[i] = k
        err *= (1 - k * k)
        if err <= 0:
            break
    return a, float(err / len(x))


def _voiced_frames(x: np.ndarray, sr: int, win_s: float, hop_s: float, silence_db: float = -35.0,
                   need_voicing: bool = True) -> np.ndarray:
    """Frames (win_s every hop_s) that are loud and (optionally) voiced by :func:`f0_track`."""
    W, hop = int(win_s * sr), int(hop_s * sr)
    F = frames(x, W, hop)
    if len(F) == 0:
        return F
    en = 10 * np.log10(np.mean(F ** 2, axis=1) + 1e-9)
    keep = en > en.max() + silence_db
    if need_voicing:
        t, f0 = f0_track(x, sr, hop_s=hop_s)
        centres = (np.arange(len(F)) * hop + W / 2) / sr
        vi = np.interp(centres, t, (f0 > 0).astype(float)) > 0.5 if len(t) else np.zeros(len(F), bool)
        keep &= vi
    return F[keep]


def lpc_envelope_db(x: np.ndarray, sr: int, order: int = 20, nfft: int = 1024) -> np.ndarray:
    """Average log LPC envelope (dB, nfft//2+1 bins) over the voiced frames of ``x``."""
    F = _voiced_frames(x, sr, 0.025, 0.01)
    if len(F) == 0:
        return np.zeros(nfft // 2 + 1)
    a, g = lpc_batch(F, order)
    H = np.abs(np.fft.rfft(a, nfft, axis=1)) ** 2
    return np.mean(10 * np.log10(g[:, None] / np.maximum(H, 1e-12) + 1e-12), axis=0)


def formants(x: np.ndarray, sr: int, order: Optional[int] = None, n: int = 4, fmin: float = 150.0,
             fmax: Optional[float] = None, max_bw: float = 700.0) -> Dict[str, List[float]]:
    """Median formant frequencies and bandwidths (Hz) from LPC roots of the voiced frames.

    Per 25 ms voiced frame: pre-emphasis 0.97, order ``2 + sr/1000`` LPC, roots with positive
    angle, frequency in (fmin, fmax) and bandwidth -ln|z| sr/pi below ``max_bw`` sorted by
    frequency; the first ``n`` give F1..Fn. Returns {'freq': [F1..], 'bw': [B1..], 'frames': k}."""
    order = order or int(2 + sr / 1000)
    fmax = fmax or min(5500.0, sr / 2 - 200)
    F = _voiced_frames(x, sr, 0.025, 0.01)
    rows_f, rows_b = [], []
    Y = np.concatenate([F[:, :1], F[:, 1:] - 0.97 * F[:, :-1]], axis=1) if len(F) else F
    AA = lpc_batch(Y, order)[0] if len(F) else np.zeros((0, order + 1))
    for a in AA:
        z = np.roots(a)
        z = z[np.imag(z) > 0]
        fr = np.angle(z) * sr / (2 * np.pi)
        bw = -np.log(np.abs(z) + 1e-12) * sr / np.pi
        ok = (fr > fmin) & (fr < fmax) & (bw < max_bw)
        idx = np.argsort(fr[ok])
        fr, bw = fr[ok][idx], bw[ok][idx]
        if len(fr) >= n:
            rows_f.append(fr[:n])
            rows_b.append(bw[:n])
    if not rows_f:
        return {'freq': [0.0] * n, 'bw': [0.0] * n, 'frames': 0}
    return {'freq': [float(v) for v in np.median(rows_f, axis=0)],
            'bw': [float(v) for v in np.median(rows_b, axis=0)], 'frames': len(rows_f)}


def envelope_warp_factor(ref: np.ndarray, test: np.ndarray, sr: int, lo: float = 0.6, hi: float = 1.7,
                         fband: Tuple[float, float] = (250.0, 4500.0), steps: int = 221,
                         order: int = 20) -> float:
    """Frequency scale alpha such that env_test(alpha f) best matches env_ref(f) (VTLN-style).

    Both average LPC envelopes (:func:`lpc_envelope_db`) are mean-removed over ``fband`` of the
    reference axis and compared after warping the test envelope by alpha (log-spaced grid of
    ``steps`` values in [lo, hi]); the alpha with the smallest squared difference is refined
    parabolically. alpha > 1 means the formants of ``test`` are higher than those of ``ref``.
    The default band suits two versions of one voice (designed shifts are recovered within 1-2 %).
    Across speakers the cost has several minima: with 250-4500 Hz the Sam -> Mary comparison has
    its deepest one at 0.73 (F3 of one aligned with F2 of the other), with ``fband`` =
    (300, 3500) at 1.22-1.24 (stock reference renders); voiceforge.ms.encoder.adapt_voice uses
    the latter."""
    nfft = 2048
    er = lpc_envelope_db(ref, sr, order, nfft)
    et = lpc_envelope_db(test, sr, order, nfft)
    if not np.any(er) or not np.any(et):
        # no voiced frame in one of the signals (silence, noise): nothing to compare, and a flat
        # cost would otherwise return the search bound ``lo``
        log.debug('envelope_warp_factor: no voiced frames, returning 1.0')
        return 1.0
    fr = np.arange(nfft // 2 + 1) * sr / nfft
    band = (fr >= fband[0]) & (fr <= fband[1])
    alphas = np.exp(np.linspace(np.log(lo), np.log(hi), steps))
    ref_b = er[band] - er[band].mean()
    cost = np.empty(steps)
    for i, al in enumerate(alphas):
        w = np.interp(fr[band] * al, fr, et)
        w = w - w.mean()
        cost[i] = np.mean((w - ref_b) ** 2)
    if not np.all(np.isfinite(cost)) or cost.max() - cost.min() <= 1e-9 * max(1.0, float(cost.max())):
        return 1.0                                        # flat cost: no information about the warp
    i = int(np.argmin(cost))
    if 0 < i < steps - 1:
        a, b, c = cost[i - 1], cost[i], cost[i + 1]
        den = a - 2 * b + c
        d = 0.5 * (a - c) / den if den > 0 else 0.0
        la = np.log(alphas[i]) + d * (np.log(alphas[1]) - np.log(alphas[0]))
        return float(np.exp(la))
    return float(alphas[i])


# =============================================================================================
# spectra and levels
# =============================================================================================
def ltas(x: np.ndarray, sr: int, nfft: int = 1024, voiced_only: bool = True) -> Tuple[np.ndarray, np.ndarray]:
    """Long-term average power spectrum (dB re int16 full scale) over loud (voiced) frames.

    Returns (freqs_hz, power_db)."""
    W = nfft
    F = _voiced_frames(x, sr, W / sr, W / (2 * sr), need_voicing=voiced_only)
    fr = np.arange(nfft // 2 + 1) * sr / nfft
    if len(F) == 0:
        return fr, np.full(len(fr), -200.0)
    w = np.hanning(W)
    P = np.mean(np.abs(np.fft.rfft(F * w, nfft)) ** 2, axis=0) / np.sum(w ** 2)
    return fr, 10 * np.log10(P / FULL_SCALE ** 2 + 1e-20)


def spectral_tilt(x: np.ndarray, sr: int, fmin: float = 300.0, fmax: float = 8000.0,
                  voiced_only: bool = True) -> float:
    """Regression slope (dB per octave) of the LTAS between ``fmin`` and ``fmax``, averaged in
    1/3-octave bands first so that dense high-frequency bins do not dominate."""
    fr, P = ltas(x, sr, voiced_only=voiced_only)
    edges = fmin * 2.0 ** (np.arange(0, np.log2(fmax / fmin) + 1e-9, 1 / 3))
    cs, ls = [], []
    p_lin = 10 ** (P / 10)
    for a, b in zip(edges[:-1], edges[1:]):
        m = (fr >= a) & (fr < b)
        if m.any():
            cs.append(np.log2(np.sqrt(a * b)))
            ls.append(10 * np.log10(np.mean(p_lin[m]) + 1e-30))
    if len(cs) < 2:
        return 0.0
    return float(np.polyfit(cs, ls, 1)[0])


def spectral_centroid(x: np.ndarray, sr: int, fmax: Optional[float] = None, voiced_only: bool = True) -> float:
    """Power-weighted mean frequency (Hz) of the LTAS up to ``fmax``."""
    fr, P = ltas(x, sr, voiced_only=voiced_only)
    p = 10 ** (P / 10)
    m = fr <= (fmax or sr / 2)
    return float(np.sum(fr[m] * p[m]) / max(np.sum(p[m]), 1e-30))


def band_level_db(x: np.ndarray, sr: int, lo: float, hi: float, voiced_only: bool = False) -> float:
    """Level of the band [lo, hi) Hz relative to the whole spectrum (dB, from the LTAS)."""
    fr, P = ltas(x, sr, voiced_only=voiced_only)
    p = 10 ** (P / 10)
    m = (fr >= lo) & (fr < hi)
    return float(10 * np.log10(max(np.sum(p[m]), 1e-30) / max(np.sum(p), 1e-30)))


def frame_energy_db(x: np.ndarray, sr: int, win_s: float = 0.02) -> np.ndarray:
    """Energy (dB, int16 scale, +1e-9 floor) of consecutive ``win_s`` frames."""
    W = max(1, int(win_s * sr))
    F = frames(x, W, W)
    return 10 * np.log10(np.mean(F ** 2, axis=1) + 1e-9)


def noise_floor_db(x: np.ndarray, sr: int, percentile: float = 10.0, win_s: float = 0.02) -> float:
    """Background level relative to the loudest frame (dB, <= 0): the ``percentile`` of the
    ``win_s`` frame energies. About -90 dB or lower for digital silence, -30..-50 dB for a room
    recording (fan, hiss), close to 0 for a recording that is all noise."""
    en = frame_energy_db(x, sr, win_s)
    return float(np.percentile(en, percentile) - en.max())


def speech_threshold_db(x: np.ndarray, sr: int, threshold_db: float = -40.0, floor_margin_db: float = 10.0,
                        max_db: float = -20.0, win_s: float = 0.02) -> float:
    """Peak-relative activity threshold (dB) of a recording: ``threshold_db``, raised to
    ``floor_margin_db`` above the background (:func:`noise_floor_db`) when that is louder, but
    never above ``max_db``. Clean signals keep ``threshold_db``; with room noise 30 dB below the
    speech the threshold moves up so that the noise is not counted as speech."""
    return float(min(max(threshold_db, noise_floor_db(x, sr, win_s=win_s) + floor_margin_db), max_db))


def active_mask(x: np.ndarray, sr: int, threshold_db: float = -35.0, win_s: float = 0.02,
                floor_margin_db: Optional[float] = None) -> np.ndarray:
    """Boolean per 20 ms frame: energy within ``threshold_db`` of the loudest frame. With
    ``floor_margin_db`` the threshold is raised to that margin above the background noise
    (:func:`speech_threshold_db`), so a noisy room does not count as active."""
    en = frame_energy_db(x, sr, win_s)
    thr = threshold_db if floor_margin_db is None else speech_threshold_db(x, sr, threshold_db, floor_margin_db,
                                                                         win_s=win_s)
    return en > en.max() + thr


def active_level_db(x: np.ndarray, sr: int, threshold_db: float = -35.0) -> float:
    """RMS level (dB re int16 full scale) of the active 20 ms frames."""
    W = max(1, int(0.02 * sr))
    F = frames(x, W, W)
    m = active_mask(x, sr, threshold_db)
    if not m.any():
        return -200.0
    return float(10 * np.log10(np.mean(F[m] ** 2) / FULL_SCALE ** 2 + 1e-20))


def active_duration(x: np.ndarray, sr: int, threshold_db: float = -40.0,
                    floor_margin_db: Optional[float] = 10.0) -> float:
    """Seconds of active 20 ms frames (pauses and silence excluded): frames within
    ``threshold_db`` of the loudest one and, unless ``floor_margin_db`` is None, at least that much
    above the background noise (a noisy room would otherwise count as speech). To compare two
    signals with one rule, pass the larger of their :func:`speech_threshold_db` as
    ``threshold_db`` with ``floor_margin_db=None``."""
    return float(np.count_nonzero(active_mask(x, sr, threshold_db, floor_margin_db=floor_margin_db)) * 0.02)


# =============================================================================================
# voice quality
# =============================================================================================
def _bandpass(x: np.ndarray, sr: int, lo: float, hi: Optional[float] = None) -> np.ndarray:
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1.0 / sr)
    X[(f < lo) | (f > (hi if hi else sr))] = 0
    return np.fft.irfft(X, len(x))


def hnr_db(x: np.ndarray, sr: int, band: Optional[Tuple[float, float]] = None, win_s: float = 0.04,
           hop_s: float = 0.01) -> float:
    """Median harmonics-to-noise ratio (dB) of the voiced frames.

    For each frame the normalised autocorrelation r at the pitch lag of the YIN track (of the
    full-band signal; searched +-10% around it) gives HNR = 10 log10(r / (1 - r)). With ``band``
    = (lo, hi) Hz the signal is band-passed first, which isolates the aperiodicity that
    breathiness adds (e.g. (1500, 4500))."""
    x = _f64(x)
    t, f0 = f0_track(x, sr, hop_s=hop_s)
    y = _bandpass(x, sr, band[0], band[1]) if band else x
    W = int(win_s * sr)
    vals = []
    for ti, fi in zip(t, f0):
        if fi <= 0:
            continue
        T = sr / fi
        c = int(ti * sr)
        a0 = c - W // 2
        tmax = int(T * 1.1) + 1
        if a0 < 0 or a0 + W + tmax > len(y):
            continue
        seg = y[a0:a0 + W]
        best = -1.0
        for lag in range(max(2, int(T * 0.9)), tmax + 1):
            s2 = y[a0 + lag:a0 + lag + W]
            den = np.sqrt(np.dot(seg, seg) * np.dot(s2, s2))
            if den > 0:
                best = max(best, float(np.dot(seg, s2) / den))
        if best > 0:
            best = min(best, 0.9999)
            vals.append(10 * np.log10(best / (1 - best)))
    return float(np.median(vals)) if vals else 0.0


def period_perturbation(x: np.ndarray, sr: int) -> Dict[str, float]:
    """Local jitter (mean |T_{i+1}-T_i| / mean T) and shimmer (mean |20 log10(A_{i+1}/A_i)| dB)
    from the largest waveform peak of each period, tracked with the YIN F0 inside voiced runs."""
    x = _f64(x)
    t, f0 = f0_track(x, sr)
    hop = t[1] - t[0] if len(t) > 1 else 0.005
    marks: List[List[int]] = []
    run: List[int] = []
    pos = None
    n = len(x)
    while True:
        if pos is None:
            vi = np.nonzero(f0 > 0)[0]
            if not len(vi):
                break
            start_t = t[vi[0]]
            pos = int(start_t * sr)
        k = int(round((pos / sr - (t[0] if len(t) else 0)) / hop))
        if k >= len(f0):
            break
        if k < 0 or f0[k] <= 0:
            if len(run) > 3:
                marks.append(run)
            run = []
            nxt = np.nonzero(f0[max(k, 0):] > 0)[0]
            if not len(nxt):
                break
            pos = int(t[max(k, 0) + nxt[0]] * sr)
            continue
        T = sr / f0[k]
        lo = int(pos + 0.7 * T) if run else pos
        hi = int(pos + 1.3 * T) if run else int(pos + T)
        if hi >= n:
            break
        p = lo + int(np.argmax(np.abs(x[lo:hi])))
        run.append(p)
        pos = p
    if len(run) > 3:
        marks.append(run)
    js, ss = [], []
    for r in marks:
        r = np.array(r)
        T = np.diff(r)
        if len(T) < 3:
            continue
        A = np.abs(x[r])
        js.append(np.mean(np.abs(np.diff(T))) / np.mean(T))
        with np.errstate(divide='ignore'):
            ss.append(np.mean(np.abs(20 * np.log10((A[1:] + 1e-9) / (A[:-1] + 1e-9)))))
    return {'jitter': float(np.mean(js)) if js else 0.0, 'shimmer_db': float(np.mean(ss)) if ss else 0.0,
            'runs': len(js)}


# =============================================================================================
# fidelity
# =============================================================================================
def snr_db(ref: np.ndarray, test: np.ndarray) -> float:
    """Waveform SNR (dB) of ``test`` against ``ref`` over their common length."""
    r, t = _f64(ref), _f64(test)
    n = min(len(r), len(t))
    num, den = np.sum(r[:n] ** 2), np.sum((r[:n] - t[:n]) ** 2)
    return float(10 * np.log10(num / den)) if den > 0 else 120.0


def seg_snr(ref: np.ndarray, test: np.ndarray, seg: int = 256, lo: float = -10.0, hi: float = 35.0,
            floor_db: float = -40.0, mask: Optional[np.ndarray] = None) -> float:
    """Segmental SNR (dB): mean over ``seg``-sample segments of 10 log10(sum ref^2 / sum err^2),
    each clamped to [lo, hi]; segments quieter than ``floor_db`` below the loudest one (or where the
    per-sample ``mask`` is mostly False) are skipped."""
    r, t = _f64(ref), _f64(test)
    n = min(len(r), len(t))
    R, E = frames(r[:n], seg, seg, pad=False), frames(r[:n] - t[:n], seg, seg, pad=False)
    if len(R) == 0:
        return snr_db(r, t)
    er = np.sum(R ** 2, axis=1)
    ee = np.sum(E ** 2, axis=1)
    keep = 10 * np.log10(er + 1e-9) > 10 * np.log10(er.max() + 1e-9) + floor_db
    if mask is not None:
        M = frames(np.asarray(mask[:n], np.float64), seg, seg, pad=False)
        keep &= M.mean(axis=1) > 0.5
    if not keep.any():
        return snr_db(r, t)
    v = 10 * np.log10((er[keep] + 1e-9) / (ee[keep] + 1e-9))
    return float(np.mean(np.clip(v, lo, hi)))


def log_spectral_distance(ref: np.ndarray, test: np.ndarray, nfft: int = 512, hop: int = 128) -> float:
    """RMS difference of the frame log power spectra (dB), averaged over loud frames."""
    r, t = _f64(ref), _f64(test)
    n = min(len(r), len(t))
    w = np.hanning(nfft)
    A = np.abs(np.fft.rfft(frames(r[:n], nfft, hop) * w)) ** 2
    B = np.abs(np.fft.rfft(frames(t[:n], nfft, hop) * w)) ** 2
    ea = 10 * np.log10(A.sum(1) + 1e-9)
    keep = ea > ea.max() - 40
    d = 10 * np.log10(A[keep] + 1e-3) - 10 * np.log10(B[keep] + 1e-3)
    return float(np.mean(np.sqrt(np.mean(d ** 2, axis=1)))) if keep.any() else 0.0


# =============================================================================================
# batched LPC
# =============================================================================================
def lpc_batch(F: np.ndarray, order: int, window: bool = True) -> Tuple[np.ndarray, np.ndarray]:
    """:func:`lpc` of every row of ``F`` at once: (A (rows, order+1), prediction error power per
    row). The autocorrelations come from one batched FFT (exact for lags 0..order) and the
    Levinson-Durbin recursion runs vectorised over the rows; a row whose recursion would go
    non-positive keeps the coefficients reached before that order, as :func:`lpc` does."""
    F = np.atleast_2d(np.asarray(F, np.float64))
    n, W = F.shape
    A = np.zeros((n, order + 1))
    A[:, 0] = 1.0
    if n == 0 or W == 0:
        return A, np.zeros(n)
    w = F * np.hamming(W)[None, :] if window else F
    nfft = 1 << int(np.ceil(np.log2(W + order + 1)))
    X = np.fft.rfft(w, nfft, axis=1)
    r = np.fft.irfft(X.real ** 2 + X.imag ** 2, nfft, axis=1)[:, :order + 1]
    if W < order + 1:                         # as lpc(): too short to fit
        return A, np.zeros(n)
    ok = r[:, 0] > 0
    r[:, 0] *= 1.0 + 1e-6
    err = r[:, 0].copy()
    alive = ok.copy()
    for i in range(1, order + 1):
        acc = r[:, i] + np.einsum('nk,nk->n', A[:, 1:i], r[:, i - 1:0:-1]) if i > 1 else r[:, i].copy()
        k = np.where(alive, -acc / np.where(err > 0, err, 1.0), 0.0)
        new = A[:, 1:i] + k[:, None] * A[:, i - 1:0:-1]
        A[:, 1:i] = np.where(alive[:, None], new, A[:, 1:i])
        A[:, i] = np.where(alive, k, A[:, i])
        e2 = err * (1 - k * k)
        err = np.where(alive, e2, err)        # lpc() stops after the order whose error is <= 0
        alive &= e2 > 0
    A[~ok] = 0.0
    A[~ok, 0] = 1.0
    return A, np.where(ok, err / W, 0.0)


# =============================================================================================
# alignment features
# =============================================================================================
def cepstra(x: np.ndarray, sr: int, n: int = 16, win_s: float = 0.025, hop_s: float = 0.01,
            order: int = 20) -> np.ndarray:
    """LPC cepstra c1..cn per frame (pre-emphasised, Hamming, ``win_s`` every ``hop_s``); the
    frame log energy is appended as the last column. Shape (frames, n + 1). Vectorised over
    frames (:func:`lpc_batch`); equal to the frame-by-frame recursion within rounding."""
    x = _f64(x)
    y = np.append(x[0], x[1:] - 0.97 * x[:-1]) if len(x) else x
    F = frames(y, int(win_s * sr), int(hop_s * sr))
    out = np.zeros((len(F), n + 1))
    if len(F) == 0:
        return out
    a, g = lpc_batch(F, order)
    c = np.zeros((len(F), n + 1))
    for m in range(1, n + 1):
        acc = -a[:, m] if m <= order else np.zeros(len(F))
        for k in range(1, m):
            if m - k <= order:
                acc = acc - (k / m) * c[:, k] * a[:, m - k]
        c[:, m] = acc
    out[:, :n] = c[:, 1:]
    out[:, n] = 0.5 * np.log(g * F.shape[1] + 1e-3)
    return out


def mel_filterbank(sr: int, nfft: int, n_mels: int = 26, fmin: float = 80.0,
                   fmax: Optional[float] = None) -> np.ndarray:
    """Triangular mel filters (n_mels, nfft//2+1), HTK mel scale, unit peak."""
    fmax = min(fmax or sr / 2.0, sr / 2.0)

    def mel(f):
        return 2595.0 * np.log10(1.0 + np.asarray(f) / 700.0)

    def hz(m):
        return 700.0 * (10 ** (np.asarray(m) / 2595.0) - 1.0)
    edges = hz(np.linspace(mel(fmin), mel(fmax), n_mels + 2))
    fr = np.arange(nfft // 2 + 1) * sr / nfft
    fb = np.zeros((n_mels, len(fr)))
    for i in range(n_mels):
        lo, c, hi = edges[i], edges[i + 1], edges[i + 2]
        up = (fr - lo) / max(c - lo, 1e-9)
        dn = (hi - fr) / max(hi - c, 1e-9)
        fb[i] = np.clip(np.minimum(up, dn), 0.0, None)
    return fb


def mfcc(x: np.ndarray, sr: int, n: int = 13, win_s: float = 0.025, hop_s: float = 0.005, n_mels: int = 26,
         fmin: float = 80.0, fmax: Optional[float] = None, deltas: bool = True, cmvn: bool = True,
         floor_db: float = -60.0) -> np.ndarray:
    """Mel-frequency cepstra for alignment: (frames, n [+ n deltas]).

    Pre-emphasis 0.97, Hamming ``win_s`` every ``hop_s``, power spectrum, ``n_mels`` mel bands
    between ``fmin`` and ``fmax`` (default sr/2; pass a recording's band edge to compare a
    band-limited recording with a full-band render), log with a floor ``floor_db`` below the
    loudest band value (so silence and faint noise read alike), DCT-II c0..c(n-1); c0 is scaled
    by 1/4 (energy matters, but less than spectral shape). ``deltas``: regression slopes over +-2
    frames appended; ``cmvn``: every column mean- and variance-normalised over the utterance
    (removes the average spectrum of the speaker and the microphone)."""
    x = _f64(x)
    W, hop = int(round(win_s * sr)), max(1, int(round(hop_s * sr)))
    y = np.append(x[0], x[1:] - 0.97 * x[:-1]) if len(x) else x
    F = frames(y, W, hop)
    nfft = 1 << int(np.ceil(np.log2(max(W, 2))))
    P = np.abs(np.fft.rfft(F * np.hamming(W)[None, :], nfft, axis=1)) ** 2
    E = P @ mel_filterbank(sr, nfft, n_mels, fmin, fmax).T
    top = float(E.max()) if E.size else 0.0
    L = 10 * np.log10(np.maximum(E, max(top, 1e-12) * 10 ** (floor_db / 10)) + 1e-30)
    k = np.arange(n_mels)
    D = np.cos(np.pi * np.outer(np.arange(n), 2 * k + 1) / (2 * n_mels)) * np.sqrt(2.0 / n_mels)
    D[0] /= np.sqrt(2.0)
    C = L @ D.T
    C[:, 0] *= 0.25
    if deltas and len(C):
        pad = np.concatenate([C[:1], C[:1], C, C[-1:], C[-1:]])
        d = (2 * (pad[4:] - pad[:-4]) + (pad[3:-1] - pad[1:-3])) / 10.0
        C = np.concatenate([C, d], axis=1)
    if cmvn and len(C) > 1:
        C = (C - C.mean(0)) / np.maximum(C.std(0), 1e-6)
    return C


def dtw(A: np.ndarray, B: np.ndarray, band: Optional[int] = None, penalty: float = 0.0
        ) -> Tuple[np.ndarray, float]:
    """Dynamic time warping of feature rows A (n, d) and B (m, d) with Euclidean local cost and
    steps (1,0), (0,1), (1,1). ``band`` limits |i*m/n - j| (Sakoe-Chiba). ``penalty`` is added to
    every horizontal or vertical step (0 = the classic recursion; a small positive value keeps
    the path near the diagonal through stretches where both signals are steady). Returns (path
    (k, 2) of index pairs, mean local cost along the path).

    Each row is computed with numpy: the vertical/diagonal candidates directly and the
    horizontal run as a prefix minimum, cur[j] = P[j] + min_{k<=j}(base[k] - P[k]) with P the
    running sum of the row's costs; only the step directions (n x m bytes) and two cost rows are
    kept (about 100 x faster than the former per-cell loop, same path up to ties)."""
    A, B = np.asarray(A, np.float64), np.asarray(B, np.float64)
    n, m = len(A), len(B)
    if n == 0 or m == 0:
        return np.zeros((0, 2), np.int64), 0.0
    bb = (B ** 2).sum(1)
    pen = float(penalty)
    prev = np.full(m + 1, np.inf)
    prev[0] = 0.0
    step = np.zeros((n, m), np.uint8)            # 0 diagonal, 1 vertical (i-1, j), 2 horizontal (i, j-1)
    for i in range(n):
        row = np.sqrt(np.maximum(bb + float(A[i] @ A[i]) - 2.0 * (B @ A[i]), 0.0))
        lo, hi = 0, m
        if band is not None:
            c = i * (m / n)
            lo = max(0, int(np.ceil(c - band)))
            hi = min(m, int(np.floor(c + band)) + 1)
        cur = np.full(m + 1, np.inf)
        if hi > lo:
            d_diag = prev[lo:hi]                 # D[i-1, j-1] for j = lo+1 .. hi (1-based columns)
            d_vert = prev[lo + 1:hi + 1] + pen   # D[i-1, j]
            r = row[lo:hi]
            base = r + np.minimum(d_diag, d_vert)
            dirs = np.where(d_vert < d_diag, 1, 0).astype(np.uint8)
            P = np.cumsum(r + pen)
            with np.errstate(invalid='ignore'):
                best = P + np.minimum.accumulate(base - P)
            val = np.minimum(best, base)
            # the step is horizontal only where the left neighbour really is cheaper ((x - P) + P
            # is not always x in floating point, so best < base alone would flag false runs)
            left = np.concatenate([[cur[lo]], val[:-1]]) + r + pen
            horiz = left < base
            cur[lo + 1:hi + 1] = np.where(horiz, left, base)
            dirs[horiz] = 2
            step[i, lo:hi] = dirs
        prev = cur
    i, j = n - 1, m - 1
    path = [(i, j)]
    while i > 0 or j > 0:
        s = int(step[i, j])
        if i == 0:
            s = 2
        elif j == 0:
            s = 1
        if s == 0:
            i, j = i - 1, j - 1
        elif s == 1:
            i -= 1
        else:
            j -= 1
        path.append((i, j))
    path_a = np.array(path[::-1], np.int64)
    cost = np.sqrt(np.maximum(((A[path_a[:, 0]] - B[path_a[:, 1]]) ** 2).sum(1), 0.0))
    return path_a, float(np.mean(cost))


# =============================================================================================
# epochs: zero-frequency filtering
# =============================================================================================
def _moving_mean(y: np.ndarray, W: int) -> np.ndarray:
    """Centred moving average over W (odd) samples; at the edges over the samples available."""
    k = W // 2
    n = len(y)
    c = np.concatenate([[0.0], np.cumsum(y)])
    idx = np.arange(n)
    lo = np.clip(idx - k, 0, n)
    hi = np.clip(idx + k + 1, 0, n)
    return (c[hi] - c[lo]) / np.maximum(hi - lo, 1)


def typical_period_s(x: np.ndarray, sr: int, fmin: float = 60.0, fmax: float = 400.0,
                     default: float = 1 / 120.0) -> float:
    """Median YIN period (s) of the voiced frames of ``x``, or ``default`` when nothing is voiced."""
    _, f0 = f0_track(x, sr, fmin=fmin, fmax=fmax, threshold=0.2)
    v = f0[f0 > 0]
    return float(1.0 / np.median(v)) if len(v) >= 3 else float(default)


def zff_signal(x: np.ndarray, sr: int, period_s: Optional[float] = None, passes: int = 3) -> np.ndarray:
    """Zero-frequency filtered signal (Murty and Yegnanarayana, "Epoch extraction from speech
    signals", IEEE TASLP 16(8), 2008).

    The differenced signal passes through two zero-frequency resonators (each a double
    integration, i.e. two poles at z = 1), and after each one the slowly varying trend is
    removed by subtracting a centred moving average over about 1.5 typical pitch periods,
    ``passes`` times. Removing the trend after each resonator instead of only at the end is the
    usual numerically safe variant: the growth of four cascaded integrations would swamp
    float64 on a long recording. The positive-going zero crossings of the result are the
    glottal closure instants of normal-polarity speech (:func:`zff_epochs`). ``period_s``
    defaults to :func:`typical_period_s`."""
    x = _f64(x)
    if len(x) < 4:
        return np.zeros(len(x))
    T = float(period_s) if period_s else typical_period_s(x, sr)
    T = float(np.clip(T, 1 / 500.0, 1 / 50.0))
    W = 2 * int(round(0.75 * T * sr)) + 1
    y = np.diff(x - x.mean(), prepend=x[0] - x.mean())
    for _ in range(2):
        y = np.cumsum(np.cumsum(y))
        for _ in range(passes):
            y = y - _moving_mean(y, W)
    return y


def _residual(x: np.ndarray, sr: int, order: int = 18, win_s: float = 0.025, hop_s: float = 0.01) -> np.ndarray:
    """LPC residual of ``x`` (frame-wise inverse filtering, frames of ``hop_s`` with the A(z) of a
    ``win_s`` window centred on them)."""
    hop, W = max(1, int(hop_s * sr)), int(win_s * sr)
    n = len(x)
    starts = np.arange(0, n, hop)
    F = np.zeros((len(starts), W))
    for i, s0 in enumerate(starts):
        a0 = s0 + hop // 2 - W // 2
        lo, hi = max(a0, 0), min(a0 + W, n)
        if hi > lo:
            F[i, lo - a0:hi - a0] = x[lo:hi]
    A_, _ = lpc_batch(F, order)
    xp = np.concatenate([np.zeros(order), x])
    e = np.zeros(n)
    for i, s0 in enumerate(starts):
        nn = np.arange(s0, min(s0 + hop, n))
        e[nn] = xp[nn[:, None] + order - np.arange(order + 1)[None, :]] @ A_[i]
    return e


def zff_epochs(x: np.ndarray, sr: int, period_s: Optional[float] = None, polarity: str = 'auto',
               min_strength: float = 0.1) -> Dict[str, np.ndarray]:
    """Epochs (glottal closure instants) by zero-frequency filtering (:func:`zff_signal`).

    Returns {'epochs': sample indices, 'strength': slope of the ZFF signal at each epoch
    relative to the 95th percentile of all slopes (0..~1.5; the "strength of excitation"),
    'polarity': +1 or -1, 'zff': the filtered signal}. ``polarity`` 'auto' takes the zero
    crossings (positive- or negative-going) at which the LPC residual is larger, which makes the
    result independent of the microphone's polarity; +1 / -1 force one. Crossings weaker than
    ``min_strength`` (silence, noise between voiced stretches) are dropped."""
    x = _f64(x)
    z = zff_signal(x, sr, period_s)
    if len(z) < 3 or not np.any(z):
        return {'epochs': np.zeros(0, np.int64), 'strength': np.zeros(0), 'polarity': 1, 'zff': z}
    up = np.nonzero((z[:-1] < 0) & (z[1:] >= 0))[0] + 1
    dn = np.nonzero((z[:-1] >= 0) & (z[1:] < 0))[0] + 1
    if polarity == 'auto':
        e = np.abs(_residual(x, sr))
        e = np.convolve(e, np.ones(5) / 5.0, 'same')
        su = float(np.mean(e[up])) if len(up) else 0.0
        sd = float(np.mean(e[dn])) if len(dn) else 0.0
        pol = 1 if su >= sd else -1
    else:
        pol = -1 if str(polarity) in ('-1', 'negative', 'neg') or polarity == -1 else 1
    ep = up if pol > 0 else dn
    if len(ep) == 0:
        return {'epochs': np.zeros(0, np.int64), 'strength': np.zeros(0), 'polarity': pol, 'zff': z}
    slope = np.abs(z[ep] - z[ep - 1])
    ref = float(np.percentile(slope, 95)) or 1.0
    st = slope / ref
    keep = st >= min_strength
    return {'epochs': ep[keep].astype(np.int64), 'strength': st[keep], 'polarity': pol, 'zff': z}


# =============================================================================================
# noise gate
# =============================================================================================
def noise_gate(x: np.ndarray, sr: int, reduction_db: float = 12.0, margin_db: float = 6.0,
               min_noise_db: float = -65.0, nfft: int = 512, quiet_fraction: float = 0.15,
               ) -> Tuple[np.ndarray, Dict[str, float]]:
    """A light spectral noise gate: returns (gated signal, info).

    The background spectrum is the mean power spectrum of the quietest ``quiet_fraction`` of
    the frames (``nfft`` sqrt-Hann frames, 50 % overlap, perfect reconstruction when nothing is
    attenuated). Each bin is attenuated by the Wiener-style gain max(floor, 1 - m N/P), with the
    over-subtraction m = ``margin_db`` and the floor ``-reduction_db``; the gains are smoothed
    over three bins and over time (fast attack, 30 ms release) so that no "musical noise" is
    left. Bins well above the background (speech) pass unchanged. When the background is more
    than ``-min_noise_db`` dB below the loudest frame, or at least 5 % of the frames are digital
    silence (below -90 dB: an engine render, a take that was gated already), the signal is
    returned unchanged (info['applied'] False). The length is preserved.
    info: noise_floor_db (background level relative to the loudest frame), applied,
    mean_attenuation_db (over all frames and bins, energy-weighted)."""
    x = _f64(x)
    n = len(x)
    info: Dict[str, float] = {'noise_floor_db': -200.0, 'applied': False, 'mean_attenuation_db': 0.0}
    if n < 2 * nfft:
        return x.copy(), info
    hop = nfft // 2
    w = np.sqrt(np.hanning(nfft + 1)[:nfft])                 # periodic sqrt-Hann: w^2 sums to 1 at 50 %
    pad = np.concatenate([np.zeros(nfft), x, np.zeros(nfft + hop)])
    nfr = (len(pad) - nfft) // hop + 1
    idx = np.arange(nfft)[None, :] + hop * np.arange(nfr)[:, None]
    X = np.fft.rfft(pad[idx] * w, axis=1)
    P = X.real ** 2 + X.imag ** 2
    en = P.sum(1)
    if not np.any(en > 0):
        return x.copy(), info
    fs = hop * np.arange(nfr)
    real = (fs >= nfft) & (fs + nfft <= nfft + n)        # frames inside the signal (digital silence counts)
    if not real.any():
        real = np.ones(nfr, bool)
    order = np.argsort(np.where(real, en, np.inf))
    k = max(3, int(quiet_fraction * real.sum()))
    Nz = P[order[:k]].mean(0)
    floor_db = float(10 * np.log10((Nz.sum() + 1e-30) / (en.max() + 1e-30)))
    info['noise_floor_db'] = floor_db
    en_db = 10 * np.log10(en[real] + 1e-30) - 10 * np.log10(en.max() + 1e-30)
    if floor_db < min_noise_db or np.percentile(en_db, 5) < -90.0:
        # no background to remove: a clean take, or digital silence between the words (an
        # engine render or a recording that was gated already) shows there is no steady noise
        return x.copy(), info
    m = 10 ** (margin_db / 10.0)
    gmin = 10 ** (-abs(reduction_db) / 20.0)
    G = np.sqrt(np.clip(1.0 - m * Nz[None, :] / np.maximum(P, 1e-30), gmin * gmin, 1.0))   # amplitude gain
    Gs = G.copy()
    Gs[:, 1:-1] = (G[:, :-2] + G[:, 1:-1] + G[:, 2:]) / 3.0
    rel = np.exp(-hop / (0.03 * sr))
    for i in range(1, len(Gs)):
        Gs[i] = np.maximum(Gs[i], rel * Gs[i - 1] + (1 - rel) * Gs[i])
    Y = np.fft.irfft(X * Gs, nfft, axis=1) * w
    out = np.zeros(len(pad))
    for i in range(nfr):
        out[i * hop:i * hop + nfft] += Y[i]
    y = out[nfft:nfft + n]
    att = float(10 * np.log10((np.sum(P * Gs ** 2) + 1e-30) / (np.sum(P) + 1e-30)))
    info.update(applied=True, mean_attenuation_db=att)
    return y, info


# =============================================================================================
# joins
# =============================================================================================
def join_distances(x: np.ndarray, sr: int, boundaries, win_s: float = 0.02, order: int = 18,
                   band: Tuple[float, float] = (100.0, 5000.0)) -> np.ndarray:
    """Spectral discontinuity at sample positions ``boundaries`` (e.g. unit joins of a render).

    For each boundary b the ``win_s`` stretches just before and just after it are compared:
    column 0 = |level difference| (dB, RMS), column 1 = RMS difference (dB) of their mean-removed
    LPC envelopes over ``band`` (the shape change, independent of the level). Rows with a silent
    side (below -60 dB of the signal's loudest 20 ms) are NaN. Natural speech has shape changes
    at phone boundaries too, so compare voices on the same text and boundaries."""
    x = _f64(x)
    W = int(win_s * sr)
    nfft = 512
    fr = np.arange(nfft // 2 + 1) * sr / nfft
    bm = (fr >= band[0]) & (fr <= band[1])
    loud = frame_energy_db(x, sr).max() if len(x) else 0.0
    out = np.full((len(boundaries), 2), np.nan)
    for r, b in enumerate(boundaries):
        b = int(b)
        if b - W < 0 or b + W > len(x):
            continue
        L, R = x[b - W:b], x[b:b + W]
        el, er = 10 * np.log10(np.mean(L * L) + 1e-9), 10 * np.log10(np.mean(R * R) + 1e-9)
        if min(el, er) < loud - 60:
            continue
        envs = []
        for seg in (L, R):
            a, g = lpc(seg, order)
            H = np.abs(np.fft.rfft(a, nfft)) ** 2
            e = 10 * np.log10(g / np.maximum(H, 1e-12) + 1e-12)[bm]
            envs.append(e - e.mean())
        out[r, 0] = abs(el - er)
        out[r, 1] = float(np.sqrt(np.mean((envs[0] - envs[1]) ** 2)))
    return out
