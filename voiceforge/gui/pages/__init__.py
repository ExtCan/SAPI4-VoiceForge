"""The pages of the desktop program, in navigation order.

:data:`PAGES` describes every page without importing it (key, title, navigation tooltip, sidebar
group, the module that holds it). The main window builds its navigation from these specs and
imports a page module only when the page is first shown (:func:`load_page`), so a slow or
unfinished page never delays or breaks the start of the program:

* a page module that fails to import is replaced by a page that shows the error;
* a page module that is not there at all (a page still being built) is replaced by a page that
  says so and names the command line equivalent;
* pages built elsewhere under another module name are found by :func:`discover` (any module of this
  package that defines a :class:`Page` subclass whose ``key`` is one of the spec's ``keys``).

:func:`page_classes` imports everything at once (tests and tools).
"""
from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import pkgutil
import traceback
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple, Type

from .base import Page

log = logging.getLogger('voiceforge.gui.pages')

__all__ = ['PAGES', 'PAGE_MODULES', 'SECTIONS', 'PageSpec', 'page_specs', 'page_classes', 'load_page', 'discover',
           'resolve_key', 'Page']


@dataclass(frozen=True)
class PageSpec:
    """One page of the navigation, known before its module is imported."""
    module: str                       # module inside voiceforge.gui.pages
    class_name: str                   # the Page subclass in it
    key: str                          # App.show_page(key)
    title: str                        # navigation text (the loaded page's own title wins)
    nav_tip: str                      # navigation tooltip
    section: str                      # sidebar group, see SECTIONS
    help_topic: str = 'getting-started'
    alternatives: Tuple[str, ...] = ()        # other module names the page may live in
    keys: Tuple[str, ...] = ()                # other keys the page may use (aliases for show_page)
    cli: str = ''                             # the command line equivalent (shown while the page is missing)

    @property
    def all_keys(self) -> Tuple[str, ...]:
        return (self.key,) + tuple(k for k in self.keys if k != self.key)

    @property
    def all_modules(self) -> Tuple[str, ...]:
        return (self.module,) + tuple(m for m in self.alternatives if m != self.module)


#: sidebar groups in order: (id, heading shown above the group; '' = no heading)
SECTIONS = [
    ('start', ''),
    ('ms', 'Microsoft voices'),
    ('lh', 'L&H voices'),
    ('synth', 'Synth voices'),
    ('perform', 'Perform'),
    ('words', 'Words'),
    ('help', ''),
]

