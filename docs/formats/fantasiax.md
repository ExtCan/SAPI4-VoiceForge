# Fantasia X: the live-effects SAPI 4 engine (format, protocol, how clients find it)

Fantasia X (`tools/fantasiax/FantasiaX.dll`, 32-bit C++) is a SAPI 4 text-to-speech engine that
runs an **original** engine underneath and processes its audio with an effect chain while it
plays. Every mode is "a base voice + a chain", e.g. "Sam (Fantasia X: Vibrato)". Lip-sync, word
and bookmark notifications pass through with the chain's latency compensated, so an MS Agent
character's mouth stays in sync.

VoiceForge modules: `voiceforge.fantasiax` (configuration, preview, install plans; tests
`tests/test_fantasiax.py`), the effect model `voiceforge.fx` and its C twin `tools/fantasiax/fxdsp`
(ARCHITECTURE.md section 10, builder D1). Contract: ARCHITECTURE.md section 11. User guide:
`docs/FANTASIA_X.md`.

Status legend: **[C]** confirmed by a live run on this machine's engines; **[D]** disassembly
only; **[H]** hypothesis.

---------------------------------------------------------------------------------------------------

## 1. Files

| File | What |
|---|---|
| `tools/fantasiax/FantasiaX.cpp` | the engine: class factory, enumerator, central wrapper, audio proxy |
| `tools/fantasiax/fxchain.h/.cpp` | the effect-chain interface (mirrors `fxdsp.h`) with built-in test effects and the fxdsp bridge |
| `tools/fantasiax/fxjson.h` | a strict JSON reader that keeps the source span of every value |
| `tools/fantasiax/sapi4x.h` | additions to `tools/sapi4render/sapi4.h`: Fantasia X's CLSID, base engine CLSIDs, ANSI IIDs |
| `tools/fantasiax/FantasiaX.def`, `.rc`, `build.cmd` | exports (`DllGetClassObject`, `DllCanUnloadNow`, `FantasiaXVersion`), version resource, MSVC x86 build |
| `tools/fantasiax/fxdsp/` | D1's streaming C99 effect library (`fxdsp.h`, `fx_*.c`); every `fxdsp\*.c` is compiled in with the library's own `/fp:precise` when `fxdsp.h` is present |
| `tools/fantasiax/test/fxprobe.cpp` | lifecycle and MS-Agent-path test client (section 6) |
| `FantasiaX.json` | the mode list, next to the DLL (section 2) |

`FantasiaXVersion()` returns e.g. `FantasiaX 1.1.0 (FantasiaX-backends: builtin+fxdsp)`; the
literal `FantasiaX-backends: builtin+fxdsp` in the binary tells `voiceforge.fantasiax.dll_info()`
that the effect library is compiled in.

---------------------------------------------------------------------------------------------------

## 2. `FantasiaX.json`

Read from the DLL's own folder on every enumerator creation (so edits apply the next time a
program starts speech); `%FANTASIAX_CONFIG%` names another file (previews and tests use it).
UTF-8, an optional BOM is skipped.

```json
{"version": 1,
 "modes": [
  {"mode_guid": "{E73EE051-8694-510C-BD9C-47B30D003365}",
   "name": "Sam (Fantasia X: Vibrato)",
   "gender": 2, "age": 30, "speaker": null, "style": null, "seed": 1,
   "base": {"kind": "msttssyn", "mode_guid": "{C5C35D60-DA44-11D1-B1F1-0000F803E456}"},
   "chain": [{"effect": "vibrato", "depth": 50.0, "rate": 5.5}],
   "description": "free text"}]}
```

