"""The in-app manual: Markdown topics in ``voiceforge/gui/manual/*.md`` rendered into a Tk Text.

Topics are ordered by file name; a numeric prefix sets the order and is not part of the topic id
(``03-designing.md`` -> id ``designing``). The first ``#`` heading is the title. Supported Markdown
(a deliberate subset):

* ``#``, ``##``, ``###`` headings (each ``##``/``###`` is an anchor: ``designing#the-sliders``);
* paragraphs, ``**bold**``, ``*italic*``, ```code```, fenced code blocks;
* ``-`` bullet lists (two-space indent nests), ``1.`` numbered steps;
* ``> `` tip boxes, ``|`` tables, ``---`` rules;
* links ``[text](target)``: ``topic``, ``topic#anchor``, ``#anchor`` (same topic), ``page:designer``
  (opens a page of the program) and ``http(s)://`` (the web browser).

:class:`MarkdownView` is the widget; :func:`load_topics` / :func:`search` work without Tk.
"""
from __future__ import annotations

import glob
import os
import re
import tkinter as tk
import webbrowser
from dataclasses import dataclass, field
from tkinter import font as tkfont
from tkinter import ttk
from typing import TYPE_CHECKING, Callable, Dict, List, Optional, Tuple

from .theme import FONT_FAMILY
from .tooltip import tip

if TYPE_CHECKING:                                   # pragma: no cover
    from .app import VoiceForgeApp

__all__ = ['Topic', 'Block', 'manual_dir', 'load_topics', 'parse_blocks', 'parse_inline', 'slugify', 'search',
           'search_words', 'query_words', 'word_stem', 'MarkdownView', 'topic_id_for_file']

MANUAL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'manual')


def manual_dir() -> str:
    return MANUAL_DIR


def slugify(text: str) -> str:
    """Anchor id of a heading: lower case, letters/digits joined by '-'."""
    s = re.sub(r'[`*_]', '', text.lower())
    s = re.sub(r'[^a-z0-9]+', '-', s).strip('-')
    return s or 'section'


def topic_id_for_file(path: str) -> str:
    stem = os.path.splitext(os.path.basename(path))[0]
    return re.sub(r'^\d+[-_ ]*', '', stem).lower()


# =============================================================================================
# parsing
# =============================================================================================
@dataclass
class Block:
    """One block of a topic: ``kind`` h1 | h2 | h3 | p | ul | ol | code | quote | table | hr."""
    kind: str
    text: str = ''
    items: List[Tuple[int, str]] = field(default_factory=list)     # (indent level, text) for lists
    rows: List[List[str]] = field(default_factory=list)            # tables


_LIST_RX = re.compile(r'^(\s*)[-*+]\s+(.*)$')
_NUM_RX = re.compile(r'^(\s*)\d+[.)]\s+(.*)$')


