"""L&H TruVoice American English (``tv_enua.dll``): the voices MS Agent's Genie, Merlin, Peedy and
Robby speak with.

* :mod:`voiceforge.tv.engine`: :class:`TruVoiceDLL` reads and edits the ten built-in speaker
  definitions ("Adult Male #1".."#8", "Adult Female #1".."#2"), renames modes, gives a copy a
  fresh engine identity (new mode GUIDs) and writes a patched DLL;
* :mod:`voiceforge.tv.render`: speak text with the ORIGINAL engine (installed or a patched copy)
  through ``tools/sapi4render`` without installing or registering anything;
* :mod:`voiceforge.tv.install`: plans/scripts to install a patched DLL (replace the stock engine
  with a backup, or register it as an additional engine);
* :mod:`voiceforge.tv.backend`: the ``'truvoice'`` backend of :mod:`voiceforge.character`.

TruVoice is a formant (Klatt-style) synthesizer: there is no recorded voice data to swap, but every
speaker is a vector of 22 numbers (pitch, speed, formant scaling, bandwidths, glottal source,
breathiness, jitter...). See ``docs/formats/truvoice.md``.

The engine is not part of the Beginner Pack; it is found through its registration
(``HKCR\\CLSID\\{CA141FD0-AC7F-11D1-97A3-0060082730FF}\\InprocServer32``, read only), the
``VOICEFORGE_TRUVOICE`` environment variable (a path to a tv_enua.dll copy), or
``%WINDIR%\\lhsp\\tv\\tv_enua.dll``.
"""
from __future__ import annotations

import os
from typing import Optional

from .engine import (ENGINE_CLSID, ENGINE_KEY, PARAMS, PARAM_KEYS, STOCK_MODES, STOCK_SHA256, ParamSpec,
                     TruVoiceDLL, TruVoiceMode, mode_guid, new_engine_clsid, param_spec, stock_params)

__all__ = ['ENGINE_CLSID', 'ENGINE_KEY', 'PARAMS', 'PARAM_KEYS', 'STOCK_MODES', 'STOCK_SHA256', 'ParamSpec',
           'TruVoiceDLL', 'TruVoiceMode', 'mode_guid', 'new_engine_clsid', 'param_spec', 'stock_params',
           'installed_dll', 'registered_dll', 'stock_dll', 'available']


def registered_dll() -> Optional[str]:
    """The tv_enua.dll the TruVoice engine CLSID is registered with (32-bit registry view, read
    only), or None."""
    if os.name != 'nt':
        return None
    try:
        import winreg
    except ImportError:
        return None
    key = r'CLSID\%s\InprocServer32' % ENGINE_CLSID
    for view in (winreg.KEY_WOW64_32KEY, 0):
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, key, 0, winreg.KEY_READ | view) as k:
                v, _ = winreg.QueryValueEx(k, '')
        except OSError:
            continue
        if v:
            v = os.path.expandvars(str(v))
            if os.path.isfile(v):
                return v
    return None


def installed_dll() -> Optional[str]:
    """Path of the TruVoice engine DLL to use as the base: ``%VOICEFORGE_TRUVOICE%``, else the
    registered engine, else ``%WINDIR%\\lhsp\\tv\\tv_enua.dll``; None when none exists."""
    env = os.environ.get('VOICEFORGE_TRUVOICE')
    if env:
        return env if os.path.isfile(env) else None
    reg = registered_dll()
    if reg:
        return reg
    win = os.environ.get('WINDIR') or os.environ.get('SystemRoot')
    if win:
        p = os.path.join(win, 'lhsp', 'tv', 'tv_enua.dll')
        if os.path.isfile(p):
            return p
    return None


def stock_dll() -> Optional[str]:
    """A tv_enua.dll that is the unmodified 6.0.0.10 build: the installed one when it still is, else
    the pristine copy kept by :mod:`voiceforge.tv.install` when the installed one was replaced;
    None if neither exists."""
    import hashlib
    cands = [installed_dll()]
    try:
        from .install import backup_path
        cands.append(backup_path())
    except Exception:                     # pragma: no cover - install state folder unavailable
        pass
    for p in cands:
        if p and os.path.isfile(p) and os.path.getsize(p) == 1276416:
            with open(p, 'rb') as f:
                if hashlib.sha256(f.read()).hexdigest() == STOCK_SHA256:
                    return p
    return None


def available() -> dict:
    """``{'ok': bool, 'why': str, 'dll': path|None}``: can TruVoice be rendered here?"""
    from .render import available as _avail
    return _avail()

