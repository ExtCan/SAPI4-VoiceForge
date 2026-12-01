"""Offline prosody for the Microsoft voices: words -> engine-style synthesis segments.

The engine's front end (0x63686614 / 0x63686905 / 0x63686c7d and the text analysis before it) hands
the segment builder 0x636871a4 one *record* per phone: name, duration factor ``d``, an F0 target
in Hz and a relative amplitude (notes/ms-dsp.md 3.2; ``sapi4render --dump-segments`` exposes them).
This module has two layers:

1. :func:`segments_from_records`: the segment builder itself, reproduced from the engine dumps
   (exact on every dumped utterance, see ``tests/test_ms_prosody.py``):

   * units from the CART lookup of the record stream (``'#'`` word boundaries, ``'SIL'`` pauses,
     AltUnits) - :meth:`voiceforge.ms.voice.MSVoice.phones_to_units`;
   * ``dur = f32(f32(rate * dur_mean_ms * d) * 0.001f)`` (Senone mean duration of the unit), a SIL
     record's ``d`` is its length in seconds (also times ``rate``);
   * 2-point contours ``t = [0, 1]``: F0 from the previous phone's target to this phone's target,
     both truncated to ``short`` (0x6368754c); amplitude from the previous unit's default
     ``sqrt(exp(e1 - e2))`` to this unit's (0x6368733d), times volume; the first phone after a
     silence is flat at its own values.

2. :func:`plan`: a model of the front end's prosody decisions, *calibrated on engine dumps*
   (``data/prosody_model.json.gz``, :func:`fit`):

   * phrase breaks between words: punctuation and a decision tree over word statistics choose
     none / 1 ms / 10 ms / 20 ms / 150 ms pauses; every pause before a vowel-initial word gets an
     extra 15 ms (observed rule), utterances start with 15 ms and end with 15 + 360 ms;
   * duration factors: the final rhyme (last vowel to word end) of a word before a 150 ms pause
     is lengthened x1.2, before the end of a sentence x1.3, everything else 1.0 (the only values the
     engine uses); durations are the Senone means times the rate factor; a segment never asks for
     more than the back end can realise (voiced frames <= 3x, unvoiced <= 2x, 0x636710da);
   * F0 targets: gradient-boosted regression trees (150 x depth 6) over phrase position, accent /
     stress position, word frequency and sentence type predict semitones on Sam's 100 Hz scale; the voice's
     ``base_pitch_hz`` (times ``pitch``) scales it the way the engine does (quarter-semitone
     steps, rounded up), clamped to [base/2, 2*base]. RoboSoft-style monotone variants (CFG type 5)
     replace every target with the variant's base pitch;
   * amplitude: the engine's default ``sqrt(exp(e1 - e2))`` per unit, times ``volume``.

``rate`` is a speaking-rate factor (2.0 = twice as fast), ``pitch`` a factor on the base pitch,
``volume`` a linear amplitude factor (1.0 = the engine's full volume 0xFFFF). As in the engine
(``SpeedSet`` / ``PitchSet``), a rate outside 30 words/min .. 3x base or a pitch outside
base/2 .. 2x base is ignored, not clamped (:func:`attribute_request`).

Fit quality (calibrated on 1,000 engine-rendered sentences, measured on 200 held-out ones, given the
engine's phones): phrase-break accuracy 89%, F0 RMSE 1.27 semitones, duration MAE 2.4 ms per segment
(Sam; 1.1-1.3 ms Mary/Mike), unit agreement 95.7%. From text through :mod:`.frontend`: unit
agreement 93%, F0 RMSE 1.3 st, utterance length within 2-4%.
"""
from __future__ import annotations

import functools
import gzip
import json
import logging
import math
import os
from array import array
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ..errors import FormatError
from .frontend import DATA_DIR, VOWELS, Word, lexicon
from .synth import Segment

log = logging.getLogger('voiceforge.ms.prosody')

__all__ = ['plan', 'plan_records', 'segments_from_records', 'Record', 'pitch_factor', 'speed_factor',
           'default_amp', 'fit', 'model', 'Tree', 'Boosted', 'split_utterances', 'evaluate', 'PAUSES',
           'predict_breaks', 'junction_class', 'attribute_bases', 'attribute_request', 'pitch_limits',
           'speed_limits']

SAM_BASE_HZ = 100.0
SAM_BASE_WPM = 150.0          # stock Sam's base speed (fallback when a header has 0)
MIN_SPEED_WPM = 30            # SpeedSet's lower bound (0x63687d4b)
EDGE_PAUSE = 0.015            # SIL at the start and before the final pause of an utterance
END_PAUSE = 0.36              # SIL after a sentence
VOWEL_ONSET_PAUSE = 0.015     # extra SIL before a vowel-initial word after any pause
PAUSES = {0: None, 1: 0.001, 2: 0.01, 3: 0.02, 4: 0.15}     # junction class -> SIL seconds
J_START, J_END = 5, 6
FINAL_RHYME = {4: 1.2, J_END: 1.3}                          # junction after the word -> d
VOICED_STRETCH, UNVOICED_STRETCH = 3.0, 2.0                 # 0x636710da repetition limits
_MS = 0.0010000000474974513                                 # f32(0.001)
_PUNCT_CODE = {'': 0, ',': 1, ';': 2, ':': 3, '.': 4, '?': 5, '!': 6, '-': 1}
_SOURCE_CODE = {'number': 1, 'spell': 2, 'abbrev': 3, 'symbol': 3}
_LIQ = frozenset('L R W Y'.split())
_NAS = frozenset('M N NG'.split())
_VOICED = frozenset('B D G V DH Z ZH JH DX'.split())


