"""First-run setup: build the offline pronunciation data from *your own* Microsoft engine.

VoiceForge does not ship the engines' word lists or pronunciations. The offline ("python") speaking
path, the singing lyrics aligner, the speech editor's offline mode and the guided adapt script need
three files in ``voiceforge/ms/data/`` that describe how the Microsoft engine (msttssyn.dll) reads
English text:

* ``lexicon.tsv.gz``: the engine's pronunciation of the most frequent words, in frequency order
  (the line number is the frequency rank the prosody model uses);
* ``lts.json.gz``: a letter-to-sound decision tree trained on those pronunciations
  (:func:`voiceforge.ms.frontend.train_lts`);
* ``frontend_tables.json.gz``: the engine's readings of numbers 0-999 (cardinal and ordinal), the
  years 1000-2099, number scales, letter names, abbreviations, months and a few special words.

They are word-to-pronunciation tables taken from the engine, so they are built on the user's
computer from the user's own copy of the engine, and never distributed (docs/LEGAL_AUDIT.md).
:func:`build` does that:

1. collect a vocabulary from text already on this computer: the Python standard library's
   documentation strings and comments, VoiceForge's own documentation, the text files of the
   unpacked voice installers and the word strings inside msttssyn.dll. The most frequent
   :data:`LEXICON_WORDS` go into the lexicon. That text is mostly technical, so the everyday words of
   the English spelling dictionaries that other programs installed (Adobe Acrobat and Reader, Firefox,
   Thunderbird, LibreOffice; :func:`find_dictionaries`) go into the lexicon too, after the line
   :data:`voiceforge.ms.frontend.UNRANKED_MARK`: they have no frequency rank. Up to :data:`EXTRA_WORDS`
   more train only the letter-to-sound tree: the rest of that vocabulary, the English words of
   Windows' own message text and the regular inflections (-s, -ed, -ing) of all of them
   (:func:`extra_vocabulary`);
2. let the engine read those words in batches (``sapi4render --dump-segments`` with stock Sam; the
   front-end records are the same for every Microsoft voice) and keep the phones of each word. Each batch
   ends with a word of its own (:data:`BATCH_END`), because the engine reads a word that stands before the
   period as an abbreviation ('ore.' is 'Oregon') or reads the period as 'point'. A word the engine read
   together with its neighbour ('no one' is one word to it) or as several words is read again on its own
   (:func:`capture_words`);
3. capture the number, year, letter, abbreviation, month and special-word readings the same way.
   Titles that stand before a name ('Ms.', 'Mr.') are read in front of a name (:data:`NAME_TITLES`),
   because on its own the engine reads 'ms.' as 'milliseconds';
4. train the letter-to-sound tree;
5. write the three files (atomically) and clear the front end's caches.

It takes a few minutes (3.5 minutes for about 100,000 words, 68,000 of them for the lexicon, with 8
engine processes on a 20-core PC; 2 minutes for 57,000 words without a spelling dictionary;
:data:`DEFAULT_THREADS` uses one process per core but one, 2 to 8) and needs Windows,
``tools/sapi4render`` and the Microsoft engine (installed, or inside the unpacked MS Agent voice
installers).

``prosody_model.json.gz`` (the offline intonation and phrase-break model) is not rebuilt here: it is
a small set of regression trees with no words, pronunciations or audio in it, and it ships with
VoiceForge (docs/LEGAL_AUDIT.md explains why).

API::

    status() -> SetupStatus                  # ready? what is missing? can it be built here?
    needed() -> bool                         # True when a front-end data file is missing
    build(progress=None, cancel=None, ...) -> dict    # the report (counts, sizes, seconds)

``progress(fraction, message)`` follows the convention of the rest of VoiceForge (the desktop
program passes ``job.progress``); ``cancel`` is a callable returning True, or a ``threading.Event``.
Cancelling raises :class:`SetupCancelled` and leaves the data folder untouched.

Command line (``voiceforge setup``): :mod:`voiceforge.cli_setup`.
"""
from __future__ import annotations

import ast
import collections
import glob
import gzip
import io
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import tokenize
import zipfile
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from . import paths
from .errors import EngineError, VoiceForgeError

log = logging.getLogger('voiceforge.firstrun')

__all__ = ['BUILT_FILES', 'SHIPPED_FILES', 'MARKER', 'SetupCancelled', 'SetupStatus', 'data_dir', 'status',
           'needed', 'can_build', 'build', 'harvest_vocabulary', 'extra_vocabulary', 'windows_words', 'inflections',
           'find_dictionaries', 'read_dictionary', 'DICTIONARY_WORDS', 'DICTIONARY_PATTERNS',
           'words_from_records', 'read_words', 'capture_words', 'capture_tokens', 'capture_titles', 'ordinal_token',
           'ABBREVIATIONS', 'NAME_TITLES', 'SPECIAL_WORDS', 'MONTHS', 'CARRIER', 'TITLE_CARRIER', 'BATCH_END',
           'MISSING_HINT', 'clear_caches']

#: the files :func:`build` writes (engine-derived, never distributed)
BUILT_FILES = ('lexicon.tsv.gz', 'lts.json.gz', 'frontend_tables.json.gz')
#: front-end data that ships with VoiceForge (no words, pronunciations or audio inside)
SHIPPED_FILES = ('prosody_model.json.gz',)
#: build report written next to the data
MARKER = 'firstrun.json'
#: one line for error messages elsewhere in the program
MISSING_HINT = ('The offline pronunciation data has not been built yet. Run "voiceforge setup" (or the '
                'first-run step on the Home page of the desktop program): it builds it from your own '
                'Microsoft engine in a few minutes.')

ProgressFn = Callable[[float, Optional[str]], Any]
CancelFn = Union[Callable[[], bool], Any]

