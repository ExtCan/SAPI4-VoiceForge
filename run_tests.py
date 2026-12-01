#!/usr/bin/env python
"""Run the whole VoiceForge test suite, module by module, with a summary table.

    python run_tests.py              # everything (engine tests need Windows + the pack + tools)
    python run_tests.py --fast       # skip the tests that drive the original engines (VOICEFORGE_FAST=1)
    python run_tests.py cli studio   # only tests/test_cli.py and tests/test_studio.py
    python run_tests.py -v --failfast

Exit code 0 when every selected test passed (skips are fine), 1 otherwise.
"""
from __future__ import annotations

import argparse
import glob
import io
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('modules', nargs='*', help='test modules to run (e.g. cli, ms_voice, tests.test_lh_pe); default all')
    ap.add_argument('--fast', action='store_true', help='skip engine-heavy tests (sets VOICEFORGE_FAST=1)')
    ap.add_argument('-v', '--verbose', action='store_true', help='list every test')
    ap.add_argument('--failfast', action='store_true', help='stop at the first failure')
    args = ap.parse_args(argv)
    if args.fast:
        os.environ['VOICEFORGE_FAST'] = '1'
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    os.chdir(HERE)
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
    loader = unittest.TestLoader()
    rows = []
    total_failed = False
    t_all = time.time()
    print('VoiceForge tests (%s mode): %d module(s)' % ('fast' if os.environ.get('VOICEFORGE_FAST') == '1' else 'full', len(mods)),
          flush=True)
    for m in mods:
        t0 = time.time()
        try:
            suite = loader.loadTestsFromName('tests.' + m)
        except Exception as e:                       # import error = a failed module
            rows.append((m, 0, 0, 1, 0, 0.0))
            print('%-24s IMPORT ERROR: %s' % (m, e), flush=True)
            total_failed = True
            if args.failfast:
                break
            continue
        runner = unittest.TextTestRunner(stream=sys.stdout if args.verbose else io.StringIO(),
                                         verbosity=2 if args.verbose else 1, failfast=args.failfast)
        res = runner.run(suite)
        dt = time.time() - t0
        rows.append((m, res.testsRun, len(res.failures), len(res.errors), len(res.skipped), dt))
        bad = res.failures + res.errors
        status = 'OK' if not bad else 'FAILED'
        print('%-24s %4d run  %3d fail  %3d error  %3d skip  %7.1f s  %s'
              % (m, res.testsRun, len(res.failures), len(res.errors), len(res.skipped), dt, status), flush=True)
        for test, tb in bad:
            print('  --- %s\n%s' % (test.id(), '\n'.join('      ' + line for line in tb.strip().splitlines()[-12:])), flush=True)
        if bad:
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
