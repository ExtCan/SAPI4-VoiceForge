"""Reusable widgets of the desktop program.

Every factory here takes a tooltip text and attaches it, so a page cannot forget one:
:func:`button`, :func:`entry`, :func:`combo`, :func:`check`, :func:`radio`, :func:`spin`.
Composite widgets: :class:`ParamSlider` (label + scale + value box + reset), :class:`TextPanel`
(scrolling Text, read-only or editable), :class:`ScrollFrame`, :class:`ClipPlayer` (play / stop /
save one rendered clip), :class:`VoiceChooser` (open voices + stock voices), :class:`LevelMeter`,
:class:`RecorderDialog` (record from the microphone) and :class:`ErrorDialog`.

Extreme mode (ARCHITECTURE 16, :mod:`voiceforge.limits`): a :class:`ParamSlider` given ``limit=`` (a limits key
such as ``'ms.pitch_scale'``) or ``ext=(lo, hi)`` widens to its extreme range while the mode is on
(:meth:`ParamSlider.apply_extreme_all`, called by the main window when View > Extreme values changes) and shows
a red badge (EXTREME / UNSTABLE / CRASH) when its value is outside the recommended range in extreme mode, past
the normal range, or in an unstable/crash tier. :class:`ExtremeBadge` is the same red badge for other places
(the status bar).
"""
from __future__ import annotations

import logging
import math
import tkinter as tk
import weakref
from tkinter import ttk
from typing import TYPE_CHECKING, Any, Callable, List, Optional, Sequence, Tuple

import numpy as np

from .. import limits
from . import audio
from .tooltip import tip

if TYPE_CHECKING:                                   # pragma: no cover
    from .app import VoiceForgeApp

log = logging.getLogger('voiceforge.gui.widgets')

__all__ = ['button', 'entry', 'combo', 'check', 'radio', 'spin', 'wrap_label', 'FlowRow', 'ParamSlider', 'TextPanel',
           'ScrollFrame', 'ClipPlayer', 'VoiceChooser', 'LevelMeter', 'RecorderDialog', 'ErrorDialog', 'copy_text',
           'fmt_num', 'default_text', 'ExtremeBadge', 'BADGE_BG', 'BADGE_FG', 'badge_for_tier', 'LimitBadge',
           'limit_bounds', 'is_crash_error', 'confirm_crash_twice', 'page_part', 'fit_notebook']


# =============================================================================================
# small factories (each attaches a tooltip)
# =============================================================================================
def button(parent: tk.Misc, text: str, command: Callable[[], Any], tooltip: str, style: Optional[str] = None,
           **kw) -> ttk.Button:
    b = ttk.Button(parent, text=text, command=command, **kw)
    if style:
        b.configure(style=style)
    tip(b, tooltip)
    return b


def entry(parent: tk.Misc, var: tk.Variable, tooltip: str, width: int = 30, **kw) -> ttk.Entry:
    e = ttk.Entry(parent, textvariable=var, width=width, **kw)
    tip(e, tooltip)
    return e


def combo(parent: tk.Misc, var: tk.Variable, values: Sequence[str], tooltip: str, width: int = 24,
          readonly: bool = True, **kw) -> ttk.Combobox:
    c = ttk.Combobox(parent, textvariable=var, values=list(values), width=width,
                     state='readonly' if readonly else 'normal', **kw)
    tip(c, tooltip)
    return c


def check(parent: tk.Misc, text: str, var: tk.Variable, tooltip: str, **kw) -> ttk.Checkbutton:
    c = ttk.Checkbutton(parent, text=text, variable=var, **kw)
    tip(c, tooltip)
    return c


def radio(parent: tk.Misc, text: str, var: tk.Variable, value: Any, tooltip: str, **kw) -> ttk.Radiobutton:
    r = ttk.Radiobutton(parent, text=text, variable=var, value=value, **kw)
    tip(r, tooltip)
    return r


def spin(parent: tk.Misc, var: tk.Variable, lo: float, hi: float, step: float, tooltip: str, width: int = 8,
         **kw) -> ttk.Spinbox:
    s = ttk.Spinbox(parent, textvariable=var, from_=lo, to=hi, increment=step, width=width, **kw)
    tip(s, tooltip)
    return s


def wrap_label(label: ttk.Label, margin: int = 4, minimum: int = 120, chars: int = 20) -> ttk.Label:
    """Let ``label`` wrap its text at the width it is given (and follow every resize).

    The label then asks for only ``chars`` characters of width, so a long help text never forces the
    window or a column wider; it must be stretched by its manager (grid ``sticky='ew'`` or pack
    ``fill='x'``).

    Until it is first shown it wraps at about 320 pixels (scaled), so a label on a hidden notebook
    tab does not make the notebook very tall; while hidden it keeps the last width it was shown at."""
    try:
        initial = int(round(320 * max(1.0, float(label.winfo_fpixels('1i')) / 96.0)))
    except tk.TclError:
        initial = 320
    label.configure(width=chars, wraplength=initial)

    def update(_e=None) -> None:
        try:
            if not label.winfo_ismapped():
                return
            w = label.winfo_width()
            if w <= 1:
                return
            wl = max(minimum, int(w) - margin)
            if int(float(str(label.cget('wraplength') or 0))) != wl:
                label.configure(wraplength=wl)
        except (tk.TclError, ValueError):
            pass
    label.bind('<Configure>', update, add='+')
    label.bind('<Map>', update, add='+')
    return label


def fit_notebook(nb: ttk.Notebook) -> Callable[[], None]:
    """Make ``nb`` ask for the size of its selected tab instead of its biggest one.

    A ``ttk.Notebook`` is as tall as its tallest tab on every tab, so one tall tab (the Speech editor's
    Export) pushed everything under and on the other tabs out of a 700 px window (round 4, item 9).
    Here the frames of the tabs that are not shown stop asking for room; the one that is shown still
    grows and shrinks with its content. Returns the function that applies it again (after adding a
    tab)."""
    def update(_e=None) -> None:
        try:
            cur = nb.select()
            for t in nb.tabs():
                w = nb.nametowidget(t)
                if w.winfo_class() not in ('TFrame', 'Frame', 'TLabelframe', 'Labelframe'):
                    continue                    # (a Text or list as a tab: its height means lines)
                shown = t == cur
                w.grid_propagate(shown)
                w.pack_propagate(shown)
                if not shown:
                    w.configure(width=1, height=1)
        except tk.TclError:
            pass
    nb.bind('<<NotebookTabChanged>>', update, add='+')
    update()
    return update


def page_part(parent: tk.Misc, row: int, title: str, tooltip: str = '', first: bool = False) -> ttk.Frame:
    """One titled part of a page that shows its steps one under the other instead of on notebook tabs.

    The part is gridded at ``row`` of ``parent`` (column 0, stretching sideways): a line above it (not for the
    ``first`` part), the ``title`` in the ``Part.TLabel`` style (smaller than the page heading, larger than the
    ``Section.TLabel`` headings inside a part) with ``tooltip``, and a frame for the part's controls, which is
    returned (column 0 stretches). ``frame.part_title`` is the title label."""
    box = ttk.Frame(parent)
    box.grid(row=row, column=0, sticky='ew', pady=(0 if first else 18, 0))
    box.columnconfigure(0, weight=1)
    if not first:
        ttk.Separator(box, orient='horizontal').grid(row=0, column=0, sticky='ew', pady=(0, 10))
    head = ttk.Label(box, text=title, style='Part.TLabel')
    head.grid(row=1, column=0, sticky='w')
    if tooltip:
        tip(head, tooltip)
    inner = ttk.Frame(box, padding=(0, 4, 0, 0))
    inner.grid(row=2, column=0, sticky='ew')
    inner.columnconfigure(0, weight=1)
    inner.part_title = head                              # type: ignore[attr-defined]
    return inner