def _f32(x: float) -> float:
    return array('f', (x,))[0]


# =============================================================================================
# engine scales
# =============================================================================================
def pitch_factor(base_hz: float) -> float:
    """Factor the engine applies to its F0 targets (designed on a 100 Hz scale) for a base pitch:
    ``2 ** (ceil(48 * log2(base / 100)) / 48)`` - quarter-semitone steps, rounded up (measured:
    Mary 169 Hz -> 1.70626, Mike 113 Hz -> 1.13879, Sam at 150 / 60 Hz -> 1.52010 / 0.60325)."""
    if base_hz <= 0:
        raise ValueError('base pitch must be positive')
    return 2.0 ** (math.ceil(48.0 * math.log2(base_hz / SAM_BASE_HZ) - 1e-9) / 48.0)


def speed_factor(rate: float) -> Tuple[float, float, bool]:
    """(duration scale, extra pause per word junction in s, insert junction pauses) for a rate
    factor (requested words/min over the voice's base words/min), as measured on the engine:
    above 2/3 the durations scale by 1/rate; slower, the phone durations stretch at most to
    ``2.75 - 1.875*rate`` (2.0 at 0.4) and the rest goes into pauses between all words."""
    if rate <= 0:
        raise ValueError('rate must be positive')
    if rate > 2.0 / 3.0 + 1e-9:
        return _f32(1.0 / rate), 0.0, False          # engine: f32(base_wpm / wpm), exact
    used = _f32(min(2.0, 2.75 - 1.875 * rate))
    return used, max(0.0, 11.0 / 30.0 * (1.0 / rate - used)), True


def attribute_bases(voice: Any, variant: Any = None) -> Tuple[float, float]:
    """(base pitch in Hz, base speed in words/min) of ``voice``, or of its CFG ``variant`` where
    the variant overrides them (header 0x8D8 / 0x8D6, 0xFFFF = inherit; ms-header.md 3.2)."""
    var, _ = _variant_fields(voice, variant)
    hz = float(getattr(voice, 'base_pitch_hz', 0) or SAM_BASE_HZ)
    wpm = float(getattr(voice, 'base_speed_wpm', 0) or SAM_BASE_WPM)
    if var:
        if 0 < int(var.get('base_pitch_hz') or 0) < 0xFFFF:
            hz = float(var['base_pitch_hz'])
        if 0 < int(var.get('base_speed_wpm') or 0) < 0xFFFF:
            wpm = float(var['base_speed_wpm'])
    return hz, wpm


def pitch_limits(base_hz: float) -> Tuple[int, int]:
    """Pitch range ``PitchSet`` accepts for a base pitch: ``ftol(base*0.5) .. 2*base`` Hz
    (0x636836b8; Mike 113 Hz -> 56..226)."""
    b = int(base_hz)
    return int(b * 0.5), 2 * b


def speed_limits(base_wpm: float) -> Tuple[int, int]:
    """Speed range ``SpeedSet`` accepts for a base speed: ``30 .. 3*base`` words/min (0x63687d4b)."""
    return MIN_SPEED_WPM, 3 * int(base_wpm)


def attribute_request(voice: Any, rate: float = 1.0, pitch: float = 1.0, variant: Any = None,
                      bases: Optional[Tuple[float, float]] = None) -> Tuple[float, float, List[str]]:
    """The rate and pitch factors the engine really uses for a request, plus notes.

    The engine takes whole words/min and Hz: ``round(base * factor)``. ``SpeedSet`` and ``PitchSet``
    refuse a value outside :func:`speed_limits` / :func:`pitch_limits` (E_UNEXPECTED) and *keep the
    current setting*, i.e. the default. They do not clamp it. This function applies the same rule:
    an accepted request becomes ``value / base`` and a refused one becomes 1.0 with a note.
    ``bases``: (Hz, words/min) to check against (default :func:`attribute_bases`)."""
    hz0, wpm0 = bases if bases is not None else attribute_bases(voice, variant)
    notes: List[str] = []

    def one(f: float, base: float, lim: Tuple[int, int], what: str, unit: str) -> float:
        if f == 1.0:
            return 1.0
        x = base * f
        val = int(round(x)) if math.isfinite(x) and x < 2.0 ** 31 else None
        if val is not None and lim[0] <= val <= lim[1]:
            return val / base
        shown = ('%d %s' % (val, unit)) if val is not None else 'the request'
        notes.append('%s %g ignored: %s is outside the engine\'s %d..%d %s (it keeps the default %g)'
                     % (what, f, shown, lim[0], lim[1], unit, base))
        return 1.0
    r = one(float(rate), wpm0, speed_limits(wpm0), 'rate', 'words/min')
    p = one(float(pitch), hz0, pitch_limits(hz0), 'pitch', 'Hz')
    return r, p, notes


