"""FL Studio singer: the VoiceForge Singer plugin (round 4, item 6).

Two parts, one under the other:

* **The plugin**: whether this VoiceForge has the plugin (``tools/singer/VoiceForge Singer.vst3``, which
  ``tools/singer/build.cmd`` builds), whether it is installed in the VST3 folder, whether that copy is this one and
  which VoiceForge folder it starts. Installing needs administrator rights, so, as everywhere in VoiceForge, you
  run the script yourself: **Install in FL Studio…** shows ``tools/singer/install.cmd`` in Explorer and says how
  (right-click, Run as administrator), and the page follows the install as it happens. Only when VoiceForge itself
  runs as administrator does it run the script (after asking). The page writes nothing outside VoiceForge.
* **Hear it without FL Studio**: a tune from the library sung by the plugin's singer the way FL Studio would play
  it (:func:`voiceforge.singer.host.simulate`): the first time through note by note, from the second time on from
  the learned phrases. Every time through is played, one after the other, and can be saved as WAVs. A change of
  a setting sings the song again a moment later (**Sing each change**), as on the other sound pages.
"""
from __future__ import annotations

import ctypes
import hashlib
import logging
import os
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from tkinter import ttk
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from ... import paths
from ..tooltip import tip
from ..widgets import FlowRow, button, check, combo, entry, page_part, spin, wrap_label
from .base import Page

log = logging.getLogger('voiceforge.gui.flstudio')

__all__ = ['FLStudioPage', 'plugin_paths', 'plugin_status', 'status_text', 'read_ini_folder', 'dll_version',
           'run_script', 'run_command', 'sing_song', 'vst3_folder', 'singer_log_path', 'voice_choices']

PLUGIN_NAME = 'VoiceForge Singer.vst3'
#: original filler words (the plugin's own default is empty: these are for trying it)
DEFAULT_LYRICS = 'old ma-chines can sing a-gain, ev-ery note from start to end'
DEFAULT_TUNE = 'twinkle'
GAP_S = 0.6                       # silence between two times through when they are played one after the other
RESING_MS = 900                   # a change sings again this long after the last change
WATCH_MS = 2000                   # while you run an install script, the status is read again this often
WATCH_S = 600                     # ... for at most this long


# =============================================================================================
# the plugin's files (no display)
# =============================================================================================
def vst3_folder() -> str:
    """The folder VST3 hosts search for 64-bit plugins (C:\\Program Files\\Common Files\\VST3)."""
    base = (os.environ.get('CommonProgramW6432') or os.environ.get('CommonProgramFiles')
            or r'C:\Program Files\Common Files')
    return os.path.join(base, 'VST3')


def plugin_paths(root: Optional[str] = None, vst3: Optional[str] = None) -> Dict[str, str]:
    """Where this VoiceForge's plugin, its scripts and the installed copy are."""
    root = os.path.abspath(root or paths.VOICEFORGE_DIR)
    here = os.path.join(root, 'tools', 'singer')
    bundle = os.path.join(here, PLUGIN_NAME)
    vst3 = vst3 or vst3_folder()
    inst = os.path.join(vst3, PLUGIN_NAME)
    return {'root': root, 'folder': here, 'bundle': bundle,
            'dll': os.path.join(bundle, 'Contents', 'x86_64-win', PLUGIN_NAME),
            'install': os.path.join(here, 'install.cmd'), 'uninstall': os.path.join(here, 'uninstall.cmd'),
            'vst3': vst3, 'installed': inst,
            'installed_dll': os.path.join(inst, 'Contents', 'x86_64-win', PLUGIN_NAME),
            'ini': os.path.join(inst, 'Contents', 'Resources', 'VoiceForge Singer.ini')}


def singer_log_path() -> str:
    """The log the plugin and its singer write (``VOICEFORGE_SINGER_LOG``, else in the temporary folder)."""
    return os.environ.get('VOICEFORGE_SINGER_LOG') or os.path.join(tempfile.gettempdir(), 'VoiceForge-singer.log')


