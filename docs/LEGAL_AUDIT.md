# Legal audit of the repository

This page records what the public VoiceForge repository and release zip contain, what was kept out
and why. It was written for the first public release (1.0.0, 2026-12-01) and must be kept up to date
when data files or binaries are added. It is a description of the project's own policy, not legal
advice.

## 1. The principle

VoiceForge is interoperability software. It reads and writes the file formats of the 1999 text to
speech engines that MS Agent used (Microsoft's SAPI 4 engine `msttssyn.dll` with the voices Sam,
Mary and Mike; Lernout & Hauspie TTS3000 and TruVoice), and it drives those engines to speak. It
works only with **the user's own copy** of those engines and voices (for example the installers of
the MS Agent Beginner Pack, or engines already installed on the PC).

Therefore the repository and the release contain **only VoiceForge's own work**:

* source code (Python, C, C++) written for this project, including reimplementations of file
  formats and algorithms that were worked out by observing the original engines;
* documentation of those formats and of the engines' observable behaviour;
* binaries built from that source code, as release assets only (they are not in git).

They contain **no** Microsoft or L&H files, no data taken out of those files, no audio made with
the original voices, no disassembly of their code and no tables of what their engines say for lists
of words. Everything of that kind that VoiceForge needs is read from, or built with, the user's own
copy at run time.

VoiceForge is not affiliated with, endorsed by or sponsored by Microsoft Corporation, Lernout &
Hauspie, or the current owners of their speech technology. The names Microsoft, Windows, MS Agent,
SAPI, Lernout & Hauspie, TruVoice and the character names are trademarks of their owners and are
used only to say what VoiceForge works with.

## 2. What was kept out, and how VoiceForge gets it instead

The development tree on the build machine held all of the following. None of it is tracked in git
(`.gitignore` blocks it, and CI fails if such a file is ever tracked), and `tools/make_release.py`
refuses to build a zip that contains it.

