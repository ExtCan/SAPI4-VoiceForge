"""Central registry of parameter limits and the "extreme values" mode (ARCHITECTURE.md section 16).

Every numeric parameter a user can set has a :class:`Limit` with a :class:`Range` of six numbers:

* ``rec_lo .. rec_hi`` -- the **recommended** range (sounds as intended);
* ``lo .. hi``         -- the **normal** range, what validators accept when extreme mode is off
  (unchanged from VoiceForge rounds 1 and 2);
* ``ext_lo .. ext_hi`` -- the **extreme** range, the widest values that still load and render in the
  original engine (found by experiment, see :attr:`Limit.evidence`); beyond it the output stops
  changing, the file cannot be written, or the engine always crashes.

Values are sorted into five tiers (:data:`TIERS`), worst last:

``'ok'``                   inside the recommended range;
``'outside-recommended'``  inside the normal range (may clip, buzz or sound broken);
``'extreme'``              outside the normal range: allowed only in extreme mode;
``'unstable'``             the original engine renders it non-deterministically (e.g. Microsoft voice
                           periods of 1024 samples or more read past a table, ms-dsp.md 6.4);
``'crash'``                known to crash the original engine, at least for some texts.

Crash-tier values are allowed for previews and WAV export only (a render runs in its own
``sapi4render`` process, so a crash ends just that render); :mod:`voiceforge.install` refuses to
install them unless ``confirm_crash=2`` (asked twice), because a crash inside MS Agent takes the whole
program down. Combinations that crash or are unstable are :class:`Rule`\\ s: TruVoice's F3-F2 gap
(``truvoice.f3_gap``: F3 against F2 and the consonant noise, derived from the crash site in the engine) and the
Microsoft long stored periods (``ms.long_periods``, which depend on the base voice). A rule has defaults for the
parameters a caller leaves out, so ``tier(key, value)`` also judges a lone slider; pass ``context`` for the exact
answer (``TruVoiceBackend.tier_context(cv)``, ``ms.transform.tier_context(voice, design)``).

The extreme switch is process-wide: :func:`extreme` / :func:`set_extreme` (the desktop program saves it
with :func:`save_state`; listeners registered with :func:`subscribe` hear changes). Validators take
``extreme=None`` meaning "use the switch"::

    >>> from voiceforge import limits
    >>> limits.tier('truvoice.base_speed', 47)
    'extreme'
    >>> limits.bounds('truvoice.base_speed', extreme=True)
    (46, 1000)
    >>> limits.assess('truvoice', {'f3_scale': 45, 'fric_scale': 6000})[0].tier
    'crash'

Measurements (E1, 2026-12-01) were made with the installed engines through ``sapi4render`` in
subprocesses (the sweep scripts and logs are development scratch, not in the repository). Each limit
says whether its numbers are ``verified`` (measured at the edges) or approximate (derived from the
format).
"""
from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple, Union

log = logging.getLogger('voiceforge.limits')

__all__ = [
    'TIERS', 'TIER_HELP', 'CRASH_CONFIRMATIONS', 'TV_FRIC_SAFE', 'Range', 'Band', 'Limit', 'Rule', 'Finding',
    'extreme', 'set_extreme', 'extreme_mode', 'resolve', 'subscribe', 'unsubscribe',
    'state_path', 'load_state', 'save_state',
    'register', 'register_rule', 'get', 'has', 'keys', 'limits', 'rules', 'engines',
    'bounds', 'allowed', 'tier', 'worst', 'rank', 'assess', 'problems', 'uses_extreme', 'crash_findings',
    'confirm_crash_ok', 'require_crash_confirmation', 'badge', 'slider', 'describe',
    'TV_GAP_TABLE', 'TV_GAP_MARGIN', 'TV_F1_CRASH', 'tv_gap_index', 'tv_f3_max',
    'MS_LONG_PERIOD', 'MS_STOCK_LONGEST', 'MS_STOCK_LONGEST_PERIOD', 'ms_auto_period_scale', 'ms_long_periods',
]

#: the tiers, from harmless to worst
TIERS: Tuple[str, ...] = ('ok', 'outside-recommended', 'extreme', 'unstable', 'crash')
_RANK = {t: i for i, t in enumerate(TIERS)}
#: one line per tier (GUI tooltips, CLI listings)
TIER_HELP: Dict[str, str] = {
    'ok': 'Inside the recommended range.',
    'outside-recommended': 'Outside the recommended range: the voice loads and plays, but may clip, buzz or sound '
                           'broken.',
    'extreme': 'Past the normal limit: only allowed in extreme mode. The voice still loads in the original engine.',
    'unstable': 'The original engine renders this value non-deterministically (it reads past one of its tables): '
                'two renders of the same text can differ. Allowed in extreme mode, with a warning.',
    'crash': 'Known to crash the original engine (at least for some texts). Allowed for previews and WAV export '
             'only; installing it needs a double confirmation.',
}
#: how many confirmations installing a crash-tier voice needs (``confirm_crash=2``)
CRASH_CONFIRMATIONS = 2

Number = Union[int, float]


# =============================================================================================
# data model
# =============================================================================================
@dataclass(frozen=True)
class Range:
    """Recommended, normal and extreme bounds of one parameter (all inclusive).

    ``ext_lo <= lo <= rec_lo <= rec_hi <= hi <= ext_hi`` is checked on creation."""
    rec_lo: float
    rec_hi: float
    lo: float
    hi: float
    ext_lo: float
    ext_hi: float

    def __post_init__(self) -> None:
        seq = (self.ext_lo, self.lo, self.rec_lo, self.rec_hi, self.hi, self.ext_hi)
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or math.isnan(v) for v in seq):
            raise ValueError('Range bounds must be numbers: %r' % (seq,))
        if any(b < a for a, b in zip(seq, seq[1:])):
            raise ValueError('Range needs ext_lo <= lo <= rec_lo <= rec_hi <= hi <= ext_hi, got %r' % (seq,))

    def bounds(self, extreme: bool = False) -> Tuple[float, float]:
        """``(ext_lo, ext_hi)`` in extreme mode, else ``(lo, hi)``."""
        return (self.ext_lo, self.ext_hi) if extreme else (self.lo, self.hi)

    def to_dict(self) -> dict:
        return {'rec_lo': self.rec_lo, 'rec_hi': self.rec_hi, 'lo': self.lo, 'hi': self.hi,
                'ext_lo': self.ext_lo, 'ext_hi': self.ext_hi}


@dataclass(frozen=True)
class Band:
    """A closed interval ``[lo, hi]`` of values with a worse tier (``'unstable'`` or ``'crash'``) and why."""
    lo: float
    hi: float
    tier: str
    why: str

    def __post_init__(self) -> None:
        if self.tier not in ('unstable', 'crash'):
            raise ValueError("a Band's tier is 'unstable' or 'crash', not %r" % self.tier)
        if self.hi < self.lo:
            raise ValueError('Band needs lo <= hi')

    def contains(self, v: float) -> bool:
        return self.lo <= v <= self.hi

    def to_dict(self) -> dict:
        return {'lo': self.lo, 'hi': self.hi, 'tier': self.tier, 'why': self.why}