PAGES: List[PageSpec] = [
    PageSpec('home', 'HomePage', 'home', 'Home',
             'Start here: quick links, the engines found on this computer and your recent voices.', 'start'),
    PageSpec('library', 'LibraryPage', 'library', 'Library',
             'Every voice: stock, open, projects, L&H and installed. Open, listen, duplicate.', 'start'),
    PageSpec('designer', 'DesignerPage', 'designer', 'Designer',
             'Design a new Microsoft voice: presets, a slider for every parameter and an A/B preview.', 'ms',
             'designing'),
    PageSpec('units', 'UnitsPage', 'units', 'Units',
             'See, hear and replace the recorded sound units of a Microsoft voice.', 'ms', 'units-and-recording'),
    PageSpec('adapt', 'AdaptPage', 'adapt', 'Adapt',
             '"Sounds like me": adapt a stock voice to sentences you record, with a guided prompt list.', 'ms',
             'adapting'),
    PageSpec('morph', 'MorphPage', 'morph', 'Morph',
             'Blend two Microsoft voices that share their unit tree (Mary and Mike, and voices made from them).',
             'ms', 'morph', keys=('morph', 'morphing'), alternatives=('morphing',),
             cli='voiceforge morph mary mike --t 0.5 -o MaryMike.vce'),
    PageSpec('variants', 'VariantsPage', 'variants', 'Variants & Effects',
             'Effect modes of a Microsoft voice: whisper, hall, telephone, robot, gain.', 'ms', 'variants-and-effects'),
    PageSpec('identity', 'IdentityPage', 'identity', 'Identity',
             'Name, gender, age, speaker, style, base pitch/speed and the mode GUID of the current voice.', 'ms',
             'identity-and-guids'),
    PageSpec('build', 'BuildPage', 'build', 'Build & Install',
             'Check, save and install a Microsoft voice for MS Agent; copy its TTSModeID.', 'ms', 'build-and-install'),
    PageSpec('characters', 'CharactersPage', 'characters', 'Character Voices',
             'L&H TTS3000 and TruVoice character voices: presets, sliders, preview, build, MS Agent settings.', 'lh',
             'character-voices-tts3000'),
    PageSpec('wavesynth', 'WaveSynthPage', 'wavesynth', 'Wave Synth',
             'The Wave Synth, VoiceForge\'s own voice engine: robots, game consoles, vocoders, old timers and '
             'monsters, with a toolbox of voice and synthesizer tools.', 'synth', 'wave-synth',
             keys=('wavesynth', 'wave-synth', 'wave_synth', 'synth'),
             cli='voiceforge wavesynth speak "Hello there." --preset Robot -o hello.wav'),
    PageSpec('effects', 'EffectsPage', 'effects', 'Effects & Fantasia X',
             'Effects for any voice (autotune, chorus, robot, singing presets...) and Fantasia X, the engine that '
             'plays them live in MS Agent.', 'perform', 'effects-and-fantasia-x',
             alternatives=('fx', 'fantasiax', 'effects_fx', 'fx_page', 'fantasia_x'),
             keys=('effects', 'fx', 'fantasiax', 'fantasia-x', 'fantasia_x'),
             cli='voiceforge fx apply in.wav --preset Laughing -o out.wav; voiceforge fantasiax modes'),
    PageSpec('sing', 'SingPage', 'sing', 'Sing',
             'Make a voice sing a melody: library tunes, notation or a MIDI file, with your lyrics.', 'perform',
             'singing', alternatives=('singing',), keys=('sing', 'singing'),
             cli='voiceforge sing --melody ode_to_joy --voice mary --text "..." -o song.wav'),
    PageSpec('flstudio', 'FLStudioPage', 'flstudio', 'FL Studio singer',
             'VoiceForge Singer, a plugin for FL Studio: draw notes, type words, and any VoiceForge voice sings '
             'them. Install it here, and hear how it sings.', 'perform', 'fl-studio-singer',
             keys=('flstudio', 'fl-studio', 'fl_studio', 'fl-studio-singer', 'vst', 'plugin'),
             cli='python -m voiceforge.singer sing --melody twinkle --lyrics "..." --passes 2'),
    PageSpec('editor', 'SpeechEditorPage', 'editor', 'Speech editor',
             'Direct a line word by word: pitch, timing, pauses and emphasis, "say it like I said it", LWV '
             'lip-sync export and Speak in MS Agent.', 'perform', 'speech-editor',
             alternatives=('speech_editor', 'perform', 'timeline', 'speech', 'performance'),
             keys=('editor', 'speech_editor', 'speech-editor', 'perform', 'timeline', 'speech'),
             cli='voiceforge timeline make mary "Hello there" -o line.json; voiceforge timeline render line.json'),
    PageSpec('dictionary', 'DictionaryPage', 'dictionary', 'Dictionary',
             'Teach the engines how to say names and new words (Microsoft, TruVoice, TTS3000).', 'words',
             'dictionary', keys=('dictionary', 'lexicon'), alternatives=('lexicon',),
             cli='voiceforge lexicon list microsoft'),
    PageSpec('manual_page', 'ManualPage', 'manual', 'Manual',
             'The manual: how to do everything, with search.', 'help', 'getting-started'),
]

#: (module, class name, page key) in navigation order (the round-2 form of :data:`PAGES`)
PAGE_MODULES = [(s.module, s.class_name, s.key) for s in PAGES]


def page_specs() -> List[PageSpec]:
    """The page specs in navigation order (nothing is imported)."""
    return list(PAGES)


def spec_for(key: str) -> Optional[PageSpec]:
    k = resolve_key(key)
    return next((s for s in PAGES if s.key == k), None)


def resolve_key(key: str) -> str:
    """The navigation key for ``key`` or one of its aliases (``'lexicon'`` -> ``'dictionary'``)."""
    k = str(key or '').strip().lower()
    for s in PAGES:
        if k in s.all_keys:
            return s.key
    return str(key)


def _module_exists(name: str) -> bool:
    try:
        return importlib.util.find_spec('%s.%s' % (__name__, name)) is not None
    except (ImportError, ValueError):
        return False


def _page_class_in(mod, preferred: str, keys: Tuple[str, ...]) -> Optional[Type[Page]]:
    """The Page subclass of module ``mod``: the class named ``preferred``, else the one whose key is in
    ``keys``, else the only Page subclass defined in the module."""
    cls = getattr(mod, preferred, None)
    if isinstance(cls, type) and issubclass(cls, Page):
        return cls
    own = [c for c in vars(mod).values() if isinstance(c, type) and issubclass(c, Page) and c is not Page
           and c.__module__ == mod.__name__]
    for c in own:
        if getattr(c, 'key', None) in keys:
            return c
    return own[0] if len(own) == 1 else None


_KNOWN = {m for s in PAGES for m in s.all_modules} | {'base'}


