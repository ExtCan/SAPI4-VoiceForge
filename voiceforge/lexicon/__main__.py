"""``python -m voiceforge.lexicon``: pronunciation dictionaries from the command line.

    python -m voiceforge.lexicon where [ENGINE]               where each engine keeps your words
    python -m voiceforge.lexicon list ENGINE
    python -m voiceforge.lexicon add ENGINE WORD PRON [--ipa] [--pos noun]
    python -m voiceforge.lexicon remove ENGINE WORD
    python -m voiceforge.lexicon lookup ENGINE WORD [--builtin]   how the engine says it now
    python -m voiceforge.lexicon test ENGINE WORD [PRON] [--ipa] [--text T] [--out X.wav]
    python -m voiceforge.lexicon export ENGINE words.csv
    python -m voiceforge.lexicon import ENGINE words.csv [--replace [--yes]] [--dry-run]
    python -m voiceforge.lexicon check ENGINE | repair ENGINE
    python -m voiceforge.lexicon backups ENGINE | restore ENGINE BACKUP [--repair]
    python -m voiceforge.lexicon install-script ENGINE [--undo | --undo-all]   the one step for protected folders

ENGINE: microsoft | truvoice | tts3000. Help on the notation: ``... notation ENGINE``.
Exit codes: 0 done, 1 nothing changed (word not found, check found problems, confirmation needed),
2 error.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys

from . import (PARAM_HELP, ConfirmationRequired, add_word, backups, engines, export_csv, import_csv, install_script,
               list_words, location, lookup, notation_help, original_backup, pending, problems, remove_word, repair,
               restore, test, word_warnings)
from ..errors import ValidationError, VoiceForgeError


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog='python -m voiceforge.lexicon', description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('-v', '--verbose', action='store_true', help='log what is read and written')
    ap.add_argument('--file', help=PARAM_HELP['location'])
    sub = ap.add_subparsers(dest='cmd', required=True)
    w = sub.add_parser('where', help='where each engine keeps your words')
    w.add_argument('engine', nargs='?', help=PARAM_HELP['engine'])
    w.add_argument('--json', action='store_true', help='print JSON')
    for name in ('list', 'check', 'repair', 'notation', 'backups'):
        p = sub.add_parser(name)
        p.add_argument('engine', help=PARAM_HELP['engine'])
    rs = sub.add_parser('restore', help='put a backup back (checked first)')
    rs.add_argument('engine', help=PARAM_HELP['engine'])
    rs.add_argument('backup', help='backup file (see the backups command)')
    rs.add_argument('--repair', action='store_true', help=PARAM_HELP['repair'])
    a = sub.add_parser('add', help='add or replace a word')
    a.add_argument('engine', help=PARAM_HELP['engine'])
    a.add_argument('word', help=PARAM_HELP['word'])
    a.add_argument('pron', help=PARAM_HELP['pron'])
    a.add_argument('--ipa', action='store_true', help=PARAM_HELP['ipa'])
    a.add_argument('--pos', help=PARAM_HELP['pos'])
    r = sub.add_parser('remove', help='remove a word')
    r.add_argument('engine', help=PARAM_HELP['engine'])
    r.add_argument('word', help=PARAM_HELP['word'])
    lk = sub.add_parser('lookup', help="the engine's pronunciation of a word")
    lk.add_argument('engine', help=PARAM_HELP['engine'])
    lk.add_argument('word', help=PARAM_HELP['word'])
    lk.add_argument('--builtin', action='store_true', help='ignore your dictionary')
    lk.add_argument('--voice', help=PARAM_HELP['voice'])
    t = sub.add_parser('test', help='speak a word with the original engine (nothing is saved)')
    t.add_argument('engine', help=PARAM_HELP['engine'])
    t.add_argument('word', help=PARAM_HELP['word'])
    t.add_argument('pron', nargs='?', help=PARAM_HELP['pron'])
    t.add_argument('--ipa', action='store_true', help=PARAM_HELP['ipa'])
    t.add_argument('--text', help=PARAM_HELP['text'])
    t.add_argument('--voice', help=PARAM_HELP['voice'])
    t.add_argument('--out', help='write the test render to this WAV file')
    e = sub.add_parser('export', help='write your words to CSV')
    e.add_argument('engine', help=PARAM_HELP['engine'])
    e.add_argument('csv', help='CSV file to write')
    i = sub.add_parser('import', help='add words from CSV')
    i.add_argument('engine', help=PARAM_HELP['engine'])
    i.add_argument('csv', help='CSV file (word,pron or word,ipa)')
    i.add_argument('--replace', action='store_true', help=PARAM_HELP['replace'])
    i.add_argument('--yes', action='store_true', help=PARAM_HELP['confirm'])
    i.add_argument('--dry-run', action='store_true', help=PARAM_HELP['dry_run'])
    s = sub.add_parser('install-script', help='write the .cmd that makes the engine use your edits')
    s.add_argument('engine', help=PARAM_HELP['engine'])
    g = s.add_mutually_exclusive_group()
    g.add_argument('--undo', action='store_true',
                   help='write the script that reverses the newest install instead (run it again to go further back)')
    g.add_argument('--undo-all', action='store_true',
                   help="write the script that goes back to before VoiceForge's first install instead")
    s.add_argument('--out', help='where to write the .cmd')
    return ap


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format='%(levelname)s %(message)s')
    f = args.file
    try:
        if args.cmd == 'where':
            if args.engine:
                d = location(args.engine, f).to_dict()
                d['pending'] = pending(args.engine, location=f)
                print(json.dumps(d, indent=1, ensure_ascii=False) if args.json else
                      '%s\n  file: %s\n  edits go to: %s%s\n  scope: %s, admin: %s\n  %s'
                      % (d['engine'], d['path'], d['write_path'] if d['writable'] else d['staged_path'],
                         '  (staged edits waiting for install-script)' if d['pending'] else '', d['scope'],
                         d['needs_admin'], '\n  '.join(d['notes'])))
            else:
                for e in engines():
                    loc = e['location']
                    stg = loc.get('staged_path') if not loc.get('writable', True) else ''
                    print('%-9s %s  [%s]%s' % (e['id'], loc.get('path', loc.get('error')),
                                               'available' if e['available'] else 'not installed',
                                               ('\n          edits: %s%s' % (stg, '  (waiting for install-script)'
                                                                          if pending(e['id']) else '')) if stg else ''))
        elif args.cmd == 'list':
            for w in list_words(args.engine, location=f):
                print('%-24s %-28s %s' % (w.word, w.pron, w.ipa))
            if pending(args.engine, location=f):
                print('(edits are staged: run the script from "install-script %s" so the engine uses them)' % args.engine)
        elif args.cmd == 'notation':
            print(notation_help(args.engine))
        elif args.cmd == 'check':
            probs = problems(args.engine, location=f)
            print('\n'.join(probs) if probs else 'OK: the engine loads this dictionary')
            return 1 if probs else 0
        elif args.cmd == 'repair':
            dropped = repair(args.engine, location=f)
            print('\n'.join('dropped ' + d for d in dropped) if dropped else 'nothing to repair')
        elif args.cmd == 'add':
            e = add_word(args.engine, args.word, args.pron, ipa=args.ipa, pos=args.pos, location=f)
            print('%s = %s  %s' % (e.word, e.pron, e.ipa))
            for wmsg in word_warnings(args.engine, args.word):
                print('warning:', wmsg)
            if pending(args.engine, location=f):
                print('staged: run the script from "install-script %s" so the engine uses it' % args.engine)
        elif args.cmd == 'remove':
            if not remove_word(args.engine, args.word, location=f):
                print('%s is not in the dictionary' % args.word)
                return 1
            print('removed')
        elif args.cmd == 'backups':
            orig = original_backup(args.engine)
            for b in backups(args.engine):
                print(b + ('   (before VoiceForge\'s first change, kept for good)' if b == orig else ''))
        elif args.cmd == 'restore':
            print('restored to %s' % restore(args.engine, args.backup, repair=args.repair, location=f))
        elif args.cmd == 'lookup':
            e = lookup(args.engine, args.word, voice=args.voice, builtin=args.builtin, location=f)
            print('%s = %s  %s' % (e.word, e.pron, e.ipa))
        elif args.cmd == 'test':
            r = test(args.engine, args.word, args.pron, ipa=args.ipa, voice=args.voice, text=args.text, out_wav=args.out,
                     location=f)
            print('%s: %.2f s%s%s' % (r.voice, r.seconds, ('  spoken: ' + r.spoken) if r.spoken else '',
                                      ('  wav: ' + args.out) if args.out else ''))
            for wmsg in r.warnings:
                print('warning:', wmsg)
        elif args.cmd == 'export':
            print('%d word(s) written' % export_csv(args.engine, args.csv, location=f))
        elif args.cmd == 'import':
            try:
                rep = import_csv(args.engine, args.csv, replace=args.replace, confirm=args.yes, dry_run=args.dry_run,
                                 location=f)
            except ConfirmationRequired as ex:
                for w, why in ex.report.get('skipped', []):
                    print('skipped %s: %s' % (w, why))
                print('%s\n(command line: add --yes)' % ex)
                return 1
            except ValidationError as ex:
                for p in ex.problems:
                    print('skipped', p)
                print('%s' % ex)
                return 1
            print('%sadded %d, replaced %d, removed %d, now %d word(s)' % (
                'dry run: ' if args.dry_run else '', rep['added'], rep['replaced'], len(rep['removed']), rep['total']))
            for w, why in rep['skipped']:
                print('skipped %s: %s' % (w, why))
            if args.dry_run and (rep['refused'] or rep['needs_confirm']):
                print(rep['refused'] or 'a real import would need --yes (rows were skipped)')
        elif args.cmd == 'install-script':
            print(install_script(args.engine, args.out, location=f, undo='all' if args.undo_all else args.undo))
    except (VoiceForgeError, ValueError, OSError) as e:
        print('error: %s' % e, file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
