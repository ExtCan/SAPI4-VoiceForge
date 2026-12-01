"""Locate the voice pack, extracted files, original engine DLLs and helper tools.

Nothing here writes outside VoiceForge's own work directory (or, when that has no path the ANSI
code page can represent, ``<temp dir>\\VoiceForge``, see :func:`ansi_scratch_root`). Registry access
is read-only.

Environment overrides:
    VOICEFORGE_PACK       folder holding 'MS Voices', 'Character Voices (Run These First)', ...
    VOICEFORGE_EXTRACTED  folder holding one sub-folder per unpacked installer
    VOICEFORGE_WORK       scratch folder for temporary renders/builds
"""
from __future__ import annotations

import errno
import glob
import hashlib
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading

from .errors import VoiceForgeError

log = logging.getLogger('voiceforge.paths')

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
VOICEFORGE_DIR = os.path.dirname(PACKAGE_DIR)
TOOLS_DIR = os.path.join(VOICEFORGE_DIR, 'tools')

MS_ENGINE_CLSID = '{E0725551-286F-11D0-8E73-00A0C9083363}'

# stock voice name -> (installer folder stem, file stem)
_MS_STOCK = {
    'sam': ('vSamVoiceInstaller', 'sam'),
    'mary': ('vMaryVoiceInstaller', 'female'),
    'female': ('vMaryVoiceInstaller', 'female'),
    'mike': ('vMikeVoiceInstaller', 'male'),
    'male': ('vMikeVoiceInstaller', 'male'),
}

_LH_LANGS = {
    'eng': 'British English', 'dun': 'Dutch', 'frf': 'French', 'ged': 'German', 'iti': 'Italian',
    'jpj': 'Japanese', 'kok': 'Korean', 'rur': 'Russian', 'spe': 'Spanish', 'ptb': 'Brazilian Portuguese',
}


def _is_pack(d: str) -> bool:
    return bool(d) and os.path.isdir(os.path.join(d, 'MS Voices'))


def pack_root() -> str | None:
    """Folder containing the original installers ('MS Voices', 'Character Voices ...')."""
    env = os.environ.get('VOICEFORGE_PACK')
    if env:
        return env if os.path.isdir(env) else None
    cand = os.path.dirname(VOICEFORGE_DIR)
    if _is_pack(cand):
        return cand
    if _is_pack(os.getcwd()):
        return os.getcwd()
    return None


def extracted_root(create: bool = False) -> str | None:
    """Folder with one sub-folder per unpacked installer.

    With create=True the installers are unpacked on demand (pure Python, no external tools)."""
    env = os.environ.get('VOICEFORGE_EXTRACTED')
    if env:
        return env
    pack = pack_root()
    if pack:
        d = os.path.join(pack, 'Decompiled', 'extracted')
    else:
        d = os.path.join(work_dir(), 'extracted')
    if os.path.isdir(d) and os.listdir(d):
        return d
    if create and pack:
        from .installers import unpack_tree
        os.makedirs(d, exist_ok=True)
        unpack_tree(pack, d)
        return d
    return d if os.path.isdir(d) else None


class WorkDirError(VoiceForgeError, OSError):
    """The work folder cannot be used: its path names an existing file, or it cannot be created.

    It is also an :class:`OSError` (``filename`` = the folder, ``strerror`` = the short reason), so
    code that guards :func:`work_dir` with ``except OSError`` keeps working; ``str()`` is the full
    message, which says how to choose another folder."""

    def __init__(self, message: str, path: str | None = None, reason: str | None = None, code: int | None = None):
        OSError.__init__(self, message)
        self.filename = path
        self.strerror = reason
        self.errno = code

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else ''


