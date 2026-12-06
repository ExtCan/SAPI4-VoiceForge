"""The twelve emotion styles (round 4): three each for Laughter, Hysterical, Crying and Deranged.

Each style is ``fn(build, synth) -> (curves_fn, opts)``: it walks the line with ``build.build(...)``
(keeping, stretching and holding the speech, inserting laughs, sobs and breaths at pauses and
syllables) and returns the function that draws its curves plus its render settings. Phrase
indices are general: "the last phrase" is the last one whatever the line's length, and styles that
build up use an escalation level 0..2 spread over the phrases.
"""
from __future__ import annotations

import math
from typing import Callable

import numpy as np

from ..pitch import GrainMods
from .core import BQ_HSHELF, BQ_PEAK, SHELF_Q, CR, Rand, bq, iround, smooth_noise, vmap, TWO_PI
from .plan import Build, Curves, catch, pulse_curves, semi_shape, tremor, voice_break


def _lvl(k: int, K: int) -> int:
    """Escalation level (0, 1, 2) of phrase ``k`` of ``K``."""
    return 1 if K <= 1 else iround(2.0 * k / (K - 1))


# =============================================================================================
# LAUGHTER
# =============================================================================================
def laugh_between(B: Build, S) -> tuple[Callable, dict]:
    """Ha-ha laughs between the words; the words stay clear, a bit higher and smiling."""
    f = B.f

    def lead(b):
        b.gap_with(S.bout('ha', 5, 2.1 * f, 1.5 * f, rate=4.8, breath=0.4, inhale_dur=0.26), pre=0.0, post=0.12)

    def nop(b, k, j, n, nu):
        if k == 0 and j == n - 1:
            return {'pulses': (3, 5.0)}
        return None

    def pop(b, k, last):
        if last:
            b.gap_with(S.bout('ha', 7, 2.3 * f, 1.3 * f, rate=4.6, breath=0.4, inhale_dur=0.34, squeak=0.25),
                       pre=0.1, post=0.15)
            b.gap_with(S.bout('ha', 2, 1.5 * f, 1.3 * f, rate=4.0, amp0=0.5, breath=0.5, end_inhale=False),
                       pre=0.0, post=0.05)
            b.gap_with(S.shaky_exhale(0.55, 0.22, rate=6.0, depth=0.4), pre=0.0, post=0.1)
        elif k == 0:
            b.gap_with(S.bout('ha', 4, 2.0 * f, 1.5 * f, rate=5.0, breath=0.4, inhale_dur=0.24), post=0.1)
        else:
            b.gap_with(S.bout('ha', 2, 1.8 * f, 1.6 * f, rate=5.0, breath=0.45, end_inhale=False), post=0.06)
    B.build(nuc_op=nop, pause_op=pop, lead_op=lead)

    def curves(cv):
        cv.breath[:] = 0.12
        for r in B.nuc:
            if r.get('pulses'):
                pulse_curves(cv, r, hi_st=4.0, drop_st=3.0)
    return curves, dict(exag=1.25, formant_st=0.6, base_semi=2.0)


def laugh_through(B: Build, S) -> tuple[Callable, dict]:
    """Laughing through the words: vowels break into "ha" pulses, higher, smiling and breathy."""
    f = B.f

    def nop(b, k, j, n, nu):
        if nu[2] - nu[0] < 0.045:
            return None
        if j == n - 1:
            return {'pulses': (3, 5.2)}
        if (j + k) % 2 == 0:
            return {'pulses': (2, 5.4)}
        return None

    def pop(b, k, last):
        if last:
            b.gap_with(S.bout('ha', 6, 2.4 * f, 1.5 * f, rate=5.0, breath=0.45, inhale_dur=0.3, squeak=0.2),
                       pre=0.06, post=0.12)
        elif k == 0:
            b.gap_with(S.bout('he', 3, 2.4 * f, 2.1 * f, rate=6.0, amp0=0.7, breath=0.45, dur_frac=0.5,
                              inhale_dur=0.2), post=0.08)
        else:
            b.gap_with(S.inhale(0.18, 0.25), post=0.05)
    B.build(nuc_op=nop, pause_op=pop)

    def curves(cv):
        cv.breath[:] = 0.25
        for r in B.nuc:
            if r.get('pulses'):
                pulse_curves(cv, r, hi_st=5.0, drop_st=3.5, floor=0.25)
    return curves, dict(exag=1.3, formant_st=0.8, base_semi=4.0)