def default_amp(rec: Any) -> float:
    """The engine's default amplitude of a unit: ``sqrt(exp(e1 - e2))`` of its Senone record
    (loader 0x63685682 stores ``exp`` as float32; builder 0x6368733d..0x6368735b)."""
    return _f32(math.sqrt(_f32(math.exp(float(rec.e1) - float(rec.e2)))))


# =============================================================================================
# layer 1: records -> segments (the segment builder 0x636871a4)
# =============================================================================================
@dataclass
class Record:
    """One front-end record: ``name`` (phone, 'SIL' or '#'), duration factor ``d`` (for SIL the
    length in seconds) and F0 target in Hz (None for SIL / '#')."""
    name: str
    d: float = 1.0
    f0: Optional[float] = None


def segments_from_records(voice: Any, records: Sequence[Any], rate: float = 1.0, volume: float = 1.0,
                          use_altunits: bool = True) -> List[Segment]:
    """Build the synthesis segments of one utterance from front-end records exactly like
    0x636871a4 (see the module docstring). ``records``: :class:`Record` objects, dicts with
    ``name``/``d``/``f0`` (an engine dump's utterance records), or tuples. Control records
    (names starting with a backslash) count as word boundaries. ``rate`` is the engine's
    duration multiplier (voice+0x280: 1.0 at the voice's base speed), ``volume`` a linear factor."""
    recs: List[Record] = []
    for r in records:
        if isinstance(r, Record):
            recs.append(r)
        elif isinstance(r, dict):
            f0 = r.get('f0')
            if isinstance(f0, (list, tuple)):
                f0 = f0[0] if f0 else None
            recs.append(Record(r['name'], _f32(float(r.get('d', 1.0) or 0.0)), f0))
        else:
            r = Record(*r)
            recs.append(Record(r.name, _f32(float(r.d or 0.0)), r.f0))
    toks = ['\\' if r.name.startswith('\\') else r.name for r in recs]
    phone_recs = [r for r in recs if r.name not in ('#',) and not r.name.startswith('\\')]
    units = voice.phones_to_units(toks, use_altunits=use_altunits)
    if len(units) != len(phone_recs):
        # AltUnits can merge or insert phones; pair the records by position as the engine does
        log.debug('AltUnits changed the segment count %d -> %d', len(phone_recs), len(units))
    segs: List[Segment] = []
    prev_f0: Optional[int] = None
    prev_amp: Optional[float] = None
    vol = float(volume)
    sen_by = voice.senones.by_phone()
    for k, u in enumerate(units):
        rec = phone_recs[min(k, len(phone_recs) - 1)] if phone_recs else Record(u['phone'])
        if u['unit'] == 0:
            dur = _f32(rec.d * rate)
            pf = prev_f0 if prev_f0 is not None else 0
            pa = prev_amp if prev_amp is not None else 0.0
            segs.append(Segment(0, dur, [0.0, 1.0], [pf, pf], [pa, pa], 'SIL'))
            prev_f0 = prev_amp = None
            continue
        if u['unit'] is None:
            log.warning('phone %r has no unit in this voice; skipped', u['phone'])
            continue
        unit = int(u['unit'])
        sen = None
        if u.get('senone') is not None and u['senone'] >= 0:
            sen = sen_by.get(u['phone'], {}).get(u['senone'])     # AltUnits keep the looked-up record
        if sen is None:
            sen = voice.senone_of(unit)
        dm = u.get('dur_mean_ms')
        if dm is None:
            dm = sen.dur_mean if sen is not None else 80.0
        amp = default_amp(sen) if sen is not None else 1.0
        if vol != 1.0:
            amp = _f32(amp * vol)
        dur = _f32(_f32(rate * float(dm) * rec.d) * _MS)       # f32(f32(dm*d) * 0.001f), exact
        f0 = int(rec.f0) if rec.f0 is not None and math.isfinite(rec.f0) else (prev_f0 or 100)
        f0 = max(-32768, min(32767, f0))
        if prev_f0 is None:
            segs.append(Segment(unit, dur, [0.0, 1.0], [f0, f0], [amp, amp], u['phone']))
        else:
            segs.append(Segment(unit, dur, [0.0, 1.0], [prev_f0, f0], [prev_amp, amp], u['phone']))
        prev_f0, prev_amp = f0, amp
    return segs


