# VoiceForge user guide

This guide covers every command of the `voiceforge` command line, the desktop program
(`VoiceForge.exe`, section 3) and every panel of VoiceForge Studio (section 4). The desktop program has
its own task-oriented manual (the **Manual** page inside it, also in [manual/](manual/README.md)). For a
guided first session see [TUTORIAL.md](TUTORIAL.md); for what each design parameter
does to the sound, with measurements, see [VOICE_DESIGN.md](VOICE_DESIGN.md); for installation into
SAPI 4 / MS Agent in depth see [INSTALLING_VOICES.md](INSTALLING_VOICES.md).

Run the command line as `py -m voiceforge ...` from the `VoiceForge` folder (or `voiceforge ...`
after `pip install -e .`). On Windows consoles add `-X utf8` if voice names print oddly.

## 1. Basics

### 1.1 Naming voices

| You type | Meaning |
|---|---|
| `sam`, `mary`, `mike` (also `female`, `male`) | the stock Microsoft voices from the pack |
| `path\to\voice.vce` | a Microsoft voice file; the `.cfg` with the same name is loaded too |
| `path\to\Name.vfvoice` | a VoiceForge project folder (made by `decompile`, `design -o X.vfvoice`, Studio) |
| `lh:eng:male`, `lh:ged:female`, `lh:engvm160` | an L&H TTS3000 voice of the pack (language code + gender) |
| `path\to\Engvm160_new.dll` | an L&H voice DLL, e.g. one VoiceForge patched |

L&H language codes: `dun` Dutch, `eng` British English, `frf` French, `ged` German, `iti` Italian,
`jpj` Japanese, `kok` Korean, `rur` Russian, `spe` Spanish.

### 1.2 Common options and exit codes

Every command has `--help`. `-v/--verbose` prints log messages (and, if something fails, the Python
traceback); `-q/--quiet` prints only errors. Commands that report data accept `--json`.

Exit codes: `0` success, `1` error (bad input, invalid voice, engine failure; one clear message, no
traceback), `2` usage error (unknown option, missing argument), `130` interrupted.

### 1.3 Where things come from and go

* The pack is found automatically when `VoiceForge` sits inside it; otherwise set `VOICEFORGE_PACK`
  (the folder holding `MS Voices`) or `VOICEFORGE_EXTRACTED` (a folder of unpacked installers).
* The first command that needs a stock voice unpacks the installers into
  `<pack>\Decompiled\extracted` (pure Python, a few minutes once).
* Temporary renders and Studio files go to the work folder: `%LOCALAPPDATA%\VoiceForge`
  (`VOICEFORGE_WORK` overrides).
* The original engines: `tools\sapi4render\sapi4render.exe` (Microsoft engine and the L&H SAPI 4
  engines) and `tools\vfharness\vfharness.exe` (L&H voice DLLs). `voiceforge engines` shows what was
  found. Neither tool writes the registry.

### 1.4 Speaking paths (Microsoft voices)

| `--engine` | What runs | Exact? |
|---|---|---|
| `engine` | the original `msttssyn.dll` loads your `.vce` from a private temporary folder | yes, by definition |
| `hybrid` | the engine's front end (phones, durations, F0) + VoiceForge's back end with your voice's data | bit-identical to `engine` while the voice keeps the stock phone set and trees |
| `python` | VoiceForge's front end + prosody model + back end, no engine at all | the back end is bit-exact; text-to-phones and intonation are a trained model |
| `auto` (default) | `engine`, else `hybrid`, else `python` | |

## 2. Commands

### `setup` - first run: build the offline pronunciation data

```
voiceforge setup [--status] [--force] [--out DIR] [--threads N] [--words N] [--extra-words N]
                 [--dictionary FILE] [--no-dictionary] [--json]
```
Builds the offline pronunciation data (`lexicon.tsv.gz`, `lts.json.gz` and `frontend_tables.json.gz`
in `voiceforge\ms\data`: how the Microsoft engine reads English words, numbers and abbreviations)
from **your own** copy of the Microsoft engine. VoiceForge does not ship this engine-derived data.
It takes a few minutes and installs nothing; the desktop program offers the same step on its Home
page (**One-time setup**, **Build now**). The offline `python` speaking path, singing lyrics, the
speech editor's offline mode and `adapt-script` need it; everything that runs the original engines
works without it.

