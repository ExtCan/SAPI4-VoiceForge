"""VoiceForge desktop program (Tkinter + ttk, Python standard library only).

Start it with ``VoiceForge.exe`` (next to the ``voiceforge`` folder), ``python -m voiceforge gui``,
``voiceforge gui`` or the ``voiceforge-gui`` script. Pages: Home, Library, Designer, Units, Adapt,
Morph, Variants & Effects, Identity, Build & Install, Character Voices, Wave Synth, Effects & Fantasia X,
Sing, Speech editor, Dictionary and Manual (:data:`.pages.PAGES`); every control has a tooltip and every
page a "?" button that opens its manual section. ``--page`` takes a page key (:data:`PAGE_KEYS`), ``--manual``
a manual topic (the FL Studio plugin's Manual button uses it).

Modules: :mod:`.app` (main window), :mod:`.pages` (one module per page), :mod:`.session` (open
voices), :mod:`.worker` (background jobs), :mod:`.audio` (winsound playback, winmm recording),
:mod:`.plots` (waveform/spectrogram/LSF canvases), :mod:`.manual` (Markdown manual),
:mod:`.theme` (light/dark), :mod:`.tooltip`, :mod:`.widgets`, :mod:`.settings`.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import traceback
from typing import Optional, Sequence

__all__ = ['main', 'build_arg_parser', 'PAGE_KEYS']

#: the page keys ``--page`` takes, in navigation order (the keys of :data:`.pages.PAGES`; a test keeps them
#: equal, so building the command-line parser does not import Tkinter)
PAGE_KEYS = ('home', 'library', 'designer', 'units', 'adapt', 'morph', 'variants', 'identity', 'build', 'characters',
             'wavesynth', 'effects', 'sing', 'flstudio', 'editor', 'dictionary', 'manual')


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog='voiceforge gui', description='Open the VoiceForge desktop program.')
    add_arguments(p)
    return p


def add_arguments(p: argparse.ArgumentParser) -> None:
    """The options of ``voiceforge gui`` (shared with the CLI sub-command)."""
    p.add_argument('paths', nargs='*', metavar='VOICE', help='voices to open (.vce files or *.vfvoice project folders)')
    p.add_argument('--page', metavar='NAME', help='page to start on (%s)' % ', '.join(PAGE_KEYS))
    p.add_argument('--manual', metavar='TOPIC', help='open the manual at this topic: its file name without the number '
                   '(singing, fl-studio-singer...), "TOPIC#SECTION" for a section of it')
    p.add_argument('--theme', choices=('auto', 'light', 'dark'), help='look (default: as last time, else follow Windows)')
    p.add_argument('--work-dir', metavar='DIR', help='scratch folder (default %%LOCALAPPDATA%%\\VoiceForge)')


def _fatal(message: str) -> None:
    """Report a start-up failure where the user can see it (pythonw has no console)."""
    try:
        sys.stderr.write(message + '\n')
    except (AttributeError, OSError, ValueError):
        pass
    try:
        from .. import paths
        with open(os.path.join(paths.work_dir(), 'gui_crash.log'), 'w', encoding='utf-8') as f:
            f.write(message + '\n')
    except Exception:
        pass
    if sys.platform == 'win32':
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message[-3000:], 'VoiceForge could not start', 0x10)
        except (OSError, AttributeError):
            pass


def run_from_args(args: argparse.Namespace) -> int:
    if getattr(args, 'work_dir', None):
        os.environ['VOICEFORGE_WORK'] = os.path.abspath(args.work_dir)
    logging.getLogger('voiceforge').setLevel(logging.WARNING)
    try:
        import tkinter  # noqa: F401
    except ImportError:
        _fatal('VoiceForge needs Tkinter, which this Python does not include. Install Python from python.org '
               '(Tcl/Tk is part of the standard installer).')
        return 1
    try:
        from .app import run
        return run(open_paths=list(getattr(args, 'paths', None) or []), page=getattr(args, 'page', None),
                   theme=getattr(args, 'theme', None), manual=getattr(args, 'manual', None))
    except Exception as e:
        _fatal('VoiceForge stopped with an error:\n\n%s: %s\n\n%s' % (e.__class__.__name__, e, traceback.format_exc()))
        return 1


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Entry point of ``voiceforge-gui`` and ``python -m voiceforge.gui``."""
    args = build_arg_parser().parse_args(list(argv) if argv is not None else None)
    return run_from_args(args)
