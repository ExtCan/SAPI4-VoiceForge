"""Character Voices: one streamlined workflow for MS Agent character voices on the two L&H engines.

The page drives :mod:`voiceforge.character` for L&H TTS3000 (the pack's nine languages) and L&H
TruVoice American English (the engine of Genie, Merlin, Peedy and Robby):

1. pick the engine (each engine shows whether it works on this computer, and why not) and a base
   voice;
2. start from a preset, or move the sliders. They are generated from ``Backend.parameters(voice)``:
   the basics first (pitch, speed, head size, breathiness, effect), the engine's own values in
   collapsible groups below;
3. type a line and preview it in a worker thread: B is the character, A the unchanged base voice,
   both rendered by the original engine;
4. save the character (``.vfchar``) and build it (a patched voice DLL when one is needed, plus the
   MS Agent settings);
5. use it in MS Agent: TTSModeID, the .acs Pitch and Speed, a ``\\Pit=..\\ \\Spd=..\\`` prefix and a
   VBScript / JScript example, each with a copy button; or write the administrator install script.

Nothing is installed by this page except through "Install now (admin)", which needs an elevated
VoiceForge, shows the plan and asks first. TruVoice's new-engine route also creates registry entries,
which only its script does, so that route is always installed by running the script.

How the controls map onto the character: a parameter key that names a
:class:`~voiceforge.character.CharacterVoice` field (:data:`FIELD_KEYS`) edits that field; every other
key lives in ``cv.params``. For TruVoice the raw speaker values are *derived* from the basic sliders
until you move one: then it becomes an override (drawn in the accent colour; its reset button removes
the override). For TTS3000 a value equal to its default is not stored.

TruVoice extras: the engine's hints (``settings(cv)['notes']``: an unused slot, slot-0 consonant
settings, raw values that may clip or click) appear under the validation message as the settings
change; "Check levels" runs ``level_report`` in a worker; build options that do nothing with the
current route (Mode slot for a one-mode engine, Engine modes for replace) are greyed out, and their
tooltips say why (:func:`inapplicable`).

Hooks the rest of the program calls: :meth:`CharactersPage.open_voice` (Library "Open"),
:meth:`CharactersPage.preview_voice` (Library "Listen" on TruVoice rows),
:meth:`CharactersPage.open_character` (Home, recent characters), ``on_engines`` (engine check) and
``unsaved_names`` (the quit guard and the window title).
"""
from __future__ import annotations

import datetime
import gc
import json
import logging
import math
import os
import re
import subprocess
import sys
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ... import paths
from ...errors import VoiceForgeError
from .. import audio, plots
from ..tooltip import get_tooltip, tip, tip_tabs
from ... import limits
from ..widgets import (ClipPlayer, FlowRow, ParamSlider, ScrollFrame, TextPanel, button, check, combo, copy_text,
                       entry, is_crash_error, radio, wrap_label)
from .base import Page
from .build import run_command_for

log = logging.getLogger('voiceforge.gui.characters')

__all__ = ['CharactersPage', 'normalize_param', 'group_title', 'sort_groups', 'neutral_character', 'FIELD_KEYS',
           'ENGINE_INFO', 'HELP_TOPICS', 'AGENT_TOPIC', 'write_plan_scripts', 'inapplicable', 'note_sentence',
           'levels_text']

#: (engine, title, what it is) in the order of the engine picker
ENGINE_INFO: List[Tuple[str, str, str]] = [
    ('tts3000', 'L&H TTS3000', 'the pack\'s 9 languages (British English, Dutch, French, German, Italian, '
                               'Japanese, Korean, Russian, Spanish)'),
    ('truvoice', 'L&H TruVoice', 'American English: the engine behind Genie, Merlin, Peedy and Robby'),
]
#: manual topic of each engine (the page's "?" button follows the selected engine)
HELP_TOPICS = {'tts3000': 'character-voices-tts3000', 'truvoice': 'character-voices-truvoice'}
#: manual topic about using a built character in MS Agent
AGENT_TOPIC = 'character-voice-in-ms-agent'
#: base voice a new character starts from
DEFAULT_VOICE = {'tts3000': 'eng/male', 'truvoice': 'Adult Male #1'}
#: parameter keys that edit CharacterVoice fields (every other key lives in ``cv.params``)
FIELD_KEYS = ('pitch_semitones', 'speed', 'formant_shift', 'breathiness', 'effect')
#: name of a new character
NEW_NAME = 'My character'

_GROUP_ORDER = ['basics', 'voice', 'pitch & speed', 'vocal tract', 'voice source',
                'voice quality (english voices only)', 'output', 'build']
_GROUP_TITLES = {
    'basics': 'Basics',
    'voice': 'Voice character',
    'pitch & speed': 'Pitch and speed (engine values)',
    'vocal tract': 'Vocal tract (engine values)',
    'voice source': 'Voice source (engine values)',
    'voice quality (english voices only)': 'Voice quality (English voices only)',
    'output': 'Output (engine values)',
    'build': 'Build options',
}
_GROUP_TIPS = {
    'basics': 'The common controls: pitch, speed, head size (formants), breathiness and, for TruVoice, an effect.',
    'voice': 'Speaker preset, intonation range and level of the TTS3000 voice.',
    'pitch & speed': 'The intonation range of the TruVoice speaker. Pitch and speed themselves are the Basics sliders.',
    'vocal tract': 'The raw formant and bandwidth values of the TruVoice speaker. They follow the Head size slider '
                   'until you change one.',
    'voice source': 'Glottal pulse, open quotient, aspiration, jitter, shimmer and voicing level of the TruVoice '
                    'speaker. Breathiness and the effects set some of them until you change one.',
    'voice quality (english voices only)': 'The voice-source table of the English TTS3000 voices (debug build). '
                                           'Other languages have no such table.',
    'output': 'Output tilt and the consonant-noise (frication) settings of the TruVoice speaker.',
    'build': 'How the character is built and installed.',
}


# =============================================================================================
# helpers (no Tk needed)
# =============================================================================================
def normalize_param(p: dict) -> dict:
    """One entry of ``Backend.parameters(voice)`` in the form the page uses.

    The two backends describe parameters slightly differently (TTS3000: ``kind`` and choices as
    ``{value, label}``; TruVoice: ``type`` and plain choice values). The result always has ``key,
    label, kind`` ('float' | 'int' | 'choice' | 'bool' | 'text'), ``min, max, default, step, unit,
    help, group`` (lower case) and ``choices`` as ``[(value, label)]``."""
    key = str(p['key'])
    kind = str(p.get('kind') or p.get('type') or 'float').lower()
    if kind not in ('float', 'int', 'choice', 'bool', 'text'):
        kind = 'float'
    choices: List[Tuple[Any, str]] = []
    for c in p.get('choices') or []:
        if isinstance(c, dict):
            v = c.get('value')
            choices.append((v, str(c.get('label', 'none' if v is None else v))))
        else:
            choices.append((c, 'none' if c is None else str(c)))
    lo, hi = p.get('min'), p.get('max')
    if kind in ('float', 'int') and (lo is None or hi is None):
        kind = 'text'
    step = p.get('step')
    if kind in ('float', 'int') and not step:
        step = 1 if kind == 'int' else (float(hi) - float(lo)) / 100.0
    group = str(p.get('group') or ('basics' if key in FIELD_KEYS else 'build' if key == 'mode' else 'voice')).lower()
    unit = str(p.get('unit') or '')
    help_text = str(p.get('help') or '')
    short = _SHORT_UNITS.get(unit, unit)
    if short != unit and unit:
        help_text = '%s. Unit: %s (%s)' % (help_text.strip().rstrip('.'), unit, short)
    out = {'key': key, 'label': str(p.get('label') or key), 'kind': kind, 'min': lo, 'max': hi,
           'default': p.get('default'), 'step': step, 'unit': short,
           'help': help_text, 'group': group, 'choices': choices,
           'max_length': p.get('max_length')}
    # extreme values mode (ARCHITECTURE 16): the backend's min/max follow the mode, normal_min/normal_max are
    # the normal range and ext_min/ext_max the engine's hard limits
    if kind in ('float', 'int'):
        nlo, nhi = p.get('normal_min'), p.get('normal_max')
        if nlo is not None and nhi is not None:
            out['min'], out['max'] = nlo, nhi
        elo, ehi = p.get('ext_min'), p.get('ext_max')
        if elo is not None and ehi is not None:
            out['ext'] = (elo, ehi)
    return out


def limit_key(engine: Optional[str], key: str) -> Optional[str]:
    """The :mod:`voiceforge.limits` key of a character parameter ('truvoice.f3_scale', 'character.speed'), or None."""
    for k in ('%s.%s' % (engine, key), 'character.%s' % key):
        if limits.has(k):
            return k
    return None


#: units shortened for the slider's unit column (the full unit goes into the tooltip)
_SHORT_UNITS = {'semitones': 'st', 'x/32766': 'raw', 'x/32768': 'raw'}


def spaced_tags(tags: str) -> str:
    """A tag prefix with a space between tags written back to back: ``\\Pit=69\\\\Spd=120\\`` becomes
    ``\\Pit=69\\ \\Spd=120\\``. Both forms work with TruVoice; TTS3000 needs the space, and the manual shows the
    spaced form for both engines."""
    return re.sub(r'\\\\(?=[A-Za-z])', lambda m: '\\ \\', tags)


def group_title(gid: str) -> str:
    """Heading of a parameter group."""
    return _GROUP_TITLES.get(gid, gid[:1].upper() + gid[1:])


def sort_groups(groups: Sequence[str]) -> List[str]:
    """Basics first, build options last, known groups in their usual order, others before 'build'."""
    def rank(g: str) -> Tuple[int, str]:
        if g in _GROUP_ORDER:
            return (_GROUP_ORDER.index(g) * 10, '')
        return (_GROUP_ORDER.index('build') * 10 - 5, g)
    return sorted(dict.fromkeys(groups), key=rank)


def neutral_character(cv: Any) -> Any:
    """The base voice of ``cv`` as a character with no changes (the "A" of the A/B preview). A TruVoice
    base keeps the stock identity (``install_as='replace'``), so no renamed copy is needed."""
    params = {'install_as': 'replace'} if cv.engine == 'truvoice' else {}
    return cv.copy(name=cv.name or 'base', pitch_semitones=0.0, speed=1.0, formant_shift=1.0, breathiness=0.0,
                   params=params, effect=None)


def write_plan_scripts(plan: Any, engine: str, folder: str, stem: str) -> Tuple[str, str]:
    """Write the install and uninstall scripts of a character install plan into ``folder``.

    TruVoice plans go through :mod:`voiceforge.tv.install` (its new-engine plan carries registry
    entries that the generic writer does not know); TTS3000 plans through :mod:`voiceforge.install`.
    Returns (install script, uninstall script)."""
    os.makedirs(folder, exist_ok=True)
    inst = os.path.join(folder, 'install_%s.ps1' % stem)
    uninst = os.path.join(folder, 'uninstall_%s.ps1' % stem)
    if engine == 'truvoice' or callable(getattr(plan, 'write_script', None)):
        from ...tv import install as tvi
        return tvi.write_install_script(plan, inst), tvi.write_uninstall_script(plan, uninst)
    from ... import install
    return install.write_install_script(plan, inst), install.write_uninstall_script(plan, uninst)


def _close(a: Any, b: Any, step: Optional[float]) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(float(a) - float(b)) < (float(step) / 2.0 if step else 1e-9)
    return a == b


def inapplicable(settings: Dict[str, Any]) -> Dict[str, str]:
    """Build options that do nothing with the resolved engine ``settings`` (TruVoice
    ``settings(cv)``), as {key: why}. The page greys these controls out:

    * Mode slot, for a one-mode new engine (Install as new-engine, Engine modes single): the
      character always sits in slot 0;
    * Engine modes, for Install as replace: the installed engine keeps its ten stock modes."""
    out: Dict[str, str] = {}
    route = settings.get('install_as')
    if route == 'new-engine' and settings.get('engine_modes') == 'single':
        out['slot'] = ('a one-mode engine (Install as new-engine, Engine modes single) always holds the character '
                       'in slot 0. Set Engine modes to all, or Install as to replace, to choose the slot.')
    elif route == 'replace':
        out['engine_modes'] = ('Engine modes only applies to a new engine; Install as replace keeps the ten modes '
                               'of the installed engine and changes the one in Mode slot.')
    return out


