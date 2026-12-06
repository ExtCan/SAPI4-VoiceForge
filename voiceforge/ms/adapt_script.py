"""Guided recording script for adaptation: prompts that cover the units MS Agent text uses most.

"Use my recordings as units" (:func:`voiceforge.ms.encoder.adapt_voice` with ``replace_units``)
can only replace the units the speaker actually recorded. Which units matter is decided by what
a voice is asked to say, so the prompts are chosen by usage:

1. **Corpus** (:func:`corpus`). Sentences of the kind MS Agent characters speak: greetings,
   offers of help, instructions, notifications, questions and short remarks, generated from
   original templates (:func:`agent_sentences`), mixed with sentences harvested at run time from
   text already on the computer - the docstrings of the Python standard library, or VoiceForge's
   own manual where those are missing (:func:`harvest_sentences`). Nothing harvested ships with
   VoiceForge; the corpus stays the same as long as the Python installation does.
2. **Usage** (:func:`unit_usage`). Every corpus sentence is rendered by the original engine with
   the segment dump (``sapi4render --dump-segments``), many sentences per render with a
   ``\\Mrk\\`` bookmark before each one, which gives the engine's exact unit list for every
   sentence. Counting them gives the usage of every unit (one table per tree: Mary and Mike share
   theirs, Sam has his own). Without the engine the offline front end
   (:mod:`voiceforge.ms.frontend` + :func:`voiceforge.ms.prosody.plan`) gives an approximate unit
   list (``exact`` False). The table is cached in ``<work folder>/adapt_cache``, and so are the
   harvested sentences (``harvest_*.json.gz``): a second script takes about a second.
3. **Prompts** (:func:`make_script`). Greedy weighted set cover over the readable corpus
   sentences (5-14 words, no digits or abbreviations) of the assistant-style sources
   (:data:`PROMPT_SOURCES`: harvested text only weighs the usage, and a harvested sentence that
   reads like programming documentation, :func:`code_like`, is never a prompt). Each step takes
   the sentence whose not-yet-covered units carry the most usage per unit spoken (a unit's second occurrence still
   counts a little, so that adapt can pick the better take), until ``n`` prompts are chosen. Each
   prompt keeps its exact unit list, so adapt can align the recording unit by unit.

The coverage of a script is reported on the corpus it was chosen from and on held-out corpus
sentences (the fraction of unit occurrences in typical text that the recorded units cover); the
choice is made from the other sentences only, and the same number of prompts drawn at random is
measured on the same held-out sentences for comparison (``heldout_random_mean`` and
``heldout_other_random_mean``: on harvested text 10-20 guided prompts are only 0-3 points better
than random ones, 40-80 prompts 5-9 points; on typical text as a whole 8-12 points).
"""
from __future__ import annotations

import ast
import gzip
import hashlib
import io
import json
import logging
import os
import random
import re
import sys
import tokenize
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from ..errors import EngineError, ValidationError

log = logging.getLogger('voiceforge.ms.adapt_script')

__all__ = ['Prompt', 'Script', 'UnitUsage', 'agent_sentences', 'harvest_sentences', 'corpus', 'readable',
           'prompt_units', 'unit_usage', 'make_script', 'coverage', 'save_script', 'load_script', 'SCRIPT_PARAMS',
           'tree_key', 'PROMPT_SOURCES', 'CODE_WORDS', 'CODE_OPENERS', 'code_like', 'ENGINE_BATCH', 'engine_threads']

#: Corpus sources :func:`make_script` takes its prompts from by default: the generated assistant
#: sentences ('agent'); user-supplied ones ('user') too. Harvested text ('harvest', mostly docstrings
#: of the Python library) only weighs the usage: as prompts it read like "Return true if the object
#: is any kind of function or method." (round-3 review). Harvested sentences that read like
#: programming documentation (:func:`code_like`) are never prompts, whatever the sources.
PROMPT_SOURCES: Tuple[str, ...] = ('agent', 'user')

#: Words that mark a harvested sentence as programming documentation (:func:`code_like`).
CODE_WORDS = frozenset('''
    argument arguments argv attribute attributes bool boolean buffer buffers bytecode bytes callable callables
    callback charset class classes codec compiler constructor coroutine datetime decorator deprecated descriptor
    dict dictionary dictionaries docstring encoder encoding enum exception exceptions float filename func function
    functions generator getter hashable implementation implementations initializer instance instances int integer
    integers interpreter iterable iterables iterator iterators kwargs keyword keywords lambda locale metaclass
    method methods module modules mutable namespace none null object objects opcode parameter parameters parser
    pickle pickled pointer protocol queue regex sequence sequences setter socket stdin stdout stderr str string
    strings subclass subclasses subprocess syntax thread threads timestamp token tokens traceback tuple tuples
    unicode utf variable variables wrapper
    async asynchronous byte coefficient compile compiled config configuration coroutines cursor delimiter
    directory directories element elements exponent filesystem flag flags handler handlers header headers http
    iteration iterations library loop metadata mock mocks mutex newline operand operator payload pipe pipes
    platform prefix profiler python recursion recursive regular runtime schema semaphore separator server
    stream streams suffix tag tags timeout url urls whitespace xml
'''.split())
#: First words of docstring sentences ("Return true if ...", "Raises ValueError when ...").
CODE_OPENERS = frozenset('''
    return returns raise raises yield yields get gets set sets create creates convert converts construct
    constructs initialize initializes compute computes implement implements override overrides call calls
    parse parses accept accepts
'''.split())

