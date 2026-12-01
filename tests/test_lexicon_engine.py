"""voiceforge.lexicon against the ORIGINAL engines (sapi4render 1.2 ``lex``, sandboxed).

Skipped unless Windows, sapi4render with the ``lex`` command and the engine are present; skipped
with VOICEFORGE_FAST=1. Nothing here touches the real dictionaries: VOICEFORGE_LEXICON_DIR points
the API at a temporary folder and every engine run is sandboxed (``--overlay``, ``--sandbox``,
``--reg-override``); test_sandbox_leaves_real_files_alone checks that explicitly.
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from voiceforge import lexicon as L
from voiceforge import paths
from voiceforge.engines import sapi4
from voiceforge.lexicon import bridge, common, ms, truvoice as tv

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
TV_VOICE = 'Adult Male #1, American English (TruVoice)'
LH_VOICE = 'Adult Male #1 British English (L&H)'


def _lex_exe():
    """sapi4render with the lex command, or None (falls back to a development build next to it)."""
    if os.name != 'nt':
        return None
    cands = [sapi4.exe_path(build=False)]
    dev = os.path.join(paths.TOOLS_DIR, 'sapi4render', 'sapi4render_dev.exe')
    if os.path.isfile(dev):
        cands.append(dev)
    for exe in cands:
        if not exe:
            continue
        try:
            p = subprocess.run([exe, 'lex'], capture_output=True, timeout=30, creationflags=0x08000000)
        except (OSError, subprocess.SubprocessError):
            continue
        if b'lex needs an operation' in p.stderr:
            return exe
    return None


EXE = None if FAST else _lex_exe()


def _have_ms():
    return EXE is not None and bool(paths.installed_ms_engine_dir() or paths.stock_ms_voice_dirs())


def _have_tv():
    try:
        from voiceforge.tv import installed_dll
        return EXE is not None and sapi4.runtime_installed() and bool(installed_dll())
    except ImportError:
        return False


def _have_lh():
    return EXE is not None and sapi4.runtime_installed() and bool(paths.installed_lh_dir())


def _same(a, b):
    return a is not None and b is not None and len(a) == len(b) and bool((a == b).all())


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='vf_lexe_')
        self.env = mock.patch.dict(os.environ, {common.ENV_ROOT: self.tmp, 'VOICEFORGE_SAPI4RENDER': EXE or ''})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)


@unittest.skipIf(FAST, 'engine test (VOICEFORGE_FAST=1)')
@unittest.skipUnless(_have_ms(), 'needs Windows, sapi4render 1.2 and the Microsoft engine')
class TestMicrosoft(_Base):
    def test_ilexpronounce_sandboxed(self):
        ops = [bridge.LexOp('add', 'Zorbly', 'zˈɔɹbli', 'ipa'), bridge.LexOp('get', 'zorbly', charset='ipa', lexicon=2),
               bridge.LexOp('add', 'bad word', 'bˈæd', 'ipa'), bridge.LexOp('add', 'key', 'kˈiː', 'ipa'),
               bridge.LexOp('add', 'abba', 'ˌæbˈæ', 'ipa'), bridge.LexOp('remove', 'notthere'),
               bridge.LexOp('get', 'hello', charset='ipa'), bridge.LexOp('get', 'hello', charset='text')]
        r = bridge.run('microsoft', ops)
        hr = [x['hr_name'] for x in r.results]
        self.assertEqual(hr[0], 'S_OK')
        self.assertEqual(r.results[1]['pron'], 'zˈɔɹbli')
        self.assertEqual(hr[2], 'LEXERR_INVALIDTEXTCHAR')          # space in the word
        self.assertEqual(hr[3], 'LEXERR_INVALIDPRONCHAR')          # length mark
        self.assertEqual(hr[4], 'S_OK')
        self.assertEqual(hr[5], 'LEXERR_NOTINLEX')
        self.assertEqual(ms.ipa_to_phones(r.results[6]['pron']), 'HH EH0 L OW1')  # Get works for any word
        self.assertEqual(hr[7], 'E_INVALIDARG')                    # IPA only
        # the engine saved its lexicon to the scratch copy at release, in exactly our format...
        entries, probs = ms.parse(r.lexicon_after)
        self.assertEqual({e.word for e in entries}, {'ZORBLY', 'ABBA'})
        self.assertEqual(next(e.pron for e in entries if e.word == 'ZORBLY'), 'Z AO1 R B L IY0')
        # ...including the secondary stress it cannot read back (see test_engine_ignores_broken_file)
        self.assertTrue(any('secondary stress' in p for p in probs))
        self.assertFalse(r.blocked_writes())
        for e in r.file_log:
            if e['action'] == 'overlay':
                self.assertNotIn('Program Files', e['use'])

    def test_engine_ignores_broken_file(self):
        good = ms.serialize([L.LexEntry('tomato', 'T AH0 M AA1 T OW0')])
        broken = good + b'ZEBRA\tB IY2 \r\n'           # stress 2 at the end of a line: rejected
        ops = [bridge.LexOp('get', 'tomato', charset='ipa', lexicon=2)]
        self.assertEqual(bridge.run('microsoft', ops, lexicon_bytes=good).results[0]['hr_name'], 'S_OK')
        self.assertEqual(bridge.run('microsoft', ops, lexicon_bytes=broken).results[0]['hr_name'], 'LEXERR_NOTINLEX')
        self.assertTrue(ms.parse(broken)[1])

    def test_saved_words_are_spoken(self):
        L.add_word('microsoft', 'tomato', 'T AH0 M AA1 T OW0')
        r = L.test('microsoft', 'tomato')
        self.assertEqual(r.spoken, 'T AH0 M AA1 T OW0')
        r0 = L.test('microsoft', 'tomato', include_saved=False)
        self.assertEqual(r0.spoken, 'T AH0 M EY1 T OW0')
        rc = L.test('microsoft', 'zorbly', 'zˈɔɹbli', ipa=True, text='a zorbly')
        self.assertEqual(rc.spoken, 'AH0 Z AO1 R B L IY0')
        self.assertGreater(rc.seconds, 0.3)

    def test_lookup(self):
        self.assertEqual(L.lookup('microsoft', 'hello', builtin=True).pron, 'HH EH0 L OW1')
        L.add_word('microsoft', 'hello', 'HH AH0 L OW1')
        self.assertEqual(L.lookup('microsoft', 'hello').pron, 'HH AH0 L OW1')

    def test_warns_when_a_saved_word_is_not_used(self):
        # the front end skips a word starting with 10 copies of one letter (9 work): ms.word_warnings
        L.add_word('microsoft', 'C' * 10, 'Z AO1 R B L IY0')
        L.add_word('microsoft', 'C' * 9 + 'D', 'Z AO1 R B L IY0')
        L.add_word('microsoft', "o'neil", 'OW0 N IY1 L')
        r = L.test('microsoft', 'C' * 10, text='say %s now' % ('C' * 10))
        self.assertNotIn('Z AO1 R B L IY0', r.spoken)
        self.assertEqual(len(r.warnings), 1, r.warnings)
        self.assertIn('did not use your pronunciation', r.warnings[0])
        for text in ('say %s now' % ('C' * 9 + 'D'), "Mister O'Neil, hello.", 'a tomato'):   # no false alarms
            self.assertEqual(L.test('microsoft', 'tomato', text=text).warnings, [], text)


@unittest.skipIf(FAST, 'engine test (VOICEFORGE_FAST=1)')
@unittest.skipUnless(_have_lh(), 'needs Windows, sapi4render 1.2, SAPI 4 and L&H TTS3000')
class TestTTS3000Silence(_Base):
    def test_unusable_code_is_reported(self):
        # TTS3000 stores any code; one it cannot use silences the whole sentence (measured: all or nothing)
        L.add_word('tts3000', 'zorbly', 'XXXX')
        r = L.test('tts3000', 'zorbly', text='hello zorbly world')
        self.assertEqual(r.seconds, 0.0)
        self.assertEqual(len(r.warnings), 1, r.warnings)
        self.assertIn('zorbly = XXXX', r.warnings[0])
        self.assertIn('without them', r.warnings[0])
        ok = L.test('tts3000', 'hello', text='hello world')                  # the word is not in this text
        self.assertGreater(ok.seconds, 0.5)
        self.assertEqual(ok.warnings, [])


@unittest.skipIf(FAST, 'engine test (VOICEFORGE_FAST=1)')
@unittest.skipUnless(_have_tv(), 'needs Windows, sapi4render 1.2, SAPI 4 and L&H TruVoice')
class TestTruVoice(_Base):
    def test_dictionary_entry_is_used(self):
        # ZORBLY -> HeLO1 must make the stock engine say exactly "hello"
        L.add_word('truvoice', 'zorbly', 'HeLO1')
        with_entry = L.test('truvoice', 'zorbly').pcm
        hello = L.test('truvoice', 'hello', include_saved=False).pcm
        plain = L.test('truvoice', 'zorbly', include_saved=False).pcm
        self.assertTrue(_same(with_entry, hello))
        self.assertFalse(_same(with_entry, plain))
        self.assertTrue(_same(L.test('truvoice', 'zorbly', 'HeLO1', include_saved=False).pcm, hello))

    def test_engine_writer_matches_ours(self):
        ops = [bridge.LexOp('add', 'zorbly', 'ZOrbLi', 'engine'), bridge.LexOp('add', 'blorp', 'blˈɔɹp', 'ipa'),
               bridge.LexOp('add', 'glim', 'GLIM', 'text'), bridge.LexOp('remove', 'glim'),
               bridge.LexOp('add', 'R2D2', 'Ar1', 'engine'), bridge.LexOp('get', 'hello', charset='engine')]
        r = bridge.run('truvoice', ops, TV_VOICE)
        hr = [x['hr_name'] for x in r.results]
        self.assertEqual(hr[:4], ['S_OK'] * 4)
        self.assertEqual(hr[4], 'LEXERR_INVALIDTEXTCHAR')
        self.assertEqual(hr[5], 'LEXERR_NOTINLEX')               # only the user dictionary is searched
        entries, probs = tv.parse(r.lexicon_after)
        self.assertEqual(probs, [])
        self.assertEqual([(e.word, e.pron) for e in entries], [('BLORP', 'BLgP'), ('ZORBLY', 'ZOrbLi')])
        self.assertEqual(tv.serialize(entries), r.lexicon_after)  # byte-identical writer
        self.assertEqual(r.raw.get('messageboxes'), 0)           # path named by the (overlay) registry value

    def test_lookup(self):
        self.assertEqual(L.lookup('truvoice', 'tomato', builtin=True).pron, 'T|MA1tO')


@unittest.skipIf(FAST, 'engine test (VOICEFORGE_FAST=1)')
@unittest.skipUnless(_have_lh(), 'needs Windows, sapi4render 1.2, SAPI 4 and L&H TTS3000')
class TestTTS3000(_Base):
    def test_session_words(self):
        ops = [bridge.LexOp('add', 'zorbly', "z'O.bli", 'engine'), bridge.LexOp('get', 'zorbly', charset='engine'),
               bridge.LexOp('get', 'hello', charset='engine'), bridge.LexOp('get', 'zorbly', charset='ipa'),
               bridge.LexOp('remove', 'zorbly'), bridge.LexOp('get', 'zorbly', charset='engine')]
        r = bridge.run('tts3000', ops, LH_VOICE)
        hr = [x['hr_name'] for x in r.results]
        self.assertEqual(hr, ['S_OK', 'S_OK', 'E_INVALIDARG', 'E_INVALIDARG', 'S_OK', 'E_INVALIDARG'])
        self.assertEqual(r.results[1]['pron'], "z'O.bli")
        # its only write outside the overlays is OpenFile(%WINDIR%, OF_DELETE) (0x10027e7b), refused
        for e in r.blocked_writes():
            self.assertEqual(os.path.normcase(e['path']), os.path.normcase(os.environ.get('WINDIR', r'C:\WINDOWS')))

    def test_saved_list_changes_render(self):
        base = L.test('tts3000', 'zorbly', text='hello zorbly', include_saved=False).pcm
        L.add_word('tts3000', 'zorbly', "z'O.bli")
        changed = L.test('tts3000', 'zorbly', text='hello zorbly').pcm
        self.assertFalse(_same(base, changed))
        self.assertGreater(len(changed), 5000)

    def test_lookup(self):
        self.assertEqual(L.lookup('tts3000', 'tomato', builtin=True).pron, "t$.'mA.to&U")


@unittest.skipIf(FAST, 'engine test (VOICEFORGE_FAST=1)')
@unittest.skipUnless(_have_tv() and _have_ms(), 'needs the engines')
class TestSafety(_Base):
    def _snapshot(self):
        win = os.environ.get('WINDIR', r'C:\WINDOWS')
        cands = [os.path.join(win, 'lhsp', 'tv', 'english.dic'), os.path.join(win, 'LHSP', 'U0.DCB'),
                 os.path.join(win, 'LHSP', 'U0.TMP')]
        d = paths.installed_ms_engine_dir()
        if d:
            cands.append(os.path.join(d, 'Lex'))
        cands += [common.virtual_store_path(c) for c in list(cands)]
        out = {}
        for c in cands:
            out[c] = os.stat(c).st_mtime_ns if os.path.exists(c) else None
        vs = os.path.join(os.environ.get('LOCALAPPDATA', ''), 'VirtualStore')
        for root, dirs, files in os.walk(vs):
            out[root] = tuple(sorted(files))
        return out

    def test_sandbox_leaves_real_files_alone(self):
        before = self._snapshot()
        bridge.run('truvoice', [bridge.LexOp('add', 'zorbly', 'HeLO1', 'engine')], TV_VOICE)      # saves at release
        bridge.run('microsoft', [bridge.LexOp('add', 'zorbly', 'zˈɔɹbli', 'ipa')])                  # saves at release
        self.assertEqual(self._snapshot(), before)

    def test_virtualization_probe_cleans_up(self):
        before = self._snapshot()
        common._VCACHE.clear()
        win = os.environ.get('WINDIR', r'C:\WINDOWS')
        r = common.virtualization_active(os.path.join(win, 'lhsp', 'tv'))
        self.assertIn(r, (True, False, None))
        self.assertEqual(self._snapshot(), before)


if __name__ == '__main__':
    unittest.main()
