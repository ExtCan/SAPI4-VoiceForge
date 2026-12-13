"""The Wave Synth live in MS Agent (ROADMAP E.7): FantasiaX.dll speaks a Wave Synth voice from the phones its
Microsoft reader makes (tools/fantasiax/wshook.cpp), and sounds exactly as the Wave Synth page does.

Without any engine:

* how the hook picks the reader's phones of each line (tools/fantasiax/test/wshook_test.exe, built by
  build_probe.cmd): a line after a stop (whose leftover phones add up to the next line's length too),
  lines of the same length from two engines, phones of no length, bookmarks that do not fit, Flush;
* Wave Synth voices in the Fantasia X configuration (voiceforge.fantasiax): the chain and its checks, the
  reader, names and TTSModeIDs, the install plan's warnings, agent_problem, the add-wavesynth command;
* the pitch MS Agent asks for (native.live_pitch; ws_set_pitch through native.NativeVoice.pitch).

With FantasiaX.dll (``%FANTASIAX_DLL%`` or tools/fantasiax/FantasiaX.dll, built with the Wave Synth),
fxprobe.exe and Microsoft Sam, Mary and Mike installed (else skipped): every line against numpy's Wave Synth
speaking the reader's own phones of the same text (native.live_render), with the tolerance of
tests/test_wavesynth_native.py. Three lines on one central (MS Agent keeps one per character) with their
events at the mapped places; AudioReset in the middle of a line at several moments; MS Agent's call
sequence with its speed and pitch; pitch tags across lines; the preview through sapi4render.
"""
import json
import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
from unittest import mock

import numpy as np

from voiceforge import fantasiax as fxx, paths
from voiceforge import wavesynth as W
from voiceforge.errors import ValidationError
from voiceforge.wavesynth import native
from voiceforge.wavesynth.line import PhoneLine

from tests.test_wavesynth_native import FAST, NativeBase, hello

PROBE = os.path.join(paths.TOOLS_DIR, 'fantasiax', 'test', 'fxprobe.exe')
HOOK_TEST = os.path.join(paths.TOOLS_DIR, 'fantasiax', 'test', 'wshook_test.exe')
SAM = fxx.stock_base('sam')['mode_guid']


def _settings(preset, reader='sam'):
    return W.to_engine(W.validate(dict(W.preset(preset), reader=reader)))


# =============================================================================================
# the hook's choice of phones (no engine)
# =============================================================================================
@unittest.skipUnless(os.path.isfile(HOOK_TEST), 'wshook_test.exe is not built (tools/fantasiax/test/build_probe.cmd)')
class TestHookChoice(unittest.TestCase):
    def test_choices(self):
        r = subprocess.run([HOOK_TEST], capture_output=True, timeout=120)
        out = r.stdout.decode('utf-8', 'replace')
        self.assertEqual(r.returncode, 0, out)
        self.assertIn('all passed', out)
        self.assertNotIn('FAIL', out)
        self.assertGreaterEqual(out.count('ok  '), 20, out)


# =============================================================================================
# Wave Synth voices in the Fantasia X configuration
# =============================================================================================
def _pe(path, stamp, size):
    """A file with just enough of a PE header for fantasiax._pe_build."""
    head = bytearray(512)
    head[:2] = b'MZ'
    head[0x3C:0x40] = struct.pack('<I', 0x80)
    head[0x80:0x84] = b'PE\0\0'
    head[0x88:0x8C] = struct.pack('<I', stamp)
    head[0x80 + 24 + 56:0x80 + 24 + 60] = struct.pack('<I', size)
    with open(path, 'wb') as f:
        f.write(bytes(head))
    return path


class TestConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_add_wavesynth(self):
        cfg = fxx.FantasiaXConfig()
        m = cfg.add_wavesynth(W.preset('Robot'), 'Robot')
        self.assertEqual(m.name, 'Wave Synth: Robot (Sam)')
        self.assertEqual(m.mode_guid, fxx.mode_guid_for(SAM, m.name))         # the same TTSModeID everywhere
        self.assertEqual((m.base.kind, m.base.mode_guid), ('msttssyn', SAM))
        self.assertEqual(m.gender, 2)
        self.assertIn('read by Sam', m.description)
        e = m.chain[0]
        self.assertEqual((len(m.chain), e['effect'], e['seed']), (1, fxx.WAVESYNTH_EFFECT, W.SEED))
        self.assertEqual(e['voice'], W.validate(W.preset('Robot')))
        self.assertEqual(e['settings'], json.loads(json.dumps(W.to_engine(W.preset('Robot')))))
        mary = cfg.add_wavesynth(dict(W.preset('Smooth'), reader='mary'), 'Smooth')
        self.assertEqual((mary.name, mary.base.mode_guid, mary.gender), ('Wave Synth: Smooth (Mary)',
                                                                         fxx.stock_base('mary')['mode_guid'], 1))
        own = cfg.add_wavesynth(dict(W.preset('Chip'), reader='mike'), name='My chip')
        self.assertEqual(own.name, 'My chip')
        self.assertEqual(cfg.add_wavesynth(None).name, 'Wave Synth: My voice (Sam)')
        with self.assertRaises(ValidationError):                       # the same name twice
            cfg.add_wavesynth(W.preset('Robot'), 'Robot')
        self.assertEqual(cfg.problems(), [])

    def test_chain_round_trip(self):
        cfg = fxx.FantasiaXConfig()
        m = cfg.add_wavesynth(W.preset('Vocoder'), 'Vocoder')
        p = fxx.save_config(cfg, os.path.join(self.tmp, 'FantasiaX.json'))
        back = fxx.load_config(p)
        self.assertEqual(back.mode(m.mode_guid).to_dict(), m.to_dict())
        self.assertEqual(fxx.normalize_chain(back.mode(m.mode_guid).chain), fxx.normalize_chain(m.chain))
        stale = json.loads(json.dumps(m.chain))
        stale[0]['settings']['pitch'] = 300.0                          # engine settings made from the voice again
        self.assertEqual(fxx.normalize_chain(stale)[0]['settings']['pitch'], W.preset('Vocoder')['pitch'])
        only = [{'effect': 'wavesynth', 'settings': {'pitch': 120.0}}]
        self.assertEqual(fxx.normalize_chain(only), only)
        self.assertEqual(fxx.chain_problems(only), [])

    def test_chain_checks(self):
        ws = fxx.wavesynth_chain(W.preset('Classic'))
        self.assertTrue(fxx.is_wavesynth(ws))
        self.assertFalse(fxx.is_wavesynth([{'effect': 'gain', 'db': 1}]))
        self.assertEqual(fxx.chain_problems(ws), [])
        self.assertEqual(fxx.chain_latency(ws, 22050), 0)
        self.assertFalse(fxx.needs_kit(ws))
        self.assertTrue(fxx._uses_fxdsp(ws))
        for chain, want in (
                (ws + [{'effect': 'gain', 'db': 1}], 'only effect'),
                ([dict(ws[0], wobble=1)], "no parameter 'wobble'"),
                ([dict(ws[0], voice='Robot')], 'must be the settings'),
                ([dict(ws[0], voice={'pitch': 'high'})], 'wavesynth voice'),
                ([dict(ws[0], settings=[1])], '"settings" must be an object'),
                ([dict(ws[0], seed=-1)], '"seed"'),
                ([dict(ws[0], seed=True)], '"seed"'),
                ([{'effect': 'wavesynth'}], 'needs the Wave Synth voice')):
            probs = fxx.chain_problems(chain)
            self.assertTrue(any(want in p for p in probs), (chain, probs))
        with self.assertRaises(ValidationError):
            fxx.wavesynth_chain(None, seed=2 ** 32)
        cfg = fxx.FantasiaXConfig()
        with self.assertRaises(ValidationError) as cm:                  # TruVoice cannot read for it
            cfg.add_mode('truvoice_m1', chain=ws, name='Wave TruVoice')
        self.assertIn('Microsoft voice', str(cm.exception))

    def test_reader_build(self):
        good = _pe(os.path.join(self.tmp, 'good.dll'), *fxx.WAVESYNTH_READER_BUILD)
        other = _pe(os.path.join(self.tmp, 'other.dll'), 0x12345678, 0xD2000)
        text = os.path.join(self.tmp, 'text.dll')
        with open(text, 'wb') as f:
            f.write(b'not a PE file')
        base = fxx.BaseVoice('msttssyn', SAM)
        with mock.patch.object(fxx, '_registered', return_value=good):
            self.assertEqual(fxx.wavesynth_reader_problem(base), '')
        with mock.patch.object(fxx, '_registered', return_value=other):
            self.assertIn('not the build of msttssyn.dll', fxx.wavesynth_reader_problem(base))
        with mock.patch.object(fxx, '_registered', return_value=text):
            self.assertEqual(fxx.wavesynth_reader_problem(base), '')      # cannot be told: no complaint
        with mock.patch.object(fxx, '_registered', return_value=os.path.join(self.tmp, 'gone.dll')):
            self.assertIn('missing', fxx.wavesynth_reader_problem(base))
        with mock.patch.object(fxx, '_registered', return_value=None):
            self.assertEqual(fxx.wavesynth_reader_problem(base), '')
        self.assertIn('Microsoft voice', fxx.wavesynth_reader_problem(fxx.BaseVoice('truvoice', SAM)))
        private = fxx.BaseVoice('msttssyn', SAM, dll='other.dll')       # a private copy next to the config
        self.assertIn('not the build', fxx.wavesynth_reader_problem(private, self.tmp))

    def test_install_plan_warnings(self):
        cfg = fxx.FantasiaXConfig()
        cfg.add_wavesynth(W.preset('Robot'), 'Robot')
        old = os.path.join(self.tmp, 'old', 'FantasiaX.dll')
        new = os.path.join(self.tmp, 'new', 'FantasiaX.dll')
        for p, marker in ((old, b'builtin+fxdsp\0'), (new, b'builtin+fxdsp+wavesynth\0')):
            os.makedirs(os.path.dirname(p))
            with open(p, 'wb') as f:
                f.write(b'MZ fake FantasiaX-backends: ' + marker)
        other = _pe(os.path.join(self.tmp, 'msttssyn.dll'), 0x12345678, 0xD2000)
        with mock.patch.object(paths, 'install_state_dir', return_value=os.path.join(self.tmp, 'state')), \
                mock.patch.object(fxx, '_registered', return_value=None):
            self.assertFalse(fxx.dll_info(old)['wavesynth'])
            self.assertTrue(fxx.dll_info(new)['wavesynth'] and fxx.dll_info(new)['fxdsp'])
            plan = fxx.plan_install(cfg, target_dir=os.path.join(self.tmp, 't'), dll=old)
            self.assertTrue(any('older than the Wave Synth' in w for w in plan.warnings), plan.warnings)
            plan = fxx.plan_install(cfg, target_dir=os.path.join(self.tmp, 't'), dll=new)
            self.assertFalse(any('Wave Synth' in w for w in plan.warnings), plan.warnings)
            self.assertEqual(plan.errors, [])
            data = json.loads(plan.config_text)
            self.assertEqual(data['modes'][0]['chain'], fxx.normalize_chain(cfg.modes[0].chain))
        with mock.patch.object(paths, 'install_state_dir', return_value=os.path.join(self.tmp, 'state')), \
                mock.patch.object(fxx, '_registered', return_value=other):
            plan = fxx.plan_install(cfg, target_dir=os.path.join(self.tmp, 't'), dll=new)
            self.assertTrue(any('not the build of msttssyn.dll' in w for w in plan.warnings), plan.warnings)

    def test_agent_problem(self):
        cfg = fxx.FantasiaXConfig()
        m = cfg.add_wavesynth(W.preset('Robot'), 'Robot')
        d = os.path.join(self.tmp, 'inst')
        os.makedirs(d)
        dll = os.path.join(d, 'FantasiaX.dll')
        fxx.save_config(cfg, os.path.join(d, 'FantasiaX.json'))
        inst = {'dll': dll, 'config': os.path.join(d, 'FantasiaX.json'), 'engine_value': fxx.CLSID}
        changed = fxx.FantasiaXMode.from_dict(dict(m.to_dict(), chain=fxx.wavesynth_chain(dict(W.preset('Robot'),
                                                                                                pitch=150.0))))
        with mock.patch.object(fxx, 'installed', return_value=inst):
            with open(dll, 'wb') as f:
                f.write(b'MZ fake FantasiaX-backends: builtin+fxdsp\0')
            self.assertIn('older than the Wave Synth', fxx.agent_problem(m))
            with open(dll, 'wb') as f:
                f.write(b'MZ fake FantasiaX-backends: builtin+fxdsp+wavesynth\0')
            self.assertEqual(fxx.agent_problem(m), '')
            self.assertEqual(fxx.agent_problem(m.mode_guid), '')
            self.assertIn('older settings', fxx.agent_problem(changed))

    def test_command_line(self):
        cfgp = os.path.join(self.tmp, 'FantasiaX.json')
        wsv = os.path.join(self.tmp, 'mine.wsv')
        W.save_voice(wsv, dict(W.preset('Toy'), reader='mary'), 'Mine')
        with mock.patch('logging.basicConfig'), mock.patch('sys.stdout'):
            self.assertEqual(fxx.main(['add-wavesynth', 'old timer', '--config', cfgp]), 0)
            self.assertEqual(fxx.main(['add-wavesynth', wsv, '--config', cfgp, '--name', 'Toy box']), 0)
            with self.assertLogs('voiceforge.fantasiax', 'ERROR') as cm:
                self.assertEqual(fxx.main(['add-wavesynth', 'no such voice', '--config', cfgp]), 1)
                self.assertEqual(fxx.main(['add-wavesynth', 'Old timer', '--config', cfgp]), 1)    # already there
            self.assertIn('neither a Wave Synth preset', cm.output[0])
            self.assertIn('already used', cm.output[1])
        cfg = fxx.load_config(cfgp)
        self.assertEqual([m.name for m in cfg.modes], ['Wave Synth: Old timer (Sam)', 'Toy box'])
        self.assertEqual(cfg.modes[1].base.mode_guid, fxx.stock_base('mary')['mode_guid'])
        self.assertEqual(cfg.modes[1].chain[0]['voice'], W.validate(dict(W.preset('Toy'), reader='mary')))
        # the same in "voiceforge fantasiax"
        from tests.test_cli import run
        rc, out, err = run('fantasiax', 'add-wavesynth', 'ROBOT', '--config', cfgp)
        self.assertEqual(rc, 0, err)
        self.assertIn('added Wave Synth: Robot (Sam) (TTSModeID {', out)
        self.assertIn('Install-FantasiaX.ps1', out)
        rc, out, err = run('fantasiax', 'add-wavesynth', wsv, '--config', cfgp, '--name', 'Toy two', '--json')
        self.assertEqual((rc, json.loads(out)['name']), (0, 'Toy two'))
        rc, out, err = run('fantasiax', 'add-wavesynth', 'Robot', '--config', cfgp)
        self.assertNotEqual(rc, 0)
        self.assertIn('already used', err)
        self.assertEqual(len(fxx.load_config(cfgp).modes), 4)


