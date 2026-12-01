"""Voice-design edits on an L&H TTS3000 :class:`~voiceforge.lh.voicefont.VoiceFont`.

Every function edits ``vf`` IN PLACE and returns it (use ``vf.copy()`` first to keep the original); the
result is written with ``vf.save(path)`` and rendered by the original engine (``engines.lhharness``).

Segment-domain edits (re-quantised to the voice's codec, spec section 3.5):

* :func:`formant_shift` -- vocal-tract scaling of every LPC frame: reflection coefficients -> direct-form
  LPC (step-up) -> line spectral frequencies -> scaling by the factor (:func:`warp_lsf`) -> LPC ->
  reflection coefficients (step-down; stability |k| < 1 is guaranteed by strictly ordered LSFs), quantised to
  Q7 / the de-quantiser tables.  Upward shifts use an envelope-resampling refit (:func:`warp_spectral`) by
  default, see :func:`formant_shift`.  The excitation RMS index is re-chosen to keep each frame's level;
* :func:`breathiness` -- the per-frame aspiration amount ``p4`` (``v * (1 + p4/256 * p4_scale * u)``);
* :func:`gain` -- excitation RMS of every frame (RMS table steps of ~0.26 dB).

Table edits (no re-quantisation):

* :func:`set_speaker` / :func:`shift_pitch` -- the vfSetSpkr presets {rate offset, pitch offset}; pitch is
  in pitch-table index units (48 per octave), rate scales durations by ``(13 - tuneA - rate) / 8``;
* :func:`set_voice_quality` -- the 9 voice-source floats per preset (English debug build only);
* :func:`scale_pitch_table` -- the shared pitch-period table PT (index -> period in samples);
* :func:`scale_volume_table` -- vfSetVol gains.
"""
from __future__ import annotations

import bisect
import logging
import math

import numpy as np

from .. import limits
from ..errors import ValidationError
from .voicefont import SPEAKER_PITCH_RANGE, SR, VQ_FIELDS, Frame, VoiceFont

log = logging.getLogger('voiceforge.lh.transform')

_MIN_LSF_GAP = 1e-3          # rad; distance kept from 0 and pi when degenerate LSFs are repaired

#: largest |semitones| :func:`shift_pitch` accepts (two octaves); the presets are further limited to
#: :data:`~voiceforge.lh.voicefont.SPEAKER_PITCH_RANGE`
PITCH_SEMITONES_LIMIT = 24.0
#: range of :func:`gain` in dB.  The edit moves every frame along the voice's RMS table, which spans only a
#: limited range: at +12 dB already 8-40 % of the frames (depending on the voice) are pinned at its top, at
#: -24 dB 9-44 % at its bottom; beyond, the edit flattens the dynamics instead of changing the level (+100 dB
#: gave every frame the maximum).  Use the volume table (vfSetVol gains) for larger level changes.  Extreme mode
#: (:mod:`voiceforge.limits`, 'tts3000.gain_db') widens it to where nothing changes any more.
GAIN_DB_RANGE = (-24.0, 12.0)


# =====================================================================================================
#  LPC helpers, vectorised over frames (rows).  Convention of the voice's lattice (sub_63501000):
#  y(n) = x(n) - sum a_j y(n-j), A(z) = 1 + sum a_j z^-j, step-up a_m^(m) = k_m (order 1: A = 1 + k1 z^-1).
# =====================================================================================================
def refl_to_lpc(k) -> np.ndarray:
    """Reflection coefficients (floats, |k| < 1; shape (p,) or (n, p)) -> A(z) rows [1, a1..ap] (step-up)."""
    k_in = np.asarray(k, float)
    k = np.atleast_2d(k_in)
    a = np.ones((k.shape[0], 1))
    for m in range(k.shape[1]):
        ext = np.concatenate([a, np.zeros((len(a), 1))], axis=1)
        a = ext + k[:, m:m + 1] * ext[:, ::-1]
    return a[0] if k_in.ndim == 1 else a