# =============================================================================================
# CART (numpy): regression / classification trees used by the calibrated model
# =============================================================================================
class Tree:
    """Binary decision tree: ``feat[i] < 0`` marks a leaf with ``value[i]``; otherwise go left
    when ``x[feat] <= thr``."""

    def __init__(self, feat: Sequence[int], thr: Sequence[float], left: Sequence[int], right: Sequence[int],
                 value: Sequence[float]):
        self.feat = np.asarray(feat, np.int32)
        self.thr = np.asarray(thr, np.float64)
        self.left = np.asarray(left, np.int32)
        self.right = np.asarray(right, np.int32)
        self.value = np.asarray(value, np.float64)

    def predict(self, X: np.ndarray) -> np.ndarray:
        X = np.atleast_2d(np.asarray(X, np.float64))
        node = np.zeros(len(X), np.int64)
        active = self.feat[node] >= 0
        while active.any():
            idx = np.nonzero(active)[0]
            n = node[idx]
            go_left = X[idx, self.feat[n]] <= self.thr[n]
            node[idx] = np.where(go_left, self.left[n], self.right[n])
            active = self.feat[node] >= 0
        return self.value[node]

    def to_json(self) -> dict:
        return {'feat': self.feat.tolist(), 'thr': [round(float(v), 6) for v in self.thr],
                'left': self.left.tolist(), 'right': self.right.tolist(),
                'value': [round(float(v), 5) for v in self.value]}

    @classmethod
    def from_json(cls, d: dict) -> 'Tree':
        return cls(d['feat'], d['thr'], d['left'], d['right'], d['value'])

    @property
    def n_leaves(self) -> int:
        return int(np.sum(self.feat < 0))

    @classmethod
    def fit(cls, X: np.ndarray, y: np.ndarray, max_depth: int = 12, min_leaf: int = 20,
            classes: Optional[int] = None, min_gain: float = 1e-9) -> 'Tree':
        """Greedy CART: squared error (regression) or Gini impurity (``classes`` = number of
        integer classes). Leaves store the mean / the majority class."""
        X = np.asarray(X, np.float64)
        y = np.asarray(y, np.float64)
        feat: List[int] = []
        thr: List[float] = []
        left: List[int] = []
        right: List[int] = []
        value: List[float] = []
        onehot = np.eye(classes)[y.astype(int)] if classes else None

        def leaf_value(I: np.ndarray) -> float:
            if classes:
                return float(np.argmax(np.bincount(y[I].astype(int), minlength=classes)))
            return float(y[I].mean())

        def best_split(I: np.ndarray) -> Optional[Tuple[float, int, float]]:
            n = len(I)
            best: Optional[Tuple[float, int, float]] = None
            if classes:
                tot = onehot[I].sum(0)
                parent = n - (tot ** 2).sum() / n
            else:
                yy = y[I]
                parent = float(((yy - yy.mean()) ** 2).sum())
            for j in range(X.shape[1]):
                xs = X[I, j]
                o = np.argsort(xs, kind='stable')
                xs = xs[o]
                k = np.arange(1, n)
                ok = (xs[1:] > xs[:-1]) & (k >= min_leaf) & (n - k >= min_leaf)
                if not ok.any():
                    continue
                if classes:
                    c = np.cumsum(onehot[I][o], 0)[:-1]
                    nl = k[:, None].astype(np.float64)
                    gl = nl[:, 0] - (c ** 2).sum(1) / nl[:, 0]
                    cr = tot - c
                    nr = n - k
                    gr = nr - (cr ** 2).sum(1) / nr
                    cost = gl + gr
                else:
                    ys = y[I][o]
                    cs = np.cumsum(ys)[:-1]
                    cs2 = np.cumsum(ys * ys)[:-1]
                    ts, ts2 = cs[-1] + ys[-1], cs2[-1] + ys[-1] ** 2
                    sl = cs2 - cs ** 2 / k
                    sr = (ts2 - cs2) - (ts - cs) ** 2 / (n - k)
                    cost = sl + sr
                cost = np.where(ok, cost, np.inf)
                m = int(np.argmin(cost))
                if np.isfinite(cost[m]) and (best is None or cost[m] < best[0]):
                    best = (float(cost[m]), j, float((xs[m] + xs[m + 1]) / 2.0))
            if best is None or parent - best[0] <= min_gain * max(1.0, parent):
                return None
            return best

        stack: List[Tuple[np.ndarray, int, int]] = [(np.arange(len(y)), 0, -1)]
        # iterative build; children indices patched once created
        pending: List[Tuple[int, str]] = []
        while stack:
            I, depth, parent_slot = stack.pop()
            idx = len(feat)
            feat.append(-1)
            thr.append(0.0)
            left.append(-1)
            right.append(-1)
            value.append(leaf_value(I))
            if parent_slot >= 0:
                p, side = pending[parent_slot]
                if side == 'L':
                    left[p] = idx
                else:
                    right[p] = idx
            if depth >= max_depth or len(I) < 2 * min_leaf:
                continue
            sp = best_split(I)
            if sp is None:
                continue
            _, j, t = sp
            feat[idx] = j
            thr[idx] = t
            mask = X[I, j] <= t
            pending.append((idx, 'R'))
            stack.append((I[~mask], depth + 1, len(pending) - 1))
            pending.append((idx, 'L'))
            stack.append((I[mask], depth + 1, len(pending) - 1))
        return cls(feat, thr, left, right, value)


class Boosted:
    """Gradient-boosted regression trees: ``base + lr * sum(tree.predict(X))``."""

    def __init__(self, base: float, lr: float, trees: Sequence[Tree]):
        self.base, self.lr, self.trees = float(base), float(lr), list(trees)

    def predict(self, X: np.ndarray) -> np.ndarray:
        X = np.atleast_2d(np.asarray(X, np.float64))
        out = np.full(len(X), self.base)
        for t in self.trees:
            out += self.lr * t.predict(X)
        return out

    def to_json(self) -> dict:
        return {'base': round(self.base, 6), 'lr': self.lr, 'trees': [t.to_json() for t in self.trees]}

    @classmethod
    def from_json(cls, d: dict) -> 'Boosted':
        return cls(d['base'], d['lr'], [Tree.from_json(t) for t in d['trees']])

    @classmethod
    def fit(cls, X: np.ndarray, y: np.ndarray, n_trees: int = 150, max_depth: int = 6, min_leaf: int = 20,
            lr: float = 0.1) -> 'Boosted':
        y = np.asarray(y, np.float64)
        base = float(y.mean())
        f = np.full(len(y), base)
        trees = []
        for _ in range(n_trees):
            t = Tree.fit(X, y - f, max_depth, min_leaf)
            f += lr * t.predict(X)
            trees.append(t)
        return cls(base, lr, trees)


