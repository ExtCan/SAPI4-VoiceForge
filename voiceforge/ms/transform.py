"""Parameter-domain voice design for Microsoft SAPI 4 voices: :class:`VoiceDesign` + :func:`apply_design`.

A design never resynthesises audio. It edits the numbers the original engine (msttssyn.dll
4.0.4.2512) reads, so the result is a new ``.vce`` (+ ``.cfg``) that the engine plays with its own,
bit-exact back end (notes/ms-dsp.md). Where an edit is *mathematically exact*, i.e. it equals the
intended per-frame transform of every frame of every unit, it is made on the shared codebooks;
otherwise on the per-frame data. Every parameter, its exactness and its measured effect in the
real engine are documented in ``docs/VOICE_DESIGN.md``.

=================  ==========================================================  ===================
parameter          mechanism (engine reference)                                exactness
=================  ==========================================================  ===================
formant_shift,     'envelope' (default): every frame's envelope warped,        approximate (refit +
formant_warp       order-20 LPC refit, LSF codebooks retrained, re-quantised   split VQ, ~1.7-2 dB)
                   'lsf': monotone warp of every LSF codebook value            exact in the LSF
                   (split VQ, ms-inventory 2.2; LSF->LPC sorts, 0x63678470)    domain (see below)
bandwidth_scale    gap contrast inside every LSF codebook entry, entry span    exact (defined per
                   kept (narrow LSF gaps = formant peaks)                       codebook entry)
(level)            per-frame gain keeps each frame's output power after any    exact (gains)
                   LSF edit (closed-form |A(e^jw)|^2, :func:`lsf_power_response`)
tilt_db_per_oct,   real per-bin gain on every set-A and set-B excitation entry  exact on the coded
excitation_eq      (set B is additive: S_f = S_{f-1} + B_f, 0x636887a7)         voiced spectra
breathiness        high-band excitation codes re-chosen per frame for energy   approximate (VQ)
                   and frame-to-frame decorrelation
roughness          per-frame gain modulation of voiced frames (shimmer, creak)  exact (gains)
pitch_scale,       VcHeader base_pitch_hz (whole F0 contour, ms-header 2.2),    exact
base_pitch_hz      also written to the .cfg VcHeader the variants inherit from
period_scale       stored voiced periods x s (frames duplicated with an added  exact excitation
                   all-zero set-B entry when s < 0.75)                          per period
speed_scale,       Senone dur_mean x s (dur = rate*dur_mean*d/1000, 0x636873e1) exact up to the
duration_scale_*   clamped to the 3x voiced / 2x unvoiced repetition limit      stretch limit
loudness_db        Senone e1 += dB*ln(10)/10 (amp = sqrt(exp(e1-e2)), 0x6368733d) exact (linear)
variants           CFG records: whisper / FIR / IIR / reverb 1..7 / monotone    exact (engine)
=================  ==========================================================  ===================

Why the envelope method is the default: an LSF value warp is exact as an LSF edit, but the
envelope it produces is not the warped envelope. The power of 1/A(z) follows the LSF density
(|A(0)|^2 = (prod_even 2(1 - cos 2 pi l_i))^2 alone changes by about s^-20), so warping the LSFs
by 0.8 / 1.2 / 1.4 moves 30-45 dB of relative power at high frequencies; measured in the engine,
an LSF shift of 1.3-1.4 turns Sam into a 9-10 kHz whistle while the envelope method lands
within 0.5 % of the requested warp (docs/VOICE_DESIGN.md).

Engine constraints kept (ARCHITECTURE 3.7): LSFs stay inside (0, 0.5) and increasing within
every codebook entry; voiced periods stay near the target F0 (the engine moves a period only
within x0.5..x2 of its stored length, 0x636710da); the unit count never changes; durations stay
within the repetition limits.
"""
from __future__ import annotations

import dataclasses
import logging
import math
import numbers
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union

import numpy as np

from .. import limits
from ..errors import ValidationError
from . import header as hdr
from .inventory import Codebook, Inventory, Unit, unit_lsf

log = logging.getLogger('voiceforge.ms.transform')

__all__ = [
    'VoiceDesign', 'apply_design', 'design_from_dict', 'design_to_dict', 'validate_design',
    'formant_warp_knots', 'warp_lsf_codebooks', 'warp_envelopes', 'lsf_power_response', 'lpc_from_power',
    'lpc_to_lsf_batch', 'average_excitation_power', 'scale_lsf_bandwidth', 'excitation_gain_curve',
    'apply_excitation_gains', 'add_breathiness', 'add_roughness', 'rescale_periods',
    'scale_durations', 'scale_loudness', 'phone_class', 'PHONE_CLASSES', 'design_fir', 'bandpass_fir',
    'resonator_iir', 'named_effect', 'NAMED_EFFECTS', 'variant_effects', 'RANGES', 'senone_units',
    'duration_key', 'DURATION_KEYS', 'AGE_RANGE', 'GAIN_DB_RANGE', 'check_filter', 'design_uses_extreme',
]

# --------------------------------------------------------------------------------------------
# design object
# --------------------------------------------------------------------------------------------
# (hard minimum, hard maximum, recommended minimum, recommended maximum) with extreme mode off; the extreme
# ranges and the unstable/crash tiers are in voiceforge.limits ('ms.<field>', ARCHITECTURE 16)
RANGES: Dict[str, Tuple[float, float, float, float]] = {
    'pitch_scale': (0.25, 4.0, 0.5, 2.5),
    'period_scale': (0.25, 4.0, 0.4, 2.5),
    'speed_scale': (0.33, 3.0, 0.6, 1.8),
    'formant_shift': (0.6, 1.6, 0.8, 1.3),
    'bandwidth_scale': (0.25, 4.0, 0.5, 2.0),
    'tilt_db_per_oct': (-12.0, 12.0, -6.0, 6.0),
    'breathiness': (0.0, 1.0, 0.0, 0.8),
    'roughness': (0.0, 1.0, 0.0, 0.7),
    'loudness_db': (-30.0, 20.0, -12.0, 6.0),
}
AGE_RANGE = (0, 200)               # TTSAGE (a WORD in the header; 1 baby .. 70 elderly in SAPI 4)
#: shortest stored voiced period (samples) for which msttssyn.dll's period mapping (0x6367131b)
#: indexes past its 512-entry raised-cosine fade table when the target period is as long
LONG_PERIOD = 1024
GAIN_DB_RANGE = (-60.0, 40.0)      # 'gain:DB' effect


@dataclass
class VoiceDesign:
    """What to change in a voice. Defaults change nothing (except the fresh GUID and name).

    Identity (None = keep): ``name`` (None -> '<base name> Design'), ``gender`` ('male' /
    'female' / 'neutral'), ``age`` (TTSAGE), ``speaker``, ``style``.

    Pitch and tempo: ``base_pitch_hz`` (absolute; None = keep) times ``pitch_scale``;
    ``period_scale`` rescales the stored voiced periods (None = automatic: 1/pitch ratio when the
    ratio leaves [0.75, 1.33], else 1); ``speed_scale`` multiplies every phone duration (2 = half
    as fast); ``duration_scale_by_class`` multiplies per class ('vowel', 'consonant', 'stop',
    'fricative', 'affricate', 'nasal', 'liquid', 'glide') or per phone name ('S', 'AA1').

    Timbre: ``formant_shift`` (vocal-tract scale, > 1 = smaller/younger), ``formant_warp``
    (piecewise-linear [(Hz_in, Hz_out), ...], applied after the shift), ``formant_method``
    ('envelope' = refit and retrain, the default; 'lsf' = exact LSF value warp), ``bandwidth_scale``
    (< 1 sharper formants, > 1 softer), ``tilt_db_per_oct`` (voiced excitation tilt around 1 kHz;
    > 0 brighter), ``excitation_eq`` ([(Hz, dB), ...] interpolated on a log-frequency axis),
    ``breathiness`` 0..1, ``roughness`` 0..1, ``loudness_db``; ``level_compensation`` keeps the
    output power of every frame under LSF edits (per-frame gains) and the voiced output energy
    under tilt/EQ (one common factor).

    Effects: ``variants`` adds CFG variants, each a dict ``{'name': '{name} on the Phone',
    'effects': ['telephone', 'reverb:3', {'kind': 'fir', 'coefs': [...]}, ...], 'hidden': False,
    'chr_tag': '', 'pitch_scale': 1.0, 'base_pitch_hz': None, 'base_speed_wpm': None,
    'embedded': False}`` (see :data:`NAMED_EFFECTS`); ``keep_variants`` keeps the base voice's
    variants (re-GUIDed, renamed, pitch overrides scaled). ``seed`` fixes the random parts.

    Extreme values (ARCHITECTURE 16, :mod:`voiceforge.limits`): ``extreme`` records that the design uses
    values past the normal ranges (:func:`design_to_dict` sets it when it does). Such a design is
    validated with the extreme ranges even while the extreme switch is off, so a saved extreme design
    can be applied again from the command line."""
    name: Optional[str] = None
    gender: Optional[str] = None
    age: Optional[int] = None
    speaker: Optional[str] = None
    style: Optional[str] = None
    base_pitch_hz: Optional[float] = None
    pitch_scale: float = 1.0
    period_scale: Optional[float] = None
    speed_scale: float = 1.0
    duration_scale_by_class: Dict[str, float] = field(default_factory=dict)
    formant_shift: float = 1.0
    formant_warp: List[Tuple[float, float]] = field(default_factory=list)
    formant_method: str = 'envelope'
    bandwidth_scale: float = 1.0
    tilt_db_per_oct: float = 0.0
    excitation_eq: List[Tuple[float, float]] = field(default_factory=list)
    breathiness: float = 0.0
    roughness: float = 0.0
    loudness_db: float = 0.0
    level_compensation: bool = True
    variants: List[dict] = field(default_factory=list)
    keep_variants: bool = True
    seed: int = 1
    extreme: bool = False


def design_to_dict(d: VoiceDesign) -> dict:
    """JSON-able dict of every field (tuples become lists). ``extreme`` is True when the design uses
    values past the normal ranges (:func:`design_uses_extreme`), so saved designs record it."""
    out = dataclasses.asdict(d)
    out['formant_warp'] = [list(p) for p in d.formant_warp]
    out['excitation_eq'] = [list(p) for p in d.excitation_eq]
    out['extreme'] = bool(d.extreme) or design_uses_extreme(d)
    return out


def _past(key: str, value: Any) -> bool:
    """True when ``value`` needs extreme mode (outside the normal range of limit ``key``)."""
    lim = limits.get(key)
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and         not lim.range.lo <= value <= lim.range.hi


def _design_values(d: VoiceDesign) -> Dict[str, Any]:
    """The numeric design values by their ``ms.*`` limit names (voiceforge.limits)."""
    vals: Dict[str, Any] = {k: getattr(d, k) for k in RANGES if getattr(d, k, None) is not None}
    if d.age is not None:
        vals['age'] = d.age
    return vals


