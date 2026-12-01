"""Tests for voiceforge.character (CharacterVoice, backends, .vfchar files, agent settings) and the
'voiceforge character' commands (voiceforge.cli_character).

The first classes use a fake backend and need no engine.  TTS3000Tests drive the real L&H TTS3000 runtime of
the pack through tools/lhtext (Windows); they are skipped when it is unavailable or VOICEFORGE_FAST=1."""
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import numpy as np

from voiceforge import character as C
from voiceforge import cli_character
from voiceforge.errors import FormatError, ValidationError

FAST = os.environ.get('VOICEFORGE_FAST') == '1'


class FakeBackend:
    name = 'fake'

    def __init__(self):
        self.built = []

    def available(self):
        return {'ok': True, 'why': 'test'}

    def voices(self):
        return [{'id': 'v1', 'label': 'Voice one', 'language': 'Test', 'gender': 'male', 'default_pitch_hz': 100.0}]

    def parameters(self, voice):
        return [{'key': 'pitch_semitones', 'label': 'Pitch', 'min': -12, 'max': 12, 'default': 0, 'unit': 'st',
                 'help': 'pitch'}]

    def preview(self, cv, text):
        return np.full(100, int(cv.pitch_semitones), np.int16), 8000

    def build(self, cv, out_dir):
        p = os.path.join(out_dir, 'voice.bin')
        with open(p, 'wb') as f:
            f.write(b'x')
        self.built.append(cv.name)
        return {'files': [p], 'mode_guid': '{11111111-2222-3333-4444-555555555555}', 'notes': ['built']}

    def install_plan(self, cv, built):
        return None

    def presets(self, voice=None):
        if voice not in (None, 'v1'):
            raise ValidationError('unknown fake voice %r' % voice)
        return [{'id': 'fake/robot', 'label': 'Robot', 'description': 'beep',
                 'character': C.CharacterVoice('Robot', 'fake', 'v1', pitch_semitones=2.0)}]


class FakeBackendMixin:
    def setUp(self):
        self.fake = FakeBackend()
        C.register_backend('fake', self.fake)
        self.tmp = tempfile.mkdtemp(prefix='vf_char_')

    def tearDown(self):
        C.unregister_backend('fake')
        shutil.rmtree(self.tmp, ignore_errors=True)


class CharacterVoiceTests(unittest.TestCase):
    def test_defaults_and_problems(self):
        cv = C.CharacterVoice('Bob', 'tts3000', 'eng/male')
        self.assertEqual(cv.problems(), [])
        self.assertTrue(cv.is_neutral())
        self.assertFalse(cv.copy(speed=1.1).is_neutral())
        bad = C.CharacterVoice('', 'tts3000', 'eng/male', speed=10.0, pitch_semitones=float('nan'))
        p = ' '.join(bad.problems())
        for word in ('name', 'speed', 'pitch_semitones'):
            self.assertIn(word, p)
        self.assertTrue(C.CharacterVoice('x', 'tts3000', 'v', params={'a': object()}).problems())

    def test_dict_round_trip_and_unknown_keys(self):
        cv = C.CharacterVoice('Bob', 'tts3000', 'eng/male', pitch_semitones=3, params={'speaker': 2}, effect=None,
                              text_sample='hi', description='d')
        d = cv.to_dict()
        self.assertEqual(C.CharacterVoice.from_dict(d), cv)
        d['future_field'] = 1
        self.assertEqual(C.CharacterVoice.from_dict(d), cv)
        self.assertIsInstance(C.CharacterVoice.from_dict(d).pitch_semitones, float)
        with self.assertRaises(ValidationError):
            C.CharacterVoice.from_dict({'name': 'x'})
        with self.assertRaises(ValidationError):
            C.CharacterVoice.from_dict(dict(d, speed='fast'))

    def test_copy_is_deep(self):
        cv = C.CharacterVoice('a', 'tts3000', 'eng/male', params={'k': [1]})
        cv2 = cv.copy(name='b')
        cv2.params['k'].append(2)
        self.assertEqual(cv.params['k'], [1])
        self.assertEqual(cv2.name, 'b')

    def test_slug(self):
        self.assertEqual(C.slug('Grumpy wizard!'), 'Grumpy_wizard')
        self.assertEqual(C.slug('...'), 'character')