The words come from text already on your computer (the Python documentation, VoiceForge's own
documentation, the voice installers and Windows' English message text), which is mostly technical.
So the setup also reads the English spelling dictionaries that other programs installed (Adobe
Acrobat and Reader, Firefox, Thunderbird, LibreOffice: hunspell `.dic` files in their program
folders) and lets the engine read their everyday words, which go into the lexicon too. `--status`
names the dictionaries it finds. Without one the setup still works, with fewer words in the
lexicon: unknown words are then left to the letter-to-sound rules, which get many everyday words
wrong.

`--status` only reports whether the data is there and can be built; `--force` rebuilds it. Rebuild data
made with VoiceForge 1.3.0 or earlier once: that setup misread a few words (for example "ore" as
"Oregon" and "no" as "no one") and did not use the spelling dictionaries.
`--threads N` runs N engine renders in parallel (default: CPU cores minus 1, 2 to 8). `--words N`
most frequent words of that text go into the lexicon (default 20000); `--extra-words N` more words
only train the letter-to-sound rules (default 40000). `--dictionary FILE` uses that spelling
dictionary instead of the ones found (give it more than once for several); `--no-dictionary` uses
none. `--out DIR` writes the files elsewhere (the offline front end reads only
`voiceforge\ms\data`).

### `unpack` - unpack the pack installers

```
voiceforge unpack [PACK|INSTALLER.exe] [-o DIR] [--list] [--force]
```
Unpacks every installer below the pack folder into `<pack>\Decompiled\extracted\<installer>\`, or one
installer into `DIR\<installer>\`. `--list` only lists each installer's files (`-v` shows every
file). An existing non-empty destination is kept unless `--force`.

### `list` - what voices are available

```
voiceforge list [--projects DIR ...] [--no-installed] [--json]
```
Shows the stock Microsoft voices, project folders (found in the current folder, the work folder,
`<pack>\Decompiled\projects` and any `--projects DIR`), the 18 L&H voices of the pack, the SAPI 4
voices installed on this computer (asked through the original engines; skip with `--no-installed`)
and custom voices installed with VoiceForge.

### `info` - what is inside a voice

```
voiceforge info VOICE [--units] [--json]
```
For a Microsoft voice: name, GUID, gender, age, speaker and style text, base pitch and speed, phone,
senone, tree-node and unit counts, stream sizes, every variant with its effects. A note appears when
the `.cfg` header that variants inherit from disagrees with the voice (stock Sam's says 113 Hz /
170 wpm, Mike's values; Sam is 100 Hz / 150 wpm). `--units` adds unit counts per phone. For an L&H
voice: speaker name, CLSID, codec, segment counts, the nine speaker presets, the volume table and the
voice-quality floats.

### `decompile` - voice to editable files

```
voiceforge decompile VOICE -o DIR [--wavs [SPEC]] [--sample-text TEXT] [--engine E] [--force]
```
**Microsoft voice** -> `DIR\<Name>.vfvoice\` (or exactly `DIR` when it ends in `.vfvoice`):

| File | Content (edit freely) |
|---|---|
| `voice.json` | identity (name, GUID, gender, age, speaker, style, pitch, speed, preference, language) and the remaining header fields |
| `phones.txt` | the phone set (PhoneFile) |
| `trees.json` | the decision trees that pick a unit for a phone in context |
| `senones.csv` | per unit: duration mean / spread (ms) and the two energy values (loudness) |
| `inventory/` | `header.json`, `codebooks.npz` (LSF and excitation codebooks), `units.npz` (all frames), `units.csv` (overview) |
| `variants.json` | effect variants: name, GUID, `\Chr` tag, effects, pitch/speed overrides, the inherited `.cfg` header |
| `altunits.json`, `cdb.txt`, `extra/` | unit substitutions, the Cdb stream, unknown streams |

`--wavs` adds `previews\units\NNNN_<label>.wav` (natural prosody) and `previews\sample_<mode>.wav` (a
sentence per mode, spoken by `--engine`). SPEC: `first:N` (default 40), `all`, or phone queries such as
`AA1,S`.

**L&H voice** -> `DIR\<Stem>.voicefont.json` (identity, codec, speaker presets, voice quality, pitch and
volume tables, phones, one record per segment), `<Stem>.frames.npz` (every frame of every segment:
12 reflection coefficients, RMS index, aspiration, voicing) and, with `--wavs`, approximate WAV
previews (`first:N` or `all`, which also writes a zip of every segment).

### `compile` - project folder to `.vce`

```
voiceforge compile PROJECT [-o OUT.vce] [--no-cfg] [--no-check] [--new-guid]
```
Writes `OUT.vce` and, when the project has variants, `OUT.cfg`. The voice is validated first; with
errors nothing is written (`--no-check` forces it, which can crash the engine). A warning reminds you
when the project still carries a stock GUID, which `install` refuses (it would collide with the
installed Sam, Mary or Mike). `--new-guid` gives the compiled voice and its variants fresh mode GUIDs.
The project folder keeps its old GUIDs, so every `--new-guid` compile picks new ones; to keep them,
store them in the project with `voiceforge decompile OUT.vce -o PROJECT.vfvoice --force` (or put the
new `guid` into `voice.json` by hand).

### `speak` - text to WAV

```
voiceforge speak VOICE "TEXT" [-o OUT.wav] [--engine auto|engine|hybrid|python]
                 [--rate X] [--pitch X] [--volume X] [--variant NAME] [--phones] [--text-file F] [--play]
```
`--rate 1.5` speaks 1.5 times as fast, `--pitch 0.8` lowers the whole contour, `--volume` is linear
(the engine caps it at 1). `--variant` takes a variant name, GUID or number; hidden tag-only variants
(stock "Sam Whisper") are reached through their `\Chr` tag automatically. On the engine paths the
text may contain SAPI 4 tags such as `\Pau=300\`, `\Pit=140\`, `\Spd=180\`, `\Rst\`. `--phones` takes
phones instead of text: `"HH AH0 L OW1 # W ER1 L D ."` (`#` = word boundary). `TEXT` may be `-` for
standard input. Default output `speech.wav`; `--play` plays it (Windows).

For L&H voices: plain text goes through the language's SAPI 4 engine (needs the L&H runtime
installed); `--phones` renders a voice-alphabet phone string (`"#h@'loU 'wQld#"`: one byte per phone, `#` pause, `'` stress) with the original
DLL through the harness, with `--speaker 1..9`, `--rate-step`/`--pitch-step 1..9` and `--effect`
(normal, calm, flat, whisper, monotone, robot, excited, wide); `--engine python` is an approximate
offline preview of phones.

