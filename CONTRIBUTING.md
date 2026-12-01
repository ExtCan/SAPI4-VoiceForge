# Contributing to VoiceForge

Thank you for helping. VoiceForge is a small project with a few firm rules; most of them exist to
keep the repository legally clean and the original engines safe.

## The legal rule (read this first)

VoiceForge works **with** the original 1999 engines and voices; it never contains them. Do not add
to the repository, to an issue or to a pull request:

* Microsoft or Lernout & Hauspie files: installers, DLLs, voice files (`.vce`, `.cfg`, voice-font
  DLLs), dictionaries, MS Agent characters or any part of them;
* data extracted from those files (unpacked streams, unit tables, codebooks, decision trees);
* audio made with the original voices (WAV/LWV renders, demo clips, test recordings);
* disassembly or decompiled listings of their code (`.asm`, `.lst`, IDA/Ghidra exports);
* tables of what an engine says for a list of words (pronunciations, number readings). These are
  built on each user's computer by `voiceforge setup`.

Describing a file format, citing an address or a constant that is needed to interoperate, and
short excerpts needed to explain a format are fine; whole tables and dumps are not. If you are not
sure, ask in an issue first. [docs/LEGAL_AUDIT.md](docs/LEGAL_AUDIT.md) lists what is excluded and why.
`.gitignore` blocks the usual file types, and CI (`py tools/make_release.py --check-repo`) fails if
one of them is tracked.

The one exception is a **small parameter table** that VoiceForge cannot interoperate without, such as
an engine's stock speaker settings: a few hundred numbers at most, with no voice data, words or
code. Prefer reading it from the user's DLL at run time. If it has to be in the source, list it in
section 3 of [docs/LEGAL_AUDIT.md](docs/LEGAL_AUDIT.md) (where it is, where it comes from, its size
and why it is needed) in the same pull request.

Tests that need engine output must create it at run time from the tester's own engine, or skip
when it is missing. They must never ship it as a fixture.

## Setting up

* Windows 10 or 11 for anything that runs the original engines (they are 32-bit Windows DLLs). The
  file-format code, the effects and the offline paths also run elsewhere.
* Python 3.9 or newer with numpy (`py -m pip install numpy`). No other third-party packages: the
  package uses numpy and the standard library only (Tkinter for the desktop program).
* Your own copy of the voices: the MS Agent Beginner Pack installers or installed engines. Put the
  VoiceForge folder inside the pack folder (next to `MS Voices`), or set `VOICEFORGE_PACK`.
* Optional, for the helper programs in `tools/`: Visual Studio (Desktop development with C++). Every
  tool has a `build.cmd` that finds the compiler with vswhere. VoiceForge also builds a missing tool
  on first use when it finds MSVC.
* `py -m voiceforge setup` once, to build the offline pronunciation data from your engine.

## Tests

```bat
py -X utf8 run_tests.py --fast          :: quick: skips the tests that drive the original engines
py -X utf8 run_tests.py                 :: everything (about 30 minutes with the engines present)
py -X utf8 run_tests.py ms_voice fx_dsp :: some modules only
```

* Use `unittest`. Each module has `tests/test_<module>.py`.
* A test that needs the pack, an engine, a built tool or the first-run data must **skip** (not fail)
  when it is missing. CI runs the fast suite on a Windows runner that has none of them.
* Mark slow engine tests so that `VOICEFORGE_FAST=1` skips them.
* Tests must never install anything, write the registry or write to system folders.

## Code rules

* Library code never writes the registry or system folders. Installs happen only through the
  scripts VoiceForge writes and the user runs. Never modify an installed engine DLL; work on copies.
* No `print` in library code: use `logging.getLogger('voiceforge.<module>')`. Raise the exceptions
  in `voiceforge/errors.py`.
* Paths come from `voiceforge.paths`; never hard-code a drive or user folder.
* Nothing in the package imports from `research/`.
* Desktop program: every interactive widget gets a tooltip (a test walks the widget tree), long work
  runs in a background job with progress and Cancel, and both the light and dark themes must look
  right. New features get a manual topic in `voiceforge/gui/manual/` and a CLI command.
* Keep the bit-exact parts bit-exact: the Microsoft back end and the file writers have
  round-trip tests against the original engine.
* The engines have hard limits that crash them; `voiceforge/limits.py` records them. New parameters
  get a range there.

## Pull requests

1. Fork, create a branch, and keep the change focused.
2. Run `py -X utf8 run_tests.py --fast` (and the full suite for engine-related changes, if you have
   the engines).
3. Describe what you verified with the real engines, and how.
4. Update the docs and the "Unreleased" section at the top of `CHANGELOG.md`.

## Reporting problems

Open an issue with the VoiceForge version (`py -m voiceforge --version`), Windows and Python
versions, the output of `py -m voiceforge engines`, and the steps to reproduce. Please do not attach
renders of the original voices or files from the pack.

By contributing you agree that your contribution is licensed under the MIT license of the project.