# Common English abbreviations the engine expands (the readings themselves come from the engine).
ABBREVIATIONS = (
    'a.m.', 'approx.', 'apr.', 'aug.', 'ave.', 'blvd.', 'cm.', 'co.', 'corp.', 'dec.', 'dept.', 'dr.', 'e.g.',
    'etc.', 'feb.', 'fri.', 'ft.', 'hr.', 'hrs.', 'i.e.', 'inc.', 'jan.', 'jr.', 'jul.', 'jun.', 'kg.', 'km.',
    'lb.', 'lbs.', 'ltd.', 'mar.', 'min.', 'mm.', 'mon.', 'mr.', 'mrs.', 'ms.', 'mt.', 'no.', 'nov.', 'oct.',
    'oz.', 'p.m.', 'prof.', 'rd.', 'sat.', 'sec.', 'sep.', 'sept.', 'sr.', 'st.', 'sun.', 'thu.', 'tue.', 'vs.',
    'wed.',
)
# Titles that stand before a name. On its own (in a list) the engine reads 'ms.' as 'milliseconds', but
# before a name it says 'Miz', and that is how the front end uses these keys. 'dr.' and 'st.' are not here:
# the front end reads them before a name with the 'doctor' / 'saint' words of SPECIAL_WORDS and keeps the
# list readings ('drive', 'street') for the other case.
NAME_TITLES = ('mr.', 'mrs.', 'ms.', 'prof.', 'mt.')
#: a title is read in front of this name: ``'Ms. Smith is here.'``
TITLE_CARRIER = ('', ' Smith is here.')
# Words the number, money and symbol readers of voiceforge.ms.frontend need.
SPECIAL_WORDS = (
    'and', 'at', 'cent', 'cents', 'dash', 'degrees', 'doctor', 'dollar', 'dollars', 'drive', 'equals', 'euro',
    'euros', 'minus', 'number', 'oh', 'percent', 'plus', 'point', 'pound', 'pounds', 'saint', 'slash', 'star',
    'street', 'yen',
)
MONTHS = ('January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October',
          'November', 'December')
SCALES = (('thousand', '1,000'), ('million', '1,000,000'), ('billion', '1,000,000,000'),
          ('trillion', '1,000,000,000,000'))

#: a token read on its own is put between these (``'The value is 7 today.'``)
CARRIER = ('The value is ', ' today.')

LEXICON_WORDS = 20000          # words kept in lexicon.tsv.gz (most frequent first)
EXTRA_WORDS = 40000            # further words captured only to train the letter-to-sound tree
DICTIONARY_WORDS = 80000       # at most this many words of the spelling dictionaries (lexicon, without a rank)
#: where other programs keep English spelling dictionaries (hunspell ``.dic`` files), below each program folder:
#: Adobe Acrobat and Reader, Firefox, Thunderbird, LibreOffice and OpenOffice
DICTIONARY_PATTERNS = (
    os.path.join('Common Files', 'Adobe', 'Acrobat', '*', 'Linguistics', 'Providers', 'Plugins2',
                 'AdobeHunspellPlugin', 'Dictionaries', 'en_*', 'en_*.dic'),
    os.path.join('Mozilla Firefox', 'dictionaries', 'en-*.dic'),
    os.path.join('Mozilla Thunderbird', 'dictionaries', 'en-*.dic'),
    os.path.join('LibreOffice*', 'share', 'extensions', 'dict-en', 'en_*.dic'),
    os.path.join('OpenOffice*', 'share', 'extensions', 'dict-en', 'en_*.dic'),
)
_DIC_NAME = re.compile(r'en[_-][a-z]{2}\.dic', re.I)
WORD_BATCH = 120               # words per engine render
#: every word batch ends with this word and a period, so that none of its words stands before the period:
#: there the engine reads 'ore.' as 'Oregon', 'sat.' as 'Saturday' and 'cont.' as 'continue', and after some
#: words it reads the period as 'point'. (Not the 'today' of :data:`CARRIER`: a word the engine reads
#: together with the end word is read again on its own, and there it must have another neighbour.)
BATCH_END = 'again'
_END = '\0end'                 # the key of the end word in a batch's readings (no word can be this)
TOKEN_BATCH = 60               # number/letter tokens per engine render
#: engine processes that run at once (each render is its own sapi4render process)
DEFAULT_THREADS = min(8, max(2, (os.cpu_count() or 4) - 1))
#: a word of Windows' message text must occur this often to count (fewer typos and identifiers)
WINDOWS_MIN_COUNT = 2

_BS = chr(92)
_WORD = re.compile(r"[A-Za-z]+(?:'[a-z]+)?")
_VOCAB_WORD = re.compile(r"[a-z]+(?:'[a-z]+)?")
_DLL_WORD = re.compile(rb'(?<![A-Za-z])[A-Za-z]{2,15}(?![A-Za-z])')
# message text inside Windows' .mui resource files (UTF-16): at least four words in a row, so that
# identifiers and file names are left out
_MUI_TEXT = re.compile(rb'(?:[A-Za-z]\x00){1,15}(?:(?: \x00|, \x00|\. \x00)(?:[A-Za-z]\x00){1,15}){3,}')
_ALPHA = re.compile(r'[A-Za-z]+')
_VOWELS = 'aeiou'
_SKIP_LIB_DIRS = {'site-packages', 'test', 'tests', 'idlelib', '__pycache__', 'lib2to3', 'tkinter', 'encodings'}


class SetupCancelled(VoiceForgeError):
    """The user cancelled :func:`build`; nothing was written."""


@dataclass
class SetupStatus:
    """What :func:`status` found.

    ``ready``: every front-end data file is present. ``missing``: the built files that are not.
    ``buildable``/``reason``: whether :func:`build` can run on this computer, and why not.
    ``built``: the build report of a previous :func:`build` (``firstrun.json``), or None when the
    files came from somewhere else (for example a developer checkout)."""
    ready: bool
    data_dir: str
    missing: List[str] = field(default_factory=list)
    present: List[str] = field(default_factory=list)
    shipped_missing: List[str] = field(default_factory=list)
    buildable: bool = False
    reason: str = ''
    built: Optional[dict] = None

    @property
    def summary(self) -> str:
        """One sentence for the Home page / ``voiceforge setup --status``."""
        if self.ready:
            when = (self.built or {}).get('date')
            return ('Offline pronunciation data is ready%s.' % (' (built %s)' % when if when else ''))
        if self.buildable:
            return ('Offline pronunciation data is missing (%s). Build it now from your Microsoft engine '
                    '(a few minutes).' % ', '.join(self.missing))
        return 'Offline pronunciation data is missing (%s) and cannot be built here: %s' % (
            ', '.join(self.missing), self.reason)

    def to_dict(self) -> dict:
        d = asdict(self)
        d['summary'] = self.summary
        return d


# =============================================================================================
# status
# =============================================================================================
def data_dir() -> str:
    """The folder the offline front end reads (``voiceforge/ms/data``)."""
    from .ms import frontend
    return frontend.DATA_DIR