#: Parameters of :func:`make_script` with ranges and one-line help (the GUI builds tooltips from it).
SCRIPT_PARAMS: Dict[str, Dict[str, Any]] = {
    'n': {'type': 'int', 'label': 'Prompts', 'min': 5, 'max': 120, 'default': 20, 'unit': '',
          'help': 'How many sentences to record; more prompts cover more of the units typical text uses.'},
    'max_words': {'type': 'int', 'label': 'Longest prompt', 'min': 5, 'max': 25, 'default': 14, 'unit': 'words',
                  'help': 'Prompts longer than this are not chosen (short ones are easier to read without slips).'},
    'min_words': {'type': 'int', 'label': 'Shortest prompt', 'min': 3, 'max': 12, 'default': 5, 'unit': 'words',
                  'help': 'Prompts shorter than this are not chosen.'},
    'corpus_size': {'type': 'int', 'label': 'Corpus size', 'min': 200, 'max': 20000, 'default': 3000, 'unit': 'sentences',
                    'help': 'Sentences rendered to measure which units typical text uses (a one-time engine run, then cached).'},
}

_WORD = re.compile(r"[A-Za-z]+(?:'[a-z]+)?")
_READABLE = re.compile(r"[A-Z][A-Za-z ,;:'\-]*[a-z][.?!]")
_SENT_SPLIT = re.compile(r'(?<=[.?!])\s+')


# =============================================================================================
# corpus
# =============================================================================================
def _agent_templates() -> Tuple[List[str], Dict[str, List[str]]]:
    """Original sentence templates in the register of desktop assistant characters, and the
    words their slots take (all written for VoiceForge)."""
    tpl = [
        'Hello {name}, it is good to see you again.',
        'Good {daypart}, {name}, what shall we do today?',
        'Would you like me to {task} for you?',
        'I can {task} whenever you are ready.',
        'Click the {thing} button to {action}.',
        'Your {item} has been {state}.',
        'I found {count} new {items} in your {place}.',
        'Please wait a moment while I {task}.',
        'Let me know if you need help with {topic}.',
        'It looks like you are writing a {doc}.',
        'Do you want to save your changes before you close the {doc}?',
        'My name is {name}, and I will be your guide today.',
        'Shall I read the next {part} aloud?',
        'The {item} is ready, so you can {action} now.',
        'Sorry, I could not find the {item} you asked for.',
        'Remember to {chore} before {when}.',
        'Here is a quick tip about {topic}.',
        'Thank you for {doing}, that was very helpful.',
        'We will start with a short lesson about {topic}.',
        'Goodbye for now, and have a {adj} {daypart}.',
        'Your meeting with {person} starts in {count} minutes.',
        'Today will be {weather} with a light breeze in the {daypart}.',
        'Press the space bar when you want me to {action}.',
        'I think you will enjoy this {adj} {story} about {topic}.',
        'Did you know that you can {action} with a single click?',
        'Are you sure you want to delete the {item}?',
        'Great job, you finished the {part} in record time.',
        'Let us take a closer look at the {thing} together.',
        'If you get stuck, just ask me about {topic}.',
        'I will hide for a while, so call me if you need me.',
        'You have {count} unread messages from {person}.',
        'Would you like to hear a {adj} {story} before you go?',
        'Move the mouse over the {thing} to see what it does.',
        'The download is complete, and the {item} is on your desktop.',
        'Please type your question in the box and press enter.',
        'That is a {adj} question, let me think about it.',
        'I am checking the {place} for new {items} right now.',
        'Watch closely while I show you how to {action}.',
        'Your {item} was saved in the {place} folder.',
        'Oops, something went wrong, so let us try that again.',
    ]
    slots = {
        'name': ['Merlin', 'Genie', 'Peedy', 'Robby', 'friend', 'Alex', 'Jordan', 'Sam', 'Mary', 'Mike'],
        'daypart': ['morning', 'afternoon', 'evening'],
        'task': ['check your mail', 'read this page', 'open the calendar', 'search the web', 'print the letter',
                 'find that file', 'play some music', 'set a reminder', 'tidy up the desktop', 'look up the weather',
                 'start the tutorial', 'connect to the internet'],
        'thing': ['red', 'green', 'next', 'back', 'start', 'help', 'settings', 'options', 'speaker', 'question mark'],
        'action': ['continue', 'go back', 'start over', 'hear it again', 'open the menu', 'change the voice',
                   'stop the music', 'move me somewhere else', 'see more choices', 'print the page'],
        'item': ['letter', 'document', 'picture', 'song', 'report', 'message', 'file', 'spreadsheet', 'game',
                 'drawing'],
        'state': ['saved', 'printed', 'sent', 'deleted', 'updated', 'copied', 'moved to the archive'],
        'count': ['two', 'three', 'four', 'five', 'seven', 'ten', 'twelve', 'several', 'a few'],
        'items': ['messages', 'pictures', 'updates', 'songs', 'reminders', 'files', 'games', 'stories'],
        'place': ['inbox', 'documents', 'downloads', 'music', 'pictures', 'shared'],
        'topic': ['spelling', 'the calendar', 'your files', 'the internet', 'printing', 'fractions', 'the planets',
                  'cooking', 'music', 'typing', 'geography', 'saving your work'],
        'doc': ['letter', 'report', 'story', 'poem', 'shopping list', 'thank you note', 'resume'],
        'part': ['page', 'chapter', 'paragraph', 'lesson', 'exercise', 'level'],
        'chore': ['save your work', 'water the plants', 'call your mother', 'feed the cat', 'back up your files',
                  'take a short break'],
        'when': ['you leave', 'lunch', 'the meeting', 'tonight', 'the weekend', 'you shut down the computer'],
        'doing': ['waiting', 'your patience', 'listening', 'reading along', 'trying that', 'your answer'],
        'adj': ['wonderful', 'quiet', 'lovely', 'funny', 'short', 'clever', 'strange', 'happy', 'gentle'],
        'person': ['your teacher', 'the team', 'Doctor Lee', 'your manager', 'Grandma', 'the help desk'],
        'weather': ['sunny', 'cloudy', 'rainy', 'windy', 'cool and bright', 'warm and humid'],
        'story': ['story', 'riddle', 'joke', 'poem', 'fact', 'fairy tale'],
    }
    return tpl, slots


