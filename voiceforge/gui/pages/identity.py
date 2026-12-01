"""Identity: name, gender, age, speaker and style, base pitch and speed, and the mode GUID.

SAPI 4 programs and MS Agent see a voice through these header fields; the GUID is what
``Character.TTSModeID`` names. Edits are checked first and made on a copy that must validate, so a
refused edit leaves the voice as it was.
"""
from __future__ import annotations

import copy
import math
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
from typing import Any, Dict, List, Optional, Tuple

from ... import cli, limits
from ...errors import VoiceForgeError
from ..widgets import LimitBadge, TextPanel, VoiceChooser, button, check, combo, copy_text, entry, limit_bounds, spin
from .base import Page

__all__ = ['IdentityPage', 'check_identity_form', 'guid_entry_chars', 'FIELD_LABELS']

#: the form's labels, used in messages (never the internal field names)
FIELD_LABELS = {'name': 'Name', 'gender': 'Gender', 'age': 'Age', 'speaker': 'Speaker', 'style': 'Style',
                'base_pitch_hz': 'Base pitch', 'base_speed_wpm': 'Base speed'}
#: what the engine accepts (the same limits as ``voiceforge.cli.set_identity``)
PITCH_RANGE = (30, 1000)
SPEED_RANGE = (30, 0xFFFE)
AGE_RANGE = (0, 200)


def pitch_range() -> Tuple[int, int]:
    """Base pitch limits now: :data:`PITCH_RANGE`, or the engine's hard limits in extreme values mode."""
    lo, hi = limit_bounds('ms.base_pitch_hz')
    return int(math.ceil(lo)), int(hi)


def age_range() -> Tuple[int, int]:
    """Age (TTSAGE) limits now: :data:`AGE_RANGE`, or 0..65535 in extreme values mode."""
    lo, hi = limit_bounds('ms.age')
    return int(lo), int(hi)


def _number(text: str) -> Optional[float]:
    try:
        v = float(str(text).strip().replace(',', '.'))
    except ValueError:
        return None
    return v if math.isfinite(v) else None


#: the widest a mode GUID can print: {8-4-4-4-12} hex digits (the width of the widest digit is used)
GUID_PATTERN = '{%s-%s-%s-%s-%s}' % ('#' * 8, '#' * 4, '#' * 4, '#' * 4, '#' * 12)


def guid_entry_chars(entry: tk.Misc) -> int:
    """The ``width`` (in characters of '0') a ttk.Entry needs to show a whole braced GUID in its own
    font: a proportional font draws hex letters such as 'D' wider than '0', so 38 characters cut off
    the closing brace."""
    try:
        f = tkfont.Font(root=entry, font=str(entry.cget('font') or '') or 'TkTextFont')
        widest = max(f.measure(c) for c in '0123456789ABCDEF')
        need = f.measure(GUID_PATTERN.replace('#', '')) + 32 * widest
        zero = max(1, f.measure('0'))
    except tk.TclError:
        return 40
    return max(len(GUID_PATTERN), int(math.ceil(need / float(zero))) + 1)


def check_identity_form(values: Dict[str, str]) -> Tuple[Dict[str, Any], List[str]]:
    """Read the Identity form (``{'name', 'gender', 'age', 'speaker', 'style', 'pitch', 'wpm'}`` as
    typed) into typed values. Returns (values, problems): each problem is a plain sentence that names
    the field as the form labels it ("Base pitch must be between 30 and 1000 Hz.")."""
    out: Dict[str, Any] = {}
    probs: List[str] = []
    name = values.get('name', '').strip()
    why = cli.identity_problem('name', name)
    if why:
        probs.append('Name: %s.' % why.replace('the voice name', 'the name'))
    out['name'] = name
    gender = values.get('gender', '').strip()
    if gender not in ('male', 'female', 'neutral'):
        probs.append('Gender must be male, female or neutral.')
    out['gender'] = gender
    for k in ('speaker', 'style'):
        v = values.get(k, '').strip()
        why = cli.identity_problem(k, v)
        if why:
            probs.append('%s: %s.' % (FIELD_LABELS[k], why))
        out[k] = v
    age_txt = values.get('age', '').split('(')[0].strip()
    age = _number(age_txt) if age_txt else None
    ages = age_range()
    if age_txt and (age is None or age != int(age) or not ages[0] <= age <= ages[1]):
        probs.append('Age must be a whole number from %d to %d (30 = adult).' % ages)
    elif age is not None:
        out['age'] = int(age)
    for key, field, (lo, hi), unit in (('pitch', 'base_pitch_hz', pitch_range(), 'Hz'),
                                       ('wpm', 'base_speed_wpm', SPEED_RANGE, 'words per minute')):
        txt = values.get(key, '').strip()
        if not txt:
            continue
        v = _number(txt)
        if v is None or not lo <= int(round(v)) <= hi:
            probs.append('%s must be a number between %d and %d %s.' % (FIELD_LABELS[field], lo, hi, unit))
        else:
            out[field] = float(v)
    return out, probs