@dataclass(frozen=True)
class Limit:
    """The limits of one parameter. ``key`` is ``'<engine>.<parameter>'`` (``'truvoice.f3_scale'``).

    ``help`` is one line for tooltips; ``bands`` mark unstable or crashing values (they may lie inside or
    outside the normal range); ``evidence`` says how the numbers were found and ``verified`` whether
    they were measured in the original engine (True) or derived from the format (False)."""
    key: str
    label: str
    unit: str
    help: str
    range: Range
    integer: bool = False
    bands: Tuple[Band, ...] = ()
    evidence: str = ''
    verified: bool = True

    @property
    def engine(self) -> str:
        return self.key.split('.', 1)[0]

    @property
    def param(self) -> str:
        return self.key.split('.', 1)[1]

    def bounds(self, extreme: Optional[bool] = None) -> Tuple[Number, Number]:
        lo, hi = self.range.bounds(resolve(extreme))
        return (int(lo), int(hi)) if self.integer else (lo, hi)

    def allowed(self, value: Any, extreme: Optional[bool] = None) -> bool:
        """True when ``value`` is a finite number inside :meth:`bounds` (whole when ``integer``)."""
        v = _num(value)
        if v is None or (self.integer and v != int(v)):
            return False
        lo, hi = self.bounds(extreme)
        return lo <= v <= hi

    def band(self, value: Any) -> Optional[Band]:
        """The worst band containing ``value`` (crash before unstable), or None."""
        v = _num(value)
        if v is None:
            return None
        hits = [b for b in self.bands if b.contains(v)]
        return max(hits, key=lambda b: _RANK[b.tier]) if hits else None

    def tier(self, value: Any) -> str:
        """The tier of ``value`` on its own (rules over several parameters: :func:`assess`).

        A value outside the extreme range is reported by its band, else as ``'extreme'``
        (:meth:`allowed` is False for it in any mode)."""
        v = _num(value)
        if v is None:
            return 'extreme'
        b = self.band(v)
        if b is not None:
            return b.tier
        r = self.range
        if not r.lo <= v <= r.hi:
            return 'extreme'
        if not r.rec_lo <= v <= r.rec_hi:
            return 'outside-recommended'
        return 'ok'

    def problem(self, value: Any, extreme: Optional[bool] = None) -> Optional[str]:
        """An error message when ``value`` is not allowed (None when it is)."""
        if self.allowed(value, extreme):
            return None
        v = _num(value)
        if v is None:
            return '%s must be a finite number, not %r' % (self.param, value)
        if self.integer and v != int(v):
            return '%s must be a whole number, not %r' % (self.param, value)
        ext = resolve(extreme)
        lo, hi = self.bounds(ext)
        msg = '%s = %s is outside %s..%s%s' % (self.param, _fmt(v), _fmt(lo), _fmt(hi), ' ' + self.unit if self.unit else '')
        if not ext and self.range.ext_lo <= v <= self.range.ext_hi:
            msg += ' (extreme mode allows %s..%s)' % (_fmt(self.range.ext_lo), _fmt(self.range.ext_hi))
        b = self.band(v)
        if b is not None:
            msg += ': ' + b.why
        return msg

    def to_dict(self) -> dict:
        return {'key': self.key, 'engine': self.engine, 'param': self.param, 'label': self.label, 'unit': self.unit,
                'help': self.help, 'integer': self.integer, 'verified': self.verified, 'evidence': self.evidence,
                'range': self.range.to_dict(), 'bands': [b.to_dict() for b in self.bands]}


@dataclass(frozen=True)
class Rule:
    """A limit on a combination of parameters of one engine. ``test(values)`` is called with a dict
    holding every name in ``params`` and returns True when the combination has ``tier``.

    ``defaults`` (pairs ``(param, value)``) stand in for parameters the caller did not give (or gave as
    None), so a rule can also judge a single slider value: e.g. the TruVoice F3 rule assumes the lowest
    stock F2 scale. A parameter without a default must be present for the rule to apply."""
    key: str
    params: Tuple[str, ...]
    tier: str
    test: Callable[[Mapping[str, float]], bool]
    why: str
    evidence: str = ''
    verified: bool = True
    defaults: Tuple[Tuple[str, float], ...] = ()
    #: how messages show a defaulted parameter, e.g. ('period_scale', 'automatic')
    assumed_text: Tuple[Tuple[str, str], ...] = ()

    @property
    def engine(self) -> str:
        return self.key.split('.', 1)[0]

    def inputs(self, values: Mapping[str, Any]) -> Optional[Dict[str, float]]:
        """The numbers :attr:`test` gets for ``values`` (defaults filled in), or None when a parameter
        without a default is missing."""
        dflt = dict(self.defaults)
        out: Dict[str, float] = {}
        for p in self.params:
            v = _num(values[p]) if p in values else None
            if v is None:
                if p not in dflt:
                    return None
                v = float(dflt[p])
            out[p] = v
        return out

    def assumed(self, values: Mapping[str, Any]) -> List[str]:
        """The parameters for which :meth:`inputs` used a default."""
        return [p for p in self.params if not (p in values and _num(values[p]) is not None)]

    def applies(self, values: Mapping[str, Any]) -> bool:
        x = self.inputs(values)
        if x is None:
            return False
        try:
            return bool(self.test(x))
        except (ArithmeticError, TypeError, ValueError):
            return False

    def to_dict(self) -> dict:
        return {'key': self.key, 'params': list(self.params), 'tier': self.tier, 'why': self.why,
                'evidence': self.evidence, 'verified': self.verified, 'defaults': dict(self.defaults)}


@dataclass
class Finding:
    """One value (or combination) that is not ``'ok'``: ``key`` is a limit or rule key, ``allowed`` says
    whether the validators accept it in the mode asked for."""
    key: str
    value: Any
    tier: str
    message: str
    allowed: bool = True

    def to_dict(self) -> dict:
        return {'key': self.key, 'value': self.value, 'tier': self.tier, 'message': self.message,
                'allowed': self.allowed}


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        try:
            import numpy as np                      # numpy scalars count as numbers
            if isinstance(value, (np.integer, np.floating)):
                value = value.item()
            else:
                return None
        except ImportError:                         # pragma: no cover
            return None
    v = float(value)
    return v if math.isfinite(v) else None


def _fmt(v: Number) -> str:
    return ('%d' % v) if float(v) == int(v) and abs(v) < 1e15 else ('%g' % v)


# =============================================================================================
# the extreme switch
# =============================================================================================
_STATE = {'extreme': False}
_LOCK = threading.RLock()
_LISTENERS: List[Callable[[bool], None]] = []


def extreme() -> bool:
    """True while extreme mode is on (process-wide; off by default)."""
    return bool(_STATE['extreme'])


def resolve(extreme_arg: Optional[bool]) -> bool:
    """``extreme_arg`` when given, else the process-wide switch. Validators call this for ``extreme=None``."""
    return extreme() if extreme_arg is None else bool(extreme_arg)


def set_extreme(on: bool, persist: bool = False) -> bool:
    """Switch extreme mode on or off; listeners (:func:`subscribe`) are told when it changes. With
    ``persist`` the setting is also saved (:func:`save_state`). Returns the new state."""
    on = bool(on)
    with _LOCK:
        changed = on != _STATE['extreme']
        _STATE['extreme'] = on
        listeners = list(_LISTENERS)
    if changed:
        log.info('extreme mode %s', 'on' if on else 'off')
        for fn in listeners:
            try:
                fn(on)
            except Exception:                        # noqa: BLE001 - one bad listener must not stop the rest
                log.exception('extreme-mode listener failed')
    if persist:
        save_state()
    return on


@contextlib.contextmanager
def extreme_mode(on: bool = True) -> Iterator[bool]:
    """``with extreme_mode(True): ...`` -- the switch set for a block (tests, one-off scripts)."""
    old = extreme()
    set_extreme(on)
    try:
        yield on
    finally:
        set_extreme(old)


def subscribe(fn: Callable[[bool], None]) -> None:
    """Call ``fn(on)`` whenever the switch changes."""
    with _LOCK:
        if fn not in _LISTENERS:
            _LISTENERS.append(fn)


def unsubscribe(fn: Callable[[bool], None]) -> None:
    with _LOCK:
        if fn in _LISTENERS:
            _LISTENERS.remove(fn)


