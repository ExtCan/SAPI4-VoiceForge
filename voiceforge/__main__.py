"""``python -m voiceforge ...`` runs the command line (:func:`voiceforge.cli.main`).

Started without arguments by ``pythonw`` (no console to print help to), it opens the desktop
program instead, as ``python -m voiceforge gui`` does.
"""
import os
import sys

from .cli import main

if __name__ == '__main__':
    argv = sys.argv[1:]
    if not argv and (sys.stdout is None or os.path.basename(sys.executable or '').lower().startswith('pythonw')):
        argv = ['gui']
    sys.exit(main(argv))
