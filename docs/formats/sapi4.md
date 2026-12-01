# SAPI 4 engine bridge: `sapi4render`, the segment dump, runtime-free rendering, registration

Engines: Microsoft `msttssyn.dll` ("Microsoft Speech Build 4.0.4.2512", image base `0x63670000`,
identical in the three installers and the installed copy), L&H TruVoice (`tv_enua.dll`), L&H TTS3000
(`LHSAPI30.DLL` + per-language voice DLLs).

VoiceForge modules: `voiceforge.engines.sapi4` (tests: `tests/test_engines_sapi4.py`),
`voiceforge.install` (tests: `tests/test_install.py`), tool `tools/sapi4render/` (self-test:
`py -I tools/sapi4render/sapi4oracle.py selftest`, 34 checks).
Curated from `Decompiled/notes/sapi4-oracle.md`, `ms-dsp.md`, `ms-cart.md` and `ms-header.md`, plus
the B5 findings marked **[new]**.

Status legend: **[C]** confirmed by a live run on the real engines (and disassembly where given);
**[D]** disassembly only; **[H]** hypothesis.

---------------------------------------------------------------------------------------------------

## 1. What the bridge gives

| Capability | How | Status |
|---|---|---|
| Render any installed SAPI 4 voice (MS, TruVoice, TTS3000) to PCM | `sapi4render render --voice NAME` through the SAPI 4 enumerator, own `IAudio` sink | [C] PCM byte-identical to SAPI 4's `AudioDestFile`, deterministic |
| Render an **unregistered** `.vce` with the real engine | `--voice-file F.vce`: `LoadLibrary(msttssyn.dll)`, `DllGetClassObject`, IAT patch of `GetModuleFileNameA` so the engine scans `dirname(F)` | [C] |
| Do that **without the SAPI 4 runtime** | `--isolated` (engine `CoCreateInstance` fails, speech.dll must stay unloaded) | [C] **[new]** §3 |
| Phoneme / word / bookmark timing | `--events`: `Visual`, `WordPosition`, `BookMark` with exact PCM offsets | [C] (TruVoice: chunk-quantised) |
| The engine's exact front-end output | `--dump-segments`: every synthesis segment + front-end records | [C] **[new]** §2, bit-exact |
| Swap an L&H voice DLL without installing | `--lh-voice-dll {CLSID}=path` (read-only registry overlay). The overlay does not check the DLL: a voice font of another language "renders" but the front end drives foreign units (garbled). `sapi4.render(lh_voice_dll=...)` logs a warning when the DLL's registration block names another language or gender than the CLSID | [C] |
| Registry never written | in-process write guard on every engine DLL | [C] snapshot of 235 values identical |

Python: `voiceforge.engines.sapi4.render(text, voice=..., voice_file=..., dump_segments=True,
events=True)` returns `RenderResult(pcm, rate, events, segments)`; `render_voice_file(MSVoice, text)`
saves an in-memory voice to a private temporary folder and renders it; `phone_timings(result)` joins
segments (PhoneFile phone names, units) with the `Visual` events (engine phoneme character, IPA,
mouth shape); `list_modes()`, `attributes()`, `word_timings()`, `bookmarks()`.

---------------------------------------------------------------------------------------------------

## 2. The segment dump (`--dump-segments`) [C] **[new]**

### 2.1 Where the data is taken

Inline detours (5- or 6-byte prologue jumps to a trampoline that runs the saved bytes; each prologue
is byte-checked first, so another DLL build is refused with an error instead of being patched):

