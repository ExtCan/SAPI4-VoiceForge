"""Pronunciation dictionaries of the original engines (ARCHITECTURE.md §15, docs/formats/lexicons.md).

Add your own words (names, made-up words, a different way to say "tomato") so that Sam/Mary/Mike
and your Microsoft voices, L&H TruVoice and L&H TTS3000 say them the way you want::

    from voiceforge import lexicon
    lexicon.location('microsoft')                       # where the words live, scope, admin rights
    lexicon.add_word('microsoft', 'Zorbly', 'Z AO1 R B L IY0')
    lexicon.add_word('microsoft', 'tomato', 'təˈmɑːtoʊ', ipa=True)
    lexicon.list_words('microsoft')
    r = lexicon.test('truvoice', 'Zorbly', 'ZwR1BLE')   # render with a candidate, nothing saved
    lexicon.export_csv('microsoft', 'words.csv'); lexicon.import_csv('truvoice', 'words.csv')

Where each engine keeps the words, and what that means (see ``location(engine).notes``):

* **microsoft**: ``<engine folder>\\Lex\\<user>.lex``: per Windows user, a text file. Without admin
  rights (MS Agent, VoiceForge) Windows keeps the user's copy in ``%LOCALAPPDATA%\\VirtualStore``.
  Read when the first program starts a Microsoft voice. MS Agent uses these words.
* **truvoice**: ``english.dic`` next to tv_enua.dll (or the path in ``HKCU\\Software\\L&H\\TruVoice\\
  TextToSpeech\\Dictionary``): one per machine, per-user VirtualStore copy without admin rights. MS
  Agent uses these words.
* **tts3000**: the engine forgets words added through SAPI when the voice closes; VoiceForge keeps
  its own per-user list and applies it to its renders. MS Agent does not see these words.

Writes go only to the user's dictionary files, only when a function that changes something is
called, after a backup (``<work dir>\\lexicon\\backups``: the newest 30 per engine, plus the state
from before VoiceForge's first change, which is never deleted). An import that replaces the
dictionary never leaves it empty and asks for ``confirm=True`` when rows were skipped; a restore
checks the whole backup first. ``VOICEFORGE_LEXICON_DIR`` (or the ``location=`` argument) redirects
everything to other files; tests use that. Testing and looking up words run the engine in a sandbox
(``sapi4render lex --overlay --sandbox``): the real dictionaries are never opened for writing there.
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from ..errors import EngineError, FormatError, ValidationError
from . import ms, truvoice, tts3000
from .common import (ENGINE_IDS, ENV_ROOT, KEEP_BACKUPS, PARAM_HELP, ConfirmationRequired, LexEntry, LexiconError,
                     LexiconLocation, check_or_raise, csv_rows, engine_id, entries_to_csv, list_backups, make_backup,
                     original_backup, pin_original, write_atomic)

log = logging.getLogger('voiceforge.lexicon')

_MOD = {'microsoft': ms, 'truvoice': truvoice, 'tts3000': tts3000}
_NAMES = {'microsoft': 'Microsoft (Sam, Mary, Mike and your MS voices)', 'truvoice': 'L&H TruVoice (American English)',
          'tts3000': 'L&H TTS3000'}


@dataclass
class TestResult:
    """What :func:`test` rendered. ``spoken``: the phones the engine actually used for the whole
    text (Microsoft engine: from its synthesis segments; None for the L&H engines)."""
    engine: str
    word: str
    text: str
    pron: str
    ipa: str
    pcm: np.ndarray
    rate: int
    voice: str
    wav_path: Optional[str] = None
    spoken: Optional[str] = None
    warnings: list = field(default_factory=list)

    @property
    def seconds(self) -> float:
        return len(self.pcm) / float(self.rate) if self.rate else 0.0


# =============================================================================================
# engines and locations
# =============================================================================================
def engines() -> list[dict]:
    """The three engines with their dictionary location and notation (no engine is started).

    Keys: id, name, notation, notation_help, available, persistent (words survive a restart),
    agent (MS Agent uses the words), location (:class:`LexiconLocation` as dict)."""
    from .. import paths
    out = []
    for e in ENGINE_IDS:
        try:
            loc = location(e).to_dict()
        except Exception as ex:                       # a broken work folder etc.: still list the engine
            loc = {'error': str(ex)}
        if e == 'microsoft':
            avail = bool(paths.installed_ms_engine_dir() or paths.extracted_msttssyn_dll())
        elif e == 'truvoice':
            try:
                from ..tv import installed_dll
                avail = bool(installed_dll())
            except ImportError:                       # pragma: no cover
                avail = False
        else:
            avail = bool(paths.installed_lh_dir())
        out.append({'id': e, 'name': _NAMES[e], 'notation': _MOD[e].NOTATION, 'notation_help': _MOD[e].NOTATION_HELP,
                    'available': avail and os.name == 'nt', 'persistent': e != 'tts3000', 'agent': e != 'tts3000',
                    'location': loc})
    return out


def location(engine: str, path: Optional[str] = None, language: str = tts3000.DEFAULT_LANGUAGE) -> LexiconLocation:
    """Where ``engine`` keeps the user's words on this PC (``path``: use that file instead)."""
    e = engine_id(engine)
    if e == 'tts3000':
        return tts3000.location(path, language)
    return _MOD[e].location(path)


def _load(engine: str, path: Optional[str], language: str):
    loc = location(engine, path, language)
    entries, problems = _MOD[engine].read(loc.read_path)
    return loc, entries, problems


def list_words(engine: str, *, location: Optional[str] = None,
               language: str = tts3000.DEFAULT_LANGUAGE) -> list[LexEntry]:
    """The user's words for ``engine`` (``location``: read that file instead), sorted by word."""
    e = engine_id(engine)
    _, entries, _ = _load(e, location, language)
    return sorted(entries, key=lambda x: x.word.lower())


def problems(engine: str, *, location: Optional[str] = None, language: str = tts3000.DEFAULT_LANGUAGE) -> list[str]:
    """Problems that make the engine ignore the dictionary file or parts of it (empty = healthy)."""
    e = engine_id(engine)
    _, _, probs = _load(e, location, language)
    return probs


# =============================================================================================
# notation
# =============================================================================================
def to_native(engine: str, pron: str, ipa: bool = False) -> str:
    """Validate ``pron`` (or convert it from IPA) into the engine's stored notation.

    Raises :class:`ValidationError` with the reasons."""
    e = engine_id(engine)
    try:
        if e == 'microsoft':
            return ms.ipa_to_phones(pron) if ipa else ms.normalize_phones(pron)
        if e == 'truvoice':
            p = truvoice.from_ipa(pron) if ipa else str(pron).strip()
            check_or_raise(truvoice.pron_problems(p), 'TruVoice pronunciation')
            return p
        if ipa:
            raise ValueError('TTS3000 takes no IPA: type its own phonetic codes (lookup() shows how the engine '
                             'writes a word)')
        p = str(pron).strip()
        check_or_raise(tts3000.pron_problems(p), 'TTS3000 pronunciation')
        return p
    except ValueError as ex:
        raise ValidationError(str(ex), [str(ex)]) from None


