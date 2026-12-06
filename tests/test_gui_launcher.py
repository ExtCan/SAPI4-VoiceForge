"""VoiceForge.exe, the native launcher of the desktop program (tools/launcher).

Static checks (PE header, icon / version / manifest resources) run on Windows whenever the exe
exists. The launch tests start it like Explorer would (from another folder, with spaces in its own
path), wait for the window or the message box, and close it; they are skipped with VOICEFORGE_FAST=1.
They only ever close or kill the processes their own launcher started (its child processes), never
other Python programs that happen to run at the same time.
"""
import ctypes
import gc
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE = os.path.join(ROOT, 'VoiceForge.exe')
LAUNCHER = os.path.join(ROOT, 'tools', 'launcher')
FAST = os.environ.get('VOICEFORGE_FAST') == '1'
WIN = sys.platform == 'win32'


def pe_info(path):
    with open(path, 'rb') as f:
        data = f.read(4096)
    off = struct.unpack_from('<I', data, 0x3C)[0]
    assert data[off:off + 4] == b'PE\0\0'
    machine = struct.unpack_from('<H', data, off + 4)[0]
    opt = off + 24
    subsystem = struct.unpack_from('<H', data, opt + 68)[0]
    return machine, subsystem


if WIN:
    from ctypes import wintypes as W
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    EnumProc = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)

    def windows_of(pid):
        """[(hwnd, class, title)] of the visible top-level windows of process ``pid``."""
        out = []

        def cb(h, _):
            p = W.DWORD()
            user32.GetWindowThreadProcessId(h, ctypes.byref(p))
            if p.value == pid and user32.IsWindowVisible(h):
                cls = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(h, cls, 256)
                title = ctypes.create_unicode_buffer(512)
                user32.GetWindowTextW(h, title, 512)
                out.append((h, cls.value, title.value))
            return True
        user32.EnumWindows(EnumProc(cb), 0)
        return out

    def child_texts(hwnd):
        texts = []

        def cb(h, _):
            buf = ctypes.create_unicode_buffer(4096)
            user32.GetWindowTextW(h, buf, 4096)
            if buf.value:
                texts.append(buf.value)
            return True
        user32.EnumChildWindows(hwnd, EnumProc(cb), 0)
        return texts

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [('dwSize', W.DWORD), ('cntUsage', W.DWORD), ('th32ProcessID', W.DWORD),
                    ('th32DefaultHeapID', ctypes.c_size_t), ('th32ModuleID', W.DWORD), ('cntThreads', W.DWORD),
                    ('th32ParentProcessID', W.DWORD), ('pcPriClassBase', ctypes.c_long), ('dwFlags', W.DWORD),
                    ('szExeFile', ctypes.c_wchar * 260)]

    def children_of(pid, image_name=None):
        """PIDs of the running processes whose parent is ``pid`` (optionally only ``image_name``)."""
        kernel32.CreateToolhelp32Snapshot.restype = W.HANDLE
        snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)                 # TH32CS_SNAPPROCESS
        out = []
        if not snap or snap == W.HANDLE(-1).value:
            return out
        try:
            e = PROCESSENTRY32W()
            e.dwSize = ctypes.sizeof(e)
            ok = kernel32.Process32FirstW(snap, ctypes.byref(e))
            while ok:
                if e.th32ParentProcessID == pid and (image_name is None or e.szExeFile.lower() == image_name):
                    out.append(e.th32ProcessID)
                ok = kernel32.Process32NextW(snap, ctypes.byref(e))
        finally:
            kernel32.CloseHandle(snap)
        return out

    def message_box_texts(pid, timeout=20.0, close=True):
        """The texts of the first message box (#32770) of process ``pid`` (closed with WM_CLOSE, which
        is Cancel on an OK/Cancel box), or []."""
        end = time.time() + timeout
        while time.time() < end:
            for h, cls, _title in windows_of(pid):
                if cls == '#32770':
                    texts = child_texts(h)
                    if close:
                        user32.PostMessageW(h, 0x0010, 0, 0)
                    return texts
            time.sleep(0.2)
        return []


@unittest.skipUnless(WIN, 'Windows only')
class TestLauncherFiles(unittest.TestCase):
    def test_sources(self):
        for name in ('launcher.c', 'launcher.rc', 'launcher.manifest', 'build.cmd', 'make_icon.py', 'README.md'):
            self.assertTrue(os.path.isfile(os.path.join(LAUNCHER, name)), name)
        ico = os.path.join(ROOT, 'voiceforge', 'gui', 'assets', 'voiceforge.ico')
        with open(ico, 'rb') as f:
            reserved, kind, count = struct.unpack('<HHH', f.read(6))
        self.assertEqual((reserved, kind), (0, 1))
        self.assertGreaterEqual(count, 5)

    def test_exe_resources(self):
        if not os.path.isfile(EXE):
            self.skipTest('VoiceForge.exe not built (run tools\\launcher\\build.cmd)')
        machine, subsystem = pe_info(EXE)
        self.assertIn(machine, (0x14C, 0x8664))
        self.assertEqual(subsystem, 2)                     # IMAGE_SUBSYSTEM_WINDOWS_GUI: no console window
        LOAD_LIBRARY_AS_DATAFILE = 0x2
        kernel32.LoadLibraryExW.restype = W.HMODULE
        kernel32.FindResourceW.restype = W.HANDLE
        kernel32.FindResourceW.argtypes = [W.HMODULE, ctypes.c_void_p, ctypes.c_void_p]
        h = kernel32.LoadLibraryExW(EXE, None, LOAD_LIBRARY_AS_DATAFILE)
        self.assertTrue(h)
        try:
            for rtype in (14, 16, 24):                    # RT_GROUP_ICON, RT_VERSION, RT_MANIFEST
                self.assertTrue(kernel32.FindResourceW(h, ctypes.c_void_p(1), ctypes.c_void_p(rtype)), rtype)
        finally:
            kernel32.FreeLibrary(W.HMODULE(h))
        ver = ctypes.windll.version
        n = ver.GetFileVersionInfoSizeW(EXE, None)
        buf = ctypes.create_string_buffer(n)
        self.assertTrue(ver.GetFileVersionInfoW(EXE, 0, n, buf))
        val, ln = ctypes.c_void_p(), W.UINT()
        self.assertTrue(ver.VerQueryValueW(buf, '\\StringFileInfo\\040904b0\\ProductName', ctypes.byref(val),
                                           ctypes.byref(ln)))
        self.assertEqual(ctypes.wstring_at(val.value, ln.value - 1), 'VoiceForge')