def work_dir() -> str:
    """Per-user scratch folder (created).

    Raises :class:`WorkDirError` (a :class:`~voiceforge.errors.VoiceForgeError`) with a plain message
    when the folder named by VOICEFORGE_WORK (or the default one) is an existing file or cannot be
    created."""
    env = os.environ.get('VOICEFORGE_WORK')
    if env:
        d = env
    elif os.name == 'nt':
        d = os.path.join(os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'), 'VoiceForge')
    else:
        d = os.path.join(os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache'), 'voiceforge')
    what = 'the work folder %s%s' % (d, ' (VOICEFORGE_WORK)' if env else '')
    how = 'set VOICEFORGE_WORK, or start VoiceForge with --work-dir, to a folder you can write to'
    if os.path.exists(d) and not os.path.isdir(d):
        raise WorkDirError('%s is a file, not a folder; %s' % (what, how), d, 'a file of that name exists',
                           errno.EEXIST)
    try:
        os.makedirs(d, exist_ok=True)
    except OSError as e:
        reason = e.strerror or str(e)
        raise WorkDirError('cannot create %s: %s; %s' % (what, reason, how), d, reason, e.errno) from e
    return d


# ---------------------------------------------------------------------------------------------
# registry (read-only)
# ---------------------------------------------------------------------------------------------
def _reg_read(root: str, subkey: str, value: str = '', view32: bool = True):
    if os.name != 'nt':
        return None
    try:
        import winreg
    except ImportError:
        return None
    hive = {'HKCR': winreg.HKEY_CLASSES_ROOT, 'HKLM': winreg.HKEY_LOCAL_MACHINE,
            'HKCU': winreg.HKEY_CURRENT_USER}[root]
    access = winreg.KEY_READ | (winreg.KEY_WOW64_32KEY if view32 else 0)
    try:
        with winreg.OpenKey(hive, subkey, 0, access) as k:
            v, _ = winreg.QueryValueEx(k, value)
            return v
    except OSError:
        return None


def installed_ms_engine_dll() -> str | None:
    """Path of the COM-registered msttssyn.dll (32-bit view), if the MS engine is installed."""
    p = _reg_read('HKCR', r'CLSID\%s\InprocServer32' % MS_ENGINE_CLSID)
    if p and os.path.isfile(p):
        return p
    return None


def installed_ms_engine_dir() -> str | None:
    p = installed_ms_engine_dll()
    return os.path.dirname(p) if p else None


def msttssyn_dll(prefer: str = 'installed') -> str | None:
    """An msttssyn.dll usable by sapi4render --engine-dll (installed copy or the pack's extracted copy)."""
    inst = installed_ms_engine_dll()
    ext = None
    root = extracted_root()
    if root:
        for stem in ('vSamVoiceInstaller', 'vMaryVoiceInstaller', 'vMikeVoiceInstaller'):
            p = os.path.join(root, stem, 'msttssyn.dll')
            if os.path.isfile(p):
                ext = p
                break
    order = (inst, ext) if prefer == 'installed' else (ext, inst)
    for p in order:
        if p:
            return p
    return None


def stock_ms_voice(name: str) -> str:
    """Path to a stock MS voice .vce ('sam', 'mary'/'female', 'mike'/'male')."""
    key = name.lower().removesuffix('.vce') if hasattr(str, 'removesuffix') else name.lower().replace('.vce', '')
    if key not in _MS_STOCK:
        raise KeyError('unknown stock MS voice %r (choose sam, mary, mike)' % name)
    stem, fstem = _MS_STOCK[key]
    root = extracted_root(create=True)
    if root:
        p = os.path.join(root, stem, fstem + '.vce')
        if os.path.isfile(p):
            return p
    d = installed_ms_engine_dir()
    if d:
        p = os.path.join(d, fstem + '.vce')
        if os.path.isfile(p):
            return p
    raise FileNotFoundError('stock voice %r not found (set VOICEFORGE_PACK or VOICEFORGE_EXTRACTED)' % name)


def stock_ms_cfg(name: str) -> str | None:
    vce = stock_ms_voice(name)
    p = os.path.splitext(vce)[0] + '.cfg'
    return p if os.path.isfile(p) else None


def lh_voice_dlls() -> dict:
    """{'eng': {'male': path, 'female': path, 'lang': 'British English'}, ...} from the extracted pack."""
    out = {}
    root = extracted_root(create=True)
    if not root:
        return out
    for d in sorted(glob.glob(os.path.join(root, 'lhtts*'))):
        code = os.path.basename(d)[5:].lower()
        ent = {'lang': _LH_LANGS.get(code, code)}
        for f in os.listdir(d):
            fl = f.lower()
            if fl == code + 'vm160.dll':
                ent['male'] = os.path.join(d, f)
            elif fl == code + 'vf160.dll':
                ent['female'] = os.path.join(d, f)
        if 'male' in ent or 'female' in ent:
            out[code] = ent
    return out


def installed_lh_dir() -> str | None:
    windir = os.environ.get('SystemRoot') or os.environ.get('WINDIR')
    if windir:
        d = os.path.join(windir, 'Lhsp')
        if os.path.isdir(d):
            return d
    return None


# ---------------------------------------------------------------------------------------------
# helper tools (32-bit Windows executables built with MSVC)
# ---------------------------------------------------------------------------------------------
def vcvars32() -> str | None:
    pats = [r'C:\Program Files\Microsoft Visual Studio\*\*\VC\Auxiliary\Build\vcvars32.bat',
            r'C:\Program Files (x86)\Microsoft Visual Studio\*\*\VC\Auxiliary\Build\vcvars32.bat']
    for pat in pats:
        hits = sorted(glob.glob(pat), reverse=True)
        if hits:
            return hits[0]
    return None


def tool_exe(name: str, build: bool = True) -> str | None:
    """Path to tools/<name>/<name>.exe; builds it with tools/<name>/build.cmd|build.bat if missing.

    For the tools in :data:`ANSI_ONLY_TOOLS` the path returned is one the ANSI code page can
    represent (see :func:`ansi_exe`): when the VoiceForge folder sits on a path with other
    characters, that is a copy staged in the work folder."""
    if os.name != 'nt':
        return None
    d = os.path.join(TOOLS_DIR, name)
    exe = os.path.join(d, name + '.exe')
    if os.path.isfile(exe):
        return ansi_exe(exe, name) if name in ANSI_ONLY_TOOLS else exe
    if not build:
        return None
    script = next((os.path.join(d, s) for s in ('build.cmd', 'build.bat') if os.path.isfile(os.path.join(d, s))), None)
    if script and vcvars32():
        log.info('building %s with %s', name, script)
        try:
            subprocess.run(['cmd', '/c', script], cwd=d, capture_output=True, text=True, timeout=600)
        except (OSError, subprocess.SubprocessError) as e:
            log.warning('build of %s failed: %s', name, e)
        if os.path.isfile(exe):
            return ansi_exe(exe, name) if name in ANSI_ONLY_TOOLS else exe
    return None


# ---------------------------------------------------------------------------------------------
# ANSI code page paths
# ---------------------------------------------------------------------------------------------
#: Helper tools that must be started from a path the ANSI code page can represent.
#: sapi4render's registry guard (tools/sapi4render/hooks.h) tells its own image apart from the
#: engine modules by comparing module paths. Started from a folder with other characters (e.g. a
#: Cyrillic or CJK user name on a Western-locale Windows) that comparison does not match: with
#: --apitrace the guard reports patching sapi4render.exe's own imports, and the process exits with
#: 0xC00000FD (stack overflow) as soon as an engine DLL loads (observed with msttssyn.dll and
#: tv_enua.dll; the same exe in an ANSI folder, or started by its 8.3 name, works).
ANSI_ONLY_TOOLS = frozenset({'sapi4render'})


def ansi_codepage() -> str:
    """Name of the ANSI code page the 1999 engines use for paths ('cp1252', 'cp932', ...)."""
    if os.name == 'nt':
        try:
            import ctypes
            return 'cp%d' % ctypes.windll.kernel32.GetACP()
        except (OSError, AttributeError):
            pass
    return 'cp1252'


def ansi_ok(path: str) -> bool:
    """True when ``path`` can be written in the ANSI code page without loss (Windows; cp1252
    elsewhere). The original engines open voice files and folders through the ANSI API."""
    try:
        path.encode('mbcs' if os.name == 'nt' else 'cp1252', 'strict')
        return True
    except (UnicodeEncodeError, LookupError):
        return False


def short_path(path: str) -> str:
    """The 8.3 short form of the existing ``path`` (Windows), or ``path`` itself when the volume
    keeps no short names or the call fails."""
    if os.name != 'nt':
        return path
    import ctypes
    buf = ctypes.create_unicode_buffer(32768)
    try:
        n = ctypes.windll.kernel32.GetShortPathNameW(path, buf, len(buf))
    except (OSError, AttributeError):
        return path
    return buf.value if 0 < n < len(buf) else path


def ansi_form(path: str) -> str | None:
    """``path`` itself when the ANSI code page can represent it, else its 8.3 short form when
    that can (the path must exist), else None."""
    if ansi_ok(path):
        return path
    sp = short_path(path)
    return sp if ansi_ok(sp) else None


def ansi_scratch_root(sub: str) -> str | None:
    """A folder (created) for VoiceForge's temporary files of kind ``sub`` whose path the ANSI code
    page can represent: ``<work dir>\\<sub>``, else ``<temp dir>\\VoiceForge\\<sub>``, each as is or
    in its 8.3 short form. None when neither works (then :func:`work_dir` needs to be moved, e.g.
    with VOICEFORGE_WORK)."""
    cands = []
    try:
        cands.append(os.path.join(work_dir(), sub))
    except OSError as e:
        log.debug('work folder unusable: %s', e)
    cands.append(os.path.join(tempfile.gettempdir(), 'VoiceForge', sub))
    for d in cands:
        try:
            os.makedirs(d, exist_ok=True)
        except OSError as e:
            log.debug('cannot create %s: %s', d, e)
            continue
        a = ansi_form(os.path.abspath(d))
        if a:
            return a
    return None


def ansi_exe(exe: str, name: str | None = None) -> str:
    """A path that starts the program ``exe`` and that the ANSI code page can represent: ``exe``
    itself, its 8.3 short form, or a copy staged in ``<work dir>\\tools\\<name>-<tag>\\`` (refreshed
    when ``exe`` changes). When none of these is possible ``exe`` is returned unchanged and a
    warning is logged; check the result with :func:`ansi_ok` before running a tool of
    :data:`ANSI_ONLY_TOOLS`."""
    form = ansi_form(exe)
    if form:
        return form
    name = name or os.path.splitext(os.path.basename(exe))[0]
    staged = _stage_exe(exe, name)
    if staged:
        return staged
    log.warning('%s is on a path the ANSI code page (%s) cannot represent, and no copy could be made '
                'in an ANSI folder', exe, ansi_codepage())
    return exe


def _stage_exe(exe: str, name: str) -> str | None:
    """Copy ``exe`` to ``<ANSI scratch>\\tools\\<name>-<tag>\\<name>.exe`` (``tag`` from its path, size
    and modification time) unless that copy exists; other staged versions of ``name`` are removed
    (best effort: a running one stays). Returns the copy, or None."""
    root = ansi_scratch_root('tools')
    if root is None:
        return None
    try:
        st = os.stat(exe)
    except OSError:
        return None
    key = '%s|%d|%d' % (os.path.normcase(os.path.abspath(exe)), st.st_size, st.st_mtime_ns)
    tag = hashlib.sha1(key.encode('utf-8', 'surrogatepass')).hexdigest()[:12]
    d = os.path.join(root, '%s-%s' % (name, tag))
    dst = os.path.join(d, name + '.exe')
    if os.path.isfile(dst) and os.path.getsize(dst) == st.st_size:
        return dst
    tmp = '%s.%d.%d.tmp' % (dst, os.getpid(), threading.get_ident())      # unique per process and thread
    try:
        os.makedirs(d, exist_ok=True)
        shutil.copy2(exe, tmp)
        os.replace(tmp, dst)
    except OSError as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        if os.path.isfile(dst) and os.path.getsize(dst) == st.st_size:
            return dst                       # another process staged the same version meanwhile
        log.warning('cannot stage %s into %s: %s', exe, d, e)
        return None
    log.info('%s runs from %s (its own folder is not representable in the ANSI code page)', name, dst)
    for old in glob.glob(os.path.join(root, glob.escape(name) + '-*')):
        if os.path.normcase(old) != os.path.normcase(d):
            shutil.rmtree(old, ignore_errors=True)
    return dst


def ansi_path_problems() -> list[str]:
    """Plain-language warnings about folders the original engines cannot use because their paths
    have characters outside the ANSI code page; empty when everything is fine (or not Windows).

    * the VoiceForge folder, when no ANSI copy of sapi4render can be staged: the Microsoft and
      TruVoice engines cannot run at all;
    * the work folder, when neither it nor the temp folder has an ANSI form: Microsoft voices that
      are not saved in an ANSI folder cannot be loaded by the original engine."""
    if os.name != 'nt':
        return []
    out = []
    cp = ansi_codepage()
    if not ansi_ok(TOOLS_DIR) and ansi_form(TOOLS_DIR) is None and ansi_scratch_root('tools') is None:
        out.append('The VoiceForge folder (%s) has characters that the Windows ANSI code page (%s) cannot show, '
                   'and no work folder without such characters was found. The original Microsoft and TruVoice '
                   'engines cannot run from there: move the VoiceForge folder to a path with only such '
                   'characters (for example C:\\VoiceForge), or set VOICEFORGE_WORK to one.' % (VOICEFORGE_DIR, cp))
    if ansi_scratch_root('sapi4') is None:
        try:
            wd = work_dir()
        except OSError:
            wd = os.environ.get('VOICEFORGE_WORK', '(work folder)')
        out.append('The work folder (%s) has characters that the Windows ANSI code page (%s) cannot show and no '
                   'short 8.3 name. The original Microsoft engine cannot load voices staged there: set '
                   'VOICEFORGE_WORK to a folder whose path has only such characters (for example '
                   'C:\\VoiceForgeWork).' % (wd, cp))
    return out


def python_exe() -> str:
    return sys.executable or shutil.which('python') or 'python'


# ---------------------------------------------------------------------------------------------
# SAPI 4 runtime and install locations (added by B5; read-only)
# ---------------------------------------------------------------------------------------------
SAPI4_TTS_ENUMERATOR_CLSID = '{D67C0280-C743-11CD-80E5-00AA003E4B50}'


def sapi4_runtime_dll() -> str | None:
    """speech.dll of the installed SAPI 4 runtime (the TTS enumerator's InprocServer32), or None.

    Only clients that enumerate voices through SAPI 4 (MS Agent, `sapi4render --voice Name`) need it;
    `sapi4render --engine-dll/--voice-file` drives msttssyn.dll without it."""
    p = _reg_read('HKCR', r'CLSID\%s\InprocServer32' % SAPI4_TTS_ENUMERATOR_CLSID)
    if p:
        p = os.path.expandvars(p)
        if os.path.isfile(p):
            return p
    return None


def extracted_msttssyn_dll() -> str | None:
    """The msttssyn.dll shipped inside the pack (first of the Sam/Mary/Mike installer folders)."""
    root = extracted_root()
    if root:
        for stem in ('vSamVoiceInstaller', 'vMaryVoiceInstaller', 'vMikeVoiceInstaller'):
            p = os.path.join(root, stem, 'msttssyn.dll')
            if os.path.isfile(p):
                return p
    return None


def stock_ms_voice_dirs() -> dict:
    """{'sam': dir, 'mary': dir, 'mike': dir} of the extracted installer folders that exist.

    Each holds msttssyn.dll plus that voice's .vce/.cfg, so `--engine-dll <dir>\\msttssyn.dll`
    enumerates exactly that voice and its variants."""
    out = {}
    root = extracted_root()
    if root:
        for key in ('sam', 'mary', 'mike'):
            d = os.path.join(root, _MS_STOCK[key][0])
            if os.path.isfile(os.path.join(d, _MS_STOCK[key][1] + '.vce')):
                out[key] = d
    return out


def install_state_dir() -> str:
    """Machine-wide folder where installs record what they changed (manifests, backups).

    %ProgramData%\\VoiceForge on Windows. Only the generated (elevated) install scripts and
    `install.apply()` write here; this function does not create it."""
    base = os.environ.get('VOICEFORGE_INSTALL_STATE')
    if base:
        return base
    if os.name == 'nt':
        return os.path.join(os.environ.get('ProgramData') or r'C:\ProgramData', 'VoiceForge')
    return os.path.join(work_dir(), 'install-state')
