"""One-call voice design for L&H TTS3000 voice DLLs: :class:`LHDesign` + :func:`apply_design`.

The design always targets **speaker preset 1**, the preset SAPI 4 and MS Agent use, so the saved DLL sounds like
the design with every program, at the engine's default pitch and speed.  Fields (all optional, defaults = no
change):

=====================  ==============================================================================  =========
field                  effect (how)                                                                    range
=====================  ==============================================================================  =========
``speaker``            start from built-in preset 1..9 (its rate / pitch offsets and, in the English   1..9
                       build, its voice-quality floats are copied into preset 1)
``pitch_semitones``    preset-1 pitch offset (+4 table units per semitone); beyond the safe offset     -24..24
                       range the rest goes into the shared pitch table
``speed``              preset-1 rate offset: durations x (8 - rate) / 8 (coarse: 1/8 steps)            0.5..1.6
``intonation``         pitch-movement scale around the preset's mid pitch (pitch-table remap): 0 =     0..2
                       monotone (robot), 1 = natural, 2 = exaggerated
``formant_shift``      vocal-tract length (segment LPC warp, :func:`transform.formant_shift`);          0.7..1.45
                       >1 = smaller head / younger, <1 = bigger / deeper
``breathiness``        aspiration in every voiced frame (:func:`transform.breathiness`)                -1..1
``gain_db``            excitation level of every frame (:func:`transform.gain`)                        -24..12
``volume``             multiply the vfSetVol gain table (louder / quieter without clipping steps)      0.25..4
``voice_quality``      English only: preset-1 voice-source floats (``tilt``, ``p4_scale``,             see
                       ``return_decay``, ``shimmer``, ``oq_jitter``, ``oq_long_period``,               transform
                       ``oq_short_period``)
=====================  ==============================================================================  =========

:func:`apply_design` returns a NEW :class:`VoiceFont` plus a report of what was achieved (the speed is
quantised to the rate steps, the pitch to quarter semitones); save it with ``vf.save(path, repack='auto')``.
"""
from __future__ import annotations

import logging
import math
from dataclasses import asdict, dataclass, field, fields

from ..errors import ValidationError
from . import transform as T
from .voicefont import SPEAKER_PITCH_RANGE, VoiceFont

log = logging.getLogger('voiceforge.lh.design')

#: validated range of every numeric :class:`LHDesign` field
RANGES = {
    'speaker': (1, 9), 'pitch_semitones': (-24.0, 24.0), 'speed': (0.5, 1.6), 'intonation': (0.0, 2.0),
    'formant_shift': (0.7, 1.45), 'breathiness': (-1.0, 1.0), 'gain_db': T.GAIN_DB_RANGE, 'volume': (0.25, 4.0),
}
#: ranges of the editable voice-quality floats (English build)
VQ_RANGES = {
    'tilt': (0.0, 0.97), 'p4_scale': (0.0, 6.0), 'return_decay': (0.0, 0.95), 'shimmer': (0.0, 0.6),
    'oq_jitter': (0.0, 0.3), 'oq_long_period': (0.05, 0.99), 'oq_short_period': (0.05, 0.99),
}
#: rate offsets the voices accept (durations x (13 - tuneA - rate) / 8)
RATE_RANGE = (-8, 3)
#: PT index of the median utterance pitch for a preset pitch offset of 0 (measured: renders of English, male and
#: female, have their median F0 about 9 indices above VoiceFont.default_f0's index 137)
_MID_INDEX = 146


