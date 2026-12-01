"""Approximate numpy preview synthesiser for L&H TTS3000 frames, plus small analysis helpers.

The exact renderer is the original DLL (``voiceforge.engines.lhharness``).  This module reproduces its
structure (spec section 6) closely enough for previews where the engine is unavailable:

* excitation per pitch period (Engvm160 sub_6350a652): voiced = polynomial glottal pulse
  ``v(i) = a*i*(i - 2/3*Nopen)`` (unit-RMS normalised, open quotient between ``oq_short`` at N <= 35 and
  ``oq_long`` at N >= 100 samples), exponential return phase, inter-period smoothing ``0.556*(v + 0.8*prev)``,
  aspiration ``v * (1 + p4/256 * p4_scale * u)`` and tilt ``y = v - tilt*v[-1]``; unvoiced = uniform noise
  with RMS = excitation RMS; unvoiced "period" 55 samples (Engvm160 0x63501ee2);
* 12-stage lattice with Q7 coefficients (sub_63501000), input gain VOL[vol]/16;
* de-emphasis ``s = x + 217/256 * s[-1]`` and DC blocker ``z = 217/256*z + s - s[-1]`` ([0x635872e8] = 0xd9);
* the excitation RMS is renormalised for interpolated coefficients so that the signal RMS
  ``RMS * sqrt(1/prod(1-k^2))`` is preserved (sub_635028cf).

Not modelled: the 31-tap coefficient smoothing FIR (sub_63502fe1), flutter, jitter and shimmer.  Measured
against the DLL with :func:`resynthesize` (the DLL's own units, timing groups and pitch targets) on
``#'mama#``, ``#'sIsta#``, ``#h@'loU 'wQ:ld#``: Engvm160 log-RMS envelope correlation 0.75-0.95 and LPC
log-spectral distance 2.8-6.1 dB; Spevm160 0.49-0.95 / 3.3-8.9 dB; Dunvm160 0.51-0.81 / 3.9-5.1 dB;
Gedvm160 / Frfvm160 only 0.03-0.78 / 5-11 dB (their timing dump is not fully understood); level within
-15 % .. +60 %.  A listening aid, not a reference.
"""
from __future__ import annotations

import io
import math
import wave

import numpy as np

from .voicefont import FRAME_SAMPLES, SR, Frame, VoiceFont

DEEMPH = 217 / 256.0
DEFAULT_SOURCE = dict(oq_long_period=0.6, oq_short_period=0.7, tilt=0.7, p4_scale=0.6, return_decay=0.3)


def lattice_synth(exc: np.ndarray, kframes: np.ndarray) -> np.ndarray:
    """All-pole lattice: per sample, for i = 12..1: ``x -= k_i b_{i-1}; b_i = b_{i-1} + k_i x``; b_0 = x.
    ``kframes`` holds float k (Q7 / 128) per sample, shape (n, 12)."""
    b = [0.0] * 13
    y = np.zeros(len(exc))
    kk = kframes.tolist()
    ex = exc.tolist()
    for n in range(len(ex)):
        x = ex[n]
        k = kk[n]
        for i in range(11, -1, -1):
            x -= k[i] * b[i]
            if i < 11:
                b[i + 1] = b[i] + k[i] * x
        b[0] = x
        y[n] = x
    return y


def glottal_period(n: int, oq: float, tilt: float, asp: float, rng: np.random.Generator, decay: float, amp: float,
                   state: dict) -> np.ndarray:
    """One voiced excitation period of ``n`` samples with RMS ``amp`` (see module doc)."""
    no = max(2, min(n, int(round(oq * n))))
    i = np.arange(n, dtype=float)
    a = amp / (no * no * math.sqrt(2.0 * oq / 135.0))
    v = np.zeros(n)
    v[:no] = a * i[:no] * (i[:no] - 2.0 * no / 3.0)
    if no < n:
        v[no:] = v[no - 1] * decay ** np.arange(1, n - no + 1)
    prev = state.get('prev')
    if prev is not None:
        m = min(len(prev), n)
        v[:m] = 0.556 * (v[:m] + 0.8 * prev[:m])
    state['prev'] = v.copy()
    if asp:
        v *= 1.0 + asp * rng.uniform(-1, 1, n)
    y = v - tilt * np.concatenate([[state.get('last', 0.0)], v[:-1]])
    state['last'] = v[-1]
    return y