class FlowRow(ttk.Frame):
    """A row of buttons (and other small widgets) that wraps onto a second line when it is narrow.

    Create the children with the row as parent and :meth:`add` them in order::

        bar = FlowRow(parent)
        bar.grid(row=3, column=0, sticky='ew')       # it must be stretched (sticky 'ew' / fill 'x')
        bar.add(button(bar, 'Open', ...))
        bar.add(button(bar, 'Refresh', ...), gap=18)  # a wider gap before this one

    The row asks for the width of its widest child only, so a long row of buttons never forces the
    window wider; at full width everything sits on one line."""

    def __init__(self, parent: tk.Misc, gap: int = 6, vgap: int = 4, **kw):
        super().__init__(parent, **kw)
        self.gap, self.vgap = int(gap), int(vgap)
        self._items: List[Tuple[tk.Misc, Optional[int]]] = []
        self._pending: Optional[str] = None
        self._last: Tuple[int, ...] = ()
        self.bind('<Configure>', self._schedule, add='+')

    def add(self, widget: tk.Misc, gap: Optional[int] = None) -> tk.Misc:
        """Append ``widget`` (a child of this row); ``gap`` = space before it (default :attr:`gap`)."""
        self._items.append((widget, gap))
        widget.bind('<Configure>', self._schedule, add='+')
        self._schedule()
        return widget

    @property
    def items(self) -> List[tk.Misc]:
        return [w for w, _ in self._items]

    def clear(self) -> None:
        """Destroy every widget of the row (to fill it again)."""
        for w, _ in self._items:
            try:
                w.destroy()
            except tk.TclError:
                pass
        self._items = []
        self._last = ()
        try:
            self.configure(width=1, height=1)
        except tk.TclError:
            pass

    def destroy(self) -> None:
        _cancel_after(self, self._pending)
        self._pending = None
        super().destroy()

    def _schedule(self, _e=None) -> None:
        if self._pending is None:
            try:
                self._pending = self.after_idle(self.relayout)
            except tk.TclError:
                self._pending = None

    def relayout(self) -> None:
        """Place the children in lines that fit the current width."""
        self._pending = None
        try:
            width = self.winfo_width()
            sizes = [(w.winfo_reqwidth(), w.winfo_reqheight()) for w, _ in self._items]
            if width <= 1:
                width = sum(s[0] for s in sizes) + self.gap * len(sizes)
            key = (width,) + tuple(x for s in sizes for x in s)
            if key == self._last:
                return
            self._last = key
            lines: List[List[Tuple[tk.Misc, int, int]]] = [[]]       # (widget, x, height) per line
            x = 0
            for (w, g), (rw, rh) in zip(self._items, sizes):
                gap = self.gap if g is None else int(g)
                if x > 0 and x + gap + rw > width:
                    lines.append([])
                    x = 0
                elif x > 0:
                    x += gap
                lines[-1].append((w, x, rh))
                x += rw
            y = 0
            for line in lines:                         # each line's items centred on its tallest one
                line_h = max([h for _, _, h in line] or [0])
                for w, lx, h in line:
                    w.place(x=lx, y=y + (line_h - h) // 2)
                y += line_h + self.vgap
            self.configure(width=max([s[0] for s in sizes] or [1]), height=max(1, y - self.vgap))
        except tk.TclError:
            pass


def copy_text(widget: tk.Misc, text: str) -> None:
    """Put ``text`` on the clipboard."""
    widget.clipboard_clear()
    widget.clipboard_append(text)


def _cancel_after(widget: tk.Misc, after_id: Optional[str]) -> None:
    """Cancel a pending ``after`` / ``after_idle`` call (before the widget is destroyed: Tk would
    otherwise report "invalid command name" when it fires)."""
    if after_id is not None:
        try:
            widget.after_cancel(after_id)
        except tk.TclError:
            pass


def fmt_num(x: float, step: float) -> str:
    """``x`` with as many decimals as ``step`` needs."""
    if step >= 1:
        return '%d' % int(round(x))
    dec = max(0, min(4, int(math.ceil(-math.log10(step) - 1e-9))))
    return '%.*f' % (dec, x)


def default_text(default: float, step: float) -> str:
    """The last line of a slider tooltip: 'Default: 0.60.', or 'Default: 1 (no change).' for the
    neutral 0 and 1 of factors and offsets."""
    shown = fmt_num(default, step)
    if float(default) in (0.0, 1.0):
        return 'Default: %s (no change).' % shown
    return 'Default: %s.' % shown


# =============================================================================================
# extreme badge
# =============================================================================================
#: colours of the red EXTREME badge (the same in the light and the dark theme)
BADGE_BG = '#c62828'
BADGE_FG = '#ffffff'
_BADGE_FONT = ('Segoe UI', 7, 'bold')
#: the smaller badge of a slider, which covers the slider's unit column (as wide as 6 small characters)
_SLIDER_BADGE_FONT = ('Segoe UI', 6, 'bold')


def badge_for_tier(t: Optional[str], extreme_on: bool) -> Optional[str]:
    """Badge text for a tier of :mod:`voiceforge.limits`: 'CRASH', 'UNSTABLE', 'EXTREME' (past the normal
    range, or outside the recommended range while extreme mode is on) or None."""
    if t == 'crash':
        return 'CRASH'
    if t == 'unstable':
        return 'UNSTABLE'
    if t == 'extreme' or (t == 'outside-recommended' and extreme_on):
        return 'EXTREME'
    return None


class ExtremeBadge(tk.Label):
    """A small red label ('EXTREME' by default); :meth:`show` / :meth:`hide` keep its grid or pack slot."""

    def __init__(self, parent: tk.Misc, text: str = 'EXTREME', tooltip: str = '', **kw):
        super().__init__(parent, text=text, bg=BADGE_BG, fg=BADGE_FG, font=_BADGE_FONT, padx=4, pady=0, **kw)
        self._tip = tooltip
        tip(self, lambda: self._tip or limits.TIER_HELP['extreme'])
        self.visible = True

    def set_tooltip(self, text: str) -> None:
        self._tip = text

    def show(self, text: Optional[str] = None, tooltip: Optional[str] = None) -> None:
        if text is not None:
            self.configure(text=text)
        if tooltip is not None:
            self._tip = tooltip
        if not self.visible:
            mgr = self.winfo_manager()
            if mgr == 'grid' or getattr(self, '_was', None) == 'grid':
                self.grid()
            elif getattr(self, '_was', None) == 'pack' and getattr(self, '_pack_info', None):
                self.pack(**self._pack_info)
            self.visible = True

    def hide(self) -> None:
        if not self.visible:
            return
        mgr = self.winfo_manager()
        self._was = mgr
        if mgr == 'grid':
            self.grid_remove()
        elif mgr == 'pack':
            self._pack_info = {k: v for k, v in self.pack_info().items() if k != 'in'}
            self.pack_forget()
        self.visible = False


class LimitBadge(ExtremeBadge):
    """A red badge that follows a Tk variable holding a number for a :mod:`voiceforge.limits` key (spin boxes and
    entries that are not :class:`ParamSlider` s): EXTREME / UNSTABLE / CRASH as :func:`badge_for_tier` says,
    hidden otherwise. ``key`` may be a callable returning the key (or None for no check)."""

    def __init__(self, parent: tk.Misc, var: tk.Variable, key: Any, enabled: Optional[Callable[[], bool]] = None,
                 transform: Optional[Callable[[float], float]] = None,
                 parse: Optional[Callable[[str], Optional[float]]] = None, **kw):
        super().__init__(parent, **kw)
        self.var, self.key, self.enabled, self.transform, self.parse = var, key, enabled, transform, parse
        self._trace = var.trace_add('write', lambda *a: self.update_badge())
        # the first update waits until the caller has placed the badge (grid/pack), so hide() keeps its slot
        self._first = self.after_idle(self.update_badge)

    def current_key(self) -> Optional[str]:
        return self.key() if callable(self.key) else self.key

    def current_tier(self) -> Optional[str]:
        key = self.current_key()
        if not key or (self.enabled is not None and not self.enabled()):
            return None
        import re
        if self.parse is not None:
            try:
                v = self.parse(str(self.var.get()))
            except (ValueError, tk.TclError):
                v = None
            if v is None:
                return None
            try:
                return limits.tier(key, float(v))
            except (KeyError, ValueError):
                return None
        try:
            m = re.match(r'\s*([-+]?\d+(?:[.,]\d*)?(?:[eE][-+]?\d+)?)', str(self.var.get()))   # '30 (adult)' -> 30
            v = float(m.group(1).replace(',', '.')) if m else float('nan')
        except (ValueError, tk.TclError):
            return None
        if not math.isfinite(v):
            return None
        if self.transform is not None:
            v = self.transform(v)
        try:
            return limits.tier(key, v)
        except (KeyError, ValueError):
            return None

    def update_badge(self) -> None:
        try:
            t = self.current_tier()
            text = badge_for_tier(t, limits.extreme())
            if text:
                self.show(text, limits.TIER_HELP[t])
            else:
                self.hide()
        except tk.TclError:
            pass

    def destroy(self) -> None:
        _cancel_after(self, getattr(self, '_first', None))
        try:
            self.var.trace_remove('write', self._trace)
        except (tk.TclError, ValueError):
            pass
        super().destroy()


def limit_bounds(key: str, extreme: Optional[bool] = None) -> Tuple[float, float]:
    """(lo, hi) of a :mod:`voiceforge.limits` key in the current mode (extreme mode widens it)."""
    lo, hi = limits.bounds(key, extreme)
    return float(lo), float(hi)


def is_crash_error(message: str) -> bool:
    """True for a plan error that only a double confirmation can lift (values known to crash an engine)."""
    low = str(message).lower()
    return 'known to crash' in low or 'confirm_crash' in low or 'confirm twice' in low


def confirm_crash_twice(app: 'VoiceForgeApp', what: str, problems: Sequence[str] = ()) -> bool:
    """Ask twice before installing something with values known to crash an original engine (ROADMAP D.3:
    crash-tier values are for previews and WAV export; an install needs two explicit confirmations).
    Returns True only when both answers are yes."""
    detail = '\n'.join('• ' + p for p in list(problems)[:4])
    first = ('%s uses values known to crash the original engine for at least some texts.\n\n%s\n\nInside MS Agent '
             'a crash closes the whole program that speaks. Previews and WAV export are safe because they run in '
             'a separate process.\n\nInstall it anyway?' % (what, detail)).replace('\n\n\n\n', '\n\n')
    if not app.ask_yes_no('Values that crash the engine (1 of 2)', first):
        app.set_status('install not planned: the values crash the engine (change them, or confirm twice)')
        return False
    second = ('Second confirmation.\n\nInstall %s with values known to crash the engine? Every program that uses '
              'this voice can crash when it speaks. You can undo it with the uninstall script.' % what)
    if not app.ask_yes_no('Values that crash the engine (2 of 2)', second):
        app.set_status('install not planned: the second confirmation was declined')
        return False
    return True


# =============================================================================================
# parameter slider
# =============================================================================================
class ParamSlider(ttk.Frame):
    """One numeric parameter: name, slider, value box, unit, reset button. ``value`` reads it.

    Extreme mode: ``limit`` (a :mod:`voiceforge.limits` key) supplies the extreme range, the recommended range
    (when ``rec`` is not given) and the tier of each value; ``ext=(lo, hi)`` and ``tier=fn(value) -> tier``
    do the same by hand. While extreme mode is on (:meth:`set_extreme`) such a slider spans its extreme
    range; turning it off narrows it again (a value outside is clamped and reported through ``on_change``).
    A red badge marks values that are outside the recommended range in extreme mode, past the normal
    range, or unstable / crashing in the original engine."""

    _instances: 'weakref.WeakSet[ParamSlider]' = weakref.WeakSet()

    def __init__(self, parent: tk.Misc, label: str, lo: float, hi: float, default: float, step: float,
                 unit: str = '', help: str = '', rec: Optional[Tuple[float, float]] = None, example: str = '',
                 on_change: Optional[Callable[[float], None]] = None, label_width: int = 16,
                 ext: Optional[Tuple[float, float]] = None, limit: Optional[str] = None,
                 tier: Optional[Callable[[float], str]] = None):
        super().__init__(parent)
        if limit:
            lim = limits.get(limit)
            if ext is None:
                ext = (lim.range.ext_lo, lim.range.ext_hi)
            if rec is None:
                rec = (lim.range.rec_lo, lim.range.rec_hi)
            if tier is None:
                tier = lambda v, _k=limit: limits.tier(_k, v)          # noqa: E731
        self.limit_key = limit
        self.normal = (float(lo), float(hi))
        self.ext: Optional[Tuple[float, float]] = (min(float(ext[0]), float(lo)), max(float(ext[1]), float(hi))) \
            if ext is not None else None
        self.rec = (float(rec[0]), float(rec[1])) if rec else None
        self.tier_fn = tier
        self.extreme_on = self.ext is not None and limits.extreme()
        self.lo, self.hi = self.ext if self.extreme_on else self.normal
        self.default, self.step = float(default), float(step)
        self.on_change = on_change
        self.var = tk.DoubleVar(value=self.default)
        self.text = tk.StringVar(value=fmt_num(self.default, self.step))
        self._busy = False
        self._label_text, self._unit_text, self._help, self._example = label, unit, help, example
        self.tooltip = self._make_tip()
        self.label = ttk.Label(self, text=label, width=label_width, anchor='w', justify='left')
        # a label longer than the column wraps onto a second line instead of being cut off
        self.label.configure(wraplength=max(40, self.label.winfo_reqwidth() - 2))
        self.label.grid(row=0, column=0, sticky='w')
        tip(self.label, lambda: self.tooltip)
        track = self.min_track(self)
        self.scale = ttk.Scale(self, from_=self.lo, to=self.hi, variable=self.var, orient='horizontal',
                               command=self._from_scale, length=track)
        self.scale.grid(row=0, column=1, sticky='ew', padx=(4, 6))
        tip(self.scale, lambda: self.tooltip + '\nDrag, or click and use the arrow keys.')
        self.box = ttk.Spinbox(self, textvariable=self.text, from_=self.lo, to=self.hi, increment=self.step, width=6,
                               command=self._from_box)
        self.box.grid(row=0, column=2)
        tip(self.box, lambda: 'Type an exact value for %s and press Enter. %s' % (label.lower(), self._range_text()))
        self.box.bind('<Return>', lambda e: self._from_box())
        self.box.bind('<FocusOut>', lambda e: self._from_box())
        self.unit = ttk.Label(self, text=unit, width=6, anchor='w', style='Small.TLabel')
        self.unit.grid(row=0, column=3, sticky='w', padx=(4, 0))
        self.reset_btn = ttk.Button(self, text='↺', width=3, command=self.reset, style='Small.TButton')
        self.reset_btn.grid(row=0, column=4, padx=(2, 0))
        tip(self.reset_btn, lambda: 'Reset %s to %s.' % (self._label_text.lower(), fmt_num(self.default, self.step)))
        # the red badge covers the unit column while it shows (the unit stays in the tooltips): every slider keeps
        # the same width and the value boxes of a column of sliders stay aligned
        self.badge = ExtremeBadge(self)
        self.badge.configure(padx=1, borderwidth=0, font=_SLIDER_BADGE_FONT)    # as narrow as the unit column
        self.badge.grid(row=0, column=3, sticky='w', padx=(4, 0))
        self.badge.hide()
        self.columnconfigure(1, weight=1, minsize=track)
        ParamSlider._instances.add(self)
        self._update_badge()

    # -- extreme mode -------------------------------------------------------------------------------
    def _range_text(self) -> str:
        step, unit = self.step, self._unit_text
        rng = 'Range %s to %s%s' % (fmt_num(self.lo, step), fmt_num(self.hi, step), ' ' + unit if unit else '')
        if self.rec:
            rng += ' (recommended %s to %s)' % (fmt_num(self.rec[0], step), fmt_num(self.rec[1], step))
        if self.extreme_on:
            rng += '; extreme mode: the normal range is %s to %s' % (fmt_num(self.normal[0], step),
                                                                    fmt_num(self.normal[1], step))
        elif self.ext is not None and self.ext != self.normal:
            rng += '; extreme mode allows %s to %s' % (fmt_num(self.ext[0], step), fmt_num(self.ext[1], step))
        return rng

    def _make_tip(self) -> str:
        rng = self._range_text()
        help_ = self._help
        base_tip = '%s. %s.' % (help_.strip().rstrip('.'), rng) if help_.strip() else rng + '.'
        if self._example:
            base_tip += '\nTip: ' + self._example
        return base_tip + '\n' + default_text(self.default, self.step)

    def current_tier(self) -> str:
        """The tier of the current value (:data:`voiceforge.limits.TIERS`)."""
        v = self.value
        t = None
        if self.tier_fn is not None:
            try:
                t = self.tier_fn(v)
            except Exception:                        # noqa: BLE001 - a tier is a hint, never an error
                t = None
        if t not in limits.TIERS:
            if not self.normal[0] - 1e-9 <= v <= self.normal[1] + 1e-9:
                t = 'extreme'
            elif self.rec and not self.rec[0] - 1e-9 <= v <= self.rec[1] + 1e-9:
                t = 'outside-recommended'
            else:
                t = 'ok'
        return t

    def badge_text(self) -> Optional[str]:
        """'EXTREME', 'UNSTABLE', 'CRASH' or None for the current value."""
        return badge_for_tier(self.current_tier(), limits.extreme() or self.extreme_on)

    def _update_badge(self) -> None:
        b = getattr(self, 'badge', None)
        if b is None:
            return
        text = self.badge_text()
        if text:
            b.show(text, limits.TIER_HELP[self.current_tier()])
        else:
            b.hide()

    def set_extreme(self, on: bool) -> None:
        """Widen to the extreme range (``on``) or back to the normal range; only sliders that know an extreme
        range change their bounds, every slider updates its badge."""
        on = bool(on) and self.ext is not None
        if on != self.extreme_on:
            self.extreme_on = on
            self.lo, self.hi = self.ext if on else self.normal
            try:
                self.scale.configure(from_=self.lo, to=self.hi)
                self.box.configure(from_=self.lo, to=self.hi)
            except tk.TclError:
                return
            self.tooltip = self._make_tip()
            v = self.value
            if not self.lo <= v <= self.hi:
                self.set(v, notify=True)              # clamps to the narrower range and tells the page
                return
        self._update_badge()

    @classmethod
    def apply_extreme_all(cls, on: Optional[bool] = None) -> int:
        """:meth:`set_extreme` on every live slider (``on`` None = the switch of :mod:`voiceforge.limits`).
        Returns how many sliders were updated.

        Narrowing a slider can clamp its value and call the page's ``on_change``; an error raised there
        does not stop the other sliders: every slider is updated first, then the first error is raised
        again (the main window shows it and still tells the pages and saves the setting)."""
        on = limits.extreme() if on is None else bool(on)
        n = 0
        errors: List[BaseException] = []
        for sl in list(cls._instances):
            try:
                if sl.winfo_exists():
                    sl.set_extreme(on)
                    n += 1
            except tk.TclError:
                pass
            except Exception as e:                     # noqa: BLE001 - a page callback failed; finish the others
                log.exception('slider %r: switching extreme mode failed', getattr(sl, '_label_text', sl))
                errors.append(e)
        if errors:
            raise errors[0]
        return n

    #: the slider track never gets narrower than this (pixels at 100 % text size)
    MIN_TRACK = 110

    @classmethod
    def min_track(cls, w: tk.Misc) -> int:
        """:data:`MIN_TRACK` in pixels at the screen's text size (150 % gives 165 px)."""
        try:
            scale = max(1.0, float(w.winfo_fpixels('1i')) / 96.0)
        except tk.TclError:
            scale = 1.0
        return int(round(cls.MIN_TRACK * scale))

    @property
    def value(self) -> float:
        return float(self.var.get())

    @value.setter
    def value(self, v: float) -> None:
        self.set(v)

    def set(self, v: float, notify: bool = False) -> None:
        v = max(self.lo, min(self.hi, float(v)))
        self._busy = True
        try:
            self.var.set(v)
            self.text.set(fmt_num(v, self.step))
        finally:
            self._busy = False
        self._update_badge()
        if notify and self.on_change:
            self.on_change(v)

    def reset(self) -> None:
        self.set(self.default, notify=True)

    def set_range(self, lo: float, hi: float, default: Optional[float] = None, step: Optional[float] = None,
                  unit: Optional[str] = None, help: Optional[str] = None) -> None:
        """Give the slider another range (and default, step, unit or help): for a setting whose unit follows another
        one, such as an LFO's depth (cents of pitch, % of volume, octaves of a filter). The value is clamped into
        the new range; nobody is told (the page that calls this knows)."""
        self.normal = (float(lo), float(hi))
        if self.ext is not None:
            self.ext = (min(self.ext[0], self.normal[0]), max(self.ext[1], self.normal[1]))
        self.lo, self.hi = self.ext if self.extreme_on else self.normal
        if default is not None:
            self.default = float(default)
        if step is not None:
            self.step = float(step)
        if unit is not None:
            self._unit_text = unit
            self.unit.configure(text=unit)
        if help is not None:
            self._help = help
        self.scale.configure(from_=self.lo, to=self.hi)
        self.box.configure(from_=self.lo, to=self.hi, increment=self.step)
        self.tooltip = self._make_tip()
        self.set(self.value)

    def set_enabled(self, on: bool) -> None:
        """Enable or grey out the slider, its value box and its reset button (the label stays readable)."""
        st = ['!disabled'] if on else ['disabled']
        for w in (self.scale, self.box, self.reset_btn):
            w.state(st)

    @property
    def enabled(self) -> bool:
        return not self.scale.instate(['disabled'])

    def is_default(self) -> bool:
        return abs(self.value - self.default) < self.step / 2.0

    def _from_scale(self, _value: str) -> None:
        if self._busy:
            return
        v = round(float(self.var.get()) / self.step) * self.step
        self.set(v, notify=True)

    def _from_box(self) -> None:
        try:
            v = float(self.text.get().replace(',', '.'))
        except ValueError:
            self.text.set(fmt_num(self.value, self.step))
            return
        if not math.isfinite(v):
            v = self.default
        self.set(v, notify=True)


# =============================================================================================
# text panel
# =============================================================================================
class TextPanel(ttk.Frame):
    """A Text with a scrollbar. ``readonly`` panels are filled with :meth:`set` / :meth:`append`;
    tags ``ok``, ``warn``, ``err``, ``muted``, ``bold``, ``mono``, ``h`` are predefined."""

    def __init__(self, parent: tk.Misc, app: 'VoiceForgeApp', height: int = 8, readonly: bool = True,
                 wrap: str = 'word', tooltip: Optional[str] = None, mono: bool = False, width: int = 60):
        super().__init__(parent)
        self.app = app
        self.readonly = readonly
        self.text = tk.Text(self, height=height, width=width, wrap=wrap, relief='flat', borderwidth=0,
                            highlightthickness=1, padx=8, pady=6, undo=not readonly,
                            font='VFMono' if mono else 'VFBody')
        self.text._vf_role = 'code' if mono else 'text'
        sb = ttk.Scrollbar(self, orient='vertical', command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set)
        self.text.grid(row=0, column=0, sticky='nsew')
        sb.grid(row=0, column=1, sticky='ns')
        self.hsb: Optional[ttk.Scrollbar] = None
        self.hsb_shown = 0                               # how often the horizontal bar appeared (tests)
        if wrap == 'none':
            # long lines (paths, commands, tracebacks) stay reachable: a horizontal bar appears when needed
            self.hsb = ttk.Scrollbar(self, orient='horizontal', command=self.text.xview)
            self.text.configure(xscrollcommand=self._xset)
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        if tooltip:
            tip(self.text, tooltip)
        if readonly:
            self.text.configure(state='disabled')
            # read-only text can still be selected and copied
            self.text.bind('<Control-c>', lambda e: None)
        app.theme.subscribe(self._colors)
        self._colors()

    def _xset(self, lo: str, hi: str) -> None:
        """xscrollcommand: show the horizontal bar once some line is wider than the box.

        The bar is shown here but only hidden again when the text is replaced (:meth:`set`). Tk measures
        only the lines on screen, so in a box of fixed height the bar itself can push the long line out
        of view; hiding it then brings the line back, and the two used to toggle forever (a busy loop
        that also kept the window from closing)."""
        if self.hsb is None:
            return
        self.hsb.set(lo, hi)
        need = float(lo) > 0.0 or float(hi) < 1.0
        try:
            if need and not self.hsb.winfo_manager():
                self.hsb.grid(row=1, column=0, sticky='ew')
                self.hsb_shown += 1
        except tk.TclError:
            pass

    def _reset_hsb(self) -> None:
        """New text: hide the horizontal bar; :meth:`_xset` shows it again if a line is too wide."""
        if self.hsb is None:
            return
        try:
            if self.hsb.winfo_manager():
                self.hsb.grid_remove()
        except tk.TclError:
            pass

    def _colors(self) -> None:
        c = self.app.theme.colors
        self.app.theme.style_text(self.text)
        t = self.text
        t.tag_configure('ok', foreground=c['ok'])
        t.tag_configure('warn', foreground=c['warn'])
        t.tag_configure('err', foreground=c['err'])
        t.tag_configure('muted', foreground=c['muted'])
        t.tag_configure('bold', font='VFBold')
        t.tag_configure('h', font='VFH3', foreground=c['heading'])
        t.tag_configure('mono', font='VFMono')

    def set(self, text: str = '', tag: Optional[str] = None) -> None:
        self._reset_hsb()
        self.text.configure(state='normal')
        self.text.delete('1.0', 'end')
        if text:
            self.text.insert('end', text, (tag,) if tag else ())
        if self.readonly:
            self.text.configure(state='disabled')

    def append(self, text: str, tag: Optional[str] = None) -> None:
        self.text.configure(state='normal')
        self.text.insert('end', text, (tag,) if tag else ())
        if self.readonly:
            self.text.configure(state='disabled')
        self.text.see('end')

    def get(self) -> str:
        return self.text.get('1.0', 'end-1c')


# =============================================================================================
# scrolling frame
# =============================================================================================
class ScrollFrame(ttk.Frame):
    """A scrolling container: put children into ``.inner``.

    ``fit=False`` (default): a vertical list. The inner frame is as wide as the view (never narrower
    than it asks for) and the view asks for the inner frame's width, so the columns around it leave
    room for the content.

    ``fit=True`` (every page body): the inner frame fills the view when it fits. When the window is
    smaller than the content needs (a small screen, 150 % text size), the inner frame keeps the size
    it asks for and scroll bars appear (vertical, and horizontal when needed) instead of squeezing
    sliders and buttons into slivers.

    The mouse wheel scrolls the innermost container under the pointer that can scroll (Shift+wheel
    scrolls sideways); text boxes, lists and spin boxes keep the wheel for themselves."""

    def __init__(self, parent: tk.Misc, fit: bool = False, max_width: Optional[float] = None, **kw):
        super().__init__(parent, **kw)
        self.fit = bool(fit)
        #: ``fit=True``: pixels (or a callable giving them) by which the inner frame may be shorter than it asks
        #: for before the scroll bar appears; its rows with weight give them up (a page's plot shrinks a little
        #: on a short window, so the controls under it stay in view)
        self.squeeze: Any = 0
        #: ``fit=True``: the inner frame grows with the view only up to this width in inches (never narrower
        #: than it asks for); None = no limit
        self.max_width = max_width
        size = {'width': 40, 'height': 40} if self.fit else {}
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0, **size)
        self.canvas._vf_role = 'bg'
        self.canvas._vf_scrollframe = self                       # type: ignore[attr-defined]
        self.vsb = ttk.Scrollbar(self, orient='vertical', command=self.canvas.yview)
        self.hsb = ttk.Scrollbar(self, orient='horizontal', command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=self.vsb.set, xscrollcommand=self.hsb.set)
        self.inner = ttk.Frame(self.canvas)
        self._win = self.canvas.create_window(0, 0, window=self.inner, anchor='nw')
        self.canvas.grid(row=0, column=0, sticky='nsew')
        if not self.fit:
            self.vsb.grid(row=0, column=1, sticky='ns')
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self._bars = (not self.fit, False)
        self._pending: Optional[str] = None
        self.inner.bind('<Configure>', self._schedule, add='+')
        (self if self.fit else self.canvas).bind('<Configure>', self._schedule, add='+')
        root = self._root()
        if not getattr(root, '_vf_wheel_bound', False):
            root.bind_all('<MouseWheel>', _wheel_dispatch, add='+')
            root.bind_all('<Shift-MouseWheel>', lambda e: _wheel_dispatch(e, horizontal=True), add='+')
            root._vf_wheel_bound = True                          # type: ignore[attr-defined]

    # ------------------------------------------------------------------ layout
    def destroy(self) -> None:
        _cancel_after(self, self._pending)
        self._pending = None
        super().destroy()

    def _schedule(self, _e=None) -> None:
        if self._pending is None:
            try:
                self._pending = self.after_idle(self.relayout)
            except tk.TclError:
                self._pending = None

    def relayout(self) -> None:
        """Size the inner frame and show the scroll bars that are needed (also runs on every resize)."""
        self._pending = None
        try:
            rw, rh = self.inner.winfo_reqwidth(), self.inner.winfo_reqheight()
            if not self.fit:
                if self.canvas.winfo_reqwidth() != rw:
                    self.canvas.configure(width=rw)
                cw = self.canvas.winfo_width()
                w = max(cw, rw) if cw > 1 else rw
                self.canvas.itemconfigure(self._win, width=w)
                self.canvas.configure(scrollregion=(0, 0, w, rh))
                return
            # the inner frame is sized here, so a part of the page that grows later (a notebook tab, a label
            # that wraps onto more lines) changes only what the frame asks for, which fires no event: watch
            # the page's rows instead, whose size or place then changes
            for c in self.inner.winfo_children():
                if not getattr(c, '_vf_scroll_watch', False):
                    c.bind('<Configure>', self._schedule, add='+')
                    c._vf_scroll_watch = True                  # type: ignore[attr-defined]
            aw, ah = self.winfo_width(), self.winfo_height()
            if aw <= 1 or ah <= 1:
                return
            bw, bh = self.vsb.winfo_reqwidth(), self.hsb.winfo_reqheight()
            sq = self.squeeze() if callable(self.squeeze) else self.squeeze
            fit_h = max(1, rh - max(0, int(sq or 0)))         # the least height the content can do with
            need_h = rw > aw
            need_v = fit_h > ah - (bh if need_h else 0)
            if need_v and not need_h:
                need_h = rw > aw - bw
            if (need_v, need_h) != self._bars:
                self._bars = (need_v, need_h)
                if need_v:
                    self.vsb.grid(row=0, column=1, sticky='ns')
                else:
                    self.vsb.grid_remove()
                if need_h:
                    self.hsb.grid(row=1, column=0, sticky='ew')
                else:
                    self.hsb.grid_remove()
            vw, vh = aw - (bw if need_v else 0), ah - (bh if need_h else 0)
            if self.max_width:
                vw = min(vw, max(rw, int(self.winfo_fpixels('%gi' % float(self.max_width)))))
            w, h = max(vw, rw), max(vh, fit_h)
            self.canvas.itemconfigure(self._win, width=w, height=h)
            self.canvas.configure(scrollregion=(0, 0, w, h))
            if not need_h:
                self.canvas.xview_moveto(0)
            if not need_v:
                self.canvas.yview_moveto(0)
        except tk.TclError:                                    # destroyed meanwhile
            pass

    def can_scroll(self, horizontal: bool = False) -> bool:
        """True when the content is bigger than the view in that direction."""
        try:
            if horizontal:
                return self.inner.winfo_width() > self.canvas.winfo_width() + 1
            return self.inner.winfo_height() > self.canvas.winfo_height() + 1
        except tk.TclError:
            return False

    def scroll_into_view(self, widget: tk.Misc) -> None:
        """Scroll so that ``widget`` (a descendant of :attr:`inner`) is visible."""
        try:
            self.update_idletasks()
            y = widget.winfo_rooty() - self.inner.winfo_rooty()
            h, ch, ih = widget.winfo_height(), self.canvas.winfo_height(), max(1, self.inner.winfo_height())
            top = self.canvas.canvasy(0)
            if y < top or y + h > top + ch:
                self.canvas.yview_moveto(max(0.0, min(1.0, (y - 8) / float(ih))))
        except tk.TclError:
            pass

    #: widgets that use the mouse wheel themselves (a spin box would change its value)
    _OWN_WHEEL = ('Text', 'Treeview', 'Listbox', 'TCombobox', 'TSpinbox', 'Spinbox')


