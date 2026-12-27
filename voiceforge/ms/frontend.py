"""Offline English front end: text -> phones in the engine's PhoneFile phone set.

The original front end (text normalisation, lexicon, letter-to-sound) lives in msttssyn.dll and has
not been decompiled (ARCHITECTURE.md section 0, gap 1). This module reproduces its *output*: the
phone records the engine hands to the CART stage (notes/ms-cart.md section 1), i.e. ARPAbet-style
names with a stress digit on vowels (``AA1``, ``AH0``; the engine has no secondary stress), ``DX``
for flaps and ``AW0``/``AY0``/``EY0``/``OY0`` (the CART stage rewrites those, 0x636876b2).

All data in ``voiceforge/ms/data/`` was produced from the engine itself (``sapi4render
--dump-segments`` on stock Sam; the records are voice-independent):

* ``lexicon.tsv.gz``: the engine's pronunciations of ~20k frequent words, harvested from text on the
  user's computer (Python documentation strings, VoiceForge's documentation, the pack's text files), in
  frequency order (the line number is the frequency rank used by the prosody model). After the line
  :data:`UNRANKED_MARK` come the words of the English spelling dictionaries found on the computer,
  which have no rank (the prosody model treats them like words outside the lexicon);
* ``lts.json.gz``: a letter-to-sound decision tree *trained* on ~100k engine pronunciations (EM
  letter/phone alignment, then an ID3 tree over a +-4 letter window, syllable position, suffix and
  the previous output; :func:`train_lts`);
* ``frontend_tables.json.gz``: the engine's readings of the numbers 0-999 (cardinal and ordinal),
  the 4-digit integers 1000-2099 (year rules included), number scales, letter names,
  abbreviations and a few special words.

Normalisation (numbers, ordinals, years, decimals, currency, times, percentages, abbreviations,
acronyms, symbols, unicode, punctuation -> phrase breaks) follows the engine's observed behaviour.

API: :func:`text_to_phones` ``(text) -> list[Word]``; :func:`words_to_tokens` flattens a word list
into the record stream of the CART stage (``'#'`` word boundaries, ``'SIL'`` phrase breaks).
"""
from __future__ import annotations

import collections
import functools
import gzip
import json
import logging
import math
import os
import re
import unicodedata
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from ..errors import FormatError

log = logging.getLogger('voiceforge.ms.frontend')

__all__ = ['Word', 'Lexicon', 'LTSModel', 'text_to_phones', 'words_to_tokens', 'normalize',
           'lexicon', 'lts_model', 'tables', 'number_phones', 'spell', 'align_lexicon', 'train_lts',
           'VOWELS', 'FRONTEND_PHONES', 'PHRASE_PUNCT', 'DATA_DIR', 'UNRANKED_MARK']

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')
#: a comment line of ``lexicon.tsv.gz``: the words after it have no frequency rank (the words of the spelling
#: dictionaries, :func:`voiceforge.firstrun.build`)
UNRANKED_MARK = '; unranked'

VOWELS = frozenset('AA AE AH AO AW AY EH ER EY IH IY OW OY UH UW'.split())
# every name the engine's front end emits (stressed and unstressed vowels, DX, consonants, SIL)
FRONTEND_PHONES = frozenset(
    'B CH D DH DX F G HH JH K L M N NG P R S SH SIL T TH V W Y Z ZH'.split()
    + [v + s for v in VOWELS for s in '01'])
# punctuation that ends a word and shapes the prosody, strongest first
PHRASE_PUNCT = ('?', '!', '.', ';', ':', ',', '-')
_PUNCT_RANK = {p: i for i, p in enumerate(PHRASE_PUNCT)}
MAX_WORD_LETTERS = 30            # longer letter runs are cut into pieces before letter-to-sound


@dataclass
class Word:
    """One spoken word.

    ``phones``: PhoneFile names (stressed vowels ``AA1``/``AH0``, ``DX`` allowed), never ``'#'``.
    ``text``: the source token (a number token yields several words with the same text).
    ``punct``: phrase punctuation after the word: '' or one of ``? ! . ; : , -``.
    ``source``: how the phones were found: 'lexicon', 'morph', 'lts', 'number', 'spell', 'abbrev',
    'symbol' or 'user'. ``token``: index of the source token in the text (words read from one
    token, e.g. '$3.50', share it; -1 = unknown)."""
    phones: List[str]
    text: str
    punct: str = ''
    source: str = ''
    token: int = -1

    def to_dict(self) -> dict:
        return {'phones': list(self.phones), 'text': self.text, 'punct': self.punct, 'source': self.source,
                'token': self.token}

    @classmethod
    def from_dict(cls, d: dict) -> 'Word':
        return cls(list(d.get('phones', [])), d.get('text', ''), d.get('punct', ''), d.get('source', ''),
                   int(d.get('token', -1)))