def laugh_belly(B: Build, S) -> tuple[Callable, dict]:
    """Big belly laugh: long hearty "hah-hah-HAH" bouts that build up and die down."""
    f = B.f

    def lead(b):
        n = 8
        fs = [f * (1.25 + 0.55 * math.sin(math.pi * (i + 0.5) / n)) for i in range(n)]
        amps = [0.45 + 0.55 * math.sin(math.pi * (i + 0.7) / (n + 1)) for i in range(n)]
        b.gap_with(S.bout('ha', n, 0.0, 0.0, rate=4.0, breath=0.35, fs=fs, amps=amps, dur_frac=0.6, inhale_dur=0.36,
                          squeak=0.15, syls=['uh', 'ha', 'ha', 'ha', 'ha', 'ha', 'ha', 'ha']), pre=0.0, post=0.1)

    def nop(b, k, j, n, nu):
        if j == n - 1 and k % 2 == 0:
            return {'pulses': (2, 4.2)}
        return None

    def pop(b, k, last):
        if last:
            n = 9
            fs = [f * (1.6 + 0.5 * math.sin(math.pi * (i + 1) / (n + 1)) - 0.04 * i) for i in range(n)]
            amps = [0.7 + 0.3 * math.sin(math.pi * (i + 1) / (n + 1)) for i in range(n)]
            b.gap_with(S.bout('ha', n, 0.0, 0.0, rate=4.3, breath=0.38, fs=fs, amps=amps, inhale_dur=0.45, squeak=0.5),
                       pre=0.08, post=0.08)
            b.gap_with(S.bout('ha', 5, 1.7 * f, 1.2 * f, rate=4.0, amp0=0.7, breath=0.42, inhale_dur=0.3, squeak=0.2),
                       pre=0.0, post=0.08)
            sigh, _ = S.pulse('ah', 1.35 * f, 1.0 * f, 0.55, amp=0.55, breath=0.6, decay=1.6, asp=0.06)
            b.gap_with(sigh, pre=0.0, post=0.1)
        elif k == 0:
            b.gap_with(S.bout('ha', 6, 1.9 * f, 1.3 * f, rate=4.2, breath=0.35, inhale_dur=0.38, squeak=0.2), post=0.1)
        else:
            b.gap_with(S.bout('ha', 3, 1.7 * f, 1.4 * f, rate=4.2, breath=0.4, end_inhale=False), post=0.06)
    B.build(nuc_op=nop, pause_op=pop, lead_op=lead)

    def curves(cv):
        cv.breath[:] = 0.18
        for r in B.nuc:
            if r.get('pulses'):
                pulse_curves(cv, r, hi_st=3.0, drop_st=3.0, floor=0.3)
        tremor(cv, 0.25, 5.0, B.rng)
    return curves, dict(exag=1.2, formant_st=0.3, base_semi=3.0)


# =============================================================================================
# HYSTERICAL
# =============================================================================================
def hyst_losing_it(B: Build, S) -> tuple[Callable, dict]:
    """Losing it: starts almost straight, the laugh breaks through more and more, and it ends in
    a high, wheezing laugh that can't stop."""
    f = B.f
    K = B.K_phrases

    def lvl_of(k, j, n):
        return _lvl(k, K) if K > 1 else iround(2.0 * j / max(1, n - 1))

    def nop(b, k, j, n, nu):
        lv = lvl_of(k, j, n)
        if lv == 1 and (j == 1 or j == n - 1):
            return {'pulses': (2, 5.8)}
        if lv == 2 and nu[2] - nu[0] >= 0.04:
            return {'pulses': (3 if j == n - 1 else 2, 6.2), 'stretch_c': 0.85}
        return None

    def pop(b, k, last):
        if last:
            n = 10
            fs = [f * (3.0 - 0.09 * i) for i in range(n)]
            b.gap_with(S.bout('hi', n, 0.0, 0.0, rate=5.6, breath=0.5, fs=fs, amp0=1.0, amp_decay=0.93,
                              syls=['ha', 'hi', 'ha', 'hi', 'hi'], inhale_dur=0.34, squeak=0.9), pre=0.04, post=0.06)
            b.gap_with(S.bout('hi', 6, 2.9 * f, 2.3 * f, rate=6.6, breath=0.55, amp0=0.8, dur_frac=0.5,
                              inhale_dur=0.3, squeak=1.0), pre=0.0, post=0.08)
            b.gap_with(S.bout('he', 3, 2.0 * f, 1.8 * f, rate=5.0, breath=0.6, amp0=0.45, end_inhale=False),
                       pre=0.0, post=0.05)
            b.gap_with(S.shaky_exhale(0.6, 0.25, rate=7.0, depth=0.5), pre=0.0, post=0.1)
        elif k == 0:
            sn = np.concatenate([S.snort(0.09, 0.35), np.zeros(int(0.17 * b.sr)), S.snort(0.08, 0.3),
                                 np.zeros(int(0.12 * b.sr))])
            b.gap_with(sn, post=0.05)
        else:
            b.gap_with(S.bout('hi', 4, 2.7 * f, 2.4 * f, rate=6.5, breath=0.45, dur_frac=0.5, amp0=0.75,
                              inhale_dur=0.2, squeak=0.4), post=0.06)
    B.build(phrase_stretch=lambda k: (1.0, 0.97, 0.9)[_lvl(k, K)], nuc_op=nop, pause_op=pop)

    def curves(cv):
        if K > 1:
            for k, (a, b) in enumerate(B.phrases):
                lv = _lvl(k, K)
                semi = (1.0, 3.0, 6.0)[lv]
                br = (0.08, 0.25, 0.45)[lv]
                cv.ramp(cv.semi, a - 0.05, b + 0.05, semi, semi + 1.0, fade=0.08)
                cv.ramp(cv.breath, a - 0.05, b + 0.05, br, br, fade=0.08)
        else:
            a, b = B.phrases[0]
            cv.ramp(cv.semi, a - 0.05, b + 0.05, 1.0, 7.0, fade=0.08)
            cv.ramp(cv.breath, a - 0.05, b + 0.05, 0.08, 0.45, fade=0.08)
        for r in B.nuc:
            if r.get('pulses'):
                pulse_curves(cv, r, hi_st=4.0 + 1.5 * lvl_of(r['k'], r['j'], r['n']), drop_st=3.0, floor=0.25)
        tremor(cv, 0.2, 7.0, B.rng, amp=0.05, a=B.phrases[0][0])
    return curves, dict(exag=1.3, formant_st=0.7, base_semi=0.0)