def design_uses_extreme(d: VoiceDesign) -> bool:
    """True when ``d`` needs extreme mode: a value past its normal range (:func:`voiceforge.limits.uses_extreme`),
    including duration factors, EQ gains, the target pitch and the variants' effect gains."""
    try:
        if limits.uses_extreme('ms', _design_values(d)):
            return True
        if any(_past('ms.duration_scale', s) for s in (d.duration_scale_by_class or {}).values()):
            return True
        if any(_past('ms.excitation_eq_db', g) for _f, g in d.excitation_eq or ()):
            return True
        if d.base_pitch_hz is not None and _past('ms.base_pitch_hz', d.base_pitch_hz * d.pitch_scale):
            return True
        for v in d.variants or ():
            if isinstance(v, dict) and _variant_needs_extreme(v.get('effects') or []):
                return True
    except (TypeError, ValueError, AttributeError):
        return False
    return False


def _variant_needs_extreme(effects: Sequence[Union[str, dict]]) -> bool:
    """True when a variant's effects are refused with extreme mode off but accepted in extreme mode: a 'gain:DB'
    past +-40..60 dB, or an FIR / taps filter (raw, or the convolution of all FIR parts) whose peak gain is past
    the normal +60 dB (:func:`check_filter`)."""
    try:
        variant_effects(effects, extreme=False)
        return False
    except (ValidationError, ValueError, KeyError, TypeError):
        pass
    try:
        variant_effects(effects, extreme=True)
        return True
    except (ValidationError, ValueError, KeyError, TypeError):
        return False                      # invalid in every mode: not an extreme-mode question


def longest_period(voice) -> int:
    """The longest stored voiced period of ``voice``'s inventory, in samples (0 without voiced frames)."""
    best = 0
    for u in voice.inventory.units:
        if u is not None and len(u.period):
            best = max(best, int(np.max(u.period)))
    return best


def effective_period_scale(voice, design: 'VoiceDesign') -> float:
    """The period scale :func:`apply_design` uses for ``design`` on ``voice`` (``design.period_scale``, else
    automatic: 1/ratio of the new to the old base pitch outside 0.75..1.33)."""
    if design.period_scale is not None:
        return float(design.period_scale)
    old = float(voice.base_pitch_hz or 100)
    target = (design.base_pitch_hz if design.base_pitch_hz is not None else old) * design.pitch_scale
    return limits.ms_auto_period_scale(target / old)


def tier_context(voice, design: Optional['VoiceDesign'] = None) -> Dict[str, float]:
    """Context for :func:`voiceforge.limits.tier` / ``badge`` of the 'ms.*' sliders on ``voice``: its longest
    stored period and, with ``design``, the effective period scale. With it the UNSTABLE badge of the pitch and
    period-scale sliders (rule ``ms.long_periods``) says exactly what :func:`apply_design` reports for this voice;
    without it the rule assumes the worst stock voice (Sam)."""
    ctx: Dict[str, float] = {'longest_period': float(longest_period(voice))}
    if design is not None:
        ctx['period_scale'] = effective_period_scale(voice, design)
    return ctx


def _extreme_for(d: Optional[VoiceDesign], extreme: Optional[bool]) -> bool:
    """The mode a validator uses: ``extreme`` when given, else the switch, else the design's own record."""
    if extreme is not None:
        return bool(extreme)
    return limits.extreme() or bool(getattr(d, 'extreme', False))


def design_from_dict(d: dict) -> VoiceDesign:
    """Inverse of :func:`design_to_dict`; unknown keys raise ValidationError."""
    names = {f.name for f in dataclasses.fields(VoiceDesign)}
    bad = sorted(set(d) - names)
    if bad:
        raise ValidationError('unknown VoiceDesign field(s): %s' % ', '.join(bad), bad)
    kw = dict(d)
    for k in ('formant_warp', 'excitation_eq'):
        if k in kw and kw[k] is not None:
            kw[k] = [tuple(float(v) for v in p) for p in kw[k]]
    for k in ('variants',):
        if k in kw and kw[k] is not None:
            kw[k] = [dict(v) for v in kw[k]]
    if 'duration_scale_by_class' in kw and kw['duration_scale_by_class'] is not None:
        kw['duration_scale_by_class'] = {str(a): float(b) for a, b in kw['duration_scale_by_class'].items()}
    return VoiceDesign(**kw)


def validate_design(d: VoiceDesign, sample_rate: int = 22050, extreme: Optional[bool] = None) -> List[str]:
    """Range and consistency checks: 'error: ...' (refused by apply_design) and 'warning: ...'
    (outside the recommended range of docs/VOICE_DESIGN.md, an extreme value, or a value the engine
    renders unstably).

    ``extreme`` (None = the switch of :mod:`voiceforge.limits`, or the design's own ``extreme`` record)
    widens every range to the engine's hard limits (the 'ms.*' limits); values past the normal range
    then give a warning instead of an error."""
    ext = _extreme_for(d, extreme)
    M: List[str] = []
    for k, (lo, hi, rlo, rhi) in RANGES.items():
        v = getattr(d, k)
        if v is None:
            continue
        if not isinstance(v, (int, float)) or not math.isfinite(v):
            M.append('error: %s must be a finite number' % k)
            continue
        lim = limits.get('ms', k)
        blo, bhi = lim.bounds(ext)
        if not blo <= v <= bhi:
            hint = '' if ext or not lim.range.ext_lo <= v <= lim.range.ext_hi else \
                ' (extreme mode allows [%g, %g])' % (lim.range.ext_lo, lim.range.ext_hi)
            M.append('error: %s = %g is outside [%g, %g]%s' % (k, v, blo, bhi, hint))
            continue
        b = lim.band(v)
        if b is not None and k != 'pitch_scale':          # pitch: the specific LONG_PERIOD warning below
            M.append('warning: %s = %g is %s in the original engine: %s' % (
                k, v, 'known to crash' if b.tier == 'crash' else 'unstable', b.why))
        elif not lo <= v <= hi:
            M.append('warning: %s = %g is an extreme value (normal range [%g, %g])' % (k, v, lo, hi))
        elif not rlo <= v <= rhi:
            M.append('warning: %s = %g is outside the recommended range [%g, %g]' % (k, v, rlo, rhi))
    pitch_lo, pitch_hi = limits.bounds('ms.base_pitch_hz', ext)
    if d.base_pitch_hz is not None and not pitch_lo <= d.base_pitch_hz * d.pitch_scale <= pitch_hi:
        M.append('error: target base pitch %.1f Hz outside %g..%g'
                 % (d.base_pitch_hz * d.pitch_scale, pitch_lo, pitch_hi))
    elif isinstance(d.pitch_scale, (int, float)) and math.isfinite(d.pitch_scale):
        # Below about 45 Hz the lowest notes need stored periods >= LONG_PERIOD samples, where
        # msttssyn.dll's period mapping reads past its fade table (non-deterministic output).
        # the rule ms.long_periods with the stock voice that has the longest stored periods (Sam); apply_design's
        # report and limits.tier(..., tier_context(voice, design)) judge the actual base voice
        ps = d.period_scale if isinstance(d.period_scale, (int, float)) and d.period_scale > 0 else None
        if ps is None and d.base_pitch_hz is None and d.pitch_scale > 0:
            ps = limits.ms_auto_period_scale(d.pitch_scale)
        if ps is not None:
            low = limits.ms_long_periods(limits.MS_STOCK_LONGEST_PERIOD, ps)
        else:                                 # target pitch given, old pitch unknown here: by the target alone
            low = d.base_pitch_hz * d.pitch_scale < 45
        if low:
            M.append('warning: a base pitch this low (pitch_scale %g%s) makes the lowest notes use pitch periods of '
                     '%d samples or more (on Sam; voices with shorter stored periods may stay below); the original '
                     'engine renders those non-deterministically (it reads past its fade table)'
                     % (d.pitch_scale, ', period_scale %g' % ps if ps is not None else '', LONG_PERIOD))
        if d.base_pitch_hz is not None and not 30 <= d.base_pitch_hz * d.pitch_scale <= 1000:
            M.append('warning: target base pitch %.1f Hz is an extreme value (normal range 30..1000)'
                     % (d.base_pitch_hz * d.pitch_scale))
    dlo, dhi = limits.bounds('ms.duration_scale', ext)
    for cls, s in (d.duration_scale_by_class or {}).items():
        if duration_key(cls) is None:
            M.append('error: unknown duration class or phone %r (classes: %s; or a phone name such as S, AA1)'
                     % (cls, ', '.join(DURATION_KEYS)))
        elif isinstance(s, bool) or not isinstance(s, numbers.Real) or not math.isfinite(s):
            M.append('error: duration scale for %r must be a finite number' % (cls,))
        elif not dlo <= s <= dhi:
            M.append('error: duration scale %g for %r outside [%g, %g]' % (s, cls, dlo, dhi))
        elif not 0.25 <= s <= 4:
            M.append('warning: duration scale %g for %r is an extreme value (normal range [0.25, 4])' % (s, cls))
    if d.age is not None:
        a = d.age
        alo, ahi = limits.bounds('ms.age', ext)
        if isinstance(a, bool) or not isinstance(a, numbers.Real) or not math.isfinite(a) or a != int(a):
            M.append('error: age must be a whole number (TTSAGE), not %r' % (a,))
        elif not alo <= a <= ahi:
            M.append('error: age = %d outside %d..%d' % (a, alo, ahi))
        elif not AGE_RANGE[0] <= a <= AGE_RANGE[1]:
            M.append('warning: age = %d is an extreme value (normal range %d..%d)' % (a, AGE_RANGE[0], AGE_RANGE[1]))
    if isinstance(d.seed, bool) or not isinstance(d.seed, numbers.Integral) or d.seed < 0:
        M.append('error: seed must be a whole number >= 0 (got %r)' % (d.seed,))
    nyq = sample_rate / 2.0
    pts = list(d.formant_warp)
    if pts:
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        if any(not 0 < x < nyq for x in xs) or any(not 0 < y < nyq for y in ys):
            M.append('error: formant_warp points must lie strictly inside (0, %g) Hz' % nyq)
        elif any(b <= a for a, b in zip(xs, xs[1:])) or any(b <= a for a, b in zip(ys, ys[1:])):
            M.append('error: formant_warp must be strictly increasing in both coordinates')
    glo, ghi = limits.bounds('ms.excitation_eq_db', ext)
    for f, g in d.excitation_eq:
        if not 0 < f < nyq or not glo <= g <= ghi:
            M.append('error: excitation_eq point (%g Hz, %g dB) out of range' % (f, g))
        elif not -40 <= g <= 30:
            M.append('warning: excitation_eq gain %g dB is an extreme value (normal range -40..30 dB)' % g)
    if d.formant_method not in ('envelope', 'lsf'):
        M.append("error: formant_method must be 'envelope' or 'lsf'")
    if d.gender is not None and d.gender not in ('male', 'female', 'neutral'):
        M.append("error: gender must be 'male', 'female' or 'neutral'")
    for i, v in enumerate(d.variants):
        if not isinstance(v, dict) or not v.get('effects') and not v.get('base_pitch_hz') \
                and not v.get('pitch_scale') and not v.get('base_speed_wpm'):
            M.append('error: variant %d needs effects or a pitch/speed override' % i)
            continue
        va = v.get('age')
        if va is not None and (isinstance(va, bool) or not isinstance(va, numbers.Real) or not math.isfinite(va)
                               or va != int(va) or not AGE_RANGE[0] <= va <= AGE_RANGE[1]):
            M.append('error: variant %d: age %r is not a whole number in %d..%d' % (i, va, AGE_RANGE[0], AGE_RANGE[1]))
        try:
            variant_effects(v.get('effects') or [], sample_rate, extreme=ext)
        except (ValidationError, ValueError, KeyError) as ex:
            M.append('error: variant %d: %s' % (i, ex))
    return M


