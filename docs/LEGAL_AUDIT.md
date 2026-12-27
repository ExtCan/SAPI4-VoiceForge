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

They contain **no** Microsoft or L&H files, no audio made with the original voices, no disassembly
of their code and no tables of what their engines say for lists of words. Data taken out of those
files is limited to a few small parameter tables (about 630 numbers in all) that are needed to
interoperate; section 3 lists each one with its source, its size and why it is kept. Everything
else that VoiceForge needs is read from, or built with, the user's own copy at run time.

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
| Engine-derived pronunciation tables: `lexicon.tsv.gz` (the engine's pronunciation of up to 20,000 frequent words and of the everyday words of the English spelling dictionaries found on the user's computer), `frontend_tables.json.gz` (its readings of numbers, years, letters, abbreviations, months and symbols) | `voiceforge/ms/data/` | word-to-pronunciation tables taken from the engine | built on the user's computer from the user's engine by `voiceforge setup` (`voiceforge/firstrun.py`, a few minutes) |
| The letter-to-sound tree `lts.json.gz` | `voiceforge/ms/data/` | the development copy was trained on about 58,000 engine pronunciations and reproduces 97 % of the lexicon above, so it is treated like the table itself | trained by `voiceforge setup` from the user's own captures (about 100,000 words: the lexicon, the rest of the harvested words, Windows' English message text and regular inflections) |
| Engine-recorded test fixtures | `tests/data/ms_cart/` (15 MB: every decision-tree lookup of the three voices, the engine's segment pipeline for 3 x 415 phrases, and the engine's answers for 7 synthetic stream sets) | engine output | the tests that use them skip when they are missing; the recorder (`research/ms_cart/oracle/`) recreates them from the user's engine |
| Intermediate captures of the front-end build | `research/build_scripts/frontend_data/corpus/` (already deleted) | engine output | recreated by the capture scripts |
| English spelling dictionaries (hunspell `.dic` word lists such as `en_US.dic`) | installed by other programs on the user's computer (Adobe Acrobat and Reader, Firefox, Thunderbird, LibreOffice); never in the repository or the release | third-party word lists | `voiceforge setup` reads the ones it finds in the program folders as query words, besides the words it collects from the Python documentation, VoiceForge's docs and the user's pack and engine: the user's engine reads each word, and only its pronunciations are kept, in the user's own `lexicon.tsv.gz` (above), which is never distributed. The dictionaries are not copied. The old letter-to-sound tree, trained on the build machine with a hunspell list, is no longer shipped |
| Our own built binaries (`VoiceForge.exe`, `sapi4render.exe`, `vfharness.exe`, `lhtext.exe`, `agentspeak.exe`, `FantasiaX.dll`, `fxdsp64.dll`) and research oracles | `tools/`, `research/*/oracle/` | binaries do not belong in git | built from source with MSVC (each tool has `build.cmd`; CI builds them) and attached to the GitHub release as `VoiceForge-<version>-win.zip` |
| Builders' scratch | `build_tmp/` | working files, logs, listings, renders | not needed |
| The original research notes, reference renders and listening demos | outside the repository (`Decompiled/notes`, `Decompiled/reference`, `Decompiled/demo`) | working notes that quote dumps and disassembly; audio made with the original voices | the curated specifications in `docs/formats/` replace the notes; renders are made on the user's computer |

## 3. What is in the repository, and why

* **Source code.** All of it was written for VoiceForge. The Microsoft back end reproduces the
  engine's output bit for bit by reimplementing its algorithm; its large constant tables are either
  computed from formulas (window and sine tables) or **read from the user's own `msttssyn.dll` at
  run time** (the resampler coefficients, `voiceforge/ms/synth.py`). The only engine data copied
  into the source are the small parameter tables listed under "Small engine parameter tables" below.
* **SAPI 4 declarations** (`tools/sapi4render/sapi4.h`, `tools/fantasiax/sapi4x.h`) were
  reconstructed without the SAPI 4 SDK, from the interface and class identifiers registered by the
  installed runtime and from experiments with the running engines. They declare only what is needed
  to call the interfaces.
* **Format documentation** (`docs/formats/`, `docs/FORMATS.md`) describes the file layouts and the
  engines' observable behaviour. It cites addresses and individual constants where that explains a
  format; it does not reproduce code listings or bulk data. The only engine tables it prints in full
  are small ones from the list below: the TruVoice stock rows (`truvoice.md`), the Microsoft reverb
  presets (`ms-dsp.md`) and the L&H codec field widths (`lh-truvoice.md`).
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
* **The Wave Synth** (`voiceforge/wavesynth/`) makes its sound itself. Its phone table
  (`phones.py`) gives formants from published measurements of speech (Klatt 1980; Peterson and
  Barney 1952), and nothing from the engines' data. Only the phone names are the engine's (see
  *Identifiers*). The text is read by the user's own engine, or by VoiceForge's own front end.
* **Screenshots** in `docs/images/` show only VoiceForge's own windows.
* **The icon** (`voiceforge/gui/assets/`) is generated by `tools/launcher/make_icon.py`.

### Small engine parameter tables

