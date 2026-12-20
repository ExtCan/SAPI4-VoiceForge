# VoiceForge: architecture and build contract

VoiceForge decompiles the 1999 text-to-speech voices in the MS Agent Beginner Pack and lets people
create their own. It can:

* make new Microsoft SAPI 4 voices (`.vce` / `.cfg`) that the original `msttssyn.dll` loads, which
  means MS Agent can use them;
* make modified Lernout & Hauspie TTS3000 voice DLLs.

This file is the contract between the modules. Every builder reads it, implements its own modules,
and does not edit files it does not own.

## 0. Ground truth (already verified; see `../Decompiled/notes/*.md`)

| Area | State | Spec | Research prototype (port from here) |
|---|---|---|---|
| Installers / CAB / LZX | done, byte-exact on all 20 installers | `notes/package-inventory.md` | `voiceforge/installers.py`, `voiceforge/cab.py` (final) |
| OLE compound file read + write | done, Windows `StgOpenStorage` accepts our files | `notes/ms-header.md` | `research/cfb.py`, `research/ms_header/cfbwriter.py` |
| MS `Inventory` | byte-exact round trip; DLL decodes our units identically | `notes/ms-inventory.md` | `research/ms_inventory/inventory.py` |
| MS `PhoneFile` / `TreeImage` / `Senone` / `AltUnits` | byte-exact round trip; real engine loads our trees | `notes/ms-cart.md` | `research/ms_cart/cart.py` |
| MS `VcHeader` / `.cfg` `CFGn` / `Cdb`, voice discovery | byte-exact; real engine lists and plays our headers and variants | `notes/ms-header.md` | `research/ms_header/header.py` |
| MS synthesis back end | bit-exact against DLL routines and real SAPI output | `notes/ms-dsp.md` | `research/ms_dsp/synth.py`, `srfft.py` |
| SAPI 4 oracle (`sapi4render.exe`) | renders every installed voice; loads an unregistered `.vce` via `--voice-file` | `notes/sapi4-oracle.md` | `tools/sapi4render/*` (final location) |
| L&H TTS3000 voice DLLs | segment DB decode/encode bit-exact (26,711 segments, 18 DLLs); presets/tables located; single-segment repack renders in the real DLL | `notes/lh-truvoice.md` | `research/lh_truvoice/truvoice.py`, `harness/vfharness.c` |

Known gaps the build has to close or work around:

1. MS front end: text → phones and the F0/duration targets are engine code that has not been
   decompiled. The exact path is to use the original engine (`sapi4render --voice-file`). The
   offline path uses our own front end (§3.5).
2. Encoder quality (waveform → units) is at prototype level, 5-14 dB SNR (§3.7).
3. A whole-voice L&H repack needs PE section growth plus relocation and index rewrites (§4).
4. Nothing has yet been run end to end as a new `.vce` built entirely by our writers.
   `sapi4render --voice-file` with the real engine is the acceptance test.

## 1. Layout

```
VoiceForge/
  voiceforge/                 Python package. Python >= 3.9; numpy is the ONLY third-party dependency.
    __init__.py               version, convenience imports
    __main__.py               `python -m voiceforge ...` -> cli.main()
    cli.py                    command line (owner: B6)
    paths.py                  locating the pack, extracted files, engine DLLs, tools (owner: B5)
    installers.py, cab.py     DONE (unpack installers, pure-Python LZX)
    cfb.py                    compound file reader + writer (owner: B1)
    wavio.py                  WAV read/write (PCM 8/16/24/32-bit, float32; mono/stereo->mono), resample (owner: B1)
    ms/                       Microsoft SAPI 4 voices
      __init__.py
      inventory.py            Inventory stream model, parse/serialize/validate, decode helpers (B1)
      cart.py                 PhoneFile, TreeImage, Senone, AltUnits, lookup, decision-list builder (B1)
      header.py               VcHeader, CFG variants + effects, Cdb, mode-info, enumeration model (B1)
      voice.py                MSVoice: the whole .vce (+ .cfg), load/save/validate/clone/project (B1)
      project.py              voice project folder format <-> MSVoice (B1)
      synth.py                bit-exact back end + CFG effects (B2)
      prosody.py              offline prosody: durations, F0 contour, amplitude -> Segments (B2)
      frontend.py             offline text -> phones (normalisation, lexicon, letter-to-sound) (B2)
      pipeline.py             speak(voice, text|phones) via 'engine' (exact) or 'python' path (B2)
      transform.py            parameter-domain voice design: formants, pitch, speed, timbre, effects (B3)
      encoder.py              waveform analysis -> units, unit replacement, codebook training, adaptation (B3)
      presets.py              ready-made VoiceDesign presets (B3)
    lh/                       L&H TTS3000 voice-font DLLs
      __init__.py
      pe.py                   PE image read + rebuild (add/grow a section, relocations, checksum) (B4)
      voicefont.py            VoiceFont: locate tables, decode/encode segments, presets, save patched DLL (B4)
      transform.py            formant warp / timbre / prosody-personality edits on a VoiceFont (B4)
      synth.py                approximate numpy preview synthesiser (B4)
    engines/                  bridges to the ORIGINAL engines (Windows)
      __init__.py
      sapi4.py                wrapper for tools/sapi4render/sapi4render.exe (B5)
      lhharness.py            wrapper for tools/vfharness/vfharness.exe (B5)
    install.py                install/uninstall custom voices for real SAPI 4 / MS Agent clients (B5)
    studio/                   local web app (B6)
      __init__.py, server.py  stdlib http.server JSON API + static files
      static/index.html, app.js, style.css (no CDN, works offline)
  tools/
    sapi4render/              32-bit oracle and renderer (C++, MSVC). B5 extends it.
    vfharness/                32-bit L&H voice-DLL harness (moved from research by B5)
  tests/                      unittest suites, each owned by its module's builder (test_<module>.py)
  docs/                       USER_GUIDE.md, TUTORIAL.md, FORMATS.md (B6 integrates; builders supply sections)
  research/                   prototypes (kept for reference; the package must NOT import from research/)
  README.md                   (B6)
```

Conventions:
* No imports from `research/`. Port and clean the code; keep the verified algorithms bit-for-bit
  (same constants, same float32 rounding points).
* No third-party packages besides numpy. GUI = stdlib `http.server` plus vanilla JS.
* All paths are `str` or `os.PathLike`. Never hard-code `G:\...`. Use `voiceforge.paths`.
* Errors: raise `voiceforge.errors.VoiceForgeError` subclasses (B1 creates `voiceforge/errors.py`
  with `VoiceForgeError`, `FormatError`, `ValidationError`, `EngineError`).
