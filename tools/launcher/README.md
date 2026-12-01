# VoiceForge.exe (desktop program launcher)

`VoiceForge.exe` in the VoiceForge folder opens the desktop program. It is a small native Windows
program (C, MSVC, GUI subsystem, so no console window appears) that finds a suitable Python and runs
`pythonw -m voiceforge gui`. The program itself is the Python package `voiceforge.gui`
(Tkinter, standard library only, plus numpy).

## How it finds Python

In this order, testing each candidate with a quick hidden check (Python 3.9 or newer, numpy and
tkinter importable):

1. the `VOICEFORGE_PYTHON` environment variable (a `python.exe`, a `pythonw.exe` or the folder holding them);
2. `VoiceForge.ini` next to the exe:

   ```ini
   [python]
   path=C:\Python312\python.exe
   ```

3. the Python launcher (`py -3`);
4. the registry: `HKCU` / `HKLM` `Software\Python\PythonCore\<version>\InstallPath`, newest first,
   64- and 32-bit views;
5. `python.exe` / `pythonw.exe` on the PATH (Microsoft Store aliases are skipped, because a missing
   Store Python would open the Store).

The first working one is started directly through its `pythonw.exe`, with the current folder and
`PYTHONPATH` set to the exe's folder; any arguments given to the exe (for example a `.vce` dropped on
it, or `--page designer`) are passed on to `voiceforge gui`. Output and errors go to
`%TEMP%\VoiceForge-launch.log`.

A Python you name yourself (`VOICEFORGE_PYTHON` or `VoiceForge.ini`) is never skipped silently. When it
does not exist, is older than 3.9, or lacks numpy or tkinter, a warning names the setting and the
reason and offers to start with the next Python found (OK) or to stop (Cancel); when no other Python
works either, the final message leads with that setting. The first lines of the launch log say which
Python was started and which named one was skipped and why. `VOICEFORGE_LAUNCH_LOG` moves the log
(the tests use it).

The exe also passes its own path to the program as `VOICEFORGE_EXE`. The program gives its window
that path as the relaunch command (with the AppUserModelID `VoiceForge.Desktop.1`), so **Pin to
taskbar** on the running window pins `VoiceForge.exe`, not `pythonw.exe`. Started with
`python -m voiceforge gui`, the program uses the `VoiceForge.exe` next to the `voiceforge` folder when
there is one.

When no Python is found, when it lacks numpy (the message names the interpreter and the exact
`pip install` command) or tkinter, when the exe was moved away from the `voiceforge` folder, or when
the program stops before its window appears (the message shows the end of the log), a message box
says what to do.

## Building

```bat
tools\launcher\build.cmd            :: writes VoiceForge.exe into the VoiceForge folder
tools\launcher\build.cmd other.exe  :: or somewhere else
```

It uses MSVC (x86, found through vswhere or `%VCVARS32%`), links the C runtime statically and embeds
the icon, the version information and a manifest (per-monitor DPI aware, common controls 6, runs as
the invoking user). The 32-bit exe runs on every Windows and starts 64-bit and 32-bit Pythons alike.

The icon `voiceforge/gui/assets/voiceforge.ico` (16 to 256 px) and the window PNGs are drawn by
`make_icon.py` (needs pillow; only for redrawing them):

```bat
py tools\launcher\make_icon.py
```

## Files

| File | Purpose |
|---|---|
| `launcher.c` | the program |
| `launcher.rc`, `launcher.manifest` | icon, version information, manifest |
| `build.cmd` | MSVC build |
| `make_icon.py` | draws the icon and PNGs |

No PyInstaller-style bundle is made: the exe needs an installed Python with numpy. Packaging a
standalone build is a possible later step.