# =============================================================================================
# features
# =============================================================================================
def _rank_log(w: Word, ranks: Dict[str, int]) -> float:
    if w.source in _SOURCE_CODE:
        return 15.0
    r = ranks.get(w.text.lower())
    return math.log2(r + 1.0) if r is not None else 15.0


def _phone_class(p: str) -> int:
    b = p.rstrip('01')
    if b in VOWELS:
        return 0
    if b in _LIQ:
        return 1
    if b in _NAS:
        return 2
    if b in _VOICED:
        return 3
    return 4


def _is_vowel(p: str) -> bool:
    return p[-1:] in ('0', '1') and p[:-1] in VOWELS


def _break_features(words: Sequence[Word], i: int, since: int, since_ph: int, ranks: Dict[str, int]) -> List[float]:
    """Features of the junction before word ``i`` (1 <= i < len(words))."""
    a, b = words[i - 1], words[i]
    rk = [_rank_log(w, ranks) for w in words]
    nsyl = lambda w: float(sum(1 for p in w.phones if _is_vowel(p)))   # noqa: E731
    return [float(_PUNCT_CODE.get(a.punct, 0)), rk[i - 1], rk[i], nsyl(a), nsyl(b), float(since),
            float(len(words) - i), float(i), float(a.token >= 0 and a.token == b.token),
            float(_SOURCE_CODE.get(a.source, 0)), float(_SOURCE_CODE.get(b.source, 0)),
            rk[i + 1] if i + 1 < len(words) else 16.0, rk[i - 2] if i >= 2 else 16.0, float(since_ph),
            float(b.phones[0][-1:] in '01') if b.phones else 0.0]


BREAK_FEATURES = ('punct_before', 'rank_prev', 'rank_next', 'nsyl_prev', 'nsyl_next', 'words_since_break',
                  'words_to_end', 'index', 'same_token', 'source_prev', 'source_next', 'rank_next2',
                  'rank_prev2', 'phones_since_break', 'next_vowel_initial')

F0_FEATURES = ('utt_type', 'n_words', 'w_idx', 'w_rev', 'phr_idx', 'phr_rev', 'w_idx_phr', 'w_rev_phr',
               'next_j', 'prev_j', 'rank', 'nsyl', 'cont_before_phr', 'cont_after_phr', 'str_before_phr',
               'str_after_phr', 'vowel', 'stress', 'pclass', 'ph_idx', 'ph_rev', 'syl_rel', 'dist_stress',
               'final_rhyme', 'ph_idx_phr', 'ph_rev_phr', 'ph_pos_utt', 'syl_idx', 'phr_final_word',
               'rank_next', 'rank_prev', 'str_before_utt', 'str_after_utt', 'punct')