def render_frames(frames: list[Frame], rms_table: list[int], *, frame_lens=None, f0: float = 100.0, f0_track=None,
                  source: dict | None = None, vol_gain: int = 144, p4_bits: int = 9, seed: int = 1) -> np.ndarray:
    """Render decoded frames to int16 PCM at 11025 Hz.

    ``frame_lens``: samples per frame (default 44 = 4 ms); ``f0`` constant pitch or ``f0_track`` per frame
    (Hz); ``source``: voice-quality dict (``VoiceFont.voice_quality[i]``) for the glottal source;
    ``vol_gain``: VOL[vol] (144 = Engvm160 default volume 8); ``p4_bits``: FULLBITS[4] of the voice -- p4 is
    rescaled to the 9-bit range of the English voices (their default 77 is 307 = 77*4 in the 11-bit Ged
    voices) [H: the opt builds' own p4 scaling has not been traced]."""
    src = dict(DEFAULT_SOURCE)
    src.update(source or {})
    rng = np.random.default_rng(seed)
    nfr = len(frames)
    if nfr == 0:
        return np.zeros(0, np.int16)
    fl = np.array(frame_lens if frame_lens is not None else [FRAME_SAMPLES] * nfr, int)
    starts = np.concatenate([[0], np.cumsum(fl)])
    total = int(starts[-1])
    K = np.array([[c / 128.0 for c in f.k] for f in frames])
    R = np.array([float(rms_table[f.rms_idx]) if 0 <= f.rms_idx < len(rms_table) else 0.0 for f in frames])
    V = np.array([f.voicing for f in frames])
    P4 = np.array([f.p4 for f in frames], float) / float(1 << max(0, p4_bits - 9))
    G = np.array([1.0 / max(1e-6, float(np.prod(1 - k * k))) for k in K])
    sigrms = R * np.sqrt(G)
    exc = np.zeros(total)
    ks = np.zeros((total, 12))
    gstate: dict = {}
    pos = 0
    while pos < total:
        fi = min(int(np.searchsorted(starts, pos, 'right') - 1), nfr - 1)
        ff = f0_track[fi] if f0_track is not None else f0
        n = int(round(SR / ff)) if (V[fi] > 0 and ff > 0) else 55
        n = max(10, min(n, 400))
        end = min(total, pos + n)
        c = (pos + end) / 2.0
        cf = (c - starts[fi]) / fl[fi] + fi - 0.5
        i0 = int(np.clip(np.floor(cf), 0, nfr - 1))
        i1 = min(nfr - 1, i0 + 1)
        a = float(np.clip(cf - i0, 0, 1))
        k = (1 - a) * K[i0] + a * K[i1]
        g = 1.0 / max(1e-6, float(np.prod(1 - k * k)))
        erms = ((1 - a) * sigrms[i0] + a * sigrms[i1]) / math.sqrt(g)
        m = end - pos
        if frames[fi].sil:
            e = np.zeros(m)
            gstate.clear()
        elif V[fi] > 0:
            oq_l, oq_s = src['oq_long_period'], src['oq_short_period']
            oqv = oq_l if n >= 100 else (oq_s if n <= 35 else oq_s + (oq_l - oq_s) * (n - 35) / 65.0)
            e = glottal_period(n, oqv, src['tilt'], P4[fi] / 256.0 * src['p4_scale'], rng, src['return_decay'],
                               erms, gstate)[:m]
        else:
            e = rng.uniform(-1, 1, m) * math.sqrt(3.0) * erms
            gstate.clear()
        exc[pos:end] = e
        ks[pos:end] = k
        pos = end
    y = lattice_synth(exc * vol_gain / 16.0, ks)
    out = np.zeros_like(y)
    s = z = sprev = 0.0
    for n in range(len(y)):
        s = y[n] + DEEMPH * s
        z = z * DEEMPH + s - sprev
        sprev = s
        out[n] = z
    return np.clip(out, -32000, 32000).astype(np.int16)


def _source(vf: VoiceFont, speaker: int) -> dict | None:
    return vf.voice_quality[speaker - 1] if vf.voice_quality else None


def render_segment(vf: VoiceFont, sid: int, f0: float | None = None, speaker: int = 1, frame_len: int = FRAME_SAMPLES) -> np.ndarray:
    """Preview one segment at its natural frame rate and the preset's typical F0."""
    seg = vf.get_segment(sid)
    if seg is None:
        raise KeyError(sid)
    return render_frames(seg.frames, vf.codec_tables.rms, frame_lens=[frame_len] * seg.nframes,
                         f0=f0 or vf.default_f0(speaker), source=_source(vf, speaker),
                         vol_gain=vf.volume_table[8] if vf.volume_table else 144, p4_bits=vf.codec_tables.fullbits[4])