| What | Where it was in the development tree | Why it is excluded | What VoiceForge does instead |
|---|---|---|---|
| The pack's installers | outside the repository (the folder above it) | Microsoft / L&H software | reads the user's copy (`VOICEFORGE_PACK`, or the folder that holds VoiceForge) |
| Unpacked engine DLLs, voices and streams | outside the repository (`Decompiled/extracted`, `streams`) | Microsoft / L&H files and data | unpacks the user's installers on demand (`voiceforge unpack`) or uses installed engines |
| Copies of `msttssyn.dll` | `research/ms_cart/oracle/build/`, `research/ms_dsp/oracle/msttssyn_copy.dll`, `research/ms_header/tmp/eng*/` | Microsoft binary | uses the installed or unpacked DLL; never modifies it |
| Copies and repacks of Sam, Mary and Mike (`.vce`, `.cfg`) | `research/ms_header/tmp/` (about 59 MB) | Microsoft voice data, even when rewritten by VoiceForge | the user's stock voices are read at run time |
| Renders of the original voices (WAV) | `research/ms_header/tmp/eng*/*.wav`; demo folders outside the repository | audio made with the original voices | renders are made on the user's computer |
| Disassembly and listings of engine code | `research/ms_dsp/tmp/msttssyn.asm` (3.4 MB), `research/ms_dsp/tmp/f_*.asm`, the function listings in `research/ms_header/tmp/*.txt`, builders' scratch in `build_tmp/` | copies of Microsoft code | the docs describe the formats and cite addresses where needed |
| Raw engine buffers and dumps | `research/ms_dsp/tmp/*.f32`, `*.bin`, `*.i8` (decoded units, filter outputs, the noise table) | engine output | tests compare against the user's engine at run time, or against SHA-1 digests |
| Engine-derived pronunciation tables: `lexicon.tsv.gz` (the engine's pronunciation of about 18,000 words), `frontend_tables.json.gz` (its readings of numbers, years, letters, abbreviations, months and symbols) | `voiceforge/ms/data/` | word-to-pronunciation tables taken from the engine | built on the user's computer from the user's engine by `voiceforge setup` (`voiceforge/firstrun.py`, 1-3 minutes) |
| The letter-to-sound tree `lts.json.gz` | `voiceforge/ms/data/` | it was trained on about 58,000 engine pronunciations and reproduces 97 % of the lexicon above, so it is treated like the table itself | trained by `voiceforge setup` from the user's own captures |
| Engine-recorded test fixtures | `tests/data/ms_cart/` (15 MB: every decision-tree lookup of the three voices, the engine's segment pipeline for 3 x 415 phrases, and the engine's answers for 7 synthetic stream sets) | engine output | the tests that use them skip when they are missing; the recorder (`research/ms_cart/oracle/`) recreates them from the user's engine |
| Intermediate captures of the front-end build | `research/build_scripts/frontend_data/corpus/` (already deleted) | engine output | recreated by the capture scripts |
| A hunspell `en_US.dic` word list | found on the build machine, never in the repository | third-party word list | the old letter-to-sound tree used its stems as query words; that tree is no longer shipped, and `voiceforge setup` does not use hunspell (it collects words from the Python documentation, VoiceForge's docs and the user's pack and engine) |
| Our own built binaries (`VoiceForge.exe`, `sapi4render.exe`, `vfharness.exe`, `lhtext.exe`, `agentspeak.exe`, `FantasiaX.dll`, `fxdsp64.dll`) and research oracles | `tools/`, `research/*/oracle/` | binaries do not belong in git | built from source with MSVC (each tool has `build.cmd`; CI builds them) and attached to the GitHub release as `VoiceForge-<version>-win.zip` |
| Builders' scratch | `build_tmp/` | working files, logs, listings, renders | not needed |

## 3. What is in the repository, and why that is fine

* **Source code.** All of it was written for VoiceForge. The Microsoft back end reproduces the
  engine's output bit for bit by reimplementing its algorithm; the constants it needs are either
  computed from formulas (window and sine tables) or **read from the user's own `msttssyn.dll` at
  run time** (the resampler coefficients, `voiceforge/ms/synth.py`). No table is copied out of an
  engine into the source.
* **SAPI 4 declarations** (`tools/sapi4render/sapi4.h`, `tools/fantasiax/sapi4x.h`) were
  reconstructed without the SAPI 4 SDK, from the interface and class identifiers registered by the
  installed runtime and from experiments with the running engines. They declare only what is needed
  to call the interfaces.
* **Format documentation** (`docs/formats/`, `docs/FORMATS.md`) describes the file layouts and the
  engines' observable behaviour. It cites addresses and individual constants where that explains a
  format; it does not reproduce code listings or data tables.
* **Identifiers** (engine CLSIDs, voice mode GUIDs, phone names, the phone-to-IPA symbol tables) are
  facts needed to interoperate with the engines and MS Agent.
* **`voiceforge/ms/data/prosody_model.json.gz`** ships. It is VoiceForge's own statistical model of
  intonation and phrasing: 150 regression trees of depth 6 or less, plus a 297-node phrase-break
  tree, over numeric features (position in the sentence and phrase, punctuation, syllable counts,
  phone class, stress, word frequency rank).
  It was fitted to measurements of the engine's pitch and pauses on 1,000 sentences. It contains no
  words, pronunciations, audio or code: like the measured parameter limits in `voiceforge/limits.py`,
  it records observed behaviour, not the engine's data. (It can be refitted with
  `research/build_scripts/frontend_data/fit_prosody.py`.)
* **Test expectations** are small: a few dozen words with the phones the engine is known to use
  for them, and SHA-1 digests of engine output (`research/ms_dsp/golden.json`,
  `tests/test_ms_synth.py`), which identify output without containing it.
* **Melodies** for singing (`voiceforge/sing/melodies.py`) are public-domain tunes stored as note
  data, without lyrics. Effect presets use generic names.
* **Screenshots** in `docs/images/` show only VoiceForge's own windows.
* **The icon** (`voiceforge/gui/assets/`) is generated by `tools/launcher/make_icon.py`.

## 4. Users' responsibilities

To use VoiceForge you need your own lawful copy of the engines and voices you work with, and you
are responsible for following their licence terms. Voices you make with VoiceForge are derived from
the original voices: share VoiceForge projects and design files freely, but think about the
original licence before you distribute voice files (`.vce`, patched DLLs) or recordings made with
them.

## 5. How the checks are enforced

* `.gitignore` blocks binaries, voice data, audio, listings, the engine-derived data files and the
  engine-recorded fixtures.
* CI (`.github/workflows/ci.yml`) fails when a tracked file has one of those types, and runs the fast
  test suite on a runner without any engine, pack or engine-derived data, where every test that
  needs them must skip.
* `tools/make_release.py` checks the finished zip: only the listed binaries may have a PE header; no
  RIFF/WAVE files, voice files, listings or engine-derived data; `voiceforge/ms/data` may hold only
  the prosody model; no file over 4 MB.
* Before publishing, the history was scanned with `git ls-files` for PE (`MZ`) and RIFF headers,
  forbidden extensions and large files.
