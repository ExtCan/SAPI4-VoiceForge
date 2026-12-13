"""Speech editor: shape exactly how one line is spoken (ROADMAP B3, B4, B5; ARCHITECTURE 12, 14, 18).

Type a line and choose a voice. With a Microsoft voice the original engine says it once and VoiceForge
turns its synthesis plan into an editable :class:`voiceforge.perform.timeline.Timeline`. With a TruVoice
or TTS3000 voice (listed after them once the engines are found) the engine's recording of the line is
measured instead and edited on its own sound (:class:`voiceforge.perform.source.SourceTimeline`: no
variants, long-sound looping, tagged text or live Agent mode). Either way it is drawn on a canvas:

* words and phones as blocks: click a word to select it, drag the right edge of a word or a phone
  to make it longer or shorter, double-click a word to hear it, right-click for more;
* the pitch curve with a point for every F0 target the engine uses (drag a point up or down; drag
  across empty space to draw a new curve) and the engine's own curve dashed behind it;
* the waveform of the last render.

Tabs below the canvas apply per-word edits (pitch, length, volume, emphasis, pauses), "say it like I
said it" (prosody transfer from a recording, :mod:`voiceforge.perform.transfer`), exports (WAV, LWV
lip-sync files for MS Agent, the closest SAPI-tagged text with a closeness measurement) and "Speak in
MS Agent" (:func:`voiceforge.agent.msagent.speak`). Every edit is undoable (Ctrl+Z / Ctrl+Y, 50 steps).
Renders run in a worker on a snapshot of the timeline, so the window never blocks; a render is exact
(the bit-exact back end of the original engine).

Robustness (round 3 checker findings on voiceforge.perform, now also fixed in the library):

* a word left without phones of its own (the engine sometimes speaks "out of" as one word) is drawn
  and selected with the word before it and gets a share of its time in LWV files (:func:`word_groups`,
  :func:`lwv_timeline`);
* edits are validated before they reach the timeline, and an edit that fails half-way is rolled back
  (:meth:`SpeechEditorPage.apply_edit`);
* the two pitch points that meet at every phone boundary move together, and one drag is one undo step
  however many library edits it takes.
"""
from __future__ import annotations

import copy
import json
import logging
import math
import os
import re
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ... import cli, limits
from ...errors import VoiceForgeError
from .. import plots
from ..tooltip import tip, tip_tabs
from ..widgets import (FlowRow, ParamSlider, RecorderDialog, TextPanel, VoiceChooser, button, check, combo, copy_text,
                       fit_notebook, radio, wrap_label)
from .base import Page

log = logging.getLogger('voiceforge.gui.editor')

__all__ = ['SpeechEditorPage', 'EditorPage', 'TimelineCanvas', 'strip_tags', 'word_spans_from', 'word_groups',
           'lwv_timeline', 'is_source', 'source_ref', 'phone_label', 'new_timeline',
           'long_phones_for', 'snapshot', 'speech_seconds', 'hz_to_y', 'y_to_hz', 'view_range', 'nice_step',
           'agent_text', 'EXACTNESS_NOTE']

DEFAULT_TEXT = 'Hello! Drag my words and my pitch, and I will say this exactly the way you want.'
TAG_RE = re.compile(r'\\[A-Za-z]+(?:=[^\\]*)?\\')
HZ_LIMITS = (40.0, 500.0)              # pitch points: normal range (timeline.PARAMS word_hz)
HZ_LIMITS_EXTREME = (22.0, 2000.0)     # extreme mode: below ~21.5 Hz the periods pass 1024 samples
LONG_PHONES = ('loop', 'clip')
HZ_GRID = (25, 50, 75, 100, 150, 200, 300, 400, 600, 800, 1000, 1500, 2000)
EDGE_PX = 5
POINT_PX = 7

#: what the "Tagged text" export can and cannot carry (measured by the perform builder and checker)
EXACTNESS_NOTE = (
    'How exact is the tagged text? Timing is carried by \\Spd\\ and \\Pau\\: exact when a word\'s speed comes '
    'out as whole words per minute at 2/3 of the voice\'s speed or faster, otherwise within a few ms. Pitch for '
    'a whole sentence (\\Pit\\) lands within about 0.1 semitone. A single word\'s pitch, drawn curves and '
    'per-phone edits survive only as word averages, \\Emp\\ re-plans the whole sentence, and \\Vol\\ cannot go '
    'above full volume. For a sample-exact result in MS Agent use an LWV file instead.')


def _T():
    """voiceforge.perform.timeline (imported on first use: it pulls in the synthesiser)."""
    from ...perform import timeline
    return timeline


SOURCE_KINDS = ('truvoice', 'tts3000')        # voices edited on their engine's recording (perform.source)


def is_source(tl: Any) -> bool:
    """True for a TruVoice or TTS3000 line (:class:`voiceforge.perform.source.SourceTimeline`)."""
    return getattr(tl, 'source', None) in SOURCE_KINDS and hasattr(tl, 'src_lengths')


def source_ref(ref: Optional[str]) -> Optional[Tuple[str, str]]:
    """('truvoice' | 'tts3000', engine voice) of a voice-chooser ref such as 'truvoice:Adult Male #1', else None."""
    kind, _, value = str(ref or '').partition(':')
    return (kind, value) if kind in SOURCE_KINDS and value else None


def phone_label(tl: Any, p: Any) -> str:
    """A phone's name as the canvas shows it: Microsoft phones without their stress digit ('AH0' -> 'AH'),
    TruVoice (IPA) and TTS3000 (the voice's own codes) as they are."""
    return p.name if is_source(tl) else p.name.rstrip('012')


def new_timeline(voice_arg: Any, text: str, variant: Any = None) -> Any:
    """The timeline of ``text`` (runs the engine): a TruVoice / TTS3000 line for a
    :class:`~voiceforge.perform.source.SourceVoice`, else the exact Microsoft timeline."""
    from ...perform.source import SourceTimeline, SourceVoice
    if isinstance(voice_arg, SourceVoice):
        return SourceTimeline.from_engine(voice_arg.kind, voice_arg.value, text, voice_arg.label)
    return _T().Timeline.from_text(voice_arg, text, variant=variant)


# =============================================================================================
# pure helpers (tested without a window)
# =============================================================================================
def strip_tags(text: str) -> str:
    """``text`` without SAPI 4 tags (``\\Pit=120\\``, ``\\Emp\\``...), whitespace collapsed."""
    return ' '.join(TAG_RE.sub(' ', text or '').split())


def agent_text(tl: Any) -> str:
    """The words of ``tl`` joined by spaces: the balloon text that matches an LWV's word marks."""
    return ' '.join(w.text for w in tl.words if w.text)


def word_spans_from(tl: Any, spans: Sequence[Tuple[int, int]]) -> List[dict]:
    """Per word of ``tl``: index, text, start / end sample and its phone indices, from the phone
    ``spans`` (a word without phones gets start = end = 0 and no phones)."""
    by_word: Dict[int, List[int]] = {}
    for i, p in enumerate(tl.phones):
        if p.word >= 0:
            by_word.setdefault(int(p.word), []).append(i)
    out = []
    for w in tl.words:
        idx = by_word.get(int(w.index), [])
        if idx and idx[-1] < len(spans):
            out.append({'index': int(w.index), 'text': w.text, 'start': int(spans[idx[0]][0]),
                        'end': int(spans[idx[-1]][1]), 'phones': idx})
        else:
            out.append({'index': int(w.index), 'text': w.text, 'start': 0, 'end': 0, 'phones': []})
    return out


def word_groups(spans: Sequence[dict]) -> List[dict]:
    """Words as the canvas shows them. The engine sometimes speaks two words as one ("out of"), and
    the second then has no phones; such a word joins the group of the word before it (or the next
    one at the very start). Each group: ``main`` (the word with the phones), ``words`` (indices in
    text order), ``texts``, ``text``, ``start``, ``end`` (samples) and ``phones``."""
    groups: List[dict] = []
    pending: List[dict] = []
    for w in spans:
        if w.get('phones'):
            groups.append({'main': int(w['index']), 'words': [int(x['index']) for x in pending] + [int(w['index'])],
                           'texts': [x['text'] for x in pending] + [w['text']], 'start': int(w['start']),
                           'end': int(w['end']), 'phones': list(w['phones'])})
            pending = []
        elif groups:
            groups[-1]['words'].append(int(w['index']))
            groups[-1]['texts'].append(w['text'])
        else:
            pending.append(w)
    for g in groups:
        g['text'] = ' '.join(t for t in g['texts'] if t)
    return groups


def _letters(s: str) -> int:
    return max(1, sum(ch.isalnum() for ch in s))


def lwv_timeline(tl: Any, spans: Sequence[Tuple[int, int]], pcm: Any = None) -> dict:
    """The phones and words of ``tl`` for :func:`voiceforge.agent.lwv.write_lwv`, in samples, from the
    exact phone ``spans`` of a render. A word the engine merged into another shares that word's time
    by letter count, so every word mark lies inside the speech and the marks stay in order.

    Phones: Microsoft phone names; TruVoice's IPA (pauses as '_'); for TTS3000, whose sound codes have no
    mouth shapes, the mouth follows the loudness of ``pcm`` (the render)."""
    if getattr(tl, 'source', None) == 'tts3000':
        from ...agent import lwv
        phones = list(lwv.timeline_from_amplitude(np.asarray(pcm), int(tl.sample_rate))['phones']) \
            if pcm is not None and len(pcm) else []
    elif is_source(tl):
        phones = [{'ipa': '_' if p.is_pause else p.name, 'start': int(a), 'end': int(b)}
                  for p, (a, b) in zip(tl.phones, spans)]
    else:
        phones = [{'name': p.name, 'start': int(a), 'end': int(b)} for p, (a, b) in zip(tl.phones, spans)]
    words: Dict[int, dict] = {}
    for g in word_groups(word_spans_from(tl, spans)):
        n = [_letters(t) for t in g['texts']]
        total, span, acc = float(sum(n)), g['end'] - g['start'], 0
        for idx, text, k in zip(g['words'], g['texts'], n):
            a = g['start'] + int(round(span * acc / total))
            acc += k
            b = g['start'] + int(round(span * acc / total))
            words[idx] = {'text': text, 'start': a, 'end': b}
    return {'phones': phones, 'words': [words[i] for i in sorted(words)], 'sample_rate': int(tl.sample_rate)}


def long_phones_for(tl: Any, choice: str = 'loop') -> str:
    """The ``long_phones`` mode for :meth:`Timeline.render`: 'loop' (replay a unit only for a phone
    stretched past what one copy can hold, about 3x) or 'clip'. Anything else (an old 'auto' setting)
    means 'loop'."""
    return choice if choice in LONG_PHONES else 'loop'


def snapshot(tl: Any) -> Any:
    """A light copy of ``tl`` for a worker thread: phones, words, marks and history, no undo stacks."""
    if is_source(tl):
        return tl.snapshot()                           # shares the engine's recording
    T = _T()
    s = T.Timeline(tl.voice, copy.deepcopy(tl.phones), copy.deepcopy(tl.words), tl.text, tl.sample_rate,
                   list(tl.cfg_events), tl.base, dict(tl.voice_ref), tl.variant, tl.source, {},
                   smoothness=getattr(tl, 'smoothness', None))
    s.word_marks = copy.deepcopy(tl.word_marks)
    s.history = list(tl.history)
    return s


def speech_seconds(pcm: Any, sr: int, floor_db: float = 35.0) -> float:
    """Seconds from the first to the last frame within ``floor_db`` of the loudest (the spoken part
    of a recording, without the silence around it)."""
    x = np.asarray(pcm, np.float64).ravel()
    if not len(x) or sr <= 0:
        return 0.0
    hop = max(1, int(sr * 0.01))
    n = len(x) // hop
    if n < 3:
        return len(x) / float(sr)
    e = (x[:n * hop].reshape(n, hop) ** 2).mean(1)
    db = 10.0 * np.log10(e + 1e-12)
    top = float(np.percentile(db, 98))
    idx = np.nonzero(db > top - floor_db)[0]
    return (idx[-1] - idx[0] + 1) * hop / float(sr) if len(idx) else 0.0


def hz_to_y(hz: float, lo: float, hi: float, top: float, bottom: float) -> float:
    """Canvas y of ``hz`` on a log scale from ``lo`` (at ``bottom``) to ``hi`` (at ``top``)."""
    hz = min(max(float(hz), lo), hi)
    return bottom - (math.log(hz) - math.log(lo)) / (math.log(hi) - math.log(lo)) * (bottom - top)


def y_to_hz(y: float, lo: float, hi: float, top: float, bottom: float) -> float:
    """Inverse of :func:`hz_to_y` (clamped to the pitch area)."""
    f = (bottom - min(max(float(y), top), bottom)) / float(max(1e-9, bottom - top))
    return math.exp(math.log(lo) + f * (math.log(hi) - math.log(lo)))


def view_range(values: Sequence[float]) -> Tuple[float, float]:
    """The pitch range (Hz) the canvas shows for these F0 values: some room above and below, at least
    an octave."""
    v = [float(x) for x in values if x and x > 0 and math.isfinite(x)]
    if not v:
        return 60.0, 300.0
    lo, hi = max(18.0, min(v) * 0.7), min(2600.0, max(v) * 1.4)
    if hi / lo < 2.0:
        c = math.sqrt(lo * hi)
        lo, hi = c / math.sqrt(2.0), c * math.sqrt(2.0)
    return lo, hi


def nice_step(pps: float, min_px: float = 60.0) -> float:
    """Ruler tick spacing (s) at least ``min_px`` pixels apart at ``pps`` pixels per second."""
    for s in (0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0):
        if s * pps >= min_px:
            return s
    return 60.0


def _param(key: str) -> dict:
    return _T().PARAMS[key]


def _ext(d: dict) -> Tuple[float, float]:
    return (float(d.get('extreme_min', d['min'])), float(d.get('extreme_max', d['max'])))


# =============================================================================================
# the canvas
# =============================================================================================
#: the timeline's requested height in text lines (ruler, words, phones, pitch curve and waveform lanes)
TIMELINE_LINES = 13
#: on a short window the timeline gives up height down to this many lines before the page scrolls, so the word
#: controls under it stay in view at 1024 x 700 (round 4, item 9); the waveform lane shrinks first
TIMELINE_MIN_LINES = 11