def _wheel_dispatch(e, horizontal: bool = False) -> None:
    """Scroll the innermost :class:`ScrollFrame` under the pointer that can scroll."""
    try:
        w = e.widget.winfo_containing(e.x_root, e.y_root)
    except (tk.TclError, KeyError, AttributeError):          # destroyed, or a pointer over another app
        return
    if w is None:
        return
    try:
        if w.winfo_class() in ScrollFrame._OWN_WHEEL:
            return
        step = int(-e.delta / 120) or (-1 if e.delta > 0 else 1)
        m = w
        while m is not None:
            sf = getattr(m, '_vf_scrollframe', None)
            if isinstance(sf, ScrollFrame) and sf.can_scroll(horizontal):
                (sf.canvas.xview_scroll if horizontal else sf.canvas.yview_scroll)(step, 'units')
                return
            m = m.master
    except tk.TclError:
        pass


# =============================================================================================
# audio
# =============================================================================================
class ClipPlayer(ttk.Frame):
    """Play / Stop / Save for one rendered clip (disabled until :meth:`set_clip`)."""

    def __init__(self, parent: tk.Misc, app: 'VoiceForgeApp', label: str, what: str, style: Optional[str] = None):
        super().__init__(parent)
        self.app = app
        self.what = what
        self.pcm: Optional[np.ndarray] = None
        self.rate = 22050
        self.name = 'clip'
        self.title = ttk.Label(self, text=label, width=11, anchor='w')
        self.title.grid(row=0, column=0, sticky='w')
        self.play_btn = button(self, '▶ Play', self.play, 'Play %s.' % what, style=style, width=7)
        self.play_btn.grid(row=0, column=1, padx=2)
        self.stop_btn = button(self, '■', app.stop_audio, 'Stop playback.', width=3)
        self.stop_btn.grid(row=0, column=2, padx=2)
        self.save_btn = button(self, 'Save…', self.save, 'Save %s as a WAV file.' % what, width=6)
        self.save_btn.grid(row=0, column=3, padx=2)
        self.info = wrap_label(ttk.Label(self, text='not rendered yet', style='Small.TLabel'), minimum=60, chars=8)
        self.info.grid(row=0, column=4, sticky='ew', padx=(8, 0))
        self.columnconfigure(4, weight=1)
        self._state()

    def _state(self) -> None:
        st = ['!disabled'] if self.pcm is not None and len(self.pcm) else ['disabled']
        for b in (self.play_btn, self.save_btn):
            b.state(st)

    def set_clip(self, pcm: Optional[np.ndarray], rate: int = 22050, info: str = '', name: str = 'clip') -> None:
        self.pcm = None if pcm is None else np.asarray(pcm, np.int16)
        self.rate = int(rate)
        self.name = name
        if self.pcm is None:
            self.info.configure(text=info or 'not rendered yet')
        else:
            self.info.configure(text=info or '%.2f s' % (len(self.pcm) / float(self.rate)))
        self._state()

    def set_info(self, text: str) -> None:
        """Replace the note after the buttons (the clip stays), e.g. to say that it is out of date."""
        self.info.configure(text=text)

    def play(self) -> None:
        if self.pcm is not None:
            self.app.play(self.pcm, self.rate)

    def save(self) -> None:
        if self.pcm is None:
            return
        from .. import cli
        path = self.app.ask_save_file(title='Save %s' % self.what, defaultextension='.wav',
                                      filetypes=[('WAV audio', '*.wav')], initialfile=cli.slug(self.name) + '.wav')
        if path:
            cli.write_wav_file(path, self.pcm, self.rate)
            self.app.set_status('saved %s' % path)


