# Format specifications: index

VoiceForge rests on a set of reverse-engineered specifications. Two copies exist:

* **`docs/formats/*.md`** are the curated references that go with the package. They fold in later
  corrections, including the reviewer's notes and findings made while the modules were built, and
  they name the VoiceForge module and tests that implement each part. Read these first.
* **The original research notes** (`Decompiled/notes/*.md`, in the maintainers' working folder next
  to the repository) describe the evidence trail: harnesses, oracles, disassembly addresses and
  dumps. They are not published. Where a curated copy exists, it supersedes the note; corrections are
  marked **[review]**, **(corrected)** or **[new]** in the curated copy.

Other paths under `Decompiled/` (reference renders, listening demos, research output) and `build_tmp/`
(the builders' scratch scripts and logs) that the documents cite are in that working folder too and
are not published either ([LEGAL_AUDIT.md](LEGAL_AUDIT.md), section 2).

Status tags used throughout: **[C]** confirmed by disassembly and by working code or a measurement on
the real engine; **[D]** disassembly only; **[H]** hypothesis. Addresses are virtual addresses in
`msttssyn.dll` 4.0.4.2512 (image base `0x63670000`) or, for L&H, in `Engvm160.dll` (base
`0x63500000`).

## Curated references (`docs/formats/`)

| Document | Covers | Implemented in |
|---|---|---|
| [ms-header.md](formats/ms-header.md) | compound file container, `VcHeader`, `.cfg` variants and effects, `Cdb`, voice discovery | `voiceforge.cfb`, `voiceforge.ms.header`, `voiceforge.ms.voice` |
| [ms-inventory.md](formats/ms-inventory.md) | the `Inventory` stream: codebooks, units, frame coding | `voiceforge.ms.inventory` |
| [ms-cart.md](formats/ms-cart.md) | `PhoneFile`, `TreeImage`, `Senone`, `AltUnits`: phone to unit | `voiceforge.ms.cart` |
| [ms-dsp.md](formats/ms-dsp.md) | the synthesis back end, CFG post-processing, the segment builder | `voiceforge.ms.synth`, `voiceforge.ms.prosody`, `voiceforge.ms.pipeline` |
| [sapi4.md](formats/sapi4.md) | the SAPI 4 bridge, segment dumps, rendering without the runtime, registration | `tools/sapi4render`, `voiceforge.engines.sapi4`, `voiceforge.install` |
| [lh-truvoice.md](formats/lh-truvoice.md) | L&H TTS3000 voice-font DLLs: API, segment database, codec, speakers, rebuild | `voiceforge.lh.*`, `tools/vfharness`, `voiceforge.engines.lhharness` |

**[ms-header.md](formats/ms-header.md): voice metadata and discovery.** `.vce` and `.cfg` files are
OLE compound files (version 3, 512-byte sectors). `VcHeader` is a fixed 2,296-byte record: format
GUID, mode GUID, mode name, manufacturer, speaker and style strings, gender, age, language, base
pitch and speed, feature flags, the wave format and a preference. A `.cfg` repeats a header and adds
`CFGn` variant records. Each record defines an extra mode of the base voice, with its own GUID or a
NULL GUID that is reachable only through a `\Chr="Tag"\` text tag (the stored tag is the whole
`\Chr="..."\` string). It also carries overrides and effect records: whisper, FIR, all-pole IIR, the
seven reverb presets, monotone and taps. The document explains how the engine scans its folder,
merges variants, lists modes and picks the PREFERRED voice. It also lists what `MSVoice.validate()`
enforces.

**[ms-inventory.md](formats/ms-inventory.md): acoustic units.** The `Inventory` stream holds:

* a 28-byte header;
* six split-VQ LSF codebooks (20 line-spectral frequencies in cycles per sample);
* two sets of excitation-spectrum codebooks: set A (absolute) and set B (added to the previous
  frame);
* every unit as frames. Each frame has an escape-coded period (positive = voiced pitch period,
  negative = unvoiced length), LSF indices, a gain and excitation codes.

The document covers the decoding routine, the per-voice numbers (Sam 3,365 units, for example), and
the constraints a writer must meet: unit count, LSF range and ordering, unvoiced length, cumulative
offsets. It also covers the verification against the DLL's own decoder on every unit of all three
voices.

**[ms-cart.md](formats/ms-cart.md): from phones to units.** `PhoneFile` is a text table of phones.
`TreeImage` is a big-endian image of one CART decision tree per phone, with questions about the left
and right phone class, the word position and the state. `Senone` stores each unit's duration mean and
spread and two energy terms; together they give its default loudness. `AltUnits` is a small
pattern-substitution table, used only by Sam. The engine's segment pipeline rewrites names (DX to T,
AW0 to AW1, ...), assigns word positions from boundary records, looks up the tree, applies AltUnits
and numbers the units. This reproduces the engine on 2.1 million lookups. The builders section
explains how to write new trees and senones that the engine accepts.

**[ms-dsp.md](formats/ms-dsp.md): synthesis.** The engine uses pitch-synchronous, residual-excited
LPC:

* Voiced periods are built from a 512-point excitation spectrum. The spectrum is inverse-FFT'd, folded
  into the period and filtered through `1/A(z)`.
* Unvoiced frames read a fixed noise table.
* At run time a new period train follows the F0 contour, and source frames are repeated or skipped to
  match the duration, within 3x for voiced and 2x for unvoiced frames.
* The output stage holds the CFG effects (whisper, FIR, IIR, reverb including the preset-7 jitter
  rule, monotone) and the 8/16 kHz converters.

Section 15 reproduces the segment builder exactly from engine dumps. VoiceForge's back end matches
the DLL bit for bit.

**[sapi4.md](formats/sapi4.md): talking to the original engines.** `sapi4render` hosts any SAPI 4
TTS engine in a 32-bit process. It can load an unregistered `.vce` with `--voice-file`, dump the exact
synthesis segments the Microsoft front end produced (`--dump-segments`; the hybrid path and the
encoder rely on this), and render without the SAPI 4 runtime. It never writes the registry: a hook
layer blocks writes. The document also states the registration rules that `voiceforge.install`
follows: copy next to the registered `msttssyn.dll`, set the engine's `Dirty` value, keep GUIDs fresh
and paths ANSI.

**[lh-truvoice.md](formats/lh-truvoice.md): L&H TTS3000 voice fonts.** Each `<Lang>v{m,f}160.dll` is
a self-contained back end. It holds prosody rules, a diphone matrix and polyphone tables for unit
selection, a compressed LPC-12 segment database (frames of 12 Q7 reflection coefficients, an RMS
index, an aspiration value and voicing; codecs 'q' and 'raw8'), and a lattice synthesiser driven by a
parametric glottal source at 11,025 Hz. Nine speaker presets set rate and pitch offsets, and the
English build adds voice-quality floats. The document covers the exported API, the bit-exact segment
codec (26,711 segments), how `VoiceFont.save()` repacks the database into a new PE section with
relocations and checksum, and the measured effect of every edit.

## Research notes (not published)

What each original research note covers. The notes stay outside the repository; most are
superseded by the curated references above.

| Note | Summary |
|---|---|
| `package-inventory.md` | What the 20 installers of the pack contain. `MS Voices/` holds Sam, Mary and Mike plus the engine. `Character Voices` holds the L&H TTS3000 packs for 9 languages: voice DLLs, language core, grapheme-to-phoneme, text processing, SAPI 4 wrapper and TTS manager. `DLL Installers` holds MS Agent UI translations for 8 languages, which contain no voice data. Also covers how the installers unpack and where they install. |
| `ms-header.md` | The original header/variant/discovery research, with the prototype `header.py`, the compound-file writer, and the Windows cross-checks against `StgOpenStorage` and the engine's mode enumeration. Superseded by `docs/formats/ms-header.md`. |
| `ms-inventory.md` | The Inventory research: an in-process harness ran the DLL's own unit decoder on all 10,031 units, plus the byte-identical round trip. Superseded by the curated copy, which also corrects the AltUnits opcode remark. |
| `ms-cart.md` | The CART research, with the 32-bit oracle that calls the engine's tree loader, lookup and AltUnits code directly. Superseded by the curated copy (nNodes/nShorts need only be at least the real totals). |
| `ms-dsp.md` | The back-end research: the DSP probe harness, the golden SHA-1 vectors and the bit-exact prototype. The curated copy adds the reverb jitter and the segment builder. |
| `sapi4-oracle.md` | The SAPI 4 oracle: the reconstructed SAPI 4 ABI, every installed mode, the attribute ranges, the engine to audio-destination protocol, the notifications each engine sends (phonemes, words, mouth shapes), which control tags each engine honours, loading unregistered voices, and the registry-write guard. The reference renders are in `Decompiled/reference/sapi4oracle/`. |
| `lh-truvoice.md` | The original L&H research: API, segment database, units, prosody, synthesiser, speaker model, the `vfharness` ground truth, and a prototype-versus-DLL comparison. Superseded by `docs/formats/lh-truvoice.md`, which corrects the French RMS-table locator and the phone tables of the opt builds. |

## Related documents

* [VOICE_DESIGN.md](VOICE_DESIGN.md): every design parameter, how exact it is, and its effect measured
  in the engine; the encoder and adaptation.
* [INSTALLING_VOICES.md](INSTALLING_VOICES.md): installing voices for SAPI 4 / MS Agent, Double Agent
  notes, troubleshooting.
* `../ARCHITECTURE.md`: the module contract the package was built against.