def state_path() -> str:
    """Where :func:`save_state` keeps the switch: ``<work dir>/extreme_mode.json`` (next to the desktop
    program's ``gui_settings.json``)."""
    from . import paths
    return os.path.join(paths.work_dir(), 'extreme_mode.json')


def load_state(path: Optional[str] = None) -> bool:
    """Set the switch from the saved file (missing or damaged file: off). Returns the state."""
    try:
        p = path or state_path()
        with open(p, encoding='utf-8') as f:
            d = json.load(f)
        on = bool(d.get('extreme')) if isinstance(d, dict) else False
    except (OSError, ValueError):
        on = False
    return set_extreme(on)


def save_state(path: Optional[str] = None) -> Optional[str]:
    """Save the switch (JSON); returns the path, or None when the work folder cannot be written."""
    try:
        p = path or state_path()
        os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
        tmp = p + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump({'extreme': extreme()}, f)
        os.replace(tmp, p)
        return p
    except OSError as e:
        log.info('cannot save the extreme-mode setting: %s', e)
        return None


# =============================================================================================
# registry
# =============================================================================================
_LIMITS: Dict[str, Limit] = {}
_RULES: Dict[str, Rule] = {}


def register(limit: Limit, replace: bool = False) -> Limit:
    """Add ``limit`` to the registry (e.g. effect parameters registered by :mod:`voiceforge.fx`)."""
    if '.' not in limit.key:
        raise ValueError("limit keys look like 'engine.param', not %r" % limit.key)
    if limit.key in _LIMITS and not replace:
        raise ValueError('limit %r is already registered' % limit.key)
    _LIMITS[limit.key] = limit
    return limit


def register_rule(rule: Rule, replace: bool = False) -> Rule:
    """Add a combination rule (see :class:`Rule`)."""
    if rule.tier not in TIERS:
        raise ValueError('unknown tier %r' % rule.tier)
    if rule.key in _RULES and not replace:
        raise ValueError('rule %r is already registered' % rule.key)
    _RULES[rule.key] = rule
    return rule


def get(key: str, param: Optional[str] = None) -> Limit:
    """The :class:`Limit` for ``'engine.param'`` (or ``get('engine', 'param')``); KeyError names the keys."""
    k = '%s.%s' % (key, param) if param is not None else key
    try:
        return _LIMITS[k]
    except KeyError:
        eng = k.split('.', 1)[0]
        near = [x for x in _LIMITS if x.startswith(eng + '.')] or list(_LIMITS)
        raise KeyError('no limit %r (known: %s)' % (k, ', '.join(sorted(near)))) from None


def has(key: str) -> bool:
    return key in _LIMITS


def keys(engine: Optional[str] = None) -> List[str]:
    return [k for k in _LIMITS if engine is None or k.startswith(engine + '.')]


def limits(engine: Optional[str] = None) -> List[Limit]:
    """Every registered limit (of one engine: 'ms', 'truvoice', 'tts3000', 'character', 'fx', ...)."""
    return [_LIMITS[k] for k in keys(engine)]


def rules(engine: Optional[str] = None) -> List[Rule]:
    return [r for r in _RULES.values() if engine is None or r.engine == engine]


def engines() -> List[str]:
    out: List[str] = []
    for k in _LIMITS:
        e = k.split('.', 1)[0]
        if e not in out:
            out.append(e)
    return out


# =============================================================================================
# queries
# =============================================================================================
def bounds(key: str, extreme: Optional[bool] = None) -> Tuple[Number, Number]:
    """``(lo, hi)`` that validators accept for ``key`` (extreme range in extreme mode)."""
    return get(key).bounds(extreme)


def allowed(key: str, value: Any, extreme: Optional[bool] = None) -> bool:
    return get(key).allowed(value, extreme)


def rank(t: str) -> int:
    """0 for 'ok' .. 4 for 'crash' (ValueError for an unknown tier)."""
    try:
        return _RANK[t]
    except KeyError:
        raise ValueError('unknown tier %r (tiers: %s)' % (t, ', '.join(TIERS))) from None


def worst(items: Iterable[Union[str, Finding]]) -> str:
    """The worst tier among tier names or findings ('ok' for none)."""
    out = 'ok'
    for it in items:
        t = it.tier if isinstance(it, Finding) else it
        if rank(t) > rank(out):
            out = t
    return out


def tier(key: str, value: Any, context: Optional[Mapping[str, Any]] = None) -> str:
    """The tier of one value, including the combination rules that involve this parameter. ``context`` gives
    the other parameters of the same engine by name; a rule fills in its :attr:`Rule.defaults` for the ones
    missing (e.g. without context the TruVoice F3 rule assumes the lowest stock F2 scale), and skips itself
    when a parameter without a default is missing."""
    lim = get(key)
    t = lim.tier(value)
    vals = dict(context) if context is not None else {}
    vals[lim.param] = value
    for r in rules(lim.engine):
        if lim.param in r.params and rank(r.tier) > rank(t) and r.applies(vals):
            t = r.tier
    return t


def assess(engine: str, values: Mapping[str, Any], extreme: Optional[bool] = None,
           include_ok: bool = False) -> List[Finding]:
    """Every value of ``values`` (parameter name -> value) that has a registered ``engine.param`` limit,
    plus the combination rules of ``engine``, as :class:`Finding`\\ s (worst first; 'ok' ones only with
    ``include_ok``). ``allowed`` is False for values outside :func:`bounds` and for crash-tier
    combinations when extreme mode is off."""
    ext = resolve(extreme)
    out: List[Finding] = []
    for p, v in values.items():
        k = '%s.%s' % (engine, p)
        lim = _LIMITS.get(k)
        if lim is None:
            continue
        t = lim.tier(v)
        if t == 'ok' and not include_ok:
            continue
        ok = lim.allowed(v, ext)
        msg = lim.problem(v, ext) if not ok else _tier_message(lim, v, t)
        out.append(Finding(k, v, t, msg, ok))
    for r in rules(engine):
        x = r.inputs(values)
        if x is None or not any(p in values for p in r.params) or not r.applies(values):
            continue
        ok = ext or rank(r.tier) < rank('crash')
        assumed = r.assumed(values)
        shown = dict(r.assumed_text)
        vals = ', '.join('%s %s' % (p, ('%s (assumed)' % shown.get(p, _fmt(x[p]))) if p in assumed else _fmt(x[p]))
                         for p in r.params)
        out.append(Finding(r.key, {p: (values[p] if p not in assumed else x[p]) for p in r.params}, r.tier,
                           '%s: %s' % (vals, r.why), ok))
    out.sort(key=lambda f: -rank(f.tier))
    return out


def _tier_message(lim: Limit, v: float, t: str) -> str:
    b = lim.band(v)
    r = lim.range
    if b is not None:
        return '%s = %s: %s' % (lim.param, _fmt(v), b.why)
    if t == 'extreme':
        return '%s = %s is past the normal range %s..%s (extreme value)' % (lim.param, _fmt(v), _fmt(r.lo), _fmt(r.hi))
    if t == 'outside-recommended':
        return '%s = %s is outside the recommended range %s..%s' % (lim.param, _fmt(v), _fmt(r.rec_lo), _fmt(r.rec_hi))
    return '%s = %s' % (lim.param, _fmt(v))


def problems(engine: str, values: Mapping[str, Any], extreme: Optional[bool] = None) -> List[str]:
    """Messages of the findings that are not allowed (empty list = everything is accepted)."""
    return [f.message for f in assess(engine, values, extreme) if not f.allowed]


