"""The Wave Synth's synthesizer: a score in, 16-bit sound out.

It works on *engine settings*, a dict close to the prototype the sound was approved with (round 4, item 7),
which :func:`voiceforge.wavesynth.voice.to_engine` makes from a voice's settings. Three ways of making the
vowels:

* ``filters``: a buzz and a hiss through a chain of resonators, one per formant (the classic way);
* ``oscillators``: each formant an oscillator of its own, started again at every pitch period (the chip way);
* ``vocoder``: a formant voice shapes, band by band, a chord of saw waves.

Then the tools that move the pitch (vibrato, whole notes or glide, arpeggio, LFOs, shaky voice, creak), the
filter, tremolo, the robot extras and the effects, and the finish (level and bits). Every tool keeps the
timing of the line, so the lip-sync never moves; randomness comes from two generators seeded by ``seed``, so a
voice says a line the same way every time.
"""
from __future__ import annotations

import math
from typing import Optional, Tuple

import numpy as np

from .dsp import (box, delayed, dc_block, fft_filter, follow, held_random, impulse_response, level, lfo_wave,
                  noise, peak_gain, quantize_semitones, resonator_coefs, run_resonator, soft_limit, source_wave,
                  svf)
from .line import PhoneLine
from .phones import BANDWIDTHS, HIGH_FORMANTS
from .score import score

__all__ = ['render_settings', 'pitch_track', 'creak_region', 'voiced_ramp', 'VOICE_TOOL_KEYS', 'LFO_TARGETS',
           'ARPEGGIOS', 'CHORDS']

#: the settings that change the voice's pitch or its pulses (the vocoder's modulator gets none of them)
VOICE_TOOL_KEYS = ('vibrato', 'vibrato_delay', 'vibrato_rate', 'arpeggio', 'lfo', 'lfo2', 'creak', 'growl',
                   'glide_time', 'semitones', 'jitter', 'shaky')
#: what an LFO can move (engine names)
LFO_TARGETS = ('pitch', 'volume', 'formants', 'filter', 'duty')
#: the arpeggio chords, in semitones over the note
ARPEGGIOS = {'major': (0, 4, 7), 'minor': (0, 3, 7), 'octave': (0, 12), 'fifth_octave': (0, 7, 12)}
#: the vocoder's chords, in semitones over the root
CHORDS = {'fifth_octave': (0, 7, 12), 'octaves': (0, 12), 'major': (0, 4, 7), 'minor': (0, 3, 7),
          'single': (0,)}


# =============================================================================================
# modulation: LFOs, where a voice creaks, the pitch track
# =============================================================================================
def lfos(voice: dict, target: str, n: int, fs: int, rng) -> Optional[np.ndarray]:
    """The sum of the voice's LFOs ('lfo', 'lfo2') aimed at ``target``, each times its depth (None: none)."""
    out = None
    for key in ('lfo', 'lfo2'):
        d = voice.get(key)
        if not d or d.get('target', 'pitch') != target or not d.get('depth'):
            continue
        w = lfo_wave(d.get('shape', 'sine'), float(d.get('rate', 2.0)), n, fs, rng, float(d.get('phase', 0.0)))
        w = w * float(d['depth'])
        out = w if out is None else out + w
    return out


def voiced_ramp(av: np.ndarray, fs: int, delay: float, fade: float = 0.2) -> np.ndarray:
    """0 at the start of every voiced stretch (voicing above 0.25), rising to 1 between ``delay`` and
    ``delay + fade`` seconds into it: how a singer's vibrato starts."""
    on = av > 0.25
    out = np.zeros(len(av))
    i, n = 0, len(av)
    d, f = int(delay * fs), max(1, int(fade * fs))
    while i < n:
        if not on[i]:
            i += 1
            continue
        j = i
        while j < n and on[j]:
            j += 1
        k = np.arange(j - i)
        out[i:j] = np.clip((k - d) / float(f), 0.0, 1.0)
        i = j
    return out