def _f0_features(words: Sequence[Word], junc: Sequence[int], ranks: Dict[str, int]) -> np.ndarray:
    """Per-phone features of one utterance; ``junc[i]`` is the junction class before word i
    (junc[0] = J_START) and ``junc[len(words)] = J_END``."""
    n = len(words)
    end_p = words[-1].punct if words else ''
    utt_type = {'?': 1.0, '!': 2.0}.get(end_p, 0.0)
    rk = [_rank_log(w, ranks) for w in words]
    phr = []
    p = 0
    for i in range(n):
        if i and junc[i] != 0:
            p += 1
        phr.append(p)
    nphr = phr[-1] + 1 if n else 0
    # per-phrase bookkeeping
    rows: List[List[float]] = []
    allph = [(i, k, ph) for i, w in enumerate(words) for k, ph in enumerate(w.phones)]
    nph = len(allph)
    stress_flags = [1 if (_is_vowel(ph) and ph[-1] == '1') else 0 for _, _, ph in allph]
    cum_str = np.concatenate(([0], np.cumsum(stress_flags))) if nph else np.zeros(1)
    tot_str = int(cum_str[-1])
    phr_of_ph = [phr[i] for i, _, _ in allph]
    phr_start: Dict[int, int] = {}
    phr_end: Dict[int, int] = {}
    for g, pp in enumerate(phr_of_ph):
        phr_start.setdefault(pp, g)
        phr_end[pp] = g
    first_w: Dict[int, int] = {}
    last_w: Dict[int, int] = {}
    for j in range(n):
        first_w.setdefault(phr[j], j)
        last_w[phr[j]] = j
    wstart = {i: first_w[phr[i]] for i in range(n)}
    wend = {i: last_w[phr[i]] for i in range(n)}
    content = [1 if r >= math.log2(101.0) else 0 for r in rk]
    ccum = np.concatenate(([0], np.cumsum(content))) if n else np.zeros(1)
    g = 0
    for i, w in enumerate(words):
        vidx = [k for k, ph in enumerate(w.phones) if _is_vowel(ph)]
        sidx = [k for k in vidx if w.phones[k][-1] == '1']
        s_syl = vidx.index(sidx[0]) if sidx else None
        lastv = vidx[-1] if vidx else 0
        cb = int(ccum[i] - ccum[wstart[i]])
        ca = int(ccum[wend[i] + 1] - ccum[i + 1])
        for k, ph in enumerate(w.phones):
            vb = sum(1 for v in vidx if v < k)
            if _is_vowel(ph):
                syl = vidx.index(k)
            elif any(v > k for v in vidx):
                syl = vb                        # onset of the next vowel
            else:
                syl = max(0, vb - 1)            # coda of the last vowel
            pp = phr[i]
            s0, s1 = phr_start[pp], phr_end[pp]
            rows.append([
                utt_type, float(n), float(i), float(n - 1 - i), float(pp), float(nphr - 1 - pp),
                float(i - wstart[i]), float(wend[i] - i), float(junc[i + 1]), float(junc[i]), rk[i],
                float(len(vidx)), float(cb), float(ca),
                float(cum_str[g] - cum_str[s0]), float(cum_str[s1 + 1] - cum_str[g + 1]),
                float(_is_vowel(ph)), float(ph[-1]) if _is_vowel(ph) else -1.0, float(_phone_class(ph)),
                float(k), float(len(w.phones) - 1 - k),
                float(syl - s_syl) if s_syl is not None else 9.0,
                float(max(-9, min(9, k - sidx[0]))) if sidx else 99.0,
                float(k >= lastv), float(g - s0), float(s1 - g), g / max(1.0, nph - 1.0),
                float(syl), float(wend[i] == i),
                rk[i + 1] if i + 1 < n else 16.0, rk[i - 1] if i else 16.0,
                float(cum_str[g]), float(tot_str - cum_str[g + 1]),
                float(_PUNCT_CODE.get(w.punct, 0))])
            g += 1
    return np.asarray(rows, np.float64).reshape(-1, len(F0_FEATURES))


# =============================================================================================
# the calibrated model
# =============================================================================================
@functools.lru_cache(maxsize=1)
def model() -> dict:
    """The calibrated prosody model (``data/prosody_model.json.gz``), cached."""
    path = os.path.join(DATA_DIR, 'prosody_model.json.gz')
    try:
        with gzip.open(path, 'rt', encoding='utf-8') as f:
            d = json.load(f)
    except OSError as e:
        raise FormatError('prosody model %s is missing (%s)' % (path, e)) from e
    if d.get('format') != 'voiceforge.prosody/1':
        raise FormatError('unknown prosody model format')
    return _ready(d)


def _ready(mdl: dict) -> dict:
    """Attach the decoded trees to a model dict (idempotent)."""
    if '_f0' not in mdl:
        mdl = dict(mdl, _f0=Boosted.from_json(mdl['f0_model']), _break=Tree.from_json(mdl['break_tree']))
    return mdl


def split_utterances(words: Sequence[Word]) -> List[List[Word]]:
    """Sentences: a word with '.', '?' or '!' ends an utterance (as the engine splits them)."""
    out: List[List[Word]] = [[]]
    for w in words:
        if not w.phones:
            continue
        out[-1].append(w)
        if w.punct in ('.', '?', '!'):
            out.append([])
    return [u for u in out if u]


def predict_breaks(words: Sequence[Word], mdl: Optional[dict] = None) -> List[int]:
    """Junction classes for one utterance: ``[J_START, j1, ..., j_{n-1}, J_END]``."""
    mdl = mdl if (mdl and '_break' in mdl) else (_ready(mdl) if mdl else model())
    ranks = lexicon().rank
    tree: Tree = mdl['_break']
    out = [J_START]
    since = 0
    since_ph = 0
    for i in range(1, len(words)):
        since += 1
        since_ph += len(words[i - 1].phones)
        p = words[i - 1].punct
        if p in (',', ';', ':'):
            j = 4
        else:
            j = int(tree.predict(np.array([_break_features(words, i, since, since_ph, ranks)]))[0])
            if j == 4 and not mdl.get('allow_unpunctuated_long', True):
                j = 1
        out.append(j)
        if j:
            since = since_ph = 0
    out.append(J_END)
    return out