def lpc_to_refl(a) -> tuple[np.ndarray, np.ndarray]:
    """A(z) rows [1, a1..ap] -> (reflection coefficients (n, p), ok mask); ``ok`` is False for rows that are
    not minimum phase (some |k| >= 1) -- those rows are left as NaN."""
    a = np.atleast_2d(np.asarray(a, float)).copy()
    n, p = a.shape[0], a.shape[1] - 1
    k = np.zeros((n, p))
    ok = np.ones(n, bool)
    for m in range(p, 0, -1):
        km = a[:, m].copy()
        bad = ~(np.abs(km) < 1.0)
        ok &= ~bad
        km[bad] = 0.0
        k[:, m - 1] = km
        if m > 1:
            a[:, 1:m] = (a[:, 1:m] - km[:, None] * a[:, m - 1:0:-1]) / (1.0 - km * km)[:, None]
    k[~ok] = np.nan
    return k, ok


def lpc_to_lsf(a) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Line spectral frequencies (rad, ascending) of A(z) rows, as the root angles of
    P(z) = A(z) + z^-(p+1) A(1/z) and Q(z) = A(z) - z^-(p+1) A(1/z) (even p: the trivial roots z = -1 of P and
    z = +1 of Q are excluded).  Returns (P angles (n, p/2), Q angles (n, p/2), ok mask).  Roots come from
    batched companion-matrix eigenvalues; the two sets interlace for a minimum-phase A."""
    a = np.atleast_2d(np.asarray(a, float))
    n, p = a.shape[0], a.shape[1] - 1
    ext = np.concatenate([a, np.zeros((n, 1))], axis=1)
    half = p // 2
    out, ok = [], np.ones(n, bool)
    for poly in (ext + ext[:, ::-1], ext - ext[:, ::-1]):
        comp = np.zeros((n, p + 1, p + 1))
        comp[:, 0, :] = -poly[:, 1:] / poly[:, :1]
        comp[:, np.arange(1, p + 1), np.arange(p)] = 1.0
        ang = np.angle(np.linalg.eigvals(comp))
        valid = (ang > 1e-7) & (ang < math.pi - 1e-7)
        ok &= valid.sum(axis=1) == half
        out.append(np.sort(np.where(valid, ang, np.inf), axis=1)[:, :half])
    p_ang, q_ang = out
    ok &= np.all(np.isfinite(p_ang), axis=1) & np.all(np.isfinite(q_ang), axis=1)
    return p_ang, q_ang, ok


def lsf_to_lpc(p_ang, q_ang) -> np.ndarray:
    """Inverse of :func:`lpc_to_lsf` (even order): A = (P + Q) / 2 with
    P = (1 + z^-1) prod(1 - 2 cos(w) z^-1 + z^-2) over the P angles, Q = (1 - z^-1) prod(...) over the Q angles."""
    p_ang, q_ang = np.atleast_2d(p_ang), np.atleast_2d(q_ang)
    n = p_ang.shape[0]

    def expand(first: float, angles: np.ndarray) -> np.ndarray:
        poly = np.tile([1.0, first], (n, 1))
        for j in range(angles.shape[1]):
            c = -2.0 * np.cos(angles[:, j:j + 1])
            new = np.zeros((n, poly.shape[1] + 2))
            new[:, :-2] += poly
            new[:, 1:-1] += c * poly
            new[:, 2:] += poly
            poly = new
        return poly
    return 0.5 * (expand(1.0, p_ang) + expand(-1.0, q_ang))[:, :-1]


def warp_lsf(lsf: np.ndarray, factor: float, tail: float = 0.75) -> np.ndarray:
    """Formant warp of sorted LSF rows (n, p): every LSF is multiplied by ``factor`` (formant frequencies and
    bandwidths scale together, as for a uniformly scaled vocal tract).

    For factor > 1 the top LSFs leave the band.  Squeezing them below pi would put several LSFs close together
    and create a strong artificial resonance near Nyquist; since the log spectrum of 1/A integrates to zero,
    that resonance also steals the level of the real formants.  Instead the highest LSFs are re-spread
    uniformly between the highest kept one and pi, keeping as many scaled LSFs as possible while every spacing
    in the re-spread tail is at least ``tail * pi/(p+1)`` (or the frame's own original distance of its top LSF
    to pi, if that is smaller).  The tail is then spectrally flat: the formants that were pushed out of the band
    disappear.  ``factor == 1`` is the identity; the result is strictly increasing."""
    if factor <= 0:
        raise ValidationError('formant factor must be > 0')
    lsf = np.atleast_2d(np.asarray(lsf, float))
    w = lsf * factor
    p = w.shape[1]
    if factor > 1.0:
        s_uniform = tail * math.pi / (p + 1)
        for r in range(w.shape[0]):
            s_min = min(s_uniform, math.pi - lsf[r, -1])
            if math.pi - w[r, -1] >= s_min:
                continue
            for j in range(p - 2, -2, -1):              # j = highest kept LSF (-1: none kept)
                base = w[r, j] if j >= 0 else 0.0
                m = p - 1 - j
                if base < math.pi and (math.pi - base) / (m + 1) >= s_min:
                    w[r, j + 1:] = base + (math.pi - base) * np.arange(1, m + 1) / (m + 1)
                    break
    # scaling keeps the order and the re-spread tail is uniform, so this only guards degenerate input
    if (np.diff(w, axis=1) <= 0).any() or (w <= 0).any() or (w >= math.pi).any():
        w = np.clip(w, _MIN_LSF_GAP, math.pi - _MIN_LSF_GAP)
        for i in range(1, p):
            w[:, i] = np.maximum(w[:, i], w[:, i - 1] + 1e-6)
    return w


def warp_reflection(k_q7, factor: float, tail: float = 0.75) -> tuple[np.ndarray, np.ndarray]:
    """Warp frames given as Q7 reflection coefficients (n, 12) -> (float reflection coefficients, ok mask)."""
    k = np.atleast_2d(np.asarray(k_q7, float)) / 128.0
    p_ang, q_ang, ok = lpc_to_lsf(refl_to_lpc(k))
    half = p_ang.shape[1]
    dummy = np.linspace(0.2, 2.9, 2 * half)            # placeholder for rows whose analysis failed
    p_ang = np.where(ok[:, None], p_ang, dummy[0::2])
    q_ang = np.where(ok[:, None], q_ang, dummy[1::2])
    both = np.concatenate([p_ang, q_ang], axis=1)
    order = np.argsort(both, axis=1)
    allw = np.take_along_axis(both, order, axis=1)
    is_p = order < half                                 # which sorted LSF belongs to P (the warp keeps the order)
    ww = warp_lsf(allw, factor, tail)
    pw = ww[is_p].reshape(-1, half)
    qw = ww[~is_p].reshape(-1, half)
    kw, ok2 = lpc_to_refl(lsf_to_lpc(pw, qw))
    return kw, ok & ok2


def levinson(r: np.ndarray, order: int = 12) -> tuple[np.ndarray, np.ndarray]:
    """Levinson-Durbin over rows of autocorrelations r[:, 0..order] -> (reflection coefficients in the
    lattice convention a_m^(m) = k_m, final prediction error).  |k| < 1 for positive-definite r."""
    r = np.atleast_2d(np.asarray(r, float))
    n = r.shape[0]
    a = np.zeros((n, order + 1))
    a[:, 0] = 1.0
    e = r[:, 0].copy()
    k = np.zeros((n, order))
    for m in range(1, order + 1):
        acc = r[:, m] + (a[:, 1:m] * r[:, m - 1:0:-1]).sum(axis=1)
        km = -acc / e
        a[:, 1:m] = a[:, 1:m] + km[:, None] * a[:, m - 1:0:-1]
        a[:, m] = km
        k[:, m - 1] = km
        e = e * (1.0 - km * km)
    return k, e


def warp_spectral(k_q7, factor: float, nfft: int = 2048, chunk: int = 2048) -> tuple[np.ndarray, np.ndarray]:
    """Alternative formant warp: resample the LPC power envelope E(w) = 1/|A|^2 along frequency,
    ``E'(w) = E(w / factor)`` (held at E(pi) where w / factor > pi), and refit order 12 by Levinson-Durbin on
    its autocorrelation (``nfft``-point grid; very sharp resonances need a fine grid, otherwise the
    autocorrelation aliases).  Returns (float reflection coefficients, gain) where ``gain = sqrt(e_p)`` is the
    excitation-RMS factor that keeps the warped envelope at its original absolute level (1 for factor 1).
    Stable by construction; formants pushed out of the band simply vanish, and relative formant levels are
    kept."""
    k = np.atleast_2d(np.asarray(k_q7, float)) / 128.0
    nb = nfft // 2 + 1
    src = np.minimum(np.arange(nb) / float(factor), nb - 1)
    i0 = np.minimum(np.floor(src).astype(int), nb - 2)
    fr = src - i0
    ks, gains = [], []
    for c in range(0, len(k), chunk):
        env = 1.0 / np.abs(np.fft.rfft(refl_to_lpc(k[c:c + chunk]), nfft, axis=1)) ** 2
        warped = env[:, i0] * (1.0 - fr) + env[:, i0 + 1] * fr
        r = np.fft.irfft(warped, nfft, axis=1)[:, :k.shape[1] + 1]
        kw, err = levinson(r, k.shape[1])
        ks.append(kw)
        gains.append(np.sqrt(np.maximum(err, 1e-12)))
    return np.concatenate(ks), np.concatenate(gains)


def _spectral_weights(nfft: int = 256) -> tuple[np.ndarray, np.ndarray]:
    """Power weights over [0, pi] for the level model: the post filter (de-emphasis + DC blocker,
    D(z) = (1 - z^-1) / (1 - 217/256 z^-1)^2), times a -12 dB/octave glottal roll-off above ~400 Hz for
    voiced frames (unvoiced excitation is white)."""
    w = np.linspace(0, math.pi, nfft // 2 + 1)
    z1 = np.exp(-1j * w)
    d = np.abs((1 - z1) / (1 - (217 / 256.0) * z1) ** 2) ** 2
    w0 = 2 * math.pi * 400.0 / SR
    glot = 1.0 / (1.0 + (w / w0) ** 4)
    return d, d * glot


def _frame_power(k_float: np.ndarray, voiced: np.ndarray, nfft: int = 256) -> np.ndarray:
    """Output power of unit-RMS excitation through 1/A(z) and the weights of :func:`_spectral_weights`."""
    a = refl_to_lpc(k_float)
    h = 1.0 / np.abs(np.fft.rfft(a, nfft, axis=1)) ** 2
    wu, wv = _spectral_weights(nfft)
    return np.where(voiced, (h * wv).sum(1) / wv.sum(), (h * wu).sum(1) / wu.sum())


def _quantise_k(vf: VoiceFont, kf: np.ndarray) -> np.ndarray:
    """Float reflection coefficients (n, 12) -> representable Q7 values of the voice's codec."""
    q7 = np.clip(np.round(kf * 128.0), -127, 127).astype(int)
    codec = vf.codec_tables
    if not codec.dq:
        return q7
    out = np.empty_like(q7)
    for c in range(12):
        table = codec.dq[c]
        out[:, c] = [table[codec.k_index(c, v)] for v in q7[:, c]]
    return out


