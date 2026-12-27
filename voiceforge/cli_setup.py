"""``voiceforge setup``: the first-run step on the command line (see :mod:`voiceforge.firstrun`).

    voiceforge setup                 build the offline pronunciation data if it is missing
    voiceforge setup --status        only report what is there (exit code 0 = ready, 3 = missing)
    voiceforge setup --force         rebuild it even when it is there
    voiceforge setup --json          machine-readable report

The CLI calls :func:`register` with its sub-parser collection.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Optional

__all__ = ['register', 'cmd_setup', 'main']

EXIT_MISSING = 3


class _Fmt(argparse.RawDescriptionHelpFormatter):
    pass


def _common() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument('-v', '--verbose', action='store_true', default=argparse.SUPPRESS, help='more log output')
    p.add_argument('-q', '--quiet', action='store_true', default=argparse.SUPPRESS, help='less output')
    return p


def _add_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument('--status', action='store_true', help='only report whether the data is there and can be built')
    p.add_argument('--force', action='store_true', help='rebuild even when the data is already there')
    p.add_argument('--out', metavar='DIR', help='write the files to DIR instead of voiceforge/ms/data '
                                                '(the offline front end only reads voiceforge/ms/data)')
    p.add_argument('--threads', type=int, default=None, metavar='N',
                   help='engine renders in parallel (default: the number of CPU cores minus 1, 2 to 8)')
    p.add_argument('--words', type=int, default=None, metavar='N',
                   help='words of the text on this computer in the lexicon, most frequent first (default 20000; '
                        'the words of the spelling dictionaries come on top)')
    p.add_argument('--extra-words', type=int, default=None, metavar='N',
                   help='further words read only to train the letter-to-sound rules (default 40000)')
    p.add_argument('--dictionary', action='append', metavar='FILE',
                   help='an English spelling dictionary (hunspell .dic) whose everyday words go into the lexicon too, '
                        'instead of the ones found in the program folders (Adobe Acrobat and Reader, Firefox, '
                        'Thunderbird, LibreOffice); may be given more than once')
    p.add_argument('--no-dictionary', action='store_true', help='use no spelling dictionary')
    p.add_argument('--json', action='store_true', help='print a JSON report')


def register(subparsers) -> argparse.ArgumentParser:
    """Add ``voiceforge setup`` to the CLI's sub-parser collection. Returns the parser."""
    p = subparsers.add_parser(
        'setup', help='first run: build the offline pronunciation data from your own Microsoft engine',
        description='Build the offline pronunciation data (lexicon, letter-to-sound rules, number and '
                    'abbreviation readings) from your own copy of the Microsoft SAPI 4 engine. VoiceForge '
                    'does not ship this engine-derived data; it is made on your computer in a few minutes. '
                    'Needed by the offline speaking path, singing lyrics, the speech editor\'s offline mode '
                    'and the guided adapt script.',
        formatter_class=_Fmt, parents=[_common()],
        epilog='Examples:\n'
               '  voiceforge setup\n'
               '  voiceforge setup --status\n'
               '  voiceforge setup --force --threads 8')
    _add_arguments(p)
    p.set_defaults(func=cmd_setup)
    return p


class _Printer:
    """Progress lines on stderr: one per 5 % (or per new stage message)."""

    def __init__(self, quiet: bool):
        self.quiet = quiet
        self.last_f = -1.0
        self.last_stage = ''
        self.t0 = time.time()

    def __call__(self, fraction: float, message: Optional[str] = None) -> None:
        if self.quiet:
            return
        stage = (message or '').split(' (')[0]
        if fraction - self.last_f >= 0.05 or stage != self.last_stage or fraction >= 1.0:
            self.last_f = fraction
            self.last_stage = stage
            print('[%3.0f%% %4.0fs] %s' % (fraction * 100, time.time() - self.t0, message or ''),
                  file=sys.stderr, flush=True)


def cmd_setup(args) -> int:
    from . import firstrun
    st = firstrun.status()
    as_json = bool(getattr(args, 'json', False))
    quiet = bool(getattr(args, 'quiet', False))
    if getattr(args, 'status', False):
        if as_json:
            print(json.dumps(st.to_dict(), indent=1))
        else:
            print(st.summary)
            print('  data folder: %s' % st.data_dir)
            for n in firstrun.BUILT_FILES:
                print('  %-26s %s' % (n, 'present' if n in st.present else 'missing'))
            for n in firstrun.SHIPPED_FILES:
                print('  %-26s %s' % (n, 'missing (reinstall VoiceForge)' if n in st.shipped_missing else 'present'))
            dics = firstrun.find_dictionaries()
            print('  spelling dictionaries: %s' % ('; '.join(dics) if dics else 'none found (the lexicon gets '
                                                  'the words of the text on this computer only)'))
        return 0 if st.ready else EXIT_MISSING
    if st.ready and not getattr(args, 'force', False) and not getattr(args, 'out', None):
        if as_json:
            print(json.dumps({'skipped': True, 'status': st.to_dict()}, indent=1))
        elif not quiet:
            print(st.summary + ' Use --force to rebuild it.')
        return 0
    kw = {'threads': max(1, int(getattr(args, 'threads', None) or firstrun.DEFAULT_THREADS)), 'force': True}
    if getattr(args, 'words', None):
        kw['lexicon_words'] = int(args.words)
    if getattr(args, 'extra_words', None) is not None:
        kw['extra_words'] = max(0, int(args.extra_words))
    if getattr(args, 'no_dictionary', False):
        kw['dictionaries'] = []
    elif getattr(args, 'dictionary', None):
        kw['dictionaries'] = list(args.dictionary)
    if not quiet and not as_json:
        print('Building the offline pronunciation data from your Microsoft engine (a few minutes)...',
              file=sys.stderr, flush=True)
    try:
        rep = firstrun.build(out_dir=getattr(args, 'out', None), progress=_Printer(quiet), **kw)
    except KeyboardInterrupt:
        print('cancelled; nothing was written', file=sys.stderr)
        return 130
    if as_json:
        print(json.dumps(rep, indent=1))
    elif not quiet:
        dw = rep.get('dictionary_words', 0)
        print('Done in %.0f s: %d words in the lexicon%s, letter-to-sound rules from %d words (%d nodes), '
              'written to %s' % (rep.get('seconds', 0), rep.get('lexicon_words', 0) + dw,
                                 ' (%d of them from the spelling dictionary)' % dw if dw else '',
                                 rep.get('lts_words', 0), rep.get('lts_nodes', 0), rep.get('out_dir')))
    return 0


def main(argv=None) -> int:
    """``python -m voiceforge.cli_setup`` (works before the CLI wiring exists)."""
    ap = argparse.ArgumentParser(prog='voiceforge setup', description=__doc__, formatter_class=_Fmt,
                                 parents=[_common()])
    _add_arguments(ap)
    args = ap.parse_args(argv)
    import logging
    logging.basicConfig(level=logging.INFO if getattr(args, 'verbose', False) else logging.WARNING,
                        format='%(levelname)s %(name)s: %(message)s')
    from .errors import VoiceForgeError
    try:
        return cmd_setup(args)
    except VoiceForgeError as e:
        print('setup error: %s' % e, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
