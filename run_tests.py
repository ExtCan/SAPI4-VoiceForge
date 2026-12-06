#!/usr/bin/env python
"""Run the whole VoiceForge test suite, module by module, with a summary table.

    python run_tests.py              # everything (engine tests need Windows + the pack + tools)
    python run_tests.py --fast       # skip the tests that drive the original engines (VOICEFORGE_FAST=1)
    python run_tests.py cli studio   # only tests/test_cli.py and tests/test_studio.py
    python run_tests.py -v --failfast
    python run_tests.py --isolate    # every module in its own process (the desktop-program modules always are)

Isolation: the desktop-program modules (test_gui_*) each run in their own Python process by default,
so Tk objects one module leaves behind cannot crash the next one, and a module that crashes the
interpreter or hangs (--timeout) is reported as an error in the table instead of ending the run.
--isolate does the same for every module; --no-isolate runs everything in this process.

The tests use a temporary work folder (tests/__init__.py), shared by the module processes and
removed at the end; your real VoiceForge work folder is never touched.

Exit code 0 when every selected test passed (skips are fine), 1 otherwise. On GitHub Actions every
failure is also written as an error annotation, which the run's summary page shows without a sign-in.
"""
from __future__ import annotations

import argparse
import glob
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
#: modules that always get their own process unless --no-isolate (Tk state must not leak between them)
ISOLATED_PREFIXES = ('test_gui_',)
#: lines of a module process's output shown when it fails or crashes
TAIL_LINES = 25


# ------------------------------------------------------------------------------------------------ child side
class _Journal(unittest.TextTestResult):
    """A result that also writes one JSON line per event to a journal file, flushed at once, so the
    parent can tell how far a module got even when its process dies."""

    journal = None                                  # an open text file, set by _run_child

    def _note(self, **ev) -> None:
        if self.journal is not None:
            self.journal.write(json.dumps(ev) + '\n')
            self.journal.flush()

    def startTest(self, test):
        self._note(t='start', id=test.id())
        super().startTest(test)

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._note(t='fail', id=test.id(), tb=self.failures[-1][1])

    def addError(self, test, err):
        super().addError(test, err)
        self._note(t='error', id=test.id(), tb=self.errors[-1][1])

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self._note(t='skip', id=test.id(), why=str(reason))


def _run_child(module: str, journal_path: str, verbose: bool, failfast: bool) -> int:
    """Run one module (a dotted name, e.g. ``tests.test_cli``) in this process and write its journal
    (``--_child``)."""
    with open(journal_path, 'w', encoding='utf-8') as j:
        _Journal.journal = j
        try:
            suite = unittest.TestLoader().loadTestsFromName(module)
        except Exception as e:                       # import error = a failed module
            j.write(json.dumps({'t': 'import_error', 'msg': '%s: %s' % (e.__class__.__name__, e)}) + '\n')
            j.flush()
            return 1
        runner = unittest.TextTestRunner(stream=sys.stdout if verbose else io.StringIO(), resultclass=_Journal,
                                         verbosity=2 if verbose else 1, failfast=failfast)
        res = runner.run(suite)
        j.write(json.dumps({'t': 'end'}) + '\n')
        j.flush()
        return 0 if res.wasSuccessful() else 1


# ------------------------------------------------------------------------------------------------ parent side
def _tail(path: str, n: int = TAIL_LINES) -> list:
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            lines = [ln.rstrip('\n') for ln in f]
    except OSError:
        return []
    return [ln for ln in lines if ln.strip()][-n:]


def _gh_escape(text: str, prop: bool = False) -> str:
    text = text.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
    return text.replace(':', '%3A').replace(',', '%2C') if prop else text