def creak_region(sc: dict, fs: int, seconds: float = 0.35, ramp: float = 0.12) -> np.ndarray:
    """0..1 over the last ``seconds`` of voiced sound before every pause and before the end (a trailing s or t
    does not count), rising over its first ``ramp`` seconds: where a voice creaks.

    The phrases end where the pauses start. The voice dies away a moment into a pause (the voicing is smoothed);
    that last millisecond or so is not creaked, as in the sound approved by ear (holding the creak through it
    moves every later pulse a little, so the approved voices would no longer match sample for sample)."""
    n = sc['n']
    env = np.zeros(n)
    voiced = sc['AV'] > 0.3
    ends = [a for (a, b), inf in zip(sc['spans'], sc['infos']) if inf[0] == 'Q' and a > 0]
    vi = np.nonzero(voiced)[0]
    if len(vi):
        ends.append(int(vi[-1]) + 1)
    ends = sorted(set(ends))
    L, R = int(seconds * fs), max(1, int(ramp * fs))
    prev = 0
    for e in ends:
        idx = vi[(vi >= prev) & (vi < e)]
        if len(idx):
            take = idx[-L:]
            a = int(take[0])
            k = np.arange(e - a)
            env[a:e] = np.maximum(env[a:e], np.clip(k / float(R), 0.0, 1.0))
        prev = e
    return env * voiced


def tremor(n: int, fs: int, rng, rate: float = 5.5) -> Tuple[np.ndarray, np.ndarray]:
    """Two uneven wobbles about ``rate`` times a second (for the pitch and the loudness of a shaky voice): a sine
    whose phase and size drift at random, as a tremor does."""
    t = np.arange(n) / float(fs)
    drift = lfo_wave('smooth', 1.3, n, fs, rng)
    size = 0.65 + 0.35 * lfo_wave('smooth', 1.9, n, fs, rng)
    ph = 2 * np.pi * rate * t + 1.6 * drift
    return np.sin(ph) * size, np.sin(ph + 0.9) * size


def shape_pitch(f0: np.ndarray, fs: int, pitch: Optional[float], intonation: float, vibrato: float = 0.0,
                vib_rate: float = 5.5, semitones: bool = False) -> np.ndarray:
    """The reader's pitch moved to ``pitch`` (Hz, the median) with its ups and downs times ``intonation``;
    a plain vibrato (``vibrato`` cents) and whole notes if asked. ``pitch`` None keeps the line's own pitch (a
    sung line: the melody is the pitch)."""
    st = 12 * np.log2(np.maximum(f0, 30) / 100.0)
    if pitch is not None:
        mean = float(np.median(st))
        st = (st - mean) * intonation + 12 * math.log2(pitch / 100.0)
    out = 100.0 * 2 ** (st / 12.0)
    if vibrato:
        t = np.arange(len(out)) / fs
        out = out * 2 ** (vibrato / 1200.0 * np.sin(2 * np.pi * vib_rate * t))
    if semitones:
        out = quantize_semitones(out)
    return out