def agent_sentences(n: Optional[int] = None, seed: int = 0) -> List[str]:
    """Original assistant-style sentences generated from templates (deterministic for a seed).
    Without ``n`` every distinct filled template is returned (several thousand)."""
    tpl, slots = _agent_templates()
    rng = random.Random(seed)
    out: List[str] = []
    seen = set()
    for t in tpl:
        keys = re.findall(r'\{(\w+)\}', t)
        combos = 1
        for k in keys:
            combos *= len(slots[k])
        want = min(combos, 160)
        tries = 0
        made = 0
        while made < want and tries < want * 6:
            tries += 1
            fill = {k: rng.choice(slots[k]) for k in keys}
            s = t.format(**fill)
            s = s[0].upper() + s[1:]
            if s not in seen:
                seen.add(s)
                out.append(s)
                made += 1
    rng.shuffle(out)
    return out[:n] if n else out


def _split_sentences(text: str) -> List[str]:
    text = re.sub(r'\s+', ' ', text)
    return [s.strip() for s in _SENT_SPLIT.split(text) if s.strip()]


def readable(s: str, min_words: int = 5, max_words: int = 14) -> bool:
    """True for a sentence that is easy to read aloud exactly: ``min_words``..``max_words``
    words, letters and simple punctuation only (no digits, abbreviations, brackets or symbols),
    starting with a capital and ending with . ? or !"""
    if not _READABLE.fullmatch(s) or '  ' in s:
        return False
    w = s.split()
    if not min_words <= len(w) <= max_words:
        return False
    if any(len(x.strip(",;:.?!'")) == 1 and x.strip(",;:.?!'") not in ('a', 'I', 'A') for x in w):
        return False
    return not re.search(r"\b[A-Z]{2,}\b", s)


def code_like(s: str) -> bool:
    """True for a sentence that reads like programming documentation ("Return true if the object is
    any kind of function or method."): it opens with a docstring verb (:data:`CODE_OPENERS`) or uses
    a programming word (:data:`CODE_WORDS`), or a word in camelCase or with an underscore. Such
    sentences still weigh the unit usage, but nobody is asked to read them aloud."""
    words = re.findall(r"[A-Za-z_]+", s)
    if not words:
        return False
    if words[0].lower() in CODE_OPENERS:
        return True
    for w in words:
        if '_' in w or re.search(r'[a-z][A-Z]', w) or w.lower() in CODE_WORDS:
            return True
    return False


#: bump when :func:`_harvest` changes what it returns (old cache files are then ignored)
_HARVEST_VERSION = 1
#: harvested sentence lists of this process: {cache key: sentences}
_HARVEST_MEMO: Dict[str, List[str]] = {}


def _docs_dir() -> str:
    return os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'docs')


def _harvest_key(max_sentences: int, sources: Sequence[str], seed: int, min_words: int, max_words: int) -> str:
    """What a harvest depends on: the arguments, the Python installation (version, library folder and
    its time stamps) and, for 'docs', the name, size and time of every manual page."""
    parts: List[Any] = [_HARVEST_VERSION, int(max_sentences), sorted(set(sources)), int(seed), int(min_words),
                        int(max_words)]
    if 'python' in sources:
        lib = os.path.dirname(os.__file__)
        parts.append([sys.version, lib])
        for p in (lib, os.__file__):
            try:
                parts.append(os.stat(p).st_mtime_ns)
            except OSError:
                parts.append(None)
    if 'docs' in sources:
        files = []
        for root, dirs, names in os.walk(_docs_dir()):
            dirs.sort()
            for fn in sorted(names):
                if fn.endswith('.md'):
                    try:
                        st = os.stat(os.path.join(root, fn))
                    except OSError:
                        continue
                    files.append([os.path.relpath(os.path.join(root, fn), _docs_dir()), st.st_size, st.st_mtime_ns])
        parts.append(files)
    return hashlib.sha1(json.dumps(parts, ensure_ascii=True).encode()).hexdigest()[:20]


