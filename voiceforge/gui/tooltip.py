"""Hover tooltips for Tk and ttk widgets.

Every interactive control in the desktop program gets one (the test suite walks the widget tree and
fails when one is missing). A tooltip appears after :data:`DELAY_MS` of hovering, is wrapped at
about :data:`WRAP_CHARS` characters and disappears when the pointer leaves, a button is pressed or a
key is typed.

    >>> tip(button, 'Render the sentence with both voices. Takes 1-5 s.')
    >>> has_tooltip(button)
    True

The text may also be a callable returning the text, for controls whose meaning changes.
"""
from __future__ import annotations

import textwrap
import tkinter as tk
from typing import Callable, Dict, Optional, Union

__all__ = ['ToolTip', 'tip', 'tip_tabs', 'get_tooltip', 'has_tooltip', 'set_colors', 'DELAY_MS', 'WRAP_CHARS']

DELAY_MS = 500
WRAP_CHARS = 60
_ATTR = '_vf_tooltip'

TipText = Union[str, Callable[[], str]]

#: widget classes that take keyboard focus anyway. Other widgets (labels, canvases, frames) do not
#: get a key binding from their tooltip: Tk's Tab traversal treats any widget with a key binding as
#: focusable, which would add invisible Tab stops.
_KEY_CLASSES = frozenset({'TButton', 'Button', 'TEntry', 'Entry', 'TCombobox', 'TSpinbox', 'Spinbox', 'TScale',
                          'Scale', 'TCheckbutton', 'Checkbutton', 'TRadiobutton', 'Radiobutton', 'Treeview',
                          'Listbox', 'Text', 'TNotebook', 'TMenubutton', 'Menubutton'})

#: colours used for new tooltip windows (the theme manager updates them)
_COLORS: Dict[str, str] = {'bg': '#fffbe6', 'fg': '#222222', 'border': '#b8b08a'}
_FONT = ('Segoe UI', 9)


def set_colors(bg: str, fg: str, border: str, font: Optional[tuple] = None) -> None:
    """Colours (and optionally the font) of tooltips shown from now on."""
    global _FONT
    _COLORS.update(bg=bg, fg=fg, border=border)
    if font:
        _FONT = font


def wrap(text: str, width: int = WRAP_CHARS) -> str:
    """``text`` wrapped at ``width`` characters, keeping explicit line breaks and blank lines."""
    out = []
    for para in str(text).split('\n'):
        out.append(textwrap.fill(para, width) if para.strip() else '')
    return '\n'.join(out).strip('\n')