class FileTests(FakeBackendMixin, unittest.TestCase):
    def test_save_load(self):
        cv = C.CharacterVoice('Zoë', 'fake', 'v1', pitch_semitones=1.5, params={'x': 1})
        p = C.save_character(cv, os.path.join(self.tmp, 'sub', 'zoe'))
        self.assertTrue(p.endswith(C.EXTENSION))
        with open(p, encoding='utf-8') as f:
            doc = json.load(f)
        self.assertEqual((doc['format'], doc['version']), (C.FORMAT, C.FORMAT_VERSION))
        self.assertEqual(C.load_character(p), cv)

    def test_load_errors(self):
        p = os.path.join(self.tmp, 'x.vfchar')
        cases = {'not json {': FormatError, '[1, 2]': FormatError,
                 json.dumps({'format': 'other', 'name': 'a', 'engine': 'e', 'voice': 'v'}): FormatError,
                 json.dumps({'format': C.FORMAT, 'version': 99, 'name': 'a', 'engine': 'e', 'voice': 'v'}): FormatError,
                 json.dumps({'format': C.FORMAT, 'version': 1, 'name': 'a'}): ValidationError}
        for text, exc in cases.items():
            with open(p, 'w', encoding='utf-8') as f:
                f.write(text)
            with self.assertRaises(exc, msg=text):
                C.load_character(p)

    def test_invalid_not_saved(self):
        with self.assertRaises(ValidationError):
            C.save_character(C.CharacterVoice('', 'fake', 'v1'), os.path.join(self.tmp, 'a'))
        self.assertEqual(os.listdir(self.tmp), [])

    def test_list_characters(self):
        C.save_character(C.CharacterVoice('A', 'fake', 'v1'), os.path.join(self.tmp, 'a.vfchar'))
        with open(os.path.join(self.tmp, 'b.vfchar'), 'w') as f:
            f.write('{')
        rows = C.list_characters(self.tmp)
        self.assertEqual([r['name'] for r in rows], ['A', 'b'])
        self.assertIn('error', rows[1])
        self.assertEqual(C.list_characters(os.path.join(self.tmp, 'missing')), [])