def _annotate(test_id: str, tb: str) -> None:
    """On GitHub Actions (``GITHUB_ACTIONS=true``), also report a failed test as an ``::error`` annotation:
    the end of its traceback, at the deepest line of this repository it names. The job log needs a sign-in
    to read; the annotations on the run's summary page do not."""
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        return
    lines = [ln.rstrip() for ln in tb.strip().splitlines() if ln.strip()]
    where = ''
    for ln in reversed(lines):
        m = re.match(r'\s*File "(.+?)", line (\d+)', ln)
        if not m:
            continue
        try:
            rel = os.path.relpath(os.path.abspath(m.group(1)), HERE)
        except ValueError:                               # another drive
            continue
        if not rel.startswith('..'):
            where = 'file=%s,line=%s,' % (_gh_escape(rel.replace(os.sep, '/'), True), m.group(2))
            break
    print('::error %stitle=%s::%s' % (where, _gh_escape(test_id, True), _gh_escape('\n'.join(lines[-8:]))),
          flush=True)


def _run_isolated(module: str, verbose: bool, failfast: bool, timeout: float) -> tuple:
    """Run one module (a dotted name, e.g. ``tests.test_gui_app``) in its own process: (run, failures, errors, skipped, [(test id, traceback)], kind),
    kind 'import' when the module could not be imported, else None. A process that dies or hangs before
    the module finished counts as one more error, naming the test that was running."""
    tmp = tempfile.mkdtemp(prefix='vf_run_tests_')
    journal = os.path.join(tmp, 'journal.jsonl')
    log_path = os.path.join(tmp, 'output.txt')
    cmd = [sys.executable] + (['-X', 'utf8'] if sys.flags.utf8_mode else []) + \
        [os.path.abspath(__file__), '--_child', journal, module] + (['-v'] if verbose else []) + \
        (['--failfast'] if failfast else [])
    rc = None
    why = ''
    try:
        with open(log_path, 'w', encoding='utf-8', errors='replace') as log:
            out = None if verbose else log
            try:
                rc = subprocess.run(cmd, cwd=HERE, stdout=out, stderr=subprocess.STDOUT if out else None,
                                    timeout=timeout or None).returncode
            except subprocess.TimeoutExpired:
                why = 'timed out after %.0f s (--timeout) and was stopped' % timeout
        events = []
        try:
            with open(journal, encoding='utf-8') as f:
                for line in f:
                    try:
                        events.append(json.loads(line))
                    except ValueError:                   # a line cut short by a crash
                        pass
        except OSError:
            pass
        run = fail = err = skip = 0
        bad = []
        current = None
        ended = False
        for ev in events:
            t = ev.get('t')
            if t == 'start':
                run += 1
                current = ev['id']
            elif t == 'fail':
                fail += 1
                bad.append((ev['id'], ev.get('tb', '')))
            elif t == 'error':
                err += 1
                bad.append((ev['id'], ev.get('tb', '')))
            elif t == 'skip':
                skip += 1
            elif t == 'import_error':
                return 0, 0, 1, 0, [(module, 'IMPORT ERROR: ' + ev.get('msg', ''))], 'import'
            elif t == 'end':
                ended = True
        if not ended:
            if not why:
                why = 'the test process ended with exit code %s before the module finished' % rc
            where = ('while running %s' % current) if current else 'before the first test'
            tail = _tail(log_path, TAIL_LINES)
            # the table shows the end of a traceback: the process output first, the reason last
            msg = ('Last output of the process:\n' + '\n'.join(tail) + '\n' if tail else '') + '%s, %s.' % (why, where)
            err += 1
            bad.append((current or module, msg))
        elif bad and not verbose:
            tail = _tail(log_path, 11)
            if tail:
                bad.append(('output of ' + module, 'Last output of the process:\n' + '\n'.join(tail)))
        return run, fail, err, skip, bad, None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('modules', nargs='*', help='test modules to run (e.g. cli, ms_voice, tests.test_lh_pe); default all')
    ap.add_argument('--fast', action='store_true', help='skip engine-heavy tests (sets VOICEFORGE_FAST=1)')
    ap.add_argument('-v', '--verbose', action='store_true', help='list every test')
    ap.add_argument('--failfast', action='store_true', help='stop at the first failure')
    iso = ap.add_mutually_exclusive_group()
    iso.add_argument('--isolate', action='store_true',
                     help='run every module in its own process (default: only the test_gui_* modules)')
    iso.add_argument('--no-isolate', action='store_true', help='run every module in this process, test_gui_* too')
    ap.add_argument('--timeout', type=float, default=3600.0, metavar='S',
                    help='stop a module running in its own process after S seconds (default 3600; 0 = never)')
    ap.add_argument('--_child', nargs=2, metavar=('JOURNAL', 'MODULE'), help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.fast:
        os.environ['VOICEFORGE_FAST'] = '1'
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    os.chdir(HERE)
    if args._child:
        return _run_child(args._child[1], args._child[0], args.verbose, args.failfast)
    import tests                                     # noqa: F401  (the shared temporary work folder; see its doc)
    all_mods = sorted(os.path.splitext(os.path.basename(p))[0] for p in glob.glob(os.path.join(HERE, 'tests', 'test_*.py')))
    if args.modules:
        mods = []
        for m in args.modules:
            m = m.replace('tests.', '').replace('.py', '')
            m = m if m.startswith('test_') else 'test_' + m
            if m not in all_mods:
                ap.error('no test module %s (have: %s)' % (m, ', '.join(x[5:] for x in all_mods)))
            mods.append(m)
    else:
        mods = all_mods

    def isolated(m: str) -> bool:
        if args.no_isolate:
            return False
        return args.isolate or m.startswith(ISOLATED_PREFIXES)

    loader = unittest.TestLoader()
    rows = []
    total_failed = False
    t_all = time.time()
    n_iso = sum(1 for m in mods if isolated(m))
    print('VoiceForge tests (%s mode): %d module(s)%s'
          % ('fast' if os.environ.get('VOICEFORGE_FAST') == '1' else 'full', len(mods),
             (', %d in their own process' % n_iso) if n_iso else ''), flush=True)
    for m in mods:
        t0 = time.time()
        if isolated(m):
            run, fail, err, skip, bad, kind = _run_isolated('tests.' + m, args.verbose, args.failfast, args.timeout)
            if kind == 'import':
                rows.append((m, 0, 0, 1, 0, 0.0))
                print('%-24s %s' % (m, bad[0][1]), flush=True)
                _annotate('tests.' + m, bad[0][1])
                total_failed = True
                if args.failfast:
                    break
                continue
        else:
            try:
                suite = loader.loadTestsFromName('tests.' + m)
            except Exception as e:                       # import error = a failed module
                rows.append((m, 0, 0, 1, 0, 0.0))
                print('%-24s IMPORT ERROR: %s' % (m, e), flush=True)
                _annotate('tests.' + m, 'IMPORT ERROR: %s' % e)
                total_failed = True
                if args.failfast:
                    break
                continue
            runner = unittest.TextTestRunner(stream=sys.stdout if args.verbose else io.StringIO(),
                                             verbosity=2 if args.verbose else 1, failfast=args.failfast)
            res = runner.run(suite)
            run, fail, err, skip = res.testsRun, len(res.failures), len(res.errors), len(res.skipped)
            bad = [(t.id(), tb) for t, tb in res.failures + res.errors]
        dt = time.time() - t0
        rows.append((m, run, fail, err, skip, dt))
        status = 'OK' if not (fail or err) else 'FAILED'
        print('%-24s %4d run  %3d fail  %3d error  %3d skip  %7.1f s  %s'
              % (m, run, fail, err, skip, dt, status), flush=True)
        for test_id, tb in bad:
            keep = TAIL_LINES + 2 if tb.startswith('Last output of the process') else 12
            print('  --- %s\n%s' % (test_id, '\n'.join('      ' + line for line in tb.strip().splitlines()[-keep:])),
                  flush=True)
            if not test_id.startswith('output of '):
                _annotate(test_id, tb)
        if fail or err:
            total_failed = True
            if args.failfast:
                break
    n = sum(r[1] for r in rows)
    f = sum(r[2] for r in rows)
    e = sum(r[3] for r in rows)
    s = sum(r[4] for r in rows)
    print('-' * 78)
    print('TOTAL %d tests: %d passed, %d failed, %d errors, %d skipped  (%.1f s)' % (n, n - f - e - s, f, e, s, time.time() - t_all))
    return 1 if total_failed else 0


if __name__ == '__main__':
    sys.exit(main())
