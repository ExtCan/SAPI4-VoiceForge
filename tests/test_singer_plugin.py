"""Tests for the FL Studio plugin, VoiceForge Singer (``tools/singer``; round 4, item 6).

* Always: the plugin's tables (``settings.cpp``) against the singer's (the singing parameters of
  :data:`voiceforge.sing.render.PARAMS`, the vowels, the lookaheads, what happens when the words run out, the
  default voice); its version in ``ids.h``, ``singer.rc`` and the release list; the singer's session numbers
  (a block from before the newest ``hello`` is ignored, and still answered during an export).
* When the plugin is built (``tools/singer/build.cmd``, which needs the VST3 SDK; skipped otherwise):
  - ``schedule_test.exe``: random edits, reads, forgets and clears through the C++ schedule give the samples of
    ``voiceforge/singer/schedule.py``, and every edit is freed exactly once;
  - ``hosttest.exe`` (a small VST3 host): an export through the plugin is the same, sample for sample, as the
    Python model of the plugin (:class:`voiceforge.singer.client.PluginClient`), twice through; the state it
    saves loads again (settings and learned notes: the learned phrase sings from the first time through); a
    new sample rate and a reloaded project start a new singer session that sings on; in real time every block
    takes a small part of its time; a plugin scan does not start the singer; the window opens and takes typed
    lyrics;
  - ``validator.exe``: Steinberg's VST3 validator passes.

The tests that hear it sing need Microsoft Sam (he reads for the Wave Synth) and the pronunciation data; they
skip without them.
The plugin runs the singer with this Python (``VOICEFORGE_PYTHON``) and logs to a temporary file
(``VOICEFORGE_SINGER_LOG``). Lyrics are original filler lines.
Run: ``py -X utf8 -m unittest tests.test_singer_plugin -v``
"""
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import numpy as np

from voiceforge.sing import dsp as SD
from voiceforge.sing.melody import midi_to_hz
from voiceforge.singer import protocol as P
from voiceforge.singer.schedule import Edit, Schedule

from tests import needs_frontend_data, needs_stock_voices
from tests.test_singer import song

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SINGER = os.path.join(ROOT, 'tools', 'singer')
BUNDLE = os.path.join(SINGER, 'VoiceForge Singer.vst3')
DLL = os.path.join(BUNDLE, 'Contents', 'x86_64-win', 'VoiceForge Singer.vst3')
OBJ = os.path.join(SINGER, 'obj')
HOSTTEST = os.path.join(OBJ, 'hosttest.exe')
SCHEDULE_TEST = os.path.join(OBJ, 'schedule_test.exe')
VALIDATOR = os.path.join(OBJ, 'validator.exe')
BUILT = os.path.isfile(DLL) and os.path.isfile(HOSTTEST)
NOT_BUILT = 'the plugin is not built (tools/singer/build.cmd: see tools/singer/README.md)'
RATE = 48000
WORDS = 'old ma-chines can sing a-gain ev-ery note from start to end'
VOICE = 'wavesynth:Classic'
PARAMS = {'vibrato_cents': 20, 'vibrato_rate': 5.5, 'vibrato_delay': 0.2, 'glide': 0.03, 'transpose': 0,
          'consonant_scale': 1, 'smoothness': 50, 'volume': 1, 'a4': 440, 'vowel': 'AA1'}


def settings(**kw):
    """The settings as the plugin sends them to the singer (every parameter: Settings::toJson)."""
    s = {'voice': VOICE, 'lyrics': WORDS, 'latency': 'auto', 'run_out': 'repeat', 'params': dict(PARAMS)}
    s.update(kw)
    return s


def cents(audio, notes, tempo, rate, preroll=0.3):
    """Per note: cents between the sung pitch (median over the middle of the note) and the note; None = silent."""
    beat_s = 60.0 / tempo
    t, f0 = SD.f0_track(np.asarray(audio, np.float64), rate, fmin=50, fmax=800)
    out = []
    for x in notes:
        a = preroll + x.start * beat_s
        ln = min(x.length * beat_s, 1.0)
        sel = (t >= a + 0.35 * ln) & (t <= a + 0.8 * ln) & (f0 > 0)
        out.append(None if sel.sum() < 3 else float(1200 * np.log2(np.median(f0[sel]) / midi_to_hz(x.pitch))))
    return out


