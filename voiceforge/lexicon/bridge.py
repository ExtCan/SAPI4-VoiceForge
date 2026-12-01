"""Drive the original engines' ``ILexPronounce`` through ``sapi4render lex`` (tools/sapi4render, 1.2+)
without touching the real dictionaries.

Every run is sandboxed (docs/formats/lexicons.md §4):

* ``--overlay FROM=TO`` points the engine's dictionary file(s) at a scratch copy: the Microsoft
  ``<engine folder>\\Lex`` folder, the TruVoice ``english.dic`` (default and HKCU-named path), and for
  TTS3000 ``%WINDIR%\\LHSP`` and ``%WINDIR%\\TEMP`` (its per-instance dictionary files) plus
  ``--temp-dir`` for the dictionary compiler's ``tmpnam()`` files;
* ``--reg-override`` shows TruVoice an ``HKCU\\...\\Dictionary`` ``ENGLISH`` value naming the scratch
  file (a key that exists only inside that process: the registry is not touched);
* ``--sandbox`` refuses every other file write of the engine DLLs (reported in ``file_log``);
* ``--msgbox yes`` answers the engines' message boxes (TruVoice's "Save Lexicon in ...?").
The registry is never written (sapi4render's permanent write guard).
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from typing import Optional, Sequence

import numpy as np

from .. import paths
from ..errors import EngineError
from ..engines import sapi4
from . import ms as _ms
from . import truvoice as _tv

log = logging.getLogger('voiceforge.lexicon.bridge')

_CREATE_NO_WINDOW = 0x08000000

DEFAULT_VOICES = {'microsoft': 'Sam', 'truvoice': 'Adult Male #1, American English (TruVoice)',
                  'tts3000': 'Adult Male #1 British English (L&H)'}


@dataclass
class LexOp:
    """One ILexPronounce call: op = 'add' | 'get' | 'remove' | 'query'; charset 'ipa' | 'engine' |
    'text'; lexicon = ILexPronounce2 dwLex (-1: plain ILexPronounce)."""
    op: str
    word: str = ''
    pron: str = ''
    charset: str = 'engine'
    pos: int = 0
    lexicon: int = -1

    def tsv(self) -> str:
        for v in (self.word, self.pron):
            if any(c in v for c in '\t\r\n'):
                raise ValueError('tabs and line breaks are not allowed in %r' % v)
        lex = '' if self.lexicon < 0 else str(self.lexicon)
        return '\t'.join([self.op, self.word, self.pron, str(int(self.pos)), self.charset, lex])


@dataclass
class LexRun:
    """Result of one ``sapi4render lex`` process."""
    results: list
    render: Optional[dict]
    pcm: Optional[np.ndarray] = None
    rate: int = 0
    segments: object = None
    file_log: list = field(default_factory=list)
    raw: dict = field(default_factory=dict)
    lexicon_after: Optional[bytes] = None      # the scratch dictionary file after the run (engine-written)
    stderr: str = ''

    def blocked_writes(self) -> list:
        return [e for e in self.file_log if e.get('action') == 'blocked']


def available() -> bool:
    """True when sapi4render (with the lex command) can drive at least one engine here."""
    return sapi4.available()


def _exe() -> str:
    if os.name != 'nt':
        raise EngineError('the original SAPI 4 engines run on Windows only')
    exe = sapi4.exe_path()
    if not exe:
        raise EngineError('tools/sapi4render/sapi4render.exe is missing (build it with tools/sapi4render/build.cmd)')
    return exe


def _short_temp() -> str:
    """A short ANSI folder for TTS3000's tmpnam() files (the engine keeps them in 56-byte buffers)."""
    base = paths.short_path(tempfile.gettempdir())
    d = tempfile.mkdtemp(prefix='vfl', dir=base)
    return paths.short_path(d)


def _ms_lex_dirs(engine_dll: Optional[str], voice_dir: Optional[str], voice_file: Optional[str]) -> list[str]:
    dirs = []
    inst = paths.installed_ms_engine_dir()
    if inst:
        dirs.append(inst)
    if engine_dll:
        dirs.append(os.path.dirname(os.path.abspath(engine_dll)))
    if voice_dir:
        dirs.append(os.path.abspath(voice_dir))
    if voice_file:
        dirs.append(os.path.dirname(os.path.abspath(voice_file)))
    for d in paths.stock_ms_voice_dirs().values():
        dirs.append(d)
    ext = paths.extracted_msttssyn_dll()
    if ext:
        dirs.append(os.path.dirname(ext))
    out = []
    for d in dirs:
        lex = _ms.lex_dir_for_engine(d)
        if lex.lower() not in (x.lower() for x in out):
            out.append(lex)
    return out