def preview_phones(vf: VoiceFont, phones: bytes | str, f0: float | None = None, ms_per_unit: float = 90.0,
                   speaker: int = 1) -> np.ndarray:
    """Naive offline preview of a phone string: the diphone of every adjacent phone pair (diphone matrix
    lookup), each time-scaled to ``ms_per_unit`` ms.  Not the voice's prosody; a listening aid only."""
    ph = phones.encode('latin1') if isinstance(phones, str) else bytes(phones)
    ph = bytes(c for c in ph if c not in b"'\"")
    parts = []
    for a, b in zip(ph[:-1], ph[1:]):
        sid = vf.lookup_pair(a, b)
        seg = vf.get_segment(sid) if sid else None
        if seg is None:
            continue
        flen = max(10, int(ms_per_unit * SR / 1000.0 / max(1, seg.nframes)))
        parts.append(render_frames(seg.frames, vf.codec_tables.rms, frame_lens=[flen] * seg.nframes,
                                   f0=f0 or vf.default_f0(speaker), source=_source(vf, speaker),
                                   p4_bits=vf.codec_tables.fullbits[4]))
    return np.concatenate(parts) if parts else np.zeros(0, np.int16)


def resynthesize(vf: VoiceFont, result, speaker: int = 1) -> np.ndarray:
    """Re-render what the real DLL did for one harness job (``lhharness.render_phones(..., dump=True)``):
    its unit sequence, per-frame lengths (timing groups) and pitch targets, with this module's synthesiser
    and ``vf``'s (possibly edited) frames.  Needs a dump (all languages except Japanese)."""
    frames: list[Frame] = []
    for s in result.segments:
        seg = vf.get_segment(s['id']) if s['id'] > 0 else None
        if seg is not None:
            frames += seg.frames
    fl: list[int] = []
    prev = 0
    for end, ln in result.timing:
        fl += [ln] * max(0, end - prev)
        prev = max(prev, end)
    fl = (fl + [FRAME_SAMPLES] * len(frames))[:len(frames)]
    tpos = np.concatenate([[0], np.cumsum(fl)])
    pits = result.pitch_targets or [(0, 0, 0)]
    kt, kp, t = [0.0], [float(pits[0][0])], 0.0
    for (p, d, _), nxt in zip(pits, pits[1:] + [pits[-1]]):
        t += d
        kt.append(t)
        kp.append(float(nxt[0]))
    f0 = []
    for i in range(len(frames)):
        p = float(np.interp(tpos[i] + fl[i] / 2, kt, kp))          # period = PT[clamp(p + 50, 50, 356)]
        if vf.pitch_table:
            f0.append(SR / vf.pitch_table[int(np.clip(round(p + 50), 50, len(vf.pitch_table) - 1))])
        else:
            f0.append(24.3 * 2 ** ((p + 50) / 48.0))
    return render_frames(frames, vf.codec_tables.rms, frame_lens=fl, f0_track=f0, source=_source(vf, speaker),
                         vol_gain=vf.volume_table[8] if vf.volume_table else 144, p4_bits=vf.codec_tables.fullbits[4])


def write_wav(path_or_file, pcm: np.ndarray, rate: int = SR) -> None:
    """16-bit mono WAV (path or binary file object)."""
    with wave.open(path_or_file if isinstance(path_or_file, io.IOBase) else str(path_or_file), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.asarray(pcm, np.int16).tobytes())


# =====================================================================================================
#  analysis helpers (measuring the effect of an edit on rendered PCM)
# =====================================================================================================
def frame_f0(pcm: np.ndarray, rate: int = SR, hop: int = 220, win: int = 512, fmin: float = 50.0,
             fmax: float = 500.0, min_rms: float = 200.0, min_corr: float = 0.35) -> np.ndarray:
    """Autocorrelation F0 per hop (Hz) over voiced, loud-enough frames."""
    x = np.asarray(pcm, float)
    out = []
    lo, hi = int(rate / fmax), int(rate / fmin)
    for i in range(0, len(x) - win, hop):
        s = x[i:i + win] - x[i:i + win].mean()
        if math.sqrt(float((s * s).mean())) < min_rms:
            continue
        ac = np.correlate(s, s, 'full')[win - 1:]
        k = lo + int(np.argmax(ac[lo:hi]))
        if ac[k] > min_corr * ac[0]:
            # parabolic refinement
            if lo < k < hi - 1:
                y0, y1, y2 = ac[k - 1], ac[k], ac[k + 1]
                den = y0 - 2 * y1 + y2
                kk = k + (0.5 * (y0 - y2) / den if den else 0.0)
            else:
                kk = k
            out.append(rate / kk)
    return np.array(out)