def discover() -> Dict[str, Tuple[str, str]]:
    """Page modules of this package that :data:`PAGES` does not name: ``{page key: (module, class name)}``.

    Only modules whose name is not known are imported, and only when :func:`load_page` cannot find a
    page under its expected names."""
    out: Dict[str, Tuple[str, str]] = {}
    here = os.path.dirname(os.path.abspath(__file__))
    for info in pkgutil.iter_modules([here]):
        if info.name in _KNOWN or info.name.startswith('_'):
            continue
        try:
            mod = importlib.import_module('%s.%s' % (__name__, info.name))
        except Exception:                         # noqa: BLE001 - a broken unknown module is not ours to show
            log.debug('page discovery: %s failed to import', info.name, exc_info=True)
            continue
        for c in vars(mod).values():
            if isinstance(c, type) and issubclass(c, Page) and c is not Page and c.__module__ == mod.__name__:
                out[str(getattr(c, 'key', info.name))] = (info.name, c.__name__)
    return out


def _broken_page(spec: PageSpec, error: str) -> Type[Page]:
    from tkinter import ttk

    from ..widgets import TextPanel

    class BrokenPage(Page):
        key = spec.key
        title = spec.title
        subtitle = 'This page could not be loaded.'
        nav_tip = 'This page failed to load; open it to see why.'
        help_topic = 'troubleshooting'

        def build(self, body):
            ttk.Label(body, text='The %s page failed to load. The rest of VoiceForge works.' % self.title,
                      style='Err.TLabel').pack(anchor='w')
            p = TextPanel(body, self.app, height=16, mono=True, wrap='none',
                          tooltip='The Python error raised while loading this page.')
            p.pack(fill='both', expand=True, pady=(8, 0))
            p.set(error)
    BrokenPage.__name__ = 'Broken' + spec.class_name
    return BrokenPage


def _topic_exists(topic: str) -> bool:
    try:
        from .. import manual
        return any(t.id == topic for t in manual.load_topics())
    except Exception:                             # noqa: BLE001 - the manual is optional here
        return False


def _pending_page(spec: PageSpec) -> Type[Page]:
    """A page whose module is not in this copy of VoiceForge (yet): it says so, and what to use meanwhile."""
    from tkinter import ttk

    from ..widgets import button, wrap_label

    help_topic = spec.help_topic if _topic_exists(spec.help_topic) else 'getting-started'

    class PendingPage(Page):
        key = spec.key
        title = spec.title
        subtitle = spec.nav_tip
        nav_tip = spec.nav_tip
        pending = True

        def build(self, body):
            body.columnconfigure(0, weight=1)
            wrap_label(ttk.Label(body, text='The %s page is not part of this copy of VoiceForge yet. Everything else '
                                            'works.' % self.title, style='Warn.TLabel', justify='left')).grid(
                row=0, column=0, sticky='ew')
            row = 1
            if spec.cli:
                wrap_label(ttk.Label(body, text='Meanwhile the same work can be done on the command line, for '
                                                'example:', justify='left')).grid(row=row, column=0, sticky='ew',
                                                                                 pady=(10, 2))
                row += 1
                for line in spec.cli.split('; '):
                    ttk.Label(body, text='    ' + line, style='Mono.TLabel').grid(row=row, column=0, sticky='w')
                    row += 1
            button(body, 'Open the manual', self.help, 'Open the manual topic about this page, or the getting '
                   'started topic when it is not written yet.').grid(row=row, column=0, sticky='w', pady=(12, 0))
    PendingPage.help_topic = help_topic
    PendingPage.__name__ = 'Pending' + spec.class_name
    return PendingPage


def load_page(spec: PageSpec) -> Type[Page]:
    """Import the page of ``spec``: its module (or an alternative name, or a discovered module), a
    :class:`BrokenPage` when the module fails to import, a :class:`PendingPage` when it is missing."""
    for name in spec.all_modules:
        if not _module_exists(name):
            continue
        try:
            mod = importlib.import_module('%s.%s' % (__name__, name))
        except Exception:                         # keep the program usable
            err = traceback.format_exc()
            log.error('page %s failed to load:\n%s', name, err)
            return _broken_page(spec, err)
        cls = _page_class_in(mod, spec.class_name, spec.all_keys)
        if cls is not None:
            return cls
        log.warning('page module %s has no page class %s', name, spec.class_name)
    found = discover()
    for k in spec.all_keys:
        if k in found:
            mod_name, cls_name = found[k]
            mod = importlib.import_module('%s.%s' % (__name__, mod_name))
            return getattr(mod, cls_name)
    return _pending_page(spec)


def page_classes() -> List[Type[Page]]:
    """Every page class in navigation order (imports every page module)."""
    return [load_page(s) for s in PAGES]