def read_ini_folder(path: str) -> Optional[str]:
    """``folder=`` of the ``[voiceforge]`` section of the plugin's ini: the VoiceForge folder the installed plugin
    starts. Read as the plugin reads it (UTF-16 with a byte order mark, UTF-8, else the ANSI code page; ``;`` and
    ``#`` lines are comments). None when there is none."""
    try:
        with open(path, 'rb') as f:
            data = f.read(1 << 16)
    except OSError:
        return None
    if data[:2] in (b'\xff\xfe', b'\xfe\xff'):
        text = data.decode('utf-16', errors='replace')
    else:
        if data[:3] == b'\xef\xbb\xbf':
            data = data[3:]
        try:
            text = data.decode('utf-8')
        except UnicodeDecodeError:
            text = data.decode('mbcs' if os.name == 'nt' else 'latin-1', errors='replace')
    text = text.lstrip('\ufeff')
    section = ''
    for line in text.splitlines():
        s = line.strip()
        if not s or s[0] in ';#':
            continue
        if s.startswith('[') and s.endswith(']'):
            section = s[1:-1].strip().lower()
            continue
        k, eq, v = s.partition('=')
        if eq and section == 'voiceforge' and k.strip().lower() == 'folder':
            return v.strip() or None
    return None


def dll_version(path: str) -> Optional[str]:
    """The file version of a DLL ("1.3.0"), from its version resource; None when it has none."""
    if os.name != 'nt' or not os.path.isfile(path):
        return None
    try:
        from ctypes import wintypes as W
        ver = ctypes.WinDLL('version')
        ver.GetFileVersionInfoSizeW.argtypes = [W.LPCWSTR, ctypes.POINTER(W.DWORD)]
        ver.GetFileVersionInfoSizeW.restype = W.DWORD
        ver.GetFileVersionInfoW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, ctypes.c_void_p]
        ver.GetFileVersionInfoW.restype = W.BOOL
        ver.VerQueryValueW.argtypes = [ctypes.c_void_p, W.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
                                       ctypes.POINTER(W.UINT)]
        ver.VerQueryValueW.restype = W.BOOL
        size = ver.GetFileVersionInfoSizeW(path, None)
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(path, 0, size, buf):
            return None
        p, n = ctypes.c_void_p(), W.UINT()
        if not ver.VerQueryValueW(buf, '\\', ctypes.byref(p), ctypes.byref(n)) or n.value < 52 or not p.value:
            return None
        ffi = ctypes.cast(p, ctypes.POINTER(ctypes.c_uint32 * 13)).contents   # VS_FIXEDFILEINFO
        if ffi[0] != 0xFEEF04BD:
            return None
        return '%d.%d.%d' % (ffi[2] >> 16, ffi[2] & 0xFFFF, ffi[3] >> 16)
    except (OSError, AttributeError, ValueError):
        return None


_DIGESTS: Dict[str, Tuple[tuple, str]] = {}


def _digest(path: str) -> Optional[str]:
    """The SHA-1 of a file (kept while its size and time stay the same)."""
    try:
        st = os.stat(path)
        key = (st.st_size, st.st_mtime_ns)
        got = _DIGESTS.get(path)
        if got and got[0] == key:
            return got[1]
        with open(path, 'rb') as f:
            d = hashlib.sha1(f.read()).hexdigest()
        _DIGESTS[path] = (key, d)
        return d
    except OSError:
        return None


def _same_dir(a: str, b: str) -> bool:
    def norm(x: str) -> str:
        return os.path.normcase(os.path.abspath(x)).rstrip('\\/')
    try:
        return norm(a) == norm(b)
    except (TypeError, ValueError):
        return False


def plugin_status(p: Dict[str, str]) -> Dict[str, Any]:
    """``built``, ``version``, ``installed``, ``installed_version``, ``same`` (the installed copy is this one),
    ``folder`` (the VoiceForge the installed copy starts) and ``folder_here`` (it is this one)."""
    st: Dict[str, Any] = {'built': os.path.isfile(p['dll']), 'installed': os.path.isfile(p['installed_dll'])}
    st['version'] = dll_version(p['dll']) if st['built'] else None
    st['installed_version'] = dll_version(p['installed_dll']) if st['installed'] else None
    st['same'] = bool(st['built'] and st['installed'] and _digest(p['dll']) == _digest(p['installed_dll']))
    st['folder'] = read_ini_folder(p['ini']) if st['installed'] else None
    st['folder_here'] = bool(st['folder']) and _same_dir(st['folder'], p['root'])
    return st


