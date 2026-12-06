"""Tk objects and worker threads (voiceforge/gui/worker.py).

Regression (round-3 release check, blocker): ``python run_tests.py`` aborted with "Tcl_AsyncDelete: async
handler deleted by the wrong thread" in test_gui_morph's real morph whenever other GUI modules ran first,
after 27 to 35 "RuntimeError: main thread is not in main loop" messages from tkinter's ``Variable.__del__``.
Cause: the morph's worker thread allocated enough to start Python's cyclic garbage collector, which freed
the windows earlier tests had left in reference cycles (Variables, PhotoImages and finally a whole Tcl
interpreter) in that worker thread. Also, a worker thread could hold the last reference to what its job
function captured (a closed window's page).

* :class:`TestJobReferences`: a worker thread holds only its Job; what the job function captured and its
  result are let go of on the Tk thread, also for a cancelled job, and for one that outlives its runner
  (parked until it ends). Closing a runner joins its threads.
* :class:`TestCollectorStaysOnTheTkThread`: while a job thread runs (and in a synchronous job's thread pool)
  automatic collection is off and the Tk thread collects; a Tk Variable in a reference cycle is freed on the
  Tk thread even while a worker allocates like the morph.
* :class:`TestJobFunctions`: no job function in the program captures a page's ``self`` (static check).
* :class:`TestOneProcess`: several GUI test modules' patterns (a window kept for a test class, windows at
  150 % text size, a bare root with tooltips, sliders and images, windows dropped without a collection) and
  then a threaded window whose jobs allocate like the morph, cancelled and whole, in ONE child process: it
  must end normally and print no Tk error.

Skips (never fails) without a display. Needs no pack and no engine.
"""
import ast
import gc
import os
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
GUI = os.path.join(REPO, 'voiceforge', 'gui')

TK_ERRORS = ('main thread is not in main loop', 'Tcl_AsyncDelete', 'Exception ignored', 'Fatal Python error')


class Sentinel:
    """Records the name of the thread it is freed in."""

    def __init__(self, log, name):
        self.log, self.name = log, name

    def __del__(self):
        self.log.append((self.name, threading.current_thread().name))


class TracedVar(tk.StringVar):
    freed_in = []

    def __del__(self):
        TracedVar.freed_in.append(threading.current_thread().name)
        super().__del__()


