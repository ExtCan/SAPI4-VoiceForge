"""Dictionary: teach the original engines how to say names and new words (:mod:`voiceforge.lexicon`).

One tab per engine (Microsoft, TruVoice, TTS3000). Each tab shows, first, where that engine keeps
the user's words and what that means (per Windows user or per machine, whether an administrator step
is needed, whether MS Agent uses the words at all), then the word list with a search box, an editor
(word, pronunciation in the engine's own notation or in IPA, a symbol picker, "Look up" = how the
engine says it now, "Test" = hear it with the original engine without saving), CSV import/export,
a health check and the backups VoiceForge made before each change, with Restore.

Safety rules of this page (on top of the library's):

* nothing is written until Add / Remove / Import / Restore / Repair is pressed, and each of these is
  backed up first by the library;
* "Replace all words" on import is refused when the file has no usable row (it would empty the
  dictionary) and asks first otherwise;
* a backup is checked before it is restored: a file the engine would reject is refused;
* VoiceForge never runs the install scripts; it writes them and says how to run them.
"""
from __future__ import annotations

import datetime
import os
import re
import tkinter as tk
from tkinter import ttk
from typing import Any, Dict, List, Optional

import numpy as np

from ...errors import VoiceForgeError
from ..tooltip import tip
from ..widgets import ClipPlayer, ExtremeBadge, FlowRow, TextPanel, button, check, combo, copy_text, entry, wrap_label
from .base import Page

__all__ = ['DictionaryPage', 'ENGINE_TABS', 'storage_summary', 'palette_items', 'csv_preview', 'backup_label',
           'VOICES', 'pron_error_text', 'TIPS']

#: (engine id, tab title)
ENGINE_TABS = [('microsoft', 'Microsoft (Sam, Mary, Mike)'), ('truvoice', 'L&H TruVoice'), ('tts3000', 'L&H TTS3000')]

#: voices to test words with, per engine (the first is the library's default)
VOICES: Dict[str, List[str]] = {
    'microsoft': ['Sam', 'Mary', 'Mike'],
    'truvoice': ['Adult Male #%d, American English (TruVoice)' % i for i in range(1, 9)]
    + ['Adult Female #%d, American English (TruVoice)' % i for i in (1, 2)],
    'tts3000': ['Adult Male #1 British English (L&H)', 'Adult Female #1 British English (L&H)'],
}

def _ms_longest_spoken() -> int:
    try:
        from ...lexicon import ms
        return int(ms.MAX_SPOKEN_WORD)
    except (ImportError, AttributeError, ValueError):
        return 593


#: the longest Microsoft word the engine still uses in speech (measured: 593 letters; longer ones are saved
#: but spelled out or dropped). The Add button asks :func:`voiceforge.lexicon.word_warnings`, which knows
#: this limit and the other words the engine skips.
MS_LONGEST_SPOKEN = _ms_longest_spoken()

#: tooltips written for this page (the library's PARAM_HELP is worded for programmers: "ipa=True", "confirm")
TIPS = {
    'pron': 'How to say the word: in the engine\'s own notation (pick symbols from the Symbols list; the line below '
            'shows the rules), or in IPA with "this is IPA" ticked.',
    'ipa': 'Tick this when "Say it as" is written in IPA (for example təˈmɑːtoʊ): VoiceForge converts it to the '
           'engine\'s notation.',
    'import': 'Add the words of a CSV file (word, pronunciation, IPA). Rows exported from another engine come in '
              'through their IPA column. With "replace all words" ticked the file\'s words replace the whole '
              'dictionary: VoiceForge shows what would be removed and skipped and asks first, and refuses a file with '
              'no usable row.',
}

#: notes of the library's location report that the page already says in its own words (or in API words)
_REPEATED_NOTES = ('Only an administrator can change', 'One file per Windows user', 'The engine reads it once',
                   'Uninstalling a Microsoft voice', 'TruVoice reads the dictionary once', 'At most ', 'Explicit file:')

_NOT_A_PHONE = re.compile(r"'([^']*)' is not a phone of this engine \(([^)]*)\)")


def pron_error_text(message: str) -> str:
    """A pronunciation error as people read it: the Microsoft library names every bad token with the whole
    list of 39 phones after each one; say which tokens are wrong once and point to the Symbols list."""
    text = str(message)
    bad = _NOT_A_PHONE.findall(text)
    if not bad:
        return text
    rest = [p.strip() for p in _NOT_A_PHONE.sub('', text).split(';') if p.strip(' ;')]
    toks = list(dict.fromkeys(t for t, _ in bad))
    quoted = ', '.join("'%s'" % t for t in toks)
    head = ('%s is not a phone of this engine' % quoted if len(toks) == 1 else
            '%s are not phones of this engine' % quoted)
    out = '%s. Its phones: %s (also in the Symbols list).' % (head, bad[0][1])
    return '; '.join(rest + [out]) if rest else out