def uses_extreme(engine: str, values: Mapping[str, Any]) -> bool:
    """True when the values need extreme mode: a value past its normal range, or a combination that is refused
    with extreme mode off (crash tier). Saved designs and characters record this (``"extreme": true``). An
    unstable value inside the normal range (e.g. a Microsoft pitch scale of 0.28) does not count."""
    return any(not f.allowed for f in assess(engine, values, extreme=False))


def crash_findings(engine: str, values: Mapping[str, Any]) -> List[Finding]:
    """Only the crash-tier findings of :func:`assess`."""
    return [f for f in assess(engine, values, extreme=True) if f.tier == 'crash']


def confirm_crash_ok(confirm_crash: Any) -> bool:
    """True when ``confirm_crash`` counts as the double confirmation (an int >= :data:`CRASH_CONFIRMATIONS`)."""
    return (not isinstance(confirm_crash, bool) and isinstance(confirm_crash, int)
            and confirm_crash >= CRASH_CONFIRMATIONS)


def require_crash_confirmation(findings: Sequence[Union[Finding, str]], confirm_crash: Any = 0,
                               what: str = 'this voice') -> List[str]:
    """For install plans: the crash-tier messages of ``findings`` as plan errors when ``confirm_crash`` is
    not the double confirmation, else as warnings. Returns ``[]`` when nothing crashes; raises nothing."""
    msgs = [f.message if isinstance(f, Finding) else str(f) for f in findings
            if not isinstance(f, Finding) or f.tier == 'crash']
    if not msgs:
        return []
    if confirm_crash_ok(confirm_crash):
        log.warning('installing %s with values known to crash the engine (confirmed twice): %s', what, '; '.join(msgs))
        return []
    return ['%s uses values known to crash the original engine (%s); a crash inside MS Agent closes the whole '
            'program. Previews and WAV export are fine; to install it anyway confirm twice (confirm_crash=%d)'
            % (what, '; '.join(msgs), CRASH_CONFIRMATIONS)]


def badge(key: str, value: Any, context: Optional[Mapping[str, Any]] = None,
          extreme: Optional[bool] = None) -> Optional[str]:
    """The badge a control shows for ``value``: ``'CRASH'``, ``'UNSTABLE'`` or ``'EXTREME'`` (red), or None.

    In extreme mode every value outside the recommended range gets one; with extreme mode off only
    values past the normal range (e.g. from a design saved in extreme mode) do."""
    t = tier(key, value, context)
    if t == 'crash':
        return 'CRASH'
    if t == 'unstable':
        return 'UNSTABLE'
    if t == 'extreme' or (t == 'outside-recommended' and resolve(extreme)):
        return 'EXTREME'
    return None


def slider(key: str, extreme: Optional[bool] = None) -> dict:
    """What a slider for ``key`` needs: ``{'min', 'max', 'rec_min', 'rec_max', 'normal_min', 'normal_max',
    'ext_min', 'ext_max', 'label', 'unit', 'help', 'integer'}`` (min/max follow the mode)."""
    lim = get(key)
    lo, hi = lim.bounds(extreme)
    r = lim.range
    return {'key': key, 'min': lo, 'max': hi, 'rec_min': r.rec_lo, 'rec_max': r.rec_hi, 'normal_min': r.lo,
            'normal_max': r.hi, 'ext_min': r.ext_lo, 'ext_max': r.ext_hi, 'label': lim.label, 'unit': lim.unit,
            'help': lim.help, 'integer': lim.integer}


def describe(engine: Optional[str] = None) -> dict:
    """JSON-able listing of the limits and rules (for the CLI, the manual and the tests)."""
    return {'tiers': {t: TIER_HELP[t] for t in TIERS}, 'extreme': extreme(),
            'limits': [l.to_dict() for l in limits(engine)], 'rules': [r.to_dict() for r in rules(engine)]}


# =============================================================================================
# the measured limits
# =============================================================================================
def _L(key: str, label: str, unit: str, help_: str, rec: Tuple[float, float], normal: Tuple[float, float],
       ext: Tuple[float, float], integer: bool = False, bands: Sequence[Band] = (), evidence: str = '',
       verified: bool = True) -> Limit:
    return register(Limit(key, label, unit, help_, Range(rec[0], rec[1], normal[0], normal[1], ext[0], ext[1]),
                          integer, tuple(bands), evidence, verified))


_INF = float('inf')

# ---- Microsoft SAPI 4 voices (msttssyn.dll 4.0.4.2512), VoiceDesign fields (ms.transform) ----------------------
_MS_LONG = ('stored periods of 1024 samples or more make msttssyn.dll read past its 512-entry fade table '
            '(0x6367131b): the lowest notes render non-deterministically')
_L('ms.pitch_scale', 'Pitch', 'x', 'Multiplies the base pitch (the whole F0 contour).',
   (0.5, 2.5), (0.25, 4.0), (0.1, 20.0),
   evidence='sapi4render, two renders compared: on Sam 0.1, 0.15, 0.2 and 0.25 differ between renders (0.3 has '
            '1136 long frames but matched); Mary and Mike at 0.3 have about 50 long frames; 5, 6, 8, 12 (Sam) and '
            '12, 20 (Mary) load and render deterministically, with growing clipping. Low pitches are unstable '
            'through the rule ms.long_periods (which depends on the base voice).')
_L('ms.period_scale', 'Period scale', 'x', 'Rescales the stored voiced periods (None = automatic).',
   (0.4, 2.5), (0.25, 4.0), (0.05, 10.0),
   evidence='Sam: 0.05..0.2 render deterministically (frames repeated up to 20x); 5 rendered differently twice; '
            '6, 8 and 10 load. Stored periods of 1024 samples or more are unstable (rule ms.long_periods: from '
            '1024 / 595 = 1.72 on Sam, whose longest stored period is 595 samples).')
_L('ms.speed_scale', 'Duration', 'x', 'Multiplies every phone duration (2 = half as fast).',
   (0.6, 1.8), (0.33, 3.0), (0.05, 4.0),
   evidence='Sam: 0.02..0.2 render shorter and shorter (0.01 is silent); from 4 the 3x/2x repetition limit clamps '
            'every unit, so 4, 5, 10, 30 and 100 give identical output.')
_L('ms.formant_shift', 'Formant shift', 'x', 'Vocal-tract scale: above 1 smaller/younger, below 1 bigger/deeper.',
   (0.8, 1.3), (0.6, 1.6), (0.2, 3.0),
   evidence='Sam, envelope method: 0.2..3.0 refit, load and render deterministically (a few clipped samples above '
            '1.8); the lsf method clips heavily below 0.6 and above 2.')
_L('ms.bandwidth_scale', 'Formant bandwidth', 'x', 'Below 1 sharper formants, above 1 softer.',
   (0.5, 2.0), (0.25, 4.0), (0.05, 16.0),
   evidence='Sam: 0.05..50 load and render deterministically (LSF gaps clamped to 1.2e-3); 16 and 50 sound '
            'almost alike.')
_L('ms.tilt_db_per_oct', 'Brightness tilt', 'dB/oct', 'Voiced excitation tilt around 1 kHz; above 0 brighter.',
   (-6.0, 6.0), (-12.0, 12.0), (-48.0, 48.0),
   evidence='Sam: -48..48 dB/oct load and render deterministically; from +18 the output clips (about 1 % of the '
            'samples at +48).')
_L('ms.breathiness', 'Breathiness', '', 'Re-chooses high-band excitation codes for noise (0..1).',
   (0.0, 0.8), (0.0, 1.0), (0.0, 1.0),
   evidence='Sam: 1.5, 2 and 5 render exactly like 1 (the amount saturates), so 0..1 holds every sound.')
