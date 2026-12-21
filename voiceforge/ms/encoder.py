"""Waveform -> Microsoft voice units: analysis, closed-loop encoder, unit replacement, codebook
training and voice adaptation ("sounds like me").

The decoder is fixed (msttssyn.dll 4.0.4.2512, notes/ms-dsp.md): a unit is a train of frames; a
voiced frame of length L is the inverse FFT of a coded 512-point excitation spectrum, scaled by
its gain, folded into L samples (0x6368864b) and filtered by the frame's all-pole 1/A(z) (LSF
split VQ, 0x63678470) with the filter memory carried from frame to frame (0x636712d5); set-A
frames code the spectrum absolutely, set-B frames add to the previous frame's spectrum. An
unvoiced frame is table noise times gain * 0.02.

Encoding (:func:`encode_unit`) inverts that, analysis-by-synthesis:

1. :func:`analyze`: YIN F0 / voicing (:mod:`voiceforge.ms.analysis`), glottal pulses linked by
   dynamic programming along the F0 track. The pulse candidates are the epochs of zero-frequency
   filtering (:func:`voiceforge.ms.analysis.zff_epochs`, refined to the nearest peak of the LPC
   residual energy) for whole takes (a second or more; adapt analyses each recording as a
   whole and cuts the units from it), else the residual-energy peaks themselves, which code
   isolated unit-length snippets better. Voicing per period comes from waveform similarity (undecided periods are settled
   closed-loop in step 3); frames start a few samples before each pulse: the stock voices'
   decoded excitation peaks a median 10 (Sam) / 21 (Mary) / 20 (Mike) samples after the frame
   start, so the offset is searched around the target voice's own median. Unvoiced stretches are
   cut into frames of the voice's median unvoiced length.
2. Per frame: LPC (autocorrelation, pitch-synchronous window) -> LSF -> split VQ, optionally
   refined closed-loop (the best of the 3 nearest entries per split by synthesis error).
3. Per voiced frame the target is the input minus the zero-input response of 1/A(z) from the
   *decoded* past. Every bin's real and imaginary basis pulse is folded into L samples and
   filtered (one L x 512 matrix per frame), so every codebook entry's contribution to the output
   is known exactly; the codes are chosen by coordinate descent over the splits (greedy start,
   then improvement passes), with the optimal gain for the whole frame, on top of the running
   set-B spectrum exactly as the decoder will add it. All LSF candidates of a frame (the nearest
   entry plus each single-split alternative) are searched in one batched numpy pass, and the
   best alternatives of several splits are then tried together. The search scores are float32
   matrix products, whose last bits depend on how many BLAS threads ran them; every choice that
   such rounding could change is decided again in float64 (:meth:`_Coder.search`), so a unit
   comes out the same in this process and in a worker process.
4. Unvoiced frames get the gain that matches the frame energy (the noise position at run time
   is unknown, so the waveform cannot be matched).

Many units are encoded in parallel worker processes (:func:`encode_units`; plain subprocesses
that import this module, so it works from any thread or script on Windows). Quality on the stock
units' own resynthesis (decode -> encode -> decode, :func:`benchmark`) and the adaptation
measurements are in docs/VOICE_DESIGN.md and tests/test_ms_encoder.py.

Adaptation (:func:`adapt_voice`) is described there too (section 7): global design, per-class
LSF shifts and, with ``replace_units``, the speaker's own audio cut unit by unit (alignment on
the engine's exact unit list from the segment dump, zero-frequency-filter pitch marks, a light
noise gate, a check that each recording says its transcript, per-unit quality scores with
automatic fallback to the converted stock unit, level / tilt / spectral smoothing at the unit
edges and a ``blend`` between the two).
"""
from __future__ import annotations

import copy
import hashlib
import logging
import math
import os
import pickle
import re
import struct
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np

from .. import wavio
from ..errors import ValidationError, VoiceForgeError
from . import analysis as A
from .inventory import (Codebook, Inventory, Unit, lpc_analysis, lpc_to_lsf, lsf_to_lpc, noise_table,
                        synth_unit, unit_excitation, unit_lpc, unit_lsf)

log = logging.getLogger('voiceforge.ms.encoder')

__all__ = [
    'PULSE_OFFSET', 'CROSS_SPEAKER_BAND', 'Analysis', 'prepare_signal', 'analyze', 'analysis_from_periods',
    'encode_unit', 'encode_units', 'decode_unit', 'speaker_period_range', 'replace_unit', 'replace_units',
    'retrain_codebooks', 'adapt_voice', 'benchmark', 'e2_offset', 'blend_units', 'smooth_unit_edges',
    'clear_caches', 'default_workers', 'AdaptCancelled', 'ADAPT_PARAMS',
    'FLOAT_INT16_PEAK', 'MIN_UNIT_RECORDING_DBFS', 'MAX_AMP_FACTOR',
    'MIN_SPEECH_DBFS', 'MIN_VOICED_FRAMES', 'MIN_SPEECH_S', 'RECOMMENDED_RATE', 'DUR_RATIO_RANGE',
]

PULSE_OFFSET = 10        # fallback: frames start this many samples before the excitation peak
CROSS_SPEAKER_BAND = (300.0, 3500.0)   # envelope-warp band for comparing two speakers (adapt_voice)
ZFF_MIN_SECONDS = 1.0    # analyze(marks='auto'): zero-frequency-filter epochs for signals at least this long
                         # (whole takes; on isolated unit-length snippets the residual peaks code better)
LSF_SEARCH = 'exhaustive' # LSF refinement of encode_unit: 'hybrid', 'proxy' or 'exhaustive' (see _encode_frames)
LSF_HYBRID_TOP = 4       # 'hybrid': full searches for the 4 alternatives the proxy ranks best (+ their combination)
LSF_HYBRID_SLACK = 0.05  # ... among those within 5 % of the base error by the proxy
SEARCH_EXACT = True       # excitation search: every choice decided in float64 (_Coder.search; parallel == serial)
SEARCH_KAPPA = 64.0       # ... safety factor on the float32 rounding bound (measured errors reach 1/4.7 of it)
_SEARCH_STATS: Optional[Dict[str, int]] = None   # debugging: counts of the float64 re-decisions


class AdaptCancelled(VoiceForgeError):
    """Raised by :func:`adapt_voice`, :func:`encode_units` and :func:`replace_units` when their
    ``cancel`` callback (or threading.Event) says stop. Nothing has been changed by then: the
    input voice is never modified, and a partly built new voice is discarded."""


#: Every user-facing adaptation parameter with its range and a one-line help text (the GUI builds
#: its controls and tooltips from this table; ``type`` is 'float', 'bool' or 'int').
ADAPT_PARAMS: Dict[str, Dict[str, Any]] = {
    'strength': {'type': 'float', 'label': 'Strength', 'min': 0.0, 'max': 2.0, 'default': 1.0, 'unit': '',
                 'help': 'How far the whole voice moves toward your recordings: 0 = not at all, 1 = as measured, '
                         'up to 2 = exaggerated.'},
    'per_class': {'type': 'bool', 'label': 'Match each kind of sound', 'default': True,
                  'help': 'Also shift the spectrum of every vowel, nasal, fricative, ... class toward your '
                          'recordings (needs recordings at 16 kHz or more).'},
    'adapt_speed': {'type': 'bool', 'label': 'Match my speaking rate', 'default': True,
                    'help': 'Make the voice speak as fast or as slowly as you do in the recordings.'},
    'adapt_level': {'type': 'bool', 'label': 'Match my loudness', 'default': True,
                    'help': 'Make the voice as loud as your recordings (within -20..+10 dB).'},
    'replace_units': {'type': 'bool', 'label': 'Use my recordings as units', 'default': False,
                      'help': 'Cut your recordings into the engine\'s sound units and put them into the voice '
                              '(best with the guided prompts); the other units stay converted stock units.'},
    'blend': {'type': 'float', 'label': 'Blend', 'min': 0.0, 'max': 1.0, 'default': 1.0, 'unit': '',
              'help': 'For the units you recorded: 0 = the converted stock unit, 1 = your own recorded unit, '
                      'in between = their spectra and levels mixed.'},
    'quality_threshold': {'type': 'float', 'label': 'Quality threshold', 'min': 0.0, 'max': 1.0, 'default': 0.7,
                          'unit': '', 'help': 'Recorded units scoring below this are not used (the converted stock '
                                              'unit stays) and the report lists the prompts to record again.'},
    'noise_gate': {'type': 'bool', 'label': 'Reduce background noise', 'default': True,
                   'help': 'Lightly reduce steady background noise (fan, hiss) before your recordings are measured '
                           'per sound and cut into units; clean recordings pass unchanged.'},
    'smooth_joins': {'type': 'bool', 'label': 'Smooth the joins', 'default': True,
                     'help': 'Match the level, tilt and spectrum at the start and end of each recorded unit to the '
                             'stock unit it replaces, so the joins to neighbouring sounds are less audible.'},
    'check_transcripts': {'type': 'bool', 'label': 'Check the transcripts', 'default': True,
                          'help': 'Leave out a take that does not say its transcript (a misread or wrong sentence): '
                                  'it is not used per sound or as units, and the report says which one.'},
    'workers': {'type': 'int', 'label': 'Worker processes', 'min': 0, 'max': 32, 'default': 0, 'unit': '',
                'help': 'Processes that encode units in parallel; 0 = automatic (up to 8, fewer on small jobs), '
                        '1 = no extra processes.'},
}


def _inv(voice) -> Inventory:
    return voice if isinstance(voice, Inventory) else voice.inventory


# =============================================================================================
# progress, cancel, caches
# =============================================================================================
ProgressFn = Callable[[float, Optional[str]], Any]
CancelFn = Union[Callable[[], bool], Any]           # a callable returning True to stop, or a threading.Event


class _Progress:
    """Maps the fractions of one stage onto [lo, hi] of the caller's progress bar and checks the
    cancel request at every report. ``progress(fraction, message)`` may itself raise (the GUI's
    job.progress raises when the user cancelled); that propagates unchanged."""

    def __init__(self, progress: Optional[ProgressFn] = None, cancel: Optional[CancelFn] = None):
        self.cb = progress
        self.cancel = cancel
        self.lo, self.hi = 0.0, 1.0
        self.last = 0.0

    def cancelled(self) -> bool:
        c = self.cancel
        if c is None:
            return False
        if hasattr(c, 'is_set'):
            return bool(c.is_set())
        return bool(c())

    def check(self) -> None:
        if self.cancelled():
            raise AdaptCancelled('cancelled by the user')

    def stage(self, lo: float, hi: float, message: Optional[str] = None) -> None:
        self.lo, self.hi = float(lo), float(hi)
        self.report(0.0, message)

    def report(self, frac: float, message: Optional[str] = None) -> None:
        self.check()
        if self.cb is not None:
            f = self.lo + (self.hi - self.lo) * min(max(float(frac), 0.0), 1.0)
            f = max(f, self.last)
            self.last = f
            self.cb(f, message)
        self.check()


class _LRU:
    """A small thread-safe least-recently-used dictionary."""

    def __init__(self, n: int):
        self.n = int(n)
        self.d: 'OrderedDict[Any, Any]' = OrderedDict()
        self.lock = threading.Lock()

    def get(self, k: Any) -> Any:
        with self.lock:
            v = self.d.get(k)
            if v is not None:
                self.d.move_to_end(k)
            return v

    def put(self, k: Any, v: Any) -> None:
        with self.lock:
            self.d[k] = v
            self.d.move_to_end(k)
            while len(self.d) > self.n:
                self.d.popitem(last=False)

    def clear(self) -> None:
        with self.lock:
            self.d.clear()


_RENDERS = _LRU(96)          # (voice key, text) -> (pcm float64, segments)
_ANALYSES = _LRU(48)         # (signal hash, params) -> pulse marks of a whole recording
_UNITS = _LRU(4096)          # (span hash, codebooks, params) -> (Unit, decoded, info)


def clear_caches() -> None:
    """Forget the cached engine renders, recording analyses and encoded units (memory only; the
    render cache on disk, ``<work folder>/adapt_cache``, is kept)."""
    for c in (_RENDERS, _ANALYSES, _UNITS, _DESIGNS):
        c.clear()
    _STATS.clear()
    _CODERS.clear()


def _sha(*parts: Any) -> str:
    h = hashlib.sha1()
    for p in parts:
        if isinstance(p, np.ndarray):
            h.update(('%s%s' % (p.dtype, p.shape)).encode())
            h.update(np.ascontiguousarray(p).tobytes())
        elif isinstance(p, (bytes, bytearray)):
            h.update(bytes(p))
        else:
            h.update(repr(p).encode('utf-8', 'replace'))
        h.update(b'|')
    return h.hexdigest()


def _voice_key(voice: Any) -> str:
    """Content hash of everything the engine reads from a voice (its .vce streams and .cfg)."""
    st = voice.streams()
    cfg = voice.cfg_streams() if hasattr(voice, 'cfg_streams') else None
    parts: List[Any] = []
    for k in sorted(st):
        parts += [k, st[k]]
    for k in sorted(cfg or {}):
        parts += ['cfg:' + k, cfg[k]]
    return _sha(*parts)


def _codebook_sig(inv: Inventory) -> str:
    return _sha(inv.sample_rate, inv.lpc_order, inv.fft_size,
                *[cb.data for cb in inv.lsf_cb + inv.exc_cb_a + inv.exc_cb_b])


# =============================================================================================
# analysis
# =============================================================================================
@dataclass
class Analysis:
    """Result of :func:`analyze`. ``period`` are the signed frame lengths (> 0 voiced pitch period,
    < 0 unvoiced stretch) covering the whole signal, ``starts`` the frame start samples
    (n_frames + 1 values, the last is len(x)), ``marks`` the detected pulse positions and
    ``prior`` the voicing decision per frame: 1 voiced, 0 unvoiced, 2 undecided (tentatively
    voiced; :func:`encode_unit` decides it closed-loop). ``mark_prior`` is the decision per
    interval between consecutive marks and ``pulse_offset`` / ``unvoiced_len`` the framing
    parameters, so that :meth:`reframe` can place the frames again with another offset."""
    sample_rate: int
    x: np.ndarray
    period: np.ndarray
    starts: np.ndarray
    marks: np.ndarray
    prior: np.ndarray = field(default_factory=lambda: np.zeros(0, np.int8))
    f0_times: np.ndarray = field(default_factory=lambda: np.zeros(0))
    f0: np.ndarray = field(default_factory=lambda: np.zeros(0))
    mark_prior: np.ndarray = field(default_factory=lambda: np.zeros(0, np.int8))
    pulse_offset: int = PULSE_OFFSET
    unvoiced_len: int = 150

    @property
    def n_frames(self) -> int:
        return int(len(self.period))

    @property
    def voiced(self) -> np.ndarray:
        return self.period > 0

    def reframe(self, pulse_offset: int) -> 'Analysis':
        """The same pulse marks framed with another ``pulse_offset`` (samples before each pulse)."""
        per, st, pri = _frames_from_marks(len(self.x), self.marks, self.mark_prior, int(pulse_offset),
                                          self.unvoiced_len)
        return Analysis(self.sample_rate, self.x, per, st, self.marks, prior=pri, f0_times=self.f0_times,
                        f0=self.f0, mark_prior=self.mark_prior, pulse_offset=int(pulse_offset),
                        unvoiced_len=self.unvoiced_len)

    def slice(self, s: int, e: int) -> Tuple['Analysis', int, int]:
        """The frames between the frame boundaries nearest to samples ``s`` and ``e``, as an
        Analysis of that excerpt: (analysis, s', e'). A unit cut this way starts and ends on
        frame boundaries, so it holds whole pitch periods (no partial period at either end that
        would become a burst of noise)."""
        st = self.starts
        i0 = int(np.argmin(np.abs(st - int(s))))
        i1 = int(np.argmin(np.abs(st - int(e))))
        if i1 <= i0:
            i1 = min(i0 + 1, len(st) - 1)
            if i1 <= i0:
                i0 = max(0, i1 - 1)
        s2, e2 = int(st[i0]), int(st[i1])
        mk = self.marks[(self.marks >= s2) & (self.marks < e2)] - s2
        an = Analysis(self.sample_rate, self.x[s2:e2], self.period[i0:i1].copy(), st[i0:i1 + 1] - s2,
                      mk.astype(np.int64), prior=self.prior[i0:i1].copy(), pulse_offset=self.pulse_offset,
                      unvoiced_len=self.unvoiced_len)
        return an, s2, e2


FLOAT_INT16_PEAK = 16.0   # float input peaking above this is taken to be on the int16 scale (see prepare_signal)


def prepare_signal(pcm: np.ndarray, sr: int, rate: int = 22050, full_scale: Optional[float] = None) -> np.ndarray:
    """float64 mono on the int16 scale at ``rate``.

    ``full_scale`` is the input value that means 0 dBFS (1.0 for float WAV data, 32768 for int16
    samples, 2**31 for int32 PCM, ...); the signal is multiplied by 32768 / full_scale. Without it
    the dtype decides: integer samples are taken as int16 values (whatever the integer type);
    floating-point samples are full-scale 1.0 (the convention of
    :func:`voiceforge.wavio.read_wav`), also when they peak above 1.0 (an over-range float WAV;
    logged), unless the peak exceeds :data:`FLOAT_INT16_PEAK` (16 = +24 dBFS, which no float
    recording reaches, while int16-scale speech peaks in the hundreds or thousands): such input
    is already on the int16 scale, as are the decoders' and the engine bridge's float64 outputs.
    Pass ``full_scale`` explicitly to avoid the guess. (n, channels) is averaged; other rates are
    resampled with :func:`voiceforge.wavio.resample`. NaN / inf samples raise ValidationError."""
    x = np.asarray(pcm)
    if x.ndim not in (1, 2):
        raise ValidationError('audio must be (samples,) or (samples, channels), not shape %s' % (x.shape,))
    kind = x.dtype.kind
    if kind not in 'fiu':
        raise ValidationError('audio samples must be numbers, not %s' % x.dtype)
    xf = x.astype(np.float64)
    if xf.ndim == 2:
        xf = xf.mean(axis=1)
    if len(xf) and not np.all(np.isfinite(xf)):
        raise ValidationError('audio contains NaN or infinite samples')
    if full_scale is not None:
        if not (isinstance(full_scale, (int, float)) and math.isfinite(full_scale) and full_scale > 0):
            raise ValidationError('full_scale must be a positive number, not %r' % (full_scale,))
        xf = xf * (32768.0 / float(full_scale))
    elif kind == 'f':
        peak = float(np.max(np.abs(xf))) if len(xf) else 0.0
        if peak <= FLOAT_INT16_PEAK:
            if peak > 1.0 + 1e-9:
                log.warning('float audio peaks at %.2f (%.1f dB over full scale 1.0); taken as full-scale 1.0 '
                            '(pass full_scale= to override)', peak, 20 * math.log10(peak))
            xf = xf * 32768.0
    if int(sr) != int(rate):
        xf = wavio.resample(xf, int(sr), int(rate))
    return np.asarray(xf, np.float64)


def _lpc_analysis_rows(F: np.ndarray, order: int, sr: int) -> np.ndarray:
    """:func:`voiceforge.ms.inventory.lpc_analysis` of every row of ``F`` (Hamming window, 60 Hz
    Gaussian lag window, 1e-4 white-noise correction, Levinson-Durbin) -> A rows."""
    n, W = F.shape
    A_ = np.zeros((n, order + 1))
    A_[:, 0] = 1.0
    if n == 0 or W < order + 1:
        return A_
    w = F * np.hamming(W)[None, :]
    r = np.stack([np.einsum('ij,ij->i', w[:, :W - k], w[:, k:]) for k in range(order + 1)], axis=1)
    ok = r[:, 0] > 0
    r = r * np.exp(-0.5 * (2 * np.pi * 60.0 / sr * np.arange(order + 1)) ** 2)[None, :]
    r[:, 0] *= 1.0001
    err = np.where(ok, r[:, 0], 1.0)
    for i in range(1, order + 1):
        acc = r[:, i] + (np.einsum('nk,nk->n', A_[:, 1:i], r[:, i - 1:0:-1]) if i > 1 else 0.0)
        k = -acc / np.where(err != 0, err, 1e-30)
        A_[:, 1:i] = A_[:, 1:i] + k[:, None] * A_[:, i - 1:0:-1]
        A_[:, i] = k
        err = err * (1 - k * k)
    A_[~ok] = 0.0
    A_[~ok, 0] = 1.0
    return A_