* Each module gets `tests/test_<name>.py` (unittest). Tests that need the pack locate it through
  `voiceforge.paths` and `skipTest` when it is missing. Tests that need the 32-bit engines `skipTest`
  when not on Windows.
* Logging: `logging.getLogger('voiceforge.<module>')`. No prints in library code.
* Safety: library code never writes the registry or system folders, except `install.py` when the
  user explicitly runs an install command. Tests never install.

## 2. `voiceforge.paths` (B5) — used by everyone

```python
PACKAGE_DIR, VOICEFORGE_DIR            # .../VoiceForge/voiceforge, .../VoiceForge
def pack_root() -> str | None          # folder holding 'MS Voices', 'Character Voices ...' (env VOICEFORGE_PACK overrides;
                                        # default: parent of VoiceForge/ if it contains 'MS Voices')
def extracted_root(create=False) -> str # <pack>/Decompiled/extracted (env VOICEFORGE_EXTRACTED); unpacks on demand when create=True
def stock_ms_voice(name) -> str         # 'sam'|'mary'|'mike' (aliases 'female','male') -> path to .vce (extracted or installed copy)
def stock_ms_cfg(name) -> str | None
def msttssyn_dll(prefer='installed'|'extracted') -> str | None
def installed_ms_engine_dir() -> str | None   # from HKCR\WOW6432Node\CLSID\{E0725551-286F-11D0-8E73-00A0C9083363}\InprocServer32 (read-only)
def lh_voice_dlls() -> dict[str, dict]  # {'eng': {'male': path, 'female': path, 'lang': 'British English'}, ...}
def tool_exe(name) -> str | None        # 'sapi4render' | 'vfharness' (builds with MSVC if missing and buildable)
def work_dir() -> str                    # per-user scratch (%LOCALAPPDATA%/VoiceForge or ~/.cache/voiceforge)
```

## 3. Microsoft voices

### 3.1 `voiceforge.cfb` (B1)
```python
class CompoundFile:                         # reader
    @classmethod
    def open(cls, src: str | bytes) -> 'CompoundFile'
    def names(self) -> list[str]            # top-level stream names, e.g. ['VcHeader','PhoneFile',...]
    def read(self, name: str) -> bytes
    def streams(self) -> dict[str, bytes]   # ordered as in the directory walk
def write_compound(streams: dict[str, bytes], path: str | None = None, root_clsid: bytes = b'\0'*16) -> bytes
```
The writer is the verified cfbwriter (v3, 512-byte sectors, mini stream, valid red-black directory).

### 3.2 `voiceforge.ms.inventory` (B1)
Port `research/ms_inventory/inventory.py` keeping its data model (`Codebook(data)`, `Unit(index, period,
lsf_idx, gain, exc, extra)`, `Inventory(sample_rate, lpc_order, fft_size, fft_log2, lsf_cb, exc_cb_a,
exc_cb_b, units)`), plus `parse(bytes) -> Inventory`, `serialize(inv) -> bytes`, `validate(inv) -> list[str]`,
`unit_lsf`, `unit_lpc`, `lsf_to_lpc`, `lpc_to_lsf`, `lpc_analysis`, `noise_table`, `halfcomplex_irfft`,
`unit_excitation`, `quantize_lsf`, `encode_voiced_frame`, `make_unit`, `kmeans`, `train_lsf_codebooks`,
`train_exc_codebooks`, `summary`, `unit_track`, `to_npz`, `from_npz`. Fold in the reviewer constraints:
* `validate()` must enforce unit count <= 32767 (signed int16 index);
* LSFs must lie strictly inside (0, 0.5), with a warning when spacing is < 1e-3;
* unvoiced length < sample_rate;
* offsets are cumulative (offset[N] is the start of the last unit);
* index 0 is empty.

### 3.3 `voiceforge.ms.cart` (B1)
Port `research/ms_cart/cart.py`: `PhoneFile`, `SenoneRecord`, `SenoneTable`, `TreeImage`
(+`Node`,`Tree`,`FeatureSet`), `AltUnits`; `lookup`, `unit_id(pf, tree, phone, left, right, wp)`,
segmenting helpers, `build_decision_list_tree`, `build_senones`, JSON dump/compile.
Reviewer corrections:
* every phone the front end can emit, other than exactly `SIL`, needs ≥1 leaf and a Senone record. A
  tree-less non-SIL phone crashes the engine, so `validate()` must flag it;
* nNodes/nShorts only need to be ≥ the real totals;
* AltUnits unit ids are 13-bit and > nUnits;
* writers must never use PhoneFile type -2.

### 3.4 `voiceforge.ms.header` (B1)
Port `research/ms_header/header.py`. VcHeader as a dict with the documented keys, parse/build;
CFG variants (`parse_cfg`, `build_cfg`, `make_cfg`, `validate_cfg`, effects encode/decode with names
`whisper`, `fir`, `iir`, `reverb`(preset 1..7), `monotone`, `taps`); Cdb parse/build; `build_modeinfo`;
`simulate_enumeration(directory)`.

### 3.5 `voiceforge.ms.voice` + `voiceforge.ms.project` (B1)
```python
class MSVoice:
    header: dict; phones: PhoneFile; trees: TreeImage; senones: SenoneTable; inventory: Inventory
    altunits: AltUnits | None; cdb: bytes; extra_streams: dict[str, bytes]
    cfg_header: dict | None; variants: list[dict]       # from the companion .cfg (may be empty)
    source_path: str | None
    # convenience properties (get/set, write through to header): name, guid (str '{...}'), gender ('male'/'female'),
    # age, speaker, style, base_pitch_hz, base_speed_wpm, preference, language_id, dialect
    @classmethod
    def load(cls, vce: str, cfg: str | None | bool = True) -> 'MSVoice'   # cfg=True -> look for same-stem .cfg
    @classmethod
    def stock(cls, name: str) -> 'MSVoice'                               # 'sam'|'mary'|'mike' via paths
    def streams(self) -> dict[str, bytes]           # serialised streams, original order and names
    def to_vce_bytes(self) -> bytes
    def to_cfg_bytes(self) -> bytes | None          # None when there are no variants
    def save(self, vce_path: str, cfg_path: str | None | bool = True) -> list[str]   # returns written paths
    def validate(self, strict=True) -> list[str]    # all cross-stream checks (units<->senones<->leaves, header vs inventory rate...)
    def clone(self, name: str | None = None, new_guid: bool = True) -> 'MSVoice'      # deep copy; variants get fresh GUIDs and rebased base GUID
    def phone_names(self) -> list[str]
    def unit_for(self, phone: str, left: str, right: str, wp: str = '') -> int
    def unit_label(self, unit_id: int) -> str       # e.g. 'AA1[12]'
    def describe(self) -> dict                      # JSON-able summary
```
Acceptance: for Sam, Mary and Mike, `MSVoice.load(x).streams()` equals the original streams
byte-for-byte, and `.save()` produces files the real engine enumerates and speaks with
(`engines.sapi4.render(..., voice_file=...)`). Coordinate with B5's `sapi4.py`. If it is not ready,
call `tools/sapi4render/sapi4render.exe render --voice-file ...` directly.

