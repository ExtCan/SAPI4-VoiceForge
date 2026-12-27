"""Home: where to start, which engines this computer has, recent voices, and the first-run step.

A release of VoiceForge ships no data taken from the original engines. The offline pronunciation data
(:mod:`voiceforge.firstrun`) is built once on the user's computer from their own Microsoft engine: while
it is missing, a "One-time setup" box at the top of this page says so and builds it in a worker (progress
and Cancel), the same as ``voiceforge setup`` on the command line.
"""
from __future__ import annotations

import os
from tkinter import ttk
from typing import Any, Optional

from ... import limits
from ..tooltip import tip
from ..widgets import ExtremeBadge, button, wrap_label
from .base import Page

__all__ = ['HomePage', 'SETUP_TEXT']

#: what the first-run box explains (the first sentence comes from firstrun.status().summary)
SETUP_TEXT = ('VoiceForge does not ship the original engines\' word lists or pronunciations, so it builds its '
              'offline pronunciation data once, on this computer, from your own Microsoft engine (a few minutes). '
              'The offline speaking path, singing lyrics, the speech editor\'s offline mode and the guided adapt '
              'script need it. Nothing is installed and nothing leaves your computer.')

TILES = [
    ('Design a new voice\nPresets, sliders, A/B preview', 'designer',
     'Start from Sam, Mary or Mike, pick a preset (child, robot, giant...) and shape it with sliders. '
     'Preview it against the original, then save it.'),
    ('Make a voice sound like you\nGuided sentences to record', 'adapt',
     'Record the sentences VoiceForge suggests; it moves a stock voice towards your pitch, vocal-tract size and '
     'timbre, and can use your own recordings as sound units.'),
    ('Add effects, live in MS Agent\nAutotune, chorus, robot, laughing…', 'effects',
     'Effects for any voice, and Fantasia X: the engine that plays them live when an MS Agent character speaks.'),
    ('Make a voice sing\nTunes, notation or a MIDI file', 'sing',
     'Give a melody and lyrics; the voice sings them with exact pitch and timing.'),
    ('Direct a line\nPitch, timing, emphasis, lip-sync', 'editor',
     'Shape a sentence word by word, copy the melody of your own recording, export a WAV or an LWV file with '
     'lip-sync for MS Agent, or let a character say it.'),
    ('Blend two voices\nMary and Mike morph', 'morph',
     'Make a voice anywhere between two voices that share their unit tree (Mary, Mike and voices made from them).'),
    ('Teach the engines new words\nNames, made-up words, accents', 'dictionary',
     'Add words to the pronunciation dictionaries of the Microsoft engine, TruVoice and TTS3000, and hear them.'),
    ('Make a character voice\nL&H TTS3000 and TruVoice', 'characters',
     'The streamlined workflow for L&H TTS3000 and TruVoice voices (the engines Genie, Merlin, Peedy and Robby use).'),
    ('Browse and replace sounds\nSee, hear and re-record units', 'units',
     'See and hear the 3,000+ recorded sound units of a voice, and replace any of them with your own recording.'),
    ('Install a voice for MS Agent\nAdministrator script + TTSModeID', 'build',
     'Check the voice, save it and write the administrator script that installs it; copy the TTSModeID for your '
     'character.'),
    ('Test with an MS Agent character\nMerlin, Genie, Peedy, Robby…', 'manual:ms-agent-testing',
     'How to hear a voice, an effect or a lip-synced line spoken by a real MS Agent character on this computer.'),
    ('Read the 5-minute tutorial\nYour first voice, step by step', 'manual:first-voice',
     'A guided first voice from start to an MS Agent character speaking with it.'),
]