def _residual_envelope(x: np.ndarray, sr: int, order: int = 20) -> np.ndarray:
    """Energy of the LPC residual (20 ms Hamming analysis every 5 ms, inverse filtering of each
    hop with its own A(z)), smoothed over 3 samples. All hops are analysed and filtered in one
    batch."""
    hop, win = int(0.005 * sr), int(0.02 * sr)
    n = len(x)
    e = np.zeros(n)
    if n == 0:
        return e
    starts = np.arange(0, n, hop)
    a0 = np.maximum(0, starts + hop // 2 - win // 2)
    lens = np.minimum(a0 + win, n) - a0
    A_ = np.zeros((len(starts), order + 1))
    A_[:, 0] = 1.0
    use = np.zeros(len(starts), bool)
    full = lens == win
    if full.any():
        idx = np.nonzero(full)[0]
        F = x[a0[idx][:, None] + np.arange(win)[None, :]]
        nz = np.any(F != 0, axis=1)
        A_[idx[nz]] = _lpc_analysis_rows(F[nz], order, sr)
        use[idx[nz]] = True
    for i in np.nonzero(~full)[0]:              # the last few hops: shorter windows, as before
        seg = x[a0[i]:a0[i] + lens[i]]
        if len(seg) >= order + 2 and np.any(seg):
            A_[i] = lpc_analysis(seg, order, sr)
            use[i] = True
    xp = np.concatenate([np.zeros(order), x])
    taps = order - np.arange(order + 1)
    for c0 in range(0, n, 65536):
        nn = np.arange(c0, min(c0 + 65536, n))
        h = nn // hop
        vals = np.einsum('nk,nk->n', xp[nn[:, None] + taps[None, :]], A_[h])
        e[nn] = np.where(use[h], vals, 0.0)
    env = e ** 2
    return np.convolve(env, [0.25, 0.5, 0.25], 'same')


def _dp_marks(env: np.ndarray, a: int, b: int, T: np.ndarray, lam: float = 4.0,
              cands: Optional[np.ndarray] = None) -> List[int]:
    """Pulse positions in [a, b): candidates linked by dynamic programming.

    The candidates are the local maxima of ``env`` (or the given positions ``cands``, e.g.
    zero-frequency-filter epochs). Each candidate's strength is its envelope value relative to
    the largest one within +-T (0..1), so a weak secondary peak cannot pay for the spacing
    penalty; the path maximises sum(strength) - lam * sum(((d - T)/T)^2) with successor distances
    d in [0.55 T, 1.7 T] and ends within the last 1.3 T of the run."""
    seg = env[a:b]
    if len(seg) < 3:
        return []
    if cands is None:
        pk = np.nonzero((seg[1:-1] >= seg[:-2]) & (seg[1:-1] > seg[2:]))[0] + 1
        if len(pk) == 0:
            return [a + int(np.argmax(seg))]
        pos = pk + a
    else:
        pos = np.unique(np.asarray(cands, np.int64))
        pos = pos[(pos >= a) & (pos < b)]
        if len(pos) == 0:
            return []
        # epochs exist only in voiced speech: link each run separately (a chain cannot bridge a
        # gap of more than 1.7 periods, and a single best chain would keep only one run)
        gap = np.nonzero(np.diff(pos) > 1.7 * T[pos[:-1]])[0]
        if len(gap):
            out: List[int] = []
            for r0, r1 in zip(np.concatenate([[0], gap + 1]), np.concatenate([gap + 1, [len(pos)]])):
                run = pos[r0:r1]
                if len(run) >= 2:
                    out += _dp_marks(env, int(run[0]), int(run[-1]) + 1, T, lam, cands=run)
            return out
    strength = np.empty(len(pos))
    for i, q in enumerate(pos):
        Ti = int(T[q])
        lo, hi = max(a, q - Ti), min(b, q + Ti + 1)
        strength[i] = env[q] / max(env[lo:hi].max(), 1e-30)
    keep = strength > 0.05
    pos, strength = pos[keep], strength[keep]
    n = len(pos)
    if n == 0:
        return []
    score = strength.copy()
    prev = np.full(n, -1)
    for i in range(n):
        Ti = T[pos[i]]
        js = np.nonzero((pos < pos[i] - 0.55 * Ti) & (pos > pos[i] - 1.7 * Ti))[0]
        if len(js):
            d = pos[i] - pos[js]
            cand = score[js] + strength[i] - lam * ((d - Ti) / Ti) ** 2
            k = int(np.argmax(cand))
            if cand[k] > score[i]:
                score[i], prev[i] = cand[k], js[k]
    tail = pos >= b - 1.3 * T[min(b - 1, len(T) - 1)]
    i = int(np.argmax(np.where(tail, score, -np.inf))) if tail.any() else int(np.argmax(score))
    out = []
    while i >= 0:
        out.append(int(pos[i]))
        i = int(prev[i])
    return out[::-1]


def _dp_chains(env: np.ndarray, T: np.ndarray, cands: np.ndarray, lam: float = 4.0,
               restart: float = 1.5) -> List[int]:
    """Pulse marks from candidate positions (zero-frequency-filter epochs) by dynamic programming
    that may consist of several chains: like :func:`_dp_marks` (strength relative to the
    envelope's maximum within +-T, spacing penalty lam ((d - T)/T)^2 for successors d in
    [0.55 T, 1.7 T]), but a candidate may also start a new chain after any earlier chain end
    that is at least 0.55 T before it, at the cost ``restart``. A missed epoch or a jump of the
    period guide therefore only breaks the chain there instead of discarding everything before
    it, and the best total over all candidates is kept."""
    pos = np.unique(np.asarray(cands, np.int64))
    n = len(pos)
    if n == 0:
        return []
    N = len(env)
    strength = np.empty(n)
    for i, q in enumerate(pos):
        Ti = int(T[q])
        lo, hi = max(0, q - Ti), min(N, q + Ti + 1)
        strength[i] = env[q] / max(env[lo:hi].max(), 1e-30)
    keep = strength > 0.05
    pos, strength = pos[keep], strength[keep]
    n = len(pos)
    if n == 0:
        return []
    score = np.empty(n)
    prev = np.full(n, -1)
    pref_best = np.full(n, -np.inf)          # best score among candidates 0..i
    pref_arg = np.full(n, -1)
    j_ptr = -1                               # last candidate at least 0.55 T before the current one
    for i in range(n):
        Ti = float(T[pos[i]])
        best, arg = strength[i], -1          # first chain: no predecessor
        while j_ptr + 1 < i and pos[j_ptr + 1] <= pos[i] - 0.55 * Ti:
            j_ptr += 1
        if j_ptr >= 0 and pref_best[j_ptr] - restart + strength[i] > best:
            best, arg = pref_best[j_ptr] - restart + strength[i], int(pref_arg[j_ptr])
        js = np.nonzero((pos < pos[i] - 0.55 * Ti) & (pos > pos[i] - 1.7 * Ti))[0]
        if len(js):
            d = pos[i] - pos[js]
            cand = score[js] + strength[i] - lam * ((d - Ti) / Ti) ** 2
            k = int(np.argmax(cand))
            if cand[k] > best:
                best, arg = cand[k], int(js[k])
        score[i], prev[i] = best, arg
        if i == 0 or score[i] > pref_best[i - 1]:
            pref_best[i], pref_arg[i] = score[i], i
        else:
            pref_best[i], pref_arg[i] = pref_best[i - 1], pref_arg[i - 1]
    i = int(np.argmax(score))
    out = []
    while i >= 0:
        out.append(int(pos[i]))
        i = int(prev[i])
    return out[::-1]


def _envelope_periods(env: np.ndarray, sr: int, fmin: float, fmax: float, hop: int) -> np.ndarray:
    """Period (samples) of the pulse train in the residual envelope every ``hop`` samples: the
    largest normalised autocorrelation peak of sqrt(env) over a 2.5-period window (all windows
    in one batched FFT)."""
    tmin, tmax = int(sr / fmax), int(sr / fmin)
    W = int(2.5 * tmax)
    y = np.sqrt(env)
    n = len(env)
    centres = np.arange(0, n, hop)
    if len(centres) == 0:
        return np.zeros(0)
    lo_all = np.maximum(0, centres - W // 2)
    hi_all = np.minimum(n, centres + W // 2)
    out = np.zeros(len(centres))
    nfft = 1 << int(np.ceil(np.log2(2 * W)))
    for b0 in range(0, len(centres), 512):            # blocks keep the FFT buffers small on long recordings
        lo, hi = lo_all[b0:b0 + 512], hi_all[b0:b0 + 512]
        lens = hi - lo
        F = np.zeros((len(lo), W))
        for i in range(len(lo)):
            F[i, :lens[i]] = y[lo[i]:hi[i]]
        mean = F.sum(1) / np.maximum(lens, 1)
        mask = np.arange(W)[None, :] < lens[:, None]
        F = np.where(mask, F - mean[:, None], 0.0)
        X = np.fft.rfft(F, nfft, axis=1)
        r = np.fft.irfft(X.real ** 2 + X.imag ** 2, nfft, axis=1)[:, :W]
        for i in range(len(lo)):
            L = int(lens[i])
            r0 = r[i, 0]
            if L < 2 * tmin + 2 or r0 <= 1e-12 * max(1.0, float(np.max(np.abs(F[i])) ** 2)):
                continue
            hi_l = min(tmax, L - 1)
            if hi_l <= tmin:
                continue
            rr = r[i, :L] / r0
            lag = tmin + int(np.argmax(rr[tmin:hi_l]))
            out[b0 + i] = float(lag) if rr[lag] > 0.2 else 0.0
    return out


def _ncc(x: np.ndarray, a: int, b: int, c: int) -> float:
    """Normalised correlation of x[a:b] with the same-length stretch starting at c."""
    L = b - a
    if L <= 0 or c < 0 or c + L > len(x):
        return 0.0
    p, q = x[a:b], x[c:c + L]
    den = math.sqrt(float(p @ p) * float(q @ q))
    return float(p @ q) / den if den > 0 else 0.0


def _pulse_marks(x: np.ndarray, rate: int, fmin: float, fmax: float, order: int, min_corr: float,
                 period_range: Optional[Tuple[float, float]], marks: str,
                 epochs: Optional[np.ndarray]) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Steps 1-3 of :func:`analyze`: (pulse marks, voicing per mark interval, YIN times, YIN F0)."""
    n = len(x)
    yf_lo, yf_hi = fmin, fmax
    if period_range is not None:                 # a looser YIN threshold needs a bounded search:
        yf_lo = max(fmin, rate / float(period_range[1]))    # F1 ringing gives CMNDF dips at T/2, T/3
        yf_hi = min(fmax, rate / float(period_range[0]))
    t, f0 = A.f0_track(x, rate, fmin=yf_lo, fmax=yf_hi, hop_s=0.005, win_s=0.025, threshold=0.35,
                       silence_db=-45.0)
    env = _residual_envelope(x, rate, order)
    hop = int(0.005 * rate)
    te = _envelope_periods(env, rate, fmin, fmax, hop)
    grid = np.arange(n)
    ty = np.where(f0 > 0, rate / np.maximum(f0, 1.0), 0.0)
    ty_s = ty[np.clip(np.round((grid / rate - (t[0] if len(t) else 0)) / (hop / rate)).astype(int), 0, max(len(ty) - 1, 0))] \
        if len(ty) else np.zeros(n)
    te_s = te[np.clip(grid // hop, 0, len(te) - 1)]
    if period_range is None:
        if np.any(f0 > 0):
            med = rate / float(np.median(f0[f0 > 0]))
            period_range = (max(rate / fmax, 0.5 * med), min(rate / fmin, 2.0 * med))
        else:
            period_range = (rate / fmax, rate / fmin)
    lmin, lmax = float(period_range[0]), float(period_range[1])
    te_s = np.where((te_s >= lmin) & (te_s <= lmax), te_s, 0.0)
    T = np.where(ty_s > 0, ty_s, te_s)
    fallback = np.median(T[T > 0]) if np.any(T > 0) else math.sqrt(lmin * lmax)
    T = np.where(T > 0, T, fallback)
    mode = marks
    if mode == 'auto':
        mode = 'zff' if (epochs is not None or n >= int(ZFF_MIN_SECONDS * rate)) else 'residual'
    mk: List[int] = []
    if mode == 'zff':
        if epochs is None:
            hint = 1.0 / float(np.median(f0[f0 > 0])) if np.count_nonzero(f0 > 0) >= 3 else None
            ep = A.zff_epochs(x, rate, period_s=hint, min_strength=0.0)['epochs']
        else:
            ep = np.asarray(epochs, np.int64)
        ep = ep[(ep >= 0) & (ep < n)]
        # the zero crossing and the excitation peak need not coincide: how far apart they are
        # depends on the voice's pulse shape (Mary +11, Mike -5, Sam -47 samples), but it is the
        # same all through a take, so the median distance to the residual-energy peak within half
        # a period is taken off first
        vq = ep[ty_s[ep] > 0] if len(ep) else ep
        if len(vq) >= 8:
            offs = []
            for q in vq:
                hh = int(0.5 * T[q])
                if q - hh >= 0 and q + hh < n:
                    offs.append(int(np.argmax(env[q - hh:q + hh])) - hh)
            if len(offs) >= 8:
                ep = np.clip(ep + int(np.median(offs)), 0, n - 1)
        ref = np.empty(len(ep), np.int64)
        for i, q in enumerate(ep):           # move each epoch onto the residual-energy peak next to it
            w = max(2, int(0.12 * T[q]))
            lo, hi = max(0, q - w), min(n, q + w + 1)
            ref[i] = lo + int(np.argmax(env[lo:hi]))
        # link the epochs inside each voiced region (YIN, widened by a period on both sides): the
        # zero-frequency filter crosses zero once per period there, and nowhere else is linked
        vm = ty_s > 0
        if vm.any():
            dil = int(np.median(ty_s[vm]))
            edges = np.flatnonzero(np.diff(np.concatenate([[0], vm.astype(np.int8), [0]])))
            regions = []
            for r0, r1 in zip(edges[0::2], edges[1::2]):
                r0, r1 = max(0, r0 - dil), min(n, r1 + dil)
                if regions and r0 <= regions[-1][1]:
                    regions[-1] = (regions[-1][0], r1)
                else:
                    regions.append((r0, r1))
            inside = np.zeros(n, bool)
            for r0, r1 in regions:
                inside[r0:r1] = True
            run = ref[inside[ref]]
            if len(run) >= 2:
                mk = _dp_chains(env, T, run)
        if len(mk) < 2:
            mk = _dp_marks(env, 0, n, T)
    elif mode == 'residual':
        mk = _dp_marks(env, 0, n, T)
    else:
        raise ValidationError("marks must be 'auto', 'zff' or 'residual', not %r" % (marks,))
    frame_db = 10 * np.log10(np.convolve(x * x, np.ones(256) / 256, 'same') + 1e-9)
    loud = frame_db > frame_db.max() - 45.0
    pri: List[int] = []                          # per period between marks: 1 voiced / 0 unvoiced / 2 undecided
    for i in range(len(mk) - 1):
        a0, b0 = mk[i], mk[i + 1]
        L = b0 - a0
        c = (a0 + b0) // 2
        c_prev = _ncc(x, a0, b0, mk[i - 1]) if i > 0 and a0 - mk[i - 1] >= 0.6 * L else 0.0
        corr = max(c_prev, _ncc(x, a0, b0, b0))
        if L < lmin or L > lmax or not loud[c] or corr < 0.2:
            pri.append(0)
        elif ty_s[c] > 0 and abs(L / ty_s[c] - 1) < 0.35 and corr >= min_corr:
            pri.append(1)
        else:
            pri.append(2)
    return np.array(mk, np.int64), np.array(pri, np.int8), t, f0


def _frames_from_marks(n: int, mk: np.ndarray, pri: np.ndarray, pulse_offset: int,
                       unvoiced_len: int) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Step 4 of :func:`analyze`: (signed frame lengths, frame starts, per-frame prior)."""
    bounds: List[int] = [0]
    flags: List[int] = []
    mk = [int(m) for m in mk]
    pri_l = [int(q) for q in pri]

    def add_unvoiced(a0: int, b0: int) -> None:
        L = b0 - a0
        if L <= 0:
            return
        k = max(1, int(round(L / unvoiced_len)))
        for e in np.round(np.linspace(a0, b0, k + 1)).astype(int)[1:]:
            if e > bounds[-1]:
                bounds.append(int(e))
                flags.append(0)

    i = 0
    while i < len(pri_l):
        if pri_l[i] == 0:
            i += 1
            continue
        j = i
        while j < len(pri_l) and pri_l[j] != 0:
            j += 1
        starts = [m - pulse_offset for m in mk[i:j + 1]]
        keep_pri = pri_l[i:j]
        sel = [(s0, q) for s0, q in zip(starts, keep_pri + [None]) if s0 >= bounds[-1]]
        if len(sel) >= 2:
            add_unvoiced(bounds[-1], sel[0][0])
            if sel[0][0] > bounds[-1]:
                bounds.append(sel[0][0])
                flags.append(0)
            for (s0, q), (s1, _) in zip(sel, sel[1:]):
                bounds.append(min(s1, n))
                flags.append(q if q is not None else 2)
        i = j
    add_unvoiced(bounds[-1], n)
    if bounds[-1] != n:
        bounds.append(n)
        flags.append(0)
    B = np.array(bounds)
    L = np.diff(B)
    keep = L > 0
    F = np.array(flags, np.int8)[keep]
    L = L[keep]
    F = np.where(L >= 16, F, 0).astype(np.int8)
    per = np.where(F > 0, L, -L).astype(np.int32)
    starts_arr = np.concatenate([[0], np.cumsum(L)]).astype(np.int64)
    return per, starts_arr, F


def analyze(pcm: np.ndarray, sr: int, rate: int = 22050, unvoiced_len: int = 150, fmin: float = 45.0,
            fmax: float = 500.0, pulse_offset: int = PULSE_OFFSET, order: int = 20,
            min_corr: float = 0.45, period_range: Optional[Tuple[float, float]] = None,
            full_scale: Optional[float] = None, marks: str = 'auto',
            epochs: Optional[np.ndarray] = None) -> Analysis:
    """Pitch-synchronous segmentation of a waveform into decoder frames (see the module doc).

    1. Period guide T(n): the YIN track where it is voiced, else the pulse-train period of the
       LPC residual envelope (:func:`_envelope_periods`; YIN needs about two periods of context and
       misses the voiced edges of short snippets).
    2. Pulse candidates, linked over the whole signal by dynamic programming
       (:func:`_dp_marks`). ``marks``: 'zff' = zero-frequency-filter epochs
       (:func:`voiceforge.ms.analysis.zff_epochs`; or the given ``epochs``) each moved onto the
       residual-energy peak within 12 % of a period; 'residual' = the residual-energy peaks;
       'auto' (default) = 'zff' for signals of :data:`ZFF_MIN_SECONDS` or more (or when
       ``epochs`` are given), else 'residual'. Measured (docs/VOICE_DESIGN.md section 7.3): on
       whole takes the zero-frequency-filter marks cover 1.5-3.5 x more of the voiced speech and
       the units cut from them code far better; on isolated stock units of 0.25 s or more the
       residual peaks give 4-5 dB more (zero-frequency filtering needs context on both sides).
    3. A period between two marks is voiced when its waveform correlates with the neighbouring
       period (normalised correlation >= ``min_corr``) and it is not silent; voiced frames start
       ``pulse_offset`` samples before their pulse.
    4. Everything else is cut into unvoiced frames of about ``unvoiced_len`` samples (the stock
       voices use their median unvoiced length, Sam 191 / Mary 113 / Mike 153;
       :func:`encode_unit` passes the voice's own).

    ``period_range`` (samples) bounds the voiced periods and the YIN search; default: half to
    twice the YIN median period of the signal, else sr/fmax..sr/fmin. The bound matters: a
    pulse every 50 samples fits noise well (closed-loop voicing), and without it YIN at this
    threshold locks onto T/3 of Mike's 140 Hz units (strong F1 ringing near 400 Hz).

    ``full_scale``: see :func:`prepare_signal`.

    Returns an :class:`Analysis` whose frames cover the signal exactly."""
    x = prepare_signal(pcm, sr, rate, full_scale)
    n = len(x)
    if n == 0:
        raise ValidationError('empty signal')
    mk, pri, t, f0 = _pulse_marks(x, rate, fmin, fmax, order, min_corr, period_range, marks, epochs)
    per, st, F = _frames_from_marks(n, mk, pri, int(pulse_offset), int(unvoiced_len))
    return Analysis(rate, x, per, st, mk, prior=F, f0_times=t, f0=f0, mark_prior=pri,
                    pulse_offset=int(pulse_offset), unvoiced_len=int(unvoiced_len))


def analysis_from_periods(pcm: np.ndarray, sr: int, period: Sequence[int], rate: int = 22050,
                          full_scale: Optional[float] = None) -> Analysis:
    """An :class:`Analysis` with given signed frame lengths (e.g. a stock unit's own periods)."""
    x = prepare_signal(pcm, sr, rate, full_scale)
    per = np.asarray(period, np.int32)
    st = np.concatenate([[0], np.cumsum(np.abs(per.astype(np.int64)))])
    if st[-1] != len(x):
        raise ValidationError('periods cover %d samples, the signal has %d' % (st[-1], len(x)))
    return Analysis(rate, x, per, st, st[:-1][per > 0], prior=(per > 0).astype(np.int8))


# =============================================================================================
# closed-loop encoder
# =============================================================================================
def _lsf_to_lpc_rows(L: np.ndarray) -> np.ndarray:
    """:func:`voiceforge.ms.inventory.lsf_to_lpc` of every row of ``L`` (frames, p) at once
    (A = (P+Q)/2 with P, Q built from second-order sections; rows are sorted first, as the engine
    sorts a vector that is not increasing, 0x63688708)."""
    w = np.sort(np.atleast_2d(np.asarray(L, np.float64)), axis=1)
    n, p = w.shape
    c = -2.0 * np.cos(2 * np.pi * w)
    P = np.ones((n, 1))
    Q = np.ones((n, 1))
    for i in range(p):
        R = P if i % 2 == 0 else Q
        out = np.zeros((n, R.shape[1] + 2))
        out[:, :-2] += R
        out[:, 1:-1] += c[:, i:i + 1] * R
        out[:, 2:] += R
        if i % 2 == 0:
            P = out
        else:
            Q = out
    if p % 2 == 0:
        P = np.concatenate([P, np.zeros((n, 1))], axis=1) + np.concatenate([np.zeros((n, 1)), P], axis=1)
        Q = np.concatenate([Q, np.zeros((n, 1))], axis=1) - np.concatenate([np.zeros((n, 1)), Q], axis=1)
    else:
        Q2 = np.zeros((n, Q.shape[1] + 2))
        Q2[:, :-2] += Q
        Q2[:, 2:] -= Q
        Q = Q2
    return (0.5 * (P + Q))[:, :p + 1]


def _lpc_to_lsf_rows(Arows: np.ndarray) -> np.ndarray:
    """Ascending LSFs of many A(z) (grid search of the P/Q zeros, transform.lpc_to_lsf_batch);
    a row whose roots cannot be found gets evenly spread LSFs (a flat filter)."""
    from .transform import lpc_to_lsf_batch
    Arows = np.atleast_2d(np.asarray(Arows, np.float64))
    p = Arows.shape[1] - 1
    try:
        return lpc_to_lsf_batch(Arows)
    except ValueError:
        out = np.zeros((len(Arows), p))
        for i, a in enumerate(Arows):
            try:
                out[i] = lpc_to_lsf(a)
            except ValueError:
                out[i] = np.linspace(0.01, 0.49, p)
        return out


class _Coder:
    """Per-inventory precomputation (codebooks as float64, column maps, fold bases) and the
    batched closed-loop search."""

    def __init__(self, inv: Inventory):
        self.inv = inv
        self.N = inv.fft_size
        self.p = inv.lpc_order
        self.noise8 = noise_table(inv.sample_rate)
        self.noise = self.noise8.astype(np.float64)
        N = self.N
        n = np.arange(N)
        k = np.arange(N // 2 + 1)
        cosb = (2.0 / N) * np.cos(2 * np.pi * np.outer(n, k) / N)
        sinb = -(2.0 / N) * np.sin(2 * np.pi * np.outer(n, k) / N)
        B = np.zeros((N, N))
        B[:, 1:N // 2] = cosb[:, 1:N // 2]
        for kk in range(1, N // 2):
            B[:, N - kk] = sinb[:, kk]
        self.B = B                                   # packed spectrum S -> IFFT samples (N x N)
        self.sets: Dict[str, Tuple[List[np.ndarray], List[np.ndarray]]] = {}
        for key, cbs in (('A', inv.exc_cb_a), ('B', inv.exc_cb_b)):
            cols, pos = [], 1
            for cb in cbs:
                h = cb.dim // 2
                cols.append(np.concatenate([np.arange(pos, pos + h), np.arange(N - pos - h + 1, N - pos + 1)]))
                pos += h
            self.sets[key] = ([cb.data.astype(np.float64) for cb in cbs], cols)
        self._fold: Dict[int, np.ndarray] = {}
        self._waves = _LRU(4)
        self._folded = _LRU(48)              # (set, L) -> folded entry waveforms (about 1.3 MB each)
        self.lsf_cb = [cb.data.astype(np.float64) for cb in inv.lsf_cb]
        self.lsf_pos = np.cumsum([0] + [c.shape[1] for c in self.lsf_cb])

    def fold(self, L: int) -> np.ndarray:
        """(L x N) map packed spectrum -> folded period (0x6368864b)."""
        G = self._fold.get(L)
        if G is None:
            N = self.N
            m = min(N // 2, L)
            G = np.zeros((L, N))
            G[:m] += self.B[:m]
            G[L - m:] += self.B[N - m:]
            if len(self._fold) > 512:
                self._fold.clear()
            self._fold[L] = G
        return G

    @staticmethod
    def impulse(a: np.ndarray, L: int) -> np.ndarray:
        """First L samples of the impulse response of 1/A(z) (FFT of 4 x the next power of two;
        the minimum-phase response has decayed far below float32 precision by then)."""
        return _Coder.impulses(np.asarray(a)[None, :], L)[0]

    @staticmethod
    def impulses(a: np.ndarray, L: int) -> np.ndarray:
        """First L samples of the impulse responses of 1/A(z) for every row of ``a`` (B, p+1).

        The fast way is an inverse FFT of 1/A (4 x the next power of two). That is exact only when
        the response has died out within the FFT: a pole on or outside the unit circle (float32
        coefficients can put one there) or a very sharp resonance wraps around and the result is
        wrong. Each row is therefore checked against the recursion h[n] = d[n] - sum a_k h[n-k],
        and the rows that do not satisfy it are computed by the recursion itself (as the decoder,
        0x636712d5, runs the filter)."""
        a = np.atleast_2d(a)
        n = 1 << int(np.ceil(np.log2(max(4 * L, 2048))))
        h = np.fft.irfft(1.0 / np.fft.rfft(a, n, axis=1), n, axis=1)[:, :L]
        p = a.shape[1] - 1
        res = h.copy()
        for k in range(1, min(p, L - 1) + 1):
            res[:, k:] += a[:, k:k + 1] * h[:, :L - k]
        res[:, 0] -= 1.0
        bad = np.nonzero(np.max(np.abs(res), axis=1) > 1e-9 * np.maximum(1.0, np.max(np.abs(h), axis=1)))[0]
        if len(bad):
            ab = a[bad]
            hb = np.zeros((len(bad), L))
            for t in range(L):
                k = min(p, t)
                acc = (1.0 if t == 0 else 0.0) - (np.einsum('bk,bk->b', ab[:, 1:k + 1], hb[:, t - 1::-1][:, :k])
                                                  if k else 0.0)
                hb[:, t] = acc
            h[bad] = hb
        return h

    @staticmethod
    def zir_input(a: np.ndarray, mem: np.ndarray) -> np.ndarray:
        """Equivalent input u (B, p) whose response through 1/A(z) is the zero-input response from
        the past outputs ``mem`` (mem[k-1] = y[n-k]): u[n] = -sum_{k>n} a_k y[n-k], n < p."""
        a = np.atleast_2d(a)
        p = a.shape[1] - 1
        Mm = np.zeros((p, p))
        for n0 in range(p):
            Mm[n0, n0:] = mem[:p - n0]             # column k-1 (k = n0+1..p) holds mem[k-n0-1]
        return -(a[:, 1:] @ Mm.T)

    @staticmethod
    def zir(a: np.ndarray, mem: np.ndarray, L: int, h: np.ndarray) -> np.ndarray:
        """Zero-input response of 1/A(z) from the past outputs mem (one filter)."""
        u = _Coder.zir_input(a, mem)[0]
        return np.convolve(u, h)[:L]

    @staticmethod
    def filt_matrix(h: np.ndarray, L: int) -> np.ndarray:
        idx = np.arange(L)[:, None] - np.arange(L)[None, :]
        return np.where(idx >= 0, h[np.clip(idx, 0, L - 1)], 0.0)

    @staticmethod
    def filt_matrices(h: np.ndarray) -> np.ndarray:
        """Lower-triangular Toeplitz filter matrices (B, L, L) from impulse responses (B, L):
        H[i, j] = h[i - j] (0 above the diagonal), a strided view of the zero-padded responses."""
        Bn, L = h.shape
        hp = np.concatenate([np.zeros((Bn, L - 1)), h], axis=1)
        return np.lib.stride_tricks.sliding_window_view(hp, L, axis=1)[:, :, ::-1]

    def lsf_vector(self, idx: Sequence[int]) -> np.ndarray:
        return np.concatenate([self.lsf_cb[k][int(i)] for k, i in enumerate(idx)])

    def lsf_vectors(self, idx: np.ndarray) -> np.ndarray:
        idx = np.atleast_2d(idx)
        return np.concatenate([self.lsf_cb[k][idx[:, k]] for k in range(len(self.lsf_cb))], axis=1)

    def lpcs(self, idx: np.ndarray) -> np.ndarray:
        """A(z) rows of the quantised LSF vectors ``idx`` (B, K), rounded to float32 as the
        decoder stores them."""
        return _lsf_to_lpc_rows(self.lsf_vectors(idx)).astype(np.float32).astype(np.float64)

    def quantize(self, lsf: np.ndarray, top: int = 1) -> List[np.ndarray]:
        out, pos = [], 0
        for cb in self.lsf_cb:
            seg = lsf[pos:pos + cb.shape[1]]
            d = ((cb - seg) ** 2).sum(1)
            out.append(np.argsort(d)[:top])
            pos += cb.shape[1]
        return out

    def quantize_rows(self, lsf: np.ndarray, top: int = 1) -> np.ndarray:
        """The ``top`` nearest entries per split for every row: (rows, splits, top) indices."""
        lsf = np.atleast_2d(lsf)
        out = np.zeros((len(lsf), len(self.lsf_cb), top), np.int64)
        for k, cb in enumerate(self.lsf_cb):
            seg = lsf[:, self.lsf_pos[k]:self.lsf_pos[k + 1]]
            d = ((seg[:, None, :] - cb[None]) ** 2).sum(-1)
            out[:, k] = np.argsort(d, axis=1)[:, :top]
        return out

    def _full(self, key: str) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Every entry of set ``key`` as its full N-sample inverse FFT at gain 1: (float32 rows,
        offsets per codebook, float64 rows)."""
        hit = self._waves.get(key)
        if hit is None:
            data, cols = self.sets[key]
            full64 = np.concatenate([C @ self.B[:, c].T for C, c in zip(data, cols)])
            offs = np.cumsum([0] + [C.shape[0] for C in data])
            hit = (full64.astype(np.float32), offs, full64)
            self._waves.put(key, hit)
        return hit

    def entry_rows64(self, key: str, L: int, rows: np.ndarray) -> np.ndarray:
        """Entries ``rows`` of set ``key`` folded into L samples, in float64 (len(rows), L)."""
        full64 = self._full(key)[2]
        N = self.N
        m = min(N // 2, L)
        R = full64[np.asarray(rows, np.int64)]
        out = np.zeros((len(R), L))
        out[:, :m] = R[:, :m]
        out[:, L - m:] += R[:, N - m:]
        return out

    def entry_waves(self, key: str, L: int) -> Tuple[np.ndarray, np.ndarray]:
        """Every codebook entry of set ``key`` as a folded period of length L at gain 1, before the
        filter: (n_entries_total, L) float32, rows split by codebook at the returned offsets. The
        entries' full N-sample inverse FFTs are computed once per set; folding them (0x6368864b)
        is a copy and an add."""
        full, offs = self._full(key)[:2]
        E = self._folded.get((key, int(L)))
        if E is None:
            N = self.N
            m = min(N // 2, L)
            E = np.zeros((full.shape[0], L), np.float32)
            E[:, :m] = full[:, :m]
            E[:, L - m:] += full[:, N - m:]
            self._folded.put((key, int(L)), E)
        return E, offs

    def search(self, Y: np.ndarray, offs: np.ndarray, t: np.ndarray, z0: np.ndarray, passes: int = 2,
               exact: Optional[Tuple[np.ndarray, str]] = None) -> np.ndarray:
        """Excitation codes for one voiced frame and every candidate filter at once.

        ``Y`` (B, n_entries, L) float32 = each entry's filtered (zero-state) output per candidate,
        ``t`` (B, L) the targets, ``z0`` (B, L) the filtered running set-B spectrum (zeros for
        set A). Coordinate descent over the codebooks maximises (t.v)^2 / (v.v), the energy
        explained with the optimal gain, for the summed output v = z0 + sum_k Y_k[code_k]: a
        greedy start, then up to ``passes`` improvement passes. Returns codes (B, K).

        ``exact`` = (h (B, L) float64 impulse responses, set key): every choice is then made in
        float64. The float32 scores only narrow each choice down to the entries that could be the
        best within a bound on their rounding error (:data:`SEARCH_KAPPA`); when more than one
        is left, their scores are computed again in float64 from the impulse response and the
        float64 entry waveforms, and the best of those is taken. The float32 matrix products
        round differently with the number of BLAS threads (several in this process, one in a
        worker process), so without this a near-tie could go either way and parallel and serial
        encodes would differ in a few frames; with it they are identical."""
        Bn = Y.shape[0]
        rows = np.arange(Bn)
        K = len(offs) - 1
        L = Y.shape[2]
        t32 = t.astype(np.float32)
        Ys = [Y[:, offs[k]:offs[k + 1], :] for k in range(K)]
        tY = [np.matmul(Yk, t32[:, :, None])[:, :, 0] for Yk in Ys]
        YY = [np.einsum('bnl,bnl->bn', Yk, Yk) for Yk in Ys]
        v = z0.astype(np.float32).copy()
        codes = np.zeros((Bn, K), np.int64)
        have = np.zeros(K, bool)                     # splits whose code is in v
        if exact is not None:
            h64, key = exact
            full64 = self._full(key)[2]
            N = self.N
            m = min(N // 2, L)
            t64 = np.asarray(t, np.float64)
            z64 = np.asarray(z0, np.float64)
            cb = (SEARCH_KAPPA * math.sqrt(L) * 2.0 ** -24 * (t64 * t64).sum(1)).astype(np.float32)
            c2 = np.float32(SEARCH_KAPPA / 4.0 * 2.0 ** -24)
            yb = [cb[:, None] * np.sqrt(np.maximum(y, 0.0)) for y in YY]     # tol x t.t x |y_j|
            stats = _SEARCH_STATS

        def exact_pick(b: int, k: int, J: np.ndarray) -> int:
            # the frame's pulse with every other split's current code plus candidate j, in
            # float64: the entries' full inverse FFTs summed, folded into L samples (linear, so
            # once per candidate) and filtered by the frame's impulse response (the matrix H)
            ks = [kk for kk in range(K) if have[kk] and kk != k]
            base = full64[[int(offs[kk] + codes[b, kk]) for kk in ks]].sum(0) if ks else np.zeros(N)
            best_j, best_s = int(J[0]), -np.inf
            for j in J:
                full = base + full64[int(offs[k] + j)]
                w = np.zeros(L)
                w[:m] = full[:m]
                w[L - m:] += full[N - m:]
                vt = z64[b] + np.convolve(w, h64[b])[:L]
                nm = float(np.dot(vt, t64[b]))
                sc_j = nm * abs(nm) / max(float(np.dot(vt, vt)), 1e-300)
                if sc_j > best_s:
                    best_j, best_s = int(j), sc_j
            return best_j

        def pick(k: int, v: np.ndarray) -> np.ndarray:
            tv = np.einsum('bl,bl->b', t32, v)
            vv = np.einsum('bl,bl->b', v, v)
            vY = np.matmul(Ys[k], v[:, :, None])[:, :, 0]
            num = tv[:, None] + tY[k]
            den = vv[:, None] + 2.0 * vY + YY[k]
            sq = np.sqrt(np.maximum(den, 1e-30))
            sc = num * np.abs(num) / (sq * sq)       # signed: anti-correlated entries score below 0
            best = np.argmax(sc, axis=1)
            if exact is None:
                return best
            # rounding bound of each float32 score (SEARCH_KAPPA): the part that follows the
            # entry's own output (|y_j| / |v + y_j| of t.t) plus the rounding of the score itself
            bnd = yb[k] / sq + c2 * np.abs(sc)
            lo = sc[rows, best] - bnd[rows, best]
            cand = sc + bnd >= lo[:, None]
            multi = np.nonzero(np.count_nonzero(cand, axis=1) > 1)[0]
            if stats is not None:
                stats['picks'] += Bn
                stats['multi'] += len(multi)
                stats['cands'] += int(np.count_nonzero(cand))
            for b in multi:
                best[b] = exact_pick(int(b), k, np.nonzero(cand[b])[0])
            return best
        for k in range(K):
            codes[:, k] = pick(k, v)
            v = v + Ys[k][rows, codes[:, k]]
            have[k] = True
        for _ in range(passes):
            changed = False
            for k in range(K):
                v = v - Ys[k][rows, codes[:, k]]
                j = pick(k, v)
                changed |= bool(np.any(j != codes[:, k]))
                codes[:, k] = j
                v = v + Ys[k][rows, j]
            if not changed:
                break
        return codes

    def spectrum(self, key: str, codes: Sequence[int], S_prev: Optional[np.ndarray]) -> np.ndarray:
        """The decoder's packed spectrum after this frame (set B adds to ``S_prev``)."""
        data, cols = self.sets[key]
        S = np.zeros(self.N) if (S_prev is None or key == 'A') else S_prev.copy()
        for C, c, j in zip(data, cols, codes):
            S[c] += C[int(j)]
        return S

    def filters(self, idx_sets: np.ndarray, L: int, mem: np.ndarray, tgt: np.ndarray) -> Dict[str, np.ndarray]:
        """For LSF index sets (B, K): A(z), impulse responses, filter matrices, zero-input responses
        from ``mem`` and the targets ``tgt`` - zir."""
        a = self.lpcs(idx_sets)
        h = self.impulses(a, L)
        u = self.zir_input(a, mem)
        zir = np.zeros((len(a), L))
        for n0 in range(min(self.p, L)):          # zir = sum_n0 u[n0] h[n - n0]
            zir[:, n0:] += u[:, n0:n0 + 1] * h[:, :L - n0]
        H = self.filt_matrices(h)
        return {'a': a, 'h': h, 'H': H, 'zir': zir, 't': tgt[None, :] - zir}

    @staticmethod
    def gain_fit(t: np.ndarray, v: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """Least-squares gains (at least 1e-3) of outputs v (B, L) for targets t (B, L), and the
        squared errors."""
        vv = np.einsum('bl,bl->b', v, v)
        g = np.where(vv > 0, np.einsum('bl,bl->b', t, v) / np.where(vv > 0, vv, 1.0), 0.0)
        g = np.maximum(g, 1e-3)
        return g, ((t - g[:, None] * v) ** 2).sum(1)

    def trials(self, idx_sets: np.ndarray, L: int, mem: np.ndarray, tgt: np.ndarray, key: str,
               S_prev: Optional[np.ndarray], passes: int) -> Dict[str, Any]:
        """Closed-loop coding of one voiced frame with each LSF index set (B, K) of ``idx_sets``:
        the search runs in float32 on the filtered entry waveforms, with every near-tie decided
        in float64 (:meth:`search`); the chosen codes' output, gain and error are then computed
        exactly (float64) from the frame's full spectrum."""
        fl = self.filters(idx_sets, L, mem, tgt)
        H, t = fl['H'], fl['t']
        E, offs = self.entry_waves(key, L)
        Y = np.matmul(E, H.transpose(0, 2, 1).astype(np.float32))           # (B, n_entries, L)
        G = self.fold(L)
        prev = S_prev if (key == 'B' and S_prev is not None) else None
        z0 = np.matmul(H, G @ prev) if prev is not None else np.zeros(t.shape)
        codes = self.search(Y, offs, t, z0, passes, exact=(fl['h'], key) if SEARCH_EXACT else None)
        specs = [self.spectrum(key, c, prev) for c in codes]
        w = np.stack([G @ s for s in specs])                                  # folded pulses at gain 1
        v = np.einsum('bij,bj->bi', H, w)
        g, err = self.gain_fit(t, v)
        return {'a': fl['a'], 'zir': fl['zir'], 'codes': codes, 'g': g, 'y0': g[:, None] * v, 'err': err,
                'spec': specs, 'w': w}

    def proxy_errors(self, idx_sets: np.ndarray, L: int, mem: np.ndarray, tgt: np.ndarray,
                     w: np.ndarray) -> np.ndarray:
        """Squared error of each LSF index set when the frame keeps the excitation pulse ``w``
        (folded, gain 1) and only the gain is refitted: a cheap stand-in for a full search, used to
        rank the LSF alternatives."""
        fl = self.filters(idx_sets, L, mem, tgt)
        v = np.einsum('bij,j->bi', fl['H'], w)
        return self.gain_fit(fl['t'], v)[1]


def _frame_lpc(x: np.ndarray, s: int, e: int, order: int, sr: int) -> np.ndarray:
    L = e - s
    c = (s + e) / 2.0
    W = int(np.clip(2.5 * L, 320, 1024))
    a0 = int(c - W / 2)
    seg = np.zeros(W)
    lo, hi = max(a0, 0), min(a0 + W, len(x))
    if hi > lo:
        seg[lo - a0:hi - a0] = x[lo:hi]
    return lpc_analysis(seg, order, sr)


def _frame_lsfs_of(x: np.ndarray, st: np.ndarray, order: int, sr: int) -> np.ndarray:
    """Analysed (unquantised) LSF vector of every frame (pitch-synchronous LPC, then LSF)."""
    nf = len(st) - 1
    if nf <= 0:
        return np.zeros((0, order))
    Arows = np.stack([_frame_lpc(x, int(st[f]), int(st[f + 1]), order, sr) for f in range(nf)])
    return _lpc_to_lsf_rows(Arows)


def _encode_frames(coder: _Coder, x: np.ndarray, per: np.ndarray, st: np.ndarray, prior: np.ndarray,
                   index: int, refine_lsf: bool, passes: int, voicing_snr_db: float,
                   lsf_search: Optional[str] = None) -> Unit:
    """The frame loop of :func:`encode_unit` for a fixed segmentation.

    LSF refinement (``refine_lsf``), by :data:`LSF_SEARCH`:

    * 'exhaustive' (default): the nearest entry per split and every single-split alternative among
      the 3 nearest (13 sets) are searched in full in one batch; the alternatives that beat the
      nearest entries are then combined and the combination is searched too. Same quality as the
      round-2 sequential search (40 random stock units: Sam 14.0 / Mary 20.6 dB median voiced
      segmental SNR, round 2 13.8 / 20.6) at half its time.
    * 'hybrid': the 12 alternatives are ranked by :meth:`_Coder.proxy_errors` (same excitation
      pulse, refitted gain) and the 4 best (plus their combination) searched in full: about 1.7 x
      faster, 0.6-1 dB lower.
    * 'proxy': only the best-ranked alternative is searched: about 1.4-2 x faster, 1-1.7 dB lower.

    The best set of a frame is the one with the smallest error for that frame (greedy)."""
    lsf_search = lsf_search or LSF_SEARCH
    inv = coder.inv
    rate = inv.sample_rate
    p = inv.lpc_order
    n_b = len(inv.exc_cb_b)
    nf = len(per)
    lsfs = _frame_lsfs_of(x, st, p, rate)
    cands = coder.quantize_rows(lsfs, top=3 if refine_lsf else 1)
    mem = np.zeros(p)
    noise_pos = 0
    S: Optional[np.ndarray] = None
    lsf_idx = np.zeros((nf, len(inv.lsf_cb)), np.uint8)
    gains = np.zeros(nf, np.float32)
    exc: List[Optional[np.ndarray]] = []
    out_per = per.astype(np.int32).copy()
    for f in range(nf):
        s, e = int(st[f]), int(st[f + 1])
        L = e - s
        tgt = x[s:e]
        base = cands[f, :, 0].copy()
        voiced = per[f] > 0
        key = 'A' if (n_b == 0 or f == 0 or out_per[f - 1] < 0) else 'B'
        chosen = None
        if voiced:
            alts = []
            if refine_lsf:
                for k in range(cands.shape[1]):
                    for c in cands[f, k, 1:]:
                        ix = base.copy()
                        ix[k] = c
                        alts.append(ix)
            if lsf_search == 'exhaustive' and alts:
                sets_a = np.array([base] + alts)
                res = coder.trials(sets_a, L, mem, tgt, key, S, passes)
            else:
                sets_a = base[None, :]
                res = coder.trials(sets_a, L, mem, tgt, key, S, passes)
            err = res['err']
            if prior[f] == 2:
                # closed-loop voicing: keep the pulse only if it explains the frame
                e0 = float(tgt @ tgt)
                if e0 <= 0 or 10 * math.log10(e0 / max(float(err[0]), 1e-9)) < voicing_snr_db:
                    voiced = False
            if voiced:
                b = int(np.argmin(err))
                if alts:
                    if lsf_search == 'exhaustive':
                        errs = err[1:]
                    else:
                        errs = coder.proxy_errors(np.array(alts), L, mem, tgt, res['w'][0])
                    alts_a = np.array(alts)
                    comb = base.copy()
                    n_imp = 0
                    for k in range(cands.shape[1]):
                        rows = [i for i in range(len(alts)) if alts_a[i, k] != base[k]]
                        if rows:
                            r = min(rows, key=lambda i: errs[i])
                            if errs[r] < err[0]:
                                comb[k] = alts_a[r, k]
                                n_imp += 1
                    tries = []
                    if lsf_search != 'exhaustive':
                        k_top = 1 if lsf_search == 'proxy' else LSF_HYBRID_TOP
                        for i_best in np.argsort(errs)[:k_top]:
                            if errs[i_best] < err[0] * (1.0 + LSF_HYBRID_SLACK):
                                tries.append(alts_a[i_best])
                    if n_imp >= 2:
                        tries.append(comb)
                    if tries:
                        res2 = coder.trials(np.array(tries), L, mem, tgt, key, S, passes)
                        j = int(np.argmin(res2['err']))
                        if res2['err'][j] < err[b]:
                            res, b, sets_a = res2, j, np.array(tries)
                chosen = (sets_a[b], res['zir'][b], res['codes'][b], float(res['g'][b]), res['y0'][b], res['spec'][b])
        if voiced:
            ix, zir, codes, g, y0, spec = chosen
            g32 = float(np.float32(g))
            y = zir + y0 * (g32 / g)
            S = spec
            gains[f] = g32
            exc.append(np.asarray(codes).astype(np.uint8))
            lsf_idx[f] = ix
            out_per[f] = L
        else:
            ix = base
            a = coder.lpcs(ix[None, :])
            h = coder.impulses(a, L)[0]
            zir = np.convolve(coder.zir_input(a, mem)[0], h)[:L]
            if noise_pos + L >= rate:
                noise_pos = 0
            nz = coder.noise[noise_pos:noise_pos + L] * 0.02
            noise_pos += L
            hn = np.convolve(nz, h)[:L]
            want = max(float(tgt @ tgt) - float(zir @ zir), 0.0)
            den = float(hn @ hn)
            g = math.sqrt(want / den) if den > 0 else 1e-3
            g32 = float(np.float32(max(g, 1e-3)))
            y = zir + g32 * hn
            gains[f] = g32
            exc.append(None)
            S = None
            lsf_idx[f] = ix
            out_per[f] = -L
        mem = np.concatenate([y[::-1], mem])[:p]
    return Unit(index, out_per, lsf_idx, gains, exc)


def _quick(coder: _Coder, an: Analysis, index: int, voicing_snr_db: float, passes: int = 1) -> Tuple[float, Unit]:
    """A quick encode (nearest LSF entries, ``passes`` improvement passes) and its segmental SNR."""
    u = _encode_frames(coder, an.x, an.period, an.starts,
                       an.prior if len(an.prior) == len(an.period) else (an.period > 0).astype(np.int8),
                       index, False, passes, voicing_snr_db)
    return A.seg_snr(an.x, _decode_fast(coder, u)), u


def _encode_choose(coder: _Coder, ans: Sequence[Analysis], index: int, refine_lsf: bool, passes: int,
                   voicing_snr_db: float) -> Tuple[Unit, Analysis]:
    """Encode with the best of several segmentations (pulse offsets): a quick encode (no LSF
    refinement, one pass) of each is scored by segmental SNR, the winner is encoded properly.

    The LSF refinement is greedy, frame by frame: a choice that codes its own frame better can
    leave the next set-B frames a worse spectrum to build on, and occasionally the whole unit
    comes out worse than without refinement (seen with extended codebooks, -3 dB). So the
    refined unit is kept only when its segmental SNR is at least that of the plain encode."""
    if len(ans) > 1 or refine_lsf:
        quick = [_quick(coder, an, index, voicing_snr_db) for an in ans]
        k = int(np.argmax([q[0] for q in quick]))
    else:
        quick, k = [], 0
    best = ans[k]
    prior = best.prior if len(best.prior) == len(best.period) else (best.period > 0).astype(np.int8)
    u = _encode_frames(coder, best.x, best.period, best.starts, prior, index, refine_lsf, passes, voicing_snr_db)
    if refine_lsf and quick:
        sc = A.seg_snr(best.x, _decode_fast(coder, u))
        if sc < quick[k][0]:
            log.debug('unit %d: the LSF refinement lost %.2f dB; the plain encode is kept', index, quick[k][0] - sc)
            return quick[k][1], best
    return u, best


def encode_unit(voice, pcm: np.ndarray, sr: int, index: int = 0, analysis: Optional[Analysis] = None,
                period: Optional[Sequence[int]] = None, refine_lsf: bool = True, passes: int = 2,
                voicing_snr_db: float = 5.0, offsets: Sequence[int] = (-6, -3, 0, 3),
                period_range: Optional[Tuple[float, float]] = None, full_scale: Optional[float] = None,
                marks: str = 'auto') -> Unit:
    """Encode a waveform (one unit's worth of speech) into a :class:`~voiceforge.ms.inventory.Unit`
    with the codebooks of ``voice`` (an MSVoice or an Inventory); see the module doc.

    ``period``: use these signed frame lengths instead of analysing pitch marks (they must cover
    the signal). ``refine_lsf``: closed-loop choice among the 3 nearest entries per LSF split
    (all 13 candidates searched in one batch; typically +1-2 dB). Without ``analysis``/``period``
    the pulse offset (frame start before the detected pulse) is chosen closed-loop: the voice's
    own median offset (:func:`_voice_frame_stats`) plus each of ``offsets``, by the segmental SNR
    of a quick encode (+1.5 dB over a fixed offset on Sam, whose frame offsets spread from -6 to
    +14 samples); the pulse marks are found once (``marks``, see :func:`analyze`).
    ``period_range`` (samples) overrides the voiced period range of the target voice (use the
    speaker's own range when encoding another speaker's audio, see :func:`speaker_period_range`).
    ``full_scale``: the input value meaning 0 dBFS (:func:`prepare_signal`; default: by dtype).
    Frames the analysis left undecided are coded voiced when the closed-loop pulse coding
    reaches ``voicing_snr_db`` on the frame, else unvoiced. The unit decodes with the engine rule:
    frame f uses set B when f > 0 and frame f-1 is voiced."""
    inv = _inv(voice)
    rate = inv.sample_rate
    coder = _coder_for(inv)
    if analysis is not None:
        ans = [analysis]
    elif period is not None:
        ans = [analysis_from_periods(pcm, sr, period, rate, full_scale)]
    else:
        stats = _voice_frame_stats(inv)
        base_off = stats.pop('pulse_offset')
        if period_range is not None:
            stats['period_range'] = tuple(period_range)
        an0 = analyze(pcm, sr, rate, pulse_offset=base_off + int(offsets[0]) if len(offsets) else base_off,
                      full_scale=full_scale, marks=marks, **stats)
        ans = [an0] + [an0.reframe(base_off + int(o)) for o in list(offsets)[1:]]
    u, _ = _encode_choose(coder, ans, index, refine_lsf, passes, voicing_snr_db)
    return u


def speaker_period_range(pcm: np.ndarray, sr: int, rate: int = 22050,
                         full_scale: Optional[float] = None) -> Optional[Tuple[float, float]]:
    """Voiced period range (samples at ``rate``) of a recording: 0.7 x the 5th .. 1.4 x the 95th
    percentile of its YIN periods at the standard threshold (0.15), or None if it is unvoiced."""
    x = prepare_signal(pcm, sr, rate, full_scale)
    _, f0 = A.f0_track(x, rate, fmin=50.0, fmax=500.0, threshold=0.15)
    v = f0[f0 > 0]
    if len(v) < 5:
        return None
    return (max(16.0, 0.7 * rate / float(np.percentile(v, 95))), 1.4 * rate / float(np.percentile(v, 5)))


def _voice_frame_stats(inv: Inventory) -> Dict[str, Any]:
    """Analysis defaults for encoding into an inventory: median unvoiced length, a voiced period
    range (0.7 x 1st .. 1.4 x 99th percentile) and the median distance from a voiced frame's start
    to its excitation peak (Sam 10, Mary 21, Mike 20 samples: each stock voice was segmented with
    its own convention, and frames that follow it are coded best by its codebooks)."""
    hit = _STATS.get(id(inv))
    if hit is not None and hit[0] is inv:
        return dict(hit[1])
    sample = [u for u in inv.units[1::5] if u is not None]
    per = np.concatenate([u.period for u in sample]).astype(np.int64) if sample else np.zeros(0, np.int64)
    v, uv = per[per > 0], -per[per < 0]
    out: Dict[str, Any] = {'unvoiced_len': int(np.median(uv)) if len(uv) else 150}
    if len(v):
        out['period_range'] = (max(16.0, 0.7 * float(np.percentile(v, 1))), 1.4 * float(np.percentile(v, 99)))
    offs = []
    for u in sample[::12]:
        exc, st, _ = unit_excitation(inv, u)
        for f in np.nonzero(u.period > 0)[0]:
            seg = exc[st[f]:st[f + 1]]
            i = int(np.argmax(np.abs(seg)))
            offs.append(i if i < len(seg) / 2 else i - len(seg))
    out['pulse_offset'] = int(np.median(offs)) if offs else PULSE_OFFSET
    _STATS[id(inv)] = (inv, out)
    return dict(out)


_STATS: Dict[int, Tuple[Inventory, Dict[str, Any]]] = {}
_CODERS: Dict[int, Tuple[Inventory, _Coder]] = {}


def _coder_for(inv: Inventory) -> _Coder:
    key = id(inv)
    hit = _CODERS.get(key)
    sig = tuple(id(cb.data) for cb in inv.lsf_cb + inv.exc_cb_a + inv.exc_cb_b)
    if hit is not None and hit[0] is inv and getattr(hit[1], '_sig', None) == sig:
        return hit[1]
    c = _Coder(inv)
    c._sig = sig                                   # type: ignore[attr-defined]
    if len(_CODERS) > 8:
        _CODERS.clear()
    _CODERS[key] = (inv, c)
    return c


# =============================================================================================
# decoding
# =============================================================================================
def _excitation_fast(coder: _Coder, unit: Unit, noise_pos: int = 0) -> Tuple[np.ndarray, np.ndarray]:
    """:func:`voiceforge.ms.inventory.unit_excitation` (the engine's excitation, 0x636719fa) with
    the spectra built by column maps and all voiced frames' inverse FFTs in one batch; the same
    float32 result. Returns (excitation, frame starts)."""
    inv = coder.inv
    N = coder.N
    n_b = len(inv.exc_cb_b)
    per = unit.period.astype(np.int64)
    nf = len(per)
    starts = np.concatenate([[0], np.cumsum(np.abs(per))]).astype(np.int64)
    out = np.zeros(int(starts[-1]), np.float32)
    vidx = np.nonzero(per > 0)[0]
    if len(vidx):
        S = np.zeros((len(vidx), N))
        buf: Optional[np.ndarray] = None
        for r, f in enumerate(vidx):
            key = unit.exc_set(int(f), n_b)
            buf = coder.spectrum(key, unit.exc[f], buf)
            S[r] = buf
        X = np.zeros((len(vidx), N // 2 + 1), np.complex128)
        X.real = S[:, :N // 2 + 1]
        X.imag[:, 1:N // 2] = S[:, N - 1:N // 2:-1]
        src = np.fft.irfft(X, N, axis=1)
        for r, f in enumerate(vidx):
            L = int(per[f])
            m = min(N // 2, L)
            seg = np.zeros(L)
            v = src[r] * float(unit.gain[f])
            seg[:m] = v[:m]
            seg[L - m:L] += v[N - m:N]
            out[starts[f]:starts[f + 1]] = seg
    sr = inv.sample_rate
    for f in np.nonzero(per <= 0)[0]:
        L = int(-per[f])
        if L == 0:
            continue
        g = float(np.float32(unit.gain[f]) * np.float32(0.02))
        # the noise position advances over the unvoiced frames in order (voiced frames do not use it)
        if noise_pos + L >= sr:
            noise_pos = 0
        out[starts[f]:starts[f + 1]] = coder.noise[noise_pos:noise_pos + L] * g
        noise_pos += L
    return out, starts


def _decode_fast(coder_or_inv: Union[_Coder, Inventory], unit: Unit, noise_pos: int = 0,
                 ref_coeffs: bool = False) -> np.ndarray:
    """Natural-prosody decode of a unit (float64, int16 scale), frame by frame with numpy: the
    engine's excitation (:func:`voiceforge.ms.inventory.unit_excitation`) through each frame's
    1/A(z) (float32 coefficients) as zero-input response from the carried filter memory plus the
    convolution with the frame's impulse response.

    The coefficients come from the vectorised LSF -> LPC conversion (:func:`_lsf_to_lpc_rows`),
    which the encoder uses throughout; it rounds an occasional coefficient to the neighbouring
    float32 value of :func:`voiceforge.ms.inventory.lsf_to_lpc` (sums in another order), which
    moves the output by up to about 2e-7 of its peak. ``ref_coeffs`` takes the coefficients of
    :func:`voiceforge.ms.inventory.unit_lpc` instead (as :func:`decode_unit` does), so that only
    the filter arithmetic differs from the sample loop of :func:`voiceforge.ms.inventory.synth_unit`."""
    coder = coder_or_inv if isinstance(coder_or_inv, _Coder) else _coder_for(coder_or_inv)
    inv = coder.inv
    exc, starts = _excitation_fast(coder, unit, noise_pos)
    nf = unit.n_frames
    if nf == 0:
        return np.zeros(0)
    if ref_coeffs:
        a = unit_lpc(inv, unit).astype(np.float64)
    else:
        a = _lsf_to_lpc_rows(unit_lsf(inv, unit).astype(np.float64)).astype(np.float32).astype(np.float64)
    Lmax = int(np.max(np.abs(unit.period.astype(np.int64))))
    h_all = coder.impulses(a, max(Lmax, 1))
    p = coder.p
    y = np.zeros(int(starts[-1]))
    mem = np.zeros(p)
    for f in range(nf):
        s, e = int(starts[f]), int(starts[f + 1])
        L = e - s
        if L <= 0:
            continue
        u = coder.zir_input(a[f:f + 1], mem)[0]
        drive = exc[s:e].astype(np.float64)
        q = min(p, L)
        drive[:q] += u[:q]
        yf = np.convolve(drive, h_all[f, :L])[:L]
        y[s:e] = yf
        mem = np.concatenate([yf[::-1], mem])[:p]
    return y


def decode_unit(voice, unit: Unit, noise_pos: int = 0, exact: bool = False) -> np.ndarray:
    """Natural-prosody decode of a unit (float64, int16 scale) with the voice's codebooks.

    The default is the vectorised decoder (:func:`_decode_fast` with the reference filter
    coefficients); ``exact=True`` runs the sample-by-sample float64 reference
    :func:`voiceforge.ms.inventory.synth_unit` instead, about 1.5 x slower. The two agree within
    1e-8 of the unit's peak (measured on 900 random stock units: median 1e-10, largest 7.2e-9;
    about 12 % of units differ by more than 1e-9 because the impulse-response convolution and the
    recursion round differently in resonant frames)."""
    if exact:
        y, _, _ = synth_unit(_inv(voice), unit, noise_pos=noise_pos)
        return y
    return _decode_fast(_inv(voice), unit, noise_pos, ref_coeffs=True)


# =============================================================================================
# parallel encoding
# =============================================================================================
_PKG_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_WORKER_CODE = 'from voiceforge.ms.encoder import _worker_main; _worker_main()'
_THREAD_VARS = ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS')


def default_workers(n_jobs: int) -> int:
    """Worker processes for ``n_jobs`` units: ``%VOICEFORGE_WORKERS%`` if set, else up to 8
    (one core is left free), about one per 6 jobs; 1 (no extra processes) for small jobs."""
    env = os.environ.get('VOICEFORGE_WORKERS')
    if env:
        try:
            return max(1, int(env))
        except ValueError:
            log.warning('VOICEFORGE_WORKERS=%r is not a number; ignored', env)
    cpus = os.cpu_count() or 1
    if n_jobs < 12 or cpus < 2:
        return 1
    return int(max(1, min(8, cpus - 1, n_jobs // 6)))


def _send(stream: Any, obj: Any) -> None:
    data = pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL)
    stream.write(struct.pack('<Q', len(data)))
    stream.write(data)
    stream.flush()


def _recv(stream: Any) -> Any:
    head = stream.read(8)
    if len(head) < 8:
        raise EOFError('worker closed its pipe')
    n = struct.unpack('<Q', head)[0]
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            raise EOFError('worker closed its pipe')
        buf += chunk
    return pickle.loads(bytes(buf))


def _codebook_payload(inv: Inventory) -> Dict[str, Any]:
    """What a worker needs to rebuild the coder: the codebooks and format constants (no units)."""
    return {'sample_rate': inv.sample_rate, 'lpc_order': inv.lpc_order, 'fft_size': inv.fft_size,
            'fft_log2': inv.fft_log2, 'lsf': [cb.data for cb in inv.lsf_cb],
            'a': [cb.data for cb in inv.exc_cb_a], 'b': [cb.data for cb in inv.exc_cb_b]}


def _inventory_from_payload(d: Dict[str, Any]) -> Inventory:
    return Inventory(d['sample_rate'], d['lpc_order'], d['fft_size'], d['fft_log2'],
                     [Codebook(x) for x in d['lsf']], [Codebook(x) for x in d['a']],
                     [Codebook(x) for x in d['b']], [None])


def _run_job(coder: _Coder, job: Dict[str, Any]) -> Dict[str, Any]:
    """Encode one unit job: {'key', 'analyses': [Analysis, ...] (alternative pulse offsets) or
    'x' + 'stats' (analyse here), 'index', 'refine_lsf', 'passes', 'voicing_snr_db', 'decode'}.
    Returns {'key', 'unit', 'y' (decode, if asked), 'offset', 'seconds'}."""
    t0 = time.perf_counter()
    ans = job.get('analyses')
    if not ans:
        st = dict(job.get('stats') or {})
        base_off = int(st.pop('pulse_offset', PULSE_OFFSET))
        offs = list(job.get('offsets') or (-6, -3, 0, 3))
        an0 = analyze(job['x'], coder.inv.sample_rate, coder.inv.sample_rate, pulse_offset=base_off + offs[0],
                      full_scale=32768.0, marks=job.get('marks', 'auto'), **st)
        ans = [an0] + [an0.reframe(base_off + o) for o in offs[1:]]
    u, an = _encode_choose(coder, ans, int(job.get('index', 0)), bool(job.get('refine_lsf', True)),
                           int(job.get('passes', 2)), float(job.get('voicing_snr_db', 5.0)))
    out = {'key': job['key'], 'unit': u, 'offset': an.pulse_offset, 'x': an.x if job.get('return_x') else None}
    if job.get('decode', True):
        out['y'] = _decode_fast(coder, u)
    out['seconds'] = time.perf_counter() - t0
    return out


def _worker_main() -> None:
    """Entry point of an encoding worker process (``python -c``): reads the codebooks, then jobs,
    from stdin and writes results to stdout (length-prefixed pickles) until it reads None."""
    inp, outp = sys.stdin.buffer, sys.stdout.buffer
    sys.stdout = sys.stderr                     # nothing else may write into the result pipe
    coder = _Coder(_inventory_from_payload(_recv(inp)))
    while True:
        try:
            job = _recv(inp)
        except EOFError:
            return
        if job is None:
            return
        try:
            res = _run_job(coder, job)
        except Exception as e:                  # reported to the parent, which raises it there
            import traceback
            res = {'key': job.get('key'), 'error': '%s: %s' % (type(e).__name__, e), 'trace': traceback.format_exc()}
        _send(outp, res)


class _WorkerPool:
    """A few ``python -c`` worker processes fed over pipes (no multiprocessing: nothing depends on
    how the caller's main module is guarded, and it works from any thread). Each worker gets the
    codebooks once and then one job at a time from its own feeder thread."""

    def __init__(self, n: int, payload: Dict[str, Any]):
        env = dict(os.environ)
        env['PYTHONPATH'] = _PKG_ROOT + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
        for k in _THREAD_VARS:                   # one BLAS thread per worker: the workers are the parallelism
            env[k] = '1'
        flags = 0x08000000 if os.name == 'nt' else 0          # CREATE_NO_WINDOW
        self.procs: List[subprocess.Popen] = []
        try:
            for _ in range(n):
                p = subprocess.Popen([sys.executable, '-c', _WORKER_CODE], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
                                     creationflags=flags, cwd=_PKG_ROOT)
                self.procs.append(p)
            for p in self.procs:
                _send(p.stdin, payload)
        except Exception:
            self.close(kill=True)
            raise

    def run(self, jobs: Sequence[Dict[str, Any]], on_result: Callable[[Dict[str, Any]], None],
            stop: Callable[[], bool]) -> None:
        """Run every job; ``on_result`` is called (from feeder threads, serialised by a lock) per
        result; ``stop()`` True ends the feeding early. A worker error is raised here."""
        lock = threading.Lock()
        it = iter(list(jobs))
        errors: List[BaseException] = []

        def feed(p: subprocess.Popen) -> None:
            while True:
                with lock:
                    if errors or stop():
                        return
                    job = next(it, None)
                if job is None:
                    return
                try:
                    _send(p.stdin, job)
                    res = _recv(p.stdout)
                except BaseException as e:      # a dead worker: report and stop this feeder
                    with lock:
                        errors.append(e)
                    return
                with lock:
                    if 'error' in res:
                        errors.append(VoiceForgeError('encoding unit %s failed in a worker: %s'
                                                      % (res.get('key'), res['error'])))
                        log.debug('worker traceback:\n%s', res.get('trace', ''))
                        return
                    try:
                        on_result(res)
                    except BaseException as e:   # the callback may raise (cancel)
                        errors.append(e)
                        return
        threads = [threading.Thread(target=feed, args=(p,), daemon=True) for p in self.procs]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if errors:
            raise errors[0]

    def close(self, kill: bool = False) -> None:
        for p in self.procs:
            try:
                if not kill and p.poll() is None:
                    _send(p.stdin, None)
                p.stdin.close()
            except Exception:
                pass
        for p in self.procs:
            try:
                p.wait(timeout=0.5 if kill else 5)
            except Exception:
                pass
            if p.poll() is None:
                try:
                    p.kill()
                    p.wait(timeout=5)
                except Exception:
                    pass
            for s in (p.stdout,):
                try:
                    s.close()
                except Exception:
                    pass
        self.procs = []


def _run_jobs(inv: Inventory, jobs: List[Dict[str, Any]], workers: Optional[int], pr: '_Progress',
              what: str = 'encoding units') -> Dict[Any, Dict[str, Any]]:
    """Run encode jobs in parallel (or here, for one worker / few jobs); cached results are reused.
    Progress goes to ``pr`` (fractions of its current stage); cancel raises AdaptCancelled."""
    sig = _codebook_sig(inv)
    results: Dict[Any, Dict[str, Any]] = {}
    todo: List[Dict[str, Any]] = []
    for job in jobs:
        ck = job.get('cache_key')
        hit = _UNITS.get((sig, ck)) if ck else None
        if hit is not None:
            r = dict(hit)
            r['key'] = job['key']
            r['unit'] = copy.deepcopy(r['unit'])
            results[job['key']] = r
        else:
            todo.append(job)
    total = max(1, len(jobs))
    done = [len(results)]
    pr.report(done[0] / total, '%s: %d of %d' % (what, done[0], len(jobs)))
    ckeys = {job['key']: job.get('cache_key') for job in todo}

    def take(res: Dict[str, Any]) -> None:
        results[res['key']] = res
        ck = ckeys.get(res['key'])
        if ck:
            _UNITS.put((sig, ck), {k: (copy.deepcopy(v) if k == 'unit' else v) for k, v in res.items() if k != 'key'})
        done[0] += 1
        if done[0] % 4 == 0 or done[0] == len(jobs):
            pr.report(done[0] / total, '%s: %d of %d' % (what, done[0], len(jobs)))

    n = workers if workers and workers > 0 else default_workers(len(todo))
    n = min(int(n), max(1, len(todo)))
    if todo and n > 1 and not getattr(sys, 'frozen', False):
        pool = None
        try:
            t0 = time.perf_counter()
            pool = _WorkerPool(n, _codebook_payload(inv))
            pool.run(todo, take, pr.cancelled)
            log.info('%s: %d jobs on %d worker processes in %.1f s', what, len(todo), n, time.perf_counter() - t0)
        except AdaptCancelled:
            raise
        except (OSError, EOFError, pickle.PickleError, TypeError, ValueError) as e:
            log.warning('parallel encoding failed (%s); continuing in this process', e)
        finally:
            if pool is not None:
                pool.close(kill=pr.cancelled())
        pr.check()
        todo = [j for j in todo if j['key'] not in results]
    if todo:
        coder = _coder_for(inv)
        for job in todo:
            pr.check()
            take(_run_job(coder, job))
    return results


def encode_units(voice, items: Dict[Any, Tuple[Any, ...]], workers: Optional[int] = None,
                 progress: Optional[ProgressFn] = None, cancel: Optional[CancelFn] = None,
                 refine_lsf: bool = True, passes: int = 2, voicing_snr_db: float = 5.0,
                 offsets: Sequence[int] = (-6, -3, 0, 3), period_range: Optional[Tuple[float, float]] = None,
                 full_scale: Optional[float] = None, marks: str = 'auto') -> Dict[Any, Unit]:
    """:func:`encode_unit` for many waveforms at once: ``items = {key: (pcm, sr)}`` (the key is
    also the unit index when it is an int) -> {key: Unit}.

    Runs in ``workers`` processes (None/0 = :func:`default_workers`, 1 = here), with progress
    ``progress(fraction, message)`` and ``cancel`` (a callable returning True, or a
    threading.Event) checked between units: a cancel raises :class:`AdaptCancelled`. Identical
    inputs are encoded once per session (in-memory cache). The units are the same whatever the
    worker count and equal :func:`encode_unit`'s: the workers run the same code with one BLAS
    thread each, and the excitation search decides every choice that the thread count could
    change in float64 (:meth:`_Coder.search`). Checked byte for byte on 60 random stock units per
    voice and on whole adaptations (docs/VOICE_DESIGN.md 7.3); before that fix 1-5 units in 16-24
    differed in a few frames."""
    inv = _inv(voice)
    rate = inv.sample_rate
    pr = _Progress(progress, cancel)
    stats = _voice_frame_stats(inv)
    if period_range is not None:
        stats['period_range'] = tuple(period_range)
    jobs = []
    for key, item in items.items():
        pcm, sr = item[0], item[1]
        x = prepare_signal(pcm, sr, rate, full_scale)
        if len(x) == 0:
            raise ValidationError('the audio for %r is empty' % (key,))
        params = (refine_lsf, passes, voicing_snr_db, tuple(offsets), tuple(sorted(stats.items())), marks, LSF_SEARCH)
        jobs.append({'key': key, 'x': x, 'stats': stats, 'offsets': list(offsets), 'marks': marks,
                     'index': key if isinstance(key, (int, np.integer)) else 0, 'refine_lsf': refine_lsf,
                     'passes': passes, 'voicing_snr_db': voicing_snr_db, 'decode': False,
                     'cache_key': _sha(x, params, key if isinstance(key, (int, np.integer)) else 0)})
    res = _run_jobs(inv, jobs, workers, pr)
    return {k: res[k]['unit'] for k in items}


# =============================================================================================
# benchmark
# =============================================================================================
def benchmark(voice, n_units: int = 200, seed: int = 0, refine_lsf: bool = True, use_periods: bool = False,
              units: Optional[Sequence[int]] = None, workers: Optional[int] = 1, marks: str = 'auto') -> Dict[str, Any]:
    """Resynthesis test: decode stock unit -> PCM -> :func:`encode_unit` -> decode -> SNR.

    Both decodes start at noise position 0 with zero filter memory. Per unit: waveform SNR,
    segmental SNR (256-sample segments, clamped to [-10, 35] dB) over the samples of the
    original's voiced frames, and the same over all samples. ``use_periods`` gives the encoder
    the original frame lengths (an upper bound for the pitch-mark analysis). ``workers`` > 1 runs
    the encodes in parallel (:func:`encode_units`). Returns the per-unit rows and percentiles,
    plus the encode time per unit ('seconds_per_unit', wall clock)."""
    inv = _inv(voice)
    rng = np.random.default_rng(seed)
    cand = [i for i, u in enumerate(inv.units) if u is not None and i > 0]
    pick = list(units) if units is not None else sorted(rng.choice(cand, min(n_units, len(cand)), replace=False).tolist())
    xs = {ui: decode_unit(inv, inv.units[ui]) for ui in pick}
    t0 = time.perf_counter()
    if use_periods:
        enc = {ui: encode_unit(inv, xs[ui], inv.sample_rate, index=ui, refine_lsf=refine_lsf,
                               period=inv.units[ui].period, full_scale=32768.0) for ui in pick}
    else:
        enc = encode_units(inv, {ui: (xs[ui], inv.sample_rate) for ui in pick}, workers=workers,
                           refine_lsf=refine_lsf, full_scale=32768.0, marks=marks)
    dt = time.perf_counter() - t0
    rows = []
    for ui in pick:
        u = inv.units[ui]
        x = xs[ui]
        nu = enc[ui]
        y = decode_unit(inv, nu)
        st = np.concatenate([[0], np.cumsum(np.abs(u.period.astype(np.int64)))])
        mask = np.zeros(len(x), bool)
        for f in range(u.n_frames):
            if u.period[f] > 0:
                mask[st[f]:st[f + 1]] = True
        row = {'unit': int(ui), 'frames_in': u.n_frames, 'frames_out': nu.n_frames,
               'voiced_frac': float(mask.mean()), 'snr_db': A.snr_db(x, y),
               'segsnr_all_db': A.seg_snr(x, y)}
        row['segsnr_voiced_db'] = A.seg_snr(x, y, mask=mask) if mask.mean() > 0.2 else None
        rows.append(row)
    sv = np.array([r['segsnr_voiced_db'] for r in rows if r['segsnr_voiced_db'] is not None])
    sa = np.array([r['segsnr_all_db'] for r in rows])
    sn = np.array([r['snr_db'] for r in rows])

    def pct(a: np.ndarray) -> Dict[str, float]:
        if len(a) == 0:
            return {}
        return {'mean': float(a.mean()), 'p10': float(np.percentile(a, 10)), 'p25': float(np.percentile(a, 25)),
                'median': float(np.median(a)), 'p75': float(np.percentile(a, 75)), 'p90': float(np.percentile(a, 90)),
                'min': float(a.min()), 'max': float(a.max()), 'n': int(len(a))}
    return {'units': rows, 'segsnr_voiced_db': pct(sv), 'segsnr_all_db': pct(sa), 'snr_db': pct(sn),
            'refine_lsf': refine_lsf, 'use_periods': use_periods, 'seconds_per_unit': dt / max(1, len(pick))}


# =============================================================================================
# unit replacement
# =============================================================================================
def e2_offset(voice, sample_units: int = 300) -> float:
    """Median of Senone e2 - ln(mean square of the decoded unit) over the voice's tree units.

    The default amplitude is sqrt(exp(e1 - e2)) (0x6368733d); e2 behaves like the unit's own
    log energy (correlation 0.76 for Sam; e2 - ln ms = 0.20 +- 1.2), so a replaced unit gets
    e2 = ln(ms) + offset and plays at the level its Senone's e1 asks for. Records are paired with
    their units through (phone, senone index), as the engine does, so the table may be in any
    order."""
    from .transform import senone_units
    inv = voice.inventory
    pairs = sorted(((ui, r) for ui, r in senone_units(voice)
                    if ui is not None and ui <= inv.n_units and inv.units[ui] is not None), key=lambda p: p[0])
    n = len(pairs)
    if n == 0:
        return 0.0
    ks = np.unique(np.linspace(0, n - 1, min(n, sample_units)).astype(int))
    coder = _coder_for(inv)
    d = []
    for k in ks:
        ui, rec = pairs[k]
        y = _decode_fast(coder, inv.units[ui])
        d.append(rec.e2 - math.log(float(np.mean(y * y)) + 1e-9))
    return float(np.median(d)) if d else 0.0


def _fresh_copy(voice, name: Optional[str]):
    """Deep copy; a stock GUID is replaced (and the name suffixed with ' Custom') so the edited
    voice cannot collide with the installed stock voice."""
    from .header import STOCK_MODES
    if voice.guid.strip('{}').lower() in STOCK_MODES:
        return voice.clone(name=name or '%s Custom' % voice.name, new_guid=True)
    v = copy.deepcopy(voice)
    if name:
        v.name = name
    return v


MIN_UNIT_RECORDING_DBFS = -60.0     # replace_units: quieter recordings are refused (dead or muted microphone)
MAX_AMP_FACTOR = 4.0                # replace_units: default amplitude at most 4 x max(median, old) amplitude


def _install_unit(v, uid: int, unit: Unit, off: float, med_amp: float, update_senone: bool,
                  match_old: bool = False) -> Dict[str, Any]:
    """Put an encoded unit into voice ``v`` and (``update_senone``) fit its Senone record: frame
    gains scaled so the decoded power is the one e2 stands for, e2 set from the scaled decode, the
    default amplitude capped at :data:`MAX_AMP_FACTOR` x max(median, old), dur_mean clamped to the
    engine's repetition range (0x636710da). Returns the report fields of :func:`replace_units`.

    ``match_old``: scale to the decoded power of the unit being replaced instead. A stock unit's
    e2 is its log power plus the voice's median offset only within about +-1.2 (natural log, i.e.
    +-5 dB): matching e2 plays the new unit at the level e2 stands for, matching the old unit
    plays it exactly as loud as the unit it replaces, which is what its neighbours were made to
    join (adapt uses this)."""
    inv = v.inventory
    rate = inv.sample_rate
    r: Dict[str, Any] = {}
    rec = v.senone_of(uid) if update_senone else None
    if rec is not None:
        coder = _coder_for(inv)
        y = _decode_fast(coder, unit)
        old_amp = rec.gain
        ms = float(np.mean(y * y)) if len(y) else 0.0
        want = math.exp(min(max(rec.e2 - off, -20.0), 40.0))       # the decoded power e2 stands for
        old_u = inv.units[uid] if uid < len(inv.units) else None
        if match_old and old_u is not None and old_u.n_frames:
            yo = _decode_fast(coder, old_u)
            if len(yo) and np.any(yo):
                want = float(np.mean(yo * yo))
        k = float(np.clip(math.sqrt(want / ms), 1e-3, 1e3)) if ms > 0 and math.isfinite(rec.e2) else 1.0
        if k != 1.0:
            unit.gain = (unit.gain.astype(np.float64) * k).astype(np.float32)
            y = _decode_fast(coder, unit)
        if not (match_old and want != math.exp(min(max(rec.e2 - off, -20.0), 40.0))):
            rec.e2 = float(np.float32(math.log(float(np.mean(y * y)) + 1e-9) + off))
        # (matched to the old unit: e2 and so the default amplitude stay as they were)
        cap = MAX_AMP_FACTOR * max(med_amp, old_amp if math.isfinite(old_amp) else 0.0)
        limited = rec.gain > cap
        if limited:
            rec.e2 = float(np.float32(rec.e1 - 2.0 * math.log(cap)))
            log.warning('unit %d: default amplitude limited to %.3g (%.1f x the median)', uid, cap, MAX_AMP_FACTOR)
        per = unit.period.astype(np.int64)
        lim = (3 * per[per > 0].sum() + 2 * (-per[per < 0]).sum()) * 1000.0 / rate * 0.95
        if rec.dur_mean > lim:
            rec.dur_mean = float(np.float32(lim))
        r.update(e2=rec.e2, dur_mean_ms=rec.dur_mean, amp=rec.gain, gain_scale_db=20 * math.log10(k),
                 amp_limited=bool(limited))
    unit.index = uid
    inv.units[uid] = unit
    return r


def replace_units(voice, items: Dict[int, Tuple[np.ndarray, int]], name: Optional[str] = None,
                  update_senone: bool = True, inplace: bool = False, workers: Optional[int] = None,
                  progress: Optional[ProgressFn] = None, cancel: Optional[CancelFn] = None,
                  **encode_kw) -> Tuple[Any, Dict[int, dict]]:
    """Replace several units by encoded audio: ``items = {unit_id: (pcm, sr)}``.

    Returns (voice, report per unit). Without ``inplace`` the voice is copied first (a stock
    GUID is replaced). Every recording is checked before anything changes: one whose speech
    level (:func:`voiceforge.ms.analysis.active_level_db`) is below
    :data:`MIN_UNIT_RECORDING_DBFS` (-60 dBFS: silence, a muted microphone) raises
    ValidationError naming the unit.

    With ``update_senone`` the unit plays at the level its Senone's e1 asks for: the encoded
    unit's frame gains are scaled so that its decoded power is the one the record's e2 stands
    for (e2 = ln(mean square) + :func:`e2_offset`), and e2 is then set from the scaled decode.
    The played level sqrt(exp(e1 - offset)) is the same as setting e2 from the unscaled decode,
    but the default amplitude sqrt(exp(e1 - e2)) stays where it was instead of growing by the
    recording's attenuation (a quiet take would otherwise store an amplitude of 1e3..1e7); as a
    last guard it is capped at :data:`MAX_AMP_FACTOR` x max(median amplitude, old amplitude).
    The record's dur_mean is clamped into the engine's repetition range for the new unit (at
    most 3x voiced + 2x unvoiced samples, 0x636710da). Report keys: frames, voiced_frames,
    samples, snr_db (of the encoding, before the level scaling), level_db (recording speech
    level, dBFS), and with ``update_senone`` e2, dur_mean_ms, amp, gain_scale_db, amp_limited.
    The units are encoded in parallel (:func:`encode_units`: ``workers``, ``progress``,
    ``cancel``); ``encode_kw`` go to :func:`encode_unit` (``full_scale`` also applies to the
    level check)."""
    pr = _Progress(progress, cancel)
    v = voice if inplace else _fresh_copy(voice, name)
    inv = v.inventory
    rate = inv.sample_rate
    fs = encode_kw.pop('full_scale', None)
    prepared: Dict[int, Tuple[np.ndarray, float]] = {}
    for uid, (pcm, sr) in items.items():
        if not 1 <= uid <= inv.n_units:
            raise ValidationError('unit %d does not exist (1..%d)' % (uid, inv.n_units))
        x = prepare_signal(pcm, sr, rate, fs)
        if len(x) == 0:
            raise ValidationError('the recording for unit %d is empty' % uid)
        lvl = A.active_level_db(x, rate)
        if lvl < MIN_UNIT_RECORDING_DBFS:
            raise ValidationError('the recording for unit %d is silent or nearly silent (speech level %s dBFS; at '
                                  'least %.0f dBFS is needed): check that the microphone is on and not muted'
                                  % (uid, '%.0f' % lvl if lvl > -150 else '-inf', MIN_UNIT_RECORDING_DBFS))
        prepared[uid] = (x, lvl)
    enc = encode_units(inv, {uid: (x, rate) for uid, (x, _) in prepared.items()}, workers=workers,
                       progress=lambda f, m: pr.report(0.9 * f, m), cancel=cancel, full_scale=32768.0, **encode_kw)
    off = e2_offset(v) if update_senone else 0.0
    med_amp = float(np.median([r.gain for r in v.senones.records])) if (update_senone and v.senones.records) else 1.0
    rep: Dict[int, dict] = {}
    coder = _coder_for(inv)
    for uid, (x, lvl) in prepared.items():
        unit = enc[uid]
        y = _decode_fast(coder, unit)
        r: Dict[str, Any] = {'frames': unit.n_frames, 'voiced_frames': int(np.sum(unit.period > 0)),
                             'samples': unit.n_samples, 'snr_db': A.snr_db(x, y), 'level_db': lvl}
        r.update(_install_unit(v, uid, unit, off, med_amp, update_senone))
        rep[uid] = r
    pr.report(1.0, 'replaced %d unit(s)' % len(rep))
    errs = v.validate(strict=False)
    if errs:
        raise ValidationError('voice is invalid after replacing units: %s' % errs[0], errs)
    return v, rep


def replace_unit(voice, unit_id: int, pcm: np.ndarray, sr: int, **kw):
    """Replace one unit by ``pcm`` (see :func:`replace_units`); returns the new voice."""
    return replace_units(voice, {unit_id: (pcm, sr)}, **kw)[0]


_replace_units = replace_units          # adapt_voice's ``replace_units`` flag shadows the name


# =============================================================================================
# codebook training
# =============================================================================================
def _frame_targets(inv: Inventory, unit: Unit, x: np.ndarray) -> Tuple[List[Optional[np.ndarray]], List[Optional[np.ndarray]]]:
    """Per frame of an encoded unit: the analysed (unquantised) LSF vector and, for voiced
    frames, the packed spectrum of the residual period through the quantised filter (centred on
    t = 0 as the decoder folds it) divided by the frame's coded gain: the quantity set A codes
    absolutely and set B codes the frame-to-frame difference of."""
    from .inventory import _packed, _period_to_src
    N, p = inv.fft_size, inv.lpc_order
    st = np.concatenate([[0], np.cumsum(np.abs(unit.period.astype(np.int64)))])
    lsfs: List[Optional[np.ndarray]] = []
    specs: List[Optional[np.ndarray]] = []
    xp = np.concatenate([np.zeros(p), x])
    for f in range(unit.n_frames):
        s, e = int(st[f]), int(st[f + 1])
        try:
            lsfs.append(lpc_to_lsf(_frame_lpc(x, s, e, p, inv.sample_rate)))
        except ValueError:
            lsfs.append(None)
        if unit.period[f] > 0:
            a = lsf_to_lpc(np.concatenate([inv.lsf_cb[k].data[unit.lsf_idx[f, k]] for k in range(len(inv.lsf_cb))]))
            n = np.arange(s, e)
            res = xp[n[:, None] + p - np.arange(p + 1)[None, :]] @ a
            X = np.fft.rfft(_period_to_src(res, N))
            specs.append(_packed(X, N) / (float(unit.gain[f]) or 1.0))
        else:
            specs.append(None)
    return lsfs, specs


def retrain_codebooks(voice, recordings: Optional[Dict[int, Tuple[np.ndarray, int]]] = None,
                      mode: str = 'extend', iters: int = 10, refine_lsf: bool = True, name: Optional[str] = None,
                      inplace: bool = False, units: Optional[Sequence[int]] = None, workers: Optional[int] = None,
                      progress: Optional[ProgressFn] = None, cancel: Optional[CancelFn] = None
                      ) -> Tuple[Any, Dict[str, Any]]:
    """Retrain codebooks and re-encode units; returns (voice, report). ``voice`` is an MSVoice
    (copied unless ``inplace``) or, with ``inplace=True``, an Inventory.

    ``recordings`` ({unit_id: (pcm, sr)}) are the target audio of units (e.g. units replaced by
    user recordings); the other re-encoded units' targets are their current decodes. Modes:

    * 'extend' (default): every excitation codebook gets up to 255 - n new entries (one index is
      kept free for the zero entry of :func:`voiceforge.ms.transform.rescale_periods`), k-means
      centres of the targets' excitation spectra (set A: absolute spectra of run-starting frames,
      set B: frame-to-frame differences), and only the target units are re-encoded. Existing
      entries are untouched, so every other unit decodes bit-identically. The LSF codebooks
      (256 entries, full) are kept.
    * 'full': LSF and excitation codebooks are refined by Lloyd iterations (started from the
      current ones, same sizes) on the targets of all units, which are then all re-encoded.
      A subset (``units``) is refused when the inventory holds other units, because they would
      decode with changed codebooks.

    The encodes run in parallel (:func:`encode_units`; ``workers``, ``progress``, ``cancel``).
    The report has the median SNR of the targets before and after."""
    if mode not in ('extend', 'full'):
        raise ValidationError("mode must be 'extend' or 'full'")
    pr = _Progress(progress, cancel)
    if isinstance(voice, Inventory):
        if not inplace:
            raise ValidationError('an Inventory is retrained in place only (inplace=True)')
        v, inv = voice, voice
    else:
        v = voice if inplace else _fresh_copy(voice, name)
        inv = v.inventory
    rec = dict(recordings or {})
    every = [i for i, u in enumerate(inv.units) if u is not None and i > 0]
    if units is not None:
        todo = sorted(set(units))
    else:
        todo = sorted(rec) if mode == 'extend' else every
    if mode == 'full' and set(every) - set(todo):
        raise ValidationError("mode='full' changes the codebooks of all %d other units; re-encode them all "
                              "(units=None) or use mode='extend'" % len(set(every) - set(todo)))
    if not todo:
        return v, {'mode': mode, 'units': 0}
    targets = {i: (prepare_signal(rec[i][0], rec[i][1], inv.sample_rate) if i in rec else decode_unit(inv, inv.units[i]))
               for i in todo}
    first = encode_units(inv, {i: (x, inv.sample_rate) for i, x in targets.items()}, workers=workers,
                         progress=lambda f, m: pr.report(0.45 * f, m), cancel=cancel, refine_lsf=False,
                         full_scale=32768.0)
    before = float(np.median([A.snr_db(targets[i], decode_unit(inv, u)) for i, u in first.items()]))
    lsf_rows: List[np.ndarray] = []
    spec_a: List[np.ndarray] = []
    spec_b: List[np.ndarray] = []
    for i, u in first.items():
        lsfs, specs = _frame_targets(inv, u, targets[i])
        lsf_rows += [l for l in lsfs if l is not None and len(l) == inv.lpc_order]
        for f, S in enumerate(specs):
            if S is None:
                continue
            if f == 0 or u.period[f - 1] < 0 or not inv.exc_cb_b:
                spec_a.append(S)
            elif specs[f - 1] is not None:
                spec_b.append(S - specs[f - 1])
    from .inventory import _split_vectors
    from .transform import _lloyd
    rng = np.random.default_rng(0)
    N = inv.fft_size
    if mode == 'full' and lsf_rows:
        L = np.array(lsf_rows)
        pos, new = 0, []
        for cb in inv.lsf_cb:
            C = _lloyd(L[:, pos:pos + cb.dim], cb.data, iters)
            new.append(Codebook(np.sort(np.clip(C, 1e-4, 0.5 - 1e-4), axis=1).astype(np.float32)))
            pos += cb.dim
        inv.lsf_cb = new
    added = {'A': 0, 'B': 0}
    for key, cbs, rows in (('A', inv.exc_cb_a, spec_a), ('B', inv.exc_cb_b, spec_b)):
        if not rows or not cbs:
            continue
        for k, vecs in enumerate(_split_vectors(np.array(rows), [cb.dim for cb in cbs], N)):
            cb = cbs[k]
            if mode == 'full':
                cb.data = _lloyd(vecs, cb.data, iters).astype(np.float32)
                continue
            m = min(255 - cb.n, len(vecs) // 4)
            if m <= 0:
                continue
            C = _lloyd(vecs, vecs[rng.choice(len(vecs), m, replace=False)], iters)
            cb.data = np.concatenate([cb.data, C.astype(np.float32)])
            added[key] = max(added[key], m)
    pr.check()
    final = encode_units(inv, {i: (x, inv.sample_rate) for i, x in targets.items()}, workers=workers,
                         progress=lambda f, m: pr.report(0.5 + 0.5 * f, m), cancel=cancel, refine_lsf=refine_lsf,
                         full_scale=32768.0)
    snrs = []
    kept_first = 0
    for i, x in targets.items():
        u = final[i]
        snr = A.snr_db(x, decode_unit(inv, u))
        if mode == 'extend':
            # 'extend' only appends entries, so the first encode is still valid; the greedy frame
            # coder occasionally does worse with the larger codebooks, and then the first is kept
            snr0 = A.snr_db(x, decode_unit(inv, first[i]))
            if snr0 > snr:
                u, snr = first[i], snr0
                kept_first += 1
        inv.units[i] = u
        snrs.append(snr)
    return v, {'mode': mode, 'units': len(todo), 'frames_a': len(spec_a), 'frames_b': len(spec_b),
               'entries_added': added, 'snr_db_median_before': before,
               'snr_db_median_after': float(np.median(snrs)), 'kept_first_encode': kept_first}


# =============================================================================================
# adaptation ("sounds like me"): engine renders (cached, parallel)
# =============================================================================================
Seg = Tuple[str, int, int, int]                   # (phone name, unit, start sample, end sample)
RENDER_THREADS = 4                                # engine renders running at once
_DISK_CACHE_FILES = 600


def _disk_cache_dir() -> Optional[str]:
    try:
        from .. import paths
        d = os.path.join(paths.work_dir(), 'adapt_cache')
        os.makedirs(d, exist_ok=True)
        return d
    except Exception as e:                        # no work folder: memory cache only
        log.debug('no render cache folder: %s', e)
        return None


def _disk_get(key: str) -> Optional[Tuple[np.ndarray, List[Seg]]]:
    d = _disk_cache_dir()
    if not d:
        return None
    f = os.path.join(d, 'r_%s.npz' % key)
    if not os.path.isfile(f):
        return None
    try:
        with np.load(f, allow_pickle=False) as z:
            pcm = z['pcm'].astype(np.float64)
            segs = [(str(nm), int(u), int(a), int(b)) for nm, u, a, b in zip(z['names'], z['units'], z['a'], z['b'])]
        os.utime(f, None)
        return pcm, segs
    except Exception as e:                        # a damaged cache file is simply rebuilt
        log.debug('render cache %s unreadable: %s', f, e)
        return None


def _disk_put(key: str, pcm: np.ndarray, segs: List[Seg]) -> None:
    d = _disk_cache_dir()
    if not d:
        return
    try:
        tmp = os.path.join(d, 'r_%s.tmp.npz' % key)
        np.savez_compressed(tmp, pcm=np.round(pcm).astype(np.int16),
                            names=np.array([s[0] for s in segs], dtype='U16'),
                            units=np.array([s[1] for s in segs], np.int32), a=np.array([s[2] for s in segs], np.int64),
                            b=np.array([s[3] for s in segs], np.int64))
        os.replace(tmp, os.path.join(d, 'r_%s.npz' % key))
        _prune_disk_cache(d)
    except OSError as e:
        log.debug('render cache write failed: %s', e)


def _prune_disk_cache(d: str) -> None:
    """Keep the render cache under :data:`_DISK_CACHE_FILES` files: when it is over, the least
    recently used are removed down to 90 % of it (so a full cache is not sorted on every write).
    ``os.scandir`` gives the times with the listing; a getmtime per file made every write of a
    full cache cost about 1 s here."""
    with os.scandir(d) as it:
        files = [(e.stat().st_mtime, e.path) for e in it if e.name.startswith('r_') and e.name.endswith('.npz')]
    if len(files) <= _DISK_CACHE_FILES:
        return
    files.sort()
    for _, p in files[:len(files) - int(0.9 * _DISK_CACHE_FILES)]:
        try:
            os.remove(p)
        except OSError:
            pass


def _render_many(voice, texts: Sequence[str], cache: bool = True, pr: Optional[_Progress] = None,
                 threads: int = RENDER_THREADS) -> List[Tuple[np.ndarray, List[Seg]]]:
    """Engine renders of ``texts`` with the segment dump: [(pcm float64, [(name, unit, start, end)])].

    Renders already made for the same voice content and text come from the in-memory cache or the
    disk cache (``<work folder>/adapt_cache``; engine output is deterministic). The voice is saved
    once to a private ANSI-safe folder and the texts are rendered there by up to ``threads``
    sapi4render processes at once."""
    from ..engines import sapi4
    vkey = _voice_key(voice)
    out: List[Optional[Tuple[np.ndarray, List[Seg]]]] = [None] * len(texts)
    for i, t in enumerate(texts):
        if not cache:
            break
        k = _sha(vkey, t)
        hit = _RENDERS.get(k) or _disk_get(k)
        if hit is not None:
            _RENDERS.put(k, hit)
            out[i] = (hit[0].copy(), list(hit[1]))
    missing = [i for i in range(len(texts)) if out[i] is None]
    if not missing:
        return out                                # type: ignore[return-value]
    from .. import paths
    import shutil
    import tempfile
    root = paths.ansi_scratch_root('adapt')
    work = tempfile.mkdtemp(prefix='v', dir=root) if root else None
    target: Any = voice
    try:
        if work:
            kept = {a: getattr(voice, a) for a in ('source_path', 'removed_paths') if hasattr(voice, a)}
            try:
                vce = os.path.join(work, 'voice.vce')
                voice.save(vce, cfg_path=True)
                target = vce
            finally:
                for a, val in kept.items():
                    setattr(voice, a, val)

        def one(i: int) -> Tuple[np.ndarray, List[Seg]]:
            r = sapi4.render_voice_file(target, texts[i], dump_segments=True)
            segs = [(s.name, int(s.unit), int(s.offset), int(s.end)) for s in r.segments.segments] if r.segments else []
            return r.pcm.astype(np.float64), segs
        from concurrent.futures import ThreadPoolExecutor, as_completed
        done = 0
        with ThreadPoolExecutor(max_workers=max(1, min(threads, len(missing)))) as ex:
            futs = {ex.submit(one, i): i for i in missing}
            try:
                for fu in as_completed(futs):
                    i = futs[fu]
                    out[i] = fu.result()
                    done += 1
                    if cache:
                        k = _sha(vkey, texts[i])
                        _RENDERS.put(k, (out[i][0].copy(), list(out[i][1])))
                        _disk_put(k, out[i][0], out[i][1])
                    if pr is not None:
                        pr.report(done / len(missing), 'rendering %d of %d' % (done, len(missing)))
            except BaseException:
                for fu in futs:
                    fu.cancel()
                raise
    finally:
        if work:
            shutil.rmtree(work, ignore_errors=True)
    return out                                    # type: ignore[return-value]


def _render(voice, text: str):
    """Engine render with the segment dump: (pcm float64, list of (name, unit, start, end))."""
    return _render_many(voice, [text])[0]


# =============================================================================================
# adaptation: alignment
# =============================================================================================
ALIGN_HOP_S = 0.005               # mel-cepstral frames every 5 ms for the unit alignment
ALIGN_PENALTY = 0.5               # DTW cost of a horizontal / vertical step (features are variance-normalised)


def _cmn_cepstra(x: np.ndarray, sr: int) -> np.ndarray:
    c = A.cepstra(x, sr, n=12)
    c[:, :12] -= c[:, :12].mean(0)
    c[:, 12] = (c[:, 12] - c[:, 12].max()) / 4.0
    return c


def _align(x_ref: np.ndarray, x_usr: np.ndarray, sr: int) -> Tuple[np.ndarray, float]:
    """DTW path between 10 ms frames of two renderings of the same text (mean-normalised LPC
    cepstra + scaled log energy), returned as a frame map ref -> usr and the mean path cost (the
    'cepstral distance' of the reports)."""
    cr, cu = _cmn_cepstra(x_ref, sr), _cmn_cepstra(x_usr, sr)
    path, cost = A.dtw(cr, cu, band=max(50, int(0.25 * max(len(cr), len(cu)))))
    m = np.zeros(len(cr), np.int64)
    for i, j in path:
        m[i] = j
    return m, cost


@dataclass
class _Alignment:
    """Mel-cepstral DTW of an engine render against a recording of the same text."""
    jmean: np.ndarray            # mean recording frame aligned to each render frame
    cost: np.ndarray             # mean local cost per render frame
    hop: int
    win: int
    n_rec: int                   # recording length (samples)
    mean_cost: float
    path: Optional[np.ndarray] = None    # (k, 2) render frame, recording frame
    Fu: Optional[np.ndarray] = None      # the recording's alignment features (frames, dims)

    def to_rec(self, sample: float) -> int:
        """Recording sample corresponding to render sample ``sample`` (frame centres matched)."""
        fi = (float(sample) - self.win / 2.0) / self.hop
        j = float(np.interp(fi, np.arange(len(self.jmean)), self.jmean))
        return int(np.clip(round(j * self.hop + self.win / 2.0), 0, self.n_rec))

    def seg_cost(self, a: int, b: int) -> float:
        i0 = int(np.clip(round((a - self.win / 2.0) / self.hop), 0, len(self.cost) - 1))
        i1 = int(np.clip(round((b - self.win / 2.0) / self.hop), i0 + 1, len(self.cost)))
        return float(np.mean(self.cost[i0:i1]))


def _align_features(x: np.ndarray, sr: int, native: int, render: bool, hop_s: float = ALIGN_HOP_S) -> np.ndarray:
    """The alignment features (:func:`_align_path`) of a render (passed through the recording's
    rate first) or of a recording made at ``native`` Hz."""
    fmax = 0.45 * min(native, sr)
    return A.mfcc(_band_match(x, sr, native) if render else x, sr, hop_s=hop_s, win_s=0.025, fmax=fmax)


def _dtw_band(n: int, m: int, hop_s: float = ALIGN_HOP_S) -> int:
    return max(int(0.5 / hop_s), int(0.35 * max(n, m)), abs(n - m) + 20)


def _align_path(xr: np.ndarray, xu: np.ndarray, sr: int, native: int, penalty: float = ALIGN_PENALTY,
                hop_s: float = ALIGN_HOP_S) -> _Alignment:
    """Align a recording ``xu`` (made at ``native`` Hz) to an engine render ``xr`` of its text:
    mel cepstra + deltas, utterance-normalised, over the recording's band (the render is passed
    through the recording's rate first), 5 ms frames, DTW with a small penalty on non-diagonal
    steps and a wide Sakoe-Chiba band."""
    win_s = 0.025
    Fr = _align_features(xr, sr, native, True, hop_s)
    Fu = _align_features(xu, sr, native, False, hop_s)
    n, m = len(Fr), len(Fu)
    path, cost = A.dtw(Fr, Fu, band=_dtw_band(n, m, hop_s), penalty=penalty)
    local = np.sqrt(((Fr[path[:, 0]] - Fu[path[:, 1]]) ** 2).sum(1))
    cnt = np.maximum(np.bincount(path[:, 0], minlength=n), 1)
    jmean = np.bincount(path[:, 0], weights=path[:, 1], minlength=n) / cnt
    cst = np.bincount(path[:, 0], weights=local, minlength=n) / cnt
    return _Alignment(jmean, cst, int(round(hop_s * sr)), int(round(win_s * sr)), len(xu), cost, path, Fu)


def _align_units(xr: np.ndarray, segs: Sequence[Seg], xu: np.ndarray, sr: int, native: int,
                 al: Optional[_Alignment] = None) -> List[Dict[str, Any]]:
    """The recording span of every engine segment (the prompt's exact unit list from the dump):
    [{seg, name, unit, ra, rb (render samples), ua, ub (recording samples), cost}]."""
    al = al or _align_path(xr, xu, sr, native)
    out = []
    for k, (nm, unit, a, b) in enumerate(segs):
        ua, ub = al.to_rec(a), al.to_rec(b)
        out.append({'seg': k, 'name': nm, 'unit': int(unit), 'ra': int(a), 'rb': int(b), 'ua': ua, 'ub': max(ub, ua),
                    'cost': al.seg_cost(a, b)})
    return out


# =============================================================================================
# adaptation: does a recording say its transcript?
# =============================================================================================
#: Sentences every recording is also aligned to, as known-wrong transcripts: how well a recording
#: matches unrelated text is the yardstick for how well it matches its own (written for VoiceForge,
#: with varied sounds; unlike any prompt).
TRANSCRIPT_DECOYS = (
    'A gentle breeze moved the curtains while the kettle began to whistle.',
    'Seven yellow kites drifted over the quiet harbour before noon.',
    'Our old dog sleeps under the table whenever it starts to rain.',
    'Fresh bread and warm soup were waiting on the kitchen bench.',
    'Thick fog rolled across the valley as the church bells rang twice.',
    'Jumping frogs splashed in the shallow pond behind the barn.',
)
#: A take whose phones match its own text less than this much better than the decoys (relative
#: difference of the median phone mismatch, see :func:`_transcript_stats`) does not say its
#: transcript. Measured (docs/VOICE_DESIGN.md 7.5) against the adapted voice: correct takes of
#: seven speakers -0.87 .. -0.20 (median -0.62; with noise, reverberation or an 8 kHz band at most
#: -0.22), one-word misreads up to -0.17, another sentence's transcript median -0.05 and 79-94 %
#: above -0.15 (so about one wrong take in five still passes; its units then meet the 'content'
#: part of the score).
TRANSCRIPT_REL_LIMIT = -0.15
TRANSCRIPT_TEMPLATE_STEP = 2      # template frames: every 2nd alignment frame (10 ms)
TRANSCRIPT_MATCH_LENGTH = True    # decoys cut to the length of the take's own render (_length_matched)


def _phone_frames(segs: Sequence[Seg], n: int, hop: int, win: int, ids: Dict[str, int]) -> np.ndarray:
    """Phone id (stress digits removed; ``ids`` grows as new phones appear) of every alignment
    frame of a render, from its segment dump; -1 for silence."""
    c = np.arange(n) * hop + win // 2
    out = np.full(n, -1, np.int64)
    for nm, unit, a, b in segs:
        if int(unit) <= 0:
            continue
        ph = re.sub(r'\d', '', str(nm))
        k = ids.setdefault(ph, len(ids))
        i0, i1 = np.searchsorted(c, [a, b])
        out[i0:i1] = k
    return out


class _PhoneTemplates:
    """Frames of the adapted voice's renders labelled with their phone. For each recording frame
    the distance to the nearest frame of every phone gives a "goodness of pronunciation" of the
    phone the alignment expects there: its distance minus that of the best-matching phone (0 when
    the expected phone is the nearest one). It is relative, so the speaker's general distance to
    the voice cancels out."""

    def __init__(self, feats: Sequence[np.ndarray], labels: Sequence[np.ndarray], n_phones: int,
                 step: int = TRANSCRIPT_TEMPLATE_STEP):
        F = np.concatenate([f[::step] for f in feats]) if feats else np.zeros((0, 26))
        L = np.concatenate([lb[::step] for lb in labels]) if labels else np.zeros(0, np.int64)
        keep = L >= 0
        order = np.argsort(L[keep], kind='stable')
        self.F = F[keep][order]
        self.L = L[keep][order]
        self.n = int(n_phones)
        cnt = np.bincount(self.L, minlength=self.n)
        self.present = cnt > 0
        self.starts = (np.concatenate([[0], np.cumsum(cnt)[:-1]]))[self.present]
        self.ff = (self.F ** 2).sum(1)

    def distances(self, Fu: np.ndarray, chunk: int = 256) -> np.ndarray:
        """(recording frames, phones): distance to the nearest template frame of each phone
        (inf for a phone without templates)."""
        out = np.full((len(Fu), self.n), np.inf)
        if not len(self.F) or not len(Fu):
            return out
        cols = np.nonzero(self.present)[0]
        for a in range(0, len(Fu), chunk):
            X = Fu[a:a + chunk]
            D2 = (X ** 2).sum(1)[:, None] + self.ff[None, :] - 2.0 * (X @ self.F.T)
            out[a:a + chunk, cols] = np.sqrt(np.maximum(np.minimum.reduceat(D2, self.starts, axis=1), 0.0))
        return out


def _gop(path: np.ndarray, lab: np.ndarray, PD: np.ndarray) -> np.ndarray:
    """Per recording frame: distance to the phone the alignment ``path`` (render frame, recording
    frame) puts there minus the distance to the nearest phone; NaN at silence."""
    m = PD.shape[0]
    exp = np.full(m, -1, np.int64)
    exp[path[:, 1]] = lab[np.clip(path[:, 0], 0, len(lab) - 1)]
    g = np.full(m, np.nan)
    j = np.nonzero(exp >= 0)[0]
    if len(j):
        best = PD[j].min(1)
        d = PD[j, exp[j]]
        g[j] = np.where(np.isfinite(d), d - best, np.nan)
    return g


def _length_matched(decoys: Sequence[Tuple[np.ndarray, np.ndarray]], n: int) -> List[Tuple[np.ndarray, np.ndarray]]:
    """As many windows of ``n`` frames as there are decoys, cut at even steps from the decoy
    renders laid end to end: unrelated text of the same length as the take's own text (a DTW
    against a much shorter or longer text costs more for that reason alone, which made a wrong
    transcript of typical length look better than the decoys)."""
    F = np.concatenate([f for f, _ in decoys])
    L = np.concatenate([lb for _, lb in decoys])
    if n <= 0 or len(F) <= n:
        return list(decoys)
    k = len(decoys)
    starts = np.linspace(0, len(F) - n, k).astype(int)
    return [(F[a:a + n], L[a:a + n]) for a in starts]


def _transcript_stats(al: _Alignment, lab_own: np.ndarray, decoys: Sequence[Tuple[np.ndarray, np.ndarray]],
                      tmpl: _PhoneTemplates) -> Dict[str, Any]:
    """How clearly a recording says its own text: the median phone mismatch (:func:`_gop`) of its
    alignment to its own render ('own') against the median over the alignments to the decoy
    renders ('chance', :data:`TRANSCRIPT_DECOYS`; aligned on every 2nd frame). 'rel' = (own -
    chance) / chance: about -0.5 for a take that says its text, about 0 for one that does not.
    'frames' has the per-frame mismatch of the own alignment (for the units)."""
    PD = tmpl.distances(al.Fu)
    g_own = _gop(al.path, lab_own, PD)
    own = float(np.nanmedian(g_own)) if np.any(np.isfinite(g_own)) else float('nan')
    Fu2 = al.Fu[::2]
    ch = []
    if TRANSCRIPT_MATCH_LENGTH and decoys:
        decoys = _length_matched(decoys, len(lab_own))
    for Fd, ld in decoys:
        Fd2 = Fd[::2]
        if not len(Fd2) or not len(Fu2):
            continue
        path, _ = A.dtw(Fd2, Fu2, band=_dtw_band(len(Fd2), len(Fu2), 2 * ALIGN_HOP_S), penalty=ALIGN_PENALTY)
        g = _gop(path * 2, ld, PD)
        if np.any(np.isfinite(g)):
            ch.append(float(np.nanmedian(g)))
    chance = float(np.median(ch)) if ch else float('nan')
    rel = (own - chance) / abs(chance) if (math.isfinite(own) and math.isfinite(chance) and chance > 0) else float('nan')
    return {'own': own, 'chance': chance, 'rel': rel, 'decoys': ch, 'frames': g_own}


def _transcript_stage(v, recs: Sequence[Tuple[np.ndarray, str, int, str]], gated: Sequence[np.ndarray],
                      cur: Sequence[Tuple[np.ndarray, List[Seg]]], aligns: List[Optional['_Alignment']],
                      pr: Optional['_Progress'], cache: bool,
                      dec: Optional[Sequence[Tuple[np.ndarray, List[Seg]]]] = None) -> List[Dict[str, Any]]:
    """Check every recording against its transcript (:func:`_transcript_stats`): its alignment to
    the adapted voice's render of its text against alignments to the decoy sentences, with phone
    templates from all those renders. Fills ``aligns``. Returns per recording {'recording', 'text',
    'own', 'chance', 'rel', 'ok' (False: it does not say its transcript; None: not measurable),
    'frames' (per-frame phone mismatch of the own alignment)}."""
    sr = v.inventory.sample_rate
    if dec is None:
        dec = _render_many(v, list(TRANSCRIPT_DECOYS), cache=cache)
    hop, win = int(round(ALIGN_HOP_S * sr)), int(round(0.025 * sr))
    ids: Dict[str, int] = {}
    per_rate: Dict[int, Tuple[_PhoneTemplates, List[Tuple[np.ndarray, np.ndarray]], List[np.ndarray]]] = {}

    def setup(native: int):
        hit = per_rate.get(native)
        if hit is None:
            own = [_align_features(xr, sr, native, True) for xr, _ in cur]
            dfs = [_align_features(xd, sr, native, True) for xd, _ in dec]
            lab_own = [_phone_frames(sg, len(F), hop, win, ids) for F, (_, sg) in zip(own, cur)]
            lab_dec = [_phone_frames(sg, len(F), hop, win, ids) for F, (_, sg) in zip(dfs, dec)]
            tmpl = _PhoneTemplates(own + dfs, lab_own + lab_dec, len(ids))
            hit = (tmpl, list(zip(dfs, lab_dec)), lab_own)
            per_rate[native] = hit
        return hit
    out = []
    for ri, ((xu, text, native, label), xg, (xr, segs)) in enumerate(zip(recs, gated, cur)):
        al = aligns[ri] or _align_path(xr, xg, sr, native)
        aligns[ri] = al
        tmpl, decoys, lab_own = setup(native)
        st = _transcript_stats(al, lab_own[ri], decoys, tmpl)
        ok = None if not math.isfinite(st['rel']) else bool(st['rel'] < TRANSCRIPT_REL_LIMIT)
        fin = lambda x: round(float(x), 4) if math.isfinite(x) else None      # noqa: E731
        out.append({'recording': label, 'text': text, 'own': fin(st['own']), 'chance': fin(st['chance']),
                    'rel': round(st['rel'], 4) if math.isfinite(st['rel']) else None, 'ok': ok, 'frames': st['frames'],
                    'hop': al.hop, 'win': al.win})
        if pr is not None:
            pr.report((ri + 1) / len(recs))
    return out


# =============================================================================================
# adaptation: measurements
# =============================================================================================
def _frame_lsfs(x: np.ndarray, sr: int, hop: int, win: int, order: int) -> Tuple[np.ndarray, np.ndarray]:
    """LSFs of win-sample frames every hop samples, and their log energies."""
    F = A.frames(x, win, hop)
    a, _ = A.lpc_batch(F, order)
    en = 10 * np.log10(np.mean(F * F, axis=1) + 1e-9)
    return _lpc_to_lsf_rows(a), en


def _formant_scale(F_usr: Sequence[float], F_ref: Sequence[float]) -> float:
    """Geometric mean of the F2 and F3 median ratios (LPC-root formants): reported next to the
    envelope warp factor. Root-picked formants under-read shifts (a designed shift of 1.2 reads
    as F2 x1.06), so it is a secondary check only."""
    r = [u / b for u, b in zip(F_usr[1:3], F_ref[1:3]) if u > 0 and b > 0]
    return float(np.exp(np.mean(np.log(r)))) if r else 1.0


MIN_SPEECH_DBFS = -50.0          # adapt_voice: a recording's speech level must be above this
MIN_VOICED_FRAMES = 50           # ... and have at least this many voiced 5 ms pitch frames (0.25 s)
MIN_SPEECH_S = 0.5               # ... and at least this much speech
RECOMMENDED_RATE = 16000         # below this the timbre above ~0.45 x rate cannot be measured (warning)
DUR_RATIO_RANGE = (0.7, 1.4)     # per-recording speaking-rate ratios are limited to this range
NOISY_FLOOR_DB = -25.0           # background within this of the loudest frame: 'noisy recording' warning
# design parameter -> (estimate key, clip low, clip high)
_ADAPT_CLIPS = {'pitch_scale': ('f0_ratio', 0.3, 3.5), 'formant_shift': ('alpha', 0.65, 1.55),
                'tilt_db_per_oct': ('tilt_diff', -10.0, 10.0), 'speed_scale': ('dur_ratio', 0.4, 2.5),
                'loudness_db': ('level_diff', -20.0, 10.0)}
_WARP_SEARCH = (0.7, 1.5)


def _band_match(x: np.ndarray, sr: int, native: int) -> np.ndarray:
    """``x`` (at ``sr``) limited to the band of a recording made at ``native`` Hz, by the same
    path the recording took (resampled to ``native`` and back), so that both are compared over
    the same frequencies. Unchanged when ``native`` >= ``sr``."""
    if native >= sr:
        return x
    y = wavio.resample(wavio.resample(x, sr, native), native, sr)
    if len(y) >= len(x):
        return y[:len(x)]
    return np.concatenate([y, np.zeros(len(x) - len(y))])


def _limits(native: int, sr: int) -> Dict[str, Any]:
    """Analysis limits for a recording made at ``native`` Hz (resampled to ``sr``): the usable
    band edge, the tilt and formant ceilings and the envelope-warp band."""
    edge = 0.45 * min(native, sr)
    return {'band_hz': edge, 'tilt_fmax': min(8000.0, edge), 'formant_fmax': min(5500.0, edge),
            'warp_band': (CROSS_SPEAKER_BAND[0], min(CROSS_SPEAKER_BAND[1], edge))}


def _compare(xu: np.ndarray, xo: np.ndarray, sr: int, native: int) -> Dict[str, Any]:
    """Recording ``xu`` against an engine render ``xo`` of the same text (band-matched to the
    recording first): F0 ratio, envelope warp, formant ratio, tilt difference, speaking-rate ratio
    over speech-only time (one activity threshold for both, above both noise floors) and level
    difference."""
    lim = _limits(native, sr)
    xo = _band_match(xo, sr, native)
    fu, fo = A.f0_stats(xu, sr, fmin=40), A.f0_stats(xo, sr, fmin=40)
    thr = max(A.speech_threshold_db(xu, sr), A.speech_threshold_db(xo, sr))
    du, do = A.active_duration(xu, sr, thr, None), A.active_duration(xo, sr, thr, None)
    return {'weight': max(1, fu['n']), 'f0_ratio': fu['median'] / max(fo['median'], 1e-9),
            'alpha': A.envelope_warp_factor(xo, xu, sr, lo=_WARP_SEARCH[0], hi=_WARP_SEARCH[1], fband=lim['warp_band']),
            'formant_ratio': _formant_scale(A.formants(xu, sr, fmax=lim['formant_fmax'])['freq'],
                                            A.formants(xo, sr, fmax=lim['formant_fmax'])['freq']),
            'tilt_diff': A.spectral_tilt(xu, sr, fmax=lim['tilt_fmax']) - A.spectral_tilt(xo, sr, fmax=lim['tilt_fmax']),
            'dur_ratio_raw': du / max(do, 1e-9),
            'level_diff': A.active_level_db(xu, sr) - A.active_level_db(xo, sr),
            'f0_sd_semitones': (fu['sd_semitones'], fo['sd_semitones']),
            'speech_s': (du, do), 'activity_threshold_db': thr}


def _measure(x: np.ndarray, sr: int, native: Optional[int] = None) -> Dict[str, Any]:
    lim = _limits(native or sr, sr)
    fm = A.formants(x, sr, fmax=lim['formant_fmax'])
    return {'f0_median_hz': A.f0_stats(x, sr, fmin=40)['median'], 'formants_hz': fm['freq'][:3],
            'tilt_db_oct': A.spectral_tilt(x, sr, fmax=lim['tilt_fmax']), 'level_db': A.active_level_db(x, sr),
            'active_s': A.active_duration(x, sr)}


def _recording_label(i: int, text: str, label: Optional[str] = None) -> str:
    if label:
        return str(label)
    t = ' '.join(str(text).split())
    return 'recording %d (%r)' % (i + 1, t if len(t) <= 40 else t[:37] + '...')


def _clip_text(text: str, n: int = 50) -> str:
    t = ' '.join(str(text).split())
    return t if len(t) <= n else t[:n - 3] + '...'


def _short_label(i: int, label: Optional[str] = None) -> str:
    return os.path.basename(str(label)) if label else 'recording %d' % (i + 1)


def _check_recording(x: np.ndarray, sr: int, native: int, label: str, warnings: List[str]) -> Dict[str, Any]:
    """Refuse a recording adapt_voice cannot use (ValidationError naming it) and collect
    warnings for weak ones. Returns its level, noise floor, voiced frames and speech time."""
    lvl = A.active_level_db(x, sr)
    if lvl < MIN_SPEECH_DBFS:
        raise ValidationError('%s is silent or far too quiet (speech level %s dBFS; at least %.0f dBFS is needed): '
                              'check that the microphone is on, not muted and close enough, then record it again'
                              % (label, '%.0f' % lvl if lvl > -150 else '-inf', MIN_SPEECH_DBFS))
    nvo = A.f0_stats(x, sr, fmin=40)['n']
    if nvo < MIN_VOICED_FRAMES:
        raise ValidationError('%s has almost no voiced speech (%d pitch frames of 5 ms; at least %d are needed): '
                              'record the transcript spoken aloud in your normal voice' % (label, nvo, MIN_VOICED_FRAMES))
    sp = A.active_duration(x, sr)
    if sp < MIN_SPEECH_S:
        raise ValidationError('%s has only %.2f s of speech (at least %.1f s is needed)' % (label, sp, MIN_SPEECH_S))
    floor = A.noise_floor_db(x, sr)
    if floor > NOISY_FLOOR_DB:
        warnings.append('%s is noisy (background only %.0f dB below the loudest speech): the estimates may be off; '
                        'record in a quieter room' % (label, -floor))
    return {'level_db': lvl, 'noise_floor_db': floor, 'voiced_frames': nvo, 'speech_s': sp}


# =============================================================================================
# adaptation: unit edges and blending
# =============================================================================================
def _frame_power(coder: _Coder, L: np.ndarray, voiced: np.ndarray, exc_power: np.ndarray) -> np.ndarray:
    """Output power per unit excitation gain of frames with LSF rows ``L``: mean_k W_k / |A(k)|^2
    over every second bin of the FFT (W = the voice's average voiced excitation power for voiced
    frames, flat for the table noise of unvoiced ones); the quantity of
    voiceforge.ms.transform._frame_powers, with |A|^2 from an FFT of the LPC polynomial."""
    nb = coder.N // 4 + 1
    a = _lsf_to_lpc_rows(L)
    H = np.abs(np.fft.rfft(a, 2 * (nb - 1), axis=1)) ** 2
    inv_a2 = 1.0 / np.maximum(H, 1e-12)
    wv = np.asarray(exc_power, np.float64)[::2][:nb]
    return np.where(voiced, (inv_a2 * wv[None, :]).mean(1), inv_a2.mean(1))


def _frame_rms_db(y: np.ndarray, st: np.ndarray) -> np.ndarray:
    return np.array([10 * np.log10(np.mean(y[int(st[f]):int(st[f + 1])] ** 2) + 1e-9) if st[f + 1] > st[f] else -90.0
                     for f in range(len(st) - 1)])


def _requantize(coder: _Coder, L: np.ndarray) -> np.ndarray:
    """Nearest split-VQ indices of LSF rows (sorted and kept inside (0, 0.5) first)."""
    L = np.clip(np.sort(L, axis=1), 1e-3, 0.5 - 1e-3)
    return coder.quantize_rows(L, top=1)[:, :, 0].astype(np.uint8)


def _match_frame_levels(coder: _Coder, u: Unit, target_db: np.ndarray, iters: int = 2) -> None:
    """Scale the frame gains of ``u`` (in place) so its decoded frame levels approach ``target_db``
    (a frame's level also depends on the filter memory from the previous frame, hence a couple of
    passes)."""
    st = np.concatenate([[0], np.cumsum(np.abs(u.period.astype(np.int64)))])
    for _ in range(iters):
        cur = _frame_rms_db(_decode_fast(coder, u), st)
        k = np.clip(10 ** ((target_db - cur) / 20.0), 0.05, 20.0)
        u.gain = np.maximum(u.gain.astype(np.float64) * k, 1e-3).astype(np.float32)


def _edge_weights(st: np.ndarray, edge: int, flat: float = 0.0) -> Tuple[np.ndarray, np.ndarray]:
    """Per frame: weight of the start edge (1 at sample 0 and over the first ``flat`` x ``edge``
    samples, then falling to 0 at ``edge``) and of the end edge."""
    c = (st[:-1] + st[1:]) / 2.0
    n = float(st[-1])
    f0 = float(np.clip(flat, 0.0, 0.95)) * edge
    span = max(edge - f0, 1.0)
    ws = np.clip(1.0 - (c - f0) / span, 0.0, 1.0)
    we = np.clip(1.0 - (n - c - f0) / span, 0.0, 1.0)
    return ws, we


def _edge_db(y: np.ndarray, start: bool, n: int) -> float:
    seg = y[:n] if start else y[len(y) - n:]
    return 10 * np.log10(np.mean(seg * seg) + 1e-9)


def _edge_tilt(y: np.ndarray, sr: int, start: bool, n: int) -> float:
    """Spectral tilt (dB/oct, 300-5000 Hz) of the first / last ``n`` samples."""
    seg = y[:n] if start else y[len(y) - n:]
    if len(seg) < 64 or not np.any(seg):
        return 0.0
    nfft = 1 << int(np.ceil(np.log2(max(len(seg), 256))))
    P = np.abs(np.fft.rfft(seg * np.hanning(len(seg)), nfft)) ** 2
    fr = np.arange(len(P)) * sr / nfft
    edges = 300.0 * 2.0 ** (np.arange(0, np.log2(5000 / 300.0) + 1e-9, 0.5))
    cs, ls = [], []
    for a, b in zip(edges[:-1], edges[1:]):
        m = (fr >= a) & (fr < b)
        if m.any():
            cs.append(np.log2(np.sqrt(a * b)))
            ls.append(10 * np.log10(np.mean(P[m]) + 1e-12))
    return float(np.polyfit(cs, ls, 1)[0]) if len(cs) >= 2 else 0.0


def _tilt_lsfs(L: np.ndarray, tilt_db: np.ndarray, sr: int, order: int) -> np.ndarray:
    """LSF rows whose envelopes are those of ``L`` times a tilt of ``tilt_db`` dB/oct (around
    1 kHz, per row): power envelope -> tilt -> LPC refit -> LSF."""
    from .transform import lpc_from_power, lsf_power_response
    nb = 257
    P = 1.0 / np.maximum(lsf_power_response(L, nb), 1e-12)
    f = np.maximum(np.arange(nb) * (sr / 2.0) / (nb - 1), 50.0)
    T = 10 ** (tilt_db[:, None] * np.log2(f / 1000.0)[None, :] / 10.0)
    a, _ = lpc_from_power(P * T, order)                                # half spectrum 0..pi
    return _lpc_to_lsf_rows(a)


def smooth_unit_edges(voice, unit: Unit, ref: Unit, edge_s: float = 0.03, amount: float = 0.7,
                      level: bool = True, tilt: bool = True, spectral: bool = True, max_db: float = 6.0,
                      level_amount: Optional[float] = None, level_edge_s: Optional[float] = None,
                      level_flat: float = 0.0) -> Unit:
    """A copy of ``unit`` whose first and last ``edge_s`` seconds are moved toward the edges of
    ``ref`` (the converted stock unit it replaces), so that it joins the voice's other units the
    way that unit did. Everything happens in the coded domain and is ramped (weight 1 at the very
    edge, 0 at ``edge_s`` in, at most 40 % of the unit), scaled by ``amount``:

    * spectral: the edge frames' LSFs are interpolated toward the mean LSF vector of ``ref``'s
      matching edge, then re-quantised;
    * tilt: the remaining difference in spectral tilt (dB/oct, 300-5000 Hz) of the decoded edges
      is applied to the edge envelopes (LPC refit of the tilted power envelope);
    * level: the edge level relative to the unit's mean level is matched to ``ref``'s (at most
      ``max_db``); the frame gains also compensate the envelope edits. ``level_amount`` (default
      ``amount``), ``level_edge_s`` (default ``edge_s``) and ``level_flat`` (the share of the
      edge that gets the full weight before the ramp starts) shape this part separately.

    The middle of the unit is unchanged. The unit's overall level is set later from its Senone
    (:func:`replace_units`)."""
    inv = _inv(voice)
    coder = _coder_for(inv)
    sr = inv.sample_rate
    u = copy.deepcopy(unit)
    if u.n_frames == 0 or ref.n_frames == 0:
        return u
    st = np.concatenate([[0], np.cumsum(np.abs(u.period.astype(np.int64)))])
    st_r = np.concatenate([[0], np.cumsum(np.abs(ref.period.astype(np.int64)))])
    n_u, n_r = int(st[-1]), int(st_r[-1])
    E = int(min(edge_s * sr, 0.4 * n_u))
    Er = int(min(edge_s * sr, 0.4 * n_r))
    if E < 16 or Er < 16:
        return u
    y0 = _decode_fast(coder, u)
    yr = _decode_fast(coder, ref)
    db0 = _frame_rms_db(y0, st)
    ws, we = _edge_weights(st, E)
    ws, we = amount * ws, amount * we
    L = unit_lsf(inv, u).astype(np.float64)
    Lr = unit_lsf(inv, ref).astype(np.float64)
    if spectral:
        cr = (st_r[:-1] + st_r[1:]) / 2.0
        r_start = Lr[cr < Er].mean(0) if np.any(cr < Er) else Lr[0]
        r_end = Lr[cr > n_r - Er].mean(0) if np.any(cr > n_r - Er) else Lr[-1]
        L = L + ws[:, None] * (r_start - L) + we[:, None] * (r_end - L)
    if tilt:
        tmp = copy.deepcopy(u)
        tmp.lsf_idx = _requantize(coder, L)
        yt = _decode_fast(coder, tmp)
        d0 = _edge_tilt(yr, sr, True, Er) - _edge_tilt(yt, sr, True, E)
        d1 = _edge_tilt(yr, sr, False, Er) - _edge_tilt(yt, sr, False, E)
        td = np.clip(d0, -6, 6) * ws + np.clip(d1, -6, 6) * we
        rows = np.nonzero(np.abs(td) > 0.05)[0]
        if len(rows):
            L[rows] = _tilt_lsfs(L[rows], td[rows], sr, inv.lpc_order)
    if spectral or tilt:
        u.lsf_idx = _requantize(coder, L)
    target = db0.copy()
    if level:
        EL = int(min((level_edge_s if level_edge_s is not None else edge_s) * sr, 0.4 * n_u))
        ELr = int(min((level_edge_s if level_edge_s is not None else edge_s) * sr, 0.4 * n_r))
        la = amount if level_amount is None else float(level_amount)
        if EL >= 16 and ELr >= 16:
            ls, le = _edge_weights(st, EL, level_flat)
            mean_u = 10 * np.log10(np.mean(y0 * y0) + 1e-9)
            mean_r = 10 * np.log10(np.mean(yr * yr) + 1e-9)
            ds = np.clip((_edge_db(yr, True, ELr) - mean_r) - (_edge_db(y0, True, EL) - mean_u), -max_db, max_db)
            de = np.clip((_edge_db(yr, False, ELr) - mean_r) - (_edge_db(y0, False, EL) - mean_u), -max_db, max_db)
            target = target + la * (ds * ls + de * le)
    _match_frame_levels(coder, u, target)
    return u


def blend_units(voice, stock: Unit, user: Unit, blend: float) -> Unit:
    """A unit between ``stock`` (blend 0, returned as is) and ``user`` (blend 1).

    In between, the frames (periods, voicing and excitation codes) are those of the unit with
    the larger weight, and each frame's LSFs and level are interpolated with the matching frames
    of the other unit (DTW on the LSFs plus relative time): LSF = (1-b) LSF_stock + b LSF_user,
    re-quantised; level in dB likewise, relative to each unit's mean level. The excitation (the
    voice source) is not interpolated, so it switches at 0.5; the spectral envelope and level
    move smoothly. Approximate: the result is re-quantised with the voice's codebooks."""
    b = float(blend)
    if not 0.0 <= b <= 1.0:
        raise ValidationError('blend must be between 0 and 1, not %r' % (blend,))
    if b <= 0.0:
        return copy.deepcopy(stock)
    if b >= 1.0:
        return copy.deepcopy(user)
    inv = _inv(voice)
    coder = _coder_for(inv)
    dom, oth, w = (user, stock, 1.0 - b) if b >= 0.5 else (stock, user, b)
    u = copy.deepcopy(dom)
    st_d = np.concatenate([[0], np.cumsum(np.abs(dom.period.astype(np.int64)))])
    st_o = np.concatenate([[0], np.cumsum(np.abs(oth.period.astype(np.int64)))])
    if u.n_frames == 0 or oth.n_frames == 0:
        return u
    td = ((st_d[:-1] + st_d[1:]) / 2.0) / max(st_d[-1], 1)
    to = ((st_o[:-1] + st_o[1:]) / 2.0) / max(st_o[-1], 1)
    Ld = unit_lsf(inv, dom).astype(np.float64)
    Lo = unit_lsf(inv, oth).astype(np.float64)
    # frames matched by DTW on the LSFs (kHz) with the relative time as an extra feature, so that a
    # frame meets the spectrally corresponding frame of the other unit, not just the one at the
    # same fraction of the unit
    sr_k = inv.sample_rate / 1000.0
    path, _ = A.dtw(np.concatenate([Ld * sr_k, 4.0 * td[:, None]], axis=1),
                    np.concatenate([Lo * sr_k, 4.0 * to[:, None]], axis=1))
    cnt = np.maximum(np.bincount(path[:, 0], minlength=len(Ld)), 1)
    Lo_m = np.stack([np.bincount(path[:, 0], weights=Lo[path[:, 1], k], minlength=len(Ld)) for k in range(Lo.shape[1])],
                    axis=1) / cnt[:, None]
    u.lsf_idx = _requantize(coder, (1 - w) * Ld + w * Lo_m)
    yd, yo = _decode_fast(coder, dom), _decode_fast(coder, oth)
    dd, do = _frame_rms_db(yd, st_d), _frame_rms_db(yo, st_o)
    md = 10 * np.log10(np.mean(yd * yd) + 1e-9)
    mo = 10 * np.log10(np.mean(yo * yo) + 1e-9)
    do_m = np.bincount(path[:, 0], weights=do[path[:, 1]], minlength=len(Ld)) / cnt
    target = md + (1 - w) * (dd - md) + w * (do_m - mo)
    _match_frame_levels(coder, u, target)
    return u


# =============================================================================================
# adaptation: recorded units (alignment, encoding, quality score, fallback)
# =============================================================================================
UNIT_OFFSETS = (-6, -3, 0, 3)     # pulse offsets tried around the voice's own median (closed loop)
MIN_UNIT_SPAN_S = 0.025           # shorter recorded spans are not used as units
CANDIDATES_PER_UNIT = 2           # occurrences of a unit encoded and scored (best pre-scores first)
SMOOTH_PARAMS: Dict[str, Any] = {}  # smooth_joins: keyword arguments for smooth_unit_edges (its defaults)
#: weight of each quality component in the per-unit score (weighted geometric mean)
SCORE_WEIGHTS = {'align': 1.0, 'duration': 1.0, 'level': 0.7, 'noise': 0.7, 'fidelity': 1.0, 'spectrum': 1.5,
                 'voicing': 1.0, 'content': 3.0}
SCORE_HELP = {
    'align': 'how well the recording matched the engine render at this unit (DTW cost against the prompt median)',
    'duration': 'recorded length against the engine\'s length for the unit (far off = probably misaligned)',
    'level': 'loudness relative to the rest of the prompt, against the same for the engine render',
    'noise': 'how far the unit stands above the background noise of the recording',
    'fidelity': 'how exactly the voice\'s codebooks reproduce the recorded unit (segmental SNR / spectral distance)',
    'spectrum': 'how close the recorded unit\'s spectrum is to the engine\'s unit, against the other units of its class',
    'voicing': 'whether the recorded unit is voiced where the engine\'s unit is (and not where it is not)',
    'content': 'whether the recording sounds like this phone here (template match against the adapted voice; low = '
               'probably another word, a slip or a misread)',
}


#: 'content' part: the smoothed :func:`_content_levels` value at which it is 0 and 1. Measured
#: (docs/VOICE_DESIGN.md 7.5; seven speakers, one-word misreads): 3 % of correctly read units reach
#: 0.9 and 35 % of misread ones; 9 % / 59 % reach 0.6.
CONTENT_RAMP = (0.9, 0.4)
CONTENT_WINDOW = 2                # ... mean over the unit and this many units on either side


def _content_level(chk: Optional[Dict[str, Any]], ua: int, ub: int) -> Optional[float]:
    """Phone mismatch of the recording span ua..ub (median of the transcript check's per-frame
    values, :func:`_transcript_stats`) on the take's own scale: 0 = the take's median, 1 = the
    level of an unrelated sentence. None without a check, and for a take the check did not accept:
    its own level is about that of unrelated sentences, so there is no scale between the two (a
    take just below that level got values far beyond 0..1). The adapt step leaves such a take out
    anyway."""
    if not chk or chk.get('frames') is None or chk.get('ok') is not True:
        return None
    own, chance = chk.get('own'), chk.get('chance')
    if own is None or chance is None or not (math.isfinite(own) and math.isfinite(chance)) or chance <= own:
        return None
    g = chk['frames']
    hop, win = int(chk['hop']), int(chk['win'])
    j0 = int(np.clip(round((ua - win / 2.0) / hop), 0, len(g)))
    j1 = int(np.clip(round((ub - win / 2.0) / hop), j0 + 1, len(g)))
    seg = g[j0:j1]
    if not np.any(np.isfinite(seg)):
        return None
    return float((np.nanmedian(seg) - own) / (chance - own))


def _content_levels(chk: Optional[Dict[str, Any]], spans: Sequence[Dict[str, Any]],
                    window: int = CONTENT_WINDOW) -> List[Optional[float]]:
    """:func:`_content_level` of every unit span of a take (silences None), averaged over the
    unit and ``window`` units on either side. A slip or a misread word changes several units in a
    row, while one unit can read high by chance; the average cuts the correctly read units that
    look wrong (14 % -> 3 % above 0.9) and keeps most of the misread ones (45 % -> 35 %)."""
    raw = [(_content_level(chk, s['ua'], max(s['ub'], s['ua'] + 1)) if s['unit'] > 0 else None) for s in spans]
    idx = [k for k, q in enumerate(raw) if q is not None]
    vals = np.array([raw[k] for k in idx], np.float64)
    out: List[Optional[float]] = [None] * len(spans)
    for n, k in enumerate(idx):
        out[k] = float(np.mean(vals[max(0, n - window):n + window + 1]))
    return out


def _ramp(v: float, bad: float, good: float) -> float:
    """0 at ``bad``, 1 at ``good``, linear in between (either direction)."""
    if not math.isfinite(v):
        return 0.0
    return float(np.clip((v - bad) / (good - bad), 0.0, 1.0))


def _score(parts: Dict[str, float]) -> float:
    ws = [(SCORE_WEIGHTS.get(k, 1.0), max(float(s), 0.02)) for k, s in parts.items() if s is not None]
    if not ws:
        return 0.0
    tot = sum(w for w, _ in ws)
    return float(math.exp(sum(w * math.log(s) for w, s in ws) / tot))


def _mean_mfcc(x: np.ndarray, sr: int, fmax: float) -> np.ndarray:
    if len(x) < int(0.025 * sr):
        x = np.concatenate([x, np.zeros(int(0.025 * sr) - len(x))])
    C = A.mfcc(x, sr, hop_s=0.005, fmax=fmax, deltas=False, cmvn=False)
    return C[:, 1:].mean(0) if len(C) else np.zeros(12)


def _recording_marks(x: np.ndarray, sr: int, unvoiced_len: int, pulse_offset: int,
                     period_range: Optional[Tuple[float, float]], cache: bool = True) -> Analysis:
    """Pitch marks and frames of a whole (gated) recording, zero-frequency-filter epochs (cached)."""
    key = _sha(x, sr, unvoiced_len, pulse_offset, period_range)
    hit = _ANALYSES.get(key) if cache else None
    if hit is None:
        hit = analyze(x, sr, sr, unvoiced_len=unvoiced_len, pulse_offset=pulse_offset, period_range=period_range,
                      full_scale=32768.0, marks='zff')
        if cache:
            _ANALYSES.put(key, hit)
    return hit


def _unit_label(v: Any, uid: int) -> str:
    try:
        return v.unit_label(uid)
    except Exception:
        return 'unit%d' % uid


def _replace_stage(v, recs: Sequence[Tuple[np.ndarray, str, int, str]], gated: Sequence[np.ndarray],
                   cur: Sequence[Tuple[np.ndarray, List[Seg]]], aligns: Sequence[Optional[_Alignment]],
                   pr: _Progress, lo: float, hi: float, blend: float, threshold: float, smooth: bool,
                   workers: Optional[int], cache: bool, skip: Sequence[int] = (),
                   checks: Optional[Sequence[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Cut, encode, score and install the speaker's units (``adapt_voice(replace_units=True)``).

    1. Every recording is aligned to the adapted voice's render of its text (mel-cepstral DTW;
       :func:`_align_path`), which gives each unit of the engine's exact unit list (segment dump)
       its stretch of the recording. The recording's pitch marks come from zero-frequency
       filtering over the whole take (:func:`_recording_marks`), and each stretch is snapped to
       the frame boundaries, so a unit holds whole pitch periods.
    2. Each occurrence gets a pre-score (alignment cost, duration ratio, relative level, distance
       from the noise floor); the best :data:`CANDIDATES_PER_UNIT` of each unit are encoded in
       parallel (:func:`_run_jobs`) and scored again (coding fidelity, spectral distance to the
       engine's unit within its phone class, voicing agreement). The score is the weighted
       geometric mean of the components (:data:`SCORE_WEIGHTS`, 0..1).
    3. Units whose best score is below ``threshold`` keep the converted stock unit; the others are
       smoothed at the edges (:func:`smooth_unit_edges`, ``smooth``), blended (:func:`blend_units`)
       and installed with their Senone level (:func:`_install_unit`)."""
    from .transform import phone_class
    t0 = time.perf_counter()
    inv = v.inventory
    sr = inv.sample_rate
    stats = _voice_frame_stats(inv)
    base_off, uvl = int(stats['pulse_offset']), int(stats['unvoiced_len'])
    allg = np.concatenate([g for g in gated])
    spk_range = speaker_period_range(allg, sr, sr, full_scale=32768.0)
    span = hi - lo
    pr.stage(lo, lo + 0.12 * span, 'aligning the recordings unit by unit')
    cands: List[Dict[str, Any]] = []
    rec_ans: List[List[Analysis]] = []
    skip = set(skip)
    for ri, ((xu, text, native, label), xg, (xr, segs)) in enumerate(zip(recs, gated, cur)):
        if ri in skip:
            rec_ans.append([])
            pr.report((ri + 1) / len(recs))
            continue
        al = aligns[ri] or _align_path(xr, xg, sr, native)
        chk = checks[ri] if checks else None
        an0 = _recording_marks(xg, sr, uvl, base_off + UNIT_OFFSETS[0], spk_range, cache)
        rec_ans.append([an0] + [an0.reframe(base_off + o) for o in UNIT_OFFSETS[1:]])
        en = A.frame_energy_db(xg, sr)
        floor_abs = float(np.percentile(en, 10))
        lvl_rec, lvl_ren = A.active_level_db(xg, sr), A.active_level_db(xr, sr)
        spans = _align_units(xr, segs, xg, sr, native, al)
        qs = _content_levels(chk, spans)
        costs = [s['cost'] for s in spans if s['unit'] > 0]
        med = float(np.median(costs)) if costs else 1.0
        rhash = _sha(xg)
        for s, q in zip(spans, qs):
            uid = s['unit']
            if uid <= 0 or uid > inv.n_units or inv.units[uid] is None:
                continue
            ua, ub, ra, rb = s['ua'], s['ub'], s['ra'], s['rb']
            if ub - ua < int(MIN_UNIT_SPAN_S * sr) or rb - ra < 16:
                continue
            su, sr_ = xg[ua:ub], xr[ra:rb]
            lu = 10 * np.log10(np.mean(su * su) / A.FULL_SCALE ** 2 + 1e-20)
            lr = 10 * np.log10(np.mean(sr_ * sr_) / A.FULL_SCALE ** 2 + 1e-20)
            parts = {'align': _ramp(s['cost'] / max(med, 1e-9), 2.0, 1.2),
                     'duration': _ramp(abs(math.log2(max(ub - ua, 1) / max(rb - ra, 1))), 1.4, 0.6),
                     'level': _ramp(abs((lu - lvl_rec) - (lr - lvl_ren)), 18.0, 8.0),
                     'noise': _ramp(10 * np.log10(np.mean(su * su) + 1e-9) - floor_abs, 6.0, 20.0)}
            if q is not None:
                parts['content'] = _ramp(q, CONTENT_RAMP[0], CONTENT_RAMP[1])
            cands.append({'rec': ri, 'unit': uid, 'name': s['name'], 'ua': ua, 'ub': ub, 'ra': ra, 'rb': rb,
                          'parts': parts, 'pre': _score(parts), 'rhash': rhash, 'native': native, 'content_q': q})
        pr.report((ri + 1) / len(recs))
    by_unit: Dict[int, List[Dict[str, Any]]] = {}
    for c in cands:
        by_unit.setdefault(c['unit'], []).append(c)
    kept: List[Dict[str, Any]] = []
    for uid, lst in by_unit.items():
        lst.sort(key=lambda c: -c['pre'])
        kept += lst[:CANDIDATES_PER_UNIT]
    jobs = []
    for k, c in enumerate(kept):
        ans = [an.slice(c['ua'], c['ub'])[0] for an in rec_ans[c['rec']]]
        ans = [a for a in ans if a.n_frames > 0 and len(a.x) > 0]
        if not ans:
            continue
        c['job'] = k
        jobs.append({'key': k, 'analyses': ans, 'index': c['unit'], 'refine_lsf': True, 'passes': 2,
                     'voicing_snr_db': 5.0, 'decode': True, 'return_x': True,
                     'cache_key': _sha(c['rhash'], c['ua'], c['ub'], UNIT_OFFSETS, base_off, uvl, spk_range, c['unit'],
                                       LSF_SEARCH) if cache else None})
    pr.stage(lo + 0.12 * span, lo + 0.80 * span, 'encoding %d recorded units' % len(jobs))
    t_enc = time.perf_counter()
    res = _run_jobs(inv, jobs, workers, pr, 'encoding recorded units')
    t_enc = time.perf_counter() - t_enc
    pr.stage(lo + 0.80 * span, lo + 0.86 * span, 'scoring the recorded units')
    coder = _coder_for(inv)
    spec_d: Dict[str, List[float]] = {}
    for c in kept:
        r = res.get(c.get('job'))
        if r is None:
            continue
        unit, x, y = r['unit'], r['x'], r['y']
        native = c['native']
        st = np.concatenate([[0], np.cumsum(np.abs(unit.period.astype(np.int64)))])
        mask = np.zeros(len(x), bool)
        for f in range(unit.n_frames):
            if unit.period[f] > 0:
                mask[st[f]:st[f + 1]] = True
        vf_u = float(mask.mean()) if len(mask) else 0.0
        su = stock_u = inv.units[c['unit']]
        vf_s = float(np.abs(su.period[su.period > 0]).sum() / max(su.n_samples, 1))
        snr_v = A.seg_snr(x, y, mask=mask) if vf_u > 0.2 else None
        lsd = A.log_spectral_distance(x, y, nfft=256, hop=64) if vf_u < 0.8 else None
        fid_v = _ramp(snr_v, 0.0, 8.0) if snr_v is not None else None
        fid_u = _ramp(lsd, 16.0, 8.0) if lsd is not None else None
        if fid_v is not None and fid_u is not None:
            fid = vf_u * fid_v + (1 - vf_u) * fid_u
        else:
            fid = fid_v if fid_v is not None else (fid_u if fid_u is not None else 0.0)
        c['parts'].update(fidelity=fid, voicing=_ramp(abs(vf_u - vf_s), 0.75, 0.3))
        fmax = 0.45 * min(native, sr)
        xr = cur[c['rec']][0]
        d = float(np.sqrt(np.sum((_mean_mfcc(x, sr, fmax) - _mean_mfcc(
            _band_match(xr[c['ra']:c['rb']], sr, native), sr, fmax)) ** 2)))
        c['spec_dist'] = d
        c['class'] = phone_class(c['name'])
        spec_d.setdefault(c['class'], []).append(d)
        c['enc'] = r
        c['snr_db'] = A.snr_db(x, y)
        c['segsnr_db'] = snr_v
        c['voiced_frac'] = vf_u
        c['stock_voiced_frac'] = vf_s
    med_spec = {k: float(np.median(v_)) for k, v_ in spec_d.items()}
    best: Dict[int, Dict[str, Any]] = {}
    for c in kept:
        if 'enc' not in c:
            continue
        c['parts']['spectrum'] = _ramp(c['spec_dist'] / max(med_spec.get(c['class'], 1.0), 1e-9), 2.2, 1.3)
        c['score'] = _score(c['parts'])
        b = best.get(c['unit'])
        if b is None or c['score'] > b['score']:
            best[c['unit']] = c
    pr.stage(lo + 0.86 * span, hi, 'installing the recorded units')
    off = e2_offset(v)
    med_amp = float(np.median([r.gain for r in v.senones.records])) if v.senones.records else 1.0
    rows: List[Dict[str, Any]] = []
    used = 0
    snrs, segsnrs = [], []
    for i, (uid, c) in enumerate(sorted(best.items())):
        weakest = min(c['parts'].items(), key=lambda kv: kv[1])
        ok = c['score'] >= threshold
        row = {'unit': uid, 'label': _unit_label(v, uid), 'phone': c['name'], 'recording': recs[c['rec']][3],
               'recording_index': c['rec'], 'text': recs[c['rec']][1], 'start_s': c['ua'] / sr, 'end_s': c['ub'] / sr,
               'score': round(c['score'], 3), 'parts': {k: round(float(s), 3) for k, s in c['parts'].items()},
               'snr_db': round(float(c['snr_db']), 2),
               'segsnr_db': None if c['segsnr_db'] is None else round(float(c['segsnr_db']), 2),
               'candidates': len(by_unit.get(uid, [])), 'used': False, 'reason': '',
               'content_q': None if c.get('content_q') is None else round(float(c['content_q']), 3)}
        if not ok:
            row['reason'] = 'score %.2f below %.2f (weakest: %s)' % (c['score'], threshold, weakest[0])
        elif blend <= 0.0:
            row['reason'] = 'blend 0: the converted stock unit is kept'
        else:
            unit = c['enc']['unit']
            stock = inv.units[uid]
            if smooth:
                unit = smooth_unit_edges(inv, unit, stock, **SMOOTH_PARAMS)
            if blend < 1.0:
                unit = blend_units(inv, stock, unit, blend)
            row.update(_install_unit(v, uid, unit, off, med_amp, True, match_old=True))
            row['used'] = True
            used += 1
            snrs.append(c['snr_db'])
            if c['segsnr_db'] is not None:
                segsnrs.append(c['segsnr_db'])
        rows.append(row)
        if i % 16 == 0:
            pr.report(i / max(1, len(best)))
    bad = [r for r in rows if not r['used'] and r['reason'].startswith('score')]
    by_rec: Dict[int, List[Dict[str, Any]]] = {}
    for r in bad:
        by_rec.setdefault(r['recording_index'], []).append(r)
    rerecord = [{'recording': recs[ri][3], 'text': recs[ri][1], 'units': [], 'phones': [], 'times_s': [],
                 'worst_score': 0.0, 'count': 0, 'reason': 'transcript',
                 'message': 'does not seem to say its transcript; none of its units were used'}
                for ri in sorted(skip)]
    rerecord += [{'recording': recs[ri][3], 'text': recs[ri][1], 'units': [r['label'] for r in lst],
                  'phones': [r['phone'] for r in lst],
                  'times_s': [[round(r['start_s'], 3), round(r['end_s'], 3)] for r in lst],
                  'worst_score': min(r['score'] for r in lst), 'count': len(lst), 'reason': 'score',
                  'message': '%d unit(s) scored below %.2f' % (len(lst), threshold)}
                 for ri, lst in sorted(by_rec.items(), key=lambda kv: -len(kv[1]))]
    scores = [r['score'] for r in rows]
    summary = {'units': used, 'scored': len(rows), 'fallback': len(bad), 'candidates': len(cands),
               'recordings_left_out': [recs[ri][3] for ri in sorted(skip)],
               'encoded': len(jobs), 'snr_db_median': float(np.median(snrs)) if snrs else None,
               'segsnr_voiced_db_median': float(np.median(segsnrs)) if segsnrs else None,
               'score_median': float(np.median(scores)) if scores else None, 'blend': blend,
               'threshold': threshold, 'smooth_joins': bool(smooth),
               'workers': workers if workers else default_workers(len(jobs)),
               'encode_seconds': round(t_enc, 2), 'seconds': round(time.perf_counter() - t0, 2)}
    return {'replaced': summary, 'units': rows, 'rerecord': rerecord}


_DESIGNS = _LRU(3)           # (voice key, design) -> designed voice (apply_design is the slowest global step)


def _designed(voice, design, apply_design: Callable[..., Any], cache: bool) -> Tuple[Any, Dict[str, Any]]:
    """apply_design(voice, design) with a small in-memory cache: an adaptation re-run with the same
    recordings (another blend, threshold or the unit step switched on) reuses the designed voice;
    the copy handed out gets a fresh GUID, like every apply_design result."""
    from .transform import design_to_dict
    key = _sha(_voice_key(voice), sorted(design_to_dict(design).items())) if cache else None
    hit = _DESIGNS.get(key) if key else None
    if hit is not None:
        v = hit[0].clone(name=design.name, new_guid=True)
        return v, copy.deepcopy(hit[1])
    v, drep = apply_design(voice, design, return_report=True)
    if key:
        _DESIGNS.put(key, (copy.deepcopy(v), copy.deepcopy(drep)))
    return v, drep


# =============================================================================================
# adaptation: the whole procedure
# =============================================================================================
def adapt_voice(voice, recordings: Sequence[Tuple[Any, ...]], strength: float = 1.0,
                replace_units: bool = False, per_class: bool = True, name: Optional[str] = None,
                min_class_frames: int = 30, adapt_speed: bool = True, adapt_level: bool = True,
                global_iterations: int = 1, *, blend: float = 1.0, quality_threshold: float = 0.7,
                noise_gate: bool = True, smooth_joins: bool = True, check_transcripts: bool = True,
                workers: Optional[int] = None,
                progress: Optional[ProgressFn] = None, cancel: Optional[CancelFn] = None,
                cache: bool = True) -> Tuple[Any, Dict[str, Any]]:
    """Make ``voice`` sound like the speaker of ``recordings`` = [(pcm, sr, text), ...] (a fourth
    item, e.g. the file name, labels the recording in messages). The parameters are described,
    with ranges and one-line help, in :data:`ADAPT_PARAMS`.

    Needs the original engine (:mod:`voiceforge.engines.sapi4`) to render the base voice for each
    text (renders are cached in memory and in ``<work folder>/adapt_cache``, and several run at
    once). Each recording is checked first: a speech level below :data:`MIN_SPEECH_DBFS`, fewer
    than :data:`MIN_VOICED_FRAMES` voiced pitch frames or less than :data:`MIN_SPEECH_S` of
    speech raises ValidationError naming it (a muted microphone, a wrong file). Recordings below
    16 kHz or with a loud background are used with a warning. Every comparison is made over the
    recording's own band: the engine renders are passed through the recording's sample rate
    (:func:`_band_match`) and the tilt, formants and envelope warp are measured only up to
    0.45 x that rate, so a band-limited recording does not read as a darker voice. With
    ``noise_gate`` a light spectral gate (:func:`voiceforge.ms.analysis.noise_gate`) removes
    steady background noise before the per-class and unit steps (clean recordings pass
    unchanged; the global estimates use the recordings as they are). Steps (each scaled by
    ``strength`` in the log domain):

    1. Global: F0 median ratio -> pitch_scale; vocal-tract scale = envelope warp factor over
       300-3500 Hz (:func:`voiceforge.ms.analysis.envelope_warp_factor`, searched in 0.7..1.5) ->
       formant_shift; LTAS tilt difference -> tilt_db_per_oct; speaking-rate ratio -> speed_scale;
       active level difference -> loudness_db. The speaking rate is the ratio of speech-only time
       (20 ms frames above one activity threshold that clears both signals' noise floors,
       :func:`voiceforge.ms.analysis.speech_threshold_db`), limited per recording to
       :data:`DUR_RATIO_RANGE` and combined by the median, so a pause or one slow take cannot
       dominate. F0 and warp are weighted geometric means (weights: voiced frames), tilt and level
       weighted means. Applied with :func:`voiceforge.ms.transform.apply_design` (new GUID). With
       ``global_iterations`` > 1 the adapted voice is rendered and measured again and the median
       residual ratios (clipped to 0.85..1.18) are folded into the parameters (the design is
       re-applied to the base, never stacked). Off by default: across speakers the warp estimate
       is multi-modal and the Sam -> Mary demo got worse with a second pass (cepstral distance
       0.86 -> 0.91).
    *  Transcript check (``check_transcripts``, with ``per_class`` or ``replace_units``): the
       adapted voice renders every text and six unrelated sentences (:data:`TRANSCRIPT_DECOYS`);
       each recording is aligned to its own render and to the unrelated ones, and its frames are
       compared with phone templates cut from all those renders (:func:`_transcript_stats`). A
       recording that matches its own text no more than 15 % better than unrelated text
       (:data:`TRANSCRIPT_REL_LIMIT`) does not say its transcript: it is left out of the per-class
       and unit steps, the global design is made again from the other recordings, and
       ``report['transcript']`` / ``report['rerecord']`` / a warning name it. Within the other
       takes, each unit's phone match feeds the 'content' part of its score (a misread word).
    2. ``per_class``: the adapted voice is rendered again and aligned to each recording by DTW
       on 5 ms mel cepstra (:func:`_align_path`); within the engine's phone segments (segment
       dump) the aligned 10 ms frames give a mean LSF difference per phone class (vowel, nasal,
       liquid, glide, fricative, stop, affricate; at least ``min_class_frames`` frames). Every
       frame of every unit of that class is shifted by it and re-quantised (approximate), with
       per-frame level compensation. Recordings below 16 kHz are left out of this step (their
       LSFs describe a different band than the voice's; a warning says so).
    3. ``replace_units``: the speaker's own audio becomes the units the engine used for the
       recordings' texts (:func:`_replace_stage`): unit-by-unit alignment on the exact unit list
       of the segment dump, zero-frequency-filter pitch marks, parallel encoding, a quality
       score per unit (:data:`SCORE_WEIGHTS`) with automatic fallback to the converted stock unit
       below ``quality_threshold``, edge smoothing (``smooth_joins``) and ``blend`` (0 = converted
       stock unit, 1 = the recorded unit). ``report['units']`` has every unit's score and parts,
       ``report['rerecord']`` the prompts whose units fell back (``reason`` 'score') or that do not
       say their transcript (``reason`` 'transcript').

    ``progress(fraction, message)`` is called along the way; ``cancel`` (a callable returning
    True, or a threading.Event) stops the work with :class:`AdaptCancelled` (the input voice is
    never modified). ``workers``: encoding processes (None/0 = automatic). ``cache``: reuse
    renders, analyses and encoded units from earlier calls (results are identical).

    An estimate beyond the range a design step accepts is limited and reported as a warning.
    Warnings are logged and listed in ``report['warnings']``; ``report['timing']`` has the
    seconds per stage.

    Returns (voice, report) with the estimates, what was applied, and measurements (F0 median,
    F1-F3, tilt, level, cepstral DTW distance) of the base, the recordings and the adapted voice
    on the same texts and band (warp / formant ratio 1.0 = same formants as the recording)."""
    from .transform import VoiceDesign, apply_design, phone_class, average_excitation_power
    t_all = time.perf_counter()
    timing: Dict[str, float] = {}
    pr = _Progress(progress, cancel)
    if not recordings:
        raise ValidationError('adapt_voice needs at least one (pcm, sr, text) recording')
    try:
        blend = float(blend)
        quality_threshold = float(quality_threshold)
    except (TypeError, ValueError):
        raise ValidationError('blend and quality_threshold must be numbers') from None
    if not 0.0 <= blend <= 1.0:
        raise ValidationError('blend must be between 0 and 1, not %g' % blend)
    if not 0.0 <= quality_threshold <= 1.0:
        raise ValidationError('quality_threshold must be between 0 and 1, not %g' % quality_threshold)
    pr.stage(0.0, 0.02, 'checking %d recording(s)' % len(recordings))
    inv0 = voice.inventory
    sr = inv0.sample_rate
    warnings: List[str] = []
    recs: List[Tuple[np.ndarray, str, int, str]] = []          # (signal at sr, text, native rate, label)
    low_rate: List[Tuple[str, int]] = []
    for i, item in enumerate(recordings):
        if not isinstance(item, (tuple, list)) or len(item) not in (3, 4):
            raise ValidationError('recording %d must be (pcm, sample_rate, text) or (pcm, sample_rate, text, label)'
                                  % (i + 1))
        p, s0, t = item[0], item[1], item[2]
        label = _recording_label(i, t, item[3] if len(item) == 4 else None)
        if not isinstance(t, str) or not t.strip():
            raise ValidationError('%s has no transcript' % label)
        try:
            native = int(s0)
        except (TypeError, ValueError):
            raise ValidationError('%s: bad sample rate %r' % (label, s0)) from None
        if native < 4000:
            raise ValidationError('%s: sample rate %d Hz is too low (at least 8000 Hz)' % (label, native))
        x = prepare_signal(p, native, sr)
        _check_recording(x, sr, native, label, warnings)
        if native < RECOMMENDED_RATE:
            low_rate.append((_short_label(i, item[3] if len(item) == 4 else None), native))
        recs.append((x, t, native, label))
        pr.report((i + 1) / len(recordings))
    if low_rate:
        rates = sorted({r for _, r in low_rate})
        warnings.append('%s %s sampled at %s Hz: the voice above %.0f Hz cannot be measured and is left as it is, and '
                        'the per-class step skips %s; 16 kHz or more is recommended (22.05 kHz or more is best)'
                        % (', '.join(n for n, _ in low_rate), 'is' if len(low_rate) == 1 else 'are',
                           '/'.join(str(r) for r in rates), _limits(min(rates), sr)['band_hz'],
                           'it' if len(low_rate) == 1 else 'them'))
    gated: List[np.ndarray] = []
    gate_info: List[Dict[str, Any]] = []
    for x, _, _, _ in recs:
        if noise_gate:
            g, info = A.noise_gate(x, sr)
        else:
            g, info = x, {'applied': False}
        gated.append(g)
        gate_info.append(info)
    timing['checks'] = time.perf_counter() - t_all
    t = time.perf_counter()
    pr.stage(0.02, 0.14, 'rendering the base voice for %d text(s)' % len(recs))
    texts = [tx for _, tx, _, _ in recs]
    base = _render_many(voice, texts, cache=cache, pr=pr)
    timing['base_renders'] = time.perf_counter() - t
    t = time.perf_counter()
    pr.stage(0.14, 0.2, 'measuring the recordings against the base voice')
    est = []
    for k, ((xu, _, native, label), (xb, _)) in enumerate(zip(recs, base)):
        e = _compare(xu, xb, sr, native)
        e['dur_ratio'] = float(np.clip(e['dur_ratio_raw'], *DUR_RATIO_RANGE))
        e.update(label=label, sample_rate=native)
        if e['dur_ratio'] != e['dur_ratio_raw']:
            warnings.append('%s: its speaking rate is %.2f x the base voice\'s, beyond %.1f..%.1f (long pauses, '
                            'a very slow or hurried take?); counted as %.2f'
                            % (label, e['dur_ratio_raw'], DUR_RATIO_RANGE[0], DUR_RATIO_RANGE[1], e['dur_ratio']))
        if not _WARP_SEARCH[0] * 1.005 < e['alpha'] < _WARP_SEARCH[1] / 1.005:
            warnings.append('%s: the vocal-tract estimate %.3f hit the search limit %g..%g (no clear match); '
                            'check the recording and its transcript' % (label, e['alpha'], *_WARP_SEARCH))
        est.append(e)
        pr.report((k + 1) / len(recs))
    raw = [e['dur_ratio_raw'] for e in est]
    if len(est) > 1 and max(raw) > 1.25 * min(raw):
        warnings.append('the recordings disagree on the speaking rate (%.2f..%.2f x the base voice); the median is used'
                        % (min(raw), max(raw)))
    s = float(strength)
    timing['estimates'] = time.perf_counter() - t
    t = time.perf_counter()

    def make_design(use: Sequence[int], lo: float, hi: float) -> Tuple[Any, Dict[str, Any], Any, Dict[str, float],
                                                                     Dict[str, float], List[Dict[str, float]]]:
        """The global design from the estimates of the recordings ``use`` (progress lo..hi)."""
        es = [est[i] for i in use]
        w = np.array([e['weight'] for e in es], np.float64)
        w /= w.sum()

        def gmean(k: str) -> float:
            return float(np.exp(np.sum(w * np.log([max(e[k], 1e-6) for e in es]))))

        def amean(k: str) -> float:
            return float(np.sum(w * np.array([e[k] for e in es])))
        glob = {'f0_ratio': gmean('f0_ratio'), 'alpha': gmean('alpha'), 'tilt_diff': amean('tilt_diff'),
                'dur_ratio': float(np.exp(np.median(np.log([e['dur_ratio'] for e in es])))),
                'level_diff': amean('level_diff')}
        params = {'f0_ratio': glob['f0_ratio'] ** s, 'alpha': glob['alpha'] ** s, 'tilt_diff': glob['tilt_diff'] * s,
                  'dur_ratio': glob['dur_ratio'] ** s, 'level_diff': glob['level_diff'] * s}
        history: List[Dict[str, float]] = []
        n_it = max(1, global_iterations)
        for it in range(n_it):
            pr.stage(lo + (hi - lo) * it / n_it, lo + (hi - lo) * (it + 1) / n_it, 'applying the global design')
            design = VoiceDesign(name=name or '%s Adapted' % voice.name,
                                 pitch_scale=float(np.clip(params['f0_ratio'], 0.3, 3.5)),
                                 formant_shift=float(np.clip(params['alpha'], 0.65, 1.55)),
                                 tilt_db_per_oct=float(np.clip(params['tilt_diff'], -10, 10)),
                                 speed_scale=float(np.clip(params['dur_ratio'], 0.4, 2.5)) if adapt_speed else 1.0,
                                 loudness_db=float(np.clip(params['level_diff'], -20, 10)) if adapt_level else 0.0)
            v, drep = _designed(voice, design, apply_design, cache)
            if it + 1 >= n_it:
                break
            # re-measure the adapted voice against the recordings and correct the residual of the
            # target (the measured effect of a design is not exactly its parameter across speakers)
            res: Dict[str, List[float]] = {'f0_ratio': [], 'alpha': [], 'dur_ratio': [], 'tilt_diff': [],
                                           'level_diff': []}
            sub = [recs[i] for i in use]
            for (xu, tx, native, _), (xa, _) in zip(sub, _render_many(v, [r[1] for r in sub], cache=cache)):
                c = _compare(xu, xa, sr, native)
                c['dur_ratio'] = float(np.clip(c['dur_ratio_raw'], *DUR_RATIO_RANGE))
                for k in res:
                    res[k].append(c[k])
            r = {k: float(np.median(val)) for k, val in res.items()}
            history.append(dict(r, iteration=it + 1))
            for k in ('f0_ratio', 'alpha', 'dur_ratio'):
                params[k] *= float(np.clip(r[k], 0.85, 1.18)) ** s
            for k in ('tilt_diff', 'level_diff'):
                params[k] += r[k] * s
        return v, drep, design, params, glob, history
    v, drep, design, params, glob, history = make_design(range(len(recs)), 0.2, 0.3)
    report: Dict[str, Any] = {'estimates': est, 'global': glob, 'residuals': history, 'design': {
        'pitch_scale': design.pitch_scale, 'formant_shift': design.formant_shift,
        'tilt_db_per_oct': design.tilt_db_per_oct, 'speed_scale': design.speed_scale,
        'loudness_db': design.loudness_db}, 'design_report': drep, 'warnings': warnings,
        'noise_gate': [{'label': r[3], 'applied': bool(gi.get('applied')),
                        'noise_floor_db': gi.get('noise_floor_db'),
                        'mean_attenuation_db': gi.get('mean_attenuation_db', 0.0)} for r, gi in zip(recs, gate_info)]}
    timing['design'] = time.perf_counter() - t
    inv = v.inventory
    hop, win = int(0.01 * sr), int(0.025 * sr)
    cur: List[Tuple[np.ndarray, List[Seg]]] = []
    aligns: List[Optional[_Alignment]] = [None] * len(recs)
    extra = list(TRANSCRIPT_DECOYS) if ((per_class or replace_units) and check_transcripts) else []
    dec: List[Tuple[np.ndarray, List[Seg]]] = []
    if per_class or replace_units:
        t = time.perf_counter()
        pr.stage(0.3, 0.4, 'rendering the adapted voice')
        cur = _render_many(v, texts + extra, cache=cache, pr=pr)      # with the transcript check's decoys
        cur, dec = cur[:len(texts)], cur[len(texts):]
        timing['adapted_renders'] = time.perf_counter() - t
    flagged: set = set()
    checks: List[Dict[str, Any]] = []
    check = (per_class or replace_units) and check_transcripts
    if check:
        t = time.perf_counter()
        pr.stage(0.4, 0.43, 'checking that each recording says its transcript')
        checks = _transcript_stage(v, recs, gated, cur, aligns, pr, cache, dec)
        flagged = {i for i, c in enumerate(checks) if c['ok'] is False}
        for i in sorted(flagged):
            warnings.append('%s does not seem to say its transcript %r: its sounds match that text no better than '
                            'unrelated sentences. It was left out of the per-sound matching and its units were not '
                            'used; check the transcript or record it again'
                            % (recs[i][3], _clip_text(recs[i][1])))
        if flagged and len(flagged) < len(recs):
            # the speaking rate and the other estimates of a take that says something else are off too
            keep = [i for i in range(len(recs)) if i not in flagged]
            v2, drep2, design2, params2, glob2, hist2 = make_design(keep, 0.43, 0.44)
            if any(abs(getattr(design2, f) - getattr(design, f)) > 1e-6 for f in _ADAPT_CLIPS):
                v, drep, design, params, glob, history = v2, drep2, design2, params2, glob2, hist2
                inv = v.inventory
                report.update(design={f: getattr(design, f) for f in _ADAPT_CLIPS}, design_report=drep,
                              residuals=history, estimates_used=keep)
                report['global'] = glob
                pr.stage(0.44, 0.47, 'rendering the adapted voice again without the mismatched take(s)')
                cur = _render_many(v, texts + extra, cache=cache, pr=pr)
                cur, dec = cur[:len(texts)], cur[len(texts):]
                aligns = [None] * len(recs)
                checks2 = _transcript_stage(v, recs, gated, cur, aligns, None, cache, dec)
                for i, c in enumerate(checks2):          # the decisions stay those of the first check
                    c['ok'] = checks[i]['ok']
                checks = checks2
        report['transcript'] = [{k: c[k] for k in ('recording', 'text', 'own', 'chance', 'rel', 'ok')} for c in checks]
        timing['transcript_check'] = time.perf_counter() - t
    for field_name, (key, lo, hi) in _ADAPT_CLIPS.items():
        if field_name == 'speed_scale' and not adapt_speed or field_name == 'loudness_db' and not adapt_level:
            continue
        if not lo <= params[key] <= hi:
            warnings.append('the estimated %s (%.3g) is beyond the usable range %g..%g and was limited to %g: '
                            'check the recordings (level, noise, transcript)'
                            % (field_name, params[key], lo, hi, getattr(design, field_name)))
    if per_class:
        t = time.perf_counter()
        pr.stage(0.47, 0.5, 'matching each class of sounds')
        acc: Dict[str, List[np.ndarray]] = {}
        ref_acc: Dict[str, List[np.ndarray]] = {}
        edge = 0.5                                   # usable band of the recordings used (cycles/sample)
        skipped = []
        for k, ((xu, _, native, label), xg, (xr, segs)) in enumerate(zip(recs, gated, cur)):
            if k in flagged:
                continue
            if native < RECOMMENDED_RATE:
                skipped.append(label)
                continue
            al = aligns[k] or _align_path(xr, xg, sr, native)
            aligns[k] = al
            xrb = _band_match(xr, sr, native)
            if native < sr:
                edge = min(edge, _limits(native, sr)['band_hz'] / sr)
            lr, er = _frame_lsfs(xrb, sr, hop, win, inv.lpc_order)
            lu, eu = _frame_lsfs(xg, sr, hop, win, inv.lpc_order)
            for nm, unit, a0, b0 in segs:
                if unit == 0:
                    continue
                cls = phone_class(nm)
                for i in range(a0 // hop, min(b0 // hop, len(lr))):
                    j = int(round((al.to_rec(i * hop + win / 2.0) - win / 2.0) / hop))
                    if 0 <= j < len(lu) and er[i] > er.max() - 35 and eu[j] > eu.max() - 35:
                        acc.setdefault(cls, []).append(lu[j] - lr[i])
                        ref_acc.setdefault(cls, []).append(lr[i])
            pr.report((k + 1) / len(recs))
        deltas = {c: np.mean(d, axis=0) for c, d in acc.items() if len(d) >= min_class_frames}
        for c in deltas:                             # LSFs above a recording's band carry no information
            deltas[c] = np.where(np.mean(ref_acc[c], axis=0) < 0.95 * edge, deltas[c], 0.0)
        changed = 0
        lvl: Dict[str, float] = {}
        if deltas:
            exc_power = average_excitation_power(inv)          # the LSF edit leaves the excitation alone
            coder = _coder_for(inv)
            gdb: List[np.ndarray] = []
            lsf_cb = [cb.data.astype(np.float64) for cb in inv.lsf_cb]
            for uid in range(1, min(v.trees.n_units, inv.n_units) + 1):
                ph = v.unit_phone(uid)
                u = inv.units[uid]
                if ph is None or u is None or phone_class(ph[0]) not in deltas:
                    continue
                L0 = unit_lsf(inv, u).astype(np.float64)
                L = L0 + s * deltas[phone_class(ph[0])]
                L = np.clip(np.sort(L, axis=1), 1e-3, 0.5 - 1e-3)
                pos = 0
                for kk, C in enumerate(lsf_cb):
                    d = ((L[:, None, pos:pos + C.shape[1]] - C[None]) ** 2).sum(-1)
                    u.lsf_idx[:, kk] = d.argmin(1).astype(np.uint8)
                    pos += C.shape[1]
                # keep each frame's output power (transform._compensate_filter_gain, changed units only)
                r = np.sqrt(_frame_power(coder, L0, u.period > 0, exc_power)
                            / np.maximum(_frame_power(coder, unit_lsf(inv, u), u.period > 0, exc_power), 1e-30))
                u.gain = (u.gain.astype(np.float64) * r).astype(np.float32)
                gdb.append(20 * np.log10(r))
                changed += 1
            if changed:
                n_all = sum(uu.n_frames for uu in inv.units if uu is not None)
                dd = np.concatenate(gdb + [np.zeros(max(0, n_all - sum(len(g_) for g_ in gdb)))])
                lvl = {'gain_change_db_median': float(np.median(dd)), 'gain_change_db_p5': float(np.percentile(dd, 5)),
                       'gain_change_db_p95': float(np.percentile(dd, 95))}
        report['per_class'] = {'classes': {c: {'frames': len(acc[c]), 'mean_abs_shift_hz': float(np.mean(np.abs(d)) * sr)}
                                           for c, d in deltas.items()},
                               'units_changed': changed, 'level': lvl, 'recordings_skipped': skipped}
        timing['per_class'] = time.perf_counter() - t
    if replace_units:
        t = time.perf_counter()
        # the per-class step changes only LSFs and frame gains, not the timing: the renders made
        # before it still give every unit's place in the text
        rs = _replace_stage(v, recs, gated, cur, aligns, pr, 0.5, 0.9, blend, quality_threshold, smooth_joins,
                            workers, cache, skip=sorted(flagged), checks=checks or None)
        report.update(rs)
        low = [r for r in rs['rerecord'] if r.get('reason') == 'score']
        if low:
            n = sum(r['count'] for r in low)
            warnings.append('%d recorded unit(s) scored below %.2f and kept the converted stock unit; recording %s '
                            'again would help' % (n, quality_threshold,
                                                  ', '.join(r['recording'] for r in low[:3])
                                                  + (' ...' if len(low) > 3 else '')))
        timing['replace_units'] = time.perf_counter() - t
    pr.check()
    t = time.perf_counter()
    errs = v.validate(strict=False)
    if errs:
        raise ValidationError('adapted voice is invalid: %s' % errs[0], errs)
    pr.stage(0.9, 0.98, 'rendering the adapted voice for the report')
    final = _render_many(v, texts, cache=cache, pr=pr)
    pr.stage(0.98, 1.0, 'measuring')
    report['measured'] = []
    for (xu, tx, native, label), (xb, _), (xa, _) in zip(recs, base, final):
        xb, xa = _band_match(xb, sr, native), _band_match(xa, sr, native)
        band = _limits(native, sr)['warp_band']
        fmax = _limits(native, sr)['formant_fmax']
        Fu = A.formants(xu, sr, fmax=fmax)['freq']
        report['measured'].append({'text': tx, 'label': label, 'sample_rate': native,
                                   'recording': _measure(xu, sr, native), 'base': _measure(xb, sr, native),
                                   'adapted': _measure(xa, sr, native),
                                   'warp_recording_vs_base': A.envelope_warp_factor(xb, xu, sr, lo=0.7, hi=1.5, fband=band),
                                   'warp_recording_vs_adapted': A.envelope_warp_factor(xa, xu, sr, lo=0.7, hi=1.5, fband=band),
                                   'formant_ratio_recording_vs_base': _formant_scale(Fu, A.formants(xb, sr, fmax=fmax)['freq']),
                                   'formant_ratio_recording_vs_adapted': _formant_scale(Fu, A.formants(xa, sr, fmax=fmax)['freq']),
                                   'cepstral_distance_base': _align(xb, xu, sr)[1],
                                   'cepstral_distance_adapted': _align(xa, xu, sr)[1]})
    timing['final'] = time.perf_counter() - t
    timing['total'] = time.perf_counter() - t_all
    report['timing'] = {k: round(val, 2) for k, val in timing.items()}
    for msg in warnings:
        log.warning('adapt: %s', msg)
    pr.report(1.0, 'done')
    return v, report