def _tv_dic_paths() -> list[str]:
    out = []
    reg = _tv.registry_path()
    if reg:
        out.append(reg)
    try:
        from ..tv import installed_dll, registered_dll
        for dll in (registered_dll(), installed_dll()):
            if dll:
                out.append(os.path.join(os.path.dirname(dll), 'english.dic'))
    except ImportError:                                # pragma: no cover
        pass
    win = os.environ.get('WINDIR') or os.environ.get('SystemRoot')
    if win:
        out.append(os.path.join(win, 'lhsp', 'tv', 'english.dic'))
    res = []
    for p in out:
        if p.lower() not in (x.lower() for x in res):
            res.append(p)
    return res


def _sandbox_args(engine: str, work: str, lexicon_bytes: Optional[bytes], voice: str, engine_dll: Optional[str],
                  voice_dir: Optional[str], voice_file: Optional[str]):
    """sapi4render options that point ``engine``'s dictionary files into ``work`` (see the module
    docstring). Returns (args, scratch dictionary path or None, temp dir or None, voice,
    (engine_dll, voice_dir)) - the last two change when the MS voice is served from the pack."""
    args: list[str] = []
    scratch_lex = None
    tmpdir = None
    if engine == 'microsoft':
        lexdir = os.path.join(work, 'mslex')
        os.makedirs(lexdir, exist_ok=True)
        scratch_lex = os.path.join(lexdir, _ms.user_name() + '.lex')
        with open(scratch_lex, 'wb') as f:
            f.write(lexicon_bytes if lexicon_bytes is not None else _ms.HEADER)
        if voice_file is None and voice_dir is None and engine_dll is None and not sapi4.runtime_installed():
            engine_dll, voice_dir, voice = sapi4._resolve_offline(voice)
        for d in _ms_lex_dirs(engine_dll, voice_dir, voice_file):
            args += ['--overlay', '%s=%s' % (d, lexdir)]
    elif engine == 'truvoice':
        scratch_lex = os.path.join(work, 'english.dic')
        with open(scratch_lex, 'wb') as f:
            f.write(lexicon_bytes or b'')
        # the engine's own per-user setting, shown only to this process (read-only overlay key),
        # plus file overlays of the default paths in case the engine looks there anyway
        args += ['--reg-override', '%s|%s=%s' % (_tv.REG_KEY, _tv.REG_VALUE, scratch_lex)]
        for p in _tv_dic_paths():
            args += ['--overlay', '%s=%s' % (p, scratch_lex)]
    else:
        win = os.environ.get('WINDIR') or os.environ.get('SystemRoot') or r'C:\WINDOWS'
        args += ['--overlay', '%s=%s' % (os.path.join(win, 'LHSP'), os.path.join(work, 'lhsp')),
                 '--overlay', '%s=%s' % (os.path.join(win, 'TEMP'), os.path.join(work, 'wintemp'))]
        tmpdir = _short_temp()
        args += ['--temp-dir', tmpdir]
    return args, scratch_lex, tmpdir, voice, (engine_dll, voice_dir)


