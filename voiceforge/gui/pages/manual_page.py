"""Manual: the task-oriented help, with a table of contents, search and links between pages."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import List, Optional, Tuple

from .. import manual
from ..tooltip import tip
from ..widgets import button, entry
from .base import Page

__all__ = ['ManualPage']


class ManualPage(Page):
    key = 'manual'
    title = 'Manual'
    subtitle = 'How to do things in VoiceForge, step by step.'
    help_topic = 'getting-started'
    help_anchor = 'using-the-manual'
    nav_tip = ('The manual: how to design, record, adapt, build and install voices (F1 opens the section for the '
               'page you are on).')

    def build(self, body: ttk.Frame) -> None:
        self.topics: List[manual.Topic] = manual.load_topics()
        self.by_id = {t.id: t for t in self.topics}
        self.history: List[Tuple[str, Optional[str]]] = []
        self.current: Optional[str] = None
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        left = ttk.Frame(body)
        left.grid(row=0, column=0, sticky='nsw', padx=(0, 14))
        left.rowconfigure(2, weight=1)
        sf = ttk.Frame(left)
        sf.grid(row=0, column=0, sticky='ew')
        self.query = tk.StringVar()
        q = entry(sf, self.query, 'Search the whole manual for one or more words (not case sensitive; record also finds '
                                  'recording). Topics with all the words come first. Enter searches; press Enter again '
                                  'to jump to the next hit.', width=22)
        q.pack(side='left')
        q.bind('<Return>', lambda e: self.search(again=True))
        button(sf, 'Search', self.search, 'List the topics that mention the words and highlight them.').pack(
            side='left', padx=4)
        bar = ttk.Frame(left)
        bar.grid(row=1, column=0, sticky='ew', pady=(6, 6))
        button(bar, '← Back', self.back, 'Go back to the previous topic.').pack(side='left')
        button(bar, 'Next hit', self.next_hit, 'Jump to the next highlighted search hit in this topic.').pack(
            side='left', padx=4)
        button(bar, 'Contents', self.show_toc, 'Show the table of contents again (clears the search).').pack(side='left')
        self.toc = ttk.Treeview(left, show='tree', selectmode='browse', height=12)
        self.toc.column('#0', width=240)
        self.toc.grid(row=2, column=0, sticky='nsew')
        tip(self.toc, 'Topics of the manual and their sections. Click one to read it.')
        self.toc.bind('<<TreeviewSelect>>', lambda e: self._toc_selected())
        self.hits = ttk.Label(left, text='', style='Small.TLabel', wraplength=240, justify='left')
        self.hits.grid(row=3, column=0, sticky='w', pady=(4, 0))
        self.view = manual.MarkdownView(body, self.app, self.follow_link)
        self.view.grid(row=0, column=1, sticky='nsew')
        self._filling = False
        self.show_toc()
        if self.topics:
            self.open_topic(self.topics[0].id, record=False)

    # ------------------------------------------------------------------ navigation
    def show_toc(self) -> None:
        # 'Contents' promises to clear the search: drop the query and the highlights of the open topic
        if self.query.get().strip():
            self.query.set('')
            self.view.highlight('')
        self._filling = True
        self.toc.delete(*self.toc.get_children())
        for t in self.topics:
            self.toc.insert('', 'end', iid=t.id, text=t.title, open=False)
            for level, title, anchor in t.headings:
                if level == 2:
                    self.toc.insert(t.id, 'end', iid='%s#%s' % (t.id, anchor), text=title)
        self.hits.configure(text='%d topics' % len(self.topics))
        self._filling = False
        if self.current and self.toc.exists(self.current):
            self.toc.item(self.current, open=True)

    def _toc_selected(self) -> None:
        if self._filling:
            return
        sel = self.toc.selection()
        if not sel:
            return
        iid = sel[0]
        if iid.startswith('hit:'):
            iid = iid[4:]
        topic, _, anchor = iid.partition('#')
        if topic in self.by_id:
            self.open_topic(topic, anchor or None, select=False)
            if self.query.get().strip():
                self.view.highlight(self.query.get())

    def open_topic(self, topic: str, anchor: Optional[str] = None, record: bool = True, select: bool = True) -> None:
        """Show ``topic`` (a topic id) scrolled to ``anchor``. Unknown topics show the first topic."""
        t = self.by_id.get(topic)
        if t is None:
            self.app.set_status('the manual has no topic "%s" yet' % topic)
            t = self.topics[0] if self.topics else None
            anchor = None
            if t is None:
                return
        if record and self.current:
            self.history.append((self.current, None))
            del self.history[:-50]
        if t.id != self.current or anchor is None:
            self.view.show(t, anchor)
        else:
            self.view.goto(anchor)
        self.current = t.id
        if select and self.toc.exists(t.id):
            self._filling = True
            iid = '%s#%s' % (t.id, anchor) if anchor and self.toc.exists('%s#%s' % (t.id, anchor)) else t.id
            self.toc.item(t.id, open=True)
            self.toc.selection_set(iid)
            self.toc.see(iid)
            self._filling = False

    def back(self) -> None:
        if self.history:
            topic, anchor = self.history.pop()
            self.open_topic(topic, anchor, record=False)

    def follow_link(self, target: str) -> None:
        if target.startswith('page:'):
            self.app.show_page(target.split(':', 1)[1])
            return
        topic, _, anchor = target.partition('#')
        self.open_topic(topic or (self.current or ''), anchor or None)

    # ------------------------------------------------------------------ search
    def search(self, again: bool = False) -> None:
        q = self.query.get().strip()
        if not q:
            self.show_toc()
            self.view.highlight('')
            return
        if again and getattr(self, '_last_query', None) == q:
            self.next_hit()
            return
        self._last_query = q
        res, every = manual.search_words(self.topics, q)
        self._filling = True
        self.toc.delete(*self.toc.get_children())
        for t, n, snippet in res:
            self.toc.insert('', 'end', iid='hit:%s' % t.id, text='%s  (%d)' % (t.title, n))
        self._filling = False
        words = manual.query_words(q)
        if not res:
            hint = 'Nothing found for "%s". Try fewer or other words.' % q
        elif len(words) > 1 and not every:
            hint = 'No topic has all of the words; %d topic(s) have some of them, best first.' % len(res)
        elif len(words) > 1:
            hint = '%d topic(s) mention all of: %s (best first).' % (len(res), ', '.join(words))
        else:
            hint = '%d topic(s) mention "%s".' % (len(res), words[0] if words else q)
        self.hits.configure(text=hint)
        if res:
            self.open_topic(res[0][0].id, select=False)
            self._filling = True
            self.toc.selection_set('hit:%s' % res[0][0].id)
            self._filling = False
            self.view.highlight(q)

    def next_hit(self) -> None:
        if self.view.next_match() is None and self.query.get().strip():
            self.view.highlight(self.query.get())