_L('ms.roughness', 'Roughness', '', 'Shimmer/creak: per-frame gain modulation of voiced frames.',
   (0.0, 0.7), (0.0, 1.0), (0.0, 2.0),
   evidence='Sam: 1.5 and 2 render rougher with some clipping; 5 is mostly full-scale noise.')
_L('ms.loudness_db', 'Loudness', 'dB', 'Raises every unit\'s amplitude (Senone e1); clips at full scale.',
   (-12.0, 6.0), (-30.0, 20.0), (-80.0, 40.0),
   evidence='Sam: -120 dB is silent, -80 dB peaks at 3, -60 dB at 28; +25 dB clips 37 % and +30 dB 49 % of the '
            'samples at 32767; all load and render deterministically.')
_L('ms.age', 'Age', '', 'TTSAGE label of the mode (a WORD; 1 baby .. 70 elderly in SAPI 4).',
   (1, 70), (0, 200), (0, 65535), integer=True,
   evidence='The header field is a 16-bit WORD; 201, 1000 and 65535 load and enumerate.')
_L('ms.duration_scale', 'Duration by class', 'x', 'Per-class or per-phone duration factor.',
   (0.5, 2.0), (0.25, 4.0), (0.05, 8.0),
   evidence='Sam: vowels x0.05 and x8 load and render; the per-unit repetition limit caps the effect.')
_L('ms.base_pitch_hz', 'Base pitch', 'Hz', 'Target base pitch of the voice (header WORD).',
   (60, 400), (30, 1000), (10, 4000),
   bands=[Band(-_INF, 21.5, 'unstable', _MS_LONG)],
   evidence='Below 21.5 Hz the stored periods exceed 1024 samples (unstable); pitch_scale 20 on Mary (about '
            '3000 Hz) renders.')
_L('ms.excitation_eq_db', 'Excitation EQ gain', 'dB', 'Gain of one excitation EQ point.',
   (-20.0, 12.0), (-40.0, 30.0), (-80.0, 60.0),
   evidence='Same mechanism as tilt: real per-bin gains on the excitation codebooks.', verified=False)
_L('ms.effect_gain_db', 'Effect gain', 'dB', "Make-up gain of a variant ('gain:DB', a one-tap FIR).",
   (-24.0, 12.0), (-60.0, 40.0), (-120.0, 60.0),
   evidence='Sam variant with gain:60 loads and renders with 75 % of the samples clipped (a square wave); '
            'a float coefficient, so nothing stops larger values but nothing changes either.')
_L('ms.fir_gain_db', 'Filter peak gain', 'dB', 'Largest gain of a variant FIR/taps filter at any frequency.',
   (-60.0, 24.0), (-400.0, 60.0), (-400.0, 120.0),
   evidence='Sam variant with a one-tap +100 dB FIR loads and renders (78 % of the samples clipped); past '
            '+120 dB a single quantisation step saturates, so nothing changes any more.')
_L('ms.reverb_preset', 'Reverb preset', '', 'CFG reverb preset number.',
   (1, 7), (1, 7), (1, 7), integer=True,
   bands=[Band(-_INF, 0, 'crash', 'the engine dereferences other presets as a pointer (ms-header 2.4)'),
          Band(8, _INF, 'crash', 'the engine dereferences other presets as a pointer (ms-header 2.4)')],
   evidence='ms-header.md 2.4 [D]; the .cfg writer refuses other values, so extreme mode cannot use them.')
_L('ms.unit_count', 'Units', '', 'Number of inventory units.',
   (1, 32767), (1, 32767), (1, 32767), integer=True,
   bands=[Band(32768, _INF, 'crash', 'unit indexes are signed 16-bit in the engine (ms-inventory 7)')],
   evidence='ms-inventory.md 7 [review]; the writer refuses more.')
_L('ms.unvoiced_length', 'Unvoiced frame length', 'samples', 'Length of one unvoiced frame.',
   (1, 2000), (1, 22049), (1, 22049), integer=True,
   bands=[Band(22050, _INF, 'crash', 'reads past the sample-rate-long noise table (ms-inventory 7)')],
   evidence='ms-inventory.md 7 [review]; the writer refuses lengths >= the sample rate.')
_L('ms.period', 'Voiced period', 'samples', 'Stored length of one voiced period.',
   (40, 400), (2, 22049), (2, 22049), integer=True,
   bands=[Band(1024, 22049, 'unstable', _MS_LONG),
          Band(22050, _INF, 'crash', 'with the whisper flag it overruns the noise table (ms-inventory 7)')],
   evidence='ms-dsp.md 6.4; ms-inventory.md 7.')
_L('ms.dur_mean', 'Senone duration', 'ms', 'Mean duration of one Senone record.',
   (10, 2000), (0, 60000), (0, 60000),
   bands=[Band(-_INF, -1e-9, 'crash', 'a negative duration crashes the engine (0xC0000005, ms-cart 7)'),
          Band(1e6, _INF, 'crash', 'a huge duration (1e7 ms) crashes the engine (ms-cart 7)')],
   evidence='ms-cart.md 7 [review 2]: -1, -50 and 1e7 ms crashed, 3e6 rendered.')

#: stored periods (samples) from which msttssyn.dll reads past its 512-entry fade table (ms-dsp.md 6.4)
MS_LONG_PERIOD = 1024
#: longest stored voiced period of each stock voice (samples at 22050 Hz, measured from the pack's inventories)
MS_STOCK_LONGEST: Dict[str, int] = {'sam': 595, 'mary': 564, 'mike': 476}
#: without a base voice the rule ms.long_periods assumes Sam's, the worst case
MS_STOCK_LONGEST_PERIOD = MS_STOCK_LONGEST['sam']


def ms_auto_period_scale(ratio: float) -> float:
    """The period scale ms.transform.apply_design uses when the design leaves it automatic: 1/ratio outside
    0.75..1.33 (ratio = new / old base pitch), else 1."""
    return 1.0 / ratio if not 0.75 <= ratio <= 1.0 / 0.75 else 1.0


def ms_long_periods(longest_period: float, period_scale: float) -> bool:
    """True when the rescaled longest stored period reaches :data:`MS_LONG_PERIOD` (the arithmetic of
    ms.transform.rescale_periods: ``round(period * scale)``)."""
    return round(longest_period * period_scale) >= MS_LONG_PERIOD


def _ms_long(v: Mapping[str, float]) -> bool:
    ps = v['period_scale'] if v['period_scale'] > 0 else ms_auto_period_scale(v['pitch_scale'])
    return ms_long_periods(v['longest_period'], ps)


register_rule(Rule(
    'ms.long_periods', ('pitch_scale', 'period_scale', 'longest_period'), 'unstable', _ms_long,
    'a pitch this low (or periods scaled this far) stretches the longest stored periods of the base voice to 1024 '
    'samples or more, where msttssyn.dll reads past its fade table: the lowest notes render non-deterministically',
    evidence='ms-dsp.md 6.4; Sam 0.1..0.25 rendered differently twice. Context: longest_period = the base voice\'s '
             'longest stored period (ms.transform.tier_context; default %d, Sam), period_scale = the effective period '
             'scale (0 = automatic, 1/pitch below 0.75). apply_design reports the same tier from the rescaled '
             'inventory.' % MS_STOCK_LONGEST_PERIOD,
    defaults=(('pitch_scale', 1.0), ('period_scale', 0.0), ('longest_period', float(MS_STOCK_LONGEST_PERIOD))),
    assumed_text=(('period_scale', 'automatic'), ('longest_period', "%d, Sam's" % MS_STOCK_LONGEST_PERIOD))))

# ---- L&H TruVoice (tv_enua.dll 6.0.0.10), raw speaker parameters (tv.engine.PARAMS) -----------------------------
_TV_EV = ('tv_enua.dll through sapi4render (one subprocess per render), slot 1 (+ 0, 3, 8 for crashes), 2-8 test '
          'sentences, two renders compared')