Project folder (`voiceforge.ms.project`): `save_project(voice, dir)` / `load_project(dir) -> MSVoice`.
The format must be human-editable and round-trip exactly:
```
<name>.vfvoice/
  voice.json        identity + header fields + provenance + format version
  phones.txt        PhoneFile text (CRLF preserved)
  trees.json        TreeImage JSON (compiles back byte-exactly)
  senones.csv       phone,index,dur_mean_ms,dur_sd,e1,e2 (one row per unit; gain column informative)
  inventory/        header.json, codebooks.npz, units.npz (all unit arrays), units.csv (index,label,frames,samples,voiced%)
  altunits.json     (if present)
  cdb.txt           Cdb verbatim
  variants.json     CFG variants (name, guid, chr tag, effects, overrides)
  extra/            any unknown streams, raw
```

### 3.6 Synthesis and speaking (B2)
`voiceforge.ms.synth`: a port of `research/ms_dsp/synth.py` plus `srfft.py`, with the same bit-exact
behaviour.
```python
class Segment: unit:int; dur:float (s); t:list[float] (fractions 0..1, <=5); f0:list[int] (Hz); amp:list[float]; name:str
class Synthesizer:
    def __init__(self, voice: MSVoice, variant: str | dict | None = None, out_rate: int = 22050, seed: int = 1)
    def render(self, segs: list[Segment]) -> np.ndarray     # float32 on the int16 scale (pre-clip)
    def render_pcm(self, segs) -> np.ndarray                # int16 after the engine's clip/round
def render_unit(voice, unit_id, natural=True) -> np.ndarray  # int16 at natural prosody
def to_pcm16(y) -> np.ndarray
```
`voiceforge.ms.smoothloop` (ROADMAP E.8): a long sound held as one smooth walk over the steadiest
frames of its unit instead of copies of the unit. `plan_walk(inv, unit, want, smoothness, seed)`
gives a `Walk` (cheap: periods, LSFs and gains only); `walk_cache(inv, unit_cache, walk)` builds it
as a virtual unit that `Synthesizer.add_unit(cache)` registers under an id from `VIRTUAL_BASE`. The
Speech editor's timeline (`Timeline.smoothness`) and the singer (`smoothness` parameter) use it.
`voiceforge.ms.frontend`: offline English text → phone sequence in the PhoneFile phone set, with
stress (`AA1`, `AH0`) and word-boundary records ('#'). Contents:
* normalisation: numbers, ordinals, currency, abbreviations, punctuation → phrase breaks;
* a compact built-in lexicon covering the most frequent ~3k words plus function words. Generate it
  from the engine phone sequences captured with the oracle on a word list, or hand-build it. No
  downloads;
* rule-based letter-to-sound fallback (NRL-style rules).

API: `text_to_phones(text) -> list[Word(phones: list[str], text: str, punct: str)]`.

`voiceforge.ms.prosody`: `plan(voice, words, rate=1.0, pitch=1.0, volume=1.0) -> list[Segment]`.
* units come from the CART lookup with word positions B/E/S/I and '#' boundaries;
* durations come from Senone dur_mean × rate factor, within the engine stretch limits (3x voiced, 2x
  unvoiced);
* F0 is a declination plus accent model anchored on `base_pitch_hz`, kept within [base/2, 2·base];
* amp = sqrt(exp(e1 - e2)) × volume.

Calibrate it against engine renders. B5's `sapi4render --dump-segments` gives the engine's exact
Segment list (unit, dur, t, f0, amp) per utterance. Use those dumps to fit duration and F0 rules
and report the fit quality.

`voiceforge.ms.pipeline`:
```python
def speak(voice: MSVoice | str, text: str | None = None, phones: list | None = None, engine='auto',
          rate=1.0, pitch=1.0, volume=1.0, variant=None) -> tuple[np.ndarray, int]   # (int16 pcm, sample rate)
```
* `'engine'` saves the voice to a temp folder and renders it with the original msttssyn.dll through
  `engines.sapi4`; this is exact;
* `'python'` uses frontend → prosody → Synthesizer;
* `'hybrid'` takes the engine's dumped Segment list for the text and renders it with *this* voice's
  data in Python; this is exact when the voice keeps the stock phone set and trees;
* `'auto'` picks engine > hybrid > python by availability.

### 3.7 Designing and encoding voices (B3)
`voiceforge.ms.transform`:
```python
@dataclass
class VoiceDesign:
    # identity (None = keep / auto)
    name: str|None=None; gender: str|None=None; age: int|None=None; speaker: str|None=None; style: str|None=None
    # pitch & tempo
    base_pitch_hz: float|None=None   # absolute, or
    pitch_scale: float=1.0           # multiply base pitch (engine scales the whole contour)
    period_scale: float|None=None    # also rescale stored pitch periods (needed beyond ~±1 octave; auto when None)
    speed_scale: float=1.0           # global duration scale via Senone dur_mean (and base_speed_wpm label)
    duration_scale_by_class: dict[str,float]=field(default_factory=dict)  # 'vowel','consonant','stop','fricative','nasal','liquid', or phone names
    # vocal tract / timbre (exact parameter-domain edits)
    formant_shift: float=1.0         # LSF frequency scaling (vocal tract length); >1 = smaller/younger
    formant_warp: list[tuple[float,float]]=field(default_factory=list)   # piecewise-linear Hz->Hz map (advanced)
    bandwidth_scale: float=1.0       # sharpen/soften formant peaks (LSF pair spacing)
    tilt_db_per_oct: float=0.0       # excitation spectral tilt (brighter/darker)
    excitation_eq: list[tuple[float,float]]=field(default_factory=list)  # (Hz, dB) points
    breathiness: float=0.0           # 0..1 aspiration/noise in voiced excitation (codebook-domain)
    roughness: float=0.0             # 0..1 period jitter / creak
    loudness_db: float=0.0
    # effects -> CFG variants (whisper / robot / reverb / telephone / monotone / custom FIR/IIR)
    variants: list[dict]=field(default_factory=list)
def apply_design(voice: MSVoice, design: VoiceDesign) -> MSVoice     # returns a NEW voice (clone, new GUID)
def design_from_dict(d) -> VoiceDesign; design_to_dict(d) -> dict
```
Edit the codebooks wherever that is mathematically exact. An element-wise monotone LSF warp applied
to every LSF codebook entry equals the warp of every frame. A per-bin gain on every set-A and set-B
excitation entry equals the gain on every voiced spectrum, because set B is additive. Re-quantise
(retrain codebooks) only when needed. Keep the engine constraints from §0 notes:
* LSFs stay in (0, 0.5) and increasing;
* periods stay within an octave of the target F0;
* the unit count does not change;
* durations stay within the stretch limits.