def lpc_envelope(x: np.ndarray, order: int = 14, nfft: int = 512) -> np.ndarray:
    """Power LPC envelope |1/A|^2 of a windowed frame (autocorrelation method)."""
    s = x * np.hanning(len(x))
    r = np.correlate(s, s, 'full')[len(s) - 1:len(s) + order]
    r[0] *= 1.0001
    a = np.zeros(order + 1)
    a[0] = 1.0
    e = r[0]
    for m in range(1, order + 1):
        acc = r[m] + np.dot(a[1:m], r[m - 1:0:-1])
        km = -acc / e
        a[1:m] = a[1:m] + km * a[m - 1:0:-1]
        a[m] = km
        e *= (1 - km * km)
    return 1.0 / np.abs(np.fft.rfft(a, nfft)) ** 2


def formant_ratio(ref: np.ndarray, edited: np.ndarray, rate: int = SR, band=(250.0, 3500.0), min_rms: float = 400.0,
                  factors=None) -> float | None:
    """Measured frequency-scaling factor between two time-aligned renderings (same timing, e.g. the same phone
    string through an original and a formant-shifted DLL): per loud frame, the factor f minimising the
    log-spectral distance between the edited LPC envelope (pre-emphasised, order 14) and the reference
    envelope resampled as E_ref(w / f) inside ``band``; the median over frames."""
    if factors is None:
        factors = np.round(np.arange(0.70, 1.501, 0.01), 3)
    x, y = np.asarray(ref, float), np.asarray(edited, float)
    n = min(len(x), len(y))
    win, hop, nfft = 512, 256, 1024
    ef = np.fft.rfftfreq(nfft, 1.0 / rate)
    sel = (ef >= band[0]) & (ef <= band[1])
    best = []
    for i in range(0, n - win, hop):
        a, b = x[i:i + win], y[i:i + win]
        if math.sqrt(float((a * a).mean())) < min_rms or math.sqrt(float((b * b).mean())) < min_rms:
            continue
        ea = 10 * np.log10(lpc_envelope(np.append(a[0], a[1:] - 0.9 * a[:-1]), 14, nfft))
        eb = 10 * np.log10(lpc_envelope(np.append(b[0], b[1:] - 0.9 * b[:-1]), 14, nfft))
        eb_sel = eb[sel] - eb[sel].mean()
        errs = []
        for f in factors:
            w = np.interp(ef[sel] / f, ef, ea)
            errs.append(float(np.mean((eb_sel - (w - w.mean())) ** 2)))
        best.append(float(factors[int(np.argmin(errs))]))
    return float(np.median(best)) if best else None


def analyze(pcm: np.ndarray, rate: int = SR, min_rms: float = 300.0) -> dict:
    """Summary measures of a rendering: median F0, RMS, spectral centroid of the loud frames (200-5000 Hz),
    median F1/F2 from LPC-envelope peaks, high-band (3-5.5 kHz) energy share and a harmonicity measure
    (median normalised autocorrelation at the pitch lag, lower = breathier)."""
    x = np.asarray(pcm, float)
    win, hop = 512, 256
    freqs = np.fft.rfftfreq(win, 1.0 / rate)
    band = (freqs >= 200) & (freqs <= 5000)
    cents, f1s, f2s, hb, harm = [], [], [], [], []
    lo, hi = int(rate / 500), int(rate / 50)
    for i in range(0, len(x) - win, hop):
        s = x[i:i + win]
        if math.sqrt(float((s * s).mean())) < min_rms:
            continue
        sp = np.abs(np.fft.rfft(s * np.hanning(win))) ** 2
        cents.append(float((sp[band] * freqs[band]).sum() / max(1e-9, sp[band].sum())))
        hb.append(float(sp[(freqs >= 3000) & (freqs <= 5500)].sum() / max(1e-9, sp[freqs >= 100].sum())))
        env = lpc_envelope(s, 14, 1024)
        ef = np.fft.rfftfreq(1024, 1.0 / rate)
        pk = [j for j in range(1, len(env) - 1) if env[j] > env[j - 1] and env[j] >= env[j + 1] and 150 < ef[j] < 4500]
        if len(pk) >= 2:
            f1s.append(ef[pk[0]])
            f2s.append(ef[pk[1]])
        s0 = s - s.mean()
        ac = np.correlate(s0, s0, 'full')[win - 1:]
        if ac[0] > 0:
            harm.append(float(ac[lo:hi].max() / ac[0]))
    f0 = frame_f0(x, rate)
    def med(v) -> float | None:
        return float(np.median(v)) if len(v) else None
    return dict(samples=len(x), rms=float(math.sqrt(float((x * x).mean()))) if len(x) else 0.0,
                f0_median=med(f0), centroid=med(cents), f1=med(f1s), f2=med(f2s), highband=med(hb),
                harmonicity=med(harm), frames=len(cents))