def parse_blocks(md: str) -> List[Block]:
    """Split Markdown text into :class:`Block` s."""
    lines = md.replace('\r\n', '\n').split('\n')
    out: List[Block] = []
    i = 0
    para: List[str] = []

    def flush() -> None:
        if para:
            out.append(Block('p', ' '.join(s.strip() for s in para)))
            para.clear()
    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if s.startswith('```'):
            flush()
            j = i + 1
            code = []
            while j < len(lines) and not lines[j].strip().startswith('```'):
                code.append(lines[j])
                j += 1
            out.append(Block('code', '\n'.join(code)))
            i = j + 1
            continue
        if not s:
            flush()
            i += 1
            continue
        m = re.match(r'^(#{1,3})\s+(.*?)\s*#*$', s)
        if m:
            flush()
            out.append(Block('h%d' % len(m.group(1)), m.group(2)))
            i += 1
            continue
        if re.fullmatch(r'-{3,}|\*{3,}|_{3,}', s):
            flush()
            out.append(Block('hr'))
            i += 1
            continue
        if s.startswith('>'):
            flush()
            q = []
            while i < len(lines) and lines[i].strip().startswith('>'):
                q.append(lines[i].strip()[1:].strip())
                i += 1
            out.append(Block('quote', ' '.join(x for x in q if x)))
            continue
        if s.startswith('|'):
            flush()
            rows = []
            while i < len(lines) and lines[i].strip().startswith('|'):
                cells = [c.strip() for c in lines[i].strip().strip('|').split('|')]
                if not all(re.fullmatch(r':?-{2,}:?', c) for c in cells if c):
                    rows.append(cells)
                i += 1
            out.append(Block('table', rows=rows))
            continue
        lm, nm = _LIST_RX.match(line), _NUM_RX.match(line)
        if lm or nm:
            flush()
            kind = 'ul' if lm else 'ol'
            rx = _LIST_RX if lm else _NUM_RX
            items: List[Tuple[int, str]] = []
            while i < len(lines):
                ln = lines[i]
                mm = _LIST_RX.match(ln) or _NUM_RX.match(ln)
                if mm:
                    level = min(2, len(mm.group(1).replace('\t', '  ')) // 2)
                    if level == 0 and not rx.match(ln):         # a list of the other kind starts
                        break
                    items.append((level, mm.group(2).strip()))
                    i += 1
                elif ln.strip() and ln.startswith('  ') and items:   # continuation line
                    lvl, txt = items[-1]
                    items[-1] = (lvl, txt + ' ' + ln.strip())
                    i += 1
                else:
                    break
            out.append(Block(kind, items=items))
            continue
        para.append(line)
        i += 1
    flush()
    return out


_INLINE_RX = re.compile(r'(`[^`]+`)|(\*\*.+?\*\*)|(\*[^*\s][^*]*?\*)|(\[[^\]]+\]\([^)\s]+\))')


def parse_inline(text: str) -> List[Tuple[str, Tuple[str, ...], Optional[str]]]:
    """[(text, styles, link target)] runs: styles from 'code', 'bold', 'italic', 'link'."""
    runs: List[Tuple[str, Tuple[str, ...], Optional[str]]] = []
    pos = 0
    for m in _INLINE_RX.finditer(text):
        if m.start() > pos:
            runs.append((text[pos:m.start()], (), None))
        tok = m.group(0)
        if m.group(1):
            runs.append((tok[1:-1], ('code',), None))
        elif m.group(2):
            inner = tok[2:-2]
            for t, st, ln in parse_inline(inner):
                runs.append((t, ('bold',) + st, ln))
        elif m.group(3):
            runs.append((tok[1:-1], ('italic',), None))
        else:
            lm = re.match(r'\[([^\]]+)\]\(([^)\s]+)\)', tok)
            runs.append((lm.group(1), ('link',), lm.group(2)))
        pos = m.end()
    if pos < len(text):
        runs.append((text[pos:], (), None))
    return runs


def plain(text: str) -> str:
    """Inline Markdown reduced to its visible text."""
    return ''.join(t for t, _, _ in parse_inline(text))


# =============================================================================================
# topics
# =============================================================================================
@dataclass
class Topic:
    id: str
    title: str
    path: str
    text: str
    blocks: List[Block]
    headings: List[Tuple[int, str, str]]          # (level, title, anchor)

    def plain_text(self) -> str:
        parts = []
        for b in self.blocks:
            if b.kind in ('ul', 'ol'):
                parts.extend(plain(t) for _, t in b.items)
            elif b.kind == 'table':
                parts.extend(' '.join(plain(c) for c in r) for r in b.rows)
            else:
                parts.append(plain(b.text))
        return '\n'.join(parts)


def load_topic(path: str) -> Topic:
    with open(path, encoding='utf-8-sig') as f:
        text = f.read()
    blocks = parse_blocks(text)
    title = next((plain(b.text) for b in blocks if b.kind == 'h1'), topic_id_for_file(path).replace('-', ' ').title())
    heads = [(int(b.kind[1]), plain(b.text), slugify(plain(b.text))) for b in blocks if b.kind in ('h2', 'h3')]
    return Topic(topic_id_for_file(path), title, path, text, blocks, heads)


def load_topics(directory: Optional[str] = None) -> List[Topic]:
    """Every topic of the manual, in file-name order."""
    d = directory or MANUAL_DIR
    return [load_topic(p) for p in sorted(glob.glob(os.path.join(d, '*.md')))]


#: words a question is made of that say nothing about the topic ("how do I make a voice louder")
_STOP_WORDS = frozenset('a an and are as at be by can do does for from how i in into is it its me my of on or '
                        'so that the this to what when where which why with you your'.split())
_SUFFIXES = ('ings', 'ing', 'ers', 'er', 'ies', 'es', 'ed', 's')


def word_stem(word: str) -> str:
    """A crude English stem for searching: 'recording' -> 'record', 'louder' -> 'loud', 'voices' ->
    'voic' (a prefix: it matches every word that starts with it)."""
    w = word.lower()
    for suf in _SUFFIXES:
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            return w[:-len(suf)]
    if w.endswith('e') and len(w) >= 5:
        return w[:-1]                                      # 'voice' -> 'voic' also finds 'voiced'
    return w


def query_words(query: str) -> List[str]:
    """The search words of ``query``: lower case, without question words and duplicates (all of them
    when the query is nothing but such words)."""
    words = [w.lower() for w in re.findall(r"[\w][\w'+#.-]*", query) if w.strip(".'-")]
    words = [w.strip(".'-") for w in words]
    keep = [w for w in words if w not in _STOP_WORDS]
    return list(dict.fromkeys(keep or words))


def _word_rx(word: str) -> 're.Pattern':
    return re.compile(r'(?<![\w])' + re.escape(word_stem(word)), re.IGNORECASE)


def search_words(topics: List[Topic], query: str) -> Tuple[List[Tuple[Topic, int, str]], bool]:
    """(results, every_word) for a query of one or more words.

    Each word matches any word that starts with its stem ('record' finds 'recording'). Topics that
    contain every word come first; when no topic has them all, topics with some of them are listed
    and ``every_word`` is False. Ranking: number of different words found, then a bonus for words in
    the title and headings and for the words next to each other, then the number of hits.
    ``results`` is [(topic, number of hits, snippet around a hit)], best first."""
    words = query_words(query)
    if not words:
        return [], True
    rxs = [_word_rx(w) for w in words]
    # two query words next to each other in the text (one word between them allowed)
    pair_rxs = [re.compile(r'(?<![\w])%s\w*\W+(?:\w+\W+)?%s' % (re.escape(word_stem(a)), re.escape(word_stem(b))),
                           re.IGNORECASE) for a, b in zip(words, words[1:])]
    phrase = ' '.join(query.lower().split())
    scored = []
    for t in topics:
        body = t.plain_text()
        heads = ' '.join(h[1] for h in t.headings)
        # the h1 title is normally one of the blocks, so plain_text() already holds it: count it once
        title_extra = '' if t.title and t.title in body else t.title
        counts = [len(rx.findall(body)) + len(rx.findall(title_extra)) for rx in rxs]
        found = sum(1 for c in counts if c)
        if not found:
            continue
        score = found * 10000.0
        intro = body[:320]                                 # the opening lines say what the topic is about
        score += sum(300.0 for rx in rxs if rx.search(t.title)) + sum(100.0 for rx in rxs if rx.search(heads))
        score += sum(200.0 for rx in rxs if rx.search(intro))
        score += sum(60.0 * min(5, len(rx.findall(body))) for rx in pair_rxs)
        if len(words) > 1 and phrase in body.lower():
            score += 500.0
        score += sum(min(c, 30) for c in counts)
        first = min((m.start() for rx in rxs for m in [rx.search(body)] if m), default=-1)
        snippet = body[max(0, first - 40):first + 80].replace('\n', ' ').strip() if first >= 0 else t.title
        scored.append((score, found, t, sum(counts), snippet))
    every = [r for r in scored if r[1] == len(words)]
    rows = every or scored
    rows.sort(key=lambda r: -r[0])
    return [(t, n, snip) for _, _, t, n, snip in rows], bool(every)


def search(topics: List[Topic], query: str) -> List[Tuple[Topic, int, str]]:
    """[(topic, number of hits, snippet around a hit)] for a case-insensitive query of one or more
    words, best first (see :func:`search_words`)."""
    return search_words(topics, query)[0]


# =============================================================================================
# the copy in docs/manual
# =============================================================================================
_LINK_RX = re.compile(r'\[([^\]]+)\]\(([^)\s]+)\)')


def to_docs_markdown(text: str, files: Dict[str, str]) -> str:
    """A topic's Markdown with links that work in a file browser: topic ids become file names
    (``designing#x`` -> ``03-designing.md#x``) and program-page links become plain bold text."""
    def repl(m: 're.Match') -> str:
        label, target = m.group(1), m.group(2)
        if target.startswith(('http://', 'https://', '#')):
            return m.group(0)
        if target.startswith('page:'):
            return '**%s**' % label
        topic, sep, anchor = target.partition('#')
        if topic in files:
            return '[%s](%s%s%s)' % (label, files[topic], sep, anchor)
        return m.group(0)
    return _LINK_RX.sub(repl, text)


def docs_files(directory: Optional[str] = None) -> Dict[str, str]:
    """{file name: content} of the docs/manual copy (every topic plus a README.md index)."""
    topics = load_topics(directory)
    files = {t.id: os.path.basename(t.path) for t in topics}
    out = {os.path.basename(t.path): to_docs_markdown(t.text, files) for t in topics}
    lines = ['# VoiceForge manual', '',
             'These pages are the manual of the VoiceForge desktop program (the Manual page inside the program shows '
             'the same text, with links that open the program\'s pages). They are generated from '
             '`voiceforge/gui/manual/*.md`; edit those and run `python -m voiceforge.gui.manual docs/manual`.', '']
    for t in topics:
        lines.append('- [%s](%s)' % (t.title, os.path.basename(t.path)))
    out['README.md'] = '\n'.join(lines) + '\n'
    return out


def export_docs(dest: str, directory: Optional[str] = None) -> List[str]:
    """Write the docs/manual copy into ``dest``; returns the written paths."""
    os.makedirs(dest, exist_ok=True)
    written = []
    for name, text in docs_files(directory).items():
        p = os.path.join(dest, name)
        with open(p, 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)
        written.append(p)
    return written


# =============================================================================================
# rendering
# =============================================================================================
Run = Tuple[str, Tuple[str, ...], Optional[str]]


def wrap_runs(runs: List[Run], width: float, measure: Callable[[str, Tuple[str, ...]], float]) -> List[List[Run]]:
    """Break inline runs into lines no wider than ``width`` pixels, at spaces (a word wider than
    ``width`` gets a line of its own). ``measure(text, styles)`` is the pixel width of a run."""
    lines: List[List[Run]] = [[]]
    used = 0.0
    for text, styles, link in runs:
        for word in re.findall(r'\s*\S+|\s+', text):        # a word with the space before it, or a run's last space
            if not lines[-1]:
                word = word.lstrip()
            w = measure(word, styles)
            if lines[-1] and word.strip() and used + w > width:
                word = word.lstrip()
                w = measure(word, styles)
                lines.append([])
                used = 0.0
            if word:
                lines[-1].append((word, styles, link))
                used += w
    return lines


def mix(a: str, b: str, t: float) -> str:
    """The colour ``t`` of the way from ``a`` to ``b`` (both '#rrggbb')."""
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return '#%02x%02x%02x' % tuple(int(round(x + (y - x) * t)) for x, y in zip(ca, cb))


#: vertical space (pixels: above, below) around blocks. It is made of blank spacer lines, never of
#: spacing1/spacing3 on lines with text: Tk paints a tag's background over a line's spacing too, so a
#: search hit in a heading with 16 pixels of spacing above it showed as a tall, empty highlight block
#: under the previous section.
SPACE = {'h1': (4, 8), 'h2': (14, 4), 'h3': (10, 2), 'p': (0, 6), 'list': (0, 12), 'quote': (4, 6),
         'table': (4, 14)}
TEXT_SPACING = 2          # spacing1/spacing3 of every line with text (the Text's own)
ROW_SPACING = 3           # above and below a table row (the row's background fills it)


class MarkdownView(ttk.Frame):
    """A read-only Text that renders one :class:`Topic` at a time.

    ``on_link(target)`` is called for links that are not web addresses (topics, anchors, pages).

    Tables are laid out as a grid: the column widths are measured with the fonts the cells are shown
    in, tab stops put every cell under its header, and a long cell in the last column wraps onto lines
    indented under that column (``lmargin2``). The header row and the first column are bold; the
    header row and every second row have a background."""

    def __init__(self, parent: tk.Misc, app: 'VoiceForgeApp', on_link: Callable[[str], None]):
        super().__init__(parent)
        self.app = app
        self.on_link = on_link
        self.topic: Optional[Topic] = None
        self.text = tk.Text(self, wrap='word', relief='flat', borderwidth=0, highlightthickness=0, padx=26, pady=18,
                            cursor='arrow', font='VFBody', spacing1=TEXT_SPACING, spacing3=TEXT_SPACING, width=50,
                            height=16)
        sb = ttk.Scrollbar(self, orient='vertical', command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set, state='disabled')
        self.text.grid(row=0, column=0, sticky='nsew')
        sb.grid(row=0, column=1, sticky='ns')
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        tip(self.text, 'The manual. Blue underlined text is a link; select text and press Ctrl+C to copy it.')
        self._links: Dict[str, str] = {}
        self._tables: Dict[str, Tuple[int, int]] = {}         # tag: (natural width, side margin)
        self._spacers: Dict[int, str] = {}
        self._matches: List[str] = []
        self._match_i = -1
        # spacer lines and table rules: a 1-pixel font, whose line is 2 (Arial) or 3 pixels high
        tiny = 'Arial' if FONT_FAMILY == 'Segoe UI' else FONT_FAMILY
        self._tiny = tkfont.Font(root=self.text, family=tiny, size=-1)
        self._tiny_h = max(1, int(self._tiny.metrics('linespace')))
        self._font = self._fonts()
        app.theme.subscribe(self._colors)
        self._colors()
        self.text.bind('<Configure>', lambda e: self._fit_tables(), add='+')

    # ------------------------------------------------------------------ styling
    def _colors(self) -> None:
        c = self.app.theme.colors
        t = self.text
        self.app.theme.style_text(t)
        t.configure(background=c['surface'])
        sp = TEXT_SPACING
        t.tag_configure('h1', font='VFHeading', foreground=c['heading'], spacing1=sp, spacing3=sp)
        t.tag_configure('h2', font='VFH2', foreground=c['heading'], spacing1=sp, spacing3=sp)
        t.tag_configure('h3', font='VFH3', foreground=c['heading'], spacing1=sp, spacing3=sp)
        t.tag_configure('p', spacing1=sp, spacing3=sp, lmargin1=0, lmargin2=0)
        t.tag_configure('bold', font='VFBold')
        t.tag_configure('italic', font='VFItalic')
        t.tag_configure('code', font='VFMono', background=c['code_bg'])
        t.tag_configure('codeblock', font='VFMono', background=c['code_bg'], lmargin1=14, lmargin2=14, rmargin=14,
                        spacing1=0, spacing3=0)
        t.tag_configure('li0', lmargin1=10, lmargin2=28, spacing3=3)
        t.tag_configure('li1', lmargin1=30, lmargin2=48, spacing3=3)
        t.tag_configure('li2', lmargin1=50, lmargin2=68, spacing3=3)
        t.tag_configure('quote', background=c['quote_bg'], lmargin1=14, lmargin2=14, rmargin=14, spacing1=sp,
                        spacing3=sp)
        # tables: a row's colour also fills its left margin, so each row is one band across the page
        head_bg = mix(c['surface'], c['border'], 0.42)
        stripe = mix(c['surface'], c['border'], 0.2)
        for tag, bg in (('thead', head_bg), ('trow0', c['surface']), ('trow1', stripe), ('trule', c['border'])):
            t.tag_configure(tag, background=bg)
            try:
                t.tag_configure(tag, lmargincolor=bg)             # Tk 8.6.6 and later
            except tk.TclError:
                pass
        t.tag_configure('thead', foreground=c['heading'])
        for tag in self._tables:                          # the page colour right of a table
            self._margin_color(tag, c['surface'])
        t.tag_configure('hr', foreground=c['border'])
        t.tag_configure('gap', font=('Segoe UI', 4))
        t.tag_configure('link', foreground=c['link'], underline=True)
        t.tag_configure('match', background=c['warn'], foreground=c['bg'])
        t.tag_configure('match_current', background=c['accent'], foreground=c['accent_fg'])
        t.tag_raise('match')
        t.tag_raise('match_current')

    def _margin_color(self, tag: str, color: str) -> None:
        try:
            self.text.tag_configure(tag, rmargincolor=color)      # Tk 8.6.6 and later
        except tk.TclError:
            pass

    def _fonts(self) -> Dict[str, tkfont.Font]:
        out = {}
        for key, name in (('body', 'VFBody'), ('bold', 'VFBold'), ('mono', 'VFMono'), ('italic', 'VFItalic')):
            try:
                out[key] = tkfont.Font(root=self.text, name=name, exists=True)
            except tk.TclError:                            # no theme fonts (a bare Tk): the default font
                out[key] = tkfont.Font(root=self.text, name='TkDefaultFont', exists=True)
        return out

    # ------------------------------------------------------------------ content
    def show(self, topic: Topic, anchor: Optional[str] = None) -> None:
        self.topic = topic
        t = self.text
        t.configure(state='normal')
        t.delete('1.0', 'end')
        for tag in list(self._links) + list(self._tables):
            t.tag_delete(tag)
        self._links.clear()
        self._tables.clear()
        self._matches = []
        self._font = self._fonts()
        for b in topic.blocks:
            self._block(b)
        t.configure(state='disabled')
        self._fit_tables()
        self.goto(anchor)

    def goto(self, anchor: Optional[str]) -> None:
        if anchor:
            try:
                self.text.see('end')
                self.text.see('a:%s' % anchor)
                self.text.yview('a:%s' % anchor)
                return
            except tk.TclError:
                pass
        self.text.yview_moveto(0.0)

    def _space(self, px: int, tags: Tuple[str, ...] = ()) -> None:
        """A blank line ``px`` pixels high (at least the tiny font's line height)."""
        if px <= 0:
            return
        tag = self._spacers.get(px)
        if tag is None:
            tag = self._spacers[px] = 'space-%d' % px
            self.text.tag_configure(tag, font=self._tiny, spacing1=max(0, px - self._tiny_h), spacing2=0,
                                    spacing3=0)
            self.text.tag_raise(tag)                      # its spacing wins over a block tag's (quote)
        self.text.insert('end', '\n', tags + (tag,))

    def _runs(self, runs: List[Run], base: Tuple[str, ...]) -> None:
        for run, styles, link in runs:
            tags = base + styles
            if link:
                tag = 'link-%d' % len(self._links)
                self._links[tag] = link
                self.text.tag_bind(tag, '<Button-1>', lambda e, target=link: self._click(target))
                self.text.tag_bind(tag, '<Enter>', lambda e: self.text.configure(cursor='hand2'))
                self.text.tag_bind(tag, '<Leave>', lambda e: self.text.configure(cursor='arrow'))
                tags = tags + (tag,)
            self.text.insert('end', run, tags)

    def _inline(self, text: str, base: Tuple[str, ...]) -> None:
        self._runs(parse_inline(text), base)

    def _block(self, b: Block) -> None:
        t = self.text
        if b.kind in ('h1', 'h2', 'h3'):
            if b.kind != 'h1':                            # the anchor is above the space: a jump shows it
                t.mark_set('a:%s' % slugify(plain(b.text)), 'end-1c')
                t.mark_gravity('a:%s' % slugify(plain(b.text)), 'left')
            above, below = SPACE[b.kind]
            self._space(above)
            self._inline(b.text, (b.kind,))
            t.insert('end', '\n', (b.kind,))
            self._space(below)
        elif b.kind == 'p':
            self._inline(b.text, ('p',))
            t.insert('end', '\n', ('p',))
            self._space(SPACE['p'][1])
        elif b.kind in ('ul', 'ol'):
            n = [0, 0, 0]
            for level, text in b.items:
                n[level] += 1
                for k in range(level + 1, 3):
                    n[k] = 0
                mark = '%d.  ' % n[level] if b.kind == 'ol' else ('•  ' if level == 0 else '–  ')
                tag = 'li%d' % level
                t.insert('end', mark, (tag, 'bold') if b.kind == 'ol' else (tag,))
                self._inline(text, (tag,))
                t.insert('end', '\n', (tag,))
            self._space(SPACE['list'][1])
        elif b.kind == 'code':
            t.insert('end', b.text + '\n', ('codeblock',))
            t.insert('end', '\n', ('gap',))
        elif b.kind == 'quote':
            above, below = SPACE['quote']
            self._space(above, ('quote',))
            self._inline(b.text, ('quote',))
            t.insert('end', '\n', ('quote',))
            self._space(below, ('quote',))
            t.insert('end', '\n', ('gap',))
        elif b.kind == 'table':
            self._table(b.rows)
        elif b.kind == 'hr':
            t.insert('end', '─' * 60 + '\n', ('hr',))

    def _measure(self, text: str, styles: Tuple[str, ...], bold: bool) -> int:
        """Pixel width of a run in the font its tags give it (the later tag wins: code, italic, bold)."""
        f = self._font
        if 'code' in styles:
            font = f['mono']
        elif 'italic' in styles:
            font = f['italic']
        elif bold or 'bold' in styles:
            font = f['bold']
        else:
            font = f['body']
        return font.measure(text)

    def _table(self, rows: List[List[str]]) -> None:
        """A grid with one tab stop per column (see the class documentation)."""
        if not rows:
            return
        t = self.text
        ncol = max(len(r) for r in rows)
        cells = [[parse_inline(c) for c in r] + [[] for _ in range(ncol - len(r))] for r in rows]

        def bold(ri: int, k: int) -> bool:
            return ri == 0 or k == 0

        def width(runs: List[Run], b: bool) -> int:
            return sum(self._measure(x, st, b) for x, st, _ in runs)
        zero = max(1, self._font['body'].measure('0'))
        pad, gap, cap = round(zero * 1.5), round(zero * 3), zero * 26
        widths = [min(cap, max(width(r[k], bold(ri, k)) for ri, r in enumerate(cells))) for k in range(ncol - 1)]
        stops = [pad]
        for w in widths:
            stops.append(stops[-1] + w + gap)
        tag = 'table-%d' % len(self._tables)
        last = max(width(r[-1], bold(ri, ncol - 1)) for ri, r in enumerate(cells))
        self._tables[tag] = (stops[-1] + last + pad + 2, pad)
        t.tag_configure(tag, lmargin1=pad, lmargin2=stops[-1], rmargin=pad, tabs=tuple(stops[1:]) or '',
                        tabstyle='tabular', spacing1=ROW_SPACING, spacing2=1, spacing3=ROW_SPACING)
        self._margin_color(tag, self.app.theme.colors['surface'])
        t.tag_lower(tag)                                  # a spacer's height wins (the rules)
        self._space(SPACE['table'][0])
        for ri, r in enumerate(cells):
            row = (tag, 'thead' if ri == 0 else 'trow%d' % (ri % 2 == 0))
            # a cell left of the last column that is wider than its column wraps onto lines of its own
            parts = [wrap_runs(r[k], widths[k], lambda x, st, b=bold(ri, k): self._measure(x, st, b))
                     for k in range(ncol - 1)]
            for li in range(max([1] + [len(p) for p in parts])):
                for k in range(ncol if li == 0 else ncol - 1):
                    if k:
                        t.insert('end', '\t', row)
                    runs = r[k] if k == ncol - 1 else (parts[k][li] if li < len(parts[k]) else [])
                    self._runs(runs, row + (('bold',) if bold(ri, k) else ()))
                t.insert('end', '\n', row)
            if ri == 0:
                self._space(1, (tag, 'trule'))
        self._space(1, (tag, 'trule'))
        self._space(SPACE['table'][1])

    def _fit_tables(self) -> None:
        """End each table's rows where its widest row ends (a wide window), or wrap the last column
        (a narrow one): the right margin is what the text area has beyond the table's natural width."""
        area = self.text.winfo_width() - 2 * int(self.text.cget('padx'))
        if area <= 1:                                     # not laid out yet
            return
        for tag, (natural, pad) in self._tables.items():
            self.text.tag_configure(tag, rmargin=max(pad, area - natural))

    def _click(self, target: str) -> None:
        if target.startswith(('http://', 'https://')):
            webbrowser.open(target)
        else:
            self.on_link(target)

    # ------------------------------------------------------------------ search
    def highlight(self, query: str) -> int:
        """Mark every word of ``query`` (each word on its own, also inside longer words: 'record'
        marks 'recording'); returns how many marks there are and shows the first."""
        t = self.text
        t.tag_remove('match', '1.0', 'end')
        t.tag_remove('match_current', '1.0', 'end')
        self._matches, self._match_i = [], -1
        words = query_words(query)
        if not words:
            return 0
        found = set()
        count = tk.IntVar()
        for w in words:
            stem = word_stem(w)
            start = '1.0'
            while True:
                pos = t.search(r'\m' + re.escape(stem), start, stopindex='end', nocase=True, count=count,
                               regexp=True)
                if not pos or not count.get():
                    break
                end = '%s+%dc' % (pos, count.get())
                t.tag_add('match', pos, end)
                found.add(t.index(pos))
                start = end
        self._matches = sorted(found, key=lambda ix: tuple(int(x) for x in ix.split('.')))
        if self._matches:
            self.next_match()
        return len(self._matches)

    def next_match(self) -> Optional[str]:
        if not self._matches:
            return None
        self._match_i = (self._match_i + 1) % len(self._matches)
        pos = self._matches[self._match_i]
        self.text.tag_remove('match_current', '1.0', 'end')
        end = self.text.index('%s wordend' % pos)
        self.text.tag_add('match_current', pos, end)
        self.text.see(pos)
        return pos


if __name__ == '__main__':                          # python -m voiceforge.gui.manual DEST
    import sys
    for path in export_docs(sys.argv[1] if len(sys.argv) > 1 else os.path.join('docs', 'manual')):
        sys.stdout.write(path + '\n')
