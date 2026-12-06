# sapi4render — SAPI 4 TTS reference renderer ("oracle")

A small 32-bit Windows console program that drives the **original 1998/99 text-to-speech
engines** through the SAPI 4 COM interfaces and records exactly what they produce:

* lists every installed SAPI 4 TTS mode (`TTSMODEINFOW`),
* renders text (with SAPI 4 control tags, IPA input, API pitch/speed/volume) to a 16-bit PCM WAV,
* logs every notification the engine sends (phoneme/viseme `Visual`, `WordPosition`, `BookMark`,
  `AudioStart/Stop`, `TextDataStarted/Done`) **and** every call between engine and audio object,
  with exact byte positions in the PCM stream, to a JSON + TSV sidecar,
* **dumps the Microsoft engine's synthesis segments** (`--dump-segments`): every
  `{name, unit, dur, t[], f0[], amp[]}` record its front end handed to its back end, the front-end
  phone/word records, and each segment's sample offset in the PCM. Re-rendering that list with the
  bit-exact Python back end reproduces the engine's PCM sample for sample,
* can load an engine DLL directly (no SAPI enumerator, no registration) and point the Microsoft
  engine at any folder of `.vce`/`.cfg` files, or point an L&H TTS3000 voice at another voice DLL,
  so **custom voices can be tested without installing anything or touching the registry**,
* in that mode it needs **no SAPI 4 runtime at all** (`--isolated` proves it), so the
  `msttssyn.dll` shipped inside the pack works on any Windows machine.

Everything was reconstructed without the SAPI 4 SDK (see `sapi4.h`); all layouts were verified on
the live engines (see `Decompiled/notes/sapi4-oracle.md` and `VoiceForge/docs/formats/sapi4.md`).
The Python package uses it through `voiceforge.engines.sapi4`.

## Files

| File | What |
|---|---|
| `sapi4.h` | Reconstructed SAPI 4 TTS/audio interfaces, structs, GUIDs, constants. |
| `hooks.h` | IAT hooks: registry **write guard** (always on), read-only registry overlay (also for missing keys), `--apitrace`, file overlay / sandbox / tmpnam / message-box answering (1.2), module-load callback. |
| `sapi4render.cpp` | The program (including the msttssyn.dll instrumentation for `--dump-segments` / `--isolated`). |
| `build.cmd` | Builds `sapi4render.exe` with MSVC x86 (`vcvars32.bat`). |
| `sapi4oracle.py` | Python front end (numpy only): run renders, parse WAV/JSON, phoneme segmentation, reference-set builder, tag matrix, self-test. |
| `regmodes.py` | Read-only decoder of SAPI 4's registry mode cache (`ModeN` = raw `TTSMODEINFOW`). |

## Build

```
build.cmd                     (or: cmd /c build.cmd from Git Bash)
build.cmd sapi4render_dev     builds sapi4render_dev.exe instead (leaves a running sapi4render.exe alone)
```

The toolchain comes from `%VCVARS32%`, else vswhere, else the Visual Studio 18 default path.
(The "'vswhere.exe' is not recognized" line is printed by `vcvars32.bat` itself and is harmless.)

## Usage

```
sapi4render list [--json]                                    all modes via CLSID_TTSEnumerator
sapi4render render --voice Sam --text "Hello." --out x.wav --events x.json --tsv x.tsv
sapi4render render --voice "{C5C35D60-DA44-11D1-B1F1-0000F803E456}" --text-file t.txt --out x.wav
sapi4render render --voice Mary --pitch x1.3 --speed 220 --volume 0x80008000 --text "Hi" --out x.wav
sapi4render render --voice Sam --charset ipa --text "təmɑtoʊ" --out x.wav     (IPA phonetic input)
sapi4render render --voice Sam --text "\Pit=150\ \Spd=100\ Hello \Mrk=7\ there" --out x.wav
sapi4render render --voice-file my.vce --text "Hello" --out x.wav --dump-segments x_segs.json
sapi4render render --voice-file my.vce --isolated --text "Hello" --out x.wav   (no SAPI 4 runtime)
sapi4render attrs --voice Mike                               ITTSAttributes defaults + clamped ranges
sapi4render phonemes --voice "Adult Male #1 British English (L&H)" --text "Hello"   ITTSCentral::Phoneme
sapi4render vceinfo my.vce                                   mode GUID / name from VcHeader
sapi4render lex add --voice Sam --word Zorbly --pron "zˈɔɹbli" --overlay "...\TTS\Lex=D:\scratch" --sandbox
sapi4render lex script --voice Sam --script ops.tsv --text "a zorbly" --out x.wav --overlay ... --sandbox
sapi4render stat "C:\WINDOWS\lhsp\tv\english.dic"            what a UAC-virtualized 32-bit program sees
```