class BackendTests(FakeBackendMixin, unittest.TestCase):
    def test_registry(self):
        self.assertIs(C.get_backend('fake'), self.fake)
        self.assertIn('fake', C.backends())
        with self.assertRaises(ValidationError):
            C.get_backend('nope')
        with self.assertRaises(ValidationError):
            C.register_backend('Bad Name', self.fake)
        with self.assertRaises(ValidationError):
            C.register_backend('half', object())
        other = FakeBackend()
        C.register_backend('fake', other, replace=False)
        self.assertIs(C.get_backend('fake'), self.fake)

    def test_missing_or_broken_builtin_backend_is_skipped(self):
        with mock.patch.dict(C.BACKEND_MODULES, {'ghost': 'voiceforge.no_such_module_xyz',
                                                 'broken': 'voiceforge.errors'}):
            C._TRIED.discard('ghost')
            C._TRIED.discard('broken')
            names = C.backends()
            self.assertNotIn('ghost', names)
            self.assertNotIn('broken', names)                 # imports fine but registers nothing
            self.assertIn('ghost', C.backend_errors())
        C._TRIED.discard('ghost')
        C._TRIED.discard('broken')
        C._IMPORT_ERRORS.pop('ghost', None)

    def test_validate_preview_build(self):
        cv = C.CharacterVoice('Robo', 'fake', 'v1', pitch_semitones=3, text_sample='sample')
        self.assertEqual(C.validate(cv), [])
        self.assertTrue(C.validate(cv.copy(voice='v9')))
        self.assertTrue(C.validate(cv.copy(engine='nope')))
        pcm, rate = C.preview(cv)
        self.assertEqual((int(pcm[0]), rate), (3, 8000))
        with self.assertRaises(ValidationError):
            C.preview(cv.copy(voice='v9'), 'x')
        built = C.build(cv, os.path.join(self.tmp, 'out'))
        names = sorted(os.path.basename(f) for f in built['files'])
        self.assertEqual(names, ['Robo.vfchar', 'agent.json', 'voice.bin'])
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, 'out', C.BUILD_FILE)))
        self.assertEqual(built['agent']['TTSModeID'], '{11111111-2222-3333-4444-555555555555}')
        self.assertIn('ch.TTSModeID = "{11111111', built['agent']['vbscript'])
        self.assertIsNone(C.install_plan(cv, built))

    def test_agent_settings_without_build(self):
        ag = C.agent_settings(C.CharacterVoice('Robo', 'fake', 'v1'))
        self.assertIsNone(ag['TTSModeID'])
        self.assertTrue(ag['notes'])
        self.assertNotIn('vbscript', ag)

    def test_presets_listing(self):
        ids = [p['id'] for p in C.presets('fake')]
        self.assertEqual(ids, ['fake/robot'])

    def test_presets_strict(self):
        # regression: an unknown voice / language gave an empty list (and 'no presets', exit 0 in the CLI)
        with self.assertLogs('voiceforge.character', 'WARNING'):
            self.assertEqual(C.presets('fake', 'xx'), [])
        with self.assertRaisesRegex(ValidationError, 'unknown fake voice'):
            C.presets('fake', 'xx', strict=True)
        with self.assertRaises(ValidationError):
            C.presets('nope', strict=True)
        self.assertEqual(len(C.presets('fake', 'v1', strict=True)), 1)

    def test_build_stores_absolute_paths(self):
        # regression: a relative build folder left cwd-relative paths in build.json
        cv = C.CharacterVoice('Robo', 'fake', 'v1')
        old = os.getcwd()
        os.chdir(self.tmp)
        try:
            built = C.build(cv, 'rel_build')
        finally:
            os.chdir(old)
        for f in built['files']:
            self.assertTrue(os.path.isabs(f), f)
            self.assertTrue(os.path.isfile(f), f)
        with open(os.path.join(self.tmp, 'rel_build', C.BUILD_FILE), encoding='utf-8') as f:
            doc = json.load(f)
        self.assertTrue(all(os.path.isabs(p) for p in doc['files']))

    def test_old_relative_build_json_is_resolved(self):
        cv = C.CharacterVoice('Robo', 'fake', 'v1')
        out = os.path.join(self.tmp, 'b')
        C.build(cv, out)
        bj = os.path.join(out, C.BUILD_FILE)
        with open(bj, encoding='utf-8') as f:
            doc = json.load(f)
        doc['files'] = [os.path.join('b', os.path.basename(p)) for p in doc['files']]
        doc['dll'] = os.path.join('b', 'voice.bin')
        with open(bj, 'w', encoding='utf-8') as f:
            json.dump(doc, f)
        _, built = cli_character._load_built(out)
        self.assertEqual(built['dll'], os.path.join(os.path.abspath(out), 'voice.bin'))
        self.assertTrue(all(os.path.isfile(p) for p in built['files']))

    @unittest.skipUnless(os.name == 'nt' and os.environ.get('SystemRoot'), 'Windows only')
    def test_build_refuses_system_folders(self):
        target = os.path.join(os.environ['SystemRoot'], 'vf_test_never_created')
        with self.assertRaisesRegex(ValidationError, 'system folder'):
            C.build(C.CharacterVoice('Robo', 'fake', 'v1'), target)
        self.assertFalse(os.path.exists(target))
        self.assertEqual(self.fake.built, [])

    def test_default_text_per_language(self):
        # regression: Japanese, Korean and Russian characters got the English line
        en = C.default_text()
        for code, cp in (('jpj', 932), ('kok', 949), ('rur', 1251)):
            t = C.default_text(C.CharacterVoice('x', 'tts3000', '%s/female' % code))
            self.assertNotEqual(t, en, code)
            self.assertFalse(t.isascii(), code)
            t.encode('cp%d' % cp)                                  # speakable through that front end
            self.assertEqual(C.default_text(lang=code), t)
        self.assertEqual(C.default_text(lang='German'), C.default_text(C.CharacterVoice('x', 'tts3000', 'ged-male')))
        self.assertEqual(C.default_text(C.CharacterVoice('x', 'truvoice', 'Adult Male #1')), en)
        self.assertEqual(C.default_text(lang='xx'), en)


