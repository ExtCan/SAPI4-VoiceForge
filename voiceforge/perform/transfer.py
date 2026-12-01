"""Prosody transfer: "say it like I said it" (ARCHITECTURE.md section 14, ROADMAP.md B3).

:func:`from_recording` takes a recording of someone saying a text and returns a
:class:`~voiceforge.perform.timeline.Timeline` in which a Microsoft voice says the same text with
the speaker's timing and intonation, rendered with the bit-exact back end:

1. The original engine renders the text (exact segments and phone boundaries,
   :meth:`Timeline.from_text`).
2. Both signals become 5 ms frames of mel cepstra (c1..c12 plus log energy, each normalised to
   zero mean / unit variance per utterance, so speaker and level differences cancel) with deltas.
3. **Phone-constrained DTW**: a dynamic programme over the engine's phone sequence chooses, for
   every phone, a stretch of the recording; inside a phone the time map is linear, and the cost is
   the frame distance along it plus a small duration prior (weak for pauses, which may grow or
   vanish). So every phone gets exactly one contiguous span of the recording, in order. Pauses
   (the render's, and optional ones at every word junction not followed by a stop) are matched
   against a template of the recording's own quietest frames; an optional pause costs extra, is
   penalised on loud frames and becomes a new pause phone only when it lasts 50 ms or more.
4. Each phone takes the duration of its span (:meth:`Timeline.fit_lengths`, no drift); the
   lead-in and trailing silence keep the voice's own lengths (``keep_edges``). The speaker's F0 (YIN, :func:`voiceforge.ms.analysis.f0_track`,
   median-smoothed, unvoiced gaps bridged in the log domain) is sampled at up to 5 points per phone
   and mapped onto the voice: ``'relative'`` (default) keeps the speaker's contour in semitones
   around the voice's own average pitch (times ``pitch_range``), ``'absolute'`` uses the speaker's
   Hz as they are.
5. Optionally the loudness contour (per phone, relative to the speaker's median) moves the
   amplitude points.

:func:`evaluate` measures the result against a reference whose true phone boundaries are known
(an engine render used as the "speaker"): mean absolute phone-boundary error and F0-contour
correlation, for the transfer and for the voice's plain rendering. Measured numbers:
``docs/PERFORMANCE.md`` (Mary renders driving Sam).
"""
from __future__ import annotations

import logging
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ..errors import ValidationError
from .timeline import MAX_POINTS, Phone, Timeline, _f32, _i16

log = logging.getLogger('voiceforge.perform.transfer')

__all__ = ['from_recording', 'align_phones', 'evaluate', 'features', 'PARAMS', 'HOP_S']

HOP_S = 0.005
_CLOSURE_PHONES = frozenset('P T K B D G CH JH DX'.split())   # their closure is silent anyway
PAUSE_INSERT_COST = 6.0      # DP cost of opening a pause between two words that had none
MIN_INSERTED_PAUSE = 0.05    # shorter optional pauses are given back to the phone before (s)
_QMAX = 24                   # sample points per phone/span pairing in the DP cost

#: Parameters for the GUI / CLI (one-line help each).
PARAMS: Dict[str, Dict[str, Any]] = {
    'pitch': dict(label='Intonation', default='relative', choices=['relative', 'absolute', 'none'],
                  help='Copy your melody around the voice\'s own pitch (relative), your exact Hz (absolute), or keep the voice\'s (none).'),
    'pitch_range': dict(label='Melody range', min=0.0, max=2.0, default=1.0, unit='x', extreme_max=4.0,
                        help='Scale your pitch movements (1 = as you said it, 0 = flat, 2 = twice as lively).'),
    'timing': dict(label='Copy timing', default=True, help='Give every sound the length it has in your recording.'),
    'volume': dict(label='Copy loudness', default=False, help='Also follow your louder and softer words.'),
    'keep_edges': dict(label='Keep edge pauses', default=True,
                       help='Ignore silence before and after you speak (keep the voice\'s short start/end pauses).'),
    'smooth_ms': dict(label='Pitch smoothing', min=0, max=100, default=25, unit='ms',
                      help='Median smoothing of your pitch track (removes jitter and pitch-tracker errors).'),
    'optional_pauses': dict(label='Copy your pauses', default=True,
                            help='Let short pauses you make between words become pauses in the voice (50 ms or longer).'),
}