@dataclass
class LHDesign:
    """A voice design for an L&H TTS3000 voice DLL (see the module doc for every field)."""
    speaker: int = 1
    pitch_semitones: float = 0.0
    speed: float = 1.0
    intonation: float = 1.0
    formant_shift: float = 1.0
    breathiness: float = 0.0
    gain_db: float = 0.0
    volume: float = 1.0
    voice_quality: dict = field(default_factory=dict)

    def problems(self) -> list[str]:
        p = []
        for k, (lo, hi) in RANGES.items():
            v = getattr(self, k)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                p.append('%s must be a number' % k)
            elif not lo <= v <= hi:
                p.append('%s %g outside %g..%g' % (k, v, lo, hi))
        if not isinstance(self.speaker, int) or isinstance(self.speaker, bool):
            p.append('speaker must be an integer 1..9')
        if not isinstance(self.voice_quality, dict):
            p.append('voice_quality must be a dict')
        else:
            for k, v in self.voice_quality.items():
                if k not in VQ_RANGES:
                    p.append('unknown voice_quality field %r (valid: %s)' % (k, ', '.join(VQ_RANGES)))
                elif not isinstance(v, (int, float)) or not VQ_RANGES[k][0] <= v <= VQ_RANGES[k][1]:
                    p.append('voice_quality %s %r outside %g..%g' % ((k, v) + VQ_RANGES[k]))
        return p

    def is_neutral(self) -> bool:
        return self == LHDesign()

    def touches_segments(self) -> bool:
        """True when the design edits the segment database (slow: re-quantisation + re-pack)."""
        return self.formant_shift != 1.0 or self.breathiness != 0.0 or self.gain_db != 0.0

    def segment_part(self) -> dict:
        return {'formant_shift': self.formant_shift, 'breathiness': self.breathiness, 'gain_db': self.gain_db}


def design_from_dict(d: dict) -> LHDesign:
    """An :class:`LHDesign` from a dict (unknown keys raise :class:`ValidationError`)."""
    if not isinstance(d, dict):
        raise ValidationError('an L&H design must be a dict')
    names = {f.name for f in fields(LHDesign)}
    bad = sorted(set(d) - names)
    if bad:
        raise ValidationError('unknown L&H design fields: %s (valid: %s)' % (', '.join(bad), ', '.join(sorted(names))))
    kw = dict(d)
    if 'voice_quality' in kw:
        kw['voice_quality'] = dict(kw['voice_quality'] or {})
    if 'speaker' in kw and isinstance(kw['speaker'], float) and kw['speaker'].is_integer():
        kw['speaker'] = int(kw['speaker'])
    des = LHDesign(**kw)
    prob = des.problems()
    if prob:
        raise ValidationError('invalid L&H design: ' + '; '.join(prob), prob)
    return des


def design_to_dict(des: LHDesign, sparse: bool = True) -> dict:
    """The design as a dict; ``sparse`` drops the fields that equal their defaults."""
    d = asdict(des)
    if sparse:
        ref = asdict(LHDesign())
        d = {k: v for k, v in d.items() if v != ref[k]}
    return d


def rate_for_speed(base_rate: int, speed: float) -> int:
    """The preset rate offset that makes durations 1/``speed`` of those at ``base_rate`` (nearest step)."""
    r = 8.0 - (8.0 - base_rate) / float(speed)
    return int(max(RATE_RANGE[0], min(RATE_RANGE[1], round(r))))


def speed_of_rate(base_rate: int, rate: int) -> float:
    """The speed factor a rate offset gives relative to ``base_rate``."""
    return (8.0 - base_rate) / (8.0 - rate)