def to_ipa(engine: str, pron: str) -> str:
    """Display IPA of a pronunciation in the engine's notation ('' when not available)."""
    e = engine_id(engine)
    if e == 'microsoft':
        return ms.phones_to_ipa(pron)
    if e == 'truvoice':
        return truvoice.to_ipa(pron)
    return ''


def notation_help(engine: str) -> str:
    """One paragraph describing how to type pronunciations for ``engine``."""
    return _MOD[engine_id(engine)].NOTATION_HELP


def _check_word(e: str, word: str) -> str:
    word = str(word).strip()
    check_or_raise(_MOD[e].word_problems(word), 'word')
    return word


def word_warnings(engine: str, word: str) -> list[str]:
    """Why the engine would store ``word`` (the file still loads) but not use it when speaking.
    Empty list = no known reason. Known so far for the Microsoft engine: words longer than
    ``ms.MAX_SPOKEN_WORD`` letters, and words starting with 10 or more copies of one letter."""
    e = engine_id(engine)
    return ms.word_warnings(str(word).strip()) if e == 'microsoft' else []


# =============================================================================================
# changing the dictionary
# =============================================================================================
def _serialize(e: str, entries: list, language: str) -> bytes:
    try:
        return tts3000.serialize(entries, language) if e == 'tts3000' else _MOD[e].serialize(entries)
    except ValueError as ex:
        raise LexiconError('the dictionary holds entries the engine cannot read (%s); run repair() first' % ex) from None


def _protect(e: str, loc: LexiconLocation, backup: bool) -> None:
    """Before any write: keep the pre-VoiceForge state for good (once per engine, even with
    ``backup=False``), then make the rolling backup of the files the write replaces."""
    srcs = list(dict.fromkeys([loc.read_path, loc.edit_path]))
    pinned = pin_original(e, srcs)
    if backup:
        for p in srcs:
            if p != pinned:                           # its copy is the pinned original already
                make_backup(e, p)


def _write(e: str, loc: LexiconLocation, entries: list, backup: bool, language: str) -> None:
    data = _serialize(e, entries, language)
    _protect(e, loc, backup)
    write_atomic(loc.edit_path, data)
    if loc.writable:
        log.info('wrote %d word(s) to %s', len(entries), loc.edit_path)
    else:
        log.warning('wrote %d word(s) to VoiceForge\'s copy %s; the engine uses them after the script from '
                    'install_script(%r) has run (%s)', len(entries), loc.edit_path, e,
                    'once, no admin rights' if e == 'truvoice' else 'as administrator, after each batch of edits')


def add_word(engine: str, word: str, pron: str, ipa: bool = False, pos: Optional[str] = None, *,
             location: Optional[str] = None, backup: bool = True,
             language: str = tts3000.DEFAULT_LANGUAGE) -> LexEntry:
    """Add (or replace) ``word`` with pronunciation ``pron`` in the user's dictionary of ``engine``.

    ``ipa=True`` converts ``pron`` from IPA. ``pos`` is kept only for TTS3000 (the other files have
    no field for it). Returns the stored entry. The file is backed up first (``backup``)."""
    e = engine_id(engine)
    word = _check_word(e, word)
    native = to_native(e, pron, ipa)
    if pos and e != 'tts3000':
        log.info('part of speech %r ignored: the %s dictionary has no such field', pos, e)
        pos = None
    if pos:
        try:
            tts3000.pos_code(pos)
        except ValueError as ex:
            raise ValidationError(str(ex), [str(ex)]) from None
    loc, entries, _ = _load(e, location, language)
    key = word.lower()
    stored_word = word.upper() if e in ('microsoft', 'truvoice') else word
    entry = LexEntry(word=stored_word, pron=native, ipa=to_ipa(e, native), pos=str(pos or ''), notation=_MOD[e].NOTATION)
    entries = [x for x in entries if x.word.lower() != key] + [entry]
    _write(e, loc, entries, backup, language)
    for w in word_warnings(e, word):
        log.warning('%s', w)
    return entry


def remove_word(engine: str, word: str, *, location: Optional[str] = None, backup: bool = True,
                language: str = tts3000.DEFAULT_LANGUAGE) -> bool:
    """Remove ``word`` (any case). Returns False when it was not in the dictionary."""
    e = engine_id(engine)
    loc, entries, _ = _load(e, location, language)
    keep = [x for x in entries if x.word.lower() != str(word).strip().lower()]
    if len(keep) == len(entries):
        return False
    _write(e, loc, keep, backup, language)
    return True


def repair(engine: str, *, location: Optional[str] = None, backup: bool = True,
           language: str = tts3000.DEFAULT_LANGUAGE) -> list[str]:
    """Rewrite a dictionary the engine rejects: sort, de-duplicate, fix CR LF and secondary stress,
    and drop the entries it cannot read. Returns what was dropped (empty when nothing was)."""
    e = engine_id(engine)
    loc, entries, probs = _load(e, location, language)
    if not probs:
        return []
    keep, dropped = _readable(e, entries, language)
    _write(e, loc, keep, backup, language)
    return dropped


def _readable(e: str, entries: list, language: str) -> tuple[list, list]:
    """Split entries into those the engine can read (normalised on writing) and the reasons for the rest."""
    keep, dropped = [], []
    for x in entries:
        try:
            _MOD[e].serialize([x]) if e != 'tts3000' else tts3000.serialize([x], language)
            keep.append(x)
        except ValueError as ex:
            dropped.append('%s: %s' % (x.word, ex))
    return keep, dropped


def export_csv(engine: str, path: str, *, location: Optional[str] = None,
               language: str = tts3000.DEFAULT_LANGUAGE) -> int:
    """Write the user's words as CSV (word, pron, ipa, notation, pos). Returns the number of words."""
    words = list_words(engine, location=location, language=language)
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        f.write(entries_to_csv(words))
    return len(words)


