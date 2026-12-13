"""The ``voiceforge`` command line: every command, its --help, the error paths (no tracebacks), and
the outputs. Runs ``voiceforge.cli.main`` in-process. Engine-backed commands (sapi4render, vfharness)
skip themselves without the tools or with VOICEFORGE_FAST=1; nothing is ever installed (the install
commands only write scripts into a temporary folder)."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

from voiceforge import cli, paths
from voiceforge.wavio import read_wav, write_wav

FAST = os.environ.get('VOICEFORGE_FAST') == '1'


def run(*args):
    """(exit code, stdout, stderr) of ``voiceforge ARGS``."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cli.main([str(a) for a in args])
        except SystemExit as e:                      # argparse --help / usage errors
            rc = e.code if isinstance(e.code, int) else 1
    return rc, out.getvalue(), err.getvalue()


def _have_stock():
    try:
        paths.stock_ms_voice('sam')
        return True
    except (KeyError, FileNotFoundError, OSError):
        return False


def _have_lh():
    try:
        return bool(paths.lh_voice_dlls())
    except OSError:
        return False


def _engine():
    if FAST or os.name != 'nt':
        return False
    from voiceforge.engines import sapi4
    return sapi4.available()


def _harness():
    if FAST or os.name != 'nt':
        return False
    from voiceforge.engines import lhharness
    return lhharness.available() and _have_lh()


HAVE_STOCK = _have_stock()


def _frontend_missing():
    """True when the offline pronunciation data has not been built (a fresh clone: ``voiceforge setup``)."""
    try:
        from voiceforge import firstrun
        return firstrun.needed()
    except Exception:
        return True


NEEDS_SETUP = _frontend_missing()
SETUP_SKIP = 'the offline pronunciation data is not built (run "voiceforge setup")'


class CLITestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='vf_cli_test_')
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def p(self, *parts):
        return os.path.join(self.tmp, *parts)

    def ok(self, *args):
        rc, out, err = run(*args)
        self.assertEqual(rc, 0, 'voiceforge %s -> %d\nstdout: %s\nstderr: %s' % (' '.join(map(str, args)), rc, out[-1500:], err[-1500:]))
        return out

    def fails(self, *args, contains=None, rc=1):
        code, out, err = run(*args)
        self.assertEqual(code, rc, 'expected exit %d from %s, got %d\n%s\n%s' % (rc, args, code, out[-800:], err[-800:]))
        self.assertNotIn('Traceback', err, 'user errors must not print tracebacks')
        if contains:
            self.assertIn(contains.lower(), (out + err).lower())
        return out + err

    def json_of(self, *args):
        return json.loads(self.ok(*args))


# =============================================================================================
class TestParser(CLITestCase):
    COMMANDS = [
        ['unpack'], ['list'], ['info'], ['decompile'], ['compile'], ['speak'], ['design'], ['presets'],
        ['replace-unit'], ['adapt'], ['validate'], ['variants'], ['variants', 'list'], ['variants', 'add'],
        ['variants', 'remove'], ['variants', 'effects'], ['units'], ['units', 'list'], ['units', 'search'],
        ['units', 'info'], ['units', 'export'], ['units', 'text'], ['install'], ['uninstall'], ['snippet'],
        ['engines'], ['lh'], ['lh', 'list'], ['lh', 'info'], ['lh', 'decompile'], ['lh', 'design'], ['lh', 'build'],
        ['lh', 'speak'], ['lh', 'preview'], ['lh', 'install'], ['lh', 'restore'], ['studio'], ['setup'],
    ]

    def test_setup_is_a_command(self):
        """Regression (round-3 release review): ``voiceforge setup``, the documented first-run step, was
        not registered, so README Quick start step 2 failed with 'invalid choice'."""
        from voiceforge import cli_setup, firstrun
        args = cli.build_parser().parse_args(['setup', '--status'])
        self.assertIs(args.func, cli_setup.cmd_setup)
        self.assertTrue(args.status)
        rc, out, err = run('setup', '--status')
        self.assertEqual(rc, 0 if not firstrun.needed() else cli_setup.EXIT_MISSING, err)
        for n in firstrun.BUILT_FILES:
            self.assertIn(n, out)
        rc, out, err = run('setup', '--status', '--json')
        self.assertIn('"ready"', out)
        rc, out, err = run('--help')
        self.assertIn('setup', out)

    def test_every_command_has_help(self):
        for c in self.COMMANDS:
            rc, out, err = run(*(c + ['--help']))
            self.assertEqual(rc, 0, c)
            self.assertIn('usage: voiceforge', out, c)
            self.assertIn('--verbose', out, c)

    def test_version_and_no_command(self):
        rc, out, err = run('--version')
        self.assertEqual(rc, 0)
        import voiceforge
        self.assertIn(voiceforge.__version__, out)
        rc, out, err = run()
        self.assertEqual(rc, 2)
        self.assertIn('COMMAND', out)

    def test_usage_errors_exit_2(self):
        self.assertEqual(run('frobnicate')[0], 2)
        self.assertEqual(run('decompile', 'sam')[0], 2)            # -o is required
        self.assertEqual(run('speak', 'sam', 'hi', '--engine', 'warp')[0], 2)
        self.assertEqual(run('variants')[0], 2)

    def test_helpers(self):
        self.assertEqual(cli.slug('Kiddo Voice #2!'), 'Kiddo_Voice_2')
        self.assertEqual(cli.parse_pairs('500:800, 1500:1300', 'x'), [(500.0, 800.0), (1500.0, 1300.0)])
        with self.assertRaises(cli.CLIError):
            cli.parse_pairs('5x', 'x')
        self.assertEqual(cli.parse_variant_spec('{name} Phone=telephone,gain:3'),
                         {'name': '{name} Phone', 'effects': ['telephone', 'gain:3']})
        self.assertTrue(cli.is_lh_spec('lh:eng:male') and cli.is_lh_spec('x.DLL') and not cli.is_lh_spec('sam'))
        self.assertEqual(cli.preset_key('Deep Narrator'), 'deep-narrator')
        self.assertEqual(cli.lh_effect_code('robot'), 5)
        with self.assertRaises(cli.CLIError):
            cli.lh_effect_code('disco')
        rows = [{'unit': 1, 'label': 'AA0[1]', 'phone': 'AA0'}, {'unit': 2, 'label': 'AA1[1]', 'phone': 'AA1'},
                {'unit': 3, 'label': 'S[1]', 'phone': 'S'}, {'unit': 4, 'label': 'AW1@alt1', 'phone': None}]
        self.assertEqual([r['unit'] for r in cli.find_units(rows, 'AA')], [1, 2])
        self.assertEqual([r['unit'] for r in cli.find_units(rows, 'aa1')], [2])
        self.assertEqual([r['unit'] for r in cli.find_units(rows, '#3')], [3])
        self.assertEqual([r['unit'] for r in cli.find_units(rows, 'S*')], [3])
        self.assertEqual([r['unit'] for r in cli.find_units(rows, 'AW1@alt1')], [4])
        self.assertEqual(len(cli.find_units(rows, '')), 4)

    def test_presets_and_effects_need_no_pack(self):
        out = self.ok('presets')
        for name in ('child', 'giant', 'robot', 'telephone', 'ghost'):
            self.assertIn(name, out)
        d = self.json_of('presets', 'child', '--json')
        self.assertEqual(d['name'], 'child')
        self.assertIn('pitch_scale', d['design'])
        self.fails('presets', 'nonesuch', contains='unknown preset')
        e = self.json_of('variants', 'effects', '--json')
        self.assertIn('telephone', [x['name'] for x in e['named']])
        self.assertIn('reverb:N', [x['form'] for x in e['parametric']])

    def test_engines_report(self):
        d = self.json_of('engines', '--json')
        self.assertIn('speak_paths', d)
        self.assertTrue(d['speak_paths']['python'])
        self.assertIsInstance(d['path_problems'], list)         # ANSI code page warnings (normally none)

    @unittest.skipUnless(HAVE_STOCK, 'the pack (stock voices) is not available')
    def test_errors_are_one_line_without_traceback(self):
        self.fails('info', 'bogus-voice', contains='unknown voice')
        self.fails('info', self.p('missing.vce'), contains='not found')
        self.fails('compile', self.tmp, contains='not a VoiceForge voice project')
        self.fails('replace-unit', 'sam', '1', self.p('none.wav'), '-o', self.p('x.vce'), contains='not found')
        self.fails('adapt', 'sam', '--recordings', self.p('none'), '-o', self.p('x.vce'))
        self.fails('lh', 'info', 'lh:xyz:male', contains='unknown L&H language')
        self.fails('lh', 'info', 'lh:eng:robot', contains='unknown gender')
        self.fails('validate', self.p('nope.dll'), contains='not found')
        with open(self.p('junk.vce'), 'wb') as f:
            f.write(b'this is not a compound file at all' * 20)
        self.fails('info', self.p('junk.vce'))
        self.fails('design', 'sam', '--pitch', '9', '-o', self.p('x.vce'), contains='pitch_scale')
        self.fails('design', 'sam', '--formant-warp', '5x', '-o', self.p('x.vce'), contains='formant-warp')
        self.fails('design', '--pitch', '1.1', '-o', self.p('x.vce'), contains='base voice')
        self.fails('design', 'sam', '--preset', 'nonesuch', '-o', self.p('x.vce'), contains='unknown preset')
        bad = self.p('bad_design.json')
        with open(bad, 'w') as f:
            f.write('{"pitch_scale": 2.0, "wobble": 3}')
        self.fails('design', 'sam', '--design', bad, '-o', self.p('x.vce'), contains='wobble')
        with open(bad, 'w') as f:
            f.write('{not json')
        self.fails('design', 'sam', '--design', bad, '-o', self.p('x.vce'), contains='not valid JSON')
        rc, out, err = run('-v', 'info', 'bogus-voice')
        self.assertEqual(rc, 1)
        self.assertIn('Traceback', err)                    # --verbose shows it

    def test_validate_design_file(self):
        good, bad = self.p('good.json'), self.p('bad.json')
        with open(good, 'w') as f:
            json.dump({'pitch_scale': 1.2, 'formant_shift': 1.1}, f)
        with open(bad, 'w') as f:
            json.dump({'pitch_scale': 7.0}, f)
        self.assertIn('OK', self.ok('validate', good))
        self.fails('validate', bad, contains='INVALID')
        with open(bad, 'w') as f:
            json.dump({'seed': -1}, f)
        self.fails('validate', bad, contains='seed must be')

    def test_silence_and_lh_design_checks(self):
        self.assertIsNotNone(cli.silent_level(np.zeros(100, np.int16)))
        self.assertIsNotNone(cli.silent_level(np.full(100, 5, np.int16)))           # about -76 dBFS
        self.assertIsNone(cli.silent_level((np.sin(np.arange(2000) / 5.0) * 2000).astype(np.int16)))
        ok = cli.lh_check_design({'formant_shift': '1.1', 'gain_db': 2, 'formant_method': 'lsf',
                                  'speakers': [{'index': 1, 'rate': -1}], 'voice_quality': [{'index': 2, 'tilt': 0.9}]})
        self.assertEqual(ok['formant_shift'], 1.1)
        for bad, word in (({'formant_shift': 5}, 'formant_shift'), ({'gain_db': 'loud'}, 'gain_db'),
                          ({'formant_method': 'bogus'}, 'formant_method'), ({'breathiness': 2}, 'breathiness'),
                          ({'gain_db': float('nan')}, 'gain_db'), ({'pitch_table': True}, 'pitch_table'),
                          ({'speakers': [{'index': 1, 'rate': 0.5}]}, 'whole number'),
                          ({'speakers': [{'index': 1, 'speed': 1}]}, 'unknown speakers field'),
                          ({'voice_quality': [{'index': 1, 'warp': 1}]}, 'unknown voice_quality field'),
                          ({'speakers': {'index': 1}}, 'list'), ({'wobble': 1}, 'unknown L&H design field'),
                          # same limits as voiceforge.lh.transform, so a design never fails only later in a build
                          ({'gain_db': 20}, 'gain_db'), ({'gain_db': -30}, 'gain_db'),
                          ({'pitch_semitones': 30}, 'pitch_semitones')):
            with self.assertRaisesRegex(cli.CLIError, word, msg=str(bad)):
                cli.lh_check_design(bad)

    def test_lh_check_design_matches_transform_limits(self):
        from voiceforge.lh import transform as LT
        self.assertEqual(cli.LH_SCALAR_RANGES['gain_db'], LT.GAIN_DB_RANGE)
        self.assertEqual(cli.LH_SCALAR_RANGES['pitch_semitones'],
                         (-LT.PITCH_SEMITONES_LIMIT, LT.PITCH_SEMITONES_LIMIT))

    def test_lh_install_has_force(self):
        args = cli.build_parser().parse_args(['lh', 'install', 'x.dll', '--voice', 'eng/male', '--force'])
        self.assertTrue(args.force)