def hyst_giggle_fit(B: Build, S) -> tuple[Callable, dict]:
    """Giggle fit: high, fast "hee-hee-hee" giggles burst in between the words."""
    f = B.f
    K = B.K_phrases

    def gig(n, amp=0.7, hi=3.0):
        return S.bout('hi', n, hi * f, (hi - 0.4) * f, rate=7.2, breath=0.4, dur_frac=0.45, drop_st=2.0, amp0=amp,
                      end_inhale=False, accel=0.2)

    def lead(b):
        b.gap_with(gig(4, 0.75), pre=0.0, post=0.03)
        b.gap_with(S.inhale(0.15, 0.3, squeak=0.3, sq_f=(3.2 * f, 3.6 * f)), pre=0.0, post=0.06)

    def nop(b, k, j, n, nu):
        if j == 1 and n > 2:
            return {'gap_after': gig(3, 0.6, 3.1), 'gap_after_post': 0.04}
        if k == K - 1 and j == n - 2:
            return {'gap_after': gig(2, 0.55, 3.2), 'gap_after_post': 0.03}
        return None

    def pop(b, k, last):
        if last:
            b.gap_with(S.bout('hi', 8, 3.3 * f, 2.4 * f, rate=7.0, breath=0.45, dur_frac=0.45, drop_st=2.0,
                              accel=0.25, inhale_dur=0.24, squeak=0.6), pre=0.04, post=0.06)
            b.gap_with(S.bout('hi', 3, 2.7 * f, 2.5 * f, rate=6.0, breath=0.5, amp0=0.45, dur_frac=0.45,
                              end_inhale=False), pre=0.0, post=0.08)
        elif k == 0:
            b.gap_with(gig(5, 0.75, 3.1), post=0.02)
            b.gap_with(S.inhale(0.2, 0.3, squeak=0.5, sq_f=(3.0 * f, 3.5 * f)), pre=0.0, post=0.06)
        else:
            b.gap_with(gig(3, 0.65, 3.0), post=0.05)
    B.build(phrase_stretch=lambda k: 0.9, nuc_op=nop, pause_op=pop, lead_op=lead)

    def curves(cv):
        cv.breath[:] = 0.22
        for r in B.nuc:
            semi_shape(cv, r['oa'], r['ob'], [(0.0, -0.5), (0.6, 1.5), (1.0, 2.5)])
        tremor(cv, 0.25, 8.0, B.rng, amp=0.08)
    return curves, dict(exag=1.4, formant_st=1.0, base_semi=4.5)


