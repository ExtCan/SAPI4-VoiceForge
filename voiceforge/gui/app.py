"""The VoiceForge desktop program: main window, navigation, status bar, dialogs, jobs.

:class:`VoiceForgeApp` owns the Tk root, the theme, the open voices (:class:`~.session.Session`),
the audio player, the background-job runner and the pages. Pages talk to it for everything that
leaves the page: ``run_job``, ``show_error``, ``ask_*`` file dialogs, ``play``, ``show_page``,
``open_manual``, ``set_status``.

Dialog methods are deliberately thin wrappers, so tests can run the whole program without a person:
with ``testing=True`` errors and messages are collected in ``app.errors`` / ``app.messages`` instead
of dialogs, sound is muted, and ``ask_*`` answers come from ``app.auto_answers``.

Extreme values mode (ARCHITECTURE 16): View > Extreme values switches :mod:`voiceforge.limits` on or off
(:meth:`VoiceForgeApp.set_extreme`); sliders that know an extreme range widen, a red EXTREME badge shows in the
status bar, pages with an ``on_extreme(on)`` method are told, and the setting is saved next to the GUI
settings (``extreme_mode.json``) for the next start.
"""
from __future__ import annotations

import logging
import os
import sys
import tkinter as tk
import traceback
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .. import __version__, cli, limits, paths
from ..errors import VoiceForgeError
from . import audio
from .pages import PAGES, SECTIONS, Page, PageSpec, load_page, resolve_key
from .session import Session, VoiceEntry
from .settings import Settings
from .theme import ThemeManager
from .tooltip import tip
from . import winshell
from .widgets import ErrorDialog, ExtremeBadge, ParamSlider, confirm_crash_twice
from .worker import Job, JobRunner

log = logging.getLogger('voiceforge.gui.app')

__all__ = ['VoiceForgeApp', 'run', 'ASSETS_DIR', 'icon_path', 'truvoice_dll', 'probe_engines', 'engine_state']

ASSETS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets')
APP_ID = winshell.APP_ID


def run_idle_bounded(root: tk.Misc, limit: int = 2000, seconds: float = 1.0) -> int:
    """Run pending idle work like ``update_idletasks``, but give up after ``limit`` callbacks or
    ``seconds``: a layout that keeps re-scheduling itself must never keep the window from closing.
    Returns how many idle callbacks ran."""
    import time
    import _tkinter
    flags = _tkinter.IDLE_EVENTS | _tkinter.DONT_WAIT
    end = time.monotonic() + seconds
    n = 0
    while n < limit and time.monotonic() < end:
        if not root.tk.dooneevent(flags):
            break
        n += 1
    return n


def icon_path(name: str = 'voiceforge.ico') -> Optional[str]:
    p = os.path.join(ASSETS_DIR, name)
    return p if os.path.isfile(p) else None


def truvoice_dll() -> Optional[str]:
    """The TruVoice American English engine, if any: :func:`voiceforge.tv.installed_dll` (which honours
    ``VOICEFORGE_TRUVOICE`` and the registered path), else ``%SystemRoot%\\lhsp\\tv\\tv_enua.dll``."""
    try:
        from ..tv import installed_dll
        p = installed_dll()
        if p and os.path.isfile(p):
            return p
    except Exception as e:                                   # the TruVoice package is optional here
        log.debug('voiceforge.tv.installed_dll failed: %s', e)
    windir = os.environ.get('SystemRoot') or os.environ.get('WINDIR')
    if not windir:
        return None
    p = os.path.join(windir, 'lhsp', 'tv', 'tv_enua.dll')
    return p if os.path.isfile(p) else None


def offline_data_ready() -> bool:
    """True when the offline pronunciation data is there (:func:`voiceforge.firstrun.needed` is False). A fresh
    release has none until the first-run step (Home page, or ``voiceforge setup``) builds it."""
    try:
        from .. import firstrun
        return not firstrun.needed()
    except Exception as e:                                   # noqa: BLE001 - report as missing, never crash
        log.debug('firstrun.needed failed: %s', e)
        return False


def probe_engines() -> Dict[str, Any]:
    """What this machine can do (runs in a worker: it may unpack the pack on first use)."""
    info: Dict[str, Any] = {'python': offline_data_ready()}
    try:
        from ..ms.pipeline import available_engines
        eng = available_engines()
        info['ms_engine'] = bool(eng['engine'])
        info['hybrid'] = bool(eng['hybrid'])
    except Exception as e:                                   # report, never crash the probe
        info['ms_engine'] = info['hybrid'] = False
        info['ms_engine_error'] = str(e)
    try:
        from ..engines import lhharness, sapi4
        info['sapi4render'] = sapi4.exe_path(build=False)
        info['sapi4_runtime'] = sapi4.runtime_installed() if os.name == 'nt' else False
        info['lh_harness'] = lhharness.harness_exe(build=False) is not None
    except Exception as e:
        info['sapi4render'] = None
        info['sapi4_runtime'] = info['lh_harness'] = False
        info['bridge_error'] = str(e)
    info['msttssyn'] = paths.msttssyn_dll()
    info['installed_ms_dir'] = paths.installed_ms_engine_dir()
    info['lh_installed'] = paths.installed_lh_dir()
    info['truvoice'] = truvoice_dll()
    info['pack'] = paths.pack_root()
    try:
        info['stock_ms'] = bool(paths.stock_ms_voice('sam'))
    except (KeyError, FileNotFoundError, OSError, VoiceForgeError):
        info['stock_ms'] = False
    try:
        info['lh_voices'] = len(cli.lh_voices())
    except Exception:
        info['lh_voices'] = 0
    info['characters'] = {}
    try:
        from .. import character                             # added in the character-voices build
        for name, backend in character.backends().items():
            try:
                info['characters'][name] = dict(backend.available())
            except Exception as e:
                info['characters'][name] = {'ok': False, 'why': str(e)}
    except ImportError:
        pass
    except Exception as e:
        info['characters_error'] = str(e)
    try:                                                     # round 3: MS Agent driver and Fantasia X
        from ..agent import msagent
        info['msagent'] = bool(msagent.available(build=False))
        info['msagent_chars'] = len(msagent.characters()) if info['msagent'] else 0
    except Exception as e:                                   # noqa: BLE001 - optional module
        info['msagent'] = False
        info['msagent_error'] = str(e)
    try:
        from .. import fantasiax
        dll = fantasiax.dll_path(build=False)
        info['fantasiax'] = dll
        info['fantasiax_fxdsp'] = bool(dll and fantasiax.dll_info(dll).get('fxdsp'))
    except Exception as e:                                   # noqa: BLE001 - optional module
        info['fantasiax'] = None
        info['fantasiax_fxdsp'] = False
        info['fantasiax_error'] = str(e)
    info['recording_devices'] = audio.input_devices()
    info['playback'] = audio.playback_available()
    return info