`voiceforge.ms.encoder`:
* `analyze(pcm, sr) -> Analysis` covers pitch marks / glottal closure instants, voicing, order-20
  LPC/LSF per period, and excitation spectra;
* `encode_unit(voice, pcm, sr, ...) -> Unit` uses a closed-loop (analysis-by-synthesis) excitation
  search and gain fit through 1/A(z). Target ≥ 15 dB segmental SNR on the original units' own
  resynthesis (the prototype is 5-14 dB);
* `replace_unit(voice, unit_id, pcm, sr) -> MSVoice`;
* `retrain_codebooks(voice, ...)`;
* `adapt_voice(voice, recordings: list[(pcm, sr, text)], strength=1.0) -> (MSVoice, report)` is
  "sounds like me" voice conversion. It aligns the user's recordings with the base voice's rendering
  of the same text (DTW on cepstra, and engine phone timings when available). It then estimates the
  F0 mean and range, the vocal-tract scale, the spectral tilt and a per-phone-class LSF mean mapping,
  and applies them (transform plus per-unit LSF shift). Optionally it replaces the units the user
  actually spoke with encoded user audio (`replace_units=True`).

`voiceforge.ms.presets`: `PRESETS: dict[str, VoiceDesign]` (at least child, giant, elder, robot,
whisper, radio/telephone, chipmunk, deep-narrator, alien, ghost) plus a human-readable description
of each.

## 4. L&H TTS3000 (B4)
`voiceforge.lh.voicefont.VoiceFont`:
* `load(dll_path)` gives `.lang`, `.gender`, `.codec` ('q'|'raw8'), `.segments` (dict id → Segment
  frames), `.segment_names`, `.speakers` (list of {rate, pitch}), `.voice_quality` (English
  OQ/tilt/jitter/...), `.pitch_table`, `.volume_table`, `.code_info`;
* `get_segment(id)` / `set_segment(id, frames)`;
* `save(path) -> path` writes a NEW DLL. It re-encodes changed segments, repacks the segment DB into a
  new or grown section, updates the SEG index, the frame-count table, the base relocations
  (chunk_va entries are relocated absolute VAs), SizeOfImage and the checksum. It preserves exports
  and ordinals, code_info and registration data.
* Acceptance: save() with no edits renders bit-identically to the original in vfharness. Edited
  segments render as their decoder predicts. A rebased load (different image base) still works.

`voiceforge.lh.transform`:
* `formant_shift(vf, factor)`: reflection → LPC → LSF warp → LPC → reflection, re-quantised to the
  codec;
* `set_speaker(vf, idx, rate=, pitch=)`;
* `set_voice_quality(vf, idx, **floats)`;
* `scale_pitch_table`, `breathiness`.
`voiceforge.lh.synth`: approximate preview of a frame list / phone string.
`export(vf, dir)`: JSON + NPZ + WAV previews.

## 5. Engines and install (B5)
* `tools/sapi4render`: add `--dump-segments FILE.json`. Hook the MS engine's per-segment request
  (driver 0x63681cb2 / record builder 0x636871a4, see `notes/ms-dsp.md` §Segment) and log every
  Segment {name, unit, dur, t[], f0[], amp[]} per utterance, plus the phone records. Make sure the
  `--engine-dll` / `--voice-file` path works WITHOUT the SAPI 4 runtime: the MS engine imports no
  speech.dll, and the custom sink needs none. Keep the registry guard on.
* `voiceforge.engines.sapi4`:
  * `available() -> bool`;
  * `list_modes() -> list[dict]`;
  * `render(text, out_wav=None, voice='Sam'|mode_guid|None, voice_file=None, voice_dir=None,
    engine_dll=None, pitch=None, speed=None, volume=None, tags=True, events=False,
    dump_segments=False) -> RenderResult(pcm, rate, events, segments)`;
  * `phone_timings(result)`.
* `voiceforge.engines.lhharness`: drive an (extracted or patched) L&H voice DLL directly. Needs
  phones + prosody input. Expose `render_units(dll, ...)` and whatever the harness supports.
* `voiceforge.install`:
  * `plan_install_ms(vce, cfg=None) -> InstallPlan`: target dir is the registered msttssyn.dll
    directory. Steps: copy files, set `HKLM\SOFTWARE\WOW6432Node\Voice\TextToSpeech\Engine\{E0725551-286F-11d0-8E73-00A0C9083363}\Dirty=1`,
    plus the GUID-conflict check and the ANSI path check;
  * `write_install_script(plan, path)` writes a PowerShell script with an elevation check;
  * `apply(plan)` runs only when the caller explicitly asks and the process is elevated;
  * `uninstall` and `list_custom_installed()`;
  * the same for L&H voice-DLL replacement, with backup and restore;
  * MS Agent usage notes (Character.TTSModeID = "{GUID}").

## 6. CLI, Studio, docs (B6)
Commands, each with `--help`:
* `voiceforge unpack [PACK] [-o DIR]`
* `voiceforge list` (stock + installed + project voices)
* `voiceforge info VOICE`
* `voiceforge decompile VOICE -o DIR [--wavs]` (MS voice → project; L&H DLL → JSON/NPZ/WAV)
* `voiceforge compile PROJECT -o OUT.vce`
* `voiceforge speak VOICE "text" -o out.wav [--engine auto|engine|python|hybrid] [--rate --pitch --variant]`
* `voiceforge design BASE -o new.vce [--preset P] [--formant-shift ...] [--pitch ...] ...` and `--design file.json`
* `voiceforge replace-unit`, `voiceforge adapt BASE --recordings DIR -o new.vce`
* `voiceforge validate FILE`, `voiceforge variants ...`
* `voiceforge install / uninstall` (writes the elevated script unless `--apply`)
* `voiceforge lh {info,decompile,design,build}`
* `voiceforge studio [--port]`

