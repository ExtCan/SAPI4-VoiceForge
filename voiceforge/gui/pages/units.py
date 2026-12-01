"""Units: browse the recorded sound units of the current voice and replace them.

Search by phone label (AA1, IY1[3], S*, #1234) or by a sentence (which units the engine picks for
it). The selected unit is drawn as waveform, spectrogram and LSF/F0 tracks and can be played,
exported, or replaced from a WAV file or the microphone (closed-loop encoder into the voice's own
codebooks; the edited voice is a session copy until saved).
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import List, Optional

import numpy as np

from ... import cli
from ...errors import VoiceForgeError
from .. import plots
from ..tooltip import tip
from ..widgets import ClipPlayer, FlowRow, RecorderDialog, TextPanel, VoiceChooser, button, check, entry, wrap_label
from .base import Page

__all__ = ['UnitsPage', 'trim_ends']


def trim_ends(pcm: np.ndarray, rate: int, below_peak_db: float = 35.0) -> np.ndarray:
    """``pcm`` (int16) without its quiet start and end: leading and trailing 10 ms frames more than
    ``below_peak_db`` under the loudest frame are cut (the threshold is kept between -70 and -20
    dBFS), with 10 ms of margin."""
    from ...wavio import trim_silence
    x = np.asarray(pcm)
    if not x.size:
        return x
    n = max(1, rate // 100)
    f = np.zeros(((len(x) + n - 1) // n) * n)
    f[:len(x)] = x.astype(np.float64) / 32768.0
    peak = float(np.max(np.mean(f.reshape(-1, n) ** 2, axis=1)))
    if peak <= 0:
        return x[:0]
    thr = min(-20.0, 10.0 * np.log10(peak) - below_peak_db)
    return trim_silence(x, rate, threshold_db=max(thr, -70.0), pad_ms=10.0, full_scale=32768.0)

COLUMNS = [('unit', 'Unit', 50), ('label', 'Label', 72), ('frames', 'Frames', 54), ('ms', 'ms', 46),
           ('voiced_pct', 'Voiced %', 66), ('dur_mean_ms', 'Mean ms', 66)]


class UnitsPage(Page):
    key = 'units'
    title = 'Units'
    subtitle = 'The recorded sound pieces of the current voice: look, listen, replace with your own.'
    help_topic = 'units-and-recording'
    nav_tip = 'Browse the 3,000+ sound units of the current voice; replace one with a recording.'

    def build(self, body: ttk.Frame) -> None:
        self.uid: Optional[int] = None
        self.unit_pcm: Optional[np.ndarray] = None
        self.track: Optional[dict] = None
        self.rate = 22050
        self._redraw_after: Optional[str] = None
        body.columnconfigure(0, weight=0)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(1, weight=1)
        top = FlowRow(body, gap=18, vgap=6)
        top.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 8))
        self.chooser = top.add(VoiceChooser(top, self.app, 'Voice:', 'The voice whose units you see. Replacing a unit '
                                            'edits a copy of it (a stock voice gets fresh GUIDs first).',
                                            follow_current=True, width=28))
        fq = top.add(ttk.Frame(top))
        ttk.Label(fq, text='Find:').pack(side='left', padx=(0, 6))
        self.query = tk.StringVar()
        q = entry(fq, self.query, 'Search units by phone label: AA1 (all AA1 units), AA (AA0 and AA1), IY1[3] (one '
                                  'unit), S* (wildcards), #1503 or 1503 (unit number). Empty = all.', width=12)
        q.pack(side='left')
        q.bind('<Return>', lambda e: self.search())
        button(fq, 'Search', self.search, 'List the units that match the search.').pack(side='left', padx=4)
        fs = top.add(ttk.Frame(top))
        ttk.Label(fs, text='or units of a sentence:').pack(side='left', padx=(0, 6))
        self.sentence = tk.StringVar(value='Hello world')
        s = entry(fs, self.sentence, 'Type a sentence: the list then shows the units the engine picks to say it, in '
                                     'order (exact with the original engine, else the offline front end).', width=20)
        s.pack(side='left')
        s.bind('<Return>', lambda e: self.sentence_units())
        self.sentence_btn = button(fs, 'Find units', self.sentence_units, 'Show which units speak the sentence.')
        self.sentence_btn.pack(side='left', padx=4)
        # ---- list
        left = ttk.Frame(body)
        left.grid(row=1, column=0, sticky='nsew', padx=(0, 14))
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(left, columns=[c[0] for c in COLUMNS], show='headings', selectmode='browse')
        for key, label, w in COLUMNS:
            self.tree.heading(key, text=label)
            self.tree.column(key, width=w, minwidth=w, anchor='e' if key != 'label' else 'w', stretch=False)
        sb = ttk.Scrollbar(left, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.grid(row=0, column=0, sticky='nsew')
        sb.grid(row=0, column=1, sticky='ns')
        tip(self.tree, 'Units of the voice. Label = phone and its variant number (AA1[3] = the third AA1 unit). Mean '
                       'dur = the average duration the engine plans for it. Select one to see and hear it.')
        self.tree.bind('<<TreeviewSelect>>', lambda e: self._selected())
        self.count = ttk.Label(left, text='', style='Small.TLabel')
        self.count.grid(row=1, column=0, sticky='w', pady=(4, 0))
        # ---- detail
        right = ttk.Frame(body)
        right.grid(row=1, column=1, sticky='nsew')
        right.columnconfigure(0, weight=1)
        right.rowconfigure(1, weight=1)
        right.rowconfigure(2, weight=2)
        right.rowconfigure(3, weight=2)
        self.head = ttk.Label(right, text='Select a unit.', style='Section.TLabel')
        self.head.grid(row=0, column=0, sticky='w')
        self.wave = self._canvas(right, 1, 90, 'Waveform of the unit at its stored pitch and length. Faint lines '
                                 'mark the frames (one pitch period each when voiced).')
        self.spec = self._canvas(right, 2, 130, 'Spectrogram: time left to right, frequency bottom to top (0 to '
                                 '11 kHz), brighter = louder. Formants show as horizontal bands.')
        self.lsf = self._canvas(right, 3, 130, 'LSF tracks: the 20 line spectral frequencies of every frame (blue; '
                                'pairs that come close mark a formant) and the pitch (pink, 0-400 Hz).')
        self.info = wrap_label(ttk.Label(right, text='', style='Small.TLabel', justify='left'))
        self.info.grid(row=4, column=0, sticky='ew', pady=(4, 6))
        acts = FlowRow(right, gap=4)
        acts.grid(row=5, column=0, sticky='ew')
        self.play_btn = acts.add(button(acts, '▶ Play unit', self.play_unit, 'Play the unit at its stored pitch and '
                                                                            'length.'))
        acts.add(button(acts, '■ Stop', self.app.stop_audio, 'Stop playback.'))
        self.export_btn = acts.add(button(acts, 'Export WAV…', self.export_unit, 'Save the unit as a WAV file.'))
        acts2 = FlowRow(right, gap=4)
        acts2.grid(row=6, column=0, sticky='ew', pady=(6, 0))
        acts2.add(ttk.Label(acts2, text='Replace this unit:'))
        self.file_btn = acts2.add(button(acts2, 'Replace from WAV…', self.replace_from_file, 'Replace this unit with a '
                                         'recording of the same sound (any sample rate, mono or stereo). Trim it to '
                                         'just that sound first.'), gap=8)
        self.rec_btn = acts2.add(button(acts2, '● Record…', self.replace_from_mic, 'Record the sound with your '
                                        'microphone and put it into this unit.'))
        self.keep_senone = tk.BooleanVar(value=False)
        acts2.add(check(acts2, 'keep duration and energy statistics', self.keep_senone, 'On: the engine keeps '
                        'planning the old duration and loudness for this unit. Off (default): they are taken from your '
                        'recording.'), gap=12)
        self.trim = tk.BooleanVar(value=True)
        acts2.add(check(acts2, 'trim silence', self.trim, 'Cut the quiet parts at the start and the end of the '
                        'recording (everything more than 35 dB below its peak) before encoding: the whole take '
                        'becomes the unit.'), gap=12)
        cmp_ = ttk.Frame(right)
        cmp_.columnconfigure(0, weight=1)
        cmp_.grid(row=7, column=0, sticky='ew', pady=(8, 0))
        self.before = ClipPlayer(cmp_, self.app, 'Before', 'the unit before the replacement')
        self.before.grid(row=0, column=0, sticky='ew')
        self.after_ = ClipPlayer(cmp_, self.app, 'After', 'the replaced unit')
        self.after_.grid(row=1, column=0, sticky='ew')
        self.result = TextPanel(right, self.app, height=5, width=30, tooltip='Encoder report of the last '
                                'replacement: how closely the encoded unit matches your recording (segmental SNR '
                                'in dB; higher is closer).')
        self.result.grid(row=8, column=0, sticky='ew', pady=(6, 0))
        self._rows: List[dict] = []
        self._shown_for: Optional[str] = None
        self._update_buttons()

    def _canvas(self, parent: ttk.Frame, row: int, height: int, tooltip: str) -> tk.Canvas:
        c = tk.Canvas(parent, height=height, width=240, highlightthickness=1, borderwidth=0)
        c._vf_role = 'plot'
        c.grid(row=row, column=0, sticky='nsew', pady=2)
        tip(c, tooltip)
        c.bind('<Configure>', lambda e: self._schedule_redraw())
        return c

    # ------------------------------------------------------------------ lifecycle
    def on_show(self) -> None:
        if self.app.session.current is None:
            try:
                self.app.session.open('mary')
            except VoiceForgeError as e:
                self.app.show_exception(e, 'opening Mary')
                return
        self._refresh_list()

    def on_session(self, event: str) -> None:
        if self.winfo_ismapped():
            self._refresh_list()

    def on_theme(self) -> None:
        self._redraw()

    def _entry(self):
        return self.app.session.current

    def _refresh_list(self, force: bool = False) -> None:
        e = self._entry()
        key = '%s:%d' % (e.id, id(e.voice)) if e else None
        if key == self._shown_for and not force:
            return
        self._shown_for = key
        self.search()

    # ------------------------------------------------------------------ list
    def _fill(self, rows: List[dict], note: str = '') -> None:
        self.tree.delete(*self.tree.get_children())
        for r in rows[:5000]:
            self.tree.insert('', 'end', iid=str(r['unit']) if not self.tree.exists(str(r['unit'])) else None,
                             values=tuple('' if r.get(k) is None else r.get(k) for k, _, _ in COLUMNS))
        more = ' (first 5000 shown)' if len(rows) > 5000 else ''
        self.count.configure(text='%d unit(s)%s%s' % (len(rows), more, ('  ' + note) if note else ''))

    def search(self) -> None:
        e = self._entry()
        if e is None:
            self._fill([])
            return
        with e.lock:
            rows = e.rows()
        self._rows = rows
        self._fill(cli.find_units(rows, self.query.get()))

    def sentence_units(self) -> None:
        e = self._entry()
        text = ' '.join(self.sentence.get().split())
        if e is None or not text:
            return
        src = e.speak_source()

        def work(job):
            from ...ms.pipeline import available_engines, synthesize
            eng = 'hybrid' if available_engines()['hybrid'] else 'python'
            r = synthesize(src, text, engine=eng)
            return r.engine, [int(sg.unit) for sg in r.segments], [sg.name for sg in r.segments]

        def done(res):
            engine, units, names = res
            with e.lock:
                rows = {r['unit']: r for r in e.rows()}
            sel = [rows[u] for u in units if u in rows]
            self.tree.delete(*self.tree.get_children())
            for i, r in enumerate(sel):
                self.tree.insert('', 'end', iid='%d#%d' % (r['unit'], i),
                                 values=tuple('' if r.get(k) is None else r.get(k) for k, _, _ in COLUMNS))
            self.count.configure(text='%d units speak "%s" (%s path), in order' % (len(sel), text, engine))
        self.app.run_job('finding the units of a sentence', work, done, busy=[self.sentence_btn])

    # ------------------------------------------------------------------ one unit
    def _selected(self) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        uid = int(str(self.tree.item(sel[0], 'values')[0]))
        self.show_unit(uid)

    def show_unit(self, uid: int) -> None:
        from ...ms import inventory as inv_mod, synth
        e = self._entry()
        if e is None:
            return
        v = e.voice
        if not 1 <= uid <= v.inventory.n_units or v.inventory.units[uid] is None:
            self.head.configure(text='Unit %d is empty' % uid)
            return
        with e.lock:
            u = v.inventory.units[uid]
            self.track = inv_mod.unit_track(v.inventory, u)
            self.unit_pcm = synth.render_unit(v, uid, natural=True)
            label = v.unit_label(uid)
            rec = v.senone_of(uid)
        self.uid = uid
        self.rate = v.inventory.sample_rate
        tr = self.track
        voiced = sum(1 for x in tr['voiced'] if x)
        f0 = [x for x in tr['f0_hz'] if x > 0]
        self.head.configure(text='Unit %d   %s' % (uid, label))
        txt = '%d frames, %d samples (%.0f ms), %d%% voiced' % (tr['n_frames'], tr['n_samples'],
                                                                1000.0 * tr['n_samples'] / self.rate,
                                                                round(100.0 * voiced / max(1, tr['n_frames'])))
        if f0:
            txt += ', pitch %.0f-%.0f Hz' % (min(f0), max(f0))
        if rec is not None:
            txt += '.  Engine plans %.0f ms (sd %.1f), energy e1 %.2f / e2 %.2f.' % (rec.dur_mean, rec.dur_sd,
                                                                                   rec.e1, rec.e2)
        self.info.configure(text=txt)
        self._redraw()
        self._update_buttons()

    def destroy(self) -> None:
        if self._redraw_after:
            try:
                self.after_cancel(self._redraw_after)
            except tk.TclError:
                pass
            self._redraw_after = None
        super().destroy()

    def _schedule_redraw(self) -> None:
        if self._redraw_after:
            try:
                self.after_cancel(self._redraw_after)
            except tk.TclError:
                pass
        self._redraw_after = self.after(80, self._redraw)

    def _redraw(self) -> None:
        self._redraw_after = None
        c = self.colors
        if self.unit_pcm is None or self.track is None:
            for cv in (self.wave, self.spec, self.lsf):
                plots.draw_message(cv, 'select a unit', c)
            return
        marks = self.track['frame_start']
        plots.draw_waveform(self.wave, self.unit_pcm, self.rate, c, marks=marks)
        plots.draw_spectrogram(self.spec, self.unit_pcm, self.rate, c, self.app.theme.dark)
        plots.draw_lsf_tracks(self.lsf, self.track, self.rate, c)

    def _update_buttons(self) -> None:
        st = ['!disabled'] if self.uid is not None else ['disabled']
        for b in (self.play_btn, self.export_btn, self.file_btn, self.rec_btn):
            b.state(st)

    def play_unit(self) -> None:
        if self.unit_pcm is not None:
            self.app.play(self.unit_pcm, self.rate)

    def export_unit(self) -> None:
        e = self._entry()
        if self.unit_pcm is None or e is None:
            return
        label = e.voice.unit_label(self.uid)
        path = self.app.ask_save_file(title='Export unit', defaultextension='.wav', filetypes=[('WAV audio', '*.wav')],
                                      initialfile='%04d_%s.wav' % (self.uid, cli.slug(label)))
        if path:
            cli.write_wav_file(path, self.unit_pcm, self.rate)
            self.app.set_status('unit %d saved to %s' % (self.uid, path))

    # ------------------------------------------------------------------ replace
    def replace_from_file(self) -> None:
        if self.uid is None:
            return
        path = self.app.ask_open_file(title='Recording for unit %d' % self.uid, filetypes=[('WAV audio', '*.wav')])
        if not path:
            return
        from ...wavio import read_wav
        try:
            pcm, sr = read_wav(path, dtype=np.int16)
        except (VoiceForgeError, OSError) as e:
            self.app.show_exception(e, 'reading %s' % path)
            return
        self.replace(pcm, int(sr))

    def replace_from_mic(self) -> None:
        if self.uid is None:
            return
        e = self._entry()
        label = e.voice.unit_label(self.uid) if e else ''
        RecorderDialog(self.app, 'Record unit %d (%s)' % (self.uid, label),
                       'Say just the sound of %s (the phone %s), as it sounds inside a word. Keep it short; the '
                       'encoder fits your take into the unit.' % (label, label.split('[')[0]),
                       lambda pcm, rate, _t: self.replace(pcm, rate), transcript=None, max_seconds=5)

    def replace(self, pcm: np.ndarray, sr: int) -> None:
        e = self._entry()
        uid = self.uid
        if e is None or uid is None:
            return
        db = cli.silent_level(pcm)
        if db is not None:
            self.app.show_error(cli.silent_message('The recording', db))
            return
        if self.trim.get():
            pcm = trim_ends(pcm, sr)
            if len(pcm) < int(0.01 * sr):
                self.app.show_error('After trimming the silence, almost nothing of the recording is left. Record '
                                    'the sound louder, or untick "trim silence".')
                return
        before = None if self.unit_pcm is None else self.unit_pcm.copy()
        old_voice = e.voice
        keep = bool(self.keep_senone.get())

        def work(job):
            from ...ms import encoder, synth
            job.progress(0.1, 'encoding the recording into unit %d' % uid)
            with e.lock:
                new, rep = encoder.replace_units(old_voice, {uid: (pcm, sr)}, update_senone=not keep)
            job.check()
            job.progress(0.85, 'rendering the new unit')
            return new, rep, synth.render_unit(new, uid, natural=True)

        def done(res):
            new, rep, out = res
            if e.voice is not old_voice:
                self.app.show_error('The voice changed while the unit was being encoded; the replacement was not '
                                    'applied. Try again.')
                return
            renamed = new.guid != old_voice.guid
            e.replace_voice(new, 'unit %d replaced' % uid)
            self.app.session.changed(e)
            self.before.set_clip(before, self.rate, name='unit%d_before' % uid)
            self.after_.set_clip(out, new.inventory.sample_rate, name='unit%d_after' % uid)
            r = rep.get(uid, {})
            parts = ['unit %d replaced' % uid]
            for k, lab in (('snr_db', 'encoding SNR %s dB'), ('frames', '%s frames'),
                           ('voiced_frames', '%s voiced'), ('dur_mean_ms', 'planned duration %s ms'),
                           ('level_db', 'recording level %s dBFS')):
                if k in r:
                    parts.append(lab % cli._fmt(float(r[k]) if not isinstance(r[k], int) else r[k]))
            self.result.set('; '.join(parts) + '\n')
            if renamed:
                self.result.append('The stock voice was copied first: you are editing %s (%s).\n'
                                   % (new.name, new.guid), 'warn')
            self.result.append('Unsaved: save the voice on Build & Install (or File > Save).\n', 'muted')
            self.result.text.see('1.0')                        # the result line first, not the last note
            self._shown_for = '%s:%d' % (e.id, id(e.voice))
            self.show_unit(uid)
        self.app.run_job('replacing unit %d' % uid, work, done, busy=[self.file_btn, self.rec_btn])