`--voice` takes the exact mode name, a unique case-insensitive substring, or the mode GUID.
`--pitch/--speed/--volume` take absolute engine units or `xF` (factor of the engine default; for
`--volume` the factor is applied to each 16-bit channel word).
Text is sent with `TTSDATAFLAG_TAGGED` unless `--no-tags`.

Exit codes: 0 done, 1 usage, 2 error (message on stderr), 3 render incomplete (`status` =
`timeout` or `textdata_failed`), 4 `--dump-segments` could not instrument the engine, 5
`--isolated` but speech.dll was loaded. The last stdout line is a JSON summary; since 1.1 it also
carries `speech_dll_loaded`, `teardown_fault` and (with `--dump-segments`) `segments` and
`instrumented`; since 1.2, with `--overlay`/`--sandbox`/`--msgbox`, also `blocked_file_writes`,
`messageboxes` and `file_log`. `lex` exits 0 when it ran (each operation reports its own `hr`), 3 when
its `--out` render did not complete.

Audio destinations (`--sink`):

* `custom` (default): our own in-memory `IAudio`+`IAudioDest`; plays "infinitely fast", delivers
  bookmarks in stream order from the message loop, writes the WAV itself. Renders take ~0.3–1 s.
* `file`: SAPI 4's own `CLSID_AudioDestFile` (speech.dll). Runs at about real-time speed.
* `proxy`: `AudioDestFile` wrapped in a logging proxy (shows the exact protocol speech.dll uses).

`custom` and `file` produce **byte-identical PCM** for all three engine families (self-test).

### Testing voices that are not installed

```
# MS engine from any folder (the engine scans <folder>\*.vce and *.cfg):
sapi4render list   --engine-dll "...\extracted\vSamVoiceInstaller\msttssyn.dll"
sapi4render render --voice-file D:\work\myvoice.vce --text "Hello" --out x.wav
sapi4render render --engine-dll ...\msttssyn.dll --voice-dir D:\work\voices --voice "My Voice" ...

# L&H TTS3000: make an existing voice CLSID load another voice DLL (read-only overlay)
sapi4render render --lh-voice-dll "{227A0E41-A92A-11d1-B17B-0020AFED142E}=D:\work\Engvm160.dll" ^
                   --voice "Adult Male #1 British English (L&H)" --text "Hello" --out x.wav

# L&H TruVoice: a patched copy of tv_enua.dll (voiceforge.tv); a copy with its own identity also
# needs its engine CLSID. --rebase makes Windows relocate the DLL (checks patched copies there too).
sapi4render render --engine-dll D:\work\tv_copy.dll --voice "{CA141FD0-AC7F-11D1-97A3-006008273001}" ...
sapi4render render --engine-dll D:\work\tv_gruff.dll --engine-clsid "{...FF}" --voice "{...01}" --rebase ...
```

`--rebase` (with `--engine-dll`, since 1.1 + TruVoice work) reserves the DLL's preferred image base
before `LoadLibrary`, so the loader must apply the base relocations; stderr shows
`[rebase] <dll> loaded at 0x........ (preferred 0x10000000)`. TruVoice needs no registry overlay: it
only reads optional HKCU settings and its own `InprocServer32` path (to find a user `english.dic`).
See `docs/formats/truvoice.md`.