class _RmsSnap:
    """Nearest RMS-table index (log scale) over the monotone part of the table; ties keep the current index."""

    def __init__(self, vf: VoiceFont):
        self.rms = vf.codec_tables.rms[:vf.codec_tables.rms_usable]
        self.first = next((i for i, v in enumerate(self.rms) if v > 0), len(self.rms))
        self.logs = [math.log(v) for v in self.rms[self.first:]]

    def __call__(self, value: float, current: int) -> int:
        if value <= 0 or not self.logs:
            return current
        lv = math.log(value)
        j = bisect.bisect_left(self.logs, lv)
        best = min((c for c in (j - 1, j) if 0 <= c < len(self.logs)), key=lambda c: abs(self.logs[c] - lv)) + self.first
        return current if 0 <= current < len(self.rms) and self.rms[current] == self.rms[best] else best


def _segment_ids(vf: VoiceFont, ids) -> list[int]:
    return vf.present_ids() if ids is None else [int(i) for i in ids]


# =====================================================================================================
#  segment-domain edits
# =====================================================================================================
def formant_shift(vf: VoiceFont, factor: float, *, ids=None, method: str = 'auto', level: str | None = 'auto',
                  tail: float = 0.75) -> VoiceFont:
    """Scale all formant frequencies by ``factor`` (>1: shorter vocal tract / younger / smaller; <1: longer /
    deeper), re-quantised to the codec.  ``ids`` limits the edit to some segments.

    ``method`` 'lsf': reflection -> LPC -> LSF scaling (:func:`warp_lsf`) -> LPC -> reflection.  'spectral':
    envelope resampling + Levinson refit (:func:`warp_spectral`).  'auto' (default) = 'lsf' for factor <= 1
    and 'spectral' for factor > 1.  Both hit the requested factor (measured on Engvm160 renders through the
    DLL, :func:`voiceforge.lh.synth.formant_ratio`: 1.19-1.21 for 1.2, 0.85-0.87 for 0.85).  For upward
    shifts the LSF route has to keep 12 LSFs inside the band, which raises the 3-5.5 kHz band by 20+ dB
    (spectral centroid x1.63 at 1.2, x3.2 at 1.35, measured), whereas the refit lets out-of-band formants
    vanish (centroid x1.11 / x1.19).  Downward, pure LSF scaling is exact and keeps every LSF in band.

    ``level`` re-chooses each frame's excitation RMS index: 'voiced' keeps the output power of the frame under
    a model of the voice's source and post filter (:func:`_spectral_weights`); 'envelope' (spectral method
    only) keeps the warped envelope at its absolute level; 'white' keeps the white-noise signal RMS
    ``RMS * sqrt(1/prod(1-k^2))`` (what the engine preserves when it interpolates coefficients); None leaves
    the RMS indices alone; 'auto' = 'voiced' for 'lsf', 'envelope' for 'spectral'.  Measured output level
    change: within +-8 % for 0.85 .. 1.35."""
    if method == 'auto':
        method = 'lsf' if factor <= 1.0 else 'spectral'
    if method not in ('lsf', 'spectral'):
        raise ValidationError("method must be 'auto', 'lsf' or 'spectral'")
    if level == 'auto':
        level = 'voiced' if method == 'lsf' else 'envelope'
    if level not in ('voiced', 'white', 'envelope', None) or (level == 'envelope' and method != 'spectral'):
        raise ValidationError("level must be 'auto', 'voiced', 'white', None or (spectral method) 'envelope'")
    segs = [s for s in (vf.get_segment(i) for i in _segment_ids(vf, ids)) if s is not None]
    keys = sorted({tuple(f.k) for s in segs for f in s.frames if not f.sil})
    if not keys:
        return vf
    K = np.array(keys, float)
    if method == 'lsf':
        kw, ok = warp_reflection(K, float(factor), tail)
        env_gain = None
    else:
        kw, env_gain = warp_spectral(K, float(factor))
        ok = np.all(np.abs(kw) < 1.0, axis=1)
    if not ok.all():
        log.warning('formant_shift: %d of %d coefficient sets could not be warped and were kept', int((~ok).sum()), len(K))
    kq = np.where(ok[:, None], _quantise_k(vf, np.nan_to_num(kw)), K.astype(int))
    index = {key: i for i, key in enumerate(keys)}
    ratio = {}
    if level:
        voiced_keys = {tuple(f.k) for s in segs for f in s.frames if not f.sil and f.voicing}
        v = np.array([key in voiced_keys for key in keys])
        if level == 'envelope':
            # the quantised k differ slightly from the fitted ones: correct the white-noise gain for that
            g_fit = 1.0 / np.prod(1.0 - np.nan_to_num(kw) ** 2, axis=1)
            g_q = 1.0 / np.prod(1.0 - (kq / 128.0) ** 2, axis=1)
            r_v = r_u = np.where(ok, env_gain * np.sqrt(g_fit / g_q), 1.0)
        elif level == 'white':
            g0 = 1.0 / np.prod(1.0 - (K / 128.0) ** 2, axis=1)
            g1 = 1.0 / np.prod(1.0 - (kq / 128.0) ** 2, axis=1)
            r_v = r_u = np.sqrt(g0 / g1)
        else:
            r_v = np.sqrt(_frame_power(K / 128.0, np.ones(len(K), bool)) / _frame_power(kq / 128.0, np.ones(len(K), bool)))
            r_u = np.sqrt(_frame_power(K / 128.0, np.zeros(len(K), bool)) / _frame_power(kq / 128.0, np.zeros(len(K), bool)))
        ratio = {key: (r_v[i] if v[i] else r_u[i], r_u[i]) for i, key in enumerate(keys)}
    snap = _RmsSnap(vf)
    for seg in segs:
        new = []
        for f in seg.frames:
            if f.sil:
                new.append(Frame(1, list(f.k), 0, f.p4, 0))
                continue
            i = index[tuple(f.k)]
            ri = f.rms_idx
            if level and vf.rms_value(ri) > 0:
                rv, ru = ratio[tuple(f.k)]
                ri = snap(vf.rms_value(ri) * (rv if f.voicing else ru), ri)
            new.append(Frame(0, [int(x) for x in kq[i]], ri, f.p4, f.voicing))
        if [x.key() for x in new] != [x.key() for x in seg.frames]:
            vf.set_segment(seg.id, new)
    return vf