class CliTests(FakeBackendMixin, unittest.TestCase):
    def run_cli(self, *argv):
        buf, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            rc = cli_character.main(list(argv))
        return rc, buf.getvalue()

    def test_new_edit_show_agent_list(self):
        f = os.path.join(self.tmp, 'r.vfchar')
        rc, out = self.run_cli('character', 'new', 'Robo', '--engine', 'fake', '--voice', 'v1', '--pitch', '2',
                               '--set', 'level=3', '--set', 'tag=abc', '-o', f)
        self.assertEqual(rc, 0, out)
        cv = C.load_character(f)
        self.assertEqual((cv.pitch_semitones, cv.params), (2.0, {'level': 3, 'tag': 'abc'}))
        rc, _ = self.run_cli('character', 'new', 'Robo', '--engine', 'fake', '--voice', 'v1', '-o', f)
        self.assertEqual(rc, 1)                                   # exists, no --force
        rc, _ = self.run_cli('character', 'edit', f, '--speed', '1.2', '--unset', 'tag', '--name', 'Robo 2')
        cv = C.load_character(f)
        self.assertEqual((cv.speed, cv.params, cv.name), (1.2, {'level': 3}, 'Robo 2'))
        rc, out = self.run_cli('character', 'show', f, '--json')
        self.assertEqual(json.loads(out)['character']['name'], 'Robo 2')
        rc, out = self.run_cli('character', 'list', self.tmp, '--json')
        self.assertEqual([r['name'] for r in json.loads(out)], ['Robo 2'])
        rc, out = self.run_cli('character', 'presets', '--engine', 'fake', '--json')
        self.assertEqual(json.loads(out)[0]['id'], 'fake/robot')
        rc, out = self.run_cli('character', 'new', 'R2', '--engine', 'fake', '--preset', 'robot', '-o',
                               os.path.join(self.tmp, 'r2.vfchar'))
        self.assertEqual(C.load_character(os.path.join(self.tmp, 'r2.vfchar')).pitch_semitones, 2.0)

    def test_build_install_preview(self):
        f = C.save_character(C.CharacterVoice('Robo', 'fake', 'v1', pitch_semitones=4), os.path.join(self.tmp, 'r'))
        out_dir = os.path.join(self.tmp, 'b')
        rc, out = self.run_cli('character', 'build', f, '-o', out_dir)
        self.assertEqual(rc, 0, out)
        rc, out = self.run_cli('character', 'install', out_dir, '--json')
        self.assertIsNone(json.loads(out)['install'])            # the fake backend installs nothing
        wav = os.path.join(self.tmp, 'p.wav')
        rc, out = self.run_cli('character', 'preview', f, 'hello', '-o', wav)
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.getsize(wav) > 44)
        rc, out = self.run_cli('character', 'agent', f, '--build-dir', out_dir)
        self.assertIn('11111111', out)
        rc, _ = self.run_cli('character', 'install', os.path.join(self.tmp, 'nobuild'))
        self.assertEqual(rc, 1)

    def test_unknown_preset_filter_is_an_error(self):
        rc, out = self.run_cli('character', 'presets', '--engine', 'fake', '--voice', 'xx')
        self.assertEqual(rc, 1, out)
        rc, out = self.run_cli('character', 'presets', '--engine', 'nope')
        self.assertEqual(rc, 1, out)
        rc, out = self.run_cli('character', 'new', 'R3', '--engine', 'fake', '--preset', 'robot', '--voice', 'xx',
                               '-o', os.path.join(self.tmp, 'r3.vfchar'))
        self.assertEqual(rc, 1, out)

    def test_relative_build_installs_from_another_folder(self):
        f = C.save_character(C.CharacterVoice('Robo', 'fake', 'v1'), os.path.join(self.tmp, 'r'))
        sub = os.path.join(self.tmp, 'work')
        os.makedirs(sub)
        old = os.getcwd()
        try:
            os.chdir(sub)
            rc, out = self.run_cli('character', 'build', f, '-o', 'rb')
            self.assertEqual(rc, 0, out)
            os.chdir(self.tmp)
            rc, out = self.run_cli('character', 'agent', f, '--build-dir', os.path.join('work', 'rb'))
            self.assertEqual(rc, 0, out)
            rc, out = self.run_cli('character', 'install', os.path.join('work', 'rb'), '--json')
            self.assertEqual(rc, 0, out)
        finally:
            os.chdir(old)

    def test_registers_into_main_cli(self):
        from voiceforge import cli
        p = cli.build_parser()
        args = p.parse_args(['character', 'presets', '--engine', 'fake'])
        self.assertIs(args.func, cli_character.cmd_presets)


def tts3000():
    if FAST:
        raise unittest.SkipTest('VOICEFORGE_FAST=1')
    b = C.backends().get('tts3000')
    if b is None or b.available().get('route') != 'direct':
        raise unittest.SkipTest('the L&H TTS3000 runtime (tools/lhtext + extracted pack) is not available')
    return b