`--voice-dir` works by patching the engine DLL's import of `GetModuleFileNameA` (in-process only),
because msttssyn derives its voice folder from its own module path. Paths must be representable in
the ANSI code page (the engine is ANSI internally).

Which msttssyn.dll `--voice-file` / `--voice-dir` use without `--engine-dll`: the registered one
(`HKCR\CLSID\{E0725551-…}\InprocServer32`), else `%VOICEFORGE_MSTTSSYN%`, else the copy inside the
unpacked pack (`%VOICEFORGE_EXTRACTED%`, `%VOICEFORGE_PACK%\Decompiled\extracted`, or
`<exe>\..\..\..\Decompiled\extracted`, sub-folder `v{Sam,Mary,Mike}VoiceInstaller`), else
`msttssyn.dll` next to the exe.

### Pronunciation lexicons (`lex`, since 1.2)

`sapi4render lex get|add|remove|query|script|render --voice V` drives `ILexPronounceW` /
`ILexPronounce2W` (declared in `sapi4.h`, vtables verified in msttssyn.dll) on the selected engine,
optionally renders `--text`/`--text-file` to `--out` on the same engine instance afterwards (with
`--dump-segments` for the MS engine), then releases everything properly, which is when the MS engine
and TruVoice save their dictionaries. Options: `--word`, `--pron`, `--charset ipa|text|engine`
(default ipa), `--pos N` (VOICEPARTOFSPEECH), `--sense N`, `--lexicon N` (ILexPronounce2 dwLex; the MS
engine has 2 = user, 8 = built-in), `--script OPS.tsv` (UTF-8 lines
`op<TAB>word<TAB>pron<TAB>pos<TAB>charset<TAB>lexicon`). Output is one JSON object (`results` with
`hr`/`hr_name`/`ok`/`pron`/`codepoints`, `render`, `file_log`, counts of blocked writes and message
boxes). Where each engine keeps the words and what was verified: `docs/formats/lexicons.md`.
`voiceforge.lexicon.bridge` is the Python wrapper.

### Engine sandbox (since 1.2; every command)

* `--overlay FROM=TO` - the engine DLLs' file calls (kernel32 CreateFile/OpenFile/_lopen/_lcreat/
  CreateDirectory/DeleteFile/MoveFile/CopyFile/GetFileAttributes/FindFirstFile and msvcrt
  fopen/_open/_mkdir/remove/rename/_access, IAT-patched like the registry guard) on a path under
  FROM use TO: writes always, reads when the TO copy exists. Points a user lexicon at a scratch copy.
  `voiceforge.engines.sapi4` adds `--overlay %WINDIR%\TEMP=<scratch>\wintemp` to every `render`,
  `attrs` and `phonemes` call (`sapi4.windows_temp_overlay()`), because L&H TTS3000 (lhsapi30.dll)
  rewrites `C:\Windows\Temp\~LHSAPI.DCT` whenever one of its voices starts; with the overlay nothing
  in the system folder changes (checked by `tests/test_engines_sapi4.py`).
* `--sandbox` - refuse every other engine file write (`[fileguard] blocked ...` on stderr, counted in
  the JSON). Tests run with it, so the real dictionaries cannot be touched even by the engine.
* `--temp-dir DIR` - msvcrt `tmpnam()` names point into DIR (L&H TTS3000's dictionary compiler
  otherwise writes `\sXXX.` files in the root of the current drive).
* `--msgbox yes|no|off` - answer engine message boxes without showing them (default `yes` for `lex`;
  TruVoice asks "Save Lexicon in: ... ?").
* `--reg-override "KEY|VALUE=DATA"` now also serves keys that do not exist (a private fake handle
  inside the process), e.g. TruVoice's `HKCU\Software\L&H\TruVoice\TextToSpeech\Dictionary` `ENGLISH`.

