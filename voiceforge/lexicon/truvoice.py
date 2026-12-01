"""User dictionary of L&H TruVoice (tv_enua.dll 6.0.0.10), docs/formats/lexicons.md §2.

Location: ``HKCU\\Software\\L&H\\TruVoice\\TextToSpeech\\Dictionary`` value ``ENGLISH`` (REG_SZ path,
read with a 256-byte buffer, ANSI) when it is set and the file loads; else ``english.dic`` in the
folder of the engine's registered ``InprocServer32`` (normally ``C:\\WINDOWS\\lhsp\\tv\\english.dic``).
Read once per process when the first engine instance starts (0x10078ce0 -> reader 0x1007f8a0).
After ``ILexPronounce::Add/Remove`` the engine writes the file when the lexicon interface is
released (0x10030670 -> 0x1000eb90): if the path did not come from the registry it first asks "Save
Lexicon in: <path> ?" in a message box (No opens a Save As dialog), then writes the file and stores
the path in the HKCU value above. Verified: with the value naming a VoiceForge-written file
(``sapi4render --reg-override``, no registry write) the stock engine says "zorbly" bit-identically
to "hello" when the file maps ZORBLY to ``HeLO1``. That per-user value is how VoiceForge makes
TruVoice use its file (:func:`voiceforge.lexicon.install_script`, no admin rights).

File format (verified with files written by the engine and read back by it): no header; for each
word ``WORD\\0PRON\\0`` (ANSI), words upper case and sorted (the reader upper-cases and qsorts them
anyway, 0x1007fa4c). Reader limits (0x1007f6a0): word shorter than 40 characters and letters only
(``isalpha``), pronunciation shorter than 40 characters and only the characters
``ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz12345@|~&``, at most 5000 words (0x1388).
A bad record is skipped after a message box naming the file (string 9), which would pop up inside
MS Agent, so VoiceForge never writes one.

Phoneme notation (one character per phoneme, case matters; mapped by adding each code through
``ILexPronounce::Add(CHARSET_ENGINEPHONETIC)`` and reading it back as IPA): see :data:`SYMBOLS`.
Stress: ``1`` (primary) or ``2`` (secondary) right AFTER the stressed vowel (``HeLO1`` = hello).
``ILexPronounce`` here only sees the user dictionary (Get of an ordinary word = NOTINLEX); Add also
takes IPA (stress marks and unknown symbols are dropped silently) and plain text ("sounds like",
converted by the engine's letter-to-sound rules).
"""
from __future__ import annotations

import os
import re
from typing import Iterable, Optional

from .common import FormatError, LexEntry, LexiconLocation, explicit_location, override_root, resolve_location

ENGINE = 'truvoice'
NOTATION = 'truvoice'
ALLOWED = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz12345@|~&'
MAX_LEN = 39            # word and pronunciation: strlen < 0x28
MAX_WORDS = 5000

#: TruVoice phoneme code -> (IPA, example). Codes the engine accepts but gives no IPA for are '?'.
SYMBOLS = {
    'a': ('æ', 'bat'), 'A': ('eɪ', 'bait'), 'b': ('u', 'boot'), 'c': ('ʊɹ', 'poor'), 'e': ('ɛ', 'bet'),
    'E': ('i', 'beat'), 'f': ('aʊ', 'bout'), 'g': ('ɔɹ', 'bore'), 'i': ('ɪ', 'bit'), 'I': ('aɪ', 'bite'),
    'k': ('ɛɹ', 'bear'), 'o': ('ɑ', 'bot'), 'O': ('oʊ', 'boat'), 'r': ('ɑɹ', 'bar'), 'u': ('ʊ', 'book'),
    'U': ('ju', 'cute'), 'v': ('ʌ', 'but'), 'w': ('ɔ', 'bought'), 'y': ('ɔɪ', 'boy'), '3': ('ɚ', 'bird'),
    '4': ('ɪɹ', 'beer'), '5': ('aɪɹ', 'fire'), '@': ('ə', 'about'), '|': ('ɨ', 'roses'),
    'B': ('b', 'bin'), 'C': ('tʃ', 'chin'), 'D': ('d', 'din'), 'F': ('f', 'fin'), 'G': ('ɡ', 'gin'),
    'H': ('h', 'hat'), 'J': ('dʒ', 'jam'), 'K': ('k', 'kin'), 'L': ('l', 'let'), 'M': ('m', 'met'),
    'N': ('n', 'net'), 'P': ('p', 'pin'), 'R': ('ɹ', 'red'), 'S': ('s', 'sin'), 'T': ('t', 'tin'),
    'V': ('v', 'van'), 'W': ('w', 'wet'), 'X': ('θ', 'thin'), 'Y': ('j', 'yet'), 'Z': ('z', 'zoo'),
    'd': ('ɦ', 'ahead'), 'j': ('ɫ', 'ball'), 'l': ('l̩', 'bottle'), 'm': ('m̩', 'rhythm'), 'n': ('n̩', 'button'),
    'q': ('ʔ', 'uh-oh'), 's': ('ʃ', 'shin'), 't': ('ɾ', 'butter'), 'x': ('ð', 'then'), 'z': ('ʒ', 'measure'),
    '~': ('ŋ', 'sing'), '1': ('ˈ', 'primary stress, after the vowel'), '2': ('ˌ', 'secondary stress, after the vowel'),
    '&': ('', 'word boundary'), 'h': ('?', 'accepted, meaning unknown'), 'p': ('?', 'accepted, meaning unknown'),
    'Q': ('?', 'accepted, meaning unknown'),
}
VOWEL_CODES = set('aAbcEefgiIkoOruUvwy345@|')     # vowel (and r-coloured vowel) codes