class LevelMeter(ttk.Frame):
    """Input level bar (-60..0 dBFS) with a number."""

    def __init__(self, parent: tk.Misc):
        super().__init__(parent)
        self.bar = ttk.Progressbar(self, orient='horizontal', mode='determinate', maximum=60.0, length=260,
                                   style='Meter.Horizontal.TProgressbar')
        self.bar.grid(row=0, column=0, sticky='ew')
        tip(self.bar, 'Input level. Speak at a normal distance: the bar should reach about two thirds '
                      '(-12 to -6 dBFS) on loud syllables without hitting the end.')
        self.label = ttk.Label(self, text='-- dBFS', width=10, style='Small.TLabel')
        self.label.grid(row=0, column=1, padx=(6, 0))
        self.columnconfigure(0, weight=1)

    def set_level(self, db: float) -> None:
        if not math.isfinite(db):
            self.bar.configure(value=0)
            self.label.configure(text='-- dBFS')
            return
        self.bar.configure(value=max(0.0, min(60.0, 60.0 + db)))
        self.label.configure(text='%.0f dBFS' % db)


class RecorderDialog(tk.Toplevel):
    """Record one take from the microphone. ``on_use(pcm, rate, transcript)`` gets the take."""

    def __init__(self, app: 'VoiceForgeApp', title: str, prompt: str,
                 on_use: Callable[[np.ndarray, int, str], None], transcript: Optional[str] = None,
                 max_seconds: float = 30.0):
        super().__init__(app.root)
        self.app = app
        self.on_use = on_use
        self.title(title)
        self.transient(app.root)
        self.resizable(False, False)
        app.theme.recolor(self)
        self.rec: Optional[audio.Recorder] = None
        self.take: Optional[np.ndarray] = None
        self.max_seconds = max_seconds
        body = ttk.Frame(self, padding=16)
        body.pack(fill='both', expand=True)
        ttk.Label(body, text=prompt, wraplength=440, justify='left').grid(row=0, column=0, columnspan=5, sticky='w')
        self.transcript = tk.StringVar(value=transcript or '')
        row = 1
        if transcript is not None:
            ttk.Label(body, text='Transcript (exactly what you say):').grid(row=1, column=0, columnspan=5, sticky='w',
                                                                         pady=(10, 2))
            entry(body, self.transcript, 'The words of this take, as spoken. Adaptation compares your recording with '
                                         'the base voice saying the same text, so it must match.',
                  width=60).grid(row=2, column=0, columnspan=5, sticky='ew')
            row = 3
        devs = audio.input_devices()
        dev = 'Recording device: %s (Windows default)' % devs[0] if devs else 'No recording device found.'
        ttk.Label(body, text=dev, style='Small.TLabel').grid(row=row, column=0, columnspan=5, sticky='w', pady=(10, 4))
        self.meter = LevelMeter(body)
        self.meter.grid(row=row + 1, column=0, columnspan=5, sticky='ew')
        self.time = ttk.Label(body, text='0.0 s', width=8)
        self.time.grid(row=row + 2, column=0, sticky='w', pady=(8, 0))
        self.rec_btn = button(body, '● Record', self.start, 'Start recording from the default microphone '
                              '(22050 Hz mono, at most %d s).' % max_seconds, style='Accent.TButton')
        self.rec_btn.grid(row=row + 2, column=1, padx=3, pady=(8, 0))
        self.stop_btn = button(body, '■ Stop', self.stop, 'Stop recording and keep the take.')
        self.stop_btn.grid(row=row + 2, column=2, padx=3, pady=(8, 0))
        self.play_btn = button(body, '▶ Play', self.play, 'Listen to the take before using it.')
        self.play_btn.grid(row=row + 2, column=3, padx=3, pady=(8, 0))
        self.msg = ttk.Label(body, text='Press Record and speak. Leave half a second of silence at both ends.',
                             style='Sub.TLabel', wraplength=440, justify='left')
        self.msg.grid(row=row + 3, column=0, columnspan=5, sticky='w', pady=(10, 0))
        bar = ttk.Frame(body)
        bar.grid(row=row + 4, column=0, columnspan=5, sticky='e', pady=(14, 0))
        self.use_btn = button(bar, 'Use this take', self.use, 'Accept the take and close this window.',
                              style='Accent.TButton')
        self.use_btn.pack(side='left', padx=3)
        button(bar, 'Cancel', self.cancel, 'Close without using a recording.').pack(side='left', padx=3)
        self._update_buttons()
        self.protocol('WM_DELETE_WINDOW', self.cancel)
        self.bind('<Escape>', lambda e: self.cancel())

    def _update_buttons(self) -> None:
        recording = self.rec is not None and self.rec.recording
        self.rec_btn.state(['disabled'] if recording else ['!disabled'])
        self.stop_btn.state(['!disabled'] if recording else ['disabled'])
        has = self.take is not None and len(self.take) > 0
        for b in (self.play_btn, self.use_btn):
            b.state(['!disabled'] if has and not recording else ['disabled'])

    def start(self) -> None:
        self.app.stop_audio()
        try:
            self.rec = audio.Recorder(max_seconds=self.max_seconds)
            self.rec.start()
        except audio.AudioError as e:
            self.rec = None
            self.msg.configure(text=str(e), style='Err.TLabel')
            self._update_buttons()
            return
        self.take = None
        self.msg.configure(text='Recording… press Stop when you are done.', style='Sub.TLabel')
        self._update_buttons()
        self.after(50, self._poll)

    def _poll(self) -> None:
        if self.rec is None:
            return
        self.meter.set_level(self.rec.level_db)
        self.time.configure(text='%.1f s' % self.rec.seconds)
        if self.rec.recording:
            self.after(50, self._poll)
        else:
            self.stop()

    def stop(self) -> None:
        if self.rec is None:
            return
        rec, self.rec = self.rec, None
        self.take = rec.stop()
        self.meter.set_level(float('-inf'))
        if rec.error:
            self.msg.configure(text=rec.error, style='Err.TLabel')
        elif len(self.take) < int(0.2 * rec.rate):
            self.msg.configure(text='The take is very short; record again.', style='Warn.TLabel')
        else:
            db = audio.level_dbfs(self.take)
            note = ('The take is very quiet (peak %.0f dBFS); move closer or raise the microphone level.' % db
                    if db < -30 else 'Peak level %.0f dBFS. Play it back, then use it or record again.' % db)
            self.msg.configure(text=note, style='Warn.TLabel' if db < -30 else 'Sub.TLabel')
        self.time.configure(text='%.1f s' % (len(self.take) / float(rec.rate)))
        self._update_buttons()

    def play(self) -> None:
        if self.take is not None and len(self.take):
            self.app.play(self.take, audio.RECORD_RATE)

    def use(self) -> None:
        if self.take is None or not len(self.take):
            return
        text = ' '.join(self.transcript.get().split())
        take = self.take
        self.destroy()
        self.on_use(take, audio.RECORD_RATE, text)

    def cancel(self) -> None:
        if self.rec is not None:
            try:
                self.rec.stop()
            except audio.AudioError:
                pass
            self.rec = None
        self.destroy()