# =============================================================================================
# the pitch MS Agent asks for
# =============================================================================================
class TestLivePitch(unittest.TestCase):
    def test_rule(self):
        self.assertEqual(native.live_pitch(105.0, 1.0), 105.0)
        self.assertEqual(native.live_pitch(100.0, 1.5), 150.0)
        self.assertEqual(native.live_pitch(100.0, 0.2), 40.0)          # the page's range
        self.assertEqual(native.live_pitch(200.0, 3.0), 400.0)
        self.assertEqual(native.live_pitch(30.0, 0.5), 30.0)           # a voice below the range stays where it is
        self.assertEqual(native.live_pitch(30.0, 2.0), 60.0)
        self.assertEqual(native.live_pitch(450.0, 1.2), 450.0)
        self.assertEqual(native.live_pitch(450.0, 0.5), 225.0)
        self.assertEqual(native.live_pitch(105.0, 0.0), 105.0)
        self.assertEqual(native.live_pitch(105.0, -2.0), 105.0)
        self.assertEqual(native.PITCH_RANGE, (W.PARAM['pitch'].lo, W.PARAM['pitch'].hi))
        self.assertEqual(sorted(native.READER_PITCH), sorted(k for k, _ in W.READERS))


    def test_tags(self):
        T = native.tag_pitch
        self.assertEqual(T('No tags at all.', 100.0), (100.0, 100.0))
        self.assertEqual(T('Still on.', 100.0, 150.0), (150.0, 150.0))              # an earlier tag lasts
        self.assertEqual(T(r'\Pit=150\Hello.', 100.0), (150.0, 150.0))
        self.assertEqual(T(r'  \pit = 80 \ \Mrk=2\ Spaced and small.', 113.0), (80.0, 80.0))
        self.assertEqual(T(r'\Pit=60\ \Pit=200\Last one counts.', 100.0), (200.0, 200.0))
        self.assertEqual(T(r'\Rst\Own pitch.', 169.0, 250.0), (169.0, 169.0))
        self.assertEqual(T('Ends high.\\Pit=200\\', 100.0), (100.0, 200.0))          # for the next line
        self.assertEqual(T(r'\Pit=0\ \Pit=abc\ \Pit=70000\Ignored.', 100.0), (100.0, 100.0))
        self.assertEqual(T('\\Pit=1e2\\x \\Pit=150.5\\', 90.0), (100.0, 150.5))
        self.assertEqual(T(r'Not a tag \Pit=150 at all', 100.0), (100.0, 100.0))
        self.assertEqual(T('\\Pit=150\\', 100.0), (150.0, 150.0))                  # nothing spoken
        # changed in the middle: in between, by the spoken characters, on a log scale, to 1/1000 Hz
        self.assertEqual(T(r'Abcd \Pit=400\ efgh', 100.0), (200.0, 400.0))
        line, now = T('\\Pit=150\\Hi! \\Pit=70\\' + 'x' * 97, 100.0)
        self.assertEqual((line, now), (round(math.exp((3 * math.log(150) + 97 * math.log(70)) / 100), 3), 70.0))
        self.assertEqual(native.line_pitch_ratio(r'\Pit=150\Hi', 'sam'), 1.5)
        self.assertEqual(native.line_pitch_ratio(r'\Pit=169\Hi', 'Mary'), 1.0)
        self.assertEqual(native.line_pitch_ratio(r'\Pit=150\Hi', 'voices/mine.vce'), 1.0)
        self.assertEqual(native.line_pitch_ratio('Hi', 'mike'), 1.0)

    def test_page_follows_tags(self):
        """The Wave Synth page (wavesynth.render) moves the voice's pitch as MS Agent does."""
        line = hello()
        tagged = hello(text=r'\Pit=150\Hello')
        tagged.reader = 'sam'
        v = W.preset('Classic')
        a, _ = W.render(tagged, v)
        b, _ = W.render(line, dict(v, pitch=v['pitch'] * 1.5))
        self.assertTrue(np.array_equal(a, b))
        plain = hello(text='Hello')
        plain.reader = 'sam'
        self.assertTrue(np.array_equal(W.render(plain, v)[0], W.render(line, v)[0]))