class _Tk(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.root = tk.Tk()
        except tk.TclError as e:
            raise unittest.SkipTest('no display for Tk: %s' % e)
        cls.root.withdraw()

    @classmethod
    def tearDownClass(cls):
        from voiceforge.gui import worker
        worker.wait_for_workers(30)
        cls.root.destroy()
        cls.root = None
        gc.collect()                                        # the root's Tk objects go here, on the Tk thread

    def setUp(self):
        from voiceforge.gui import worker
        self.worker = worker
        self.holds = worker.tk_gc._holds
        self.unraisable = []
        old = sys.unraisablehook

        def hook(u):
            self.unraisable.append('%s: %s' % (getattr(u.exc_type, '__name__', u.exc_type), u.exc_value))
        sys.unraisablehook = hook
        self.addCleanup(setattr, sys, 'unraisablehook', old)

    def tearDown(self):
        self.assertEqual(self.unraisable, [])
        self.assertEqual(self.worker.tk_gc._holds, self.holds)          # every hold was released

    def mine(self, job):
        return [t for t in self.worker.worker_threads() if t.name == '%s%d' % (self.worker.THREAD_PREFIX, job.id)]


class TestJobReferences(_Tk):
    def test_function_and_result_let_go_of_on_the_tk_thread(self):
        r = self.worker.JobRunner(self.root)
        freed, got = [], []

        def submit():
            captured = Sentinel(freed, 'captured')

            def fn(job):
                job.progress(0.5, 'half')
                assert captured is not None
                return Sentinel(freed, 'result')
            return r.submit('t', fn, lambda res: got.append(res.name))
        job = submit()
        self.assertTrue(r.wait(20))
        self.assertEqual(got, ['result'])
        self.assertEqual(sorted(freed), [('captured', 'MainThread'), ('result', 'MainThread')])
        self.assertEqual((job.status, job.fn, job.result), ('done', None, None))
        self.assertEqual(r.threads, [])
        r.close()

    def test_error_keeps_text_not_frames(self):
        r = self.worker.JobRunner(self.root)
        freed, errors = [], []

        def submit():
            captured = Sentinel(freed, 'captured')

            def fn(job):
                local = captured                            # a frame local, like a page's value
                raise ValueError('bad %s' % local.name)
            return r.submit('t', fn, on_error=errors.append)
        job = submit()
        self.assertTrue(r.wait(20))
        self.assertEqual(errors, [job])
        self.assertIn('ValueError: bad captured', job.traceback)
        self.assertIsNone(job.error.__traceback__)              # no frames: no cycle through the job
        self.assertEqual(freed, [('captured', 'MainThread')])
        r.close()

    def test_cancelled_job_let_go_of_when_its_thread_ends(self):
        r = self.worker.JobRunner(self.root)
        freed, cancelled = [], []
        ev = threading.Event()

        def submit():
            captured = Sentinel(freed, 'captured')

            def fn(job):
                ev.wait(20)                                 # a library call that cannot be interrupted
                assert captured is not None
                return Sentinel(freed, 'late result')
            return r.submit('slow', fn, on_cancel=lambda j: cancelled.append(j.id))
        job = submit()
        r.cancel()
        r._drain()
        self.assertEqual(cancelled, [job.id])
        self.assertFalse(r.busy())                          # the program is free at once
        self.assertEqual(freed, [])                         # ... but the thread still runs: nothing let go of
        ev.set()
        self.assertTrue(r.wait(20))
        self.assertEqual(sorted(freed), [('captured', 'MainThread'), ('late result', 'MainThread')])
        self.assertEqual(self.mine(job), [])
        r.close()

    def test_close_joins_the_threads(self):
        r = self.worker.JobRunner(self.root)
        started = threading.Event()

        def fn(job):
            started.set()
            while True:
                time.sleep(0.005)
                job.check()
        job = r.submit('loop', fn)
        started.wait(10)
        r.close()
        self.assertEqual(self.mine(job), [])
        self.assertEqual(r.threads, [])
        self.assertEqual(job.status, 'cancelled')

    def test_job_outliving_its_runner_is_parked(self):
        r = self.worker.JobRunner(self.root)
        freed = []
        ev = threading.Event()

        def submit():
            captured = Sentinel(freed, 'captured')

            def fn(job):
                ev.wait(20)
                assert captured is not None
                return 1
            return r.submit('stuck', fn)
        job = submit()
        r.close(join_timeout=0.05)
        threads = self.mine(job)
        self.assertEqual(len(threads), 1)
        ev.set()
        threads[0].join(20)
        self.assertFalse(threads[0].is_alive())
        self.assertEqual(freed, [])                         # parked: the ended worker did not let go of it
        self.assertTrue(self.worker.wait_for_workers(20))
        self.assertEqual(freed, [('captured', 'MainThread')])

    def test_cancel_inside_a_synchronous_job_ends_it(self):
        r = self.worker.JobRunner(self.root, synchronous=True)
        cancelled = []

        def fn(job):
            job.cancel()                                    # the user pressed Cancel meanwhile
            return 1
        job = r.submit('t', fn, on_cancel=cancelled.append)
        self.assertEqual(cancelled, [job])
        self.assertFalse(r.busy())
        r.close()


class TestCollectorStaysOnTheTkThread(_Tk):
    def setUp(self):
        super().setUp()
        if not gc.isenabled():
            self.skipTest('the garbage collector is switched off in this process')

    def test_off_in_job_threads_and_back_on(self):
        r = self.worker.JobRunner(self.root)
        seen = []
        r.submit('gc', lambda job: gc.isenabled(), seen.append)
        self.assertTrue(r.wait(20))
        self.assertEqual(seen, [False])
        self.assertTrue(gc.isenabled())
        r.close()
        # a synchronous job (tests) runs on the Tk thread, but the thread pools of the library call do not
        s = self.worker.JobRunner(self.root, synchronous=True)

        def pool(job):
            out = []
            t = threading.Thread(target=lambda: out.append(gc.isenabled()))
            t.start()
            t.join()
            return out
        s.submit('sync', pool, seen.append)
        self.assertEqual(seen[-1], [False])
        self.assertTrue(gc.isenabled())
        s.close()

    def test_tk_garbage_is_freed_on_the_tk_thread(self):
        """A worker allocating like the morph would have freed these Variables (and printed 'main thread is
        not in main loop' for each)."""
        r = self.worker.JobRunner(self.root)
        TracedVar.freed_in.clear()
        tk_gc = self.worker.tk_gc
        before = tk_gc.collections                          # the count is process-wide

        def churn(job):
            keep = []
            for i in range(300000):
                a = []
                a.append(a)                                 # cyclic garbage: the collector would start here
                if i % 3 == 0:
                    keep.append((i,))                       # and long-lived objects, for the old generations
                if i % 30000 == 0:
                    job.progress(i / 300000.0)
            end = time.time() + 30                          # the churn takes about 30 ms, which can end
            while tk_gc.collections == before and time.time() < end:    # before the Tk thread's next poll
                time.sleep(0.005)
            return len(keep)
        gc.collect()
        for _ in range(20):
            v = TracedVar(master=self.root, value='x')
            cycle = [v]
            cycle.append(cycle)
        del v, cycle
        got = []
        r.submit('churn', churn, got.append)
        self.assertTrue(r.wait(120))
        self.assertEqual(got, [100000])
        gc.collect()
        self.assertEqual(TracedVar.freed_in, ['MainThread'] * 20)
        self.assertGreater(tk_gc.collections, before)                 # the Tk thread collected meanwhile
        r.close()


# =============================================================================================
def _job_functions():
    """(file, line, job function node) for every function handed to run_job / submit / a page's _run."""
    out = []
    for dirpath, _, files in os.walk(GUI):
        for f in sorted(files):
            if not f.endswith('.py'):
                continue
            path = os.path.join(dirpath, f)
            with open(path, encoding='utf-8') as fh:
                tree = ast.parse(fh.read(), path)
            for outer in ast.walk(tree):
                if not isinstance(outer, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                local = {n.name: n for n in ast.walk(outer) if isinstance(n, ast.FunctionDef) and n is not outer}
                for call in ast.walk(outer):
                    if not isinstance(call, ast.Call) or len(call.args) < 2:
                        continue
                    name = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, 'id', '')
                    if name not in ('run_job', 'submit', '_run'):
                        continue
                    arg = call.args[1]
                    node = local.get(arg.id) if isinstance(arg, ast.Name) else arg if isinstance(arg, ast.Lambda) else None
                    if node is not None:
                        out.append((os.path.relpath(path, REPO), call.lineno, node))
    return out


def _free_names(fn):
    """Names a function (or lambda) reads that it does not define itself (approximately its free variables)."""
    args = fn.args
    bound = {a.arg for a in args.args + args.kwonlyargs + getattr(args, 'posonlyargs', [])}
    bound |= {a.arg for a in (args.vararg, args.kwarg) if a is not None}
    loaded = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Name):
            (bound if isinstance(node.ctx, ast.Store) else loaded).add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node is not fn:
            bound.add(node.name)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            bound |= {(a.asname or a.name).split('.')[0] for a in node.names}
    return loaded - bound