#: where the crash numbers come from (fix-extreme, 2026-12-01; the sweep scripts are not in the repository)
_TV_SWEEP = ("crash sweep: all 10 slots (and the 8 kHz twins) x 287 sentences (the checker's and builder's test "
             "sentences, sentences from the docs, generated /i/- and sibilant-rich ones) in 36 paragraphs, plus 3200 "
             "random-word sentences; the crash site was found with a debugger and the engine's formant codes were "
             "traced at a hardware breakpoint in about 1.4 million frication frames")


def _tv(key: str, label: str, unit: str, help_: str, rec, normal, ext, bands=(), evidence='') -> Limit:
    return _L('truvoice.' + key, label, unit, help_, rec, normal, ext, integer=True, bands=bands,
              evidence=(evidence + '; ' if evidence else '') + _TV_EV)


_tv('base_pitch', 'Baseline pitch', 'Hz', 'Default pitch of the mode.', (50, 320), (50, 400), (20, 600),
    evidence='1..20 Hz render identically (floored), 30..49 lower; 401..600 higher, 600..5000 identical (capped)')
_tv('base_speed', 'Default speed', 'words/min', 'Default speaking rate of the mode.', (100, 220), (50, 250), (46, 1000),
    bands=[Band(-_INF, 45, 'crash', 'TruVoice crashes (access violation) on every text at 45 words/min or less'),
           Band(251, _INF, 'crash', 'above 250 words/min TruVoice computes broken segment durations; words ending in '
                                    'b/d/g + s ("needs", "jobs") then crash it at most speeds (254-309, 462-565, '
                                    '622-629, 694-709, 750-861, 878-1000 on the test texts)')],
    evidence='0..45 crash on every text, 46..49 render like 50; above 250 the tempo is garbage (255-290 are about '
             '7 times slower than 250, 320 slower again, 400 faster), from about 1500 identical. Crash sweep of every '
             'speed 46..1000: on the 287-sentence corpus 278-293, 622-629, 814-821, 854-861, 982-989 and 998-1000 '
             'crash; on 80 sentences with word-final b/d/g + s 254-309, 462-565, 622-629, 694-709, 750-861 and 878-1000 '
             'crash. The fault is in the '
             'parameter generator (0x1000f8cc, reached for a B/D/G segment followed by Z at a word end). 46..250 '
             'rendered every text')
_tv('intonation', 'Intonation range', 'x/32766', 'How far accents rise above the baseline.', (16000, 49000),
    (0, 65535), (-100000, 1000000),
    evidence='negative values flatten like 0, 70000..1000000 exaggerate the excursions; no crash')
#: F1 scale (%) from which the largest F1 code (255) reaches index 240 of TruVoice's T1 table (see truvoice.f3_gap)
TV_F1_CRASH = 653
_tv('f1_scale', 'Formant 1 (F1)', '%', 'Scales the first formant.', (-30, 40), (-40, 60), (-99, 1000),
    bands=[Band(TV_F1_CRASH, _INF, 'crash',
                "from +%d %% the F1 code (at most 255) indexes TruVoice's frication amplitude table (0x100cf2e8) "
                'past the next table, and the engine crashes on texts with an open vowel next to a consonant '
                '(measured from +668 %%; +990 crashed half the test paragraphs)' % TV_F1_CRASH)],
    evidence=('-99 = -100 (floored); +100 and more clip; +1000 renders on some texts. The frame builder looks up '
              'T1[F1 code x (1 + scale) / 8] with no bound; T1 has 121 entries and is followed by a 118-entry table, '
              'then by large numbers: an index of 240 or more reads one of those and the sum used as the next index '
              'faults (0x100379ee). The F1 track is one byte, so up to +%d %% no text can reach index 240. Measured '
              'onsets: +668 %% (largest F1 code 250, consonant noise 32767), +732 %% (random words), +806 %% (test '
              'corpus), +990 %% (checker sentence); ' % (TV_F1_CRASH - 1)) + _TV_SWEEP)
_tv('f2_scale', 'Formant 2 (F2)', '%', 'Scales the coded second formant.', (-30, 40), (-40, 60), (-150, 1000),
    evidence='-150..+1000 render with the stock F3 of Male #2/#4; a lowered F2 widens the F3-F2 gap of the rule '
             'truvoice.f3_gap (-150 crashes Male #3 and both female voices, -300 every voice); ' + _TV_SWEEP)
_tv('f3_scale', 'Formant 3 (F3)', '%', 'Scales the third formant.', (-30, 40), (-40, 45), (-99, 76),
    evidence='alone (stock F2) the first crash per slot is +57 +58 +59 +55 +55 +56 +58 +56 +60 +60 % (slots 0..9); '
             'the crash depends on F2 and the consonant noise too (rule truvoice.f3_gap); +77 and more crash every '
             'text; -99 = -100 (floored); ' + _TV_SWEEP)
_tv('f4_scale', 'Formant 4 (F4)', '%', 'Scales the fourth formant.', (-30, 40), (-40, 45), (-60, 80),
    evidence='-60 and lower render identically (floored); +50..+80 clip, +80 and more are identical (capped); '
             'no crash, alone or with consonant noise')
_tv('f5_hz', 'Formant 5 (F5)', 'Hz', 'Fixed fifth formant.', (3500, 6000), (2500, 6000), (2500, 6000),
    evidence='0..2000 render like the raised minimum (F4 + 400 Hz), 6000..65535 like the bypass above 5512 Hz: '
             'the normal range already spans every distinct sound')
_tv('b1_scale', 'Bandwidth 1 (B1)', '%', 'Scales the F1 bandwidth.', (-30, 100), (-50, 150), (-99, 1000),
    evidence='-80 sharper, -99 rings and clips, -100 and below full-scale noise; +300..+1000 clip; no crash')
_tv('b2_scale', 'Bandwidth 2 (B2)', '%', 'Scales the F2 bandwidth.', (-30, 100), (-50, 150), (-99, 1000),
    evidence='-100 and below full-scale noise; +1000 clips; no crash')
_tv('b3_scale', 'Bandwidth 3 (B3)', '%', 'Scales the F3 bandwidth.', (-30, 100), (-50, 150), (-99, 1000),
    evidence='-100 and below clip; +1000 clips; no crash')
_tv('b4_hz', 'Bandwidth 4 (B4)', 'Hz', 'Fixed F4 bandwidth.', (100, 1000), (40, 1400), (10, 4000),
    evidence='0 and 1 render identically (full-scale ringing), 10..20 ring, 1500..2000 and 10000 clip, 4000 quiet; '
             'no crash')
_tv('b5_hz', 'Bandwidth 5 (B5)', 'Hz', 'Fixed F5 bandwidth.', (100, 1000), (40, 1400), (10, 4000),
    evidence='no effect while F5 is above 5512 Hz (bypassed); same resonator code as B4, so its limits')
_tv('pulse_shape', 'Glottal pulse shape', 'index', 'Shape of the voicing pulse (table index).', (0, 25), (0, 31),
    (0, 63), evidence='32..1000 and -1 read past the 32-entry pulse table: deterministic odd timbres, no crash')
_tv('open_quotient', 'Open quotient', 'index', 'How long the glottis stays open (table index).', (2, 16), (1, 16),
    (0, 32), evidence='0 and 17 give a degenerate weak pulse, 18..100 read past the table (deterministic); no crash')
_tv('aspiration', 'Breathiness (aspiration)', 'dB', 'Offset of the aspiration-noise track.', (0, 40), (0, 70),
    (-50, 150), evidence='negative values remove a little breath; 71..150 clip harder; 150..1000 identical (capped)')