# =============================================================================================
# data files
# =============================================================================================
def _read_gz_text(name: str) -> str:
    """The text of the data file ``name``. The error says what to do, in the user's words: the
    first-run data (:data:`voiceforge.firstrun.BUILT_FILES`) is built by ``voiceforge setup``; the
    folder it lives in is not shown (``--verbose`` shows the traceback with it)."""
    path = os.path.join(DATA_DIR, name)
    try:
        with gzip.open(path, 'rt', encoding='utf-8', newline='') as f:
            return f.read()
    except (OSError, EOFError, UnicodeDecodeError) as e:
        try:
            from .. import firstrun
            built, hint = name in firstrun.BUILT_FILES, firstrun.MISSING_HINT
        except Exception:                                  # pragma: no cover - a broken install
            built, hint = False, ''
        if isinstance(e, FileNotFoundError):
            if built and hint:
                raise FormatError(hint) from e
            raise FormatError('the offline pronunciation data file %s is missing from this copy of VoiceForge; '
                              'install VoiceForge again' % name) from e
        why = getattr(e, 'strerror', None) or e.__class__.__name__
        if built:
            raise FormatError('the offline pronunciation data file %s is damaged (%s). Run "voiceforge setup" '
                              'again to build it anew.' % (name, why)) from e
        raise FormatError('the offline pronunciation data file %s is damaged (%s); install VoiceForge again'
                          % (name, why)) from e


class Lexicon:
    """Word -> phone list. Keys are lower case; values may contain ``'#'`` where the engine reads
    one token as several words. ``rank`` is the frequency rank (0 = most frequent); the words after the
    line :data:`UNRANKED_MARK` of a lexicon file have none."""

    def __init__(self, entries: Optional[Dict[str, List[str]]] = None, rank: Optional[Dict[str, int]] = None):
        self.entries: Dict[str, List[str]] = dict(entries or {})
        self.rank: Dict[str, int] = dict(rank or {})

    @classmethod
    def load(cls, path: Optional[str] = None) -> 'Lexicon':
        """The built-in lexicon (``data/lexicon.tsv.gz``) or a TSV / TSV.GZ file
        (``word<TAB>PH PH ...``, one per line, most frequent first)."""
        if path is None:
            text = _read_gz_text('lexicon.tsv.gz')
        elif str(path).endswith('.gz'):
            with gzip.open(path, 'rt', encoding='utf-8') as f:
                text = f.read()
        else:
            with open(path, encoding='utf-8') as f:
                text = f.read()
        entries: Dict[str, List[str]] = {}
        rank: Dict[str, int] = {}
        ranked = True
        for i, line in enumerate(text.splitlines()):
            if not line or line.startswith(';'):
                if line.startswith(UNRANKED_MARK):
                    ranked = False
                continue
            w, _, p = line.partition('\t')
            w = w.strip().lower()
            if w and w not in entries:
                entries[w] = p.split()
                if ranked:
                    rank[w] = len(rank)
        return cls(entries, rank)

    def __contains__(self, w: str) -> bool:
        return w.lower() in self.entries

    def __len__(self) -> int:
        return len(self.entries)

    def get(self, w: str) -> Optional[List[str]]:
        p = self.entries.get(w.lower())
        return list(p) if p is not None else None

    def add(self, word: str, phones: Sequence[str]) -> None:
        """Add or replace a user entry (phones checked against the front-end phone set)."""
        bad = [p for p in phones if p not in FRONTEND_PHONES and p != '#']
        if bad:
            raise FormatError('unknown phone(s) %s for %r' % (' '.join(bad), word))
        self.entries[word.lower()] = list(phones)

    def to_tsv(self) -> str:
        order = sorted(self.entries, key=lambda w: (self.rank.get(w, 1 << 30), w))
        return ''.join('%s\t%s\n' % (w, ' '.join(self.entries[w])) for w in order)


# =============================================================================================
# letter-to-sound: EM alignment + ID3 tree (trained from engine output)
# =============================================================================================
_VOWEL_LETTERS = frozenset('aeiouy')
_DEFAULT_OFFSETS = (0, 1, -1, 2, -2, 3, -3, 4, -4)


def _vowel_groups(w: str) -> Tuple[List[int], int]:
    out: List[int] = []
    g = 0
    prev = False
    for c in w:
        v = c in _VOWEL_LETTERS
        if v and not prev:
            g += 1
        out.append(g)
        prev = v
    return out, g


def _lts_features(w: str, i: int, prev: str, stressed: int, gi: Tuple[List[int], int],
                  offsets: Sequence[int]) -> List[str]:
    """Features of letter ``i``: letters at ``offsets`` ('_' outside the word), vowel groups before
    and after (capped 4), previous output chunk ('^' at the start, '-' for an empty chunk), whether
    a stressed vowel was already emitted, the word's last two letters, and its vowel-group count."""
    pad = max(abs(o) for o in offsets) + 1
    s = '_' * pad + w + '_' * pad
    gr, ng = gi
    before = gr[i] - (1 if w[i] in _VOWEL_LETTERS else 0)
    after = ng - gr[i]
    return [s[i + pad + o] for o in offsets] + [str(min(before, 4)), str(min(after, 4)), prev,
                                                str(stressed), w[-2:], str(min(ng, 5))]