These few tables were copied out of the engines' DLLs, because VoiceForge cannot interoperate
without them. Each is a short list of settings (levels, rates, delays, field widths). None holds
voice data, words, pronunciations, audio or code. Together they are about 630 numbers, taken from
DLLs of 0.3 to 1.3 MB. A later version may read them from the user's DLL at run time, as it already
does for the resampler coefficients. A new table may be added only with an entry here
(CONTRIBUTING.md).

| Table | Where | Taken from | Size | Why it is kept |
|---|---|---|---|---|
| TruVoice stock speaker settings (`STOCK_ROWS`, `STOCK_TABLES`) | `voiceforge/tv/engine.py`; printed again in `docs/formats/truvoice.md` ("Stock rows") | `tv_enua.dll` 6.0.0.10: the speaker rows at 0x100cc368 and the per-speaker pitch, speed, intonation, voice gain, tilt and frication tables (0x100cc5c0-0x100cc6e0, 0x101287c8) | 10 speakers x 15 row fields + 7 tables x 10 values = 220 integers | the starting values of the 10 TruVoice speakers: the Character Voices page shows them, resets to them and checks them against the crash limits. Voices are always built from the user's own DLL, and the tests compare these values with it |
| TTS3000 SAPI step tables (`SAPI_STEP_TABLES`) | `voiceforge/lh/backend.py` | the pack's `Lhsapi30.dll`: pitch tables at 0x1003b858 / 0x1003ba08, speed tables at 0x1003bd68 / 0x1003bbb8 | 9 languages x 2 genders x (9 pitch + 9 speed) = 324 integers | which SAPI pitch and speed values MS Agent must send to reach each step of a character voice, without loading the DLL |
| Microsoft reverb presets (`REVERB_PRESETS`) | `voiceforge/ms/synth.py` and its prototype `research/ms_dsp/synth.py`; printed again in `docs/formats/ms-dsp.md` | `msttssyn.dll` 4.0.4.2512: the 7 reverb structs in `.rdata` (0x6371f018-0x6371f108) | 7 presets, 53 numbers (levels in dB, delays in ms, damping) | the bit-exact back end needs them for the stock effect variants that use reverb (Hall, Stadium, Space, RoboSoft) |
| L&H codec field widths | `voiceforge/lh/voicefont.py` and `research/lh_truvoice/truvoice.py` (two 10-byte signatures), `docs/formats/lh-truvoice.md` section 3.3 | the TTS3000 voice-font codec (`Engvm160.dll`) | 3 x 12 small integers | format facts: how many bits each parameter group takes in a voice font. The signatures find the tables in the user's own DLL |

**Measurements, not copies.** The following record what the engines did when VoiceForge ran them;
they are not tables stored in the DLLs:

* the parameter limits and crash ranges in `voiceforge/limits.py`, from sweeps;
* `_TV_GAP_FRONTIER_SRC` in the same file: 25 lists of (F2, F3) formant-code pairs, 684 numbers in
  all. They were recorded at a breakpoint inside `tv_enua.dll` while it read test sentences, and
  predict where TruVoice crashes;
* the per-speaker breath limits in `voiceforge/tv/backend.py`;
* the prosody model described above.

## 4. Users' responsibilities

To use VoiceForge you need your own lawful copy of the engines and voices you work with, and you
are responsible for following their licence terms. Voices you make with VoiceForge are derived from
the original voices: share VoiceForge projects and design files freely, but think about the
original licence before you distribute voice files (`.vce`, patched DLLs) or recordings made with
them.

## 5. How the checks are enforced

* `.gitignore` blocks binaries, voice data, audio, listings, the engine-derived data files and the
  engine-recorded fixtures.
* CI (`.github/workflows/ci.yml`) fails when a tracked file breaks the rules below, and runs the fast
  test suite on a runner without any engine, pack or engine-derived data, where every test that
  needs them must skip.
* `tools/make_release.py` holds the rules in one place (forbidden file types, engine file names,
  engine-derived data files, excluded folders, the 4 MB limit). `--check-repo` applies them to every
  file git tracks: no PE (`MZ`) or RIFF headers at all, no forbidden type, name, data file or folder,
  and a `.gitignore` that blocks every forbidden type. CI runs it on every push and pull request.
* The same script checks the finished zip: only the listed binaries may have a PE header; no
  RIFF/WAVE files, voice files, listings or engine-derived data; `voiceforge/ms/data` may hold only
  the prosody model; no file over 4 MB; no trace of the build machine's user name.
* Tables are reviewed by hand: `py -X utf8 tools/make_release.py --scan-tables 9` lists every
  tracked text file with a run of 9 or more numbers. For 1.0.0 each hit was checked. They are the
  tables listed in section 3, format constants (codebook sizes), interface and class identifiers
  (GUIDs), addresses, VoiceForge's own presets, curves and configuration, measured limits, and test
  inputs. Repeat the review when a file appears in that list for the first time.
* Before publishing, every blob in the history was scanned with the same rules (PE and RIFF headers,
  forbidden types, names and folders, large files), and the tracked files for word-pronunciation
  pairs and disassembly-like lines. The last scan (2026-12-01) found none of the forbidden files in
  any commit, no disassembly listings, and only test words and examples (at most 14 distinct
  words per file) where words and phones stand together.