def status_text(st: Dict[str, Any], p: Dict[str, str]) -> Tuple[str, str]:
    """What the page says about the plugin, and how it stands: 'ready', 'install' (install it, or again) or
    'build' (this VoiceForge has no plugin)."""
    lines = []
    if st['built']:
        lines.append('This VoiceForge has the plugin%s.' % (', version %s' % st['version'] if st['version'] else ''))
    else:
        lines.append('This VoiceForge has no plugin: it is in the release download, or build it with '
                     'tools\\singer\\build.cmd (tools\\singer\\README.md says how).')
    if not st['installed']:
        lines.append('It is not installed: FL Studio cannot find it yet.')
        return ' '.join(lines), ('install' if st['built'] else 'build')
    where = 'Installed in %s' % p['vst3']
    if st['installed_version']:
        where += ' (version %s)' % st['installed_version']
    if not st['folder']:
        lines.append(where + ', but it does not know where VoiceForge is: install it again.')
        return ' '.join(lines), 'install'
    if not st['folder_here']:
        lines.append(where + ', but it starts the VoiceForge in %s. To use this one, install it again from here.'
                     % st['folder'])
        return ' '.join(lines), 'install'
    if st['built'] and not st['same']:
        lines.append(where + ': an older or other build than this one. Install it again to use this one.')
        return ' '.join(lines), 'install'
    lines.append(where + ', and it starts this VoiceForge: ready for FL Studio.')
    return ' '.join(lines), 'ready'


def run_command(script: str) -> str:
    """The command that runs an install script, for a command prompt opened as administrator."""
    return '"%s"' % script