NOTATION_HELP = ('TruVoice phoneme letters, case matters, stress 1 after the stressed vowel, e.g. hello = H@LO1, '
                 'tomato = T@MA1tO. Vowels: a=bat A=bait E=beat e=bet i=bit I=bite o=bot O=boat u=book b=boot '
                 'v=but w=bought f=bout y=boy U=cute 3=bird @=about; consonants as letters, plus C=ch J=j '
                 's=sh z=zh X=th(in) x=th(en) ~=ng Y=y t=flap.')

_WORD_RE = re.compile(r'^[A-Za-z]+$')
# IPA -> TruVoice code, longest first
_IPA_SEQ = [('aɪɹ', '5'), ('aɪ', 'I'), ('ɑɪ', 'I'), ('eɪ', 'A'), ('oʊ', 'O'), ('əʊ', 'O'), ('aʊ', 'f'), ('ɑʊ', 'f'),
            ('ɔɪ', 'y'), ('ju', 'U'), ('ʊɹ', 'c'), ('ɔɹ', 'g'), ('ɛɹ', 'k'), ('eɹ', 'k'), ('ɑɹ', 'r'), ('ɪɹ', '4'),
            ('iɹ', '4'), ('tʃ', 'C'), ('dʒ', 'J'), ('l̩', 'l'), ('m̩', 'm'), ('n̩', 'n'), ('ɜɹ', '3'), ('əɹ', '3')]
_IPA_ONE = {'æ': 'a', 'ɛ': 'e', 'i': 'E', 'ɪ': 'i', 'ɑ': 'o', 'ɒ': 'o', 'a': 'o', 'ʊ': 'u', 'u': 'b', 'ʌ': 'v',
            'ɐ': 'v', 'ɔ': 'w', 'ɚ': '3', 'ɝ': '3', 'ɜ': '3', 'ə': '@', 'ɨ': '|', 'e': 'A', 'o': 'O',
            'b': 'B', 'd': 'D', 'f': 'F', 'g': 'G', 'ɡ': 'G', 'h': 'H', 'k': 'K', 'l': 'L', 'm': 'M', 'n': 'N',
            'p': 'P', 'ɹ': 'R', 'r': 'R', 's': 'S', 't': 'T', 'v': 'V', 'w': 'W', 'θ': 'X', 'j': 'Y', 'z': 'Z',
            'ɦ': 'd', 'ɫ': 'j', 'ʔ': 'q', 'ʃ': 's', 'ɾ': 't', 'ð': 'x', 'ʒ': 'z', 'ŋ': '~', 'ʧ': 'C', 'ʤ': 'J'}
_IPA_SKIP = set(' .-_ː:͡‿ʰ̃ˑ')
_STRESS = {'ˈ': '1', "'": '1', 'ˌ': '2', ',': '2'}