class TestJobFunctions(unittest.TestCase):
    def test_no_job_function_captures_a_page(self):
        """A job function runs in a worker thread: it must not capture a page (``self``), whose Tk objects
        would then be read, and perhaps freed, in that thread."""
        jobs = _job_functions()
        self.assertGreater(len(jobs), 40)
        bad = ['%s:%d' % (f, line) for f, line, node in jobs if 'self' in _free_names(node)]
        self.assertEqual(bad, [], 'job functions that capture self (read what they need on the Tk thread first): '
                         + ', '.join(bad))

    def test_the_check_finds_a_capture(self):
        tree = ast.parse('def outer(self):\n'
                         '    def work(job):\n'
                         '        return self.value.get()\n'
                         '    self.app.run_job("x", work)\n')
        work = tree.body[0].body[0]
        self.assertIn('self', _free_names(work))


# =============================================================================================
CHILD = r'''
import gc, os, sys, tempfile, threading, time
import tkinter as tk
sys.path.insert(0, sys.argv[1])
tmp = tempfile.mkdtemp(prefix='vf_gui_threads_', dir=os.getcwd())    # inside the parent's temporary folder
os.environ['VOICEFORGE_WORK'] = os.path.join(tmp, 'work')
try:
    probe = tk.Tk()
except tk.TclError:
    sys.exit(77)
probe.destroy()
del probe
from voiceforge.gui.app import VoiceForgeApp
from voiceforge.gui.settings import Settings
from voiceforge.gui import tooltip, widgets


def make(scaling=None, sync=True):
    root = tk.Tk()
    if scaling:
        root.tk.call('tk', 'scaling', scaling)
    root.withdraw()
    app = VoiceForgeApp(root, theme='light', settings=Settings(path=os.path.join(tmp, 's.json')), probe=False,
                        testing=True, synchronous_jobs=sync)
    return root, app


# 1. like test_gui_effects / test_gui_sing: a window kept for a test class, several pages, both themes,
#    extreme mode; closed, then left to the collector
root, app = make()
for key in ('effects', 'sing', 'morph', 'adapt', 'designer', 'dictionary', 'manual'):
    app.show_page(key)
    root.update()
app.set_theme('dark')
root.update()
app.set_theme('light')
app.set_extreme(True, persist=False)
app.set_extreme(False, persist=False)
root.update()
app.quit(force=True)
del root, app

# 2. like test_gui_layout / the layout tests of other modules: windows at 100 % and 150 %, closed by a cleanup
for scaling in (None, 2.0):
    root, app = make(scaling)
    for key in ('home', 'library', 'units'):
        app.show_page(key)
    root.update()
    app.quit(force=True)
    del root, app

# 3. like test_gui_widgets / test_gui_manual: a bare root with tooltips, sliders, variables and images
root = tk.Tk()
root.withdraw()
for i in range(10):
    s = widgets.ParamSlider(root, 'Value %d' % i, 0.0, 1.0, 0.5, 0.01, '', 'A value.', ext=(-1.0, 2.0))
    s.pack()
    tooltip.tip(s, 'Slider %d' % i)
    img = tk.PhotoImage(master=root, width=4, height=4)
    s._img = img
    var = tk.StringVar(master=root, value=str(i))
    s._var = var
root.update()
root.destroy()
del root, s, img, var

# 4. like test_gui_morph's real morph: a threaded window; jobs that allocate like the morph, one cancelled
root, app = make(sync=False)
app.show_page('morph')
root.update()


def churn(job):
    keep = []
    for i in range(1500000):
        a = []
        a.append(a)
        if i % 3 == 0:
            keep.append((i, str(i)))
        if i % 50000 == 0:
            job.progress(i / 1500000.0, 'churning')
    return len(keep)


app.run_job('churn (cancelled)', churn)
t0 = time.time()
while time.time() - t0 < 60 and not any((j.fraction or 0) > 0.1 for j in app.jobs.active):
    root.update()
    time.sleep(0.02)
app.cancel_jobs()
assert app.jobs.wait(120, pump=root.update)
got = []
app.run_job('churn', churn, got.append)
assert app.jobs.wait(300, pump=root.update)
assert got == [500000], got
assert app.errors == [], app.errors
app.quit(force=True)
del root, app
gc.collect()
print('OK')
'''


class TestOneProcess(unittest.TestCase):
    def test_gui_patterns_then_threaded_jobs_in_one_process(self):
        env = dict(os.environ)
        env['PYTHONFAULTHANDLER'] = '1'
        env.pop('PYTHONWARNINGS', None)
        with tempfile.TemporaryDirectory(prefix='vf_gui_threads_run_') as cwd:
            p = subprocess.run([sys.executable, '-X', 'utf8', '-c', CHILD, REPO], cwd=cwd, env=env,
                               capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=900)
        if p.returncode == 77:
            self.skipTest('no display for Tk')
        out = p.stdout + p.stderr
        found = [e for e in TK_ERRORS if e in out]
        self.assertEqual(found, [], out[-4000:])
        self.assertEqual(p.returncode, 0, out[-4000:])
        self.assertIn('OK', p.stdout)


if __name__ == '__main__':
    unittest.main()