def breathiness(vf: VoiceFont, amount: float, *, ids=None, voiced_only: bool = True) -> VoiceFont:
    """Change the aspiration amount ``p4`` of every (voiced) frame.  ``amount`` in [-1, 1]: > 0 moves p4
    towards the largest codable value (``2^FULLBITS[4] - 1``; 1.0 = maximum), < 0 scales it down (-1 = none).
    The engine multiplies the voiced pulse by ``1 + p4/256 * p4_scale * u`` (u uniform noise)."""
    if not -1.0 <= amount <= 1.0:
        raise ValidationError('breathiness amount must lie in [-1, 1]')
    codec = vf.codec_tables
    if not codec.enabled[4]:
        raise ValidationError('this voice codes no p4 parameter')
    pmax = (1 << codec.fullbits[4]) - 1
    for sid in _segment_ids(vf, ids):
        seg = vf.get_segment(sid)
        if seg is None:
            continue
        new = []
        for f in seg.frames:
            p4 = f.p4
            if not f.sil and (f.voicing or not voiced_only):
                p4 = p4 + amount * (pmax - p4) if amount >= 0 else p4 * (1.0 + amount)
                p4 = int(round(min(pmax, max(0, p4))))
            new.append(Frame(f.sil, list(f.k), f.rms_idx, p4, f.voicing))
        vf.set_segment(sid, new)
    return vf