def harvest_sentences(max_sentences: int = 4000, sources: Sequence[str] = ('python', 'docs'), seed: int = 5,
                      min_words: int = 4, max_words: int = 22, cache: bool = True) -> List[str]:
    """Sentences harvested from text already on this computer: docstrings of the Python standard
    library ('python') and VoiceForge's own documentation ('docs'). Deterministic for a seed;
    nothing is downloaded and nothing harvested is stored in the package.

    Reading the library takes a few seconds, so the result is kept for the process and in
    ``<work folder>/adapt_cache`` (``cache``), keyed by the arguments and the time stamps of the
    library and the manual (:func:`_harvest_key`): a new Python or an edited manual page harvests
    again."""
    if not cache:
        return _harvest(max_sentences, sources, seed, min_words, max_words)
    key = _harvest_key(max_sentences, sources, seed, min_words, max_words)
    if key in _HARVEST_MEMO:
        return list(_HARVEST_MEMO[key])
    path = _cache_path('harvest_%s.json.gz' % key)
    if path and os.path.isfile(path):
        try:
            with gzip.open(path, 'rt', encoding='utf-8') as f:
                d = json.load(f)
            if d.get('format') == 'voiceforge.harvest/1' and d.get('key') == key and isinstance(d.get('sentences'), list):
                _HARVEST_MEMO[key] = [str(s) for s in d['sentences']]
                return list(_HARVEST_MEMO[key])
        except (OSError, ValueError, EOFError) as e:
            log.debug('harvest cache unreadable: %s', e)
    out = _harvest(max_sentences, sources, seed, min_words, max_words)
    _HARVEST_MEMO[key] = list(out)
    if path:
        try:
            with gzip.open(path, 'wt', encoding='utf-8') as f:
                json.dump({'format': 'voiceforge.harvest/1', 'key': key, 'sentences': out}, f)
        except OSError as e:
            log.debug('harvest cache not written: %s', e)
    return out


def _harvest(max_sentences: int, sources: Sequence[str], seed: int, min_words: int, max_words: int) -> List[str]:
    """:func:`harvest_sentences` without the cache."""
    out: List[str] = []

    def add(text: str) -> None:
        for s in _split_sentences(text):
            if readable(s, min_words, max_words):
                out.append(s)
    if 'python' in sources:
        lib = os.path.dirname(os.__file__)
        skip = {'site-packages', 'test', 'tests', 'idlelib', '__pycache__', 'lib2to3', 'tkinter', 'encodings',
                'turtledemo', 'ensurepip'}
        for root, dirs, files in os.walk(lib):
            dirs[:] = sorted(d for d in dirs if d not in skip)
            for fn in sorted(files):
                if not fn.endswith('.py'):
                    continue
                try:
                    with open(os.path.join(root, fn), encoding='utf-8') as f:
                        tree = ast.parse(f.read())
                except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
                    continue
                for node in ast.walk(tree):
                    if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                        d = ast.get_docstring(node)
                        if d:
                            add(d)
    if 'docs' in sources:
        for d in (_docs_dir(),):
            for root, dirs, files in os.walk(d):
                dirs.sort()
                for fn in sorted(files):
                    if fn.endswith('.md'):
                        try:
                            with open(os.path.join(root, fn), encoding='utf-8', errors='replace') as f:
                                txt = f.read()
                        except OSError:
                            continue
                        txt = re.sub(r'`[^`]*`|\*\*|\[[^\]]*\]\([^)]*\)|^#.*$|^\s*[|*-].*$', ' ', txt, flags=re.M)
                        add(txt)
    seen = set()
    uniq = []
    for s in out:
        if s not in seen:
            seen.add(s)
            uniq.append(s)
    random.Random(seed).shuffle(uniq)
    return uniq[:max_sentences]


def corpus(n: int = 3000, seed: int = 0, sources: Sequence[str] = ('agent', 'python'),
           agent_share: float = 0.5) -> List[Tuple[str, str]]:
    """The usage corpus: [(sentence, source)] with ``agent_share`` of the sentences generated
    (:func:`agent_sentences`, source 'agent') and the rest harvested (:func:`harvest_sentences`,
    source 'harvest'). Deterministic for a seed and a Python installation.

    VoiceForge's own docs ('docs') are not harvested by default any more: they change as
    VoiceForge is edited, and with them the usage table, the chosen prompts and the coverage
    figures (seen in review: a script's held-out figure moved by 2-3 points between two runs on
    one afternoon). They are used only to top up when the Python library has too little to give
    (a frozen build without the library's sources)."""
    n_agent = int(round(n * agent_share)) if 'agent' in sources else 0
    ag = agent_sentences(seed=seed)[:n_agent] if n_agent else []
    hv_src = [s for s in sources if s in ('python', 'docs')]
    hv = harvest_sentences(max_sentences=n - len(ag), sources=hv_src) if hv_src else []
    if 'python' in hv_src and 'docs' not in hv_src and len(hv) < (n - len(ag)) // 2:
        seen = set(hv)
        hv += [s for s in harvest_sentences(max_sentences=n - len(ag) - len(hv), sources=('docs',)) if s not in seen]
    items = [(s, 'agent') for s in ag] + [(s, 'harvest') for s in hv]
    if len(items) < n and 'agent' in sources:              # little to harvest: fill with generated ones
        extra = agent_sentences(seed=seed)[n_agent:n_agent + n - len(items)]
        items += [(s, 'agent') for s in extra]
    random.Random(seed + 1).shuffle(items)
    return items[:n]


# =============================================================================================
# unit lists of sentences
# =============================================================================================
def tree_key(voice: Any) -> str:
    """Hash of what decides which units a text uses: the voice's PhoneFile, TreeImage and
    AltUnits streams (Mary and Mike share it; any voice designed from one of them keeps it)."""
    st = voice.streams()
    h = hashlib.sha1()
    for k in ('PhoneFile', 'TreeImage', 'AltUnits'):
        h.update(k.encode())
        h.update(st.get(k, b''))
    return h.hexdigest()[:20]


