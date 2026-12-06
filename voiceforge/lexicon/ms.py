"""User lexicon of the Microsoft SAPI 4 engine (msttssyn.dll 4.0.4.2512: Sam, Mary, Mike and every
voice made with VoiceForge), docs/formats/lexicons.md §1.

Location: ``<engine folder>\\Lex\\<GetUserNameA()>.lex``. The engine takes the folder from its own
module path (0x6367e6d7), builds the name with ``"%s\\Lex\\%s.lex"`` (string 0x6371c578), loads it
when the first engine instance starts (0x636751e0) and, when words were added or removed through
``ILexPronounce``, writes it back when the last instance is released (0x6367561a, which first does
``CreateDirectoryA("<folder>\\Lex")``). ``delttsul.exe`` (run by the voice uninstallers) reads
``HKLM\\Software\\Microsoft\\MSTTS\\InstallDir``, deletes every file in ``<InstallDir>\\Lex`` and
removes the folder. The engine never reads the registry for it.

File format (ASCII, CRLF), all verified by loading files into the real engine:

    [MSTTSUSERLEXVER100]\\r\\n
    WORD<TAB>PH PH PH \\r\\n          one line per word, words in increasing _stricmp order

* WORD: letters A-Z/a-z and ``- ' .`` only (0x636750ad). The engine writes upper case.
* PH: ARPAbet phones (the CMU set): vowels AA AE AH AO AW AY EH ER EY IH IY OW OY UH UW with an
  optional stress digit 0 or 1, consonants B CH D DH F G HH JH K L M N NG P R S SH T TH V W Y Z ZH.
  The loader also accepts AX and DX. Separated by spaces; the engine writes a trailing space.
* ONE bad line makes the engine ignore the whole file (0x636754dc frees everything and returns
  E_FAIL): a digit or space in a word, an unknown phone, a stress digit on a consonant, a duplicate
  or out-of-order word, a line ending without CR, and stress 2 (secondary stress) in most positions
  (``B IY2`` and ``AE2 B`` are rejected, ``Z IY2 B R AH0`` happens to load; every vowel was tried).
  The engine's own ``ILexPronounce::Add`` writes 2 for IPA "ˌ" and then cannot read its own file
  back, losing every user word.
  :func:`problems` reports exactly these cases and :func:`serialize` never writes them.

``ILexPronounce`` on this engine (sapi4render ``lex``): Add takes IPA only (CHARSET_IPAPHONETIC, else
E_INVALIDARG), does not replace an existing word (returns 0x00040806), Get returns IPA for ANY word
(user lexicon, then the built-in lexicon/letter-to-sound rules), ``ILexPronounce2::GetFrom`` with
dwLex 2 = the user lexicon only and 8 = the built-in pronunciation.
"""
from __future__ import annotations

import os
import re
from typing import Iterable, Optional

from .common import FormatError, LexEntry, LexiconLocation, explicit_location, override_root, resolve_location

ENGINE = 'microsoft'
NOTATION = 'arpabet'
HEADER = b'[MSTTSUSERLEXVER100]\r\n'

VOWELS = ('AA', 'AE', 'AH', 'AO', 'AW', 'AY', 'EH', 'ER', 'EY', 'IH', 'IY', 'OW', 'OY', 'UH', 'UW')
CONSONANTS = ('B', 'CH', 'D', 'DH', 'F', 'G', 'HH', 'JH', 'K', 'L', 'M', 'N', 'NG', 'P', 'R', 'S', 'SH', 'T',
              'TH', 'V', 'W', 'Y', 'Z', 'ZH')
#: also accepted by the engine's loader (verified), never written by VoiceForge
LOADER_EXTRA = ('AX', 'DX')

_WORD_RE = re.compile(r"^[A-Za-z'.\-]+$")
_TOKEN_RE = re.compile(r'^([A-Z]+)([0-9]?)$')

NOTATION_HELP = ('ARPAbet phones separated by spaces, vowels with stress 1 (stressed) or 0, e.g. '
                 'tomato = T AH0 M AA1 T OW0. Vowels: AA AE AH AO AW AY EH ER EY IH IY OW OY UH UW; '
                 'consonants: B CH D DH F G HH JH K L M N NG P R S SH T TH V W Y Z ZH.')