class LTSModel:
    """Letter-to-sound decision tree. Each letter emits a chunk of 0, 1 or 2 phones; decoding runs
    left to right (the previous chunk and a 'stress already emitted' flag are features)."""

    def __init__(self, tree: list, classes: List[str], offsets: Sequence[int] = _DEFAULT_OFFSETS):
        self.tree = tree                # node = [class index, feature index or -1, {value: node}]
        self.classes = classes
        self.offsets = tuple(offsets)

    # ---- serialisation: preorder [cls, feat, nchild, (value, child)...] -----------------------
    def to_json(self) -> dict:
        flat: list = []
        stack = [self.tree]
        while stack:
            n = stack.pop()
            if isinstance(n, str):
                flat.append(n)
                continue
            flat.extend((n[0], n[1], len(n[2])))
            for v, ch in reversed(list(n[2].items())):
                stack.append(ch)
                stack.append(v)
        return {'format': 'voiceforge.lts/1', 'offsets': list(self.offsets), 'classes': self.classes,
                'tree': flat}

    @classmethod
    def from_json(cls, d: dict) -> 'LTSModel':
        if d.get('format') != 'voiceforge.lts/1':
            raise FormatError('not a voiceforge letter-to-sound model')
        flat = d['tree']
        pos = 0

        def node() -> list:
            nonlocal pos
            c, f, k = flat[pos], flat[pos + 1], flat[pos + 2]
            pos += 3
            n = [c, f, {}]
            todo = [(n, k)]
            # iterative preorder parse (trees are shallow, but keep the stack explicit)
            while todo:
                parent, left = todo.pop()
                if not left:
                    continue
                todo.append((parent, left - 1))
                v = flat[pos]
                c2, f2, k2 = flat[pos + 1], flat[pos + 2], flat[pos + 3]
                pos += 4
                ch = [c2, f2, {}]
                parent[2][v] = ch
                todo.append((ch, k2))
            return n

        tree = node()
        return cls(tree, list(d['classes']), d.get('offsets', _DEFAULT_OFFSETS))

    @classmethod
    def load(cls, path: Optional[str] = None) -> 'LTSModel':
        if path is None:
            return cls.from_json(json.loads(_read_gz_text('lts.json.gz')))
        opener = gzip.open if str(path).endswith('.gz') else open
        with opener(path, 'rt', encoding='utf-8') as f:
            return cls.from_json(json.load(f))

    # ---- prediction ----------------------------------------------------------------------------
    def _predict(self, fv: List[str]) -> str:
        n = self.tree
        while n[1] >= 0:
            nxt = n[2].get(fv[n[1]])
            if nxt is None:
                break
            n = nxt
        return self.classes[n[0]]

    def predict(self, word: str) -> List[str]:
        """Phones of a lower-case word (letters a-z and apostrophes; other characters ignored)."""
        w = ''.join(c for c in word.lower() if 'a' <= c <= 'z' or c == "'")
        if not w:
            return []
        gi = _vowel_groups(w)
        prev, st = '^', 0
        out: List[str] = []
        for i in range(len(w)):
            ch = self._predict(_lts_features(w, i, prev, st, gi, self.offsets))
            if ch:
                out.extend(ch.split())
            prev = ch or '-'
            if '1' in ch:
                st = 1
        return out

    def n_nodes(self) -> int:
        cnt = 0
        stack = [self.tree]
        while stack:
            n = stack.pop()
            cnt += 1
            stack.extend(n[2].values())
        return cnt


def align_lexicon(entries: Dict[str, Sequence[str]], iters: int = 6) -> Dict[str, List[str]]:
    """Viterbi-EM alignment of letters to phone chunks (each letter emits 0, 1 or 2 phones).

    Returns ``{word: [chunk per letter]}`` (chunks are space-joined phone strings, '' = silent
    letter). Words with more than two phones per letter are left out."""
    cnt: collections.Counter = collections.Counter()
    for w, ph in entries.items():
        for c in set(w):
            cnt[(c, '')] += 1
            for p in set(ph):
                cnt[(c, p)] += 1

    def norm(c: collections.Counter) -> Dict[Tuple[str, str], float]:
        tot: collections.Counter = collections.Counter()
        for (a, _), v in c.items():
            tot[a] += v
        return {k: math.log(v / tot[k[0]]) for k, v in c.items()}

    lp = norm(cnt)
    pen2 = math.log(0.02)
    res: Dict[str, List[str]] = {}
    neg = -1e18
    for it in range(iters):
        new: collections.Counter = collections.Counter()
        res = {}
        for w, ph in entries.items():
            ph = list(ph)
            n, m = len(w), len(ph)
            if m > 2 * n or n == 0:
                continue
            sc = [[neg] * (m + 1) for _ in range(n + 1)]
            bk = [[0] * (m + 1) for _ in range(n + 1)]
            sc[0][0] = 0.0
            for i in range(n):
                c = w[i]
                row, nrow, nbk = sc[i], sc[i + 1], bk[i + 1]
                e0 = lp.get((c, ''), -20.0)
                for j in range(m + 1):
                    s = row[j]
                    if s <= neg:
                        continue
                    if s + e0 > nrow[j]:
                        nrow[j] = s + e0
                        nbk[j] = 0
                    if j < m:
                        v = s + lp.get((c, ph[j]), -20.0)
                        if v > nrow[j + 1]:
                            nrow[j + 1] = v
                            nbk[j + 1] = 1
                    if j + 1 < m:
                        if it == 0:
                            v = s + lp.get((c, ph[j]), -20.0) + lp.get((c, ph[j + 1]), -20.0) + pen2
                        else:
                            v = s + lp.get((c, ph[j] + ' ' + ph[j + 1]), -30.0)
                        if v > nrow[j + 2]:
                            nrow[j + 2] = v
                            nbk[j + 2] = 2
            if sc[n][m] <= neg / 2:
                continue
            chunks: List[str] = []
            j = m
            for i in range(n, 0, -1):
                k = bk[i][j]
                chunks.append(' '.join(ph[j - k:j]))
                j -= k
            chunks.reverse()
            res[w] = chunks
            for c, ch in zip(w, chunks):
                new[(c, ch)] += 1
        for k in list(new):
            new[k] += 0.1
        lp = norm(new)
    return res


