"""Small per-user preferences of the desktop program (theme, recent voices, window size, a few page
options).

Stored as JSON in ``voiceforge.paths.work_dir()/gui_settings.json``; a missing or damaged file just
means defaults. Nothing here is required for the program to work: when the work folder itself
cannot be created (``VOICEFORGE_WORK`` or ``--work-dir`` names a file, a missing drive...), the
settings are defaults that are not saved, and :attr:`Settings.problem` says why, so the program
can tell the user once its window is up.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from typing import List, Optional

from .. import paths

log = logging.getLogger('voiceforge.gui.settings')

__all__ = ['Settings', 'settings_path', 'work_dir_problem', 'MAX_RECENT']

MAX_RECENT = 12


def settings_path() -> str:
    return os.path.join(paths.work_dir(), 'gui_settings.json')


@dataclass
class Settings:
    theme: str = 'auto'                       # auto | light | dark
    geometry: str = ''
    last_page: str = 'home'
    preview_text: str = ''
    recent: List[dict] = field(default_factory=list)    # [{'path', 'name', 'kind'}] newest first
    #: the Wave Synth page plays the line again after each change of the voice
    wavesynth_autoplay: bool = True
    path: Optional[str] = field(default=None, repr=False)
    #: why the settings cannot be read or saved (the work folder is unusable), or ''
    problem: str = field(default='', repr=False, compare=False)

    @classmethod
    def load(cls, path: Optional[str] = None) -> 'Settings':
        try:
            p = path or settings_path()
        except OSError as e:                      # the work folder cannot be created
            return cls(path=None, problem=work_dir_problem(e))
        s = cls(path=p)
        try:
            with open(p, encoding='utf-8') as f:
                d = json.load(f)
        except (OSError, ValueError):
            return s
        if isinstance(d, dict):
            for k in ('theme', 'geometry', 'last_page', 'preview_text'):
                if isinstance(d.get(k), str):
                    setattr(s, k, d[k])
            if isinstance(d.get('wavesynth_autoplay'), bool):
                s.wavesynth_autoplay = d['wavesynth_autoplay']
            if isinstance(d.get('recent'), list):
                s.recent = [r for r in d['recent'] if isinstance(r, dict) and isinstance(r.get('path'), str)][:MAX_RECENT]
        return s

    def save(self) -> None:
        if self.problem and not self.path:
            return
        d = asdict(self)
        d.pop('path', None)
        d.pop('problem', None)
        try:
            p = self.path or settings_path()
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, 'w', encoding='utf-8') as f:
                json.dump(d, f, indent=1)
        except OSError as e:
            log.info('cannot save the settings: %s', e)

    def add_recent(self, path: str, name: str, kind: str) -> None:
        """Put ``path`` first in the recent list (``kind``: 'vce' | 'project' | 'design' | 'character')."""
        ap = os.path.abspath(path)
        key = os.path.normcase(ap)
        self.recent = [r for r in self.recent if os.path.normcase(os.path.abspath(r['path'])) != key]
        self.recent.insert(0, {'path': ap, 'name': name, 'kind': kind})
        del self.recent[MAX_RECENT:]

    def existing_recent(self) -> List[dict]:
        return [r for r in self.recent if os.path.exists(r['path'])]


def work_dir_problem(e: OSError) -> str:
    """A plain explanation of why the work folder cannot be used."""
    where = getattr(e, 'filename', None) or os.environ.get('VOICEFORGE_WORK') or 'the work folder'
    return ('VoiceForge cannot create its work folder %s (%s). Settings, recent voices and scratch files will not '
            'be kept. Choose another folder with "--work-dir FOLDER" or the VOICEFORGE_WORK environment variable.'
            % (where, getattr(e, 'strerror', None) or e))