def run_script(script: str) -> Tuple[int, str]:
    """Run an install script in this process's rights (VoiceForge runs as administrator) without its pause at the
    end; its exit code and what it printed."""
    # cmd /c ""script" /q": the outer quotes keep a path with spaces, ( or & whole
    r = subprocess.run('cmd /d /c ""%s" /q"' % script, cwd=os.path.dirname(script), capture_output=True,
                       text=True, timeout=300, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return r.returncode, ((r.stdout or '') + (r.stderr or '')).strip()


# =============================================================================================
# hearing it (no display)
# =============================================================================================
def tune_choices() -> List[Tuple[str, str]]:
    """(label, name) of the library's tunes."""
    from ...sing import melodies
    return [(d.get('title') or d['name'], d['name']) for d in melodies.catalog()]


def fit_shift(melody, voice: str) -> Tuple[int, str]:
    """Whole octaves that move ``melody`` into the range of ``voice`` (as the Sing page's 'auto'), and the range
    ("G#1 to D#4"; '' when it cannot be measured)."""
    from ...sing.melody import midi_to_hz
    from ...sing.render import choose_transpose
    from ...singer.voices import voice_info
    try:
        info = voice_info(voice)
    except Exception as e:                       # noqa: BLE001 - a voice that cannot be measured sings unmoved
        log.info('range of %s: %s', voice, e)
        return 0, ''
    shift = choose_transpose(melody, midi_to_hz(info['low']), midi_to_hz(info['high']), midi_to_hz(info['sweet']),
                             'auto')
    return int(shift), '%s to %s' % (info['low_name'], info['high_name'])


def sing_song(tune: str, lyrics: str, voice: str, transpose: Any = 'auto', passes: int = 2, offline: bool = False,
              latency: Any = 'auto', rate: int = 48000) -> Dict[str, Any]:
    """Sing a library tune through the plugin's singer as FL Studio would play it ``passes`` times (in real time,
    or as an export). Returns ``passes`` (each time through, float32), ``stats`` (each time's: windows, learned
    phrases used, late notes), ``rate``, ``latency`` (the lookahead, s), ``shift`` (semitones), ``range`` and
    ``problems``."""
    from ...sing import melodies
    from ...singer.host import simulate, song_from_melody
    mel = melodies.get(tune)
    if transpose == 'auto':
        shift, rng = fit_shift(mel, voice)
    else:
        shift, rng = int(transpose), ''
    notes, tempo = song_from_melody(mel)
    for n in notes:
        n.pitch += shift
    settings = {'voice': voice, 'lyrics': lyrics, 'latency': latency}
    results, session = simulate(notes, tempo, settings, passes=max(1, int(passes)), rate=rate,
                                mode='offline' if offline else 'realtime')
    return {'passes': [np.asarray(r.audio, np.float32) for r in results], 'stats': [dict(r.stats) for r in results],
            'rate': rate, 'latency': float(session.latency_s), 'shift': shift, 'range': rng,
            'problems': list(session.problems), 'tempo': tempo}


def voice_choices(engines: bool) -> List[Tuple[str, str]]:
    """(label, key) of every voice that can sing, as the plugin lists them; ``engines`` False leaves out TruVoice
    and TTS3000 (listing those starts their engines: seconds)."""
    from ...singer.voices import list_voices
    try:
        return [(v['label'], v['key']) for v in list_voices(include_engines=engines)]
    except Exception as e:                       # noqa: BLE001 - an engine that cannot list its voices: skip it
        log.warning('singer voices: %s', e)
        return []


def ordinal(k: int) -> str:
    return {1: '1st', 2: '2nd', 3: '3rd'}.get(k, '%dth' % k)


def result_text(res: Dict[str, Any], voice_label: str) -> str:
    """What the page says about a song it sang."""
    parts = []
    move = res['shift']
    if move:
        octs = abs(move) // 12
        how = ('%d octave%s' % (octs, '' if octs == 1 else 's')) if move % 12 == 0 else '%d semitones' % abs(move)
        parts.append('Moved %s %s to fit %s%s.' % (how, 'up' if move > 0 else 'down', voice_label,
                                                  ' (%s)' % res['range'] if res['range'] else ''))
    elif res['range']:
        parts.append('%s sings best from %s.' % (voice_label, res['range']))
    parts.append('Lookahead %.2g s.' % res['latency'])
    for k, st in enumerate(res['stats'], 1):
        late = int(st.get('late', 0))
        if k == 1 or not st.get('phrases_used'):
            how = 'note by note (%d window%s)' % (st.get('windows', 0), '' if st.get('windows', 0) == 1 else 's')
        else:
            how = 'from %d learned phrase%s' % (st['phrases_used'], '' if st['phrases_used'] == 1 else 's')
        parts.append('%s time: %s, %s.' % (ordinal(k), how, 'no note late' if not late
                                           else '%d note%s late' % (late, '' if late == 1 else 's')))
    for pr in res.get('problems') or []:
        parts.append('Problem: %s.' % str(pr).rstrip('.'))
    return ' '.join(parts)


# =============================================================================================
# the page
# =============================================================================================
class FLStudioPage(Page):
    key = 'flstudio'
    title = 'FL Studio singer'
    subtitle = 'VoiceForge Singer, an instrument plugin for FL Studio: install it, and hear how it sings.'
    help_topic = 'fl-studio-singer'
    nav_tip = ('VoiceForge Singer, a plugin for FL Studio: draw notes, type words, and any VoiceForge voice sings '
               'them. Install it here, and hear how it sings.')

    def build(self, body: ttk.Frame) -> None:
        body.columnconfigure(0, weight=1)
        self.paths = plugin_paths()
        self.status: Dict[str, Any] = {}
        self.result: Optional[Dict[str, Any]] = None
        self.result_key: Optional[tuple] = None
        self._job = None
        self._want_again = False
        self._resing_after: Optional[str] = None
        self._voices: List[Tuple[str, str]] = []
        self._voices_loaded = False
        self._watch_after: Optional[str] = None
        self._watching: Optional[tuple] = None
        self._build_plugin_part(page_part(body, 0, 'The plugin', 'Whether VoiceForge Singer is ready for FL '
                                                                  'Studio, and installing it.', first=True))
        self._build_try_part(page_part(body, 1, 'Hear it without FL Studio', 'A tune from the library, sung the way '
                                                                         'the plugin sings it in FL Studio.'))
        self.refresh_status()

    # ------------------------------------------------------------------ the plugin
    def _build_plugin_part(self, part: ttk.Frame) -> None:
        self.status_label = wrap_label(ttk.Label(part, text='', justify='left'))
        self.status_label.grid(row=0, column=0, sticky='ew')
        acts = FlowRow(part)
        acts.grid(row=1, column=0, sticky='ew', pady=(8, 0))
        self.install_btn = acts.add(button(
            acts, 'Install in FL Studio…', self.install,
            'Install the plugin into the VST3 folder, where FL Studio looks for plugins, and tell it where this '
            'VoiceForge is: shows tools\\singer\\install.cmd, which you run as administrator (right-click it). '
            'Close FL Studio, or take the plugin out of your projects, before you install it again.',
            style='Accent.TButton'))
        self.uninstall_btn = acts.add(button(
            acts, 'Uninstall…', self.uninstall,
            'Remove the plugin from the VST3 folder: shows tools\\singer\\uninstall.cmd, which you run as '
            'administrator. Your FL Studio projects keep their lyrics and settings; they sing again once it is '
            'installed again.'))
        acts.add(button(acts, 'Copy run command', self.copy_command,
                        'Copy the command that runs install.cmd: paste it into a command prompt opened as '
                        'administrator.'))
        acts.add(button(acts, 'Open the plugin\'s folder', self.open_folder,
                        'Open tools\\singer in Explorer: the plugin, its install scripts and its README.'))
        acts.add(button(acts, 'Open the log', self.open_log,
                        'Open the log the plugin and its singer write (in your temporary folder): what went wrong '
                        'when it does not sing.'))
        acts.add(button(acts, 'Check again', self.refresh_status,
                        'Look again whether the plugin is built and installed.'))
        how = wrap_label(ttk.Label(part, justify='left', text=(
            'Then, in FL Studio: Options > Manage plugins > Find installed plugins. VoiceForge Singer is listed '
            'with the instruments (Generators). Add it to a channel, draw notes in its piano roll and type the '
            'words into its window: each syllable takes the next note.')))
        how.grid(row=2, column=0, sticky='ew', pady=(10, 0))
        row = FlowRow(part)
        row.grid(row=3, column=0, sticky='ew', pady=(6, 0))
        row.add(button(row, 'Manual: FL Studio singer', lambda: self.app.open_manual('fl-studio-singer'),
                       'Installing the plugin, using it in FL Studio, and what to do when it does not sing.'))

    def refresh_status(self) -> None:
        self.status = plugin_status(self.paths)
        text, how = status_text(self.status, self.paths)
        self.status_label.configure(text=text)
        self.install_btn.configure(text='Install again…' if self.status['installed'] else 'Install in FL Studio…')
        self.install_btn.state(['!disabled'] if self.status['built'] else ['disabled'])
        self.uninstall_btn.state(['!disabled'] if self.status['installed'] else ['disabled'])
        self.state_how = how

    def install(self) -> None:
        p = self.paths
        if not os.path.isfile(p['dll']) or not os.path.isfile(p['install']):
            self.app.show_error('This VoiceForge has no plugin to install: build it with tools\\singer\\build.cmd '
                                '(tools\\singer\\README.md says how).')
            return
        what = ('It copies the plugin into %s and writes into it where this VoiceForge is, so the plugin can start '
                'it. Close FL Studio first, or take the plugin out of the projects you have open.' % p['vst3'])
        self._script(p['install'], 'Install VoiceForge Singer', what, 'installing the plugin',
                     'VoiceForge Singer is installed. In FL Studio: Options > Manage plugins > Find installed plugins.')

    def uninstall(self) -> None:
        p = self.paths
        self._script(p['uninstall'], 'Uninstall VoiceForge Singer',
                     'It removes the plugin from %s. Close FL Studio first.' % p['vst3'], 'uninstalling the plugin',
                     'VoiceForge Singer is uninstalled.')

    def _script(self, script: str, title: str, what: str, label: str, success: str) -> None:
        """Run an install script: yourself, as administrator (VoiceForge shows it and follows what it does), or,
        when VoiceForge runs as administrator, by VoiceForge after asking."""
        from ... import install as I
        name = os.path.basename(script)
        if not I.is_elevated():
            copy = (' (or paste Copy run command into a command prompt opened as administrator)'
                    if script == self.paths['install'] else '')
            self.app.info(title, 'Changing the VST3 folder needs administrator rights, so you run the script '
                                 'yourself: in the folder that opens, right-click %s and choose Run as '
                                 'administrator%s. %s\n\nThis page shows the result as soon as it is done.'
                          % (name, copy, what))
            self._open(script, select=True)
            self._watch(time.monotonic() + WATCH_S, self.status.get('installed'))
            return
        if not self.app.ask_yes_no(title, 'VoiceForge runs as administrator, so it can run %s itself. %s\n\n'
                                          'Run it now?' % (name, what)):
            return

        def done(res):
            code, out = res
            self.refresh_status()
            if code == 0:
                self.app.set_status(success)
            else:
                self.app.show_error('%s did not work (%s ended with %d).' % (label.capitalize(), name, code), out)
        self.app.run_job(label, lambda job: run_script(script), done, busy=[self.install_btn, self.uninstall_btn],
                         cancellable=False)

    def _watch(self, until: float, installed_before) -> None:
        """While you run a script: read the status again every few seconds, until it changed (or for a while)."""
        if self._watch_after is not None:
            try:
                self.after_cancel(self._watch_after)
            except tk.TclError:
                pass
        self._watch_after = None
        self._watching = (until, installed_before, self.status_label.cget('text'))
        self._watch_after = self.after(WATCH_MS, self._watch_tick)

    def _watch_tick(self) -> None:
        self._watch_after = None
        if self._watching is None:
            return
        until, before, text = self._watching
        self.refresh_status()
        if self.status_label.cget('text') != text or self.status.get('installed') != before:
            self._watching = None
            self.app.set_status('VoiceForge Singer is %s.' % ('installed' if self.status.get('installed')
                                                              else 'not installed'))
            return
        if time.monotonic() < until:
            self._watch_after = self.after(WATCH_MS, self._watch_tick)
        else:
            self._watching = None

    def copy_command(self) -> None:
        cmd = run_command(self.paths['install'])
        try:
            self.clipboard_clear()
            self.clipboard_append(cmd)
            self.app.set_status('run command copied to the clipboard')
        except tk.TclError as e:
            self.app.show_error('Cannot use the clipboard: %s' % e)

    def open_folder(self) -> None:
        self._open(self.paths['folder'])

    def open_log(self) -> None:
        path = singer_log_path()
        if not os.path.isfile(path):
            self.app.info('No log yet', 'There is no log yet: the plugin writes it (%s) once FL Studio switches it '
                                        'on.' % path)
            return
        self._open(path)

    def _open(self, path: str, select: bool = False) -> None:
        """Open a file or folder (``select``: show the folder with the file selected)."""
        if self.app.testing:
            self.app.messages.append(('select' if select else 'open', path))
            return
        try:
            if sys.platform == 'win32' and select:
                subprocess.Popen('explorer /select,"%s"' % path)
            elif sys.platform == 'win32':
                os.startfile(path)                               # type: ignore[attr-defined]
            else:
                subprocess.Popen(['xdg-open', os.path.dirname(path) if select else path])
        except OSError as e:
            self.app.show_error('Cannot open %s: %s' % (path, e))

    # ------------------------------------------------------------------ hearing it
    def _build_try_part(self, part: ttk.Frame) -> None:
        intro = wrap_label(ttk.Label(part, justify='left', text=(
            'A tune from the library, sung by the plugin\'s singer the way FL Studio plays it: the first time '
            'through it meets each note as it comes; from the second time on it sings the phrases it learned. '
            'In FL Studio the notes are yours, and the plugin\'s window has the singing settings.')))
        intro.grid(row=0, column=0, sticky='ew')
        grid = ttk.Frame(part)
        grid.grid(row=1, column=0, sticky='ew', pady=(8, 0))
        grid.columnconfigure(1, weight=1)
        self.tunes = tune_choices()
        names = [n for _, n in self.tunes]
        first = DEFAULT_TUNE if DEFAULT_TUNE in names else (names[0] if names else '')
        self.tune_var = tk.StringVar(value=next((l for l, n in self.tunes if n == first), ''))
        self.lyrics_var = tk.StringVar(value=DEFAULT_LYRICS)
        from ...singer.voices import DEFAULT_VOICE
        self.voice_key = DEFAULT_VOICE
        self.voice_var = tk.StringVar(value='')
        self.transpose_var = tk.IntVar(value=0)
        self.fit_var = tk.BooleanVar(value=True)
        self.passes_var = tk.IntVar(value=2)
        self.export_var = tk.BooleanVar(value=False)
        from ...singer.session import LATENCIES
        self.lookaheads = [('Auto', 'auto')] + [('%g s' % x, x) for x in LATENCIES]
        self.lookahead_var = tk.StringVar(value='Auto')
        r = 0
        ttk.Label(grid, text='Tune:').grid(row=r, column=0, sticky='w', padx=(0, 8), pady=2)
        self.tune_combo = combo(grid, self.tune_var, [l for l, _ in self.tunes],
                                'The tune from the library (note data only: the words are yours).', width=30)
        self.tune_combo.grid(row=r, column=1, sticky='ew', pady=2)
        r += 1
        ttk.Label(grid, text='Words:').grid(row=r, column=0, sticky='w', padx=(0, 8), pady=2)
        self.lyrics_entry = entry(grid, self.lyrics_var, 'The words, as you would type them into the plugin: each '
                                  'syllable takes the next note; hyphens split a word (ma-chines). When they run '
                                  'out they start again.', width=30)
        self.lyrics_entry.grid(row=r, column=1, sticky='ew', pady=2)
        r += 1
        ttk.Label(grid, text='Voice:').grid(row=r, column=0, sticky='w', padx=(0, 8), pady=2)
        self.voice_combo = combo(grid, self.voice_var, [], 'The voice that sings: Sam, Mary and Mike, your voices, '
                                 'TruVoice, TTS3000 and the Wave Synth presets (the same list as in the plugin).',
                                 width=30)
        self.voice_combo.grid(row=r, column=1, sticky='ew', pady=2)
        r += 1
        ttk.Label(grid, text='Transpose:').grid(row=r, column=0, sticky='w', padx=(0, 8), pady=2)
        tr = ttk.Frame(grid)
        tr.grid(row=r, column=1, sticky='w', pady=2)
        self.transpose_spin = spin(tr, self.transpose_var, -36, 36, 1, 'Move the tune by semitones (when Fit the '
                                   'voice is off). In FL Studio you draw the notes where the voice sings them.',
                                   width=5)
        self.transpose_spin.pack(side='left')
        self.fit_check = check(tr, 'Fit the voice', self.fit_var, 'Move the tune by whole octaves into the range '
                               'where the voice sings best (as the Sing page does).')
        self.fit_check.pack(side='left', padx=(10, 0))
        r += 1
        ttk.Label(grid, text='Times through:').grid(row=r, column=0, sticky='w', padx=(0, 8), pady=2)
        tt = ttk.Frame(grid)
        tt.grid(row=r, column=1, sticky='w', pady=2)
        self.passes_spin = spin(tt, self.passes_var, 1, 4, 1, 'How many times FL Studio plays the song: the first '
                                'time the singer meets the notes, from the second time it sings what it learned.',
                                width=4)
        self.passes_spin.pack(side='left')
        ttk.Label(tt, text='Lookahead:').pack(side='left', padx=(12, 4))
        self.lookahead_combo = combo(tt, self.lookahead_var, [l for l, _ in self.lookaheads],
                                     'How early FL Studio sends the notes (the plugin\'s latency). Auto measures '
                                     'this voice, these words and this computer.', width=6)
        self.lookahead_combo.pack(side='left')
        self.export_check = check(tt, 'As an export', self.export_var, 'Sing it as FL Studio exports a song to a '
                                  'file: the plugin waits for the singer, so no note is ever late. Off: as FL '
                                  'Studio plays it, in real time on this computer.')
        self.export_check.pack(side='left', padx=(12, 0))
        acts = FlowRow(part)
        acts.grid(row=2, column=0, sticky='ew', pady=(10, 0))
        self.sing_btn = acts.add(button(acts, '♪ Sing it', self.sing, 'Sing the tune through the plugin\'s singer '
                                        'and play every time through, one after the other.', style='Accent.TButton'))
        acts.add(button(acts, '■', self.app.stop_audio, 'Stop playback.', width=3))
        self.each_var = tk.BooleanVar(value=True)
        acts.add(check(acts, 'Sing each change', self.each_var, 'A moment after you change a setting, sing the tune '
                       'again and play it, so every change is heard (once it has sung).'))
        self.save_btn = acts.add(button(acts, 'Save WAVs…', self.save_wavs, 'Save each time through as a WAV '
                                        '(NAME-1.wav, NAME-2.wav...).'))
        self.result_label = wrap_label(ttk.Label(part, text='Not sung yet.', justify='left'))
        self.result_label.grid(row=3, column=0, sticky='ew', pady=(8, 0))
        self.play_row = FlowRow(part)
        self.play_row.grid(row=4, column=0, sticky='ew', pady=(6, 0))
        self._play_buttons: List[ttk.Button] = []
        self._fill_voices(voice_choices(False))
        for var in (self.tune_var, self.lyrics_var, self.voice_var, self.transpose_var, self.fit_var, self.passes_var,
                    self.export_var, self.lookahead_var):
            var.trace_add('write', lambda *_: self._changed())
        self.fit_var.trace_add('write', lambda *_: self._fit_changed())
        self._fit_changed()
        self._show_result()

    def _fill_voices(self, voices: List[Tuple[str, str]]) -> None:
        if not voices:
            return
        self._voices = voices
        self.voice_combo.configure(values=[l for l, _ in voices])
        label = next((l for l, k in voices if k == self.voice_key), None)
        if label is None:
            label, self.voice_key = voices[0]
        if self.voice_var.get() != label:
            self.voice_var.set(label)

    def on_show(self) -> None:
        self.refresh_status()
        if not self._voices_loaded:
            self._voices_loaded = True
            self.app.run_job('listing the singers', lambda job: voice_choices(True),
                             lambda vs: self._fill_voices(vs), cancellable=False)

    def _fit_changed(self) -> None:
        self.transpose_spin.state(['disabled'] if self.fit_var.get() else ['!disabled'])

    def _key(self) -> tuple:
        """What the song is sung with now."""
        tune = next((n for l, n in self.tunes if l == self.tune_var.get()), DEFAULT_TUNE)
        lab = self.voice_var.get()
        self.voice_key = next((k for l, k in self._voices if l == lab), self.voice_key)
        la = next((v for l, v in self.lookaheads if l == self.lookahead_var.get()), 'auto')
        try:
            tr = 'auto' if self.fit_var.get() else int(self.transpose_var.get())
        except (tk.TclError, ValueError):
            tr = 'auto'
        try:
            passes = min(4, max(1, int(self.passes_var.get())))
        except (tk.TclError, ValueError):
            passes = 2
        return (tune, self.lyrics_var.get().strip(), self.voice_key, tr, passes, bool(self.export_var.get()), la)

    def singing(self) -> bool:
        return self._job is not None

    def sing(self, autoplay: bool = True) -> None:
        """Sing the tune as set now (after the song being sung, when one is)."""
        if self._resing_after is not None:
            try:
                self.after_cancel(self._resing_after)
            except tk.TclError:
                pass
            self._resing_after = None
        if self._job is not None:
            self._want_again = True
            return
        key = self._key()
        tune, words, voice, tr, passes, offline, la = key
        if not words:
            self.app.show_error('Type some words first: each syllable takes the next note.')
            return
        self.result_label.configure(text='Singing…')

        def work(job):
            return sing_song(tune, words, voice, tr, passes, offline, la)

        def done(res):
            self._job = None
            self.result, self.result_key = res, key
            self._show_result()
            if autoplay and not self._want_again:
                self.play()
            self._again()

        def failed(job):
            self._job = None
            self.result_label.configure(text='It did not sing: %s' % (job.error if job.error else 'cancelled'))
            if job.error and not job.cancelled:
                self.app.show_job_error(job)
            self._again()
        # (a job run at once, as in the tests, calls done() before run_job returns)
        self._job = True
        job = self.app.run_job('singing the song', work, done, on_error=failed, busy=[self.sing_btn])
        if self._job is True:
            self._job = job

    def _again(self) -> None:
        if self._want_again:
            self._want_again = False
            self.sing()

    def _changed(self) -> None:
        """A setting changed: sing again a moment later (Sing each change, once it has sung)."""
        self._show_text()
        if not self.each_var.get() or self.result is None:
            return
        if self._resing_after is not None:
            try:
                self.after_cancel(self._resing_after)
            except tk.TclError:
                pass
        self._resing_after = self.after(RESING_MS, self._resing)

    def _resing(self) -> None:
        self._resing_after = None
        if self.result is not None and self.result_key != self._key():
            self.sing()

    def _show_text(self) -> None:
        """The line about the song sung last (and whether the settings changed since)."""
        res = self.result
        if self._job is not None:
            return                                      # it says Singing… until the song is sung
        if res is None:
            self.result_label.configure(text='Not sung yet.')
            return
        label = self.voice_var.get() or self.voice_key
        text = result_text(res, next((l for l, k in self._voices if k == self.result_key[2]), label))
        if self.result_key != self._key():
            text += ' (The settings changed since: ♪ Sing it to hear them.)'
        self.result_label.configure(text=text)

    def _show_result(self) -> None:
        """The song sung last: its line, a play button for each time through, Save WAVs."""
        res = self.result
        self.play_row.clear()
        self._play_buttons = []
        self._show_text()
        if res is None:
            self.save_btn.state(['disabled'])
            return
        self.save_btn.state(['!disabled'])
        for k in range(len(res['passes'])):
            b = button(self.play_row, '▶ %s time' % ordinal(k + 1), lambda k=k: self.play(k),
                       'Play the %s time through: %s.' % (ordinal(k + 1), 'the singer meets each note as it comes'
                                                          if k == 0 else 'from what it learned'))
            self.play_row.add(b)
            self._play_buttons.append(b)
        if len(res['passes']) > 1:
            b = button(self.play_row, '▶ All', self.play, 'Play every time through, one after the other.')
            self.play_row.add(b)
            self._play_buttons.append(b)

    def play(self, k: Optional[int] = None) -> None:
        res = self.result
        if res is None:
            return
        if k is None:
            gap = np.zeros(int(GAP_S * res['rate']), np.float32)
            parts = []
            for i, a in enumerate(res['passes']):
                if i:
                    parts.append(gap)
                parts.append(a)
            pcm = np.concatenate(parts) if parts else np.zeros(0, np.float32)
        else:
            pcm = res['passes'][k]
        self.app.play(np.clip(pcm, -1.0, 1.0), res['rate'])

    def save_wavs(self) -> None:
        res = self.result
        if res is None:
            return
        path = self.app.ask_save_file(title='Save each time through as', defaultextension='.wav',
                                      initialfile='singer.wav', filetypes=[('WAV files', '*.wav')])
        if not path:
            return
        from ...wavio import write_wav
        stem = path[:-4] if path.lower().endswith('.wav') else path
        out = []
        try:
            for k, a in enumerate(res['passes'], 1):
                p = '%s-%d.wav' % (stem, k)
                write_wav(p, (np.clip(a, -1.0, 1.0) * 32767).astype(np.int16), res['rate'])
                out.append(p)
        except OSError as e:
            self.app.show_error('Cannot save the WAVs: %s' % e)
            return
        self.app.set_status('saved %s' % ', '.join(os.path.basename(p) for p in out))