# ARPAbet -> IPA for display (stress mark before the vowel)
_TO_IPA = {'AA': 'ɑ', 'AE': 'æ', 'AH': 'ʌ', 'AO': 'ɔ', 'AW': 'aʊ', 'AY': 'aɪ', 'EH': 'ɛ', 'ER': 'ɝ', 'EY': 'eɪ',
           'IH': 'ɪ', 'IY': 'i', 'OW': 'oʊ', 'OY': 'ɔɪ', 'UH': 'ʊ', 'UW': 'u', 'AX': 'ə', 'DX': 'ɾ',
           'B': 'b', 'CH': 'tʃ', 'D': 'd', 'DH': 'ð', 'F': 'f', 'G': 'ɡ', 'HH': 'h', 'JH': 'dʒ', 'K': 'k', 'L': 'l',
           'M': 'm', 'N': 'n', 'NG': 'ŋ', 'P': 'p', 'R': 'ɹ', 'S': 's', 'SH': 'ʃ', 'T': 't', 'TH': 'θ', 'V': 'v',
           'W': 'w', 'Y': 'j', 'Z': 'z', 'ZH': 'ʒ'}

# IPA -> ARPAbet. The single symbols are the engine's own table (msttssyn 0x6369e5e0 -> 0x6369e498,
# verified through ILexPronounce::Add); the sequences and the symbols marked "extra" are common IPA
# spellings the engine itself rejects, mapped to the nearest phone.
_IPA_SEQ = [('aɪɹ', 'AY R'), ('ɑɪ', 'AY'), ('aɪ', 'AY'), ('ɑʊ', 'AW'), ('aʊ', 'AW'), ('ɔɪ', 'OY'), ('eɪ', 'EY'),
            ('oʊ', 'OW'), ('əʊ', 'OW'), ('tʃ', 'CH'), ('dʒ', 'JH'), ('ɜɹ', 'ER'), ('əɹ', 'ER'), ('ɝ', 'ER'),
            ('ɜ', 'ER'), ('l̩', 'AH L'), ('n̩', 'AH N'), ('m̩', 'AH M')]
_IPA_ONE = {'ɔ': 'AO', 'ɑ': 'AA', 'æ': 'AE', 'ɪ': 'IH', 'i': 'IY', 'ʊ': 'UH', 'u': 'UW', 'ɛ': 'EH', 'ɚ': 'ER',
            'ʌ': 'AH', 'ə': 'AH', 'e': 'EY', 'o': 'OW', 'p': 'P', 'b': 'B', 't': 'T', 'd': 'D', 'ɾ': 'T', 'k': 'K',
            'g': 'G', 'ɡ': 'G', 'f': 'F', 'v': 'V', 's': 'S', 'z': 'Z', 'θ': 'TH', 'ð': 'DH', 'ʃ': 'SH', 'ʒ': 'ZH',
            'l': 'L', 'ɫ': 'L', 'ɹ': 'R', 'r': 'R', 'j': 'Y', 'w': 'W', 'h': 'HH', 'ɦ': 'HH', 'm': 'M', 'n': 'N',
            'ŋ': 'NG', 'ʤ': 'JH', 'ʧ': 'CH',
            # extra (not in the engine table)
            'ɒ': 'AA', 'a': 'AA', 'ɐ': 'AH', 'ɨ': 'IH', 'ʉ': 'UW', 'y': 'IY', 'x': 'K', 'ʍ': 'W'}
_IPA_SKIP = set(' .-_ː:͡‿ʰ̃ˑ‍')
_STRESS = {'ˈ': '1', "'": '1', 'ˌ': '0', ',': '0'}


# =============================================================================================
# phones
# =============================================================================================
def tokens(pron: str) -> list[str]:
    """Upper-cased phone tokens of a pronunciation string."""
    return [t for t in str(pron).upper().split() if t]


