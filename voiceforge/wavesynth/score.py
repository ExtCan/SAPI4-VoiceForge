"""The score: per-sample tracks of everything the synthesizer needs, made from a :class:`PhoneLine`.

Formants F1..F3 and their bandwidths, voicing (AV), aspiration (AH), frication (AF) with the hiss's centre and
bandwidth (NC, NB), and the pitch (Hz). Each phone gets its targets from :mod:`.phones`; the tracks are then
smoothed so the mouth moves rather than jumps. The phones keep exactly the times of the line (scaled by the
rate and the speed), so the lip-sync of a line never moves.
"""
from __future__ import annotations

from typing import Optional

import numpy as np

from .dsp import box
from .line import PhoneLine
from .phones import BANDWIDTHS, PAUSE_INFO, SCHWA, phone_info

__all__ = ['score', 'TAIL']

#: seconds of room after the last phone, for the last release
TAIL = 0.15


def score(line: PhoneLine, fs: int, speed: float = 1.0) -> dict:
    """Tracks at ``fs`` for ``line`` spoken ``speed`` times as fast: formants F (3 x n), bandwidths BW (3 x n),
    voicing AV, aspiration AH, frication AF with its centre NC and bandwidth NB, f0 (Hz), and per-phone spans
    and infos."""
    phones = line.phones
    spans = line.spans(fs, speed)
    n = spans[-1][1] if spans else 0
    n += int(TAIL * fs)                                # a little room for the last release
    F = np.zeros((3, n))
    BWT = np.tile(np.array(BANDWIDTHS[:3], float)[:, None], (1, n))
    AV = np.zeros(n)
    AH = np.zeros(n)
    AF = np.zeros(n)
    NC = np.full(n, 4000.0)
    NB = np.full(n, 3000.0)
    burst = np.zeros(n)                                # where bursts are (not smoothed)
    infos = [phone_info(p.name)[0] if not p.is_pause else PAUSE_INFO for p in phones]

    def next_voiced(i: int) -> Optional[tuple]:
        for j in range(i + 1, min(i + 4, len(infos))):
            k, f, f2, _, _ = infos[j]
            if k in 'VDSNX' and f is not None:
                return f
            if k == 'Q':
                break
        return None

    last_f = SCHWA
    amps = [p.amp for p in phones]
    vamps = [a for a, inf in zip(amps, infos) if inf[0] in 'VD' and a > 0]
    ref_amp = float(np.median(vamps)) if vamps else 1.0
    for i, (p, (a, b), inf) in enumerate(zip(phones, spans, infos)):
        kind, f, f2, nz, stress = inf
        m = max(1, b - a)
        if kind == 'Q':
            F[:, a:b] = np.array(last_f)[:, None]
            continue
        dyn = 1.0
        if amps[i] > 0 and ref_amp > 0:
            dyn = float(np.clip(amps[i] / ref_amp, 0.55, 1.4))
        if kind in 'VD':
            if stress == 0:                            # unstressed: a little towards schwa
                f = tuple(0.75 * x + 0.25 * s for x, s in zip(f, SCHWA))
                if f2:
                    f2 = tuple(0.75 * x + 0.25 * s for x, s in zip(f2, SCHWA))
            if f2:
                t = np.clip((np.arange(m) / m - 0.2) / 0.6, 0, 1)
                for k in range(3):
                    F[k, a:b] = f[k] + (f2[k] - f[k]) * t
            else:
                F[:, a:b] = np.array(f)[:, None]
            AV[a:b] = 1.0 * dyn
            last_f = f2 or f
        elif kind == 'S':
            F[:, a:b] = np.array(f)[:, None]
            AV[a:b] = 0.8 * min(dyn, 1.1)
            last_f = f
        elif kind == 'N':
            F[:, a:b] = np.array(f)[:, None]
            BWT[:, a:b] = np.array([110.0, 320.0, 420.0])[:, None]     # the nose damps the upper formants
            AV[a:b] = 0.55
            last_f = f
        elif kind == 'X':                              # a flap: a quick dip of F1 and of the loudness
            F[:, a:b] = np.array(f)[:, None]
            AV[a:b] = 0.55
        elif kind in 'FZ':
            F[:, a:b] = np.array(f)[:, None]
            c, bw, lev = nz
            AF[a:b] = lev
            NC[a:b], NB[a:b] = c, bw
            if kind == 'Z':
                AV[a:b] = 0.45
        elif kind == 'H':
            nv = next_voiced(i) or last_f
            F[:, a:b] = np.array(nv)[:, None]
            AH[a:b] = 0.55
        elif kind in 'PBAJ':
            nv = next_voiced(i)
            loc = list(f)
            base = p.name.upper().rstrip('012')
            if base in ('K', 'G', 'NG') and nv is not None:
                loc[1] = float(np.clip(nv[1] + 250, 1500, 2400))     # the velar pinch follows the vowel
                loc[2] = max(loc[2], loc[1] + 350)
            F[:, a:b] = np.array(loc)[:, None]
            c, bw, lev = nz
            if base in ('K', 'G') and nv is not None:
                c = float(np.clip(nv[1] + 600, 1800, 3400))
            rel = int(0.008 * fs)                       # the burst
            unv = kind in 'PA'
            if kind in 'AJ':                           # affricate: a short closure, then the hiss
                fric = int(0.55 * m)
                clo = max(1, m - fric - rel)
                s0 = a + clo
                burst[s0:s0 + rel] = lev
                NC[s0:b], NB[s0:b] = c, bw
                AF[s0 + rel:b] = lev * 0.9
                if not unv:
                    AV[a:b] = 0.3
            else:
                asp = int(min(0.045 * fs, 0.4 * m)) if (unv and nv is not None) else int(min(0.012 * fs, 0.2 * m))
                clo = max(1, m - asp - rel)
                s0 = a + clo
                burst[s0:s0 + rel] = lev * (1.0 if unv else 0.6)
                NC[s0:s0 + rel], NB[s0:s0 + rel] = c, bw
                if unv:
                    AH[s0 + rel:b] = 0.45
                    if nv is not None:                  # the aspiration already shows the vowel coming
                        F[:, s0 + rel:b] = (0.5 * np.array(loc) + 0.5 * np.array(nv))[:, None]
                else:
                    AV[a:s0] = 0.12                     # the voice bar
                    AV[s0 + rel:b] = 0.5
    # pauses hold the formants of the sound before (nothing is heard)
    sm_f = int(0.022 * fs)
    for k in range(3):
        F[k] = box(box(F[k], sm_f), sm_f)
        BWT[k] = box(BWT[k], int(0.012 * fs))
    sm_a = int(0.006 * fs)
    AV = box(AV, sm_a)
    AH = box(AH, sm_a)
    AF = box(AF, int(0.004 * fs))
    NC = box(NC, sm_a)
    NB = box(NB, sm_a)
    AF = np.maximum(AF, burst)
    # the pitch from the reader's contour, held through pauses and unvoiced sounds
    times, hz = line.f0_times, line.f0_hz
    t = np.arange(n) / fs * float(speed)
    v = hz > 0
    if v.any():
        f0 = np.interp(t, times[v], hz[v])
    else:
        f0 = np.full(n, 110.0)
    return {'F': F, 'BW': BWT, 'AV': AV, 'AH': AH, 'AF': AF, 'NC': NC, 'NB': NB, 'f0': f0, 'n': n, 'fs': fs,
            'spans': spans, 'infos': infos}
