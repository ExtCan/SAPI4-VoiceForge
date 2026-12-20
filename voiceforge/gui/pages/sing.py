"""Sing: make the old voices sing a melody, with your own lyrics.

A piano roll at the top shows the melody (and, after **Show syllables**, which syllable each note sings).
Click a note to select it; ▲ / ▼ move it a semitone and Delete removes it (it becomes a rest). Below it
the three steps, one under the other on the same page (they were tabs until round 4); **Sing**, **Cancel**
and the progress stay in view in the page's action bar:

1. **Melody**: a public-domain tune from the library (:mod:`voiceforge.sing.melodies`), a MIDI file
   (choose the track and channel) or notes typed in the text notation (``C4/4 D4/8 E4/8``); tempo and
   transposition.
2. **Lyrics**: the words (one syllable per note; ``_`` holds a syllable, ``%`` leaves a note silent,
   ``twin-kle`` sets the split), what happens when there are more syllables than notes or the other way
   round, and a syllable-per-note preview.
3. **Voice & render**: the singer (Sam, Mary, Mike and the open Microsoft voices sing *exactly* through
   VoiceForge's bit-exact back end; TruVoice and TTS3000 sing through per-syllable PSOLA), the
   rendering path, range fitting, vibrato, glide and the other parameters of
   :data:`voiceforge.sing.PARAMS`; **Sing** renders in a worker with progress and Cancel; play, accuracy
   measurement, exports (WAV, LWV lip-sync, MIDI, timeline JSON) and **Sing in MS Agent** (through an
   LWV file, so the character's mouth follows the song).
"""
from __future__ import annotations

import copy
import logging
import os
import tkinter as tk
from tkinter import ttk
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ...errors import FormatError, ValidationError, VoiceForgeError
from .. import plots
from ..tooltip import tip
from ..widgets import ClipPlayer, FlowRow, ParamSlider, TextPanel, button, combo, page_part, spin, wrap_label
from .base import Page
from .effects import (agent_characters, agent_timeout, default_character, load_voice_lists,
                      split_key, voice_choices)

log = logging.getLogger('voiceforge.gui.pages.sing')

__all__ = ['SingPage', 'HELP_TOPIC', 'sing_lwv_timeline', 'melody_tip', 'track_label', 'channel_choices',
           'roll_geometry', 'syllable_rows', 'engine_choices', 'wavesynth_choices', 'split_voice_key',
           'ENGINE_LABELS', 'VOWELS', 'transpose_value',
           'melody_summary', 'accuracy_text']

#: manual topic of this page (voiceforge/gui/manual/16-singing.md)
HELP_TOPIC = 'singing'

#: rendering paths (voiceforge.sing.ENGINES) for people
ENGINE_LABELS: Dict[str, Tuple[str, str]] = {
    'auto': ('auto', 'Exact for Microsoft voices, PSOLA for TruVoice and TTS3000, the Wave Synth for its own voices.'),
    'exact': ('exact (Microsoft voices)', 'VoiceForge drives the bit-exact Microsoft back end itself: every period and '
                                          'every duration of every note is set exactly. Best quality and timing.'),
    'engine': ('engine tags (Microsoft voices)', 'The original engine sings with \\Pit=\\ and \\Spd=\\ tags (word-level '
                                                 'pitch only). Also gives the tagged text for live use in MS Agent.'),
    'psola': ('PSOLA (any voice)', 'Each word is spoken by the engine, cut into syllables and tuned and stretched to '
                                   'the notes. Approximate; the only path for TruVoice and TTS3000.'),
    'wavesynth': ('Wave Synth', 'The Wave Synth makes every note itself, from waves and noises: on pitch and on the '
                                'beat. The only path for Wave Synth voices.'),
}

#: default vowel choices (sung on notes without lyrics)
VOWELS: Tuple[Tuple[str, str], ...] = (('AA1', 'ah'), ('IY1', 'ee'), ('UW1', 'oo'), ('OW1', 'oh'), ('EH1', 'eh'),
                                       ('AE1', 'a as in cat'), ('AO1', 'aw'), ('ER1', 'er'))

#: how the melody is moved into the voice's range (sing PARAMS 'transpose')
FIT_CHOICES: Tuple[Tuple[str, str], ...] = (
    ('auto', 'auto (whole octaves)'),
    ('fit', 'fit (any semitones)'),
    ('manual', 'as written, plus'),
)

#: sing.PARAMS keys shown as sliders (transpose and vowel have their own controls)
SLIDER_KEYS = ('vibrato_cents', 'vibrato_rate', 'vibrato_delay', 'glide', 'smoothness', 'consonant_scale', 'volume',
               'lead_in', 'tail', 'a4')
_STEPS = {'vibrato_cents': 1.0, 'vibrato_rate': 0.1, 'vibrato_delay': 0.05, 'glide': 0.005, 'smoothness': 1.0,
          'consonant_scale': 0.05, 'volume': 0.05, 'lead_in': 0.05, 'tail': 0.05, 'a4': 1.0}
#: sliders that only the 'exact' path (Microsoft voices) uses: greyed out for the other paths
EXACT_ONLY = ('smoothness',)


