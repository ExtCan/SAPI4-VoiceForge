"""Light and dark looks for the desktop program (ttk 'clam' based).

:class:`ThemeManager` configures every ttk style the program uses, recolours the classic Tk widgets
(Text, Listbox, Canvas, Menu, Toplevel) that ttk styles do not reach, and tells the pages to redraw
their plots. ``mode='auto'`` follows Windows: dark when
``HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize\\AppsUseLightTheme`` is 0
(read only; nothing is ever written).

Style names used by the pages:

=====================  ==========================================================
``Accent.TButton``     the main action of a panel (blue)
``Nav.Toolbutton``     the navigation list on the left (Radiobutton)
``Sidebar.TFrame``     the navigation column; ``Sidebar.TLabel`` its labels
``Card.TFrame``        a raised panel; ``Card.TLabel`` text on it
``Heading.TLabel``     page title; ``Sub.TLabel`` muted text; ``Section.TLabel``
``Ok.TLabel`` ...      ``Ok`` / ``Warn`` / ``Err`` coloured status text
``Status.TFrame``      the status bar; ``Status.TLabel``
``Link.TLabel``        clickable text
=====================  ==========================================================
"""
from __future__ import annotations

import base64
import logging
import struct
import sys
import tkinter as tk
import zlib
from tkinter import font as tkfont
from tkinter import ttk
from typing import Callable, Dict, List, Optional

import numpy as np

from . import tooltip

log = logging.getLogger('voiceforge.gui.theme')

__all__ = ['PALETTES', 'ThemeManager', 'windows_prefers_dark', 'FONT_FAMILY', 'MONO_FAMILY']

FONT_FAMILY = 'Segoe UI' if sys.platform == 'win32' else 'TkDefaultFont'
MONO_FAMILY = 'Consolas' if sys.platform == 'win32' else 'TkFixedFont'

PALETTES: Dict[str, Dict[str, str]] = {
    'light': {
        'bg': '#f3f4f6', 'surface': '#ffffff', 'surface2': '#e9ecf1', 'sidebar': '#e6e9ef', 'fg': '#1f2329',
        'muted': '#5b6270', 'heading': '#111827', 'accent': '#2563eb', 'accent_fg': '#ffffff',
        'accent_hover': '#1d4ed8', 'border': '#c7ccd5', 'select_bg': '#cfe0ff', 'select_fg': '#0b1220',
        'entry_bg': '#ffffff', 'disabled_fg': '#9aa1ad', 'tooltip_bg': '#fffbe6', 'tooltip_fg': '#1f2329',
        'tooltip_border': '#c9c08f', 'code_bg': '#eef0f4', 'link': '#1d5fd6', 'ok': '#15803d', 'warn': '#b45309',
        'err': '#b91c1c', 'plot_bg': '#ffffff', 'plot_fg': '#2563eb', 'plot_fg2': '#db2777', 'plot_grid': '#e3e6eb',
        'plot_text': '#5b6270', 'quote_bg': '#eaf2ff', 'button': '#e4e7ec', 'button_hover': '#d6dbe3',
        'trough': '#d5d9e0', 'meter_ok': '#22c55e', 'meter_hot': '#ef4444',
    },
    'dark': {
        'bg': '#1d2026', 'surface': '#262a31', 'surface2': '#2d323a', 'sidebar': '#16191e', 'fg': '#e5e7eb',
        'muted': '#9ca3af', 'heading': '#f9fafb', 'accent': '#3b82f6', 'accent_fg': '#ffffff',
        'accent_hover': '#2563eb', 'border': '#3b414b', 'select_bg': '#2f4a7a', 'select_fg': '#ffffff',
        'entry_bg': '#2b2f37', 'disabled_fg': '#6b7280', 'tooltip_bg': '#353a44', 'tooltip_fg': '#f3f4f6',
        'tooltip_border': '#59606c', 'code_bg': '#2b2f37', 'link': '#7fb0ff', 'ok': '#4ade80', 'warn': '#fbbf24',
        'err': '#f87171', 'plot_bg': '#15171c', 'plot_fg': '#60a5fa', 'plot_fg2': '#f472b6', 'plot_grid': '#2c3038',
        'plot_text': '#9ca3af', 'quote_bg': '#22324d', 'button': '#343943', 'button_hover': '#404652',
        'trough': '#3a3f49', 'meter_ok': '#22c55e', 'meter_hot': '#ef4444',
    },
}


