"""Adapt: make a voice sound more like you from sentences you record.

The workflow (ARCHITECTURE 17, :mod:`voiceforge.ms.encoder` and :mod:`voiceforge.ms.adapt_script`):

1. choose the base voice closest to yours;
2. get the sentences to read: the starter list, or a **guided script** that VoiceForge picks for the
   base voice so the sound units MS Agent text uses most are covered first (:func:`make_script`);
3. record each sentence (select it, Record; Re-record replaces the take), or load WAV + .txt files;
4. Adapt: VoiceForge renders the base voice saying the same sentences, estimates pitch, vocal tract,
   tilt, tempo, level and per-class spectra, and (optionally) cuts your takes into the engine's units.
   Progress and Cancel work at every stage; settings come from ``encoder.ADAPT_PARAMS``;
5. listen before (base voice) / after (adapted) / you, read the per-unit quality list, and re-record
   the sentences the report lists; a re-run with only Blend or the threshold changed reuses the
   caches and is quick.

Takes live in memory until "Save takes…" writes them as WAV + .txt pairs (the same layout
"Load folder…" and ``voiceforge adapt --recordings`` read); the quit guard lists unsaved takes.
"""
from __future__ import annotations

import os
import tkinter as tk
from tkinter import ttk
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from ... import cli
from ...errors import VoiceForgeError
from ..tooltip import tip
from ..widgets import (ClipPlayer, FlowRow, ParamSlider, RecorderDialog, TextPanel, VoiceChooser, button, check,
                       combo, entry, fit_notebook, spin, wrap_label)
from .base import Page

__all__ = ['AdaptPage', 'PROMPTS', 'unit_rows', 'rerecord_rows', 'summary_lines', 'measured_lines',
           'rerecord_reason']

#: starter sentences to read aloud (original, chosen to cover many English sounds)
PROMPTS = [
    'My friend Paula bought a yellow kite at the market on Tuesday.',
    'Seven quiet ships drifted past the old lighthouse.',
    'Would you like cheese, jam or honey with your toast?',
    'The garden gnome stood beside a very large pumpkin.',
    'Thanks for waiting; the next train leaves at nine fifteen.',
    'Zebras and giraffes share the shade of a thorny tree.',
    'Please turn the music down before the baby wakes up.',
    'Our robot vacuum chased the cat around the kitchen.',
]


def _f(x: Any, fmt: str = '%.2f', default: str = '') -> str:
    try:
        return fmt % float(x)
    except (TypeError, ValueError):
        return default


def unit_rows(report: Optional[dict]) -> List[dict]:
    """``report['units']`` of :func:`voiceforge.ms.encoder.adapt_voice`, worst score first."""
    rows = [u for u in (report or {}).get('units') or [] if isinstance(u, dict)]
    return sorted(rows, key=lambda u: (float(u.get('score', 1.0) if u.get('score') is not None else 1.0),
                                       str(u.get('label', ''))))


def rerecord_rows(report: Optional[dict]) -> List[dict]:
    """``report['rerecord']``: the takes to record again, worst first."""
    rows = [r for r in (report or {}).get('rerecord') or [] if isinstance(r, dict)]
    return sorted(rows, key=lambda r: float(r.get('worst_score', 1.0) if r.get('worst_score') is not None else 1.0))


def _hz(d: Any) -> str:
    d = d if isinstance(d, dict) else {}
    return _f(d.get('f0_median_hz', d.get('f0_median')), '%.0f', '?')


def measured_lines(report: Optional[dict], limit: int = 6) -> List[str]:
    """One line per measured sentence: the whole sentence in quotes, then its figures after a colon
    (the command line's column layout cut each sentence and ran it into the numbers)."""
    out = []
    for m in ((report or {}).get('measured') or [])[:limit]:
        if not isinstance(m, dict):
            continue
        out.append('"%s": pitch (F0) you %s Hz, before %s Hz, after %s Hz; spectral distance %s -> %s.' % (
            ' '.join(str(m.get('text') or '').split()), _hz(m.get('recording')), _hz(m.get('base')),
            _hz(m.get('adapted')), _f(m.get('cepstral_distance_base')), _f(m.get('cepstral_distance_adapted'))))
    return out


def rerecord_reason(r: dict) -> str:
    """Why a take should be recorded again, in words (the 'Why' column of Record again)."""
    if r.get('reason') == 'transcript':
        return 'Does not say its transcript: none of its units were used'
    msg = r.get('message')
    if msg:
        return str(msg)[:1].upper() + str(msg)[1:]
    return 'Units scored too low'