def pitch_track(sc: dict, voice: dict, fs: int, trng, semitones_default: bool = False) -> np.ndarray:
    """The pitch (Hz per sample): the reader's intonation scaled (pitch, intonation), then the tools that move
    it: vibrato, whole notes or gliding, arpeggio, the pitch LFOs, a shaky voice and creak."""
    n = sc['n']
    semis = voice.get('semitones', semitones_default)
    delay = voice.get('vibrato_delay')
    old_vib = voice.get('vibrato', 0.0) if delay is None else 0.0          # a plain vibrato, from the start
    f0 = shape_pitch(sc['f0'], fs, None if voice.get('pitch_absolute') else voice['pitch'], voice['intonation'],
                     old_vib, vib_rate=voice.get('vibrato_rate', 5.5), semitones=semis)
    if semis and voice.get('glide_time'):               # whole notes, sliding from one to the next
        r = math.exp(-1.0 / (float(voice['glide_time']) * fs))
        st = np.log2(f0).tolist()
        y = st[0] if st else 0.0
        for i, v in enumerate(st):
            y = v + r * (y - v)
            st[i] = y
        f0 = 2.0 ** np.array(st)
    cents = np.zeros(n)
    if delay is not None and voice.get('vibrato'):     # a singer's vibrato: it starts after a moment
        t = np.arange(n) / fs
        cents += float(voice['vibrato']) * voiced_ramp(sc['AV'], fs, float(delay)) * np.sin(
            2 * np.pi * float(voice.get('vibrato_rate', 5.5)) * t)
    arp = voice.get('arpeggio')
    if arp:                                            # the chip chord: the pitch steps through the notes fast
        notes = list(arp.get('notes', (0, 4, 7)))
        k = (np.arange(n) * float(arp.get('rate', 50.0)) / fs).astype(int) % len(notes)
        cents += 100.0 * np.array(notes, float)[k]
    lp = lfos(voice, 'pitch', n, fs, trng)
    if lp is not None:
        cents += lp
    if voice.get('shaky'):                              # a quavering voice: a tremor, and rough periods
        a = float(voice['shaky'])
        tp, _ = tremor(n, fs, np.random.default_rng(int(trng.integers(1 << 30))))
        cents += a * 90.0 * tp + a * 40.0 * held_random(n, fs, 1.0 / max(60.0, voice['pitch']), trng)
    if cents.any():
        f0 = f0 * 2.0 ** (cents / 1200.0)
    if voice.get('creak'):                             # vocal fry: down to an uneven 48 Hz at the ends of phrases
        e = creak_region(sc, fs) * float(voice['creak'])
        low = 48.0 * 2.0 ** (300.0 * held_random(n, fs, 1.0 / 48.0, trng) / 1200.0)
        f0 = np.exp(np.log(f0) * (1 - e) + np.log(low) * e)
    return f0


def period_index(f0: np.ndarray, fs: int) -> np.ndarray:
    """The number of the pitch period each sample is in (the buzz starts a period when its phase wraps)."""
    ph = np.cumsum(np.clip(f0 / fs, 1e-6, 0.5))
    return np.floor(ph).astype(np.int64)