### `design` - a new Microsoft voice from a base voice

```
voiceforge design [BASE] -o NEW.vce [--preset P] [--design FILE.json] [parameters...]
                  [--project DIR] [--save-design F.json] [--report F.json] [--dry-run] [--preview [TEXT]]
```
The new voice is a clone with a fresh GUID (and fresh variant GUIDs), so it never collides with the
installed stock voices. `BASE` defaults to the preset's base voice. `-o` may also be a `*.vfvoice`
project folder. Parameters (all optional; they override the preset or design file):

| Option | Field | Range | Effect |
|---|---|---|---|
| `--pitch X` | `pitch_scale` | 0.25-4 (best 0.5-2.5) | base pitch factor; stored periods are rescaled automatically beyond about a third of an octave |
| `--base-pitch HZ` | `base_pitch_hz` | 30-1000 Hz | absolute base pitch (before `--pitch`) |
| `--period-scale X` | `period_scale` | 0.25-4 | force the stored-period rescale |
| `--speed X` | `speed_scale` | 0.33-3 | duration factor (2 = half as fast); clamped at the engine's stretch limits |
| `--duration-class C=X` | `duration_scale_by_class` | 0.25-4 | per class: vowel, consonant, stop, fricative, affricate, nasal, liquid, glide, or a phone such as `S` (repeatable) |
| `--formant-shift X` | `formant_shift` | 0.6-1.6 (best 0.8-1.3) | vocal-tract scale; >1 smaller/younger |
| `--formant-warp HZ:HZ,...` | `formant_warp` | inside 0-11025 Hz, increasing | piecewise-linear frequency map, e.g. `500:800,1500:1300` |
| `--formant-method M` | `formant_method` | `envelope` / `lsf` | envelope refit (default) or the exact LSF warp (small shifts only) |
| `--bandwidth X` | `bandwidth_scale` | 0.25-4 | <1 sharper formants, >1 softer |
| `--tilt DB` | `tilt_db_per_oct` | -12-12 dB/oct | brighter (>0) or darker voiced excitation |
| `--eq HZ:DB,...` | `excitation_eq` | -40-30 dB | excitation EQ points |
| `--breathiness A` | `breathiness` | 0-1 | breath noise in voiced sounds (moderate; for a full whisper use a whisper variant) |
| `--roughness A` | `roughness` | 0-1 | shimmer / creak |
| `--loudness DB` | `loudness_db` | -30-20 dB | level |
| `--name/--gender/--age/--speaker/--style` | identity | | as shown by SAPI 4 programs (age = TTSAGE: 6 child, 14 adolescent, 30 adult, 70 elderly) |
| `--variant "NAME=EFFECT,..."` | `variants` | | add an effect variant (repeatable); `{name}` = the new voice name |
| `--drop-variants` | `keep_variants=false` | | do not keep the base voice's variants |
| `--no-level-compensation` | `level_compensation=false` | | do not keep frame levels under formant/EQ edits |
| `--seed N` | `seed` | 0 or more | random seed of breathiness/roughness (designs are deterministic) |

Pitch and formant edits take 1-25 s (formant and breath edits refit every frame). The report
(`--report`) lists what each step did: clamped durations, compensation gains, the refit distance and
the pitch/rate written to the `.cfg` header. A `--design` file is a JSON object of the field names
above (as written by `--save-design`), or the output of `presets NAME --json`, which also brings the
preset's base voice (used when you give no `BASE`), its name and its mode. `--dry-run` validates and
shows the design without building. `--preview [TEXT]` writes `<output>_preview.wav`.

### `presets` - the design presets

```
voiceforge presets [NAME] [--json]
```
Lists the presets with their base voice, the mode that gives the intended sound (the voice itself, or
one of the variants the preset adds) and a description; with `NAME` the full parameter set. Effects
such as robot or telephone exist only on variant modes, so select that variant in MS Agent (its GUID
is shown by `variants list`).

### `replace-unit` - put your own recording into a voice

```
voiceforge replace-unit VOICE UNIT RECORDING.wav -o OUT.vce [--name NAME] [--keep-senone]
```
`UNIT` is a unit number or label (`IY1[3]`); `voiceforge units text VOICE "a sentence"` shows which
units a sentence uses. The recording (any rate, mono or stereo) is resampled to 22050 Hz, analysed into
pitch periods and encoded into the voice's own codebooks by analysis-by-synthesis; the unit's duration
and energy statistics are updated unless `--keep-senone`. Stock voices get a fresh GUID and the name
"<Name> Custom". The resynthesis SNR is printed. A silent recording (RMS below -60 dBFS: a muted or
unplugged microphone) is refused, here, in `adapt` and in Studio.

### `adapt` - make a voice sound like you