Studio (single-page app):
* library;
* designer with sliders, presets and A/B preview through engine or python;
* unit browser with waveform, spectrogram, LSF track and play;
* recorder (MediaRecorder → WAV upload) for replace-unit and adapt;
* variants/effects editor, identity editor;
* build/validate/export/install panel;
* L&H speaker and voice-quality editor.

Docs: README (what, quick start), docs/USER_GUIDE.md, docs/TUTORIAL.md ("make your first voice in 5
minutes", "make MS Agent speak with it"), and docs/FORMATS.md (index of the format specs, plus
curated copies in docs/formats/).

---

# Part 2: desktop program, character voices, TruVoice (contract for the second build)

The web Studio stays as a secondary option. The **desktop program** is now the main way to use
VoiceForge: a native Windows window opened by `VoiceForge.exe`, with a tooltip on every control and a
**Manual** tab. The L&H side becomes one streamlined **Character Voices** workflow covering both L&H
engines: TTS3000 (the pack's 9 languages) and TruVoice American English (`tv_enua.dll`, "Adult Male
#1-8 / Adult Female #1-2", the voices MS Agent's Genie, Merlin, Peedy and Robby use). TruVoice is
installed on this machine at `C:\Windows\lhsp\tv\tv_enua.dll`, with `tvenuax.dll`; it is not in the
pack.

## 7. Desktop program (`voiceforge/gui/`, owner G1 for the framework and MS panels, G2 for the Character Voices panel)

* Toolkit: **Tkinter + ttk** (Python stdlib; no new dependencies). Entry points: `python -m voiceforge gui`,
  `voiceforge gui`, and `VoiceForge.exe` (§7.3).
* Layout: a main window with a left navigation list (or ttk.Notebook) and these pages:
  * **Home**: start here: engines found, quick links, recent voices.
  * **Library**: stock, installed, project and L&H voices.
  * **Designer**: base voice, presets, a slider with tooltip for every VoiceDesign parameter, preview
    with A/B against the base voice, save or build.
  * **Units**: search, waveform, spectrogram, LSF tracks, play, replace from a file or the
    microphone.
  * **Adapt**: record or load prompts with transcripts, strength, run, preview.
  * **Variants & Effects**, **Identity**, **Build & Install**.
  * **Character Voices**: L&H TTS3000 + TruVoice (§8, §9).
  * **Manual**: §7.2.
  * A status bar showing the engines and any running job.
* Every interactive widget has a tooltip (`gui/tooltip.py`: about 500 ms hover delay, wraps at
  about 60 characters, works on ttk widgets). A test walks the widget tree and fails if an interactive
  widget has no tooltip. Tooltips say what the control does, its range and units, and a tip
  ("1.2 = smaller/younger head").
* Long operations run in worker threads with a progress bar and a cancel button where possible. The Tk
  thread never blocks; results come back through `root.after` polling of a queue. Errors appear in a
  dialog with the one-line message, plus a "details" expander for the traceback.
* Audio: playback through `winsound` (write a temp WAV, `SND_FILENAME|SND_ASYNC`; stop =
  `PlaySound(None, 0)`). Recording through winmm `waveIn*` via ctypes (`gui/audio.py`) at 22050 Hz
  mono 16-bit, with a level meter. Both fail gracefully when there is no device.
* Look: ttk 'clam'-based themes, light and dark (toggle; dark default when Windows is in dark mode,
  read from HKCU AppsUseLightTheme). Readable fonts (Segoe UI), consistent padding, an icon.
* Undo-friendly: every edit works on a session copy; nothing is written until Save or Build. The window
  title shows unsaved changes.
* The GUI calls the library APIs (voiceforge.ms.*, voiceforge.lh.*, voiceforge.character,
  voiceforge.tv.*, engines, install). It never shells out to the CLI.

### 7.2 Manual
* Source: `voiceforge/gui/manual/*.md`, task-oriented ("How do I…"), one file per topic. The same
  files are copied into `docs/manual/`.
* In-app rendering: a Text widget with headings, bold, code, bullet lists, numbered steps and links
  between pages; a table of contents on the left; a search box; a "?" button on every page that opens
  the matching manual section.
* Topics (at least):
  * getting started;
  * the 5-minute first voice;
  * designing (every slider explained);
  * presets;
  * editing units and recording;
  * adapting a voice to your own;
  * variants and effects;
  * identity and GUIDs;
  * building and installing for MS Agent (TTSModeID, admin script, Double Agent);
  * character voices with TTS3000;
  * character voices with TruVoice;
  * using a character voice in MS Agent (.acs pitch/speed, Pit/Spd tags);
  * troubleshooting;
  * glossary (unit, senone, LSF, formant, CFG variant, mode GUID...).

### 7.3 `VoiceForge.exe` (owner G1)
`tools/launcher/` holds a small native Win32 program (C/C++, MSVC, GUI subsystem, icon and version
resources). It is built to `VoiceForge\VoiceForge.exe` and:
1. finds a Python ≥ 3.9 with numpy, in this order: env `VOICEFORGE_PYTHON`, a `VoiceForge.ini` next
   to the exe, `pyw.exe -3`, the registry (HKCU/HKLM `Software\Python\PythonCore\*\InstallPath`),
   PATH;
2. starts `pythonw -m voiceforge gui`, with cwd = the exe folder and `PYTHONPATH` = the exe folder;
3. shows a clear MessageBox when Python or numpy is missing.

A `build.cmd` rebuilds it. The icon (`voiceforge/gui/assets/voiceforge.ico`, multi-size) is generated
by a script with pillow or pure Python and is also used for the Tk window. No PyInstaller: it is not
installed, and downloading it needs the user's permission. Packaging a standalone build is a later,
optional step.

## 8. Character voices (owner L1: `voiceforge/character.py`, TTS3000 backend, CLI `voiceforge character ...`)

The goal is one streamlined flow for "make an MS Agent character voice":

1. pick an engine and a base voice;
2. adjust pitch, speed, vocal-tract size, breathiness, voice quality and effects;
3. type a line and preview it;
4. save it as a named character (`.vfchar` JSON);
5. build it: a patched voice DLL when the timbre changed, plus MS Agent settings;
6. install it (an admin script) or export the settings.

```python
@dataclass
class CharacterVoice:
    name: str
    engine: str                  # 'tts3000' | 'truvoice'
    voice: str                   # tts3000: 'eng/male' etc.; truvoice: 'Adult Male #1' .. 'Adult Female #2'
    pitch_semitones: float = 0.0 # relative to the base voice
    speed: float = 1.0           # factor
    formant_shift: float = 1.0   # vocal tract (>1 smaller), when the engine supports it
    breathiness: float = 0.0
    params: dict = field(default_factory=dict)   # engine-specific (speaker preset, voice quality, TruVoice speaker fields...)
    effect: str | None = None    # engine effect if any
    text_sample: str = ''
class Backend(Protocol):          # registered with character.register_backend(name, backend)
    name: str
    def available(self) -> dict: ...                      # {'ok': bool, 'why': str}
    def voices(self) -> list[dict]: ...                   # [{id, label, language, gender, default_pitch_hz, ...}]
    def parameters(self, voice: str) -> list[dict]: ...   # editable params: {key, label, min, max, default, unit, help}
    def preview(self, cv: CharacterVoice, text: str) -> tuple[np.ndarray, int]: ...
    def build(self, cv: CharacterVoice, out_dir: str) -> dict: ...   # {'files': [...], 'mode_guid': ..., 'agent': {...}, 'notes': [...]}
    def install_plan(self, cv: CharacterVoice, built: dict): ...     # voiceforge.install.InstallPlan
def backends() -> dict[str, Backend]
def agent_settings(cv, built=None) -> dict   # TTSModeID, Pitch/Speed for the .acs, a Pit/Spd tag prefix, VBScript/JScript snippet
def save_character(cv, path) / load_character(path)
```
TTS3000 backend (L1): text preview must work WITHOUT the registry or an installed TTS3000. Drive the
language core from the pack's extracted files (ENGCT160 TtsEg* + G2P + TPP + the voice DLL) in a
32-bit harness (extend `tools/vfharness`, or add `tools/lhtext`). Keep the SAPI overlay route as a
fallback. Pitch and speed map to vfTuneSpkr or the language core's controls. Formant, breathiness,
voice quality and speaker presets map to `voiceforge.lh.transform` and a patched DLL.
`voiceforge.lh` streamlining: consistent naming, presets for typical character voices (several per
language, e.g. "robot", "wizard", "kid", "parrot", "giant"), and clear errors.

## 9. TruVoice (owner T1: `voiceforge/tv/` + `voiceforge/tv/backend.py`, registering backend 'truvoice')
Reverse-engineer `tv_enua.dll`, which is installed but not in the pack:
* the speaker/mode definitions (the 10 modes, their parameter vectors);
* the synthesis method (formant or concatenative) and its data;
* how pitch and speed are controlled;
* how a patched copy can be loaded and rendered WITHOUT registry writes: sapi4render `--engine-dll`
  through DllGetClassObject, with the registry guard and any read overlay needed.

Then implement:
* reading and editing the speaker definitions;
* a patched DLL writer, including new or extra modes if feasible (fresh mode GUIDs);
* render(text, mode, pitch, speed, dll);
* the 'truvoice' Character backend.

The GUI and CLI use it through `voiceforge.character`. Spec in `Decompiled/notes/truvoice.md` and
`docs/formats/truvoice.md`. Never modify the installed `tv_enua.dll`; work on copies.

---

# Part 3: Round 3 (Fantasia X, effects, singing, performance tools, dictionaries, extreme mode, release)

The scope is in ROADMAP.md, sections A and D. The license is MIT. The public repo is
`https://github.com/ExtCan/SAPI4-VoiceForge`, with the VoiceForge folder as the repository root.
Nothing is pushed without the user's go-ahead.

## 10. Effects DSP: `voiceforge/fx/` (numpy reference) + `tools/fantasiax/fxdsp/` (C), owner D1
* One effect model, two implementations: numpy, used for offline renders, previews and non-Windows;
  and C99, used inside Fantasia X. The C version is streaming and has a fixed, reported latency.
  Parity tests feed the same input to both (the C library is also built as a 64-bit test DLL loaded
  with ctypes) and require them to match within a stated tolerance, with deterministic seeds.
* Every effect preserves length: output length equals input length; the C version adds only its
  constant latency. Each effect declares a `live` flag (works in Fantasia X) and its parameters as
  `{key,label,min,max,default,unit,help,extreme_min,extreme_max}`.
* Effects:
  * pitch_shift
  * vibrato (depth in cents, rate in Hz)
  * tremolo
  * autotune (key, scale, retune speed, amount; 100 % = hard)
  * monotone (note; flattens to that note)
  * chorus (voices, depth, rate, mix)
  * bitcrush (bits, target rate, mix)
  * ring_mod
  * shout (drive, brightness, pitch lift, compression)
  * hysterical (intensity, laugh rate)
  * crying (intensity, sob rate)
  * rasp (jitter, shimmer, noise)
  * whisperize
  * echo
  * reverb
  * eq/telephone/radio
  * underwater
  * sing (follow a melody: one note per syllable or word event)

  Pitch effects use a pitch tracker plus PSOLA. Events (word and phone timings from the engine) can
  steer event-driven effects such as sing, boing, deranged and hysterical bursts.
* Presets (`fx.PRESETS`), in the Mac-novelty style with generic names:
  * Laughing
  * Sheep
  * Underwater
  * Spring (boing)
  * Deranged
  * Alien trio
  * Ring-mod robot
  * Bell choir
  * Organ chant
  * Funeral singer
  * Victory singer
  * Cello song
  * Raspy old man
  * Whisper
  * Shouting
  * Crying
  * Hysterical
  * Autotune pop
  * Robot monotone in A
  * Chipmunk chorus
  * 8-bit

  The melodies used are public-domain tunes from `voiceforge.sing.melodies` (§13).
* API:
  * `EFFECTS: dict[str, EffectSpec]`
  * `PRESETS: dict[str, dict]`
  * `apply(pcm, sr, chain: list[dict], events: list[dict] | None = None, seed: int = 1) -> np.ndarray` (int16 in, int16 out)
  * `pitch_track(pcm, sr) -> (times, f0)`
  * `psola(pcm, sr, f0_in, ratio_or_target_curve) -> pcm`
  * `chain_to_json(chain)` / `chain_from_json(s)`. The C library takes the same JSON.
* C API (`fxdsp.h`): `fx_chain_create(int sr, const char *chain_json, unsigned seed)`,
  `fx_chain_latency`, `fx_chain_process(ch, const int16_t *in, int n, int16_t *out)`,
  `fx_chain_event(ch, int type, long long sample_pos, const char *utf8)`, `fx_chain_flush`,
  `fx_chain_destroy`.

## 11. Fantasia X: the live-effects SAPI 4 engine, owner X1
* `tools/fantasiax/`: a 32-bit C++ COM in-proc SAPI 4 TTS engine, `FantasiaX.dll`, with its own
  fresh CLSID. It reads `FantasiaX.json` next to the DLL: `{version, modes: [{mode_guid, name,
  gender, age, base: {kind: 'msttssyn'|'truvoice'|'clsid', dll?: path, clsid?: str, mode_guid:
  str}, chain: [...], description}]}`.
* For each mode it loads the underlying engine (by DLL path through DllGetClassObject, or by CLSID),
  selects the base mode, and gives it a proxy IAudio/IAudioDest. The proxy runs the fxdsp chain on
  the PCM and forwards it to the client's real audio destination. All notifications (ITTSNotifySink,
  ITTSBufNotifySink: word position, Visual/lip-sync, bookmarks, attribute changes) pass through. Audio
  BookMark positions are shifted by the chain latency, so lip-sync stays aligned. Pitch, speed and
  volume pass through to the base engine, and the attribute interfaces are forwarded.
