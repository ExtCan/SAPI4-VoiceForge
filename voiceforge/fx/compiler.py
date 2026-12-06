"""Effect chain -> processing stages (numpy reference of ``fx_chain.c: fx_compile``; section 10).

Each user effect expands into stages; consecutive PSOLA stages are merged into one (one pitch
tracker, one resynthesis, one latency) unless both carry harmony voices or both carry rasp
pulse modifiers. A PSOLA stage that would change nothing (no modifier, no formant shift, one
voice, no rasp) is dropped. ``eff`` (the effect's index in the chain as given, disabled entries
included) keys every random stream and trigger schedule, so stages of one effect share them.

Expansions (constants are part of the effect definitions and mirrored in C):

=============  ==================================================================================
effect         stages
=============  ==================================================================================
pitch_shift    psola [shift], phi = 2^(formant/12)
vibrato        psola [vibrato]
autotune       psola [autotune]
monotone       psola [monotone]
sing           psola [sing]
boing          psola [boing]
deranged       psola [deranged] (style 'classic'; the other styles: emotion)
harmony        psola voices (main + 1..2 intervals, +/- detune)
hysterical     psola [laugh pitch] -> ampmod 'hyst' -> noise 'hyst' (breath on each "ha") (style 'classic')
crying         psola [sob pitch + shake] -> ampmod 'cry' -> noise 'cry' (gasps + breathiness) (style 'classic')
laughter       emotion (every style)
hysterical,    emotion: the round-4 styles (voiceforge.fx.emotion) - a whole-utterance stage that changes
crying,        the length (n samples in, m out, plus a position map); fx.apply runs the chain in
deranged       segments around it (see fx.apply_ex)
rasp           psola rasp (jitter, shimmer, creak) -> noise (aspiration following the voice)
shout          psola [lift] -> biquad (HP 120, +F1 700, presence 2.5 k, shelf 5 k) -> dynamics -> drive
tremolo        ampmod 'tremolo'
chorus         moddelay (voices taps)
bitcrush       shape 'crush'
ring_mod       shape 'ring'
whisperize     whisper (STFT)
echo           echo
reverb         reverb
eq             biquad (shelves, peak, cuts)
telephone      biquad (2x HP, 2x LP, peak 1.5 k) -> drive -> noise (line hiss)
radio          biquad (2x HP, 2x LP, peak 1 k) -> dynamics -> drive -> noise (hiss + crackle)
underwater     moddelay (warble) -> biquad (2x LP, low shelf) -> ampmod 'gurgle' -> bubbles
=============  ==================================================================================
"""
from __future__ import annotations

import math
from typing import Any, Optional, Sequence

from . import pitch as P
from . import rng
from .events import Event
from .music import notes_of, scale_mask
from .spec import NOTE_NAMES, SCALES, effect_name, validate_effect
from .emotion import EmotionStage, is_utterance_style
from .stages import (BQ_BP, BQ_HP, BQ_HSHELF, BQ_LP, BQ_LSHELF, BQ_PEAK, AmpModStage, BiquadStage, BubbleStage,
                     DynamicsStage, EchoStage, ModDelayStage, NoiseStage, PsolaStage, ReverbStage, ShapeStage, Stage,
                     WhisperStage, biquad)


class _PsolaBuild:
    """A PSOLA stage being assembled (merging happens before it becomes a PsolaStage)."""

    def __init__(self) -> None:
        self.mods: list[Any] = []
        self.labels: list[str] = []
        self.voices: list[tuple[float, float]] = [(0.0, 1.0)]
        self.harmony = False
        self.phi = 1.0
        self.rasp: Optional[P.GrainMods] = None

    def empty(self) -> bool:
        return not self.mods and self.phi == 1.0 and not self.harmony and self.rasp is None

    def can_merge(self, other: '_PsolaBuild') -> bool:
        return not (self.harmony and other.harmony) and not (self.rasp is not None and other.rasp is not None)

    def merge(self, other: '_PsolaBuild') -> None:
        self.mods += other.mods
        self.labels += other.labels
        if other.harmony:
            self.voices, self.harmony = other.voices, True
        self.phi *= other.phi
        if other.rasp is not None:
            self.rasp = other.rasp


