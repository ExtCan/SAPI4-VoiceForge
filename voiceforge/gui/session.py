"""The voices open in one run of the desktop program.

Every edit works on a session copy (:class:`VoiceEntry`); nothing is written to disk until the user
saves or builds. Stock voices are loaded once and copied when opened, and a voice that still carries
a stock mode GUID is cloned with fresh GUIDs before its first edit (:meth:`Session.own_guid`), so a
custom voice can never collide with the installed Sam, Mary or Mike.

Listeners (:meth:`Session.subscribe`) are called with an event name on the Tk thread:
``'voices'`` (opened, closed, renamed, modified), ``'current'`` (another voice selected).
"""
from __future__ import annotations

import collections
import copy
import itertools
import logging
import os
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import cli
from ..errors import VoiceForgeError

log = logging.getLogger('voiceforge.gui.session')

__all__ = ['VoiceEntry', 'Session', 'STOCK_LABELS']

STOCK_LABELS = {'sam': 'Sam', 'mary': 'Mary', 'mike': 'Mike'}
_ids = itertools.count(1)


class VoiceEntry:
    """One open Microsoft voice: the :class:`~voiceforge.ms.voice.MSVoice`, where it came from,
    where it was saved and whether it has unsaved changes."""

    def __init__(self, voice, origin: str, modified: bool = False, base: Optional[str] = None):
        self.id = 'v%d' % next(_ids)
        self.voice = voice
        self.origin = origin                        # 'stock:sam' | 'file' | 'project' | 'design' | 'adapt' | 'clone' ...
        self.modified = modified
        self.base = base
        self.vce_path: Optional[str] = voice.source_path if origin == 'file' else None
        self.project_path: Optional[str] = None
        self.history: List[str] = []
        self.lock = threading.RLock()
        self._rows: Optional[List[dict]] = None

    @property
    def name(self) -> str:
        return self.voice.name

    @property
    def is_stock(self) -> bool:
        return self.origin.startswith('stock:') and not self.modified

    def display(self) -> str:
        """Label for lists: 'Kiddo *' (unsaved), 'Sam (stock)'."""
        tail = ' (stock)' if self.is_stock else ''
        return '%s%s%s' % (self.voice.name, tail, ' *' if self.modified else '')

    def rows(self) -> List[dict]:
        """Unit table rows (cached until the voice changes)."""
        if self._rows is None:
            self._rows = cli.unit_rows(self.voice)
        return self._rows

    def replace_voice(self, voice, what: str) -> None:
        """Swap in an edited voice (marks the entry unsaved)."""
        self.voice = voice
        self.modified = True
        self._rows = None
        self.history.append(what)
        log.info('voice %s: %s', self.id, what)

    def speak_source(self):
        """A .vce path for an unmodified file-backed voice (faster engine renders), else the voice."""
        p = self.voice.source_path
        if not self.modified and p and os.path.isfile(p):
            return p
        return self.voice