def extreme_range(spec: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    """The extreme-mode range of a singing slider: the singer's own ``extreme_min`` / ``extreme_max`` (in
    :data:`voiceforge.sing.PARAMS`). None = the slider keeps its range, because the singer checks its parameters
    against its ranges and would refuse a value past them."""
    lo, hi = spec.get('extreme_min'), spec.get('extreme_max')
    if lo is None or hi is None:
        return None
    return float(lo), float(hi)


def _sing():
    from ... import sing
    return sing


# =============================================================================================
# helpers (no display needed)
# =============================================================================================
def sing_lwv_timeline(tl: Any) -> Optional[dict]:
    """The lip-sync part of a :class:`voiceforge.sing.SingTimeline` in the shape
    :func:`voiceforge.agent.lwv.write_lwv` reads: times in seconds go to ``start_s`` / ``end_s``
    (the timeline's own ``start`` / ``end`` are seconds, which the LWV writer would take for samples),
    phones by their PhoneFile names, words without the display hyphens ('twin-kle' -> 'twinkle')."""
    if tl is None:
        return None
    phones = [{'phone': p['phone'], 'start_s': float(p['start']), 'end_s': float(p['end'])}
              for p in (getattr(tl, 'phones', None) or []) if p.get('phone')]
    words = [{'text': str(w.get('text') or '').replace('-', ''), 'start_s': float(w['start']),
              'end_s': float(w['end'])} for w in (getattr(tl, 'words', None) or [])]
    if not phones and not words:
        return None
    return {'phones': phones, 'words': words}


def melody_tip(info: dict) -> str:
    """Tooltip text of a library tune (title, composer, licence, key, tempo, length)."""
    return ('%s\n%s, %s. %s.\nKey %s, %g bpm, %d notes, about %.0f s. %s.'
            % (info.get('title', info.get('name')), info.get('composer', '?'), info.get('year', '?'),
               str(info.get('license', '')).capitalize(), info.get('key', '?'), float(info.get('tempo') or 0),
               int(info.get('n_notes') or 0), float(info.get('seconds') or 0),
               str(info.get('notes_about', '')).capitalize()))


def track_label(t: dict) -> str:
    """'2: Melody (120 notes; channels 1, 2; lyrics)' for a :func:`voiceforge.sing.midi_info` track."""
    chans = ', '.join(str(int(c) + 1) for c in (t.get('channels') or []))
    bits = ['%d notes' % int(t.get('n_notes') or 0)]
    if chans:
        bits.append('channel%s %s' % ('s' if len(t.get('channels') or []) > 1 else '', chans))
    if t.get('has_lyrics'):
        bits.append('lyrics')
    name = (t.get('name') or '').strip() or 'track %d' % (int(t.get('index', 0)) + 1)
    return '%d: %s (%s)' % (int(t.get('index', 0)) + 1, name, '; '.join(bits))


def channel_choices(t: Optional[dict]) -> List[Tuple[str, Optional[int]]]:
    """[(label, 0-based channel or None)] for a track: 'all channels' first."""
    out: List[Tuple[str, Optional[int]]] = [('all channels', None)]
    for c in (t or {}).get('channels') or []:
        out.append(('channel %d%s' % (int(c) + 1, ' (drums)' if int(c) == 9 else ''), int(c)))
    return out


def engine_choices(kind: str) -> List[str]:
    """Rendering paths for a singer kind ('ms', 'truvoice', 'tts3000', 'wavesynth')."""
    if kind == 'ms':
        return ['auto', 'exact', 'engine', 'psola']
    if kind == 'wavesynth':
        return ['auto', 'wavesynth']
    return ['auto', 'psola']


def wavesynth_choices() -> List[Tuple[str, str]]:
    """[(label, key)] of the Wave Synth's presets, for the singer list."""
    from ...wavesynth import PRESETS
    return [('Wave Synth: %s' % name, 'wavesynth:%s' % name) for name in PRESETS]


def split_voice_key(key: str) -> Tuple[str, str]:
    """('ms' | 'truvoice' | 'tts3000' | 'wavesynth', value) of a singer key."""
    kind, _, value = str(key).partition(':')
    if kind == 'wavesynth' and value:
        return kind, value
    return split_key(key)


def transpose_value(mode: str, semitones: int) -> Any:
    """The ``transpose`` render parameter: 'auto', 'fit' or a number of semitones."""
    return mode if mode in ('auto', 'fit') else int(semitones)


def melody_summary(m: Any) -> str:
    """'Twinkle Twinkle: 42 notes, C4 to A4, key C, 100 bpm, 26.9 s'."""
    sing = _sing()
    lo, hi = m.pitch_range()
    rng = '%s to %s' % (sing.note_name(lo), sing.note_name(hi)) if lo is not None else 'no notes'
    return '%s: %d notes, %s, key %s, %g bpm, %.1f s' % (m.title or 'Melody', len(m.sung_notes), rng, m.key,
                                                        float(m.tempo), m.duration_seconds)


def roll_geometry(m: Any, width: int, height: int, px_per_beat: Optional[float] = None, pad: int = 4
                  ) -> Dict[str, Any]:
    """Layout of a piano roll: ``rects`` [(note index, x0, y0, x1, y1)] for every sung note, ``lo``/``hi``
    (MIDI rows shown), ``ppb`` (pixels per beat), ``row`` (pixels per semitone) and ``width`` (the scroll
    width). Notes get at least 3 px; a long melody gets at least 14 px per beat (the canvas scrolls)."""
    notes = list(m.notes)
    ps = [n.pitch for n in notes if n.pitch is not None]
    lo, hi = (min(ps), max(ps)) if ps else (60, 72)
    lo, hi = lo - 2, hi + 2
    if hi - lo < 12:
        mid = (hi + lo) // 2
        lo, hi = mid - 6, mid + 6
    beats = max(1.0, float(m.duration_beats))
    gutter = 34
    ppb = float(px_per_beat) if px_per_beat else max(14.0, (width - gutter - 2 * pad) / beats)
    row = max(2.0, (height - 2 * pad - 14) / float(hi - lo + 1))
    rects = []
    gap = max(1.0, min(3.0, ppb * 0.12))                 # repeated notes stay visibly separate
    for i, n in enumerate(notes):
        if n.pitch is None:
            continue
        x0 = gutter + pad + n.start * ppb
        x1 = max(x0 + 3, gutter + pad + (n.start + n.length) * ppb - gap)
        y1 = height - pad - (n.pitch - lo) * row
        y0 = y1 - max(2.0, row - 1)
        rects.append((i, x0, y0, x1, y1))
    total = int(round(gutter + 2 * pad + beats * ppb))
    return {'rects': rects, 'lo': lo, 'hi': hi, 'ppb': ppb, 'row': row, 'width': max(total, width),
            'gutter': gutter, 'pad': pad}


def syllable_rows(m: Any) -> List[Tuple[str, str, str, str, str, str]]:
    """Rows of the syllable table: (#, note, beat, length, syllable, word)."""
    out = []
    for i, n in enumerate(m.notes):
        if n.pitch is None:
            continue
        syl = n.syllable or ''
        if n.melisma:
            syl = (syl + ' (held)').strip()
        elif not syl and not n.phones:
            syl = '(vowel)'
        out.append((str(i + 1), n.name, '%g' % round(n.start, 3), '%g' % round(n.length, 3), syl, n.word or ''))
    return out


def accuracy_text(rep: dict) -> str:
    """One paragraph from :func:`voiceforge.sing.verify`."""
    n = int(rep.get('n_measured') or 0)
    if not n:
        return 'Pitch accuracy: no note could be measured (too short or unvoiced).'
    text = ('Pitch accuracy over %d measured notes: mean %.1f cents, worst %.1f cents off the target '
            '(100 cents = a semitone).' % (n, float(rep.get('mean_abs_cents') or 0), float(rep.get('max_abs_cents') or 0)))
    if rep.get('n_unvoiced'):
        text += ' %d notes were too short or too breathy to measure.' % int(rep['n_unvoiced'])
    return text + ' This is the median pitch of each vowel; glides and the ends of notes are not counted.'


# =============================================================================================
# the page
# =============================================================================================
class SingPage(Page):
    key = 'sing'
    title = 'Sing'
    subtitle = ('Make Sam, Mary, Mike, TruVoice or TTS3000 sing a tune with your words: pick a melody, a MIDI '
                'file or type notes, add lyrics, render, and let an MS Agent character sing it.')
    help_topic = HELP_TOPIC
    nav_tip = 'Singing: library tunes, MIDI files or typed notes, your lyrics, any voice; WAV, LWV and MS Agent.'

    def build(self, body: ttk.Frame) -> None:
        sing = _sing()
        self.base: Any = None                     # the melody as loaded / typed (edits of the roll go here)
        self.melody: Any = None                   # base with tempo and transposition applied
        self.source = ''
        self.lyric_melody: Any = None             # assign_lyrics preview of melody + lyrics
        self.lyric_key: Optional[str] = None
        self.result: Any = None
        self.result_key: Optional[str] = None
        self.sel_note: Optional[int] = None
        self.midi_path: Optional[str] = None
        self.midi_info: Optional[dict] = None
        self.voice_lists: Dict[str, Any] = {'truvoice': [], 'tts3000': [], 'why': {}, 'characters': []}
        self._voice_items: List[Tuple[str, str]] = []
        self._ranges: Dict[str, dict] = {}
        self._job = None
        self.catalog = list(sing.melodies.catalog())
        body.columnconfigure(0, weight=1)
        self._build_roll(body)
        # the three steps are parts of one page (round 4: they were tabs), so the tune, the words and the singer are
        # all in reach without switching; Sing, Cancel and the progress stay in view in the action bar
        steps = ttk.Frame(body)
        steps.grid(row=2, column=0, sticky='ew', pady=(8, 0))
        steps.columnconfigure(0, weight=1)
        self._build_melody_tab(page_part(steps, 0, '1  Melody', 'Step 1: the tune: a library melody, a MIDI file or '
                                         'typed notes; tempo and transposition.', first=True))
        self._build_lyrics_tab(page_part(steps, 1, '2  Lyrics', 'Step 2: the words, one syllable per note, and a '
                                         'preview of which syllable each note sings.'))
        self._build_render_tab(page_part(steps, 2, '3  Voice & render', 'Step 3: choose the singer and the singing '
                                         'style, render, listen, export, or let an MS Agent character sing it.'))
        first = 'twinkle' if any(c['name'] == 'twinkle' for c in self.catalog) else (
            self.catalog[0]['name'] if self.catalog else None)
        if first:
            self.load_library(first)
        self._load_voices()

    # ================================================================== piano roll
    def _build_roll(self, body: ttk.Frame) -> None:
        top = ttk.Frame(body)
        top.grid(row=0, column=0, sticky='ew')
        top.columnconfigure(0, weight=1)
        self.melody_label = wrap_label(ttk.Label(top, text='', style='Section.TLabel', justify='left'), chars=30)
        self.melody_label.grid(row=0, column=0, sticky='ew')
        bar = FlowRow(top, gap=4)
        bar.grid(row=1, column=0, sticky='ew', pady=(2, 4))
        self.up_btn = bar.add(button(bar, '▲', lambda: self.nudge_note(1), 'Raise the selected note by a semitone '
                                     '(Up arrow on the roll).', style='Small.TButton', width=3))
        self.down_btn = bar.add(button(bar, '▼', lambda: self.nudge_note(-1), 'Lower the selected note by a semitone '
                                       '(Down arrow on the roll).', style='Small.TButton', width=3))
        self.del_btn = bar.add(button(bar, 'Delete note', self.delete_note, 'Remove the selected note; its time '
                                      'becomes a rest (Delete key on the roll).', style='Small.TButton'))
        self.note_info = bar.add(ttk.Label(bar, text='Click a note to select it.', style='Small.TLabel'), gap=10)
        fr = ttk.Frame(body)
        fr.grid(row=1, column=0, sticky='ew')
        fr.columnconfigure(0, weight=1)
        self.roll = tk.Canvas(fr, height=150, width=300, highlightthickness=1, borderwidth=0, takefocus=1)
        self.roll._vf_role = 'plot'
        self.roll.grid(row=0, column=0, sticky='ew')
        self.roll_sb = ttk.Scrollbar(fr, orient='horizontal', command=self.roll.xview)
        self.roll.configure(xscrollcommand=self.roll_sb.set)
        self.roll_sb.grid(row=1, column=0, sticky='ew')
        tip(self.roll, 'Piano roll: time left to right (beats; bar lines darker), pitch bottom to top (C notes '
                       'labelled). After Show syllables (2 Lyrics) each note shows the syllable it sings. Click a '
                       'note to select it; Up/Down move it a semitone, Delete removes it.')
        self.roll.bind('<Configure>', lambda e: self.draw_roll(), add='+')
        self.roll.bind('<Button-1>', self._roll_click)
        self.roll.bind('<Up>', lambda e: self.nudge_note(1))
        self.roll.bind('<Down>', lambda e: self.nudge_note(-1))
        self.roll.bind('<Delete>', lambda e: self.delete_note())

    def shown_melody(self):
        """The melody the roll draws: the syllable preview when it is current, else the melody."""
        if self.lyric_melody is not None and self.lyric_key == self._lyrics_key():
            return self.lyric_melody
        return self.melody

    def draw_roll(self) -> None:
        cv = self.roll
        c = self.colors
        cv.delete('all')
        cv.configure(background=c['plot_bg'])
        m = self.shown_melody()
        w = max(int(cv.winfo_width()), 300)
        h = max(int(cv.winfo_height()), int(float(cv.cget('height'))))
        if m is None or not m.sung_notes:
            plots.draw_message(cv, 'no melody: load one under 1 Melody', c)
            cv.configure(scrollregion=(0, 0, w, h))
            return
        g = roll_geometry(m, w, h)
        self._geom = g
        lo, hi, ppb, row, pad, gut = g['lo'], g['hi'], g['ppb'], g['row'], g['pad'], g['gutter']
        sing = _sing()
        for p in range(lo, hi + 1):                      # C rows and labels
            if p % 12 == 0:
                y = h - pad - (p - lo) * row
                cv.create_line(gut, y, g['width'], y, fill=c['plot_grid'])
                cv.create_text(2, y - row / 2, text=sing.note_name(p), anchor='w', fill=c['plot_text'], font='VFSmall')
        beats = int(np.ceil(float(m.duration_beats)))
        per_bar = max(1, int(round((m.time_signature[0] if m.time_signature else 4) * 4.0
                                   / (m.time_signature[1] if m.time_signature else 4))))
        for b in range(beats + 1):
            x = gut + pad + b * ppb
            cv.create_line(x, pad, x, h - pad, fill=c['plot_text'] if b % per_bar == 0 else c['plot_grid'])
        notes = m.notes
        for i, x0, y0, x1, y1 in g['rects']:
            n = notes[i]
            sel = (i == self.sel_note and m is self.melody)
            fill = c['plot_fg2'] if sel else c['plot_fg']
            cv.create_rectangle(x0, y0, x1, y1, fill=fill, outline=c['plot_text'] if sel else fill, tags=('n%d' % i,))
            label = n.syllable if n.syllable else ''
            if n.melisma:
                label = '~'
            if label and x1 - x0 > 6:
                cv.create_text(x0 + 1, y0 - 2, text=label, anchor='sw', fill=c['plot_text'], font='VFSmall')
        cv.configure(scrollregion=(0, 0, g['width'], h))

    def _roll_click(self, e) -> None:
        self.roll.focus_set()
        if self.melody is None:
            return
        if self.shown_melody() is not self.melody:      # syllables shown: go back to the plain notes to edit
            self.lyric_melody = None
            self.app.set_status('Editing notes: the syllable preview is hidden until you press Show syllables again.')
        x = self.roll.canvasx(e.x)
        y = self.roll.canvasy(e.y)
        g = roll_geometry(self.melody, max(int(self.roll.winfo_width()), 300),
                          max(int(self.roll.winfo_height()), int(float(self.roll.cget('height')))))
        best = None
        for i, x0, y0, x1, y1 in g['rects']:
            if x0 - 2 <= x <= x1 + 2:
                d = 0 if y0 - 2 <= y <= y1 + 2 else min(abs(y - y0), abs(y - y1))
                if best is None or d < best[0]:
                    best = (d, i)
        self.select_note(best[1] if best and best[0] < 3 * g['row'] + 6 else None)

    def select_note(self, i: Optional[int]) -> None:
        self.sel_note = i
        st = ['!disabled'] if i is not None else ['disabled']
        for b in (self.up_btn, self.down_btn, self.del_btn):
            b.state(st)
        if i is not None and self.melody is not None and i < len(self.melody.notes):
            n = self.melody.notes[i]
            self.note_info.configure(text='Note %d: %s, beat %g, %g beat%s long.' % (
                i + 1, n.name, round(n.start, 3), round(n.length, 3), '' if n.length == 1 else 's'))
        else:
            self.note_info.configure(text='Click a note to select it.')
        self.draw_roll()

    def nudge_note(self, step: int) -> None:
        i = self.sel_note
        if i is None or self.base is None or i >= len(self.base.notes) or self.base.notes[i].pitch is None:
            return
        p = self.base.notes[i].pitch + int(step)
        if not 0 <= p + self._transpose() <= 127:
            return
        base = self.base.copy()
        base.notes[i].pitch = p
        self._set_base(base, keep_selection=True, edited=True)

    def delete_note(self) -> None:
        i = self.sel_note
        if i is None or self.base is None or i >= len(self.base.notes):
            return
        base = self.base.copy()
        del base.notes[i]
        if not base.sung_notes:
            self.app.show_error('A melody needs at least one note.')
            return
        self._set_base(base, keep_selection=False, edited=True)

    # ================================================================== step 1: melody
    def _build_melody_tab(self, f: ttk.Frame) -> None:
        sing = _sing()
        self.tab_melody = f
        ttk.Label(f, text='From the library (public-domain tunes)', style='Section.TLabel').grid(row=0, column=0,
                                                                                                 sticky='w')
        lib = FlowRow(f, gap=6)
        lib.grid(row=1, column=0, sticky='ew', pady=(2, 0))
        self.lib_var = tk.StringVar()
        self._lib_items = [(c.get('title') or c['name'], c['name']) for c in self.catalog]
        self.lib_box = lib.add(combo(lib, self.lib_var, [t for t, _ in self._lib_items], self._lib_tip, width=44))
        self.lib_box.bind('<<ComboboxSelected>>', lambda e: self.load_library(self._lib_name()))
        lib.add(button(lib, 'Load', lambda: self.load_library(self._lib_name()), 'Load the chosen tune (note data '
                       'only: the library has no lyrics; you write your own).'))
        ttk.Label(f, text='From a MIDI file', style='Section.TLabel').grid(row=2, column=0, sticky='w', pady=(12, 0))
        mid = FlowRow(f, gap=6)
        mid.grid(row=3, column=0, sticky='ew', pady=(2, 0))
        mid.add(button(mid, 'Open MIDI…', self.open_midi, 'Choose a Standard MIDI File (.mid, .midi, .kar, .rmi). Its '
                       'tracks are listed next; chords are reduced to their top note.'))
        self.track_var = tk.StringVar()
        self.track_box = mid.add(combo(mid, self.track_var, [], 'The track to sing. Pick the one with the tune (often '
                                       'named Melody, Vocal or Lead; it usually has the most notes in a singable '
                                       'range).', width=34))
        self.track_box.bind('<<ComboboxSelected>>', lambda e: self._fill_channels())
        self.chan_var = tk.StringVar(value='all channels')
        self.chan_box = mid.add(combo(mid, self.chan_var, ['all channels'], 'Only the notes of this MIDI channel (a '
                                      'track can hold several instruments). Channel 10 is drums.', width=16))
        self.import_btn = mid.add(button(mid, 'Import', self.import_midi, 'Read the chosen track and channel as the '
                                         'melody (tempo, key and any lyrics syllables in the file come along).',
                                         style='Accent.TButton'))
        self.midi_label = wrap_label(ttk.Label(f, text='No MIDI file open.', style='Small.TLabel', justify='left'))
        self.midi_label.grid(row=4, column=0, sticky='ew', pady=(2, 0))
        ttk.Label(f, text='Notes (text notation)', style='Section.TLabel').grid(row=5, column=0, sticky='w',
                                                                               pady=(12, 0))
        self.notation = TextPanel(f, self.app, height=4, readonly=False, wrap='word', mono=True, width=30,
                                  tooltip='The melody as text: ' + sing.melody.NOTATION_HELP + ' A note is a name and '
                                          'octave (C4 = middle C, Bb3, F#5) and a length after "/": 1 whole, 2 half, '
                                          '4 quarter, 8 eighth; "." makes it 1.5 times longer. Press Use notes.')
        self.notation.grid(row=6, column=0, sticky='ew', pady=(2, 4))
        nr = FlowRow(f, gap=6)
        nr.grid(row=7, column=0, sticky='ew')
        nr.add(button(nr, 'Use notes', self.use_notation, 'Read the notes typed above as the melody. A mistake is '
                      'reported with the bad note.', style='Accent.TButton'))
        self.notation_msg = nr.add(ttk.Label(nr, text='', style='Small.TLabel'), gap=10)
        ttk.Label(f, text='Tempo and pitch', style='Section.TLabel').grid(row=8, column=0, sticky='w', pady=(12, 0))
        tr = FlowRow(f, gap=6)
        tr.grid(row=9, column=0, sticky='ew', pady=(2, 0))
        tr.add(ttk.Label(tr, text='Tempo'))
        self.tempo_var = tk.StringVar(value='100')
        self.tempo_box = tr.add(spin(tr, self.tempo_var, 20, 300, 1, 'Tempo in beats (quarter notes) per minute: '
                                     'higher is faster. 60-80 = slow, 100-120 = moderate, 160+ = fast.', width=6,
                                     command=self._tempo_changed))
        self.tempo_box.bind('<Return>', lambda e: self._tempo_changed())
        self.tempo_box.bind('<FocusOut>', lambda e: self._tempo_changed())
        tr.add(ttk.Label(tr, text='bpm'))
        tr.add(ttk.Label(tr, text='Transpose'), gap=16)
        self.mtrans_var = tk.StringVar(value='0')
        self.mtrans_box = tr.add(spin(tr, self.mtrans_var, -24, 24, 1, 'Move the whole melody up (+) or down (-) by '
                                      'semitones; +12 = an octave higher. The key follows. (Under 3 Voice & render '
                                      'the melody can also be fitted to the voice\'s range automatically.)', width=5,
                                      command=self._tempo_changed))
        self.mtrans_box.bind('<Return>', lambda e: self._tempo_changed())
        self.mtrans_box.bind('<FocusOut>', lambda e: self._tempo_changed())
        tr.add(ttk.Label(tr, text='semitones'))
        self.key_label = tr.add(ttk.Label(tr, text='', style='Small.TLabel'), gap=16)
        tip(self.key_label, 'The key of the melody after transposing (from the library entry or the MIDI file).')

    def _lib_name(self) -> str:
        t = self.lib_var.get()
        return next((n for title, n in self._lib_items if title == t), self._lib_items[0][1] if self._lib_items else '')

    def _lib_tip(self) -> str:
        name = self._lib_name()
        info = next((c for c in self.catalog if c['name'] == name), None)
        lines = ['Public-domain tunes (note data only). The chosen one:']
        if info:
            lines.append(melody_tip(info))
        return '\n'.join(lines)

    def load_library(self, name: str) -> None:
        sing = _sing()
        try:
            m = sing.melodies.get(name)
        except (KeyError, VoiceForgeError) as e:
            self.app.show_exception(e, 'loading the tune')
            return
        info = next((c for c in self.catalog if c['name'] == name), {})
        self.lib_var.set(info.get('title') or name)
        self._set_base(m, source='library: %s' % (info.get('title') or name), fill_notation=True, reset_controls=True)

    def open_midi(self) -> None:
        path = self.app.ask_open_file(title='Open a MIDI file', filetypes=[('MIDI files', '*.mid *.midi *.kar *.rmi'),
                                                                           ('All files', '*.*')])
        if not path:
            return
        try:
            info = _sing().midi_info(path)
        except (OSError, VoiceForgeError, ValueError) as e:
            self.app.show_exception(e, 'reading the MIDI file')
            return
        tracks = [t for t in info.get('tracks') or [] if int(t.get('n_notes') or 0) > 0]
        if not tracks:
            self.app.show_error('%s has no notes.' % os.path.basename(path))
            return
        self.midi_path, self.midi_info = path, dict(info, tracks=tracks)
        self.track_box.configure(values=[track_label(t) for t in tracks])
        best = max(tracks, key=lambda t: (int(t.get('n_melodic') or 0), int(t.get('n_notes') or 0)))
        self.track_var.set(track_label(best))
        self._fill_channels()
        self.midi_label.configure(text='%s: format %s, %d track%s with notes, %s bpm, %s/%s time.' % (
            os.path.basename(path), info.get('format'), len(tracks), '' if len(tracks) == 1 else 's',
            '%g' % float(info.get('tempo') or 120), *(tuple(info.get('time_signature') or (4, 4))[:2])))

    def _track(self) -> Optional[dict]:
        if not self.midi_info:
            return None
        label = self.track_var.get()
        return next((t for t in self.midi_info['tracks'] if track_label(t) == label), None)

    def _fill_channels(self) -> None:
        ch = channel_choices(self._track())
        self._chan_items = ch
        self.chan_box.configure(values=[l for l, _ in ch])
        self.chan_var.set(ch[0][0])

    def import_midi(self) -> None:
        t = self._track()
        if t is None or not self.midi_path:
            self.app.show_error('Open a MIDI file and choose a track first.')
            return
        ch = next((c for l, c in getattr(self, '_chan_items', []) if l == self.chan_var.get()), None)
        try:
            m = _sing().parse_midi(self.midi_path, track=int(t['index']), channel=ch,
                                   title=os.path.splitext(os.path.basename(self.midi_path))[0])
        except (OSError, VoiceForgeError, ValueError) as e:
            self.app.show_exception(e, 'importing the MIDI track')
            return
        if not m.sung_notes:
            self.app.show_error('That track and channel have no notes to sing.')
            return
        self._set_base(m, source='MIDI %s, %s' % (os.path.basename(self.midi_path), track_label(t)),
                       fill_notation=True, reset_controls=True)

    def use_notation(self) -> None:
        text = self.notation.get().strip()
        if not text:
            self.app.show_error('Type some notes first, for example: C4/4 D4/4 E4/2')
            return
        try:
            m = _sing().parse_notation(text, title=(self.base.title if self.base is not None else '') or 'My melody')
        except (VoiceForgeError, ValueError) as e:
            self.notation_msg.configure(text=str(e), style='Err.TLabel')
            self.app.show_exception(e, 'reading the notes')
            return
        if not m.sung_notes:
            self.app.show_error('The notation has no notes to sing.')
            return
        self.notation_msg.configure(text='%d notes read.' % len(m.sung_notes), style='Ok.TLabel')
        self._set_base(m, source='typed notes', reset_controls=True)

    def _tempo(self) -> float:
        try:
            v = float(self.tempo_var.get())
        except ValueError:
            v = float(self.base.tempo) if self.base is not None else 100.0
        return max(20.0, min(300.0, v))

    def _transpose(self) -> int:
        try:
            v = int(round(float(self.mtrans_var.get())))
        except ValueError:
            v = 0
        return max(-24, min(24, v))

    def _tempo_changed(self) -> None:
        if self.base is None:
            return
        try:
            self._apply_edits()
        except (VoiceForgeError, ValueError) as e:
            self.mtrans_var.set('0')
            self.app.show_exception(e, 'transposing')
            self._apply_edits()

    def _set_base(self, m: Any, source: Optional[str] = None, fill_notation: bool = False,
                  reset_controls: bool = False, keep_selection: bool = False, edited: bool = False) -> None:
        self.base = m
        if source is not None:
            self.source = source
        if edited:
            self.source = (self.source.split(' (edited)')[0] + ' (edited)') if self.source else 'edited'
            fill_notation = True
        if reset_controls:
            self.tempo_var.set('%g' % round(float(m.tempo), 2))
            self.mtrans_var.set('0')
        if fill_notation:
            try:
                self.notation.set(m.to_notation())
            except (VoiceForgeError, ValueError) as e:
                self.notation.set('')
                log.debug('no notation for this melody: %s', e)
        if not keep_selection:
            self.sel_note = None
        self._apply_edits()

    def _apply_edits(self) -> None:
        m = self.base.with_tempo(self._tempo())
        st = self._transpose()
        if st:
            m = m.transposed(st)
        self.melody = m
        self.lyric_melody = None
        self.melody_label.configure(text=melody_summary(m))
        self.key_label.configure(text='Key: %s' % m.key)
        tip(self.melody_label, 'The melody: %s. Source: %s.' % (melody_summary(m), self.source or '?'))
        if self.sel_note is not None and self.sel_note >= len(m.notes):
            self.sel_note = None
        self.select_note(self.sel_note)
        self._range_text()

    # ================================================================== step 2: lyrics
    def _build_lyrics_tab(self, f: ttk.Frame) -> None:
        from ...sing import lyrics
        self.tab_lyrics = f
        wrap_label(ttk.Label(f, text='Your words, one syllable per note. "_" holds the previous syllable over the next '
                                     'note, "%" leaves a note silent, "twin-kle" sets how a word is split. Spell '
                                     'sounds plainly ("dah", not "da"). Leave it empty to sing "ah".',
                             style='Small.TLabel', justify='left')).grid(row=0, column=0, sticky='ew')
        self.lyrics_panel = TextPanel(f, self.app, height=4, readonly=False, wrap='word', width=30,
                                      tooltip=lyrics.PARAM_HELP['text'] + ' Empty = no words: every note sings the '
                                              'Vowel of 3 Voice & render.')
        self.lyrics_panel.grid(row=1, column=0, sticky='ew', pady=(4, 6))
        self.lyrics_panel.text.bind('<<Modified>>', self._lyrics_modified)
        opts = FlowRow(f, gap=6)
        opts.grid(row=2, column=0, sticky='ew')
        opts.add(ttk.Label(opts, text='More syllables than notes'))
        self.overflow_var = tk.StringVar(value=lyrics.OVERFLOW[0])
        opts.add(combo(opts, self.overflow_var, list(lyrics.OVERFLOW), lyrics.PARAM_HELP['overflow'], width=9))
        opts.add(ttk.Label(opts, text='More notes than syllables'), gap=14)
        self.underflow_var = tk.StringVar(value=lyrics.UNDERFLOW[0])
        opts.add(combo(opts, self.underflow_var, list(lyrics.UNDERFLOW), lyrics.PARAM_HELP['underflow'], width=9))
        opts.add(ttk.Label(opts, text='Pronunciations from'), gap=14)
        self.phones_var = tk.StringVar(value='auto')
        opts.add(combo(opts, self.phones_var, ['auto', 'engine', 'python'], lyrics.PARAM_HELP['phones_source'],
                       width=8))
        for v in (self.overflow_var, self.underflow_var, self.phones_var):
            v.trace_add('write', lambda *a: self._lyrics_modified())
        act = FlowRow(f, gap=6)
        act.grid(row=3, column=0, sticky='ew', pady=(8, 0))
        self.syl_btn = act.add(button(act, 'Show syllables', self.preview_syllables, 'Split the words into syllables '
                                      'and give one to each note, as the singer will: the table below and the piano '
                                      'roll show the result. Uses the Microsoft engine\'s pronunciations when '
                                      'available (about a second).', style='Accent.TButton'))
        self.syl_info = act.add(ttk.Label(act, text='', style='Small.TLabel'), gap=10)
        tf = ttk.Frame(f)
        tf.grid(row=4, column=0, sticky='nsew', pady=(6, 0))
        tf.columnconfigure(0, weight=1)
        f.rowconfigure(4, weight=1)
        cols = (('n', '#', 40), ('note', 'Note', 60), ('beat', 'Beat', 60), ('len', 'Length', 60),
                ('syl', 'Syllable', 120), ('word', 'Word', 140))
        self.syl_tree = ttk.Treeview(tf, columns=[c[0] for c in cols], show='headings', height=8)
        for k, t, w in cols:
            self.syl_tree.heading(k, text=t)
            self.syl_tree.column(k, width=w, minwidth=36, stretch=k in ('syl', 'word'))
        self.syl_tree.grid(row=0, column=0, sticky='nsew')
        sb = ttk.Scrollbar(tf, orient='vertical', command=self.syl_tree.yview)
        sb.grid(row=0, column=1, sticky='ns')
        self.syl_tree.configure(yscrollcommand=sb.set)
        tip(self.syl_tree, 'Which syllable each note sings (after Show syllables): note number, pitch, start beat, '
                           'length in beats, the syllable ("held" = a syllable carried over from the previous note, '
                           '"vowel" = no words left, the default vowel) and its word.')

    def _lyrics(self) -> str:
        return ' '.join(self.lyrics_panel.get().split())

    def _lyrics_key(self) -> str:
        m = self.melody
        return repr((m.to_notation() if m is not None else None, self._lyrics(), self.overflow_var.get(),
                     self.underflow_var.get(), self.phones_var.get()))

    def _lyrics_modified(self, _e=None) -> None:
        try:
            self.lyrics_panel.text.edit_modified(False)
        except tk.TclError:
            pass
        if self.lyric_melody is not None and self.lyric_key != self._lyrics_key():
            self.lyric_melody = None
            self.draw_roll()

    def preview_syllables(self) -> None:
        if self.melody is None:
            self.app.show_error('Load a melody first.')
            return
        text = self._lyrics()
        m = self.melody
        kw = dict(overflow=self.overflow_var.get(), underflow=self.underflow_var.get(),
                  phones_source=self.phones_var.get())
        key = self._lyrics_key()

        def work(job):
            job.progress(None, 'splitting the words into syllables')
            if not text:
                return m.copy()
            return _sing().assign_lyrics(m, text, **kw)

        def done(lm) -> None:
            self.lyric_melody, self.lyric_key = lm, key
            self._fill_syllables(lm)
            self.draw_roll()
        self.app.run_job('assigning the lyrics', work, done, busy=[self.syl_btn])

    def _fill_syllables(self, lm: Any) -> None:
        t = self.syl_tree
        t.delete(*t.get_children())
        rows = syllable_rows(lm)
        for r in rows:
            t.insert('', 'end', values=r)
        words = len({n.word_index for n in lm.notes if n.word_index >= 0})
        extra = len(lm.sung_notes) - len(self.melody.sung_notes)
        more = ''
        if extra > 0:
            more = '; the melody was repeated or split to fit all the words (%d more notes)' % extra
        elif extra < 0:
            more = '; the song ends with the words (%d notes of the melody are left out)' % -extra
        self.syl_info.configure(text='%d notes, %d words%s.' % (len(rows), words, more))

    # ================================================================== step 3: voice and render
    def _build_render_tab(self, f: ttk.Frame) -> None:
        sing = _sing()
        self.tab_render = f
        vr = FlowRow(f, gap=6)
        vr.grid(row=0, column=0, sticky='ew')
        vr.add(ttk.Label(vr, text='Singer'))
        self.voice_var = tk.StringVar()
        self.voice_box = vr.add(combo(vr, self.voice_var, [], self._voice_tip, width=36))
        self.voice_box.bind('<<ComboboxSelected>>', lambda e: self._voice_changed())
        vr.add(button(vr, 'Open .vce…', self.open_vce, 'Open a Microsoft voice file (.vce), for example one you '
                      'designed, and let it sing.'))
        pr = FlowRow(f, gap=6)
        pr.grid(row=1, column=0, sticky='ew', pady=(6, 0))
        pr.add(ttk.Label(pr, text='Path'))
        self.engine_var = tk.StringVar(value=ENGINE_LABELS['auto'][0])
        self.engine_box = pr.add(combo(pr, self.engine_var, [], self._engine_tip, width=30))
        self.engine_box.bind('<<ComboboxSelected>>', lambda e: self._update_exact_only())
        self.range_label = wrap_label(ttk.Label(f, text='', style='Small.TLabel', justify='left'))
        self.range_label.grid(row=2, column=0, sticky='ew', pady=(4, 0))
        tip(self.range_label, 'The pitch range where this voice sings well, and how the melody is moved into it. '
                              'Microsoft voices sing near their own pitch (each period stays within half to double '
                              'of the stored one); design a higher or lower voice for more range.')
        fr = FlowRow(f, gap=6)
        fr.grid(row=3, column=0, sticky='ew', pady=(6, 0))
        fr.add(ttk.Label(fr, text='Fit to the voice'))
        self.fit_var = tk.StringVar(value=FIT_CHOICES[0][1])
        self.fit_box = fr.add(combo(fr, self.fit_var, [l for _, l in FIT_CHOICES], self._fit_tip, width=20))
        self.fit_box.bind('<<ComboboxSelected>>', lambda e: self._fit_changed())
        self.semi_var = tk.StringVar(value='0')
        self.semi_box = fr.add(spin(fr, self.semi_var, -36, 36, 1, 'Semitones added to the melody as written when Fit '
                                    'to the voice is "as written, plus": 0 = exactly the written notes, -12 = an octave '
                                    'lower.', width=5, command=self._range_text))
        fr.add(ttk.Label(fr, text='Vowel'), gap=14)
        self.vowel_var = tk.StringVar(value='%s (%s)' % VOWELS[0])
        fr.add(combo(fr, self.vowel_var, ['%s (%s)' % v for v in VOWELS], next(p['help'] for p in sing.PARAMS
                                                                               if p['key'] == 'vowel'), width=14))
        self.sliders: Dict[str, ParamSlider] = {}
        sf = ttk.Frame(f)
        sf.grid(row=4, column=0, sticky='ew', pady=(6, 0))
        sf.columnconfigure(0, weight=1)
        specs = {p['key']: p for p in sing.PARAMS}
        for r, k in enumerate(SLIDER_KEYS):
            p = specs[k]
            unit = {'semitones': 'st', 'x': '×'}.get(p['unit'], p['unit'])
            s = ParamSlider(sf, p['label'], float(p['min']), float(p['max']), float(p['default']), _STEPS.get(k, 0.01),
                            unit=unit, help=p['help'], label_width=16, ext=extreme_range(p))
            s.grid(row=r, column=0, sticky='ew', pady=1)
            self.sliders[k] = s
        # Sing, Cancel and the progress stay in view under the page (round-3 review: at 1024 x 700 the button was
        # below the sliders)
        act = FlowRow(self.action_bar(), gap=6)
        act.grid(row=0, column=0, sticky='ew')
        self.sing_btn = act.add(button(act, '♪ Sing', self.render, 'Render the song with the singer (in the '
                                       'background; the bar shows the progress, Cancel stops it) and play it. A 20-35 '
                                       's song takes about 2-12 s.', style='Accent.TButton'))
        self.cancel_btn = act.add(button(act, 'Cancel', self.cancel_render, 'Stop the running render.'))
        self.progress = act.add(ttk.Progressbar(act, orient='horizontal', mode='determinate', maximum=1.0, length=160))
        tip(self.progress, 'Progress of the render.')
        self.progress_msg = act.add(ttk.Label(act, text='', style='Small.TLabel'))
        self.cancel_btn.state(['disabled'])
        self.player = ClipPlayer(f, self.app, 'Song', 'the song')
        self.player.grid(row=6, column=0, sticky='ew', pady=(8, 2))
        self.wave = tk.Canvas(f, height=70, width=240, highlightthickness=1, borderwidth=0)
        self.wave._vf_role = 'plot'
        self.wave.grid(row=7, column=0, sticky='ew')
        tip(self.wave, 'Spectrogram of the song: the sung notes show as stacks of horizontal lines (the harmonics) '
                       'that step up and down with the melody.')
        self.messages = TextPanel(f, self.app, height=4, width=30, tooltip='Notes from the singer: transposition, '
                                  'notes outside the voice\'s range, clipping, which method was used, and the measured '
                                  'pitch accuracy.')
        self.messages.grid(row=8, column=0, sticky='ew', pady=(6, 0))
        ex = FlowRow(f, gap=6)
        ex.grid(row=9, column=0, sticky='ew', pady=(6, 0))
        self.verify_btn = ex.add(button(ex, 'Measure accuracy', self.measure, 'Measure the pitch of every sung note in '
                                        'the render and compare it with the melody (in cents; 100 cents = a '
                                        'semitone). Takes up to a second.'))
        self.lwv_btn = ex.add(button(ex, 'Export LWV…', self.export_lwv, 'Save the song as an LWV lip-sync file: an MS '
                                     'Agent character plays it with its mouth following the sung phones '
                                     '(Character.Speak "", "song.lwv").'))
        self.midi_btn = ex.add(button(ex, 'Export MIDI…', self.export_midi, 'Save the melody as sung (after '
                                      'transposition, with the syllables as MIDI lyrics) as a MIDI file.'))
        self.json_btn = ex.add(button(ex, 'Save timeline…', self.export_timeline, 'Save the timeline as JSON: every '
                                      'note, syllable, word and phone with its time.'))
        self.tags_btn = ex.add(button(ex, 'Copy tagged text', self.copy_tagged, 'After a render on the "engine tags" '
                                      'path: copy the song as SAPI 4 tagged text (\\Pit=\\ \\Spd=\\ \\Pau=\\), to sing '
                                      'live in MS Agent with Character.Speak. Word-level pitch only; it sounds best '
                                      'with a monotone variant of the voice.'))
        ag = ttk.LabelFrame(f, text='MS Agent', padding=8)
        ag.grid(row=10, column=0, sticky='ew', pady=(10, 0))
        ag.columnconfigure(0, weight=1)
        ar = FlowRow(ag, gap=6)
        ar.grid(row=0, column=0, sticky='ew')
        ar.add(ttk.Label(ar, text='Character'))
        self.char_var = tk.StringVar(value='Merlin')
        self.char_box = ar.add(combo(ar, self.char_var, [], 'The MS Agent character that sings (from '
                                     'C:\\Windows\\msagent\\chars).', width=16))
        self.agent_btn = ar.add(button(ar, '♪ Sing in MS Agent', self.sing_in_agent, self._agent_tip,
                                       style='Accent.TButton'))
        self.agent_state = wrap_label(ttk.Label(ag, text='The song is sent as an LWV lip-sync file: no install needed. '
                                                         'The character appears on the desktop while it sings.',
                                                style='Small.TLabel', justify='left'))
        self.agent_state.grid(row=1, column=0, sticky='ew', pady=(4, 0))
        self._result_buttons()
        self._draw_wave()

    def _voice_tip(self) -> str:
        why = self.voice_lists.get('why') or {}
        lines = ['Who sings: Sam, Mary, Mike and the Microsoft voices open in VoiceForge sing exactly; TruVoice '
                 'speakers and TTS3000 voices sing through PSOLA (approximate); the Wave Synth\'s presets make '
                 'every note themselves.']
        for name, label in (('truvoice', 'TruVoice'), ('tts3000', 'TTS3000')):
            if why.get(name):
                lines.append('%s is not listed: %s.' % (label, str(why[name]).rstrip('.')))
        return '\n'.join(lines)

    def _engine_tip(self) -> str:
        return 'How the song is made:\n' + '\n'.join('• %s: %s' % (ENGINE_LABELS[k][0], ENGINE_LABELS[k][1])
                                                    for k in ('auto', 'exact', 'engine', 'psola', 'wavesynth'))

    def _fit_tip(self) -> str:
        return ('How the melody is moved into the singer\'s range before singing:\n• auto: by whole octaves (the tune '
                'keeps its key);\n• fit: by any number of semitones, to fit as many notes as possible;\n• as written, plus: '
                'the notes as they are plus the semitones on the right (notes outside the range are sung as close as '
                'the voice allows and listed in the notes).')

    def _agent_tip(self) -> str:
        from .effects import agent_available
        ok, why = agent_available()
        base = ('Render the song when needed and let the character sing it with lip-sync (the mouth follows the '
                'sung phones). Takes the length of the song plus about 3 s.')
        return base + ('\nNot available: %s.' % why if not ok else '')

    def _engine_key(self) -> str:
        label = self.engine_var.get()
        return next((k for k, (l, _) in ENGINE_LABELS.items() if l == label), 'auto')

    def _fit_mode(self) -> str:
        label = self.fit_var.get()
        return next((k for k, l in FIT_CHOICES if l == label), 'auto')

    def _fit_changed(self) -> None:
        self.semi_box.state(['!disabled'] if self._fit_mode() == 'manual' else ['disabled'])
        self._range_text()

    def _semis(self) -> int:
        try:
            return max(-36, min(36, int(round(float(self.semi_var.get())))))
        except ValueError:
            return 0

    def _vowel(self) -> str:
        return self.vowel_var.get().split(' ')[0] or 'AA1'

    # ------------------------------------------------------------------ voices
    def _load_voices(self) -> None:
        def done(res: Dict[str, Any]) -> None:
            self.voice_lists = res
            self._refresh_voices()
            chars = res.get('characters') or agent_characters()
            self.char_box.configure(values=chars)
            if chars and self.char_var.get() not in chars:
                self.char_var.set(default_character(chars))
        self._refresh_voices()
        self._fit_changed()
        self.app.run_job('listing the singers', lambda job: load_voice_lists(), done, cancellable=False)

    def _refresh_voices(self) -> None:
        cur = self.voice_key()
        self._voice_items = voice_choices(self.app.session, self.voice_lists.get('truvoice') or [],
                                          self.voice_lists.get('tts3000') or []) + wavesynth_choices()
        self.voice_box.configure(values=[l for l, _ in self._voice_items])
        keys = [k for _, k in self._voice_items]
        if cur not in keys:
            cur = 'ms:stock:mary' if 'ms:stock:mary' in keys else (keys[0] if keys else None)
        self.voice_var.set(next((l for l, k in self._voice_items if k == cur), ''))
        self._voice_changed()

    def voice_key(self) -> Optional[str]:
        label = self.voice_var.get()
        return next((k for l, k in self._voice_items if l == label), None)

    def set_voice(self, key: str) -> None:
        if key not in [k for _, k in self._voice_items]:
            raise KeyError('voice %r is not available here' % key)
        self.voice_var.set(next(l for l, k in self._voice_items if k == key))
        self._voice_changed()

    def _voice_changed(self) -> None:
        key = self.voice_key()
        kind = split_voice_key(key)[0] if key else 'ms'
        labels = [ENGINE_LABELS[k][0] for k in engine_choices(kind)]
        self.engine_box.configure(values=labels)
        if self.engine_var.get() not in labels:
            self.engine_var.set(labels[0])
        self._range_text()
        self._update_exact_only()
        if key and key not in self._ranges:
            self._compute_range(key)

    def sings_exact(self) -> bool:
        """Will the song be made by the 'exact' path (the chosen path, or 'auto' with a Microsoft voice)?"""
        key = self.voice_key()
        kind = split_voice_key(key)[0] if key else 'ms'
        path = self._engine_key()
        return path == 'exact' or (path == 'auto' and kind == 'ms')

    def _update_exact_only(self) -> None:
        on = self.sings_exact()
        for k in EXACT_ONLY:
            sl = getattr(self, 'sliders', {}).get(k)
            if sl is not None:
                sl.set_enabled(on)

    def _singer(self, key: str) -> Any:
        """The voice argument of voiceforge.sing for a voice key (resolved on the Tk thread)."""
        kind, value = split_voice_key(key)
        if kind == 'ms':
            return self.app.session.voice_for(value)
        return '%s:%s' % (kind, value)

    def _compute_range(self, key: str) -> None:
        kind, value = split_voice_key(key)
        session = self.app.session

        def work(job):
            # a stock voice loads here (about a second the first time), not on the Tk thread
            voice = session.voice_for(value) if kind == 'ms' else '%s:%s' % (kind, value)
            return _sing().voice_range(voice)

        def done(r: dict) -> None:
            self._ranges[key] = r
            self._range_text()

        def failed(job) -> None:
            self._ranges[key] = {'error': str(job.error)}
            self._range_text()
        self._ranges[key] = {}                           # being measured
        self.app.run_job('measuring the voice\'s range', work, done, on_error=failed, cancellable=False)

    def _range_text(self) -> None:
        if not hasattr(self, 'range_label'):
            return
        key = self.voice_key()
        r = self._ranges.get(key or '')
        m = self.melody
        if not r:
            self.range_label.configure(text='Measuring the voice\'s range…' if key else 'Choose a singer.')
            return
        if 'error' in r:
            self.range_label.configure(text='The range of this voice could not be measured: %s' % r['error'])
            return
        text = 'Comfortable range: %s to %s.' % (r['low_name'], r['high_name'])
        if m is not None and m.sung_notes:
            sing = _sing()
            lo, hi = m.pitch_range()
            mode = self._fit_mode()
            try:
                from ...sing.render import choose_transpose
                st = choose_transpose(m, r['low_hz'], r['high_hz'], None, mode if mode != 'manual' else self._semis())
            except (ValueError, VoiceForgeError):
                st = 0
            out = sum(1 for n in m.sung_notes if not r['low'] <= n.pitch + st <= r['high'])
            text += ' The melody spans %s to %s' % (sing.note_name(lo), sing.note_name(hi))
            if st:
                text += '; it will be sung %d semitone%s %s (%s to %s)' % (
                    abs(st), '' if abs(st) == 1 else 's', 'higher' if st > 0 else 'lower', sing.note_name(lo + st),
                    sing.note_name(hi + st))
            text += '.'
            if out:
                text += ' %d note%s outside the range: they are sung as close as the voice allows.' % (
                    out, '' if out == 1 else 's')
        self.range_label.configure(text=text)

    def open_vce(self) -> None:
        path = self.app.ask_open_file(title='Open a Microsoft voice', filetypes=[('Microsoft SAPI 4 voice', '*.vce'),
                                                                                 ('All files', '*.*')])
        if not path:
            return

        def done(e) -> None:
            self._refresh_voices()
            try:
                self.set_voice('ms:' + e.id)
            except KeyError:
                pass
        self.app.open_path(path, make_current=False, on_done=done)

    def on_show(self) -> None:
        self.update_idletasks()

    def on_session(self, event: str) -> None:
        self._refresh_voices()

    # ------------------------------------------------------------------ render
    def params(self) -> Dict[str, Any]:
        """The render parameters (keys of voiceforge.sing.PARAMS) from the controls."""
        p: Dict[str, Any] = {k: float(s.value) for k, s in self.sliders.items()}
        p['transpose'] = transpose_value(self._fit_mode(), self._semis())
        p['vowel'] = self._vowel()
        return p

    def _render_key(self) -> str:
        m = self.melody
        return repr((self.voice_key(), m.to_notation() if m is not None else None, self._lyrics(),
                     self.overflow_var.get(), self.underflow_var.get(), self.phones_var.get(), self._engine_key(),
                     sorted(self.params().items())))

    def is_stale(self) -> bool:
        return self.result is None or self.result_key != self._render_key()

    def render(self, then: Optional[Any] = None, play: bool = True) -> None:
        if self.melody is None or not self.melody.sung_notes:
            self.app.show_error('Load a melody first (1 Melody).')
            return
        key = self.voice_key()
        if not key:
            self.app.show_error('Choose a singer first.')
            return
        try:
            voice = self._singer(key)
        except Exception as e:                           # noqa: BLE001
            self.app.show_exception(e, 'loading the voice')
            return
        melody, text = self.melody, self._lyrics() or None
        engine, params = self._engine_key(), self.params()
        lyr = dict(overflow=self.overflow_var.get(), underflow=self.underflow_var.get(),
                   phones_source=self.phones_var.get())
        rkey = self._render_key()

        def work(job):
            job.progress(0.0, 'starting')
            return _sing().render_result(voice, melody, engine=engine, text=text,
                                         progress=lambda f, msg=None: job.progress(f, msg),
                                         cancel=lambda: job.cancelled, **lyr, **params)

        def done(res) -> None:
            self._job = None
            self._progress_done()
            self.result, self.result_key = res, rkey
            self._show_result()
            if play:
                self.app.play(res.pcm, res.rate)
            if then is not None:
                then()

        def failed(job) -> None:
            self._job = None
            self._progress_done()
            if job.cancelled or 'cancelled' in str(job.error).lower():
                self.app.set_status('singing cancelled')
                return
            self.app.show_job_error(job)
        job = self.app.run_job('singing', work, done, on_error=failed, busy=[self.sing_btn, self.agent_btn, self.lwv_btn])
        if job.status == 'running':                      # (tests run jobs synchronously: already finished)
            self._job = job
            self.cancel_btn.state(['!disabled'])
            self.progress.configure(value=0)
            self.after(100, self._poll_progress)
        elif job.status == 'cancelled':
            self._progress_done()

    def _poll_progress(self) -> None:
        j = self._job
        if j is None or j.status != 'running':
            if j is not None and j.status == 'cancelled':
                self._job = None
                self._progress_done()
                self.app.set_status('singing cancelled')
            return
        try:
            self.progress.configure(value=j.fraction or 0.0)
            self.progress_msg.configure(text=j.message or '')
            self.after(100, self._poll_progress)
        except tk.TclError:                              # the window is closing
            return

    def _progress_done(self) -> None:
        try:
            self.cancel_btn.state(['disabled'])
            self.progress.configure(value=0)
            self.progress_msg.configure(text='')
        except tk.TclError:
            pass

    def cancel_render(self) -> None:
        if self._job is not None:
            self.app.jobs.cancel(self._job)

    def _show_result(self) -> None:
        from ..audio import level_dbfs
        res = self.result
        if res is None:
            return
        tl = res.timeline
        self.player.set_clip(res.pcm, res.rate, info='%.1f s, %s path' % (res.seconds, tl.engine),
                             name='%s %s' % (self.melody.title or 'song', tl.voice))
        lines = ['%s sang %s: %.1f s at %d Hz, %s path, peak %.1f dBFS.' % (
            tl.voice, self.melody.title or 'the melody', res.seconds, res.rate, tl.engine, level_dbfs(res.pcm))]
        if tl.transpose:
            lines.append('Transposed by %+d semitones.' % tl.transpose)
        lines += list(tl.messages)
        self.messages.set('\n'.join(lines))
        self._draw_wave()
        self._result_buttons()

    def _result_buttons(self) -> None:
        st = ['!disabled'] if self.result is not None else ['disabled']
        for b in (self.verify_btn, self.midi_btn, self.json_btn):
            b.state(st)
        tagged = bool(self.result is not None and getattr(self.result.timeline, 'tagged_text', ''))
        self.tags_btn.state(['!disabled'] if tagged else ['disabled'])
        from .effects import agent_available
        if not getattr(self, '_agent_ok', None):
            self._agent_ok = agent_available()
        if not self._agent_ok[0]:
            self.agent_btn.state(['disabled'])
            self.agent_state.configure(text='Sing in MS Agent is not available: %s. Export LWV still works.'
                                       % self._agent_ok[1])

    def _draw_wave(self) -> None:
        c = self.colors
        if self.result is None:
            plots.draw_message(self.wave, 'press Sing', c)
        else:
            plots.draw_spectrogram(self.wave, self.result.pcm, self.result.rate, c, self.app.theme.dark,
                                   max_hz=min(4000.0, self.result.rate / 2.0))

    def on_theme(self) -> None:
        self.draw_roll()
        self._draw_wave()

    def measure(self) -> None:
        res = self.result
        if res is None:
            return

        def done(rep: dict) -> None:
            self.messages.append('\n' + accuracy_text(rep))
        self.app.run_job('measuring the pitch accuracy', lambda job: _sing().verify(res.pcm, res.rate, res.timeline),
                         done, busy=[self.verify_btn])

    # ------------------------------------------------------------------ exports and MS Agent
    def _ensure(self, then) -> bool:
        """True when the render is current; otherwise render first and call ``then`` afterwards."""
        if self.is_stale():
            self.render(then=then, play=False)
            return False
        return True

    def export_lwv(self) -> None:
        if not self._ensure(self.export_lwv):
            return
        from ... import cli
        from ...agent import lwv
        res = self.result
        path = self.app.ask_save_file(title='Save the song as an LWV lip-sync file', defaultextension='.lwv',
                                      filetypes=[('MS Agent lip-sync wave', '*.lwv'), ('All files', '*.*')],
                                      initialfile=cli.slug(self.melody.title or 'song') + '.lwv')
        if not path:
            return
        try:
            lwv.write_lwv(path, res.pcm, res.rate, None, sing_lwv_timeline(res.timeline))
        except (OSError, VoiceForgeError, ValueError) as e:
            self.app.show_exception(e, 'writing the LWV file')
            return
        self.app.set_status('saved %s' % path)

    def export_midi(self) -> None:
        res = self.result
        if res is None:
            return
        from ... import cli
        path = self.app.ask_save_file(title='Save the melody as sung', defaultextension='.mid',
                                      filetypes=[('MIDI file', '*.mid')],
                                      initialfile=cli.slug(self.melody.title or 'song') + '.mid')
        if not path:
            return
        try:
            _sing().write_midi(res.timeline.melody or self.melody, path)
        except (OSError, VoiceForgeError, ValueError) as e:
            self.app.show_exception(e, 'writing the MIDI file')
            return
        self.app.set_status('saved %s' % path)

    def export_timeline(self) -> None:
        res = self.result
        if res is None:
            return
        from ... import cli
        path = self.app.ask_save_file(title='Save the timeline', defaultextension='.json',
                                      filetypes=[('Timeline (JSON)', '*.json')],
                                      initialfile=cli.slug(self.melody.title or 'song') + '.timeline.json')
        if not path:
            return
        with open(path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(res.timeline.to_json())
        self.app.set_status('saved %s' % path)

    def copy_tagged(self) -> None:
        res = self.result
        text = getattr(res.timeline, 'tagged_text', '') if res is not None else ''
        if not text:
            self.app.show_error('Render with the "engine tags" path first: only it makes tagged text.')
            return
        from ..widgets import copy_text
        copy_text(self, text)
        self.app.set_status('copied the tagged text (%d characters)' % len(text))

    def sing_in_agent(self) -> None:
        from .effects import agent_available
        ok, why = agent_available()
        if not ok:
            self.app.show_error('MS Agent is not available: %s.' % why)
            return
        if not self._ensure(self.sing_in_agent):
            return
        from ...agent import msagent
        res = self.result
        char = self.char_var.get().strip() or 'Merlin'
        tl = sing_lwv_timeline(res.timeline)
        words = bool(tl and tl['words'])
        pcm, rate, secs = res.pcm, res.rate, res.seconds

        def work(job):
            job.progress(None, '%s is singing' % char)
            return msagent.speak(char, audio=(pcm, rate), timeline=tl, balloon=words, timeout=agent_timeout(secs),
                                 cancel=lambda: job.cancelled)

        def done(r) -> None:
            if r.ok:
                self.agent_state.configure(text='%s sang the song (%.1f s).' % (char, secs))
                self.app.set_status('%s sang %.1f s with lip-sync' % (char, secs))
            else:
                self.app.show_error('MS Agent could not sing: %s' % (r.error or 'unknown error'), details=r.stderr or '')
        self.app.run_job('singing in MS Agent', work, done, busy=[self.agent_btn, self.sing_btn])