def tts3000_voices():
    """The tts3000 backend when the extracted pack has its voices (no renderer needed; runs in fast mode)."""
    b = C.backends().get('tts3000')
    if b is None:
        raise unittest.SkipTest('the tts3000 backend is not available')
    from voiceforge.lh import runtime as R
    if not {'eng', 'jpj'} <= set(R.available_languages()):
        raise unittest.SkipTest('the extracted pack lacks the English / Japanese L&H runtimes')
    return b


class TTS3000StepTests(unittest.TestCase):
    """Pure step arithmetic of the tts3000 backend (no pack needed)."""

    def test_step_sizes(self):
        from voiceforge.lh import backend as LB
        self.assertEqual([LB.step_semitones('eng', b) for b in (1, 5, 9)], [-8.0, 0.0, 8.0])
        self.assertEqual([LB.step_semitones('jpj', b) for b in (1, 4, 6, 9)], [-12.0, -3.0, 3.0, 12.0])
        self.assertEqual(LB.nearest_steps(4.0, 1.0, 'eng')[:3], (5, 7, 0.0))
        self.assertEqual(LB.nearest_steps(4.0, 1.0, 'jpj')[:3], (5, 6, 1.0))
        self.assertEqual(LB.nearest_steps(6.0, 2.0, 'jpj')[:3], (9, 7, 0.0))
        self.assertAlmostEqual(LB.SPEED_RANGE[1], 2.0)

    def test_parse_voice_forms(self):
        from voiceforge.lh.backend import parse_voice
        for v in ('eng/male', 'eng-male', 'English male', 'en-GB/male', 'British English/male', 'ENG\\Male'):
            self.assertEqual(parse_voice(v), ('eng', 'male'), v)
        for v in ('eng', 'eng/robot', 'xx/male', '/male'):
            with self.assertRaises(ValidationError, msg=v):
                parse_voice(v)