def apply_design(vf: VoiceFont, design: LHDesign | dict, *, copy: bool = True) -> tuple[VoiceFont, dict]:
    """Apply ``design`` to (a copy of) ``vf``.  Returns ``(voice_font, report)``; the report holds the achieved
    ``pitch_semitones`` / ``speed`` and any ``warnings``.  Raises :class:`ValidationError` for an invalid design
    or a voice-quality edit on a voice without a voice-quality table."""
    des = design_from_dict(design) if isinstance(design, dict) else design
    prob = des.problems()
    if prob:
        raise ValidationError('invalid L&H design: ' + '; '.join(prob), prob)
    out = vf.copy() if copy else vf
    rep: dict = {'warnings': []}
    n = len(out.speakers)
    if not 1 <= des.speaker <= n:
        raise ValidationError('speaker preset %d outside 1..%d' % (des.speaker, n))
    base = dict(out.speakers[des.speaker - 1])
    # 1. preset copy (rate/pitch and, English build, the voice-quality floats)
    if des.speaker != 1:
        out.speakers[0] = dict(base)
        if out.voice_quality is not None:
            out.voice_quality[0] = dict(out.voice_quality[des.speaker - 1])
    # 2. voice quality
    if des.voice_quality:
        if out.voice_quality is None:
            raise ValidationError('%s has no voice-quality table (only the English voices have one); drop '
                                  'voice_quality from the design' % (vf.path or 'this voice'))
        T.set_voice_quality(out, 1, **{k: float(v) for k, v in des.voice_quality.items()})
    # 3. pitch: preset offset, remainder into the pitch table
    base_pitch = int(base['pitch'])
    want = base_pitch + 4.0 * des.pitch_semitones
    lo, hi = SPEAKER_PITCH_RANGE
    lo, hi = min(lo, base_pitch), max(hi, base_pitch)
    target = int(round(min(hi, max(lo, want))))
    rest = (want - target) / 4.0                                 # semitones that did not fit
    T.set_speaker(out, 1, pitch=target)
    if abs(rest) >= 0.125:
        T.scale_pitch_table(out, 2.0 ** (rest / 12.0))
        rep['warnings'].append('pitch beyond the preset range: %+.2f semitones applied through the pitch table' % rest)
    rep['pitch_semitones'] = (target - base_pitch) / 4.0 + (rest if abs(rest) >= 0.125 else 0.0)
    # 4. speed (rate offset)
    rate = rate_for_speed(int(base['rate']), des.speed)
    T.set_speaker(out, 1, rate=rate)
    rep['speed'] = round(speed_of_rate(int(base['rate']), rate), 4)
    if abs(rep['speed'] - des.speed) > 0.03:
        rep['warnings'].append('speed %.2f rounded to %.3f (the voice changes speed in 1/8 steps)' % (des.speed, rep['speed']))
    # 5. intonation: remap the pitch table around the preset's mid pitch
    if des.intonation != 1.0:
        _scale_intonation(out, des.intonation, _MID_INDEX + target)
    # 6. volume table
    if des.volume != 1.0:
        T.scale_volume_table(out, des.volume)
    # 7. segment edits (slow)
    if des.formant_shift != 1.0:
        T.formant_shift(out, des.formant_shift)
    if des.breathiness != 0.0:
        T.breathiness(out, des.breathiness)
    if des.gain_db != 0.0:
        T.gain(out, des.gain_db)
    prob = out.validate()
    if prob:
        raise ValidationError('the design does not give a valid voice: ' + '; '.join(prob[:5]), prob)
    return out, rep


def _scale_intonation(vf: VoiceFont, s: float, center: int) -> None:
    """Pitch-table remap PT'[i] = PT[c + (i - c) * s] for the used indices (>= 50): pitch movements around
    index ``c`` are scaled by ``s`` (in log-frequency, since PT is exponential in the index)."""
    pt = list(vf.pitch_table)
    n = len(pt)
    c = max(50, min(n - 1, int(center)))
    new = list(pt)
    for i in range(50, n):
        x = c + (i - c) * s
        x = max(50.0, min(n - 1.0, x))
        j = int(math.floor(x))
        fr = x - j
        if j + 1 < n and fr > 0:
            # interpolate in log-period (the table is exponential in the index)
            v = math.exp(math.log(pt[j]) * (1 - fr) + math.log(pt[j + 1]) * fr) if pt[j] > 0 and pt[j + 1] > 0 else pt[j]
        else:
            v = pt[j]
        new[i] = int(max(1, min(400, round(v))))
    vf.pitch_table = new