def train_lts(entries: Dict[str, Sequence[str]], offsets: Sequence[int] = _DEFAULT_OFFSETS,
              min_n: int = 2, iters: int = 6) -> LTSModel:
    """Train a :class:`LTSModel` on ``{word: phones}`` (lower-case words, a-z and apostrophes).

    ID3 with the information-gain ratio, multiway splits on the features of
    :func:`_lts_features`; a child is kept only when it changes the prediction or has children."""
    al = align_lexicon({w: list(p) for w, p in entries.items() if p and '#' not in p}, iters)
    insts: List[Tuple[List[str], str]] = []
    for w, chunks in al.items():
        gi = _vowel_groups(w)
        prev, st = '^', 0
        for i, ch in enumerate(chunks):
            insts.append((_lts_features(w, i, prev, st, gi, offsets), ch))
            prev = ch or '-'
            if '1' in ch:
                st = 1
    classes = sorted(set(c for _, c in insts))
    cidx = {c: i for i, c in enumerate(classes)}
    nf = len(insts[0][0]) if insts else 0

    def ent(cn: collections.Counter, n: int) -> float:
        return -sum(v / n * math.log(v / n) for v in cn.values() if v)

    def grow(items: List[Tuple[List[str], str]], used: frozenset) -> list:
        cls = collections.Counter(c for _, c in items)
        d = cidx[cls.most_common(1)[0][0]]
        n = len(items)
        if len(cls) == 1 or n < min_n:
            return [d, -1, {}]
        h0 = ent(cls, n)
        best: Optional[Tuple[float, int]] = None
        for f in range(nf):
            if f in used:
                continue
            by: Dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
            for fv, c in items:
                by[fv[f]][c] += 1
            if len(by) < 2:
                continue
            h = sum(sum(cn.values()) / n * ent(cn, sum(cn.values())) for cn in by.values())
            si = ent(collections.Counter({k: sum(v.values()) for k, v in by.items()}), n)
            g = (h0 - h) / si if si > 0 else 0.0
            if best is None or g > best[0]:
                best = (g, f)
        if best is None or best[0] <= 1e-9:
            return [d, -1, {}]
        f = best[1]
        sub: Dict[str, list] = collections.defaultdict(list)
        for x in items:
            sub[x[0][f]].append(x)
        node = [d, f, {}]
        for v in sorted(sub):
            ch = grow(sub[v], used | {f})
            if ch[2] or ch[0] != d:
                node[2][v] = ch
        if not node[2]:
            node[1] = -1
        return node

    tree = grow(insts, frozenset()) if insts else [0, -1, {}]
    return LTSModel(tree, classes or [''], offsets)


# =============================================================================================
# cached built-in data
# =============================================================================================
@functools.lru_cache(maxsize=1)
def lexicon() -> Lexicon:
    """The built-in engine-derived lexicon (cached)."""
    lx = Lexicon.load()
    log.debug('lexicon: %d entries', len(lx))
    return lx


@functools.lru_cache(maxsize=1)
def lts_model() -> LTSModel:
    """The built-in letter-to-sound model (cached)."""
    return LTSModel.load()


@functools.lru_cache(maxsize=1)
def tables() -> dict:
    """Number / letter / abbreviation tables captured from the engine (cached)."""
    d = json.loads(_read_gz_text('frontend_tables.json.gz'))
    if d.get('format') != 'voiceforge.frontend_tables/1':
        raise FormatError('frontend_tables.json.gz has an unknown format')
    return d


def _ph(s: str) -> List[str]:
    return s.split() if s else []


# =============================================================================================
# numbers (engine readings captured as tables; larger values composed from them)
# =============================================================================================
_SCALES = ('thousand', 'million', 'billion', 'trillion')


def _split_words(phones: List[str]) -> List[List[str]]:
    """Split a phone list at '#' into engine words (empty pieces dropped)."""
    out: List[List[str]] = [[]]
    for p in phones:
        if p == '#':
            out.append([])
        else:
            out[-1].append(p)
    return [w for w in out if w]