* Works without the registry for testing: `sapi4render --engine-dll FantasiaX.dll`. Works for real
  clients (MS Agent) after an admin install, which registers the COM class and the TTS engine key
  and sets Dirty=1. The scripts come from `voiceforge.fantasiax`; they are never applied by us.
* `voiceforge/fantasiax.py`:
  * `FantasiaXConfig` (modes CRUD, validation, unique GUIDs, effect chains checked against `fx.EFFECTS`)
  * `load_config` / `save_config`
  * `dll_path()` (built or bundled)
  * `preview(config_or_mode, text, ...) -> (pcm, sr)` through sapi4render
  * `plan_install(config, target_dir=None) -> InstallPlan` / `write_install_script` / `plan_uninstall`
  * `agent_snippet(mode)`.

## 12. MS Agent lip-sync audio + Agent driver: `voiceforge/agent/`, owner A1
* Reverse-engineer how MS Agent plays audio with lip-sync: `Speak "text", "file.lwv"`, the LWV
  "linguistically enhanced wave" format, and what Agent reads from it (words, phonemes, mouth
  shapes). Use the installed `C:\Windows\msagent` (the server binaries may be packed) and test with
  real characters (`C:\Windows\msagent\chars\*.acs`). Running the installed MS Agent is fine. Its own
  per-user settings writes are normal Agent behaviour, but our code never writes the registry.