def _bq(sr: int, *specs: tuple[int, float, float, float]) -> list[tuple[float, ...]]:
    return [biquad(k, f, q, g, sr) for k, f, q, g in specs]


def _expand(e: dict, eff: int, sr: int, seed: int, events: Sequence[Event]) -> list[Any]:
    """Stages (or _PsolaBuild placeholders) for one validated effect entry."""
    name = e['effect']
    out: list[Any] = []

    def psola(label: str, mod_factory: Any = None) -> _PsolaBuild:
        b = _PsolaBuild()
        if mod_factory is not None:
            b.mods.append(mod_factory)
        b.labels.append(label)
        return b

    if name == 'pitch_shift':
        cents = 100.0 * e['semitones'] + e['cents']
        b = psola('shift')
        if cents != 0.0:
            b.mods.append(lambda c=cents: P.ShiftMod(c))
        b.phi = 2.0 ** (e['formant'] / 12.0)
        out.append(b)
    elif name == 'vibrato':
        b = psola('vibrato')
        if e['depth'] != 0.0:
            b.mods.append(lambda d=e['depth'], r=e['rate']: P.VibratoMod(d, r, sr))
        out.append(b)
    elif name == 'autotune':
        mask = scale_mask(NOTE_NAMES.index(e['key']), e['scale'])
        out.append(psola('autotune', lambda: P.AutotuneMod(mask, e['speed'], e['amount'], sr)))
    elif name == 'monotone':
        out.append(psola('monotone', lambda: P.MonotoneMod(e['note'], bool(e['fit_octave']), e['amount'], sr)))
    elif name == 'sing':
        notes, bpm = notes_of(e)
        out.append(psola('sing', lambda: P.SingMod(notes, bpm, e['unit'], e['transpose'], bool(e['fit_octave']),
                                                   e['glide'], e['amount'], e['vib_depth'], e['vib_rate'],
                                                   e['tempo'], bool(e['loop']), events, sr, seed, eff)))
    elif name == 'boing':
        out.append(psola('boing', lambda: P.BoingMod(e['depth'], e['freq'], e['decay'], e['interval'], events, sr,
                                                     seed, eff)))
    elif name in ('laughter', 'hysterical', 'crying', 'deranged') and is_utterance_style(name, e['style']):
        out.append(EmotionStage(eff, name, e['style'], e['intensity']))
    elif name == 'deranged':
        out.append(psola('deranged', lambda: P.DerangedMod(e['range'], e['glide'], e['wobble'], e['interval'],
                                                           events, sr, seed, eff)))
    elif name == 'harmony':
        b = psola('harmony')
        lv, dt = e['level'] / 100.0, e['detune']
        b.voices = [(0.0, 1.0), (100.0 * e['interval2'] + dt, lv)]
        if int(e['voices']) >= 2:
            b.voices.append((100.0 * e['interval3'] - dt, lv))
        b.harmony = True
        out.append(b)
    elif name == 'hysterical':
        i = e['intensity'] / 100.0
        out.append(psola('laugh', lambda: P.HystericalMod(e['intensity'], e['laugh_rate'], events, sr, seed, eff)))
        out.append(AmpModStage('hyst', intensity=i, rate=e['laugh_rate'], eff=eff))
        out.append(NoiseStage(eff, _bq(sr, (BQ_HP, 700.0, 0.707, 0.0), (BQ_BP, 2000.0, 0.8, 0.0)),
                              b=0.04 * i, c=1.2 * i, sched='hyst', sched_p={'intensity': i, 'rate': e['laugh_rate']}, sr=sr))
    elif name == 'crying':
        i = e['intensity'] / 100.0
        out.append(psola('sob', lambda: P.CryingMod(e['intensity'], e['sob_rate'], events, sr, seed, eff)))
        out.append(AmpModStage('cry', intensity=i, sob_rate=e['sob_rate'], eff=eff))
        out.append(NoiseStage(eff, _bq(sr, (BQ_HP, 300.0, 0.707, 0.0), (BQ_BP, 1200.0, 0.7, 0.0)),
                              a=0.2 * i, b=0.08 * i, sched='cry', sched_p={'intensity': i, 'sob_rate': e['sob_rate']}, sr=sr))
    elif name == 'rasp':
        b = psola('rasp')
        b.rasp = P.GrainMods(e['jitter'] / 100.0, e['shimmer'], e['creak'] / 100.0, eff)
        out.append(b)
        if e['noise'] > 0.0:
            out.append(NoiseStage(eff, _bq(sr, (BQ_HP, 1500.0, 0.707, 0.0), (BQ_LP, 6000.0, 0.707, 0.0)),
                                  a=1.2 * e['noise'] / 100.0, sr=sr))
    elif name == 'shout':
        br = e['brightness'] / 100.0
        b = psola('lift')
        if e['lift'] != 0.0:
            b.mods.append(lambda c=100.0 * e['lift']: P.ShiftMod(c))
        out.append(b)
        out.append(BiquadStage(_bq(sr, (BQ_HP, 120.0, 0.707, 0.0), (BQ_PEAK, 700.0, 1.0, 3.0 * br),
                                   (BQ_PEAK, 2500.0, 1.2, 7.0 * br), (BQ_HSHELF, 5000.0, 0.707, 4.0 * br))))
        R = e['compression']
        out.append(DynamicsStage(-28.0, R, 3.0, 80.0, 0.5 * 28.0 * (1.0 - 1.0 / R), sr))
        if e['drive'] > 0.0:
            out.append(ShapeStage('drive', db=e['drive']))
    elif name == 'tremolo':
        out.append(AmpModStage('tremolo', depth=e['depth'] / 100.0, rate=e['rate']))
    elif name == 'chorus':
        V = int(e['voices'])
        m = e['mix'] / 100.0
        taps = []
        for v in range(V):
            rate_v = e['rate'] * (1.0 + 0.13 * (v - (V - 1) / 2.0))
            ph = 2.0 * math.pi * v / V
            taps.append((e['delay'] + 0.5 * e['depth'], math.sqrt(m / V), [(0.5 * e['depth'], rate_v, ph)]))
        out.append(ModDelayStage(taps, math.sqrt(1.0 - m)))
    elif name == 'bitcrush':
        out.append(ShapeStage('crush', bits=e['bits'], rate=e['rate'], mix=e['mix'] / 100.0))
    elif name == 'ring_mod':
        out.append(ShapeStage('ring', freq=e['freq'], mix=e['mix'] / 100.0,
                              shape=float(['sine', 'square', 'triangle'].index(e['shape']))))
    elif name == 'whisperize':
        out.append(WhisperStage(eff, e['amount'] / 100.0, e['lowcut'], e['smooth'], sr))
    elif name == 'echo':
        out.append(EchoStage(e['delay'], e['feedback'] / 100.0, 0.5 * e['damping'] / 100.0, e['mix'] / 100.0))
    elif name == 'reverb':
        out.append(ReverbStage(e['room'] / 100.0, e['damping'] / 100.0, e['mix'] / 100.0, e['predelay']))
    elif name == 'eq':
        specs = []
        if e['low_gain'] != 0.0:
            specs.append((BQ_LSHELF, 200.0, 0.707, e['low_gain']))
        if e['mid_gain'] != 0.0:
            specs.append((BQ_PEAK, e['mid_freq'], e['mid_q'], e['mid_gain']))
        if e['high_gain'] != 0.0:
            specs.append((BQ_HSHELF, 4000.0, 0.707, e['high_gain']))
        if e['lowcut'] > 0.0:
            specs.append((BQ_HP, e['lowcut'], 0.707, 0.0))
        if e['highcut'] > 0.0:
            specs.append((BQ_LP, e['highcut'], 0.707, 0.0))
        if specs:
            out.append(BiquadStage(_bq(sr, *specs)))
    elif name == 'telephone':
        lo, hi = e['low'], e['high']
        out.append(BiquadStage(_bq(sr, (BQ_HP, lo, 0.707, 0.0), (BQ_HP, lo, 0.707, 0.0), (BQ_LP, hi, 0.707, 0.0),
                                   (BQ_LP, hi, 0.707, 0.0), (BQ_PEAK, 1500.0, 1.0, 3.0))))
        if e['drive'] > 0.0:
            out.append(ShapeStage('drive', db=e['drive']))
        if e['noise'] > 0.0:
            out.append(NoiseStage(eff, _bq(sr, (BQ_HP, lo, 0.707, 0.0), (BQ_LP, hi, 0.707, 0.0)),
                                  d=0.02 * e['noise'] / 100.0, sr=sr))
    elif name == 'radio':
        lo, hi = e['low'], e['high']
        out.append(BiquadStage(_bq(sr, (BQ_HP, lo, 0.707, 0.0), (BQ_HP, lo, 0.707, 0.0), (BQ_LP, hi, 0.707, 0.0),
                                   (BQ_LP, hi, 0.707, 0.0), (BQ_PEAK, 1000.0, 0.8, 2.0))))
        R = e['compress']
        out.append(DynamicsStage(-30.0, R, 1.0, 50.0, 0.5 * 30.0 * (1.0 - 1.0 / R), sr))
        if e['drive'] > 0.0:
            out.append(ShapeStage('drive', db=e['drive']))
        st = e['static'] / 100.0
        if st > 0.0:
            out.append(NoiseStage(eff, _bq(sr, (BQ_HP, lo, 0.707, 0.0), (BQ_LP, hi, 0.707, 0.0)), d=0.03 * st,
                                  crackle_p=18.0 * st / sr, crackle_amp=0.25 * st, sr=sr))
    elif name == 'underwater':
        D, W, G, Bb = (e[k] / 100.0 for k in ('depth', 'warble', 'gurgle', 'bubbles'))
        if W > 0.0:
            out.append(ModDelayStage([(3.0, 1.0, [(0.9 * W, 0.7, 0.0), (0.6 * W, 1.9, 1.0)])], 0.0))
        fc = 1800.0 * (1.0 - D) + 350.0
        out.append(BiquadStage(_bq(sr, (BQ_LP, fc, 0.9, 0.0), (BQ_LP, fc, 0.6, 0.0), (BQ_LSHELF, 250.0, 0.707, 4.0 * D))))
        if G > 0.0:
            out.append(AmpModStage('gurgle', amount=0.6 * G))
        if Bb > 0.0:
            out.append(BubbleStage(eff, Bb))
    else:                                    # pragma: no cover - spec and compiler out of sync
        raise ValueError('effect %r has no compiler rule' % name)
    return out