def hyst_wheezing(B: Build, S) -> tuple[Callable, dict]:
    """Wheezing: the silent laugh that can't breathe - squeaky breaths in, airy "hhh hhh" pushes,
    and the words squeezed out high and strained."""
    f = B.f
    K = B.K_phrases

    def wheeze(d=0.22, lv=0.35):
        return S.inhale(d, lv, squeak=1.2, sq_f=(4.2 * f, 4.9 * f), env=S.env_i)

    def lead(b):
        b.gap_with(S.air_pulses(4, 5.2, 0.5), pre=0.0, post=0.0)
        b.gap_with(wheeze(0.26), pre=0.0, post=0.08)

    def nop(b, k, j, n, nu):
        if j == 1 and n > 2:
            return {'gap_after': wheeze(0.18, 0.3), 'gap_after_post': 0.03}
        if k == K - 1 and j == n - 2:
            return {'gap_after': np.concatenate([S.air_pulses(2, 6.0, 0.45), wheeze(0.16, 0.3)]),
                    'gap_after_post': 0.03}
        return None

    def pop(b, k, last):
        if last:
            b.gap_with(S.air_pulses(7, 5.6, 0.55, decay=0.93), pre=0.05, post=0.0)
            b.gap_with(wheeze(0.3, 0.4), pre=0.0, post=0.05)
            b.gap_with(S.air_pulses(5, 5.0, 0.45, decay=0.9), pre=0.0, post=0.0)
            b.gap_with(wheeze(0.26, 0.35), pre=0.0, post=0.1)
            sigh, _ = S.pulse('ho', 1.9 * f, 1.3 * f, 0.5, amp=0.5, breath=0.65, decay=1.5, asp=0.08)
            b.gap_with(sigh, pre=0.0, post=0.1)
        elif k == 0:
            b.gap_with(S.air_pulses(5, 5.5, 0.5), post=0.0)
            b.gap_with(wheeze(0.25), pre=0.0, post=0.06)
        else:
            b.gap_with(wheeze(0.2, 0.3), post=0.05)
    B.build(phrase_stretch=lambda k: 0.95, nuc_op=nop, pause_op=pop, lead_op=lead)

    def curves(cv):
        cv.breath[:] = 0.35
        cv.drive[:] = 0.35
        tremor(cv, 0.35, 9.0, B.rng, amp=0.15)
    return curves, dict(exag=0.8, formant_st=0.9, base_semi=5.0, drive_db=8.0)


# =============================================================================================
# CRYING
# =============================================================================================
def cry_sobbing(B: Build, S) -> tuple[Callable, dict]:
    """Sobbing: jerky sob intakes, a shaky voice that cracks and catches, drawn-out phrase ends that
    sink and break, sniffs."""
    f = B.f
    K = B.K_phrases

    def sobs(n=3, amp=0.8):
        return S.bout('uh', n, 2.0 * f, 1.7 * f, rate=3.2, breath=0.6, dur_frac=0.55, drop_st=-1.5, amp0=amp,
                      amp_decay=0.85, creak=0.35, end_inhale=False, decay=3.5, asp=0.04)

    def lead(b):
        b.gap_with(S.sob_inhale(3, 0.4, squeak=0.8, f_sq=(3.6 * f, 4.4 * f)), pre=0.0, post=0.05)
        b.gap_with(S.shaky_exhale(0.4, 0.22, rate=8.0, depth=0.7), pre=0.0, post=0.08)

    def nop(b, k, j, n, nu):
        if j == n - 1:
            return {'hold': 0.65 if k == K - 1 else 0.5}
        return None

    def pop(b, k, last):
        if last:
            b.gap_with(sobs(4, 0.85), pre=0.05, post=0.02)
            b.gap_with(S.sob_inhale(4, 0.42, squeak=0.9, f_sq=(3.6 * f, 4.6 * f)), pre=0.0, post=0.05)
            b.gap_with(S.shaky_exhale(1.0, 0.3, rate=7.5, depth=0.8), pre=0.0, post=0.15)
            b.gap_with(S.sniff(0.18, 0.28, wet=0.7), pre=0.0, post=0.1)
        elif k == 0:
            b.gap_with(sobs(3), post=0.02)
            b.gap_with(S.sob_inhale(3, 0.38, squeak=0.7, f_sq=(3.4 * f, 4.2 * f)), pre=0.0, post=0.1)
        else:
            b.gap_with(S.sniff(0.2, 0.3, wet=0.6), post=0.08)
            b.gap_with(S.inhale(0.3, 0.3, squeak=0.3, sq_f=(3.3 * f, 3.8 * f)), pre=0.0, post=0.08)
    B.build(phrase_stretch=lambda k: 1.15, nuc_op=nop, pause_op=pop, lead_op=lead)

    def curves(cv):
        cv.breath[:] = 0.3
        tremor(cv, 0.45, 6.0, B.rng, amp=0.2)
        for r in B.nuc:
            if r['j'] == 1:
                voice_break(cv, r['oa'] + 0.02, 0.13, 7.0)
            if r['j'] == 2 and r['n'] > 3:
                catch(cv, r['oa'] - 0.01, 0.05)
                voice_break(cv, r['oa'] + 0.05, 0.1, 4.0)
            if r['last']:
                a, b = r['oa'], r['ob']
                semi_shape(cv, a, b, [(0.0, 1.5), (0.3, 2.5), (1.0, -4.0)])
                cv.ramp(cv.gain, a, b, 1.0, 0.55, fade=0.04)
                cv.ramp(cv.breath, a, b, 0.35, 0.7, fade=0.04)
                cv.ramp(cv.creak, a + 0.3 * (b - a), b, 0.15, 0.4, fade=0.05)
    return curves, dict(exag=1.15, formant_st=0.0, base_semi=3.0, creak_rasp=GrainMods(0.02, 2.0, 0.7, 0))