# =============================================================================================
# image elements (slider thumb and trough, check boxes, radio buttons), drawn with numpy
# =============================================================================================
def png_bytes(rgba: np.ndarray) -> bytes:
    """Encode an (H, W, 4) uint8 array as PNG (zlib, no extra dependency)."""
    a = np.ascontiguousarray(np.asarray(rgba, np.uint8))
    h, w = a.shape[:2]
    raw = b''.join(b'\x00' + a[y].tobytes() for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b''))


def _rgb(hexcolor: str) -> np.ndarray:
    h = hexcolor.lstrip('#')
    return np.array([int(h[i:i + 2], 16) for i in (0, 2, 4)], np.float64)


def _coverage(fn: Callable[[np.ndarray, np.ndarray], np.ndarray], w: int, h: int, ss: int = 4) -> np.ndarray:
    ys, xs = np.mgrid[0:h * ss, 0:w * ss]
    m = fn((xs + 0.5) / ss, (ys + 0.5) / ss).astype(np.float64)
    return m.reshape(h, ss, w, ss).mean(axis=(1, 3))


def _compose(w: int, h: int, layers: List[tuple]) -> np.ndarray:
    """Paint (coverage, '#rrggbb') layers over a transparent canvas -> RGBA uint8."""
    rgb = np.zeros((h, w, 3))
    a = np.zeros((h, w))
    for cov, color in layers:
        c = _rgb(color)
        a_new = cov + a * (1 - cov)
        with np.errstate(invalid='ignore', divide='ignore'):
            rgb = np.where(a_new[..., None] > 0,
                           (c * cov[..., None] + rgb * (a * (1 - cov))[..., None]) / np.maximum(a_new, 1e-9)[..., None],
                           0.0)
        a = a_new
    out = np.zeros((h, w, 4), np.uint8)
    out[..., :3] = np.clip(np.round(rgb), 0, 255)
    out[..., 3] = np.clip(np.round(a * 255), 0, 255)
    return out