ENGINE_ROWS = [
    ('ms_engine', 'Microsoft engine (Sam, Mary, Mike)',
     'The original 1999 msttssyn.dll, driven by tools\\sapi4render. Previews through it are exactly what MS Agent '
     'will say. Without it, previews use the offline python path (close, not identical).'),
    ('lh', 'L&H TTS3000 voices',
     'The voice-font harness (tools\\vfharness) renders the pack\'s 18 L&H voice DLLs, original or patched.'),
    ('truvoice', 'TruVoice (American English)',
     'tv_enua.dll, the engine behind Genie, Merlin, Peedy and Robby. Installed with MS Agent, not part of the pack.'),
    ('sapi4_runtime', 'SAPI 4 runtime',
     'Needed by MS Agent itself to list installed voices. VoiceForge previews work without it.'),
    ('python', 'Offline python path', 'VoiceForge\'s own front end and the bit-exact back end. It needs the one-time '
               'setup (the offline pronunciation data, built from your Microsoft engine); a ✗ here means the setup '
               'box at the top of this page has not been run yet.'),
    ('microphone', 'Microphone', 'For recording sounds (Units), adaptation sentences (Adapt) and lines whose '
                                 'melody a voice copies (Speech editor).'),
    ('msagent', 'MS Agent (test with a character)',
     'The installed Microsoft Agent server and tools\\agentspeak: "Speak in MS Agent" makes a real character '
     '(Merlin, Genie...) say a line or play a lip-synced LWV file. Nothing is installed for that.'),
    ('fantasiax', 'Fantasia X engine (live effects)',
     'tools\\fantasiax\\FantasiaX.dll: previews of live effects run through it without installing anything; '
     'MS Agent uses it after its administrator install (Effects & Fantasia X page).'),
]