def summary_lines(report: Optional[dict]) -> List[str]:
    """Plain lines for the Summary tab: the estimate, the measured sentences, how many recorded units were
    used, takes left out for their transcript, timing."""
    rep = report or {}
    lines = [ln.strip() for ln in cli.adapt_summary_lines({k: v for k, v in rep.items() if k != 'measured'})
             if not ln.strip().startswith('replaced units')]
    lines += measured_lines(rep)
    bad = [r for r in rep.get('rerecord') or [] if isinstance(r, dict) and r.get('reason') == 'transcript']
    if bad:
        lines.append('Left out (they do not seem to say their transcript): %s.'
                     % ', '.join(str(r.get('recording', '?')) for r in bad))
    rep_u = rep.get('replaced') if isinstance(rep.get('replaced'), dict) else None
    if rep_u:
        used = rep_u.get('units', rep_u.get('used'))
        lines.append('Recorded units used: %s of %s scored (%s fell back to the converted stock unit); median score '
                     '%s, median SNR %s dB; blend %s.' % (used, rep_u.get('scored', '?'), rep_u.get('fallback', 0),
                                                       _f(rep_u.get('score_median')), _f(rep_u.get('snr_db_median'),
                                                                                         '%.1f'),
                                                       _f(rep_u.get('blend'))))
    t = rep.get('timing')
    if isinstance(t, dict) and t:
        stages = {k: float(v) for k, v in t.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
        total = stages.pop('total', None)               # the encoder's own total: never add it to the stages
        if total is None:
            total = sum(stages.values())
        parts = ', '.join('%s %.0f s' % (k, v) for k, v in stages.items() if v >= 0.5)
        lines.append('Time: %.0f s%s.' % (total, ' (%s)' % parts if parts else ''))
    return lines


#: extreme-mode ranges of the Adapt sliders the encoder does not describe itself. The encoder takes any
#: strength and keeps the design it makes inside what the engine plays (and the per-sound shifts in order), so
#: past 2 the voice turns into a caricature of you. Blend and the quality threshold are fractions (a mix and a
#: score): they keep 0..1.
EXTREME_RANGES: Dict[str, Tuple[float, float]] = {'strength': (0.0, 4.0)}


def extreme_range(key: str, spec: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    """The extreme-mode range of an Adapt slider: the encoder's ``extreme_min`` / ``extreme_max`` when it gives
    them, else :data:`EXTREME_RANGES`; None = the slider keeps its range."""
    if spec.get('extreme_min') is not None and spec.get('extreme_max') is not None:
        return float(spec['extreme_min']), float(spec['extreme_max'])
    return EXTREME_RANGES.get(key)


class AdaptPage(Page):
    key = 'adapt'
    title = 'Adapt'
    subtitle = ('Record a few sentences: VoiceForge moves a stock voice towards yours and can use your takes as its '
                'sound units.')
    help_topic = 'adapting'
    nav_tip = '"Sounds like me": adapt a stock voice to sentences you record, with a guided prompt list.'

    def build(self, body: ttk.Frame) -> None:
        from ...ms import adapt_script, encoder
        self.P = encoder.ADAPT_PARAMS
        self.SP = adapt_script.SCRIPT_PARAMS
        self.rows: List[Dict[str, Any]] = []            # every sentence: prompt / take / both
        self.script = None
        self.script_tree: Optional[str] = None
        self.report: Optional[dict] = None
        self.result_voice = None
        self._job = None
        body.columnconfigure(0, weight=3)
        body.columnconfigure(1, weight=2)
        body.rowconfigure(1, weight=1)
        top = FlowRow(body, gap=18)
        top.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 8))
        self.base = top.add(VoiceChooser(top, self.app, 'Base voice:', 'The voice to move towards your recordings. '
                                         'Pick the closest one: Mike or Sam for a male voice, Mary for a female voice. '
                                         'A guided script is made for this voice.',
                                         follow_current=False, width=26, on_change=lambda ref: self._base_changed()))
        nm = top.add(ttk.Frame(top))
        ttk.Label(nm, text='New name:').pack(side='left', padx=(0, 6))
        self.name = tk.StringVar()
        entry(nm, self.name, 'Name of the adapted voice (empty = "<base> Adapted").', width=22).pack(side='left')
        self._build_left(body)
        self._build_right(body)
        for p in PROMPTS:
            self._new_row(p, origin='starter')
        self._fill_tree()
        self._units_toggled()
        self._script_note('Starter sentences. "Make guided script" picks sentences for the base voice that cover the '
                          'sounds MS Agent text uses most.')

    # ------------------------------------------------------------------ layout
    def _build_left(self, body: ttk.Frame) -> None:
        left = ttk.Frame(body)
        left.grid(row=1, column=0, sticky='nsew', padx=(0, 16))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(5, weight=1)                  # the sentence list takes the spare height
        ttk.Label(left, text='Sentences to record', style='Section.TLabel').grid(row=0, column=0, sticky='w')
        gs = FlowRow(left, gap=6)
        gs.grid(row=1, column=0, sticky='ew', pady=(4, 2))
        self.n_prompts = tk.StringVar(value=str(self.SP['n']['default']))
        nf = gs.add(ttk.Frame(gs))
        spin(nf, self.n_prompts, self.SP['n']['min'], self.SP['n']['max'], 1, '%s (%d to %d). 20 is a good start; '
             '40 covers about three quarters of the units typical text uses.' % (
                 self.SP['n']['help'], self.SP['n']['min'], self.SP['n']['max']), width=4).pack(side='left')
        ttk.Label(nf, text='sentences').pack(side='left', padx=(4, 0))
        self.script_btn = gs.add(button(gs, 'Make guided script', self.make_script, 'Pick the sentences to record '
                                        'for the base voice: the ones that cover the sound units MS Agent text uses '
                                        'most. The first time for a voice it renders a few thousand sentences with the '
                                        'engine (one to two minutes, longer on a busy computer), then it is '
                                        'cached and takes a second.'))
        gs.add(button(gs, 'Own sentence…', self.record_own, 'Record a sentence of your own (type exactly what you '
                      'say in the recorder).'), gap=12)
        self.script_label = wrap_label(ttk.Label(left, text='', style='Small.TLabel', justify='left'))
        self.script_label.grid(row=2, column=0, sticky='ew')
        self.tree = ttk.Treeview(left, columns=('take', 'text'), show='tree headings', selectmode='browse', height=9)
        self.tree.heading('#0', text='#')
        self.tree.heading('take', text='Take')
        self.tree.heading('text', text='Sentence (what is said)')
        self.tree.column('#0', width=58, minwidth=40, stretch=False)
        self.tree.column('take', width=70, minwidth=50, stretch=False, anchor='e')
        self.tree.column('text', width=220, minwidth=120, stretch=True)
        self.tree.grid(row=5, column=0, sticky='nsew', pady=(6, 0))
        tip(self.tree, 'The sentences to read, with your take of each (seconds; a ⟳ marks takes the last adaptation '
                       'asks you to record again). Select one, then Record. 10 to 40 sentences of 2-6 s work well.')
        self.tree.bind('<<TreeviewSelect>>', lambda e: self._selected())
        self.tree.bind('<Double-1>', lambda e: self.record())
        # Record and the transcript sit above the list, so they stay in view on a small window (round-3 review)
        bar = FlowRow(left, gap=4)
        bar.grid(row=3, column=0, sticky='ew', pady=(4, 0))
        self.rec_btn = bar.add(button(bar, '● Record…', self.record, 'Record the selected sentence with the microphone '
                                      '(a take that exists is replaced: re-record).', style='Accent.TButton'))
        bar.add(button(bar, '▶ Play take', self.play_selected, 'Play your take of the selected sentence.'))
        bar.add(button(bar, 'Remove take', self.remove_selected, 'Forget the take of the selected sentence (the '
                       'sentence stays for prompts; files on disk are not touched).'))
        bar.add(button(bar, 'Add WAV files…', self.add_files, 'Add recordings from WAV files. A same-name .txt next to '
                       'a WAV is used as its transcript (hello.wav + hello.txt).'), gap=12)
        bar.add(button(bar, 'Load folder…', self.add_folder, 'Add every WAV + .txt pair of a folder (the layout "Save '
                       'takes" writes and "voiceforge adapt --recordings" reads).'))
        bar.add(button(bar, 'Save takes…', self.save_takes, 'Write every take as a WAV + .txt pair into a folder, so '
                       'you can come back to them later (Load folder).'))
        tf = ttk.Frame(left)
        tf.grid(row=4, column=0, sticky='ew', pady=(6, 0))
        tf.columnconfigure(1, weight=1)
        ttk.Label(tf, text='Transcript:').grid(row=0, column=0, sticky='w')
        self.transcript = tk.StringVar()
        te = entry(tf, self.transcript, 'Exactly the words spoken in the selected take. Press Enter or Set to store '
                                        'it. With "Check the transcripts" ticked, Adapt leaves out a take that does '
                                        'not say its transcript and lists it under Record again; the check misses '
                                        'about one wrong take in five, so fix any slip here or record again.',
                   width=16)
        te.grid(row=0, column=1, sticky='ew', padx=6)
        te.bind('<Return>', lambda e: self.set_transcript())
        button(tf, 'Set', self.set_transcript, 'Store the transcript for the selected sentence.').grid(row=0, column=2)

    def _build_right(self, body: ttk.Frame) -> None:
        P = self.P
        right = ttk.Frame(body)
        right.grid(row=1, column=1, sticky='nsew')
        right.columnconfigure(0, weight=1)
        ttk.Label(right, text='Settings', style='Section.TLabel').grid(row=0, column=0, sticky='w')
        self.sliders: Dict[str, ParamSlider] = {}
        r = 1
        for key, rec, example in (('strength', (0.5, 1.2), '1 = all the way to the estimate; 0.5 = half way; above 1 '
                                                         'exaggerates.'),
                                  ('blend', None, '0.5 mixes your units and the converted stock units half and half. '
                                                  'Changing only Blend re-runs quickly (the caches are kept).'),
                                  ('quality_threshold', None, 'Raise it to keep only your best units; lower it to use '
                                                              'more of them.')):
            spec = P[key]
            s = ParamSlider(right, spec['label'], float(spec['min']), float(spec['max']), float(spec['default']), 0.05,
                            spec.get('unit', ''), spec['help'], rec=rec, example=example, label_width=14,
                            ext=extreme_range(key, spec))
            s.grid(row=r, column=0, sticky='ew')
            self.sliders[key] = s
            r += 1
        self.flags: Dict[str, tk.BooleanVar] = {}
        ff = FlowRow(right, gap=12)
        ff.grid(row=r, column=0, sticky='ew', pady=(4, 0))
        r += 1
        for key in ('replace_units', 'per_class', 'adapt_speed', 'adapt_level', 'noise_gate', 'smooth_joins',
                    'check_transcripts'):
            if key not in P:                            # an older encoder without this option
                continue
            spec = P[key]
            v = tk.BooleanVar(value=bool(spec['default']))
            self.flags[key] = v
            extra = ' Slower: several minutes for 20 sentences the first time.' if key == 'replace_units' else ''
            ff.add(check(ff, spec['label'], v, spec['help'] + extra, command=self._units_toggled
                         if key == 'replace_units' else None))
        wf = ff.add(ttk.Frame(ff))
        ttk.Label(wf, text='Workers').pack(side='left')
        self.workers = tk.StringVar(value=str(P['workers']['default']))
        spin(wf, self.workers, P['workers']['min'], P['workers']['max'], 1, P['workers']['help'], width=4).pack(
            side='left', padx=(4, 0))
        run = FlowRow(right, gap=6)
        run.grid(row=r, column=0, sticky='ew', pady=(8, 2))
        r += 1
        self.adapt_btn = run.add(button(run, 'Adapt', self.adapt, 'Estimate your voice from the takes and make the '
                                        'adapted voice (needs the original Microsoft engine; one to a few minutes; a '
                                        're-run with only Blend or the threshold changed is much quicker).',
                                        style='Accent.TButton'))
        self.cancel_btn = run.add(button(run, 'Cancel', self.cancel, 'Stop the running adaptation (Esc does the '
                                         'same). Nothing is changed.'))
        self.cancel_btn.state(['disabled'])
        self.progress = ttk.Progressbar(right, mode='determinate', maximum=1.0, length=160)
        self.progress.grid(row=r, column=0, sticky='ew')
        tip(self.progress, 'Progress of the adaptation.')
        r += 1
        self.stage = wrap_label(ttk.Label(right, text='', style='Small.TLabel'))
        self.stage.grid(row=r, column=0, sticky='ew')
        r += 1
        # Before / after is the first tab of the results, so the results stay in view on a 1024 x 700 window
        # (round 4, item 9); the notebook is as tall as the tab that is shown
        self.results = ttk.Notebook(right)
        self.results.grid(row=r, column=0, sticky='nsew', pady=(8, 0))
        right.rowconfigure(r, weight=1)
        tip(self.results, 'Listen to the result (your take, the base voice and the adapted voice), and read what the '
                          'last adaptation found: summary, per-unit quality and what to record again.')
        pv = ttk.Frame(self.results, padding=(0, 6, 0, 0))
        pv.columnconfigure(0, weight=1)
        self.results.add(pv, text='Before / after')
        self.listen_tab = pv
        sf = FlowRow(pv, gap=6)
        sf.grid(row=0, column=0, sticky='ew')
        self.preview_text = tk.StringVar()
        self.preview_box = sf.add(combo(sf, self.preview_text, [], 'The sentence the three players below compare: one '
                                        'of your takes (You), the base voice (Before) and the adapted voice (After). '
                                        'Type another sentence to hear Before / After only.', width=26,
                                        readonly=False))
        self.preview_btn = sf.add(button(sf, 'Render', self.render_previews, 'Render Before and After for this '
                                         'sentence with the original engine.'))
        self.p_you = ClipPlayer(pv, self.app, 'You', 'your take of the sentence')
        self.p_you.grid(row=1, column=0, sticky='ew')
        self.p_base = ClipPlayer(pv, self.app, 'Before', 'the base voice saying the sentence')
        self.p_base.grid(row=2, column=0, sticky='ew')
        self.p_new = ClipPlayer(pv, self.app, 'After', 'the adapted voice saying the sentence', style='Accent.TButton')
        self.p_new.grid(row=3, column=0, sticky='ew')
        self.report_panel = TextPanel(self.results, self.app, height=8, width=30, tooltip='What adaptation estimated '
                                      '(pitch, vocal tract, tilt, tempo...), how many of your units were used, and '
                                      'warnings.')
        self.results.add(self.report_panel, text='Summary')
        uf = ttk.Frame(self.results)
        uf.columnconfigure(0, weight=1)
        uf.rowconfigure(0, weight=1)
        self.units = ttk.Treeview(uf, columns=('take', 'score', 'used'), show='tree headings', selectmode='browse',
                                  height=5)                 # grows with a taller window
        self.units.heading('#0', text='Unit')
        self.units.heading('take', text='Take')
        self.units.heading('score', text='Score')
        self.units.heading('used', text='Used')
        self.units.column('#0', width=80, minwidth=60, stretch=False)
        self.units.column('take', width=90, minwidth=50, stretch=True)
        self.units.column('score', width=50, minwidth=40, stretch=False, anchor='e')
        self.units.column('used', width=60, minwidth=40, stretch=False)
        self.units.grid(row=0, column=0, sticky='nsew')
        tip(self.units, self._units_tip)
        self.units.bind('<<TreeviewSelect>>', lambda e: self._unit_selected())
        ub = FlowRow(uf, gap=4)
        ub.grid(row=1, column=0, sticky='ew', pady=(4, 0))
        ub.add(button(ub, '▶ Play this bit', self.play_unit, 'Play the part of your take that became the selected '
                      'unit.'))
        self.unit_info = ub.add(ttk.Label(ub, text='', style='Small.TLabel'))
        self.results.add(uf, text='Units')
        rf = ttk.Frame(self.results)
        rf.columnconfigure(0, weight=1)
        rf.rowconfigure(0, weight=1)
        self.redo = ttk.Treeview(rf, columns=('score', 'why', 'text'), show='tree headings', selectmode='browse',
                                 height=5)                  # grows with a taller window
        self.redo.heading('#0', text='Take')
        self.redo.heading('score', text='Worst')
        self.redo.heading('why', text='Why')
        self.redo.heading('text', text='Sentence')
        # the same total width as before the Why column (270 px), so the page needs no more room
        self.redo.column('#0', width=70, minwidth=50, stretch=False)
        self.redo.column('score', width=45, minwidth=40, stretch=False, anchor='e')
        self.redo.column('why', width=90, minwidth=60, stretch=True)
        self.redo.column('text', width=65, minwidth=50, stretch=True)
        self.redo.grid(row=0, column=0, sticky='nsew')
        tip(self.redo, 'Takes to record again, worst first. Why says what went wrong: "does not say its transcript" '
                       '(the take was left out because it seems to say other words; fix the transcript or record it '
                       'again) or "units scored below the threshold" (noise, clipping, a mumbled sound). Select one '
                       'and press Re-record; the reason of the selected take also shows below the list.')
        self.redo.bind('<<TreeviewSelect>>', lambda e: self._redo_selected())
        self.redo.bind('<Double-1>', lambda e: self.rerecord())
        rb = FlowRow(rf, gap=4)
        rb.grid(row=1, column=0, sticky='ew', pady=(4, 0))
        rb.add(button(rb, '● Re-record…', self.rerecord, 'Record the selected take again (it replaces the old take); '
                      'then press Adapt.', style='Accent.TButton'))
        self.redo_info = rb.add(ttk.Label(rb, text='', style='Small.TLabel'))
        self.results.add(rf, text='Record again')
        self.redo_tab = rf
        self.results.select(self.report_panel)          # how adaptation works, until there is a result
        fit_notebook(self.results)
        self.report_panel.set('How adaptation works\n', 'h')
        self.report_panel.append(
            '1. Pick the base voice closest to yours, then Make guided script (or use the starter sentences).\n'
            '2. Record the sentences: select one, Record, read it exactly as written. Save takes keeps them.\n'
            '3. Press Adapt. Progress shows each stage; Cancel stops it.\n'
            '4. Compare You / Before / After, check the Units and Record again tabs, re-record weak takes and adapt '
            'again. Then save the new voice on Build & Install.\n', 'muted')

    # ------------------------------------------------------------------ rows
    def _new_row(self, text: str, origin: str = 'prompt', pcm: Optional[np.ndarray] = None, rate: int = 22050,
                 name: Optional[str] = None) -> Dict[str, Any]:
        n = 1
        used = {r['iid'] for r in self.rows}
        while 'r%d' % n in used:
            n += 1
        row = {'iid': 'r%d' % n, 'text': text, 'origin': origin, 'pcm': None if pcm is None else np.asarray(pcm,
                                                                                                         np.int16),
               'rate': int(rate), 'name': name or ('take %d' % n), 'redo': False, 'saved': True}
        self.rows.append(row)
        return row

    @property
    def recs(self) -> List[Dict[str, Any]]:
        """The rows that have a take (what Adapt uses)."""
        return [r for r in self.rows if r['pcm'] is not None]

    def _row(self, iid: str) -> Optional[Dict[str, Any]]:
        return next((r for r in self.rows if r['iid'] == iid), None)

    def _fill_tree(self, select: Optional[str] = None) -> None:
        keep = select or (self.tree.selection()[0] if self.tree.selection() else None)
        self.tree.delete(*self.tree.get_children())
        for i, r in enumerate(self.rows, start=1):
            take = '%s%.1f s' % ('⟳ ' if r['redo'] else '', len(r['pcm']) / float(r['rate'])) if r['pcm'] is not None \
                else ('⟳' if r['redo'] else '—')
            self.tree.insert('', 'end', iid=r['iid'], text=str(i), values=(take, r['text'] or '(no transcript)'))
        if keep and self.tree.exists(keep):
            self.tree.selection_set(keep)
            self.tree.see(keep)
        texts = [r['text'] for r in self.recs if r['text']]
        self.preview_box.configure(values=texts)
        if not self.preview_text.get() and texts:
            self.preview_text.set(texts[0])

    def _add(self, pcm: np.ndarray, rate: int, text: str, name: str) -> Dict[str, Any]:
        """Add a take that belongs to no prompt (a loaded file or an own sentence) and select it."""
        row = self._new_row(text, origin='file', pcm=pcm, rate=rate, name=name)
        self._fill_tree(select=row['iid'])
        self._selected()
        return row

    def _selected(self) -> None:
        sel = self.tree.selection()
        r = self._row(sel[0]) if sel else None
        self.transcript.set(r['text'] if r else '')
        if r is not None and r['pcm'] is not None:
            self.rec_btn.configure(text='● Re-record…')
        else:
            self.rec_btn.configure(text='● Record…')

    def _selected_row(self) -> Optional[Dict[str, Any]]:
        sel = self.tree.selection()
        return self._row(sel[0]) if sel else None

    def _nothing_selected(self) -> None:
        if not self.rows:
            self.app.set_status('No sentences yet: Make guided script, or add WAV files.')
        elif not self.recs:
            self.app.set_status('No recordings yet: select a sentence and press Record, or add WAV files.')
        else:
            self.app.set_status('Select a sentence in the list first.')

    def _take_for(self, row: Dict[str, Any], then=None) -> None:
        """Open the recorder for ``row``; the take replaces the row's old one."""
        def use(pcm, rate, text):
            row['pcm'] = np.asarray(pcm, np.int16)
            row['rate'] = int(rate)
            row['text'] = text or row['text']
            row['redo'] = False
            row['saved'] = False
            nxt = None
            idx = self.rows.index(row)
            for r in self.rows[idx + 1:]:
                if r['pcm'] is None:
                    nxt = r['iid']
                    break
            self._fill_tree(select=nxt or row['iid'])
            self._selected()
            if then:
                then()
        RecorderDialog(self.app, 'Record a sentence', 'Read the sentence below exactly as written, in your normal '
                       'voice and speed, about a hand\'s width from the microphone. Leave half a second of silence at '
                       'both ends. If you say something else, correct the transcript.', use, transcript=row['text'],
                       max_seconds=20)

    def record(self) -> None:
        row = self._selected_row()
        if row is None:
            self._nothing_selected()
            return
        self._take_for(row)

    def record_own(self) -> None:
        row = self._new_row('', origin='own', name='own %d' % (len(self.rows) + 1))
        self._fill_tree(select=row['iid'])

        def check_empty():
            if row['pcm'] is None and row in self.rows:
                self.rows.remove(row)
                self._fill_tree()

        def use(pcm, rate, text):
            row.update(pcm=np.asarray(pcm, np.int16), rate=int(rate), text=text, saved=False)
            self._fill_tree(select=row['iid'])
            self._selected()
        dlg = RecorderDialog(self.app, 'Record your own sentence', 'Say a sentence of your own and type exactly what '
                             'you said as the transcript.', use, transcript='', max_seconds=20)
        dlg.bind('<Destroy>', lambda e: self.after_idle(check_empty) if e.widget is dlg else None, add='+')

    def add_files(self) -> None:
        from ...wavio import read_wav
        for path in self.app.ask_open_files(title='Recordings to add', filetypes=[('WAV audio', '*.wav')]):
            try:
                pcm, sr = read_wav(path, dtype=np.int16)
            except (VoiceForgeError, OSError) as e:
                self.app.show_exception(e, 'reading %s' % path)
                continue
            txt = os.path.splitext(path)[0] + '.txt'
            text = ''
            if os.path.isfile(txt):
                with open(txt, encoding='utf-8-sig') as f:
                    text = ' '.join(f.read().split())
            self._attach_or_add(pcm, int(sr), text, os.path.basename(path))

    def _attach_or_add(self, pcm, rate: int, text: str, name: str) -> None:
        """A loaded take whose transcript equals a prompt without a take fills that prompt; else a new row."""
        key = ' '.join(text.lower().split())
        for r in self.rows:
            if r['pcm'] is None and key and ' '.join(r['text'].lower().split()) == key:
                r.update(pcm=np.asarray(pcm, np.int16), rate=int(rate), name=name, saved=True)
                self._fill_tree(select=r['iid'])
                return
        self._add(pcm, rate, text, name)

    def add_folder(self) -> None:
        d = self.app.ask_directory(title='Folder of WAV + .txt recordings')
        if not d:
            return
        try:
            recs = cli.read_recordings(d)
        except VoiceForgeError as e:
            self.app.show_exception(e, 'reading the recordings')
            return
        for pcm, rate, text, path in recs:
            self._attach_or_add(pcm, rate, text, os.path.basename(path))
        self.app.set_status('added %d recording(s) from %s' % (len(recs), d))

    def save_takes(self) -> None:
        takes = self.recs
        if not takes:
            self.app.set_status('No takes to save yet.')
            return
        d = self.app.ask_directory(title='Folder for the takes (WAV + .txt pairs)')
        if not d:
            return
        os.makedirs(d, exist_ok=True)
        for i, r in enumerate(takes, start=1):
            stem = os.path.join(d, 'take_%02d' % i)
            cli.write_wav_file(stem + '.wav', r['pcm'], r['rate'])
            with open(stem + '.txt', 'w', encoding='utf-8') as f:
                f.write(r['text'] + '\n')
        for r in takes:
            r['saved'] = True
        self.app.update_title()
        self.app.set_status('saved %d take(s) to %s' % (len(takes), d))

    def unsaved_names(self) -> List[str]:
        """Takes recorded here that were never saved (the quit guard lists them)."""
        n = sum(1 for r in self.recs if not r.get('saved', True))
        return ['%d adaptation take%s' % (n, '' if n == 1 else 's')] if n else []

    def play_selected(self) -> None:
        r = self._selected_row()
        if r and r['pcm'] is not None:
            self.app.play(r['pcm'], r['rate'])
        elif r:
            self.app.set_status('This sentence has no take yet: press Record.')
        else:
            self._nothing_selected()

    def remove_selected(self) -> None:
        r = self._selected_row()
        if r is None:
            self._nothing_selected()
            return
        if r['origin'] in ('file', 'own'):
            self.rows.remove(r)
        else:
            r['pcm'] = None
        self.transcript.set('')
        self._fill_tree()
        self._selected()

    def set_transcript(self) -> None:
        r = self._selected_row()
        if r is None:
            self._nothing_selected()
            return
        r['text'] = ' '.join(self.transcript.get().split())
        self.tree.set(r['iid'], 'text', r['text'] or '(no transcript)')
        self._fill_tree()

    # ------------------------------------------------------------------ guided script
    def _script_note(self, text: str) -> None:
        self.script_label.configure(text=text)

    def _base_voice(self):
        ref = self.base.ref
        if not ref:
            self.app.show_error('Choose a base voice.')
            return None, None
        return ref, self.app.session.voice_obj(ref)

    def _base_changed(self) -> None:
        if self.script is None or self.script_tree is None:
            return
        try:
            from ...ms import adapt_script
            _, base = self.base.ref, self.app.session.voice_obj(self.base.ref)
            if adapt_script.tree_key(base) != self.script_tree:
                self._script_note('⚠ The guided script was made for another kind of voice (Sam has his own unit '
                                  'tree; Mary and Mike share one). Make a new guided script for this base voice.')
        except (VoiceForgeError, KeyError, AttributeError):
            pass

    def make_script(self) -> None:
        from ...ms import adapt_script
        ref, base = self._base_voice()
        if base is None:
            return
        try:
            n = int(float(self.n_prompts.get()))
        except ValueError:
            self.app.show_error('The number of sentences must be a whole number.')
            return
        lo, hi = int(self.SP['n']['min']), int(self.SP['n']['max'])
        if not lo <= n <= hi:
            self.app.show_error('The number of sentences must be between %d and %d.' % (lo, hi))
            return
        if any(r['pcm'] is not None and r['origin'] in ('starter', 'prompt') for r in self.rows):
            if not self.app.ask_yes_no('New guided script', 'The new sentences replace the current prompt list. Takes '
                                       'you recorded stay in the list. Continue?'):
                return

        def work(job):
            job.progress(0.0, 'choosing sentences for %s' % base.name)
            return adapt_script.make_script(base, n=n, progress=job.progress, cancel=lambda: job.cancelled)

        def done(script) -> None:
            self.script = script
            self.script_tree = adapt_script.tree_key(base)
            keep = [r for r in self.rows if r['pcm'] is not None]
            self.rows = keep
            have = {' '.join(r['text'].lower().split()) for r in keep}
            for t in script.texts():
                if ' '.join(t.lower().split()) not in have:
                    self._new_row(t, origin='prompt')
            self._fill_tree()
            cov = getattr(script, 'coverage', {}) or {}
            pct = cov.get('heldout_other_token')
            note = '%d guided sentences for %s' % (len(script.texts()), base.name)
            if isinstance(pct, (int, float)):
                note += ': together they contain about %.0f %% of the sound units in typical text (an estimate; ' \
                        'more sentences cover more)' % (100.0 * float(pct))
            if not getattr(script, 'exact', True):
                note += '. Made without the engine (approximate unit lists)'
            self._script_note(note + '.')
            self.app.set_status('guided script ready: record the sentences in order')
        self.app.run_job('making the guided script', work, done, busy=[self.script_btn])

    # ------------------------------------------------------------------ adapt
    def _settings(self) -> Dict[str, Any]:
        kw: Dict[str, Any] = {k: s.value for k, s in self.sliders.items()}
        kw.update({k: bool(v.get()) for k, v in self.flags.items()})
        try:
            kw['workers'] = int(float(self.workers.get()))
        except ValueError:
            raise cli.CLIError('Workers must be a whole number from 0 to 32.') from None
        if not 0 <= kw['workers'] <= 32:
            raise cli.CLIError('Workers must be a whole number from 0 to 32.')
        if kw['workers'] == 0:
            kw['workers'] = None
        return kw

    def _units_toggled(self) -> None:
        """Blend and the quality threshold matter only with "Use my recordings as units": say so next to Adapt
        (the sliders stay usable, so they can be set before ticking the box)."""
        on = bool(self.flags['replace_units'].get())
        if self._job is None:
            self.stage.configure(text='' if on else 'Blend and Quality threshold apply when "%s" is ticked.'
                                 % self.P['replace_units']['label'])

    def adapt(self) -> None:
        from ...ms.pipeline import available_engines
        recs = self.recs
        if not recs:
            self.app.show_error('Record at least one sentence (or add WAV files with transcripts) first.')
            return
        missing = [r['name'] for r in recs if not r['text']]
        if missing:
            self.app.show_error('These recordings have no transcript: %s. Select each and type what is said.'
                                % ', '.join(missing))
            return
        for r in recs:
            db = cli.silent_level(r['pcm'])
            if db is not None:
                self.app.show_error(cli.silent_message(r['name'], db))
                return
        if not available_engines()['engine']:
            self.app.show_error('Adaptation needs the original Microsoft engine (Windows with tools\\sapi4render), '
                                'which is not available here.')
            return
        ref, base = self._base_voice()
        if base is None:
            return
        name = self.name.get().strip() or '%s Adapted' % base.name
        why = cli.identity_problem('name', name)
        if why:
            self.app.show_error(why)
            return
        try:
            kw = self._settings()
        except VoiceForgeError as e:
            self.app.show_exception(e)
            return
        takes = [(r['pcm'], r['rate'], r['text'], r['name']) for r in recs]
        names = {r['name']: r for r in recs}
        text = ' '.join(self.preview_text.get().split()) or recs[0]['text']
        you = next((r for r in recs if r['text'] == text), None)

        def work(job):
            from ...ms import encoder
            from ...ms.pipeline import synthesize
            job.progress(0.0, 'rendering the base voice and measuring %d take(s)' % len(takes))

            def prog(frac, msg=None):
                job.progress(0.92 * max(0.0, min(1.0, float(frac or 0.0))), msg)
            v, rep = encoder.adapt_voice(base, takes, name=name, progress=prog, cancel=lambda: job.cancelled, **kw)
            job.progress(0.93, 'rendering before / after')
            ra = synthesize(v, text, engine='auto')
            rb = synthesize(base, text, engine='auto')
            return v, rep, ra, rb

        def done(res) -> None:
            self._job_finished()
            v, rep, ra, rb = res
            self.result_voice = v
            self.report = rep if isinstance(rep, dict) else {}
            self.app.session.add(v, 'adapt', base=ref)
            if you is not None:
                self.p_you.set_clip(you['pcm'], you['rate'], name='recording')
            else:
                self.p_you.set_clip(None, info='no take of this sentence')
            self.p_base.set_clip(rb.pcm, rb.rate, '%s path' % rb.engine, name=base.name)
            self.p_new.set_clip(ra.pcm, ra.rate, '%s path' % ra.engine, name=v.name)
            self.results.select(self.report_panel)
            self._show_report(v, names)
            self.app.play(ra.pcm, ra.rate)

        def failed(job) -> None:
            self._job_finished()
            if job.cancelled:                       # the encoder's own cancel check (AdaptCancelled)
                self.stage.configure(text='Cancelled: nothing was changed.')
                return
            self.app.show_job_error(job)

        def cancelled(job) -> None:
            self._job_finished()
            self.stage.configure(text='Cancelled: nothing was changed.')
        self.progress.configure(value=0.0)
        self.stage.configure(text='starting…')
        self.cancel_btn.state(['!disabled'])
        job = self.app.run_job('adapting %s' % base.name, work, done, on_error=failed,
                               busy=[self.adapt_btn, self.script_btn])
        self._job = job
        self._on_cancel = cancelled
        self._poll()

    def _poll(self) -> None:
        job = self._job
        if job is None:
            return
        if job.status != 'running':
            if job.status == 'cancelled':
                self._on_cancel(job)
            self._job = None
            return
        self.progress.configure(value=job.fraction or 0.0)
        if job.cancelled:                               # keep saying so until the engine step ends
            self.stage.configure(text='cancelling… (the current engine step finishes first; nothing is changed)')
        else:
            self.stage.configure(text='%s (%.0f s)' % (job.message, job.elapsed))
        self.after(200, self._poll)

    def _job_finished(self) -> None:
        job, self._job = self._job, None
        self.cancel_btn.state(['disabled'])
        self.progress.configure(value=1.0 if job is not None and job.status == 'done' else 0.0)
        if job is not None and job.status == 'done':
            self.stage.configure(text='done in %.0f s' % job.elapsed)

    def cancel(self) -> None:
        job = self._job
        if job is not None:
            job.cancel()
            self.stage.configure(text='cancelling… (a step inside the engine finishes first)')

    def render_previews(self) -> None:
        text = ' '.join(self.preview_text.get().split())
        if not text:
            self.app.set_status('Type or choose a sentence first.')
            return
        ref, base = self._base_voice()
        if base is None:
            return
        v = self.result_voice
        you = next((r for r in self.recs if r['text'] == text), None)

        def work(job):
            from ...ms.pipeline import synthesize
            rb = synthesize(base, text, engine='auto')
            ra = synthesize(v, text, engine='auto') if v is not None else None
            return ra, rb

        def done(res) -> None:
            ra, rb = res
            self.p_base.set_clip(rb.pcm, rb.rate, '%s path' % rb.engine, name=base.name)
            if ra is not None:
                self.p_new.set_clip(ra.pcm, ra.rate, '%s path' % ra.engine, name=v.name)
            if you is not None:
                self.p_you.set_clip(you['pcm'], you['rate'], name='recording')
            else:
                self.p_you.set_clip(None, info='no take of this sentence')
        self.app.run_job('rendering before / after', work, done, busy=[self.preview_btn])

    # ------------------------------------------------------------------ report
    def _units_tip(self) -> str:
        from ...ms import encoder
        lines = ['Every unit cut from your takes, worst score first (0..1). Units below the quality threshold are not '
                 'used: the converted stock unit stays. The score combines:']
        lines += ['• %s: %s' % (k, v) for k, v in getattr(encoder, 'SCORE_HELP', {}).items()]
        return '\n'.join(lines)

    def _show_report(self, v, names: Dict[str, Dict[str, Any]]) -> None:
        rep = self.report or {}
        p = self.report_panel
        p.set('%s  %s\n' % (v.name, v.guid), 'bold')
        for line in summary_lines(rep):
            p.append(line + '\n')
        for w in rep.get('warnings', []) or []:
            p.append('%s\n' % w, 'warn')
        redo = rerecord_rows(rep)
        if redo:
            p.append('%d take(s) should be recorded again: see Record again.\n' % len(redo), 'warn')
        p.append('The adapted voice is open (unsaved) and is now the current voice.\n', 'ok')
        self.units.delete(*self.units.get_children())
        self._unit_list = unit_rows(rep)
        for i, u in enumerate(self._unit_list):
            used = 'yes' if u.get('used') else 'stock'
            self.units.insert('', 'end', iid='u%d' % i, text=str(u.get('label') or u.get('unit')),
                              values=(u.get('recording', ''), _f(u.get('score')), used))
        self.redo.delete(*self.redo.get_children())
        for r in self.rows:
            r['redo'] = False
        for i, r in enumerate(redo):
            label = str(r.get('recording', ''))
            row = names.get(label)
            if row is not None:
                row['redo'] = True
            self.redo.insert('', 'end', iid='x%d' % i, text=label, values=(_f(r.get('worst_score')),
                                                                          rerecord_reason(r), r.get('text', '')))
        self._redo_list = redo
        self._name_rows = names
        self._fill_tree()
        if redo:
            self.results.select(self.redo_tab)

    def _unit_selected(self) -> None:
        u = self._selected_unit()
        if u is None:
            return
        parts = u.get('parts') or {}
        self.unit_info.configure(text='%s at %s-%s s; %s' % (
            u.get('phone', ''), _f(u.get('start_s')), _f(u.get('end_s')),
            ', '.join('%s %s' % (k, _f(x)) for k, x in parts.items()) or (u.get('reason') or '')))

    def _selected_unit(self) -> Optional[dict]:
        sel = self.units.selection()
        if not sel:
            return None
        try:
            return self._unit_list[int(sel[0][1:])]
        except (AttributeError, ValueError, IndexError):
            return None

    def play_unit(self) -> None:
        u = self._selected_unit()
        if u is None:
            self.app.set_status('Select a unit in the list first.')
            return
        row = getattr(self, '_name_rows', {}).get(str(u.get('recording', '')))
        if row is None or row['pcm'] is None:
            self.app.set_status('The take of this unit is no longer in the list.')
            return
        rate = row['rate']
        try:
            a = max(0, int(float(u.get('start_s', 0)) * rate) - int(0.05 * rate))
            b = min(len(row['pcm']), int(float(u.get('end_s', 0)) * rate) + int(0.05 * rate))
        except (TypeError, ValueError):
            return
        if b > a:
            self.app.play(row['pcm'][a:b], rate)

    def _redo_selected(self) -> None:
        sel = self.redo.selection()
        try:
            item = self._redo_list[int(sel[0][1:])] if sel else None
        except (AttributeError, ValueError, IndexError):
            item = None
        self.redo_info.configure(text=('%s: %s.' % (item.get('recording', ''), rerecord_reason(item)))
                                 if item else '')

    def rerecord(self) -> None:
        sel = self.redo.selection()
        if not sel:
            self.app.set_status('Select a take in Record again first.')
            return
        try:
            item = self._redo_list[int(sel[0][1:])]
        except (AttributeError, ValueError, IndexError):
            return
        row = getattr(self, '_name_rows', {}).get(str(item.get('recording', '')))
        if row is None or row not in self.rows:
            self.app.set_status('That take is no longer in the list.')
            return
        self._fill_tree(select=row['iid'])
        self._take_for(row)