# =============================================================================================
# the three ways of making the vowels
# =============================================================================================
def formant_filters(sc: dict, voice: dict, rng) -> np.ndarray:
    """The classic way: a buzz and a hiss through a chain of resonators (one per formant)."""
    fs, n = sc['fs'], sc['n']
    fscale = voice.get('formant_scale', 1.0)
    trng = voice.get('_trng') or np.random.default_rng(1234)
    f0 = pitch_track(sc, voice, fs, trng)
    if voice.get('jitter'):                            # drift: the pitch wanders a little at random
        f0 = f0 * (1 + voice['jitter'] * box(rng.standard_normal(n), int(0.02 * fs)) * 3)
    duty = voice.get('duty', 0.5)
    ld = lfos(voice, 'duty', n, fs, trng)
    if ld is not None:                                 # pulse-width modulation
        duty = np.clip(duty + ld, 0.05, 0.95)
    src = source_wave(voice['source'], f0, fs, duty)
    if voice.get('shaky') or voice.get('creak'):
        k = period_index(f0, fs)
        g = np.ones(n)
        if voice.get('shaky'):                         # the tremor in the loudness, and uneven pulses
            a = float(voice['shaky'])
            _, tl_ = tremor(n, fs, np.random.default_rng(4321))
            pulse = 1.0 + a * 0.35 * trng.uniform(-1.0, 1.0, int(k.max()) + 1 if n else 1)
            g = g * (1.0 + a * 0.35 * tl_) * pulse[k]
        if voice.get('creak'):                         # creaking pulses are uneven too
            e = creak_region(sc, fs) * float(voice['creak'])
            pulse = trng.uniform(0.45, 1.25, int(k.max()) + 1 if n else 1)
            g = g * (1 - e + e * pulse[k])
        src = src * g
    if voice.get('growl'):                             # every other pulse louder: a rough, growling voice
        k = period_index(f0, fs)
        g = float(voice['growl'])
        src = src * (1.0 + g * np.where(k % 2 == 0, 1.0, -1.0))
    if voice.get('steady_source'):                     # sung: as loud on a high note as on a low one (the buzz's
        loc = np.sqrt(np.maximum(box(src ** 2, max(2, int(0.03 * fs))), 1e-12))     # level held over 30 ms)
        src = src * (0.5 / loc)
    else:
        srms = _fixed(voice, 'source', lambda: float(np.sqrt(np.mean(src ** 2))))
        if srms > 0:
            src = src * (0.5 / srms)                  # every wave as loud as the noise before the filters
    nz = noise(voice.get('noise', 'white'), n, fs, rng)
    asp = noise('white', n, fs, rng)
    av = sc['AV'] * voice.get('voicing', 1.0)
    breath = voice.get('breath', 0.0)
    if voice['source'] == 'none':                      # whisper: the voicing becomes breath
        exc = (av * 0.9 + sc['AH']) * asp
    else:
        exc = av * src + (sc['AH'] + breath * av) * asp
    nform = voice.get('formants', 5)
    y = exc
    bws = voice.get('bandwidths', BANDWIDTHS)
    lf = lfos(voice, 'formants', n, fs, trng)
    fsc = fscale if lf is None else fscale * (1.0 + np.clip(lf, -0.6, 1.5))     # a head that grows and shrinks
    for k in range(nform):
        if k < 3:
            Fk = sc['F'][k] * fsc
        else:
            Fk = HIGH_FORMANTS[k - 3] * fsc * np.ones(n)
        if np.min(0.45 * fs - Fk) < 0 and k >= 3:
            continue
        bw = sc['BW'][k] * (bws[k] / BANDWIDTHS[k]) if k < 3 else np.full(n, bws[k])
        A, B, C = resonator_coefs(Fk, bw * (1.0 + 0.3 * (fscale - 1)), fs)
        y = run_resonator(y, A, B, C)
    vowels = sc['AV'] > 0.8
    vr = _fixed(voice, 'vowels', lambda: float(np.sqrt(np.mean(y[vowels] ** 2))) if vowels.any()
                else float(np.sqrt(np.mean(y ** 2))))
    y = y * (0.3 / max(vr, 1e-9))                     # the vowels at a fixed level, so the hiss sits right
    # the hiss: a band of noise in parallel
    nc = np.minimum(sc['NC'] * min(fscale, 1.15), 0.42 * fs)
    nb = sc['NB']
    A, B, C = resonator_coefs(nc, nb, fs)
    g = peak_gain(A, B, C, nc, fs)
    fr = run_resonator(nz, A / np.maximum(g, 1e-6), B, C)
    fric = sc['AF'] * voice.get('hiss', 1.0)
    if voice['source'] != 'none':                      # voiced fricatives buzz: the noise follows the voice
        fric = fric * np.where(av > 0.2, 0.6 + 0.4 * (src > 0), 1.0)
    return y * voice.get('voice_gain', 1.0) + fr * fric * 0.5


