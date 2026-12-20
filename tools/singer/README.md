# VoiceForge Singer (`VoiceForge Singer.vst3`): the FL Studio plugin

A 64-bit VST3 instrument. FL Studio sends it the notes of its piano roll; you type the words into its window;
it sings them with any VoiceForge voice. The plugin is the thin part: every audio block it tells VoiceForge's
singer (`python -m voiceforge.singer serve`, a hidden process it starts) what FL Studio played, and it plays
what the singer sends back. How the singer sings, and every message between the two: `docs/SINGER.md`. User
guide: the manual's "FL Studio singer" page (`voiceforge/gui/manual/23-fl-studio-singer.md`).

## Files

| File | What |
|---|---|
| `plugin.h`, `plugin.cpp` | the instrument (`SingleComponentEffect`: processor and controller in one): buses, `process()` (the transport and the notes to the singer, the singer's edits to the output), the saved state, the latency it reports (the singer's lookahead) |
| `schedule.h`, `schedule.cpp` | what the plugin will play: the C++ twin of `voiceforge/singer/schedule.py`, sample for sample, applying an edit without allocating or copying on the audio thread |
| `link.h`, `link.cpp` | the singer process: finding and starting it (in a job object, so it ends with FL Studio), the session, writer and reader threads, the message frames, the log |
| `pyfind.h`, `pyfind.cpp` | where VoiceForge is (`VOICEFORGE_HOME`, a folder above the plugin, or `Contents\Resources\VoiceForge Singer.ini`), which Python runs it (as `VoiceForge.exe` looks: `tools/launcher`), starting hidden processes |
| `view.h`, `view.cpp` | the window: Win32 controls, a tooltip on each, scaled to the screen; the lyrics window (`IDD_LYRICS`) |
| `settings.h`, `settings.cpp` | the voice, the lyrics, the lookahead and the nine singing settings (the table of `voiceforge.sing.render.PARAMS`; a test keeps them equal) |
| `spsc.h`, `jsonw.h` | lock-free queues for the audio thread; JSON writing without allocation (and UTF-8 helpers) |
| `factory.cpp`, `ids.h` | the class factory: name, version, class id (never changes: projects find the plugin by it) |
| `singer.rc`, `resource.h`, `singer.manifest` | version information, the lyrics window, the current look of the Windows controls |
| `build.cmd` | MSVC x64 build (below) |
| `install.cmd`, `uninstall.cmd` | copy the plugin into the VST3 folder and tell it where VoiceForge is; remove it (run as administrator) |
| `test/schedule_test.cpp` | runs schedule operations through `schedule.cpp`, for `tests/test_singer_plugin.py` to compare with the Python schedule |
| `test/hosttest.cpp` | a small VST3 host: plays a song through the plugin as FL Studio would (in real time or as an export), writes what it sang, saves and loads its state, opens its window; the tests and the listening samples use it |
| `LICENSE-VST3-SDK.md` | the licence of the Steinberg code compiled into the plugin |

## Build

You need Visual Studio 2022 or newer with the C++ x64 tools, and Steinberg's VST3 SDK, version 3.8.1
(MIT licence). Three of its parts are used: `base`, `pluginterfaces` and `public.sdk`. Get them at the tag
`v3.8.1_build_84`, each into a folder of that name (as the CI does, `.github/workflows/ci.yml`):

```
git clone --depth 1 --branch v3.8.1_build_84 https://github.com/steinbergmedia/vst3_base           vst3sdk\base
git clone --depth 1 --branch v3.8.1_build_84 https://github.com/steinbergmedia/vst3_pluginterfaces vst3sdk\pluginterfaces
git clone --depth 1 --branch v3.8.1_build_84 https://github.com/steinbergmedia/vst3_public_sdk     vst3sdk\public.sdk
```

Then set `VST3_SDK` to that `vst3sdk` folder (or put the folder here, as `tools\singer\vst3sdk`) and run
`build.cmd`. It makes:

- `VoiceForge Singer.vst3\Contents\x86_64-win\VoiceForge Singer.vst3`: the plugin (the `VoiceForge Singer.vst3`
  folder is what VST3 hosts load);
- `obj\schedule_test.exe`, `obj\hosttest.exe` and `obj\validator.exe` (Steinberg's plugin checker).

The SDK is compiled once into `obj\sdk` and `obj\hosting`; `build.cmd clean` starts afresh.

## Install

Right-click `install.cmd` and choose **Run as administrator**. It copies the bundle into
`C:\Program Files\Common Files\VST3` and writes `Contents\Resources\VoiceForge Singer.ini` there with this
VoiceForge folder (`[voiceforge] folder=`), so the plugin can start the singer. `uninstall.cmd` removes it.
A plugin left inside the VoiceForge folder (as `build.cmd` makes it) finds VoiceForge by itself: a host that
can load plugins from any folder can use it without installing.

## Test

```
tools\singer\obj\validator.exe "tools\singer\VoiceForge Singer.vst3"
py -X utf8 -m unittest tests.test_singer_plugin -v
```

`tests/test_singer_plugin.py` (skipped while the plugin is not built) compares the C++ schedule with the Python
one, an export through the plugin with the Python model of the plugin (`voiceforge.singer.client`), sample
for sample, and checks real-time timing, the saved state, a change of sample rate, a plugin scan (the singer
must not start), the window and the validator. The tests point the plugin at their own Python
(`VOICEFORGE_PYTHON`) and log (`VOICEFORGE_SINGER_LOG`).

`hosttest.exe "VoiceForge Singer.vst3" job.json` plays a job: see the top of `test/hosttest.cpp`.

## Environment

| Variable | Use |
|---|---|
| `VOICEFORGE_HOME` | the VoiceForge folder (instead of looking for it) |
| `VOICEFORGE_PYTHON` | the Python that runs the singer (instead of looking for it) |
| `VOICEFORGE_SINGER_LOG` | the log file (default `%TEMP%\VoiceForge-singer.log`; started afresh above 4 MB, the old one kept as `.old`) |

## Licences

The plugin's own code is VoiceForge's (MIT, `LICENSE` in the VoiceForge folder). It is compiled with parts of
Steinberg's VST3 SDK, under the MIT licence in `LICENSE-VST3-SDK.md`. VST is a registered trademark of Steinberg
Media Technologies GmbH.