# =============================================================================================
# always: the tables, the version, the session numbers
# =============================================================================================
class TestTables(unittest.TestCase):

    def setUp(self):
        with open(os.path.join(SINGER, 'settings.cpp'), encoding='utf-8') as f:
            self.cpp = f.read()

    def test_params_match_the_singer(self):
        from voiceforge.sing.render import PARAMS as RP
        from voiceforge.singer.session import _NOT_PARAMS
        rows = re.findall(r'\{"(\w+)", L"[^"]*", ([-\d.]+), ([-\d.]+), ([-\d.]+), ([-\d.]+), L"[^"]*", (\d+),',
                          self.cpp)
        cpp = {k: tuple(float(v) for v in vals[:4]) for k, *vals in rows}
        py = {p['key']: p for p in RP if p['key'] not in _NOT_PARAMS and p['key'] != 'vowel'}
        self.assertEqual(sorted(cpp), sorted(py))
        for k, (lo, hi, default, step) in cpp.items():
            p = py[k]
            self.assertEqual((lo, hi), (float(p['min']), float(p['max'])), k)
            # transpose: the Sing page's 'auto' fits a tune into the voice; the singer takes FL Studio's notes as
            # they are (0)
            self.assertEqual(default, 0.0 if k == 'transpose' else float(p['default']), k)
            self.assertGreater(step, 0, k)
            self.assertAlmostEqual(round((hi - lo) / step), (hi - lo) / step, 6, k)   # whole slider steps
            self.assertAlmostEqual(round((default - lo) / step), (default - lo) / step, 6, k)

    def test_choices_match_the_singer(self):
        from voiceforge.gui.pages.sing import VOWELS
        from voiceforge.singer.lyrics import RUN_OUT
        from voiceforge.singer.session import LATENCIES
        from voiceforge.singer.voices import DEFAULT_VOICE
        self.assertEqual(re.findall(r'\{"([A-Z]+1)", L"', self.cpp), [v for v, _ in VOWELS])
        lat = re.search(r'kLatencies\[kLatencyCount\] = \{([^}]*)\}', self.cpp).group(1)
        self.assertEqual(tuple(float(x) for x in lat.split(',')), tuple(LATENCIES))
        runout = re.search(r'kRunOuts\[kRunOutCount\] = \{(.*?)\};', self.cpp, re.S).group(1)
        self.assertEqual(tuple(re.findall(r'\{"(\w+)", L"', runout)), tuple(RUN_OUT))
        self.assertEqual(re.search(r'kDefaultVoice = "([^"]+)"', self.cpp).group(1), DEFAULT_VOICE)

    def test_version_and_release(self):
        with open(os.path.join(SINGER, 'ids.h'), encoding='utf-8') as f:
            ids = f.read()
        with open(os.path.join(SINGER, 'singer.rc'), encoding='utf-8') as f:
            rc = f.read()
        v = re.search(r'#define VFS_VERSION "([\d.]+)"', ids).group(1)
        self.assertIn('VALUE "FileVersion", "%s"' % v, rc)
        self.assertIn('FILEVERSION %s,0' % v.replace('.', ','), rc)
        sys.path.insert(0, os.path.join(ROOT, 'tools'))
        try:
            import make_release
        finally:
            sys.path.pop(0)
        self.assertIn('tools/singer/VoiceForge Singer.vst3/Contents/x86_64-win/VoiceForge Singer.vst3',
                      [rel for rel, _ in make_release.BINARIES])
        with open(os.path.join(ROOT, '.gitignore'), encoding='utf-8') as f:
            self.assertIn('*.vst3', f.read().split())