def phone_problems(pron: str, strict: bool = True) -> list[str]:
    """Why the engine would reject ``pron`` (empty list = fine). ``strict``: also refuse the
    loader-only phones AX/DX and an empty pronunciation (VoiceForge never writes those)."""
    out = []
    unknown: list[str] = []
    toks = tokens(pron)
    if not toks and strict:
        out.append('empty pronunciation')
    for t in toks:
        m = _TOKEN_RE.match(t)
        if not m:
            unknown.append(t)
            continue
        base, digit = m.groups()
        if base in VOWELS or (not strict and base == 'AX'):
            if digit == '2':
                out.append('%s: secondary stress (2) makes the engine ignore the whole lexicon (in most positions); use 0 or 1' % t)
            elif digit not in ('', '0', '1'):
                out.append('%s: stress must be 0 or 1' % t)
        elif base in CONSONANTS or (not strict and base == 'DX'):
            if digit:
                out.append('%s: consonants take no stress digit' % t)
        else:
            unknown.append(t)
    if unknown:                                      # one message: each bad token once, the phone list once
        names = list(dict.fromkeys(unknown))
        out.append('%s %s of this engine (%s)'
                   % (', '.join('%r' % t for t in names), 'is not a phone' if len(names) == 1 else 'are not phones',
                      ' '.join(VOWELS + CONSONANTS)))
    return out


def normalize_phones(pron: str) -> str:
    """Canonical stored form: upper case, single spaces, secondary stress 2 -> 0, AX -> AH0,
    DX -> T. Raises ValueError for anything the engine cannot read."""
    out = []
    for t in tokens(pron):
        if t == 'AX':
            t = 'AH0'
        elif t == 'DX':
            t = 'T'
        m = _TOKEN_RE.match(t)
        if m and m.group(1) in VOWELS and m.group(2) == '2':
            t = m.group(1) + '0'
        out.append(t)
    s = ' '.join(out)
    bad = phone_problems(s)
    if bad:
        raise ValueError('; '.join(bad))
    return s


def word_problems(word: str) -> list[str]:
    """Why the engine would reject ``word`` (letters and - ' . only, 0x636750ad)."""
    if not word:
        return ['empty word']
    if not _WORD_RE.match(word):
        bad = sorted(set(c for c in word if not re.match(r"[A-Za-z'.\-]", c)))
        return ['%r: the Microsoft engine accepts only letters A-Z and - \' . in words (not %s)'
                % (word, ' '.join(repr(c) for c in bad))]
    return []


#: Longest word the engine's text front end still looks up in the user lexicon (measured with
#: random letter strings and the segment dump: 593 letters are spoken with the user's pronunciation,
#: 594 and more are spelled out or dropped). The file itself still loads.
MAX_SPOKEN_WORD = 593
#: A word in the text that STARTS with more than this many copies of one letter (``CCCCCCCCCC``,
#: ``CCCCCCCCCCCD``) is skipped by the front end, so the user pronunciation is never used (measured:
#: 9 work, 10 do not, for C, Z and B; ``DCCCCCCCCCCC``, ``ACCCCCCCCCCD`` and ``ccccCCCCCC`` are used).
MAX_SAME_LETTERS = 9
_RUN_RE = re.compile(r'^([A-Za-z])\1{%d,}' % MAX_SAME_LETTERS, re.I)


def word_warnings(word: str) -> list[str]:
    """Why the engine would store ``word`` but not use it in speech (the file still loads, so these
    are not :func:`word_problems`). Empty list = no known reason."""
    out = []
    if len(word) > MAX_SPOKEN_WORD:
        out.append('%d letters: the Microsoft engine only uses user words of up to %d letters in speech (longer '
                   'ones are spelled out or dropped)' % (len(word), MAX_SPOKEN_WORD))
    m = _RUN_RE.match(word)
    if m:
        out.append('%r starts with %d or more copies of the same letter: the Microsoft engine skips a word written '
                   'like that in text, so this pronunciation would not be used' % (word[:40], MAX_SAME_LETTERS + 1))
    return out


def phones_to_ipa(pron: str) -> str:
    """Display IPA for an ARPAbet pronunciation (stress mark ˈ before vowels with stress 1)."""
    out = []
    for t in tokens(pron):
        m = _TOKEN_RE.match(t)
        if not m:
            out.append('?')
            continue
        base, digit = m.groups()
        sym = _TO_IPA.get(base, '?')
        if base == 'AH' and digit == '0':
            sym = 'ə'
        elif base == 'ER' and digit == '0':
            sym = 'ɚ'
        out.append(('ˈ' if digit == '1' else '') + sym)
    return ''.join(out)