# =============================================================================================
# features
# =============================================================================================
def _mel_fb(sr: int, nfft: int, n: int, fmin: float, fmax: float) -> np.ndarray:
    def mel(f):
        return 2595.0 * np.log10(1.0 + np.asarray(f) / 700.0)

    def hz(m):
        return 700.0 * (10.0 ** (np.asarray(m) / 2595.0) - 1.0)
    pts = hz(np.linspace(mel(fmin), mel(fmax), n + 2))
    bins = np.arange(nfft // 2 + 1) * sr / nfft
    fb = np.zeros((n, len(bins)))
    for i in range(n):
        a, c, b = pts[i], pts[i + 1], pts[i + 2]
        fb[i] = np.clip(np.minimum((bins - a) / (c - a), (b - bins) / (b - c)), 0.0, None)
    return fb


def features(x: np.ndarray, sr: int, hop_s: float = HOP_S, fmax: float = 7000.0, n_ceps: int = 12) -> np.ndarray:
    """Per-frame alignment features: mel cepstra c1..c12 and log energy (25 ms Hamming windows
    every ``hop_s``), each column normalised to zero mean / unit variance, plus deltas (+-2
    frames). Shape (frames, 26). Works at any sample rate (no resampling)."""
    x = np.asarray(x, np.float64).ravel()
    if len(x) < 2:
        return np.zeros((0, 2 * (n_ceps + 1)))
    y = np.append(x[0], x[1:] - 0.97 * x[:-1])
    win = int(round(0.025 * sr))
    hop = max(1, int(round(hop_s * sr)))
    nfft = 1 << int(math.ceil(math.log2(win)))
    n = max(1, 1 + (len(y) - win) // hop) if len(y) >= win else 1
    y = np.concatenate([y, np.zeros(max(0, (n - 1) * hop + win - len(y)))])
    idx = np.arange(win)[None, :] + hop * np.arange(n)[:, None]
    F = y[idx] * np.hamming(win)
    P = np.abs(np.fft.rfft(F, nfft, axis=1)) ** 2
    fb = _mel_fb(sr, nfft, 26, 60.0, min(fmax, 0.47 * sr))
    E = np.log(P @ fb.T + 1e-6 * (np.max(P) + 1e-9))
    k = np.arange(26)
    dct = np.cos(np.pi * np.arange(1, n_ceps + 1)[:, None] * (k + 0.5)[None, :] / 26)
    C = E @ dct.T
    le = np.log(np.sum(F ** 2, axis=1) + 1e-6 * (np.max(np.sum(F ** 2, axis=1)) + 1e-9))
    X = np.concatenate([C, le[:, None]], axis=1)
    X = (X - X.mean(0)) / (X.std(0) + 1e-9)
    pad = np.concatenate([X[:1], X[:1], X, X[-1:], X[-1:]])
    D = (pad[3:-1] - pad[1:-3] + 2 * (pad[4:] - pad[:-4])) / 10.0
    return np.concatenate([X, 0.5 * D], axis=1)


def _frame_geometry(sr: int) -> Tuple[int, int]:
    """(window, hop) in samples of :func:`features` at ``sr``."""
    return int(round(0.025 * sr)), max(1, int(round(HOP_S * sr)))


def _to_frame(sample: int, sr: int, n_frames: int) -> int:
    """Frame boundary index nearest to a sample position (frame i is centred at i*hop + win/2,
    so the boundary between frames i-1 and i sits at i*hop + (win - hop)/2)."""
    win, hop = _frame_geometry(sr)
    return int(min(n_frames, max(0, round((sample - (win - hop) / 2.0) / hop))))


def _to_time(boundary: int, sr: int, n_frames: int, n_samples: int) -> float:
    """Seconds of a frame boundary index (0 and n_frames map to the signal's ends)."""
    if boundary <= 0:
        return 0.0
    if boundary >= n_frames:
        return n_samples / float(sr)
    win, hop = _frame_geometry(sr)
    return min(n_samples, boundary * hop + (win - hop) / 2.0) / float(sr)


def _frame_levels(x: np.ndarray, sr: int, n_frames: int) -> np.ndarray:
    """Level (dB) of every feature frame of ``x``."""
    win, hop = _frame_geometry(sr)
    e = np.zeros(n_frames)
    for i in range(n_frames):
        seg = x[i * hop:i * hop + win]
        e[i] = 10 * math.log10(float(np.mean(seg ** 2)) + 1e-3) if len(seg) else -30.0
    return e


def _loud_penalty(e: np.ndarray, margin_db: float = 12.0, weight: float = 10.0) -> np.ndarray:
    """Per frame: ``weight`` for frames louder than the recording's quiet level (10th percentile
    of the frame levels ``e``, but at least 45 dB below the loudest) + ``margin_db``, else 0.
    Keeps optional pauses on silence."""
    quiet = max(float(np.percentile(e, 10)), float(e.max()) - 45.0)
    return np.where(e > quiet + margin_db, weight, 0.0)


# =============================================================================================
# phone-constrained alignment
# =============================================================================================
def align_phones(ref_feats: np.ndarray, spans: Sequence[Tuple[int, int]], is_pause: Sequence[bool],
                 usr_feats: np.ndarray, prior: float = 0.4, pause_prior: float = 0.02,
                 max_ratio: float = 4.0, insert_cost: Optional[Sequence[float]] = None,
                 frame_penalty: Optional[Sequence[Optional[np.ndarray]]] = None, max_pause: int = 600
                 ) -> Tuple[List[Tuple[int, int]], float]:
    """Assign every reference phone (``spans``: [start, end) in reference frames) one contiguous
    span of user frames, in order, covering all user frames. Returns ([(start, end)] user frames
    per phone, mean frame cost). Pauses may get zero frames; other phones at least one, at most
    ``max_ratio`` x their reference length + 40 ms. Cost per phone: frame distances along a linear
    map between the two spans (sampled at <= 24 points, scaled to max(len_ref, len_user)) plus
    ``prior`` (``pause_prior`` for pauses) x len_ref x ln((len_user + 1) / (len_ref + 1))^2, plus
    ``insert_cost[p]`` whenever entry p gets at least one frame (optional pauses: a span pointing
    at a silence template row appended to ``ref_feats``), plus ``frame_penalty[p][u]`` for every
    user frame u the entry takes (e.g. loud frames for a pause). A pause inside the text takes at
    most ``max_pause`` frames (3 s); the first and last entries (lead-in / trailing silence) any."""
    P = len(spans)
    U = len(usr_feats)
    Ne = len(ref_feats)
    if P == 0 or U == 0 or Ne == 0:
        raise ValidationError('nothing to align (empty recording or render)')
    R = np.asarray(ref_feats, np.float64)
    Uf = np.asarray(usr_feats, np.float64)
    Dm = np.sqrt(np.maximum((R ** 2).sum(1)[:, None] + (Uf ** 2).sum(1)[None, :] - 2 * R @ Uf.T, 0.0))
    INF = np.inf
    D_prev = np.full(U + 1, INF)
    D_prev[0] = 0.0
    back = np.zeros((P, U + 1), np.int32)
    for p in range(P):
        a, b = spans[p]
        a = int(min(max(a, 0), Ne - 1))
        n_p = int(max(0, min(b, Ne) - a))
        pause = bool(is_pause[p])
        lmin = 0 if (pause or n_p == 0) else 1
        edge = p == 0 or p == P - 1
        lmax = (U if edge else min(U, max_pause)) if pause else int(min(U, max_ratio * n_p + 8))
        lmax = max(lmax, lmin)
        row_cs = np.concatenate([[0.0], np.cumsum(Dm[a])]) if n_p == 1 else None
        fp = frame_penalty[p] if frame_penalty is not None else None
        fp_cs = np.concatenate([[0.0], np.cumsum(fp)]) if fp is not None else None
        D_cur = np.full(U + 1, INF)
        arg = np.zeros(U + 1, np.int32)
        lam = (pause_prior if pause else prior) * max(n_p, 1)
        finite = np.isfinite(D_prev)
        if not finite.any():
            raise ValidationError('alignment failed: the recording is too short for the text')
        for l in range(lmin, lmax + 1):
            if l == 0:
                cand = D_prev.copy()
            else:
                S = U - l + 1
                if row_cs is not None:                # one reference frame: exact running sums
                    cost = row_cs[l:l + S] - row_cs[:S]
                else:
                    m = max(n_p, l)
                    Q = min(m, _QMAX)
                    tau = (np.arange(Q) + 0.5) / Q
                    e_q = a + np.minimum((tau * n_p).astype(np.int64), max(n_p - 1, 0)) if n_p else np.full(Q, a)
                    u_q = np.minimum((tau * l).astype(np.int64), l - 1)
                    cost = np.zeros(S)
                    for e, u in zip(e_q, u_q):
                        cost += Dm[e, u:u + S]
                    cost *= m / Q
                if fp_cs is not None:
                    cost = cost + (fp_cs[l:l + S] - fp_cs[:S])
                cand = np.full(U + 1, INF)
                cand[l:] = D_prev[:S] + cost
            cand += lam * math.log((l + 1.0) / (n_p + 1.0)) ** 2
            if l > 0 and insert_cost is not None and insert_cost[p]:
                cand += float(insert_cost[p])
            better = cand < D_cur
            D_cur[better] = cand[better]
            arg[better] = l
        back[p] = arg
        D_prev = D_cur
    if not np.isfinite(D_prev[U]):
        raise ValidationError('alignment failed: the recording is too long or too short for the text '
                              '(%d frames for %d phones)' % (U, P))
    out: List[Tuple[int, int]] = []
    e = U
    for p in range(P - 1, -1, -1):
        l = int(back[p, e])
        out.append((e - l, e))
        e -= l
    out.reverse()
    total = float(D_prev[U]) / max(U, 1)
    return out, total


# =============================================================================================
# pitch
# =============================================================================================
def _f0_contour(x: np.ndarray, sr: int, smooth_ms: float, fmin: float = 50.0, fmax: float = 500.0
                ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(times, smoothed F0 with gaps bridged in log Hz, voiced mask) every 5 ms."""
    from ..ms.analysis import f0_track
    t, f = f0_track(x, sr, fmin=fmin, fmax=fmax, hop_s=HOP_S)
    v = f > 0
    if v.sum() < 3:
        return t, np.zeros_like(t), v
    k = max(1, int(round(smooth_ms / 1000.0 / HOP_S)))
    lf = np.log(np.where(v, f, 1.0))
    if k > 1:
        sm = lf.copy()
        vi = np.nonzero(v)[0]
        for i in vi:
            lo, hi = i - k // 2, i + k // 2 + 1
            w = lf[max(lo, 0):hi][v[max(lo, 0):hi]]
            sm[i] = np.median(w)
        lf = sm
    # octave-error guard: snap frames more than 9 semitones away from the running median back
    vi = np.nonzero(v)[0]
    med = np.median(lf[vi])
    far = v & (np.abs(lf - med) > 0.75 * math.log(2))
    v = v & ~far
    vi = np.nonzero(v)[0]
    if len(vi) < 3:
        return t, np.zeros_like(t), v
    filled = np.interp(t, t[vi], lf[vi])
    return t, np.exp(filled), v


# =============================================================================================
# the transfer
# =============================================================================================
def _check_recording(pcm: np.ndarray, sr: int) -> np.ndarray:
    try:
        sr_ok = float(sr) >= 1000 and math.isfinite(float(sr))
    except (TypeError, ValueError):
        sr_ok = False
    if not sr_ok:
        raise ValidationError('the sample rate must be a positive number of Hz (got %r)' % (sr,))
    x = np.asarray(pcm)
    if x.ndim == 2:
        x = x.mean(axis=1)
    if x.ndim != 1 or len(x) < int(0.2 * sr):
        raise ValidationError('the recording must be mono audio of at least 0.2 s')
    x = x.astype(np.float64)
    if not np.all(np.isfinite(x)):
        raise ValidationError('the recording contains NaN or infinite samples')
    if np.issubdtype(np.asarray(pcm).dtype, np.floating) and np.max(np.abs(x)) <= 1.5:
        x = x * 32768.0
    if not np.any(x):
        raise ValidationError('the recording is silent')
    return x


def from_recording(voice: Any, pcm: np.ndarray, sr: int, text: str, pitch: str = 'relative',
                   pitch_range: float = 1.0, timing: bool = True, volume: bool = False,
                   keep_edges: bool = True, smooth_ms: float = 25.0, base: Optional[Timeline] = None,
                   variant: Any = None, optional_pauses: bool = True) -> Timeline:
    """A timeline of ``voice`` saying ``text`` with the timing and intonation of the recording
    ``pcm`` (mono; int16, or float in -1..1; sample rate ``sr``) of someone saying it (module
    docstring; :data:`PARAMS`). ``base``: an existing timeline of the text to start from (default
    :meth:`Timeline.from_text`, i.e. the original engine). Alignment and pitch details are in the
    result's ``meta['transfer']``."""
    if pitch not in ('relative', 'absolute', 'none'):
        raise ValidationError("pitch must be 'relative', 'absolute' or 'none'")
    if not (pitch_range >= 0 and math.isfinite(pitch_range)):
        raise ValidationError('pitch_range must be >= 0')
    x = _check_recording(pcm, sr)
    sr = int(sr)
    tl = base.copy() if base is not None else Timeline.from_text(voice, text, variant=variant)
    if tl.history:
        log.info('starting from an edited timeline (%d edits)', len(tl.history))
    ref_pcm, ref_sr = tl.render()
    fmax = min(7000.0, 0.47 * min(sr, ref_sr))
    Fr = features(ref_pcm, ref_sr, fmax=fmax)
    Fu = features(x, sr, fmax=fmax)
    spans = [(_to_frame(a, ref_sr, len(Fr)), _to_frame(b, ref_sr, len(Fr))) for a, b in tl.phone_spans()]
    # optional pauses at word junctions without one: aligned against a silence template made of
    # the recording's own quiet frames (each signal is normalised on its own, so the render's
    # silence would not match the speaker's), appended as an extra reference row
    lev = _frame_levels(x, sr, len(Fu))
    loud_pen = _loud_penalty(lev)
    floor = float(np.percentile(lev, 5))
    quiet = np.nonzero(lev <= floor + 6.0)[0]
    template = Fu[quiet].mean(0) if len(quiet) else Fu[int(np.argmin(lev))]
    Fx = np.concatenate([Fr, template[None, :]])
    ext_spans: List[Tuple[int, int]] = []
    ext_pause: List[bool] = []
    ext_cost: List[float] = []
    ext_owner: List[int] = []                        # phone index, or -(i+1) for "pause before phone i"
    ext_pen: List[Optional[np.ndarray]] = []
    for i, p in enumerate(tl.phones):
        junction = i > 0 and not p.is_pause and not tl.phones[i - 1].is_pause and p.word != tl.phones[i - 1].word
        if optional_pauses and junction and p.name.rstrip('012') not in _CLOSURE_PHONES:
            ext_spans.append((len(Fr), len(Fr) + 1))
            ext_pause.append(True)
            ext_cost.append(PAUSE_INSERT_COST)
            ext_owner.append(-(i + 1))
            ext_pen.append(loud_pen)
        # a pause of the render is silence too: it is matched against the same template, so a
        # silence of the speaker goes to a real pause before an optional one (which costs extra)
        ext_spans.append((len(Fr), len(Fr) + 1) if p.is_pause else spans[i])
        ext_pause.append(p.is_pause)
        ext_cost.append(0.0)
        ext_owner.append(i)
        ext_pen.append(None)
    path, cost = align_phones(Fx, ext_spans, ext_pause, Fu, insert_cost=ext_cost, frame_penalty=ext_pen)
    to_s = [(_to_time(a, sr, len(Fu), len(x)), _to_time(b, sr, len(Fu), len(x))) for a, b in path]
    # fold optional pauses: long enough -> a new pause, else the frames go to the phone before
    user_spans: List[Tuple[float, float]] = [(0.0, 0.0)] * len(tl.phones)
    inserted: Dict[int, float] = {}
    for (a, b), own in zip(to_s, ext_owner):
        if own < 0:
            i = -own - 1
            if b - a >= MIN_INSERTED_PAUSE:
                inserted[i] = b - a
            elif b > a:
                pa, pb = user_spans[i - 1]
                user_spans[i - 1] = (pa, b)
            continue
        user_spans[own] = (a, b)
    notes: List[str] = []
    out = tl.copy()
    out._push('from_recording', pitch=pitch, pitch_range=float(pitch_range), timing=bool(timing),
              volume=bool(volume))
    # ---- timing (phone lengths follow the recording without drift, Timeline.fit_lengths)
    if timing:
        n = len(out.phones)
        sr_out = float(out.sample_rate)
        lengths = out.phone_lengths()
        targets = []
        for i, (p, (a, b)) in enumerate(zip(out.phones, user_spans)):
            if keep_edges and p.is_pause and (i == 0 or i == n - 1 or _edge_pause(out.phones, i)):
                targets.append(lengths[i])
                continue
            dur = max(0.0, b - a)
            if not p.is_pause:
                dur = max(dur, 0.01)
            targets.append(int(round(dur * sr_out)))
        out.fit_lengths(targets)
    # ---- intonation
    t_f0, f_user, voiced = _f0_contour(x, sr, smooth_ms)
    speech = [(a, b) for (a, b), p in zip(user_spans, out.phones) if not p.is_pause]
    vmask = np.zeros(len(t_f0), bool)
    for a, b in speech:
        vmask |= (t_f0 >= a) & (t_f0 < b)
    uv = voiced & vmask
    user_ref = float(np.exp(np.median(np.log(f_user[uv])))) if uv.sum() >= 3 else 0.0
    voice_ref = _voice_ref(tl)
    if pitch != 'none':
        if user_ref <= 0:
            notes.append('no voiced speech found in the recording; intonation not copied')
        else:
            for p, (a, b) in zip(out.phones, user_spans):
                if p.is_pause:
                    continue
                k = int(min(MAX_POINTS, max(2, 1 + round(max(p.dur, b - a) / 0.03))))
                tt = np.linspace(0.0, 1.0, k)
                fu = np.interp(a + tt * (b - a), t_f0, f_user)
                if pitch == 'relative':
                    fo = voice_ref * (fu / user_ref) ** pitch_range
                else:
                    fo = voice_ref * (fu / voice_ref) ** pitch_range if pitch_range != 1.0 else fu
                fo = np.clip(fo, voice_ref / 3.0, voice_ref * 3.0)
                p.amp = [_f32(p.amp_at(x_)) for x_ in tt]
                p.t = [_f32(x_) for x_ in tt]
                p.f0 = [_i16(v) for v in fo]
    # ---- loudness
    if volume:
        _transfer_volume(out, x, sr, user_spans, tl)
    # ---- pauses the speaker made between words (new SIL phones, origin -1, like a Pau tag)
    if timing:
        for i in sorted(inserted, reverse=True):
            prev = out.phones[i - 1]
            out.phones.insert(i, Phone('SIL', 0, _f32(inserted[i]), [], [], [], -1, -1, prev.utt))
            user_spans.insert(i, (user_spans[i - 1][1], user_spans[i - 1][1] + inserted[i]))
    elif inserted:
        notes.append('%d pauses in the recording were not copied (timing off)' % len(inserted))
    rep = {'alignment_cost': cost, 'hop_s': HOP_S, 'user_f0_ref_hz': user_ref, 'voice_f0_ref_hz': voice_ref,
           'pitch': pitch, 'pitch_range': float(pitch_range), 'timing': bool(timing), 'volume': bool(volume),
           'user_seconds': len(x) / float(sr), 'user_spans_s': user_spans, 'voiced_frames': int(uv.sum()),
           'notes': notes}
    out.meta['transfer'] = rep
    out._lengths = None
    for n_ in notes:
        log.warning('%s', n_)
    return out


def _edge_pause(phones: Sequence[Any], i: int) -> bool:
    """True for a pause with only pauses before it or after it (utterance-edge silence)."""
    return all(p.is_pause for p in phones[:i]) or all(p.is_pause for p in phones[i + 1:])


def _voice_ref(tl: Timeline) -> float:
    """Duration-weighted geometric mean of the engine's F0 targets (the voice's own level)."""
    num = den = 0.0
    for p in tl.phones:
        if p.unit and p.f0:
            num += p.dur * float(np.mean(np.log(np.maximum(p.f0, 1))))
            den += p.dur
    if den > 0:
        return float(math.exp(num / den))
    return float(getattr(tl.voice, 'base_pitch_hz', 100) or 100)


def _rms_db(x: np.ndarray) -> float:
    return 10.0 * math.log10(float(np.mean(x ** 2)) + 1e-9) if len(x) else -90.0


def _transfer_volume(out: Timeline, x: np.ndarray, sr: int, user_spans: List[Tuple[float, float]],
                     ref: Timeline) -> None:
    """Move each phone's amplitude by the speaker's level of that phone relative to the speaker's
    median phone level, minus the same for the voice's own render (clamped to +-12 dB)."""
    ref_pcm, rsr = ref.render()
    ref_spans = ref.phone_spans()
    du, dr = [], []
    for p, (a, b), (ra, rb) in zip(out.phones, user_spans, ref_spans):
        if p.is_pause:
            du.append(None)
            dr.append(None)
            continue
        du.append(_rms_db(x[int(a * sr):int(b * sr)]))
        dr.append(_rms_db(ref_pcm[ra:rb].astype(np.float64)))
    mu = np.median([v for v in du if v is not None]) if any(v is not None for v in du) else 0.0
    mr = np.median([v for v in dr if v is not None]) if any(v is not None for v in dr) else 0.0
    for p, a, b in zip(out.phones, du, dr):
        if a is None:
            continue
        g = 10.0 ** (float(np.clip((a - mu) - (b - mr), -12.0, 12.0)) / 20.0)
        p.amp = [_f32(v * g) for v in p.amp]


# =============================================================================================
# evaluation against a reference with known phone boundaries
# =============================================================================================
def evaluate(tl: Timeline, ref_pcm: np.ndarray, ref_sr: int, ref_phones: Sequence[Tuple[str, int, int]],
             baseline: Optional[Timeline] = None) -> dict:
    """Compare a (transferred) timeline with a reference speaker whose phone boundaries are known.

    ``ref_phones``: [(phone name, start, end)] in reference samples (e.g. the segment dump of an
    engine render used as the "speaker"). Phones are paired in order, pauses excluded (the names
    must agree). Returns the mean absolute phone-boundary error (ms) and the F0 contour correlation
    (YIN on both renders, compared on the reference's time axis through the phone-wise linear time
    map, semitones about each one's median), and the same for ``baseline`` (default: the voice's
    plain engine timeline of the text, ``tl.base``)."""
    def pairs(t: Timeline) -> List[Tuple[float, float, float, float]]:
        sp = t.phone_spans()
        mine = [(p.name, a / t.sample_rate, b / t.sample_rate) for p, (a, b) in zip(t.phones, sp) if not p.is_pause]
        theirs = [(n, a / ref_sr, b / ref_sr) for n, a, b in ref_phones if n != 'SIL']
        out = []
        for (n1, a1, b1), (n2, a2, b2) in zip(mine, theirs):
            if n1.rstrip('012') != n2.rstrip('012'):
                continue
            out.append((a1, b1, a2, b2))
        return out

    def measure(t: Timeline) -> dict:
        pcm, sr = t.render()
        pr = pairs(t)
        if not pr:
            return {'phones': 0}
        # up to one constant shift (lead-in silence is arbitrary): the median boundary difference
        d = [a1 - a2 for a1, b1, a2, b2 in pr] + [b1 - b2 for a1, b1, a2, b2 in pr]
        off = float(np.median(d))
        err = [abs(v - off) * 1000 for v in d]
        corr = _f0_corr(pcm, sr, ref_pcm, ref_sr, pr)
        return {'phones': len(pr), 'boundary_mae_ms': float(np.mean(err)), 'boundary_p90_ms': float(np.percentile(err, 90)),
                'f0_corr': corr, 'duration_s': len(pcm) / float(sr)}

    if baseline is None:
        baseline = tl.copy()
        baseline.phones = [__import__('copy').deepcopy(p) for p in tl.base]
        baseline.history = []
        baseline._lengths = None
    return {'transfer': measure(tl), 'baseline': measure(baseline), 'reference_s': len(ref_pcm) / float(ref_sr)}


def _f0_corr(pcm: np.ndarray, sr: int, ref: np.ndarray, rsr: int,
             pairs: Sequence[Tuple[float, float, float, float]]) -> float:
    """Correlation of the two log-F0 tracks (semitones about each median) on the reference's time
    axis; the test signal's time is mapped phone by phone (linear inside each phone)."""
    from ..ms.analysis import f0_track
    tr, fr = f0_track(np.asarray(ref, np.float64), rsr, hop_s=HOP_S)
    tt, ft = f0_track(np.asarray(pcm, np.float64), sr, hop_s=HOP_S)
    xs_ref = [a2 for a1, b1, a2, b2 in pairs] + [pairs[-1][3]]
    xs_tst = [a1 for a1, b1, a2, b2 in pairs] + [pairs[-1][1]]
    a, b = [], []
    for i, t in enumerate(tr):
        if fr[i] <= 0 or t < xs_ref[0] or t > xs_ref[-1]:
            continue
        u = float(np.interp(t, xs_ref, xs_tst))
        j = int(round((u - tt[0]) / HOP_S)) if len(tt) else -1
        if 0 <= j < len(ft) and ft[j] > 0:
            a.append(math.log(fr[i]))
            b.append(math.log(ft[j]))
    if len(a) < 10:
        return float('nan')
    a_, b_ = np.array(a), np.array(b)
    a_, b_ = a_ - np.median(a_), b_ - np.median(b_)
    ok = (np.abs(a_) < 0.75 * math.log(2)) & (np.abs(b_) < 0.75 * math.log(2))   # drop octave errors
    if ok.sum() < 10:
        return float('nan')
    return float(np.corrcoef(a_[ok], b_[ok])[0, 1])