@unittest.skipUnless(WIN, 'Windows only')
@unittest.skipIf(FAST, 'starts the desktop program')
class TestLaunch(unittest.TestCase):
    def setUp(self):
        if not os.path.isfile(EXE):
            self.skipTest('VoiceForge.exe not built')
        self.tmp = tempfile.mkdtemp(prefix='vf launch test ')     # a space in the path on purpose

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _env(self):
        return dict(os.environ, VOICEFORGE_WORK=os.path.join(self.tmp, 'work'))

    def _close_children(self, launcher, ours):
        """Close (then kill) only the Python processes this test's launcher started."""
        ours |= set(children_of(launcher.pid))
        for pid in ours:
            for h, cls, _title in windows_of(pid):
                if cls == 'TkTopLevel':
                    user32.PostMessageW(h, 0x0010, 0, 0)           # WM_CLOSE
        end = time.time() + 20
        while time.time() < end and any(windows_of(pid) for pid in ours):
            time.sleep(0.3)
        for pid in ours:
            subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'], capture_output=True)
        if launcher.poll() is None:
            launcher.kill()

    def test_starts_window_and_closes(self):
        log = os.path.join(self.tmp, 'launch.log')
        launcher = subprocess.Popen([EXE], cwd=self.tmp, env=dict(self._env(), VOICEFORGE_LAUNCH_LOG=log))
        found = None
        ours = set()
        try:
            end = time.time() + 60
            while time.time() < end and found is None:
                ours |= set(children_of(launcher.pid))
                for pid in ours:
                    for h, cls, title in windows_of(pid):
                        if cls == 'TkTopLevel' and 'VoiceForge' in title:
                            found = (pid, h)
                time.sleep(0.3)
            self.assertIsNotNone(found, 'the VoiceForge window did not appear')
            self.assertEqual(launcher.wait(30), 0)
            with open(log, encoding='utf-8', errors='replace') as f:
                self.assertIn('VoiceForge.exe: starting', f.read())
            # "Pin to taskbar" must pin VoiceForge.exe: the window carries the relaunch command
            from voiceforge.gui import winshell
            props = {}
            end = time.time() + 15
            while time.time() < end and not props.get('RelaunchCommand'):
                props = winshell.hwnd_properties(found[1])
                time.sleep(0.3)
            self.assertEqual(props.get('ID'), winshell.APP_ID)
            self.assertEqual(os.path.normcase(props.get('RelaunchCommand') or ''), os.path.normcase('"%s"' % EXE))
            self.assertEqual(props.get('RelaunchDisplayNameResource'), 'VoiceForge')
        finally:
            self._close_children(launcher, ours)

    def test_wrong_python_setting_is_reported(self):
        """A VOICEFORGE_PYTHON that does not exist is named in a warning, not skipped silently;
        Cancel stops without starting anything."""
        bogus = os.path.join(self.tmp, 'no such python', 'python.exe')
        log = os.path.join(self.tmp, 'launch.log')
        launcher = subprocess.Popen([EXE], cwd=self.tmp, env=dict(self._env(), VOICEFORGE_PYTHON=bogus,
                                                                   VOICEFORGE_LAUNCH_LOG=log))
        try:
            texts = message_box_texts(launcher.pid, timeout=60)
            joined = '\n'.join(texts)
            self.assertIn('VOICEFORGE_PYTHON', joined)
            self.assertIn(bogus, joined)
            self.assertIn('does not exist', joined)
            self.assertEqual(launcher.wait(20), 3)               # Cancel: nothing started
            self.assertEqual(children_of(launcher.pid, 'pythonw.exe'), [])
        finally:
            self._close_children(launcher, set())

    def test_moved_exe_explains(self):
        moved = os.path.join(self.tmp, 'VoiceForge.exe')
        shutil.copy2(EXE, moved)
        p = subprocess.Popen([moved], cwd=self.tmp)
        try:
            texts = []
            end = time.time() + 20
            while time.time() < end and not texts:
                for h, cls, title in windows_of(p.pid):
                    if cls == '#32770':                       # the MessageBox
                        texts = child_texts(h)
                        user32.PostMessageW(h, 0x0010, 0, 0)
                time.sleep(0.2)
            self.assertTrue(any('must stay in the VoiceForge folder' in t for t in texts), texts)
            self.assertEqual(p.wait(20), 1)
        finally:
            if p.poll() is None:
                p.kill()


def tearDownModule():
    """Wait for the job threads and free what is left of the windows here, on the Tk thread (a worker thread
    must never free a Tk object: tests/test_gui_threads.py)."""
    from voiceforge.gui import worker
    worker.wait_for_workers(60)
    gc.collect()


if __name__ == '__main__':
    unittest.main()
