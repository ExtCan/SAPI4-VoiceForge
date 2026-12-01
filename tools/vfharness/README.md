# vfharness: drive an L&H TTS3000 voice DLL directly

`vfharness.exe` is a small 32-bit console program. It loads one L&H TTS3000 voice-font DLL
(`<Lang>vm160.dll` / `<Lang>vf160.dll`, original or rebuilt by `voiceforge.lh`) and renders a phone string
through the voice's own `vf*` API:

`vfOpen -> vfSetSpkr -> vfTuneSpkr -> [vfSetVol / vfSetSil / effects] -> vfP2Tic -> vfGenPcm`

The TTS manager, the language core, SAPI and the registry are not involved. This is VoiceForge's exact
renderer for L&H voices. A rebuilt or edited DLL is accepted when the same input renders to the same
PCM (`tests/test_lh_voicefont.py`). The API is specified in `docs/formats/lh-truvoice.md`, section 2.

## Build

```
build.cmd                 (cmd)      or      cmd /c build.cmd   (Git Bash / PowerShell)
```

The build needs MSVC with the x86 toolchain. It finds `vcvars32.bat` through `%VCVARS32%`, then
`vswhere`, then the VS 18 default path. `voiceforge.paths.tool_exe('vfharness')` builds the tool on
first use when `vfharness.exe` is missing. The voice DLLs are 32-bit, so the harness must be 32-bit too.

## Usage

```
vfharness info   <voice.dll> [--reserve-base]
vfharness render <voice.dll> --phones STR [options]
vfharness batch  <jobfile | ->        one job per line, arguments separated by TAB, first = info|render
```

| option | meaning |
|---|---|
| `--phones S` | phone/prosody symbols copied into track a2, index 1..n, exactly as ENGCT160 passes them. `\xHH` escapes, `\\` for a backslash. Example: `#'mama#` (`'` = stress, `#` = pause, space = word boundary) |
| `--a1/--a3/--a4/--a5 S` | per-phone annotation tracks. a1 = markers before the phone (default 0). a4 = intonation labels (`A` = accent). `~` = unset. Shorter tracks are padded with the fill byte |
| `--a6/--a7 S` | the two extra tracks the Japanese voices read (a7 = their intonation labels). Default blank (0). The European voices ignore them |
| `--fill H,H,H[,H,H]` | fill bytes for a3, a4, a5 (and a6, a7) (hex, default `7e,7e,7e`, a6/a7 `0`) |
| `--spk N` | `vfSetSpkr` preset 1..9 (default 1) |
| `--tune A,B` | `vfTuneSpkr` speed A and pitch B, 1..9 (default 5,5) |
| `--vol V`, `--sil S` | `vfSetVol` 0..9, `vfSetSil` 0..9 (trailing silence S*200 tics) |
| `--effect E` | voice effect 0..7 via `vfGetCaps(98)` (normal, calm, flat, whisper, monotone, robot, excited, wide) |
| `--loud 0\|1` | "loud" post gain via `vfGetCaps(97)` |
| `--range S,E` | `vfSetSynthRange(start, end)` in samples |
| `--out F.wav` / `--pcm F` | 11025 Hz 16-bit mono WAV / raw int16 LE samples |
| `--max-samples N` | stop after N samples (default 60 s) |
| `--dump` | add the instance dump: segment id and frame count per phone, frame-timing groups `[end_frame, samples]`, pitch targets `[p, d, x]`, speaker pitch offset |
| `--reserve-base` | reserve the DLL's preferred image base first, so the loader has to relocate the image. This tests the base relocations of a rebuilt DLL |
| `--keep` | keep the DLL loaded after the job (batch). A later job then loads another DLL with the same preferred base next to it, which is relocated |

Every job prints one JSON object (JSON lines):

```json
{"job":0,"cmd":"render","dll":"...","preferred_base":"0x63500000","module_base":"0x63500000","relocated":false,
 "code_info":"251f...2056","version":[2,0,20000,"vf60.c"],"freq_code":11,"build":"debug","handle":1,
 "state":{"spk":1,"tuneA":5,"tuneB":5,"vol":8,"sil":2},"p2tic_rc":0,"first":1,"last":6,"total_tics":1111,
 "phones":[[35,88],[109,211],...],"dump":{"segs":[[168,10,35],...],"timing":[[1,44],...],"pitch":[[46,7821,48],[32,0,0]],
 "spk_pitch_ofs":-48},"samples":12221,"rate":11025,"pcm_fnv1a":"87308161","regguard_blocked":0,"ok":true}
```

`pcm_fnv1a` is an FNV-1a hash of the PCM bytes. It gives a quick identity check in batch comparisons.

The output is pure ASCII: other characters (for example in a DLL path) are written as `\uXXXX`. A job
whose input is refused, or whose voice fails, prints `"ok":false` with an `"error"`. A `"p2tic_rc"` other
than 0 means vfP2Tic rejected the phone string (for example `#` alone). The job is still `"ok"`, with 0
samples, and the Python wrapper raises an error for it.

## Text, paths and limits