def cry_tearful(B: Build, S) -> tuple[Callable, dict]:
    """Tearful: quiet weeping - a wobbly, breathy, stuffed-up voice that trails off, sniffles, a
    shaky breath in and a long sigh out."""
    sr = B.sr

    def lead(b):
        y = S.inhale(0.5, 0.25, shape='slow')
        y *= np.clip(1.0 + 0.5 * smooth_noise(len(y), sr, 9.0, B.rng), 0.2, 2.0)
        b.gap_with(y, pre=0.0, post=0.12)

    def nop(b, k, j, n, nu):
        if j == n - 1:
            return {'hold': 0.35}
        return None

    def pop(b, k, last):
        if last:
            b.gap_with(S.shaky_exhale(1.2, 0.26, rate=7.0, depth=0.55), pre=0.25, post=0.25)
            b.gap_with(S.sniff(0.18, 0.24, wet=0.9), pre=0.0, post=0.1)
        elif k == 0:
            b.gap_with(S.sniff(0.17, 0.26, wet=0.8), pre=0.15, post=0.12)
            b.gap_with(S.sniff(0.13, 0.2, wet=0.8), pre=0.0, post=0.25)
            y = S.inhale(0.42, 0.22, shape='slow')
            y *= np.clip(1.0 + 0.6 * smooth_noise(len(y), sr, 10.0, B.rng), 0.2, 2.0)
            b.gap_with(y, pre=0.0, post=0.1)
        else:
            b.gap_with(S.sniff(0.16, 0.24, wet=0.8), pre=0.1, post=0.15)
    B.build(phrase_stretch=lambda k: 1.25, nuc_op=nop, pause_op=pop, lead_op=lead)

    def curves(cv):
        cv.breath[:] = 0.45
        cv.gain[:] = 0.8
        tremor(cv, 0.3, 5.5, B.rng, amp=0.15)
        for r in B.nuc:
            if r['j'] == 2 and r['n'] > 3:
                catch(cv, r['oa'] - 0.005, 0.035)
            if r['last']:
                a, b = r['syl']
                semi_shape(cv, a, b, [(0.0, 0.5), (1.0, -3.5)])
                cv.ramp(cv.gain, a, b, 0.8, 0.35, fade=0.05)
                cv.ramp(cv.breath, a, b, 0.45, 0.8, fade=0.05)

    def post(y):
        # stuffed-up nose: more low murmur, less mouth brightness
        return bq(y, sr, (BQ_PEAK, 260.0, 1.2, 4.0), (BQ_PEAK, min(1600.0, 0.15 * sr), 0.9, -5.0),
                  (BQ_HSHELF, min(3500.0, 0.3 * sr), SHELF_Q, -6.0))
    return curves, dict(exag=0.85, formant_st=0.0, base_semi=1.5, post=post)