class Session:
    """Open voices, the current voice and change notifications."""

    def __init__(self):
        self.entries: 'collections.OrderedDict[str, VoiceEntry]' = collections.OrderedDict()
        self.current_id: Optional[str] = None
        self._listeners: List[Callable[[str], None]] = []
        self._stock: Dict[str, Any] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ events
    def subscribe(self, fn: Callable[[str], None]) -> None:
        self._listeners.append(fn)

    def emit(self, event: str = 'voices') -> None:
        for fn in list(self._listeners):
            try:
                fn(event)
            except Exception:                        # one page must not break the others
                log.exception('session listener failed')

    # ------------------------------------------------------------------ access
    @property
    def current(self) -> Optional[VoiceEntry]:
        return self.entries.get(self.current_id) if self.current_id else None

    def get(self, vid: str) -> VoiceEntry:
        e = self.entries.get(vid)
        if e is None:
            raise VoiceForgeError('that voice is no longer open')
        return e

    def set_current(self, vid: Optional[str]) -> None:
        if vid is not None and vid not in self.entries:
            raise VoiceForgeError('that voice is no longer open')
        if vid != self.current_id:
            self.current_id = vid
            self.emit('current')

    def unsaved(self) -> List[VoiceEntry]:
        return [e for e in self.entries.values() if e.modified]

    # ------------------------------------------------------------------ stock voices
    def stock_voice(self, key: str):
        """The pack's stock voice ``key`` (cached, do not edit: copy it)."""
        key = cli.STOCK_ALIASES.get(key.lower(), key.lower())
        with self._lock:
            v = self._stock.get(key)
        if v is None:
            v = cli.load_ms_voice(key)
            with self._lock:
                self._stock[key] = v
        return v

    def stock_entry(self, key: str) -> Optional[VoiceEntry]:
        key = cli.STOCK_ALIASES.get(key.lower(), key.lower())
        for e in self.entries.values():
            if e.origin == 'stock:%s' % key and not e.modified:
                return e
        return None

    # ------------------------------------------------------------------ open / add / close
    def load(self, source: str) -> Tuple[Any, str]:
        """(voice, origin) for a stock name, a .vce or a project folder. Thread-safe, no events."""
        key = cli.STOCK_ALIASES.get(str(source).lower(), str(source).lower())
        if key in cli.STOCK_MS:
            return copy.deepcopy(self.stock_voice(key)), 'stock:%s' % key
        from ..ms import project
        v = cli.load_ms_voice(source)
        origin = 'project' if os.path.isdir(source) and project.is_project(source) else 'file'
        return v, origin

    def open(self, source: str, make_current: bool = True) -> VoiceEntry:
        """Open a stock voice, .vce or project (an unmodified stock voice that is already open is reused)."""
        key = cli.STOCK_ALIASES.get(str(source).lower(), str(source).lower())
        if key in cli.STOCK_MS:
            e = self.stock_entry(key)
            if e is not None:
                if make_current:
                    self.set_current(e.id)
                return e
        voice, origin = self.load(source)
        return self.add_loaded(voice, origin, source, make_current)

    def add_loaded(self, voice, origin: str, source: Optional[str] = None, make_current: bool = True) -> VoiceEntry:
        """Register a voice that :meth:`load` produced (used when loading ran in a worker thread)."""
        for e in self.entries.values():                 # the same file twice: reuse it
            if (origin in ('file', 'project') and source and not e.modified
                    and (e.vce_path or e.project_path)
                    and os.path.normcase(os.path.abspath(e.vce_path or e.project_path or ''))
                    == os.path.normcase(os.path.abspath(source))):
                if make_current:
                    self.set_current(e.id)
                return e
        e = VoiceEntry(voice, origin, modified=False)
        if origin == 'project' and source:
            e.project_path = os.path.abspath(source)
        self._insert(e, make_current)
        return e

    def add(self, voice, origin: str, base: Optional[str] = None, make_current: bool = True,
            modified: bool = True) -> VoiceEntry:
        """Add a voice made in this session (design, adaptation, clone): unsaved until saved."""
        e = VoiceEntry(voice, origin, modified=modified, base=base)
        self._insert(e, make_current)
        return e

    def _insert(self, e: VoiceEntry, make_current: bool) -> None:
        self.entries[e.id] = e
        if make_current or self.current_id is None:
            self.current_id = e.id
            self.emit('voices')
            self.emit('current')
        else:
            self.emit('voices')

    def close(self, vid: str) -> None:
        if self.entries.pop(vid, None) is None:
            return
        if self.current_id == vid:
            self.current_id = next(reversed(self.entries), None) if self.entries else None
            self.emit('voices')
            self.emit('current')
        else:
            self.emit('voices')

    def changed(self, entry: VoiceEntry) -> None:
        """Call after replacing or editing ``entry``'s voice (refreshes every page)."""
        self.emit('voices')
        if entry.id == self.current_id:
            self.emit('current')

    def mark_saved(self, entry: VoiceEntry, vce_path: Optional[str] = None, project_path: Optional[str] = None) -> None:
        if vce_path:
            entry.vce_path = os.path.abspath(vce_path)
        if project_path:
            entry.project_path = os.path.abspath(project_path)
        entry.modified = False
        if entry.origin.startswith('stock:'):
            entry.origin = 'file' if vce_path else 'project'
        self.emit('voices')

    def own_guid(self, entry: VoiceEntry, name: Optional[str] = None) -> List[str]:
        """Before editing a voice that still carries a stock GUID, replace it by a clone with fresh
        GUIDs (named '<Name> Custom'); returns a note when that happened."""
        if cli.stock_guid_reused(entry.voice):
            old = entry.voice.name
            entry.replace_voice(entry.voice.clone(name=name or '%s Custom' % old, new_guid=True),
                                'cloned with fresh GUIDs before editing')
            return ['%s carries the GUID of the installed stock voice, so the edit went to a copy named %s (%s).'
                    % (old, entry.voice.name, entry.voice.guid)]
        return []

    # ------------------------------------------------------------------ choices for comboboxes
    def choices(self, include_stock: bool = True, stock_refs: bool = False) -> List[Tuple[str, str]]:
        """[(label, ref)]: open voices (ref = entry id) then stock voices not open yet (ref = 'stock:sam').

        ``stock_refs=True`` (base-voice choosers): the three stock voices are always listed as
        'stock:...' refs (the pristine pack voices) and open unmodified stock copies are left out."""
        if stock_refs:
            out = [(e.display(), e.id) for e in self.entries.values() if not e.is_stock]
            out += [('%s (stock)' % STOCK_LABELS[k], 'stock:%s' % k) for k in cli.STOCK_MS]
            return out
        out = [(e.display(), e.id) for e in self.entries.values()]
        if include_stock:
            open_stock = {e.origin for e in self.entries.values() if e.is_stock}
            for key in cli.STOCK_MS:
                if 'stock:%s' % key not in open_stock:
                    out.append(('%s (stock)' % STOCK_LABELS[key], 'stock:%s' % key))
        return out

    def resolve(self, ref: str, make_current: bool = False) -> VoiceEntry:
        """The entry for a ref from :meth:`choices` (opening a stock voice when needed)."""
        if ref.startswith('stock:'):
            return self.open(ref.split(':', 1)[1], make_current=make_current)
        e = self.get(ref)
        if make_current:
            self.set_current(e.id)
        return e

    def voice_for(self, ref: str):
        """A voice object (or .vce path) to speak or design from for ``ref`` without opening it."""
        if ref.startswith('stock:'):
            v = self.stock_voice(ref.split(':', 1)[1])
            return v.source_path or v
        return self.get(ref).speak_source()

    def voice_obj(self, ref: str):
        if ref.startswith('stock:'):
            return self.stock_voice(ref.split(':', 1)[1])
        return self.get(ref).voice