def _cardinal_one_word(n: int) -> List[str]:
    """Phones of an integer: groups of three digits from the engine's 0-999 table, each followed
    by its scale word ('one million two hundred thirty four thousand ...'). The engine mostly reads
    a number as one word; the table keeps its '#' splits (e.g. 388 = three hundred | eighty | eight)."""
    t = tables()
    if n < 1000:
        return _ph(t['cardinal'][n])
    groups = []
    k = 0
    while n:
        groups.append((n % 1000, k))
        n //= 1000
        k += 1
    out: List[str] = []
    for g, k in reversed(groups):
        if g == 0:
            continue
        out += _ph(t['cardinal'][g])
        if k:
            out += _ph(t['scale'][_SCALES[k - 1]])
    while out and out[-1] == '#':
        out.pop()
    return out


def number_phones(token: str, ordinal: bool = False) -> List[List[str]]:
    """Engine words for a digit string (commas allowed): 0-999 and ordinals 0-999 from the
    engine's tables, bare 4-digit integers 1000-2099 by the engine's year rules ('1999' ->
    nineteen ninety nine, '1900' -> nineteen | hundred, '1066' -> one thousand sixty six), larger
    integers composed from groups and scale words, more than 15 digits digit by digit."""
    t = tables()
    digits = token.replace(',', '')
    if not digits.isdigit():
        raise ValueError('not a digit string: %r' % token)
    if len(digits) > 15:
        return [_ph(t['cardinal'][int(c)]) for c in digits]
    n = int(digits)
    if ordinal:
        if n < 1000:
            return _split_words(_ph(t['ordinal'][n]))
        head, last = divmod(n, 1000)
        if last == 0:
            return _split_words(_cardinal_one_word(n) + ['TH'])
        return _split_words(_cardinal_one_word(head * 1000) + ['#'] + _ph(t['ordinal'][last]))
    if ',' not in token and len(digits) == 4 and str(n) in t['year']:
        return _split_words(_ph(t['year'][str(n)]))
    if len(digits) > 1 and digits[0] == '0' and ',' not in token:
        return [_ph(t['cardinal'][int(c)]) for c in digits]          # '007' -> zero zero seven
    return _split_words(_cardinal_one_word(n))


def _destress(phones: List[str]) -> List[str]:
    return [p[:-1] + '0' if p[-1:] == '1' else p for p in phones]


def spell(letters: str, one_word: bool = True) -> List[List[str]]:
    """Letter names. ``one_word``: the engine's acronym form, one word whose last letter keeps
    the stress (ABC -> EY0 B IY0 S IY1); otherwise one stressed word per letter."""
    t = tables()['letters']
    names = [_ph(t[c]) for c in letters.upper() if c in t]
    if not names:
        return []
    if not one_word:
        return names
    out: List[str] = []
    for i, nm in enumerate(names):
        out += nm if i == len(names) - 1 else _destress(nm)
    return [out]


# =============================================================================================
# normalisation
# =============================================================================================
_TRANSLATE = {
    '‘': "'", '’': "'", '‚': "'", '‛': "'", '′': "'", '´': "'", '`': "'",
    '“': '"', '”': '"', '„': '"', '«': '"', '»': '"',
    '–': ' - ', '—': ' - ', '―': ' - ', '−': '-', '‐': '-', '‑': '-',
    '…': '...', ' ': ' ', '。': '.', '，': ',', '？': '?', '！': '!',
}
_CURRENCY = {'$': ('dollar', 'dollars', 'cent', 'cents'), '£': ('pound', 'pounds', None, None),
             '€': ('euro', 'euros', 'cent', 'cents'), '¥': ('yen', 'yen', None, None)}
_TWO_WAY = {'dr': ('doctor', 'drive'), 'st': ('saint', 'street')}     # before a name / after one
_SYMBOLS = {'&': 'and', '+': 'plus', '=': 'equals', '@': 'at', '%': 'percent', '#': 'number',
            '*': 'star', '/': 'slash'}

_TOKEN_RE = re.compile(r"""
    (?P<slashed>\d{1,2}/\d{1,2}(?:/\d{2,4})?(?![\d/]))
  | (?P<time>\d{1,2}:\d{2}(?::\d{2})?)
  | (?P<money>[$£€¥]\s?\d[\d,]*(?:\.\d+)?)
  | (?P<num>[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:st|nd|rd|th|ST|ND|RD|TH)?%?)
  | (?P<dotted>(?:[A-Za-z]\.){2,})
  | (?P<word>[A-Za-z]+(?:'[A-Za-z]+)*'?)
  | (?P<punct>\.{3}|[.,;:!?]|-+)
  | (?P<sym>[&+=@%#*/])
""", re.X)


@dataclass
class _Tok:
    kind: str
    text: str
    punct: str = ''
    abbrev: bool = False
    alt: str = ''              # expansion chosen from context ('dr.' -> doctor / drive)