def cry_bawling(B: Build, S) -> tuple[Callable, dict]:
    """Bawling: the main word of each phrase stretched into a high "waaah" that rises, wobbles and
    breaks, big gasps and "uh-hu-hu" sobs."""
    f = B.f
    L = B.L
    K = B.K_phrases

    def sobs(n=3, amp=0.9):
        return S.bout('uh', n, 2.4 * f, 2.0 * f, rate=3.6, breath=0.5, dur_frac=0.55, drop_st=-1.0, amp0=amp,
                      amp_decay=0.88, creak=0.25, end_inhale=False, decay=3.0)

    def strongest(k):
        ns = L.nuclei_in(k)
        best, bv = 0, None
        for i, q in enumerate(ns):
            v = (q[2] - q[0]) * 10.0 ** (q[3] / 20.0)
            if bv is None or v > bv:
                best, bv = i, v
        return best

    def nop(b, k, j, n, nu):
        if j == strongest(k):
            return {'hold': 0.7 if 0 < k < K - 1 else 0.95}
        if j == n - 1:
            return {'hold': 0.45}
        return None

    def gasp():
        return S.inhale(0.4, 0.42, squeak=1.0, sq_f=(3.8 * f, 4.8 * f))

    def lead(b):
        b.gap_with(gasp(), pre=0.0, post=0.06)

    def wail_contour(u):
        return (2.0 * math.sin(math.pi * min(1.0, u / 0.35)) if u < 0.35 else 0.0) - 7.0 * max(0.0, u - 0.35) / 0.65

    def pop(b, k, last):
        if not last:
            b.gap_with(sobs(3 if k == 0 else 2), post=0.0)
            b.gap_with(gasp(), pre=0.04, post=0.08)
        else:
            b.gap_with(sobs(4), pre=0.04, post=0.0)
            b.gap_with(gasp(), pre=0.04, post=0.05)
            wail, _ = S.pulse('aw', 2.6 * f, 1.5 * f, 1.3, amp=1.0, breath=0.35, decay=1.2, asp=0.05,
                              contour=wail_contour, vib=(0.6, 5.5), creak=0.15)
            b.gap_with(wail, pre=0.0, post=0.08)
            b.gap_with(S.sob_inhale(3, 0.4, squeak=1.0, f_sq=(3.8 * f, 4.6 * f)), pre=0.0, post=0.1)
    B.build(phrase_stretch=lambda k: 1.1, nuc_op=nop, pause_op=pop, lead_op=lead)

    def curves(cv):
        cv.breath[:] = 0.25
        cv.drive[:] = 0.3
        t = np.arange(cv.n) / CR
        cv.semi += 0.55 * vmap(math.sin, TWO_PI * 5.5 * t) + 0.35 * smooth_noise(cv.n, CR, 4.0, B.rng)
        for r in B.nuc:
            a, b = r['oa'], r['ob']
            if b - a > 0.5:                  # the wail
                semi_shape(cv, a, b, [(0.0, 0.0), (0.25, 4.0), (0.45, 5.0), (1.0, -5.0)])
                voice_break(cv, a + 0.42 * (b - a), 0.16, 6.0)
                cv.ramp(cv.gain, a, b, 1.15, 0.7, fade=0.05)
                cv.ramp(cv.drive, a, b, 0.5, 0.2, fade=0.05)
            elif r['last']:
                semi_shape(cv, a, b, [(0.0, 1.0), (1.0, -4.0)])
                cv.ramp(cv.breath, a, b, 0.3, 0.6, fade=0.04)
    return curves, dict(exag=1.3, formant_st=0.3, base_semi=6.0, drive_db=7.0)


# =============================================================================================
# DERANGED
# =============================================================================================
SHAPES = {
    'rise': [(0.0, -1.0), (1.0, 9.0)],
    'fall': [(0.0, 8.0), (1.0, -5.0)],
    'arch': [(0.0, -2.0), (0.5, 9.0), (1.0, -3.0)],
    'dip': [(0.0, 5.0), (0.5, -5.0), (1.0, 6.0)],
    'high': [(0.0, 10.0), (1.0, 11.0)],
    'low': [(0.0, -4.0), (1.0, -5.0)],
    'zig': [(0.0, 6.0), (0.33, -4.0), (0.66, 7.0), (1.0, -3.0)],
}
UNHINGED_ORDER = ('rise', 'low', 'arch', 'high', 'fall', 'zig', 'dip', 'rise', 'fall', 'high', 'low', 'arch', 'zig',
                  'rise', 'dip', 'fall', 'high', 'arch')
UNHINGED_STRETCH = (0.7, 1.0, 2.6, 0.6, 1.0, 1.8, 0.65, 1.2, 0.6, 2.2, 0.7, 1.9, 0.6, 1.0, 2.4, 0.8, 1.0, 1.5)