def note_sentence(note: str, labels: Optional[Dict[str, str]] = None) -> str:
    """An engine note ('slot 3 is not used: ...') as a sentence ('Slot 3 is not used: ....').

    ``labels`` ({key: slider label}) names raw parameter keys such as ``fric_scale`` the way the
    page shows them ('consonant noise brightness')."""
    note = ' '.join(str(note).split())
    if not note:
        return ''
    if labels:
        def name(m: 're.Match[str]') -> str:
            lab = labels.get(m.group(0))
            return lab[:1].lower() + lab[1:] if lab else m.group(0)
        note = re.sub(r'\b[a-z][a-z0-9]*_[a-z0-9_]+\b', name, note)
        head, sep, tail = note.partition(' has ')
        if sep and ' and ' in head and not re.search(r'[:;,]', head):      # 'x and y has' -> 'have'
            note = head + ' have ' + tail
    note = note[:1].upper() + note[1:]
    return note if note.endswith(('.', '!', '?')) else note + '.'


def levels_text(rep: Dict[str, Any]) -> Dict[str, str]:
    """``text`` and ``style`` of the label that shows a TruVoice ``level_report`` result."""
    peak = rep.get('peak_db')
    peak_s = '%.1f dBFS' % float(peak) if isinstance(peak, (int, float)) and math.isfinite(peak) else '?'
    n = int(rep.get('clipped') or 0)
    if not rep.get('ok', n == 0) or n:
        ratio = float(rep.get('clipped_ratio') or 0.0) * 100.0
        return {'text': '⚠ Clips: %d sample%s at full scale (%.3f %%) on the test sentences, peak %s. Lower the '
                        'breathiness, head size, aspiration, jitter or voicing level.'
                        % (n, '' if n == 1 else 's', ratio, peak_s), 'style': 'Err.TLabel'}
    if isinstance(peak, (int, float)) and peak > -1.0:
        return {'text': '✓ No clipping, but the peak is %s: close to full scale, so a louder line may clip.' % peak_s,
                'style': 'Warn.TLabel'}
    return {'text': '✓ Levels fine: peak %s on the test sentences, no clipping.' % peak_s, 'style': 'Ok.TLabel'}


# =============================================================================================
# controls
# =============================================================================================
class _Control:
    """One parameter control: a :class:`ParamSlider`, a choice box, a check box or a text box."""

    def __init__(self, page: 'CharactersPage', parent: tk.Misc, spec: dict):
        self.page = page
        self.spec = spec
        self.key = spec['key']
        self.kind = spec['kind']
        self.slider: Optional[ParamSlider] = None
        self.var: Optional[tk.Variable] = None
        self.reset_btn: Optional[ttk.Button] = None
        #: False while the setting does not apply (see :meth:`set_enabled`); ``why`` says why
        self.enabled = True
        self.why = ''
        self._changed_mark = False
        self._base_tips: Optional[Dict[str, str]] = None
        label = spec['label']
        if self.key.startswith('vq_') and label.lower().startswith('voice quality: '):
            label = label[len('voice quality: '):].capitalize()
        overridable = self.key not in FIELD_KEYS
        help_text = spec['help'] or label
        if self.kind in ('float', 'int'):
            lk = limit_key(page.engine, self.key)
            ext = spec.get('ext')
            if ext is None and lk is not None:
                rng = limits.get(lk).range
                ext = (rng.ext_lo, rng.ext_hi)
            s = ParamSlider(parent, label, float(spec['min']), float(spec['max']), float(spec['default']),
                            float(spec['step']), spec['unit'], help_text,
                            on_change=lambda v: page._changed(self.key, self._number(v)), label_width=16,
                            ext=(float(ext[0]), float(ext[1])) if ext is not None else None,
                            tier=(lambda v, _k=lk: page._tier(_k, v)) if lk is not None else None)
            self.slider = s
            self.frame: ttk.Frame = s
            self.label = s.label
            self.reset_btn = s.reset_btn
            if overridable:
                s.reset_btn.configure(command=lambda: page._clear_override(self.key))
                tip(s.reset_btn, 'Remove your value for %s: it goes back to %s.' % (
                    label.lower(), 'what the Basics sliders give' if page.derived else 'the default (%s)'
                    % s.text.get()))
            return
        self.frame = ttk.Frame(parent)
        self.label = ttk.Label(self.frame, text=label, width=16, anchor='w', justify='left')
        self.label.configure(wraplength=max(40, self.label.winfo_reqwidth() - 2))
        self.label.grid(row=0, column=0, sticky='w')
        tip(self.label, help_text)
        if self.kind == 'choice':
            self.var = tk.StringVar()
            labels = [lab for _, lab in spec['choices']]
            default = self._label_for(spec['default'])
            self.widget: tk.Misc = combo(self.frame, self.var, labels, '%s\nDefault: %s.' % (help_text, default),
                                         width=max(12, min(34, max([len(x) for x in labels] or [12]) + 2)))
            self.widget.grid(row=0, column=1, sticky='w', padx=(4, 6))
            self.widget.bind('<<ComboboxSelected>>', lambda e: page._changed(self.key, self._value_for(self.var.get())))
        elif self.kind == 'bool':
            self.var = tk.BooleanVar(value=bool(spec['default']))
            self.widget = check(self.frame, 'on', self.var, '%s\nDefault: %s.' % (help_text, 'on' if spec['default']
                                                                                 else 'off'),
                                command=lambda: page._changed(self.key, bool(self.var.get())))
            self.widget.grid(row=0, column=1, sticky='w', padx=(4, 6))
        else:
            self.var = tk.StringVar(value=str(spec['default'] or ''))
            n = spec.get('max_length')
            self.widget = entry(self.frame, self.var, '%s%s' % (help_text, ' At most %d characters.' % n if n else ''),
                                width=24)
            self.widget.grid(row=0, column=1, sticky='w', padx=(4, 6))
            self.var.trace_add('write', lambda *a: page._changed(self.key, self.var.get()))
        self.reset_btn = button(self.frame, '↺', lambda: page._clear_override(self.key),
                                'Remove your value for %s: back to %s.' % (label.lower(), 'the default'),
                                style='Small.TButton', width=3)
        self.reset_btn.grid(row=0, column=2, sticky='w')
        self.frame.columnconfigure(3, weight=1)

    # ---------------------------------------------------------------- values
    def _number(self, v: float) -> Any:
        return int(round(v)) if self.kind == 'int' else round(float(v), 6)

    def _label_for(self, value: Any) -> str:
        for v, lab in self.spec['choices']:
            if v == value or (v is not None and value is not None and str(v) == str(value)):
                return lab
        return 'none' if value is None else str(value)

    def _value_for(self, label: str) -> Any:
        for v, lab in self.spec['choices']:
            if lab == label:
                return v
        return label

    def get(self) -> Any:
        if self.slider is not None:
            return self._number(self.slider.value)
        if self.kind == 'choice':
            return self._value_for(self.var.get())
        if self.kind == 'bool':
            return bool(self.var.get())
        return self.var.get()

    def set(self, value: Any) -> None:
        """Show ``value`` without reporting a change."""
        if self.slider is not None:
            try:
                self.slider.set(float(value))
            except (TypeError, ValueError):
                self.slider.set(self.slider.default)
        elif self.kind == 'choice':
            self.var.set(self._label_for(value))
        elif self.kind == 'bool':
            self.var.set(bool(value))
        else:
            self.var.set('' if value is None else str(value))

    def mark(self, changed: bool) -> None:
        """Draw the label in the accent colour when the value differs from the base voice (muted while
        the setting does not apply)."""
        self._changed_mark = changed
        try:
            self.label.configure(style='Sub.TLabel' if not self.enabled else 'Link.TLabel' if changed else 'TLabel')
        except tk.TclError:
            pass

    def _inputs(self) -> List[tk.Misc]:
        """The widgets that take the value (disabled while the setting does not apply)."""
        if self.slider is not None:
            return [self.slider.scale, self.slider.box]
        return [self.widget]

    def set_enabled(self, enabled: bool, why: str = '') -> None:
        """Grey the control out while its setting does not apply to the character; the tooltips of
        the label and the input then start with ``why``. The reset button stays usable, so a value
        set earlier can still be removed."""
        why = '' if enabled else why
        if enabled == self.enabled and why == self.why:
            return
        widgets = [self.label] + self._inputs()
        if self._base_tips is None:
            self._base_tips = {str(w): get_tooltip(w) for w in widgets}
        self.enabled, self.why = enabled, why
        for w in self._inputs():
            try:
                w.state(['!disabled'] if enabled else ['disabled'])
            except tk.TclError:
                pass
        for w in widgets:
            base = self._base_tips.get(str(w), '')
            tip(w, base if enabled else 'Not used with the current settings: %s\n\n%s' % (why, base))
        self.mark(self._changed_mark)

    def dispose(self) -> None:
        """Break the reference cycles of this control (call before its widgets are destroyed)."""
        if self.slider is not None:
            self.slider.on_change = None
        if self.var is not None:
            try:
                for mode, cb in self.var.trace_info():
                    self.var.trace_remove(mode, cb)
            except tk.TclError:
                pass
        self.page = None                                        # type: ignore[assignment]


class _Group:
    """A titled block of controls; every group but Basics folds."""

    def __init__(self, parent: tk.Misc, gid: str, opened: bool, collapsible: bool, on_toggle: Callable[[str, bool], None]):
        self.gid = gid
        self.opened = opened or not collapsible
        self.on_toggle = on_toggle
        self.frame = ttk.Frame(parent)
        head = ttk.Frame(self.frame)
        head.pack(fill='x', pady=(10, 3))
        head.columnconfigure(1, weight=1)
        tip_text = _GROUP_TIPS.get(gid, group_title(gid))
        self.btn: Optional[ttk.Button] = None
        if collapsible:
            self.btn = button(head, '▼' if self.opened else '▶', self.toggle, 'Show or hide this group. ' + tip_text,
                              style='Small.TButton', width=3)
            self.btn.grid(row=0, column=0, sticky='w', padx=(0, 6))
        self.title = wrap_label(ttk.Label(head, text=group_title(gid), style='Section.TLabel'), chars=12)
        self.title.grid(row=0, column=1, sticky='ew')
        tip(self.title, tip_text)
        if collapsible:
            self.title.bind('<Button-1>', lambda e: self.toggle())
        self.count = ttk.Label(head, text='', style='Small.TLabel')
        self.count.grid(row=0, column=2, sticky='e', padx=(10, 0))
        self.body = ttk.Frame(self.frame)
        self.body.columnconfigure(0, weight=1)
        if self.opened:
            self.body.pack(fill='x')

    def toggle(self) -> None:
        self.opened = not self.opened
        if self.opened:
            self.body.pack(fill='x')
        else:
            self.body.pack_forget()
        if self.btn is not None:
            self.btn.configure(text='▼' if self.opened else '▶')
        self.on_toggle(self.gid, self.opened)

    def set_count(self, n: int) -> None:
        self.count.configure(text=('%d changed' % n) if n else '')


