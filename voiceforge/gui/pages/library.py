"""Library: every voice VoiceForge knows about, in one tree.

Groups: voices open in this session, the pack's stock Microsoft voices, project folders, the L&H
TTS3000 voices of the pack, TruVoice, and the SAPI 4 voices installed on this computer (scanned in
the background). Selecting a voice shows what is inside it; Listen renders a sentence.
"""
from __future__ import annotations

import os
import tkinter as tk
from tkinter import ttk
from typing import Any, Dict, List, Optional

from ... import cli
from ...errors import VoiceForgeError
from ..tooltip import tip
from ..widgets import FlowRow, TextPanel, button, entry
from .base import Page

__all__ = ['LibraryPage']

GROUPS = [
    ('g:session', 'Open in VoiceForge'),
    ('g:stock', 'Stock Microsoft voices (pack)'),
    ('g:projects', 'Voice projects (*.vfvoice)'),
    ('g:lh', 'L&H TTS3000 voices (pack)'),
    ('g:tv', 'TruVoice voices'),
    ('g:installed', 'Installed SAPI 4 voices'),
]


class LibraryPage(Page):
    key = 'library'
    title = 'Library'
    subtitle = 'Every voice VoiceForge can work with: open one to edit it, or listen to it.'
    help_topic = 'getting-started'
    help_anchor = 'the-library'
    nav_tip = 'All voices: the open ones, the pack\'s stock voices, your projects, L&H, TruVoice and installed voices.'

    def build(self, body: ttk.Frame) -> None:
        body.columnconfigure(0, weight=2)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        left = ttk.Frame(body)
        left.grid(row=0, column=0, sticky='nsew', padx=(0, 14))
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(left, columns=('kind', 'detail'), show='tree headings', selectmode='browse')
        self.tree.heading('#0', text='Voice')
        self.tree.heading('kind', text='Kind')
        self.tree.heading('detail', text='Details')
        self.tree.column('#0', width=215, minwidth=120, stretch=False)
        self.tree.column('kind', width=80, minwidth=60, stretch=False)
        self.tree.column('detail', width=110, minwidth=80, stretch=True)      # GUIDs: it takes the spare width
        sb = ttk.Scrollbar(left, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.grid(row=0, column=0, sticky='nsew')
        sb.grid(row=0, column=1, sticky='ns')
        tip(self.tree, 'Select a voice to see what is inside it. Double-click (or Open) to work on it: Microsoft '
                       'voices open in the Designer/Units/Variants/Identity/Build pages, L&H and TruVoice voices in '
                       'Character Voices.')
        for gid, label in GROUPS:
            self.tree.insert('', 'end', iid=gid, text=label, open=gid not in ('g:installed', 'g:lh'))
        self.tree.bind('<<TreeviewSelect>>', lambda e: self._selected())
        self.tree.bind('<Double-1>', lambda e: self.open_selected())
        bar = FlowRow(left)
        bar.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(8, 0))
        self.open_btn = bar.add(button(bar, 'Open', self.open_selected, 'Open the selected voice to work on it (it '
                                       'becomes the current voice of the editing pages).', style='Accent.TButton'))
        self.close_btn = bar.add(button(bar, 'Close', self.close_selected, 'Close the selected open voice (asks first '
                                        'when it has unsaved changes).'))
        self.clone_btn = bar.add(button(bar, 'Duplicate', self.clone_selected, 'Make an independent copy of the '
                                        'selected Microsoft voice with fresh GUIDs, named as typed on the right.'))
        bar.add(button(bar, 'Open file…', self.app.open_file_dialog, 'Open a Microsoft voice file (.vce) from disk.'),
                gap=18)
        bar.add(button(bar, 'Open project…', self.app.open_project_dialog,
                       'Open a VoiceForge project folder (*.vfvoice).'))
        self.scan_btn = bar.add(button(bar, 'Refresh', self.refresh_all, 'Look again for projects and installed '
                                                                         'SAPI 4 voices.'))
        # ---- details
        right = ttk.Frame(body)
        right.grid(row=0, column=1, sticky='nsew')
        right.rowconfigure(1, weight=1)
        right.columnconfigure(0, weight=1)
        ttk.Label(right, text='Details', style='Section.TLabel').grid(row=0, column=0, sticky='w')
        self.details = TextPanel(right, self.app, height=14, wrap='word', mono=True, width=26,
                                 tooltip='What is inside the selected voice.')
        self.details.grid(row=1, column=0, sticky='nsew', pady=(4, 8))
        lf = ttk.Frame(right)
        lf.grid(row=2, column=0, sticky='ew')
        lf.columnconfigure(1, weight=1)
        ttk.Label(lf, text='Say:').grid(row=0, column=0, sticky='w')
        self.say = tk.StringVar(value=self.app.settings.preview_text or 'Hello! This is how I sound.')
        entry(lf, self.say, 'The sentence Listen speaks with the selected voice (Microsoft, L&H TTS3000, TruVoice and '
                            'installed voices).', width=12).grid(row=0, column=1, sticky='ew', padx=6)
        self.listen_btn = button(lf, '▶ Listen', self.listen, 'Speak the sentence with the selected voice (the '
                                 'original engine when available). L&H voices speak it through the L&H runtime of '
                                 'the pack; without it they say a short demo phrase.')
        self.listen_btn.grid(row=0, column=2)
        button(lf, '■', self.app.stop_audio, 'Stop playback.', width=3).grid(row=0, column=3, padx=(4, 0))
        ttk.Label(lf, text='Copy name:').grid(row=1, column=0, sticky='w', pady=(6, 0))
        self.clone_name = tk.StringVar()
        entry(lf, self.clone_name, 'Name for Duplicate (empty = "<name> Copy").', width=12).grid(
            row=1, column=1, sticky='ew', padx=6, pady=(6, 0))
        self._installed_loaded = False
        self._lh_cache: Dict[str, Any] = {}

    # ------------------------------------------------------------------ filling
    def on_show(self) -> None:
        self.refresh_session()
        if not self.tree.get_children('g:stock'):
            self.refresh_static()
        if not self._installed_loaded:
            self.refresh_installed()

    def on_session(self, event: str) -> None:
        self.refresh_session()

    def refresh_all(self) -> None:
        self.refresh_session()
        self.refresh_static()
        self.refresh_installed()

    def _clear(self, gid: str) -> None:
        self.tree.delete(*self.tree.get_children(gid))

    def refresh_session(self) -> None:
        sel = self.tree.selection()
        self._clear('g:session')
        for e in self.app.session.entries.values():
            cur = '   ◀ current' if e.id == self.app.session.current_id else ''
            self.tree.insert('g:session', 'end', iid='session:%s' % e.id, text=e.display() + cur,
                             values=('Microsoft', '%s  %s' % (e.voice.guid, e.voice.gender)))
        if sel and self.tree.exists(sel[0]):
            self.tree.selection_set(sel[0])

    def refresh_static(self) -> None:
        session = self.app.session                        # a job never captures Tk objects (worker.py)
        truvoice_rows = self._truvoice_rows

        def work(job):
            out: Dict[str, List[tuple]] = {'stock': [], 'projects': [], 'lh': [], 'tv': []}
            for key in cli.STOCK_MS:
                try:
                    v = session.stock_voice(key)
                    out['stock'].append(('stock:%s' % key, v.name, 'Microsoft', '%s  %s, %d Hz, %d variants'
                                         % (v.guid, v.gender, v.base_pitch_hz or 0, len(v.variants))))
                except VoiceForgeError as e:
                    out['stock'].append(('stock:%s' % key, key.title(), 'unavailable', str(e)[:120]))
            for p in cli.find_projects():
                out['projects'].append(('project:%s' % p, os.path.basename(p), 'project', p))
            for code, ent in sorted(cli.lh_voices().items()):
                for g in ('male', 'female'):
                    if ent.get(g):
                        out['lh'].append(('lh:%s:%s' % (code, g), '%s %s' % (ent['lang'], g), 'L&H TTS3000',
                                          os.path.basename(ent[g])))
            out['tv'] = truvoice_rows()
            return out

        def done(out):
            for group in ('stock', 'projects', 'lh', 'tv'):
                self._clear('g:%s' % group)
                for iid, text, kind, detail in out[group]:
                    if not self.tree.exists(iid):
                        self.tree.insert('g:%s' % group, 'end', iid=iid, text=text, values=(kind, detail))
            if not out['tv']:
                self.tree.insert('g:tv', 'end', iid='tv:none', text='TruVoice was not found',
                                 values=('', 'tv_enua.dll is installed with MS Agent'))
        self.app.run_job('listing voices', work, done, cancellable=False)

    @staticmethod
    def _truvoice_rows() -> List[tuple]:
        rows: List[tuple] = []
        try:
            from ... import character
            b = character.backends().get('truvoice')
            if b is not None and b.available().get('ok'):
                for v in b.voices():
                    rows.append(('tv:%s' % v.get('id'), v.get('label') or v.get('id'), 'TruVoice',
                                 '%s, %s' % (v.get('language', 'American English'), v.get('gender', ''))))
                return rows
        except ImportError:
            pass
        except Exception:                                 # the backend may still be under construction
            pass
        from ..app import truvoice_dll
        dll = truvoice_dll()
        if dll:
            rows.append(('tv:engine', 'TruVoice American English', 'TruVoice', dll))
        return rows

    def refresh_installed(self) -> None:
        self._installed_loaded = True

        def work(job):
            rows, errors = [], []
            try:
                from ...engines import sapi4
                if sapi4.available():
                    for m in sapi4.list_modes():
                        rows.append(('mode:%s' % m['guid'], m['name'], m.get('engine', ''), m['guid']))
                else:
                    errors.append('the engine bridge (tools\\sapi4render) is not available')
            except VoiceForgeError as e:
                errors.append(str(e).splitlines()[0])
            custom = []
            try:
                from ... import install
                for c in install.list_custom_installed():
                    custom.append(('custom:%s' % c['id'], c['id'], 'VoiceForge install', c.get('status', '')))
            except (VoiceForgeError, OSError) as e:
                errors.append(str(e))
            return rows, custom, errors

        def done(res):
            rows, custom, errors = res
            self._clear('g:installed')
            for iid, text, kind, detail in custom + rows:
                if not self.tree.exists(iid):
                    self.tree.insert('g:installed', 'end', iid=iid, text=text, values=(kind, detail))
            for i, err in enumerate(errors):
                self.tree.insert('g:installed', 'end', iid='err:%d' % i, text='(not available)', values=('', err))
            self.tree.item('g:installed', text='Installed SAPI 4 voices (%d)' % len(rows))
        self.app.run_job('scanning installed voices', work, done, cancellable=False)

    # ------------------------------------------------------------------ selection
    def _sel(self) -> Optional[str]:
        s = self.tree.selection()
        return s[0] if s else None

    def _selected(self) -> None:
        iid = self._sel()
        if not iid or iid.startswith('g:'):
            self.details.set('')
            return
        kind, _, rest = iid.partition(':')
        if kind == 'session':
            e = self.app.session.entries.get(rest)
            if e:
                lines = cli.describe_ms_lines(e.voice.describe())
                if e.modified:
                    lines.insert(1, '  UNSAVED CHANGES: %s' % '; '.join(e.history[-4:]))
                self.details.set('\n'.join(lines))
            return
        if kind == 'stock':
            try:
                v = self.app.session.stock_voice(rest)
                self.details.set('\n'.join(cli.describe_ms_lines(v.describe())))
            except VoiceForgeError as ex:
                self.details.set(str(ex), 'err')
            return
        if kind == 'lh':
            self._lh_details(rest)
            return
        values = self.tree.item(iid, 'values')
        self.details.set('%s\n%s' % (self.tree.item(iid, 'text'), '\n'.join(str(v) for v in values if v)))

    def _lh_details(self, spec: str) -> None:
        key = 'lh:' + spec
        if key in self._lh_cache:
            self.details.set('\n'.join(self._lh_cache[key]))
            return

        def work(job):
            return cli.lh_lines(cli.lh_summary(cli.load_lh(key)))

        def done(lines):
            self._lh_cache[key] = lines
            if self._sel() == key:
                self.details.set('\n'.join(lines))
        self.app.run_job('reading %s' % key, work, done, cancellable=False)

    # ------------------------------------------------------------------ actions
    def open_selected(self) -> None:
        iid = self._sel()
        if not iid or iid.startswith(('g:', 'err:', 'mode:', 'custom:')):
            if iid and iid.startswith('mode:'):
                self.app.info('Installed voice', 'Installed SAPI 4 voices are listed for reference. To edit a '
                                                 'Microsoft voice, open its .vce file or a stock voice.')
            return
        kind, _, rest = iid.partition(':')
        if kind == 'session':
            self.app.session.set_current(rest)
            self.app.set_status('working on %s' % self.app.session.current.voice.name)
        elif kind == 'stock':
            self.app.open_path(rest)
        elif kind == 'project':
            self.app.open_path(rest)
        elif kind in ('lh', 'tv'):
            engine = 'tts3000' if kind == 'lh' else 'truvoice'
            page = self.app.show_page('characters')
            opener = getattr(page, 'open_voice', None)
            if callable(opener):
                opener(engine, rest.replace(':', '/') if kind == 'lh' else rest)

    def close_selected(self) -> None:
        iid = self._sel()
        if not iid or not iid.startswith('session:'):
            self.app.set_status('select an open voice (under "Open in VoiceForge") to close it')
            return
        e = self.app.session.entries.get(iid.split(':', 1)[1])
        if e is None:
            return
        if e.modified and not self.app.ask_yes_no('Close voice', '%s has unsaved changes. Close it anyway?' % e.voice.name):
            return
        self.app.session.close(e.id)

    def clone_selected(self) -> None:
        iid = self._sel()
        if not iid or not iid.startswith(('session:', 'stock:')):
            self.app.set_status('select a Microsoft voice to duplicate')
            return
        kind, _, rest = iid.partition(':')
        voice = self.app.session.entries[rest].voice if kind == 'session' else self.app.session.stock_voice(rest)
        name = self.clone_name.get().strip() or '%s Copy' % voice.name
        why = cli.identity_problem('name', name)
        if why:
            self.app.show_error(why)
            return
        v = voice.clone(name=name, new_guid=True)
        self.app.session.add(v, 'clone')
        self.app.set_status('duplicated %s as %s %s' % (voice.name, v.name, v.guid))

    def _lh_text_route(self) -> bool:
        """True when L&H voices can speak typed text (the TTS3000 character backend has a renderer)."""
        page = self.app.page('characters')
        if not callable(getattr(page, 'preview_voice', None)):
            return False
        chars = (self.app.engines or {}).get('characters')
        if not chars or 'tts3000' not in chars:
            try:                                             # not probed yet: ask the backend
                from ... import character
                b = character.backends().get('tts3000')
                return bool(b is not None and b.available().get('ok'))
            except Exception:                                # the backend may be missing in a partial install
                return False
        return bool(chars['tts3000'].get('ok'))

    def listen(self) -> None:
        iid = self._sel()
        text = ' '.join(self.say.get().split())
        if not iid or iid.startswith(('g:', 'err:', 'custom:')):
            self.app.set_status('select a voice first')
            return
        if not text:
            self.app.show_error('Type a sentence to say.')
            return
        self.app.settings.preview_text = text
        kind, _, rest = iid.partition(':')
        if kind in ('session', 'stock', 'project'):
            src: Any
            if kind == 'session':
                src = self.app.session.entries[rest].speak_source()
            elif kind == 'stock':
                src = self.app.session.voice_for('stock:%s' % rest)
            else:
                src = rest

            def work(job):
                from ...ms.pipeline import synthesize
                return synthesize(src, text, engine='auto')

            def done(r):
                self.app.play(r.pcm, r.rate)
                self.app.set_status('%s path, %.1f s%s' % (r.engine, r.seconds, ('; ' + r.notes[0]) if r.notes else ''))
            self.app.run_job('speaking', work, done, busy=[self.listen_btn])
        elif kind == 'lh' and self._lh_text_route():
            page = self.app.page('characters')
            page.preview_voice('tts3000', rest.replace(':', '/'), text)       # type: ignore[attr-defined]
        elif kind == 'lh':
            self.app.set_status('The L&H text route is not available here (no tools\\lhtext, no installed L&H '
                                'engine), so '
                                'Listen plays a short demo phrase instead of your sentence.')

            def work_lh(job):
                from ...engines import lhharness
                vf = cli.load_lh('lh:' + rest)
                r = lhharness.render_phones(vf.path, cli.lh_default_phones(vf))
                return r.pcm, r.rate
            self.app.run_job('speaking (L&H demo phrase)', work_lh, lambda r: self.app.play(*r), busy=[self.listen_btn])
        elif kind == 'mode':
            def work_mode(job):
                from ...engines import sapi4
                r = sapi4.render(text, voice=rest)
                return r.pcm, r.rate
            self.app.run_job('speaking (installed voice)', work_mode, lambda r: self.app.play(*r),
                             busy=[self.listen_btn])
        elif kind == 'tv':
            page = self.app.page('characters')
            hook = getattr(page, 'preview_voice', None)
            if callable(hook):
                hook('truvoice', rest, text)
            else:
                self.app.set_status('TruVoice previews are made on the Character Voices page')