def gain(vf: VoiceFont, db: float, *, ids=None, extreme: bool | None = None) -> VoiceFont:
    """Change the excitation RMS of every frame by ``db`` decibels (nearest RMS-table step, ~0.26 dB).
    ``db`` must lie in :data:`GAIN_DB_RANGE`, or in extreme mode (``extreme`` None = the switch of
    :mod:`voiceforge.limits`) in the 'tts3000.gain_db' extreme range, where more and more frames are pinned
    at the end of the RMS table (the dynamics flatten instead of the level changing)."""
    db = float(db)
    lo, hi = limits.bounds('tts3000.gain_db', extreme) if limits.resolve(extreme) else GAIN_DB_RANGE
    if not lo <= db <= hi:
        raise ValidationError('gain %g dB outside %g..%+g dB (beyond, the frames are pinned at the end of the '
                              "voice's RMS table; use the volume table for larger level changes)"
                              % (db, lo, hi))
    f_lin = 10.0 ** (db / 20.0)
    snap = _RmsSnap(vf)
    for sid in _segment_ids(vf, ids):
        seg = vf.get_segment(sid)
        if seg is None:
            continue
        new = []
        for f in seg.frames:
            ri = f.rms_idx
            if not f.sil and vf.rms_value(ri) > 0:
                ri = snap(vf.rms_value(ri) * f_lin, ri)
            new.append(Frame(f.sil, list(f.k), ri, f.p4, f.voicing))
        vf.set_segment(sid, new)
    return vf