def word_problems(word: str) -> list[str]:
    if not word:
        return ['empty word']
    out = []
    if not _WORD_RE.match(word):
        out.append('%r: TruVoice accepts only letters A-Z in dictionary words' % word)
    if len(word) > MAX_LEN:
        out.append('%r: longer than %d letters' % (word, MAX_LEN))
    return out


def pron_problems(pron: str) -> list[str]:
    if not pron:
        return ['empty pronunciation']
    out = []
    bad = sorted(set(c for c in pron if c not in ALLOWED))
    if bad:
        out.append('%r: characters TruVoice does not accept: %s (allowed: %s)' % (pron, ' '.join(repr(c) for c in bad), ALLOWED))
    if len(pron) > MAX_LEN:
        out.append('%r: longer than %d characters' % (pron, MAX_LEN))
    return out


def to_ipa(pron: str) -> str:
    """Display IPA of a TruVoice pronunciation (stress digits become ˈ/ˌ before the vowel)."""
    codes: list[str] = []
    out: list[str] = []
    for c in pron:
        if c in '12':
            # the mark goes in front of the vowel it follows
            for k in range(len(codes) - 1, -1, -1):
                if codes[k] in VOWEL_CODES:
                    out[k] = ('ˈ' if c == '1' else 'ˌ') + out[k]
                    break
            continue
        codes.append(c)
        out.append(SYMBOLS.get(c, ('?', ''))[0])
    return ''.join(out)


def from_ipa(ipa: str) -> str:
    """Convert IPA to TruVoice codes (stress ˈ/ˌ becomes 1/2 after the next vowel). Raises
    ValueError naming symbols TruVoice has no code for."""
    s = str(ipa).strip().strip('/[]')
    out = []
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
        hit = next(((q, code) for q, code in _IPA_SEQ if s.startswith(q, i)), None)
        if hit is None and c in _IPA_ONE:
            hit = (c, _IPA_ONE[c])
        if hit is None:
            unknown.append(c)
            i += 1
            continue
        out.append(hit[1])
        if pending and hit[1] in VOWEL_CODES:
            out.append(pending)
            pending = ''
        i += len(hit[0])
    if unknown:
        raise ValueError('IPA symbol(s) TruVoice has no phoneme for: %s'
                         % ' '.join('%s (U+%04X)' % (u, ord(u)) for u in dict.fromkeys(unknown)))
    if not out:
        raise ValueError('no phonemes in %r' % ipa)
    return ''.join(out)