class TTS3000LogicTests(unittest.TestCase):
    """Validation, planning, MS Agent settings and build-folder checks of the real tts3000 backend; these read the
    pack's voice DLLs but render nothing."""

    @classmethod
    def setUpClass(cls):
        cls.b = tts3000_voices()

    def test_validate_never_raises_on_bad_params(self):
        # regression: a non-numeric speaker / intonation raised ValueError / TypeError instead of a problem
        for params in ({'speaker': 'abc'}, {'speaker': None}, {'speaker': [1]}, {'speaker': 2.5},
                       {'intonation': 'abc', 'mode': 'settings'}, {'gain_db': None, 'mode': 'settings'},
                       {'loudness_db': 'x', 'mode': 'auto'}):
            p = C.validate(C.CharacterVoice('A', 'tts3000', 'eng/male', params=params))
            self.assertTrue(p, params)
            self.assertTrue(all(isinstance(s, str) for s in p))

    def test_cli_bad_param_value_is_a_clean_error(self):
        for v in ('abc', 'null'):
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                rc = cli_character.main(['character', 'new', 'Bad', '--voice', 'eng/male', '--set', 'speaker=' + v,
                                         '-o', os.path.join(tempfile.gettempdir(), 'vf_never_written.vfchar')])
            self.assertEqual(rc, 1)
            self.assertIn('speaker must be a number', err.getvalue())
            self.assertNotIn('Traceback', err.getvalue())

    def test_japanese_pitch_steps(self):
        # regression: Japanese steps are 3 semitones; +4 st no longer becomes a settings-only step 7 (+6 st)
        pl = self.b.plan(C.CharacterVoice('j', 'tts3000', 'jpj/female', pitch_semitones=4))
        self.assertEqual((pl['mode'], pl['steps']), ('dll', (5, 5)))
        pl = self.b.plan(C.CharacterVoice('j', 'tts3000', 'jpj/female', pitch_semitones=3))
        self.assertEqual((pl['mode'], pl['steps']), ('settings', (5, 6)))
        pl = self.b.plan(C.CharacterVoice('e', 'tts3000', 'eng/female', pitch_semitones=4))
        self.assertEqual((pl['mode'], pl['steps']), ('settings', (5, 7)))
        helps = {p['key']: p['help'] for p in self.b.parameters('jpj/male')}
        self.assertIn('3-semitone steps', helps['pitch_semitones'])

    def test_speed_step_9(self):
        cv = C.CharacterVoice('f', 'tts3000', 'eng/male', speed=2.0)
        self.assertEqual(C.validate(cv), [])
        pl = self.b.plan(cv)
        self.assertEqual((pl['mode'], pl['steps']), ('settings', (9, 5)))
        self.assertEqual(C.agent_settings(cv)['Speed'], 330)
        self.assertTrue(C.validate(cv.copy(speed=1.8)))                  # would need a DLL beyond its 1.6
        self.assertTrue(C.validate(cv.copy(formant_shift=1.1)))           # 2.0 + timbre = DLL
        self.assertTrue(C.validate(cv.copy(params={'mode': 'dll'})))
        self.assertEqual(C.validate(cv.copy(speed=1.8, params={'mode': 'settings'})), [])
        spd = [p for p in self.b.parameters('eng/male') if p['key'] == 'speed'][0]
        self.assertEqual(spd['max'], 2.0)

    def test_agent_tags_always_given(self):
        # regression: DLL characters (and settings at the defaults) had no tag prefix, so the Pitch / Speed of a
        # stock .acs such as Merlin moved the installed voice off the design
        dll = C.agent_settings(C.CharacterVoice('d', 'tts3000', 'eng/male', formant_shift=1.1))
        self.assertEqual(dll['tags'], '\\Pit=85\\ \\Spd=180\\ ')
        self.assertIn('\\Pit=85\\ \\Spd=180\\ Hello', dll['vbscript'])
        stock = C.agent_settings(C.CharacterVoice('s', 'tts3000', 'ged/male'))
        self.assertEqual(stock['tags'], '\\Pit=85\\ \\Spd=122\\ ')
        built = {'mode': 'dll', 'steps': [5, 5]}
        self.assertTrue(C.agent_settings(C.CharacterVoice('d', 'tts3000', 'eng/male', formant_shift=1.1),
                                         built)['tags'])

    def test_build_refuses_the_runtime_folder(self):
        # regression: building into extracted/lhttseng overwrote the stock Engvm160.dll
        from voiceforge.lh import backend as LB
        info = self.b._voice_info('eng/male')
        rt_dir = os.path.dirname(info['dll'])
        with open(info['dll'], 'rb') as f:
            before = f.read()
        cv = C.CharacterVoice('deep', 'tts3000', 'eng/male', pitch_semitones=-3.25)
        with mock.patch.object(LB.shutil, 'copyfile', side_effect=AssertionError('copy attempted')), \
                mock.patch.object(LB.TTS3000Backend, 'voice_dll', side_effect=AssertionError('build attempted')):
            for target in (rt_dir, os.path.join(rt_dir, '.')):
                with self.assertRaisesRegex(ValidationError, 'stock voice|runtime folder'):
                    C.build(cv, target)
            # another voice of the same language: not the same file, but still a runtime folder
            with self.assertRaisesRegex(ValidationError, 'runtime folder'):
                self.b.build(C.CharacterVoice('x', 'tts3000', 'ged/male', formant_shift=1.1), rt_dir)
            tmp = tempfile.mkdtemp(prefix='vf_rt_')
            try:
                with open(os.path.join(tmp, 'ttsmgr32.dll'), 'wb') as f:
                    f.write(b'x')
                with self.assertRaisesRegex(ValidationError, 'runtime folder'):
                    self.b.build(cv, tmp)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        with open(info['dll'], 'rb') as f:
            self.assertEqual(f.read(), before)
        self.assertFalse(any(n.endswith(('.vfchar', 'build.json', 'agent.json')) for n in os.listdir(rt_dir)))

    def test_presets_unknown_language(self):
        with self.assertRaises(ValidationError):
            C.presets('tts3000', 'xx', strict=True)
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            rc = cli_character.main(['character', 'presets', '--lang', 'xx'])
        self.assertEqual(rc, 1)
        self.assertIn('unknown L&H TTS3000 language', err.getvalue())
        self.assertTrue(C.presets('tts3000', 'eng-male', strict=True))