_tv('jitter', 'Jitter (pitch wobble)', 'step', 'Random period-to-period pitch perturbation.', (0, 10), (0, 15), (0, 15),
    evidence='16, 17 and 64 render exactly like the stock value: larger values wrap, so 0..15 holds every sound')
_tv('shimmer', 'Shimmer (loudness wobble)', 'step', 'Random period-to-period amplitude perturbation.', (0, 10),
    (0, 15), (0, 31), evidence='16..31 keep changing (31 = 32), larger values wrap; no crash')
_tv('voice_gain', 'Voicing level', 'x/32768', 'Level of the voiced source.', (8000, 30000), (0, 32767), (0, 32767),
    evidence='the engine reads it as a signed 16-bit value: 32768 = -32768, 65535 = -1 (a weak garbled pulse)')
_tv('tilt', 'Output tilt', '%', 'First-order output filter: + brighter, - darker.', (-90, 90), (-100, 100),
    (-300, 300), evidence='-1000..1000 render; beyond about +-200 the filter boosts so much that the output clips')
_tv('fric_scale', 'Consonant noise brightness', 'x/32768', 'Scales the frication resonances by (1 + value/32768).',
    (-8000, 4000), (-12000, 12000), (-32768, 32767),
    evidence='alone every value -32768..32767 renders (the engine ignores it in slot 0); raised, it moves the formant '
             'codes of the consonants up, which the rule truvoice.f3_gap limits together with F3 and F2')
_tv('fric_fmax', 'Consonant noise ceiling', 'Hz', 'Upper limit of the highest frication resonance.', (2000, 4500),
    (1000, 5000), (0, 5000), evidence='0..999 keep lowering the hiss; above 5000 the ceiling no longer binds '
                                       '(5001..20000 render like 4090)')


#: (1 + fric_scale/32768) x (1 + f3_scale/100) limit of rounds 2-3, kept for imports but no longer used: the rule
#: truvoice.f3_gap replaces it, because e.g. (F3 +22 %, 6000) = 1.44 or (F3 +11 %, F2 -40 %, 10000) = 1.45 crash
TV_FRIC_SAFE = 1.45

# The crash behind the TruVoice formant limits (fix-extreme, 2026-12-01). For every frame with consonant noise the
# frame builder 0x100370a0 computes a frication amplitude correction from the formant codes after the speaker row:
#   f1 = F1 >> 3, f2 = (F2 >> 2) + 16, f3 = F3 >> 1   (32 Hz units; F1 4 Hz, F2 504 Hz + 8 Hz, F3 16 Hz per code)
#   index = 2 T1[f1] - T1[f2] + 2 T2[f2 - f1] + T2[f3 - f2 - 2] + amplitudes;   T3[index] read at 0x100379ee
# T1 (0x100cf2e8) has 121 entries, T2 (0x100cf4d0) 118, and nothing bounds f1 or f3 - f2 - 2. After T2 come dwords
# of 1.5e8 and more, so T1[f1 >= 240] or T2[f3 - f2 - 2 >= 118] sends the final index hundreds of MB away: access
# violation. A raised F3, a lowered F2 (its code turns negative below -100 %) and brighter consonant noise (it
# raises the consonants' F3 codes) all widen f3 - f2. F4 feeds only lookups that are clamped, so it never crashes.
TV_GAP_TABLE = 118           #: T2 entries: the F3-F2 gap index crashes from here
TV_GAP_MARGIN = 5            #: safety margin (gap index units, 32 Hz of scaled F3 each) below the crash
#: (F2 code, F3 code) pairs of frication frames that can maximise f3 - f2 (Pareto frontiers: F3 high with F2 low,
#: and F3 high with F2 high for F2 scales below -100 %), traced at a hardware breakpoint (0x10037938) in 1.4 million
#: frames of the sweep texts, per consonant-noise scale (with a development script that is not in the repository).
_TV_GAP_FRONTIER_SRC = {
    -32768: '4,100 8,157 11,159 12,162 15,163 28,178 31,179 61,185 213,185 214,183 218,181 220,177 225,175',
    -24000: ('4,100 8,157 11,159 12,162 15,163 28,178 31,179 61,185 213,185 214,183 216,181 220,177 225,175 '
             '254,169'),
    -16000: ('4,100 5,161 12,162 15,163 28,178 31,179 61,185 204,187 214,185 216,181 220,177 225,175 253,169 '
             '254,110'),
    -12000: ('0,113 1,118 2,122 5,123 8,157 11,159 12,162 15,163 28,178 31,179 61,185 203,186 206,188 215,186 '
             '216,181 220,177 225,175 244,114 253,113'),
    -8000: ('0,116 1,117 2,121 4,125 6,127 7,129 8,157 11,159 12,162 15,163 28,178 31,179 61,185 205,188 207,189 '
            '217,187 220,177 225,175 232,159 233,121 238,120 241,119 252,118 253,113'),
    -4000: ('4,100 5,138 6,140 7,142 8,157 11,159 12,162 15,163 26,166 28,178 31,179 57,180 61,185 204,187 207,189 '
            '208,190 218,188 220,177 225,175'),
    -2000: ('4,100 8,157 11,159 12,162 15,163 25,168 28,178 31,179 54,180 59,183 61,185 195,188 207,189 208,190 '
            '209,190 219,188 220,177 225,175 228,103'),
    0: ('2,159 12,163 24,179 36,180 38,185 62,186 67,187 184,188 196,189 198,190 201,192 203,193 208,197 238,193 '
        '240,191'),
    1000: ('4,100 5,102 7,103 8,154 12,162 15,163 27,168 28,178 31,179 34,185 41,191 71,192 203,194 206,195 '
           '216,195 229,193 248,192'),
    2000: '4,196 5,197 75,198 214,201 225,201 238,199 248,197',
    3000: '4,100 5,203 222,207 232,207 246,205',
    4000: '4,100 8,157 11,159 12,162 14,208 222,209 230,213 242,213 253,210 255,209',
    5000: '4,100 5,216 238,218 249,218 253,182',
    6000: '2,224 7,224 8,223 23,222 27,221 238,220 239,210 243,203 245,202 250,191',
    7000: '4,100 6,196 11,230 16,230 17,229 26,228 34,227 35,226 246,225 247,216 253,207',
    8000: '2,208 3,209 5,213 7,231 19,236 24,236 25,235 37,234 40,233 43,232 255,231',
    9000: ('0,175 2,214 3,219 10,227 11,242 14,243 32,242 44,241 48,239 51,238 58,237 68,236 69,235 101,234 '
           '102,233 110,227 159,225 251,223 254,221'),
    10000: ('0,195 1,210 2,215 3,219 5,224 6,228 16,232 23,242 26,253 30,254 48,252 50,245 83,244 104,240 105,239 '
            '115,236 166,231 255,228'),
    11000: ('0,216 3,221 6,233 24,238 30,248 44,253 49,253 50,252 59,251 68,250 69,249 88,247 108,244 109,243 '
            '170,235 248,228 254,225'),
    12000: ('1,215 2,219 4,221 5,233 14,239 32,243 37,254 84,253 97,252 112,250 113,249 177,242 219,233 230,232 '
            '244,229 247,225 248,221 250,219 251,218 253,216 255,209'),
    14000: ('0,228 1,239 19,244 29,249 48,254 79,253 80,252 185,251 187,242 197,241 221,240 222,239 223,238 '
            '240,236 243,231 252,228 255,225'),
    16000: '0,232 1,241 14,244 15,250 34,254 50,255 186,254 234,250 235,249 253,247 255,235',
    20000: '1,206 2,246 3,247 4,251 5,252 6,254 250,254 252,241 255,239',
    24000: '0,226 1,244 2,252 11,253 15,254 250,254 254,247',
    32767: '0,209 4,210 6,250 9,251 30,253 31,253 240,252 250,250 253,171 254,102',
}
_TV_GAP_FRONTIER: Dict[int, Tuple[Tuple[int, int], ...]] = {
    k: tuple((int(p.split(',')[0]), int(p.split(',')[1])) for p in v.split())
    for k, v in _TV_GAP_FRONTIER_SRC.items()}
