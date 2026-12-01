"""User words for L&H TTS3000 (lhsapi30.dll + ttsmgr32.dll + ttsdct32.dll), docs/formats/lexicons.md §3.

What the engine does (traced with ``sapi4render lex --apitrace``, code in LHSAPI30.DLL):

* Every engine instance builds a scratch dictionary when it starts (CMode::InitEngine 0x1002b4b7 ->
  0x10027e31): it writes ``%WINDIR%\\TEMP\\~LHSAPI.DCT`` and ``%WINDIR%\\LHSP\\U<n>.TMP`` (a text
  header ``[Header] Dictionary Name=U<n> / Language= / Description=Default Dictionary / [Data]``),
  compiles the TMP into ``%WINDIR%\\LHSP\\U<n>.DCB`` with the TTS manager (ttsdct32 GenerateUDct, which
  also creates ``\\sXXX.`` scratch files from ``tmpnam()`` in the root of the current drive), loads
  the DCB, and then DELETES both files (OpenFile OF_DELETE). ``ILexPronounce::Add/Remove`` edit that
  in-memory dictionary, so words added through SAPI are gone when the engine instance is released.
  Get returns only words added in the same session (other words: E_INVALIDARG); IPA is not
  accepted (E_INVALIDARG); the notation is the language's L&H phonetic alphabet, the same strings
  ``ITTSCentral::Phoneme`` returns (British English hello = ``hE.'lo&U``), and Add does not check it
  (a wrong string can make the whole sentence silent).
* Permanent dictionaries are compiled ``.dcb`` files named in the registry and loaded at every
  start: ``HKLM\\SOFTWARE\\L&H\\TTS\\SAPI\\USERDICT`` value ``Default`` and
  ``HKLM\\SOFTWARE\\L&H\\TTS\\V6.0\\SAPI\\USERDICT`` value ``<language name>`` (read with KEY_READ at
  0x1002b96e / 0x1002bab2). They are made with the L&H Lexicon editor (``ITTSDialogs::LexiconDlg``,
  ``<Lng>lxd60.dll``). Writing that registry key needs admin rights (programs without them get a
  per-user virtualized copy of HKLM\\SOFTWARE). VoiceForge does not build ``.dcb`` files yet (the
  [Data] syntax of the source is not decoded).

So VoiceForge keeps TTS3000 words in its own per-user list (``<work dir>\\lexicon\\tts3000\\
<language>.json``) and adds them to the engine through ``ILexPronounce`` in every VoiceForge render
that uses this module (:func:`voiceforge.lexicon.test`). MS Agent does not see them.
"""
from __future__ import annotations

import json
import os
import re
from typing import Iterable, Optional

from .common import FormatError, LexEntry, LexiconLocation, explicit_location, override_root

ENGINE = 'tts3000'
NOTATION = 'lh-phonetic'
FORMAT = 'voiceforge.lexicon.tts3000/1'
DEFAULT_LANGUAGE = 'British English'
MAX_LEN = 100

NOTATION_HELP = ("The language's L&H phonetic codes as TTS3000 itself writes them (VoiceForge shows the engine's "
                 "version of any word with lookup): ' before the stressed syllable, . between syllables, & joins "
                 "diphthongs. British English: hello = hE.'lo&U, tomato = t$.'mA.to&U.")

#: SAPI 4 VOICEPARTOFSPEECH values
POS_NAMES = ('unknown', 'noun', 'verb', 'adverb', 'adjective', 'propernoun', 'pronoun', 'conjunction', 'cardinal',
             'ordinal', 'determiner', 'quantifier', 'punctuation', 'contraction', 'interjection', 'abbreviation',
             'preposition')
_PRON_RE = re.compile(r'^[!-~]+$')


def pos_code(pos: Optional[str]) -> int:
    """VOICEPARTOFSPEECH number for a part-of-speech name ('' / None = unknown)."""
    if pos is None or pos == '':
        return 0
    if isinstance(pos, int) or str(pos).isdigit():
        n = int(pos)
        if 0 <= n < len(POS_NAMES):
            return n
    p = str(pos).strip().lower().replace(' ', '').replace('_', '')
    if p in POS_NAMES:
        return POS_NAMES.index(p)
    raise ValueError('unknown part of speech %r (use one of: %s)' % (pos, ', '.join(POS_NAMES)))


def word_problems(word: str) -> list[str]:
    if not word or not word.strip():
        return ['empty word']
    if any(c in word for c in '\t\r\n'):
        return ['%r: no tabs or line breaks in a word' % word]
    if len(word) > MAX_LEN:
        return ['%r: longer than %d characters' % (word, MAX_LEN)]
    return []


def pron_problems(pron: str) -> list[str]:
    if not pron:
        return ['empty pronunciation']
    if not _PRON_RE.match(pron):
        return ['%r: L&H phonetic codes are printable ASCII without spaces' % pron]
    if len(pron) > MAX_LEN:
        return ['%r: longer than %d characters' % (pron, MAX_LEN)]
    return []


