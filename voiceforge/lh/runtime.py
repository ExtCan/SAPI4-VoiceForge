r"""L&H TTS3000 language runtimes from the pack's extracted files, for TEXT rendering without the registry.

The TTS3000 stack (TTS manager ``ttsmgr32.dll``, language core ``<LNG>CT160.dll``, grapheme-to-phoneme
``<Lng>g2p60.dll``, text pre-processing ``<Lng>txt60.dll`` / ``<Lng>eml60.dll``, user dictionary
``ttsdct32.dll`` and the voice DLLs) finds its parts through the registry.  ``tools/lhtext`` serves those reads
from a *virtual registry file* instead; this module writes that file for one language of the extracted pack and
locates every file.  Nothing is installed and the real registry is never written (or, for the L&H keys, even
read).

* :data:`LANGUAGES` -- the 9 TTS3000 languages of the pack (registry keys, names, code pages, TPP CLSIDs);
* :class:`LanguageRuntime` -- the files of one language (``LanguageRuntime.find('eng')``), optionally staged to a
  short ASCII folder (the L&H modules use fixed 80-byte path buffers), and :meth:`LanguageRuntime.registry_text`
  which builds the virtual registry, optionally with a custom voice DLL in place of a stock one.

The layout mirrors what the original installer (``Lhtts<lng>.inf`` plus the ``DllRegisterServer`` tables of the
DLLs) registers; see ``docs/formats/lh-truvoice.md`` section 13.
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
from dataclasses import dataclass, field

from .. import paths
from ..errors import EngineError

log = logging.getLogger('voiceforge.lh.runtime')

#: longest path (characters) the L&H modules accept for a DLL (80-byte buffers, measured for the voice path)
MAX_PATH_CHARS = 79


@dataclass(frozen=True)
class LanguageInfo:
    """Registry facts of one TTS3000 language (constants of the product)."""
    code: str             #: 3-letter file prefix: 'eng'
    key: str              #: voice / TPP registry key: 'ENG_GB'
    name: str             #: engine name (the value name under ...\TTS\V6.0\Engines): 'British English'
    g2p_key: str          #: G2P registry key (differs for Russian: 'RUR_N')
    codepage: int         #: ANSI code page the core expects
    tpp_base: str         #: first CLSID group of the language's family; CTX_TEXT = +2, CTX_EMAIL = +3
    clsid_tail: str       #: the remaining CLSID groups
    sapi_language: str    #: the language part of the SAPI 4 mode names ('Adult Male #1 <x> (L&H)')
    iso: str              #: ISO-like tag for the UI

    def clsid(self, offset: int) -> str:
        """CLSID of the family member ``offset`` (0 female voice, 1 male voice, 2 text TPP, 3 e-mail TPP)."""
        return '{%08X-%s}' % (int(self.tpp_base, 16) + offset, self.clsid_tail)


_TAIL_A = 'A92A-11d1-B17B-0020AFED142E'
LANGUAGES: dict[str, LanguageInfo] = {li.code: li for li in (
    LanguageInfo('eng', 'ENG_GB', 'British English', 'ENG_GB', 1252, '227A0E40', 'A92A-11d1-B17B-0020AFED142E',
                 'British English', 'en-GB'),
    LanguageInfo('dun', 'DUT_N', 'Dutch', 'DUT_N', 1252, 'A0DDCA40', 'A92C-11d1-B17B-0020AFED142E', 'Dutch', 'nl-NL'),
    LanguageInfo('frf', 'FRE_F', 'French', 'FRE_F', 1252, '0879A4E0', 'A92C-11d1-B17B-0020AFED142E', 'French', 'fr-FR'),
    LanguageInfo('ged', 'GER_D', 'German', 'GER_D', 1252, '3A1FB760', 'A92B-11d1-B17B-0020AFED142E', 'German', 'de-DE'),
    LanguageInfo('iti', 'ITA_I', 'Italian', 'ITA_I', 1252, '7EF71700', 'A92D-11d1-B17B-0020AFED142E', 'Italian', 'it-IT'),
    LanguageInfo('jpj', 'JPN_J', 'Japanese', 'JPN_J', 932, 'A778E060', 'A936-11d1-B17B-0020AFED142E', 'Japanese', 'ja-JP'),
    LanguageInfo('kok', 'KOR_K', 'Korean', 'KOR_K', 949, '12E0B720', 'A936-11d1-B17B-0020AFED142E', 'Korean', 'ko-KR'),
    LanguageInfo('rur', 'RUS_R', 'Russian', 'RUR_N', 1251, '06377F80', 'D48E-11d1-B17B-0020AFED142E', 'Russian', 'ru-RU'),
    LanguageInfo('spe', 'SPA_E', 'Spanish', 'SPA_E', 1252, '2CE326E0', 'A935-11d1-B17B-0020AFED142E', 'Spanish', 'es-ES'),
)}

#: aliases accepted by :func:`language`
_ALIASES = {'en': 'eng', 'english': 'eng', 'british english': 'eng', 'en-gb': 'eng', 'eng_gb': 'eng',
            'nl': 'dun', 'dutch': 'dun', 'dut_n': 'dun', 'fr': 'frf', 'french': 'frf', 'fre_f': 'frf',
            'de': 'ged', 'german': 'ged', 'ger_d': 'ged', 'it': 'iti', 'italian': 'iti', 'ita_i': 'iti',
            'ja': 'jpj', 'japanese': 'jpj', 'jpn_j': 'jpj', 'ko': 'kok', 'korean': 'kok', 'kor_k': 'kok',
            'ru': 'rur', 'russian': 'rur', 'rus_r': 'rur', 'es': 'spe', 'spanish': 'spe', 'spa_e': 'spe'}


def language(name: str) -> LanguageInfo:
    """Look a language up by code ('eng'), registry key ('ENG_GB'), name ('German') or ISO tag ('de')."""
    k = str(name).strip().lower()
    k = _ALIASES.get(k, k)
    if k in LANGUAGES:
        return LANGUAGES[k]
    for li in LANGUAGES.values():
        if k in (li.key.lower(), li.name.lower(), li.iso.lower()):
            return li
    raise EngineError('unknown L&H TTS3000 language %r (known: %s)' % (name, ', '.join(sorted(LANGUAGES))))


#: files of a language folder: role -> file name pattern ({c} = code with a capital first letter, {C} upper)
_FILES = {
    'manager': 'ttsmgr32.dll', 'udict': 'ttsdct32.dll', 'core': '{C}CT160.dll', 'g2p': '{c}g2p60.dll',
    'tpp_text': '{c}txt60.dll', 'tpp_email': '{c}eml60.dll', 'female': '{c}vf160.dll', 'male': '{c}vm160.dll',
}
_OPTIONAL = {'parser': '{c}PRS60.dll', 'g2p_enu': 'Enug2p60.dll', 'msvcirt': 'msvcirt.dll'}
#: the TTS manager DLL every language runtime folder holds (marks a runtime folder)
MANAGER_FILE = _FILES['manager']


def _fits(p: str) -> bool:
    return len(p) <= MAX_PATH_CHARS and p.isascii()


def _short_path(p: str) -> str:
    if os.name != 'nt':
        return p
    import ctypes
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetShortPathNameW(p, buf, len(buf))
    return buf.value if 0 < n < len(buf) else p


def _find_ci(folder: str, name: str) -> str | None:
    want = name.lower()
    try:
        for f in os.listdir(folder):
            if f.lower() == want:
                return os.path.join(folder, f)
    except OSError:
        return None
    return None


@dataclass
class LanguageRuntime:
    """The files of one TTS3000 language: ``files`` maps a role ('manager', 'core', 'g2p', 'tpp_text',
    'tpp_email', 'udict', 'female', 'male', and when present 'parser', 'g2p_enu', 'msvcirt') to a path."""
    info: LanguageInfo
    folder: str
    files: dict[str, str] = field(default_factory=dict)

    @classmethod
    def find(cls, lang: str, folder: str | None = None) -> 'LanguageRuntime':
        """The runtime of ``lang`` in the extracted pack (``<extracted>/lhtts<code>``) or in ``folder``.
        Raises :class:`EngineError` when a required file is missing."""
        li = language(lang)
        if folder is None:
            root = paths.extracted_root(create=True)
            if not root:
                raise EngineError('the extracted MS Agent Beginner Pack was not found (set VOICEFORGE_PACK or '
                                  'VOICEFORGE_EXTRACTED); the L&H text route needs its lhtts%s folder' % li.code)
            folder = os.path.join(root, 'lhtts' + li.code)
        if not os.path.isdir(folder):
            raise EngineError('L&H %s files not found: %s' % (li.name, folder))
        rt = cls(li, os.path.abspath(folder))
        cap = li.code[0].upper() + li.code[1:]
        missing = []
        for role, pat in list(_FILES.items()) + list(_OPTIONAL.items()):
            p = _find_ci(folder, pat.format(c=cap, C=li.code.upper()))
            if p:
                rt.files[role] = p
            elif role in _FILES:
                missing.append(pat.format(c=cap, C=li.code.upper()))
        if missing:
            raise EngineError('L&H %s runtime in %s is incomplete: missing %s' % (li.name, folder, ', '.join(missing)))
        return rt

    def needs_staging(self) -> bool:
        """True when some file path is too long or not ASCII for the L&H modules."""
        return not all(_fits(p) for p in self.files.values())

    def staged(self, base: str | None = None) -> 'LanguageRuntime':
        """A copy of this runtime whose paths the L&H modules can use (ASCII, at most :data:`MAX_PATH_CHARS`).
        Returns ``self`` when every path already fits; otherwise copies the files once to
        ``<work_dir>/lhrt/<code>`` (or ``base``), reusing an up-to-date copy."""
        if not self.needs_staging() and base is None:
            return self
        root = base or os.path.join(paths.work_dir(), 'lhrt')
        dest = os.path.join(root, self.info.code)
        if not _fits(os.path.join(dest, 'x' * 12)):
            sp = _short_path(root) if os.path.isdir(root) else root
            dest = os.path.join(sp, self.info.code)
        if not _fits(os.path.join(dest, 'x' * 12)):
            raise EngineError('no short ASCII folder for the L&H runtime (%s is too long); set VOICEFORGE_WORK to a '
                              'short folder such as C:\\vf' % dest)
        os.makedirs(dest, exist_ok=True)
        out = LanguageRuntime(self.info, dest)
        for role, src in self.files.items():
            dst = os.path.join(dest, os.path.basename(src))
            try:
                same = os.path.getsize(dst) == os.path.getsize(src) and os.path.getmtime(dst) >= os.path.getmtime(src)
            except OSError:
                same = False
            if not same:
                shutil.copy2(src, dst)
            out.files[role] = dst
        return out

    def voice_clsid(self, gender: str) -> str:
        return self.info.clsid(0 if gender == 'female' else 1)

    def registry_text(self, voices: dict[str, str] | None = None, only: str | None = None) -> str:
        """The virtual registry for this language (the ``--reg`` file of ``tools/lhtext``).

        ``voices`` maps 'female' / 'male' to the voice DLL each of the two registered voices loads (default:
        the stock DLLs).  The voices are listed female first, so voice index 1 = female, 2 = male (like the
        installed registry).  ``only`` = 'female' / 'male' lists just that voice (index 1): the manager then has
        no other voice of the language to fall back to.  Every path must be usable by the L&H modules (see
        :meth:`staged`)."""
        if only not in (None, 'female', 'male'):
            raise EngineError("only must be None, 'female' or 'male'")
        li = self.info
        v = {'female': self.files['female'], 'male': self.files['male']}
        v.update(voices or {})
        for g, p in v.items():
            if not _fits(p):
                raise EngineError('voice DLL path %r is too long or not ASCII for the L&H engine (max %d characters)'
                                  % (p, MAX_PATH_CHARS))
        names = {'female': 'Female', 'male': 'Male'}
        tpp = {'text': li.clsid(2), 'email': li.clsid(3)}
        clsids = [li.clsid(i) for i in range(4)]
        L = ['# VoiceForge virtual registry for L&H TTS3000 %s (tools/lhtext)' % li.name,
             'ROOT HKLM\\SOFTWARE\\L&H', 'ROOT HKCU\\SOFTWARE\\L&H'] + ['ROOT HKCR\\CLSID\\%s' % c for c in clsids]
        L += ['KEY HKLM\\SOFTWARE\\L&H\\TTS\\V6.0\\Engines', 'VAL %s=%s' % (li.name, self.files['core'])]
        L.append('KEY HKLM\\SOFTWARE\\L&H\\TTS\\V6.0\\Voice\\%s' % li.key)
        if only != 'male':
            L.append('VAL %s=%s' % (_voice_name(li, 'female'), clsids[0]))
        L.append('VAL Language=%s' % li.name)
        if only != 'female':
            L.append('VAL %s=%s' % (_voice_name(li, 'male'), clsids[1]))
        L += ['KEY HKLM\\SOFTWARE\\L&H\\TTS\\V6.0\\TPP\\%s' % li.key, 'VAL CTX_TEXT=%s' % tpp['text'],
              'VAL Language=%s' % li.name, 'VAL CTX_EMAIL=%s' % tpp['email']]
        if 'parser' in self.files:
            L += ['KEY HKLM\\SOFTWARE\\L&H\\TTS\\V6.0\\TPP\\%s\\PARSER' % li.key, 'VAL Name=%s' % self.files['parser']]
        L += _g2p_key(li.g2p_key, li.name, self.files['g2p'], '6.0' if li.code == 'jpj' else '6.00')
        if 'g2p_enu' in self.files:
            L += _g2p_key('ENG_USA', 'American English', self.files['g2p_enu'], '6.00')
        L += ['KEY HKLM\\SOFTWARE\\L&H\\TTS\\V6.0\\System', 'VAL User Dictionary Engine=%s' % self.files['udict'],
              'VAL UDCT Version=6.00', 'VAL TTS Manager=%s' % self.files['manager']]
        L += ['KEY HKLM\\SOFTWARE\\L&H\\TTS\\V6.0\\TTS3000\\Basic', 'VAL Version=6.12',
              'KEY HKLM\\SOFTWARE\\L&H\\TTS\\V6.0\\TTS3000\\%s' % li.name, 'VAL Version=6.11']
        for i, g in enumerate(('female', 'male')):
            L += ['KEY HKCR\\CLSID\\%s\\MiscInfo' % clsids[i], 'VAL Name=%s' % v[g], 'VAL Voice Type=%s' % names[g],
                  'VAL Age=Adult', 'VAL Data File=None', 'VAL Version=V6.00']
        for c, f, desc, cmd in ((clsids[2], self.files['tpp_text'], 'Normal Text Processing', 'Text'),
                                (clsids[3], self.files['tpp_email'], 'E-Mail Pre-Processing', 'EMail')):
            L += ['KEY HKCR\\CLSID\\%s\\MiscInfo' % c, 'VAL Name=%s' % f, 'VAL Description=%s' % desc,
                  'VAL Version=V6.00', 'VAL Command=%s' % cmd, 'VAL Manufacturer=Lernout & Hauspie']
        return '\n'.join(L) + '\n'


#: stock voice names (the registry value names under ...\Voice\<KEY>)
VOICE_NAMES = {
    'eng': ('Carol', 'Peter'), 'dun': ('Karen', 'Hans'), 'frf': ('V\u00e9ronique', 'Pierre'), 'ged': ('Anna', 'Stefan'),
    'iti': ('Barbara', 'Stefano'), 'jpj': ('Naoko', 'Kenji'), 'kok': ('Shin-Ah', 'Jun-Ho'), 'rur': ('Svetlana', 'Boris'),
    'spe': ('Carmen', 'Julio'),
}


def _voice_name(li: LanguageInfo, gender: str) -> str:
    return VOICE_NAMES[li.code][0 if gender == 'female' else 1]


def _g2p_key(key: str, lang: str, path: str, tts_version: str) -> list[str]:
    return ['KEY HKLM\\SOFTWARE\\L&H\\G2P\\%s\\V3.00' % key, 'VAL Language=%s' % lang, 'VAL Name=%s' % path,
            'VAL Original Language=%s' % lang, 'VAL Current Version=3.0', 'VAL TTS Version=V%s' % tts_version]


def stage_voice(dll: str, rt: LanguageRuntime, tmp: str) -> str:
    """A path of the voice DLL ``dll`` the L&H engine can load: ``dll`` itself when it fits
    (:data:`MAX_PATH_CHARS`, ASCII), its 8.3 form, or a copy in ``tmp`` / the runtime folder."""
    dll = os.path.abspath(os.fspath(dll))
    if _fits(dll):
        return dll
    sp = _short_path(dll)
    if sp != dll and _fits(sp):
        return sp
    tag = hashlib.sha1(os.path.normcase(dll).encode('utf-8', 'replace')).hexdigest()[:8]
    for folder in (tmp, _short_path(tmp), rt.folder):
        cand = os.path.join(folder, 'v%s.dll' % tag)
        if _fits(cand):
            shutil.copyfile(dll, cand)
            return cand
    raise EngineError('cannot give the L&H engine a short ASCII path for %s (max %d characters); set TEMP or '
                      'VOICEFORGE_WORK to a short folder' % (dll, MAX_PATH_CHARS))


def available_languages() -> list[str]:
    """Codes of the languages whose runtime is complete in the extracted pack."""
    out = []
    for code in LANGUAGES:
        try:
            LanguageRuntime.find(code)
        except EngineError:
            continue
        out.append(code)
    return out