def import_csv(engine: str, path: str, *, replace: bool = False, confirm: bool = False, dry_run: bool = False,
               location: Optional[str] = None, backup: bool = True,
               language: str = tts3000.DEFAULT_LANGUAGE) -> dict:
    """Add the words of a CSV file (one backup, one write).

    Each row needs ``word`` plus ``pron`` in this engine's notation, or ``ipa`` (rows exported from
    another engine are converted through their ipa column). ``replace``: the file's words become the
    whole dictionary. Because that drops the other words, a replacing import

    * is refused with :class:`ValidationError` (``.problems`` = the skipped rows) when the file has no
      usable row: it never leaves an empty dictionary;
    * raises :class:`ConfirmationRequired` (``.report`` = what would happen) when some rows were
      skipped, unless ``confirm=True``.

    Nothing is changed in either case. ``dry_run``: only compute the report (never raises for
    the two cases above; see ``needs_confirm`` and ``refused``).

    Returns {'added': n, 'replaced': n (words already there, now with the file's pronunciation),
    'skipped': [(word, reason)], 'removed': [words a replace drops], 'total': words afterwards,
    'needs_confirm': bool, 'refused': '' or the reason, 'written': bool}."""
    e = engine_id(engine)
    with open(path, 'r', encoding='utf-8-sig') as f:
        rows = csv_rows(f.read())
    loc, entries, _ = _load(e, location, language)
    current = {x.word.lower(): x for x in entries}
    good: dict = {}
    skipped = []
    mine = _MOD[e].NOTATION
    for r in rows:
        word = r['word']
        try:
            word = _check_word(e, word)
            if r['pron'] and (not r['notation'] or r['notation'] == mine):
                native = to_native(e, r['pron'])
            elif r['ipa']:
                native = to_native(e, r['ipa'], ipa=True)
            elif r['pron']:
                raise ValidationError('pronunciation is in %s notation and the row has no ipa column' % r['notation'])
            else:
                raise ValidationError('no pronunciation')
        except ValidationError as ex:
            skipped.append((word, str(ex)))
            continue
        pos = r['pos'] if e == 'tts3000' else ''
        if pos:
            try:
                tts3000.pos_code(pos)
            except ValueError as ex:
                skipped.append((word, str(ex)))
                continue
        good[word.lower()] = LexEntry(word=word.upper() if e != 'tts3000' else word, pron=native,
                                      ipa=to_ipa(e, native), pos=pos, notation=mine)
    final = dict(good) if replace else {**current, **good}
    report = {'added': sum(1 for k in good if k not in current), 'replaced': sum(1 for k in good if k in current),
              'skipped': skipped, 'removed': sorted(current[k].word for k in current if k not in final),
              'total': len(final), 'needs_confirm': False, 'refused': '', 'written': False}
    if replace and not good:
        report['refused'] = ('%s has no usable row (%d skipped), so replacing would empty the dictionary; nothing was '
                             'changed' % (os.path.basename(path), len(skipped)))
    elif replace and skipped:
        report['needs_confirm'] = True
    if dry_run:
        return report
    if report['refused']:
        raise ValidationError(report['refused'], ['%s: %s' % (w, why) for w, why in skipped])
    if report['needs_confirm'] and not confirm:
        raise ConfirmationRequired(
            'replacing the dictionary with %s would skip %d row(s) and remove %d word(s) (%d left); nothing was changed. '
            'Import with confirm=True to go ahead.' % (os.path.basename(path), len(skipped), len(report['removed']),
                                                       len(final)), report)
    if good or replace:
        _write(e, loc, list(final.values()), backup, language)
        report['written'] = True
    return report


def backups(engine: str) -> list[str]:
    """Backup copies VoiceForge made of this engine's dictionary, newest first. The rolling backups
    (the newest 30) come first; the last one is the pinned copy of the dictionary from before
    VoiceForge first changed it (see :func:`original_backup`), which is never deleted."""
    return list_backups(engine)


#: :func:`restore` refuses larger files (a TruVoice dictionary is at most about 400 KB).
MAX_RESTORE_BYTES = 16 * 1024 * 1024


def check_backup(engine: str, backup_file: str, *, language: str = tts3000.DEFAULT_LANGUAGE) -> list[str]:
    """What would make the engine reject ``backup_file`` (empty = it can be restored as it is).

    Raises :class:`FormatError` for a file of another format and :class:`LexiconError` for one that
    is too big to be a dictionary."""
    e = engine_id(engine)
    size = os.path.getsize(backup_file)
    if size > MAX_RESTORE_BYTES:
        raise LexiconError('%s is %d bytes: too big to be a %s dictionary' % (backup_file, size, e))
    with open(backup_file, 'rb') as f:
        data = f.read()
    return _MOD[e].parse(data)[1]


def restore(engine: str, backup_file: str, *, repair: bool = False, location: Optional[str] = None,
            language: str = tts3000.DEFAULT_LANGUAGE) -> str:
    """Put a backup back (the current file is backed up first). Returns the path written.

    The whole file is checked first, and nothing is changed when it fails: a file of another format
    raises :class:`FormatError`, one holding entries the engine would reject (which would make the
    Microsoft engine ignore every word, or TruVoice show message boxes inside MS Agent) raises
    :class:`ValidationError` with ``.problems``. ``repair=True`` restores only the readable entries
    instead (sorted, de-duplicated and normalised like :func:`repair`)."""
    e = engine_id(engine)
    loc = globals()['location'](e, location, language)
    probs = check_backup(e, backup_file, language=language)
    with open(backup_file, 'rb') as f:
        data = f.read()
    if probs:
        if not repair:
            raise ValidationError('%s cannot be restored: the engine would reject it (%s); nothing was changed. '
                                  'restore(..., repair=True) restores only the entries it can read.'
                                  % (os.path.basename(backup_file), '; '.join(probs[:3]) + (' ...' if len(probs) > 3 else '')),
                                  probs)
        keep, dropped = _readable(e, _MOD[e].parse(data)[0], language)
        data = _serialize(e, keep, language)
        log.warning('restoring %d entr(ies) of %s; dropped %d the engine cannot read', len(keep), backup_file, len(dropped))
    _protect(e, loc, True)
    write_atomic(loc.edit_path, data)
    return loc.edit_path


def pending(engine: str, *, location: Optional[str] = None) -> bool:
    """True when VoiceForge holds edits the engine does not use yet: the engine's dictionary is in a
    folder only an administrator can change, and the step from :func:`install_script` has not been
    run since the last edit."""
    e = engine_id(engine)
    loc = globals()['location'](e, location)
    if not loc.staged_path or not os.path.isfile(loc.staged_path):
        return False
    if e == 'truvoice':
        return True                                   # the registry does not name VoiceForge's file yet
    with open(loc.staged_path, 'rb') as f:
        staged = f.read()
    if not os.path.isfile(loc.path):
        return True
    with open(loc.path, 'rb') as f:
        return f.read() != staged


def _cmd_text(s: str) -> str:
    """``s`` as literal text in a .cmd file (inside ``set "NAME=..."``, a ``rem`` or a quoted
    argument): ``%`` doubled, the one character cmd still expands there (delayed expansion is off)."""
    s = str(s)
    if any(c in s for c in '"\r\n\0'):
        raise LexiconError('a path with a quote or line break cannot be written into a .cmd script: %r' % s)
    return s.replace('%', '%%')