| Field | Meaning | Default |
|---|---|---|
| `mode_guid` | the TTS mode GUID (MS Agent's `TTSModeID`); fresh, not an original voice's | required |
| `name` | `szModeName` (at most 261 characters) | required |
| `gender` | 0 neutral, 1 female, 2 male (or "neutral"/"female"/"male") | the base mode's |
| `age`, `speaker` | reported to programs | the base mode's |
| `style` | reported style | the base style + " (Fantasia X)" |
| `seed` | random seed of the effects | 1 |
| `base.kind` | `msttssyn`, `truvoice` or `clsid` | `msttssyn` |
| `base.mode_guid` | the base mode | required |
| `base.dll` | engine DLL path (environment variables expanded; relative to the JSON file) | the registered `InprocServer32` of the engine CLSID |
| `base.clsid` | engine CLSID given to `DllGetClassObject` / `CoCreateInstance` | msttssyn `{E0725551-286F-11D0-8E73-00A0C9083363}`, truvoice `{CA141FD0-AC7F-11D1-97A3-0060082730FF}`; required for `clsid` |
| `chain` | the effect chain, the JSON `voiceforge.fx.chain_to_json` writes (every parameter explicit, melodies baked into notes); passed verbatim to `fx_chain_create` | `[]` |
| `kit` | the syllable kit (`.vfkit`, `voiceforge/fx/emotion/kit.py`) of the emotion styles: the base voice's own "hah", "hee", "huh" at four engine pitches, from which the laughs, giggles and sobs are made (environment variables expanded; relative to the JSON file). Only whole-utterance chains read it; a missing or damaged kit is logged and the styles take the line's own vowel | none |

* `kind: clsid` without `dll` creates the engine with `CoCreateInstance` (e.g. L&H TTS3000
  `{5FB67320-BF4B-11D1-AF19-444553540000}`); with `dll`, through that DLL's `DllGetClassObject`.
* A private copy of `msttssyn.dll` as `base.dll` speaks the `.vce` voices of its own folder
  (the engine scans its DLL's folder, notes/sapi4-oracle.md section 8.1): custom Microsoft voices
  work under Fantasia X without being installed into the system voice folder. The install copies
  such a DLL with those voices into the install folder (section 4.3).
* Built-in test effects (the DLL runs a chain itself when it only contains these, otherwise the
  whole chain goes to fxdsp; they cannot be mixed): `passthrough`; `latency_test {samples}`
  (delays by N samples and reports latency N, so after compensation the output must equal the
  input); `gain {db}` (half-away-from-zero rounding, clipped).
* A kit is a recording of the engine's voice, so it never ships: VoiceForge renders it on the
  user's machine through FantasiaX.dll without effects (40 short renders, about ten seconds, once
  per base voice) when a mode with an emotion style is previewed or its install scripts are
  written, and keeps it in `<work>\fantasiax\kits\<voice>-<hash>.vfkit`. The hash covers the
  engine kind and CLSID, the mode GUID and the content of a private base engine (`base.dll` and,
  for msttssyn, the `.vce`/`.cfg` voices of its folder), so an edited voice gets a new kit and a
  voice staged in another folder finds its kit again. The working file does not need `kit`;
  previews name the kit with an absolute path and the install with `kits\<file>` (section 4.3).
  The Effects page's fast and C previews give the same kit to `fx.apply_ex` / `native.apply_ex`.
* **A Wave Synth mode** (FantasiaX 1.3.0; section 3.7) has the chain
  `[{"effect": "wavesynth", "settings": {...}, "seed": 7, "voice": {...}}]`, nothing else in it.
  `settings` are the Wave Synth's engine settings (`voiceforge.wavesynth.to_engine`), which the DLL
  reads; `seed` (0..4294967295, default 7) its randomness; `voice` the Wave Synth page's settings,
  which VoiceForge keeps to open the voice again (the DLL ignores it, and VoiceForge makes
  `settings` from it again on every save). `base.kind` must be `msttssyn` (Sam, Mary, Mike or a
  private copy): another base skips the mode.
* Invalid modes are skipped (and logged); a duplicate `mode_guid` keeps the first.
  `voiceforge.fantasiax.FantasiaXConfig.problems()` reports everything the DLL would skip, plus
  effect parameters outside their (extreme) range.

---------------------------------------------------------------------------------------------------

## 3. The engine

### 3.1 COM surface [C]

* `DllGetClassObject` accepts only `CLSID_FantasiaX = {813483B3-15BB-4B55-8875-EC61C5BBED83}`
  (`sapi4render --engine-dll FantasiaX.dll` therefore needs `--engine-clsid` with that GUID until
  it is registered). `DllCanUnloadNow` returns `S_FALSE`: base engine DLLs are never unloaded
  (1990s engines can crash in `DLL_PROCESS_DETACH`), so Fantasia X stays loaded too.
* `IClassFactory::CreateInstance` reads the configuration, loads each base engine once
  (`LoadLibraryExW` + `DllGetClassObject` + `CreateInstance(ITTSEnumW)`, or `CoCreateInstance`),
  finds each base mode with `Next`, and returns an enumerator with `ITTSEnumW` and `ITTSFindW`.
  A mode whose base engine or base mode is missing is not listed.
* `Next` follows the COM rules speech.dll relies on: `pceltFetched` may be NULL, `S_FALSE` at the
  end (speech.dll 0x63575994 calls `Next(1, buf, NULL)` until a non-zero result).
  `Skip`, `Reset`, `Clone` (copies the position), `Find` (weighted match with `TTSMODEINFORANK`;
  NULL rank = weight 1 for every field the template fills) and `Select` (one implementation serves
  `ITTSEnumW::Select` and `ITTSFindW::Select`).

### 3.2 The published mode record

The base mode's `TTSMODEINFOW`, with: `gEngineID` = CLSID_FantasiaX, `szMfgName` "VoiceForge",
`szProductName` "Fantasia X", `gModeID`/`szModeName` from the configuration, `szSpeaker`,
`wGender`, `wAge` when configured, `szStyle` as in section 2, and **`TTSFEATURE_PREFERRED`
cleared**. `language`, the other feature bits, `dwInterfaces` and `dwEngineFeatures` stay the base
mode's: Fantasia X offers exactly the interfaces the base offers (section 3.3).

### 3.3 `Select` and the central [C]

`Select(mode, &central, clientAudio)`:

1. wraps the client's audio object in `CFxAudio` (`IAudio` + `IAudioDest`; other IIDs are answered
   by the client's object itself, e.g. `IAudioMultiMediaDevice`). An object without both
   interfaces is passed to the base engine unwrapped (no effects; logged);
2. `baseEnum->Select(base.mode_guid, &baseCentral, proxy)`;
3. returns `CFxCentral` (`ITTSCentralW`). Every method is forwarded to the base central except
   `ModeGet` (returns the Fantasia X record) and `TextData` (also gives the text to the chain as a
   `text` event). The client's `ITTSNotifySink` (Register) and `ITTSBufNotifySink` (TextData) are
   handed to the base engine unchanged.

`QueryInterface` on the central: `IUnknown`/`ITTSCentralW` = itself; these are forwarded to the
base central through **generic stdcall thunks** (slot *i* replaces `this` with the inner pointer
and jumps to the inner vtable's slot *i*; QI/AddRef/Release go to the central, so COM identity
holds): `ITTSAttributesW`, `ITTSDialogsW`, `ILexPronounceW`, `ILexPronounce2W`, `IAttributesW`,
and the ANSI `ITTSAttributesA`, `ITTSDialogsA`, `ILexPronounceA`, `ITTSCentralA`. Anything else
(`IMarshal`, ...) is refused. The QI results equal the base engine's for MS and TruVoice
(TruVoice has no `ILexPronounce2W`/`IAttributesW`, and neither has Fantasia X over TruVoice).
`ITTSAttributesA` is what MS Agent uses (section 4.2). `ITTSCentralA` reaches the base central
directly; its audio still flows through `CFxAudio`.

### 3.4 The audio proxy [C]

* **Empty chain** (`[]`): every call is forwarded as it is (same order, same arguments). PCM and
  timing are those of the base engine.
* **With a chain** (format 16-bit mono PCM, from `WaveFormatSet`; any other format bypasses the
  effects): the chain processes n samples into n samples with a constant latency L
  (`fx_chain_latency`). Fantasia X drops the first L outputs of each utterance and appends the
  L-sample tail (`fx_chain_flush`) when the engine calls `UnClaim`, so **output sample k is the
  processed input sample k** and every utterance keeps its exact length.
* **Bookmarks**: an `IAudioDest::BookMark(id)` the engine places before input sample P is given
  to the real destination exactly when P output samples have been written to it (the proxy splits
  its `DataSet` calls there). The real destination then notifies the engine at the right moment,
  and the engine's `PosnGet`/`TotalGet` (forwarded) return output positions. So `Visual`,
  `WordPosition`, `BookMark` and the other notifications arrive at the same stream positions as
  without Fantasia X, whatever L is. This is the "bookmark shift by latency" of ARCHITECTURE.md
  section 11, done by holding the bookmark until its audio is out rather than by moving it.
* **Back-pressure**: processed audio the real destination refuses (`DataSet` fails) is queued and
  pushed again from the next call or from the real destination's `FreeSpace`/`AudioStop`
  notification (the engine's notify sink is wrapped for this). `FreeSpace` reports the real free
  space minus what is queued. An `UnClaim` is forwarded only after the queue and the held
  bookmarks are out (deferred otherwise; a following `Claim` cancels the deferred one).
* **`Flush`** (the engine's reaction to `ITTSCentral::AudioReset`, MS Agent's Stop): held
  bookmarks are first given to the real destination (whose `Flush` then reports them flushed, as
  the engine expects), queued audio is dropped, the chain is reset, a deferred `UnClaim` is
  forwarded, then `Flush`.
* Odd `DataSet` byte counts are carried over; re-entrant calls from the real destination during a
  write are guarded.
* **Whole-utterance chains** (`fx_chain_is_utterance`: a chain with an emotion style, which inserts
  laughs, sobs and breaths and changes the line's length; FantasiaX 1.2.0): the proxy holds the
  engine's PCM from `Claim` to `UnClaim` and holds each bookmark at its input position. At
  `UnClaim` it gives the chain the utterance's text (section 3.5), runs it on the whole utterance
  (`fx_chain_utterance`), queues the output and gives each held bookmark to the real destination
  when the output reaches `fx_chain_map_pos(input position)`. So the mouth keeps moving with the
  words that are said, and laughs and sobs play with the mouth at rest. A bookmark the engine
  places outside `Claim`/`UnClaim` (the MS engine puts one after `UnClaim`) goes to the end of the
  output so far. `Flush` hands the held bookmarks over first, as above. The line starts about
  0.1-0.5 s later than with the base engine alone (the time the chain takes: 0.2-0.47 s for a 5 s
  Sam line, 0.08-0.17 s on TruVoice at 11025 Hz). A chain holds at most 16 styles.

### 3.5 Events for the effect chain

`fx_chain_event(ch, type, pos, utf8)` gets, before the sample at `pos` is processed:
`mark` (0) for every engine audio bookmark (MS: one per phone and silence; TruVoice: per synthesis
chunk; TTS3000: per event) and `text` (1) with the text of each `TextData`. Positions count input
samples since the chain was created, flushed or reset (fxdsp.h). Word, phone and syllable labels
exist only in the engine's notifications, which fire when the audio *plays*, after it was
processed, so they are not given to the chain: event-driven effects (sing, boing, and the
classic styles of deranged, hysterical, crying) use their internal clock in Fantasia X, unlike
offline renders. Whole-utterance chains get the text of their own utterance: `TextData` queues each
text (FIFO, at most 64; removed again when the base engine refuses the call; cleared by
`AudioReset` and `Flush`), and `UnClaim` takes the oldest one. [C for the mechanism; the effect
behaviour is D1's.]

### 3.7 Wave Synth modes [C]

A Wave Synth mode speaks each utterance of its reader with the Wave Synth (`docs/WAVESYNTH.md`):
`tools/fantasiax/fxdsp/ws_*.c` (wsdsp.h), a C port of `voiceforge/wavesynth/engine.py`, and
`tools/fantasiax/wshook.cpp`.

* **The reader's phones.** At `Select` of a Wave Synth mode, Fantasia X puts a detour on
  `BackEnd::Segment` of the reader's `msttssyn.dll` (0x63681cb2 in 4.0.4.2512: TimeDateStamp
  0x369BD86F, SizeOfImage 0xD2000; any other build, or code another program changed, is left
  alone). It is patched in memory, never on disk, once per process. The detour copies every synthesis
  segment record (0x50 bytes: name, unit, duration, pitch and amplitude points; docs/formats/sapi4.md)
  and the number of samples it became, then runs the engine's own code. The reader's PCM and timing
  are unchanged, also for other programs in the process. Records are kept per engine object
  (BackEnd), only while a Wave Synth mode is alive, with a cap per queue.
* **Which records belong to the utterance.** The mode is a whole-utterance chain (section 3.4). At
  `UnClaim` the proxy takes the run of records whose sample counts add up to the utterance's length
  exactly, and whose boundaries carry every bookmark the engine placed in it (one per phone and
  silence, plus `\Mrk\`). The sum alone is not enough: after `AudioReset` the engine finishes the
  stopped line in the background, and a run from its end into the next line can add up to the next
  line's length. Older records are dropped. Which queue belongs to which proxy is learned on its
  first utterance. `Flush` forgets the proxy's queue.
* **The sound.** `ws_render_segments(voice, records, counts, 22050, 22050)` speaks the run with the
  reader's timing; each held bookmark goes to `ws_map_pos(input position)`, so `Visual`,
  `WordPosition` and `BookMark` stay with the words. The PCM equals numpy's
  `voiceforge.wavesynth.native.live_render` of the same records (the vocoder within 2 LSB).
* **Pitch.** The central reads the reader's own pitch (`ITTSAttributesW::PitchGet`) when it is made.
  `PitchSet` through `ITTSAttributesW` or `ITTSAttributesA` (MS Agent's pitch for the character; slot 4
  of a delegate vtable) is forwarded and remembered, also when the reader refuses the value.
  `TextData` with `TTSDATAFLAG_TAGGED` follows `\Pit=N\` and `\Rst\` (TagPitch: a tag lasts into
  later texts; the line's pitch is the log-scale average over its spoken characters, to 1/1000 Hz)
  and queues the line's pitch over the reader's own with the text. At `UnClaim` the chain's pitch
  becomes the voice's pitch times that ratio, within 40..400 Hz (`ws_set_pitch`;
  `voiceforge.wavesynth.native.live_pitch` and `tag_pitch` are the Python twins).
* **When the phones are not known** (another build, no run that fits, the DLL built without the
  effect library), the utterance is the reader's own audio, and the log says why. Closing the
  proxy logs how many lines the Wave Synth spoke and how many fell back. The DLL's marker
  `FantasiaX-backends: builtin+fxdsp+wavesynth` tells VoiceForge it has the Wave Synth
  (`voiceforge.fantasiax.dll_info`).

### 3.6 Diagnostics

`%FANTASIAX_LOG%` = a file that gets one line per configuration load, mode skip, `Select`, chain
creation (back end, latency) and error; with `%FANTASIAX_TRACE%=1` also every bookmark and
`UnClaim` decision. Both are off by default. Nothing is written to the registry; the only registry
access is reading `HKCR\CLSID\{base}\InprocServer32`.

---------------------------------------------------------------------------------------------------

## 4. How SAPI 4 programs and MS Agent find and use a TTS engine

### 4.1 speech.dll's TTS enumerator (`CLSID_TTSEnumerator`, speech.dll 4.0) [D, behaviour C]

Construction (0x635747a4):

1. `RegOpenKeyExA(HKLM, "Software\Voice\TextToSpeech\Engine", KEY_READ)`, in the 32-bit view
   (`WOW6432Node` on 64-bit Windows);
2. for each value (`RegEnumValueA`): REG_SZ, name at most 0x80 bytes, data = an engine CLSID
   string (`CLSIDFromString`). The value names are free (`MSTTSSyn`, `TruVoiceAmEnglish`,
   `L&H TTS3000`, ...);
3. `RegOpenKeyExA(EngineKey, "<clsid>", KEY_ALL_ACCESS)`. Only if that succeeds is the engine's
   **mode cache** used (0x635758b1): when `Dirty` is non-zero or missing it creates the engine
   (`CoCreateInstance(clsid, CLSCTX_ALL, IID_ITTSEnumW)`), calls `Next(1)` to the end and writes
   `Mode%d` (REG_BINARY 0xAF0 bytes), `Count` and `Dirty = 0`; otherwise it serves the cached
   records without creating the engine;
4. engines without an open cache key (0x63574991) are created **every time**:
   `CoCreateInstance(clsid, CLSCTX_ALL, IID_ITTSEnumW)`, then `QueryInterface(ITTSFindW)`
   (optional). An engine that cannot be created is dropped from the list.

Consequences:

* TruVoice, TTS3000 and AT&T have no cache key on this machine: they are always asked live. The
  `KEY_ALL_ACCESS` open also fails for a process without administrator rights (ACCESS_DENIED), so
  such processes enumerate even msttssyn live [D], unless UAC registry virtualisation gives a
  legacy 32-bit process a virtualised handle [H].
* **Fantasia X registers no cache key**: speech.dll creates it each time and it reads
  FantasiaX.json each time. A cache key with `Dirty = 0` would freeze the mode list; the install
  script removes one if an older install left it.
* speech.dll asks engines only for `ITTSEnumW` and `ITTSFindW`; its ANSI enumerator converts
  (0x63575080 is its own `ITTSEnumA::Clone`).

The routing of `Select` through speech.dll to Fantasia X was run live without registering anything
(`fxprobe agentsim`, section 6): the class object was registered for the probe process only
(`CoRegisterClassObject`) and speech.dll's `RegEnumValueA` import was hooked in that process to list
only the probed engine (a read-only view; nothing written). [C]

### 4.2 MS Agent 2.0 (`AgentSvr.exe` 2.0, 274 497 bytes, 1998-10-02, not packed) [D, path C]

SAPI 4 interfaces referenced: `CLSID_TTSEnumerator`, `CLSID_MMAudioDest`, `ITTSEnumW`,
`ITTSFindW`, `ITTSCentralW`, **`ITTSAttributesA`**, `ITTSNotifySinkW`, `ITTSBufNotifySink`,
`IAudio`, `IAudioDest`, `IAudioDestNotifySink`, `IAudioMultiMediaDevice`.

Loading a character's voice (0x41526e):

1. audio: `CoCreateInstance(CLSID_MMAudioDest, CLSCTX_INPROC_SERVER, IAudioMultiMediaDevice)`
   and `DeviceNumSet(WAVE_MAPPER)` (0x4117a0, 0x412c7b): the sound card;
2. **with a TTSModeID** (the .acs voice setting or `Character.TTSModeID`):
   * modes `{1B6BF831-9299-101B-8A19-265D428C60xx}` (xx ≤ 9) go to the engine
     `{1B6BF831-…-60FF}` directly (0x41a341; not registered on this machine);
   * all others: `CoCreateInstance(CLSID_TTSEnumerator, CLSCTX_INPROC_SERVER, ITTSEnumW)` and
     0x412395, a `Next(1)` loop until `gModeID` matches (not found: 0x80042013). **So a Fantasia X
     mode is usable by MS Agent exactly when speech.dll's enumerator lists it, i.e. when the engine
     is registered (section 4.3)**;
3. **without a TTSModeID**: the default engine/mode of Agent's settings (fallback TruVoice
   `{CA141FD0-…-FF}`), else every mode of `CLSID_TTSEnumerator` (skipping engines
   `{1B6BF830-9299-101B-8A19-265D428C60FF}` and `{2A46E4C0-4EDA-101B-931A-00AA0047BA4F}`) with
   the character's language (exact LANGID first, else the primary language), then
   `ITTSFindW::Find` with language (rank 4), gender (3), age (2) and style (1). Fantasia X modes are
   never PREFERRED and carry their own style, so such a character keeps the original voice;
4. `ITTSEnumW::Select(gModeID, &central, MMAudioDest)` (0x41550c);
5. `central->QueryInterface(ITTSAttributesA)` (0x41552f). **A failure here makes Agent give up
   the voice**; Fantasia X forwards it (section 3.3);
6. `Register(sink, IID_ITTSNotifySinkW)` (0x41556e; `Visual` drives the mouth);
7. `SpeedSet` / `PitchSet` through `ITTSAttributesA` with the character's speed and pitch
   (0x4155da, 0x4155f7);
8. each `Speak`: `TextData(CHARSET_TEXT, TTSDATAFLAG_TAGGED, text, sink, IID_ITTSBufNotifySink)`
   (0x415205); Stop: `AudioReset`.

### 4.3 What the install registers (scripts from `voiceforge.fantasiax`, never run by VoiceForge)

32-bit registry view (`HKLM\SOFTWARE\WOW6432Node` on 64-bit Windows):

| Key | Value | Data |
|---|---|---|
| `Classes\CLSID\{813483B3-15BB-4B55-8875-EC61C5BBED83}` | (Default) | `VoiceForge Fantasia X Text to Speech Engine` |
| `…\InprocServer32` | (Default) | `<target>\FantasiaX.dll` (default target `%ProgramFiles(x86)%\VoiceForge\FantasiaX`) |
| `…\InprocServer32` | `ThreadingModel` | `Apartment` (as msttssyn, TruVoice and TTS3000) |
| `Voice\TextToSpeech\Engine` | `VoiceForgeFantasiaX` | `{813483B3-15BB-4B55-8875-EC61C5BBED83}` |
| `Voice\TextToSpeech\Engine\{813483B3-…}` | | removed if present (no mode cache) |

plus `FantasiaX.dll` (SHA-256 checked) and `FantasiaX.json` in the target folder and the install
record `%ProgramData%\VoiceForge\installed\fantasiax.json`. The original engines are never touched.

**Syllable kits.** Each mode with an emotion style gets its kit (the mode's own `kit`, else the one
VoiceForge rendered for its base voice) copied to `<target>\kits\` (SHA-256 checked, listed in the
record's `files`; modes on the same voice share one file) and named `kits\<file>` in the installed
`FantasiaX.json`. `write_scripts` renders missing kits first; a plan made while a kit is missing
warns, and that mode then uses the line's own vowels. Kits are not engine files: the crash check
skips them. The uninstall deletes them with the `kits` folder.

**Private base engines (`base.dll`).** Every SAPI 4 client on the machine, elevated ones included,
loads `base.dll` through Fantasia X, so the install does not leave it in a folder users can change:

* a `base.dll` outside `%SystemRoot%` and the Program Files folders (`kind` `truvoice` or
  `msttssyn`) is copied to `<target>\bases\<16 hex>\` (the first 16 hex digits of a SHA-256 over
  the file names and hashes, so equal sets share a folder). A private `msttssyn.dll` brings the
  `*.vce` and `*.cfg` files of its folder, because it scans its own folder. Every copy is
  `Assert-Sha256` checked before and after copying and listed in the install record's `files`;
* the installed `FantasiaX.json` names the copies (absolute paths); the user's working file is not
  changed;
* a `base.dll` already inside `%SystemRoot%`, a Program Files folder or the target folder is used
  in place; the script checks its SHA-256 (step `verify`);
* `kind` `clsid` with a `base.dll` outside those folders is a plan error: the files such an engine
  needs next to it are unknown.

**Crash tier (ROADMAP D.3).** `plan_install` reads every base file it copies or verifies with
`voiceforge.install.crash_findings` (the modes of a TruVoice engine copy, the `.vce`/`.cfg` of an
msttssyn copy, the speaker presets of an L&H voice DLL). Findings are a plan error unless
`confirm_crash=2`; then they are a warning and `plan.confirm_crash` is 2. Every script writer
(`FantasiaXPlan.write_script`, `fantasiax.write_install_script`, `install.write_install_script`)
reads the files again, so clearing `plan.errors` does not get past the check. The CLI flag is
`--confirm-crash 2`. Previews and WAV renders are not gated.

**Uninstall order.** The script first opens every file it will delete (`FantasiaX.dll`,
`FantasiaX.json`, the recorded copies and everything under `bases` and `kits`) for writing with no sharing; a
DLL some process has mapped fails that test, and the script stops before changing anything. Then
it deletes the files, `bases` and `kits`, then the engine value (and reports it only when it existed),
both keys and the record, and finally removes the target folder, a parent named `VoiceForge` and
the record folder (and its `VoiceForge` parent) when they are empty. Files the record lists outside
the target folder are never deleted.

---------------------------------------------------------------------------------------------------

## 5. Base engine notes that matter for a wrapper [C]

* The engines take the audio object in `Select` and call `WaveFormatSet` (MS, TruVoice) or
  `WaveFormatGet` then `WaveFormatSet` (TTS3000) before any audio, so the chain is created with
  the right sample rate (22050 Hz MS, 11025 Hz L&H).
* MS and TTS3000 read `IAudio::PosnGet` inside the bookmark notification (exact positions);
  TruVoice reads `TotalGet` (bytes written so far: timing-dependent even without Fantasia X).
* TTS3000 calls `IAudio::Flush` right after `Claim` at the start of each utterance.
* The MS back end keeps its state (noise position, filter memory) across `AudioReset`: the next
  utterance depends on where the reset landed, with or without Fantasia X.

---------------------------------------------------------------------------------------------------

## 6. Verification (2026-12-01, this machine)

Harnesses: `build_tmp/X1-fantasiax/compare.py`, `lifecycle.py`, `agentsim.py` (development scratch,
not shipped) and `tests/test_fantasiax.py` (shipped; the engine part skips without the engines).
Text with `\Mrk \Pit \Pau \Spd \Vol` tags.

| Check | Result |
|---|---|
| (a) loads with `sapi4render --engine-dll FantasiaX.dll --engine-clsid {813483B3-…}`, no registry | 24 modes over MS (Sam, Mary, Mike), TruVoice (Male 1, Female 1), TTS3000 (British Male via CoCreateInstance) [C] |
| (b) PCM, empty chain, `passthrough`, `latency_test` 777 samples | byte-identical to the base engine for all 18 pass-through modes; `gain -6.0206 dB` equals the expected rounding exactly [C] |
| (c) notifications | MS: every Visual/WordPosition/BookMark/AudioStart/TextData event identical in order, position and qTimeStamp. TruVoice, TTS3000: every event raised inside a bookmark delivery at the identical position (their `qTimeStamp`, TTS3000 mouth shapes and the position of AudioStart/TextDataStarted vary between two runs of the base engine itself, so those are compared by type and data only) [C] |
| (d) API pitch/speed/volume (x1.25 / x0.8 / x0.5), tags | identical PCM, events and attribute read-backs; `attrs` ranges and `Phoneme()` (TruVoice) identical [C] |
| real-time destination (speech.dll AudioDestFile) | MS: identical PCM and qTimeStamps; TruVoice identical PCM. TTS3000 with this sink differs between two base-only runs (72-162 samples), so not comparable [C] |
| one central, three utterances, `latency_test` | identical PCM and events per utterance (MS ×3, TruVoice ×2) [C] |
| `AudioReset` mid-speech, then a new utterance | completes every time; identical next utterance when the reset landed at the same place [C] |
| enumerator semantics | `Next(1, buf, NULL)`, `Next(3)`, `Skip`, `Clone`, `Find`, `ModeGet`, QI identity; QI results equal the base's, incl. the ANSI interfaces [C] |
| MS Agent's path through speech.dll (`fxprobe agentsim`, section 4.1) | speech.dll lists and selects Fantasia X; `ITTSAttributesA` SpeedSet/PitchSet S_OK; custom sink: PCM and events identical to the base on the same path (Sam, TruVoice) [C] |
| same, through the sound card (MMAudioDest, as Agent) | completes; all 52 / 44 events delivered; Visual events at the same wall-clock times as the base (within the 16 ms tick); qTimeStamp differences up to 2092 B vs 1876 B between two base-only runs [C] |
| **phase 2: fxdsp effects live** (`build_tmp/X1-fantasiax/phase2.py`; vibrato, pitch +5, chorus, telephone, echo, bitcrush, ring_mod and the presets Robot monotone in A, Chipmunk chorus, Deranged, Funeral singer, on Sam and TruVoice Male 1) | every render has the dry length; all 45 (Sam) / 36 (TruVoice) Visual, WordPosition and BookMark events at the dry engine's exact positions with chain latencies of 1563 (Sam) and 781 (TruVoice) samples; the audio equals `voiceforge.fx.apply()` of the dry render sample for sample, except Robot monotone in A (9 of 101 069 samples differ by 1 on Sam, 2 of 54 670 by up to 128 on TruVoice: C/numpy parity of that effect, reported to D1) [C] |
| **FantasiaX 1.1.0 / fxdsp 1.1.0** (fractional pitch marks, time-weighted nearest octave, exact tracker sums; `tools/fantasiax/test/fx_matrix.py` + a starter-set run with the bundled `FantasiaX.json` read through `FANTASIAX_CONFIG`) | fx_matrix: 200/200 renders ok, 180 of 184 effect renders sample-exact, the other 4 are Robot monotone in A near-ties of the 32-bit CRT (3 to 9 samples of 1 LSB; TruVoice 2 samples of 128), all events at their dry positions. Starter set: 20 voices x 5 sentences (4 start with Ch/Sh/S), 100 live renders within the live tolerance (`voiceforge.fantasiax.live_parity_problem`: at most 0.1 % of samples, by 1 LSB or one bitcrush step; worst 0.031 %), events identical; 'Sam (Fantasia X: Robot monotone in A)' says 'Check the settings first.' on A2 (110 Hz; 1.0.0: 428 Hz) [C] |
| phase 2, one central, three utterances, vibrato | each utterance equals `fx.apply()` of the dry utterance from a fresh chain (the chain is flushed at every `UnClaim`); all events identical to the dry engine [C] |
| **FantasiaX 1.2.0: whole-utterance mode** (2026-12-06; the 12 emotion styles, `tests/test_fantasiax.py` `test_emotion_styles_live_on_*` and `test_utterances_on_one_central`, plus scratch runs through `fxprobe`) | Sam (22050 Hz) and TruVoice Male 1 (11025 Hz), each style with the voice's own kit: the PCM equals `fx.apply_ex()` of the dry line with the same kit within the live tolerance, and every Visual, WordPosition and BookMark lands at `map_pos` of its dry position. One central, three utterances with different texts: each utterance gets its own text; an `AudioReset` in the middle of the first leaves the next two exact. MS Agent's path (`fxprobe agentsim`): custom sink identical to `apply_ex` of the base on the same path; through the sound card (MMAudioDest) no stall, all events delivered, first sound about 0.16 s after `TextData` for a short line [C] |
| **FantasiaX 1.3.0: Wave Synth modes** (2026-12-13; `tests/test_wavesynth_live.py`, `tools/fantasiax/test/wshook_test.exe`) | All 16 presets on Sam, four on Mary and Mike, MS Agent's path (`fxprobe agentsim`) at speeds 110/170/240 and pitches 70/150, and one central with several lines: the PCM equals numpy's `live_render` of the reader's own segments for the same text (vocoder: 3930 of 162656 samples by 1-2 LSB). Events at `ws_map_pos` of the reader's. `AudioReset` 0, 15, 60 and 200 ms into a long first line (44 timed runs during development): every later line is still the Wave Synth's, none falls back. Pitch tags across seven lines and `PitchSet` values the reader refuses: as `tag_pitch`/`live_pitch` say. The segment matching on synthetic queues, without an engine: 25 checks [C] |
| build without the library | `build.cmd` falls back to a build without fxdsp (with a warning) if the library does not compile; checked with a broken and a stub library in a scratch copy [C] |

Not verified here: the real MS Agent server with Fantasia X installed (that needs the
administrator install, which VoiceForge never performs; `fxprobe agentsim` replays its calls
through speech.dll instead).

---------------------------------------------------------------------------------------------------

## 7. Limitations

* Word/phone/syllable events reach the chain only as unlabeled `mark` events (section 3.5).
* Wave Synth modes need `msttssyn.dll` 4.0.4.2512; with any other build they speak with the reader's
  own voice. Only one copy of msttssyn.dll per process is patched.
* An effect chain on an engine whose format is not 16-bit mono PCM is bypassed (none of the
  original engines produces another format).
* A mode is hidden when its base engine is not installed; re-enumerating (restarting the client)
  picks up FantasiaX.json changes.
* A `base.dll` used in place because it lies in a Windows or Program Files folder is trusted to be
  admin-only; a folder there whose permissions were loosened by another program is not detected.
  Files whose extension is not exactly `.vce`/`.cfg` are not copied with a private msttssyn.dll,
  although its `*.vce` scan also matches 8.3 short names (keep such folders clean, ms-header.md 6.2).
* speech.dll writes registry values only into an engine's cache key, and Fantasia X has none, so
  neither a client nor UAC registry virtualisation (which stores what a legacy process writes) can
  keep a stale copy of Fantasia X's mode list [D].
