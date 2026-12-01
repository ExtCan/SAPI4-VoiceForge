"""Windows shell integration of the main window: taskbar identity and relaunch command.

The program runs inside ``pythonw.exe``. Without help, "Pin to taskbar" on its window would pin
``pythonw.exe`` itself. :func:`set_relaunch` gives the window the program's AppUserModelID and a
relaunch command (``VoiceForge.exe``), a display name and an icon, through the window's shell
property store (``SHGetPropertyStoreForWindow``), so a pinned button starts VoiceForge. Plain ctypes;
best effort: every failure is logged and ignored. Nothing is written to the registry or to disk.

    >>> set_relaunch(root, r'G:\\VoiceForge\\VoiceForge.exe')       # doctest: +SKIP
    True
    >>> window_properties(root)['RelaunchCommand']                 # doctest: +SKIP
    '"G:\\\\VoiceForge\\\\VoiceForge.exe"'
"""
from __future__ import annotations

import logging
import os
import sys
import tkinter as tk
from typing import Dict, Optional

log = logging.getLogger('voiceforge.gui.winshell')

__all__ = ['APP_ID', 'find_launcher', 'set_relaunch', 'clear_relaunch', 'window_properties', 'hwnd_properties',
           'PROPERTY_IDS']

APP_ID = 'VoiceForge.Desktop.1'
#: PKEY_AppUserModel_* property ids (format id {9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3})
PROPERTY_IDS = {'RelaunchCommand': 2, 'RelaunchIconResource': 3, 'RelaunchDisplayNameResource': 4, 'ID': 5}
_FMTID = '{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}'
_IID_IPROPERTYSTORE = '{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}'
_VT_EMPTY, _VT_LPWSTR = 0, 31


def find_launcher() -> Optional[str]:
    """VoiceForge.exe: the one that started this process (``VOICEFORGE_EXE``), else the one next to
    the ``voiceforge`` package, else None."""
    exe = os.environ.get('VOICEFORGE_EXE')
    if exe and os.path.isfile(exe):
        return os.path.abspath(exe)
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    cand = os.path.join(here, 'VoiceForge.exe')
    return cand if os.path.isfile(cand) else None


def _hwnd(root: tk.Misc) -> int:
    root.update_idletasks()
    return int(root.wm_frame(), 16)


def _store(hwnd: int):
    """(property store pointer, ctypes helpers) or None."""
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [('Data1', ctypes.c_ulong), ('Data2', ctypes.c_ushort), ('Data3', ctypes.c_ushort),
                    ('Data4', ctypes.c_ubyte * 8)]

    class PROPERTYKEY(ctypes.Structure):
        _fields_ = [('fmtid', GUID), ('pid', wintypes.DWORD)]

    class PROPVARIANT(ctypes.Structure):          # vt, 3 reserved words, then a 2-pointer union
        _fields_ = [('vt', ctypes.c_ushort), ('r1', ctypes.c_ushort), ('r2', ctypes.c_ushort),
                    ('r3', ctypes.c_ushort), ('p', ctypes.c_void_p), ('p2', ctypes.c_void_p)]

    def guid(text: str) -> GUID:
        g = GUID()
        ctypes.oledll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(g))
        return g

    try:
        ctypes.windll.ole32.CoInitialize(None)            # S_FALSE when the thread already has COM
    except OSError:
        pass
    shell32 = ctypes.windll.shell32
    shell32.SHGetPropertyStoreForWindow.argtypes = [wintypes.HWND, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    shell32.SHGetPropertyStoreForWindow.restype = ctypes.c_long
    ps = ctypes.c_void_p()
    iid = guid(_IID_IPROPERTYSTORE)
    hr = shell32.SHGetPropertyStoreForWindow(hwnd, ctypes.byref(iid), ctypes.byref(ps))
    if hr != 0 or not ps.value:
        log.info('SHGetPropertyStoreForWindow failed: 0x%08x', hr & 0xFFFFFFFF)
        return None
    vtbl = ctypes.cast(ps, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    proto = ctypes.WINFUNCTYPE
    h = {
        'release': proto(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2]),
        'get': proto(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT))(vtbl[5]),
        'set': proto(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT))(vtbl[6]),
        'commit': proto(ctypes.c_long, ctypes.c_void_p)(vtbl[7]),
        'PROPERTYKEY': PROPERTYKEY, 'PROPVARIANT': PROPVARIANT, 'fmtid': guid(_FMTID), 'ctypes': ctypes,
    }
    return ps, h