def ipa_to_phones(ipa: str) -> str:
    """Convert IPA to the engine's ARPAbet (vowels get 1 after ˈ or ', else 0).

    Follows the engine's own IPA table (verified with ``ILexPronounce::Add``), plus common IPA
    spellings the engine rejects (``aɪ``, ``eɪ``, ``oʊ``, ``tʃ``, ``dʒ``, ``ɝ``, ``ɒ``...). Secondary
    stress ˌ becomes 0 (the engine cannot store 2). Raises ValueError naming unknown symbols."""
    s = str(ipa).strip().strip('/[]')
    out: list[str] = []
    pending = ''
    unknown = []
    i = 0
    while i < len(s):
        c = s[i]
        if c in _STRESS:
            pending = _STRESS[c]
            i += 1
            continue
        if c in _IPA_SKIP:
            i += 1
            continue
        hit = None
        for seq, ph in _IPA_SEQ:
            if s.startswith(seq, i):
                hit = (seq, ph)
                break
        if hit is None and c in _IPA_ONE:
            hit = (c, _IPA_ONE[c])
        if hit is None:
            unknown.append(c)
            i += 1
            continue
        for ph in hit[1].split():
            if ph in VOWELS:
                out.append(ph + (pending or '0'))
                pending = ''
            else:
                out.append(ph)
        i += len(hit[0])
    if unknown:
        raise ValueError('IPA symbol(s) the Microsoft engine has no phone for: %s'
                         % ' '.join('%s (U+%04X)' % (u, ord(u)) for u in dict.fromkeys(unknown)))
    if not out:
        raise ValueError('no phones in %r' % ipa)
    return ' '.join(out)


# =============================================================================================
# file
# =============================================================================================
def _sort_key(word: str) -> str:
    return word.lower()


def parse(data: bytes) -> tuple[list[LexEntry], list[str]]:
    """Entries of a ``.lex`` file plus the problems that would make the engine ignore the file
    (empty list = the engine loads it). Tolerant: every readable line becomes an entry."""
    problems = []
    if not data:
        return [], []
    if not data.startswith(HEADER):
        if data.startswith(HEADER.rstrip(b'\r\n')):
            problems.append('header line must end with CR LF')
        else:
            raise FormatError('not a Microsoft TTS user lexicon (no [MSTTSUSERLEXVER100] header)')
    text = data.decode('latin-1')
    body = text.split('\n', 1)[1] if '\n' in text else ''
    entries: list[LexEntry] = []
    prev = None
    for n, raw in enumerate(body.split('\n'), start=2):
        if raw == '':
            continue
        if not raw.endswith('\r'):
            problems.append('line %d does not end with CR LF' % n)
        line = raw.rstrip('\r')
        if '\t' not in line:
            problems.append('line %d has no TAB between word and pronunciation' % n)
            continue
        word, pron = line.split('\t', 1)
        for p in word_problems(word) + phone_problems(pron, strict=False):
            problems.append('line %d: %s' % (n, p))
        if prev is not None and _sort_key(word) <= _sort_key(prev):
            problems.append('line %d: %r is %s %r (words must be in increasing order, no duplicates)'
                            % (n, word, 'the same word as' if _sort_key(word) == _sort_key(prev) else 'out of order after', prev))
        prev = word
        entries.append(LexEntry(word=word, pron=' '.join(tokens(pron)), ipa=phones_to_ipa(pron), notation=NOTATION))
    return entries, problems


def serialize(entries: Iterable[LexEntry]) -> bytes:
    """The ``.lex`` bytes the engine loads: header, words upper-cased, sorted, de-duplicated (last
    one wins), pronunciations normalised, trailing space and CRLF like the engine's own writer.
    Raises ValueError for an entry the engine could not read."""
    by_key: dict[str, LexEntry] = {}
    for e in entries:
        bad = word_problems(e.word)
        if bad:
            raise ValueError('; '.join(bad))
        by_key[_sort_key(e.word)] = e
    lines = [HEADER]
    for k in sorted(by_key):
        e = by_key[k]
        try:
            ph = normalize_phones(e.pron)
        except ValueError as ex:
            raise ValueError('%s: %s' % (e.word, ex)) from None
        lines.append(('%s\t%s \r\n' % (e.word.upper(), ph)).encode('ascii'))
    return b''.join(lines)