# --------------------------------------------------------------------------------------------
# filter power (level compensation)
# --------------------------------------------------------------------------------------------
def lsf_power_response(lsf: np.ndarray, n_bins: int = 257, w: Optional[np.ndarray] = None) -> np.ndarray:
    """|A(e^jw)|^2 for (frames, order) LSFs in cycles/sample, on ``n_bins`` frequencies 0..pi
    (or on the radian frequencies ``w``, one row per frame or shared).

    Closed form of A = (P+Q)/2 on the unit circle (even order p, LSFs sorted as the engine does,
    0x63678470): P = e^{-jw(p+1)/2} 2cos(w/2) prod_even 2(cos w - cos 2 pi l_i) and
    Q = j e^{-jw(p+1)/2} 2sin(w/2) prod_odd 2(cos w - cos 2 pi l_i), so |A|^2 = (P_r^2 + Q_i^2)/4
    (agrees with |FFT(lsf_to_lpc)|^2 to 3e-9 relative)."""
    L = np.sort(np.atleast_2d(np.asarray(lsf, np.float64)), axis=1)
    if w is None:
        w = np.pi * np.arange(n_bins) / (n_bins - 1)
    W = np.broadcast_to(np.atleast_2d(np.asarray(w, np.float64)), (len(L), np.shape(w)[-1]))
    c = np.cos(2 * np.pi * L)
    cw = np.cos(W)
    pr = 2 * np.cos(W / 2) * np.prod(2 * (cw[:, None, :] - c[:, 0::2, None]), axis=1)
    qi = 2 * np.sin(W / 2) * np.prod(2 * (cw[:, None, :] - c[:, 1::2, None]), axis=1)
    return (pr ** 2 + qi ** 2) / 4.0