class ToolTip:
    """A delayed hover tooltip attached to ``widget``.

    ``text`` is a string or a callable returning one (evaluated each time the tip opens). The
    tooltip is stored on the widget (:func:`get_tooltip` reads it back); attaching a second
    tooltip replaces the text of the first."""

    def __init__(self, widget: tk.Misc, text: TipText, delay: int = DELAY_MS, wrap_chars: int = WRAP_CHARS):
        self.widget = widget
        self.text = text
        self.delay = int(delay)
        self.wrap_chars = int(wrap_chars)
        self._after: Optional[str] = None
        self._win: Optional[tk.Toplevel] = None
        self._xy = (0, 0)
        #: per-tab texts of a notebook (:func:`tip_tabs`), keyed by the tab frame's path name
        self.tab_texts: Dict[str, str] = {}
        events = [('<Enter>', self._enter), ('<Leave>', self._leave), ('<ButtonPress>', self._leave),
                  ('<Motion>', self._motion), ('<Destroy>', self._destroyed)]
        try:
            focusable = widget.winfo_class() in _KEY_CLASSES
        except tk.TclError:
            focusable = False
        if focusable:                                   # typing hides the tip of the control being typed into
            events.append(('<KeyPress>', self._leave))
        for seq, fn in events:
            widget.bind(seq, fn, add='+')

    # ------------------------------------------------------------------ text
    def current_text(self) -> str:
        """The text the tooltip shows now ('' when the callable fails)."""
        t = self.text
        if callable(t):
            try:
                t = t()
            except Exception:                   # a tooltip must never break the program
                return ''
        return str(t or '')

    # ------------------------------------------------------------------ events
    def _motion(self, event) -> None:
        self._xy = (event.x_root, event.y_root)

    def _enter(self, event) -> None:
        self._xy = (event.x_root, event.y_root)
        self._cancel()
        try:
            self._after = self.widget.after(self.delay, self.show)
        except tk.TclError:
            self._after = None

    def _leave(self, event=None) -> None:
        self._cancel()
        self.hide()

    def _destroyed(self, event=None) -> None:
        if event is None or event.widget is self.widget:
            self._cancel()
            self.hide()

    def _cancel(self) -> None:
        if self._after is not None:
            try:
                self.widget.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None

    # ------------------------------------------------------------------ window
    def show(self) -> None:
        """Open the tooltip now, next to the pointer (kept on screen)."""
        self._after = None
        text = self.current_text()
        if not text:
            return
        self.hide()
        try:
            if not self.widget.winfo_viewable():
                return
            win = tk.Toplevel(self.widget)
        except tk.TclError:
            return
        win.wm_overrideredirect(True)
        try:
            win.wm_attributes('-topmost', True)
        except tk.TclError:
            pass
        frame = tk.Frame(win, background=_COLORS['border'], borderwidth=0)
        frame.pack()
        lab = tk.Label(frame, text=wrap(text, self.wrap_chars), justify='left', background=_COLORS['bg'],
                       foreground=_COLORS['fg'], font=_FONT, padx=8, pady=5)
        lab.pack(padx=1, pady=1)
        win.update_idletasks()
        x, y = self._xy
        if not x and not y:
            x = self.widget.winfo_rootx() + 10
            y = self.widget.winfo_rooty() + self.widget.winfo_height()
        w, h = win.winfo_reqwidth(), win.winfo_reqheight()
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        x = max(0, min(x + 14, sw - w - 4))
        y = y + 20
        if y + h > sh - 4:
            y = max(0, self._xy[1] - h - 12)
        win.wm_geometry('+%d+%d' % (x, y))
        self._win = win

    def hide(self) -> None:
        if self._win is not None:
            try:
                self._win.destroy()
            except tk.TclError:
                pass
            self._win = None


def tip(widget: tk.Misc, text: TipText, delay: int = DELAY_MS) -> tk.Misc:
    """Attach (or replace) the tooltip of ``widget``; returns the widget for chaining."""
    old = getattr(widget, _ATTR, None)
    if isinstance(old, ToolTip):
        old.text = text
        return widget
    setattr(widget, _ATTR, ToolTip(widget, text, delay))
    return widget


def tip_tabs(notebook: tk.Misc, texts: Dict[tk.Misc, str], general: str = '') -> tk.Misc:
    """Tooltips for the tabs of a ``ttk.Notebook``: ``texts`` maps each tab's frame to its text. The
    tip shown is the one of the tab under the pointer (``general`` elsewhere on the tab row), and it
    follows the pointer from one tab to the next."""
    by_name = {str(k): v for k, v in texts.items()}

    def tab_at(x: int, y: int) -> str:
        try:
            if not notebook.identify(x, y):                # not on a tab
                return ''
            return str(notebook.tabs()[int(notebook.index('@%d,%d' % (x, y)))])
        except (tk.TclError, ValueError, IndexError):
            return ''

    def text() -> str:
        try:
            x = notebook.winfo_pointerx() - notebook.winfo_rootx()
            y = notebook.winfo_pointery() - notebook.winfo_rooty()
        except tk.TclError:
            return ''
        name = tab_at(x, y)
        if not name:
            return ''
        return by_name.get(name, general)

    tip(notebook, text)
    t = getattr(notebook, _ATTR)
    t.tab_texts = by_name                                       # for tests and get_tooltip(tab=...)
    last = {'tab': ''}

    def moved(e) -> None:                                       # a new tab under the pointer: start again
        name = tab_at(e.x, e.y)
        if name != last['tab']:
            last['tab'] = name
            t._leave()
            if name:
                t._enter(e)
    notebook.bind('<Motion>', moved, add='+')
    return notebook


def get_tooltip(widget: tk.Misc) -> Optional[str]:
    """The current tooltip text of ``widget`` or None."""
    t = getattr(widget, _ATTR, None)
    if not isinstance(t, ToolTip):
        return None
    text = t.current_text()
    if not text and t.tab_texts:                       # a notebook with the pointer elsewhere: every tab's tip
        text = '\n'.join(t.tab_texts.values())
    return text


def has_tooltip(widget: tk.Misc) -> bool:
    """True when ``widget`` has a non-empty tooltip."""
    return bool(get_tooltip(widget))