def _cmd_lines(head: list, sets: list, body: list) -> list:
    """A .cmd script. Every path is set once as ``set "NAME=value"`` (``sets``: (name, value)) and
    used only as ``"%NAME%"`` outside parenthesised blocks, so characters such as ( ) & ^ ! % ; , in
    a path (``C:\\Program Files (x86)``, a user name with &) cannot break the script."""
    return (['@echo off', 'setlocal EnableExtensions DisableDelayedExpansion', 'chcp 65001 >nul']
            + ['rem ' + _cmd_text(h) for h in head]
            + ['set "%s=%s"' % (k, _cmd_text(v)) for k, v in sets] + body)


#: The Microsoft install keeps a stack of records in the ``admin-backups`` folder next to the staged
#: copy; every install pushes one, every run of the undo script pops one:
#:
#: * :data:`INSTALL_DEPTH_FILE`: how many installs the undo script can still reverse;
#: * ``install-<n>.txt``: what install ``<n>`` replaced: the name of its backup in that folder, or
#:   ``none`` (there was no dictionary);
#: * :data:`FIRST_INSTALL_RECORD`: the same for the state before VoiceForge's first install. It is
#:   written once and never overwritten while any install is recorded; the "undo all" script
#:   (``install_script(..., undo='all')``) restores it;
#: * :data:`BACKUP_SERIAL_FILE`: the last backup number. Backups are named ``000001-<user>.lex``,
#:   ``000002-<user>.lex``... so they sort in install order.
INSTALL_DEPTH_FILE = 'installs.txt'
FIRST_INSTALL_RECORD = 'first-install.txt'
BACKUP_SERIAL_FILE = 'serial.txt'
#: Older install scripts kept only one record, here (the backup their last install made, or "none").
#: The current scripts read it once as install 1 and then remove it.
LAST_INSTALL_RECORD = 'last-install.txt'
#: VoiceForge's TruVoice install saves the registry setting it replaces in this file, next to
#: VoiceForge's english.dic ("none", or "sz:"/"ex:" + the old value); the undo script puts it back.
TRUVOICE_SAVED_SETTING = 'registry-before.txt'
_ADMIN_CHECK = 'net session >nul 2>&1 || (echo Please run this script as administrator. & exit /b 1)'

_MS_DONE = [':done',
            'echo Close and restart programs that use the voice (MS Agent) for the change to take effect.',
            'exit /b 0']
_MS_FAILED = [':failed',
              'echo Could not change "%REAL%" (see the message above).',
              'exit /b 1']

# One undo step: pop the newest install record and put back what that install replaced.
_MS_UNDO_STEP = [
    ':step',
    'set "DEPTH="',
    'if exist "%DEPTHF%" set /p DEPTH=<"%DEPTHF%"',
    'if not defined DEPTH goto legacy',
    'set /a DEPTH=DEPTH+0',
    'if %DEPTH% LEQ 0 goto nothingleft',
    'set "REC=%BDIR%\\install-%DEPTH%.txt"',
    'set "LAST="',
    'if exist "%REC%" set /p LAST=<"%REC%"',
    'if not defined LAST goto badrecord',
    'if "%LAST%"=="none" goto stepremove',
    'if not exist "%BDIR%\\%LAST%" goto missing',
    'copy /y "%BDIR%\\%LAST%" "%REAL%" >nul || goto failed',
    'echo Restored "%REAL%" as it was before install %DEPTH%.',
    'goto popped',
    ':stepremove',
    'if exist "%REAL%" del /f /q "%REAL%"',
    'if exist "%REAL%" goto failed',
    'echo Removed "%REAL%": there was no dictionary before install %DEPTH%.',
    ':popped',
    'del /f /q "%REC%"',
    'set /a DEPTH=DEPTH-1',
    '<nul set /p "=%DEPTH%" >"%DEPTHF%"',
    'if %DEPTH% GTR 0 goto more',
    'if exist "%FIRST%" del /f /q "%FIRST%"',
    'echo That was VoiceForge\'s first install: the dictionary is as it was before VoiceForge.',
    'goto done',
    ':more',
    'echo Installs left to undo: %DEPTH%. Run this script again to go back one more install.',
    'goto done',
    ':nothingleft',
    'echo Nothing to undo: every VoiceForge install of "%REAL%" has been undone.',
    'exit /b 0',
    ':badrecord',
    'echo The install record "%REC%" is missing or empty; nothing was changed. Earlier copies of the file are in "%BDIR%".',
    'exit /b 1',
    # an older install script kept only its last install, in last-install.txt
    ':legacy',
    'set "LAST="',
    'if exist "%RECORD%" set /p LAST=<"%RECORD%"',
    'if not defined LAST goto norecord',
    'if "%LAST%"=="none" goto legacyremove',
    'if not exist "%BDIR%\\%LAST%" goto missing',
    'copy /y "%BDIR%\\%LAST%" "%REAL%" >nul || goto failed',
    'del /f /q "%RECORD%"',
    'echo Restored "%REAL%" as it was before the last install.',
    'goto done',
    ':legacyremove',
    'if exist "%REAL%" del /f /q "%REAL%"',
    'if exist "%REAL%" goto failed',
    'del /f /q "%RECORD%"',
    'echo Removed "%REAL%": there was no dictionary before the last install.',
    'goto done',
    ':norecord',
    # no record at all: remove the file only if it is VoiceForge's copy and no backup could hold an older one
    'if not exist "%REAL%" goto nothing',
    'dir /b /a-d "%BDIR%\\*%NAME%" >nul 2>&1 && goto oldbackups',
    'if not exist "%STAGED%" goto notours',
    'fc /b "%STAGED%" "%REAL%" >nul 2>&1 || goto notours',
    'del /f /q "%REAL%"',
    'if exist "%REAL%" goto failed',
    'echo Removed "%REAL%": VoiceForge had installed it and kept no older copy.',
    'goto done',
    ':notours',
    'echo "%REAL%" was not installed by VoiceForge; it was left as it is.',
    'exit /b 1',
    ':oldbackups',
    'echo No record of the last install; nothing was changed. Earlier copies of the file are in "%BDIR%".',
    'exit /b 1',
    ':nothing',
    'echo Nothing to undo: "%REAL%" does not exist.',
    'exit /b 0',
    ':missing',
    'echo The backup "%BDIR%\\%LAST%" is missing; nothing was changed.',
    'exit /b 1']