_TV_GAP_GRID: Tuple[int, ...] = tuple(sorted(_TV_GAP_FRONTIER))
#: from this consonant-noise scale on the consonants' F3 codes reach the byte limit (243..255 traced), so the
#: theoretical worst frame (F2 code 0, F3 code 255) is assumed instead of trusting the traced texts alone
TV_GAP_SATURATED = 9000


def _tv_scaled(code: int, pct: int) -> int:
    """``code += code * pct / 100`` with the engine's truncating division (a magic-number multiply)."""
    q = code * pct
    return code + (q // 100 if q >= 0 else -((-q) // 100))


def _tv_gap_points(fric_scale: float) -> List[Tuple[int, int]]:
    """Frontier frames for ``fric_scale``: the traced grid values around it (for a raised scale also every raised
    grid value below it: more brightness generally widens the gap), plus the worst frame once saturated."""
    fr = int(round(fric_scale))
    g = _TV_GAP_GRID
    below = [x for x in g if x <= fr]
    above = [x for x in g if x >= fr]
    lo = below[-1] if below else g[0]
    hi = above[0] if above else g[-1]
    keys = {lo, hi}
    if fr > 0:
        keys |= {x for x in g if 0 <= x <= hi}
    pts = [pt for k in sorted(keys) for pt in _TV_GAP_FRONTIER[k]]
    if fr > 0 and hi >= TV_GAP_SATURATED:
        pts.append((0, 255))
    return pts


def tv_gap_index(f2_scale: float, f3_scale: float, fric_scale: float = 0) -> int:
    """The largest F3-F2 gap index (``f3 - f2 - 2`` above) TruVoice computes for a speaker with these scales,
    over the traced frication frames. The engine crashes from :data:`TV_GAP_TABLE` (118); the rule
    truvoice.f3_gap starts the crash tier :data:`TV_GAP_MARGIN` below that. Slot 0 ignores ``fric_scale``."""
    s2, s3 = int(round(f2_scale)), int(round(f3_scale))
    best = -(1 << 30)
    for f2c, f3c in _tv_gap_points(fric_scale):
        f3 = _tv_scaled(f3c, s3) >> 1
        f2 = (min(255, _tv_scaled(f2c, s2)) >> 2) + 16
        best = max(best, f3 - f2 - 2)
    return best


def tv_f3_max(f2_scale: float = -25, fric_scale: float = 0) -> int:
    """The highest F3 scale (%) below the crash tier for this F2 scale and consonant-noise scale (the stock F2
    scales run from -25 % (Male #4) to +36 % (Female #1))."""
    for v in range(-99, 1001):
        if tv_gap_index(f2_scale, v, fric_scale) >= TV_GAP_TABLE - TV_GAP_MARGIN:
            return v - 1
    return 1000


def _tv_gap(v: Mapping[str, float]) -> bool:
    return tv_gap_index(v['f2_scale'], v['f3_scale'], v['fric_scale']) >= TV_GAP_TABLE - TV_GAP_MARGIN


register_rule(Rule(
    'truvoice.f3_gap', ('f2_scale', 'f3_scale', 'fric_scale'), 'crash', _tv_gap,
    'F3 too far above F2 (a raised F3, a lowered F2 or brighter consonant noise) makes TruVoice index its frication '
    'amplitude table past the end and crash on some texts',
    evidence=('crash at gap index %d, crash tier from %d (margin %d). The model predicted the first crashing F3 of '
              'all 360 slot x paragraph pairs exactly, and the crashes at (F3 +22 %%, noise 6000), (+11 %%, F2 -40 %%, '
              '10000), (+40 %%, 2000), (+60 %%, -12000) and of F2 -150 %% on Male #3, Female #1 and #2; '
              % (TV_GAP_TABLE, TV_GAP_TABLE - TV_GAP_MARGIN, TV_GAP_MARGIN)) + _TV_SWEEP,
    defaults=(('f2_scale', -25.0), ('f3_scale', 25.0), ('fric_scale', 0.0)),
    assumed_text=(('f2_scale', '-25, the lowest stock value'), ('f3_scale', '25, the highest stock value'),
                  ('fric_scale', '0, stock'))))

# ---- L&H TTS3000 voice fonts (lh.transform) --------------------------------------------------------------------
_L('tts3000.pitch_semitones', 'Pitch shift', 'semitones', 'Shift of every speaker preset (4 table steps per semitone).',
   (-12.0, 12.0), (-24.0, 24.0), (-38.0, 38.0),
   evidence='presets stop at the safe offsets -88..+64 (lh-truvoice 5.2); 38 semitones moves any stock preset '
            'from one end to the other, so larger shifts change nothing', verified=False)
_L('tts3000.gain_db', 'Source level', 'dB', 'Moves every frame along the RMS table.', (-12.0, 6.0), (-24.0, 12.0),
   (-60.0, 40.0),
   evidence='lh-truvoice 6: +20 dB pins 30-73 % of the frames at the top of the RMS table, +100 all of them; '
            'beyond about -60/+40 dB nothing changes any more', verified=False)
_L('tts3000.breathiness', 'Breathiness', '', 'Aspiration amount p4 of voiced frames (-1..1).', (-1.0, 1.0),
   (-1.0, 1.0), (-1.0, 1.0), evidence='1 already moves p4 to the largest codable value (format bound)',
   verified=False)
_L('tts3000.speaker_pitch', 'Speaker pitch offset', 'table steps', 'vfSetSpkr pitch offset (48 = one octave).',
   (-48, 24), (-88, 64), (-88, 64), integer=True,
   bands=[Band(-_INF, -96, 'crash', 'access violation (Frf) or an endless loop (-112) at low tune steps'),
          Band(200, _INF, 'crash', 'an endless loop (Ged) at high tune steps')],
   evidence='lh-truvoice.md 5.2 [C], all 18 voices at tuneB 1/5/9; VoiceFont.validate keeps -88..+64')
_L('tts3000.speaker_rate', 'Speaker rate offset', '', 'vfSetSpkr rate offset (durations x (13 - tune - rate)/8).',
   (-4, 2), (-8, 3), (-8, 3), integer=True, evidence='lh-truvoice.md 5.4 (format bound)', verified=False)

# ---- character voices (character.CharacterVoice common fields; backends narrow them) ---------------------------
_L('character.pitch_semitones', 'Pitch', 'semitones', 'Baseline pitch relative to the base voice.',
   (-12.0, 12.0), (-24.0, 24.0), (-48.0, 48.0),
   evidence='outer envelope; TruVoice reaches 20..600 Hz, TTS3000 its preset offsets', verified=False)
_L('character.speed', 'Speed', 'x', 'Speaking rate as a factor of the base voice.', (0.5, 2.0), (0.25, 4.0),
   (0.1, 10.0), evidence='outer envelope; TruVoice reaches 46..1000 words/min', verified=False)
_L('character.formant_shift', 'Head size (formants)', 'x', 'Scales the formants (vocal-tract size).',
   (0.8, 1.25), (0.5, 2.0), (0.2, 4.0), evidence='outer envelope of the backends', verified=False)
_L('character.breathiness', 'Breathiness', '', 'Aspiration noise and open glottis (-1..1).', (-1.0, 1.0),
   (-1.0, 1.0), (-1.0, 1.0), evidence='a mixing amount (format bound)', verified=False)