class TimelineCanvas(tk.Canvas):
    """Ruler, word blocks, phone blocks, pitch curve with points, and the waveform of one timeline.

    The page supplies the data (:attr:`SpeechEditorPage.tl`, :meth:`SpeechEditorPage.current_spans`,
    :meth:`SpeechEditorPage.rendered_now`) and receives the edits (:meth:`SpeechEditorPage.apply_edit`).
    :meth:`press` / :meth:`motion` / :meth:`release` take canvas coordinates (tests call them)."""

    def __init__(self, parent: tk.Misc, page: 'SpeechEditorPage'):
        try:
            self.font = tkfont.nametofont('VFSmall')
        except (tk.TclError, RuntimeError):
            self.font = tkfont.Font(family='Segoe UI', size=9)
        ls = max(10, int(self.font.metrics('linespace')))
        # the height it asks for; it grows with a taller window (the page gives it the spare height) and stays
        # this small on a 700 px window, so the word controls under it need less scrolling (round-3 review)
        super().__init__(parent, height=ls * TIMELINE_LINES, width=320, highlightthickness=1, borderwidth=0,
                         takefocus=1)
        self._vf_role = 'plot'
        self.page = page
        self.ls = ls
        self.x0 = int(self.font.measure('1000 Hz')) + 14
        self.pps = 200.0
        self.fit = True
        self.playhead: Optional[float] = None
        self._h = ls * TIMELINE_LINES
        self._groups: List[dict] = []
        self._phones: List[Tuple[float, float]] = []
        self._points: List[Tuple[float, float, int, int]] = []
        self._range = (60.0, 300.0)
        self._lanes: Dict[str, Tuple[int, int]] = {}
        self._drag: Optional[dict] = None
        self._hover_key: Any = None
        self._hover_text = ''
        self._pending: Optional[str] = None
        self.bind('<ButtonPress-1>', self._on_press)
        self.bind('<B1-Motion>', self._on_drag)
        self.bind('<ButtonRelease-1>', self._on_release)
        self.bind('<Double-Button-1>', self._on_double)
        self.bind('<Button-3>', self._on_right)
        self.bind('<Motion>', self._on_motion, add='+')
        self.bind('<Configure>', lambda e: self.schedule_redraw(), add='+')
        self.bind('<Control-MouseWheel>', self._on_zoom_wheel)
        self.bind('<Shift-MouseWheel>', self._on_hwheel)
        self.bind('<Left>', lambda e: (self.page.select_next(-1), 'break')[1])
        self.bind('<Right>', lambda e: (self.page.select_next(1), 'break')[1])
        self.bind('<space>', lambda e: (self.page.play(), 'break')[1])
        self.bind('<Return>', lambda e: (self.page.play_word(), 'break')[1])
        tip(self, self.hover_text)

    # ------------------------------------------------------------------ geometry
    def _layout(self) -> None:
        h = self.winfo_height()
        if h <= 1:
            h = int(float(self.cget('height')))
        self._h = h
        ls = self.ls
        ruler = (0, ls + 6)
        words = (ruler[1] + 2, ruler[1] + 2 + int(ls * 1.8))
        phones = (words[1] + 2, words[1] + 2 + int(ls * 1.5))
        wave_h = max(28, min(int(ls * 2.6), (h - phones[1]) // 3))     # a short timeline keeps its pitch lane
        wave = (h - wave_h - 2, h - 2)
        pitch = (phones[1] + 8, max(phones[1] + 40, wave[0] - 8))
        self._lanes = {'ruler': ruler, 'words': words, 'phones': phones, 'pitch': pitch, 'wave': wave}

    def lane(self, name: str) -> Tuple[int, int]:
        """(top, bottom) of a lane: 'ruler', 'words', 'phones', 'pitch' or 'wave'."""
        if not self._lanes:
            self._layout()
        return self._lanes[name]

    def lane_at(self, y: float) -> Optional[str]:
        if not self._lanes:
            self._layout()
        for name in ('ruler', 'words', 'phones', 'wave'):
            a, b = self._lanes[name]
            if a <= y <= b:
                return name
        a, b = self._lanes['pitch']
        if a - 6 <= y <= b + 6:
            return 'pitch'
        return None

    def fit_pps(self, seconds: float) -> float:
        w = self.winfo_width()
        if w <= 1:
            w = int(float(self.cget('width')))
        return max(20.0, (w - self.x0 - 16) / max(0.2, float(seconds)))

    def x_of(self, seconds: float) -> float:
        return self.x0 + float(seconds) * self.pps

    def t_of(self, x: float) -> float:
        return (float(x) - self.x0) / self.pps

    def group_x(self, word: int) -> Optional[Tuple[float, float]]:
        """(x0, x1) of the block that shows word ``word`` (after a redraw)."""
        for g in self._groups:
            if word in g['words']:
                return g['x0'], g['x1']
        return None

    def phone_x(self, i: int) -> Optional[Tuple[float, float]]:
        return self._phones[i] if 0 <= i < len(self._phones) else None

    def points(self) -> List[Tuple[float, float, int, int]]:
        """(x, y, phone, point) of every pitch point drawn."""
        return list(self._points)

    def group_at(self, x: float) -> Tuple[Optional[dict], bool]:
        """(group under x, is x on its right edge)."""
        for g in self._groups:
            if g['x1'] - g['x0'] >= 6 and abs(x - g['x1']) <= EDGE_PX:
                return g, True
        for g in self._groups:
            if g['x0'] <= x <= g['x1']:
                return g, False
        return None, False

    def phone_at(self, x: float) -> Tuple[Optional[int], bool]:
        for i, (a, b) in enumerate(self._phones):
            if b - a >= 6 and abs(x - b) <= EDGE_PX:
                return i, True
        for i, (a, b) in enumerate(self._phones):
            if a <= x <= b and b > a:
                return i, False
        return None, False

    def point_at(self, x: float, y: float) -> Optional[Tuple[float, float, int, int]]:
        best, bd = None, float(POINT_PX * POINT_PX)
        for p in self._points:
            d = (p[0] - x) ** 2 + (p[1] - y) ** 2
            if d <= bd:
                best, bd = p, d
        return best

    def hz_at(self, y: float, clamp: bool = True) -> float:
        """Hz at canvas y (``clamp=False``: also above and below the pitch area, on the same scale)."""
        lo, hi = self._range
        a, b = self.lane('pitch')
        if clamp:
            return y_to_hz(y, lo, hi, a, b)
        f = (b - float(y)) / float(max(1e-9, b - a))
        # far outside the area (a drag past the window edge) the scale would overflow: callers clamp to the
        # mode's pitch limits anyway, so keep the exponent finite
        e = math.log(lo) + f * (math.log(hi) - math.log(lo))
        return math.exp(max(-60.0, min(60.0, e)))

    def y_of_hz(self, hz: float, clamp: bool = True) -> float:
        lo, hi = self._range
        a, b = self.lane('pitch')
        if clamp:
            return hz_to_y(hz, lo, hi, a, b)
        return b - (math.log(max(1e-6, float(hz))) - math.log(lo)) / (math.log(hi) - math.log(lo)) * (b - a)

    def coincident(self, pt: Tuple[float, float, int, int]) -> List[Tuple[int, int]]:
        """(phone, point) of ``pt`` and of every point drawn on top of it (the end of one phone and the start
        of the next meet at each boundary: they move together)."""
        out = [(q[2], q[3]) for q in self._points if abs(q[0] - pt[0]) <= 1.5 and abs(q[1] - pt[1]) <= 1.5]
        return out or [(pt[2], pt[3])]

    # ------------------------------------------------------------------ drawing
    def schedule_redraw(self) -> None:
        if self._pending is None:
            try:
                self._pending = self.after_idle(self.redraw)
            except tk.TclError:
                self._pending = None

    def destroy(self) -> None:
        if self._pending is not None:
            try:
                self.after_cancel(self._pending)
            except tk.TclError:
                pass
            self._pending = None
        super().destroy()

    def redraw(self) -> None:
        self._pending = None
        try:
            self._redraw()
        except tk.TclError:                              # destroyed meanwhile
            pass

    def _redraw(self) -> None:
        c = self.page.colors
        self.delete('all')
        self.configure(background=c['plot_bg'])
        self._layout()
        self._groups, self._phones, self._points = [], [], []
        tl = self.page.tl
        w = max(self.winfo_width(), int(float(self.cget('width'))), 100)
        if tl is None or not tl.phones:
            self.configure(scrollregion=(0, 0, w, self._h))
            self.create_text(w // 2, self._h // 2, text=self.page.empty_message(), fill=c['plot_text'],
                             font=self.font, width=max(120, w - 40), justify='center')
            return
        spans = self.page.current_spans()
        sr = float(tl.sample_rate)
        dur = (spans[-1][1] / sr) if spans else 0.0
        if self.fit:
            self.pps = self.fit_pps(dur)
        total = self.x0 + dur * self.pps + 24
        self.configure(scrollregion=(0, 0, max(total, w), self._h))

        def X(s: float) -> float:
            return self.x0 + s / sr * self.pps

        lanes = self._lanes
        # ---- ruler
        r0, r1 = lanes['ruler']
        step = nice_step(self.pps)
        k = 0
        while k * step <= dur + 1e-9:
            x = self.x0 + k * step * self.pps
            self.create_line(x, r1 - 5, x, r1, fill=c['plot_text'])
            self.create_text(x + 2, r0 + 2, text=('%.2f s' if step < 0.1 else '%.1f s') % (k * step), anchor='nw',
                             fill=c['plot_text'], font=self.font)
            k += 1
        self.create_line(self.x0, r1, total, r1, fill=c['plot_grid'])
        # ---- words
        sel_words = set()
        groups = word_groups(word_spans_from(tl, spans))
        for g in groups:
            if self.page.selected is not None and self.page.selected in g['words']:
                sel_words = set(g['words'])
        w0, w1 = lanes['words']
        for g in groups:
            x0, x1 = X(g['start']), X(g['end'])
            sel = bool(sel_words) and g['main'] in sel_words
            self.create_rectangle(x0, w0, x1, w1, fill=c['select_bg'] if sel else c['surface2'], outline=c['border'])
            if x1 - x0 >= 6:
                self.create_rectangle(x1 - 3, w0 + 3, x1, w1 - 3, fill=c['accent'] if sel else c['border'], outline='')
            self._label(g['text'], x0, x1, (w0 + w1) / 2.0, c['select_fg'] if sel else c['fg'])
            marks = {}
            for wi in g['words']:
                marks.update(tl.word_marks.get(wi, {}))
            if marks.get('emphasis'):
                self.create_polygon(x0 + 1, w0 + 1, x0 + 8, w0 + 1, x0 + 1, w0 + 8, fill=c['warn'], outline='')
            vol = marks.get('volume')
            if vol is not None and abs(float(vol) - 1.0) > 1e-3:
                self.create_line(x0 + 2, w1 - 2, x1 - 4, w1 - 2, fill=c['ok'], width=2)
            self._groups.append(dict(g, x0=x0, x1=x1))
        # ---- phones
        p0, p1 = lanes['phones']
        for i, (p, (a, b)) in enumerate(zip(tl.phones, spans)):
            x0, x1 = X(a), X(b)
            mine = p.word >= 0 and p.word in sel_words
            if p.is_pause:
                self.create_rectangle(x0, p0, x1, p1, fill=c['border'], outline=c['border'], stipple='gray25')
            else:
                self.create_rectangle(x0, p0, x1, p1, fill=c['quote_bg'] if mine else c['plot_bg'], outline=c['border'])
                self._label(phone_label(tl, p), x0, x1, (p0 + p1) / 2.0, c['fg'])
            if x1 - x0 >= 6:
                self.create_line(x1 - 1, p0 + 3, x1 - 1, p1 - 3, fill=c['accent'] if mine else c['plot_text'])
            self._phones.append((x0, x1))
        # ---- pitch
        a_y, b_y = lanes['pitch']
        drag = self._drag or {}
        if drag.get('kind') not in ('point', 'draw'):
            vals = [f for p in tl.phones if p.unit for f in p.f0]
            vals += [f for p in tl.base if p.unit for f in p.f0]
            self._range = view_range(vals)
        lo, hi = self._range
        for hz in HZ_GRID:
            if lo <= hz <= hi:
                y = hz_to_y(hz, lo, hi, a_y, b_y)
                self.create_line(self.x0, y, total, y, fill=c['plot_grid'])
        base = tl.base
        for i, (p, (a, b)) in enumerate(zip(tl.phones, spans)):
            if not p.unit or not (0 <= p.origin < len(base)) or b <= a:
                continue
            bp = base[p.origin]
            if len(bp.t) >= 2:
                pts = []
                for t, f in zip(bp.t, bp.f0):
                    pts += [X(a + t * (b - a)), hz_to_y(f, lo, hi, a_y, b_y)]
                self.create_line(*pts, fill=c['plot_text'], dash=(3, 3))
        run: List[float] = []
        for i, (p, (a, b)) in enumerate(zip(tl.phones, spans)):
            if not p.unit or len(p.t) < 2 or b <= a:
                if len(run) >= 4:
                    self.create_line(*run, fill=c['plot_fg'], width=2)
                run = []
                continue
            for t, f in zip(p.t, p.f0):
                run += [X(a + t * (b - a)), hz_to_y(f, lo, hi, a_y, b_y)]
        if len(run) >= 4:
            self.create_line(*run, fill=c['plot_fg'], width=2)
        rad = 3
        for i, (p, (a, b)) in enumerate(zip(tl.phones, spans)):
            if not p.unit or len(p.t) < 2 or b <= a:
                continue
            big = p.word >= 0 and p.word in sel_words
            for k, (t, f) in enumerate(zip(p.t, p.f0)):
                x, y = X(a + t * (b - a)), hz_to_y(f, lo, hi, a_y, b_y)
                r = rad + (1 if big else 0)
                self.create_oval(x - r, y - r, x + r, y + r, fill=c['plot_fg2'], outline=c['plot_bg'])
                self._points.append((x, y, i, k))
        # ---- waveform
        v0, v1 = lanes['wave']
        self.create_line(self.x0, (v0 + v1) / 2.0, total, (v0 + v1) / 2.0, fill=c['plot_grid'])
        r = self.page.rendered_now()
        if r is not None and len(r['pcm']):
            ncol = int(min(30000, max(2, round(dur * self.pps))))
            cols = plots.waveform_columns(r['pcm'], ncol)
            peak = float(np.max(np.abs(cols))) or 1.0
            amp = (v1 - v0) / 2.0 - 2
            mid = (v0 + v1) / 2.0
            pts: List[float] = []
            dx = dur * self.pps / float(ncol)
            for j, (mn, mx) in enumerate(cols):
                x = self.x0 + j * dx
                pts += [x, mid - mx / peak * amp, x, mid - mn / peak * amp]
            if len(pts) >= 4:
                self.create_line(*pts, fill=c['plot_fg'])
        self.draw_axis()
        self.draw_playhead()

    def _label(self, text: str, x0: float, x1: float, y: float, fill: str) -> None:
        room = x1 - x0 - 6
        if room < 8 or not text:
            return
        if self.font.measure(text) > room:
            while len(text) > 1 and self.font.measure(text + '…') > room:
                text = text[:-1]
            if len(text) <= 1:
                return
            text += '…'
        self.create_text((x0 + x1) / 2.0, y, text=text, fill=fill, font=self.font)

    def draw_axis(self) -> None:
        """Lane names and pitch labels pinned to the left edge of the view (they follow scrolling)."""
        self.delete('axis')
        if not self._lanes:
            return
        c = self.page.colors
        vx = self.canvasx(0)
        self.create_rectangle(vx, self._lanes['words'][0], vx + self.x0 - 4, self._h, fill=c['plot_bg'],
                              outline='', tags='axis')
        names = (('words', 'Words'), ('phones', 'Phones'), ('wave', 'Sound'))
        for lane, label in names:
            a, b = self._lanes[lane]
            self.create_text(vx + 4, (a + b) / 2.0, text=label, anchor='w', fill=c['plot_text'], font=self.font,
                             tags='axis')
        if self.page.tl is not None:
            lo, hi = self._range
            a, b = self._lanes['pitch']
            for hz in HZ_GRID:
                if lo <= hz <= hi:
                    self.create_text(vx + 4, hz_to_y(hz, lo, hi, a, b), text='%d Hz' % hz, anchor='w',
                                     fill=c['plot_text'], font=self.font, tags='axis')

    def draw_playhead(self) -> None:
        self.delete('playhead')
        if self.playhead is None or self.page.tl is None:
            return
        x = self.x_of(self.playhead)
        self.create_line(x, self._lanes['ruler'][0], x, self._h, fill=self.page.colors['err'], width=2,
                         tags='playhead')

    def set_playhead(self, seconds: Optional[float]) -> None:
        self.playhead = seconds
        try:
            self.draw_playhead()
            if seconds is not None and not self.fit:
                x = self.x_of(seconds)
                left, w = self.canvasx(0), self.winfo_width()
                if x > left + w - 20 or x < left:
                    total = float(self.cget('scrollregion').split()[2])
                    self.xview_moveto(max(0.0, (x - 40) / max(1.0, total)))
                    self.draw_axis()
        except (tk.TclError, ValueError, IndexError):
            pass

    # ------------------------------------------------------------------ zoom / scroll
    def zoom(self, factor: float, anchor_x: Optional[float] = None) -> None:
        tl = self.page.tl
        if tl is None:
            return
        ax = self.canvasx(self.winfo_width() / 2.0) if anchor_x is None else self.canvasx(anchor_x)
        t = self.t_of(ax)
        self.fit = False
        self.pps = float(min(5000.0, max(20.0, self.pps * factor)))
        self._redraw()
        try:
            total = float(self.cget('scrollregion').split()[2])
            screen = (self.winfo_width() / 2.0) if anchor_x is None else float(anchor_x)
            self.xview_moveto(max(0.0, (self.x_of(t) - screen) / max(1.0, total)))
            self.draw_axis()
        except (tk.TclError, ValueError, IndexError):
            pass

    def fit_view(self) -> None:
        self.fit = True
        self.xview_moveto(0.0)
        self.redraw()

    def _on_zoom_wheel(self, e) -> str:
        self.zoom(1.25 if e.delta > 0 else 0.8, e.x)
        return 'break'

    def _on_hwheel(self, e) -> str:
        self.xview_scroll(-3 if e.delta > 0 else 3, 'units')
        self.draw_axis()
        return 'break'

    # ------------------------------------------------------------------ hover
    def describe(self, x: float, y: float) -> Tuple[Any, str, str]:
        """(key, tooltip text, cursor) for canvas point (x, y)."""
        tl = self.page.tl
        if tl is None:
            return None, self.general_tip(), ''
        lane = self.lane_at(y)
        sr = float(tl.sample_rate)
        if lane == 'words':
            g, edge = self.group_at(x)
            if g is not None:
                secs = (g['end'] - g['start']) / sr
                if edge:
                    return ('wedge', g['main']), ('Drag this edge to make "%s" longer or shorter (now %.2f s).'
                                                  % (g['text'], secs)), 'sb_h_double_arrow'
                return ('w', g['main']), ('"%s": %.2f-%.2f s. Click to select it (then edit it in the Selected word '
                                          'tab), double-click to hear it, right-click for pauses and emphasis.'
                                          % (g['text'], g['start'] / sr, g['end'] / sr)), 'hand2'
        elif lane == 'phones':
            i, edge = self.phone_at(x)
            if i is not None:
                p = tl.phones[i]
                ms = 1000.0 * (self._phones[i][1] - self._phones[i][0]) / self.pps
                if p.is_pause:
                    what = 'Pause, %.0f ms.' % ms
                else:
                    word = tl.words[p.word].text if 0 <= p.word < len(tl.words) else ''
                    what = 'Sound %s%s, %.0f ms.' % (p.name, ' of "%s"' % word if word else '', ms)
                if edge:
                    return ('pedge', i), what + ' Drag this edge to stretch just this sound.', 'sb_h_double_arrow'
                return ('p', i), what + ' Drag its right edge to stretch it.', 'hand2'
        elif lane == 'pitch':
            pt = self.point_at(x, y)
            if pt is not None:
                p = tl.phones[pt[2]]
                return (('pt',) + tuple(pt[2:])), ('Pitch point of %s: %d Hz. Drag it up or down.'
                                                   % (p.name, p.f0[pt[3]])), 'sb_v_double_arrow'
            return 'pitch', ('Pitch curve: solid = this timeline, dashed = what the engine planned. Drag a point '
                             'to move it, or drag across empty space to draw a new curve (%d Hz here).'
                             % self.hz_at(y)), 'pencil'
        elif lane == 'wave':
            return 'wave', 'The sound of the last render (exact: what the original engine\'s back end makes).', ''
        elif lane == 'ruler':
            return 'ruler', 'Time in seconds. Ctrl + mouse wheel zooms, Shift + mouse wheel scrolls.', ''
        return None, self.general_tip(), ''

    @staticmethod
    def general_tip() -> str:
        return ('The timeline of the line: words, phones (sounds), the pitch curve and the waveform. Click a word to '
                'select it; drag the right edge of a word or sound to stretch it; drag pitch points up or down or draw '
                'a new curve; double-click a word to hear it. Ctrl + wheel zooms, Space plays, Left/Right select.')

    def hover_text(self) -> str:
        return self._hover_text or self.general_tip()

    def _on_motion(self, e) -> None:
        if self._drag is not None:
            return
        try:
            key, text, cursor = self.describe(self.canvasx(e.x), self.canvasy(e.y))
            self.configure(cursor=cursor)
        except tk.TclError:
            return
        if key != self._hover_key:
            self._hover_key, self._hover_text = key, text
            t = getattr(self, '_vf_tooltip', None)
            if t is not None:                              # restart the tooltip for the new item
                t._leave()
                t._enter(e)
        else:
            self._hover_text = text

    # ------------------------------------------------------------------ mouse
    def _hide_tip(self) -> None:
        t = getattr(self, '_vf_tooltip', None)              # <ButtonPress-1> outranks the tooltip's <ButtonPress>
        if t is not None:
            t._leave()

    def _on_press(self, e) -> None:
        self._hide_tip()
        try:
            self.focus_set()
        except tk.TclError:
            pass
        self.press(self.canvasx(e.x), self.canvasy(e.y))

    def _on_drag(self, e) -> None:
        self.motion(self.canvasx(e.x), self.canvasy(e.y))

    def _on_release(self, e) -> None:
        self.release(self.canvasx(e.x), self.canvasy(e.y))

    def _on_double(self, e) -> None:
        x, y = self.canvasx(e.x), self.canvasy(e.y)
        if self.lane_at(y) in ('words', 'phones'):
            g, _ = self.group_at(x)
            if g is None and self.lane_at(y) == 'phones':
                i, _ = self.phone_at(x)
                if i is not None and self.page.tl.phones[i].word >= 0:
                    self.page.select_word(self.page.tl.phones[i].word)
                    self.page.play_word()
                return
            if g is not None:
                self.page.select_word(g['main'])
                self.page.play_word()

    def _on_right(self, e) -> None:
        self._hide_tip()
        if self.page.tl is None:
            return
        x, y = self.canvasx(e.x), self.canvasy(e.y)
        word = None
        if self.lane_at(y) == 'phones':
            i, _ = self.phone_at(x)
            if i is not None and self.page.tl.phones[i].word >= 0:
                word = self.page.tl.phones[i].word
        else:
            g, _ = self.group_at(x)
            word = g['main'] if g else None
        if word is not None:
            self.page.select_word(word)
            self.page.word_menu(e.x_root, e.y_root)

    def press(self, x: float, y: float) -> None:
        """Mouse button 1 down at canvas point (x, y)."""
        self._drag = None
        tl = self.page.tl
        if tl is None:
            return
        lane = self.lane_at(y)
        if lane == 'words':
            g, edge = self.group_at(x)
            if g is None:
                return
            self.page.select_word(g['main'])
            if edge:
                gx = self.group_x(g['main']) or (g['x0'], g['x1'])
                self._drag = {'kind': 'word', 'word': g['main'], 'text': g['text'], 'x0': gx[0], 'x1': gx[1]}
        elif lane == 'phones':
            i, edge = self.phone_at(x)
            if i is None:
                return
            p = tl.phones[i]
            if p.word >= 0:
                self.page.select_word(p.word)
            if edge:
                a, b = self._phones[i]
                self._drag = {'kind': 'phone', 'phone': i, 'x0': a, 'x1': b}
        elif lane == 'pitch':
            pt = self.point_at(x, y)
            if pt is not None:
                p = tl.phones[pt[2]]
                if p.word >= 0:
                    self.page.select_word(p.word)
                pt = next((q for q in self._points if q[2:] == pt[2:]), pt)
                self._drag = {'kind': 'point', 'phone': pt[2], 'k': pt[3], 'x': pt[0], 'y': pt[1],
                              'hz': float(p.f0[pt[3]]), 'targets': self.coincident(pt)}
            else:
                self._drag = {'kind': 'draw', 'pts': [(x, y)]}

    def motion(self, x: float, y: float) -> None:
        """Mouse moved with button 1 down."""
        d = self._drag
        if d is None:
            return
        c = self.page.colors
        self.delete('drag')
        if d['kind'] in ('word', 'phone'):
            lo, hi = self.page.stretch_limits()
            width = max(1.0, d['x1'] - d['x0'])
            f = min(hi, max(lo, (x - d['x0']) / width))
            if d['kind'] == 'phone' and d['x1'] - d['x0'] < 1.0:
                f = 1.0
            d['factor'] = f
            d['nx'] = d['x0'] + width * f
            top, bottom = self.lane('words' if d['kind'] == 'word' else 'phones')
            self.create_rectangle(d['x0'], top, d['nx'], bottom, outline=c['accent'], width=2, dash=(4, 2),
                                  tags='drag')
            self.create_text(d['nx'] + 4, top, anchor='nw', text='×%.2f  %.0f ms' % (f, 1000 * width * f / self.pps),
                             fill=c['accent'], font=self.font, tags='drag')
        elif d['kind'] == 'point':
            lo, hi = self.page.hz_limits()
            hz = min(hi, max(lo, self.hz_at(y, clamp=False)))     # past the area: keeps going on the same scale
            d['new_hz'] = hz
            ny = self.y_of_hz(hz)
            self.create_line(d['x'], d['y'], d['x'], ny, fill=c['plot_fg2'], dash=(2, 2), tags='drag')
            self.create_oval(d['x'] - 5, ny - 5, d['x'] + 5, ny + 5, outline=c['plot_fg2'], width=2, tags='drag')
            self.create_text(d['x'] + 8, ny - 8, anchor='sw', text='%d Hz' % round(hz), fill=c['plot_fg2'],
                             font=self.font, tags='drag')
        elif d['kind'] == 'draw':
            a, b = self.lane('pitch')
            d['pts'].append((x, min(max(y, a), b)))
            pts = [v for q in d['pts'] for v in q]
            if len(pts) >= 4:
                self.create_line(*pts, fill=c['plot_fg2'], width=2, tags='drag')

    def release(self, x: float, y: float) -> None:
        """Mouse button 1 up: commit the drag as one undoable edit."""
        d, self._drag = self._drag, None
        self.delete('drag')
        if d is None:
            return
        if d['kind'] in ('word', 'phone') and 'factor' not in d and abs(x - d['x1']) > 1:
            self._drag = d
            self.motion(x, y)
            d, self._drag = self._drag, None
            self.delete('drag')
        page = self.page
        if d['kind'] == 'word':
            f = d.get('factor', 1.0)
            if abs(f - 1.0) >= 0.01:
                page.apply_edit('stretched "%s" ×%.2f' % (d['text'], f),
                                lambda tl, w=d['word'], f=f: tl.stretch(f, word=w))
        elif d['kind'] == 'phone':
            f = d.get('factor', 1.0)
            if abs(f - 1.0) >= 0.01:
                page.stretch_phone(d['phone'], f)
        elif d['kind'] == 'point':
            hz = d.get('new_hz')
            if hz is not None and abs(hz - d['hz']) >= 1.0:
                page.set_point(d['phone'], d['k'], hz, d.get('targets'))
        elif d['kind'] == 'draw':
            pts = d['pts'] + ([(x, y)] if (x, y) != d['pts'][-1] else [])
            lo, hi = page.hz_limits()
            curve = sorted({round(self.t_of(px), 4): min(hi, max(lo, self.hz_at(py))) for px, py in pts}.items())
            if len(curve) >= 2 and curve[-1][0] - curve[0][0] >= 0.02:
                page.draw_curve(curve)


# =============================================================================================
# the page
# =============================================================================================
class SpeechEditorPage(Page):
    key = 'editor'
    title = 'Speech editor'
    subtitle = ('Shape timing, pitch, pauses, emphasis and volume word by word, or say the line and let the voice copy '
                'you.')
    help_topic = 'speech-editor'
    nav_tip = ('Speech editor: a word-by-word timeline of a line (drag timing and pitch), "say it like I said it", '
               'WAV/LWV export and Speak in MS Agent.')

    # ------------------------------------------------------------------ construction
    def build(self, body: ttk.Frame) -> None:
        self.tl: Any = None
        self.gen = 0
        self.saved_gen = 0
        self.selected: Optional[int] = None
        self.rendered: Optional[dict] = None
        self.original: Optional[Tuple[np.ndarray, int]] = None
        self.recording: Optional[Tuple[np.ndarray, int, str]] = None
        self._transfer_base: Any = None
        self._waiters: List[Callable[[dict], None]] = []
        self._render_job = None
        self._render_again = False
        self._render_after: Optional[str] = None
        self._play: Optional[Tuple[float, float, float]] = None
        self._play_after: Optional[str] = None
        self._spans_cache: Tuple[int, List[Tuple[int, int]]] = (-1, [])
        self._agent_checked = False
        self._steps_undo: List[int] = []        # library edits per page edit (a drag can make several)
        self._steps_redo: List[int] = []
        self._transfer_steps: List[int] = []
        self.timeline_path: Optional[str] = None
        self._source_voices: List[Tuple[str, str]] = []   # (label, 'truvoice:...' / 'tts3000:...')
        self._source_voices_asked = False
        body.columnconfigure(0, weight=1)
        body.rowconfigure(3, weight=1)
        # ---- voice and variant
        top = FlowRow(body, gap=14)
        top.grid(row=0, column=0, sticky='ew', pady=(0, 6))
        self.voice = top.add(VoiceChooser(top, self.app, 'Voice:', 'The voice that speaks the line. Microsoft voices '
                                          '(Sam, Mary, Mike or a voice you made; open voices first) get an exact '
                                          'timeline from the original engine. TruVoice and TTS3000 voices (listed after '
                                          'them when their engines are found) are edited on the engine\'s own '
                                          'recording: VoiceForge measures its words, sounds and pitch, and changed '
                                          'sounds are re-timed and re-pitched from that recording.',
                                          follow_current=False, on_change=self._voice_changed, width=26,
                                          extra=self._extra_voices))
        vf = top.add(ttk.Frame(top))
        ttk.Label(vf, text='Variant:').pack(side='left', padx=(0, 6))
        self.variant_var = tk.StringVar(value='(none)')
        self.variant_box = combo(vf, self.variant_var, ['(none)'], 'An effect variant of the voice (Whisper, Hall, '
                                 'RoboSoft...) to speak the line with; (none) = the plain voice. Microsoft voices '
                                 'only.', width=20)
        self.variant_box.pack(side='left')
        self.variant_box.bind('<<ComboboxSelected>>', lambda e: self._voice_changed(self.voice.ref))
        # Long sounds sits with Voice and Variant (how the line is rendered), so the toolbar keeps to one line on a
        # 1024 px window (round 4, item 9)
        lf = top.add(ttk.Frame(top))
        ttk.Label(lf, text='Long sounds:').pack(side='left', padx=(0, 4))
        self.long_var = tk.StringVar(value='loop')
        lb = combo(lf, self.long_var, list(LONG_PHONES), 'How a sound stretched beyond what one recorded unit can hold '
                   '(about 3 times its length) is played. loop (recommended): replay the unit, so the sound gets the '
                   'length you asked for; clip: play it once, so very long sounds come out shorter. Shorter sounds '
                   'and ordinary stretches are the same either way. Microsoft voices only: TruVoice and TTS3000 sounds '
                   'always get the length you ask for.', width=6)
        lb.pack(side='left')
        lb.bind('<<ComboboxSelected>>', lambda e: (self._update_controls(), self._edited_render_only()))
        self.long_box = lb
        # how smoothly a long sound loops (round 4, item 8): stored with the line; on a 1024 px window it goes to a
        # second line under Voice and Variant
        d = _param('smoothness')
        self.smooth = top.add(ParamSlider(
            top, d['label'], float(d['min']), float(d['max']), float(d['default']), 1.0, label_width=10,
            help='How a sound stretched beyond what one recorded unit can hold is held when Long sounds is loop. 0: '
                 'the unit is replayed whole, so a long "o" comes out as "o-o-o" (the old loop, kept as an effect). '
                 'Higher: the sound is played once, walking back and forth over the steadiest part of the recording '
                 'with the tone and loudness blended, so there is no join to hear. Low numbers keep more of the '
                 'sound\'s own movement; high numbers hold a shorter, steadier part. 25 to 50 sound the most natural. '
                 'Saved with the line. Microsoft voices only.',
            on_change=self._smoothness_changed))
        # ---- text
        tf = ttk.Frame(body)
        tf.grid(row=1, column=0, sticky='ew', pady=(0, 6))
        tf.columnconfigure(0, weight=1)
        self.text = TextPanel(tf, self.app, height=2, readonly=False, width=30,
                              tooltip='The line to speak. SAPI tags such as \\Pau=300\\ or \\Emp\\ work too. Press '
                                      'Make timeline (Ctrl+Enter) to get its exact timeline from the engine.')
        self.text.grid(row=0, column=0, sticky='ew')
        self.text.text.insert('1.0', DEFAULT_TEXT)
        self.text.text.bind('<Control-Return>', lambda e: (self.make_timeline(), 'break')[1])
        self.make_btn = button(tf, 'Make timeline', self.make_timeline, 'Ask the engine how this voice says the line and '
                               'show it as an editable timeline (about a second). Ctrl+Enter in the text does the '
                               'same.', style='Accent.TButton')
        self.make_btn.grid(row=0, column=1, sticky='n', padx=(8, 0))
        # ---- toolbar
        bar = FlowRow(body, gap=4)
        bar.grid(row=2, column=0, sticky='ew', pady=(0, 4))
        self.play_btn = bar.add(button(bar, '▶ Play', self.play, 'Render the edited line (exact) and play it. Space on '
                                       'the timeline does the same.', style='Accent.TButton'))
        bar.add(button(bar, '■', self.stop, 'Stop playback.', width=3))
        self.orig_btn = bar.add(button(bar, '▶ Original', self.play_original, 'Play the line as the engine said it, '
                                       'without your edits, to compare.'))
        self.undo_btn = bar.add(button(bar, '↶ Undo', self.undo, 'Undo the last edit (Ctrl+Z). The timeline keeps the '
                                       'last 50 edits.'), gap=14)
        self.redo_btn = bar.add(button(bar, '↷ Redo', self.redo, 'Redo the edit you undid (Ctrl+Y).'))
        bar.add(button(bar, '−', lambda: self.canvas.zoom(0.67), 'Zoom out (Ctrl + mouse wheel on the timeline).',
                       width=3), gap=14)
        bar.add(button(bar, 'Fit', lambda: self.canvas.fit_view(), 'Fit the whole line into the view.', width=4))
        bar.add(button(bar, '+', lambda: self.canvas.zoom(1.5), 'Zoom in to see and drag single sounds.', width=3))
        # ---- canvas
        cf = ttk.Frame(body)
        cf.grid(row=3, column=0, sticky='nsew')
        cf.columnconfigure(0, weight=1)
        cf.rowconfigure(0, weight=1)
        self.canvas = TimelineCanvas(cf, self)
        self.canvas.grid(row=0, column=0, sticky='nsew')
        self.hbar = ttk.Scrollbar(cf, orient='horizontal', command=self._xview)
        self.hbar.grid(row=1, column=0, sticky='ew')
        self.canvas.configure(xscrollcommand=self.hbar.set)
        self.info_label = wrap_label(ttk.Label(body, text='', style='Small.TLabel'))
        self.info_label.grid(row=4, column=0, sticky='ew', pady=(2, 6))
        self._info_tip = ''
        tip(self.info_label, lambda: self._info_tip)
        self.viewport.squeeze = lambda: self.canvas.ls * (TIMELINE_LINES - TIMELINE_MIN_LINES)
        # ---- tabs
        nb = ttk.Notebook(body)
        nb.grid(row=5, column=0, sticky='ew')
        self.notebook = nb
        self._build_word_tab(nb)
        self._build_transfer_tab(nb)
        self._build_export_tab(nb)
        self._build_agent_tab(nb)
        fit_notebook(nb)                         # the tall Export tab must not push the word controls down
        tip_tabs(nb, {self.tab_word: 'Change the selected word (or the whole line): pitch, length, volume, emphasis, '
                                     'pauses before or after it.',
                      self.tab_transfer: '"Say it like I said it": record or load yourself saying the line; the voice '
                                         'copies your timing and melody.',
                      self.tab_export: 'Export the sound (WAV), a lip-sync file for MS Agent (LWV), the timeline itself, '
                                       'or the closest SAPI-tagged text for live use.',
                      self.tab_agent: 'Make an MS Agent character (Merlin, Genie, Peedy...) say the edited line, with '
                                      'lip-sync.'})
        r = self.app.root
        r.bind('<Control-z>', self._key_undo, add='+')
        r.bind('<Control-y>', self._key_redo, add='+')
        r.bind('<Control-Z>', self._key_redo, add='+')
        self._update_controls()

    def _build_word_tab(self, nb: ttk.Notebook) -> None:
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text='Selected word')
        self.tab_word = f
        f.columnconfigure(0, weight=1)
        self.sel_label = wrap_label(ttk.Label(f, text='', style='Sub.TLabel'))
        self.sel_label.grid(row=0, column=0, columnspan=2, sticky='ew')
        # "Apply to" and the Reset buttons share a row, so the whole tab fits under the timeline on a 1024 x 700
        # window (round 4, item 9)
        rb = FlowRow(f, gap=6)
        rb.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(2, 4))
        sc = rb.add(ttk.Frame(rb))
        ttk.Label(sc, text='Apply to:').pack(side='left', padx=(0, 6))
        self.scope = tk.StringVar(value='word')
        radio(sc, 'the selected word', self.scope, 'word', 'Pitch, length, volume and pauses change only the word '
              'selected on the timeline.').pack(side='left', padx=(0, 8))
        radio(sc, 'the whole line', self.scope, 'line', 'Pitch, length, volume and pauses change the whole line (pauses go '
              'before the first or after the last word).').pack(side='left')
        self.reset_word_btn = rb.add(button(rb, 'Reset word', self.reset_word, 'Give the selected word back the engine\'s '
                                            'timing, pitch and volume (undoable).', style='Compact.TButton'), gap=18)
        self.reset_all_btn = rb.add(button(rb, 'Reset everything', self.reset_all, 'Undo every edit at once: back to the '
                                           'line exactly as the engine said it (itself undoable).',
                                           style='Compact.TButton'))
        P = _T().PARAMS
        rows: List[Tuple[str, ParamSlider, List[Tuple[str, Callable[[], None], str]]]] = []

        def slider(key: str, label: str, default: float, step: float, unit: str, help_: str,
                   example: str = '') -> ParamSlider:
            d = P[key]
            return ParamSlider(f, label, float(d['min']), float(d['max']), default, step, unit, help_,
                               ext=_ext(d), example=example, label_width=12)
        self.s_pitch = slider('word_pitch', 'Pitch', 1.0, 0.01, '×', 'Multiply the pitch of the selected word or line '
                              'by this when you press Apply', '1.25 = about 4 semitones up; 0.8 = down')
        rows.append(('pitch', self.s_pitch, [('Apply', self.apply_pitch, 'Multiply the pitch by the value on the left '
                                              '(the slider then returns to 1).')]))
        self.s_stretch = slider('stretch', 'Length', 1.0, 0.01, '×', 'Make the selected word or line longer (>1) or '
                                'shorter (<1) when you press Apply', '2 = twice as long; you can also drag a word\'s '
                                'right edge on the timeline')
        rows.append(('stretch', self.s_stretch, [('Apply', self.apply_stretch, 'Stretch by the value on the left (the '
                                                  'slider then returns to 1).')]))
        self.s_volume = slider('volume', 'Volume', 1.0, 0.01, '×', 'Multiply the loudness of the selected word or line '
                               'when you press Apply', '1.5 = louder, 0.5 = softer; very loud words can clip')
        rows.append(('volume', self.s_volume, [('Apply', self.apply_volume, 'Change the loudness by the value on the left '
                                                '(the slider then returns to 1).')]))
        self.s_emph = slider('emphasis', 'Emphasis', 1.0, 0.05, '', P['emphasis']['help'].rstrip('.'),
                             '1 = exactly what the engine does for \\Emp\\; 0 removes it')
        rows.append(('emphasis', self.s_emph, [('Apply', self.apply_emphasis, 'Stress the selected word by this amount '
                                                '(engine-exact when the original engine is available).')]))
        self.s_pause = slider('pause', 'Pause', 0.3, 0.05, 's', 'Length of the silence to insert next to the selected '
                              'word (or at the start or end of the line)', '0.3 s is a comma-like breath')
        rows.append(('pause', self.s_pause, [('Before', lambda: self.insert_pause(True), 'Insert the pause before the '
                                              'selected word.'),
                                             ('After', lambda: self.insert_pause(False), 'Insert the pause after the '
                                              'selected word.')]))
        self.word_buttons: List[ttk.Button] = []
        for r, (_k, s, btns) in enumerate(rows, start=2):
            s.grid(row=r, column=0, sticky='ew', pady=1)
            bf = ttk.Frame(f)
            bf.grid(row=r, column=1, sticky='w', padx=(6, 0))
            for text, cmd, tt in btns:
                b = button(bf, text, cmd, tt, width=7, style='Compact.TButton')
                b.pack(side='left', padx=(0, 3))
                self.word_buttons.append(b)
        self.emph_btn = self.word_buttons[3]

    def _build_transfer_tab(self, nb: ttk.Notebook) -> None:
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text='Say it like I said it')
        self.tab_transfer = f
        f.columnconfigure(0, weight=1)
        wrap_label(ttk.Label(f, text='Say the line yourself, the way you want it said. The voice takes over your '
                                     'timing and melody (prosody transfer); its own sound stays.', style='Sub.TLabel')
                   ).grid(row=0, column=0, columnspan=2, sticky='ew')
        bar = FlowRow(f, gap=4)
        bar.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(6, 4))
        self.rec_btn = bar.add(button(bar, '● Record my line…', self.record_line,
                                      'Record yourself saying the line with '
                                      'the microphone, then copy your timing and melody onto the voice.',
                                      style='Accent.TButton'))
        self.load_rec_btn = bar.add(button(bar, 'Load a WAV…', self.load_recording, 'Use a WAV file of someone saying '
                                           'exactly this line (any sample rate, mono or stereo).'))
        self.my_rec_btn = bar.add(button(bar, '▶ My recording', self.play_recording, 'Play the recording the transfer '
                                         'used.'))
        self.reapply_btn = bar.add(button(bar, 'Apply again', self.reapply_transfer, 'Run the transfer again with the '
                                          'settings below (same recording), for example after changing the intonation.'))
        TP = self._transfer_params()
        of = FlowRow(f, gap=12)
        of.grid(row=2, column=0, columnspan=2, sticky='ew', pady=(2, 2))
        inf = of.add(ttk.Frame(of))
        ttk.Label(inf, text='Intonation:').pack(side='left', padx=(0, 4))
        self.tr_pitch = tk.StringVar(value=TP['pitch']['default'])
        combo(inf, self.tr_pitch, TP['pitch']['choices'], TP['pitch']['help'], width=9).pack(side='left')
        self.tr_timing = tk.BooleanVar(value=bool(TP['timing']['default']))
        of.add(check(of, 'copy timing', self.tr_timing, TP['timing']['help']))
        self.tr_volume = tk.BooleanVar(value=bool(TP['volume']['default']))
        of.add(check(of, 'copy loudness', self.tr_volume, TP['volume']['help']))
        self.tr_edges = tk.BooleanVar(value=bool(TP['keep_edges']['default']))
        of.add(check(of, 'keep edge pauses', self.tr_edges, TP['keep_edges']['help']))
        d = TP['pitch_range']
        self.tr_range = ParamSlider(f, 'Melody range', float(d['min']), float(d['max']), float(d['default']), 0.05,
                                    d.get('unit', ''), d['help'].rstrip('.'), ext=_ext(d), label_width=12)
        self.tr_range.grid(row=3, column=0, columnspan=2, sticky='ew')
        d = TP['smooth_ms']
        self.tr_smooth = ParamSlider(f, 'Smoothing', float(d['min']), float(d['max']), float(d['default']), 1.0,
                                     d.get('unit', ''), d['help'].rstrip('.'), label_width=12)
        self.tr_smooth.grid(row=4, column=0, columnspan=2, sticky='ew')
        self.tr_notes = TextPanel(f, self.app, height=3, width=30, tooltip='What the transfer found: how well your '
                                  'recording lined up with the voice, and warnings (no voiced speech, a different '
                                  'sentence...).')
        self.tr_notes.grid(row=5, column=0, columnspan=2, sticky='ew', pady=(4, 0))
        self.tr_notes.set('Tip: speak clearly, at the distance you would use on the phone, and leave a little silence '
                          'at both ends. Your exact words matter: say exactly the line above.', 'muted')

    def _build_export_tab(self, nb: ttk.Notebook) -> None:
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text='Export')
        self.tab_export = f
        f.columnconfigure(0, weight=1)
        bar = FlowRow(f, gap=4)
        bar.grid(row=0, column=0, sticky='ew')
        self.wav_btn = bar.add(button(bar, 'Export WAV…', self.export_wav, 'Save the edited line as a WAV file (exact '
                                      'render, the voice\'s own sample rate).', style='Accent.TButton'))
        self.lwv_btn = bar.add(button(bar, 'Export LWV…', self.export_lwv, 'Save a lip-sync sound file (.lwv) for MS '
                                      'Agent: the sound plus the exact phone and word timing, so a character\'s mouth '
                                      'and word balloon follow it. Script: Speak "text", "file.lwv".'))
        self.save_btn = bar.add(button(bar, 'Save timeline…', self.save_timeline, 'Save the timeline with all its edits '
                                       '(JSON, Ctrl+S) to come back to it later.'), gap=14)
        bar.add(button(bar, 'Open timeline…', self.open_timeline, 'Open a timeline saved earlier (Ctrl+O).'))
        ttk.Label(f, text='Tagged text for live use', style='Section.TLabel').grid(row=1, column=0, sticky='w',
                                                                                    pady=(10, 2))
        TG = self._tag_params()
        of = FlowRow(f, gap=10)
        of.grid(row=2, column=0, sticky='ew')
        pf = of.add(ttk.Frame(of))
        ttk.Label(pf, text='Pitch tags:').pack(side='left', padx=(0, 4))
        self.tag_pitch = tk.StringVar(value=TG['pitch']['default'])
        pc = combo(pf, self.tag_pitch, TG['pitch']['choices'], TG['pitch']['help'], width=9)
        pc.pack(side='left')
        pc.bind('<<ComboboxSelected>>', lambda e: self.update_tags())
        self.tag_opts: Dict[str, tk.BooleanVar] = {}
        for key, label in (('speed', 'speed'), ('pauses', 'pauses'), ('emphasis', 'emphasis'), ('volume', 'volume')):
            v = tk.BooleanVar(value=bool(TG[key]['default']))
            self.tag_opts[key] = v
            of.add(check(of, label, v, TG[key]['help'], command=self.update_tags))
        self.tags = TextPanel(f, self.app, height=3, width=30, mono=True, tooltip='The line with SAPI 4 tags (\\Spd\\, '
                              '\\Pau\\, \\Pit\\, \\Emp\\, \\Vol\\) that comes closest to your edits when a program '
                              'speaks it live with the installed voice (MS Agent Speak, Double Agent...).')
        self.tags.grid(row=3, column=0, sticky='ew', pady=(4, 4))
        bar2 = FlowRow(f, gap=4)
        bar2.grid(row=4, column=0, sticky='ew')
        self.copy_tags_btn = bar2.add(button(bar2, 'Copy tagged text', self.copy_tags, 'Copy the tagged text to the '
                                             'clipboard.'))
        self.measure_btn = bar2.add(button(bar2, 'Measure how close', self.measure_tags, 'Let the original engine speak '
                                           'the tagged text and compare it with your edit word by word (two engine '
                                           'renders, a few seconds).'))
        self.tag_note = wrap_label(ttk.Label(f, text=EXACTNESS_NOTE, style='Small.TLabel'))
        self.tag_note.grid(row=5, column=0, sticky='ew', pady=(4, 0))
        self.measure_label = wrap_label(ttk.Label(f, text='', style='Sub.TLabel'))
        self.measure_label.grid(row=6, column=0, sticky='ew', pady=(2, 0))

    def _build_agent_tab(self, nb: ttk.Notebook) -> None:
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text='MS Agent')
        self.tab_agent = f
        f.columnconfigure(0, weight=1)
        row = FlowRow(f, gap=12)
        row.grid(row=0, column=0, sticky='ew')
        cf = row.add(ttk.Frame(row))
        ttk.Label(cf, text='Character:').pack(side='left', padx=(0, 4))
        self.char_var = tk.StringVar(value='Merlin')
        self.char_box = combo(cf, self.char_var, [], 'The MS Agent character that speaks (from the Agent characters '
                              'folder: Merlin, Genie, Peedy, Robby...).', width=14)
        self.char_box.pack(side='left')
        self.agent_mode = tk.StringVar(value='lwv')
        row.add(radio(row, 'exact sound (LWV, lip-sync)', self.agent_mode, 'lwv', 'The character plays the exact render '
                      'of your edited line from an LWV file, with its mouth following the phones. Works with any voice, '
                      'installed or not.'))
        self.live_radio = row.add(radio(row, 'live voice + tags', self.agent_mode, 'live', 'The character speaks the '
                                        'tagged text with the installed voice itself (as an Agent app would). Needs the '
                                        'voice installed (Sam, Mary and Mike are); only as exact as the tags (see '
                                        'Export). Microsoft voices only.'))
        bar = FlowRow(f, gap=4)
        bar.grid(row=1, column=0, sticky='ew', pady=(6, 4))
        self.agent_btn = bar.add(button(bar, 'Speak in MS Agent', self.speak_in_agent, 'Show the character and make it '
                                        'say the line (it takes as long as the line plus about 3 s; the character hides '
                                        'again afterwards).', style='Accent.TButton'))
        bar.add(button(bar, 'Refresh', self.refresh_agent, 'Look for MS Agent and its characters again.'))
        self.agent_label = wrap_label(ttk.Label(f, text='', style='Sub.TLabel'))
        self.agent_label.grid(row=2, column=0, sticky='ew')

    @staticmethod
    def _transfer_params() -> dict:
        from ...perform import transfer
        return transfer.PARAMS

    @staticmethod
    def _tag_params() -> dict:
        from ...perform import tags
        return tags.PARAMS

    # ------------------------------------------------------------------ page hooks
    def on_show(self) -> None:
        if not self._agent_checked:
            self.refresh_agent()
        if not self._source_voices_asked:
            self.load_source_voices()
        self._refresh_variants()
        self.canvas.schedule_redraw()

    def load_source_voices(self) -> None:
        """List the TruVoice and TTS3000 voices in the voice box (a worker: their backends load on first use)."""
        self._source_voices_asked = True

        def work(job):
            from .effects import load_voice_lists
            return load_voice_lists()

        def done(res: Dict[str, Any]) -> None:
            self._source_voices = [('TruVoice: %s' % (v.get('label') or v['id']), 'truvoice:%s' % v['id'])
                                   for v in res.get('truvoice') or []]
            self._source_voices += [('TTS3000: %s' % (v.get('label') or v['id']), 'tts3000:%s' % v['id'])
                                    for v in res.get('tts3000') or []]
            self.voice.refresh()
        self.app.run_job('listing the TruVoice and TTS3000 voices', work, done, on_error=lambda job: None,
                         cancellable=False)

    def _extra_voices(self) -> List[Tuple[str, str]]:
        """The TruVoice / TTS3000 entries of the voice box, plus the voice of an open L&H timeline when its
        engine was not listed."""
        out = list(getattr(self, '_source_voices', []))
        tl = getattr(self, 'tl', None)
        if is_source(tl):
            ref = '%s:%s' % (tl.voice.kind, tl.voice.value)
            if ref not in [r for _, r in out]:
                out.append((tl.voice.name, ref))
        return out

    def on_theme(self) -> None:
        self.canvas.redraw()

    def on_extreme(self, on: bool) -> None:
        self.canvas.redraw()
        self._update_controls()

    def open_shortcut(self) -> None:
        self.open_timeline()

    def save_shortcut(self) -> None:
        self.save_timeline()

    def unsaved_names(self) -> List[str]:
        if self.tl is not None and self.tl.history and self.gen != self.saved_gen:
            words = strip_tags(self.tl.text)
            return ['Speech editor: "%s"' % (words[:30] + ('…' if len(words) > 30 else ''))]
        return []

    def empty_message(self) -> str:
        return ('Type a line above, choose a voice and press Make timeline.\nThe words, sounds and pitch curve appear '
                'here, ready to drag.')

    # ------------------------------------------------------------------ state helpers
    def hz_limits(self) -> Tuple[float, float]:
        return HZ_LIMITS_EXTREME if limits.extreme() else HZ_LIMITS

    def stretch_limits(self) -> Tuple[float, float]:
        d = _param('stretch')
        return _ext(d) if limits.extreme() else (float(d['min']), float(d['max']))

    def rendered_now(self) -> Optional[dict]:
        """The last render when it is of this version of the timeline with the current Long sounds mode."""
        r = self.rendered
        if r is None or r['gen'] != self.gen:
            return None
        if r.get('choice') not in (None, long_phones_for(None, self.long_var.get())):
            return None
        if r.get('smooth') is not None and r.get('smooth') != self._smoothness_now():
            return None
        return r

    def current_spans(self) -> List[Tuple[int, int]]:
        """Phone spans in samples: exact from the last render of this version, else computed."""
        r = self.rendered_now()
        if r is not None:
            return r['spans']
        if self._spans_cache[0] != self.gen:
            try:
                spans = self.tl.phone_spans()
            except VoiceForgeError:
                pos, spans = 0, []
                for p in self.tl.phones:
                    n = int(p.dur * self.tl.sample_rate)
                    spans.append((pos, pos + n))
                    pos += n
            self._spans_cache = (self.gen, spans)
        return self._spans_cache[1]

    def _groups(self) -> List[dict]:
        if self.tl is None:
            return []
        return word_groups(word_spans_from(self.tl, self.current_spans()))

    def _group_of(self, word: Optional[int]) -> Optional[dict]:
        if word is None:
            return None
        return next((g for g in self._groups() if word in g['words']), None)

    def _voice_arg(self, ref: str) -> Any:
        src = source_ref(ref)
        if src is not None:                            # TruVoice / TTS3000: perform.source
            from ...perform.source import SourceVoice
            label = next((lab for lab, r in self._extra_voices() if r == ref), '')
            return SourceVoice(src[0], src[1], label)
        if ref.startswith('stock:'):
            return ref.split(':', 1)[1]
        return self.app.session.get(ref).speak_source()

    def _voice_label(self) -> str:
        tl = self.tl
        v = getattr(tl, 'voice', None) if tl is not None else None
        return v.name if v is not None else (tl.voice_ref.get('name', '?') if tl is not None else '')

    def _variant(self) -> Optional[str]:
        v = self.variant_var.get()
        if source_ref(self.voice.ref) is not None:
            return None                                # Microsoft voices only
        return None if not v or v == '(none)' else v

    def _refresh_variants(self) -> None:
        names = ['(none)']
        ref = self.voice.ref
        if ref and source_ref(ref) is None:
            try:
                v = self.app.session.voice_obj(ref)
                names += [d.get('mode_name') for d in (getattr(v, 'variants', None) or []) if d.get('mode_name')]
            except Exception as e:                       # noqa: BLE001 - the pack may be missing
                log.debug('variants of %s: %s', ref, e)
        self.variant_box.configure(values=names)
        if self.variant_var.get() not in names:
            self.variant_var.set('(none)')
        self.variant_box.state(['disabled'] if source_ref(ref) is not None else ['!disabled'])

    def _voice_changed(self, ref: Optional[str]) -> None:
        self._refresh_variants()
        if self.tl is None or not ref:
            self._update_controls()
            return
        if not self.tl.history:
            self.make_timeline()
        else:
            self.app.set_status('Voice changed: press Make timeline to speak the line with it (this replaces your edits).')

    def _xview(self, *args) -> None:
        self.canvas.xview(*args)
        self.canvas.draw_axis()

    # ------------------------------------------------------------------ timeline lifecycle
    def make_timeline(self, confirm: bool = True) -> None:
        text = self.text.get().strip()
        if not strip_tags(text):
            self.app.show_error('Type the line to speak first.')
            return
        ref = self.voice.ref
        if not ref:
            self.app.show_error('Choose a voice first.')
            return
        if confirm and self.tl is not None and self.tl.history and self.gen != self.saved_gen:
            if not self.app.ask_yes_no('Replace the timeline', 'Making a new timeline replaces your edits of the current '
                                       'one. Continue?'):
                return
        try:
            voice_arg = self._voice_arg(ref)
        except VoiceForgeError as e:
            self.app.show_exception(e, 'choosing the voice')
            return
        variant = self._variant()

        def work(job):
            job.progress(None, 'asking the engine how the voice says it')
            tl = new_timeline(voice_arg, text, variant)
            job.check()
            snap = snapshot(tl)
            pcm, sr = snap.render(long_phones='clip')
            return tl, pcm, sr, snap.phone_spans()

        def done(res) -> None:
            tl, pcm, sr, spans = res
            tl.smoothness = float(self.smooth.value)
            self.set_timeline(tl, original=(pcm, sr), spans=spans)
            self.app.set_status('Timeline ready: %d words, %.2f s. Drag words, sounds and pitch points to edit.'
                                % (len(tl.words), len(pcm) / float(sr)))
        self.app.run_job('making the timeline', work, done, busy=[self.make_btn])

    def set_timeline(self, tl: Any, original: Optional[Tuple[np.ndarray, int]] = None,
                     spans: Optional[List[Tuple[int, int]]] = None, saved: bool = True, keep_view: bool = False,
                     steps: Optional[int] = None) -> None:
        """Show ``tl`` (a new timeline). ``original``: the unedited render; ``spans``: exact spans of
        ``original`` when ``tl`` is unedited. ``steps``: ``tl`` continues the current timeline's undo
        history with this many more library edits (one page step); else the undo history starts anew."""
        if steps is not None:
            if steps > 0:
                self._steps_undo.append(int(steps))
            self._steps_redo = []
        else:
            self._steps_undo, self._steps_redo = [], []
        self.tl = tl
        self.gen += 1
        if saved:
            self.saved_gen = self.gen
        self._spans_cache = (-1, [])
        self.rendered = None
        if original is not None:
            self.original = original
            if spans is not None and not tl.history:
                self.rendered = {'gen': self.gen, 'pcm': np.asarray(original[0], np.int16), 'sr': int(original[1]),
                                 'spans': list(spans), 'mode': 'clip', 'tl': snapshot(tl)}
        if self.selected is not None and self.selected >= len(tl.words):
            self.selected = None
        if not keep_view:
            self.canvas.fit = True
            try:
                self.canvas.xview_moveto(0.0)
            except tk.TclError:
                pass
        self.canvas.redraw()
        self._update_controls()
        self.update_tags()
        self.app.update_title()
        if self.rendered is None:
            self.request_render(0)

    def _edited(self, label: str) -> None:
        self.gen += 1
        self.measure_label.configure(text='')
        self.canvas.redraw()
        self._update_controls()
        self.request_render()
        self.app.set_status('%s. Ctrl+Z undoes it.' % (label[0].upper() + label[1:]))
        self.app.update_title()

    def _edited_render_only(self) -> None:
        """A render setting changed: the same timeline sounds different."""
        if self.tl is None:
            return
        self.rendered = None
        self.request_render(0)

    def _smoothness_changed(self, value: float) -> None:
        """The Smoothness slider moved: the line keeps the value (it is saved with it) and plays again."""
        if self.tl is not None and not is_source(self.tl):
            self.tl.smoothness = float(value)
            self._edited_render_only()

    def _smoothness_now(self) -> Optional[float]:
        """The smoothness a render of the current timeline must have been made with (None: it does not matter,
        because nothing loops: Long sounds is clip, or a TruVoice / TTS3000 line)."""
        if self.tl is None or is_source(self.tl) or long_phones_for(None, self.long_var.get()) != 'loop':
            return None
        return float(getattr(self.tl, 'smoothness', 0.0))

    def apply_edit(self, label: str, fn: Callable[[Any], Any]) -> bool:
        """Run ``fn(timeline)`` as one undoable edit and refresh everything. An edit that fails half-way
        is rolled back, so the timeline never keeps a broken phone."""
        tl = self.tl
        if tl is None:
            self.app.set_status('Make a timeline first.')
            return False
        before = len(tl.history)
        try:
            fn(tl)
        except Exception as e:                           # noqa: BLE001 - shown to the user, timeline restored
            while len(tl.history) > before and tl.undo():
                redo = getattr(tl, '_redo', None)
                if isinstance(redo, list) and redo:
                    redo.pop()                           # the half-made edit must not come back with Redo
            self.app.show_exception(e, label)
            self.canvas.redraw()
            return False
        n = len(tl.history) - before
        if n > 0:
            self._steps_undo.append(n)
            self._steps_redo = []
        self._edited(label)
        return True

    # ------------------------------------------------------------------ selection
    def select_word(self, word: Optional[int]) -> None:
        if self.tl is None or word is None or not 0 <= int(word) < len(self.tl.words):
            self.selected = None
        else:
            g = self._group_of(int(word))
            self.selected = g['main'] if g else int(word)
        self.canvas.redraw()
        self._update_controls()

    def select_next(self, step: int) -> None:
        groups = self._groups()
        if not groups:
            return
        mains = [g['main'] for g in groups]
        if self.selected not in mains:
            i = 0 if step > 0 else len(mains) - 1
        else:
            i = max(0, min(len(mains) - 1, mains.index(self.selected) + step))
        self.select_word(mains[i])

    def _selection_text(self) -> str:
        tl = self.tl
        if tl is None:
            return 'No timeline yet.'
        g = self._group_of(self.selected)
        if g is None:
            return 'No word selected: click a word on the timeline (or use the whole line).'
        sr = float(tl.sample_rate)
        idx = [i for i in g['phones'] if tl.phones[i].unit and tl.phones[i].f0]
        f0 = 0.0
        if idx:
            num = sum(tl.phones[i].dur * float(np.mean(np.log(np.maximum(tl.phones[i].f0, 1)))) for i in idx)
            den = sum(tl.phones[i].dur for i in idx)
            f0 = math.exp(num / den) if den > 0 else 0.0
        marks: Dict[str, Any] = {}
        for w in g['words']:
            marks.update(tl.word_marks.get(w, {}))
        extra = []
        if marks.get('emphasis') is not None:
            extra.append('emphasis %.2g' % marks['emphasis'])
        if marks.get('volume') is not None and abs(marks['volume'] - 1) > 1e-3:
            extra.append('volume ×%.2f' % marks['volume'])
        joined = ' (the engine says "%s" as one word)' % g['text'] if len(g['words']) > 1 else ''
        return ('Selected: "%s"%s · %.2f–%.2f s · %d Hz average%s' %
                (g['text'], joined, g['start'] / sr, g['end'] / sr, round(f0),
                 (' · ' + ', '.join(extra)) if extra else ''))

    # ------------------------------------------------------------------ edits
    def _scope_word(self) -> Optional[int]:
        """The word an inspector edit goes to; None = the whole line; -1 = nothing selected (message shown)."""
        if self.scope.get() == 'line':
            return None
        g = self._group_of(self.selected)
        if g is None:
            self.app.set_status('Select a word on the timeline first (or choose "the whole line").')
            return -1
        return g['main']

    @staticmethod
    def _finite(v: float, lo: float = 0.0, strict: bool = True) -> bool:
        return math.isfinite(v) and (v > lo if strict else v >= lo)

    def apply_pitch(self) -> None:
        f = float(self.s_pitch.value)
        w = self._scope_word()
        if w == -1 or self.tl is None:
            return
        if not self._finite(f):
            self.app.show_error('The pitch factor must be a positive number.')
            return
        if w is None:
            ok = self.apply_edit('pitch of the line ×%.2f' % f,
                                 lambda tl: tl.set_pitch_curve([(0.0, f), (max(tl.duration, 0.01), f)], start=0.0,
                                                               end=tl.duration + 1.0, mode='factor'))
        else:
            ok = self.apply_edit('pitch of "%s" ×%.2f' % (self.tl.words[w].text, f),
                                 lambda tl: tl.set_word_pitch(w, factor=f))
        if ok:
            self.s_pitch.set(1.0)

    def apply_stretch(self) -> None:
        f = float(self.s_stretch.value)
        w = self._scope_word()
        if w == -1 or self.tl is None:
            return
        if not self._finite(f):
            self.app.show_error('The length factor must be a positive number.')
            return
        if w is None:
            ok = self.apply_edit('length of the line ×%.2f' % f, lambda tl: tl.stretch(f))
        else:
            ok = self.apply_edit('length of "%s" ×%.2f' % (self.tl.words[w].text, f), lambda tl: tl.stretch(f, word=w))
        if ok:
            self.s_stretch.set(1.0)

    def apply_volume(self) -> None:
        f = float(self.s_volume.value)
        w = self._scope_word()
        if w == -1 or self.tl is None:
            return
        if not self._finite(f, strict=False):
            self.app.show_error('The volume factor must be 0 or more.')
            return
        if w is None:
            ok = self.apply_edit('volume of the line ×%.2f' % f, lambda tl: tl.set_volume(f))
        else:
            ok = self.apply_edit('volume of "%s" ×%.2f' % (self.tl.words[w].text, f),
                                 lambda tl: tl.set_volume(f, word=w))
        if ok:
            self.s_volume.set(1.0)

    def apply_emphasis(self) -> None:
        amount = float(self.s_emph.value)
        if self.tl is None:
            self.app.set_status('Make a timeline first.')
            return
        g = self._group_of(self.selected)
        if g is None:
            self.app.set_status('Select the word to emphasize on the timeline first.')
            return
        if not self._finite(amount, strict=False):
            self.app.show_error('The emphasis must be 0 or more.')
            return
        w, text = g['main'], g['text']
        work_tl = self.tl.copy()                       # engine emphasis renders once: do it in a worker
        gen = self.gen

        def work(job):
            job.progress(None, 'asking the engine how it stresses "%s"' % text)
            used = work_tl.set_emphasis(w, amount)
            return used

        def done(used) -> None:
            if self.gen != gen or self.tl is None:
                self.app.set_status('The timeline changed meanwhile; apply the emphasis again.')
                return
            n = len(work_tl.history) - len(self.tl.history)
            self.tl = work_tl
            if n > 0:
                self._steps_undo.append(n)
                self._steps_redo = []
            how = ('exactly as the engine does' if used == 'engine' else 'with the emphasis model (+3 semitones)'
                   if is_source(work_tl) else 'with the offline model (+3 semitones)')
            self._edited('emphasis %.2g on "%s" (%s)' % (amount, text, how))
        self.app.run_job('emphasizing "%s"' % text, work, done, busy=[self.emph_btn])

    def insert_pause(self, before: bool) -> None:
        secs = float(self.s_pause.value)
        if self.tl is None:
            self.app.set_status('Make a timeline first.')
            return
        if not self._finite(secs, strict=False):
            self.app.show_error('The pause must be 0 s or more.')
            return
        w = self._scope_word()
        if w == -1:
            return
        if w is None:
            groups = self._groups()
            if not groups:
                return
            w = groups[0]['main'] if before else groups[-1]['main']
        text = self.tl.words[w].text
        if before:
            self.apply_edit('pause of %.2f s before "%s"' % (secs, text), lambda tl: tl.insert_pause(secs, before_word=w))
        else:
            self.apply_edit('pause of %.2f s after "%s"' % (secs, text), lambda tl: tl.insert_pause(secs, after_word=w))

    def reset_word(self) -> None:
        g = self._group_of(self.selected)
        if g is None:
            self.app.set_status('Select a word on the timeline first.')
            return
        self.apply_edit('reset "%s"' % g['text'], lambda tl: tl.reset(word=g['main']))

    def reset_all(self) -> None:
        if self.tl is not None and self.tl.history:
            self.apply_edit('reset everything', lambda tl: tl.reset())

    def stretch_phone(self, i: int, factor: float) -> None:
        tl = self.tl
        if tl is None or not 0 <= i < len(tl.phones) or not self._finite(factor):
            return
        p = tl.phones[i]
        if p.is_pause:
            new = max(0.0, float(p.dur) * factor)
            self.apply_edit('pause of %.0f ms' % (1000 * new), lambda t: t.set_phone(i, dur=new))
        else:
            self.apply_edit('sound %s ×%.2f' % (p.name, factor), lambda t: t.stretch(factor, phones=[i]))

    def set_point(self, i: int, k: int, hz: float, targets: Optional[Sequence[Tuple[int, int]]] = None) -> None:
        """Move pitch point ``k`` of phone ``i`` (and the ``targets`` that coincide with it) to ``hz``: one
        undo step."""
        tl = self.tl
        if tl is None or not 0 <= i < len(tl.phones) or not math.isfinite(hz):
            return
        lo, hi = self.hz_limits()
        hz = int(round(min(hi, max(lo, hz))))
        new: Dict[int, List[int]] = {}
        for pi, pk in (targets or [(i, k)]):
            if 0 <= pi < len(tl.phones) and 0 <= pk < len(tl.phones[pi].f0):
                f0 = new.setdefault(pi, [int(v) for v in tl.phones[pi].f0])
                f0[pk] = hz
        if not new:
            return

        def edit(t: Any) -> None:
            for pi, f0 in sorted(new.items()):
                t.set_phone(pi, f0=f0)
        self.apply_edit('pitch point of %s to %d Hz' % (tl.phones[i].name, hz), edit)

    def draw_curve(self, points: Sequence[Tuple[float, float]]) -> None:
        lo, hi = self.hz_limits()
        pts = [(float(t), float(min(hi, max(lo, h)))) for t, h in points if math.isfinite(t) and math.isfinite(h)]
        if len(pts) < 2:
            return
        self.apply_edit('drew a pitch curve over %.2f s' % (pts[-1][0] - pts[0][0]),
                        lambda tl: tl.set_pitch_curve(pts, mode='hz'))

    def undo(self) -> None:
        n = self._steps_undo.pop() if self._steps_undo else 1
        done = 0
        while self.tl is not None and done < n and self.tl.undo():
            done += 1
        if done:
            self._steps_redo.append(done)
            self._edited('undone')
        else:
            self.app.set_status('Nothing to undo.')

    def redo(self) -> None:
        n = self._steps_redo.pop() if self._steps_redo else 1
        done = 0
        while self.tl is not None and done < n and self.tl.redo():
            done += 1
        if done:
            self._steps_undo.append(done)
            self._edited('redone')
        else:
            self.app.set_status('Nothing to redo.')

    def _typing(self, e) -> bool:
        try:
            return e.widget.winfo_class() in ('Text', 'TEntry', 'Entry', 'TSpinbox', 'Spinbox', 'TCombobox')
        except (tk.TclError, AttributeError):
            return False

    def _key_undo(self, e) -> Optional[str]:
        if self.app.current_page != self.key or self._typing(e):
            return None
        self.undo()
        return 'break'

    def _key_redo(self, e) -> Optional[str]:
        if self.app.current_page != self.key or self._typing(e):
            return None
        self.redo()
        return 'break'

    def word_menu(self, x_root: int, y_root: int) -> None:
        g = self._group_of(self.selected)
        if g is None:
            return
        m = tk.Menu(self, tearoff=False)
        pause = float(self.s_pause.value)
        m.add_command(label='Play "%s"' % g['text'], command=self.play_word)
        m.add_separator()
        m.add_command(label='Insert a %.2f s pause before' % pause, command=lambda: self._menu_pause(True))
        m.add_command(label='Insert a %.2f s pause after' % pause, command=lambda: self._menu_pause(False))
        m.add_command(label='Emphasize (%.2g)' % float(self.s_emph.value), command=self.apply_emphasis)
        m.add_separator()
        m.add_command(label='Reset this word', command=self.reset_word)
        try:
            self.app.theme.recolor(m)
        except tk.TclError:
            pass
        try:
            m.tk_popup(x_root, y_root)
        finally:
            m.grab_release()

    def _menu_pause(self, before: bool) -> None:
        old = self.scope.get()
        self.scope.set('word')
        try:
            self.insert_pause(before)
        finally:
            self.scope.set(old)

    # ------------------------------------------------------------------ rendering
    def request_render(self, delay: int = 150) -> None:
        if self._render_after is not None:
            try:
                self.after_cancel(self._render_after)
            except tk.TclError:
                pass
        try:
            self._render_after = self.after(int(delay), self.render_now)
        except tk.TclError:
            self._render_after = None

    def render_now(self) -> None:
        """Render the current version in a worker (coalesced: one render at a time)."""
        if self._render_after is not None:
            try:
                self.after_cancel(self._render_after)
            except tk.TclError:
                pass
            self._render_after = None
        if self.tl is None:
            self._waiters = []
            return
        if self.rendered_now() is not None:
            self._call_waiters(self.rendered)
            return
        job = self._render_job
        if job is not None and job.status == 'running':
            self._render_again = True
            return
        gen = self.gen
        snap = snapshot(self.tl)
        choice = self.long_var.get()
        smooth = self._smoothness_now()

        def work(job):
            job.progress(None, 'rendering the line')
            mode = long_phones_for(snap, choice)
            pcm, sr = snap.render(long_phones=mode)
            return {'gen': gen, 'pcm': pcm, 'sr': int(sr), 'spans': snap.phone_spans(), 'mode': mode, 'tl': snap,
                    'choice': mode, 'smooth': smooth}

        def done(r: dict) -> None:
            current = (r['gen'] == self.gen and r['choice'] == long_phones_for(None, self.long_var.get())
                       and r.get('smooth') == self._smoothness_now())
            if current:
                self.rendered = r
                self.canvas.redraw()
                self._update_info()
                self._call_waiters(r)
            if self._render_again or not current:
                self._render_again = False
                if self.tl is not None and self.rendered_now() is None:
                    self.render_now()

        def failed(job) -> None:
            self._waiters = []
            self._render_again = False
            self.app.show_job_error(job)

        def cancelled(job) -> None:
            self._waiters = []
            self._render_again = False
        self._render_job = self.app.jobs.submit('rendering the line', work, done, failed, True, cancelled)

    def _call_waiters(self, r: Optional[dict]) -> None:
        waiters, self._waiters = self._waiters, []
        for fn in waiters:
            try:
                fn(r)
            except Exception as e:                       # noqa: BLE001 - report, keep going
                self.app.show_exception(e, 'using the render')

    def ensure_rendered(self, fn: Callable[[dict], None]) -> None:
        """Call ``fn(render)`` with an exact render of the current version (now, or after rendering)."""
        r = self.rendered_now()
        if r is not None:
            fn(r)
            return
        if self.tl is None:
            self.app.set_status('Make a timeline first.')
            return
        self._waiters.append(fn)
        self.render_now()

    def flush(self) -> None:
        """Start a pending render now (tests; also used before exports)."""
        if self._render_after is not None:
            self.render_now()

    # ------------------------------------------------------------------ playback
    def play(self) -> None:
        self.ensure_rendered(lambda r: self._play_pcm(r['pcm'], r['sr'], 0.0))

    def play_word(self) -> None:
        g = self._group_of(self.selected)
        if g is None:
            self.app.set_status('Select a word first.')
            return
        main = g['main']

        def go(r: dict) -> None:
            gg = next((x for x in word_groups(word_spans_from(r['tl'], r['spans'])) if x['main'] == main), None)
            if gg is None:
                return
            self._play_pcm(r['pcm'][gg['start']:gg['end']], r['sr'], gg['start'] / float(r['sr']))
        self.ensure_rendered(go)

    def play_original(self) -> None:
        if self.original is not None:
            self.stop()
            self.app.play(self.original[0], self.original[1])
            return
        if self.tl is None:
            self.app.set_status('Make a timeline first.')
            return
        snap = snapshot(self.tl)
        snap.phones = copy.deepcopy(snap.base)

        def work(job):
            job.progress(None, 'rendering the original')
            return snap.render(long_phones='clip')

        def done(res) -> None:
            self.original = res
            self.app.play(res[0], res[1])
        self.app.run_job('rendering the original', work, done)

    def play_recording(self) -> None:
        if self.recording is None:
            self.app.set_status('No recording yet: record or load one first.')
            return
        self.stop()
        self.app.play(self.recording[0], self.recording[1])

    def _play_pcm(self, pcm: np.ndarray, sr: int, offset: float) -> None:
        self.stop()
        self.app.play(pcm, sr)
        self._play = (time.time(), float(offset), float(offset) + len(pcm) / float(sr))
        self._tick()

    def _tick(self) -> None:
        self._play_after = None
        if self._play is None:
            return
        t0, off, end = self._play
        t = off + time.time() - t0
        if t > end or (time.time() - t0 > 0.3 and not self.app.player.is_playing()):
            self._play = None
            self.canvas.set_playhead(None)
            return
        self.canvas.set_playhead(t)
        try:
            self._play_after = self.after(30, self._tick)
        except tk.TclError:
            self._play = None

    def stop(self) -> None:
        self.app.stop_audio()
        if self._play_after is not None:
            try:
                self.after_cancel(self._play_after)
            except tk.TclError:
                pass
            self._play_after = None
        self._play = None
        self.canvas.set_playhead(None)

    # ------------------------------------------------------------------ say it like I said it
    def record_line(self) -> None:
        text = strip_tags(self.text.get())
        if not text:
            self.app.show_error('Type the line first: the transfer needs to know what you say.')
            return
        RecorderDialog(self.app, 'Say it like you mean it', 'Say this line the way the voice should say it (your '
                       'timing and melody are copied, your voice is not):\n\n"%s"' % text,
                       lambda pcm, rate, _t: self.transfer(pcm, rate, 'your recording'), max_seconds=30)

    def load_recording(self) -> None:
        from ...wavio import read_wav
        path = self.app.ask_open_file(title='A WAV file of the line', filetypes=[('WAV audio', '*.wav')])
        if not path:
            return
        try:
            pcm, sr = read_wav(path, dtype=np.int16)
        except (VoiceForgeError, OSError, ValueError) as e:
            self.app.show_exception(e, 'reading %s' % path)
            return
        self.transfer(pcm, int(sr), os.path.basename(path))

    def reapply_transfer(self) -> None:
        if self.recording is None:
            self.app.set_status('No recording yet: record or load one first.')
            return
        pcm, sr, name = self.recording
        self.transfer(pcm, sr, name, again=True)

    def transfer(self, pcm: np.ndarray, sr: int, name: str = 'recording', again: bool = False) -> None:
        """Prosody transfer: copy the timing and melody of ``pcm`` onto the voice (a worker job)."""
        text = self.text.get().strip()
        if not strip_tags(text):
            self.app.show_error('Type the line first.')
            return
        pcm = np.asarray(pcm)
        if sr <= 0 or not len(pcm):
            self.app.show_error('The recording is empty.')
            return
        if pcm.dtype.kind == 'f' and not np.all(np.isfinite(pcm)):
            self.app.show_error('The recording contains invalid samples (NaN or infinity).')
            return
        db = cli.silent_level(np.asarray(pcm, np.int16) if pcm.dtype.kind != 'f' else np.clip(pcm * 32767, -32768, 32767)
                              .astype(np.int16))
        if db is not None:
            self.app.show_error(cli.silent_message(name, db))
            return
        ref = self.voice.ref
        if not ref:
            self.app.show_error('Choose a voice first.')
            return
        try:
            voice_arg = self._voice_arg(ref)
        except VoiceForgeError as e:
            self.app.show_exception(e, 'choosing the voice')
            return
        self.recording = (pcm, int(sr), name)
        variant = self._variant()
        base = None
        steps_before = list(self._steps_undo)
        if again and self._transfer_base is not None and self._transfer_base.text == text:
            base = self._transfer_base                 # the timeline before the first transfer
            steps_before = list(self._transfer_steps)
        elif self.tl is not None and self.tl.text == text:
            base = self.tl.copy()                      # keeps the undo history: Undo returns to before the transfer
        opts = dict(pitch=self.tr_pitch.get(), pitch_range=float(self.tr_range.value), timing=bool(self.tr_timing.get()),
                    volume=bool(self.tr_volume.get()), keep_edges=bool(self.tr_edges.get()),
                    smooth_ms=float(self.tr_smooth.value))

        def work(job):
            from ...perform import transfer
            job.progress(None, 'lining your recording up with the voice')
            b = base
            if b is None:
                b = new_timeline(voice_arg, text, variant)
            job.check()
            tl = transfer.from_recording(voice_arg, pcm, sr, text, base=b, variant=variant, **opts)
            notes = list((tl.meta.get('transfer') or {}).get('notes') or [])
            mine = speech_seconds(pcm, sr)
            theirs = float(sum(p.dur for p in b.phones if not p.is_pause))
            if theirs > 0 and mine > 0 and not 0.4 <= mine / theirs <= 2.5:
                notes.append('Your recording has %.1f s of speech, the voice says the line in %.1f s: check that you '
                             'said exactly this line.' % (mine, theirs))
            return tl, b, notes

        def done(res) -> None:
            tl, b, notes = res
            self._transfer_base = b
            if base is None:
                self.original = None                    # a fresh engine timeline: the old original may not match
                steps = None
                self._transfer_steps = []
            else:
                steps = max(0, len(tl.history) - len(base.history))
                self._transfer_steps = steps_before
                self._steps_undo = list(steps_before)
            tl.smoothness = float(self.smooth.value)
            self.set_timeline(tl, saved=False, keep_view=False, steps=steps)
            self.tr_notes.set('Transferred from %s (%s intonation, range ×%.2f%s).\n'
                              % (name, opts['pitch'], opts['pitch_range'], ', timing copied' if opts['timing'] else ''),
                              'ok')
            for n in notes:
                self.tr_notes.append('%s\n' % n, 'warn')
            if not notes:
                self.tr_notes.append('Ctrl+Z goes back to the timeline before the transfer.\n', 'muted')
            self.play()
        self.app.run_job('copying your timing and melody', work, done, busy=[self.rec_btn, self.load_rec_btn,
                                                                            self.reapply_btn])

    # ------------------------------------------------------------------ exports
    def _plain(self) -> str:
        return strip_tags(self.tl.text) if self.tl is not None else ''

    def _default_name(self) -> str:
        words = strip_tags(self.tl.text if self.tl is not None else '').split()[:4]
        return cli.slug('_'.join(words) or 'line', 'line')

    def export_wav(self) -> None:
        if self.tl is None:
            self.app.set_status('Make a timeline first.')
            return
        path = self.app.ask_save_file(title='Export the line as WAV', defaultextension='.wav',
                                      initialfile=self._default_name() + '.wav', filetypes=[('WAV audio', '*.wav')])
        if not path:
            return

        def write(r: dict) -> None:
            cli.write_wav_file(path, r['pcm'], r['sr'])
            self.saved_gen = self.gen
            self.app.update_title()
            self.app.set_status('Saved %s (%.2f s, exact render).' % (path, len(r['pcm']) / float(r['sr'])))
        self.ensure_rendered(write)

    def export_lwv(self) -> None:
        if self.tl is None:
            self.app.set_status('Make a timeline first.')
            return
        path = self.app.ask_save_file(title='Export a lip-sync file for MS Agent', defaultextension='.lwv',
                                      initialfile=self._default_name() + '.lwv',
                                      filetypes=[('MS Agent lip-sync sound', '*.lwv')])
        if not path:
            return

        def write(r: dict) -> None:
            from ...agent import lwv
            info = lwv.write_lwv(path, r['pcm'], r['sr'], agent_text(r['tl']),
                                 lwv_timeline(r['tl'], r['spans'], r['pcm']))
            problems = lwv.validate_lwv(path)
            self.saved_gen = self.gen
            self.app.update_title()
            how = ('the mouth follows the loudness (TTS3000 sounds have no mouth shapes)'
                   if getattr(r['tl'], 'source', None) == 'tts3000' else 'exact timing')
            msg = ('Saved %s: %.2f s, %d phones, %d words, %s. In an MS Agent script: '
                   'Character.Speak "%s", "%s"' % (path, info.seconds, len(info.phones), len(info.words), how,
                                                   agent_text(r['tl'])[:40], os.path.basename(path)))
            self.app.set_status(msg)
            if problems:
                self.app.show_error('The LWV file was written, but MS Agent may not read all of it.', problems=problems)
        self.ensure_rendered(write)

    def save_timeline(self) -> None:
        if self.tl is None:
            self.app.set_status('Make a timeline first.')
            return
        path = self.app.ask_save_file(title='Save the timeline', defaultextension='.json',
                                      initialfile=(self._default_name() + '.timeline.json'),
                                      filetypes=[('VoiceForge timeline', '*.json')])
        if not path:
            return
        try:
            self.tl.save(path)
        except (OSError, VoiceForgeError, ValueError) as e:
            self.app.show_exception(e, 'saving the timeline')
            return
        self.timeline_path = path
        self.saved_gen = self.gen
        self.app.update_title()
        self.app.set_status('Saved the timeline to %s.' % path)

    def open_timeline(self) -> None:
        path = self.app.ask_open_file(title='Open a timeline', filetypes=[('VoiceForge timeline', '*.json'),
                                                                            ('All files', '*.*')])
        if not path:
            return
        if self.tl is not None and self.tl.history and self.gen != self.saved_gen:
            if not self.app.ask_yes_no('Replace the timeline', 'Opening a timeline replaces your unsaved edits. '
                                       'Continue?'):
                return
        from ...perform.timeline import Timeline
        try:
            with open(path, 'r', encoding='utf-8') as fh:
                d = json.load(fh)
            if not isinstance(d, dict):
                raise ValueError('not a VoiceForge timeline')
            ref = d.get('voice') or {}
            voice: Any = None
            if ref.get('kind') in SOURCE_KINDS:
                pass                                   # TruVoice / TTS3000: the engine speaks it again when played
            elif ref.get('kind') == 'stock':
                voice = ref.get('name')
            elif ref.get('kind') == 'file' and os.path.isfile(ref.get('path', '')):
                voice = ref['path']
            elif ref.get('kind') == 'file':
                raise VoiceForgeError('the voice file of this timeline is missing: %s' % ref.get('path'))
            elif ref.get('kind') == 'memory':
                voice = next((e.voice for e in self.app.session.entries.values()
                              if getattr(e.voice, 'guid', None) == ref.get('guid')), None)
                if voice is None and self.voice.ref:
                    name = self.app.session.voice_obj(self.voice.ref).name
                    if not self.app.ask_yes_no('Voice not open', 'This timeline was made with the unsaved voice "%s", '
                                               'which is not open. Use %s instead?' % (ref.get('name', '?'), name)):
                        return
                    voice = self.app.session.voice_obj(self.voice.ref)
            tl = Timeline.from_json(d, voice=voice)
            if tl.voice is None:
                raise VoiceForgeError('cannot tell which voice this timeline was made with')
        except (OSError, ValueError, KeyError, VoiceForgeError) as e:
            self.app.show_exception(e, 'opening %s' % path)
            return
        self.text.text.delete('1.0', 'end')
        self.text.text.insert('1.0', tl.text)
        self.original = None
        self.timeline_path = path
        if not is_source(tl):
            self.smooth.set(getattr(tl, 'smoothness', self.smooth.default))     # the line's own (no render yet)
        self.set_timeline(tl)
        if ref.get('kind') == 'stock':
            try:
                self.voice.select('stock:%s' % ref['name'])
            except (VoiceForgeError, KeyError):
                pass
        elif is_source(tl):
            self.voice.select('%s:%s' % (tl.voice.kind, tl.voice.value))   # listed even when not found (_extra_voices)
            self._refresh_variants()
            self._update_controls()
        self.app.set_status('Opened %s (%d edits).' % (path, len(tl.history)))

    def update_tags(self) -> None:
        if self.tl is None:
            self.tags.set('')
            return
        if is_source(self.tl):
            self.tags.set('(Tagged text is made for the Microsoft voices. Use a TruVoice or TTS3000 line as a WAV or LWV '
                          'file, or with "exact sound" on the MS Agent tab.)', 'muted')
            return
        try:
            s = self.tl.to_tagged_text(**self._tag_kw())
        except (VoiceForgeError, ValueError) as e:
            self.tags.set('(no tagged text: %s)' % e, 'warn')
            return
        self.tags.set(s)

    def _tag_kw(self) -> dict:
        kw: Dict[str, Any] = {'pitch': self.tag_pitch.get()}
        for k, v in self.tag_opts.items():
            kw[k] = bool(v.get())
        return kw

    def copy_tags(self) -> None:
        if self.tl is None:
            self.app.set_status('Make a timeline first.')
            return
        if is_source(self.tl):
            self.app.set_status('Tagged text is made for the Microsoft voices only.')
            return
        self.update_tags()
        s = self.tags.get().strip()
        copy_text(self, s)
        self.app.set_status('Copied the tagged text (%d characters). Timing is close to exact, single-word pitch is '
                            'approximate: see the note under it.' % len(s))

    def measure_tags(self) -> None:
        from ...ms.pipeline import available_engines
        if self.tl is None:
            self.app.set_status('Make a timeline first.')
            return
        if is_source(self.tl):
            self.app.show_error('Measuring compares the Microsoft engine\'s rendering of the tagged text; there is no '
                                'tagged text for a TruVoice or TTS3000 line.')
            return
        if not available_engines()['engine']:
            self.app.show_error('Measuring needs the original Microsoft engine (Windows with tools\\sapi4render).')
            return
        try:
            tagged = self.tl.to_tagged_text(**self._tag_kw())
        except (VoiceForgeError, ValueError) as e:
            self.app.show_exception(e, 'making the tagged text')
            return
        snap = snapshot(self.tl)
        gen = self.gen

        def work(job):
            job.progress(None, 'the engine speaks the tagged text and the plain text')
            return snap.measure_tagged(tagged)

        def done(res: dict) -> None:
            if gen != self.gen:
                return
            self.measure_label.configure(text=self.describe_measure(res))
        self.app.run_job('measuring the tagged text', work, done, busy=[self.measure_btn])

    @staticmethod
    def describe_measure(res: dict) -> str:
        def part(d: dict) -> str:
            corr = d.get('f0_contour_corr')
            return ('word starts off by %.1f ms on average, word pitch by %.2f semitones (RMS), melody correlation %s'
                    % (d.get('word_start_mae_ms', float('nan')), d.get('word_f0_rms_semitones', float('nan')),
                       ('%.2f' % corr) if corr is not None and math.isfinite(corr) else 'n/a'))
        base = res.get('baseline') or {}
        return ('Measured in the engine. With the tags: %s. The plain text, for comparison: %s. (Word starts and ends '
                'only; small pauses at sentence ends are not compared.)' % (part(res), part(base)))

    # ------------------------------------------------------------------ MS Agent
    def refresh_agent(self) -> None:
        self._agent_checked = True
        try:
            from ...agent import msagent
            ok = msagent.available()
            names = [c['name'] for c in msagent.characters()] if ok else []
        except Exception as e:                           # noqa: BLE001 - no Agent is a normal state
            log.debug('MS Agent check failed: %s', e)
            ok, names = False, []
        self.char_box.configure(values=names)
        if names and self.char_var.get() not in names:
            self.char_var.set('Merlin' if 'Merlin' in names else names[0])
        self.agent_ok = bool(ok and names)
        if self.agent_ok:
            self.agent_label.configure(text='MS Agent is installed (%d characters). The character appears, says the line '
                                            'and hides again.' % len(names))
        else:
            self.agent_label.configure(text='MS Agent or its characters were not found on this PC (C:\\Windows\\msagent), '
                                            'or the agentspeak helper is missing. Export an LWV file instead and use '
                                            'it in your own Agent script.')
        self._update_controls()

    def speak_in_agent(self) -> None:
        if self.tl is None:
            self.app.set_status('Make a timeline first.')
            return
        if not getattr(self, 'agent_ok', False):
            self.app.show_error('MS Agent is not available on this PC.')
            return
        char = self.char_var.get().strip() or 'Merlin'
        if self.agent_mode.get() == 'live' and is_source(self.tl):
            self.agent_mode.set('lwv')                 # live (tagged text) is for the Microsoft voices only
            self.app.set_status('TruVoice and TTS3000 lines play as the exact sound (LWV) in MS Agent.')
        if self.agent_mode.get() == 'live':
            try:
                tagged = self.tl.to_tagged_text(**self._tag_kw())
            except (VoiceForgeError, ValueError) as e:
                self.app.show_exception(e, 'making the tagged text')
                return
            v = self.tl.voice
            guid = getattr(v, 'guid', None)
            var = self.tl.variant
            if var and v is not None:
                try:
                    g = (v.variant(str(var)).get('new_mode_guid') or '').strip('{}')
                    if g and set(g) - set('0-'):
                        guid = '{%s}' % g
                except (KeyError, AttributeError):
                    pass
            secs = self.tl.duration
            self._agent_job(char, dict(text=tagged, tts_mode_guid=guid, language=1033), secs,
                            'live with the installed voice')
            return
        self.ensure_rendered(lambda r: self._agent_job(char, dict(text=agent_text(r['tl']), audio=(r['pcm'], r['sr']),
                                                                   timeline=lwv_timeline(r['tl'], r['spans'], r['pcm'])),
                                                       len(r['pcm']) / float(r['sr']), 'exact sound with lip-sync'))

    def _agent_job(self, char: str, kw: dict, seconds: float, how: str) -> None:
        timeout = max(60.0, float(seconds) + 30.0)    # agentspeak stops the speech at the timeout

        def work(job):
            from ...agent import msagent
            job.progress(None, '%s is speaking' % char)
            return msagent.speak(char, timeout=timeout, cancel=lambda: job.cancelled, **kw)

        def done(res) -> None:
            if res.ok:
                self.agent_label.configure(text='%s said the line (%s, %.1f s).' % (char, how, res.speak_ms / 1000.0
                                                                                   if res.speak_ms else seconds))
                self.app.set_status('%s spoke the line in MS Agent.' % char)
            else:
                hint = (' If the voice is not installed, use "exact sound (LWV)" or install it on Build & Install first.'
                        if 'tts_mode_guid' in kw else '')
                self.app.show_error('MS Agent could not speak the line: %s.%s' % (res.error or 'unknown error', hint),
                                    details=res.stderr or '')
        # cancellable: Cancel (or Esc) stops the character too (round 4, item 9)
        self.app.run_job('speaking in MS Agent', work, done, busy=[self.agent_btn])

    # ------------------------------------------------------------------ controls
    def _update_info(self) -> None:
        tl = self.tl
        if tl is None:
            self.info_label.configure(text='')
            return
        r = self.rendered_now()
        secs = (len(r['pcm']) / float(r['sr'])) if r is not None else tl.duration
        # one short line (a second one would push the word controls out of a 700 px window); the tooltip explains
        if is_source(tl):
            eng = 'TruVoice' if tl.source == 'truvoice' else 'TTS3000'
            exact = 'on the %s engine\'s own recording, changed sounds re-timed (PSOLA)' % eng
            why = ('Edited on the %s engine\'s own recording: untouched sounds play exactly as the engine said them, '
                   'changed ones are re-timed and re-pitched from it (PSOLA).' % eng)
        elif tl.source == 'engine':
            exact = 'Exact: original engine timeline, bit-exact back end'
            why = 'Exact: the timeline comes from the original engine and renders through its bit-exact back end.'
        else:
            exact = 'Approximate timing: original engine not found'
            why = ('Approximate timing: the original engine was not found, so the timeline comes from VoiceForge\'s '
                   'python front end (the render itself is exact for that timeline).')
        looping = r is not None and r.get('mode') == 'loop' and not is_source(tl)   # (no units in TruVoice / TTS3000)
        smooth = float(getattr(tl, 'smoothness', 0.0)) if looping else 0.0
        if not looping:
            loop_text = loop_tip = ''
        elif smooth > 0:
            loop_text = ' · Long sounds loop smoothly'
            loop_tip = (' Very long sounds are held by walking over the steadiest part of their recording (the Long '
                        'sounds box: loop, Smoothness %d).' % int(round(smooth)))
        else:
            loop_text = ' · Long sounds replay their unit'
            loop_tip = ' Long sounds replay their unit (the Long sounds box: loop, Smoothness 0).'
        self.info_label.configure(text='%s · %s%.2f s · %d edit%s · %s%s' % (
            self._voice_label(), 'variant %s · ' % tl.variant if tl.variant else '', secs, len(tl.history),
            '' if len(tl.history) == 1 else 's', exact, loop_text))
        self._info_tip = why + loop_tip

    def _update_controls(self) -> None:
        has = self.tl is not None
        st = ['!disabled'] if has else ['disabled']
        for b in (self.play_btn, self.orig_btn, self.wav_btn, self.lwv_btn, self.save_btn, self.measure_btn,
                  self.reset_all_btn):
            b.state(st)
        undo = has and bool(getattr(self.tl, '_undo', self.tl.history if has else None))
        redo = has and bool(getattr(self.tl, '_redo', [None]))
        self.undo_btn.state(['!disabled'] if undo else ['disabled'])
        self.redo_btn.state(['!disabled'] if redo else ['disabled'])
        sel = has and self._group_of(self.selected) is not None
        for b in self.word_buttons + [self.reset_word_btn]:
            b.state(['!disabled'] if has else ['disabled'])
        self.emph_btn.state(['!disabled'] if sel else ['disabled'])
        self.reset_word_btn.state(['!disabled'] if sel else ['disabled'])
        self.my_rec_btn.state(['!disabled'] if self.recording is not None else ['disabled'])
        self.reapply_btn.state(['!disabled'] if self.recording is not None else ['disabled'])
        self.agent_btn.state(['!disabled'] if has and getattr(self, 'agent_ok', False) else ['disabled'])
        lh = is_source(self.tl) if has else source_ref(self.voice.ref) is not None
        for w in (self.long_box, self.copy_tags_btn, self.live_radio):   # Microsoft voices only
            w.state(['disabled'] if lh else ['!disabled'])
        self.smooth.set_enabled(not lh and long_phones_for(None, self.long_var.get()) == 'loop')
        if lh:
            self.measure_btn.state(['disabled'])
            if self.agent_mode.get() == 'live':
                self.agent_mode.set('lwv')
        self.sel_label.configure(text=self._selection_text())
        self._update_info()
        if has:
            self.update_tags()


#: the name the round-3 plan used for this page
EditorPage = SpeechEditorPage