# =============================================================================================
# voice chooser
# =============================================================================================
class VoiceChooser(ttk.Frame):
    """A combobox of the open voices plus the stock voices.

    ``follow_current=True``: it shows and sets the session's current voice (the voice the Units,
    Variants, Identity and Build pages work on). Otherwise it keeps its own selection (the base
    voice of the Designer and Adapt pages). ``extra``: a callable giving more ``(label, ref)`` choices to
    list after the Microsoft voices (the Speech editor's TruVoice and TTS3000 voices); the page handles
    those refs itself."""

    def __init__(self, parent: tk.Misc, app: 'VoiceForgeApp', label: str, tooltip: str, follow_current: bool = True,
                 on_change: Optional[Callable[[str], None]] = None, width: int = 34,
                 extra: Optional[Callable[[], Sequence[Tuple[str, str]]]] = None):
        super().__init__(parent)
        self.app = app
        self.follow = follow_current
        self.on_change = on_change
        self.extra = extra
        self.var = tk.StringVar()
        self._choices: List[Tuple[str, str]] = []
        self.ref: Optional[str] = None
        ttk.Label(self, text=label).grid(row=0, column=0, sticky='w', padx=(0, 6))
        self.box = combo(self, self.var, [], tooltip, width=width)
        self.box.grid(row=0, column=1, sticky='w')
        self.box.bind('<<ComboboxSelected>>', self._selected)
        app.session.subscribe(self._session_event)
        self.refresh()

    def _session_event(self, event: str) -> None:
        try:
            self.refresh()
        except tk.TclError:
            pass

    def refresh(self) -> None:
        s = self.app.session
        self._choices = s.choices(stock_refs=not self.follow)
        if self.extra is not None:
            self._choices = list(self._choices) + [tuple(c) for c in self.extra()]
        self.box.configure(values=[c[0] for c in self._choices])
        if self.follow:
            cur = s.current
            self.ref = cur.id if cur else None
        refs = [c[1] for c in self._choices]
        if self.ref not in refs:
            e = s.entries.get(self.ref or '')
            if e is not None and e.is_stock:                 # an unmodified stock copy = the stock voice
                self.ref = e.origin
            elif self.follow and self.ref and self.ref.startswith('stock:'):
                e = s.stock_entry(self.ref.split(':', 1)[1])
                self.ref = e.id if e else None
            else:
                self.ref = None
        if self.ref is None and not self.follow and self._choices:
            self.ref = self._choices[0][1]
        label = next((c[0] for c in self._choices if c[1] == self.ref), '')
        self.var.set(label)

    def _selected(self, _e=None) -> None:
        i = self.box.current()
        if i < 0:
            return
        ref = self._choices[i][1]
        try:
            if self.follow:
                e = self.app.session.resolve(ref, make_current=True)
                ref = e.id
        except Exception as ex:                        # e.g. the pack is missing
            self.app.show_exception(ex, 'opening the voice')
            self.refresh()
            return
        self.ref = ref
        self.refresh()
        if self.on_change:
            self.on_change(ref)

    def select(self, ref: str) -> None:
        """Select ``ref`` (an entry id or 'stock:sam') programmatically."""
        if self.follow:
            e = self.app.session.resolve(ref, make_current=True)
            ref = e.id
        self.ref = ref
        self.refresh()

    def entry(self):
        """The selected :class:`~voiceforge.gui.session.VoiceEntry` (follow mode), else None."""
        if self.ref and not self.ref.startswith('stock:'):
            return self.app.session.entries.get(self.ref)
        return None