def _engine_ok() -> bool:
    try:
        from ..engines import sapi4
        return bool(sapi4.available())
    except Exception:
        return False


def _check_cancel(cancel: Any) -> None:
    if cancel is None:
        return
    stop = cancel.is_set() if hasattr(cancel, 'is_set') else cancel()
    if stop:
        from .encoder import AdaptCancelled
        raise AdaptCancelled('cancelled by the user')


Units = List[Tuple[str, int]]


def _engine_batches(voice: Any, texts: Sequence[str], batch: int, threads: int,
                    progress: Optional[Callable[[float, Optional[str]], Any]], cancel: Any) -> List[Optional[Units]]:
    """Exact unit lists from engine renders, ``batch`` sentences per render with a bookmark before
    each; a batch whose bookmarks do not come back is rendered one sentence at a time."""
    from ..engines import sapi4
    from .. import paths
    import shutil
    import tempfile
    from concurrent.futures import ThreadPoolExecutor
    root = paths.ansi_scratch_root('adapt')
    work = tempfile.mkdtemp(prefix='s', dir=root) if root else None
    target: Any = voice
    try:
        if work:
            kept = {a: getattr(voice, a) for a in ('source_path', 'removed_paths') if hasattr(voice, a)}
            try:
                vce = os.path.join(work, 'voice.vce')
                voice.save(vce, cfg_path=False)
                target = vce
            finally:
                for a, val in kept.items():
                    setattr(voice, a, val)

        def run(chunk: Sequence[str]) -> List[Optional[Units]]:
            text = ' '.join('\\Mrk=%d\\ %s' % (i + 1, t) for i, t in enumerate(chunk))
            try:
                r = sapi4.render_voice_file(target, text, dump_segments=True, events=True)
            except EngineError as e:
                if len(chunk) == 1:
                    log.warning('the engine could not render %r: %s', chunk[0], e)
                    return [None]
                return [x for t in chunk for x in run([t])]
            marks = sorted((int(b['mark']), int(b['sample'])) for b in sapi4.bookmarks(r))
            segs = r.segments.segments if r.segments else []
            if [m for m, _ in marks] != list(range(1, len(chunk) + 1)):
                if len(chunk) == 1:
                    return [[(s.name, int(s.unit)) for s in segs if s.unit > 0]]
                return [x for t in chunk for x in run([t])]
            starts = [smp for _, smp in marks] + [10 ** 12]
            out: List[Units] = [[] for _ in chunk]
            k = 0
            for s in segs:
                while k + 1 < len(chunk) and s.offset >= starts[k + 1]:
                    k += 1
                if s.unit > 0 and s.offset >= starts[0]:
                    out[k].append((s.name, int(s.unit)))
            return out
        chunks = [list(texts[i:i + batch]) for i in range(0, len(texts), batch)]
        res: List[Optional[Units]] = []
        done = 0
        with ThreadPoolExecutor(max_workers=max(1, threads)) as ex:
            futs = [ex.submit(run, c) for c in chunks]
            try:
                for fu in futs:
                    _check_cancel(cancel)
                    res += fu.result()
                    done += 1
                    if progress is not None:
                        progress(done / len(chunks), 'rendering the corpus: %d of %d batches' % (done, len(chunks)))
            except BaseException:
                for fu in futs:                 # cancel: do not start the renders still waiting
                    fu.cancel()
                raise
        return res
    finally:
        if work:
            shutil.rmtree(work, ignore_errors=True)


def _python_units(voice: Any, texts: Sequence[str],
                  progress: Optional[Callable[[float, Optional[str]], Any]], cancel: Any) -> List[Optional[Units]]:
    """Approximate unit lists from the offline front end and the CART lookup (no engine)."""
    from . import frontend, prosody
    out: List[Optional[Units]] = []
    for i, t in enumerate(texts):
        if i % 50 == 0:
            _check_cancel(cancel)
            if progress is not None:
                progress(i / max(1, len(texts)), 'analysing the corpus: %d of %d' % (i, len(texts)))
        try:
            segs = prosody.plan(voice, frontend.text_to_phones(t))
            out.append([(s.name, int(s.unit)) for s in segs if s.unit > 0])
        except Exception as e:                 # an odd sentence the offline path cannot plan
            log.debug('offline unit list failed for %r: %s', t, e)
            out.append(None)
    return out


#: sentences per engine render: the unit lists do not depend on it (checked on 600 corpus sentences:
#: 40 and 80 per render give identical lists), and fewer, longer renders start fewer processes
ENGINE_BATCH = 80