`sapi4render stat PATH...` reports how files look to this 32-bit program without a UAC manifest
(it runs with file virtualization like MS Agent's AgentSvr.exe): `voiceforge.lexicon` uses it to
find out whether Windows virtualizes an engine folder.

### Without the SAPI 4 runtime (`--isolated`)

msttssyn.dll imports nothing from speech.dll; with `--engine-dll`/`--voice-file`/`--voice-dir` and
the default `custom` sink nothing else needs it either. The only COM objects the engine ever asks
for are speech.dll's "Phoneme Converter" (used by a `BP=`/`EP=` markup parser at 0x636837a4) and
"Lexicon Dialog" (`ITTSDialogs`); text and IPA rendering never request them. `--isolated` makes
every `CoCreateInstance` of the engine fail with `REGDB_E_CLASSNOTREG` (as on a machine without
SAPI 4) and exits with code 5 if speech.dll is in the process at the end. The self-test checks that
an isolated render is byte-identical to the registered-engine render; the events sidecar lists all
loaded modules (`process.modules`).

### `--dump-segments FILE.json` (Microsoft engine)

Inline detours (installed when msttssyn.dll loads, after a byte check of each prologue; the original
code runs unchanged) on four routines of msttssyn.dll 4.0.4.2512:

| VA | routine | captured |
|---|---|---|
| 0x63687974 | per-utterance driver `(REC *recs, int n)` | the front-end records (100 B: phone, `#` word boundary, `\` tag) |
| 0x636871a4 | per-word segment builder | its input records and the 0x50-byte segments it builds |
| 0x63681cb2 | synthesis-thread segment driver `(S *s, buf, int *nout)` | every segment rendered (also `\Pau` silences) and its sample count |
| 0x636819e6 | CFG selection `(int n)` | variant changes (`\Rst\`, `\Chr=`, the mode's own CFG at open) |

The file (`format: voiceforge.segments/1`):

```
{ "mode": {...}, "text": "...", "sample_rate": 22050, "segment_samples": N, "pcm_samples": N,
  "consistent": true, "instrumented": true, "cfg_events": [{"before_segment": k, "index": n}],
  "utterances": [{"records": [{"name": "HH", "d": 1, "n": 1, "t": [1], "f0": [92.9], "amp": [0], "raw": "..."}, ...]}],
  "segments": [{"i", "name": "HH", "unit": 263, "dur": 0.0844981074, "n": 2, "t": [0, 1],
                "f0": [92, 92], "amp": [1.02942443, 1.02942443], "offset": 330, "out_samples": 1922,
                "utt": 0, "word": 1, "pos": 0, "raw": "<80 bytes hex>", "rec": {front-end record}}] }
```

`raw` is the exact 0x50-byte segment (`char name[16]`, `short unit` @0x10, `float dur` @0x14,
`int n` @0x18, `float t[5]` @0x1c, `short f0[5]` @0x30, `float amp[5]` @0x3c); floats are also
printed with 9 significant digits (float32 round trip). `consistent` = the segment sample counts add
up to the WAV. Re-rendering: fresh back-end state (noise position 0, filter memory 0) and the CFG
records of `cfg_events` applied before the given segment. Verified bit-exact for Sam, Mary and Mike
(15 sentences with `\Pit \Spd \Pau \Vol \Mrk \Rst` tags and API pitch/speed) and for the Whisper,
Hall, Stadium, Space and RoboSoft variants. RoboSoft One/Six (reverb preset 7) need the reverb
delay jitter described in `docs/formats/sapi4.md`.

### Registry safety

The program never writes the registry. `hooks.h` patches every non-system DLL loaded into the process
(speech.dll and all engine DLLs, via `LdrRegisterDllNotification`): `RegSetValue*`, `RegDelete*` are
refused, `RegCreateKey*` becomes a read-only open, and write-access `RegOpenKeyEx` calls are demoted
to `KEY_READ`. Blocked writes are reported on stderr as `[regguard] blocked ...`. (L&H TTS3000
opens its keys with `KEY_ALL_ACCESS`, so without this demotion it lists **zero** voices when run
without admin rights.)

## Sidecar format (`--events`)

```
{ "mode": {TTSMODEINFOW fields}, "text": "...", "attributes_default": {...}, "attributes_used": {...},
  "wave": {"format": {WAVEFORMATEX}, "data_bytes": N, "samples": N, "seconds": s},
  "process": {"isolated": b, "speech_dll_loaded": b, "blocked_cocreate": n, "modules": [paths]},
  "events": [ {"seq", "ms", "tid", "src", "type", "qTimeStamp"?, "written", "played",
               "bm_pos"?, "stream_pos"?, "time_s"?, ...type-specific fields} ] }
```

* `src`: `tts` = ITTSNotifySinkW, `buf` = ITTSBufNotifySink, `audio` = engine→audio object call,
  `dest` = audio object→engine notification, `app` = our own calls.
* `Visual`: `ipa` / `engine` `{cp, u, ch}` phoneme characters, `hints`, `mouth`
  `{height,width,upturn,jaw,teeth_upper,teeth_lower,tongue,lip_tension}` (0–255).
* `WordPosition`: `byte_offset` (into the UTF-16 text incl. tags), `char_offset`, `word`.
* `stream_pos` is the best PCM byte offset of the event: the position of the audio-object bookmark
  whose notification synchronously raised the event (`bm_pos`, exact) or else the engine's own
  `qTimeStamp` (for the MS engine `qTimeStamp` is `IAudio::PosnGet` at the bookmark, also exact).
  `sample = stream_pos / nBlockAlign`, `time_s = stream_pos / nAvgBytesPerSec`.

The TSV has the same rows (minus `DataSet` calls) as columns.

## Python

```
py -I sapi4oracle.py selftest                  # 34 checks on the real engines (PASS/FAIL)
py -I sapi4oracle.py list
py -I sapi4oracle.py render --voice Sam --text "Hello" --out x.wav --events x.json   (+ summary)
py -I sapi4oracle.py render --voice-file my.vce --text "Hello" --out x.wav --dump-segments s.json
py -I sapi4oracle.py summary x.json            # words + phonemes with times
py -I sapi4oracle.py segments x.json --tsv     # phoneme segmentation (start/end samples, mouth)
py -I sapi4oracle.py tagmatrix                 # which control tags each engine honours
py -I sapi4oracle.py reference                 # (re)build Decompiled/reference/sapi4oracle/
py -I sapi4oracle.py phonemap --voice Sam      # MS phone -> engine char / IPA / TTSMOUTH via IPA input
py -I sapi4oracle.py phonetables               # phoneme+viseme tables from the reference set
```

`%VOICEFORGE_SAPI4RENDER%` makes `sapi4oracle.py` (and `voiceforge.engines.sapi4`) use another
build, e.g. `sapi4render_dev.exe`.

```python
import sapi4oracle as o
o.render('Mike', 'Hello there.', 'x.wav', events='x.json', pitch='x1.2')
rate, pcm = o.read_wav('x.wav'); ev = o.load_events('x.json')
o.segments(ev); o.words(ev)
```

## Notes / quirks

* The MS engine must have its window messages pumped before `ITTSCentral` is released, or it
  crashes. Since 1.1 the tool pumps until the queue has been quiet for 100 ms (at most 3 s) before
  each release, the releases are guarded against engine faults (`teardown_fault` in the summary),
  and the WAV and segment dump are written before teardown. 60 stress renders over five engines:
  no fault.
* Since 1.1 the registry guard re-patches a DLL that is loaded at the address of an unloaded one
  (ASLR). Before, the AT&T engine (not part of the pack) was left unpatched in about one run in
  three, failed its `KEY_ALL_ACCESS` registry opens and listed 0 modes ("AT&T voices appear
  intermittently"); now 20/20 runs list all 51 modes. The same could hit any engine DLL.
* No engine accepts `ITTSNotifySink2W` (all return `E_NOINTERFACE`); `ITTSNotifySinkW` is used.
* `ITTSCentral::Phoneme` is `E_NOTIMPL` in the MS engine; the L&H engines implement it.
* `CHARSET_ENGINEPHONETIC` is rejected by the MS engine (`TextData` returns 0x80040208).
* `\Prn=` is ignored by all three engines (the word is dropped); use `--charset ipa` instead.
* L&H TruVoice reports phoneme events at its synthesis-chunk granularity (several phonemes can
  share one position); MS and L&H TTS3000 report exact per-phoneme positions.
