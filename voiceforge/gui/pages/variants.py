"""Variants & Effects: the extra engine modes of the current voice (stored in its .cfg).

A variant is the same voice with engine effects applied (whisper, reverb, telephone filter,
monotone...) and its own mode GUID, so MS Agent can select it like a separate voice; or a hidden
variant reachable only through a ``\\Chr="Tag"\\`` text tag. Edits work on a session copy (a stock
voice is cloned with fresh GUIDs first).
"""
from __future__ import annotations

import copy
import tkinter as tk
from tkinter import ttk
from typing import List, Optional

from ... import cli, limits
from ...errors import VoiceForgeError
from ..tooltip import tip
from ..widgets import ClipPlayer, FlowRow, LimitBadge, TextPanel, VoiceChooser, button, check, entry, limit_bounds, spin
from .base import Page


def _largest_gain(text: str):
    """The largest |gain:DB| of a comma-separated effect list (for the extreme-mode badge), or None."""
    import re
    vals = []
    for m in re.finditer(r'gain\s*:\s*([-+]?[0-9]+(?:[.,][0-9]*)?)', str(text), re.IGNORECASE):
        try:
            vals.append(float(m.group(1).replace(',', '.')))
        except ValueError:
            pass
    return max(vals, key=abs) if vals else None

__all__ = ['VariantsPage']