# =============================================================================================
@unittest.skipUnless(HAVE_STOCK, 'the pack (stock voices) is not available')
class TestMSCommands(CLITestCase):
    def test_list(self):
        d = self.json_of('list', '--no-installed', '--json', '--projects', self.tmp)
        self.assertEqual([s['id'] for s in d['stock_ms']], ['sam', 'mary', 'mike'])
        self.assertEqual(d['stock_ms'][1]['name'], 'Mary')
        out = self.ok('list', '--no-installed')
        self.assertIn('Stock Microsoft voices', out)

    def test_info(self):
        out = self.ok('info', 'mary')
        self.assertIn('Mary', out)
        self.assertIn('Mary in Hall', out)
        d = self.json_of('info', 'sam', '--json')
        self.assertEqual(d['name'], 'Sam')
        self.assertEqual(d['cfg_header']['base_pitch_hz'], 113)        # the stock quirk is reported
        self.assertIn('113 Hz', self.ok('info', 'sam'))
        self.assertIn('units per phone', self.ok('info', 'mike', '--units'))

    def test_validate(self):
        self.assertIn('OK', self.ok('validate', 'mike'))
        d = self.json_of('validate', 'sam', '--json')
        self.assertTrue(d['ok'])
        self.assertEqual(d['errors'], [])

    @unittest.skipIf(NEEDS_SETUP, SETUP_SKIP)
    def test_decompile_compile_round_trip(self):
        from voiceforge.ms import MSVoice
        out = self.ok('decompile', 'sam', '-o', self.tmp, '--wavs', 'first:3', '--engine', 'python')
        proj = self.p('Sam.vfvoice')
        self.assertTrue(os.path.isfile(os.path.join(proj, 'voice.json')), out)
        units = sorted(os.listdir(os.path.join(proj, 'previews', 'units')))
        self.assertEqual(len(units), 3)
        self.assertTrue(os.path.isfile(os.path.join(proj, 'previews', 'sample_Sam.wav')))
        self.assertTrue(os.path.isfile(os.path.join(proj, 'previews', 'sample_Sam_Whisper.wav')))
        pcm, sr = read_wav(os.path.join(proj, 'previews', 'units', units[0]), dtype=np.int16)
        self.assertEqual(sr, 22050)
        self.fails('decompile', 'sam', '-o', self.tmp, contains='already exists')
        self.ok('decompile', 'sam', '-o', self.tmp, '--force')
        out = self.ok('compile', proj, '-o', self.p('out', 'sam_again.vce'))
        self.assertIn('stock GUID', out)                                  # warned
        again = MSVoice.load(self.p('out', 'sam_again.vce'))
        self.assertEqual(again.streams(), MSVoice.stock('sam').streams())
        self.assertEqual(again.cfg_streams(), MSVoice.stock('sam').cfg_streams())
        self.ok('compile', proj, '-o', self.p('out2', 'nocfg.vce'), '--no-cfg')
        self.assertFalse(os.path.exists(self.p('out2', 'nocfg.cfg')))
        self.assertIn('OK', self.ok('validate', proj))

    @unittest.skipIf(NEEDS_SETUP, SETUP_SKIP)
    def test_speak_python(self):
        wav = self.p('hello.wav')
        out = self.ok('speak', 'mike', 'Hello there, how are you?', '-o', wav, '--engine', 'python', '--rate', '1.2', '--pitch', '0.9')
        self.assertIn('python path', out)
        pcm, sr = read_wav(wav, dtype=np.int16)
        self.assertEqual(sr, 22050)
        self.assertGreater(len(pcm), sr // 2)
        self.ok('speak', 'sam', 'HH AH0 L OW1 # W ER1 L D .', '--phones', '--engine', 'python', '-o', self.p('ph.wav'))
        tf = self.p('t.txt')
        with open(tf, 'w', encoding='utf-8') as f:
            f.write('Reading from a file.')
        self.ok('speak', 'sam', '--text-file', tf, '--engine', 'python', '-o', self.p('tf.wav'))
        self.ok('speak', 'mary', 'Whisper this.', '--variant', 'Female Whisper', '--engine', 'python', '-o', self.p('w.wav'))
        self.fails('speak', 'sam', 'x', '--variant', 'Nope', '--engine', 'python', contains='no variant')
        self.fails('speak', 'sam', contains='give the text')
        self.fails('speak', 'sam', 'ZZ9 QQ', '--phones', '--engine', 'python', contains='unknown phone')

    def test_design_cheap_parameters(self):
        from voiceforge.ms import MSVoice
        out_vce = self.p('d', 'high_mike.vce')
        out = self.ok('design', 'mike', '-o', out_vce, '--name', 'VF High Mike', '--pitch', '1.2', '--speed', '0.9',
                      '--loudness', '1', '--gender', 'female', '--age', '14', '--style', 'Bright',
                      '--duration-class', 'vowel=1.1', '--variant', '{name} Phone=telephone,gain:3',
                      '--save-design', self.p('d', 'design.json'), '--report', self.p('d', 'report.json'))
        self.assertIn('VF High Mike', out)
        v = MSVoice.load(out_vce)
        self.assertEqual((v.name, v.base_pitch_hz, v.gender, v.age, v.style), ('VF High Mike', 136, 'female', 14, 'Bright'))
        self.assertNotEqual(v.guid, MSVoice.stock('mike').guid)
        self.assertIn('VF High Mike Phone', [x['mode_name'] for x in v.variants])
        with open(self.p('d', 'design.json')) as f:
            dd = json.load(f)
        self.assertEqual(dd['pitch_scale'], 1.2)
        self.assertEqual(dd['duration_scale_by_class'], {'vowel': 1.1})
        with open(self.p('d', 'report.json')) as f:
            self.assertIn('pitch', json.load(f))
        # the saved design reproduces the voice
        out2 = self.p('d2', 'again.vce')
        self.ok('design', 'mike', '--design', self.p('d', 'design.json'), '-o', out2)
        self.assertEqual(MSVoice.load(out2).base_pitch_hz, 136)
        d = self.json_of('design', 'sam', '--pitch', '1.5', '--dry-run', '--json')
        self.assertEqual(d['design']['pitch_scale'], 1.5)
        self.fails('design', 'sam', contains='give -o')

    def test_design_preset_project_output(self):
        out = self.ok('design', '--preset', 'telephone', '-o', self.p('tel.vfvoice'), '--drop-variants')
        self.assertIn('Telephone', out)
        from voiceforge.ms import project
        self.assertTrue(project.is_project(self.p('tel.vfvoice')))
        v = project.load_project(self.p('tel.vfvoice'))
        self.assertEqual(v.name, 'Mike Telephone')                       # base = the preset's (Mike)
        self.assertEqual([x['mode_name'] for x in v.variants], ['Mike Telephone on the Phone'])

    def test_variants(self):
        from voiceforge.ms import MSVoice
        d = self.json_of('variants', 'list', 'mary', '--json')
        self.assertEqual(len(d['variants']), 7)
        self.assertIn('Mary in Hall', self.ok('variants', 'list', 'mary'))
        out_vce = self.p('v', 'echo_sam.vce')
        out = self.ok('variants', 'add', 'sam', '--name', '{name} Echo', '--effect', 'space', '--effect', 'gain:2',
                      '--chr-tag', 'Echo', '--voice-name', 'VF Echo Sam', '-o', out_vce)
        self.assertIn('stock GUID', out)
        v = MSVoice.load(out_vce)
        self.assertEqual(v.name, 'VF Echo Sam')
        added = v.variant('VF Echo Sam Echo')
        self.assertEqual(added['chr_tag'], '\\Chr="Echo"\\')
        self.assertEqual(added['base_pitch_hz'], 100)                    # pinned: Sam's .cfg header says 113
        self.ok('variants', 'remove', out_vce, 'VF Echo Sam Echo', '-o', self.p('v', 'plain.vce'))
        self.assertEqual(len(MSVoice.load(self.p('v', 'plain.vce')).variants), 1)
        self.ok('variants', 'add', out_vce, '--name', 'Hidden', '--effect', 'whisper', '--hidden', '--chr-tag', 'Psst',
                '-o', self.p('v', 'hid.vce'))
        self.assertIn('hidden', self.ok('variants', 'list', self.p('v', 'hid.vce')))
        self.fails('variants', 'add', 'sam', '--name', 'X', '--effect', 'disco', '-o', self.p('v', 'x.vce'), contains='unknown effect')
        self.fails('variants', 'add', 'sam', '--name', 'X', '--effect', 'hall', contains='-o')
        self.fails('variants', 'remove', 'mary', 'Nope', '-o', self.p('v', 'y.vce'), contains='no variant')
        # a project folder is edited in place
        self.ok('decompile', out_vce, '-o', self.p('proj'))
        proj = self.p('proj', 'VF_Echo_Sam.vfvoice')
        self.ok('variants', 'add', proj, '--name', '{name} Hall', '--effect', 'hall')
        self.assertIn('VF Echo Sam Hall', self.ok('variants', 'list', proj))

    @unittest.skipIf(NEEDS_SETUP, SETUP_SKIP)
    def test_units(self):
        d = self.json_of('units', 'list', 'sam', '--phone', 'AA1', '--limit', '3', '--json')
        self.assertEqual(len(d['units']), 3)
        self.assertGreater(d['total'], 3)
        self.assertEqual(d['units'][2]['label'], 'AA1[3]')
        uid = d['units'][2]['unit']
        self.assertIn('AA1[3]', self.ok('units', 'search', 'sam', '#%d' % uid))
        self.assertIn('senone', self.ok('units', 'info', 'sam', 'AA1[3]'))
        info = self.json_of('units', 'info', 'sam', str(uid), '--json')
        self.assertEqual(len(info['track']['lsf_hz'][0]), 20)
        wav = self.p('u.wav')
        self.ok('units', 'export', 'sam', 'AA1[3]', '-o', wav, '--track', self.p('u.json'))
        pcm, sr = read_wav(wav, dtype=np.int16)
        self.assertLess(abs(len(pcm) - info['n_samples']), 0.1 * info['n_samples'])
        self.ok('units', 'export', 'sam', str(uid), '-o', self.p('u2.wav'), '--engine-defaults')
        t = self.json_of('units', 'text', 'sam', 'Hello world', '--engine', 'python', '--json')
        self.assertEqual(t['engine'], 'python')
        self.assertIn('HH', [s['phone'] for s in t['segments']])
        self.fails('units', 'info', 'sam', 'ZZ9[1]', contains='no unit labelled')
        self.fails('units', 'export', 'sam', '999999', contains='does not exist')
        rows = cli.unit_rows(cli.load_ms_voice('mary'))
        self.assertEqual(len(rows), cli.load_ms_voice('mary').inventory.n_units)

    def test_replace_unit(self):
        from voiceforge.ms import MSVoice
        sr = 22050
        t = np.arange(int(0.15 * sr)) / sr
        x = sum(np.sin(2 * np.pi * h * 130 * t) / h for h in range(1, 25)) * 5000
        wav = self.p('ee.wav')
        write_wav(wav, x.astype(np.int16), sr)
        out = self.ok('replace-unit', 'mike', 'IY1[1]', wav, '-o', self.p('r', 'mike_ee.vce'), '--name', 'VF Mike EE')
        self.assertIn('SNR', out)
        v = MSVoice.load(self.p('r', 'mike_ee.vce'))
        self.assertEqual(v.name, 'VF Mike EE')
        self.assertNotEqual(v.guid, MSVoice.stock('mike').guid)
        with open(self.p('tiny.wav'), 'wb') as f:
            f.write(write_wav(None, np.zeros(10, np.int16), sr))
        self.fails('replace-unit', 'mike', '5', self.p('tiny.wav'), '-o', self.p('r', 'x.vce'), contains='too short')
        write_wav(self.p('silent.wav'), np.zeros(5000, np.int16), sr)
        self.fails('replace-unit', 'mike', '5', self.p('silent.wav'), '-o', self.p('r', 'x.vce'), contains='silent')
        self.assertFalse(os.path.exists(self.p('r', 'x.vce')))

    def test_adapt_input_checks(self):
        empty = self.p('recs')
        os.makedirs(empty)
        write_wav(os.path.join(empty, 'a.wav'), np.zeros(2205, np.int16), 22050)      # no transcript
        msg = self.fails('adapt', 'sam', '--recordings', empty, '-o', self.p('x.vce'))
        self.assertTrue('no recordings' in msg or 'needs the original engine' in msg, msg)
        self.fails('adapt', 'sam', '--recordings', empty, '-o', self.p('x.vce'), '--strength', '5')
        recs = cli.read_recordings
        with open(os.path.join(empty, 'a.txt'), 'w', encoding='utf-8') as f:
            f.write('Hello there.')
        with self.assertRaisesRegex(cli.CLIError, 'silent'):            # a muted microphone is not a take
            recs(empty)
        t = np.arange(2205) / 22050.0
        write_wav(os.path.join(empty, 'a.wav'), (3000 * np.sin(2 * np.pi * 150 * t)).astype(np.int16), 22050)
        got = recs(empty)
        self.assertEqual([(r[2], r[1]) for r in got], [('Hello there.', 22050)])

    def test_install_writes_scripts_only(self):
        vce = self.p('i', 'vf_install_test.vce')
        self.ok('design', 'sam', '--pitch', '1.1', '--name', 'VF Install Test', '-o', vce)
        script = self.p('i', 'install_test.ps1')
        rc, out, err = run('install', vce, '-o', script)
        from voiceforge import paths as P
        if P.installed_ms_engine_dir():
            self.assertEqual(rc, 0, err)
            self.assertTrue(os.path.isfile(script))
            self.assertTrue(os.path.isfile(self.p('i', 'uninstall_vf_install_test.ps1')))
            with open(script, encoding='utf-8-sig') as f:
                text = f.read()
            self.assertIn('RunAsAdministrator', text)
            self.assertIn('TTSModeID', out)
            self.assertIn('ExecutionPolicy', out)
            d = json.loads(run('install', vce, '-o', self.p('i', 'again.ps1'), '--json')[1])
            self.assertEqual(d['kind'], 'ms-install')
        else:
            self.assertEqual(rc, 1)
            self.assertIn('not registered', err)
        self.fails('install', 'sam', contains='stock voice')
        self.fails('install', self.p('nothing.vce'), contains='not found')
        rc, out, err = run('uninstall', 'VF Voice That Was Never Installed', '-o', self.p('i', 'u.ps1'))
        self.assertEqual(rc, 1)
        if P.installed_ms_engine_dir():
            self.assertIn('uninstall error: the uninstall plan', err)         # not 'install error'
            # -o into a folder that does not exist yet: created, like every other command that writes
            deep = self.p('i', 'new', 'deeper', 'inst.ps1')
            self.ok('install', vce, '-o', deep)
            self.assertTrue(os.path.isfile(deep))
            self.assertTrue(os.path.isfile(self.p('i', 'new', 'deeper', 'uninstall_vf_install_test.ps1')))

    def test_compile_new_guid(self):
        from voiceforge.ms import MSVoice, header as hdr
        self.ok('decompile', 'sam', '-o', self.p('proj'))
        proj = self.p('proj', 'Sam.vfvoice')
        out = self.ok('compile', proj, '-o', self.p('stock.vce'))
        self.assertIn('--new-guid', out)                                   # the stock-GUID warning points at it
        d = self.json_of('compile', proj, '-o', self.p('fresh.vce'), '--new-guid', '--json')
        stock = MSVoice.stock('sam')
        v = MSVoice.load(self.p('fresh.vce'))
        self.assertEqual(v.guid, d['guid'])
        self.assertNotEqual(v.guid, stock.guid)
        self.assertEqual(d['old_guid'], stock.guid)
        self.assertFalse(cli.stock_guid_reused(v))
        stock_var = {(x.get('new_mode_guid') or '').lower() for x in stock.variants}
        for var in v.variants:
            self.assertEqual(var['mode_guid'].lower(), v.guid.strip('{}').lower())      # rebound to the new GUID
            g = (var.get('new_mode_guid') or hdr.NULL_GUID).lower()
            self.assertTrue(g == hdr.NULL_GUID or g not in stock_var)
        self.assertEqual(v.validate(strict=False), [])
        with open(os.path.join(proj, 'voice.json'), encoding='utf-8') as f:       # the project is not changed
            self.assertEqual(json.load(f)['identity']['guid'].lower(), stock.guid.lower())

    def test_messages_do_not_mislead(self):
        vce = self.p('m', 'base.vce')
        self.ok('design', 'mary', '--pitch', '1.05', '--name', 'VF Msg Test', '-o', vce)
        with open(vce, 'rb') as f:
            before = f.read()
        out = self.fails('variants', 'add', vce, '--name', 'X', '--effect', 'hall', contains='give -o')
        self.assertNotIn('added variant', out)                             # checked before any work
        with open(vce, 'rb') as f:
            self.assertEqual(f.read(), before)
        self.fails('design', 'sam', '--dry-run', '--seed', '-1', contains='seed must be')
        self.fails('design', 'sam', '--breathiness', '0.3', '--seed', '-1', '-o', self.p('m', 'seed.vce'), contains='seed')
        self.assertFalse(os.path.exists(self.p('m', 'seed.vce')))

    def test_design_from_presets_json(self):
        js = self.p('child.json')
        with open(js, 'w', encoding='utf-8') as f:
            f.write(self.ok('presets', 'child', '--json'))
        out = self.ok('design', '--design', js, '--dry-run')                # BASE comes from the preset file
        self.assertIn('Mary Child from Mary', out)
        self.assertEqual(cli.design_file_info(js)[1]['base'], 'mary')
        self.assertIn('Mike', self.ok('design', 'mike', '--design', js, '--dry-run'))      # an explicit BASE wins

    def test_embedded_variants_need_fmt_v2(self):
        from voiceforge.ms import MSVoice
        out = self.fails('variants', 'add', 'sam', '--name', '{name} Emb', '--effect', 'hall', '--embedded',
                         '-o', self.p('e', 'x.vce'), contains='FMT_V1')
        self.assertNotIn('added variant', out)
        self.assertFalse(os.path.exists(self.p('e', 'x.vce')))
        self.ok('variants', 'add', 'mary', '--name', '{name} Emb', '--effect', 'hall', '--embedded', '-o', self.p('e', 'm.vce'))
        self.assertEqual([x['mode_name'] for x in MSVoice.load(self.p('e', 'm.vce')).embedded_variants], ['Mary Custom Emb'])
        # an FMT_V1 voice that already holds one (made through the library API): snippet / speak refuse it
        v = MSVoice.stock('sam').clone(name='VF Emb Sam')
        v.add_variant('VF Emb Sam Hall', [], embedded=True)
        v.save(self.p('e', 'sam_emb.vce'))
        self.fails('snippet', self.p('e', 'sam_emb.vce'), '--variant', 'VF Emb Sam Hall', contains='FMT_V1')
        self.fails('speak', self.p('e', 'sam_emb.vce'), 'Hi', '--variant', 'VF Emb Sam Hall', '--engine', 'python',
                   '-o', self.p('e', 'x.wav'), contains='ignores such variants')

    def test_set_identity_is_checked_and_atomic(self):
        v = cli.load_ms_voice('mike').clone(name='VF Ident CLI')
        guid, speaker = v.guid, v.speaker
        for kw in ({'name': 'Голос'}, {'speaker': 'S' * 300}, {'style': 'T' * 262},
                   {'name': 'OK name', 'gender': 'robot'}, {'name': 'OK name', 'age': 'old'}, {'name': '  '},
                   {'name': 'OK name', 'base_pitch_hz': 5}):
            with self.assertRaises(cli.CLIError, msg=str(kw)):
                cli.set_identity(v, new_guid=True, **kw)
            self.assertEqual((v.name, v.guid, v.speaker), ('VF Ident CLI', guid, speaker), kw)
        self.assertIsNone(cli.identity_problem('style', 'Г'))          # a non-ANSI style is only a warning
        # plain wording with the label the user sees, not the internal field name
        with self.assertRaisesRegex(cli.CLIError, r'^Base pitch must be between 30 and 1000 Hz \(got 5000\)'):
            cli.set_identity(v, base_pitch_hz=5000)
        with self.assertRaisesRegex(cli.CLIError, r'^Age must be between 0 and 200'):
            cli.set_identity(v, age=300)
        # base speed alone is a reference value; retime=True changes the durations as well
        dur0 = [r.dur_mean for r in v.senones.records]
        notes = cli.set_identity(v, base_speed_wpm=200)
        self.assertTrue(any('reference value' in n for n in notes), notes)
        self.assertEqual([r.dur_mean for r in v.senones.records], dur0)
        v.base_speed_wpm = 170
        notes = cli.set_identity(v, base_speed_wpm=255, retime=True)
        ratio = np.mean([r.dur_mean / d for r, d in zip(v.senones.records, dur0)])
        self.assertAlmostEqual(ratio, 170 / 255, places=2)
        self.assertLessEqual(abs(v.base_speed_wpm - 255), 2)
        self.assertEqual(v.cfg_header['base_speed_wpm'], v.base_speed_wpm)
        with self.assertRaisesRegex(cli.CLIError, 'duration factor'):
            cli.set_identity(v, base_speed_wpm=3000, retime=True)

    def test_adapt_summary_lines(self):
        rep = {'estimates': [{'weight': 1, 'f0_ratio': 1.7}], 'global': {'f0_ratio': 1.72, 'alpha': 1.23},
               'measured': [{'text': 'Hello there.', 'recording': {'f0_median_hz': 180.0}, 'base': {'f0_median_hz': 100.0},
                             'adapted': {'f0_median_hz': 178.0}, 'cepstral_distance_base': 1.0,
                             'cepstral_distance_adapted': 0.9}]}
        lines = cli.adapt_summary_lines(rep)
        self.assertIn('f0_ratio=1.72', lines[0])
        self.assertIn('adapted 178', lines[1])
        self.assertEqual(cli.adapt_summary_lines({}), [])

    def test_snippet(self):
        out = self.ok('snippet', '{12345678-1234-1234-1234-123456789ABC}')
        self.assertIn('TTSModeID = "{12345678-1234-1234-1234-123456789ABC}"', out)
        self.assertIn('ActiveXObject', self.ok('snippet', 'mary', '--variant', 'Mary in Hall', '--language', 'jscript'))
        self.fails('snippet', 'sam', '--variant', 'Sam Whisper', contains='hidden')


@unittest.skipUnless(HAVE_STOCK and not FAST, 'slow: unpacks an installer with the pure-Python LZX decoder')
class TestUnpack(CLITestCase):
    def test_unpack_one_installer(self):
        pack = paths.pack_root()
        exe = os.path.join(pack, 'MS Voices', 'vSamVoiceInstaller.exe') if pack else None
        if not exe or not os.path.isfile(exe):
            self.skipTest('installer not found')
        d = self.json_of('unpack', exe, '--list', '--json')
        self.assertIn('sam.vce', [f['name'].lower() for f in d[0]['files']])
        self.ok('unpack', exe, '-o', self.tmp)
        self.assertTrue(os.path.isfile(self.p('vSamVoiceInstaller', 'sam.vce')))
        self.assertIn('already holds', self.ok('unpack', pack, '-o', self.tmp))
        self.fails('unpack', self.p('nothing'), contains='not found')


@unittest.skipUnless(_have_lh(), 'the L&H voices are not available')
class TestLHCommands(CLITestCase):
    def test_list_info(self):
        rows = self.json_of('lh', 'list', '--json')
        self.assertEqual(len(rows), 18)
        self.assertIn('lh:eng:male', [r['id'] for r in rows])
        d = self.json_of('lh', 'info', 'eng:female', '--json')
        self.assertEqual((d['lang'], d['gender']), ('eng', 'female'))
        self.assertEqual(len(d['speakers']), 9)
        self.assertIn('speaker presets', self.ok('info', 'lh:ged:male'))
        self.assertIn('OK', self.ok('validate', 'lh:eng:male'))

    def test_design_and_build(self):
        from voiceforge.lh import VoiceFont
        dll = self.p('Engvm160_test.dll')
        out = self.ok('lh', 'design', 'lh:eng:male', '--pitch-semitones', '2', '--speaker-rate', '-1', '--vq', 'tilt=0.9',
                      '--pitch-table', '1.05', '-o', dll, '--save-design', self.p('lhd.json'))
        self.assertIn('patched voice DLL', out)
        vf = VoiceFont.load(dll)
        orig = VoiceFont.load(paths.lh_voice_dlls()['eng']['male'])
        self.assertEqual(vf.speakers[0]['rate'], -1)
        self.assertEqual(vf.speakers[0]['pitch'], orig.speakers[0]['pitch'] + 8)
        self.assertAlmostEqual(vf.voice_quality[0]['tilt'], 0.9, places=5)
        with open(self.p('lhd.json')) as f:
            self.assertEqual(json.load(f)['pitch_semitones'], 2.0)
        self.ok('lh', 'design', 'lh:eng:male', '--design', self.p('lhd.json'), '-o', self.p('again.dll'))
        self.fails('lh', 'design', 'lh:eng:male', '-o', self.p('n.dll'), contains='nothing to change')
        self.fails('lh', 'design', 'lh:eng:male', '--vq', 'wobble=1', '-o', self.p('n.dll'), contains='unknown voice-quality')
        self.fails('lh', 'design', 'lh:ged:male', '--vq', 'tilt=0.9', '-o', self.p('n.dll'), contains='voice-quality')
        self.fails('lh', 'design', 'lh:eng:male', '--speaker-rate', '40', '-o', self.p('n.dll'))
        src = paths.lh_voice_dlls()['eng']['male']
        self.fails('lh', 'design', 'lh:eng:male', '--gain', '1', '-o', src, contains='refusing to overwrite')

    def test_decompile_and_build_from_export(self):
        from voiceforge.lh import VoiceFont
        out = self.ok('decompile', 'lh:dun:female', '-o', self.p('exp'), '--wavs', 'first:2')
        self.assertIn('segments', out)
        stem = 'Dunvf160'
        with open(self.p('exp', stem + '.voicefont.json'), encoding='utf-8') as f:
            info = json.load(f)
        info['speakers'][0]['pitch'] += 4
        with open(self.p('exp', stem + '.voicefont.json'), 'w', encoding='utf-8') as f:
            json.dump(info, f)
        self.assertEqual(len([n for n in os.listdir(self.p('exp', stem + '_wav'))]), 2)
        self.ok('lh', 'build', 'lh:dun:female', self.p('exp'), '-o', self.p('Dunvf160_new.dll'))
        self.assertEqual(VoiceFont.load(self.p('Dunvf160_new.dll')).speakers[0]['pitch'], info['speakers'][0]['pitch'])
        self.fails('lh', 'build', 'lh:eng:male', self.p('exp'), '-o', self.p('z.dll'), contains='exported from another voice')

    def test_python_preview(self):
        wav = self.p('py.wav')
        self.ok('lh', 'speak', 'lh:eng:male', '--engine', 'python', '-o', wav)
        pcm, sr = read_wav(wav, dtype=np.int16)
        self.assertEqual(sr, 11025)
        self.assertGreater(len(pcm), 1000)
        self.fails('lh', 'speak', 'lh:eng:male', 'Hello', '--engine', 'python', '-o', wav, contains='phones only')


# =============================================================================================
@unittest.skipUnless(HAVE_STOCK and _engine(), 'needs the original MS engine (sapi4render)')
class TestEngineCommands(CLITestCase):
    def test_speak_engine_paths(self):
        wav = self.p('hall.wav')
        out = self.ok('speak', 'mary', 'Hello from the hall.', '--variant', 'Mary in Hall', '--engine', 'engine', '-o', wav)
        self.assertIn('engine path', out)
        out = self.ok('speak', 'sam', 'Psst, a secret.', '--variant', 'Sam Whisper', '--engine', 'engine', '-o', self.p('w.wav'))
        self.assertIn('engine path', out)
        out = self.ok('speak', 'mike', 'Hybrid rendering.', '--engine', 'hybrid', '-o', self.p('h.wav'))
        self.assertIn('hybrid path', out)
        t = self.json_of('units', 'text', 'sam', 'Hello world', '--json')
        self.assertEqual(t['engine'], 'hybrid')
        self.assertEqual([s['unit'] for s in t['segments'] if s['unit']][:4], [263, 2927, 521, 2432])

    def test_adapt_end_to_end(self):
        from voiceforge.ms import MSVoice
        rec = self.p('recs')
        os.makedirs(rec)
        text = 'Please bring seven small boxes of fresh bread to the kitchen.'
        self.ok('speak', 'mary', text, '--engine', 'engine', '-o', os.path.join(rec, 'one.wav'))
        with open(os.path.join(rec, 'one.txt'), 'w', encoding='utf-8') as f:
            f.write(text)
        out = self.ok('adapt', 'sam', '--recordings', rec, '-o', self.p('a', 'adapted.vce'), '--name', 'VF Adapted Test',
                      '--report', self.p('a', 'report.json'))
        self.assertIn('estimated: f0_ratio=', out)
        self.assertIn('cepstral distance', out)
        v = MSVoice.load(self.p('a', 'adapted.vce'))
        self.assertEqual(v.name, 'VF Adapted Test')
        self.assertGreater(v.base_pitch_hz, 130)                         # moved towards Mary
        with open(self.p('a', 'report.json')) as f:
            self.assertIn('measured', json.load(f))

    def test_design_preview_and_variant_in_engine(self):
        vce = self.p('robot', 'vf_robot.vce')
        out = self.ok('design', '--preset', 'robot', '--name', 'VF Robot', '-o', vce, '--preview', 'I am a robot.')
        self.assertIn('engine path', out)
        self.assertTrue(os.path.isfile(self.p('robot', 'vf_robot_preview.wav')))
        out = self.ok('speak', vce, 'Beep boop.', '--variant', 'VF Robot Robot', '--engine', 'engine', '-o', self.p('rr.wav'))
        self.assertIn('engine path', out)


@unittest.skipUnless(_harness(), 'needs the L&H voices and tools/vfharness')
class TestHarnessCommands(CLITestCase):
    def test_lh_phones_and_design_preview(self):
        wav = self.p('mama.wav')
        out = self.ok('lh', 'speak', 'lh:eng:male', "#'mama#", '--phones', '-o', wav, '--effect', 'robot')
        self.assertIn('vfharness', out)
        dll = self.p('Engvf160_x.dll')
        out = self.ok('lh', 'design', 'lh:eng:female', '--formant', '1.1', '-o', dll, '--preview')
        self.assertTrue(os.path.isfile(self.p('Engvf160_x_preview.wav')))
        self.assertTrue(os.path.isfile(self.p('Engvf160_x_original.wav')))
        a, _ = read_wav(self.p('Engvf160_x_preview.wav'), dtype=np.int16)
        b, _ = read_wav(self.p('Engvf160_x_original.wav'), dtype=np.int16)
        self.assertFalse(len(a) == len(b) and np.array_equal(a, b))

    def test_lh_no_audio_is_an_error(self):
        out = self.fails('lh', 'speak', 'lh:eng:male', '#', '--phones', '-o', self.p('empty.wav'))
        self.assertTrue('no audio' in out or 'nothing to speak' in out, out)
        self.assertNotIn('wrote', out)
        self.assertFalse(os.path.exists(self.p('empty.wav')))

    def test_lh_text_route(self):
        if not paths.installed_lh_dir():
            self.skipTest('the L&H TTS3000 runtime is not installed')
        wav = self.p('text.wav')
        out = self.ok('speak', 'lh:eng:male', 'Good morning.', '-o', wav)
        # the message names the route that really rendered (it used to say SAPI 4 for both)
        from voiceforge.cli import lh_dll_path
        from voiceforge.engines import lhharness
        if lhharness.direct_available(lh_dll_path('lh:eng:male')):
            self.assertIn('tools/lhtext', out)
            self.assertNotIn('SAPI 4', out)
        else:
            self.assertIn('SAPI 4', out)
        pcm, sr = read_wav(wav, dtype=np.int16)
        self.assertGreater(len(pcm), sr // 4)


# =============================================================================================
# round 3: extreme mode, effects, Fantasia X, speech editor, morph, dictionaries, MS Agent, singing
# =============================================================================================
class TestRound3Commands(CLITestCase):
    COMMANDS = [['limits'], ['fx'], ['fx', 'list'], ['fx', 'presets'], ['fx', 'apply'], ['fx', 'say'],
                ['fantasiax'], ['fantasiax', 'modes'], ['fantasiax', 'preview'], ['fantasiax', 'install-script'],
                ['fantasiax', 'starter'], ['fantasiax', 'snippet'], ['timeline'], ['timeline', 'make'],
                ['timeline', 'transfer'], ['timeline', 'edit'], ['timeline', 'render'], ['timeline', 'words'],
                ['morph'], ['adapt-script']]

    def setUp(self):
        super().setUp()
        from voiceforge import limits
        limits.set_extreme(False)
        self.addCleanup(limits.set_extreme, False)
        self._lex = os.environ.get('VOICEFORGE_LEXICON_DIR')
        os.environ['VOICEFORGE_LEXICON_DIR'] = self.p('lex')
        self.addCleanup(self._restore_lex)

    def _restore_lex(self):
        if self._lex is None:
            os.environ.pop('VOICEFORGE_LEXICON_DIR', None)
        else:
            os.environ['VOICEFORGE_LEXICON_DIR'] = self._lex

    def tone_wav(self, name='in.wav', seconds=0.6, rate=22050):
        t = np.arange(int(seconds * rate)) / rate
        path = self.p(name)
        write_wav(path, (5000 * np.sin(2 * np.pi * 180 * t)).astype(np.int16), rate)
        return path

    def test_every_command_has_help(self):
        for c in self.COMMANDS:
            rc, out, err = run(*(c + ['--help']))
            self.assertEqual(rc, 0, c)
            self.assertIn('usage: voiceforge', out, c)
            self.assertIn('--extreme', out, c)
        for name in ('lexicon', 'agent', 'sing', 'wavesynth'):     # their own command lines, handed over
            rc, out, err = run(name, '--help')
            self.assertEqual(rc, 0, name)
            self.assertIn('usage:', out, name)
        rc, out, err = run('--help')
        for name in ('fx', 'fantasiax', 'timeline', 'morph', 'lexicon', 'agent', 'sing', 'wavesynth', 'limits',
                     'adapt-script'):
            self.assertIn(name, out)

    def test_extreme_flag(self):
        from voiceforge import limits
        out = self.ok('limits', 'ms')
        self.assertIn('ms.pitch_scale', out)
        self.assertIn('extreme values mode is off', out)
        self.assertFalse(limits.extreme())
        out = self.ok('--extreme', 'limits', 'truvoice')
        self.assertIn('ON for this command', out)
        self.assertIn('truvoice.base_speed', out)
        limits.set_extreme(False)
        d = self.json_of('limits', '--extreme', '--json')               # after the command, too
        self.assertTrue(d['extreme'])
        self.assertIn('crash', d['tiers'])
        limits.set_extreme(False)
        self.fails('limits', 'nosuchengine', contains='unknown engine')
        # a design past the normal limits needs --extreme (checked on Sam: not without the stock voices)
        if HAVE_STOCK:
            self.fails('design', 'sam', '--pitch', '8', '--dry-run', contains='extreme mode allows')
            out = self.ok('--extreme', 'design', 'sam', '--pitch', '8', '--dry-run')
            self.assertIn('extreme = True', out)

    def test_set_identity_follows_extreme_mode(self):
        from voiceforge import limits
        if not HAVE_STOCK:
            self.skipTest('pack not available')
        v = cli.load_ms_voice('sam')
        with self.assertRaises(cli.CLIError):
            cli.set_identity(v, base_pitch_hz=3000)
        with self.assertRaises(cli.CLIError):
            cli.set_identity(v, age=300)
        with limits.extreme_mode(True):
            cli.set_identity(v, base_pitch_hz=3000, age=300)
        self.assertEqual((v.base_pitch_hz, v.age), (3000, 300))

    def test_fx_list_presets_apply(self):
        out = self.ok('fx', 'list')
        self.assertIn('vibrato', out)
        self.assertIn('autotune', out)
        rows = self.json_of('fx', 'list', '--json')
        self.assertTrue(any(r['name'] == 'chorus' for r in rows))
        out = self.ok('fx', 'presets')
        self.assertIn('Laughing', out)
        d = self.json_of('fx', 'presets', 'laughing', '--json')
        self.assertEqual(d['name'], 'Laughing')
        self.assertTrue(d['chain'])
        self.fails('fx', 'presets', 'no such preset', contains='unknown effect preset')
        src = self.tone_wav()
        dst = self.p('out.wav')
        d = self.json_of('fx', 'apply', src, '--effect', 'vibrato:depth=60,rate=5.5', '--effect', 'telephone', '-o', dst,
                         '--json')
        self.assertEqual([e['effect'] for e in d['chain']], ['vibrato', 'telephone'])
        self.assertGreater(d['live_latency_ms'], 0)
        x, _ = read_wav(src, dtype=np.int16)
        y, sr = read_wav(dst, dtype=np.int16)
        self.assertEqual(len(x), len(y))                                  # effects keep the length
        self.assertFalse(np.array_equal(x, y))
        self.ok('fx', 'apply', src, '--preset', 'Robot monotone in A', '-o', self.p('robot.wav'))
        chain = self.p('chain.json')
        with open(chain, 'w', encoding='utf-8') as f:
            json.dump([{'effect': 'bitcrush', 'bits': 6}], f)
        self.ok('fx', 'apply', src, '--chain', chain, '-o', self.p('crush.wav'))
        self.fails('fx', 'apply', src, '-o', self.p('x.wav'), contains='--preset')
        self.fails('fx', 'apply', src, '--effect', 'nosuchfx', '-o', self.p('x.wav'))
        self.fails('fx', 'apply', src, '--effect', 'vibrato:depth', '-o', self.p('x.wav'), contains='KEY=VALUE')

    def test_fantasiax_modes_and_scripts(self):
        out = self.ok('fantasiax', 'modes')
        self.assertIn('Fantasia X', out)
        rows = self.json_of('fantasiax', 'modes', '--json')
        self.assertGreaterEqual(len(rows), 1)
        cfg = self.p('fx.json')
        self.ok('fantasiax', 'starter', '-o', cfg)
        self.assertTrue(os.path.isfile(cfg))
        snippet = self.ok('fantasiax', 'snippet', rows[0]['name'], '--config', cfg)
        self.assertIn('TTSModeID', snippet)
        from voiceforge import fantasiax
        if fantasiax.dll_path(build=False) is None:
            return
        out_dir = self.p('scripts')
        out = self.ok('fantasiax', 'install-script', '--config', cfg, '--out-dir', out_dir)
        self.assertIn('never runs it', out)
        self.assertTrue(os.path.isfile(os.path.join(out_dir, 'Install-FantasiaX.ps1')))

    def test_fantasiax_kit_progress(self):
        """The laughing / crying styles render the voice's syllable kit on first use (about ten seconds):
        the CLI says so on stderr, every 10 syllables, and not with --quiet."""
        from types import SimpleNamespace
        self.assertIsNone(cli.kit_progress(SimpleNamespace(quiet=True)))
        cb = cli.kit_progress(SimpleNamespace())
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for d in range(1, 41):
                cb(d, 40)
        lines = err.getvalue().splitlines()
        self.assertEqual([ln.split(': ')[-1] for ln in lines], ['1 of 40', '10 of 40', '20 of 40', '30 of 40', '40 of 40'])
        from voiceforge import fantasiax as FX
        cfg = self.p('fx_kit.json')
        self.ok('fantasiax', 'starter', '-o', cfg)

        def fake_render(*a, **kw):
            kw['kit_progress'](40, 40)
            return SimpleNamespace(pcm=np.zeros(100, np.int16), rate=22050)
        with mock.patch.object(FX, 'render', side_effect=fake_render) as r:
            rc, out, err = run('fantasiax', 'say', '--config', cfg, '-o', self.p('k.wav'),
                               FX.load_config(cfg).modes[0].name, 'Ha ha.')
        self.assertEqual(rc, 0, err)
        self.assertIn('40 of 40', err)
        self.assertTrue(callable(r.call_args[1]['kit_progress']))

    def test_delegated_commands(self):
        out = self.ok('lexicon', 'where')
        self.assertIn('microsoft', out)
        self.assertIn(self.p('lex'), out)                                 # the test folder, never the real one
        self.ok('lexicon', 'add', 'microsoft', 'Zorbly', 'Z AO1 R B L IY0')
        out = self.ok('lexicon', 'ls', 'microsoft')                       # alias of list
        self.assertIn('ZORBLY', out)
        out = self.ok('--extreme', 'sing', '--list')
        self.assertIn('ode_to_joy', out)
        rc, out, err = run('agent', 'lwv', '--help')                      # alias of lwv-info
        self.assertEqual(rc, 0)
        self.assertIn('lwv-info', out)
        self.assertEqual(run('lexicon', 'frobnicate')[0], 2)

    def test_new_options_parse(self):
        p = cli.build_parser()
        a = p.parse_args(['adapt', 'sam', '--recordings', 'd', '-o', 'x.vce', '--blend', '0.5', '--quality-threshold',
                          '0.7', '--no-noise-gate', '--no-smooth-joins', '--workers', '2'])
        self.assertEqual((a.blend, a.quality_threshold, a.no_noise_gate, a.no_smooth_joins, a.workers),
                         (0.5, 0.7, True, True, 2))
        a = p.parse_args(['install', 'x.vce', '--confirm-crash', '2'])
        self.assertEqual(a.confirm_crash, 2)
        a = p.parse_args(['lh', 'install', 'x.dll', '--confirm-crash', '2'])
        self.assertEqual(a.confirm_crash, 2)
        a = p.parse_args(['timeline', 'edit', 'l.json', '--word-pitch', 'hello=1.2', '--emphasis', 'you'])
        self.assertEqual((a.word_pitch, a.emphasis), (['hello=1.2'], ['you']))
        self.assertEqual(cli._parse_effect_spec('vibrato:depth=60,rate=5.5,shape=sine'),
                         {'effect': 'vibrato', 'depth': 60.0, 'rate': 5.5, 'shape': 'sine'})

    @unittest.skipUnless(HAVE_STOCK, 'pack not available')
    def test_install_refuses_crash_values_unless_confirmed(self):
        from voiceforge import install
        calls = []

        def plan(src, **kw):
            calls.append(kw.get('confirm_crash'))
            pl = install.InstallPlan(kind='ms-install', item_id='x', target_dir=None)
            if kw.get('confirm_crash') != 2:
                pl.errors.append('this voice uses values known to crash the original engine; confirm twice '
                                 '(confirm_crash=2)')
            return pl
        vce = self.p('v.vce')
        cli.load_ms_voice('sam').clone(name='Crashy').save(vce)
        from unittest import mock
        with mock.patch.object(install, 'plan_install_ms', side_effect=plan), \
                mock.patch.object(install, 'write_install_script', side_effect=lambda p, path, **k: path), \
                mock.patch.object(install, 'write_uninstall_script', side_effect=lambda p, path, **k: path):
            self.fails('install', vce, '-o', self.p('i.ps1'), contains='known to crash')
            self.ok('install', vce, '-o', self.p('i.ps1'), '--confirm-crash', '2')
        self.assertEqual(calls, [0, 2])

    def test_character_install_takes_confirm_crash(self):
        """Round-3 review: 'character install' had no --confirm-crash, so crash-tier characters could never be
        installed from the command line; it now passes the value through like 'voiceforge install'."""
        from unittest import mock
        from voiceforge import character as C
        from voiceforge import cli_character
        args = cli.build_parser().parse_args(['character', 'install', 'x.vfchar', '--confirm-crash', '2'])
        self.assertEqual(args.confirm_crash, 2)
        seen = []

        def plan(cv, built, confirm_crash=0):
            seen.append(confirm_crash)
            return None
        with mock.patch.object(cli_character, '_load_built', return_value=(mock.Mock(name='cv'), {'agent': {}})), \
                mock.patch.object(C, 'install_plan', side_effect=plan):
            self.ok('character', 'install', 'x.vfchar', '--confirm-crash', '2')
            self.ok('character', 'install', 'x.vfchar')
            self.ok('character', 'install', 'x.vfchar', '--confirm-crash', '--confirm-crash')
        self.assertEqual(seen, [2, 0, 2])


class TestWaveSynthCommands(CLITestCase):
    """``voiceforge wavesynth``: presets, settings, voice files, and speaking a saved phone line (no engine)."""

    def line_file(self):
        from voiceforge import wavesynth as W
        ln = W.PhoneLine.from_phones([('', 0.05), ('HH', 0.07), ('AH0', 0.06), ('L', 0.06), ('OW1', 0.25),
                                      ('', 0.05)], words=[('hello', [1, 2, 3, 4])], text='Hello.')
        path = self.p('hello.line.json')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(ln.to_dict(), f)
        return path

    def test_presets_and_settings(self):
        from voiceforge import wavesynth as W
        out = self.ok('wavesynth', 'presets')
        for name in W.PRESETS:
            self.assertIn(name, out)
        out = self.ok('wavesynth', 'presets', 'old-timer')
        self.assertIn('shaky_on=True', out)
        d = self.json_of('wavesynth', 'presets', 'Robot', '--json')
        self.assertEqual((d['name'], d['settings']['ring_on']), ('Robot', True))
        self.assertEqual(len(self.json_of('wavesynth', 'presets', '--json')), len(W.PRESETS))
        rows = self.json_of('wavesynth', 'settings', '--json')
        self.assertEqual([r['key'] for r in rows], [p.key for p in W.PARAMS])
        self.assertIn('vibrato_depth', self.ok('wavesynth', 'settings'))
        self.fails('wavesynth', 'presets', 'Laser', contains='no preset called')

    def test_save_a_voice(self):
        from voiceforge import wavesynth as W
        path = self.p('tin.wsv')
        self.ok('wavesynth', 'save', path, '--preset', 'Robot', '--set', 'pitch=80', '--set', 'echo_on=on',
                '--name', 'Tin man')
        v, name = W.load_voice(path)
        self.assertEqual((name, v['pitch'], v['echo_on'], v['ring_on']), ('Tin man', 80.0, True, True))
        self.ok('wavesynth', 'save', self.p('tin2.wsv'), '--voice', path, '--reader', 'mary')
        v2, name2 = W.load_voice(self.p('tin2.wsv'))
        self.assertEqual((name2, v2['reader'], v2['pitch']), ('tin2', 'mary', 80.0))
        self.fails('wavesynth', 'save', self.p('x.wsv'), '--set', 'laser_eyes=on', contains='unknown wave synth')
        self.fails('wavesynth', 'save', self.p('x.wsv'), '--set', 'pitch', contains='KEY=VALUE')
        self.fails('wavesynth', 'save', self.p('x.wsv'), '--set', 'method=laser', contains='method must be')
        self.fails('wavesynth', 'save', self.p('x.wsv'), '--voice', self.p('missing.wsv'))

    def test_speak_a_saved_line(self):
        from voiceforge.agent import lwv
        line = self.line_file()
        d = self.json_of('wavesynth', 'speak', '--line', line, '--preset', 'Chip', '-o', self.p('hi.wav'),
                         '--lwv', self.p('hi.lwv'), '--json')
        pcm, rate = read_wav(d['output'], dtype=np.int16)
        self.assertEqual(rate, 11025)
        self.assertGreater(int(np.max(np.abs(pcm))), 3000)
        self.assertEqual(lwv.validate_lwv(d['lwv']), [])
        out = self.ok('wavesynth', 'speak', '--line', line, '--set', 'tremolo_on=on', '-o', self.p('t.wav'))
        self.assertIn('tremolo', out)
        a = read_wav(self.p('t.wav'), dtype=np.int16)[0]
        self.ok('wavesynth', 'speak', '--line', line, '--set', 'tremolo_on=on', '--seed', '7', '-o', self.p('u.wav'))
        self.assertTrue(np.array_equal(a, read_wav(self.p('u.wav'), dtype=np.int16)[0]))
        self.fails('wavesynth', 'speak', '-o', self.p('n.wav'), contains='give the text')
        self.fails('wavesynth', 'speak', '--line', self.p('missing.json'), '-o', self.p('n.wav'))

    @unittest.skipIf(NEEDS_SETUP, SETUP_SKIP)
    def test_speak_text_offline(self):
        d = self.json_of('wavesynth', 'speak', 'Hello there.', '--engine', 'python', '--preset', 'Toy',
                         '-o', self.p('h.wav'), '--json')
        self.assertEqual(d['rate'], 8000)
        self.assertEqual(d['reader'], 'sam')
        d = self.json_of('wavesynth', 'line', 'Hello there.', '--engine', 'python', '--reader', 'mike',
                         '-o', self.p('h.line.json'), '--json')
        self.assertGreater(d['phones'], 4)
        self.ok('wavesynth', 'speak', '--line', self.p('h.line.json'), '-o', self.p('h2.wav'))


class TestCrashConfirmation(CLITestCase):
    """Installing values known to crash the original engine needs two confirmations (ROADMAP.md D.3): on
    the command line --confirm-crash given twice (the older --confirm-crash 2 still works), with a
    warning when it goes ahead, and never the library's 'confirm_crash=2' wording (round-3 release
    review: 'voiceforge fantasiax install-script' had no way to confirm at all)."""

    FOUND = ['F1 of mode "Raspy" is +700 % (TruVoice crashes past +540 %)']

    def plan_ms(self, src, **kw):
        from voiceforge import install, limits
        self.calls.append(kw.get('confirm_crash'))
        pl = install.InstallPlan(kind='ms-install', item_id='x', target_dir=self.p('engine'))
        errs = limits.require_crash_confirmation(self.FOUND, kw.get('confirm_crash', 0), 'this voice')
        pl.errors += errs
        if not errs:
            pl.warnings.append('installing values known to crash the original engine (confirmed twice): ' + self.FOUND[0])
        return pl

    def setUp(self):
        super().setUp()
        self.calls = []

    def test_parser_counts_the_option(self):
        p = cli.build_parser()
        for argv, want in ((['install', 'x.vce'], 0), (['install', 'x.vce', '--confirm-crash'], 1),
                           (['install', '--confirm-crash', '--confirm-crash', 'x.vce'], 2),
                           (['install', 'x.vce', '--confirm-crash', '2'], 2),
                           (['install', 'x.vce', '--confirm-crash=2'], 2),
                           (['install', 'x.vce', '--confirm-crash', '1'], 1),
                           (['lh', 'install', 'x.dll', '--confirm-crash', '--confirm-crash'], 2),
                           (['fantasiax', 'install-script', '--confirm-crash', '--confirm-crash'], 2),
                           (['fantasiax', 'install-script'], 0),
                           (['character', 'install', 'b', '--confirm-crash', '--confirm-crash'], 2)):
            self.assertEqual(p.parse_args(argv).confirm_crash, want, argv)
        a = p.parse_args(['install', '--confirm-crash', 'x.vce'])            # the voice is not taken as a count
        self.assertEqual((a.voice, a.confirm_crash), ('x.vce', 1))
        self.assertEqual(cli.expand_confirm_crash(['a', '--confirm-crash', '7', '--', '--confirm-crash', '2']),
                         ['a', '--confirm-crash', '--confirm-crash', '--', '--confirm-crash', '2'])
        _, out, _ = run('install', '--help')
        self.assertIn('--confirm-crash --confirm-crash', ' '.join(out.split()))

    def test_install_needs_it_twice(self):
        from unittest import mock
        from voiceforge import install
        vce = self.p('v.vce')
        with open(vce, 'wb') as f:
            f.write(b'not read: the plan is mocked')
        with mock.patch.object(install, 'plan_install_ms', side_effect=self.plan_ms), \
                mock.patch.object(install, 'write_install_script', side_effect=lambda p, path, **k: path), \
                mock.patch.object(install, 'write_uninstall_script', side_effect=lambda p, path, **k: path):
            out = self.fails('install', vce, '-o', self.p('i.ps1'), contains='known to crash')
            self.assertNotIn('confirm_crash', out)
            self.assertIn('--confirm-crash --confirm-crash', out)
            out = self.fails('install', vce, '-o', self.p('i.ps1'), '--confirm-crash', contains='given only once')
            self.assertNotIn('confirm_crash', out)
            rc, out, err = run('install', vce, '-o', self.p('i.ps1'), '--confirm-crash', '--confirm-crash')
            self.assertEqual(rc, 0, err)
            self.assertIn('WARNING: you confirmed twice', err)
            self.assertIn('uninstall_v.ps1', err)                       # how to take it out again
            rc, out, err2 = run('install', vce, '-o', self.p('i.ps1'), '--confirm-crash', '2')
            self.assertEqual(rc, 0, err2)
            self.assertIn('WARNING: you confirmed twice', err2)
            rc, out, err3 = run('-q', 'install', vce, '-o', self.p('i.ps1'), '--confirm-crash', '--confirm-crash')
            self.assertEqual(rc, 0, err3)
        self.assertEqual(self.calls, [0, 1, 2, 2, 2])

    def _fx_write_scripts(self, cfg, out_dir=None, target_dir=None, dll=None, extreme=False, confirm_crash=0,
                          kits=True, kit_progress=None):
        from voiceforge import fantasiax as FX, limits
        from voiceforge.errors import InstallError
        self.calls.append(confirm_crash)
        plan = FX.FantasiaXPlan(kind='fantasiax-install', item_id=FX.ITEM_ID, target_dir=self.p('target'))
        errs = limits.require_crash_confirmation(self.FOUND, confirm_crash, 'this Fantasia X voice')
        if errs:
            raise InstallError('cannot plan the Fantasia X install:\n  ' + '\n  '.join(errs))
        plan.warnings.append('installing a base voice with values known to crash the original engine (confirmed '
                             'twice): ' + self.FOUND[0])
        return self.p('Install-FantasiaX.ps1'), self.p('Uninstall-FantasiaX.ps1'), plan

    def test_fantasiax_install_script_double_confirmation(self):
        from unittest import mock
        from voiceforge import fantasiax as FX
        with mock.patch.object(FX, 'write_scripts', side_effect=self._fx_write_scripts):
            out = self.fails('fantasiax', 'install-script', '--out-dir', self.tmp, contains='known to crash')
            self.assertNotIn('confirm_crash', out)
            self.assertIn('--confirm-crash --confirm-crash', out)
            self.assertIn('fantasiax error', out)
            self.fails('fantasiax', 'install-script', '--out-dir', self.tmp, '--confirm-crash', contains='only once')
            rc, out, err = run('fantasiax', 'install-script', '--out-dir', self.tmp, '--confirm-crash', '--confirm-crash')
            self.assertEqual(rc, 0, err)
            self.assertIn('WARNING: you confirmed twice', err)
            self.assertIn('Uninstall-FantasiaX.ps1', err)
            self.assertIn('Install-FantasiaX.ps1', out)
            rc, out, err = run('fantasiax', 'install-script', '--out-dir', self.tmp, '--confirm-crash', '--confirm-crash',
                               '--json')
            self.assertEqual(rc, 0, err)
            self.assertTrue(json.loads(out)['install'].endswith('Install-FantasiaX.ps1'))
            # the module's own command line (py -m voiceforge.fantasiax) takes the same option
            buf_out, buf_err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err), \
                    mock.patch('logging.basicConfig'):            # main() configures the root logger otherwise
                self.assertEqual(FX.main(['install-script', '--out-dir', self.tmp]), 1)
                self.assertEqual(FX.main(['install-script', '--out-dir', self.tmp, '--confirm-crash', '2']), 0)
        self.assertEqual(self.calls, [0, 1, 2, 2, 0, 2])

    def test_wording(self):
        from voiceforge import limits
        msg = limits.require_crash_confirmation(self.FOUND, 0, 'this voice')[0]
        self.assertIn('confirm_crash=2', msg)                                  # the library's words ...
        cl = cli.cli_wording(msg)
        self.assertNotIn('confirm_crash', cl)                                  # ... and the command line's
        self.assertIn('--confirm-crash two times (--confirm-crash --confirm-crash)', cl)
        args = cli.build_parser().parse_args(['install', 'x.vce'])
        self.assertIn('add --replace', cli.cli_wording('x.vce already exists; pass replace=True or rename it', args))
        self.assertIn('add --force', cli.cli_wording('another language; pick the matching voice, or pass force=True to '
                                                     'install it anyway', args))
        self.assertIn('--target-dir', cli.cli_wording('no target folder (Program Files unknown); pass target_dir', args))
        fx = cli.build_parser().parse_args(['fantasiax', 'install-script'])
        self.assertIn('--target', cli.cli_wording('no target folder; pass target_dir', fx))
        self.assertNotIn('target_dir', cli.cli_wording('no target folder; pass target_dir', fx))
        self.assertIn('--apply needs', cli.cli_wording('apply() needs an elevated (administrator) process; run the '
                                                      'generated script instead', args))


class TestUserFacingErrors(CLITestCase):
    """Errors on the command line say what to do, not where VoiceForge keeps its files (round-3 release
    review: a missing front-end data file was reported with its full path inside the package)."""

    def with_empty_data_dir(self):
        from unittest import mock
        from voiceforge import firstrun
        from voiceforge.ms import frontend
        firstrun.clear_caches()
        self.addCleanup(firstrun.clear_caches)
        empty = self.p('no_data')
        os.makedirs(empty)
        p = mock.patch.object(frontend, 'DATA_DIR', empty)
        p.start()
        self.addCleanup(p.stop)
        return empty

    def test_missing_frontend_data_names_the_setup_step(self):
        from voiceforge.errors import FormatError
        from voiceforge.ms import frontend
        empty = self.with_empty_data_dir()
        with self.assertRaises(FormatError) as cm:
            frontend.text_to_phones('Hello there.')
        msg = str(cm.exception)
        self.assertIn('voiceforge setup', msg)
        self.assertNotIn(empty, msg)
        self.assertNotIn(frontend.__file__.rsplit(os.sep, 1)[0], msg)
        self.assertNotIn('Errno', msg)

    def test_damaged_frontend_data(self):
        from voiceforge.errors import FormatError
        from voiceforge.ms import frontend
        empty = self.with_empty_data_dir()
        for name in ('lexicon.tsv.gz', 'lts.json.gz', 'frontend_tables.json.gz'):
            with open(os.path.join(empty, name), 'wb') as f:
                f.write(b'this is not gzip data')
        with self.assertRaises(FormatError) as cm:
            frontend.text_to_phones('Hello there.')
        msg = str(cm.exception)
        self.assertIn('damaged', msg)
        self.assertIn('voiceforge setup', msg)
        self.assertNotIn(empty, msg)

    @unittest.skipUnless(HAVE_STOCK, 'pack not available')
    def test_cli_missing_data_message(self):
        empty = self.with_empty_data_dir()
        out = self.fails('units', 'text', 'sam', 'Hello there.', '--engine', 'python', contains='voiceforge setup')
        self.assertNotIn(empty, out)
        self.assertNotIn('front-end data file', out)

    def test_adapt_defaults_follow_the_encoder(self):
        """Round-3 release review: --quality-threshold defaulted to 0.5 while the encoder's default is 0.7."""
        from voiceforge.ms import encoder
        self.assertEqual(cli.ADAPT_QUALITY_THRESHOLD, encoder.ADAPT_PARAMS['quality_threshold']['default'])
        args = cli.build_parser().parse_args(['adapt', 'sam', '--recordings', 'd', '-o', 'x.vce'])
        self.assertEqual(args.quality_threshold, encoder.ADAPT_PARAMS['quality_threshold']['default'])
        self.assertFalse(args.no_check_transcripts)
        self.assertIn('transcript', cli.rerecord_reason({'reason': 'transcript'}))
        self.assertIn('0.70', cli.rerecord_reason({'reason': 'score', 'message': '2 unit(s) scored below 0.70',
                                                   'worst_score': 0.2}))

    @unittest.skipUnless(_engine() and HAVE_STOCK, 'needs the original engine')
    def test_timeline_make_edit_render_lwv(self):
        tl = self.p('line.json')
        out = self.ok('timeline', 'make', 'mary', 'Hello there, how are you today?', '-o', tl, '--wav', self.p('a.wav'),
                      '--lwv', self.p('a.lwv'), '--tags')
        self.assertIn('6 words', out)
        words = self.json_of('timeline', 'words', tl, '--json')
        self.assertEqual([w['index'] for w in words], list(range(6)))
        out = self.ok('timeline', 'edit', tl, '--stretch', 'today=1.5', '--pause-before', 'how=0.3', '--word-pitch',
                      'you=1.3', '-o', self.p('line2.json'), '--wav', self.p('b.wav'), '--tags')
        self.assertIn('Pau=300', out)
        a, _ = read_wav(self.p('a.wav'), dtype=np.int16)
        b, _ = read_wav(self.p('b.wav'), dtype=np.int16)
        self.assertGreater(len(b), len(a))
        from voiceforge.agent import lwv
        f = lwv.read_lwv(self.p('a.lwv'))
        self.assertEqual(lwv.validate_lwv(f), [])
        self.assertTrue(f.phones and f.words)
        self.fails('timeline', 'edit', tl, '--stretch', 'zebra=2', contains='no word')
        # round 4, item 8: how long sounds loop is saved with the line
        self.ok('timeline', 'edit', tl, '--stretch', 'today=8', '--smoothness', '30', '--wav', self.p('c.wav'))
        with open(tl, encoding='utf-8') as fh:
            self.assertEqual(json.load(fh)['smoothness'], 30)
        self.ok('timeline', 'render', tl, '--smoothness', '0', '--wav', self.p('d.wav'))
        c, _ = read_wav(self.p('c.wav'), dtype=np.int16)
        d, _ = read_wav(self.p('d.wav'), dtype=np.int16)
        self.assertFalse(len(c) == len(d) and np.array_equal(c, d))
        self.fails('timeline', 'render', tl, '--smoothness', '101', contains='0 to 100')

    @unittest.skipUnless(_engine() and HAVE_STOCK, 'needs the original engine')
    def test_fx_say_and_morph(self):
        out = self.ok('fx', 'say', 'mary', 'Hello there.', '--preset', 'Laughing', '-o', self.p('laugh.wav'))
        self.assertIn('laughter', out)
        self.ok('morph', 'mary', 'mike', '--t', '0', '-o', self.p('m0.vce'))
        self.assertTrue(os.path.isfile(self.p('m0.vce')))
        self.fails('morph', 'sam', 'mary', '-o', self.p('x.vce'), contains='cannot be morphed')
        self.fails('morph', 'mary', 'mike', '--t', '1.5', '-o', self.p('x.vce'), contains='between 0 and 1')


if __name__ == '__main__':
    unittest.main()