def engine_threads() -> int:
    """How many engine renders run at once: half the processors, 2 to 8 (each is its own
    ``sapi4render`` process; 8 instead of 4 took the 3000-sentence corpus from about 21 s to 12 s)."""
    return min(8, max(2, (os.cpu_count() or 4) // 2))


def prompt_units(voice: Any, texts: Sequence[str], engine: str = 'auto', batch: int = ENGINE_BATCH,
                 threads: Optional[int] = None,
                 progress: Optional[Callable[[float, Optional[str]], Any]] = None,
                 cancel: Any = None) -> Tuple[List[Optional[Units]], bool]:
    """The unit list [(phone, unit)] of every text (silences left out) and whether it is exact.

    ``engine``: 'engine' (the original engine's segment dump; exact), 'python' (offline front end;
    approximate) or 'auto' (the engine when available). None marks a text that could not be
    rendered. ``batch`` sentences go into one engine render, ``threads`` renders run at once
    (default :func:`engine_threads`)."""
    if engine not in ('auto', 'engine', 'python'):
        raise ValidationError("engine must be 'auto', 'engine' or 'python'")
    use_engine = engine == 'engine' or (engine == 'auto' and _engine_ok())
    if use_engine:
        return _engine_batches(voice, texts, max(1, int(batch)), int(threads or engine_threads()), progress,
                               cancel), True
    return _python_units(voice, texts, progress, cancel), False


# =============================================================================================
# usage statistics
# =============================================================================================
@dataclass
class UnitUsage:
    """Unit usage over a corpus: ``counts[unit]`` = weighted occurrences, ``sentences`` the corpus
    sentences with their source and unit list, ``exact`` whether the lists come from the engine."""
    tree: str
    exact: bool
    counts: Dict[int, float]
    phones: Dict[int, str]
    sentences: List[Dict[str, Any]]
    weights: Dict[str, float] = field(default_factory=dict)

    @property
    def total(self) -> float:
        return float(sum(self.counts.values()))

    def top(self, k: int = 20) -> List[Tuple[int, str, float]]:
        """The ``k`` most used units: (unit, phone, share of all unit occurrences)."""
        tot = self.total or 1.0
        return [(u, self.phones.get(u, ''), c / tot) for u, c in sorted(self.counts.items(), key=lambda kv: -kv[1])[:k]]

    def to_dict(self) -> Dict[str, Any]:
        return {'format': 'voiceforge.unit_usage/1', 'tree': self.tree, 'exact': self.exact,
                'counts': {str(k): v for k, v in self.counts.items()}, 'phones': {str(k): v for k, v in self.phones.items()},
                'sentences': self.sentences, 'weights': self.weights}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> 'UnitUsage':
        return cls(d['tree'], bool(d['exact']), {int(k): float(v) for k, v in d['counts'].items()},
                   {int(k): v for k, v in d['phones'].items()}, list(d['sentences']), dict(d.get('weights') or {}))


def _cache_path(name: str) -> Optional[str]:
    try:
        from .. import paths
        d = os.path.join(paths.work_dir(), 'adapt_cache')
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, name)
    except Exception:
        return None


def unit_usage(voice: Any, sentences: Optional[Sequence[Any]] = None, engine: str = 'auto', corpus_size: int = 3000,
               source_weights: Optional[Dict[str, float]] = None, cache: bool = True,
               progress: Optional[Callable[[float, Optional[str]], Any]] = None, cancel: Any = None) -> UnitUsage:
    """Unit usage of ``voice`` over a corpus (default :func:`corpus` of ``corpus_size``
    sentences; or ``sentences`` = [text] / [(text, source)]). Each source's occurrences are
    weighted so that it contributes ``source_weights[source]`` of the total (default: generated
    assistant sentences and harvested sentences half each). Cached per tree, corpus and path in
    ``<work folder>/adapt_cache`` (``cache``)."""
    items = [(s, 'user') if isinstance(s, str) else (str(s[0]), str(s[1])) for s in sentences] if sentences is not None \
        else corpus(corpus_size)
    use_engine = engine == 'engine' or (engine == 'auto' and _engine_ok())
    tk = tree_key(voice)
    ck = hashlib.sha1(json.dumps([tk, use_engine, items], ensure_ascii=True).encode()).hexdigest()[:20]
    path = _cache_path('usage_%s.json.gz' % ck) if cache else None
    if path and os.path.isfile(path):
        try:
            with gzip.open(path, 'rt', encoding='utf-8') as f:
                u = UnitUsage.from_dict(json.load(f))
            log.info('unit usage from cache %s', path)
            if source_weights is None or u.weights == _weights(u.sentences, source_weights):
                return u
        except (OSError, ValueError, KeyError) as e:
            log.debug('usage cache unreadable: %s', e)
    lists, exact = prompt_units(voice, [t for t, _ in items], engine='engine' if use_engine else 'python',
                                progress=progress, cancel=cancel)
    sents = [{'text': t, 'source': src, 'units': [u for _, u in ul], 'phones': [p for p, _ in ul]}
             for (t, src), ul in zip(items, lists) if ul]
    w = _weights(sents, source_weights)
    counts: Dict[int, float] = {}
    phones: Dict[int, str] = {}
    for s in sents:
        ws = w.get(s['source'], 1.0)
        for p, u in zip(s['phones'], s['units']):
            counts[u] = counts.get(u, 0.0) + ws
            phones.setdefault(u, p)
    usage = UnitUsage(tk, exact, counts, phones, sents, w)
    if path:
        try:
            with gzip.open(path, 'wt', encoding='utf-8') as f:
                json.dump(usage.to_dict(), f)
        except OSError as e:
            log.debug('usage cache not written: %s', e)
    return usage


def _weights(sents: Sequence[Dict[str, Any]], source_weights: Optional[Dict[str, float]]) -> Dict[str, float]:
    """Per-occurrence weight of each source so that the sources contribute the requested shares."""
    tok: Dict[str, int] = {}
    for s in sents:
        tok[s['source']] = tok.get(s['source'], 0) + len(s['units'])
    if not tok:
        return {}
    share = dict(source_weights or {k: 1.0 for k in tok})
    tot_share = sum(share.get(k, 0.0) for k in tok) or 1.0
    total = sum(tok.values())
    return {k: (share.get(k, 0.0) / tot_share) * total / max(n, 1) for k, n in tok.items()}


# =============================================================================================
# the script
# =============================================================================================
@dataclass
class Prompt:
    """One prompt: its text, the engine's units for it in order, the phones, the units it adds to
    the script (first time covered) and the usage share those carry."""
    text: str
    units: List[int]
    phones: List[str]
    new_units: List[int] = field(default_factory=list)
    gain: float = 0.0


@dataclass
class Script:
    """A guided recording script for one tree (``tree`` = :func:`tree_key` of the voice)."""
    voice: str
    tree: str
    exact: bool
    prompts: List[Prompt]
    coverage: Dict[str, float] = field(default_factory=dict)

    def texts(self) -> List[str]:
        return [p.text for p in self.prompts]

    def units(self) -> List[int]:
        out: List[int] = []
        seen = set()
        for p in self.prompts:
            for u in p.units:
                if u not in seen:
                    seen.add(u)
                    out.append(u)
        return out

    def to_dict(self) -> Dict[str, Any]:
        return {'format': 'voiceforge.adapt_script/1', 'voice': self.voice, 'tree': self.tree, 'exact': self.exact,
                'prompts': [asdict(p) for p in self.prompts], 'coverage': self.coverage}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> 'Script':
        if d.get('format') != 'voiceforge.adapt_script/1':
            raise ValidationError('not a VoiceForge adaptation script (format %r)' % d.get('format'))
        return cls(d['voice'], d['tree'], bool(d['exact']), [Prompt(**p) for p in d['prompts']], dict(d.get('coverage') or {}))

    def text(self) -> str:
        """The prompts as numbered lines, ready to print or show."""
        return '\n'.join('%2d. %s' % (i + 1, p.text) for i, p in enumerate(self.prompts))


def coverage(units: Iterable[int], usage: UnitUsage, sentences: Optional[Sequence[Dict[str, Any]]] = None) -> Dict[str, float]:
    """How much of typical text the units cover: 'token' = the usage-weighted share of unit
    occurrences (in ``sentences``, default the whole usage corpus) whose unit is among ``units``;
    'types' = the share of distinct used units; 'units' = their number."""
    cov = set(units)
    sents = usage.sentences if sentences is None else sentences
    w = usage.weights or {}
    tot = hit = 0.0
    types = set()
    for s in sents:
        ws = w.get(s['source'], 1.0)
        for u in s['units']:
            tot += ws
            types.add(u)
            if u in cov:
                hit += ws
    return {'token': hit / tot if tot else 0.0, 'types': len(types & cov) / max(1, len(types)),
            'units': float(len(cov))}


def make_script(voice: Any, n: int = 20, usage: Optional[UnitUsage] = None, candidates: Optional[Sequence[str]] = None,
                min_words: int = 5, max_words: int = 14, engine: str = 'auto', corpus_size: int = 3000,
                holdout: float = 0.2, second_weight: float = 0.35, seed: int = 0, random_draws: int = 50,
                progress: Optional[Callable[[float, Optional[str]], Any]] = None, cancel: Any = None,
                prompt_sources: Optional[Sequence[str]] = PROMPT_SOURCES) -> Script:
    """Choose ``n`` prompts that cover the units typical MS Agent text uses most (module doc).

    ``usage``: a :func:`unit_usage` table (default: computed for ``voice`` over :func:`corpus`).
    ``candidates``: prompt texts to choose from (default: the readable corpus sentences outside the
    ``holdout`` share kept for measuring, from the sources in ``prompt_sources``: by default only
    the generated assistant sentences, because harvested text is mostly programming documentation
    ("Return true if the object is ...") that nobody should have to read aloud; harvested
    sentences still weigh the usage. ``None``: every source). The greedy step score is
    sum over the sentence's distinct units of usage x (1 for a new unit, ``second_weight`` for a
    unit covered once) divided by (units in the sentence + 10). The script's ``coverage`` has the
    usage-weighted share of unit occurrences covered on the corpus ('token') and on the held-out
    sentences ('heldout_token'), and the distinct units covered."""
    if not 1 <= int(n) <= 500:
        raise ValidationError('n must be between 1 and 500 prompts')
    if usage is None:
        usage = unit_usage(voice, engine=engine, corpus_size=corpus_size, progress=progress, cancel=cancel)
    tk = tree_key(voice)
    if usage.tree != tk:
        raise ValidationError('the usage table was made for another voice tree; compute it for this voice')
    rng = random.Random(seed)
    sents = list(usage.sentences)
    order = list(range(len(sents)))
    rng.shuffle(order)
    n_hold = int(len(sents) * holdout) if candidates is None else 0
    hold = [sents[i] for i in order[:n_hold]]
    pool_s = [sents[i] for i in order[n_hold:]]
    if candidates is not None:
        lists, exact = prompt_units(voice, list(candidates), engine='engine' if usage.exact else 'python',
                                    cancel=cancel)
        pool = [{'text': t, 'units': [u for _, u in ul], 'phones': [p for p, _ in ul]}
                for t, ul in zip(candidates, lists) if ul]
    else:
        pool = [s for s in pool_s if readable(s['text'], min_words, max_words)]
        # harvested text never becomes a prompt when it reads like programming documentation
        pool = [s for s in pool if s.get('source', 'user') in ('agent', 'user') or not code_like(s['text'])]
        if prompt_sources is not None:
            mine = [s for s in pool if s.get('source', 'user') in prompt_sources]
            if not mine and pool:
                log.warning('the corpus has no %s sentences; choosing the prompts from the others'
                            % ' or '.join(prompt_sources))
            pool = mine or pool                       # a corpus without those sources: use what there is
    if not pool:
        raise ValidationError('no candidate sentences to choose prompts from')
    # the greedy weights come from the sentences outside the hold-out only, so that the held-out
    # coverage is measured on text the choice has not seen (with the whole corpus' counts the
    # held-out figure read about 1.5 points too high)
    cnt = _counts(pool_s, usage.weights) if hold else usage.counts
    tot = float(sum(cnt.values())) or 1.0
    covered: Dict[int, int] = {}
    chosen: List[Prompt] = []
    used = set()
    for step in range(min(int(n), len(pool))):
        _check_cancel(cancel)
        best, best_sc, best_new = -1, -1.0, []
        for i, s in enumerate(pool):
            if i in used:
                continue
            g = 0.0
            for u in set(s['units']):
                c = covered.get(u, 0)
                g += cnt.get(u, 0.0) * (1.0 if c == 0 else (second_weight if c == 1 else 0.0))
            sc = g / (len(s['units']) + 10.0)
            if sc > best_sc:
                best, best_sc = i, sc
        if best < 0:
            break
        s = pool[best]
        used.add(best)
        new = [u for u in dict.fromkeys(s['units']) if u not in covered]
        gain = sum(cnt.get(u, 0.0) for u in new) / tot
        for u in set(s['units']):
            covered[u] = covered.get(u, 0) + 1
        chosen.append(Prompt(s['text'], list(s['units']), list(s['phones']), new, round(gain, 5)))
        if progress is not None and step % 5 == 0:
            progress(step / max(1, n), 'choosing prompts: %d of %d' % (step, n))
    units = [u for p in chosen for u in p.units]
    cov = coverage(units, usage)
    cov_h = coverage(units, usage, hold) if hold else {}
    # held-out sentences not generated from the same templates as most prompts: the fairer test
    hold_o = [h for h in hold if h.get('source') != 'agent']
    cov_o = coverage(units, usage, hold_o) if hold_o else {}
    out = {'token': cov['token'], 'types': cov['types'], 'units': cov['units'],
           'heldout_token': cov_h.get('token', float('nan')), 'heldout_sentences': float(len(hold)),
           'heldout_other_token': cov_o.get('token', float('nan')), 'heldout_other_sentences': float(len(hold_o)),
           'corpus_sentences': float(len(sents)), 'prompt_words': float(sum(len(p.text.split()) for p in chosen))}
    if hold and chosen:
        # the same number of readable prompts drawn at random, on the same held-out sentences: the
        # baseline the guided choice has to beat (seeded, so the figures are reproducible)
        base = _random_baseline(pool, len(chosen), usage, hold, draws=random_draws, seed=seed)
        out.update(heldout_random_mean=base[0], heldout_random_p95=base[1])
        if hold_o:
            base = _random_baseline(pool, len(chosen), usage, hold_o, draws=random_draws, seed=seed)
            out.update(heldout_other_random_mean=base[0], heldout_other_random_p95=base[1])
    out['corpus_id'] = _corpus_id(sents)
    name = getattr(voice, 'name', '') or ''
    return Script(name, tk, usage.exact, chosen,
                  {k: (round(v, 4) if isinstance(v, float) else v) for k, v in out.items()})


def _counts(sents: Sequence[Dict[str, Any]], weights: Optional[Dict[str, float]]) -> Dict[int, float]:
    """Usage-weighted unit occurrences in ``sents``."""
    w = weights or {}
    out: Dict[int, float] = {}
    for s in sents:
        ws = w.get(s.get('source', 'user'), 1.0)
        for u in s['units']:
            out[u] = out.get(u, 0.0) + ws
    return out


def _random_baseline(pool: Sequence[Dict[str, Any]], n: int, usage: UnitUsage, sents: Sequence[Dict[str, Any]],
                     draws: int = 50, seed: int = 0) -> Tuple[float, float]:
    """Mean and 95th percentile of the coverage of ``sents`` by ``n`` prompts drawn at random from
    ``pool`` (``draws`` draws, seeded)."""
    if draws <= 0 or not pool:
        return float('nan'), float('nan')
    rng = random.Random(seed + 7919)
    k = min(int(n), len(pool))
    vals = [coverage([u for s in rng.sample(list(pool), k) for u in s['units']], usage, sents)['token']
            for _ in range(int(draws))]
    return float(np.mean(vals)), float(np.percentile(vals, 95))


def _corpus_id(sents: Sequence[Dict[str, Any]]) -> str:
    """Short hash of the corpus sentences (the harvested part follows the Python library and
    VoiceForge's docs on this computer, so two scripts are comparable only with the same id)."""
    h = hashlib.sha1()
    for s in sents:
        h.update(s['text'].encode('utf-8', 'replace'))
        h.update(b'\x00')
    return h.hexdigest()[:12]


def save_script(script: Script, path: str) -> str:
    """Write a script as JSON (UTF-8); returns the path."""
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(script.to_dict(), f, indent=1)
    return path


def load_script(path: str) -> Script:
    """Read a script written by :func:`save_script`."""
    with open(path, encoding='utf-8') as f:
        return Script.from_dict(json.load(f))