def formant_oscillators(sc: dict, voice: dict, rng) -> np.ndarray:
    """The chip way: each formant is an oscillator of its own (square, pulse, triangle or sine), started
    again at every pitch period and fading like a struck string; the hiss is a shift-register noise.
    Everything moves in steps of a game console's frame (60 a second) and comes out in few bits."""
    fs, n = sc['fs'], sc['n']
    fscale = voice.get('formant_scale', 1.0)
    trng = voice.get('_trng') or np.random.default_rng(1234)
    f0 = pitch_track(sc, voice, fs, trng, semitones_default=True)
    frame_hz = float(voice.get('frame_hz', 60.0))
    hop = int(fs / frame_hz) if frame_hz > 0 else 1    # 0: smooth, no frames

    def stepped(x, how='first'):
        """Hold one value per frame: the first, or the loudest (so a short burst is not lost)."""
        if hop <= 1:
            return x
        if how == 'max':
            m = -(-len(x) // hop) * hop
            xp = np.concatenate([x, np.full(m - len(x), x[-1])]).reshape(-1, hop).max(axis=1)
            return np.repeat(xp, hop)[:len(x)]
        idx = (np.arange(len(x)) // hop) * hop
        return x[np.minimum(idx, len(x) - 1)]
    F = [stepped(sc['F'][k] * fscale) for k in range(3)]
    levels = 15.0
    av = np.round(stepped(sc['AV']) * levels) / levels
    af = np.round(stepped(np.maximum(sc['AF'], sc['AH'] * 0.7), 'max') * levels) / levels
    f0 = stepped(f0)
    wave = voice.get('wave', 'square')
    duty = voice.get('duty', 0.5)
    ld = lfos(voice, 'duty', n, fs, trng)
    dutyl = (np.clip(duty + ld, 0.05, 0.95) if ld is not None else np.full(n, float(duty))).tolist()
    amps = voice.get('formant_amps', (1.0, 0.6, 0.35))
    decay_bw = voice.get('decay_bw', (90.0, 140.0, 220.0))
    dec = [math.exp(-math.pi * bw / fs) for bw in decay_bw]
    nzc = stepped(sc['NC'])
    f0l = f0.tolist()
    Fl = [x.tolist() for x in F]
    avl = av.tolist()
    afl = af.tolist()
    ncl = nzc.tolist()
    out = [0.0] * n
    ph0 = 0.0
    ph = [0.0, 0.0, 0.0]
    env = [0.0, 0.0, 0.0]
    reg = 1
    acc = 0.0
    bit = 1.0
    short = voice.get('short_noise', False)

    def osc(p, duty):
        if wave == 'square':
            return 1.0 if p < 0.5 else -1.0
        if wave == 'pulse':
            return 1.0 if p < duty else -1.0
        if wave == 'triangle':
            return 1.0 - 4.0 * abs(p - 0.5)
        return math.sin(2 * math.pi * p)
    for i in range(n):
        ph0 += f0l[i] / fs
        if ph0 >= 1.0:
            ph0 -= 1.0
            ph = [0.0, 0.0, 0.0]
            env = [1.0, 1.0, 1.0]
        v = 0.0
        for k in range(3):
            ph[k] = (ph[k] + Fl[k][i] / fs) % 1.0
            env[k] *= dec[k]
            v += amps[k] * env[k] * osc(ph[k], dutyl[i])
        # the noise channel: its clock follows the hiss's centre (higher = brighter)
        acc += min(1.0, 2.2 * ncl[i] / fs)
        while acc >= 1.0:
            acc -= 1.0
            fb = (reg ^ (reg >> (6 if short else 1))) & 1
            reg = (reg >> 1) | (fb << 14)
            bit = 1.0 if reg & 1 else -1.0
        out[i] = avl[i] * v * 0.5 + afl[i] * bit * 0.25
    return np.array(out)


def vocoder(sc: dict, voice: dict, rng) -> np.ndarray:
    """A channel vocoder: a formant voice (the modulator) is split into bands, and the loudness of each band
    shapes the same band of a chord of saw waves (the carrier); where the voice hisses, the carrier is noise.

    Made clear in the second round (the first was a little hard to make out): narrow bands of two resonators
    each, the chord and the noise each made flat across the bands so the modulator alone sets the balance, a
    brighter modulator, faster envelopes in the high bands, a little noise under the chord, and the
    modulator's s and t passed straight through, as studio vocoders do.
    """
    fs, n = sc['fs'], sc['n']
    plain = {k: v for k, v in voice.items() if k not in VOICE_TOOL_KEYS}
    # (sung too: a low buzz shows the formants; sung, it stays at 110 Hz, so a vowel's bands come out the same
    # whatever else the render holds: the chord sings the tune)
    mod = formant_filters(sc, dict(plain, source='impulse', pitch=110, breath=0.0, pitch_absolute=False,
                                   intonation=0.0 if voice.get('steady_source') else 0.8), rng)
    chord = voice.get('chord', (0, 7, 12))
    trng = voice.get('_trng') or np.random.default_rng(1234)
    root = pitch_track(sc, dict(voice, semitones=voice.get('semitones', True)), fs, trng, True)
    car = sum(source_wave('saw', root * 2 ** (iv / 12.0), fs) for iv in chord) / float(len(chord))
    car = car / _fixed(voice, 'carrier', lambda: max(float(np.sqrt(np.mean(car ** 2))), 1e-9)) * 0.5
    nzc = rng.standard_normal(n) * 0.5
    unv = np.clip(box(np.maximum(sc['AF'], sc['AH']) * 1.6, int(0.01 * fs)), 0, 1)
    cn = float(voice.get('carrier_noise', 0.08))           # a little noise under the chord
    w_car = (1 - unv) * (1 - cn)
    w_nz = (unv + cn * (1 - unv)) * float(voice.get('noise_level', 0.3))
    pe = float(voice.get('preemph', 0.5))
    modp = np.append(mod[0], mod[1:] - pe * mod[:-1])             # brighter: the consonants carry the words
    out = np.zeros(n)
    bands = np.geomspace(float(voice.get('band_lo', 120.0)), min(float(voice.get('band_hi', 7200.0)), 0.44 * fs),
                         voice.get('bands', 20))
    q = float(voice.get('q', 8.0))
    passes = int(voice.get('passes', 2))
    t_hi, t_lo = voice.get('env_ms', (4.0, 8.0))
    for bi, fb in enumerate(bands):
        A, B, C = resonator_coefs(fb, fb / q, fs)
        A = A / peak_gain(A, B, C, fb, fs)
        h = impulse_response(A, B, C, fb / q, fs)
        for _ in range(passes - 1):
            h = np.convolve(h, impulse_response(A, B, C, fb / q, fs))
        m = fft_filter(modp, h)
        env = follow(follow(np.abs(m), fs, (t_hi if fb > 1500 else t_lo) / 1000.0), fs, 0.004)
        cv = fft_filter(car, h)                        # the chord and the noise, each flat across the bands, so
        cz = fft_filter(nzc, h)                        # the modulator alone sets the balance of vowels and hiss
        cv = cv / _fixed(voice, 'chord%d' % bi, lambda: max(float(np.sqrt(np.mean(cv ** 2))), 1e-9))
        cz = cz / _fixed(voice, 'noise%d' % bi, lambda: max(float(np.sqrt(np.mean(cz ** 2))), 1e-9))
        out += (cv * w_car + cz * w_nz) * env
    out = out / _fixed(voice, 'vocoder', lambda: max(float(np.sqrt(np.mean(out ** 2))), 1e-9))
    hiss = np.diff(np.diff(mod, prepend=0.0), prepend=0.0)        # the modulator's s and t, straight through
    hiss = hiss * np.clip(np.maximum(sc['AF'], sc['AH']) * 1.6, 0, 1)
    hr = _fixed(voice, 'hiss', lambda: max(float(np.sqrt(np.mean(hiss ** 2))), 1e-9))
    return out + hiss / hr * float(voice.get('pass_hiss', 0.15))


# =============================================================================================
# the tools after the voice, and the finish
# =============================================================================================
def tone_tools(y: np.ndarray, fs: int, voice: dict, trng) -> np.ndarray:
    """The filter (its cutoff can follow an LFO), tremolo and the loudness LFOs."""
    n = len(y)
    flt = voice.get('filter')
    if flt:
        cut = float(flt.get('cutoff', 1500.0)) * np.ones(n)
        lf = lfos(voice, 'filter', n, fs, trng)
        if lf is not None:
            cut = cut * 2.0 ** lf                          # depth in octaves
        y = svf(y, fs, cut, float(flt.get('resonance', 1.0)), flt.get('mode', 'lowpass'))
    trem = voice.get('tremolo')
    if trem:
        depth, rate = float(trem.get('depth', 0.5)), float(trem.get('rate', 6.0))
        y = y * (1.0 - depth * (0.5 + 0.5 * np.sin(2 * np.pi * rate * np.arange(n) / fs)))
    lv = lfos(voice, 'volume', n, fs, trng)
    if lv is not None:
        y = y * np.clip(1.0 + lv, 0.0, 2.0)
    return y


def robot_extras(y: np.ndarray, fs: int, voice: dict) -> np.ndarray:
    """Ring modulation (the metal voice) and a short echo with feedback (a tin can)."""
    if voice.get('ring'):
        t = np.arange(len(y)) / fs
        d = voice.get('ring_depth', 0.6)
        y = y * ((1 - d) + d * np.sin(2 * np.pi * voice['ring'] * t))
    if voice.get('comb'):
        delay = max(1, int(voice['comb'] * fs))
        fb = voice.get('comb_fb', 0.55)
        out = y.tolist()
        for i in range(delay, len(out)):
            out[i] += fb * out[i - delay]
        y = np.array(out)
    return y


def effects(y: np.ndarray, fs: int, voice: dict, trng) -> np.ndarray:
    """Chorus, flanger, echo and glitch. All keep the length and the timing of the line."""
    n = len(y)
    t = np.arange(n) / float(fs)
    ch = voice.get('chorus')
    if ch:                                             # three copies, each a little late and wavering
        wet = np.zeros(n)
        for j, (d, r) in enumerate(((0.013, 0.31), (0.019, 0.47), (0.025, 0.23))):
            dl = (d + float(ch.get('depth', 0.003)) * np.sin(2 * np.pi * r * t + j)) * fs
            wet += delayed(y, dl)
        mix = float(ch.get('mix', 0.5))
        y = (1 - mix) * y + mix * wet / 3.0 * 1.6
    fl = voice.get('flanger')
    if fl:                                             # a very short echo that sweeps: the jet plane
        rate, fb, mix = float(fl.get('rate', 0.3)), float(fl.get('feedback', 0.6)), float(fl.get('mix', 0.6))
        dl = ((0.0005 + 0.0035 * (0.5 + 0.5 * np.sin(2 * np.pi * rate * t))) * fs).tolist()
        xs = y.tolist()
        buf = [0.0] * n
        for i in range(n):
            d = dl[i]
            j = i - d
            j0 = int(math.floor(j))
            fr = j - j0
            back = 0.0
            if j0 >= 0:
                back = buf[j0] * (1 - fr) + (buf[j0 + 1] * fr if j0 + 1 < i else 0.0)
            buf[i] = xs[i] + fb * back
        y = (1 - mix) * y + mix * np.array(buf) * (1 - fb)
    ec = voice.get('echo')
    if ec:                                             # an echo with repeats (a hall, a stadium speaker)
        D = max(1, int(float(ec.get('delay', 0.18)) * fs))
        fb, mix = float(ec.get('feedback', 0.35)), float(ec.get('mix', 0.35))
        wet = np.zeros(n)
        if D < n:                                      # (a line shorter than the delay has no echo in it)
            wet[D:] = y[:n - D]
        for a in range(D, n, D):                       # feedback, one delay length at a time
            b = min(n, a + D)
            wet[a:b] += fb * wet[a - D:b - D]
        y = y + mix * wet
    gl = voice.get('glitch')
    if gl:                                             # now and then a short piece stutters (over what follows)
        y = y.copy()
        amount = float(gl.get('amount', 0.5))
        i = int(trng.uniform(0.25, 0.6) * fs)
        env = box(np.abs(y), int(0.02 * fs))
        live = env > 0.15 * float(np.max(env)) if n else env > 0
        while i < n:
            if live[i] and trng.uniform() < amount:
                L = int(trng.uniform(0.03, 0.07) * fs)
                reps = int(trng.integers(2, 5))
                piece = y[i:i + L].copy()
                if len(piece) == L:
                    fade = np.minimum(1.0, np.minimum(np.arange(L), np.arange(L)[::-1]) / (0.003 * fs))
                    for r in range(1, reps):
                        a = i + r * L
                        if a + L > n:
                            break
                        y[a:a + L] = piece * fade + y[a:a + L] * (1.0 - fade)
                i += L * reps
            i += int(trng.uniform(0.35, 0.9) * fs)
    return y


def _fixed(voice: dict, key: str, measure) -> float:
    """A scale of the render (its loudness): ``measure()`` as a rule; with fixed levels (render_settings'
    ``levels`` filled in) the one given there, and with empty ones it is measured and noted there."""
    lv = voice.get('_levels')
    if lv is not None and key in lv:
        return lv[key]
    v = measure()
    if lv is not None:
        lv[key] = v
    return v


def _level(y: np.ndarray, db: float, voice: dict, key: str) -> np.ndarray:
    """:func:`level`, or the gain the voice's fixed levels give (:func:`_fixed`)."""
    def gain() -> float:
        live = np.abs(y) > 1e-4 * (np.max(np.abs(y)) if len(y) else 1)
        rms = math.sqrt(float(np.mean(y[live] ** 2))) if live.any() else 1.0
        return 10 ** (db / 20.0) / max(rms, 1e-9)
    return y * _fixed(voice, key, gain)


def finish(y: np.ndarray, fs: int, voice: dict, target_db: float = -18.0) -> np.ndarray:
    """No offset, the bits, and the level (-18 dB RMS, the peaks bent below full scale): int16."""
    y = dc_block(np.asarray(y, float), fs)
    bits = voice.get('bits', 16)
    if bits < 16:                                      # few bits: quantise a hot signal (so the steps show), then
        y = soft_limit(_level(y, -8.0, voice, 'bits'))  # bring it back to the loudness of the others
        q = 2 ** (bits - 1) - 1
        y = np.round(y * q) / q
    y = soft_limit(_level(y, target_db, voice, 'level'))
    return np.clip(np.round(y * 32767), -32768, 32767).astype(np.int16)


def render_settings(line: PhoneLine, settings: dict, seed: int = 7, levels: Optional[dict] = None
                    ) -> Tuple[np.ndarray, int]:
    """16-bit PCM and its rate: ``line`` spoken with the engine settings ``settings`` (see
    :func:`voiceforge.wavesynth.voice.to_engine`). The same line, settings and seed always give the same sound.

    A render sets its own loudness (-18 dB RMS over what sounds). ``levels`` fixes it instead: an empty dict is
    filled with the scales this render used, and a filled one makes another render use the same ones, so the
    phrases of a song all come out at one loudness (:mod:`voiceforge.sing`)."""
    rng = np.random.default_rng(seed)
    trng = np.random.default_rng(seed + 1000)          # the tools draw from their own generator
    voice = dict(settings, _trng=trng)
    if levels is not None:
        voice['_levels'] = levels
    fs = int(voice.get('rate', 22050))
    sc = score(line, fs, voice.get('speed', 1.0))
    if voice.get('mode', 'filters') == 'oscillators':
        y = formant_oscillators(sc, voice, rng)
    elif voice.get('mode') == 'vocoder':
        y = vocoder(sc, voice, rng)
    else:
        y = formant_filters(sc, voice, rng)
    y = tone_tools(y, fs, voice, trng)
    y = robot_extras(y, fs, voice)
    y = effects(y, fs, voice, trng)
    return finish(y, fs, voice), fs