# Undo all: put back the state from before VoiceForge's first install and clear the records.
_MS_UNDO_ALL = [
    'set "FIRSTV="',
    'if exist "%FIRST%" set /p FIRSTV=<"%FIRST%"',
    'if not defined FIRSTV goto step',
    'if "%FIRSTV%"=="none" goto allremove',
    'if not exist "%BDIR%\\%FIRSTV%" goto missingfirst',
    'copy /y "%BDIR%\\%FIRSTV%" "%REAL%" >nul || goto failed',
    'echo Restored "%REAL%" as it was before VoiceForge\'s first install.',
    'goto cleared',
    ':allremove',
    'if exist "%REAL%" del /f /q "%REAL%"',
    'if exist "%REAL%" goto failed',
    'echo Removed "%REAL%": there was no dictionary before VoiceForge\'s first install.',
    ':cleared',
    'del /f /q "%BDIR%\\install-*.txt" >nul 2>&1',
    '<nul set /p "=0" >"%DEPTHF%"',
    'del /f /q "%FIRST%"',
    'if exist "%RECORD%" del /f /q "%RECORD%"',
    'goto done',
    ':missingfirst',
    'echo The backup "%BDIR%\\%FIRSTV%" is missing; nothing was changed.',
    'exit /b 1']

_MS_INSTALL = [
    'if not exist "%STAGED%" goto nostaged',
    'if not exist "%LEXDIR%\\" mkdir "%LEXDIR%" || goto failed',
    'if not exist "%BDIR%\\" mkdir "%BDIR%" || goto failed',
    'set "DEPTH=0"',
    'if exist "%DEPTHF%" goto readdepth',
    # an older install script kept only its last install (last-install.txt): that becomes install 1
    'set "LAST="',
    'if exist "%RECORD%" set /p LAST=<"%RECORD%"',
    'if not defined LAST goto havedepth',
    '<nul set /p "=%LAST%" >"%BDIR%\\install-1.txt"',
    'set "DEPTH=1"',
    'if exist "%FIRST%" goto havedepth',
    '<nul set /p "=%LAST%" >"%FIRST%"',
    'goto havedepth',
    ':readdepth',
    'set /p DEPTH=<"%DEPTHF%"',
    ':havedepth',
    'set /a DEPTH=DEPTH+1',
    'set "BNAME=none"',
    'if not exist "%REAL%" goto install',
    'set "SERIAL=0"',
    'if exist "%SERIALF%" set /p SERIAL=<"%SERIALF%"',
    ':pick',
    'set /a SERIAL=SERIAL+1',
    'set "PAD=00000%SERIAL%"',
    'set "BNAME=%PAD:~-6%-%NAME%"',
    'if exist "%BDIR%\\%BNAME%" goto pick',
    'copy /y "%REAL%" "%BDIR%\\%BNAME%" >nul || goto failed',
    '<nul set /p "=%SERIAL%" >"%SERIALF%"',
    ':install',
    'copy /y "%STAGED%" "%REAL%" >nul || goto failed',
    # set /p from nul always sets errorlevel 1, so check the files instead of using ||
    'set "REC=%BDIR%\\install-%DEPTH%.txt"',
    '<nul set /p "=%BNAME%" >"%REC%"',
    '<nul set /p "=%DEPTH%" >"%DEPTHF%"',
    'if exist "%FIRST%" goto recorded',
    '<nul set /p "=%BNAME%" >"%FIRST%"',
    ':recorded',
    'if exist "%RECORD%" del /f /q "%RECORD%"',
    'if not exist "%REC%" echo Warning: could not write "%REC%"; the undo script cannot reverse this install.',
    'echo Installed "%REAL%" (VoiceForge install number %DEPTH%).',
    'echo Each run of the undo script reverses one install; the undo-all script goes back to before VoiceForge.',
    'echo Close and restart programs that use the voice (MS Agent) to hear the new words.',
    'exit /b 0',
    ':nostaged',
    'echo VoiceForge\'s edited dictionary "%STAGED%" is missing; nothing was changed.',
    'exit /b 1',
    ':failed',
    'echo Could not install "%REAL%" (see the message above).',
    'exit /b 1']


def _undo_mode(undo) -> str:
    """'' (install), 'step' or 'all' for the ``undo`` argument of :func:`install_script`."""
    if undo is False or undo is None or undo == '':
        return ''
    if undo is True:
        return 'step'
    if isinstance(undo, str) and undo.strip().lower() in ('all', 'step', 'last'):
        return 'all' if undo.strip().lower() == 'all' else 'step'
    raise LexiconError("undo must be False, True (undo the last install) or 'all' (undo every install), not %r" % (undo,))


def _ms_scripts(loc: LexiconLocation, e: str, undo) -> list:
    """The Microsoft install script, or (``undo`` True) the one that reverses the newest recorded
    install, or (``undo='all'``) the one that goes back to the state before VoiceForge's first
    install. See :data:`INSTALL_DEPTH_FILE` for the records they keep."""
    mode = _undo_mode(undo)
    real = loc.real_path
    staged = loc.staged_path or staged_default(e, real)
    bdir = os.path.join(os.path.dirname(staged), 'admin-backups')
    sets = [('REAL', real), ('LEXDIR', os.path.dirname(real)), ('STAGED', staged), ('BDIR', bdir),
            ('NAME', os.path.basename(real)), ('RECORD', os.path.join(bdir, LAST_INSTALL_RECORD)),
            ('FIRST', os.path.join(bdir, FIRST_INSTALL_RECORD)), ('DEPTHF', os.path.join(bdir, INSTALL_DEPTH_FILE)),
            ('SERIALF', os.path.join(bdir, BACKUP_SERIAL_FILE))]
    what = {'': 'install', 'step': 'undo the newest install of',
            'all': 'undo every install (back to before VoiceForge) of'}[mode]
    head = ['VoiceForge: %s the Microsoft TTS user dictionary %s.' % (what, real),
            'Needs administrator rights (right-click, Run as administrator). Made by voiceforge.lexicon.install_script.']
    if mode == 'step':
        head.append('Each run undoes one install; run it again to go back further.')
    if mode == '':
        body = [_ADMIN_CHECK] + _MS_INSTALL
    elif mode == 'step':
        body = [_ADMIN_CHECK] + _MS_UNDO_STEP + _MS_FAILED + _MS_DONE
    else:
        body = [_ADMIN_CHECK] + _MS_UNDO_ALL + _MS_UNDO_STEP + _MS_FAILED + _MS_DONE
    return _cmd_lines(head, sets, body)