def _write(root: tk.Misc, values: Dict[str, Optional[str]]) -> bool:
    if sys.platform != 'win32':
        return False
    try:
        got = _store(_hwnd(root))
        if got is None:
            return False
        ps, h = got
        ctypes = h['ctypes']
        ok = True
        try:
            for name, value in values.items():
                key = h['PROPERTYKEY'](h['fmtid'], PROPERTY_IDS[name])
                pv = h['PROPVARIANT']()
                buf = None
                if value is not None:
                    buf = ctypes.create_unicode_buffer(value)       # SetValue copies the string
                    pv.vt = _VT_LPWSTR
                    pv.p = ctypes.cast(buf, ctypes.c_void_p)
                else:
                    pv.vt = _VT_EMPTY
                hr = h['set'](ps, ctypes.byref(key), ctypes.byref(pv))
                if hr != 0:
                    ok = False
                    log.info('setting %s failed: 0x%08x', name, hr & 0xFFFFFFFF)
                del buf
            if h['commit'](ps) != 0:
                ok = False
        finally:
            h['release'](ps)
        return ok
    except (OSError, AttributeError, ValueError, tk.TclError) as e:
        log.info('taskbar properties not set: %s', e)
        return False


def set_relaunch(root: tk.Misc, exe: Optional[str] = None, name: str = 'VoiceForge') -> bool:
    """Give the window of ``root`` the AppUserModelID and, when ``exe`` (VoiceForge.exe; default
    :func:`find_launcher`) exists, the relaunch command, display name and icon used when the user pins
    it to the taskbar. Returns True when Windows accepted every value."""
    exe = exe or find_launcher()
    values: Dict[str, Optional[str]] = {'ID': APP_ID}
    if exe and os.path.isfile(exe):
        values.update(RelaunchCommand='"%s"' % os.path.abspath(exe), RelaunchDisplayNameResource=name,
                      RelaunchIconResource='%s,0' % os.path.abspath(exe))
    return _write(root, values)


def clear_relaunch(root: tk.Misc) -> bool:
    """Remove the values again (Windows asks for this before the window closes)."""
    return _write(root, {k: None for k in ('RelaunchCommand', 'RelaunchIconResource', 'RelaunchDisplayNameResource',
                                           'ID')})


def window_properties(root: tk.Misc) -> Dict[str, Optional[str]]:
    """The AppUserModel values the window of root has now ({name: text or None})."""
    if sys.platform != 'win32':
        return {k: None for k in PROPERTY_IDS}
    try:
        hwnd = _hwnd(root)
    except tk.TclError:
        return {k: None for k in PROPERTY_IDS}
    return hwnd_properties(hwnd)


def hwnd_properties(hwnd: int) -> Dict[str, Optional[str]]:
    """The AppUserModel values of any top-level window (also of another process); for tests and
    diagnostics."""
    out: Dict[str, Optional[str]] = {k: None for k in PROPERTY_IDS}
    if sys.platform != 'win32':
        return out
    try:
        got = _store(int(hwnd))
        if got is None:
            return out
        ps, h = got
        ctypes = h['ctypes']
        try:
            for name, pid in PROPERTY_IDS.items():
                key = h['PROPERTYKEY'](h['fmtid'], pid)
                pv = h['PROPVARIANT']()
                if h['get'](ps, ctypes.byref(key), ctypes.byref(pv)) == 0 and pv.vt == _VT_LPWSTR and pv.p:
                    out[name] = ctypes.wstring_at(pv.p)
                    ctypes.windll.ole32.PropVariantClear(ctypes.byref(pv))
        finally:
            h['release'](ps)
    except (OSError, AttributeError, ValueError, tk.TclError) as e:
        log.info('reading taskbar properties failed: %s', e)
    return out