| VA | Convention | Routine | Captured |
|---|---|---|---|
| `0x63687974` | thiscall, 2 args, `ret 8` | per-utterance driver `(REC *recs, int n)`: name rewrites `0x636876b2`, segmenting + CART `0x63687751`, AltUnits `0x63686614`, then one `0x636871a4` call per word and `0x6368571f` to post the segments | all front-end records of the utterance, at entry |
| `0x636871a4` | thiscall, 5 args, `ret 0x14` | `(REC *recs, int n, int *prev, int next, {S *p; DWORD bytes} *out)`: one word's phones to 0x50-byte segments `S` (unit numbering, duration, amplitude, then F0/duration post-passes `0x63686c7d`, `0x63686905`) | its input records and output segments |
| `0x63681cb2` | thiscall, 3 args, `ret 0xc` | synthesis-thread segment driver `(S *s, {float *p; DWORD bytes} *buf, int *nout)`; called from the thread proc `0x63681ede` for message 4 (segment) and message 0x14 (`\Pau=` silence, built as `SIL`, unit 0, n 0, `dur = ms·0.001f`) | every rendered segment, `*nout` after the call |
| `0x636819e6` | thiscall, 1 arg, `ret 4`; prologue `mov eax, 0x6369deba` (relocated imm32) | CFG selection `(int n)`, 0 = Normal: from voice open `0x636818bc`, `\Chr=` (message 0x0c), `\Rst\`/Normal (message 0x19) | the index and the segment count at that moment |

Segments reach the synthesis thread as verbatim 0x50-byte copies (`0x63685814`: `malloc(0x50)` +
`memcpy`, message type 4) in builder order, so the dump pairs builder output with rendered segments
by content (first match among the next 64 pending; `resync_dropped` counts skipped ones, 0 in all
tests). `\Pau=` silences do not come from the builder (`utt = word = pos = -1`).

After the driver returns, `0x63681b7e` converts the clipped float buffer to int16 and queues it (a
bookmark message 0x1d before the PCM message 6), unless the engine is aborting. So the PCM is the
concatenation of the segments' outputs: `offset[k+1] = offset[k] + out_samples[k]`, and
`segment_samples == pcm_samples` is checked into `consistent`.

### 2.2 Records

`S` (0x50 bytes, ms-dsp.md §2.3): `char name[16]` @0, `short unit` @0x10 (0 = silence),
`float dur` @0x14 (s), `int n` @0x18 (0..5), `float t[5]` @0x1c (fraction of `dur`),
`short f0[5]` @0x30 (Hz), `float amp[5]` @0x3c (linear).

Front-end record `REC` (100 bytes) as read by `0x636871a4` [C for the fields below, D for the
offsets of the post-passes]: `char name[16]` @0 (PhoneFile phone, `#` word boundary, or a `\...\`
tag such as `\Wrd=12\`, the word's character offset); `float d` @0x10 (duration factor, ms-dsp.md
§3.2: 0 → 1, < 0 → absolute ms, > 5 → `(d−5)·dur_mean`); `int n` @0x14; `float t[5]` @0x18;
`float f0[5]` @0x2c (Hz targets, truncated to short in `S`); `float amp[5]` @0x40 (relative, 0 =
default); 16 more bytes (zero in all observed records). Phone records arrive with `n = 1, t = [1]`;
the builder and its post-passes produce the 2-point (`t = [0, 1]`) contours of `S`, e.g. Sam
"Hello world.":

```
SIL   0    dur 0.015 f0 110,110  amp 110,110 (silence: values unused)
HH    263  0.0845    92,92       1.0294,1.0294      rec f0 92.92  d 1.0
EH0   2927 0.0574    92,99       1.0294,1.2638      rec f0 99.01
L     521  0.1024    99,107      1.2638,0.8700
OW1   2432 0.1367    107,114     0.8700,1.0201
W     1425 0.1191    114,100 ... ER1 2068, L 567, D 106 (d = 1.3 on every phone of the last word) ... SIL 0.015, SIL 0.36
```

The amplitude contour runs from the previous unit's default `exp((e1−e2)/2)` to the segment's own
one, F0 from the previous record's target to this record's target (ms-dsp.md §12.1).

### 2.3 Re-rendering [C]

Start from a fresh back-end state (noise position 0, filter memory 0: each sapi4render render is a
new process), apply `cfg_events` (CFG records of that index of the voice's `.cfg`, or Normal) before
segment `before_segment`, render every segment with the bit-exact back end (`voiceforge.ms.synth`,
port of `research/ms_dsp/synth.py`), clip and round. Results:

* Sam, Mary, Mike × 5 sentences (plain, numbers/punctuation, `\Pit=150\ \Spd=220\ \Pau=300\ \Rst\`,
  `\Vol=20000\ \Mrk=3\`, API pitch ×1.3 + speed 200): **15/15 bit-identical** (`research/build_scripts/sapi4render_checks/verify_dump.py`;
  `tests/test_engines_sapi4.py::test_dump_rerenders_bit_exact` keeps 3 of them).
* Variants: Female Whisper, Male Whisper (whisper + FIR), Mary in Hall (reverb 3), Mary in Stadium
  (5), Mike in Space (6), RoboSoft Two/Three/Five (presets 1, 2 + monotone): bit-identical.
* RoboSoft One/Six (reverb **preset 7**): bit-identical only with the reverb jitter of §2.4.

### 2.4 Reverb preset 7 delay jitter **[new, C]** (correction to ms-dsp.md §8.3)

ms-dsp.md says nothing writes the reverb object's `+0x2c` except the constructor, so `damp` would be
dead. It is live: the end of `process(buf, n)` (`0x636801ff..0x63680214`) does

```
obj[0x2c] = f32(rand() * 0.000244140625)          # MSVCRT rand(), 2^-12, runs on every call (also n = 0)
```

and the start of the next call (`0x63680195..0x636801a8`) computes
`obj[0x30] = f32(1.0 − f32(preset.damp) · obj[0x2c])`, the factor on each line's delay length
(`ftol(D · obj[0x30])`, `0x63680047`). `rand` is the synthesis thread's MSVCRT generator, seed 1
(the thread is new; msttssyn never calls `srand`; the noise table is built on the thread that opens
the voice). One `rand()` per `process` call = per rendered segment, silences included. Only preset 7
has `damp ≠ 0` (0.05), so only RoboSoft One and Six change: their comb delay jumps randomly between
`D` and about `0.6·D` from segment to segment. With this rule both render bit-identically
(`research/build_scripts/sapi4render_checks/dbg_robo2.py`: 8/8 renders). The research back end keeps `scale = 1` and is therefore
not exact for those two variants.

---------------------------------------------------------------------------------------------------

## 3. Rendering without the SAPI 4 runtime [C] **[new]**

* msttssyn.dll's imports: KERNEL32, USER32, ADVAPI32 (only `GetUserNameA`), ole32, MSVCRT, all part
  of every Windows. Nothing from speech.dll.
* The only COM objects it creates are speech.dll's "Phoneme Converter"
  `{B9F11A96-90E3-11D0-8D77-00A0C9034A7E}` (`0x63683b3c`, inside a `BP=`/`EP=` markup parser
  `0x636837a4` reached from `0x63684233`) and "Lexicon Dialog" `{92655FB1-ADF9-11D1-BEB9-006008317CE8}`
  (`0x6367cb68`, `ITTSDialogs`). Text input with every tag, and IPA input
  (`CHARSET_IPAPHONETIC`), never reach either.
* sapi4render's own `custom` sink needs nothing from speech.dll; `--engine-dll` / `--voice-file`
  bypass the SAPI 4 enumerator.
* `--isolated` patches the engine's import of `CoCreateInstance` to return `REGDB_E_CLASSNOTREG` and
  fails (exit 5) if speech.dll is loaded at the end. Isolated renders of text and IPA input with all
  tags are byte-identical to normal renders, and the module list (`process.modules` in the events
  sidecar) holds only the exe, msttssyn.dll and system DLLs. `CHARSET_ENGINEPHONETIC` is rejected
  by the engine in both modes (0x80040208).
* Even ordinary `--voice-file` renders on this machine leave speech.dll unloaded
  (`speech_dll_loaded: false` in the summary).

So the msttssyn.dll inside the pack (`Decompiled/extracted/v*VoiceInstaller/`) works on any Windows
machine. sapi4render uses it automatically when no engine is registered, and
`voiceforge.engines.sapi4` maps the stock mode names ('Sam', 'Mary in Hall', ...) to the extracted
installer folders when the SAPI 4 runtime is missing. Only clients that enumerate through SAPI 4
(MS Agent, the `--voice NAME` path) need the runtime and an installed voice (§5).

---------------------------------------------------------------------------------------------------

## 4. Robustness fixes in sapi4render 1.1 **[new]**

* **Registry guard on re-used addresses.** `hooks.h` remembered patched modules by base address
  and never forgot unloaded ones. When a DLL was loaded where an unloaded one had been (ASLR),
  it was not patched. That is how the AT&T Natural Voices engine (not in the pack, installed on this
  machine) "appeared intermittently": in about one `list` in three its `nvdttts40.dll` landed on the
  address of a DLL that L&H TTS3000 had loaded and freed. Unpatched, its `RegOpenKeyExA(...,
  KEY_ALL_ACCESS)` failed for a normal user and it listed 0 modes (trace: `CoCreateInstance` of the
  AT&T engine returned S_OK, the DLL was in the module list, no hooked registry calls). Unload
  notifications now erase the address; 20/20 runs list all 51 modes. Any engine DLL could have been
  hit, the MS instrumentation included.
* **Teardown.** The MS engine crashes if `ITTSCentral` is released while its posted notification
  messages are queued. A fixed 100 ms pump became "pump until 100 ms without messages, max 3 s",
  the releases run under SEH (`teardown_fault` in the summary), and the WAV and the segment dump are
  written before the teardown starts. 60 stress renders (Sam, Mary via SAPI, Mike via `--voice-file`,
  TruVoice, TTS3000): all exit 0 without a fault.
* `--volume xF` scaled the whole DWORD (moving bits between the two channel words); it now scales
  each 16-bit channel level.
* `TextData` failures report `status: textdata_failed` instead of `timeout`.
* `hooks.h` excluded only an exe called exactly `sapi4render.exe`; it now excludes the running exe
  whatever its name (for development builds).

---------------------------------------------------------------------------------------------------

## 5. Registration for real SAPI 4 clients (what `voiceforge.install` does) [C]

Microsoft voices (ms-header.md §6):

1. The engine's voice folder is the folder of the registered msttssyn.dll,
   `HKCR\CLSID\{E0725551-286F-11D0-8E73-00A0C9083363}\InprocServer32` (32-bit view), normally
   `C:\Program Files (x86)\Common Files\microsoft shared\SpeechEngines\TTS`. It scans `*.vce`, then
   `*.cfg` (FindFirstFileA order: alphabetical on NTFS).
2. speech.dll serves the cached `Mode0..ModeN` from
   `HKLM\SOFTWARE\WOW6432Node\Voice\TextToSpeech\Engine\{E0725551-…}` while `Dirty = 0`. A copied
   voice stays invisible to SAPI 4 clients until `Dirty` is non-zero (or deleted). The INF writes
   REG_BINARY 01; speech.dll writes back a DWORD 0 after refreshing; VoiceForge writes DWORD 1.
3. Rules the plan checks: fresh non-null mode GUIDs, unique in the folder (duplicates are listed
   twice and `Select` takes the first); the stock files are never replaced; ANSI-representable
   paths; CFG variants only appear when their base GUID is enumerated; the PREFERRED flag goes to the
   highest `preference` per gender bucket; never leave backups with names like `x.vcebak` in the
   folder (8.3 short names would match `*.vce`), so backups go to `%ProgramData%\VoiceForge\backup`.

L&H TTS3000: the voice DLL path is `HKCR\CLSID\{voice}\MiscInfo\Name` (32-bit view), normally
`%WINDIR%\Lhsp\Voice\<LNG>v{m,f}160.dll`. The TTS manager imports the `vf*` functions **by
ordinal**, so a replacement must keep the export names and ordinals (checked). The first backup of
the original is never overwritten.

See `docs/INSTALLING_VOICES.md` for the procedure and MS Agent usage.