def plan_records(words: Sequence[Word], base_hz: float = SAM_BASE_HZ, monotone: Optional[float] = None,
                 mdl: Optional[dict] = None, pause_scale: float = 1.0, word_pause: float = 0.0,
                 junction_pauses: bool = False) -> List[List[Record]]:
    """Front-end records (per utterance) for a word list: breaks, duration factors, F0 targets
    in Hz for a voice with base pitch ``base_hz`` (``monotone``: a fixed F0 instead)."""
    mdl = _ready(mdl) if mdl else model()
    ranks = lexicon().rank
    fac = pitch_factor(base_hz)
    lo, hi = base_hz / 2.0, base_hz * 2.0
    out: List[List[Record]] = []
    utts = split_utterances(words)
    juncs = [predict_breaks(u, mdl) for u in utts]
    feats = [_f0_features(u, j, ranks) for u, j in zip(utts, juncs)]
    allst = mdl['_f0'].predict(np.vstack(feats)) if feats and sum(len(x) for x in feats) else np.zeros(0)
    off = 0
    for utt, junc, X in zip(utts, juncs, feats):
        st = allst[off:off + len(X)]
        off += len(X)
        recs: List[Record] = [Record('#'), Record('SIL', (EDGE_PAUSE + word_pause) * pause_scale)]
        g = 0
        for i, w in enumerate(utt):
            j = junc[i]
            if i and (j or junction_pauses):
                sec = (PAUSES.get(j) or 0.0) + word_pause
                recs += [Record('#'), Record('SIL', sec * pause_scale)]
            if (i == 0 or j) and w.phones and _is_vowel(w.phones[0]):
                recs += [Record('#'), Record('SIL', VOWEL_ONSET_PAUSE * pause_scale)]
            recs.append(Record('#'))
            vidx = [k for k, ph in enumerate(w.phones) if _is_vowel(ph)]
            lastv = vidx[-1] if vidx else 0
            dfin = FINAL_RHYME.get(junc[i + 1], 1.0)
            for k, ph in enumerate(w.phones):
                if monotone is not None:
                    hz = float(monotone)
                else:
                    hz = SAM_BASE_HZ * 2.0 ** (float(st[g]) / 12.0) * fac
                    hz = min(hi, max(lo, hz))
                recs.append(Record(ph, dfin if k >= lastv else 1.0, hz))
                g += 1
        recs += [Record('#'), Record('SIL', (EDGE_PAUSE + word_pause) * pause_scale),
                 Record('#'), Record('SIL', (END_PAUSE + word_pause) * pause_scale), Record('#')]
        out.append(recs)
    return out


def _variant_fields(voice: Any, variant: Any) -> Tuple[Optional[dict], bool]:
    if variant is None:
        return None, False
    v = variant
    if not isinstance(v, dict):
        if isinstance(v, int):
            lst = list(getattr(voice, 'variants', [])) + list(getattr(voice, 'embedded_variants', []))
            v = lst[v - 1] if 1 <= v <= len(lst) else None
        else:
            try:
                v = voice.variant(str(v))
            except (KeyError, AttributeError):
                v = None
    if not v:
        return None, False
    mono = any(e.get('kind') == 'monotone' for e in v.get('effects') or [])
    return v, mono


def plan(voice: Any, words: Sequence[Word], rate: float = 1.0, pitch: float = 1.0, volume: float = 1.0,
         variant: Any = None, records: bool = False, prosody_model: Optional[dict] = None):
    """Segments for ``words`` (from :func:`voiceforge.ms.frontend.text_to_phones`) on ``voice``.

    ``rate``: speaking-rate factor (1.0 = the voice's base words/min, 2.0 = twice as fast);
    ``pitch``: factor on the base pitch; ``volume``: linear amplitude factor; ``variant``: a CFG
    variant (name / index / dict) whose base pitch / speed overrides and monotone flag apply (its
    audio effects are applied by :class:`voiceforge.ms.synth.Synthesizer`). With ``records`` the
    front-end records are returned too: ``(segments, records_per_utterance)``. ``prosody_model``:
    a model dict from :func:`fit` instead of the built-in one.

    Like the engine, a rate outside 30 words/min .. 3x the base speed or a pitch outside
    base/2 .. 2x base is ignored (logged; :func:`attribute_request`), and the accepted ones are
    rounded to whole words/min and Hz."""
    if not (rate > 0 and pitch > 0 and volume >= 0) or not all(map(math.isfinite, (rate, pitch, volume))):
        raise ValueError('rate and pitch must be positive and volume non-negative')
    var, mono = _variant_fields(voice, variant)
    base, _ = attribute_bases(voice, variant)
    rate, pitch, notes = attribute_request(voice, rate, pitch, variant)
    for n in notes:
        log.warning('%s', n)
    base *= pitch
    dscale, wpause, jp = speed_factor(rate)
    # SIL records hold unscaled seconds; the builder multiplies them by the rate (like the engine)
    recs = plan_records(words, base, base if mono else None, mdl=prosody_model,
                        word_pause=wpause / dscale if dscale else 0.0, junction_pauses=jp)
    segs: List[Segment] = []
    for r in recs:
        for s in segments_from_records(voice, r, rate=dscale, volume=volume):
            if s.unit:
                s.dur = _f32(min(s.dur, _max_dur(voice, s.unit)))
            segs.append(s)
    return (segs, recs) if records else segs


def _max_dur(voice: Any, unit: int) -> float:
    """Longest duration the back end can realise for a unit (voiced frames repeat <= 3x,
    unvoiced <= 2x, 0x636710da); longer requests would come out shorter anyway."""
    inv = getattr(voice, 'inventory', None)
    if inv is None or not 0 < unit < len(inv.units) or inv.units[unit] is None:
        return float('inf')
    per = inv.units[unit].period
    v = sum(int(p) for p in per if p > 0)
    uv = -sum(int(p) for p in per if p < 0)
    return (VOICED_STRETCH * v + UNVOICED_STRETCH * uv) / float(inv.sample_rate)