def _circle(cx: float, cy: float, r: float):
    return lambda x, y: (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def _rrect(x0: float, y0: float, x1: float, y1: float, rad: float):
    def f(x, y):
        qx = np.maximum(np.maximum(x0 + rad - x, x - (x1 - rad)), 0)
        qy = np.maximum(np.maximum(y0 + rad - y, y - (y1 - rad)), 0)
        inside = (x >= x0) & (x <= x1) & (y >= y0) & (y <= y1)
        return inside & (qx * qx + qy * qy <= rad * rad)
    return f


def _polyline(points: List[tuple], width: float):
    def f(x, y):
        d = np.full(x.shape, np.inf)
        for (ax, ay), (bx, by) in zip(points[:-1], points[1:]):
            vx, vy = bx - ax, by - ay
            t = np.clip(((x - ax) * vx + (y - ay) * vy) / (vx * vx + vy * vy), 0, 1)
            d = np.minimum(d, np.hypot(x - (ax + t * vx), y - (ay + t * vy)))
        return d <= width / 2.0
    return f


def element_images(c: Dict[str, str], scale: float = 1.0) -> Dict[str, bytes]:
    """PNG bytes of every image element for palette ``c`` at UI ``scale`` (1.0 = 96 dpi)."""
    out: Dict[str, bytes] = {}
    t = max(14, int(round(18 * scale)))                       # thumb
    r = t / 2.0
    for name, fill in (('thumb', c['accent']), ('thumb_active', c['accent_hover'])):
        out[name] = png_bytes(_compose(t, t, [(_coverage(_circle(r, r, r - 0.5), t, t), c['surface']),
                                              (_coverage(_circle(r, r, r - 2.5 * scale), t, t), fill)]))
    # greyed out (the setting does nothing now): a grey knob, so the slider does not look as if it could move
    out['thumb_dis'] = png_bytes(_compose(t, t, [(_coverage(_circle(r, r, r - 0.5), t, t), c['surface']),
                                                 (_coverage(_circle(r, r, r - 2.5 * scale), t, t),
                                                  c['disabled_fg'])]))
    # keyboard focus: a ring in the text colour around a smaller thumb (Tab to a slider and you see it)
    out['thumb_focus'] = png_bytes(_compose(t, t, [(_coverage(_circle(r, r, r - 0.5), t, t), c['fg']),
                                                   (_coverage(_circle(r, r, r - 2.0 * scale), t, t), c['surface']),
                                                   (_coverage(_circle(r, r, r - 3.5 * scale), t, t), c['accent'])]))
    tw = t + 4
    bar = max(4, int(round(5 * scale)))
    y0 = (t - bar) / 2.0
    out['trough'] = png_bytes(_compose(tw, t, [(_coverage(_rrect(0.5, y0, tw - 0.5, y0 + bar, bar / 2.0), tw, t),
                                                c['trough'])]))
    s = max(13, int(round(16 * scale)))                       # check box / radio
    box = _coverage(_rrect(0.5, 0.5, s - 0.5, s - 0.5, 3 * scale), s, s)
    inner = _coverage(_rrect(1.5 * scale + 0.5, 1.5 * scale + 0.5, s - 1.5 * scale - 0.5, s - 1.5 * scale - 0.5,
                             2 * scale), s, s)
    out['check_off'] = png_bytes(_compose(s, s, [(box, c['border']), (inner, c['entry_bg'])]))
    tick = _coverage(_polyline([(s * 0.24, s * 0.52), (s * 0.43, s * 0.70), (s * 0.77, s * 0.32)], 2.0 * scale), s, s)
    out['check_on'] = png_bytes(_compose(s, s, [(box, c['accent']), (tick, c['accent_fg'])]))
    out['check_dis'] = png_bytes(_compose(s, s, [(box, c['border']), (inner, c['bg'])]))
    rr = s / 2.0
    ring = _coverage(_circle(rr, rr, rr - 0.5), s, s)
    hole = _coverage(_circle(rr, rr, rr - 1.5 * scale - 0.5), s, s)
    dot = _coverage(_circle(rr, rr, s * 0.2), s, s)
    out['radio_off'] = png_bytes(_compose(s, s, [(ring, c['border']), (hole, c['entry_bg'])]))
    out['radio_on'] = png_bytes(_compose(s, s, [(ring, c['accent']), (dot, c['accent_fg'])]))
    out['gap'] = png_bytes(np.zeros((1, max(5, int(round(6 * scale))), 4), np.uint8))
    return out


def windows_prefers_dark() -> Optional[bool]:
    """True/False from the Windows 'apps use light theme' setting, None when unknown (not Windows)."""
    if sys.platform != 'win32':
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as k:
            value, _ = winreg.QueryValueEx(k, 'AppsUseLightTheme')
        return int(value) == 0
    except (OSError, ValueError):
        return None


def _set_dark_titlebar(root: tk.Misc, dark: bool) -> None:
    """Ask Windows 10/11 to draw this window's title bar dark (cosmetic, best effort)."""
    if sys.platform != 'win32':
        return
    try:
        import ctypes
        root.update_idletasks()
        hwnd = int(root.wm_frame(), 16) if isinstance(root, (tk.Tk, tk.Toplevel)) else 0
        if not hwnd:
            return
        value = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):          # DWMWA_USE_IMMERSIVE_DARK_MODE (20; 19 on early Windows 10 builds)
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                break
    except (OSError, AttributeError, ValueError, tk.TclError):
        pass