* `agent/lwv.py`: `write_lwv(path, pcm, sr, text, timeline)` with phones/words/mouth from engine
  events or our renders; `read_lwv`; validation.
* `tools/agentspeak/`: a 32-bit C++ helper that drives the Agent server over COM (load a character,
  show it, speak text with a given TTSModeID, speak an audio/LWV file, wait, screenshot-friendly
  delays). `agent/msagent.py` wraps it: `available()`, `characters()`,
  `speak(character, text=None, audio=None, tts_mode_guid=None, pitch=None, speed=None)`. This is
  also the "Test in MS Agent" feature.

## 13. Singing: `voiceforge/sing/`, owner S1
* `Melody` (tempo, key, notes: midi pitch, start/length in beats, optional syllable).
* `parse_midi(bytes)`, a pure-Python SMF reader (type 0/1, tempo map, choose a track or channel).
* `parse_notation("C4/4 D4/8 ...")`.
* `melodies.py`: a small library of PUBLIC-DOMAIN tunes as note data. Candidates: Chopin's funeral
  march theme, Elgar's Pomp and Circumstance trio theme, Grieg's Hall of the Mountain King, Dies Irae,
  Ode to Joy, Twinkle Twinkle, and a scale. Note data only, never lyrics.
* `assign_lyrics(melody, text, voice)`: syllabify with voiceforge.ms.frontend or the engine phones.
* `render(voice, melody, engine='auto') -> (pcm, sr, timeline)`:
  * MS voices: exact. It builds `synth.Segment`s per phone with the note's F0 and the syllable's
    duration split over its phones (vowel gets the sustain, within the engine stretch limits; longer
    notes are looped across units).
  * TruVoice / TTS3000: render each syllable, then fx.psola to the note pitch, plus time-stretch.
  * Wave Synth voices (`'wavesynth'` path, round 4): a Microsoft voice reads the words, the phones are
    placed on the notes and the Wave Synth renders the line with the notes as its pitch.
* The returned timeline feeds LWV export.

## 14. Performance tools: `voiceforge/perform/` + `voiceforge/ms/morph.py`, owner P1
* `ms/morph.py`:
  * `compatible(a, b)` holds when the TreeImage and PhoneFile are identical (Mary/Mike and voices
    designed from them).
  * `morph(a, b, t, name=None) -> MSVoice`: per unit, DTW-align the frames, interpolate LSFs (in the
    LSF domain), log-gains, periods and the excitation spectra, retrain the codebooks, and
    interpolate Senone durations and amplitudes.
  * Verified in the real engine at t = 0, 0.5 and 1 (F0 and formants in between).
* `perform/timeline.py`: `Timeline.from_text(voice, text)` (exact engine segments plus words, phones
  and F0/amp points); edits (`set_word_pitch`, `set_pitch_curve`, `stretch`, `insert_pause`,
  `set_emphasis`, `set_volume`); `render(timeline) -> (pcm, sr)` (hybrid, exact DSP); `to_tagged_text()`
  (closest SAPI-tag string for live use); `to_json` / `from_json`.
* `perform/transfer.py`: `from_recording(voice, pcm, sr, text) -> Timeline`, which applies the
  speaker's timing and intonation through DTW alignment with the engine render (prosody transfer).

## 15. Pronunciation dictionaries: `voiceforge/lexicon/`, owner L2
* Per engine:
  * MS: the user lexicon behind "MSTTSUSERLEXVER100", through the SAPI 4 `ILexPronounce` interface
    and/or the file format.
  * TruVoice: user dictionary / english.dic / Pronunciation Manager.
  * TTS3000: ttsdct32 user dictionary.
* Learn where each stores user words and how to add, list and remove them safely. Implement
  `engines()`, `list_words(engine)`, `add_word(engine, word, pron, ipa=False, pos=None)`,
  `remove_word`, `export_csv` / `import_csv`, and `test(engine, word)` (render it).
* Writes go only to the user's lexicon files or APIs, and only when the user asks. Tests use
  temporary or overridden locations where possible, otherwise back up and restore. L2 owns
  tools/sapi4render this round (adds `lex` subcommands; dev-name build swapped in at the end).

## 16. Extreme values mode: `voiceforge/limits.py`, owner E1
* `limits.py` is the central registry: each limit has `Range(rec_lo, rec_hi, lo, hi, ext_lo,
  ext_hi)` plus a crash predicate. `set_extreme(bool)` / `extreme()` is persisted in GUI settings.
* `tier(...)` returns `'ok' | 'outside-recommended' | 'extreme' | 'unstable' | 'crash'`.
* Validators accept `extreme=` (ms.transform.validate_design/apply_design, tv engine/backend params,
  lh transform/character, fx params).
