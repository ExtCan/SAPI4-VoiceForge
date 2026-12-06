"""The inserted sounds: laugh, giggle and sob pulses made from the voice's own vowels (the kit),
and breath sounds (gasps, sniffs, shaky breaths, wheezes, panting) shaped like the voice's own
breath. No recordings of people."""
from __future__ import annotations

import math
from typing import Callable, Optional, Sequence

import numpy as np

from ..pitch import GrainMods
from . import psola
from .core import (TWO_PI, Rand, active_rms, band_mag, bq, BQ_PEAK, iround, lin01, seqsum, shaped_noise,
                   smooth_noise, smoothstep, spectral_env, tilt)


class Synth:
    def __init__(self, line, kit, rnd: Rand, eff: int = 0):
        self.line, self.kit, self.sr = line, kit, line.sr
        self.rnd = rnd
        self.eff = eff
        self.floor = line.p5
        sr = self.sr
        self.nfft = 1024 if sr > 16000 else 512
        va, _ = kit.vowel('ha', 120)
        vu, _ = kit.vowel('uh', 120)
        vi, _ = kit.vowel('hi', 120)
        self.env_a = spectral_env(va, sr, self.nfft)
        self.env_u = spectral_env(vu, sr, self.nfft)
        self.env_i = spectral_env(vi, sr, self.nfft)
        self.voice_rms = active_rms(line.x, sr)

    # ---- noise sounds ------------------------------------------------------------------------
    def breath_noise(self, n: int, env: np.ndarray, brighten_db: float = 0.0, hp: float = 200.0) -> np.ndarray:
        m = env.copy()
        if brighten_db:
            m = tilt(m, self.sr, self.nfft, brighten_db, 800.0)
        f = np.fft.rfftfreq(self.nfft, 1.0 / self.sr)
        m *= 1.0 / np.sqrt(1.0 + (hp / np.maximum(f, 1.0)) ** 4)
        return shaped_noise(n, self.sr, m, self.rnd, self.nfft)

    def inhale(self, dur: float = 0.35, level: float = 0.35, squeak: float = 0.0,
               sq_f: tuple[float, float] = (420.0, 560.0), env: Optional[np.ndarray] = None,
               shape: str = 'gasp') -> np.ndarray:
        """Breath in: the voice's vowel colour getting brighter as the throat narrows, cut off at the
        end; ``squeak`` > 0 adds a thin, high voiced squeak (sobbing, wheezing)."""
        sr = self.sr
        n = max(16, int(dur * sr))
        env = self.env_u if env is None else env
        a = self.breath_noise(n, env, 3.0, 300.0)
        b = self.breath_noise(n, env, 7.0, 600.0)
        u = lin01(n)
        y = a * (1.0 - u) + b * u
        if shape == 'gasp':
            g = smoothstep(u / 0.35) * (0.75 + 0.25 * u)
        else:
            g = smoothstep(u / 0.7) * (0.8 + 0.2 * u)
        tail = min(n, int(0.012 * sr))
        g[n - tail:] *= (1.0 - lin01(tail)) ** 2
        y = y * g * level * self.voice_rms
        if squeak > 0.0:
            cut = np.ones(n)
            cut[n - tail:] = 1.0 - lin01(tail)
            y += self.squeak(n, sq_f, level * squeak) * smoothstep((u - 0.25) / 0.3) * cut
        return y

    def squeak(self, n: int, f_rng: tuple[float, float], level: float) -> np.ndarray:
        """Inhaled voice: harmonics through the 'ee' colour, jittery and rough."""
        sr = self.sr
        u = lin01(n)
        f = f_rng[0] * (f_rng[1] / f_rng[0]) ** np.sin(0.5 * math.pi * u)
        f = f * (1.0 + 0.02 * smooth_noise(n, sr, 18.0, self.rnd))
        ph = TWO_PI * np.cumsum(f) / sr
        fr = np.fft.rfftfreq(self.nfft, 1.0 / sr)
        y = np.zeros(n)
        for k in range(1, 12):
            hz = k * f
            amp = np.interp(hz, fr, self.env_i) / (k ** 0.6)
            amp[hz > 0.45 * sr] = 0.0
            y += amp * np.sin(k * ph)
        y += 0.5 * self.breath_noise(n, self.env_i, 4.0, 800.0) * (seqsum(np.abs(y)) / max(1, n))
        y *= np.maximum(1.0 + 0.35 * smooth_noise(n, sr, 25.0, self.rnd), 0.2)
        s = math.sqrt(seqsum(y * y) / max(1, n)) + 1e-12
        return y / s * level * self.voice_rms

    def sniff(self, dur: float = 0.2, level: float = 0.25, wet: float = 0.0) -> np.ndarray:
        """Nasal sniff: bright hiss, quick rise, abrupt stop; ``wet`` adds a little crackle."""
        sr = self.sr
        n = max(16, int(dur * sr))
        top = min(5200.0, 0.45 * sr)
        mag = band_mag(sr, self.nfft, [(min(3400.0, 0.3 * sr), 2600.0, 1.0), (min(1100.0, 0.1 * sr), 500.0, 0.35),
                                        (top, 1800.0, 0.6)], floor=0.03, hp=700.0)
        y = shaped_noise(n, sr, mag, self.rnd, self.nfft)
        u = lin01(n)
        g = smoothstep(u / 0.25) * (0.7 + 0.3 * u) * (1.0 + 0.15 * smooth_noise(n, sr, 30.0, self.rnd))
        tail = min(n, int(0.01 * sr))
        g[n - tail:] *= 1.0 - lin01(tail)
        y = y * g
        if wet > 0.0:
            hit = self.rnd.uniforms(n) < 120.0 / sr
            clicks = hit * self.rnd.normals(n)
            ck = bq(clicks, sr, (BQ_PEAK, min(2500.0, 0.25 * sr), 3.0, 12.0)) * 0.6
            y += wet * ck * g
        return y * level * self.voice_rms

    def shaky_exhale(self, dur: float = 0.9, level: float = 0.3, rate: float = 8.0, depth: float = 0.8,
                     env: Optional[np.ndarray] = None) -> np.ndarray:
        """Trembling breath out ("hhh-h-h-hhh"): the voice's breath chopped irregularly."""
        sr = self.sr
        n = max(16, int(dur * sr))
        env = self.env_a if env is None else env
        y = self.breath_noise(n, env, 1.5, 250.0)
        u = lin01(n)
        g = smoothstep(u / 0.08) * (1.0 - 0.7 * u) ** 1.3
        t = np.arange(n) / sr
        ph = TWO_PI * rate * t + 2.0 * np.cumsum(smooth_noise(n, sr, 3.0, self.rnd)) / sr * TWO_PI
        chop = (0.5 + 0.5 * np.sin(ph)) ** 1.5
        g = g * (1.0 - depth + depth * chop)
        tail = min(n, int(0.04 * sr))
        g[n - tail:] *= 1.0 - lin01(tail)
        return y * g * level * self.voice_rms

    def snort(self, dur: float = 0.09, level: float = 0.3) -> np.ndarray:
        """Short burst out through the nose (a laugh held back)."""
        sr = self.sr
        n = max(16, int(dur * sr))
        mag = band_mag(sr, self.nfft, [(260.0, 180.0, 0.5), (min(2800.0, 0.27 * sr), 2400.0, 1.0)], floor=0.05, hp=150.0)
        y = shaped_noise(n, sr, mag, self.rnd, self.nfft)
        u = lin01(n)
        return y * smoothstep(u / 0.15) * np.exp(-3.5 * u) * level * self.voice_rms

    def sob_inhale(self, n: int = 3, level: float = 0.35, squeak: float = 0.8,
                   f_sq: tuple[float, float] = (380.0, 520.0)) -> np.ndarray:
        """Jerky sob intake: n catching gasps, louder each time, the last longer and squeaky."""
        sr = self.sr
        parts, t = [], 0.0
        for k in range(n):
            last = k == n - 1
            d = 0.24 if last else 0.07 + 0.03 * self.rnd.uniform()
            lv = level * (0.55 + 0.45 * k / max(1, n - 1))
            y = self.inhale(d, lv, squeak=squeak if last else 0.25 * squeak, sq_f=f_sq, shape='gasp')
            parts.append((t, y))
            t += d + (0.05 + 0.04 * self.rnd.uniform())
        out = np.zeros(int(t * sr) + 8)
        for ts, y in parts:
            i = int(ts * sr)
            m = min(len(y), len(out) - i)
            out[i:i + m] += y[:m]
        return out

    def air_pulses(self, n: int = 6, rate: float = 5.0, level: float = 0.45, env: Optional[np.ndarray] = None,
                   decay: float = 0.9) -> np.ndarray:
        """Voiceless laugh: breathy "hh hh hh" pushes of air with the vowel's colour."""
        sr = self.sr
        env = self.env_a if env is None else env
        per = 1.0 / rate
        total = int((n * per + 0.1) * sr)
        out = np.zeros(total)
        for k in range(n):
            d = per * (0.55 + 0.1 * self.rnd.uniform())
            m = max(16, int(d * sr))
            y = self.breath_noise(m, env, 2.5, 350.0)
            u = lin01(m)
            g = smoothstep(u / 0.12) * np.exp(-3.0 * u)
            i = int(k * per * (1.0 + 0.06 * self.rnd.normal()) * sr)
            i = max(0, min(total - m, i))
            out[i:i + m] += (y * g * level * decay ** k * self.voice_rms)[:total - i]
        return out

    def pant(self, n: int = 4, level: float = 0.3, rate: float = 5.5) -> np.ndarray:
        """Fast shallow panting: short breaths in and out."""
        sr = self.sr
        per = 1.0 / rate
        total = int((n * per + 0.1) * sr)
        out = np.zeros(total)
        for k in range(n):
            d = per * 0.8
            m = max(16, int(d * sr))
            if k % 2 == 0:
                y = self.inhale(d, level * 0.8, shape='gasp')
            else:
                y = self.breath_noise(m, self.env_a, 1.0, 300.0)
                u = lin01(m)
                y = y * smoothstep(u / 0.15) * np.exp(-2.5 * u) * level * self.voice_rms
            i = int(k * per * sr)
            c = max(0, min(len(y), total - i))
            out[i:i + c] += y[:c]
        return out

    # ---- voiced pulses from the kit --------------------------------------------------------------
    def pulse(self, syl: str, f_start: float, f_end: float, dur: float, amp: float = 1.0, breath: float = 0.35,
              asp: float = 0.03, attack: float = 0.008, decay: float = 2.5, creak: float = 0.0, jitter: float = 0.0,
              curve: float = 1.0, tail_breath: float = 0.04, h_env: Optional[np.ndarray] = None,
              formant_st: float = 0.0, vib: Optional[tuple[float, float]] = None,
              contour: Optional[Callable[[float], float]] = None) -> tuple[np.ndarray, int]:
        """One voiced pulse ("ha", "hee", "uh", "heh"): a breathy 'h' lead-in, then a kit vowel
        resynthesised on the pitch glide ``f_start -> f_end`` (or ``contour(u)`` semitones above
        ``f_start``) over ``dur`` seconds. ``vib = (depth_st, rate_hz)`` adds a wobbly vibrato.
        Returns the samples and the offset of the voiced onset."""
        sr = self.sr
        v, f0 = self.kit.best(syl, math.sqrt(f_start * f_end))
        L = len(v)
        src = v[int(0.15 * L):int(0.85 * L)]
        if len(src) < 8:
            src = v
        n = max(16, int(dur * sr))
        srcdur = len(src) / sr
        vn = None
        if vib is not None:
            vn = smooth_noise(n + 64, sr, vib[1] * 0.7, self.rnd)

        def fn(t: float, f: float) -> float:
            u = min(1.0, max(0.0, t / dur))
            if contour is not None:
                hz = f_start * 2.0 ** (contour(u) / 12.0)
            else:
                hz = f_start * (f_end / f_start) ** (u ** curve)
            if vn is not None:
                i = min(n + 63, int(t * sr))
                hz *= 2.0 ** (vib[0] * (math.sin(TWO_PI * vib[1] * i / sr) + 0.4 * vn[i]) / 12.0)
            return hz
        rasp = GrainMods(jitter=jitter, shimmer=1.5 * creak, creak=creak, eff=self.eff) \
            if (creak > 0.0 or jitter > 0.0) else None
        tm = psola.TimeMap([0.0, dur * sr], [0.0, srcdur * 0.999 * sr])
        y = psola.run(src, sr, tm, n, fn, phi=2.0 ** (formant_st / 12.0), rasp=rasp, seed=self.rnd.sub_seed(),
                      floor=self.floor)
        u = lin01(n)
        g = smoothstep(np.arange(n) / max(1.0, attack * sr)) * np.exp(-decay * u ** 1.6)
        rel = min(n, int(0.012 * sr))
        g[n - rel:] *= 1.0 - lin01(rel)
        vs = math.sqrt(seqsum(src * src) / max(1, len(src))) + 1e-12
        y = y / vs * g
        if h_env is not None:
            env = h_env
        elif syl in ('ha', 'ah', 'aw'):
            env = self.env_a
        elif syl in ('hi', 'ih', 'he', 'eh'):
            env = self.env_i
        else:
            env = self.env_u
        na = int(asp * sr)
        nt = int(tail_breath * sr)
        nz = self.breath_noise(na + n + nt, env, 2.0, 300.0)
        ge = np.zeros(na + n + nt)
        if na > 0:
            ge[:na] = smoothstep(lin01(na)) * 0.9
            ge[na:na + n] = breath * (0.35 + 0.65 * g) + 0.9 * (1.0 - smoothstep(np.arange(n) / max(1.0, 0.02 * sr)))
        else:
            ge[na:na + n] = breath * (0.35 + 0.65 * g)
        if nt > 0:
            ge[na + n:] = breath * 0.6 * np.exp(-4.0 * lin01(nt))
        out = np.zeros(na + n + nt)
        out[na:na + n] += y * (1.0 - 0.5 * breath)
        out += nz * ge * 0.55
        return out * amp * self.voice_rms, na

    def bout(self, syl: str, n: int, f_start: float, f_end: float, rate: float = 4.8, amp0: float = 1.0,
             amp_decay: float = 0.88, breath: float = 0.35, dur_frac: float = 0.55, drop_st: float = 3.0,
             jitter_t: float = 0.08, jitter_f: float = 0.6, end_inhale: bool = True, inhale_dur: float = 0.32,
             inhale_level: float = 0.3, squeak: float = 0.0, creak: float = 0.0, accel: float = 0.0,
             asp: float = 0.025, decay: float = 2.5, first_long: float = 0.0, syls: Optional[Sequence[str]] = None,
             formant_st: float = 0.0, fs: Optional[Sequence[float]] = None,
             amps: Optional[Sequence[float]] = None) -> np.ndarray:
        """A laugh or sob bout: ``n`` pulses at ``rate`` per second, pitch ``f_start -> f_end`` across
        the bout (each pulse falls by ``drop_st``), getting softer, optionally ending in a gasp.
        ``fs`` / ``amps``: explicit pitch (Hz) and loudness per pulse instead."""
        sr = self.sr
        parts = []
        t = 0.0
        for k in range(n):
            u = k / max(1, n - 1)
            fc = fs[k] if fs is not None else f_start * (f_end / f_start) ** u
            fk = fc * 2.0 ** (jitter_f * self.rnd.normal() / 12.0)
            per = (1.0 / rate) * (1.0 - accel * (u - 0.5)) * (1.0 + jitter_t * self.rnd.normal())
            d = per * dur_frac * (1.0 + (first_long if k == 0 else 0.0))
            s = syl if syls is None else syls[k % len(syls)]
            ak = amps[k] if amps is not None else amp0 * amp_decay ** k
            y, na = self.pulse(s, fk * 2.0 ** (drop_st / 24.0), fk * 2.0 ** (-drop_st / 24.0), d, amp=ak,
                               breath=breath, asp=asp, creak=creak, decay=decay, formant_st=formant_st)
            parts.append((t - na / sr, y))
            t += per
        if end_inhale:
            t += 0.04
            fe = fs[-1] if fs is not None else f_end
            parts.append((t, self.inhale(inhale_dur, inhale_level, squeak=squeak, sq_f=(fe * 2.2, fe * 2.8))))
        t0 = min(p[0] for p in parts)
        total = max(p[0] + len(p[1]) / sr for p in parts) - t0
        out = np.zeros(int(total * sr) + 8)
        for ts, y in parts:
            i = iround((ts - t0) * sr)
            m = min(len(y), len(out) - i)
            out[i:i + m] += y[:m]
        return out