def storage_summary(engine: str, loc: Any) -> List[str]:
    """Plain sentences about where ``engine`` keeps the words and what a user must know (``loc``: a
    :class:`voiceforge.lexicon.common.LexiconLocation`, or a dict of one)."""
    get = (lambda k, d=None: loc.get(k, d)) if isinstance(loc, dict) else (lambda k, d=None: getattr(loc, k, d))
    test = bool(get('override'))
    # in the test folder the location report names the test file as the "real" one: describe the engine's own
    # place in words then, so the box does not say the engine reads the test file
    real = get('real_path') or get('path') or '?'
    staged = get('staged_path') or ''
    out: List[str] = []
    if test:
        out.append('Test folder in use (VOICEFORGE_LEXICON_DIR): the words are kept in %s, not where the engine '
                   'looks.' % (get('path') or '?'))
    if engine == 'microsoft':
        out.append('The Microsoft engine keeps your words per Windows user in %s.'
                   % ('its Lex folder (the test folder is not that place)' if test else real))
        if staged:
            out.append('That folder needs administrator rights. VoiceForge keeps your edits in %s; the engine (and '
                       'MS Agent) uses them only after you run the install script as administrator, after every '
                       'batch of edits.' % staged)
        out.append('Programs read the words once when they start: close every program that speaks with Sam, Mary '
                   'or Mike (MS Agent) to hear changes. Uninstalling a Microsoft voice deletes this folder: export '
                   'your words first.')
    elif engine == 'truvoice':
        out.append('TruVoice reads one dictionary file (english.dic) for the whole computer, from %s or the file '
                   'named in the registry.' % ('its own folder' if test else real))
        if (staged or get('path')) and not test:
            out.append('VoiceForge keeps your words in %s. Run the install script once (no administrator rights '
                       'needed) so TruVoice reads that file for your Windows user.' % (staged or get('path')))
        out.append('Words: letters only, under 40 characters, at most 5000. Close MS Agent programs to hear '
                   'changes.')
    else:
        out.append('TTS3000 forgets added words when the voice closes, so VoiceForge keeps your list in %s and '
                   'applies it to its own renders (previews, WAV export). MS Agent does not see these words.'
                   % (get('path') or real))
    for n in get('notes') or []:
        n = ' '.join(str(n).split())
        if not n or n in out or n.startswith(_REPEATED_NOTES) or 'install_script' in n:
            continue
        out.append(n)
    return out


def palette_items(engine: str) -> List[str]:
    """Symbol picker entries ('CODE  IPA  example') for the engine's notation (empty for TTS3000)."""
    from ... import lexicon
    if engine == 'microsoft':
        ms = lexicon.ms
        out = []
        for ph in ms.VOWELS:
            out.append('%s1  %s  (stressed vowel; %s0 unstressed)' % (ph, ms.phones_to_ipa(ph + '1').lstrip('ˈ'), ph))
        for ph in ms.CONSONANTS:
            out.append('%s  %s' % (ph, ms.phones_to_ipa(ph)))
        return out
    if engine == 'truvoice':
        return ['%s  %s  (%s)' % (code, ipa or '?', ex) for code, (ipa, ex) in lexicon.truvoice.SYMBOLS.items()]
    return []


def csv_preview(engine: str, path: str) -> Dict[str, Any]:
    """Check a CSV before importing it: {'rows', 'usable', 'skipped': [(word, why)]} (nothing is written)."""
    from ... import lexicon
    from ...lexicon.common import csv_rows
    with open(path, 'r', encoding='utf-8-sig') as f:
        rows = csv_rows(f.read())
    mine = getattr(lexicon, '_MOD', {}).get(engine)
    mine_notation = getattr(mine, 'NOTATION', None)
    check_word = getattr(lexicon, '_check_word', None)
    usable, skipped = 0, []
    for r in rows:
        word = r.get('word', '')
        try:
            if not str(word).strip():
                raise VoiceForgeError('no word')
            if callable(check_word):
                check_word(engine, word)
            if r.get('pron') and (not r.get('notation') or r.get('notation') == mine_notation):
                lexicon.to_native(engine, r['pron'])
            elif r.get('ipa'):
                lexicon.to_native(engine, r['ipa'], ipa=True)
            else:
                raise VoiceForgeError('no pronunciation this engine can read')
            usable += 1
        except (VoiceForgeError, ValueError, KeyError) as e:
            skipped.append((word, str(e)))
    return {'rows': len(rows), 'usable': usable, 'skipped': skipped}


def backup_label(path: str) -> str:
    """'2026-12-01 14:03:07  (12 words)' for a backup file (best effort)."""
    try:
        when = datetime.datetime.fromtimestamp(os.path.getmtime(path)).strftime('%Y-%m-%d %H:%M:%S')
    except OSError:
        when = '?'
    return when