* Crash-tier values are allowed for preview/export only. install.* plans refuse them unless
  `confirm_crash=2`.
* GUI support: `gui/widgets.py` (sliders widen, a red EXTREME badge per control) and `gui/app.py`
  (View menu toggle and status-bar badge). E1 owns only those two GUI files in the first workflow.

## 17. Adapt overhaul, owner A2 (`voiceforge/ms/encoder.py`, `ms/analysis.py`, new `ms/adapt_script.py`)
* Speed: vectorised codebook search, cached renders and analyses, multiprocessing, about 10×.
* Guided prompts: `make_script(voice, n)` picks prompts by unit coverage weighted by usage. It uses
  the exact unit list per prompt from the segment dump.
* Unit-level alignment, epoch detection (zero-frequency filtering), noise gate, and level/tilt
  matching at joins.
* A per-unit quality score with automatic fallback, a `blend` 0..1, and progress/cancel callbacks.
* Report: per-unit scores, plus the units that should be re-recorded.

## 18. GUI pages (second workflow) and release
* New pages:
  * Effects & Fantasia X
  * Sing
  * Speech editor (with prosody transfer, LWV export and "Speak in MS Agent")
  * Morph
  * Dictionary
* Also: an updated Adapt page, extreme mode wired into every page, manual topics, and CLI commands.
* Release: LICENSE (MIT, ExtCan), README with screenshots, CONTRIBUTING, CHANGELOG, `.gitignore`,
  GitHub Actions CI (fast tests on windows-latest), and `tools/make_release.py` building
  `dist/VoiceForge-<ver>-win.zip`.
* Legal: no Microsoft or L&H files, extracted data, renders of the original voices,
  engine-disassembly dumps, or engine-derived word-pronunciation tables in git. The lexicon is built
  locally on first run from the user's own engine.

## 19. The Wave Synth: `voiceforge/wavesynth/` (round 4, item 7)
VoiceForge's own voice engine, made of waveforms and noises: a toolbox with 16 presets. A Microsoft
voice reads the text, and the Wave Synth makes the sound. docs/WAVESYNTH.md has the details.
* **Modules:**
  * `line.py`: `PhoneLine`, the reader's phones, times, loudness, words and pitch curve. It is made
    from `perform.timeline.Timeline.from_text`, by hand (`from_phones`) or from JSON.
  * `phones.py`: formants and hiss per phone, from published measurements (Klatt 1980; Peterson and
    Barney 1952), not from engine data.
  * `score.py`: per-sample tracks (formants, bandwidths, voicing, aspiration, frication, pitch). The
    phones keep the line's times.
  * `dsp.py`: band-limited waves, noises, resonators, a state-variable filter, LFOs and the limiter.
  * `engine.py`: `render_settings(line, settings, seed)`. The vowels are made by formant filters,
    formant oscillators or a vocoder; then come the pitch tools, the filter, the effects and the
    finish (-18 dB RMS).
  * `voice.py`: the settings (`PARAMS`, in the units people think in), `validate`, `applies`,
    `to_engine`, the presets and the `.wsv` voice files.
* **Rules:**
  * numpy only;
  * every tool keeps the length and timing of the line (so LWV lip-sync and MS Agent stay right);
  * randomness comes from generators seeded by `seed`, so the output is repeatable;
  * the approved sound is kept sample for sample. Change it only with new listening samples.
* **Program:** `gui/pages/wavesynth.py`, a page in its own sidebar section, *Synth voices*. Its
  manual topic is `wave-synth`.
* **Command line:** `voiceforge wavesynth` (`wavesynth/__main__.py`).
* **Next:** a live SAPI 4 engine for MS Agent: a 32-bit DLL in C that lets `msttssyn` read the text,
  replaces the sound and keeps the timing, with an install script the user runs.

## 20. The FL Studio singer: `voiceforge/singer/` (round 4, item 6)
The singing behind the FL Studio plugin, an instrument on a piano-roll track: FL Studio sends the
notes, the lyrics are typed into the plugin, and each note sings the next syllable with any
VoiceForge voice. docs/SINGER.md has the details.
* **Split:** the plugin (a 64-bit VST3, C++, `tools/singer/`) only plays audio. It
  starts `python -m voiceforge.singer serve` and talks to it over standard input and output
  (`protocol.py`: framed JSON plus a binary payload). TruVoice and TTS3000 stay in their 32-bit
  helpers, as everywhere else in VoiceForge.
* **Modules:** `session.py` (the singing, note by note), `score.py` (the learned song, in ticks),
  `lyrics.py` (syllables for notes), `takes.py` (rendering notes through `voiceforge.sing`),
  `schedule.py` (what the plugin plays, and where new audio goes in), `worker.py` (a second process
  for learned phrases), `voices.py`, `server.py`, `client.py` (the plugin's side in Python, for
  tests) and `host.py` (a stand-in for FL Studio).
* **Rules:**
  * the plugin reports a lookahead (latency) to FL Studio; 'auto' measures what the voice needs;
  * the first time new notes play they are sung note by note; every note heard is learned, and a
    learned phrase is sung whole from the next time on;
  * the singer never waits in real time, and an export waits for every block (`ack`); an export's
    plan does not use measured render times, so it sings the same every time;
  * nothing slow runs in the singer's main loop besides the singing: the TruVoice and TTS3000 voices
    for the plugin's list are listed by a separate process;
  * the user's lyrics and learned notes are saved in the FL Studio project, never in the repo.
* **The plugin** (`tools/singer/`, its README): `plugin.cpp` (a `SingleComponentEffect`: the audio
  thread never locks, allocates or waits while FL Studio plays), `schedule.cpp` (the twin of
  `schedule.py`, compared sample for sample by `tests/test_singer_plugin.py`), `link.cpp` (the singer
  process, its writer and reader threads, numbered sessions), `pyfind.cpp` (VoiceForge's folder and
  Python, as the launcher finds them), `view.cpp` (the Win32 window). It is built with the VST3 SDK
  3.8.1 (MIT; never in the repo: `build.cmd` takes `VST3_SDK`); `test/hosttest.cpp` is a small host
  for the tests and samples, and Steinberg's validator checks it. `install.cmd` (run by the user as
  administrator) copies it into the VST3 folder and writes where VoiceForge is.
* **Program:** `gui/pages/flstudio.py`, the *FL Studio singer* page under *Perform*: the plugin's
  status (built, installed, the same file, which VoiceForge it starts), the install scripts (shown
  for the user to run; run by VoiceForge only when it runs as administrator), and a library tune sung
  through `host.py`. Its manual topic is `fl-studio-singer`.