class TTS3000Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.b = tts3000()
        cls.tmp = tempfile.mkdtemp(prefix='vf_char_lh_')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_voices_and_parameters(self):
        ids = {v['id'] for v in self.b.voices()}
        self.assertIn('eng/male', ids)
        self.assertIn('ged/female', ids)
        keys = {p['key'] for p in self.b.parameters('eng/male')}
        self.assertTrue({'pitch_semitones', 'speed', 'formant_shift', 'speaker', 'intonation', 'vq_tilt'} <= keys)
        self.assertNotIn('vq_tilt', {p['key'] for p in self.b.parameters('ged/male')})
        for p in self.b.parameters('eng/female'):
            self.assertTrue(p.get('help'), p['key'])

    def test_validation(self):
        bad = [C.CharacterVoice('x', 'tts3000', 'xyz/male'), C.CharacterVoice('x', 'tts3000', 'eng/male', effect='robot'),
               C.CharacterVoice('x', 'tts3000', 'ged/male', params={'vq_tilt': 0.5}),
               C.CharacterVoice('x', 'tts3000', 'eng/male', params={'speaker': 12}),
               C.CharacterVoice('x', 'tts3000', 'eng/male', params={'nope': 1}),
               C.CharacterVoice('x', 'tts3000', 'eng/male', formant_shift=1.2, params={'mode': 'settings'})]
        for cv in bad:
            self.assertTrue(C.validate(cv), cv)

    def test_settings_only_character(self):
        from voiceforge.engines import lhharness as H
        cv = C.CharacterVoice('Quick', 'tts3000', 'ged/female', pitch_semitones=4, speed=1.14)
        pl = self.b.plan(cv)
        self.assertEqual((pl['mode'], pl['steps']), ('settings', (6, 7)))
        pcm, rate = C.preview(cv, 'Guten Tag.')
        ref = H.render_text_direct('Guten Tag.', 'ged', 'female', speed=6, pitch=7)
        self.assertEqual(pcm.tobytes(), ref.pcm.tobytes())
        ag = C.agent_settings(cv)
        self.assertEqual((ag['TTSModeID'].upper(), ag['Pitch'], ag['Speed']),
                         ('{3A1FB760-A92B-11D1-B17B-0020AFED142E}', 180, 152))
        built = C.build(cv, os.path.join(self.tmp, 'quick'))
        self.assertEqual(built['mode'], 'settings')
        self.assertIsNone(C.install_plan(cv, built))

    def test_dll_character_build(self):
        from voiceforge.lh.voicefont import VoiceFont
        cv = C.CharacterVoice('Kiddo', 'tts3000', 'eng/female', pitch_semitones=3.25, speed=1.14,
                              params={'intonation': 1.2, 'speaker': 9, 'vq_tilt': 0.8}, text_sample='Hi there.')
        built = C.build(cv, os.path.join(self.tmp, 'kiddo'))
        self.assertEqual(built['mode'], 'dll')
        vf0 = VoiceFont.load(self.b._voice_info('eng/female')['dll'])
        vf = VoiceFont.load(built['dll'])
        self.assertEqual(vf.clsid, vf0.clsid)
        self.assertEqual(vf.code_info, vf0.code_info)
        self.assertEqual(vf.speakers[0]['pitch'], vf0.speakers[8]['pitch'] + 13)          # 3.25 st = 13 units
        self.assertAlmostEqual(vf.voice_quality[0]['tilt'], 0.8, places=5)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, 'kiddo', 'preview.wav')))
        ag = built['agent']
        self.assertEqual((ag['Pitch'], ag['Speed']), (170, 180))                      # engine defaults
        self.assertEqual(ag['tags'], '\\Pit=170\\ \\Spd=180\\ ')                       # resets a stock .acs
        for f in built['files'] + [built['dll']]:
            self.assertTrue(os.path.isabs(f), f)
        plan = C.install_plan(cv, built)
        if plan is not None:                                        # only when TTS3000 is installed here
            self.assertTrue(any(s.action == 'copy' for s in plan.steps) or plan.errors)
        pcm, _ = C.preview(cv)
        self.assertGreater(len(pcm), 1000)
        # the preview IS the built DLL at the engine defaults
        from voiceforge.engines import lhharness as H
        ref = H.render_text_direct('Hi there.', dll=built['dll'])
        self.assertEqual(pcm.tobytes(), ref.pcm.tobytes())

    def test_presets_are_valid_characters(self):
        ps = C.presets('tts3000', 'eng/male')
        self.assertGreaterEqual(len(ps), 7)
        for p in ps:
            self.assertEqual(C.validate(p['character']), [], p['id'])
        names = {p['id'].split('/')[1] for p in C.presets('tts3000', 'spe')}
        self.assertTrue({'robot', 'wizard', 'kid', 'parrot', 'giant', 'old_sage', 'alien'} <= names)


if __name__ == '__main__':
    unittest.main()