class TestSessions(unittest.TestCase):
    """The plugin numbers its hellos; the singer ignores blocks from before the newest one."""

    def test_blocks_of_an_older_session(self):
        from voiceforge.singer.server import Server
        r1, w1 = os.pipe()
        r2, w2 = os.pipe()
        srv_in, to = os.fdopen(r1, 'rb', buffering=0), os.fdopen(w1, 'wb', buffering=0)
        frm, srv_out = os.fdopen(r2, 'rb', buffering=0), os.fdopen(w2, 'wb', buffering=0)
        server = Server(srv_in, srv_out, worker='none', warm=False)

        def run():
            try:
                server.run()
            finally:
                srv_out.close()
        th = threading.Thread(target=run, daemon=True)
        th.start()

        def send(h):
            to.write(P.encode(h))
            to.flush()

        def until(kind):
            while True:
                m = P.read_message(frm)
                self.assertIsNotNone(m, 'the singer stopped')
                if m[0]['type'] == kind:
                    return m[0]

        def block(session, t, playing=False, ppq=None, events=()):
            return {'type': 'block', 'session': session, 't': t, 'n': 512, 'playing': playing, 'ppq': ppq,
                    'tempo': 120.0, 'offline': True, 'events': list(events)}
        try:
            s = settings(latency=0.5)
            send({'type': 'hello', 'v': 1, 'rate': RATE, 'session': 1, 'settings': s, 'state': {}})
            self.assertEqual(until('ready')['session'], 1)
            send(block(1, 0))
            self.assertEqual(until('ack'), {'type': 'ack', 't': 0, 'session': 1})
            send(block(1, 512))
            until('ack')
            # a new session (a new sample rate, a project loaded): it counts from 0
            send({'type': 'hello', 'v': 1, 'rate': RATE, 'session': 2, 'settings': s, 'state': {}})
            self.assertEqual(until('ready')['session'], 2)
            # a block the plugin sent before it heard `ready`: answered, not sung, the clock not moved
            send(block(1, 20 * RATE, True, 0.0, [['on', 0, 60, 100]]))
            self.assertEqual(until('ack'), {'type': 'ack', 't': 20 * RATE, 'session': 1})
            self.assertLess(server.clock_t, RATE)
            self.assertLess(server.session.now, RATE)
            self.assertFalse(server.session.playing)
            # the new session's blocks are sung
            send(block(2, 0, True, 0.0, [['on', 0, 60, 100]]))
            self.assertEqual(until('ack')['session'], 2)
            self.assertTrue(server.session.playing)
            # the Python plugin (client.py) numbers nothing: no check
            send({'type': 'block', 't': 512, 'n': 512, 'playing': True, 'ppq': 512 / RATE * 2, 'tempo': 120.0,
                  'offline': True, 'events': []})
            self.assertEqual(until('ack'), {'type': 'ack', 't': 512})
            send({'type': 'bye'})
            th.join(30)
            self.assertFalse(th.is_alive())
        finally:
            for f in (to, frm):
                f.close()

    def test_status_names_the_range(self):
        from voiceforge.singer.session import Session
        st = Session(RATE, settings(), {}).status()
        self.assertRegex(st['range'], r'^[A-G]#?-?\d to [A-G]#?-?\d$')


# =============================================================================================
# the built plugin
# =============================================================================================
@unittest.skipUnless(os.path.isfile(SCHEDULE_TEST), NOT_BUILT)
class TestCppSchedule(unittest.TestCase):

    def test_random_operations(self):
        rng = np.random.default_rng(20261220)
        model = Schedule()
        ops = bytearray()
        reads = []
        T = 0
        for _ in range(3000):
            r = rng.random()
            if r < 0.35:
                n = int(rng.choice([0, rng.integers(1, 64), rng.integers(64, 6000)]))
                fade = int(rng.choice([0, rng.integers(1, 64), rng.integers(64, 3000)]))
                t0 = T + int(rng.integers(-3000, 8000))
                use_now = bool(rng.random() < 0.7)
                pcm = rng.uniform(-1, 1, n).astype(np.float32)
                model.apply(Edit(t0, fade, pcm), T if use_now else None)
                ops += b'A' + struct.pack('<qqqqB', t0, fade, n, T, use_now) + pcm.tobytes()
            elif r < 0.9:
                n = int(rng.integers(1, 1024))
                reads.append(model.read(T, n))
                ops += b'R' + struct.pack('<qq', T, n)
                model.forget(T + n)
                ops += b'F' + struct.pack('<q', T + n)
                T += n
            elif r < 0.97:
                t = T + int(rng.integers(0, 4000))
                model.clear(t)
                ops += b'C' + struct.pack('<q', t)
            else:                                     # a read of the future, then of the past (nothing left)
                for t in (T + 2000, max(0, T - 3000)):
                    reads.append(model.read(t, 700))
                    ops += b'R' + struct.pack('<qq', t, 700)
        d = tempfile.mkdtemp(prefix='vf-sched-')
        try:
            with open(os.path.join(d, 'ops.bin'), 'wb') as f:
                f.write(ops)
            out = subprocess.run([SCHEDULE_TEST, os.path.join(d, 'ops.bin'), os.path.join(d, 'out.f32')],
                                 capture_output=True, text=True, timeout=120)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            rep = json.loads(out.stdout)
            self.assertEqual((rep['bad_release'], rep['left'], rep['refused']), (0, 0, 0), rep)
            got = np.fromfile(os.path.join(d, 'out.f32'), np.float32)
        finally:
            shutil.rmtree(d, ignore_errors=True)
        want = np.concatenate(reads)
        self.assertEqual(len(got), len(want))
        self.assertGreater(float(np.abs(want).max()), 0.5)                # (the test plays something)
        self.assertLessEqual(float(np.abs(got - want).max()), 1e-6)