```
voiceforge adapt BASE --recordings DIR -o OUT.vce [--strength S] [--replace-units] [--name N] [--report F.json]
```
`DIR` holds WAV files, each with a `.txt` transcript of the same name (`hello.wav` + `hello.txt`).
Three to six sentences of a few seconds each are enough. VoiceForge renders the base voice saying each
transcript with the original engine (required), aligns it to your recording, and estimates pitch,
vocal-tract scale, tilt, tempo, level and per-phone-class spectral shifts; `--strength` (default 1)
scales how far the voice moves. `--replace-units` also re-encodes the units you spoke from your audio
(slower: minutes). Pick a base voice of your own gender. The report shows before/after measurements
per recording.

### `validate` - check against the engine's rules

```
voiceforge validate FILE [--errors-only] [--json]
```
Accepts a `.vce`, project folder, stock name, L&H voice or DLL, or a design `.json`. Errors are things
the engine would reject or crash on (unit and senone counts, trees without leaves, LSFs out of range,
duplicate GUIDs, non-ANSI names, ...); warnings are suspicious but loadable. Exit code 1 when there are
errors.

### `variants` - effect modes of a Microsoft voice

```
voiceforge variants list VOICE [--json]
voiceforge variants add VOICE --name NAME [--effect E ...] [--chr-tag TAG] [--hidden]
                        [--pitch-scale X | --base-pitch HZ] [--speed-wpm N] [--embedded] [--voice-name N] [-o OUT.vce]
voiceforge variants remove VOICE NUMBER|NAME|GUID [-o OUT.vce]
voiceforge variants effects [--json]
```
Effects: `whisper`, `monotone`, `robot`, `robot2`, `comb`, `hall`, `room`, `stadium`, `space`,
`telephone`, `radio`, `megaphone`, `tinny`, `muffled`, `pipe`, plus `reverb:1..7`,
`bandpass:LO:HI[:TAPS]`, `lowpass:HZ`, `highpass:HZ`, `resonator:HZ:BW` and `gain:DB` (make-up gain;
filters are not level-normalised). Several effects combine into one engine-valid record (FIRs by
convolution, IIRs by multiplication; at most one reverb). `--chr-tag Radio` makes `\Chr="Radio"\` in
the text switch to the variant's effects; `--hidden` gives it no mode of its own (reachable only through
the tag, like stock "Sam Whisper"). A new variant without its own pitch/rate gets the voice's values
explicitly when the `.cfg` header disagrees (stock Sam). Editing a voice that still has a stock GUID
works on a clone with fresh GUIDs. With a project folder as `VOICE` and no `-o`, the project is
updated in place; otherwise `-o` is required and is checked before anything is done.

`--speed-wpm` is a reference speed, not a tempo control: a variant always speaks at the voice's own
tempo. The engine scales durations by reference speed / requested speed, so the value only changes how
absolute speed requests (`\Spd=N\` in the text, an MS Agent character's speed) sound, and a higher
value makes them slower. For a faster or slower voice use `design --speed` (or the Studio Designer's
Duration slider). `--embedded` stores the variant inside the `.vce`; the engine reads such variants
only in FMT_V2 voices (Mary, Mike and voices designed from them), so it is refused for Sam and voices
designed from Sam (FMT_V1). `snippet` and `speak --variant` refuse an embedded variant of an FMT_V1
voice for the same reason.

### `units` - browse acoustic units

```
voiceforge units list VOICE [--phone P] [--limit N] [--offset N] [--json]
voiceforge units search VOICE QUERY          # AA1, AA (= AA0 + AA1), IY1[3], S*, #1234
voiceforge units info VOICE UNIT [--json]    # frames, stored F0, duration/energy statistics (+ per-frame track)
voiceforge units export VOICE UNIT [-o OUT.wav] [--engine-defaults] [--variant V] [--track F.json]
voiceforge units text VOICE "TEXT" [--engine auto|python] [--json]
```
A unit label is the phone plus its 1-based leaf number (`AA1[3]`), or `PHONE@altN` for units only the
AltUnits table reaches. `export` renders the unit at its stored prosody (or, with `--engine-defaults`,
at the senone's mean duration and the voice's base pitch). `text` lists the segments (phone, unit,
duration) a sentence uses: exact engine segments when the engine is available, else the offline front
end.

### `install` / `uninstall` - make a voice available to MS Agent

```
voiceforge install VOICE.vce|PROJECT [--cfg F | --no-cfg] [--target-dir D] [--replace] [-o SCRIPT.ps1]
                   [--uninstall-script U.ps1] [--apply] [--json]
voiceforge uninstall NAME|GUID|FILE [--target-dir D] [-o SCRIPT.ps1] [--apply]
voiceforge snippet VOICE|GUID [--variant NAME] [--language vbscript|jscript]
```
`install` checks the voice (fresh unique GUIDs, ANSI paths, stock files never overwritten, PREFERRED
changes, variants that would not appear), prints the plan and the modes SAPI 4 will list, and writes
an administrator PowerShell script plus its uninstall script. It installs nothing unless you run that
script (or pass `--apply` from an elevated prompt). `snippet` prints MS Agent code that selects the
voice with `Character.TTSModeID`. See [INSTALLING_VOICES.md](INSTALLING_VOICES.md).

### `lh` - L&H TTS3000 voice fonts

```
voiceforge lh list [--json]
voiceforge lh info VOICE [--json]
voiceforge lh decompile VOICE -o DIR [--wavs [first:N|all]] [--no-npz]
voiceforge lh design VOICE -o OUT.dll [--formant X] [--formant-method auto|lsf|spectral]
                     [--pitch-semitones S] [--pitch-table X] [--speaker N] [--speaker-rate R] [--speaker-pitch P]
                     [--vq FIELD=X ...] [--breathiness A] [--gain DB] [--volume-table X]
                     [--design F.json] [--save-design F.json] [--preview [PHONES]]