def der_unhinged(B: Build, S) -> tuple[Callable, dict]:
    """Unhinged: wild swoops on every syllable, rushing and dragging, a stutter, a whisper and a
    shout out of nowhere, and a manic cackle."""
    f = B.f
    L = B.L
    K = B.K_phrases
    first = L.nuclei[0]
    stut_a = max(L.spans[0][0] - 0.01, first[0] - 0.06)
    stut_b = first[0] + 0.6 * (first[2] - first[0])
    stut = B.span_copy(stut_a, stut_b, semi=lambda u: 4.0 + 3.0 * u)
    stut2 = B.span_copy(stut_a, stut_b, semi=lambda u: 9.0 - 2.0 * u)
    gapz = np.zeros(int(0.07 * B.sr))

    def nop(b, k, j, n, nu):
        gi = len(b.nuc)
        s = UNHINGED_STRETCH[gi % len(UNHINGED_STRETCH)]
        op = {}
        if s >= 2.0:
            op['hold'] = (nu[2] - nu[0]) * s
        else:
            op['stretch'] = s
            op['stretch_c'] = 0.8 if s < 1.0 else 1.0
        if gi == 0:
            op['gap_before'] = np.concatenate([stut, gapz, stut2, gapz])
            op['gap_before_post'] = 0.0
        return op

    def cackle(n=12, amp=0.9):
        fs = [f * (1.3 + 1.3 * math.sin(math.pi * min(1.0, (i + 1) / (0.7 * n)) / 2.0)
                   - (0.5 * max(0.0, i - 0.7 * n) / (0.3 * n))) for i in range(n)]
        return S.bout('he', n, 0.0, 0.0, rate=6.6, breath=0.3, fs=fs, amp0=amp, amp_decay=0.97, dur_frac=0.5,
                      drop_st=1.5, creak=0.35, accel=0.35, syls=['he', 'he', 'ha', 'he', 'ha', 'ha'], inhale_dur=0.22,
                      squeak=0.4)

    def pop(b, k, last):
        if last:
            b.gap_with(cackle(), pre=0.1, post=0.05)
            b.gap_with(S.bout('ha', 2, 1.6 * f, 1.3 * f, rate=3.5, amp0=0.6, breath=0.3, creak=0.3, end_inhale=False),
                       pre=0.0, post=0.1)
        elif k == 0:
            b.gap_with(S.bout('he', 3, 1.5 * f, 1.4 * f, rate=8.0, breath=0.25, dur_frac=0.5, creak=0.5, amp0=0.7,
                              end_inhale=False), post=0.08)
        else:
            b.gap_with(S.inhale(0.2, 0.45, env=S.env_i), post=0.05)
    B.build(nuc_op=nop, pause_op=pop)

    def curves(cv):
        for i, r in enumerate(B.nuc):
            a, b = r['syl']
            semi_shape(cv, a, b, SHAPES[UNHINGED_ORDER[i % len(UNHINGED_ORDER)]])
        if B.nuc:
            ws = B.nuc[min(4, len(B.nuc) - 1)]['syl']           # one whispered word ...
            cv.ramp(cv.breath, ws[0], ws[1], 1.0, 1.0, fade=0.02)
            cv.ramp(cv.gain, ws[0], ws[1], 0.6, 0.6, fade=0.02)
            recs = [r for r in B.nuc if r['k'] == min(1, K - 1)]
            if recs:                                            # ... and one shouted
                sh = recs[-1]['syl']
                cv.ramp(cv.drive, sh[0], sh[1], 1.0, 1.0, fade=0.02)
                cv.ramp(cv.gain, sh[0], sh[1], 1.5, 1.5, fade=0.02)
        tremor(cv, 0.3, 7.0, B.rng)
    return curves, dict(exag=1.5, formant_st=0.0, base_semi=1.0, drive_db=12.0)


def der_creepy(B: Build, S) -> tuple[Callable, dict]:
    """Creepy: slow, low and gravelly, half whispered, sing-song, then a sudden shout - heavy
    breathing in the pauses and a low chuckle."""
    f = B.f
    K = B.K_phrases

    def lead(b):
        b.gap_with(S.inhale(0.6, 0.3, shape='slow', env=S.env_u), pre=0.0, post=0.15)

    def nop(b, k, j, n, nu):
        if k == K - 1 and j == n - 1:
            return {'stretch': 1.0, 'stretch_c': 1.0}
        if j == n - 1:
            return {'hold': 0.45}
        return None

    def pop(b, k, last):
        if last:
            chuckle = S.bout('he', 4, 0.95 * f, 0.85 * f, rate=4.5, breath=0.35, amp0=0.55, amp_decay=0.9, creak=0.6,
                             dur_frac=0.55, end_inhale=False)
            b.gap_with(chuckle, pre=0.45, post=0.05)
            b.gap_with(S.shaky_exhale(0.7, 0.2, rate=3.0, depth=0.2, env=S.env_u), pre=0.0, post=0.1)
        elif k == 0:
            b.gap_with(S.shaky_exhale(0.7, 0.3, rate=3.0, depth=0.2, env=S.env_u), pre=0.1, post=0.05)
            b.gap_with(S.inhale(0.6, 0.28, shape='slow', env=S.env_u), pre=0.0, post=0.12)
        else:
            b.gap_with(S.inhale(0.5, 0.26, shape='slow', env=S.env_u), pre=0.15, post=0.12)
    B.build(phrase_stretch=lambda k: 1.0 if k == K - 1 else 1.35, nuc_op=nop, pause_op=pop, lead_op=lead)

    def curves(cv):
        cv.creak[:] = 0.65
        for i, r in enumerate(B.nuc):            # every other syllable whispered, but not in the last phrase
            a, b = r['syl']
            if r['k'] < K - 1 and i % 2 == 1:
                cv.ramp(cv.breath, a, b, 0.9, 0.9, fade=0.03)
                cv.ramp(cv.gain, a, b, 0.75, 0.75, fade=0.03)
        p2 = [r for r in B.nuc if r['k'] == K - 1]
        nshout = 2 if len(p2) >= 3 else 1
        for i, r in enumerate(p2[:-nshout]):     # sing-song through the last phrase ...
            a, b = r['syl']
            semi_shape(cv, a, b, [(0.0, 0.0), (0.5, 6.0 if i % 2 == 0 else -2.0), (1.0, 2.0 if i % 2 == 0 else 0.0)])
            cv.ramp(cv.creak, a, b, 0.3, 0.3, fade=0.03)
            cv.ramp(cv.breath, a, b, 0.6, 0.6, fade=0.03)
            cv.ramp(cv.gain, a, b, 0.8, 0.8, fade=0.03)
        if p2:                                   # ... then its last word shouted
            a, b = p2[-nshout]['syl'][0], p2[-1]['syl'][1]
            cv.ramp(cv.semi, a, b, 12.0, 9.0, fade=0.015)
            cv.ramp(cv.drive, a, b, 1.0, 1.0, fade=0.015)
            cv.ramp(cv.gain, a, b, 2.0, 1.6, fade=0.015)
            cv.ramp(cv.creak, a, b, 0.2, 0.2, fade=0.015)
            cv.ramp(cv.breath, a, b, 0.0, 0.0, fade=0.015)
    return curves, dict(exag=0.7, formant_st=-0.8, base_semi=-3.0, creak_rasp=GrainMods(0.03, 2.5, 0.85, 0),
                        drive_db=14.0)