# =============================================================================================
# location
# =============================================================================================
def user_name() -> str:
    """The name the engine puts in the file name (``GetUserNameA``; ANSI)."""
    if os.name == 'nt':
        try:
            import ctypes
            buf = ctypes.create_string_buffer(257)
            n = ctypes.c_ulong(257)
            if ctypes.windll.advapi32.GetUserNameA(buf, ctypes.byref(n)):
                return buf.value.decode('mbcs', 'replace')
        except (OSError, AttributeError):          # pragma: no cover - no advapi32
            pass
    return os.environ.get('USERNAME') or os.environ.get('USER') or 'user'


def lex_dir_for_engine(engine_dir: str) -> str:
    """``<engine folder>\\Lex``: the folder of a given msttssyn.dll copy (or ``--voice-dir`` folder,
    since sapi4render redirects the engine's module path there)."""
    return os.path.join(engine_dir, 'Lex')


def location(path: Optional[str] = None) -> LexiconLocation:
    """Where the Microsoft engine keeps this user's words (see the module docstring)."""
    if path:
        return explicit_location(ENGINE, path)
    root = override_root()
    if root:
        return explicit_location(ENGINE, os.path.join(root, ENGINE, user_name() + '.lex'))
    from .. import paths
    eng_dir = paths.installed_ms_engine_dir()
    reg = {}
    try:
        inst = paths._reg_read('HKLM', r'Software\Microsoft\MSTTS', 'InstallDir')
    except Exception:                                 # pragma: no cover - registry unavailable
        inst = None
    if inst:
        reg[r'HKLM\Software\Microsoft\MSTTS\InstallDir'] = inst
    notes = ['One file per Windows user name (%s.lex); no registry is involved.' % user_name(),
             'The engine reads it once, when the first program starts a Microsoft voice: close MS Agent '
             'programs (and VoiceForge previews) for changes to take effect.',
             'A single bad line makes the engine ignore the whole file; VoiceForge never writes one.',
             'Uninstalling a Microsoft voice runs delttsul.exe, which deletes the Lex folder (back up your words).']
    if not eng_dir:
        ext = paths.extracted_msttssyn_dll()
        if not ext:
            loc = explicit_location(ENGINE, os.path.join(paths.work_dir(), 'lexicon', ENGINE, user_name() + '.lex'))
            loc.notes = ['The Microsoft engine is not installed; VoiceForge keeps the list for its own renders.']
            return loc
        eng_dir = os.path.dirname(ext)
        notes.insert(0, 'Engine not installed: this is the Lex folder of the pack copy that VoiceForge uses.')
    real = os.path.join(lex_dir_for_engine(eng_dir), user_name() + '.lex')
    loc = resolve_location(ENGINE, real, 'per-user', needs_admin=True, registry=reg, notes=notes)
    if loc.virtualized is False and loc.staged_path:
        loc.notes.insert(1, 'Windows does not virtualize this folder, so programs running without admin rights '
                            '(MS Agent) can read these words but cannot save new ones through the engine.')
    elif loc.virtual_path:
        loc.notes.insert(1, 'Programs without admin rights read their per-user copy %s when it exists.' % loc.virtual_path)
    if not loc.staged_path:
        loc.needs_admin = False
    return loc


def read(path: str) -> tuple[list[LexEntry], list[str]]:
    """Entries and problems of the lexicon file at ``path`` (missing file = empty)."""
    if not os.path.isfile(path):
        return [], []
    with open(path, 'rb') as f:
        return parse(f.read())


__all__ = ['ENGINE', 'NOTATION', 'NOTATION_HELP', 'HEADER', 'VOWELS', 'CONSONANTS', 'tokens', 'phone_problems',
           'normalize_phones', 'word_problems', 'word_warnings', 'MAX_SPOKEN_WORD', 'MAX_SAME_LETTERS', 'phones_to_ipa', 'ipa_to_phones', 'parse', 'serialize', 'user_name',
           'lex_dir_for_engine', 'location', 'read']