@unittest.skipUnless(BUILT, NOT_BUILT)
class TestPlugin(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix='vf-plugin-')
        cls.env = dict(os.environ, VOICEFORGE_PYTHON=sys.executable,
                       VOICEFORGE_SINGER_LOG=os.path.join(cls.dir, 'singer.log'))
        cls.env.pop('VOICEFORGE_HOME', None)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def host(self, name, job, timeout=600):
        """Play a job through the plugin; the report, with the passes' audio as ``audio``."""
        job = dict(job)
        base = os.path.join(self.dir, name)
        job.setdefault('out_raw', base + '.f32')
        path = base + '.json'
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(job, f)
        r = subprocess.run([HOSTTEST, BUNDLE, path], capture_output=True, text=True, timeout=timeout, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rep = json.loads(r.stdout)
        self.assertTrue(rep['ok'], rep)
        rep['audio'] = []
        for k in range(int(job.get('passes', 1)) if job.get('mode', 'offline') != 'none' else 0):
            p = job['out_raw'] if k == 0 else '%s.%d.f32' % (job['out_raw'][:-4], k + 1)
            rep['audio'].append(np.fromfile(p, np.float32))
        return rep

    def assertPassSung(self, rep, k, notes, tempo, rate=RATE, missing=0):
        """Pass ``k`` of a report sang each note in tune (the singer's status and log in the message when not)."""
        c = cents(rep['audio'][k], notes, tempo, rate)
        bad = [(i, x) for i, x in enumerate(c) if x is None or abs(x) > 30]
        if len(bad) > missing:
            try:
                with open(os.path.join(self.dir, 'singer.log'), encoding='utf-8', errors='replace') as f:
                    log = f.read()[-3000:]
            except OSError:
                log = ''
            self.fail('pass %d: notes off pitch or silent: %s\nstatus: %s\nlog: %s'
                      % (k + 1, bad, rep['state'].get('status'), log))
        self.assertLess(float(np.max(np.abs(rep['audio'][k]))), 1.0)

    def song_job(self, notes, tempo, **kw):
        job = {'rate': RATE, 'block': 512, 'mode': 'offline', 'settings': settings(), 'tempo': tempo,
               'notes': [[x.start, x.length, x.pitch, x.velocity] for x in notes], 'passes': 1}
        job.update(kw)
        return job

    @needs_frontend_data
    @needs_stock_voices
    def test_export_matches_the_python_plugin(self):
        from voiceforge.singer.client import PluginClient
        notes, tempo = song(6)
        # (a set lookahead: 'auto' measures this computer, and the two singers could measure it differently)
        s = settings(latency=0.75)
        rep = self.host('export', self.song_job(notes, tempo, passes=2, settings=s,
                                                state_out=os.path.join(self.dir, 'state')))
        self.assertEqual(rep['class'], 'VoiceForge Singer')
        self.assertEqual(rep['categories'], 'Instrument|Synth')
        st = rep['state']
        self.assertEqual(st['status']['singer'], 'ready')
        self.assertEqual(st['status']['errors'], [])
        self.assertEqual(st['status']['dropped'], 0)
        self.assertEqual(st['settings'], s)
        self.assertEqual(len(st['learned']['score']['notes']), len(notes))
        self.assertGreaterEqual(rep['dirty'], 1)                       # learned notes: the project changed
        self.assertLess(rep['terminate_ms'], 3000)
        for k in range(2):
            self.assertPassSung(rep, k, notes, tempo)
        c = PluginClient(RATE, settings=s, worker='process',
                         log_path=os.path.join(self.dir, 'client.log'))
        try:
            outs = c.play(notes, tempo, passes=2, offline=True)
        finally:
            c.close()
        for k in range(2):
            a, b = rep['audio'][k], outs[k].astype(np.float32)
            self.assertEqual(len(a), len(b))
            self.assertLessEqual(float(np.abs(a - b).max()), 1e-6, 'pass %d' % (k + 1))
        # the saved project, loaded: the learned phrase sings from the first time through (as the second did)
        with open(os.path.join(self.dir, 'state'), 'rb') as f:
            blob = f.read()
        self.assertEqual(blob[:4], b'VFSG')
        rep2 = self.host('reloaded', self.song_job(notes, tempo, settings=s, state_in=os.path.join(self.dir, 'state')))
        self.assertEqual(rep2['state']['settings'], s)
        a, b = rep2['audio'][0], rep['audio'][1]
        n = min(len(a), len(b))
        self.assertLessEqual(float(np.abs(a[:n] - b[:n]).max()), 1e-6)

    @needs_frontend_data
    @needs_stock_voices
    def test_new_sample_rate_and_reloaded_project(self):
        notes, tempo = song(5)
        rep = self.host('rate', self.song_job(notes, tempo, passes=2, rate2=44100))
        self.assertEqual(rep['state']['status']['session'], 2)
        self.assertPassSung(rep, 0, notes, tempo)
        self.assertPassSung(rep, 1, notes, tempo, rate=44100)          # the second pass at 44.1 kHz
        rep = self.host('reload', self.song_job(notes, tempo, passes=2, reload=True))
        self.assertEqual(rep['state']['status']['session'], 2)
        for k in range(2):
            self.assertPassSung(rep, k, notes, tempo)

    @needs_frontend_data
    @needs_stock_voices
    def test_real_time(self):
        notes, tempo = song(5)
        rep = self.host('realtime', self.song_job(notes, tempo, mode='realtime', passes=2, wait_ready=120))
        self.assertGreater(rep['ready_ms'], 0)
        budget = 1000.0 * 512 / RATE
        # the audio thread never waits: a block takes a small part of its time (a busy computer may hold up one
        # or two now and then, as it holds up any program)
        self.assertLess(rep['mean_process_ms'], budget / 20, rep)
        self.assertLessEqual(rep['slow_blocks'], 2, rep)
        self.assertEqual(rep['state']['status']['dropped'], 0)
        for k in range(2):
            self.assertPassSung(rep, k, notes, tempo, missing=1)
        # a lookahead the singer changed reaches the host (and the host's restart is survived)
        if len(set(rep['latencies'])) > 1:
            self.assertGreaterEqual(rep['latency_restarts'], 1)

    def test_scan_does_not_start_the_singer(self):
        log = os.path.join(self.dir, 'scan.log')
        env = dict(self.env, VOICEFORGE_SINGER_LOG=log)
        path = os.path.join(self.dir, 'scan.json')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'mode': 'none', 'settings': settings()}, f)
        t = time.monotonic()
        r = subprocess.run([HOSTTEST, BUNDLE, path], capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertLess(time.monotonic() - t, 5.0)
        # (the host reads the state while the plugin is on: the singer would start a second later)
        self.assertIn(json.loads(r.stdout)['state']['status']['singer'], ('waiting', 'off'))
        self.assertFalse(os.path.exists(log))                          # no singer, so no log

    def test_window(self):
        typed = 'new words for the song'
        rep = self.host('window', {'mode': 'realtime', 'notes': [], 'passes': 0, 'wait_ready': 60,
                                   'settings': settings(), 'editor_ms': 1500, 'editor_lyrics': typed,
                                   'editor_png': os.path.join(self.dir, 'window.bmp')})
        ed = rep['editor']
        self.assertTrue(ed['attached'])
        self.assertGreater(ed['width'], 400)
        self.assertGreater(ed['height'], 400)
        self.assertEqual(rep['state']['settings']['lyrics'], typed)
        with open(os.path.join(self.dir, 'window.bmp'), 'rb') as f:
            bmp = f.read()
        self.assertEqual(bmp[:2], b'BM')
        px = np.frombuffer(bmp[54:], np.uint8)
        self.assertGreater(len(np.unique(px)), 8)                     # something was drawn

    @unittest.skipUnless(os.path.isfile(VALIDATOR), NOT_BUILT)
    def test_validator(self):
        r = subprocess.run([VALIDATOR, BUNDLE], capture_output=True, text=True, timeout=600, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-2000:])
        self.assertRegex(r.stdout, r'Result: \d+ tests passed, 0 tests failed')


if __name__ == '__main__':
    unittest.main()