class _EngineTab(ttk.Frame):
    """Everything about one engine's dictionary."""

    def __init__(self, page: 'DictionaryPage', parent: tk.Misc, engine: str, title: str):
        super().__init__(parent, padding=(10, 8))
        from ... import lexicon
        self.page, self.app, self.engine, self.title = page, page.app, engine, title
        H = lexicon.PARAM_HELP
        self.info: Dict[str, Any] = {}
        self.loc: Any = None
        self.words: List[Any] = []
        self.loaded = False
        self._silent: Optional[tuple] = None            # (word, pron, ipa) of the last Test that said nothing
        self.columnconfigure(0, weight=3)
        self.columnconfigure(1, weight=2)
        self.rowconfigure(1, weight=1)
        # ---- where the words live
        where = ttk.LabelFrame(self, text='Where your words live', padding=(10, 6))
        where.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 8))
        where.columnconfigure(0, weight=1)
        self.badges = ttk.Frame(where)
        self.badges.grid(row=0, column=0, sticky='w')
        self.scope_badge = ttk.Label(self.badges, text='…', style='Small.TLabel')
        self.scope_badge.pack(side='left')
        tip(self.scope_badge, 'Who sees these words: per Windows user, per computer, or only VoiceForge renders.')
        self.admin_badge = ExtremeBadge(self.badges, 'ADMIN STEP', 'Changing what the engine reads needs a script run '
                                        'as administrator (VoiceForge writes it, you run it).')
        self.admin_badge.pack(side='left', padx=(8, 0))
        self.admin_badge.hide()
        self.agent_label = ttk.Label(self.badges, text='', style='Small.TLabel')
        self.agent_label.pack(side='left', padx=(10, 0))
        tip(self.agent_label, 'Whether MS Agent characters speak these words too.')
        self.where_text = wrap_label(ttk.Label(where, text='Reading where this engine keeps its words…',
                                               justify='left'))
        self.where_text.grid(row=1, column=0, sticky='ew', pady=(4, 0))
        self.pending_row = FlowRow(where)
        self.pending_row.grid(row=2, column=0, sticky='ew', pady=(6, 0))
        self.pending_label = self.pending_row.add(ttk.Label(self.pending_row, text='', style='Warn.TLabel'))
        self.install_btn = self.pending_row.add(button(
            self.pending_row, 'Make the engine use these words…', self.write_install_script,
            'Write the script that makes the engine read your edited words (Microsoft: run it as administrator after '
            'each batch of edits; TruVoice: once, no administrator rights). VoiceForge never runs it.'))
        self.undo_btn = self.pending_row.add(button(
            self.pending_row, 'Undo script…', lambda: self.write_install_script(undo=True),
            'Write the script that undoes the install step (Microsoft: puts the previous file back; TruVoice: the '
            'engine reads its default dictionary again). VoiceForge never runs it.'))
        # ---- word list
        left = ttk.Frame(self)
        left.grid(row=1, column=0, sticky='nsew', padx=(0, 14))
        left.columnconfigure(1, weight=1)
        left.rowconfigure(1, weight=1)
        ttk.Label(left, text='Search').grid(row=0, column=0, sticky='w', padx=(0, 6))
        self.search = tk.StringVar()
        se = entry(left, self.search, 'Show only the words (or pronunciations) that contain this text.', width=16)
        se.grid(row=0, column=1, sticky='ew')
        self.search.trace_add('write', lambda *a: self.fill_list())
        self.count = ttk.Label(left, text='', style='Small.TLabel')
        self.count.grid(row=0, column=2, sticky='e', padx=(8, 0))
        cols = ('pron', 'ipa', 'pos') if engine == 'tts3000' else ('pron', 'ipa')
        self.tree = ttk.Treeview(left, columns=cols, show='tree headings', selectmode='browse', height=9)
        self.tree.heading('#0', text='Word')
        self.tree.heading('pron', text='Pronunciation')
        self.tree.heading('ipa', text='IPA')
        wide = engine != 'tts3000'
        self.tree.column('#0', width=100 if wide else 90, minwidth=60, stretch=False)
        self.tree.column('pron', width=130 if wide else 115, minwidth=70, stretch=True)
        self.tree.column('ipa', width=90 if wide else 80, minwidth=50, stretch=True)
        if engine == 'tts3000':
            self.tree.heading('pos', text='Part of speech')
            self.tree.column('pos', width=60, minwidth=40, stretch=False)
        sb = ttk.Scrollbar(left, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.grid(row=1, column=0, columnspan=3, sticky='nsew', pady=(6, 4))
        sb.grid(row=1, column=3, sticky='ns', pady=(6, 4))
        tip(self.tree, 'Your words for %s, in the engine\'s notation and as IPA. Select one to edit or test it.'
            % title)
        self.tree.bind('<<TreeviewSelect>>', lambda e: self._selected())
        self.empty = wrap_label(ttk.Label(left, text='', style='Sub.TLabel', justify='left'))
        self.empty.grid(row=2, column=0, columnspan=3, sticky='ew')
        bar = FlowRow(left, gap=4)
        bar.grid(row=3, column=0, columnspan=4, sticky='ew', pady=(4, 0))
        self.remove_btn = bar.add(button(bar, 'Remove', self.remove, 'Remove the selected word from the dictionary '
                                         '(backed up first).'))
        bar.add(button(bar, 'Export CSV…', self.export_csv, 'Save every word to a CSV file (word, pronunciation, '
                       'IPA). Do this before uninstalling a Microsoft voice: that deletes its dictionary.'), gap=12)
        bar.add(button(bar, 'Import CSV…', self.import_csv, TIPS['import']))
        self.replace = tk.BooleanVar(value=False)
        bar.add(check(bar, 'replace all words', self.replace, 'Import: drop the current words first (asks before, '
                      'and refuses a file with no usable row).'))
        bar.add(button(bar, 'Check', self.check, 'Look for entries that would make the engine ignore the dictionary '
                       '(one bad line can drop the whole Microsoft file).'), gap=12)
        bar.add(button(bar, 'Repair', self.repair, 'Fix or drop the entries the engine would reject (backed up first).'))
        # ---- editor
        right = ttk.Frame(self)
        right.grid(row=1, column=1, sticky='nsew')
        right.columnconfigure(1, weight=1)
        r = 0
        ttk.Label(right, text='Word', style='Section.TLabel').grid(row=r, column=0, columnspan=3, sticky='w')
        r += 1
        ttk.Label(right, text='Word').grid(row=r, column=0, sticky='w', pady=2)
        self.word = tk.StringVar()
        entry(right, self.word, H.get('word', 'The word as written.'), width=18).grid(row=r, column=1, columnspan=2,
                                                                                    sticky='ew', pady=2)
        r += 1
        ttk.Label(right, text='Say it as').grid(row=r, column=0, sticky='w', pady=2)
        self.pron = tk.StringVar()
        self.pron_entry = entry(right, self.pron, TIPS['pron'], width=18)
        self.pron_entry.grid(row=r, column=1, columnspan=2, sticky='ew', pady=2)
        r += 1
        opts = FlowRow(right, gap=10)
        opts.grid(row=r, column=1, columnspan=2, sticky='ew')
        self.ipa = tk.BooleanVar(value=False)
        opts.add(check(opts, 'this is IPA', self.ipa, TIPS['ipa']
                       + ('' if engine != 'tts3000' else ' TTS3000 has no IPA conversion: use its own codes.')))
        self.pos = tk.StringVar(value='')
        if engine == 'tts3000':
            names = [''] + list(getattr(lexicon.tts3000, 'POS_NAMES', ()) or ())
            pf = opts.add(ttk.Frame(opts))
            ttk.Label(pf, text='Part of speech').pack(side='left', padx=(0, 4))
            combo(pf, self.pos, names, H.get('pos', 'Part of speech.'), width=10).pack(side='left')
        r += 1
        items = palette_items(engine)
        self.symbol = tk.StringVar()
        if items:
            ttk.Label(right, text='Symbols').grid(row=r, column=0, sticky='w', pady=2)
            sym = combo(right, self.symbol, items, 'Pick a symbol of the engine\'s notation to add it to "Say it as" '
                        '(code, IPA sound, example word).', width=18)
            sym.grid(row=r, column=1, columnspan=2, sticky='ew', pady=2)
            sym.bind('<<ComboboxSelected>>', lambda e: self._insert_symbol())
            r += 1
        self.notation = wrap_label(ttk.Label(right, text=lexicon.notation_help(engine), style='Small.TLabel',
                                             justify='left'))
        self.notation.grid(row=r, column=0, columnspan=3, sticky='ew', pady=(2, 6))
        r += 1
        acts = FlowRow(right, gap=4)
        acts.grid(row=r, column=0, columnspan=3, sticky='ew')
        self.lookup_btn = acts.add(button(acts, 'Look up', self.lookup, 'Ask the engine how it says the word now '
                                          '(your saved words included) and put that in "Say it as" as a start. '
                                          'Starts the original engine (1-2 s).'))
        self.test_btn = acts.add(button(acts, '▶ Test', self.test, 'Hear the word (or the test sentence) said with '
                                        '"Say it as", by the original engine. Nothing is saved.',
                                        style='Accent.TButton'))
        self.add_btn = acts.add(button(acts, 'Add / update', self.add, 'Save the word with this pronunciation in the '
                                       'dictionary (replaces it when it is there already; backed up first).'),
                                gap=12)
        acts.add(button(acts, 'Clear', self.clear, 'Empty the editor (nothing is removed from the dictionary).'))
        r += 1
        tf = ttk.Frame(right)
        tf.grid(row=r, column=0, columnspan=3, sticky='ew', pady=(8, 0))
        tf.columnconfigure(1, weight=1)
        ttk.Label(tf, text='Test sentence').grid(row=0, column=0, sticky='w')
        self.text = tk.StringVar()
        entry(tf, self.text, H.get('text', 'Sentence to speak.') + ' It should contain the word.', width=16).grid(
            row=0, column=1, sticky='ew', padx=(6, 0))
        ttk.Label(tf, text='Voice').grid(row=1, column=0, sticky='w', pady=(4, 0))
        self.voice = tk.StringVar(value=VOICES[engine][0])
        combo(tf, self.voice, VOICES[engine], H.get('voice', 'Voice to test with.'), width=16).grid(
            row=1, column=1, sticky='ew', padx=(6, 0), pady=(4, 0))
        r += 1
        self.player = ClipPlayer(right, self.app, 'Heard', 'the tested word')
        self.player.grid(row=r, column=0, columnspan=3, sticky='ew', pady=(6, 0))
        r += 1
        self.result = wrap_label(ttk.Label(right, text='', style='Small.TLabel', justify='left'))
        self.result.grid(row=r, column=0, columnspan=3, sticky='ew')
        r += 1
        # ---- backups
        ttk.Label(right, text='Backups', style='Section.TLabel').grid(row=r, column=0, columnspan=3, sticky='w',
                                                                      pady=(10, 2))
        r += 1
        self.backups = ttk.Treeview(right, columns=('file',), show='tree headings', selectmode='browse', height=3)
        self.backups.heading('#0', text='Saved')
        self.backups.heading('file', text='File')
        self.backups.column('#0', width=150, minwidth=120, stretch=False)
        self.backups.column('file', width=100, minwidth=60, stretch=True)
        self.backups.grid(row=r, column=0, columnspan=3, sticky='ew')
        tip(self.backups, 'Copies VoiceForge made of this dictionary before each change, newest first (the newest '
                          '30 are kept). Select one and press Restore to go back to it.')
        r += 1
        bb = FlowRow(right, gap=4)
        bb.grid(row=r, column=0, columnspan=3, sticky='ew', pady=(4, 0))
        bb.add(button(bb, 'Restore', self.restore, 'Put the selected backup back (the current dictionary is backed up '
                      'first). A backup the engine would reject is refused.'))
        bb.add(button(bb, 'Open folder', self.open_backups, 'Open the folder that holds the backups.'))

    # ------------------------------------------------------------------ data
    def set_info(self, info: Dict[str, Any], loc: Any) -> None:
        """Show what :func:`voiceforge.lexicon.engines` / ``location`` said about this engine."""
        self.info, self.loc = dict(info or {}), loc
        scope = getattr(loc, 'scope', '') or (info.get('location') or {}).get('scope', '')
        self.scope_badge.configure(text={'per-user': 'Per Windows user', 'per-machine': 'Whole computer',
                                         'session': 'Only VoiceForge renders', 'file': 'A file you chose'}.get(
            scope, scope or '?'))
        if getattr(loc, 'needs_admin', False) and not getattr(loc, 'override', False):
            self.admin_badge.show()
        else:
            self.admin_badge.hide()
        agent = bool(info.get('agent')) and not self._test_folder()
        self.agent_label.configure(text='MS Agent uses these words' if agent else
                                   ('MS Agent does not see these words (test folder)' if self._test_folder() else
                                    'MS Agent does not see these words'),
                                   style='Ok.TLabel' if agent else 'Warn.TLabel')
        lines = storage_summary(self.engine, loc) if loc is not None else [str((info.get('location') or {})
                                                                                .get('error', '?'))]
        if not info.get('available'):
            lines.append('The engine is not available on this computer: Look up and Test need it; the word list '
                         'can still be edited.')
        self.where_text.configure(text='\n'.join(lines))
        for b in (self.lookup_btn, self.test_btn):
            b.state(['!disabled'] if info.get('available') else ['disabled'])
        self.loaded = True
        self.refresh()

    def _test_folder(self) -> bool:
        """True when the words are kept in a test folder (VOICEFORGE_LEXICON_DIR), not where the engine looks."""
        return bool(getattr(self.loc, 'override', False))

    def refresh(self) -> None:
        """Read the words, the health and the backups again (file I/O only)."""
        from ... import lexicon
        try:
            self.words = lexicon.list_words(self.engine)
        except (VoiceForgeError, OSError, ValueError) as e:
            self.words = []
            self.app.show_exception(e, 'reading the %s dictionary' % self.title)
        self.fill_list()
        self._fill_backups()
        self._update_pending()

    def _update_pending(self) -> None:
        from ... import lexicon
        if self.engine == 'tts3000':
            self.pending_label.configure(text='')
            for b in (self.install_btn, self.undo_btn):
                b.state(['disabled'])
            return
        try:
            pend = lexicon.pending(self.engine)
        except (VoiceForgeError, OSError) as e:
            pend = False
            self.pending_label.configure(text='Cannot tell whether the engine uses the words: %s' % e)
            return
        staged = bool(getattr(self.loc, 'staged_path', ''))
        if self._test_folder():
            self.pending_label.configure(text='Test folder: edits stay there; the engine does not read it.',
                                         style='Small.TLabel')
            for b in (self.install_btn, self.undo_btn):
                b.state(['disabled'])
            return
        if pend:
            self.pending_label.configure(text='⚠ The engine does not use your latest edits yet.', style='Warn.TLabel')
        elif staged:
            self.pending_label.configure(text='✓ The engine uses these words.', style='Ok.TLabel')
        else:
            self.pending_label.configure(text='✓ Edits go straight to the file the engine reads.', style='Ok.TLabel')
        self.install_btn.state(['!disabled'] if (pend or staged or self.engine == 'truvoice') else ['disabled'])
        self.undo_btn.state(['!disabled'])

    def fill_list(self) -> None:
        q = self.search.get().strip().lower()
        self.tree.delete(*self.tree.get_children())
        shown = 0
        for i, w in enumerate(self.words):
            if q and q not in w.word.lower() and q not in (w.pron or '').lower() and q not in (w.ipa or '').lower():
                continue
            vals = (w.pron, w.ipa, w.pos) if self.engine == 'tts3000' else (w.pron, w.ipa)
            self.tree.insert('', 'end', iid='w%d' % i, text=w.word, values=vals)
            shown += 1
        n = len(self.words)
        self.count.configure(text='%d of %d' % (shown, n) if q else '%d word%s' % (n, '' if n == 1 else 's'))
        if not n:
            self.empty.configure(text='No words yet: type a word and how to say it on the right, then Add / update.')
        elif not shown:
            self.empty.configure(text='No word matches "%s".' % self.search.get().strip())
        else:
            self.empty.configure(text='')

    def _fill_backups(self) -> None:
        from ... import lexicon
        self.backups.delete(*self.backups.get_children())
        try:
            files = lexicon.backups(self.engine)
        except (VoiceForgeError, OSError):
            files = []
        for i, p in enumerate(files):
            self.backups.insert('', 'end', iid='b%d' % i, text=backup_label(p), values=(os.path.basename(p),))
        self._backup_files = files
        if not files:
            self.backups.insert('', 'end', iid='none', text='(none yet)', values=('made before each change',))

    def selected_entry(self) -> Optional[Any]:
        sel = self.tree.selection()
        if not sel or not sel[0].startswith('w'):
            return None
        try:
            return self.words[int(sel[0][1:])]
        except (ValueError, IndexError):
            return None

    def _selected(self) -> None:
        w = self.selected_entry()
        if w is None:
            return
        self.word.set(w.word)
        self.pron.set(w.pron)
        self.ipa.set(False)
        if self.engine == 'tts3000':
            self.pos.set(w.pos or '')

    def _insert_symbol(self) -> None:
        code = self.symbol.get().split('  ', 1)[0].strip()
        if not code:
            return
        cur = self.pron.get()
        sep = ' ' if self.engine == 'microsoft' and cur and not cur.endswith(' ') else ''
        self.pron.set(cur + sep + code)
        self.ipa.set(False)
        self.pron_entry.icursor('end')
        self.pron_entry.focus_set()

    def clear(self) -> None:
        for v in (self.word, self.pron, self.pos, self.text):
            v.set('')
        self.ipa.set(False)
        self.tree.selection_remove(*self.tree.selection())
        self.result.configure(text='')

    # ------------------------------------------------------------------ edits
    def _word_or_complain(self) -> Optional[str]:
        w = ' '.join(self.word.get().split())
        if not w:
            self.app.show_error('Type the word first (as it is written in text).')
            return None
        return w

    def add(self) -> None:
        from ... import lexicon
        w = self._word_or_complain()
        if w is None:
            return
        pron = self.pron.get().strip()
        if not pron:
            self.app.show_error('Type how to say "%s" (or press Look up to start from how the engine says it now).'
                                % w)
            return
        try:
            lexicon.to_native(self.engine, pron, bool(self.ipa.get()))
        except (VoiceForgeError, ValueError) as ex:
            self.app.show_error('"%s" was not added: %s' % (w, pron_error_text(ex)))
            return
        try:
            warn = list(lexicon.word_warnings(self.engine, w))
        except (VoiceForgeError, ValueError, AttributeError):
            warn = []
        if warn:
            shown = w if len(w) <= 40 else w[:20] + '…'
            if not self.app.ask_yes_no('The engine will not use this word', '%s.\n\nThe word is saved, but the '
                                       'engine does not use it when it speaks. Save "%s" anyway?'
                                       % ('.\n'.join(x[:1].upper() + x[1:] for x in warn), shown)):
                return
        if self._silent == (w.lower(), pron, bool(self.ipa.get())):
            if not self.app.ask_yes_no('The engine said nothing', 'The last Test of "%s" with this pronunciation was '
                                       'silent: the engine skips the whole sentence when it meets a code it does not '
                                       'know. Save it anyway?' % w):
                return
        try:
            e = lexicon.add_word(self.engine, w, pron, ipa=bool(self.ipa.get()), pos=self.pos.get() or None)
        except (VoiceForgeError, ValueError) as ex:
            self.app.show_error('"%s" was not added: %s' % (w, pron_error_text(ex)))
            return
        self.refresh()
        self._select_word(e.word)
        self.app.set_status('saved %s = %s in the %s dictionary%s' % (e.word, e.pron, self.title, self._pending_note()))

    def _pending_note(self) -> str:
        from ... import lexicon
        try:
            if self.engine != 'tts3000' and lexicon.pending(self.engine):
                return '; the engine uses it after the install script (Make the engine use these words)'
        except (VoiceForgeError, OSError):
            pass
        return ''

    def _select_word(self, word: str) -> None:
        for iid in self.tree.get_children():
            if self.tree.item(iid, 'text').lower() == str(word).lower():
                self.tree.selection_set(iid)
                self.tree.see(iid)
                return

    def remove(self) -> None:
        from ... import lexicon
        w = self.selected_entry()
        word = w.word if w is not None else ' '.join(self.word.get().split())
        if not word:
            self.app.set_status('Select a word in the list first.')
            return
        if not self.app.ask_yes_no('Remove word', 'Remove "%s" from the %s dictionary? (A backup is made first.)'
                                   % (word, self.title)):
            return
        try:
            ok = lexicon.remove_word(self.engine, word)
        except (VoiceForgeError, OSError) as ex:
            self.app.show_exception(ex, 'removing %s' % word)
            return
        self.refresh()
        self.app.set_status(('removed %s%s' % (word, self._pending_note())) if ok else
                            '%s is not in the dictionary' % word)

    def export_csv(self) -> None:
        from ... import lexicon
        path = self.app.ask_save_file(title='Export the %s words' % self.title, defaultextension='.csv',
                                      filetypes=[('CSV', '*.csv')], initialfile='%s-words.csv' % self.engine)
        if not path:
            return
        try:
            n = lexicon.export_csv(self.engine, path)
        except (VoiceForgeError, OSError) as ex:
            self.app.show_exception(ex, 'exporting the words')
            return
        self.app.set_status('exported %d word(s) to %s' % (n, path))

    def import_csv(self) -> None:
        from ... import lexicon
        path = self.app.ask_open_file(title='Import words into %s' % self.title,
                                      filetypes=[('CSV', '*.csv'), ('All files', '*.*')])
        if not path:
            return
        replace = bool(self.replace.get())
        name = os.path.basename(path)
        try:
            # what the library would do, without changing anything: the question below shows exactly that
            dry = lexicon.import_csv(self.engine, path, replace=replace, dry_run=True)
        except (VoiceForgeError, OSError, ValueError, UnicodeDecodeError) as ex:
            self.app.show_exception(ex, 'reading %s' % name)
            return
        skipped = dry.get('skipped') or []
        usable = int(dry.get('added', 0)) + int(dry.get('replaced', 0))
        if dry.get('refused') or not usable:
            why = ['%s: %s' % (w or '(empty)', pron_error_text(r)) for w, r in skipped[:8]]
            self.app.show_error('%s has no row this dictionary can use (%d row(s) skipped), so nothing was imported%s.'
                                % (name, len(skipped), ' and the current words were kept' if replace else ''),
                                problems=why)
            return
        if replace:
            removed = list(dry.get('removed') or [])
            parts = ['Replace the %d word(s) of the %s dictionary with the %d usable row(s) of %s?'
                     % (len(self.words), self.title, usable, name)]
            if removed:
                parts.append('%d word(s) that are not in the file will be removed: %s%s.'
                             % (len(removed), ', '.join(removed[:8]), ' …' if len(removed) > 8 else ''))
            if skipped:
                parts.append('%d row(s) cannot be used and will be left out: %s%s.'
                             % (len(skipped), ', '.join(str(w or '(empty)') for w, _ in skipped[:8]),
                                ' …' if len(skipped) > 8 else ''))
            parts.append('The current dictionary is backed up first.')
            if not self.app.ask_yes_no('Replace all words', '\n\n'.join(parts)):
                return
        try:
            # the user has just said yes to exactly this report: confirm=True lets the library go ahead
            rep = lexicon.import_csv(self.engine, path, replace=replace, confirm=replace)
        except lexicon.ConfirmationRequired as ex:          # the file changed between the question and now
            self.app.show_error('%s changed while you were deciding, so nothing was imported. Import it again to '
                                'see what it holds now.' % name, details=str(ex))
            return
        except (VoiceForgeError, OSError, ValueError) as ex:
            self.app.show_exception(ex, 'importing %s' % name)
            return
        self.refresh()
        skipped = rep.get('skipped') or []
        msg = 'imported %s: %d added, %d replaced, %d skipped; %d words now' % (
            os.path.basename(path), rep.get('added', 0), rep.get('replaced', 0), len(skipped), rep.get('total', 0))
        self.app.set_status(msg + self._pending_note())
        if skipped and not replace:                         # a replace showed them in its question already
            self.app.show_error('Some rows of %s were skipped.' % os.path.basename(path),
                                problems=['%s: %s' % (w or '(empty)', pron_error_text(r)) for w, r in skipped],
                                title='Import')

    def check(self) -> None:
        from ... import lexicon
        try:
            probs = lexicon.problems(self.engine)
        except (VoiceForgeError, OSError) as ex:
            self.app.show_exception(ex, 'checking the dictionary')
            return
        if probs:
            self.app.show_error('The %s dictionary has %d problem(s) the engine would not accept. Repair fixes or drops '
                                'those entries.' % (self.title, len(probs)), problems=probs, title='Check')
        else:
            self.app.info('Check', 'The %s dictionary is healthy: the engine reads every entry.' % self.title)

    def repair(self) -> None:
        from ... import lexicon
        if not self.app.ask_yes_no('Repair', 'Fix or drop the entries of the %s dictionary that the engine would '
                                   'reject? A backup is made first.' % self.title):
            return
        try:
            notes = lexicon.repair(self.engine)
        except (VoiceForgeError, OSError) as ex:
            self.app.show_exception(ex, 'repairing the dictionary')
            return
        self.refresh()
        self.app.info('Repair', '\n'.join(notes) if notes else 'Nothing needed repairing.')

    def restore(self) -> None:
        from ... import lexicon
        sel = self.backups.selection()
        files = getattr(self, '_backup_files', [])
        if not sel or not sel[0].startswith('b'):
            self.app.set_status('Select a backup first.')
            return
        path = files[int(sel[0][1:])]
        mod = getattr(lexicon, '_MOD', {}).get(self.engine)
        try:
            with open(path, 'rb') as f:
                data = f.read()
            entries, probs = mod.parse(data) if mod is not None else ([], [])
        except (VoiceForgeError, OSError, ValueError) as ex:
            self.app.show_exception(ex, 'reading the backup')
            return
        repair = False
        if probs:
            readable = self._readable_count(entries)
            if not readable:
                self.app.show_error('This backup has entries the engine would reject and none it can read, so it was '
                                    'not restored.', problems=list(probs), title='Restore')
                return
            listed = '\n'.join('• ' + pron_error_text(x) for x in list(probs)[:5]) + \
                ('\n• …' if len(probs) > 5 else '')
            if not self.app.ask_yes_no('Restore readable entries', 'This backup (saved %s) has %d entr(ies) the engine '
                                       'would reject:\n%s\n\nRestoring it as it is could make the engine ignore the '
                                       'whole dictionary. Restore only the %d entr(ies) the engine can read? The '
                                       'current dictionary is backed up first.'
                                       % (backup_label(path), len(probs), listed, readable)):
                self.app.set_status('The backup was not restored.')
                return
            repair = True
        elif not self.app.ask_yes_no('Restore backup', 'Put back the dictionary saved %s (%d word(s))? The current '
                                     'one is backed up first.' % (backup_label(path), len(entries))):
            return
        try:
            lexicon.restore(self.engine, path, repair=repair)
        except (VoiceForgeError, OSError) as ex:
            self.app.show_exception(ex, 'restoring the backup')
            return
        self.refresh()
        self.app.set_status('restored %sthe backup of %s%s' % ('the readable entries of ' if repair else '',
                                                               backup_label(path), self._pending_note()))

    def _readable_count(self, entries: List[Any]) -> int:
        """How many entries of a backup the engine can read (what ``restore(repair=True)`` keeps)."""
        from ... import lexicon
        split = getattr(lexicon, '_readable', None)
        if callable(split):
            try:
                from ...lexicon import tts3000
                return len(split(self.engine, list(entries), tts3000.DEFAULT_LANGUAGE)[0])
            except Exception:                           # noqa: BLE001 - count every entry then
                pass
        return len(entries)

    def open_backups(self) -> None:
        files = getattr(self, '_backup_files', [])
        folder = os.path.dirname(files[0]) if files else None
        if not folder or not os.path.isdir(folder):
            self.app.set_status('No backups yet: VoiceForge makes one before each change.')
            return
        if hasattr(os, 'startfile'):
            os.startfile(folder)                                     # type: ignore[attr-defined]

    def write_install_script(self, undo: bool = False) -> None:
        from ... import lexicon
        try:
            path = lexicon.install_script(self.engine, undo=undo)
        except (VoiceForgeError, OSError) as ex:
            self.app.show_exception(ex, 'writing the script')
            return
        admin = self.engine == 'microsoft'
        copy_text(self, path)
        self.app.info('Script written', '%s\n\n%s\n\nVoiceForge never runs it. %s Then close and restart the programs '
                      'that speak with this engine (MS Agent). The path is on the clipboard.'
                      % ('Undo script' if undo else 'Install script', path,
                         'Right-click it and choose Run as administrator.' if admin else
                         'Double-click it (no administrator rights needed).'))
        self.app.set_status('wrote %s' % path)

    # ------------------------------------------------------------------ engine (worker)
    def lookup(self) -> None:
        from ... import lexicon
        w = self._word_or_complain()
        if w is None:
            return
        voice = self.voice.get() or None
        engine = self.engine                              # a job never captures Tk objects (worker.py)

        def done(e) -> None:
            self.pron.set(e.pron)
            self.ipa.set(False)
            self.result.configure(text='The engine says "%s" as %s (IPA %s).' % (w, e.pron, e.ipa or '?'),
                                  style='Small.TLabel')
        self.app.run_job('looking up %s' % w, lambda job: lexicon.lookup(engine, w, voice=voice), done,
                         busy=[self.lookup_btn, self.test_btn], on_error=self._engine_failed)

    def test(self) -> None:
        from ... import lexicon
        w = self._word_or_complain()
        if w is None:
            return
        pron = self.pron.get().strip() or None
        ipa = bool(self.ipa.get())
        text = ' '.join(self.text.get().split()) or None
        voice = self.voice.get() or None
        if pron is not None:
            try:
                lexicon.to_native(self.engine, pron, ipa)
            except (VoiceForgeError, ValueError) as ex:
                self.app.show_error('"%s" cannot be tested with this pronunciation: %s' % (w, pron_error_text(ex)))
                return

        engine = self.engine

        def work(job):
            return lexicon.test(engine, w, pron, ipa=ipa, voice=voice, text=text)

        def done(r) -> None:
            pcm = np.asarray(r.pcm, np.int16)
            self.player.set_clip(pcm, r.rate, '%.2f s' % r.seconds, name=w)
            lines = []
            if r.pron:
                lines.append('Said with %s%s.' % (r.pron, ' (IPA %s)' % r.ipa if r.ipa else ''))
            if r.spoken:
                lines.append('The engine spoke: %s' % r.spoken)
            lines += list(r.warnings or [])
            silent = len(pcm) == 0 or float(np.max(np.abs(pcm.astype(np.int32)))) < 50
            self._silent = (w.lower(), pron or '', ipa) if silent else None
            if silent:
                lines.append('⚠ The engine said nothing: this pronunciation silences the sentence (the engine does '
                             'not check its codes). Change it before adding the word.')
            self.result.configure(text='\n'.join(lines), style='Warn.TLabel' if (silent or r.warnings) else
                                  'Small.TLabel')
            if not silent:
                self.app.play(pcm, r.rate)
        self.app.run_job('testing %s' % w, work, done, busy=[self.lookup_btn, self.test_btn],
                         on_error=self._engine_failed)

    def _engine_failed(self, job) -> None:
        self.result.configure(text='The engine could not do it: %s' % job.error, style='Err.TLabel')
        self.app.show_job_error(job)


class DictionaryPage(Page):
    key = 'dictionary'
    title = 'Dictionary'
    subtitle = ('Teach the engines how to say names and new words. Each engine keeps its words in its own place; '
                'the box at the top of each tab says where, and what it takes for MS Agent to use them.')
    help_topic = 'dictionary'
    nav_tip = 'Teach the engines how to say names and new words (Microsoft, TruVoice, TTS3000).'

    def build(self, body: ttk.Frame) -> None:
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        self.nb = ttk.Notebook(body)
        self.nb.grid(row=0, column=0, sticky='nsew')
        tip(self.nb, 'One tab per engine: each keeps its own dictionary, in its own notation.')
        self.tabs: Dict[str, _EngineTab] = {}
        for eid, title in ENGINE_TABS:
            t = _EngineTab(self, self.nb, eid, title)
            self.nb.add(t, text=title)
            self.tabs[eid] = t
        self._loading = False

    @property
    def current(self) -> _EngineTab:
        return self.tabs[ENGINE_TABS[self.nb.index('current')][0]]

    def select_engine(self, engine: str) -> _EngineTab:
        from ...lexicon.common import engine_id
        eid = engine_id(engine)
        self.nb.select(self.tabs[eid])
        return self.tabs[eid]

    def on_show(self) -> None:
        if not self._loading and not all(t.loaded for t in self.tabs.values()):
            self.reload()

    def reload(self) -> None:
        """Ask the library where each engine keeps its words (the first call runs a short engine-folder probe)."""
        from ... import lexicon
        self._loading = True

        def work(job):
            job.progress(None, 'checking where each engine keeps its words')
            infos = {d['id']: d for d in lexicon.engines()}
            locs = {}
            for eid, _ in ENGINE_TABS:
                try:
                    locs[eid] = lexicon.location(eid)
                except (VoiceForgeError, OSError) as e:
                    locs[eid] = None
                    infos.setdefault(eid, {})['location'] = {'error': str(e)}
            return infos, locs

        def done(res) -> None:
            self._loading = False
            infos, locs = res
            for eid, t in self.tabs.items():
                t.set_info(infos.get(eid, {}), locs.get(eid))

        def failed(job) -> None:
            self._loading = False
            self.app.show_job_error(job)
        self.app.run_job('reading the dictionaries', work, done, on_error=failed, cancellable=False)