class IdentityPage(Page):
    key = 'identity'
    title = 'Identity'
    subtitle = 'What SAPI 4 programs and MS Agent see: name, gender, age, base pitch and speed, the mode GUID.'
    help_topic = 'identity-and-guids'
    nav_tip = 'Name, gender, age, speaker, style, base pitch/speed and the mode GUID of the current voice.'

    def build(self, body: ttk.Frame) -> None:
        from ...ms import presets
        self.ages = presets.TTSAGE
        top = ttk.Frame(body)
        top.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 10))
        self.chooser = VoiceChooser(top, self.app, 'Voice:', 'The voice whose identity you edit (the current voice).',
                                    follow_current=True, width=28)
        self.chooser.grid(row=0, column=0, sticky='w')
        form = ttk.Frame(body)
        form.grid(row=1, column=0, sticky='nw')
        self.vars = {k: tk.StringVar() for k in ('name', 'gender', 'age', 'speaker', 'style', 'pitch', 'wpm', 'guid')}
        r = 0

        def label(text: str) -> None:
            # natural width: the column fits its longest label ('Base speed (wpm)' was cut at 15 characters)
            ttk.Label(form, text=text).grid(row=r, column=0, sticky='w', pady=4, padx=(0, 10))
        label('Name')
        entry(form, self.vars['name'], 'The mode name SAPI 4 and MS Agent list (ANSI characters, up to 261). Two '
                                       'installed voices should not share a name.', width=28).grid(row=r, column=1,
                                                                                                    sticky='ew')
        r += 1
        label('Gender')
        combo(form, self.vars['gender'], ['male', 'female', 'neutral'], 'Gender reported to programs that choose a '
              'voice by gender. It does not change the sound.', width=12).grid(row=r, column=1, sticky='w')
        r += 1
        label('Age')
        combo(form, self.vars['age'], ['%d (%s)' % (v, k) for k, v in self.ages.items()], lambda: 'SAPI 4 age value '
              '(TTSAGE): 1 baby, 3 toddler, 6 child, 14 adolescent, 30 adult, 70 elderly. You can also type a number '
              '%d-%d%s.' % (age_range() + (' (extreme values mode; normally 0-200)' if limits.extreme() else '',)),
              width=16, readonly=False).grid(row=r, column=1, sticky='w')
        self.age_badge = LimitBadge(form, self.vars['age'], 'ms.age',
                                    transform=None)
        self.age_badge.grid(row=r, column=1, sticky='w', padx=(150, 0))
        r += 1
        label('Speaker')
        entry(form, self.vars['speaker'], 'Free text describing the speaker (Sam\'s is "Sam").', width=28).grid(
            row=r, column=1, sticky='ew')
        r += 1
        label('Style')
        entry(form, self.vars['style'], 'Free text describing the style (for example Business, Cartoon).',
              width=28).grid(row=r, column=1, sticky='ew')
        r += 1
        label('Base pitch (Hz)')
        lo, hi = pitch_range()
        self.pitch_spin = spin(form, self.vars['pitch'], lo, hi, 1, lambda: 'The pitch the voice speaks at by default, '
                               '%d to %d Hz%s. The engine scales the whole intonation from it, and MS Agent pitch '
                               'settings are relative to it.' % (pitch_range() + (
                                   ' (extreme values mode; normally 30 to 1000)' if limits.extreme() else '',)),
                               width=8)
        self.pitch_spin.grid(row=r, column=1, sticky='w')
        self.pitch_badge = LimitBadge(form, self.vars['pitch'], 'ms.base_pitch_hz')
        self.pitch_badge.grid(row=r, column=1, sticky='w', padx=(90, 0))
        r += 1
        label('Base speed (wpm)')
        spin(form, self.vars['wpm'], 30, 600, 5, 'Reference speed in words per minute. On its own it changes how '
             'absolute speed requests (\\Spd\\, an MS Agent character\'s speed) are read, not the default tempo; '
             'tick "retime" to change the tempo too.', width=8).grid(row=r, column=1, sticky='w')
        r += 1
        self.retime = tk.BooleanVar(value=False)
        check(form, 'retime (really speak at this speed)', self.retime, 'Also scale every phone duration so the voice '
              'actually speaks at the new speed (like the Designer\'s Duration slider).').grid(row=r, column=1,
                                                                                          columnspan=2, sticky='w')
        r += 1
        label('Mode GUID')
        g = ttk.Entry(form, textvariable=self.vars['guid'], width=38, state='readonly')
        g.configure(width=guid_entry_chars(g))
        g.grid(row=r, column=1, sticky='w')
        self.guid_entry = g
        from ..tooltip import tip
        tip(g, 'The TTS mode GUID: MS Agent selects the voice with Character.TTSModeID = "{this GUID}". Every '
               'installed voice needs its own.')
        button(form, 'Copy', lambda: copy_text(self, self.vars['guid'].get()), 'Copy the GUID to the clipboard.',
               width=6).grid(row=r, column=2, sticky='w', padx=(6, 0))
        r += 1
        self.new_guid = tk.BooleanVar(value=False)
        check(form, 'give it a new GUID (and its variants too)', self.new_guid, 'Needed when the voice would '
              'otherwise clash with another installed voice, for example a copy of a voice you already installed. '
              'Stock voices get new GUIDs automatically on the first edit.').grid(row=r, column=1, columnspan=2,
                                                                                   sticky='w', pady=(6, 0))
        r += 1
        bar = ttk.Frame(form)
        bar.grid(row=r, column=1, columnspan=2, sticky='w', pady=(14, 0))
        self.apply_btn = button(bar, 'Apply', self.apply, 'Check the values and apply them to the voice (a session copy; '
                                'nothing is written to disk until you save).', style='Accent.TButton')
        self.apply_btn.pack(side='left')
        button(bar, 'Revert', self.load, 'Discard the edits in this form and show the voice\'s current values.').pack(
            side='left', padx=6)
        self.notes = TextPanel(body, self.app, height=7, width=24, tooltip='Result of the last Apply: what changed '
                                                                         'and why.')
        self.notes.grid(row=1, column=1, sticky='nsew', padx=(18, 0))
        body.columnconfigure(1, weight=1)
        body.rowconfigure(1, weight=1)
        self._intro()

    def _intro(self) -> None:
        p = self.notes
        p.set('What these fields are for\n', 'h')
        p.append("Name, gender, age, speaker and style are what SAPI 4 programs show and use to pick a voice. "
                 "They do not change the sound.\n\n"
                 "Base pitch is the pitch the voice speaks at by default; MS Agent's pitch setting and the \\Pit\\ "
                 "tag are relative to it.\n\n"
                 "Base speed is a reference: alone it changes how absolute speed requests are read. Tick 'retime' "
                 "to make the voice really speak at the new speed.\n\n"
                 "The mode GUID is the voice's identity for MS Agent (Character.TTSModeID). Two installed voices "
                 "must never share one: a stock voice gets fresh GUIDs automatically when you first edit it.\n",
                 'muted')

    def on_extreme(self, on: bool) -> None:
        """View > Extreme values changed: the base pitch box reaches 10..4000 Hz and Age 0..65535 while it is on."""
        lo, hi = pitch_range()
        try:
            self.pitch_spin.configure(from_=lo, to=hi)
        except tk.TclError:
            pass
        for b in (self.pitch_badge, self.age_badge):
            b.update_badge()

    def on_show(self) -> None:
        if self.app.session.current is None:
            try:
                self.app.session.open('mary')
            except VoiceForgeError as e:
                self.app.show_exception(e, 'opening Mary')
        self.load()

    def on_session(self, event: str) -> None:
        if event == 'current' or event == 'voices':
            self.load()

    def load(self) -> None:
        e = self.app.session.current
        if e is None:
            for v in self.vars.values():
                v.set('')
            return
        v = e.voice
        self.vars['name'].set(v.name)
        self.vars['gender'].set(v.gender if isinstance(v.gender, str) else str(v.gender))
        age_label = next(('%d (%s)' % (val, k) for k, val in self.ages.items() if val == v.age), str(v.age))
        self.vars['age'].set(age_label)
        self.vars['speaker'].set(v.speaker or '')
        self.vars['style'].set(v.style or '')
        self.vars['pitch'].set(str(v.base_pitch_hz))
        self.vars['wpm'].set(str(v.base_speed_wpm))
        self.vars['guid'].set(v.guid)
        self.new_guid.set(False)
        self.retime.set(False)

    def apply(self) -> None:
        e = self.app.session.current
        if e is None:
            self.app.show_error('Open a voice first.')
            return
        old = e.voice
        values, problems = check_identity_form({k: self.vars[k].get() for k in self.vars})
        if problems:
            self.app.show_error(problems[0] if len(problems) == 1 else
                                'Some fields need fixing before the identity can change:', problems=problems
                                if len(problems) > 1 else ())
            return
        kw: Dict[str, Any] = {}
        changed: List[str] = []
        for k in ('name', 'gender', 'speaker', 'style', 'age', 'base_pitch_hz', 'base_speed_wpm'):
            if k not in values:
                continue
            was = getattr(old, k)
            now = values[k]
            same = (now == (was or '')) if isinstance(now, str) else (was is not None and float(now) == float(was))
            if not same:
                kw[k] = now
                changed.append('%s: %s -> %s' % (FIELD_LABELS[k], _show(was), _show(now)))
        new_guid = bool(self.new_guid.get())
        if not kw and not new_guid:
            self.notes.set('Nothing changed.\n', 'muted')
            return
        notes = []
        with e.lock:
            if cli.stock_guid_reused(old):
                cand = old.clone(name=kw.get('name') or '%s Custom' % old.name, new_guid=True)
                notes.append('%s carries the stock GUID, so the edits went to a copy, %s %s.' % (old.name, cand.name,
                                                                                               cand.guid))
                new_guid = False
            else:
                cand = copy.deepcopy(old)
            try:
                notes += cli.set_identity(cand, new_guid=new_guid, retime=bool(self.retime.get()), **kw)
            except VoiceForgeError as ex:
                self.app.show_exception(ex, 'changing the identity')
                return
            before = set(old.validate(strict=False))
            added = [m for m in cand.validate(strict=False) if m not in before]
            if added:
                self.app.show_error('Not applied: the identity would make the voice invalid: %s' % added[0],
                                    problems=added)
                return
            e.replace_voice(cand, 'identity edited')
        self.app.session.changed(e)
        self.notes.set('Applied to %s %s.\n' % (cand.name, cand.guid), 'ok')
        if changed:
            self.notes.append('Changed:\n', 'bold')
            for c in changed:
                self.notes.append('  %s\n' % c)
        if new_guid or cand.guid != old.guid:
            self.notes.append('  Mode GUID: %s -> %s\n' % (old.guid, cand.guid))
        for n in notes:
            self.notes.append('• %s\n' % n)
        self.notes.append('Unsaved: save the voice on Build & Install (or File > Save).\n', 'muted')


def _show(v: Any) -> str:
    """A field value for the change list ('(empty)' for nothing, whole numbers without '.0')."""
    if v is None or v == '':
        return '(empty)'
    if isinstance(v, float) and v == int(v):
        return '%d' % int(v)
    return repr(v) if isinstance(v, str) else str(v)