def _sam_available() -> bool:
    """Stock Sam is unpacked, installed, or can be unpacked from the pack (no side effects)."""
    stem, fstem = getattr(paths, '_MS_STOCK', {}).get('sam', ('vSamVoiceInstaller', 'sam'))
    root = paths.extracted_root()
    if root and os.path.isfile(os.path.join(root, stem, fstem + '.vce')):
        return True
    d = paths.installed_ms_engine_dir()
    if d and os.path.isfile(os.path.join(d, fstem + '.vce')):
        return True
    return paths.pack_root() is not None                     # stock_ms_voice() unpacks it on demand


def can_build() -> Tuple[bool, str]:
    """(True, '') when :func:`build` can run here; otherwise (False, the reason).

    Quick and free of side effects (it neither builds sapi4render nor unpacks installers; :func:`build`
    does both when needed), so the desktop program can call it when it shows the Home page."""
    if os.name != 'nt':
        return False, 'the original Microsoft engine runs on Windows only'
    try:
        from .engines import sapi4
    except Exception as e:                                   # pragma: no cover - broken install
        return False, 'the engine bridge could not be loaded (%s)' % e
    try:
        if not sapi4.exe_path(build=False):
            buildable = bool(paths.vcvars32()) and os.path.isfile(
                os.path.join(paths.TOOLS_DIR, 'sapi4render', 'build.cmd'))
            if not buildable:
                return False, ('tools/sapi4render/sapi4render.exe is missing (build it with tools/sapi4render/'
                               'build.cmd, or use the release zip, which includes it)')
    except Exception as e:
        return False, 'sapi4render is not usable (%s)' % e
    if not (paths.sapi4_runtime_dll() or paths.msttssyn_dll() or paths.pack_root()):
        return False, ('the Microsoft SAPI 4 engine (msttssyn.dll) was not found: install the Microsoft voices '
                       'or put VoiceForge next to your copy of the MS Agent voice installers (VOICEFORGE_PACK)')
    if not _sam_available():
        return False, 'the stock Sam voice was not found (install the Microsoft voices or set VOICEFORGE_PACK)'
    return True, ''


