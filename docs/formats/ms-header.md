# MS SAPI 4 voice metadata: compound file, `VcHeader`, `.cfg` variants, `Cdb`, voice discovery

Engine: `msttssyn.dll` 4.0.4.2512 (image base `0x63670000`; identical in the three installers and the
installed copy). Voices: `sam.vce`/`sam.cfg` (Sam), `female.vce`/`female.cfg` (Mary),
`male.vce`/`male.cfg` (Mike).

VoiceForge modules: `voiceforge.cfb` (compound files), `voiceforge.ms.header` (VcHeader, CFG,
effects, Cdb, TTSMODEINFO, enumeration), `voiceforge.ms.voice` (whole voices). Tests:
`tests/test_cfb.py`, `tests/test_ms_header.py`, `tests/test_ms_voice.py`. Curated from
`Decompiled/notes/ms-header.md`; review notes marked **[review]**.

Status: **[C]** confirmed by disassembly and working code / measurement; **[D]** disassembly only;
**[H]** hypothesis.

## 0. Summary for voice authors

1. A voice is one `*.vce` compound file in the folder of the loaded `msttssyn.dll` (normally
   `C:\Program Files (x86)\Common Files\microsoft shared\SpeechEngines\TTS\`, the InprocServer32 of
   `{E0725551-286F-11d0-8E73-00A0C9083363}`). The engine finds voices with
   `FindFirstFileA("<dir>\*.vce")`; there are no per-voice registry entries. [C]
2. Its `VcHeader` carries one of three format GUIDs (use FMT_V2 `42ff5880-91e0-11d1-b1cd-0000f803e456`),
   a **new, unique, non-null mode GUID**, the name, speaker, gender, age, language, base pitch,
   base rate, wave format and preference. The other streams carry the acoustics. [C]
3. **Variants** (`CFGn` records, in a `*.cfg` in the same folder or inside the `.vce`) bind to a base
   voice by mode GUID, declare their own mode GUID, override header fields and add an effect chain
   (whisper, FIR, all-pole IIR, comb reverb, monotone). [C]
4. SAPI 4 caches the modes in `HKLM\SOFTWARE\WOW6432Node\Voice\TextToSpeech\Engine\{E0725551-...}`; an
   installer must set `Dirty` non-zero after adding/removing files (see `voiceforge.install`). [C]
5. `Cdb` is never read by this engine build. [C]
6. `wtts?22.dll` is only an Internet Explorer version-marker control; not needed. [C]
7. Paths must be representable in the ANSI code page (the engine is ANSI internally); so must mode
   names (`MSVoice.validate()` checks cp1252) **[review]**.

---------------------------------------------------------------------------------------------------

## 1. Container

OLE compound files, CFB major version 3 (minor 0x3E), 512-byte sectors, 64-byte mini sectors,
mini-stream cutoff 4096 bytes, null root CLSID, only the root entry carries an mtime. The engine
uses `StgOpenStorage(path, NULL, STGM_READ | STGM_SHARE_DENY_WRITE, NULL, 0)` and
`OpenStream(name, 0, STGM_READ | STGM_SHARE_EXCLUSIVE)` (`0x6367da45`, `0x6367def7`, `0x6367effb`,
`0x6367aff4`, serialised by critical section `0x63738ba8`). Stream names are case-insensitive. [C]

Stock directory (SID) order: `Senone, VcHeader, TreeImage, PhoneFile, Cdb, Inventory[, AltUnits]`;
`.cfg`: `VcHeader, CFG1..CFGn`. `voiceforge.cfb` keeps the order it is given.

Writer (`voiceforge.cfb.write_compound`): small streams in the mini stream / MiniFAT, large ones in
the FAT; DIFAT sectors when more than 109 FAT sectors are needed; each storage's children form a
valid red-black tree sorted by (name length, upper-cased UTF-16). Proof: all six stock files
re-packed (same size as the originals) read back identically with our reader and with Windows
`StgOpenStorage` (pywin32); a synthetic file with 44 streams (empty, 4095, 4096, 8 MB, nested
storage, DIFAT) likewise; the real engine loads and renders voices written with it
PCM-identically (`TestRealEngine`). [C]

---------------------------------------------------------------------------------------------------

## 2. `VcHeader` (2296 = 0x8F8 bytes)

A re-arranged TTSMODEINFOW. Strings are WCHAR, NUL-terminated, zero-padded (stock files have no
garbage after any terminator; VoiceForge keeps any such bytes until the text is edited).
Little-endian.

| Off | Size | Field (`header` dict key) | Sam | Mary | Mike | Engine use |
|---|---|---|---|---|---|---|
| 0x000 | 16 | `format_guid` | FMT_V1 `c77c50a3-...` | FMT_V2 | FMT_V2 | must be one of 3 GUIDs (2.1) |
| 0x010 | 524 | `mfg_name` | "Microsoft" | " | " | -> szMfgName |
| 0x21C | 524 | `mode_name` | "Sam" | "Mary" | "Mike" | -> szModeName (what apps show) |
| 0x428 | 16 | `mode_guid` | `c5c35d60-da44-11d1-b1f1-0000f803e456` | `c77c5170-2867-11d0-847b-444553540000` | `c77c5160-...` | -> gModeID; Select key; CFGs bind to it. **Unique, non-null.** |
| 0x438 | 2 | `language_id` | 0x0409 | | | 0x82 bytes (0x438..0x4BA) copied verbatim |
| 0x43A | 128 | `dialect` | "US English" | | | |
| 0x4BA | 524 | `speaker` | "Second Male Voice" | "Default Female Voice" | "Default Male Voice" | |
| 0x6C6 | 524 | `style` | "Clear low-accented North American English native" | | | |
| 0x8D2 | 2 | `gender` | 2 | 1 | 2 | 0 neutral, 1 female, 2 male; preference bucket |
| 0x8D4 | 2 | `age` | 30 | 30 | 30 | TTSAGE (30 adult) |
| 0x8D6 | 2 | `base_speed_wpm` | 150 | 170 | 170 | rate calibration (2.2) |
| 0x8D8 | 2 | `base_pitch_hz` | 100 | 169 | 113 | baseline F0 (2.2) |
| 0x8DA | 2 | `pad_8da` | 0 | 0 | 0 | unused |
| 0x8DC | 4 | `features` | 0x100 | 0x100 | 0x100 | TTSFEATURE bits (2.3) |
| 0x8E0 | 18 | `wfx_*` | PCM, 1 ch, 22050 Hz, 44100 B/s, align 2, 16 bit, cbSize 0 | | | native output format (2.4) |
| 0x8F2 | 2 | `pad_8f2` | 0 | | | unused |
| 0x8F4 | 2 | `num_cfg` | 0 | 0 | 0 | **FMT_V2 only:** CFG1..CFGn streams in this file |
| 0x8F6 | 2 | `preference` | 0 | 1 | 1 | **FMT_V2 only:** preference rank (signed) |

### 2.1 Format GUID (`ReadVcHeader` 0x6367d9f4)

The engine reads exactly 0x8F4 bytes and compares GUID@0 (memcmp chain at `0x6367daa9`):

| GUID | Meaning |
|---|---|
| `11825730-70c8-11d1-b1cb-0000f803e456` FMT_V1B | accepted, trailer words forced to 0, **selects the undecoded v2 TreeImage loader** (`MSVoice.validate()`: error) |
| `c77c50a3-2867-11d0-847b-444553540000` FMT_V1 | accepted (Sam), trailer words 0x8F4/0x8F6 **forced to 0** |
| `42ff5880-91e0-11d1-b1cd-0000f803e456` FMT_V2 | accepted (Mary, Mike, every .cfg); `num_cfg` and `preference` read |
| anything else | the file is skipped silently (0x80030002) |

Use FMT_V2; it is TreeImage-compatible with FMT_V1. Streams of 0x8F4..0x8F8 bytes are accepted.

### 2.2 Pitch and rate

* `base_pitch_hz`: FrontEnd init (0x636835bc) sets base and current pitch and the prosody baseline
  `round(48 log2(F0/50))` (quarter tones re 50 Hz). `PitchSet` accepts `[base/2, 2 base]`. The whole
  F0 contour scales with it (Mike 113 Hz -> median 120.5 Hz; a 95 Hz clone -> 101.6 Hz). [C]
* `base_speed_wpm`: SenMapr (0x63685471) stores base/current rate and 2/3 base; duration scale =
  base/current; `SpeedSet` accepts `[30, 3 base]`. **It does not change the default speed**, it
  labels the natural speed so rate requests come out right. Set it to the recordings' real wpm. [C]

### 2.3 `features`

* Listed modes get `dwFeatures = features | 0x1A0FF`, `dwInterfaces = 0x3F`, `dwEngineFeatures = 0`.
* Bit 0x200 (PHONEOPTIMIZED) -> "phone" bucket, else 0x100 (PCOPTIMIZED) -> "PC" bucket (6.3). Stock 0x100.
* **Bit 0x8000 must be clear** (the BackEnd refuses to load an uncached Inventory: open fails). [D]
* PREFERRED 0x4000 is computed by the engine; do not set it.

### 2.4 Wave format

Copied to the engine object (`obj+0x1b44`) and offered to the audio destination; on refusal the
engine tries 8-bit, 8000/11025 Hz, 16000 Hz, using converters 22050->8000, 11025->8000,
8000->11025, 22050->16000. **`nSamplesPerSec` must equal the Inventory sample rate.** Keep PCM mono
16-bit 22050 Hz. [C]

### 2.5 Fields with no runtime effect

`pad_8da`, `pad_8f2`, `wfx_cb_size`, `mfg_name`, `speaker`, `style`, `age` are reporting only. [D]

---------------------------------------------------------------------------------------------------

## 3. `.cfg` files and `CFGn` variants

### 3.1 Structure

A `.cfg` holds `VcHeader` (2296 bytes) and `CFG1..CFGn` (`L"CFG%hi"` at 0x6367df1c, `L"CFG%i"` at
0x6367f020). Its `VcHeader`:

* **must be FMT_V2 with `num_cfg = n`** (otherwise no CFG is read);
* **supplies the inherited defaults of every variant in the file**: MergeCfg uses the containing
  file's header, not the base voice's (0x6367e575, 0x6367e340). [C] "Male Whisper" takes gender,
  age, rate, pitch, speaker, language and wave format from `male.cfg/VcHeader` (a copy of Mike's with
  name "Male"). Its own name and GUID are not used for binding. `sam.cfg/VcHeader` is a copy of
  `male.cfg/VcHeader` (so Mike's pitch/rate), which does not matter for its single, hidden variant.

`MSVoice.cfg_header` is this header; the identity setters keep its inherited fields in sync with the
voice header wherever they agreed, and a voice without one gets a copy of its own header
(preference 0). Variants can also be embedded **inside a `.vce`** (FMT_V2 header with `num_cfg = n`
and `CFG1..CFGn` streams; `MSVoice.embedded_variants`); they inherit from that `.vce`'s header. [C]

### 3.2 `CFGn` layout (0xB18-byte fixed part + effect chain; stock 2856-2876 bytes)

The engine reads exactly 0xB18 bytes at enumeration (all must be present) and the **whole stream**
at Select time.

| Off | Size | Field | Merge rule (MergeCfg 0x6367dc4d) |
|---|---|---|---|
| 0x000 | 16 | `format_guid` | stock `5b435000-9752-11d1-b1ce-0000f803e456`; not checked |
| 0x010 | 524 | `mfg_name` | override if non-empty, else inherit |
| 0x21C | 524 | `mode_name` | override if non-empty (the variant's display name) |
| 0x428 | 16 | `mode_guid` | **base voice mode GUID**; no match among the modes enumerated so far -> skipped |
| 0x438 | 130 | `language_id`, `dialect` | override if `language_id != 0xFFFF` |
| 0x4BA | 524 | `speaker` | override if non-empty |
| 0x6C6 | 524 | `style` | override if non-empty |
| 0x8D2..0x8D8 | 2 each | `gender`, `age`, `base_speed_wpm`, `base_pitch_hz` | override if not 0xFFFF |
| 0x8DC | 4 | `features` | override if not 0xFFFFFFFF |
| 0x8E0 | 18 | WAVEFORMATEX | **never merged** (the containing file's format is used); stock zeros |
| 0x8F4 | 2 | `num_cfg` | ignored (overwritten with -index) |
| 0x8F6 | 2 | `preference` | the variant's own rank (stock 0) |
| 0x8F8 | 4 | `version` | **must be 1** (else skipped, 0x6367df76) |
| 0x8FC | 16 | `new_mode_guid` | the variant's gModeID; **NULL = bound but hidden** from `ITTSEnum::Next` (filter 0x6367ed2a) |
| 0x90C | 524 | `chr_tag` | e.g. `\Chr="Whisper"\`: applies this record's audio effects to any mode of the same base voice; empty = no tag |
| 0xB18 | 4 | `n_effects` | |
| 0xB1C | ... | effects | `n x {DWORD type; DWORD size; BYTE data[size]}` (walker 0x6367de02) |

The merged header of a variant mode: the containing file's header with `gModeID = new_mode_guid`,
the overrides applied and `preference` from the CFG (`header.merge_cfg` reproduces it byte for
byte).

### 3.3 Effect chain

`type = (stage_flags << 24) | kind`. Stage flags are only validated at enumeration (0x80 skip,
0x40 must be kind 5, 0x20 always rejected, 0x10 must be 1/2/3/4/6); a failure makes ReadCfg return
0x32 and stop validating, but **the variant is still listed**. At run time FrontEnd (0x63683653)
handles kind 5, BackEnd (0x636819e6) kinds 1, 2, 3, 4, 6; unknown kinds are ignored. [C]

| kind | VoiceForge name | data | Effect | Stock use |
|---|---|---|---|---|
| 1 | `whisper` | none | voiced pulses replaced by noise (BackEnd flag 1; 0 voiced frames measured) [C] | whisper variants (0x90000001, 0x10000001) |
| 2 | `fir` | `DWORD n; float c[n]` | `y[t] = sum_{k<n} c[k] x[t-k]` on the float output (0x63671943) [C] | whisper: `[0.25, -0.5, 0.25]` |
| 3 | `iir` | `DWORD n; float c[n]` | `y[t] = c[0] x[t] + sum_{1<=k<n} c[k] y[t-k]` (0x636719a0); **kinds 2 and 3 share one slot, the last wins** [D] | none |
| 4 | `reverb` | `DWORD preset` | comb reverb at the voice rate (0x6367fee8 / 0x6367fdf5). **Presets 1..7 only: other values are dereferenced as a pointer and crash the engine** [D] | Space 6, Hall 3, Stadium 5, RoboSoft 7/1/2 |
| 5 | `monotone` | none | every pitch target becomes the current pitch (same flag as `\Chr="Monotone"\`) [C] | RoboSoft One/Two/Five/Six (0x40000005) |
| 6 | `taps` | `DWORD n; float c[n]` | n-tap filter inside each comb loop; must follow a reverb [D]; placement [H] | none |

(The original note called kinds 3 and 6 `allpole` and `reverb_fir`; `header.effect()` accepts those
aliases.) VoiceForge effect dicts: `{'kind': 'reverb', 'stage': 0x10, 'preset': 3}`,
`{'kind': 'fir', 'stage': 0x10, 'coefs': [...]}`; non-canonical data is kept as `data_hex`.

Reverb presets (tables 0x6371f018..0x6371f108; record `{float in_dB; float dry_dB; short nComb;
float *delay_ms; float *fb_dB; float jitter}`; path 0x63680189: `buf = x 10^(in/20)`, each comb
`buf[t] += g buf[t-D]` with `g = 10^(fb/20)`, `D = round(ms fs/1000)`, `y = clip(x 10^(dry/20) +
buf)`; jitter modulates the read position) [D]:

| preset | in dB | dry dB | combs: delay ms / feedback dB | jitter | used by |
|---|---|---|---|---|---|
| 1 | +7 | +9 | 10.0 / -0.5 | 0 | RoboSoft Five, Two |
| 2 | 0 | 0 | 10.6 / -10.5 | 0 | RoboSoft Four, Three |
| 3 | -11 | -4 | 30.6, 20.83, 14.85, 10.98 / -2.50, -2.25, -2.76, -2.58 | 0 | Mary/Mike in Hall |
| 4 | -5 | -5 | 81.2, 55.3, 35.7, 21.96 / same | 0 | (unused) |
| 5 | -3 | -5 | 162.4, 110.6, 71.4, 43.92 / same | 0 | Mary/Mike in Stadium |
| 6 | -10 | 0 | 400.6 / -10.5 | 0 | Mary/Mike in Space |
| 7 | +6.5 | +9 | 10.0 / -0.5 | 0.05 | RoboSoft Six, One |

### 3.4 `\Chr=` tags and hidden variants

`\Chr="Normal"\` re-applies the mode's own CFG; any other value (quoted, as written) is compared
case-insensitively with the `chr_tag` of every CFG bound to the **current base voice**, and that
record's audio effects (kinds 1-4, 6) are applied. A NULL-GUID variant is bound and loaded but never
listed: Sam's "Sam Whisper" makes `\Chr="Whisper"\` work for Sam. Verified with VoiceForge clones in
the real engine (`test_hidden_whisper_tag`). [C]

### 3.5 The 15 stock variants

| file:stream | name | new mode GUID | overrides | effects |
|---|---|---|---|---|
| female:CFG1 | Female Whisper | 8e127230-726e-11d1-b1cb-0000f803e456 | | whisper (0x90); fir [.25,-.5,.25]; tag Whisper |
| female:CFG2 | Mary in Space | d97e9f61-0fb9-11d2-b201-0000f803e456 | | reverb 6 |
| female:CFG3 | Mary in Hall | d97e9f62-... | | reverb 3 |
| female:CFG4 | Mary in Stadium | d97e9f60-... | | reverb 5 |
| female:CFG5 | RoboSoft Six | d97e9f68-... | rate 130, pitch 100 | reverb 7; monotone |
| female:CFG6 | RoboSoft Five | d97e9f67-... | rate 130, pitch 120 | reverb 1; monotone |
| female:CFG7 | RoboSoft Four | d97e9f66-... | | reverb 2 |
| male:CFG1 | Male Whisper | 8e127232-726e-11d1-b1cb-0000f803e456 | | whisper (0x10); fir; tag Whisper |
| male:CFG2 | RoboSoft One | b674ffb0-a161-11d1-9019-006097b010e2 | rate 130, pitch 75 | reverb 7; monotone |
| male:CFG3 | RoboSoft Two | ...010e3 | rate 130, pitch 120 | reverb 1; monotone |
| male:CFG4 | RoboSoft Three | ...010e6 | | reverb 2 |
| male:CFG5 | Mike in Hall | ...010e5 | | reverb 3 |
| male:CFG6 | Mike in Stadium | ...010e4 | | reverb 5 |
| male:CFG7 | Mike in Space | ...010e7 | | reverb 6 |
| sam:CFG1 | Sam Whisper | **NULL** (hidden) | | whisper (0x90); fir; tag Whisper |

---------------------------------------------------------------------------------------------------

## 4. `Cdb` (tone codebook text; never read)

Latin-1 text, CRLF lines:

```
tone-line := LABEL " (" COUNT ") on: m=" ONM "= sd=" ONSD "=; off: m=" OFFM "= sd=" OFFSD "=" CRLF
separator := "#" "-"{48 or 52} "#" CRLF
trailer   := "1 1 H *H " CRLF INT " " CRLF INT " " CRLF
```

18 tone classes (`H H2 _ 5 _] h h2 8 1 a a] h] 2 7 a2 A p p2`, ToBI-like), F0 mean/sd at syllable
onset and offset. Sam's Cdb is byte-identical to Mike's. `header.parse_cdb` / `build_cdb` rebuild
the stock files byte-identically.

**The engine never reads it** [C]: neither "Cdb" string occurs in the DLL; the matching parser in
`0x63677045` (table at `inst+0xF628`) is reachable only in a mode both callers disable. Copy any
stock Cdb (`MSVoice.cdb` is carried verbatim).

---------------------------------------------------------------------------------------------------

## 5. Other streams

`PhoneFile`, `TreeImage`, `Senone`, `AltUnits` (ms-cart.md) and `Inventory` (ms-inventory.md).
SenMapr re-opens the `.vce` VcHeader only for the FMT_V1B check; synthesis is driven by the
**selected mode's merged header** (`obj+0xB50`).

---------------------------------------------------------------------------------------------------

## 6. Discovery, mode list, selection, registration

### 6.1 Directory scan (`0x6367e0ee`)

1. The folder of the loaded `msttssyn.dll` (`GetModuleFileNameA`, 0x6367e6d7); not the registry.
2. `<dir>\*.vce` in FindFirstFile order (alphabetical on NTFS, **creation order on FAT/exFAT**):
   read VcHeader (skip on error), update the preference maxima, append the mode, then the embedded
   `CFG1..num_cfg` (0xB18 bytes, version 1, a base GUID already enumerated), merged with this
   `.vce`'s header.
3. `<dir>\*.cfg` in the same order: VcHeader must be FMT_V2; for `i = 1..num_cfg`: read `CFGi`, find
   the base by `gModeID`, update the preference maxima with the **raw** CFG fields, increment the
   base's `num_cfg`, merge with the **.cfg's** header, append. A missing CFGi does not stop the loop.
4. PREFERRED (0x6367e646) for modes whose preference equals their bucket's maximum.
5. `ITTSEnumW::Next` (0x6367ecaa) returns the modes in this order, **skipping null gModeIDs**.

`header.simulate_enumeration(dir or [paths])` reproduces it: for the stock files in their exFAT
order the 17 predicted TTSMODEINFOW records are byte-identical to the real engine's output
(`Decompiled/reference/msttssyn_enum_stock_17modes.bin`, `test_matches_real_engine`); the
research prototype also matched a 25-mode custom scenario. [C]

### 6.2 Not checked by the engine

* **Duplicate mode GUIDs** are listed twice and `Select` takes the first in scan order: always use
  fresh GUIDs (`MSVoice.validate()` reports duplicates within a voice and reuse of stock GUIDs).
* A CFG may name another CFG's GUID as base, and Select then fails. Never chain CFGs.
* **Stale-buffer quirk**: one header and one CFG buffer are reused for every file and the
  preference maxima are updated before the read result is checked, so a rejected `.vce` still
  contributes (it once cost Mary her PREFERRED flag). Keep the folder free of broken `.vce` files.
* The `.cfg` header's own name and GUID are not used.

### 6.3 Preference

Four buckets (PC or phone) x (male or female): `features & 0x200` phone else `& 0x100` PC;
`gender & 2` male else `& 1` female. Each maximum is a signed WORD starting at 0 (ties keep); every
mode equal to its bucket's maximum is PREFERRED. Stock: Mary and Mike. Use preference 0 to stay out
of the way (`MSVoice.clone()` resets it), higher to become the default voice. [C]

### 6.4 Select (`0x6367f3dc` -> `0x6367f0c9` -> voice open `0x6367a9ba`)

Find the mode; find its base `.vce` (first record with `num_cfg >= 0` and the same GUID); look the
base up in the voice cache (`0x63738bc0`); if not cached load **all** CFG blobs bound to it. The
engine object gets the TTSMODEINFO and merged header; FrontEnd, SenMapr and BackEnd are initialised.
Voices are cached per process: test each version in a fresh process (`sapi4render` does).

### 6.5 Registry (read-only facts)

| Key / value | Content |
|---|---|
| `HKLM\SOFTWARE\WOW6432Node\Voice\TextToSpeech\Engine`, `MSTTSSyn` | `{E0725551-286F-11d0-8E73-00A0C9083363}` |
| `...\Engine\{E0725551-...}\Dirty` | set non-zero (or delete) after adding/removing voice files |
| `...\Engine\{E0725551-...}\Count`, `Mode0..ModeN` | cached TTSMODEINFOW (2800 B each) |
| `HKCR\WOW6432Node\CLSID\{E0725551-...}\InprocServer32` | `...\SpeechEngines\TTS\MSTTSSYN.dll` |

speech.dll (0x635758b1) re-enumerates the engine only when `Dirty` is non-zero or missing, so a new
`.vce`/`.cfg` is invisible to SAPI 4 clients (MS Agent) until `Dirty` is set. Clients that call the
engine's `ITTSEnum` directly (sapi4render) see it at once. [C]

### 6.6 Recipe: a new selectable voice

1. Build the `.vce` (`MSVoice.clone(name)` or your own streams): FMT_V2, fresh GUID, name, speaker,
   gender, age, `base_pitch_hz` = mean F0, `base_speed_wpm` = natural rate, features 0x100, wave
   format matching the Inventory, preference 0.
2. Optional variants (`MSVoice.add_variant(...)`): fresh GUIDs, or NULL + `chr_tag` for tag-only
   effects; reverb presets 1..7.
3. `MSVoice.save(path)` writes the `.vce` and `.cfg`; test with `sapi4render render --voice-file`.
   A voice with no variants left deletes a same-stem `.cfg` whose CFGs all bind to its GUID
   (`MSVoice.removed_paths`), because the engine reads every `.cfg` in the folder and would keep
   listing the removed variants **[review 2]**; any other `.cfg` is left alone with a warning.
4. Install: copy both files next to the registered `msttssyn.dll` and set `Dirty`
   (`voiceforge.install` writes an elevated script); MS Agent characters select by mode GUID.

---------------------------------------------------------------------------------------------------

## 7. Validation in VoiceForge

`header.validate_vcheader` (errors): unknown or FMT_V1B format, NULL GUID, empty name, strings over
261 characters, **mode name / speaker outside the ANSI code page** **[review]**, base pitch or
speed 0 **or 0xFFFF** (the CFG inherit marker), feature bit 0x8000, non-PCM-mono-8/16-bit or
inconsistent WAVEFORMATEX, **any integer field that is not an integer or does not fit its WORD /
DWORD** (`preference` may be -32768..65535: the engine compares it as a signed WORD) **[review 2]**.
Warnings: other non-ANSI strings, PREFERRED set, `num_cfg` on a non-FMT_V2 header.

`build_vcheader` / `build_cfg` raise `FormatError` for such values instead of masking them
(before: `base_pitch_hz` 70000 was written as 4464 and 65536 as 0, after passing validation).

`header.validate_cfg` (errors): version != 1, **base GUID not matching the voice**, new GUID equal
to the base, **reverb preset outside 1..7**, filters without coefficients, non-ANSI names,
integer fields out of range, base pitch / speed override 0 (0xFFFF = inherit) **[review 2]**. Warnings:
stage-flag failures, `taps` before any reverb, `fir` + `iir` together, hidden variant without tag.

`MSVoice.validate` adds: header rate == Inventory rate (and the .cfg header's), duplicate GUIDs
among the voice and its variants, stock-GUID reuse, embedded CFGs on a non-FMT_V2 header, and all
the cross-stream checks of ms-cart / ms-inventory.

## 8. Code map

| VA | Function |
|---|---|
| 0x6367d9f4 | ReadVcHeader |
| 0x6367db68 | BuildModeInfo |
| 0x6367dc4d | MergeCfg |
| 0x6367de79 | ReadCfg (`CFG%hi`, 0xB18 B, version 1, base lookup, effect validation) |
| 0x6367de02 / 0x6367de34 | effect walker / count |
| 0x6367e0ee | directory scan + PREFERRED |
| 0x6367e6d7 | module directory |
| 0x6367ecaa | ITTSEnumW::Next (null-GUID filter) |
| 0x6367f3dc / 0x6367f0c9 / 0x6367efa0 | Select / base + CFG resolution / load `CFG%i` blob |
| 0x6367a9ba | voice open |
| 0x636835bc / 0x63683653 / 0x636836b8 | FrontEnd init / CFG (kind 5) / PitchSet |
| 0x63685471 / 0x63687d4b | SenMapr init / SpeedSet |
| 0x63681688 / 0x636819e6 / 0x63681ede | BackEnd init / CFG (kinds 1-4, 6) / `\Chr=` handler |
| 0x63671943 / 0x636719a0 | FIR / all-pole kernels |
| 0x6367fda2 / 0x6367fdf5 / 0x6367fe99 / 0x63680189 | reverb presets / init / taps / process |
| speech.dll 0x635758b1 | SAPI 4 TTS mode cache |

## 9. Open questions

* [H] Which reverb gain feeds the combs ("in" vs "dry"); the taps placement and jitter formula.
* [H] Meaning of the Cdb trailer (dead code).
* [H] FAT/exFAT scan order after renames and deletions.
* Whether MS Agent's property sheet needs PREFERRED or a speaker string to list a voice.