def install_state(engine: str = 'microsoft', *, location: Optional[str] = None) -> dict:
    """What VoiceForge's install scripts recorded (read only; nothing is run or changed).

    Microsoft: ``{'installs': n, 'first': backup name | 'none' | None, 'records': [...newest last],
    'folder': admin-backups folder}``; ``installs`` is how many runs of the undo script can still
    reverse an install. TruVoice: ``{'saved': the setting the install replaced ('none', 'sz:...',
    'ex:...') or None, 'file': where it is kept}``."""
    e = engine_id(engine)
    if e == 'truvoice':
        f = os.path.join(os.path.dirname(truvoice.own_file()), TRUVOICE_SAVED_SETTING)
        return {'saved': _read_text(f), 'file': f}
    if e != 'microsoft':
        raise LexiconError('%s keeps no install records' % e)
    loc = globals()['location'](e, location)
    staged = loc.staged_path or staged_default(e, loc.real_path)
    bdir = os.path.join(os.path.dirname(staged), 'admin-backups')
    depth_txt = _read_text(os.path.join(bdir, INSTALL_DEPTH_FILE))
    try:
        depth = max(0, int(depth_txt)) if depth_txt is not None else None
    except ValueError:
        depth = None
    if depth is None:                                  # older scripts: one record at most
        last = _read_text(os.path.join(bdir, LAST_INSTALL_RECORD))
        return {'installs': 1 if last else 0, 'first': None, 'records': [last] if last else [], 'folder': bdir}
    records = [_read_text(os.path.join(bdir, 'install-%d.txt' % i)) for i in range(1, depth + 1)]
    return {'installs': depth, 'first': _read_text(os.path.join(bdir, FIRST_INSTALL_RECORD)), 'records': records,
            'folder': bdir}


def _read_text(path: str) -> Optional[str]:
    try:
        with open(path, 'rb') as f:
            return f.read().decode('utf-8', 'replace').strip() or None
    except OSError:
        return None


def _tv_query(var: str, had: str, kind: Optional[str] = None) -> str:
    """A .cmd line that reads TruVoice's per-user dictionary setting with ``reg query`` (read only):
    ``had`` is set to 1 when the value exists, ``var`` to its data and ``kind`` to its type."""
    v = truvoice.REG_VALUE
    sets = 'set "%s=1" & set "%s=%%%%C"' % (had, var) + (' & set "%s=%%%%B"' % kind if kind else '')
    return ('for /f "tokens=1,2,*" %%%%A in (\'reg query "%%KEY%%" /v %s 2^>nul\') do if /i "%%%%A"=="%s" (%s)'
            % (v, v, sets))


def _tv_scripts(mode: str) -> tuple[list, list]:
    """(head, body) of the TruVoice install script (``mode`` '') or its undo script."""
    v = truvoice.REG_VALUE
    if mode:
        head = ['VoiceForge: make L&H TruVoice read the dictionary it read before VoiceForge\'s install, for this '
                'Windows user only.',
                'It changes the setting only while it still names VoiceForge\'s file. No administrator rights needed.']
        body = ['set "HAD="',
                'set "CUR="',
                _tv_query('CUR', 'HAD'),
                'if not defined HAD goto notset',
                'if /i not "%CUR%"=="%DIC%" goto notours',
                'set "SAVEDV="',
                'if exist "%SAVED%" set /p SAVEDV=<"%SAVED%"',
                # no saved setting (an older install script): the value is VoiceForge's, so remove it
                'if not defined SAVEDV goto remove',
                'if "%SAVEDV%"=="none" goto remove',
                'set "KIND=%SAVEDV:~0,3%"',
                'set "OLDV=%SAVEDV:~3%"',
                'set "TYPE=REG_SZ"',
                'if "%KIND%"=="ex:" set "TYPE=REG_EXPAND_SZ"',
                'reg add "%%KEY%%" /v %s /t %%TYPE%% /d "%%OLDV%%" /f >nul || goto failed' % v,
                'del /f /q "%SAVED%"',
                'echo TruVoice reads "%OLDV%" again, as it did before VoiceForge\'s install.',
                'goto done',
                ':remove',
                'reg delete "%%KEY%%" /v %s /f >nul 2>&1' % v,
                'if exist "%SAVED%" del /f /q "%SAVED%"',
                'echo TruVoice uses its default dictionary again.',
                'goto done',
                ':notset',
                'echo TruVoice is not set to read VoiceForge\'s dictionary; nothing was changed.',
                'exit /b 0',
                ':notours',
                'echo TruVoice reads "%CUR%", not VoiceForge\'s file; nothing was changed.',
                'exit /b 1',
                ':failed',
                'echo Could not set the registry value; nothing was changed.',
                'exit /b 1',
                ':done',
                'echo Close and restart programs that use TruVoice (MS Agent) for the change to take effect.',
                'exit /b 0']
        return head, body
    head = ['VoiceForge: make L&H TruVoice read its user dictionary from VoiceForge\'s file, for this Windows user only.',
            'The setting it replaces is saved first; the undo script puts it back. No administrator rights needed.']
    body = ['set "HAD="',
            'set "OLD="',
            'set "OLDT="',
            _tv_query('OLD', 'HAD', 'OLDT'),
            'if not defined HAD goto savenone',
            # already VoiceForge's file (the script ran before): keep the setting saved then
            'if /i "%OLD%"=="%DIC%" goto saved',
            'set "KIND=sz:"',
            'if /i "%OLDT%"=="REG_EXPAND_SZ" set "KIND=ex:"',
            'if exist "%SAVED%" del /f /q "%SAVED%"',
            '<nul set /p "=%KIND%%OLD%" >"%SAVED%"',
            'goto checksaved',
            ':savenone',
            'if exist "%SAVED%" del /f /q "%SAVED%"',
            '<nul set /p "=none" >"%SAVED%"',
            ':checksaved',
            'if not exist "%SAVED%" goto nosave',
            ':saved',
            'reg add "%%KEY%%" /v %s /t REG_SZ /d "%%DIC%%" /f >nul || goto failed' % v,
            'echo TruVoice now reads "%DIC%"',
            'if defined HAD if /i not "%OLD%"=="%DIC%" echo It read "%OLD%" before; the undo script switches it back.',
            'echo Close and restart programs that use TruVoice (MS Agent) to hear the new words.',
            'exit /b 0',
            ':nosave',
            'echo Could not save the current setting in "%SAVED%"; nothing was changed.',
            'exit /b 1',
            ':failed',
            'echo Could not set the registry value.',
            'exit /b 1']
    return head, body


def _tv_user_file(own_forms: tuple) -> Optional[str]:
    """The dictionary TruVoice reads for this user when the per-user setting names a file in an
    ordinary folder that is not VoiceForge's own (``own_forms``: its path as written and as put in
    the registry); VoiceForge then edits that file directly."""
    from .common import is_virtualized_location, override_root
    if override_root():
        return None
    reg = truvoice.registry_path()
    if not reg or is_virtualized_location(reg):
        return None
    norm = lambda p: os.path.normcase(os.path.abspath(p))           # noqa: E731
    if norm(reg) in {norm(p) for p in own_forms if p}:
        return None
    return reg