class ThemeManager:
    """Owns the ttk styles, the named fonts and the light/dark switch of one Tk root."""

    def __init__(self, root: tk.Tk, mode: str = 'auto'):
        self.root = root
        self.style = ttk.Style(root)
        self._listeners: List[Callable[[], None]] = []
        self.mode = mode if mode in ('auto', 'light', 'dark') else 'auto'
        self._setup_fonts()
        self.name = self.resolve(self.mode)
        self.apply(self.name)

    # ------------------------------------------------------------------ public
    @staticmethod
    def resolve(mode: str) -> str:
        """'light' or 'dark' for a mode ('auto' asks Windows; light when unknown)."""
        if mode in ('light', 'dark'):
            return mode
        return 'dark' if windows_prefers_dark() else 'light'

    @property
    def colors(self) -> Dict[str, str]:
        return PALETTES[self.name]

    @property
    def dark(self) -> bool:
        return self.name == 'dark'

    def subscribe(self, fn: Callable[[], None]) -> None:
        """Call ``fn()`` after every theme change (pages redraw their canvases)."""
        self._listeners.append(fn)

    def toggle(self) -> str:
        """Switch light <-> dark; returns the new name."""
        self.apply('light' if self.dark else 'dark')
        return self.name

    def apply(self, name: str) -> None:
        """Configure every style for palette ``name`` and recolour the existing Tk widgets."""
        if name not in PALETTES:
            raise ValueError('theme must be light or dark')
        self.name = name
        c = self.colors
        self._configure_styles(c)
        tooltip.set_colors(c['tooltip_bg'], c['tooltip_fg'], c['tooltip_border'], (FONT_FAMILY, 9))
        for opt, key in (('*TCombobox*Listbox.background', 'entry_bg'), ('*TCombobox*Listbox.foreground', 'fg'),
                         ('*TCombobox*Listbox.selectBackground', 'select_bg'),
                         ('*TCombobox*Listbox.selectForeground', 'select_fg'), ('*Menu.background', 'surface'),
                         ('*Menu.foreground', 'fg'), ('*Menu.activeBackground', 'select_bg'),
                         ('*Menu.activeForeground', 'select_fg')):
            self.root.option_add(opt, c[key])
        self.recolor(self.root)
        _set_dark_titlebar(self.root, self.dark)
        for fn in list(self._listeners):
            try:
                fn()
            except tk.TclError:
                log.debug('theme listener failed', exc_info=True)

    def recolor(self, widget: tk.Misc) -> None:
        """Recolour ``widget`` and its children (classic Tk widgets only; ttk follows the styles)."""
        c = self.colors
        stack = [widget]
        while stack:
            w = stack.pop()
            try:
                self._recolor_one(w, c)
                stack.extend(w.winfo_children())
            except tk.TclError:
                continue

    def style_text(self, w: tk.Text, kind: str = 'text') -> None:
        """Colour one Text/Listbox now (pages call it for widgets they create after a theme change)."""
        self._recolor_one(w, self.colors)

    # ------------------------------------------------------------------ internals
    def _setup_fonts(self) -> None:
        size = 10
        for nm in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont', 'TkCaptionFont',
                   'TkSmallCaptionFont', 'TkIconFont', 'TkTooltipFont'):
            try:                                   # Font(name=, exists=True): nametofont(root=) needs Python 3.10
                f = tkfont.Font(root=self.root, name=nm, exists=True)
                f.configure(family=FONT_FAMILY, size=9 if 'Small' in nm or 'Tooltip' in nm else size)
            except tk.TclError:
                pass
        try:
            tkfont.Font(root=self.root, name='TkFixedFont', exists=True).configure(family=MONO_FAMILY, size=10)
        except tk.TclError:
            pass
        def font(name: str, **kw) -> tkfont.Font:
            try:                                   # a second manager on the same root reuses the fonts
                f = tkfont.Font(root=self.root, name=name, exists=True)
                f.configure(**kw)
                return f
            except tk.TclError:
                return tkfont.Font(root=self.root, name=name, exists=False, **kw)
        self.fonts = {
            'body': font('VFBody', family=FONT_FAMILY, size=size),
            'bold': font('VFBold', family=FONT_FAMILY, size=size, weight='bold'),
            'small': font('VFSmall', family=FONT_FAMILY, size=9),
            'heading': font('VFHeading', family=FONT_FAMILY, size=17, weight='bold'),
            'h2': font('VFH2', family=FONT_FAMILY, size=13, weight='bold'),
            'h3': font('VFH3', family=FONT_FAMILY, size=11, weight='bold'),
            'sub': font('VFSub', family=FONT_FAMILY, size=10),
            'mono': font('VFMono', family=MONO_FAMILY, size=10),
            'monobold': font('VFMonoBold', family=MONO_FAMILY, size=10, weight='bold'),
            'italic': font('VFItalic', family=FONT_FAMILY, size=size, slant='italic'),
            'nav': font('VFNav', family=FONT_FAMILY, size=11),
            'logo': font('VFLogo', family=FONT_FAMILY, size=15, weight='bold'),
        }

    def _image_elements(self, c: Dict[str, str]) -> None:
        """(Re)draw the slider, check box and radio images for palette ``c`` and install the elements."""
        try:
            scale = max(1.0, float(self.root.winfo_fpixels('1i')) / 96.0)
        except tk.TclError:
            scale = 1.0
        store = getattr(self.root, '_vf_theme_images', None)
        if store is None:
            store = {}
            self.root._vf_theme_images = store              # type: ignore[attr-defined]
        for name, data in element_images(c, scale).items():
            b64 = base64.b64encode(data).decode('ascii')
            img = store.get(name)
            if img is None:
                store[name] = tk.PhotoImage(master=self.root, name='vf_el_' + name, data=b64, format='png')
            else:
                img.blank()
                img.configure(data=b64, format='png')
        if getattr(self.root, '_vf_elements', False):
            return
        s = self.style
        s.element_create('VF.Hscale.trough', 'image', 'vf_el_trough', border=(9, 0), padding=0, sticky='ew')
        s.element_create('VF.Hscale.slider', 'image', 'vf_el_thumb', ('disabled', 'vf_el_thumb_dis'),
                         ('pressed', 'vf_el_thumb_active'),
                         ('focus', 'vf_el_thumb_focus'), ('active', 'vf_el_thumb_active'))
        s.element_create('VF.Check.indicator', 'image', 'vf_el_check_off', ('selected', 'vf_el_check_on'),
                         ('disabled', 'vf_el_check_dis'), sticky='')
        s.element_create('VF.Radio.indicator', 'image', 'vf_el_radio_off', ('selected', 'vf_el_radio_on'), sticky='')
        s.element_create('VF.gap', 'image', 'vf_el_gap', sticky='')
        s.layout('Horizontal.TScale', [('VF.Hscale.trough', {'sticky': 'ew', 'children': [
            ('VF.Hscale.slider', {'side': 'left', 'sticky': ''})]})])
        for cls, ind in (('TCheckbutton', 'VF.Check.indicator'), ('TRadiobutton', 'VF.Radio.indicator')):
            base = cls[1:]
            s.layout(cls, [('%s.padding' % base, {'sticky': 'nswe', 'children': [
                (ind, {'side': 'left', 'sticky': ''}),
                ('VF.gap', {'side': 'left', 'sticky': ''}),
                ('%s.focus' % base, {'side': 'left', 'sticky': 'w', 'children': [
                    ('%s.label' % base, {'sticky': 'nswe'})]})]})])
        self.root._vf_elements = True                      # type: ignore[attr-defined]

    def _configure_styles(self, c: Dict[str, str]) -> None:
        s = self.style
        try:
            s.theme_use('clam')
        except tk.TclError:                       # pragma: no cover - clam ships with every Tk 8.5+
            pass
        try:
            self._image_elements(c)
        except tk.TclError as e:                 # fall back to the plain clam elements
            log.info('image elements unavailable: %s', e)
        body = 'VFBody'
        s.configure('.', background=c['bg'], foreground=c['fg'], fieldbackground=c['entry_bg'],
                    bordercolor=c['border'], lightcolor=c['bg'], darkcolor=c['bg'], troughcolor=c['trough'],
                    focuscolor=c['accent'], selectbackground=c['select_bg'], selectforeground=c['select_fg'],
                    insertcolor=c['fg'], arrowcolor=c['fg'], font=body)
        s.map('.', foreground=[('disabled', c['disabled_fg'])])
        s.configure('TFrame', background=c['bg'])
        s.configure('TLabel', background=c['bg'], foreground=c['fg'])
        s.configure('Sidebar.TFrame', background=c['sidebar'])
        s.configure('Sidebar.TLabel', background=c['sidebar'], foreground=c['muted'])
        s.configure('Logo.TLabel', background=c['sidebar'], foreground=c['heading'], font='VFLogo')
        s.configure('Card.TFrame', background=c['surface'], relief='solid', borderwidth=1, bordercolor=c['border'])
        s.configure('Card.TLabel', background=c['surface'], foreground=c['fg'])
        s.configure('CardSub.TLabel', background=c['surface'], foreground=c['muted'])
        s.configure('CardHead.TLabel', background=c['surface'], foreground=c['heading'], font='VFH3')
        s.configure('Heading.TLabel', foreground=c['heading'], font='VFHeading')
        s.configure('Section.TLabel', foreground=c['heading'], font='VFH3')
        s.configure('Part.TLabel', foreground=c['heading'], font='VFH2')        # widgets.page_part
        s.configure('Sub.TLabel', foreground=c['muted'], font='VFSub')
        s.configure('Small.TLabel', foreground=c['muted'], font='VFSmall')
        s.configure('Mono.TLabel', font='VFMono')
        s.configure('Ok.TLabel', foreground=c['ok'])
        s.configure('Warn.TLabel', foreground=c['warn'])
        s.configure('Err.TLabel', foreground=c['err'])
        s.configure('Link.TLabel', foreground=c['link'])
        s.configure('Status.TFrame', background=c['sidebar'])
        s.configure('Status.TLabel', background=c['sidebar'], foreground=c['muted'], font='VFSmall')
        # buttons
        s.configure('TButton', background=c['button'], foreground=c['fg'], bordercolor=c['border'],
                    lightcolor=c['button'], darkcolor=c['button'], padding=(10, 4), focusthickness=1,
                    focuscolor=c['accent'])
        s.map('TButton', background=[('disabled', c['bg']), ('pressed', c['border']), ('active', c['button_hover'])],
              lightcolor=[('active', c['button_hover'])], darkcolor=[('active', c['button_hover'])],
              foreground=[('disabled', c['disabled_fg'])])
        s.configure('Accent.TButton', background=c['accent'], foreground=c['accent_fg'], bordercolor=c['accent'],
                    lightcolor=c['accent'], darkcolor=c['accent'], font='VFBold', focuscolor=c['accent_fg'])
        s.map('Accent.TButton', background=[('disabled', c['button']), ('pressed', c['accent_hover']),
                                            ('active', c['accent_hover'])],
              lightcolor=[('active', c['accent_hover'])], darkcolor=[('active', c['accent_hover'])],
              foreground=[('disabled', c['disabled_fg'])])
        s.configure('Help.TButton', padding=(6, 2), font='VFBold')
        s.configure('Small.TButton', padding=(6, 1), font='VFSmall')
        # the normal font with less height: rows of buttons beside sliders (the Speech editor's word tab)
        s.configure('Compact.TButton', padding=(8, 1))
        s.configure('Tile.TButton', padding=(14, 10), anchor='w', background=c['surface'], lightcolor=c['surface'],
                    darkcolor=c['surface'], font='VFBody')
        s.map('Tile.TButton', background=[('active', c['select_bg'])], foreground=[('active', c['select_fg'])])
        # navigation (radiobuttons drawn as flat toolbuttons)
        s.configure('Nav.Toolbutton', background=c['sidebar'], foreground=c['fg'], anchor='w', padding=(12, 7),
                    font='VFNav', borderwidth=0, relief='flat', lightcolor=c['sidebar'], darkcolor=c['sidebar'],
                    bordercolor=c['sidebar'], focuscolor=c['accent'], focusthickness=1)
        s.map('Nav.Toolbutton', background=[('selected', c['select_bg']), ('active', c['button_hover'])],
              foreground=[('selected', c['select_fg'])], lightcolor=[('selected', c['select_bg'])],
              darkcolor=[('selected', c['select_bg'])])
        s.configure('Sidebar.TButton', background=c['sidebar'], lightcolor=c['sidebar'], darkcolor=c['sidebar'],
                    bordercolor=c['border'])
        # inputs
        for w in ('TEntry', 'TCombobox', 'TSpinbox'):
            s.configure(w, fieldbackground=c['entry_bg'], foreground=c['fg'], insertcolor=c['fg'],
                        bordercolor=c['border'], lightcolor=c['entry_bg'], darkcolor=c['entry_bg'],
                        background=c['button'], arrowcolor=c['fg'], padding=(4, 2))
            s.map(w, fieldbackground=[('readonly', c['entry_bg']), ('disabled', c['bg'])],
                  foreground=[('disabled', c['disabled_fg'])], bordercolor=[('focus', c['accent'])],
                  lightcolor=[('focus', c['accent'])])
        s.map('TCombobox', selectbackground=[('readonly', c['entry_bg'])], selectforeground=[('readonly', c['fg'])])
        for w in ('TCheckbutton', 'TRadiobutton'):
            s.configure(w, background=c['bg'], foreground=c['fg'], indicatorbackground=c['entry_bg'],
                        indicatorforeground=c['fg'], upperbordercolor=c['border'], lowerbordercolor=c['border'])
            s.map(w, background=[('active', c['bg'])], indicatorbackground=[('selected', c['accent']),
                                                                             ('pressed', c['select_bg'])],
                  indicatorforeground=[('selected', c['accent_fg'])])
        s.configure('Card.TCheckbutton', background=c['surface'])
        s.map('Card.TCheckbutton', background=[('active', c['surface'])])
        s.configure('Horizontal.TScale', background=c['bg'], troughcolor=c['trough'], bordercolor=c['border'],
                    lightcolor=c['accent'], darkcolor=c['accent'])
        s.configure('Horizontal.TProgressbar', background=c['accent'], troughcolor=c['trough'],
                    bordercolor=c['border'], lightcolor=c['accent'], darkcolor=c['accent'])
        s.configure('Meter.Horizontal.TProgressbar', background=c['meter_ok'], lightcolor=c['meter_ok'],
                    darkcolor=c['meter_ok'])
        s.configure('TLabelframe', background=c['bg'], bordercolor=c['border'], lightcolor=c['bg'], darkcolor=c['bg'])
        s.configure('TLabelframe.Label', background=c['bg'], foreground=c['heading'], font='VFH3')
        s.configure('TNotebook', background=c['bg'], bordercolor=c['border'], tabmargins=(2, 4, 2, 0))
        s.configure('TNotebook.Tab', background=c['surface2'], foreground=c['fg'], padding=(12, 4),
                    lightcolor=c['surface2'], bordercolor=c['border'])
        s.map('TNotebook.Tab', background=[('selected', c['surface'])], lightcolor=[('selected', c['surface'])])
        try:
            ui_scale = max(1.0, float(self.root.winfo_fpixels('1i')) / 96.0)
        except tk.TclError:
            ui_scale = 1.0
        s.configure('Treeview', background=c['surface'], fieldbackground=c['surface'], foreground=c['fg'],
                    bordercolor=c['border'], lightcolor=c['surface'], darkcolor=c['surface'],
                    rowheight=int(round(24 * ui_scale)))
        s.map('Treeview', background=[('selected', c['select_bg'])], foreground=[('selected', c['select_fg'])])
        s.configure('Treeview.Heading', background=c['surface2'], foreground=c['fg'], bordercolor=c['border'],
                    lightcolor=c['surface2'], darkcolor=c['surface2'], font='VFBold', padding=(6, 3))
        s.map('Treeview.Heading', background=[('active', c['button_hover'])])
        s.configure('TScrollbar', background=c['button'], troughcolor=c['bg'], bordercolor=c['bg'],
                    lightcolor=c['button'], darkcolor=c['button'], arrowcolor=c['muted'])
        s.map('TScrollbar', background=[('active', c['button_hover'])])
        s.configure('TSeparator', background=c['border'])
        s.configure('TPanedwindow', background=c['bg'])
        s.configure('Sash', sashthickness=6, gripcount=0, background=c['bg'])

    @staticmethod
    def _recolor_one(w: tk.Misc, c: Dict[str, str]) -> None:
        cls = w.winfo_class()
        role = getattr(w, '_vf_role', None)
        if cls in ('Tk', 'Toplevel'):
            w.configure(background=c['bg'])
        elif cls == 'Text':
            bg = c['code_bg'] if role == 'code' else c['surface']
            w.configure(background=bg, foreground=c['fg'], insertbackground=c['fg'], selectbackground=c['select_bg'],
                        selectforeground=c['select_fg'], highlightbackground=c['border'], highlightcolor=c['accent'],
                        inactiveselectbackground=c['select_bg'])
        elif cls == 'Listbox':
            w.configure(background=c['surface'], foreground=c['fg'], selectbackground=c['select_bg'],
                        selectforeground=c['select_fg'], highlightbackground=c['border'], highlightcolor=c['accent'],
                        disabledforeground=c['disabled_fg'])
        elif cls == 'Canvas':
            bg = {'plot': c['plot_bg'], 'card': c['surface'], 'sidebar': c['sidebar']}.get(role, c['bg'])
            w.configure(background=bg, highlightbackground=c['border'] if role == 'plot' else bg)
        elif cls == 'Menu':
            w.configure(background=c['surface'], foreground=c['fg'], activebackground=c['select_bg'],
                        activeforeground=c['select_fg'], disabledforeground=c['disabled_fg'])
        elif cls == 'Frame':
            w.configure(background=c['surface'] if role == 'card' else c['bg'])
        elif cls == 'Label' and role == 'tooltip':
            w.configure(background=c['tooltip_bg'], foreground=c['tooltip_fg'])