voiceforge lh build VOICE EXPORT_DIR -o OUT.dll
voiceforge lh speak|preview VOICE [TEXT] [--phones] [-o OUT.wav] [--speaker N] [--rate-step N]
                     [--pitch-step N] [--effect E] [--engine auto|python]
voiceforge lh install OUT.dll [--voice eng/male] [-o SCRIPT.ps1] [--apply]
voiceforge lh restore eng/male [-o SCRIPT.ps1] [--apply]
```
`design` edits a copy and writes a new DLL (never over the original): `--formant` re-quantises every
frame (about 5 s), `--pitch-semitones` shifts every speaker preset, `--speaker N` with
`--speaker-rate` (-8..3, lower is slower) / `--speaker-pitch` (48 = one octave) edits one preset, and
`--vq` edits the glottal source floats of that preset (English voices only: `tilt`, `p4_scale`,
`shimmer`, `oq_jitter`, `oq_long_period`, `oq_short_period`, `return_decay`). `--preview` renders the
same phones with the patched and the original DLL. `build` applies an edited `lh decompile` folder (the
JSON tables and any changed frames in the NPZ). `install` writes a script that backs up the installed
voice DLL once and replaces it; `restore` puts the original back. The design JSON keys are
`formant_shift`, `formant_method`, `pitch_semitones`, `pitch_table`, `breathiness`, `gain_db`,
`volume_table`, `speakers` (`[{"index": 1, "rate": -1, "pitch": -40}]`) and `voice_quality`
(`[{"index": 1, "tilt": 0.9}]`).

### `character` - L&H character voices (TTS3000 and TruVoice)

```
voiceforge character voices [--engine tts3000|truvoice]
voiceforge character presets [--engine E] [--voice V] [--lang LANG]
voiceforge character params VOICE [--engine E]
voiceforge character new NAME -o FILE.vfchar [--engine E] [--voice V] [--preset P] [--pitch ST] [--speed X]
                     [--formant X] [--breathiness X] [--effect NAME] [--set KEY=VALUE ...] [--text T]