def _clean(text: str) -> str:
    """Unicode -> plain ASCII: NFKC, typographic quotes/dashes, accents stripped, other non-ASCII
    and control characters -> space."""
    text = unicodedata.normalize('NFKC', text)
    text = ''.join(_TRANSLATE.get(c, c) for c in text)
    out = []
    for c in unicodedata.normalize('NFKD', text):
        if ord(c) < 128:
            out.append(c if (c.isprintable() or c in ' ') else ' ')
        elif unicodedata.category(c) == 'Mn':
            continue
        elif c in _CURRENCY:
            out.append(c)
        else:
            out.append(' ')
    return ''.join(out)


_MONTHS = ('January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September',
           'October', 'November', 'December')


def _ordinal_suffix(n: int) -> str:
    if 10 <= n % 100 <= 20:
        return 'th'
    return {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')


def _slashed_tokens(tx: str) -> List['_Tok']:
    """Numbers joined by '/', read the way msttssyn's front end reads them (checked against
    engine segment dumps):

    * ``M/D/YY`` or ``M/D/YYYY`` with month 1..12 and day 1..31 is a date:
      ``12/25/2024`` -> "December twenty-fifth two thousand twenty-four";
    * the same shape with an impossible month or day reads the numbers, without the slashes;
    * two numbers are a fraction, even when they could be a date: ``3/4`` -> "three over four",
      ``12/25`` -> "twelve over twenty-five"."""
    parts = tx.split('/')
    if len(parts) == 2:
        return [_Tok('num', parts[0]), _Tok('word', 'over'), _Tok('num', parts[1])]
    m, d, y = (int(p) for p in parts)
    if 1 <= m <= 12 and 1 <= d <= 31:
        # A short year is read as a plain number ('2/3/04' -> "... third four"), not digit by digit.
        year = parts[2] if len(parts[2]) == 4 else str(int(parts[2]))
        return [_Tok('month', _MONTHS[m - 1]), _Tok('num', '%d%s' % (d, _ordinal_suffix(d))), _Tok('num', year)]
    return [_Tok('num', p) for p in parts]


def _merge_punct(a: str, b: str) -> str:
    if not a:
        return b
    if not b:
        return a
    return a if _PUNCT_RANK.get(a, 99) <= _PUNCT_RANK.get(b, 99) else b


def normalize(text: str) -> List[_Tok]:
    """Tokenise cleaned text; phrase punctuation is attached to the token before it. Periods of
    known abbreviations ('Dr.', 'e.g.') are absorbed unless they end the text."""
    if not isinstance(text, str):
        raise TypeError('text must be a str')
    abbr = tables()['abbrev']
    s = _clean(text)
    toks: List[_Tok] = []
    pos = 0
    for m in _TOKEN_RE.finditer(s):
        kind = m.lastgroup
        tx = m.group()
        if kind == 'punct':
            p = '.' if tx == '...' else ('-' if tx[0] == '-' else tx)
            if p == '.' and toks and toks[-1].abbrev and not toks[-1].punct:
                rest = s[m.end():].strip()
                toks[-1].abbrev = False
                if rest and not rest[0].isupper():
                    continue                       # 'Dr. smith': the period belongs to 'Dr.'
                if rest and toks[-1].text.lower() + '.' in abbr and rest[0].isupper():
                    if toks[-1].text.lower() + '.' in ('mr.', 'mrs.', 'ms.', 'dr.', 'prof.', 'st.', 'mt.', 'no.'):
                        continue                   # title before a name: not a sentence end
            if p == '-' and (not toks or toks[-1].punct):
                continue
            if toks:
                toks[-1].punct = _merge_punct(toks[-1].punct, p)
            continue
        if kind == 'word':
            tl = tx.lower()
            nxt = s[m.end():m.end() + 1]
            if nxt == '.' and tl + '.' in abbr:
                tk = _Tok('abbrev', tx, abbrev=True)
                if tl in _TWO_WAY:
                    rest = s[m.end() + 1:].lstrip()
                    prev_cap = bool(toks) and toks[-1].kind == 'word' and toks[-1].text[:1].isupper() and not toks[-1].punct
                    title = rest[:1].isupper() and not prev_cap
                    tk.alt = _TWO_WAY[tl][0 if title else 1]
                toks.append(tk)
                continue
        if kind == 'dotted':
            toks.append(_Tok('dotted', tx))
            continue
        if kind == 'slashed':
            toks.extend(_slashed_tokens(tx))
            continue
        toks.append(_Tok(kind, tx))
        pos = m.end()
    return toks


# =============================================================================================
# word lookup
# =============================================================================================
#: plain -s before -es: 'plates' is 'plate' + 's', not 'plat' + 'es' ('boxes' finds no 'boxe' and goes on to -es)
_SUFFIXES = (("'s", 'poss'), ("s'", 'poss'), ('ies', 'ies'), ('s', 's'), ('es', 'es'),
             ('ed', 'ed'), ('ing', 'ing'), ('ly', 'ly'), ('er', 'er'), ('est', 'est'), ('ness', 'ness'))
_VOICELESS = frozenset('P T K F TH'.split())
_SIBILANT = frozenset('S Z SH ZH CH JH'.split())
#: a stem that ends in one vowel letter and one consonant ('hop', 'plan'): before -ed, -ing, -er and -est its
#: word more likely ends in 'e' ('hoped' is 'hope' + 'd'), because a word like 'hop' doubles the consonant
_SHORT_STEM = re.compile(r'(?:^|[^aeiou])[aeiou][^aeiouwxy]$')


def _morph(w: str, lx: Lexicon) -> Optional[List[str]]:
    """Suffix fallback for OOV words whose stem is in the lexicon (plural / possessive -s, -ed,
    -ing, -ly, -er, -est, -ness), with the usual voicing / epenthesis rules and the engine's habits:
    -ness is N IH0 S, a final ER0 becomes AH0 R and a final '-le' (AH0 L) loses its AH0 before -ing,
    -er and -est ('wandering', 'handler'), and -ly after L adds IY0 only ('really', 'gently'). On the
    14,000 words of a 60,000-word lexicon whose stem is also in it, these rules read 86 % of them
    exactly like the engine (69 % before)."""
    for suf, kind in _SUFFIXES:
        if not w.endswith(suf) or len(w) - len(suf) < 2:
            continue
        stem = w[:-len(suf)]
        cands = [stem]
        if kind == 'ies':
            cands = [stem + 'y']
        elif kind in ('ed', 'ing', 'er', 'est'):
            cands = [stem, stem + 'e'] + ([stem[:-1]] if len(stem) > 2 and stem[-1] == stem[-2] else [])
            if _SHORT_STEM.search(stem):
                cands[0], cands[1] = cands[1], cands[0]
        elif kind == 'es':
            cands = [stem, stem + 'e']
        elif kind == 'ly':
            cands = [stem, stem + 'le']
        for c in cands:
            p = lx.get(c)
            if not p or '#' in p:
                continue
            last = p[-1]
            if kind in ('s', 'poss', 'es', 'ies'):
                if last in _SIBILANT:
                    return p + ['IH0', 'Z']
                return p + (['S'] if last in _VOICELESS else ['Z'])
            if kind == 'ed':
                if last in ('T', 'D'):
                    return p + ['IH0', 'D']
                return p + (['T'] if last in _VOICELESS | {'S', 'SH', 'CH'} else ['D'])
            if kind in ('ing', 'er', 'est'):
                if last == 'ER0':
                    p = p[:-1] + ['AH0', 'R']
                elif c.endswith('le') and p[-2:] == ['AH0', 'L']:
                    p = p[:-2] + ['L']
                return p + {'ing': ['IH0', 'NG'], 'er': ['ER0'], 'est': ['AH0', 'S', 'T']}[kind]
            if kind == 'ly':
                if c.endswith('le') and p[-2:] == ['AH0', 'L']:
                    return p[:-2] + ['L', 'IY0']
                return p + (['IY0'] if last == 'L' else ['L', 'IY0'])
            if kind == 'ness':
                return p + ['N', 'IH0', 'S']
    return None


def _word_phones(w: str, lx: Lexicon, lts: LTSModel) -> Tuple[List[List[str]], str]:
    """(engine words, source) of one plain lower-case word."""
    p = lx.get(w)
    if p is not None:
        return _split_words(p), 'lexicon'
    if "'" in w:
        base, _, tail = w.partition("'")
        bp = lx.get(base)
        if bp and '#' not in bp and tail in ('s', ''):
            if not tail:
                return [bp], 'morph'
            return [bp + (['IH0', 'Z'] if bp[-1] in _SIBILANT else ['S'] if bp[-1] in _VOICELESS else ['Z'])], 'morph'
    m = _morph(w, lx)
    if m is not None:
        return [m], 'morph'
    if len(w) > MAX_WORD_LETTERS:
        out: List[List[str]] = []
        for i in range(0, len(w), 15):
            q = lts.predict(w[i:i + 15])
            if q:
                out.append(q)
        return out, 'lts'
    q = lts.predict(w)
    return ([q] if q else []), 'lts'


def _acronym(tx: str) -> Optional[List[List[str]]]:
    """All-capital tokens: spelled (one word, last letter stressed) unless they look pronounceable
    the way the engine pronounces them (NASA, RAM, NATO); no vowel and 4+ letters -> one word
    per letter (HTTP)."""
    if len(tx) < 2 or not tx.isupper() or not tx.isalpha():
        return None
    vow = [c in 'AEIOUY' for c in tx]
    if not any(vow):
        return spell(tx, one_word=len(tx) < 4)
    if len(tx) == 2:
        return None if all(vow) else spell(tx)
    if len(tx) == 3:
        return None if (not vow[0] and vow[1]) else spell(tx)
    return None


def text_to_phones(text: str, lex: Optional[Lexicon] = None, lts: Optional[LTSModel] = None) -> List[Word]:
    """English text -> words with phones (PhoneFile names, stressed vowels) and punctuation.

    Never raises on odd input: empty / whitespace / unicode-only text gives ``[]``; unknown
    symbols are skipped; very long input is processed linearly."""
    if text is None:
        return []
    lx = lex if lex is not None else lexicon()
    model = lts if lts is not None else lts_model()
    t = tables()
    out: List[Word] = []
    for ti, tok in enumerate(normalize(text)):
        tx = tok.text
        words: List[List[str]] = []
        src = 'number'
        try:
            if tok.kind == 'word':
                ac = _acronym(tx)
                if ac is not None:
                    words, src = ac, 'spell'
                else:
                    words, src = _word_phones(tx.lower(), lx, model)
            elif tok.kind == 'abbrev':
                key = tok.alt if tok.alt in t['words'] else None
                words = [_ph(t['words'][key])] if key else _split_words(_ph(t['abbrev'][tx.lower() + '.']))
                src = 'abbrev'
            elif tok.kind == 'dotted':
                key = tx.lower()
                if key in t['abbrev']:
                    words, src = _split_words(_ph(t['abbrev'][key])), 'abbrev'
                else:
                    words, src = spell(tx.replace('.', '')), 'spell'
            elif tok.kind == 'num':
                words = _number_token(tx)
            elif tok.kind == 'month':
                # In dates the engine uses its own month readings (e.g. 'August' -> AA1 G AH0 S T,
                # not the adjective); tables()['month'] holds them, captured from the engine.
                reading = t.get('month', {}).get(tx.lower())
                words, src = ([_ph(reading)], 'date') if reading else _word_phones(tx.lower(), lx, model)
            elif tok.kind == 'time':
                parts = tx.split(':')
                words = number_phones(str(int(parts[0])))
                for mm in parts[1:]:
                    if mm == '00':
                        continue
                    if mm[0] == '0':
                        words += [_ph(t['words']['oh']), _ph(t['cardinal'][int(mm[1])])]
                    else:
                        words += number_phones(mm)
            elif tok.kind == 'money':
                words = _money(tx)
            elif tok.kind == 'sym':
                name = _SYMBOLS.get(tx)
                if name and name in t['words']:
                    words, src = [_ph(t['words'][name])], 'symbol'
        except (KeyError, ValueError, IndexError) as e:      # pragma: no cover - defensive
            log.debug('token %r skipped: %s', tx, e)
            words = []
        words = [w for w in words if w]
        if not words:
            if tok.punct and out:
                out[-1].punct = _merge_punct(out[-1].punct, tok.punct)
            continue
        for i, ph in enumerate(words):
            out.append(Word(ph, tx, tok.punct if i == len(words) - 1 else '', src, ti))
    _context_rules(out)
    return out


def _context_rules(words: List[Word]) -> None:
    """Cross-word rules observed in the engine output: 'the' before a vowel-initial word (no
    pause between) is DH IY1 (185 of 185 cases in the calibration corpus)."""
    for a, b in zip(words, words[1:]):
        if (a.source == 'lexicon' and a.text.lower() == 'the' and not a.punct and b.phones
                and b.phones[0][-1:] in ('0', '1')):
            a.phones = ['DH', 'IY1']


def _number_token(tx: str) -> List[List[str]]:
    t = tables()
    words: List[List[str]] = []
    if tx[0] in '+-':
        if tx[0] == '-':
            words.append(_ph(t['words']['minus']))
        tx = tx[1:]
    pct = tx.endswith('%')
    if pct:
        tx = tx[:-1]
    m = re.fullmatch(r'([\d,]+)(?:\.(\d+))?(st|nd|rd|th)?', tx, re.I)
    if not m:
        return words
    ip, frac, suf = m.groups()
    if suf and not frac:
        words += number_phones(ip, ordinal=True)
    else:
        words += number_phones(ip)
        if frac:
            words.append(_destress(_ph(t['words']['point'])))      # engine: P OY0 N T inside numbers
            words += [_ph(t['cardinal'][int(c)]) for c in frac]
    if pct:
        words.append(_ph(t['words']['percent']))
    return words


def _money(tx: str) -> List[List[str]]:
    t = tables()
    sym = tx[0]
    one, many, cent1, cents = _CURRENCY.get(sym, _CURRENCY['$'])
    amt = tx[1:].strip()
    ip, _, frac = amt.partition('.')
    words: List[List[str]] = []
    n = int(ip.replace(',', '') or 0)
    c = int((frac + '00')[:2]) if frac and cent1 else 0
    if n or not c:
        words += number_phones(ip or '0')
        words.append(_ph(t['words'][one if n == 1 else many]))
    if c:
        cw = number_phones(str(c))
        if n:
            cw[0] = _destress(_ph(t['words']['and'])) + cw[0]      # engine: 'and fifty' is one word
        words += cw
        words.append(_ph(t['words'][cent1 if c == 1 else cents]))
    elif frac and not cent1:
        words.append(_ph(t['words']['point']))
        words += [_ph(t['cardinal'][int(d)]) for d in frac]
    return words


# =============================================================================================
# record stream
# =============================================================================================
def words_to_tokens(words: Iterable[Word], breaks: bool = True) -> List[str]:
    """Flatten words into the CART stage's record names: '#' before every word (the engine's
    word-boundary records) and, with ``breaks``, 'SIL' after phrase punctuation."""
    out: List[str] = []
    for w in words:
        out.append('#')
        out.extend(w.phones)
        if breaks and w.punct and w.punct != '-':
            out += ['#', 'SIL']
    out.append('#')
    return out
