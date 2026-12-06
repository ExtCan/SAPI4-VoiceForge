"""Base class of every page of the desktop program.

A page is a ``ttk.Frame`` with a header (title, one-line subtitle and a "?" button that opens its
manual section) and a body that :meth:`Page.build` fills. Class attributes describe it::

    class MyPage(Page):
        key = 'mypage'                 # unique id, used by App.show_page('mypage')
        title = 'My page'              # header and navigation text
        subtitle = 'What it is for.'   # one line under the title
        help_topic = 'designing'       # manual topic id (file 03-designing.md -> 'designing')
        help_anchor = None             # optional heading anchor inside the topic
        nav_tip = 'Tooltip of the navigation entry.'

        def build(self, body): ...     # create the widgets (every interactive one with a tooltip)
        def on_show(self): ...         # the page became visible
        def on_session(self, event): ...   # 'voices' / 'current' (see gui.session)
        def on_theme(self): ...        # redraw canvases after a light/dark switch

Use the factories of :mod:`voiceforge.gui.widgets` (``button``, ``entry``, ``combo``...) so each
control gets its tooltip, and ``self.app.run_job`` for anything slower than a blink.

The body sits in :attr:`Page.viewport`, a :class:`~voiceforge.gui.widgets.ScrollFrame` that fills the
window and scrolls when the window is smaller than the page needs. Keep pages narrow enough for the
minimum window (``app.MIN_SIZE``): rows of buttons go into a :class:`~voiceforge.gui.widgets.FlowRow`,
long help texts into :func:`~voiceforge.gui.widgets.wrap_label`, and text boxes get a small ``width``
and stretch (tests/test_gui_layout.py checks every page at the minimum size and at 150 %).

Optional hooks the window uses when a page has them: ``open_shortcut()`` / ``save_shortcut()``
(Ctrl+O / Ctrl+S on that page), ``unsaved_names()`` (work kept outside the voice session) and
``on_engines(info)`` (the engine check finished).
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import TYPE_CHECKING, Optional

from ..tooltip import tip
from ..widgets import ScrollFrame, wrap_label

if TYPE_CHECKING:                                   # pragma: no cover
    from ..app import VoiceForgeApp

__all__ = ['Page']


class Page(ttk.Frame):
    key = 'page'
    title = 'Page'
    subtitle = ''
    help_topic = 'getting-started'
    help_anchor: Optional[str] = None
    nav_tip = ''
    nav_icon = ''

    def __init__(self, parent: tk.Misc, app: 'VoiceForgeApp'):
        super().__init__(parent, padding=(18, 12, 18, 8))
        self.app = app
        head = ttk.Frame(self)
        head.grid(row=0, column=0, sticky='ew')
        head.columnconfigure(0, weight=1)
        ttk.Label(head, text=self.title, style='Heading.TLabel').grid(row=0, column=0, sticky='w')
        self.subtitle_label = wrap_label(ttk.Label(head, text=self.subtitle, style='Sub.TLabel'))
        self.subtitle_label.grid(row=1, column=0, sticky='ew', pady=(0, 8))
        self.help_button = ttk.Button(head, text='?', width=3, command=self.help, style='Help.TButton')
        self.help_button.grid(row=0, column=1, rowspan=2, sticky='ne')
        tip(self.help_button, 'Open the manual at the section about the %s page (F1).' % self.title)
        ttk.Separator(self, orient='horizontal').grid(row=1, column=0, sticky='ew', pady=(0, 10))
        # the body fills the window (up to a readable width on very wide screens); on a small window it keeps
        # the size it needs and scrolls instead
        self.viewport = ScrollFrame(self, fit=True, max_width=self.MAX_BODY_INCHES)
        self.viewport.grid(row=2, column=0, sticky='nsew')
        self.body = self.viewport.inner
        self._action_bar: Optional[ttk.Frame] = None
        self.rowconfigure(2, weight=1)
        self.columnconfigure(0, weight=1)
        self.build(self.body)

    #: the body grows with the window up to this width (inches; 16 = 1536 px at 100 %), so rows of controls
    #: do not stretch across a 3440 px screen
    MAX_BODY_INCHES = 16.0

    def action_bar(self) -> ttk.Frame:
        """A bar under the scrolling body that always stays in view: for the page's main actions (Sing, Cancel,
        progress) when the page is taller than a small window. Created on first use."""
        if self._action_bar is None:
            self._action_sep = ttk.Separator(self, orient='horizontal')
            self._action_sep.grid(row=3, column=0, sticky='ew', pady=(6, 0))
            self._action_bar = ttk.Frame(self, padding=(0, 6, 0, 0))
            self._action_bar.grid(row=4, column=0, sticky='ew')
            self._action_bar.columnconfigure(0, weight=1)
        return self._action_bar

    def show_action_bar(self, show: bool = True) -> None:
        """Show or hide the action bar (for a notebook tab whose own buttons replace it)."""
        if self._action_bar is None:
            return
        for w in (self._action_sep, self._action_bar):
            if show:
                w.grid()
            else:
                w.grid_remove()

    # ------------------------------------------------------------------ hooks
    def build(self, body: ttk.Frame) -> None:
        """Create the page's widgets inside ``body``."""

    def on_show(self) -> None:
        """Called each time the page becomes visible."""

    def on_session(self, event: str) -> None:
        """Called when voices were opened/closed/changed ('voices') or another one was selected ('current')."""

    def on_theme(self) -> None:
        """Called after the light/dark theme changed."""

    # ------------------------------------------------------------------ helpers
    def help(self) -> None:
        self.app.open_manual(self.help_topic, self.help_anchor)

    @property
    def colors(self):
        return self.app.theme.colors