def parse(data: bytes) -> tuple[list[LexEntry], list[str]]:
    """Entries of an english.dic plus the records the engine would skip (with a message box)."""
    if not data:
        return [], []
    if b'\0' not in data:
        raise FormatError('not a TruVoice dictionary (no NUL-separated records)')
    parts = data.split(b'\0')
    if parts and parts[-1] == b'':
        parts = parts[:-1]
    problems = []
    if len(parts) % 2:
        problems.append('the file ends in the middle of a record (word %r has no pronunciation)' % parts[-1][:40])
        parts = parts[:-1]
    entries = []
    for k in range(0, len(parts), 2):
        word = parts[k].decode('latin-1')
        pron = parts[k + 1].decode('latin-1')
        for p in word_problems(word) + pron_problems(pron):
            problems.append('record %d: %s' % (k // 2 + 1, p))
        entries.append(LexEntry(word=word.upper(), pron=pron, ipa=to_ipa(pron), notation=NOTATION))
    if len(entries) > MAX_WORDS:
        problems.append('%d words: TruVoice reads only the first %d' % (len(entries), MAX_WORDS))
    return entries, problems


def serialize(entries: Iterable[LexEntry]) -> bytes:
    """english.dic bytes: upper-case words, sorted, de-duplicated (last wins). Raises ValueError for
    an entry the engine would refuse."""
    by_word: dict[str, LexEntry] = {}
    for e in entries:
        bad = word_problems(e.word) + pron_problems(e.pron)
        if bad:
            raise ValueError('; '.join(bad))
        by_word[e.word.upper()] = e
    if len(by_word) > MAX_WORDS:
        raise ValueError('%d words: TruVoice reads at most %d' % (len(by_word), MAX_WORDS))
    return b''.join(w.encode('ascii') + b'\0' + by_word[w].pron.encode('ascii') + b'\0' for w in sorted(by_word))


def _engine_folder() -> Optional[str]:
    try:
        from ..tv import registered_dll, installed_dll
    except ImportError:                                # pragma: no cover
        return None
    dll = registered_dll() or installed_dll()
    return os.path.dirname(dll) if dll else None


def registry_path() -> Optional[str]:
    """The ``HKCU\\Software\\L&H\\TruVoice\\TextToSpeech\\Dictionary`` ``ENGLISH`` value (read only)."""
    from .. import paths
    try:
        v = paths._reg_read('HKCU', r'Software\L&H\TruVoice\TextToSpeech\Dictionary', 'ENGLISH', view32=False)
    except Exception:                                 # pragma: no cover
        return None
    return os.path.expandvars(v) if v else None


REG_KEY = r'HKCU\Software\L&H\TruVoice\TextToSpeech\Dictionary'
REG_VALUE = 'ENGLISH'


def own_file() -> str:
    """VoiceForge's TruVoice dictionary (``<work>\\lexicon\\truvoice\\english.dic``): the file the
    per-user setup (:func:`voiceforge.lexicon.install_script`) points TruVoice at."""
    from .. import paths
    root = override_root()
    base = root if root else os.path.join(paths.work_dir(), 'lexicon')
    return os.path.join(base, ENGINE, 'english.dic')


def location(path: Optional[str] = None) -> LexiconLocation:
    """Where TruVoice keeps the user dictionary on this PC (see the module docstring).

    * HKCU value set to a file in an ordinary folder (e.g. after VoiceForge's setup): that file,
      edited in place, per user.
    * otherwise (value unset, or naming a file under C:\\Windows): the engine reads the default
      ``english.dic`` next to tv_enua.dll (programs without admin rights: their VirtualStore copy,
      when one exists). VoiceForge keeps edits in :func:`own_file` and ``install_script('truvoice')``
      writes the per-user registry setting (no admin rights) that makes TruVoice read that file."""
    if path:
        return explicit_location(ENGINE, path)
    root = override_root()
    if root:
        return explicit_location(ENGINE, os.path.join(root, ENGINE, 'english.dic'))
    from .common import is_virtualized_location
    reg = registry_path()
    folder = _engine_folder()
    notes = ['TruVoice reads the dictionary once per program start (close MS Agent programs for changes to take effect).',
             'At most %d words; words letters only and pronunciations shorter than %d characters.' % (MAX_WORDS, MAX_LEN + 1),
             'When a program adds words through the SAPI interface, TruVoice asks "Save Lexicon in ...?" and then '
             'records the file in %s (%s).' % (REG_KEY, REG_VALUE)]
    regd = {REG_KEY + '\\' + REG_VALUE: reg}
    if reg and not is_virtualized_location(reg):
        loc = explicit_location(ENGINE, reg)
        loc.override = False
        loc.scope = 'per-user'
        loc.registry = regd
        loc.notes = ['TruVoice reads this file for your Windows user (set in %s %s).' % (REG_KEY, REG_VALUE)] + notes
        return loc
    if not folder and not reg:
        loc = explicit_location(ENGINE, own_file())
        loc.notes = ['TruVoice is not installed; VoiceForge keeps the list for its own use.']
        return loc
    effective = reg or os.path.join(folder, 'english.dic')
    note = ('TruVoice reads %s, which only an administrator can change. VoiceForge keeps your edits in %s; '
            'install_script("truvoice") writes a .cmd that sets %s %s to that file for your Windows user '
            '(no admin rights needed), after which VoiceForge edits it directly.' % (effective, own_file(), REG_KEY, REG_VALUE))
    return resolve_location(ENGINE, effective, 'per-user' if reg else 'per-machine', needs_admin=False,
                            registry=regd, notes=notes, staged=own_file(), install_note=note)


def read(path: str) -> tuple[list[LexEntry], list[str]]:
    if not os.path.isfile(path):
        return [], []
    with open(path, 'rb') as f:
        return parse(f.read())


__all__ = ['ENGINE', 'NOTATION', 'NOTATION_HELP', 'ALLOWED', 'SYMBOLS', 'MAX_LEN', 'MAX_WORDS', 'REG_KEY', 'REG_VALUE',
           'word_problems', 'pron_problems', 'to_ipa', 'from_ipa', 'parse', 'serialize', 'registry_path', 'own_file',
           'location', 'read']