# =============================================================================================
# error dialog
# =============================================================================================
class ErrorDialog(tk.Toplevel):
    """The one-line message, plus a details expander with the traceback and a copy button."""

    def __init__(self, app: 'VoiceForgeApp', message: str, details: str = '', title: str = 'VoiceForge',
                 problems: Sequence[str] = ()):
        super().__init__(app.root)
        self.app = app
        self.title(title)
        self.transient(app.root)
        app.theme.recolor(self)
        self.details = details
        body = ttk.Frame(self, padding=16)
        body.pack(fill='both', expand=True)
        ttk.Label(body, text='⚠', font=('Segoe UI Symbol', 26), style='Err.TLabel').grid(row=0, column=0,
                                                                                            rowspan=2, sticky='n',
                                                                                            padx=(0, 12))
        ttk.Label(body, text=message, wraplength=520, justify='left', font='VFBold').grid(row=0, column=1, sticky='w')
        extra = '\n'.join('• ' + p for p in list(problems)[:8])
        if len(problems) > 8:
            extra += '\n… %d more' % (len(problems) - 8)
        if extra:
            ttk.Label(body, text=extra, wraplength=520, justify='left').grid(row=1, column=1, sticky='w', pady=(6, 0))
        self.panel = TextPanel(body, app, height=12, mono=True, wrap='none', width=90)
        self.panel.set(details or 'No further details.')
        bar = ttk.Frame(body)
        bar.grid(row=3, column=0, columnspan=2, sticky='ew', pady=(14, 0))
        self.toggle_btn = button(bar, 'Show details', self.toggle, 'Show or hide the technical details '
                                 '(the Python traceback) of this error.')
        if details:                                    # user errors have no traceback to show
            self.toggle_btn.pack(side='left', padx=(0, 6))
        button(bar, 'Copy details', self.copy, 'Copy the message and the details to the clipboard, '
                                               'for a bug report.').pack(side='left', padx=(0, 6))
        button(bar, 'Troubleshooting…', self.help, 'Open the Troubleshooting chapter of the manual.').pack(
            side='left')
        ok = button(bar, 'OK', self.destroy, 'Close this message.', style='Accent.TButton')
        ok.pack(side='right')
        self.message = message
        self._shown = False
        body.columnconfigure(1, weight=1)
        self.bind('<Escape>', lambda e: self.destroy())
        self.bind('<Return>', lambda e: self.destroy())
        ok.focus_set()

    def toggle(self) -> None:
        if self._shown:
            self.panel.grid_forget()
            self.toggle_btn.configure(text='Show details')
        else:
            self.panel.grid(row=2, column=0, columnspan=2, sticky='nsew', pady=(10, 0))
            self.toggle_btn.configure(text='Hide details')
        self._shown = not self._shown

    def copy(self) -> None:
        copy_text(self, '%s\n\n%s' % (self.message, self.details))

    def help(self) -> None:
        self.destroy()
        self.app.open_manual('troubleshooting')