def engine_state(info: Dict[str, Any]) -> Dict[str, bool]:
    """Yes/no per engine from :func:`probe_engines`: a character backend's own verdict wins, else the
    files found (the TruVoice DLL, the L&H harness)."""
    chars = info.get('characters') or {}

    def backend(name: str, fallback: Any) -> bool:
        if name in chars:
            return bool(chars[name].get('ok'))
        return bool(fallback)
    return {'ms_engine': bool(info.get('ms_engine')), 'lh': backend('tts3000', info.get('lh_harness')),
            'truvoice': backend('truvoice', info.get('truvoice')), 'sapi4_runtime': bool(info.get('sapi4_runtime')),
            'python': bool(info.get('python', True)), 'microphone': bool(info.get('recording_devices')),
            'msagent': bool(info.get('msagent')),
            'fantasiax': bool(info.get('fantasiax'))}


# =============================================================================================
# error wording
# =============================================================================================
def is_user_error(exc: BaseException) -> bool:
    """True for errors the user can fix from the message alone (no traceback needed): bad input,
    a file that is not what it should be, a missing or locked file. Engine failures
    (:class:`~voiceforge.errors.EngineError`) and internal errors are not."""
    from ..errors import EngineError
    if isinstance(exc, EngineError):
        return False
    return isinstance(exc, (VoiceForgeError, OSError))


def missing_setup_hint(text: str) -> Optional[str]:
    """The first-run hint for an error about a missing offline pronunciation file (a fresh release builds them
    once from the user's own engine; the raw error only named the file), else None."""
    low = str(text).lower()
    try:
        from .. import firstrun
        built = firstrun.BUILT_FILES
    except Exception:                                        # noqa: BLE001
        return None
    if not any(n.lower() in low for n in built) or not ('missing' in low or 'no such file' in low
                                                        or 'unreadable' in low or 'not found' in low):
        return None
    if not firstrun.needed():
        return None
    return ('The offline pronunciation data has not been built yet. Press "Build now" in the One-time setup box on '
            'the Home page (or run "voiceforge setup"): it builds it from your own Microsoft engine in a few minutes.')


def friendly_error(exc: BaseException) -> Optional[str]:
    """A plain sentence for common errors whose own text is technical, else None."""
    text = str(exc)
    low = text.lower()
    hint = missing_setup_hint(text)
    if hint:
        return hint
    if 'not an ole compound file' in low or 'bad signature' in low:
        return ('This file is not a Microsoft SAPI 4 voice (.vce). Open the .vce file of a voice (its .cfg comes '
                'along), or a VoiceForge project folder.')
    if isinstance(exc, OSError):
        work = os.environ.get('VOICEFORGE_WORK')
        fn = getattr(exc, 'filename', None)
        if work and fn and os.path.normcase(os.path.abspath(str(fn))) == os.path.normcase(os.path.abspath(work)):
            from .settings import work_dir_problem
            return work_dir_problem(exc)
        if isinstance(exc, FileNotFoundError) and fn:
            return 'The file or folder %s does not exist (any more).' % fn
        if isinstance(exc, PermissionError) and fn:
            return ('Windows refused access to %s. It may be open in another program, read-only, or in a '
                    'protected folder.' % fn)
    return None


# =============================================================================================
# window size
# =============================================================================================
#: smallest client area (width, height) at 100 % text size; every page fits it without sideways scrolling
MIN_SIZE = (1000, 620)
#: the first window's client area at 100 % text size (smaller screens get less)
DEFAULT_SIZE = (1360, 880)


def ui_scale(root: tk.Misc) -> float:
    """The text-size factor of the screen: 1.0 at 96 dpi (100 %), 1.5 at 144 dpi (150 %)."""
    try:
        return max(1.0, float(root.winfo_fpixels('1i')) / 96.0)
    except tk.TclError:
        return 1.0


def work_area(root: tk.Misc) -> Tuple[int, int, int, int]:
    """(x, y, width, height) of the primary monitor without the taskbar (Windows), else the screen."""
    if sys.platform == 'win32':
        try:
            import ctypes
            from ctypes import wintypes
            r = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0):    # SPI_GETWORKAREA
                if r.right > r.left and r.bottom > r.top:
                    return int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top)
        except (OSError, AttributeError, ValueError):
            pass
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    return 0, 0, sw, max(200, sh - 48)


def window_frame(scale: float = 1.0) -> Tuple[int, int]:
    """Extra (width, height) of the window around its client area: borders, title bar and menu bar."""
    if sys.platform == 'win32':
        try:
            import ctypes
            gsm = ctypes.windll.user32.GetSystemMetrics
            border = gsm(32) + gsm(92)                          # SM_CXSIZEFRAME + SM_CXPADDEDBORDER
            border_y = gsm(33) + gsm(92)                        # SM_CYSIZEFRAME + SM_CXPADDEDBORDER
            extra_w, extra_h = 2 * border, gsm(4) + gsm(15) + 2 * border_y   # + SM_CYCAPTION + SM_CYMENU
            if 0 < extra_w < 200 and 0 < extra_h < 300:
                return int(extra_w), int(extra_h)
        except (OSError, AttributeError, ValueError):
            pass
    return int(round(16 * scale)), int(round(60 * scale))