# =============================================================================================
# the page
# =============================================================================================
class CharactersPage(Page):
    key = 'characters'
    title = 'Character Voices'
    subtitle = 'Pick an L&H engine and a voice, shape it, preview it, then build it and use it in MS Agent.'
    help_topic = HELP_TOPICS['tts3000']
    nav_tip = ('Make MS Agent character voices with the L&H engines: TTS3000 (9 languages) and TruVoice '
               '(American English, the voices of Genie, Merlin, Peedy and Robby).')

    # ------------------------------------------------------------------ construction
    def build(self, body: ttk.Frame) -> None:
        self.backends: Dict[str, Any] = {}
        self.avail: Dict[str, dict] = {}
        self.voices: Dict[str, List[dict]] = {}
        self.load_errors: Dict[str, str] = {}
        self.loaded = False
        self._loading = False
        self._pending: Optional[Callable[[], None]] = None
        self.engine: Optional[str] = None
        self.cv: Any = None
        self.path: Optional[str] = None
        self.modified = False
        self.specs: Dict[str, dict] = {}
        self.controls: Dict[str, _Control] = {}
        self.groups: Dict[str, _Group] = {}
        self._open_groups: Dict[str, bool] = {}
        self._quiet = False
        self._refresh_after: Optional[str] = None
        self._presets: List[dict] = []
        self._tiles: List[ttk.Button] = []
        self._tile_cols = 0
        self._preset_cache: Dict[Tuple[str, str], List[dict]] = {}
        self._a_cache: Dict[Tuple[str, str, str], Tuple[np.ndarray, int]] = {}
        self._clips: Dict[str, Optional[Tuple[np.ndarray, int]]] = {'a': None, 'b': None}
        self.built: Optional[dict] = None
        self.built_key: Optional[str] = None
        self.built_at: Optional[str] = None
        self.plan: Any = None
        self.script: Optional[str] = None
        self.uninstall_script: Optional[str] = None
        self.agent: Dict[str, Any] = {}
        self.problems: List[str] = []
        self._out_auto = ''
        self._text_auto = ''
        self._build_job = None
        self.notes: List[str] = []
        self._levels_key: Optional[str] = None
        self._levels_running = False
        self._plot_after: Optional[str] = None
        self._plot_sizes: Dict[str, Tuple[int, int]] = {}
        body.columnconfigure(0, weight=6)
        body.columnconfigure(1, weight=5)
        body.rowconfigure(1, weight=1)
        self._build_top(body)
        self._build_left(body)
        self._build_right(body)

    def _build_top(self, body: ttk.Frame) -> None:
        top = ttk.Frame(body)
        top.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 6))
        top.columnconfigure(3, weight=1)
        ttk.Label(top, text='1  Engine', style='Section.TLabel').grid(row=0, column=0, rowspan=2, sticky='nw',
                                                                     padx=(0, 12))
        self.engine_var = tk.StringVar(value='')
        self.engine_radios: Dict[str, ttk.Radiobutton] = {}
        self.engine_marks: Dict[str, ttk.Label] = {}
        self.engine_whys: Dict[str, ttk.Label] = {}
        for i, (name, title, what) in enumerate(ENGINE_INFO):
            r = radio(top, title, self.engine_var, name, 'Make a %s character: %s.' % (title, what),
                      command=lambda n=name: self.select_engine(n))
            r.grid(row=i, column=1, sticky='w', pady=1)
            self.engine_radios[name] = r
            mark = ttk.Label(top, text='…', width=2)
            mark.grid(row=i, column=2, sticky='w', padx=(8, 2))
            why = wrap_label(ttk.Label(top, text='checking…', style='Small.TLabel', anchor='w'))
            why.grid(row=i, column=3, sticky='ew')
            tip(mark, lambda n=name: self._avail_tip(n))
            tip(why, lambda n=name: self._avail_tip(n))
            self.engine_marks[name] = mark
            self.engine_whys[name] = why
        self.recheck_btn = button(top, 'Check again', self.reload, 'Look for the engines and their voices again (for '
                                  'example after installing TruVoice or building tools\\lhtext).', style='Small.TButton')
        self.recheck_btn.grid(row=0, column=4, sticky='ne')
        row2 = FlowRow(top, gap=14)
        row2.grid(row=2, column=0, columnspan=5, sticky='ew', pady=(8, 0))
        vf = row2.add(ttk.Frame(row2))
        ttk.Label(vf, text='2  Voice', style='Section.TLabel').pack(side='left', padx=(0, 12))
        self.voice_var = tk.StringVar()
        self.voice_box = combo(vf, self.voice_var, [], 'The base voice the character starts from. TTS3000: language '
                               'and gender (the stock voice of the pack). TruVoice: one of the ten speakers. Changing it '
                               'keeps your pitch, speed, head size and breathiness. A preset (step 3) sets the voice '
                               'too.', width=30)
        self.voice_box.pack(side='left')
        self.voice_box.bind('<<ComboboxSelected>>', lambda e: self._voice_selected())
        nf = row2.add(ttk.Frame(row2))
        ttk.Label(nf, text='Name').pack(side='left', padx=(0, 4))
        self.name_var = tk.StringVar(value=NEW_NAME)
        self.name_entry = entry(nf, self.name_var, 'Name of the character (at most 80 characters). It names the saved '
                                'file and the build folder. TruVoice: it is also the SAPI mode name, and it fixes the '
                                'character\'s TTSModeID (renaming gives a new GUID).', width=18)
        self.name_entry.pack(side='left')
        self.name_var.trace_add('write', lambda *a: self._field_text('name', self.name_var.get()))
        df = row2.add(ttk.Frame(row2))
        ttk.Label(df, text='Note').pack(side='left', padx=(0, 4))
        self.desc_var = tk.StringVar()
        entry(df, self.desc_var, 'A short description, saved with the character (for your own lists).',
              width=18).pack(side='left')
        self.desc_var.trace_add('write', lambda *a: self._field_text('description', self.desc_var.get()))

    def _build_left(self, body: ttk.Frame) -> None:
        left = ttk.Frame(body)
        left.grid(row=1, column=0, sticky='nsew', padx=(0, 6))
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)
        self.scroll = ScrollFrame(left)
        self.scroll.grid(row=0, column=0, sticky='nsew')
        inner = self.scroll.inner
        inner.columnconfigure(0, weight=1)
        head = ttk.Frame(inner)
        head.grid(row=0, column=0, sticky='ew')
        head.columnconfigure(1, weight=1)
        ttk.Label(head, text='3  Presets', style='Section.TLabel').grid(row=0, column=0, sticky='w')
        self.preset_hint = wrap_label(ttk.Label(head, text='', style='Small.TLabel'), chars=12)
        self.preset_hint.grid(row=0, column=1, sticky='ew', padx=(10, 0))
        self.preset_frame = ttk.Frame(inner)
        self.preset_frame.grid_propagate(False)
        self.preset_frame.bind('<Configure>', lambda e: self._grid_tiles(e.width), add='+')
        self.preset_frame.grid(row=1, column=0, sticky='ew', pady=(4, 0))
        self.preset_desc = wrap_label(ttk.Label(inner, text='', style='Sub.TLabel', justify='left'), margin=16)
        self.preset_desc.grid(row=2, column=0, sticky='ew', pady=(4, 0))
        self.params_frame = ttk.Frame(inner)
        self.params_frame.grid(row=3, column=0, sticky='ew')
        self.params_frame.columnconfigure(0, weight=1)
        self.loading_label = ttk.Label(self.params_frame, text='Loading the engines and their voices…',
                                       style='Sub.TLabel')
        self.loading_label.grid(row=0, column=0, sticky='w', pady=12)
        self.valid_label = wrap_label(ttk.Label(inner, text='', justify='left'), margin=16)
        self.valid_label.grid(row=4, column=0, sticky='ew', pady=(10, 0))
        # hints of the engine (TruVoice: settings that build but may clip, click or have no effect),
        # updated with the validation as the settings change
        self.notes_label = wrap_label(ttk.Label(inner, text='', style='Warn.TLabel', justify='left'), margin=16)
        self.notes_label.grid(row=5, column=0, sticky='ew', pady=(4, 0))
        tip(self.notes_label, 'Hints about the current settings: they build, but may clip, click or have no effect. '
                              'They are also listed in the build report.')
        self.notes_label.grid_remove()
        lv = ttk.Frame(inner)
        lv.grid(row=6, column=0, sticky='ew', pady=(6, 0))
        lv.columnconfigure(1, weight=1)
        self.levels_row = lv
        self.levels_btn = button(lv, 'Check levels', self.check_levels, 'Render the character on five test sentences '
                                 '(loud vowels, /h/ and hiss) with the original engine and measure the peak level and '
                                 'any clipping. Takes a few seconds. A guide for loud passages, not a guarantee for '
                                 'every text.', style='Small.TButton')
        self.levels_btn.grid(row=0, column=0, sticky='nw')
        self.levels_label = wrap_label(ttk.Label(lv, text='', style='Small.TLabel', justify='left'), minimum=80,
                                       chars=10)
        self.levels_label.grid(row=0, column=1, sticky='ew', padx=(8, 0))
        tip(self.levels_label, 'Result of the last level check: the peak level on the test sentences and how many '
                               'samples reach full scale (clip).')
        lv.grid_remove()
        self.summary_label = wrap_label(ttk.Label(inner, text='', style='Sub.TLabel', justify='left'), margin=16)
        self.summary_label.grid(row=7, column=0, sticky='ew', pady=(6, 8))
        bar = FlowRow(left, gap=4)
        bar.grid(row=1, column=0, sticky='ew', pady=(8, 0))
        bar.add(button(bar, 'New', self.new_character, 'Start a new character from the selected base voice with no '
                       'changes (asks first when the current one has unsaved edits).', width=5))
        bar.add(button(bar, 'Open…', self.open_dialog, 'Open a saved character (.vfchar). Ctrl+O on this page.',
                       width=7))
        self.save_btn = bar.add(button(bar, 'Save', lambda: self.save(), 'Save the character to its .vfchar file (asks '
                                       'for a file name the first time). Nothing is built or installed. Ctrl+S on this '
                                       'page.', style='Accent.TButton', width=6))
        bar.add(button(bar, 'Save as…', lambda: self.save(ask=True), 'Save the character under a new .vfchar file '
                       'name.', width=8))
        bar.add(button(bar, 'Reset', self.reset_all, 'Set every control back to the base voice (keeps the engine, '
                       'voice, name and text).', width=6))
        self.file_label = ttk.Label(left, text='', style='Small.TLabel')
        self.file_label.grid(row=2, column=0, sticky='w', pady=(2, 0))

    def _build_right(self, body: ttk.Frame) -> None:
        nb = ttk.Notebook(body)
        nb.grid(row=1, column=1, sticky='nsew')
        self.notebook = nb
        self._build_preview_tab(nb)
        self._build_build_tab(nb)
        self._build_agent_tab(nb)
        tip_tabs(nb, {self.tab_preview: 'Step 4: hear the character (B) next to its unchanged base voice (A).',
                      self.tab_build: 'Step 5: build the character into a folder and write the administrator script '
                                      'that installs it (when an install is needed).',
                      self.tab_agent: 'Step 6: what to give your MS Agent character: the TTSModeID, the .acs Pitch and '
                                      'Speed, a tag prefix and an example script.'})

    def _build_preview_tab(self, nb: ttk.Notebook) -> None:
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text='4  Preview')
        self.tab_preview = f
        f.columnconfigure(0, weight=1)
        # spare height goes half to the two spectrograms (a 74 px one crowds its kHz labels), half to the info
        f.rowconfigure(4, weight=1)
        f.rowconfigure(6, weight=1)
        f.rowconfigure(7, weight=2)
        ttk.Label(f, text='What the character says:').grid(row=0, column=0, sticky='w')
        self.text_panel = TextPanel(f, self.app, height=3, readonly=False, wrap='word', width=28,
                                    tooltip='The line the preview speaks. It is saved with the character as its sample '
                                            'text. The tags \\Pit=..\\ and \\Spd=..\\ change pitch and speed (separate '
                                            'two tags with a space); TruVoice also knows \\Pau=500\\ (a pause in ms) '
                                            'and \\Emp\\ (stress the next word).')
        self.text_panel.grid(row=1, column=0, sticky='ew', pady=(2, 6))
        self.text_panel.text.bind('<<Modified>>', self._text_modified)
        acts = FlowRow(f)
        acts.grid(row=2, column=0, sticky='ew')
        self.preview_btn = acts.add(button(acts, '▶ Preview', self.preview, 'Render the line with the character (B) '
                                           'through the original engine and play it; with A/B also with the unchanged '
                                           'base voice (A). TTS3000: the first preview of a head-size or breathiness '
                                           'change builds a patched voice (5-10 s); later previews take under a '
                                           'second.', style='Accent.TButton'))
        acts.add(button(acts, '■ Stop', self.app.stop_audio, 'Stop playback.'))
        self.compare_var = tk.BooleanVar(value=True)
        acts.add(check(acts, 'A/B with the base voice', self.compare_var, 'Also render the base voice with no changes '
                       '(A), to compare. It is rendered once per voice and line, then reused.',
                       command=self._draw_clips), gap=12)
        self.player_a = ClipPlayer(f, self.app, 'A  base voice', 'the base voice')
        self.player_a.grid(row=3, column=0, sticky='ew', pady=(10, 2))
        self.canvas_a = tk.Canvas(f, height=74, width=240, highlightthickness=1, borderwidth=0)
        self.canvas_a._vf_role = 'plot'
        self.canvas_a.grid(row=4, column=0, sticky='nsew')
        tip(self.canvas_a, 'Spectrogram of A, the base voice (0 to 5.5 kHz). Formants are the dark horizontal bands.')
        self.player_b = ClipPlayer(f, self.app, 'B  character', 'the character', style='Accent.TButton')
        self.player_b.grid(row=5, column=0, sticky='ew', pady=(8, 2))
        self.canvas_b = tk.Canvas(f, height=74, width=240, highlightthickness=1, borderwidth=0)
        self.canvas_b._vf_role = 'plot'
        self.canvas_b.grid(row=6, column=0, sticky='nsew')
        tip(self.canvas_b, 'Spectrogram of B, the character. A bigger head moves the formant bands down, a smaller '
                           'head moves them up.')
        self.preview_info = TextPanel(f, self.app, height=5, width=28, tooltip='How the preview was made: the engine '
                                      'route, the length and peak level of each clip, and what the build will contain.')
        self.preview_info.grid(row=7, column=0, sticky='nsew', pady=(8, 0))
        self.preview_info.set('Press Preview to hear the character. Hover over any control to see what it does.',
                              'muted')
        for c in (self.canvas_a, self.canvas_b):       # a resized canvas is drawn again at its new size
            c.bind('<Configure>', self._plot_configured, add='+')
        self._draw_clips()                              # the placeholders, before the first preview

    def _build_build_tab(self, nb: ttk.Notebook) -> None:
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text='5  Build & install')
        self.tab_build = f
        f.columnconfigure(1, weight=1)
        f.rowconfigure(4, weight=1)
        f.rowconfigure(6, weight=1)
        ttk.Label(f, text='Build folder').grid(row=0, column=0, sticky='w')
        self.out_var = tk.StringVar()
        entry(f, self.out_var, 'Where Build writes the character: the patched voice DLL (when one is needed), '
              '<name>.vfchar, agent.json with the MS Agent settings, build.json, and the install scripts. Nothing is '
              'installed.', width=14).grid(row=0, column=1, sticky='ew', padx=6)
        button(f, 'Browse…', self.choose_out_dir, 'Choose the build folder.').grid(row=0, column=2, sticky='e')
        acts = FlowRow(f)
        acts.grid(row=1, column=0, columnspan=3, sticky='ew', pady=(8, 4))
        self.build_btn = acts.add(button(acts, 'Build', self.build_character, 'Build the character into the build '
                                         'folder: a patched copy of the engine or voice DLL when the timbre changed, '
                                         'plus the MS Agent settings. TTS3000 designs with a head-size or breathiness '
                                         'change take 5-10 s.', style='Accent.TButton'))
        self.open_out_btn = acts.add(button(acts, 'Open folder', self.open_out_dir, 'Show the build folder in '
                                                                                   'Explorer.'))
        self.build_state = acts.add(ttk.Label(acts, text='not built yet', style='Small.TLabel'), gap=12)
        self.build_progress = ttk.Progressbar(f, mode='determinate', maximum=1.0, value=0.0)
        self.build_progress.grid(row=2, column=0, columnspan=3, sticky='ew')
        tip(self.build_progress, 'Progress of the build.')
        self.build_msg = ttk.Label(f, text='', style='Small.TLabel')
        self.build_msg.grid(row=3, column=0, columnspan=3, sticky='w', pady=(2, 4))
        self.build_report = TextPanel(f, self.app, height=5, width=28, tooltip='What the build wrote: files, the mode '
                                      'GUID and notes about installing.')
        self.build_report.grid(row=4, column=0, columnspan=3, sticky='nsew')
        inst = ttk.LabelFrame(f, text='Install for MS Agent (administrator)', padding=8)
        inst.grid(row=5, column=0, columnspan=3, sticky='ew', pady=(10, 0))
        inst.columnconfigure(0, weight=1)
        self.install_note = wrap_label(ttk.Label(inst, text='', style='Sub.TLabel', justify='left'))
        self.install_note.grid(row=0, column=0, sticky='ew')
        ib = FlowRow(inst)
        ib.grid(row=1, column=0, sticky='ew', pady=(6, 0))
        self.script_btn = ib.add(button(ib, 'Write install script…', self.write_scripts, 'Plan the install and write '
                                        'install_<name>.ps1 and uninstall_<name>.ps1 into a folder you choose (builds '
                                        'first when needed). Nothing is installed until you run the script as '
                                        'administrator.', style='Accent.TButton'))
        self.copy_cmd_btn = ib.add(button(ib, 'Copy run command', self.copy_command, 'Copy the command that runs the '
                                          'install script; paste it into PowerShell opened as administrator.'))
        self.install_btn = ib.add(button(ib, 'Install now (admin)…', self.install_now, 'Install directly from '
                                         'VoiceForge. Works only when VoiceForge runs as administrator, shows the plan '
                                         'and asks first. TruVoice characters installed as a new engine always need '
                                         'the script (it also creates registry entries).'))
        self.plan_panel = TextPanel(f, self.app, height=5, mono=True, wrap='none', width=28,
                                    tooltip='The install plan: the modes SAPI 4 will list and every step the script '
                                            'performs.')
        self.plan_panel.grid(row=6, column=0, columnspan=3, sticky='nsew', pady=(6, 0))

    def _build_agent_tab(self, nb: ttk.Notebook) -> None:
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text='6  Use in MS Agent')
        self.tab_agent = f
        f.columnconfigure(0, weight=1)
        f.rowconfigure(13, weight=1)
        self.agent_state = wrap_label(ttk.Label(f, text='', style='Sub.TLabel', justify='left'))
        self.agent_state.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 4))
        self.guid_var = tk.StringVar()
        self.mode_var = tk.StringVar()
        self.acs_var = tk.StringVar()
        self.tags_var = tk.StringVar()
        rows = [('TTSModeID', self.guid_var, 'The SAPI 4 mode GUID of the character: Character.TTSModeID = "{...}" makes '
                 'an MS Agent character speak with it (after the install, when one is needed).', 'GUID'),
                ('Voice (mode)', self.mode_var, 'The TTS mode name SAPI 4 programs list for this character; pick it as the '
                 'character\'s voice in the Agent Character Editor.', 'mode name'),
                ('.acs Pitch / Speed', self.acs_var, 'The Pitch and Speed to store in the character (.acs) file, or to set '
                 'at run time. MS Agent passes them to the engine.', 'Pitch and Speed'),
                ('Tag prefix', self.tags_var, 'SAPI tags that give the same pitch and speed when you cannot edit the '
                 '.acs: put them at the start of every Speak text. The .acs values are exact; with the tags the L&H '
                 'engines can time a sentence very slightly differently.', 'tag prefix')]
        row = 1
        for label, var, tip_text, what in rows:            # label above, value + copy button below (fits narrow)
            ttk.Label(f, text=label, style='Small.TLabel').grid(row=row, column=0, columnspan=2, sticky='w',
                                                                pady=(4, 0))
            e = ttk.Entry(f, textvariable=var, state='readonly', font='VFMono', width=24)
            e.grid(row=row + 1, column=0, sticky='ew', padx=(0, 6))
            tip(e, tip_text)
            button(f, 'Copy', lambda v=var, w=what: self._copy(v.get(), w), 'Copy the %s.' % what,
                   style='Small.TButton', width=5).grid(row=row + 1, column=1, sticky='e')
            row += 2
        self.agent_notes = wrap_label(ttk.Label(f, text='', style='Small.TLabel', justify='left'))
        self.agent_notes.grid(row=10, column=0, columnspan=2, sticky='ew', pady=(6, 4))
        lg = FlowRow(f)
        lg.grid(row=11, column=0, columnspan=2, sticky='ew', pady=(4, 4))
        self.lang_var = tk.StringVar(value='VBScript')
        lb = lg.add(combo(lg, self.lang_var, ['VBScript', 'JScript'], 'Language of the example script. Save VBScript as '
                          'a .vbs file and run it with the 32-bit script host: '
                          'C:\\Windows\\SysWOW64\\cscript.exe name.vbs', width=9))
        lg.add(button(lg, 'Copy script', lambda: self._copy(self.snippet.get(), 'example script'), 'Copy the example '
                      'script.'))
        lb.bind('<<ComboboxSelected>>', lambda e: self._show_snippet())
        lg.add(button(lg, 'How to use it…', lambda: self.app.open_manual(AGENT_TOPIC), 'Open the manual: using a '
                      'character voice in MS Agent (.acs pitch and speed, tags, TTSModeID).'))
        self.snippet = TextPanel(f, self.app, height=8, mono=True, wrap='none', width=28,
                                 tooltip='Example script: loads Merlin and makes him speak with this character (after '
                                         'the install, when one is needed). MS Agent must be installed.')
        self.snippet.grid(row=13, column=0, columnspan=2, sticky='nsew')

    # ------------------------------------------------------------------ lifecycle
    def on_show(self) -> None:
        if not self.loaded and not self._loading:
            self.reload()

    def on_engines(self, info: dict) -> None:
        """Engine check finished: use the character backends' verdicts."""
        chars = info.get('characters') or {}
        changed = False
        for name, a in chars.items():
            if isinstance(a, dict) and self.avail.get(name) != a:
                self.avail[name] = dict(a)
                changed = True
        if changed and self.loaded:
            self._show_availability()
            self._update_buttons()

    def on_theme(self) -> None:
        self._draw_clips()

    def reload(self, then: Optional[Callable[[], None]] = None) -> None:
        """Find the backends, their availability and their voices (in a worker)."""
        if then is not None:
            self._pending = then
        if self._loading:
            return
        self._loading = True
        for name in self.engine_marks:
            self.engine_marks[name].configure(text='…', style='TLabel')
            self.engine_whys[name].configure(text='checking…', style='Small.TLabel')

        def work(job) -> dict:
            from ... import character as C
            out: Dict[str, Any] = {'backends': {}, 'avail': {}, 'voices': {}, 'errors': {}}
            found = C.backends()
            out['errors'] = dict(C.backend_errors())
            for name, b in found.items():
                job.progress(None, 'checking %s' % name)
                try:
                    out['avail'][name] = dict(b.available())
                except Exception as e:                          # a backend must not break the page
                    out['avail'][name] = {'ok': False, 'why': str(e)}
                try:
                    out['voices'][name] = [dict(v) for v in b.voices()]
                except Exception as e:
                    out['voices'][name] = []
                    out['errors'][name] = 'cannot list its voices: %s' % e
                out['backends'][name] = b
            return out

        def done(out: dict) -> None:
            self._loading = False
            self.loaded = True
            self.backends = out['backends']
            self.avail.update(out['avail'])
            self.voices = out['voices']
            self.load_errors = out['errors']
            self.loading_label.grid_remove()
            self._show_availability()
            pending, self._pending = self._pending, None
            if pending is not None:
                pending()
            elif self.engine and self.cv is not None and self.engine in self.backends:
                self.select_engine(self.engine, cv=self.cv, ask=False, keep_state=True)
            else:
                first = next((n for n, _, _ in ENGINE_INFO if self.voices.get(n)), None)
                if first:
                    self.select_engine(first, ask=False)
            self._update_buttons()

        def failed(job) -> None:
            self._loading = False
            self.loading_label.configure(text='The character engines could not be loaded: %s' % job.error,
                                         style='Err.TLabel')
            self.app.show_job_error(job)
        self.app.run_job('loading the character engines', work, done, on_error=failed, cancellable=False,
                         busy=[self.recheck_btn])

    def _avail_tip(self, name: str) -> str:
        title = dict((n, t) for n, t, _ in ENGINE_INFO).get(name, name)
        a = self.avail.get(name)
        if name in self.load_errors and name not in self.backends:
            return '%s is not available: %s' % (title, self.load_errors[name])
        if not a:
            return 'Checking whether %s works on this computer…' % title
        lines = ['%s: %s' % (title, 'ready' if a.get('ok') else 'not available'), a.get('why') or '']
        if a.get('ok'):
            lines.append('Previews and builds use the original engine.')
        else:
            lines.append('You can still design and save characters; preview and build need the engine.')
        if self.load_errors.get(name):
            lines.append(self.load_errors[name])
        return '\n'.join(x for x in lines if x)

    def _show_availability(self) -> None:
        for name, _title, _what in ENGINE_INFO:
            mark, why, r = self.engine_marks[name], self.engine_whys[name], self.engine_radios[name]
            if name not in self.backends:
                mark.configure(text='✗', style='Err.TLabel')
                why.configure(text='not available: %s' % (self.load_errors.get(name) or 'its backend module is missing'),
                              style='Err.TLabel')
                r.state(['disabled'])
                continue
            r.state(['!disabled'])
            a = self.avail.get(name) or {}
            ok = bool(a.get('ok'))
            mark.configure(text='✓' if ok else '✗', style='Ok.TLabel' if ok else 'Err.TLabel')
            text = ('ready: ' if ok else 'not available: ') + (a.get('why') or '')
            if not self.voices.get(name):
                text += ' (no voices found%s)' % (': ' + self.load_errors[name] if name in self.load_errors else '')
            why.configure(text=text if len(text) < 150 else text[:147] + '…', style='Small.TLabel' if ok else 'Err.TLabel')

    def available(self, engine: Optional[str] = None) -> bool:
        a = self.avail.get(engine or self.engine or '') or {}
        return bool(a.get('ok'))

    @property
    def backend(self) -> Any:
        return self.backends.get(self.engine or '')

    @property
    def derived(self) -> bool:
        """True when the engine's raw values follow the basic sliders until overridden (TruVoice)."""
        return callable(getattr(self.backend, 'settings', None))

    # ------------------------------------------------------------------ engine / voice / character
    def _voice_list(self, engine: Optional[str] = None) -> List[dict]:
        return self.voices.get(engine or self.engine or '', [])

    def _voice_label(self, vid: str) -> str:
        return next((v.get('label') or v['id'] for v in self._voice_list() if v['id'] == vid), vid)

    def _voice_info(self, vid: Optional[str] = None) -> dict:
        vid = vid or (self.cv.voice if self.cv is not None else '')
        return next((v for v in self._voice_list() if v['id'] == vid), {})

    def _find_voice(self, engine: str, voice: Optional[str]) -> Optional[str]:
        """The id of ``voice`` among ``engine``'s voices (also by label, 'eng:male' style or a slot name)."""
        vs = self._voice_list(engine)
        if not vs:
            return None
        if voice:
            want = str(voice).strip().lower().replace(':', '/')
            for v in vs:
                if want in (str(v['id']).lower(), str(v.get('label', '')).lower(), str(v.get('name', '')).lower()):
                    return v['id']
            for v in vs:                                    # 'Adult Male #1 (Peter)' style labels, speaker names
                if want == str(v.get('speaker', '')).lower():
                    return v['id']
        d = DEFAULT_VOICE.get(engine)
        return d if any(v['id'] == d for v in vs) else vs[0]['id']

    def _confirm_discard(self, what: str) -> bool:
        if not self.modified or self.cv is None:
            return True
        return self.app.ask_yes_no('Unsaved character', '%s has unsaved changes. %s anyway and lose them?'
                                   % (self.cv.name, what))

    def select_engine(self, engine: str, voice: Optional[str] = None, cv: Any = None, ask: bool = True,
                      keep_state: bool = False) -> bool:
        """Switch to ``engine`` with a new character on ``voice`` (or the given ``cv``). Returns False
        when the switch was refused (unknown engine, or the user kept unsaved changes)."""
        if engine not in self.backends:
            self.engine_var.set(self.engine or '')
            if self.loaded:
                self.app.show_error('The %s engine is not available: %s' % (engine, self.load_errors.get(engine) or
                                                                           'its backend module is missing'))
            return False
        if engine == self.engine and cv is None and voice is None and not keep_state:
            return True
        if ask and cv is None and not self._confirm_discard('Switch the engine'):
            self.engine_var.set(self.engine or '')
            return False
        from ... import character as C
        if self.engine is not None and engine != self.engine:
            self._clear_preview()                   # the clips belong to the other engine
        self.engine = engine
        self.engine_var.set(engine)
        self.help_topic = HELP_TOPICS.get(engine, self.help_topic)
        vs = self._voice_list()
        self.voice_box.configure(values=[v.get('label') or v['id'] for v in vs])
        if cv is None:
            vid = self._find_voice(engine, voice)
            if vid is None:
                self.cv = None
                self._clear_controls('%s has no voices here: %s' % (engine, self.load_errors.get(engine) or
                                                                     (self.avail.get(engine) or {}).get('why', '')))
                self._update_buttons()
                return True
            name = (self.name_var.get().strip() or NEW_NAME) if keep_state else NEW_NAME
            cv = C.CharacterVoice(name=name, engine=engine, voice=vid)
            self._set_character(cv, path=None, modified=False)
        else:
            self._set_character(cv, path=self.path if keep_state else None, modified=self.modified if keep_state
                                else False)
        return True

    def _set_character(self, cv: Any, path: Optional[str], modified: bool) -> None:
        """Show ``cv`` in every control (the engine must be selected already)."""
        from ... import character as C
        if self._voice_list() and cv.voice not in [v['id'] for v in self._voice_list()]:
            vid = self._find_voice(cv.engine, cv.voice)
            self.app.set_status('voice %r is not available here; using %s' % (cv.voice, vid))
            cv = cv.copy(voice=vid)
        self.cv = cv
        self.path = path
        self.modified = modified
        self._levels_key = None
        if not self._levels_running:
            self.levels_label.configure(text='', style='Small.TLabel')
        self._quiet = True
        try:
            self.voice_var.set(self._voice_label(cv.voice))
            self.name_var.set(cv.name)
            self.desc_var.set(cv.description or '')
            text = cv.text_sample or C.default_text(cv)
            self._text_auto = '' if cv.text_sample else text
            self.text_panel.set(text)
            self.text_panel.text.edit_modified(False)
        finally:
            self._quiet = False
        self._auto_out_dir()
        self._build_controls()
        self._fill_presets()
        self._refresh_state()
        self.app.update_title()

    def _destroy_controls(self) -> None:
        """Destroy the parameter controls and collect their garbage now, on the Tk thread. (Tooltips and
        callbacks form reference cycles; collected later by a worker thread, their Tk variables would be
        deleted from the wrong thread.)"""
        for c in self.controls.values():
            c.dispose()
        for w in self.params_frame.winfo_children():
            if w is not self.loading_label:
                w.destroy()
        self.controls, self.groups = {}, {}
        gc.collect()

    def _clear_controls(self, message: str) -> None:
        self._destroy_controls()
        self.specs = {}
        self.loading_label.configure(text=message, style='Err.TLabel')
        self.loading_label.grid()

    def _build_controls(self) -> None:
        b = self.backend
        self._destroy_controls()
        try:
            specs = [normalize_param(p) for p in b.parameters(self.cv.voice)]
        except (VoiceForgeError, KeyError, ValueError) as e:
            self.specs = {}
            self.loading_label.configure(text='The parameters of %s could not be read: %s' % (self.cv.voice, e),
                                         style='Err.TLabel')
            self.loading_label.grid()
            return
        self.loading_label.grid_remove()
        slots = {v.get('slot'): v['id'] for v in self._voice_list() if v.get('slot') is not None}
        for s in specs:
            if s['key'] == 'slot' and slots:              # TruVoice: name the mode slots after their stock voices
                s['choices'] = [(v, '%s: %s' % (v, slots.get(v, '?'))) for v, _ in s['choices']]
        self.specs = {s['key']: s for s in specs}
        order = sort_groups([s['group'] for s in specs])
        for row, gid in enumerate(order, start=1):
            g = _Group(self.params_frame, gid, opened=self._open_groups.get(gid, gid == 'basics'),
                       collapsible=gid != 'basics', on_toggle=self._group_toggled)
            g.frame.grid(row=row, column=0, sticky='ew')
            self.groups[gid] = g
            for i, s in enumerate(x for x in specs if x['group'] == gid):
                c = _Control(self, g.body, s)
                c.frame.grid(row=i, column=0, sticky='ew', pady=1)
                self.controls[s['key']] = c
        self._load_controls()

    def _group_toggled(self, gid: str, opened: bool) -> None:
        self._open_groups[gid] = opened

    def _value_of(self, key: str, effective: Dict[str, Any]) -> Any:
        cv = self.cv
        if key in FIELD_KEYS:
            return getattr(cv, key)
        if key in (cv.params or {}):
            return cv.params[key]
        if key in effective:
            return effective[key]
        return self.specs[key]['default']

    def _engine_settings(self) -> Dict[str, Any]:
        """The engine's resolved settings of the character (TruVoice ``settings(cv)``: derived raw
        values, slot, install route, notes), or {} for engines without them."""
        if not self.derived or self.cv is None:
            return {}
        try:
            return dict(self.backend.settings(self.cv))
        except (VoiceForgeError, KeyError, ValueError, TypeError) as e:
            log.debug('engine settings unavailable: %s', e)
            return {}

    def _effective(self, s: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """The values the engine will use for keys that are not set explicitly (TruVoice: derived from
        the basics; otherwise the defaults). ``s``: :meth:`_engine_settings` when already known."""
        if s is None:
            s = self._engine_settings()
        if not s:
            return {}
        out = dict(s.get('params') or {})
        for k in ('slot', 'install_as'):
            if k in s:
                out[k] = s[k]
        return out

    def _load_controls(self) -> None:
        eff = self._effective()
        self._quiet = True
        try:
            for key, c in self.controls.items():
                c.set(self._value_of(key, eff))
        finally:
            self._quiet = False

    # ------------------------------------------------------------------ edits
    def _changed(self, key: str, value: Any) -> None:
        if self._quiet or self.cv is None or key not in self.specs:
            return
        spec = self.specs[key]
        cv = self.cv
        if key == 'effect':
            cv.effect = value or None
        elif key in FIELD_KEYS:
            setattr(cv, key, float(value))
        else:
            params = dict(cv.params or {})
            if spec['kind'] == 'text':
                value = str(value).strip()
                if value:
                    params[key] = value
                else:
                    params.pop(key, None)
            elif not self.derived and _close(value, spec['default'], spec['step']):
                params.pop(key, None)
            else:
                params[key] = value
            cv.params = params
        self._touched()

    def _clear_override(self, key: str) -> None:
        if self.cv is None:
            return
        if key in (self.cv.params or {}):
            params = dict(self.cv.params)
            params.pop(key, None)
            self.cv.params = params
            self._touched()
        self._load_controls()
        self._refresh_state()

    def _field_text(self, field: str, value: str) -> None:
        if self._quiet or self.cv is None:
            return
        setattr(self.cv, field, value.strip() if field == 'name' else value)
        if field == 'name':
            self._auto_out_dir()
        self._touched()

    def _text_modified(self, _e=None) -> None:
        t = self.text_panel.text
        if not t.edit_modified():
            return
        t.edit_modified(False)
        if self._quiet or self.cv is None:
            return
        text = self.text_panel.get().strip()
        self.cv.text_sample = '' if text == self._text_auto else text
        self.modified = True
        self.app.update_title()
        self._update_file_label()

    def _touched(self) -> None:
        self.modified = True
        self.app.update_title()
        self._schedule_refresh()

    def destroy(self) -> None:
        """Cancel the pending refresh before the widgets go (an orphaned ``after`` would fire into a
        destroyed interpreter)."""
        for attr in ('_refresh_after', '_plot_after'):
            pending = getattr(self, attr, None)
            if pending is not None:
                try:
                    self.after_cancel(pending)
                except tk.TclError:
                    pass
                setattr(self, attr, None)
        for c in self.controls.values():
            c.dispose()
        super().destroy()

    def _schedule_refresh(self) -> None:
        if self._refresh_after is not None:
            try:
                self.after_cancel(self._refresh_after)
            except tk.TclError:
                pass
        self._refresh_after = self.after(150, self._refresh_state)

    def reset_all(self) -> None:
        """Every control back to the base voice (engine, voice, name, note and text stay)."""
        if self.cv is None:
            return
        keep = {k: v for k, v in (self.cv.params or {}).items() if k in ('mode_name', 'speaker', 'engine_clsid')}
        self.cv = self.cv.copy(pitch_semitones=0.0, speed=1.0, formant_shift=1.0, breathiness=0.0, params=keep,
                               effect=None)
        self._load_controls()
        self._touched()
        self._refresh_state()

    # ------------------------------------------------------------------ presets
    def _preset_list(self) -> List[dict]:
        b, cv = self.backend, self.cv
        if b is None or cv is None or not callable(getattr(b, 'presets', None)):
            return []
        scope = cv.voice.split('/')[0] if self.engine == 'tts3000' and '/' in cv.voice else ''
        key = (self.engine or '', scope)
        if key not in self._preset_cache:
            try:
                self._preset_cache[key] = list(b.presets(scope or None))
            except (VoiceForgeError, KeyError, ValueError) as e:
                log.warning('presets of %s: %s', self.engine, e)
                self._preset_cache[key] = []
        return self._preset_cache[key]

    def _fill_presets(self) -> None:
        for w in self.preset_frame.winfo_children():
            w.destroy()
        self._presets = self._preset_list()
        try:
            self.app.theme.style.configure('Preset.Tile.TButton', padding=(6, 5), anchor='center')
        except tk.TclError:
            pass
        self._tiles: List[ttk.Button] = []
        for p in self._presets:
            cv = p['character']
            self._tiles.append(button(
                self.preset_frame, p['label'], lambda p=p: self.load_preset(p),
                '%s: %s\nBase voice: %s. Loading a preset replaces every setting and starts a new, unsaved '
                'character named after it.' % (p['label'], p.get('description') or '', self._voice_label(cv.voice)),
                style='Preset.Tile.TButton'))
        self._tile_cols = 0
        self._grid_tiles()
        if self._presets:
            lang = self._voice_info().get('language') or ''
            self.preset_hint.configure(text='%d ready-made characters%s; hover for a description'
                                       % (len(self._presets), ' for %s' % lang if self.engine == 'tts3000' and lang
                                          else ''))
        else:
            self.preset_hint.configure(text='no presets for this engine')
        if not self.preset_desc.cget('text'):
            self.preset_desc.configure(text='Start from a preset or move the sliders below. Every control has a '
                                            'tooltip; changed values are drawn in the accent colour.')

    def _grid_tiles(self, width: Optional[int] = None) -> None:
        """Lay the preset buttons out in as many columns (2 to 4) as the width allows."""
        tiles = getattr(self, '_tiles', [])
        if not tiles:
            return
        w = width or self.preset_frame.winfo_width()
        need = max(b.winfo_reqwidth() for b in tiles) + 4
        cols = 4 if w <= 1 else max(1, min(4, int(w) // max(1, need)))
        if cols != self._tile_cols:
            self._tile_cols = cols
            for c in range(4):
                self.preset_frame.columnconfigure(c, weight=1 if c < cols else 0, uniform='presets' if c < cols else '')
            for i, b in enumerate(tiles):
                b.grid(row=i // cols, column=i % cols, sticky='ew', padx=(0, 4), pady=2)
        # the frame asks for one tile of width (so the column can shrink again) and the height of the rows
        rows = (len(tiles) + cols - 1) // cols
        h = sum(max(b.winfo_reqheight() for b in tiles[r * cols:(r + 1) * cols]) + 4 for r in range(rows))
        self.preset_frame.configure(width=need, height=max(1, h))

    def load_preset(self, p: dict) -> None:
        """Replace the character with preset ``p`` (``{id, label, description, character}``)."""
        if not self._confirm_discard('Load the preset'):
            return
        cv = p['character'].copy()
        if not cv.text_sample and self.cv is not None and self.cv.text_sample:
            cv.text_sample = self.cv.text_sample
        if cv.engine != self.engine:
            self.select_engine(cv.engine, cv=cv, ask=False)
        else:
            self._set_character(cv, path=None, modified=False)
        self.preset_desc.configure(text='Preset %s: %s Base voice %s. Press Preview to hear it.'
                                   % (p['label'], (p.get('description') or '').rstrip('.') + '.',
                                      self._voice_label(cv.voice)))
        self.app.set_status('preset %s loaded' % p['label'])

    # ------------------------------------------------------------------ voice selection
    def _voice_selected(self) -> None:
        if self.cv is None:
            return
        i = self.voice_box.current()
        vs = self._voice_list()
        if i < 0 or i >= len(vs):
            return
        self.set_voice(vs[i]['id'])

    def set_voice(self, vid: str) -> None:
        """Change the base voice, keeping the basics (clamped to the new voice's ranges) and the
        engine values that the new voice also has."""
        cv = self.cv
        if cv is None or vid == cv.voice:
            return
        old_lang = cv.voice.split('/')[0]
        try:
            new_specs = {s['key']: s for s in (normalize_param(p) for p in self.backend.parameters(vid))}
        except VoiceForgeError as e:
            self.app.show_exception(e, 'reading the voice %s' % vid)
            self.voice_var.set(self._voice_label(cv.voice))
            return
        changes: Dict[str, Any] = {'voice': vid}
        notes = []
        for k in ('pitch_semitones', 'speed', 'formant_shift', 'breathiness'):
            s = new_specs.get(k)
            v = getattr(cv, k)
            if s and s['kind'] in ('float', 'int'):
                nv = min(float(s['max']), max(float(s['min']), v))
                if nv != v:
                    notes.append('%s %g -> %g' % (s['label'].lower(), v, nv))
                changes[k] = nv
        if cv.effect and 'effect' not in new_specs:
            changes['effect'] = None
        dropped = [k for k in (cv.params or {}) if k not in new_specs and k != 'preset']
        changes['params'] = {k: v for k, v in (cv.params or {}).items() if k not in dropped}
        if dropped:
            notes.append('dropped %s (not available for this voice)' % ', '.join(sorted(dropped)))
        text = self.text_panel.get().strip()
        new_cv = cv.copy(**changes)
        if not cv.text_sample and text == self._text_auto:
            new_cv.text_sample = ''
        # choosing another voice for a new, untouched character is not unsaved work (a preset may follow)
        self._set_character(new_cv, path=self.path, modified=self.modified or self.path is not None)
        if new_cv.voice.split('/')[0] != old_lang and not new_cv.text_sample:
            self.app.set_status('the sample text follows the new language')
        if notes:
            self.app.set_status('voice changed to %s: %s' % (self._voice_label(vid), '; '.join(notes)))

    # ------------------------------------------------------------------ state display
    def _refresh_state(self) -> None:
        """Update everything that depends on the settings: derived values, change marks, validation,
        summary, the MS Agent panel and the buttons."""
        pending, self._refresh_after = self._refresh_after, None
        if pending is not None:                           # called directly while a debounced call waits
            try:
                self.after_cancel(pending)
            except tk.TclError:
                pass
        if self.cv is None:
            self._show_notes([])
            self._show_levels_row()
            self._update_buttons()
            return
        from ... import character as C
        cv = self.cv
        settings = self._engine_settings()
        eff = self._effective(settings)
        self._quiet = True
        try:
            for key, c in self.controls.items():
                explicit = key in FIELD_KEYS or key in (cv.params or {})
                if not explicit:
                    c.set(self._value_of(key, eff))
        finally:
            self._quiet = False
        off = inapplicable(settings)
        for key, c in self.controls.items():
            c.set_enabled(key not in off, off.get(key, ''))
        counts: Dict[str, int] = {}
        for key, c in self.controls.items():
            if key in FIELD_KEYS:
                changed = not _close(getattr(cv, key), c.spec['default'], c.spec['step'])
            else:
                changed = key in (cv.params or {})
            c.mark(changed)
            if changed:
                counts[c.spec['group']] = counts.get(c.spec['group'], 0) + 1
        for gid, g in self.groups.items():
            g.set_count(counts.get(gid, 0))
        try:
            problems = C.validate(cv)
        except VoiceForgeError as e:
            problems = [str(e)]
        self.problems = problems
        crash = [str(c) for c in settings.get('crash') or []]
        if problems:
            self.valid_label.configure(text='⚠ ' + '\n⚠ '.join(problems[:6]), style='Err.TLabel')
        elif crash:
            self.valid_label.configure(text='⚠ CRASH: %s.\nThese values crash the original engine for some texts: '
                                            'previews and WAV export only (a crash ends only that render); installing '
                                            'asks twice.' % '; '.join(crash[:3]), style='Err.TLabel')
        else:
            self.valid_label.configure(text='✓ The settings are valid for %s.' % self._voice_label(cv.voice),
                                       style='Ok.TLabel')
        labels = {k: s['label'] for k, s in self.specs.items()}
        self._show_notes([note_sentence(n, labels) for n in settings.get('notes') or []])
        self._show_levels_row()
        self.summary_label.configure(text=self._summary(problems))
        self._refresh_agent(problems)
        self._update_build_state()
        self._update_install_note()
        self._update_file_label()
        self._update_buttons()

    def _tier(self, key: str, value: float) -> str:
        """Tier of a slider value, with the character's other values as context (the TruVoice crash rules for F3,
        F2 and the consonant noise depend on each other and on the base voice). The backend's ``tier_context``
        (the fully resolved values, as ``settings()['crash']`` sees them) is used when it has one; it is cached
        per character state, because every slider asks on every change."""
        if self.cv is None:
            return limits.tier(key, value)
        ctx_fn = getattr(self.backend, 'tier_context', None)
        if not callable(ctx_fn):
            return limits.tier(key, value, dict(self.cv.params or {}))
        try:
            ck = self._cv_key()
        except (TypeError, ValueError, AttributeError):
            ck = None
        cached = getattr(self, '_tier_ctx', None)
        if ck is None or cached is None or cached[0] != ck:
            try:
                ctx = dict(ctx_fn(self.cv) or {})
            except (VoiceForgeError, KeyError, ValueError, TypeError) as e:
                log.debug('tier context unavailable: %s', e)
                ctx = dict(self.cv.params or {})
            self._tier_ctx = (ck, ctx)
        return limits.tier(key, value, self._tier_ctx[1])

    def on_extreme(self, on: bool) -> None:
        """View > Extreme values changed: the sliders widen or narrow by themselves; validate the settings again."""
        if self.cv is not None:
            self._refresh_state()

    def _show_notes(self, notes: List[str]) -> None:
        """The engine's hints under the validation message (hidden when there are none)."""
        self.notes = list(notes)
        if notes:
            self.notes_label.configure(text='\n'.join('ℹ ' + n for n in notes[:6]))
            self.notes_label.grid()
        else:
            self.notes_label.configure(text='')
            self.notes_label.grid_remove()

    def _show_levels_row(self) -> None:
        """Show "Check levels" for engines that can measure a character, and mark an old result as
        stale once the settings changed."""
        can = self.cv is not None and callable(getattr(self.backend, 'level_report', None))
        if not can:
            self.levels_row.grid_remove()
            return
        self.levels_row.grid()
        if self._levels_key is not None and not self._levels_running and self._levels_key != self._cv_key():
            self._levels_key = None
            self.levels_label.configure(text='The settings changed since the last check: check again to measure '
                                             'them.', style='Small.TLabel')

    def check_levels(self) -> None:
        """Measure the peak level and clipping of the character on the engine's test sentences (in a
        worker; TruVoice ``level_report``)."""
        b = self.backend
        if not callable(getattr(b, 'level_report', None)):
            return
        cv = self._ready('Check levels')
        if cv is None:
            return
        key = self._cv_key(cv)
        self._levels_running = True
        self.levels_label.configure(text='Rendering the test sentences…', style='Small.TLabel')

        def work(job):
            job.progress(None, 'checking the levels of %s on the test sentences' % cv.name)
            return dict(b.level_report(cv))

        def finish() -> None:
            self._levels_running = False
            self._update_buttons()

        def done(rep: dict) -> None:
            finish()
            self._levels_key = key
            self.levels_label.configure(**levels_text(rep))
            self._show_levels_row()                    # the settings may have changed meanwhile

        def failed(job) -> None:
            finish()
            self._levels_key = None
            self.levels_label.configure(text='The level check failed: %s' % (job.error or 'unknown error'),
                                        style='Err.TLabel')
            self.app.show_job_error(job)
        self.app.run_job('checking the levels of %s' % cv.name, work, done, on_error=failed, cancellable=False,
                         busy=[self.levels_btn, self.preview_btn, self.build_btn])

    def _summary(self, problems: List[str]) -> str:
        """One paragraph: what Build will produce and what installing it changes."""
        cv, b = self.cv, self.backend
        if problems:
            return 'Fix the problems above to preview and build.'
        try:
            if callable(getattr(b, 'plan', None)):                     # TTS3000
                pl = b.plan(cv)
                info = pl.get('info') or {}
                if pl['mode'] == 'settings':
                    return ('Settings only: the stock voice %s with MS Agent pitch and speed values. Nothing to build '
                            'into a DLL and nothing to install.' % (info.get('mode_name') or cv.voice))
                return ('Patched voice: Build writes a modified copy of %s. Installing it replaces that voice for every '
                        'program on this PC (the original is backed up and can be restored).'
                        % (info.get('label') or cv.voice))
            if callable(getattr(b, 'settings', None)):                 # TruVoice
                s = b.settings(cv)
                slot_label = next((v.get('id') for v in self._voice_list() if v.get('slot') == s.get('slot')),
                                  'slot %s' % s.get('slot'))
                extra = ' The telephone effect uses the 8 kHz "Phone Optimized" twin of the mode.' if s.get('phone') else ''
                if s.get('install_as') == 'replace':
                    return ('Replace: Build patches a copy of tv_enua.dll; installing it overwrites the installed '
                            'engine (a backup is kept), so every program that uses %s hears this voice.%s'
                            % (slot_label, extra))
                return ('New engine: Build writes a copy of tv_enua.dll with its own identity. Installed, it appears '
                        'as an extra voice "%s (VoiceForge)" next to the stock TruVoice voices, which stay '
                        'unchanged.%s' % (s.get('mode_name') or cv.name, extra))
        except VoiceForgeError as e:
            return str(e)
        return ''

    def _cv_key(self, cv: Any = None) -> str:
        d = (cv or self.cv).to_dict()
        d.pop('text_sample', None)
        d.pop('description', None)
        return json.dumps(d, sort_keys=True, default=str)

    def built_fresh(self) -> bool:
        """True when the last build was made from the current settings."""
        return self.built is not None and self.cv is not None and self.built_key == self._cv_key()

    def _refresh_agent(self, problems: List[str]) -> None:
        from ... import character as C
        cv = self.cv
        ag: Dict[str, Any] = {}
        if not problems:
            try:
                ag = C.agent_settings(cv, self.built if self.built_fresh() else None)
            except VoiceForgeError as e:
                problems = [str(e)]
        self.agent = ag
        if problems:
            for v in (self.guid_var, self.mode_var, self.acs_var, self.tags_var):
                v.set('')
            self.agent_state.configure(text='Fix the problems of the character first (see the left side).',
                                       style='Err.TLabel')
            self.agent_notes.configure(text='')
            self.snippet.set('')
            return
        self.guid_var.set(ag.get('TTSModeID') or '')
        self.mode_var.set(ag.get('mode_name') or '')
        pitch, speed = ag.get('Pitch'), ag.get('Speed')
        if self.engine == 'truvoice':
            acs = 'Pitch %s Hz, Speed %s words/min' % (pitch, speed)
        else:
            acs = 'Pitch %s, Speed %s (SAPI values)' % (pitch, speed)
        self.acs_var.set(acs if pitch is not None or speed is not None else '')
        self.tags_var.set(spaced_tags((ag.get('tags') or '').strip()))
        if self.built_fresh():
            state = 'From the build in %s.' % (self.built.get('out_dir') or self.out_var.get())
        else:
            state = 'Computed from the current settings. Build the character to get its files'
            state += '; then install it (see Build & install).' if self._needs_install() else '.'
        self.agent_state.configure(text=state, style='Sub.TLabel')
        self.agent_notes.configure(text='\n'.join(ag.get('notes') or []))
        self._show_snippet()

    def _needs_install(self) -> bool:
        b, cv = self.backend, self.cv
        try:
            if callable(getattr(b, 'plan', None)):
                return b.plan(cv)['mode'] != 'settings'
        except VoiceForgeError:
            return True
        return True

    def _show_snippet(self) -> None:
        code = self.agent.get('jscript' if self.lang_var.get() == 'JScript' else 'vbscript') or ''
        tags = (self.agent.get('tags') or '').strip()
        spaced = spaced_tags(tags)
        if code and tags and spaced != tags:                # the script uses the same (spaced) prefix as the tab
            code = code.replace(tags, spaced).replace(tags.replace('\\', '\\\\'), spaced.replace('\\', '\\\\'))
        self.snippet.set(code or 'No TTSModeID yet: build the character first.')

    def _update_build_state(self) -> None:
        if self.built is None:
            self.build_state.configure(text='not built yet', style='Small.TLabel')
        elif self.built_fresh():
            self.build_state.configure(text='built %s from the current settings' % (self.built_at or ''),
                                       style='Ok.TLabel')
        else:
            self.build_state.configure(text='the settings changed since the build at %s: build again'
                                       % (self.built_at or '?'), style='Warn.TLabel')

    def _update_install_note(self) -> None:
        if self.cv is None:
            self.install_note.configure(text='')
            return
        if not self._needs_install():
            self.install_note.configure(text='This character uses the stock voice with MS Agent pitch and speed '
                                             'values: there is nothing to install. See Use in MS Agent.')
        elif self.engine == 'truvoice':
            self.install_note.configure(text='The install script copies the patched engine and, for a new engine, '
                                             'registers it with SAPI 4 (registry entries). Run it in PowerShell as '
                                             'administrator; the uninstall script removes it again.')
        else:
            self.install_note.configure(text='The install script replaces the stock voice DLL of this language and '
                                             'gender (backup kept; the uninstall script restores it). Run it in '
                                             'PowerShell as administrator.')

    def _update_file_label(self) -> None:
        if self.cv is None:
            self.file_label.configure(text='')
            return
        where = os.path.basename(self.path) if self.path else 'not saved yet'
        self.file_label.configure(text='%s%s' % (where, ' (unsaved changes)' if self.modified else ''))

    def _update_buttons(self) -> None:
        ok = self.cv is not None and self.available()
        for b in (self.preview_btn, self.build_btn):
            b.state(['!disabled'] if ok else ['disabled'])
        levels = ok and not self.problems and not self._levels_running
        self.levels_btn.state(['!disabled'] if levels else ['disabled'])
        has_cv = self.cv is not None
        for b in (self.save_btn, self.script_btn):
            b.state(['!disabled'] if has_cv else ['disabled'])
        has_script = self.script is not None
        for b in (self.copy_cmd_btn, self.install_btn):
            b.state(['!disabled'] if has_script else ['disabled'])
        has_out = bool(self.out_var.get()) and os.path.isdir(self.out_var.get())
        self.open_out_btn.state(['!disabled'] if has_out else ['disabled'])

    def unsaved_names(self) -> List[str]:
        """Characters with unsaved changes (for the window title and the quit question)."""
        return ['%s (character)' % self.cv.name] if self.modified and self.cv is not None else []

    def _copy(self, text: str, what: str) -> None:
        if text:
            copy_text(self, text)
            self.app.set_status('%s copied to the clipboard' % what)

    # ------------------------------------------------------------------ preview
    def _text(self) -> str:
        from ... import character as C
        t = ' '.join(self.text_panel.get().split())
        return t or C.default_text(self.cv)

    def _ready(self, action: str) -> Any:
        """A copy of the character for ``action``, or None after showing why it cannot run."""
        if self.cv is None:
            self.app.show_error('Choose an engine and a voice first.')
            return None
        if not self.available():
            a = self.avail.get(self.engine or '') or {}
            self.app.show_error('%s needs the %s engine, which is not available: %s' % (
                action, dict((n, t) for n, t, _ in ENGINE_INFO).get(self.engine, self.engine), a.get('why') or '?'))
            return None
        from ... import character as C
        problems = C.validate(self.cv)
        if problems:
            self.app.show_error('%s is not possible yet: %s' % (action, problems[0]), problems=problems)
            return None
        cv = self.cv.copy()
        cv.text_sample = self.cv.text_sample
        return cv

    def _run(self, label: str, work: Callable, done: Callable, busy: Sequence[tk.Misc], cancellable: bool = True):
        def failed(job) -> None:
            self.app.show_job_error(job)
            self._update_buttons()
        return self.app.run_job(label, work, done, on_error=failed, busy=list(busy), cancellable=cancellable)

    def preview(self) -> None:
        """Render the line with the character (B) and, for A/B, with the base voice (A); play B."""
        cv = self._ready('Preview')
        if cv is None:
            return
        from ... import character as C
        text = self._text()
        b = self.backend
        compare = bool(self.compare_var.get())
        akey = (cv.engine, cv.voice, text)
        cached_a = self._a_cache.get(akey) if compare else None
        heavy = self.engine == 'tts3000' and (cv.formant_shift != 1.0 or cv.breathiness != 0.0)

        def work(job):
            job.progress(0.05, 'rendering %s%s' % (cv.name, ' (a new head-size or breathiness design is built first: '
                                                   '5-10 s)' if heavy else ''))
            pcm_b, rate_b = C.preview(cv, text)
            job.check()
            a = cached_a
            if compare and a is None:
                job.progress(0.7, 'rendering the base voice')
                a = b.preview(neutral_character(cv), text)
            return np.asarray(pcm_b, np.int16), int(rate_b), a

        def done(res) -> None:
            pcm_b, rate_b, a = res
            self._clips['b'] = (pcm_b, rate_b)
            self.player_b.set_clip(pcm_b, rate_b, self._clip_info(pcm_b, rate_b), name=cv.name)
            if a is not None:
                pa, ra = np.asarray(a[0], np.int16), int(a[1])
                self._a_cache[akey] = (pa, ra)
                self._clips['a'] = (pa, ra)
                self.player_a.set_clip(pa, ra, self._clip_info(pa, ra), name=self._voice_label(cv.voice))
            self._draw_clips()
            self._preview_report(cv, pcm_b, rate_b, a)
            self.app.play(pcm_b, rate_b)
            self._update_buttons()
        self._run('previewing %s' % cv.name, work, done, busy=[self.preview_btn, self.build_btn])

    @staticmethod
    def _clip_info(pcm: np.ndarray, rate: int) -> str:
        db = audio.level_dbfs(pcm) if len(pcm) else float('-inf')
        return '%.2f s, %d Hz, peak %s dBFS' % (len(pcm) / float(rate), rate, '%.0f' % db if math.isfinite(db) else '-inf')

    def _clear_preview(self) -> None:
        """Forget the A/B clips and their report (after an engine switch they are another engine's)."""
        self._clips = {'a': None, 'b': None}
        for player in (self.player_a, self.player_b):
            player.set_clip(None)
        self.preview_info.set('Press Preview to hear the character. Hover over any control to see what it does.',
                              'muted')
        self._draw_clips()

    def _placeholder(self, which: str) -> str:
        """What an empty spectrogram says before the first preview."""
        if which == 'b':
            return 'B: your character - press Preview'
        if not self.compare_var.get():
            return 'A: the base voice (A/B is off)'
        return 'A: the base voice - press Preview'

    def _draw_clips(self, only: Sequence[str] = ('a', 'b')) -> None:
        """Draw the A and B spectrograms (or their placeholders) at the canvases' current size."""
        c = self.app.theme.colors
        for which, canvas in (('a', self.canvas_a), ('b', self.canvas_b)):
            if which not in only:
                continue
            clip = self._clips.get(which)
            try:
                if clip is None:
                    plots.draw_message(canvas, self._placeholder(which), c)
                else:
                    plots.draw_spectrogram(canvas, clip[0], clip[1], c, self.app.theme.dark)
                self._plot_sizes[which] = (canvas.winfo_width(), canvas.winfo_height())
            except tk.TclError:
                pass

    def _plot_configured(self, _e=None) -> None:
        """<Configure> of a spectrogram canvas: redraw once the size settles (a window drag or a
        maximise sends many events; the spectrogram is recomputed only after the last one)."""
        if self._plot_after is not None:
            try:
                self.after_cancel(self._plot_after)
            except tk.TclError:
                pass
        try:
            self._plot_after = self.after(90, self._plot_resized)
        except tk.TclError:
            self._plot_after = None

    def _plot_resized(self) -> None:
        self._plot_after = None
        stale = []
        for which, canvas in (('a', self.canvas_a), ('b', self.canvas_b)):
            try:
                size = (canvas.winfo_width(), canvas.winfo_height())
            except tk.TclError:
                return
            if size[0] > 1 and self._plot_sizes.get(which) != size:
                stale.append(which)
        if stale:
            self._draw_clips(stale)

    def _preview_report(self, cv: Any, pcm: np.ndarray, rate: int, a: Any) -> None:
        p = self.preview_info
        p.set('B  %s  (%s)\n' % (cv.name, self._voice_label(cv.voice)), 'bold')
        p.append('   %s\n' % self._clip_info(pcm, rate), 'muted')
        if a is not None:
            p.append('A  %s, unchanged\n' % self._voice_label(cv.voice), 'bold')
            p.append('   %s\n' % self._clip_info(np.asarray(a[0], np.int16), int(a[1])), 'muted')
        route = (self.avail.get(self.engine or '') or {}).get('why') or ''
        if route:
            p.append('Rendered by %s.\n' % route, 'muted')
        summary = self._summary([])
        if summary:
            p.append(summary + '\n', 'muted')
        if np.mean(np.abs(pcm.astype(np.int32)) >= 32000) > 0.001:
            p.append('The character clips in places: lower the loudness or the breathiness.\n', 'warn')

    def preview_voice(self, engine: str, voice: str, text: str) -> None:
        """Speak ``text`` with a stock voice of ``engine`` (the Library's Listen on L&H voices)."""
        def go() -> None:
            from ... import character as C
            if engine not in self.backends:
                self.app.show_error('The %s engine is not available here.' % engine)
                return
            vid = self._find_voice(engine, voice)
            if vid is None or not self.available(engine):
                self.app.show_error('%s cannot speak here: %s' % (engine, (self.avail.get(engine) or {}).get('why')))
                return
            b = self.backends[engine]
            cv = neutral_character(C.CharacterVoice(name='preview', engine=engine, voice=vid))
            self._run('speaking with %s' % vid, lambda job: b.preview(cv, text or C.default_text(cv)),
                      lambda r: self.app.play(r[0], r[1]), busy=[], cancellable=True)
        if self.loaded:
            go()
        else:
            self.reload(then=lambda: (self._initial_engine(), go()))

    def _initial_engine(self) -> None:
        if self.cv is None:
            first = next((n for n, _, _ in ENGINE_INFO if self.voices.get(n)), None)
            if first:
                self.select_engine(first, ask=False)

    # ------------------------------------------------------------------ build
    def _default_out(self) -> str:
        from ... import character as C
        return os.path.join(paths.work_dir(), 'characters', C.slug(self.cv.name if self.cv else NEW_NAME))

    def _auto_out_dir(self) -> None:
        cur = self.out_var.get()
        if not cur or cur == self._out_auto:
            self._out_auto = self._default_out()
            self.out_var.set(self._out_auto)

    def choose_out_dir(self) -> None:
        d = self.app.ask_directory(title='Build folder for %s' % (self.cv.name if self.cv else 'the character'),
                                   initialdir=os.path.dirname(self.out_var.get() or self._default_out()))
        if d:
            self.out_var.set(d)
            self._update_buttons()

    def open_out_dir(self) -> None:
        d = self.out_var.get()
        if d and os.path.isdir(d):
            if sys.platform == 'win32':
                os.startfile(d)                                     # type: ignore[attr-defined]
            else:
                subprocess.Popen(['xdg-open', d])

    def build_character(self, then: Optional[Callable[[], None]] = None) -> None:
        """Build the character into the build folder (in a worker), then show the MS Agent settings."""
        cv = self._ready('Build')
        if cv is None:
            return
        from ... import character as C
        out = os.path.abspath(self.out_var.get().strip() or self._default_out())
        key = self._cv_key(cv)
        heavy = self.engine == 'tts3000' and (cv.formant_shift != 1.0 or cv.breathiness != 0.0)
        self.build_report.set('Building %s into %s…\n' % (cv.name, out), 'muted')
        self.build_progress.configure(value=0.02)
        self.build_msg.configure(text='starting')

        def work(job):
            job.progress(0.05, 'building %s%s' % (cv.name, ' (head size / breathiness: 5-10 s)' if heavy else ''))
            built = C.build(cv, out)
            job.progress(0.98, 'done')
            return built

        def done(built: dict) -> None:
            self._build_job = None
            self.built = dict(built)
            self.built['out_dir'] = out
            self.built_key = key
            self.built_at = datetime.datetime.now().strftime('%H:%M:%S')
            self.plan = None
            self.script = self.uninstall_script = None
            self.build_progress.configure(value=1.0)
            self.build_msg.configure(text='built in %s' % out)
            self._build_report(self.built)
            self.plan_panel.set('')
            self._refresh_state()
            self.app.set_status('built %s: see Use in MS Agent' % cv.name)
            if then is not None:
                then()

        job = self._run('building %s' % cv.name, work, done, busy=[self.build_btn, self.preview_btn, self.script_btn])
        self._build_job = job
        self._poll_build(job)

    def _poll_build(self, job) -> None:
        if job is None or job.status != 'running':
            if job is not None and job.status in ('error', 'cancelled'):
                self.build_progress.configure(value=0.0)
                self.build_msg.configure(text='build %s' % ('failed' if job.status == 'error' else 'cancelled'))
            return
        self.build_progress.configure(value=job.fraction or 0.05)
        self.build_msg.configure(text='%s (%.0f s)' % (job.message, job.elapsed))
        self.after(150, lambda: self._poll_build(job))

    def _build_report(self, built: dict) -> None:
        p = self.build_report
        p.set('Built %s\n' % (self.cv.name if self.cv else ''), 'bold')
        if built.get('mode'):
            p.append('kind: %s\n' % ('patched voice DLL' if built['mode'] == 'dll' else 'settings only'), 'muted')
        if built.get('install_as'):
            p.append('install as: %s\n' % built['install_as'], 'muted')
        p.append('TTSModeID %s  %s\n' % (built.get('mode_guid') or '?', built.get('mode_name') or ''))
        files = list(built.get('files') or [])
        if files:
            p.append('Files in %s:\n' % (built.get('out_dir') or os.path.dirname(files[0])))
            for f in files:
                p.append('  %s\n' % os.path.basename(f), 'mono')
        for n in built.get('notes') or []:
            p.append('%s\n' % n, 'muted')
        p.text.see('1.0')

    # ------------------------------------------------------------------ install
    def write_scripts(self) -> None:
        """Plan the install of the (fresh) build and write its install / uninstall scripts."""
        if self.cv is None:
            return
        if not self.built_fresh():
            self.build_character(then=self._plan_and_write)
            return
        self._plan_and_write()

    def _plan_and_write(self, confirm_crash: int = 0) -> None:
        from ... import character as C
        cv, built = self.cv.copy(), dict(self.built or {})
        engine = self.engine or cv.engine

        def plan_work(job):
            if confirm_crash:
                return C.install_plan(cv, built, confirm_crash=confirm_crash)
            return C.install_plan(cv, built)

        def planned(plan) -> None:
            self.plan = plan
            self.script = self.uninstall_script = None
            if plan is None:
                self.plan_panel.set('Nothing to install: %s uses the stock voice with MS Agent pitch and speed values.\n'
                                    'See Use in MS Agent for the values.\n' % cv.name, 'ok')
                self._update_buttons()
                return
            self.plan_panel.set(plan.describe() + '\n')
            crash = [e for e in plan.errors if is_crash_error(e)]
            if not plan.ok and crash and len(crash) == len(plan.errors) and not confirm_crash:
                # values known to crash the engine: installed only after two explicit confirmations (ROADMAP D.3)
                if self.app.confirm_crash(cv.name, crash):
                    self._plan_and_write(confirm_crash=limits.CRASH_CONFIRMATIONS)
                    return
            if not plan.ok:
                self.plan_panel.append('\nThe plan has errors, so no script was written.\n', 'err')
                self._update_buttons()
                return
            folder = self.app.ask_directory(title='Folder for the install scripts',
                                            initialdir=built.get('out_dir') or self.out_var.get())
            if not folder:
                return
            stem = C.slug(cv.name)

            def write_work(job):
                return write_plan_scripts(plan, engine, folder, stem)

            def written(res) -> None:
                self.script, self.uninstall_script = res
                self.plan_panel.append('\nWrote %s\n  and %s\n' % (self.script, self.uninstall_script), 'ok')
                self.plan_panel.append('Run as administrator:\n  %s\nThen restart programs that use MS Agent.\n'
                                       % run_command_for(self.script), 'bold')
                self._update_buttons()
            self._run('writing the install scripts', write_work, written, busy=[self.script_btn])
        self._run('planning the install', plan_work, planned, busy=[self.script_btn])

    def copy_command(self) -> None:
        if self.script:
            self._copy(run_command_for(self.script), 'run command')

    def install_now(self) -> None:
        """Apply the install plan from this (elevated) process after asking; never for TruVoice's
        new-engine route, which needs the registry part of its script."""
        from ... import install
        plan = self.plan
        if plan is None or not getattr(plan, 'ok', False) or not self.script:
            self.app.show_error('Write the install script first: it makes and checks the plan.')
            return
        if getattr(plan, 'registry', None) is not None or callable(getattr(plan, 'write_script', None)):
            self.app.info('Run the install script',
                          'A TruVoice character installed as a new engine also needs registry entries, which only '
                          'the install script creates. Run it in PowerShell as administrator:\n\n%s'
                          % run_command_for(self.script))
            return
        if not install.is_elevated():
            self.app.info('Administrator rights needed',
                          'VoiceForge is not running as administrator, so it cannot install into the engine folder.\n\n'
                          'Run the install script instead: open PowerShell as administrator and run\n\n%s\n\n'
                          '(Copy run command puts this on the clipboard.)' % run_command_for(self.script))
            return
        if not self.app.ask_yes_no('Install now?', 'This changes system folders:\n\n%s\n\nInstall now?' % plan.describe()):
            return

        def done(lines) -> None:
            self.plan_panel.append('\nInstalled:\n%s\nRestart programs that use MS Agent.\n' % '\n'.join(lines), 'ok')
        self._run('installing %s' % (self.cv.name if self.cv else 'the character'),
                  lambda job: install.apply(plan, confirm=True), done, busy=[self.install_btn], cancellable=False)

    # ------------------------------------------------------------------ files
    def _characters_dir(self) -> str:
        return os.path.join(paths.work_dir(), 'characters')

    def new_character(self) -> None:
        if self.engine is None or not self._confirm_discard('Start a new character'):
            return
        from ... import character as C
        vid = self.cv.voice if self.cv is not None else self._find_voice(self.engine, None)
        if vid is None:
            return
        self._set_character(C.CharacterVoice(name=NEW_NAME, engine=self.engine, voice=vid), path=None, modified=False)
        self.preset_desc.configure(text='A new character: the base voice with no changes.')

    def save(self, ask: bool = False) -> Optional[str]:
        """Save the character as .vfchar (asks for a path the first time or with ``ask``)."""
        from ... import character as C
        if self.cv is None:
            return None
        path = self.path
        if ask or not path:
            d = self._characters_dir()
            os.makedirs(d, exist_ok=True)
            path = self.app.ask_save_file(title='Save the character', defaultextension=C.EXTENSION,
                                          initialdir=os.path.dirname(self.path) if self.path else d,
                                          initialfile=C.slug(self.cv.name) + C.EXTENSION,
                                          filetypes=[('VoiceForge character', '*' + C.EXTENSION)])
            if not path:
                return None
        try:
            path = C.save_character(self.cv, path)
        except (VoiceForgeError, OSError) as e:
            self.app.show_exception(e, 'saving the character')
            return None
        self.path = os.path.abspath(path)
        self.modified = False
        self.app.settings.add_recent(self.path, self.cv.name, 'character')
        self.app.update_title()
        self._update_file_label()
        self.app.set_status('saved %s' % self.path)
        return self.path

    def open_shortcut(self) -> None:
        """Ctrl+O on this page: open a character (not a Microsoft voice)."""
        self.open_dialog()

    def save_shortcut(self) -> None:
        """Ctrl+S on this page: save the character."""
        self.save()

    def open_dialog(self) -> None:
        from ... import character as C
        path = self.app.ask_open_file(title='Open a character', initialdir=self._characters_dir(),
                                      filetypes=[('VoiceForge character', '*' + C.EXTENSION), ('All files', '*.*')])
        if path:
            self.open_character(path)

    def open_character(self, path: str) -> None:
        """Open a .vfchar file (Home's recent list and Open… use this)."""
        if not self.loaded:
            self.reload(then=lambda: self.open_character(path))
            return
        if not self._confirm_discard('Open another character'):
            return
        from ... import character as C
        try:
            cv = C.load_character(path)
        except VoiceForgeError as e:
            self.app.show_exception(e, 'opening %s' % os.path.basename(path))
            return
        if cv.engine not in self.backends:
            self.app.show_error('%s is a %s character, and that engine is not available here: %s'
                                % (cv.name, cv.engine, self.load_errors.get(cv.engine) or 'no backend'))
            return
        self.path = os.path.abspath(path)
        self.modified = False
        self.select_engine(cv.engine, cv=cv, ask=False, keep_state=True)
        self.path = os.path.abspath(path)
        self.modified = False
        self._update_file_label()
        self.app.update_title()
        self.app.settings.add_recent(self.path, cv.name, 'character')
        problems = C.validate(cv)
        if problems:
            self.app.show_error('%s was opened, but it has problems: %s' % (cv.name, problems[0]), problems=problems)
        self.preset_desc.configure(text='Opened %s.' % self.path)
        self.app.set_status('opened %s' % self.path)

    # ------------------------------------------------------------------ hooks from other pages
    def open_voice(self, engine: str, voice: str) -> None:
        """Start a new character on ``engine`` / ``voice`` (the Library's Open on an L&H voice)."""
        if not self.loaded:
            self.reload(then=lambda: self.open_voice(engine, voice))
            return
        if engine not in self.backends:
            self.app.show_error('The %s engine is not available here.' % engine)
            return
        if not self._confirm_discard('Open another voice'):
            return
        from ... import character as C
        vid = self._find_voice(engine, voice)
        if vid is None:
            self.app.show_error('%s has no voices here.' % engine)
            return
        cv = C.CharacterVoice(name=NEW_NAME, engine=engine, voice=vid)
        self.path = None
        self.modified = False
        if engine != self.engine:
            self.select_engine(engine, cv=cv, ask=False)
        else:
            self._set_character(cv, path=None, modified=False)
        self.app.set_status('new character on %s' % self._voice_label(vid))