# =============================================================================================
# calibration (fit on engine dumps) and evaluation
# =============================================================================================
def junction_class(sils: Sequence[float]) -> int:
    """Class of the pause between two words from the SIL lengths the engine put there."""
    if not sils:
        return 0
    first = round(float(sils[0]), 4)
    for c, sec in PAUSES.items():
        if sec is not None and abs(first - sec) < 1e-4:
            return c
    return 4 if first > 0.05 else (1 if first < 0.005 else 2)


def fit(corpus: Sequence[dict], n_trees_f0: int = 150, max_depth_f0: int = 6, min_leaf_f0: int = 20,
        lr_f0: float = 0.1, max_depth_break: int = 10, min_leaf_break: int = 10,
        f0_on_predicted_breaks: bool = False) -> dict:
    """Fit the break classifier and the F0 regression tree on parsed engine dumps.

    Each corpus item: ``words`` (Word list of ONE utterance, punctuation on the words), ``junc``
    (SIL lengths before each word and after the last: len(words)+1 tuples) and ``f0`` (engine
    F0 targets per phone, Hz on Sam's 100 Hz scale). ``f0_on_predicted_breaks``: compute the F0
    features from the fitted break model's phrasing instead of the engine's (robust to break
    errors). Returns the JSON-able model."""
    ranks = lexicon().rank
    BX, By, FX, Fy = [], [], [], []
    for item in corpus:
        words = item['words']
        if not words:
            continue
        codes = [J_START] + [junction_class(j) for j in item['junc'][1:len(words)]] + [J_END]
        since = since_ph = 0
        for i in range(1, len(words)):
            since += 1
            since_ph += len(words[i - 1].phones)
            if words[i - 1].punct not in (',', ';', ':'):
                BX.append(_break_features(words, i, since, since_ph, ranks))
                By.append(codes[i])
            if codes[i]:
                since = since_ph = 0
    bt = Tree.fit(np.array(BX), np.array(By, np.float64), max_depth_break, min_leaf_break, classes=5)
    tmp = {'_break': bt}
    for item in corpus:
        words = item['words']
        if not words:
            continue
        codes = [J_START] + [junction_class(j) for j in item['junc'][1:len(words)]] + [J_END]
        if f0_on_predicted_breaks:
            codes = predict_breaks(words, tmp)
        X = _f0_features(words, codes, ranks)
        y = [12.0 * math.log2(max(1e-3, float(f)) / SAM_BASE_HZ) for fs in item['f0'] for f in fs]
        if len(y) != len(X):
            continue
        FX.append(X)
        Fy.extend(y)
    ft = Boosted.fit(np.vstack(FX), np.array(Fy), n_trees_f0, max_depth_f0, min_leaf_f0, lr_f0)
    return {'format': 'voiceforge.prosody/1', 'break_tree': bt.to_json(), 'f0_model': ft.to_json(),
            'break_features': list(BREAK_FEATURES), 'f0_features': list(F0_FEATURES),
            'n_utterances': len(corpus), 'n_phones': len(Fy), 'n_junctions': len(By)}


def evaluate(voice: Any, items: Sequence[dict], mdl: Optional[dict] = None) -> dict:
    """Fit quality on parsed engine dumps given the engine's own words/phones: break accuracy,
    F0 RMSE (semitones), duration MAE (ms, per segment) and unit agreement of :func:`plan`
    against the engine's segments (``items[i]['segs']``: engine segments
    ``[name, unit, dur, t, f0, amp, ...]``)."""
    mdl = mdl or model()
    mdl = _ready(mdl)
    ranks = lexicon().rank
    ok_b = n_b = 0
    se = []
    dur_err = []
    unit_ok = unit_n = 0
    base = float(getattr(voice, 'base_pitch_hz', 0) or SAM_BASE_HZ)
    fac = pitch_factor(base)
    for item in items:
        words = item['words']
        if not words:
            continue
        codes = [J_START] + [junction_class(j) for j in item['junc'][1:len(words)]] + [J_END]
        pred = predict_breaks(words, mdl)
        for a, b in zip(pred[1:-1], codes[1:-1]):
            n_b += 1
            ok_b += a == b
        X = _f0_features(words, pred, ranks)
        st = mdl['_f0'].predict(X)
        ref = [12.0 * math.log2(max(1e-3, float(f)) / (SAM_BASE_HZ * fac)) for fs in item['f0'] for f in fs]
        if len(ref) == len(st):
            se.extend((np.array(ref) - st) ** 2)
        segs = plan(voice, words, prosody_model=mdl)
        eng = [s for s in item.get('segs', [])]
        ep = [s for s in eng if s[1]]
        mp = [s for s in segs if s.unit]
        if len(ep) == len(mp):
            for a, b in zip(ep, mp):
                dur_err.append(abs(a[2] - b.dur) * 1000.0)
                unit_n += 1
                unit_ok += a[1] == b.unit
        tot_e = sum(s[2] for s in eng)
        tot_m = sum(s.dur for s in segs)
        item['_total'] = (tot_e, tot_m)
    return {'break_accuracy': ok_b / max(1, n_b), 'f0_rmse_semitones': float(np.sqrt(np.mean(se))) if se else None,
            'duration_mae_ms': float(np.mean(dur_err)) if dur_err else None,
            'unit_agreement': unit_ok / max(1, unit_n), 'n_segments': unit_n, 'n_junctions': n_b}