def _read_marker(d: str) -> Optional[dict]:
    try:
        with open(os.path.join(d, MARKER), encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def status(check_engine: bool = True) -> SetupStatus:
    """Is the offline front-end data there, and can it be built here?

    ``check_engine=False`` skips the (slightly slower) engine probe; ``buildable`` is then False and
    ``reason`` says it was not checked."""
    d = data_dir()
    present = [n for n in BUILT_FILES if os.path.isfile(os.path.join(d, n))]
    missing = [n for n in BUILT_FILES if n not in present]
    shipped_missing = [n for n in SHIPPED_FILES if not os.path.isfile(os.path.join(d, n))]
    if check_engine:
        ok, why = can_build()
    else:
        ok, why = False, 'not checked'
    return SetupStatus(ready=not missing, data_dir=d, missing=missing, present=present,
                       shipped_missing=shipped_missing, buildable=ok, reason=why, built=_read_marker(d))


def needed() -> bool:
    """True when a front-end data file is missing (the first-run step should be offered)."""
    d = data_dir()
    return any(not os.path.isfile(os.path.join(d, n)) for n in BUILT_FILES)


def clear_caches() -> None:
    """Forget the front end's cached data, so newly built files are used without a restart."""
    try:
        from .ms import frontend
        for fn in (frontend.lexicon, frontend.lts_model, frontend.tables):
            fn.cache_clear()
    except Exception as e:                                   # pragma: no cover
        log.debug('could not clear the front-end caches: %s', e)


# =============================================================================================
# progress / cancel
# =============================================================================================
class _Progress:
    def __init__(self, progress: Optional[ProgressFn], cancel: Optional[CancelFn]):
        self.cb = progress
        self.cancel = cancel
        self.lo, self.hi, self.last = 0.0, 1.0, 0.0
        self.lock = threading.Lock()

    def cancelled(self) -> bool:
        c = self.cancel
        if c is None:
            return False
        if hasattr(c, 'is_set'):
            return bool(c.is_set())
        return bool(c())

    def check(self) -> None:
        if self.cancelled():
            raise SetupCancelled('setup cancelled')

    def stage(self, lo: float, hi: float, message: Optional[str] = None) -> None:
        self.lo, self.hi = float(lo), float(hi)
        self.report(0.0, message)

    def report(self, frac: float, message: Optional[str] = None) -> None:
        self.check()
        if self.cb is not None:
            with self.lock:
                f = self.lo + (self.hi - self.lo) * min(max(float(frac), 0.0), 1.0)
                f = max(f, self.last)
                self.last = f
            self.cb(f, message)
        self.check()


# =============================================================================================
# 1. vocabulary
# =============================================================================================
def _python_sources() -> Iterable[Tuple[str, str]]:
    """(name, source) of the standard library's .py files (a folder, or the embeddable zip)."""
    lib = os.path.dirname(os.__file__)
    if os.path.isdir(lib) and os.path.isfile(os.path.join(lib, 'ast.py')):
        for root, dirs, files in os.walk(lib):
            dirs[:] = sorted(d for d in dirs if d not in _SKIP_LIB_DIRS)
            for fn in sorted(files):
                if fn.endswith('.py'):
                    p = os.path.join(root, fn)
                    try:
                        with open(p, encoding='utf-8') as f:
                            yield p, f.read()
                    except (OSError, UnicodeDecodeError):
                        continue
    else:                                                    # embeddable Python: os.py inside pythonXY.zip
        zips = [lib] if zipfile.is_zipfile(lib) else [
            os.path.join(lib, z) for z in sorted(os.listdir(lib) if os.path.isdir(lib) else [])
            if re.fullmatch(r'python\d+\.zip', z.lower())]
        for zp in zips:
            try:
                with zipfile.ZipFile(zp) as zf:
                    for n in sorted(zf.namelist()):
                        if n.endswith('.py') and not any(part in _SKIP_LIB_DIRS for part in n.split('/')[:-1]):
                            try:
                                yield n, zf.read(n).decode('utf-8')
                            except (KeyError, UnicodeDecodeError):
                                continue
            except (OSError, zipfile.BadZipFile):
                continue


def _doc_folders() -> List[str]:
    here = paths.VOICEFORGE_DIR
    out = [os.path.join(here, 'docs'), os.path.join(paths.PACKAGE_DIR, 'gui', 'manual')]
    pack = paths.pack_root()
    if pack:
        out.append(os.path.join(pack, 'Decompiled', 'notes'))
    return [d for d in out if os.path.isdir(d)]


def harvest_vocabulary(progress: Optional[ProgressFn] = None, include_python: bool = True,
                       include_docs: bool = True, include_pack: bool = True,
                       include_engine: bool = True, extra_text: Iterable[str] = ()) -> List[Tuple[str, int]]:
    """Collect English words from text already on this computer, most frequent first.

    Returns ``[(word, count), ...]`` (lower case, ASCII, 2-15 letters, plus 'a' and 'i'). The
    sources: the Python standard library's documentation strings and comments, VoiceForge's docs and
    manual, the unpacked voice installers' text files and the word strings in msttssyn.dll."""
    counts: collections.Counter = collections.Counter()

    def add(text: str) -> None:
        for w in _WORD.findall(text):
            counts[w.lower()] += 1

    pr = progress or (lambda f, m=None: None)
    for t in extra_text:
        add(t)
    if include_python:
        n = 0
        for name, src in _python_sources():
            n += 1
            if n % 200 == 0:
                pr(min(0.7, n / 2000.0), 'reading Python documentation strings (%d files)' % n)
            try:
                tree = ast.parse(src)
            except (SyntaxError, ValueError):
                continue
            for node in ast.walk(tree):
                if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    d = ast.get_docstring(node)
                    if d:
                        add(d)
            try:
                for tok in tokenize.generate_tokens(io.StringIO(src).readline):
                    if tok.type == tokenize.COMMENT:
                        add(tok.string.lstrip('#'))
            except (tokenize.TokenError, SyntaxError, IndentationError):
                pass
    if include_pack:
        ext = paths.extracted_root()
        if ext and os.path.isdir(ext):
            for root, dirs, files in os.walk(ext):
                dirs.sort()
                rel = os.path.relpath(root, ext)
                if rel.startswith('AgtX') and not rel.startswith('AgtX0409'):
                    continue                       # other languages' Agent localisation packs
                for fn in sorted(files):
                    if fn.lower().endswith(('.txt', '.inf')) or 'licen' in fn.lower():
                        try:
                            with open(os.path.join(root, fn), 'rb') as f:
                                add(f.read().decode('latin-1'))
                        except OSError:
                            pass
    if include_docs:
        pr(0.75, 'reading the documentation')
        for d in _doc_folders():
            for root, dirs, files in os.walk(d):
                dirs.sort()
                for fn in sorted(files):
                    if fn.endswith('.md'):
                        try:
                            with open(os.path.join(root, fn), encoding='utf-8', errors='replace') as f:
                                add(f.read())
                        except OSError:
                            pass
    if include_engine:
        dll = paths.msttssyn_dll(prefer='extracted')
        if dll and os.path.isfile(dll):
            try:
                with open(dll, 'rb') as f:
                    raw = f.read()
                for w in sorted(set(m.group().decode('ascii').lower() for m in _DLL_WORD.finditer(raw))):
                    counts[w] += 1
            except OSError:
                pass
    pr(1.0, 'vocabulary: %d distinct words' % len(counts))
    return [(w, c) for w, c in counts.most_common()
            if (2 <= len(w) <= 15 or w in ('a', 'i')) and w.isascii()]


def _speakable(words: Iterable[str]) -> List[str]:
    out = []
    for w in words:
        if (_VOCAB_WORD.fullmatch(w) and re.search('[aeiouy]', w)) or w in ('a', 'i'):
            out.append(w)
    return out


def windows_words(min_count: int = WINDOWS_MIN_COUNT, root: Optional[str] = None) -> List[str]:
    """English words of Windows' own message text, most frequent first (lower case).

    Reads the UTF-16 message strings of the ``System32\\en-US\\*.mui`` resource files (a few seconds).
    Only runs of four or more words count, and only words in lower case or with one capital, that
    occur at least ``min_count`` times. An empty list when the folder is missing (another Windows
    language, or not Windows)."""
    if root is None:
        win = os.environ.get('SystemRoot') or os.environ.get('windir') or ''
        root = os.path.join(win, 'System32', 'en-US') if win else ''
    if not root or not os.path.isdir(root):
        return []
    counts: collections.Counter = collections.Counter()
    try:
        names = sorted(n for n in os.listdir(root) if n.lower().endswith('.mui'))
    except OSError:
        return []
    for n in names:
        try:
            with open(os.path.join(root, n), 'rb') as f:
                raw = f.read()
        except OSError:
            continue
        for m in _MUI_TEXT.finditer(raw):
            for w in _ALPHA.findall(m.group().decode('utf-16-le', 'replace')):
                if w.islower() or w.istitle():
                    counts[w.lower()] += 1
    return [w for w, c in counts.most_common()
            if c >= min_count and 2 <= len(w) <= 15 and w.isascii() and re.search('[aeiouy]', w)]


def _inflected_forms(w: str) -> List[str]:
    """The regular -s, -ed and -ing forms of ``w`` (English spelling rules, no doubling); [] for
    short words and words that already look inflected."""
    if len(w) < 4 or not w.isalpha() or w.endswith(('ing', 'ed', 'ly')) or (w.endswith('s') and not w.endswith('ss')):
        return []
    cons_y = w.endswith('y') and w[-2] not in _VOWELS
    if w.endswith(('s', 'x', 'z', 'ch', 'sh')):
        out = [w + 'es']
    elif cons_y:
        out = [w[:-1] + 'ies']
    else:
        out = [w + 's']
    if w.endswith('e'):
        out += [w + 'd', (w if w.endswith(('ee', 'ye', 'oe')) else w[:-1]) + 'ing']
    elif cons_y:
        out += [w[:-1] + 'ied', w + 'ing']
    else:
        out += [w + 'ed', w + 'ing']
    return out


def inflections(words: Sequence[str]) -> List[str]:
    """Regular inflections (-s, -ed, -ing) of ``words`` that are not in ``words``, in order.

    Many are real words and some are not; either way the engine reads them with its own rules, so
    they teach the letter-to-sound tree how the engine reads unknown words with these endings."""
    seen = set(words)
    out = []
    for w in words:
        for f in _inflected_forms(w):
            if f not in seen:
                seen.add(f)
                out.append(f)
    return out


def extra_vocabulary(words: Sequence[str], include_windows: bool = True) -> List[str]:
    """Words for the letter-to-sound tree only, beyond the harvested ``words``: the English words of
    Windows' message text (:func:`windows_words`), then the regular inflections of everything
    (:func:`inflections`). Only words that are not in ``words``.

    On a typical PC this adds 30,000-40,000 words, so the tree learns from about 55,000 engine
    readings instead of the 17,000-20,000 that the harvest alone gives (held-out rare words:
    58 % instead of 56 % read exactly, 13.1 % instead of 13.9 % phone errors)."""
    have = set(words)
    win = [w for w in _speakable(windows_words()) if w not in have] if include_windows else []
    have.update(win)
    return win + [w for w in inflections(list(words) + win) if w not in have]


def find_dictionaries(program_dirs: Optional[Sequence[str]] = None) -> List[str]:
    """The English spelling dictionaries (hunspell ``.dic`` files) that other programs installed on this
    computer (:data:`DICTIONARY_PATTERNS` below the program folders ``%ProgramFiles%``,
    ``%ProgramW6432%`` and ``%ProgramFiles(x86)%``, or below ``program_dirs``), American English first.
    Only program folders are searched, never the user's own folders. An empty list when there are none."""
    if program_dirs is None:
        program_dirs = [os.environ.get(k) for k in ('ProgramFiles', 'ProgramW6432', 'ProgramFiles(x86)')]
    seen, out = set(), []
    for root in program_dirs:
        if not root or not os.path.isdir(root):
            continue
        for pat in DICTIONARY_PATTERNS:
            for path in sorted(glob.glob(os.path.join(glob.escape(root), pat))):
                key = os.path.normcase(os.path.realpath(path))
                if key in seen or not _DIC_NAME.fullmatch(os.path.basename(path)) or not os.path.isfile(path):
                    continue
                seen.add(key)
                out.append(path)
    # the engine speaks American English: its dictionaries first, the others after them in the order found
    return sorted(out, key=lambda q: not os.path.basename(q).lower().replace('-', '_').startswith('en_us'))


def read_dictionary(path: str) -> List[str]:
    """The plain lower-case words of a hunspell ``.dic`` file, in its order: each line's word without its
    affix flags. Names, words with capitals, digits, apostrophes or accents, words without a vowel,
    single letters other than 'a' and 'i' (the engine reads those as letter names) and words longer than
    :data:`voiceforge.ms.frontend.MAX_WORD_LETTERS` are left out. Raises :class:`OSError` when the file
    cannot be read."""
    from .ms.frontend import MAX_WORD_LETTERS
    with open(path, 'rb') as f:
        text = f.read().decode('latin-1')            # ISO 8859-1 or UTF-8: the plain a-z words read the same
    out = []
    for line in text.splitlines():
        tok = line.split('/', 1)[0].split()
        if tok and re.fullmatch('[a-z]+', tok[0]) and (2 <= len(tok[0]) <= MAX_WORD_LETTERS or tok[0] in ('a', 'i')):
            out.append(tok[0])
    return _speakable(dict.fromkeys(out))


# =============================================================================================
# 2./3. engine captures
# =============================================================================================
def words_from_records(utterances: Sequence[Sequence[dict]], starts: Dict[int, str]) -> Dict[str, str]:
    """Phones per token from a ``--dump-segments`` record stream.

    ``starts`` maps the ``\\Wrd=`` offset of each token (2 x its character offset: the engine
    counts bytes of UTF-16) to the token. A token the engine reads as several words gets ``'#'``
    between them. Returns ``{token: 'PH PH # PH'}``."""
    res: Dict[str, List[str]] = {}
    cur = None
    for utt in utterances:
        for rec in utt:
            nm = rec['name'] if isinstance(rec, dict) else str(rec)
            if nm.startswith(_BS + 'Wrd='):
                try:
                    cur = starts.get(int(nm[5:-1]))
                except ValueError:
                    cur = None
                if cur is not None:
                    res.setdefault(cur, [])
            elif nm.startswith(_BS) or nm == 'SIL':
                continue
            elif nm == '#':
                if cur is not None and res[cur] and res[cur][-1] != '#':
                    res[cur].append('#')
            elif cur is not None:
                res[cur].append(nm)
    return {w: ' '.join(p).strip(' #') for w, p in res.items()}


def _join(tokens: Sequence[str], sep: str, tail: str) -> Tuple[str, Dict[int, str]]:
    text = ''
    starts: Dict[int, str] = {}
    for w in tokens:
        if text:
            text += sep
        starts[2 * len(text)] = w
        text += w
    return text + tail, starts


class _Engine:
    """Renders through the original engine with stock Sam and returns front-end records."""

    def __init__(self, voice_file: Optional[str] = None):
        from .engines import sapi4
        self.sapi4 = sapi4
        self.voice_file = voice_file or paths.stock_ms_voice('sam')

    def records(self, text: str) -> list:
        r = self.sapi4.render(text, voice_file=self.voice_file, dump_segments=True, timeout=120.0)
        if r.segments is None:
            raise EngineError('the engine returned no segment dump')
        return r.segments.utterances

    def batch(self, tokens: Sequence[str], sep: str = ' ', tail: str = ' .') -> Dict[str, str]:
        text, starts = _join(tokens, sep, tail)
        return words_from_records(self.records(text), starts)

    def single(self, token: str) -> Optional[str]:
        """One token in its own render, inside a neutral carrier sentence (a bare 'A' would be read
        as the article)."""
        return words_from_records(self.records(CARRIER[0] + token + CARRIER[1]),
                                  {2 * len(CARRIER[0]): token}).get(token)


def _run_batches(fn: Callable[[Sequence[str]], Dict[str, str]], batches: List[List[str]], threads: int,
                 pr: _Progress, what: str) -> Dict[str, str]:
    """Run ``fn`` over ``batches`` in ``threads`` threads with progress and cancel. The results are merged
    in the order of ``batches``, whatever order the renders finish in, so the same words give the same
    data (the letter-to-sound tree is trained in this order)."""
    out: Dict[str, str] = {}
    if not batches:
        pr.report(1.0, what)
        return out
    done = 0
    errors: List[BaseException] = []
    results: Dict[int, Dict[str, str]] = {}
    index: Dict[Any, int] = {}
    ex = ThreadPoolExecutor(max(1, int(threads)), thread_name_prefix='vf-setup')

    def submit(i: int, b: List[str]) -> Any:
        f = ex.submit(fn, b)
        index[f] = i
        return f
    try:
        pending = set()
        it = iter(enumerate(batches))
        for i, b in it:
            pending.add(submit(i, b))
            if len(pending) >= max(1, int(threads)) * 2:
                break
        while pending:
            finished, pending = wait(pending, timeout=0.5, return_when=FIRST_COMPLETED)
            pr.check()
            for f in finished:
                i = index.pop(f)
                try:
                    results[i] = f.result()
                except EngineError as e:
                    errors.append(e)
                    log.warning('%s: one engine render failed: %s', what, e)
                done += 1
                nxt = next(it, None)
                if nxt is not None:
                    pending.add(submit(*nxt))
            if finished:
                pr.report(done / len(batches), '%s (%d of %d engine renders)' % (what, done, len(batches)))
            if len(errors) > max(3, len(batches) // 10):
                raise EngineError('%s: too many engine renders failed (last: %s)' % (what, errors[-1]))
    except BaseException:
        ex.shutdown(wait=False, cancel_futures=True)
        raise
    ex.shutdown(wait=True)
    for i in sorted(results):
        out.update(results[i])
    return out


def _sub(pr: _Progress, lo: float, hi: float) -> _Progress:
    """A progress object whose 0..1 covers [lo, hi] of ``pr``'s current stage."""
    return _Progress(lambda f, m=None: pr.report(lo + (hi - lo) * f, m), pr.cancel)


def capture_tokens(tokens: Sequence[str], sep: str = ', ', batch: int = TOKEN_BATCH,
                   threads: int = DEFAULT_THREADS, progress: Optional[ProgressFn] = None,
                   cancel: Optional[CancelFn] = None, engine: Any = None, what: str = 'tokens',
                   retry_single: bool = True, verify: bool = False) -> Dict[str, str]:
    """The engine's phones for each token, rendered ``batch`` at a time joined by ``sep``.

    Tokens missing from a batch (or empty) are read again one per render, in the carrier sentence
    :data:`CARRIER`. ``verify`` renders the tokens a second time in reverse order, with the batch
    boundaries moved by half a batch, and reads every token on which the two passes disagree on its
    own (the engine reads some neighbours together, e.g. two numbers as a phone number, which shifts
    the word marks). ``engine`` may be any object with ``batch(tokens, sep, tail) -> {token:
    phones}`` and ``single(token) -> phones`` (tests pass a fake)."""
    eng = engine or _Engine()
    pr = progress if isinstance(progress, _Progress) else _Progress(progress, cancel)
    toks = list(dict.fromkeys(t for t in tokens if t))
    batches = [toks[i:i + batch] for i in range(0, len(toks), batch)]
    two = verify and len(toks) > 1
    out = _run_batches(lambda b: eng.batch(b, sep, ' .'), batches, threads, _sub(pr, 0.0, 0.5 if two else 0.95),
                       what)
    single = [t for t in toks if not out.get(t)] if retry_single else []
    if two:
        # reversed order and boundaries moved by half a batch: every token gets other neighbours
        shift = max(1, batch // 2)
        rev = toks[::-1]
        batches2 = [rev[:shift]] + [rev[i:i + batch] for i in range(shift, len(rev), batch)]
        out2 = _run_batches(lambda b: eng.batch(b, sep, ' .'), batches2, threads, _sub(pr, 0.5, 0.95),
                            what + ', check pass')
        single = list(dict.fromkeys(single + [t for t in toks if out.get(t) != out2.get(t)]))
        if single:
            log.info('%s: %d token(s) read differently in the two passes; reading them one by one', what, len(single))
    for i, t in enumerate(single):
        pr.report(0.95 + 0.05 * i / max(1, len(single)), what)
        try:
            got = eng.single(t) if hasattr(eng, 'single') else eng.batch([t], sep, ' .').get(t)
        except EngineError as e:
            log.warning('%s: %r failed: %s', what, t, e)
            got = None
        if got:
            out[t] = got
    pr.report(1.0, what)
    return {t: out[t] for t in toks if out.get(t)}


def read_words(eng: Any, words: Sequence[str]) -> Dict[str, str]:
    """One batch of words through the engine: ``{word: phones}`` for the words it read cleanly.

    The batch ends with :data:`BATCH_END` and a period, so that none of the words stands before the period.
    Left out, to be read again on their own (:func:`capture_words`): a word the engine gave no phones and the
    word before it (the engine reads 'no one' as one word: 'no' gets the phones of both and 'one' none), a
    word read as several words ('#'), and the last word when the end word got no phones of its own (read
    together with it). ``eng`` needs ``records(text)``."""
    toks = list(dict.fromkeys(w for w in words if w))
    if not toks:
        return {}
    text, starts = _join(toks + [BATCH_END], ' ', '.')
    starts[max(starts)] = _END                       # the end word (it may also be one of the words)
    got = words_from_records(eng.records(text), starts)
    bad = set()
    for i, w in enumerate(toks):
        p = got.get(w)
        if not p:
            bad.add(w)
            if i:
                bad.add(toks[i - 1])
        elif '#' in p.split():
            bad.add(w)
    if not got.get(_END):
        bad.add(toks[-1])
    return {w: got[w] for w in toks if w not in bad}


def capture_words(words: Sequence[str], threads: int = DEFAULT_THREADS, batch: int = WORD_BATCH,
                  progress: Optional[ProgressFn] = None, cancel: Optional[CancelFn] = None,
                  engine: Any = None) -> Dict[str, str]:
    """The engine's phones for each word: read ``batch`` words at a time (:func:`read_words`), then the
    words a batch did not read cleanly one by one, in the carrier sentence :data:`CARRIER`. Returns
    ``{word: phones}`` in the order of ``words``; a word the engine gives no phones even on its own is left
    out. The words of a batch whose render failed are read on their own too. ``engine`` needs
    ``records(text)`` and ``single(token)`` (tests pass a fake)."""
    eng = engine or _Engine()
    pr = progress if isinstance(progress, _Progress) else _Progress(progress, cancel)
    toks = list(dict.fromkeys(w for w in words if w))
    batches = [toks[i:i + batch] for i in range(0, len(toks), max(1, int(batch)))]
    got = _run_batches(lambda b: read_words(eng, b), batches, threads, _sub(pr, 0.0, 0.9), 'reading words')
    again = [w for w in toks if not got.get(w)]
    if again:
        log.info('reading words: %d read again on their own (read together with a neighbour, as several words, '
                 'or not at all)', len(again))
        got.update(_run_batches(lambda b: {b[0]: eng.single(b[0]) or ''}, [[w] for w in again], threads,
                                _sub(pr, 0.9, 1.0), 'reading words on their own'))
    pr.report(1.0, 'reading words')
    return {w: got[w] for w in toks if got.get(w)}


def _title(tok: str) -> str:
    return tok[:1].upper() + tok[1:]


def capture_titles(titles: Sequence[str] = NAME_TITLES, engine: Any = None,
                   progress: Optional[_Progress] = None) -> Dict[str, str]:
    """The engine's reading of each title in front of a name (``'Ms. Smith is here.'``), one render
    each. Returns ``{title: phones}`` with lower-case keys; titles the engine did not mark are left out."""
    eng = engine or _Engine()
    out: Dict[str, str] = {}
    for i, t in enumerate(titles):
        if progress is not None:
            progress.report(i / max(1, len(titles)), 'reading titles before a name')
        tok = _title(t)
        text = TITLE_CARRIER[0] + tok + TITLE_CARRIER[1]
        try:
            got = words_from_records(eng.records(text), {2 * len(TITLE_CARRIER[0]): tok}).get(tok)
        except EngineError as e:
            log.warning('reading the title %r failed: %s', tok, e)
            got = None
        if got:
            out[t.lower()] = got
    return out


def ordinal_token(n: int) -> str:
    """'1st', '2nd', '13th', '101st' ..."""
    return '%d%s' % (n, 'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th'))


def _split_records(utterances: Sequence[Sequence[dict]]) -> List[List[str]]:
    words, cur = [], []
    for utt in utterances:
        for rec in utt:
            n = rec['name'] if isinstance(rec, dict) else str(rec)
            if n == '#':
                if cur:
                    words.append(cur)
                cur = []
            elif n != 'SIL' and not n.startswith(_BS):
                cur.append(n)
    if cur:
        words.append(cur)
    return words


def _capture_tables(eng: Any, threads: int, pr: _Progress) -> dict:
    """Numbers, years, scales, letters, abbreviations, special words and months."""
    cards = [str(n) for n in range(1000)]
    ords = [ordinal_token(n) for n in range(1000)]
    years = [str(y) for y in range(1000, 2100)]
    letters = [chr(c) for c in range(ord('A'), ord('Z') + 1)]
    steps = [('numbers', cards), ('ordinals', ords), ('years', years), ('letters', letters),
             ('abbreviations', list(ABBREVIATIONS)), ('special words', list(SPECIAL_WORDS))]
    total = sum(len(t) for _, t in steps) + len(NAME_TITLES) + len(SCALES) + len(MONTHS)
    got: Dict[str, Dict[str, str]] = {}
    base = 0
    for name, toks in steps:
        got[name] = capture_tokens(toks, ', ', TOKEN_BATCH, threads, _sub(pr, base / total, (base + len(toks)) / total),
                                   engine=eng, what='reading ' + name, verify=True)
        base += len(toks)
    # titles before a name replace their list readings ('ms.' alone is 'milliseconds')
    titles = capture_titles(NAME_TITLES, eng, _sub(pr, base / total, (base + len(NAME_TITLES)) / total))
    for t in NAME_TITLES:
        if t not in titles:
            log.warning('the engine did not read the title %r before a name; keeping its list reading', t)
    got['abbreviations'].update(titles)
    base += len(NAME_TITLES)
    num = dict(got['numbers'])
    num.update(got['ordinals'])
    num.update(got['years'])
    missing = [t for t in cards + ords + years if not num.get(t)]
    if missing:
        raise EngineError('the engine did not read %d number tokens (first: %s)' % (len(missing), missing[:5]))
    scale = {}
    for key, tok in SCALES:
        pr.report(base / total, 'reading number scales')
        words = _split_records(eng.records(tok + ' .'))
        flat = [p for w in words for p in w]
        one = num['1'].split()
        if flat[:len(one)] != one or len(flat) <= len(one):
            raise EngineError('unexpected engine reading of %s: %s' % (tok, ' '.join(flat)))
        scale[key] = ' '.join(flat[len(one):])
        base += 1
    month = {}
    for m, mname in enumerate(MONTHS, 1):
        pr.report(base / total, 'reading month names')
        words = _split_records(eng.records('On %d/1/2000.' % m))
        # expected: ['AA1 N'] [month] ['F ER1 S T'] ['T UW1 TH AW1 Z AH0 N D']
        if len(words) == 4 and ' '.join(words[2]) == num.get('1st', ''):
            month[mname.lower()] = ' '.join(words[1])
        else:
            log.warning('unexpected engine reading of the date %d/1/2000; month %s skipped', m, mname)
        base += 1
    pr.report(1.0, 'tables done')
    return {
        'format': 'voiceforge.frontend_tables/1',
        'source': 'built on this computer by voiceforge setup from msttssyn.dll (sapi4render --dump-segments, '
                  'stock Sam)',
        'cardinal': [num[t] for t in cards],
        'ordinal': [num[t] for t in ords],
        'year': {t: num[t] for t in years},
        'scale': scale,
        'letters': {k: v for k, v in got['letters'].items()},
        'abbrev': {k.lower(): v for k, v in got['abbreviations'].items()},
        'words': dict(got['special words']),
        'month': month,
    }


# =============================================================================================
# build
# =============================================================================================
def _writable(d: str) -> bool:
    try:
        os.makedirs(d, exist_ok=True)
        fd, p = tempfile.mkstemp(prefix='.vfw', dir=d)
        os.close(fd)
        os.remove(p)
        return True
    except OSError:
        return False


def build(out_dir: Optional[str] = None, progress: Optional[ProgressFn] = None, cancel: Optional[CancelFn] = None,
          lexicon_words: int = LEXICON_WORDS, extra_words: int = EXTRA_WORDS, threads: int = DEFAULT_THREADS,
          force: bool = False, vocabulary: Optional[Sequence[Tuple[str, int]]] = None,
          engine: Any = None, dictionaries: Optional[Sequence[str]] = None,
          dictionary_words: int = DICTIONARY_WORDS) -> dict:
    """Build ``lexicon.tsv.gz``, ``lts.json.gz`` and ``frontend_tables.json.gz`` from the user's engine.

    * ``out_dir``: where to write (default :func:`data_dir`, the folder the front end reads). The
      files are written to a temporary folder first and moved into place at the end, so a cancelled
      or failed build leaves the old files untouched.
    * ``force``: rebuild even when the files are already there (otherwise returns at once with
      ``{'skipped': True}``).
    * ``lexicon_words`` / ``extra_words``: how many of the most frequent words go into the lexicon,
      and how many more are read only to train the letter-to-sound tree (the rest of the
      vocabulary first, then :func:`extra_vocabulary`).
    * ``vocabulary``: ``[(word, count), ...]`` instead of :func:`harvest_vocabulary` (tests).
    * ``dictionaries``: English spelling dictionaries (:func:`read_dictionary`) whose words, at most
      ``dictionary_words`` of them, go into the lexicon after the ranked words and train the
      letter-to-sound tree. ``None``: the ones :func:`find_dictionaries` finds (none for a given
      ``vocabulary``); ``[]``: none.
    * ``engine``: an object with ``batch(tokens, sep, tail)``, ``records(text)`` and ``single(token)``
      (tests).

    Returns a report: ``{'out_dir', 'files': {name: bytes}, 'lexicon_words', 'dictionary_words',
    'dictionaries', 'lts_words', 'lts_nodes', 'seconds', 'date', ...}``. Raises :class:`SetupCancelled` or
    :class:`voiceforge.errors.EngineError`."""
    t0 = time.time()
    out = os.path.abspath(out_dir or data_dir())
    pr = _Progress(progress, cancel)
    if not force and all(os.path.isfile(os.path.join(out, n)) for n in BUILT_FILES):
        pr.report(1.0, 'the offline pronunciation data is already there')
        return {'skipped': True, 'out_dir': out}
    if engine is None:
        ok, why = can_build()
        if not ok:
            raise EngineError('cannot build the offline pronunciation data: ' + why)
    if not _writable(out):
        raise VoiceForgeError('cannot write to %s (copy VoiceForge to a folder you can write to, or pass '
                              'out_dir)' % out)
    from .ms import frontend
    eng = engine or _Engine()

    # 1. vocabulary
    pr.stage(0.0, 0.08, 'collecting words from text on this computer')
    vocab = list(vocabulary) if vocabulary is not None else harvest_vocabulary(progress=pr.report)
    rank = {w: i for i, (w, _) in enumerate(vocab)}
    speak = _speakable(w for w, _ in vocab)
    lex_list = speak[:max(0, int(lexicon_words))]
    if not lex_list:
        raise VoiceForgeError('no words were found to build the lexicon from')
    # everyday words: that text is mostly technical, so the words of the English spelling dictionaries of
    # other programs go into the lexicon too, without a rank (a given vocabulary gets none unless given)
    if dictionaries is None:
        dictionaries = find_dictionaries() if vocabulary is None else []
    have = set(lex_list)
    dict_list: List[str] = []
    dict_files: List[Dict[str, Any]] = []
    for path in dictionaries:
        try:
            got = read_dictionary(path)
        except OSError as e:
            log.warning('cannot read the spelling dictionary %s: %s', path, e)
            continue
        new = [w for w in got if w not in have]
        have.update(new)
        dict_list += new
        dict_files.append({'file': os.path.abspath(path), 'words': len(got)})
    dict_list = dict_list[:max(0, int(dictionary_words))]
    in_dict = set(dict_list)
    # more words for the letter-to-sound tree only (they do not change the lexicon or its ranks);
    # a given vocabulary (tests) gets its inflections only, not this computer's Windows text
    n_extra = max(0, int(extra_words))
    pool = [w for w in speak[len(lex_list):] if w not in in_dict]
    if len(pool) < n_extra:
        pr.report(1.0, 'more words for the letter-to-sound rules (Windows message text, inflections)')
        pool += [w for w in extra_vocabulary(speak, include_windows=vocabulary is None) if w not in in_dict]
    extra_list = pool[:n_extra]

    # 2. word pronunciations
    todo = lex_list + dict_list + extra_list
    pr.stage(0.08, 0.72, 'the engine reads %d words' % len(todo))
    prons = capture_words(todo, threads=threads, progress=pr, engine=eng)
    missing = [w for w in lex_list if w not in prons]
    if len(missing) > len(lex_list) // 20:
        raise EngineError('the engine did not read %d of %d words' % (len(missing), len(lex_list)))

    # 3. tables
    pr.stage(0.72, 0.88, 'reading numbers, letters and abbreviations')
    tables = _capture_tables(eng, threads, pr)

    # 4. letter-to-sound tree
    pr.stage(0.88, 0.98, 'training the letter-to-sound rules')
    train = {w: p.split() for w, p in prons.items() if p and '#' not in p}
    model = frontend.train_lts(train)
    pr.report(1.0, 'letter-to-sound rules: %d nodes' % model.n_nodes())

    # 5. write
    pr.stage(0.98, 1.0, 'writing the data files')
    words = sorted((w for w in lex_list if prons.get(w)), key=lambda w: (rank.get(w, 1 << 30), w))
    dict_words = [w for w in dict_list if prons.get(w)]
    os.makedirs(out, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix='.vfsetup', dir=out)
    try:
        with gzip.open(os.path.join(tmp, 'lexicon.tsv.gz'), 'wt', encoding='utf-8', newline='\n',
                       compresslevel=9) as f:
            f.write('; voiceforge lexicon built on this computer by voiceforge setup: word<TAB>phones, most frequent '
                    'first (sapi4render --dump-segments, stock Sam). Engine-derived: do not distribute.\n')
            for w in words:
                f.write('%s\t%s\n' % (w, prons[w]))
            if dict_words:
                f.write('%s: the words of the English spelling dictionaries on this computer, read by the engine '
                        '(no frequency rank)\n' % frontend.UNRANKED_MARK)
                for w in dict_words:
                    f.write('%s\t%s\n' % (w, prons[w]))
        with gzip.open(os.path.join(tmp, 'lts.json.gz'), 'wt', encoding='utf-8', compresslevel=9) as f:
            json.dump(model.to_json(), f, separators=(',', ':'))
        with gzip.open(os.path.join(tmp, 'frontend_tables.json.gz'), 'wt', encoding='utf-8', compresslevel=9) as f:
            json.dump(tables, f, separators=(',', ':'), sort_keys=True)
        pr.check()
        sizes = {}
        for n in BUILT_FILES:
            os.replace(os.path.join(tmp, n), os.path.join(out, n))
            sizes[n] = os.path.getsize(os.path.join(out, n))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    report = {
        'format': 'voiceforge.firstrun/1',
        'out_dir': out,
        'files': sizes,
        'vocabulary': len(vocab),
        'lexicon_words': len(words),
        'lexicon_missing': len(missing),
        'dictionary_words': len(dict_words),
        'dictionaries': dict_files,
        'extra_words': len(extra_list),
        'lts_words': len(train),
        'lts_nodes': model.n_nodes(),
        'months': len(tables['month']),
        'abbreviations': len(tables['abbrev']),
        'engine': paths.msttssyn_dll() or '',
        'seconds': round(time.time() - t0, 1),
        'date': time.strftime('%Y-%m-%d %H:%M'),
    }
    try:
        with open(os.path.join(out, MARKER), 'w', encoding='utf-8') as f:
            json.dump(report, f, indent=1)
    except OSError:
        pass
    if os.path.normcase(out) == os.path.normcase(os.path.abspath(data_dir())):
        clear_caches()
    pr.report(1.0, 'done: %d words, %.0f s' % (len(words) + len(dict_words), report['seconds']))
    return report