def install_script(engine: str, out_path: Optional[str] = None, *, location: Optional[str] = None,
                   undo=False) -> str:
    """Write the .cmd that makes the engine use VoiceForge's edited dictionary (``undo=True``: the one
    that reverses the newest install; ``undo='all'``: the one that goes back to before VoiceForge's
    first install). Returns the script path; VoiceForge never runs it.

    * microsoft: copies the staged ``<user>.lex`` into ``<engine folder>\\Lex`` (needs administrator
      rights; run it again after more edits). Each install first copies the file it replaces to
      ``admin-backups`` next to the staged copy (``000001-<user>.lex``, ``000002-...``: install order)
      and pushes a record of it (:data:`INSTALL_DEPTH_FILE`). Each run of the undo script pops one
      record: it puts that copy back, or removes the file when there was none before, so repeated
      runs walk back through the installs. Undo all puts back the state from before the first
      install (:data:`FIRST_INSTALL_RECORD`). Neither ever removes a file VoiceForge did not install.
    * truvoice: sets ``HKCU\\Software\\L&H\\TruVoice\\TextToSpeech\\Dictionary`` ``ENGLISH`` to VoiceForge's
      english.dic for the current Windows user (no admin rights; once). It first saves the setting
      it replaces (:data:`TRUVOICE_SAVED_SETTING`). Undo (step or all): puts that setting back, or
      removes the value when there was none, and only while the value still names VoiceForge's file.
      Refused when the setting already names a dictionary of your own: VoiceForge edits that one directly.

    Paths may contain ( ) & ^ ! % and spaces (``C:\\Program Files (x86)``): each is set once in a
    ``set "NAME=..."`` line and only used quoted, outside parenthesised blocks."""
    from .. import paths
    mode = _undo_mode(undo)
    e = engine_id(engine)
    loc = globals()['location'](e, location)
    if e == 'tts3000':
        raise LexiconError('TTS3000 keeps no user words of its own; VoiceForge applies its list to its renders')
    lexdir = os.path.join(paths.work_dir(), 'lexicon')
    prefix = {'': 'install', 'step': 'undo', 'all': 'undo-all'}[mode]
    out_path = out_path or os.path.join(lexdir, '%s-%s-lexicon.cmd' % (prefix, e))
    if e == 'truvoice':
        target = truvoice.own_file()
        ansi = paths.ansi_form(os.path.dirname(target)) if os.name == 'nt' else os.path.dirname(target)
        if not ansi:
            raise LexiconError('the path %s cannot be shown in the ANSI code page TruVoice uses; set VOICEFORGE_WORK '
                               'to a plain folder such as C:\\VoiceForgeWork' % target)
        target_a = os.path.join(ansi, os.path.basename(target))
        sets = [('KEY', truvoice.REG_KEY), ('DIC', target_a),
                ('SAVED', os.path.join(os.path.dirname(target), TRUVOICE_SAVED_SETTING))]
        if not mode:
            theirs = location is None and _tv_user_file((target, target_a))
            if theirs:
                raise LexiconError('TruVoice already reads your own dictionary %s, and VoiceForge edits that file '
                                   'directly: no install step is needed (the script would switch TruVoice to '
                                   'VoiceForge\'s file %s instead)' % (theirs, target))
            if not os.path.isfile(target):
                raise LexiconError('truvoice: there is no VoiceForge dictionary yet (add words first)')
        head, body = _tv_scripts(mode)
        lines = _cmd_lines(head, sets, body)
    else:
        if not mode:
            if not loc.staged_path:
                raise LexiconError('%s: VoiceForge writes this dictionary directly (%s); no install step is needed'
                                   % (e, loc.write_path))
            if not os.path.isfile(loc.staged_path):
                raise LexiconError('%s: there are no staged edits (add words first)' % e)
        lines = _ms_scripts(loc, e, mode)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, 'w', encoding='utf-8', newline='\r\n') as f:
        f.write('\n'.join(lines) + '\n')
    return out_path


def staged_default(engine: str, real_path: str) -> str:
    from .common import staged_file
    return staged_file(engine, os.path.basename(real_path))


# =============================================================================================
# engine: test renders and lookups (sandboxed)
# =============================================================================================
def _saved_bytes(e: str, location: Optional[str], language: str, extra: Optional[LexEntry] = None,
                 include_saved: bool = True) -> tuple[bytes, list]:
    entries = list_words(e, location=location, language=language) if include_saved else []
    if extra is not None:
        entries = [x for x in entries if x.word.lower() != extra.word.lower()] + [extra]
    if e == 'tts3000':
        return b'', entries
    try:
        return _MOD[e].serialize(entries), entries
    except ValueError as ex:
        raise LexiconError('the saved dictionary has entries the engine cannot read (%s); run repair()' % ex) from None


def test(engine: str, word: str, pron: Optional[str] = None, *, ipa: bool = False, voice: Optional[str] = None,
         text: Optional[str] = None, out_wav: Optional[str] = None, include_saved: bool = True,
         location: Optional[str] = None, language: str = tts3000.DEFAULT_LANGUAGE,
         engine_dll: Optional[str] = None, voice_dir: Optional[str] = None, voice_file: Optional[str] = None,
         timeout: float = 120.0) -> TestResult:
    """Speak ``text`` (default: the word) with the original engine using the saved dictionary plus
    ``word`` = ``pron`` (when given), without saving anything. Runs in the sapi4render sandbox, so
    the real dictionary files are not touched even by the engine itself."""
    from . import bridge
    e = engine_id(engine)
    word = _check_word(e, word)
    cand = None
    if pron is not None:
        native = to_native(e, pron, ipa)
        cand = LexEntry(word=word.upper() if e != 'tts3000' else word, pron=native, ipa=to_ipa(e, native),
                        notation=_MOD[e].NOTATION)
    data, entries = _saved_bytes(e, location, language, cand, include_saved)
    say = text if text is not None else word
    if e == 'tts3000':
        voice = voice or tts3000.default_voice(language)

    def render(with_words: bool, wav: Optional[str]):
        if e == 'tts3000':
            ops = [bridge.LexOp('add', x.word, x.pron, 'engine', tts3000.pos_code(x.pos) if x.pos else 0)
                   for x in (entries if with_words else [])]
            return bridge.run(e, ops, voice, text=say, out_wav=wav, timeout=timeout)
        return bridge.run(e, [], voice, lexicon_bytes=data if with_words else None, text=say, out_wav=wav,
                          dump_segments=(e == 'microsoft'), engine_dll=engine_dll, voice_dir=voice_dir,
                          voice_file=voice_file, timeout=timeout)

    run = render(True, out_wav)
    pcm = run.pcm if run.pcm is not None else np.zeros(0, np.int16)
    warnings = ['%s: the engine refused it (%s)' % (r.get('word'), r.get('hr_name') or r.get('hr'))
                for r in run.results if not r.get('ok')]
    spoken = None
    if run.segments is not None:
        spoken = ' '.join(s.name for s in run.segments.segments if s.name != 'SIL')
    in_text = [x for x in entries if _in_text(x.word, say)]
    if _silent(pcm, run.rate) and re.search(r'\w', say):
        warnings.append(_silence_warning(e, in_text, lambda: render(False, None)))
    elif spoken is not None:
        warnings += _unused_words(in_text, spoken)
    used = cand.pron if cand else next((x.pron for x in entries if x.word.lower() == word.lower()), '')
    return TestResult(engine=e, word=word, text=say, pron=used, ipa=to_ipa(e, used) if used else '', pcm=pcm,
                      rate=run.rate, voice=voice or bridge.DEFAULT_VOICES[e], wav_path=out_wav, spoken=spoken,
                      warnings=warnings)