class TestNativePitch(NativeBase):
    def test_set_pitch(self):
        st = _settings('Classic')
        line = hello()
        with native.NativeVoice(st) as v:
            self.assertEqual(v.pitch, st['pitch'])
            for hz in (73.5, 157.5, 400.0, st['pitch']):
                v.pitch = hz
                self.assertEqual(v.pitch, hz)
                self.same(native.live_render(line, dict(st, pitch=hz)), v.render_line(line, native.LIVE_RATE),
                          'pitch %g' % hz)
            for bad in (0.0, -5.0, float('nan')):
                with self.assertRaises(ValidationError):
                    v.pitch = bad
            self.assertEqual(v.pitch, st['pitch'])


# =============================================================================================
# live, with the engines
# =============================================================================================
def _live_problem() -> str:
    if os.name != 'nt':
        return 'needs Windows'
    dll = fxx.dll_path(build=False)
    if not dll:
        return 'FantasiaX.dll is not built (tools/fantasiax/build.cmd)'
    if not fxx.dll_info(dll)['wavesynth']:
        return '%s has no Wave Synth (rebuild it with tools/fantasiax/build.cmd)' % dll
    if not os.path.isfile(PROBE):
        return 'fxprobe.exe is not built (tools/fantasiax/test/build_probe.cmd)'
    if not fxx._registered(fxx.MS_ENGINE_CLSID):
        return 'Microsoft Sam, Mary and Mike are not installed'
    why = fxx.wavesynth_reader_problem()
    if why:
        return why
    from voiceforge.engines import sapi4
    if not sapi4.available():
        return 'sapi4render.exe is not built'
    return ''