# =====================================================================================================
#  table edits
# =====================================================================================================
def set_speaker(vf: VoiceFont, idx: int, rate: int | None = None, pitch: int | None = None) -> VoiceFont:
    """Edit vfSetSpkr preset ``idx`` (1..9): ``rate`` offset (durations x (13 - tuneA - rate) / 8, valid
    -8..3) and ``pitch`` offset (pitch-table indices, 48 = one octave, +4 = one semitone; valid
    :meth:`VoiceFont.speaker_pitch_limits`, i.e. :data:`~voiceforge.lh.voicefont.SPEAKER_PITCH_RANGE`)."""
    if not 1 <= idx <= len(vf.speakers):
        raise ValidationError('speaker preset %d outside 1..%d' % (idx, len(vf.speakers)))
    old = dict(vf.speakers[idx - 1])
    if rate is not None:
        vf.speakers[idx - 1]['rate'] = int(rate)
    if pitch is not None:
        vf.speakers[idx - 1]['pitch'] = int(pitch)
    problems = [p for p in vf.validate() if p.startswith('speaker')]
    if problems:
        vf.speakers[idx - 1] = old
        raise ValidationError('invalid speaker preset: ' + '; '.join(problems), problems)
    return vf


def shift_pitch(vf: VoiceFont, semitones: float, speakers=None, extreme: bool | None = None) -> VoiceFont:
    """Raise (or lower) the pitch offset of the given presets (default all) by ``semitones``
    (4 pitch-table indices per semitone, rounded; at most :data:`PITCH_SEMITONES_LIMIT`, in extreme mode the
    'tts3000.pitch_semitones' extreme range of :mod:`voiceforge.limits`).

    A preset that would leave its safe range (:meth:`VoiceFont.speaker_pitch_limits`) stops at the edge of
    it (logged as a warning); a stock preset already beyond the edge is not moved further out.  Offsets past
    that range crash or hang the engine (lh-truvoice 5.2), so extreme mode does not lift it."""
    semitones = float(semitones)
    top = limits.bounds('tts3000.pitch_semitones', True)[1] if limits.resolve(extreme) else PITCH_SEMITONES_LIMIT
    if not abs(semitones) <= top:
        raise ValidationError('pitch shift %g semitones outside -%g..+%g' % (semitones, top, top))
    clamped = []
    for i in (speakers or range(1, len(vf.speakers) + 1)):
        cur = int(vf.speakers[i - 1]['pitch']) if 1 <= i <= len(vf.speakers) else 0
        target = cur + int(round(4.0 * semitones))
        if 1 <= i <= len(vf.speakers):
            lo, hi = vf.speaker_pitch_limits(i)
            lo, hi = min(lo, cur), max(hi, cur)          # never move a preset further out than it already is
            if not lo <= target <= hi:
                clamped.append('%d: %d -> %d' % (i, target, min(hi, max(lo, target))))
                target = min(hi, max(lo, target))
        set_speaker(vf, i, pitch=target)
    if clamped:
        log.warning('pitch shift %+g semitones: preset(s) limited to the safe pitch range %d..%d (%s)',
                    semitones, SPEAKER_PITCH_RANGE[0], SPEAKER_PITCH_RANGE[1], '; '.join(clamped))
    return vf