def _safe(language: str) -> str:
    return re.sub(r'[^A-Za-z0-9 _-]', '_', language).strip() or 'default'


def location(path: Optional[str] = None, language: str = DEFAULT_LANGUAGE) -> LexiconLocation:
    """VoiceForge's TTS3000 word list for ``language`` (the engine itself keeps none, see above)."""
    if path:
        return explicit_location(ENGINE, path)
    root = override_root()
    if root:
        loc = explicit_location(ENGINE, os.path.join(root, ENGINE, _safe(language) + '.json'))
    else:
        from .. import paths
        p = os.path.join(paths.work_dir(), 'lexicon', ENGINE, _safe(language) + '.json')
        loc = explicit_location(ENGINE, p)
        loc.override = False
    loc.scope = 'session'
    loc.registry = {r'HKLM\SOFTWARE\L&H\TTS\V6.0\SAPI\USERDICT\%s' % language: _reg(r'SOFTWARE\L&H\TTS\V6.0\SAPI\USERDICT', language),
                    r'HKLM\SOFTWARE\L&H\TTS\SAPI\USERDICT\Default': _reg(r'SOFTWARE\L&H\TTS\SAPI\USERDICT', 'Default')}
    loc.needs_admin = True
    loc.notes = ['TTS3000 forgets words added through SAPI when the voice is closed; VoiceForge keeps this list and '
                 'applies it to its own renders and tests.',
                 'MS Agent only sees permanent TTS3000 dictionaries: compiled .dcb files made with the L&H Lexicon '
                 'editor and named in HKLM\\SOFTWARE\\L&H\\TTS\\V6.0\\SAPI\\USERDICT (needs admin rights).',
                 'The engine does not check pronunciations; test each word (a wrong code can silence the sentence).']
    return loc


def _reg(key: str, value: str) -> Optional[str]:
    from .. import paths
    try:
        return paths._reg_read('HKLM', key, value)
    except Exception:                                 # pragma: no cover
        return None


def parse(data: bytes) -> tuple[list[LexEntry], list[str]]:
    if not data.strip():
        return [], []
    try:
        d = json.loads(data.decode('utf-8'))
    except (ValueError, UnicodeDecodeError) as e:
        raise FormatError('not a VoiceForge TTS3000 word list: %s' % e) from e
    if not isinstance(d, dict) or d.get('format') != FORMAT:
        raise FormatError('not a VoiceForge TTS3000 word list (format %r)' % (d.get('format') if isinstance(d, dict) else None))
    entries, problems = [], []
    items = d.get('entries', [])
    if not isinstance(items, list):
        raise FormatError('not a VoiceForge TTS3000 word list (entries is not a list)')
    for k, e in enumerate(items):
        if not isinstance(e, dict):
            problems.append('entry %d: not a word entry' % (k + 1))
            continue
        word, pron, pos = str(e.get('word', '')), str(e.get('pron', '')), str(e.get('pos', '') or '')
        for p in word_problems(word) + pron_problems(pron):
            problems.append('entry %d: %s' % (k + 1, p))
        if pos:
            try:
                pos_code(pos)
            except ValueError as ex:
                problems.append('entry %d: %s' % (k + 1, ex))
        entries.append(LexEntry(word=word, pron=pron, pos=pos, notation=NOTATION))
    return entries, problems


def serialize(entries: Iterable[LexEntry], language: str = DEFAULT_LANGUAGE) -> bytes:
    by_word: dict[str, LexEntry] = {}
    for e in entries:
        bad = word_problems(e.word) + pron_problems(e.pron)
        if bad:
            raise ValueError('; '.join(bad))
        if e.pos:
            pos_code(e.pos)
        by_word[e.word.lower()] = e
    out = {'format': FORMAT, 'language': language,
           'entries': [{'word': by_word[k].word, 'pron': by_word[k].pron, 'pos': by_word[k].pos} for k in sorted(by_word)]}
    return (json.dumps(out, ensure_ascii=False, indent=1) + '\n').encode('utf-8')


def read(path: str) -> tuple[list[LexEntry], list[str]]:
    if not os.path.isfile(path):
        return [], []
    with open(path, 'rb') as f:
        return parse(f.read())


def default_voice(language: str = DEFAULT_LANGUAGE) -> str:
    """The stock male voice of a TTS3000 language, e.g. 'Adult Male #1 British English (L&H)'."""
    return 'Adult Male #1 %s (L&H)' % language


def strip_boundaries(phon: str) -> str:
    """An engine phoneme string for one word without the sentence/word boundary marks (# _)."""
    return phon.strip().strip('#').strip('_').replace('_', ' ').strip()


__all__ = ['ENGINE', 'NOTATION', 'NOTATION_HELP', 'DEFAULT_LANGUAGE', 'POS_NAMES', 'pos_code', 'word_problems',
           'pron_problems', 'location', 'parse', 'serialize', 'read', 'default_voice', 'strip_boundaries']