* Command-line arguments are read as UTF-16 (`wmain`). A batch file is read as UTF-8, and a path that is
  not valid UTF-8 falls back to the ANSI code page. DLL, `--out` and `--pcm` paths are opened with the
  wide APIs, so any path works (Cyrillic, CJK, `€`, ...).
* The `--phones` and track arguments are bytes of the voice alphabet. On a command line they are
  converted to the ANSI code page as before. Use `\xHH` for anything outside ASCII.
* At most **512** phone bytes (and track entries) per job:
  * the voices keep 0x500-entry arrays, and vfP2Tic's normalised string can be twice as long as the
    input;
  * Kok also keeps only about 320 words or pause groups.

  Longer input is refused (`"phone string longer than 512 phones"`), never truncated. See
  `docs/formats/lh-truvoice.md` section 2.1.
* When a timeout must work, write large batches to a job file rather than stdin. A caller blocked
  writing to a full stdin pipe never reaches its timeout if the first job hangs.

## Crashes

Some inputs crash the original voice code. The usual cause is a byte that is neither a phone code of the
voice nor printable ASCII (Dun `0x04`, Eng `0xc6`). An exception inside the voice is caught and reported:

```json
{"job":1,"cmd":"render","dll":"...","crash":"0xc0000005","crash_in":"vfP2Tic","crash_ip":"0x6350396b",
 "crash_module":"Engvm160.dll","crash_rva":"0x396b","crash_access":"write 0xfffd5c1c","ok":false,
 "error":"the voice DLL crashed (exception 0xc0000005, access violation in vfP2Tic) on this input"}
```

After a crash the process state is not trusted:

* The remaining jobs of the batch print `"skipped":true`, and the exit code is 3.
* Heap corruption (`0xc0000374`) ends the process before any handler runs, so no row is printed. The
  Python wrapper reports the exit code.
* An endless loop inside the voice (extreme pitch offsets, a few control bytes) needs the caller's
  timeout.

## Determinism

The voice DLLs keep process-global state between utterances, for example the excitation noise
generator: the same DLL rendering the same input twice in one process gives different PCM. Each job
therefore maps its DLL fresh. A DLL that is still loaded (`--keep`) is freed and loaded again. Every
job is then deterministic and independent of the jobs before it.

## Safety

* `DllRegisterServer` is never called.
* Every DLL mapped into the process outside the Windows system folders has its ADVAPI32 registry-write
  imports patched, through `LdrRegisterDllNotification` plus an explicit patch after `LoadLibrary`:
  * `RegSetValue[Ex]`, `RegSetKeyValue`, `RegDeleteKey[Ex]`, `RegDeleteTree` and `RegDeleteValue` return
    `ERROR_ACCESS_DENIED`;
  * `RegCreateKey[Ex]` becomes a read-only open;
  * `RegOpenKeyEx` is demoted to `KEY_READ`;
  * each is hooked in its A and W variant, and every stub has exactly the signature of the API it
    replaces (a stdcall stub with the wrong argument count would unbalance the caller's stack). The 18
    voices import only `RegCloseKey`, `RegCreateKeyExA`, `RegDeleteKeyA`, `RegDeleteValueA`,
    `RegOpenKeyExA`, `RegQueryInfoKeyA` and `RegSetValueExA`.
* Refused calls are counted in `"regguard_blocked"`. No voice has attempted a write so far.
* The harness writes only the files named with `--out` / `--pcm`.

## Instance dump offsets

`--dump` reads the voice instance at these offsets: phone codes at +0x505, segment ids at +0xa0f0,
frames per phone at +0x9152, timing groups at +0x554c, pitch targets at +0x464a and the speaker pitch
offset at +0x554a. These are the offsets of the English debug build, and the Spanish build uses the
same ones. The other opt builds (Dun, Frf, Ged, Iti, Kok, Rur) store every field from +0x4628 on 4 bytes
lower.

The harness picks the layout itself. It counts the 32-bit displacements 0x9150/0xa0f0 and
0x914c/0xa0ec in the voice's code and reports the result as `"dump_layout": "debug" | "shifted-4"`. The
Japanese voices match neither, so they report `"unknown"` and give no dump.

Checked on all 9 male voices with `#'mama#`:

* the dumped segment ids equal the diphone-matrix lookup of `voiceforge.lh.VoiceFont` wherever the
  matrix is located (Eng, Dun, Ged, Iti, Rur, Spe);
* the dumped speaker pitch offset equals the speaker-1 entry of the preset table in all 8 dumpable
  languages.

## Python

`voiceforge.engines.lhharness` wraps the tool: `render_phones`, `render_many` (batch), `render_units`,
`info`, and `render_text`. `render_text` is the SAPI 4 route through `sapi4render --lh-voice-dll` and
renders text with any voice DLL.

The wrapper does the following:

* It checks a phone string before rendering with `check_phones`: the length, and only phone codes of the
  voice plus printable ASCII.
* It passes batches as a UTF-8 job file.
* It raises `EngineError` in these cases: vfP2Tic rejects the input, the voice produces no audio, the
  voice crashes, or the voice hangs past the timeout.
* `render_text` first loads the DLL with `vfharness info`. It then checks the `--apitrace` loader trace
  of the render, because the TTS3000 manager silently speaks with another voice when it cannot load the
  given DLL.