_WHY_NOT_LIVE = _live_problem()


@unittest.skipIf(_WHY_NOT_LIVE, _WHY_NOT_LIVE or 'live')
class TestLive(NativeBase):
    TEXTS = ['Hello there, how are you?', r'I am fine. \Mrk=3\ Thank you, really.', 'Goodbye!']

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.dll = fxx.dll_path(build=False)
        cls.ms = fxx._registered(fxx.MS_ENGINE_CLSID)

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = fxx.FantasiaXConfig()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------------ helpers
    def mode(self, preset, reader='sam'):
        m = self.cfg.add_wavesynth(dict(W.preset(preset), reader=reader), preset)
        path = os.path.join(self.tmp, 'FantasiaX.json')
        fxx.save_config(self.cfg, path)
        return m, path

    def files(self, texts):
        out = []
        for i, t in enumerate(texts):
            out.append(os.path.join(self.tmp, 't%d.txt' % i))
            with open(out[-1], 'w', encoding='utf-8') as f:
                f.write(t)
        return out

    def speak(self, dll, clsid, voice, files, tag, cfg=None, log=None, reset=0, reset_ms=-1):
        args = [PROBE, 'speak', '--engine-dll', dll, '--engine-clsid', clsid, '--voice', voice,
                '--out', os.path.join(self.tmp, tag)]
        for f in files:
            args += ['--text-file', f]
        if reset:
            args += ['--reset-after', str(reset)]
        if reset_ms >= 0:
            args += ['--reset-after-ms', str(reset_ms)]
        env = dict(os.environ)
        if cfg:
            env['FANTASIAX_CONFIG'] = cfg
        if log:
            env['FANTASIAX_LOG'] = log
        r = subprocess.run(args, capture_output=True, env=env, timeout=300)
        self.assertEqual(r.returncode, 0, r.stderr.decode('utf-8', 'replace'))
        out = json.loads(r.stdout.decode('utf-8'))
        out['pcm'] = [np.fromfile(os.path.join(self.tmp, '%s%d.pcm' % (tag, i)), '<i2') for i in range(len(files))]
        return out

    def twin(self, reader, text, settings, ratio=1.0, **kw):
        """numpy's Wave Synth of the reader's own phones of ``text`` (its own render, ``kw`` for its speed and
        pitch), the voice's pitch moved by ``ratio``; and the C voice that made the same (for map_pos)"""
        from voiceforge.engines import sapi4
        from voiceforge.perform.timeline import Phone, Timeline
        sd = sapi4.render(text, voice=fxx.stock_base(reader)['mode_guid'], dump_segments=True, **kw).segments
        self.assertTrue(sd.consistent, text)
        nout = [int(s.out_samples) for s in sd.segments]
        phones = [Phone(s.name, int(s.unit), float(s.dur), list(s.t), [int(x) for x in s.f0], list(s.amp))
                  for s in sd.segments]
        line = PhoneLine.from_timeline(Timeline(None, phones, [], '', 22050, lengths=nout))
        hz = native.live_pitch(settings['pitch'], ratio)
        want = native.live_render(line, dict(settings, pitch=hz))
        nv = native.NativeVoice(settings)
        self.addCleanup(nv.close)
        nv.pitch = hz
        self.check(want, nv.render_segments(b''.join(s.raw for s in sd.segments), nout, 22050, 22050), settings,
                   'the C voice on %r' % text)
        return want, nv

    def check(self, want, got, settings, label):
        voc = settings.get('mode') == 'vocoder'
        self.same(want, got, label, bool(settings.get('glitch')), 2 if voc else 1, 0.05 if voc else 0.001)

    def lines_of_log(self, log):
        with open(log, encoding='utf-8', errors='replace') as f:
            text = f.read()
        got = re.findall(r"(\d+) line\(s\) spoken by the Wave Synth, (\d+) with the reader's own voice", text)
        return [(int(a), int(b)) for a, b in got], text

    # ------------------------------------------------------------------ tests
    def test_lines_on_one_central(self):
        """Three lines on one central, as MS Agent speaks a character's lines: each is the page's sound, and
        every word, mouth and bookmark event is where the line's sound has it."""
        files = self.files(self.TEXTS)
        voices = [('Classic', 'sam'), ('Vocoder', 'mary')] if not FAST else [('Classic', 'sam')]
        for preset, reader in voices:
            m, cfg = self.mode(preset, reader)
            st = m.chain[0]['settings']
            log = os.path.join(self.tmp, 'fx_%s.log' % reader)
            base = self.speak(self.ms, fxx.MS_ENGINE_CLSID, fxx.stock_base(reader)['mode_guid'], files, 'b' + reader)
            live = self.speak(self.dll, fxx.CLSID, m.mode_guid, files, 'f' + reader, cfg=cfg, log=log)
            self.assertEqual(live['status'], ['done'] * 3)
            models = []
            for i, t in enumerate(self.TEXTS):
                want, nv = self.twin(reader, t, st)
                models.append(nv)
                self.check(want, live['pcm'][i], st, '%s line %d' % (preset, i))
            self.events_in_place(base, live, models, preset)
            self.assertEqual(self.lines_of_log(log)[0], [(3, 0)])

    def events_in_place(self, base, live, models, label):
        posk = ('Visual', 'WordPosition', 'BookMark')
        for i in range(len(base['pcm'])):
            db = 2 * sum(len(q) for q in base['pcm'][:i])
            wb = 2 * sum(len(q) for q in live['pcm'][:i])
            want = []
            for e in base['events']:
                if e[0] != i or e[2] not in posk or e[1] == 'app':
                    continue
                p = (e[3] - db) // 2
                if e[3] >= 0 and p >= len(base['pcm'][i]):              # at the very end: the end of the output
                    want.append((e[1], e[2], wb + 2 * len(live['pcm'][i]), e[5]))
                else:
                    want.append((e[1], e[2], wb + 2 * models[i].map_pos(p) if e[3] >= 0 else e[3], e[5]))
            got = [(e[1], e[2], e[3], e[5]) for e in live['events'] if e[0] == i and e[2] in posk and e[1] != 'app']
            self.assertEqual(got, want, '%s line %d' % (label, i))
            self.assertTrue(got)

    def test_stop_in_the_middle_of_a_line(self):
        """AudioReset while the first line is being made or played (the reader finishes that line in the
        background): the next lines are still the page's sound, none falls back to the reader's voice."""
        texts = ['This is a long first line, so that the stop comes while the reader is still busy with it, '
                 'somewhere in the middle of all these words.', 'Then the second line.', 'And the third one!']
        files = self.files(texts)
        m, cfg = self.mode('Robot')
        st = m.chain[0]['settings']
        wants = [self.twin('sam', t, st)[0] for t in texts[1:]]
        for ms in ((0, 15, 60, 200) if not FAST else (0, 60)):
            log = os.path.join(self.tmp, 'fx_%d.log' % ms)
            r = self.speak(self.dll, fxx.CLSID, m.mode_guid, files, 'r%d_' % ms, cfg=cfg, log=log, reset_ms=ms)
            self.assertEqual(r['status'][1:], ['done', 'done'], ms)
            for i in (1, 2):
                self.check(wants[i - 1], r['pcm'][i], st, 'line %d after a stop at %d ms' % (i, ms))
            counts, text = self.lines_of_log(log)
            self.assertEqual(len(counts), 1, text)
            self.assertEqual(counts[0][1], 0, text)                     # no line with the reader's own voice
            self.assertNotIn('do not fit', text)

    def test_ms_agent_speed_and_pitch(self):
        """MS Agent's calls (speech.dll's enumerator, ITTSAttributesA speed and pitch for the character): the
        reader's timing at that speed, and the Wave Synth's pitch moved as far as MS Agent moved the reader's.
        Also a pitch the reader refuses: the Wave Synth still follows it."""
        text = r'Hello, I am your assistant. \Pau=250\ Shall we start?'
        tf = self.files([text])[0]
        cases = [('Classic', 'sam', 170, 150, 150), ('Monster', 'mike', 0, 60, 60), ('Robot', 'sam', 0, 300, None)]
        for preset, reader, speed, pitch, taken in (cases if not FAST else cases[:1]):
            m, cfg = self.mode(preset, reader)
            st = m.chain[0]['settings']
            a = [PROBE, 'agentsim', '--engine-dll', self.dll, '--engine-clsid', fxx.CLSID, '--voice', m.mode_guid,
                 '--text-file', tf, '--sink', 'custom', '--out', os.path.join(self.tmp, 'a%s_' % reader),
                 '--pitch', str(pitch)] + (['--speed', str(speed)] if speed else [])
            r = subprocess.run(a, capture_output=True, env=dict(os.environ, FANTASIAX_CONFIG=cfg), timeout=180)
            self.assertIn(r.returncode, (0, 3), r.stderr.decode('utf-8', 'replace'))
            out = json.loads(r.stdout.decode('utf-8'))
            self.assertEqual((out['attributesA_hr'], out['status']), ('0x00000000', 'done'))
            self.assertEqual(out['pitchset_hr'] == '0x00000000', taken is not None, out)
            kw = {'pitch': taken} if taken else {}
            if speed:
                kw['speed'] = speed
            pcm = np.fromfile(os.path.join(self.tmp, 'a%s_0.pcm' % reader), '<i2')
            want, _ = self.twin(reader, text, st, pitch / native.READER_PITCH[reader], **kw)
            self.check(want, pcm, st, '%s, MS Agent speed %s pitch %d' % (preset, speed or 'default', pitch))

    def test_pitch_tags(self):
        r"""\Pit=N\ tags as the readers keep them: a tag lasts into the next lines, \Rst\ is the reader's own
        pitch again, the last tag before the first word counts, one in the middle moves its line part of the way
        (native.tag_pitch) and the lines after it, and one the reader refuses still moves the Wave Synth."""
        texts = [r'\Pit=150\Hello there, my friend.', 'How are you today?', r'\Rst\Fine, thank you.',
                 r'\Pit=60\ \Pit=200\Two tags, the last one counts.', r'Then a tag \Pit=80\ in the middle.',
                 'And it lasts.', r'\Pit=300\Too high for Sam.']
        # the reader's own state at each line's start, written as a leading tag (the same phones)
        same_as = [r'\Pit=150\Hello there, my friend.', r'\Pit=150\How are you today?', 'Fine, thank you.',
                   r'\Pit=200\Two tags, the last one counts.', r'\Pit=200\Then a tag \Pit=80\ in the middle.',
                   r'\Pit=80\And it lasts.', r'\Pit=80\Too high for Sam.']
        ratios, now = [], 100.0
        for t in texts:
            line, now = native.tag_pitch(t, 100.0, now)
            ratios.append(line / 100.0)
        self.assertEqual(ratios, [1.5, 1.5, 1.0, 2.0, 1.15416, 0.8, 3.0])
        for preset in (('Alien', 'Classic') if not FAST else ('Alien',)):     # whole notes with glide; plain
            m, cfg = self.mode(preset)
            st = m.chain[0]['settings']
            r = self.speak(self.dll, fxx.CLSID, m.mode_guid, self.files(texts), 'p' + preset, cfg=cfg)
            self.assertEqual(r['status'], ['done'] * len(texts))
            for i, t in enumerate(texts):
                self.check(self.twin('sam', same_as[i], st, ratios[i])[0], r['pcm'][i], st, '%s %r' % (preset, t))

    def test_preview(self):
        """The preview the Effects page plays (fantasiax.render: sapi4render hosting FantasiaX.dll)."""
        m, _ = self.mode('Old timer', 'mary')
        text = 'Hello there! I speak through Fantasia X, live.'
        r = fxx.render(m, text, events=True)
        st = m.chain[0]['settings']
        self.assertEqual(r.rate, native.LIVE_RATE)
        self.check(self.twin('mary', text, st)[0], r.pcm, st, 'preview')
        self.assertTrue(any(e.get('type') == 'WordPosition' for e in r.events['events']))


if __name__ == '__main__':
    unittest.main()