def set_voice_quality(vf: VoiceFont, idx: int, **floats: float) -> VoiceFont:
    """Edit the voice-source floats of preset ``idx`` (1..9; debug/English build only).  Fields:
    ``return_decay`` (closed-phase decay, 0..1), ``p4_scale`` (breathiness scale), ``shimmer``,
    ``oq_jitter``, ``oq_long_period`` / ``oq_short_period`` (open quotient for long / short periods),
    ``tilt`` (source filter y = v - tilt*v[-1]: a larger value removes more low end, i.e. brighter and
    quieter; measured on Engvm160 speaker 1 (0.70): 0.95 -> spectral centroid x1.19, level x0.61; 0.30 ->
    x0.91, level x2.0), ``unused_18``, ``unused_1c``."""
    if vf.voice_quality is None:
        raise ValidationError('%s has no voice-quality table (only the English debug build has one)' % (vf.path or 'voice'))
    if not 1 <= idx <= len(vf.voice_quality):
        raise ValidationError('speaker preset %d outside 1..%d' % (idx, len(vf.voice_quality)))
    bad = set(floats) - set(VQ_FIELDS)
    if bad:
        raise ValidationError('unknown voice-quality fields: %s (valid: %s)' % (', '.join(sorted(bad)), ', '.join(VQ_FIELDS)))
    old = dict(vf.voice_quality[idx - 1])
    vf.voice_quality[idx - 1].update({k: float(v) for k, v in floats.items()})
    problems = [p for p in vf.validate() if p.startswith('voice_quality')]
    if problems:
        vf.voice_quality[idx - 1] = old
        raise ValidationError('invalid voice quality: ' + '; '.join(problems), problems)
    return vf


def scale_pitch_table(vf: VoiceFont, factor: float) -> VoiceFont:
    """Multiply every F0 by ``factor``: PT[i] -> round(PT[i] / factor), clamped to 1..400 samples (the
    excitation buffer holds 400 samples, i.e. F0 >= 27.6 Hz).  The table is shared by all presets, tune
    steps and effects."""
    if factor <= 0:
        raise ValidationError('pitch factor must be > 0')
    vf.pitch_table = [v if i < 50 else int(min(400, max(1, round(v / factor)))) for i, v in enumerate(vf.pitch_table)]
    return vf


def scale_volume_table(vf: VoiceFont, factor: float) -> VoiceFont:
    """Multiply the vfSetVol gains (VOL[0..9], lattice input gain) by ``factor`` (clamped to 0..2047)."""
    vf.volume_table = [int(min(2047, max(0, round(v * factor)))) for v in vf.volume_table]
    return vf


def f0_for_pitch_index(vf: VoiceFont, p: float) -> float:
    """F0 (Hz) the engine uses for pitch target ``p`` (table units incl. speaker offset): SR / PT[p + 50]."""
    i = int(min(len(vf.pitch_table) - 1, max(50, round(p + 50))))
    return SR / vf.pitch_table[i]