class HomePage(Page):
    key = 'home'
    title = 'Home'
    subtitle = 'Make your own voices for the 1999 speech engines that MS Agent characters use.'
    help_topic = 'getting-started'
    nav_tip = 'Start here: quick links, the engines found on this computer and your recent voices.'

    def build(self, body: ttk.Frame) -> None:
        body.columnconfigure(0, weight=3)
        body.columnconfigure(1, weight=2)
        body.rowconfigure(2, weight=1)
        self.setup_job: Any = None
        self._build_setup(body)
        # ---- quick actions
        left = ttk.Frame(body)
        left.grid(row=1, column=0, sticky='nsew', padx=(0, 18))
        ttk.Label(left, text='What do you want to do?', style='Section.TLabel').grid(row=0, column=0, columnspan=2,
                                                                                    sticky='w', pady=(0, 8))
        for i, (text, target, tip_text) in enumerate(TILES):
            b = button(left, text, lambda t=target: self._go(t), tip_text, style='Tile.TButton')
            b.grid(row=1 + i // 2, column=i % 2, sticky='ew', padx=(0, 8), pady=4)
        left.columnconfigure(0, weight=1, uniform='tiles')
        left.columnconfigure(1, weight=1, uniform='tiles')
        # ---- engines
        right = ttk.Frame(body)
        right.grid(row=1, column=1, sticky='nsew')
        ttk.Label(right, text='On this computer', style='Section.TLabel').grid(row=0, column=0, columnspan=2,
                                                                              sticky='w', pady=(0, 8))
        self.engine_marks = {}
        for i, (key, label, tip_text) in enumerate(ENGINE_ROWS):
            mark = ttk.Label(right, text='…', width=2)
            mark.grid(row=1 + i, column=0, sticky='w')
            lab = ttk.Label(right, text=label)
            lab.grid(row=1 + i, column=1, sticky='w', pady=1)
            tip(lab, tip_text)
            tip(mark, tip_text)
            self.engine_marks[key] = (mark, lab)
        self.recheck = button(right, 'Check again', self._recheck, 'Look for the engines and tools again (for '
                              'example after installing MS Agent or the voices).')
        self.recheck.grid(row=1 + len(ENGINE_ROWS), column=0, columnspan=2, sticky='w', pady=(8, 0))
        self.pack_label = wrap_label(ttk.Label(right, text='', style='Small.TLabel', justify='left'))
        self.pack_label.grid(row=2 + len(ENGINE_ROWS), column=0, columnspan=2, sticky='ew', pady=(6, 0))
        # extreme values mode: a red line while it is on (View > Extreme values)
        self.extreme_row = ttk.Frame(right)
        self.extreme_row.grid(row=3 + len(ENGINE_ROWS), column=0, columnspan=2, sticky='ew', pady=(8, 0))
        self.extreme_row.columnconfigure(1, weight=1)
        ExtremeBadge(self.extreme_row, 'EXTREME', limits.TIER_HELP['extreme']).grid(row=0, column=0, sticky='nw')
        wrap_label(ttk.Label(self.extreme_row, text='Extreme values mode is on: sliders reach past the normal limits. '
                                                    'Values that crash an engine work for previews and WAV export '
                                                    'only. View > Extreme values turns it off.',
                             style='Small.TLabel', justify='left')).grid(row=0, column=1, sticky='ew', padx=(6, 0))
        right.columnconfigure(1, weight=1)
        self.on_extreme(limits.extreme())
        # ---- recent
        rec = ttk.Frame(body)
        rec.grid(row=2, column=0, sticky='nsew', pady=(18, 0), padx=(0, 18))
        rec.columnconfigure(0, weight=1)
        rec.rowconfigure(1, weight=1)
        ttk.Label(rec, text='Recent voices', style='Section.TLabel').grid(row=0, column=0, sticky='w', pady=(0, 6))
        self.recent = ttk.Treeview(rec, columns=('kind', 'path'), show='tree headings', height=6, selectmode='browse')
        self.recent.heading('#0', text='Voice')
        self.recent.heading('kind', text='Kind')
        self.recent.heading('path', text='Where')
        self.recent.column('#0', width=170, minwidth=80, stretch=False)
        self.recent.column('kind', width=70, minwidth=50, stretch=False)
        self.recent.column('path', width=180, minwidth=80, stretch=True)
        self.recent.grid(row=1, column=0, sticky='nsew')
        tip(self.recent, 'Voices you opened or saved recently. Double-click one to open it.')
        self.recent.bind('<Double-1>', lambda e: self._open_recent())
        self.empty = ttk.Label(rec, text='Nothing yet: voices you open or save appear here.', style='Sub.TLabel')
        bar = ttk.Frame(rec)
        bar.grid(row=3, column=0, sticky='w', pady=(6, 0))
        button(bar, 'Open', self._open_recent, 'Open the selected recent voice.').pack(side='left')
        button(bar, 'Open voice file…', self.app.open_file_dialog,
               'Open a Microsoft voice (.vce) from disk; its .cfg variants come along.').pack(side='left', padx=6)
        button(bar, 'Open project folder…', self.app.open_project_dialog,
               'Open a VoiceForge project folder (*.vfvoice).').pack(side='left')
        # ---- how it works
        how = ttk.Frame(body)
        how.grid(row=2, column=1, sticky='nsew', pady=(18, 0))
        how.columnconfigure(0, weight=1)
        ttk.Label(how, text='How it works', style='Section.TLabel').grid(row=0, column=0, sticky='w', pady=(0, 6))
        steps = ('1.  Start from a stock voice (Sam, Mary, Mike) or one of yours.',
                 '2.  Change it: Designer sliders, your own recordings (Units, Adapt), a morph, effects (Variants, '
                 'Effects & Fantasia X), words (Dictionary).',
                 '3.  Listen: previews use the original 1999 engine when it is available.',
                 '4.  Save it, then install it with the administrator script from Build & Install.',
                 '5.  Give your MS Agent character its TTSModeID, and it speaks with your voice.')
        for i, line in enumerate(steps):
            wrap_label(ttk.Label(how, text=line, justify='left')).grid(row=1 + i, column=0, sticky='ew', pady=2)
        wrap_label(ttk.Label(how, text='Every control has a tooltip; the ? button on each page opens its manual '
                                       'section.', style='Sub.TLabel', justify='left')).grid(row=7, column=0, sticky='ew',
                                                                                            pady=(10, 0))

    # ------------------------------------------------------------------ first-run setup
    def _build_setup(self, body: ttk.Frame) -> None:
        box = self.setup_box = ttk.LabelFrame(body, text='One-time setup', padding=(12, 8))
        box.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 14))
        box.columnconfigure(0, weight=1)
        self.setup_summary = wrap_label(ttk.Label(box, text='The offline pronunciation data has not been built yet.',
                                                  style='Warn.TLabel', justify='left'))
        self.setup_summary.grid(row=0, column=0, sticky='ew')
        wrap_label(ttk.Label(box, text=SETUP_TEXT, style='Small.TLabel', justify='left')).grid(
            row=1, column=0, sticky='ew', pady=(2, 6))
        bar = ttk.Frame(box)
        bar.grid(row=2, column=0, sticky='ew')
        bar.columnconfigure(3, weight=1)
        self.setup_btn = button(bar, 'Build now', self.build_setup, 'Build the offline pronunciation data from your '
                                'Microsoft engine (a few minutes, in the background). Cancel stops it and writes '
                                'nothing; the same as "voiceforge setup" on the command line.', style='Accent.TButton')
        self.setup_btn.grid(row=0, column=0, sticky='w')
        self.setup_cancel = button(bar, 'Cancel', self.cancel_setup, 'Stop building; nothing is written.')
        self.setup_cancel.grid(row=0, column=1, sticky='w', padx=(6, 0))
        self.setup_cancel.state(['disabled'])
        button(bar, 'Why?', lambda: self.app.open_manual('getting-started', 'one-time-setup'),
               'Open the manual: what the one-time setup builds and why VoiceForge does not ship it.').grid(
            row=0, column=2, sticky='w', padx=(6, 0))
        self.setup_progress = ttk.Progressbar(bar, mode='determinate', maximum=1.0, length=160)
        self.setup_progress.grid(row=0, column=3, sticky='ew', padx=(12, 0))
        tip(self.setup_progress, 'Progress of the one-time setup.')
        self.setup_stage = wrap_label(ttk.Label(box, text='', style='Small.TLabel', justify='left'))
        self.setup_stage.grid(row=3, column=0, sticky='ew', pady=(4, 0))
        self.refresh_setup()

    def setup_needed(self) -> bool:
        try:
            from ... import firstrun
            return firstrun.needed()
        except Exception:                                # noqa: BLE001 - offer the step rather than hide it
            return True

    def refresh_setup(self) -> None:
        """Show the setup box while the data is missing (a quick file check), with the library's summary."""
        if self.setup_job is not None:
            return
        if not self.setup_needed():
            self.setup_box.grid_remove()
            return
        self.setup_box.grid()

        def work(job) -> Any:
            from ... import firstrun
            return firstrun.status()

        def done(st) -> None:
            self.setup_summary.configure(text=st.summary, style='Warn.TLabel')
            self.setup_btn.state(['!disabled'] if st.buildable else ['disabled'])
            if not st.buildable:
                self.setup_stage.configure(text='It cannot be built here. Everything that uses the original engines '
                                                'still works; the offline path, singing lyrics and the guided adapt '
                                                'script need the data.')
        self.app.run_job('checking the offline data', work, done, on_error=lambda job: None, cancellable=False)

    def build_setup(self) -> Optional[Any]:
        """Build the offline pronunciation data in a worker (progress here and in the status bar; Cancel)."""
        if self.setup_job is not None:
            return None

        def work(job) -> Any:
            from ... import firstrun
            job.progress(0.0, 'collecting words')
            return firstrun.build(progress=job.progress, cancel=lambda: job.cancelled, force=True)

        def done(rep: dict) -> None:
            self._setup_finished()
            self.setup_progress.configure(value=1.0)
            self.setup_box.grid_remove()
            self.app.engines['python'] = True
            self.on_engines(self.app.engines)
            show = getattr(self.app, '_show_engines', None)
            if callable(show):
                show()
            words = rep.get('lexicon_words')
            if isinstance(words, int):
                words += int(rep.get('dictionary_words', 0) or 0)
            self.app.set_status('Offline pronunciation data built in %.0f s: %s words.'
                                % (float(rep.get('seconds', 0) or 0), '?' if words is None else words))

        def failed(job) -> None:
            from ... import firstrun
            self._setup_finished()
            if job.cancelled or isinstance(job.error, firstrun.SetupCancelled):
                self.setup_stage.configure(text='Cancelled: nothing was written.')
                return
            self.setup_stage.configure(text='The setup stopped: %s' % job.error)
            self.app.show_job_error(job)

        self.setup_btn.state(['disabled'])
        self.setup_cancel.state(['!disabled'])
        self.setup_progress.configure(value=0.0)
        self.setup_stage.configure(text='starting…')
        self.setup_job = self.app.run_job('building the offline pronunciation data', work, done, on_error=failed)
        self._poll_setup()
        return self.setup_job

    def _poll_setup(self) -> None:
        job = self.setup_job
        if job is None:
            return
        if job.status != 'running':
            if job.status == 'cancelled':
                self._setup_finished()
                self.setup_stage.configure(text='Cancelled: nothing was written.')
            return
        self.setup_progress.configure(value=job.fraction or 0.0)
        self.setup_stage.configure(text='cancelling…' if job.cancelled else
                                   '%s (%.0f s)' % (job.message or 'working', job.elapsed))
        self.after(250, self._poll_setup)

    def _setup_finished(self) -> None:
        self.setup_job = None
        self.setup_cancel.state(['disabled'])
        self.setup_btn.state(['!disabled'])
        self.setup_progress.configure(value=0.0)

    def cancel_setup(self) -> None:
        job = self.setup_job
        if job is not None:
            job.cancel()
            self.setup_stage.configure(text='cancelling…')

    def on_extreme(self, on: bool) -> None:
        """Show or hide the extreme-mode line (the main window calls this when View > Extreme values changes)."""
        if on:
            self.extreme_row.grid()
        else:
            self.extreme_row.grid_remove()

    def _go(self, target: str) -> None:
        if target.startswith('manual:'):
            self.app.open_manual(target.split(':', 1)[1])
        else:
            self.app.show_page(target)

    def _recheck(self) -> None:
        for mark, _ in self.engine_marks.values():
            mark.configure(text='…', style='TLabel')
        self.app.probe_engines()

    def on_show(self) -> None:
        self._fill_recent()
        self.refresh_setup()
        if self.app.engines:
            self.on_engines(self.app.engines)

    def on_engines(self, e: dict) -> None:
        from ..app import engine_state
        state = engine_state(e)
        for key, (mark, _lab) in self.engine_marks.items():
            ok = bool(state.get(key))
            mark.configure(text='✓' if ok else '✗', style='Ok.TLabel' if ok else 'Err.TLabel')
        pack = e.get('pack')
        self.pack_label.configure(text=('Pack folder: %s' % pack) if pack else
                                  'The MS Agent Beginner Pack was not found next to VoiceForge; set VOICEFORGE_PACK.')

    def _fill_recent(self) -> None:
        self.recent.delete(*self.recent.get_children())
        items = self.app.settings.existing_recent()
        for r in items:
            self.recent.insert('', 'end', text=r.get('name') or os.path.basename(r['path']),
                               values=(r.get('kind', ''), r['path']))
        if items:
            self.empty.grid_remove()
        else:
            self.empty.grid(row=2, column=0, sticky='w', pady=(4, 0))

    def _open_recent(self) -> None:
        sel = self.recent.selection()
        if not sel:
            self.app.set_status('Select a voice in the Recent voices list first (or double-click it).')
            return
        path = self.recent.item(sel[0], 'values')[1]
        kind = self.recent.item(sel[0], 'values')[0]
        if kind == 'character':
            self.app.show_page('characters')
            opener = getattr(self.app.page('characters'), 'open_character', None)
            if callable(opener):
                opener(path)
            return
        if kind == 'design':
            self.app.show_page('designer')
            self.app.page('designer').load_design(path)
            return
        self.app.open_path(path, on_done=lambda e: self.app.show_page('library'))
