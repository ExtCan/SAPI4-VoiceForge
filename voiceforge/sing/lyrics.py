"""Lyrics: text -> words -> phones -> syllables -> one syllable per note (ARCHITECTURE.md section 13).

Phones come from the Microsoft engine's own front end when it is available (``sapi4render
--dump-segments`` on stock Sam: the records are voice-independent and each word starts with a
``\\Wrd=<offset>\\`` control record - a byte offset into the UTF-16 text, i.e. twice the character
index - so every phone is tied to the text word it came from),
otherwise from the offline front end :func:`voiceforge.ms.frontend.text_to_phones`. Phones are
PhoneFile names with stress digits (``T W IH1 NG K AH0 L``). The offline front end reads data built
on first run from the user's own engine (:mod:`voiceforge.firstrun`); until then the offline path
raises :class:`voiceforge.errors.FormatError` with :data:`voiceforge.firstrun.MISSING_HINT`.

Syllables (:func:`syllabify`) use the maximal-onset principle: every vowel is a nucleus, word-initial
consonants are the first onset, word-final consonants the last coda, and the consonants between two
vowels go to the second syllable as far as they form an English onset (:data:`ONSETS`), the rest to
the first one's coda (``T W IH1 NG | K AH0 L``).

Text conventions understood by :func:`assign_lyrics`:

* words are separated by spaces; punctuation is ignored for the alignment;
* a hyphen inside a word (``twin-kle``) only sets the display labels of its syllables;
* ``_`` (or ``~``) as its own word holds the previous syllable over the next note (melisma);
* ``%`` as its own word leaves the next note silent (a rest).

Only the user's own text is used: the melody library never carries lyrics.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, List, Optional, Sequence, Tuple

from ..errors import EngineError, FormatError, VoiceForgeError
from .melody import Melody, Note

log = logging.getLogger('voiceforge.sing.lyrics')

__all__ = ['Syllable', 'LyricWord', 'syllabify', 'split_syllable', 'is_vowel', 'word_phones', 'lyric_words',
           'assign_lyrics', 'syllable_labels', 'ONSETS', 'MELISMA_MARKS', 'SKIP_MARK', 'OVERFLOW', 'UNDERFLOW',
           'PARAM_HELP']

VOWELS = frozenset('AA AE AH AO AW AY EH ER EY IH IY OW OY UH UW AX'.split())
#: legal English syllable onsets of two or three consonants (any single consonant but NG is legal)
ONSETS = frozenset(tuple(s.split()) for s in (
    'P L', 'P R', 'B L', 'B R', 'T R', 'D R', 'K L', 'K R', 'G L', 'G R', 'F L', 'F R', 'TH R', 'SH R',
    'S P', 'S T', 'S K', 'S M', 'S N', 'S L', 'S W', 'S F',
    'T W', 'D W', 'K W', 'G W', 'TH W',
    'P Y', 'B Y', 'K Y', 'G Y', 'M Y', 'F Y', 'V Y', 'HH Y',
    'S P L', 'S P R', 'S T R', 'S K R', 'S K W', 'S K L', 'S P Y', 'S K Y'))
#: text tokens that hold the previous syllable over the next note
MELISMA_MARKS = ('_', '~')
#: text token that leaves the next note silent
SKIP_MARK = '%'
#: choices for ``overflow`` (more syllables than notes)
OVERFLOW = ('repeat', 'squeeze', 'drop')
#: choices for ``underflow`` (more notes than syllables)
UNDERFLOW = ('stop', 'rest', 'melisma', 'repeat', 'vowel')
#: one-line help per assign_lyrics parameter (the GUI builds tooltips from it)
PARAM_HELP = {
    'text': 'The words to sing. One syllable per note; "_" holds the previous syllable over the next note, '
            '"%" leaves a note silent, "twin-kle" sets how a word is split for display.',
    'overflow': 'More syllables than notes: repeat = play the melody again, squeeze = split the last note, '
                'drop = leave the extra words out.',
    'underflow': 'More notes than syllables: stop = end the song with the words, rest = keep the notes silent, '
                 'melisma = hold the last syllable, repeat = sing the words again, vowel = sing "ah".',
    'phones_source': 'Where pronunciations come from: auto (the original Microsoft engine when available), '
                     'engine, or python (VoiceForge\'s offline front end).',
}
_SONORANTS = ('M', 'N', 'NG', 'L', 'R', 'ER', 'W', 'Y')


def is_vowel(phone: str) -> bool:
    """True for a vowel phone with or without stress digit (``AA1``, ``AH0``, ``ER``)."""
    return phone.rstrip('012') in VOWELS


@dataclass
class Syllable:
    """One syllable: ``onset`` consonants, ``nucleus`` (normally one vowel), ``coda`` consonants."""
    onset: List[str] = field(default_factory=list)
    nucleus: List[str] = field(default_factory=list)
    coda: List[str] = field(default_factory=list)

    @property
    def phones(self) -> List[str]:
        return list(self.onset) + list(self.nucleus) + list(self.coda)

    @property
    def vowel(self) -> Optional[str]:
        return self.nucleus[0] if self.nucleus else None

    def __str__(self) -> str:
        return ' '.join(self.phones)


@dataclass
class LyricWord:
    """A word of the lyric: its ``text``, ``phones`` and ``syllables``, the display ``labels`` of
    the syllables, or a marker: ``mark`` '' (a word), 'melisma' or 'skip'."""
    text: str
    phones: List[str] = field(default_factory=list)
    syllables: List[Syllable] = field(default_factory=list)
    labels: List[str] = field(default_factory=list)
    mark: str = ''
    source: str = ''


def split_syllable(phones: Sequence[str]) -> Syllable:
    """(onset, nucleus, coda) of one syllable's phones: the nucleus is the first vowel; a syllable
    without vowel takes its first sonorant (M, N, L, R ...) or else its first phone."""
    ph = list(phones)
    for i, p in enumerate(ph):
        if is_vowel(p):
            return Syllable(ph[:i], [p], ph[i + 1:])
    for i, p in enumerate(ph):
        if p.rstrip('012') in _SONORANTS:
            return Syllable(ph[:i], [p], ph[i + 1:])
    return Syllable([], ph[:1], ph[1:]) if ph else Syllable()


def syllabify(phones: Sequence[str]) -> List[Syllable]:
    """Syllables of one word's phones by maximal onset (module docstring). A word without vowel
    is one syllable (:func:`split_syllable`); ``'#'`` and ``'SIL'`` are ignored."""
    ph = [p for p in phones if p not in ('#', 'SIL') and not p.startswith('\\')]
    vidx = [i for i, p in enumerate(ph) if is_vowel(p)]
    if not vidx:
        return [split_syllable(ph)] if ph else []
    sylls: List[Syllable] = []
    start = 0
    for k, vi in enumerate(vidx):
        onset = ph[start:vi]
        if k + 1 < len(vidx):
            between = ph[vi + 1:vidx[k + 1]]
            n_on = 0
            for n in range(len(between), 0, -1):
                cl = tuple(between[len(between) - n:])
                if (n == 1 and cl[0] != 'NG') or cl in ONSETS:
                    n_on = n
                    break
            coda = between[:len(between) - n_on]
            start = vi + 1 + len(coda)
        else:
            coda = ph[vi + 1:]
        sylls.append(Syllable(list(onset), [ph[vi]], list(coda)))
    return sylls


def _vowel_groups(letters: str) -> List[int]:
    """Start index of each written vowel group ('y' counts after the first letter); a final
    consonant + "le" counts from its "l" (lit-tle), a silent final "e" after a consonant is dropped."""
    low = letters.lower()
    groups = [m.start() for m in re.finditer(r'[aeiou]+|(?<=.)y+', low)]
    if len(low) >= 3 and low.endswith('le') and low[-3] not in 'aeiouy' and groups and groups[-1] == len(low) - 1:
        groups[-1] = len(low) - 2
    elif (len(low) >= 3 and low.endswith('e') and low[-2] not in 'aeiouy' and len(groups) >= 2
          and groups[-1] == len(low) - 1):
        groups.pop()
    return groups


def syllable_labels(word: str, n: int, onsets: Optional[Sequence[int]] = None,
                    codas: Optional[Sequence[int]] = None) -> List[str]:
    """``n`` display labels for a word: its hyphen-separated pieces when there are ``n`` of them,
    otherwise a split of the letters at the written vowel groups. ``onsets`` / ``codas`` (number
    of onset / coda phones per syllable) decide how many consonant letters before a vowel group
    open the next label, keeping one for a coda before it (twin-kle, lit-tle, ex-tra, sing-ing)."""
    w = word.strip()
    if n <= 1:
        return [w.replace('-', '')]
    pieces = [p for p in w.split('-') if p]
    if len(pieces) == n:
        return pieces
    letters = w.replace('-', '')
    groups = _vowel_groups(letters)
    cuts: List[int] = []
    if len(groups) != n:
        size = max(1, len(letters) // n)
        cuts = [size * i for i in range(1, n)]
    else:
        for k in range(1, n):
            g = groups[k]
            run = 0
            while g - run - 1 > groups[k - 1] and letters[g - run - 1].lower() not in 'aeiouy':
                run += 1
            on = onsets[k] if onsets is not None and k < len(onsets) else 1
            keep = 1 if (codas is not None and k - 1 < len(codas) and codas[k - 1] > 0) else 0
            take = max(0, min(on, run - keep)) if run else 0
            cuts.append(g - take)
    out, last = [], 0
    for c in cuts:
        c = min(max(c, last + 1), len(letters) - 1) if len(letters) > 1 else c
        out.append(letters[last:c])
        last = c
    out.append(letters[last:])
    while len(out) < n:
        out.append('')
    return out[:n]


# =============================================================================================
# words -> phones
# =============================================================================================
def _clean_word(tok: str) -> str:
    """A text token without surrounding punctuation and without hyphens (for pronunciation)."""
    t = tok.strip().strip('.,;:!?"()[]{}“”‘’')
    return t.replace('-', '')


def _python_phones(word: str) -> List[List[str]]:
    """The offline front end's phone groups of one word. A missing first-run data file becomes a
    FormatError that says how to build it (not the path of the file)."""
    from ..ms import frontend
    try:
        fw = frontend.text_to_phones(word)
    except FormatError as e:
        from .. import firstrun
        if not firstrun.needed():
            raise
        raise FormatError(firstrun.MISSING_HINT) from e
    return [w.phones for w in fw if w.phones]


def _engine_phones(words: Sequence[str]) -> Optional[List[List[List[str]]]]:
    """Per text word, the Microsoft engine's phone groups (one per engine word), or None when the
    engine is unavailable or a word could not be matched."""
    try:
        from ..engines import sapi4
        from .. import paths
        if not sapi4.available():
            return None
        sam = paths.stock_ms_voice('sam')
    except (VoiceForgeError, OSError, KeyError, ImportError) as e:
        log.debug('engine phones unavailable: %s', e)
        return None
    starts: List[int] = []
    text = ''
    for w in words:
        starts.append(len(text))
        text += w + ' '
    try:
        r = sapi4.render(text.strip(), voice_file=sam, dump_segments=True, tags=False)
    except (EngineError, OSError, ValueError) as e:
        log.info('engine phones unavailable (%s); using the offline front end', e)
        return None
    out: List[List[List[str]]] = [[] for _ in words]
    cur: Optional[int] = None
    for utt in r.segments.utterances:
        for rec in utt:
            name = rec['name']
            m = re.match(r'^\\Wrd=(\d+)\\$', name)
            if m:
                off = int(m.group(1)) // 2          # a byte offset into the UTF-16 text the engine got
                cur = max((i for i, s in enumerate(starts) if s <= off), default=0)
                out[cur].append([])
                continue
            if name == '#':
                continue
            if name == 'SIL' or name.startswith('\\'):
                continue
            if cur is not None and out[cur]:
                out[cur][-1].append(name)
    for i, w in enumerate(words):
        out[i] = [g for g in out[i] if g]
        if not out[i] and re.search(r'[A-Za-z0-9]', w):
            log.info('the engine gave no phones for %r; using the offline front end for the whole line', w)
            return None
    return out


def word_phones(words: Sequence[str], source: str = 'auto') -> Tuple[List[List[str]], str]:
    """Phones of each text word (a number like '42' gives all its spoken words' phones), and the
    source used: 'engine' or 'python'. ``source``: 'auto' | 'engine' | 'python'."""
    if source not in ('auto', 'engine', 'python'):
        raise ValueError("source must be 'auto', 'engine' or 'python'")
    if source in ('auto', 'engine') and words:
        eng = _engine_phones(words)
        if eng is not None:
            return [[p for g in groups for p in g] for groups in eng], 'engine'
        if source == 'engine':
            raise EngineError('the Microsoft engine front end is not available (needs Windows, '
                              'tools/sapi4render and the stock Sam voice)')
    return [[p for g in _python_phones(w) for p in g] for w in words], 'python'


def lyric_words(text: str, phones_source: str = 'auto') -> List[LyricWord]:
    """Parse lyric text into :class:`LyricWord` items (words with phones and syllables, plus
    melisma / skip markers)."""
    items: List[LyricWord] = []
    spoken: List[Tuple[int, str]] = []
    for tok in str(text).split():
        if tok in MELISMA_MARKS or (set(tok) <= set(''.join(MELISMA_MARKS)) and tok):
            items.extend(LyricWord(tok, mark='melisma') for _ in tok)
            continue
        if tok == SKIP_MARK or (tok and set(tok) == {SKIP_MARK}):
            items.extend(LyricWord(tok, mark='skip') for _ in tok)
            continue
        w = _clean_word(tok)
        if not re.search(r'[A-Za-z0-9À-ɏ]', w):
            continue
        spoken.append((len(items), w))
        items.append(LyricWord(tok.strip('.,;:!?"()[]{}')))
    if spoken:
        phs, src = word_phones([w for _, w in spoken], phones_source)
        for (i, _), ph in zip(spoken, phs):
            it = items[i]
            it.phones = ph
            it.syllables = syllabify(ph)
            it.labels = syllable_labels(it.text, len(it.syllables), [len(x.onset) for x in it.syllables],
                                        [len(x.coda) for x in it.syllables])
            it.source = src
            if not it.syllables:
                log.warning('no pronunciation for %r; it is skipped', it.text)
    return [it for it in items if it.mark or it.syllables]


# =============================================================================================
# syllables -> notes
# =============================================================================================
def assign_lyrics(melody: Melody, text: str, voice: Any = None, overflow: str = 'repeat',
                  underflow: str = 'stop', phones_source: str = 'auto') -> Melody:
    """A copy of ``melody`` with one syllable of ``text`` per note (see :data:`PARAM_HELP`).

    Each sung note gets ``syllable`` (display label), ``phones`` (the syllable's PhoneFile phones),
    ``word_index`` and, on a word's first syllable, ``word``. ``_`` makes the next note a melisma
    of the previous syllable; ``%`` turns it into a rest.

    ``voice`` is accepted for the contract (``assign_lyrics(melody, text, voice)``): phones are
    voice-independent for the Microsoft voices, and the L&H renderers only use them for timing.
    Raises :class:`voiceforge.errors.FormatError` when the text has nothing to sing."""
    if overflow not in OVERFLOW:
        raise ValueError('overflow must be one of %s' % ', '.join(OVERFLOW))
    if underflow not in UNDERFLOW:
        raise ValueError('underflow must be one of %s' % ', '.join(UNDERFLOW))
    words = lyric_words(text, phones_source)
    if not any(w.syllables for w in words):
        raise FormatError('the lyrics contain no singable words')
    base = melody if melody.is_monophonic() else melody.monophonic('top')
    base = base.plain()
    base.notes = sorted(base.notes, key=lambda n: n.start)
    # the stream of things to put on notes
    stream: List[Tuple[str, Any]] = []
    for wi, w in enumerate(words):
        if w.mark:
            stream.append((w.mark, None))
            continue
        for si, s in enumerate(w.syllables):
            label = w.labels[si] if si < len(w.labels) else ''
            stream.append(('syl', (s, wi, w.text if si == 0 else None, label)))
    n_items = len(stream)
    sung = [n for n in base.notes if n.pitch is not None]
    if not sung:
        raise FormatError('the melody has no notes to sing')
    out = base.copy()
    if n_items > len(sung) and overflow == 'repeat':
        times = -(-n_items // len(sung))
        out = base.repeated(times)
        out.title = base.title
    notes = [n for n in sorted(out.notes, key=lambda n: n.start) if n.pitch is not None]
    if n_items > len(notes):
        if overflow == 'squeeze':
            extra = n_items - len(notes) + 1
            last = notes[-1]
            piece = last.length / extra
            new = []
            for k in range(extra):
                c = Note(last.pitch, last.start + k * piece, piece, velocity=last.velocity)
                new.append(c)
            out.notes = [n for n in out.notes if n is not last] + new
            notes = notes[:-1] + new
        else:
            log.warning('%d syllable(s) left over (the melody has %d notes)', n_items - len(notes), len(notes))
            stream = stream[:len(notes)]
    prev: Optional[Note] = None
    k = 0
    used = 0
    for idx, note in enumerate(notes):
        if k >= len(stream):
            if underflow == 'repeat':
                k = 0
            else:
                break
        kind, payload = stream[k]
        k += 1
        used = idx + 1
        if kind == 'syl':
            s, wi, wtext, label = payload
            note.syllable = label or ' '.join(s.phones)
            note.phones = s.phones
            note.word = wtext
            note.word_index = wi
            prev = note
        elif kind == 'melisma':
            if prev is None:
                note.pitch = None                     # nothing to hold yet
                continue
            note.melisma = True
            note.word_index = prev.word_index
            note.syllable = '~'
        else:                                         # skip
            note.pitch = None
            prev = None
    rest = notes[used:]
    if rest:
        if underflow == 'stop':
            cut = set(id(n) for n in rest)
            out.notes = [n for n in out.notes if id(n) not in cut]
        elif underflow == 'rest':
            for n in rest:
                n.pitch = None
        elif underflow == 'melisma' and prev is not None:
            for n in rest:
                n.melisma = True
                n.word_index = prev.word_index
                n.syllable = '~'
        elif underflow == 'melisma':
            for n in rest:
                n.pitch = None
        elif underflow == 'vowel':
            for n in rest:
                n.syllable = 'ah'
    out.notes = sorted(out.notes, key=lambda n: n.start)
    log.info('lyrics: %d syllable(s) on %d note(s)', sum(1 for s in stream if s[0] == 'syl'),
             sum(1 for n in out.notes if n.pitch is not None))
    return out