voiceforge character edit FILE.vfchar [--name N] [--voice V] [--pitch ST] ... [--set KEY=VALUE] [--unset KEY]
voiceforge character show FILE.vfchar
voiceforge character preview FILE.vfchar [TEXT] [-o OUT.wav] [--play]
voiceforge character build FILE.vfchar [-o DIR]
voiceforge character install BUILD_DIR [-o SCRIPT.ps1] [--apply]
voiceforge character agent FILE.vfchar [--build-dir DIR] [--language vbscript|jscript]
voiceforge character list [FOLDER ...]
```

The streamlined workflow for MS Agent character voices on the two L&H engines; the desktop program's
**Character Voices** page (section 3.2) does the same with sliders. A character (`.vfchar`, JSON) names
an engine and a base voice and holds pitch (semitones), speed (factor), formant shift (head size),
breathiness, an optional effect and engine-specific values (`--set KEY=VALUE`; `character params VOICE`
lists the keys, ranges and help texts).

* **TTS3000** (`--voice eng/male`, `ged/female`, ...; 9 languages): previews run the pack's own runtime
  through `tools\lhtext`, bit-identical to the installed engine, with no installation. A character that
  only moves pitch and speed onto the engine's steps is *settings-only* (the stock voice with MS Agent
  Pitch / Speed values, nothing to install). Anything else is built into a patched copy of the voice DLL
  that **replaces** the stock voice of that language and gender when installed (backup kept).
  TTS3000 effects are not reachable through SAPI / MS Agent, so `--effect` is refused.
* **TruVoice** (`--voice "Adult Male #1"` .. `"Adult Female #2"`): every voice is a set of formant-synthesis
  numbers, patched in a copy of `tv_enua.dll`. Effects: `whisper`, `robot`, `hoarse`, `monotone`,
  `telephone`. By default (`--set install_as=new-engine`) the copy gets its own engine identity, derived
  from the character name, and installs **next to** the stock voices as "<name> (VoiceForge)";
  `install_as=replace` overwrites the installed engine instead (backup kept).

`build` writes the DLL (when needed), `preview.wav`, `<name>.vfchar`, `agent.json` and `build.json`.
`install` writes an administrator PowerShell script (TruVoice new-engine scripts also create the
engine's registry entries, so that route cannot use `--apply`). `agent` prints the TTSModeID, the .acs
Pitch / Speed, the `\Pit=..\ \Spd=..\` tag prefix and a VBScript or JScript example.

### Effects, singing, the speech editor, the Wave Synth, MS Agent and dictionaries

These commands came with the effects and performance tools and the Wave Synth. Each has `--help`
with examples; the documents named here explain them in depth.

| Command | What it does | Details |
|---|---|---|
| `fx` (`list`, `presets`, `apply`, `say`) | effects for any voice: list them, apply a chain or a preset to a WAV, or speak with the original engine and apply effects (word events steer them) | [EFFECTS.md](EFFECTS.md) |
| `fantasiax` (`modes`, `preview`, `say`, `add-wavesynth`, `starter`, `install-script`, `snippet`) | Fantasia X, the live-effects engine for MS Agent: list and preview modes (nothing installed), add a Wave Synth voice, write the starter set, write the elevated install scripts (never runs them), MS Agent code | [FANTASIA_X.md](FANTASIA_X.md) |
| `sing` | make a voice sing a library tune, note notation or a MIDI file, with your lyrics | [SINGING.md](SINGING.md) |
| `wavesynth` (`presets`, `settings`, `speak`, `save`, `line`) | the Wave Synth, VoiceForge's own voice engine of waveforms and noises: list the presets and settings, speak a text to WAV and LWV, save a voice file | [WAVESYNTH.md](WAVESYNTH.md) |
| `timeline` (`make`, `transfer`, `edit`, `render`, `words`) | the speech editor: a line word by word, "say it like I said it" from a recording, render to WAV or LWV | [PERFORMANCE.md](PERFORMANCE.md) |
| `morph A B --t T -o OUT.vce` | blend two Microsoft voices that share their unit tree (Mary, Mike and voices made from them) | [PERFORMANCE.md](PERFORMANCE.md) |
| `agent` (`chars`, `info`, `speak`, `lwv-info`, `make-lwv`) | MS Agent: list the characters, make one say a line or play an LWV, read and make lip-sync files | [the manual's MS Agent testing page](manual/21-ms-agent-testing.md), [formats/lwv.md](formats/lwv.md) |
| `lexicon` (`where`, `list`, `add`, `lookup`, `test`, `install-script`, ...) | the original engines' pronunciation dictionaries: see and change the words, test them, and write the script that puts them where MS Agent reads them | [the manual's dictionary page](manual/19-dictionary.md), [formats/lexicons.md](formats/lexicons.md) |
| `adapt-script` | choose the sentences to record for `adapt` | [the manual's adapting page](manual/06-adapting.md) |
| `limits [ENGINE]` | the recommended, normal and extreme range of every parameter, and the values known to crash an engine | [the manual's extreme mode page](manual/20-extreme-mode.md) |

### `engines`, `gui` and `studio`

`voiceforge engines` prints the pack location, work folder, helper tools and which speaking paths
are available. `voiceforge studio [--port N] [--host 127.0.0.1] [--no-browser] [--work-dir DIR]`
starts VoiceForge Studio (section 4); Ctrl+C stops it. `voiceforge gui [VOICE ...] [--page NAME]
[--manual TOPIC] [--theme auto|light|dark] [--work-dir DIR]` opens the desktop program (section 3), which
`VoiceForge.exe` also starts; `--manual` opens its manual at a topic (`singing`, `fl-studio-singer`...).

## 3. The desktop program

`VoiceForge.exe` in the `VoiceForge` folder opens the desktop program (a native window; it finds Python
3.9+ with numpy by itself: `VOICEFORGE_PYTHON`, `VoiceForge.ini` next to the exe, the `py` launcher, the
registry, `PATH`). The exe must stay next to the `voiceforge` folder. Without the exe:
`py -m voiceforge gui`, or `pythonw -m voiceforge` with no arguments.

Every control has a tooltip (hover about half a second) that says what it does, its range and a typical
value. The **?** button at the top right of each page, or F1, opens the page's chapter of the **Manual**
page; the manual has a table of contents, a search box and links that open the program's pages. Long
jobs run in the background with progress and Cancel in the status bar (Esc cancels too). Ctrl+1 ..
Ctrl+0 switch pages; Ctrl+O / Ctrl+S open and save (a character on the Character Voices page); the
button at the bottom left switches light and dark. The window fits the screen's work area and text size
(minimum 1000 x 620 at 100 %); a page that needs more room gets scroll bars instead of squeezed
controls. Started from VoiceForge.exe, "Pin to taskbar" on the window pins VoiceForge.exe.

### 3.1 Pages

| Page | What you do there |
|---|---|
| **Home** | Quick links, which engines this computer has (hover for why one is missing), recent voices and characters. |
| **Library** | Every voice: open, listen, duplicate, close; stock, project, L&H TTS3000, TruVoice and installed SAPI 4 voices. L&H and TruVoice voices open in Character Voices. |
| **Designer** | A new Microsoft voice from a base voice, a preset and a slider for every design parameter, with an A/B preview; keep it or save it as `.vce`. |
| **Units** | Search, see (waveform, spectrogram, LSF tracks), hear and replace the recorded units of a voice, from a file or the microphone. |
| **Adapt** | Record or load a few sentences with transcripts and move a stock voice towards your own. |
| **Morph** | Blend Mary and Mike, or voices made from them, into a new voice anywhere in between ([manual](manual/18-morph.md)). |
| **Variants & Effects** | The effect modes of a voice (whisper, hall, telephone, robot ...). |
| **Identity** | Name, gender, age, speaker, style, base pitch and speed, mode GUID. |
| **Build & Install** | Validate, save, export, write the administrator install script, TTSModeID and example scripts. |
| **Character Voices** | L&H TTS3000 and TruVoice character voices (3.2). |
| **Wave Synth** | VoiceForge's own voice engine of waveforms and noises: 16 presets and a toolbox (vibrato, LFOs, filter, echo ...); WAV, LWV, Speak in MS Agent and Live in MS Agent ([manual](manual/22-wave-synth.md)). |
| **Effects & Fantasia X** | 23 effects and 21 presets on any voice, with a preview; Fantasia X voices that MS Agent characters speak with live ([manual](manual/15-effects-and-fantasia-x.md)). |
| **Sing** | A library tune, typed notes or a MIDI file, with your lyrics; WAV, LWV and Sing in MS Agent ([manual](manual/16-singing.md)). |
| **FL Studio singer** | VoiceForge Singer, the FL Studio plugin: whether it is built and installed, the install and uninstall scripts (you run them as administrator), and a library tune sung the way the plugin sings it ([manual](manual/23-fl-studio-singer.md)). |
| **Speech editor** | A line directed word by word: timing, pitch curve, pauses, emphasis, "Say it like I said it"; WAV, LWV, tagged text and Speak in MS Agent ([manual](manual/17-speech-editor.md)). |
| **Dictionary** | The engines' pronunciation dictionaries: see, add and test words ([manual](manual/19-dictionary.md)). |
| **Manual** | The manual: how to do each task, with search. |

Settings (theme, window size, recent files, the preview sentence) are kept in
`%LOCALAPPDATA%\VoiceForge\gui_settings.json`. Edits stay in memory until you save; the window title
starts with `*` while anything is unsaved, and closing asks first.

### 3.2 Character Voices

One page for the whole L&H workflow, numbered in the order you use it:

1. **Engine**: L&H TTS3000 or L&H TruVoice. Each line shows a tick and *ready* with the route the previews
   take, or a cross and the reason (for example TruVoice not installed). Without the engine you can still
   design and save characters.
2. **Voice**, **Name**, **Note**: the base voice, the character's name (for TruVoice it also fixes the
   TTSModeID) and a description.
3. **Presets** and sliders: eight ready-made characters per engine (TTS3000: per language), then the
   *Basics* (pitch, speed, head size, breathiness, TruVoice effect) and folding groups with the engine's
   own values, generated from the backend's parameter list with ranges, units and help texts. Changed
   values are drawn in the accent colour and counted per group. For TruVoice the engine values follow the
   basics until you change one (an override; ↺ removes it). A red line lists problems (for example the
   TruVoice crash limit of consonant-noise brightness with large F3/F4); the summary below says what Build
   will produce and what installing changes.
4. **Preview**: the line to speak (saved with the character); Preview renders B (the character) and,
   with A/B, A (the base voice) through the original engine, with spectrograms, players and Save as WAV.
5. **Build & install**: the build folder, Build (with progress), the build report; *Write install
   script...* (builds first when the settings changed), *Copy run command* and *Install now (admin)*,
   which works only in an elevated VoiceForge, shows the plan and asks (never for TruVoice new-engine
   characters, whose script also writes registry entries).
6. **Use in MS Agent**: TTSModeID, voice (mode) name, .acs Pitch / Speed, tag prefix and a VBScript or
   JScript example, each with a copy button.

**New**, **Open...**, **Save**, **Save as...** and **Reset sliders** sit under the sliders; saved
characters also appear on Home. The manual chapters *Character voices with TTS3000*, *Character voices
with TruVoice* and *Using a character voice in MS Agent* explain every control.

## 4. VoiceForge Studio

Studio is a single-page app served by Python's standard library on `127.0.0.1` (a free port unless
`--port`). It needs no internet connection and no browser extensions; it follows the system's light or
dark setting (the half-circle button cycles auto / light / dark). Every API call carries a token that
is new for each run, so other web pages cannot drive it. Long jobs (designing, rendering, adapting,
building DLLs) run in the background; their progress shows in the panel and in the task tray at the
bottom right. Errors appear inline where you started the action.

The **Current voice** selector at the top chooses the session voice the Units, Adapt, Variants,
Identity and Build panels work on. Session voices live in memory until you close Studio: save them
(Build & install) or download them.

| Panel | What you do there |
|---|---|
| **Library** | Open Sam, Mary or Mike, a `.vce` or project folder by path, or upload a `.vce` (+ `.cfg`). Listen with any voice (quick text box with the engine choice), clone, close. List the SAPI 4 voices installed on the computer. Jump to the L&H voices. |
| **Designer** | Pick a base voice and optionally a preset, then adjust sliders for every design parameter (pitch, duration, vocal tract, bandwidth, brightness, breathiness, roughness, loudness; per-class durations, base pitch, stored periods, formant method, formant warp and EQ under *Advanced*; effect variants as `NAME = effect, effect` lines). Sliders show their unit, turn amber outside the recommended range and reset individually. *Design & preview* builds the voice and plays it next to the base voice (A/B players plus an A/B switch that jumps between them at the same position). Designs download and load as JSON. |
| **Units** | Search units by phone label or number, or list the units a sentence uses. A unit shows its waveform with frame boundaries, a spectrogram, the 20 LSF tracks with the stored F0, the duration/energy statistics and a player. Replace it from a microphone recording (recorded in the browser and converted to WAV there) or an uploaded file, then compare before/after. |
| **Adapt** | Four starter prompts (edit or add more); record or upload each, set the strength, optionally replace the spoken units, and run. The result is a new session voice with a before/after table (your F0, the base voice's, the adapted voice's, cepstral distances) and A/B players against your recordings. Needs the original engine. |
| **Variants & effects** | The current voice's variants with mode GUID or tag, effects and pitch / reference speed; listen to any of them; remove; add a new one from effect chips, a reverb preset, parametric effects, a `\Chr` tag, hidden flag, pitch factor and reference speed (see `variants` above: it is not a tempo control). Shows the pitch and speed the variants inherit. |
| **Identity** | Name, gender, age, speaker, style, base pitch and reference speed (also written to the `.cfg` header the variants inherit from), the mode GUID with copy button, and *new GUID*. The reference speed alone does not change the tempo; tick *also change the tempo to match* to scale every phone duration as well. Every value is checked before it is saved (name and speaker in the ANSI code page, at most 261 characters); a refused edit leaves the voice unchanged. Editing a voice with a stock GUID first turns it into a copy with fresh GUIDs. |
| **Build & install** | Validate (errors and warnings), download `.vce`, `.cfg`, both as zip, or the project folder as zip; save a project folder to disk (Studio asks before it overwrites a folder that holds another voice; with an empty folder field, the work folder gets a free name); create the install and uninstall scripts (download, plus the path to run), the `Character.TTSModeID` GUID of the voice and its variants, and VBScript / JScript snippets with copy buttons. |
| **L&H voices** | Open a language and gender; edit formant shift, pitch, pitch table, breathiness, gain and volume; the nine speaker presets; the voice-quality table (English); preview phones with the original DLL, text through the L&H SAPI 4 engine, or phones with the approximate offline synthesiser, always A (original) / B (edited); build the patched DLL (download) and create its install script. |

Recording needs microphone permission in the browser; browsers allow it on `127.0.0.1`. If recording
is unavailable, upload a WAV (or any format the browser can decode; it is converted to WAV).

## 5. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `stock voice 'sam' is not available` | the pack is not where VoiceForge looks: set `VOICEFORGE_PACK` (folder with `MS Voices`) or run `voiceforge unpack PACK` |
| `the engine path needs the original engine` | not on Windows, or `tools\sapi4render\sapi4render.exe` is missing (rebuild with `tools\sapi4render\build.cmd`, needs MSVC x86); use `--engine python` |
| `L&H TTS3000 via SAPI 4` fails | the L&H language runtime is not installed; render phones (`--phones`) through the harness instead |
| A designed voice is silent or garbled in MS Agent | run `voiceforge validate` on it; check that the files sit next to the registered `msttssyn.dll` and that the path is ANSI-only (see INSTALLING_VOICES.md) |
| An installed variant does not appear | its GUID clashes or the `.cfg` was not installed with the `.vce`; `voiceforge install` reports both in the plan |
| `cannot find a voice DLL path of <= 79 characters` | the L&H engine accepts voice DLL paths of at most 79 characters; a patched DLL in a deep folder is served from a copy in `%TEMP%`, so `%TEMP%` itself must be short (the default `C:\Users\<you>\AppData\Local\Temp` is fine) |
| `refusing to overwrite the source DLL` | give `lh design/build` a new output name; the originals are never modified |
| Studio says the token is wrong | the page belongs to an earlier Studio run: reload it |
| Character Voices shows *TruVoice: not available* | TruVoice is not installed (it comes with the MS Agent speech components, `tv_enua.exe`), or it is a build other than 6.0.0.10; point `VOICEFORGE_TRUVOICE` at a copy of `tv_enua.dll` |
| A character says "Spd=150" aloud | two SAPI tags were joined without a space; the TTS3000 wrapper needs `\Pit=..\ \Spd=..\` with a space |
| An installed TruVoice character is not listed | run the install script as administrator and restart the program; `character install --apply` is refused for the new-engine route on purpose |
| `VoiceForge.exe` says it must stay in the VoiceForge folder | the exe was copied elsewhere; start it from the `VoiceForge` folder (make a shortcut instead of a copy) |

## 6. Environment variables

| Variable | Purpose |
|---|---|
| `VOICEFORGE_PACK` | the pack folder (holding `MS Voices`) |
| `VOICEFORGE_EXTRACTED` | the folder of unpacked installers |
| `VOICEFORGE_WORK` | work folder for temporary renders, Studio files, install staging |
| `VOICEFORGE_SAPI4RENDER` | use another `sapi4render.exe` build |
| `VOICEFORGE_MSTTSSYN` | the `msttssyn.dll` the renderer falls back to when none is registered |
| `VOICEFORGE_INSTALL_STATE` | where install records and backups go (default `%ProgramData%\VoiceForge`) |
| `VOICEFORGE_TRUVOICE` | a `tv_enua.dll` (TruVoice 6.0.0.10) to use instead of the installed one |
| `VOICEFORGE_PYTHON` | the Python `VoiceForge.exe` starts (a `python.exe`/`pythonw.exe` or their folder) |
| `VOICEFORGE_FAST=1` | tests: skip engine-heavy tests |