def _subset(inv: Inventory, n: int) -> List[Unit]:
    units = [u for u in inv.units if u is not None]
    return units[::max(1, len(units) // max(1, n))]


def average_excitation_power(inv: Inventory, sample_units: int = 300) -> np.ndarray:
    """Mean |X_k|^2 (bins 0..fft_size/2) of the coded voiced excitation spectra (gain 1)."""
    from .inventory import unit_excitation
    N = inv.fft_size
    acc, cnt = np.zeros(N // 2 + 1), 0
    for u in _subset(inv, sample_units):
        if not np.any(u.period > 0):
            continue
        _, _, _, spec = unit_excitation(inv, u, return_spectra=True)
        for S in spec:
            if S is not None:
                acc[1:N // 2] += S[1:N // 2] ** 2 + S[N - 1:N // 2:-1] ** 2
                cnt += 1
    return acc / max(cnt, 1)


def _frame_powers(inv: Inventory, weight_voiced: np.ndarray) -> List[Optional[np.ndarray]]:
    """Per unit and frame: mean_k W_k / |A_f(k)|^2 (W = average voiced excitation power for voiced
    frames, flat for the white table noise of unvoiced frames) = the frame's output power per
    unit excitation gain."""
    nb = inv.fft_size // 4 + 1                   # every second bin is plenty for a power ratio
    wv = np.asarray(weight_voiced, np.float64)[::2]
    units = [u for u in inv.units if u is not None]
    if not units:
        return [None] * len(inv.units)
    L = np.concatenate([unit_lsf(inv, u) for u in units])
    voiced = np.concatenate([u.period > 0 for u in units])
    P = np.empty(len(L))
    for s0 in range(0, len(L), 4096):
        inv_a2 = 1.0 / np.maximum(lsf_power_response(L[s0:s0 + 4096], nb), 1e-12)
        P[s0:s0 + 4096] = np.where(voiced[s0:s0 + 4096], (inv_a2 * wv[None, :]).mean(1), inv_a2.mean(1))
    parts = iter(np.split(P, np.cumsum([u.n_frames for u in units])[:-1]))
    return [None if u is None else next(parts) for u in inv.units]


def _compensate_filter_gain(inv: Inventory, before: List[Optional[np.ndarray]],
                            weight_voiced: np.ndarray) -> Dict[str, float]:
    """gain_f *= sqrt(P_before / P_after) for every frame (keeps each frame's output power).
    ``weight_voiced`` is the average voiced excitation power of the *edited* inventory, so an EQ
    applied together with the LSF edit is included."""
    after = _frame_powers(inv, weight_voiced)
    dbs = []
    for u, b, a in zip(inv.units, before, after):
        if u is None:
            continue
        r = np.sqrt(b / np.maximum(a, 1e-30))
        u.gain = (u.gain.astype(np.float64) * r).astype(np.float32)
        dbs.append(20 * np.log10(r))
    d = np.concatenate(dbs) if dbs else np.zeros(1)
    return {'gain_change_db_median': float(np.median(d)), 'gain_change_db_p5': float(np.percentile(d, 5)),
            'gain_change_db_p95': float(np.percentile(d, 95))}


# --------------------------------------------------------------------------------------------
# vocal tract: LSF codebook warps
# --------------------------------------------------------------------------------------------
def formant_warp_knots(shift: float = 1.0, points: Sequence[Tuple[float, float]] = (),
                       sample_rate: int = 22050, knee: float = 0.3, top: float = 0.47
                       ) -> Tuple[np.ndarray, np.ndarray]:
    """Piecewise-linear LSF warp (x knots, y knots) in cycles/sample, from (0,0) to (0.5,0.5).

    ``shift`` alone: w -> shift*w up to the knee min(knee, knee/shift) (6.6 kHz at 22050 Hz, above
    F1..F4), then a straight line to ``top`` and the identity from ``top`` to Nyquist. The map is
    strictly increasing and stays inside (0, 0.5) (stock LSFs lie in 0.0015..0.4743). The identity
    segment keeps the distance of the highest LSF to the fixed root of P(z) at z = -1: squeezing
    it there creates a sharp resonance near 10 kHz (a whistle; measured with the engine).
    ``points`` (Hz pairs) are composed after the shift."""
    k = min(knee, knee / shift)
    xs = np.array([0.0, k, top, 0.5])
    ys = np.array([0.0, shift * k, top, 0.5])
    if points:
        px = np.concatenate([[0.0], [p[0] / sample_rate for p in points], [0.5]])
        py = np.concatenate([[0.0], [p[1] / sample_rate for p in points], [0.5]])
        grid = np.unique(np.concatenate([xs, np.interp(px, ys, xs)]))
        return grid, np.interp(np.interp(grid, xs, ys), px, py)
    return xs, ys


def lpc_from_power(P: np.ndarray, order: int = 20) -> Tuple[np.ndarray, np.ndarray]:
    """Order-``order`` LPC fitted to power spectra P (frames, n_bins over 0..pi): autocorrelation
    = inverse FFT of P, then a vectorised Levinson-Durbin. Returns (A (frames, order+1), error)."""
    r = np.fft.irfft(np.asarray(P, np.float64), axis=1)[:, :order + 1]
    r[:, 0] *= 1.0 + 1e-9
    n = len(r)
    a = np.zeros((n, order + 1))
    a[:, 0] = 1.0
    err = r[:, 0].copy()
    for i in range(1, order + 1):
        acc = r[:, i] + np.einsum('ij,ij->i', a[:, 1:i], r[:, i - 1:0:-1]) if i > 1 else r[:, i].copy()
        k = -acc / np.maximum(err, 1e-30)
        a[:, 1:i] = a[:, 1:i] + k[:, None] * a[:, i - 1:0:-1]
        a[:, i] = k
        err = err * (1 - k * k)
    return a, err


def lpc_to_lsf_batch(A: np.ndarray, grid: int = 2048) -> np.ndarray:
    """Ascending LSFs (cycles/sample) of many A(z) at once (even order p).

    On the unit circle P e^{jw(p+1)/2} = 2 sum_k a_k cos(w((p+1)/2 - k)) and Q e^{jw(p+1)/2} =
    2j sum_k a_k sin(w((p+1)/2 - k)); their p/2 zeros each in (0, pi) are found as sign changes on
    a ``grid`` and refined by linear interpolation. Rows where the count is wrong fall back to
    :func:`voiceforge.ms.inventory.lpc_to_lsf` (polynomial roots)."""
    from .inventory import lpc_to_lsf
    A = np.atleast_2d(np.asarray(A, np.float64))
    p = A.shape[1] - 1
    h = p // 2
    w = (np.arange(grid) + 0.5) * np.pi / grid
    m = (p + 1) / 2.0 - np.arange(p + 1)
    C, S = np.cos(np.outer(m, w)), np.sin(np.outer(m, w))
    out = np.zeros((len(A), p))
    for s0 in range(0, len(A), 2048):
        blk = A[s0:s0 + 2048]
        roots, good = [], np.ones(len(blk), bool)
        for F in (blk @ C, blk @ S):
            sgn = np.signbit(F)
            ch = sgn[:, 1:] != sgn[:, :-1]
            cnt = ch.sum(1)
            good &= cnt == h
            rows, cols = np.nonzero(ch & (cnt == h)[:, None])
            f0, f1 = F[rows, cols], F[rows, cols + 1]
            pos = w[cols] + (w[cols + 1] - w[cols]) * f0 / (f0 - f1)
            full = np.zeros((len(blk), h))
            full[cnt == h] = pos.reshape(-1, h)
            roots.append(full)
        both = np.sort(np.concatenate(roots, axis=1), axis=1) / (2 * np.pi)
        out[s0:s0 + len(blk)][good] = both[good]
        for i in np.nonzero(~good)[0]:
            out[s0 + i] = lpc_to_lsf(blk[i])
    return out


def _lloyd(X: np.ndarray, C: np.ndarray, iters: int = 12) -> np.ndarray:
    """k-means refinement of codebook C (k, d) on rows X, starting from C; empty cells are
    re-seeded with the worst-quantised rows."""
    X = np.asarray(X, np.float64)
    C = np.asarray(C, np.float64).copy()
    for _ in range(iters):
        lab, dist = _nearest(X, C)
        cnt = np.bincount(lab, minlength=len(C))
        acc = np.zeros_like(C)
        np.add.at(acc, lab, X)
        nz = cnt > 0
        C[nz] = acc[nz] / cnt[nz][:, None]
        empty = np.nonzero(~nz)[0][:len(X)]           # with fewer rows than cells, keep the rest
        if len(empty):
            C[empty] = X[np.argsort(-dist)[:len(empty)]]
    return C


def _nearest(X: np.ndarray, C: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Index of the nearest row of C for every row of X, and the squared distance."""
    lab = np.empty(len(X), np.int64)
    dist = np.empty(len(X))
    cc = (C ** 2).sum(1)
    C32 = C.astype(np.float32)
    for s0 in range(0, len(X), 8192):
        xb = X[s0:s0 + 8192]
        d = cc[None] - 2.0 * (xb.astype(np.float32) @ C32.T)
        j = d.argmin(1)
        lab[s0:s0 + 8192] = j
        dist[s0:s0 + 8192] = np.take_along_axis(d, j[:, None], 1)[:, 0] + (xb ** 2).sum(1)
    return lab, dist


def warp_envelopes(inv: Inventory, xs: np.ndarray, ys: np.ndarray, iters: int = 8) -> Dict[str, float]:
    """Formant warp in the envelope domain: refit every frame and retrain the LSF codebooks, in place.

    For every frame f the target is the frequency-warped envelope |H_f(W^-1(w))|^2 of its own
    synthesis filter (W given by the knots); an order-``lpc_order`` LPC is fitted to it
    (:func:`lpc_from_power`), turned into LSFs (:func:`lpc_to_lsf_batch`), the split-VQ codebooks
    are retrained on all frames (Lloyd iterations started from the LSF-warped old codebooks, same
    split dimensions and sizes) and every frame is re-quantised (nearest entry per split). Unlike
    an LSF value warp this keeps the envelope's level distribution (an LSF warp moves power with
    the LSF density: up to 30-45 dB at high frequencies for shifts of 0.8 / 1.4). It is
    approximate: the result carries the refit and split-VQ errors (reported as the RMS log
    spectral distance to the ideal warped envelope, in dB)."""
    nb = inv.fft_size // 2 + 1
    cyc = np.arange(nb) / (2.0 * (nb - 1))
    w_src = 2 * np.pi * np.interp(cyc, ys, xs)
    order = inv.lpc_order
    units = [(i, u) for i, u in enumerate(inv.units) if u is not None]
    L_all = np.concatenate([unit_lsf(inv, u).astype(np.float64) for _, u in units])
    sizes = [u.n_frames for _, u in units]
    new_all = np.zeros_like(L_all)
    sample = np.arange(0, len(L_all), max(1, len(L_all) // 3000))
    ideal_db = []
    for s0 in range(0, len(L_all), 4096):
        Pi = 1.0 / np.maximum(lsf_power_response(L_all[s0:s0 + 4096], w=w_src), 1e-12)
        Acoef, _ = lpc_from_power(Pi, order)
        new_all[s0:s0 + 4096] = lpc_to_lsf_batch(Acoef)
        sel = sample[(sample >= s0) & (sample < s0 + 4096)]
        if len(sel):
            ideal_db.append((sel, 10 * np.log10(Pi[sel - s0])))
    per_unit = np.split(new_all, np.cumsum(sizes)[:-1])
    X = np.concatenate(per_unit)
    X = np.clip(X, 1e-4, 0.5 - 1e-4)
    new_cb, pos = [], 0
    for cb in inv.lsf_cb:
        d = cb.dim
        init = np.interp(cb.data.astype(np.float64), xs, ys)
        C = _lloyd(X[:, pos:pos + d], init, iters)
        C = np.sort(np.clip(C, 1e-4, 0.5 - 1e-4), axis=1)
        new_cb.append(Codebook(C.astype(np.float32)))
        pos += d
    inv.lsf_cb = new_cb
    idx, pos = [], 0
    for cb in new_cb:
        lab, _ = _nearest(np.clip(X[:, pos:pos + cb.dim], 1e-4, 0.5 - 1e-4), cb.data.astype(np.float64))
        idx.append(lab)
        pos += cb.dim
    for (i, u), q in zip(units, np.split(np.stack(idx, axis=1).astype(np.uint8), np.cumsum(sizes)[:-1])):
        u.lsf_idx = q
    lsd = []
    Q_all = np.concatenate([unit_lsf(inv, u).astype(np.float64) for _, u in units])
    for sel, Pdb in ideal_db:
        q = -10 * np.log10(np.maximum(lsf_power_response(Q_all[sel], nb), 1e-12))
        d = (Pdb - Pdb.mean(1, keepdims=True)) - (q - q.mean(1, keepdims=True))
        lsd.append(np.sqrt(np.mean(d[:, 1:-1] ** 2, axis=1)))
    sd = np.concatenate(lsd) if lsd else np.zeros(1)
    return {'frames': int(len(X)), 'lsd_db_median': float(np.median(sd)), 'lsd_db_p90': float(np.percentile(sd, 90))}


def warp_lsf_codebooks(inv: Inventory, xs: np.ndarray, ys: np.ndarray) -> Dict[str, float]:
    """Apply the monotone map (xs -> ys, piecewise linear) to every LSF codebook value in place.

    Exactness: each frame's LSF vector is the concatenation of one entry per split, and the engine
    sorts the vector (0x63678470); an increasing map W satisfies sort(W(v)) = W(sort(v)), so the
    edit equals W applied to every frame of every unit (voiced and unvoiced). Values are stored as
    float32 like the originals. Returns {'min_gap': smallest gap within an entry afterwards}."""
    if np.any(np.diff(xs) <= 0) or np.any(np.diff(ys) <= 0) or ys[0] != 0 or abs(ys[-1] - 0.5) > 1e-12:
        raise ValidationError('LSF warp must be strictly increasing from (0,0) to (0.5,0.5)')
    min_gap = 1.0
    for cb in inv.lsf_cb:
        d = np.interp(cb.data.astype(np.float64), xs, ys)
        cb.data = d.astype(np.float32)
        if cb.dim > 1:
            min_gap = min(min_gap, float(np.diff(cb.data, axis=1).min()))
    return {'min_gap': min_gap}


def scale_lsf_bandwidth(inv: Inventory, scale: float, min_gap: float = 1.2e-3) -> Dict[str, float]:
    """Sharpen (scale < 1) or soften (scale > 1) formant peaks by LSF gap contrast, in place.

    Narrow gaps between neighbouring LSFs mark spectral peaks (a pole close to the unit circle
    puts two LSFs close together); their width tracks the formant bandwidth. Inside every codebook
    entry (sorted values v_0..v_{d-1}, span S) the internal gaps g_j become
    g_j' = S * g_j^gamma / sum_k g_k^gamma with gamma = 1/scale, clamped to ``min_gap``: narrow
    gaps get narrower for scale < 1, all gaps tend to equal (flat envelope) for scale > 1. The
    entry's first and last value do not move, so the order across splits is unchanged; the edit is
    exact in the sense that it is defined on the shared entries (every frame is the concatenation
    of edited entries). Returns {'mean_abs_change_hz': ...}."""
    if scale == 1.0:
        return {'mean_abs_change_hz': 0.0}
    gamma = 1.0 / scale
    tot, cnt = 0.0, 0
    for cb in inv.lsf_cb:
        if cb.dim < 3:
            continue
        d = cb.data.astype(np.float64)
        order = np.argsort(d, axis=1)
        v = np.take_along_axis(d, order, axis=1)
        g = np.diff(v, axis=1)
        span = v[:, -1] - v[:, 0]
        w = np.maximum(g, 1e-9) ** gamma
        g2 = w / w.sum(1, keepdims=True) * span[:, None]
        for _ in range(4):                       # clamp tiny gaps, renormalise the rest
            low = g2 < min_gap
            if not low.any():
                break
            g2 = np.where(low, min_gap, g2)
            free = ~low
            excess = g2.sum(1) - span
            fs = np.where(free, g2, 0).sum(1)
            fac = np.where(fs > 0, (fs - excess) / np.maximum(fs, 1e-12), 1.0)
            g2 = np.where(free, g2 * fac[:, None], g2)
        nv = np.concatenate([v[:, :1], v[:, :1] + np.cumsum(g2, axis=1)], axis=1)
        out = np.empty_like(d)
        np.put_along_axis(out, order, nv, axis=1)
        tot += float(np.abs(out - d).sum())
        cnt += out.size
        cb.data = out.astype(np.float32)
    return {'mean_abs_change_hz': tot / max(cnt, 1) * inv.sample_rate}


# --------------------------------------------------------------------------------------------
# excitation spectrum: per-bin gains on set A and set B
# --------------------------------------------------------------------------------------------
def _bin_maps(cbs: Sequence[Codebook]) -> List[Tuple[np.ndarray, np.ndarray]]:
    """Per codebook: (bins of the real half, bins of the imaginary half) of its vector elements.

    Codebook k with h = dim/2 starts at bin pos (1 for the first book). Its first h values are the
    real parts of bins pos..pos+h-1; its last h values go to S[N-pos-h+1 .. N-pos], the imaginary
    parts of bins pos+h-1 down to pos (bin k's imaginary part lives at S[N-k]; ms-inventory 4.2)."""
    out, pos = [], 1
    for cb in cbs:
        h = cb.dim // 2
        re = np.arange(pos, pos + h)
        out.append((re, re[::-1].copy()))
        pos += h
    return out


def excitation_gain_curve(tilt_db_per_oct: float = 0.0, eq: Sequence[Tuple[float, float]] = (),
                          fft_size: int = 512, sample_rate: int = 22050, pivot_hz: float = 1000.0) -> np.ndarray:
    """Linear gain per FFT bin 0..fft_size/2: tilt (dB/octave around ``pivot_hz``) plus the EQ
    points interpolated on a log2-frequency axis (held flat outside the given points)."""
    f = np.arange(fft_size // 2 + 1) * sample_rate / fft_size
    f[0] = f[1]
    db = tilt_db_per_oct * np.log2(f / pivot_hz)
    if eq:
        pts = sorted(eq)
        db = db + np.interp(np.log2(f), [math.log2(p[0]) for p in pts], [p[1] for p in pts])
    return 10.0 ** (db / 20.0)


def _voiced_output_energy(inv: Inventory, units: Sequence[Unit], gains_bin: Optional[np.ndarray]) -> float:
    """sum over the voiced frames of ``units`` of gain_f^2 * sum_k |G_k X_fk|^2 / |A_f(k)|^2: the
    voiced output energy through each frame's synthesis filter (spectra rebuilt per unit)."""
    from .inventory import unit_excitation
    N = inv.fft_size
    nb = N // 2 + 1
    g2 = np.ones(nb) if gains_bin is None else np.asarray(gains_bin, np.float64) ** 2
    tot = 0.0
    for u in units:
        if not np.any(u.period > 0):
            continue
        _, _, _, spec = unit_excitation(inv, u, return_spectra=True)
        inv_a2 = 1.0 / np.maximum(lsf_power_response(unit_lsf(inv, u), nb), 1e-12)
        for f, S in enumerate(spec):
            if S is None:
                continue
            x2 = np.zeros(nb)
            x2[1:N // 2] = S[1:N // 2] ** 2 + S[N - 1:N // 2:-1] ** 2
            tot += float(u.gain[f]) ** 2 * float(np.sum(x2 * g2 * inv_a2[f]))
    return tot


def apply_excitation_gains(inv: Inventory, gains_bin: np.ndarray, level_compensation: bool = True,
                           sample_units: int = 400) -> Dict[str, float]:
    """Multiply every set-A and set-B entry by the real per-bin gain ``gains_bin`` (fft_size/2+1
    values), in place.

    Exactness: a real gain G_k on bin k scales Re and Im alike, so X_k -> G_k X_k for a set-A
    frame; set B adds, S_f = S_{f-1} + B_f, hence G S_f = G S_{f-1} + G B_f: every coded voiced
    spectrum of every frame is multiplied by G (float32 rounding apart). The voiced pulse is the
    IFFT of that spectrum folded into its period (0x6368864b), so the voiced output spectrum is
    shaped by G at the harmonics (the fold of periods < 256 samples truncates the pulse tails).
    Unvoiced frames (table noise) are not affected. With ``level_compensation`` one common
    factor (a scale of all entries, i.e. of all voiced gains) keeps the voiced *output* energy -
    excitation through every frame's 1/A(z), estimated on ``sample_units`` evenly spaced units -
    unchanged. Returns {'compensation_db': ...}."""
    G = np.asarray(gains_bin, np.float64)
    comp = 1.0
    if level_compensation:
        sub = _subset(inv, sample_units)
        e0 = _voiced_output_energy(inv, sub, None)
        e1 = _voiced_output_energy(inv, sub, G)
        comp = math.sqrt(e0 / e1) if e1 > 0 else 1.0
    for cbs in (inv.exc_cb_a, inv.exc_cb_b):
        for cb, (re, im) in zip(cbs, _bin_maps(cbs)):
            h = cb.dim // 2
            d = cb.data.astype(np.float64)
            d[:, :h] *= G[re] * comp
            d[:, h:] *= G[im] * comp
            cb.data = d.astype(np.float32)
    return {'compensation_db': 20 * math.log10(comp)}


# --------------------------------------------------------------------------------------------
# breathiness: per-frame high-band aperiodicity
# --------------------------------------------------------------------------------------------
def _split_ranges(cbs: Sequence[Codebook]) -> List[Tuple[int, int]]:
    out, pos = [], 1
    for cb in cbs:
        h = cb.dim // 2
        out.append((pos, pos + h))
        pos += h
    return out


def _band(S: np.ndarray, re: np.ndarray, im: np.ndarray, N: int) -> np.ndarray:
    """The codebook-vector view (Re of bins re, then the stored Im values) of a packed spectrum."""
    return np.concatenate([S[re], S[N - im]])


def add_breathiness(inv: Inventory, amount: float, seed: int = 1, units: Optional[Iterable[int]] = None
                    ) -> Dict[str, float]:
    """Add aspiration-like aperiodicity to the voiced excitation, in place (per-frame codes).

    The engine has no mixed excitation: a voiced period is one coded pulse, an unvoiced frame is
    table noise. Periodicity lives in the frame-to-frame similarity of the pulse spectra, so
    breathiness is made there. For every voiced frame the splits above the cut-off (a split
    boundary common to sets A and B: 3.36 kHz at small amounts down to 1.89 kHz at amount 1) are
    re-chosen among all entries of their codebook by the score

        ln(E_j / E)^2 + 4 (rho_j - rho)^2 + 0.3 u_j

    where E_j is the energy of the resulting band vector (for set B: running spectrum + entry),
    E = E_orig (g_h^2 + g_n^2) its target, rho_j the correlation of the result with the previous
    voiced frame's band vector (for set A frames: with the original band vector), rho = the
    original correlation times g_h / sqrt(g_h^2 + g_n^2), and u_j uniform noise (``seed``) that
    picks among equivalent entries. g_h = 1 - 0.3 a and g_n = 10^(4a/20) sqrt(m), m = 0.4 + 0.6 a
    (a = amount): the harmonic part is weakened and a frame-to-frame random part up to +4 dB
    replaces it, with the band energy controlled explicitly (a nearest-entry search for a random
    target would pick low-energy entries and leave the running set-B spectrum periodic). The low
    band keeps its original codes; approximate by construction. The strength is limited by set B:
    a set-B frame can only add one entry per split to the running spectrum, so the band
    correlation between consecutive periods falls from about 0.75 to about 0.35 at amount 1
    (Sam), not to 0. Returns cut-off and frames."""
    if amount <= 0:
        return {'cutoff_hz': 0.0, 'frames': 0}
    N = inv.fft_size
    ra, rb = _split_ranges(inv.exc_cb_a), _split_ranges(inv.exc_cb_b)
    common = sorted(set(x for x, _ in ra) & set(y for y, _ in rb))
    hz = lambda b: b * inv.sample_rate / N                                     # noqa: E731
    cands = [b for b in common if hz(b) >= 1800.0]
    lo_c, hi_c = min(cands), max(b for b in cands if hz(b) <= 3400.0)
    a = min(1.0, amount)
    cut = min(cands, key=lambda b: abs(b - (hi_c + (lo_c - hi_c) * a)))
    m = 0.4 + 0.6 * a
    g_h, g_n = 1.0 - 0.3 * a, 10 ** (4 * a / 20) * math.sqrt(m)
    e_fac = g_h ** 2 * (1 - m) + g_n ** 2
    rho_fac = g_h * math.sqrt(1 - m) / math.sqrt(e_fac)
    rng = np.random.default_rng(seed)
    sets = {'A': (inv.exc_cb_a, _bin_maps(inv.exc_cb_a), {k for k, (x, _) in enumerate(ra) if x >= cut}),
            'B': (inv.exc_cb_b, _bin_maps(inv.exc_cb_b), {k for k, (x, _) in enumerate(rb) if x >= cut})}
    data = {key: [cb.data.astype(np.float64) for cb in cbs] for key, (cbs, _, _) in sets.items()}
    n_b = len(inv.exc_cb_b)
    todo = range(1, len(inv.units)) if units is None else units
    nfr = 0

    def corr(M: np.ndarray, v: np.ndarray) -> np.ndarray:
        return (M @ v) / np.maximum(np.sqrt((M ** 2).sum(-1) * (v @ v)), 1e-12)

    for ui in todo:
        u = inv.units[ui]
        if u is None:
            continue
        S = np.zeros(N)            # decoder spectrum with the new codes
        S0 = np.zeros(N)           # decoder spectrum with the original codes
        P_new: Optional[np.ndarray] = None      # both spectra of the previous voiced frame
        P_old: Optional[np.ndarray] = None
        for f in range(u.n_frames):
            if u.period[f] <= 0:
                P_new = P_old = None
                continue
            st = u.exc_set(f, n_b)
            cbs, maps, ks = sets[st]
            D = data[st]
            codes = u.exc[f].copy()
            if st == 'A':
                S0[:] = 0.0
                S[:] = 0.0
            for k, cb in enumerate(cbs):
                re, im = maps[k]
                h = cb.dim // 2
                vec = D[k][int(codes[k])]
                if st == 'A':
                    S0[re], S0[N - im] = vec[:h], vec[h:]
                else:
                    S0[re] += vec[:h]
                    S0[N - im] += vec[h:]
            for k, cb in enumerate(cbs):
                re, im = maps[k]
                h = cb.dim // 2
                if k in ks:
                    x = _band(S0, re, im, N)
                    R = D[k] + (_band(S, re, im, N) if st == 'B' else 0.0)
                    E_j = (R ** 2).sum(1)
                    E = max(float(x @ x) * e_fac, 1e-12)
                    if P_new is not None:
                        rho = float(corr(_band(P_old, re, im, N)[None], x)[0]) * rho_fac
                        rho_j = corr(R, _band(P_new, re, im, N))
                    else:
                        rho, rho_j = rho_fac, corr(R, x)
                    score = np.log(np.maximum(E_j, 1e-12) / E) ** 2 + 4 * (rho_j - rho) ** 2                         + 0.3 * rng.random(len(R))
                    codes[k] = int(np.argmin(score))
                vec = D[k][int(codes[k])]
                if st == 'A':
                    S[re], S[N - im] = vec[:h], vec[h:]
                else:
                    S[re] += vec[:h]
                    S[N - im] += vec[h:]
            P_new, P_old = S.copy(), S0.copy()
            u.exc[f] = codes.astype(np.uint8)
            nfr += 1
    return {'cutoff_hz': hz(cut), 'frames': nfr, 'mix': m}


# --------------------------------------------------------------------------------------------
# roughness: gain modulation of voiced frames
# --------------------------------------------------------------------------------------------
def add_roughness(inv: Inventory, amount: float, seed: int = 1) -> Dict[str, float]:
    """Shimmer and creak through the stored per-frame gains of voiced frames, in place.

    Every output period re-uses one source frame (copied, never overlap-added; 0x63671429), so a
    frame's gain sets that period's amplitude: gain_f *= 10^((sigma n_f + delta (-1)^f)/20) with
    n_f ~ N(0,1) (deterministic from ``seed``), sigma = 3 dB * amount (shimmer) and
    delta = 1.5 dB * amount (alternating strong/weak periods = a subharmonic, creaky voice).
    Exact as an edit of the stored gains. Note: jittering the *stored periods* has no audible
    effect, because the engine recomputes every period from the F0 target (Lt = sr/F0, only
    clamped to [Ls/2, 2 Ls], 0x636710da); docs/VOICE_DESIGN.md shows the measurement."""
    if amount <= 0:
        return {'shimmer_db': 0.0}
    rng = np.random.default_rng(seed + 7919)
    sigma, delta = 3.0 * amount, 1.5 * amount
    for u in inv.units:
        if u is None:
            continue
        v = u.period > 0
        n = rng.standard_normal(u.n_frames)
        alt = np.where(np.arange(u.n_frames) % 2 == 0, 1.0, -1.0)
        db = np.where(v, sigma * n + delta * alt, 0.0)
        u.gain = (u.gain.astype(np.float64) * 10 ** (db / 20)).astype(np.float32)
    return {'shimmer_sigma_db': sigma, 'alternation_db': delta}


# --------------------------------------------------------------------------------------------
# pitch: stored periods
# --------------------------------------------------------------------------------------------
def _ensure_zero_b_entry(inv: Inventory) -> Optional[int]:
    """Index of an all-zero entry in every set-B codebook (appended once; n stays <= 256)."""
    if not inv.exc_cb_b:
        return None
    idx = []
    for cb in inv.exc_cb_b:
        z = np.nonzero(~cb.data.any(axis=1))[0]
        idx.append(int(z[0]) if len(z) else -1)
    if all(i == idx[0] and i >= 0 for i in idx):
        return idx[0]
    n = max(cb.n for cb in inv.exc_cb_b)
    if n >= 256:
        raise ValidationError('set-B codebooks are full (256 entries): no room for the zero entry')
    for cb in inv.exc_cb_b:
        pad = np.zeros((n + 1 - cb.n, cb.dim), np.float32)
        cb.data = np.concatenate([cb.data, pad])
    return n


def rescale_periods(inv: Inventory, scale: float) -> Dict[str, float]:
    """Multiply every stored voiced period by ``scale`` (natural F0 / scale), in place.

    The excitation of a voiced frame is a 512-point spectrum independent of the period; the
    decoder folds its pulse into the stored length (0x6368864b), so a rescaled period keeps the
    same pulse. The engine then moves each period only within [Ls/2, 2 Ls] of the stored length
    Ls (0x636710da): rescaling the stored periods is what lets the F0 move beyond about an octave.
    For scale < 0.75 every voiced frame is repeated k = round(1/scale) times so the unit keeps its
    voiced duration (otherwise the engine would have to repeat frames beyond its 3x limit); the
    copies use an all-zero set-B entry (added to every set-B codebook) and so decode to exactly
    the same spectrum, LSFs and gain. Unvoiced frames are unchanged. Returns statistics."""
    if scale == 1.0:
        return {'scale': 1.0, 'repeat': 1, 'frames_added': 0}
    k = max(1, int(round(1.0 / scale))) if scale < 0.75 else 1
    zero = _ensure_zero_b_entry(inv) if k > 1 else None
    added = 0
    n_b = len(inv.exc_cb_b)
    for ui, u in enumerate(inv.units):
        if u is None:
            continue
        per = u.period.astype(np.int64)
        new_p = np.where(per > 0, np.maximum(2, np.round(per * scale)), per).astype(np.int32)
        if k == 1:
            u.period = new_p
            continue
        P, L, G, E = [], [], [], []
        for f in range(u.n_frames):
            P.append(new_p[f])
            L.append(u.lsf_idx[f])
            G.append(u.gain[f])
            E.append(u.exc[f])
            if per[f] > 0:
                for _ in range(k - 1):
                    P.append(new_p[f])
                    L.append(u.lsf_idx[f])
                    G.append(u.gain[f])
                    E.append(np.full(n_b, zero, np.uint8) if n_b else u.exc[f].copy())
                    added += 1
        inv.units[ui] = Unit(u.index, np.array(P, np.int32), np.array(L, np.uint8),
                             np.array(G, np.float32), E, u.extra)
    return {'scale': scale, 'repeat': k, 'frames_added': added}


# --------------------------------------------------------------------------------------------
# durations and loudness: Senone records
# --------------------------------------------------------------------------------------------
PHONE_CLASSES: Dict[str, Tuple[str, ...]] = {
    'vowel': ('AA', 'AE', 'AH', 'AO', 'AW', 'AY', 'EH', 'ER', 'EY', 'IH', 'IY', 'OW', 'OY', 'UH', 'UW', 'AX', 'IX'),
    'stop': ('P', 'B', 'T', 'D', 'K', 'G', 'DX'),
    'fricative': ('F', 'V', 'TH', 'DH', 'S', 'Z', 'SH', 'ZH', 'HH'),
    'affricate': ('CH', 'JH'),
    'nasal': ('M', 'N', 'NG'),
    'liquid': ('L', 'R'),
    'glide': ('W', 'Y'),
}


def phone_class(phone: str) -> str:
    """'vowel', 'stop', 'fricative', 'affricate', 'nasal', 'liquid', 'glide' or 'other'."""
    base = phone.rstrip('012')
    for cls, names in PHONE_CLASSES.items():
        if base in names:
            return cls
    return 'other'


def _duration_factor(phone: str, scale: float, by_class: Dict[str, float]) -> float:
    if phone in by_class:
        return scale * by_class[phone]
    base = phone.rstrip('012')
    if base in by_class:
        return scale * by_class[base]
    cls = phone_class(phone)
    if cls in by_class:
        return scale * by_class[cls]
    if cls not in ('vowel', 'other') and 'consonant' in by_class:
        return scale * by_class['consonant']
    return scale


def senone_units(voice) -> List[Tuple[Optional[int], Any]]:
    """(tree unit id, Senone record) for every record of ``voice.senones``, in table order.

    The engine finds a unit's record by (phone, local senone index), not by its position in the
    table: unit = first unit of the phone + index - 1 (as :meth:`MSVoice.unit_phone` /
    :meth:`MSVoice.senone_of`). The stock tables happen to be in unit order (record k = unit
    k + 1), but a re-sorted table is just as valid, so position must not be used. The unit id
    is None for a record whose phone or index names no tree unit."""
    pf, tree = voice.phones, voice.trees
    first: Dict[str, Tuple[int, int]] = {}
    for p in range(min(pf.n_base, tree.nph)):
        first.setdefault(pf.names[p], (tree.offsets[p] - pf.n_base + 1, tree.n_senones(p)))
    out: List[Tuple[Optional[int], Any]] = []
    for r in voice.senones.records:
        f = first.get(r.phone)
        out.append((f[0] + r.index - 1 if f is not None and 1 <= r.index <= f[1] else None, r))
    return out


DURATION_KEYS = tuple(PHONE_CLASSES) + ('consonant', 'other')


def duration_key(key: str) -> Optional[str]:
    """Canonical ``duration_scale_by_class`` key: a class name (:data:`DURATION_KEYS`, any case)
    or a phone name with an optional stress digit ('S', 'aa1' -> 'AA1'); None if it is neither."""
    k = str(key).strip()
    if k.lower() in DURATION_KEYS:
        return k.lower()
    u = k.upper()
    base = u[:-1] if u[-1:] in ('0', '1', '2') else u
    if any(base in names for names in PHONE_CLASSES.values()):
        return u
    return None


def scale_durations(voice, scale: float, by_class: Optional[Dict[str, float]] = None,
                    margin: float = 0.95) -> Dict[str, float]:
    """Multiply Senone ``dur_mean`` per unit (in place on ``voice``), within the stretch limit.

    The engine asks for dur = rate * dur_mean * d / 1000 s (0x636873e1) and fills it by repeating
    voiced frames at most 3x and unvoiced frames at most 2x (0x636710da); beyond that the segment
    comes out shorter than asked. Each new dur_mean is therefore clamped to ``margin`` times the
    unit's limit (3 x voiced + 2 x unvoiced samples) at the default rate, and never lowered below
    what the stock value already asked for. Records are matched to their units by (phone,
    index) (:func:`senone_units`), so a re-sorted Senone table gives the same result.
    ``by_class`` keys are classes or phone names (:func:`duration_key`; unknown keys raise
    ValidationError). Returns {'mean_scale', 'clamped'}."""
    by: Dict[str, float] = {}
    for key, val in dict(by_class or {}).items():
        ck = duration_key(key)
        if ck is None:
            raise ValidationError('unknown duration class or phone %r (classes: %s; or a phone name such as S, AA1)'
                                  % (key, ', '.join(DURATION_KEYS)))
        by[ck] = float(val)
    by_class = by
    inv = voice.inventory
    tree_units = voice.trees.n_units
    clamped, ratios = 0, []
    for ui, r in senone_units(voice):
        want = r.dur_mean * _duration_factor(r.phone, scale, by_class)
        if ui is not None and 1 <= ui <= min(tree_units, inv.n_units) and inv.units[ui] is not None:
            per = inv.units[ui].period.astype(np.int64)
            lim = (3 * per[per > 0].sum() + 2 * (-per[per <= 0]).sum()) * 1000.0 / inv.sample_rate * margin
            if want > lim and want > r.dur_mean:
                want = max(lim, r.dur_mean)
                clamped += 1
        ratios.append(want / r.dur_mean if r.dur_mean > 0 else 1.0)
        r.dur_mean = float(np.float32(want))
    return {'mean_scale': float(np.mean(ratios)) if ratios else 1.0, 'clamped': clamped}


def scale_loudness(voice, db: float) -> Dict[str, float]:
    """Raise every unit's default amplitude sqrt(exp(e1 - e2)) by ``db`` dB via e1 (in place).

    amp multiplies the excitation (0x6368733d, 0x63671429) and everything after it is linear (LPC
    filter, FIR/IIR, reverb), so the output level moves by exactly ``db`` until it clips at the
    int16 range (the engine clips silently at 32767)."""
    if db == 0:
        return {'db': 0.0}
    d = db * math.log(10.0) / 10.0
    for r in voice.senones.records:
        r.e1 = float(np.float32(r.e1 + d))
    return {'db': db}


# --------------------------------------------------------------------------------------------
# effects (CFG variants)
# --------------------------------------------------------------------------------------------
def design_fir(gain_points: Sequence[Tuple[float, float]], taps: int = 127, sample_rate: int = 22050,
               beta: float = 6.0) -> np.ndarray:
    """Linear-phase FIR by frequency sampling: the magnitude (dB points interpolated linearly in
    frequency) is sampled on a 4096-point grid, inverse transformed to a zero-phase impulse
    response, truncated to ``taps`` (odd) and Kaiser-windowed. The engine computes
    y[n] = sum_k c[k] x[n-k] (0x63671943)."""
    if taps % 2 == 0:
        taps += 1
    nfft = 4096
    f = np.arange(nfft // 2 + 1) * sample_rate / nfft
    pts = sorted(gain_points)
    db = np.interp(f, [p[0] for p in pts], [p[1] for p in pts])
    H = 10 ** (db / 20)
    h = np.fft.irfft(H, nfft)
    h = np.roll(h, taps // 2)[:taps] * np.kaiser(taps, beta)
    return h


def bandpass_fir(lo: float, hi: float, taps: int = 127, sample_rate: int = 22050, beta: float = 6.0) -> np.ndarray:
    """Kaiser-windowed sinc band-pass (lo = 0: low-pass, hi >= Nyquist: high-pass), unit gain in
    the pass band."""
    if taps % 2 == 0:
        taps += 1
    n = np.arange(taps) - taps // 2
    nyq = sample_rate / 2.0

    def lp(fc: float) -> np.ndarray:
        return 2 * fc / sample_rate * np.sinc(2 * fc / sample_rate * n)
    h = (lp(min(hi, nyq)) if hi < nyq else np.where(n == 0, 1.0, 0.0)) - (lp(lo) if lo > 0 else 0.0)
    return h * np.kaiser(taps, beta)


def resonator_iir(freq_hz: float, bandwidth_hz: float, sample_rate: int = 22050) -> List[float]:
    """Two-pole resonator in the engine's IIR form y[n] = c0 x[n] + c1 y[n-1] + c2 y[n-2]
    (0x636719a0, note the plus sign): c1 = 2 r cos(theta), c2 = -r^2, r = exp(-pi B / sr), and
    c0 normalises the peak gain to 1."""
    r = math.exp(-math.pi * bandwidth_hz / sample_rate)
    th = 2 * math.pi * freq_hz / sample_rate
    c1, c2 = 2 * r * math.cos(th), -r * r
    w = np.linspace(0, math.pi, 4096)
    z = np.exp(-1j * w)
    peak = np.max(1.0 / np.abs(1 - c1 * z - c2 * z * z))
    return [1.0 / peak, c1, c2]


def _robot() -> List[dict]:
    return [hdr.effect('reverb', preset=1), hdr.effect('monotone')]


# name -> (description, builder(sample_rate) -> list of header.effect dicts)
NAMED_EFFECTS: Dict[str, Tuple[str, Callable[[int], List[dict]]]] = {
    'whisper': ('whispered (all frames noise-excited) + the stock [0.25, -0.5, 0.25] high-pass',
                lambda sr: [hdr.effect('whisper', stage=0x90), hdr.effect('fir', coefs=[0.25, -0.5, 0.25])]),
    'monotone': ('flat pitch at the base pitch (RoboSoft)', lambda sr: [hdr.effect('monotone')]),
    'robot': ('metallic 10 ms comb (reverb preset 1) + monotone', lambda sr: _robot()),
    'robot2': ('jittered comb (reverb preset 7) + monotone', lambda sr: [hdr.effect('reverb', preset=7), hdr.effect('monotone')]),
    'comb': ('weak 10.6 ms comb (reverb preset 2)', lambda sr: [hdr.effect('reverb', preset=2)]),
    'hall': ('hall reverb (preset 3)', lambda sr: [hdr.effect('reverb', preset=3)]),
    'room': ('large room reverb (preset 4, unused by the stock voices)', lambda sr: [hdr.effect('reverb', preset=4)]),
    'stadium': ('stadium reverb (preset 5)', lambda sr: [hdr.effect('reverb', preset=5)]),
    'space': ('single 400 ms echo (preset 6)', lambda sr: [hdr.effect('reverb', preset=6)]),
    'telephone': ('300-3400 Hz band-pass FIR (127 taps)', lambda sr: [hdr.effect('fir', coefs=bandpass_fir(300, 3400, 127, sr))]),
    'radio': ('AM radio: 250-4500 Hz with a +4 dB presence peak at 2.5 kHz (FIR 127)',
              lambda sr: [hdr.effect('fir', coefs=design_fir(
                  [(0, -40), (120, -30), (250, -6), (400, 0), (2500, 4), (4500, 0), (5500, -25), (sr / 2, -40)], 127, sr))]),
    'megaphone': ('megaphone: 600-3000 Hz horn with a +8 dB peak at 1.6 kHz (FIR 127)',
                  lambda sr: [hdr.effect('fir', coefs=design_fir(
                      [(0, -40), (350, -25), (650, 0), (1600, 8), (2400, 4), (3200, -8), (4200, -35), (sr / 2, -40)], 127, sr))]),
    'tinny': ('small loudspeaker: high-pass 900 Hz with a 3.2 kHz resonance (FIR 63)',
              lambda sr: [hdr.effect('fir', coefs=design_fir(
                  [(0, -40), (500, -25), (900, -3), (3200, 5), (6000, 0), (sr / 2, -6)], 63, sr))]),
    'muffled': ('behind a door: low-pass 800 Hz (FIR 127)', lambda sr: [hdr.effect('fir', coefs=bandpass_fir(0, 800, 127, sr))]),
    'pipe': ('two-pole resonance at 700 Hz, 60 Hz wide (IIR)', lambda sr: [hdr.effect('iir', coefs=resonator_iir(700, 60, sr))]),
}


MAX_FIR_TAPS = 1023           # longest FIR the effect specs build (the engine reads any length)
MAX_FIR_GAIN = 1000.0         # +60 dB: no sensible post-filter amplifies more than this at any frequency


def named_effect(spec: str, sample_rate: int = 22050, extreme: Optional[bool] = None) -> List[dict]:
    """'telephone', 'hall', ... (:data:`NAMED_EFFECTS`), 'reverb:N' (N = 1..7),
    'bandpass:LO:HI[:TAPS]', 'lowpass:HZ', 'highpass:HZ', 'resonator:HZ:BW', 'gain:DB' (a one-tap
    FIR; combined with the other FIR parts by convolution, so it is a make-up gain).

    Ranges (ValidationError otherwise): frequencies inside (0, Nyquist) (a band-pass needs
    0 <= LO < HI <= Nyquist), TAPS 1..1023, resonator bandwidth 1 Hz..Nyquist, gain -60..+40 dB
    (``extreme``, None = the switch of :mod:`voiceforge.limits`: the 'ms.effect_gain_db' extreme range).
    Reverb presets stay 1..7 in every mode: others crash the engine and the .cfg writer refuses them."""
    s = spec.strip().lower()
    if s in NAMED_EFFECTS:
        return NAMED_EFFECTS[s][1](sample_rate)
    parts = s.split(':')
    nyq = sample_rate / 2.0

    def num(text: str, what: str, lo: float, hi: float, lo_open: bool = True, hi_open: bool = True) -> float:
        v = float(text)
        if not math.isfinite(v) or (v <= lo if lo_open else v < lo) or (v >= hi if hi_open else v > hi):
            raise ValidationError('%s %s is outside %s%g, %g%s' % (what, text.strip(), '(' if lo_open else '[', lo, hi,
                                                                   ')' if hi_open else ']'))
        return v
    try:
        if parts[0] == 'reverb' and len(parts) == 2:
            n = int(parts[1])
            if not 1 <= n <= 7:
                raise ValidationError('reverb preset must be 1..7, not %d' % n)
            return [hdr.effect('reverb', preset=n)]
        if parts[0] == 'bandpass' and len(parts) in (3, 4):
            taps = int(parts[3]) if len(parts) == 4 else 127
            if not 1 <= taps <= MAX_FIR_TAPS:
                raise ValidationError('band-pass taps must be 1..%d, not %d' % (MAX_FIR_TAPS, taps))
            lo = num(parts[1], 'band-pass low edge (Hz)', 0.0, nyq, lo_open=False)
            hi = num(parts[2], 'band-pass high edge (Hz)', 0.0, nyq, hi_open=False)
            if hi <= lo:
                raise ValidationError('band-pass needs LO < HI (got %g and %g Hz)' % (lo, hi))
            return [hdr.effect('fir', coefs=bandpass_fir(lo, hi, taps, sample_rate))]
        if parts[0] == 'lowpass' and len(parts) == 2:
            fc = num(parts[1], 'low-pass cut-off (Hz)', 0.0, nyq)
            return [hdr.effect('fir', coefs=bandpass_fir(0, fc, 127, sample_rate))]
        if parts[0] == 'highpass' and len(parts) == 2:
            fc = num(parts[1], 'high-pass cut-off (Hz)', 0.0, nyq)
            return [hdr.effect('fir', coefs=bandpass_fir(fc, sample_rate, 127, sample_rate))]
        if parts[0] == 'gain' and len(parts) == 2:
            glo, ghi = limits.bounds('ms.effect_gain_db', extreme)
            db = num(parts[1], 'gain (dB)', glo, ghi, False, False)
            return [hdr.effect('fir', coefs=[10 ** (db / 20)])]
        if parts[0] == 'resonator' and len(parts) == 3:
            fc = num(parts[1], 'resonator frequency (Hz)', 0.0, nyq)
            bw = num(parts[2], 'resonator bandwidth (Hz)', 1.0, nyq, lo_open=False, hi_open=False)
            return [hdr.effect('iir', coefs=resonator_iir(fc, bw, sample_rate))]
    except (TypeError, ValueError, OverflowError) as ex:
        raise ValidationError('bad effect %r: %s' % (spec, ex)) from None
    raise ValidationError('unknown effect %r (named: %s; or reverb:N, bandpass:LO:HI, lowpass:HZ, '
                          'highpass:HZ, resonator:HZ:BW, gain:DB)' % (spec, ', '.join(NAMED_EFFECTS)))


def check_filter(kind: str, coefs: Sequence[float], extreme: Optional[bool] = None) -> None:
    """Raise ValidationError unless ``coefs`` make a usable engine post-filter.

    FIR / taps: finite coefficients, peak gain at most +60 dB (in extreme mode the 'ms.fir_gain_db'
    extreme limit, +120 dB). IIR (y[n] = c0 x[n] +
    sum c_k y[n-k], 0x636719a0): finite, c0 != 0 and every pole strictly inside the unit circle
    (radius < 0.9999); otherwise the output grows without bound and the engine clips it to
    full-scale noise."""
    try:
        c = np.asarray([float(v) for v in coefs], np.float64)
    except (TypeError, ValueError, OverflowError):
        raise ValidationError('%s filter coefficients must be numbers' % kind) from None
    if c.size == 0:
        raise ValidationError('%s filter has no coefficients' % kind)
    if not np.all(np.isfinite(c)):
        raise ValidationError('%s filter has NaN or infinite coefficients' % kind)
    if kind in ('fir', 'taps'):
        n = max(1024, 1 << int(np.ceil(np.log2(len(c) + 1))))
        peak = float(np.max(np.abs(np.fft.rfft(c, n))))
        top = limits.bounds('ms.fir_gain_db', extreme)[1]
        if peak > 10 ** (top / 20.0):
            raise ValidationError('%s filter gain %.0f dB is above the %+g dB limit' % (kind, 20 * math.log10(peak), top))
        return
    if kind == 'iir':
        if c[0] == 0:
            raise ValidationError('IIR filter has c0 = 0 (it outputs silence)')
        if len(c) > 1:
            poles = np.roots(np.concatenate([[1.0], -c[1:]]))
            r = float(np.max(np.abs(poles))) if len(poles) else 0.0
            if r >= 0.9999:
                raise ValidationError('IIR filter is unstable (pole radius %.4f >= 1): it would blow up to '
                                      'full-scale noise' % r)


def _iir_to_fir(c: Sequence[float], n: int = 256) -> np.ndarray:
    """Truncated impulse response of the engine IIR y = c0 x + sum c_k y[n-k]."""
    h = np.zeros(n)
    for i in range(n):
        acc = c[0] if i == 0 else 0.0
        for k in range(1, len(c)):
            if i - k >= 0:
                acc += c[k] * h[i - k]
        h[i] = acc
    return h


def variant_effects(items: Iterable[Union[str, dict]], sample_rate: int = 22050,
                    extreme: Optional[bool] = None) -> List[dict]:
    """Expand effect specs (names, 'reverb:N', raw header.effect dicts) into one engine-valid
    record list.

    The engine keeps one post-filter: an FIR record clears the IIR flag and vice versa
    (0x636819e6), so all FIR parts are combined by convolution and all IIR parts by multiplying
    their denominators (both exact); an IIR mixed with FIRs is converted to its 256-tap impulse
    response (approximate). At most one reverb preset; whisper and monotone are flags. ``extreme``
    as in :func:`named_effect` / :func:`check_filter`."""
    effs: List[dict] = []
    for it in items:
        if isinstance(it, str):
            effs += named_effect(it, sample_rate, extreme)
        elif isinstance(it, dict):
            e = dict(it)
            if 'stage' not in e:
                try:
                    e = hdr.effect(e.pop('kind'), **e)
                except (KeyError, TypeError, ValueError, OverflowError) as ex:
                    raise ValidationError('bad effect %r: %s' % (it, ex)) from None
            effs.append(e)
        else:
            raise ValidationError('effect must be a name or an effect dict, not %r' % (it,))
    for e in effs:
        if e.get('kind') in ('fir', 'iir', 'taps') and 'coefs' in e:
            check_filter(e['kind'], e['coefs'], extreme)
    firs = [np.asarray(e['coefs'], np.float64) for e in effs if e.get('kind') == 'fir']
    iirs = [list(e['coefs']) for e in effs if e.get('kind') == 'iir']
    reverbs = [e for e in effs if e.get('kind') == 'reverb']
    if len(reverbs) > 1:
        raise ValidationError('only one reverb preset per variant (got %d)' % len(reverbs))
    out: List[dict] = []
    if any(e.get('kind') == 'whisper' for e in effs):
        out.append(next(e for e in effs if e.get('kind') == 'whisper'))
    if iirs and firs:
        log.info('variant mixes FIR and IIR: the IIR is converted to a 256-tap FIR')
        firs += [_iir_to_fir(c) for c in iirs]
        iirs = []
    if firs:
        h = firs[0]
        for g in firs[1:]:
            h = np.convolve(h, g)
        check_filter('fir', h, extreme)
        out.append(hdr.effect('fir', coefs=h))
    elif iirs:
        c0, den = 1.0, np.array([1.0])
        for c in iirs:
            c0 *= c[0]
            den = np.convolve(den, np.concatenate([[1.0], -np.asarray(c[1:], np.float64)]))
        out.append(hdr.effect('iir', coefs=[c0] + list(-den[1:])))
    out += reverbs
    out += [e for e in effs if e.get('kind') in ('monotone', 'taps', 'unknown')]
    return out


# --------------------------------------------------------------------------------------------
# apply
# --------------------------------------------------------------------------------------------
def _auto_period_scale(ratio: float) -> float:
    return 1.0 / ratio if not 0.75 <= ratio <= 1.0 / 0.75 else 1.0


def apply_design(voice, design: VoiceDesign, return_report: bool = False, extreme: Optional[bool] = None):
    """A NEW voice (clone with a fresh GUID) with ``design`` applied; the input is not modified.

    Order: identity, stored periods, LSF warp, bandwidth, excitation EQ/tilt, breathiness,
    roughness, Senone durations (limits computed on the new periods), loudness, header pitch and
    rate labels, inherited and new variants. With ``return_report`` returns (voice, report) where
    the report lists what each step did (clamped units, compensation gains, ...). Raises
    ValidationError for designs outside the hard limits or results the engine would reject.

    ``extreme`` (None = the switch of :mod:`voiceforge.limits`, or the design's own record) accepts the
    extreme ranges; the report then has ``'extreme': True`` and ``'tier'`` (the worst tier of the
    design's values, 'unstable' when stored periods reach 1024 samples)."""
    ext = _extreme_for(design, extreme)
    problems = [m for m in validate_design(design, voice.inventory.sample_rate, extreme=ext) if m.startswith('error')]
    if problems:
        raise ValidationError('invalid voice design: %s' % problems[0], problems)
    rep: Dict[str, Any] = {'base': voice.name, 'base_guid': voice.guid}
    old_pitch = float(voice.base_pitch_hz or 100)
    v = voice.clone(name=design.name or '%s Design' % voice.name, new_guid=True)
    if not design.keep_variants:
        v.variants, v.embedded_variants = [], []
    for k in ('speaker', 'style'):
        if getattr(design, k) is not None:
            setattr(v, k, getattr(design, k))
    if design.gender is not None:
        v.gender = design.gender
    if design.age is not None:
        v.age = int(design.age)
    inv = v.inventory
    sr = inv.sample_rate
    target = (design.base_pitch_hz if design.base_pitch_hz is not None else old_pitch) * design.pitch_scale
    ratio = target / old_pitch
    ps = design.period_scale if design.period_scale is not None else _auto_period_scale(ratio)
    rep['pitch'] = {'old_hz': old_pitch, 'new_hz': round(target), 'period_scale': ps}
    if ps != 1.0:
        rep['periods'] = rescale_periods(inv, ps)
    lsf_edit = design.formant_shift != 1.0 or bool(design.formant_warp) or design.bandwidth_scale != 1.0
    if lsf_edit and design.level_compensation:
        before = _frame_powers(inv, average_excitation_power(inv))
    if design.formant_shift != 1.0 or design.formant_warp:
        xs, ys = formant_warp_knots(design.formant_shift, design.formant_warp, sr)
        if design.formant_method == 'lsf':
            r = warp_lsf_codebooks(inv, xs, ys)
        else:
            r = warp_envelopes(inv, xs, ys)
        rep['formant_warp'] = dict(r, method=design.formant_method,
                                   knots_hz=[[float(a * sr), float(b * sr)] for a, b in zip(xs, ys)])
    if design.bandwidth_scale != 1.0:
        rep['bandwidth'] = scale_lsf_bandwidth(inv, design.bandwidth_scale)
    if lsf_edit and design.level_compensation:
        rep['lsf_level'] = _compensate_filter_gain(inv, before, average_excitation_power(inv))
    if design.tilt_db_per_oct or design.excitation_eq:
        G = excitation_gain_curve(design.tilt_db_per_oct, design.excitation_eq, inv.fft_size, sr)
        rep['excitation_eq'] = apply_excitation_gains(inv, G, design.level_compensation)
    if design.breathiness > 0:
        rep['breathiness'] = add_breathiness(inv, design.breathiness, design.seed)
    if design.roughness > 0:
        rep['roughness'] = add_roughness(inv, design.roughness, design.seed)
    if design.speed_scale != 1.0 or design.duration_scale_by_class:
        rep['durations'] = scale_durations(v, design.speed_scale, design.duration_scale_by_class)
        eff = rep['durations']['mean_scale']
        v.base_speed_wpm = max(30, min(0xFFFE, int(round(v.base_speed_wpm / eff))))
    if design.loudness_db:
        rep['loudness'] = scale_loudness(v, design.loudness_db)
    if round(target) != voice.base_pitch_hz:
        v.base_pitch_hz = int(round(target))
        for var in v.variants + v.embedded_variants:
            p = var.get('base_pitch_hz')
            if p not in (None, 0xFFFF):
                var['base_pitch_hz'] = max(1, min(0xFFFE, int(round(p * ratio))))
    # Variants inherit unset fields from the .cfg VcHeader, not from the voice (MergeCfg). Sam's
    # stock .cfg header carries Mike's 113 Hz / 170 wpm (stock "Sam Whisper" is pitched above Sam),
    # so the designed voice's pitch and rate labels are written there too: every variant then
    # speaks at the designed pitch unless it overrides it.
    if v.cfg_header is not None:
        rep['cfg_header'] = {'base_pitch_hz': [v.cfg_header.get('base_pitch_hz'), v.base_pitch_hz],
                             'base_speed_wpm': [v.cfg_header.get('base_speed_wpm'), v.base_speed_wpm]}
        v.cfg_header['base_pitch_hz'] = v.base_pitch_hz
        v.cfg_header['base_speed_wpm'] = v.base_speed_wpm
    for spec in design.variants:
        spec = dict(spec)
        name = (spec.pop('name', None) or '{name} %s' % ' '.join(
            str(e) for e in spec.get('effects', []) if isinstance(e, str))).replace('{name}', v.name)
        effects = variant_effects(spec.pop('effects', []) or [], sr, extreme=ext)
        over: Dict[str, Any] = {}
        pscale = spec.pop('pitch_scale', None)
        bp = spec.pop('base_pitch_hz', None)
        if bp is not None or pscale:
            over['base_pitch_hz'] = int(round((bp or v.base_pitch_hz) * (pscale or 1.0)))
        if spec.get('base_speed_wpm') is not None:
            over['base_speed_wpm'] = int(spec.pop('base_speed_wpm'))
        spec.pop('base_speed_wpm', None)
        for k in ('gender', 'age'):
            if spec.get(k) is not None:
                over[k] = hdr.gender_code(spec.pop(k)) if k == 'gender' else int(spec.pop(k))
            spec.pop(k, None)
        hidden = bool(spec.pop('hidden', False))
        v.add_variant(name, effects, chr_tag=spec.pop('chr_tag', ''), hidden=hidden,
                      embedded=bool(spec.pop('embedded', False)), **over)
        if spec:
            raise ValidationError('unknown variant field(s): %s' % ', '.join(sorted(spec)))
    errs = v.validate(strict=False)
    if errs:
        raise ValidationError('designed voice is invalid: %s' % errs[0], errs)
    long_frames = sum(int(np.count_nonzero(u.period >= LONG_PERIOD)) for u in inv.units if u is not None)
    if long_frames:
        msg = ('%d voiced frames now have stored periods of %d samples or more (F0 <= %.1f Hz). For such '
               'periods msttssyn.dll reads past its 512-entry fade table, so the engine output of the lowest '
               'notes is not deterministic (docs/formats/ms-dsp.md, period mapping); raise pitch_scale or '
               'set period_scale closer to 1' % (long_frames, LONG_PERIOD, sr / LONG_PERIOD))
        rep.setdefault('warnings', []).append(msg)
        log.warning('%s', msg)
    # the instability of long periods is judged on this voice (the rescaled inventory), exactly as the rule
    # ms.long_periods does with tier_context(voice, design); the rule's no-voice default (Sam) is not used here
    found = [f for f in limits.assess('ms', _design_values(design), extreme=True) if f.key != 'ms.long_periods']
    tier = limits.worst([f.tier for f in found] + (['unstable'] if long_frames else []))
    uses_ext = design_uses_extreme(design)
    if uses_ext or limits.rank(tier) >= limits.rank('extreme'):
        rep['extreme'] = uses_ext
        rep['tier'] = tier
    rep['name'], rep['guid'] = v.name, v.guid
    log.info('designed %s %s from %s', v.name, v.guid, voice.name)
    return (v, rep) if return_report else v