def run(engine: str, ops: Sequence[LexOp], voice: Optional[str] = None, *, lexicon_bytes: Optional[bytes] = None,
        text: Optional[str] = None, out_wav: Optional[str] = None, dump_segments: bool = False,
        engine_dll: Optional[str] = None, voice_dir: Optional[str] = None, voice_file: Optional[str] = None,
        timeout: float = 120.0, keep_scratch: bool = False) -> LexRun:
    """Run ``ops`` on a fresh engine instance in a sandbox, optionally rendering ``text`` afterwards
    in the same instance (so session-only TTS3000 words apply).

    ``lexicon_bytes``: the dictionary file the engine should see (Microsoft ``.lex`` / TruVoice
    ``english.dic`` contents; None = an empty one, so the user's real words never leak into a test).
    The real dictionary files are never opened for writing."""
    from .common import engine_id
    engine = engine_id(engine)
    exe = _exe()
    voice = voice or DEFAULT_VOICES[engine]
    root = paths.ansi_scratch_root('lexicon')
    if not root:
        raise EngineError('no folder for temporary files whose path the ANSI code page can show; set VOICEFORGE_WORK')
    work = tempfile.mkdtemp(prefix='x', dir=root)
    tmpdir = None
    try:
        args = ['lex', 'script' if ops else 'render', '--voice', voice, '--sandbox', '--msgbox', 'yes',
                '--timeout', '%g' % timeout]
        sb, scratch_lex, tmpdir, voice, (engine_dll, voice_dir) = _sandbox_args(
            engine, work, lexicon_bytes, voice, engine_dll, voice_dir, voice_file)
        args[args.index('--voice') + 1] = voice
        args += sb
        if ops:
            script = os.path.join(work, 'ops.tsv')
            with open(script, 'w', encoding='utf-8', newline='\n') as f:
                f.write('\n'.join(o.tsv() for o in ops) + '\n')
            args += ['--script', script]
        wav = None
        seg_path = None
        if text is not None:
            wav = os.path.abspath(out_wav) if out_wav else os.path.join(work, 'out.wav')
            tf = os.path.join(work, 'text.txt')
            with open(tf, 'w', encoding='utf-8', newline='') as f:
                f.write(text)
            args += ['--text-file', tf, '--out', wav]
            if dump_segments and engine == 'microsoft':
                seg_path = os.path.join(work, 'segs.json')
                args += ['--dump-segments', seg_path]
        elif not ops:
            raise ValueError('nothing to do: no operations and no text')
        args += sapi4._engine_args(engine_dll, voice_dir, voice_file, False)
        log.debug('sapi4render %s', subprocess.list2cmdline(args))
        try:
            p = subprocess.run([exe] + args, capture_output=True, timeout=timeout + 60.0, cwd=work,
                               creationflags=_CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired as e:
            raise EngineError('sapi4render lex timed out after %.0f s' % (timeout + 60.0)) from e
        except OSError as e:
            raise EngineError('cannot run %s: %s' % (exe, e)) from e
        out = p.stdout.decode('utf-8', 'replace')
        err = p.stderr.decode('utf-8', 'replace')
        if p.returncode in (1, 2) and not out.strip() and ('unknown option' in err or 'usage:' in err):
            raise EngineError('%s does not know "lex" (needs sapi4render 1.2; rebuild with tools/sapi4render/build.cmd): %s'
                              % (exe, err.strip().splitlines()[0] if err.strip() else ''))
        try:
            j = json.loads(out[out.index('{'):]) if '{' in out else None
        except ValueError:
            j = None
        if j is None or p.returncode not in (0, 3):
            msg = ' | '.join(ln for ln in err.strip().splitlines() if ln.strip())[-600:] or out.strip()[-300:]
            raise EngineError('sapi4render lex failed (exit %d: %s): %s' % (p.returncode, sapi4._rc_meaning(p.returncode), msg))
        res = LexRun(results=j.get('results', []), render=j.get('render'), file_log=j.get('file_log', []), raw=j, stderr=err)
        if wav and res.render:
            if res.render.get('status') != 'done':
                raise EngineError('the engine did not finish the test sentence (status %s)' % res.render.get('status'))
            res.rate, res.pcm = sapi4.read_wav(wav)
            if seg_path and os.path.isfile(seg_path):
                res.segments = sapi4.load_segment_dump(seg_path)
        if scratch_lex and os.path.isfile(scratch_lex):
            with open(scratch_lex, 'rb') as f:
                res.lexicon_after = f.read()
        if res.blocked_writes():
            log.info('sandbox refused %d engine file write(s): %s', len(res.blocked_writes()),
                     ', '.join(e.get('path', '') for e in res.blocked_writes()[:4]))
        return res
    finally:
        if not keep_scratch:
            shutil.rmtree(work, ignore_errors=True)
            if tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)


def phonemes(engine: str, voice: str, text: str, timeout: float = 60.0) -> dict:
    """``ITTSCentral::Phoneme`` (the L&H engines implement it) in the sandbox: {'ipa': str|None,
    'engine': str|None}. The user dictionaries are hidden from the engine (empty scratch copies)."""
    from .common import engine_id
    engine = engine_id(engine)
    exe = _exe()
    root = paths.ansi_scratch_root('lexicon')
    if not root:
        raise EngineError('no folder for temporary files whose path the ANSI code page can show; set VOICEFORGE_WORK')
    work = tempfile.mkdtemp(prefix='p', dir=root)
    tmpdir = None
    try:
        sb, _, tmpdir, voice, _ = _sandbox_args(engine, work, None, voice, None, None, None)
        args = ['phonemes', '--voice', voice, '--text', text, '--sandbox', '--msgbox', 'yes'] + sb
        try:
            p = subprocess.run([exe] + args, capture_output=True, timeout=timeout, cwd=work,
                               creationflags=_CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired as e:
            raise EngineError('sapi4render phonemes timed out after %.0f s' % timeout) from e
        except OSError as e:
            raise EngineError('cannot run %s: %s' % (exe, e)) from e
        out = p.stdout.decode('utf-8', 'replace')
        try:
            d = json.loads(out[out.index('{'):])
        except ValueError:
            err = p.stderr.decode('utf-8', 'replace')
            raise EngineError('sapi4render phonemes failed (exit %d): %s' % (p.returncode, err.strip()[-300:] or out[-300:])) from None
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)
    res = {'ipa': None, 'engine': None}
    for r in d.get('results', []):
        if str(r.get('hr', '')).lower() in ('0x00000000', '0x0'):
            res[r.get('charset')] = r.get('phonemes')
    return res


__all__ = ['LexOp', 'LexRun', 'DEFAULT_VOICES', 'available', 'run', 'phonemes']