class VariantsPage(Page):
    key = 'variants'
    title = 'Variants & Effects'
    subtitle = 'Extra modes of a voice: whisper, hall, telephone, robot… each with its own GUID or text tag.'
    help_topic = 'variants-and-effects'
    nav_tip = 'Add or remove effect variants (whisper, reverb, telephone, robot...) of the current voice.'

    def build(self, body: ttk.Frame) -> None:
        from ...ms import transform
        body.columnconfigure(0, weight=2)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(1, weight=1)
        top = ttk.Frame(body)
        top.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 8))
        self.chooser = VoiceChooser(top, self.app, 'Voice:', 'The voice whose variants you edit (the current voice).',
                                    follow_current=True)
        self.chooser.grid(row=0, column=0, sticky='w')
        # ---- list
        left = ttk.Frame(body)
        left.grid(row=1, column=0, sticky='nsew', padx=(0, 16))
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)
        # narrow at the minimum window size; the GUID and effects columns take every extra pixel
        cols = (('where', 'In', 40), ('guid', 'Mode GUID / tag', 150), ('effects', 'Effects', 50))
        self.tree = ttk.Treeview(left, columns=[c[0] for c in cols], show='tree headings', selectmode='browse')
        self.tree.heading('#0', text='Variant')
        self.tree.column('#0', width=130, minwidth=80, stretch=False)
        for k, lab, w in cols:
            self.tree.heading(k, text=lab)
            self.tree.column(k, width=w, minwidth=min(w, 60), stretch=k in ('guid', 'effects'))
        self.tree.grid(row=0, column=0, sticky='nsew')
        tip(self.tree, 'The variants of the voice. A GUID means MS Agent can select it as a voice of its own; '
                       '"hidden" variants are reached only with their \\Chr="Tag"\\ text tag.')
        acts = FlowRow(left)
        acts.grid(row=1, column=0, sticky='ew', pady=(8, 0))
        self.remove_btn = acts.add(button(acts, 'Remove', self.remove, 'Remove the selected variant from the voice (a '
                                          'session copy; save to keep the change).'))
        sy = acts.add(ttk.Frame(acts), gap=18)
        ttk.Label(sy, text='Say:').pack(side='left', padx=(0, 4))
        self.say = tk.StringVar(value='This is how the variant sounds.')
        entry(sy, self.say, 'Sentence for Preview.', width=20).pack(side='left')
        self.preview_btn = acts.add(button(acts, '▶ Preview', self.preview, 'Speak the sentence with the selected '
                                           'variant (or the voice itself when none is selected).',
                                           style='Accent.TButton'))
        acts.add(button(acts, '■', self.app.stop_audio, 'Stop playback.', width=3))
        self.note = TextPanel(left, self.app, height=4, width=30, tooltip='Notes about the last change.')
        self.note.grid(row=2, column=0, sticky='ew', pady=(8, 0))
        # ---- add form
        right = ttk.Frame(body)
        right.grid(row=1, column=1, sticky='nsew')
        right.columnconfigure(1, weight=1)
        ttk.Label(right, text='Add a variant', style='Section.TLabel').grid(row=0, column=0, columnspan=2, sticky='w')
        ttk.Label(right, text='Name').grid(row=1, column=0, sticky='w', pady=(6, 0))
        self.vname = tk.StringVar(value='{name} on the Phone')
        entry(right, self.vname, 'Mode name as SAPI 4 lists it; {name} is replaced by the voice name.', width=20).grid(
            row=1, column=1, sticky='ew', padx=6, pady=(6, 0))
        ttk.Label(right, text='Effects').grid(row=2, column=0, sticky='nw', pady=(6, 0))
        lf = ttk.Frame(right)
        lf.grid(row=2, column=1, sticky='ew', padx=6, pady=(6, 0))
        lf.columnconfigure(0, weight=1)
        self.effects = tk.Listbox(lf, selectmode='multiple', height=9, exportselection=False, activestyle='none',
                                  relief='flat', highlightthickness=1, font='VFMono', width=28)
        self.effect_names = list(transform.NAMED_EFFECTS)
        for n in self.effect_names:
            desc = transform.NAMED_EFFECTS[n][0].split('(')[0].split(':')[0].strip()
            self.effects.insert('end', '%-10s %s' % (n, desc[:40]))
        self.effects.grid(row=0, column=0, sticky='ew')
        sb = ttk.Scrollbar(lf, orient='vertical', command=self.effects.yview)
        self.effects.configure(yscrollcommand=sb.set)
        sb.grid(row=0, column=1, sticky='ns')
        tip(self.effects, 'Click to select one or more ready-made effects (applied in list order). Combine a filter '
                          'with a reverb, for example telephone + hall.')
        if 'telephone' in self.effect_names:
            self.effects.selection_set(self.effect_names.index('telephone'))
        ttk.Label(right, text='More effects').grid(row=3, column=0, sticky='w', pady=(6, 0))
        self.more = tk.StringVar(value='gain:3')
        entry(right, self.more, 'Optional effect specs, comma-separated: reverb:1..7, bandpass:LO:HI, lowpass:HZ, '
                                'highpass:HZ, resonator:HZ:BW, gain:DB (make-up gain, often needed after a '
                                'filter).', width=20).grid(row=3, column=1, sticky='ew', padx=6, pady=(6, 0))
        self.gain_badge = LimitBadge(right, self.more, 'ms.effect_gain_db', parse=_largest_gain)
        self.gain_badge.grid(row=3, column=1, sticky='e', padx=(0, 10), pady=(6, 0))
        ttk.Label(right, text='Text tag').grid(row=4, column=0, sticky='w', pady=(6, 0))
        self.tag = tk.StringVar()
        entry(right, self.tag, 'Optional: a tag so that \\Chr="Tag"\\ inside spoken text switches to this variant '
                               '(for example Whisper).', width=16).grid(row=4, column=1, sticky='w', padx=6, pady=(6, 0))
        opts = ttk.Frame(right)
        opts.grid(row=5, column=1, sticky='w', padx=6, pady=(6, 0))
        self.hidden = tk.BooleanVar(value=False)
        check(opts, 'hidden (tag only)', self.hidden, 'No mode GUID: the variant does not appear as a voice of its own '
              'and is reached only through its text tag.').pack(side='top', anchor='w')
        self.embedded = tk.BooleanVar(value=False)
        check(opts, 'store inside the .vce', self.embedded, 'Store the variant inside the .vce instead of the .cfg. '
              'Only FMT_V2 voices (Mary, Mike and voices designed from them) support it; leave off when unsure.').pack(
            side='top', anchor='w', pady=(4, 0))
        ttk.Label(right, text='Pitch factor').grid(row=6, column=0, sticky='w', pady=(6, 0))
        self.vpitch = tk.StringVar(value='1.0')
        lo, hi = limit_bounds('ms.pitch_scale')
        self.vpitch_spin = spin(right, self.vpitch, lo, hi, 0.05, lambda: 'The variant speaks at the voice\'s base '
                                'pitch times this (%g to %g%s). 1 = same pitch.' % (limit_bounds('ms.pitch_scale') + (
                                    '; extreme values mode, normally 0.25 to 4' if limits.extreme() else '',)), width=7)
        self.vpitch_spin.grid(row=6, column=1, sticky='w', padx=6, pady=(6, 0))
        self.vpitch_badge = LimitBadge(right, self.vpitch, 'ms.pitch_scale')
        self.vpitch_badge.grid(row=6, column=1, sticky='w', padx=(80, 0), pady=(6, 0))
        ttk.Label(right, text='Ref. speed').grid(row=7, column=0, sticky='w', pady=(6, 0))
        self.vwpm = tk.StringVar(value='')
        spin(right, self.vwpm, 30, 400, 5, 'Optional, words per minute: changes how absolute speed requests (\\Spd\\, '
             'an MS Agent character\'s speed) are read, not the default tempo. Empty = inherit.', width=7).grid(
            row=7, column=1, sticky='w', padx=6, pady=(6, 0))
        self.add_btn = button(right, 'Add variant', self.add, 'Add the variant to the voice (fresh mode GUID unless '
                              'hidden).', style='Accent.TButton')
        self.add_btn.grid(row=8, column=1, sticky='w', padx=6, pady=(12, 0))
        self.player = ClipPlayer(right, self.app, 'Last preview', 'the last variant preview')
        self.player.grid(row=9, column=0, columnspan=2, sticky='ew', pady=(14, 0))

    # ------------------------------------------------------------------ list
    def on_extreme(self, on: bool) -> None:
        """View > Extreme values changed: the pitch factor reaches 0.1..20 and gains -120..+60 dB while it is on (the
        library checks the variant with the same limits)."""
        lo, hi = limit_bounds('ms.pitch_scale')
        try:
            self.vpitch_spin.configure(from_=lo, to=hi)
        except tk.TclError:
            pass
        for b in (self.vpitch_badge, self.gain_badge):
            b.update_badge()

    def on_show(self) -> None:
        if self.app.session.current is None:
            try:
                self.app.session.open('mary')
            except VoiceForgeError as e:
                self.app.show_exception(e, 'opening Mary')
        self.refresh()

    def on_session(self, event: str) -> None:
        self.refresh()

    def refresh(self) -> None:
        self.tree.delete(*self.tree.get_children())
        e = self.app.session.current
        if e is None:
            return
        for r in cli._variant_rows(e.voice):
            gid = 'hidden, tag %s' % (r['chr_tag'] or '-') if r['hidden'] else r['guid']
            if not r['hidden'] and r['chr_tag']:
                gid += '  tag %s' % r['chr_tag']
            self.tree.insert('', 'end', iid=str(r['index']), text=r['name'] or '?',
                             values=(r['where'], gid, '; '.join(r['effects'])))

    def _selected_index(self) -> Optional[str]:
        s = self.tree.selection()
        return s[0] if s else None

    # ------------------------------------------------------------------ edits
    def _effects(self) -> List[str]:
        effs = [self.effect_names[i] for i in self.effects.curselection()]
        effs += [x.strip() for x in self.more.get().split(',') if x.strip()]
        return effs

    def add(self) -> None:
        e = self.app.session.current
        if e is None:
            self.app.show_error('Open a voice first.')
            return
        try:
            pitch = float(self.vpitch.get() or 1.0)
            wpm = int(float(self.vwpm.get())) if self.vwpm.get().strip() else None
        except ValueError:
            self.app.show_error('The pitch factor and the reference speed must be numbers.')
            return
        effects = self._effects()
        if self.tag.get().strip() == '' and self.hidden.get():
            self.app.show_error('A hidden variant needs a text tag, otherwise nothing can select it.')
            return
        with e.lock:
            cand = copy.deepcopy(e.voice)
            notes = []
            if cli.stock_guid_reused(cand):
                old = cand.name
                cand = cand.clone(name='%s Custom' % old, new_guid=True)
                notes.append('%s carries a stock GUID, so the variant went into a copy named %s.' % (old, cand.name))
            try:
                d, n2 = cli.add_variant_to(cand, self.vname.get(), effects, chr_tag=self.tag.get().strip(),
                                           hidden=bool(self.hidden.get()),
                                           pitch_scale=pitch if abs(pitch - 1.0) > 1e-9 else None,
                                           base_speed_wpm=wpm, embedded=bool(self.embedded.get()))
            except (VoiceForgeError, ValueError) as ex:
                self.app.show_exception(ex, 'adding the variant')
                return
            errs = cand.validate(strict=False)
            if errs:
                self.app.show_error('The variant would make the voice invalid: %s' % errs[0], problems=errs)
                return
            e.replace_voice(cand, 'variant %s added' % d.get('mode_name'))
        self.app.session.changed(e)
        self.note.set('Added "%s" %s\n' % (d.get('mode_name'), d.get('new_mode_guid') or ''), 'ok')
        for n in notes + n2:
            self.note.append(n + '\n', 'muted')
        self.note.append('Unsaved: save the voice on Build & Install (or File > Save).\n', 'muted')

    def remove(self) -> None:
        e = self.app.session.current
        idx = self._selected_index()
        if e is None or idx is None:
            self.app.set_status('select a variant to remove')
            return
        name = self.tree.item(idx, 'text')
        if not self.app.ask_yes_no('Remove variant', 'Remove the variant "%s" from %s?' % (name, e.voice.name)):
            return
        with e.lock:
            cand = copy.deepcopy(e.voice)
            if cli.stock_guid_reused(cand):
                cand = cand.clone(name='%s Custom' % cand.name, new_guid=True)
            try:
                where, pos = cli.find_variant(cand, idx)
            except VoiceForgeError as ex:
                self.app.show_exception(ex, 'removing the variant')
                return
            (cand.variants if where == '.cfg' else cand.embedded_variants).pop(pos)
            e.replace_voice(cand, 'variant %s removed' % name)
        self.app.session.changed(e)
        self.note.set('Removed "%s".\n' % name, 'ok')

    def preview(self) -> None:
        e = self.app.session.current
        if e is None:
            return
        idx = self._selected_index()
        variant = self.tree.item(idx, 'text') if idx else None
        text = ' '.join(self.say.get().split()) or 'Hello.'
        voice = e.voice

        def work(job):
            from ...ms.pipeline import synthesize
            return synthesize(voice, text, engine='auto', variant=variant)

        def done(r):
            self.player.set_clip(r.pcm, r.rate, '%s, %s path' % (variant or voice.name, r.engine),
                                 name=variant or voice.name)
            self.app.play(r.pcm, r.rate)
        self.app.run_job('speaking %s' % (variant or voice.name), work, done, busy=[self.preview_btn])
