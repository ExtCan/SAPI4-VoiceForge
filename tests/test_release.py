"""Tests for the release tooling (tools/make_release.py) and the release files (README, CHANGELOG,
CONTRIBUTING, pyproject.toml, .gitignore, CI, docs/LEGAL_AUDIT.md). Nothing here needs an engine."""
import importlib
import importlib.util
import os
import re
import shutil
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_make_release():
    spec = importlib.util.spec_from_file_location('vf_make_release', os.path.join(ROOT, 'tools', 'make_release.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


MR = _load_make_release()


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding='utf-8') as f:
        return f.read()


def _have_git():
    try:
        return MR.tracked_files() is not None
    except (OSError, SystemExit):
        return False


class TestTrackedRules(unittest.TestCase):
    def test_forbidden_paths(self):
        bad = {
            'voices/sam.vce': 'forbidden file type',
            'tools/sapi4render/sapi4render.exe': 'binary',
            'x/msttssyn.dll': 'third-party engine file',
            'voiceforge/ms/data/lexicon.tsv.gz': 'engine-derived data',
            'tests/data/ms_cart/trees.json': 'excluded folder',
            'research/ms_dsp/tmp/notes.txt': 'excluded folder',
            'research/x/out.wav': 'forbidden file type',
            'research/x/listing.asm': 'forbidden file type',
        }
        for rel, why in bad.items():
            probs = MR.tracked_problem(rel, b'#!', 10)
            self.assertTrue(any(why in p for p in probs), (rel, probs))

    def test_headers_and_size(self):
        self.assertTrue(any('PE header' in p for p in MR.tracked_problem('docs/a.txt', b'MZ\x90\x00', 10)))
        self.assertTrue(any('RIFF' in p for p in MR.tracked_problem('docs/a.txt', b'RIFF', 10)))
        self.assertTrue(any('large' in p for p in MR.tracked_problem('docs/a.txt', b'ab', MR.MAX_FILE + 1)))

    def test_allowed_paths(self):
        for rel in ('voiceforge/ms/synth.py', 'voiceforge/ms/data/prosody_model.json.gz', 'docs/images/home.png',
                    'tools/fantasiax/FantasiaX.json', 'tools/sapi4render/build.cmd', 'research/build_scripts/a.py',
                    'voiceforge/sing/data/tune.mid'):
            self.assertEqual(MR.tracked_problem(rel, b'\x89PNG', 1000), [], rel)

    def test_gitignore_blocks_every_forbidden_type(self):
        self.assertEqual(MR.gitignore_gaps(_read('.gitignore')), [])
        self.assertEqual(MR.gitignore_gaps('*.exe\n'),
                         ['*' + e for e in MR.FORBIDDEN_EXT + tuple(b for b in MR.BINARY_EXT if b != '.exe')])
        self.assertIn('.vst3', MR.BINARY_EXT)                         # the FL Studio plugin
        gi = _read('.gitignore')
        for rel in MR.ENGINE_DERIVED:
            self.assertIn(rel, gi)
        self.assertIn('tests/data/ms_cart/', gi)

    @unittest.skipUnless(_have_git(), 'not a git checkout, or git is missing')
    def test_tracked_files_follow_the_rules(self):
        self.assertEqual(MR.check_repo(), [])


class TestZipCheck(unittest.TestCase):
    def _zip(self, files):
        fd, p = tempfile.mkstemp(suffix='.zip', prefix='vf_release_')
        os.close(fd)
        self.addCleanup(os.remove, p)
        with zipfile.ZipFile(p, 'w') as z:
            for n, data in files.items():
                z.writestr(n, data)
        return p

    def test_problems_are_found(self):
        top = 'VoiceForge-9.9.9/'
        files = {top + rel: b'MZ' for rel, _ in MR.BINARIES}
        files[top + 'voiceforge/ms/data/prosody_model.json.gz'] = b'\x1f\x8b'
        files[top + 'voiceforge/ms/data/lexicon.tsv.gz'] = b'\x1f\x8b'
        files[top + 'docs/sam.wav'] = b'RIFF....WAVE'
        files[top + 'tools/x/helper.exe'] = b'MZ'
        probs = MR.check_zip(self._zip(files), top)
        text = '\n'.join(probs)
        for what in ('engine-derived data', 'RIFF', 'forbidden file type', 'unexpected executable', 'ms/data'):
            self.assertIn(what, text)

    def test_top_level_files_are_written_last(self):
        """Git Bash's unzip takes 'voiceforge' for VoiceForge.exe once that is out: the package folder first."""
        files = [('README.md', b'', 0), ('VoiceForge.exe', b'MZ', 0), ('docs/a.md', b'', 0),
                 ('voiceforge/__init__.py', b'', 0), ('voiceforge/ms/x.py', b'', 0)]
        order = [f[0] for f in MR.zip_order(files)]
        self.assertEqual(order[-2:], ['README.md', 'VoiceForge.exe'])
        self.assertLess(order.index('voiceforge/__init__.py'), order.index('VoiceForge.exe'))

    def test_clean_zip_passes(self):
        top = 'VoiceForge-9.9.9/'
        files = {top + rel: b'MZ' for rel, _ in MR.BINARIES}
        files[top + 'voiceforge/ms/data/prosody_model.json.gz'] = b'\x1f\x8b'
        files[top + 'README.md'] = b'# VoiceForge\n'
        self.assertEqual(MR.check_zip(self._zip(files), top), [])


class TestTableScan(unittest.TestCase):
    def test_numeric_runs(self):
        data = (b'x = 1\n'
                b'T = (85, 50, 125, 73, 129, 89, 117, 203, 208, 152)\n'     # a table: reported
                b'R = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]\n'                # counting: ignored
                b'Z = (4090,) * 10 + (4090, 4090, 4090, 4090, 4090, 4090, 4090, 4090, 4090)\n')  # one value: ignored
        self.assertEqual(MR.numeric_runs(data, 9), [(10, 2)])
        self.assertEqual(MR.numeric_runs(data, 11), [])
        self.assertEqual(MR.numeric_runs(b'{0x10, 0x20, 0x31, 0x45, 0x50, 0x61, 0x77, 0x80, 0x99}', 9), [(9, 1)])


class TestReleaseFiles(unittest.TestCase):
    def test_ci_uses_the_shared_rules_and_the_oldest_python(self):
        ci = _read(os.path.join('.github', 'workflows', 'ci.yml'))
        self.assertIn('tools/make_release.py --check-repo', ci)
        m = re.search(r'requires-python\s*=\s*">=\s*(\d+\.\d+)"', _read('pyproject.toml'))
        self.assertTrue(m)
        matrix = re.search(r'python:\s*\[([^\]]*)\]', ci).group(1)
        self.assertIn('"%s"' % m.group(1), matrix)

    def test_pyproject_classifiers(self):
        py = _read('pyproject.toml')
        self.assertIn('Operating System :: Microsoft :: Windows', py)
        self.assertNotIn('OS Independent', py)

    def test_changelog(self):
        import voiceforge
        ch = _read('CHANGELOG.md')
        heads = re.findall(r'^## \[([^\]]+)\]', ch, re.M)
        self.assertEqual(heads[0], 'Unreleased')                  # CONTRIBUTING step 4 points here
        self.assertEqual(heads[1], voiceforge.__version__)
        self.assertIn('[Unreleased]: ', ch)
        self.assertIn('[%s]: ' % voiceforge.__version__, ch)
        self.assertNotIn('about 10x faster', ch)
        self.assertIn('"Unreleased"', _read('CONTRIBUTING.md'))

    def test_readme_zip_quick_start(self):
        import voiceforge
        rd = _read('README.md')
        self.assertIn('VoiceForge-%s-win.zip' % voiceforge.__version__, rd)
        self.assertIn('cd VoiceForge-%s' % voiceforge.__version__, rd)

    def test_one_copyright_holder(self):
        lic = _read('LICENSE')
        holder = re.search(r'Copyright \(c\) \d{4} (.+)', lic).group(1).strip()
        self.assertIn('Copyright (c) 2026 %s' % holder, _read('README.md'))
        self.assertIn('"%s"' % holder, _read('pyproject.toml'))
        for rc in (os.path.join('tools', 'launcher', 'launcher.rc'), os.path.join('tools', 'fantasiax', 'FantasiaX.rc')):
            # the version information of VoiceForge.exe and FantasiaX.dll (Explorer: Properties, Details)
            self.assertIn('"LegalCopyright", "Copyright (c) 2026 %s. MIT License."' % holder, _read(rc))

    def test_legal_audit_lists_the_engine_tables_in_the_source(self):
        """Every engine parameter table kept in the source is named in LEGAL_AUDIT section 3."""
        audit = _read(os.path.join('docs', 'LEGAL_AUDIT.md'))
        self.assertNotIn('No table is copied out of an engine', audit)
        known = [('voiceforge.tv.engine', 'STOCK_ROWS'), ('voiceforge.tv.engine', 'STOCK_TABLES'),
                 ('voiceforge.lh.backend', 'SAPI_STEP_TABLES'), ('voiceforge.ms.synth', 'REVERB_PRESETS'),
                 ('voiceforge.limits', '_TV_GAP_FRONTIER_SRC')]
        for mod, attr in known:
            try:
                m = importlib.import_module(mod)
            except Exception:                                   # pragma: no cover - broken module elsewhere
                continue
            if hasattr(m, attr):
                self.assertIn(attr, audit, '%s.%s is not listed in docs/LEGAL_AUDIT.md' % (mod, attr))
        contrib = _read('CONTRIBUTING.md')
        self.assertIn('small parameter table', contrib)


if __name__ == '__main__':
    unittest.main()