def der_manic(B: Build, S) -> tuple[Callable, dict]:
    """Manic: fast, high and jumpy, giggles jammed between words, words said again, panting."""
    f = B.f
    L = B.L
    K = B.K_phrases
    jumps: Rand = B.jumps
    p0 = L.nuclei_in(0)
    pl = L.nuclei_in(K - 1)
    rep1 = rep2 = rep3 = None
    if p0:
        a = L.cut_point(p0[-3][2], p0[-2][0]) if len(p0) >= 3 else p0[-1][0] - 0.1
        rep1 = B.span_copy(a, L.spans[0][1], semi=lambda u: 7.0 + 2.0 * u, stretch=0.8, exag=1.4)
    if pl:
        a = L.cut_point(pl[-3][2], pl[-2][0]) if len(pl) >= 3 else pl[-1][0] - 0.1
        rep2 = B.span_copy(a, L.spans[K - 1][1], semi=lambda u: 6.0 - 3.0 * u, stretch=0.75, exag=1.4)
        rep3 = B.span_copy(a, L.spans[K - 1][1], semi=lambda u: 11.0 - 5.0 * u, stretch=0.85, exag=1.4)

    def gig(n=2, amp=0.6):
        return S.bout('hi', n, 3.0 * f, 2.8 * f, rate=7.5, breath=0.35, dur_frac=0.45, drop_st=2.0, amp0=amp,
                      end_inhale=False)

    def nop(b, k, j, n, nu):
        if (k == 0 and j == 2) or (0 < k < K - 1 and j == 1):
            return {'gap_after': gig(2), 'gap_after_post': 0.02}
        return None

    def pop(b, k, last):
        if last:
            if rep2 is not None:
                b.gap_with(rep2, pre=0.03, post=0.02)
                b.gap_with(rep3, pre=0.0, post=0.03)
            b.gap_with(S.bout('hi', 5, 3.2 * f, 2.6 * f, rate=7.5, breath=0.4, dur_frac=0.45, drop_st=2.0, amp0=0.8,
                              end_inhale=False, accel=0.3), pre=0.0, post=0.0)
        elif k == 0:
            if rep1 is not None:
                b.gap_with(rep1, pre=0.04, post=0.03)
            b.gap_with(S.pant(4, 0.32), pre=0.0, post=0.03)
        else:
            b.gap_with(S.pant(2, 0.3), pre=0.0, post=0.02)
    B.build(phrase_stretch=lambda k: 0.78, nuc_op=nop, pause_op=pop, keep_tail=0.05)

    def curves(cv):
        cv.breath[:] = 0.12
        for rr in B.nuc:
            a, b = rr['syl']
            j0 = -4.0 + 9.0 * jumps.uniform()
            j1 = j0 + (-4.0 + 8.0 * jumps.uniform())
            semi_shape(cv, a, b, [(0.0, j0), (0.15, j0), (0.85, j1), (1.0, j1)])
        tremor(cv, 0.2, 9.0, B.rng, amp=0.1)
    return curves, dict(exag=1.5, formant_st=0.6, base_semi=4.0)


DESIGNS: dict[str, dict[str, Callable]] = {
    'laughter': {'between words': laugh_between, 'through words': laugh_through, 'belly laugh': laugh_belly},
    'hysterical': {'losing it': hyst_losing_it, 'giggle fit': hyst_giggle_fit, 'wheezing': hyst_wheezing},
    'crying': {'sobbing': cry_sobbing, 'tearful': cry_tearful, 'bawling': cry_bawling},
    'deranged': {'unhinged': der_unhinged, 'creepy': der_creepy, 'manic': der_manic},
}
