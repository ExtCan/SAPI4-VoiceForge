"""VoiceForge test suite (unittest). Run everything with ``python run_tests.py`` (``--fast`` skips the
tests that drive the original engines), or one module with ``python -m unittest tests.test_cli -v``.

Environment: VOICEFORGE_FAST=1 skips engine-heavy tests; VOICEFORGE_PACK / VOICEFORGE_EXTRACTED point
at the pack when VoiceForge does not sit inside it. Tests never install anything.

Work folder: the tests never use your real VoiceForge work folder (``%LOCALAPPDATA%\\VoiceForge``,
where your settings, dictionaries and install records live). Importing this package points
VOICEFORGE_WORK at a new temporary folder (:data:`TEST_WORK_DIR`), removed when the process ends:
in the system temp folder, or inside the folder VOICEFORGE_WORK already names (kept for paths the
original engines can open). ``run_tests.py`` makes one for the whole run and hands it to the module
subprocesses of ``--isolate`` (:data:`TEST_WORK_ENV`).

Tests that need the offline pronunciation data (``voiceforge/ms/data``: built once on each PC by the
first-run step, ``py -m voiceforge setup``, and not part of a fresh clone) are marked with
:data:`needs_frontend_data`: they SKIP until that data exists, as tests that need the pack or the
engines do.
"""
import atexit as _atexit
import os as _os
import shutil as _shutil
import tempfile as _tempfile
import unittest as _unittest

#: Set to the test work folder by whoever made it (this package or run_tests.py); a process that
#: finds it equal to VOICEFORGE_WORK uses that folder and leaves the clean-up to its maker.
TEST_WORK_ENV = 'VOICEFORGE_TEST_WORK'


def make_test_work_dir(prefix: str = 'vf_tests_') -> str:
    """A new temporary work folder for a test run: inside the folder VOICEFORGE_WORK names when that is
    set (so a work folder chosen for the engines' sake is kept), else in the system temp folder."""
    base = _os.environ.get('VOICEFORGE_WORK')
    if base:
        try:
            _os.makedirs(base, exist_ok=True)
            return _tempfile.mkdtemp(prefix=prefix, dir=base)
        except OSError:
            pass
    return _tempfile.mkdtemp(prefix=prefix)


def _test_work_dir() -> str:
    cur = _os.environ.get('VOICEFORGE_WORK')
    if cur and _os.environ.get(TEST_WORK_ENV) == cur:
        return cur                                       # made by run_tests.py or a parent test process
    d = make_test_work_dir()
    _os.environ['VOICEFORGE_WORK'] = d
    _os.environ[TEST_WORK_ENV] = d
    _atexit.register(_shutil.rmtree, d, True)
    return d


#: The work folder (VOICEFORGE_WORK) of this test process.
TEST_WORK_DIR = _test_work_dir()


def frontend_data_missing() -> bool:
    """True when the first-run step has not built the offline pronunciation data yet."""
    try:
        from voiceforge import firstrun
        return bool(firstrun.needed())
    except Exception:                                   # pragma: no cover - a broken import fails elsewhere
        return False


#: Why :data:`needs_frontend_data` skips.
NO_FRONTEND_DATA_REASON = ('the offline pronunciation data is not built yet (fresh clone): run '
                           '"py -m voiceforge setup" once')

#: Class or method decorator: skip when the offline pronunciation data is missing.
needs_frontend_data = _unittest.skipIf(frontend_data_missing(), NO_FRONTEND_DATA_REASON)


def pack_missing() -> bool:
    """True when the MS Agent voice pack cannot be found (CI, a clone outside the pack, or
    VOICEFORGE_PACK naming a folder without the pack's 'MS Voices' folder)."""
    try:
        from voiceforge import paths
        root = paths.pack_root()
        return root is None or not _os.path.isdir(_os.path.join(root, 'MS Voices'))
    except Exception:                                   # pragma: no cover
        return True


#: Class or method decorator: skip when the pack is missing.
needs_pack = _unittest.skipIf(pack_missing(), 'needs the MS Agent voice pack (VOICEFORGE_PACK)')


def stock_voices_missing() -> bool:
    """True when the stock Microsoft voices (Sam, Mary, Mike) cannot be found: neither the extracted pack
    nor an installed Microsoft engine has them (CI). A PC with the engine installed has them even
    without the pack, so test with this, not with :func:`pack_missing`, before using them."""
    try:
        from voiceforge import paths
        for name in ('sam', 'mary', 'mike'):
            paths.stock_ms_voice(name)
        return False
    except Exception:
        return True


#: Whether the stock Microsoft voices are missing in this test process (see :func:`stock_voices_missing`).
STOCK_VOICES_MISSING = stock_voices_missing()

#: Class or method decorator: skip when the stock Microsoft voices are missing. (Everything that sings or speaks
#: with the Wave Synth needs them too: Sam reads its words.)
needs_stock_voices = _unittest.skipIf(STOCK_VOICES_MISSING, 'needs the stock Microsoft voices (Sam, Mary, Mike)')


def stand_in_stock_voices(test: _unittest.TestCase, session) -> None:
    """For page tests whose renders are mocked: when the stock voices are missing (CI), let
    ``session.voice_for('stock:<name>')`` give a made-up ``<name>.vce`` path (what it returns for a stock
    voice) instead of failing, until the test ends. Nothing changes where the voices exist."""
    if not STOCK_VOICES_MISSING:
        return
    from unittest import mock
    real = session.voice_for

    def voice_for(ref):
        ref = str(ref)
        return '%s.vce' % ref.split(':', 1)[1] if ref.startswith('stock:') else real(ref)
    patch = mock.patch.object(session, 'voice_for', side_effect=voice_for)
    patch.start()
    test.addCleanup(patch.stop)


def size_window(test: _unittest.TestCase, root, width: int, height: int) -> None:
    """Make a test's main window ``width`` x ``height`` at the top left, even on a smaller screen.

    Tk keeps a window within the screen unless ``wm maxsize`` allows more. GitHub's runners have a
    1024 x 768 screen, and at 150 % text size the program's smallest window is 1500 x 930: there a layout
    check would measure the screen, not the layout. Windows lets a window be bigger than the screen once
    Tk allows it. Skips the test if the window still comes out smaller."""
    root.minsize(1, 1)
    root.maxsize(max(width, root.winfo_screenwidth()), max(height, root.winfo_screenheight()))
    root.geometry('%dx%d+0+0' % (width, height))
    root.update()
    got = (root.winfo_width(), root.winfo_height())
    if got[0] < width - 1 or got[1] < height - 1:
        test.skipTest('the window is %dx%d, not %dx%d: the screen is too small for this check'
                      % (got + (width, height)))


def streaming_chain(chain: list) -> list:
    """``chain`` with every emotion style (voiceforge.fx.emotion: whole-line, longer output) switched
    to the classic one, the streaming 1.0.0 effect of the same length; an effect without a classic
    style (laughter) is left out. For the tests of the streaming effects (the C library's streaming
    path, Fantasia X's streaming chains); the styles have tests of their own."""
    from voiceforge import fx
    out = []
    for e in chain:
        if fx.changes_length([e]):
            if 'classic' not in fx.emotion.STYLES.get(fx.validate_effect(e, extreme=True)['effect'], ()):
                continue
            e = dict(e, style='classic')
        out.append(e)
    return out