def plan_geometry(work: Tuple[int, int, int, int], scale: float,
                  frame: Tuple[int, int]) -> Tuple[Tuple[int, int], Tuple[int, int, int, int]]:
    """((min width, min height), (width, height, x, y)) of the main window for a monitor work area
    ``(x, y, w, h)``, the text-size factor and the window frame. Both sizes are client areas; the
    whole window, frame included, always fits the work area (a 1366x768 laptop gets 1350x~660)."""
    wx, wy, ww, wh = work
    fw, fh = frame
    avail_w, avail_h = max(320, ww - fw), max(240, wh - fh)
    min_w = min(int(round(MIN_SIZE[0] * scale)), avail_w)
    min_h = min(int(round(MIN_SIZE[1] * scale)), avail_h)
    w = max(min_w, min(int(round(DEFAULT_SIZE[0] * scale)), avail_w - int(round(40 * scale))))
    h = max(min_h, min(int(round(DEFAULT_SIZE[1] * scale)), avail_h - int(round(16 * scale))))
    x = wx + max(0, (ww - w - fw) // 2)
    y = wy + max(0, (wh - h - fh) // 3)
    return (min_w, min_h), (w, h, x, y)


def fit_saved_geometry(geo: str, work: Tuple[int, int, int, int], frame: Tuple[int, int],
                       minimum: Tuple[int, int]) -> Optional[str]:
    """A saved ``WxH+X+Y`` made to fit the work area (smaller and moved on screen when needed), or
    None when it cannot be read."""
    import re
    m = re.fullmatch(r'(\d+)x(\d+)([+-]-?\d+)([+-]-?\d+)', str(geo).strip())
    if not m:
        return None
    w, h = int(m.group(1)), int(m.group(2))
    x, y = int(m.group(3).replace('+-', '-').lstrip('+')), int(m.group(4).replace('+-', '-').lstrip('+'))
    wx, wy, ww, wh = work
    fw, fh = frame
    w = max(minimum[0], min(w, ww - fw))
    h = max(minimum[1], min(h, wh - fh))
    x = min(max(x, wx), max(wx, wx + ww - w - fw))
    y = min(max(y, wy), max(wy, wy + wh - h - fh))
    return '%dx%d+%d+%d' % (w, h, x, y)


class VoiceForgeApp:
    """The main window. ``testing=True`` collects dialogs instead of showing them (see module doc)."""

    def __init__(self, root: Optional[tk.Tk] = None, theme: Optional[str] = None,
                 settings: Optional[Settings] = None, probe: bool = True, testing: bool = False,
                 synchronous_jobs: bool = False):
        self.testing = testing
        self.root = root or tk.Tk(className='VoiceForge')
        self.root.title('VoiceForge')
        self.settings = settings or Settings.load()
        self._load_extreme()
        # size and place the window before anything creates its Windows frame (the theme does, for the
        # title bar colour): a position set later is ignored once the menu bar is attached
        self._initial_geometry()
        self.theme = ThemeManager(self.root, theme or self.settings.theme or 'auto')
        self.player = audio.Player()
        self.player.muted = testing
        self.session = Session()
        self.jobs = JobRunner(self.root, self._jobs_changed, synchronous=synchronous_jobs)
        self.root._vf_report_callback_error = self._callback_error       # type: ignore[attr-defined]
        self.root.report_callback_exception = self._tk_exception         # type: ignore[assignment]
        self.engines: Dict[str, Any] = {}
        self.errors: List[dict] = []
        self.messages: List[tuple] = []
        self.auto_answers: Dict[str, Any] = {}
        self.pages: Dict[str, Page] = {}
        #: the page specs by key (navigation text and tooltips without importing the pages)
        self._classes: Dict[str, PageSpec] = {s.key: s for s in PAGES}
        #: page classes imported so far (a page module is imported when its page is first built)
        self._loaded: Dict[str, type] = {}
        self.page_order: List[str] = [s.key for s in PAGES]
        self.current_page: Optional[str] = None
        self.nav_var = tk.StringVar()
        self.status_var = tk.StringVar(value='Ready.')
        self._images: Dict[str, tk.PhotoImage] = {}
        self._set_icon()
        self._build_menu()
        self._build_layout()
        self.session.subscribe(self._session_event)
        self.theme.subscribe(self._theme_changed)
        self.root.protocol('WM_DELETE_WINDOW', self.quit)
        self._bind_keys()
        self.update_title()
        if self.settings.problem:                     # e.g. VOICEFORGE_WORK names a file: say so once
            self.set_status('The work folder cannot be used; see the message.')
            self.root.after(300, lambda: self.info('Work folder unavailable', self.settings.problem))
        if probe:
            self.probe_engines()

    # =========================================================================================
    # construction
    # =========================================================================================
    def _set_icon(self) -> None:
        ico = icon_path()
        try:
            if ico and sys.platform == 'win32':
                self.root.iconbitmap(default=ico)
            png = icon_path('voiceforge_64.png')
            if png:
                self._images['icon'] = tk.PhotoImage(master=self.root, file=png)
                self.root.iconphoto(True, self._images['icon'])
            small = icon_path('voiceforge_32.png')
            if small:
                self._images['logo'] = tk.PhotoImage(master=self.root, file=small)
        except tk.TclError as e:
            log.info('icon not set: %s', e)

    def _initial_geometry(self) -> None:
        """Size the window for this screen: the monitor's work area (without the taskbar) and the text
        size (150 % makes everything 1.5 times bigger). A saved size is kept when it still fits."""
        scale = ui_scale(self.root)
        work = work_area(self.root)
        frame = window_frame(scale)
        (min_w, min_h), (w, h, x, y) = plan_geometry(work, scale, frame)
        self.root.minsize(min_w, min_h)
        self.geometry_plan = {'scale': scale, 'work': work, 'frame': frame, 'min': (min_w, min_h),
                              'size': (w, h, x, y)}
        geo = self.settings.geometry
        if geo and not self.testing:
            fitted = fit_saved_geometry(geo, work, frame, (min_w, min_h))
            if fitted:
                try:
                    self.root.geometry(fitted)
                    return
                except tk.TclError:
                    pass
        self.root.geometry('%dx%d+%d+%d' % (w, h, x, y))

    def _build_menu(self) -> None:
        m = tk.Menu(self.root, tearoff=False)
        f = tk.Menu(m, tearoff=False)
        f.add_command(label='Open voice file…', accelerator='Ctrl+O', command=self.open_file_dialog)
        f.add_command(label='Open project folder…', command=self.open_project_dialog)
        self.recent_menu = tk.Menu(f, tearoff=False, postcommand=self._fill_recent)
        f.add_cascade(label='Open recent', menu=self.recent_menu)
        f.add_separator()
        f.add_command(label='Save', accelerator='Ctrl+S', command=self.save_current)
        f.add_command(label='Save as .vce…', command=lambda: self.save_current(ask=True))
        f.add_command(label='Save project folder…', command=lambda: self.save_current(ask=True, project=True))
        f.add_separator()
        f.add_command(label='Close voice', command=self.close_current)
        f.add_separator()
        f.add_command(label='Exit', accelerator='Ctrl+Q', command=self.quit)
        m.add_cascade(label='File', menu=f)
        v = tk.Menu(m, tearoff=False)
        self.theme_var = tk.StringVar(value=self.theme.mode)
        for label, val in (('Follow Windows', 'auto'), ('Light', 'light'), ('Dark', 'dark')):
            v.add_radiobutton(label=label + ' theme', value=val, variable=self.theme_var,
                              command=lambda val=val: self.set_theme(val))
        v.add_separator()
        self.extreme_var = tk.BooleanVar(value=limits.extreme())
        v.add_checkbutton(label='Extreme values (past the normal limits)', variable=self.extreme_var,
                          command=lambda: self.set_extreme(self.extreme_var.get()))
        v.add_separator()
        self.view_menu = v
        m.add_cascade(label='View', menu=v)
        h = tk.Menu(m, tearoff=False)
        h.add_command(label='Help for this page', accelerator='F1', command=self.help_current)
        h.add_command(label='Manual', command=lambda: self.open_manual('getting-started'))
        h.add_command(label='Troubleshooting', command=lambda: self.open_manual('troubleshooting'))
        h.add_command(label='Glossary', command=lambda: self.open_manual('glossary'))
        h.add_separator()
        h.add_command(label='About VoiceForge', command=self.about)
        m.add_cascade(label='Help', menu=h)
        self.root.configure(menu=m)
        self.menu = m

    def _build_layout(self) -> None:
        root = self.root
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        main = ttk.Frame(root)
        main.grid(row=0, column=0, sticky='nsew')
        main.columnconfigure(1, weight=1)
        main.rowconfigure(0, weight=1)
        # ---- sidebar
        side = ttk.Frame(main, style='Sidebar.TFrame', padding=(0, 6, 0, 4))
        side.grid(row=0, column=0, sticky='ns')
        self.sidebar = side
        logo = ttk.Frame(side, style='Sidebar.TFrame', padding=(14, 0, 14, 4))
        logo.pack(fill='x')
        if 'logo' in self._images:
            ttk.Label(logo, image=self._images['logo'], style='Sidebar.TLabel').pack(side='left', padx=(0, 8))
        logo_label = ttk.Label(logo, text='VoiceForge', style='Logo.TLabel')
        logo_label.pack(side='left')
        # the version sits in the logo's tooltip (and Help > About), so all the pages fit the smallest window
        tip(logo_label, 'VoiceForge %s: make your own voices for the 1999 speech engines of MS Agent.' % __version__)
        self.nav_buttons: Dict[str, ttk.Radiobutton] = {}
        self.nav_headings: Dict[str, ttk.Label] = {}
        self._nav_styles()
        headings = dict(SECTIONS)
        section = None
        for i, key in enumerate(self.page_order):
            spec = self._classes[key]
            if spec.section != section:
                section = spec.section
                head = headings.get(section, '')
                if head:
                    lab = ttk.Label(side, text=head.upper(), style='NavHead.Sidebar.TLabel')
                    lab.pack(fill='x', padx=(16, 6), pady=(1, 0))
                    self.nav_headings[section] = lab
            b = ttk.Radiobutton(side, text=spec.title, value=key, variable=self.nav_var,
                                style='Compact.Nav.Toolbutton', command=lambda k=key: self.show_page(k), width=15)
            b.pack(fill='x', padx=6, pady=0)
            shortcut = ' (Ctrl+%d)' % ((i + 1) % 10) if i < 10 else ''
            tip(b, lambda k=key, sc=shortcut: self._nav_tip(k) + sc)
            self.nav_buttons[key] = b
            self.view_menu.add_command(label=spec.title, accelerator='Ctrl+%d' % ((i + 1) % 10) if i < 10 else '',
                                       command=lambda k=key: self.show_page(k))
        filler = ttk.Frame(side, style='Sidebar.TFrame')
        filler.pack(fill='both', expand=True)
        self.theme_btn = ttk.Button(side, text=self._theme_btn_text(), command=self.toggle_theme,
                                    style='Sidebar.TButton')
        self.theme_btn.pack(fill='x', padx=12, pady=(6, 4))
        tip(self.theme_btn, 'Switch between the light and the dark look. View > theme can also follow the '
                            'Windows setting.')
        # ---- content
        self.content = ttk.Frame(main)
        self.content.grid(row=0, column=1, sticky='nsew')
        self.content.columnconfigure(0, weight=1)
        self.content.rowconfigure(0, weight=1)
        # ---- status bar
        bar = ttk.Frame(root, style='Status.TFrame', padding=(10, 3))
        bar.grid(row=1, column=0, sticky='ew')
        bar.columnconfigure(1, weight=1)
        self.engines_label = ttk.Label(bar, text='Engines: checking…', style='Status.TLabel')
        self.engines_label.grid(row=0, column=0, sticky='w', padx=(0, 16))
        tip(self.engines_label, self._engines_tip)
        self.status_label = ttk.Label(bar, textvariable=self.status_var, style='Status.TLabel', anchor='w')
        self.status_label.grid(row=0, column=1, sticky='ew')
        tip(self.status_label, lambda: self.status_var.get())
        self.job_label = ttk.Label(bar, text='', style='Status.TLabel')
        self.job_label.grid(row=0, column=2, sticky='e', padx=(10, 6))
        self.progress = ttk.Progressbar(bar, mode='indeterminate', length=160)
        self.progress.grid(row=0, column=3, padx=4)
        tip(self.progress, 'Progress of the running job.')
        self.cancel_btn = ttk.Button(bar, text='Cancel', command=self.cancel_jobs, style='Small.TButton')
        self.cancel_btn.grid(row=0, column=4, padx=(4, 0))
        self.extreme_badge = ExtremeBadge(
            bar, 'EXTREME', 'Extreme values mode is on: sliders and fields reach past the normal limits, up to the '
                            "original engines' hard limits. Values known to crash an engine work for previews and "
                            'WAV export only. Turn it off in View > Extreme values.', cursor='hand2')
        self.extreme_badge.grid(row=0, column=5, padx=(8, 0))
        self.extreme_badge.bind('<Button-1>', lambda e: self.open_manual('extreme-mode'))
        if not limits.extreme():
            self.extreme_badge.hide()
        tip(self.cancel_btn, 'Cancel the running job. A step inside the original engine finishes on its own in '
                             'the background; its result is discarded.')
        self.progress.grid_remove()
        self.cancel_btn.grid_remove()

    def _bind_keys(self) -> None:
        r = self.root
        r.bind_all('<F1>', lambda e: self.help_current())
        r.bind_all('<Control-o>', lambda e: self.shortcut_open())
        r.bind_all('<Control-s>', lambda e: self.shortcut_save())
        r.bind_all('<Control-q>', lambda e: self.quit())
        for i, key in enumerate(self.page_order[:10]):
            r.bind_all('<Control-Key-%d>' % ((i + 1) % 10), lambda e, k=key: self.show_page(k))
        # Tk's Text inserts a line break on Ctrl+O; in VoiceForge Ctrl+O opens a file everywhere
        r.bind_class('Text', '<Control-o>', lambda e: (self.shortcut_open(), 'break')[1])
        # Escape cancels a running job (the root's tag: dialogs keep their own Escape)
        r.bind('<Escape>', self._escape, add='+')

    def shortcut_open(self) -> None:
        """Ctrl+O: the current page's own Open (``page.open_shortcut()``) or File > Open voice file."""
        fn = getattr(self.pages.get(self.current_page or ''), 'open_shortcut', None)
        if callable(fn):
            fn()
        else:
            self.open_file_dialog()

    def shortcut_save(self) -> None:
        """Ctrl+S: the current page's own Save (``page.save_shortcut()``) or File > Save."""
        fn = getattr(self.pages.get(self.current_page or ''), 'save_shortcut', None)
        if callable(fn):
            fn()
        else:
            self.save_current()

    def _escape(self, _e=None) -> None:
        jobs = [j for j in self.jobs.active if j.cancellable]
        if jobs:
            self.cancel_jobs()
            self.set_status('Cancelling %s…' % jobs[-1].label)

    # =========================================================================================
    # pages
    # =========================================================================================
    def _nav_styles(self) -> None:
        """The compact navigation buttons and the group headings of the sidebar (derived from the theme's
        ``Nav.Toolbutton`` and ``Sidebar.TLabel``, so they follow light/dark)."""
        s = ttk.Style(self.root)
        s.configure('Compact.Nav.Toolbutton', padding=(12, 1, 12, 0))   # 17 pages and 5 headings fit 620 px
        s.configure('NavHead.Sidebar.TLabel', font='VFSmall', padding=0)

    def page_class(self, key: str) -> type:
        """The page class of ``key``, importing its module on first use (:func:`voiceforge.gui.pages.load_page`)."""
        key = resolve_key(key)
        cls = self._loaded.get(key)
        if cls is None:
            spec = self._classes.get(key)
            if spec is None:
                raise KeyError('no page %r' % key)
            cls = load_page(spec)
            self._loaded[key] = cls
            b = getattr(self, 'nav_buttons', {}).get(key)
            title = getattr(cls, 'title', '') or spec.title
            if b is not None and title and str(b.cget('text')) != title:
                b.configure(text=title)
        return cls

    def _nav_tip(self, key: str) -> str:
        cls = self._loaded.get(key)
        spec = self._classes[key]
        if cls is not None and not key == 'manual':
            return getattr(cls, 'nav_tip', '') or getattr(cls, 'subtitle', '') or spec.nav_tip
        return spec.nav_tip

    def page(self, key: str) -> Page:
        """The page ``key`` (or one of its aliases, e.g. 'lexicon'), built on first use."""
        key = resolve_key(key)
        p = self.pages.get(key)
        if p is None:
            cls = self.page_class(key)
            p = cls(self.content, self)
            self.pages[key] = p
            p.grid(row=0, column=0, sticky='nsew')
            p.grid_remove()
            self.theme.recolor(p)
        return p

    def build_all_pages(self) -> None:
        for key in self.page_order:
            self.page(key)

    def show_page(self, key: str) -> Page:
        key = resolve_key(key)
        p = self.page(key)
        if self.current_page and self.current_page != key and self.current_page in self.pages:
            self.pages[self.current_page].grid_remove()
        p.grid()
        self.current_page = key
        self.nav_var.set(key)
        self.settings.last_page = key
        try:
            p.on_show()
        except Exception as e:
            self.show_exception(e, 'showing the %s page' % p.title)
        return p

    def help_current(self) -> None:
        p = self.pages.get(self.current_page or '')
        if p is not None:
            p.help()
        else:
            self.open_manual('getting-started')

    def open_manual(self, topic: str = 'getting-started', anchor: Optional[str] = None) -> None:
        p = self.show_page('manual')
        opener = getattr(p, 'open_topic', None)
        if callable(opener):
            opener(topic, anchor)

    # =========================================================================================
    # theme
    # =========================================================================================
    def _theme_btn_text(self) -> str:
        return '☀  Light mode' if self.theme.dark else '☾  Dark mode'

    def toggle_theme(self) -> None:
        self.set_theme('light' if self.theme.dark else 'dark')

    def set_theme(self, mode: str) -> None:
        self.theme.mode = mode
        self.theme_var.set(mode)
        self.settings.theme = mode
        self.theme.apply(self.theme.resolve(mode))

    def _theme_changed(self) -> None:
        if hasattr(self, 'theme_btn'):
            self.theme_btn.configure(text=self._theme_btn_text())
        for p in self.pages.values():
            try:
                p.on_theme()
            except tk.TclError:
                pass

    # =========================================================================================
    # extreme values mode (ARCHITECTURE 16)
    # =========================================================================================
    def _extreme_state_path(self) -> Optional[str]:
        """``extreme_mode.json`` next to the GUI settings file (None when the settings are not saved)."""
        p = getattr(self.settings, 'path', None)
        if p:
            return os.path.join(os.path.dirname(os.path.abspath(p)), 'extreme_mode.json')
        if self.settings.problem:
            return None
        try:
            return limits.state_path()
        except OSError:
            return None

    def _load_extreme(self) -> None:
        """Turn extreme mode on when it was on at the last exit (a switch already on, e.g. from the
        command line, stays on)."""
        saved = getattr(self.settings, 'extreme', None)
        if not isinstance(saved, bool):
            saved = False
            path = self._extreme_state_path()
            if path and os.path.isfile(path):
                try:
                    import json
                    with open(path, encoding='utf-8') as f:
                        d = json.load(f)
                    saved = bool(d.get('extreme')) if isinstance(d, dict) else False
                except (OSError, ValueError):
                    saved = False
        limits.set_extreme(limits.extreme() or saved)

    def _save_extreme(self) -> None:
        if hasattr(self.settings, 'extreme'):
            setattr(self.settings, 'extreme', limits.extreme())
        path = self._extreme_state_path()
        if path:
            limits.save_state(path)

    def set_extreme(self, on: bool, persist: bool = True) -> None:
        """Switch extreme values mode: widen or narrow every slider that knows an extreme range, show or hide
        the status-bar badge, tell the pages (``page.on_extreme(on)`` when a page has it) and save the setting."""
        on = bool(on)
        limits.set_extreme(on)
        if getattr(self, 'extreme_var', None) is not None and self.extreme_var.get() != on:
            self.extreme_var.set(on)
        badge = getattr(self, 'extreme_badge', None)
        if badge is not None:
            if on:
                badge.show()
            else:
                badge.hide()
        try:
            ParamSlider.apply_extreme_all(on)
        except Exception as e:                            # noqa: BLE001 - the switch must still reach every page
            log.exception('widening/narrowing the sliders failed')
            self.show_exception(e, 'switching extreme values mode')
        for page in list(self.pages.values()):
            hook = getattr(page, 'on_extreme', None)
            if callable(hook):
                try:
                    hook(on)
                except Exception as e:                    # noqa: BLE001 - one page must not break the switch
                    log.exception('page %s on_extreme failed', getattr(page, 'key', page))
                    self.show_exception(e, 'switching extreme values mode')
        if persist:
            self._save_extreme()
        self.set_status('Extreme values mode on: sliders reach past the normal limits (red badges mark such values; '
                        'values that crash an engine are for previews and WAV export only).' if on else
                        'Extreme values mode off: the normal limits apply again.')

    def toggle_extreme(self) -> None:
        self.set_extreme(not limits.extreme())

    def confirm_crash(self, what: str, problems: Sequence[str] = ()) -> bool:
        """Two explicit confirmations before an install plan may include values known to crash an engine
        (:func:`voiceforge.gui.widgets.confirm_crash_twice`)."""
        return confirm_crash_twice(self, what, problems)

    # =========================================================================================
    # status, title, jobs
    # =========================================================================================
    def set_status(self, message: str) -> None:
        self.status_var.set(message)

    def update_title(self) -> None:
        cur = self.session.current
        dirty = bool(self.session.unsaved()) or bool(self.pages_unsaved())
        # one unsaved marker only: the '*' in front of the title (display() would add ' *' too)
        name = (cur.voice.name + (' (stock)' if cur.is_stock else '')) if cur else ''
        self.root.title('%sVoiceForge%s' % ('*' if dirty else '', ' – ' + name if name else ''))

    def pages_unsaved(self) -> List[str]:
        """Unsaved work that pages keep outside the voice session (a page lists it with an optional
        ``unsaved_names()`` method, for example the Character Voices page)."""
        out: List[str] = []
        for p in getattr(self, 'pages', {}).values():
            fn = getattr(p, 'unsaved_names', None)
            if callable(fn):
                try:
                    out.extend(fn())
                except Exception:                          # a page bug must not block quitting
                    log.exception('page %s unsaved_names failed', p.key)
        return out

    def run_job(self, label: str, fn: Callable[[Job], Any], on_done: Optional[Callable[[Any], None]] = None,
                on_error: Optional[Callable[[Job], None]] = None, busy: Iterable[tk.Misc] = (),
                cancellable: bool = True) -> Job:
        """Run ``fn(job)`` in a worker; ``on_done(result)`` on the Tk thread. Errors show the error
        dialog unless ``on_error`` handles them. ``busy`` widgets are disabled meanwhile."""
        widgets = [w for w in busy if w is not None]

        def release() -> None:
            for w in widgets:
                try:
                    w.state(['!disabled'])
                except (tk.TclError, AttributeError):
                    pass

        def done(result: Any) -> None:
            release()
            if self.status_var.get() == label + '…':
                self.set_status('Ready.')
            if on_done:
                on_done(result)

        def failed(job: Job) -> None:
            release()
            # a library that stops with its own "cancelled" exception ends here too: say what happened
            self.set_status(('%s cancelled' if job.cancelled else '%s failed') % label)
            if on_error:
                on_error(job)
            elif not job.cancelled:
                self.show_job_error(job)

        def cancelled(job: Job) -> None:
            release()
            self.set_status('%s cancelled' % label)

        for w in widgets:
            try:
                w.state(['disabled'])
            except (tk.TclError, AttributeError):
                pass
        self.set_status(label + '…')
        return self.jobs.submit(label, fn, done, failed, cancellable, cancelled)

    def cancel_jobs(self) -> None:
        self.jobs.cancel()

    def _jobs_changed(self, active: List[Job]) -> None:
        if not active:
            self.progress.stop()
            self.progress.grid_remove()
            self.cancel_btn.grid_remove()
            self.job_label.configure(text='')
            self.root.configure(cursor='')
            return
        j = active[-1]
        more = ' (+%d)' % (len(active) - 1) if len(active) > 1 else ''
        self.job_label.configure(text='%s: %s%s' % (j.label, j.message, more))
        self.progress.grid()
        if j.fraction is None:
            if str(self.progress.cget('mode')) != 'indeterminate':
                self.progress.configure(mode='indeterminate')
            self.progress.start(12)
        else:
            self.progress.stop()
            self.progress.configure(mode='determinate', maximum=1.0, value=j.fraction)
        if any(x.cancellable for x in active):
            self.cancel_btn.grid()
        else:
            self.cancel_btn.grid_remove()

    # =========================================================================================
    # engines
    # =========================================================================================
    def probe_engines(self, on_done: Optional[Callable[[dict], None]] = None) -> Job:
        def done(info: dict) -> None:
            self.engines = info
            self._show_engines()
            for p in self.pages.values():
                hook = getattr(p, 'on_engines', None)
                if callable(hook):
                    hook(info)
            if on_done:
                on_done(info)
        return self.run_job('checking engines', lambda job: probe_engines(), done, cancellable=False)

    def _show_engines(self) -> None:
        e = self.engines

        def mark(ok: Any) -> str:
            return '✓' if ok else '✗'
        st = engine_state(e)
        self.engines_label.configure(text='MS engine %s   L&H %s   TruVoice %s   offline %s'
                                     % (mark(st['ms_engine']), mark(st['lh']), mark(st['truvoice']),
                                        mark(st['python'])))

    def _engines_tip(self) -> str:
        e = self.engines
        if not e:
            return 'Checking which original engines are available…'
        st = engine_state(e)
        chars = e.get('characters') or {}

        def why(name: str) -> str:
            w = (chars.get(name) or {}).get('why')
            return ' (%s)' % w if w and not st['lh' if name == 'tts3000' else name] else ''
        lines = ['Which speech engines VoiceForge can use on this computer:',
                 'Microsoft engine (exact speech): %s' % ('yes, through tools\\sapi4render' if e.get('ms_engine') else
                                                         'no; previews use the offline python path'),
                 'L&H TTS3000: %s%s' % ('yes' if st['lh'] else 'no', why('tts3000')),
                 'TruVoice: %s%s%s' % ('yes' if st['truvoice'] else 'no', ', ' + e['truvoice'] if e.get('truvoice') else '',
                                       why('truvoice')),
                 'SAPI 4 runtime installed: %s' % ('yes' if e.get('sapi4_runtime') else 'no'),
                 'Offline python path: %s' % ('ready' if st['python'] else
                                              'needs the one-time setup on the Home page (offline pronunciation '
                                              'data, built from your Microsoft engine)'),
                 'Microphones: %d' % len(e.get('recording_devices') or [])]
        return '\n'.join(lines)

    # =========================================================================================
    # voices: open / save / close
    # =========================================================================================
    def open_path(self, path: str, make_current: bool = True, on_done: Optional[Callable[[VoiceEntry], None]] = None) -> Job:
        """Open a .vce, a project folder or a stock name in a worker."""
        src = os.path.abspath(path) if os.path.exists(path) else path

        def done(res) -> None:
            voice, origin = res
            e = self.session.add_loaded(voice, origin, src if os.path.exists(src) else None, make_current)
            if os.path.exists(src):
                self.settings.add_recent(src, voice.name, 'project' if origin == 'project' else 'vce')
            self.set_status('opened %s' % voice.name)
            if on_done:
                on_done(e)
        session = self.session                            # a job never captures Tk objects (worker.py)
        return self.run_job('opening %s' % os.path.basename(str(path)), lambda job: session.load(src), done)

    def open_file_dialog(self) -> None:
        path = self.ask_open_file(title='Open a Microsoft voice', filetypes=[('Microsoft SAPI 4 voice', '*.vce'),
                                                                             ('All files', '*.*')])
        if path:
            self.open_path(path)

    def open_project_dialog(self) -> None:
        d = self.ask_directory(title='Open a VoiceForge project folder (*.vfvoice)')
        if d:
            self.open_path(d)

    def _fill_recent(self) -> None:
        m = self.recent_menu
        m.delete(0, 'end')
        items = self.settings.existing_recent()
        if not items:
            m.add_command(label='(nothing yet)', state='disabled')
        for r in items:
            m.add_command(label='%s  –  %s' % (r.get('name') or '?', r['path']),
                          command=lambda p=r['path']: self.open_path(p))

    def save_current(self, ask: bool = False, project: bool = False) -> Optional[Job]:
        e = self.session.current
        if e is None:
            self.info('Nothing to save', 'Open or design a voice first.')
            return None
        return self.save_entry(e, ask=ask, project=project)

    def save_entry(self, e: VoiceEntry, ask: bool = False, project: bool = False,
                   on_done: Optional[Callable[[List[str]], None]] = None) -> Optional[Job]:
        """Save a voice: to its .vce (or project) when it has one, else ask where. Validates first."""
        stem = cli.slug(e.voice.name)
        target: Optional[str] = None
        as_project = project or (not ask and not e.vce_path and bool(e.project_path))
        if not ask and not project:
            target = e.vce_path or e.project_path
        if target is None:
            if as_project:
                d = self.ask_directory(title='Folder to save the project %s.vfvoice in' % stem)
                if not d:
                    return None
                target = cli.project_dir_for(e.voice, d)
            else:
                target = self.ask_save_file(title='Save the voice as', defaultextension='.vce', initialfile=stem + '.vce',
                                            filetypes=[('Microsoft SAPI 4 voice', '*.vce')])
                if not target:
                    return None
        errs = [m for m in e.voice.validate(strict=False)]
        if errs:
            self.show_error('%s has validation errors and was not saved: %s' % (e.voice.name, errs[0]), problems=errs)
            return None
        is_project = os.path.isdir(target) or target.lower().rstrip('\\/').endswith('.vfvoice')

        def work(job: Job) -> List[str]:
            with e.lock:
                if is_project:
                    from ..ms.project import save_project
                    return [save_project(e.voice, target)]
                return e.voice.save(target)

        def done(files: List[str]) -> None:
            if is_project:
                self.session.mark_saved(e, project_path=files[0])
            else:
                self.session.mark_saved(e, vce_path=files[0])
            self.settings.add_recent(files[0], e.voice.name, 'project' if is_project else 'vce')
            note = ''
            if cli.stock_guid_reused(e.voice):
                note = ' (it still has the stock voice GUID: give it a new GUID on the Identity page before installing)'
            self.set_status('saved %s%s' % (', '.join(files), note))
            self.update_title()
            if on_done:
                on_done(files)
        return self.run_job('saving %s' % e.voice.name, work, done)

    def close_current(self) -> None:
        e = self.session.current
        if e is None:
            return
        if e.modified and not self.ask_yes_no('Close voice', '%s has unsaved changes. Close it anyway?' % e.voice.name):
            return
        self.session.close(e.id)

    # =========================================================================================
    # audio
    # =========================================================================================
    def play(self, pcm, rate: int) -> None:
        try:
            secs = self.player.play(pcm, rate)
            self.set_status('playing %.1f s' % secs)
        except audio.AudioError as e:
            self.show_error(str(e))

    def stop_audio(self) -> None:
        self.player.stop()

    # =========================================================================================
    # dialogs (overridable; testing mode records them)
    # =========================================================================================
    def show_error(self, message: str, details: str = '', problems: Sequence[str] = (), title: str = 'VoiceForge') -> None:
        log.info('error shown: %s', message)
        if self.testing:
            self.errors.append({'message': message, 'details': details, 'problems': list(problems)})
            return
        ErrorDialog(self, message, details, title, problems)

    def show_exception(self, exc: BaseException, context: str = '', tb: Optional[str] = None) -> None:
        """Show ``exc`` as a plain message. User errors (bad input, a file that is not a voice, a missing
        file) get no traceback under "Show details"; engine failures and internal errors keep it."""
        friendly = friendly_error(exc)
        msg = friendly or cli._error_text(exc)
        if not isinstance(exc, (VoiceForgeError, OSError, ValueError, KeyError)):
            msg = 'internal error (%s): %s' % (exc.__class__.__name__, msg)
        if context and not friendly:
            msg = '%s failed: %s' % (context[0].upper() + context[1:], msg)
        elif context:
            msg = '%s: %s' % (context[0].upper() + context[1:], msg)
        details = ''
        if not is_user_error(exc):
            details = tb or ''.join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        self.show_error(msg, details, getattr(exc, 'problems', None) or ())

    def show_job_error(self, job: Job) -> None:
        e = job.error
        if e is None:
            return
        self.show_exception(e, job.label, job.traceback)

    def _callback_error(self, job: Job) -> None:
        if job.error is not None:
            self.show_exception(job.error, 'finishing "%s"' % job.label, job.traceback)

    def _tk_exception(self, exc, val, tb) -> None:
        log.error('Tk callback failed:\n%s', ''.join(traceback.format_exception(exc, val, tb)))
        self.show_exception(val, '', ''.join(traceback.format_exception(exc, val, tb)))

    def info(self, title: str, message: str) -> None:
        if self.testing:
            self.messages.append((title, message))
            return
        messagebox.showinfo(title, message, parent=self.root)

    def ask_yes_no(self, title: str, message: str) -> bool:
        if self.testing:
            self.messages.append((title, message))
            return bool(self.auto_answers.get('yes_no', True))
        return bool(messagebox.askyesno(title, message, parent=self.root))

    def _answer(self, kind: str) -> Any:
        v = self.auto_answers.get(kind)
        if isinstance(v, list):
            return v.pop(0) if v else None
        return v

    def ask_open_file(self, **kw) -> Optional[str]:
        if self.testing:
            return self._answer('open_file')
        return filedialog.askopenfilename(parent=self.root, **kw) or None

    def ask_open_files(self, **kw) -> List[str]:
        if self.testing:
            return list(self._answer('open_files') or [])
        return list(filedialog.askopenfilenames(parent=self.root, **kw) or [])

    def ask_save_file(self, **kw) -> Optional[str]:
        if self.testing:
            return self._answer('save_file')
        return filedialog.asksaveasfilename(parent=self.root, **kw) or None

    def ask_directory(self, **kw) -> Optional[str]:
        if self.testing:
            return self._answer('directory')
        return filedialog.askdirectory(parent=self.root, **kw) or None

    def about(self) -> None:
        try:
            work = paths.work_dir()
        except OSError as e:
            from .settings import work_dir_problem
            work = work_dir_problem(e)
        self.info('About VoiceForge',
                  'VoiceForge %s\n\nDecompile the 1999 text-to-speech voices of the MS Agent Beginner Pack and make '
                  'your own voices that the original engines load.\n\nPython %s, Tk %s\nWork folder: %s'
                  % (__version__, sys.version.split()[0], self.root.tk.call('info', 'patchlevel'), work))

    # =========================================================================================
    # session events and shutdown
    # =========================================================================================
    def _session_event(self, event: str) -> None:
        self.update_title()
        for p in self.pages.values():
            try:
                p.on_session(event)
            except Exception as e:
                log.exception('page %s on_session failed', p.key)
                self.show_exception(e, 'updating the %s page' % p.title)

    def quit(self, force: bool = False) -> None:
        unsaved = [e.voice.name for e in self.session.unsaved()] + self.pages_unsaved()
        if unsaved and not force:
            names = ', '.join(unsaved[:5]) + (' …' if len(unsaved) > 5 else '')
            if not self.ask_yes_no('Unsaved voices', 'These voices have unsaved changes: %s.\n\nQuit anyway and '
                                                     'lose them?' % names):
                return
        try:
            if self.root.state() == 'normal' and not self.testing:
                self.settings.geometry = self.root.geometry()
                self.root.withdraw()                      # the window goes at once while jobs wind down
        except tk.TclError:
            pass
        # cancelled jobs end at their next check; their threads are joined here so nothing they hold is
        # let go of in a worker after the window is gone (a call that cannot be interrupted is parked)
        self.jobs.close(join_timeout=30.0 if self.testing else 3.0)
        self.player.close()
        if not self.testing:
            self.settings.save()
            winshell.clear_relaunch(self.root)            # Windows asks for this before the window closes
        try:
            run_idle_bounded(self.root)                   # run pending idle work (Tk 8.6.9: theme events) first
            self.root.destroy()
        except tk.TclError:
            pass


# =============================================================================================
# entry point
# =============================================================================================
def _windows_setup() -> None:
    """Crisp text on high-DPI screens and our own taskbar icon (best effort, Windows only)."""
    if sys.platform != 'win32':
        return
    import ctypes
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except (OSError, AttributeError):
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (OSError, AttributeError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (OSError, AttributeError):
            pass


def run(open_paths: Sequence[str] = (), page: Optional[str] = None, theme: Optional[str] = None,
        manual: Optional[str] = None) -> int:
    """Open the main window and run until it is closed. ``manual``: a manual topic to show ("topic#section")."""
    _windows_setup()
    root = tk.Tk(className='VoiceForge')
    app = VoiceForgeApp(root, theme=theme)
    start = resolve_key(page or ('manual' if manual else 'home' if not open_paths else 'library'))
    if start not in app._classes:
        start = 'home'
    app.show_page(start)
    for p in open_paths:
        app.open_path(p)
    if manual:
        topic, _, anchor = manual.partition('#')
        app.open_manual(topic.strip(), anchor.strip() or None)
    # "Pin to taskbar" pins VoiceForge.exe (not pythonw.exe): set once the window exists
    root.after(150, lambda: winshell.set_relaunch(root))
    root.mainloop()
    return 0