def compile_chain(chain: Sequence[dict], sr: int, seed: int = 1, events: Sequence[Event] = (),
                  extreme: bool = True, eff_base: int = 0) -> list[Stage]:
    """Validated chain -> stage list (see the module docstring). ``eff_base``: the chain index of
    the first entry (a part of a longer chain keeps the random streams of its entries)."""
    if sr < 4000:
        raise ValueError('sample rate %d is too low (4000 Hz minimum)' % sr)
    items: list[Any] = []
    for eff, raw in enumerate(chain or [], start=eff_base):
        e = validate_effect(raw, extreme=extreme)
        if e.get('enabled') is False:
            continue
        items += _expand(e, eff, sr, seed, events)
    merged: list[Any] = []
    for it in items:
        if isinstance(it, _PsolaBuild) and merged and isinstance(merged[-1], _PsolaBuild) and merged[-1].can_merge(it):
            merged[-1].merge(it)
        else:
            merged.append(it)
    stages: list[Stage] = []
    for it in merged:
        if isinstance(it, _PsolaBuild):
            if it.empty():
                continue
            cfg = P.PsolaConfig(mods=list(it.mods), voices=list(it.voices), phi=it.phi, rasp=it.rasp)
            stages.append(PsolaStage(cfg, sr, it.labels))
        else:
            stages.append(it)
    return stages


def chain_latency(chain: Sequence[dict], sr: int) -> int:
    """Total look-ahead (samples) the streaming C chain reports for ``chain`` at ``sr``."""
    return sum(s.latency for s in compile_chain(chain, sr))