#: A test render shorter than this, or quieter than :data:`SILENT_PEAK`, counts as "no audio".
SILENT_SECONDS = 0.05
SILENT_PEAK = 32                                      # about -60 dBFS


def _silent(pcm: np.ndarray, rate: int) -> bool:
    if pcm is None or not rate or len(pcm) < SILENT_SECONDS * rate:
        return True
    return int(np.abs(pcm.astype(np.int32)).max()) < SILENT_PEAK


def _in_text(word: str, text: str) -> bool:
    """``word`` appears in ``text`` as a whole word (any case)."""
    return re.search(r"(?<![\w'.\-])%s(?![\w'\-])" % re.escape(word), text, re.I) is not None


def _silence_warning(e: str, in_text: list, render_without) -> str:
    """Explain an empty test render; renders once more without the user's words to find the cause."""
    if not in_text:
        return 'the engine produced no audio for this text'
    try:
        base = render_without()
        bpcm = base.pcm if base.pcm is not None else np.zeros(0, np.int16)
        base_s = 0.0 if _silent(bpcm, base.rate) else len(bpcm) / float(base.rate)
    except EngineError as ex:                          # pragma: no cover - the first render worked
        return 'the engine produced no audio (a check without your words failed: %s)' % ex
    if not base_s:
        return 'the engine produced no audio, also without your words (check the text and the voice)'
    names = ', '.join('%s = %s' % (x.word, x.pron) for x in in_text[:5]) + (' ...' if len(in_text) > 5 else '')
    if e == 'tts3000':
        why = ('TTS3000 does not check pronunciation codes, and one it cannot use silences the whole sentence: %s'
               % names)
    else:
        why = 'your pronunciation of %s silences it' % names
    return 'the engine produced no audio with your words (%.2f s without them): %s' % (base_s, why)


def _unused_words(in_text: list, spoken: str) -> list:
    """Microsoft: words of the text whose pronunciation does not occur in what the engine said."""
    said = ' %s ' % re.sub(r'\d', '', spoken)
    out = []
    for x in in_text:
        try:
            norm = ms.normalize_phones(x.pron)        # AX -> AH0, DX -> T, as the engine reads them
        except ValueError:
            norm = ' '.join(ms.tokens(x.pron))
        phones = re.sub(r'\d', '', norm)
        if phones and ' %s ' % phones not in said:
            why = ms.word_warnings(x.word)
            out.append('the engine did not use your pronunciation of %s here%s' % (
                x.word, (': ' + why[0]) if why else ' (its text rules treat this word differently)'))
    return out


def lookup(engine: str, word: str, *, voice: Optional[str] = None, builtin: bool = False,
           location: Optional[str] = None, language: str = tts3000.DEFAULT_LANGUAGE) -> LexEntry:
    """How the engine pronounces ``word`` now, in its own notation (a good starting point for
    editing). ``builtin``: ignore the user's dictionary. Microsoft: ``ILexPronounce::Get`` (user
    dictionary, else the engine's lexicon and letter-to-sound rules); L&H: ``ITTSCentral::Phoneme``."""
    from . import bridge
    e = engine_id(engine)
    word = str(word).strip()
    if not word:
        raise ValidationError('empty word', ['empty word'])
    saved = {x.word.lower(): x for x in list_words(e, location=location, language=language)} if not builtin else {}
    if e == 'microsoft':
        check_or_raise(ms.word_problems(word), 'word')
        data, _ = _saved_bytes(e, location, language, include_saved=not builtin)
        run = bridge.run(e, [bridge.LexOp('get', word, charset='ipa', lexicon=2),
                             bridge.LexOp('get', word, charset='ipa', lexicon=8)], voice, lexicon_bytes=data)
        for r in run.results:
            if r.get('ok') and r.get('pron'):
                p = ms.ipa_to_phones(r['pron'])
                return LexEntry(word=word, pron=p, ipa=ms.phones_to_ipa(p), notation=ms.NOTATION)
        raise EngineError('the Microsoft engine has no pronunciation for %r (%s)' % (word, run.results[-1].get('hr_name')))
    if word.lower() in saved:
        return saved[word.lower()]
    v = voice or (tts3000.default_voice(language) if e == 'tts3000' else bridge.DEFAULT_VOICES[e])
    ph = bridge.phonemes(e, v, word)
    if not ph.get('engine'):
        raise EngineError('%s returned no phonemes for %r' % (v, word))
    if e == 'truvoice':
        p = ph['engine'].replace('&', '').strip()
        return LexEntry(word=word, pron=p, ipa=truvoice.to_ipa(p), notation=truvoice.NOTATION)
    p = tts3000.strip_boundaries(ph['engine'])
    return LexEntry(word=word, pron=p, ipa=(ph.get('ipa') or '').strip('#'), notation=tts3000.NOTATION)


__all__ = ['engines', 'location', 'list_words', 'problems', 'word_warnings', 'add_word', 'remove_word', 'repair',
           'export_csv', 'import_csv', 'backups', 'original_backup', 'check_backup', 'restore', 'pending',
           'install_script', 'test', 'lookup', 'to_native', 'to_ipa', 'notation_help',
           'LexEntry', 'LexiconLocation', 'LexiconError', 'ConfirmationRequired', 'TestResult', 'PARAM_HELP',
           'ENGINE_IDS', 'ENV_ROOT', 'KEEP_BACKUPS', 'MAX_RESTORE_BYTES', 'LAST_INSTALL_RECORD',
           'install_state', 'FIRST_INSTALL_RECORD', 'INSTALL_DEPTH_FILE', 'BACKUP_SERIAL_FILE', 'TRUVOICE_SAVED_SETTING']
